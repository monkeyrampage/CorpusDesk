"""Organize a reader's library: collections, ranked full-text search, and OpenAlex enrichment."""

from datetime import UTC, datetime
import re

from flask import Blueprint, abort, g, request
from google.api_core.exceptions import NotFound
from google.cloud.firestore import ArrayRemove
from google.cloud.firestore_v1.base_query import FieldFilter

from auth import json_object, login_required
import crossref
from db import get_db
import openalex

library = Blueprint('library', __name__, url_prefix='/api')
COLLECTION_ID = re.compile(r'[A-Za-z0-9]{20}')
MAX_COLLECTIONS = 50
MAX_PAPER_COLLECTIONS = 20
MAX_QUERY_TERMS = 8
SNIPPET_RADIUS = 90
# Heavier fields are left out of list responses and returned by the single-paper route.
HEAVY_FIELDS = ('abstract', 'summary')
SEARCH_FIELDS = (('title', 6), ('authors', 4), ('tags', 4), ('topics', 3), ('journal', 2),
                 ('notes', 3), ('summary', 2), ('abstract', 1), ('doi', 1))
SNIPPET_FIELDS = ('notes', 'summary', 'abstract')


def my_collections():
    """Limit collection reads and writes to the signed-in reader."""
    return get_db().collection('accounts').document(g.user).collection('collections')


def collection_name(data):
    """Validate a 1-60 character collection name."""
    name = data.get('name')
    if set(data) != {'name'} or not isinstance(name, str) or not 1 <= len(name.strip()) <= 60:
        abort(400, 'Provide only a name of 1-60 characters.')
    return ' '.join(name.split())


def serialize_collection(snapshot):
    """Return a collection with its ID and ISO timestamps."""
    data = snapshot.to_dict()
    return {'id': snapshot.id, 'name': data.get('name', ''),
            'created_at': data['created_at'].isoformat() if 'created_at' in data else None}


def all_collections():
    """Read every collection of the reader, oldest first."""
    items = [serialize_collection(snapshot) for snapshot in my_collections().stream()]
    return sorted(items, key=lambda item: item['created_at'] or '')


def require_unique(name, ignore=None):
    """Reject a second collection with the same name, ignoring case."""
    for item in all_collections():
        if item['id'] != ignore and item['name'].casefold() == name.casefold():
            abort(409, 'A collection with this name already exists.')


def normalize_collections(value):
    """Validate a paper's collection IDs against the reader's existing collections."""
    if not isinstance(value, list) or len(value) > MAX_PAPER_COLLECTIONS:
        abort(400, f'Collections must be a list of at most {MAX_PAPER_COLLECTIONS} IDs.')
    ids = []
    for item in value:
        if not isinstance(item, str) or not COLLECTION_ID.fullmatch(item):
            abort(400, 'Unknown collection.')
        if item not in ids:
            ids.append(item)
    if ids:
        snapshots = get_db().get_all([my_collections().document(item) for item in ids])
        if not all(snapshot.exists for snapshot in snapshots):
            abort(400, 'Unknown collection.')
    return ids


@library.get('/collections')
@login_required
def list_collections():
    """List the reader's collections."""
    return {'items': all_collections()}


@library.post('/collections')
@login_required
def create_collection():
    """Create a named collection that papers can join."""
    name = collection_name(json_object())
    if len(all_collections()) >= MAX_COLLECTIONS:
        abort(409, f'You can keep at most {MAX_COLLECTIONS} collections.')
    require_unique(name)
    document = my_collections().document()
    record = {'name': name, 'created_at': datetime.now(UTC)}
    document.create(record)
    return ({'id': document.id, 'name': name, 'created_at': record['created_at'].isoformat()},
            201, {'Location': f'/api/collections/{document.id}'})


def owned_collection(collection_id):
    """Return a reference to one of the reader's collections, or 404."""
    if not COLLECTION_ID.fullmatch(collection_id):
        abort(404, 'Collection not found.')
    return my_collections().document(collection_id)


@library.patch('/collections/<collection_id>')
@login_required
def rename_collection(collection_id):
    """Rename an existing collection."""
    name = collection_name(json_object())
    document = owned_collection(collection_id)
    require_unique(name, ignore=collection_id)
    try:
        document.update({'name': name})
    except NotFound:
        abort(404, 'Collection not found.')
    return serialize_collection(document.get())


@library.delete('/collections/<collection_id>')
@login_required
def delete_collection(collection_id):
    """Delete a collection and remove it from every paper; the papers themselves stay."""
    document = owned_collection(collection_id)
    if not document.get().exists:
        abort(404, 'Collection not found.')
    database = get_db()
    members = (database.collection('accounts').document(g.user).collection('papers')
               .where(filter=FieldFilter('collections', 'array_contains', collection_id)).stream())
    batch, pending = database.batch(), 0
    for snapshot in members:
        batch.update(snapshot.reference, {'collections': ArrayRemove([collection_id])})
        pending += 1
        if pending == 400:
            batch.commit()
            batch, pending = database.batch(), 0
    if pending:
        batch.commit()
    document.delete()
    return '', 204


def compact(record):
    """Drop heavy text from a list item and say whether it exists."""
    item = {key: value for key, value in record.items() if key not in HEAVY_FIELDS}
    item['has_abstract'] = bool(record.get('abstract'))
    item['has_summary'] = bool(record.get('summary'))
    return item


def summary_text(summary):
    """Flatten a stored AI summary into searchable text."""
    if not isinstance(summary, dict):
        return ''
    parts = []
    for value in summary.values():
        if isinstance(value, str):
            parts.append(value)
        elif isinstance(value, list):
            parts.extend(item for item in value if isinstance(item, str))
    return ' '.join(parts)


def field_text(record, field):
    """Return one record field as plain text for matching."""
    value = record.get(field)
    if field == 'summary':
        return summary_text(value)
    if isinstance(value, list):
        return ' '.join(item for item in value if isinstance(item, str))
    return value if isinstance(value, str) else ''


def query_terms(query):
    """Split a search into at most eight distinct lowercase terms."""
    terms = []
    for term in re.findall(r'[\w][\w.\-/]*', query.casefold()):
        if term not in terms:
            terms.append(term)
    if not terms:
        abort(400, 'Provide a search with letters or digits.')
    return terms[:MAX_QUERY_TERMS]


def snippet(text, terms):
    """Cut a window of text around the first matching term."""
    folded = text.casefold()
    hits = [position for term in terms if (position := folded.find(term)) >= 0]
    if not hits:
        return ''
    start = max(0, min(hits) - SNIPPET_RADIUS)
    end = min(len(text), min(hits) + SNIPPET_RADIUS * 2)
    return ('…' if start else '') + ' '.join(text[start:end].split()) + ('…' if end < len(text) else '')


def search_records(records, query):
    """Rank papers that contain every term, weighting matches in titles above abstracts."""
    terms = query_terms(query)
    results = []
    for record in records:
        texts = {field: field_text(record, field).casefold() for field, _ in SEARCH_FIELDS}
        score = 0
        for term in terms:
            weights = [weight for field, weight in SEARCH_FIELDS if term in texts[field]]
            if not weights:
                break
            score += sum(weights)
        else:
            if ' '.join(terms) in texts['title']:
                score += 10
            match = next(((field, cut) for field in SNIPPET_FIELDS
                          if (cut := snippet(field_text(record, field), terms))), None)
            item = compact(record)
            item['score'] = score
            item['match'] = {'field': match[0], 'snippet': match[1]} if match else None
            results.append(item)
    results.sort(key=lambda item: (-item['score'], item.get('title', '').casefold()))
    return {'query': query, 'terms': terms, 'items': results}


def enrichment_changes(record):
    """Fetch OpenAlex details for a saved paper and return only the fields to update."""
    doi = crossref.normalize_doi(record.get('doi'))
    found = openalex.enrich(doi) if doi else {}
    changes = {'enriched_at': datetime.now(UTC)}
    for field in ('openalex_id', 'citations', 'oa_url'):
        if found.get(field) is not None:
            changes[field] = found[field]
    if found.get('topics'):
        changes['topics'] = found['topics']
    # Never overwrite an abstract the reader already has.
    if not record.get('abstract') and found.get('abstract'):
        changes['abstract'] = found['abstract']
        changes['abstract_source'] = 'OpenAlex'
    return changes
