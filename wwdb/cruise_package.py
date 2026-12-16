"""A cruise's report files, written for OpenVDM to collect into the cruise package.

OpenVDM collects files from other machines with collection system transfers: each pulls a source
directory (over rsync, SMB or SSH, or from a local directory), which may name the cruise as
{cruiseID}, into a destination directory in the cruise. WireLog writes each cruise's files into
`<cruise package directory>/<cruise ID>/` (WIRELOG_CRUISE_PACKAGE_DIR in .env), for a transfer whose source is that
directory's `{cruiseID}`: see the README's "Deliver reports to OpenVDM".

What's written (`write_cruise`):
- `<CRUISE>_cruise_report.pdf` and `.csv`: the cruise report (reports.py, report_files.py);
- `UNOLS/`: a UNOLS tension member report, CSV and PDF, for each tension member used;
- `RVSS/`: the cruise's last finished RVSS Appendix A run (rvss_checks.py), if there is one:
  each winch's PDF report, wire log, checks and figures, as winch-data-processing names them.

Each file is written beside its final name and then renamed over it, so a transfer never reads a
half-written file. Files WireLog wrote last time and doesn't write now (a tension member no
longer used) are removed: `.wirelog_files` in the cruise's directory lists them. Files others
put there are left alone.
"""

import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path

from django.conf import settings

from .models import Cruise

MANIFEST = '.wirelog_files'


class PackageError(Exception):
    """The cruise package directory isn't set or can't be written; the message says which."""


def package_root():
    """The cruise package directory, or None when it isn't set."""
    path = settings.WIRELOG_CRUISE_PACKAGE_DIR.strip()
    return Path(path) if path else None


def folder_name(cruise):
    """The cruise's folder: its ID as OpenVDM's {cruiseID}, if that's a safe folder name."""
    number = str(cruise.number or '').strip()
    if not number or number in ('.', '..') or not re.fullmatch(r'[A-Za-z0-9._ -]+', number):
        raise PackageError(f"The cruise ID {number!r} can't be a folder name: use letters, digits, "
                           "'.', '_', '-' or spaces, as OpenVDM's cruise IDs do.")
    return number


def cruise_dir(cruise):
    root = package_root()
    if root is None:
        raise PackageError('No cruise package directory: set WIRELOG_CRUISE_PACKAGE_DIR in .env.')
    return root / folder_name(cruise)


def _write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f'.{path.name}.tmp')
    temp.write_bytes(content if isinstance(content, bytes) else content.encode())
    os.replace(temp, path)


def _copy(source, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f'.{path.name}.tmp')
    shutil.copyfile(source, temp)
    os.replace(temp, path)


def files_for(cruise):
    """{relative path: bytes, str or a Path to copy} for everything written for the cruise."""
    from . import report_files, reports, rvss_checks
    report = reports.cruise_report(cruise)
    stem = folder_name(cruise)
    files = {
        f'{stem}_cruise_report.pdf': report_files.cruise_pdf_bytes(report),
        f'{stem}_cruise_report.csv': report_files.cruise_csv_text(report),
    }
    for unols in report.unols_reports:
        files[f'UNOLS/{unols.filename}.csv'] = report_files.unols_csv_text(unols)
        files[f'UNOLS/{unols.filename}.pdf'] = report_files.pdf_bytes(
            'UNOLS tension member report', report_files.unols_story(unols))
    if rvss_checks.read_status(cruise).get('state') == 'done':
        output = rvss_checks.run_dir(cruise) / 'output'
        for path in sorted(output.rglob('*')) if output.is_dir() else []:
            if path.is_file():
                files[f'RVSS/{path.relative_to(output).as_posix()}'] = path
    return files


def write_cruise(cruise):
    """Write the cruise's files into its folder. Returns (folder, the files written).
    Raises PackageError."""
    folder = cruise_dir(cruise)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        try:
            previous = set(json.loads((folder / MANIFEST).read_text()).get('files', []))
        except (OSError, ValueError, AttributeError):
            previous = set()
        files = files_for(cruise)
        for name, content in files.items():
            target = folder / name
            if isinstance(content, Path):
                _copy(content, target)
            else:
                _write(target, content)
        for name in sorted(previous - set(files)):
            stale = (folder / name).resolve()
            if folder.resolve() in stale.parents and stale.is_file():
                stale.unlink()
        _write(folder / MANIFEST, json.dumps({
            'written': datetime.now().isoformat(timespec='seconds'), 'files': sorted(files)}, indent=1))
    except OSError as error:
        raise PackageError(f"Can't write to {folder}: {error.strerror or error}. Check the directory "
                           "exists where WireLog runs and WireLog can write to it.") from None
    return folder, sorted(files)


def last_written(cruise):
    """When the cruise's folder was last written, or None."""
    try:
        return datetime.fromisoformat(json.loads((cruise_dir(cruise) / MANIFEST).read_text())['written'])
    except (PackageError, OSError, ValueError, KeyError, TypeError):
        return None


def current_cruises(today=None):
    """Cruises under way today (started, and ending today or later, or with no end)."""
    from datetime import date
    from django.db.models import Q
    today = today or date.today()
    return Cruise.objects.filter(startdate__lte=today).filter(Q(enddate__gte=today) | Q(enddate__isnull=True))


def write_quietly(cruise):
    """write_cruise for a background write: problems are logged, not raised."""
    import logging
    try:
        write_cruise(cruise)
    except Exception:  # A failed write mustn't break what triggered it.
        logging.getLogger(__name__).exception('Cruise package not written for %s', cruise)


def refresh_after_cast(cast):
    """After a cast ends, rewrite the cruise package of each cruise it falls in, in a thread once
    the cast is saved, when the cruise package directory is set."""
    import threading
    from django.db import connection, transaction
    if package_root() is None or cast.startdate is None:
        return
    day = cast.startdate.date()
    cruises = list(Cruise.objects.filter(startdate__lte=day, enddate__gte=day))
    if not cruises:
        return

    def run():
        try:
            for cruise in cruises:
                write_quietly(cruise)
        finally:
            connection.close()

    transaction.on_commit(lambda: threading.Thread(target=run, daemon=True, name='cruise-package').start())
