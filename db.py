"""Share a Firestore client using the runtime's application default credentials."""

from functools import cache

from google.cloud import firestore


@cache
def get_db():
    """Connect lazily so public health and input validation need no database call."""
    return firestore.Client()
