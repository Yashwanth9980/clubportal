"""The Analytics tab: one set of figures each for the office, management and clubs.

Every view is a list of tiles and sections. The page, the PDF and the Excel (CSV)
download are all made from that same list, so they always agree.
"""
import csv
import io
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import timedelta

from django.conf import settings
from django.db.models import Count
from django.template.defaultfilters import floatformat
from django.utils import timezone

from . import report_format
from .attendance import csv_safe
from .models import AcademicYear, ActivityLog, Attendee, Club, Event, clubs_managed_by, is_office, is_viewer

S = Event.Status
OFFICE, MANAGEMENT, CLUB = "office", "management", "club"
COLORS = ("#0b0b0c", "#d71921")  # first and second series; checked for colour blindness and print
QUIET_DAYS = 60
QR_NOTE = "Only events that used QR check-in."


# ------------------------------------------------------------------ building blocks
def show(value, unit=""):
    if value is None:
        return "—"
    if unit == "₹":
        return f"₹{floatformat(value, '0g')}"
    if isinstance(value, float):
        return floatformat(value, "-1g")
    return floatformat(value, "0g") if isinstance(value, int) else str(value)


@dataclass
class Section:
    title: str
    kind: str  # "bars", "columns" (over time) or "table"
    headers: list  # first the name of the rows, then one name per value
    rows: list  # (label, value, ...)
    note: str = ""
    unit: str = ""

    @property
    def empty(self):
        return not self.rows or (self.kind != "table" and not any(v for row in self.rows for v in row[1:]))

    @property
    def series(self):
        """Names and colours for the legend; a single series needs none."""
        names = self.headers[1:]
        return list(zip(names, COLORS)) if self.kind == "bars" and len(names) > 1 else []

    @property
    def drawn(self):
        """Rows with everything the page needs to draw them."""
        top = max((v or 0 for row in self.rows for v in row[1:]), default=0) if self.kind != "table" else 0
        return [
            {"label": label, "cells": [
                {"name": name, "text": show(v, self.unit), "color": color, "percent": round(100 * float(v or 0) / float(top), 2) if top else 0}
                for name, v, color in zip(self.headers[1:], values, COLORS + ("",) * len(values))
            ]}
            for label, *values in self.rows
        ]


@dataclass
class Analysis:
    view: str
    title: str
    year: AcademicYear
    tiles: list = field(default_factory=list)  # (label, text)
    sections: list = field(default_factory=list)


# ------------------------------------------------------------------ who sees what
def view_for(user):
    """Which analysis this user gets, or None."""
    if is_office(user):
        return OFFICE
    if is_viewer(user):
        return MANAGEMENT
    return CLUB if clubs_managed_by(user).exists() else None


def build(view, year, club=None):
    if view == OFFICE:
        return _office(year)
    if view == MANAGEMENT:
        return _management(year)
    return _club(year, club)


# ------------------------------------------------------------------ shared figures
def _events(year, **filters):
    return list(Event.objects.filter(academic_year=year, **filters).select_related("club", "venue", "report").order_by("start"))


def _month(moment):
    d = timezone.localtime(moment)
    return d.year, d.month


def _by_month(year, values, missing=0):
    """Rows for every month of the year. values maps (year, month) to a number."""
    months = set(values)
    if year:
        y, m = year.start_date.year, year.start_date.month
        while (y, m) <= (year.end_date.year, year.end_date.month):
            months.add((y, m))
            y, m = (y, m + 1) if m < 12 else (y + 1, 1)
    names = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
    return [(names[m - 1], values.get((y, m), missing)) for y, m in sorted(months)]


def _ranked(counter, limit=None):
    return [(k, v) for k, v in sorted(counter.items(), key=lambda kv: (-kv[1], str(kv[0]))) if v][:limit]


def _people(events):
    return sum(e.report.actual_participants for e in events)


def _outside(events):
    return sum(e.report.external_participants for e in events)


def _attendance(events):
    """Participation by department and by year of study, from QR check-in."""
    students = Attendee.objects.filter(event__in=events, kind=Attendee.Kind.STUDENT)
    departments = {r["department"]: r["n"] for r in students.values("department").annotate(n=Count("pk")).order_by() if r["department"]}
    years = {r["year"]: r["n"] for r in students.values("year").annotate(n=Count("pk")).order_by()}
    return [
        Section("Participation by department", "bars", ["Department", "Check-ins"], _ranked(departments), QR_NOTE),
        Section("Participation by year of study", "bars", ["Year", "Check-ins"],
                [(label, years.get(value, 0)) for value, label in Attendee.Year.choices], QR_NOTE),
    ]


def _first_submissions(events):
    """When each report was first handed in."""
    first = {e.pk: e.report.submitted_at for e in events if hasattr(e, "report") and e.report.submitted_at}
    logs = ActivityLog.objects.filter(event__in=events, to_status=S.REPORT_SUBMITTED).exclude(from_status=S.REPORT_SUBMITTED)
    for log in logs:
        if log.event_id not in first or log.created_at < first[log.event_id]:
            first[log.event_id] = log.created_at
    return first


def _punctuality(events):
    """(on time, late) events. A report that is overdue now counts as late; one still in time is left out."""
    first = _first_submissions(events)
    on_time = [e for e in events if e.pk in first and first[e.pk] <= e.report_due_at]
    late = [e for e in events if (e.pk in first and first[e.pk] > e.report_due_at) or (e.pk not in first and e.report_overdue)]
    return on_time, late


# ------------------------------------------------------------------ office
def _waits(events, start, ends):
    """[(when it was answered, days it took)] for each time events entered the status `start`."""
    since, out = {}, []
    logs = ActivityLog.objects.filter(event__in=events).order_by("created_at", "pk")
    for event_id, old, new, when in logs.values_list("event_id", "from_status", "to_status", "created_at"):
        if new == start and old != start:
            since[event_id] = when
        elif old == start and new != start and event_id in since:
            begun = since.pop(event_id)
            if new in ends:
                out.append((when, (when - begun).total_seconds() / 86400))
    return out


def _average(numbers):
    numbers = list(numbers)
    return round(sum(numbers) / len(numbers), 1) if numbers else None


def _average_days(numbers):
    """Never 0, so that very quick answers do not look like no answers."""
    average = _average(numbers)
    return None if average is None else max(average, 0.1)


def _monthly_average(year, waits):
    months = defaultdict(list)
    for when, days in waits:
        months[_month(when)].append(days)
    return _by_month(year, {m: _average_days(v) for m, v in months.items()}, missing=None)


def _office(year):
    events = _events(year)
    clubs = list(Club.objects.filter(is_active=True))
    approvals = _waits(events, S.SUBMITTED, (S.APPROVED, S.CHANGES_REQUESTED, S.REJECTED))
    checks = _waits(events, S.REPORT_SUBMITTED, (S.CLOSED, S.REPORT_RETURNED))
    approval_days = _average_days(days for _, days in approvals)

    # What needs doing now, whichever year it belongs to.
    waiting = Event.objects.filter(status=S.SUBMITTED).count()
    to_check = Event.objects.filter(status=S.REPORT_SUBMITTED).count()
    overdue = sum(e.report_overdue for e in Event.objects.filter(status=S.APPROVED, end__lte=timezone.now()))

    stages = Counter(e.display_status for e in events)
    order = [str(S(s).label) for s in (S.DRAFT, S.SUBMITTED, S.CHANGES_REQUESTED, S.APPROVED)]
    order += ["Report due", "Report overdue"] + [str(S(s).label) for s in (S.REPORT_SUBMITTED, S.REPORT_RETURNED, S.CLOSED, S.REJECTED, S.CANCELLED)]

    on_time, late = _punctuality(events)
    n_on_time, n_late = Counter(e.club_id for e in on_time), Counter(e.club_id for e in late)

    logs = ActivityLog.objects.filter(event__in=events, to_status__in=[S.CHANGES_REQUESTED, S.REJECTED, S.REPORT_RETURNED])
    sent_back = Counter((club, to) for club, old, to in logs.values_list("event__club_id", "from_status", "to_status") if old != to)
    proposed = Counter(e.club_id for e in events if e.status != S.DRAFT)

    held = [e for e in events if e.status in Event.PUBLIC_STATUSES]
    weekdays = Counter(timezone.localtime(e.start).weekday() for e in held)
    active = {e.club_id for e in events if e.status not in (S.DRAFT, S.REJECTED, S.CANCELLED)}
    quiet, limit = [], timezone.now() - timedelta(days=QUIET_DAYS)
    for club in clubs:
        logins = [m.user.last_login for m in club.office_bearers() if m.user.last_login]
        if club.pk not in active or not logins or max(logins) < limit:
            last = timezone.localtime(max(logins)).strftime("%d %b %Y") if logins else "Never"
            quiet.append((club.name, "Yes" if club.pk in active else "No", last))

    return Analysis(OFFICE, "Office analytics", year, [
        ("Waiting for approval now", show(waiting)), ("Reports to check now", show(to_check)),
        ("Reports overdue now", show(overdue)), ("Average days to answer a proposal", show(approval_days)),
    ], [
        Section("Events at each stage", "bars", ["Stage", "Events"], [(s, stages[s]) for s in order if stages[s]]),
        Section("Reports on time and late", "bars", ["Club", "On time", "Late"],
                [(c.name, n_on_time[c.pk], n_late[c.pk]) for c in clubs if n_on_time[c.pk] or n_late[c.pk]], "Late includes reports that are overdue now."),
        Section("Days to answer a proposal", "columns", ["Month", "Average days"], _monthly_average(year, approvals), "By the month of the answer."),
        Section("Days to check a report", "columns", ["Month", "Average days"], _monthly_average(year, checks), "By the month of the answer."),
        Section("Proposals and reports sent back", "table", ["Club", "Proposals", "Changes requested", "Rejected", "Reports sent back"],
                [(c.name, proposed[c.pk], *(sent_back[c.pk, s] for s in (S.CHANGES_REQUESTED, S.REJECTED, S.REPORT_RETURNED))) for c in clubs if proposed[c.pk]]),
        Section("Most used venues", "bars", ["Venue", "Events"], _ranked(Counter(e.venue_label for e in held), 10), "Approved events, up to 10 venues."),
        Section("Busiest days of the week", "columns", ["Day", "Events"],
                [(d, weekdays[i]) for i, d in enumerate("Mon Tue Wed Thu Fri Sat Sun".split())], "By the day an approved event starts."),
        Section("Clubs that may need a reminder", "table", ["Club", "Event this year", "Last login"], quiet,
                f"No event this year, or no login in the last {QUIET_DAYS} days."),
    ])


# ------------------------------------------------------------------ management
def _budget(rows):
    return [(label, estimated, spent) for label, estimated, spent in rows if estimated or spent]


def _management(year):
    events = _events(year, status=S.CLOSED, report__isnull=False)
    by_club, by_type = defaultdict(list), Counter(e.get_event_type_display() for e in events)
    monthly_events, monthly_people = Counter(), Counter()
    for e in events:
        by_club[e.club].append(e)
        monthly_events[_month(e.start)] += 1
        monthly_people[_month(e.start)] += e.report.actual_participants
    spent = sum(e.report.actual_expenditure for e in events)
    note = "Events with an accepted report."

    sections = [
        Section("Events by month", "columns", ["Month", "Events"], _by_month(year, monthly_events), note),
        Section("Participants by month", "columns", ["Month", "Participants"], _by_month(year, monthly_people), note),
    ]
    last = AcademicYear.objects.filter(end_date__lt=year.start_date).order_by("-start_date").first() if year else None
    before = _events(last, status=S.CLOSED, report__isnull=False) if last else []
    if before:
        spent_before = sum(e.report.actual_expenditure for e in before)
        sections.append(Section("Compared with last year", "table", ["", str(last), str(year)], [
            ("Events", len(before), len(events)), ("Participants", _people(before), _people(events)),
            ("From outside", _outside(before), _outside(events)), ("Money spent", show(spent_before, "₹"), show(spent, "₹")),
        ]))
    groups = []
    for value, label in Club.CATEGORY_CHOICES:
        mine = [e for e in events if e.club.category == value]
        groups.append((label, len({e.club_id for e in mine}), len(mine), _people(mine)))
    ranking = sorted(by_club.items(), key=lambda kv: (-len(kv[1]), -_people(kv[1]), kv[0].name))
    sections += [
        Section("Technical and non-technical", "table", ["Category", "Active clubs", "Events", "Participants"], groups if events else [], note),
        Section("Types of event", "bars", ["Type", "Events"], _ranked(by_type), note),
        Section("Most active clubs", "table", ["Club", "Events", "Participants"], [(c.name, len(es), _people(es)) for c, es in ranking], note),
        *_attendance(_events(year, status__in=Event.PUBLIC_STATUSES)),
        Section("Budget and spending by club", "bars", ["Club", "Estimated", "Spent"], _budget(
            (c.name, sum(e.estimated_budget for e in es), sum(e.report.actual_expenditure for e in es)) for c, es in ranking), note, "₹"),
    ]
    return Analysis(MANAGEMENT, "Club analytics", year, [
        ("Events held", show(len(events))), ("Participants", show(_people(events))),
        ("From other colleges and guests", show(_outside(events))), ("Money spent", show(spent, "₹")),
    ], sections)


# ------------------------------------------------------------------ one club
def _club(year, club):
    everything = _events(year, club=club)
    events = [e for e in everything if e.status == S.CLOSED and hasattr(e, "report")]
    others = _events(year, status=S.CLOSED, report__isnull=False)
    average = _average(e.report.actual_participants for e in events)
    on_time, late = _punctuality(everything)
    public = [e for e in everything if e.status in Event.PUBLIC_STATUSES]
    again = (
        Attendee.objects.filter(event__in=public, kind=Attendee.Kind.STUDENT).values("roll")
        .annotate(n=Count("event", distinct=True)).filter(n__gt=1).order_by().count()
    )
    note = "Events with an accepted report."

    def name(e):
        return f"{e.title} ({timezone.localtime(e.start):%d %b})"

    return Analysis(CLUB, f"{club.name} analytics", year, [
        ("Our events", show(len(events))), ("Our participants", show(_people(events))), ("Average per event", show(average)),
        ("Reports on time", f"{len(on_time)} of {len(on_time) + len(late)}"), ("Students who came again", show(again)),
    ], [
        Section("Expected and actual participants", "bars", ["Event", "Expected", "Actual"],
                [(name(e), e.expected_participants, e.report.actual_participants) for e in events], note),
        Section("Budget and spending", "bars", ["Event", "Estimated", "Spent"],
                _budget((name(e), e.estimated_budget, e.report.actual_expenditure) for e in events), note, "₹"),
        *_attendance(public),
        Section("Average participants per event", "bars", ["", "Participants"],
                [("Our club", average), ("All clubs together", _average(e.report.actual_participants for e in others))] if events else [], note),
    ])


# ------------------------------------------------------------------ downloads
def as_csv(analysis):
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow([csv_safe(analysis.title), str(analysis.year or "")])
    w.writerow(["Generated", timezone.localtime().strftime("%Y-%m-%d %H:%M")])
    w.writerow([])
    for label, text in analysis.tiles:
        w.writerow([label, text])
    for s in analysis.sections:
        w.writerow([])
        w.writerow([s.title, s.note])
        w.writerow([f"{h} ({s.unit})" if s.unit and i else h for i, h in enumerate(s.headers)])
        for row in s.rows if not s.empty else [("No data yet",)]:
            w.writerow([csv_safe(v) for v in row])
    return out.getvalue().encode("utf-8-sig")


def as_pdf(analysis):
    from reportlab.graphics.shapes import Drawing, Rect
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import HRFlowable, KeepTogether, Paragraph, Spacer, Table

    hexc = colors.HexColor
    base = report_format.base_style()
    small = ParagraphStyle("small", parent=base, fontSize=9.5, leading=12)
    muted = ParagraphStyle("muted", parent=small, textColor=hexc(report_format.MUTED))
    bold = ParagraphStyle("bold", parent=small, fontName="Report-Bold")
    title = ParagraphStyle("title", parent=base, fontName="Report-Bold", fontSize=17, leading=22, alignment=1)
    centre = ParagraphStyle("centre", parent=muted, alignment=1, spaceAfter=5)
    heading = ParagraphStyle("heading", parent=base, fontName="Report-Bold", fontSize=12.5, leading=16, spaceBefore=12, keepWithNext=1)
    figure = ParagraphStyle("figure", parent=base, fontName="Report-Bold", fontSize=16, leading=20)

    def p(text, style=small):
        return Paragraph(report_format.printable(text), style)

    generated = f"{timezone.localtime():%d %b %Y, %I:%M %p}"
    doc, output = report_format.new_document(f"{analysis.title} {analysis.year or ''}", settings.PORTAL["SITE_NAME"])
    width = doc.width
    story = report_format.logo_flowables()
    story += [p(analysis.title, title), p(f"Academic year {analysis.year or '—'} · generated {generated}", centre),
              HRFlowable(width="100%", thickness=1.2, color=hexc(report_format.INK), spaceAfter=6)]
    n = len(analysis.tiles)
    story.append(Table([[p(text, figure) for _, text in analysis.tiles], [p(label, muted) for label, _ in analysis.tiles]], colWidths=[width / n] * n,
                       style=[("LEFTPADDING", (0, 0), (-1, -1), 0), ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 1), (-1, 1), 0)]))

    bar_width = width * 0.5
    for s in analysis.sections:
        head = [p(s.title, heading)] + ([p(s.note, muted)] if s.note else [])
        if s.empty:
            story.append(KeepTogether(head + [p("No data yet.")]))
            continue
        if s.kind == "table":
            rows = [[p(h, bold) for h in s.headers]] + [[p(show(v)) for v in row] for row in s.rows]
            rest = len(s.headers) - 1
            body = Table(rows, colWidths=[width * 0.4] + [width * 0.6 / rest] * rest, repeatRows=1,
                         style=[("LINEBELOW", (0, 0), (-1, -1), 0.5, hexc(report_format.LINE)), ("BACKGROUND", (0, 0), (-1, 0), hexc(report_format.SHADE)),
                                ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)])
        else:  # on paper, months are drawn as bars as well
            if s.series:
                key = [cell for name, color in s.series for cell in (_swatch(color), p(name))]
                head.append(Table([key], colWidths=[14, 80] * len(s.series), hAlign="LEFT", style=[("LEFTPADDING", (0, 0), (-1, -1), 0), ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
            rows, styles = [], [("TOPPADDING", (0, 0), (-1, -1), 1.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5), ("LEFTPADDING", (0, 0), (0, -1), 0),
                                ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]
            for item in s.drawn:
                first = len(rows)
                for i, cell in enumerate(item["cells"]):
                    d = Drawing(bar_width, 9)
                    if cell["percent"]:
                        d.add(Rect(0, 0, max(bar_width * cell["percent"] / 100, 0.6), 9, fillColor=hexc(cell["color"]), strokeColor=None))
                    rows.append([p(item["label"]) if i == 0 else "", d, p(cell["text"])])
                styles.append(("SPAN", (0, first), (0, len(rows) - 1)))
                if len(item["cells"]) > 1:
                    styles.append(("BOTTOMPADDING", (0, len(rows) - 1), (-1, len(rows) - 1), 6))
            body = Table(rows, colWidths=[width * 0.33, bar_width + 12, width * 0.17 - 12], style=styles)
        # Keep the heading with its chart; long ones may continue on the next page.
        flow = [*head, Spacer(1, 3), body]
        story += [KeepTogether(flow)] if len(s.rows) <= 20 else flow
    doc.build(story, canvasmaker=report_format.numbered_canvas(f"{analysis.title} · {analysis.year or ''}"))
    return output.getvalue()


def _swatch(color):
    from reportlab.graphics.shapes import Drawing, Rect
    from reportlab.lib import colors

    d = Drawing(9, 9)
    d.add(Rect(0, 0, 9, 9, fillColor=colors.HexColor(color), strokeColor=None))
    return d
