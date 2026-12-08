from django.core.management.base import BaseCommand, CommandError

from svolgo.registry import FIELDSETS, modules
from svolgo.schema import SchemaCollision, ensure_schema
from svolgo.services import get_client

from . import _target


class Command(BaseCommand):
    help = (
        "Create in the Svolgo office every module and field the sync needs. "
        "Shows the plan by default; --execute applies it. Safe to run again: creates only what is missing."
    )

    def add_arguments(self, parser):
        parser.add_argument("--execute", action="store_true", help="Apply the plan (default: show it only).")
        _target.add_arguments(parser)

    def handle(self, *args, **options):
        _target.guard(self, options)
        dry_run = not options["execute"]
        try:
            report = ensure_schema(get_client(), modules(), FIELDSETS, dry_run=dry_run)
        except SchemaCollision as exc:
            raise CommandError(str(exc)) from exc
        for line in report.lines():
            self.stdout.write(line)
        todo = len(report.created_modules) + len(report.updated_modules) + len(report.created_fields)
        if dry_run:
            self.stdout.write(self.style.WARNING(f"Plan only: {todo} change(s). Re-run with --execute to apply."))
        else:
            self.stdout.write(self.style.SUCCESS(f"Done: {todo} change(s) applied."))
