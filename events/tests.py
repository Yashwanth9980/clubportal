import shutil
import tempfile
from datetime import timedelta
from io import BytesIO, StringIO

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import workflow
from .models import AcademicYear, ActivityLog, Club, Event, EventReport, Membership, ReportPhoto, Roles, Venue

TMP_MEDIA = tempfile.mkdtemp()


def jpeg(name="p.jpg", size=(2400, 1800)):
    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", size, (90, 120, 200)).save(buf, "JPEG", quality=95)
    return SimpleUploadedFile(name, buf.getvalue(), content_type="image/jpeg")


@override_settings(MEDIA_ROOT=TMP_MEDIA, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class WorkflowTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TMP_MEDIA, ignore_errors=True)

    def setUp(self):
        call_command("setup_portal", stdout=StringIO())
        U = get_user_model()
        self.year = AcademicYear.objects.get(is_current=True)
        self.office = U.objects.create_user("office", "office@x.org", "pw12345678")
        self.office.groups.add(Group.objects.get(name=Roles.OFFICE))
        self.viewer = U.objects.create_user("viewer", "v@x.org", "pw12345678")
        self.viewer.groups.add(Group.objects.get(name=Roles.VIEWER))
        self.pres = U.objects.create_user("pres", "pres@x.org", "pw12345678")
        self.member = U.objects.create_user("member", "m@x.org", "pw12345678")
        self.outsider = U.objects.create_user("outsider", "o@x.org", "pw12345678")
        self.club = Club.objects.create(name="AI Club", short_name="AI")
        self.other = Club.objects.create(name="Code Club")
        Membership.objects.create(user=self.pres, club=self.club, role="president", academic_year=self.year)
        Membership.objects.create(user=self.member, club=self.club, role="member", academic_year=self.year)
        self.hall = Venue.objects.create(name="Hall A", capacity=100)

    def make_event(self, days=20, hours=2, club=None, status=Event.Status.DRAFT, **kw):
        start = timezone.now() + timedelta(days=days)
        return Event.objects.create(
            club=club or self.club, title=kw.pop("title", "Workshop"), description="d", start=start,
            end=start + timedelta(hours=hours), venue=kw.pop("venue", self.hall), status=status,
            created_by=self.pres, **kw,
        )

    # ------------------------------------------------------------ happy path
    def test_full_lifecycle(self):
        e = self.make_event()
        with self.captureOnCommitCallbacks(execute=True):
            workflow.perform(self.pres, e, "submit")
        e.refresh_from_db()
        self.assertEqual(e.status, Event.Status.SUBMITTED)
        self.assertIn("office@x.org", mail.outbox[-1].to)

        with self.captureOnCommitCallbacks(execute=True):
            workflow.perform(self.office, e, "approve", "Go ahead")
        e.refresh_from_db()
        self.assertEqual(e.status, Event.Status.APPROVED)
        self.assertIn("pres@x.org", mail.outbox[-1].to)

        # report not possible before the event ends
        self.assertFalse(workflow.can_edit_report(self.pres, e))
        Event.objects.filter(pk=e.pk).update(start=timezone.now() - timedelta(hours=5), end=timezone.now() - timedelta(hours=3))
        e.refresh_from_db()
        self.assertTrue(e.awaiting_report)
        self.assertTrue(workflow.can_edit_report(self.pres, e))

        with self.assertRaises(workflow.WorkflowError):
            workflow.perform(self.pres, e, "submit_report")  # no report yet

        r = EventReport.objects.create(
            event=e, held_on=timezone.localdate(), actual_participants=40, summary="s", outcomes="o",
            attendance_file=SimpleUploadedFile("att.pdf", b"%PDF-1.4"),
        )
        for i in range(3):
            ReportPhoto.objects.create(report=r, image=jpeg(f"{i}.jpg"))
        workflow.perform(self.pres, e, "submit_report")
        workflow.perform(self.office, e, "return_report", "Sign the sheet")
        e.refresh_from_db()
        self.assertEqual(e.status, Event.Status.REPORT_RETURNED)
        workflow.perform(self.pres, e, "submit_report")
        workflow.perform(self.office, e, "accept_report")
        e.refresh_from_db()
        self.assertEqual(e.status, Event.Status.CLOSED)
        self.assertIsNotNone(e.report.verified_at)
        self.assertEqual(ActivityLog.objects.filter(event=e).count(), 6)

    # ------------------------------------------------------------ permissions
    def test_only_office_can_decide(self):
        e = self.make_event(status=Event.Status.SUBMITTED)
        for u in (self.pres, self.member, self.viewer, self.outsider):
            with self.assertRaises(workflow.WorkflowError):
                workflow.perform(u, e, "approve")

    def test_plain_member_and_outsider_cannot_submit(self):
        e = self.make_event()
        for u in (self.member, self.outsider, self.office):
            with self.assertRaises(workflow.WorkflowError):
                workflow.perform(u, e, "submit")

    def test_faculty_coordinator_can_submit(self):
        coord = get_user_model().objects.create_user("coord", "c@x.org", "pw12345678")
        self.club.faculty_coordinators.add(coord)
        e = self.make_event()
        workflow.perform(coord, e, "submit")
        e.refresh_from_db()
        self.assertEqual(e.status, Event.Status.SUBMITTED)

    def test_comment_required_for_reject(self):
        e = self.make_event(status=Event.Status.SUBMITTED)
        with self.assertRaises(workflow.WorkflowError):
            workflow.perform(self.office, e, "reject", "  ")
        workflow.perform(self.office, e, "reject", "Exam week")
        e.refresh_from_db()
        self.assertEqual(e.office_remarks, "Exam week")

    def test_wrong_status_rejected(self):
        e = self.make_event(status=Event.Status.APPROVED)
        with self.assertRaises(workflow.WorkflowError):
            workflow.perform(self.office, e, "approve")

    # ------------------------------------------------------------ rules
    def test_lead_time_rule(self):
        e = self.make_event(days=3)
        with self.assertRaisesMessage(workflow.WorkflowError, "at least 10 days"):
            workflow.perform(self.pres, e, "submit")

    def test_overdue_report_blocks_new_proposals(self):
        past = self.make_event(status=Event.Status.APPROVED)
        Event.objects.filter(pk=past.pk).update(start=timezone.now() - timedelta(days=20), end=timezone.now() - timedelta(days=20))
        e = self.make_event(title="New one")
        with self.assertRaisesMessage(workflow.WorkflowError, "overdue event report"):
            workflow.perform(self.pres, e, "submit")
        # another club is not affected
        other_bearer = get_user_model().objects.create_user("p2", "p2@x.org", "pw12345678")
        Membership.objects.create(user=other_bearer, club=self.other, role="secretary", academic_year=self.year)
        e2 = self.make_event(club=self.other, title="Other club")
        workflow.perform(other_bearer, e2, "submit")

    def test_clash_detection(self):
        a = self.make_event(status=Event.Status.APPROVED, title="A")
        b = self.make_event(title="B")
        Event.objects.filter(pk=b.pk).update(start=a.start + timedelta(hours=1), end=a.end + timedelta(hours=1))
        b.refresh_from_db()
        self.assertEqual(list(b.clashes()), [a])
        c = self.make_event(title="C", days=21)
        self.assertEqual(list(c.clashes()), [])

    def test_photo_is_compressed(self):
        e = self.make_event(status=Event.Status.APPROVED)
        r = EventReport.objects.create(event=e, held_on=timezone.localdate(), actual_participants=1, summary="s", outcomes="o",
                                       attendance_file=SimpleUploadedFile("a.pdf", b"x"))
        p = ReportPhoto.objects.create(report=r, image=jpeg(size=(4000, 3000)))
        from PIL import Image
        with Image.open(p.image.path) as im:
            self.assertLessEqual(max(im.size), 1600)

    # ------------------------------------------------------------ views
    def test_drafts_hidden_from_other_clubs_and_files_protected(self):
        e = self.make_event()
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(reverse("event_detail", args=[e.pk])).status_code, 404)
        e.status = Event.Status.APPROVED
        e.save()
        self.assertEqual(self.client.get(reverse("event_detail", args=[e.pk])).status_code, 200)
        r = EventReport.objects.create(event=e, held_on=timezone.localdate(), actual_participants=1, summary="s", outcomes="o",
                                       attendance_file=SimpleUploadedFile("att.pdf", b"%PDF"),
                                       bills_file=SimpleUploadedFile("bills.pdf", b"%PDF"))
        # outsider can see approved event but not its attendance or bills
        self.assertEqual(self.client.get(reverse("protected_file", args=[r.bills_file.name])).status_code, 403)
        self.client.force_login(self.viewer)
        self.assertEqual(self.client.get(reverse("protected_file", args=[r.bills_file.name])).status_code, 200)
        self.client.logout()
        resp = self.client.get(reverse("protected_file", args=[r.bills_file.name]))
        self.assertEqual(resp.status_code, 302)  # login required

    def test_create_and_submit_through_form(self):
        self.client.force_login(self.pres)
        start = (timezone.localtime() + timedelta(days=15)).replace(second=0, microsecond=0)
        resp = self.client.post(reverse("event_create"), {
            "club": self.club.pk, "title": "Intro to ML", "event_type": "workshop",
            "start": start.strftime("%Y-%m-%dT%H:%M"), "end": (start + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M"),
            "venue": self.hall.pk, "audience": "internal", "expected_participants": 50,
            "estimated_budget": "1000", "description": "Basics", "submit": "1",
        })
        e = Event.objects.get(title="Intro to ML")
        self.assertRedirects(resp, e.get_absolute_url())
        self.assertEqual(e.status, Event.Status.SUBMITTED)

    def test_office_action_via_post(self):
        e = self.make_event(status=Event.Status.SUBMITTED)
        self.client.force_login(self.office)
        self.client.post(reverse("event_action", args=[e.pk, "request_changes"]), {"comment": "Add speaker bio"})
        e.refresh_from_db()
        self.assertEqual(e.status, Event.Status.CHANGES_REQUESTED)

    def test_report_upload_through_form(self):
        e = self.make_event(status=Event.Status.APPROVED)
        Event.objects.filter(pk=e.pk).update(start=timezone.now() - timedelta(days=1), end=timezone.now() - timedelta(hours=20))
        self.client.force_login(self.pres)
        data = {
            "held_on": timezone.localdate().strftime("%Y-%m-%d"), "actual_participants": 45, "external_participants": 0,
            "summary": "Went well", "outcomes": "Learned", "actual_expenditure": "800",
            "attendance_file": SimpleUploadedFile("att.pdf", b"%PDF-1.4"),
            "photos": [jpeg("a.jpg"), jpeg("b.jpg"), jpeg("c.jpg")], "submit": "1",
        }
        resp = self.client.post(reverse("report_edit", args=[e.pk]), data)
        e.refresh_from_db()
        self.assertEqual(e.status, Event.Status.REPORT_SUBMITTED)
        self.assertEqual(e.report.photos.count(), 3)

    def test_csv_export_only_for_office_and_viewer(self):
        self.make_event(status=Event.Status.APPROVED)
        self.client.force_login(self.pres)
        self.assertEqual(self.client.get(reverse("event_list") + "?export=csv").status_code, 403)
        self.client.force_login(self.viewer)
        resp = self.client.get(reverse("event_list") + "?export=csv")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Workshop", resp.content)

    def test_reminders_command(self):
        e = self.make_event(status=Event.Status.APPROVED)
        Event.objects.filter(pk=e.pk).update(start=timezone.now() - timedelta(days=20), end=timezone.now() - timedelta(days=20))
        self.make_event(status=Event.Status.SUBMITTED, title="Pending", submitted_at=timezone.now() - timedelta(days=5))
        call_command("send_reminders", stdout=StringIO())
        subjects = [m.subject for m in mail.outbox]
        self.assertTrue(any("OVERDUE report" in s for s in subjects))
        self.assertTrue(any("Daily summary" in s for s in subjects))


class ImportTests(TestCase):
    def test_import_members(self):
        call_command("setup_portal", stdout=StringIO())
        path = tempfile.mktemp(suffix=".csv")
        with open(path, "w") as f:
            f.write("club,role,username,first_name,last_name,email,password\n")
            f.write("AI Club,president,ravi,Ravi,K,ravi@x.org,\n")
            f.write("AI Club,coordinator,fac1,Faculty,One,f1@x.org,secret123\n")
            f.write(",office,swo1,Welfare,Office,swo@x.org,\n")
        call_command("import_members", path, stdout=StringIO())
        club = Club.objects.get(name="AI Club")
        self.assertTrue(club.memberships.filter(user__username="ravi", role="president").exists())
        self.assertTrue(club.faculty_coordinators.filter(username="fac1").exists())
        self.assertTrue(get_user_model().objects.get(username="swo1").groups.filter(name=Roles.OFFICE).exists())
