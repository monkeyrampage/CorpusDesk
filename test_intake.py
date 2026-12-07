"""Exercise journal and DOI screening through the authenticated API."""

from datetime import UTC, datetime, timedelta
from io import BytesIO
import json
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import requests

import crossref
from main import app


AUTHORIZATION = {'Authorization': f'Bearer {"t" * 43}'}


def upstream_response(request, message=None, *, status=200):
    """Build the JSON response the Crossref client expects at its HTTP boundary."""
    response = requests.Response()
    response.status_code = status
    response.headers['Content-Type'] = 'application/json'
    response.request = request
    response.url = request.url
    response.raw = BytesIO(json.dumps({'message': message}).encode())
    return response


def article(doi, title):
    """Provide a minimal scholarly work with a journal name and article type."""
    return {'DOI': doi, 'title': [title], 'author': [{'given': 'Ada', 'family': 'Lee'}],
            'issued': {'date-parts': [[2023, 6, 2]]}, 'container-title': ['Systems Research'],
            'type': 'journal-article'}


class IntakeTest(TestCase):
    """Verify authenticated journal screening and read-only shortlist preview."""

    def setUp(self):
        """Use separate stubs for the session lookup and paper collection."""
        crossref.CACHE.clear()
        self.client = app.test_client()
        session_db = Mock()
        session = session_db.collection.return_value.document.return_value.get.return_value
        session.exists = True
        session.get.side_effect = {
            'user': 'alice', 'expires_at': datetime.now(UTC) + timedelta(minutes=5),
        }.__getitem__
        self.enterContext(patch('auth.get_db', return_value=session_db))
        self.queue_db = Mock()
        self.queue_db.get_all.return_value = []
        self.enterContext(patch('papers.get_db', return_value=self.queue_db))

    def test_intake_routes_require_bearer_token(self):
        """Reject anonymous intake requests before contacting Crossref."""
        with patch('requests.adapters.HTTPAdapter.send') as send:
            responses = [self.client.get('/api/journals?q=systems'),
                         self.client.get('/api/journals/0164-1212/works'),
                         self.client.post('/api/papers/preview', json={'dois': ['10.1000/one']})]
        send.assert_not_called()
        for response in responses:
            self.assertEqual(response.status_code, 401)
            self.assertEqual(response.headers['WWW-Authenticate'], 'Bearer')

    def test_journal_lookup_returns_selectable_issns(self):
        """Return journal matches with an ISSN usable by the screening route."""
        def send(request, **kwargs):
            outbound = urlsplit(request.url)
            self.assertEqual((outbound.scheme, outbound.netloc, outbound.path),
                             ('https', 'api.crossref.org', '/journals'))
            params = parse_qs(outbound.query)
            self.assertEqual(params['query'], ['Systems Research'])
            self.assertEqual(params['rows'], ['10'])
            return upstream_response(request, {'items': [
                {'title': 'Systems Research', 'ISSN': ['0164-1212', '1873-1228'],
                 'publisher': 'Research Publishing'},
                {'title': 'Missing ISSN', 'ISSN': [], 'publisher': 'Research Publishing'},
            ]})

        with patch('requests.adapters.HTTPAdapter.send', side_effect=send):
            response = self.client.get('/api/journals', query_string={'q': ' Systems Research '},
                                       headers=AUTHORIZATION)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {'items': [
            {'title': 'Systems Research', 'issn': '0164-1212', 'publisher': 'Research Publishing'},
        ]})

    def test_journal_screen_applies_provider_filters_and_title_exclusions(self):
        """Check provider filters and exclusions across complete titles."""
        def send(request, **kwargs):
            outbound = urlsplit(request.url)
            self.assertEqual(outbound.path, '/journals/0164-1212/works')
            params = parse_qs(outbound.query)
            self.assertEqual(params['query.bibliographic'], ['microservices'])
            self.assertEqual(params['filter'], [
                'type:journal-article,from-pub-date:2020-01-01,until-pub-date:2025-12-31',
            ])
            self.assertEqual(params['rows'], ['20'])
            self.assertEqual(params['select'], ['DOI,title,author,issued,container-title,type'])
            return upstream_response(request, {'items': [
                article('10.1000/A', 'Microservices in practice'),
                article('10.1000/B', 'An EDITORIAL introduction'),
                article('10.1000/C', 'Index of BOOK REVIEWS'),
                {**article('10.1000/D', 'Microservices in print'), 'type': 'book'},
                article('10.1000/E', 'Long title ' * 100 + 'Editorial'),
            ]})

        with patch('requests.adapters.HTTPAdapter.send', side_effect=send):
            response = self.client.get('/api/journals/0164-1212/works', headers=AUTHORIZATION,
                                       query_string={'q': 'microservices', 'from': '2020-01-01',
                                                     'to': '2025-12-31', 'exclude': 'editorial, book review,'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {'items': [{
            'doi': '10.1000/a', 'title': 'Microservices in practice', 'authors': ['Ada Lee'], 'year': 2023,
            'url': 'https://doi.org/10.1000/a', 'source': 'Crossref',
            'journal': 'Systems Research', 'type': 'journal-article',
        }]})

    def test_title_screen_does_not_backfill_beyond_first_twenty_provider_results(self):
        """Apply the result cap before excluding papers by title."""
        def send(request, **kwargs):
            outbound = urlsplit(request.url)
            self.assertEqual(outbound.path, '/journals/1234-567X/works')
            params = parse_qs(outbound.query)
            self.assertEqual(params['filter'], ['type:journal-article'])
            self.assertNotIn('query.bibliographic', params)
            return upstream_response(request, {'items': [
                *[article(f'10.1000/{number}', 'Editorial') for number in range(20)],
                article('10.1000/after-limit', 'Eligible title'),
            ]})

        with patch('requests.adapters.HTTPAdapter.send', side_effect=send):
            response = self.client.get('/api/journals/1234-567x/works', headers=AUTHORIZATION,
                                       query_string={'exclude': 'Editorial'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {'items': []})

    def test_rejects_invalid_journal_inputs_without_contacting_provider(self):
        """Validate journal inputs locally before requesting metadata."""
        for path, params in [('/api/journals', {'q': ' '}),
                             ('/api/journals', {'q': 'a' * 201}),
                             ('/api/journals/invalid/works', {}),
                             ('/api/journals/0164-1212/works', {'from': '20240101'}),
                             ('/api/journals/0164-1212/works', {'to': '2023-02-29'}),
                             ('/api/journals/0164-1212/works', {'from': '2025-01-01', 'to': '2024-01-01'})]:
            with self.subTest(path=path, params=params):
                with patch('requests.adapters.HTTPAdapter.send') as send:
                    response = self.client.get(path, headers=AUTHORIZATION, query_string=params)
                self.assertEqual(response.status_code, 400)
                send.assert_not_called()

    def test_doi_preview_preserves_order_and_returns_partial_failures(self):
        """Keep successful candidates when neighboring inputs are invalid or unavailable."""
        def send(request, **kwargs):
            outbound = urlsplit(request.url)
            self.assertEqual((outbound.scheme, outbound.netloc), ('https', 'api.crossref.org'))
            self.assertNotIn('Authorization', request.headers)
            self.assertEqual(kwargs['timeout'], (3, 8))
            if outbound.path == '/works/10.1000%2Fmissing':
                return upstream_response(request, status=404)
            if outbound.path == '/works/10.1000%2Foffline':
                raise requests.Timeout('Upstream timeout details')
            if outbound.path == '/works/10.1000%2Fone':
                return upstream_response(request, article('10.1000/one', 'First paper'))
            self.assertEqual(outbound.path, '/works/10.1000%2Ftwo')
            return upstream_response(request, {'DOI': '10.1000/two', 'title': ['Second paper']})

        with patch('requests.adapters.HTTPAdapter.send', side_effect=send) as outgoing:
            with self.assertLogs(app.logger, level='WARNING'):
                response = self.client.post('/api/papers/preview', headers=AUTHORIZATION, json={'dois': [
                    ' https://doi.org/10.1000/ONE ', '10.1000/missing', 'not a DOI',
                    '10.1000/one', '10.1000/offline', '10.1000/two',
                ]})
                self.assertEqual(response.status_code, 200)
        result = response.get_json()
        self.assertEqual(result['duplicates'], 1)
        self.assertEqual([item['doi'] for item in result['items']], ['10.1000/one', '10.1000/two'])
        self.assertEqual(result['items'][0]['journal'], 'Systems Research')
        self.assertEqual(result['items'][0]['type'], 'journal-article')
        self.assertNotIn('journal', result['items'][1])
        self.assertNotIn('type', result['items'][1])
        self.assertEqual(result['errors'], [
            {'input': '10.1000/missing', 'error': 'DOI not found in Crossref.'},
            {'input': 'not a DOI', 'error': 'Provide a valid DOI or doi.org URL.'},
            {'input': '10.1000/offline', 'error': 'Crossref is temporarily unavailable.'},
        ])
        self.assertEqual(outgoing.call_count, 4)

    def test_doi_preview_limits_raw_inputs_before_any_provider_call(self):
        """Enforce input limits before deduplication or external lookups."""
        for body in [{'dois': ['10.1000/one'] * 11}, {'dois': '10.1000/one'},
                     {'dois': ['10.1000/one'], 'extra': True}]:
            with self.subTest(body=body):
                with patch('requests.adapters.HTTPAdapter.send') as send:
                    response = self.client.post('/api/papers/preview', headers=AUTHORIZATION, json=body)
                self.assertEqual(response.status_code, 400)
                send.assert_not_called()

    def test_preview_reuses_the_current_accounts_saved_metadata(self):
        """Keep a saved candidate available without returning private annotations."""
        snapshot = Mock(exists=True)
        snapshot.to_dict.return_value = {
            'doi': '10.1000/saved', 'title': 'Saved metadata', 'authors': [], 'year': 2023,
            'url': 'https://doi.org/10.1000/saved', 'source': 'Crossref',
            'notes': 'Private annotation', 'status': 'reading',
        }
        self.queue_db.get_all.return_value = [snapshot]
        with patch('requests.adapters.HTTPAdapter.send') as outgoing:
            response = self.client.post('/api/papers/preview', headers=AUTHORIZATION,
                                        json={'dois': ['10.1000/SAVED']})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {'items': [{
            'doi': '10.1000/saved', 'title': 'Saved metadata', 'authors': [], 'year': 2023,
            'url': 'https://doi.org/10.1000/saved', 'source': 'Crossref',
        }], 'errors': [], 'duplicates': 0})
        self.queue_db.get_all.assert_called_once()
        accounts = self.queue_db.collection.return_value
        self.queue_db.collection.assert_called_once_with('accounts')
        accounts.document.assert_called_once_with('alice')
        accounts.document.return_value.collection.assert_called_once_with('papers')
        outgoing.assert_not_called()

    def test_doi_preview_accepts_ten_unique_inputs(self):
        """Preview the maximum permitted batch in the original input order."""
        def send(request, **kwargs):
            number = urlsplit(request.url).path.rsplit('%2F', 1)[-1]
            return upstream_response(request, article(f'10.1000/{number}', f'Paper {number}'))

        dois = [f'10.1000/{number}' for number in range(10)]
        with patch('requests.adapters.HTTPAdapter.send', side_effect=send) as outgoing:
            response = self.client.post('/api/papers/preview', headers=AUTHORIZATION, json={'dois': dois})
        self.assertEqual(response.status_code, 200)
        result = response.get_json()
        self.assertEqual([item['doi'] for item in result['items']], dois)
        self.assertEqual(result['errors'], [])
        self.assertEqual(result['duplicates'], 0)
        self.assertEqual(outgoing.call_count, 10)
