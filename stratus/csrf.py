"""Cross-site request forgery protection.

A browser sends its cookies with any request, including one that another
site triggered. A session cookie alone therefore proves nothing about the
origin of a form. Each form carries a token held in the session, and the
token is checked before an unsafe method runs.

``SameSite=Lax`` blocks the same attack, but depends on the browser
honouring it. The token does not.
"""

import secrets

import flask

FIELD = "csrf_token"
LENGTH = 32

# The methods that are supposed to change nothing, and so need no proof.
SAFE = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})


def token():
    """Return the token for this session, creating it on first use."""
    held = flask.session.get(FIELD)
    if not held:
        held = secrets.token_urlsafe(LENGTH)
        flask.session[FIELD] = held
    return held


def guard():
    """Reject an unsafe request that does not carry a valid token."""
    if flask.request.method in SAFE:
        return None
    held = flask.session.get(FIELD)
    given = flask.request.form.get(FIELD, "")
    # compare_digest, so comparison time does not reveal the token.
    if not held or not secrets.compare_digest(given, held):
        return flask.render_template("stale.html"), 400
    return None


def register(app):
    app.before_request(guard)
    app.jinja_env.globals["csrf_token"] = token
