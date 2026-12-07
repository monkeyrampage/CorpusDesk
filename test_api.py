"""Test API boundaries that do not require a live Firestore connection."""

import unittest
from unittest.mock import patch

from flask import Flask, request

from main import app, paper_queue_http


class ApiTest(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_private_papers_require_authentication(self):
        response = self.client.get('/api/papers')
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.headers['WWW-Authenticate'], 'Bearer')
        self.assertEqual(response.get_json()['status'], 401)

    def test_registration_rejects_non_object_json(self):
        response = self.client.post('/api/auth/register', json=['alice', 'password123'])
        self.assertEqual(response.status_code, 400)

    def test_registration_requires_json(self):
        response = self.client.post('/api/auth/register', data='username=alice')
        self.assertEqual(response.status_code, 415)

    def test_registration_rejects_reserved_firestore_document_ids(self):
        response = self.client.post('/api/auth/register', json={
            'username': '__name__', 'password': 'long-enough-password',
        })
        self.assertEqual(response.status_code, 400)

    def test_registration_rejects_invalid_utf8_strings(self):
        response = self.client.post('/api/auth/register', json={
            'username': 'alice', 'password': 'long-enough-password\ud800',
        })
        self.assertEqual(response.status_code, 400)

    def test_function_adapter_keeps_unhandled_errors_in_json(self):
        launcher = Flask('function_test')

        @launcher.post('/api/auth/register')
        def dispatch():
            return paper_queue_http(request)

        with patch('auth.get_db', side_effect=RuntimeError('database unavailable')):
            with self.assertLogs(level='ERROR'):
                response = launcher.test_client().post('/api/auth/register', json={
                    'username': 'alice', 'password': 'long-enough-password',
                })
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.get_json()['status'], 500)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')

    def test_normalize_pasted_doi_without_losing_suffix_punctuation(self):
        from crossref import normalize_doi

        self.assertEqual(
            normalize_doi(' https://doi.org/10.1000/EXAMPLE.(A)/B '),
            '10.1000/example.(a)/b',
        )
        self.assertIsNone(normalize_doi('https://example.com/10.1000/a'))
        self.assertIsNone(normalize_doi('10.1000/a\nb'))
        self.assertIsNone(normalize_doi('10.1000/\ud800'))

    def test_normalize_resolver_url_decodes_only_the_url_layer(self):
        from crossref import normalize_doi, to_record

        doi = '10.1000/a(b)%2f'
        resolver = to_record({'DOI': doi})['url']
        self.assertEqual(normalize_doi(resolver), doi)
        self.assertEqual(normalize_doi(doi), doi)

    def test_fetch_rejects_mismatched_provider_doi(self):
        from werkzeug.exceptions import BadGateway
        from crossref import fetch

        with app.app_context(), patch('crossref.get_message', return_value={'DOI': '10.1000/other'}):
            with self.assertRaises(BadGateway):
                fetch('10.1000/requested')
