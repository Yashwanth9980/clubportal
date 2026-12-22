"""Slows down password guessing on the portal and Admin login pages."""
from datetime import timedelta

from django import forms
from django.conf import settings
from django.contrib.admin.forms import AdminAuthenticationForm
from django.contrib.auth.forms import AuthenticationForm
from django.utils import timezone

from .models import LoginFailure


def client_ip(request):
    """The address the visitor connected from.

    Uses the last X-Forwarded-For entry: that one is added by our own web server
    (Caddy), while earlier ones can be faked by the visitor.
    """
    if request is None:
        return ""
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "").split(",")[-1].strip()
    return (forwarded or request.META.get("REMOTE_ADDR", ""))[:45]


class ThrottledLogin:
    """Failures are counted per username *and* address, so that nobody can lock
    another person out by typing wrong passwords for them."""

    locked = ""

    def clean(self):
        limit = settings.LOGIN_MAX_FAILURES
        username = self.cleaned_data.get("username")
        if limit <= 0 or not username:
            return super().clean()
        since = timezone.now() - timedelta(minutes=settings.LOGIN_LOCK_MINUTES)
        key = {"username": username.strip().lower()[:150], "ip": client_ip(self.request)}
        if LoginFailure.objects.filter(**key, created_at__gt=since).count() >= limit:
            self.locked = f"Too many wrong passwords. Try again in {settings.LOGIN_LOCK_MINUTES} minutes."
            raise forms.ValidationError(self.locked, code="locked")
        try:
            data = super().clean()
        except forms.ValidationError:
            LoginFailure.objects.filter(created_at__lte=since).delete()
            LoginFailure.objects.create(**key)
            raise
        LoginFailure.objects.filter(**key).delete()
        return data


class LoginForm(ThrottledLogin, AuthenticationForm):
    pass


class AdminLoginForm(ThrottledLogin, AdminAuthenticationForm):
    pass
