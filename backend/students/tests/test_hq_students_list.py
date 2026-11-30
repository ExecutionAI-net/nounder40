"""GET /api/hq/students/ is the list behind HQ's student pickers (the shop's
manual sale and the edit of a sale line). The picker downloads it once and
filters it as HQ types, so it has to hold the whole network.

It used to stop at the first 1000 students by name, with nothing in the
response saying anyone had been left out: once the network grew past that, a
student whose name sorted after them could not be found, by name or by e-mail
(Carlo, 2026-11-29: "Yanelis", registered a week earlier, visible in her
school and missing from the shop)."""
import uuid

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import Role
from schools.models import School
from students.models import Student

pytestmark = pytest.mark.django_db
User = get_user_model()
URL = "/api/hq/students/"


def _api(role=Role.HQ):
    """A real JWT, as the shop sends it: the HQ section guard is middleware
    that reads the token itself and never sees `force_authenticate`."""
    user = User.objects.create(
        email=f"u-{uuid.uuid4().hex[:8]}@example.com", role=role, roles=[role],
        hq_sub_role="owner" if role == Role.HQ else "",
    )
    api = APIClient()
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(user).access_token}")
    return api


def _school(name="Barcelona"):
    return School.objects.create(name=name, slug=f"s-{uuid.uuid4().hex[:8]}", email="s@example.com")


def _student(name, school=None, email=None):
    email = email or f"stu-{uuid.uuid4().hex[:8]}@example.com"
    user = User.objects.create(email=email, role=Role.STUDENT, roles=[Role.STUDENT])
    return Student.objects.create(user=user, name=name, email=email, school=school)


def _crowd(count):
    """`count` students whose names all sort before a "Y"."""
    users = [
        User(email=f"crowd-{i:05d}-{uuid.uuid4().hex[:6]}@example.com", role=Role.STUDENT, roles=[Role.STUDENT])
        for i in range(count)
    ]
    User.objects.bulk_create(users)
    Student.objects.bulk_create([Student(user=u, name=f"Anna {i:05d}", email=u.email) for i, u in enumerate(users)])


def test_a_student_past_the_first_thousand_by_name_is_in_the_list():
    """The live case: more than 1000 students, hers the last name of all."""
    _crowd(1000)
    late = _student("Yanelis Velazco", school=_school(), email="yanelis@example.com")

    rows = _api().get(URL).json()

    assert len(rows) == 1001
    assert rows[-1] == {
        "id": str(late.id), "name": "Yanelis Velazco", "email": "yanelis@example.com",
        "schools": {"name": "Barcelona"},
    }


def test_the_list_is_one_query_however_many_students():
    """No cap is affordable because the list stays one light query: more
    students and more schools add rows, never queries."""
    barcelona, madrid = _school("Barcelona"), _school("Madrid")
    api = _api()

    def queries_for_the_list():
        with CaptureQueriesContext(connection) as queries:
            rows = api.get(URL).json()
        return len(rows), [q["sql"] for q in queries if '"students"' in q["sql"]], len(queries)

    _student("Student 0", school=barcelona)
    one_row, one_students_sql, one_total = queries_for_the_list()
    for i in range(1, 7):
        _student(f"Student {i}", school=(barcelona, madrid, None)[i % 3])
    seven_rows, seven_students_sql, seven_total = queries_for_the_list()

    assert (one_row, seven_rows) == (1, 7)
    assert len(seven_students_sql) == 1, seven_students_sql
    assert seven_total == one_total


def test_rows_are_sorted_by_name_and_carry_the_school():
    school = _school()
    _student("Zoe", school=school)
    _student("Bea")

    rows = _api().get(URL).json()

    assert [(r["name"], r["schools"]) for r in rows] == [("Bea", None), ("Zoe", {"name": "Barcelona"})]


def test_q_narrows_by_name_or_email():
    _student("Yanelis Velazco", email="yv@example.com")
    _student("Marta Rossi", email="marta@example.com")

    api = _api()

    assert [r["name"] for r in api.get(URL, {"q": "velaz"}).json()] == ["Yanelis Velazco"]
    assert [r["name"] for r in api.get(URL, {"q": "MARTA@"}).json()] == ["Marta Rossi"]
    assert api.get(URL, {"q": "nobody"}).json() == []


def test_only_hq_reads_the_network_list():
    _student("Yanelis Velazco")

    assert _api(role=Role.SCHOOL).get(URL).status_code == 403
    assert _api(role=Role.STUDENT).get(URL).status_code == 403
