"""What a lesson cost and what it brought in: the numbers of Reports › Lessons.

They are computed, never stored, and two readers must get the same answer:
the Reports page (commerce/report_views.SchoolReportsDetailedView) and the
mirror into the Svolgo office (svolgo/lesson_figures), where the school does
its accounts on them. So the rules live here, once:

- **Compensation**: the plan of the lesson's own timetable row, else the
  teacher's plan at that school; none for a lesson explicitly without a
  teacher. Computed on the students present -- on those booked so far for a
  lesson still ahead (an estimate). A cancelled lesson pays nothing.
- **Revenue** (rule A, decided with Carlo): the value of a credit is the
  price really paid for the package it came from ÷ that package's credits.
  Every credit CONSUMED counts (present, no-show, cancelled too late to be
  refunded); a refunded one does not; free lessons and gifts are worth 0.
  A credit of an unlimited package has no value that can be told: it is left
  out and the lesson says so (`revenue_warning`).
- **Room**: a lesson that has a room pays it, cancelled or not (Carlo,
  2026-12-08). A school that does not want it counted deletes the lesson or
  takes the room off it; while the lesson stands with its room, it counts.
- **Profit**: revenue − room − compensation, on every lesson (`lesson_profit`).
- **Frozen terms** (Carlo, 2026-12-09): a lesson already held is paid at the
  room cost and the plan terms it was held at, not at today's -- a room or a
  plan edited later moves the lessons still ahead only
  (catalog/lesson_terms.py). `LessonFigures.plan` is then a `FrozenPlan`.
- **A set of concurrent lessons** (the class in the room and its Zoom stream:
  same day, same start time, same teacher) is one hour of work when read
  together: one fee, the lead lesson's plan on the students of every member,
  and each room paid once (`Figures.concurrent_set`).

A fixed number of queries however many lessons are asked for.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from django.db.models import Count

# What a lesson must come with, so that nothing here costs a query per lesson
LESSON_RELATED = ("room", "compensation_plan")


@dataclass
class LessonFigures:
    plan: object | None  # the CompensationPlan that pays the lesson
    compensation_fee: float | None  # None: no plan, or the lesson is cancelled
    revenue: float
    revenue_warning: bool  # a credit of an unlimited package is not in `revenue`
    room_cost: float  # what the profit subtracts: 0.0 without a room
    room_key: str | None  # which room is paid (frozen, it outlives the room): None without one
    profit: float | None  # None: cancelled, with no room and no revenue to count
    attended: int
    no_shows: int
    cancelled: int  # bookings cancelled, not the lesson
    is_future: bool  # fee and revenue are estimates on the bookings so far


@dataclass
class ConcurrentSet:
    """A set of concurrent lessons read as one hour of work."""

    members: list  # the lesson that leads first (teachers/services.sort_concurrent)
    held: list  # the members not cancelled
    plan: object | None  # the lead lesson's
    compensation_fee: float | None  # None: no plan, or every member is cancelled
    rooms: dict  # room key -> its cost, each once, a cancelled member's too
    room_cost: float
    profit: float | None  # on the revenue of every member

    @property
    def lead(self):
        return self.members[0]


def lesson_profit(revenue: float, room_cost: float, fee: float | None, *, cancelled: bool) -> float | None:
    """revenue − room − compensation. A cancelled lesson pays no compensation
    and still pays its room; with no room and no revenue it has nothing to
    show (None: the page's dash), not a profit of zero."""
    if cancelled and not revenue and not room_cost:
        return None
    return round(revenue - room_cost - float(fee or 0), 2)


class Figures:
    """The figures of the lessons one call was given, by lesson id."""

    def __init__(self, by_lesson: dict, rate_index: dict, today: date):
        self._by_lesson = by_lesson
        self._rate_index = rate_index
        self.today = today

    def __getitem__(self, lesson_id) -> LessonFigures:
        return self._by_lesson[lesson_id]

    def __contains__(self, lesson_id) -> bool:
        return lesson_id in self._by_lesson

    def concurrent_set(self, members) -> ConcurrentSet:
        """`members`: every lesson of one set, each of them part of this call."""
        from teachers.services import compute_lesson_fee, sort_concurrent

        # The lesson that ran leads: its plan, its room, its name first (the
        # rule Compensation uses too)
        members = sort_concurrent(members)
        lead = members[0]
        held = [lesson for lesson in members if lesson.status != "cancelled"]
        # A set still ahead is an estimate on everyone booked so far
        students = (
            sum(lesson.current_bookings for lesson in members) if lead.date > self.today
            else sum(self._by_lesson[lesson.id].attended for lesson in members)
        )
        plan = self._by_lesson[lead.id].plan
        fee = (
            compute_lesson_fee(
                plan, lesson_type_id=lead.lesson_type_id, students_count=students,
                rate=self._rate_index.get((plan.id, lead.lesson_type_id)),
            )
            if plan and held else None
        )
        # Each room once, a cancelled twin's too: it counts as on its own row
        # (at the cost each lesson pays it at: frozen once held)
        rooms: dict = {}
        for lesson in members:
            fig = self._by_lesson[lesson.id]
            if fig.room_key:
                rooms.setdefault(fig.room_key, fig.room_cost)
        room_cost = round(sum(rooms.values()), 2)
        revenue = round(sum(self._by_lesson[lesson.id].revenue for lesson in members), 2)
        return ConcurrentSet(
            members=members, held=held, plan=plan, compensation_fee=fee, rooms=rooms, room_cost=room_cost,
            profit=lesson_profit(revenue, room_cost, fee, cancelled=not held),
        )


def lesson_figures(lessons, *, today: date | None = None) -> Figures:
    """The figures of `lessons`, of any number of schools. They should come
    with `LESSON_RELATED` selected: a room or a plan read here lazily is one
    query per lesson."""
    from bookings.models import Attendance, Booking
    from catalog.lesson_terms import is_frozen_plan, plan_of, room_of
    from teachers.models import CompensationPlanRate, TeacherSchool
    from teachers.services import compute_lesson_fee

    from .models import Transaction

    lessons = list(lessons)
    today = today or date.today()
    lesson_ids = [lesson.id for lesson in lessons]

    # The teacher's plan at the lesson's school, for the lessons whose own
    # timetable row names none
    plan_by_link = {
        (link.school_id, link.teacher_id): link.compensation_plan
        for link in TeacherSchool.objects.filter(
            school_id__in={lesson.school_id for lesson in lessons},
            teacher_id__in={lesson.teacher_id for lesson in lessons if lesson.teacher_id},
        ).select_related("compensation_plan")
    }
    # A lesson already held keeps the plan terms it was held at
    # (catalog/lesson_terms.py); the others, the plan as it is now
    plan_by_lesson = {
        lesson.id: plan_of(
            lesson,
            None if lesson.no_teacher
            else lesson.compensation_plan or plan_by_link.get((lesson.school_id, lesson.teacher_id)),
        )
        for lesson in lessons
    }
    # The per-type rates of every live plan in play, in one query (frozen
    # terms already carry their type's rate)
    rate_index = {
        (rate.plan_id, rate.lesson_type_id): rate
        for rate in CompensationPlanRate.objects.filter(
            plan_id__in={plan.id for plan in plan_by_lesson.values() if plan and not is_frozen_plan(plan)}
        )
    }

    # ── Revenue: the credits consumed, at what each was paid ──
    # In a fixed order: the sum below is of floats, and the mirror compares
    # what it sent last time with what it would send now -- the same bookings
    # must always add up to the same cent.
    consumed_bookings = list(
        Booking.objects.filter(lesson_id__in=lesson_ids, credits_deducted__gt=0)
        .exclude(status="cancelled", credit_refunded=True)
        .select_related("student_package__package")
        .order_by("pk")
    )
    stripe_ids = {
        b.student_package.stripe_payment_id
        for b in consumed_bookings
        if b.student_package_id and b.student_package.stripe_payment_id
    }
    paid_by_stripe_id = {
        tx.stripe_payment_id: float(tx.amount)
        for tx in Transaction.objects.filter(stripe_payment_id__in=stripe_ids)
    }

    unit_value_cache: dict = {}

    def package_unit_value(sp):
        """€ per credit of the package bought; None = cannot be told
        (unlimited: no credits in total and a price → the warning)."""
        if sp.id in unit_value_cache:
            return unit_value_cache[sp.id]
        paid = paid_by_stripe_id.get(sp.stripe_payment_id) if sp.stripe_payment_id else None
        if paid is None and sp.package_id:
            paid = float(sp.package.price or 0)
        if paid is None:
            paid = 0.0
        credits_total = float(sp.credits_total or 0)
        value = (paid / credits_total) if credits_total > 0 else (None if paid > 0 else 0.0)
        unit_value_cache[sp.id] = value
        return value

    revenue_by_lesson: dict = {}
    warning_by_lesson: dict = {}
    for b in consumed_bookings:
        sp = b.student_package
        if sp is None:
            continue  # a free lesson, or one with no package: worth 0
        unit = package_unit_value(sp)
        if unit is None:
            warning_by_lesson[b.lesson_id] = True  # unlimited package
            continue
        revenue_by_lesson[b.lesson_id] = revenue_by_lesson.get(b.lesson_id, 0.0) + float(b.credits_deducted) * unit

    # ── Attendance and cancelled bookings, two aggregate queries ──
    att_counts: dict = {}
    for row in Attendance.objects.filter(lesson_id__in=lesson_ids).values("lesson_id", "status").annotate(n=Count("id")):
        att_counts.setdefault(row["lesson_id"], {})[row["status"]] = row["n"]
    cancelled_counts = {
        row["lesson_id"]: row["n"]
        for row in Booking.objects.filter(lesson_id__in=lesson_ids, status="cancelled")
        .values("lesson_id").annotate(n=Count("id"))
    }

    by_lesson: dict = {}
    for lesson in lessons:
        plan = plan_by_lesson[lesson.id]
        attended = att_counts.get(lesson.id, {}).get("present", 0)
        is_cancelled = lesson.status == "cancelled"
        is_future = lesson.date > today
        compensation_fee = (
            compute_lesson_fee(
                plan, lesson_type_id=lesson.lesson_type_id,
                students_count=lesson.current_bookings if is_future else attended,
                rate=rate_index.get((plan.id, lesson.lesson_type_id)),
            )
            if plan and not is_cancelled else None
        )
        revenue = round(revenue_by_lesson.get(lesson.id, 0.0), 2)
        room_key, room_cost = room_of(lesson)
        room_cost = float(room_cost)
        by_lesson[lesson.id] = LessonFigures(
            plan=plan,
            compensation_fee=compensation_fee,
            revenue=revenue,
            revenue_warning=bool(warning_by_lesson.get(lesson.id)),
            room_cost=room_cost,
            room_key=room_key,
            profit=lesson_profit(revenue, room_cost, compensation_fee, cancelled=is_cancelled),
            attended=attended,
            no_shows=att_counts.get(lesson.id, {}).get("no_show", 0),
            cancelled=cancelled_counts.get(lesson.id, 0),
            is_future=is_future,
        )
    return Figures(by_lesson, rate_index, today)
