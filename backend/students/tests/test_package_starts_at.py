"""The school sees WHEN a buy-ahead package starts: a package bought today
whose window opens tomorrow cannot pay for tonight's lesson, and without
`starts_at` in the usage card nothing on screen explained why."""
from datetime import datetime, timezone as dt_timezone

import pytest

from students.tests.test_package_delete import _package, _school, _school_client, _student

pytestmark = pytest.mark.django_db


def test_the_usage_card_tells_a_deferred_start():
    school = _school()
    anna = _student(school)
    sp = _package(anna, school)
    client, _ = _school_client(school)
    url = f"/api/school/student-usage/packages/{sp.id}/"

    # Starts at purchase: nothing to tell
    assert client.get(url).json()["package"]["starts_at"] is None

    sp.starts_at = datetime(2026, 12, 8, tzinfo=dt_timezone.utc)
    sp.save(update_fields=["starts_at"])
    assert client.get(url).json()["package"]["starts_at"].startswith("2026-12-08")
