"""Flask application entry point for CorpusDesk."""

import os

from flask import Flask, Response, request
from werkzeug.exceptions import HTTPException

from admin import admin
from auth import auth
from library import library
from papers import papers
from summaries import summaries
from watches import watches

# Use a separate directory and URL so the outer Functions Framework's default
# static handler cannot serve workspace assets before the response hooks run.
app = Flask(__name__, static_folder='web', static_url_path='/assets')
app.config['MAX_CONTENT_LENGTH'] = 32 * 1024
app.register_blueprint(auth)
app.register_blueprint(papers)
app.register_blueprint(library)
app.register_blueprint(summaries)
app.register_blueprint(admin)
app.register_blueprint(watches)


@app.get('/')
def health():
    """Report process health without querying an external dependency."""
    return {'status': 'ok', 'commit': os.environ.get('BUILD_SHA')}


@app.get('/app')
def workspace():
    """Serve the browser workspace separately from the health endpoint."""
    return app.send_static_file('corpusdesk/index.html')


@app.errorhandler(HTTPException)
def json_error(error):
    """Return consistent JSON while retaining headers such as Allow on a 405."""
    response = error.get_response()
    response.set_data(app.json.dumps({'error': error.description, 'status': error.code}))
    response.content_type = 'application/json'
    if error.code == 401:
        response.headers['WWW-Authenticate'] = 'Bearer'
    return response


SECURITY_HEADERS = {
    'Strict-Transport-Security': 'max-age=31536000; includeSubDomains',
    'X-Content-Type-Options': 'nosniff',
    'X-Frame-Options': 'DENY',
    'Referrer-Policy': 'no-referrer',
    'Permissions-Policy': 'camera=(), microphone=(), geolocation=(), payment=(), usb=()',
    'Cross-Origin-Opener-Policy': 'same-origin',
    'Cross-Origin-Resource-Policy': 'same-origin',
}


@app.after_request
def protect_responses(response):
    """Protect private responses and limit the browser workspace to local assets."""
    response.headers.update(SECURITY_HEADERS)
    if request.path.startswith('/api/'):
        response.headers['Cache-Control'] = 'no-store'
    if response.mimetype == 'text/html':
        response.headers['Content-Security-Policy'] = (
            "default-src 'none'; script-src 'self'; style-src 'self'; "
            "connect-src 'self'; img-src 'self'; base-uri 'none'; "
            "form-action 'self'; frame-ancestors 'none'"
        )
        response.headers['Cache-Control'] = 'no-store'
    return response


def paper_queue_http(incoming):
    """Forward a Cloud Run functions request to the same Flask route table."""
    return Response.from_app(app.wsgi_app, incoming.environ)
