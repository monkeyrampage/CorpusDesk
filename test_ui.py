"""Verify the browser entry point and the policies that protect it."""

import re
import unittest

from main import app


class UiTest(unittest.TestCase):
    """Keep the browser workspace separate from the existing health endpoint."""

    def test_app_has_a_restrictive_content_security_policy(self):
        """Require externally loaded same-origin scripts and prohibit framing."""
        with app.test_client().get('/app') as response:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.mimetype, 'text/html')
            self.assertIn(b'<title>CorpusDesk</title>', response.data)
            self.assertIn(b'id="journal-screen"', response.data)
            self.assertIn(b'id="doi-shortlist"', response.data)
            self.assertIn(b'id="account-panel"', response.data)
            self.assertIn(b'id="queue-tools"', response.data)
            for marker in (b'id="admin-panel"', b'id="paper-dialog"', b'id="help-dialog"', b'id="collection-bar"',
                           b'id="bulk-bar"', b'id="activity"', b'id="guide"'):
                self.assertIn(marker, response.data)
            policy = response.headers['Content-Security-Policy']
            self.assertIn("default-src 'none'", policy)
            self.assertIn("script-src 'self'", policy)
            self.assertIn("connect-src 'self'", policy)
            self.assertIn("frame-ancestors 'none'", policy)
            self.assertNotIn('unsafe-inline', policy)

    def test_app_assets_are_served_from_the_same_origin(self):
        """Check that the local resources are packaged with the Flask service."""
        assets = [('app.css', 'text/css'), ('app.js', 'javascript'), ('intake.js', 'javascript'),
                  ('account.js', 'javascript'), ('library.js', 'javascript'), ('details.js', 'javascript'),
                  ('admin.js', 'javascript'), ('guide.js', 'javascript'), ('favicon.svg', 'image/svg+xml')]
        for name, mimetype in assets:
            with self.subTest(name=name), app.test_client().get(f'/assets/corpusdesk/{name}') as response:
                self.assertEqual(response.status_code, 200)
                self.assertIn(mimetype, response.mimetype)
                self.assertEqual(response.headers['X-Content-Type-Options'], 'nosniff')

    def test_old_framework_static_path_no_longer_serves_the_workspace(self):
        """Prevent the default static handler from bypassing our headers."""
        response = app.test_client().get('/static/paper-queue/app.js')
        self.assertEqual(response.status_code, 404)

    def test_every_script_the_page_loads_is_packaged(self):
        """Catch a script tag that points at a file missing from the deployment."""
        page = app.test_client().get('/app').get_data(as_text=True)
        scripts = re.findall(r'<script src="assets/([^"]+)"', page)
        self.assertGreaterEqual(len(scripts), 7)
        for path in scripts:
            with self.subTest(path=path), app.test_client().get(f'/assets/{path}') as response:
                self.assertEqual(response.status_code, 200)
