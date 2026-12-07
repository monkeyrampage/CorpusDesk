"""Check AI summaries: configuration, inputs, quotas, prompt framing, and failure handling."""

from io import BytesIO
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

from fake_firestore import FakeFirestore, seed_account, seed_paper
from main import app
import summaries

PAPER = 'a' * 64
NO_ABSTRACT = 'b' * 64
RESULT = {'main_idea': 'Cold starts dominate.', 'methods': 'Benchmarks on three clouds.',
          'key_findings': ['Warm pools cut latency.', ''], 'limitations': 'Abstract only.',
          'takeaways': ['Keep functions small.'], 'keywords': ['serverless']}


def reply(result=RESULT, stop_reason='end_turn'):
    """Build a Messages API response with one JSON text block."""
    text = json.dumps(result) if isinstance(result, dict) else result
    return SimpleNamespace(stop_reason=stop_reason, model='claude-opus-5-5',
                           content=[SimpleNamespace(type='text', text=text)])


class SummaryTest(TestCase):
    """Run the summary routes with a stubbed Claude client."""

    def setUp(self):
        self.store = FakeFirestore()
        self.enterContext(self.store.install())
        self.enterContext(patch.dict('os.environ', {'ANTHROPIC_API_KEY': 'test-key'}))
        self.client = app.test_client()
        self.alice = seed_account(self.store, 'alice')
        self.bob = seed_account(self.store, 'bob')
        seed_paper(self.store, 'alice', PAPER, title='Cold starts', abstract='We measure cold starts.')
        seed_paper(self.store, 'alice', NO_ABSTRACT, title='No abstract')
        self.claude = MagicMock()
        self.claude.beta.messages.create.return_value = reply()
        self.enterContext(patch('summaries.client', return_value=self.claude))

    def summarize(self, paper=PAPER, headers=None, **kwargs):
        return self.client.post(f'/api/papers/{paper}/summary', headers=headers or self.alice, **kwargs)

    def test_abstract_summary_is_stored_cleaned_and_searchable(self):
        """Store bounded fields with their source and model, and find them in library search."""
        response = self.summarize()
        self.assertEqual(response.status_code, 200)
        summary = response.get_json()['summary']
        self.assertEqual(summary['key_findings'], ['Warm pools cut latency.'])
        self.assertEqual((summary['source'], summary['model']), ('abstract', 'claude-opus-5-5'))
        found = self.client.get('/api/papers?q=warm%20pools', headers=self.alice).get_json()['items']
        self.assertEqual([item['id'] for item in found], [PAPER])

    def test_request_frames_paper_text_as_untrusted_data(self):
        """Send the abstract inside delimiters, with structured output and server-side fallbacks."""
        self.summarize()
        call = self.claude.beta.messages.create.call_args.kwargs
        self.assertEqual(call['model'], summaries.MODEL)
        self.assertIn('untrusted data', call['system'])
        self.assertIn('<abstract>\nWe measure cold starts.\n</abstract>', call['messages'][0]['content'][0]['text'])
        self.assertEqual(call['output_config']['format']['type'], 'json_schema')
        self.assertEqual(call['fallbacks'], 'default')

    def test_pdf_upload_is_sent_as_a_document(self):
        """Accept a real PDF upload and pass it to Claude as a base64 document block."""
        response = self.summarize(NO_ABSTRACT, data={'pdf': (BytesIO(b'%PDF-1.7 test'), 'paper.pdf')},
                                  content_type='multipart/form-data')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['summary']['source'], 'pdf')
        block = self.claude.beta.messages.create.call_args.kwargs['messages'][0]['content'][0]
        self.assertEqual((block['type'], block['source']['media_type']), ('document', 'application/pdf'))

    def test_bad_uploads_are_rejected_before_calling_claude(self):
        """Refuse non-PDF files, oversized files, and missing files."""
        not_pdf = self.summarize(data={'pdf': (BytesIO(b'<html>'), 'x.pdf')}, content_type='multipart/form-data')
        self.assertEqual(not_pdf.status_code, 400)
        missing = self.summarize(data={'file': (BytesIO(b'%PDF-'), 'x.pdf')}, content_type='multipart/form-data')
        self.assertEqual(missing.status_code, 400)
        with patch('summaries.PDF_MAX_BYTES', 10):
            large = self.summarize(data={'pdf': (BytesIO(b'%PDF-' + b'x' * 100), 'x.pdf')},
                                   content_type='multipart/form-data')
        self.assertEqual(large.status_code, 413)
        self.claude.beta.messages.create.assert_not_called()

    def test_json_bodies_stay_small_on_this_route(self):
        """Keep the 32 KiB JSON limit; only multipart PDF uploads may be large."""
        self.assertEqual(self.summarize(json={'x': 'y' * 5000}).status_code, 413)

    def test_missing_abstract_and_foreign_papers(self):
        """Ask for a PDF when there is no abstract, and return 404 for another reader's paper."""
        self.assertEqual(self.summarize(NO_ABSTRACT).status_code, 409)
        self.assertEqual(self.summarize(headers=self.bob).status_code, 404)
        self.claude.beta.messages.create.assert_not_called()

    def test_feature_off_without_a_key(self):
        """Return 503 and report the feature as disabled when no API key is configured."""
        with patch.dict('os.environ', {'ANTHROPIC_API_KEY': ''}):
            self.assertEqual(self.summarize().status_code, 503)
            self.assertFalse(self.client.get('/api/summaries/usage', headers=self.alice).get_json()['enabled'])
            self.assertFalse(self.client.get('/api/auth/session', headers=self.alice).get_json()['features']['summaries'])

    def test_daily_limit_returns_429_with_retry_after(self):
        """Allow USER_DAILY_LIMIT summaries per reader per day."""
        with patch('summaries.USER_DAILY_LIMIT', 2):
            self.assertEqual(self.summarize().status_code, 200)
            self.assertEqual(self.summarize().status_code, 200)
            limited = self.summarize()
            usage = self.client.get('/api/summaries/usage', headers=self.alice).get_json()
        self.assertEqual(limited.status_code, 429)
        self.assertIn('Retry-After', limited.headers)
        self.assertEqual((usage['used_today'], usage['remaining_today']), (2, 0))
        self.assertEqual(self.claude.beta.messages.create.call_count, 2)

    def test_service_wide_limit(self):
        """Stop every reader once the service-wide daily cap is reached."""
        with patch('summaries.GLOBAL_DAILY_LIMIT', 1):
            self.assertEqual(self.summarize().status_code, 200)
            seed_paper(self.store, 'bob', PAPER, abstract='Another abstract.')
            self.assertEqual(self.summarize(headers=self.bob).status_code, 429)

    def test_model_failures_map_to_safe_errors(self):
        """Report refusals, truncation, and unreadable output without storing anything."""
        cases = [(reply(stop_reason='refusal'), 422), (reply(stop_reason='max_tokens'), 502),
                 (reply('not json'), 502), (reply('[1, 2]'), 502)]
        for response, status in cases:
            with self.subTest(status=status):
                self.claude.beta.messages.create.return_value = response
                self.assertEqual(self.summarize().status_code, status)
        paper = self.client.get(f'/api/papers/{PAPER}', headers=self.alice).get_json()
        self.assertNotIn('summary', paper)

    def test_summary_can_be_deleted(self):
        """Remove a stored summary."""
        self.summarize()
        self.assertEqual(self.client.delete(f'/api/papers/{PAPER}/summary', headers=self.alice).status_code, 204)
        self.assertNotIn('summary', self.client.get(f'/api/papers/{PAPER}', headers=self.alice).get_json())
