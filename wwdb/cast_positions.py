"""Cast positions from nav-qa-processing's one-minute navigation file.

nav-qa-processing (OceanDataTools) writes `<CRUISE>_1min.geoCSV` into the cruise's OpenVDM
NAV_QA directory: GeoCSV 2.0 (R2R format 100157), `#keyword: value` header lines, a header row
of R2R field names, then one good fix per minute. Its columns are found by name (iso_time,
ship_longitude, ship_latitude), so a file with more columns, or in another order, still reads.

A cast's start, end and max tension get the ship's position at that moment: interpolated
between the fixes either side, if they're no more than MAX_GAP apart (the file leaves out
minutes with no good fix), else none. Times are UTC, as WireLog's server keeps them.

Where the file is: one uploaded on the cruise's report (`uploaded_path`), else the vessel
setting's path with {cruise} for the cruise ID (`configured_path`), a file or a directory
holding `<CRUISE>_1min.geoCSV`.
"""

import bisect
import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from django.conf import settings


UPLOAD_DIR = settings.BASE_DIR / 'persistent' / 'nav'
MAX_GAP = timedelta(minutes=3)
SUFFIX = '_1min.geoCSV'


class NavFileError(Exception):
    """The file can't be found or read; the message says why."""


@dataclass
class Track:
    """A one-minute file's fixes, oldest first: naive UTC datetimes, decimal degrees."""
    times: list
    latitudes: list
    longitudes: list
    path: Path

    def __len__(self):
        return len(self.times)

    def position_at(self, when):
        """(latitude, longitude) at `when`, or None outside the track or in a gap."""
        if when is None or not self.times:
            return None
        i = bisect.bisect_left(self.times, when)
        if i < len(self.times) and self.times[i] == when:
            return self.latitudes[i], self.longitudes[i]
        if i == 0 or i == len(self.times):
            return None
        t0, t1 = self.times[i - 1], self.times[i]
        if t1 - t0 > MAX_GAP:
            return None
        f = (when - t0) / (t1 - t0)
        lat = self.latitudes[i - 1] + f * (self.latitudes[i] - self.latitudes[i - 1])
        lon0, lon1 = self.longitudes[i - 1], self.longitudes[i]
        if lon1 - lon0 > 180:  # across the antimeridian
            lon1 -= 360
        elif lon0 - lon1 > 180:
            lon1 += 360
        lon = lon0 + f * (lon1 - lon0)
        lon = (lon + 180) % 360 - 180
        return lat, lon


def parse_time(text):
    """An ISO 8601 UTC time ('2026-07-09T15:12:00.00Z') as a naive UTC datetime."""
    value = datetime.fromisoformat(text.strip().replace('Z', '+00:00'))
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def read_track(path):
    """The fixes in a one-minute GeoCSV. Raises NavFileError."""
    path = Path(path)
    try:
        lines = path.read_text(errors='replace').splitlines()
    except OSError as error:
        raise NavFileError(f"Can't read {path}: {error.strerror or error}") from None
    missing, delimiter, header = 'NAN', ',', None
    body = []
    for line in lines:
        if line.startswith('#'):
            key, _, value = line[1:].partition(':')
            if key.strip() == 'field_missing':
                missing = value.strip()
            elif key.strip() == 'delimiter':
                delimiter = value.strip() or ','
        elif line.strip():
            if header is None:
                header = [name.strip() for name in line.split(delimiter)]
            else:
                body.append(line)
    if header is None:
        raise NavFileError(f'{path.name} has no header row.')
    try:
        columns = [header.index(name) for name in ('iso_time', 'ship_latitude', 'ship_longitude')]
    except ValueError:
        raise NavFileError(f'{path.name} needs iso_time, ship_latitude and ship_longitude columns; '
                           f'it has {", ".join(header)}.') from None
    fixes = []
    for number, line in enumerate(body, start=1):
        fields = line.split(delimiter)
        try:
            t, lat, lon = (fields[i].strip() for i in columns)
            if missing in (t, lat, lon):
                continue
            fixes.append((parse_time(t), float(lat), float(lon)))
        except (IndexError, ValueError):
            raise NavFileError(f'{path.name}: record {number} can\'t be read: {line[:80]}') from None
    fixes.sort()
    return Track([f[0] for f in fixes], [f[1] for f in fixes], [f[2] for f in fixes], path)


def safe_name(cruise_id):
    """The cruise ID as nav-qa-processing names its files (filenames.safe_filename)."""
    return re.sub(r'[^A-Za-z0-9._-]', '_', str(cruise_id)).strip('.') or 'cruise'


def uploaded_path(cruise):
    """The file uploaded for the cruise (kept under its own name), or None."""
    folder = UPLOAD_DIR / str(cruise.pk)
    files = sorted(p for p in folder.glob('*') if p.is_file() and not p.name.endswith('.new')) if folder.is_dir() else []
    return files[0] if files else None


def configured_path(cruise):
    """The file WIRELOG_NAV_ONE_MINUTE_PATH points at for the cruise, or None if there's no setting.
    Raises NavFileError when the setting names nothing that's there."""
    pattern = settings.WIRELOG_NAV_ONE_MINUTE_PATH.strip()
    if not pattern:
        return None
    path = Path(pattern.replace('{cruise}', str(cruise.number)))
    if path.is_file():
        return path
    if path.is_dir():
        for name in (f'{cruise.number}{SUFFIX}', f'{safe_name(cruise.number)}{SUFFIX}'):
            if (path / name).is_file():
                return path / name
        others = sorted(path.glob(f'*{SUFFIX}'))
        if len(others) == 1:
            return others[0]
        raise NavFileError(f'No {safe_name(cruise.number)}{SUFFIX} in {path}'
                           + (f' (it has {", ".join(p.name for p in others)})' if others else '') + '.')
    raise NavFileError(f'{path} isn\'t there: check the vessel setting, and that the directory is '
                       "mounted where WireLog runs.")


def find_file(cruise):
    """(path, where it came from) for the cruise's one-minute file, or (None, why not)."""
    upload = uploaded_path(cruise)
    if upload is not None:
        return upload, 'uploaded'
    try:
        path = configured_path(cruise)
    except NavFileError as error:
        return None, str(error)
    if path is None:
        return None, 'No file uploaded, and no navigation file set (WIRELOG_NAV_ONE_MINUTE_PATH in .env).'
    return path, 'setting'


def save_upload(cruise, uploaded):
    """Keep an uploaded one-minute file for the cruise, once it reads. Returns its Track."""
    folder = UPLOAD_DIR / str(cruise.pk)
    folder.mkdir(parents=True, exist_ok=True)
    temp = folder / 'upload.new'
    with temp.open('wb') as out:
        for chunk in uploaded.chunks():
            out.write(chunk)
    try:
        track = read_track(temp)
    except NavFileError:
        temp.unlink(missing_ok=True)
        raise
    if not len(track):
        temp.unlink(missing_ok=True)
        raise NavFileError(f'{uploaded.name} has no fixes.')
    for old in folder.glob('*'):
        if old != temp:
            old.unlink()
    final = folder / (safe_name(Path(uploaded.name).name) or f'{cruise.number}{SUFFIX}')
    temp.replace(final)
    track.path = final
    return track


POINTS = (('start', 'startdate'), ('end', 'enddate'), ('peak', 'timemaxtension'))


def set_positions(casts, track):
    """Give each cast its positions from `track`, saving them. Returns how many casts got a
    start position."""
    placed = 0
    for cast in casts:
        changed = []
        for prefix, attribute in POINTS:
            position = track.position_at(getattr(cast, attribute))
            lat, lon = position if position else (None, None)
            setattr(cast, f'{prefix}_latitude', lat)
            setattr(cast, f'{prefix}_longitude', lon)
            changed += [f'{prefix}_latitude', f'{prefix}_longitude']
        cast.save(update_fields=changed)
        placed += cast.start_latitude is not None
    return placed


def load_cruise_positions(cruise, casts):
    """Read the cruise's one-minute file and position its casts. Returns (placed, track).
    Raises NavFileError."""
    path, why = find_file(cruise)
    if path is None:
        raise NavFileError(why)
    track = read_track(path)
    return set_positions(casts, track), track


def format_position(latitude, longitude):
    """'32° 42.165′ N, 117° 14.024′ W', or '' without a position."""
    if latitude is None or longitude is None:
        return ''
    return f'{_ddm(latitude, "NS")}, {_ddm(longitude, "EW")}'


def _ddm(value, hemispheres):
    hemisphere = hemispheres[0] if value >= 0 else hemispheres[1]
    minutes = round(abs(value) * 60, 3)
    degrees, minutes = divmod(minutes, 60)
    return f'{int(degrees)}° {minutes:06.3f}′ {hemisphere}'


def bounds(points, margin=0.1):
    """(lon min, lon max, lat min, lat max) around (lat, lon) points, padded, with longitudes
    taken the short way round the antimeridian."""
    lats = [p[0] for p in points]
    lons = [p[1] for p in points]
    if max(lons) - min(lons) > 180:
        lons = [lon + 360 if lon < 0 else lon for lon in lons]
    pad_lat = max((max(lats) - min(lats)) * margin, 0.01)
    pad_lon = max((max(lons) - min(lons)) * margin, 0.01 / max(math.cos(math.radians(sum(lats) / len(lats))), 0.1))
    return min(lons) - pad_lon, max(lons) + pad_lon, min(lats) - pad_lat, max(lats) + pad_lat
