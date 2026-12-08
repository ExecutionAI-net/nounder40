"""Queue a mirror write whenever a mirrored record is saved or deleted.

Nothing is queued while the mirror is off (`SVOLGO_SYNC_ENABLED` / missing
credentials), during fixture loading (`raw`), or before the transaction
commits: `transaction.on_commit` drops the write if the save rolls back.
"""

from django.db import transaction
from django.db.models.signals import post_delete, post_save

from .registry import spec_for_model, specs
from .services import is_enabled


def _queue_push(spec_key: str, pk) -> None:
    from .tasks import push_record_task

    object_id = str(pk)
    transaction.on_commit(lambda: push_record_task.delay(spec_key, object_id))


def _queue_remove(spec_key: str, pk) -> None:
    from .tasks import remove_record_task

    object_id = str(pk)
    transaction.on_commit(lambda: remove_record_task.delay(spec_key, object_id))


def on_save(sender, instance, raw=False, **kwargs):
    if raw or not is_enabled():
        return
    spec = spec_for_model(sender)
    if spec is not None:
        _queue_push(spec.key, instance.pk)


def on_delete(sender, instance, **kwargs):
    if not is_enabled():
        return
    spec = spec_for_model(sender)
    if spec is not None:
        _queue_remove(spec.key, instance.pk)


def on_attendance_change(sender, instance, raw=False, **kwargs):
    """Attendance is mirrored on its Booking (status, burns credit, marked at)."""
    if raw or not is_enabled() or not instance.booking_id:
        return
    _queue_push("booking", instance.booking_id)


def connect() -> None:
    for spec in specs():
        post_save.connect(on_save, sender=spec.model, dispatch_uid=f"svolgo.save.{spec.key}")
        post_delete.connect(on_delete, sender=spec.model, dispatch_uid=f"svolgo.delete.{spec.key}")
    post_save.connect(on_attendance_change, sender="bookings.Attendance", dispatch_uid="svolgo.attendance.save")
    post_delete.connect(on_attendance_change, sender="bookings.Attendance", dispatch_uid="svolgo.attendance.delete")
