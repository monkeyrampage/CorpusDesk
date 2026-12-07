"""Check that many simultaneous users share Crossref politely and safely."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import json
from threading import BoundedSemaphore, Lock
from time import sleep
from unittest import TestCase
from unittest.mock import Mock, patch

import requests

import crossref
from main import app
from test_extensions import upstream_response


TOKEN = 't' * 43
AUTHORIZATION = {'Authorization': f'Bearer {TOKEN}'}


def works_body(doi='10.1000/shared', title='Shared Reading'):
    """Encode a minimal Crossref search response."""
    return json.dumps({'message': {'items': [{'DOI': doi, 'title': [title]}]}}).encode()


def work_body(doi='10.1000/shared'):
    """Encode a minimal Crossref single-work response with publication context."""
    return json.dumps({'message': {'DOI': doi, 'title': ['Shared Reading'],
                                   'container-title': ['Journal of Tests'],
                                   'type': 'journal-article'}}).encode()


def json_response(request, body, *, status=200, headers=None):
    """Build a JSON provider response, optionally with extra headers."""
    response = upstream_response(request, status=status, body=body, content_type='application/json')
    response.headers.update(headers or {})
    return response


class CapacityTest(TestCase):
    """Exercise the shared cache, the upstream slots, and the rate-limit retry."""

    def setUp(self):
        """Start each case with an empty cache and an authenticated session stub."""
        crossref.CACHE.clear()
        self.client = app.test_client()
        session_db = Mock()
        session = session_db.collection.return_value.document.return_value.get.return_value
        session.exists = True
        session.get.side_effect = {
            'user': 'alice', 'expires_at': datetime.now(UTC) + timedelta(minutes=5),
        }.__getitem__
        self.enterContext(patch('auth.get_db', return_value=session_db))

    def search(self, query='reading'):
        """Search as the signed-in user."""
        return self.client.get('/api/search', query_string={'q': query}, headers=AUTHORIZATION)

    def test_repeated_search_is_served_from_the_shared_cache(self):
        """Ask Crossref once for the same query, however many readers repeat it."""
        with patch('requests.adapters.HTTPAdapter.send',
                   side_effect=lambda request, **kwargs: json_response(request, works_body())) as send:
            first = self.search()
            second = self.search()
        self.assertEqual(send.call_count, 1)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.get_json(), second.get_json())

    def test_cached_values_are_private_copies(self):
        """Keep one caller's changes out of the next caller's result."""
        with patch('requests.adapters.HTTPAdapter.send',
                   side_effect=lambda request, **kwargs: json_response(request, work_body())) as send:
            with app.app_context():
                full = crossref.fetch('10.1000/shared', include_publication=True)
                full['title'] = 'changed by one caller'
                plain = crossref.fetch('10.1000/shared')
        self.assertEqual(send.call_count, 1)
        self.assertEqual(full['journal'], 'Journal of Tests')
        self.assertEqual(plain['title'], 'Shared Reading')
        self.assertNotIn('journal', plain)
        self.assertNotIn('type', plain)

    def test_failures_are_not_cached(self):
        """Retry Crossref on the next request after an outage."""
        responses = iter([502, 200])

        def send(request, **kwargs):
            status = next(responses)
            return json_response(request, works_body() if status == 200 else b'{}', status=status)

        with patch('requests.adapters.HTTPAdapter.send', side_effect=send):
            self.assertEqual(self.search().status_code, 503)
            self.assertEqual(self.search().status_code, 200)

    def test_cache_expires_and_stays_bounded(self):
        """Drop stale entries and evict the least recently used one past the bound."""
        stale = crossref.MetadataCache(seconds=0, entries=4)
        stale.put('key', {'value': 1})
        self.assertIsNone(stale.get('key'))
        bounded = crossref.MetadataCache(seconds=60, entries=2)
        bounded.put('a', 1)
        bounded.put('b', 2)
        bounded.get('a')
        bounded.put('c', 3)
        self.assertEqual([bounded.get(key) for key in 'abc'], [1, None, 3])

    def test_short_rate_limit_is_retried_once(self):
        """Wait out a brief Crossref 429 instead of failing the reader."""
        responses = iter([429, 200])

        def send(request, **kwargs):
            status = next(responses)
            return json_response(request, works_body() if status == 200 else b'{}', status=status,
                                 headers={'Retry-After': '1'} if status == 429 else None)

        with patch('requests.adapters.HTTPAdapter.send', side_effect=send) as outgoing, \
                patch('crossref.sleep') as pause:
            response = self.search()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(outgoing.call_count, 2)
        pause.assert_called_once_with(1.0)

    def test_long_rate_limit_returns_retry_after(self):
        """Do not hold a request open for a long Crossref back-off."""
        def send(request, **kwargs):
            return json_response(request, b'{}', status=429, headers={'Retry-After': '60'})

        with patch('requests.adapters.HTTPAdapter.send', side_effect=send) as outgoing, \
                patch('crossref.sleep') as pause:
            response = self.search()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.headers['Retry-After'], str(crossref.RETRY_AFTER_SECONDS))
        self.assertEqual(outgoing.call_count, 1)
        pause.assert_not_called()

    def test_busy_slots_return_retry_after_without_calling_crossref(self):
        """Answer 503 with Retry-After when every upstream slot stays busy."""
        busy = BoundedSemaphore(1)
        busy.acquire()
        with patch('crossref.SLOTS', busy), patch('crossref.SLOT_WAIT_SECONDS', 0.01), \
                patch('requests.adapters.HTTPAdapter.send') as outgoing, \
                self.assertLogs(app.logger, level='WARNING'):
            response = self.search()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.headers['Retry-After'], str(crossref.RETRY_AFTER_SECONDS))
        self.assertEqual(response.headers['Content-Type'], 'application/json')
        outgoing.assert_not_called()

    def test_concurrent_readers_never_exceed_the_upstream_slots(self):
        """Serialize Crossref calls from many simultaneous readers in one instance."""
        lock = Lock()
        active = peak = 0

        def send(request, **kwargs):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            sleep(0.02)
            with lock:
                active -= 1
            return json_response(request, works_body())

        def reader(number):
            return app.test_client().get('/api/search', query_string={'q': f'topic {number}'},
                                         headers=AUTHORIZATION).status_code

        with patch('crossref.SLOTS', BoundedSemaphore(1)), \
                patch('requests.adapters.HTTPAdapter.send', side_effect=send):
            with ThreadPoolExecutor(max_workers=8) as pool:
                statuses = list(pool.map(reader, range(16)))
        self.assertEqual(statuses, [200] * 16)
        self.assertEqual(peak, 1)

    def test_simultaneous_misses_for_one_doi_fetch_it_once(self):
        """Make readers importing the same DOI at once share a single Crossref lookup."""
        def send(request, **kwargs):
            sleep(0.05)
            return json_response(request, work_body())

        def lookup(_):
            with app.app_context():
                return crossref.fetch('10.1000/shared')['title']

        with patch('requests.adapters.HTTPAdapter.send', side_effect=send) as outgoing:
            with ThreadPoolExecutor(max_workers=8) as pool:
                titles = list(pool.map(lookup, range(8)))
        self.assertEqual(titles, ['Shared Reading'] * 8)
        self.assertEqual(outgoing.call_count, 1)
        self.assertEqual(crossref.CACHE.pending, {})

    def test_slot_count_follows_crossref_pools(self):
        """Use 1 anonymous slot, 3 in the polite pool, or a bounded override."""
        cases = [({}, 1), ({'CROSSREF_MAILTO': 'team@example.org'}, 3),
                 ({'CROSSREF_CONCURRENCY': '2'}, 2), ({'CROSSREF_CONCURRENCY': '0'}, 1),
                 ({'CROSSREF_CONCURRENCY': 'many'}, 1), ({'CROSSREF_CONCURRENCY': '50'}, 1)]
        for environment, expected in cases:
            with self.subTest(environment=environment), patch.dict('os.environ', environment, clear=True):
                self.assertEqual(crossref.upstream_slots(), expected)

    def test_transport_errors_release_the_slot(self):
        """Free the slot after a timeout so the next reader can proceed."""
        slots = BoundedSemaphore(1)
        with patch('crossref.SLOTS', slots), \
                patch('requests.adapters.HTTPAdapter.send', side_effect=requests.Timeout('slow')), \
                self.assertLogs(app.logger, level='WARNING'):
            self.assertEqual(self.search().status_code, 503)
        self.assertTrue(slots.acquire(blocking=False))
