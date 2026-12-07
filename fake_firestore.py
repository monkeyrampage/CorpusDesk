"""An in-memory stand-in for the Firestore calls CorpusDesk makes, for tests and local demos.

It is not deployed (see .gcloudignore). Documents live in one dict keyed by path, guarded by a
lock so threaded tests and the local demo server behave consistently.
"""

from contextlib import ExitStack
from datetime import datetime
import secrets
import string
import threading
from unittest.mock import patch

from google.api_core.exceptions import Conflict, NotFound
from google.cloud.firestore_v1.transforms import ArrayRemove, ArrayUnion, Increment, Sentinel

MODULES = ('auth', 'papers', 'library', 'summaries', 'admin', 'watches')
ID_ALPHABET = string.ascii_letters + string.digits


class Snapshot:
    """A read-only copy of one document at the time it was read."""

    def __init__(self, reference, data):
        self.reference, self.id = reference, reference.id
        self._data = data
        self.exists = data is not None

    def get(self, field):
        """Return one field, raising KeyError when it is absent, like Firestore."""
        return self._data[field]

    def to_dict(self):
        """Return a copy of the stored fields, or None for a missing document."""
        return dict(self._data) if self._data is not None else None


class Document:
    """A reference to one document path."""

    def __init__(self, store, path):
        self.store, self.path = store, path
        self.id = path.rsplit('/', 1)[-1]

    def get(self, **_):
        with self.store.lock:
            data = self.store.data.get(self.path)
            return Snapshot(self, dict(data) if data is not None else None)

    def create(self, data, **_):
        with self.store.lock:
            if self.path in self.store.data:
                raise Conflict('Document already exists.')
            self.store.data[self.path] = apply_changes({}, data)

    def set(self, data, merge=False, **_):
        with self.store.lock:
            current = dict(self.store.data.get(self.path, {})) if merge else {}
            self.store.data[self.path] = apply_changes(current, data)

    def update(self, data, **_):
        with self.store.lock:
            if self.path not in self.store.data:
                raise NotFound('No document to update.')
            self.store.data[self.path] = apply_changes(dict(self.store.data[self.path]), data)

    def delete(self, option=None, **_):
        with self.store.lock:
            if option is not None and self.path not in self.store.data:
                raise NotFound('No document to delete.')
            self.store.data.pop(self.path, None)

    def collection(self, name):
        return Collection(self.store, f'{self.path}/{name}')

    @property
    def parent(self):
        return Collection(self.store, self.path.rsplit('/', 1)[0])


def apply_changes(current, changes):
    """Apply plain values and the Increment, ArrayUnion, ArrayRemove, and DELETE_FIELD transforms."""
    for key, value in changes.items():
        if isinstance(value, Increment):
            current[key] = current.get(key, 0) + value.value
        elif isinstance(value, ArrayRemove):
            current[key] = [item for item in current.get(key, []) if item not in value.values]
        elif isinstance(value, ArrayUnion):
            current[key] = current.get(key, []) + [item for item in value.values
                                                   if item not in current.get(key, [])]
        elif isinstance(value, Sentinel):
            current.pop(key, None)
        else:
            current[key] = value
    return current


def matches(data, condition):
    """Evaluate one FieldFilter against stored fields."""
    value = data.get(condition.field_path)
    operator, expected = condition.op_string, condition.value
    if operator == '==':
        return value == expected
    if operator == 'array_contains':
        return isinstance(value, list) and expected in value
    if value is None:
        return False
    return {'>': value > expected, '>=': value >= expected,
            '<': value < expected, '<=': value <= expected}[operator]


class Query:
    """A filtered, ordered, limited view of one collection."""

    def __init__(self, store, path, filters=(), order=None, size=None, group=False):
        self.store, self.path = store, path
        self.filters, self.order, self.size, self.group = list(filters), order, size, group

    def _copy(self, **changes):
        options = {'filters': self.filters, 'order': self.order, 'size': self.size, 'group': self.group,
                   **changes}
        return Query(self.store, self.path, **options)

    def where(self, filter):
        return self._copy(filters=self.filters + [filter])

    def order_by(self, field, direction='ASCENDING'):
        return self._copy(order=(field, direction))

    def limit(self, count):
        return self._copy(size=count)

    def _member(self, path):
        """A direct child of this collection, or of any collection with this name for a group query."""
        if self.group:
            parts = path.split('/')
            return len(parts) >= 2 and len(parts) % 2 == 0 and parts[-2] == self.path
        prefix = self.path + '/'
        return path.startswith(prefix) and '/' not in path[len(prefix):]

    def stream(self, **_):
        with self.store.lock:
            rows = [(path, dict(data)) for path, data in self.store.data.items()
                    if self._member(path) and all(matches(data, condition) for condition in self.filters)]
        if self.order:
            field, direction = self.order
            rows.sort(key=lambda row: row[1].get(field) or datetime.min,
                      reverse=str(direction).upper().startswith('DESC'))
        if self.size is not None:
            rows = rows[:self.size]
        return [Snapshot(Document(self.store, path), data) for path, data in rows]

    def count(self):
        total = len(self.stream())

        class Aggregate:
            def get(self, **_):
                return [[type('Result', (), {'value': total})()]]
        return Aggregate()


class Collection(Query):
    """A collection reference that can also create documents."""

    def __init__(self, store, path):
        super().__init__(store, path)
        self.id = path.rsplit('/', 1)[-1]

    @property
    def parent(self):
        return Document(self.store, self.path.rsplit('/', 1)[0]) if '/' in self.path else None

    def document(self, name=None):
        name = name or ''.join(secrets.choice(ID_ALPHABET) for _ in range(20))
        return Document(self.store, f'{self.path}/{name}')

    def add(self, data):
        reference = self.document()
        reference.create(data)
        return None, reference

    def list_documents(self):
        return [snapshot.reference for snapshot in self.stream()]


class Batch:
    """Queue deletes and updates until commit."""

    def __init__(self):
        self.operations = []

    def delete(self, reference):
        self.operations.append(lambda: reference.delete())

    def update(self, reference, data):
        self.operations.append(lambda: reference.update(data))

    def commit(self):
        for operation in self.operations:
            operation()


class FakeFirestore:
    """The client object returned by get_db() during a test."""

    def __init__(self):
        self.data = {}
        self.lock = threading.RLock()

    def collection(self, name):
        return Collection(self, name)

    def collection_group(self, name):
        return Query(self, name, group=True)

    def get_all(self, references):
        return [reference.get() for reference in references]

    def write_option(self, **_):
        return object()

    def batch(self):
        return Batch()

    def install(self):
        """Patch get_db() in every route module; use as a context manager."""
        stack = ExitStack()
        for module in MODULES:
            stack.enter_context(patch(f'{module}.get_db', return_value=self))
        return stack


def seed_account(store, username, *, password='correct-horse-battery', role=None, disabled=False):
    """Create an account and a live session, returning the Authorization header for it."""
    from datetime import UTC, timedelta
    from hashlib import sha256
    from werkzeug.security import generate_password_hash

    account = {'password_hash': generate_password_hash(password, method='scrypt'),
               'created_at': datetime.now(UTC)}
    if role:
        account['role'] = role
    if disabled:
        account['disabled'] = True
    store.collection('accounts').document(username).create(account)
    token = secrets.token_urlsafe(32)
    store.collection('sessions').document(sha256(token.encode()).hexdigest()).create({
        'user': username, 'expires_at': datetime.now(UTC) + timedelta(hours=1),
    })
    return {'Authorization': f'Bearer {token}'}


def seed_paper(store, username, paper_id, **fields):
    """Store a paper in a reader's queue with sensible defaults."""
    from datetime import UTC
    now = datetime.now(UTC)
    record = {'doi': f'10.1000/{paper_id[:6]}', 'title': 'Untitled', 'authors': [], 'year': 2024,
              'url': '', 'source': 'Crossref', 'status': 'to_read', 'notes': '', 'tags': [],
              'collections': [], 'created_at': now, 'updated_at': now, **fields}
    store.collection('accounts').document(username).collection('papers').document(paper_id).create(record)
    return record
