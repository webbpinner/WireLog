# WireLog

WireLog keeps the records for a research vessel's winch wires: casts,
cruises, wires and their safe working tensions, break tests, lubrication,
cutbacks and reterminations, and tension calibrations. A UDP logger records
each winch's payout, speed and tension, which WireLog uses to chart casts
and to calculate maximum tension and payout when a cast ends.

- [How it runs](#how-it-runs)
- [Install with Docker](#install-with-docker)
- [Stand-alone install](#stand-alone-install)
- [Settings](#settings)
- [After installing](#after-installing): winches, Grafana Live, OpenVDM
- [HTTPS with nginx](#https-with-nginx-optional)
- [Day-to-day operation](#day-to-day-operation): updating, backups
- [Evaluating on macOS or Windows](#evaluating-on-macos-or-windows)

## How it runs

WireLog is three services:

| Service | What it does | Data |
|---------|--------------|------|
| Web app | The Django web app (gunicorn), on port **8001** | SQLite database, uploads and its log in `persistent/` |
| MySQL | Winch telemetry | MySQL's own data directory |
| UDP logger | Listens for winch UDP messages, writes them to MySQL and, if set up, sends them to Grafana Live | Its status in `persistent/` |

A fourth, `service_status_reporter.py`, checks the other three and feeds
the Service Status page and the warning banner.

They run one of two ways, on a Linux server on the ship's network:

- **[Docker](#install-with-docker)**: each service in a container
  (`compose.prod.yaml`). The simplest to install and update, on any Linux
  with Docker Engine.
- **[Stand-alone](#stand-alone-install)**: on the server itself, as
  systemd services, on Ubuntu 24.04 or Rocky Linux/RHEL 10, for a VM or
  physical server without Docker.

Both read the same settings file, `.env`, and keep WireLog's data in the
same place, `persistent/` in the WireLog folder (plus MySQL). Where a
command differs between them, these instructions give both.

## Install with Docker

The logger uses host networking to receive UDP broadcasts, which only works
on Linux. To try WireLog on a Mac or Windows PC, see
[Evaluating on macOS or Windows](#evaluating-on-macos-or-windows).

### 1. Install the prerequisites

- Docker Engine and the Docker Compose plugin
  ([Ubuntu](https://docs.docker.com/engine/install/ubuntu/),
  [RHEL and Rocky Linux](https://docs.docker.com/engine/install/rhel/))
- Git and Python 3 (Python runs `setup.sh` and the status reporter)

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
It does nothing if `.env` already exists. See [Settings](#settings) for
the rest of `.env`. At the end it offers to install the status reporter
(step 6).

### 4. Start WireLog

```sh
docker compose up -d --build
```

`.env` tells Compose to use `compose.prod.yaml` (its `COMPOSE_FILE`), which
builds WireLog's code into an image. The first start builds the image and
initialises MySQL, which takes a few minutes. The web container applies
database migrations every time it starts. Check that all three containers
are running:

```sh
docker compose ps
```

### 5. Create the first administrator

```sh
./create_admin.sh
```

### 6. Install the status reporter

If you didn't let `setup.sh` install it:

```sh
sudo ./install_status_reporter.sh
```

This installs and starts the `wirelog-status-reporter` systemd service,
running as your user. Without it, every page shows a "Data logging error"
banner. To remove it, run `sudo ./install_status_reporter.sh uninstall`.

### 7. Open the firewall

Allow each UDP port the winches send to, with `ufw` (Ubuntu) or
`firewalld` (Rocky Linux and RHEL):

```sh
sudo ufw allow 5000/udp    # one rule per UDP port the winches use

sudo firewall-cmd --permanent --add-port=5000/udp
sudo firewall-cmd --reload
```

Docker opens the web port, 8001, itself, ahead of `ufw` and `firewalld`. To
keep the website off the network, set `WIRELOG_WEB_ADDRESS=127.0.0.1` (see
[HTTPS with nginx](#https-with-nginx-optional)).

Then [set up the winches](#after-installing).

## Stand-alone install

For a VM or physical server without Docker: **Ubuntu 24.04 LTS** or
**Rocky Linux or RHEL 10**. (Rocky Linux and RHEL 9 can't run WireLog:
their SQLite is older than its Django needs.) WireLog goes in `/opt/wirelog`
and runs as the `wirelog` user, with two systemd services,
`wirelog-web` and `wirelog-logger`, beside MySQL's.

Run these steps as a user with `sudo`.

### 1. Install the prerequisites

Ubuntu 24.04:

```sh
sudo apt update
sudo apt install git python3-venv mysql-server
sudo systemctl enable --now mysql
```

Rocky Linux or RHEL 10:

```sh
sudo dnf install git python3 mysql8.4-server
sudo systemctl enable --now mysqld
```

### 2. Create the wirelog user and get the code

```sh
sudo useradd --system --home-dir /opt/wirelog --shell /usr/sbin/nologin wirelog
sudo git clone https://github.com/bkclarke/WireLog.git /opt/wirelog
sudo chown -R wirelog:wirelog /opt/wirelog
cd /opt/wirelog
```

Everything in `/opt/wirelog` belongs to `wirelog`: run WireLog's commands
there as that user (`sudo -u wirelog …`), as below.

### 3. Install WireLog's Python packages

```sh
sudo -u wirelog python3 -m venv .venv
sudo -u wirelog .venv/bin/pip install --no-cache-dir -r requirements.txt
```

### 4. Create the configuration

```sh
sudo -u wirelog ./setup.sh --standalone
```

Enter the server's LAN IPv4 address when asked. As for Docker, this makes
`.env` with a new secret key and MySQL password, and sets
`WIRELOG_INSTALL=standalone` and MySQL's port, 3306. It prints the MySQL
password for the next step. To edit `.env` later:
`sudo -u wirelog nano /opt/wirelog/.env`. See [Settings](#settings).

### 5. Create the MySQL database

Make WireLog's database and user, with the password `setup.sh` printed,
then its table:

```sh
sudo mysql <<'SQL'
CREATE DATABASE winch_data;
CREATE USER 'winch_logger'@'localhost' IDENTIFIED BY '<MySQL password>';
GRANT ALL PRIVILEGES ON winch_data.* TO 'winch_logger'@'localhost';
SQL
sudo mysql winch_data < mysql/init/01-schema.sql
```

### 6. Start WireLog

```sh
sudo -u wirelog .venv/bin/python manage.py collectstatic --noinput
sudo cp systemd/wirelog-web.service systemd/wirelog-logger.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now wirelog-web wirelog-logger
systemctl status wirelog-web wirelog-logger
```

The web service applies database migrations every time it starts. Both
services restart if they stop, and start at boot. To install somewhere
other than `/opt/wirelog`, or as another user, change the paths and user
in the two service files before copying them.

The services can write only to `/opt/wirelog/persistent`. Keep the files
WireLog writes there (such as the OpenVDM cruise package), or add their
folder to `ReadWritePaths` in both service files.

### 7. Create the first administrator

```sh
./create_admin.sh
```

### 8. Install the status reporter

```sh
sudo ./install_status_reporter.sh
```

It reads `WIRELOG_INSTALL=standalone` from `.env`, so it checks the
systemd services rather than containers. It runs as `wirelog`, which it adds
to the `systemd-journal` group to read the services' logs. Without it,
every page shows a "Data logging error" banner.

### 9. Open the firewall

Allow the web port and each UDP port the winches send to:

```sh
sudo ufw allow 8001/tcp     # Ubuntu
sudo ufw allow 5000/udp     # one rule per UDP port the winches use

sudo firewall-cmd --permanent --add-port=8001/tcp     # Rocky Linux and RHEL
sudo firewall-cmd --permanent --add-port=5000/udp
sudo firewall-cmd --reload
```

## Settings

`.env.dist` lists every setting an installer can change, each with its
default and what it does: the allowed addresses, HTTPS cookies, the web
port, gunicorn options, the time zone, logging, the database locations and
the logger, live dashboard, plot and OpenVDM tunables. A setting left blank
or out of `.env` gets its default. To allow another address, for example,
add it to `DJANGO_ALLOWED_HOSTS` and `DJANGO_CSRF_TRUSTED_ORIGINS`.

After editing `.env`, apply it:

| Docker | Stand-alone |
|--------|-------------|
| `docker compose up -d` | `sudo systemctl restart wirelog-web wirelog-logger` |

Paths in `.env` are as WireLog sees them: in a Docker install, inside the
containers, where the WireLog folder is `/app`; stand-alone, on the server,
where it is `/opt/wirelog`. Relative paths, such as
`persistent/cruise_package`, are from that folder and work in both.

To configure by hand instead of running `setup.sh`: `cp .env.dist .env`,
`chmod 600 .env`, and fill in `DJANGO_SECRET_KEY` and `MYSQL_PASSWORD`
(and for Docker `MYSQL_ROOT_PASSWORD`; stand-alone, also set
`WIRELOG_INSTALL=standalone` and `MYSQL_PORT=3306`).

WireLog's log is `persistent/wirelog.log`. It starts a new file at 10 MB,
keeping five old ones. The services' own output goes to
`docker compose logs` or, stand-alone, the journal (`journalctl -u wirelog-web`).

## After installing

Open `http://<server>:8001/` and log in. There is no public sign-up page:
administrators create the other accounts in the Django admin at
`http://<server>:8001/admin/` (Users → Add user). Only administrators
(superusers) can see the Service Status page or delete records from the
inventory, maintenance and report pages.

What reports say about the vessel (its name, institution and contact) is
set in the web interface under **Setup › Vessel**. **Setup › Integrations**
shows the OpenVDM settings from `.env`, read-only, and whether OpenVDM answers.

Run WireLog's management commands, such as `seed_demo` or
`write_cruise_package`, with `./manage.sh <command>` from the WireLog
folder. It runs them in the web container, or stand-alone as `wirelog`.

### Configure the winches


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

To try it without a winch, use the simulator (see
[Demo data and the winch simulator](#demo-data-and-the-winch-simulator)).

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

### Demo data and the winch simulator

To see WireLog working before it's on a ship, or to show it to someone,
fill it with demo records and feed it a simulated winch. Both commands work
the same way on either install. **Back up first** (see [Backups](#backups)):
the demo sits beside any real records until you remove it.

```sh
./manage.sh seed_demo           # two years of demo records, about a minute
./manage.sh simulate start      # a live feed to the demo winches
./manage.sh simulate status     # is it running, and what it said last
./manage.sh simulate logs       # follow it (Ctrl-C stops following, not the simulator)
./manage.sh simulate stop
./manage.sh simulate clean      # stop it, and delete the casts and readings it made
./manage.sh seed_demo --clean   # delete the demo records
```

`seed_demo` adds four winches with their tension members, sheaves and load
cells, ten cruises, and casts with their readings. Three of the winches are
LCI-90s sharing UDP port 5001, as on a ship. It won't seed twice: clean
first. `--clean` deletes exactly what it added.

`simulate start` runs in the background: a container of its own with
Docker, or a systemd unit (`wirelog-simulator`) stand-alone, which asks for
`sudo`. It keeps going until you stop it, but not past a reboot. It feeds
the demo winches when they're there, otherwise every winch with an enabled
UDP stream, one cast at a time. It also gives a winch with no tension member
demo limits, and starts and ends a cast for each deployment unless the winch
does that itself. Options after `start` replace those defaults, for example
`./manage.sh simulate start --winch 3:800 --auto-casts`. The options are
listed in `wwdb/management/commands/simulate_winch.py`.

The simulator sends to the logger on the same machine, so the demo port
needs no firewall rule.

### Send readings to Grafana Live (optional)

The logger can also send every reading it parses to a Grafana server's
Live push endpoint, for real-time Grafana dashboards. It works like the
OpenRVDAS `GrafanaLiveWriter`.

1. In Grafana, create a service account with the **Editor** role (a
   Viewer token is refused) and add a token to it.
2. Save the token in `persistent/grafana_token` and run
   `chmod 600 persistent/grafana_token` (stand-alone, as `wirelog`:
   `sudo -u wirelog` for both).
3. In `.env`, set:

   ```
   GRAFANA_LIVE_URL=http://<grafana server>:3000
   GRAFANA_LIVE_STREAM=wirelog
   GRAFANA_TOKEN_FILE=persistent/grafana_token
   ```

   `GRAFANA_API_TOKEN=<token>` works instead of a token file, but leaves
   the token in `.env`.
4. Restart the logger: `docker compose up -d logger`, or stand-alone
   `sudo systemctl restart wirelog-logger`. Its log (`docker compose logs
   logger` or `journalctl -u wirelog-logger`) says
   `Sending readings to Grafana Live at …`. **Setup › Integrations** shows
   whether it's sending, how many readings have gone, and the last error.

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

### Deliver reports to OpenVDM (optional)

WireLog can write each cruise's reports into a folder that one of
OpenVDM's collection system transfers collects into the cruise package.

1. In `.env`, set:

   ```
   WIRELOG_CRUISE_PACKAGE_DIR=persistent/cruise_package
   OPENVDM_URL=http://openvdm.local
   ```

   The package directory is `persistent/cruise_package` in the WireLog
   folder. With the OpenVDM address, the Add cruise form offers
   **Fill in from OpenVDM**, so cruise IDs match OpenVDM's `{cruiseID}`.

   For cast positions from nav-qa-processing, point WireLog at the
   one-minute files in OpenVDM's cruise data. With Docker, mount the folder
   where the server has the CruiseData share mounted; the web container sees
   it, read-only, at `/mnt/cruisedata`:

   ```
   OPENVDM_CRUISEDATA_DIR=/mnt/openvdm/CruiseData
   WIRELOG_NAV_ONE_MINUTE_PATH=/mnt/cruisedata/{cruise}/OpenVDM/NAV_QA
   ```

   Stand-alone, use the share where it is:

   ```
   WIRELOG_NAV_ONE_MINUTE_PATH=/mnt/openvdm/CruiseData/{cruise}/OpenVDM/NAV_QA
   ```

   Then apply `.env` (see [Settings](#settings)). Setup › Integrations
   shows what WireLog is using.
2. Make the folder readable from the OpenVDM server. Use any one of:
   - **rsync** (an rsync daemon on WireLog's host), in `/etc/rsyncd.conf`:

     ```
     [wirelog]
         path = /opt/wirelog/persistent/cruise_package
         read only = yes
         hosts allow = <OpenVDM server's address>
     ```

     (or wherever your WireLog folder is). Then run
     `sudo systemctl enable --now rsync` (Rocky Linux and RHEL: install
     `rsync-daemon` and enable `rsyncd`). WireLog writes the files
     readable by everyone, so the daemon's default user can serve them.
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
   | Source Directory | `/{cruiseID}` (Local Directory: `/opt/wirelog/persistent/cruise_package/{cruiseID}`) |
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
- with `./manage.sh write_cruise_package [cruise ...]`. With no
  cruise named, it writes the cruises under way today. To also pick up
  edits to casts and cruises, run it hourly from crontab (Docker: your
  user's, `crontab -e`; stand-alone: `sudo crontab -u wirelog -e`):

  ```
  0 * * * * cd /opt/wirelog && ./manage.sh write_cruise_package
  ```

  `./manage.sh openvdm_update_cruise`, run daily, moves the current
  cruise's end date up to today while OpenVDM leaves the cruise
  open-ended.

Each file is written under a temporary name and then renamed, so a
transfer never collects half a file. When a file WireLog wrote earlier is
no longer needed (a tension member left the cruise), WireLog deletes it
from the folder. It never touches files anyone else put there. A cruise
ID can't contain `/`, or be `.` or `..`.

## HTTPS with nginx (optional)

To serve WireLog over HTTPS, put nginx in front of it. nginx ends HTTPS
and passes requests to WireLog, which then listens on this machine only.

1. Install nginx: `sudo apt install nginx` or `sudo dnf install nginx openssl`.
2. Get a certificate for the server. Ships are often offline, so use one
   from your institution's or the ship's own certificate authority, or make
   a self-signed one (browsers warn about it until it's trusted):

   ```sh
   sudo mkdir -p /etc/ssl/wirelog
   sudo openssl req -x509 -newkey rsa:4096 -nodes -days 1825 \
       -keyout /etc/ssl/wirelog/wirelog.key -out /etc/ssl/wirelog/wirelog.crt \
       -subj "/CN=wirelog.ship.example" -addext "subjectAltName=DNS:wirelog.ship.example,IP:<server address>"
   sudo chmod 600 /etc/ssl/wirelog/wirelog.key
   ```

3. Copy `nginx/wirelog.conf` to `/etc/nginx/conf.d/wirelog.conf`, and in it
   change `wirelog.ship.example` to the server's name and the certificate
   paths to yours, if they differ. On Ubuntu, remove nginx's welcome page,
   which would otherwise answer requests to the server's address:
   `sudo rm /etc/nginx/sites-enabled/default`. On Rocky Linux and RHEL, let
   nginx connect to WireLog: `sudo setsebool -P httpd_can_network_connect 1`.
4. Check and start it: `sudo nginx -t && sudo systemctl enable --now nginx`
   (on Ubuntu, where it's already running, `sudo systemctl reload nginx`).
5. In `.env`, set:

   ```
   WIRELOG_WEB_ADDRESS=127.0.0.1
   DJANGO_SECURE_COOKIES=True
   DJANGO_BEHIND_HTTPS_PROXY=True
   DJANGO_ALLOWED_HOSTS=wirelog.ship.example,<server address>
   DJANGO_CSRF_TRUSTED_ORIGINS=https://wirelog.ship.example,https://<server address>
   ```

   and apply it (see [Settings](#settings)).
6. Open the firewall for HTTPS and HTTP (which nginx sends on to HTTPS),
   and close the old web port:

   ```sh
   sudo ufw allow 443/tcp && sudo ufw allow 80/tcp && sudo ufw delete allow 8001/tcp

   sudo firewall-cmd --permanent --add-service=https --add-service=http
   sudo firewall-cmd --permanent --remove-port=8001/tcp
   sudo firewall-cmd --reload
   ```

WireLog is then at `https://wirelog.ship.example/`. A kiosk on
`http://<server>:8001/wwdb/home/?display=1` moves to
`https://wirelog.ship.example/wwdb/home/?display=1`.

**Under a sub-path.** To share a server name with other sites, for example
`https://ship.example/wirelog/`:
1. Set `WIRELOG_URL_PREFIX=/wirelog` in `.env` and apply it.
2. In `wirelog.conf`, change `location /` to `location /wirelog/`. The file's
   comments show the change, and one to send `https://ship.example/` on to
   WireLog if nothing else lives there.

Every link, redirect and file WireLog serves then starts with `/wirelog/`,
and its login cookie is kept to that path. The kiosk is at
`https://ship.example/wirelog/wwdb/home/?display=1`. WireLog answers with or
without the prefix, so `http://<server>:8001/` still works directly.

## Day-to-day operation

From the WireLog folder:

| Task | Docker | Stand-alone |
|------|--------|-------------|
| See the services' status | `docker compose ps` | `systemctl status wirelog-web wirelog-logger` |
| Follow the logger's output | `docker compose logs -f logger` | `journalctl -u wirelog-logger -f` |
| Follow the web app's output | `docker compose logs -f web` | `journalctl -u wirelog-web -f` |
| Restart WireLog | `docker compose restart` | `sudo systemctl restart wirelog-web wirelog-logger` |
| Stop / start | `docker compose stop` / `start` | `sudo systemctl stop` / `start wirelog-web wirelog-logger` |
| Status reporter | `systemctl status wirelog-status-reporter` | the same |
| Reset an admin password | `./manage.sh changepassword <username>` | the same |

Everything starts again after a reboot: the containers as long as Docker
starts at boot (the default), the stand-alone services because they're
enabled.

### Updating

Docker:

```sh
git pull
docker compose up -d --build
```

Stand-alone:

```sh
cd /opt/wirelog
sudo -u wirelog git pull
sudo -u wirelog .venv/bin/pip install --no-cache-dir -r requirements.txt
sudo -u wirelog .venv/bin/python manage.py collectstatic --noinput
sudo systemctl restart wirelog-web wirelog-logger
```

If the service files in `systemd/` changed, copy them again as in
[step 6](#6-start-wirelog) and run `sudo systemctl daemon-reload` first.

Migrations run when the web app starts. If `service_status_reporter.py`
changed, also run `sudo systemctl restart wirelog-status-reporter`.

**A Docker install made before `compose.prod.yaml`** runs `compose.yaml`,
which runs the code from the WireLog folder. To move it to
`compose.prod.yaml`, add `COMPOSE_FILE=compose.prod.yaml` to `.env`, change
`DJANGO_LOG_FILE` to `persistent/wirelog.log` (the old log stays in
`wwdb_proj/debug.log`), then run `docker compose up -d --build`. The data
stays where it is.

### Backups

Everything WireLog stores is in two places. Back up both:

- **Records** (casts, wires, cruises and the rest), uploaded files and the
  log: the `persistent/` folder. Stop the web app and the logger first, so
  the SQLite database isn't mid-write:

  ```sh
  docker compose stop web logger                         # Docker
  sudo systemctl stop wirelog-web wirelog-logger         # stand-alone
  sudo tar czf wirelog-persistent-$(date +%F).tar.gz persistent/
  docker compose start web logger                        # Docker
  sudo systemctl start wirelog-web wirelog-logger        # stand-alone
  ```

- **Winch telemetry** in MySQL:

  ```sh
  docker compose exec -T mysql sh -c 'exec mysqldump -uroot -p"$MYSQL_ROOT_PASSWORD" winch_data' > winch_data-$(date +%F).sql   # Docker
  sudo mysqldump winch_data > winch_data-$(date +%F).sql                                                                          # stand-alone
  ```

Also keep a copy of `.env`: the MySQL passwords in it must match the
existing database.

### Removing WireLog

Docker: `docker compose down` stops and removes the containers but keeps
all data. `docker compose down -v` also **deletes the MySQL telemetry volume**.

Stand-alone: `sudo systemctl disable --now wirelog-web wirelog-logger`,
`sudo ./install_status_reporter.sh uninstall`, then remove the two service
files from `/etc/systemd/system/`. The data stays in
`/opt/wirelog/persistent` and MySQL's `winch_data` database.

## Evaluating on macOS or Windows

Docker Desktop's networking doesn't receive the LAN's UDP broadcasts, so
`compose.desktop.yaml` puts the logger on the Compose network instead and
publishes UDP ports 5000–5010 on the machine itself. Follow the Docker
install's steps 2–5, entering `127.0.0.1` as the address in `setup.sh`,
and before step 4 change `COMPOSE_FILE` in `.env` to:

```
COMPOSE_FILE=compose.prod.yaml:compose.desktop.yaml     # macOS
COMPOSE_FILE=compose.prod.yaml;compose.desktop.yaml     # Windows
```

Then open <http://localhost:8001/>. The status reporter needs systemd, so
on a Mac run it in a terminal instead (`python3 service_status_reporter.py`);
on Windows the warning banner stays on.

This setup only receives UDP sent to the machine itself, so it suits trying
WireLog out rather than logging a real winch.

For something to look at, see
[Demo data and the winch simulator](#demo-data-and-the-winch-simulator).

## Development

Leave `COMPOSE_FILE` blank in `.env` (or remove it) and `docker compose`
uses `compose.yaml`: the same three containers, but running the code in
this folder, so a change needs only `docker compose restart web` (or
`logger`). A `compose.override.yaml` beside it is read automatically, for
example one with `compose.desktop.yaml`'s logger settings on a Mac. Run
the tests with:

```sh
docker compose exec -e DJANGO_SECRET_KEY=test-only web python manage.py test wwdb
```
