from django.conf import settings

from .models import Event, clubs_managed_by, is_office, sees_everything


def portal(request):
    user = getattr(request, "user", None)
    ctx = {"PORTAL": settings.PORTAL}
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
