"""WSGI entry point for a production server.

``flask run`` builds the application itself and is for development. A
production server imports one object::

    gunicorn stratus.wsgi:application
    waitress-serve --call stratus:create_app

Configuration comes from the usual three layers. This module holds none
of its own.
"""

from . import create_app

application = create_app()
