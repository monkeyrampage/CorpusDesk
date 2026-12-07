"""Fetch and normalize the Crossref metadata used by CorpusDesk."""

from contextlib import contextmanager
import os
import re
from time import monotonic
from urllib.parse import quote, unquote, urlsplit

from flask import abort, current_app
import requests

BASE_URL = 'https://api.crossref.org'
BIBTEX_TYPE = 'application/x-bibtex'
BIBTEX_MAX_BYTES = 128 * 1024
DOI_RESOLVER = re.compile(r'^https?://(?:dx\.)?doi\.org/', re.IGNORECASE)
DOI_PREFIX = re.compile(r'^doi:\s*', re.IGNORECASE)
DOI_PATTERN = re.compile(r'10\.[0-9]{4,9}/\S+', re.ASCII)
ASCII_LOWER = str.maketrans('ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')
ISSN_PATTERN = re.compile(r'[0-9]{4}-[0-9]{3}[0-9Xx]')
JOURNAL_ROWS = 10
JOURNAL_WORK_ROWS = 20


def normalize_doi(value):
    """Normalize a bare DOI or resolver link while preserving suffix punctuation."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    try:
        if DOI_RESOLVER.match(value):
            value = unquote(urlsplit(value).path[1:], errors='strict')
        else:
            value = DOI_PREFIX.sub('', value)
        value.encode('utf-8')
    except UnicodeError:
        return None
    value = value.translate(ASCII_LOWER)
    if len(value) > 500 or not DOI_PATTERN.fullmatch(value):
        return None
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return None
    return value


def normalize_issn(value):
    """Accept the hyphenated ISSN used in Crossref journal paths."""
    return value.upper() if isinstance(value, str) and ISSN_PATTERN.fullmatch(value) else None


@contextmanager
def crossref_response(path, params=None, *, allow_missing=False, accept=None, stream=False):
    """Call the fixed upstream host and convert transport failures to API errors."""
    params = dict(params or {})
    agent = 'CorpusDesk/1.0'
    if contact := os.environ.get('CROSSREF_MAILTO'):
        agent += f' (mailto:{contact})'
        params['mailto'] = contact
    headers = {'User-Agent': agent}
    if accept:
        headers['Accept'] = accept
    start = monotonic()
    try:
        # A no-op auth handler prevents Requests from discovering netrc credentials.
        with requests.get(f'{BASE_URL}{path}', params=params, timeout=(3, 8), headers=headers,
                          allow_redirects=False, stream=stream, auth=lambda prepared: prepared) as response:
            current_app.logger.info('Crossref GET %s returned %s in %.0f ms', path,
                                    response.status_code, 1000 * (monotonic() - start))
            if allow_missing and response.status_code == 404:
                abort(404, 'DOI not found in Crossref.')
            if response.status_code == 429 or response.status_code >= 500:
                abort(503, 'Crossref is temporarily unavailable.')
            if response.status_code != 200:
                abort(502, 'Crossref returned an unexpected response.')
            yield response
    except requests.RequestException as error:
        current_app.logger.warning('Crossref GET %s failed: %s', path, type(error).__name__)
        abort(503, 'Crossref is temporarily unavailable.')


def get_message(path, params=None, *, allow_missing=False):
    """Read a Crossref JSON message object."""
    with crossref_response(path, params, allow_missing=allow_missing) as response:
        try:
            message = response.json()['message']
        except (ValueError, KeyError, TypeError):
            abort(502, 'Crossref returned invalid metadata.')
    if not isinstance(message, dict):
        abort(502, 'Crossref returned invalid metadata.')
    return message


def get_items(path, params):
    """Read the items array from a Crossref search response."""
    items = get_message(path, params).get('items')
    if not isinstance(items, list):
        abort(502, 'Crossref returned invalid search results.')
    return items


def primary_title(work):
    """Return Crossref's full primary title when it is available."""
    titles = work.get('title')
    return titles[0] if isinstance(titles, list) and titles and isinstance(titles[0], str) else ''


def to_record(work):
    """Select the metadata needed for a reading queue, tolerating absent fields."""
    doi = normalize_doi(work.get('DOI'))
    if doi is None:
        return None
    title = primary_title(work)[:1000]
    authors = []
    contributors = work.get('author')
    if not isinstance(contributors, list):
        contributors = []
    for person in contributors[:20]:
        if not isinstance(person, dict):
            continue
        parts = [person.get(field) for field in ('given', 'family')]
        name = ' '.join(part for part in parts if isinstance(part, str)) or person.get('name')
        if isinstance(name, str) and name:
            authors.append(name[:300])
    try:
        year = work['issued']['date-parts'][0][0]
    except (KeyError, IndexError, TypeError):
        year = None
    return {'doi': doi, 'title': title, 'authors': authors,
            'year': year if type(year) is int else None,
            'url': f'https://doi.org/{quote(doi, safe="/")}', 'source': 'Crossref'}


def publication_fields(work):
    """Add bibliographic context where Crossref provides it."""
    fields = {}
    titles = work.get('container-title')
    if isinstance(titles, list) and titles and isinstance(titles[0], str) and titles[0]:
        fields['journal'] = titles[0][:1000]
    if isinstance(kind := work.get('type'), str) and kind:
        fields['type'] = kind
    return fields


def search(query, rows):
    """Return a bounded list of importable Crossref results."""
    works = get_items('/works', {'query.bibliographic': query, 'rows': rows,
                                 'select': 'DOI,title,author,issued'})
    return [record for work in works if isinstance(work, dict) and (record := to_record(work))]


def search_journals(query):
    """Resolve a name search to Crossref journals with selectable ISSNs."""
    journals = get_items('/journals', {'query': query, 'rows': JOURNAL_ROWS})
    records = []
    for journal in journals[:JOURNAL_ROWS]:
        if not isinstance(journal, dict):
            continue
        title = journal.get('title')
        issns = journal.get('ISSN')
        if not isinstance(title, str) or not title.strip() or not isinstance(issns, list):
            continue
        issn = next((normalized for value in issns if (normalized := normalize_issn(value))), None)
        if issn:
            publisher = journal.get('publisher')
            records.append({'title': title[:1000], 'issn': issn,
                            'publisher': publisher[:1000] if isinstance(publisher, str) else ''})
    return records


def journal_works(issn, query, start, end, exclusions):
    """Screen the first 20 Crossref journal articles with case-insensitive title substrings."""
    filters = ['type:journal-article']
    if start:
        filters.append(f'from-pub-date:{start}')
    if end:
        filters.append(f'until-pub-date:{end}')
    params = {'filter': ','.join(filters), 'rows': JOURNAL_WORK_ROWS,
              'select': 'DOI,title,author,issued,container-title,type'}
    if query:
        params['query.bibliographic'] = query
    works = get_items(f'/journals/{issn}/works', params)
    records = []
    # Exclusions match the main title of these results. Do not fetch later results to fill gaps.
    for work in works[:JOURNAL_WORK_ROWS]:
        if not isinstance(work, dict) or work.get('type') != 'journal-article':
            continue
        title = primary_title(work).casefold()
        if any(phrase in title for phrase in exclusions):
            continue
        if record := to_record(work):
            records.append({'journal': '', **record, **publication_fields(work)})
    return records


def fetch(doi, *, include_publication=False):
    """Retrieve a single work using its normalized DOI, with no client metadata."""
    work = get_message(f'/works/{quote(doi, safe="")}', allow_missing=True)
    record = to_record(work)
    if record is None or record['doi'] != doi:
        abort(502, 'Crossref did not return the requested DOI.')
    if include_publication:
        record.update(publication_fields(work))
    return record


def fetch_bibtex(doi):
    """Retrieve a bounded UTF-8 BibTeX record using a normalized DOI."""
    path = f'/v1/works/{quote(doi, safe="")}/transform'
    body = bytearray()
    with crossref_response(path, allow_missing=True, accept=BIBTEX_TYPE, stream=True) as response:
        if response.headers.get('Content-Type', '').partition(';')[0].strip().lower() != BIBTEX_TYPE:
            abort(502, 'Crossref did not return BibTeX.')
        for chunk in response.iter_content(chunk_size=8192):
            body.extend(chunk)
            if len(body) > BIBTEX_MAX_BYTES:
                abort(502, 'Crossref returned an oversized BibTeX record.')
    try:
        citation = body.decode('utf-8')
    except UnicodeDecodeError:
        abort(502, 'Crossref returned invalid BibTeX.')
    if not re.match(r'\s*@[A-Za-z]+\s*[{(]', citation):
        abort(502, 'Crossref returned invalid BibTeX.')
    return citation
