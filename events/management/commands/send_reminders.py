"""
Daily reminders. Schedule once a day (see README):

  - clubs: report due in 2 days, or overdue
  - office: proposals waiting longer than DECISION_DAYS, reports waiting to be verified
"""
from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from events.models import Event
from events.workflow import _send, office_emails

RULES = settings.PORTAL
S = Event.Status


class Command(BaseCommand):
    help = "Email daily reminders for pending reports and pending approvals."

    def handle(self, *args, **opts):
        now = timezone.now()
        base = RULES["SITE_URL"]
        sent = 0

        for e in Event.objects.filter(status__in=[S.APPROVED, S.REPORT_RETURNED], end__lte=now).select_related("club"):
            due = e.report_due_at
            if e.status == S.REPORT_RETURNED:
                subject = f"Report needs corrections: {e.title}"
            elif now > due:
                subject = f"OVERDUE report: {e.title}"
            elif due - now <= timedelta(days=2):
                subject = f"Report due {timezone.localtime(due):%d %b}: {e.title}"
            else:
                continue
            body = (
                f"{subject}\n\nClub: {e.club.name}\n"
                f"Upload the event report here: {base}{e.get_absolute_url()}\n"
            )
            if RULES["BLOCK_ON_OVERDUE_REPORT"] and now > due:
                body += "\nNew proposals from this club are blocked until the report is uploaded.\n"
            _send(subject, body, e.club.notify_emails())
            sent += 1

        waiting = Event.objects.filter(status=S.SUBMITTED).select_related("club").order_by("submitted_at")
        late = [e for e in waiting if e.decision_overdue]
        reports = Event.objects.filter(status=S.REPORT_SUBMITTED).select_related("club")
        if waiting or reports:
            lines = [f"Proposals awaiting decision: {waiting.count()} ({len(late)} past the {RULES['DECISION_DAYS']}-day target)"]
            lines += [f"  - {e.club.display_name}: {e.title} - {base}{e.get_absolute_url()}" for e in waiting[:20]]
            lines += ["", f"Reports awaiting verification: {reports.count()}"]
            lines += [f"  - {e.club.display_name}: {e.title} - {base}{e.get_absolute_url()}" for e in reports[:20]]
            _send("Daily summary: items waiting for you", "\n".join(lines) + "\n", office_emails())
            sent += 1

        self.stdout.write(self.style.SUCCESS(f"Reminders sent: {sent}"))
