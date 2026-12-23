"""
The approval workflow in one place.

Every status change goes through `perform(...)`, which
  1. checks the user is allowed to do it,
  2. checks the event is in the right status,
  3. applies the business rules,
  4. writes a permanent ActivityLog entry,
  5. emails the people who need to know.
"""
import logging
import threading
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone

from .attendance import sync_report
from .models import ActivityLog, Event, Roles, clubs_managed_by, is_office
from .report_format import assign_reference

log = logging.getLogger(__name__)
RULES = settings.PORTAL
S = Event.Status


class WorkflowError(Exception):
    pass


@dataclass(frozen=True)
class Action:
    key: str
    label: str
    actor: str  # "club" or "office" or "either"
    from_statuses: tuple
    to_status: str
    needs_comment: bool = False
    style: str = "primary"
    confirm: str = ""


ACTIONS = {
    a.key: a
    for a in [
        Action("submit", "Submit for approval", "club", (S.DRAFT, S.CHANGES_REQUESTED), S.SUBMITTED),
        Action("withdraw", "Withdraw to draft", "club", (S.SUBMITTED,), S.DRAFT, style="secondary"),
        Action("approve", "Approve", "office", (S.SUBMITTED,), S.APPROVED, style="ok"),
        Action("request_changes", "Request changes", "office", (S.SUBMITTED,), S.CHANGES_REQUESTED, needs_comment=True, style="warn"),
        Action("reject", "Reject", "office", (S.SUBMITTED,), S.REJECTED, needs_comment=True, style="bad",
               confirm="Reject this proposal? The club will see your reason."),
        Action("cancel", "Cancel event", "either", (S.DRAFT, S.SUBMITTED, S.CHANGES_REQUESTED, S.APPROVED), S.CANCELLED,
               needs_comment=True, style="secondary", confirm="Cancel this event? This cannot be undone."),
        Action("submit_report", "Submit report", "club", (S.APPROVED, S.REPORT_RETURNED), S.REPORT_SUBMITTED),
        Action("accept_report", "Accept report and close", "office", (S.REPORT_SUBMITTED,), S.CLOSED, style="ok"),
        Action("return_report", "Send report back", "office", (S.REPORT_SUBMITTED,), S.REPORT_RETURNED, needs_comment=True, style="warn"),
    ]
}


# ------------------------------------------------------------------ permissions
def can_manage(user, event):
    return clubs_managed_by(user).filter(pk=event.club_id).exists()


def can_edit_proposal(user, event):
    return event.status in Event.CLUB_EDITABLE and can_manage(user, event)


def can_edit_report(user, event):
    if not can_manage(user, event):
        return False
    return event.awaiting_report or event.status == S.REPORT_RETURNED


def can_edit_page(user, event):
    """The poster and links for students: the club until the event ends, the office always."""
    if event.status in (S.REJECTED, S.CANCELLED):
        return False
    return is_office(user) or (event.end > timezone.now() and can_manage(user, event))


def _actor_ok(user, event, action):
    office = is_office(user)
    club = can_manage(user, event)
    if action.actor == "office":
        return office
    if action.actor == "club":
        return club
    return office or club


def _status_ok(event, action):
    if event.status not in action.from_statuses:
        return False
    if action.key == "submit_report" and event.status == S.APPROVED and not event.has_ended:
        return False
    if action.key == "cancel" and event.status == S.APPROVED and event.has_ended:
        return False
    return True


def available_actions(user, event):
    return [a for a in ACTIONS.values() if _status_ok(event, a) and _actor_ok(user, event, a)]


# ------------------------------------------------------------------ rules
def submission_problems(event):
    """Reasons a club cannot submit this proposal right now (empty list = OK)."""
    problems = []
    now = timezone.now()
    if event.end <= event.start:
        problems.append("The end time must be after the start time.")
    lead = RULES["MIN_LEAD_DAYS"]
    # With no notice period, an event may be proposed until it ends, so it can start right away.
    if (event.start if lead else event.end) <= now:
        problems.append("The event date is already in the past.")
    if lead and event.start < now + timedelta(days=lead):
        problems.append(
            f"Proposals must be submitted at least {lead} days before the event. "
            f"Contact the {RULES['OFFICE_NAME']} directly for urgent requests."
        )
    if RULES["BLOCK_ON_OVERDUE_REPORT"]:
        overdue = event.club.overdue_reports()
        if overdue:
            titles = ", ".join(e.title for e in overdue[:3])
            problems.append(f"This club has an overdue event report ({titles}). Upload it before proposing new events.")
    return problems


def report_problems(event):
    problems = []
    report = getattr(event, "report", None)
    if report is None:
        return ["Fill in the event report first."]
    if not report.attendance_file:
        problems.append("Upload the attendance sheet.")
    n = report.photos.count()
    if n < RULES["MIN_REPORT_PHOTOS"]:
        problems.append(f"Add at least {RULES['MIN_REPORT_PHOTOS']} photos (currently {n}).")
    return problems


# ------------------------------------------------------------------ perform
@transaction.atomic
def perform(user, event, key, comment=""):
    action = ACTIONS.get(key)
    if action is None:
        raise WorkflowError("Unknown action.")
    event = Event.objects.select_for_update().get(pk=event.pk)
    if not _actor_ok(user, event, action):
        raise WorkflowError("You do not have permission to do this.")
    if not _status_ok(event, action):
        raise WorkflowError(f"This cannot be done while the event is '{event.display_status}'.")
    comment = (comment or "").strip()
    if action.needs_comment and not comment:
        raise WorkflowError("Please write a reason or comment.")

    if key == "submit":
        problems = submission_problems(event)
        if problems:
            raise WorkflowError(" ".join(problems))
        event.submitted_at = timezone.now()
    elif key == "submit_report":
        if hasattr(event, "report"):
            sync_report(event.report)  # include corrections made to the list since the report was saved
        problems = report_problems(event)
        if problems:
            raise WorkflowError(" ".join(problems))
        event.report.submitted_by = user
        event.report.submitted_at = timezone.now()
        event.report.save(update_fields=["submitted_by", "submitted_at"])
        assign_reference(event.report)
    elif key in ("approve", "request_changes", "reject"):
        event.decided_by = user
        event.decided_at = timezone.now()
        event.office_remarks = comment
    elif key in ("accept_report", "return_report"):
        event.report.verified_by = user if key == "accept_report" else None
        event.report.verified_at = timezone.now() if key == "accept_report" else None
        event.report.save(update_fields=["verified_by", "verified_at"])
        event.office_remarks = comment or event.office_remarks

    old = event.status
    event.status = action.to_status
    event.save()
    ActivityLog.objects.create(
        event=event, actor=user, action=action.label, from_status=old, to_status=event.status, comment=comment
    )
    transaction.on_commit(lambda: notify(event, action, user, comment))
    return event


def log_activity(event, user, label, comment=""):
    ActivityLog.objects.create(event=event, actor=user, action=label, from_status=event.status, to_status=event.status, comment=comment)


# ------------------------------------------------------------------ email
def office_emails():
    User = get_user_model()
    emails = set(settings.SWO_NOTIFY_EMAILS)
    emails |= set(
        User.objects.filter(groups__name=Roles.OFFICE, is_active=True).exclude(email="").values_list("email", flat=True)
    )
    return sorted(emails)


def _send(subject, body, recipients):
    if not recipients:
        return
    try:
        send_mail(f"[{RULES['SHORT_NAME']}] {subject}", body, settings.DEFAULT_FROM_EMAIL, recipients, fail_silently=False)
    except Exception:  # email problems must never block the workflow
        log.exception("Could not send email: %s", subject)


def notify(event, action, user, comment=""):
    link = f"{RULES['SITE_URL']}{event.get_absolute_url()}"
    who = user.get_full_name() or user.username
    when = timezone.localtime(event.start).strftime("%d %b %Y, %I:%M %p")
    head = f"{event.title}\nClub: {event.club.name}\nDate: {when}\nVenue: {event.venue_label}\n"
    note = f"\nComment from {who}:\n{comment}\n" if comment else ""
    to_office = action.key in ("submit", "submit_report", "withdraw") or (action.key == "cancel" and not is_office(user))
    recipients = office_emails() if to_office else event.club.notify_emails()
    subject = {
        "submit": f"New proposal: {event.title}",
        "withdraw": f"Proposal withdrawn: {event.title}",
        "approve": f"Approved: {event.title}",
        "request_changes": f"Changes requested: {event.title}",
        "reject": f"Not approved: {event.title}",
        "cancel": f"Cancelled: {event.title}",
        "submit_report": f"Report submitted: {event.title}",
        "accept_report": f"Report accepted: {event.title}",
        "return_report": f"Report needs corrections: {event.title}",
    }[action.key]
    extra = ""
    if action.key == "approve":
        due = timezone.localtime(event.report_due_at).strftime("%d %b %Y")
        extra = f"\nAfter the event, upload the report by {due}.\n"
    body = f"{subject}\n\n{head}{note}{extra}\nOpen: {link}\n"
    if settings.EMAIL_BACKGROUND:
        # Not a daemon thread: a restarting server finishes sending first.
        threading.Thread(target=_send, args=(subject, body, recipients)).start()
    else:
        _send(subject, body, recipients)
