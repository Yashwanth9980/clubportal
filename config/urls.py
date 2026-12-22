from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import path

from events import views
from events.login import LoginForm
from events.passwords import ChangePasswordView

admin.site.site_header = "Club Event Portal - administration"
admin.site.site_title = "Club Event Portal admin"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("events/", views.event_list, name="event_list"),
    path("events/new/", views.event_create, name="event_create"),
    path("events/<int:pk>/", views.event_detail, name="event_detail"),
    path("events/<int:pk>/edit/", views.event_edit, name="event_edit"),
    path("events/<int:pk>/report/", views.report_edit, name="report_edit"),
    path("events/<int:pk>/do/<slug:action>/", views.event_action, name="event_action"),
    path("photos/<int:pk>/delete/", views.photo_delete, name="photo_delete"),
    path("calendar/", views.calendar_view, name="calendar"),
    path("clubs/", views.club_list, name="club_list"),
    path("clubs/<int:pk>/", views.club_detail, name="club_detail"),
    path("annual-report/", views.annual_report, name="annual_report"),
    path("files/<path:path>", views.protected_file, name="protected_file"),
    path("people/", views.people, name="people"),
    path("people/<int:pk>/reset-password/", views.person_reset, name="person_reset"),
    # installable app
    path("manifest.json", views.manifest, name="manifest"),
    path("sw.js", views.service_worker, name="service_worker"),
    path("offline/", views.offline, name="offline"),
    # accounts
    path("login/", auth_views.LoginView.as_view(template_name="registration/login.html", authentication_form=LoginForm, redirect_authenticated_user=True), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("password/", ChangePasswordView.as_view(), name="password_change"),
    path("password/done/", auth_views.PasswordChangeDoneView.as_view(template_name="registration/password_done.html"), name="password_change_done"),
    path("admin/", admin.site.urls),
]
