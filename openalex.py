"""Enrich saved papers with OpenAlex metadata: abstracts, citation counts, topics, and open-access links."""

import os
from threading import BoundedSemaphore
from time import monotonic
from urllib.parse import quote, urlsplit

from flask import abort, current_app
import requests

from crossref import MetadataCache, plain_text

BASE_URL = 'https://api.openalex.org'
FIELDS = 'id,doi,cited_by_count,open_access,primary_topic,topics,keywords,abstract_inverted_index'
MAX_TOPICS = 5
MAX_ABSTRACT_WORDS = 1500
SLOT_WAIT_SECONDS = 10
RETRY_AFTER_SECONDS = 5

# Anonymous OpenAlex callers get 10 requests per second; two slots per instance stay well inside it.
SLOTS = BoundedSemaphore(2)
CACHE = MetadataCache(seconds=3600, entries=512)


def abstract_from_index(index):
    """Rebuild abstract text from OpenAlex's word-to-positions index, within fixed bounds."""
    if not isinstance(index, dict):
        return ''
    words = {}
    for word, positions in index.items():
        if not isinstance(word, str) or not isinstance(positions, list):
            continue
        for position in positions:
            if type(position) is int and 0 <= position < MAX_ABSTRACT_WORDS:
                words[position] = word
    return plain_text(' '.join(words[position] for position in sorted(words)))


def safe_link(value):
    """Keep only an http(s) link of reasonable length."""
    if not isinstance(value, str) or len(value) > 1000:
        return None
    parts = urlsplit(value)
    return value if parts.scheme in ('http', 'https') and parts.netloc else None


def topic_names(work):
    """Collect up to five distinct topic and keyword names."""
    names = []
    candidates = [work.get('primary_topic')]
    for field in ('topics', 'keywords'):
        if isinstance(work.get(field), list):
            candidates.extend(work[field])
    for item in candidates:
        name = item.get('display_name') if isinstance(item, dict) else None
        if isinstance(name, str) and name.strip() and name.strip()[:80] not in names:
            names.append(name.strip()[:80])
        if len(names) == MAX_TOPICS:
            break
    return names


def to_enrichment(work):
    """Select the fields CorpusDesk stores, tolerating absent or malformed values."""
    access = work.get('open_access') if isinstance(work.get('open_access'), dict) else {}
    citations = work.get('cited_by_count')
    return {
        'openalex_id': work['id'][:100] if isinstance(work.get('id'), str) else None,
        'citations': citations if type(citations) is int and citations >= 0 else None,
        'oa_url': safe_link(access.get('oa_url')),
        'topics': topic_names(work),
        'abstract': abstract_from_index(work.get('abstract_inverted_index')),
    }


def lookup(doi):
    """Fetch one work by DOI, returning None when OpenAlex does not know it."""
    params = {'select': FIELDS}
    if key := os.environ.get('OPENALEX_API_KEY'):
        params['api_key'] = key
    if not SLOTS.acquire(timeout=SLOT_WAIT_SECONDS):
        abort(503, 'OpenAlex lookups are busy. Retry shortly.', retry_after=RETRY_AFTER_SECONDS)
    start = monotonic()
    path = f'/works/doi:{quote(doi, safe="/")}'
    try:
        with requests.get(f'{BASE_URL}{path}', params=params, timeout=(3, 8),
                          headers={'User-Agent': 'CorpusDesk/1.0'}, allow_redirects=False,
                          auth=lambda prepared: prepared) as response:
            current_app.logger.info('OpenAlex GET %s returned %s in %.0f ms', path,
                                    response.status_code, 1000 * (monotonic() - start))
            if response.status_code == 404:
                return None
            if response.status_code == 429 or response.status_code >= 500:
                abort(503, 'OpenAlex is temporarily unavailable.', retry_after=RETRY_AFTER_SECONDS)
            if response.status_code != 200:
                abort(502, 'OpenAlex returned an unexpected response.')
            try:
                work = response.json()
            except ValueError:
                abort(502, 'OpenAlex returned invalid metadata.')
    except requests.RequestException as error:
        current_app.logger.warning('OpenAlex GET %s failed: %s', path, type(error).__name__)
        abort(503, 'OpenAlex is temporarily unavailable.', retry_after=RETRY_AFTER_SECONDS)
    finally:
        SLOTS.release()
    if not isinstance(work, dict):
        abort(502, 'OpenAlex returned invalid metadata.')
    return to_enrichment(work)


def enrich(doi):
    """Return cached or fresh enrichment for a DOI; {} means OpenAlex has no record."""
    return CACHE.get_or_compute(('work', doi), lambda: lookup(doi) or {})
