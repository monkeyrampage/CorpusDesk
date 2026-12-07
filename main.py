"""Flask application entry point for Paper Queue."""

import os

from flask import Flask, Response, request
from werkzeug.exceptions import HTTPException

from auth import auth
from papers import papers

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 32 * 1024
app.register_blueprint(auth)
app.register_blueprint(papers)


@app.get('/')
def health():
    """Report process health without querying an external dependency."""
    return {'status': 'ok', 'commit': os.environ.get('BUILD_SHA')}


@app.errorhandler(HTTPException)
def json_error(error):
    """Return consistent JSON while retaining headers such as Allow on a 405."""
    response = error.get_response()
    response.set_data(app.json.dumps({'error': error.description, 'status': error.code}))
    response.content_type = 'application/json'
    if error.code == 401:
        response.headers['WWW-Authenticate'] = 'Bearer'
    return response


@app.after_request
def prevent_api_caching(response):
    """Keep bearer tokens and private results out of shared HTTP caches."""
    if request.path.startswith('/api/'):
        response.headers['Cache-Control'] = 'no-store'
    return response


def paper_queue_http(incoming):
    """Forward a Cloud Run functions request to the same Flask route table."""
    return Response.from_app(app.wsgi_app, incoming.environ)
