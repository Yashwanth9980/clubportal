from pathlib import PurePath
from urllib.parse import quote

from django.conf import settings
from django.urls import reverse

from .models import Event, ReportDesign, clubs_managed_by, is_office, sees_everything


def portal(request):
    user = getattr(request, "user", None)
    ctx = {"PORTAL": settings.PORTAL}
    if logo := ReportDesign.load().logo:  # the name changes with every upload, so browsers do not keep an old logo
        ctx["brand_logo"] = f"{reverse('brand_logo')}?v={quote(PurePath(logo.name).name)}"
    if user and user.is_authenticated:
        ctx.update(
            nav_is_office=is_office(user),
            nav_sees_all=sees_everything(user),
            nav_can_propose=(manages := clubs_managed_by(user).exists()),
            nav_analytics=manages or sees_everything(user),
            nav_view_only=sees_everything(user) and not is_office(user),
            nav_pending=Event.objects.filter(status__in=[Event.Status.SUBMITTED, Event.Status.REPORT_SUBMITTED]).count()
            if is_office(user) else 0,
        )
    return ctx
