"""Check the public health endpoint without cloud credentials."""

import unittest

from main import app


class HealthTest(unittest.TestCase):
    def test_health_is_available_without_authentication(self):
        response = app.test_client().get('/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['status'], 'ok')
