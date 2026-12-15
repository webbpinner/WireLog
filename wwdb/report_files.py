"""CSV, PDF and zip files of the reports in reports.py.

Only layout here: every figure comes from reports.py, so a file always
matches its page. PDFs are drawn with ReportLab, landscape, in
winch-data-processing's layout (fonts, styles, table colours, the verdict
banner under the title, SVG figures) and its report theme: the vessel's theme
TOML (WIRELOG_REPORT_THEME_PATH in .env), which nav-qa-processing reads too, or the standard look.
"""

import csv
import io
import logging
import tempfile
import zipfile
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from django.http import HttpResponse
from reportlab.graphics.charts.lineplots import LinePlot
from reportlab.graphics.shapes import Drawing, Line, String
from reportlab.graphics.widgets.markers import makeMarker
from reportlab.lib import colors
from reportlab.lib.pagesizes import landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import (
    Image, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
)

from django.conf import settings
from .reports import text

logger = logging.getLogger(__name__)
LOGO_HEIGHT = 0.6 * inch
LOGO_MAX_WIDTH = 2.0 * inch


def load_report_theme(path):
    """winch-data-processing's Theme from a theme TOML. Raises its ThemeError."""
    from winch_data_processing.theme import load_theme
    return load_theme(path)


def report_theme():
    """The vessel's report theme, or the standard look if there's none or it can't be read."""
    from winch_data_processing.theme import DEFAULT_THEME, ThemeError
    path = settings.WIRELOG_REPORT_THEME_PATH.strip()
    if not path:
        return DEFAULT_THEME
    try:
        return load_report_theme(path)
    except ThemeError as error:
        logger.warning('Report theme not used: %s', error)
        return DEFAULT_THEME


def page_layout(theme=None):
    """winch-data-processing's Layout for the theme, turned landscape."""
    from winch_data_processing.pdf_report import layout
    lay = layout(theme or report_theme())
    page = landscape(lay.page)
    return replace(lay, page=page, frame_width=page[0] - 2 * lay.margin,
                   frame_height=page[1] - 2 * lay.margin - 12)


def escape(value):
    return str(value).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def attachment(content, filename, content_type):
    response = HttpResponse(content, content_type=content_type)
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


# ------------------------------------------------------------------ CSV

def csv_text(header, columns, rows):
    """A CSV with '#' header lines, then a heading row and the rows. Each
    header line is a (label, value) pair, a bare string, or '' for a blank
    '#' line."""
    out = io.StringIO()
    for line in header:
        if isinstance(line, tuple):
            out.write(f'#{line[0]}: {line[1]}\n')
        else:
            out.write(f'#{line}\n')
    writer = csv.writer(out, lineterminator='\n')
    writer.writerow(columns)
    writer.writerows(rows)
    return out.getvalue()


def unols_csv_text(report):
    header = (['UNOLS TENSION MEMBER REPORT'] + report.header + ['', 'Casts per deployment:']
              + report.deployments + [''])
    return csv_text(header, report.columns, report.rows)


def unols_csv(report):
    return attachment(unols_csv_text(report), f'{report.filename}.csv', 'text/csv')


def cast_table_csv(columns, rows):
    return attachment(csv_text([], columns, rows), 'cast_table.csv', 'text/csv')


def cruise_csv_text(report):
    cruise = report.cruise
    header = [('Cruise', cruise.number), *report.header_facts, ('Start date', text(cruise.startdate)),
              ('End date', text(cruise.enddate)), ('Vessel', report.vessel),
              ('Institution', report.institution), '']
    for winch in report.winches:
        header += [('Winch', winch.name), ('  Cast count', winch.cast_count),
                   ('  Max tension (lbs)', text(winch.max_tension)),
                   ('  Max payout (m)', text(winch.max_payout)), '']
    return csv_text(header, report.csv_columns, report.csv_rows)


def cruise_csv(report):
    return attachment(cruise_csv_text(report), f'{report.filename}.csv', 'text/csv')


# ------------------------------------------------------------------ PDF

def pdf_bytes(title, story_for, theme=None):
    """A PDF of the story `story_for(lay)` builds, with the theme's footer: the
    organization, the title (or the theme's footer text) and the page."""
    lay = page_layout(theme)
    footer = lay.theme.footer or f'{title} · made by WireLog {datetime.now():%Y-%m-%d %H:%M}'
    if lay.theme.organization:
        footer = f'{lay.theme.organization} · {footer}'

    def decorate(canvas, doc):
        canvas.saveState()
        canvas.setFont(lay.font, lay.small.fontSize)
        canvas.setFillColor(colors.HexColor(lay.colors.footer_text))
        canvas.drawString(lay.margin, 0.4 * inch, footer)
        canvas.drawRightString(lay.page[0] - lay.margin, 0.4 * inch, f'page {doc.page}')
        canvas.restoreState()

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=lay.page, title=title, author='WireLog',
                            leftMargin=lay.margin, rightMargin=lay.margin,
                            topMargin=lay.margin, bottomMargin=lay.margin)
    with tempfile.TemporaryDirectory() as scratch:  # for figures drawn as SVG
        doc.build(story_for(lay, Path(scratch)), onFirstPage=decorate, onLaterPages=decorate)
    return buffer.getvalue()


def title_block(lay, title, facts=(), verdict=None):
    """The title (beside the theme's logo), a line of facts and a verdict banner:
    verdict is (status, text), status one of pass, warn, fail, info, n/a."""
    heading = [Paragraph(escape(title), lay.title)]
    if lay.theme.logo is not None:
        logo = Image(str(lay.theme.logo))
        scale = min(LOGO_HEIGHT / logo.imageHeight, LOGO_MAX_WIDTH / logo.imageWidth)
        logo.drawWidth, logo.drawHeight = logo.imageWidth * scale, logo.imageHeight * scale
        heading = [Table([[heading, logo]], colWidths=[lay.frame_width - logo.drawWidth - 6, logo.drawWidth + 6],
                         style=[('VALIGN', (0, 0), (-1, -1), 'TOP'), ('ALIGN', (1, 0), (1, 0), 'RIGHT'),
                                ('LEFTPADDING', (0, 0), (-1, -1), 0), ('RIGHTPADDING', (0, 0), (-1, -1), 0)])]
    story = heading + [Spacer(1, 4)]
    if facts:
        story.append(Paragraph(escape(' · '.join(f for f in facts if f)), lay.small))
    if verdict:
        status, line = verdict
        story += [Spacer(1, 6), Table(
            [[Paragraph(escape(line), lay.cell_bold)]], colWidths=[lay.frame_width],
            style=[('BACKGROUND', (0, 0), (-1, -1), colors.HexColor(lay.colors.status[status])),
                   ('BOX', (0, 0), (-1, -1), 0.4, colors.HexColor(lay.colors.table_grid)),
                   ('TOPPADDING', (0, 0), (-1, -1), 4), ('BOTTOMPADDING', (0, 0), (-1, -1), 4)])]
    return story + [Spacer(1, 8)]


def swt_verdict(casts):
    """(status, line) for casts against their safe working tensions."""
    if not casts:
        return 'n/a', 'No casts'
    over = [c for c in casts if is_over_swt(c)]
    if over:
        times = '; '.join(text(c.startdate) for c in over[:6]) + ('; …' if len(over) > 6 else '')
        return 'fail', f'{len(over)} of {len(casts)} casts went past their safe working tension: {times}'
    return 'pass', f'No cast went past its safe working tension ({len(casts)} cast{"s" if len(casts) != 1 else ""})'


def heading(lay, label):
    """A heading kept on the page with what follows it."""
    return Paragraph(escape(label), ParagraphStyle('heading_kept', parent=lay.heading, keepWithNext=1))


def note(lay, line, keep_with_next=False):
    return Paragraph(escape(line), ParagraphStyle('note', parent=lay.small, keepWithNext=int(keep_with_next), spaceAfter=4))


def data_table(lay, columns, rows, widths=None, highlight=None):
    """A table that repeats its heading row on each page, in the theme's colours, its
    columns no narrower than their words unless `widths` [pt] are given. `highlight` is
    the row indexes to shade as failed."""
    if widths is None:
        widths = fitted_widths(lay, columns, rows)
    data = [[Paragraph(escape(c), lay.cell_bold) for c in columns]]
    data += [[Paragraph(escape(v), lay.cell) for v in row] for row in rows]
    table = Table(data, colWidths=widths, repeatRows=1)
    style = [
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor(lay.colors.table_header)),
        ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor(lay.colors.table_grid)),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('TOPPADDING', (0, 0), (-1, -1), 1.5), ('BOTTOMPADDING', (0, 0), (-1, -1), 1.5),
    ]
    for index in highlight or ():
        style.append(('BACKGROUND', (0, index + 1), (-1, index + 1), colors.HexColor(lay.colors.status_fail)))
    table.setStyle(TableStyle(style))
    return table


def is_over_swt(cast):
    return cast.maxtension is not None and bool(cast.safeworkingtension) and cast.maxtension > cast.safeworkingtension


def over_swt(casts):
    """Rows to shade: casts whose max tension went past their safe working tension."""
    return [i for i, c in enumerate(casts) if is_over_swt(c)]


def key_values(lay, pairs, cols=2):
    """Label/value pairs laid out in `cols` pairs per line."""
    cells = []
    for label, value in pairs:
        cells += [Paragraph(escape(label), lay.cell_bold), Paragraph(escape(value), lay.body)]
    width = 2 * cols
    data = [cells[i:i + width] + [''] * (width - len(cells[i:i + width])) for i in range(0, len(cells), width)]
    pair = lay.frame_width / cols
    table = Table(data, hAlign='LEFT', colWidths=[0.3 * pair, 0.7 * pair] * cols)
    table.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'),
                               ('LEFTPADDING', (0, 0), (-1, -1), 0),
                               ('TOPPADDING', (0, 0), (-1, -1), 1), ('BOTTOMPADDING', (0, 0), (-1, -1), 1)]))
    return table


def unols_story(report):
    def story(lay, scratch):
        deployments = ', '.join(f'{name}: {count}' for name, count in report.deployments)
        return [
            *title_block(lay, 'UNOLS tension member report', verdict=swt_verdict(report.casts)),
            key_values(lay, report.header + [('Casts per deployment', deployments)]),
            Spacer(1, 6),
            note(lay, 'Shaded casts went past their safe working tension.'),
            Spacer(1, 4),
            data_table(lay, report.columns, report.rows, highlight=over_swt(report.casts)),
        ]
    return story


def unols_pdf(report):
    return attachment(pdf_bytes('UNOLS tension member report', unols_story(report)),
                      f'{report.filename}.pdf', 'application/pdf')


def unols_files_name(reports):
    first = min(r.first for r in reports)
    last = max(r.last for r in reports)
    return f'UNOLS-{len(reports)}-tension-members-{first:%Y%m%d}-{last:%Y%m%d}'


def unols_reports_pdf(reports):
    """One PDF: the report for each tension member, each starting a new page."""
    if len(reports) == 1:
        return unols_pdf(reports[0])

    def story(lay, scratch):
        parts = []
        for i, report in enumerate(reports):
            if i:
                parts.append(PageBreak())
            parts += unols_story(report)(lay, scratch)
        return parts
    return attachment(pdf_bytes('UNOLS tension member reports', story),
                      f'{unols_files_name(reports)}.pdf', 'application/pdf')


def unols_reports_csv(reports):
    """The report's CSV; for several tension members, a zip of one CSV each."""
    if len(reports) == 1:
        return unols_csv(reports[0])
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for report in reports:
            archive.writestr(f'{report.filename}.csv', unols_csv_text(report))
    return attachment(buffer.getvalue(), f'{unols_files_name(reports)}.zip', 'application/zip')


def tension_figure(lay, winch, height=2.6 * inch):
    """Each cast's max tension through the cruise, with the safe working
    tension: a ReportLab drawing for the cruise PDF."""
    width = lay.frame_width
    primary, secondary = colors.HexColor(lay.colors.primary), colors.HexColor(lay.colors.secondary)
    points = [(c.startdate.timestamp(), c.maxtension) for c in winch.casts
              if c.startdate and c.maxtension is not None]
    drawing = Drawing(width, height)
    drawing.add(String(0, height - 12, f'{winch.name}: max tension of each cast (lbs)',
                       fontName=lay.font_bold, fontSize=9))
    if not points:
        drawing.add(String(60, height / 2, 'No max tensions recorded.', fontName=lay.font, fontSize=9,
                           fillColor=colors.HexColor(lay.colors.muted_text)))
        return drawing
    plot = LinePlot()
    plot.x, plot.y = 50, 30
    plot.width, plot.height = width - 70, height - 55
    plot.data = [points]
    plot.lines[0].strokeColor = primary
    plot.lines[0].strokeWidth = 0.75
    plot.lines[0].symbol = makeMarker('FilledCircle', size=3, fillColor=primary, strokeColor=primary)
    xs = [x for x, _ in points]
    lo, hi = min(xs), max(xs)
    if hi == lo:
        lo, hi = lo - 3600, hi + 3600
    plot.xValueAxis.valueMin, plot.xValueAxis.valueMax = lo, hi
    plot.xValueAxis.valueSteps = [lo + (hi - lo) * i / 6 for i in range(7)]
    plot.xValueAxis.labelTextFormat = lambda v: datetime.fromtimestamp(v).strftime('%m-%d %H:%M')
    for axis in (plot.xValueAxis, plot.yValueAxis):
        axis.labels.fontName = lay.font
        axis.labels.fontSize = 7
    top = max([y for _, y in points] + [winch.swt or 0])
    plot.yValueAxis.valueMin = 0
    plot.yValueAxis.valueMax = top * 1.1 or 1
    drawing.add(plot)
    if winch.swt:
        y = plot.y + plot.height * winch.swt / plot.yValueAxis.valueMax
        drawing.add(Line(plot.x, y, plot.x + plot.width, y, strokeColor=secondary,
                         strokeDashArray=[4, 3], strokeWidth=0.75))
        drawing.add(String(plot.x + plot.width - 2, y + 3, f'SWT {winch.swt:,.0f}', fontSize=7,
                           fontName=lay.font, fillColor=secondary, textAnchor='end'))
    return drawing


def track_figure(lay, scratch, track, casts, height=4.6 * inch):
    """The ship's track from the one-minute file, with each positioned cast's start
    numbered as in the casts table: drawn with matplotlib, embedded as SVG."""
    import math
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from winch_data_processing.pdf_report import drawing
    from .cast_positions import bounds

    placed = [(n, c) for n, c in enumerate(casts, start=1) if c.start_latitude is not None]
    points = list(zip(track.latitudes, track.longitudes)) + [(c.start_latitude, c.start_longitude) for _, c in placed]
    if not points:
        return None
    lon0, lon1, lat0, lat1 = bounds(points, margin=0.06)
    wrap = lon1 > 180  # the track crosses the antimeridian: draw longitudes 0 to 360

    def x(lon):
        return lon + 360 if wrap and lon < 0 else lon

    scale = lay.theme.figure_font_scale
    width_in = lay.frame_width / inch
    fig, ax = plt.subplots(figsize=(width_in, height / inch))
    ax.set_facecolor(lay.colors.water)
    ax.plot([x(v) for v in track.longitudes], track.latitudes, color=lay.colors.table_grid, linewidth=0.8,
            label='Ship track (one-minute fixes)')
    ax.scatter([x(c.start_longitude) for _, c in placed], [c.start_latitude for _, c in placed],
               s=18, color=lay.colors.primary, zorder=3, label='Cast start')
    for number, cast in placed:
        ax.annotate(str(number), (x(cast.start_longitude), cast.start_latitude), xytext=(3, 3),
                    textcoords='offset points', fontsize=7 * scale, color=lay.colors.primary)
    ax.set_xlim(lon0, lon1)
    ax.set_ylim(lat0, lat1)
    ax.set_aspect(1 / max(math.cos(math.radians((lat0 + lat1) / 2)), 0.05), adjustable='datalim')
    ax.set_xlabel('Longitude [°E]', fontsize=8 * scale)
    ax.set_ylabel('Latitude [°N]', fontsize=8 * scale)
    ax.tick_params(labelsize=7 * scale)
    ax.legend(fontsize=7 * scale, loc='best')
    ax.set_title(f'{track.path.name}: {len(track):,} fixes, {len(placed)} of {len(casts)} casts placed',
                 fontsize=8 * scale, loc='left')
    fig.tight_layout()
    path = scratch / 'track.svg'
    fig.savefig(path, format='svg')
    plt.close(fig)
    return drawing(path, lay.frame_width, height)


def cruise_track(report):
    """The cruise's one-minute track, or None if there's no file or it can't be read."""
    from .cast_positions import NavFileError, find_file, read_track
    path, _ = find_file(report.cruise)
    if path is None:
        return None
    try:
        return read_track(path)
    except NavFileError as error:
        logger.warning('No track in the cruise report: %s', error)
        return None


CELL_PADDING = 12  # [pt] a cell's left and right padding together


def word_widths(lay, columns, rows):
    """Each column's narrowest width [pt] that breaks no word: its heading's longest word in
    bold, its cells' in the cell font, in the theme's fonts."""
    from reportlab.pdfbase.pdfmetrics import stringWidth

    def widest(texts, font, size):
        return max((stringWidth(word, font, size) for t in texts for word in str(t).split()), default=0)

    return [max(widest([heading], lay.font_bold, lay.cell_bold.fontSize),
                widest([row[i] for row in rows], lay.font, lay.cell.fontSize)) + CELL_PADDING
            for i, heading in enumerate(columns)]


def fitted_widths(lay, columns, rows, whole_cells=False):
    """Column widths across the frame: each column its narrowest unbroken width, the last
    (notes) what's left. Scaled down if even that doesn't fit. whole_cells: every column but
    the last wide enough for its cells on one line (headings may still wrap at words)."""
    widths = word_widths(lay, columns, rows)
    if whole_cells:
        from reportlab.pdfbase.pdfmetrics import stringWidth
        for i in range(len(columns) - 1):
            widths[i] = max(widths[i], max((stringWidth(str(row[i]), lay.font, lay.cell.fontSize)
                                            for row in rows), default=0) + CELL_PADDING)
    spare = lay.frame_width - sum(widths)
    if spare >= 0:
        widths[-1] += spare
    else:
        widths = [w * lay.frame_width / sum(widths) for w in widths]
    return widths


def cruise_story(report):
    cruise = report.cruise
    track = cruise_track(report)

    def story(lay, scratch):
        parts = [
            *title_block(lay, f'Cruise report: {cruise.number}' + (f' · {cruise.name}' if cruise.name else ''),
                         facts=[report.vessel, report.institution,
                                f'{text(cruise.startdate)} to {text(cruise.enddate)}'],
                         verdict=swt_verdict(report.casts)),
            key_values(lay, [*report.header_facts,
                             ('Start date', text(cruise.startdate)), ('End date', text(cruise.enddate)),
                             ('Vessel', report.vessel), ('Institution', report.institution),
                             ('Casts', len(report.casts)),
                             ('Casts with positions', f'{report.positioned} of {len(report.casts)}')]),
            Spacer(1, 8),
            heading(lay, 'Winches'),
            data_table(lay, ['Winch', 'Casts', 'Max tension (lbs)', 'Max payout (m)', 'Safe working tension (lbs)'],
                       [[w.name, w.cast_count, text(w.max_tension), text(w.max_payout), text(w.swt)]
                        for w in report.winches],
                       widths=[w * lay.frame_width for w in (0.28, 0.12, 0.18, 0.18, 0.24)]),
            Spacer(1, 8),
        ]
        if report.winches:
            parts.append(heading(lay, 'Figures'))
            parts += [KeepTogether([tension_figure(lay, w), Spacer(1, 6)]) for w in report.winches]
        if track is not None and len(track):
            figure = track_figure(lay, scratch, track, report.casts)
            if figure is not None:
                parts += [KeepTogether([heading(lay, 'Cast positions'), figure]), Spacer(1, 6)]
        if report.positioned:
            if track is None:
                parts.append(heading(lay, 'Cast positions'))
            parts += [data_table(lay, ['#'] + report.position_columns,
                                 [[n] + row for n, row in enumerate(report.position_rows, start=1)],
                                 widths=[w * lay.frame_width for w in (0.04, 0.16, 0.14, 0.22, 0.22, 0.22)]),
                      Spacer(1, 8)]
        parts += [heading(lay, 'Casts'),
                  note(lay, 'Shaded casts went past their safe working tension. # numbers the casts on the '
                            'track figure.', keep_with_next=True),
                  data_table(lay, ['#'] + report.columns,
                             [[n] + row for n, row in enumerate(report.rows, start=1)],
                             highlight=over_swt(report.casts))]
        return parts
    return story


def cruise_pdf_bytes(report):
    return pdf_bytes(f'Cruise report {report.cruise.number}', cruise_story(report))


def cruise_pdf(report):
    return attachment(cruise_pdf_bytes(report), f'{report.filename}.pdf', 'application/pdf')


def cruise_zip(report):
    """The cruise's PDF and CSV, and a UNOLS report (CSV and PDF) for each
    tension member used during it."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(f'{report.filename}.pdf', cruise_pdf_bytes(report))
        archive.writestr(f'{report.filename}.csv', cruise_csv_text(report))
        for unols in report.unols_reports:
            archive.writestr(f'UNOLS/{unols.filename}.csv', unols_csv_text(unols))
            archive.writestr(f'UNOLS/{unols.filename}.pdf',
                             pdf_bytes('UNOLS tension member report', unols_story(unols)))
    return attachment(buffer.getvalue(), f'{report.filename}.zip', 'application/zip')


SINCE_BREAK_TEST_COLUMNS = ['Tension member', 'Last break test', 'Casts', 'Hours', 'Deepest payout (m)',
                            'Highest tension (lbs)', 'Lowest factor of safety', 'Factor of safety']


def since_break_test_rows(summaries):
    return [[str(s.wire), text(s.since) or 'None on record', s.cast_count, text(s.hours),
             text(s.deepest_payout), text(s.highest_tension), text(s.lowest_factor_of_safety),
             text(s.factor_of_safety)] for s in summaries]


def since_break_test_pdf(summaries):
    below = [i for i, s in enumerate(summaries) if s.below_factor_of_safety]
    verdict = (('fail', f'{len(below)} of {len(summaries)} tension members went below their factor of safety')
               if below else ('pass', f'No tension member went below its factor of safety '
                                      f'({len(summaries)} tension member{"s" if len(summaries) != 1 else ""})')
               if summaries else ('n/a', 'No active tension members'))

    def story(lay, scratch):
        return [
            *title_block(lay, 'Since last break test', verdict=verdict),
            note(lay, "Each active tension member's casts since its latest break test. The lowest factor of "
                      "safety is the breaking load over the highest tension; shaded rows went below the "
                      "tension member's factor of safety."),
            Spacer(1, 8),
            # No notes column to take the spare width: the columns share it evenly
            data_table(lay, SINCE_BREAK_TEST_COLUMNS, since_break_test_rows(summaries),
                       widths=[lay.frame_width / len(SINCE_BREAK_TEST_COLUMNS)] * len(SINCE_BREAK_TEST_COLUMNS),
                       highlight=below),
        ]
    return attachment(pdf_bytes('Since last break test', story),
                      f'since_last_break_test_{datetime.now():%Y%m%d}.pdf', 'application/pdf')


MAINTENANCE_DUE_COLUMNS = ['Status', 'Due', 'What', 'Tension member or winch', 'Last done', 'Notes']


def maintenance_due_pdf(items, soon_days):
    """The Maintenance due page as a PDF: overdue rows shaded."""
    overdue = [i for i, item in enumerate(items) if item.status == 'overdue']
    soon = sum(item.status == 'soon' for item in items)
    verdict = (('fail', f'{len(overdue)} overdue' + (f', {soon} due within {soon_days} days' if soon else ''))
               if overdue else ('pass', 'Nothing overdue' + (f'; {soon} due within {soon_days} days' if soon else ''))
               if items else ('n/a', 'No active tension members or winches'))
    rows = [[item.status_text, text(item.due), item.kind, item.subject, text(item.last), item.note]
            for item in items]

    def story(lay, scratch):
        return [
            *title_block(lay, 'Maintenance due', verdict=verdict),
            note(lay, 'Lubrication follows each tension member\'s lubrication interval; break tests and '
                      'calibrations follow RVSS Appendix A\'s table for the tension member\'s kind and factor of '
                      f'safety. Due within {soon_days} days is marked as soon; shaded rows are overdue.'),
            Spacer(1, 8),
            data_table(lay, MAINTENANCE_DUE_COLUMNS, rows,
                       widths=fitted_widths(lay, MAINTENANCE_DUE_COLUMNS, rows, whole_cells=True), highlight=overdue),
        ]
    return attachment(pdf_bytes('Maintenance due', story),
                      f'maintenance_due_{datetime.now():%Y%m%d}.pdf', 'application/pdf')


def safe_working_tensions_pdf(postings):
    """The posting for the winch room: large type, one line per winch."""
    now = datetime.now()

    def story(lay, scratch):
        big = ParagraphStyle('PostingCell', parent=lay.body, fontSize=14, leading=18)
        big_head = ParagraphStyle('PostingHead', parent=big, fontName=lay.font_bold, fontSize=15)
        data = [[Paragraph(h, big_head) for h in
                 ('Winch', 'Tension member ID', 'Length (m)', 'Factor of safety', 'Safe working tension (lbs)')]]
        for p in postings:
            data.append([Paragraph(escape(v), big) for v in (
                p.winch, p.wire, f'{p.length:.0f}' if p.length is not None else '',
                text(p.factor_of_safety), f'{p.swt:,.0f}' if p.swt is not None else '')])
        table = Table(data, colWidths=[w * lay.frame_width for w in (0.2, 0.24, 0.13, 0.17, 0.26)],
                      rowHeights=[44] * len(data))
        table.setStyle(TableStyle([
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('LINEABOVE', (0, 1), (-1, -1), 0.75, colors.HexColor(lay.colors.table_grid)),
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor(lay.colors.table_header)),
        ]))
        title = ParagraphStyle('PostingTitle', parent=lay.title, fontSize=32, leading=38)
        return [Paragraph('Safe working tensions', title), Spacer(1, 18), table, Spacer(1, 24),
                Paragraph(f'Date posted: {now:%m/%d/%Y}', lay.body)]
    return attachment(pdf_bytes('Safe working tensions', story),
                      f'safe_working_tensions_{now:%Y%m%d}.pdf', 'application/pdf')
