from datetime import date

from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand
from django.utils import timezone

from events.models import AcademicYear, Roles


class Command(BaseCommand):
    help = "One-time setup: creates the user roles and the current academic year. Safe to run again."

    def handle(self, *args, **opts):
        for name in (Roles.OFFICE, Roles.VIEWER):
            _, created = Group.objects.get_or_create(name=name)
            self.stdout.write(("Created" if created else "Exists ") + f"  role: {name}")

        if not AcademicYear.objects.exists():
            today = timezone.localdate()
            start_year = today.year if today.month >= 7 else today.year - 1
            year = AcademicYear.objects.create(
                name=f"{start_year}-{str(start_year + 1)[-2:]}",
                start_date=date(start_year, 7, 1),
                end_date=date(start_year + 1, 6, 30),
                is_current=True,
            )
            self.stdout.write(f"Created  academic year: {year} (edit dates in Admin if needed)")
        AcademicYear.current()  # moves on to the new year if the old one has ended
        self.stdout.write(self.style.SUCCESS("Setup complete."))
