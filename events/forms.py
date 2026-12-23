import os

from django import forms
from django.conf import settings
from django.utils import timezone

from .models import Club, Event, EventReport, Venue
from .report_format import next_number, number_taken, reference_head, result_fields

RULES = settings.PORTAL
MAX_BYTES = settings.MAX_UPLOAD_MB * 1024 * 1024
DOC_EXT = {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".csv", ".jpg", ".jpeg", ".png", ".webp"}
IMG_EXT = {".jpg", ".jpeg", ".png", ".webp"}


def check_file(f, allowed):
    if not f:
        return f
    ext = os.path.splitext(f.name)[1].lower()
    if ext not in allowed:
        raise forms.ValidationError(f"File type {ext or '(none)'} is not allowed. Use: {', '.join(sorted(allowed))}.")
    if f.size > MAX_BYTES:
        raise forms.ValidationError(f"File is larger than {settings.MAX_UPLOAD_MB} MB.")
    return f


class DateTimeInput(forms.DateTimeInput):
    input_type = "datetime-local"

    def __init__(self, **kwargs):
        kwargs.setdefault("format", "%Y-%m-%dT%H:%M")
        super().__init__(**kwargs)


class EventForm(forms.ModelForm):
    class Meta:
        model = Event
        fields = [
            "club", "title", "event_type", "start", "end", "venue", "venue_other", "audience",
            "expected_participants", "resource_person", "estimated_budget", "budget_source",
            "description", "requirements", "attachment",
        ]
        widgets = {
            "start": DateTimeInput(),
            "end": DateTimeInput(),
            "description": forms.Textarea(attrs={"rows": 5}),
            "requirements": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, clubs=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["club"].queryset = clubs if clubs is not None else Club.objects.filter(is_active=True)
        if clubs is not None and clubs.count() == 1:
            self.fields["club"].initial = clubs.first()
        self.fields["venue"].queryset = Venue.objects.filter(is_active=True)
        self.fields["venue"].required = False
        self.fields["start"].input_formats = ["%Y-%m-%dT%H:%M"]
        self.fields["end"].input_formats = ["%Y-%m-%dT%H:%M"]
        if self.instance.pk:
            self.fields["club"].disabled = True

    def clean_attachment(self):
        return check_file(self.cleaned_data.get("attachment"), DOC_EXT)

    def clean(self):
        data = super().clean()
        start, end = data.get("start"), data.get("end")
        if start and end and end <= start:
            self.add_error("end", "The end must be after the start.")
        if not data.get("venue") and not data.get("venue_other"):
            self.add_error("venue", "Choose a venue or type one in 'Other venue'.")
        return data


class ReportForm(forms.ModelForm):
    class Meta:
        model = EventReport
        fields = [
            "held_on", "faculty_coordinator", "actual_participants", "external_participants", "objectives", "summary",
            "outcomes", "feedback", "improvements", "actual_expenditure", "social_links", "attendance_file", "bills_file",
        ]
        widgets = {
            "held_on": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "objectives": forms.Textarea(attrs={"rows": 3}),
            "summary": forms.Textarea(attrs={"rows": 7}),
            "improvements": forms.Textarea(attrs={"rows": 2}),
            "outcomes": forms.Textarea(attrs={"rows": 3}),
            "feedback": forms.Textarea(attrs={"rows": 3}),
            "social_links": forms.Textarea(attrs={"rows": 2, "placeholder": "https://…"}),
        }

    number = forms.IntegerField(
        label="Reference number", required=False, min_value=1, max_value=99999,
        widget=forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "off"}),
    )

    def __init__(self, *args, event, **kwargs):
        super().__init__(*args, **kwargs)
        self.event = event
        self.head = reference_head(event, self.instance)
        number = self.fields["number"]
        if self.instance.reference_number:
            number.initial = f"{self.instance.reference_number:03d}"
        suggestion = f"{next_number(event, self.head):03d}"
        number.widget.attrs["placeholder"] = suggestion
        number.help_text = f"The last part of {self.head or 'the reference, after the club and year: …/'}{suggestion}. " + (
            "Change it only if needed." if self.instance.reference else "Leave empty to get the next number automatically.")
        self.fields["faculty_coordinator"].required = self.fields["objectives"].required = True
        self.result_names = []
        for key, (label, help_text, required) in result_fields(event).items():
            name = f"result_{key}"
            self.fields[name] = forms.CharField(
                label=label, help_text=help_text, required=required, max_length=5000,
                widget=forms.Textarea(attrs={"rows": 3}), initial=(self.instance.results or {}).get(key, ""),
            )
            self.result_names.append(name)

    def result_boxes(self):
        return [self[name] for name in self.result_names]

    def clean_number(self):
        number = self.cleaned_data["number"]
        if number and number_taken(self.event, number, self.head):
            raise forms.ValidationError(f"Another report of your club already uses {number:03d} this year. Choose a different number.")
        return number

    def save(self, commit=True):
        number, report = self.cleaned_data["number"], self.instance
        if not report.reference:
            report.reference_number = number  # the reference itself is given on submission
        elif number:  # a submitted report always keeps a number
            report.reference_number, report.reference = number, f"{self.head}{number:03d}"
        self.instance.results = {name.removeprefix("result_"): self.cleaned_data[name].strip() for name in self.result_names}
        return super().save(commit)

    def clean_attendance_file(self):
        return check_file(self.cleaned_data.get("attendance_file"), DOC_EXT)

    def clean_bills_file(self):
        return check_file(self.cleaned_data.get("bills_file"), DOC_EXT)

    def clean_held_on(self):
        d = self.cleaned_data["held_on"]
        if d > timezone.localdate():
            raise forms.ValidationError("The date held cannot be in the future.")
        return d


class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    """File field that accepts several files from one <input multiple>."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("widget", MultipleFileInput())
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):
        single = super().clean
        if isinstance(data, (list, tuple)):
            return [single(d, initial) for d in data if d]
        return [single(data, initial)] if data else []


class PhotoUploadForm(forms.Form):
    photos = MultipleFileField(
        widget=MultipleFileInput(attrs={"accept": "image/jpeg,image/png,image/webp"}),
        required=False,
        help_text="Select several photos at once (JPG, PNG or WebP). They are compressed automatically.",
    )

    def clean_photos(self):
        files = [f for f in self.cleaned_data.get("photos") or [] if f]
        for f in files:
            check_file(f, IMG_EXT)
        return files


class CommentForm(forms.Form):
    comment = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}), required=False)


class EventFilterForm(forms.Form):
    q = forms.CharField(required=False, label="Search", widget=forms.TextInput(attrs={"placeholder": "Title, speaker…"}))
    club = forms.ModelChoiceField(queryset=Club.objects.all(), required=False, empty_label="All clubs")
    status = forms.ChoiceField(required=False, choices=[("", "Any status"), ("report_due", "Report due / overdue")] + list(Event.Status.choices))
    year = forms.ChoiceField(required=False)

    def __init__(self, *args, years=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["year"].choices = [("", "All years")] + [(y.pk, y.name) for y in years]
