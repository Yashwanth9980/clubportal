"""
Fill the portal with sample clubs, users and events so you can try every screen.
ONLY for trying it out - do not run on the real server after go-live.

    python manage.py seed_demo
All demo accounts use the password: demo12345
"""
from datetime import timedelta
from io import BytesIO

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.utils import timezone

from events.report_format import result_fields
from events.models import (
    AcademicYear, ActivityLog, Club, Event, EventReport, Membership, ReportPhoto, Roles, Venue,
)

PASSWORD = "demo12345"
CLUBS = [
    ("AI Club", "AI", "technical"),
    ("Code Club", "Code", "technical"),
    ("Robotics Club", "Robotics", "technical"),
    ("Cyber Security Club", "CyberSec", "technical"),
    ("IoT Club", "IoT", "technical"),
    ("Green Innovators Club", "Green", "technical"),
    ("Drama and Arts Club", "Arts", "non_technical"),
]
VENUES = [("Seminar Hall 1", 200), ("Seminar Hall 2", 120), ("Computer Lab 3", 60), ("Open Air Theatre", 500), ("Conference Room", 30)]


def _photo(color, label):
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (1200, 800), color)
    d = ImageDraw.Draw(img)
    d.rectangle([60, 60, 1140, 740], outline=(255, 255, 255), width=6)
    d.text((100, 100), label, fill=(255, 255, 255))
    buf = BytesIO()
    img.save(buf, "JPEG", quality=80)
    return ContentFile(buf.getvalue(), name="photo.jpg")


class Command(BaseCommand):
    help = "Create demo data for trying out the portal."

    def handle(self, *args, **opts):
        call_command("setup_portal")
        User = get_user_model()
        year = AcademicYear.objects.get(is_current=True)
        now = timezone.now()

        def user(username, first, last, group=None, staff=False):
            u, _ = User.objects.get_or_create(username=username, defaults={"first_name": first, "last_name": last, "email": f"{username}@example.com"})
            u.set_password(PASSWORD)
            u.is_staff = staff
            u.save()
            if group:
                u.groups.add(Group.objects.get(name=group))
            return u

        office = user("office", "Welfare", "Office", Roles.OFFICE, staff=True)
        user("viewer", "Management", "Viewer", Roles.VIEWER)
        venues = [Venue.objects.get_or_create(name=n, defaults={"capacity": c})[0] for n, c in VENUES]

        clubs = []
        for name, short, cat in CLUBS:
            club, _ = Club.objects.get_or_create(name=name, defaults={"short_name": short, "category": cat, "description": f"Student-run {name.lower()}."})
            clubs.append(club)
            key = short.lower()
            pres = user(f"{key}_president", short, "President")
            sec = user(f"{key}_secretary", short, "Secretary")
            coord = user(f"{key}_faculty", short, "Coordinator")
            Membership.objects.get_or_create(user=pres, club=club, academic_year=year, defaults={"role": Membership.Role.PRESIDENT})
            Membership.objects.get_or_create(user=sec, club=club, academic_year=year, defaults={"role": Membership.Role.SECRETARY})
            for n in range(1, 4):
                m = user(f"{key}_member{n}", short, f"Member {n}")
                Membership.objects.get_or_create(user=m, club=club, academic_year=year, defaults={"role": Membership.Role.MEMBER})
            club.faculty_coordinators.add(coord)

        if Event.objects.exists():
            self.stdout.write("Events already exist - skipping demo events.")
            return

        S = Event.Status
        T = Event.EventType
        plan = [
            # club, title, type, days from now, hours, venue, status
            (0, "Hands-on with Large Language Models", T.WORKSHOP, -40, 3, 0, S.CLOSED),
            (1, "Inter-college Coding Sprint", T.HACKATHON, -25, 8, 2, S.CLOSED),
            (2, "Line-follower Robot Challenge", T.COMPETITION, -9, 4, 3, S.APPROVED),       # report overdue
            (3, "Capture the Flag Night", T.COMPETITION, -3, 5, 2, S.APPROVED),             # report due
            (4, "Smart Campus Sensors Demo", T.EXHIBITION, -6, 3, 1, S.REPORT_SUBMITTED),
            (5, "E-waste Collection Drive", T.OUTREACH, -15, 6, 3, S.REPORT_RETURNED),
            (0, "Guest Talk: AI in Healthcare", T.TALK, 14, 2, 0, S.SUBMITTED),
            (1, "Git and GitHub Bootcamp", T.BOOTCAMP, 18, 3, 2, S.SUBMITTED),
            (6, "Street Play on Digital Safety", T.CULTURAL, 21, 2, 3, S.CHANGES_REQUESTED),
            (2, "Drone Assembly Workshop", T.WORKSHOP, 12, 4, 1, S.APPROVED),
            (3, "Password Security Awareness", T.TALK, 25, 2, 0, S.DRAFT),
            (4, "IoT Ideathon", T.HACKATHON, 20, 6, 0, S.REJECTED),
            (5, "Tree Plantation Day", T.OUTREACH, 30, 3, 3, S.APPROVED),
            (1, "Competitive Programming Contest", T.COMPETITION, 18, 3, 2, S.SUBMITTED),  # clashes with bootcamp
        ]
        colors = [(41, 98, 160), (15, 110, 86), (153, 60, 29), (83, 74, 183), (133, 79, 11)]
        for ci, title, etype, days, hours, vi, status in plan:
            club = clubs[ci]
            bearer = club.memberships.filter(role=Membership.Role.PRESIDENT).first().user
            start = (timezone.localtime(now) + timedelta(days=days)).replace(hour=10, minute=0, second=0, microsecond=0)
            e = Event.objects.create(
                club=club, title=title, event_type=etype, start=start, end=start + timedelta(hours=hours),
                venue=venues[vi], expected_participants=60 + 10 * ci, audience=Event.Audience.INTERNAL,
                resource_person="Industry expert (demo)" if etype in (T.TALK, T.WORKSHOP) else "",
                estimated_budget=2000 + 500 * ci, budget_source="Club funds",
                description=f"{title}: a {etype} organised by the {club.name} for students of all years.",
                requirements="Projector, microphone, 2 volunteers", created_by=bearer, status=S.DRAFT,
            )
            log = lambda actor, action, frm, to, c="": ActivityLog.objects.create(event=e, actor=actor, action=action, from_status=frm, to_status=to, comment=c)
            log(bearer, "Created draft", S.DRAFT, S.DRAFT)
            if status == S.DRAFT:
                continue
            e.submitted_at = min(start - timedelta(days=12), now - timedelta(days=1, hours=ci))
            log(bearer, "Submit for approval", S.DRAFT, S.SUBMITTED)
            if status == S.SUBMITTED:
                e.status = status
                e.save()
                continue
            e.decided_by, e.decided_at = office, e.submitted_at + timedelta(days=2)
            if status == S.CHANGES_REQUESTED:
                e.office_remarks = "Please add the script outline and confirm the venue booking."
                log(office, "Request changes", S.SUBMITTED, status, e.office_remarks)
            elif status == S.REJECTED:
                e.office_remarks = "Clashes with internal assessments that week. Please propose a date after the exams."
                log(office, "Reject", S.SUBMITTED, status, e.office_remarks)
            else:
                log(office, "Approve", S.SUBMITTED, S.APPROVED)
            e.status = status
            e.save()
            if status in (S.REPORT_SUBMITTED, S.REPORT_RETURNED, S.CLOSED):
                r = EventReport(
                    event=e, held_on=timezone.localtime(start).date(), actual_participants=50 + 7 * ci,
                    external_participants=10 if etype == T.HACKATHON else 0,
                    summary=f"The {title.lower()} was conducted as planned with active participation.",
                    outcomes="Participants completed hands-on tasks; top three were awarded certificates.",
                    faculty_coordinator="Prof. Demo Coordinator",
                    objectives="Introduce students to the topic\nGive hands-on practice\nBuild teamwork across departments",
                    results={k: "First point\nSecond point" for k in result_fields(e)},
                    improvements="Book a larger hall and start registration earlier.",
                    feedback="Average rating 4.4 / 5. Students asked for a follow-up session.",
                    actual_expenditure=1500 + 400 * ci, submitted_by=bearer, submitted_at=e.end + timedelta(days=2),
                    social_links="https://example.com/post/demo",
                )
                r.attendance_file.save("attendance.csv", ContentFile(b"Name,USN\nStudent A,001\nStudent B,002\n"), save=False)
                r.save()
                for n in range(3):
                    ReportPhoto.objects.create(report=r, image=_photo(colors[(ci + n) % 5], f"{title} - photo {n + 1}"))
                log(bearer, "Submit report", S.APPROVED, S.REPORT_SUBMITTED)
                if status == S.REPORT_RETURNED:
                    e.office_remarks = "Attendance sheet is not signed by the faculty coordinator. Please re-upload."
                    log(office, "Send report back", S.REPORT_SUBMITTED, status, e.office_remarks)
                    e.save()
                if status == S.CLOSED:
                    r.verified_by, r.verified_at = office, r.submitted_at + timedelta(days=1)
                    r.save()
                    log(office, "Accept report and close", S.REPORT_SUBMITTED, S.CLOSED)
        self.stdout.write(self.style.SUCCESS(f"Demo data ready. Log in as 'office', 'viewer' or 'ai_president' with password {PASSWORD}"))
