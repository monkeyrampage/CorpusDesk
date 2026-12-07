"""Search Crossref and manage each authenticated reader's saved papers."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from hashlib import sha256
import re

from flask import Blueprint, Response, abort, current_app, g, request
from google.api_core.exceptions import Conflict, FailedPrecondition, NotFound
from google.cloud.firestore_v1.base_query import FieldFilter
from werkzeug.exceptions import HTTPException

from auth import json_object, login_required
import crossref
from db import get_db
from library import COLLECTION_ID, compact, enrichment_changes, normalize_collections, search_records

papers = Blueprint('papers', __name__, url_prefix='/api')
STATUSES = ('to_read', 'reading', 'read')
PAPER_ID = re.compile(r'[0-9a-f]{64}')
PREVIEW_LIMIT = 10
TAG = re.compile(r'[a-z0-9][a-z0-9-]{0,29}')
MAX_TAGS = 8


def my_papers():
    """Limit every database operation to the account identified by the token."""
    return get_db().collection('accounts').document(g.user).collection('papers')


def serialize(snapshot):
    """Return stored fields with the ID and ISO 8601 timestamps."""
    return serialize_record(snapshot.id, snapshot.to_dict())


def serialize_record(paper_id, record):
    """Convert a new or stored record to the shared API response shape."""
    return {'id': paper_id, **{
        key: value.isoformat() if isinstance(value, datetime) else value
        for key, value in record.items()
    }}


def owned_document(paper_id):
    """Return a path for a valid item ID within the current user's queue."""
    if not PAPER_ID.fullmatch(paper_id):
        abort(404, 'Paper not found.')
    return my_papers().document(paper_id)


def read_existing(document):
    """Read a saved record or reject an ID missing from the current user's queue."""
    result = document.get()
    if not result.exists:
        abort(404, 'Paper not found.')
    return serialize(result)


def normalize_tags(value):
    """Return unique lowercase tags, or reject a list that does not fit the tag rules."""
    if not isinstance(value, list) or len(value) > MAX_TAGS:
        abort(400, f'Tags must be a list of at most {MAX_TAGS} entries.')
    tags = []
    for item in value:
        tag = item.strip().lower() if isinstance(item, str) else ''
        if not TAG.fullmatch(tag):
            abort(400, 'Each tag must use 1-30 lowercase letters, digits, or hyphens.')
        if tag not in tags:
            tags.append(tag)
    return tags


def reference_for(doi):
    """Derive a path-safe, account-specific document ID for one DOI."""
    key = sha256(f'{g.user}\0{doi}'.encode()).hexdigest()
    return my_papers().document(key)


@papers.get('/search')
@login_required
def search():
    """Return a small live Crossref result set for the query."""
    query = request.args.get('q', '').strip()
    try:
        rows = int(request.args.get('rows', '5'))
    except ValueError:
        abort(400, 'rows must be a positive integer.')
    if not 1 <= len(query) <= 200 or rows < 1:
        abort(400, 'Provide a 1-200 character query and positive rows.')
    return {'query': query, 'items': crossref.search(query, min(rows, 10))}


@papers.get('/journals')
@login_required
def search_journals():
    """Resolve a journal name to a bounded selection of Crossref journals."""
    query = request.args.get('q', '').strip()
    if not 1 <= len(query) <= 200:
        abort(400, 'Provide a 1-200 character journal query.')
    return {'items': crossref.search_journals(query)}


def publication_date(parameter):
    """Validate and return an optional calendar date in YYYY-MM-DD form."""
    value = request.args.get(parameter, '').strip()
    if not value:
        return value
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        abort(400, f'{parameter} must be a valid date in YYYY-MM-DD format.')
    if value != parsed.isoformat():
        abort(400, f'{parameter} must be a valid date in YYYY-MM-DD format.')
    return value


@papers.get('/journals/<issn>/works')
@login_required
def journal_works(issn):
    """Screen Crossref metadata for the selected journal and publication dates."""
    issn = crossref.normalize_issn(issn)
    if issn is None:
        abort(400, 'Provide a hyphenated ISSN.')
    query = request.args.get('q', '').strip()
    if len(query) > 200:
        abort(400, 'Use at most 200 characters for the metadata query.')
    start, end = publication_date('from'), publication_date('to')
    if start and end and start > end:
        abort(400, 'The start date must be on or before the end date.')
    exclusions = [phrase.strip().casefold() for phrase in request.args.get('exclude', '').split(',')
                  if phrase.strip()]
    return {'items': crossref.journal_works(issn, query, start, end, exclusions)}


def fetch_preview(app, doi):
    """Give each Crossref lookup the Flask context used for logging and errors."""
    with app.app_context():
        return crossref.fetch(doi, include_publication=True)


def saved_previews(dois):
    """Reuse this account's saved metadata without returning reading state or notes."""
    if not dois:
        return {}
    fields = ('doi', 'title', 'authors', 'year', 'url', 'source', 'journal', 'type')
    documents = [reference_for(doi) for doi in dois]
    results = {}
    for snapshot in get_db().get_all(documents):
        if snapshot.exists:
            record = snapshot.to_dict()
            if record.get('doi') in dois:
                results[record['doi']] = {field: record[field] for field in fields if field in record}
    return results


@papers.post('/papers/preview')
@login_required
def preview():
    """Resolve up to ten DOI inputs with per-input errors and no queue writes."""
    data = json_object()
    inputs = data.get('dois')
    if set(data) != {'dois'} or not isinstance(inputs, list) or len(inputs) > PREVIEW_LIMIT:
        abort(400, f'Provide only a dois array with at most {PREVIEW_LIMIT} entries.')

    seen = set()
    entries = []
    duplicates = 0
    for value in inputs:
        doi = crossref.normalize_doi(value)
        if doi in seen:
            duplicates += 1
            continue
        if doi is not None:
            seen.add(doi)
        entries.append((value, doi))

    app = current_app._get_current_object()
    saved = saved_previews(seen)
    items, errors = [], []
    with ThreadPoolExecutor(max_workers=3) as executor:
        lookups = {doi: executor.submit(fetch_preview, app, doi) for doi in seen if doi not in saved}
        for value, doi in entries:
            if doi is None:
                errors.append({'input': value, 'error': 'Provide a valid DOI or doi.org URL.'})
            elif doi in saved:
                items.append(saved[doi])
            else:
                try:
                    items.append(lookups[doi].result())
                except HTTPException as error:
                    errors.append({'input': value, 'error': error.description})
    return {'items': items, 'errors': errors, 'duplicates': duplicates}


@papers.post('/papers')
@login_required
def create():
    """Import a DOI from Crossref once per account without overwriting user work."""
    data = json_object()
    doi = crossref.normalize_doi(data.get('doi'))
    if doi is None or set(data) != {'doi'}:
        abort(400, 'Provide only a valid DOI.')
    document = reference_for(doi)
    saved = document.get()
    if saved.exists:
        return serialize(saved), 200
    metadata = crossref.fetch(doi, include_publication=True, include_abstract=True)
    if metadata.get('abstract'):
        metadata['abstract_source'] = 'Crossref'
    else:
        metadata.pop('abstract', None)
    now = datetime.now(UTC)
    record = {**metadata, 'status': 'to_read', 'notes': '', 'tags': [], 'collections': [],
              'created_at': now, 'updated_at': now}
    try:
        document.create(record)
    except Conflict:
        saved = document.get()
        if not saved.exists:
            abort(409, 'Paper changed during import. Retry the request.')
        return serialize(saved), 200
    return serialize_record(document.id, record), 201, {'Location': f'/api/papers/{document.id}'}


@papers.get('/papers')
@login_required
def list_papers():
    """List or search the reader's papers, filtered by status, tag, and collection.

    Without q, items are newest first. With q, every term must appear in the title, authors,
    tags, topics, journal, notes, AI summary, abstract, or DOI, and items are ranked by relevance.
    List items omit the abstract and summary text; GET /api/papers/<id> returns them.
    """
    status, tag = request.args.get('status'), request.args.get('tag')
    collection, query = request.args.get('collection'), request.args.get('q')
    if status is not None and status not in STATUSES:
        abort(400, 'Unknown reading status.')
    if tag is not None and not TAG.fullmatch(tag):
        abort(400, 'Unknown tag format.')
    if collection is not None and not COLLECTION_ID.fullmatch(collection):
        abort(400, 'Unknown collection.')
    if query is not None and not 1 <= len(query.strip()) <= 200:
        abort(400, 'Provide a 1-200 character search.')
    records = [serialize(snapshot) for snapshot in my_papers().stream()]
    qualifying = [record for record in records
                  if (status is None or record['status'] == status)
                  and (tag is None or tag in record.get('tags', []))
                  and (collection is None or collection in record.get('collections', []))]
    if query is not None:
        return search_records(qualifying, query.strip())
    ordered = sorted(qualifying, key=lambda record: record['created_at'], reverse=True)
    return {'items': [compact(record) for record in ordered]}


@papers.get('/stats')
@login_required
def stats():
    """Count papers by status using only the current reader's Firestore index."""
    queue = my_papers()
    counts = {}
    for status in STATUSES:
        query = queue.where(filter=FieldFilter('status', '==', status))
        result = query.count().get()
        counts[status] = int(result[0][0].value)
    return counts


@papers.get('/papers/<paper_id>')
@login_required
def read(paper_id):
    """Retrieve a saved paper belonging to the authenticated reader."""
    return read_existing(owned_document(paper_id))


@papers.get('/papers/<paper_id>/bibtex')
@login_required
def bibtex(paper_id):
    """Download a live citation for a paper saved by the authenticated reader."""
    record = read_existing(owned_document(paper_id))
    doi = crossref.normalize_doi(record.get('doi'))
    if doi is None:
        abort(404, 'BibTeX is unavailable for this paper.')
    return Response(crossref.fetch_bibtex(doi), mimetype=crossref.BIBTEX_TYPE, headers={
        'Content-Disposition': f'attachment; filename="paper-{paper_id}.bib"',
        'X-Content-Type-Options': 'nosniff',
    })


@papers.patch('/papers/<paper_id>')
@login_required
def update(paper_id):
    """Update the reading status, notes, tags, or collections of one existing saved paper."""
    changes = json_object()
    if not changes or changes.keys() - {'status', 'notes', 'tags', 'collections'}:
        abort(400, 'Provide status, notes, tags, collections, or a combination.')
    if 'status' in changes and changes['status'] not in STATUSES:
        abort(400, 'Unknown reading status.')
    if 'notes' in changes and (not isinstance(changes['notes'], str) or len(changes['notes']) > 2000):
        abort(400, 'Notes must be a string of at most 2000 characters.')
    if 'tags' in changes:
        changes['tags'] = normalize_tags(changes['tags'])
    if 'collections' in changes:
        changes['collections'] = normalize_collections(changes['collections'])
    document = owned_document(paper_id)
    now = datetime.now(UTC)
    if changes.get('status') == 'read':
        # Reading activity counts the moment a paper first moves to read.
        previous = document.get()
        if previous.exists and previous.to_dict().get('status') != 'read':
            changes['read_at'] = now
    try:
        document.update({**changes, 'updated_at': now})
    except NotFound:
        abort(404, 'Paper not found.')
    return read_existing(document)


@papers.post('/papers/<paper_id>/enrich')
@login_required
def enrich(paper_id):
    """Add OpenAlex citations, topics, an open-access link, and a missing abstract."""
    document = owned_document(paper_id)
    record = read_existing(document)
    try:
        document.update(enrichment_changes(record))
    except NotFound:
        abort(404, 'Paper not found.')
    return read_existing(document)


@papers.delete('/papers/<paper_id>')
@login_required
def delete(paper_id):
    """Delete an existing record in the current reader's queue."""
    document = owned_document(paper_id)
    try:
        document.delete(option=get_db().write_option(exists=True))
    except (NotFound, FailedPrecondition):
        abort(404, 'Paper not found.')
    return '', 204
