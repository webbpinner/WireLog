"""Records that break the rule that a tension member is used only while installed on a winch,
one at a time (Maintenance › Record checks). The forms keep new records to it; these are
older ones, or ones a check had to let through (Winch Wench's, an edit that left a cast's
winch and start alone). Nothing here changes a record: each is fixed by hand.
"""

from dataclasses import dataclass

from wwdb import equipment_state
from wwdb.models import Cast, LoadCell, LoadCellMove, Sheave, SheaveMove, Winch, Wire, WireLocation


@dataclass
class CastProblem:
    cast: Cast
    problem: str


@dataclass
class Overlap:
    winch: object
    date: object  # the first day of it
    wires: list


def cast_problems():
    """Casts with no tension member, or one other than the one on their winch on their
    start date. Newest first."""
    on = {}  # (winch id, day) -> the tension member on it then

    def wire_on(winch, day):
        key = (winch.pk, day)
        if key not in on:
            on[key] = winch.wire_on(day)
        return on[key]

    problems = []
    casts = (Cast.objects.filter(startdate__isnull=False)
             .select_related('winch', 'wire').order_by('-startdate'))
    for cast in casts:
        if cast.winch is None:
            if cast.wire is None:
                problems.append(CastProblem(cast, 'No winch and no tension member.'))
            continue
        day = cast.startdate.date()
        installed = wire_on(cast.winch, day)
        if cast.wire is None and installed is None:
            problems.append(CastProblem(cast, f'No tension member: none was on {cast.winch} on {day}.'))
        elif cast.wire is None:
            problems.append(CastProblem(cast, f'No tension member, but {installed} was on {cast.winch} on {day}.'))
        elif installed is None:
            problems.append(CastProblem(cast, f'{cast.wire} was not on {cast.winch} on {day}: no tension member was.'))
        elif installed != cast.wire:
            problems.append(CastProblem(cast, f'Credited to {cast.wire}, but {installed} was on {cast.winch} on {day}.'))
    return problems


def winch_overlaps():
    """Winches with more than one tension member on them at once: the first day of each
    stretch, by winch."""
    moves = list(WireLocation.objects.filter(wireid__isnull=False)
                 .select_related('winch', 'wireid').order_by('date', 'id'))
    winches = {m.winch for m in moves if m.winch_id}
    overlaps = []
    for winch in sorted(winches, key=str):
        wires = {m.wireid for m in moves if m.winch_id == winch.pk}
        if len(wires) < 2:
            continue
        days = sorted({m.date for m in moves if m.date and m.wireid in wires})
        was = set()
        for day in days:
            here = {w for w in wires
                    if (move := WireLocation.previous_for(w, day)) is not None and move.winch_id == winch.pk}
            if len(here) > 1 and here != was:
                overlaps.append(Overlap(winch, day, sorted(here, key=str)))
            was = here if len(here) > 1 else set()
    return overlaps


@dataclass
class SheaveClash:
    winch: object
    date: object  # the first day of it
    position: int
    sheaves: list


def sheave_clashes():
    """Positions in a winch's sheave train holding more than one sheave at once (a sheave
    can't be on two winches: its moves give it one place at a time)."""
    moves = list(SheaveMove.objects.filter(winch__isnull=False).select_related('winch'))
    days = sorted({m.date for m in SheaveMove.objects.exclude(date=None)}) or [None]
    clashes = []
    for winch in sorted({m.winch for m in moves}, key=str):
        was = set()
        for day in days:
            by_position = {}
            for sheave in winch.sheave_train(day):
                by_position.setdefault(sheave.position, []).append(sheave)
            now = {(p, tuple(s.pk for s in group)) for p, group in by_position.items() if len(group) > 1}
            for position, group in sorted(by_position.items()):
                if len(group) > 1 and (position, tuple(s.pk for s in group)) not in was:
                    clashes.append(SheaveClash(winch, day, position, group))
            was = now
    return clashes


@dataclass
class LoadCellOverlap:
    winch: object
    date: object  # the first day of it
    load_cells: list


def load_cell_overlaps():
    """Winches measured by more than one load cell at once (#26): from installs, or an
    instrumented sheave moved onto a winch with its own load cell."""
    days = sorted({m.date for m in LoadCellMove.objects.exclude(date=None)}
                  | {m.date for m in SheaveMove.objects.exclude(date=None)})
    overlaps = []
    for winch in Winch.objects.order_by('name'):
        was = ()
        for day in days or [None]:  # no dates: just now
            cells = tuple(sorted(winch.load_cells_on(day), key=lambda c: c.pk))
            if len(cells) > 1 and cells != was:
                overlaps.append(LoadCellOverlap(winch, day, list(cells)))
            was = cells if len(cells) > 1 else ()
    return overlaps


def casts_without_load_cell():
    """Casts on a winch no load cell measured on their start date (#26). Newest first."""
    measured = {}
    found = []
    for cast in Cast.objects.filter(startdate__isnull=False, winch__isnull=False).select_related('winch') \
            .order_by('-startdate'):
        key = (cast.winch_id, cast.startdate.date())
        if key not in measured:
            measured[key] = cast.winch.load_cell_on(key[1]) is not None
        if not measured[key]:
            found.append(cast)
    return found


def casts_on_winches_not_in_use():
    """Casts on a winch that wasn't in use on their start date (equipment_state): ashore, out
    for service, or not in use, e.g. a portable winch still sending data. Newest first, each
    with .winch_state."""
    states = {}
    found = []
    for cast in Cast.objects.filter(startdate__isnull=False, winch__isnull=False).select_related('winch') \
            .order_by('-startdate'):
        key = (cast.winch_id, cast.startdate.date())
        if key not in states:
            states[key] = cast.winch.state_on(key[1])
        if states[key].code != equipment_state.IN_USE:
            cast.winch_state = states[key]
            found.append(cast)
    return found


def overdue_from_service():
    """Equipment out for service past the date it was expected back: (the equipment, its page's
    URL name, its State), the longest overdue first."""
    found = []
    for model, page in ((Winch, 'winchdetail'), (Wire, 'wiredetail'), (Sheave, 'sheavedetail'),
                        (LoadCell, 'loadcelldetail')):
        for item in model.objects.all():
            state = item.state
            if state.overdue and state.holder is None:
                found.append((item, page, state))
    return sorted(found, key=lambda entry: entry[2].expected_return)
