"""Every cast and maintenance report's figures, worked out once.

The report pages, and their CSV, PDF and zip files (report_files.py),
all read from here, so they can't disagree:

- cast_table / filter_casts: the Casts page and its table download;
- unols_report: the UNOLS tension member wire log for one tension member;
- cruise_report: each winch's casts during a cruise;
- since_last_break_test: each active tension member's use since its last
  break test;
- maintenance_due: lubrication, break test and calibration due dates;
- safe_working_tensions: the posting.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, time as dt_time, timedelta

from django.db.models import Q
from django.urls import reverse

from .forms import CastFilterForm
from .models import (
    Breaktest, Calibration, Cast, MAINTENANCE_DUE_SOON_DAYS, LubricationDue, SiteSettings,
    Winch, Wire, add_months,
)

# How often a tension member is break tested and a winch's tension
# measurement calibrated, when RVSS Appendix A's table for the tension
# member can't be found (rvss_table): no cable type or factor of safety.
BREAK_TEST_INTERVAL_MONTHS = 12
CALIBRATION_INTERVAL_MONTHS = 12
DUE_SOON_DAYS = MAINTENANCE_DUE_SOON_DAYS


class ReportError(Exception):
    """A report that can't be made from the casts chosen; the message says why."""


def cast_queryset():
    return Cast.objects.select_related(
        'winch', 'wire', 'wire__wirerope', 'deploymenttype', 'startoperator', 'endoperator')


def filter_casts(data):
    """(form, casts) for the Casts page's filters in `data` (request.GET):
    every cast when there are none, newest first."""
    form = CastFilterForm(data)
    casts = cast_queryset()
    if form.is_valid():
        values = form.cleaned_data
        if values.get('cast_id', '').strip():
            casts = casts.filter(cast_id__icontains=values['cast_id'].strip())
        if values.get('deploymenttype'):
            casts = casts.filter(deploymenttype=values['deploymenttype'])
        if values.get('winch'):
            casts = casts.filter(winch=values['winch'])
        if values.get('startdate'):
            casts = casts.filter(startdate__gte=values['startdate'])
        if values.get('enddate'):
            # The whole end day counts; a cast still open counts by its start.
            day_after = datetime.combine(values['enddate'].date(), dt_time.min) + timedelta(days=1)
            casts = casts.filter(Q(enddate__lt=day_after)
                                 | Q(enddate__isnull=True, startdate__lt=day_after))
    return form, casts.order_by('-startdate', '-id')


def text(value):
    """A value as a report cell: '' for none, whole numbers without '.0'."""
    if value is None:
        return ''
    if isinstance(value, bool):
        return 'Yes' if value else 'No'
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, datetime):
        return value.strftime('%Y-%m-%d %H:%M:%S')
    return str(value)


# (heading, value) for each column of the Casts page's table.
CAST_TABLE_COLUMNS = [
    ('Start time', lambda c: c.startdate),
    ('Cast ID', lambda c: c.cast_id),
    ('Duration (min)', lambda c: c.duration),
    ('Winch', lambda c: c.winch),
    ('Tension member', lambda c: c.wire),
    ('Deployment type', lambda c: c.deploymenttype),
    ('Start operator', lambda c: c.startoperator),
    ('End operator', lambda c: c.endoperator),
    ('Max tension', lambda c: c.maxtension),
    ('Max payout', lambda c: c.maxpayout),
    ('Wire out at max tension', lambda c: c.payoutmaxtension),
    ('Meter mark at max tension', lambda c: c.metermaxtension),
    ('Time of max tension', lambda c: c.timemaxtension),
    ('Wet end', lambda c: c.wetendtag),
    ('Dry end', lambda c: c.dryendtag),
    ('Wire rinse', lambda c: c.wirerinse),
    ('Winch manufacturer', lambda c: c.winch.manufacturer if c.winch else None),
    ('Wire type', lambda c: c.wire.wirerope.name if c.wire and c.wire.wirerope else None),
    ('Wire length (m)', lambda c: c.wirelength),
    ('Factor of safety', lambda c: c.factorofsafety),
    ('Safe working tension (lbs)', lambda c: c.safeworkingtension),
    ('Wire in at max tension', lambda c: c.wire_in),
    ('Notes', lambda c: c.notes),
]

# The UNOLS tension member wire log's columns.
UNOLS_COLUMNS = [
    ('Start time', lambda c: c.startdate),
    ('Winch', lambda c: c.winch),
    ('Winch manufacturer', lambda c: c.winch.manufacturer if c.winch else None),
    ('Tension member', lambda c: c.wire),
    ('Deployment type', lambda c: c.deploymenttype),
    ('Max tension (lbs)', lambda c: c.maxtension),
    ('Max payout (m)', lambda c: c.maxpayout),
    ('Wire out at max tension (m)', lambda c: c.payoutmaxtension),
    ('Wire in at max tension (m)', lambda c: c.wire_in),
    ('Meter mark at max tension', lambda c: c.metermaxtension),
    ('Wire rinse', lambda c: c.wirerinse),
    ('Wire length (m)', lambda c: c.wirelength),
    ('Factor of safety', lambda c: c.factorofsafety),
    ('Safe working tension (lbs)', lambda c: c.safeworkingtension),
]

# The UNOLS tension member wire log's columns.
UNOLS_COLUMNS = [
    ('Start time', lambda c: c.startdate),
    ('Winch', lambda c: c.winch),
    ('Winch manufacturer', lambda c: c.winch.manufacturer if c.winch else None),
    ('Tension member', lambda c: c.wire),
    ('Deployment type', lambda c: c.deploymenttype),
    ('Max tension (lbs)', lambda c: c.maxtension),
    ('Max payout (m)', lambda c: c.maxpayout),
    ('Wire out at max tension (m)', lambda c: c.payoutmaxtension),
    ('Wire in at max tension (m)', lambda c: c.wire_in),
    ('Meter mark at max tension', lambda c: c.metermaxtension),
    ('Wire rinse', lambda c: c.wirerinse),
    ('Wire length (m)', lambda c: c.wirelength),
    ('Factor of safety', lambda c: c.factorofsafety),
    ('Safe working tension (lbs)', lambda c: c.safeworkingtension),
]

# The cruise report's cast columns.
CRUISE_COLUMNS = [
    ('Start time', lambda c: c.startdate),
    ('Cast ID', lambda c: c.cast_id),
    ('End time', lambda c: c.enddate),
    ('Winch', lambda c: c.active_winch),
    ('Tension member', lambda c: c.wire),
    ('Deployment type', lambda c: c.deploymenttype),
    ('Start operator', lambda c: c.startoperator),
    ('End operator', lambda c: c.endoperator),
    ('Max tension (lbs)', lambda c: c.maxtension),
    ('Max payout (m)', lambda c: c.maxpayout),
    ('Payout at max tension (m)', lambda c: c.payoutmaxtension),
    ('Meter mark at max tension', lambda c: c.metermaxtension),
    ('Time of max tension', lambda c: c.timemaxtension),
    ('Wet end tag', lambda c: c.wetendtag),
    ('Dry end tag', lambda c: c.dryendtag),
    ('Notes', lambda c: c.notes),
]

# The cruise PDF's table of positions, beside the track figure.
CRUISE_POSITION_COLUMNS = [
    ('Start time', lambda c: c.startdate),
    ('Winch', lambda c: c.active_winch),
    ('Start position', lambda c: c.start_position),
    ('End position', lambda c: c.end_position),
    ('Position at max tension', lambda c: c.peak_position),
]


def degrees(value):
    return None if value is None else round(value, 6)  # about 0.1 m


# The CSV has each position as decimal degrees, for other programs to read.
CRUISE_CSV_COLUMNS = CRUISE_COLUMNS[:-1] + [
    ('Start latitude', lambda c: degrees(c.start_latitude)),
    ('Start longitude', lambda c: degrees(c.start_longitude)),
    ('End latitude', lambda c: degrees(c.end_latitude)),
    ('End longitude', lambda c: degrees(c.end_longitude)),
    ('Latitude at max tension', lambda c: degrees(c.peak_latitude)),
    ('Longitude at max tension', lambda c: degrees(c.peak_longitude)),
] + CRUISE_COLUMNS[-1:]


def rows(casts, columns):
    """Each cast as a list of report cells for `columns`."""
    return [[text(value(cast)) for _, value in columns] for cast in casts]


def headings(columns):
    return [heading for heading, _ in columns]


def highest(values):
    values = [v for v in values if v is not None]
    return max(values) if values else None


def lowest(values):
    values = [v for v in values if v is not None]
    return min(values) if values else None


def deployment_counts(casts):
    """[(deployment type, casts)] in order of most casts."""
    counts = {}
    for cast in casts:
        name = str(cast.deploymenttype) if cast.deploymenttype else 'No deployment type'
        counts[name] = counts.get(name, 0) + 1
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))


# ---------------------------------------------------------------- UNOLS

@dataclass
class UnolsReport:
    wire: Wire
    casts: list
    first: date
    last: date
    vessel: str
    institution: str
    max_tension: object
    max_payout: object
    deployments: list

    @property
    def header(self):
        """The report's header lines, as (label, value)."""
        lines = [
            ('Dates', f'{self.first:%Y-%m-%d} through {self.last:%Y-%m-%d}'),
            ('Vessel', self.vessel),
            ('Institution', self.institution),
            ('Tension member', str(self.wire)),
            ('Number of casts', str(len(self.casts))),
            ('Max tension (lbs)', text(self.max_tension)),
            ('Max payout (m)', text(self.max_payout)),
        ]
        return lines

    @property
    def columns(self):
        return headings(UNOLS_COLUMNS)

    @property
    def rows(self):
        return rows(self.casts, UNOLS_COLUMNS)

    @property
    def filename(self):
        name = ''.join(ch if ch.isalnum() or ch in '-_' else '-' for ch in str(self.wire))
        return f'UNOLS-{name}-{self.first:%Y%m%d}-{self.last:%Y%m%d}'


def plural_casts(n):
    return f"{n} cast{'' if n == 1 else 's'}"


def unols_reports(casts):
    """A UNOLS report for each tension member the casts are on, the earliest first: the Casts
    page's download, whatever its filters (a UNOLS report covers one tension member). Raises
    ReportError with no casts, or when any has no tension member: it would be missing from
    every report."""
    casts = list(casts)
    if not casts:
        raise ReportError('No casts to report. Clear the filters and try again.')
    missing = sum(1 for cast in casts if cast.wire is None)
    if missing:
        them = 'it' if missing == 1 else 'them'
        raise ReportError(
            f"{plural_casts(missing)} here {'has' if missing == 1 else 'have'} no tension member, so a UNOLS "
            f'report would leave {them} out. Give {them} one (Maintenance › Record checks lists them), '
            'or narrow the filters.')
    by_wire = {}
    for cast in casts:
        by_wire.setdefault(cast.wire, []).append(cast)
    return sorted((unols_report(wire_casts) for wire_casts in by_wire.values()),
                  key=lambda report: (report.first, str(report.wire)))


def unols_report(casts):
    """The UNOLS tension member wire log for `casts`, which must all be on
    one tension member. Raises ReportError otherwise, or with no casts."""
    casts = sorted(casts, key=lambda c: (c.startdate or datetime.min, c.id))
    if not casts:
        raise ReportError('No casts to report. Clear the filters and try again.')
    wires = {cast.wire for cast in casts}
    if None in wires:
        raise ReportError(
            "Some of these casts have no tension member, so they can't go in a UNOLS report. "
            'Choose a tension member in the filters.')
    if len(wires) > 1:
        names = ', '.join(sorted(str(w) for w in wires))
        raise ReportError(
            f'These casts are on more than one tension member ({names}). '
            'Choose one in the filters: a UNOLS report covers one tension member.')
    dated = [c.startdate for c in casts if c.startdate]
    if not dated:
        raise ReportError('None of these casts has a start time.')
    site = SiteSettings.load()
    return UnolsReport(
        wire=wires.pop(), casts=casts,
        first=min(dated).date(), last=max(dated).date(),
        vessel=site.vessel_name, institution=site.institution,
        max_tension=highest(c.maxtension for c in casts),
        max_payout=highest(c.maxpayout for c in casts),
        deployments=deployment_counts(casts),
    )


# --------------------------------------------------------------- Cruise

@dataclass
class WinchSummary:
    name: str
    casts: list
    max_tension: object
    max_payout: object
    swt: object = None

    @property
    def cast_count(self):
        return len(self.casts)


@dataclass
class CruiseReport:
    cruise: object
    casts: list
    winches: list
    vessel: str
    institution: str

    @property
    def columns(self):
        return headings(CRUISE_COLUMNS)

    @property
    def rows(self):
        return rows(self.casts, CRUISE_COLUMNS)

    @property
    def header_facts(self):
        """The cruise's name, chief scientist, location and ports, those it has."""
        c = self.cruise
        ports = ' to '.join(p for p in (c.start_port, c.end_port) if p)
        return [(label, value) for label, value in (
            ('Name', c.name), ('Chief scientist', c.chief_scientist), ('Location', c.location),
            ('Ports', ports)) if value]

    @property
    def csv_columns(self):
        return headings(CRUISE_CSV_COLUMNS)

    @property
    def csv_rows(self):
        return rows(self.casts, CRUISE_CSV_COLUMNS)

    @property
    def position_columns(self):
        return headings(CRUISE_POSITION_COLUMNS)

    @property
    def position_rows(self):
        return rows(self.casts, CRUISE_POSITION_COLUMNS)

    @property
    def positioned(self):
        return sum(1 for c in self.casts if c.start_latitude is not None)

    @property
    def unols_reports(self):
        """A UNOLS report for each tension member used during the cruise."""
        by_wire = {}
        for cast in self.casts:
            if cast.wire is not None:
                by_wire.setdefault(cast.wire, []).append(cast)
        reports = []
        for casts in by_wire.values():
            try:
                reports.append(unols_report(casts))
            except ReportError:
                pass  # No start times: nothing to report.
        return reports

    @property
    def filename(self):
        number = ''.join(ch if ch.isalnum() or ch in '-_' else '-' for ch in str(self.cruise.number))
        return f'cruise_report_{number}'


def cruise_report(cruise):
    """The casts started from a cruise's first day through the whole of its
    last, oldest first, and each winch's count, max tension and payout."""
    casts = cast_queryset()
    if cruise.startdate:
        casts = casts.filter(startdate__gte=cruise.startdate)
    if cruise.enddate:
        casts = casts.filter(startdate__lt=cruise.enddate + timedelta(days=1))
    casts = list(casts.order_by('startdate', 'id'))
    by_winch = {}
    for cast in casts:
        by_winch.setdefault(cast.winch, []).append(cast)
    winches = []
    for winch, winch_casts in by_winch.items():
        wire = winch_casts[-1].wire
        swt = winch_casts[-1].safeworkingtension or (wire.safe_working_tension if wire else None)
        winches.append(WinchSummary(
            name=winch.name if winch else 'No winch', casts=winch_casts,
            max_tension=highest(c.maxtension for c in winch_casts),
            max_payout=highest(c.maxpayout for c in winch_casts),
            swt=swt))
    winches.sort(key=lambda w: w.name)
    site = SiteSettings.load()
    return CruiseReport(cruise=cruise, casts=casts, winches=winches,
                        vessel=site.vessel_name, institution=site.institution)


# --------------------------------------------------- Since last break test

@dataclass
class SinceBreakTest:
    wire: Wire
    winch: object
    test: object
    casts: list
    breaking_load: object
    factor_of_safety: object

    @property
    def since(self):
        return self.test.date if self.test else None

    @property
    def cast_count(self):
        return len(self.casts)

    @property
    def hours(self):
        """Hours in the water: the casts' durations added up."""
        minutes = sum(c.duration for c in self.casts if c.duration)
        return round(minutes / 60, 1)

    @property
    def deepest_payout(self):
        return highest(c.maxpayout for c in self.casts)

    @property
    def highest_tension(self):
        return highest(c.maxtension for c in self.casts)

    @property
    def lowest_factor_of_safety(self):
        """The breaking load over the highest tension since the test: how
        close the tension member came to breaking."""
        if not self.breaking_load or not self.highest_tension:
            return None
        return round(self.breaking_load / self.highest_tension, 2)

    @property
    def below_factor_of_safety(self):
        """Whether a cast went past the safe working tension."""
        return (self.lowest_factor_of_safety is not None and self.factor_of_safety
                and self.lowest_factor_of_safety < self.factor_of_safety)

    @property
    def url(self):
        return reverse('wiredetail', args=[self.wire.pk])

    @property
    def test_url(self):
        return reverse('breaktestdetail', args=[self.test.pk]) if self.test else ''


def since_last_break_test(wires=None):
    """Each active tension member's casts since its latest dated break
    test (all its casts if it has none), with the totals."""
    if wires is None:
        wires = Wire.objects.filter(Q(status=True) | Q(status__isnull=True)).select_related(
            'wirerope', 'factorofsafety').order_by('nsfid')
    summaries = []
    for wire in wires:
        test = wire.wire_break_test.filter(date__isnull=False).order_by('date', 'id').last()
        casts = cast_queryset().filter(wire=wire)
        if test:
            casts = casts.filter(startdate__gte=datetime.combine(test.date, dt_time.min))
        load = wire._breaking_load(test.testedbreakingload if test else wire.tested_breaking_load)
        summaries.append(SinceBreakTest(
            wire=wire, winch=wire.active_winch, test=test,
            casts=list(casts.order_by('startdate', 'id')), breaking_load=load,
            factor_of_safety=wire.factorofsafety.factorofsafety if wire.factorofsafety_id else None))
    return summaries


# ------------------------------------------------------- Maintenance due

@dataclass
class DueItem:
    kind: str
    subject: str
    url: str
    last: object
    due: object
    note: str = ''
    today: date = field(default_factory=date.today)
    last_url: str = ''  # the record last done (its page), if any

    @property
    def status_text(self):
        if self.status == 'overdue':
            return f'Overdue {self.days_overdue} day{"s" if self.days_overdue != 1 else ""}'
        if self.status == 'soon':
            return f'Due in {self.days_left} day{"s" if self.days_left != 1 else ""}'
        if self.status == 'unknown':
            return 'No date'
        return f'In {self.days_left} days'

    @property
    def days_left(self):
        return (self.due - self.today).days if self.due else None

    @property
    def days_overdue(self):
        return -self.days_left if self.days_left is not None and self.days_left < 0 else 0

    @property
    def status(self):
        """'overdue', 'soon', 'ok' or 'unknown' (no date to go by)."""
        if self.due is None:
            return 'unknown'
        if self.days_left < 0:
            return 'overdue'
        if self.days_left <= DUE_SOON_DAYS:
            return 'soon'
        return 'ok'

    @property
    def sort_key(self):
        order = {'overdue': 0, 'soon': 1, 'unknown': 2, 'ok': 3}[self.status]
        return (order, self.due or date.max, self.kind, self.subject)


def rvss_table(wire):
    """RVSS Appendix A's table (A.8.1 to A.8.5) for a tension member's kind and factor of
    safety, from winch-data-processing, or None."""
    if wire is None or not wire.wirerope_id or not wire.factorofsafety_id:
        return None
    from winch_data_processing import rvss
    from .rvss_checks import kind_of
    kind = kind_of(wire.wirerope)
    if kind is None:
        return None
    try:
        return rvss.table_for(kind, wire.factorofsafety.factorofsafety)
    except rvss.StandardError:
        return None


def interval(table, attribute, default):
    """(months or None, note) for one of a table's intervals: None when the table asks for no
    regular interval (e.g. tested before and after each planned use)."""
    if table is None:
        return default, f'Every {default} months (no RVSS table: needs a cable type and factor of safety)'
    months = getattr(table, attribute)
    if months is None:
        return None, f'{table.name}: no regular interval'
    return months, f'Every {months} months ({table.name})'


def wire_due_items(wire, today=None):
    """A tension member's lubrication and break test, each a DueItem."""
    today = today or date.today()
    url = reverse('wiredetail', args=[wire.pk])
    lube = LubricationDue(wire, today=today)
    test = wire.wire_break_test.filter(date__isnull=False).order_by('date', 'id').last()
    months, note = interval(rvss_table(wire), 'break_test_months', BREAK_TEST_INTERVAL_MONTHS)
    return [
        DueItem('Lubrication', str(wire), url, lube.last.date if lube.last else None, lube.due,
                note=f'Every {lube.interval} months' + ('' if lube.last else '; never lubricated, counted from when acquired'),
                today=today,
                last_url=reverse('lubricationdetail', args=[lube.last.pk]) if lube.last else ''),
        DueItem('Break test', str(wire), url, test.date if test else None,
                add_months(test.date, months) if test and months else None,
                note=note if test else 'No dated break test on record',
                today=today,
                last_url=reverse('breaktestdetail', args=[test.pk]) if test else ''),
    ]


def maintenance_due(today=None):
    """When each active tension member is next due for lubrication and a
    break test, and each active winch for a calibration: overdue first."""
    today = today or date.today()
    items = []
    wires = Wire.objects.filter(Q(status=True) | Q(status__isnull=True)).order_by('nsfid')
    for wire in wires:
        items += wire_due_items(wire, today)
    for winch in Winch.objects.filter(Q(status=True) | Q(status__isnull=True)).order_by('name'):
        # The calibration of the load cell measuring the winch now (#26)
        calibration = (winch.calibrations_on(today).filter(date__isnull=False)
                       .order_by('date', 'id').last())
        # The table of the tension member on the winch now sets the interval.
        months, note = interval(rvss_table(winch.active_wire), 'calibration_months',
                                CALIBRATION_INTERVAL_MONTHS)
        items.append(DueItem(
            'Calibration', str(winch), reverse('winchdetail', args=[winch.pk]),
            calibration.date if calibration else None,
            add_months(calibration.date, months) if calibration and months else None,
            note=note if calibration else 'No calibration on record',
            today=today,
            last_url=reverse('calibrationdetail', args=[calibration.pk]) if calibration else ''))
    return sorted(items, key=lambda item: item.sort_key)


# ---------------------------------------------------- Safe working tensions

@dataclass
class SafeWorkingTension:
    winch: str
    wire: str
    length: object
    factor_of_safety: object
    swt: object
    winch_url: str = ''
    wire_url: str = ''


def safe_working_tensions():
    """Each tension member on a winch now, by winch."""
    postings = []
    for wire in Wire.objects.select_related('factorofsafety', 'wirerope'):
        winch = wire.active_winch
        if winch is None:
            continue
        postings.append(SafeWorkingTension(
            winch=winch.name, wire=str(wire.nsfid or wire), length=wire.active_length,
            factor_of_safety=wire.factorofsafety.factorofsafety if wire.factorofsafety_id else None,
            swt=wire.safe_working_tension,
            winch_url=reverse('winchdetail', args=[winch.pk]), wire_url=reverse('wiredetail', args=[wire.pk])))
    return sorted(postings, key=lambda p: (p.winch or '', p.wire))
