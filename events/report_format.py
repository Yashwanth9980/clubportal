"""The standard event report: its questions, its reference number and the printable PDF."""
import unicodedata
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

from django.conf import settings
from django.db.models import Max, Q
from django.template.defaultfilters import floatformat
from django.utils import timezone

from .models import Club, Event, EventReport, ReportDesign

T = Event.EventType

# Section 5 depends on the type of event: key -> (label, help text, required).
_TRAINING = {
    "topics": ("Topics covered", "One per line.", True),
    "skills": ("Skills learned", "", True),
    "tools": ("Tools or software used", "", False),
}
_CONTEST = {
    "teams": ("Teams and participants", "For example: 24 teams, 80 participants.", True),
    "judges": ("Judges", "Name and organisation, one per line.", True),
    "winners": ("Winners and prizes", "One per line.", True),
}
RESULT_FIELDS = {
    T.WORKSHOP: _TRAINING,
    T.BOOTCAMP: _TRAINING,
    T.TALK: {
        "speaker": ("Speaker profile", "Name, designation, organisation and a short introduction.", True),
        "key_points": ("Key points of the talk", "One per line.", True),
    },
    T.HACKATHON: _CONTEST,
    T.COMPETITION: _CONTEST,
    T.EXHIBITION: {
        "projects": ("Projects shown", "One per line.", True),
        "visitors": ("Visitors", "Number of visitors and any special guests.", True),
    },
    T.INDUSTRY: {
        "company": ("Company or place visited", "", True),
        "learned": ("What the students learned", "", True),
    },
    T.CULTURAL: {
        "performances": ("Performances", "One per line.", True),
        "chief_guest": ("Chief guest", "", False),
        "winners": ("Winners and prizes", "One per line.", False),
    },
    T.OUTREACH: {
        "activity": ("Activity done", "", True),
        "people_helped": ("People reached", "Who was helped, and about how many.", True),
        "partner": ("Partner organisation", "", False),
    },
    T.EXTERNAL: {
        "host": ("Host and event", "Who organised it, and where.", True),
        "team": ("Our team", "One name per line.", True),
        "award": ("Result or award", "", True),
    },
}
_OTHER = {"highlights": ("Main results", "One per line.", True)}


def result_fields(event):
    return RESULT_FIELDS.get(event.event_type, _OTHER)


def results(report):
    """Answers to section 5 as (label, text), for the event page and the PDF."""
    return [(label, report.results[key]) for key, (label, *_) in result_fields(report.event).items() if report.results.get(key)]


# ------------------------------------------------------------------ reference number
def reference_head(event, report=None):
    """The fixed part, e.g. "Atria/DRONE/2026-27/", or None while the club has no short form.
    A report that already has a reference keeps the part it was given."""
    if report and report.reference:
        return report.reference.rsplit("/", 1)[0] + "/"
    if not event.club_id or not event.club.report_code or not event.academic_year_id:
        return None
    return f"{ReportDesign.load().reference_prefix}/{event.club.report_code}/{event.academic_year.name}/"


def number_taken(event, number, head=None):
    """Whether another report of this club and year has this number, or has asked for it in a draft."""
    others = EventReport.objects.exclude(event_id=event.pk)
    same_year = Q(event__club=event.club_id, event__academic_year=event.academic_year_id, reference_number=number)
    return others.filter(same_year | Q(reference=f"{head}{number:03d}")).exists()


def next_number(event, head=None):
    """One more than the club's highest number this year."""
    given = EventReport.objects.filter(event__club=event.club_id, event__academic_year=event.academic_year_id).exclude(reference=None)
    number = (given.aggregate(last=Max("reference_number"))["last"] or 0) + 1
    while number_taken(event, number, head):
        number += 1
    return number


def assign_reference(report):
    """Give the report its reference, e.g. Atria/DRONE/2026-27/001: the number the club
    typed in the report, or else the next one.

    Needs the club's short form. Without it the report stays unnumbered until the
    admin enters one. Call inside a transaction.
    """
    if report.reference:
        return
    event = report.event
    event.club = Club.objects.select_for_update().get(pk=event.club_id)  # one number at a time per club
    head = reference_head(event)
    if not head:
        return
    if not report.reference_number or number_taken(event, report.reference_number, head):
        report.reference_number = next_number(event, head)
    report.reference = f"{head}{report.reference_number:03d}"
    report.save(update_fields=["reference", "reference_number"])


def assign_missing_references(club):
    """Number the reports that were submitted before the club had a short form."""
    waiting = EventReport.objects.filter(event__club=club, reference=None, submitted_at__isnull=False)
    for report in waiting.select_related("event__academic_year").order_by("submitted_at"):
        assign_reference(report)


# ------------------------------------------------------------------ PDF
FONT_DIR = Path(__file__).parent / "fonts"
INK, MUTED, LINE, SHADE = "#1b1f2e", "#5b6172", "#b9bfce", "#eef0f6"
PHOTO_PIXELS = 900


def fonts():
    """Register the fonts once. Returns the characters they can print."""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    if "Report" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("Report", str(FONT_DIR / "Carlito-Regular.ttf")))
        pdfmetrics.registerFont(TTFont("Report-Bold", str(FONT_DIR / "Carlito-Bold.ttf")))
        pdfmetrics.registerFontFamily("Report", normal="Report", bold="Report-Bold", italic="Report", boldItalic="Report-Bold")
    return pdfmetrics.getFont("Report").face.charToGlyph


def _date(value):
    return f"{value.day} {value:%b %Y}" if value else "—"


def _when(report):
    start, end = timezone.localtime(report.event.start), timezone.localtime(report.event.end)
    if start.date() != end.date():
        return f"{_date(start)}, {start:%I:%M %p} – {_date(end)}, {end:%I:%M %p}"
    if report.held_on != start.date():  # held on another day than planned, so the times may differ too
        return _date(report.held_on)
    return f"{_date(start)}, {start:%I:%M %p} – {end:%I:%M %p}"


def _money(value):
    return f"₹{floatformat(value, '-2g')}"


def base_style():
    from reportlab.lib.colors import HexColor
    from reportlab.lib.styles import ParagraphStyle

    fonts()
    return ParagraphStyle("base", fontName="Report", fontSize=11, leading=14.5, textColor=HexColor(INK))


def printable(text):
    """Escape markup, and drop emoji and control characters that the font cannot print."""
    glyphs = fonts()
    return escape("".join(
        c for c in str(text) if ord(c) in glyphs or unicodedata.category(c) not in ("So", "Sk", "Cc", "Cf", "Cs", "Co", "Cn", "Mn")
    ))


def new_document(title, author, subject=""):
    """An empty A4 document and the buffer it is written to."""
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.platypus import BaseDocTemplate, Frame, PageTemplate

    buffer = BytesIO()
    doc = BaseDocTemplate(
        buffer, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=14 * mm, bottomMargin=18 * mm,
        title=title, author=author, subject=subject,
    )
    # No padding, so that text and tables share the same left edge.
    doc.addPageTemplates(PageTemplate(frames=[Frame(
        doc.leftMargin, doc.bottomMargin, doc.width, doc.height, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)]))
    return doc, buffer


def logo_flowables():
    """The college logo for the top of the first page, if the admin has uploaded one."""
    from reportlab.lib.units import mm
    from reportlab.platypus import Image, Spacer

    logo = ReportDesign.load().logo
    if not logo or not (picture := read_picture(logo, 1200, keep_png=True)):
        return []
    data, w, h = picture
    scale = min(110 * mm / w, 26 * mm / h)
    return [Image(data, w * scale, h * scale, hAlign="LEFT"), Spacer(1, 4)]


def numbered_canvas(footer, draft=False):
    from reportlab.lib.colors import HexColor
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.pdfgen.canvas import Canvas

    class NumberedCanvas(Canvas):
        """Adds "Page 1 of 4" and the DRAFT mark once the number of pages is known."""

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._pages = []

        def showPage(self):
            self._pages.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            for i, state in enumerate(self._pages, start=1):
                self.__dict__.update(state)
                if draft:
                    self.saveState()
                    self.setFillColor(HexColor("#8a90a3"), alpha=0.16)
                    self.setFont("Report-Bold", 120)
                    self.translate(A4[0] / 2, A4[1] / 2)
                    self.rotate(50)
                    self.drawCentredString(0, -40, "DRAFT")
                    self.restoreState()
                self.setFont("Report", 9)
                self.setFillColor(HexColor(MUTED))
                self.drawString(18 * mm, 10 * mm, footer)
                self.drawRightString(A4[0] - 18 * mm, 10 * mm, f"Page {i} of {len(self._pages)}")
                super().showPage()
            super().save()

    return NumberedCanvas


def build_pdf(report):
    """The whole report as PDF bytes."""
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import HRFlowable, Image, KeepTogether, LongTable, PageBreak, Paragraph, Spacer, Table

    event, club = report.event, report.event.club
    final = event.status == Event.Status.CLOSED
    reference = report.reference or "not yet assigned"
    if not report.reference and report.reference_number and (head := reference_head(event)):
        reference = f"{head}{report.reference_number:03d}"  # what the club typed, for the preview
    hexc = colors.HexColor

    base = base_style()
    small = ParagraphStyle("small", parent=base, fontSize=9.5, leading=12)
    bold = ParagraphStyle("bold", parent=base, fontName="Report-Bold")
    small_bold = ParagraphStyle("small_bold", parent=small, fontName="Report-Bold")
    para = ParagraphStyle("para", parent=base, spaceAfter=4)
    bullet = ParagraphStyle("bullet", parent=base, leftIndent=12, bulletIndent=2, spaceAfter=2)
    label = ParagraphStyle("label", parent=bold, spaceBefore=4, spaceAfter=1, keepWithNext=1)
    section = ParagraphStyle("section", parent=bold, fontSize=13, leading=16, spaceBefore=12, spaceAfter=5, keepWithNext=1)
    centre = ParagraphStyle("centre", parent=base, alignment=TA_CENTER)
    caption = ParagraphStyle("caption", parent=small, alignment=TA_CENTER, textColor=hexc(MUTED))
    club_style = ParagraphStyle("club", parent=centre, fontName="Report-Bold", fontSize=18, leading=22)
    title_style = ParagraphStyle("title", parent=centre, fontName="Report-Bold", fontSize=13, leading=18, spaceAfter=5)

    def p(text, style=base):
        return Paragraph(printable(text), style)

    def lines(text):
        return [line.strip() for line in str(text or "").splitlines() if line.strip()]

    def prose(text, bullets=False):
        """Paragraphs; a line that starts with a dash or bullet becomes a list item."""
        out, rows = [], lines(text)
        for line in rows:
            stripped = line.lstrip("-•*– ").strip() if line[0] in "-•*–" else None
            if (bullets and len(rows) > 1) or stripped:
                out.append(Paragraph(printable(stripped or line), bullet, bulletText="•"))
            else:
                out.append(p(line, para))
        return out or [p("—", para)]

    doc, buffer = new_document(f"Event report - {event.title}", club.name, reference)
    width = doc.width
    grid = [
        ("GRID", (0, 0), (-1, -1), 0.6, hexc(LINE)), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]
    head_row = ("BACKGROUND", (0, 0), (-1, 0), hexc(SHADE))
    story = []

    # ---- heading
    story += logo_flowables()
    story += [p(club.name, club_style), p("EVENT REPORT", title_style), HRFlowable(width="100%", thickness=1.2, color=hexc(INK), spaceAfter=3)]
    right = ParagraphStyle("right", parent=base, alignment=2)
    story.append(Table(
        [[Paragraph(f"<b>Ref:</b> {printable(reference)}", base), Paragraph(f"<b>Date:</b> {_date(report.submitted_at and timezone.localtime(report.submitted_at))}", right)]],
        colWidths=[width * 0.65, width * 0.35], style=[("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0)],
    ))

    number = iter(range(1, 20))

    def heading(text):
        story.append(p(f"{next(number)}. {text}", section))

    # ---- 1 to 4
    heading("Event details")
    rows = [
        ("Event title", event.title), ("Organised by", f"{club.name} ({club.get_category_display()})"),
        ("Type of event", event.get_event_type_display()), ("Date and time", _when(report)), ("Venue", event.venue_label),
        ("Open to", event.get_audience_display()), ("Resource person", event.resource_person or "—"),
        ("Faculty coordinator", report.faculty_coordinator or "—"),
    ]
    story.append(Table([[p(a, bold), p(b)] for a, b in rows], colWidths=[width * 0.28, width * 0.72],
                       style=grid + [("BACKGROUND", (0, 0), (0, -1), hexc(SHADE))]))
    heading("Objectives")
    story += prose(report.objectives, bullets=True)
    heading("What happened")
    story += prose(report.summary)
    heading("Participation")
    ours = max(report.actual_participants - report.external_participants, 0)
    third = [width / 3] * 3
    story.append(Table(
        [[p("Our students", bold), p("Other colleges and guests", bold), p("Total", bold)], [p(ours), p(report.external_participants), p(report.actual_participants)]],
        colWidths=third, style=grid + [head_row],
    ))

    # ---- 5 to 7
    heading("Results")
    answers = results(report)
    for name, text in answers:
        story += [p(name, label), *prose(text, bullets=True)]
    if not answers:
        story += prose("")
    heading("Outcomes and feedback")
    for name, text in (("Outcomes", report.outcomes), ("Participant feedback", report.feedback),
                       ("Improvements for next time", report.improvements), ("Social media", report.social_links)):
        if text:
            story += [p(name, label), *prose(text)]
    heading("Budget")
    story.append(Table(
        [[p("Estimated", bold), p("Spent", bold), p("Source of funds", bold)],
         [p(_money(event.estimated_budget)), p(_money(report.actual_expenditure)), p(event.budget_source or "—")]],
        colWidths=third, style=grid + [head_row],
    ))

    # ---- 8 photographs, two in a row
    cells = []
    for photo in report.photos.all():
        if picture := read_picture(photo.image, PHOTO_PIXELS):
            data, w, h = picture
            scale = min((width / 2 - 10) / w, 58 * mm / h)
            cells.append([Image(data, w * scale, h * scale), Spacer(1, 2), p(photo.caption, caption)])
    if cells:
        heading("Photographs")
        for i in range(0, len(cells), 2):  # one table per row, so that rows can flow to the next page
            pair = cells[i:i + 2] + [""] * (2 - len(cells[i:i + 2]))
            story.append(Table([pair], colWidths=[width / 2] * 2, style=[("ALIGN", (0, 0), (-1, -1), "CENTER"), ("VALIGN", (0, 0), (-1, -1), "TOP")]))

    # ---- 9 signatures and annexures
    blank = "_" * 26
    office = settings.PORTAL["OFFICE_NAME"]
    signatures = Table(
        [[Spacer(1, 17 * mm), "", ""], [p("Faculty Coordinator", bold), "", p(office, bold)],
         [p(f"Name: {report.faculty_coordinator or blank}"), "", p(f"Name: {blank}")], [p(f"Date: {blank}"), "", p(f"Date: {blank}")],
         ["", "", p("Office seal:")]],
        colWidths=[width * 0.44, width * 0.12, width * 0.44],
        style=[("LINEBELOW", (0, 0), (0, 0), 0.8, hexc(INK)), ("LINEBELOW", (2, 0), (2, 0), 0.8, hexc(INK)), ("LEFTPADDING", (0, 0), (-1, -1), 0),
               ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 1), (-1, -1), 3), ("BOTTOMPADDING", (0, 1), (-1, -1), 2)],
    )
    people = list(event.attendees.all()) if report.attendance_generated else []
    annexures = [f"Attendance list ({'on the next page' if people else 'attach the signed sheet'})"]
    if report.bills_file:
        annexures.append("Bills and receipts (attach)")
    if event.attachment:
        annexures.append("Brochure, schedule or poster (attach)")
    block = [p(f"{next(number)}. Signatures", section), signatures]
    if final:
        block += [Spacer(1, 6), p(f"Verified in the portal by the {office} on {_date(report.verified_at and timezone.localtime(report.verified_at))}.", small)]
    block += [Spacer(1, 8), p("Annexures", label)] + [p(f"{'ABC'[i]}. {name}") for i, name in enumerate(annexures)]
    story.append(KeepTogether(block))

    if people:
        story += [PageBreak(), p("Annexure A: Attendance list", section)]
        rows = [[p(t, small_bold) for t in ("No.", "Name", "USN / roll number", "Department or college", "Year")]]
        for i, a in enumerate(people, start=1):
            place = a.department if a.kind == a.Kind.STUDENT else a.college + (" (guest)" if a.kind == a.Kind.GUEST else "")
            rows.append([p(i, small), p(a.name, small), p(a.roll or "—", small), p(place, small), p(a.get_year_display() or "—", small)])
        story.append(LongTable(rows, colWidths=[width * f for f in (0.07, 0.29, 0.2, 0.3, 0.14)], repeatRows=1, style=grid + [head_row]))

    doc.build(story, canvasmaker=numbered_canvas(f"Ref: {reference}", draft=not final))
    return buffer.getvalue()


def read_picture(field, max_edge, keep_png=False):
    """(data, width, height) of an uploaded picture, made small enough for print; None if it cannot be read."""
    from PIL import Image as Pillow

    try:
        with field.storage.open(field.name) as f:
            img = Pillow.open(f)
            img.load()
    except (OSError, ValueError):
        return None
    img.thumbnail((max_edge, max_edge))
    data = BytesIO()
    if keep_png:
        img.convert("RGBA").save(data, "PNG")
    else:
        img.convert("RGB").save(data, "JPEG", quality=80)
    data.seek(0)
    return data, img.width, img.height
