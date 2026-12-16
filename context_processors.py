import json
from datetime import datetime
from pathlib import Path


def site_context(request):
    from wwdb.models import SiteSettings
    return {'site': SiteSettings.objects.filter(pk=1).first()}


def cast_context(request):
    from wwdb.models import Cast
    return {'last': Cast.objects.last()}


def service_health_context(request):
    """Check the services and the logger using the status files in persistent/: the
    site-wide "Data logging error" banner."""

    from django.conf import settings
    persistent_dir = Path(settings.BASE_DIR) / "persistent"

    inactive_services = []

    # Check MySQL, the web app and the logger (service_status_reporter.py: their containers,
    # or a stand-alone install's systemd services).
    host_status_file = persistent_dir / "host_service_status.json"

    try:
        with open(host_status_file, "r", encoding="utf-8") as file:
            host_status = json.load(file)

        for service, active in host_status.get("services", {}).items():
            if not active:
                inactive_services.append(service)

        updated_at = host_status.get("updated_at")
        if not updated_at:
            inactive_services.append("host service status reporter")
        else:
            status_time = datetime.fromisoformat(updated_at)
            if status_time.tzinfo is None:
                status_time = status_time.astimezone()

            age = (datetime.now().astimezone() - status_time).total_seconds()

            if age < 0 or age > 30:
                inactive_services.append("host service status reporter")

    except (OSError, json.JSONDecodeError, ValueError, TypeError):
        inactive_services.append("host service status file")

    # Check the UDP logger is running: it rewrites its status file every second. Whether
    # each stream is listening is for System › Logging status, not this banner: a new
    # install has no streams yet, and that isn't an error.
    logger_status_file = persistent_dir / "logging_status.json"

    try:
        with open(logger_status_file, "r", encoding="utf-8") as file:
            logger_status = json.load(file)

        updated_at = logger_status.get("updated_at")
        if not updated_at:
            raise ValueError("Missing logger heartbeat timestamp")

        status_time = datetime.fromisoformat(updated_at)
        if status_time.tzinfo is None:
            status_time = status_time.astimezone()

        age = (datetime.now().astimezone() - status_time).total_seconds()

        if age < 0 or age > 30:
            inactive_services.append("UDP logger")

    except (OSError, json.JSONDecodeError, ValueError, TypeError):
        inactive_services.append("UDP logger status")

    return {
        "service_health_error": bool(inactive_services),
        "inactive_services": inactive_services,
    }
