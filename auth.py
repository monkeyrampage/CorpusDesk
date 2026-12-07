"""Register accounts and authorize API requests with expiring bearer tokens."""

from datetime import UTC, datetime, timedelta
from functools import wraps
from hashlib import sha256
import json
import re
from secrets import token_urlsafe

from flask import Blueprint, abort, g, request
from google.api_core.exceptions import Conflict
from werkzeug.security import check_password_hash, generate_password_hash

from db import get_db

auth = Blueprint('auth', __name__, url_prefix='/api/auth')
USERNAME = re.compile(r'[a-z0-9_]{3,30}')
TOKEN = re.compile(r'[A-Za-z0-9_-]{43}')
UNKNOWN_USER_HASH = generate_password_hash(token_urlsafe(32), method='scrypt')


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


def credentials():
    """Normalize a username and bound the password input sent to scrypt."""
    data = json_object()
    name, password = data.get('username'), data.get('password')
    if not isinstance(name, str) or not USERNAME.fullmatch(name.lower()):
        abort(400, 'Username must use 3-30 letters, digits, or underscores.')
    if name.startswith('__') and name.endswith('__'):
        abort(400, 'Username must not start and end with two underscores.')
    if not isinstance(password, str) or not 10 <= len(password) <= 128:
        abort(400, 'Password must contain 10-128 characters.')
    return name.lower(), password


@auth.post('/register')
def register():
    """Create a unique account with a salted password hash."""
    name, password = credentials()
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
    if not check_password_hash(password_hash, password) or not account.exists:
        abort(401, 'Invalid username or password.')
    token = token_urlsafe(32)
    expires = datetime.now(UTC) + timedelta(hours=1)
    database.collection('sessions').document(sha256(token.encode()).hexdigest()).create({
        'user': name,
        'expires_at': expires,
    })
    return {'token': token, 'expires_at': expires.isoformat()}


def login_required(view):
    """Resolve the account from a valid token before calling a private route."""
    @wraps(view)
    def wrapped(*args, **kwargs):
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
        return view(*args, **kwargs)

    return wrapped


@auth.post('/logout')
@login_required
def logout():
    """Revoke the current bearer token."""
    g.session.delete()
    return '', 204
