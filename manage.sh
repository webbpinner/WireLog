#!/bin/bash
#
# Run one of WireLog's management commands, the same way for either install:
#
#   ./manage.sh createsuperuser
#   ./manage.sh changepassword <username>
#   ./manage.sh write_cruise_package
#
# Docker (WIRELOG_INSTALL=docker in .env, the default): in the web container.
# Stand-alone: with WireLog's Python environment, as the user that owns persistent/
# (wirelog), through sudo when you're someone else.

set -e

cd "$(dirname "$0")"

INSTALL=$(sed -n 's/^WIRELOG_INSTALL=//p' .env 2>/dev/null | tail -n 1 | tr -d "\"' ")

if [ "${INSTALL:-docker}" = "standalone" ]; then
    OWNER=$(stat -c %U persistent)
    if [ "$(id -un)" = "$OWNER" ]; then
        exec .venv/bin/python manage.py "$@"
    fi
    exec sudo -u "$OWNER" .venv/bin/python manage.py "$@"
fi

# No terminal (cron, a pipe): docker compose exec needs -T
if [ -t 0 ] && [ -t 1 ]; then
    exec docker compose exec web python manage.py "$@"
fi
exec docker compose exec -T web python manage.py "$@"
