"""A closure can name the courses that go on while the school is shut
(`SchoolClosure.open_courses`).

Carlo's case (2026-12-13): the school closes from Dec 23 to Jan 10, the
classes in the room stop and the Zoom ones go on. Until now a closure blocked
the whole day for every lesson, so the Zoom students could not book -- while
the closure form already told the school to leave their packages out of the
days given back "because their lessons go on". Now the school says which
courses go on, course by course: their lessons stay bookable and can be
scheduled on those days, every other lesson is blocked as before.

It says which lessons take place, not who gets days back: that stays
`excluded_packages`, which the form proposes from this list
(`/api/school/closures/form-options/`)."""
import uuid
from datetime import date, time, timedelta
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import Role
from bookings.services import BookingError, book_lesson, package_covers_course
from catalog.models import Course, Lesson, LessonType, Package
from catalog.services import date_in_school_closure, lesson_in_school_closure, prime_closure_cache
from schools.models import School, SchoolClosure, SchoolMembership, SchoolRole, SchoolStudent
from students.models import Student, StudentPackage

pytestmark = pytest.mark.django_db
User = get_user_model()

START = date.today() + timedelta(days=10)
END = START + timedelta(days=18)  # 19 days, like Dec 23 - Jan 10
INSIDE = START + timedelta(days=5)


@pytest.fixture(autouse=True)
def _forget_role_matrix():
    """_school() rewrites the `admin` SchoolRole and the section guard caches
    the matrix in-process for 30 s: expire it for the next module."""
    from core import section_guard

    yield
    section_guard._matrix_cache["expires"] = 0.0


def _school():
    from core import section_guard

    SchoolRole.objects.update_or_create(
        key="admin", defaults={"label": "Admin", "builtin": True, "permissions": ["settings", "courses", "lessons"]},
    )
    section_guard._matrix_cache["expires"] = 0.0
    return School.objects.create(name="S", slug=f"s-{uuid.uuid4().hex[:8]}", email="s@example.com", active=True)


def _client(school):
    user = User.objects.create(
        email=f"sch-{uuid.uuid4().hex[:8]}@example.com", role=Role.SCHOOL, roles=[Role.SCHOOL], active_school=school,
    )
    SchoolMembership.objects.create(profile=user, school=school, sub_role="admin")
    client = APIClient()  # a real JWT: force_authenticate would slip past the section guard
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(user).access_token}")
    return client


def _type(name="Classico"):
    return LessonType.objects.create(code=f"lt-{uuid.uuid4().hex[:6]}", name_en=name, name_it=name)


def _course(school, lesson_type, name, *, online=False, **kw):
    return Course.objects.create(
        school=school, lesson_type=lesson_type, name=name, is_online=online, credit_cost=Decimal("1"),
        min_booking_notice_hours=0, **kw,
    )


def _lesson(course, day=INSIDE, *, hour=10):
    return Lesson.objects.create(
        school=course.school, course=course, lesson_type=course.lesson_type, is_online=course.is_online, date=day,
        start_time=time(hour, 0), end_time=time(hour + 1, 0), max_capacity=10, status="scheduled",
    )


def _student(school):
    user = User.objects.create(email=f"stu-{uuid.uuid4().hex[:8]}@example.com", role=Role.STUDENT, roles=[Role.STUDENT])
    student = Student.objects.create(user=user, name="Anna", school=school)
    SchoolStudent.objects.create(school=school, student=student)
    StudentPackage.objects.create(
        student=student, school=school, package=Package.objects.create(school=school, credits=10), credits_total=10,
        credits_remaining=10, expires_at=timezone.now() + timedelta(days=90),
    )
    return student


@pytest.fixture
def xmas():
    """The school over Christmas: a class in the room and its Zoom twin, the
    closure letting only the Zoom course go on."""
    school = _school()
    lesson_type = _type()
    in_room = _course(school, lesson_type, "Classico")
    on_zoom = _course(school, lesson_type, "Classico online", online=True)
    closure = SchoolClosure.objects.create(school=school, date=START, end_date=END, open_courses=[str(on_zoom.id)])
    return {"school": school, "in_room": in_room, "on_zoom": on_zoom, "closure": closure, "lesson_type": lesson_type}


# ------------------------------------------------------------------ the rule
def test_the_course_that_goes_on_is_bookable_and_the_others_are_not(xmas):
    student = _student(xmas["school"])
    assert book_lesson(student, _lesson(xmas["on_zoom"])).status == "confirmed"
    with pytest.raises(BookingError, match="school_closed"):
        book_lesson(student, _lesson(xmas["in_room"]))


def test_a_closure_that_names_no_course_closes_everything_as_before(xmas):
    xmas["closure"].open_courses = []
    xmas["closure"].save()
    with pytest.raises(BookingError, match="school_closed"):
        book_lesson(_student(xmas["school"]), _lesson(xmas["on_zoom"]))


def test_the_day_itself_and_a_lesson_with_no_course_stay_closed(xmas):
    school = xmas["school"]
    assert date_in_school_closure(school.id, INSIDE) is True  # asked about the day, no course in mind
    assert date_in_school_closure(school.id, INSIDE, course_id=xmas["on_zoom"].id) is False
    assert date_in_school_closure(school.id, INSIDE, course_id=xmas["in_room"].id) is True
    assert date_in_school_closure(school.id, END + timedelta(days=1), course_id=xmas["in_room"].id) is False
    orphan = Lesson.objects.create(
        school=school, date=INSIDE, start_time=time(9, 0), end_time=time(10, 0), max_capacity=5, status="scheduled",
    )
    assert lesson_in_school_closure(orphan) is True


def test_two_closures_on_the_same_day_must_both_let_the_course_through(xmas):
    """A second closure on top (a strike, a flood) names nothing: it closes
    what the first one left open."""
    flood = SchoolClosure.objects.create(school=xmas["school"], date=INSIDE)
    lesson = _lesson(xmas["on_zoom"])
    assert lesson_in_school_closure(lesson) is True
    flood.open_courses = [str(xmas["on_zoom"].id)]
    flood.save()
    assert lesson_in_school_closure(lesson) is False


def test_the_page_cache_gives_the_same_answers_in_one_query(xmas):
    lessons = [
        _lesson(course, START + timedelta(days=offset), hour=9 + i)
        for i, course in enumerate((xmas["in_room"], xmas["on_zoom"])) for offset in (-1, 0, 5, 18, 19)
    ]
    cache: dict = {}
    with CaptureQueriesContext(connection) as queries:
        prime_closure_cache(cache, lessons)
        answers = [lesson_in_school_closure(lesson, cache) for lesson in lessons]
    assert len(queries) == 1
    assert answers == [lesson_in_school_closure(lesson) for lesson in lessons]
    assert answers == [False, True, True, True, False] + [False] * 5


# ------------------------------------------------------------- what students see
def test_the_student_sees_only_the_other_lessons_as_closed(xmas):
    school = xmas["school"]
    student = _student(school)
    api = APIClient()
    api.force_authenticate(student.user)
    zoom, room = _lesson(xmas["on_zoom"]), _lesson(xmas["in_room"], hour=12)

    rows = api.get("/api/student/lessons/", {"school_id": str(school.id)}).json()
    rows = rows["results"] if isinstance(rows, dict) else rows
    by_id = {row["id"]: row for row in rows}
    assert by_id[str(zoom.id)]["school_closed"] is False
    assert by_id[str(room.id)]["school_closed"] is True
    # and the confirm modal, which asks before offering "book now"
    assert api.get(f"/api/student/lessons/{zoom.id}/purchase-options/").json()["school_closed"] is False
    assert api.get(f"/api/student/lessons/{room.id}/purchase-options/").json()["school_closed"] is True


# ------------------------------------------------------------- the timetable
def test_a_lesson_can_be_added_only_to_the_course_that_goes_on(xmas):
    client = _client(xmas["school"])

    def add(course):
        return client.post("/api/school/classes/", {
            "course_id": str(course.id), "date": INSIDE.isoformat(), "start_time": "10:00", "duration_minutes": 60,
            "frequency": "single",
        }, format="json")

    assert add(xmas["on_zoom"]).json() == {"created": 1, "skipped_closure_dates": []}
    refused = add(xmas["in_room"])
    assert refused.status_code == 400 and refused.json() == {"error": "school_closed", "date": INSIDE.isoformat()}


def test_a_weekly_run_skips_the_closure_only_for_the_other_courses(xmas):
    client = _client(xmas["school"])

    def weekly(course):
        return client.post("/api/school/classes/", {
            "course_id": str(course.id), "date": (START - timedelta(days=7)).isoformat(),
            "end_date": (END + timedelta(days=7)).isoformat(), "start_time": "10:00", "duration_minutes": 60,
            "frequency": "weekly",
        }, format="json").json()

    assert weekly(xmas["on_zoom"])["skipped_closure_dates"] == []
    skipped = weekly(xmas["in_room"])["skipped_closure_dates"]
    assert skipped and all(START <= date.fromisoformat(day) <= END for day in skipped)
    inside = Lesson.objects.filter(school=xmas["school"], date__gte=START, date__lte=END)
    assert set(inside.values_list("course_id", flat=True)) == {xmas["on_zoom"].id}


def test_a_lesson_can_be_moved_into_the_closure_only_for_the_course_that_goes_on(xmas):
    client = _client(xmas["school"])
    before = START - timedelta(days=2)
    zoom, room = _lesson(xmas["on_zoom"], before), _lesson(xmas["in_room"], before, hour=12)

    moved = client.patch(f"/api/school/classes/{zoom.id}/", {"date": INSIDE.isoformat()}, format="json")
    assert moved.status_code == 200, moved.content
    refused = client.patch(f"/api/school/classes/{room.id}/", {"date": INSIDE.isoformat()}, format="json")
    assert refused.status_code == 400 and refused.json()["error"] == "school_closed"


# ------------------------------------------------------------------ the API
def test_the_closure_is_saved_with_its_courses_and_refuses_what_is_not_the_schools(xmas):
    school = xmas["school"]
    client = _client(school)
    body = {"date": (END + timedelta(days=30)).isoformat(), "type": "full_day"}

    res = client.post("/api/school/closures/", {**body, "open_courses": [str(xmas["on_zoom"].id)] * 2}, format="json")
    assert res.status_code == 201, res.content
    assert res.json()["open_courses"] == [str(xmas["on_zoom"].id)]  # once

    someone_elses = _course(_school(), _type(), "Altrove")
    for bad in ([str(someone_elses.id)], [str(uuid.uuid4())], ["not-an-id"], "all", [1]):
        res = client.post("/api/school/closures/", {
            **body, "date": (END + timedelta(days=40)).isoformat(), "open_courses": bad,
        }, format="json")
        assert res.status_code == 400 and "open_courses" in res.json(), (bad, res.content)

    # left unsaid: the whole school is closed, as every closure was before
    res = client.post("/api/school/closures/", {**body, "date": (END + timedelta(days=50)).isoformat()}, format="json")
    assert res.status_code == 201 and res.json()["open_courses"] == []


def test_changing_the_courses_moves_no_package(xmas):
    """Which lessons take place is not who gets days back: a package's expiry
    follows `extends_packages` / `excluded_packages` only."""
    school, closure = xmas["school"], xmas["closure"]
    closure.extends_packages = True
    closure.save()
    student = _student(school)
    package = StudentPackage.objects.get(student=student)
    package.refresh_from_db()
    expiry = package.expires_at

    res = _client(school).patch(f"/api/school/closures/{closure.id}/", {"open_courses": []}, format="json")
    assert res.status_code == 200, res.content
    package.refresh_from_db()
    assert package.expires_at == expiry


# ----------------------------------------------------------- the form's options
def test_the_form_gets_the_courses_and_what_each_package_is_good_for(xmas):
    school, lesson_type = xmas["school"], xmas["lesson_type"]
    other_type = _type("Punte")
    punte = _course(school, other_type, "Punte")
    _course(school, lesson_type, "Vecchio corso", active=False)
    _course(school, lesson_type, "Workshop in attesa", is_special_event=True, event_status="pending")
    workshop = _course(school, lesson_type, "Workshop di Natale", is_special_event=True, event_status="approved")
    nameless = _course(school, other_type, "", online=True)

    everything = Package.objects.create(school=school, credits=10, name_it="Tutto")
    zoom_only = Package.objects.create(school=school, credits=10, name_it="Zoom", mode_filter="online")
    room_only = Package.objects.create(school=school, credits=10, name_it="Sala", mode_filter="in_person")
    punte_only = Package.objects.create(school=school, credits=10, name_it="Punte", allowed_lesson_types=[str(other_type.id)])
    Package.objects.create(school=school, credits=1, name_it="Singola", is_drop_in=True)
    ticket = Package.objects.create(school=school, credits=1, name_it="Biglietto", event=workshop)
    Package.objects.create(school=None, credits=10, name_it="HQ")

    body = _client(school).get("/api/school/closures/form-options/").json()

    listed = {course["id"]: course for course in body["courses"]}
    assert set(listed) == {str(c.id) for c in (xmas["in_room"], xmas["on_zoom"], punte, workshop, nameless)}
    assert listed[str(xmas["on_zoom"].id)] == {
        "id": str(xmas["on_zoom"].id), "name": "Classico online", "is_online": True, "is_special_event": False,
        "lesson_type": {"name_it": "Classico", "name_en": "Classico", "name_fr": "", "name_es": ""},
    }
    assert listed[str(nameless.id)]["name"] == "" and listed[str(nameless.id)]["lesson_type"]["name_it"] == "Punte"
    assert listed[str(workshop.id)]["is_special_event"] is True

    ids = lambda *courses: sorted(str(c.id) for c in courses)  # noqa: E731
    coverage = {package: sorted(courses) for package, courses in body["coverage"].items()}
    # an event is paid only by its own ticket, which the form does not list
    assert coverage[str(everything.id)] == ids(xmas["in_room"], xmas["on_zoom"], punte, nameless)
    assert coverage[str(zoom_only.id)] == ids(xmas["on_zoom"], nameless)
    assert coverage[str(room_only.id)] == ids(xmas["in_room"], punte)
    assert coverage[str(punte_only.id)] == ids(punte, nameless)
    assert set(coverage) == {str(p.id) for p in (everything, zoom_only, room_only, punte_only)}
    assert str(ticket.id) not in coverage


def test_what_a_package_is_good_for_is_what_booking_would_accept(xmas):
    """The form's coverage and the booking engine must never disagree: a
    package said to cover a course books its lessons, one said not to is
    refused."""
    school = xmas["school"]
    zoom_only = Package.objects.create(school=school, credits=10, mode_filter="online")
    assert package_covers_course(zoom_only, xmas["on_zoom"]) is True
    assert package_covers_course(zoom_only, xmas["in_room"]) is False

    user = User.objects.create(email=f"stu-{uuid.uuid4().hex[:8]}@example.com", role=Role.STUDENT, roles=[Role.STUDENT])
    student = Student.objects.create(user=user, name="Zoe", school=school)
    SchoolStudent.objects.create(school=school, student=student)
    StudentPackage.objects.create(
        student=student, school=school, package=zoom_only, credits_total=10, credits_remaining=10,
        expires_at=timezone.now() + timedelta(days=90),
    )
    after = END + timedelta(days=3)
    assert book_lesson(student, _lesson(xmas["on_zoom"], after)).status == "confirmed"
    with pytest.raises(BookingError):
        book_lesson(student, _lesson(xmas["in_room"], after, hour=12))


def test_a_course_with_lessons_in_the_room_and_on_zoom_counts_for_both_packages(xmas):
    """A lesson carries its own delivery mode (a schedule or a single class of
    a room course can be on Zoom) and that is what a booking checks: the form
    reads the lessons each course has ahead, the course's own flag only when
    it has none."""
    school, lesson_type = xmas["school"], xmas["lesson_type"]
    zoom_only = Package.objects.create(school=school, credits=10, mode_filter="online")
    room_only = Package.objects.create(school=school, credits=10, mode_filter="in_person")
    after = END + timedelta(days=3)

    mixed = _course(school, lesson_type, "Misto")  # held in the room, Wednesdays on Zoom
    _lesson(mixed, after)
    on_zoom = _lesson(mixed, after + timedelta(days=2), hour=12)
    Lesson.objects.filter(pk=on_zoom.pk).update(is_online=True)

    moved_online = _course(school, lesson_type, "Passato su Zoom")  # the flag says room, the lessons say Zoom
    Lesson.objects.filter(pk=_lesson(moved_online, after, hour=14).pk).update(is_online=True)
    # what is over or called off says nothing about the lessons ahead
    _lesson(moved_online, date.today() - timedelta(days=3), hour=14)
    Lesson.objects.filter(pk=_lesson(moved_online, after, hour=16).pk).update(status="cancelled")

    assert package_covers_course(zoom_only, mixed) and package_covers_course(room_only, mixed)
    assert package_covers_course(zoom_only, moved_online) is True
    assert package_covers_course(room_only, moved_online) is False
    # no lesson ahead: the course as it is set up
    assert package_covers_course(room_only, xmas["in_room"]) and not package_covers_course(zoom_only, xmas["in_room"])

    client = _client(school)
    with CaptureQueriesContext(connection) as queries:
        coverage = client.get("/api/school/closures/form-options/").json()["coverage"]
    assert str(mixed.id) in coverage[str(zoom_only.id)] and str(mixed.id) in coverage[str(room_only.id)]
    assert str(moved_online.id) in coverage[str(zoom_only.id)]
    assert str(moved_online.id) not in coverage[str(room_only.id)]
    # one query for the lessons of every course, not one per course and package
    assert sum('FROM "lessons"' in q["sql"] for q in queries) == 1


def test_the_form_options_are_those_of_the_school_being_looked_at(xmas):
    school = xmas["school"]
    elsewhere = _school()
    _course(elsewhere, _type(), "Altrove")

    def get(user, **params):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(user).access_token}")
        return client.get("/api/school/closures/form-options/", params)

    hq = User.objects.create(
        email=f"hq-{uuid.uuid4().hex[:8]}@example.com", role=Role.HQ, roles=[Role.HQ], hq_sub_role="owner",
    )
    Package.objects.create(school=None, credits=10, name_it="HQ")
    # HQ with no school in mind: nothing, and never HQ's own packages
    assert get(hq).json() == {"courses": [], "coverage": {}}
    # HQ drilling into a school: that school's, as the list of closures does
    body = get(hq, school=str(school.id)).json()
    assert {course["id"] for course in body["courses"]} == {str(xmas["in_room"].id), str(xmas["on_zoom"].id)}
    assert get(hq, school="not-an-id").status_code == 400


def test_a_package_ticked_back_by_hand_gets_its_days(xmas):
    """The form warns that a package left out whose courses all stop gets
    neither lessons nor days, and the school ticks it back: the empty list it
    then sends is its answer, not a list left unsaid."""
    school = xmas["school"]
    flagged = Package.objects.create(school=school, credits=10, name_it="Zoom", extended_by_closures=False)
    client = _client(school)
    body = {"type": "full_day", "extends_packages": True}

    res = client.post("/api/school/closures/", {
        **body, "date": (END + timedelta(days=30)).isoformat(), "excluded_packages": [],
    }, format="json")
    assert res.status_code == 201, res.content
    assert res.json()["excluded_packages"] == []
    # left unsaid (a bare API call): the proposal, as before
    res = client.post("/api/school/closures/", {**body, "date": (END + timedelta(days=40)).isoformat()}, format="json")
    assert res.status_code == 201 and res.json()["excluded_packages"] == [str(flagged.id)]


def test_a_saved_closure_takes_courses_of_its_own_school_only(xmas):
    """The lists of a saved closure are checked against the closure's school,
    whatever school the payload names."""
    elsewhere = _school()
    foreign = _course(elsewhere, _type(), "Altrove")
    closure = xmas["closure"]

    res = _client(xmas["school"]).patch(f"/api/school/closures/{closure.id}/", {
        "school": str(elsewhere.id), "open_courses": [str(foreign.id)],
    }, format="json")
    assert res.status_code == 400 and "open_courses" in res.json(), res.content
    closure.refresh_from_db()
    assert closure.school_id == xmas["school"].id and closure.open_courses == [str(xmas["on_zoom"].id)]


# ------------------------------------------------------------ editing a saved one
def test_the_edit_form_rewrites_a_saved_closure(xmas):
    """"Edit" on a saved closure (School > Settings) sends the form back as a
    PATCH: the dates, the note, the courses and whether the days are given
    back -- the list of packages only while they are. The packages follow the
    closure as rewritten, not as first saved."""
    school, closure = xmas["school"], xmas["closure"]
    package = StudentPackage.objects.get(student=_student(school))
    base = package.expires_at
    client = _client(school)
    url = f"/api/school/closures/{closure.id}/"
    both = sorted([str(xmas["on_zoom"].id), str(xmas["in_room"].id)])

    # the days are given back from now on, and a second course goes on
    res = client.patch(url, {
        "date": START.isoformat(), "end_date": END.isoformat(), "notes": "Natale", "extends_packages": True,
        "excluded_packages": [], "open_courses": both,
    }, format="json")
    assert res.status_code == 200, res.content
    body = res.json()
    assert (body["notes"], body["extended_count"], sorted(body["open_courses"])) == ("Natale", 1, both)
    package.refresh_from_db()
    whole = package.expires_at
    assert whole > base

    # a shorter closure gives fewer days
    res = client.patch(url, {
        "date": START.isoformat(), "end_date": (START + timedelta(days=3)).isoformat(), "notes": "Natale",
        "extends_packages": True, "excluded_packages": [], "open_courses": both,
    }, format="json")
    assert res.status_code == 200, res.content
    package.refresh_from_db()
    assert base < package.expires_at < whole

    # no days given back any more: the form sends no list of packages, and the
    # one a closure was saved with is left as it was
    SchoolClosure.objects.filter(pk=closure.pk).update(excluded_packages=["kept-as-saved"])
    res = client.patch(url, {
        "date": START.isoformat(), "end_date": None, "notes": "", "extends_packages": False, "open_courses": [],
    }, format="json")
    assert res.status_code == 200, res.content
    body = res.json()
    assert (body["end_date"], body["extended_count"], body["open_courses"]) == (None, 0, [])
    assert body["excluded_packages"] == ["kept-as-saved"]
    package.refresh_from_db()
    assert package.expires_at == base
    # and the closure is a whole-school one again
    with pytest.raises(BookingError, match="school_closed"):
        book_lesson(Student.objects.get(pk=package.student_id), _lesson(xmas["on_zoom"], START))


def test_a_saved_closure_can_still_be_saved_after_a_course_or_a_package_is_gone(xmas):
    """What a saved closure already names is not asked about again: a course
    or a package deleted since must not make every later save fail."""
    school, closure = xmas["school"], xmas["closure"]
    gone_course, gone_package = str(uuid.uuid4()), str(uuid.uuid4())
    SchoolClosure.objects.filter(pk=closure.pk).update(
        open_courses=[str(xmas["on_zoom"].id), gone_course], excluded_packages=[gone_package], extends_packages=True,
    )
    client = _client(school)
    url = f"/api/school/closures/{closure.id}/"

    res = client.patch(url, {
        "notes": "Natale", "open_courses": [str(xmas["on_zoom"].id), gone_course], "excluded_packages": [gone_package],
    }, format="json")
    assert res.status_code == 200, res.content
    assert res.json()["open_courses"] == [str(xmas["on_zoom"].id), gone_course]
    # taken off the list, it is gone for good; a new unknown id is still refused
    res = client.patch(url, {"open_courses": [str(xmas["on_zoom"].id)]}, format="json")
    assert res.status_code == 200 and res.json()["open_courses"] == [str(xmas["on_zoom"].id)]
    for field, value in (("open_courses", [gone_course]), ("excluded_packages", [str(uuid.uuid4())])):
        res = client.patch(url, {field: value}, format="json")
        assert res.status_code == 400 and field in res.json(), res.content


def test_what_a_package_is_good_for_is_read_on_the_days_of_the_closure(xmas):
    """One Zoom class next week does not make a room course count as "on
    Zoom" over Christmas: the form asks about the closure's own days, and the
    lessons ahead answer only for a course with none on those days."""
    school, lesson_type = xmas["school"], xmas["lesson_type"]
    zoom_only = Package.objects.create(school=school, credits=10, mode_filter="online")
    room_only = Package.objects.create(school=school, credits=10, mode_filter="in_person")
    client = _client(school)

    room = _course(school, lesson_type, "Sala, un recupero su Zoom")
    one_off = _lesson(room, START - timedelta(days=3))
    Lesson.objects.filter(pk=one_off.pk).update(is_online=True)
    _lesson(room, INSIDE)
    elsewhere = _course(school, lesson_type, "Fuori dalla chiusura")  # no lesson on those days
    Lesson.objects.filter(pk=_lesson(elsewhere, END + timedelta(days=5)).pk).update(is_online=True)

    def coverage(**params):
        return client.get("/api/school/closures/form-options/", params).json()["coverage"]

    days = {"from": START.isoformat(), "to": END.isoformat()}
    over_the_closure, with_no_dates = coverage(**days), coverage()
    assert str(room.id) not in over_the_closure[str(zoom_only.id)]
    assert str(room.id) in over_the_closure[str(room_only.id)]
    assert str(room.id) in with_no_dates[str(zoom_only.id)] and str(room.id) in with_no_dates[str(room_only.id)]
    # no lesson on those days: the ones ahead say what the course is
    assert str(elsewhere.id) in over_the_closure[str(zoom_only.id)]
    assert str(elsewhere.id) not in over_the_closure[str(room_only.id)]
    # a single day, and the day of the Zoom class itself
    assert str(room.id) not in coverage(**{"from": INSIDE.isoformat()})[str(zoom_only.id)]
    the_zoom_day = coverage(**{"from": one_off.date.isoformat()})
    assert str(room.id) in the_zoom_day[str(zoom_only.id)] and str(room.id) not in the_zoom_day[str(room_only.id)]
    # a closure already past is still read on its own days
    old = _lesson(room, date.today() - timedelta(days=20))
    Lesson.objects.filter(pk=old.pk).update(is_online=True)
    assert str(room.id) in coverage(**{"from": old.date.isoformat()})[str(zoom_only.id)]

    assert client.get("/api/school/closures/form-options/", {"from": "tomorrow"}).status_code == 400
    with CaptureQueriesContext(connection) as queries:
        coverage(**days)
    assert sum('FROM "lessons"' in q["sql"] for q in queries) == 1
