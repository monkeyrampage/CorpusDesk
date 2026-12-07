"""Register accounts, authorize API requests, and manage account security."""

from datetime import UTC, datetime, timedelta
from functools import wraps
from hashlib import sha256
import json
import re
from secrets import token_urlsafe

from flask import Blueprint, abort, g, request
from google.api_core.exceptions import Conflict
from google.cloud.firestore import Increment
from google.cloud.firestore_v1.base_query import FieldFilter
from werkzeug.exceptions import TooManyRequests
from werkzeug.security import check_password_hash, generate_password_hash

from db import get_db

auth = Blueprint('auth', __name__, url_prefix='/api/auth')
USERNAME = re.compile(r'[a-z0-9_]{3,30}')
TOKEN = re.compile(r'[A-Za-z0-9_-]{43}')
UNKNOWN_USER_HASH = generate_password_hash(token_urlsafe(32), method='scrypt')
SESSION_LIFETIME = timedelta(hours=1)
LOGIN_LIMIT = 5
LOGIN_WINDOW = timedelta(minutes=15)
BATCH_SIZE = 400


def json_object():
    """Require a JSON object before route-specific field validation."""
    data = request.get_json()
    if not isinstance(data, dict):
        abort(400, 'Request body must be a JSON object.')
    try:
        json.dumps(data, ensure_ascii=False).encode('utf-8')
    except UnicodeEncodeError:
        abort(400, 'Request body contains invalid Unicode text.')
    return data


def valid_password(value, field='Password'):
    """Bound the password input sent to scrypt."""
    if not isinstance(value, str) or not 10 <= len(value) <= 128:
        abort(400, f'{field} must contain 10-128 characters.')
    return value


def new_password(name, value, field='Password'):
    """Apply the password rules for a new secret without changing login behaviour."""
    valid_password(value, field)
    if name in value.lower():
        abort(400, f'{field} must not contain the username.')
    return value


def credentials():
    """Normalize a username and bound the password input sent to scrypt."""
    data = json_object()
    name, password = data.get('username'), data.get('password')
    if not isinstance(name, str) or not USERNAME.fullmatch(name.lower()):
        abort(400, 'Username must use 3-30 letters, digits, or underscores.')
    if name.startswith('__') and name.endswith('__'):
        abort(400, 'Username must not start and end with two underscores.')
    return name.lower(), valid_password(password)


def failure_counter(database, name, now):
    """Return the fixed-window document that counts failed password checks for a name."""
    window = int(now.timestamp() // LOGIN_WINDOW.total_seconds())
    ends = datetime.fromtimestamp((window + 1) * LOGIN_WINDOW.total_seconds(), UTC)
    return database.collection('login_failures').document(f'{name}-{window}'), ends


def check_password(database, name, password, password_hash):
    """Verify a password while limiting guesses to LOGIN_LIMIT per name and window."""
    now = datetime.now(UTC)
    counter, ends = failure_counter(database, name, now)
    attempts = counter.get()
    if attempts.exists and attempts.get('count') >= LOGIN_LIMIT:
        wait = max(1, int((ends - now).total_seconds()))
        raise TooManyRequests(f'Too many failed attempts. Try again in {-(-wait // 60)} minutes.',
                              retry_after=wait)
    if check_password_hash(password_hash, password):
        return True
    # The expiry field lets a Firestore TTL policy delete old counters.
    counter.set({'count': Increment(1), 'expires_at': ends}, merge=True)
    return False


def delete_all(database, references):
    """Delete document references in bounded write batches."""
    batch, pending = database.batch(), 0
    for reference in references:
        batch.delete(reference)
        pending += 1
        if pending == BATCH_SIZE:
            batch.commit()
            batch, pending = database.batch(), 0
    if pending:
        batch.commit()


def revoke_sessions(database, name):
    """Delete every session that belongs to the named account."""
    query = database.collection('sessions').where(filter=FieldFilter('user', '==', name))
    delete_all(database, (snapshot.reference for snapshot in query.stream()))


@auth.post('/register')
def register():
    """Create a unique account with a salted password hash."""
    name, password = credentials()
    new_password(name, password)
    account = get_db().collection('accounts').document(name)
    try:
        account.create({
            'password_hash': generate_password_hash(password, method='scrypt'),
            'created_at': datetime.now(UTC),
        })
    except Conflict:
        abort(409, 'Username is already registered.')
    return {'username': name}, 201


@auth.post('/login')
def login():
    """Verify the password and return a fresh bearer token once."""
    name, password = credentials()
    database = get_db()
    account = database.collection('accounts').document(name).get()
    password_hash = account.get('password_hash') if account.exists else UNKNOWN_USER_HASH
    if not check_password(database, name, password, password_hash) or not account.exists:
        abort(401, 'Invalid username or password.')
    token = token_urlsafe(32)
    expires = datetime.now(UTC) + SESSION_LIFETIME
    database.collection('sessions').document(sha256(token.encode()).hexdigest()).create({
        'user': name,
        'expires_at': expires,
    })
    return {'token': token, 'expires_at': expires.isoformat()}


def login_required(view):
    """Resolve the account from a valid token before calling a private route."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        """Reject a missing, malformed, unknown, or expired token with 401."""
        parts = request.headers.get('Authorization', '').split()
        if len(parts) != 2 or parts[0].lower() != 'bearer' or not TOKEN.fullmatch(parts[1]):
            abort(401, 'A valid bearer token is required.')
        digest = sha256(parts[1].encode()).hexdigest()
        session = get_db().collection('sessions').document(digest)
        snapshot = session.get()
        if not snapshot.exists or snapshot.get('expires_at') <= datetime.now(UTC):
            abort(401, 'Invalid or expired token.')
        g.user = snapshot.get('user')
        g.session = session
        g.expires_at = snapshot.get('expires_at')
        return view(*args, **kwargs)

    return wrapped


def confirm_password(database, password):
    """Re-check the signed-in user's password before a sensitive account change."""
    if not isinstance(password, str) or not password:
        abort(400, 'Confirm the request with your current password.')
    account = database.collection('accounts').document(g.user)
    snapshot = account.get()
    if not snapshot.exists:
        abort(401, 'Invalid or expired token.')
    # 403 keeps the session valid: the token is fine, but the confirmation failed.
    if not check_password(database, g.user, password[:128], snapshot.get('password_hash')):
        abort(403, 'The current password is incorrect.')
    return account


@auth.get('/session')
@login_required
def session_info():
    """Report the signed-in account and when the current token expires."""
    return {'username': g.user, 'expires_at': g.expires_at.isoformat()}


@auth.post('/logout')
@login_required
def logout():
    """Revoke the current bearer token."""
    g.session.delete()
    return '', 204


@auth.post('/logout-all')
@login_required
def logout_all():
    """Revoke every bearer token issued to the current account."""
    revoke_sessions(get_db(), g.user)
    return '', 204


@auth.post('/password')
@login_required
def change_password():
    """Replace the password after re-authentication, then sign out every session."""
    data = json_object()
    if set(data) != {'current_password', 'new_password'}:
        abort(400, 'Provide only current_password and new_password.')
    password = new_password(g.user, data['new_password'], 'New password')
    if password == data['current_password']:
        abort(400, 'New password must differ from the current password.')
    database = get_db()
    account = confirm_password(database, data['current_password'])
    account.update({
        'password_hash': generate_password_hash(password, method='scrypt'),
        'password_changed_at': datetime.now(UTC),
    })
    revoke_sessions(database, g.user)
    return '', 204


@auth.delete('/account')
@login_required
def delete_account():
    """Delete the account, its saved papers, and its sessions after re-authentication."""
    data = json_object()
    if set(data) != {'password'}:
        abort(400, 'Provide only password.')
    database = get_db()
    account = confirm_password(database, data['password'])
    revoke_sessions(database, g.user)
    papers = account.collection('papers').list_documents()
    delete_all(database, papers)
    account.delete()
    return '', 204
