import os
import secrets

import flask.testing
import pytest

import stratus
from stratus import csrf


class Client(flask.testing.FlaskClient):
    """Send the CSRF token with each POST, as a browser does.

    The guard stays enabled in every test. Tests of the guard itself
    pass ``csrf_token=False`` or supply their own token.
    """

    def post(self, *args, csrf_token=True, **kwargs):
        if not csrf_token:
            return super().post(*args, **kwargs)
        given = kwargs.get("data")
        if given is None:
            kwargs["data"] = {csrf.FIELD: self.token()}
        elif isinstance(given, dict) and csrf.FIELD not in given:
            kwargs["data"] = {**given, csrf.FIELD: self.token()}
        return super().post(*args, **kwargs)

    def token(self):
        with self.session_transaction() as session:
            held = session.get(csrf.FIELD)
            if not held:
                held = secrets.token_urlsafe(csrf.LENGTH)
                session[csrf.FIELD] = held
        return held


@pytest.fixture
def app(monkeypatch):
    # Ignore this machine's local_settings.py.
    monkeypatch.setenv(stratus.LOCAL_SETTINGS_VARIABLE, os.devnull)
    built = stratus.create_app(
        TESTING=True,
        SECRET_KEY="test",
        AUTH_URL="https://keystone.test/v3",
        USER_DOMAIN_NAME="Default",
    )
    built.test_client_class = Client
    return built


@pytest.fixture
def client(app):
    return app.test_client()


class FakeResource:
    """Stand in for any resource a listing or show page renders.

    Unset attributes return None. Every column and formatter accepts
    None, so a new kind in the registry needs no change here.
    """

    def __init__(self, **known):
        self.__dict__.update(known)

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return None

    def to_dict(self, ignore_none=False, **kw):
        return dict(self.__dict__)
