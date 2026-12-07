"""Run many disposable readers at once against the API and check isolation under load.

Every reader registers, signs in, searches, imports the same DOI twice at the same
moment, updates its copy, and lists its queue while the others do the same. The run
then deletes every account it created. No tokens or passwords are printed.
"""

from argparse import ArgumentParser
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from secrets import token_hex, token_urlsafe
from statistics import median
from threading import Barrier, Lock
from time import monotonic
from urllib.parse import urlsplit

import requests

QUERY = 'serverless computing'


class Recorder:
    """Collect status codes and latencies from every thread."""

    def __init__(self):
        self.lock = Lock()
        self.statuses = Counter()
        self.latencies = []

    def call(self, base_url, method, path, *, token=None, body=None, params=None):
        """Send one request and record its outcome."""
        headers = {'Authorization': f'Bearer {token}'} if token else {}
        start = monotonic()
        response = requests.request(method, f'{base_url}{path}', headers=headers, json=body,
                                    params=params, timeout=60, allow_redirects=False)
        elapsed = monotonic() - start
        with self.lock:
            self.statuses[response.status_code] += 1
            self.latencies.append(elapsed)
        return response


def percentile(values, share):
    """Return a nearest-rank percentile of a non-empty list."""
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(share * (len(ordered) - 1)))]


def run(base_url, users):
    """Drive the readers through each phase together and return a list of failures."""
    recorder = Recorder()
    suffix = token_hex(3)
    readers = [{'username': f'load_{suffix}_{number:02}', 'password': token_urlsafe(24)}
               for number in range(users)]
    tokens = {}
    failures = []
    gate = Barrier(users, timeout=180)

    def expect(reader, step, response, *statuses):
        if response.status_code not in statuses:
            failures.append(f'{reader["username"]} {step}: HTTP {response.status_code}')
            return False
        return True

    def call(*args, **kwargs):
        return recorder.call(base_url, *args, **kwargs)

    def sign_in(reader):
        gate.wait()
        if expect(reader, 'register', call('POST', '/api/auth/register', body=reader), 201):
            login = call('POST', '/api/auth/login', body=reader)
            if expect(reader, 'login', login, 200):
                tokens[reader['username']] = login.json()['token']

    def work(reader, doi):
        token = tokens.get(reader['username'])
        gate.wait()
        if token is None:
            return
        search = call('GET', '/api/search', token=token, params={'q': QUERY, 'rows': 1})
        expect(reader, 'search', search, 200)
        # Two tabs import the same DOI at the same moment: exactly one creates it.
        with ThreadPoolExecutor(max_workers=2) as tabs:
            imports = list(tabs.map(lambda _: call('POST', '/api/papers', token=token,
                                                   body={'doi': doi}), range(2)))
        codes = sorted(response.status_code for response in imports)
        if codes != [200, 201]:
            failures.append(f'{reader["username"]} double import: HTTP {codes}')
            return
        ids = {response.json()['id'] for response in imports}
        if len(ids) != 1:
            failures.append(f'{reader["username"]} double import produced {len(ids)} records')
            return
        paper_id = ids.pop()
        note = f'note for {reader["username"]}'
        update = call('PATCH', f'/api/papers/{paper_id}', token=token,
                      body={'status': 'reading', 'notes': note})
        expect(reader, 'update', update, 200)
        listing = call('GET', '/api/papers', token=token)
        if expect(reader, 'list', listing, 200):
            items = listing.json()['items']
            if [item['notes'] for item in items] != [note]:
                failures.append(f'{reader["username"]} saw {len(items)} papers or a foreign note')
        stats = call('GET', '/api/stats', token=token)
        if expect(reader, 'stats', stats, 200) and stats.json() != {'to_read': 0, 'reading': 1, 'read': 0}:
            failures.append(f'{reader["username"]} stats mismatch')

    def clean_up(reader):
        token = tokens.get(reader['username'])
        if token is not None:
            response = call('DELETE', '/api/auth/account', token=token,
                            body={'password': reader['password']})
            expect(reader, 'delete account', response, 204)

    started = monotonic()
    try:
        with ThreadPoolExecutor(max_workers=users) as pool:
            print(f'Phase 1: {users} readers register and sign in at once', flush=True)
            list(pool.map(sign_in, readers))
            if not tokens:
                failures.append('No reader signed in.')
                return recorder, failures, monotonic() - started
            first = next(iter(tokens.values()))
            items = call('GET', '/api/search', token=first, params={'q': QUERY, 'rows': 1}).json()['items']
            doi = items[0]['doi']
            print(f'Phase 2: every reader searches, imports {doi} twice at once, edits, and lists', flush=True)
            list(pool.map(lambda reader: work(reader, doi), readers))
    finally:
        print('Phase 3: delete every disposable account', flush=True)
        with ThreadPoolExecutor(max_workers=users) as pool:
            list(pool.map(clean_up, readers))
    return recorder, failures, monotonic() - started


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--base-url', required=True)
    parser.add_argument('--users', type=int, default=10, help='Simultaneous readers, 2 to 25.')
    options = parser.parse_args()
    origin = urlsplit(options.base_url)
    if (origin.scheme not in ('http', 'https') or not origin.hostname or origin.username is not None
            or origin.path not in ('', '/') or origin.query or origin.fragment):
        parser.error('--base-url must be an HTTP(S) origin without credentials, a path, query, or fragment')
    if not 2 <= options.users <= 25:
        parser.error('--users must be between 2 and 25')
    recorder, failures, elapsed = run(options.base_url.rstrip('/'), options.users)
    latencies = recorder.latencies
    print(f'\n{len(latencies)} requests in {elapsed:.1f} s; status codes {dict(sorted(recorder.statuses.items()))}')
    if latencies:
        print(f'Latency median {1000 * median(latencies):.0f} ms, '
              f'p95 {1000 * percentile(latencies, 0.95):.0f} ms, max {1000 * max(latencies):.0f} ms')
    for failure in failures:
        print(f'FAIL {failure}')
    if failures:
        raise SystemExit(1)
    print(f'Passed: {options.users} simultaneous readers stayed isolated and every account was deleted.')
