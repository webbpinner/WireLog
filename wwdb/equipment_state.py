"""Equipment states: what state a winch, tension member, sheave or load cell is in.

Every piece of equipment is in one of five states:

  In use           rigged and part of the ship's system
  Not in use       aboard and usable, not rigged
  Shore-side       usable, ashore
  Out for service  with a vendor or cal lab; who sent it, and when it's expected back
  Retired          permanently out of service: its records are kept

A state is recorded by a dated move, like the moves that put equipment somewhere
(equipment_history: only ever added at the end). Equipment held by other equipment has
no state of its own: it takes its holder's. A tension member or sheave on a winch, or a
load cell in a winch, is in whatever state the winch is in; a load cell in a sheave, in
the sheave's. So a portable winch going ashore takes its tension member, sheaves and load
cell with it, with one move. Off a holder, the move gives the state.

A tension member is always on a drum: a winch's, or a storage drum (not tracked). Only
retiring it takes it off a drum.

A winch with no state moves is in use, as winches were before states were kept. A sheave
or load cell with no moves is not in use. The equipment's Active flag (`status`) is kept
in step with its moves (sync_status): Active means not retired, so the dropdowns that offer
only active equipment offer everything not retired.
"""
from dataclasses import dataclass
from datetime import date as date_type

from django.db import models

IN_USE = 'in_use'
NOT_IN_USE = 'not_in_use'
SHORE_SIDE = 'shore_side'
OUT_FOR_SERVICE = 'out_for_service'
RETIRED = 'retired'

STATE_CHOICES = [
    (IN_USE, 'In use'),
    (NOT_IN_USE, 'Not in use'),
    (SHORE_SIDE, 'Shore-side'),
    (OUT_FOR_SERVICE, 'Out for service'),
    (RETIRED, 'Retired'),
]
LABELS = dict(STATE_CHOICES)

# Where equipment off its holder can be, in a form: everything but in use and retired
# (retiring has its own button)
UNHELD_CHOICES = [
    (NOT_IN_USE, 'Not in use (aboard)'),
    (SHORE_SIDE, 'Shore-side'),
    (OUT_FOR_SERVICE, 'Out for service'),
]

BADGES = {
    IN_USE: 'badge-success',
    NOT_IN_USE: 'badge-secondary',
    SHORE_SIDE: 'badge-info',
    OUT_FOR_SERVICE: 'badge-warning',
    RETIRED: 'badge-dark',
}


def unheld_place(state, prefix=''):
    """In words, where a move off any holder put the equipment: its state, after `prefix`
    (a tension member's 'Storage drum, ')."""
    if state == RETIRED:
        return 'Retired'
    words = {NOT_IN_USE: 'aboard, not in use', SHORE_SIDE: 'shore-side',
             OUT_FOR_SERVICE: 'out for service'}.get(state, 'aboard, not in use')
    text = f'{prefix}{words}'
    return text[0].upper() + text[1:]


class StateFields(models.Model):
    """The fields of a move giving a state: the state, and when it's out for service, who
    sent it and when it's expected back."""
    state = models.CharField(max_length=20, blank=True, default='', choices=STATE_CHOICES,
                             verbose_name='State')
    sent_by = models.TextField(blank=True, default='', verbose_name='Sent by',
                               help_text='Who sent it out for service.')
    expected_return = models.DateField(blank=True, null=True, verbose_name='Expected back')

    class Meta:
        abstract = True

    @property
    def service_details(self):
        """Who sent it out for service and when it's due back, in words, or ''."""
        if self.state != OUT_FOR_SERVICE:
            return ''
        parts = [f'sent by {self.sent_by}'] if self.sent_by else []
        if self.expected_return:
            parts.append(f'expected back {self.expected_return:%Y-%m-%d}')
        return ', '.join(parts)


@dataclass
class State:
    """A piece of equipment's state on a date: `code` (IN_USE ...), the move that gives it
    (its own, or its holder's), and the holder it's on or in, if any (a winch or sheave)."""
    code: str
    move: object = None
    holder: object = None

    def held_by(self, holder):
        """This state (a holder's), as the state of equipment on or in `holder`."""
        return State(self.code, self.move, holder)

    @property
    def label(self):
        return LABELS[self.code]

    @property
    def badge(self):
        return BADGES[self.code]

    @property
    def is_retired(self):
        return self.code == RETIRED

    @property
    def expected_return(self):
        return getattr(self.move, 'expected_return', None) if self.code == OUT_FOR_SERVICE else None

    @property
    def overdue(self):
        """Out for service past the date it was expected back."""
        due = self.expected_return
        return due is not None and due < date_type.today()

    @property
    def details(self):
        """Who sent it out for service and when it's due back, or where it's held."""
        if self.code == OUT_FOR_SERVICE and self.move is not None:
            return self.move.service_details
        return ''


def sync_status(equipment, moves):
    """Keep `equipment.status` (Active) in step with its moves (`moves`, its move queryset):
    Active unless its latest move retired it."""
    latest = moves.order_by(models.F('date').asc(nulls_first=True), 'id').last()
    active = latest is None or latest.state != RETIRED
    if equipment.status != active:
        equipment.status = active
        type(equipment).objects.filter(pk=equipment.pk).update(status=active)
