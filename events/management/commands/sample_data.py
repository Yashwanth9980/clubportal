"""
Put a full set of sample clubs and events in the portal, to show it to someone, and take it out again.

    python manage.py sample_data add
    python manage.py sample_data remove

Unlike seed_demo, this can run on the real portal: it changes nothing that is already there, makes a new
password each time, and gives no sample account the rights of the office. "remove" deletes the sample clubs
and accounts, and every event that a sample account created.
"""
import random
import secrets
from datetime import datetime, timedelta
from io import BytesIO

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from events import attendance
from events.forms import EventPageForm
from events.models import (
    AcademicYear, ActivityLog, Attendee, Club, Department, Event, EventReport, Membership, ReportPhoto, Roles, small_poster,
)
from events.report_format import FONT_DIR, assign_reference, result_fields

MARK = "Sample club, added to show the portal."
SUFFIX = " (sample)"  # added to the name if there already is a club with that name
NOTE = "(Sample event, added to show the portal.)"
OFFICE = "demo_office"  # only a name in the history: it cannot log in
VIEWER = "demo_management"
S, T, A = Event.Status, Event.EventType, Event.Audience
IN, OPEN = A.INTERNAL, A.OPEN
DUE, NEXT = "due", "next"  # approved events: over and waiting for the report, or coming up

CLUBS = {  # key: (name, short name, short form for reports, category, poster colours)
    "ai": ("AI Club", "AI", "AI", "technical", ("#1f3fd6", "#ffffff")),
    "code": ("Code Club", "Code", "CODE", "technical", ("#ffd84a", "#111111")),
    "robotics": ("Robotics Club", "Robotics", "ROBO", "technical", ("#d71921", "#ffffff")),
    "cyber": ("Cyber Security Club", "Cyber", "CYBER", "technical", ("#111113", "#5dff9b")),
    "green": ("Green Innovators Club", "Green", "GREEN", "technical", ("#12734a", "#ffffff")),
    "drama": ("Drama and Arts Club", "Drama", "DRAMA", "non_technical", ("#f3a6c8", "#111111")),
}
L3, H1, H2, OA, CG = "Computer Lab 3", "Seminar Hall 1", "Seminar Hall 2", "Open Air Theatre", "Campus grounds"

# club, title, type, start, hours, venue, audience, speaker, state,
# expected, came, from outside, budget, spent, days until the report, days until the office checked it, about, three points
EVENTS = [
    ("green", "Tree Plantation Day", T.OUTREACH, "2026-08-01 08:00", 4, CG, IN, 0, S.CLOSED, 250, 236, 0, 10000, 9200, 4, 2,
     "Students plant native saplings along the campus boundary, and each group looks after its trees for a year.", ("120 native saplings planted", "Trees numbered and mapped", "A watering plan for every group")),
    ("ai", "Hands-on with Large Language Models", T.WORKSHOP, "2026-08-08 10:00", 4, L3, IN, 1, S.CLOSED, 60, 57, 0, 6000, 5400, 3, 2,
     "A practical session on how language models work, how to write good prompts, and where the answers go wrong.", ("How a language model works", "Writing and testing prompts", "Checking answers for mistakes")),
    ("code", "Git and GitHub Basics", T.WORKSHOP, "2026-08-14 14:00", 3, L3, IN, 0, S.CLOSED, 60, 60, 0, 2500, 2100, 1, 2,
     "First steps with version control for second year students: commits, branches and pull requests.", ("Commits and branches", "Pull requests and reviews", "Solving merge conflicts")),
    ("robotics", "Line Follower Challenge", T.COMPETITION, "2026-08-21 10:00", 5, H2, OPEN, 0, S.CLOSED, 100, 92, 18, 12000, 11500, 5, 2,
     "Teams build a small robot that follows a black line. The fastest clean lap wins.", ("Robot check and practice laps", "Timed qualifying round", "Final on a harder track")),
    ("cyber", "Password Safety Awareness", T.TALK, "2026-08-28 11:00", 2, H1, IN, 1, S.CLOSED, 190, 181, 0, 2000, 1500, 2, 1,
     "How accounts are stolen, and simple habits that stop it. Open to students of every department.", ("Long and different passwords", "Two-step login", "Spotting a fake login page")),
    ("drama", "Street Play on Digital Safety", T.CULTURAL, "2026-08-29 16:00", 2, OA, IN, 0, S.CLOSED, 400, 372, 0, 6000, 5800, 3, 2,
     "A street play about online fraud, written and performed by students.", ("Street play in three scenes", "Songs by the club's band", "Questions from the audience")),
    ("green", "E-waste Collection Drive", T.OUTREACH, "2026-09-04 09:00", 6, CG, IN, 0, S.CLOSED, 300, 274, 0, 5000, 4300, 3, 2,
     "Bring old phones, chargers and batteries. They go to an authorised recycler.", ("Collection desks in each block", "Sorting by type", "Hand-over for safe recycling")),
    ("ai", "AI in Healthcare", T.TALK, "2026-09-11 14:00", 2, H1, OPEN, 1, S.CLOSED, 180, 164, 22, 5000, 4200, 2, 3,
     "A guest lecture on how hospitals use AI to read scans, and why a doctor still decides.", ("Reading X-rays and scans", "Privacy of patients", "Careers in health technology")),
    ("code", "Inter-college Coding Sprint", T.HACKATHON, "2026-09-18 09:00", 9, H2, OPEN, 0, S.CLOSED, 120, 112, 41, 25000, 23800, 6, 3,
     "One day to build a working app for a real campus problem, in teams of four.", ("Problem statements at 9 AM", "Mentor rounds through the day", "Demos to the judges")),
    ("robotics", "Drone Assembly Workshop", T.WORKSHOP, "2026-09-25 10:00", 5, H2, IN, 1, S.CLOSED, 80, 74, 0, 18000, 17250, 3, 3,
     "Assemble a small quadcopter from its parts and learn the safety rules before the first flight.", ("Frame, motors and propellers", "Flight controller setup", "Safety and flying rules")),
    ("drama", "Poster Making Contest", T.COMPETITION, "2026-09-26 10:00", 3, H2, IN, 0, S.CLOSED, 90, 83, 0, 3500, 3200, 2, 2,
     "Make a poster on 'My campus in 2050'. Paper and colours are provided.", ("Theme given at the start", "Two hours to draw", "Display and judging")),
    ("ai", "Machine Learning Bootcamp", T.BOOTCAMP, "2026-10-09 09:30", 7, L3, IN, 1, S.CLOSED, 60, 54, 0, 9000, 8650, 5, 2,
     "A full day from a raw data file to a trained model, with Python notebooks.", ("Cleaning a data set", "Training a first model", "Measuring how good it is")),
    ("green", "Seed Ball Workshop", T.WORKSHOP, "2026-10-10 10:00", 3, OA, IN, 0, S.CLOSED, 120, 118, 0, 3000, 2700, 2, 4,
     "Make seed balls from soil and compost for the next rainy season.", ("Choosing native seeds", "Mixing soil and compost", "Drying and storing")),
    ("cyber", "Capture the Flag", T.COMPETITION, "2026-10-16 10:00", 6, L3, OPEN, 0, S.CLOSED, 60, 55, 14, 9000, 8400, 6, 2,
     "Teams solve security puzzles on practice systems made for the contest.", ("Web and password puzzles", "Hidden messages", "Live scoreboard")),
    ("code", "Competitive Programming Contest", T.COMPETITION, "2026-10-23 10:00", 4, L3, IN, 0, S.CLOSED, 60, 52, 0, 5000, 4600, 2, 1,
     "Six problems in three hours, from easy to hard. Any language is allowed.", ("Practice round", "Six problems in three hours", "Solutions explained afterwards")),
    ("robotics", "Arduino for Beginners", T.WORKSHOP, "2026-10-30 14:00", 3, L3, IN, 0, S.CLOSED, 60, 59, 0, 6500, 6100, 2, 2,
     "Blink a light, read a sensor and move a motor. No experience needed.", ("Lights and buttons", "Reading a sensor", "Moving a motor")),
    ("drama", "Inter-college Theatre Festival", T.CULTURAL, "2026-11-13 10:00", 8, OA, OPEN, 0, S.CLOSED, 480, 451, 126, 45000, 43600, 6, 3,
     "Short plays by teams from several colleges, with prizes for the best play and the best actor.", ("Nine short plays", "Mime and mono acting", "Prize ceremony")),
    ("cyber", "Ethical Hacking Workshop", T.WORKSHOP, "2026-11-20 10:00", 5, L3, IN, 1, S.CLOSED, 60, 56, 0, 7500, 7000, 3, 3,
     "How security testers find weak points with permission, and how to report them.", ("Rules and permission", "Finding weak points", "Writing a clear report")),
    ("ai", "AI Project Showcase", T.EXHIBITION, "2026-11-27 10:00", 5, H2, IN, 0, S.CLOSED, 110, 103, 0, 7000, 6300, 4, 3,
     "Student teams show the AI projects they built this semester.", ("Attendance by face recognition", "Sign language reader", "Crop disease finder")),
    ("code", "Web Development Bootcamp", T.BOOTCAMP, "2026-12-04 09:30", 7, L3, IN, 1, S.CLOSED, 60, 58, 0, 8000, 7200, 4, 4,
     "Build and publish your first website in one day.", ("Pages with HTML and CSS", "A form that works", "Publishing the site")),
    ("robotics", "Robo Soccer", T.COMPETITION, "2026-12-11 10:00", 6, OA, OPEN, 0, DUE, 250, None, 0, 20000, 0, 0, 0,
     "Two robots per side, five minutes per half. Teams from other colleges are welcome.", ()),
    ("green", "Solar Energy Talk", T.TALK, "2026-12-14 14:00", 2, H2, IN, 1, S.REPORT_RETURNED, 110, 97, 0, 4000, 3600, 2, 1,
     "How a solar roof works, what it costs, and how much power our campus could make.", ("Parts of a solar roof", "Costs and savings", "An estimate for our campus")),
    ("cyber", "Online Fraud Awareness Drive", T.OUTREACH, "2026-12-17 11:00", 3, CG, IN, 0, S.REPORT_SUBMITTED, 300, 268, 0, 3500, 3100, 4, 0,
     "Volunteers explain common payment frauds, and where to report them.", ("Desks at four places", "Leaflets in two languages", "How to report a fraud")),
    ("drama", "Photography Exhibition", T.EXHIBITION, "2026-12-18 10:00", 6, H2, IN, 0, DUE, 110, None, 0, 8000, 0, 0, 0,
     "Sixty photographs of campus life, taken by students.", ()),
    ("ai", "Prompt Design Contest", T.COMPETITION, "2027-01-22 10:00", 3, L3, IN, 0, NEXT, 60, None, 0, 4000, 0, 0, 0,
     "Solve five tasks with an AI assistant. The clearest prompts win.", ()),
    ("green", "Campus Cleanliness Drive", T.OUTREACH, "2027-01-23 08:00", 4, CG, IN, 0, NEXT, 300, None, 0, 4500, 0, 0, 0,
     "Two hours of cleaning and one of sorting, followed by breakfast for all volunteers.", ()),
    ("robotics", "Robotics Expo", T.EXHIBITION, "2027-02-05 10:00", 6, H1, OPEN, 0, NEXT, 200, None, 0, 22000, 0, 0, 0,
     "See, touch and drive the robots built by our students this year.", ()),
    ("cyber", "Safe Internet Day Talk", T.TALK, "2027-02-09 11:00", 2, H1, IN, 1, S.DRAFT, 180, None, 0, 3000, 0, 0, 0,
     "A talk on staying safe online, for all first year students.", ()),
    ("code", "24-hour Hackathon", T.HACKATHON, "2027-02-12 09:00", 24, H1, OPEN, 0, S.SUBMITTED, 200, None, 0, 60000, 0, 0, 0,
     "Fifty teams, one night, one working product each. Mentors stay through the night.", ()),
    ("drama", "Annual Cultural Evening", T.CULTURAL, "2027-02-19 17:00", 4, OA, OPEN, 0, S.CHANGES_REQUESTED, 500, None, 0, 55000, 0, 0, 0,
     "Dance, music and drama by students of every department.", ()),
]


def picture(title, colours, seed, size, small=""):
    """A simple drawing: circles, the title and a small line below."""
    from PIL import Image, ImageDraw, ImageFont

    rng, (w, h), (back, ink) = random.Random(seed), size, colours
    img = Image.new("RGB", size, back)
    d = ImageDraw.Draw(img)
    x, y, step = rng.randint(w // 2, w), rng.randint(h // 2, h), w // 14
    for i in range(1, 8):
        d.ellipse((x - i * step, y - i * step, x + i * step, y + i * step), outline=ink, width=max(2, w // 220))
    bold = str(FONT_DIR / "Carlito-Bold.ttf")
    font, lines = ImageFont.truetype(bold, w // 8), []
    for word in title.split():
        if lines and d.textlength(f"{lines[-1]} {word}", font) < w * 0.84:
            lines[-1] += f" {word}"
        else:
            lines.append(word)
    font = ImageFont.truetype(bold, min(w // 8, int(w // 8 * w * 0.84 / max(d.textlength(t, font) for t in lines))))
    d.multiline_text((w * 0.08, w * 0.08), "\n".join(lines), ink, font, spacing=w // 60, stroke_width=w // 60, stroke_fill=back)
    d.text((w * 0.08, h - w * 0.13), small, ink, ImageFont.truetype(bold, w // 22), stroke_width=w // 100, stroke_fill=back)
    data = BytesIO()
    img.save(data, "JPEG", quality=80)
    return ContentFile(data.getvalue(), name="picture.jpg")


class Command(BaseCommand):
    help = "Add sample clubs and events to show the portal, or remove them again."

    def add_arguments(self, parser):
        parser.add_argument("action", choices=["add", "remove"])

    def handle(self, *args, action, **opts):
        self.names = [OFFICE, VIEWER, *(f"demo_{key}" for key in CLUBS)]
        self.users = get_user_model().objects.filter(username__in=self.names)
        self.files = []
        getattr(self, action)()

    # -------------------------------------------------------------- add
    def add(self):
        if self.users.exists():
            raise CommandError("The sample data is already there. To start again, first run: python manage.py sample_data remove")
        if not Group.objects.filter(name=Roles.VIEWER).exists() or not AcademicYear.objects.exists():
            raise CommandError("First run: python manage.py setup_portal")
        password = "-".join("".join(secrets.choice("abcdefghjkmnpqrstuvwxyz23456789") for _ in range(4)) for _ in range(3))
        self.stdout.write("Adding 6 clubs and 30 events. This can take a minute...")
        try:
            with transaction.atomic():
                self._add(password)
        except BaseException:
            for name in self.files:
                default_storage.delete(name)
            raise
        self.stdout.write(self.style.SUCCESS("SAMPLE DATA READY"))
        self.stdout.write("Log in with one of these names:")
        self.stdout.write("  " + ", ".join(n for n in self.names if n != OFFICE))
        self.stdout.write(f"Password for all of them: {password}")
        self.stdout.write("Write it down now. It is not shown again.")
        self.stdout.write(f"Keep it private: like every management account, {VIEWER} can see the real clubs too.")

    def _user(self, username, first, last, password=None):
        user = get_user_model()(username=username, first_name=first, last_name=last, is_active=password is not None)
        user.set_password(password)  # None: nobody can log in
        user.save()
        return user

    def _add(self, password):
        self.now, year = timezone.now(), AcademicYear.current()
        self.office = self._user(OFFICE, "Welfare Office", "(sample)")
        self._user(VIEWER, "Management", "(sample)", password).groups.add(Group.objects.get(name=Roles.VIEWER))
        clubs = {}
        for key, (name, short, code, category, _) in CLUBS.items():
            # Never a club that is already there: the sample president would see its reports.
            if Club.objects.filter(name__iexact=name).exists():
                name, short = name + SUFFIX, short + SUFFIX
            if Club.objects.filter(report_code__iexact=code).exists():
                code += "-SAMPLE"
            club = Club.objects.create(name=name, short_name=short, report_code=code, category=category, description=MARK)
            user = self._user(f"demo_{key}", name, "President", password)
            user.last_login = self.now - timedelta(days=75 if key == "drama" else 1 + len(key))
            user.save(update_fields=["last_login"])
            Membership.objects.create(user=user, club=club, role=Membership.Role.PRESIDENT, academic_year=year)
            clubs[key] = club, user
        departments = list(Department.objects.filter(is_active=True).values_list("name", flat=True)[:6]) or ["CSE", "ISE", "ECE", "Mechanical", "Civil"]
        for number, row in enumerate(EVENTS, 1):
            self._event(number, *clubs[row[0]], CLUBS[row[0]][4], departments, *row[1:])

    def _log(self, event, actor, action, old, new, when, comment=""):
        entry = ActivityLog.objects.create(event=event, actor=actor, action=action, from_status=old, to_status=new, comment=comment)
        ActivityLog.objects.filter(pk=entry.pk).update(created_at=when)

    def _event(self, number, club, bearer, colours, departments, title, kind, start, hours, venue, audience, speaker, state,
               expected, came, outside, budget, spent, report_days, check_days, about, points):
        start = timezone.make_aware(datetime.strptime(start, "%Y-%m-%d %H:%M"))
        status = S.APPROVED if state in (DUE, NEXT) else state
        sent = min(start - timedelta(days=13 + number % 5), self.now - timedelta(days=1 if status == S.SUBMITTED else 5))
        answered = sent + timedelta(days=1 + number % 3, hours=3)
        remarks = {S.CHANGES_REQUESTED: "Please add the list of performances and confirm the closing time.",
                   S.REPORT_RETURNED: "The bill for the speaker's travel is missing. Please add it and send the report again."}.get(status, "")
        event = Event.objects.create(
            club=club, title=title, event_type=kind, start=start, end=start + timedelta(hours=hours), venue_other=venue, audience=audience,
            description=f"{about}\n\n{NOTE}", expected_participants=expected, resource_person="Guest speaker (sample)" if speaker else "",
            estimated_budget=budget, budget_source="Club funds", requirements="Projector, sound system and four volunteers",
            created_by=bearer, status=status, office_remarks=remarks,
            submitted_at=None if status == S.DRAFT else sent,
            decided_by=None if status in (S.DRAFT, S.SUBMITTED) else self.office, decided_at=None if status in (S.DRAFT, S.SUBMITTED) else answered,
        )
        self._log(event, bearer, "Created draft", S.DRAFT, S.DRAFT, sent - timedelta(hours=2))
        if status == S.DRAFT:
            return
        self._log(event, bearer, "Submit for approval", S.DRAFT, S.SUBMITTED, sent)
        if status == S.SUBMITTED:
            return
        if status == S.CHANGES_REQUESTED:
            self._log(event, self.office, "Request changes", S.SUBMITTED, status, answered, remarks)
            return
        self._log(event, self.office, "Approve", S.SUBMITTED, S.APPROVED, answered)
        links = {"instagram_url": "https://www.instagram.com/"}
        if kind != T.OUTREACH:
            links["registration_url"] = "https://www.google.com/forms/about/"
        poster = picture(title, colours, number, (1080, 1350), f"{start:%d %B}  ·  {venue}")
        form = EventPageForm(links, {"poster": poster}, instance=event)
        if not form.is_valid():
            raise CommandError(f"Poster of {title}: {form.errors.as_text()}")
        form.save_page("")
        self.files += [event.poster.name, small_poster(event.poster.name)]
        if came:
            self._report(number, event, bearer, colours, departments, came, outside, spent, report_days, check_days, points, remarks)

    def _report(self, number, event, bearer, colours, departments, came, outside, spent, report_days, check_days, points, remarks):
        club, handed_in = event.club, event.end + timedelta(days=report_days)
        checked = handed_in + timedelta(days=check_days)
        if came <= 120:
            self._check_ins(number, event, departments, came, outside)
        lines = "\n".join(points)
        answers = {
            "topics": lines, "skills": "Working in small groups, solving problems step by step and explaining the result to others.",
            "tools": "Laptops, projector and free software", "speaker": "Guest speaker (sample), with ten years of experience in the field.", "key_points": lines,
            "teams": f"{max(came // 4, 1)} teams, {came} participants", "judges": "Two faculty members (sample)\nOne guest from industry (sample)",
            "winners": "First: Team Alpha (sample)\nSecond: Team Beta (sample)\nThird: Team Gamma (sample)",
            "projects": lines, "visitors": f"{came} visitors", "performances": lines, "chief_guest": "Guest of honour (sample)",
            "activity": lines, "people_helped": f"{came} students and staff took part", "partner": "",
        }
        report = EventReport(
            event=event, held_on=timezone.localtime(event.start).date(), actual_participants=came, external_participants=outside,
            faculty_coordinator="Faculty Coordinator (sample)", actual_expenditure=spent, submitted_by=bearer, submitted_at=handed_in,
            objectives="Introduce students to the subject\nGive every participant something to do, not only to watch\nBring students of different departments together",
            summary=(
                f"The {club.name} held {event.title} at the {event.venue_label} with {came} participants, against {event.expected_participants} expected.\n\n"
                f"The faculty coordinator opened the event and explained the plan for the day. The main part covered: {'; '.join(p[0].lower() + p[1:] if p[1:2].islower() else p for p in points)}. "
                "Student volunteers helped at every table, so nobody was left waiting, and questions were answered during the session.\n\n"
                "The event closed on time with feedback from the participants and a vote of thanks.\n\n(Sample report, added to show the portal.)"
            ),
            results={key: answers[key] for key in result_fields(event) if answers[key]},
            outcomes="Participants took an active part and can continue on their own. The club received new members and will plan a follow-up event next semester.",
            feedback=f"Average rating {4.1 + number % 7 / 10:.1f} out of 5. Students asked for more time for practice.",
            improvements="Open registration a week earlier and keep ten extra seats ready.",
        )
        sheet = attendance.sheet(event) if came <= 120 else b"No.,Name\r\n1,Sample attendance sheet\r\n"
        report.attendance_file.save("attendance.csv", ContentFile(sheet), save=False)
        report.attendance_generated = came <= 120
        if event.status == S.CLOSED:
            report.verified_by, report.verified_at = self.office, checked
        report.save()
        self.files.append(report.attendance_file.name)
        assign_reference(report)
        for n, words in enumerate(points):
            photo = ReportPhoto.objects.create(report=report, image=picture(words, colours, number * 10 + n, (1000, 700), "Sample photo"))
            self.files.append(photo.image.name)
        self._log(event, bearer, "Submit report", S.APPROVED, S.REPORT_SUBMITTED, handed_in)
        if event.status == S.CLOSED:
            self._log(event, self.office, "Accept report and close", S.REPORT_SUBMITTED, S.CLOSED, checked)
        elif event.status == S.REPORT_RETURNED:
            self._log(event, self.office, "Send report back", S.REPORT_SUBMITTED, S.REPORT_RETURNED, checked, remarks)

    def _check_ins(self, number, event, departments, came, outside):
        """People who scanned the QR code. Some students come to several events of a club."""
        rng, people = random.Random(number), []
        for i, n in enumerate(rng.sample(range(1, 181), came)):
            visitor = i < outside
            who = f"Sample Visitor {n}" if visitor else f"Sample Student {event.club_id}-{n}"
            roll = "" if visitor else f"SAMPLE{event.club_id}{n:03}"
            people.append(Attendee(
                event=event, name=who, roll=roll, identity=f"sample:{roll or who}", kind=Attendee.Kind.VISITOR if visitor else Attendee.Kind.STUDENT,
                department="" if visitor else departments[n % 7 % len(departments)], year="" if visitor else str(1 + n % 9 % 4),
                college="Sample College" if visitor else "",
            ))
        Attendee.objects.bulk_create(people)
        Attendee.objects.filter(event=event).update(created_at=event.start + timedelta(minutes=5))

    # -------------------------------------------------------------- remove
    def remove(self):
        events = Event.objects.filter(created_by__in=self.users)
        reports = EventReport.objects.filter(event__in=events)
        for event in events:
            self.files += [event.attachment.name, event.poster.name, small_poster(event.poster.name) if event.poster else ""]
        for report in reports.prefetch_related("photos"):
            self.files += [report.attendance_file.name, report.bills_file.name, *(p.image.name for p in report.photos.all())]
        with transaction.atomic():
            count = events.count()
            events.delete()
            self.users.delete()
            sample = Club.objects.filter(description=MARK, name__in=[c[0] + end for c in CLUBS.values() for end in ("", SUFFIX)])
            unused = sample.filter(events=None, memberships=None, faculty_coordinators=None)
            clubs = unused.count()
            Club.objects.filter(pk__in=list(unused.values_list("pk", flat=True))).delete()
            kept = list(sample.values_list("name", flat=True))
        for name in filter(None, self.files):
            default_storage.delete(name)
        self.stdout.write(self.style.SUCCESS(f"SAMPLE DATA REMOVED: {count} events and {clubs} clubs. Everything else is unchanged."))
        if kept:
            self.stdout.write(f"Kept, because other people or events were added to them: {', '.join(kept)}")
