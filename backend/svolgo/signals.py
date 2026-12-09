"""Queue a mirror write whenever a mirrored record is saved or deleted.

Nothing is queued while the mirror is off (`SVOLGO_SYNC_ENABLED` / missing
credentials), during fixture loading (`raw`), or before the transaction
commits: `transaction.on_commit` drops the write if the save rolls back.

A Lesson also carries figures computed from other records (lesson_figures.py):
a booking, a roll call or a pin moves them without the lesson being saved, so
those queue the lesson too -- once per burst, not once per mark. What only
moves them rarely (a room's cost, a plan's fees, the plan a teacher is on, a
plan deleted, the price of a package) is left to the nightly reconcile, which
sends every lesson whose payload differs: these touch every lesson a teacher
ever gave, too many to send one by one in the middle of the day.
"""

from django.core.cache import cache
from django.db import models, transaction
from django.db.models.signals import post_delete, post_save, pre_delete, pre_save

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


def _queue_lesson_refresh(*, lesson_id=None, slot=None, skip=None) -> None:
    """Queue `tasks.refresh_lesson_task` LESSON_REFRESH_DELAY seconds from
    now, once per burst: a roll call marks a dozen students in a row, and the
    office needs the lesson as it is at the end, not a write per mark. The
    marker lapses just before the task runs, so a change that found it set is
    always older than the read that sends the lesson."""
    from .tasks import LESSON_REFRESH_DELAY, refresh_lesson_task

    lesson_id = str(lesson_id) if lesson_id else None
    skip = str(skip) if skip else None
    marker = f"svolgo:lesson-refresh:{lesson_id or ''}:{'|'.join(slot or [])}:{skip or ''}"

    def queue():
        try:
            first = cache.add(marker, 1, timeout=LESSON_REFRESH_DELAY - 2)
        except Exception:  # no cache: send it anyway, one task per change
            first = True
        if first:
            refresh_lesson_task.apply_async((lesson_id, slot, skip), countdown=LESSON_REFRESH_DELAY)

    transaction.on_commit(queue)


# What places a lesson among its concurrent ones
SLOT_FIELDS = frozenset({"school", "school_id", "teacher", "teacher_id", "date", "start_time"})
SLOT_BEFORE = "_svolgo_slot_before"


def _iso(value) -> str:
    # A model built from strings keeps them until it is read back: a receiver
    # must not be what breaks that save.
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def _slot(obj) -> list | None:
    """[school, teacher, date, start time] of a lesson or of a pin, as the
    task takes it; None without a teacher (nothing is concurrent with it)."""
    if not obj.teacher_id:
        return None
    return [str(obj.school_id), str(obj.teacher_id), _iso(obj.date), _iso(obj.start_time)]


def on_lesson_figures_change(sender, instance, raw=False, **kwargs):
    """A Booking or an Attendance row saved or deleted: its lesson's counts,
    revenue and fee."""
    if raw or not is_enabled() or not instance.lesson_id:
        return
    _queue_lesson_refresh(lesson_id=instance.lesson_id)


def before_lesson_save(sender, instance, raw=False, update_fields=None, **kwargs):
    """Where the lesson stood before this save. Moved to another day, time or
    teacher, it leaves its concurrent lessons behind: they are a set no more,
    and their figures change as much as its own. One small read -- none when
    the save names its fields and none of them places the lesson (a booking
    saving `current_bookings`)."""
    instance.__dict__.pop(SLOT_BEFORE, None)
    if raw or instance._state.adding or not is_enabled():
        return
    if update_fields is not None and SLOT_FIELDS.isdisjoint(update_fields):
        return
    was = sender._base_manager.filter(pk=instance.pk).only("school_id", "teacher_id", "date", "start_time").first()
    if was is not None:
        instance.__dict__[SLOT_BEFORE] = _slot(was)


def on_lesson_change(sender, instance, raw=False, **kwargs):
    """A lesson saved or deleted: the lessons concurrent with it, where it is
    now and where it was before the save (itself is sent by on_save / removed
    by on_delete)."""
    before = instance.__dict__.pop(SLOT_BEFORE, None)
    if raw or not is_enabled():
        return
    slot = _slot(instance)
    for where in (slot, None if before == slot else before):
        if where:
            _queue_lesson_refresh(slot=where, skip=instance.pk)


def on_pin_change(sender, instance, raw=False, **kwargs):
    """A set of concurrent lessons pinned or unpinned: the fee and the rooms
    move between its lessons."""
    slot = None if raw or not is_enabled() else _slot(instance)
    if slot:
        _queue_lesson_refresh(slot=slot)


def on_payment_change(sender, instance, raw=False, **kwargs):
    """A payment saved or deleted: the first-purchase badge of the student's
    other payments at that school may move with it (her first one refunded,
    a sale typed by hand with an earlier date). They are sent again; one whose
    badge did not move is skipped by its unchanged payload."""
    if raw or not is_enabled() or not instance.student_id:
        return
    pk, school_id, student_id = instance.pk, instance.school_id, instance.student_id

    def queue():
        from .tasks import push_record_task

        others = sender._default_manager.filter(school_id=school_id, student_id=student_id).exclude(pk=pk)
        for other in others.values_list("pk", flat=True):
            push_record_task.delay("payment", str(other))

    transaction.on_commit(queue)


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
    # A payment's first-purchase badge follows the student's other payments
    post_save.connect(on_payment_change, sender="commerce.Transaction", dispatch_uid="svolgo.first_purchase.save")
    post_delete.connect(on_payment_change, sender="commerce.Transaction", dispatch_uid="svolgo.first_purchase.delete")
    # A lesson's figures (lesson_figures.py) follow records other than the lesson
    for label in ("bookings.Booking", "bookings.Attendance"):
        post_save.connect(on_lesson_figures_change, sender=label, dispatch_uid=f"svolgo.figures.save.{label}")
        post_delete.connect(on_lesson_figures_change, sender=label, dispatch_uid=f"svolgo.figures.delete.{label}")
    pre_save.connect(before_lesson_save, sender="catalog.Lesson", dispatch_uid="svolgo.figures.lesson.pre_save")
    post_save.connect(on_lesson_change, sender="catalog.Lesson", dispatch_uid="svolgo.figures.lesson.save")
    post_delete.connect(on_lesson_change, sender="catalog.Lesson", dispatch_uid="svolgo.figures.lesson.delete")
    post_save.connect(on_pin_change, sender="catalog.ConcurrentLessonGroup", dispatch_uid="svolgo.figures.pin.save")
    post_delete.connect(on_pin_change, sender="catalog.ConcurrentLessonGroup",
                        dispatch_uid="svolgo.figures.pin.delete")
