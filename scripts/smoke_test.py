"""Exercise the deployed API with two disposable accounts and no printed secrets."""

from argparse import ArgumentParser
from secrets import token_hex, token_urlsafe

import requests


def run(base_url, pause):
    """Run the rubric walkthrough, raising on any unexpected response."""
    counter = 0

    def call(actor, method, path, expected, *, token=None, body=None, params=None):
        nonlocal counter
        counter += 1
        if pause:
            input(f'[{counter:02}] {actor} {method} {path}. Press Enter to send. ')
        headers = {'Authorization': f'Bearer {token}'} if token else {}
        response = requests.request(method, f'{base_url}{path}', headers=headers,
                                    json=body, params=params, timeout=30)
        print(f'[{counter:02}] {actor} {method} {path} -> {response.status_code}', flush=True)
        assert response.status_code == expected, f'Expected HTTP {expected} at step {counter}'
        return response

    suffix = token_hex(4)
    alice = {'username': f'alice_{suffix}', 'password': token_urlsafe(24)}
    bob = {'username': f'bob_{suffix}', 'password': token_urlsafe(24)}

    call('Public', 'GET', '/', 200)
    call('Public', 'GET', '/api/papers', 401)
    call('Alice', 'POST', '/api/auth/register', 201, body=alice)
    call('Alice', 'POST', '/api/auth/register', 409, body=alice)
    call('Alice', 'POST', '/api/auth/login', 401,
         body={**alice, 'password': token_urlsafe(24)})
    a = call('Alice', 'POST', '/api/auth/login', 200, body=alice).json()['token']
    call('Bob', 'POST', '/api/auth/register', 201, body=bob)
    b = call('Bob', 'POST', '/api/auth/login', 200, body=bob).json()['token']

    items = call('Alice', 'GET', '/api/search', 200, token=a,
                 params={'q': 'serverless computing'}).json()['items']
    assert items, 'Crossref did not return any importable results'
    doi = items[0]['doi']
    print(f'  Crossref result: {items[0]["title"]} ({doi})')
    added = call('Alice', 'POST', '/api/papers', 201, token=a, body={'doi': doi})
    paper = added.json()
    assert paper['source'] == 'Crossref' and paper['doi'] == doi
    path = f'/api/papers/{paper["id"]}'
    assert added.headers['Location'] == path
    print(f'  Created: {added.headers["Location"]}')
    call('Alice', 'GET', path, 200, token=a)
    note = f'Alice reviewed this paper ({suffix})'
    update = call('Alice', 'PATCH', path, 200, token=a,
                  body={'status': 'reading', 'notes': note}).json()
    assert update['status'] == 'reading' and update['notes'] == note
    call('Alice', 'PATCH', path, 400, token=a, body={'status': 'banana'})
    repeat = call('Alice', 'POST', '/api/papers', 200, token=a,
                  body={'doi': f'https://doi.org/{doi.upper()}'}).json()
    assert repeat['id'] == paper['id'] and repeat['created_at'] == paper['created_at']
    assert repeat['notes'] == note and repeat['status'] == 'reading'
    saved = call('Alice', 'GET', '/api/papers', 200, token=a,
                 params={'status': 'reading'}).json()['items']
    assert [item['id'] for item in saved] == [paper['id']]
    print(f'  Repeat import preserved one record, reading status and note: {repeat["notes"]}')

    assert call('Bob', 'GET', '/api/papers', 200, token=b).json()['items'] == []
    call('Bob', 'GET', path, 404, token=b)
    call('Bob', 'PATCH', path, 404, token=b, body={'notes': 'Unauthorized edit'})
    call('Bob', 'DELETE', path, 404, token=b)
    assert call('Alice', 'GET', path, 200, token=a).json()['notes'] == note
    b_paper = call('Bob', 'POST', '/api/papers', 201, token=b, body={'doi': doi}).json()
    assert b_paper['id'] != paper['id']
    b_path = f'/api/papers/{b_paper["id"]}'
    call('Alice', 'DELETE', path, 204, token=a)
    call('Alice', 'GET', path, 404, token=a)
    assert call('Bob', 'GET', b_path, 200, token=b).json()['doi'] == doi
    call('Bob', 'DELETE', b_path, 204, token=b)
    call('Alice', 'POST', '/api/auth/logout', 204, token=a)
    call('Alice', 'GET', '/api/papers', 401, token=a)
    call('Bob', 'POST', '/api/auth/logout', 204, token=b)
    print(f'Passed all {counter} HTTP checks against {base_url}.')


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', required=True)
    parser.add_argument('--pause', action='store_true', help='Pause before each API call.')
    options = parser.parse_args()
    run(options.base_url.rstrip('/'), options.pause)
