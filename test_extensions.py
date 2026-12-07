"""Exercise private BibTeX and stats routes at their upstream boundaries."""

from datetime import UTC, datetime, timedelta
from io import BytesIO
from unittest import TestCase
from unittest.mock import Mock, patch

from google.auth.credentials import AnonymousCredentials
from google.cloud import firestore
from google.cloud.firestore_v1 import types
import requests

import crossref
from main import app


PAPER_ID = 'a' * 64
BIBTEX = ' @article{Example, title={Reading Science}, pages={828–832}}\n'.encode()
TOKEN = 't' * 43
AUTHORIZATION = {'Authorization': f'Bearer {TOKEN}'}


def upstream_response(request, *, status=200, body=BIBTEX, content_type='application/x-bibtex', **kwargs):
    """Build a streamed provider response without opening a network connection."""
    response = requests.Response()
    response.status_code = status
    response.headers['Content-Type'] = content_type
    response.request = request
    response.url = request.url
    response.raw = BytesIO(body)
    return response


class ExtensionTest(TestCase):
    """Check the private counts and export contracts at the HTTP boundary."""

    def setUp(self):
        """Give each case an authenticated test client with an expiring session."""
        crossref.CACHE.clear()
        self.client = app.test_client()
        self.bibtex_path = f'/api/papers/{PAPER_ID}/bibtex'
        session_db = Mock()
        session = session_db.collection.return_value.document.return_value.get.return_value
        session.exists = True
        session.get.side_effect = {
            'user': 'alice', 'expires_at': datetime.now(UTC) + timedelta(minutes=5),
        }.__getitem__
        self.enterContext(patch('auth.get_db', return_value=session_db))

    def saved_record(self, value=None):
        """Stub each account's document independently to expose wrong-owner reads."""
        database = Mock()
        database.collection('accounts').document.side_effect = {
            'alice': Mock(), 'bob': Mock(),
        }.__getitem__
        for account, record in [('alice', value), ('bob', {'doi': '10.1000/bob'})]:
            queue = database.collection('accounts').document(account).collection('papers')
            snapshot = queue.document(PAPER_ID).get.return_value
            snapshot.exists = record is not None
            snapshot.id = PAPER_ID
            snapshot.to_dict.return_value = record
        self.enterContext(patch('papers.get_db', return_value=database))

    def test_extensions_require_authentication(self):
        """Challenge anonymous requests to both private endpoints."""
        for path in [self.bibtex_path, '/api/stats']:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.headers['Cache-Control'], 'no-store')

    def test_foreign_paper_does_not_contact_crossref(self):
        """Reject a foreign paper ID before requesting its citation."""
        self.saved_record()
        with patch('requests.adapters.HTTPAdapter.send') as send:
            response = self.client.get(self.bibtex_path, headers=AUTHORIZATION)
        self.assertEqual(response.status_code, 404)
        send.assert_not_called()

    def test_bibtex_negotiates_saved_doi_without_forwarding_credentials(self):
        """Fetch the saved DOI as BibTeX without sharing the session token."""
        self.saved_record({'doi': '10.1000/example/part?x#y'})
        with (
            patch('requests.sessions.get_netrc_auth', return_value=('user', 'secret')),
            patch('requests.adapters.HTTPAdapter.send', side_effect=upstream_response) as send,
        ):
            response = self.client.get(self.bibtex_path, headers=AUTHORIZATION)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, 'application/x-bibtex')
        self.assertEqual(response.data, BIBTEX)
        self.assertEqual(response.headers['Content-Disposition'], f'attachment; filename="paper-{PAPER_ID}.bib"')
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        outbound = send.call_args.args[0]
        self.assertEqual(outbound.url.split('?')[0],
                         'https://api.crossref.org/v1/works/10.1000%2Fexample%2Fpart%3Fx%23y/transform')
        self.assertEqual(outbound.headers['Accept'], 'application/x-bibtex')
        self.assertNotIn('Authorization', outbound.headers)

    def test_bibtex_does_not_follow_provider_redirects(self):
        """Keep citation requests on the configured Crossref host."""
        self.saved_record({'doi': '10.1000/example'})

        def redirect(request, **kwargs):
            response = upstream_response(request, status=302, body=b'')
            response.headers['Location'] = 'https://example.com/unexpected'
            return response

        with patch('requests.adapters.HTTPAdapter.send', side_effect=redirect) as send:
            response = self.client.get(self.bibtex_path, headers=AUTHORIZATION)
        self.assertEqual(response.status_code, 502)
        send.assert_called_once()

    def test_bibtex_rejects_invalid_and_oversized_provider_payloads(self):
        """Reject non-BibTeX content and citations over the response budget."""
        self.saved_record({'doi': '10.1000/example'})
        for case, body, content_type in [
            ('wrong media type', b'<html>Invalid</html>', 'text/html'),
            ('empty body', b'', 'application/x-bibtex'),
            ('invalid UTF-8', b'@article{a, title={\xff}}', 'application/x-bibtex'),
            ('oversized body', BIBTEX * 8192, 'application/x-bibtex'),
        ]:
            with self.subTest(case=case):
                def send(request, **kwargs):
                    return upstream_response(request, body=body, content_type=content_type)

                with patch('requests.adapters.HTTPAdapter.send', side_effect=send):
                    response = self.client.get(self.bibtex_path, headers=AUTHORIZATION)
                self.assertEqual(response.status_code, 502)
                self.assertEqual(response.get_json()['status'], 502)

    def test_stats_uses_only_status_filtered_counts_under_the_current_account(self):
        """Inspect outgoing Firestore count requests for path and status scope."""
        database = firestore.Client(project='test-project', credentials=AnonymousCredentials())
        self.addCleanup(database.close)
        statuses = {'to_read': 4, 'reading': 0, 'read': 2}
        requested = []

        def count(request, **kwargs):
            query = types.RunAggregationQueryRequest(request)
            self.assertEqual(query.parent, 'projects/test-project/databases/(default)/documents/accounts/alice')
            aggregation = query.structured_aggregation_query
            self.assertEqual(len(aggregation.aggregations), 1)
            self.assertIn('count', aggregation.aggregations[0])
            self.assertEqual(aggregation.structured_query.from_[0].collection_id, 'papers')
            filters = aggregation.structured_query.where.field_filter
            self.assertEqual(filters.field.field_path, 'status')
            self.assertEqual(filters.op, types.StructuredQuery.FieldFilter.Operator.EQUAL)
            status = filters.value.string_value
            requested.append(status)
            alias = aggregation.aggregations[0].alias
            return iter([types.RunAggregationQueryResponse(result={
                'aggregate_fields': {alias: {'integer_value': statuses[status]}}
            })])

        with (
            patch('papers.get_db', return_value=database),
            patch.object(database._firestore_api, 'run_aggregation_query', side_effect=count),
            patch.object(database._firestore_api, 'run_query', side_effect=AssertionError('Paper documents were read')),
        ):
            response = self.client.get('/api/stats', headers=AUTHORIZATION)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {'to_read': 4, 'reading': 0, 'read': 2})
        self.assertIs(type(response.get_json()['reading']), int)
        self.assertCountEqual(requested, ['to_read', 'reading', 'read'])

    def test_crossref_upstream_failures_preserve_safe_status_codes(self):
        """Translate missing documents and provider outages into API statuses."""
        self.saved_record({'doi': '10.1000/example'})
        for path in ['/api/search?q=reading', self.bibtex_path]:
            for failure in [requests.Timeout('upstream timed out'), 429, 502]:
                with self.subTest(path=path, failure=failure):
                    def send(request, **kwargs):
                        if isinstance(failure, Exception):
                            raise failure
                        return upstream_response(request, status=failure, body=b'private internal failure')

                    with patch('requests.adapters.HTTPAdapter.send', side_effect=send):
                        if isinstance(failure, requests.Timeout):
                            with self.assertLogs(app.logger, level='WARNING'):
                                response = self.client.get(path, headers=AUTHORIZATION)
                        else:
                            response = self.client.get(path, headers=AUTHORIZATION)
                    self.assertEqual(response.status_code, 503)
                    self.assertEqual(response.get_json()['status'], 503)
                    self.assertNotIn(b'private internal failure', response.data)

    def test_search_rejects_invalid_crossref_json(self):
        """Report malformed provider metadata as a bad-gateway response."""
        def send(request, **kwargs):
            return upstream_response(request, body=b'invalid JSON', content_type='application/json')

        with patch('requests.adapters.HTTPAdapter.send', side_effect=send):
            response = self.client.get('/api/search?q=reading', headers=AUTHORIZATION)
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.get_json()['status'], 502)
