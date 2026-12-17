"""Server-side sessions.

Flask signs its session cookie but does not encrypt it, so anything
stored there is readable in the browser. A Keystone token is a bearer
credential and must not be.

The cookie holds an unguessable name. The session itself is kept in a
store on the server. ``ExpiringStore`` keeps records in memory, which
suits a single process. ``FileStore`` keeps them in files shared by every
worker on a host. ``install`` accepts anything with ``read``, ``write``
and ``drop``.
"""

import copy
import datetime
import hashlib
import json
import os
import pathlib
import re
import secrets
import tempfile
import threading
import time

import flask
import flask.sessions
from werkzeug.datastructures import CallbackDict

# Session key holding the moment the token expires.
EXPIRY = "expires_at"

# 256 bits, so a name cannot be guessed.
NAME_BYTES = 32

# What a name this module mints looks like: the url-safe base64 alphabet,
# and nothing else. A name arrives from a cookie and reaches whichever
# store a deployment installed, so it is checked before it gets there. A
# space or a newline is a memcached protocol injection, and a slash is a
# path. The bundled stores are safe either way; a replacement may not be.
PLAUSIBLE_NAME = re.compile(r"\A[A-Za-z0-9_-]{16,128}\Z")

# Longest a sweep may be skipped. Sweeping on every write makes each one
# cost a pass over every live record.
BETWEEN_SWEEPS = datetime.timedelta(minutes=1)


def now():
    """Return the current moment, in UTC."""
    return datetime.datetime.now(datetime.timezone.utc)


def _aware(moment):
    """Return the moment as UTC-aware. Keystone is inconsistent here."""
    if moment.tzinfo is None:
        return moment.replace(tzinfo=datetime.timezone.utc)
    return moment


class ExpiringStore:
    """Hold session records in memory, each with its own expiry.

    Access is locked, because a threaded server reads and writes records
    from several requests at once.
    """

    def __init__(self, between_sweeps=BETWEEN_SWEEPS):
        self._records = {}
        self._lock = threading.Lock()
        self._between_sweeps = between_sweeps
        self._swept = now() - between_sweeps

    def read(self, name):
        with self._lock:
            found = self._records.get(name)
            if found is None:
                return None
            contents, expires = found
            if expires <= now():
                del self._records[name]
                return None
            # Deep, because the session holds a dict inside a dict. A
            # shallow copy would let two requests share one cloud record
            # and write through to the store unnoticed.
            return copy.deepcopy(contents)

    def write(self, name, contents, expires):
        with self._lock:
            self._sweep()
            self._records[name] = (copy.deepcopy(contents), expires)

    def drop(self, name):
        with self._lock:
            self._records.pop(name, None)

    def _sweep(self):
        # Expired records are never read again, so they are removed in
        # passing rather than by a timer. Not on every write: that costs
        # a pass over every record each time anybody logs in.
        moment = now()
        if moment - self._swept < self._between_sweeps:
            return
        self._swept = moment
        for name in [n for n, (_, when) in self._records.items() if when <= moment]:
            del self._records[name]

    def __len__(self):
        with self._lock:
            return len(self._records)


class FileStore:
    """Hold session records as files, shared by every worker on a host.

    An in-memory store is private to one process. Behind ``gunicorn -w
    4`` a session would be found only by the worker that created it.

    The name from the cookie is hashed before it is used as a filename,
    so a browser cannot direct a read or write outside this directory.

    Expiry is held as the file's modification time, so sweeping requires
    a stat rather than a read.
    """

    def __init__(self, directory, between_sweeps=BETWEEN_SWEEPS):
        self._between_sweeps = between_sweeps
        self._swept = now() - between_sweeps
        self.directory = pathlib.Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        # The records contain bearer tokens.
        self.directory.chmod(0o700)

    def _path(self, name):
        return self.directory / hashlib.sha256(name.encode()).hexdigest()

    def read(self, name):
        path = self._path(name)
        try:
            if path.stat().st_mtime <= time.time():
                path.unlink(missing_ok=True)
                return None
            return json.loads(path.read_text())
        except (OSError, ValueError):
            # Missing, unreadable, or partly written. None is a session.
            return None

    def write(self, name, contents, expires):
        self._sweep()
        path = self._path(name)
        moment = expires.timestamp()
        handle, temporary = tempfile.mkstemp(dir=self.directory, suffix=".part")
        with os.fdopen(handle, "w") as writing:
            json.dump(contents, writing)
        os.chmod(temporary, 0o600)
        os.utime(temporary, (moment, moment))
        # Renaming is atomic, so a concurrent read sees one whole record
        # or the other.
        os.replace(temporary, path)

    def drop(self, name):
        self._path(name).unlink(missing_ok=True)

    def _sweep(self):
        # Throttled, as the in-memory store is: a sweep stats every file.
        if now() - self._swept < self._between_sweeps:
            return
        self._swept = now()
        moment = time.time()
        for path in self.directory.iterdir():
            if path.suffix == ".part":
                continue  # another worker is writing
            try:
                if path.stat().st_mtime <= moment:
                    path.unlink()
            except OSError:
                pass  # another worker removed it first

    def __len__(self):
        return len([p for p in self.directory.iterdir() if p.suffix != ".part"])


class Session(CallbackDict, flask.sessions.SessionMixin):
    """A session that knows its own name."""

    def __init__(self, contents=None, name=None):
        super().__init__(contents or {}, lambda _: setattr(self, "modified", True))
        self.name = name
        self.modified = False
        # Set when the request arrived naming a session that is gone, so
        # the login page can say so rather than appearing for no reason.
        self.stale = False


class ServerSide(flask.sessions.SessionInterface):
    """Keep the session on the server and send the browser its name."""

    session_class = Session

    def __init__(self, store):
        self.store = store

    def open_session(self, app, request):
        name = request.cookies.get(self.get_cookie_name(app))
        if name and PLAUSIBLE_NAME.match(name):
            contents = self.store.read(name)
            if contents is not None:
                return self.session_class(contents, name=name)
        fresh = self.session_class()
        if name:
            # A cookie naming nothing: expired, dropped, or never ours.
            # Marked modified so the reply clears it rather than leaving
            # the browser to send it again on every request.
            fresh.stale = True
            fresh.modified = True
        return fresh

    def save_session(self, app, session, response):
        cookie = self.get_cookie_name(app)
        flags = {
            "domain": self.get_cookie_domain(app),
            "path": self.get_cookie_path(app),
            "secure": self.get_cookie_secure(app),
            "httponly": self.get_cookie_httponly(app),
            "samesite": self.get_cookie_samesite(app),
        }
        if session.accessed:
            response.vary.add("Cookie")

        if not session:
            if session.name:
                self.store.drop(session.name)
                session.name = None
            if session.modified:
                response.delete_cookie(cookie, **flags)
                response.vary.add("Cookie")
            return

        if not session.modified:
            # Unchanged, and the record already has an absolute expiry,
            # so there is nothing to write.
            return

        if session.name is None:
            session.name = secrets.token_urlsafe(NAME_BYTES)
        expires = self.expiry_of(app, session)
        self.store.write(session.name, dict(session), expires)
        response.set_cookie(cookie, session.name, expires=expires, **flags)
        response.vary.add("Cookie")

    def expiry_of(self, app, session):
        """Return when this record dies.

        A session that has never held a token is an anonymous visitor
        who has seen a form, and is kept only long enough to submit it.
        Logging in always stamps EXPIRY, so the absence of one means
        nobody has.
        """
        stamped = session.get(EXPIRY)
        if not stamped:
            return now() + app.config["ANONYMOUS_SESSION_LIFETIME"]
        lifetime = now() + app.permanent_session_lifetime
        return min(lifetime, _aware(datetime.datetime.fromisoformat(stamped)))


def install(app, store=None):
    app.session_interface = ServerSide(store if store is not None else chosen(app))


def chosen(app):
    """Return the store the configuration asks for.

    A path selects ``FileStore``. No path selects ``ExpiringStore``,
    which suits one process only.
    """
    directory = app.config.get("SESSION_STORE_PATH")
    return FileStore(directory) if directory else ExpiringStore()


def _store():
    return flask.current_app.session_interface.store


def renew():
    """Give the session a new name and discard the old record.

    Called on login, to prevent session fixation.
    """
    session = flask.session
    if getattr(session, "name", None):
        _store().drop(session.name)
    # Emptied as well as renamed. Nothing survives a login, including
    # the CSRF token.
    session.clear()
    session.name = None
    session.modified = True


def expired():
    """Return whether this request named a session that no longer exists."""
    return getattr(flask.session, "stale", False)


def destroy():
    """Discard the session on the server as well as in the browser."""
    session = flask.session
    if getattr(session, "name", None):
        _store().drop(session.name)
        session.name = None
    session.clear()
    session.modified = True
