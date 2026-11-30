"""Two HQ lists used to stop at a fixed number of rows, with nothing in the
response saying anything had been left out — the same cut that hid a student
from the shop's picker (students/tests/test_hq_students_list.py):

- the students tab of HQ Reports read the first 2000 students by name, so the
  ones sorting last were missing and "total students" stopped at 2000;
- the shop's sales log read the latest 500 lines, so an older month could not
  be opened and its totals were short.

Both pages filter, total and export the rows they are handed, so both lists
are now whole (Carlo, 2026-11-29)."""
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import Role
from commerce.models import ShopProduct, ShopSale
from schools.models import School
from students.models import Student

pytestmark = pytest.mark.django_db
User = get_user_model()
REPORT = "/api/hq/reports/detailed/"
SALES = "/api/hq/shop-sales/"


def _api():
    """A real JWT: the HQ section guard reads the token itself."""
    hq = User.objects.create(
        email=f"hq-{uuid.uuid4().hex[:8]}@example.com", role=Role.HQ, roles=[Role.HQ], hq_sub_role="owner"
    )
    api = APIClient()
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(hq).access_token}")
    return api


def _crowd(count):
    """`count` students whose names all sort before a "Y"."""
    users = [
        User(email=f"crowd-{i:05d}-{uuid.uuid4().hex[:6]}@example.com", role=Role.STUDENT, roles=[Role.STUDENT])
        for i in range(count)
    ]
    User.objects.bulk_create(users)
    Student.objects.bulk_create([Student(user=u, name=f"Anna {i:05d}", email=u.email) for i, u in enumerate(users)])


def test_the_students_report_lists_the_students_past_the_first_two_thousand():
    _crowd(2000)
    school = School.objects.create(name="Barcelona", slug=f"s-{uuid.uuid4().hex[:8]}", email="s@example.com")
    user = User.objects.create(email="yanelis@example.com", role=Role.STUDENT, roles=[Role.STUDENT])
    late = Student.objects.create(user=user, name="Yanelis Velazco", email=user.email, school=school)

    data = _api().get(REPORT, {"tab": "students"}).json()

    assert len(data["rows"]) == 2001
    assert data["kpis"]["total_students"] == 2001
    assert data["rows"][-1]["id"] == str(late.id)
    assert data["rows"][-1]["school"] == "Barcelona"


def test_the_sales_log_goes_back_past_the_latest_five_hundred_lines():
    product = ShopProduct.objects.create(school=None, name="Scarpette", price=Decimal("25.00"))
    today = date(2026, 11, 29)
    ShopSale.objects.bulk_create([
        ShopSale(product=product, qty=1, unit_price=Decimal("25.00"), total=Decimal("25.00"), sold_at=today)
        for _ in range(500)
    ])
    oldest = ShopSale.objects.create(
        product=product, qty=2, unit_price=Decimal("25.00"), total=Decimal("50.00"), sold_at=today - timedelta(days=400)
    )

    rows = _api().get(SALES).json()

    assert len(rows) == 501
    # most recent first: the old line is the last one, and it is there
    assert rows[-1]["id"] == str(oldest.id)
    assert sum(Decimal(r["total"]) for r in rows) == Decimal("12550.00")


def test_the_sales_log_is_one_query_however_many_lines():
    """What makes the whole log affordable: lines add rows, never queries —
    the names of product, student and school come with the same read."""
    school = School.objects.create(name="Barcelona", slug=f"s-{uuid.uuid4().hex[:8]}", email="s@example.com")
    user = User.objects.create(email="buyer@example.com", role=Role.STUDENT, roles=[Role.STUDENT])
    student = Student.objects.create(user=user, name="Yanelis Velazco", email=user.email, school=school)
    product = ShopProduct.objects.create(school=None, name="Scarpette", price=Decimal("25.00"))
    api = _api()

    def sell(count):
        ShopSale.objects.bulk_create([
            ShopSale(
                product=product, student=student, school=school, qty=1, unit_price=Decimal("25.00"),
                total=Decimal("25.00"),
            )
            for _ in range(count)
        ])

    def read():
        with CaptureQueriesContext(connection) as queries:
            rows = api.get(SALES).json()
        return rows, len(queries)

    sell(1)
    one_line, queries_for_one = read()
    sell(30)
    many_lines, queries_for_many = read()

    assert (len(one_line), len(many_lines)) == (1, 31)
    assert queries_for_many == queries_for_one
    assert many_lines[0]["shop_products"] == {"name": "Scarpette"}
    assert many_lines[0]["students"] == {"name": "Yanelis Velazco"}
    assert many_lines[0]["schools"] == {"name": "Barcelona"}
