"""HTTP client for a Svolgo CRM office (a Frappe site).

Svolgo exposes every module as Frappe's REST resource API
(`/api/resource/{Module}`), authenticated with a user's API key + secret
(`Authorization: token KEY:SECRET`). What this client owns, so no caller has to:

- **Which failures are worth a retry.** Only `429` and `5xx` (and a dropped
  connection) are retried; anything else would fail the same way again, so it
  is raised at once as a typed error the caller can act on (`NotFound` →
  create it, `Conflict` → it exists, read it).
- **The office's limits.** 50 requests every 10 s per key and 50 000 a day for
  the whole office. Every answer carries `X-RateLimit-Remaining` /
  `X-RateLimit-Reset`: the client slows down before reaching zero rather than
  after, and honours `Retry-After` on a `429`.
- **Encoding.** Module names have spaces (`CRM Organization`); a raw space
  makes many HTTP stacks refuse the request, so every path segment is quoted.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Callable
from urllib.parse import quote

import requests

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 30
MAX_ATTEMPTS = 6
MAX_BACKOFF_SECONDS = 60
# Slow down when this many requests are left in the burst window.
RATE_LIMIT_LOW_WATER = 2
INSERT_MANY_LIMIT = 200


class SvolgoError(Exception):
    """A refusal from the office (or the office being unreachable)."""

    def __init__(self, message: str, *, status: int | None = None, body: Any = None):
        super().__init__(message)
        self.status = status
        self.body = body


class AuthError(SvolgoError):
    """401 — wrong or missing key. Never retried."""


class PermissionDenied(SvolgoError):
    """403 — the key's user may not do this."""


class NotFound(SvolgoError):
    """404 — no such record (or module)."""


class Conflict(SvolgoError):
    """409 — the identifier is already taken."""


class ValidationFailed(SvolgoError):
    """417 — the office refused the payload; the reason is in the message."""

    @property
    def is_link_exists(self) -> bool:
        """A record still linked from another one cannot be deleted yet."""
        return "LinkExistsError" in str(self.body or "") or "is linked with" in str(self)


class Unavailable(SvolgoError):
    """429 / 5xx / network failure that outlived every retry."""


def _error_message(resp: requests.Response) -> tuple[str, Any]:
    """Frappe puts the human reason in `_server_messages` (a JSON list of JSON
    strings) or `exception`; fall back to the raw text."""
    try:
        body = resp.json()
    except ValueError:
        return (resp.text or resp.reason or "")[:500], resp.text
    parts = []
    raw = body.get("_server_messages")
    if raw:
        try:
            for item in json.loads(raw):
                try:
                    parts.append(json.loads(item).get("message", item))
                except (ValueError, AttributeError):
                    parts.append(str(item))
        except ValueError:
            parts.append(str(raw))
    if not parts and body.get("exception"):
        parts.append(str(body["exception"]))
    if not parts and body.get("message"):
        parts.append(str(body["message"]))
    return ("; ".join(str(p) for p in parts) or resp.reason or "")[:1000], body


_STATUS_ERRORS = {401: AuthError, 403: PermissionDenied, 404: NotFound, 409: Conflict, 417: ValidationFailed}


class SvolgoClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        api_secret: str,
        *,
        timeout: int = DEFAULT_TIMEOUT,
        session: requests.Session | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        if not (base_url and api_key and api_secret):
            raise ValueError("Svolgo base URL, API key and API secret are all required")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = session or requests.Session()
        self.session.headers.update(
            {
                "Authorization": f"token {api_key}:{api_secret}",
                "Accept": "application/json",
                "User-Agent": "nounder40-svolgo-sync/1",
            }
        )
        self._sleep = sleep

    # ------------------------------------------------------------------ core
    def request(self, method: str, path: str, *, params: dict | None = None, json_body: Any = None) -> Any:
        url = f"{self.base_url}{path}"
        last_error: SvolgoError | None = None
        for attempt in range(MAX_ATTEMPTS):
            try:
                resp = self.session.request(method, url, params=params, json=json_body, timeout=self.timeout)
            except requests.RequestException as exc:
                last_error = Unavailable(f"{method} {path}: {exc}")
                self._backoff(attempt)
                continue

            self._pace(resp)

            if resp.status_code == 429:
                wait = _int_header(resp, "Retry-After", default=10)
                logger.warning("Svolgo 429 on %s %s, waiting %ss", method, path, wait)
                last_error = Unavailable(f"{method} {path}: rate limited", status=429)
                if attempt < MAX_ATTEMPTS - 1:
                    self._sleep(wait)
                continue
            if resp.status_code >= 500:
                message, body = _error_message(resp)
                last_error = Unavailable(f"{method} {path}: {resp.status_code} {message}", status=resp.status_code, body=body)
                self._backoff(attempt)
                continue
            if resp.status_code >= 400:
                message, body = _error_message(resp)
                error_cls = _STATUS_ERRORS.get(resp.status_code, SvolgoError)
                raise error_cls(f"{method} {path}: {resp.status_code} {message}", status=resp.status_code, body=body)

            if not resp.content:
                return None
            try:
                return resp.json()
            except ValueError:
                return resp.text
        raise last_error or Unavailable(f"{method} {path}: gave up")

    def _backoff(self, attempt: int) -> None:
        if attempt < MAX_ATTEMPTS - 1:  # no point waiting after the last try
            self._sleep(min(2**attempt, MAX_BACKOFF_SECONDS))

    def _pace(self, resp: requests.Response) -> None:
        """Slow down before the burst window runs dry, not after."""
        remaining = _int_header(resp, "X-RateLimit-Remaining", default=None)
        if remaining is not None and remaining <= RATE_LIMIT_LOW_WATER:
            reset = _int_header(resp, "X-RateLimit-Reset", default=1)
            self._sleep(max(reset, 1))

    # ------------------------------------------------------------- resources
    @staticmethod
    def _collection(doctype: str) -> str:
        return f"/api/resource/{quote(doctype, safe='')}"

    def _record(self, doctype: str, name: str) -> str:
        return f"{self._collection(doctype)}/{quote(str(name), safe='')}"

    def get(self, doctype: str, name: str) -> dict | None:
        try:
            return self.request("GET", self._record(doctype, name))["data"]
        except NotFound:
            return None

    def list(
        self,
        doctype: str,
        *,
        filters: list | None = None,
        fields: list[str] | None = None,
        order_by: str | None = None,
        limit: int = 20,
        start: int = 0,
    ) -> list[dict]:
        params: dict[str, Any] = {"limit_page_length": limit, "limit_start": start}
        if filters:
            params["filters"] = json.dumps(filters)
        if fields:
            params["fields"] = json.dumps(fields)
        if order_by:
            params["order_by"] = order_by
        return self.request("GET", self._collection(doctype), params=params)["data"]

    def find_one(self, doctype: str, filters: list, fields: list[str] | None = None) -> dict | None:
        rows = self.list(doctype, filters=filters, fields=fields or ["name"], limit=1)
        return rows[0] if rows else None

    def insert(self, doctype: str, data: dict) -> dict:
        return self.request("POST", self._collection(doctype), json_body=data)["data"]

    def update(self, doctype: str, name: str, data: dict) -> dict:
        return self.request("PUT", self._record(doctype, name), json_body=data)["data"]

    def delete(self, doctype: str, name: str) -> bool:
        try:
            self.request("DELETE", self._record(doctype, name))
            return True
        except NotFound:
            return False

    def insert_many(self, docs: list[dict]) -> list[str]:
        """One request, one transaction on the office's side: either every doc
        is inserted or none is. Each doc must carry its `doctype`."""
        if len(docs) > INSERT_MANY_LIMIT:
            raise ValueError(f"insert_many takes at most {INSERT_MANY_LIMIT} docs")
        return self.call("frappe.client.insert_many", docs=docs) or []

    def call(self, method: str, **kwargs) -> Any:
        resp = self.request("POST", f"/api/method/{method}", json_body=kwargs or None)
        return (resp or {}).get("message")

    def whoami(self) -> str:
        resp = self.request("GET", "/api/method/frappe.auth.get_logged_user")
        return (resp or {}).get("message")


def _int_header(resp: requests.Response, name: str, default: int | None) -> int | None:
    value = resp.headers.get(name)
    if value is None:
        return default
    try:
        return int(float(value))
    except ValueError:
        return default
