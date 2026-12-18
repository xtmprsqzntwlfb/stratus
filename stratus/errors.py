"""Map cloud failures to responses.

openstacksdk and keystoneauth raise from two separate exception trees.
Between them a request can fail in several ways that are not application
bugs: an expired token, a project the account may not enter, a service
missing from the catalogue, a service that does not respond.

Every such failure is mapped here. Views call the cloud without their own
try blocks. Four outcomes are possible:

==========================  ==============================================
Expired token               Log out and redirect to the login form
Denied or absent            404, with no further detail
Service unavailable         503, naming the service
Anything else               500, with a request id recorded in the log
==========================  ==============================================

Three handlers are registered: one per exception tree, plus a catch-all.
Flask walks the exception's MRO to select a handler, and both trees
descend from Exception. ``respond_to`` does the sorting, so the rules
read as one list.
"""

import contextlib
import logging
import uuid

import flask
import keystoneauth1.exceptions
import openstack.exceptions
import werkzeug.exceptions

from . import auth

log = logging.getLogger(__name__)

# Failures of the service rather than of the request: no endpoint, no
# route to it, a TLS error, or a 5xx response.
UNWELL = (
    # ServiceDisabledException rather than its parent ConfigException.
    # The parent also covers a bad local setting, such as an unreadable
    # CA bundle, which is this deployment's fault and needs the traceback
    # that the unavailable page does not log.
    openstack.exceptions.ServiceDisabledException,
    openstack.exceptions.EndpointNotFound,
    openstack.exceptions.ResourceTimeout,
    openstack.exceptions.ServiceDiscoveryException,
    keystoneauth1.exceptions.ConnectionError,  # refused, timed out, bad TLS
    keystoneauth1.exceptions.DiscoveryFailure,
    keystoneauth1.exceptions.EndpointNotFound,
    keystoneauth1.exceptions.HttpServerError,
)

# A refusal and an absence get the same response, so the difference
# between them cannot be used to discover what exists.
DENIED_OR_ABSENT = (
    openstack.exceptions.ForbiddenException,
    openstack.exceptions.NotFoundException,
    keystoneauth1.exceptions.Forbidden,
    keystoneauth1.exceptions.NotFound,
)

# A 4xx other than these is the service explaining why it will not do
# what was asked: a rate limit, a quota reached, a conflicting state.
# The request reached the service and the service answered, so this is
# neither an outage nor a fault in this application.
NOT_A_REFUSAL = (401, 403, 404)


# Failures of a cloud rather than of this code. Both trees, because they
# are separate and a service that is merely unreachable raises from the
# keystoneauth one, which is exactly the case an enrichment must survive.
CLOUD_TROUBLE = (
    openstack.exceptions.SDKException,
    keystoneauth1.exceptions.ClientException,
)

# Where a request collects the things it could not find out.
GAPS = "gaps"


def optionally(lookup, instead, about=""):
    """Run an enrichment lookup, returning ``instead`` if it fails.

    A page has one call it requires: the list or show it is named after.
    Any further lookup is an enrichment, such as a name to display in
    place of an id. A failed enrichment leaves the id or a blank value
    and the page still renders.

    The failure is recorded on the page and in the log, because a blank
    caused by a failure is otherwise indistinguishable from a blank
    value.

    Only the two cloud exception trees are caught. A TypeError here is an
    application bug and propagates.
    """
    try:
        return lookup()
    except CLOUD_TROUBLE as missed:
        log.warning("could not fetch %s [%s]: %s", about or "an extra", request_id(), missed)
        note_gap(about)
        return instead


def note_gap(about):
    if not about or not flask.has_request_context():
        return
    noted = getattr(flask.g, GAPS, None)
    if noted is None:
        noted = []
        setattr(flask.g, GAPS, noted)
    if about not in noted:
        noted.append(about)


def gaps():
    """Return the enrichments this request could not retrieve."""
    if not flask.has_request_context():
        return []
    return getattr(flask.g, GAPS, [])


def register(app):
    app.before_request(_tag)
    app.context_processor(lambda: {"gaps": gaps()})
    app.register_error_handler(404, lambda error: not_found())
    app.register_error_handler(openstack.exceptions.SDKException, respond_to)
    app.register_error_handler(keystoneauth1.exceptions.ClientException, respond_to)
    app.register_error_handler(Exception, respond_to)


def respond_to(failure):
    """Map one failure to one of the four outcomes."""
    if isinstance(failure, werkzeug.exceptions.HTTPException):
        # A 405 or 413 that Flask raised deliberately. Flask renders
        # these itself.
        return failure
    if _token_is_finished(failure) or _identity_lost_the_token(failure):
        return session_over()
    if _denied_or_absent(failure):
        return not_found()
    if _unwell(failure):
        return unavailable(failure)
    if was_declined(failure):
        return declined(failure)
    return unexpected(failure)


def _status(failure):
    """Return the HTTP status, under either tree's attribute name."""
    return getattr(failure, "status_code", None) or getattr(
        failure, "http_status", None
    )


def _token_is_finished(failure):
    return (
        isinstance(failure, keystoneauth1.exceptions.Unauthorized)
        or _status(failure) == 401
    )


def _identity_lost_the_token(failure):
    """Tell a revoked token apart from a record that is simply missing.

    Keystone answers 404 "Failed to validate token" to a request made
    with a revoked token, because the token it names is gone. The same
    status from the identity service can equally mean the project asked
    for does not exist, so the token itself is checked before the page
    is called absent. That costs one request, and only on a 404 the
    identity service raised.
    """
    if subject() != "identity" or _status(failure) != 404:
        return False
    try:
        return not auth.token_still_works()
    except CLOUD_TROUBLE:
        # Keystone cannot say. Leave the session alone and let the 404
        # stand, rather than logging someone out over an outage.
        return False


def _denied_or_absent(failure):
    return isinstance(failure, DENIED_OR_ABSENT) or _status(failure) in (403, 404)


def _unwell(failure):
    status = _status(failure)
    return isinstance(failure, UNWELL) or (status is not None and status >= 500)


def was_declined(failure):
    status = _status(failure)
    return status is not None and 400 <= status < 500 and status not in NOT_A_REFUSAL


def reason(refused):
    """Return the service's own message, without the SDK's wrapping."""
    return (getattr(refused, "details", "") or str(refused)).strip()


def session_over():
    auth.log_out()
    flask.flash("That session has expired. Log in again.", "error")
    # Carried only for a GET. The action routes take POST alone, so
    # returning to one of those after the login would be a 405.
    onward = flask.request.path if flask.request.method == "GET" else None
    return flask.redirect(flask.url_for("ui.login", next=onward))


def not_found():
    return flask.render_template("not_found.html"), 404


def unavailable(failure):
    log.warning(
        "the %s service did not answer [%s]: %s", subject(), request_id(), failure
    )
    return flask.render_template("unavailable.html", subject=subject()), 503


def declined(failure):
    """Report a request the service answered but would not carry out."""
    # warning(), not exception(): the service explained itself, so a
    # traceback of this application records nothing useful.
    log.warning(
        "the %s service declined the request [%s]: %s",
        subject(),
        request_id(),
        failure,
    )
    page = flask.render_template(
        "refused.html", subject=subject(), reason=reason(failure)
    )
    # The service's own status, so a rate limit stays a 429 rather than
    # becoming a fault of this application.
    return page, _status(failure)


def unexpected(failure):
    """Record an application bug and return a 500, or re-raise it."""
    # exception(), not error(), so the traceback is logged under the same
    # id the page displays.
    log.exception("unhandled failure [%s]", request_id())
    if _wants_raw_exceptions():
        # Under `flask run --debug`, re-raise so the interactive debugger
        # receives the exception.
        raise failure
    return flask.render_template("failure.html", request_id=request_id()), 500


def _wants_raw_exceptions():
    """Apply Flask's rule for whether exceptions propagate."""
    app = flask.current_app
    propagate = app.config.get("PROPAGATE_EXCEPTIONS")
    if propagate is None:
        return app.debug or app.testing
    return propagate


def _tag():
    flask.g.request_id = uuid.uuid4().hex[:12]


def request_id():
    if not flask.has_request_context():
        return "untagged"
    return getattr(flask.g, "request_id", "untagged")


def about(service):
    """Record which service this request is about to call."""
    flask.g.service = service


def subject():
    if not flask.has_request_context():
        return "cloud"
    return getattr(flask.g, "service", "cloud")


@contextlib.contextmanager
def scoped(project_id):
    """Yield a connection scoped to one project.

    Keystone answers alike to a token that is finished and to a request
    to scope a valid token into a project the user may not enter.
    Querying the unscoped token distinguishes them, and costs a request
    only when the scope has already failed.
    """
    # Keystone is the service in question until the scope succeeds.
    about("identity")
    connection = auth.connection(project_id)
    try:
        # Rescope here rather than on the body's first call, so a
        # refusal is known to concern the project. This costs no extra
        # request: the body triggers the same exchange and the plugin
        # caches the result.
        connection.session.get_token()
    except auth.TOKEN_IS_FINISHED:
        if not auth.token_still_works():
            # Genuinely finished. Raised as an Unauthorized whatever
            # Keystone called it, so respond_to ends the session rather
            # than reading a revoked token's 404 as a missing page.
            raise keystoneauth1.exceptions.Unauthorized(
                "the token in this session is no longer valid"
            )
        # The token is valid, so the project is at fault: either it does
        # not exist or the account may not enter it. Keystone does not say
        # which, and neither does this.
        flask.abort(404)
    # Anything the body raises belongs to the service it called, and goes
    # to respond_to.
    yield connection
