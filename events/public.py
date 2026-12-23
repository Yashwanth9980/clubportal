"""What anyone can see without logging in: approved events, with their poster and links.

The pages get only the details listed in `details`, never the event itself, so nothing private can appear by mistake.
"""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.files.storage import default_storage
from django.db.models import Q
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import cache_control

from .forms import EventPageForm
from .models import Club, Event, link_host, small_poster
from .workflow import can_edit_page, log_activity

LIMIT = 60


def _public_events():
    return Event.objects.filter(status__in=Event.PUBLIC_STATUSES).select_related("club", "venue")


def _poster(event):
    """The poster's name, unless the files of the event were archived."""
    report = getattr(event, "report", None)
    return "" if report and report.files_archived_at else event.poster.name


def details(event, now):
    poster, over = _poster(event), event.end < now
    version = f"?v={poster.rsplit('-', 1)[-1].split('.')[0]}"  # a new poster gets a new address
    return {
        "url": reverse("public_event", args=[event.pk]),
        "title": event.title,
        "description": event.description,
        "type": event.get_event_type_display(),
        "club": event.club.name,
        "animation": event.club.animation_name,
        "start": event.start,
        "end": event.end,
        "venue": event.venue_label,
        "audience": event.get_audience_display(),
        "now": event.start <= now <= event.end,
        "over": over,
        "poster": reverse("public_poster", args=[event.pk, "full"]) + version if poster else "",
        "poster_small": reverse("public_poster", args=[event.pk, "small"]) + version if poster else "",
        "instagram": event.instagram_url,
        "registration": "" if over else event.registration_url,
        "registration_host": link_host(event.registration_url),
    }


def whats_on(request):
    now = timezone.now()
    events = _public_events().filter(end__gte=now).select_related("report")
    clubs = Club.objects.filter(pk__in=events.values("club")).order_by("name")
    q, club = request.GET.get("q", "").strip()[:100], request.GET.get("club", "")
    if q:
        events = events.filter(Q(title__icontains=q) | Q(description__icontains=q) | Q(club__name__icontains=q))
    if club.isdecimal() and len(club) < 10:
        events = events.filter(club_id=club)
    shown = [details(e, now) for e in events.order_by("start", "pk")[:LIMIT]]
    return render(request, "public/whats_on.html", {
        "happening": [e for e in shown if e["now"]], "coming": [e for e in shown if not e["now"]],
        "clubs": clubs, "q": q, "club": club,
    })


def public_event(request, pk):
    event = get_object_or_404(_public_events().select_related("report"), pk=pk)
    e = details(event, timezone.now())
    return render(request, "public/event.html", {
        "e": e, "page_url": request.build_absolute_uri(e["url"]), "poster_url": request.build_absolute_uri(e["poster"]) if e["poster"] else "",
    })


@cache_control(public=True, max_age=86400)
def public_poster(request, pk, size):
    name = _poster(get_object_or_404(_public_events().select_related("report"), pk=pk))
    if name and size == "small":
        name = small_poster(name)
    if not name or not default_storage.exists(name):
        raise Http404
    return FileResponse(default_storage.open(name), content_type="image/jpeg")


@login_required
def edit_page(request, pk):
    """The club adds the poster and links; the office can correct them."""
    event = get_object_or_404(Event.objects.select_related("club"), pk=pk)
    if not Event.objects.visible_to(request.user).filter(pk=pk).exists():
        raise Http404
    if not can_edit_page(request.user, event):
        raise PermissionDenied
    old_poster = event.poster.name
    form = EventPageForm(request.POST or None, request.FILES or None, instance=event)
    if request.method == "POST" and form.is_valid():
        changed = form.changed_data
        if changed:
            form.save_page(old_poster)
            notes = []
            if event.poster.name != old_poster:
                notes.append("Poster added" if event.poster else "Poster removed")
            for field, label in (("registration_url", "Registration"), ("instagram_url", "Instagram")):
                if field in changed:
                    notes.append(f"{label} link: {getattr(event, field) or 'removed'}")
            log_activity(event, request.user, "Changed student page", "\n".join(notes))
            messages.success(request, "Saved." if event.status in Event.PUBLIC_STATUSES else "Saved. Students see it when the event is approved.")
        return redirect(event)
    return render(request, "events/page_form.html", {"form": form, "event": event, "poster": old_poster})
