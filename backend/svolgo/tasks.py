"""Celery side of the mirror.

A change here is queued *after* its transaction commits (signals.py), like
every e-mail of this platform: a rolled-back save must never reach the office.
One record is written under a Redis lock of its own, so two quick saves of the
same booking cannot race each other into the office. What fails for a reason
that may pass — the office busy or down, a row still linked from another one
being deleted — is retried here; what fails on the record itself stays in
`SyncState.last_error` and is tried again by the nightly reconcile, whose
payload comparison sends it again because its hash was never recorded.
"""

import logging
from contextlib import contextmanager

from celery import shared_task
from django.core.cache import cache

from .client import SvolgoError, Unavailable, ValidationFailed
from .registry import spec_by_key
from .services import Syncer, get_client, is_enabled

logger = logging.getLogger(__name__)

LOCK_TIMEOUT = 300
RECONCILE_LOCK_TIMEOUT = 6 * 3600
# A lesson's figures move with every booking and every mark of a roll call:
# they are sent once this many seconds after the first change (signals.py).
LESSON_REFRESH_DELAY = 30


class Busy(Exception):
    pass


@contextmanager
def _lock(name: str, *, timeout: int, blocking_timeout: float | None):
    """`blocking_timeout=None` means do not wait at all."""
    lock = cache.lock(f"svolgo:lock:{name}", timeout=timeout)
    acquired = lock.acquire(blocking=False) if blocking_timeout is None else lock.acquire(
        blocking=True, blocking_timeout=blocking_timeout
    )
    if not acquired:
        raise Busy(name)
    try:
        yield
    finally:
        try:
            lock.release()
        except Exception:  # expired meanwhile: nothing left to release
            pass


@shared_task(bind=True, max_retries=8, default_retry_delay=60, ignore_result=True)
def push_record_task(self, spec_key: str, object_id: str):
    if not is_enabled():
        return
    spec = spec_by_key(spec_key)
    obj = spec.queryset().filter(pk=object_id).first()
    if obj is None:  # deleted before the worker got to it: remove_record_task has it
        return
    try:
        with _lock(f"{spec_key}:{object_id}", timeout=LOCK_TIMEOUT, blocking_timeout=60):
            Syncer(get_client()).push(obj)
    except (Busy, Unavailable) as exc:
        raise self.retry(exc=exc, countdown=min(60 * 2**self.request.retries, 3600))
    except SvolgoError as exc:
        logger.warning("svolgo: push %s:%s refused: %s", spec_key, object_id, exc)


@shared_task(bind=True, max_retries=10, default_retry_delay=120, ignore_result=True)
def remove_record_task(self, spec_key: str, object_id: str):
    if not is_enabled():
        return
    try:
        with _lock(f"{spec_key}:{object_id}", timeout=LOCK_TIMEOUT, blocking_timeout=60):
            Syncer(get_client()).remove(spec_key, object_id)
    except ValidationFailed as exc:
        if exc.is_link_exists:
            # A lesson still has its bookings in the office: they are being
            # removed by their own tasks; try again once they are gone.
            raise self.retry(exc=exc, countdown=120)
        logger.warning("svolgo: remove %s:%s refused: %s", spec_key, object_id, exc)
    except (Busy, Unavailable) as exc:
        raise self.retry(exc=exc, countdown=min(60 * 2**self.request.retries, 3600))
    except SvolgoError as exc:
        logger.warning("svolgo: remove %s:%s refused: %s", spec_key, object_id, exc)


@shared_task(ignore_result=True)
def refresh_lesson_task(lesson_id: str | None = None, slot: list | None = None, skip: str | None = None):
    """A lesson's figures moved without the lesson itself being saved -- a
    booking, a roll call, a pin, a change on a concurrent lesson: send it
    again, and with it the lessons concurrent with it (the lead of a pinned
    set is paid on the students of every member). `slot` = [school_id,
    teacher_id, date, start_time] as strings, for a lesson that is gone or a
    pin; `skip`: the lesson whose own save already sent it."""
    if not is_enabled():
        return
    from datetime import date, time

    from .lesson_figures import concurrent_lesson_ids

    where = (slot[0], slot[1], date.fromisoformat(slot[2]), time.fromisoformat(slot[3])) if slot else None
    for pk in concurrent_lesson_ids(lesson_id=lesson_id, slot=where):
        if str(pk) != skip:
            push_record_task.delay("lesson", str(pk))


@shared_task(ignore_result=True)
def reconcile_task():
    """Nightly: compare every record with what the office was last sent and
    send what differs, then remove from the office what is gone here. Catches
    what no signal saw (`QuerySet.update`, a worker that was down, a refusal
    since fixed, a removal that ran out of retries)."""
    if not is_enabled():
        return
    try:
        with _lock("reconcile", timeout=RECONCILE_LOCK_TIMEOUT, blocking_timeout=None):
            for stats in Syncer(get_client()).reconcile(bulk=True):
                logger.info("svolgo reconcile: %s", stats.line())
                for error in stats.errors:
                    logger.warning("svolgo reconcile: %s", error)
    except Busy:
        logger.info("svolgo reconcile: a previous run is still going")
