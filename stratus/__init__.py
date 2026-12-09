"""Stratus, a lightweight web interface for OpenStack."""

import os

import flask

from . import config, csrf, errors, sessions, views

__version__ = "0.1.0"

# Deployment settings, kept beside this file and out of version control,
# as in Horizon. STRATUS_LOCAL_SETTINGS points elsewhere when the package
# is installed rather than run from a checkout.
LOCAL_SETTINGS = "local_settings.py"
LOCAL_SETTINGS_VARIABLE = "STRATUS_LOCAL_SETTINGS"


def _load_local_settings(app):
    elsewhere = os.environ.get(LOCAL_SETTINGS_VARIABLE)
    if elsewhere:
        # Named explicitly, so a missing file is an error rather than an
        # unconfigured cloud.
        app.config.from_pyfile(elsewhere)
    else:
        app.config.from_pyfile(LOCAL_SETTINGS, silent=True)


def create_app(**overrides):
    app = flask.Flask(__name__)
    # Indent block tags with the surrounding markup without emitting the
    # blank lines that would otherwise result.
    app.jinja_options = {"trim_blocks": True, "lstrip_blocks": True}
    app.config.from_object(config)
    _load_local_settings(app)
    app.config.from_prefixed_env("STRATUS")
    app.config.update(overrides)
    app.register_blueprint(views.bp)
    sessions.install(app)
    errors.register(app)
    csrf.register(app)
    return app
