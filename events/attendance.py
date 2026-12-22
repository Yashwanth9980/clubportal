"""QR check-in: rules, the changing code, and the attendance sheet for the report."""
import csv
import io
import time
from datetime import timedelta

from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from .models import Attendee, Event, clubs_managed_by, is_office, is_viewer

# The QR code changes this often. The previous code still works, so a scan just
# before the change is not lost; a forwarded link stops working after 1-2 minutes.
CODE_SECONDS = 60
# Check-in can run from this long before the start until this long after the end.
MARGIN = timedelta(hours=3)
# Safety limit, as the check-in form needs no login.
MAX_ATTENDEES = 5000


# ------------------------------------------------------------------ who and when
def can_run(user, event):
    return is_office(user) or clubs_managed_by(user).filter(pk=event.club_id).exists()


def can_see_list(user, event):
    return can_run(user, event) or is_viewer(user)


def in_window(event):
    return event.start - MARGIN <= timezone.now() <= event.end + MARGIN


def can_open(event):
    return event.status == Event.Status.APPROVED and in_window(event)


def is_open(event):
    return event.checkin_open and can_open(event)


def can_correct(event):
    """The list can be corrected until the report goes to the office."""
    if event.status == Event.Status.REPORT_RETURNED:
        return True
    return event.status == Event.Status.APPROVED and timezone.now() >= event.start - MARGIN


# ------------------------------------------------------------------ changing code
def _code(event, slot):
    return salted_hmac("events.checkin", f"{event.pk}:{slot}").hexdigest()[:20]


def current_code(event):
    return _code(event, int(time.time() // CODE_SECONDS))


def code_is_valid(event, code):
    slot = int(time.time() // CODE_SECONDS)
    return any(constant_time_compare(code, _code(event, s)) for s in (slot, slot - 1))


# ------------------------------------------------------------------ attendance sheet
def csv_safe(value):
    """Stop Excel from running user-entered text such as "=HYPERLINK(...)" as a formula."""
    if isinstance(value, str) and value.lstrip(" ").startswith(("=", "+", "-", "@", "\t", "\r", "\n")):
        return "'" + value
    return value


def sheet(event, contacts=False):
    """The list as CSV bytes. Contacts are left out of the copy stored in the report,
    because more people may open the report than may see phone numbers."""
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["No.", "Name", "USN / roll number", "Department", "Year", "Category", "College / organisation", "Checked in"]
               + (["Email", "Phone"] if contacts else []))
    for i, a in enumerate(event.attendees.all(), start=1):
        row = [i, a.name, a.roll, a.department, a.get_year_display(), a.get_kind_display(), a.college,
               timezone.localtime(a.created_at).strftime("%Y-%m-%d %H:%M")]
        w.writerow([csv_safe(v) for v in row + ([a.email, a.phone] if contacts else [])])
    return out.getvalue().encode("utf-8-sig")  # the mark makes Excel read names correctly


def counts(event):
    total = event.attendees.count()
    return {"total": total, "outside": event.attendees.exclude(kind=Attendee.Kind.STUDENT).count()}


def sync_report(report):
    """Attach the check-in list as the attendance sheet, unless the club uploaded its own."""
    if report.attendance_file and not report.attendance_generated:
        return
    has_list = report.event.attendees.exists()
    old, storage = report.attendance_file.name, report.attendance_file.storage
    if not has_list and not old:
        return
    if has_list:
        report.attendance_file.save("attendance.csv", ContentFile(sheet(report.event)), save=False)
    else:  # everyone was removed, so the old sheet is wrong
        report.attendance_file = ""
    report.attendance_generated = has_list
    report.save(update_fields=["attendance_file", "attendance_generated"])
    if old:
        transaction.on_commit(lambda: storage.delete(old))
