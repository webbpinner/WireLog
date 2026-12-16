"""python manage.py simulate_winch: a simulated LCI-90 feed, to see WireLog work without a winch.

Sends `<controller id>,<YYYY-mm-dd HH:MM:SS>,<payout m>,<speed m/min>,<tension lbs>` over UDP to
the logger, as the winch display does, `--rate` times a second, forever: idle on deck, then a
cast (lower to `--depth`, a short soak, haul back), then idle again.

Give --winch more than once to feed several winches, as a ship's winch monitors all broadcast
at once. They take turns, as on a ship ("two wires in the water is a knot"): one cast at a time,
round the winches in the order given, `--idle` seconds on deck between them, while the others
send their readings on deck. `--winch ID:DEPTH` gives that winch's casts their own depth. The
tension is the
package's weight, the wire's weight in water, drag while the wire moves and the ship's heave; on
the way up it now and then snatches, past the alarm setpoint and sometimes the safe working
tension, so every band of the live dashboard's gauge shows.

    --demo-setup   gives the winch a demo tension member (SIM-DEMO: 322 EM, factor of safety 2.5,
                   safe working tension 4000 lbs, wet end tag 0 m and dry end tag 3000 m from a
                   demo termination), a break test, a calibration (alarm 3500 lbs)
                   and a cruise covering today, so the gauge, reports and RVSS checks have limits
    --auto-casts   starts and ends a cast in WireLog for each simulated deployment, as the
                   operator would with Start cast and End cast. Not needed when the winch starts
                   and ends casts itself (Winch Wench, in its logging settings): left to it then
    --clean        stops nothing, sends nothing: deletes everything the simulator made (the demo
                   records, its casts and Winch Wench's on the demo tension member, and the
                   readings it logged into MySQL)

What it makes is listed in persistent/simulator_records.json, which --clean reads.
Start and stop it with manage.sh, which runs it in the background on either install (a
container of its own with Docker, so restarting web doesn't stop it; a transient systemd unit
stand-alone):

    ./manage.sh simulate start          # --demo-setup --auto-casts, or the options you give
    ./manage.sh simulate status         # running or not, and what it said last
    ./manage.sh simulate logs           # follow what it's doing
    ./manage.sh simulate stop
    ./manage.sh simulate clean          # stop, then --clean

With no --winch it feeds seed_demo's winches when they're there, otherwise every winch with an
enabled UDP stream. It sends to WIRELOG_SIMULATOR_HOST, or 127.0.0.1: the logger's address.

Each winch is sent to its first enabled UDP stream's port as its format and device ID, so
winches sharing a port (seed_demo's three LCI-90s on 5001) need nothing more; --port, --format
and --device-id override that for a single winch.

A cast it started and couldn't end (it was stopped mid-cast) is ended when it next starts, or
deleted by --clean.
"""

import json
import math
import os
import random
import socket
import time
from datetime import date, datetime, timedelta, timezone

import mysql.connector
from django.conf import settings
from django.db.models import Count, Q
from django.core.management.base import BaseCommand, CommandError

from wwdb import formats
from wwdb.models import (
    Breaktest, Calibration, Cast, Cruise, CutbackRetermination, DeploymentType, FactorOfSafety,
    TerminationType, Winch, Wire, WireLocation, WireRopeData,
)

RECORDS = settings.BASE_DIR / 'persistent' / 'simulator_records.json'
DEMO = 'SIM-DEMO'


def load_records():
    try:
        return json.loads(RECORDS.read_text())
    except (OSError, ValueError):
        return {}


def save_records(records):
    RECORDS.write_text(json.dumps(records, indent=1))


def remember(records, kind, pk):
    """Add a record to the list --clean reads. Merged with the file as it is now, so a
    record another run added meanwhile (e.g. --demo-setup while one is sending) is kept."""
    for kind_on_disk, pks in load_records().items():
        if isinstance(pks, list):
            records[kind_on_disk] = sorted(set(records.get(kind_on_disk, [])) | set(pks))
        else:
            records.setdefault(kind_on_disk, pks)
    records.setdefault(kind, [])
    if pk not in records[kind]:
        records[kind].append(pk)
    save_records(records)


class Profile:
    """One deployment: where the wire is at each moment, in seconds since the deployment's
    start. Speeds in m/min, positive paying out."""

    def __init__(self, depth, speed, soak):
        self.depth, self.speed, self.soak = depth, speed, soak
        self.ramp = 20.0  # [s] to reach full speed
        self.travel = depth / (speed / 60) + self.ramp / 2  # [s] each way: half speed through the ramps
        self.length = self.travel + soak + self.travel

    def at(self, t):
        """(phase, payout m, speed m/min) at t seconds into the cast; idle outside it."""
        if t < 0 or t >= self.length:
            return 'idle', 0.0, 0.0
        if t < self.travel:
            return ('lowering',) + self._leg(t)
        t -= self.travel
        if t < self.soak:
            return 'soak', self.depth, 0.0
        t -= self.soak
        if t < self.travel:
            payout, speed = self._leg(t)
            return 'hauling', self.depth - payout, -speed
        return 'idle', 0.0, 0.0

    def _leg(self, t):
        """(distance m, speed m/min) t s into a leg: ramp up, run, ramp down."""
        v = self.speed / 60  # m/s
        run = self.travel - self.ramp  # time at full speed, between the half ramps
        if t < self.ramp / 2:
            s = v * t * t / self.ramp
            return s, 60 * v * (2 * t / self.ramp)
        if t < self.ramp / 2 + run:
            return v * self.ramp / 4 + v * (t - self.ramp / 2), self.speed
        left = self.travel - t
        return self.depth - v * left * left / self.ramp, 60 * v * (2 * left / self.ramp)


class Feed:
    """One winch's simulated monitor: where its messages go, and its cast so far."""

    def __init__(self, winch, depth):
        self.winch, self.depth = winch, depth
        self.port = self.format = self.device_id = self.profile = None
        self.auto_casts = False
        self.cast_started_at = 0.0
        self.snatch_size, self.snatch_until = 0.0, -1.0
        self.phase_was, self.cast = None, None
        self.heave_offset = random.uniform(0, 60)  # its own moment in the swell: not in step with the others

    def tension(self, t, phase, payout, speed, period):
        """[lbs] the package's weight, the wire's weight in water, drag while the wire moves, the
        ship's heave, now and then a snatch on the way up, and some noise."""
        per_metre = 2.0  # [lbs/m] the wire's weight in water (heavy, so a short cast nears the limits)
        package = 1100.0  # [lbs] the CTD in water
        h = t + self.heave_offset
        heave = 120 * math.sin(2 * math.pi * h / 9) + 40 * math.sin(2 * math.pi * h / 3.7)
        in_water = payout > 2
        tension = 350 + (package + per_metre * payout if in_water else 0)
        tension += 2.2 * speed * -1 if in_water else 0  # drag: more hauling, less lowering
        tension += heave * min(payout / 50, 1)
        if phase == 'hauling' and self.snatch_until < t and random.random() < 0.005 * period:  # about 3 a haul
            self.snatch_until = t + 2.5
        if t < self.snatch_until:
            tension += self.snatch_size * math.sin(math.pi * (self.snatch_until - t) / 2.5)
        return tension + random.gauss(0, 8)


class Command(BaseCommand):
    help = 'Send a simulated winch feed to the logger (see the module docstring).'

    def add_arguments(self, parser):
        parser.add_argument('--winch', action='append', metavar='ID[:DEPTH]',
                            help='Winch id, and optionally its casts\' depth in m; give it again for more '
                                 'winches, which take turns (default 1)')
        parser.add_argument('--host', default=os.environ.get('WIRELOG_SIMULATOR_HOST') or '127.0.0.1',
                            help="The logger's address (default WIRELOG_SIMULATOR_HOST, or 127.0.0.1)")
        parser.add_argument('--port', type=int, help="The winch's UDP port (default its first enabled stream's)")
        parser.add_argument('--rate', type=float, default=10, help='Readings a second, each winch (default 10)')
        parser.add_argument('--depth', type=float, default=600, help='Deepest payout, m (default 600)')
        parser.add_argument('--speed', type=float, default=60, help='Winch speed, m/min (default 60)')
        parser.add_argument('--idle', type=float, default=180,
                            help="Seconds on deck between casts, any winch's (default 180: past automatic casts' 120 s time on deck)")
        parser.add_argument('--soak', type=float, default=60, help='Seconds at depth (default 60)')
        parser.add_argument('--demo-setup', action='store_true', help='Give the winch demo limits and a cruise')
        parser.add_argument('--auto-casts', action='store_true', help='Start and end a cast for each deployment')
        parser.add_argument('--format', choices=sorted(formats.FORMATS),
                            help="Message format to send (default the stream's; see wwdb/formats)")
        parser.add_argument('--device-id', help="Device ID in each message (default the stream's)")
        parser.add_argument('--clean', action='store_true', help='Delete everything the simulator made')

    def handle(self, *args, **opts):
        if opts['clean']:
            return self.clean()
        feeds = []
        for spec in opts['winch'] or self.default_winches():
            winch_id, _, depth = spec.partition(':')
            try:
                winch = Winch.objects.filter(pk=int(winch_id)).first()
                depth = float(depth) if depth else opts['depth']
            except ValueError:
                raise CommandError(f'--winch {spec}: give a winch id, or id:depth.')
            if winch is None:
                raise CommandError(f'No winch {winch_id}.')
            feeds.append(Feed(winch, depth))
        if len(feeds) > 1 and (opts['port'] or opts['format'] or opts['device_id']):
            raise CommandError('--port, --format and --device-id are for one winch: with several, each '
                               "is sent as its own UDP stream's.")
        if len({f.winch.pk for f in feeds}) < len(feeds):
            raise CommandError('Each winch once, please.')
        for feed in feeds:
            winch = feed.winch
            stream = winch.udp_streams.filter(enabled=True).first()
            feed.port = opts['port'] or (stream.port if stream else None)
            if feed.port is None:
                raise CommandError(f'{winch.name} has no enabled UDP stream: add one on its page, or give --port.')
            feed.format = formats.get(opts['format'] or (stream.message_format if stream else formats.DEFAULT))
            feed.device_id = opts['device_id'] or (stream.device_id if stream else '') or str(winch.pk)
            feed.auto_casts = opts['auto_casts'] and not (winch.auto_start_casts or winch.auto_end_casts)
            if opts['auto_casts'] and not feed.auto_casts:
                self.stdout.write(f'{winch.name} starts or ends casts automatically (Winch Wench): '
                                  '--auto-casts left to it.')
        records = load_records()
        if 'first_reading_id' not in records:
            records['first_reading_id'] = self.max_reading_id() + 1
            save_records(records)
        winch_ids = set(records.get('winch_ids', [])) | {f.winch.pk for f in feeds}
        if 'winch_id' in records:  # as an earlier simulator wrote it
            winch_ids.add(records.pop('winch_id'))
        records['winch_ids'] = sorted(winch_ids)
        save_records(records)
        if opts['demo_setup']:
            for feed in feeds:
                self.demo_setup(feed.winch, records)
        for cast in Cast.objects.filter(pk__in=records.get('casts', []), enddate__isnull=True):
            self.stdout.write(f'Ending cast {cast.pk}, left open when the simulator last stopped.')
            self.end_cast(cast)
        self.run(feeds, opts, records)

    def default_winches(self):
        """With no --winch: seed_demo's winches when it has run, otherwise every winch; either
        way only those with an enabled UDP stream."""
        winches = Winch.objects.filter(udp_streams__enabled=True).distinct().order_by('pk')
        from wwdb.management.commands import seed_demo
        seeded = seed_demo.load_records().get('winches', [])
        if seeded and winches.filter(pk__in=seeded).exists():
            winches = winches.filter(pk__in=seeded)
        if not winches.exists():
            raise CommandError('No winch has an enabled UDP stream to simulate: run seed_demo, or add a '
                               "stream on a winch's page, or give --winch and --port.")
        return [str(pk) for pk in winches.values_list('pk', flat=True)]

    # -- The feed

    def run(self, feeds, opts, records):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        period = 1 / opts['rate']
        for feed in feeds:
            feed.profile = Profile(feed.depth, opts['speed'], opts['soak'])
            self.stdout.write(
                f"Sending {feed.winch.name} as {feed.format.name} (device {feed.device_id}) to "
                f"{opts['host']}:{feed.port} at {opts['rate']:g} Hz: casts to {feed.depth:g} m at "
                f"{opts['speed']:g} m/min, {feed.profile.length / 60:.1f} min each. "
                f"Tension member: {feed.winch.active_wire or 'none'}.")
        if len(feeds) > 1:
            self.stdout.write(f"One cast at a time, {opts['idle']:g} s on deck between them: "
                              + ', then '.join(f.winch.name for f in feeds) + ', and round again.')
        start = time.monotonic()
        turn, next_cast_at = 0, opts['idle']  # whose cast is next, and when
        casting = None  # the feed in the water
        to_end = []  # (when, cast): ended a moment after the last reading, so the logger has it
        tick = 0
        while True:
            t = time.monotonic() - start
            now = datetime.now(timezone.utc)
            if casting is None and t >= next_cast_at:
                casting = feeds[turn % len(feeds)]
                turn += 1
                casting.cast_started_at = t
                # This cast's biggest snatch: past the alarm on most casts, past the SWT on some
                casting.snatch_size = random.choice((300, 900, 900, 1400))
            for feed in feeds:
                cast_t = t - feed.cast_started_at if feed is casting else -1
                phase, payout, speed = feed.profile.at(cast_t)
                if feed is casting and cast_t >= feed.profile.length:
                    casting, next_cast_at = None, t + opts['idle']
                tension = feed.tension(t, phase, payout, speed, period)
                message = feed.format.encode(
                    formats.Reading(payout=payout, speed=speed, tension=tension, time=now), feed.device_id)
                sock.sendto(message.encode(), (opts['host'], feed.port))

                if phase != feed.phase_was:
                    label = f' {feed.winch.name}' if len(feeds) > 1 else ''
                    self.stdout.write(f'{now:%H:%M:%S}{label} {phase}')
                    if feed.auto_casts and phase == 'lowering':
                        feed.cast = self.start_cast(feed.winch, records)
                    elif feed.auto_casts and phase == 'idle' and feed.cast is not None:
                        to_end.append((t + 2, feed.cast))
                        feed.cast = None
                    feed.phase_was = phase
            while to_end and to_end[0][0] <= t:
                self.end_cast(to_end.pop(0)[1])
            tick += 1
            time.sleep(max(0.0, start + tick * period - time.monotonic()))

    def start_cast(self, winch, records):
        # The winch's usual deployment type: a trawl winch's casts aren't CTDs
        usual = (Cast.objects.filter(winch=winch, deploymenttype__isnull=False).values('deploymenttype')
                 .annotate(n=Count('pk')).order_by('-n').first())
        kind = (DeploymentType.objects.filter(pk=usual['deploymenttype']).first() if usual
                else DeploymentType.objects.filter(name='CTD Cast').first())
        cast = Cast(winch=winch, deploymenttype=kind, notes='Simulated cast (simulate_winch)')
        cast.startcast_get_datetime()
        cast.get_active_wire()
        cast.save()
        remember(records, 'casts', cast.pk)
        self.stdout.write(f'  started cast {cast.pk}')
        return cast

    def end_cast(self, cast):
        cast.refresh_from_db()
        if cast.enddate is not None:  # Ended by hand meanwhile
            return
        cast.endcast_get_datetime()
        cast.save()
        cast.get_active_wire()
        cast.endcastcal()
        cast.get_cast_duration()
        cast.get_active_length()
        cast.get_active_safeworkingtension()
        cast.get_active_factorofsafety()
        cast.save()
        from wwdb import cruise_package
        cruise_package.refresh_after_cast(cast)
        self.stdout.write(f'  ended cast {cast.pk}: max tension {cast.maxtension} lbs, payout {cast.maxpayout} m')

    # -- Demo records

    def demo_setup(self, winch, records):
        """Demo limits for the winch, unless it has a tension member already."""
        today = date.today()
        if winch.active_wire is None:
            rope = WireRopeData.objects.filter(name='322 EM', nominalbreakingload__isnull=False).first()
            if rope is None:
                rope = WireRopeData.objects.create(
                    name=f'{DEMO} 322 EM', cabletype=WireRopeData.ELECTRO_MECHANICAL,
                    nominalbreakingload=10000, diameter='0.322')
                remember(records, 'wire_types', rope.pk)
            fs, _ = FactorOfSafety.objects.get_or_create(factorofsafety=2.5)
            wire = Wire.objects.create(nsfid=DEMO, wirerope=rope, factorofsafety=fs, dryendtag=3000,
                                       notes='Demo tension member (simulate_winch)')
            remember(records, 'wires', wire.pk)
            move = WireLocation.objects.create(wireid=wire, winch=winch, date=today - timedelta(days=1))
            remember(records, 'wire_moves', move.pk)
            test = Breaktest.objects.create(wire=wire, date=today - timedelta(days=60),
                                            testedbreakingload=rope.nominalbreakingload)
            remember(records, 'break_tests', test.pk)
            self.stdout.write(f'Put demo tension member {DEMO} on {winch.name} '
                              f'(safe working tension {wire.safe_working_tension:,.0f} lbs).')
        wire = winch.active_wire
        if wire is not None and wire.nsfid == DEMO and wire.active_wetendtag is None:
            # Where its meter marks start: the live page and end of cast count from the wet end
            # tag to give the meter mark at the block.
            cut = CutbackRetermination.objects.create(
                wire=wire, date=today - timedelta(days=60), end=CutbackRetermination.WET, wetendtag=0,
                dryendtag=wire.dryendtag, lengthaftercutback=wire.dryendtag, operator='Demo',
                terminationtype=TerminationType.objects.first(),
                notes='Demo termination (simulate_winch)')
            remember(records, 'cutbacks', cut.pk)
            self.stdout.write(f'Recorded a demo termination on {DEMO}: wet end tag 0 m, dry end tag {wire.dryendtag} m.')
        cell = winch.load_cell_on()
        if cell is None:
            from wwdb.models import LoadCell, LoadCellMove
            cell = LoadCell.objects.create(name=f'Load pin ({DEMO})', capacity=10000)
            LoadCellMove.objects.create(load_cell=cell, winch=winch, date=today - timedelta(days=60),
                                        notes='Demo load cell (simulate_winch)')
            remember(records, 'load_cells', cell.pk)  # its installs go with it
        if not winch.calibrations_on().exists():
            calibration = Calibration.objects.create(winch=winch, load_cell=cell, date=today - timedelta(days=30),
                                                     alarmsetpoint=3500, tensionmonitoringaccuracy=2.0)
            remember(records, 'calibrations', calibration.pk)
            self.stdout.write('Added a demo calibration: alarm setpoint 3500 lbs.')
        if not winch.tension_display_rate:
            winch.tension_monitoring_system = winch.tension_monitoring_system or 'LCI-90i (simulated)'
            winch.tension_display_rate = 10
            winch.save(update_fields=['tension_monitoring_system', 'tension_display_rate'])
        if not winch.sheave_train():
            from wwdb.models import Sheave, SheaveMove
            for position, name in enumerate(('Level wind', 'A-frame block'), start=1):
                sheave = Sheave.objects.create(name=f'{name} ({DEMO})', tread_diameter=16, groove_width='0.4')
                SheaveMove.objects.create(sheave=sheave, winch=winch, position=position, date=today - timedelta(days=1),
                                          notes='Demo sheave (simulate_winch)')
                remember(records, 'sheaves', sheave.pk)  # its moves go with it
        if not Cruise.objects.filter(startdate__lte=today, enddate__gte=today).exists():
            cruise = Cruise.objects.create(number=DEMO, name='Simulated cruise', chief_scientist='Demo',
                                           startdate=today, enddate=today + timedelta(days=7))
            remember(records, 'cruises', cruise.pk)
            self.stdout.write(f'Added cruise {DEMO} from {today} for a week.')

    # -- Cleaning up

    def max_reading_id(self):
        conn = mysql.connector.connect(**settings.WINCH_DATA_DB)
        try:
            cursor = conn.cursor()
            cursor.execute('SELECT COALESCE(MAX(id), 0) FROM winch_data')
            return int(cursor.fetchone()[0])
        finally:
            conn.close()

    def clean(self):
        records = load_records()
        if not records:
            self.stdout.write('Nothing to clean: the simulator has made nothing.')
            return
        from wwdb.models import LoadCell, Sheave
        for kind, model in (('casts', Cast), ('break_tests', Breaktest), ('cutbacks', CutbackRetermination),
                            ('wire_moves', WireLocation),
                            ('calibrations', Calibration), ('load_cells', LoadCell), ('sheaves', Sheave),
                            ('wires', Wire),
                            ('wire_types', WireRopeData), ('cruises', Cruise)):
            found = model.objects.filter(pk__in=records.get(kind, []))
            if model is Cast:  # and those Winch Wench made on the demo tension member
                found = Cast.objects.filter(Q(pk__in=records.get(kind, [])) | Q(wire__in=records.get('wires', [])))
            count, _ = found.delete()
            if count:
                self.stdout.write(f'Deleted {count} {kind.replace("_", " ")}.')
        winch_ids = records.get('winch_ids', []) + ([records['winch_id']] if 'winch_id' in records else [])
        if 'first_reading_id' in records and winch_ids:
            conn = mysql.connector.connect(**settings.WINCH_DATA_DB)
            try:
                cursor = conn.cursor()
                cursor.execute(f'DELETE FROM winch_data WHERE winch_id IN ({", ".join(["%s"] * len(winch_ids))}) '
                               'AND id >= %s', (*winch_ids, records['first_reading_id']))
                conn.commit()
                self.stdout.write(f'Deleted {cursor.rowcount} simulated readings from MySQL.')
            finally:
                conn.close()
        RECORDS.unlink(missing_ok=True)
        self.stdout.write('The winch\'s monitoring settings (display rate, system) were left as they are.')
