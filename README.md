# WireLog

WireLog keeps the records for a research vessel's winch wires: casts,
cruises, wires and their safe working tensions, break tests, lubrication,
cutbacks and reterminations, and tension calibrations. A UDP logger records
each winch's payout, speed and tension, which WireLog uses to chart casts
and to calculate maximum tension and payout when a cast ends.

## How it runs

`compose.yaml` runs three containers:

| Service  | What it does | Data |
|----------|--------------|------|
| `web`    | The Django web app (gunicorn), on port **8001** | SQLite database and uploads in `persistent/` |
| `mysql`  | MySQL 8.4 for winch telemetry | Docker volume `wirelog_mysql_data` |
| `logger` | Listens for winch UDP messages, writes them to MySQL and, if set up, sends them to Grafana Live | Status heartbeat in `persistent/` |

A fourth process, `service_status_reporter.py`, runs on the host (not in
Docker). It checks the three containers and feeds the Service Status page
and the warning banner.

## Deploying on Linux (Ubuntu)

The steps below are for a Linux server on the ship's network. The logger
uses host networking to receive UDP broadcasts, which only works on Linux.
To try WireLog on a Mac or Windows PC, see
[Evaluating on macOS or Windows](#evaluating-on-macos-or-windows).

### 1. Install the prerequisites

- Docker Engine and the Docker Compose plugin
  ([instructions](https://docs.docker.com/engine/install/ubuntu/))
- Git and Python 3 (Python is only needed for the status reporter)

Let your user run Docker without `sudo`, then log out and back in:

```sh
sudo usermod -aG docker $USER
```

### 2. Get the code

Clone into a path without spaces:

```sh
git clone https://github.com/bkclarke/WireLog.git
cd WireLog
```

### 3. Create the configuration

```sh
./setup.sh
```

Enter the server's LAN IPv4 address when asked. The script copies
`.env.dist` to `.env`, fills in a new Django secret key and MySQL
passwords, and allows the site to be opened at `http://<that address>:8001`.
It does nothing if `.env` already exists.

`.env.dist` lists every setting an installer can change, each with its
default and what it does: the allowed addresses, HTTPS cookies, the web
port, gunicorn options, the time zone, logging, the database locations and
the logger, live dashboard, plot and OpenVDM tunables. A setting left blank
or out of `.env` gets its default. After editing `.env`, apply it with
`docker compose up -d`. To allow another address, for example, add it to
`DJANGO_ALLOWED_HOSTS` and `DJANGO_CSRF_TRUSTED_ORIGINS`.

To configure by hand instead of running `setup.sh`: `cp .env.dist .env`,
`chmod 600 .env`, and fill in `DJANGO_SECRET_KEY`, `MYSQL_PASSWORD` and
`MYSQL_ROOT_PASSWORD`.

What reports say about the vessel (its name, institution and contact) is
set in the web interface under **Setup › Vessel**. **Setup › Integrations**
shows the OpenVDM settings from `.env`, read-only, and whether OpenVDM answers.

### 4. Start WireLog

```sh
docker compose up -d --build
```

The first start builds the image and initialises MySQL, which takes a few
minutes. The web container applies database migrations every time it
starts. Check that all three containers are running:

```sh
docker compose ps
```

### 5. Create the first administrator

```sh
./create_admin.sh
```

There is no public sign-up page: administrators create the other accounts
in the Django admin at `http://<server>:8001/admin/` (Users → Add user).
Only administrators (superusers) can see the Service Status page or delete
records from the inventory, maintenance and report pages.

### 6. Install the status reporter

```sh
sudo ./install_status_reporter.sh
```

This installs and starts the `wirelog-status-reporter` systemd service,
running as your user. Without it, every page shows a "Data logging error"
banner. To remove it, run `sudo ./install_status_reporter.sh uninstall`.
It reads `WIRELOG_COMPOSE_PROJECT` and `WIRELOG_STATUS_INTERVAL` from `.env`
when it starts: after changing them, run
`sudo systemctl restart wirelog-status-reporter`. (Installed before `.env`
was read, it needs `sudo ./install_status_reporter.sh` run again.)

### 7. Open the firewall

If the server runs a firewall, allow the web port and each UDP port the
winches send to, for example with `ufw`:

```sh
sudo ufw allow 8001/tcp
sudo ufw allow 5000/udp    # one rule per UDP port the winches use
```

### 8. Configure the winches

Open `http://<server>:8001/`, log in, and:

1. Under **Setup → Vessel**, enter the vessel name and operating
   institution. They appear on reports such as the UNOLS tension member
   report.
2. Add each winch under **Equipment → Winches**.
3. Open each winch's page (click its name) and, under **UDP streams**,
   add a stream: the listen address (`0.0.0.0` for all interfaces) and
   the port it sends to. The logger picks up changes within a few
   seconds; no restart is needed. The same page holds the winch's
   **Logging settings**. Only administrators can change either.
4. Check the **Logging status** and **Service status** tabs under **System**.

**Automatic casts (optional).** In a winch's **Logging settings**, the logger can
start and end casts from the payout as the operator **Winch Wench**. It follows
the same rules as the RVSS checks:
- **Start:** past the deploy payout (10 m) for a minute. The cast's start goes back
  5 minutes, for the lift off the deck.
- **End:** back under the deploy payout for the time on deck (120 s). A tow-yo or a
  soak near the surface stays one cast.

Start cast and End cast still work. The Casts page lists automatic casts that still
need an operator or a deployment type. Winch Wench is built in: it isn't offered in
the operator lists and can't be edited or deleted.

To try it without a winch, `python manage.py simulate_winch` sends a simulated
feed; its module docstring has the commands.

**Cast IDs (optional).** Each cast can carry the ship's own name for the
cast, for example `SKQ202611S_CTD007_0821`, entered on Start cast, End cast
or any cast form. It's free text: WireLog warns when another cast already has the
same ID but saves it anyway. The Casts page's **Cast ID** filter finds casts
whose ID contains what you type, and the ID is shown on each cast's page, the Casts
table and the cruise report, and in their CSV files.

Each UDP stream names its winch monitor's **message format** and, when the
format has one, its **device ID**: messages from another device are refused.
Several winches can share one address and port, for example LCI-90s all
broadcasting to port 5000, when each of their streams has its own device ID
and they all use the same format: the logger reads each message's device ID
and logs it to that winch. A stream with no device ID needs its port to
itself. A message whose device ID no stream on its port has is shown as an
error for the winches on that port.
Formats are built in, one per controller model (`wwdb/formats/`); the
module's docstring says how to add one. Parse errors show, naming the
format, on System › Logging status and the winch's page.

The one built-in format so far is the LCI-90's, one UDP message per reading:

```
<controller ID>,<YYYY-MM-DD HH:MM:SS>,<payout>,<speed>,<tension>
```

for example `1,2026-12-11 14:00:00,150,20,1800`: payout in m, speed in
m/min, tension in lbs. The first field is the LCI-90's controller ID, the
stream's device ID. To send a test reading from the server itself:

```sh
echo "1,$(date -u '+%Y-%m-%d %H:%M:%S'),150,20,1800" | nc -u -w1 127.0.0.1 5000
```

### 9. Send readings to Grafana Live (optional)

The logger can also send every reading it parses to a Grafana server's
Live push endpoint, for real-time Grafana dashboards. It works like the
OpenRVDAS `GrafanaLiveWriter`.

1. In Grafana, create a service account with the **Editor** role (a
   Viewer token is refused) and add a token to it.
2. Save the token in `persistent/grafana_token` and run
   `chmod 600 persistent/grafana_token`.
3. In `.env`, set:

   ```
   GRAFANA_LIVE_URL=http://<grafana server>:3000
   GRAFANA_LIVE_STREAM=wirelog
   GRAFANA_TOKEN_FILE=/app/persistent/grafana_token
   ```

   The path is inside the container, where the project folder is `/app`.
   `GRAFANA_API_TOKEN=<token>` works instead of a token file, but leaves
   the token in `.env`.
4. Run `docker compose up -d logger`. Its log says
   `Sending readings to Grafana Live at …`.

Each winch appears in Grafana as the Live channel
`stream/<GRAFANA_LIVE_STREAM>/<winch name>`, with `payout`, `speed` and
`tension` fields and a `winch_id` label. Spaces and other characters
Grafana doesn't allow in channel names become `_`, so the CTD Winch is
`stream/wirelog/CTD_Winch`. Renaming a winch changes its channel.

Grafana gets idle readings too, before the logger's idle filter and
binning decide what goes into MySQL. Readings are timestamped when the
logger receives them, not with the winch display's clock. They are sent
about once a second; if Grafana can't be reached they are dropped, not
retried, and the logger keeps running. `persistent/logging_status.json`
shows what was sent and the last error under `grafana_live`.

### 10. Deliver reports to OpenVDM (optional)

WireLog can write each cruise's reports into a folder that one of
OpenVDM's collection system transfers collects into the cruise package.

1. In `.env`, set:

   ```
   WIRELOG_CRUISE_PACKAGE_DIR=/app/persistent/cruise_package
   OPENVDM_URL=http://openvdm.local
   ```

   The package directory is `persistent/cruise_package` in the WireLog
   folder on the host. With the OpenVDM address, the Add cruise form offers
   **Fill in from OpenVDM**, so cruise IDs match OpenVDM's `{cruiseID}`.

   For cast positions from nav-qa-processing, mount OpenVDM's cruise data
   and point WireLog at the one-minute files in it:

   ```
   OPENVDM_CRUISEDATA_DIR=/mnt/openvdm/CruiseData
   WIRELOG_NAV_ONE_MINUTE_PATH=/mnt/cruisedata/{cruise}/OpenVDM/NAV_QA
   ```

   `OPENVDM_CRUISEDATA_DIR` is the folder on the host where the CruiseData
   share is mounted; the web container sees it, read-only, at
   `/mnt/cruisedata`. Then run `docker compose up -d`. Setup › Integrations
   shows what WireLog is using.
2. Make the folder readable from the OpenVDM server. Use any one of:
   - **rsync** (an rsync daemon on WireLog's host), in `/etc/rsyncd.conf`:

     ```
     [wirelog]
         path = /path/to/WireLog/persistent/cruise_package
         read only = yes
         hosts allow = <OpenVDM server's address>
     ```

     Then run `sudo systemctl enable --now rsync`. WireLog's container
     writes the files as root but readable by everyone, so the daemon's
     default user can serve them.
   - **SMB**: share the same folder read-only with Samba.
   - **Local directory**: if OpenVDM runs on the same machine, it can
     read the folder directly.
3. In OpenVDM, add a collection system transfer (Configuration ›
   Collection System Transfers):

   | Field | Value |
   |-------|-------|
   | Name | `WireLog` |
   | Transfer Type | Rsync Server, SMB Share or Local Directory, as set up above |
   | Rsync Server / SMB Server/Share | `<WireLog host>/wirelog` / `//<WireLog host>/wirelog`; username `anonymous` / `guest` for a share without a login |
   | Source Directory | `/{cruiseID}` (Local Directory: `/path/to/WireLog/persistent/cruise_package/{cruiseID}`) |
   | Destination Directory | `Products/WINCH_QA/WireLog` |
   | Include Filter | `*` |
   | Exclude Filter | `.*` (WireLog's temporary files and its `.wirelog_files` list) |
   | Skip files being actively written to? | No: WireLog renames each finished file into place |
   | Sync with source directory (--delete)? | Yes, so a file WireLog removes leaves the cruise package too |
   | Remove source files after copy? | No |

   `Products/WINCH_QA` is where winch-data-processing's OpenVDM hook
   writes its outputs. WireLog's go in their own `WireLog` folder there,
   because its RVSS files have the same names as the hook's.

What each cruise's folder holds:

- `<cruise ID>_cruise_report.pdf` and `.csv`: the cruise report, with cast
  positions when the cruise has a one-minute navigation file.
- `UNOLS/`: a UNOLS tension member report, CSV and PDF, for each tension
  member used during the cruise.
- `RVSS/`: the cruise's last finished RVSS Appendix A run, if there is one.

When it's written:

- after each cast ends, for the cruises whose dates include the cast;
- after each RVSS run;
- when you click **Write now** on the cruise report;
- with `python manage.py write_cruise_package [cruise ...]`. With no
  cruise named, it writes the cruises under way today. To also pick up
  edits to casts and cruises, run it hourly from the host's crontab:

  ```
  0 * * * * cd /path/to/WireLog && docker compose exec -T web python manage.py write_cruise_package
  ```

  `python manage.py openvdm_update_cruise`, run daily, moves the current
  cruise's end date up to today while OpenVDM leaves the cruise
  open-ended.

Each file is written under a temporary name and then renamed, so a
transfer never collects half a file. When a file WireLog wrote earlier is
no longer needed (a tension member left the cruise), WireLog deletes it
from the folder. It never touches files anyone else put there. A cruise
ID can't contain `/`, or be `.` or `..`.

## Day-to-day operation

| Task | Command (from the WireLog folder) |
|------|-----------------------------------|
| See container status | `docker compose ps` |
| Follow the logger's output | `docker compose logs -f logger` |
| Follow the web app's output | `docker compose logs -f web` |
| Restart everything | `docker compose restart` |
| Stop / start | `docker compose stop` / `docker compose start` |
| Status reporter | `systemctl status wirelog-status-reporter` |
| Reset an admin password | `docker compose exec web python manage.py changepassword <username>` |

The containers restart automatically after a reboot, as long as Docker
starts at boot (the default on Ubuntu).

### Updating

```sh
git pull
docker compose up -d --build
```

Migrations run when the web container starts. If `service_status_reporter.py`
changed, also run `sudo systemctl restart wirelog-status-reporter`.

### Backups

Everything WireLog stores is in two places. Back up both:

- **Records** (casts, wires, cruises and the rest) and uploaded files:
  the `persistent/` folder. Stop the web container first so the SQLite
  database is not mid-write:

  ```sh
  docker compose stop web
  tar czf wirelog-persistent-$(date +%F).tar.gz persistent/
  docker compose start web
  ```

- **Winch telemetry** in MySQL:

  ```sh
  docker compose exec -T mysql sh -c 'exec mysqldump -uroot -p"$MYSQL_ROOT_PASSWORD" winch_data' > winch_data-$(date +%F).sql
  ```

Also keep a copy of `.env`: the MySQL passwords in it must match the
existing database.

### Removing WireLog

`docker compose down` stops and removes the containers but keeps all data.
`docker compose down -v` also **deletes the MySQL telemetry volume**.

## Evaluating on macOS or Windows

The logger's host networking is meant for a Linux server. On Docker
Desktop, add a `compose.override.yaml` next to `compose.yaml` that puts the
logger on the Compose network instead, and publishes the UDP ports you will
use:

```yaml
services:
  logger:
    network_mode: !reset null
    environment:
      MYSQL_HOST: mysql
      MYSQL_PORT: "3306"
    ports:
      - "127.0.0.1:5000-5010:5000-5010/udp"
    depends_on: [mysql]
```

Then follow steps 3–5 and 8 above, entering `127.0.0.1` as the address in
`setup.sh` and opening <http://localhost:8001/>. Docker Compose reads
`compose.override.yaml` automatically. The status reporter needs systemd,
so on a Mac run it in a terminal instead (`python3 service_status_reporter.py`);
on Windows the warning banner stays on.

This setup only receives UDP sent to the machine itself, so it suits trying
WireLog out rather than logging a real winch.

For something to look at, `docker compose exec web python manage.py seed_demo` adds
a believable two years of equipment, cruises and casts with their readings, beside
what's there; `seed_demo --clean` removes exactly that. Back up first (see Backups).

## Not covered

`compose.prod.yaml` is not used by these instructions. It has no MySQL
service and only listens on `127.0.0.1`, so it needs an external MySQL
server and a reverse proxy such as nginx in front of it.
