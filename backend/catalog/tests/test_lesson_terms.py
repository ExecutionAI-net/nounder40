"""A lesson already held is paid at the room cost and the compensation-plan
terms it was held at (catalog/lesson_terms.py, Carlo 2026-12-09): a room or a
plan edited later moves the lessons still ahead, never the accounts already
made -- on Reports › Lessons, on the teacher's compensation and in what the
Svolgo office is sent. Only the TERMS freeze: a roll call corrected later
still moves the fee. Editing the lesson itself, or the school's
"recalculate", brings the current values back."""
import uuid
from datetime import date, time, timedelta
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from catalog.lesson_terms import freeze_held_lessons
from catalog.models import ConcurrentLessonGroup, Lesson
from commerce.tests.test_reports_concurrent_lessons import (
    YESTERDAY, _lesson, _lessons_tab, _present, _school, _teacher, _type,
)
from schools.models import SchoolLocation, SchoolRoom
from teachers.models import CompensationPlan, CompensationPlanRate, TeacherSchool
from teachers.services import period_compensation

pytestmark = pytest.mark.django_db
User = get_user_model()
TOMORROW = date.today() + timedelta(days=1)
REFRESH = "/api/school/reports/lesson-terms/refresh/"


def _plan(school, name="Base", base="30"):
    # `base` per class, 5 EUR per student above the fourth
    return CompensationPlan.objects.create(
        school=school, name=name, base_fee=Decimal(base), bonus_threshold=4, bonus_per_student=Decimal("5"),
    )


def _room(school, cost="20", name="Wagner"):
    return SchoolRoom.objects.create(
        location=SchoolLocation.objects.create(school=school, name="Centro"), name=name, cost=Decimal(cost),
    )


def _rows(school):
    """The Lessons tab over a period that takes the lesson still ahead in."""
    res = _hq_client().get(
        "/api/school/reports/detailed/",
        {"school": str(school.id), "tab": "lessons", "from": str(YESTERDAY - timedelta(days=60)), "to": str(TOMORROW)},
    )
    assert res.status_code == 200, res.content
    return {row["name"]: row for row in res.json()["lessons"]["rows"]}


def _fee(teacher, school, day=YESTERDAY):
    return period_compensation(teacher, school, day, day)["total"]


def _hq_client():
    client = APIClient()
    client.force_authenticate(User.objects.create(email=f"hq-{uuid.uuid4().hex[:8]}@example.com", role="hq", roles=["hq"]))
    return client


def _setup():
    school = _school()
    plan = _plan(school)
    teacher = _teacher(school, plan)
    room = _room(school)
    lt = _type()
    held = _lesson(school, teacher, lt, name="Held", room=room)
    _present(school, held, teacher, 2)
    ahead = _lesson(school, teacher, lt, name="Ahead", room=room, hour=19)
    Lesson.objects.filter(pk=ahead.pk).update(date=TOMORROW)
    return school, plan, teacher, room, lt, held


def test_a_room_cost_changed_later_moves_only_the_lessons_still_ahead():
    school, _plan_, _teacher_, room, _lt, held = _setup()
    before = _rows(school)["Held"]
    assert Decimal(before["room_cost"]) == Decimal("20") and before["profit"] == -50.0

    room.cost = Decimal("80")
    room.save()

    rows = _rows(school)
    assert Decimal(rows["Held"]["room_cost"]) == Decimal("20") and rows["Held"]["profit"] == -50.0
    assert Decimal(rows["Ahead"]["room_cost"]) == Decimal("80")
    held.refresh_from_db()
    assert held.terms_snapshot["room"] == {"id": str(room.id), "name": "Wagner", "cost": "20.00"}
    assert held.terms_frozen_at is not None
    # the lesson still ahead holds nothing: it follows the room
    assert Lesson.objects.get(date=TOMORROW).terms_snapshot is None


def test_nothing_is_stored_until_something_would_move_it():
    _school_, _plan_, _teacher_, _room_, _lt, held = _setup()
    held.refresh_from_db()
    assert held.terms_snapshot is None and held.terms_frozen_at is None


def test_a_plan_edited_a_rate_added_and_the_teacher_moved_leave_the_held_lesson_alone():
    school, plan, teacher, _room_, lt, _held = _setup()
    assert _rows(school)["Held"]["compensation_fee"] == 30.0 and _fee(teacher, school) == 30.0

    plan.base_fee = Decimal("45")
    plan.save()
    assert _rows(school)["Held"]["compensation_fee"] == 30.0 and _fee(teacher, school) == 30.0
    assert _rows(school)["Ahead"]["compensation_fee"] == 45.0

    # a per-type rate added to the plan: live it would pay 60
    CompensationPlanRate.objects.create(plan=plan, lesson_type=lt, base_fee=Decimal("60"))
    assert _rows(school)["Held"]["compensation_fee"] == 30.0 and _fee(teacher, school) == 30.0

    # the teacher moved to another plan
    link = TeacherSchool.objects.get(teacher=teacher, school=school)
    link.compensation_plan = _plan(school, name="Senior", base="100")
    link.save()
    row = _rows(school)["Held"]
    assert row["compensation_fee"] == 30.0 and row["compensation_plan"] == "Base"
    assert row["compensation_plan_id"] == str(plan.id)
    assert _fee(teacher, school) == 30.0
    assert _rows(school)["Ahead"]["compensation_fee"] == 100.0


def test_the_rate_of_the_lesson_type_is_what_freezes():
    school = _school()
    plan = _plan(school)
    teacher = _teacher(school, plan)
    lt = _type()
    CompensationPlanRate.objects.create(plan=plan, lesson_type=lt, base_fee=Decimal("60"), bonus_per_student=Decimal("10"))
    held = _lesson(school, teacher, lt, name="Held")
    _present(school, held, teacher, 6)  # 60 + 2 above the fourth at 10
    assert _rows(school)["Held"]["compensation_fee"] == 80.0

    CompensationPlanRate.objects.filter(plan=plan).first().delete()

    assert _rows(school)["Held"]["compensation_fee"] == 80.0 and _fee(teacher, school) == 80.0


def test_a_deleted_plan_and_a_deleted_room_stay_on_the_lessons_they_paid():
    school, plan, teacher, room, _lt, held = _setup()
    plan.delete()
    room.location.delete()

    held.refresh_from_db()
    assert held.room_id is None
    row = _rows(school)["Held"]
    assert row["compensation_fee"] == 30.0 and row["compensation_plan"] == "Base"
    assert Decimal(row["room_cost"]) == Decimal("20") and row["profit"] == -50.0
    assert _fee(teacher, school) == 30.0


def test_only_the_terms_freeze_a_corrected_roll_call_still_moves_the_fee():
    school, plan, teacher, _room_, _lt, held = _setup()
    plan.bonus_per_student = Decimal("50")
    plan.save()

    _present(school, held, teacher, 4)  # now 6 present: 2 above the fourth, at the 5 EUR of then

    assert _rows(school)["Held"]["compensation_fee"] == 40.0 and _fee(teacher, school) == 40.0


def test_a_lesson_held_without_a_plan_is_paid_once_the_school_sets_one_then_freezes():
    school = _school()
    teacher = _teacher(school, None)
    room = _room(school)
    held = _lesson(school, teacher, _type(), name="Held", room=room)
    room.cost = Decimal("25")
    room.save()  # freezes the room; there is no plan to freeze
    held.refresh_from_db()
    assert "plan" not in held.terms_snapshot and _rows(school)["Held"]["compensation_fee"] is None

    plan = _plan(school)
    link = TeacherSchool.objects.get(teacher=teacher, school=school)
    link.compensation_plan = plan
    link.save()
    assert _rows(school)["Held"]["compensation_fee"] == 30.0

    plan.base_fee = Decimal("70")
    plan.save()
    row = _rows(school)["Held"]
    assert row["compensation_fee"] == 30.0 and Decimal(row["room_cost"]) == Decimal("20")


def test_editing_the_lesson_itself_is_a_correction():
    school, _plan_, _teacher_, room, _lt, held = _setup()
    room.cost = Decimal("80")
    room.save()
    big = _room(school, cost="120", name="Verdi")

    held.refresh_from_db()
    held.room = big
    held.save()

    held.refresh_from_db()
    assert held.terms_snapshot is None
    assert Decimal(_rows(school)["Held"]["room_cost"]) == Decimal("120")

    # ...and so is taking the room off it, through a save naming its fields
    freeze_held_lessons(school.id)
    held.refresh_from_db()
    held.room = None
    held.save(update_fields=["room"])
    assert _rows(school)["Held"]["room_cost"] is None


def test_a_save_that_touches_nothing_it_is_paid_at_keeps_the_snapshot():
    school, _plan_, _teacher_, room, _lt, held = _setup()
    room.cost = Decimal("80")
    room.save()

    held.refresh_from_db()
    held.notes = "bring pointe shoes"
    held.save()
    held.current_bookings = 3
    held.save(update_fields=["current_bookings"])

    assert Decimal(_rows(school)["Held"]["room_cost"]) == Decimal("20")


def test_a_pinned_set_is_paid_once_at_the_frozen_terms():
    school = _school()
    plan = _plan(school)
    teacher = _teacher(school, plan)
    room = _room(school)
    lt = _type()
    in_room = _lesson(school, teacher, lt, name="Classico", room=room)
    on_zoom = _lesson(school, teacher, lt, name="Classico online", is_online=True)
    _present(school, in_room, teacher, 4)
    _present(school, on_zoom, teacher, 2)
    ConcurrentLessonGroup.objects.create(school=school, teacher=teacher, date=YESTERDAY, start_time=time(18, 0))
    (merged,) = _lessons_tab(school)["concurrent"].values()
    assert merged["compensation_fee"] == 40.0 and merged["room_cost"] == 20.0 and merged["profit"] == -60.0

    plan.base_fee = Decimal("90")
    plan.save()
    room.cost = Decimal("200")
    room.save()

    (merged,) = _lessons_tab(school)["concurrent"].values()
    assert merged["compensation_fee"] == 40.0 and merged["room_cost"] == 20.0 and merged["profit"] == -60.0
    assert _fee(teacher, school) == 40.0


def test_recalculate_rewrites_a_period_at_the_current_values():
    school, plan, teacher, room, _lt, held = _setup()
    other = _lesson(school, teacher, _lt, name="Older", room=room, hour=17)
    Lesson.objects.filter(pk=other.pk).update(date=YESTERDAY - timedelta(days=40))
    room.cost = Decimal("80")
    room.save()
    plan.base_fee = Decimal("45")
    plan.save()
    client = _hq_client()

    assert client.post(f"{REFRESH}?school={school.id}", {}, format="json").status_code == 400
    bad = {"from": str(TOMORROW), "to": str(YESTERDAY)}
    assert client.post(f"{REFRESH}?school={school.id}", bad, format="json").status_code == 400

    res = client.post(
        f"{REFRESH}?school={school.id}", {"from": str(YESTERDAY), "to": str(TOMORROW)}, format="json",
    )
    assert res.status_code == 200 and res.json() == {"updated": 1}  # the lesson ahead is not held

    rows = _rows(school)
    assert Decimal(rows["Held"]["room_cost"]) == Decimal("80") and rows["Held"]["compensation_fee"] == 45.0
    assert _fee(teacher, school) == 45.0
    # outside the period: as it was held
    assert Decimal(rows["Older"]["room_cost"]) == Decimal("20") and rows["Older"]["compensation_fee"] == 30.0


def test_recalculate_is_for_the_school_itself():
    school, _plan_, _teacher_, _room_, _lt, _held = _setup()
    body = {"from": str(YESTERDAY), "to": str(YESTERDAY)}
    assert APIClient().post(REFRESH, body, format="json").status_code == 401
    student = APIClient()
    student.force_authenticate(
        User.objects.create(email=f"st-{uuid.uuid4().hex[:8]}@example.com", role="student", roles=["student"])
    )
    assert student.post(REFRESH, body, format="json").status_code in (400, 403)
    assert Lesson.objects.filter(school=school, terms_snapshot__isnull=False).count() == 0


def test_the_frozen_terms_never_leave_through_the_lessons_api():
    school, _plan_, _teacher_, room, _lt, held = _setup()
    room.cost = Decimal("80")
    room.save()
    res = _hq_client().get(f"/api/school/lessons/{held.id}/?school={school.id}")
    assert res.status_code == 200, res.content
    assert "terms_snapshot" not in res.json() and "terms_frozen_at" not in res.json()


def test_the_office_is_sent_the_frozen_figures_and_the_plan_record():
    from svolgo.lesson_figures import compute

    school, plan, _teacher_, room, _lt, held = _setup()
    room.cost = Decimal("80")
    room.save()
    plan.base_fee = Decimal("45")
    plan.save()

    held = Lesson.objects.select_related("room", "compensation_plan").get(pk=held.pk)
    sent = compute([held])[held.pk]
    assert sent.room_cost == 20.0 and sent.compensation_fee == 30.0 and sent.profit == -50.0
    assert sent.plan == plan  # the record the office links to, not the frozen terms

    plan.delete()
    held = Lesson.objects.select_related("room", "compensation_plan").get(pk=held.pk)
    sent = compute([held])[held.pk]
    assert sent.plan is None and sent.compensation_fee == 30.0


def test_a_held_lesson_moved_ahead_is_no_longer_held_and_an_id_as_text_changes_nothing():
    school, _plan_, _teacher_, room, _lt, held = _setup()
    room.cost = Decimal("80")
    room.save()

    held.refresh_from_db()
    held.room_id = str(room.id)  # the same room, written the way a view may
    held.save()
    held.refresh_from_db()
    assert held.terms_snapshot is not None

    held.date = TOMORROW
    held.save()
    held.refresh_from_db()
    assert held.terms_snapshot is None
    assert Decimal(_rows(school)["Held"]["room_cost"]) == Decimal("80")
