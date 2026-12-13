"""Tension monitor message formats: how WireLog reads what a winch's monitor sends.

Formats are built into WireLog, one module per controller model. Users only choose, for each
UDP stream, which format it sends (and the device ID, when the format has one). Nothing about a
format depends on UDP, so other transports can use them later.

Adding a controller
-------------------
1. Collect real sample messages and the manufacturer's description of the fields and units.
2. Add a module here, e.g. `mtnw.py`, with a `MessageFormat` subclass:
   - `key` (stored on streams: never change it once used), `name` (shown to users), and
     `device_id_help` if messages carry a device ID (`has_device_id = True`);
   - `parse(text)`: the readings in one message, in the units the monitor sends, converted
     to WireLog's (m, m/min, lbs) with the constants below. Raise `ParseError` with a short
     reason for anything that isn't a valid message. Leave `time` None if messages carry no
     time (the receive time is used), and `speed` None if they carry no speed (it's worked
     out from the change in payout);
   - `encode(reading, device_id)`: the message the monitor would send, for the simulator
     (`simulate_winch --format`) and tests.
3. Register it in `FORMATS` below.
4. Add tests built from the real samples (wwdb/tests.py, MessageFormatTests): each field,
   each unit, and each kind of message it must reject.
"""

import math
from dataclasses import dataclass
from datetime import datetime

# Conversions into WireLog's units
FEET_TO_METERS = 0.3048
KILONEWTONS_TO_POUNDS = 224.80894
KILOGRAMS_TO_POUNDS = 2.2046226
TONNES_TO_POUNDS = 2204.6226


class ParseError(ValueError):
    """A message that isn't valid in its stream's format."""


@dataclass
class Reading:
    """One reading, in WireLog's units: payout [m], speed [m/min, + paying out], tension [lbs].
    time is the monitor's own clock, or None if its messages carry none; speed None means
    the message carries none."""
    payout: float
    tension: float
    speed: float | None = None
    time: datetime | None = None
    device_id: str | None = None


class MessageFormat:
    key = ''
    name = ''
    has_device_id = False
    device_id_help = ''

    def parse(self, text):
        """The readings in one message (a list: some monitors send several)."""
        raise NotImplementedError

    def encode(self, reading, device_id=None):
        """The message a monitor would send for `reading`."""
        raise NotImplementedError

    def same_device(self, received, expected):
        """Whether the device ID in a message is the stream's."""
        return str(received).strip() == str(expected).strip()

    @staticmethod
    def number(text, what):
        """A finite number from a field, or ParseError naming the field."""
        try:
            value = float(text)
        except (TypeError, ValueError):
            raise ParseError(f'{what} is not a number: {text!r}') from None
        if not math.isfinite(value):
            raise ParseError(f'{what} is not finite: {text!r}')
        return value


from wwdb.formats.lci90 import LCI90  # noqa: E402  (after the base classes it uses)

# Every format, by key. A stream's format is stored by key.
FORMATS = {f.key: f for f in (LCI90(),)}
DEFAULT = LCI90.key


def get(key):
    """The format with this key. KeyError for an unknown one."""
    return FORMATS[key]


def choices():
    """For a stream's format field: (key, name), by name."""
    return sorted(((f.key, f.name) for f in FORMATS.values()), key=lambda choice: choice[1])


class StreamDecoder:
    """Reads one stream's messages: its format, its device ID, and what a format leaves out
    (the time, from when the logger received it; the speed, from the change in payout)."""

    def __init__(self, message_format, device_id=''):
        self.format = message_format
        self.device_id = (device_id or '').strip()
        self.last = None  # (time, payout) of the last reading, for a speed

    def parse(self, data):
        """The Readings in a datagram, any device's. ParseError, naming the format, for an
        invalid message."""
        try:
            text = data.decode('utf-8').strip() if isinstance(data, bytes) else data.strip()
        except UnicodeDecodeError:
            raise ParseError(f'{self.format.name}: not text') from None
        try:
            return self.format.parse(text)
        except ParseError as error:
            raise ParseError(f'{self.format.name}: {error}') from None

    def claims(self, reading):
        """Whether a reading is this stream's: from its device, or any device if it has none."""
        return not (self.format.has_device_id and self.device_id) or \
            self.format.same_device(reading.device_id, self.device_id)

    def convert(self, reading, received_at):
        """A reading of this stream's as (time, payout, speed, tension)."""
        time = reading.time or received_at
        speed = reading.speed
        if speed is None:
            speed = 0.0
            if self.last is not None:
                seconds = (received_at - self.last[0]).total_seconds()
                if seconds > 0:
                    speed = (reading.payout - self.last[1]) / seconds * 60
        self.last = (received_at, reading.payout)
        return time, reading.payout, speed, reading.tension

    def decode(self, data, received_at):
        """The readings in a datagram, as (time, payout, speed, tension). Raises ParseError,
        its message naming the format, for an invalid message or another device's."""
        out = []
        for reading in self.parse(data):
            if not self.claims(reading):
                raise ParseError(f'{self.format.name}: device ID {reading.device_id}, '
                                 f'expected {self.device_id}')
            out.append(self.convert(reading, received_at))
        return out


class PortRouter:
    """The streams listening on one address and port. Several winches can share a port when
    their monitors name themselves in each message (a device ID, e.g. the LCI-90's
    controller ID): each stream then has its own, and each reading goes to the stream whose
    device ID it carries. One stream with no device ID takes everything on its port.

    streams: [(key, StreamDecoder)], all in the same format (forms.UDPStreamForm checks)."""

    def __init__(self, streams):
        self.streams = list(streams)

    def route(self, data, received_at):
        """A datagram's readings, as ([(key, (time, payout, speed, tension))], unclaimed):
        unclaimed is the device IDs of readings no stream on the port claims. ParseError for a
        message that isn't valid (no stream can be told which it was)."""
        if not self.streams:
            return [], []
        readings = self.streams[0][1].parse(data)
        routed, unclaimed = [], []
        for reading in readings:
            for key, decoder in self.streams:
                if decoder.claims(reading):
                    routed.append((key, decoder.convert(reading, received_at)))
                    break
            else:
                unclaimed.append(str(reading.device_id))
        return routed, unclaimed

    def unclaimed_error(self, device_id):
        """What an unclaimed message says: the device ID, and the ones on this port."""
        name = self.streams[0][1].format.name if self.streams else 'Message'
        expected = ' or '.join(decoder.device_id for _, decoder in self.streams if decoder.device_id)
        return f'{name}: device ID {device_id}, expected {expected}'
