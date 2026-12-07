"""Saved searches: Crossref queries that rerun on a schedule and collect new papers in an inbox.

A reader saves a query. CorpusDesk runs it at once, and Cloud Scheduler reruns every saved search
daily through POST /api/internal/watches/run. Each run asks Crossref for the most relevant papers
registered since the previous run. Papers the reader has not seen, saved, or dismissed become
alerts in accounts/{username}/alerts, where the reader can save or dismiss them.

The scheduler route is public on the network but accepts only a Google-signed OIDC identity token
issued to the configured scheduler service account for this service's URL.
"""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
import os
import re
from time import monotonic

from flask import Blueprint, abort, current_app, g, request
from google.api_core.exceptions import Conflict, NotFound
from google.cloud.firestore import Increment
from google.cloud.firestore_v1.base_query import FieldFilter
from werkzeug.exceptions import HTTPException

from auth import json_object, login_required
import crossref
from db import get_db

watches = Blueprint('watches', __name__, url_prefix='/api')
WATCH_ID = re.compile(r'[A-Za-z0-9]{20}')
ALERT_ID = re.compile(r'[0-9a-f]{64}')
MAX_WATCHES = 10
MAX_ALERTS = 100
RESULT_ROWS = 10
SEEN_LIMIT = 300
FIRST_RUN_DAYS = 30
SCHEDULED_BUDGET_SECONDS = 120
SCHEDULED_MAX_RUNS = 300


def watch_collection(username):
    """Return one reader's saved searches."""
    return get_db().collection('accounts').document(username).collection('watches')


def alert_collection(username):
    """Return one reader's inbox of newly found papers."""
    return get_db().collection('accounts').document(username).collection('alerts')


def item_id(username, doi):
    """Use the same ID as the saved paper, so an alert and its paper are easy to match."""
    return sha256(f'{username}\0{doi}'.encode()).hexdigest()


def iso(value):
    """Format an optional timestamp."""
    return value.isoformat() if isinstance(value, datetime) else None


def serialize_watch(snapshot):
    """Return a saved search in the API shape."""
    data = snapshot.to_dict() or {}
    return {'id': snapshot.id, 'name': data.get('name', ''), 'query': data.get('query', ''),
            'created_at': iso(data.get('created_at')), 'last_run_at': iso(data.get('last_run_at')),
            'last_found': data.get('last_found', 0), 'runs': data.get('runs', 0),
            'last_error': data.get('last_error')}


def since_date(data, now):
    """Look back to the previous run (with a day of overlap), or 30 days on the first run."""
    last = data.get('last_run_at')
    start = last - timedelta(days=1) if isinstance(last, datetime) else now - timedelta(days=FIRST_RUN_DAYS)
    return start.date().isoformat()


def run_watch(username, reference, data, now):
    """Run one saved search and store unseen results as alerts; return the number of new alerts."""
    try:
        results = crossref.recent_works(data['query'], since_date(data, now), RESULT_ROWS)
    except HTTPException as error:
        # Keep the reader's saved search; record why this run failed.
        reference.update({'last_run_at': now, 'last_found': 0, 'runs': Increment(1),
                          'last_error': error.description})
        raise
    database = get_db()
    seen = [doi for doi in data.get('seen', []) if isinstance(doi, str)]
    candidates = [record for record in results if record['doi'] not in seen]
    papers = database.collection('accounts').document(username).collection('papers')
    saved = {snapshot.id for snapshot in database.get_all(
        [papers.document(item_id(username, record['doi'])) for record in candidates]) if snapshot.exists}
    inbox = alert_collection(username)
    room = MAX_ALERTS - len(list(inbox.list_documents()))
    found = 0
    for record in candidates:
        key = item_id(username, record['doi'])
        if key in saved or found >= room:
            continue
        try:
            inbox.document(key).create({**record, 'watch_id': reference.id, 'watch_name': data.get('name', ''),
                                        'found_at': now})
            found += 1
        except Conflict:
            continue  # Another saved search already found this paper.
    seen = (seen + [record['doi'] for record in results if record['doi'] not in seen])[-SEEN_LIMIT:]
    reference.update({'last_run_at': now, 'last_found': found, 'runs': Increment(1), 'seen': seen,
                      'last_error': None})
    return found


def query_text(data):
    """Validate the Crossref query of a saved search."""
    query = data.get('query')
    if not isinstance(query, str) or not 3 <= len(query.strip()) <= 200:
        abort(400, 'Provide a search query of 3-200 characters.')
    return ' '.join(query.split())


def watch_name(data, query):
    """Use the given name, or the query itself, as the saved search's label."""
    name = data.get('name')
    if name is None or (isinstance(name, str) and not name.strip()):
        return query[:60]
    if not isinstance(name, str) or len(name.strip()) > 60:
        abort(400, 'The name must contain at most 60 characters.')
    return ' '.join(name.split())


def owned_watch(watch_id):
    """Return the signed-in reader's saved search, or 404."""
    if not WATCH_ID.fullmatch(watch_id):
        abort(404, 'Saved search not found.')
    reference = watch_collection(g.user).document(watch_id)
    snapshot = reference.get()
    if not snapshot.exists:
        abort(404, 'Saved search not found.')
    return reference, snapshot


def run_and_report(reference, data):
    """Run a saved search for the signed-in reader and return the response body."""
    try:
        found = run_watch(g.user, reference, data, datetime.now(UTC))
        error = None
    except HTTPException as failure:
        found, error = 0, failure.description
    return {'watch': serialize_watch(reference.get()), 'new_alerts': found, 'run_error': error}


@watches.get('/watches')
@login_required
def list_watches():
    """List the reader's saved searches, oldest first."""
    items = [serialize_watch(snapshot) for snapshot in watch_collection(g.user).stream()]
    return {'items': sorted(items, key=lambda item: item['created_at'] or ''), 'limit': MAX_WATCHES}


@watches.post('/watches')
@login_required
def create_watch():
    """Save a search and run it once immediately, so the inbox fills without waiting a day."""
    data = json_object()
    if data.keys() - {'query', 'name'}:
        abort(400, 'Provide only query and an optional name.')
    query = query_text(data)
    name = watch_name(data, query)
    existing = [serialize_watch(snapshot) for snapshot in watch_collection(g.user).stream()]
    if len(existing) >= MAX_WATCHES:
        abort(409, f'You can keep at most {MAX_WATCHES} saved searches.')
    if any(item['query'].casefold() == query.casefold() for item in existing):
        abort(409, 'You already saved this search.')
    reference = watch_collection(g.user).document()
    record = {'name': name, 'query': query, 'created_at': datetime.now(UTC), 'runs': 0, 'last_found': 0,
              'seen': []}
    reference.create(record)
    body = run_and_report(reference, record)
    return body, 201, {'Location': f'/api/watches/{reference.id}'}


@watches.post('/watches/<watch_id>/run')
@login_required
def run_now(watch_id):
    """Run one saved search immediately."""
    reference, snapshot = owned_watch(watch_id)
    return run_and_report(reference, snapshot.to_dict())


@watches.delete('/watches/<watch_id>')
@login_required
def delete_watch(watch_id):
    """Delete a saved search and the unsaved papers it found."""
    reference, _ = owned_watch(watch_id)
    inbox = alert_collection(g.user)
    for snapshot in inbox.where(filter=FieldFilter('watch_id', '==', watch_id)).stream():
        snapshot.reference.delete()
    reference.delete()
    return '', 204


@watches.get('/alerts')
@login_required
def list_alerts():
    """List newly found papers, newest first, dropping any the reader has since saved."""
    database = get_db()
    snapshots = list(alert_collection(g.user).stream())
    papers = database.collection('accounts').document(g.user).collection('papers')
    saved = {snapshot.id for snapshot in database.get_all(
        [papers.document(snapshot.id) for snapshot in snapshots]) if snapshot.exists}
    items = []
    for snapshot in snapshots:
        if snapshot.id in saved:
            snapshot.reference.delete()
            continue
        data = snapshot.to_dict()
        items.append({'id': snapshot.id, **{key: iso(value) if isinstance(value, datetime) else value
                                            for key, value in data.items()}})
    items.sort(key=lambda item: item.get('found_at') or '', reverse=True)
    return {'items': items, 'limit': MAX_ALERTS}


@watches.delete('/alerts/<alert_id>')
@login_required
def dismiss_alert(alert_id):
    """Dismiss one found paper; its saved search will not suggest it again."""
    if not ALERT_ID.fullmatch(alert_id):
        abort(404, 'New paper not found.')
    try:
        alert_collection(g.user).document(alert_id).delete(option=get_db().write_option(exists=True))
    except NotFound:
        abort(404, 'New paper not found.')
    return '', 204


def verify_scheduler_token():
    """Accept only a Google-signed ID token for this service, issued to the scheduler account."""
    account = os.environ.get('SCHEDULER_SERVICE_ACCOUNT')
    audience = os.environ.get('SCHEDULER_AUDIENCE')
    if not account or not audience:
        abort(503, 'Scheduled runs are not configured on this server.')
    parts = request.headers.get('Authorization', '').split()
    if len(parts) != 2 or parts[0].lower() != 'bearer' or len(parts[1]) > 4096:
        abort(401, 'A Google identity token is required.')
    from google.auth.exceptions import TransportError
    from google.auth.transport import requests as google_requests
    from google.oauth2 import id_token
    try:
        claims = id_token.verify_oauth2_token(parts[1], google_requests.Request(), audience=audience)
    except ValueError:
        abort(401, 'The identity token is invalid or expired.')
    except TransportError:
        abort(503, "Google's signing keys could not be fetched. Retry shortly.", retry_after=30)
    if claims.get('email') != account or claims.get('email_verified') is not True:
        abort(403, 'This identity may not run saved searches.')


@watches.post('/internal/watches/run')
def scheduled_run():
    """Rerun every saved search, least recently run first, within a fixed time budget."""
    verify_scheduler_token()
    database, started = get_db(), monotonic()
    snapshots = sorted(database.collection_group('watches').stream(),
                       key=lambda snapshot: iso((snapshot.to_dict() or {}).get('last_run_at')) or '')
    ran = found = failed = 0
    for snapshot in snapshots[:SCHEDULED_MAX_RUNS]:
        if monotonic() - started > SCHEDULED_BUDGET_SECONDS:
            break
        username = snapshot.reference.parent.parent.id
        try:
            found += run_watch(username, snapshot.reference, snapshot.to_dict(), datetime.now(UTC))
        except HTTPException:
            failed += 1
        ran += 1
    skipped = len(snapshots) - ran
    database.collection('audit_log').add({
        'at': datetime.now(UTC), 'actor': 'scheduler', 'action': 'scheduled-run',
        'target': f'{ran} saved searches and found {found} new papers'
                  + (f' ({failed} failed)' if failed else '') + (f', {skipped} left for the next run' if skipped else ''),
    })
    current_app.logger.info('Scheduled run: %s searches, %s new papers, %s failed', ran, found, failed)
    return {'ran': ran, 'new_alerts': found, 'failed': failed, 'skipped': skipped}
