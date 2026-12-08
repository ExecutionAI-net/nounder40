from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from svolgo.client import SvolgoError
from svolgo.registry import modules
from svolgo.schema import CONTACT, FIELD_PREFIX, ORGANIZATION
from svolgo.services import get_client, is_enabled

from . import _target


class Command(BaseCommand):
    help = "Check the Svolgo connection: the key, the office's time zone, and which of our modules exist."

    def add_arguments(self, parser):
        _target.add_arguments(parser)

    def handle(self, *args, **options):
        _target.guard(self, options)
        client = get_client()
        try:
            user = client.whoami()
        except SvolgoError as exc:
            raise CommandError(f"The key does not work: {exc}") from exc
        self.stdout.write(self.style.SUCCESS(f"Key OK — acting as {user}"))

        try:
            resp = client.request(
                "GET", "/api/method/frappe.client.get_single_value",
                params={"doctype": "System Settings", "field": "time_zone"},
            )
            office_tz = (resp or {}).get("message")
        except SvolgoError:
            office_tz = None
        self.stdout.write(f"Office time zone: {office_tz or '?'} — ours: {settings.SVOLGO_TIMEZONE}")
        if office_tz and office_tz != settings.SVOLGO_TIMEZONE:
            self.stdout.write(self.style.WARNING("Time zones differ: set SVOLGO_TIMEZONE to the office's."))

        for module in modules():
            exists = client.get("DocType", module.doctype) is not None
            self.stdout.write(f"  module {module.doctype:<22} {'present' if exists else 'missing'}")
        for doctype in (CONTACT, ORGANIZATION):
            rows = client.list("Custom Field", filters=[["dt", "=", doctype], ["fieldname", "like", f"{FIELD_PREFIX}%"]],
                               fields=["fieldname"], limit=500)
            self.stdout.write(f"  {doctype}: {len(rows)} danza_* fields")
        self.stdout.write(f"Live sync (SVOLGO_SYNC_ENABLED): {'ON' if is_enabled() else 'off'}")
