import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from datetime import date, datetime, timedelta
from io import BytesIO, StringIO
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core import mail
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import analytics, archive, attendance, report_format, workflow
from .forms import ReportForm
from .models import (
    AcademicYear, ActivityLog, Attendee, Club, Event, EventReport, LoginFailure, Membership, ReportDesign, ReportPhoto, Roles,
    Venue,
    clubs_managed_by, clubs_of,
)

TMP_MEDIA = tempfile.mkdtemp()


# Answers that a workshop report needs besides the basics.
REPORT_EXTRA = {"faculty_coordinator": "Prof. A", "objectives": "Teach", "result_topics": "Drones", "result_skills": "Soldering"}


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
            "summary": "Went well", "outcomes": "Learned", **REPORT_EXTRA, "actual_expenditure": "800",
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


class AcademicYearTests(TestCase):
    def setUp(self):
        self.old = AcademicYear.objects.create(name="2025-26", start_date=date(2025, 7, 1), end_date=date(2026, 6, 30), is_current=True)
        self.club = Club.objects.create(name="AI Club")
        self.user = get_user_model().objects.create_user("old_pres")
        self.new_user = get_user_model().objects.create_user("new_pres")
        Membership.objects.create(user=self.user, club=self.club, role="president", academic_year=self.old)

    def on(self, y, m, d):
        return mock.patch("django.utils.timezone.now", return_value=datetime(y, m, d, 12, tzinfo=timezone.get_current_timezone()))

    def test_year_moves_on_by_itself(self):
        with self.on(2026, 6, 30):
            self.assertEqual(AcademicYear.current(), self.old)
        with self.on(2026, 7, 1):
            new = AcademicYear.current()
            self.assertEqual(AcademicYear.current(), new)
        self.assertEqual((new.name, new.start_date, new.end_date), ("2026-27", date(2026, 7, 1), date(2027, 6, 30)))
        self.assertEqual(list(AcademicYear.objects.filter(is_current=True)), [new])

    def test_admin_dates_are_respected(self):
        late = AcademicYear.objects.create(name="2026-27", start_date=date(2026, 7, 15), end_date=date(2027, 6, 30))
        with self.on(2026, 7, 5):
            self.assertEqual(AcademicYear.current(), self.old)
        with self.on(2026, 7, 15):
            self.assertEqual(AcademicYear.current(), late)
        self.assertEqual(AcademicYear.objects.count(), 2)

    def test_events_are_filed_under_the_year_they_happen(self):
        with self.on(2026, 6, 1):
            self.assertEqual(AcademicYear.for_date(date(2026, 8, 1)).name, "2026-27")
            self.assertEqual(AcademicYear.current(), self.old)
            self.assertEqual(AcademicYear.for_date(date(2062, 8, 1)), self.old)
        self.assertEqual(AcademicYear.objects.count(), 2)

    def test_moving_an_event_changes_its_year(self):
        with self.on(2026, 6, 1):
            tz = timezone.get_current_timezone()
            e = Event.objects.create(club=self.club, title="T", description="d", venue_other="X",
                                     start=datetime(2026, 6, 20, 10, tzinfo=tz), end=datetime(2026, 6, 20, 12, tzinfo=tz))
            self.assertEqual(e.academic_year, self.old)
            self.client.force_login(self.user)
            self.client.post(reverse("event_edit", args=[e.pk]), {
                "title": "T", "event_type": "talk", "start": "2026-08-20T10:00", "end": "2026-08-20T12:00", "venue_other": "X",
                "audience": "internal", "expected_participants": 5, "estimated_budget": "0", "description": "d",
            })
            e.refresh_from_db()
        self.assertEqual(e.academic_year.name, "2026-27")

    def test_access_passes_to_the_new_team(self):
        with self.on(2026, 7, 2):
            new = AcademicYear.current()
            # nobody is locked out before the handover
            self.assertTrue(clubs_managed_by(self.user).exists())
            # an ordinary member for the new year is not a handover
            Membership.objects.create(user=self.new_user, club=self.club, role="member", academic_year=new)
            self.assertTrue(clubs_managed_by(self.user).exists())
            self.assertTrue(clubs_of(self.new_user).exists())

            m = Membership.objects.get(user=self.new_user)
            m.role = "president"
            m.save()
            self.assertFalse(clubs_managed_by(self.user).exists())
            self.assertFalse(clubs_of(self.user).exists())
            self.assertTrue(clubs_managed_by(self.new_user).exists())
            self.assertEqual([b.user for b in self.club.office_bearers()], [self.new_user])

            # removing the new president does not bring the old one back
            m.is_active = False
            m.save()
            self.assertFalse(clubs_managed_by(self.user).exists())

    def test_next_years_team_waits_and_undated_memberships_stay(self):
        with self.on(2026, 6, 1):
            Membership.objects.create(user=self.new_user, club=self.club, role="president", academic_year=AcademicYear.for_date(date(2026, 7, 1)))
            self.assertFalse(clubs_managed_by(self.new_user).exists())
            self.assertTrue(clubs_managed_by(self.user).exists())
        Membership.objects.filter(user=self.user).update(academic_year=None)
        with self.on(2026, 7, 2):
            self.assertTrue(clubs_managed_by(self.user).exists())
            self.assertTrue(clubs_managed_by(self.new_user).exists())


class SecurityTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser("boss", "b@x.org", "right-pass-1")

    def login(self, password, url="/login/", username="boss", **extra):
        return self.client.post(url, {"username": username, "password": password}, **extra)

    def test_login_pauses_after_repeated_failures(self):
        for url in ("/login/", "/admin/login/"):
            with self.subTest(url=url):
                LoginFailure.objects.all().delete()
                for _ in range(5):
                    self.assertNotContains(self.login("wrong", url), "Too many wrong passwords")
                self.assertContains(self.login("right-pass-1", url, username="BOSS"), "Too many wrong passwords")
                self.assertContains(self.login("right-pass-1", url), "Too many wrong passwords")
                # a made-up forwarded address does not help; someone elsewhere is unaffected
                self.assertEqual(self.login("right-pass-1", url, headers={"x-forwarded-for": "9.9.9.9, 127.0.0.1"}).status_code, 200)
                self.assertEqual(self.login("right-pass-1", url, headers={"x-forwarded-for": "10.0.0.7"}).status_code, 302)
                self.client.logout()
                LoginFailure.objects.update(created_at=timezone.now() - timedelta(minutes=16))
                self.assertEqual(self.login("right-pass-1", url).status_code, 302)
                self.client.logout()

    def test_success_clears_failures(self):
        for _ in range(4):
            self.login("wrong")
        self.assertEqual(self.login("right-pass-1").status_code, 302)
        self.assertEqual(LoginFailure.objects.count(), 0)

    def test_csv_text_cannot_be_a_formula(self):
        start = timezone.now()
        club = Club.objects.create(name="C")
        Event.objects.create(club=club, title="=1+1", resource_person="@x", description="d", start=start, end=start)
        self.client.force_login(self.user)
        body = self.client.get(reverse("event_list") + "?export=csv").content
        self.assertIn(b",'=1+1,", body)
        self.assertIn(b",'@x,", body)

    def test_production_needs_a_real_secret_key(self):
        code = "import config.settings"
        for key, ok in (("", False), ("CHANGE-ME", False), ("a-long-random-value", True)):
            env = {**os.environ, "DEBUG": "false", "SECRET_KEY": key}
            r = subprocess.run([sys.executable, "-c", code], env=env, cwd=settings.BASE_DIR, capture_output=True, text=True)
            self.assertEqual(r.returncode == 0, ok, r.stderr)

    @override_settings(EMAIL_BACKGROUND=True)
    def test_background_email_does_not_hold_up_the_page(self):
        club = Club.objects.create(name="C", email="c@x.org")
        e = Event.objects.create(club=club, title="T", description="d", start=timezone.now(), end=timezone.now())
        release, sent = threading.Event(), threading.Event()

        def slow(*args, **kwargs):
            release.wait(10)
            sent.set()

        with mock.patch("events.workflow.send_mail", side_effect=slow):
            workflow.notify(e, workflow.ACTIONS["approve"], self.user)  # returns although the mail server hangs
            self.assertFalse(sent.is_set())
            release.set()
            self.assertTrue(sent.wait(10))

    def test_dry_run_import_saves_nothing(self):
        AcademicYear.objects.create(name="2020-21", start_date=date(2020, 7, 1), end_date=date(2021, 6, 30), is_current=True)
        with tempfile.NamedTemporaryFile("w", suffix=".csv") as f:
            f.write("club,role,username\nAI Club,president,ravi\n")
            f.flush()
            call_command("import_members", f.name, "--dry-run", stdout=StringIO())
        self.assertEqual([(y.name, y.is_current) for y in AcademicYear.objects.all()], [("2020-21", True)])
        self.assertFalse(Group.objects.exists() or Club.objects.exists())


class PasswordResetTests(TestCase):
    def setUp(self):
        U = get_user_model()
        group = Group.objects.create(name=Roles.OFFICE)
        self.office = U.objects.create_user("office", password="pw12345678", is_staff=True)
        self.office2 = U.objects.create_user("office2", password="pw12345678")
        self.office.groups.add(group)
        self.office2.groups.add(group)
        self.admin = U.objects.create_superuser("root", password="pw12345678")
        self.ravi = U.objects.create_user("Ravi", password="forgotten-1", first_name="Ravi", last_name="Kumar")

    def reset(self, person):
        return self.client.post(reverse("person_reset", args=[person.pk]))

    def test_full_reset(self):
        old_session = self.client_class()
        old_session.force_login(self.ravi)
        LoginFailure.objects.create(username="ravi", ip="127.0.0.1")
        self.client.force_login(self.office)
        self.assertContains(self.client.get(reverse("people") + "?q=ravi kum"), "Reset password</button>")
        resp = self.reset(self.ravi)
        temp = resp.context["password"]
        self.assertContains(resp, temp)
        self.assertIn("no-store", resp["Cache-Control"])
        self.assertFalse(LoginFailure.objects.exists())
        self.assertEqual(old_session.get("/").status_code, 302)  # logged out everywhere

        c = self.client_class()
        self.assertFalse(c.login(username="Ravi", password="forgotten-1"))
        c.post("/login/", {"username": "Ravi", "password": temp})
        for path in ("/", "/events/", "/files/x.pdf"):
            self.assertRedirects(c.get(path), reverse("password_change"))
        same = {"old_password": temp, "new_password1": temp, "new_password2": temp}
        self.assertContains(c.post(reverse("password_change"), same), "different from the current one")
        self.assertRedirects(c.get("/"), reverse("password_change"))
        c.post(reverse("password_change"), {"old_password": temp, "new_password1": "my-own-pass-9", "new_password2": "my-own-pass-9"})
        self.assertEqual(c.get("/").status_code, 200)

    def test_who_may_reset_whom(self):
        self.client.force_login(self.office)
        for person in (self.office, self.office2, self.admin):
            self.assertEqual(self.reset(person).status_code, 404)
        self.assertEqual(self.client.get(reverse("person_reset", args=[self.ravi.pk])).status_code, 405)
        self.client.force_login(self.ravi)
        self.assertEqual(self.reset(self.office).status_code, 403)
        self.assertEqual(self.client.get(reverse("people")).status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.reset(self.office).status_code, 200)


class NoticePeriodTests(TestCase):
    def test_no_notice_period_allows_events_that_start_now(self):
        club, now = Club.objects.create(name="C"), timezone.now()

        def problems(days, start, end):
            event = Event(club=club, title="T", start=now + timedelta(minutes=start), end=now + timedelta(minutes=end))
            with mock.patch.dict(workflow.RULES, MIN_LEAD_DAYS=days):
                return workflow.submission_problems(event)

        self.assertEqual(problems(0, 0, 30), [])
        self.assertEqual(problems(0, -5, 30), [])
        self.assertIn("past", problems(0, -30, -5)[0])
        self.assertIn("past", problems(10, -5, 30)[0])
        self.assertIn("10 days", problems(10, 5, 30)[0])


@override_settings(MEDIA_ROOT=TMP_MEDIA)
class CheckInTests(TestCase):
    def setUp(self):
        call_command("setup_portal", stdout=StringIO())
        U = get_user_model()
        self.club = Club.objects.create(name="Drone Club")
        self.pres, self.member, self.viewer, self.outsider = (U.objects.create_user(n) for n in ("pres", "member", "viewer", "outsider"))
        Membership.objects.create(user=self.pres, club=self.club, role="president")
        Membership.objects.create(user=self.member, club=self.club, role="member")
        self.viewer.groups.add(Group.objects.get(name=Roles.VIEWER))
        now = timezone.now()
        self.event = Event.objects.create(club=self.club, title="Fly", description="d", audience="open", status="approved",
                                          start=now - timedelta(hours=1), end=now + timedelta(hours=1), checkin_open=True)
        self.asha = {"kind": "student", "name": " Asha  Rao ", "roll": "1ay21 cs-001", "department": "Data Science", "year": "2", "email": "asha@x.org"}
        self.ravi = {"kind": "visitor", "name": "Ravi", "roll": "22", "college": "R.V. College", "email": "r@x.org", "phone": "+91 98765 43210"}

    def scan(self, **answers):
        """Scan with a new phone and send the form."""
        phone = self.client_class()
        url = reverse("checkin_form", args=[self.event.pk, attendance.current_code(self.event)])
        page = phone.get(url)
        return phone, url, phone.post(url, {"scan": page.context["scan"], **answers}) if "scan" in page.context else page

    def test_people_check_in_once(self):
        phone, url, resp = self.scan(**self.asha)
        self.assertContains(resp, "checked in, Asha Rao")
        a = Attendee.objects.get()
        self.assertEqual((a.roll, a.name), ("1AY21CS001", "Asha Rao"))
        self.assertContains(phone.get(url), "checked in, Asha Rao")  # same phone again
        self.assertContains(self.scan(**self.asha)[2], "already on the list")
        self.scan(**self.ravi)
        self.assertContains(self.scan(**{**self.ravi, "college": "RV college"})[2], "already on the list")
        self.assertEqual(Attendee.objects.get(kind="visitor").phone, "9876543210")
        self.assertEqual(attendance.counts(self.event), {"total": 2, "outside": 1})

    def test_required_answers(self):
        for answers, field in (({**self.asha, "email": ""}, "email"), ({**self.asha, "roll": ""}, "roll"), ({**self.ravi, "phone": ""}, "phone"),
                               ({**self.ravi, "phone": "123"}, "phone"), ({**self.ravi, "college": ""}, "college"),
                               ({"kind": "guest", "name": "G", "college": "ISRO", "email": "g@x.org"}, "phone")):
            self.assertIn(field, self.scan(**answers)[2].context["form"].errors)
        self.event.audience = "internal"
        self.event.save()
        self.assertIn("kind", self.scan(**self.ravi)[2].context["form"].errors)
        self.assertFalse(Attendee.objects.exists())

    def test_codes_expire(self):
        c, now = self.client_class(), time.time()
        url = reverse("checkin_form", args=[self.event.pk, attendance.current_code(self.event)])
        scan = c.get(url).context["scan"]
        with mock.patch("time.time", return_value=now + 130):
            self.assertContains(c.get(url), "expired", status_code=403)
            self.assertContains(c.post(url, {"scan": scan, **self.asha}), "checked in")  # time to fill in the form
        with mock.patch("time.time", return_value=now + 16 * 60):
            self.assertEqual(self.client_class().post(url, {"scan": scan, **self.ravi}).status_code, 403)
        self.assertEqual(self.client_class().post(url, {"scan": "forged", **self.ravi}).status_code, 403)

    def test_closed_check_in_reveals_nothing(self):
        for change in ({"checkin_open": False}, {"status": "cancelled"}, {"end": timezone.now() - timedelta(hours=4)}):
            Event.objects.filter(pk=self.event.pk).update(**{"checkin_open": True, "status": "approved", "end": self.event.end, **change})
            resp = self.scan()[2]
            self.assertEqual(resp.status_code, 404)
            self.assertNotContains(resp, "Fly", status_code=404)

    def test_who_sees_what(self):
        self.scan(**self.ravi)
        pages = [reverse(n, args=[self.event.pk]) for n in ("checkin", "checkin_screen", "checkin_status", "attendees_csv")]
        for user, codes in ((self.pres, [200] * 4), (self.viewer, [200, 403, 403, 403]), (self.member, [403] * 4), (self.outsider, [403] * 4)):
            self.client.force_login(user)
            self.assertEqual([self.client.get(p).status_code for p in pages], codes)
        self.client.force_login(self.viewer)
        self.assertNotContains(self.client.get(pages[0]), "9876543210")
        self.assertEqual(self.client.post(pages[0], self.asha).status_code, 403)
        self.client.force_login(self.pres)
        self.assertContains(self.client.get(pages[0]), "9876543210")
        self.assertIn("<svg", self.client.get(pages[2]).json()["svg"])

    def test_club_corrects_the_list(self):
        self.client.force_login(self.pres)
        url = reverse("checkin", args=[self.event.pk])
        self.client.post(url, {**self.asha, "email": ""})
        a = Attendee.objects.get()
        self.assertEqual(a.added_by, self.pres)
        self.assertFalse(ActivityLog.objects.filter(comment__contains="Asha").exists())
        remove = reverse("attendee_remove", args=[self.event.pk, a.pk])
        Event.objects.filter(pk=self.event.pk).update(status="report_submitted")
        self.assertEqual(self.client.post(remove).status_code, 403)
        Event.objects.filter(pk=self.event.pk).update(status="report_returned")
        self.client.post(remove)
        self.assertFalse(Attendee.objects.exists())

    def test_start_only_around_the_event(self):
        self.client.force_login(self.pres)
        switch = reverse("checkin_switch", args=[self.event.pk])
        self.client.post(switch, {"open": "0"})
        self.event.refresh_from_db()
        self.assertFalse(self.event.checkin_open)
        Event.objects.filter(pk=self.event.pk).update(start=timezone.now() + timedelta(hours=4), end=timezone.now() + timedelta(hours=5))
        self.client.post(switch, {"open": "1"})
        self.event.refresh_from_db()
        self.assertFalse(self.event.checkin_open)

    def test_list_becomes_the_attendance_sheet(self):
        self.scan(**{**self.asha, "name": "=Asha"})
        self.scan(**self.ravi)
        Event.objects.filter(pk=self.event.pk).update(end=timezone.now() - timedelta(minutes=5))
        self.client.force_login(self.pres)
        url = reverse("report_edit", args=[self.event.pk])
        initial = self.client.get(url).context["form"].initial
        self.assertEqual((initial["actual_participants"], initial["external_participants"]), (2, 1))
        data = {"held_on": timezone.localdate().isoformat(), "actual_participants": 2, "external_participants": 1, "summary": "s", "outcomes": "o",
                **REPORT_EXTRA, "actual_expenditure": 0, "photos": [jpeg("a.jpg"), jpeg("b.jpg"), jpeg("c.jpg")]}
        self.client.post(url, data)
        report = EventReport.objects.get()
        text = report.attendance_file.read().decode("utf-8-sig")
        self.assertIn("'=Asha", text)
        self.assertNotIn("9876543210", text)
        self.assertNotIn("@x.org", text)

        # a correction after saving still reaches the office
        Attendee.objects.filter(kind="visitor").delete()
        workflow.perform(self.pres, self.event, "submit_report")
        report = EventReport.objects.get()
        self.assertNotIn("Ravi", report.attendance_file.read().decode("utf-8-sig"))

        # removing the last person removes the sheet, and the report cannot go in without one
        Event.objects.update(status="report_returned")
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("attendee_remove", args=[self.event.pk, Attendee.objects.get().pk]))
        self.assertFalse(EventReport.objects.get().attendance_file)
        self.assertFalse(report.attendance_file.storage.exists(report.attendance_file.name))
        with self.assertRaisesMessage(workflow.WorkflowError, "attendance sheet"):
            workflow.perform(self.pres, self.event, "submit_report")

        # the club's own sheet is never replaced
        Event.objects.update(status="report_returned")
        data.pop("photos")
        self.client.post(url, {**data, "attendance_file": SimpleUploadedFile("own.pdf", b"%PDF own"), "submit": "1"})
        self.assertEqual(EventReport.objects.get().attendance_file.read(), b"%PDF own")


@override_settings(MEDIA_ROOT=TMP_MEDIA)
class ReportTestCase(TestCase):
    def setUp(self):
        call_command("setup_portal", stdout=StringIO())
        U = get_user_model()
        self.pres, self.outsider = U.objects.create_user("pres"), U.objects.create_user("outsider")
        self.admin = U.objects.create_superuser("root")
        self.club = Club.objects.create(name="Drone Club", report_code="DRONE")
        Membership.objects.create(user=self.pres, club=self.club, role="president")

    def submitted(self, club=None, start=None, **event):
        """A report that has just been submitted."""
        start = start or timezone.now() - timedelta(days=1)
        e = Event.objects.create(club=club or self.club, title="Fly <b>& Co", description="d", status="approved", start=start, end=start + timedelta(hours=2), **event)
        r = EventReport.objects.create(event=e, held_on=timezone.localtime(start).date(), actual_participants=5, summary="s \U0001f600", outcomes="o",
                                       attendance_file=SimpleUploadedFile("a.pdf", b"%PDF"))
        for n in range(3):
            ReportPhoto.objects.create(report=r, image=jpeg(f"{n}.jpg"))
        Membership.objects.get_or_create(user=self.pres, club=e.club, defaults={"role": "president"})
        workflow.perform(self.pres, e, "submit_report")
        r.refresh_from_db()
        return r


class PrintedReportTests(ReportTestCase):
    def test_reference_numbers(self):
        AcademicYear.objects.all().delete()
        for y in (2025, 2026):
            AcademicYear.objects.create(name=f"{y}-{y - 1999}", start_date=date(y, 7, 1), end_date=date(y + 1, 6, 30), is_current=y == 2026)
        tz = timezone.get_current_timezone()
        this_year, last_year = datetime(2026, 8, 1, 10, tzinfo=tz), datetime(2026, 6, 1, 10, tzinfo=tz)
        other = Club.objects.create(name="Robo", report_code="ROBO")
        with mock.patch.object(timezone, "now", return_value=datetime(2026, 8, 3, 10, tzinfo=tz)):
            first = self.submitted(start=this_year)
            refs = [first.reference, self.submitted(start=this_year).reference, self.submitted(start=last_year).reference, self.submitted(other, this_year).reference]
            self.assertEqual(refs, ["Atria/DRONE/2026-27/001", "Atria/DRONE/2026-27/002", "Atria/DRONE/2025-26/001", "Atria/ROBO/2026-27/001"])
            # sent back and submitted again: same number
            workflow.perform(self.admin, first.event, "return_report", "fix")
            workflow.perform(self.pres, first.event, "submit_report")
        first.refresh_from_db()
        self.assertEqual(first.reference, refs[0])

    def test_club_can_choose_the_number(self):
        self.client.force_login(self.pres)
        start = timezone.now() - timedelta(days=1)
        event = Event.objects.create(club=self.club, title="E", description="d", status="approved", start=start, end=start + timedelta(hours=2))
        url = reverse("report_edit", args=[event.pk])
        data = {"held_on": timezone.localdate().isoformat(), "actual_participants": 5, "external_participants": 0, "summary": "s", "outcomes": "o",
                "actual_expenditure": 0, **REPORT_EXTRA}

        def send(number, **extra):
            files = {} if EventReport.objects.filter(event=event).exists() else {
                "attendance_file": SimpleUploadedFile("a.pdf", b"%PDF"), "photos": [jpeg("a.jpg"), jpeg("b.jpg"), jpeg("c.jpg")]}
            resp = self.client.post(url, {**data, **files, "number": number, **extra})
            return resp, EventReport.objects.filter(event=event).first()

        year = event.academic_year.name
        self.assertContains(self.client.get(url), f"Atria/DRONE/{year}/001")
        self.assertIn("number", send("0")[0].context["form"].errors)
        self.assertIn("number", send("abc")[0].context["form"].errors)
        report = send("007")[1]
        self.assertEqual((report.reference, report.reference_number), (None, 7))
        self.assertEqual(self.submitted().reference_number, 1)  # others are numbered as usual meanwhile
        self.assertIn("number", send("1")[0].context["form"].errors)
        self.assertEqual(send("007", submit="1")[1].reference, f"Atria/DRONE/{year}/007")
        self.assertEqual(self.submitted().reference_number, 8)

        self.assertEqual(send("9")[1].reference_number, 7)  # locked while the office checks it
        event.refresh_from_db()
        workflow.perform(self.admin, event, "return_report", "fix")
        self.assertIn("number", send("8")[0].context["form"].errors)
        self.assertEqual(send("")[1].reference_number, 7)
        self.assertEqual(send("12")[1].reference, f"Atria/DRONE/{year}/012")
        self.assertTrue(ActivityLog.objects.filter(event=event, action="Changed reference").exists())

    def test_short_form_entered_later_numbers_waiting_reports(self):
        club = Club.objects.create(name="New")
        reports = [self.submitted(club), self.submitted(club)]
        self.assertIsNone(reports[0].reference)
        self.client.force_login(self.admin)
        clubs = list(Club.objects.order_by("name"))
        data = {"form-TOTAL_FORMS": len(clubs), "form-INITIAL_FORMS": len(clubs), "_save": "Save"}
        for i, c in enumerate(clubs):
            data |= {f"form-{i}-id": c.pk, f"form-{i}-report_code": "new" if c == club else c.report_code}
        self.client.post(reverse("admin:events_club_changelist"), data)
        for r in reports:
            r.refresh_from_db()
        self.assertEqual([r.reference.split("/")[1::2] for r in reports], [["NEW", "001"], ["NEW", "002"]])

    def test_pdf_and_who_may_open_it(self):
        r = self.submitted()
        r.event.attendees.create(name="Asha", roll="1", department="CSE", year="1")
        EventReport.objects.filter(pk=r.pk).update(attendance_generated=True)
        design = ReportDesign.load()
        design.logo = jpeg("logo.jpg")
        design.save()
        url = reverse("report_pdf", args=[r.event.pk])
        self.client.force_login(self.pres)
        resp = self.client.get(url + "?download")
        self.assertTrue(resp.content.startswith(b"%PDF"))
        self.assertIn(f'attachment; filename="{r.reference.replace("/", "-")}.pdf"', resp["Content-Disposition"])
        self.assertContains(self.client.get(r.event.get_absolute_url()), "Download report")
        logo = reverse("protected_file", args=[design.logo.name])
        self.assertEqual(self.client.get(logo).status_code, 200)
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(logo).status_code, 302)

    def test_questions_follow_the_event_type(self):
        for kind in Event.EventType.values:
            event = Event(event_type=kind)
            form = ReportForm(event=event)
            self.assertEqual(form.result_names, [f"result_{k}" for k in report_format.result_fields(event)])
            self.assertIn("objectives", ReportForm({}, event=event).errors)
        r = self.submitted(event_type="hackathon")
        workflow.perform(self.admin, r.event, "return_report", "fix")
        self.client.force_login(self.pres)
        photo = r.photos.first()
        self.client.post(reverse("report_edit", args=[r.event.pk]), {
            "held_on": r.held_on.isoformat(), "actual_participants": 5, "external_participants": 0, "summary": "s", "outcomes": "o", "actual_expenditure": 0,
            "faculty_coordinator": "Prof. A", "objectives": "x", "result_teams": "4", "result_judges": "J", "result_winners": "W", f"caption_{photo.pk}": "Winners",
        })
        r.refresh_from_db()
        photo.refresh_from_db()
        self.assertEqual((r.results["winners"], photo.caption), ("W", "Winners"))
        self.assertEqual(report_format.results(EventReport.objects.get(pk=r.pk))[0], ("Teams and participants", "4"))

    def test_event_page_after_its_people_were_deleted(self):
        r = self.submitted()
        self.pres.delete()
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(r.event.get_absolute_url()).status_code, 200)
        self.assertEqual(self.client.get(reverse("report_pdf", args=[r.event.pk])).status_code, 200)


@override_settings(MEDIA_ROOT=TMP_MEDIA)
class AnalyticsTests(TestCase):
    def setUp(self):
        call_command("setup_portal", stdout=StringIO())
        U = get_user_model()
        self.office, self.boss, self.pres, self.member = (U.objects.create_user(n) for n in ("office", "boss", "pres", "member"))
        self.office.groups.add(Group.objects.get(name=Roles.OFFICE))
        self.boss.groups.add(Group.objects.get(name=Roles.VIEWER))
        self.a, self.b = Club.objects.create(name="Alpha"), Club.objects.create(name="=Beta", category="non_technical")
        Membership.objects.create(user=self.pres, club=self.a, role="president")
        Membership.objects.create(user=self.member, club=self.a, role="member")
        self.now, self.year = timezone.now(), AcademicYear.current()
        self.first = self.closed(self.a, 40, 10)
        self.closed(self.a, 21, 0)
        self.closed(self.b, 100, 5)

    def closed(self, club, people, outside, **extra):
        e = Event.objects.create(club=club, title="E", description="d", status="closed", estimated_budget=500, expected_participants=50,
                                 start=self.now - timedelta(days=3), end=self.now - timedelta(days=2), academic_year=self.year, **extra)
        EventReport.objects.create(event=e, held_on=timezone.localdate(), actual_participants=people, external_participants=outside,
                                   summary="s", outcomes="o", actual_expenditure=300, submitted_at=self.now - timedelta(days=1))
        return e

    def rows(self, data, title):
        return next(s.rows for s in data.sections if s.title == title)

    def test_each_role_gets_its_own_view(self):
        url = reverse("analytics")
        for user, view in ((self.office, "office"), (self.boss, "management"), (self.pres, "club")):
            self.client.force_login(user)
            page = self.client.get(url)
            self.assertEqual(page.context["data"].view, view)
            self.assertContains(self.client.get(reverse("dashboard")), f'href="{url}"')
            self.assertTrue(self.client.get(url + "?download=pdf").content.startswith(b"%PDF"))
            self.assertIn(b"Generated", self.client.get(url + "?download=csv").content)
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertNotContains(self.client.get(reverse("dashboard")), f'href="{url}"')

    def test_club_sees_only_its_own_figures(self):
        self.client.force_login(self.pres)
        page = self.client.get(reverse("analytics"), {"club": self.b.pk, "year": "x"})
        self.assertEqual(page.context["club"], self.a)
        self.assertNotContains(page, "Beta")
        data = page.context["data"]
        self.assertEqual([text for _, text in data.tiles], ["2", "61", "30.5", "2 of 2", "0"])
        self.assertEqual(self.rows(data, "Average participants per event"), [("Our club", 30.5), ("All clubs together", 53.7)])

    def test_management_figures(self):
        data = analytics.build("management", self.year)
        self.assertEqual([text for _, text in data.tiles], ["3", "161", "15", "₹900"])
        self.assertEqual(self.rows(data, "Technical and non-technical"), [("Technical", 1, 2, 61), ("Non-technical", 1, 1, 100)])
        self.assertEqual([r[0] for r in self.rows(data, "Most active clubs")], ["Alpha", "=Beta"])
        self.assertNotIn("Compared with last year", [s.title for s in data.sections])
        self.assertIn("'=Beta", analytics.as_csv(data).decode("utf-8-sig"))
        last = AcademicYear.objects.create(name="old", start_date=self.year.start_date - timedelta(days=365), end_date=self.year.start_date - timedelta(days=1))
        Event.objects.filter(pk=self.first.pk).update(academic_year=last)
        data = analytics.build("management", self.year)
        self.assertEqual(self.rows(data, "Compared with last year")[1], ("Participants", 40, 121))

    def test_office_figures(self):
        def log(old, new, days):
            entry = ActivityLog.objects.create(event=self.first, action="x", from_status=old, to_status=new)
            ActivityLog.objects.filter(pk=entry.pk).update(created_at=self.now - timedelta(days=days))

        log("draft", "submitted", 9)
        log("submitted", "changes_requested", 8)
        log("changes_requested", "submitted", 7)
        log("submitted", "approved", 4)
        Event.objects.create(club=self.b, title="Late", description="d", status="approved", academic_year=self.year,
                             start=self.now - timedelta(days=20), end=self.now - timedelta(days=19))
        data = analytics.build("office", self.year)
        self.assertEqual([text for _, text in data.tiles], ["0", "0", "1", "2"])
        self.assertEqual(sorted(self.rows(data, "Reports on time and late")), [("=Beta", 1, 1), ("Alpha", 2, 0)])
        self.assertEqual(self.rows(data, "Proposals and reports sent back")[1], ("Alpha", 2, 1, 0, 0))
        self.assertEqual({r[0]: r[2] for r in self.rows(data, "Clubs that may need a reminder")}, {"Alpha": "Never", "=Beta": "Never"})

    def test_attendance_figures(self):
        second = self.closed(self.a, 1, 0)
        for event in (self.first, second):
            event.attendees.create(name="Secret Name", roll="1", department="CSE", year="2", email="s@x.org")
        self.first.attendees.create(name="V", roll="1", college="RV", kind="visitor")
        self.client.force_login(self.pres)
        page = self.client.get(reverse("analytics"))
        self.assertEqual(page.context["data"].tiles[-1], ("Students who came again", "1"))
        self.assertEqual(self.rows(page.context["data"], "Participation by department"), [("CSE", 2)])
        self.assertNotContains(page, "Secret")

    def test_empty_portal(self):
        Event.objects.all().delete()
        for view in ("office", "management", "club"):
            data = analytics.build(view, self.year, self.a)
            self.assertTrue(analytics.as_pdf(data).startswith(b"%PDF"))
            analytics.as_csv(data)
        AcademicYear.objects.all().delete()
        self.client.force_login(self.boss)
        self.assertEqual(self.client.get(reverse("analytics")).status_code, 200)

    def test_management_cannot_change_anything(self):
        # even with a role in a club
        Membership.objects.create(user=self.boss, club=self.a, role="president")
        self.a.faculty_coordinators.add(self.boss)
        event = Event.objects.create(club=self.a, title="Now", description="d", status="approved", start=self.now, end=self.now + timedelta(hours=1))
        event.attendees.create(name="A", roll="1", kind="student")
        photo = ReportPhoto.objects.create(report=self.first.report, image=jpeg())
        self.client.force_login(self.boss)
        self.client.get(reverse("dashboard"))

        def state():
            return [list(m.objects.order_by("pk").values()) for m in (Event, EventReport, ReportPhoto, Attendee, ActivityLog, Club, Membership)]

        before = state()
        pk = {"args": [event.pk]}
        posts = [reverse("event_create"), reverse("event_edit", **pk), reverse("report_edit", args=[self.first.pk]), reverse("checkin", **pk),
                 reverse("checkin_switch", **pk), reverse("attendee_remove", args=[event.pk, event.attendees.get().pk]),
                 reverse("photo_delete", args=[photo.pk]), reverse("person_reset", args=[self.pres.pk])]
        posts += [reverse("event_action", args=[event.pk, key]) for key in workflow.ACTIONS]
        for url in posts:
            self.assertIn(self.client.post(url, {"comment": "x", "open": "1", "kind": "student"}).status_code, (302, 403), url)
        self.assertEqual(state(), before)
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 302)
        page = self.client.get(event.get_absolute_url())
        for text in ("New proposal", "Edit proposal", "Start check-in", "Cancel event"):
            self.assertNotContains(page, text)
        self.assertContains(page, "(view only)")


class ArchiveTests(ReportTestCase):
    def closed(self, **kwargs):
        report = self.submitted(**kwargs)
        workflow.perform(self.admin, report.event, "accept_report")
        report.refresh_from_db()
        return report

    def download(self, **params):
        resp = self.client.get(reverse("archive"), {"download": "", **params})
        return zipfile.ZipFile(BytesIO(b"".join(resp.streaming_content)))

    def code(self, z):
        return re.search(r"Archive code: (\w+)", z.read(archive.CODE_FILE).decode("utf-8-sig"))[1]

    def on_disk(self, report):
        return [default_storage.exists(n) for n in archive.file_names(report)]

    def test_archive_removes_only_files(self):
        done, open_report = self.closed(), self.submitted()
        year = done.event.academic_year
        figures = analytics.as_csv(analytics.build("management", year))
        self.client.force_login(self.admin)
        z = self.download(year=year.pk)
        self.assertIsNone(z.testzip())
        names = archive.file_names(done)
        self.assertEqual(len(names), 4)
        for name in names:
            with default_storage.open(name) as f:
                self.assertEqual(z.read(name), f.read())
        self.assertEqual(len(z.namelist()), 6)  # and the printed report and the code
        self.assertEqual(z.namelist()[-1], archive.CODE_FILE)

        url, data = reverse("archive"), {"year": year.pk, "club": ""}
        self.assertNotContains(self.client.get(url), self.code(z))
        self.client.post(url, {**data, "code": "00000000"})
        self.client.post(url, {**data, "code": ""})
        self.assertTrue(all(self.on_disk(done)))

        later = self.closed()  # not in the ZIP that was downloaded
        self.client.post(url, {**data, "code": self.code(z)})
        self.assertTrue(all(self.on_disk(done) + self.on_disk(later)))

        figures = analytics.as_csv(analytics.build("management", year))
        self.client.post(url, {**data, "code": f" {self.code(self.download(year=year.pk)).lower()} "})
        self.assertFalse(any(self.on_disk(done) + self.on_disk(later)))
        self.assertTrue(all(self.on_disk(open_report)))
        self.assertEqual(analytics.as_csv(analytics.build("management", year)), figures)
        page = self.client.get(done.event.get_absolute_url())
        self.assertContains(page, "Archived on")
        self.assertNotContains(page, names[0])
        self.assertTrue(self.client.get(reverse("report_pdf", args=[done.event.pk])).content.startswith(b"%PDF"))
        self.assertContains(self.client.get(url), "no files to archive")

    def test_one_club_and_missing_file(self):
        first, other = self.closed(), self.closed(club=Club.objects.create(name="Robo", report_code="ROBO"))
        default_storage.delete(first.attendance_file.name)
        self.client.force_login(self.admin)
        params = {"year": first.event.academic_year_id, "club": first.event.club_id}
        z = self.download(**params)
        self.assertIn(first.attendance_file.name, z.read(archive.CODE_FILE).decode())
        self.client.post(reverse("archive"), {**params, "code": self.code(z)})
        self.assertFalse(any(self.on_disk(first)))
        self.assertTrue(all(self.on_disk(other)))

    def test_only_the_office_may_archive(self):
        report = self.closed()
        viewer = get_user_model().objects.create_user("boss")
        viewer.groups.add(Group.objects.get(name=Roles.VIEWER))
        code = archive.archive_code([report])
        for user in (self.pres, self.outsider, viewer):
            self.client.force_login(user)
            for resp in (self.client.get(reverse("archive")), self.client.get(reverse("archive") + "?download"),
                         self.client.post(reverse("archive"), {"year": report.event.academic_year_id, "code": code})):
                self.assertEqual(resp.status_code, 403)
        self.assertTrue(all(self.on_disk(report)))

    def test_submitted_reports_cannot_be_deleted_in_admin(self):
        report = self.closed()
        self.client.force_login(self.admin)
        self.assertEqual(self.client.post(reverse("admin:events_eventreport_delete", args=[report.pk]), {"post": "yes"}).status_code, 403)
        self.client.post(reverse("admin:events_eventreport_changelist"), {"action": "delete_selected", "_selected_action": report.pk, "post": "yes"})
        self.assertTrue(EventReport.objects.filter(pk=report.pk).exists())


class DesignTests(ReportTestCase):
    def test_progress_line(self):
        now, hour = timezone.now(), timedelta(hours=1)

        def at(status, ended=True):
            start = now - 3 * hour if ended else now + hour
            progress = Event(status=status, start=start, end=start + hour).progress
            self.assertEqual(len(progress), 5)
            return [(i, *step) for i, step in enumerate(progress) if step[1] in ("now", "alarm")]

        self.assertEqual(at("draft"), [(0, "Draft", "now")])
        self.assertEqual(at("submitted"), [(1, "Awaiting approval", "now")])
        self.assertEqual(at("rejected"), [(1, "Rejected", "alarm")])
        self.assertEqual(at("approved", ended=False), [(2, "Coming up", "now")])
        self.assertEqual(at("approved"), [(3, "Report due", "alarm")])
        self.assertEqual(at("report_submitted"), [(3, "Report under review", "now")])
        self.assertEqual(at("report_returned"), [(3, "Report sent back", "alarm")])
        self.assertEqual(at("closed"), [])

    def test_logo_is_shown_without_login(self):
        url = reverse("brand_logo")
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertNotContains(self.client.get(reverse("login")), url)
        design = ReportDesign.load()
        design.logo = jpeg("logo.jpg")
        design.save()
        self.assertContains(self.client.get(reverse("login")), url)
        resp = self.client.get(url)
        self.assertEqual(resp["Content-Type"], "image/png")
        self.assertTrue(b"".join(resp.streaming_content).startswith(b"\x89PNG"))
        with mock.patch("events.report_format.read_picture") as shrink:  # made small only once
            self.assertEqual(self.client.get(url).status_code, 200)
        shrink.assert_not_called()

    def test_club_animations(self):
        for name, expected in {
            "Drone – Acharya": "drone", "Robotics Club": "robot", "AI Club": "ai", "Coding Club": "code", "Cyber Security Club": "lock", "IoT Club": "iot",
            "Green Innovators Club": "plant", "Drama and Arts Club": "mask", "Chess Club": "dots", "Mountain Trail Club": "dots",
        }.items():
            self.assertEqual(Club(name=name).animation_name, expected, name)
        self.assertEqual(Club(name="Drone Club", animation="robot").animation_name, "robot")
        script = (settings.BASE_DIR / "static/js/anim.js").read_text()
        for name, _ in Club.ANIMATION_CHOICES:
            self.assertRegex(script, rf"(?m)^    {name}: \[")
        event = self.submitted().event
        self.client.force_login(self.pres)
        for url in (reverse("club_list"), self.club.get_absolute_url(), event.get_absolute_url()):
            self.assertContains(self.client.get(url), 'data-anim="drone"')

    def test_home_shows_the_clubs_own_next_event_first(self):
        def event(club, days, title):
            start = timezone.now() + timedelta(days=days)
            return Event.objects.create(club=club, title=title, description="d", status="approved", start=start, end=start + timedelta(hours=1))

        other = event(Club.objects.create(name="Robo"), 1, "Sooner")
        for user in (self.pres, self.outsider, self.admin):
            self.client.force_login(user)
            self.assertEqual(self.client.get(reverse("dashboard")).context["next_event"], other)
        ours = event(self.club, 5, "Later")
        self.submitted()
        self.client.force_login(self.pres)
        ctx = self.client.get(reverse("dashboard")).context
        self.assertEqual((ctx["next_event"], ctx["next_is_ours"]), (ours, True))
        self.assertEqual(ctx["club_totals"], {"events": 2, "participants": 0})

    def test_club_sees_its_own_animation_on_home(self):
        def home():
            return self.client.get(reverse("dashboard")).content.decode()

        self.client.force_login(self.pres)
        self.assertEqual(home().count('data-anim="drone"'), 1)  # nothing planned
        start = timezone.now() + timedelta(days=2)
        Event.objects.create(club=Club.objects.create(name="Robo"), title="E", description="d", status="approved", start=start, end=start + timedelta(hours=1))
        self.assertEqual((home().count('data-anim="drone"'), home().count('data-anim="robot"')), (1, 1))  # another club is next
        Event.objects.create(club=self.club, title="F", description="d", status="approved", start=start, end=start + timedelta(hours=1))
        self.assertEqual((home().count('data-anim="drone"'), home().count('data-anim="robot"')), (1, 0))
        self.client.force_login(self.admin)
        self.assertEqual(home().count("data-anim"), 1)


class OtherClubTests(ReportTestCase):
    def test_what_other_clubs_see(self):
        r = self.submitted(estimated_budget=77777, resource_person="Speaker-X", requirements="Need-X", created_by=self.pres)
        e = r.event
        EventReport.objects.filter(pk=r.pk).update(actual_expenditure=66666, summary="Summary-X", actual_participants=4321)
        Event.objects.filter(pk=e.pk).update(office_remarks="Remark-X", attachment="x/plan.pdf")
        ActivityLog.objects.create(event=e, action="x", comment="Comment-X", from_status="approved", to_status="approved")
        member, viewer = (get_user_model().objects.create_user(n) for n in ("member", "viewer"))
        Membership.objects.create(user=member, club=self.club, role="member")
        viewer.groups.add(Group.objects.get(name=Roles.VIEWER))
        Membership.objects.create(user=self.outsider, club=Club.objects.create(name="Robo"), role="president")
        private = ["77,777", "66,666", "Summary-X", "Remark-X", "Comment-X", "Speaker-X", "Need-X", "plan.pdf", "History", "Submitted by"]
        photo = r.photos.first().image.name
        for status in Event.PUBLIC_STATUSES:
            Event.objects.filter(pk=e.pk).update(status=status)
            self.client.force_login(self.outsider)
            page = self.client.get(e.get_absolute_url()).content.decode()
            self.assertEqual([t for t in private if t in page], [], status)
            self.assertIn(photo, page)
            self.assertEqual("4321" in page, status == "closed", status)
            for user in (self.pres, member, viewer, self.admin):
                self.client.force_login(user)
                page = self.client.get(e.get_absolute_url()).content.decode()
                missing = [t for t in private if t not in page and not (t == "Remark-X" and status != "report_returned")]
                self.assertEqual(missing, [], (status, user))
                self.assertIn(photo, page)

        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(reverse("protected_file", args=["x/plan.pdf"])).status_code, 403)
        self.assertEqual(self.client.get(reverse("protected_file", args=[photo])).status_code, 200)
        self.assertEqual(self.client.get(reverse("event_list"), {"q": "Speaker-X"}).context["page"].paginator.count, 0)
        self.client.force_login(member)
        self.assertEqual(self.client.get(reverse("event_list"), {"q": "Speaker-X"}).context["page"].paginator.count, 1)


class StudentPageTests(ReportTestCase):
    def event(self, days=2, status="approved", club=None, **kw):
        start = timezone.now() + timedelta(days=days)
        return Event.objects.create(**{"club": club or self.club, "title": "Sky <b>Race", "description": "Come & fly", "status": status, "start": start, "end": start + timedelta(hours=2), **kw})

    def save(self, event, **data):
        return self.client.post(reverse("edit_page", args=[event.pk]), {"registration_url": "", "instagram_url": "", **data})

    def test_only_approved_events_without_private_details(self):
        e = self.event(estimated_budget=77777, budget_source="Sponsor-X", requirements="Need-X", resource_person="Speaker-X", office_remarks="Remark-X",
                       attachment="x/plan-X.pdf", created_by=self.pres, expected_participants=4321)
        ActivityLog.objects.create(event=e, actor=self.pres, action="x", comment="Comment-X", from_status="approved", to_status="approved")
        Attendee.objects.create(event=e, name="Student-X", email="s-x@example.com", phone="9999900000")
        url, home = reverse("public_event", args=[e.pk]), reverse("whats_on")
        for page in (home, url):
            text = self.client.get(page).content.decode()
            self.assertIn("Sky &lt;b&gt;Race", text)
            for private in ("77,777", "77777", "Sponsor-X", "Need-X", "Speaker-X", "Remark-X", "plan-X", "Comment-X", "Student-X", "s-x@", "99999", "4321", "Submitted by"):
                self.assertNotIn(private, text)
        for status in Event.Status.values:
            Event.objects.filter(pk=e.pk).update(status=status)
            shown = status in ("approved", "report_submitted", "report_returned", "closed")
            self.assertEqual(self.client.get(url).status_code, 200 if shown else 404, status)
            self.assertEqual("Race" in self.client.get(home).content.decode(), shown, status)
            self.assertEqual(self.client.post(url, {"title": "x"}).status_code, 200 if shown else 404)
        e.refresh_from_db()
        self.assertEqual(e.title, "Sky <b>Race")

    def test_list(self):
        robo = Club.objects.create(name="Robo")
        self.event(days=-3)
        self.event(days=9, title="Later", club=robo)
        now, soon = self.event(days=-0.04, title="Now"), self.event(days=1, title="Soon", registration_url="https://forms.gle/x")
        page = self.client.get(reverse("whats_on"))
        self.assertEqual(([x["title"] for x in page.context["happening"]], [x["title"] for x in page.context["coming"]]), (["Now"], ["Soon", "Later"]))
        for query, titles in (({"q": "robo"}, ["Later"]), ({"club": robo.pk}, ["Later"]), ({"q": "zzz"}, []), ({"club": "1 or 1=1"}, ["Soon", "Later"]), ({"club": "9" * 50}, ["Soon", "Later"])):
            self.assertEqual([x["title"] for x in self.client.get(reverse("whats_on"), query).context["coming"]], titles, query)
        self.assertContains(self.client.get(reverse("public_event", args=[soon.pk])), 'href="https://forms.gle/x"')
        Event.objects.filter(pk=soon.pk).update(start=now.start - timedelta(days=2), end=now.start - timedelta(days=1))
        over = self.client.get(reverse("public_event", args=[soon.pk]))
        self.assertContains(over, "This event is over")
        self.assertNotContains(over, "forms.gle")

    def test_links(self):
        e = self.event()
        self.client.force_login(self.pres)
        for bad in ("http://forms.gle/x", "javascript:alert(1)", "https://user:pw@forms.gle/x", "https://google.com@evil.example/", "https://localhost/", "https://127.0.0.1/",
                    "https://forms.gle:8443/x", "https://f\u043erms.gle/x", "data:text/html,x", "https://", "//evil"):
            self.assertEqual(self.save(e, registration_url=bad).status_code, 200, bad)
        for bad in ("https://instagram.com.evil.example/p/x", "https://evil.example/instagram.com", "https://notinstagram.com/p/x"):
            self.assertEqual(self.save(e, instagram_url=bad).status_code, 200, bad)
        e.refresh_from_db()
        self.assertEqual((e.registration_url, e.instagram_url), ("", ""))
        self.assertEqual(self.save(e, registration_url="forms.gle/abc", instagram_url="https://www.instagram.com/p/abc/?igsh=1").status_code, 302)
        e.refresh_from_db()
        self.assertEqual((e.registration_url, e.instagram_url), ("https://forms.gle/abc", "https://www.instagram.com/p/abc/?igsh=1"))
        self.assertIn("Registration link: https://forms.gle/abc", e.activity.get().comment)

    def test_poster(self):
        from PIL import Image

        e = self.event(status="submitted")
        exif = Image.Exif()
        exif[0x010E] = "SECRETPLACE"
        big = BytesIO()
        Image.new("RGB", (3000, 2000), "red").save(big, "JPEG", exif=exif)
        self.client.force_login(self.pres)
        self.assertEqual(self.save(e, poster=SimpleUploadedFile("a.jpg", b"<script>")).status_code, 200)
        self.assertEqual(self.save(e, poster=SimpleUploadedFile("a.svg", b"<svg/>")).status_code, 200)
        self.assertEqual(self.save(e, poster=SimpleUploadedFile("a.jpg", big.getvalue())).status_code, 302)
        e.refresh_from_db()
        first = e.poster.name
        full, small = (reverse("public_poster", args=[e.pk, size]) for size in ("full", "small"))
        self.client.logout()
        self.assertEqual(self.client.get(full).status_code, 404)  # not approved yet
        self.assertEqual(self.client.get(reverse("protected_file", args=[first])).status_code, 302)
        Event.objects.filter(pk=e.pk).update(status="approved")
        for url, edge in ((full, 1400), (small, 560)):
            data = b"".join(self.client.get(url).streaming_content)
            self.assertNotIn(b"SECRETPLACE", data)
            self.assertEqual(max(Image.open(BytesIO(data)).size), edge)
        self.assertContains(self.client.get(reverse("whats_on")), small)
        self.client.force_login(self.pres)
        clear = BytesIO()
        Image.new("RGBA", (50, 50), (0, 0, 0, 0)).save(clear, "PNG")
        self.save(e, poster=SimpleUploadedFile("b.png", clear.getvalue()))
        e.refresh_from_db()
        self.assertFalse(default_storage.exists(first) or default_storage.exists(first.replace(".jpg", "-small.jpg")))
        with default_storage.open(e.poster.name) as f:
            self.assertEqual(Image.open(f).getpixel((5, 5)), (255, 255, 255))
        second = e.poster.name
        self.save(e, remove_poster="on")
        e.refresh_from_db()
        self.assertEqual((e.poster.name, default_storage.exists(second)), ("", False))
        self.assertEqual(self.client.get(full).status_code, 404)

    def test_who_can_edit(self):
        e = self.event()
        member, viewer = (get_user_model().objects.create_user(n) for n in ("member", "viewer"))
        Membership.objects.create(user=member, club=self.club, role="member")
        viewer.groups.add(Group.objects.get(name=Roles.VIEWER))
        Membership.objects.create(user=self.outsider, club=Club.objects.create(name="Robo"), role="president")
        self.assertEqual(self.save(e, registration_url="https://a.example/").status_code, 302)  # to the login page
        for user in (member, viewer, self.outsider):
            self.client.force_login(user)
            self.assertEqual(self.save(e, registration_url="https://a.example/").status_code, 403)
        e.refresh_from_db()
        self.assertEqual(e.registration_url, "")
        self.client.force_login(self.pres)
        self.assertEqual(self.save(e, registration_url="https://a.example/").status_code, 302)
        Event.objects.filter(pk=e.pk).update(start=timezone.now() - timedelta(days=2), end=timezone.now() - timedelta(days=1))
        self.assertEqual(self.save(e).status_code, 403)  # over: only the office
        self.client.force_login(self.admin)
        self.assertEqual(self.save(e).status_code, 302)
        e.refresh_from_db()
        self.assertEqual(e.registration_url, "")

    def test_archive_takes_the_poster(self):
        e = self.submitted().event
        self.client.force_login(self.admin)
        self.save(e, poster=jpeg("p.jpg"))
        workflow.perform(self.admin, Event.objects.get(pk=e.pk), "accept_report")
        report = EventReport.objects.get(event=e)
        name = report.event.poster.name
        self.assertIn(name, archive.file_names(report))
        archive.remove_files(self.admin, [report])
        self.assertFalse(default_storage.exists(name) or default_storage.exists(name.replace(".jpg", "-small.jpg")))
        self.assertEqual(self.client.get(reverse("public_poster", args=[e.pk, "full"])).status_code, 404)
        self.assertNotContains(self.client.get(reverse("public_event", args=[e.pk])), "poster-full")
        self.assertEqual(self.client.get(e.get_absolute_url()).status_code, 200)


class SampleDataTests(ReportTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()  # of its own: tests that run at the same time share the other one
        self.addCleanup(folder.cleanup)
        own = override_settings(MEDIA_ROOT=folder.name)
        own.enable()
        self.addCleanup(own.disable)
        super().setUp()

    def run_it(self, action):
        out = StringIO()
        call_command("sample_data", action, stdout=out)
        return out.getvalue()

    def test_add_and_remove_leave_everything_else_alone(self):
        own_event = self.submitted().event
        own_club = Club.objects.create(name="Code Club", report_code="AI")  # same name as one sample club, short form of another
        draft = Event.objects.create(club=own_club, title="Private plan", description="d", start=own_event.start, end=own_event.end)
        models = [Club, Event, EventReport, ReportPhoto, Membership, get_user_model(), ActivityLog, Attendee, Venue, AcademicYear]
        before = [set(m.objects.values_list("pk", flat=True)) for m in models]
        folder = Path(settings.MEDIA_ROOT)
        files = {f for f in folder.rglob("*") if f.is_file()}

        text = self.run_it("add")
        password = re.search(r"all of them: (\S+)", text)[1]
        self.assertEqual(Event.objects.count(), 32)
        self.assertEqual((own_club.events.count(), own_club.memberships.count()), (1, 0))
        self.assertGreater(len({f for f in folder.rglob("*") if f.is_file()} - files), 100)
        with self.assertRaises(CommandError):
            self.run_it("add")
        users = get_user_model().objects.filter(username__startswith="demo_")
        self.assertFalse([u for u in users if u.groups.filter(name=Roles.OFFICE).exists() or u.is_superuser or u.is_staff])
        self.assertFalse(self.client.login(username="demo_office", password=password))
        self.assertFalse(self.client.login(username="demo_ai", password="demo12345"))
        for name in ("demo_management", "demo_ai"):
            self.assertTrue(self.client.login(username=name, password=password))
            for page in ("dashboard", "event_list", "analytics", "whats_on"):
                self.assertEqual(self.client.get(reverse(page)).status_code, 200)
        report = EventReport.objects.get(event__title="Inter-college Coding Sprint")
        self.assertEqual(self.client.get(reverse("report_pdf", args=[EventReport.objects.get(event__title="AI in Healthcare").event_id])).status_code, 200)
        self.assertEqual((report.event.club.name, report.reference.split("/")[1]), ("Code Club (sample)", "CODE"))
        self.assertIn("/AI-SAMPLE/", EventReport.objects.get(event__title="AI in Healthcare").reference)
        self.client.login(username="demo_code", password=password)
        self.assertEqual(self.client.get(draft.get_absolute_url()).status_code, 404)  # nothing of the real club with that name

        self.assertIn("30 events and 6 clubs", self.run_it("remove"))
        self.assertEqual([set(m.objects.values_list("pk", flat=True)) for m in models], before)
        self.assertEqual({f for f in folder.rglob("*") if f.is_file()}, files)
        self.assertTrue(Event.objects.filter(pk=own_event.pk).exists())

    def test_a_sample_club_with_real_people_stays(self):
        self.run_it("add")
        club = Club.objects.get(name="AI Club")
        Membership.objects.create(user=self.outsider, club=club, role="president")
        self.assertIn("Kept, because", self.run_it("remove"))
        self.assertTrue(Membership.objects.filter(user=self.outsider, club=club).exists())
