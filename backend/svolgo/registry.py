"""Every record type mirrored into the office, in one table.

Each `Spec` says, for one Django model: where its rows land in the office
(`target`), how one row becomes a payload (`build`), which rows must already be
there for its links to resolve (`deps`), and — for our own modules — the module
definition `schema.ensure_schema` builds. The schema and the payloads are made
from the same field list, so a field cannot be sent that the module lacks (the
office drops an unknown field *without an error*).

`SPECS` is ordered so that every spec comes after the ones it links to: the
first load (`svolgo_backfill`) walks it top to bottom.

Deliberately not mirrored: configuration and plumbing (roles, permissions,
email templates and settings, translations, platform settings, notifications,
invitations), chat messages and video progress, the retired parallel
subscription engine (`SubscriptionCatalog` / `StudentSubscription`), and file
bytes (a document's metadata goes, its file stays private here).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from functools import cached_property
from typing import Any, Callable
from zoneinfo import ZoneInfo

from django.apps import apps
from django.conf import settings
from django.utils import timezone

from .schema import CONTACT, FIELD_PREFIX, ORGANIZATION, Field, FieldSet, Module, select

P = FIELD_PREFIX


# --------------------------------------------------------------------------
# Value conversion — the office's formats (INTEGRATING.md § 5)
# --------------------------------------------------------------------------
def dt(value: datetime | None) -> str | None:
    """`YYYY-MM-DD HH:MM:SS` in the office's time zone."""
    if value is None:
        return None
    if timezone.is_aware(value):
        value = value.astimezone(ZoneInfo(settings.SVOLGO_TIMEZONE))
    return value.strftime("%Y-%m-%d %H:%M:%S")


def d(value: date | None) -> str | None:
    return value.isoformat() if value else None


def t(value: time | None) -> str | None:
    return value.strftime("%H:%M:%S") if value else None


def num(value: Decimal | float | int | None) -> float | None:
    """Credits are Decimal here (half-credit steps); the office's Float holds
    them exactly at one decimal place."""
    return None if value is None else float(value)


def flag(value: Any) -> int:
    return 1 if value else 0


# Frappe's own test (frappe.utils.EMAIL_MATCH_PATTERN, v16), anchored at both
# ends: an address it refuses fails the whole record with a 417, so it is not
# sent at all ("a@localhost", "not-an-email" — seen in the platform's data).
EMAIL_PATTERN = re.compile(
    r"[a-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[a-z0-9!#$%&'*+/=?^_`{|}~-]+)*"
    r"@(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]*[a-z0-9])?",
    re.IGNORECASE,
)


def email(value: Any) -> str:
    value = (value or "").strip()
    return value if EMAIL_PATTERN.fullmatch(value) else ""


# Frappe's own test (frappe.utils.PHONE_NUMBER_PATTERN, v16, read with
# `match` and so anchored at both ends): a number it refuses fails the whole
# record with a 417, so it is not sent at all ("+39 338144447133814444", a
# number typed twice in a row — seen in the platform's data).
PHONE_PATTERN = re.compile(r"[0-9 +_\-,.*#()]{1,20}")


def phone(value: Any) -> str:
    value = (value or "").strip()
    return value if PHONE_PATTERN.fullmatch(value) else ""


def text(value: Any) -> str:
    return "" if value is None else str(value)


def first_name_of(*candidates: str) -> str:
    for c in candidates:
        if c and c.strip():
            return c.strip()
    return "-"


def localized(obj, base: str) -> str:
    for lang in ("it", "en", "fr", "es"):
        value = getattr(obj, f"{base}_{lang}", "")
        if value:
            return value
    return ""


def lesson_type_name(lt) -> str:
    return (localized(lt, "name") or lt.code) if lt else ""


def package_name(pkg) -> str:
    return localized(pkg, "name") if pkg else ""


def course_name(course) -> str:
    if course is None:
        return ""
    return course.name or lesson_type_name(course.lesson_type) or "Course"


def lesson_title(lesson) -> str:
    what = course_name(lesson.course) or lesson_type_name(lesson.lesson_type) or "Lesson"
    return f"{what} · {lesson.date:%d/%m/%Y} {lesson.start_time:%H:%M}"


def person_name(obj) -> str:
    if obj is None:
        return ""
    composed = f"{getattr(obj, 'first_name', '')} {getattr(obj, 'last_name', '')}".strip()
    return composed or getattr(obj, "name", "") or getattr(obj, "email", "")


# --------------------------------------------------------------------------
# Links — the office's names of the records a payload points at
# --------------------------------------------------------------------------
class Links:
    """Resolves a related row to the `name` the office knows it by.

    Our own modules are named by our primary key, so their link value is just
    `str(pk)`. Contacts and organizations are named by the office, so their
    names come from the sync ledger (`SyncState`); the sync pushes a missing
    dependency before the record that links to it (`Spec.deps`)."""

    def __init__(self, lookup: Callable[[str, Any], str | None]):
        self._lookup = lookup

    def contact(self, obj) -> str | None:
        if obj is None:
            return None
        key = "student" if obj._meta.label == "students.Student" else "teacher"
        return self._lookup(key, obj.pk)

    def org(self, school) -> str | None:
        return self._lookup("school", school.pk) if school is not None else None

    @staticmethod
    def record(obj) -> str | None:
        return str(obj.pk) if obj is not None else None


# --------------------------------------------------------------------------
# Spec
# --------------------------------------------------------------------------
@dataclass
class Spec:
    key: str
    model_label: str
    target: str
    kind: str  # "module" | "contact" | "organization"
    build: Callable[[Any, Links], dict]
    deps: Callable[[Any], list] = lambda obj: []
    module: Module | None = None
    select_related: tuple[str, ...] = ()
    prefetch_related: tuple[str, ...] = ()
    # What a payload needs that is not on the row or one join away (a lesson's
    # figures): computed for a whole chunk before its payloads are built, so a
    # bulk run does not pay it once per record. `build` must still work on a
    # record that did not go through it (a single push).
    prepare: Callable[[list], None] | None = None
    # Contacts only: the field that carries our id, and the role flag.
    id_field: str = ""
    role_flag: str = ""
    # Contacts only: the danza_* fields this role alone fills. When the person
    # stays in the other role, these are blanked instead of the Contact going.
    own_fields: tuple[str, ...] = ()

    @cached_property
    def model(self):
        return apps.get_model(self.model_label)

    def queryset(self):
        qs = self.model._default_manager.all()
        if self.select_related:
            qs = qs.select_related(*self.select_related)
        if self.prefetch_related:
            qs = qs.prefetch_related(*self.prefetch_related)
        # Oldest first, so a run is repeatable: of two schools with one name,
        # the one registered first keeps the plain name in the office.
        names = {f.name for f in self.model._meta.concrete_fields}
        return qs.order_by("created_at", "pk") if "created_at" in names else qs.order_by("pk")

    def payload(self, obj, links: Links) -> dict:
        data = self.build(obj, links)
        if self.kind == "module":
            data["external_id"] = str(obj.pk)
        # A value outside a Select's options fails the whole record (417), and
        # old rows do hold values the choices no longer list (a ShopOrder
        # "completed"): such a value goes up empty, the record goes up.
        for fieldname, allowed in self.select_options.items():
            if data.get(fieldname) not in allowed:
                data[fieldname] = ""
        return data

    @cached_property
    def select_options(self) -> dict[str, frozenset]:
        fields = self.module.fields if self.module else [
            f for fs in FIELDSETS if fs.doctype == self.target for f in fs.fields]
        return {f.fieldname: frozenset(f.options.split("\n")) | {None}
                for f in fields if f.fieldtype == "Select"}


def _module(spec_fields: list[Field], doctype: str, description: str) -> Module:
    return Module(doctype=doctype, fields=spec_fields, description=description)


def _nonnull(*objs) -> list:
    return [o for o in objs if o is not None]


# Shared field definitions ----------------------------------------------------
TITLE = Field("title", "Data", "Title", in_list_view=True)
SCHOOL = Field("school", "Link", "School", ORGANIZATION, in_list_view=True, in_standard_filter=True)
STUDENT = Field("contact", "Link", "Student", CONTACT, in_list_view=True, in_standard_filter=True)
TEACHER = Field("teacher", "Link", "Teacher", CONTACT, in_standard_filter=True)
CREATED = Field("created_at", "Datetime", "Created at (Danza)")


def _choices(label: str, field_name: str):
    return apps.get_model(label)._meta.get_field(field_name).choices


# --------------------------------------------------------------------------
# CRM records: Contact (students + teachers) and CRM Organization (schools)
# --------------------------------------------------------------------------
CONTACT_FIELDS = FieldSet(
    CONTACT,
    "Danza Classica",
    [
        Field(f"{P}student_id", "Data", "Danza student ID", unique=True),
        Field(f"{P}teacher_id", "Data", "Danza teacher ID", unique=True),
        Field(f"{P}is_student", "Check", "Danza student", in_standard_filter=True),
        Field(f"{P}is_teacher", "Check", "Danza teacher", in_standard_filter=True),
        Field(f"{P}home_school", "Link", "Home school", ORGANIZATION),
        Field(f"{P}birth_date", "Date", "Date of birth"),
        Field(f"{P}address", "Data", "Address"),
        Field(f"{P}postal_code", "Data", "Postal code"),
        Field(f"{P}city", "Data", "City", in_standard_filter=True),
        Field(f"{P}province", "Data", "Province"),
        Field(f"{P}country", "Data", "Country"),
        Field(f"{P}language", "Data", "Language"),
        Field(f"{P}badge", "Data", "Badge"),
        Field(f"{P}teacher_bio", "Small Text", "Teacher bio"),
        Field(f"{P}registered_at", "Datetime", "Registered at (Danza)"),
    ],
)

ORGANIZATION_FIELDS = FieldSet(
    ORGANIZATION,
    "Danza Classica",
    [
        Field(f"{P}school_id", "Data", "Danza school ID", unique=True),
        Field(f"{P}slug", "Data", "Slug"),
        Field(f"{P}email", "Data", "Email", options="Email"),
        Field(f"{P}phone", "Data", "Phone"),
        Field(f"{P}address", "Data", "Address"),
        Field(f"{P}city", "Data", "City", in_standard_filter=True),
        Field(f"{P}province", "Data", "Province"),
        Field(f"{P}country", "Data", "Country"),
        Field(f"{P}vat_number", "Data", "VAT number"),
        Field(f"{P}active", "Check", "Active on Danza", in_standard_filter=True),
        Field(f"{P}language", "Data", "Language"),
        Field(f"{P}timezone", "Data", "Time zone"),
        Field(f"{P}platform_fee", "Float", "Platform fee %"),
        Field(f"{P}shop_commission", "Float", "Shop commission %"),
        Field(f"{P}cancellation_hours", "Int", "Cancellation policy (hours)"),
        Field(f"{P}stripe_connected", "Check", "Stripe connected"),
        Field(f"{P}registered_at", "Datetime", "Registered at (Danza)"),
    ],
)

FIELDSETS = [CONTACT_FIELDS, ORGANIZATION_FIELDS]


def _school(obj, links):
    return {
        "organization_name": obj.name,
        "website": obj.website,
        f"{P}school_id": str(obj.pk),
        f"{P}slug": obj.slug,
        f"{P}email": email(obj.email),
        f"{P}phone": phone(obj.phone),
        f"{P}address": ", ".join(p for p in (obj.address, getattr(obj, "address_line2", "")) if p),
        f"{P}city": obj.city,
        f"{P}province": obj.province,
        f"{P}country": obj.country,
        f"{P}vat_number": obj.vat_number,
        f"{P}active": flag(obj.active),
        f"{P}language": obj.language,
        f"{P}timezone": obj.timezone,
        f"{P}platform_fee": num(obj.platform_fee_percentage),
        f"{P}shop_commission": num(obj.shop_commission_percentage),
        f"{P}cancellation_hours": obj.cancellation_policy_hours,
        f"{P}stripe_connected": flag(obj.stripe_onboarding_complete),
        f"{P}registered_at": dt(obj.created_at),
    }


def _student(obj, links):
    return {
        "first_name": first_name_of(obj.first_name, obj.name, obj.email),
        "last_name": obj.last_name,
        "email": email(obj.email),
        "phone": phone(obj.phone),
        "company_name": obj.school.name if obj.school_id else "",
        f"{P}student_id": str(obj.pk),
        f"{P}is_student": 1,
        f"{P}home_school": links.org(obj.school),
        f"{P}birth_date": d(obj.date_of_birth),
        f"{P}address": obj.address,
        f"{P}postal_code": obj.postal_code,
        f"{P}city": obj.city,
        f"{P}province": obj.province,
        f"{P}country": obj.country,
        f"{P}language": obj.language_preference,
        f"{P}badge": obj.badge,
        f"{P}registered_at": dt(obj.created_at),
    }


def _teacher(obj, links):
    return {
        "first_name": first_name_of(obj.first_name, obj.name, obj.email),
        "last_name": obj.last_name,
        "email": email(obj.email),
        "phone": phone(obj.phone),
        f"{P}teacher_id": str(obj.pk),
        f"{P}is_teacher": flag(obj.active),
        f"{P}address": obj.address,
        f"{P}teacher_bio": obj.bio,
    }


# --------------------------------------------------------------------------
# Our own modules
# --------------------------------------------------------------------------
LOCATION_FIELDS = [
    TITLE, SCHOOL,
    Field("address", "Data", "Address"),
    Field("phone", "Data", "Phone"),
    Field("google_maps_url", "Data", "Google Maps URL", options="URL"),
    Field("directions", "Small Text", "Directions"),
    CREATED,
]


def _location(obj, links):
    return {
        "title": obj.name, "school": links.org(obj.school), "address": obj.address, "phone": phone(obj.phone),
        "google_maps_url": obj.google_maps_url, "directions": obj.directions, "created_at": dt(obj.created_at),
    }


ROOM_FIELDS = [
    TITLE, SCHOOL,
    Field("location", "Link", "Location", "School Location", in_list_view=True),
    Field("capacity", "Int", "Capacity", in_list_view=True),
    Field("cost", "Currency", "Cost"),
]


def _room(obj, links):
    loc = obj.location
    return {
        "title": obj.name, "school": links.org(loc.school), "location": links.record(loc),
        "capacity": obj.capacity, "cost": num(obj.cost),
    }


def _closure_fields():
    return [
        TITLE, SCHOOL,
        Field("start_date", "Date", "From", in_list_view=True),
        Field("end_date", "Date", "To", in_list_view=True),
        select("closure_type", "Type", _choices("schools.SchoolClosure", "type")),
        Field("from_time", "Time", "From time"),
        Field("extends_packages", "Check", "Gives the days back to packages"),
        Field("notes", "Small Text", "Notes"),
    ]


def _closure(obj, links):
    span = f"{obj.date:%d/%m/%Y}" + (f" – {obj.end_date:%d/%m/%Y}" if obj.end_date else "")
    return {
        "title": f"{obj.school.name} · {span}", "school": links.org(obj.school), "start_date": d(obj.date),
        "end_date": d(obj.end_date), "closure_type": obj.type, "from_time": t(obj.from_time),
        "extends_packages": flag(obj.extends_packages), "notes": obj.notes,
    }


ENROLLMENT_FIELDS = [
    TITLE, STUDENT, SCHOOL,
    Field("enrolled_at", "Datetime", "Enrolled at", in_list_view=True),
    Field("imported_at", "Datetime", "Imported at"),
    Field("free_lesson_used", "Check", "Free lesson used"),
]


def _enrollment(obj, links):
    return {
        "title": f"{person_name(obj.student)} · {obj.school.name}", "contact": links.contact(obj.student),
        "school": links.org(obj.school), "enrolled_at": dt(obj.enrolled_at), "imported_at": dt(obj.imported_at),
        "free_lesson_used": flag(obj.free_lesson_used),
    }


LESSON_TYPE_FIELDS = [
    TITLE,
    Field("code", "Data", "Code", in_list_view=True),
    Field("name_it", "Data", "Name (it)"),
    Field("name_en", "Data", "Name (en)"),
    Field("name_fr", "Data", "Name (fr)"),
    Field("name_es", "Data", "Name (es)"),
    Field("level", "Data", "Level", in_list_view=True),
    Field("active", "Check", "Active", in_standard_filter=True),
]


def _lesson_type(obj, links):
    return {
        "title": lesson_type_name(obj), "code": obj.code, "name_it": obj.name_it, "name_en": obj.name_en,
        "name_fr": obj.name_fr, "name_es": obj.name_es, "level": obj.level, "active": flag(obj.active),
    }


COMPENSATION_PLAN_FIELDS = [
    TITLE, SCHOOL,
    Field("base_fee", "Currency", "Base fee", in_list_view=True),
    Field("bonus_threshold", "Int", "Bonus threshold (students)"),
    Field("bonus_per_student", "Currency", "Bonus per student"),
    Field("bonus_max_threshold", "Currency", "Bonus cap"),
]


def _compensation_plan(obj, links):
    return {
        "title": obj.name, "school": links.org(obj.school), "base_fee": num(obj.base_fee),
        "bonus_threshold": obj.bonus_threshold, "bonus_per_student": num(obj.bonus_per_student),
        "bonus_max_threshold": num(obj.bonus_max_threshold),
    }


TEACHER_SCHOOL_FIELDS = [
    TITLE, TEACHER, SCHOOL,
    Field("compensation_plan", "Link", "Compensation plan", "Compensation Plan"),
    Field("active", "Check", "Active", in_standard_filter=True),
    Field("can_view_all_lessons", "Check", "Sees every lesson"),
    Field("can_manage_bookings", "Check", "Manages bookings"),
]


def _teacher_school(obj, links):
    return {
        "title": f"{person_name(obj.teacher)} · {obj.school.name}", "teacher": links.contact(obj.teacher),
        "school": links.org(obj.school), "compensation_plan": links.record(obj.compensation_plan),
        "active": flag(obj.active), "can_view_all_lessons": flag(obj.can_view_all_lessons),
        "can_manage_bookings": flag(obj.can_manage_bookings),
    }


def _course_fields():
    return [
        TITLE, SCHOOL, TEACHER,
        Field("lesson_type", "Link", "Lesson type", "Lesson Type", in_standard_filter=True),
        Field("room", "Link", "Room", "School Room"),
        Field("compensation_plan", "Link", "Compensation plan", "Compensation Plan"),
        Field("frequency", "Data", "Frequency"),
        Field("start_date", "Date", "Start date", in_list_view=True),
        Field("end_date", "Date", "End date"),
        Field("start_time", "Time", "Start time"),
        Field("duration_minutes", "Int", "Duration (min)"),
        Field("max_capacity", "Int", "Capacity"),
        Field("credit_cost", "Float", "Credit cost"),
        Field("is_online", "Check", "Online"),
        Field("language", "Data", "Language"),
        Field("is_special_event", "Check", "Special event", in_standard_filter=True),
        select("event_status", "Event status", _choices("catalog.Course", "event_status")),
        Field("active", "Check", "Active", in_standard_filter=True),
        Field("description", "Small Text", "Description"),
        CREATED,
    ]


def _course(obj, links):
    return {
        "title": course_name(obj), "school": links.org(obj.school), "teacher": links.contact(obj.teacher),
        "lesson_type": links.record(obj.lesson_type), "room": links.record(obj.room),
        "compensation_plan": links.record(obj.compensation_plan), "frequency": obj.frequency,
        "start_date": d(obj.start_date), "end_date": d(obj.end_date), "start_time": t(obj.start_time),
        "duration_minutes": obj.duration_minutes, "max_capacity": obj.max_capacity,
        "credit_cost": num(obj.credit_cost), "is_online": flag(obj.is_online), "language": obj.language,
        "is_special_event": flag(obj.is_special_event), "event_status": obj.event_status,
        "active": flag(obj.active), "description": obj.description, "created_at": dt(obj.created_at),
    }


def _lesson_fields():
    return [
        TITLE, SCHOOL, TEACHER,
        Field("course", "Link", "Course", "Course", in_standard_filter=True),
        Field("lesson_type", "Link", "Lesson type", "Lesson Type"),
        Field("room", "Link", "Room", "School Room"),
        Field("lesson_date", "Date", "Date", in_list_view=True, in_standard_filter=True),
        Field("start_time", "Time", "Start time", in_list_view=True),
        Field("end_time", "Time", "End time"),
        Field("max_capacity", "Int", "Capacity"),
        Field("current_bookings", "Int", "Booked", in_list_view=True),
        select("status", "Status", _choices("catalog.Lesson", "status"), in_standard_filter=True),
        Field("is_online", "Check", "Online"),
        Field("no_teacher", "Check", "No teacher"),
        # The columns of Reports › Lessons, computed (svolgo/lesson_figures):
        # the office does its accounts on these.
        Field("room_cost", "Currency", "Room cost"),
        Field("compensation_plan", "Link", "Compensation plan", "Compensation Plan"),
        Field("compensation_fee", "Currency", "Compensation"),
        Field("revenue", "Currency", "Revenue"),
        Field("profit", "Currency", "Lesson profit"),
        Field("revenue_incomplete", "Check", "Revenue incomplete (unlimited package)"),
        Field("is_estimate", "Check", "Estimate (lesson still ahead)"),
        Field("attended", "Int", "Attended"),
        Field("no_shows", "Int", "No-shows"),
        Field("cancelled_bookings", "Int", "Cancelled bookings"),
        Field("booked_rate", "Percent", "% Filled"),
        Field("attended_rate", "Percent", "% Attended"),
        Field("no_show_rate", "Percent", "% No-show"),
        Field("cancelled_rate", "Percent", "% Cancelled"),
        Field("concurrent_set", "Data", "Counted with its concurrent lessons"),
    ]


def pct(part: int | float, whole: int | float) -> float | None:
    """The page's percentages (school/reports `pct`): none without a whole."""
    return round(part / whole * 100, 1) if whole and whole > 0 else None


def _lesson_figures(obj):
    from .lesson_figures import figures_of

    return figures_of(obj)


def _prepare_lessons(lessons: list) -> None:
    from .lesson_figures import prepare

    prepare(lessons)


def _lesson_deps(obj) -> list:
    # The plan that pays the lesson may be the teacher's at this school, not a
    # field of the lesson: it comes with the figures.
    return _nonnull(obj.school, obj.teacher, obj.course, obj.lesson_type, obj.room, _lesson_figures(obj).plan)


def _lesson(obj, links):
    fig = _lesson_figures(obj)
    booked = obj.current_bookings or 0
    return {
        "title": lesson_title(obj), "school": links.org(obj.school), "teacher": links.contact(obj.teacher),
        "course": links.record(obj.course), "lesson_type": links.record(obj.lesson_type),
        "room": links.record(obj.room), "lesson_date": d(obj.date), "start_time": t(obj.start_time),
        "end_time": t(obj.end_time), "max_capacity": obj.max_capacity, "current_bookings": obj.current_bookings,
        "status": obj.status, "is_online": flag(obj.is_online), "no_teacher": flag(obj.no_teacher),
        "room_cost": num(fig.room_cost), "compensation_plan": links.record(fig.plan),
        "compensation_fee": num(fig.compensation_fee), "revenue": num(fig.revenue), "profit": num(fig.profit),
        "revenue_incomplete": flag(fig.revenue_incomplete), "is_estimate": flag(fig.is_estimate),
        "attended": fig.attended, "no_shows": fig.no_shows, "cancelled_bookings": fig.cancelled_bookings,
        # the page's four rates, on the same wholes
        "booked_rate": pct(booked, obj.max_capacity or 0), "attended_rate": pct(fig.attended, booked),
        "no_show_rate": pct(fig.no_shows, booked),
        "cancelled_rate": pct(fig.cancelled_bookings, booked + fig.cancelled_bookings),
        # a pinned set is paid once (fee on the lead, each room once): the
        # same text on its lessons says which ones add up
        "concurrent_set": (
            f"{obj.date:%d/%m/%Y} {obj.start_time:%H:%M} · {person_name(obj.teacher)}" if fig.pinned_set else ""
        ),
    }


def _package_fields():
    return [
        TITLE, SCHOOL,
        Field("credits", "Float", "Credits", in_list_view=True),
        Field("price", "Currency", "Price", in_list_view=True),
        Field("validity_days", "Int", "Validity"),
        select("validity_unit", "Validity unit", _choices("catalog.Package", "validity_unit")),
        select("mode_filter", "Mode", _choices("catalog.Package", "mode_filter")),
        Field("is_unlimited", "Check", "Unlimited"),
        Field("is_recurring", "Check", "Recurring (subscription)", in_standard_filter=True),
        Field("is_drop_in", "Check", "Drop-in"),
        Field("is_vip", "Check", "VIP"),
        Field("weekly_booking_cap", "Int", "Weekly booking cap"),
        Field("language", "Data", "Language"),
        Field("active", "Check", "Active", in_standard_filter=True),
    ]


def _package(obj, links):
    return {
        "title": package_name(obj) or "Package", "school": links.org(obj.school), "credits": num(obj.credits),
        "price": num(obj.price), "validity_days": obj.validity_days, "validity_unit": obj.validity_unit,
        "mode_filter": obj.mode_filter, "is_unlimited": flag(obj.is_unlimited),
        "is_recurring": flag(obj.is_recurring), "is_drop_in": flag(obj.is_drop_in), "is_vip": flag(obj.is_vip),
        "weekly_booking_cap": obj.weekly_booking_cap, "language": obj.language, "active": flag(obj.active),
    }


def _student_package_fields():
    return [
        TITLE, STUDENT, SCHOOL,
        Field("lesson_package", "Link", "Package", "Lesson Package", in_standard_filter=True),
        Field("credits_total", "Float", "Credits total"),
        Field("credits_remaining", "Float", "Credits remaining", in_list_view=True),
        select("status", "Status", _choices("students.StudentPackage", "status"), in_list_view=True,
               in_standard_filter=True),
        Field("purchased_at", "Datetime", "Purchased at"),
        Field("starts_at", "Datetime", "Starts at"),
        Field("expires_at", "Datetime", "Expires at", in_list_view=True),
        Field("payment_method", "Data", "Payment method"),
        Field("next_renewal_at", "Datetime", "Next renewal"),
        Field("cancelled_at", "Datetime", "Cancelled at"),
        Field("deleted_at", "Datetime", "Deleted at"),
    ]


def _student_package(obj, links):
    name = package_name(obj.package) or "Package"
    return {
        "title": f"{person_name(obj.student)} · {name}", "contact": links.contact(obj.student),
        "school": links.org(obj.school), "lesson_package": links.record(obj.package),
        "credits_total": num(obj.credits_total), "credits_remaining": num(obj.credits_remaining),
        "status": obj.status, "purchased_at": dt(obj.purchased_at), "starts_at": dt(obj.starts_at),
        "expires_at": dt(obj.expires_at), "payment_method": obj.payment_method,
        "next_renewal_at": dt(obj.next_renewal_at), "cancelled_at": dt(obj.cancelled_at),
        "deleted_at": dt(obj.deleted_at),
    }


def _extension_fields():
    return [
        TITLE, SCHOOL,
        Field("student_package", "Link", "Student package", "Student Package", in_list_view=True),
        select("extension_kind", "Kind", _choices("students.StudentPackageExtension", "kind")),
        Field("closure", "Link", "Closure", "School Closure"),
        Field("days", "Int", "Days", in_list_view=True),
        Field("period_start", "Date", "Period start"),
        Field("period_end", "Date", "Period end"),
        Field("expires_before", "Datetime", "Expiry before"),
        Field("expires_after", "Datetime", "Expiry after"),
        Field("revoked_at", "Datetime", "Revoked at"),
        Field("note", "Small Text", "Note"),
        CREATED,
    ]


def _extension(obj, links):
    return {
        "title": f"+{obj.days} · {person_name(obj.student_package.student)}", "school": links.org(obj.school),
        "student_package": links.record(obj.student_package), "extension_kind": obj.kind,
        "closure": links.record(obj.closure), "days": obj.days, "period_start": d(obj.period_start),
        "period_end": d(obj.period_end), "expires_before": dt(obj.expires_before),
        "expires_after": dt(obj.expires_after), "revoked_at": dt(obj.revoked_at), "note": obj.note,
        "created_at": dt(obj.created_at),
    }


def _credit_grant_fields():
    return [
        TITLE, STUDENT, SCHOOL,
        Field("student_package", "Link", "Student package", "Student Package"),
        select("grant_kind", "Kind", _choices("students.ManualCreditGrant", "kind"), in_list_view=True,
               in_standard_filter=True),
        Field("amount", "Float", "Credits", in_list_view=True),
        Field("price", "Currency", "Price"),
        Field("payment_method", "Data", "Payment method"),
        Field("package_name", "Data", "Package name"),
        Field("reason", "Small Text", "Reason"),
        Field("note", "Small Text", "Note"),
        CREATED,
    ]


def _credit_grant(obj, links):
    return {
        "title": f"{obj.get_kind_display()} {obj.amount} · {person_name(obj.student)}",
        "contact": links.contact(obj.student), "school": links.org(obj.school),
        "student_package": links.record(obj.package), "grant_kind": obj.kind, "amount": num(obj.amount),
        "price": num(obj.price), "payment_method": obj.payment_method, "package_name": obj.package_name,
        "reason": obj.reason, "note": obj.note, "created_at": dt(obj.created_at),
    }


def _booking_fields():
    return [
        TITLE, STUDENT, SCHOOL,
        Field("lesson", "Link", "Lesson", "Lesson", in_list_view=True),
        Field("lesson_date", "Date", "Lesson date", in_list_view=True, in_standard_filter=True),
        select("status", "Status", _choices("bookings.Booking", "status"), in_list_view=True,
               in_standard_filter=True),
        select("access_source", "Paid with", _choices("bookings.Booking", "access_source")),
        Field("student_package", "Link", "Student package", "Student Package"),
        Field("credits_deducted", "Float", "Credits used"),
        Field("booked_at", "Datetime", "Booked at"),
        Field("cancelled_at", "Datetime", "Cancelled at"),
        select("cancellation_type", "Cancellation", _choices("bookings.Booking", "cancellation_type")),
        Field("credit_refunded", "Check", "Credit refunded"),
        Field("attendance_status", "Data", "Attendance", in_standard_filter=True),
        Field("attendance_burns_credit", "Check", "Attendance burns credit"),
        Field("attendance_marked_at", "Datetime", "Attendance marked at"),
    ]


def _booking(obj, links):
    marks = sorted(obj.attendance.all(), key=lambda a: a.marked_at)
    mark = marks[-1] if marks else None
    status_ref = mark.status_ref if mark else None
    return {
        "title": f"{person_name(obj.student)} · {lesson_title(obj.lesson)}", "contact": links.contact(obj.student),
        "school": links.org(obj.school), "lesson": links.record(obj.lesson), "lesson_date": d(obj.lesson.date),
        "status": obj.status, "access_source": obj.access_source,
        "student_package": links.record(obj.student_package), "credits_deducted": num(obj.credits_deducted),
        "booked_at": dt(obj.booked_at), "cancelled_at": dt(obj.cancelled_at),
        "cancellation_type": obj.cancellation_type, "credit_refunded": flag(obj.credit_refunded),
        "attendance_status": (status_ref.name if status_ref else (mark.status if mark else "")),
        "attendance_burns_credit": flag(status_ref.burns_credit) if status_ref else 0,
        "attendance_marked_at": dt(mark.marked_at) if mark else None,
    }


def _payment_fields():
    return [
        TITLE, STUDENT, SCHOOL,
        select("payment_type", "Type", _choices("commerce.Transaction", "type"), in_standard_filter=True),
        select("status", "Status", _choices("commerce.Transaction", "status"), in_list_view=True,
               in_standard_filter=True),
        Field("product_name", "Data", "Product"),
        Field("amount", "Currency", "Amount", in_list_view=True),
        Field("currency", "Data", "Currency"),
        Field("discount", "Currency", "Discount"),
        Field("platform_fee", "Currency", "Platform fee"),
        Field("school_amount", "Currency", "School amount"),
        Field("payment_method", "Data", "Payment method", in_standard_filter=True),
        Field("referral_school", "Link", "Referral school", ORGANIZATION),
        Field("referral_commission", "Currency", "Referral commission"),
        Field("credit_grant", "Link", "Credit grant", "Credit Grant"),
        Field("stripe_payment_id", "Data", "Stripe payment ID"),
        Field("invoice_url", "Data", "Invoice", options="URL"),
        Field("paid_at", "Datetime", "Date", in_list_view=True),
        Field("first_purchase", "Select", "First purchase", "\n" + "\n".join(FIRST_PURCHASE_LABELS.values()),
              in_standard_filter=True),
    ]


# The badge of Pagamenti (Carlo, 2026-12-09), as the page shows it in Italian:
# the office's users filter on it, a code would mean nothing to them.
FIRST_PURCHASE_LABELS = {
    "single": "Primo acquisto Singola",
    "package": "Primo acquisto Pacchetto",
    "package_after_single": "Primo pacchetto dopo Singola",
}
FIRST_PURCHASE_ATTR = "_svolgo_first_purchase"


def _prepare_payments(payments: list) -> None:
    """The badges of a whole chunk in one read of the students' histories
    (the page's own rule, commerce/report_views._first_purchases); a badge
    depends on the student's other purchases, so it is never stored."""
    from commerce.report_views import _first_purchases

    students = {p.student_id for p in payments if p.student_id}
    badges = _first_purchases(student_ids=students) if students else {}
    for payment in payments:
        setattr(payment, FIRST_PURCHASE_ATTR, badges.get(payment.pk))


def _first_purchase_of(obj) -> str:
    if not hasattr(obj, FIRST_PURCHASE_ATTR):  # a single push: not prepared
        _prepare_payments([obj])
    return FIRST_PURCHASE_LABELS.get(getattr(obj, FIRST_PURCHASE_ATTR), "")


def _payment(obj, links):
    return {
        "title": f"{obj.product_name or obj.get_type_display()} · {person_name(obj.student) or obj.school.name}",
        "contact": links.contact(obj.student), "school": links.org(obj.school), "payment_type": obj.type,
        "status": obj.status, "product_name": obj.product_name, "amount": num(obj.amount),
        "currency": (obj.currency or "").upper(), "discount": num(obj.discount),
        "platform_fee": num(obj.platform_fee), "school_amount": num(obj.school_amount),
        "payment_method": obj.payment_method, "referral_school": links.org(obj.referral_school),
        "referral_commission": num(obj.referral_commission), "credit_grant": links.record(obj.manual_grant),
        "stripe_payment_id": obj.stripe_payment_id, "invoice_url": obj.invoice_url,
        "paid_at": dt(obj.created_at), "first_purchase": _first_purchase_of(obj),
    }


def _discount_fields():
    return [
        TITLE, SCHOOL,
        Field("code", "Data", "Code", in_list_view=True),
        select("discount_type", "Type", _choices("commerce.DiscountCode", "type")),
        Field("value", "Float", "Value", in_list_view=True),
        Field("minimum_order", "Currency", "Minimum order"),
        select("valid_for", "Valid for", _choices("commerce.DiscountCode", "valid_for")),
        Field("expires_at", "Datetime", "Expires at"),
        Field("max_uses", "Int", "Max uses"),
        Field("usage_count", "Int", "Times used", in_list_view=True),
        Field("active", "Check", "Active", in_standard_filter=True),
    ]


def _discount(obj, links):
    return {
        "title": obj.name, "school": links.org(obj.school), "code": obj.code, "discount_type": obj.type,
        "value": num(obj.value), "minimum_order": num(obj.minimum_order), "valid_for": obj.valid_for,
        "expires_at": dt(obj.expires_at), "max_uses": obj.max_uses, "usage_count": obj.usage_count,
        "active": flag(obj.active),
    }


REFERRER_FIELDS = [
    TITLE,
    Field("email", "Data", "Email", options="Email"),
    Field("phone", "Data", "Phone"),
    Field("active", "Check", "Active"),
]


def _referrer(obj, links):
    return {"title": person_name(obj), "email": email(obj.email), "phone": phone(obj.phone), "active": flag(obj.active)}


PRODUCT_FIELDS = [
    TITLE, SCHOOL,
    Field("category", "Data", "Category", in_standard_filter=True),
    Field("price", "Currency", "Price", in_list_view=True),
    Field("original_price", "Currency", "Original price"),
    Field("shipping_cost", "Currency", "Shipping"),
    Field("online", "Check", "Sold online"),
    Field("active", "Check", "Active", in_standard_filter=True),
    Field("description", "Small Text", "Description"),
]


def _product(obj, links):
    return {
        "title": obj.name, "school": links.org(obj.school), "category": obj.category, "price": num(obj.price),
        "original_price": num(obj.original_price), "shipping_cost": num(obj.shipping_cost),
        "online": flag(obj.online), "active": flag(obj.active), "description": obj.description,
    }


VARIANT_FIELDS = [
    TITLE,
    Field("product", "Link", "Product", "Shop Product", in_list_view=True, in_standard_filter=True),
    Field("size", "Data", "Size"),
    Field("color", "Data", "Color"),
    Field("stock", "Int", "Stock", in_list_view=True),
    Field("sold", "Int", "Sold"),
]


def _variant(obj, links):
    label = " / ".join(p for p in (obj.size, obj.color) if p) or "—"
    return {
        "title": f"{obj.product.name} · {label}", "product": links.record(obj.product), "size": obj.size,
        "color": obj.color, "stock": obj.stock, "sold": obj.sold,
    }


def _order_fields():
    return [
        TITLE, STUDENT, SCHOOL,
        select("status", "Status", _choices("commerce.ShopOrder", "status"), in_list_view=True,
               in_standard_filter=True),
        Field("subtotal", "Currency", "Subtotal"),
        Field("discount_amount", "Currency", "Discount"),
        Field("referral_school", "Link", "Referral school", ORGANIZATION),
        Field("referral_discount", "Currency", "Referral discount"),
        Field("shipping", "Currency", "Shipping"),
        Field("total", "Currency", "Total", in_list_view=True),
        Field("items", "Long Text", "Items"),
        Field("stripe_payment_id", "Data", "Stripe payment ID"),
        Field("ordered_at", "Datetime", "Ordered at", in_list_view=True),
    ]


def _order(obj, links):
    return {
        "title": f"Order {str(obj.pk)[:8]} · {person_name(obj.student)}", "contact": links.contact(obj.student),
        "school": links.org(obj.school), "status": obj.status, "subtotal": num(obj.subtotal),
        "discount_amount": num(obj.discount_amount), "referral_school": links.org(obj.referral_school),
        "referral_discount": num(obj.referral_discount), "shipping": num(obj.shipping), "total": num(obj.total),
        "items": json.dumps(obj.items, ensure_ascii=False, default=str), "stripe_payment_id": obj.stripe_payment_id,
        "ordered_at": dt(obj.created_at),
    }


def _sale_fields():
    return [
        TITLE, STUDENT, SCHOOL,
        Field("product", "Link", "Product", "Shop Product", in_standard_filter=True),
        Field("variant", "Link", "Variant", "Shop Product Variant"),
        Field("shop_order", "Link", "Order", "Shop Order"),
        Field("qty", "Int", "Qty", in_list_view=True),
        Field("unit_price", "Currency", "Unit price"),
        Field("discount", "Currency", "Discount"),
        Field("shipping", "Currency", "Shipping"),
        Field("total", "Currency", "Total", in_list_view=True),
        Field("size", "Data", "Size"),
        Field("color", "Data", "Color"),
        select("source", "Source", _choices("commerce.ShopSale", "source"), in_standard_filter=True),
        Field("payment_method", "Data", "Payment method"),
        Field("referrer", "Link", "Referrer", "Shop Referrer"),
        Field("referrer_name", "Data", "Referrer (as typed)"),
        Field("referrer_percentage", "Float", "Referrer %"),
        Field("referrer_commission", "Currency", "Referrer commission"),
        Field("commission", "Currency", "School commission"),
        Field("commission_waived", "Check", "Commission waived"),
        Field("sold_at", "Date", "Sold on", in_list_view=True, in_standard_filter=True),
        Field("notes", "Small Text", "Notes"),
    ]


def _sale(obj, links):
    order_model = apps.get_model("commerce.ShopOrder")
    has_order = bool(obj.order_id) and order_model._default_manager.filter(pk=obj.order_id).exists()
    return {
        "title": f"{obj.product.name} × {obj.qty} · {obj.sold_at:%d/%m/%Y}", "contact": links.contact(obj.student),
        "school": links.org(obj.school), "product": links.record(obj.product),
        "variant": links.record(obj.variant), "shop_order": str(obj.order_id) if has_order else None,
        "qty": obj.qty, "unit_price": num(obj.unit_price), "discount": num(obj.discount),
        "shipping": num(obj.shipping), "total": num(obj.total), "size": obj.size, "color": obj.color,
        "source": obj.source, "payment_method": obj.payment_method,
        "referrer": links.record(obj.referrer_contact), "referrer_name": obj.referrer,
        "referrer_percentage": num(obj.referrer_percentage), "referrer_commission": num(obj.referrer_commission),
        "commission": num(obj.commission), "commission_waived": flag(obj.commission_waived),
        "sold_at": d(obj.sold_at), "notes": obj.notes,
    }


def _sale_deps(obj):
    deps = _nonnull(obj.school, obj.student, obj.product, obj.variant, obj.referrer_contact)
    if obj.order_id:
        order = apps.get_model("commerce.ShopOrder")._default_manager.filter(pk=obj.order_id).first()
        if order is not None:
            deps.append(order)
    return deps


COMPENSATION_PAYMENT_FIELDS = [
    TITLE, TEACHER, SCHOOL,
    Field("month", "Data", "Month", in_list_view=True, in_standard_filter=True),
    Field("amount", "Currency", "Amount", in_list_view=True),
    Field("status", "Data", "Status", in_standard_filter=True),
    Field("paid_at", "Datetime", "Paid at"),
    Field("payment_method", "Data", "Payment method"),
    Field("note", "Small Text", "Note"),
]


def _compensation_payment(obj, links):
    return {
        "title": f"{person_name(obj.teacher)} · {obj.month}", "teacher": links.contact(obj.teacher),
        "school": links.org(obj.school), "month": obj.month, "amount": num(obj.amount), "status": obj.status,
        "paid_at": dt(obj.paid_at), "payment_method": obj.payment_method, "note": obj.note,
    }


def _document_fields():
    return [
        TITLE, STUDENT, SCHOOL,
        Field("document_type", "Data", "Document", in_list_view=True, in_standard_filter=True),
        Field("variant", "Data", "Variant"),
        select("status", "Status", _choices("students.StudentDocument", "status"), in_list_view=True,
               in_standard_filter=True),
        Field("uploaded_at", "Datetime", "Uploaded at"),
        Field("expires_at", "Datetime", "Expires at", in_list_view=True),
        Field("validated_at", "Datetime", "Validated at"),
        Field("note", "Small Text", "Note"),
    ]


def _document(obj, links):
    kind = obj.type_ref.name if obj.type_ref_id else obj.type
    return {
        "title": f"{kind} · {person_name(obj.student)}", "contact": links.contact(obj.student),
        "school": links.org(obj.school), "document_type": kind, "variant": obj.variant, "status": obj.status,
        "uploaded_at": dt(obj.uploaded_at), "expires_at": dt(obj.expires_at),
        "validated_at": dt(obj.validated_at), "note": obj.note,
    }


# --------------------------------------------------------------------------
# The table — ordered so every spec follows the ones it links to
# --------------------------------------------------------------------------
def _build_specs() -> list[Spec]:
    m = _module
    return [
        Spec("school", "schools.School", ORGANIZATION, "organization", _school),
        Spec("teacher", "teachers.Teacher", CONTACT, "contact", _teacher,
             id_field=f"{P}teacher_id", role_flag=f"{P}is_teacher",
             own_fields=(f"{P}teacher_bio",)),
        Spec("student", "students.Student", CONTACT, "contact", _student,
             deps=lambda o: _nonnull(o.school), select_related=("school",),
             id_field=f"{P}student_id", role_flag=f"{P}is_student",
             own_fields=(f"{P}home_school", f"{P}birth_date", f"{P}postal_code", f"{P}city", f"{P}province",
                         f"{P}country", f"{P}language", f"{P}badge", f"{P}registered_at")),
        Spec("school_location", "schools.SchoolLocation", "School Location", "module", _location,
             deps=lambda o: [o.school], select_related=("school",),
             module=m(LOCATION_FIELDS, "School Location", "A school's venue (Danza Classica).")),
        Spec("school_room", "schools.SchoolRoom", "School Room", "module", _room,
             deps=lambda o: [o.location.school, o.location], select_related=("location__school",),
             module=m(ROOM_FIELDS, "School Room", "A room of a venue (Danza Classica).")),
        Spec("school_closure", "schools.SchoolClosure", "School Closure", "module", _closure,
             deps=lambda o: [o.school], select_related=("school",),
             module=m(_closure_fields(), "School Closure", "Days a school is closed (Danza Classica).")),
        Spec("enrollment", "schools.SchoolStudent", "Enrollment", "module", _enrollment,
             deps=lambda o: [o.school, o.student], select_related=("school", "student"),
             module=m(ENROLLMENT_FIELDS, "Enrollment", "A student enrolled at a school (Danza Classica).")),
        Spec("lesson_type", "catalog.LessonType", "Lesson Type", "module", _lesson_type,
             module=m(LESSON_TYPE_FIELDS, "Lesson Type", "The Metodo catalogue of lesson types (Danza Classica).")),
        Spec("compensation_plan", "teachers.CompensationPlan", "Compensation Plan", "module", _compensation_plan,
             deps=lambda o: [o.school], select_related=("school",),
             module=m(COMPENSATION_PLAN_FIELDS, "Compensation Plan", "How a school pays its teachers (Danza Classica).")),
        Spec("teacher_school", "teachers.TeacherSchool", "Teacher School", "module", _teacher_school,
             deps=lambda o: _nonnull(o.school, o.teacher, o.compensation_plan),
             select_related=("school", "teacher", "compensation_plan"),
             module=m(TEACHER_SCHOOL_FIELDS, "Teacher School", "A teacher working at a school (Danza Classica).")),
        Spec("course", "catalog.Course", "Course", "module", _course,
             deps=lambda o: _nonnull(o.school, o.teacher, o.lesson_type, o.room, o.compensation_plan),
             select_related=("school", "teacher", "lesson_type", "room", "compensation_plan"),
             module=m(_course_fields(), "Course", "A course or special event (Danza Classica).")),
        Spec("lesson", "catalog.Lesson", "Lesson", "module", _lesson, deps=_lesson_deps,
             select_related=("school", "teacher", "course__lesson_type", "lesson_type", "room", "compensation_plan"),
             prepare=_prepare_lessons,
             module=m(_lesson_fields(), "Lesson", "One lesson on the calendar, with its figures (Danza Classica).")),
        Spec("lesson_package", "catalog.Package", "Lesson Package", "module", _package,
             deps=lambda o: _nonnull(o.school), select_related=("school",),
             module=m(_package_fields(), "Lesson Package", "A package or subscription on sale (Danza Classica).")),
        Spec("student_package", "students.StudentPackage", "Student Package", "module", _student_package,
             deps=lambda o: _nonnull(o.school, o.student, o.package), select_related=("school", "student", "package"),
             module=m(_student_package_fields(), "Student Package", "A package a student holds (Danza Classica).")),
        Spec("package_extension", "students.StudentPackageExtension", "Package Extension", "module", _extension,
             deps=lambda o: _nonnull(o.school, o.student_package, o.closure),
             select_related=("school", "student_package__student", "closure"),
             module=m(_extension_fields(), "Package Extension", "Days added to a package's validity (Danza Classica).")),
        Spec("credit_grant", "students.ManualCreditGrant", "Credit Grant", "module", _credit_grant,
             deps=lambda o: _nonnull(o.school, o.student, o.package), select_related=("school", "student", "package"),
             module=m(_credit_grant_fields(), "Credit Grant", "Credits given or taken by hand (Danza Classica).")),
        Spec("booking", "bookings.Booking", "Booking", "module", _booking,
             deps=lambda o: _nonnull(o.school, o.student, o.lesson, o.student_package),
             select_related=("school", "student", "lesson__course__lesson_type", "lesson__lesson_type",
                             "student_package"),
             prefetch_related=("attendance__status_ref",),
             module=m(_booking_fields(), "Booking", "A student's place on a lesson, with attendance (Danza Classica).")),
        Spec("payment", "commerce.Transaction", "Payment", "module", _payment,
             deps=lambda o: _nonnull(o.school, o.student, o.referral_school, o.manual_grant),
             select_related=("school", "student", "referral_school", "manual_grant"),
             prepare=_prepare_payments,
             module=m(_payment_fields(), "Payment", "Money received (Danza Classica).")),
        Spec("discount_code", "commerce.DiscountCode", "Discount Code", "module", _discount,
             deps=lambda o: _nonnull(o.school), select_related=("school",),
             module=m(_discount_fields(), "Discount Code", "A discount code (Danza Classica).")),
        Spec("shop_referrer", "commerce.ShopReferrer", "Shop Referrer", "module", _referrer,
             module=m(REFERRER_FIELDS, "Shop Referrer", "Someone who brings shop sales (Danza Classica).")),
        Spec("shop_product", "commerce.ShopProduct", "Shop Product", "module", _product,
             deps=lambda o: _nonnull(o.school), select_related=("school",),
             module=m(PRODUCT_FIELDS, "Shop Product", "A product of the shop (Danza Classica).")),
        Spec("shop_product_variant", "commerce.ShopProductVariant", "Shop Product Variant", "module", _variant,
             deps=lambda o: [o.product], select_related=("product",),
             module=m(VARIANT_FIELDS, "Shop Product Variant", "A size/colour of a product, with stock (Danza Classica).")),
        Spec("shop_order", "commerce.ShopOrder", "Shop Order", "module", _order,
             deps=lambda o: _nonnull(o.school, o.student, o.referral_school),
             select_related=("school", "student", "referral_school"),
             module=m(_order_fields(), "Shop Order", "An online shop order (Danza Classica).")),
        Spec("shop_sale", "commerce.ShopSale", "Shop Sale", "module", _sale, deps=_sale_deps,
             select_related=("school", "student", "product", "variant", "referrer_contact"),
             module=m(_sale_fields(), "Shop Sale", "One line sold, online or by hand (Danza Classica).")),
        Spec("compensation_payment", "teachers.TeacherCompensationPayment", "Compensation Payment", "module",
             _compensation_payment, deps=lambda o: [o.school, o.teacher], select_related=("school", "teacher"),
             module=m(COMPENSATION_PAYMENT_FIELDS, "Compensation Payment", "A month's pay to a teacher (Danza Classica).")),
        Spec("student_document", "students.StudentDocument", "Student Document", "module", _document,
             deps=lambda o: [o.school, o.student], select_related=("school", "student", "type_ref"),
             module=m(_document_fields(), "Student Document", "A student's document — data only, no file (Danza Classica).")),
    ]


_SPECS: list[Spec] | None = None


def specs() -> list[Spec]:
    global _SPECS
    if _SPECS is None:
        _SPECS = _build_specs()
    return _SPECS


def spec_by_key(key: str) -> Spec:
    for spec in specs():
        if spec.key == key:
            return spec
    raise KeyError(key)


def spec_for_model(model) -> Spec | None:
    label = model._meta.label
    for spec in specs():
        if spec.model_label == label:
            return spec
    return None


def spec_for_instance(obj) -> Spec | None:
    return spec_for_model(type(obj))


def modules() -> list[Module]:
    return [spec.module for spec in specs() if spec.module is not None]
