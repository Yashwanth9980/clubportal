from django.contrib import admin

from .login import AdminLoginForm
from .report_format import assign_missing_references
from .models import AcademicYear, ActivityLog, Attendee, Club, Department, Event, EventReport, Membership, ReportDesign, ReportPhoto, Venue


@admin.register(AcademicYear)
class AcademicYearAdmin(admin.ModelAdmin):
    list_display = ("name", "start_date", "end_date", "is_current")
    list_editable = ("is_current",)


@admin.register(Venue)
class VenueAdmin(admin.ModelAdmin):
    list_display = ("name", "capacity", "is_active")
    list_editable = ("is_active",)
    search_fields = ("name",)


admin.site.login_form = AdminLoginForm


@admin.register(Department)
class DepartmentAdmin(admin.ModelAdmin):
    list_display = ("name", "is_active")
    list_editable = ("is_active",)


@admin.register(Attendee)
class AttendeeAdmin(admin.ModelAdmin):
    """For finding, correcting or erasing a person's data on request."""

    list_display = ("name", "roll", "kind", "college", "event", "created_at")
    list_filter = ("kind",)
    search_fields = ("name", "roll", "email", "phone", "event__title")
    raw_id_fields = ("event",)


class CurrentYearDefault:
    """New memberships start with the current academic year filled in."""

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "academic_year":
            kwargs.setdefault("initial", AcademicYear.current)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


class MembershipInline(CurrentYearDefault, admin.TabularInline):
    model = Membership
    extra = 1
    autocomplete_fields = ("user",)
    fields = ("user", "role", "academic_year", "is_active")


@admin.register(Club)
class ClubAdmin(admin.ModelAdmin):
    list_display = ("name", "short_name", "report_code", "animation", "category", "is_active")
    list_editable = ("report_code", "animation")
    list_filter = ("category", "is_active")
    search_fields = ("name", "short_name")
    filter_horizontal = ("faculty_coordinators",)
    inlines = [MembershipInline]

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if "report_code" in form.changed_data:
            assign_missing_references(obj)


@admin.register(ReportDesign)
class ReportDesignAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return not ReportDesign.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Membership)
class MembershipAdmin(CurrentYearDefault, admin.ModelAdmin):
    list_display = ("user", "club", "role", "academic_year", "is_active")
    list_filter = ("club", "role", "academic_year", "is_active")
    search_fields = ("user__username", "user__first_name", "user__last_name", "user__email", "club__name")
    autocomplete_fields = ("user", "club")


class ActivityInline(admin.TabularInline):
    model = ActivityLog
    extra = 0
    can_delete = False
    readonly_fields = ("created_at", "actor", "action", "from_status", "to_status", "comment")

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Event)
class EventAdmin(admin.ModelAdmin):
    list_display = ("title", "club", "start", "venue", "status", "academic_year")
    list_filter = ("status", "club", "academic_year", "event_type")
    search_fields = ("title", "description", "resource_person")
    date_hierarchy = "start"
    readonly_fields = ("poster", "registration_url", "instagram_url", "created_by", "submitted_at", "decided_by", "decided_at", "created_at", "updated_at")
    inlines = [ActivityInline]

    def save_model(self, request, obj, form, change):
        if "start" in form.changed_data and "academic_year" not in form.changed_data:
            obj.set_academic_year()
        super().save_model(request, obj, form, change)

    def has_delete_permission(self, request, obj=None):
        # Keep the permanent record: only drafts may be deleted.
        if obj is None:
            return False
        return obj.status == Event.Status.DRAFT and super().has_delete_permission(request, obj)


class PhotoInline(admin.TabularInline):
    model = ReportPhoto
    extra = 0


@admin.register(EventReport)
class EventReportAdmin(admin.ModelAdmin):
    readonly_fields = ("reference", "files_archived_at")
    list_display = ("event", "reference", "held_on", "actual_participants", "submitted_at", "verified_at")
    search_fields = ("event__title", "reference")
    inlines = [PhotoInline]

    def has_delete_permission(self, request, obj=None):
        # The analytics are made from these. To free space, archive the files instead.
        return obj is not None and not obj.submitted_at and super().has_delete_permission(request, obj)


@admin.register(ActivityLog)
class ActivityLogAdmin(admin.ModelAdmin):
    """The audit trail is read-only, even for administrators."""

    list_display = ("created_at", "event", "actor", "action", "to_status")
    list_filter = ("action",)
    search_fields = ("event__title", "comment", "actor__username")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
