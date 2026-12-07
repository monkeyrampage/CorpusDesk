"""Check saved searches, the new-papers inbox, and the Cloud Scheduler route."""

from datetime import UTC, datetime, timedelta
import os
from unittest import TestCase
from unittest.mock import patch

from werkzeug.exceptions import ServiceUnavailable

import crossref
from fake_firestore import FakeFirestore, seed_account
from main import app
import watches

SCHEDULER = 'paper-queue-scheduler@example.iam.gserviceaccount.com'
AUDIENCE = 'https://corpusdesk.example'


def paper(number, title=None):
    """Return one Crossref-shaped record as recent_works() produces it."""
    doi = f'10.1000/new.{number}'
    return {'doi': doi, 'title': title or f'New paper {number}', 'authors': ['Ada Lovelace'], 'year': 2026,
            'url': f'https://doi.org/{doi}', 'source': 'Crossref', 'journal': 'Journal of Tests',
            'type': 'journal-article'}


class WatchTest(TestCase):
    """Run the saved-search routes against an in-memory Firestore with Crossref replaced."""

    def setUp(self):
        """Give Alice and Bob accounts and replace Crossref with a controllable result list."""
        crossref.CACHE.clear()
        self.store = FakeFirestore()
        self.enterContext(self.store.install())
        self.client = app.test_client()
        self.alice = seed_account(self.store, 'alice')
        self.bob = seed_account(self.store, 'bob')
        self.results = [paper(1), paper(2), paper(3)]
        self.calls = []

        def recent(query, since, rows):
            self.calls.append((query, since, rows))
            return [dict(item) for item in self.results]

        self.enterContext(patch('crossref.recent_works', side_effect=recent))

    def save(self, headers=None, **body):
        return self.client.post('/api/watches', json=body or {'query': 'serverless computing'},
                                headers=headers or self.alice)

    def alerts(self, headers=None):
        return self.client.get('/api/alerts', headers=headers or self.alice).get_json()['items']

    def test_routes_require_authentication(self):
        """Every reader route needs a bearer token."""
        for method, path in [('get', '/api/watches'), ('post', '/api/watches'), ('get', '/api/alerts'),
                             ('delete', f"/api/alerts/{'a' * 64}"), ('post', f"/api/watches/{'A' * 20}/run")]:
            self.assertEqual(getattr(self.client, method)(path).status_code, 401, path)

    def test_saving_a_search_runs_it_and_fills_the_inbox(self):
        """The first run looks back 30 days and stores each result as an alert."""
        response = self.save(query='serverless computing', name='Serverless')
        self.assertEqual(response.status_code, 201)
        body = response.get_json()
        self.assertEqual(body['new_alerts'], 3)
        self.assertIsNone(body['run_error'])
        self.assertEqual(body['watch']['name'], 'Serverless')
        self.assertEqual(body['watch']['runs'], 1)
        self.assertTrue(response.headers['Location'].endswith(body['watch']['id']))
        query, since, rows = self.calls[0]
        self.assertEqual(query, 'serverless computing')
        self.assertEqual(since, (datetime.now(UTC) - timedelta(days=30)).date().isoformat())
        self.assertEqual(rows, watches.RESULT_ROWS)
        items = self.alerts()
        self.assertEqual({item['doi'] for item in items}, {'10.1000/new.1', '10.1000/new.2', '10.1000/new.3'})
        self.assertEqual(items[0]['watch_name'], 'Serverless')

    def test_reruns_only_add_unseen_papers_and_skip_saved_ones(self):
        """Dismissed, already found, and already saved papers never come back."""
        watch_id = self.save().get_json()['watch']['id']
        dismissed = next(item for item in self.alerts() if item['doi'] == '10.1000/new.1')
        self.assertEqual(self.client.delete(f"/api/alerts/{dismissed['id']}", headers=self.alice).status_code, 204)
        self.results.append(paper(4))
        self.results.append(paper(5))
        saved_id = watches.item_id('alice', '10.1000/new.5')
        self.store.collection('accounts').document('alice').collection('papers').document(saved_id).create(
            {'doi': '10.1000/new.5', 'title': 'Saved already', 'status': 'to_read'})
        rerun = self.client.post(f'/api/watches/{watch_id}/run', headers=self.alice).get_json()
        self.assertEqual(rerun['new_alerts'], 1)
        self.assertEqual(rerun['watch']['runs'], 2)
        self.assertEqual({item['doi'] for item in self.alerts()}, {'10.1000/new.2', '10.1000/new.3', '10.1000/new.4'})
        # The second run looks back to one day before the first.
        self.assertEqual(self.calls[1][1], (datetime.now(UTC) - timedelta(days=1)).date().isoformat())

    def test_saving_a_found_paper_removes_it_from_the_inbox(self):
        """An alert whose paper is now in the library disappears on the next listing."""
        self.save()
        alert = self.alerts()[0]
        self.store.collection('accounts').document('alice').collection('papers').document(alert['id']).create(
            {'doi': alert['doi'], 'title': alert['title'], 'status': 'to_read'})
        self.assertNotIn(alert['id'], {item['id'] for item in self.alerts()})

    def test_inputs_and_limits_are_validated(self):
        """Reject bad queries, unknown fields, duplicates, and an eleventh search."""
        self.assertEqual(self.save(query='ab').status_code, 400)
        self.assertEqual(self.save(query='valid query', owner='bob').status_code, 400)
        self.assertEqual(self.save(query='valid query', name='x' * 61).status_code, 400)
        self.assertEqual(self.save(query='Valid  Query').status_code, 201)
        self.assertEqual(self.save(query='valid query').status_code, 409)
        for number in range(watches.MAX_WATCHES - 1):
            self.assertEqual(self.save(query=f'topic number {number}').status_code, 201)
        self.assertEqual(self.save(query='one too many').status_code, 409)

    def test_inbox_is_bounded(self):
        """Stop adding alerts at the inbox limit."""
        self.results = [paper(number) for number in range(watches.MAX_ALERTS + 5)]
        self.assertEqual(self.save().get_json()['new_alerts'], watches.MAX_ALERTS)
        self.assertEqual(len(self.alerts()), watches.MAX_ALERTS)

    def test_searches_and_alerts_are_private(self):
        """Bob cannot see, run, delete, or dismiss Alice's saved search or alerts."""
        watch_id = self.save().get_json()['watch']['id']
        alert_id = self.alerts()[0]['id']
        self.assertEqual(self.client.get('/api/watches', headers=self.bob).get_json()['items'], [])
        self.assertEqual(self.alerts(self.bob), [])
        self.assertEqual(self.client.post(f'/api/watches/{watch_id}/run', headers=self.bob).status_code, 404)
        self.assertEqual(self.client.delete(f'/api/watches/{watch_id}', headers=self.bob).status_code, 404)
        self.assertEqual(self.client.delete(f'/api/alerts/{alert_id}', headers=self.bob).status_code, 404)
        self.assertEqual(len(self.alerts()), 3)

    def test_deleting_a_search_removes_its_alerts(self):
        """Delete the saved search together with the papers it found."""
        watch_id = self.save().get_json()['watch']['id']
        self.assertEqual(self.client.delete(f'/api/watches/{watch_id}', headers=self.alice).status_code, 204)
        self.assertEqual(self.client.get('/api/watches', headers=self.alice).get_json()['items'], [])
        self.assertEqual(self.alerts(), [])

    def test_a_crossref_failure_keeps_the_search_and_reports_the_error(self):
        """A provider outage is recorded on the saved search instead of failing the save."""
        with patch('crossref.recent_works', side_effect=ServiceUnavailable('Crossref is temporarily unavailable.')):
            response = self.save()
        self.assertEqual(response.status_code, 201)
        body = response.get_json()
        self.assertEqual(body['new_alerts'], 0)
        self.assertEqual(body['run_error'], 'Crossref is temporarily unavailable.')
        self.assertEqual(body['watch']['last_error'], 'Crossref is temporarily unavailable.')

    def test_account_deletion_removes_searches_and_alerts(self):
        """Deleting an account leaves no saved searches or alerts behind."""
        self.save()
        response = self.client.delete('/api/auth/account', json={'password': 'correct-horse-battery'},
                                      headers=self.alice)
        self.assertEqual(response.status_code, 204)
        self.assertFalse([path for path in self.store.data if path.startswith('accounts/alice')])


class RecentWorksTest(TestCase):
    """Check the Crossref request behind saved searches."""

    def test_recent_works_filters_by_registration_date_and_paper_types(self):
        """Ask for recent articles, proceedings, and preprints, and drop untitled records."""
        crossref.CACHE.clear()
        works = [{'DOI': '10.1000/A', 'title': ['Fresh result'], 'type': 'journal-article',
                  'container-title': ['Journal of Tests']},
                 {'DOI': '10.1000/b', 'title': [''], 'type': 'journal-article'}]
        with app.app_context(), patch('crossref.get_items', return_value=works) as get_items:
            records = crossref.recent_works('edge computing', '2026-11-01', 10)
        path, params = get_items.call_args.args
        self.assertEqual(path, '/works')
        self.assertEqual(params['query.bibliographic'], 'edge computing')
        self.assertEqual(params['filter'], 'from-created-date:2026-11-01,type:journal-article,'
                                           'type:proceedings-article,type:posted-content')
        self.assertEqual([record['doi'] for record in records], ['10.1000/a'])
        self.assertEqual(records[0]['journal'], 'Journal of Tests')


class SchedulerTest(TestCase):
    """Check that only the configured scheduler identity can run every saved search."""

    def setUp(self):
        crossref.CACHE.clear()
        self.store = FakeFirestore()
        self.enterContext(self.store.install())
        self.client = app.test_client()
        self.alice = seed_account(self.store, 'alice')
        self.bob = seed_account(self.store, 'bob')
        self.enterContext(patch('crossref.recent_works', return_value=[paper(1), paper(2)]))
        self.client.post('/api/watches', json={'query': 'cloud computing'}, headers=self.alice)
        self.client.post('/api/watches', json={'query': 'language models'}, headers=self.bob)
        self.enterContext(patch.dict(os.environ, {'SCHEDULER_SERVICE_ACCOUNT': SCHEDULER,
                                                  'SCHEDULER_AUDIENCE': AUDIENCE}))

    def run_with(self, claims=None, error=None, header='Bearer header.payload.signature'):
        with patch('google.oauth2.id_token.verify_oauth2_token', return_value=claims,
                   side_effect=error) as verify:
            response = self.client.post('/api/internal/watches/run', headers={'Authorization': header})
        return response, verify

    def test_valid_scheduler_token_runs_every_search_and_audits(self):
        """Run both readers' searches and write one audit entry."""
        response, verify = self.run_with({'email': SCHEDULER, 'email_verified': True})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {'ran': 2, 'new_alerts': 0, 'failed': 0, 'skipped': 0})
        self.assertEqual(verify.call_args.kwargs['audience'], AUDIENCE)
        audit = [data for path, data in self.store.data.items() if path.startswith('audit_log/')]
        self.assertEqual(audit[0]['actor'], 'scheduler')
        self.assertEqual(audit[0]['action'], 'scheduled-run')
        self.assertIn('2 saved searches', audit[0]['target'])

    def test_other_identities_and_bad_tokens_are_refused(self):
        """A reader token, a wrong account, or an invalid token never runs the searches."""
        self.assertEqual(self.client.post('/api/internal/watches/run').status_code, 401)
        response, _ = self.run_with({'email': 'someone@example.com', 'email_verified': True})
        self.assertEqual(response.status_code, 403)
        response, _ = self.run_with(error=ValueError('bad signature'))
        self.assertEqual(response.status_code, 401)
        response, _ = self.run_with({'email': SCHEDULER, 'email_verified': True},
                                    header=self.alice['Authorization'].replace('Bearer', 'Basic'))
        self.assertEqual(response.status_code, 401)

    def test_key_fetch_failure_is_a_retryable_503(self):
        """If Google's public keys cannot be fetched, answer 503 so the scheduler retries."""
        from google.auth.exceptions import TransportError
        response, _ = self.run_with(error=TransportError('offline'))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.headers['Retry-After'], '30')

    def test_route_is_off_until_configured(self):
        """Without the scheduler settings the route answers 503 and runs nothing."""
        with patch.dict(os.environ, {'SCHEDULER_SERVICE_ACCOUNT': '', 'SCHEDULER_AUDIENCE': ''}):
            response, verify = self.run_with({'email': SCHEDULER, 'email_verified': True})
        self.assertEqual(response.status_code, 503)
        verify.assert_not_called()

    def test_admin_overview_counts_saved_searches(self):
        """Administrators see the total number of saved searches, not their queries."""
        admin = seed_account(self.store, 'root', role='admin')
        overview = self.client.get('/api/admin/overview', headers=admin).get_json()
        self.assertEqual(overview['saved_searches'], 2)
