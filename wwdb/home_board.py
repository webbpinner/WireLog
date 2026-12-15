"""The home page's board: what's going on, for anyone walking past (views.home, home_panels).

The home page is public and may run all day on a monitor in a common area, so the board says
in a line each what a tech would want to know: the cruise, the latest casts and anything
needing attention. The winches themselves change between cruises, not during one: the Equipment
pages have them, and a winch's live card shows when it's casting. The details stay on the pages it links to.

    cruise_panel()    the cruise on now (or the last and next), and its casts on each winch
    recent_casts()    this cruise's latest casts, or the latest of all between cruises
    attention()       what needs a tech: automatic casts to fill in, flagged casts, overdue
                      maintenance and service, record check problems, the logger
"""
from dataclasses import dataclass
from datetime import date, datetime

from django.core.cache import cache
from django.db.models import Count, Q
from django.urls import reverse

from wwdb.models import Cast, Cruise

RECENT_CASTS = 8
# The record checks read every cast (a few seconds on a big database): worked out this often.
RECORD_CHECKS_SECONDS = 300


def cruise_casts(cruise):
    """The cruise's casts: those started from its first day to the end of its last."""
    return Cast.objects.filter(startdate__date__gte=cruise.startdate, startdate__date__lte=cruise.enddate)


def current_cruise(today=None):
    today = today or date.today()
    return (Cruise.objects.filter(startdate__lte=today, enddate__gte=today)
            .order_by('-startdate', '-id').first())


@dataclass
class CruisePanel:
    cruise: object = None  # on now
    day: int = None  # of days
    days: int = None
    by_winch: list = None  # [(winch name, casts)], most first
    total: int = 0
    last: object = None  # between cruises: the one before
    next: object = None  # and the one after, if planned


def cruise_panel(today=None):
    today = today or date.today()
    panel = CruisePanel()
    cruise = current_cruise(today)
    if cruise is not None:
        panel.cruise = cruise
        panel.day = (today - cruise.startdate).days + 1
        panel.days = (cruise.enddate - cruise.startdate).days + 1
        counts = (cruise_casts(cruise).values('winch__name').annotate(n=Count('pk')).order_by('-n', 'winch__name'))
        panel.by_winch = [(row['winch__name'] or 'No winch', row['n']) for row in counts]
        panel.total = sum(n for _, n in panel.by_winch)
        return panel
    panel.last = (Cruise.objects.filter(enddate__lt=today).order_by('-enddate', '-id').first())
    panel.next = (Cruise.objects.filter(startdate__gt=today).order_by('startdate', 'id').first())
    return panel


def recent_casts(cruise=None):
    """The latest ended casts, newest first: the cruise's, when one is on."""
    casts = Cast.objects.filter(startdate__isnull=False, enddate__isnull=False)
    if cruise is not None:
        casts = casts.filter(pk__in=cruise_casts(cruise))
    return list(casts.select_related('winch', 'deploymenttype').order_by('-startdate')[:RECENT_CASTS])


@dataclass
class Attention:
    level: str  # 'danger' or 'warning'
    text: str
    url: str = ''


def plural(n, one, many=None):
    return f'{n} {one if n == 1 else (many or one + "s")}'


# The Record checks page's checks (record_checks.py): (function, one problem, several)
RECORD_CHECKS = [
    ('cast_problems', 'cast credited to the wrong tension member', 'casts credited to the wrong tension member'),
    ('winch_overlaps', 'winch with two tension members at once', 'winches with two tension members at once'),
    ('sheave_clashes', 'sheave in two places at once', 'sheaves in two places at once'),
    ('load_cell_overlaps', 'load cell in two places at once', 'load cells in two places at once'),
    ('casts_without_load_cell', 'cast with no load cell', 'casts with no load cell'),
    ('casts_on_winches_not_in_use', 'cast on a winch not in use', 'casts on winches not in use'),
]


def record_check_counts():
    """{check's function name: problems found}, worked out every RECORD_CHECKS_SECONDS."""
    counts = cache.get('home_board.record_checks')
    if counts is None:
        from wwdb import record_checks as checks
        counts = {name: len(getattr(checks, name)()) for name, _, _ in RECORD_CHECKS}
        cache.set('home_board.record_checks', counts, RECORD_CHECKS_SECONDS)
    return counts


def attention(cruise=None, inactive_services=(), logger_running=True, today=None):
    """What needs a tech, worst first."""
    from wwdb import record_checks as checks
    from wwdb import reports
    today = today or date.today()
    items = []
    if inactive_services:
        items.append(Attention('danger', 'Not running: ' + ', '.join(inactive_services),
                               reverse('servicestatus')))
    elif not logger_running:
        items.append(Attention('danger', "The logger isn't running: no readings are being logged",
                               reverse('logging_status')))

    incomplete = [cast for cast in Cast.objects.filter(
        Q(startoperator__is_automatic=True) | Q(endoperator__is_automatic=True))
        .select_related('startoperator', 'endoperator', 'deploymenttype') if not cast.is_open and cast.missing_details]
    if incomplete:
        items.append(Attention('warning', f'{plural(len(incomplete), "automatic cast")} '
                               'to fill in (cast ID, operators or deployment type)', reverse('castreport')))
    if cruise is not None:
        flagged = cruise_casts(cruise).filter(flagforreview=True).count()
        if flagged:
            items.append(Attention('warning', f'{plural(flagged, "cast")} flagged for review this cruise',
                                   reverse('castreport')))

    for item in reports.maintenance_due(today):
        if item.status == 'overdue':
            items.append(Attention('danger', f'{item.kind} overdue: {item.subject}, '
                                   f'{plural(item.days_overdue, "day")}', item.url))
        elif item.status == 'soon':
            items.append(Attention('warning', f'{item.kind} due: {item.subject}, '
                                   f'in {plural(item.days_left, "day")}', item.url))

    for equipment, page, state in checks.overdue_from_service():
        days = (today - state.expected_return).days
        items.append(Attention('danger', f'{equipment} is {plural(days, "day")} past its expected return '
                               'from service', reverse(page, args=[equipment.pk])))

    counts = record_check_counts()
    for name, one, many in RECORD_CHECKS:
        count = counts.get(name)
        if count:
            items.append(Attention('warning', f'Record checks: {plural(count, one, many)}', reverse('record_checks')))

    return sorted(items, key=lambda item: item.level != 'danger')


def board(inactive_services=(), logger_running=True):
    """Everything the home page's panels show."""
    panel = cruise_panel()
    return {
        'cruise_panel': panel,
        'recent_casts': recent_casts(panel.cruise),
        'attention': attention(panel.cruise, inactive_services, logger_running),
        'board_time': datetime.now(),
    }
