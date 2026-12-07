"""Fetch and normalize the Crossref metadata used by CorpusDesk."""

from collections import OrderedDict
from contextlib import contextmanager
from copy import deepcopy
from html import unescape
from html.parser import HTMLParser
import os
import re
from threading import BoundedSemaphore, Lock
from time import monotonic, sleep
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
CACHE_SECONDS = 600
CACHE_ENTRIES = 512
SLOT_WAIT_SECONDS = 10
RETRY_LIMIT_SECONDS = 2
RETRY_AFTER_SECONDS = 5
ABSTRACT_MAX_CHARS = 6000


def upstream_slots():
    """Match Crossref's per-client concurrency: 1 anonymous request, 3 in the polite pool."""
    configured = os.environ.get('CROSSREF_CONCURRENCY', '')
    if configured.isdigit() and 0 < int(configured) <= 10:
        return int(configured)
    return 3 if os.environ.get('CROSSREF_MAILTO') else 1


# Every request thread in this instance shares these slots, so many users cannot burst Crossref.
SLOTS = BoundedSemaphore(upstream_slots())


class MetadataCache:
    """Share public Crossref results between users for a few minutes, bounded in size."""

    def __init__(self, seconds, entries):
        self.seconds = seconds
        self.entries = entries
        self.items = OrderedDict()
        self.pending = {}
        self.lock = Lock()

    def get(self, key):
        """Return a private copy of a fresh entry, or None."""
        with self.lock:
            item = self.items.get(key)
            if item is None:
                return None
            expires, value = item
            if expires <= monotonic():
                del self.items[key]
                return None
            self.items.move_to_end(key)
            return deepcopy(value)

    def put(self, key, value):
        """Store a copy and evict the least recently used entries past the bound."""
        with self.lock:
            self.items[key] = (monotonic() + self.seconds, deepcopy(value))
            self.items.move_to_end(key)
            while len(self.items) > self.entries:
                self.items.popitem(last=False)

    def clear(self):
        """Forget every entry."""
        with self.lock:
            self.items.clear()

    def get_or_compute(self, key, compute):
        """Let one caller fetch a missing key while simultaneous callers wait for its result."""
        value = self.get(key)
        if value is not None:
            return value
        with self.lock:
            flight = self.pending.setdefault(key, Lock())
        try:
            with flight:
                value = self.get(key)
                if value is None:
                    value = compute()
                    self.put(key, value)
                return value
        finally:
            with self.lock:
                if self.pending.get(key) is flight:
                    del self.pending[key]


CACHE = MetadataCache(CACHE_SECONDS, CACHE_ENTRIES)


def cached(key, compute):
    """Serve public metadata from the cache, fetching it once per key on a miss."""
    return CACHE.get_or_compute(key, compute)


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


def retry_delay(response):
    """Return a short wait before retrying a Crossref 429, or None when it is not worth waiting."""
    if response.status_code != 429:
        return None
    header = response.headers.get('Retry-After', '1')
    delay = float(header) if header.isdigit() else 1.0
    return delay if delay <= RETRY_LIMIT_SECONDS else None


def upstream_get(path, params, headers, stream):
    """Send one GET to the fixed host, retrying once after a short rate-limit pause."""
    for attempt in range(2):
        start = monotonic()
        # A no-op auth handler prevents Requests from discovering netrc credentials.
        response = requests.get(f'{BASE_URL}{path}', params=params, timeout=(3, 8), headers=headers,
                                allow_redirects=False, stream=stream, auth=lambda prepared: prepared)
        current_app.logger.info('Crossref GET %s returned %s in %.0f ms', path,
                                response.status_code, 1000 * (monotonic() - start))
        delay = retry_delay(response) if attempt == 0 else None
        if delay is None:
            return response
        response.close()
        sleep(delay)


@contextmanager
def crossref_response(path, params=None, *, allow_missing=False, accept=None, stream=False):
    """Call the fixed upstream host within the shared slots and map failures to API errors."""
    params = dict(params or {})
    agent = 'CorpusDesk/1.0'
    if contact := os.environ.get('CROSSREF_MAILTO'):
        agent += f' (mailto:{contact})'
        params['mailto'] = contact
    headers = {'User-Agent': agent}
    if accept:
        headers['Accept'] = accept
    if not SLOTS.acquire(timeout=SLOT_WAIT_SECONDS):
        current_app.logger.warning('Crossref GET %s waited too long for a free slot', path)
        abort(503, 'Crossref lookups are busy. Retry shortly.', retry_after=RETRY_AFTER_SECONDS)
    try:
        with upstream_get(path, params, headers, stream) as response:
            if allow_missing and response.status_code == 404:
                abort(404, 'DOI not found in Crossref.')
            if response.status_code == 429 or response.status_code >= 500:
                abort(503, 'Crossref is temporarily unavailable.', retry_after=RETRY_AFTER_SECONDS)
            if response.status_code != 200:
                abort(502, 'Crossref returned an unexpected response.')
            yield response
    except requests.RequestException as error:
        current_app.logger.warning('Crossref GET %s failed: %s', path, type(error).__name__)
        abort(503, 'Crossref is temporarily unavailable.', retry_after=RETRY_AFTER_SECONDS)
    finally:
        SLOTS.release()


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


class _TextOnly(HTMLParser):
    """Collect the text of JATS or HTML markup, skipping headings such as "Abstract"."""

    SKIPPED = {'jats:title', 'title', 'script', 'style'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skipping = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIPPED:
            self.skipping += 1
        elif tag in ('jats:p', 'p', 'jats:sec', 'sec', 'br'):
            self.parts.append(' ')

    def handle_endtag(self, tag):
        if tag in self.SKIPPED and self.skipping:
            self.skipping -= 1

    def handle_data(self, data):
        if not self.skipping:
            self.parts.append(data)


def plain_text(markup, limit=ABSTRACT_MAX_CHARS):
    """Reduce provider markup to bounded plain text; the browser always renders it as text."""
    if not isinstance(markup, str) or not markup.strip():
        return ''
    parser = _TextOnly()
    try:
        parser.feed(markup[:limit * 4])
        parser.close()
    except (AssertionError, ValueError):
        return ''
    text = ' '.join(unescape(''.join(parser.parts)).split())
    if len(text) > limit:
        text = text[:limit].rsplit(' ', 1)[0] + '…'
    return text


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
    def lookup():
        works = get_items('/works', {'query.bibliographic': query, 'rows': rows,
                                     'select': 'DOI,title,author,issued'})
        return [record for work in works if isinstance(work, dict) and (record := to_record(work))]

    return cached(('search', query, rows), lookup)


def search_journals(query):
    """Resolve a name search to Crossref journals with selectable ISSNs."""
    return cached(('journals', query), lambda: journal_records(query))


def journal_records(query):
    """Select journals that have a title and a valid ISSN."""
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
    candidates = cached(('journal-works', issn, query, start, end),
                        lambda: journal_candidates(issn, query, start, end))
    # Exclusions match the main title of these results. Do not fetch later results to fill gaps.
    return [record for title, record in candidates
            if not any(phrase in title for phrase in exclusions)]


def journal_candidates(issn, query, start, end):
    """Fetch one page of journal articles with their folded titles for screening."""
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
    candidates = []
    for work in works[:JOURNAL_WORK_ROWS]:
        if not isinstance(work, dict) or work.get('type') != 'journal-article':
            continue
        if record := to_record(work):
            candidates.append((primary_title(work).casefold(),
                               {'journal': '', **record, **publication_fields(work)}))
    return candidates


RECENT_TYPES = ('journal-article', 'proceedings-article', 'posted-content')


def recent_works(query, since, rows):
    """Return the most relevant papers registered in Crossref on or after a date (YYYY-MM-DD)."""
    def lookup():
        filters = [f'from-created-date:{since}'] + [f'type:{kind}' for kind in RECENT_TYPES]
        works = get_items('/works', {'query.bibliographic': query, 'rows': rows, 'filter': ','.join(filters),
                                     'select': 'DOI,title,author,issued,container-title,type'})
        records = []
        for work in works[:rows]:
            if isinstance(work, dict) and primary_title(work).strip() and (record := to_record(work)):
                records.append({'journal': '', **record, **publication_fields(work)})
        return records

    return cached(('recent', query, since, rows), lookup)


def fetch(doi, *, include_publication=False, include_abstract=False):
    """Retrieve a single work using its normalized DOI, with no client metadata."""
    def lookup():
        work = get_message(f'/works/{quote(doi, safe="")}', allow_missing=True)
        record = to_record(work)
        if record is None or record['doi'] != doi:
            abort(502, 'Crossref did not return the requested DOI.')
        return {**record, **publication_fields(work), 'abstract': plain_text(work.get('abstract'))}

    record = cached(('work', doi), lookup)
    if not include_publication:
        for field in ('journal', 'type'):
            record.pop(field, None)
    if not include_abstract:
        record.pop('abstract', None)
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
