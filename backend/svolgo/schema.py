"""What the office must hold before a record can be mirrored into it.

Two kinds of target, built from outside through the API exactly the way the
office's assistant builds them in chat (hubcr/platform docs/INTEGRATING.md):

- **Our own modules** — a custom DocType (`custom: 1`, `module: "Svolgo"`) per
  record type the CRM has no type for (Booking, Lesson, …). Each is named by
  *our* primary key (`autoname: field:external_id`), so a record's name in the
  office *is* its id here: no look-up on update, and a retry can never create a
  duplicate (the unique field refuses it with a 409).
- **Fields on the CRM's own records** — Custom Fields on `Contact` (students,
  teachers) and `CRM Organization` (schools). These carry the `danza_` prefix:
  the product's own fields are taken (`Contact.status` means something else),
  a future product field must never collide with ours, and the prefix tells the
  office "this value is mirrored from Danza Classica — edit it there".

`ensure_schema` is safe to run any number of times: it reads what the office
has, creates only what is missing, adds missing fields / select options to
modules it made, and never deletes. A DocType with one of our names that the
office did *not* get from us (not `custom`, or not in the Svolgo module) is a
name collision and stops the run rather than being modified.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Callable

from .client import SvolgoClient

logger = logging.getLogger(__name__)

SVOLGO_MODULE = "Svolgo"
CONTACT = "Contact"
ORGANIZATION = "CRM Organization"
FIELD_PREFIX = "danza_"
EXTERNAL_ID = "external_id"

# The rows the office's own modules carry: its people see and edit our records
# like any other (INTEGRATING.md § 3).
MODULE_PERMISSIONS = [
    {"role": role, "read": 1, "write": 1, "create": 1, "delete": 1, "report": 1, "export": 1}
    for role in ("System Manager", "Sales Manager", "Sales User")
]


@dataclass(frozen=True)
class Field:
    fieldname: str
    fieldtype: str
    label: str
    options: str = ""
    in_list_view: bool = False
    in_standard_filter: bool = False
    unique: bool = False

    def docfield(self) -> dict:
        row = {"fieldname": self.fieldname, "fieldtype": self.fieldtype, "label": self.label}
        if self.options:
            row["options"] = self.options
        if self.in_list_view:
            row["in_list_view"] = 1
        if self.in_standard_filter:
            row["in_standard_filter"] = 1
        if self.unique:
            row["unique"] = 1
        if self.fieldtype in ("Float", "Currency"):
            row.setdefault("precision", "2")
        return row


def select(fieldname: str, label: str, choices, **kw) -> Field:
    """A Select over a Django field's choices: the office stores our raw value
    (`confirmed`, `no_show`), so a filter there means what it means here."""
    values = [value for value, _label in choices]
    return Field(fieldname, "Select", label, options="\n" + "\n".join(values), **kw)


@dataclass
class Module:
    """One custom DocType of the office."""

    doctype: str
    fields: list[Field]
    title_field: str = "title"
    description: str = ""

    def all_fields(self) -> list[Field]:
        ident = Field(EXTERNAL_ID, "Data", "Danza ID", unique=True)
        return [ident, *self.fields]

    def links(self) -> set[str]:
        return {f.options for f in self.fields if f.fieldtype == "Link"}

    def definition(self) -> dict:
        fields = []
        for f in self.all_fields():
            row = f.docfield()
            if f.fieldname == EXTERNAL_ID:
                row.update({"reqd": 1, "read_only": 1})
            fields.append(row)
        return {
            "doctype": "DocType",
            "name": self.doctype,
            "module": SVOLGO_MODULE,
            "custom": 1,
            "autoname": f"field:{EXTERNAL_ID}",
            "naming_rule": "By fieldname",
            "title_field": self.title_field,
            "show_title_field_in_link": 1,
            "search_fields": self.title_field,
            "sort_field": "creation",
            "sort_order": "DESC",
            "track_changes": 1,
            "description": self.description,
            "fields": fields,
            "permissions": MODULE_PERMISSIONS,
        }


@dataclass
class FieldSet:
    """Custom Fields added to one of the CRM's own record types."""

    doctype: str
    section_label: str
    fields: list[Field] = field(default_factory=list)

    def custom_fields(self) -> list[dict]:
        section = f"{FIELD_PREFIX}section"
        rows = [{"dt": self.doctype, "fieldname": section, "fieldtype": "Section Break",
                 "label": self.section_label, "collapsible": 1}]
        previous = section
        for f in self.fields:
            row = {"dt": self.doctype, **f.docfield(), "insert_after": previous}
            rows.append(row)
            previous = f.fieldname
        return rows


# --------------------------------------------------------------------------
# Applying it
# --------------------------------------------------------------------------
class SchemaCollision(Exception):
    pass


@dataclass
class SchemaReport:
    created_modules: list[str] = field(default_factory=list)
    updated_modules: list[str] = field(default_factory=list)
    created_fields: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    # Record types that already existed and gained a field in this run: what
    # they were sent before was dropped by the office for that field, with no
    # error, so their records must go up again (services.forget_sent).
    grown: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        out = []
        out += [f"+ module {name}" for name in self.created_modules]
        out += [f"~ module {name}" for name in self.updated_modules]
        out += [f"+ field {name}" for name in self.created_fields]
        out += [f"= {name}" for name in self.unchanged]
        return out


def order_modules(modules: list[Module]) -> list[Module]:
    """A module may link only to one that already exists: create targets first."""
    by_name = {m.doctype: m for m in modules}
    ordered: list[Module] = []
    state: dict[str, str] = {}

    def visit(module: Module):
        mark = state.get(module.doctype)
        if mark == "done":
            return
        if mark == "visiting":
            raise ValueError(f"Link cycle through {module.doctype}")
        state[module.doctype] = "visiting"
        for target in sorted(module.links()):
            if target in by_name and target != module.doctype:
                visit(by_name[target])
        state[module.doctype] = "done"
        ordered.append(module)

    for module in modules:
        visit(module)
    return ordered


def ensure_schema(
    client: SvolgoClient, modules: list[Module], fieldsets: list[FieldSet], *, dry_run: bool,
    on_grown: Callable[[str], None] | None = None,
) -> SchemaReport:
    """`on_grown(doctype)` is called as soon as the office has taken a new
    field on a type it already had -- not at the end, with the report: a run
    that stops later (a timeout on another module) has still grown this one,
    and the next run will find nothing to add to it."""
    report = SchemaReport()

    # Fields on the CRM's own records first: our modules link to Contact and
    # CRM Organization, which always exist, and the sync looks Contacts up by
    # these fields.
    for fieldset in fieldsets:
        existing = {
            row["fieldname"]
            for row in client.list("Custom Field", filters=[["dt", "=", fieldset.doctype]], fields=["fieldname"], limit=500)
        }
        grew = False
        try:
            for row in fieldset.custom_fields():
                label = f"{fieldset.doctype}.{row['fieldname']}"
                if row["fieldname"] in existing:
                    report.unchanged.append(label)
                    continue
                report.created_fields.append(label)
                if existing and fieldset.doctype not in report.grown:
                    report.grown.append(fieldset.doctype)
                if not dry_run:
                    client.insert("Custom Field", {"doctype": "Custom Field", **row})
                    grew = bool(existing)
        finally:
            if grew and on_grown:
                on_grown(fieldset.doctype)

    for module in order_modules(modules):
        current = client.get("DocType", module.doctype)
        if current is None:
            report.created_modules.append(module.doctype)
            if not dry_run:
                client.insert("DocType", module.definition())
            continue
        if not current.get("custom") or current.get("module") != SVOLGO_MODULE:
            raise SchemaCollision(
                f"'{module.doctype}' already exists in the office and is not one of ours "
                f"(custom={current.get('custom')}, module={current.get('module')}). Rename ours."
            )
        merged, changed = _merge_fields(current.get("fields") or [], module)
        if changed:
            report.updated_modules.append(f"{module.doctype} ({', '.join(changed)})")
            grew = any(change.startswith("+") for change in changed)
            if grew:
                report.grown.append(module.doctype)
            if not dry_run:
                client.update("DocType", module.doctype, {"fields": merged})
                if grew and on_grown:
                    on_grown(module.doctype)
        else:
            report.unchanged.append(module.doctype)
    return report


def _merge_fields(current: list[dict], module: Module) -> tuple[list[dict], list[str]]:
    """Add the fields the office lacks and the select options it lacks; never
    remove or retype anything (data already lives in those columns)."""
    merged = [dict(row) for row in current]
    by_name = {row.get("fieldname"): row for row in merged}
    changed: list[str] = []
    for f in module.all_fields():
        wanted = f.docfield()
        row = by_name.get(f.fieldname)
        if row is None:
            merged.append(wanted)
            changed.append(f"+{f.fieldname}")
            continue
        if f.fieldtype == "Select":
            have = [o for o in (row.get("options") or "").split("\n")]
            missing = [o for o in wanted["options"].split("\n") if o and o not in have]
            if missing:
                row["options"] = "\n".join(have + missing)
                changed.append(f"{f.fieldname}+options")
    return merged, changed
