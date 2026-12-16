#!/usr/bin/env python3
"""
Report the health of WireLog's three services (MySQL, the web app and the UDP
logger) for the web interface.

Run this on the server itself, not inside a container, from the WireLog
folder (install_status_reporter.sh sets it up as a systemd service):

    python3 service_status_reporter.py

Every few seconds it checks the services and writes
persistent/host_service_status.json, which the Service Status page and the
site-wide warning banner read. Only the Python standard library is needed,
with the docker CLI for a Docker install, or systemctl and journalctl for a
stand-alone one.

Settings (environment variables, from .env through the systemd unit):
    WIRELOG_INSTALL           docker (default): the Compose project's containers
                              standalone: the systemd services (systemd/)
    WIRELOG_COMPOSE_PROJECT   Compose project name (default: wirelog)
    WIRELOG_STATUS_INTERVAL   Seconds between checks (default: 5)
"""

import json
import os
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
STATUS_FILE = BASE_DIR / "persistent" / "host_service_status.json"

# From .env through the systemd unit (see .env.dist); blank means the default
INSTALL = os.getenv("WIRELOG_INSTALL", "").strip().lower() or "docker"
COMPOSE_PROJECT = os.getenv("WIRELOG_COMPOSE_PROJECT", "").strip() or "wirelog"
INTERVAL_SECONDS = float(os.getenv("WIRELOG_STATUS_INTERVAL", "").strip() or "5")
LOG_LINES = 50

# Status keys (read by the web app) mapped to Compose service names.
SERVICES = {
    "mysql": "mysql",
    "web": "web",
    "logger": "logger",
}

# ... and, for a stand-alone install, to systemd units: the first one installed.
# MySQL's is mysql on Ubuntu and mysqld on Rocky Linux and RHEL.
UNITS = {
    "mysql": ("mysql.service", "mysqld.service"),
    "web": ("wirelog-web.service",),
    "logger": ("wirelog-logger.service",),
}


def run(command, timeout=10):
    """Run a command and return (returncode, combined output)."""
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError:
        return 127, f"The {command[0]} command was not found on this host."
    except (subprocess.SubprocessError, OSError) as error:
        return 1, f"{command[0]} {command[1]} failed: {error}"

    return result.returncode, (result.stdout + result.stderr).strip()


def run_docker(args, timeout=10):
    """Run a docker CLI command and return (returncode, combined output)."""
    return run(["docker", *args], timeout)


def find_container(service):
    """Return the container name for a Compose service, or None."""
    code, output = run_docker([
        "ps", "--all",
        "--filter", f"label=com.docker.compose.project={COMPOSE_PROJECT}",
        "--filter", f"label=com.docker.compose.service={service}",
        "--format", "{{.Names}}",
    ])

    if code != 0 or not output:
        return None

    return output.splitlines()[0]


def container_status(key):
    """Return (is_running, recent_logs) for a Compose service."""
    service = SERVICES[key]
    container = find_container(service)

    if container is None:
        return False, (
            f"No container found for service '{service}' in Compose "
            f"project '{COMPOSE_PROJECT}'."
        )

    code, state = run_docker([
        "inspect", "--format", "{{.State.Status}}", container,
    ])
    running = code == 0 and state == "running"

    code, logs = run_docker([
        "logs", "--tail", str(LOG_LINES), container,
    ])

    header = f"Container {container}: {state or 'unknown'}"
    return running, f"{header}\n\n{logs or 'No recent log entries.'}"


def find_unit(key):
    """Return the first of a service's systemd units that is installed, or None."""
    for unit in UNITS[key]:
        code, state = run(["systemctl", "show", "--property=LoadState", "--value", unit])
        if code == 0 and state == "loaded":
            return unit
    return None


def unit_status(key):
    """Return (is_running, recent_logs) for a stand-alone install's systemd service."""
    unit = find_unit(key)

    if unit is None:
        return False, f"No {' or '.join(UNITS[key])} is installed."

    # is-active exits non-zero for anything but active; its output is the state
    _, state = run(["systemctl", "is-active", unit])
    running = state == "active"

    # Other services' logs need the systemd-journal group (README: stand-alone install)
    _, logs = run([
        "journalctl", "--unit", unit, "--lines", str(LOG_LINES),
        "--no-pager", "--output", "short-iso",
    ])

    header = f"Service {unit}: {state or 'unknown'}"
    return running, f"{header}\n\n{logs or 'No recent log entries.'}"


def collect_status():
    services = {}
    logs = {}

    status = unit_status if INSTALL == "standalone" else container_status
    for key in SERVICES:
        services[key], logs[key] = status(key)

    return {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "install": INSTALL,
        "services": services,
        "logs": logs,
    }


def write_status():
    data = collect_status()

    fd, temp_name = tempfile.mkstemp(
        prefix="host_service_status_",
        suffix=".tmp",
        dir=STATUS_FILE.parent,
        text=True,
    )

    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(data, file, indent=2)
        # Readable by the web container, which may run as a different user.
        os.chmod(temp_name, 0o644)
        os.replace(temp_name, STATUS_FILE)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def main():
    watching = ("the systemd services" if INSTALL == "standalone"
                else f"Compose project '{COMPOSE_PROJECT}'")
    print(
        f"Reporting status of {watching} to {STATUS_FILE} every {INTERVAL_SECONDS:g}s",
        flush=True,
    )

    while True:
        try:
            write_status()
        except Exception as error:
            print(f"Could not update service status: {error}", flush=True)

        time.sleep(INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
