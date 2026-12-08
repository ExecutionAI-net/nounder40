import uuid
from datetime import date, time, timedelta
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone

from svolgo.registry import FIELDSETS, modules
from svolgo.schema import ensure_schema

from .fake_office import FakeOffice


def _uid():
    return uuid.uuid4().hex[:8]


@pytest.fixture(autouse=True)
def lesson_refresh(monkeypatch):
    """No test reaches the real broker or the real cache: the delayed
    "send this lesson again" (signals._queue_lesson_refresh) lands in this
    mock, and its once-per-burst marker in a cache of the test's own."""
    from unittest.mock import MagicMock

    from django.core.cache.backends.locmem import LocMemCache

    from svolgo import signals, tasks

    own_cache = LocMemCache(f"svolgo-tests-{_uid()}", {})
    monkeypatch.setattr(signals, "cache", own_cache)
    queued = MagicMock()
    monkeypatch.setattr(tasks.refresh_lesson_task, "apply_async", queued)
    return queued


@pytest.fixture
def office():
    """A fake office that already holds our schema, as after svolgo_setup_schema."""
    fake = FakeOffice()
    ensure_schema(fake, modules(), FIELDSETS, dry_run=False)
    fake.calls.clear()
    return fake


@pytest.fixture
def graph(db):
    """One row of every mirrored type, linked the way the platform links them."""
    from bookings.models import Attendance, Booking
    from catalog.models import AttendanceStatus, Course, Lesson, LessonType, Package
    from commerce.models import (DiscountCode, ShopOrder, ShopProduct, ShopProductVariant, ShopReferrer, ShopSale,
                                 Transaction)
    from schools.models import School, SchoolClosure, SchoolLocation, SchoolRoom, SchoolStudent
    from students.models import (ManualCreditGrant, Student, StudentDocument, StudentPackage,
                                 StudentPackageExtension)
    from teachers.models import CompensationPlan, Teacher, TeacherCompensationPayment, TeacherSchool

    User = get_user_model()
    now = timezone.now()
    g = {}
    g["school"] = School.objects.create(name="Danza Milano", slug=f"milano-{_uid()}", email=f"m-{_uid()}@example.com",
                                        active=True, city="Milano")
    g["location"] = SchoolLocation.objects.create(school=g["school"], name="Sede centrale", address="Via Roma 1")
    g["room"] = SchoolRoom.objects.create(location=g["location"], name="Sala A", capacity=12)
    g["closure"] = SchoolClosure.objects.create(school=g["school"], date=date(2026, 12, 24),
                                                end_date=date(2026, 12, 26))
    student_user = User.objects.create(email=f"anna-{_uid()}@example.com")
    g["student"] = Student.objects.create(user=student_user, first_name="Anna", last_name="Bianchi",
                                          email=student_user.email, phone="+39 333 1234567", school=g["school"],
                                          date_of_birth=date(1980, 5, 4))
    g["teacher"] = Teacher.objects.create(name="Carla Verdi", first_name="Carla", last_name="Verdi",
                                          email=f"carla-{_uid()}@example.com")
    g["enrollment"] = SchoolStudent.objects.create(school=g["school"], student=g["student"])
    g["lesson_type"] = LessonType.objects.create(code=f"barre-{_uid()}", name_it="Barre a terra")
    g["plan"] = CompensationPlan.objects.create(school=g["school"], name="Standard", base_fee=Decimal("30"))
    g["teacher_school"] = TeacherSchool.objects.create(teacher=g["teacher"], school=g["school"],
                                                       compensation_plan=g["plan"])
    g["course"] = Course.objects.create(school=g["school"], lesson_type=g["lesson_type"], teacher=g["teacher"],
                                        room=g["room"], name="Barre lunedì", start_time=time(18, 0))
    g["lesson"] = Lesson.objects.create(course=g["course"], school=g["school"], teacher=g["teacher"],
                                        room=g["room"], lesson_type=g["lesson_type"],
                                        date=date(2027, 1, 11), start_time=time(18, 0), end_time=time(19, 0))
    g["package"] = Package.objects.create(school=g["school"], name_it="10 lezioni", credits=Decimal("10"),
                                          price=Decimal("120.00"))
    g["student_package"] = StudentPackage.objects.create(student=g["student"], school=g["school"],
                                                         package=g["package"], credits_total=Decimal("10"),
                                                         credits_remaining=Decimal("9.5"),
                                                         expires_at=now + timedelta(days=90))
    g["extension"] = StudentPackageExtension.objects.create(
        student_package=g["student_package"], school=g["school"], kind="closure", closure=g["closure"], days=3,
        expires_before=now + timedelta(days=90), expires_after=now + timedelta(days=93))
    g["grant"] = ManualCreditGrant.objects.create(school=g["school"], student=g["student"],
                                                  package=g["student_package"], amount=Decimal("1.5"))
    g["status"] = AttendanceStatus.objects.create(school=g["school"], name="Presente", burns_credit=True)
    g["booking"] = Booking.objects.create(student=g["student"], lesson=g["lesson"], school=g["school"],
                                          student_package=g["student_package"], credits_deducted=Decimal("0.5"))
    g["attendance"] = Attendance.objects.create(lesson=g["lesson"], booking=g["booking"], student=g["student"],
                                                teacher=g["teacher"], status_ref=g["status"])
    g["payment"] = Transaction.objects.create(school=g["school"], student=g["student"], product_name="10 lezioni",
                                              amount=Decimal("120.00"), status="completed",
                                              manual_grant=g["grant"])
    g["discount"] = DiscountCode.objects.create(school=g["school"], name="Natale", code=f"XMAS{_uid()}",
                                                value=Decimal("10"))
    g["referrer"] = ShopReferrer.objects.create(first_name="Luca", last_name="Neri")
    g["product"] = ShopProduct.objects.create(school=g["school"], name="Body nero", price=Decimal("35"))
    g["variant"] = ShopProductVariant.objects.create(product=g["product"], size="M", color="nero", stock=4)
    g["order"] = ShopOrder.objects.create(student=g["student"], school=g["school"], total=Decimal("35"),
                                          items=[{"product": "Body nero", "qty": 1}])
    g["sale"] = ShopSale.objects.create(product=g["product"], variant=g["variant"], student=g["student"],
                                        school=g["school"], qty=1, unit_price=Decimal("35"), total=Decimal("35"),
                                        order_id=g["order"].pk, referrer_contact=g["referrer"])
    g["compensation_payment"] = TeacherCompensationPayment.objects.create(school=g["school"], teacher=g["teacher"],
                                                                          month="2026-11", amount=Decimal("240"))
    g["document"] = StudentDocument.objects.create(student=g["student"], school=g["school"], status="valid")
    return g
