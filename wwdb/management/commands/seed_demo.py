"""python manage.py seed_demo: fill WireLog with a believable two years of a ship's wire work.

Adds, beside whatever is there already, a set of equipment with its own history (September 2024
to the end of November 2026), cruises in it, and casts with their logged readings in MySQL:

    winches      Hydro, Trawl, Deep Tow and Portable, each with a tension member, a sheave
                 train and a load cell; plus a spare block, a spare load pin and a spare 322 EM
    loggers      a UDP stream for each winch: Hydro, Trawl and Deep Tow are LCI-90s sharing port
                 5001 as device IDs 2, 3 and 4; the Portable winch's, on port 5002, is disabled
                 while it's unrigged
    history      the hydro wire kinks on a cruise, is cut back, then retired and replaced; the
                 deep tow winch goes out for a level-wind rebuild; the portable winch goes ashore
                 each winter; the hydro load pin goes to the cal lab while the spare stands in;
                 the spare block goes out for new bearings
    maintenance  break tests, cutbacks and reterminations, calibrations with their readings,
                 lubrications (the trawl wire is left just overdue)
    cruises      ten, around Alaska
    casts        CTDs, tow-yos, multicores, gravity cores, grabs, bongo nets and camera tows, one
                 at a time whichever winch they're on,
                 named <cruise>_CTD###_<mmdd> (MC, GC, VVG, CAM for the others; bongo nets
                 unnamed), each with 1 Hz readings (payout, speed, tension) in winch_data, and its max
                 tension, payout and the rest worked out by end of cast as for a real cast

What it makes is listed in persistent/seed_demo_records.json; --clean deletes exactly that,
and every cast and reading of the seeded winches (those the logger made from a simulated feed
too). It won't seed twice: clean first.

    docker compose exec web python manage.py seed_demo            # about a minute
    docker compose exec web python manage.py seed_demo --clean

To see the shared port live, feed it with the simulator: one for all three LCI-90s, each sent
as its own device ID (the ids are the seeded winches', from the winch pages; the hydro winch
starts and ends its own casts as Winch Wench). As on a ship, one wire is in the water at a time:
the winches take turns, the others on deck meanwhile. The seeded history keeps that rule too.

    docker compose run -d --rm --no-deps --name wirelog-simulator web python -u manage.py \
        simulate_winch --winch <hydro id>:800 --winch <trawl id>:300 --winch <deep tow id>:500 \
        --rate 2 --idle 60 --auto-casts
    docker stop wirelog-simulator
"""

import json
import math
import random
from datetime import date, datetime, time, timedelta
from decimal import Decimal

import mysql.connector
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q

from wwdb import equipment_state as es
from wwdb.models import (
    Breaktest, Calibration, CalibrationVerification, Cast, Cruise, CutbackRetermination,
    DeploymentType, FactorOfSafety, LoadCell, LoadCellMove, Lubrication, LubricationType, Sheave,
    SheaveMove, TensionCalibration, TensionVerification, TerminationType, UDPStream, Winch, WinchMove,
    WinchOperator, Wire, WireLocation, WireRopeData,
)

RECORDS = settings.BASE_DIR / 'persistent' / 'seed_demo_records.json'

# Deletion order for --clean: what refers to something before what it refers to.
KINDS = [
    ('casts', Cast), ('calibrations', Calibration), ('lubrications', Lubrication),
    ('break_tests', Breaktest), ('cutbacks', CutbackRetermination), ('wire_moves', WireLocation),
    ('load_cell_moves', LoadCellMove), ('load_cells', LoadCell), ('sheave_moves', SheaveMove),
    ('sheaves', Sheave), ('winch_moves', WinchMove), ('udp_streams', UDPStream), ('wires', Wire),
    ('winches', Winch),
    ('cruises', Cruise), ('operators', WinchOperator), ('deployment_types', DeploymentType),
    ('wire_types', WireRopeData), ('factors_of_safety', FactorOfSafety),
    ('termination_types', TerminationType), ('lubrication_types', LubricationType),
]

# Operators: (name, still aboard). Fictional.
OPERATORS = [('Ana Reyes', True), ('Tom Haverly', True), ('Kit Jorgensen', True),
             ('Sam Okafor', True), ('Lena Marsh', True), ('Dev Raman', False)]
LEFT_SHIP = date(2025, 12, 15)  # when Dev Raman left (made inactive)

# Cruises: (number, start, end, name, chief scientist, location, ports, region, sea state 0-1)
CRUISES = [
    ('SKQ202415S', date(2024, 9, 8), date(2024, 9, 27), 'Chukchi Ecosystem Observatory', 'R. Tanaka',
     'Chukchi Sea', ('Nome, AK', 'Nome, AK'), 'chukchi', 0.4),
    ('SKQ202417S', date(2024, 10, 10), date(2024, 10, 24), 'Gulf of Alaska Line P Extension', 'M. Oyelaran',
     'Gulf of Alaska', ('Seward, AK', 'Seward, AK'), 'goa', 0.8),
    ('SKQ202505S', date(2025, 4, 15), date(2025, 5, 2), 'Bering Sea Spring Bloom', 'J. Kowalczyk',
     'Southeastern Bering Sea', ('Dutch Harbor, AK', 'Nome, AK'), 'bering', 0.6),
    ('SKQ202508S', date(2025, 6, 1), date(2025, 6, 18), 'Northern Bering Benthic Hotspots', 'E. Lindqvist',
     'Northern Bering Sea', ('Nome, AK', 'Nome, AK'), 'nbs', 0.3),
    ('SKQ202511S', date(2025, 7, 20), date(2025, 8, 12), 'Beaufort Shelf-Break Exchange', 'P. Achterberg',
     'Beaufort Sea', ('Nome, AK', 'Nome, AK'), 'beaufort', 0.5),
    ('SKQ202514S', date(2025, 9, 5), date(2025, 9, 25), 'Aleutian Margin Coring', 'S. Whitfield',
     'Gulf of Alaska', ('Seward, AK', 'Kodiak, AK'), 'goa', 0.7),
    ('SKQ202603S', date(2026, 4, 2), date(2026, 4, 20), 'Bering Ice Edge Process Study', 'H. Nakamura',
     'Bering Sea', ('Dutch Harbor, AK', 'Dutch Harbor, AK'), 'bering', 0.7),
    ('SKQ202607S', date(2026, 6, 10), date(2026, 6, 30), 'Chukchi Shelf Carbon', 'L. Ferreira',
     'Chukchi Sea', ('Nome, AK', 'Nome, AK'), 'chukchi', 0.3),
    ('SKQ202611S', date(2026, 8, 15), date(2026, 9, 6), 'Canada Basin Deep Water', 'D. Abernethy',
     'Arctic Ocean', ('Nome, AK', 'Nome, AK'), 'basin', 0.3),
    ('SKQ202614S', date(2026, 10, 5), date(2026, 10, 22), 'Gulf of Alaska Seamount Habitats', 'C. Valdivia',
     'Gulf of Alaska', ('Seward, AK', 'Seward, AK'), 'goa', 0.9),
]

# Regions: (centre lat, lon, spread deg lat, lon, depth range m)
REGIONS = {
    'chukchi': (70.0, -166.5, 1.5, 4.0, (38, 62)),
    'goa': (57.8, -149.0, 1.2, 3.0, (150, 4200)),
    'bering': (57.5, -168.5, 1.5, 4.0, (65, 140)),
    'nbs': (62.5, -171.0, 1.0, 3.0, (40, 80)),
    'beaufort': (71.4, -151.5, 0.4, 4.0, (60, 1800)),
    'basin': (76.0, -158.0, 2.0, 8.0, (3200, 3850)),
}

# What each cruise does: {deployment type: (count range)}. Shelf cruises grab, deep ones core.
CRUISE_WORK = {
    'chukchi': {'CTD Cast': (20, 30), 'Van Veen Grab': (8, 12), 'Multicore': (3, 5), 'Bongo Net': (6, 10)},
    'goa': {'CTD Cast': (14, 20), 'CTD Tow-Yo': (1, 2), 'Gravity Core': (3, 6), 'Multicore': (3, 6),
            'Camera Tow': (2, 4), 'Bongo Net': (4, 8)},
    'bering': {'CTD Cast': (22, 32), 'Van Veen Grab': (6, 10), 'Bongo Net': (8, 12)},
    'nbs': {'CTD Cast': (18, 26), 'Van Veen Grab': (10, 14), 'Multicore': (4, 6), 'Bongo Net': (5, 8)},
    'beaufort': {'CTD Cast': (24, 34), 'CTD Tow-Yo': (2, 3), 'Multicore': (4, 6), 'Bongo Net': (6, 9)},
    'basin': {'CTD Cast': (12, 16), 'Gravity Core': (3, 4), 'Multicore': (3, 4), 'Camera Tow': (2, 3)},
}

DEPLOYMENT_TYPES = {  # name: (equipment, winch key)
    'CTD Cast': ('SBE 911plus with 24-bottle rosette', 'hydro'),
    'CTD Tow-Yo': ('SBE 911plus with 24-bottle rosette', 'hydro'),
    'Multicore': ('8-tube Ocean Instruments multicorer', 'trawl'),
    'Gravity Core': ('3 m gravity corer with 600 lb head', 'trawl'),
    'Van Veen Grab': ('0.1 m2 van Veen grab', 'trawl'),
    'Camera Tow': ('Towed camera sled', 'deeptow'),
    'Bongo Net': ('60 cm bongo nets with flowmeters', 'portable'),
}

# Each deployment's package: (weight in air lbs, in water lbs, drag lbs per m/min hauling)
PACKAGES = {
    'CTD Cast': (2300, 1000, 2.5), 'CTD Tow-Yo': (2300, 1000, 3.0),
    'Multicore': (1500, 1250, 2.5), 'Gravity Core': (1400, 1200, 1.5),
    'Van Veen Grab': (180, 150, 0.6), 'Camera Tow': (2600, 1900, 5.0), 'Bongo Net': (110, 90, 0.8),
}

WATER = 0.87  # a steel wire's weight in water over in air

# Cast IDs, <cruise>_<code><number>_<mmdd>, numbered within the cruise by code. Bongo nets go
# without one: the cast ID is optional.
CAST_ID_CODES = {'CTD Cast': 'CTD', 'CTD Tow-Yo': 'CTD', 'Multicore': 'MC', 'Gravity Core': 'GC',
                 'Van Veen Grab': 'VVG', 'Camera Tow': 'CAM'}


def load_records():
    try:
        return json.loads(RECORDS.read_text())
    except (OSError, ValueError):
        return {}


class Seeder:
    def __init__(self, out, rng):
        self.out = out
        self.rng = rng
        self.records = {}
        self.user = None

    def keep(self, kind, obj):
        self.records.setdefault(kind, []).append(obj.pk)
        return obj

    # -- Lookups that may make what's missing

    def lookup(self, kind, model, defaults=None, **match):
        obj = model.objects.filter(**match).first()
        if obj is None:
            obj = self.keep(kind, model.objects.create(**match, **(defaults or {})))
        return obj

    # -- Equipment and its history

    def build(self):
        from django.contrib.auth.models import User
        self.user = User.objects.filter(is_superuser=True).order_by('id').first()
        L = self.lookup
        fos = {f: L('factors_of_safety', FactorOfSafety, factorofsafety=f) for f in (2.5, 3.0, 5.0)}
        rope = {
            '322': L('wire_types', WireRopeData, name='322 EM', defaults=dict(
                diameter=Decimal('0.322'), cabletype=WireRopeData.ELECTRO_MECHANICAL, manufacturer='Rochester',
                nominalbreakingload=10000, weightperfoot=0.175)),
            '916': L('wire_types', WireRopeData, name='9/16', defaults=dict(
                diameter=Decimal('0.5625'), construction='3x19AA', cabletype=WireRopeData.MECHANICAL,
                nominalbreakingload=32500, weightperfoot=0.492)),
            '681': L('wire_types', WireRopeData, name='681 EO', defaults=dict(
                diameter=Decimal('0.681'), cabletype=WireRopeData.ELECTRO_OPTICAL, manufacturer='Rochester',
                nominalbreakingload=42000, weightperfoot=0.747)),
            '14': L('wire_types', WireRopeData, name='1/4', defaults=dict(
                diameter=Decimal('0.25'), construction='3x19AA', cabletype=WireRopeData.MECHANICAL,
                manufacturer='MacWhyte', nominalbreakingload=6750, weightperfoot=0.0997)),
        }
        self.term = {n: L('termination_types', TerminationType, name=n)
                     for n in ('Poured socket', 'Mechanical termination')}
        self.lube = {n: L('lubrication_types', LubricationType, name=n)
                     for n in ('Grignard PreLube 19', 'Grignard OLL-D-2')}
        self.deployment = {n: L('deployment_types', DeploymentType, name=n, defaults=dict(equipment=e, status=True))
                           for n, (e, _) in DEPLOYMENT_TYPES.items()}
        self.operators = {}
        for name, active in OPERATORS:
            self.operators[name] = L('operators', WinchOperator, name=name, defaults=dict(status=active))
        self.wench = WinchOperator.automatic()

        def winch(key, **kw):
            fields = dict(tension_monitoring_system='LCI-90i', tension_display_rate=10,
                          logging_inactive_mode='periodic', logging_interval_minutes=5)
            w = self.keep('winches', Winch.objects.create(**{**fields, **kw}))
            return w

        self.winch = {
            'hydro': winch('hydro', name='Hydro Winch', manufacturer='Markey Machinery', model='DUSH-5',
                           serial_number='MK-1187', auto_start_casts=True, auto_end_casts=True),
            'trawl': winch('trawl', name='Trawl Winch', manufacturer='Markey Machinery', model='DESH-9',
                           serial_number='MK-0942'),
            'deeptow': winch('deeptow', name='Deep Tow Winch', manufacturer='Dynacon', model='2041',
                             serial_number='DY-20417'),
            'portable': winch('portable', name='Portable Winch', manufacturer='Dynacon', model='1500 Portable',
                              serial_number='DY-15022', tension_display_rate=5),
        }

        self.streams()

        def wire(nsfid, r, f, acquired, serial, notes=''):
            return self.keep('wires', Wire.objects.create(
                wirerope=rope[r], factorofsafety=fos[f], nsfid=nsfid, manufacturerid=serial, dateacquired=acquired,
                dryendtag=0, notes=notes))

        self.wire = {
            'hydro_old': wire('WP-0417', '322', 2.5, date(2023, 5, 10), 'R-322-19-0884'),
            'hydro_new': wire('WP-0562', '322', 2.5, date(2025, 6, 2), 'R-322-24-1207'),
            'trawl': wire('WP-0388', '916', 3.0, date(2022, 8, 22), 'WR-916-21-033'),
            'deeptow': wire('WP-0291', '681', 2.5, date(2021, 11, 3), 'R-681-21-0102'),
            'portable': wire('UAF-0014', '14', 5.0, date(2024, 3, 18), 'MW-14-24-512'),
        }

        def sheave(name, sn, maker, tread, groove, notes=''):
            return self.keep('sheaves', Sheave.objects.create(
                name=name, serial_number=sn, manufacturer=maker, tread_diameter=Decimal(tread),
                groove_width=Decimal(groove), notes=notes))

        self.sheave = {
            'hydro_lw': sheave('Hydro level wind sheave', 'MK-LW-1187', 'Markey Machinery', '16', '0.38'),
            'hydro_ob': sheave('Hydro overboarding sheave', 'DY-OB-3122', 'Dynacon', '30', '0.38',
                               'Instrumented: carries the hydro load pin.'),
            'trawl_fl': sheave('Trawl fairlead', 'MK-FL-0942', 'Markey Machinery', '24', '0.66'),
            'trawl_af': sheave('Stern A-frame block (trawl)', 'US-36-1008', 'US Block', '36', '0.66'),
            'deeptow_fl': sheave('Deep tow fairlead', 'DY-FL-20417', 'Dynacon', '36', '0.75'),
            'deeptow_af': sheave('Stern A-frame block (deep tow)', 'US-42-0817', 'US Block', '42', '0.75',
                                 'Instrumented: carries the deep tow load pin.'),
            'portable': sheave('Portable davit block', 'NB-12-2207', 'Nautilus Block', '12', '0.30'),
            'spare': sheave('Spare 30-inch block', 'US-30-1144', 'US Block', '30', '0.70'),
        }

        def cell(name, sn, model, cap):
            return self.keep('load_cells', LoadCell.objects.create(
                name=name, serial_number=sn, manufacturer='Measurement Technology NW', model=model, capacity=cap))

        self.cell = {
            'hydro': cell('Hydro overboarding load pin', 'MTNW-27731', 'LP-10K', 10000),
            'spare': cell('Spare 10K load pin', 'MTNW-29102', 'LP-10K', 10000),
            'trawl': cell('Trawl winch load pin', 'MTNW-24410', 'LP-25K', 25000),
            'deeptow': cell('Deep tow A-frame load pin', 'MTNW-22958', 'LP-25K', 25000),
            'portable': cell('Portable winch load cell', 'MTNW-30377', 'LC-3K', 3000),
        }

        self.events = []
        self.history()
        # Every move, test and record in date order, so the order entered matches the dates.
        for day, _, action in sorted(self.events, key=lambda e: (e[0], e[1])):
            action()

    # Each winch's LCI-90: (winch, port, device ID, enabled). Three broadcast to one port.
    STREAMS = [('hydro', 5001, '2', True), ('trawl', 5001, '3', True), ('deeptow', 5001, '4', True),
               ('portable', 5002, '5', False)]

    def streams(self):
        """A UDP stream for each winch, held to the forms' rules for sharing a port."""
        from wwdb.forms import UDPStreamForm
        for key, port, device_id, enabled in self.STREAMS:
            if enabled:
                UDPStreamForm.check_shared_port(
                    list(UDPStream.objects.filter(enabled=True, listen_address='0.0.0.0', port=port)),
                    'lci90', device_id)
            self.keep('udp_streams', UDPStream.objects.create(
                winch=self.winch[key], listen_address='0.0.0.0', port=port, enabled=enabled,
                message_format='lci90', device_id=device_id))

    def at(self, day, action):
        self.events.append((day, len(self.events), action))

    def history(self):
        W, S, C, R = self.winch, self.sheave, self.cell, self.wire
        start = date(2024, 9, 1)
        u = dict(enteredby_id=self.user.pk if self.user else None)

        def winch_state(day, w, state, **kw):
            self.at(day, lambda: self.keep('winch_moves', WinchMove.objects.create(
                winch=w, date=day, state=state, **u, **kw)))

        def sheave_to(day, s, w=None, position=None, state='', **kw):
            self.at(day, lambda: self.keep('sheave_moves', SheaveMove.objects.create(
                sheave=s, date=day, winch=w, position=position, state=state, **u, **kw)))

        def cell_to(day, c, winch=None, sheave=None, state='', **kw):
            self.at(day, lambda: self.keep('load_cell_moves', LoadCellMove.objects.create(
                load_cell=c, date=day, winch=winch, sheave=sheave, state=state, **u, **kw)))

        def wire_to(day, wire, w=None, state='', operator='Ana Reyes', **kw):
            self.at(day, lambda: self.keep('wire_moves', WireLocation.objects.create(
                wireid=wire, date=day, winch=w, state=state, operator=operator, **u, **kw)))

        def break_test(day, wire, load, notes=''):
            self.at(day, lambda: self.keep('break_tests', Breaktest.objects.create(
                wire=wire, date=day, testedbreakingload=load, operator='Ana Reyes', notes=notes)))

        def cutback(day, wire, wet, term, notes='', operator='Kit Jorgensen', reset=True):
            def make():
                c = CutbackRetermination(wire=wire, date=day, end=CutbackRetermination.WET, wetendtag=wet,
                                         terminationtype=self.term[term], notes=notes, operator=operator,
                                         resets_cast_count=reset)
                c.submit_dry_end_tag()
                c.submit_length()
                c.save()
                self.keep('cutbacks', c)
            self.at(day, make)

        def lubricate(day, wire, start_mark, end_mark, kind='Grignard PreLube 19', operator='Sam Okafor', notes=''):
            self.at(day, lambda: self.keep('lubrications', Lubrication.objects.create(
                wire=wire, date=day, lubricationtype=self.lube[kind], operator=operator,
                lubestartmetermark=start_mark, lubeendmetermark=end_mark, lubelength=end_mark - start_mark,
                notes=notes)))

        def calibrate(day, cell, winch, wire, operator='Ana Reyes', notes=''):
            self.at(day, lambda: self.calibration(day, cell, winch, wire, operator, notes))

        # Records begin: everything in place. Wires on their winches, terminated and tested.
        for w in W.values():
            winch_state(start, w, es.IN_USE, notes='Records begin.')
        for key, wire_key, load, wet, term in (
                ('hydro', 'hydro_old', 10350, 7420, 'Mechanical termination'),
                ('trawl', 'trawl', 34100, 9480, 'Poured socket'),
                ('deeptow', 'deeptow', 43600, 9950, 'Mechanical termination'),
                ('portable', 'portable', 7010, 600, 'Poured socket')):
            wire_to(start, R[wire_key], W[key], notes='On the winch when records began.')
            break_test(start, R[wire_key], load, 'From the Wire Pool test certificate.')
            cutback(start, R[wire_key], wet, term, 'Termination in place when records began.')
        for key, sheaves in (('hydro', ('hydro_lw', 'hydro_ob')), ('trawl', ('trawl_fl', 'trawl_af')),
                             ('deeptow', ('deeptow_fl', 'deeptow_af')), ('portable', ('portable',))):
            for position, s in enumerate(sheaves, start=1):
                sheave_to(start, S[s], W[key], position)
        sheave_to(start, S['spare'], state=es.NOT_IN_USE, notes='Spare: in the hold.')
        cell_to(start, C['hydro'], sheave=S['hydro_ob'])
        cell_to(start, C['trawl'], winch=W['trawl'])
        cell_to(start, C['deeptow'], sheave=S['deeptow_af'])
        cell_to(start, C['portable'], winch=W['portable'])
        cell_to(start, C['spare'], state=es.NOT_IN_USE, notes='Spare: in the electronics shop.')
        for key, wire_key in (('hydro', 'hydro_old'), ('trawl', 'trawl'), ('deeptow', 'deeptow'),
                              ('portable', 'portable')):
            calibrate(date(2024, 9, 4), C[key], W[key], R[wire_key], notes='Pre-season calibration.')
        lubricate(date(2024, 9, 5), R['hydro_old'], 0, 4500)
        lubricate(date(2024, 9, 5), R['portable'], 0, 600, kind='Grignard OLL-D-2')
        lubricate(date(2024, 10, 2), R['deeptow'], 200, 6000)

        # Autumn 2024: the hydro wire is reterminated between cruises; the portable winch goes ashore.
        cutback(date(2024, 10, 1), R['hydro_old'], 7370, 'Mechanical termination',
                'Routine 50 m cutback and retermination between cruises.')
        winch_state(date(2024, 11, 15), W['portable'], es.SHORE_SIDE, notes='Ashore for the winter in the Seward warehouse.')
        lubricate(date(2024, 11, 20), R['trawl'], 0, 9480, notes='Full-length lubrication in the shipyard.')

        # Winter 2025: the spare block goes out for new bearings.
        sheave_to(date(2025, 3, 3), S['spare'], state=es.OUT_FOR_SERVICE, sent_by='Kit Jorgensen',
                  expected_return=date(2025, 4, 15), notes='Bearings rough: sent to US Block for replacement.')
        sheave_to(date(2025, 4, 22), S['spare'], state=es.NOT_IN_USE, notes='Back from US Block with new bearings.')
        calibrate(date(2025, 4, 10), C['hydro'], W['hydro'], R['hydro_old'], notes='Pre-season calibration.')
        calibrate(date(2025, 4, 11), C['trawl'], W['trawl'], R['trawl'], notes='Pre-season calibration.')
        winch_state(date(2025, 5, 1), W['portable'], es.IN_USE, notes='Back aboard and rigged on the starboard davit.')
        calibrate(date(2025, 5, 3), C['portable'], W['portable'], R['portable'])

        # Spring and summer 2025: a cutback with a break test on the cut-off sample.
        cutback(date(2025, 5, 5), R['hydro_old'], 7300, 'Mechanical termination',
                'Cutback after SKQ202505S: armor birdcaging near the termination.')
        break_test(date(2025, 5, 20), R['hydro_old'], 10120, 'Sample from the 5 May cutback: tested ashore.')
        wire_to(date(2025, 6, 4), R['hydro_new'], state=es.NOT_IN_USE,
                notes='New 322 EM from the Wire Pool: on a storage drum in the hold.')
        break_test(date(2025, 6, 4), R['hydro_new'], 10480, 'From the Wire Pool test certificate.')
        lubricate(date(2025, 6, 20), R['hydro_old'], 0, 4500)

        # SKQ202511S: the hydro wire kinks on recovery (see the flagged cast) and is cut back at sea.
        cutback(date(2025, 8, 4), R['hydro_old'], 6990, 'Mechanical termination',
                'Cut 310 m after a kink near the termination on recovery. Reterminated at sea.',
                operator='Tom Haverly')
        # Retired after the cruise, the new wire spooled on in its place.
        wire_to(date(2025, 8, 20), R['hydro_old'], state=es.RETIRED,
                notes='Retired after the kink on SKQ202511S: returned to the Wire Pool.')
        wire_to(date(2025, 8, 21), R['hydro_new'], W['hydro'], notes='Spooled onto the hydro winch in Nome.')
        cutback(date(2025, 8, 21), R['hydro_new'], 8040, 'Mechanical termination', 'First termination.')
        lubricate(date(2025, 8, 22), R['hydro_new'], 0, 8040, notes='Lubricated while spooling on.')
        calibrate(date(2025, 8, 23), C['hydro'], W['hydro'], R['hydro_new'],
                  notes='Recalibrated with the new tension member.')

        cutback(date(2025, 9, 28), R['trawl'], 9420, 'Poured socket',
                'Socket re-poured after SKQ202514S coring: 60 m cut.')

        # Autumn 2025: the portable winch ashore; the hydro load pin goes to the cal lab, the spare in.
        winch_state(date(2025, 10, 20), W['portable'], es.SHORE_SIDE, notes='Ashore for the winter.')
        cell_to(date(2025, 10, 24), C['hydro'], state=es.OUT_FOR_SERVICE, sent_by='Ana Reyes',
                expected_return=date(2026, 1, 31), notes='To the manufacturer for its two-year calibration.')
        cell_to(date(2025, 10, 24), C['spare'], sheave=S['hydro_ob'], notes='Standing in for the hydro load pin.')
        calibrate(date(2025, 10, 25), C['spare'], W['hydro'], R['hydro_new'])
        lubricate(date(2025, 11, 20), R['trawl'], 0, 9420)

        # Winter 2026: the deep tow winch's level wind is rebuilt ashore, its wire and sheaves with it.
        winch_state(date(2026, 1, 12), W['deeptow'], es.OUT_FOR_SERVICE, sent_by='Kit Jorgensen',
                    expected_return=date(2026, 3, 1), notes='Level wind rebuild at Dynacon.')
        winch_state(date(2026, 3, 18), W['deeptow'], es.IN_USE, notes='Back from Dynacon: level wind rebuilt.')
        cutback(date(2026, 3, 20), R['deeptow'], 9880, 'Mechanical termination', 'Reterminated after the winch came back.',
                reset=False)
        cell_to(date(2026, 3, 26), C['spare'], state=es.NOT_IN_USE, notes='Back to the shop: the hydro pin is back.')
        cell_to(date(2026, 3, 26), C['hydro'], sheave=S['hydro_ob'], notes='Back from calibration.')
        for key, wire_key in (('hydro', 'hydro_new'), ('trawl', 'trawl'), ('deeptow', 'deeptow')):
            calibrate(date(2026, 3, 28), C[key], W[key], R[wire_key], notes='Pre-season calibration.')
        lubricate(date(2026, 3, 30), R['deeptow'], 0, 9880)
        winch_state(date(2026, 5, 10), W['portable'], es.IN_USE, notes='Back aboard and rigged.')
        calibrate(date(2026, 5, 11), C['portable'], W['portable'], R['portable'])
        lubricate(date(2026, 5, 12), R['portable'], 0, 600, kind='Grignard OLL-D-2')
        cutback(date(2026, 7, 2), R['hydro_new'], 7990, 'Mechanical termination', 'Routine 50 m cutback.')
        lubricate(date(2026, 7, 3), R['hydro_new'], 0, 4000)

        # Now: the portable winch is aboard but unrigged; the trawl wire is just overdue for lube.
        winch_state(date(2026, 10, 30), W['portable'], es.NOT_IN_USE, notes='Unrigged; stowed in the hangar.')

    def calibration(self, day, cell, winch, wire, operator, notes):
        cal = Calibration(date=day, wire=wire, load_cell=cell, operator=operator, notes=notes,
                          weightofgear=self.rng.choice((2000, 2500, 3000)))
        cal.worksheet_calculation()
        cal.winch = winch  # the worksheet uses the wire's winch now; this one is then's
        cal.load_cell = cell
        cal.save()
        self.keep('calibrations', cal)
        swt = cal.safeworkingtension or 1000
        mv_per_lb = 20.0 / (cell.capacity or 10000)  # a 20 mV full-scale bridge
        for model, error in ((TensionVerification, 0.025), (TensionCalibration, 0.004),
                             (CalibrationVerification, 0.008)):
            for share in (0.10, 0.25, 0.50, 0.75, 0.97):
                applied = int(round(swt * share, -1))
                shown = int(applied * (1 + self.rng.uniform(-error, error)))
                model.objects.create(calibration=cal, appliedload=applied, loadcelltension=shown,
                                     loadcellrawmv=round(applied * mv_per_lb + self.rng.gauss(0, 0.01), 3))

    # -- Cruises and casts

    def cruises(self):
        made = []
        for number, start, end, name, chief, location, ports, region, sea in CRUISES:
            cruise = self.keep('cruises', Cruise.objects.create(
                number=number, startdate=start, enddate=end, name=name, chief_scientist=chief, location=location,
                start_port=ports[0], end_port=ports[1],
                winchnotes='Wire logs reviewed with the chief scientist at the end of the cruise.'))
            made.append((cruise, region, sea))
        return made

    def plan_casts(self, cruise, region, sea):
        """The cruise's deployments, in time order: (start, deployment type, depth, position)."""
        lat0, lon0, dlat, dlon, (dmin, dmax) = REGIONS[region]
        rng = self.rng
        work = []
        for kind, (lo, hi) in CRUISE_WORK[region].items():
            work += [kind] * rng.randint(lo, hi)
        if not self.winch_usable('portable', cruise.startdate):
            work = [k for k in work if DEPLOYMENT_TYPES[k][1] != 'portable']
        rng.shuffle(work)
        # Stations along a line across the region; a few deployments at each.
        first = datetime.combine(cruise.startdate + timedelta(days=1), time(8))
        last = datetime.combine(cruise.enddate - timedelta(days=1), time(6))
        span = (last - first).total_seconds()
        stations = max(6, len(work) // 2)
        times = sorted(rng.uniform(0, span) for _ in work)
        plan = []
        for i, (kind, t) in enumerate(zip(work, times)):
            station = min(stations - 1, int(i * stations / len(work)))
            f = station / max(1, stations - 1)
            lat = lat0 - dlat / 2 + dlat * f + rng.gauss(0, 0.02)
            lon = lon0 - dlon / 2 + dlon * f + rng.gauss(0, 0.05)
            # Deeper along the line where the region spans shelf to basin
            depth = dmin + (dmax - dmin) * (f ** 1.5 if dmax > 1000 else rng.random())
            plan.append([first + timedelta(seconds=int(t)), kind, depth, (lat, lon), station + 1])
        # Space them out: one wire in the water at a time, whichever winch it's on ("two wires
        # in the water is a knot"), so a deployment waits for the one before to be on deck.
        # casts() holds them to it with each cast's real end; this keeps the plan close.
        busy_until = None
        for item in plan:
            if busy_until and item[0] < busy_until:
                item[0] = busy_until + timedelta(minutes=rng.randint(20, 90))
            hours = item[2] / 25 / 60 + 1 + (5 if item[1] == 'Camera Tow' else 0)
            busy_until = item[0] + timedelta(hours=hours)
        return [p for p in plan if p[0].date() <= cruise.enddate]

    def winch_usable(self, key, day):
        return self.winch[key].state_on(day).code == es.IN_USE

    def casts(self, conn):
        total = 0
        for cruise, region, sea in self.cruises():
            count = 0
            self.numbers = {}  # cast ID numbers so far this cruise, by code
            plan = self.plan_casts(cruise, region, sea)
            kink = None
            if cruise.number == 'SKQ202511S':  # the hydro wire's kink: the last CTD before the cutback
                kink = max((i for i, p in enumerate(plan) if p[1] == 'CTD Cast' and p[0] < datetime(2025, 8, 4)),
                           key=lambda i: plan[i][0])
                plan[kink][2] = max(plan[kink][2], 1400)
            on_deck = None  # when the last cast's package was back on deck
            for i, (start, kind, depth, position, station) in enumerate(plan):
                if on_deck and start < on_deck:
                    start = on_deck + timedelta(minutes=self.rng.randint(20, 60))
                if start.date() > cruise.enddate:
                    break
                key = DEPLOYMENT_TYPES[kind][1]
                if not self.winch_usable(key, start.date()):
                    continue
                readings, on_deck = self.cast(conn, cruise, kind, key, start, depth, position, station, sea,
                                              i == kink)
                total += readings
                count += 1
            conn.commit()
            self.out(f'  {cruise.number}: {count} casts')
        return total

    def cast(self, conn, cruise, kind, key, start, depth, position, station, sea, kinked=False):
        rng = self.rng
        winch = self.winch[key]
        wire = winch.wire_on(start.date())
        legs, events = profile(kind, depth, rng)
        pre = rng.randint(90, 240)  # on deck before the package goes over
        post = rng.randint(60, 200)
        snatch_lbs = 0
        if kind.startswith('CTD') and rng.random() < 0.08 * sea:
            snatch_lbs = rng.randint(900, 1600)  # a heavy-seas snatch near the surface on recovery
        if kinked:
            snatch_lbs = 2600
        readings = list(readings_for(legs, events, PACKAGES[kind], wire, sea, pre, post, start, rng,
                                     snatch_lbs, kind))
        cursor = conn.cursor()
        cursor.executemany(
            'INSERT INTO winch_data (winch_id, date_time, payout, speed, tension, received_at) '
            'VALUES (%s, %s, %s, %s, %s, %s)',
            [(winch.pk, t.replace(microsecond=0), p, s, tn, t + timedelta(milliseconds=rng.randint(20, 90)))
             for t, p, s, tn in readings])
        conn.commit()

        end = readings[-1][0] + timedelta(seconds=1)
        operators = [o for n, o in self.operators.items()
                     if dict(OPERATORS)[n] or start.date() < LEFT_SHIP]
        starter = rng.choice(operators)
        ender = starter if rng.random() < 0.6 else rng.choice(operators)
        automatic = key == 'hydro' and start.date() >= date(2026, 6, 1) and rng.random() < 0.35
        notes = f'Station {station}'
        flag = False
        if kinked:
            flag = True
            notes += ('. Snatch on recovery in a swell put a kink in the wire near the termination. '
                      'Package recovered; wire cut back 310 m')
        elif snatch_lbs > 1300:
            flag = True
            notes += '. Snatch load on recovery: wire inspected at the block; no damage found'
        elif kind == 'Gravity Core' and rng.random() < 0.3:
            notes += '. Hard pull-out; core barrel bent'
        elif kind == 'Van Veen Grab' and rng.random() < 0.15:
            notes += '. Grab came up empty; redeployed'
        code = CAST_ID_CODES.get(kind)
        cast_id = ''
        if code:
            self.numbers[code] = self.numbers.get(code, 0) + 1
            cast_id = f'{cruise.number}_{code}{self.numbers[code]:03d}_{start:%m%d}'
        cast = Cast(cast_id=cast_id, winch=winch, wire=wire, deploymenttype=self.deployment[kind],
                    startdate=start, enddate=end,
                    startoperator=self.wench if automatic else starter,
                    endoperator=self.wench if automatic else ender,
                    notes=notes, flagforreview=flag, wirerinse=(kind != 'Bongo Net' and rng.random() < 0.7))
        lat, lon = position
        cast.start_latitude, cast.start_longitude = round(lat, 5), round(lon, 5)
        drift = (end - start).total_seconds() / 3600 * 0.01
        cast.end_latitude = round(lat + rng.uniform(-drift, drift), 5)
        cast.end_longitude = round(lon + rng.uniform(-drift, drift) * 2.5, 5)
        cast.peak_latitude = round((lat + cast.end_latitude) / 2, 5)
        cast.peak_longitude = round((lon + cast.end_longitude) / 2, 5)
        if automatic and not (cruise.number == CRUISES[-1][0] and rng.random() < 0.4):
            # Started and ended by Winch Wench, the operators filled in afterwards
            cast.startoperator, cast.endoperator = starter, ender
        elif automatic:
            cast.deploymenttype = None  # from the last cruise: still to be filled in
        cast.save()
        self.keep('casts', cast)
        # As end of cast does
        cast.get_active_wire()
        cast.endcastcal()
        cast.get_cast_duration()
        cast.get_active_length()
        cast.get_active_safeworkingtension()
        cast.get_active_factorofsafety()
        cast.save()
        return len(readings), end


# -- Readings

def profile(kind, depth, rng):
    """The deployment's payout over time: legs of (seconds, payout at the end), from 0 m, and
    events (seconds into it, name)."""
    legs, events = [], []
    t, p = 0.0, 0.0

    def to(target, speed):
        nonlocal t, p
        if target != p:
            t += abs(target - p) / speed * 60
            p = target
            legs.append((t, p))

    def hold(seconds):
        nonlocal t
        t += seconds
        legs.append((t, p))

    if kind in ('CTD Cast', 'CTD Tow-Yo'):
        bottom = max(10, depth - rng.uniform(8, 15))
        to(2, 15); hold(20)            # over the side
        to(10, 20); hold(180)          # soak at 10 m
        to(3, 20); hold(10)
        if kind == 'CTD Cast':
            to(min(100, bottom), 30)
            to(bottom, 60 if bottom > 300 else 40)
            hold(60)
            bottles = rng.randint(6, 12)
            for i in range(bottles):
                stop = bottom * (1 - (i + 1) / (bottles + 1)) ** 1.6
                to(max(5, stop), 60 if bottom > 300 else 40)
                hold(rng.randint(40, 75))
            events.append(('recovery', t))
        else:
            bottom = min(bottom, rng.uniform(300, 700))  # yo-ing through the upper water column
            to(bottom, 45)
            for _ in range(rng.randint(4, 6)):
                to(bottom * rng.uniform(0.25, 0.4), 40)
                to(bottom * rng.uniform(0.9, 1.0), 40)
            events.append(('recovery', t))
        to(0, 30)
    elif kind in ('Multicore', 'Gravity Core', 'Van Veen Grab'):
        bottom = depth
        fast = 60 if depth > 200 else 30
        to(2, 15); hold(15)
        to(max(2, bottom - 50), fast)
        hold(30)                        # settle above the bottom
        to(bottom + 3, 15 if kind == 'Multicore' else 30 if kind == 'Van Veen Grab' else 50)
        events.append(('bottom', t))
        hold(rng.randint(60, 150) if kind == 'Multicore' else rng.randint(15, 40))
        events.append(('pullout', t))
        to(bottom - 10, 8)
        to(0, fast)
    elif kind == 'Camera Tow':
        bottom = depth - rng.uniform(20, 60)
        to(2, 10); hold(30)
        to(bottom, 30)
        tow_end = t + rng.uniform(3, 5) * 3600
        events.append(('tow', t))
        while t < tow_end:
            to(max(50, bottom + rng.uniform(-80, 80)), 10)
            hold(rng.uniform(300, 900))
        events.append(('towed', t))
        to(0, 30)
    elif kind == 'Bongo Net':
        to(min(200, depth - 10), 45)
        hold(30)
        events.append(('tow', 0))
        to(0, 20)
    return legs, events


def readings_for(legs, events, package, wire, sea, pre, post, start, rng, snatch_lbs, kind):
    """(time, payout m, speed m/min, tension lbs) at 1 Hz from pre seconds on deck to post after."""
    air, in_water, drag = package
    per_m = (wire.wirerope.weightperfoot or 0.2) * 3.2808 * WATER if wire and wire.wirerope else 0.5
    event_at = dict(events)
    duration = legs[-1][0]
    heave_amp = (60 + 260 * sea) * (air / 2300) ** 0.5
    heave_period = rng.uniform(7.5, 10.5)
    phase = rng.uniform(0, 2 * math.pi)
    pullout = {'Multicore': 1.3, 'Gravity Core': 1.6, 'Van Veen Grab': 2.0}.get(kind, 0) * in_water
    snatch_at = None
    if snatch_lbs and 'recovery' in event_at:
        snatch_at = event_at['recovery'] + rng.uniform(0.6, 0.9) * (duration - event_at['recovery'])
    leg = 0
    last_payout = 0.0
    total = pre + int(duration) + post
    for second in range(total):
        t = second - pre
        if t < 0 or t > duration:
            payout = 0.0
        else:
            while leg < len(legs) - 1 and legs[leg][0] < t:
                leg += 1
            t0, p0 = legs[leg - 1] if leg else (0.0, 0.0)
            t1, p1 = legs[leg]
            payout = p1 if t1 <= t0 else p0 + (p1 - p0) * (t - t0) / (t1 - t0)
        speed = (payout - last_payout) * 60
        last_payout = payout
        if payout < 0.5 and (t < 0 or t > duration):
            tension = rng.gauss(15, 6)                    # on deck, slack
        elif payout < 2:
            tension = air + rng.gauss(0, 20)               # lifted, in the air
        else:
            tension = in_water + per_m * payout
            tension += drag * -speed                       # more hauling, less lowering
            depth_factor = min(1.0, payout / 40)
            tension += heave_amp * depth_factor * (math.sin(2 * math.pi * t / heave_period + phase)
                                                   + 0.35 * math.sin(2 * math.pi * t / 3.6))
            if kind == 'Camera Tow' and event_at.get('tow', 1e9) <= t <= event_at.get('towed', -1):
                tension += 1800 + 400 * math.sin(t / 700)  # towing at 1.5 kn
            if 'pullout' in event_at:
                since = t - event_at['pullout']
                if 0 <= since < 60:
                    tension += pullout * math.exp(-((since - 20) / 12) ** 2)
                elif 'bottom' in event_at and event_at['bottom'] <= t < event_at['pullout']:
                    tension = per_m * payout + 150         # the package sitting on the bottom
            if snatch_at is not None and 0 <= t - snatch_at < 3:
                tension += snatch_lbs * math.sin(math.pi * (t - snatch_at) / 3)
        tension = max(0.0, tension + rng.gauss(0, 8))
        yield (start + timedelta(seconds=second), round(payout, 1), round(speed, 1), round(tension))


class Command(BaseCommand):
    help = 'Fill WireLog with a believable two years of equipment, cruises and casts (see the module docstring).'

    def add_arguments(self, parser):
        parser.add_argument('--clean', action='store_true', help='Delete everything seed_demo made')
        parser.add_argument('--seed', type=int, default=2026, help='Random seed (default 2026)')

    def handle(self, *args, **opts):
        if opts['clean']:
            return self.clean()
        if load_records():
            raise CommandError(f'Already seeded ({RECORDS.name}): run with --clean first.')
        seeder = Seeder(self.stdout.write, random.Random(opts['seed']))
        conn = mysql.connector.connect(**settings.WINCH_DATA_DB)
        try:
            with transaction.atomic():
                self.stdout.write('Equipment and its history...')
                seeder.build()
                RECORDS.write_text(json.dumps(seeder.records))  # so a failure below can be cleaned
                self.stdout.write('Cruises and casts...')
                readings = seeder.casts(conn)
                # Dev Raman left the ship
                WinchOperator.objects.filter(name='Dev Raman', pk__in=seeder.records.get('operators', [])) \
                    .update(status=False)
        except Exception:
            # Django's records rolled back; take out the readings already written.
            winches = seeder.records.get('winches', [])
            if winches:
                self.delete_readings(conn, winches)
            RECORDS.unlink(missing_ok=True)
            raise
        finally:
            conn.close()
        RECORDS.write_text(json.dumps(seeder.records, indent=1))
        self.stdout.write(self.style.SUCCESS(
            f"Seeded {len(seeder.records.get('casts', []))} casts on {len(seeder.records['cruises'])} cruises, "
            f'{readings:,} readings. Undo with --clean.'))

    def delete_readings(self, conn, winches):
        cursor = conn.cursor()
        cursor.execute(f"DELETE FROM winch_data WHERE winch_id IN ({', '.join(['%s'] * len(winches))})", winches)
        conn.commit()
        return cursor.rowcount

    def clean(self):
        records = load_records()
        if not records:
            self.stdout.write('Nothing to clean: seed_demo has made nothing.')
            return
        with transaction.atomic():
            for kind, model in KINDS:
                pks = records.get(kind, [])
                if not pks:
                    continue
                if model is Calibration:
                    for points in (TensionVerification, TensionCalibration, CalibrationVerification):
                        points.objects.filter(calibration__in=pks).delete()
                found = model.objects.filter(pk__in=pks)
                if model is Cast:  # and the casts made on the seeded winches since
                    found = Cast.objects.filter(Q(pk__in=pks) | Q(winch__in=records.get('winches', [])))
                count = found.delete()[0]
                self.stdout.write(f'Deleted {count} {kind.replace("_", " ")}.')
        if records.get('winches'):
            conn = mysql.connector.connect(**settings.WINCH_DATA_DB)
            try:
                count = self.delete_readings(conn, records['winches'])
            finally:
                conn.close()
            self.stdout.write(f'Deleted {count:,} readings from MySQL.')
        RECORDS.unlink(missing_ok=True)
