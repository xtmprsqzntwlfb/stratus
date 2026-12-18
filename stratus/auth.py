"""Keystone authentication.

Authentication parameters are passed to the openstacksdk config layer,
which builds the cloud region, session and connection. This is what
python-openstackclient does. The parameters come from the login form:
``clouds.yaml`` and the ``OS_`` environment variables are disabled.

A connection is the primary object here. The token is read from one.
"""

import functools

import flask
import keystoneauth1.exceptions
import openstack.config
import openstack.connection

from . import sessions

APP_NAME = "stratus"
APP_VERSION = "0.1.0"

# One session key, so logging out is a single deletion and no half-identity
# can survive it.
CLOUD = "cloud"

# Failures specific enough to explain. Order matters: the first match wins,
# so subclasses belong above their parents. Anything unlisted keeps its own
# wording, and anything that is not a ClientException is a bug worth a 500.
EXPLANATIONS = (
    # Raised while the connection is built rather than by the cloud.
    # Reached when OPENSTACK_HOST is unset, which leaves no auth_url to
    # name in the other wordings.
    (
        keystoneauth1.exceptions.OptionError,
        "This Stratus has no cloud configured. Set OPENSTACK_HOST.",
    ),
    (keystoneauth1.exceptions.Unauthorized, "{auth_url} rejected those credentials."),
    (
        keystoneauth1.exceptions.DiscoveryFailure,
        "{auth_url} is not a version 3 identity endpoint.",
    ),
    (keystoneauth1.exceptions.SSLError, "The TLS certificate of {auth_url} is bad."),
    (keystoneauth1.exceptions.ConnectionError, "Nothing answered at {auth_url}."),
)


class AuthError(Exception):
    """Authentication failure, with a message suitable for display."""


def _explain(failure, auth_url):
    for kind, wording in EXPLANATIONS:
        if isinstance(failure, kind):
            return wording.format(auth_url=auth_url)
    return f"{auth_url} refused the request: {failure}"


def _connect(method, **parameters):
    """Build a connection from auth parameters, the way the CLI would."""
    region = openstack.config.get_cloud_region(
        load_yaml_config=False,
        load_envvars=False,
        auth_type=method,
        auth=parameters,
        verify=flask.current_app.config["VERIFY"],
        app_name=APP_NAME,
        app_version=APP_VERSION,
    )
    return openstack.connection.Connection(config=region)


def log_in(credentials):
    """Exchange a password for a token and store it in the session.

    :raises AuthError: if Keystone refuses or cannot be reached.
    """
    try:
        # Inside the guard: building the region validates the auth
        # parameters, so an unset OPENSTACK_HOST raises here rather than
        # on the first request.
        connection = _connect("v3password", **credentials)
        # The access object carries the token and its expiry. The
        # session record expires with the token.
        granted = connection.session.auth.get_access(connection.session)
    except keystoneauth1.exceptions.ClientException as failure:
        raise AuthError(_explain(failure, credentials["auth_url"]))

    remembered = {key: value for key, value in credentials.items() if key != "password"}
    remembered["token"] = granted.auth_token
    # Rotate the session name before storing the token, to prevent
    # session fixation.
    sessions.renew()
    flask.session[CLOUD] = remembered
    # Always stamped, so that a session without one is known to be
    # anonymous. Keystone need not report an expiry; the configured
    # lifetime stands in rather than failing a good login.
    ends = granted.expires
    if ends is None:
        ends = sessions.now() + flask.current_app.permanent_session_lifetime
    flask.session[sessions.EXPIRY] = ends.isoformat()


def log_out():
    sessions.destroy()


def cloud():
    """Return what is known about the logged-in user, or None."""
    return flask.session.get(CLOUD)


def connection(project_id=None):
    """Return a connection for the current user, scoped or unscoped.

    Nothing is cached between requests.
    """
    known = cloud()
    parameters = {"auth_url": known["auth_url"], "token": known["token"]}
    if project_id is not None:
        # A project id is unique across domains. Scoping by name would
        # also need a domain.
        parameters["project_id"] = project_id
    return _connect("v3token", **parameters)


def project_name(connection):
    """Return the name of the project a connection is scoped to.

    Keystone includes the project in the scoped token, so this costs no
    request. Asking the identity service would cost one per page.
    """
    return connection.session.auth.get_access(connection.session).project_name


# What Keystone answers when the token in the session is no longer
# usable. A token that has merely aged out gives 401. A revoked one
# gives 404 "Failed to validate token", because the record it names is
# gone. Only the identity service is asked here, and the question is
# about the token alone, so a 404 cannot mean anything else.
TOKEN_IS_FINISHED = (
    keystoneauth1.exceptions.Unauthorized,
    keystoneauth1.exceptions.NotFound,
)


def token_still_works():
    """Return whether Keystone still accepts the token in the session.

    Keystone answers alike to a token that is finished and to a request
    to scope a valid token into a project the user may not enter. The
    two require different responses.
    """
    try:
        connection().session.get_user_id()
    except TOKEN_IS_FINISHED:
        return False
    return True


def login_required(view):
    @functools.wraps(view)
    def guarded(*arguments, **keywords):
        if cloud() is None:
            if sessions.expired():
                # The record went while they were using it, most often
                # because the token behind it did. Say so: an unexplained
                # login form reads as a bug.
                flask.flash("That session has expired. Log in again.", "error")
            return flask.redirect(flask.url_for("ui.login", next=flask.request.path))
        return view(*arguments, **keywords)

    return guarded
