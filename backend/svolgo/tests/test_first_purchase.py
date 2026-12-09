"""A Payment goes up with the "first purchase" badge of Pagamenti (Carlo,
2026-12-09): per student and school, her very first completed lesson
purchase is a single or a package, and when she started with a single, her
first real package is the conversion. The badge is computed by the page's
own code (commerce/report_views._first_purchases) and no table stores it."""

import uuid
from datetime import datetime, timezone as dt_tz
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext

from catalog.models import Package
from commerce.models import Transaction
from students.models import Student
from svolgo.registry import FIRST_PURCHASE_LABELS, spec_by_key
from svolgo.services import Syncer

pytestmark = pytest.mark.django_db

ON = dict(SVOLGO_SYNC_ENABLED=True, SVOLGO_BASE_URL="https://danzaclassica.dev.svolgo.ai",
          SVOLGO_API_KEY="k", SVOLGO_API_SECRET="s")
SINGLE, PACKAGE, AFTER = (FIRST_PURCHASE_LABELS[k] for k in ("single", "package", "package_after_single"))


@pytest.fixture
def shop(graph):
    school = graph["school"]
    single = Package.objects.create(school=school, credits=Decimal("1.0"), name_en="Single", is_drop_in=True)
    ten = Package.objects.create(school=school, credits=Decimal("10.0"), name_en="Ten")
    return {"school": school, "single": single, "ten": ten}


def _student(school, name):
    user = get_user_model().objects.create_user(email=f"{name}-{uuid.uuid4().hex[:6]}@example.com", password="x")
    return Student.objects.create(user=user, first_name=name.title(), last_name="Rossi", school=school)


def _tx(school, student, package, day, status="completed", typ="package"):
    return Transaction.objects.create(
        school=school, student=student, type=typ, product_id=package.id if package else None,
        product_name="x", amount=10, school_amount=10, status=status, payment_method="stripe",
        created_at=datetime(2026, 10, day, 12, tzinfo=dt_tz.utc),
    )


def _badges(office, *txs):
    return [office.store["Payment"][str(t.pk)].get("first_purchase") for t in txs]


def test_payments_carry_the_badge_of_the_payments_page(office, shop):
    school, single, ten = shop["school"], shop["single"], shop["ten"]
    anna, bea = _student(school, "anna"), _student(school, "bea")
    a1, a2, a3 = _tx(school, anna, single, 1), _tx(school, anna, single, 3), _tx(school, anna, ten, 5)
    b1, b2 = _tx(school, bea, ten, 2), _tx(school, bea, single, 4)
    shop_row = _tx(school, anna, None, 8, typ="shop")

    Syncer(office).sync_specs()

    assert _badges(office, a1, a2, a3) == [SINGLE, "", AFTER]
    assert _badges(office, b1, b2) == [PACKAGE, ""]
    assert _badges(office, shop_row) == [""]
    assert office.dropped == []


def test_the_badge_moves_when_her_first_purchase_is_refunded(office, shop):
    school = shop["school"]
    anna = _student(school, "anna")
    first, second = _tx(school, anna, shop["single"], 1), _tx(school, anna, shop["ten"], 3)
    Syncer(office).sync_specs()
    assert _badges(office, first, second) == [SINGLE, AFTER]

    first.status = "refunded"
    first.save()
    Syncer(office).sync_specs()  # the nightly reconcile: every payload compared
    assert _badges(office, first, second) == ["", PACKAGE]


def test_a_bulk_run_computes_the_badges_per_chunk_not_per_payment(office, shop):
    school = shop["school"]
    for n in range(6):
        student = _student(school, f"s{n}")
        _tx(school, student, shop["single"], 1)
        _tx(school, student, shop["ten"], 2)
    spec = spec_by_key("payment")
    payments = list(spec.queryset())

    spec.prepare(payments)
    with CaptureQueriesContext(connection) as queries:
        badges = [spec.payload(p, Syncer(office).links)["first_purchase"] for p in payments]
    assert badges.count(SINGLE) == 6 and badges.count(AFTER) == 6
    assert not [q for q in queries.captured_queries if 'FROM "transactions"' in q["sql"]]


def test_a_single_push_computes_its_own_badge(office, shop):
    school = shop["school"]
    anna = _student(school, "anna")
    _tx(school, anna, shop["single"], 1)
    second = _tx(school, anna, shop["ten"], 3)
    Syncer(office).push(Transaction.objects.get(pk=second.pk))
    assert _badges(office, second) == [AFTER]


@override_settings(**ON)
def test_a_purchase_saved_sends_her_other_purchases_at_that_school_again(graph, shop,
                                                                        django_capture_on_commit_callbacks):
    school = shop["school"]
    anna = _student(school, "anna")
    first, second = _tx(school, anna, shop["single"], 1), _tx(school, anna, shop["ten"], 3)
    other_student = _tx(school, _student(school, "bea"), shop["ten"], 3)

    with patch("svolgo.tasks.push_record_task.delay") as delay:
        with django_capture_on_commit_callbacks(execute=True):
            first.status = "refunded"
            first.save()
    sent = {call.args for call in delay.call_args_list}
    assert ("payment", str(first.pk)) in sent
    assert ("payment", str(second.pk)) in sent
    assert ("payment", str(other_student.pk)) not in sent


@override_settings(**ON)
def test_a_purchase_deleted_sends_her_other_purchases_again(graph, shop, django_capture_on_commit_callbacks):
    school = shop["school"]
    anna = _student(school, "anna")
    first, second = _tx(school, anna, shop["single"], 1), _tx(school, anna, shop["ten"], 3)

    with patch("svolgo.tasks.push_record_task.delay") as delay, patch("svolgo.tasks.remove_record_task.delay"):
        with django_capture_on_commit_callbacks(execute=True):
            first.delete()
    assert ("payment", str(second.pk)) in {call.args for call in delay.call_args_list}


def test_the_payment_module_offers_the_three_badges():
    field = next(f for f in spec_by_key("payment").module.fields if f.fieldname == "first_purchase")
    assert field.fieldtype == "Select"
    assert set(field.options.split("\n")) == {"", SINGLE, PACKAGE, AFTER}
