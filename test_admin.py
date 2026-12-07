"""Check administrator authorization, account controls, lockouts, and the audit log."""

from datetime import UTC, datetime, timedelta
from unittest import TestCase

from fake_firestore import FakeFirestore, seed_account, seed_paper
from main import app

PASSWORD = 'correct-horse-battery'


class AdminTest(TestCase):
    """Run the admin routes against an in-memory Firestore with one admin and two readers."""

    def setUp(self):
        self.store = FakeFirestore()
        self.enterContext(self.store.install())
        self.client = app.test_client()
        self.root = seed_account(self.store, 'root', role='admin')
        self.alice = seed_account(self.store, 'alice')
        self.bob = seed_account(self.store, 'bob')
        seed_paper(self.store, 'alice', 'a' * 64, notes='private note')
        seed_paper(self.store, 'alice', 'b' * 64)

    def audit_actions(self):
        return [(entry['actor'], entry['action'], entry['target'])
                for entry in self.client.get('/api/admin/audit', headers=self.root).get_json()['items']]

    def test_readers_get_403_and_the_attempt_is_audited(self):
        """Refuse every admin route to readers and record the denied request."""
        routes = [('get', '/api/admin/overview'), ('get', '/api/admin/users'), ('get', '/api/admin/audit'),
                  ('patch', '/api/admin/users/bob'), ('delete', '/api/admin/lockouts/bob')]
        for method, path in routes:
            with self.subTest(path=path):
                response = getattr(self.client, method)(path, headers=self.alice, json={'disabled': True})
                self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.get('/api/admin/overview').status_code, 401)
        self.assertIn(('alice', 'denied', '/api/admin/overview'), self.audit_actions())

    def test_session_reports_the_role(self):
        """Tell the browser which interface to show."""
        self.assertEqual(self.client.get('/api/auth/session', headers=self.root).get_json()['role'], 'admin')
        self.assertEqual(self.client.get('/api/auth/session', headers=self.alice).get_json()['role'], 'reader')

    def test_overview_and_users_show_counts_but_no_reader_content(self):
        """Report totals and per-account metadata without notes or paper text."""
        overview = self.client.get('/api/admin/overview', headers=self.root).get_json()
        self.assertEqual((overview['accounts'], overview['admins'], overview['papers']), (3, 1, 2))
        self.assertEqual(overview['active_sessions'], 3)
        users = self.client.get('/api/admin/users', headers=self.root)
        alice = next(row for row in users.get_json()['items'] if row['username'] == 'alice')
        self.assertEqual((alice['papers'], alice['role'], alice['disabled']), (2, 'reader', False))
        self.assertNotIn(b'private note', users.data)
        self.assertNotIn(b'password_hash', users.data)

    def test_disabling_ends_sessions_and_blocks_login(self):
        """Revoke a disabled reader's tokens, refuse their login with 403, and allow re-enabling."""
        response = self.client.patch('/api/admin/users/alice', json={'disabled': True}, headers=self.root)
        self.assertEqual(response.get_json(), {'username': 'alice', 'disabled': True})
        self.assertEqual(self.client.get('/api/papers', headers=self.alice).status_code, 401)
        login = self.client.post('/api/auth/login', json={'username': 'alice', 'password': PASSWORD})
        self.assertEqual(login.status_code, 403)
        wrong = self.client.post('/api/auth/login', json={'username': 'alice', 'password': 'not-the-password'})
        self.assertEqual(wrong.status_code, 401)
        self.client.patch('/api/admin/users/alice', json={'disabled': False}, headers=self.root)
        self.assertEqual(self.client.post('/api/auth/login',
                                          json={'username': 'alice', 'password': PASSWORD}).status_code, 200)
        self.assertEqual(self.audit_actions()[:2], [('root', 'enable', 'alice'), ('root', 'disable', 'alice')])

    def test_admins_cannot_change_themselves_or_other_admins(self):
        """Protect the admin's own account and other administrators from these routes."""
        seed_account(self.store, 'deputy', role='admin')
        self.assertEqual(self.client.patch('/api/admin/users/root', json={'disabled': True},
                                           headers=self.root).status_code, 409)
        self.assertEqual(self.client.patch('/api/admin/users/deputy', json={'disabled': True},
                                           headers=self.root).status_code, 409)
        self.assertEqual(self.client.patch('/api/admin/users/nobody', json={'disabled': True},
                                           headers=self.root).status_code, 404)
        self.assertEqual(self.client.patch('/api/admin/users/bob', json={'disabled': 'yes'},
                                           headers=self.root).status_code, 400)

    def test_sign_out_user(self):
        """End every session of a reader."""
        self.assertEqual(self.client.post('/api/admin/users/bob/logout', headers=self.root).status_code, 204)
        self.assertEqual(self.client.get('/api/papers', headers=self.bob).status_code, 401)

    def test_delete_requires_the_admins_password_and_removes_everything(self):
        """Re-authenticate the admin, then delete the reader's account, papers, and sessions."""
        wrong = self.client.delete('/api/admin/users/alice', json={'password': 'not-the-password'},
                                   headers=self.root)
        self.assertEqual(wrong.status_code, 403)
        deleted = self.client.delete('/api/admin/users/alice', json={'password': PASSWORD}, headers=self.root)
        self.assertEqual(deleted.status_code, 204)
        self.assertFalse(any(path.startswith('accounts/alice') for path in self.store.data))
        self.assertEqual(self.client.get('/api/papers', headers=self.alice).status_code, 401)
        self.assertIn(('root', 'delete', 'alice'), self.audit_actions())

    def test_lockouts_can_be_listed_and_cleared(self):
        """Show a locked username and clear its counter so the reader can sign in again."""
        for _ in range(5):
            self.client.post('/api/auth/login', json={'username': 'bob', 'password': 'not-the-password'})
        locked = self.client.post('/api/auth/login', json={'username': 'bob', 'password': PASSWORD})
        self.assertEqual(locked.status_code, 429)
        items = self.client.get('/api/admin/lockouts', headers=self.root).get_json()['items']
        self.assertEqual([(item['username'], item['failures']) for item in items], [('bob', 5)])
        self.assertEqual(self.client.delete('/api/admin/lockouts/bob', headers=self.root).status_code, 204)
        self.assertEqual(self.client.post('/api/auth/login',
                                          json={'username': 'bob', 'password': PASSWORD}).status_code, 200)
        self.assertEqual(self.client.delete('/api/admin/lockouts/bob', headers=self.root).status_code, 404)

    def test_audit_is_newest_first_and_bounded(self):
        """Return recent entries in reverse order and validate the limit."""
        log = self.store.collection('audit_log')
        start = datetime.now(UTC) - timedelta(hours=1)
        for index in range(60):
            log.add({'at': start + timedelta(minutes=index), 'actor': 'root', 'action': 'x', 'target': str(index)})
        items = self.client.get('/api/admin/audit', headers=self.root).get_json()['items']
        self.assertEqual(len(items), 50)
        self.assertEqual(items[0]['target'], '59')
        self.assertEqual(self.client.get('/api/admin/audit?limit=x', headers=self.root).status_code, 400)

    def test_revoked_role_takes_effect_immediately(self):
        """Re-read the role on every admin request."""
        self.store.collection('accounts').document('root').update({'role': 'reader'})
        self.assertEqual(self.client.get('/api/admin/overview', headers=self.root).status_code, 403)
