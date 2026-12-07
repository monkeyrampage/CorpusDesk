"""Exercise the deployed API with two disposable accounts and no printed secrets."""

from argparse import ArgumentParser
import json
from secrets import token_hex, token_urlsafe
from urllib.parse import urlsplit

import requests


def show(values):
    """Print a short, terminal-safe JSON sample of explicitly chosen fields."""
    print('  ' + json.dumps(values, ensure_ascii=True), flush=True)


def paper_excerpt(paper):
    """Select public metadata and the disposable paper's reading state."""
    excerpt = {
        'doi': paper['doi'][:100],
        'title': paper['title'][:100],
        'authors': [author[:50] for author in paper['authors'][:3]],
        'year': paper['year'],
        'source': paper['source'],
    }
    if 'status' in paper:
        excerpt['status'] = paper['status']
        excerpt['notes'] = paper['notes'][:100]
    return excerpt


def run(base_url, pause, intake=False):
    """Run the rubric walkthrough, raising on any unexpected response."""
    counter = 0

    def section(title):
        print(f'\n=== {title} ===', flush=True)

    def call(actor, method, path, expected, *, token=None, body=None, params=None):
        nonlocal counter
        counter += 1
        if pause:
            input(f'[{counter:02}] {actor} {method} {path}. Press Enter to send. ')
        headers = {'Authorization': f'Bearer {token}'} if token else {}
        response = requests.request(method, f'{base_url}{path}', headers=headers,
                                    json=body, params=params, timeout=30, allow_redirects=False)
        print(f'[{counter:02}] {actor} {method} {path} -> {response.status_code}', flush=True)
        assert response.status_code == expected, f'Expected HTTP {expected} at step {counter}'
        return response

    def stats(actor, token, *, to_read=0, reading=0, read=0):
        result = call(actor, 'GET', '/api/stats', 200, token=token).json()
        expected = {'to_read': to_read, 'reading': reading, 'read': read}
        assert result == expected and all(type(count) is int for count in result.values())
        show(result)

    suffix = token_hex(4)
    alice = {'username': f'alice_{suffix}', 'password': token_urlsafe(24)}
    bob = {'username': f'bob_{suffix}', 'password': token_urlsafe(24)}

    section('Cloud Run and Option 2 | HTTPS and hashed authentication')
    print(f'  Browser demo: {base_url}/app', flush=True)
    root = call('Public', 'GET', '/', 200)
    health = root.json()
    assert health['status'] == 'ok'
    assert 'max-age=' in root.headers['Strict-Transport-Security']
    show({'status': health['status'], 'commit': health.get('commit'),
          'hsts': root.headers['Strict-Transport-Security']})
    page = call('Public', 'GET', '/app', 200)
    assert page.headers['Content-Type'].split(';')[0] == 'text/html'
    assert '<title>CorpusDesk</title>' in page.text
    call('Public', 'GET', '/api/papers', 401)
    call('Public', 'GET', '/api/stats', 401)
    call('Alice', 'POST', '/api/auth/register', 201, body=alice)
    call('Alice', 'POST', '/api/auth/register', 409, body=alice)
    call('Alice', 'POST', '/api/auth/login', 401,
         body={**alice, 'password': token_urlsafe(24)})
    a = call('Alice', 'POST', '/api/auth/login', 200, body=alice).json()['token']
    call('Bob', 'POST', '/api/auth/register', 201, body=bob)
    b = call('Bob', 'POST', '/api/auth/login', 200, body=bob).json()['token']

    if intake:
        section('Journal screening and DOI shortlist | preview before saving')
        journal = 'Journal of Systems and Software'
        journals = call('Alice', 'GET', '/api/journals', 200, token=a,
                        params={'q': journal}).json()['items']
        issn = next(item['issn'] for item in journals if item['title'] == journal)
        candidates = call('Alice', 'GET', f'/api/journals/{issn}/works', 200, token=a, params={
            'q': 'microservices', 'from': '2020-01-01', 'to': '2025-12-31',
        }).json()['items']
        assert candidates and all(paper['type'] == 'journal-article' for paper in candidates)
        candidate_doi = candidates[0]['doi']
        preview = call('Alice', 'POST', '/api/papers/preview', 200, token=a, body={
            'dois': [candidate_doi, f'https://doi.org/{candidate_doi.upper()}', 'not a DOI'],
        }).json()
        assert [item['doi'] for item in preview['items']] == [candidate_doi]
        assert preview['duplicates'] == 1 and len(preview['errors']) == 1
        show({'journal': journal, 'issn': issn, 'candidate': paper_excerpt(preview['items'][0])})
        stats('Alice', a)

    section('External REST service | Crossref search')
    search = call('Alice', 'GET', '/api/search', 200, token=a,
                  params={'q': 'serverless computing', 'rows': 1}).json()
    items = search['items']
    assert items, 'Crossref did not return any importable results'
    doi = items[0]['doi']
    show({'query': search['query'], 'items': [paper_excerpt(items[0])]})

    section('REST CRUD | import, read, and update')
    added = call('Alice', 'POST', '/api/papers', 201, token=a, body={'doi': doi})
    paper = added.json()
    assert paper['source'] == 'Crossref' and paper['doi'] == doi
    path = f'/api/papers/{paper["id"]}'
    assert added.headers['Location'] == path
    show({'location': path, 'paper': paper_excerpt(paper)})
    stats('Alice', a, to_read=1)
    call('Alice', 'GET', path, 200, token=a)
    citation = call('Alice', 'GET', f'{path}/bibtex', 200, token=a)
    assert citation.headers['Content-Type'].split(';')[0] == 'application/x-bibtex'
    assert citation.text.lstrip().startswith('@')
    assert citation.headers['Content-Disposition'].startswith('attachment;')
    note = f'Alice reviewed this paper ({suffix})'
    update = call('Alice', 'PATCH', path, 200, token=a,
                  body={'status': 'reading', 'notes': note}).json()
    assert update['status'] == 'reading' and update['notes'] == note
    show(paper_excerpt(update))
    tagged = call('Alice', 'PATCH', path, 200, token=a,
                  body={'tags': ['Thesis', 'cloud-2026', 'thesis']}).json()
    assert tagged['tags'] == ['thesis', 'cloud-2026']
    call('Alice', 'PATCH', path, 400, token=a, body={'tags': ['not a tag!']})
    by_tag = call('Alice', 'GET', '/api/papers', 200, token=a, params={'tag': 'thesis'}).json()['items']
    assert [item['id'] for item in by_tag] == [paper['id']]
    show({'tags': tagged['tags'], 'tag_filter_matches': len(by_tag)})

    section('Cloud database | persisted notes, status, and repeat import')
    print(f'  Firestore: open the Alice account with papers/{paper["id"]}', flush=True)
    if pause:
        input('  Press Enter to continue after showing the saved Firestore document. ')
    call('Alice', 'PATCH', path, 400, token=a, body={'status': 'banana'})
    repeat = call('Alice', 'POST', '/api/papers', 200, token=a,
                  body={'doi': items[0]['url'].upper()}).json()
    assert repeat['id'] == paper['id'] and repeat['created_at'] == paper['created_at']
    assert repeat['notes'] == note and repeat['status'] == 'reading'
    saved = call('Alice', 'GET', '/api/papers', 200, token=a,
                 params={'status': 'reading'}).json()['items']
    assert [item['id'] for item in saved] == [paper['id']]
    show({'items': [paper_excerpt(saved[0])]})
    stats('Alice', a, reading=1)

    section('Option 2 | separate queues and access management')
    assert call('Bob', 'GET', '/api/papers', 200, token=b).json()['items'] == []
    stats('Bob', b)
    call('Bob', 'GET', path, 404, token=b)
    call('Bob', 'GET', f'{path}/bibtex', 404, token=b)
    call('Bob', 'PATCH', path, 404, token=b, body={'notes': 'Unauthorized edit'})
    call('Bob', 'DELETE', path, 404, token=b)
    assert call('Alice', 'GET', path, 200, token=a).json()['notes'] == note
    b_paper = call('Bob', 'POST', '/api/papers', 201, token=b, body={'doi': doi}).json()
    assert b_paper['id'] != paper['id']
    b_path = f'/api/papers/{b_paper["id"]}'
    stats('Bob', b, to_read=1)
    stats('Alice', a, reading=1)
    call('Bob', 'PATCH', b_path, 200, token=b, body={'status': 'read'})
    stats('Bob', b, read=1)

    section('REST CRUD | delete and verify')
    call('Alice', 'DELETE', path, 204, token=a)
    call('Alice', 'GET', path, 404, token=a)
    call('Alice', 'GET', f'{path}/bibtex', 404, token=a)
    stats('Alice', a)
    assert call('Bob', 'GET', b_path, 200, token=b).json()['doi'] == doi
    call('Bob', 'DELETE', b_path, 204, token=b)
    stats('Bob', b)

    section('Option 3 | saved searches and the Cloud Scheduler route')
    created = call('Alice', 'POST', '/api/watches', 201, token=a,
                   body={'query': 'serverless computing', 'name': 'Serverless'})
    watch = created.json()
    assert created.headers['Location'] == f"/api/watches/{watch['watch']['id']}"
    show({'saved_search': watch['watch']['name'], 'query': watch['watch']['query'],
          'new_papers_last_30_days': watch['new_alerts'], 'run_error': watch['run_error']})
    alerts = call('Alice', 'GET', '/api/alerts', 200, token=a).json()['items']
    assert len(alerts) == watch['new_alerts']
    if alerts:
        show({'first_new_paper': paper_excerpt(alerts[0]), 'found_by': alerts[0]['watch_name']})
    assert call('Bob', 'GET', '/api/watches', 200, token=b).json()['items'] == []
    call('Public', 'POST', '/api/internal/watches/run', 401)
    call('Alice', 'POST', '/api/internal/watches/run', 401, token=a)
    print('  Only a Google-signed token for the scheduler service account may run every saved search.', flush=True)
    call('Alice', 'DELETE', f"/api/watches/{watch['watch']['id']}", 204, token=a)
    assert call('Alice', 'GET', '/api/alerts', 200, token=a).json()['items'] == []

    section('Option 2 | logout revokes access')
    call('Alice', 'POST', '/api/auth/logout', 204, token=a)
    call('Alice', 'GET', '/api/papers', 401, token=a)
    call('Alice', 'GET', f'{path}/bibtex', 401, token=a)

    section('Option 2 | failed-login lockout')
    guesser = {'username': f'nobody_{suffix}'}
    for _ in range(5):
        call('Attacker', 'POST', '/api/auth/login', 401, body={**guesser, 'password': token_urlsafe(16)})
    locked = call('Attacker', 'POST', '/api/auth/login', 429, body={**guesser, 'password': token_urlsafe(16)})
    show({'error': locked.json()['error'], 'retry_after_seconds': int(locked.headers['Retry-After'])})

    section('Option 2 | password change revokes every session')
    first = call('Alice', 'POST', '/api/auth/login', 200, body=alice).json()['token']
    second = call('Alice', 'POST', '/api/auth/login', 200, body=alice).json()['token']
    show(call('Alice', 'GET', '/api/auth/session', 200, token=first).json())
    replacement = token_urlsafe(24)
    call('Alice', 'POST', '/api/auth/password', 403, token=first,
         body={'current_password': token_urlsafe(16), 'new_password': replacement})
    call('Alice', 'POST', '/api/auth/password', 204, token=first,
         body={'current_password': alice['password'], 'new_password': replacement})
    call('Alice', 'GET', '/api/papers', 401, token=first)
    call('Alice', 'GET', '/api/papers', 401, token=second)
    call('Alice', 'POST', '/api/auth/login', 401, body=alice)
    alice['password'] = replacement
    a = call('Alice', 'POST', '/api/auth/login', 200, body=alice).json()['token']

    section('Option 2 | sign out everywhere')
    other = call('Bob', 'POST', '/api/auth/login', 200, body=bob).json()['token']
    call('Bob', 'POST', '/api/auth/logout-all', 204, token=b)
    call('Bob', 'GET', '/api/papers', 401, token=b)
    call('Bob', 'GET', '/api/papers', 401, token=other)
    b = call('Bob', 'POST', '/api/auth/login', 200, body=bob).json()['token']

    section('Option 2 | delete the disposable accounts')
    call('Alice', 'DELETE', '/api/auth/account', 403, token=a, body={'password': token_urlsafe(16)})
    call('Alice', 'DELETE', '/api/auth/account', 204, token=a, body={'password': alice['password']})
    call('Alice', 'GET', '/api/papers', 401, token=a)
    call('Alice', 'POST', '/api/auth/login', 401, body=alice)
    call('Bob', 'DELETE', '/api/auth/account', 204, token=b, body={'password': bob['password']})
    print(f'Passed all {counter} HTTP checks against {base_url}.')


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', required=True)
    parser.add_argument('--pause', action='store_true', help='Pause before each API call.')
    parser.add_argument('--intake', action='store_true', help='Also check the journal and shortlist preview.')
    options = parser.parse_args()
    origin = urlsplit(options.base_url)
    if (origin.scheme not in ('http', 'https') or not origin.hostname or origin.username is not None
            or origin.path not in ('', '/') or origin.query or origin.fragment):
        parser.error('--base-url must be an HTTP(S) origin without credentials, a path, query, or fragment')
    run(options.base_url.rstrip('/'), options.pause, options.intake)
