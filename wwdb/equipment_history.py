"""Equipment histories are added to at the end.

Tension members, sheaves and load cells each have a history of moves (WireLocation,
SheaveMove, LoadCellMove): where each one was from each date on. Casts, calibrations, the
measuring load cell and the RVSS D/d checks are all worked out from those dates, so a move
slipped into the middle of a history, an old move edited to say something else, or a move
deleted from the middle quietly changes what earlier records and reports mean.

So:

- A new move is dated on or after the latest move of everything it touches: the equipment,
  the winch (or sheave) it goes to, the one it comes from, and any equipment it moves out of
  the way. Same-day moves count in the order entered, so today is always allowed.
- An existing move's equipment and destination can't be changed. Its date can, between the
  moves either side of it in those histories, so the order stays the same.
- Only the latest move in those histories can be undone (deleted). Undo, then record again,
  to correct an earlier one.

A history is a (name, queryset of moves) pair: the name is for messages, e.g. "CTD Winch".
Moves with no date count as the earliest ("before records began").
"""

import hashlib
from datetime import date

from django.core.exceptions import ValidationError


def order_key(move):
    """Where a move falls in a history: by date (none first), then the order entered."""
    return (move.date or date.min, move.pk or 0)


def latest_date(histories, exclude=None):
    """The latest date of any move in the histories (except `exclude`), and the history
    it's in: (date, name), or (None, None) if none is dated."""
    found = (None, None)
    for name, moves in histories:
        if exclude is not None and exclude.pk:
            moves = moves.exclude(pk=exclude.pk)
        move = moves.exclude(date=None).order_by('-date').first()
        if move is not None and (found[0] is None or move.date > found[0]):
            found = (move.date, name)
    return found


def require_at_end(when, histories):
    """Refuse a new move dated `when` if any of the histories has a move after that date."""
    latest, name = latest_date(histories)
    if when is not None and latest is not None and latest > when:
        raise ValidationError(
            f'{name} has a move recorded on {latest:%Y-%m-%d}, after this date. Record this move '
            f'on or after {latest:%Y-%m-%d}: to record an earlier one, undo the later moves first.',
            code='not_at_end')


def date_bounds(move, histories):
    """The dates an existing move can be given without changing its place in the histories:
    (earliest, latest), either None for no limit."""
    earliest, latest = None, None
    here = order_key(move)
    for _name, moves in histories:
        for other in moves.exclude(pk=move.pk).exclude(date=None):
            if order_key(other) < here:
                earliest = other.date if earliest is None else max(earliest, other.date)
            else:
                latest = other.date if latest is None else min(latest, other.date)
    return earliest, latest


def require_within(move, when, histories):
    """Refuse an existing move's new date `when` if it would change the move's place."""
    earliest, latest = date_bounds(move, histories)
    if when is None:
        if earliest is not None:
            raise ValidationError(f'Give a date: there are moves before this one, the latest on '
                                  f'{earliest:%Y-%m-%d}.', code='out_of_order')
        return
    if earliest is not None and when < earliest:
        raise ValidationError(f'A move before this one is dated {earliest:%Y-%m-%d}: this one can\'t be '
                              f'earlier. To change the order, undo the moves after it and record them again.',
                              code='out_of_order')
    if latest is not None and when > latest:
        raise ValidationError(f'A move after this one is dated {latest:%Y-%m-%d}: this one can\'t be '
                              f'later. To change the order, undo the moves after it and record them again.',
                              code='out_of_order')


def previous_in(moves, move):
    """The move before `move` in its equipment's history `moves`, or None."""
    before = [other for other in moves if other.pk != move.pk and order_key(other) < order_key(move)]
    return max(before, key=order_key) if before else None


def undo_refusal(move, histories):
    """Why `move` can't be undone, or '' if it can (it's the latest everywhere it counts)."""
    for name, moves in histories:
        here = order_key(move)
        if any(order_key(other) > here for other in moves.exclude(pk=move.pk)):
            return (f'Only the latest move can be undone, and {name} has a move recorded after this one. '
                    'Undo that one first.')
    return ''


def confirmation_token(lines):
    """A token for a list of moves described to the user: a confirmation counts only for the
    moves it was given for."""
    return hashlib.sha256('\n'.join(lines).encode()).hexdigest()[:16]
