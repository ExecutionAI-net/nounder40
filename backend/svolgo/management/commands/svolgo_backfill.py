from django.core.management.base import BaseCommand, CommandError

from svolgo.registry import specs
from svolgo.services import Syncer, get_client, is_configured

from . import _target


class Command(BaseCommand):
    help = (
        "Load every record into the Svolgo office (all history), in dependency order, and remove from it "
        "what was deleted here. "
        "Counts only by default; --execute writes. Re-runnable: unchanged records are skipped."
    )

    def add_arguments(self, parser):
        keys = ", ".join(spec.key for spec in specs())
        parser.add_argument("--execute", action="store_true", help="Write to the office (default: count only).")
        parser.add_argument("--only", nargs="+", metavar="KEY", help=f"Limit to these record types: {keys}")
        parser.add_argument("--limit", type=int, help="At most this many records per type (a trial run).")
        parser.add_argument("--force", action="store_true", help="Send records even when unchanged since last time.")
        parser.add_argument("--no-bulk", action="store_true", help="Write one record per request (no insert_many).")
        _target.add_arguments(parser)

    def handle(self, *args, **options):
        if options["execute"] or is_configured():
            _target.guard(self, options)
        else:
            self.stdout.write("Svolgo is not configured: counting from the local ledger only.")
        known = {spec.key for spec in specs()}
        unknown = set(options["only"] or []) - known
        if unknown:
            raise CommandError(f"Unknown record type(s): {', '.join(sorted(unknown))}. Known: {', '.join(sorted(known))}")

        dry_run = not options["execute"]
        syncer = Syncer(None if dry_run else get_client(), force=options["force"], dry_run=dry_run)
        self.stdout.write(f"{'type':<22} {'+new':<7} {'~changed':<7} {'=same':<7} {'-removed':<7} !failed")

        def progress(stats):
            self.stdout.write(stats.line())
            for error in stats.errors:
                self.stdout.write(self.style.ERROR(f"    {error}"))

        results = syncer.reconcile(options["only"], bulk=not options["no_bulk"], limit=options["limit"],
                                   on_progress=progress)
        failed = sum(r.failed for r in results)
        if dry_run:
            self.stdout.write(self.style.WARNING("Count only — nothing was sent. Re-run with --execute to write."))
        elif failed:
            self.stdout.write(self.style.WARNING(f"{failed} record(s) refused; see SyncState.last_error in the admin."))
        else:
            self.stdout.write(self.style.SUCCESS("Done."))
