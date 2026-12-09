from django.core.management.base import BaseCommand, CommandError

from svolgo.models import SyncState
from svolgo.registry import FIELDSETS, modules
from svolgo.schema import SchemaCollision, ensure_schema
from svolgo.services import forget_sent, get_client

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

        # A type that gained a field: its records go up again, whole. Whatever
        # was sent before the office had the field was dropped for it. Done as
        # each type grows, so a run that stops halfway leaves nothing behind
        # that the next run could no longer tell apart.
        def forget(doctype: str) -> None:
            again = forget_sent([doctype])
            self.stdout.write(
                f"{doctype}: new fields — {again} record(s) will be sent again by the next backfill or "
                "nightly reconcile."
            )

        try:
            report = ensure_schema(get_client(), modules(), FIELDSETS, dry_run=dry_run,
                                   on_grown=None if dry_run else forget)
        except SchemaCollision as exc:
            raise CommandError(str(exc)) from exc
        for line in report.lines():
            self.stdout.write(line)
        todo = len(report.created_modules) + len(report.updated_modules) + len(report.created_fields)
        if report.grown and dry_run:
            held = SyncState.objects.filter(svolgo_doctype__in=report.grown).count()
            self.stdout.write(
                f"{', '.join(report.grown)}: new fields — the {held} record(s) already sent would be sent again."
            )
        if dry_run:
            self.stdout.write(self.style.WARNING(f"Plan only: {todo} change(s). Re-run with --execute to apply."))
        else:
            self.stdout.write(self.style.SUCCESS(f"Done: {todo} change(s) applied."))
