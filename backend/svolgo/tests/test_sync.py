"""Mirroring records: the first load, re-runs, changes, deletions."""

from decimal import Decimal

import pytest

from svolgo.models import SyncState
from svolgo.registry import specs
from svolgo.schema import CONTACT, ORGANIZATION
from svolgo.services import Syncer

pytestmark = pytest.mark.django_db


def _load(office, **kw):
    results = Syncer(office).sync_specs(**kw)
    failures = [e for r in results for e in r.errors]
    assert not failures, failures
    return {r.key: r for r in results}


def test_first_load_puts_every_record_in_the_office(office, graph):
    _load(office)

    assert office.count(ORGANIZATION) == 1
    assert office.count(CONTACT) == 2  # the student and the teacher
    for spec in specs():
        if spec.kind == "module":
            assert office.count(spec.target) == spec.model.objects.count(), spec.key
    assert office.dropped == [], "a field was sent that the office does not have"
    assert not SyncState.objects.exclude(last_error="").exists()


def test_new_module_rows_go_up_in_bulk(office, graph):
    _load(office)
    bulk = [c for c in office.calls if c[0] == "INSERT_MANY"]
    assert bulk, "no insert_many was used"


def test_links_resolve_to_the_offices_names(office, graph):
    _load(office)
    org = next(iter(office.store[ORGANIZATION]))
    booking = office.store["Booking"][str(graph["booking"].pk)]
    student_contact = SyncState.objects.get(spec_key="student", object_id=str(graph["student"].pk)).svolgo_name

    assert booking["school"] == org
    assert booking["contact"] == student_contact
    assert booking["lesson"] == str(graph["lesson"].pk)
    assert booking["attendance_status"] == "Presente"
    assert booking["attendance_burns_credit"] == 1
    assert office.store[CONTACT][student_contact]["danza_home_school"] == org


def test_credits_keep_their_half_steps(office, graph):
    _load(office)
    row = office.store["Student Package"][str(graph["student_package"].pk)]
    assert row["credits_remaining"] == 9.5
    assert office.store["Booking"][str(graph["booking"].pk)]["credits_deducted"] == 0.5


def test_contact_email_and_phone_go_as_child_rows(office, graph):
    _load(office)
    name = SyncState.objects.get(spec_key="student", object_id=str(graph["student"].pk)).svolgo_name
    contact = office.store[CONTACT][name]
    assert contact["email_ids"] == [{"email_id": graph["student"].email, "is_primary": 1}]
    assert contact["phone_nos"][0]["phone"] == "+39 333 1234567"
    assert contact["danza_is_student"] == 1
    assert contact["danza_birth_date"] == "1980-05-04"


def test_rerun_sends_nothing_when_nothing_changed(office, graph):
    _load(office)
    office.calls.clear()
    results = _load(office)
    assert office.writes() == []
    assert all(r.created == r.updated == 0 for r in results.values())


def test_a_change_sends_only_that_record(office, graph):
    _load(office)
    office.calls.clear()
    sp = graph["student_package"]
    sp.credits_remaining = Decimal("8.5")
    sp.save(update_fields=["credits_remaining"])

    results = _load(office)
    assert office.writes() == [("PUT", "Student Package", str(sp.pk))]
    assert results["student_package"].updated == 1
    assert office.store["Student Package"][str(sp.pk)]["credits_remaining"] == 8.5


def test_an_existing_office_contact_is_reused_by_email(office, graph):
    office.insert(CONTACT, {"first_name": "Anna", "last_name": "B.", "email_id": graph["student"].email.lower(),
                            "email_ids": [{"email_id": "old@example.com", "is_primary": 1}]})
    _load(office, keys=["school", "student"])
    assert office.count(CONTACT) == 1
    contact = next(iter(office.store[CONTACT].values()))
    assert contact["danza_student_id"] == str(graph["student"].pk)
    # the office's own e-mail row is kept; ours becomes the primary one
    emails = {r["email_id"]: r["is_primary"] for r in contact["email_ids"]}
    assert emails == {"old@example.com": 0, graph["student"].email.lower(): 1}


def test_siblings_sharing_an_email_stay_two_contacts(office, graph):
    from django.contrib.auth import get_user_model

    from students.models import Student

    first = graph["student"]
    user = get_user_model().objects.create_user(email="sibling@example.com", password="x")
    sibling = Student.objects.create(user=user, first_name="Bea", last_name="Bianchi", email=first.email,
                                     school=graph["school"])
    _load(office, keys=["school", "student"])

    by_id = {c.get("danza_student_id"): c for c in office.store[CONTACT].values()}
    assert set(by_id) == {str(first.pk), str(sibling.pk)}
    assert by_id[str(first.pk)]["first_name"] == "Anna"
    assert by_id[str(sibling.pk)]["first_name"] == "Bea"


def test_an_existing_organization_with_the_same_name_is_claimed(office, graph):
    office.insert(ORGANIZATION, {"organization_name": "Danza Milano"})
    _load(office, keys=["school"])
    assert office.count(ORGANIZATION) == 1
    assert office.store[ORGANIZATION]["Danza Milano"]["danza_school_id"] == str(graph["school"].pk)


def test_two_schools_with_one_name_keep_their_slug(office, graph):
    from schools.models import School

    twin = School.objects.create(name="Danza Milano", slug="milano-due", email="due@example.com")
    _load(office, keys=["school"])
    assert office.count(ORGANIZATION) == 2
    assert "Danza Milano (milano-due)" in office.store[ORGANIZATION]
    assert SyncState.objects.get(spec_key="school", object_id=str(twin.pk)).svolgo_name == "Danza Milano (milano-due)"


def test_a_refused_bulk_falls_back_to_one_by_one(office, graph):
    office.refuse_insert_many = True
    _load(office)
    assert office.count("Booking") == 1
    assert not SyncState.objects.filter(synced_at__isnull=True).exists()


def test_single_push_brings_its_dependencies_first(office, graph):
    Syncer(office).push(graph["booking"])
    for doctype in ("Lesson", "Course", "Student Package", "Lesson Package", "Lesson Type", "School Room"):
        assert office.count(doctype) == 1, doctype
    assert office.count(CONTACT) == 2  # the student, and the lesson's teacher


def test_a_refusal_is_recorded_on_the_ledger(office, graph, monkeypatch):
    from svolgo.client import ValidationFailed

    def refuse(*args, **kwargs):
        raise ValidationFailed("Value missing for Title", status=417)

    _load(office, keys=["school"])
    monkeypatch.setattr(office, "update", refuse)
    monkeypatch.setattr(office, "insert", refuse)
    with pytest.raises(ValidationFailed):
        Syncer(office).push(graph["location"])
    state = SyncState.objects.get(spec_key="school_location", object_id=str(graph["location"].pk))
    assert "Value missing" in state.last_error and state.attempts == 1 and state.synced_at is None


def test_dry_run_counts_without_writing(office, graph):
    results = Syncer(None, dry_run=True).sync_specs()
    assert office.writes() == []
    assert not SyncState.objects.exists()
    assert {r.key: r.created for r in results}["booking"] == 1


def test_removing_a_module_row_deletes_it_after_its_dependants(office, graph):
    from svolgo.client import ValidationFailed

    _load(office)
    syncer = Syncer(office)
    lesson_id = str(graph["lesson"].pk)
    with pytest.raises(ValidationFailed) as info:  # its booking still links to it
        syncer.remove("lesson", lesson_id)
    assert info.value.is_link_exists
    syncer.remove("booking", str(graph["booking"].pk))
    assert syncer.remove("lesson", lesson_id) == "deleted"
    assert lesson_id not in office.store["Lesson"]
    assert not SyncState.objects.filter(spec_key="lesson", object_id=lesson_id).exists()


def test_a_refused_removal_keeps_its_ledger_row_with_the_reason(office, graph):
    from svolgo.client import ValidationFailed

    _load(office)
    lesson_id = str(graph["lesson"].pk)
    with pytest.raises(ValidationFailed):
        Syncer(office).remove("lesson", lesson_id)
    state = SyncState.objects.get(spec_key="lesson", object_id=lesson_id)
    assert state.svolgo_name == lesson_id and state.last_error and state.attempts == 1


def test_a_deleted_student_leaves_the_office_with_everything_of_theirs(office, graph):
    _load(office)
    student_id = str(graph["student"].pk)
    name = SyncState.objects.get(spec_key="student", object_id=student_id).svolgo_name
    graph["student"].delete()  # cascades here: enrollment, packages, bookings …

    results = Syncer(office).reconcile()

    assert not [e for r in results for e in r.errors]
    assert name not in office.store[CONTACT]
    assert office.count("Enrollment") == 0 and office.count("Booking") == 0
    assert not SyncState.objects.filter(spec_key="student", object_id=student_id).exists()
    assert str(graph["teacher"].pk) in {c.get("danza_teacher_id") for c in office.store[CONTACT].values()}


def test_a_person_still_teaching_keeps_the_contact_without_the_student_role(office, graph):
    teacher = graph["teacher"]
    teacher.email = graph["student"].email
    teacher.save()
    _load(office)
    assert office.count(CONTACT) == 1
    name = next(iter(office.store[CONTACT]))

    graph["student"].delete()

    results = Syncer(office).reconcile()

    assert not [e for r in results for e in r.errors]
    assert list(office.store[CONTACT]) == [name]
    contact = office.store[CONTACT][name]
    assert contact["danza_teacher_id"] == str(teacher.pk) and contact["danza_is_teacher"] == 1
    assert contact["danza_student_id"] is None and contact["danza_is_student"] == 0
    assert contact["danza_home_school"] is None and contact["danza_birth_date"] is None


def test_a_deleted_school_leaves_the_office(office, graph):
    _load(office)
    org = SyncState.objects.get(spec_key="school", object_id=str(graph["school"].pk)).svolgo_name
    graph["school"].delete()  # the student stays, without a school (SET_NULL, no signal)

    results = Syncer(office).reconcile()

    assert not [e for r in results for e in r.errors]
    assert org not in office.store[ORGANIZATION]
    student = office.store[CONTACT][SyncState.objects.get(spec_key="student").svolgo_name]
    assert student["danza_home_school"] is None


def test_orphans_are_only_counted_in_a_dry_run(office, graph):
    _load(office)
    graph["booking"].delete()
    office.calls.clear()
    results = Syncer(None, dry_run=True).remove_orphans()
    assert office.writes() == []
    assert {r.key: r.removed for r in results}["booking"] == 1
    assert SyncState.objects.filter(spec_key="booking").exists()


def test_a_record_missed_by_the_table_scan_is_not_removed(office, graph, monkeypatch):
    # Live sync may push a new booking between the two reads of the orphan
    # scan; whatever the scan believes, a record that exists is never removed.
    from bookings.models import Booking

    _load(office)
    real = Booking._default_manager.values_list
    monkeypatch.setattr(Booking._default_manager, "values_list",
                        lambda *a, **kw: real(*a, **kw).none())
    results = Syncer(office).remove_orphans(["booking"])
    assert {r.key: r.removed for r in results}["booking"] == 0
    assert str(graph["booking"].pk) in office.store["Booking"]


@pytest.mark.parametrize("bad", ["not-an-email", "a@localhost", '"quoted"@uberip.com', "a@[127.0.0.1]"])
def test_an_address_the_office_refuses_is_left_out_not_the_person(office, graph, bad):
    # Frappe answers 417 for the whole Contact on an address it does not
    # accept: the person goes up without it.
    from svolgo.registry import email

    assert email(bad) == ""
    teacher = graph["teacher"]
    teacher.email = bad
    teacher.save()
    _load(office, keys=["teacher"])
    contact = next(c for c in office.store[CONTACT].values() if c.get("danza_teacher_id") == str(teacher.pk))
    assert not contact.get("email_ids")


def test_ordinary_addresses_pass_the_office_check():
    from svolgo.registry import email

    for good in ("anna.bianchi@example.com", "a+b@mail.example.it", " Carla@Example.COM "):
        assert email(good) == good.strip()


@pytest.mark.parametrize("bad", ["+39 338144447133814444", "333 123 4567 / 02 1234567", "tel. 333 1234567"])
def test_a_phone_the_office_refuses_is_left_out_not_the_person(office, graph, bad):
    # Frappe's Phone check (20 characters at most, digits and + - ( ) . , * #
    # _ and spaces only) refuses the whole Contact with a 417: seen on a
    # number typed twice in a row.
    from svolgo.registry import phone

    assert phone(bad) == ""
    student = graph["student"]
    student.phone = bad
    student.save()
    _load(office, keys=["school", "student"])
    contact = next(c for c in office.store[CONTACT].values() if c.get("danza_student_id") == str(student.pk))
    assert not contact.get("phone_nos")
    assert contact["first_name"] == student.first_name


def test_ordinary_phones_pass_the_office_check():
    from svolgo.registry import phone

    for good in ("+39 333 1234567", "(02) 123-4567", " 3331234567 ", "+39 02.1234.5678"):
        assert phone(good) == good.strip()


def test_a_contact_name_the_office_cannot_number_goes_up_under_our_id(office, graph):
    # The office names a Contact after the person and can pick, for a second
    # "Núria", a numbered name it already holds (409). The person goes up all
    # the same, under a name made unique with our id, and keeps her own name.
    student = graph["student"]
    full = f"{student.first_name} {student.last_name}".strip()
    office.clashing_contact_names.add(full)
    _load(office, keys=["school", "student"])

    state = SyncState.objects.get(spec_key="student", object_id=str(student.pk))
    contact = office.store[CONTACT][state.svolgo_name]
    assert state.svolgo_name != full
    assert contact["first_name"] == student.first_name
    assert (contact.get("last_name") or "") == (student.last_name or "")
    assert contact["danza_student_id"] == str(student.pk)

    office.calls.clear()  # and the next run finds it, sending nothing
    _load(office, keys=["school", "student"])
    assert office.writes() == []


def test_a_status_the_choices_no_longer_list_goes_up_empty(office, graph):
    # A ShopOrder "completed" exists in old data, outside ShopOrder.Status:
    # the office's Select refuses it, so it is sent empty and the order goes up.
    from commerce.models import ShopOrder

    order = graph["order"]
    ShopOrder.objects.filter(pk=order.pk).update(status="completed")
    _load(office)
    assert office.store["Shop Order"][str(order.pk)]["status"] == ""
