"""Password resets by the office, for installations without email.

The office gets a temporary password to pass on. Until the person replaces it,
every page sends them to "Change password".
"""
import secrets

from django import forms
from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth.views import PasswordChangeView
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.db.models import Q
from django.shortcuts import redirect

from .models import LoginFailure, Roles, TemporaryPassword

# No 0/o, 1/l/i: these get mixed up when read out or copied by hand.
ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"
ALLOWED_VIEWS = {"password_change", "logout", "manifest", "service_worker", "offline", "checkin_form"}


def resettable_users(user):
    """Accounts whose password this office user may reset.

    Accounts with office or Admin access are left to administrators: otherwise
    office staff could take over an account more powerful than their own.
    """
    users = get_user_model().objects.filter(is_active=True).exclude(pk=user.pk)
    if user.is_superuser:
        return users
    privileged = Q(is_superuser=True) | Q(is_staff=True) | Q(groups__name=Roles.OFFICE)
    return users.exclude(pk__in=get_user_model().objects.filter(privileged).values("pk"))


@transaction.atomic
def reset_password(actor, person):
    """Set and return a temporary password. The old one, and any open logins, stop working."""
    chars = "".join(secrets.choice(ALPHABET) for _ in range(10))
    password = f"{chars[:5]}-{chars[5:]}"
    person.set_password(password)
    person.save(update_fields=["password"])
    TemporaryPassword.objects.update_or_create(user=person)
    LoginFailure.objects.filter(username=person.username.lower()).delete()
    LogEntry.objects.create(  # shows under "History" of the user in Admin
        user=actor, content_type=ContentType.objects.get_for_model(person), object_id=person.pk,
        object_repr=str(person)[:200], action_flag=CHANGE, change_message="Reset to a temporary password.",
    )
    return password


class ChangePasswordForm(PasswordChangeForm):
    def clean(self):
        data = super().clean()
        if data.get("new_password1") and data["new_password1"] == data.get("old_password"):
            self.add_error("new_password1", forms.ValidationError("Choose a password different from the current one."))
        return data


class ChangePasswordView(PasswordChangeView):
    template_name = "registration/password_change.html"
    form_class = ChangePasswordForm

    def get_context_data(self, **kwargs):
        temporary = TemporaryPassword.objects.filter(user=self.request.user).exists()
        return super().get_context_data(temporary=temporary, **kwargs)

    def form_valid(self, form):
        response = super().form_valid(form)
        TemporaryPassword.objects.filter(user=self.request.user).delete()
        return response


class TemporaryPasswordMiddleware:
    """Hold people with a temporary password on the "Change password" page."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        if (
            request.user.is_authenticated
            and request.resolver_match.view_name not in ALLOWED_VIEWS
            and TemporaryPassword.objects.filter(user=request.user).exists()
        ):
            return redirect("password_change")
        return None
