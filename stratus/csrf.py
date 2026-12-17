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
    """Return the token for this session, creating it on first use.

    Two requests that mint at once both write, and the later wins, so
    the earlier page carries a token the session no longer holds and its
    first submission is turned away. Closing that needs a store that can
    compare and set, which neither bundled store offers.
    """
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
    # Encoded first: compare_digest refuses two str unless both are
    # ASCII, so a token of "é" would raise rather than fail the check.
    # compare_digest itself, so comparison time reveals nothing.
    if not held or not secrets.compare_digest(given.encode(), held.encode()):
        return flask.render_template("stale.html"), 400
    return None


def register(app):
    app.before_request(guard)
    app.jinja_env.globals["csrf_token"] = token
