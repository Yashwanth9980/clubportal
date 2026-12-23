"""Free disk space: save the files of finished events in one ZIP, then remove only those files.

The reports themselves stay, so the analytics and the text of every report do not change.
"""
import zipfile
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.files.storage import default_storage
from django.http import StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.text import slugify
from django.views.decorators.cache import never_cache

from .models import AcademicYear, Club, Event, EventReport, is_office, small_poster
from .report_format import build_pdf
from .workflow import log_activity

CODE_FILE = "ARCHIVE CODE.txt"


def waiting(year=None, club=None):
    """Accepted reports whose files are still in the portal."""
    reports = EventReport.objects.filter(event__status=Event.Status.CLOSED, files_archived_at=None)
    if year:
        reports = reports.filter(event__academic_year=year)
    if club:
        reports = reports.filter(event__club=club)
    return reports.select_related("event__club", "event__academic_year").prefetch_related("photos").order_by("event__start", "pk")


def file_names(report):
    fields = [report.event.attachment, report.event.poster, report.attendance_file, report.bills_file, *(p.image for p in report.photos.all())]
    return [f.name for f in fields if f]


def archive_code(reports):
    """Proves that the ZIP was opened: it is written only inside the ZIP, as the last file, so an
    interrupted download does not have it. It changes when any report or file is added."""
    parts = sorted(f"{r.pk}:{name}" for r in reports for name in ["", *file_names(r)])
    return salted_hmac("events.archive", "\n".join(parts)).hexdigest()[:8].upper()


def _size(names):
    return sum(default_storage.size(n) for n in names if default_storage.exists(n))


def space_used():
    root = Path(settings.MEDIA_ROOT)
    return sum(f.stat().st_size for f in root.rglob("*") if f.is_file())


# ------------------------------------------------------------------ the ZIP
class _Pipe:
    """Collects what zipfile writes, so it can be sent at once. A ZIP on the disk would need space there is not."""

    def __init__(self):
        self.parts = []

    def write(self, data):
        self.parts.append(bytes(data))
        return len(data)

    def flush(self):
        pass

    def take(self):
        data, self.parts = b"".join(self.parts), []
        return data


def zip_stream(reports, title):
    code = archive_code(reports)
    pipe, missing = _Pipe(), []
    now = timezone.localtime()

    def entry(name):
        info = zipfile.ZipInfo(name, now.timetuple()[:6])
        info.external_attr = 0o644 << 16
        return info

    with zipfile.ZipFile(pipe, "w", zipfile.ZIP_STORED) as z:  # photos and PDFs are already compressed
        for report in reports:
            names = file_names(report)
            folder = names[0].rsplit("/", 1)[0] if names else f"event-{report.event_id}"
            pdf_name = (report.reference or f"event-report-{report.event_id}").replace("/", "-")
            z.writestr(entry(f"{folder}/{pdf_name}.pdf"), build_pdf(report))
            yield pipe.take()
            for name in names:
                if not default_storage.exists(name):
                    missing.append(name)
                    continue
                with default_storage.open(name) as source, z.open(entry(name), "w") as target:
                    for chunk in source.chunks():
                        target.write(chunk)
                        yield pipe.take()
                yield pipe.take()
        lines = [
            title, f"Made on {now:%d %b %Y, %I:%M %p}. {len(reports)} event(s).", "",
            f"Archive code: {code}", "",
            "Keep this ZIP in a safe place, for example a college computer and Google Drive.",
            "Then type the code on the archive page to remove these files from the portal.",
            "Bills and attendance sheets are private: share this ZIP only with people who may see them.", "",
            "To put files back, copy the folders into the portal's data/media folder.",
        ]
        if missing:
            lines += ["", "These files were already missing in the portal:", *missing]
        z.writestr(entry(CODE_FILE), "\r\n".join(lines).encode("utf-8-sig"))
    yield pipe.take()


def remove_files(user, reports):
    """Files first: on a full disk the database can be written only after space is free.
    If this stops half way, the rest is still listed and can be archived again."""
    freed = 0
    for report in reports:
        names = file_names(report)
        freed += _size(names)
        for name in names:
            default_storage.delete(name)
        if report.event.poster:
            default_storage.delete(small_poster(report.event.poster.name))
        report.files_archived_at = timezone.now()
        report.save(update_fields=["files_archived_at"])
        log_activity(report.event, user, "Archived files", f"{len(names)} file(s) removed from the portal")
    return freed


# ------------------------------------------------------------------ page
@login_required
@never_cache
def archive_page(request):
    if not is_office(request.user):
        raise PermissionDenied
    data = request.POST if request.method == "POST" else request.GET
    years = AcademicYear.objects.filter(events__report__in=waiting()).distinct().order_by("start_date")
    year = get_object_or_404(AcademicYear, pk=data["year"]) if data.get("year", "").isdigit() else years.first()
    club = get_object_or_404(Club, pk=data["club"]) if data.get("club", "").isdigit() else None
    reports = list(waiting(year, club)) if year else []
    here = f"{request.path}?year={year.pk if year else ''}&club={club.pk if club else ''}"

    if request.method == "POST":
        typed = "".join(data.get("code", "").split()).upper()
        if not reports:
            messages.error(request, "There are no files to remove.")
        elif not constant_time_compare(typed, archive_code(reports)):
            messages.error(request, f"Nothing was removed. The code does not match. Open the ZIP and copy the code from “{CODE_FILE}”. "
                                    "If a report was accepted after you downloaded the ZIP, download it again.")
        else:
            freed = remove_files(request.user, reports)
            messages.success(request, f"Files of {len(reports)} event(s) removed, {freed / 1024 / 1024:.1f} MB freed. The reports and analytics are unchanged.")
            return redirect("archive")
        return redirect(here)

    title = f"Archive {year}{f' - {club.name}' if club else ''}"
    if "download" in data and reports:
        response = StreamingHttpResponse(zip_stream(reports, title), content_type="application/zip")
        response["Content-Disposition"] = f'attachment; filename="{slugify(title)}.zip"'
        response["X-Accel-Buffering"] = "no"
        return response
    return render(request, "events/archive.html", {
        "years": years, "year": year, "club": club, "reports": reports, "here": here, "code_file": CODE_FILE,
        "clubs": Club.objects.filter(events__report__in=waiting(year)).distinct().order_by("name"),
        "size": _size([n for r in reports for n in file_names(r)]), "used": space_used(),
    })
