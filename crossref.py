"""Fetch and normalize the Crossref metadata used by Paper Queue."""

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


@contextmanager
def crossref_response(path, params=None, *, allow_missing=False, accept=None, stream=False):
    """Call the fixed upstream host and convert transport failures to API errors."""
    params = dict(params or {})
    agent = 'PaperQueue/1.0'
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


def to_record(work):
    """Select the metadata needed for a reading queue, tolerating absent fields."""
    doi = normalize_doi(work.get('DOI'))
    if doi is None:
        return None
    title_parts = work.get('title')
    if not isinstance(title_parts, list):
        title_parts = []
    title = title_parts[0] if title_parts and isinstance(title_parts[0], str) else ''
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
    return {'doi': doi, 'title': title[:1000], 'authors': authors,
            'year': year if type(year) is int else None,
            'url': f'https://doi.org/{quote(doi, safe="/")}', 'source': 'Crossref'}


def search(query, rows):
    """Return a bounded list of importable Crossref results."""
    result = get_message('/works', {'query.bibliographic': query, 'rows': rows,
                                   'select': 'DOI,title,author,issued'})
    works = result.get('items')
    if not isinstance(works, list):
        abort(502, 'Crossref returned invalid search results.')
    return [record for work in works if isinstance(work, dict) and (record := to_record(work))]


def fetch(doi):
    """Retrieve a single work using its normalized DOI, with no client metadata."""
    work = get_message(f'/works/{quote(doi, safe="")}', allow_missing=True)
    record = to_record(work)
    if record is None or record['doi'] != doi:
        abort(502, 'Crossref did not return the requested DOI.')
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
