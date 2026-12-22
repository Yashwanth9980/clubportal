"""Pages for QR check-in: the public form, the big-screen code and the club's list."""
import re

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from . import attendance, workflow
from .models import Attendee, Department, Event

Kind = Attendee.Kind
SALT = "events.checkin.form"
FORM_MINUTES = 15  # time to fill in the form after scanning


# ===================================================================== form
class AttendeeForm(forms.ModelForm):
    department = forms.ChoiceField(required=False)

    class Meta:
        model = Attendee
        fields = ["kind", "name", "roll", "department", "year", "college", "email", "phone"]
        widgets = {
            "kind": forms.RadioSelect,
            "name": forms.TextInput(attrs={"autocomplete": "name"}),
            "roll": forms.TextInput(attrs={"autocapitalize": "characters", "autocomplete": "off", "spellcheck": "false"}),
            "college": forms.TextInput(attrs={"list": "colleges", "autocomplete": "organization"}),
            "email": forms.EmailInput(attrs={"autocomplete": "email"}),
            "phone": forms.TextInput(attrs={"type": "tel", "inputmode": "tel", "autocomplete": "tel"}),
        }

    def __init__(self, *args, event, by_hand=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.event = event
        self.by_hand = by_hand
        self.outsiders = by_hand or event.audience == Event.Audience.OPEN
        self.fields["kind"].choices = Kind.choices if self.outsiders else [(Kind.STUDENT.value, Kind.STUDENT.label)]
        self.fields["kind"].initial = Kind.STUDENT
        names = Department.objects.filter(is_active=True).values_list("name", flat=True)
        self.fields["department"].choices = [("", "Choose…")] + [(n, n) for n in names]
        self.fields["year"].choices = [("", "Choose…")] + list(Attendee.Year.choices)
        for name in ("roll", "college", "email", "phone"):
            self.fields[name].required = False  # depends on the kind, see clean()
        for name, field in self.fields.items():
            field.star = not (by_hand and name in ("email", "phone"))  # needed whenever it is shown

    def clean_name(self):
        return " ".join(self.cleaned_data["name"].split())

    def clean_college(self):
        return " ".join(self.cleaned_data["college"].split())

    def clean_roll(self):
        roll = re.sub(r"[\s\-_/.]", "", self.cleaned_data["roll"]).upper()
        if roll and not re.fullmatch(r"[A-Z0-9]{1,20}", roll):
            raise forms.ValidationError("Use only letters and numbers.")
        if roll and self.cleaned_data.get("kind") == Kind.STUDENT and len(roll) < 5:
            raise forms.ValidationError("Enter your full USN.")
        return roll

    def clean_phone(self):
        phone = re.sub(r"[\s\-().]", "", self.cleaned_data["phone"])
        phone = re.sub(r"^(\+91|0)(?=\d{10}$)", "", phone)
        if phone and not re.fullmatch(r"\+?\d{10,15}", phone):
            raise forms.ValidationError("Enter a 10-digit mobile number.")
        return phone

    def clean(self):
        data = super().clean()
        kind = data.get("kind")
        needed = {
            Kind.STUDENT: {"roll": "Enter your USN.", "department": "Choose your department.", "year": "Choose your year."},
            Kind.VISITOR: {"college": "Enter your college.", "roll": "Enter your roll number or USN."},
            Kind.GUEST: {"college": "Enter your organisation."},
        }.get(kind, {})
        if not self.by_hand:  # someone without a phone may not have these at hand
            needed["email"] = "Enter your email address."
            if kind != Kind.STUDENT:
                needed["phone"] = "Enter your phone number."
        for name, message in needed.items():
            if not data.get(name) and name not in self.errors:
                self.add_error(name, message)
        # Do not keep answers to questions that were hidden for this kind of person.
        for name in {Kind.STUDENT: ["college", "phone"], Kind.VISITOR: ["department", "year"],
                     Kind.GUEST: ["department", "year", "roll"]}.get(kind, []):
            data[name] = ""
        return data

    def save_once(self):
        """Save, or return False if this person is already on the list."""
        try:
            with transaction.atomic():
                self.save()
            return True
        except IntegrityError:
            return False


# ===================================================================== public form
def _cookie(event):
    return f"checkin_{event.pk}"


def _already(request, event):
    """The person this phone already checked in, if they are still on the list."""
    try:
        pk = signing.loads(request.COOKIES.get(_cookie(event), ""), salt=SALT, max_age=7 * 86400)
    except signing.BadSignature:
        return None
    return event.attendees.filter(pk=pk).first()


@never_cache
def checkin_form(request, pk, code):
    event = Event.objects.select_related("club").filter(pk=pk).first()

    def page(status=200, **ctx):
        return render(request, "events/checkin_form.html", {"event": event, **ctx}, status=status)

    # One answer for "no such event" and "not open", so that nobody can look up unapproved events.
    if event is None or not attendance.is_open(event):
        event = None
        return page(404, problem="Check-in is not open. Ask the organisers to start it, then scan the code again.")
    if done := _already(request, event):
        return page(done=done)

    if request.method == "POST":
        try:  # proof that this phone scanned a valid code a few minutes ago
            fresh = signing.loads(request.POST.get("scan", ""), salt=SALT, max_age=FORM_MINUTES * 60) == event.pk
        except signing.BadSignature:
            fresh = False
    else:
        fresh = attendance.code_is_valid(event, code)
    if not fresh:
        return page(403, problem="This code has expired. Scan the code on the screen at the venue again.")
    if event.attendees.count() >= attendance.MAX_ATTENDEES:
        return page(403, problem="The list is full. Please tell the organisers.")

    form = AttendeeForm(request.POST or None, event=event)
    if request.method == "POST" and form.is_valid():
        if form.save_once():
            response = page(done=form.instance)
            response.set_cookie(
                _cookie(event), signing.dumps(form.instance.pk, salt=SALT), max_age=7 * 86400, path=f"/c/{event.pk}/",
                httponly=True, samesite="Lax", secure=settings.SESSION_COOKIE_SECURE,
            )
            return response
        form.add_error(None, "You are already on the list. If you did not check in yourself, tell the organisers.")
    scan = request.POST.get("scan") if request.method == "POST" else signing.dumps(event.pk, salt=SALT)
    return page(form=form, scan=scan, colleges=_colleges(event) if form.outsiders else [])


def _colleges(event):
    return event.attendees.filter(kind=Kind.VISITOR).values_list("college", flat=True).distinct().order_by("college")[:50]


# ===================================================================== club pages
def _event(request, pk, allowed=attendance.can_run):
    event = get_object_or_404(Event.objects.select_related("club"), pk=pk)
    if not allowed(request.user, event):
        raise PermissionDenied
    return event


@login_required
@never_cache
def checkin(request, pk):
    """The list of attendees, with start / stop and corrections."""
    event = _event(request, pk, attendance.can_see_list)
    manage = attendance.can_run(request.user, event)
    correct = manage and attendance.can_correct(event)
    form = AttendeeForm(request.POST or None, event=event, by_hand=True) if correct else None
    if request.method == "POST":
        if not correct:
            raise PermissionDenied
        form.instance.added_by = request.user
        if form.is_valid():
            if form.save_once():
                # No names in the history: everyone who can see the event can read it.
                workflow.log_activity(event, request.user, "Added an attendee by hand")
                messages.success(request, f"{form.instance.name} added.")
                return redirect("checkin", pk=event.pk)
            form.add_error(None, "This person is already on the list.")
    return render(request, "events/checkin.html", {
        "event": event, "attendees": event.attendees.all(), "counts": attendance.counts(event), "form": form,
        "manage": manage, "is_open": attendance.is_open(event), "can_open": attendance.can_open(event),
        "opens_at": event.start - attendance.MARGIN, "colleges": _colleges(event),
    })


@login_required
@require_POST
def checkin_switch(request, pk):
    event = _event(request, pk)
    start = request.POST.get("open") == "1"
    if start and not attendance.can_open(event):
        messages.error(request, "Check-in can run only for approved events, from 3 hours before the start until 3 hours after the end.")
        return redirect("checkin", pk=event.pk)
    if event.checkin_open != start:
        Event.objects.filter(pk=event.pk).update(checkin_open=start)
        workflow.log_activity(event, request.user, "Started check-in" if start else "Stopped check-in")
    if start:
        return redirect("checkin_screen", pk=event.pk)
    messages.success(request, "Check-in stopped. The list will be attached to the event report as the attendance sheet.")
    return redirect("checkin", pk=event.pk)


@login_required
@require_POST
def attendee_remove(request, pk, attendee_pk):
    event = _event(request, pk)
    if not attendance.can_correct(event):
        raise PermissionDenied
    get_object_or_404(event.attendees, pk=attendee_pk).delete()
    if hasattr(event, "report"):
        attendance.sync_report(event.report)
    workflow.log_activity(event, request.user, "Removed an attendee")
    messages.success(request, "Removed from the list.")
    return redirect("checkin", pk=event.pk)


@login_required
@never_cache
def checkin_screen(request, pk):
    """Full-screen code for the projector. Shows no names."""
    event = _event(request, pk)
    if not attendance.is_open(event):
        return redirect("checkin", pk=event.pk)
    return render(request, "events/checkin_screen.html", {"event": event})


@login_required
@never_cache
def checkin_status(request, pk):
    """Current QR code and count, fetched regularly by the screen."""
    import segno  # here, so that a missing package cannot stop the rest of the portal

    event = _event(request, pk)
    data = {"open": attendance.is_open(event), "count": event.attendees.count()}
    if data["open"]:
        url = request.build_absolute_uri(reverse("checkin_form", args=[event.pk, attendance.current_code(event)]))
        data["svg"] = segno.make(url, error="m").svg_inline(scale=10, border=3, light="#fff", omitsize=True)
    return JsonResponse(data)


@login_required
@never_cache
def attendees_csv(request, pk):
    event = _event(request, pk)
    resp = HttpResponse(attendance.sheet(event, contacts=True), content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="attendees-event-{event.pk}.csv"'
    return resp
