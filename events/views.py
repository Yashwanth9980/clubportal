import calendar
import csv
import mimetypes
from datetime import date, timedelta
from pathlib import Path, PurePath

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.files.base import ContentFile
from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.utils import timezone
from django.views.decorators.cache import cache_control, never_cache
from django.views.decorators.http import require_POST

from . import analytics, attendance, report_format, workflow
from .attendance import csv_safe
from .forms import CommentForm, EventFilterForm, EventForm, PhotoUploadForm, ReportForm
from .models import (
    AcademicYear, ActivityLog, Club, Event, EventReport, Membership, ReportDesign, ReportPhoto,
    clubs_managed_by, clubs_of, is_office, is_viewer, sees_everything,
)
from .passwords import reset_password, resettable_users

RULES = settings.PORTAL
S = Event.Status


# ===================================================================== helpers
def _event_for(user, pk):
    event = get_object_or_404(Event.objects.select_related("club", "venue", "academic_year"), pk=pk)
    if not Event.objects.visible_to(user).filter(pk=pk).exists():
        raise Http404
    if event.status == S.DRAFT and not (workflow.can_manage(user, event) or is_office(user)):
        raise Http404
    return event


def _club_stats(year=None):
    qs = Club.objects.filter(is_active=True)
    f = Q(events__academic_year=year) if year else Q()
    return qs.annotate(
        n_proposed=Count("events", filter=f & ~Q(events__status__in=[S.DRAFT]), distinct=True),
        n_approved=Count("events", filter=f & Q(events__status__in=Event.PUBLIC_STATUSES), distinct=True),
        n_closed=Count("events", filter=f & Q(events__status=S.CLOSED), distinct=True),
        n_participants=Sum("events__report__actual_participants", filter=f & Q(events__status=S.CLOSED)),
    ).order_by("-n_approved", "name")


# ===================================================================== dashboard
@login_required
def dashboard(request):
    user = request.user
    now = timezone.now()
    year = AcademicYear.current()
    upcoming = (
        Event.objects.filter(status=S.APPROVED, start__gte=now, start__lte=now + timedelta(days=30))
        .select_related("club", "venue").order_by("start")[:8]
    )
    ctx = {"upcoming": upcoming, "year": year, "is_office": is_office(user), "is_viewer": is_viewer(user)}

    if sees_everything(user):
        pending = Event.objects.filter(status=S.SUBMITTED).select_related("club", "venue").order_by("submitted_at")
        to_verify = Event.objects.filter(status=S.REPORT_SUBMITTED).select_related("club").order_by("updated_at")
        awaiting = Event.objects.filter(status=S.APPROVED, end__lte=now).select_related("club").order_by("end")
        overdue = [e for e in awaiting if e.report_overdue]
        ctx.update(
            pending=pending,
            to_verify=to_verify,
            overdue=overdue,
            stats={
                "pending": pending.count(),
                "to_verify": to_verify.count(),
                "overdue": len(overdue),
                "upcoming": Event.objects.filter(status=S.APPROVED, start__gte=now).count(),
            },
            club_stats=_club_stats(year),
        )

    managed = clubs_managed_by(user)
    coming = Event.objects.filter(status=S.APPROVED, end__gte=now).select_related("club", "venue").order_by("start")
    ours = coming.filter(club__in=managed).first() if not sees_everything(user) else None
    ctx.update(now=now, next_event=ours or coming.first(), next_is_ours=bool(ours))
    if managed.exists():
        club_events = Event.objects.filter(club__in=managed).select_related("club", "venue")
        todo = [e for e in club_events.exclude(status__in=[S.CLOSED, S.REJECTED, S.CANCELLED]) if e.needs_club_action]
        todo.sort(key=lambda e: (not e.report_overdue, e.start))
        ctx.update(
            managed=managed,
            todo=todo,
            todo_list=todo if "stats" in ctx else todo[1:],  # without the numbers of the office, the first has its own tile
            club_totals={
                "events": club_events.filter(academic_year=year, status__in=Event.PUBLIC_STATUSES).count(),
                "participants": club_events.filter(academic_year=year, status=S.CLOSED).aggregate(n=Sum("report__actual_participants"))["n"] or 0,
            },
            in_review=club_events.filter(status__in=[S.SUBMITTED, S.REPORT_SUBMITTED]).order_by("start"),
            blocked=[c for c in managed if RULES["BLOCK_ON_OVERDUE_REPORT"] and c.overdue_reports()],
            recent=club_events.order_by("-updated_at")[:6],
        )
    ctx["member_clubs"] = clubs_of(user)
    if not sees_everything(user):  # a club always sees its own animation: on the event tile, or beside the greeting
        ctx["own_club"] = managed.first() or ctx["member_clubs"].first()
    ctx["tile_club"] = ctx["next_event"].club if ctx["next_event"] else ctx.get("own_club")
    return render(request, "events/dashboard.html", ctx)


# ===================================================================== event list + export
@login_required
def event_list(request):
    user = request.user
    years = AcademicYear.objects.all()
    form = EventFilterForm(request.GET or None, years=years)
    qs = Event.objects.visible_to(user).select_related("club", "venue", "academic_year")
    if not (sees_everything(user)):
        qs = qs.exclude(Q(status=S.DRAFT) & ~Q(club__in=clubs_managed_by(user)))
    if form.is_valid():
        d = form.cleaned_data
        if d.get("q"):
            person = Q(resource_person__icontains=d["q"])
            if not sees_everything(user):  # other clubs do not see it, so they cannot search for it either
                person &= Q(club__in=clubs_of(user))
            qs = qs.filter(Q(title__icontains=d["q"]) | Q(description__icontains=d["q"]) | person)
        if d.get("club"):
            qs = qs.filter(club=d["club"])
        if d.get("year"):
            qs = qs.filter(academic_year_id=d["year"])
        if d.get("status") == "report_due":
            qs = qs.filter(status=S.APPROVED, end__lte=timezone.now())
        elif d.get("status"):
            qs = qs.filter(status=d["status"])

    if request.GET.get("export") == "csv":
        if not sees_everything(user):
            raise PermissionDenied
        return _events_csv(qs)

    page = Paginator(qs.order_by("-start"), 25).get_page(request.GET.get("page"))
    params = request.GET.copy()
    params.pop("page", None)
    return render(request, "events/event_list.html", {"form": form, "page": page, "params": params.urlencode()})


def _events_csv(qs):
    resp = HttpResponse(content_type="text/csv")
    resp["Content-Disposition"] = f'attachment; filename="club-events-{timezone.localdate():%Y%m%d}.csv"'
    w = csv.writer(resp)
    w.writerow([
        "ID", "Academic year", "Club", "Title", "Type", "Start", "End", "Venue", "Audience", "Resource person",
        "Status", "Expected participants", "Actual participants", "External participants",
        "Estimated budget", "Actual expenditure", "Report submitted", "Report verified",
    ])
    for e in qs.select_related("report").order_by("start"):
        r = getattr(e, "report", None)
        w.writerow([csv_safe(v) for v in (
            e.pk, str(e.academic_year or ""), e.club.name, e.title, e.get_event_type_display(),
            timezone.localtime(e.start).strftime("%Y-%m-%d %H:%M"), timezone.localtime(e.end).strftime("%Y-%m-%d %H:%M"),
            e.venue_label, e.get_audience_display(), e.resource_person, e.display_status, e.expected_participants,
            r.actual_participants if r else "", r.external_participants if r else "", e.estimated_budget,
            r.actual_expenditure if r else "",
            timezone.localtime(r.submitted_at).strftime("%Y-%m-%d") if r and r.submitted_at else "",
            timezone.localtime(r.verified_at).strftime("%Y-%m-%d") if r and r.verified_at else "",
        )])
    return resp


# ===================================================================== create / edit proposal
@login_required
def event_create(request):
    clubs = clubs_managed_by(request.user)
    if not clubs.exists():
        messages.error(request, "Only club office bearers and faculty coordinators can create proposals.")
        return redirect("dashboard")
    form = EventForm(request.POST or None, request.FILES or None, clubs=clubs)
    if request.method == "POST" and form.is_valid():
        attachment = form.cleaned_data.pop("attachment", None)
        event = form.save(commit=False)
        event.attachment = None
        event.created_by = request.user
        event.save()
        if attachment:
            event.attachment = attachment
            event.save(update_fields=["attachment"])
        workflow.log_activity(event, request.user, "Created draft")
        if "submit" in request.POST:
            return _submit_now(request, event)
        messages.success(request, "Draft saved. Submit it when ready.")
        return redirect(event)
    return render(request, "events/event_form.html", {"form": form, "creating": True, "rules": RULES})


@login_required
def event_edit(request, pk):
    event = _event_for(request.user, pk)
    if not workflow.can_edit_proposal(request.user, event):
        messages.error(request, "This proposal can no longer be edited.")
        return redirect(event)
    form = EventForm(request.POST or None, request.FILES or None, instance=event, clubs=clubs_managed_by(request.user))
    if request.method == "POST" and form.is_valid():
        if "start" in form.changed_data:
            form.instance.set_academic_year()
        event = form.save()
        workflow.log_activity(event, request.user, "Edited proposal")
        if "submit" in request.POST:
            return _submit_now(request, event)
        messages.success(request, "Changes saved.")
        return redirect(event)
    return render(request, "events/event_form.html", {"form": form, "event": event, "rules": RULES})


def _submit_now(request, event):
    try:
        workflow.perform(request.user, event, "submit")
        messages.success(request, f"Submitted to the {RULES['OFFICE_NAME']} for approval.")
    except workflow.WorkflowError as exc:
        messages.error(request, f"Saved as draft, but not submitted: {exc}")
    return redirect(event)


# ===================================================================== detail + actions
@login_required
def event_detail(request, pk):
    user = request.user
    event = _event_for(user, pk)
    report = getattr(event, "report", None)
    office = is_office(user)
    ctx = {
        "event": event,
        "report": report,
        "photos": report.photos.all() if report else [],
        "actions": (actions := workflow.available_actions(user, event)),
        "comment_needed": ", ".join(a.label for a in actions if a.needs_comment),
        "can_edit": workflow.can_edit_proposal(user, event),
        "can_edit_report": workflow.can_edit_report(user, event),
        "can_edit_page": workflow.can_edit_page(user, event),
        "is_public": event.status in Event.PUBLIC_STATUSES,
        "can_see_private": _can_see_private(user, event),
        "results": report_format.results(report) if report else [],
        "activity": event.activity.select_related("actor"),  # shown with can_see_private, like the report and the money
        "comment_form": CommentForm(),
        "is_office": office,
    }
    if attendance.can_see_list(user, event) and event.status in Event.PUBLIC_STATUSES:
        ctx["attendee_count"] = event.attendees.count()
        ctx["checkin_open"] = attendance.is_open(event)
        ctx["show_checkin"] = ctx["attendee_count"] or (event.status == S.APPROVED and attendance.can_run(user, event))
    if office or workflow.can_manage(user, event):
        ctx["clashes"] = event.clashes()
        ctx["same_day"] = event.same_day_events()[:8]
        if event.status in Event.CLUB_EDITABLE:
            ctx["submit_problems"] = workflow.submission_problems(event)
        if event.awaiting_report or event.status == S.REPORT_RETURNED:
            ctx["report_problems"] = workflow.report_problems(event)
    return render(request, "events/event_detail.html", ctx)


@login_required
@require_POST
def event_action(request, pk, action):
    event = _event_for(request.user, pk)
    form = CommentForm(request.POST)
    comment = form.cleaned_data["comment"] if form.is_valid() else ""
    try:
        workflow.perform(request.user, event, action, comment)
        messages.success(request, f"Done: {workflow.ACTIONS[action].label}.")
    except workflow.WorkflowError as exc:
        messages.error(request, str(exc))
    return redirect(event)


# ===================================================================== report
@login_required
def report_edit(request, pk):
    event = _event_for(request.user, pk)
    if not workflow.can_edit_report(request.user, event):
        messages.error(request, "The report can be filled only after the approved event has ended.")
        return redirect(event)
    report = getattr(event, "report", None)
    initial = {} if report else {"held_on": timezone.localtime(event.start).date(), "actual_participants": event.expected_participants,
                                     "faculty_coordinator": _faculty_coordinator(event.club)}
    old_reference = report.reference if report else None
    checked_in = attendance.counts(event)
    if checked_in["total"] and not report:
        initial.update(actual_participants=checked_in["total"], external_participants=checked_in["outside"])
    form = ReportForm(request.POST or None, request.FILES or None, instance=report, initial=initial, event=event)
    if checked_in["total"]:
        form.fields["attendance_file"].required = False  # made from the check-in list
    photo_form = PhotoUploadForm(request.POST or None, request.FILES or None)
    max_photos = RULES["MAX_REPORT_PHOTOS"]
    if request.method == "POST" and form.is_valid() and photo_form.is_valid():
        existing = report.photos.count() if report else 0
        new_photos = photo_form.cleaned_data["photos"]
        if existing + len(new_photos) > max_photos:
            photo_form.add_error("photos", f"A report can have at most {max_photos} photos (it has {existing}).")
        else:
            report = form.save(commit=False)
            report.event = event
            if "attendance_file" in form.changed_data:
                report.attendance_generated = False
            report.save()
            attendance.sync_report(report)
            for photo in report.photos.all():
                caption = request.POST.get(f"caption_{photo.pk}")
                if caption is not None and caption.strip()[:200] != photo.caption:
                    photo.caption = caption.strip()[:200]
                    photo.save(update_fields=["caption"])
            for f in new_photos:
                ReportPhoto.objects.create(report=report, image=f)
            workflow.log_activity(event, request.user, "Saved report", f"{len(new_photos)} photo(s) added" if new_photos else "")
            if old_reference and report.reference != old_reference:
                workflow.log_activity(event, request.user, "Changed reference", f"{old_reference} → {report.reference}")
            if "submit" in request.POST:
                try:
                    workflow.perform(request.user, event, "submit_report")
                    messages.success(request, f"Report submitted to the {RULES['OFFICE_NAME']}.")
                    return redirect(event)
                except workflow.WorkflowError as exc:
                    messages.error(request, f"Report saved, but not submitted: {exc}")
                    return redirect("report_edit", pk=event.pk)
            messages.success(request, "Report saved.")
            return redirect("report_edit", pk=event.pk)
    return render(request, "events/report_form.html", {
        "event": event, "form": form, "photo_form": photo_form, "report": report,
        "photos": report.photos.all() if report else [], "rules": RULES, "checked_in": checked_in,
    })


def _faculty_coordinator(club):
    """The name used in the club's last report, or its coordinator in the portal."""
    last = EventReport.objects.filter(event__club=club).exclude(faculty_coordinator="").order_by("-pk").first()
    if last:
        return last.faculty_coordinator
    user = club.faculty_coordinators.first()
    return user.get_full_name() if user else ""


def _can_see_private(user, event):
    return sees_everything(user) or clubs_of(user).filter(pk=event.club_id).exists()


@login_required
@never_cache
def report_pdf(request, pk):
    event = _event_for(request.user, pk)
    if not _can_see_private(request.user, event):
        raise PermissionDenied
    report = get_object_or_404(EventReport.objects.select_related("event__club", "event__venue"), event=event)
    name = (report.reference or f"draft-report-{event.pk}").replace("/", "-")
    resp = HttpResponse(report_format.build_pdf(report), content_type="application/pdf")
    disposition = "attachment" if "download" in request.GET else "inline"
    resp["Content-Disposition"] = f'{disposition}; filename="{name}.pdf"'
    return resp


@login_required
@require_POST
def photo_delete(request, pk):
    photo = get_object_or_404(ReportPhoto.objects.select_related("report__event"), pk=pk)
    event = photo.report.event
    if not workflow.can_edit_report(request.user, event):
        raise PermissionDenied
    photo.image.delete(save=False)
    photo.delete()
    workflow.log_activity(event, request.user, "Removed a photo")
    messages.success(request, "Photo removed.")
    return redirect("report_edit", pk=event.pk)


# ===================================================================== calendar
@login_required
def calendar_view(request):
    today = timezone.localdate()
    try:
        y, m = (int(x) for x in request.GET.get("m", "").split("-"))
        first = date(y, m, 1)
    except (ValueError, TypeError):
        first = today.replace(day=1)
    cal = calendar.Calendar(firstweekday=0)
    weeks = cal.monthdatescalendar(first.year, first.month)
    start, end = weeks[0][0], weeks[-1][-1]
    statuses = list(Event.PUBLIC_STATUSES)
    if is_office(request.user):
        statuses.append(S.SUBMITTED)
    qs = (
        Event.objects.filter(status__in=statuses, start__date__lte=end, end__date__gte=start)
        .select_related("club", "venue").order_by("start")
    )
    by_day = {}
    for e in qs:
        d0 = max(timezone.localtime(e.start).date(), start)
        d1 = min(timezone.localtime(e.end).date(), end)
        while d0 <= d1:
            by_day.setdefault(d0, []).append(e)
            d0 += timedelta(days=1)
    grid = [[{"date": d, "in_month": d.month == first.month, "today": d == today, "events": by_day.get(d, [])} for d in w] for w in weeks]
    prev_m = (first - timedelta(days=1)).replace(day=1)
    next_m = (first + timedelta(days=32)).replace(day=1)
    return render(request, "events/calendar.html", {
        "grid": grid, "month": first, "prev": prev_m, "next": next_m,
        "weekdays": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
        "month_events": qs.filter(start__date__gte=first, start__date__lt=next_m),
    })


# ===================================================================== clubs
@login_required
def club_list(request):
    year = AcademicYear.current()
    return render(request, "events/club_list.html", {"clubs": _club_stats(year), "year": year})


@login_required
def club_detail(request, pk):
    club = get_object_or_404(Club, pk=pk)
    events = Event.objects.visible_to(request.user).filter(club=club).select_related("venue")
    if not (sees_everything(request.user) or clubs_managed_by(request.user).filter(pk=club.pk).exists()):
        events = events.exclude(status=S.DRAFT)
    return render(request, "events/club_detail.html", {
        "club": club,
        "bearers": club.office_bearers(),
        "coordinators": club.faculty_coordinators.all(),
        "member_count": club.memberships.in_force().count(),
        "events": events.order_by("-start")[:50],
        "overdue": club.overdue_reports() if sees_everything(request.user) or clubs_of(request.user).filter(pk=club.pk).exists() else [],
    })


# ===================================================================== password resets by the office
@login_required
def people(request):
    if not is_office(request.user):
        raise PermissionDenied
    q = request.GET.get("q", "").strip()
    found, limit = [], 25
    if q:
        users = resettable_users(request.user)
        for word in q.split():
            users = users.filter(
                Q(username__icontains=word) | Q(first_name__icontains=word) | Q(last_name__icontains=word) | Q(email__icontains=word)
            )
        found = list(users.order_by("first_name", "last_name", "username")[:limit + 1])
    return render(request, "events/people.html", {"q": q, "people": found[:limit], "more": len(found) > limit})


@login_required
@require_POST
@never_cache
def person_reset(request, pk):
    if not is_office(request.user):
        raise PermissionDenied
    person = get_object_or_404(resettable_users(request.user), pk=pk)
    # Shown directly instead of redirecting, so the password is never stored anywhere.
    return render(request, "events/people.html", {"person": person, "password": reset_password(request.user, person)})


# ===================================================================== annual report (printable)
@login_required
def annual_report(request):
    if not sees_everything(request.user):
        raise PermissionDenied
    years = AcademicYear.objects.all()
    year = years.filter(pk=request.GET.get("year")).first() if request.GET.get("year") else AcademicYear.current()
    events = Event.objects.filter(status=S.CLOSED).select_related("club", "report", "venue")
    if year:
        events = events.filter(academic_year=year)
    totals = events.aggregate(
        participants=Sum("report__actual_participants"),
        external=Sum("report__external_participants"),
        spent=Sum("report__actual_expenditure"),
    )
    return render(request, "events/annual_report.html", {
        "years": years, "year": year, "events": events.order_by("club__name", "start"),
        "club_stats": _club_stats(year), "totals": totals, "logo": ReportDesign.load().logo, "is_office": is_office(request.user), "generated": timezone.localtime(),
    })


@login_required
@never_cache
def analytics_page(request):
    """Figures for the office, management or one club. ?download=pdf or csv gives the same as a file."""
    view = analytics.view_for(request.user)
    if view is None:
        raise PermissionDenied
    years = AcademicYear.objects.all()
    chosen = request.GET.get("year", "")
    year = (years.filter(pk=chosen).first() if chosen.isdigit() else None) or AcademicYear.current()
    clubs, club = [], None
    if view == analytics.CLUB:
        clubs = list(clubs_managed_by(request.user))
        club = next((c for c in clubs if str(c.pk) == request.GET.get("club")), clubs[0])
    data = analytics.build(view, year, club)
    download = request.GET.get("download")
    if download in ("pdf", "csv"):
        body = analytics.as_pdf(data) if download == "pdf" else analytics.as_csv(data)
        resp = HttpResponse(body, content_type="application/pdf" if download == "pdf" else "text/csv; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="analytics-{view}-{year or "all"}.{download}"'
        return resp
    return render(request, "events/analytics.html", {"data": data, "years": years, "year": year, "clubs": clubs, "club": club})


# ===================================================================== protected files
@login_required
def protected_file(request, path):
    """Serve an uploaded file only to people allowed to see it."""
    user = request.user
    owner, private = None, False
    if (e := Event.objects.filter(attachment=path).first()):
        owner, private = e, True
    elif (r := EventReport.objects.filter(Q(attendance_file=path) | Q(bills_file=path)).select_related("event").first()):
        owner, private = r.event, True
    elif (p := ReportPhoto.objects.filter(image=path).select_related("report__event").first()):
        owner = p.report.event
    elif (e := Event.objects.filter(poster=path).first()):
        owner = e
    if owner is not None:
        _event_for(user, owner.pk)
        if private and not _can_see_private(user, owner):
            raise PermissionDenied
    elif not ReportDesign.objects.filter(logo=path).exists():  # the logo is for everyone who is logged in
        raise Http404
    root = Path(settings.MEDIA_ROOT).resolve()
    full = (root / path).resolve()
    if root not in full.parents or not full.is_file():
        raise Http404
    ctype = mimetypes.guess_type(full.name)[0] or "application/octet-stream"
    inline = ctype.startswith("image/") or ctype == "application/pdf"
    resp = FileResponse(open(full, "rb"), content_type=ctype, as_attachment=not inline, filename=full.name)
    resp["Cache-Control"] = "private, max-age=3600"
    return resp


@cache_control(public=True, max_age=86400)
def brand_logo(request):
    """The college logo, small. Public, because the login and check-in pages show it."""
    logo = ReportDesign.load().logo
    if not logo:
        raise Http404
    small = f"branding/small/{PurePath(logo.name).name}.png"  # made once for each uploaded logo
    if not logo.storage.exists(small):
        if not (picture := report_format.read_picture(logo, 600, keep_png=True)):
            raise Http404
        small = logo.storage.save(small, ContentFile(picture[0].getvalue()))
    return FileResponse(logo.storage.open(small), content_type="image/png")


# ===================================================================== installable app (PWA)
def manifest(request):
    body = render_to_string("pwa/manifest.json", {"rules": RULES})
    return HttpResponse(body, content_type="application/manifest+json")


def service_worker(request):
    body = render_to_string("pwa/sw.js", {})
    resp = HttpResponse(body, content_type="application/javascript")
    resp["Cache-Control"] = "no-cache"
    resp["Service-Worker-Allowed"] = "/"
    return resp


def offline(request):
    return render(request, "pwa/offline.html")
