"""Queue a mirror write whenever a mirrored record is saved or deleted.

Nothing is queued while the mirror is off (`SVOLGO_SYNC_ENABLED` / missing
credentials), during fixture loading (`raw`), or before the transaction
commits: `transaction.on_commit` drops the write if the save rolls back.
"""

from django.db import models, transaction
from django.db.models.signals import post_delete, post_save, pre_delete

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


def before_delete(sender, instance, **kwargs):
    """Rows that outlive the deleted one with their link set to NULL get no
    signal (Django does it with one UPDATE), yet in the office they still
    point at it, and that link would block its removal. Send them again: by
    the time the task runs, the transaction has committed and the link is
    gone here too. The removal itself retries until they have gone up."""
    if not is_enabled():
        return
    # include_hidden: Student.school is `related_name="+"` (what Django's own
    # delete Collector walks too).
    for rel in sender._meta.get_fields(include_hidden=True):
        if not (rel.auto_created and not rel.concrete and (rel.one_to_many or rel.one_to_one)):
            continue
        if rel.on_delete is not models.SET_NULL:
            continue
        spec = spec_for_model(rel.related_model)
        if spec is None:
            continue
        survivors = rel.related_model._default_manager.filter(**{rel.field.name: instance})
        for pk in survivors.values_list("pk", flat=True).iterator(chunk_size=2000):
            _queue_push(spec.key, pk)


def on_attendance_change(sender, instance, raw=False, **kwargs):
    """Attendance is mirrored on its Booking (status, burns credit, marked at)."""
    if raw or not is_enabled() or not instance.booking_id:
        return
    _queue_push("booking", instance.booking_id)


def connect() -> None:
    for spec in specs():
        post_save.connect(on_save, sender=spec.model, dispatch_uid=f"svolgo.save.{spec.key}")
        post_delete.connect(on_delete, sender=spec.model, dispatch_uid=f"svolgo.delete.{spec.key}")
        pre_delete.connect(before_delete, sender=spec.model, dispatch_uid=f"svolgo.pre_delete.{spec.key}")
    post_save.connect(on_attendance_change, sender="bookings.Attendance", dispatch_uid="svolgo.attendance.save")
    post_delete.connect(on_attendance_change, sender="bookings.Attendance", dispatch_uid="svolgo.attendance.delete")
