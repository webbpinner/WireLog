from functools import wraps
from typing_extensions import Concatenate
from django import template
from django.db.models.query import QuerySet
from django.http import HttpResponse, Http404, HttpResponseRedirect, FileResponse, JsonResponse
from django.template import loader
from wwdb.filters import CastFilter
from .models import *
from django.views.generic import *
from django.urls import reverse_lazy
from django.urls import reverse
from bootstrap_datepicker_plus import *
from .forms import *
from django.shortcuts import render, get_object_or_404, redirect, resolve_url
import pandas as pd
from django.db.models import Count, F, Q
from django.db.models import Avg, Count, Min, Sum, Max
import logging
import os
import pathlib
from .filters import *
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import landscape, letter, A4
from reportlab.lib import colors
from reportlab.lib.units import inch, mm
from reportlab.lib.enums import TA_LEFT
from reportlab.platypus import Table, TableStyle, Paragraph
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
import copy
import io
import csv
import zipfile
from urllib.parse import urlencode
from . import cast_positions, cruise_package, openvdm, reports, report_files, rvss_checks
from datetime import datetime, timedelta, time as dt_time, date
from django.contrib.auth import logout
import json
import subprocess
import random
import time
from math import ceil
from dateutil import parser
from django.db import transaction

from wwdb import equipment_history
from wwdb.equipment_state import OUT_FOR_SERVICE
from django.utils import timezone
from django.contrib.auth.decorators import login_not_required, user_passes_test
from django.conf import settings
from django.contrib import messages
from django.db import IntegrityError
from django.http import HttpResponseForbidden
from django.views.decorators.http import require_http_methods, require_POST

from django.contrib.auth.mixins import UserPassesTestMixin
from django.core.exceptions import PermissionDenied, ValidationError


def admin_required(view):
    """Allow a function view only for administrators (superusers).

    Logged-in users who are not admins get 403 Forbidden.
    """
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_superuser:
            raise PermissionDenied
        return view(request, *args, **kwargs)
    return wrapper


class AdminRequiredMixin(UserPassesTestMixin):
    """Allow a class-based view only for administrators (superusers).

    Logged-in users who are not admins get 403 Forbidden.
    """

    def test_func(self):
        return self.request.user.is_superuser


def edit_object(request, model, pk, form_class, title, success_url):
    """Edit one record with a ModelForm on the generic edit page.

    The Actions column's pencil opens that page's form in the edit dialog
    (static/js/edit-modal.js), which treats the redirect after a successful
    save as success and shows the page again if the input was rejected.
    """
    obj = get_object_or_404(model, pk=pk)
    return _save_form(request, form_class, title, success_url, instance=obj)


def add_object(request, form_class, title, success_url):
    """Create a record with a ModelForm on the generic form page.

    The pages' Add buttons open that form in the same dialog as edit_object.
    """
    return _save_form(request, form_class, title, success_url)


def _save_form(request, form_class, title, success_url, instance=None, initial=None, extra=None):
    form = form_class(request.POST or None, request.FILES or None,
                      instance=instance, initial=initial)
    if request.method == 'POST' and form.is_valid():
        form.save()
        return redirect(success_url)
    return render(request, 'wwdb/edit_form.html', {
        'form': form,
        'title': title,
        'cancel_url': resolve_url(success_url),
        **(extra or {}),
    })


@admin_required
@require_POST
def winch_logging_edit(request, winch_id):
    """Save a winch's logging settings from its winch page."""
    winch = get_object_or_404(Winch, pk=winch_id)
    form = WinchLoggingForm(request.POST, instance=winch)
    if form.is_valid():
        form.save()
        messages.success(request, f"Logging settings for {winch} were saved.")
        return redirect(winch)
    # Show the page again with the rejected values and their errors.
    return render_winch_page(request, winch, logging_form=form)


def stream_return_url(request, stream=None):
    """Where to go after adding, editing or deleting a UDP stream: the
    stream's winch page, or the winch named by ?winch=, else the winch list."""
    if stream is not None and stream.winch_id:
        return reverse('winchdetail', args=[stream.winch_id])
    winch_id = request.GET.get('winch', '')
    if winch_id.isdigit() and Winch.objects.filter(pk=winch_id).exists():
        return reverse('winchdetail', args=[winch_id])
    return reverse('winchlist')


@admin_required
def udpstream_add(request):
    winch_id = request.GET.get('winch', '')
    initial = {'winch': winch_id} if winch_id.isdigit() else None
    form = UDPStreamForm(request.POST or None, initial=initial)
    if request.method == 'POST' and form.is_valid():
        stream = form.save()
        return redirect(stream_return_url(request, stream))
    return render(request, 'wwdb/edit_form.html', {
        'form': form,
        'title': 'Add UDP stream',
        'cancel_url': stream_return_url(request),
    })


@admin_required
def udpstream_edit(request, stream_id):
    stream = get_object_or_404(UDPStream, pk=stream_id)
    form = UDPStreamForm(request.POST or None, instance=stream)
    if request.method == 'POST' and form.is_valid():
        stream = form.save()
        return redirect(stream_return_url(request, stream))
    return render(request, 'wwdb/edit_form.html', {
        'form': form,
        'title': 'Edit UDP stream',
        'cancel_url': stream_return_url(request, stream),
    })


def sheave_return_url(request, default=None):
    """Back to the winch page the sheave form was opened from (?winch=), or `default`."""
    winch_id = request.GET.get('winch', '')
    if winch_id.isdigit() and Winch.objects.filter(pk=winch_id).exists():
        return reverse('winchdetail', args=[winch_id])
    return default or reverse('sheavelist')


def sheavelist(request):
    """Equipment › Sheaves: every sheave and where it is now."""
    return render(request, 'wwdb/configuration/sheavelist.html', {
        'sheaves': Sheave.objects.prefetch_related('moves__winch')})


def sheavedetail(request, pk):
    """One sheave: its details, where it is, and its moves."""
    sheave = get_object_or_404(Sheave, pk=pk)
    return render(request, 'wwdb/configuration/sheavedetail.html', {
        'sheave': sheave,
        'move': sheave.current_move,
        'state': sheave.state,
        'load_cell': next((c for c in LoadCell.objects.all()
                           if (i := c.install_on()) is not None and i.sheave_id == sheave.pk), None),
        'moves': sheave.moves.select_related('winch', 'enteredby').order_by(
            F('date').desc(nulls_last=True), '-id'),
        'undoable': undoable(sheave.moves.all(), lambda move: move.sheave_id),
    })


@admin_required
def sheave_add(request):
    """Add a sheave. From a winch's page (?winch=), it then goes on to put it on that winch."""
    form = SheaveForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        sheave = form.save()
        winch_id = request.GET.get('winch', '')
        if winch_id.isdigit():
            return redirect(f"{reverse('sheavemove_add')}?winch={winch_id}&sheave={sheave.pk}")
        return redirect('sheavedetail', sheave.pk)
    return render(request, 'wwdb/edit_form.html', {
        'form': form, 'title': 'Add sheave', 'cancel_url': sheave_return_url(request)})


@admin_required
def sheave_edit(request, pk):
    sheave = get_object_or_404(Sheave, pk=pk)
    return _save_form(request, SheaveForm, 'Edit sheave', reverse('sheavedetail', args=[pk]), instance=sheave)


@require_http_methods(['POST', 'DELETE'])
def sheave_delete(request, pk):
    """Delete a sheave with no moves (one with a history is made inactive instead)."""
    return admin_table_delete(request, Sheave, pk, 'sheave')


def loadcelllist(request):
    """Equipment › Load cells: every load cell, where it is and the winch it measures now."""
    return render(request, 'wwdb/configuration/loadcelllist.html', {'load_cells': LoadCell.objects.all()})


def loadcelldetail(request, pk):
    """One load cell: its details, where it is, the winch it measures, its installs and
    calibrations."""
    cell = get_object_or_404(LoadCell, pk=pk)
    return render(request, 'wwdb/configuration/loadcelldetail.html', {
        'cell': cell,
        'install': cell.install_on(),
        'state': cell.state,
        'measures': cell.measures(),
        'moves': cell.moves.select_related('winch', 'sheave', 'enteredby').order_by(
            F('date').desc(nulls_last=True), '-id'),
        'calibrations': cell.calibrations.select_related('winch', 'wire').order_by('-date', '-id'),
        'undoable': undoable(cell.moves.all(), lambda move: move.load_cell_id),
    })


@admin_required
def loadcell_add(request):
    """Add a load cell. From a winch's page (?winch=), it then goes on to install it there."""
    form = LoadCellForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        cell = form.save()
        winch_id = request.GET.get('winch', '')
        if winch_id.isdigit():
            return redirect(f"{reverse('loadcellmove_add')}?winch={winch_id}&load_cell={cell.pk}")
        return redirect('loadcelldetail', cell.pk)
    return render(request, 'wwdb/edit_form.html', {
        'form': form, 'title': 'Add load cell', 'cancel_url': sheave_return_url(request, reverse('loadcelllist'))})


@admin_required
def loadcell_edit(request, pk):
    cell = get_object_or_404(LoadCell, pk=pk)
    return _save_form(request, LoadCellForm, 'Edit load cell', reverse('loadcelldetail', args=[pk]), instance=cell)


@require_http_methods(['POST', 'DELETE'])
def loadcell_delete(request, pk):
    """Delete a load cell with no installs or calibrations (else make it inactive)."""
    return admin_table_delete(request, LoadCell, pk, 'load cell')


def loadcellmove_add(request):
    """Install a load cell in a winch or a sheave without one, or take it out to storage
    (?remove=1), or retire it (?retire=1); ?action=change (its page's Change state): the state
    chosen decides (equipment_history: at the end of its history). ?winch= or ?sheave=: installing
    there, locked; ?load_cell=: that load cell, locked. Saving returns to the winch or sheave
    page it came from."""
    def chosen(name, model):
        pk = request.GET.get(name, '')
        return model.objects.filter(pk=pk).first() if pk.isdigit() else None
    cell, winch, sheave = chosen('load_cell', LoadCell), chosen('winch', Winch), chosen('sheave', Sheave)
    action = ('change' if request.GET.get('action') == 'change' else 'retire' if request.GET.get('retire')
              else 'store' if request.GET.get('remove') else 'install')
    initial = {'date': date.today()}
    form = LoadCellMoveForm(request.POST or None, initial=initial, action=action, load_cell=cell,
                            winch=winch if action == 'install' else None,
                            sheave=sheave if action == 'install' else None)
    if cell is not None:
        form.fields['load_cell'].help_text = f'Now: {cell.place}.'
    if request.method == 'POST' and form.is_valid():
        move = form.save(commit=False)
        move.enteredby = request.user
        move.save()
        return redirect(loadcell_return_url(request, reverse('loadcelldetail', args=[move.load_cell_id])))
    if action == 'change':
        title = f'Change the state of {cell}' if cell else 'Change the state of a load cell'
    elif action == 'store':
        title = f'Take out {cell}' if cell else 'Take out a load cell'
    elif action == 'retire':
        title = f'Retire {cell}' if cell else 'Retire a load cell'
    else:
        where = winch or (f'sheave {sheave}' if sheave else None)
        title = f'Install a load cell in {where}' if where else (f'Install {cell}' if cell else 'Install a load cell')
    return render(request, 'wwdb/edit_form.html', {
        'form': form, 'title': title,
        'cancel_url': loadcell_return_url(request, reverse('loadcelllist'))})


def loadcell_return_url(request, default):
    """Back to the winch or sheave page a load cell form was opened from, or `default`."""
    for name, page, model in (('winch', 'winchdetail', Winch), ('sheave', 'sheavedetail', Sheave)):
        pk = request.GET.get(name, '')
        if pk.isdigit() and model.objects.filter(pk=pk).exists():
            return reverse(page, args=[pk])
    return default


@admin_required
def loadcellmove_edit(request, pk):
    """Correct a load cell move's date (between the moves either side of it) or notes."""
    move = get_object_or_404(LoadCellMove, pk=pk)
    return _save_form(request, LoadCellMoveForm, 'Edit load cell install',
                      reverse('loadcelldetail', args=[move.load_cell_id]), instance=move)


@require_http_methods(['POST', 'DELETE'])
def loadcellmove_delete(request, pk):
    """Undo a load cell move: admins only, and only the latest in its histories."""
    if not request.user.is_superuser:
        return JsonResponse({'success': False, 'message': 'You must be logged in as an admin to undo a move.'},
                            status=403)
    return undo_move(get_object_or_404(LoadCellMove, pk=pk))


def sheavemove_add(request):
    """Move a sheave (equipment_history: at the end of its history): onto a winch at a
    position, or into storage (?remove=1), or retired (?retire=1); ?action=change (its page's
    Change state): the state chosen decides. ?winch= (Assign sheave on the winch page): that
    winch, locked, at the next free position, offering sheaves not on another winch.
    ?sheave= (its page, or Remove): that sheave, locked, starting where it is now."""
    winch = Winch.objects.filter(pk=request.GET['winch']).first() if request.GET.get('winch', '').isdigit() else None
    sheave_id = request.GET.get('sheave', '')
    sheave = Sheave.objects.filter(pk=sheave_id).first() if sheave_id.isdigit() else None
    action = ('change' if request.GET.get('action') == 'change' else 'retire' if request.GET.get('retire')
              else 'store' if request.GET.get('remove') else 'install')
    initial = {'date': date.today()}
    if action == 'install' and winch is not None:
        train = winch.sheave_train()
        initial['position'] = max((s.position or 0 for s in train), default=0) + 1
    elif action in ('install', 'change') and sheave is not None:
        # Moving it: start from where it is now, to change
        now = sheave.current_move
        if now is not None and now.winch_id:
            initial['winch'], initial['position'] = now.winch_id, now.position
    form = SheaveMoveForm(request.POST or None, initial=initial, action=action, sheave=sheave,
                          winch=winch if action == 'install' else None)
    if sheave is not None:
        form.fields['sheave'].help_text = f'Now: {sheave.place}.'
    if request.method == 'POST' and form.is_valid():
        move = form.save(commit=False)
        move.enteredby = request.user
        with transaction.atomic():
            for shifted in form.shifted_moves(move):
                shifted.save()  # the sheaves after it first, so no position holds two
            move.save()
        return redirect(sheave_return_url(request, reverse('sheavedetail', args=[move.sheave_id])))
    if action == 'change':
        title = f'Change the state of {sheave}' if sheave else 'Change the state of a sheave'
    elif action == 'store':
        title = f'Remove {sheave}' if sheave else 'Remove a sheave'
    elif action == 'retire':
        title = f'Retire {sheave}' if sheave else 'Retire a sheave'
    elif winch is not None:
        title = f'Assign a sheave to {winch}'
    else:
        title = f'Move {sheave}' if sheave else 'Move a sheave'
    return render(request, 'wwdb/edit_form.html', {
        'form': form, 'title': title,
        'cancel_url': sheave_return_url(request, reverse('sheavelist'))})


@admin_required
def sheavemove_edit(request, pk):
    """Correct a sheave move's date (between the moves either side of it) or notes."""
    move = get_object_or_404(SheaveMove, pk=pk)
    return _save_form(request, SheaveMoveForm, 'Edit sheave move',
                      reverse('sheavedetail', args=[move.sheave_id]), instance=move)


@require_POST
def sheave_swap(request, winch_id):
    """The winch page's ↑ and ↓: swap a sheave with the one before (up) or after (down) it in
    the winch's sheave train, as of today. Both moves are saved together."""
    winch = get_object_or_404(Winch, pk=winch_id)
    train = winch.sheave_train()
    index = next((i for i, s in enumerate(train) if str(s.pk) == request.POST.get('sheave', '')), None)
    step = {'up': -1, 'down': 1}.get(request.POST.get('direction'))
    if index is None or step is None or not 0 <= index + step < len(train):
        messages.error(request, "That sheave can't move that way: the sheave train has changed. Try again.")
        return redirect('winchdetail', winch.pk)
    sheave, other = train[index], train[index + step]
    today = date.today()
    with transaction.atomic():
        for moving, position, partner in ((sheave, other.position, other), (other, sheave.position, sheave)):
            SheaveMove.objects.create(sheave=moving, winch=winch, position=position, date=today,
                                      enteredby=request.user, notes=f'Swapped with {partner}.')
    messages.success(request, f'Swapped {sheave} (now position {other.position}) and {other} '
                              f'(now position {sheave.position}).')
    return redirect('winchdetail', winch.pk)


@require_http_methods(['POST', 'DELETE'])
def sheavemove_delete(request, pk):
    """Undo a sheave move: admins only, and only the latest in its histories."""
    if not request.user.is_superuser:
        return JsonResponse({'success': False, 'message': 'You must be logged in as an admin to undo a move.'},
                            status=403)
    return undo_move(get_object_or_404(SheaveMove, pk=pk))


@admin_required
def udpstream_delete(request, stream_id):
    stream = get_object_or_404(UDPStream, pk=stream_id)
    return_url = stream_return_url(request, stream)

    if request.method == 'POST':
        stream.delete()
        return redirect(return_url)

    return render(
        request,
        'wwdb/configuration/udpstream_confirm_delete.html',
        {'stream': stream, 'cancel_url': return_url}
    )




logger = logging.getLogger(__name__)

MAX_DAYS = settings.WIRELOG_CHART_MAX_DAYS
MAX_PROCESS_SECONDS = 5  
MAX_POINTS  = 2000  
MAX_CAP = 5000 
MIN_BIN_SEC = 1 

def get_fake_data_for_testing(start_date, end_date, winch=None):
    logger.debug("Generating fake data")
    simulated_delay = 6  # seconds to simulate slowness

    import time
    time.sleep(simulated_delay)

    data_points = []
    current = datetime.combine(start_date, datetime.min.time())
    end = datetime.combine(end_date, datetime.min.time())

    while current < end:
        tension = random.randint(100, 800) if random.random() > 0.05 else None
        payout = random.uniform(5.0, 30.0) if random.random() > 0.05 else None

        data_points.append((current, {
            'max_tension': tension,
            'max_payout': payout
        }))
        current += timedelta(minutes=1)

    return data_points

from collections import defaultdict

def _parse_iso(ts: str) -> datetime:
    return parser.isoparse(ts)

def chart_data_zoom(request):
    """AJAX endpoint that returns rebinned data for the visible range."""
    try:
        start = _parse_iso(request.GET["start"])
        end = _parse_iso(request.GET["end"])
        winch_id = request.GET.get("winch", "").strip()
        max_points = min(int(request.GET.get("max_points", MAX_POINTS)), MAX_CAP)

        if not winch_id.isdigit():
            raise ValueError("Invalid winch ID")

        winch = Winch.objects.get(id=int(winch_id))
        # The page sends UTC-marked times; readings are stored without a zone.
        start, end = start.replace(tzinfo=None), end.replace(tzinfo=None)
        data_pts = get_chart_data(start, end, winch.id, max_points=max_points)
        if data_pts == 'timeout':
            return JsonResponse({"error": "That range took too long to load. Zoom in further."},
                                status=503)
        if data_pts is None:
            return JsonResponse({"error": "Can't reach the winch database."}, status=503)
        return JsonResponse(chart_series(data_pts))

    except Exception as e:
        logger.exception("chart_data_zoom failed")
        return JsonResponse({"error": str(e)}, status=400)

# How long one plot query may run before MySQL stops it.
MAX_QUERY_SECONDS = settings.WIRELOG_CHART_QUERY_SECONDS


def get_chart_data(start_date, end_date, winch_id, max_points=MAX_POINTS, db=None):
    """Readings for the plots page: at most about `max_points` of them.

    Returns a list of (time, values) in time order, values being
    max_tension, min_tension, max_payout, speed and count. When the range
    holds no more than `max_points` readings they come back as they are
    (min and max tension equal). Otherwise MySQL groups them into equal
    time bins and returns each bin's lowest and highest tension, highest
    payout and average speed, so no peak is lost and no rows are loaded
    into Python. A bin with no readings after one with some gets a point
    of Nones, which the page shows as a gap.

    Returns None when the winch database can't be read, and 'timeout' when
    the query runs past MAX_QUERY_SECONDS.
    """
    hint = f'/*+ MAX_EXECUTION_TIME({MAX_QUERY_SECONDS * 1000}) */'
    where = 'WHERE winch_id = %s AND date_time BETWEEN %s AND %s'
    params = (winch_id, start_date, end_date)
    try:
        conn = mysql.connector.connect(**(db or settings.WINCH_DATA_DB), connection_timeout=5)
        try:
            cursor = conn.cursor()
            cursor.execute(f'SELECT {hint} COUNT(*) FROM winch_data {where}', params)
            (count,) = cursor.fetchone()

            if count <= max_points:
                cursor.execute(
                    f'SELECT {hint} date_time, tension, payout, speed FROM winch_data '
                    f'{where} ORDER BY date_time', params)
                return [
                    (when, {'max_tension': tension, 'min_tension': tension,
                            'max_payout': payout, 'speed': speed, 'count': 1})
                    for when, tension, payout, speed in cursor.fetchall()
                ]

            span = (end_date - start_date).total_seconds()
            bin_seconds = max(MIN_BIN_SEC, ceil(span / max_points))
            cursor.execute(
                f'SELECT {hint} FLOOR(TIMESTAMPDIFF(SECOND, %s, date_time) / %s) AS bucket, '
                'MIN(tension), MAX(tension), MAX(payout), AVG(speed), COUNT(*) '
                f'FROM winch_data {where} GROUP BY bucket ORDER BY bucket',
                (start_date, bin_seconds) + params)
            rows = cursor.fetchall()
        finally:
            conn.close()
    except mysql.connector.Error as error:
        if getattr(error, 'errno', None) == 3024:  # Maximum execution time exceeded.
            logger.warning('Plot query timed out: %s to %s', start_date, end_date)
            return 'timeout'
        logger.exception('Could not read the winch database')
        return None

    def number(value):
        return float(value) if value is not None else None  # AVG gives a Decimal.

    points = []
    previous = None
    for bucket, min_t, max_t, max_p, speed, n in rows:
        bucket = int(bucket)
        if previous is not None and bucket > previous + 1:
            points.append((start_date + timedelta(seconds=(previous + 1) * bin_seconds),
                           {'max_tension': None, 'min_tension': None,
                            'max_payout': None, 'speed': None, 'count': 0}))
        points.append((start_date + timedelta(seconds=bucket * bin_seconds),
                       {'max_tension': number(max_t), 'min_tension': number(min_t),
                        'max_payout': number(max_p), 'speed': number(speed), 'count': n}))
        previous = bucket
    return points


def chart_series(points):
    """The plots page's series from get_chart_data's points: lists of
    {date, value} for each of tension (the maxima), tension_min, payout
    and speed."""
    keys = {'tension': 'max_tension', 'tension_min': 'min_tension',
            'payout': 'max_payout', 'speed': 'speed'}
    return {
        name: [{'date': when.strftime('%Y-%m-%d %H:%M:%S'), 'value': values[key]}
               for when, values in points]
        for name, key in keys.items()
    }


CHART_TIME_FORMATS = ('%Y-%m-%dT%H:%M:%S', '%Y-%m-%dT%H:%M',
                      '%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M')


def parse_chart_time(text, end=False):
    """Read a plots-page time: a date and time, seconds optional (a
    datetime-local input leaves them out when they are zero), or a date
    alone, which means the start of that day, or for the end of a range
    (end=True) the end of it. Raises ValueError when it can't be read."""
    text = text.strip()
    for fmt in CHART_TIME_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            pass
    day = datetime.strptime(text, '%Y-%m-%d')
    return day + timedelta(days=1) if end else day


def chart_overlays(winch, start_date, end_date):
    """What the plots page draws over the readings: the safe working tension
    of the tension member on the winch, the winch's casts in the range (as
    shaded bands), and its recent casts for the cast picker."""
    if winch is None:
        return {'swt': None, 'casts': [], 'cast_choices': []}
    wire = winch.active_wire
    in_range = (Cast.objects.filter(winch=winch, startdate__lt=end_date)
                .filter(Q(enddate__gt=start_date) | Q(enddate__isnull=True))
                .select_related('deploymenttype').order_by('startdate'))
    recent = (Cast.objects.filter(winch=winch, startdate__isnull=False)
              .select_related('deploymenttype').order_by('-startdate')[:100])

    def label(cast):
        return f"{cast.startdate:%Y-%m-%d %H:%M} {cast.deploymenttype or 'Cast'}"

    def url_time(when):
        return when.strftime('%Y-%m-%dT%H:%M:%S') if when else ''

    return {
        'swt': wire.safe_working_tension if wire else None,
        'swt_wire': str(wire) if wire else None,
        'casts': [{'start': url_time(c.startdate), 'end': url_time(c.enddate or min(end_date, datetime.now())),
                   'label': str(c.deploymenttype or 'Cast')} for c in in_range],
        'cast_choices': [{'label': label(c), 'start': url_time(c.startdate), 'end': url_time(c.enddate)}
                         for c in recent],
    }


def charts(request):
    db_connected = True
    error_message = None

    start_date_str = request.GET.get('start_date')
    end_date_str = request.GET.get('end_date')
    winch_id = request.GET.get("winch")

    # Get the selected winch, or use the last winch if none was specified
    try:
        winch = (
            Winch.objects.get(id=int(winch_id))
            if winch_id
            else Winch.objects.last()
        )
    except (Winch.DoesNotExist, ValueError, TypeError):
        winch = Winch.objects.last()

    # Determine the requested date/time range. Problems with it are
    # explained above the chart, which then shows what it can.
    try:
        start_date = parse_chart_time(start_date_str) if start_date_str else None
        end_date = parse_chart_time(end_date_str, end=True) if end_date_str else None
    except ValueError:
        error_message = "Couldn't read the dates asked for, so this shows the last 24 hours."
        start_date = end_date = None

    if start_date is None:
        # Default to the previous 24 hours
        end_date = datetime.utcnow()
        start_date = end_date - timedelta(days=1)
    elif end_date is None:
        # A cast still open: up to now.
        end_date = max(datetime.now(), start_date + timedelta(minutes=1))

    # Make sure the end is after the start
    if end_date <= start_date:
        error_message = "The end wasn't after the start, so this shows one day from the start."
        end_date = start_date + timedelta(days=1)

    # Enforce the maximum date range
    if (end_date - start_date) > timedelta(days=MAX_DAYS):
        error_message = (
            f"Please select a date range of {MAX_DAYS} days or less. "
            f"This shows the first {MAX_DAYS} days."
        )
        end_date = start_date + timedelta(days=MAX_DAYS)

    series = chart_series([])

    # Get chart data
    if winch:
        data_points = get_chart_data(start_date, end_date, winch.id)

        if data_points == 'timeout':
            error_message = (
                "That range took too long to load. "
                "Please select a smaller date range."
            )
        elif data_points is None:
            db_connected = False
        else:
            series = chart_series(data_points)

    data_json_tension = json.dumps(series['tension'])
    data_json_tension_min = json.dumps(series['tension_min'])
    data_json_payout = json.dumps(series['payout'])
    data_json_speed = json.dumps(series['speed'])

    form = DataFilterForm(initial={
        'start_date': start_date.date(),
        'end_date': end_date.date(),
        'winch': winch,
    })

    context = {
        'form': form,
        'data_json_tension': data_json_tension,
        'data_json_tension_min': data_json_tension_min,
        'overlays': chart_overlays(winch, start_date, end_date),
        'data_json_payout': data_json_payout,
        'data_json_speed': data_json_speed,
        'db_connected': db_connected,
        'no_db_connection': not db_connected,
        'start_date': start_date.strftime(
            '%Y-%m-%dT%H:%M:%S'
        ),
        'end_date': end_date.strftime(
            '%Y-%m-%dT%H:%M:%S'
        ),
        'max_days': MAX_DAYS,
        'max_points': MAX_POINTS,
        'winch': winch,
        'error_message': error_message,
    }

    return render(
        request,
        'wwdb/reports/charts.html',
        context
    )


def custom_logout(request):
    logout(request)  # Logs out the user
    return redirect('home')  # Redirects to the homepage

# The home page is a public landing page; everything else requires a login. It may run all day
# on a monitor in a common area: while a cast is happening, that winch's live card
# (wwdb/includes/live_cards.html), and always the board (home_board.py): the cruise, the
# winches, the latest casts and what needs attention, refreshed every minute (home_panels).
# ?display=1: for that monitor, no header or footer and bigger type.
@login_not_required
def home(request):
    return render(request, 'wwdb/home.html', {
        'template_name': 'home.html',
        'winches': live_winches(),
        'stale_seconds': LIVE_STALE_SECONDS,
        'trace_minutes': LIVE_TRACE_MINUTES,
        'only_casting': True,
        'display': request.GET.get('display') == '1',
        **home_board_context(request),
    })


@login_not_required
def home_panels(request):
    """The home page's board on its own, for its refresh every minute."""
    return render(request, 'wwdb/includes/home_panels.html', home_board_context(request))


def home_board_context(request):
    from context_processors import service_health_context
    from wwdb import home_board
    status, _ = read_logger_status()
    return home_board.board(service_health_context(request)['inactive_services'], logger_is_fresh(status))

"""
CASTS
Classes related to create, update, delete, view Cast model
"""

def warn_duplicate_cast_id(request, cast):
    """After saving a cast: warn, without refusing it, if another cast has its cast ID."""
    others = list(cast.same_cast_id().order_by('startdate', 'id')[:3])
    if others:
        when = '; '.join(o.startdate.strftime('%Y-%m-%d %H:%M') if o.startdate else 'no start time'
                         for o in others)
        messages.warning(request, f'Another cast already has the cast ID {cast.cast_id} '
                                  f'(started {when}). It was saved anyway: change it if that was a mistake.')


def caststart(request):
    """Start cast (the header's button). Goes on to the cast's End cast page."""
    form = StartCastForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        cast = form.save(commit=False)
        cast.startcast_get_datetime()  # A blank start time means now.
        cast.get_active_wire()
        cast.save()
        warn_duplicate_cast_id(request, cast)
        return redirect('castend', id=cast.pk)
    return render(request, "wwdb/casts/caststart.html", {'form': form})


def caststartend(request):
    """Add past cast: max tension and payout as entered, or worked out from the logged data
    (save_cast_figures). ?startdate=, ?enddate= and ?winch= fill the form in (a deployment
    the RVSS checks found that has no cast)."""
    initial = {name: request.GET[name] for name in ('startdate', 'enddate', 'winch') if request.GET.get(name)}
    form = StartEndCastForm(request.POST or None, initial=initial)
    if request.method == "POST":
        if form.is_valid():
            cast = form.save(commit=False)
            save_cast_figures(request, cast, form)
            warn_duplicate_cast_id(request, cast)
            return redirect('castreport')
        logger.debug("Cast form errors: %s", form.errors.as_json())
    return render(request, "wwdb/casts/caststartend.html", {'form': form})


# What end of cast works out from the logged readings, beside max tension and payout: they
# hold only for a max tension that came from those readings.
PEAK_FIELDS = ('payoutmaxtension', 'timemaxtension', 'metermaxtension')


def calculated_figures(cast):
    """A copy of the cast with its max tension, payout and the rest worked out from the
    logged data for its winch and times, or None when there are none (or they can't be
    read). Nothing is saved."""
    fresh = copy.copy(cast)
    fresh.get_active_wire()
    fresh.maxtension = fresh.maxpayout = None
    for name in PEAK_FIELDS:
        setattr(fresh, name, None)
    if not (fresh.winch_id and fresh.startdate and fresh.enddate) or not fresh.endcastcal():
        return None
    return fresh if fresh.maxtension is not None else None


def same_figure(a, b):
    return a is not None and b is not None and round(float(a)) == round(float(b))


def save_cast_figures(request, cast, form):
    """Save a cast from Add past cast or Edit cast, its max tension and payout as the form
    left them:
      - untouched, with its winch and times too: as they were (editing the notes changes
        no figures);
      - blank, or untouched while the winch or times changed: worked out from the logged data;
      - typed in: kept. When they're what the logged data gives (the calculator's), so is the
        time, payout and meter mark at max tension; otherwise those are blanked, as unknown.
    The tension member, its length and SWT, the factor of safety and the duration are worked
    out every time."""
    changed = set(form.changed_data)
    figures_typed = bool({'maxtension', 'maxpayout'} & changed) and (
        cast.maxtension is not None or cast.maxpayout is not None)
    times_changed = not cast.pk or bool({'winch', 'startdate', 'enddate'} & changed)
    with transaction.atomic():
        cast.get_active_wire()
        cast.wetendtag, cast.dryendtag = cast.tags_in_force()  # with or without logged data
        if figures_typed or times_changed or cast.maxtension is None:
            fresh = calculated_figures(cast)
            if figures_typed:
                match = (fresh is not None and same_figure(cast.maxtension, fresh.maxtension)
                         and same_figure(cast.maxpayout, fresh.maxpayout))
                for name in PEAK_FIELDS:
                    setattr(cast, name, getattr(fresh, name) if match else None)
            elif fresh is not None:
                for name in ('maxtension', 'maxpayout') + PEAK_FIELDS:
                    setattr(cast, name, getattr(fresh, name))
            elif cast.enddate:
                messages.warning(request, 'No logged readings were found for this winch between the '
                                          'start and end, so max tension and payout are blank.')
        cast.get_cast_duration()
        cast.get_active_length()
        cast.get_active_safeworkingtension()
        cast.get_active_factorofsafety()
        cast.save()


def cast_figures(request):
    """The calculator button on the cast forms (static/js/cast-calculator.js): max tension
    and payout from the logged data for ?winch=, ?startdate= and ?enddate=, as the form has
    them, before saving. JSON: {maxtension, maxpayout} or {error}."""
    form_fields = EditCastForm.base_fields
    try:
        start = form_fields['startdate'].clean(request.GET.get('startdate', ''))
        end = form_fields['enddate'].clean(request.GET.get('enddate', ''))
    except ValidationError:
        return JsonResponse({'error': 'Enter the start and end times first.'})
    winch = Winch.objects.filter(pk=request.GET.get('winch') or 0).first() \
        if (request.GET.get('winch') or '').isdigit() else None
    if winch is None or start is None or end is None:
        return JsonResponse({'error': 'Choose the winch and enter the start and end times first.'})
    if end < start:
        return JsonResponse({'error': 'The end must be after the start.'})
    fresh = calculated_figures(Cast(winch=winch, startdate=start, enddate=end))
    if fresh is None:
        return JsonResponse({'error': f'No logged readings for {winch} between those times.'})
    return JsonResponse({'maxtension': round(float(fresh.maxtension)),
                         'maxpayout': round(float(fresh.maxpayout))})


def cast_end(request):
    last = Cast.objects.order_by('-pk').first()
    if last is None:
        # No casts recorded yet: send the user to start one instead.
        return redirect('caststart')
    return redirect('castend', id=last.pk)


def castend(request, id):
    """End cast. A blank end time means now; then the cast's max tension
    and payout are worked out from the logged data."""
    cast = get_object_or_404(Cast, id=id)
    form = EndCastForm(request.POST or None, instance=cast)
    if request.method == 'POST' and form.is_valid():
        cast = form.save(commit=False)
        cast.endcast_get_datetime()
        cast.save()
        cast.get_active_wire()
        cast.endcastcal()
        cast.get_cast_duration()
        cast.get_active_length()
        cast.get_active_safeworkingtension()
        cast.get_active_factorofsafety()
        cast.save()
        warn_duplicate_cast_id(request, cast)
        cruise_package.refresh_after_cast(cast)
        return redirect('castdetail', pk=cast.pk)
    return render(request, "wwdb/casts/castend.html", {'form': form, 'cast': cast})


@admin_required
def castedit(request, id):
    """Edit cast: max tension and payout as for Add past cast (save_cast_figures). Back to
    the cast's page."""
    cast = get_object_or_404(Cast, id=id)
    form = EditCastForm(request.POST or None, instance=cast)
    if request.method == "POST" and form.is_valid():
        cast = form.save(commit=False)
        save_cast_figures(request, cast, form)
        warn_duplicate_cast_id(request, cast)
        return redirect('castdetail', pk=cast.pk)
    return render(request, "wwdb/casts/castedit.html", {"form": form, "cast": cast})


# Where entering a cast by hand and recalculating were: Add past cast and Edit cast do both.
def castmanualenter(request):
    return redirect('caststartend')


def castmanualedit(request, id):
    return redirect('castedit', id=id)


def castrecalculate(request, pk):
    return redirect('castedit', id=pk)


# Points drawn on a cast's chart.
CAST_CHART_POINTS = 1500


def cast_alarm_setpoint(cast):
    """The alarm setpoint of the winch's latest calibration on or before
    the cast's start (or its latest, for a cast without one), or None."""
    if cast.winch is None:
        return None
    calibrations = cast.winch.calibrations_on(
        cast.startdate.date() if cast.startdate else None).filter(alarmsetpoint__isnull=False)
    latest = calibrations.order_by('date', 'id').last()
    return latest.alarmsetpoint if latest else None


def logging_rate(samples, seconds):
    """How often readings were stored, in words: '1.0 per second' or
    'every 5 s'."""
    if not samples or not seconds:
        return None
    per_second = samples / seconds
    if per_second >= 0.95:
        return f'{per_second:.1f} per second'
    return f'every {seconds / samples:.0f} s'


def cast_chart(cast):
    """The cast's readings from start to end (now, while it is open) for
    its chart, with the sample count and logging rate, or an error."""
    result = {'series': chart_series([]), 'samples': None, 'rate': None, 'error': None}
    if cast.startdate is None or cast.winch is None:
        result['error'] = 'This cast has no start time or winch, so there is no logged data to show.'
        return result
    end = cast.enddate or datetime.now()
    if end <= cast.startdate:
        result['error'] = "The cast's end isn't after its start."
        return result
    points = get_chart_data(cast.startdate, end, cast.winch.id, max_points=CAST_CHART_POINTS)
    if points == 'timeout':
        result['error'] = 'The logged data took too long to load.'
    elif points is None:
        result['error'] = "Can't reach the winch database, so there is no logged data to show."
    else:
        result['series'] = chart_series(points)
        result['samples'] = sum(values['count'] for _, values in points)
        result['rate'] = logging_rate(result['samples'], (end - cast.startdate).total_seconds())
        if not points:
            result['error'] = 'No readings were logged for this winch during the cast.'
    return result


def castdetail(request, pk):
    """A cast's page: its chart from start to end, its figures, and
    (for admins) edit and recalculate."""
    cast = get_object_or_404(
        Cast.objects.select_related('winch', 'wire', 'deploymenttype', 'startoperator', 'endoperator'), pk=pk)
    chart = cast_chart(cast)
    alarm = cast_alarm_setpoint(cast)
    peak = None
    if cast.timemaxtension and cast.maxtension is not None:
        peak = {'date': cast.timemaxtension.strftime('%Y-%m-%d %H:%M:%S'), 'value': cast.maxtension}
    return render(request, "wwdb/casts/castdetail.html", {
        'cast': cast,
        # Where tension was measured on the cast's day (#26)
        'measuring': cast.winch.measuring(cast.startdate.date() if cast.startdate else None)
                           if cast.winch else None,
        # The calibration in force and the sheaves rigged on the cast's day
        'calibration': (cast.winch.calibrations_on(cast.startdate.date() if cast.startdate else None)
                        .filter(date__isnull=False).order_by('date', 'id').last() if cast.winch else None),
        'sheaves': cast.winch.sheave_train(cast.startdate.date() if cast.startdate else None)
                   if cast.winch else [],
        'chart': chart,
        'chart_data': {
            'tension': chart['series']['tension'], 'payout': chart['series']['payout'],
            'swt': cast.safeworkingtension, 'alarm': alarm, 'peak': peak,
            'start': cast.startdate.strftime('%Y-%m-%d %H:%M:%S') if cast.startdate else None,
            'end': (cast.enddate or datetime.now()).strftime('%Y-%m-%d %H:%M:%S'),
        },
        'alarm': alarm,
    })


# What Recalculate from logged data works out again: (field, label).
class CastDelete(AdminRequiredMixin, DeleteView):
    model = Cast
    template_name="wwdb/casts/castdelete.html"
    success_url= reverse_lazy('castreport')

def castenddetail(request, id):
    """The old page shown after End cast: now the cast's own page."""
    return redirect('castdetail', pk=id)

"""
PRECRUISE CONFIGURATION
Classes related to starting a cruise including updating WinchOperators and DeploymentType models
"""

def cruiseconfigurehome(request):
    """Cruises: add, edit and delete cruises, and open each one's report."""
    return render(request, 'wwdb/configuration/cruiseconfiguration.html', {
        'cruises': Cruise.objects.all(),
    })



"""
WINCH WIRE REPORTING
Classes related to winch and wire reporting 
"""

def wirereport(request, pk):
    """The old wire history report: now part of the wire's page."""
    return redirect('wiredetail', pk)

def castreport(request):
    """Casts: the filtered table, with UNOLS report and table downloads
    for the same filters (reports.filter_casts)."""
    form, casts = reports.filter_casts(request.GET)
    open_casts = list(Cast.objects.filter(startdate__isnull=False, enddate__isnull=True)
                      .select_related('winch', 'deploymenttype').order_by('startdate'))
    for cast in open_casts:
        cast.peak_so_far = cast_peak(cast.winch, cast.startdate, datetime.now())[0] if cast.winch else None
    return render(request, 'wwdb/reports/castreport.html', {
        'casts': casts,
        'form': form,
        'open_casts': open_casts,
        'incomplete_casts': [cast for cast in Cast.objects.filter(
            Q(startoperator__is_automatic=True) | Q(endoperator__is_automatic=True))
            .select_related('startoperator', 'endoperator', 'deploymenttype', 'winch').order_by('-startdate')
            if not cast.is_open and cast.missing_details],
        'filtered': any(request.GET.get(name) for name in form.fields),
        'filter_query': request.GET.urlencode(),
    })


def back_to_casts(request, message):
    """Back to the Casts page with the same filters and an error."""
    messages.error(request, message)
    query = request.GET.copy()
    query.pop('format', None)
    return redirect(f"{reverse('castreport')}?{query.urlencode()}" if query else reverse('castreport'))


def unols_report_file(request):
    """The UNOLS tension member wire log for the Casts page's filters, as
    ?format=csv (the default) or pdf: one per tension member the casts are on (several
    in one PDF, or a zip of CSVs)."""
    _, casts = reports.filter_casts(request.GET)
    try:
        unols = reports.unols_reports(casts)
    except reports.ReportError as error:
        return back_to_casts(request, str(error))
    if request.GET.get('format') == 'pdf':
        return report_files.unols_reports_pdf(unols)
    return report_files.unols_reports_csv(unols)


def cast_table_file(request):
    """The Casts page's table, for its filters, as CSV."""
    _, casts = reports.filter_casts(request.GET)
    return report_files.cast_table_csv(reports.headings(reports.CAST_TABLE_COLUMNS),
                                       reports.rows(casts, reports.CAST_TABLE_COLUMNS))


def cruisereport(request, pk):
    """A cruise's report: each winch's casts, figures and downloads."""
    report = reports.cruise_report(get_object_or_404(Cruise, pk=pk))
    nav_path, nav_source = cast_positions.find_file(report.cruise)
    return render(request, "wwdb/reports/cruisereport.html", {
        "cruise": report.cruise,
        "report": report,
        "nav_path": nav_path,
        "nav_source": nav_source,
        "package_root": cruise_package.package_root(),
        "package_written": cruise_package.last_written(report.cruise),
    })


@admin_required
def cruise_package_write(request, pk):
    """POST: write the cruise's report files into the cruise package directory now."""
    cruise = get_object_or_404(Cruise, pk=pk)
    if request.method == 'POST':
        try:
            folder, files = cruise_package.write_cruise(cruise)
        except cruise_package.PackageError as error:
            messages.error(request, str(error))
        else:
            messages.success(request, f'Wrote {len(files)} files to {folder}.')
    return redirect('cruisereport', pk=cruise.pk)


@admin_required
def cruise_positions(request, pk):
    """POST: give the cruise's casts their positions from its one-minute file;
    with a file (one_minute), keep it as the cruise's file first."""
    cruise = get_object_or_404(Cruise, pk=pk)
    if request.method == 'POST':
        report = reports.cruise_report(cruise)
        try:
            if request.FILES.get('one_minute'):
                track = cast_positions.save_upload(cruise, request.FILES['one_minute'])
                placed = cast_positions.set_positions(report.casts, track)
            else:
                placed, track = cast_positions.load_cruise_positions(cruise, report.casts)
        except cast_positions.NavFileError as error:
            messages.error(request, str(error))
        else:
            first, last = (track.times[0], track.times[-1]) if len(track) else (None, None)
            messages.success(request, (
                f'{placed} of {len(report.casts)} casts have positions, from {track.path.name} '
                f'({len(track):,} fixes{f", {first:%Y-%m-%d %H:%M} to {last:%Y-%m-%d %H:%M}" if first else ""}).'
                + ('' if placed == len(report.casts) else
                   ' The rest started outside the track or in a gap of over 3 minutes.')))
    return redirect('cruisereport', pk=cruise.pk)


def cruise_report_file(request, pk):
    """A cruise's report as ?format=csv (the default), pdf or zip (both,
    and a UNOLS report for each tension member used)."""
    report = reports.cruise_report(get_object_or_404(Cruise, pk=pk))
    file_format = request.GET.get('format', 'csv')
    if file_format == 'pdf':
        return report_files.cruise_pdf(report)
    if file_format == 'zip':
        return report_files.cruise_zip(report)
    return report_files.cruise_csv(report)


def cruise_rvss(request, pk):
    """A cruise's RVSS Appendix A checks (rvss_checks): POST starts a run in
    the background; the page shows it running, then each winch's checks,
    the deployments found that have no cast, and the downloads."""
    cruise = get_object_or_404(Cruise, pk=pk)
    if request.method == 'POST':
        if not rvss_checks.start_run(cruise):
            messages.info(request, 'The checks are already running.')
        return redirect('cruise_rvss', pk=cruise.pk)
    status = rvss_checks.read_status(cruise)
    for run in status.get('runs', []):
        for deployment in run['unmatched']:
            deployment['add_url'] = (reverse('caststartend') + '?' + urlencode(
                {'startdate': deployment['start'], 'enddate': deployment['end'], 'winch': run['winch_id']}))
    return render(request, 'wwdb/reports/cruise_rvss.html', {
        'cruise': cruise, 'status': status,
        'running': status.get('state') == 'running',
    })


def cruise_rvss_file(request, pk):
    """A file of the cruise's last RVSS run (?name=), or all of them as a zip."""
    cruise = get_object_or_404(Cruise, pk=pk)
    output = (rvss_checks.run_dir(cruise) / 'output').resolve()
    if rvss_checks.read_status(cruise).get('state') != 'done' or not output.is_dir():
        raise Http404('No finished run.')
    path = request.GET.get('name', '') if request.resolver_match.url_name == 'cruise_rvss_file' else ''
    if not path:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
            for file in sorted(output.rglob('*')):
                if file.is_file():
                    archive.write(file, file.relative_to(output))
        name = ''.join(ch if ch.isalnum() or ch in '-_' else '_' for ch in str(cruise.number))
        return report_files.attachment(buffer.getvalue(), f'{name}_rvss.zip', 'application/zip')
    file = (output / path).resolve()
    if not file.is_file() or output not in file.parents:
        raise Http404('No such file.')
    return FileResponse(open(file, 'rb'), as_attachment=file.suffix != '.svg', filename=file.name)


def since_last_break_test(request):
    """Each active tension member's use since its last break test; ?format=pdf
    for the PDF."""
    summaries = reports.since_last_break_test()
    if request.GET.get('format') == 'pdf':
        return report_files.since_break_test_pdf(summaries)
    return render(request, 'wwdb/reports/since_last_break_test.html', {'summaries': summaries})


def maintenance_due(request):
    """Lubrication, break test and calibration due dates, overdue first; ?format=pdf
    for the PDF."""
    items = reports.maintenance_due()
    if request.GET.get('format') == 'pdf':
        return report_files.maintenance_due_pdf(items, reports.DUE_SOON_DAYS)
    return render(request, 'wwdb/reports/maintenance_due.html', {
        'items': items,
        'soon_days': reports.DUE_SOON_DAYS,
        'break_test_months': reports.BREAK_TEST_INTERVAL_MONTHS,
        'calibration_months': reports.CALIBRATION_INTERVAL_MONTHS,
    })


"""
Postings
"""

def safeworkingtensions(request):
    return render(request, 'wwdb/reports/safeworkingtensions.html',
                  {'postings': reports.safe_working_tensions()})


def safeworkingtensions_file(request):
    return report_files.safe_working_tensions_pdf(reports.safe_working_tensions())


"""
Maintenance
"""

def wirelocationlist(request):
    # Newest first; moves on the same day in the order they were entered.
    wirelocations = WireLocation.with_previous(WireLocation.objects.select_related(
        'wireid', 'winch').order_by('-date', '-id'))

    context = {
        'wirelocations': wirelocations,
        'state_url': reverse('wirelocationadd') + '?action=change',
        }

    return render(request, 'wwdb/inventories/wirelocationlist.html', context=context)

def wirelocationadd(request):
    """Record a tension member move (equipment_history: at the end of its history).
    ?action=store: onto a storage drum (in a state: equipment_state); ?action=retire: retired,
    off any drum; ?action=change (its page's Change state): the state chosen decides;
    otherwise onto a winch. ?wire= and ?winch=: decided by
    the page it was opened from (the wire page, a winch, a refused cast), and locked. Saving
    returns to the wire's page, or the moves list."""
    wire = Wire.objects.filter(pk=request.GET['wire']).first() if request.GET.get('wire', '').isdigit() else None
    winch = Winch.objects.filter(pk=request.GET['winch']).first() if request.GET.get('winch', '').isdigit() else None
    action = request.GET.get('action') if request.GET.get('action') in ('store', 'retire', 'change') else 'install'
    form = WireLocationForm(request.POST or None, action=action, wire=wire, winch=winch)
    if request.method == 'POST' and form.is_valid():
        move = form.save(commit=False)
        move.enteredby = request.user
        with transaction.atomic():
            # The winch's tension member comes off first, so the history never has two on it.
            displaced = form.displaced_move(move)
            if displaced is not None:
                displaced.save()
            move.save()
        if wire:
            return redirect('wiredetail', wire.pk)
        return redirect('wirelocationlist')
    if action == 'change':
        title = f'Change the state of {wire}' if wire else 'Change the state of a tension member'
    elif action == 'store':
        title = f'Move {wire} to a storage drum' if wire else 'Move a tension member to a storage drum'
    elif action == 'retire':
        title = f'Retire {wire}' if wire else 'Retire a tension member'
    else:
        title = f'Put {wire} on a winch' if wire else (f'Put a tension member on {winch}' if winch else
                                                        'Put a tension member on a winch')
    return render(request, 'wwdb/inventories/wirelocationadd.html', {'form': form, 'title': title})


def wirelocationedit(request, id):
    """Correct a move's date (between the moves either side of it), operator or notes."""
    move = get_object_or_404(WireLocation, id=id)
    form = WireLocationForm(request.POST or None, instance=move)
    if request.method == 'POST' and form.is_valid():
        form.save()
        return redirect('wirelocationlist')
    return render(request, "wwdb/inventories/wirelocationedit.html", {'form': form})


@require_http_methods(['POST', 'DELETE'])
def wirelocationdelete(request, id):
    """Undo a tension member move: admins only, and only the latest in its histories."""
    if not request.user.is_superuser:
        return JsonResponse(
            {'success': False,
             'message': 'You must be logged in as an admin to undo a move.'},
            status=403,
        )
    move = get_object_or_404(WireLocation, pk=id)
    return undo_move(move)


def record_page(request, record, *, title, list_name, list_label, rows, edit_name, edit_title,
                delete_name, delete_message, delete_mode=None, can_delete=True, delete_note=''):
    """A maintenance record's page (maintenance/recorddetail.html): its details, with Edit and
    Delete at the top, as on the equipment pages. rows: (label, value, link or None)."""
    return render(request, 'wwdb/maintenance/recorddetail.html', {
        'title': title,
        'crumb': record.date.isoformat() if record.date else 'No date',
        'list_url': reverse(list_name), 'list_label': list_label,
        'rows': rows,
        'edit_url': reverse(edit_name, args=[record.pk]), 'edit_title': edit_title,
        'delete_url': reverse(delete_name, args=[record.pk]) if can_delete else None,
        'delete_message': delete_message, 'delete_mode': delete_mode, 'delete_note': delete_note,
    })


def wire_link(wire):
    """A tension member as a details row's value and link."""
    return (str(wire), reverse('wiredetail', args=[wire.pk])) if wire else ('', None)


def winch_link(winch):
    return (str(winch), reverse('winchdetail', args=[winch.pk])) if winch else ('', None)


def cutbackreterminationdetail(request, pk):
    cut = get_object_or_404(CutbackRetermination.objects.select_related('wire', 'terminationtype'), pk=pk)
    return record_page(
        request, cut, title=f'{cut.get_end_display()} cutback {cut.date or ""}'.strip(),
        list_name='cutbackreterminationlist', list_label='Cutbacks/reterminations',
        rows=[('Date', cut.date, None), ('Tension member', *wire_link(cut.wire)),
              ('Operator', cut.operator, None), ('End cut', cut.get_end_display(), None),
              ('Wet end tag', f'{cut.wetendtag} m' if cut.wetendtag is not None else '', None),
              ('Dry end tag', f'{cut.dryendtag} m' if cut.dryendtag is not None else '', None),
              ('Length after', f'{cut.lengthaftercutback} m' if cut.lengthaftercutback is not None else '', None),
              ('Termination', cut.terminationtype or '', None),
              ('Resets the cast count', 'Yes' if cut.resets_cast_count else 'No', None),
              ('Notes', cut.notes, None)],
        edit_name='cutbackreterminationedit', edit_title='Edit cutback/retermination',
        delete_name='cutbackreterminationdelete',
        delete_message='Delete this cutback? The tension member\'s length and tags go back to the cutback before it.')


def breaktestdetail(request, pk):
    test = get_object_or_404(Breaktest.objects.select_related('wire'), pk=pk)
    return record_page(
        request, test, title=f'Break test {test.date or ""}'.strip(),
        list_name='breaktestlist', list_label='Break tests',
        rows=[('Date', test.date, None), ('Tension member', *wire_link(test.wire)),
              ('Operator', test.operator, None),
              ('Tested breaking load', f'{test.testedbreakingload} lbf' if test.testedbreakingload is not None else '', None),
              ('Report', 'View PDF' if test.pdf_file else '', test.pdf_file.url if test.pdf_file else None),
              ('Notes', test.notes, None)],
        edit_name='breaktestedit', edit_title='Edit break test',
        delete_name='breaktestdelete',
        delete_message='Delete this break test? The tension member\'s breaking load goes back to the test before it.')


def lubricationdetail(request, pk):
    lube = get_object_or_404(Lubrication.objects.select_related('wire', 'lubricationtype'), pk=pk)
    marks = (f'{lube.lubestartmetermark} to {lube.lubeendmetermark} m'
             if lube.lubestartmetermark is not None and lube.lubeendmetermark is not None else '')
    return record_page(
        request, lube, title=f'Lubrication {lube.date or ""}'.strip(),
        list_name='lubricationlist', list_label='Lubrications',
        rows=[('Date', lube.date, None), ('Tension member', *wire_link(lube.wire)),
              ('Operator', lube.operator, None), ('Lubrication type', lube.lubricationtype or '', None),
              ('Meter marks', marks, None),
              ('Length lubed', f'{lube.lubelength} m' if lube.lubelength is not None else '', None),
              ('Notes', lube.notes, None)],
        edit_name='lubricationedit', edit_title='Edit lubrication',
        delete_name='lubricationdelete',
        delete_message='Delete this lubrication? When the tension member is next due goes back to the one before it.')


def wirelocationdetail(request, pk):
    """A transfer: a tension member move. Only the latest move can be undone (equipment_history)."""
    move = get_object_or_404(WireLocation.objects.select_related('wireid', 'winch', 'enteredby'), pk=pk)
    previous = WireLocation.with_previous([move])[0].previous
    refusal = equipment_history.undo_refusal(move, move.histories())
    rows = [('Date', move.date, None), ('Tension member', *wire_link(move.wireid)),
            ('Operator', move.operator, None),
            ('From', *(winch_link(previous.winch) if previous and previous.winch_id
                       else (previous.place if previous else 'Nowhere (its first transfer)', None))),
            ('To', *(winch_link(move.winch) if move.winch_id else (move.place, None)))]
    if move.state == OUT_FOR_SERVICE:
        rows += [('Sent by', move.sent_by, None), ('Expected back', move.expected_return, None)]
    rows += [('Entered by', move.enteredby or '', None), ('Notes', move.notes, None)]
    return record_page(
        request, move, title=f'Transfer {move.date or ""}'.strip(),
        list_name='wirelocationlist', list_label='Transfers', rows=rows,
        edit_name='wirelocationedit', edit_title='Edit transfer',
        delete_name='wirelocationdelete', delete_mode='ajax', can_delete=not refusal,
        delete_message='Undo this transfer? Record it again if it was right.',
        delete_note=refusal if refusal and request.user.is_superuser else '')


def undo_move(move):
    """Delete `move` if it's the latest in its histories (equipment_history), else 409 saying why."""
    refusal = equipment_history.undo_refusal(move, move.histories())
    if refusal:
        return JsonResponse({'success': False, 'message': refusal}, status=409)
    move.delete()
    return HttpResponse()


def undoable(moves, equipment):
    """The pks among `moves` (every move of their equipment) that can be undone now: each
    equipment's latest move, if it's also the latest in its other histories. `equipment`
    gives a move's equipment id."""
    latest = {}
    for move in moves:
        key = equipment(move)
        if key not in latest or equipment_history.order_key(move) > equipment_history.order_key(latest[key]):
            latest[key] = move
    return {move.pk for move in latest.values() if not equipment_history.undo_refusal(move, move.histories())}


def cruise_openvdm_cruises(request):
    """For the cruise form's "Fill in from OpenVDM" (JSON): OpenVDM's cruises, the current one
    first, each marked if WireLog has a cruise with that ID."""
    try:
        current = openvdm.current_cruise()
        ids = openvdm.cruise_ids()
    except openvdm.OpenVDMError as problem:
        return JsonResponse({'error': str(problem)})  # expected at times (no address, no network)
    known = set(Cruise.objects.values_list('number', flat=True))
    order = ([current.number] if current else []) + [i for i in ids if not current or i != current.number]
    return JsonResponse({'cruises': [{'id': i, 'current': bool(current) and i == current.number,
                                      'in_wirelog': i in known} for i in order]})


def cruise_openvdm_config(request):
    """For the cruise form (JSON): the fields OpenVDM has for cruise ?id=, by form field."""
    try:
        found = openvdm.cruise(request.GET.get('id', ''))
    except openvdm.OpenVDMError as problem:
        return JsonResponse({'error': str(problem)})  # expected at times (no address, no network)
    fields = {name: value.isoformat() if hasattr(value, 'isoformat') else value
              for name, value in found.initial().items()}
    return JsonResponse({'fields': fields})


def cruise_form_extra():
    """The cruise form's "Fill in from OpenVDM" panel, when an OpenVDM address is set."""
    return {'openvdm_url': settings.OPENVDM_URL} if settings.OPENVDM_URL else {}


def cruiseadd(request):
    return _save_form(request, CruiseForm, 'Add cruise', 'cruiseconfigurehome', extra=cruise_form_extra())

def cruiseedit(request, id):
    cruise = get_object_or_404(Cruise, pk=id)
    return _save_form(request, CruiseForm, 'Edit cruise', 'cruiseconfigurehome', instance=cruise,
                      extra=cruise_form_extra())

def wireropedataadd(request):
    return add_object(request, WireRopeDataForm, 'Add wire type', 'wireropedatalist')

def wireropedataedit(request, id):
    return edit_object(request, WireRopeData, id, WireRopeDataForm, 'Edit wire type', 'wireropedatalist')

def wirelist(request):
    """Tension members: ID, type, length, where each one is now, and the
    maintenance (lubrication, break test) overdue or due soon
    (reports.DUE_SOON_DAYS). Retired ones only with ?retired=1."""
    show_retired = request.GET.get('retired') == '1'
    wires = Wire.objects.select_related('wirerope')
    retired = wires.filter(status=False)
    shown = list(wires if show_retired else wires.exclude(status=False))
    today = date.today()
    for wire in shown:
        items = reports.wire_due_items(wire, today) if wire.status is not False else []
        wire.maintenance = [item for item in items if item.status in ('overdue', 'soon')]
        wire.next_due = min((item.due for item in items if item.due), default=None)
    return render(request, 'wwdb/inventories/wirelist.html', {
        'wires': shown,
        'show_retired': show_retired,
        'retired_count': retired.count(),
    })

def wireropedatalist(request):
    """Setup › Wire types: a name opens the wire type's page (wireropedetail)."""
    return render(request, 'wwdb/inventories/wireropedatalist.html',
                  {'wireropes': WireRopeData.objects.order_by('name')})


def wireropedetail(request, pk):
    """One wire type: its details, with Edit and Delete as on the equipment pages, and the
    tension members of it."""
    rope = get_object_or_404(WireRopeData, pk=pk)
    return render(request, 'wwdb/inventories/wireropedetail.html', {
        'rope': rope, 'wires': rope.wire_set.select_related('factorofsafety').order_by('nsfid')})



@require_POST
def wireropedatadelete(request, id):
    """Admins only, and refused (with a message) while tension members are of this type."""
    return admin_table_delete(request, WireRopeData, id, 'wire type')

"""
WIRES
Classes related to create, update, view Wire model
"""

def wiredetail(request, pk):
    """One tension member: where it is, its length and strength, how much
    it has been used, and its move, cutback, break test and lubrication
    history."""
    wire = get_object_or_404(Wire.objects.select_related(
        'wirerope', 'factorofsafety'), pk=pk)
    cutback = wire.active_wire_cutback
    casts = Cast.objects.filter(wire=wire).select_related('winch', 'deploymenttype')
    # Casts are counted from the latest cutback that resets the count.
    count_reset = wire.last_cast_count_reset
    casts_since_cutback = None
    if count_reset and count_reset.date:
        casts_since_cutback = casts.filter(
            startdate__gte=datetime.combine(count_reset.date, dt_time.min)).count()
    location = wire.active_wire_location
    return render(request, 'wwdb/inventories/wiredetail.html', {
        'wire': wire,
        'location': location,
        'cutback': cutback,
        'break_test': wire.active_break_test,
        'cast_count': casts.count(),
        'casts_since_cutback': casts_since_cutback,
        'count_reset': count_reset,
        'recent_casts': casts.order_by('-startdate')[:10],
        'state': wire.state,
        'moves': WireLocation.with_previous(wire.wirelocation_set.select_related('winch', 'enteredby')
                     .order_by('-date', '-id')),
        'cutbacks': wire.wire_cutback_retermination.select_related('terminationtype')
                        .order_by('-date', '-id'),
        'break_tests': wire.wire_break_test.order_by('-date', '-id'),
        'lubrications': Lubrication.objects.filter(wire=wire).select_related('lubricationtype').order_by('-date', '-id'),
        'lubrication_due': LubricationDue(wire) if wire.status else None,
        'wire_pool_interval': LUBRICATION_INTERVAL_MONTHS,
        'state_url': reverse('wirelocationadd') + f'?wire={wire.pk}&action=change',
        'min_factor_of_safety': MIN_FACTOR_OF_SAFETY,
        'cutback_url': reverse('cutbackreterminationadd') + f'?wire={wire.pk}',
        'lubrication_url': reverse('lubricationadd') + f'?wire={wire.pk}',
        'breaktest_url': reverse('breaktestadd') + f'?wire={wire.pk}',
    })


def wireedit(request, id):
    """Edit details (the tension member page's dialog)."""
    wire = get_object_or_404(Wire, id=id)
    form = WireEditForm(request.POST or None, instance=wire)
    if request.method == 'POST' and form.is_valid():
        form.save()
        return redirect('wiredetail', wire.pk)
    return render(request, "wwdb/inventories/wireedit.html", {
        'form': form,
        'wire': wire,
        # Recorded elsewhere, so shown, not edited.
        'move': wire.active_wire_location,
        'cutback': wire.active_wire_cutback,
        'break_test': wire.active_break_test,
        'move_url': reverse('wirelocationadd') + f'?wire={wire.pk}&action=change',
        'cutback_url': reverse('cutbackreterminationadd') + f'?wire={wire.pk}',
        'breaktest_url': reverse('breaktestadd') + f'?wire={wire.pk}',
    })

def wireadd(request):
    if request.method == "POST":
        form = WireAddForm(request.POST, request.FILES)

        if form.is_valid():
            try:
                with transaction.atomic():
                    # Save the new wire
                    wire = form.save()

                    # Create its initial location history record
                    winch, state = form.cleaned_data['winch']
                    WireLocation.objects.create(
                        date=date.today(),
                        enteredby=request.user if request.user.is_authenticated else None,
                        wireid=wire, winch=winch, state=state, notes='')

                    # Create the initial cutback/retermination record
                    wetendtag = round(form.cleaned_data['wetendtag'])

                    cutback = CutbackRetermination(
                        wire=wire,
                        wetendtag=wetendtag,
                        dryendtag=wire.dryendtag,
                        date=date.today(),
                        notes='Initial wire setup'
                    )

                    cutback.submit_length()
                    cutback.save()

                    # Create initial breaktest record if a value was entered
                    testedbreakingload = form.cleaned_data.get(
                        'initial_testedbreakingload'
                    )

                    if testedbreakingload is not None:
                        Breaktest.objects.create(
                            wire=wire,
                            date=date.today(),
                            testedbreakingload=testedbreakingload,
                            notes='Initial wire setup'
                        )

            except Exception:
                logger.exception("Error while adding wire")
                raise

            return redirect('wirelist')

    else:
        form = WireAddForm()

    context = {
        'form': form
    }

    return render(request, "wwdb/inventories/wireadd.html", context)

@require_POST
def wiredelete(request, id):
    """Delete a tension member nothing refers to: one with casts, moves or maintenance
    records is retired instead."""
    return admin_table_delete(request, Wire, id, 'tension member')

"""
WINCHES
Classes related to create, update, view Winch model
"""
def admin_table_delete(request, model, pk, noun):
    """Delete one row from a configuration table, for admins only.

    The table rows send these deletes through HTMX. A refusal comes back as
    JSON with a message, which static/js/delete-modal.js shows to the user.
    """
    if not request.user.is_superuser:
        return JsonResponse(
            {'success': False,
             'message': f'You must be logged in as an admin to delete this {noun}.'},
            status=403,
        )

    obj = get_object_or_404(model, pk=pk)
    # Records pointing at it (the database would refuse too, but SQLite
    # only says so when the change is committed).
    in_use = any(
        rel.related_model._default_manager.filter(**{rel.field.name: obj}).exists()
        for rel in obj._meta.related_objects if rel.one_to_many or rel.one_to_one)
    try:
        if in_use:
            raise IntegrityError
        obj.delete()
    except IntegrityError:
        # Casts and other records point at this row, and the database
        # refuses to leave them pointing at nothing.
        return JsonResponse(
            {'success': False,
             'message': f'This {noun} cannot be deleted because other records '
                        f'in the database, such as casts, use it.'},
            status=409,
        )
    return HttpResponse()


def openvdm_integration():
    """Setup › Integrations' OpenVDM card: whether it's in place (the address answers, the
    cruise package folder is there and writable) and its settings from .env."""
    url, package = settings.OPENVDM_URL, settings.WIRELOG_CRUISE_PACKAGE_DIR
    connection = url_problem = ''
    if url:
        try:
            current = openvdm.current_cruise()
            connection = (f'Answering: its current cruise is {current.number}.'
                          if current and current.number else 'Answering.')
        except openvdm.OpenVDMError as error:
            url_problem = f"Can't be reached: {error}"
    package_problem = ''
    if package:
        if not os.path.isdir(package):
            package_problem = 'Not found.'
        elif not os.access(package, os.W_OK):
            package_problem = "WireLog can't write to it."
    problems = [p for p in (url_problem, package_problem and f'Cruise package folder: {package_problem}') if p]
    if problems:
        status, status_text = 'problem', 'Problem'
    elif url or package:
        status, status_text = 'ok', 'In place'
    else:
        status, status_text = 'off', 'Not set up'
    return {
        'name': 'OpenVDM',
        'purpose': "Fills cruises in from the ship's OpenVDM, and leaves each cruise's report files "
                   'for an OpenVDM collection system transfer to collect.',
        'status': status, 'status_text': status_text,
        # (label, .env variable, value, problem, note)
        'settings': [
            ('Address', 'OPENVDM_URL', url, url_problem, connection),
            ('Request timeout', 'OPENVDM_TIMEOUT', f'{settings.OPENVDM_TIMEOUT:g} s', '', ''),
            ('Cruise package folder', 'WIRELOG_CRUISE_PACKAGE_DIR', package, package_problem, ''),
        ],
    }


def grafana_integration():
    """Setup › Integrations' Grafana Live card: its settings from .env, and how the logger is
    getting on sending to it, from the logger's status file (WireLog doesn't ask Grafana)."""
    from .grafana_live import channel_part
    url = os.environ.get('GRAFANA_LIVE_URL', '').strip()
    stream = os.environ.get('GRAFANA_LIVE_STREAM', '').strip() or 'wirelog'
    token_file = os.environ.get('GRAFANA_TOKEN_FILE', '').strip()
    token_set = bool(os.environ.get('GRAFANA_API_TOKEN', '').strip())
    file_problem = ''
    if token_file:
        path = pathlib.Path(os.path.expanduser(token_file))
        path = path if path.is_absolute() else settings.BASE_DIR / path
        if not path.is_file():
            file_problem = 'Not found.'
        elif not path.stat().st_size:
            file_problem = 'Empty.'
    has_token = token_set or (token_file and not file_problem)
    winch = Winch.objects.filter(udp_streams__enabled=True).order_by('name').first()
    example = f'stream/{channel_part(stream)}/{channel_part(winch.name) if winch else "<winch name>"}'

    logger_status, _ = read_logger_status()
    sending = logger_status.get('grafana_live') if logger_is_fresh(logger_status) else None
    problem = activity = None
    if not url:
        status, status_text = 'off', 'Not set up'
    elif not logger_is_fresh(logger_status):
        status, status_text = 'unknown', 'Unknown'
        problem = "The logger isn't running, so nothing is being sent: see System › Logging status."
    elif sending is None:
        status, status_text = 'problem', 'Problem'
        problem = ('The logger has no token: set GRAFANA_TOKEN_FILE or GRAFANA_API_TOKEN.' if not has_token
                   else "The logger isn't sending: restart it to apply .env.")
    else:
        activity = [
            ('Sent', f"{sending.get('sent', 0):,} reading{'' if sending.get('sent', 0) == 1 else 's'}"
                     + (f", the last at {sending['last_sent'].replace('T', ' ')}" if sending.get('last_sent') else '')),
            ('Dropped', f"{sending.get('dropped', 0):,}"),
        ]
        if sending.get('last_error'):
            status, status_text = 'problem', 'Problem'
            problem = f"Grafana refused or couldn't be reached: {sending['last_error']}"
        else:
            status, status_text = 'ok', 'In place'
    return {
        'name': 'Grafana Live',
        'purpose': "The logger sends every reading it receives to Grafana Live, for real-time "
                   'Grafana dashboards. Counts are since the logger last started.',
        'status': status, 'status_text': status_text, 'problem': problem, 'activity': activity,
        # (label, .env variable, value, problem, note)
        'settings': [
            ('Address', 'GRAFANA_LIVE_URL', url, '', ''),
            ('Stream', 'GRAFANA_LIVE_STREAM', stream, '', f'Each winch is a channel, e.g. {example}'),
            ('Token file', 'GRAFANA_TOKEN_FILE', token_file, file_problem, ''),
            ('Token', 'GRAFANA_API_TOKEN', 'Set' if token_set else '', '',
             'Not shown. The token file is used when both are set.' if token_set else ''),
        ],
    }


def integrations(request):
    """Setup › Integrations: a card for each tool WireLog works with, saying whether it's in
    place and showing its settings. They're set in .env, so read-only here."""
    return render(request, 'wwdb/configuration/integrations.html',
                  {'integrations': [openvdm_integration(), grafana_integration()]})


def sitesettings(request):
    """Setup › Vessel: what reports say about the vessel. Admins edit it in the dialog
    (sitesettingsedit)."""
    return render(request, 'wwdb/configuration/sitesettings.html', {'vessel': SiteSettings.load()})


def sitesettingsedit(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    return _save_form(request, SiteSettingsForm, 'Edit vessel', 'sitesettings',
                      instance=SiteSettings.load())


def winchlist(request):
    """Winches, with whether each one's logger is listening now (as on the
    winch's page), its last packet and a summary of its logging settings.
    Edit opens the winch's page."""
    logger_status, _ = read_logger_status()
    winches = list(Winch.objects.prefetch_related('udp_streams'))
    for winch in winches:
        statuses = [stream_status(stream, logger_status) for stream in winch.udp_streams.all()]
        winch.listening = winch_listening(statuses, logger_status)
        winch.last_packet = latest_packet_age(statuses)
        # The tension member installed now, and the move that put it there
        winch.installed = winch.active_wire
        winch.installed_since = (WireLocation.previous_for(winch.installed, None).date
                                 if winch.installed else None)
    return render(request, 'wwdb/configuration/winchlist.html', {'winches': winches})


def winchdetail(request, pk):
    """One winch: its details, UDP streams and logging settings together."""
    return render_winch_page(request, get_object_or_404(Winch, pk=pk))


def render_winch_page(request, winch, logging_form=None):
    logger_status, logger_active = read_logger_status()
    wire = winch.active_wire
    d = wire.wirerope.diameter if wire and wire.wirerope_id else None
    sheaves = winch.sheave_train()
    for sheave in sheaves:  # D/d with the tension member on the drum now
        sheave.d_ratio = float(sheave.tread_diameter / d) if d else None
    statuses = [stream_status(stream, logger_status)
                for stream in winch.udp_streams.all()]
    if logging_form is None:
        logging_form = WinchLoggingForm(instance=winch)
    if not request.user.is_superuser:
        for field in logging_form.fields.values():
            field.disabled = True
    return render(request, 'wwdb/configuration/winchdetail.html', {
        'winch': winch,
        'wire': winch.active_wire,
        'stream_statuses': statuses,
        'listening': winch_listening(statuses, logger_status),
        'last_packet': latest_packet_age(statuses),
        'last_written': max((s['runtime'].get('last_written') or '' for s in statuses),
                            default='') or None,
        'last_error': next((s['runtime']['last_error'] for s in statuses
                            if s['runtime'].get('last_error')), None),
        'logger_status': logger_status,
        'logger_active': logger_active,
        'logging_form': logging_form,
        'stream_add_url': reverse('udpstream_add') + f'?winch={winch.pk}',
        'load_cell': winch.load_cell_on(),
        'measuring_point': winch.measuring_point(),
        'sheave_assign_url': reverse('sheavemove_add') + f'?winch={winch.pk}',
        'sheave_add_url': reverse('sheave_add') + f'?winch={winch.pk}',
        'sheaves': sheaves,
        'state': winch.state,
        'state_url': reverse('winchmove_add') + f'?winch={winch.pk}',
        'state_moves': winch.state_moves.select_related('enteredby').order_by(F('date').desc(nulls_last=True), '-id'),
        'undoable': undoable(winch.state_moves.all(), lambda move: move.winch_id),
    }, status=400 if logging_form.errors else 200)


def winchmove_add(request):
    """Change a winch's state (equipment_state), from its page (?winch=, locked): what's on it
    goes with it. Saving returns to the winch page."""
    winch = Winch.objects.filter(pk=request.GET['winch']).first() if request.GET.get('winch', '').isdigit() else None
    form = WinchMoveForm(request.POST or None, initial={'date': date.today()}, winch=winch)
    if request.method == 'POST' and form.is_valid():
        move = form.save(commit=False)
        move.enteredby = request.user
        move.save()
        return redirect('winchdetail', move.winch_id)
    return render(request, 'wwdb/edit_form.html', {
        'form': form, 'title': f'Change the state of {winch}' if winch else 'Change a winch\'s state',
        'cancel_url': reverse('winchdetail', args=[winch.pk]) if winch else reverse('winchlist')})


@admin_required
def winchmove_edit(request, pk):
    """Correct a winch state move's date (between the moves either side of it) or notes."""
    move = get_object_or_404(WinchMove, pk=pk)
    return _save_form(request, WinchMoveForm, 'Edit winch state', reverse('winchdetail', args=[move.winch_id]),
                      instance=move)


@require_http_methods(['POST', 'DELETE'])
def winchmove_delete(request, pk):
    """Undo a winch state move: admins only, and only its latest."""
    if not request.user.is_superuser:
        return JsonResponse({'success': False, 'message': 'You must be logged in as an admin to undo a move.'},
                            status=403)
    return undo_move(get_object_or_404(WinchMove, pk=pk))

@admin_required
def winchtableadd(request):
    return add_object(request, WinchTableForm, 'Add winch', 'winchlist')

@require_http_methods(['POST', 'DELETE'])
def winchtabledelete(request, winch_pk):
    return admin_table_delete(request, Winch, winch_pk, 'winch')

@admin_required
def winchtableedit(request, winch_pk):
    return edit_object(request, Winch, winch_pk, WinchTableForm, 'Edit winch',
                       'winchlist')



"""
WINCH OPERATORS
Classes related to create, update, view WinchOperators model
"""

def name_list(request, model, noun, add, edit, delete, used_for):
    """A Setup page listing choices that are just a name
    (configuration/namelist.html)."""
    return render(request, 'wwdb/configuration/namelist.html', {
        'items': model.objects.order_by('name'), 'noun': noun, 'used_for': used_for,
        'add_name': add, 'edit_name': edit, 'delete_name': delete})


def terminationtypelist(request):
    return name_list(request, TerminationType, 'termination type', 'terminationtypeadd',
                     'terminationtypeedit', 'terminationtypedelete',
                     "the choices for a cutback or retermination's termination")

def terminationtypeadd(request):
    return add_object(request, TerminationTypeForm, 'Add termination type', 'terminationtypelist')

def terminationtypeedit(request, pk):
    return edit_object(request, TerminationType, pk, TerminationTypeForm, 'Edit termination type',
                       'terminationtypelist')

@require_http_methods(['POST', 'DELETE'])
def terminationtypedelete(request, pk):
    return admin_table_delete(request, TerminationType, pk, 'termination type')


def lubricationtypelist(request):
    return name_list(request, LubricationType, 'lubrication type', 'lubricationtypeadd',
                     'lubricationtypeedit', 'lubricationtypedelete',
                     "the choices for a lubrication's lubricant")

def lubricationtypeadd(request):
    return add_object(request, LubricationTypeForm, 'Add lubrication type', 'lubricationtypelist')

def lubricationtypeedit(request, pk):
    return edit_object(request, LubricationType, pk, LubricationTypeForm, 'Edit lubrication type',
                       'lubricationtypelist')

@require_http_methods(['POST', 'DELETE'])
def lubricationtypedelete(request, pk):
    return admin_table_delete(request, LubricationType, pk, 'lubrication type')

def operatorlist(request):
    return render(request, 'wwdb/configuration/operatorlist.html', {'winchoperator': WinchOperator.objects.all()})

def operatortableadd(request):
    return add_object(request, WinchOperatorTableForm, 'Add operator', 'operatorlist')

@require_http_methods(['POST', 'DELETE'])
def operatortabledelete(request, winchoperator_pk):
    if WinchOperator.objects.filter(pk=winchoperator_pk, is_automatic=True).exists():
        return JsonResponse({'success': False,
                             'message': "Winch Wench is WireLog's own operator, for automatic casts: it can't be deleted."},
                            status=400)
    return admin_table_delete(request, WinchOperator, winchoperator_pk, 'operator')

def operatortableedit(request, winchoperator_pk):
    get_object_or_404(WinchOperator, pk=winchoperator_pk, is_automatic=False)
    return edit_object(request, WinchOperator, winchoperator_pk, WinchOperatorTableForm, 'Edit operator',
                       'operatorlist')





class OperatorAdd(CreateView):
    model = WinchOperator
    template_name="wwdb/configuration/operatoradd.html"
    fields=['name','status']



"""
CALIBRATIONS
Classes related to calibrations
"""

class CalibrationDelete(AdminRequiredMixin, DeleteView):
    model = Calibration
    template_name="wwdb/maintenance/calibrationdelete.html"
    success_url= reverse_lazy('calibrationlist')

def linear_fit(points):
    """Least-squares line through (x, y) points: slope, intercept and R²,
    or None with fewer than two distinct x values."""
    if len(points) < 2:
        return None
    n = len(points)
    sx = sum(x for x, _ in points)
    sy = sum(y for _, y in points)
    sxx = sum(x * x for x, _ in points)
    sxy = sum(x * y for x, y in points)
    denominator = n * sxx - sx * sx
    if denominator == 0:
        return None
    slope = (n * sxy - sx * sy) / denominator
    intercept = (sy - slope * sx) / n
    mean_y = sy / n
    ss_tot = sum((y - mean_y) ** 2 for _, y in points)
    ss_res = sum((y - (slope * x + intercept)) ** 2 for x, y in points)
    r_squared = 1 - ss_res / ss_tot if ss_tot else 1.0
    return {'slope': slope, 'intercept': intercept, 'r_squared': r_squared,
            # For showing the equation: "+ 12.3" or "− 12.3".
            'sign': '+' if intercept >= 0 else '−', 'abs_intercept': abs(intercept)}


def calibrationdetail(request, pk):
    """One calibration: its details and setpoints, the three sets of
    readings with each one's error (flagged when outside the monitoring
    accuracy), and the standard curve of the calibration verification."""
    calibration = get_object_or_404(
        Calibration.objects.select_related('wire', 'winch'), id=pk)
    accuracy = calibration.tensionmonitoringaccuracy

    def readings(model):
        rows = list(model.objects.filter(calibration=calibration).order_by('id'))
        for row in rows:
            try:
                applied = float(row.appliedload)
                tension = float(row.loadcelltension)
                row.error_lbs = tension - applied
                row.error_pct = row.error_lbs / applied * 100 if applied else None
            except (TypeError, ValueError):
                row.error_lbs = row.error_pct = None
            row.out_of_tolerance = (accuracy is not None and row.error_pct is not None
                                    and abs(row.error_pct) > accuracy)
        return rows

    # Not 'sections': that name is the header menu's (navigation.section_nav).
    reading_sections = [
        ('Tension verification', 'Before calibrating: how far the load cell reads from the applied load.',
         readings(TensionVerification)),
        ('Tension calibration', 'The loads applied while calibrating.',
         readings(TensionCalibration)),
        ('Calibration verification', 'After calibrating: the readings the standard curve is drawn from.',
         readings(CalibrationVerification)),
    ]
    curve_points = [(float(r.appliedload), float(r.loadcelltension)) for r in reading_sections[2][2]
                    if r.appliedload is not None and r.loadcelltension is not None]
    return render(request, 'wwdb/maintenance/calibrationdetail.html', {
        'calibration': calibration,
        'reading_sections': reading_sections,
        'out_of_tolerance': sum(r.out_of_tolerance for _, _, rows in reading_sections for r in rows),
        'fit': linear_fit(curve_points),
        'curve_points': curve_points,
    })

def calibration_readings(request, calibration, new):
    """The readings editor, shared by step 2 of adding a calibration (new:
    empty rows to fill in) and Edit readings (the saved readings, each of
    which can be removed). Saving goes to the calibration's page."""
    kinds = [
        ('tv1', 'Tension verification', 'Before calibrating: load the cell and record what it reads.',
         TensionVerificationFormSet, TensionVerification),
        ('tc1', 'Tension calibration', 'The loads applied while calibrating.',
         TensionCalibrationFormSet, TensionCalibration),
        ('cv1', 'Calibration verification', 'After calibrating: the readings the standard curve is drawn from.',
         CalibrationVerificationFormSet, CalibrationVerification),
    ]
    sections = []
    for prefix, title, description, formset_class, model in kinds:
        queryset = model.objects.none() if new else model.objects.filter(calibration=calibration).order_by('id')
        formset = formset_class(request.POST or None, queryset=queryset, prefix=prefix)
        sections.append({'prefix': prefix, 'title': title, 'description': description, 'formset': formset})

    if request.method == 'POST' and all(s['formset'].is_valid() for s in sections):
        with transaction.atomic():
            for section in sections:
                formset = section['formset']
                for reading in formset.save(commit=False):
                    reading.calibration = calibration
                    reading.save()
                for reading in formset.deleted_objects:
                    reading.delete()
        return redirect('calibrationdetail', pk=calibration.pk)

    return render(request, 'wwdb/maintenance/calibrationreadings.html', {
        'calibration': calibration,
        'reading_sections': sections,  # Not 'sections': the header menu's.
        'new': new,
    })


def calibrationedit(request, pk):
    """Edit readings, from the calibration's page."""
    return calibration_readings(request, get_object_or_404(Calibration, id=pk), new=False)


def calibrationlist(request):
    calibrations=Calibration.objects.select_related('wire', 'winch').order_by('-date', '-id')
    context={
        'calibrations': calibrations,
        }
    return render(request, 'wwdb/maintenance/calibrationlist.html', context)

def calibrationlogsheet(request, pk):
    """Step 2 of adding a calibration: its readings."""
    return calibration_readings(request, get_object_or_404(Calibration, id=pk), new=True)


def calibrationworksheet(request):

    form = CalibrationWorksheetForm(request.POST or None)

    if request.method == 'POST':
        if form.is_valid():
            obj = form.save(commit=False)  
            obj.worksheet_calculation()
            obj.save()
            return redirect('calibrationlogsheet', pk=obj.id)

    context = {
        'form':form,
    }

    return render(request, "wwdb/maintenance/calibrationworksheet.html", context)

def calibrationeditdetails(request, pk):
    calibration = get_object_or_404(Calibration, pk=pk)
    form = CalibrationWorksheetForm(request.POST or None, instance=calibration)

    if request.method == 'POST':
        if form.is_valid():
            obj = form.save(commit=False)
            obj.worksheet_calculation()
            obj.save()
            return redirect('calibrationdetail', pk=obj.id)

    context = {
        'form': form,
        'calibration': calibration,
    }

    return render(request, "wwdb/maintenance/calibrationeditdetails.html", context)

"""
DEPLOYMENTS 
Classes related to create, update, view DeploymentType model
"""
def deploymentlist(request):
    return render(request, 'wwdb/configuration/deploymentlist.html', {'deployment': DeploymentType.objects.all()})

def deploymenttableadd(request):
    return add_object(request, DeploymentTableForm, 'Add deployment type', 'deploymentlist')

@require_http_methods(['POST', 'DELETE'])
def deploymenttabledelete(request, deployment_pk):
    return admin_table_delete(request, DeploymentType, deployment_pk, 'deployment type')

def deploymenttableedit(request, deployment_pk):
    return edit_object(request, DeploymentType, deployment_pk, DeploymentTableForm, 'Edit deployment type',
                       'deploymentlist')






"""
BREAKTESTS 
Classes related to create, update, view Breaktest model
"""

class BreaktestDelete(AdminRequiredMixin, DeleteView):
    model = Breaktest
    template_name="wwdb/maintenance/breaktestdelete.html"
    success_url= reverse_lazy('breaktestlist')

def breaktestlist(request):
    break_test = Breaktest.objects.order_by('-date')

    context = {
        'break_test': break_test, 
        }

    return render(request, 'wwdb/maintenance/breaktestlist.html', context=context)

def breaktestadd(request):
    """Record a break test. With ?wire=<id> (the tension member page's
    Record break test button) the wire is filled in, and saving returns to
    its page."""
    wire_id = request.GET.get('wire', '')
    wire = Wire.objects.filter(pk=wire_id).first() if wire_id.isdigit() else None
    form = BreaktestForm(request.POST or None, request.FILES or None,
                         initial={'wire': wire.pk} if wire else None)
    if request.method == 'POST' and form.is_valid():
        form.save()
        if wire:
            return redirect('wiredetail', wire.pk)
        return redirect('breaktestlist')
    return render(request, 'wwdb/maintenance/breaktestadd.html', {'form': form})

def breaktestedit(request, id):
    obj = get_object_or_404(Breaktest, id=id)
    form = BreaktestForm(request.POST or None, request.FILES or None, instance=obj)
    if request.method == 'POST' and form.is_valid():
        form.save()
        return redirect('breaktestlist')
    return render(request, 'wwdb/maintenance/breaktestedit.html', {'form': form})


"""
LUBRICATION
Classes related to create, update, view Lubrication model
"""

def lubricationlist(request):
    lubrication = Lubrication.objects.select_related('lubricationtype').order_by('-date')

    context = {
        'lubrication': lubrication, 
        }

    return render(request, 'wwdb/maintenance/lubricationlist.html', context=context)

def lubricationadd(request):
    """Record a lubrication. With ?wire=<id> (the tension member page's
    Record lubrication button) the wire is filled in, and saving returns to
    its page."""
    wire_id = request.GET.get('wire', '')
    wire = Wire.objects.filter(pk=wire_id).first() if wire_id.isdigit() else None
    form = LubricationForm(request.POST or None, initial={'wire': wire.pk} if wire else None)
    if request.method == 'POST' and form.is_valid():
        form.save()
        if wire:
            return redirect('wiredetail', wire.pk)
        return redirect('lubricationlist')
    return render(request, 'wwdb/maintenance/lubricationadd.html', {'form': form})

def lubricationedit(request, id):
    obj = get_object_or_404(Lubrication, id=id)
    form = LubricationForm(request.POST or None, instance=obj)
    if request.method == 'POST' and form.is_valid():
        form.save()
        return redirect('lubricationlist')
    return render(request, 'wwdb/maintenance/lubricationedit.html', {'form': form})

class LubricationDelete(AdminRequiredMixin, DeleteView):
    model = Lubrication
    template_name="wwdb/maintenance/lubricationdelete.html"
    success_url= reverse_lazy('lubricationlist')

"""
CUTBACKRETERMINATION
Classes related to create, update, view CutbackRetermination model
"""

def cutbackreterminationlist(request):
    cutbacks_reterminations = CutbackRetermination.objects.order_by('-date')

    context = {
        'cutbacks_reterminations': cutbacks_reterminations, 
        }

    return render(request, 'wwdb/maintenance/cutbackreterminationlist.html', context=context)


def dry_end_tag_in_force(wire, when, cutback=None):
    """The wire's dry end tag just before a cutback dated `when` (`cutback`
    itself left out), from the cutback before it: a dry-end cutback's new
    tag, or the tag a wet-end one kept. None when no earlier cutback has
    one."""
    previous = CutbackRetermination.previous_for(wire, when, cutback)
    return previous.dryendtag if previous is not None else None


def refresh_wire_dry_end_tag(wire, removed=None):
    """Set the wire's dry end tag from its latest dry-end cutback.

    `removed` is the state of a dry-end cutback that no longer counts
    (deleted, switched to wet, moved to another wire): its date and id.
    With no dry-end cutback left, the wire goes back to the tag in force
    before that one. The tag is left alone when nothing says what it was.
    """
    if wire is None:
        return
    dry_cutbacks = wire.wire_cutback_retermination.filter(end=CutbackRetermination.DRY)
    if removed is not None:
        dry_cutbacks = dry_cutbacks.exclude(pk=removed.pk)
    latest_dry = dry_cutbacks.order_by('date', 'id').last()
    if latest_dry is not None:
        tag = latest_dry.dryendtag
    elif removed is not None:
        tag = dry_end_tag_in_force(wire, removed.date, removed)
    else:
        tag = None
    if tag is not None and tag != wire.dryendtag:
        wire.dryendtag = tag
        wire.save(update_fields=['dryendtag'])


def save_cutback(form):
    """Save a cutback or retermination from AddCutbackReterminationForm.

    Wet end: the record keeps the dry end tag in force on its date: the
    wire's, unless a later dry-end cutback has changed it since, in which
    case the one before that cutback (as the form's check works it out).
    Editing keeps the tag it already has unless its date moves it behind a
    dry-end cutback, or it was a dry-end cutback until now. Dry end: the wet end tag carries over from the cutback
    before this one. The length is worked out from the two.

    Then the wire's dry end tag follows its latest dry-end cutback, for the
    wire the cutback was on before too, so deleting, switching, moving or
    re-dating one is reflected.
    """
    with transaction.atomic():
        cutback = form.save(commit=False)
        # The form has already copied the new values onto the instance.
        old = (CutbackRetermination.objects.filter(pk=cutback.pk).first()
               if cutback.pk else None)
        wire = cutback.wire
        if cutback.end == CutbackRetermination.DRY:
            previous = CutbackRetermination.previous_for(wire, cutback.date, cutback)
            cutback.wetendtag = previous.wetendtag if previous else None
        elif wire is not None:
            later_dry = wire.wire_cutback_retermination.filter(
                end=CutbackRetermination.DRY)
            if cutback.pk:
                later_dry = later_dry.exclude(pk=cutback.pk)
            if cutback.date is not None:
                later_dry = later_dry.filter(date__gt=cutback.date)
            switched_from_dry = old is not None and old.end == CutbackRetermination.DRY
            if later_dry.exists() or switched_from_dry:
                in_force = dry_end_tag_in_force(wire, cutback.date, cutback)
                cutback.dryendtag = in_force if in_force is not None else cutback.dryendtag
            elif cutback.dryendtag is None:
                cutback.submit_dry_end_tag()
        cutback.submit_length()
        cutback.save()

        old_was_dry = old is not None and old.end == CutbackRetermination.DRY
        if old_was_dry and (old.wire_id != cutback.wire_id
                            or cutback.end != CutbackRetermination.DRY):
            # No longer a dry-end cutback of its old wire.
            refresh_wire_dry_end_tag(old.wire, removed=old)
        if cutback.end == CutbackRetermination.DRY:
            refresh_wire_dry_end_tag(wire)
    return cutback


def cutbackreterminationedit(request, id):
    context ={}
    obj = get_object_or_404(CutbackRetermination, id = id)

    if request.method == 'POST':
        form = AddCutbackReterminationForm(request.POST, instance = obj)
        if form.is_valid():
            save_cutback(form)
            return redirect('cutbackreterminationlist')
    else:
        form =AddCutbackReterminationForm(instance = obj)

    context["form"] = form
    return render(request, "wwdb/maintenance/cutbackreterminationedit.html", context)


def cutbackreterminationadd(request):
    """Record a cutback or retermination. With ?wire=<id> (the tension
    member page's Record cutback button) the wire is filled in, and saving
    returns to its page."""
    submitted = False
    wire_id = request.GET.get('wire', '')
    wire = Wire.objects.filter(pk=wire_id).first() if wire_id.isdigit() else None

    if request.method == "POST":
        form = AddCutbackReterminationForm(request.POST, request.FILES)
        if form.is_valid():
            save_cutback(form)
            if wire:
                return redirect('wiredetail', wire.pk)
            return redirect('cutbackreterminationlist')
    else:
        form = AddCutbackReterminationForm(initial={'wire': wire.pk} if wire else None)
        submitted = request.GET.get('submitted', False)

    context = {'form': form, 'submitted': submitted}
    return render(request, 'wwdb/maintenance/cutbackreterminationadd.html', context)

class CutbackreterminationDelete(AdminRequiredMixin, DeleteView):
    model = CutbackRetermination
    template_name="wwdb/maintenance/cutbackreterminationdelete.html"
    success_url= reverse_lazy('cutbackreterminationlist')

    def form_valid(self, form):
        # A deleted dry-end cutback hands the wire's dry end tag back.
        cutback = self.get_object()
        with transaction.atomic():
            response = super().form_valid(form)
            if cutback.end == CutbackRetermination.DRY:
                refresh_wire_dry_end_tag(cutback.wire, removed=cutback)
        return response

"""
Cruises
Classes related to create, update, view Cruise model
"""



class CruiseDelete(AdminRequiredMixin, DeleteView):
    model = Cruise
    template_name="wwdb/configuration/cruisedelete.html"
    success_url= reverse_lazy('cruiseconfigurehome')

# A status file not rewritten for this long counts as stale: its writer has stopped.
# (The logger rewrites logging_status.json every second; service_status_reporter.py
# rewrites host_service_status.json every WIRELOG_STATUS_INTERVAL, 5 s by default.)
STATUS_STALE_SECONDS = 30


def status_age(updated_at):
    """Seconds since a status file's updated_at, or None if it has none."""
    try:
        status_time = datetime.fromisoformat(updated_at or '')
    except (ValueError, TypeError):
        return None
    # The host reporter writes UTC with its offset; the logger, local time without one.
    now = datetime.now(status_time.tzinfo) if status_time.tzinfo else datetime.now()
    return max(0, (now - status_time).total_seconds())


@user_passes_test(lambda user: user.is_superuser)
def servicestatus(request):
    """System › Service status: each service's state and recent log (its container's, or for a
    stand-alone install its systemd unit's), as service_status_reporter.py on the host last
    wrote them. Unknown when that report is missing or stale."""
    host_status_file = settings.BASE_DIR / 'persistent' / 'host_service_status.json'
    try:
        with open(host_status_file, 'r', encoding='utf-8') as file:
            report = json.load(file)
    except (OSError, json.JSONDecodeError):
        report = {}
    age = status_age(report.get('updated_at'))
    fresh = age is not None and age <= STATUS_STALE_SECONDS
    running, logs = report.get('services', {}), report.get('logs', {})
    logger_status, _ = read_logger_status()
    services = []
    for key, label in (('mysql', 'MySQL'), ('web', 'Web (gunicorn)'), ('logger', 'UDP logger')):
        if not fresh:
            state = 'unknown'
        elif running.get(key) and (key != 'logger' or logger_is_fresh(logger_status)):
            state = 'running'
        else:
            state = 'stopped'
        services.append({'name': label, 'state': state, 'logs': logs.get(key, '')})
    return render(request, 'wwdb/system/servicestatus.html', {
        'services': services, 'report_age': format_age(int(age)) if age is not None else None,
        'fresh': fresh, 'stale_seconds': STATUS_STALE_SECONDS,
        'kind': 'service' if report.get('install') == 'standalone' else 'container',
    })


def read_logger_status():
    """Read the status file the UDP logger rewrites every second.

    Returns (status, is_active): the file's contents (with an 'error' key
    if it could not be read) and whether it is fresh and every stream in
    it is listening.
    """
    status_file = settings.BASE_DIR / 'persistent' / 'logging_status.json'
    try:
        with open(status_file, 'r', encoding='utf-8') as file:
            status = json.load(file)
    except (OSError, json.JSONDecodeError) as error:
        return {'updated_at': None, 'streams': [], 'error': str(error)}, False
    status['error'] = None
    streams = status.get('streams') or []
    listening = bool(streams) and all(item.get('listening', False) for item in streams)
    return status, logger_is_fresh(status) and listening


def logger_is_fresh(status):
    """Whether the logger rewrote its status file in the last STATUS_STALE_SECONDS
    (it does every second while running)."""
    age = status_age(status.get('updated_at'))
    return age is not None and age <= STATUS_STALE_SECONDS


def winch_listening(statuses, logger_status):
    """A winch's live logging state from its streams' statuses
    (stream_status): 'unknown' (no logger status), 'none' (no streams),
    'off' (all streams disabled), 'listening' (every enabled stream is
    listening and the logger is running) or 'not listening'."""
    if not statuses:
        return 'none'
    enabled = [s for s in statuses if s['stream'].enabled]
    if not enabled:
        return 'off'
    if logger_status.get('error'):
        return 'unknown'
    if logger_is_fresh(logger_status) and all(s['runtime'].get('listening') for s in enabled):
        return 'listening'
    return 'not listening'


def format_age(seconds):
    """e.g. "5 seconds ago", "1 minute ago", "29 hours ago"."""
    for size, unit in ((3600, 'hour'), (60, 'minute'), (1, 'second')):
        if seconds >= size or size == 1:
            count = seconds // size
            return f"{count} {unit}{'' if count == 1 else 's'} ago"


# A winch display clock further than this from the server's is flagged.
CLOCK_OFFSET_WARN_SECONDS = settings.WIRELOG_CLOCK_WARN_SECONDS


def clock_offset(latest):
    """How far a winch display's clock is from the server's, in seconds
    (positive: ahead), from the latest reading the logger reported: its
    display time minus when the logger received it. None without one.
    Display times are whole seconds, so they're compared with the receive
    time cut to the second: in step reads 0 (or -1 across a second)."""
    try:
        received = datetime.fromisoformat(latest['received_at']).replace(microsecond=0)
        return round((datetime.fromisoformat(latest['time']) - received).total_seconds())
    except (KeyError, TypeError, ValueError):
        return None


def format_offset(seconds):
    """A clock offset in words: 'In step', or '3 h 5 min ahead'."""
    if seconds is None:
        return 'No readings yet'
    if abs(seconds) <= 2:
        return 'In step'
    size = abs(seconds)
    parts = []
    for unit, length in (('d', 86400), ('h', 3600), ('min', 60), ('s', 1)):
        if size >= length:
            parts.append(f'{size // length} {unit}')
            size %= length
        if len(parts) == 2:
            break
    return ' '.join(parts) + (' ahead' if seconds > 0 else ' behind')


def stream_status(stream, logger_status):
    """A UDP stream with what the logger last reported about it."""
    runtime = next(
        (item for item in logger_status.get('streams', [])
         if (item.get('winch_id'), item.get('port')) == (stream.winch_id, stream.port)),
        {},
    )
    age_seconds = None
    last_received = runtime.get('last_received')
    if last_received:
        try:
            received_at = datetime.fromisoformat(last_received)
            now = timezone.now()
            if timezone.is_naive(received_at):
                received_at = received_at.replace(tzinfo=now.tzinfo)
            age_seconds = max(0, int((now - received_at).total_seconds()))
            packet_age = format_age(age_seconds)
        except (ValueError, TypeError):
            packet_age = "Timestamp unavailable"
    else:
        packet_age = "Never received"
    offset = clock_offset(runtime.get('latest'))
    written = status_age(runtime.get('last_written')) if runtime.get('last_written') else None
    return {'stream': stream, 'runtime': runtime,
            'packet_age': packet_age, 'age_seconds': age_seconds,
            'stored_age': format_age(int(written)) if written is not None else None,
            'clock_offset': offset, 'clock_offset_text': format_offset(offset),
            'clock_off': offset is not None and abs(offset) > CLOCK_OFFSET_WARN_SECONDS}


def latest_packet_age(statuses):
    """The most recent packet age among a winch's streams, or None."""
    received = [s for s in statuses if s['age_seconds'] is not None]
    if not received:
        return None
    return min(received, key=lambda s: s['age_seconds'])['packet_age']


@user_passes_test(lambda user: user.is_superuser)
def logging_status(request):
    """System › Logging status: whether the logger is running, and each UDP stream's
    listener, last packet, display clock and last error (stream_status)."""
    logger_status, _ = read_logger_status()
    streams = UDPStream.objects.select_related('winch').order_by('winch__name', 'port')
    statuses = [stream_status(stream, logger_status) for stream in streams]
    age = status_age(logger_status.get('updated_at'))
    return render(request, 'wwdb/system/logging_status.html', {
        'logger_running': logger_is_fresh(logger_status),
        'report_age': format_age(int(age)) if age is not None else None,
        'stream_statuses': statuses,
        'clocks_off': [s for s in statuses if s['clock_off']],
        'clock_warn_seconds': CLOCK_OFFSET_WARN_SECONDS,
        'logger_status': logger_status,
    })




"""
LIVE DASHBOARD
Each winch's latest reading, from the logger's status file, polled by the page
"""

# A reading older than this is shown as stale.
LIVE_STALE_SECONDS = settings.WIRELOG_LIVE_STALE_SECONDS
# How much stored history seeds each winch's trace.
LIVE_TRACE_MINUTES = settings.WIRELOG_LIVE_TRACE_MINUTES


def live_winches():
    """The winches on the dashboard: active ones with an enabled UDP stream."""
    return (Winch.objects.filter(status=True, udp_streams__enabled=True)
            .distinct().order_by('name'))


def latest_readings(logger_status):
    """Each winch's latest reading from the logger's status file
    (winch id -> reading), the newest when it has several streams."""
    latest = {}
    for stream in logger_status.get('streams') or []:
        reading = stream.get('latest')
        winch_id = stream.get('winch_id')
        if not reading or winch_id is None:
            continue
        if winch_id not in latest or reading['received_at'] > latest[winch_id]['received_at']:
            latest[winch_id] = reading
    return latest


def meter_mark_at(wire, payout):
    """The tension member's meter mark at the block for a payout: counted
    from the wet end tag towards the dry end tag, as end of cast does."""
    if wire is None or payout is None:
        return None
    wet = wire.active_wetendtag
    dry = wire.dryendtag
    if wet is None:
        return None
    return round(wet - payout if dry is None or wet > dry else wet + payout)


def cast_peak(winch, start, end):
    """(max tension, its time) in the winch's stored readings from start to
    end, matched as end of cast does (cast_readings_query), or (None, None)
    when there are none or the database can't be read."""
    query, params = cast_readings_query(winch.id, start, end, winch.cast_times_by_receive_time)
    try:
        conn = mysql.connector.connect(**settings.WINCH_DATA_DB, connection_timeout=5)
        try:
            cursor = conn.cursor()
            cursor.execute(
                f'SELECT /*+ MAX_EXECUTION_TIME({MAX_QUERY_SECONDS * 1000}) */ '
                f'tension, COALESCE(received_at, date_time) FROM ({query}) AS r '
                'ORDER BY tension DESC LIMIT 1', params)
            row = cursor.fetchone()
        finally:
            conn.close()
    except mysql.connector.Error:
        logger.exception('Could not read the open cast peak')
        return None, None
    return (row[0], row[1]) if row else (None, None)


def live_dashboard(request):
    """Live: a card per winch with its tension gauge, readings, a scrolling
    trace and its open cast (casts/live.html). The page polls live_data."""
    return render(request, 'wwdb/casts/live.html', {
        'winches': live_winches(),
        'stale_seconds': LIVE_STALE_SECONDS,
        'trace_minutes': LIVE_TRACE_MINUTES,
    })


@login_not_required  # for the home page's live cards
def live_data(request):
    """JSON for the live dashboard and the home page: every dashboard winch's latest reading,
    how old it is, its tension member, safe working tension, alarm setpoint
    and open cast (its End cast link only for a logged-in user). With ?full=1 (the page's first load and every so often)
    also the last LIVE_TRACE_MINUTES of stored readings and the open cast's
    peak so far."""
    status, _ = read_logger_status()
    running = logger_is_fresh(status)
    readings = latest_readings(status) if running else {}
    full = request.GET.get('full') == '1'
    now = datetime.now()
    winches = []
    for winch in live_winches():
        wire = winch.active_wire
        reading = readings.get(winch.id)
        age = None
        if reading:
            age = (now - datetime.fromisoformat(reading['received_at'])).total_seconds()
        calibration = (winch.calibrations_on().filter(alarmsetpoint__isnull=False)
                       .order_by('date', 'id').last())
        cast = (Cast.objects.filter(winch=winch, enddate__isnull=True, startdate__isnull=False)
                .select_related('deploymenttype', 'startoperator').order_by('startdate').last())
        entry = {
            'id': winch.id,
            'name': winch.name,
            'reading': reading,
            'age_seconds': age,
            'meter_mark': meter_mark_at(wire, reading['payout']) if reading else None,
            'wire': str(wire) if wire else None,
            'swt': wire.safe_working_tension if wire else None,
            'alarm': calibration.alarmsetpoint if calibration else None,
            'deploy_payout': winch.auto_cast_payout,
            'cast': None,
        }
        if cast:
            entry['cast'] = {
                'start': cast.startdate.strftime('%Y-%m-%d %H:%M:%S'),
                'deployment': str(cast.deploymenttype or ''),
                'operator': str(cast.startoperator or ''),
            }
            if request.user.is_authenticated:
                entry['cast']['end_url'] = reverse('castend', args=[cast.pk])
        if full:
            # Stored readings are on the winch display's clock, like the
            # live ones, so the window ends at the latest reading's time.
            until = datetime.fromisoformat(reading['time']) if reading else now
            points = get_chart_data(until - timedelta(minutes=LIVE_TRACE_MINUTES), until, winch.id,
                                    max_points=LIVE_TRACE_MINUTES * 60)
            entry['trace'] = chart_series(points if isinstance(points, list) else [])
            if cast:
                peak, peak_time = cast_peak(winch, cast.startdate, now)
                entry['cast']['peak'] = peak
                entry['cast']['peak_time'] = peak_time.strftime('%Y-%m-%d %H:%M:%S') if peak_time else None
        winches.append(entry)
    return JsonResponse({'logger_running': running, 'now': now.isoformat(timespec='seconds'),
                         'winches': winches})


def record_checks(request):
    """Maintenance › Record checks: casts and winches that break the rule that a tension
    member is used only while installed on a winch, one at a time (record_checks.py)."""
    from wwdb import record_checks as checks
    return render(request, 'wwdb/inventories/record_checks.html', {
        'cast_problems': checks.cast_problems(),
        'overlaps': checks.winch_overlaps(),
        'sheave_clashes': checks.sheave_clashes(),
        'load_cell_overlaps': checks.load_cell_overlaps(),
        'casts_without_load_cell': checks.casts_without_load_cell(),
        'casts_not_in_use': checks.casts_on_winches_not_in_use(),
        'overdue': checks.overdue_from_service(),
    })
