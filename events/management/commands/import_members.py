"""
Bulk-create clubs, user accounts and memberships from a CSV file.

CSV columns (header row required):
    club, role, username, first_name, last_name, email, password

  role      president | vice_president | secretary | treasurer | member
            | coordinator (faculty coordinator) | office (Student Welfare Office)
            | viewer (management, read-only)
  club      club name (created if missing); leave empty for office / viewer rows
  password  optional - if empty, a random password is generated and printed

Example:
    python manage.py import_members members.csv
"""
import csv
import secrets

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from events.models import AcademicYear, Club, Membership, Roles

BEARER = {r.value for r in Membership.Role}


class Command(BaseCommand):
    help = "Import clubs, users and roles from a CSV file."

    def add_arguments(self, parser):
        parser.add_argument("csv_path")
        parser.add_argument("--dry-run", action="store_true", help="Check the file without saving anything.")

    def handle(self, csv_path, dry_run=False, **opts):
        User = get_user_model()
        created_passwords = []
        try:
            fh = open(csv_path, newline="", encoding="utf-8-sig")
        except OSError as exc:
            raise CommandError(f"Cannot open {csv_path}: {exc}")

        with fh, transaction.atomic():
            # These may create rows, so they belong inside: a dry run must save nothing.
            year = AcademicYear.current()
            office, _ = Group.objects.get_or_create(name=Roles.OFFICE)
            viewer, _ = Group.objects.get_or_create(name=Roles.VIEWER)
            rows = list(csv.DictReader(fh))
            need = {"club", "role", "username"}
            if not rows or not need.issubset({k.strip().lower() for k in rows[0].keys()}):
                raise CommandError(f"CSV must have a header row with at least: {', '.join(sorted(need))}")
            for i, raw in enumerate(rows, start=2):
                row = {k.strip().lower(): (v or "").strip() for k, v in raw.items() if k}
                role = row["role"].lower().replace(" ", "_").replace("-", "_")
                username = row["username"].lower()
                if not username:
                    raise CommandError(f"Line {i}: username is empty.")
                user, created = User.objects.get_or_create(username=username)
                user.first_name = row.get("first_name") or user.first_name
                user.last_name = row.get("last_name") or user.last_name
                user.email = row.get("email") or user.email
                if created:
                    pwd = row.get("password") or secrets.token_urlsafe(8)
                    user.set_password(pwd)
                    created_passwords.append((username, pwd))
                user.save()

                if role == "office":
                    user.groups.add(office)
                    user.is_staff = True
                    user.save(update_fields=["is_staff"])
                    continue
                if role == "viewer":
                    user.groups.add(viewer)
                    continue
                if not row.get("club"):
                    raise CommandError(f"Line {i}: club is required for role '{role}'.")
                club, _ = Club.objects.get_or_create(name=row["club"])
                if role == "coordinator":
                    club.faculty_coordinators.add(user)
                elif role in BEARER:
                    Membership.objects.update_or_create(
                        user=user, club=club, academic_year=year, defaults={"role": role, "is_active": True}
                    )
                else:
                    raise CommandError(f"Line {i}: unknown role '{row['role']}'.")
            self.stdout.write(self.style.SUCCESS(f"Processed {len(rows)} rows."))
            if dry_run:
                transaction.set_rollback(True)
                self.stdout.write(self.style.WARNING("Dry run - nothing was saved."))
                return

        if created_passwords:
            self.stdout.write("\nNew accounts (share privately, ask users to change password after first login):")
            for u, p in created_passwords:
                self.stdout.write(f"  {u}\t{p}")
