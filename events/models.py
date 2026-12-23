import os
import re
import uuid
from datetime import date, timedelta
from fnmatch import fnmatchcase
from io import BytesIO
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.core.files.base import ContentFile
from django.db import models
from django.db.models import F, OuterRef, Q, Subquery
from django.urls import reverse
from django.utils import timezone

RULES = settings.PORTAL


# ===================================================================== roles
class Roles:
    """Group names used for permissions. Created by the 'setup_portal' command."""

    OFFICE = "Student Welfare Office"
    VIEWER = "Management (view only)"


def is_office(user):
    return user.is_authenticated and (user.is_superuser or user.groups.filter(name=Roles.OFFICE).exists())


def is_viewer(user):
    return user.is_authenticated and user.groups.filter(name=Roles.VIEWER).exists()


def sees_everything(user):
    return is_office(user) or is_viewer(user)


# ===================================================================== reference data
class AcademicYear(models.Model):
    name = models.CharField(max_length=20, unique=True, help_text="For example 2026-27")
    start_date = models.DateField()
    end_date = models.DateField()
    is_current = models.BooleanField(default=False)

    class Meta:
        ordering = ["-start_date"]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if self.is_current:
            AcademicYear.objects.exclude(pk=self.pk).update(is_current=False)

    @classmethod
    def covering(cls, d):
        """The year containing date d. If the years on record have run out, the
        next one is created with the same start and end days as the last."""
        year = cls.objects.filter(start_date__lte=d, end_date__gte=d).first()
        if year:
            return year
        last = cls.objects.filter(start_date__lte=d).order_by("-start_date").first()
        if last is None:
            return None
        n = d.year - last.start_date.year
        if _shift_years(last.start_date, n) > d:
            n -= 1
        start, end = _shift_years(last.start_date, n), _shift_years(last.end_date, n)
        # Not in the pattern (a holiday gap), or the admin already entered different dates.
        if not start <= d <= end or cls.objects.filter(start_date__lte=end, end_date__gte=start).exists():
            return None
        name = str(start.year) if start.year == end.year else f"{start.year}-{end.year % 100:02d}"
        year, created = cls.objects.get_or_create(name=name, defaults={"start_date": start, "end_date": end})
        return year if created or year.start_date <= d <= year.end_date else None

    @classmethod
    def current(cls):
        """The current year, moving on to the next one once it has ended."""
        today = timezone.localdate()
        flagged = cls.objects.filter(is_current=True).first()
        if flagged and flagged.end_date >= today:
            return flagged
        year = cls.covering(today)
        if year is None:
            return flagged
        year.is_current = True
        year.save()
        return year

    @classmethod
    def for_date(cls, d):
        # Only look ahead one year, so a mistyped date cannot create a year such as 2062-63.
        year = cls.covering(d) if d <= timezone.localdate() + timedelta(days=366) else None
        return year or cls.objects.filter(start_date__lte=d, end_date__gte=d).first() or cls.current()


def _shift_years(d, n):
    try:
        return d.replace(year=d.year + n)
    except ValueError:  # 29 February
        return date(d.year + n, 2, 28)


class Venue(models.Model):
    name = models.CharField(max_length=120, unique=True)
    capacity = models.PositiveIntegerField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return f"{self.name} ({self.capacity})" if self.capacity else self.name


class Club(models.Model):
    CATEGORY_CHOICES = [("technical", "Technical"), ("non_technical", "Non-technical")]
    # drawn in static/js/anim.js
    ANIMATION_CHOICES = [
        ("drone", "Drone"), ("robot", "Robot"), ("ai", "AI network"), ("code", "Code"), ("lock", "Lock"),
        ("iot", "Signal waves"), ("plant", "Plant"), ("mask", "Theatre mask"), ("dots", "Dot pattern"),
    ]
    ANIMATION_WORDS = {  # words in a club's name; a * matches any ending
        "drone": "drone* uav* aero*", "robot": "robo*", "lock": "cyber* security hack*", "ai": "ai ml aiml artificial",
        "iot": "iot", "code": "code* coding program*", "plant": "green* eco nature environment*", "mask": "drama* theatre* art arts",
    }

    name = models.CharField(max_length=150, unique=True)
    short_name = models.CharField(max_length=40, blank=True)
    report_code = models.CharField(
        "short form for reports", max_length=15, unique=True, null=True, blank=True,
        validators=[RegexValidator(r"^[A-Za-z0-9&-]+$", "Use only letters, numbers, & and -, without spaces.")],
        help_text="Used in the reference number of event reports, for example DRONE in Atria/DRONE/2026-27/001.",
    )
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES, default="technical")
    animation = models.CharField(
        max_length=10, choices=ANIMATION_CHOICES, blank=True,
        help_text="The small moving picture on the club's pages. Leave empty to choose it from the club's name.",
    )
    description = models.TextField(blank=True)
    email = models.EmailField(blank=True, help_text="Club's shared email (optional)")
    faculty_coordinators = models.ManyToManyField(
        settings.AUTH_USER_MODEL, blank=True, related_name="coordinated_clubs"
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("club_detail", args=[self.pk])

    def clean(self):
        self.report_code = (self.report_code or "").upper() or None

    @property
    def display_name(self):
        return self.short_name or self.name

    @property
    def animation_name(self):
        if self.animation:
            return self.animation
        words = re.findall(r"[a-z]+", f"{self.name} {self.short_name}".lower())
        for name, patterns in self.ANIMATION_WORDS.items():
            if any(fnmatchcase(word, pattern) for word in words for pattern in patterns.split()):
                return name
        return "dots"

    def office_bearers(self):
        return self.memberships.in_force().filter(role__in=Membership.BEARER_ROLES).select_related("user")

    def overdue_reports(self):
        return [e for e in self.events.filter(status=Event.Status.APPROVED) if e.report_overdue]

    def notify_emails(self):
        emails = {m.user.email for m in self.office_bearers() if m.user.email}
        emails |= {u.email for u in self.faculty_coordinators.all() if u.email}
        if self.email:
            emails.add(self.email)
        return sorted(emails)


class MembershipQuerySet(models.QuerySet):
    def in_force(self):
        """Active memberships that count today.

        Memberships last for their academic year, but a club's previous team carries
        on until office bearers for a newer year are entered, so that nobody is
        locked out on the first day of the year. Memberships without a year do
        not expire; those for a future year do not count yet.
        """
        qs = self.filter(is_active=True)
        current = AcademicYear.current()
        if current is None:
            return qs
        # Inactive bearers are included on purpose: removing this year's president
        # must not bring last year's back.
        latest_team = (
            Membership.objects.filter(
                club=OuterRef("club"), role__in=Membership.BEARER_ROLES,
                academic_year__start_date__lte=current.start_date,
            )
            .order_by("-academic_year__start_date")
            .values("academic_year__start_date")[:1]
        )
        return qs.annotate(team_since=Subquery(latest_team)).filter(
            Q(academic_year=None)
            | Q(academic_year__start_date__lte=current.start_date)
            & (Q(team_since=None) | Q(academic_year__start_date__gte=F("team_since")))
        )


class Membership(models.Model):
    class Role(models.TextChoices):
        PRESIDENT = "president", "President"
        VICE_PRESIDENT = "vice_president", "Vice President"
        SECRETARY = "secretary", "Secretary"
        TREASURER = "treasurer", "Treasurer"
        MEMBER = "member", "Member"

    BEARER_ROLES = [Role.PRESIDENT, Role.VICE_PRESIDENT, Role.SECRETARY, Role.TREASURER]

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="memberships")
    club = models.ForeignKey(Club, on_delete=models.CASCADE, related_name="memberships")
    role = models.CharField(max_length=20, choices=Role.choices, default=Role.MEMBER)
    academic_year = models.ForeignKey(AcademicYear, on_delete=models.SET_NULL, null=True, blank=True)
    is_active = models.BooleanField(default=True)
    joined_on = models.DateField(default=timezone.localdate)

    objects = MembershipQuerySet.as_manager()

    class Meta:
        ordering = ["club", "role", "user__first_name"]
        constraints = [
            models.UniqueConstraint(fields=["user", "club", "academic_year"], name="unique_membership_per_year")
        ]

    def __str__(self):
        return f"{self.user} - {self.get_role_display()} - {self.club}"

    @property
    def is_bearer(self):
        return self.role in self.BEARER_ROLES


def clubs_managed_by(user):
    """Clubs where the user may create proposals and upload reports.

    Management accounts are view-only, even if someone also gives them a role in a club."""
    if not user.is_authenticated or (is_viewer(user) and not is_office(user)):
        return Club.objects.none()
    mine = Membership.objects.in_force().filter(user=user, role__in=Membership.BEARER_ROLES)
    return Club.objects.filter(
        Q(pk__in=mine.values("club")) | Q(faculty_coordinators=user),
        is_active=True,
    ).distinct()


def clubs_of(user):
    """Every club the user belongs to in any role."""
    if not user.is_authenticated:
        return Club.objects.none()
    mine = Membership.objects.in_force().filter(user=user)
    return Club.objects.filter(Q(pk__in=mine.values("club")) | Q(faculty_coordinators=user)).distinct()


# ===================================================================== events
def upload_path(instance, filename, kind):
    event = instance if isinstance(instance, Event) else getattr(instance, "event", None) or instance.report.event
    ext = os.path.splitext(filename)[1].lower()[:10]
    year = event.academic_year.name if event.academic_year_id else "unassigned"
    club = (event.club.short_name or event.club.name).replace("/", "-").replace(" ", "_")
    return f"{year}/{club}/event-{event.pk or 'new'}/{kind}-{uuid.uuid4().hex[:10]}{ext}"


def poster_path(instance, filename):
    return upload_path(instance, filename, "poster")


def small_poster(name):
    """The name of the small copy that is saved beside every poster."""
    return name.removesuffix(".jpg") + "-small.jpg"


def link_host(url):
    """The site a link opens, without www."""
    try:
        return (urlsplit(url).hostname or "").removeprefix("www.")
    except ValueError:
        return ""


def validate_link(url):
    """Links that students see: a normal https address, with nothing in it that hides where it goes."""
    try:
        parts = urlsplit(url)
        odd = parts.scheme != "https" or parts.username is not None or parts.password is not None or parts.port not in (None, 443)
    except ValueError:
        odd = True
    if odd or not re.fullmatch(r"([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]", parts.hostname or ""):
        raise ValidationError("Use a normal link that starts with https://")


def validate_instagram(url):
    if link_host(url) not in ("instagram.com", "m.instagram.com"):
        raise ValidationError("Use a link from instagram.com.")


def proposal_attachment_path(instance, filename):
    return upload_path(instance, filename, "proposal")


def attendance_path(instance, filename):
    return upload_path(instance, filename, "attendance")


def bills_path(instance, filename):
    return upload_path(instance, filename, "bills")


def photo_path(instance, filename):
    return upload_path(instance, filename, "photo")


class EventQuerySet(models.QuerySet):
    def visible_to(self, user):
        if sees_everything(user):
            return self
        return self.filter(Q(club__in=clubs_of(user)) | Q(status__in=Event.PUBLIC_STATUSES)).distinct()

    def active_for_clash(self):
        return self.filter(status__in=[Event.Status.SUBMITTED, Event.Status.CHANGES_REQUESTED, Event.Status.APPROVED])


class Event(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        SUBMITTED = "submitted", "Awaiting approval"
        CHANGES_REQUESTED = "changes_requested", "Changes requested"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
        CANCELLED = "cancelled", "Cancelled"
        REPORT_SUBMITTED = "report_submitted", "Report under review"
        REPORT_RETURNED = "report_returned", "Report sent back"
        CLOSED = "closed", "Closed"

    class EventType(models.TextChoices):
        WORKSHOP = "workshop", "Workshop"
        TALK = "talk", "Talk / guest lecture"
        HACKATHON = "hackathon", "Hackathon"
        COMPETITION = "competition", "Competition / contest"
        BOOTCAMP = "bootcamp", "Bootcamp / training"
        EXHIBITION = "exhibition", "Exhibition / showcase"
        INDUSTRY = "industry", "Industry visit"
        EXTERNAL = "external", "Participation in external event"
        OUTREACH = "outreach", "Outreach / social"
        CULTURAL = "cultural", "Cultural"
        OTHER = "other", "Other"

    class Audience(models.TextChoices):
        INTERNAL = "internal", "Our students only"
        OPEN = "open", "Open to outside participants"
        OFF_CAMPUS = "off_campus", "Off-campus (club travels)"

    PUBLIC_STATUSES = [Status.APPROVED, Status.REPORT_SUBMITTED, Status.REPORT_RETURNED, Status.CLOSED]
    CLUB_EDITABLE = [Status.DRAFT, Status.CHANGES_REQUESTED]

    club = models.ForeignKey(Club, on_delete=models.PROTECT, related_name="events")
    academic_year = models.ForeignKey(AcademicYear, on_delete=models.PROTECT, null=True, blank=True, related_name="events")
    title = models.CharField(max_length=200)
    event_type = models.CharField(max_length=20, choices=EventType.choices, default=EventType.WORKSHOP)
    description = models.TextField(help_text="What will happen, why, and for whom (about 150 words). Students see this text without login once the event is approved.")
    start = models.DateTimeField("Starts")
    end = models.DateTimeField("Ends")
    venue = models.ForeignKey(Venue, on_delete=models.SET_NULL, null=True, blank=True, related_name="events")
    venue_other = models.CharField("Other venue", max_length=200, blank=True, help_text="Use when the venue is not in the list.")
    expected_participants = models.PositiveIntegerField(default=0)
    audience = models.CharField(max_length=20, choices=Audience.choices, default=Audience.INTERNAL)
    resource_person = models.CharField(max_length=250, blank=True, help_text="Name and organisation of the speaker or judge, if any.")
    estimated_budget = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    budget_source = models.CharField(max_length=150, blank=True, help_text="Club funds, sponsor, registration fee…")
    requirements = models.TextField(blank=True, help_text="Hall, projector, mic, permissions, transport…")
    attachment = models.FileField(upload_to=proposal_attachment_path, blank=True, help_text="Brochure, schedule or budget (optional). Not shown to students.")
    # shown to everyone, without login, once the event is approved (events/public.py)
    poster = models.ImageField(upload_to=poster_path, blank=True)
    registration_url = models.URLField("registration link", max_length=500, blank=True, validators=[validate_link])
    instagram_url = models.URLField("Instagram post", max_length=500, blank=True, validators=[validate_link, validate_instagram])

    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT, db_index=True)
    office_remarks = models.TextField(blank=True)
    checkin_open = models.BooleanField(default=False, editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    submitted_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = EventQuerySet.as_manager()

    class Meta:
        ordering = ["-start"]
        indexes = [models.Index(fields=["club", "status"]), models.Index(fields=["start"])]

    def __str__(self):
        return f"{self.title} ({self.club.display_name})"

    def get_absolute_url(self):
        return reverse("event_detail", args=[self.pk])

    # ---------------------------------------------------------- derived info
    @property
    def venue_label(self):
        if self.venue_id:
            return self.venue.name
        return self.venue_other or "Not specified"

    @property
    def has_ended(self):
        return self.end <= timezone.now()

    @property
    def report_due_at(self):
        return self.end + timedelta(days=RULES["REPORT_DUE_DAYS"])

    @property
    def awaiting_report(self):
        return self.status == self.Status.APPROVED and self.has_ended

    @property
    def report_overdue(self):
        return self.awaiting_report and timezone.now() > self.report_due_at

    @property
    def needs_club_action(self):
        return self.status in (self.Status.DRAFT, self.Status.CHANGES_REQUESTED, self.Status.REPORT_RETURNED) or self.awaiting_report

    @property
    def decision_overdue(self):
        return (
            self.status == self.Status.SUBMITTED
            and self.submitted_at
            and timezone.now() > self.submitted_at + timedelta(days=RULES["DECISION_DAYS"])
        )

    @property
    def status_tone(self):
        return {
            self.Status.DRAFT: "neutral",
            self.Status.SUBMITTED: "warn",
            self.Status.CHANGES_REQUESTED: "warn",
            self.Status.APPROVED: "ok",
            self.Status.REJECTED: "bad",
            self.Status.CANCELLED: "neutral",
            self.Status.REPORT_SUBMITTED: "info",
            self.Status.REPORT_RETURNED: "warn",
            self.Status.CLOSED: "done",
        }.get(self.status, "neutral")

    @property
    def display_status(self):
        if self.report_overdue:
            return "Report overdue"
        if self.awaiting_report:
            return "Report due"
        return self.get_status_display()

    @property
    def progress(self):
        """[(label, state)] for the five steps. The state is "done", "now", "alarm" (the club must act) or ""."""
        S = self.Status
        labels = ["Proposed", "Approved", "Held", "Report", "Closed"]
        if self.status == S.CLOSED:
            return [(label, "done") for label in labels]
        at = {S.DRAFT: 0, S.CHANGES_REQUESTED: 0, S.APPROVED: 3 if self.has_ended else 2, S.REPORT_SUBMITTED: 3, S.REPORT_RETURNED: 3}.get(self.status, 1)
        labels[at] = "Coming up" if at == 2 else self.display_status
        alarm = self.awaiting_report or self.status in (S.CHANGES_REQUESTED, S.REPORT_RETURNED, S.REJECTED, S.CANCELLED)
        now = "alarm" if alarm else "now"
        return [(label, "done" if i < at else now if i == at else "") for i, label in enumerate(labels)]

    def clashes(self):
        """Other active events overlapping in time at the same venue."""
        if not self.venue_id or not self.start or not self.end:
            return Event.objects.none()
        return (
            Event.objects.active_for_clash()
            .filter(venue_id=self.venue_id, start__lt=self.end, end__gt=self.start)
            .exclude(pk=self.pk)
            .select_related("club")
        )

    def same_day_events(self):
        if not self.start:
            return Event.objects.none()
        day = timezone.localtime(self.start).date()
        return (
            Event.objects.active_for_clash()
            .filter(start__date__lte=day, end__date__gte=day)
            .exclude(pk=self.pk)
            .select_related("club", "venue")
        )

    def set_academic_year(self):
        self.academic_year = AcademicYear.for_date(timezone.localtime(self.start).date())

    def save(self, *args, **kwargs):
        if not self.academic_year_id and self.start:
            self.set_academic_year()
        super().save(*args, **kwargs)


class EventReport(models.Model):
    event = models.OneToOneField(Event, on_delete=models.CASCADE, related_name="report")
    reference = models.CharField(max_length=80, unique=True, null=True, editable=False)  # given when first submitted
    reference_number = models.PositiveIntegerField(null=True, editable=False)
    held_on = models.DateField("Date held")
    faculty_coordinator = models.CharField(max_length=120, blank=True, help_text="Name of the faculty member who signs the report.")
    objectives = models.TextField(blank=True, help_text="Why the event was held: 2 to 4 points, one per line.")
    actual_participants = models.PositiveIntegerField()
    external_participants = models.PositiveIntegerField(default=0, help_text="Participants from outside the institution.")
    summary = models.TextField(help_text="150 to 300 words: opening, main sessions and closing.")
    results = models.JSONField(default=dict, blank=True, editable=False)  # section 5, see report_format.RESULT_FIELDS
    outcomes = models.TextField(help_text="What participants gained, and any follow-up.")
    feedback = models.TextField(blank=True, help_text="Summary of participant feedback.")
    improvements = models.TextField("Improvements for next time", blank=True)
    actual_expenditure = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    social_links = models.TextField(blank=True, help_text="Links to social media posts, one per line.")
    attendance_file = models.FileField(upload_to=attendance_path, help_text="Attendance sheet (PDF, Excel or image).")
    attendance_generated = models.BooleanField(default=False, editable=False)  # made from the QR check-in list
    bills_file = models.FileField(upload_to=bills_path, blank=True, help_text="Bills and receipts in one PDF (if money was spent).")
    submitted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    submitted_at = models.DateTimeField(null=True, blank=True)
    verified_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    verified_at = models.DateTimeField(null=True, blank=True)
    files_archived_at = models.DateTimeField("files archived", null=True, blank=True, editable=False)  # see archive.py
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Report: {self.event.title}"

    @property
    def social_link_list(self):
        return [line.strip() for line in self.social_links.splitlines() if line.strip()]


class ReportDesign(models.Model):
    """What the admin sets once for all printed reports. There is a single row."""

    logo = models.ImageField("college logo", upload_to="branding/", blank=True, help_text="PNG or JPG. Printed at the top of every event report.")
    reference_prefix = models.CharField(
        max_length=20, default="Atria", validators=[RegexValidator(r"^[A-Za-z0-9&-]+$", "Use only letters, numbers, & and -, without spaces.")],
        help_text="First part of the reference number, for example Atria in Atria/DRONE/2026-27/001. Existing numbers do not change.",
    )

    class Meta:
        verbose_name = verbose_name_plural = "report design"

    def __str__(self):
        return "Report design"

    @classmethod
    def load(cls):
        return cls.objects.first() or cls()


class ReportPhoto(models.Model):
    MAX_EDGE = 1600

    report = models.ForeignKey(EventReport, on_delete=models.CASCADE, related_name="photos")
    image = models.ImageField(upload_to=photo_path)
    caption = models.CharField(max_length=200, blank=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["uploaded_at"]

    @property
    def event(self):
        return self.report.event

    def save(self, *args, **kwargs):
        if self.image and not self.pk:
            self.image = compress_image(self.image, self.MAX_EDGE)
        super().save(*args, **kwargs)


def compress_image(uploaded, max_edge):
    """Shrink phone photos (often 5-10 MB) to ~300-600 KB JPEGs."""
    from PIL import Image, ImageOps

    try:
        uploaded.seek(0)
        img = Image.open(uploaded)
        img = ImageOps.exif_transpose(img)
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        img.thumbnail((max_edge, max_edge))
        buf = BytesIO()
        img.save(buf, format="JPEG", quality=82, optimize=True)
        name = os.path.splitext(os.path.basename(uploaded.name))[0] + ".jpg"
        return ContentFile(buf.getvalue(), name=name)
    except Exception:
        uploaded.seek(0)
        return uploaded


# ===================================================================== QR check-in
class Department(models.Model):
    """Choices on the check-in form. Edit the list in Admin."""

    name = models.CharField(max_length=80, unique=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Attendee(models.Model):
    """A person who attended an event. They have no account in the portal."""

    class Kind(models.TextChoices):
        STUDENT = "student", "Student of our college"
        VISITOR = "visitor", "Student of another college"
        GUEST = "guest", "Guest"

    class Year(models.TextChoices):
        FIRST = "1", "1st year"
        SECOND = "2", "2nd year"
        THIRD = "3", "3rd year"
        FOURTH = "4", "4th year"
        OTHER = "pg", "Postgraduate / other"

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="attendees")
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.STUDENT)
    name = models.CharField("Full name", max_length=120)
    roll = models.CharField("USN", max_length=40, blank=True)
    department = models.CharField(max_length=80, blank=True)  # text, so renaming a department keeps old lists
    year = models.CharField(max_length=2, choices=Year.choices, blank=True)
    college = models.CharField("College name", max_length=150, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField("Phone number", max_length=20, blank=True)
    identity = models.CharField(max_length=200, editable=False)
    added_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, editable=False, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]
        constraints = [models.UniqueConstraint(fields=["event", "identity"], name="one_checkin_per_person")]

    def __str__(self):
        return self.name

    @property
    def short_kind(self):
        return {"visitor": "Visitor", "guest": "Guest"}.get(self.kind, "")

    def save(self, *args, **kwargs):
        def key(text):
            return re.sub(r"\W", "", text.casefold())

        # What makes a person unique at one event. "R.V. College" equals "RV college".
        self.identity = {
            self.Kind.STUDENT: f"s:{self.roll}",
            self.Kind.VISITOR: f"v:{key(self.college)}:{self.roll}",
        }.get(self.kind, f"g:{key(self.name)[:90]}:{key(self.college)[:90]}")[:200]
        super().save(*args, **kwargs)


# ===================================================================== login protection
class LoginFailure(models.Model):
    """Recent wrong passwords (see events/login.py). Old rows are removed automatically."""

    username = models.CharField(max_length=150)
    ip = models.CharField(max_length=45, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        indexes = [models.Index(fields=["username", "ip"])]


class TemporaryPassword(models.Model):
    """Marks a user whose password was reset and who must now choose a new one."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)


# ===================================================================== audit trail
class ActivityLog(models.Model):
    """Permanent record of every action. Never edited or deleted by the app."""

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="activity")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    action = models.CharField(max_length=60)
    from_status = models.CharField(max_length=20, blank=True)
    to_status = models.CharField(max_length=20, blank=True)
    comment = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M} {self.actor} {self.action}"

    @property
    def to_status_label(self):
        return dict(Event.Status.choices).get(self.to_status, self.to_status)
