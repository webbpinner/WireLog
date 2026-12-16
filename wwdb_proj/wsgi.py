"""
WSGI config for wwdb_proj project: gunicorn serves `application`.
"""

import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'wwdb_proj.settings')

django_application = get_wsgi_application()


def under_prefix(app, prefix):
    """Serve app under prefix (WIRELOG_URL_PREFIX): a request whose path starts with it has it
    taken off, as when nginx passes the path on whole; one without it (nginx stripped it, or
    the port is used directly) is served as it is. Either way the URLs WireLog makes start
    with the prefix (FORCE_SCRIPT_NAME)."""
    def wrapped(environ, start_response):
        path = environ.get('PATH_INFO', '')
        if path == prefix or path.startswith(prefix + '/'):
            environ['PATH_INFO'] = path[len(prefix):] or '/'
        environ['SCRIPT_NAME'] = prefix
        return app(environ, start_response)
    return wrapped


def make_application():
    from django.conf import settings
    return under_prefix(django_application, settings.URL_PREFIX) if settings.URL_PREFIX else django_application


application = make_application()
