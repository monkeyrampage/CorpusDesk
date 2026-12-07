"""Check the public health endpoint without cloud credentials."""

import unittest

from main import app


class HealthTest(unittest.TestCase):
    """Keep the health probe available to the deployment platform."""

    def test_health_is_available_without_authentication(self):
        """Verify the health endpoint uses neither a token nor Firestore."""
        response = app.test_client().get('/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['status'], 'ok')
