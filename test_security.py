"""Verify login throttling, account security routes, tags, and response headers."""

from datetime import UTC, datetime, timedelta
from unittest import TestCase
from unittest.mock import Mock, patch

from google.cloud.firestore import Increment
from werkzeug.security import check_password_hash, generate_password_hash

from main import app

TOKEN = 't' * 43
AUTHORIZATION = {'Authorization': f'Bearer {TOKEN}'}
PASSWORD = 'correct-horse-battery'
PAPER_ID = 'b' * 64


def snapshot(fields=None):
    """Build a Firestore snapshot stub that exists only when fields are given."""
    result = Mock()
    result.exists = fields is not None
    result.get.side_effect = (fields or {}).__getitem__
    result.to_dict.return_value = fields
    result.id = PAPER_ID
    return result


class FakeDatabase:
    """Route collection and document lookups to stubs that each test can inspect."""

    def __init__(self, *, account=None, failures=None, sessions=0):
        self.documents = {}
        self.batch_deletes = []
        self.account_fields = account
        self.failure_fields = failures
        self.session_refs = [Mock(name=f'session-{index}') for index in range(sessions)]
        self.paper_refs = [Mock(name='paper-1'), Mock(name='paper-2')]

    def document(self, collection, name):
        """Create one stable reference per path so calls can be asserted later."""
        key = (collection, name)
        if key not in self.documents:
            reference = Mock(name=f'{collection}/{name}')
            if collection == 'accounts':
                reference.get.return_value = snapshot(self.account_fields)
                children = {name: Mock(name=name) for name in ('papers', 'collections', 'watches', 'alerts')}
                for name, child in children.items():
                    child.list_documents.return_value = self.paper_refs if name == 'papers' else []
                reference.collection.side_effect = children.__getitem__
            elif collection == 'login_failures':
                reference.get.return_value = snapshot(self.failure_fields)
            elif collection == 'sessions':
                reference.get.return_value = snapshot({
                    'user': 'alice', 'expires_at': datetime.now(UTC) + timedelta(minutes=30),
                })
            self.documents[key] = reference
        return self.documents[key]

    def collection(self, name):
        """Return a collection stub with document lookup and a session query."""
        collection = Mock(name=name)
        collection.document.side_effect = lambda key: self.document(name, key)
        query = collection.where.return_value
        query.stream.return_value = [Mock(reference=ref) for ref in self.session_refs]
        return collection

    def batch(self):
        """Record deleted references when the batch commits."""
        batch, pending = Mock(), []
        batch.delete.side_effect = pending.append
        batch.commit.side_effect = lambda: self.batch_deletes.extend(pending)
        return batch

    def counter(self):
        """Return the single failure counter reference that the request used."""
        return next(ref for (collection, _), ref in self.documents.items()
                    if collection == 'login_failures')


class SecurityTest(TestCase):
    """Exercise authentication hardening without a live Firestore database."""

    def setUp(self):
        """Use one fake database for both the auth and papers modules."""
        self.client = app.test_client()

    def use(self, database):
        """Patch both modules to read and write through the given fake database."""
        self.enterContext(patch('auth.get_db', return_value=database))
        self.enterContext(patch('papers.get_db', return_value=database))
        return database

    def account(self, **kwargs):
        """Create a fake database holding Alice's account with a known password."""
        hashed = generate_password_hash(PASSWORD, method='scrypt')
        return self.use(FakeDatabase(account={'password_hash': hashed}, **kwargs))

    def test_registration_rejects_a_password_containing_the_username(self):
        """Stop the most guessable password before anything is stored."""
        with patch('auth.get_db') as database:
            response = self.client.post('/api/auth/register', json={
                'username': 'alice', 'password': 'Alice-2026-pass',
            })
        self.assertEqual(response.status_code, 400)
        database.assert_not_called()

    def test_failed_login_increments_the_expiring_counter(self):
        """Count a wrong password in the current window and still return 401."""
        database = self.account()
        response = self.client.post('/api/auth/login', json={
            'username': 'alice', 'password': 'wrong-password-1',
        })
        self.assertEqual(response.status_code, 401)
        fields = database.counter().set.call_args.args[0]
        self.assertIsInstance(fields['count'], Increment)
        self.assertGreater(fields['expires_at'], datetime.now(UTC))
        self.assertEqual(database.counter().set.call_args.kwargs, {'merge': True})

    def test_locked_name_gets_429_before_password_is_checked(self):
        """Refuse further guesses during the window, even with the right password."""
        self.account(failures={'count': 5})
        with patch('auth.check_password_hash') as checker:
            response = self.client.post('/api/auth/login', json={
                'username': 'alice', 'password': PASSWORD,
            })
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.get_json()['status'], 429)
        self.assertTrue(0 < int(response.headers['Retry-After']) <= 900)
        checker.assert_not_called()

    def test_successful_login_creates_a_session_and_keeps_the_counter(self):
        """Issue a token without recording a failure."""
        database = self.account(failures={'count': 2})
        response = self.client.post('/api/auth/login', json={
            'username': 'alice', 'password': PASSWORD,
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.get_json()['token']), 43)
        database.counter().set.assert_not_called()

    def test_session_info_reports_the_signed_in_account(self):
        """Let the browser show who is signed in and when the token expires."""
        self.use(FakeDatabase())
        response = self.client.get('/api/auth/session', headers=AUTHORIZATION)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['username'], 'alice')
        self.assertIn('expires_at', response.get_json())

    def test_logout_all_revokes_every_session_of_the_account(self):
        """Delete all session documents returned by the user query."""
        database = self.use(FakeDatabase(sessions=3))
        response = self.client.post('/api/auth/logout-all', headers=AUTHORIZATION)
        self.assertEqual(response.status_code, 204)
        self.assertEqual(database.batch_deletes, database.session_refs)

    def test_password_change_validates_input_before_checking_the_password(self):
        """Reject malformed requests without spending a login attempt."""
        bodies = [
            {'current_password': PASSWORD},
            {'current_password': PASSWORD, 'new_password': 'short'},
            {'current_password': PASSWORD, 'new_password': 'my-alice-password'},
            {'current_password': PASSWORD, 'new_password': PASSWORD},
            {'current_password': PASSWORD, 'new_password': 'another-secret-1', 'extra': 1},
        ]
        self.account()
        with patch('auth.check_password') as checker:
            for body in bodies:
                with self.subTest(body=body):
                    response = self.client.post('/api/auth/password', json=body,
                                                headers=AUTHORIZATION)
                    self.assertEqual(response.status_code, 400)
        checker.assert_not_called()

    def test_password_change_with_wrong_current_password_is_forbidden(self):
        """Return 403 so the browser keeps the still-valid session."""
        database = self.account(sessions=2)
        response = self.client.post('/api/auth/password', headers=AUTHORIZATION, json={
            'current_password': 'not-my-password', 'new_password': 'another-secret-1',
        })
        self.assertEqual(response.status_code, 403)
        self.assertEqual(database.batch_deletes, [])
        database.document('accounts', 'alice').update.assert_not_called()

    def test_password_change_stores_a_new_hash_and_revokes_sessions(self):
        """Hash the new password with scrypt and sign out every device."""
        database = self.account(sessions=2)
        response = self.client.post('/api/auth/password', headers=AUTHORIZATION, json={
            'current_password': PASSWORD, 'new_password': 'another-secret-1',
        })
        self.assertEqual(response.status_code, 204)
        fields = database.document('accounts', 'alice').update.call_args.args[0]
        self.assertTrue(fields['password_hash'].startswith('scrypt:'))
        self.assertTrue(check_password_hash(fields['password_hash'], 'another-secret-1'))
        self.assertEqual(database.batch_deletes, database.session_refs)

    def test_account_deletion_requires_the_password(self):
        """Keep the account and papers when the confirmation password is wrong."""
        database = self.account(sessions=1)
        response = self.client.delete('/api/auth/account', headers=AUTHORIZATION,
                                      json={'password': 'not-my-password'})
        self.assertEqual(response.status_code, 403)
        database.document('accounts', 'alice').delete.assert_not_called()
        self.assertEqual(database.batch_deletes, [])

    def test_account_deletion_removes_sessions_papers_and_account(self):
        """Erase everything stored for the account after re-authentication."""
        database = self.account(sessions=2)
        response = self.client.delete('/api/auth/account', headers=AUTHORIZATION,
                                      json={'password': PASSWORD})
        self.assertEqual(response.status_code, 204)
        self.assertEqual(database.batch_deletes, database.session_refs + database.paper_refs)
        database.document('accounts', 'alice').delete.assert_called_once()

    def test_security_headers_apply_to_every_response(self):
        """Send the browser hardening headers on health, API, and asset responses."""
        self.use(FakeDatabase())
        for path in ['/', '/api/papers', '/assets/corpusdesk/app.js']:
            with self.subTest(path=path), self.client.get(path) as response:
                self.assertIn('max-age=31536000', response.headers['Strict-Transport-Security'])
                self.assertEqual(response.headers['Referrer-Policy'], 'no-referrer')
                self.assertEqual(response.headers['X-Frame-Options'], 'DENY')
                self.assertEqual(response.headers['Cross-Origin-Opener-Policy'], 'same-origin')


class TagTest(TestCase):
    """Check tag validation and the tag filter on the reading list."""

    def setUp(self):
        """Serve one saved paper tagged 'thesis' to an authenticated reader."""
        self.client = app.test_client()
        database = FakeDatabase()
        self.paper = database.document('accounts', 'alice').collection('papers').document.return_value
        self.paper.get.return_value = snapshot({
            'doi': '10.1000/x', 'status': 'to_read', 'notes': '', 'tags': ['thesis'],
            'created_at': datetime.now(UTC),
        })
        papers = database.document('accounts', 'alice').collection('papers')
        papers.stream.return_value = [self.paper.get.return_value]
        self.enterContext(patch('auth.get_db', return_value=database))
        self.enterContext(patch('papers.get_db', return_value=database))

    def test_tags_are_normalized_and_deduplicated(self):
        """Store lowercase tags once, in their first order."""
        response = self.client.patch(f'/api/papers/{PAPER_ID}', headers=AUTHORIZATION,
                                     json={'tags': [' Thesis ', 'cloud-2026', 'thesis']})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.paper.update.call_args.args[0]['tags'], ['thesis', 'cloud-2026'])

    def test_invalid_tags_are_rejected(self):
        """Refuse non-lists, bad characters, empty tags, and more than eight tags."""
        for tags in ['thesis', ['bad tag'], [''], [7], [f't{index}' for index in range(9)]]:
            with self.subTest(tags=tags):
                response = self.client.patch(f'/api/papers/{PAPER_ID}', headers=AUTHORIZATION,
                                             json={'tags': tags})
                self.assertEqual(response.status_code, 400)
        self.paper.update.assert_not_called()

    def test_list_filters_by_tag(self):
        """Return only papers carrying the requested tag, and validate the filter."""
        matching = self.client.get('/api/papers?tag=thesis', headers=AUTHORIZATION)
        other = self.client.get('/api/papers?tag=cloud', headers=AUTHORIZATION)
        invalid = self.client.get('/api/papers?tag=Bad%20Tag', headers=AUTHORIZATION)
        self.assertEqual(len(matching.get_json()['items']), 1)
        self.assertEqual(other.get_json()['items'], [])
        self.assertEqual(invalid.status_code, 400)
