"""Shared guard of the svolgo_* commands.

Every command prints the office it is about to talk to, and refuses an office
that is not a development one unless `--allow-production` is given: the
Svolgo tests run against `*.dev.svolgo.ai`, and production is a separate,
explicit decision.
"""

from urllib.parse import urlparse

from django.conf import settings
from django.core.management.base import CommandError

from svolgo.services import is_configured


def add_arguments(parser):
    parser.add_argument(
        "--allow-production",
        action="store_true",
        help="Allow an office whose host is not a development one (*.dev.*, localhost).",
    )


def guard(command, options) -> str:
    if not is_configured():
        raise CommandError("Svolgo is not configured: set SVOLGO_BASE_URL, SVOLGO_API_KEY and SVOLGO_API_SECRET.")
    url = settings.SVOLGO_BASE_URL
    host = (urlparse(url).hostname or "").lower()
    is_dev = ".dev." in f".{host}." or host in ("localhost", "127.0.0.1") or host.endswith(".localhost")
    command.stdout.write(f"Svolgo office: {url} ({'development' if is_dev else 'NOT a development host'})")
    if not is_dev and not options.get("allow_production"):
        raise CommandError(f"{host} is not a development office. Re-run with --allow-production if this is intended.")
    return url
