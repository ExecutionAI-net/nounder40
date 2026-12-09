"""What a lesson is paid at, frozen once the lesson has been held.

Reports › Lessons, the Compensation pages and the mirror into the Svolgo
office compute a lesson's room cost and teacher's fee on every read, from the
room and the compensation plan AS THEY ARE NOW. So raising a room's cost, or
a plan's base fee, rewrote every month already closed (Carlo, 2026-12-09:
"the values must freeze"). This module keeps, on the lesson itself
(`Lesson.terms_snapshot`), the terms it was held at:

- **the room**: its id, name and cost;
- **the plan**: which one paid the lesson (its own, else the teacher's at the
  school) and its terms for the lesson's type -- base fee, bonus per student,
  the two thresholds. The TERMS are frozen, not the amount: a roll call
  corrected later still moves the fee, at the terms of then.

**When.** Not on a timer: the moment before something that would move them.
A room, a plan, a plan's per-type rate or a teacher's link to a school about
to be saved or deleted first freezes every lesson of that school already
started and not frozen yet (catalog/signals.py). Until then nothing is stored
and the live values are the right ones, so a read needs no snapshot to be
correct, and a deploy has nothing to backfill.

**A lesson with no plan** is not frozen on that side (no `plan` key): a
school that sets its plans up after the first lessons still sees them paid.
It freezes at the first change after it has one.

**Corrections.** Editing the lesson itself (its room, teacher, type or plan)
is a correction of that lesson: the snapshot is dropped and the lesson reads
the current values again (`before_lesson_save`; the bulk edits of a course's
timetable clear it by hand, they bypass signals). A wrong room cost or fee
typed in for a whole period is fixed with `freeze_held_lessons(force=True)`:
Reports › Lessons → "recalculate at current values".

Readers: `room_of` and `plan_of`, used by commerce/lesson_figures (the page
and the office) and teachers/services.compensation_rows (the payout).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, time, timedelta
from decimal import Decimal

from django.db.models import Q
from django.utils import timezone

# A change of any of these on a lesson is a correction of what it is paid at
RATE_FIELDS = ("room_id", "teacher_id", "no_teacher", "lesson_type_id", "compensation_plan_id")
_SLOT_FIELDS = ("date", "start_time")
# The names a save's `update_fields` may use for them
WATCHED = frozenset(RATE_FIELDS + _SLOT_FIELDS + ("room", "teacher", "lesson_type", "compensation_plan"))

CLEARED = {"terms_snapshot": None, "terms_frozen_at": None}


@dataclass(frozen=True)
class FrozenPlan:
    """A compensation plan's terms as a lesson was held at them. Stands in
    for a CompensationPlan wherever a fee is computed or the plan is named;
    its base fee and bonus are already the ones of the lesson's type, so no
    per-type rate applies on top (teachers/services.compute_lesson_fee)."""

    id: str
    name: str
    base_fee: Decimal
    bonus_threshold: int | None
    bonus_per_student: Decimal | None
    bonus_max_threshold: Decimal | None

    frozen = True

    @property
    def pk(self) -> str:
        return self.id


def _same(value) -> str:
    return "" if value is None or value is False else str(value)


def _dec(value) -> Decimal | None:
    return Decimal(value) if value is not None else None


def is_frozen_plan(plan) -> bool:
    return bool(getattr(plan, "frozen", False))


def room_of(lesson) -> tuple[str | None, Decimal]:
    """(room key, cost) the lesson pays: the frozen ones, else the room's own.
    (None, 0) without a room. A frozen room outlives the room's deletion."""
    snapshot = lesson.terms_snapshot
    if snapshot and "room" in snapshot:
        room = snapshot["room"]
        return (room["id"], Decimal(room["cost"])) if room else (None, Decimal(0))
    if lesson.room_id:
        return str(lesson.room_id), lesson.room.cost or Decimal(0)
    return None, Decimal(0)


def plan_of(lesson, live):
    """The plan that pays the lesson: the frozen terms when there are some
    (None: frozen as explicitly unpaid), else `live` -- what the caller
    resolved from the lesson and the teacher's link as they are now."""
    snapshot = lesson.terms_snapshot
    if snapshot and "plan" in snapshot:
        plan = snapshot["plan"]
        if plan is None:
            return None
        return FrozenPlan(
            id=plan["id"], name=plan["name"], base_fee=Decimal(plan["base_fee"]),
            bonus_threshold=plan["bonus_threshold"], bonus_per_student=_dec(plan["bonus_per_student"]),
            bonus_max_threshold=_dec(plan["bonus_max_threshold"]),
        )
    return live


def _plan_terms(plan, rate) -> dict:
    """The plan's terms for one lesson type: the per-type rate already
    applied, exactly as compute_lesson_fee reads it."""
    base_fee = rate.base_fee if rate else plan.base_fee
    bonus = rate.bonus_per_student if rate and rate.bonus_per_student is not None else plan.bonus_per_student
    return {
        "id": str(plan.id), "name": plan.name, "base_fee": str(base_fee),
        "bonus_threshold": plan.bonus_threshold,
        "bonus_per_student": str(bonus) if bonus is not None else None,
        "bonus_max_threshold": str(plan.bonus_max_threshold) if plan.bonus_max_threshold is not None else None,
    }


def freeze_held_lessons(school_id, *, start=None, end=None, force=False, now=None) -> int:
    """Freeze the terms of this school's lessons that have started and are
    not frozen yet -- also the plan of those frozen while they had none.
    `force` rewrites the snapshot of every held lesson of `start`..`end` at
    the current values (the school's "recalculate"). Returns how many lessons
    were written. No signal is sent: the numbers a lesson shows do not move
    by being frozen."""
    from bookings.services import _lesson_datetime
    from teachers.models import CompensationPlanRate, TeacherSchool

    from .models import Lesson

    now = now or timezone.now()
    # Started, in the school's own time: the day bound is only a coarse cut
    lessons = Lesson.objects.filter(school_id=school_id, date__lte=(now + timedelta(days=1)).date())
    if start:
        lessons = lessons.filter(date__gte=start)
    if end:
        lessons = lessons.filter(date__lte=end)
    if not force:
        lessons = lessons.filter(Q(terms_snapshot__isnull=True) | ~Q(terms_snapshot__has_key="plan"))
    lessons = [
        lesson for lesson in lessons.select_related("school", "room", "compensation_plan")
        if _lesson_datetime(lesson) <= now
    ]
    if not lessons:
        return 0

    link_plan = {
        link.teacher_id: link.compensation_plan
        for link in TeacherSchool.objects.filter(
            school_id=school_id, teacher_id__in={lesson.teacher_id for lesson in lessons if lesson.teacher_id},
        ).select_related("compensation_plan")
    }
    live_plan = {
        lesson.id: None if lesson.no_teacher else lesson.compensation_plan or link_plan.get(lesson.teacher_id)
        for lesson in lessons
    }
    rates = {
        (rate.plan_id, rate.lesson_type_id): rate
        for rate in CompensationPlanRate.objects.filter(plan_id__in={plan.id for plan in live_plan.values() if plan})
    }

    changed = []
    for lesson in lessons:
        snapshot = {} if force else dict(lesson.terms_snapshot or {})
        if "room" not in snapshot:
            snapshot["room"] = (
                {"id": str(lesson.room_id), "name": lesson.room.name, "cost": str(lesson.room.cost or 0)}
                if lesson.room_id else None
            )
        if "plan" not in snapshot:
            plan = live_plan[lesson.id]
            if lesson.no_teacher:
                snapshot["plan"] = None  # explicitly nobody: no fee, whatever comes later
            elif plan is not None:
                snapshot["plan"] = _plan_terms(plan, rates.get((plan.id, lesson.lesson_type_id)))
        if snapshot != lesson.terms_snapshot:
            lesson.terms_snapshot = snapshot
            lesson.terms_frozen_at = now
            changed.append(lesson)
    Lesson.objects.bulk_update(changed, ["terms_snapshot", "terms_frozen_at"], batch_size=500)
    return len(changed)


def before_lesson_save(sender, instance, raw=False, update_fields=None, **kwargs):
    """A frozen lesson whose room, teacher, type or plan is edited -- or that
    is moved to a time still ahead -- is being corrected: drop its snapshot,
    it reads the current values again and freezes at the next change."""
    if raw or instance._state.adding:
        return
    if update_fields is not None and WATCHED.isdisjoint(update_fields):
        return
    # Loaded and not frozen: nothing to drop, and no read (most saves)
    if "terms_snapshot" in instance.__dict__ and instance.terms_snapshot is None:
        return
    was = (
        sender._base_manager.filter(pk=instance.pk, terms_snapshot__isnull=False)
        .values(*RATE_FIELDS, *_SLOT_FIELDS).first()
    )
    if was is None:
        return
    # An id may have been assigned as text: compare what it says, not its type
    corrected = any(_same(was[name]) != _same(getattr(instance, name)) for name in RATE_FIELDS)
    if (
        not corrected
        and isinstance(instance.date, date) and isinstance(instance.start_time, time)
        and (was["date"], was["start_time"]) != (instance.date, instance.start_time)
    ):
        from bookings.services import _lesson_datetime

        corrected = _lesson_datetime(instance) > timezone.now()
    if corrected:
        sender._base_manager.filter(pk=instance.pk).update(**CLEARED)
        instance.terms_snapshot = None
        instance.terms_frozen_at = None
