"""gunicorn's settings for a stand-alone install (systemd/wirelog-web.service).

The address and port come from .env, as compose.prod.yaml publishes them for a Docker
install, so WIRELOG_WEB_ADDRESS and WIRELOG_WEB_PORT mean the same in both. Options in
GUNICORN_CMD_ARGS (also in .env) are added to these.
"""
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / '.env')

bind = (f"{os.getenv('WIRELOG_WEB_ADDRESS', '').strip() or '0.0.0.0'}:"
        f"{os.getenv('WIRELOG_WEB_PORT', '').strip() or '8001'}")
worker_class = 'gthread'
threads = 8
# No control socket (gunicorn 26 would make one in the wirelog user's home, /opt/wirelog,
# which the service can't write to): WireLog is managed with systemctl.
control_socket_disable = True
