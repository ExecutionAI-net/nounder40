"""Mirroring our records into the Svolgo office.

There is no upsert on the office's side; the pattern is *look, then write*
(hubcr/platform docs/INTEGRATING.md § 5), and the look is free whenever the
record carries our id:

- **Our own modules** are named by our pk: `PUT /{Module}/{pk}`; a 404 means
  it is not there yet → `POST`; a 409 on that POST means a retry got there
  first → `PUT` again.
- **Contacts** (students, teachers) and **Organizations** (schools) are named
  by the office. Their name is kept in `SyncState`; without it they are found
  by our id field (`danza_student_id` …) and then by e-mail / name, so a person
  the office already had becomes the same Contact instead of a duplicate.

What is sent is always the whole record as it is now, never a diff; a record
whose payload hash is unchanged is not sent at all. A record deleted here is
deleted in the office too (`remove`, `remove_orphans`).
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from itertools import islice
from typing import Callable, Iterable

from django.conf import settings
from django.utils import timezone

from .client import (
    AuthError,
    Conflict,
    INSERT_MANY_LIMIT,
    NotFound,
    PermissionDenied,
    SvolgoClient,
    SvolgoError,
    Unavailable,
)
from .models import SyncState
from .registry import Links, Spec, spec_by_key, spec_for_instance, specs
from .schema import CONTACT, FIELD_PREFIX, ORGANIZATION

logger = logging.getLogger(__name__)

MAX_DEP_DEPTH = 8
CHUNK = 500  # records read (and prepared) at a time in a bulk run
# Failures that are about the connection, not about one record: a run stops
# on them instead of logging the same refusal a thousand times.
SYSTEMIC = (AuthError, PermissionDenied, Unavailable)


def is_configured() -> bool:
    return bool(settings.SVOLGO_BASE_URL and settings.SVOLGO_API_KEY and settings.SVOLGO_API_SECRET)


def is_enabled() -> bool:
    """Live mirroring (signals + nightly reconcile). Management commands only
    need `is_configured()`: a first load runs before the switch is on."""
    return bool(settings.SVOLGO_SYNC_ENABLED) and is_configured()


def get_client() -> SvolgoClient:
    if not is_configured():
        raise RuntimeError("Svolgo is not configured: set SVOLGO_BASE_URL, SVOLGO_API_KEY, SVOLGO_API_SECRET")
    return SvolgoClient(settings.SVOLGO_BASE_URL, settings.SVOLGO_API_KEY, settings.SVOLGO_API_SECRET)


def forget_sent(doctypes: Iterable[str]) -> int:
    """Have every record of these office types sent again on the next run.

    For a type that gained a field: the office drops a field it does not have
    *without an error*, so a record pushed between the deploy that added the
    field here and the schema run that added it there is in the ledger as up
    to date, and is not. Blanking the hash is enough -- the record keeps its
    office name, so the next run updates it in place."""
    return SyncState.objects.filter(svolgo_doctype__in=list(doctypes)).exclude(payload_hash="").update(payload_hash="")


def payload_hash(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


@dataclass
class SpecStats:
    key: str
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    removed: int = 0
    failed: int = 0
    errors: list[str] = field(default_factory=list)

    def line(self) -> str:
        return (f"{self.key:<22} +{self.created:<6} ~{self.updated:<6} ={self.unchanged:<6} "
                f"-{self.removed:<6} !{self.failed}")


class Syncer:
    def __init__(self, client: SvolgoClient | None, *, force: bool = False, dry_run: bool = False):
        self.client = client
        self.force = force
        self.dry_run = dry_run
        # (spec_key, object_id) -> office name, for every row known synced.
        self._names: dict[tuple[str, str], str] = {}
        self._primed = False

    # ------------------------------------------------------------- lookups
    def prime(self) -> None:
        """Load the whole ledger once — a bulk run asks it for every link."""
        self._names = {
            (key, oid): name
            for key, oid, name in SyncState.objects.filter(synced_at__isnull=False)
            .exclude(svolgo_name="")
            .values_list("spec_key", "object_id", "svolgo_name")
        }
        self._primed = True

    def lookup(self, spec_key: str, pk) -> str | None:
        key = (spec_key, str(pk))
        if key in self._names:
            return self._names[key]
        if self._primed:
            return None
        name = (
            SyncState.objects.filter(spec_key=spec_key, object_id=str(pk), synced_at__isnull=False)
            .exclude(svolgo_name="")
            .values_list("svolgo_name", flat=True)
            .first()
        )
        if name:
            self._names[key] = name
        return name

    @property
    def links(self) -> Links:
        return Links(self.lookup)

    def is_synced(self, obj) -> bool:
        spec = spec_for_instance(obj)
        return spec is not None and self.lookup(spec.key, obj.pk) is not None

    # ---------------------------------------------------------------- push
    def push(self, obj, *, _depth: int = 0) -> str:
        """Write one record (and any dependency the office lacks); returns
        "created" / "updated" / "unchanged"."""
        spec = spec_for_instance(obj)
        if spec is None:
            raise ValueError(f"{obj._meta.label} is not mirrored")
        if _depth > MAX_DEP_DEPTH:
            raise RuntimeError(f"dependency chain too deep at {spec.key}:{obj.pk}")

        if not self.dry_run:
            for dep in spec.deps(obj):
                if dep is not None and not self.is_synced(dep):
                    self.push(dep, _depth=_depth + 1)

        payload = spec.payload(obj, self.links)
        digest = payload_hash(payload)
        state = SyncState.objects.filter(spec_key=spec.key, object_id=str(obj.pk)).first()
        if not self.force and state is not None and state.is_synced and state.payload_hash == digest:
            return "unchanged"
        if self.dry_run:  # counts only: no request, no ledger row
            return "updated" if state is not None and state.is_synced else "created"
        if state is None:
            state, _ = SyncState.objects.get_or_create(
                spec_key=spec.key, object_id=str(obj.pk), defaults={"svolgo_doctype": spec.target}
            )

        try:
            name, outcome = self._write(spec, obj, payload, state)
        except SvolgoError as exc:
            self._record_error(state, exc)
            raise
        self._mark_synced(state, name, digest)
        return outcome

    def _mark_synced(self, state: SyncState, name: str, digest: str) -> None:
        now = timezone.now()
        state.svolgo_name = name
        state.payload_hash = digest
        state.synced_at = now
        state.last_error = ""
        state.error_at = None
        state.attempts = 0
        state.updated_at = now
        state.save()
        self._names[(state.spec_key, state.object_id)] = name

    def _write(self, spec: Spec, obj, payload: dict, state: SyncState) -> tuple[str, str]:
        if spec.kind == "module":
            return self._write_module(spec, obj, payload)
        if spec.kind == "contact":
            return self._write_contact(spec, payload, state)
        if spec.kind == "organization":
            return self._write_organization(obj, payload, state)
        raise ValueError(spec.kind)

    def _write_module(self, spec: Spec, obj, payload: dict) -> tuple[str, str]:
        name = str(obj.pk)
        try:
            self.client.update(spec.target, name, payload)
            return name, "updated"
        except NotFound:
            pass
        try:
            self.client.insert(spec.target, {"doctype": spec.target, **payload})
            return name, "created"
        except Conflict:
            # A retry after a timeout: the first attempt did land.
            self.client.update(spec.target, name, payload)
            return name, "updated"

    def _write_contact(self, spec: Spec, payload: dict, state: SyncState) -> tuple[str, str]:
        data = dict(payload)
        email = (data.pop("email", "") or "").strip().lower()
        phone = (data.pop("phone", "") or "").strip()

        current = self.client.get(CONTACT, state.svolgo_name) if state.svolgo_name else None
        if current is None:
            found = self.client.find_one(CONTACT, [[spec.id_field, "=", data[spec.id_field]]])
            if found is None and email:
                found = self.client.find_one(CONTACT, [["email_id", "=", email]], fields=["name", spec.id_field])
                # Student.email is not unique (siblings on a parent's
                # address): a Contact that is already another person of ours
                # in this role is not this one.
                if found is not None and found.get(spec.id_field) not in (None, "", data[spec.id_field]):
                    found = None
            if found is not None:
                current = self.client.get(CONTACT, found["name"])

        data.update(_contact_channels(current, email, phone))
        if current is not None:
            self.client.update(CONTACT, current["name"], data)
            return current["name"], "updated"
        try:
            created = self.client.insert(CONTACT, {"doctype": CONTACT, **data})
        except Conflict:
            # The office names a Contact after the person ("Núria", then
            # "Núria-1", …) and can pick, for a new one, a numbered name it
            # already holds: 409 on a second Núria (seen on the real office),
            # the same at every retry. So she goes up under a name made unique
            # with our id, and gets her own last name back at once: the office
            # shows `full_name`, rebuilt on save, not the record's name.
            last_name = data.get("last_name") or ""
            tagged = {**data, "last_name": f"{last_name} {str(data[spec.id_field])[:8]}".strip()}
            created = self.client.insert(CONTACT, {"doctype": CONTACT, **tagged})
            self.client.update(CONTACT, created["name"], {"last_name": last_name})
        return created["name"], "created"

    def _write_organization(self, school, payload: dict, state: SyncState) -> tuple[str, str]:
        id_field = f"{FIELD_PREFIX}school_id"
        current = self.client.get(ORGANIZATION, state.svolgo_name) if state.svolgo_name else None
        if current is None:
            found = self.client.find_one(ORGANIZATION, [[id_field, "=", payload[id_field]]])
            if found is None:
                same_name = self.client.find_one(
                    ORGANIZATION, [["organization_name", "=", payload["organization_name"]]], fields=["name", id_field]
                )
                # An organization the office already had under this name is
                # this school — unless it is already another school of ours.
                if same_name is not None and not same_name.get(id_field):
                    found = same_name
            if found is not None:
                current = {"name": found["name"]}

        if current is not None:
            # The name is the organization's key in the office (autoname by
            # organization_name): it is never rewritten from here.
            data = {k: v for k, v in payload.items() if k != "organization_name"}
            self.client.update(ORGANIZATION, current["name"], data)
            return current["name"], "updated"
        try:
            created = self.client.insert(ORGANIZATION, {"doctype": ORGANIZATION, **payload})
        except Conflict:
            # Two schools with one name: the second keeps its slug beside it.
            renamed = {**payload, "organization_name": f"{payload['organization_name']} ({school.slug})"}
            created = self.client.insert(ORGANIZATION, {"doctype": ORGANIZATION, **renamed})
        return created["name"], "created"

    # -------------------------------------------------------------- remove
    def remove(self, spec_key: str, object_id: str) -> str:
        """The record is gone here, so it goes from the office too. Returns
        "deleted", "absent" (the office no longer had it) or "unlinked" (a
        Contact that is still our person in another role keeps living, with
        this role's fields blanked).

        The ledger row is dropped only once the office has let go: a refusal
        (typically a row still linked from another one) is recorded on it,
        and the nightly orphan pass tries again."""
        state = SyncState.objects.filter(spec_key=spec_key, object_id=str(object_id)).first()
        if state is None or not state.svolgo_name:
            if state is not None:
                state.delete()
            return "absent"
        spec = spec_by_key(spec_key)
        try:
            if spec.kind == "module":
                outcome = "deleted" if self.client.delete(spec.target, state.svolgo_name) else "absent"
            elif spec.kind == "contact":
                outcome = self._remove_contact(spec, state.svolgo_name)
            else:
                outcome = self._remove_organization(state.svolgo_name)
        except SvolgoError as exc:
            self._record_error(state, exc)
            raise
        self._names.pop((spec_key, str(object_id)), None)
        state.delete()
        return outcome

    def _remove_contact(self, spec: Spec, name: str) -> str:
        current = self.client.get(CONTACT, name)
        if current is None:
            return "absent"
        # One person can be a teacher and a student here: while another role
        # of ours still holds the Contact, only this role leaves it.
        if any(other.kind == "contact" and other.key != spec.key and current.get(other.id_field)
               for other in specs()):
            blank = {f: None for f in (spec.id_field, *spec.own_fields)}
            blank[spec.role_flag] = 0
            self.client.update(CONTACT, name, blank)
            return "unlinked"
        return "deleted" if self.client.delete(CONTACT, name) else "absent"

    def _remove_organization(self, name: str) -> str:
        # Student.school is SET_NULL: no signal tells the students' Contacts
        # that their school is gone, and their link would block the delete.
        home = f"{FIELD_PREFIX}home_school"
        while True:
            linked = self.client.list(CONTACT, filters=[[home, "=", name]], fields=["name"], limit=200)
            if not linked:
                break
            for row in linked:
                self.client.update(CONTACT, row["name"], {home: None})
        return "deleted" if self.client.delete(ORGANIZATION, name) else "absent"

    def _record_error(self, state: SyncState, exc: Exception) -> None:
        now = timezone.now()
        state.last_error = str(exc)[:4000]
        state.error_at = now
        state.attempts += 1
        state.updated_at = now
        state.save(update_fields=["last_error", "error_at", "attempts", "updated_at"])

    def reconcile(
        self,
        keys: Iterable[str] | None = None,
        *,
        bulk: bool = True,
        limit: int | None = None,
        on_progress: Callable[[SpecStats], None] | None = None,
    ) -> list[SpecStats]:
        """Bring the office in line with this database: send what is new or
        changed, then remove what is gone. In that order: a row that outlived
        a deleted one (its link set to NULL here) must lose that link in the
        office before the deleted one can go."""
        keys = list(keys) if keys else None
        results = self.sync_specs(keys, bulk=bulk, limit=limit, on_progress=on_progress)
        for stats in self.remove_orphans(keys):
            if stats.removed or stats.failed:
                results.append(stats)
                if on_progress:
                    on_progress(stats)
        return results

    def remove_orphans(self, keys: Iterable[str] | None = None) -> list[SpecStats]:
        """Remove from the office every record the ledger holds whose source
        is gone here: deleted while live sync was off, a removal that ran out
        of retries, or a delete no signal saw. Dependants first, so a link
        never blocks its target. In a dry run, only counts."""
        wanted = set(keys) if keys else None
        results = []
        for spec in reversed(specs()):
            if wanted is not None and spec.key not in wanted:
                continue
            stats = SpecStats(spec.key)
            # The ledger is read *before* the table: a record created (and
            # pushed by live sync) in between is then in both, or in neither —
            # never in the ledger alone, which would read as deleted.
            known = list(SyncState.objects.filter(spec_key=spec.key).values_list("object_id", flat=True))
            alive = {str(pk) for pk in spec.model._default_manager.values_list("pk", flat=True)}
            for object_id in [o for o in known if o not in alive]:
                if spec.model._default_manager.filter(pk=object_id).exists():
                    continue  # restored or re-created meanwhile: not ours to remove
                if self.dry_run:
                    stats.removed += 1
                    continue
                try:
                    self.remove(spec.key, object_id)
                    stats.removed += 1
                except SYSTEMIC:
                    raise
                except Exception as exc:  # e.g. the office still links to it
                    stats.failed += 1
                    if len(stats.errors) < 20:
                        stats.errors.append(f"{spec.key}:{object_id}: {exc}")
                    logger.warning("svolgo: remove %s:%s failed: %s", spec.key, object_id, exc)
            results.append(stats)
        return results

    # ----------------------------------------------------------- bulk runs
    def sync_specs(
        self,
        keys: Iterable[str] | None = None,
        *,
        bulk: bool = True,
        limit: int | None = None,
        on_progress: Callable[[SpecStats], None] | None = None,
    ) -> list[SpecStats]:
        """Walk the registry in dependency order and bring every record up to
        date: the first load (`svolgo_backfill`) and the nightly reconcile both
        run this. New rows of our own modules go up 200 at a time
        (`insert_many`, one transaction office-side, one request against the
        limits); everything else is written one record at a time."""
        wanted = set(keys) if keys else None
        self.prime()
        results = []
        for spec in specs():
            if wanted is not None and spec.key not in wanted:
                continue
            stats = self._sync_spec(spec, bulk=bulk, limit=limit)
            results.append(stats)
            if on_progress:
                on_progress(stats)
        return results

    def _sync_spec(self, spec: Spec, *, bulk: bool, limit: int | None) -> SpecStats:
        stats = SpecStats(spec.key)
        states = {s.object_id: s for s in SyncState.objects.filter(spec_key=spec.key)}
        batch: list[tuple[object, dict, str]] = []

        qs = spec.queryset()
        if limit:
            qs = qs[:limit]
        for obj in _prepared(spec, qs.iterator(chunk_size=CHUNK)):
            state = states.get(str(obj.pk))
            try:
                deps_ready = self.dry_run or all(dep is None or self.is_synced(dep) for dep in spec.deps(obj))
                if bulk and spec.kind == "module" and deps_ready and (state is None or not state.svolgo_name):
                    payload = spec.payload(obj, self.links)
                    batch.append((obj, payload, payload_hash(payload)))
                    if len(batch) >= INSERT_MANY_LIMIT:
                        self._flush(spec, batch, stats)
                        batch = []
                    continue
                outcome = self.push(obj)
                setattr(stats, outcome, getattr(stats, outcome) + 1)
            except SYSTEMIC:
                raise
            except Exception as exc:  # one bad record must not stop the load
                stats.failed += 1
                if len(stats.errors) < 20:
                    stats.errors.append(f"{spec.key}:{obj.pk}: {exc}")
                logger.warning("svolgo: %s:%s failed: %s", spec.key, obj.pk, exc)
        if batch:
            self._flush(spec, batch, stats)
        return stats

    def _flush(self, spec: Spec, batch: list[tuple[object, dict, str]], stats: SpecStats) -> None:
        if self.dry_run:
            stats.created += len(batch)
            return
        docs = [{"doctype": spec.target, **payload} for _obj, payload, _digest in batch]
        try:
            self.client.insert_many(docs)
        except SYSTEMIC:
            raise
        except SvolgoError as exc:
            # One refused doc rolls back the whole request: write them one by
            # one, so only the refused one fails (and says why).
            logger.info("svolgo: insert_many of %s refused (%s); writing one by one", spec.key, exc)
            for obj, _payload, _digest in batch:
                try:
                    outcome = self.push(obj)
                    setattr(stats, outcome, getattr(stats, outcome) + 1)
                except SYSTEMIC:
                    raise
                except Exception as one_exc:
                    stats.failed += 1
                    if len(stats.errors) < 20:
                        stats.errors.append(f"{spec.key}:{obj.pk}: {one_exc}")
            return
        now = timezone.now()
        rows = [
            SyncState(spec_key=spec.key, object_id=str(obj.pk), svolgo_doctype=spec.target,
                      svolgo_name=str(obj.pk), payload_hash=digest, synced_at=now, updated_at=now)
            for obj, _payload, digest in batch
        ]
        SyncState.objects.bulk_create(
            rows,
            update_conflicts=True,
            unique_fields=["spec_key", "object_id"],
            update_fields=["svolgo_doctype", "svolgo_name", "payload_hash", "synced_at", "updated_at",
                           "last_error", "error_at", "attempts"],
        )
        for obj, _payload, _digest in batch:
            self._names[(spec.key, str(obj.pk))] = str(obj.pk)
        stats.created += len(batch)


def _prepared(spec: Spec, objs):
    """The records of a bulk run, each chunk first through `spec.prepare`
    (what its payloads need computed in one go), in the same order."""
    if spec.prepare is None:
        yield from objs
        return
    objs = iter(objs)
    while chunk := list(islice(objs, CHUNK)):
        try:
            spec.prepare(chunk)
        except Exception:
            # Not the end of the run: each record then prepares itself, and
            # the one that cannot fails alone, like any other bad record.
            logger.exception("svolgo: preparing %d %s record(s) failed; building them one by one", len(chunk), spec.key)
        yield from chunk


def _contact_channels(current: dict | None, email: str, phone: str) -> dict:
    """A Contact's e-mail and phone are child tables; the flat `email_id` /
    `mobile_no` are derived from them, and a write that sets only the flat
    field comes back empty with no error (INTEGRATING.md § 5). Keep every row
    the office already has, add ours, make ours the primary one."""
    out: dict = {}
    if email:
        rows = [{"email_id": r.get("email_id"), "is_primary": 0}
                for r in (current or {}).get("email_ids") or [] if r.get("email_id")]
        if not any((r["email_id"] or "").lower() == email for r in rows):
            rows.append({"email_id": email, "is_primary": 0})
        for r in rows:
            r["is_primary"] = 1 if (r["email_id"] or "").lower() == email else 0
        out["email_ids"] = rows
        out["email_id"] = email
    if phone:
        rows = [{"phone": r.get("phone"), "is_primary_mobile_no": 0, "is_primary_phone": r.get("is_primary_phone", 0)}
                for r in (current or {}).get("phone_nos") or [] if r.get("phone")]
        if not any(r["phone"] == phone for r in rows):
            rows.append({"phone": phone, "is_primary_mobile_no": 0, "is_primary_phone": 0})
        for r in rows:
            r["is_primary_mobile_no"] = 1 if r["phone"] == phone else 0
        out["phone_nos"] = rows
        out["mobile_no"] = phone
    return out
