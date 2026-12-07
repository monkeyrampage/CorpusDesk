"""Grant or revoke the administrator role for an existing CorpusDesk account.

The API deliberately has no route that can grant the admin role, so a compromised admin
session cannot create more administrators. A project owner runs this script instead; it
writes the single `role` field through the Firestore REST API with the caller's own
Google Cloud credentials (`gcloud auth print-access-token`).

    python scripts/set_role.py PROJECT_ID USERNAME admin
    python scripts/set_role.py PROJECT_ID USERNAME reader

The change takes effect on the account's next request: admin routes re-read the role
from Firestore every time.
"""

from argparse import ArgumentParser
import re
import shutil
import subprocess
import sys

import requests

USERNAME = re.compile(r'[a-z0-9_]{3,30}')
PROJECT = re.compile(r'[a-z][a-z0-9-]{4,61}[a-z0-9]')


def access_token():
    """Return a short-lived OAuth token for the signed-in gcloud user, never printing it."""
    gcloud = shutil.which('gcloud') or shutil.which('gcloud.cmd')
    if not gcloud:
        sys.exit('gcloud was not found on PATH. Install the Google Cloud CLI and sign in first.')
    result = subprocess.run([gcloud, 'auth', 'print-access-token'], capture_output=True, text=True, check=False)
    if result.returncode != 0 or not result.stdout.strip():
        sys.exit('Could not get an access token. Run `gcloud auth login` and try again.')
    return result.stdout.strip()


def main():
    """Validate the arguments, then set or clear the role field on one existing account."""
    parser = ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('project', help='Google Cloud project ID that holds the Firestore database')
    parser.add_argument('username', help='existing CorpusDesk username')
    parser.add_argument('role', choices=('admin', 'reader'))
    args = parser.parse_args()
    name = args.username.lower()
    if not USERNAME.fullmatch(name) or not PROJECT.fullmatch(args.project):
        sys.exit('Check the project ID and username.')

    url = (f'https://firestore.googleapis.com/v1/projects/{args.project}'
           f'/databases/(default)/documents/accounts/{name}')
    # The update mask names only `role`, so no other account field (such as the password
    # hash) is read or changed. An empty body with that mask removes the field: readers
    # simply have no role. `currentDocument.exists` refuses to create a new account.
    params = {'updateMask.fieldPaths': 'role', 'currentDocument.exists': 'true', 'mask.fieldPaths': 'role'}
    body = {'fields': {'role': {'stringValue': 'admin'}}} if args.role == 'admin' else {}
    response = requests.patch(url, params=params, json=body, timeout=20,
                              headers={'Authorization': f'Bearer {access_token()}'})
    if response.status_code in (400, 404) and 'NOT_FOUND' in response.text:
        sys.exit(f'No account named {name} exists.')
    if not response.ok:
        sys.exit(f'Firestore refused the change: HTTP {response.status_code}.')
    print(f'{name} is now {"an administrator" if args.role == "admin" else "a reader"}.')


if __name__ == '__main__':
    main()
