"""python manage.py check_data

Run before and after moving to Postgres: the row counts must match. Also finds
text Postgres refuses but SQLite accepts (too long, or with a NUL character).
Only reads."""
from django.apps import apps
from django.core.management.base import BaseCommand
from django.db import connection, models
from django.db.models.functions import Length

# Recreated by migrate, or not worth moving.
SKIP = {"contenttypes", "sessions", "admin"}


class Command(BaseCommand):
    help = "Row counts, and text that Postgres would refuse."

    def handle(self, *args, **options):
        self.stdout.write(f"Database: {connection.vendor}")
        problems = 0
        for model in apps.get_models(include_auto_created=True):
            if model._meta.app_label in SKIP or model._meta.label == "auth.Permission":
                continue
            rows = model._base_manager.all()
            self.stdout.write(f"{model._meta.label:40} {rows.count()}")
            for field in model._meta.local_concrete_fields:
                if not isinstance(field, (models.CharField, models.TextField, models.FileField)):
                    continue
                bad = {}
                if field.max_length:
                    bad[f"longer than {field.max_length}"] = list(
                        rows.annotate(text_length=Length(field.name))
                        .filter(text_length__gt=field.max_length)
                        .values_list("pk", flat=True)[:20]
                    )
                if connection.vendor == "sqlite":      # Postgres can't hold one
                    bad["has a NUL character"] = [
                        pk for pk, value in rows.values_list("pk", field.name).iterator()
                        if value and "\x00" in str(value)
                    ][:20]
                for what, ids in bad.items():
                    if ids:
                        problems += 1
                        self.stdout.write(self.style.ERROR(
                            f"   PROBLEM {field.name} {what}, ids {ids}"))
        if problems:
            self.stdout.write(self.style.ERROR(f"{problems} problem(s): fix before moving"))
        else:
            self.stdout.write(self.style.SUCCESS("No problems found"))
