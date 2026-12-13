import uuid
from datetime import date, datetime, time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.db.models import Q
from django.utils import timezone

from core.models import UUIDModel, UUIDTimeStampedModel


def zone_or_utc(name: str | None) -> ZoneInfo:
    """An IANA name as a ZoneInfo, UTC when blank or unknown: the ONE fallback
    for every wall-clock decision (lesson times, closures, package expiries).
    A bad name used to be a 500 on one path and UTC on another."""
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


class School(UUIDTimeStampedModel):
    name = models.CharField(max_length=255)
    slug = models.SlugField(max_length=255, unique=True)
    email = models.EmailField()
    phone = models.CharField(max_length=40, blank=True)

    address = models.CharField(max_length=255, blank=True)
    address_line2 = models.CharField(max_length=255, blank=True)
    city = models.CharField(max_length=120, blank=True)
    province = models.CharField(max_length=120, blank=True)
    country = models.CharField(max_length=120, blank=True)
    website = models.CharField(max_length=255, blank=True)
    vat_number = models.CharField(max_length=60, blank=True)
    logo_url = models.TextField(blank=True)

    active = models.BooleanField(default=False)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="owned_schools"
    )

    # Billing / Stripe Connect
    platform_fee_percentage = models.DecimalField(max_digits=5, decimal_places=2, default=10)
    shop_commission_percentage = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    stripe_account_id = models.CharField(max_length=255, blank=True)
    stripe_onboarding_complete = models.BooleanField(default=False)
    grace_period_days = models.IntegerField(default=7)
    free_trial_ends_at = models.DateTimeField(null=True, blank=True)

    # Booking / policy config
    cancellation_policy_hours = models.IntegerField(default=24)
    # The school's own order of its sidebar sections (nav keys, e.g.
    # ["dashboard", "students", "calendar", ...]), set from Settings with
    # up/down arrows; keys not listed follow in the default order.
    nav_order = models.JSONField(default=list, blank=True)
    min_booking_notice_hours = models.IntegerField(default=2)
    free_first_lesson = models.BooleanField(default=False)
    show_teacher_to_students = models.BooleanField(default=True)
    # "3 posti disponibili" sulla card di prenotazione e sulla bacheca
    # pubblica: alcune scuole preferiscono non farlo vedere (una classe
    # mezza vuota scoraggia). "Completa" resta sempre visibile: non si puo'
    # prenotare comunque. Chi lavora nella scuola vede i numeri come prima.
    show_available_spots_to_students = models.BooleanField(default=True)
    block_booking_on_documents = models.BooleanField(default=False)

    ical_token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    language = models.CharField(max_length=8, default="it")

    # IANA timezone name, used to interpret every lesson's naive date+start_time
    # as THIS school's local wall-clock time (QA R2-H14): Django's own
    # TIME_ZONE is "UTC", so without this a lesson stored as "12:12" was
    # treated as 12:12 UTC when computing cancellation-policy / min-notice
    # decisions, a 2h drift from Rome's actual CEST offset that inverted
    # refund-eligibility right at the policy boundary. Default matches the
    # implicit assumption every existing seed/demo school already has
    # (Italian-first product, no non-Italian school in this codebase yet).
    timezone = models.CharField(max_length=60, default="Europe/Rome")

    class Meta:
        db_table = "schools"

    def tzinfo(self) -> ZoneInfo:
        return zone_or_utc(self.timezone)

    def end_of_day(self, day: date) -> datetime:
        """The last instant of `day` as the school reads its calendar: "valid
        through this day" for a package expiry, whatever the server's zone."""
        return datetime.combine(day, time.max, tzinfo=self.tzinfo())

    def __str__(self):
        return self.name


class SchoolLocation(UUIDTimeStampedModel):
    school = models.ForeignKey(School, on_delete=models.CASCADE, related_name="locations")
    name = models.CharField(max_length=255)
    address = models.CharField(max_length=255, blank=True)
    google_maps_url = models.TextField(blank=True)
    # "Come arrivare": metro stop, entrance, landmark. Kept apart from
    # `address` so that one stays a clean postal address a calendar can
    # geocode (Carlo, 2026-10-06: the directions used to live in parentheses
    # inside the address, which broke the event's "Where"). Shown under the
    # address in the lesson emails and in the calendar event's notes.
    directions = models.TextField(blank=True, default="")
    phone = models.CharField(max_length=40, blank=True)

    class Meta:
        db_table = "school_locations"

    def __str__(self):
        return self.name


class SchoolRoom(UUIDTimeStampedModel):
    location = models.ForeignKey(SchoolLocation, on_delete=models.CASCADE, related_name="rooms")
    name = models.CharField(max_length=255)
    capacity = models.IntegerField(default=10)
    cost = models.DecimalField(max_digits=10, decimal_places=2, default=0)

    class Meta:
        db_table = "school_rooms"

    def __str__(self):
        return self.name


class SchoolRole(models.Model):
    """Matrice ruolo scuola → permessi, configurata SOLO da HQ (per Carlo:
    gestione accentrata; le scuole la leggono in Team). Le chiavi dei permessi
    sono le sezioni del pannello scuola (stesse key della nav)."""

    key = models.CharField(max_length=40, primary_key=True)
    label = models.CharField(max_length=120)
    builtin = models.BooleanField(default=False)
    permissions = ArrayField(models.CharField(max_length=60), default=list, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "school_roles"

    def __str__(self):
        return self.label


class SchoolMembership(models.Model):
    """A school-role user can belong to several schools (migration 034)."""

    profile = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="school_memberships"
    )
    school = models.ForeignKey(School, on_delete=models.CASCADE, related_name="memberships")
    sub_role = models.CharField(max_length=40, default="admin")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "school_memberships"
        constraints = [
            models.UniqueConstraint(fields=["profile", "school"], name="uniq_school_membership")
        ]

    def __str__(self):
        return f"{self.profile} @ {self.school} ({self.sub_role})"


class SchoolStudent(UUIDModel):
    """Enrollment link between a student and a school (per-school wallets)."""

    school = models.ForeignKey(School, on_delete=models.CASCADE, related_name="student_links")
    student = models.ForeignKey("students.Student", on_delete=models.CASCADE, related_name="school_links")
    free_lesson_used = models.BooleanField(default=False)
    enrolled_at = models.DateTimeField(default=timezone.now)
    # Set when the link was made by the school's spreadsheet import
    # (students/services.py) rather than by the student herself: the school
    # can tell imported rows apart and knows when they came in.
    imported_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "school_students"
        constraints = [
            models.UniqueConstraint(fields=["school", "student"], name="uniq_school_student")
        ]


class SchoolClosure(UUIDModel):
    class Kind(models.TextChoices):
        FULL_DAY = "full_day", "Full day"
        PARTIAL = "partial", "Partial"

    school = models.ForeignKey(School, on_delete=models.CASCADE, related_name="closures")
    date = models.DateField()
    end_date = models.DateField(null=True, blank=True)
    type = models.CharField(max_length=20, choices=Kind.choices, default=Kind.FULL_DAY)
    from_time = models.TimeField(null=True, blank=True)
    notes = models.TextField(blank=True)
    # Opt-in, per closure: every package valid during these days gets the
    # whole closure length back as OPEN days after its expiry (a Christmas
    # break many schools consider part of the deal, a flood they do not).
    # Applied to the packages live when the closure is recorded and to the
    # ones bought later whose window covers it; undone when the closure is
    # deleted, recomputed when its dates change. Stripe-billed subscriptions
    # are left alone (the charge date would have to move too) — see
    # PACKAGE_EXTENSIONS.md and students/extensions.py.
    extends_packages = models.BooleanField(default=False)
    # Catalog packages (ids as strings) THIS closure leaves alone even when
    # it gives days back: the school unticks them in the closure form — a
    # Zoom package, whose lessons go on while the doors are shut. Preselected
    # from Package.extended_by_closures, decided closure by closure. A grant
    # with no catalog package is never in here. PACKAGE_EXTENSIONS.md §1.
    excluded_packages = models.JSONField(default=list, blank=True)
    # Courses (ids as strings) whose lessons go on during THIS closure: the
    # doors are shut and that course still runs -- the Zoom classes over
    # Christmas, a workshop. Their lessons stay bookable and can be scheduled
    # on these days; every other lesson of the school is blocked as before
    # (catalog.services.date_in_school_closure). Chosen in the closure form,
    # closure by closure (Carlo, 2026-12-13: by course, not by "online", so a
    # school decides each one); empty = the whole school is closed. It says
    # which lessons take place, not who gets days back: that is
    # `excluded_packages`, which the form only proposes from this list.
    open_courses = models.JSONField(default=list, blank=True)

    class Meta:
        db_table = "school_closures"
        constraints = [
            models.UniqueConstraint(fields=["school", "date"], name="uniq_school_closure_date")
        ]

    @property
    def last_day(self) -> date:
        """A one-day closure has no end_date: its last day is its day."""
        return self.end_date or self.date

    @staticmethod
    def proposed_exclusions(school_id, *, hidden_only: bool = False) -> list[str]:
        """The packages the closure form proposes to leave out: the school's
        own and HQ's with Package.extended_by_closures off. `hidden_only`:
        just the ones the school's form cannot show (HQ-owned), which the API
        adds to whatever list was sent so the flag is not silently lost."""
        from catalog.models import Package

        qs = Package.objects.filter(extended_by_closures=False)
        qs = qs.filter(school__isnull=True) if hidden_only else qs.filter(Q(school_id=school_id) | Q(school__isnull=True))
        return [str(pk) for pk in qs.order_by("pk").values_list("pk", flat=True)]

    def fill_excluded_packages(self) -> None:
        """A closure that gives days back and was created with no list at all
        (Django admin, a bare API POST): the proposal, as the form would have
        offered it."""
        if self.extends_packages and not self.excluded_packages:
            self.excluded_packages = self.proposed_exclusions(self.school_id)

    def __str__(self):
        span = f"{self.date} – {self.end_date}" if self.end_date else str(self.date)
        return f"{self.school.name}: {span}"


class SchoolDocumentType(UUIDTimeStampedModel):
    """School-defined required document types (migration 060)."""

    school = models.ForeignKey(School, on_delete=models.CASCADE, related_name="document_types")
    code = models.CharField(max_length=60)
    name = models.CharField(max_length=255)
    variants = ArrayField(models.CharField(max_length=120), default=list, blank=True)
    has_expiry = models.BooleanField(default=True)
    required = models.BooleanField(default=False)
    sort_order = models.IntegerField(default=0)
    active = models.BooleanField(default=True)

    class Meta:
        db_table = "school_document_types"
        constraints = [
            models.UniqueConstraint(fields=["school", "code"], name="uniq_school_doctype_code")
        ]

    def __str__(self):
        return self.name
