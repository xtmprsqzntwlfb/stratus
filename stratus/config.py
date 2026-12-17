"""Default configuration, the first of three layers.

Each layer overrides the one before it:

1. this module, which lets Stratus start with no configuration,
2. ``local_settings.py`` beside it, which describes one deployment,
3. ``STRATUS_`` environment variables, for a single run.

Only names in capitals are read, in all three layers.
"""

import datetime
import secrets

# Keystone endpoint, used to pre-fill the login form. Empty leaves the
# field blank.
AUTH_URL = ""

# Default Keystone domain for the user, shown in the login form.
USER_DOMAIN_NAME = "Default"

# Flask's signing key, currently unused: the session cookie carries an
# opaque name looked up on the server and needs no signature. Retained
# because Flask extensions expect it. A generated key suffices.
SECRET_KEY = secrets.token_bytes(32)

# True, a path to a CA bundle, or False to accept any TLS certificate.
VERIFY = True

# The cookie holds only a session name, but that name grants the same
# access as the token behind it, so it is guarded the same way.
SESSION_COOKIE_NAME = "stratus"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
# Disable only to run the development server over HTTP. A cookie sent in
# clear can be captured in transit.
SESSION_COOKIE_SECURE = True

# Seconds a page reporting a completed operation waits before reloading.
# Only pages carrying such a message reload.
MESSAGE_SECONDS = 5

# Rows per listing page. Zero disables paging, in which case openstacksdk
# fetches every page itself.
PAGE_SIZE = 50

# Where sessions are kept. Empty selects memory, which is private to one
# process and so suits `flask run` only. A path selects files, shared by
# every worker on the host.
SESSION_STORE_PATH = ""

# How long a session that has never held a token may live. Drawing the
# login form mints a CSRF token, so every anonymous visitor leaves a
# record. They are kept well short of a real session so that
# unauthenticated traffic cannot fill the store.
ANONYMOUS_SESSION_LIFETIME = datetime.timedelta(hours=1)

# Maximum session lifetime. A record expires with its token when that
# comes first, which it usually does.
PERMANENT_SESSION_LIFETIME = datetime.timedelta(hours=12)
