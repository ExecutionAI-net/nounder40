"""The money and attendance figures a Lesson carries in the office.

Reports › Lessons computes them on every load and stores nothing
(commerce/lesson_figures), so a field-by-field mirror had none of them: the
office saw a lesson's date and room and could not do its accounts. They are
computed here, with the same rules, for the lessons about to be sent.

One difference from the page, and it is on purpose. The page can show a set
of concurrent lessons (the class in the room and its Zoom stream) as ONE row;
the office holds one record per lesson and adds them up. So here:

- a set the school **pinned** (catalog.ConcurrentLessonGroup -- the payout
  follows it, teachers/services.compensation_rows) is paid once: the fee goes
  on the lead lesson and is 0 on the others, and a room is charged to the
  first lesson that uses it. The records of the set add up to the page's
  merged row;
- a set that is **not pinned** stays as the payout sees it: every lesson with
  its own fee and its own room.

Everything else is the page's: a cancelled lesson pays no compensation and
still pays its room, and profit = revenue − room − compensation on every
record, so on any sum the office makes of them.
"""

from __future__ import annotations

from dataclasses import dataclass

ATTR = "_svolgo_figures"


@dataclass
class Sent:
    plan: object | None  # the CompensationPlan that pays the lesson
    room_cost: float | None
    compensation_fee: float | None
    revenue: float
    revenue_incomplete: bool
    profit: float | None
    attended: int
    no_shows: int
    cancelled_bookings: int
    is_estimate: bool
    pinned_set: bool  # counted as one with its concurrent lessons


def _slot(lesson) -> tuple:
    return (lesson.school_id, lesson.teacher_id, lesson.date, lesson.start_time)


def _pinned_sets(lessons) -> list[list]:
    """The pinned sets these lessons belong to, each with ALL its members --
    also the ones this call was not given, which the one fee needs."""
    from catalog.models import ConcurrentLessonGroup, Lesson
    from commerce.lesson_figures import LESSON_RELATED

    slots = {_slot(lesson) for lesson in lessons if lesson.teacher_id}
    if not slots:
        return []
    narrow = dict(
        school_id__in={s[0] for s in slots}, teacher_id__in={s[1] for s in slots}, date__in={s[2] for s in slots},
    )
    pinned = slots & set(
        ConcurrentLessonGroup.objects.filter(**narrow).values_list("school_id", "teacher_id", "date", "start_time")
    )
    if not pinned:
        return []
    given = {lesson.pk: lesson for lesson in lessons}
    sets: dict = {}
    for member in Lesson.objects.filter(
        school_id__in={s[0] for s in pinned}, teacher_id__in={s[1] for s in pinned},
        date__in={s[2] for s in pinned}, start_time__in={s[3] for s in pinned},
    ).select_related(*LESSON_RELATED):
        if _slot(member) in pinned:
            sets.setdefault(_slot(member), []).append(given.get(member.pk, member))
    # A pin left with one lesson (its twin deleted or moved) merges nothing
    return [members for members in sets.values() if len(members) > 1]


def compute(lessons) -> dict:
    """lesson pk -> Sent, in a fixed number of queries for any number of lessons."""
    from commerce.lesson_figures import lesson_figures, lesson_profit

    lessons = list(lessons)
    sets = _pinned_sets(lessons)
    everyone = {lesson.pk: lesson for lesson in lessons}
    for members in sets:
        for member in members:
            everyone.setdefault(member.pk, member)
    figures = lesson_figures(everyone.values())

    out: dict = {}
    for lesson in everyone.values():
        fig = figures[lesson.pk]
        held = lesson.status != "cancelled"
        out[lesson.pk] = Sent(
            plan=fig.plan if held else None,
            room_cost=fig.room_cost if fig.room_key else None,
            compensation_fee=fig.compensation_fee,  # already None on a cancelled lesson
            revenue=fig.revenue,
            revenue_incomplete=fig.revenue_warning,
            profit=fig.profit,
            attended=fig.attended,
            no_shows=fig.no_shows,
            cancelled_bookings=fig.cancelled,
            is_estimate=fig.is_future and held,
            pinned_set=False,
        )

    for members in sets:
        unit = figures.concurrent_set(members)
        charged_rooms: set = set()
        for member in unit.members:  # the lead first
            sent = out[member.pk]
            sent.pinned_set = True
            cancelled = member.status == "cancelled"
            if not cancelled:  # a cancelled member has no plan and no fee already
                sent.plan = unit.plan
                if unit.compensation_fee is None:
                    sent.compensation_fee = None
                else:
                    sent.compensation_fee = unit.compensation_fee if member is unit.lead else 0.0
            room_key = figures[member.pk].room_key
            if room_key:
                sent.room_cost = 0.0 if room_key in charged_rooms else figures[member.pk].room_cost
                charged_rooms.add(room_key)
            sent.profit = lesson_profit(
                sent.revenue, float(sent.room_cost or 0), sent.compensation_fee, cancelled=cancelled,
            )
    _link_frozen_plans(out)
    return out


def _link_frozen_plans(out: dict) -> None:
    """A lesson already held is paid at frozen terms (catalog/lesson_terms):
    its figures are computed on them, but the office links a Lesson to the
    Compensation Plan RECORD. Point each at the plan as it stands -- none
    once the plan is deleted. One query, and only when some are frozen."""
    from uuid import UUID

    from catalog.lesson_terms import is_frozen_plan
    from teachers.models import CompensationPlan

    frozen = {sent.plan.id for sent in out.values() if is_frozen_plan(sent.plan)}
    if not frozen:
        return
    records = CompensationPlan.objects.in_bulk([UUID(plan_id) for plan_id in frozen])
    for sent in out.values():
        if is_frozen_plan(sent.plan):
            sent.plan = records.get(UUID(sent.plan.id))


def prepare(lessons) -> None:
    """Compute a whole batch at once and leave each lesson its figures: the
    bulk runs (first load, nightly reconcile) call this per chunk, so a
    lesson's payload costs no query of its own."""
    lessons = list(lessons)
    computed = compute(lessons)
    for lesson in lessons:
        setattr(lesson, ATTR, computed[lesson.pk])


def figures_of(lesson) -> Sent:
    """The figures of one lesson: the batch's when it went through `prepare`,
    else computed now (a single push)."""
    sent = getattr(lesson, ATTR, None)
    if sent is None:
        prepare([lesson])
        sent = getattr(lesson, ATTR)
    return sent


def concurrent_lesson_ids(*, lesson_id=None, slot=None) -> list:
    """The lesson and the lessons concurrent with it (same school, teacher,
    day and start time): a change on one moves the figures of the others when
    the set is pinned -- the lead's fee counts the students of every member.
    `slot` = (school_id, teacher_id, date, start_time), for a lesson that is
    gone or a pin that names no lesson."""
    from catalog.models import Lesson

    ids: list = []
    if lesson_id is not None:
        row = Lesson.objects.filter(pk=lesson_id).values_list(
            "pk", "school_id", "teacher_id", "date", "start_time"
        ).first()
        if row is not None:
            ids.append(row[0])
            slot = slot or row[1:]
    if slot and slot[1]:
        school_id, teacher_id, day, start_time = slot
        for pk in Lesson.objects.filter(
            school_id=school_id, teacher_id=teacher_id, date=day, start_time=start_time
        ).values_list("pk", flat=True):
            if pk not in ids:
                ids.append(pk)
    return ids
