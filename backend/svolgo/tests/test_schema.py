"""Building the office's modules and fields from the registry."""

import pytest

from svolgo.registry import FIELDSETS, modules, specs
from svolgo.schema import (
    CONTACT,
    ORGANIZATION,
    Field,
    Module,
    SchemaCollision,
    ensure_schema,
    order_modules,
)

from .fake_office import FakeOffice


def test_dry_run_writes_nothing_and_plans_everything():
    office = FakeOffice()
    report = ensure_schema(office, modules(), FIELDSETS, dry_run=True)
    assert office.writes() == []
    assert set(report.created_modules) == {m.doctype for m in modules()}
    assert len(report.created_fields) == sum(len(fs.custom_fields()) for fs in FIELDSETS)


def test_execute_then_rerun_changes_nothing():
    office = FakeOffice()
    ensure_schema(office, modules(), FIELDSETS, dry_run=False)
    assert office.count("DocType") == len(modules())
    office.calls.clear()
    report = ensure_schema(office, modules(), FIELDSETS, dry_run=False)
    assert office.writes() == []
    assert not report.created_modules and not report.updated_modules and not report.created_fields


def test_modules_are_custom_named_by_our_id_and_open_to_the_sales_roles():
    office = FakeOffice()
    ensure_schema(office, modules(), FIELDSETS, dry_run=False)
    booking = office.store["DocType"]["Booking"]
    assert booking["custom"] == 1 and booking["module"] == "Svolgo"
    assert booking["autoname"] == "field:external_id"
    ident = next(f for f in booking["fields"] if f["fieldname"] == "external_id")
    assert ident["unique"] == 1 and ident["reqd"] == 1
    assert {p["role"] for p in booking["permissions"]} == {"System Manager", "Sales Manager", "Sales User"}


def test_a_module_is_created_after_the_modules_it_links_to():
    order = [m.doctype for m in order_modules(modules())]
    for module in modules():
        for target in module.links():
            if target in order:
                assert order.index(target) < order.index(module.doctype), (target, module.doctype)


def test_every_link_points_at_something_the_office_will_have():
    ours = {m.doctype for m in modules()}
    for module in modules():
        assert module.links() <= ours | {CONTACT, ORGANIZATION}, module.doctype


def test_no_module_name_collides_with_a_frappe_doctype():
    # Measured against Frappe v16, CRM, Raven, Helpdesk, Insights, WhatsApp and
    # the Svolgo apps (2026-12-08): these two exist there.
    names = {m.doctype for m in modules()}
    assert not names & {"Package", "Email Template", "Location", "Attendance"}


def test_crm_fields_are_prefixed():
    for fieldset in FIELDSETS:
        for row in fieldset.custom_fields():
            assert row["fieldname"].startswith("danza_"), row["fieldname"]


def test_a_name_the_office_did_not_get_from_us_stops_the_run():
    office = FakeOffice()
    office.store["DocType"]["Booking"] = {"name": "Booking", "custom": 0, "module": "Core", "fields": []}
    with pytest.raises(SchemaCollision):
        ensure_schema(office, modules(), FIELDSETS, dry_run=False)


def test_missing_fields_and_select_options_are_added_never_removed():
    office = FakeOffice()
    old = Module("Thing", [Field("title", "Data", "Title"), Field("status", "Select", "Status", options="\na")])
    ensure_schema(office, [old], [], dry_run=False)
    office.store["DocType"]["Thing"]["fields"].append({"fieldname": "office_note", "fieldtype": "Data"})

    new = Module("Thing", [Field("title", "Data", "Title"), Field("status", "Select", "Status", options="\na\nb"),
                           Field("extra", "Int", "Extra")])
    report = ensure_schema(office, [new], [], dry_run=False)

    fields = {f["fieldname"]: f for f in office.store["DocType"]["Thing"]["fields"]}
    assert "extra" in fields and "office_note" in fields
    assert fields["status"]["options"].split("\n")[-1] == "b"
    assert report.updated_modules


def test_registry_keys_are_unique_and_models_resolve():
    keys = [s.key for s in specs()]
    assert len(keys) == len(set(keys))
    for spec in specs():
        assert spec.model is not None
        assert (spec.module is not None) == (spec.kind == "module")
