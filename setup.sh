#!/bin/bash
#
# Create WireLog's configuration, .env, from .env.dist:
#
#   ./setup.sh [address]                a Docker install
#   ./setup.sh --standalone [address]   a stand-alone install (README: Stand-alone install)
#
# address is the server's LAN IPv4 address, asked for when not given. The script fills in a
# new Django secret key and MySQL password(s), and allows the site to be opened at
# http://<address>:8001. It does nothing if .env already exists.

set -e

cd "$(dirname "$0")"

INSTALL=docker
if [ "${1:-}" = "--standalone" ]; then
    INSTALL=standalone
    shift
fi
SERVER_IP="${1:-}"

if [ -f .env ]; then
    echo ".env already exists. Leaving it unchanged."
    exit 0
fi

if ! command -v python3 >/dev/null 2>&1; then
    echo "ERROR: python3 is not installed."
    exit 1
fi

if [ "$INSTALL" = "docker" ]; then
    # Check Docker is installed
    if ! command -v docker >/dev/null 2>&1; then
        echo "ERROR: Docker is not installed."
        echo "Please install Docker Engine before continuing,"
        echo "or run ./setup.sh --standalone for a stand-alone install."
        exit 1
    fi

    # Check Docker Compose is available
    if ! docker compose version >/dev/null 2>&1; then
        echo "ERROR: Docker Compose is not available."
        echo "Please install the Docker Compose plugin."
        exit 1
    fi

    # Check access to the Docker daemon
    if ! docker info >/dev/null 2>&1; then
        echo "ERROR: Cannot access the Docker daemon."
        echo "Make sure Docker is running and your user has permission to use it."
        exit 1
    fi
fi

echo "WireLog initial configuration ($INSTALL install)"
echo

if [ -z "$SERVER_IP" ]; then
    read -r -p "Enter the server's LAN IPv4 address: " SERVER_IP
fi

umask 077
TEMP_ENV=$(mktemp .env.tmp.XXXXXX)
trap 'rm -f "$TEMP_ENV"' EXIT

# .env is .env.dist with the secrets and this server's address filled in, so it lists
# every setting, with its explanation.
python3 -I - "$SERVER_IP" "$INSTALL" .env.dist > "$TEMP_ENV" <<'PY'
import ipaddress
import secrets
import sys

try:
    server_ip = str(ipaddress.IPv4Address(sys.argv[1].strip()))
except ValueError:
    sys.exit(f"ERROR: {sys.argv[1]!r} isn't an IPv4 address, e.g. 192.168.1.20.")
install = sys.argv[2]
lines = open(sys.argv[3]).read().splitlines()
values = dict(line.split("=", 1) for line in lines if "=" in line and not line.startswith("#"))
port = values.get("WIRELOG_WEB_PORT") or "8001"

settings = {
    "DJANGO_SECRET_KEY": secrets.token_urlsafe(50),
    "DJANGO_ALLOWED_HOSTS": f"localhost,127.0.0.1,{server_ip}",
    "DJANGO_CSRF_TRUSTED_ORIGINS": (
        f"http://localhost:{port},http://127.0.0.1:{port},http://{server_ip}:{port}"
    ),
    "MYSQL_PASSWORD": secrets.token_urlsafe(32),
}
if install == "standalone":
    # MySQL on this server; its root logs in through the operating system, not a password
    settings |= {"WIRELOG_INSTALL": "standalone", "MYSQL_PORT": "3306"}
else:
    settings["MYSQL_ROOT_PASSWORD"] = secrets.token_urlsafe(32)

for line in lines:
    key = line.split("=", 1)[0]
    if not line.startswith("#") and "=" in line and key in settings:
        line = f"{key}='{settings.pop(key)}'"
    print(line)
if settings:
    sys.exit(f"Missing from .env.dist: {', '.join(settings)}")
PY

mv "$TEMP_ENV" .env
chmod 600 .env
trap - EXIT

echo
echo "WireLog configuration created successfully."
echo "Website address: http://$SERVER_IP:$(grep -E '^WIRELOG_WEB_PORT=' .env | cut -d= -f2 | tr -d "'" | sed 's/^$/8001/')"
if [ "$INSTALL" = "standalone" ]; then
    echo "MySQL password for the $(grep -E '^MYSQL_USER=' .env | cut -d= -f2 | tr -d "'") user (needed next): $(grep -E '^MYSQL_PASSWORD=' .env | cut -d= -f2 | tr -d "'")"
fi
echo "Every other setting is in .env, explained there: see .env.dist for the defaults."

# Docker: offer to install the status reporter now, rather than as a step of its own.
# (Stand-alone, it's installed once the services are, as the README's steps say.)
if [ "$INSTALL" = "docker" ] && [ -t 0 ]; then
    echo
    read -r -p "Install the status reporter (a systemd service; asks for your sudo password)? [Y/n] " ANSWER
    case "$ANSWER" in
        [nN]*) echo "Install it later with: sudo ./install_status_reporter.sh" ;;
        *) sudo ./install_status_reporter.sh ;;
    esac
fi
