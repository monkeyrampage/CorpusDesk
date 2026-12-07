"""Administrator routes: service overview, account status, lockouts, and an audit log.

Administrators see account metadata and counts, never another reader's papers, notes, or
summaries. The admin role itself can only be granted in Firestore (scripts/set_role.py), so no
API route can promote an account.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

from flask import Blueprint, abort, g, request
from google.cloud import firestore
from google.cloud.firestore_v1.base_query import FieldFilter

from auth import (LOGIN_LIMIT, USERNAME, admin_required, confirm_password, fields, json_object,
                  purge_account, revoke_sessions)
from db import get_db

admin = Blueprint('admin', __name__, url_prefix='/api/admin')
USER_LIMIT = 200
AUDIT_LIMIT = 50


def audit(action, target):
    """Record an administrator action with who did it and when."""
    get_db().collection('audit_log').add({
        'at': datetime.now(UTC), 'actor': g.user, 'action': action, 'target': target,
    })


def iso(value):
    """Format an optional timestamp."""
    return value.isoformat() if isinstance(value, datetime) else None


def paper_count(account):
    """Count one account's papers with a Firestore aggregation, without reading them."""
    return int(account.collection('papers').count().get()[0][0].value)


def active_sessions(database, now):
    """Count unexpired sessions per user from one query."""
    counts = {}
    query = database.collection('sessions').where(filter=FieldFilter('expires_at', '>', now))
    for snapshot in query.stream():
        user = fields(snapshot).get('user')
        counts[user] = counts.get(user, 0) + 1
    return counts


def locked_usernames(database, now):
    """List usernames whose current failed-login window has reached the limit."""
    locked = []
    query = database.collection('login_failures').where(filter=FieldFilter('expires_at', '>', now))
    for snapshot in query.stream():
        data = fields(snapshot)
        if data.get('count', 0) >= LOGIN_LIMIT:
            locked.append({'username': snapshot.id.rsplit('-', 1)[0], 'failures': data['count'],
                           'until': iso(data.get('expires_at')), 'counter': snapshot.id})
    return sorted(locked, key=lambda item: item['username'])


def account_rows(database, now):
    """Describe every account (up to the limit) with paper and active-session counts."""
    snapshots = list(database.collection('accounts').limit(USER_LIMIT).stream())
    sessions = active_sessions(database, now)
    with ThreadPoolExecutor(max_workers=8) as pool:
        papers = list(pool.map(lambda snapshot: paper_count(snapshot.reference), snapshots))
    rows = []
    for snapshot, count in zip(snapshots, papers):
        data = fields(snapshot)
        rows.append({
            'username': snapshot.id,
            'role': 'admin' if data.get('role') == 'admin' else 'reader',
            'disabled': data.get('disabled') is True,
            'created_at': iso(data.get('created_at')),
            'last_login_at': iso(data.get('last_login_at')),
            'papers': count,
            'active_sessions': sessions.get(snapshot.id, 0),
        })
    return sorted(rows, key=lambda row: row['created_at'] or '', reverse=True)


@admin.get('/overview')
@admin_required
def overview():
    """Summarize accounts, papers, sessions, lockouts, and today's AI usage."""
    database, now = get_db(), datetime.now(UTC)
    rows = account_rows(database, now)
    week_ago = (now - timedelta(days=7)).isoformat()
    today = database.collection('usage_counters').document(f'summaries-all-{now.date().isoformat()}').get()
    return {
        'accounts': len(rows),
        'admins': sum(row['role'] == 'admin' for row in rows),
        'disabled': sum(row['disabled'] for row in rows),
        'signups_7d': sum((row['created_at'] or '') >= week_ago for row in rows),
        'papers': sum(row['papers'] for row in rows),
        'active_sessions': sum(row['active_sessions'] for row in rows),
        'locked_usernames': len(locked_usernames(database, now)),
        'summaries_today': fields(today).get('count', 0),
        'saved_searches': int(database.collection_group('watches').count().get()[0][0].value),
    }


@admin.get('/users')
@admin_required
def users():
    """List accounts with status and counts, newest first."""
    return {'items': account_rows(get_db(), datetime.now(UTC)), 'limit': USER_LIMIT}


def target_account(name):
    """Resolve another reader's account; administrators cannot act on themselves or each other."""
    if not USERNAME.fullmatch(name):
        abort(404, 'Account not found.')
    if name == g.user:
        abort(409, 'Use the Account panel to change your own account.')
    reference = get_db().collection('accounts').document(name)
    snapshot = reference.get()
    if not snapshot.exists:
        abort(404, 'Account not found.')
    if fields(snapshot).get('role') == 'admin':
        abort(409, 'Administrator accounts can only be changed in the Firestore console.')
    return reference


@admin.patch('/users/<name>')
@admin_required
def set_disabled(name):
    """Disable or re-enable a reader; disabling also ends every session at once."""
    data = json_object()
    if set(data) != {'disabled'} or not isinstance(data['disabled'], bool):
        abort(400, 'Provide only disabled as true or false.')
    reference = target_account(name)
    reference.update({'disabled': data['disabled']})
    if data['disabled']:
        revoke_sessions(get_db(), name)
    audit('disable' if data['disabled'] else 'enable', name)
    return {'username': name, 'disabled': data['disabled']}


@admin.post('/users/<name>/logout')
@admin_required
def sign_out_user(name):
    """End every session of a reader."""
    target_account(name)
    revoke_sessions(get_db(), name)
    audit('sign-out', name)
    return '', 204


@admin.delete('/users/<name>')
@admin_required
def delete_user(name):
    """Delete a reader's account and data after the administrator re-enters their password."""
    data = json_object()
    if set(data) != {'password'}:
        abort(400, 'Confirm with your own password.')
    database = get_db()
    target_account(name)
    confirm_password(database, data['password'])
    purge_account(database, name)
    audit('delete', name)
    return '', 204


@admin.get('/lockouts')
@admin_required
def lockouts():
    """List usernames currently locked by failed sign-ins."""
    return {'items': locked_usernames(get_db(), datetime.now(UTC))}


@admin.delete('/lockouts/<name>')
@admin_required
def unlock(name):
    """Clear a username's current failed-login counters."""
    if not USERNAME.fullmatch(name):
        abort(404, 'No lockout for this username.')
    database, now = get_db(), datetime.now(UTC)
    counters = [item['counter'] for item in locked_usernames(database, now) if item['username'] == name]
    if not counters:
        abort(404, 'No lockout for this username.')
    for counter in counters:
        database.collection('login_failures').document(counter).delete()
    audit('unlock', name)
    return '', 204


@admin.get('/audit')
@admin_required
def audit_log():
    """Return the most recent administrator actions and denied admin requests."""
    try:
        limit = min(AUDIT_LIMIT, max(1, int(request.args.get('limit', AUDIT_LIMIT))))
    except ValueError:
        abort(400, 'limit must be a positive integer.')
    query = (get_db().collection('audit_log')
             .order_by('at', direction=firestore.Query.DESCENDING).limit(limit))
    items = []
    for snapshot in query.stream():
        data = fields(snapshot)
        items.append({'at': iso(data.get('at')), 'actor': data.get('actor'),
                      'action': data.get('action'), 'target': data.get('target')})
    return {'items': items}
