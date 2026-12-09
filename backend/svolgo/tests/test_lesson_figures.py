"""A Lesson goes up with the figures of Reports › Lessons: room cost,
compensation, revenue, profit, attendance counts and rates. The office does
its accounts on them, so they must be the page's numbers, and its records
must add up to the page's totals."""

from datetime import date, time, timedelta
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext

from bookings.models import Attendance, Booking
from catalog.models import ConcurrentLessonGroup, Lesson
from commerce.report_views import SchoolReportsDetailedView
from schools.models import SchoolStudent
from students.models import Student
from svolgo.client import Unavailable, ValidationFailed
from svolgo.models import SyncState
from svolgo.registry import FIELDSETS, Links, modules, spec_by_key
from svolgo.schema import Module, ensure_schema
from svolgo.services import Syncer
from svolgo.tasks import LESSON_REFRESH_DELAY, refresh_lesson_task

from .fake_office import FakeOffice

pytestmark = pytest.mark.django_db

YESTERDAY = date.today() - timedelta(days=1)
ON = dict(SVOLGO_SYNC_ENABLED=True, SVOLGO_BASE_URL="https://danzaclassica.dev.svolgo.ai",
          SVOLGO_API_KEY="k", SVOLGO_API_SECRET="s")
FIGURES = ("room_cost", "compensation_plan", "compensation_fee", "revenue", "profit", "revenue_incomplete",
           "is_estimate", "attended", "no_shows", "cancelled_bookings", "booked_rate", "attended_rate",
           "no_show_rate", "cancelled_rate", "concurrent_set")


def _load(office, **kw):
    results = Syncer(office).sync_specs(**kw)
    failures = [e for r in results for e in r.errors]
    assert not failures, failures
    return {r.key: r for r in results}


def _held(graph, *, room_cost="20"):
    """The fixture's lesson, held yesterday in a room that costs money: one
    student present, on half a credit of a 120 € package of 10 (6 €)."""
    graph["room"].cost = Decimal(room_cost)
    graph["room"].save()
    lesson = graph["lesson"]
    lesson.date, lesson.current_bookings = YESTERDAY, 1
    lesson.save()
    return lesson


def _present(graph, lesson, n):
    """`n` more students present at `lesson`, each on a full credit of a
    package like the fixture's (12 € a credit)."""
    for i in range(n):
        user = get_user_model().objects.create(email=f"s{i}-{lesson.pk}@example.com")
        student = Student.objects.create(user=user, first_name=f"S{i}", last_name="Rossi", email=user.email,
                                         school=graph["school"])
        SchoolStudent.objects.create(school=graph["school"], student=student)
        booking = Booking.objects.create(student=student, lesson=lesson, school=graph["school"], status="attended",
                                         student_package=graph["student_package"], credits_deducted=Decimal("1"))
        Attendance.objects.create(lesson=lesson, booking=booking, student=student, teacher=graph["teacher"])
    Lesson.objects.filter(pk=lesson.pk).update(current_bookings=lesson.current_bookings + n)
    lesson.refresh_from_db()


def _twin_on_zoom(graph, lesson):
    return Lesson.objects.create(course=graph["course"], school=graph["school"], teacher=graph["teacher"],
                                 lesson_type=graph["lesson_type"], is_online=True, date=lesson.date,
                                 start_time=lesson.start_time, end_time=lesson.end_time)


def _report(graph, day):
    return SchoolReportsDetailedView()._lessons(graph["school"].id, day, day)


def _row(graph, lesson):
    return next(r for r in _report(graph, lesson.date)["rows"] if r["id"] == str(lesson.pk))


# ------------------------------------------------------------- one lesson
def test_a_lesson_goes_up_with_the_numbers_of_the_report(office, graph):
    lesson = _held(graph)
    _load(office)
    sent = office.store["Lesson"][str(lesson.pk)]
    row = _row(graph, lesson)

    assert sent["room_cost"] == float(row["room_cost"]) == 20.0
    assert sent["compensation_fee"] == row["compensation_fee"] == 30.0
    assert sent["compensation_plan"] == row["compensation_plan_id"] == str(graph["plan"].pk)
    assert sent["revenue"] == row["revenue"] == 6.0
    assert sent["profit"] == row["profit"] == -44.0
    assert (sent["attended"], sent["no_shows"], sent["cancelled_bookings"]) == (
        row["attended"], row["no_shows"], row["cancelled"]) == (1, 0, 0)
    # the page's rates: booked/capacity, attended/booked, no-shows/booked, cancelled/(booked+cancelled)
    assert sent["booked_rate"] == 10.0 and sent["attended_rate"] == 100.0
    assert sent["no_show_rate"] == 0.0 and sent["cancelled_rate"] == 0.0
    assert sent["is_estimate"] == 0 and sent["revenue_incomplete"] == 0 and sent["concurrent_set"] == ""
    assert office.dropped == [], "a figure was sent that the Lesson module does not have"


def test_the_lesson_module_has_every_figure():
    lesson_module = next(m for m in modules() if m.doctype == "Lesson")
    assert set(FIGURES) <= {f.fieldname for f in lesson_module.fields}


def test_a_cancelled_lesson_pays_its_room_and_no_compensation(office, graph):
    lesson = _held(graph)
    lesson.status = "cancelled"
    lesson.save()
    _load(office)
    sent, row = office.store["Lesson"][str(lesson.pk)], _row(graph, lesson)
    assert sent["compensation_fee"] is None and sent["compensation_plan"] is None and sent["is_estimate"] == 0
    # the room counts while the lesson stands with it (Carlo, 2026-12-08), and
    # the half credit burnt before it was called off was never given back
    assert sent["room_cost"] == float(row["room_cost"]) == 20.0
    assert sent["revenue"] == row["revenue"] == 6.0 and sent["profit"] == row["profit"] == -14.0

    # the usual case: the credits went back with the lesson
    Booking.objects.filter(lesson=lesson).update(status="cancelled", credit_refunded=True)
    _load(office)
    sent = office.store["Lesson"][str(lesson.pk)]
    assert sent["revenue"] == 0.0 and sent["profit"] == -20.0

    # the school takes the room off the lesson: nothing left to count
    Lesson.objects.filter(pk=lesson.pk).update(room=None)
    _load(office)
    sent = office.store["Lesson"][str(lesson.pk)]
    assert sent["room_cost"] is None and sent["profit"] is None


def test_a_lesson_ahead_is_an_estimate_on_the_bookings_so_far(office, graph):
    graph["plan"].bonus_threshold, graph["plan"].bonus_per_student = 1, Decimal("5")
    graph["plan"].save()
    lesson = graph["lesson"]
    Lesson.objects.filter(pk=lesson.pk).update(current_bookings=3, date=date.today() + timedelta(days=30))
    _load(office)
    sent = office.store["Lesson"][str(lesson.pk)]
    assert sent["is_estimate"] == 1
    assert sent["compensation_fee"] == 40.0  # 30 + 5 for each of the 2 booked above the first
    assert sent["booked_rate"] == 30.0


def test_a_lesson_without_bookings_has_no_rates(office, graph):
    lesson = graph["lesson"]
    Booking.objects.filter(lesson=lesson).delete()
    _load(office)
    sent = office.store["Lesson"][str(lesson.pk)]
    assert sent["attended_rate"] is None and sent["no_show_rate"] is None and sent["cancelled_rate"] is None
    assert sent["booked_rate"] == 0.0


def test_a_credit_of_an_unlimited_package_is_flagged_not_guessed(office, graph):
    lesson = _held(graph)
    graph["student_package"].credits_total = Decimal("0")
    graph["student_package"].save()
    _load(office)
    sent = office.store["Lesson"][str(lesson.pk)]
    assert sent["revenue"] == 0.0 and sent["revenue_incomplete"] == 1


# -------------------------------------------------- concurrent lessons
def _concurrent(graph):
    """In the room: 1 present. On Zoom, same hour, same teacher: 2 present.
    The plan pays 30 € plus 5 € for each student above the first."""
    graph["plan"].bonus_threshold, graph["plan"].bonus_per_student = 1, Decimal("5")
    graph["plan"].save()
    in_room = _held(graph)
    on_zoom = _twin_on_zoom(graph, in_room)
    _present(graph, on_zoom, 2)
    return in_room, on_zoom


def test_concurrent_lessons_not_pinned_stay_as_the_payout_sees_them(office, graph):
    in_room, on_zoom = _concurrent(graph)
    _load(office)
    room, zoom = office.store["Lesson"][str(in_room.pk)], office.store["Lesson"][str(on_zoom.pk)]
    assert room["compensation_fee"] == 30.0 and zoom["compensation_fee"] == 35.0  # each on its own students
    assert room["room_cost"] == 20.0 and zoom["room_cost"] is None
    assert room["concurrent_set"] == zoom["concurrent_set"] == ""


def test_a_pinned_set_is_paid_once_and_adds_up_to_the_reports_merged_row(office, graph):
    in_room, on_zoom = _concurrent(graph)
    pin = ConcurrentLessonGroup.objects.create(school=graph["school"], teacher=graph["teacher"], date=in_room.date,
                                               start_time=in_room.start_time)
    _load(office)
    room, zoom = office.store["Lesson"][str(in_room.pk)], office.store["Lesson"][str(on_zoom.pk)]

    # one fee, the in-room lesson's plan on the 3 students of the set, on the lead
    assert room["compensation_fee"] == 40.0 and zoom["compensation_fee"] == 0.0
    assert room["room_cost"] == 20.0 and zoom["room_cost"] is None
    assert room["compensation_plan"] == zoom["compensation_plan"] == str(graph["plan"].pk)
    assert room["concurrent_set"] == zoom["concurrent_set"] != ""

    merged = _report(graph, in_room.date)["concurrent"][pin.key]
    assert merged["frozen"] is True
    for sent_field, row_field in (("compensation_fee", "compensation_fee"), ("room_cost", "room_cost"),
                                  ("revenue", "revenue"), ("profit", "profit"), ("attended", "attended")):
        total = round(sum(float(doc[sent_field] or 0) for doc in (room, zoom)), 2)
        assert total == float(merged[row_field]), sent_field


def test_a_pinned_set_whose_room_lesson_was_cancelled_is_the_zoom_lessons(office, graph):
    in_room, on_zoom = _concurrent(graph)
    pin = ConcurrentLessonGroup.objects.create(school=graph["school"], teacher=graph["teacher"], date=in_room.date,
                                               start_time=in_room.start_time)
    in_room.status = "cancelled"
    in_room.save()
    _load(office)
    room, zoom = office.store["Lesson"][str(in_room.pk)], office.store["Lesson"][str(on_zoom.pk)]
    # no fee for the class called off, but its room is still paid, on its own record
    assert room["compensation_fee"] is None and room["room_cost"] == 20.0
    assert zoom["compensation_fee"] == 40.0  # the lead now; the plan still counts everyone marked present
    assert zoom["room_cost"] is None
    # the two records add up to the merged row
    merged = _report(graph, in_room.date)["concurrent"][pin.key]
    for field in ("compensation_fee", "room_cost", "revenue", "profit"):
        assert round(sum(float(doc[field] or 0) for doc in (room, zoom)), 2) == float(merged[field] or 0), field
    assert merged["profit"] == -30.0  # 6 kept + 24 on Zoom − the room's 20 − the one fee of 40


def test_a_single_push_of_one_member_knows_the_whole_set(office, graph):
    in_room, on_zoom = _concurrent(graph)
    ConcurrentLessonGroup.objects.create(school=graph["school"], teacher=graph["teacher"], date=in_room.date,
                                         start_time=in_room.start_time)
    _load(office, keys=[s for s in ("school", "teacher", "student", "school_location", "school_room",
                                    "lesson_type", "compensation_plan", "teacher_school", "course")])
    spec = spec_by_key("lesson")
    Syncer(office).push(spec.queryset().get(pk=in_room.pk))  # the live path: one record, no batch
    assert office.store["Lesson"][str(in_room.pk)]["compensation_fee"] == 40.0


# ------------------------------------------------------------ bulk runs
def test_a_bulk_run_pays_no_query_per_lesson(graph):
    spec = spec_by_key("lesson")
    links = Links(lambda key, pk: "x")

    def queries():
        lessons = list(spec.queryset())
        with CaptureQueriesContext(connection) as ctx:
            spec.prepare(lessons)
            for lesson in lessons:
                spec.deps(lesson)
                spec.payload(lesson, links)
        return len(ctx)

    _held(graph)
    few = queries()
    for hour in range(8, 18):
        other = Lesson.objects.create(course=graph["course"], school=graph["school"], teacher=graph["teacher"],
                                      room=graph["room"], lesson_type=graph["lesson_type"], date=YESTERDAY,
                                      start_time=time(hour, 0), end_time=time(hour + 1, 0))
        _present(graph, other, 1)
    assert queries() == few


def test_figures_that_cannot_be_prepared_fail_their_lesson_not_the_run(office, graph):
    _held(graph)
    with patch("svolgo.lesson_figures.compute", side_effect=RuntimeError("boom")):
        results = Syncer(office).sync_specs()
    by_key = {r.key: r for r in results}
    assert by_key["lesson"].failed == 1 and "boom" in by_key["lesson"].errors[0]
    # everything that does not hang on the lesson still went up
    assert by_key["student_package"].created == 1 and by_key["payment"].created == 1


def test_a_roll_call_sends_the_lesson_again_on_the_next_run(office, graph):
    lesson = _held(graph)
    _load(office)
    office.calls.clear()
    _present(graph, lesson, 1)

    _load(office, keys=["lesson"])
    assert ("PUT", "Lesson", str(lesson.pk)) in office.writes()
    sent = office.store["Lesson"][str(lesson.pk)]
    assert sent["attended"] == 2 and sent["revenue"] == 18.0  # 6 € + a full credit at 12 €


def test_a_rerun_with_nothing_changed_sends_no_lesson(office, graph):
    _held(graph)
    _load(office)
    office.calls.clear()
    _load(office, keys=["lesson"])
    assert office.writes() == []


# ---------------------------------------------------------- live changes
@override_settings(**ON)
def test_a_booking_queues_its_lesson_once_per_burst(graph, lesson_refresh, django_capture_on_commit_callbacks):
    with patch("svolgo.tasks.push_record_task.delay"):
        with django_capture_on_commit_callbacks(execute=True):
            graph["booking"].save()
            graph["booking"].save()
            graph["attendance"].save()
    # three changes in a row, one delayed send of the lesson
    lesson_refresh.assert_called_once_with((str(graph["lesson"].pk), None, None), countdown=LESSON_REFRESH_DELAY)


def test_nothing_is_queued_for_a_lesson_while_the_mirror_is_off(graph, lesson_refresh,
                                                                django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        graph["booking"].save()
        graph["attendance"].save()
        graph["lesson"].save()
    lesson_refresh.assert_not_called()


@override_settings(**ON)
def test_a_pin_queues_the_lessons_of_its_slot(graph, lesson_refresh, django_capture_on_commit_callbacks):
    lesson = graph["lesson"]
    slot = [str(graph["school"].pk), str(graph["teacher"].pk), lesson.date.isoformat(), lesson.start_time.isoformat()]
    with patch("svolgo.tasks.push_record_task.delay"):
        with django_capture_on_commit_callbacks(execute=True):
            pin = ConcurrentLessonGroup.objects.create(school=graph["school"], teacher=graph["teacher"],
                                                       date=lesson.date, start_time=lesson.start_time)
        lesson_refresh.assert_called_once_with((None, slot, None), countdown=LESSON_REFRESH_DELAY)
        lesson_refresh.reset_mock()
        with django_capture_on_commit_callbacks(execute=True):
            lesson.save()  # itself goes by its own save; its twins by this
        lesson_refresh.assert_called_once_with((None, slot, str(lesson.pk)), countdown=LESSON_REFRESH_DELAY)
        assert pin.key


@override_settings(**ON)
def test_a_lesson_moved_queues_the_lessons_it_left_behind(graph, lesson_refresh, django_capture_on_commit_callbacks):
    lesson = graph["lesson"]
    me = str(lesson.pk)
    here = [str(graph["school"].pk), str(graph["teacher"].pk), lesson.date.isoformat(), "18:00:00"]
    there = [*here[:3], "19:00:00"]
    with patch("svolgo.tasks.push_record_task.delay"):
        with django_capture_on_commit_callbacks(execute=True):
            lesson.start_time = time(19, 0)
            lesson.save()
        # the lessons at 19:00 gain a concurrent one, those at 18:00 lose it
        assert [c.args[0] for c in lesson_refresh.call_args_list] == [(None, there, me), (None, here, me)]
        lesson_refresh.reset_mock()

        # a save that names its fields, none of which places the lesson: no read of where it was
        with CaptureQueriesContext(connection) as queries:
            with django_capture_on_commit_callbacks(execute=True):
                lesson.current_bookings = 4
                lesson.save(update_fields=["current_bookings"])
        assert len(queries) == 1, [q["sql"] for q in queries]
        lesson_refresh.reset_mock()

        # a lesson built from strings (a script, an import) is saved like any other
        with django_capture_on_commit_callbacks(execute=True):
            other = Lesson.objects.create(course=graph["course"], school=graph["school"], teacher=graph["teacher"],
                                          lesson_type=graph["lesson_type"], date="2027-03-01", start_time="10:00",
                                          end_time="11:00")
        assert lesson_refresh.call_args.args[0] == (None, [*here[:2], "2027-03-01", "10:00"], str(other.pk))


@override_settings(**ON)
def test_the_delayed_send_takes_the_concurrent_lessons_along(graph):
    lesson = graph["lesson"]
    twin = _twin_on_zoom(graph, lesson)
    slot = [str(graph["school"].pk), str(graph["teacher"].pk), lesson.date.isoformat(), lesson.start_time.isoformat()]

    with patch("svolgo.tasks.push_record_task.delay") as push:
        refresh_lesson_task(str(lesson.pk), None, None)  # a booking on `lesson`
        assert {c.args for c in push.call_args_list} == {("lesson", str(lesson.pk)), ("lesson", str(twin.pk))}
        push.reset_mock()
        refresh_lesson_task(None, slot, str(lesson.pk))  # `lesson` saved: only the others
        assert [c.args for c in push.call_args_list] == [("lesson", str(twin.pk))]
        push.reset_mock()
        gone = str(lesson.pk)
        lesson.delete()
        refresh_lesson_task(gone, None, None)  # gone meanwhile: nothing left to send for it
        push.assert_not_called()
        refresh_lesson_task(None, slot, gone)  # its delete: the lessons that were concurrent with it
        assert [c.args for c in push.call_args_list] == [("lesson", str(twin.pk))]
        push.reset_mock()
        refresh_lesson_task(None, [*slot[:3], "18:00"], None)  # a time that came as a short string
        assert [c.args for c in push.call_args_list] == [("lesson", str(twin.pk))]


def test_a_teachers_plan_deleted_is_put_right_by_the_nightly_reconcile(office, graph):
    """What is not sent live: the plan paying a lesson through the teacher's
    link is no field of the lesson, so nothing tells the lesson it is gone.
    The lesson was held at that plan's terms and keeps its fee
    (catalog/lesson_terms.py); only the link to the plan's record goes."""
    lesson = _held(graph)
    _load(office)
    plan_id = str(graph["plan"].pk)
    held_at = dict(office.store["Lesson"][str(lesson.pk)])
    assert held_at["compensation_plan"] == plan_id and held_at["compensation_fee"]
    graph["plan"].delete()  # TeacherSchool.compensation_plan goes NULL; the lesson names no plan of its own

    with pytest.raises(ValidationFailed):  # during the day: the office's lessons still link to it
        Syncer(office).remove("compensation_plan", plan_id)
    Syncer(office).reconcile()  # the night: the lessons first, then the plan
    sent = office.store["Lesson"][str(lesson.pk)]
    assert sent["compensation_plan"] is None and sent["compensation_fee"] == held_at["compensation_fee"]
    assert sent["profit"] == _row(graph, lesson)["profit"] == held_at["profit"]  # as it was held
    assert plan_id not in office.store["Compensation Plan"]


# ------------------------------------------------- an office set up before
def _office_before_the_figures():
    """An office whose Lesson module predates the figures."""
    old = [
        Module(doctype=m.doctype, fields=[f for f in m.fields if f.fieldname not in FIGURES],
               title_field=m.title_field, description=m.description) if m.doctype == "Lesson" else m
        for m in modules()
    ]
    office = FakeOffice()
    ensure_schema(office, old, FIELDSETS, dry_run=False)
    return office


@override_settings(**ON)
def test_lessons_sent_before_the_office_had_the_fields_go_up_again(graph):
    lesson = _held(graph)
    office = _office_before_the_figures()
    _load(office)  # the new code is live, the office's module is not updated yet
    assert "room_cost" not in office.store["Lesson"][str(lesson.pk)]  # dropped, with no error
    state = SyncState.objects.get(spec_key="lesson", object_id=str(lesson.pk))
    assert state.is_synced and state.payload_hash  # and the ledger believes it went

    out = StringIO()
    with patch("svolgo.management.commands.svolgo_setup_schema.get_client", return_value=office):
        call_command("svolgo_setup_schema", stdout=out)
        assert "would be sent again" in out.getvalue()
        assert SyncState.objects.get(pk=state.pk).payload_hash  # a plan changes nothing
        call_command("svolgo_setup_schema", "--execute", stdout=out)
    assert "will be sent again" in out.getvalue()

    office.calls.clear()
    office.dropped.clear()
    results = _load(office)
    assert results["lesson"].updated == 1 and office.dropped == []
    assert office.store["Lesson"][str(lesson.pk)]["room_cost"] == 20.0
    # only the type that gained fields was sent again
    assert {doctype for verb, doctype, _name in office.writes()} == {"Lesson"}


@override_settings(**ON)
def test_a_schema_run_that_stops_halfway_still_has_the_grown_type_sent_again(graph):
    lesson = _held(graph)
    office = _office_before_the_figures()
    _load(office)
    get = office.get

    def get_until_booking(doctype, name):
        if (doctype, name) == ("DocType", "Booking"):  # comes after Lesson: it links to it
            raise Unavailable("the office timed out", status=504)
        return get(doctype, name)

    with patch("svolgo.management.commands.svolgo_setup_schema.get_client", return_value=office):
        with patch.object(office, "get", get_until_booking), pytest.raises(Unavailable):
            call_command("svolgo_setup_schema", "--execute", stdout=StringIO())
        # Lesson has its fields now, so the next run finds nothing to add to
        # it: the ledger must have been blanked by the run that added them
        assert SyncState.objects.get(spec_key="lesson", object_id=str(lesson.pk)).payload_hash == ""
        out = StringIO()
        call_command("svolgo_setup_schema", "--execute", stdout=out)
    assert "Lesson: new fields" not in out.getvalue()
    assert _load(office)["lesson"].updated == 1
    assert office.store["Lesson"][str(lesson.pk)]["room_cost"] == 20.0
