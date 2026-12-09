from datetime import timedelta

from django.conf import settings
from django.db import models

from core.models import UUIDTimeStampedModel


class LessonType(UUIDTimeStampedModel):
    """HQ Metodo catalog — the only lesson types schools may use."""

    code = models.CharField(max_length=60, unique=True)
    name_it = models.CharField(max_length=255, blank=True)
    name_en = models.CharField(max_length=255, blank=True)
    name_fr = models.CharField(max_length=255, blank=True)
    name_es = models.CharField(max_length=255, blank=True)
    level = models.CharField(max_length=60, blank=True)
    description_it = models.TextField(blank=True)
    description_en = models.TextField(blank=True)
    description_fr = models.TextField(blank=True)
    description_es = models.TextField(blank=True)
    image_url = models.TextField(blank=True)
    image_url_it = models.TextField(blank=True)
    image_url_en = models.TextField(blank=True)
    image_url_fr = models.TextField(blank=True)
    image_url_es = models.TextField(blank=True)
    video_url_it = models.TextField(blank=True)
    video_url_en = models.TextField(blank=True)
    video_url_fr = models.TextField(blank=True)
    video_url_es = models.TextField(blank=True)
    sort_order = models.IntegerField(null=True, blank=True)
    active = models.BooleanField(default=True)

    class Meta:
        db_table = "lesson_types"
        ordering = ["sort_order", "code"]

    def __str__(self):
        return self.name_en or self.code

    def localized_name(self, locale: str = "en") -> str:
        """The student-facing name in her language, English then the code as
        fallbacks (same ladder as bookings/services for the lesson emails)."""
        return getattr(self, f"name_{locale}", "") or self.name_en or self.code


class Course(UUIDTimeStampedModel):
    school = models.ForeignKey("schools.School", on_delete=models.CASCADE, related_name="courses")
    lesson_type = models.ForeignKey(LessonType, on_delete=models.SET_NULL, null=True, blank=True, related_name="courses")
    teacher = models.ForeignKey("teachers.Teacher", on_delete=models.SET_NULL, null=True, blank=True, related_name="courses")
    room = models.ForeignKey("schools.SchoolRoom", on_delete=models.SET_NULL, null=True, blank=True, related_name="courses")
    # Default per gli orari: ogni orario/lezione puo' scegliere "come il corso"
    compensation_plan = models.ForeignKey(
        "teachers.CompensationPlan", on_delete=models.SET_NULL, null=True, blank=True, related_name="courses"
    )

    name = models.CharField(max_length=255, blank=True)
    description = models.TextField(blank=True)
    frequency = models.CharField(max_length=20, default="weekly")
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    start_time = models.TimeField(null=True, blank=True)
    duration_minutes = models.IntegerField(default=60)
    max_capacity = models.IntegerField(default=10)
    reserve_spots = models.IntegerField(default=0)
    credit_cost = models.DecimalField(max_digits=5, decimal_places=1, default=1)  # half-credit steps allowed
    color = models.CharField(max_length=20, default="#6B1F3A")
    vip_booking_hours_before = models.IntegerField(default=0)
    min_booking_notice_hours = models.IntegerField(default=2)
    waitlist_enabled = models.BooleanField(default=False)
    is_online = models.BooleanField(default=False)
    # Instruction language of the course (Supabase migration 025) — serializers
    # and the student lessons ?language= filter depend on it.
    language = models.CharField(max_length=8, default="it")
    online_link = models.TextField(blank=True)
    # `notes` is PUBLIC: the booking page prints it under the card ("bring
    # pointe shoes"). Anything the students must not read goes in
    # `internal_notes`, which no public serializer ever exposes (Carlo,
    # 14/09/2026 -- the course form used to promise "internal, not visible
    # to students" for `notes` while the booking page showed it).
    notes = models.TextField(blank=True)
    internal_notes = models.TextField(blank=True, default="")
    # School-written extra info injected into booking-confirmed / reminder
    # emails ({{school_info}} / {{school_info_block}}); lessons inherit it
    # unless they set their own email_info.
    email_info = models.TextField(blank=True, default="")
    image_url = models.TextField(blank=True)
    sort_order = models.IntegerField(null=True, blank=True)
    active = models.BooleanField(default=True)

    # ---- Special events (SPECIAL_EVENTS.md) --------------------------------
    # A workshop / masterclass the school titles itself, outside the HQ
    # lesson-type catalog (lesson_type stays NULL): one date, one Lesson,
    # published to students only once HQ approved it. Free (credit_cost 0,
    # booked without any package) or paid (credit_cost 1, payable only with
    # its own single-ticket Package, see Package.event). Everything else --
    # booking, attendance, cancellation, compensation, reports, emails -- is
    # the ordinary lesson machinery.
    class EventStatus(models.TextChoices):
        DRAFT = "draft", "Draft"
        PENDING = "pending", "Pending HQ approval"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
        SUSPENDED = "suspended", "Suspended by HQ"
        CANCELLED = "cancelled", "Cancelled by the school"

    is_special_event = models.BooleanField(default=False)
    # Blank on ordinary courses; the workflow state on special events.
    event_status = models.CharField(max_length=20, choices=EventStatus.choices, blank=True, default="")
    event_submitted_at = models.DateTimeField(null=True, blank=True)
    event_reviewed_at = models.DateTimeField(null=True, blank=True)
    event_reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    # HQ's note on the last decision (reject / suspend), shown to the school.
    event_review_note = models.TextField(blank=True, default="")
    # Student-visible edit after approval: the event stays live, HQ sees it
    # in its "Modified" list until it marks it reviewed (clears this).
    event_changed_at = models.DateTimeField(null=True, blank=True)
    # Like LessonType.video_url_*: a YouTube/Vimeo link the booking page
    # shows as the event's preview (single language: the school's).
    video_url = models.TextField(blank=True, default="")
    # The tail of the event's shareable link (/student/book?event=<slug>):
    # the school picks it, unique across the whole network like School.slug
    # so the link never has to name the school. An ordinary course keeps it
    # NULL. Editing it is not a student-visible change (no HQ flag), but it
    # breaks the links already handed out -- the form says so.
    slug = models.SlugField(max_length=255, unique=True, null=True, blank=True)

    class Meta:
        db_table = "courses"
        ordering = ["sort_order", "created_at"]

    def __str__(self):
        return self.name or f"Course {self.id}"

    def save(self, *args, **kwargs):
        # Every course has a position (Carlo, 2026-09-21): the Courses page
        # wrote sort_order only on drag-to-reorder, so a course created after
        # the last drag had none and the calendar tie-break (see
        # catalog.services.LESSON_FEED_ORDER) had to invent a rule for it.
        # A new course goes last at its school; an explicit value is kept.
        # Two concurrent inserts may share a number -- harmless, the feeds
        # break that tie by name and id, and the next drag renumbers.
        if self._state.adding and self.sort_order is None and self.school_id:
            top = Course.objects.filter(school_id=self.school_id).aggregate(m=models.Max("sort_order"))["m"]
            self.sort_order = (top or 0) + 1
        super().save(*args, **kwargs)


class Lesson(UUIDTimeStampedModel):
    class Status(models.TextChoices):
        SCHEDULED = "scheduled", "Scheduled"
        CANCELLED = "cancelled", "Cancelled"
        COMPLETED = "completed", "Completed"

    course = models.ForeignKey(Course, on_delete=models.SET_NULL, null=True, blank=True, related_name="lessons")
    school = models.ForeignKey("schools.School", on_delete=models.CASCADE, related_name="lessons")
    teacher = models.ForeignKey("teachers.Teacher", on_delete=models.SET_NULL, null=True, blank=True, related_name="lessons")
    # Explicitly nobody (Carlo, 2026-10-31): the class did not run but the room
    # is still paid, so no fee is due and the course's teacher must not step in
    # where a null teacher otherwise means "the course's" (emails, iCal, the
    # Lessons page filter). Always False while `teacher` is set.
    no_teacher = models.BooleanField(default=False)
    room = models.ForeignKey("schools.SchoolRoom", on_delete=models.SET_NULL, null=True, blank=True, related_name="lessons")
    lesson_type = models.ForeignKey(LessonType, on_delete=models.SET_NULL, null=True, blank=True, related_name="lessons")
    compensation_plan = models.ForeignKey(
        "teachers.CompensationPlan", on_delete=models.SET_NULL, null=True, blank=True, related_name="lessons"
    )

    date = models.DateField()
    start_time = models.TimeField()
    end_time = models.TimeField()
    max_capacity = models.IntegerField(default=10)
    current_bookings = models.IntegerField(default=0)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.SCHEDULED)
    color = models.CharField(max_length=20, blank=True)
    is_online = models.BooleanField(default=False)
    online_link = models.TextField(blank=True)
    notes = models.TextField(blank=True)  # public, see Course.notes
    # Staff-only notes for THIS lesson (school + teacher, attendance page).
    # Shown next to the course's own internal_notes, never merged and never
    # sent to students.
    internal_notes = models.TextField(blank=True, default="")
    # Per-lesson email info override — empty = inherit course.email_info
    email_info = models.TextField(blank=True, default="")
    # Per-lesson instruction language override — empty = inherit course.language
    language = models.CharField(max_length=8, blank=True, default="")
    # What this lesson is paid at, frozen (Carlo, 2026-12-09): the room's cost
    # and the compensation plan's terms as they were when the lesson was
    # held, so that a room or a plan edited later moves the lessons still
    # ahead and never the accounts already made. Written by
    # catalog/lesson_terms.py only (never through the API), NULL until the
    # first change that would have moved it -- see that module.
    terms_snapshot = models.JSONField(null=True, blank=True, editable=False)
    terms_frozen_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        db_table = "lessons"
        indexes = [models.Index(fields=["school", "date"])]

    def __str__(self):
        return f"Lesson {self.date} {self.start_time}"


class ConcurrentLessonGroup(UUIDTimeStampedModel):
    """A set of concurrent lessons the school pinned as one hour of work
    (Carlo, 2026-10-31): the class in the room and its Zoom stream, same day,
    same start time, same teacher. Membership is implicit -- every lesson of
    the school matching the three fields -- so a twin added or cancelled
    later follows. While pinned, Reports › Lessons shows the set as one
    yellow row whatever the "merge concurrent lessons" switch says, and the
    teacher's compensation (teachers/services.compensation_rows) pays the
    lead lesson's plan once on everyone present across the set instead of a
    fee per lesson -- on the teacher's Compensation page and the school's.
    Unpin = delete the row. `key` is the string the report writes on its
    rows as `concurrent_key`."""

    school = models.ForeignKey("schools.School", on_delete=models.CASCADE, related_name="concurrent_groups")
    teacher = models.ForeignKey("teachers.Teacher", on_delete=models.CASCADE, related_name="concurrent_groups")
    date = models.DateField()
    start_time = models.TimeField()
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        db_table = "concurrent_lesson_groups"
        constraints = [
            models.UniqueConstraint(fields=["school", "teacher", "date", "start_time"], name="uniq_concurrent_group"),
        ]

    @staticmethod
    def key_for(day, start_time, teacher_id) -> str:
        return f"{day.isoformat()}|{start_time.isoformat()}|{teacher_id}"

    @property
    def key(self) -> str:
        return self.key_for(self.date, self.start_time, self.teacher_id)

    def __str__(self):
        return f"Concurrent group {self.key}"


class Package(UUIDTimeStampedModel):
    # null = HQ-owned platform-wide package (spec 6.9-adjacent: HQ manages its
    # own catalog separately from each school's packages, which always set this).
    school = models.ForeignKey(
        "schools.School", on_delete=models.CASCADE, null=True, blank=True, related_name="packages"
    )
    name_it = models.CharField(max_length=255, blank=True)
    name_en = models.CharField(max_length=255, blank=True)
    name_fr = models.CharField(max_length=255, blank=True)
    name_es = models.CharField(max_length=255, blank=True)
    description_it = models.TextField(blank=True)
    description_en = models.TextField(blank=True)
    description_fr = models.TextField(blank=True)
    description_es = models.TextField(blank=True)
    credits = models.DecimalField(max_digits=6, decimal_places=1, default=10)  # half-credit steps allowed
    # Validity period: `validity_days` holds N units of `validity_unit`
    # (column name is historical — with unit "months" it holds N months).
    # Months are calendar-aware: bought Sep 15 with 3 months → valid through
    # Dec 14 (see validity_delta), because months are 28-31 days long.
    validity_days = models.IntegerField(default=90)

    class ValidityUnit(models.TextChoices):
        DAYS = "days", "Days"
        MONTHS = "months", "Months"

    validity_unit = models.CharField(max_length=10, choices=ValidityUnit.choices, default=ValidityUnit.DAYS)
    price = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    # Legacy single-value restriction ("all" or one lesson-type id). Superseded
    # by allowed_lesson_types; kept until the old clients stop writing it.
    lesson_type_restriction = models.CharField(max_length=60, default="all")
    # Single-engine consolidation (PACKAGE_TO_SUBSCRIPTION.md): a package —
    # recurring ones are displayed as "subscriptions" — restricts bookings on
    # two dimensions plus an optional weekly cap.
    # Lesson-type ids this package may book; empty list = all types.
    allowed_lesson_types = models.JSONField(default=list, blank=True)

    class ModeFilter(models.TextChoices):
        ALL = "all", "All"
        ONLINE = "online", "Online only"
        IN_PERSON = "in_person", "In person only"

    mode_filter = models.CharField(max_length=10, choices=ModeFilter.choices, default=ModeFilter.ALL)
    # Display-only: storefront shows "Unlimited" instead of the credit number
    # (the real limit stays the expiry date + weekly cap).
    is_unlimited = models.BooleanField(default=False)
    # Max bookings per calendar week (Mon-Sun, by lesson date); null = no cap.
    weekly_booking_cap = models.IntegerField(null=True, blank=True)
    stripe_product_id = models.CharField(max_length=255, blank=True)
    stripe_price_id = models.CharField(max_length=255, blank=True)
    color = models.CharField(max_length=20, default="#6B1F3A")
    is_popular = models.BooleanField(default=False)
    is_vip = models.BooleanField(default=False)
    is_recurring = models.BooleanField(default=False)
    # "Questo pacchetto e' il prezzo della lezione singola per i tipi che
    # copre" (DROP_IN_BOOKING.md §4). Non e' un secondo motore: resta un
    # pacchetto normale, comprato da un checkout che porta con se' la lezione
    # scelta. Escluso con is_recurring: un drop-in ricorrente non ha senso.
    is_drop_in = models.BooleanField(default=False)
    # The single ticket of a paid special event (Course.is_special_event):
    # a drop-in package worth exactly that event -- 1 credit, the school's
    # price -- and the ONLY way to pay for it. Never in the storefront (drop-
    # ins are not), never usable on any other lesson, no other package or
    # subscription ever covers the event (bookings.services). Created and
    # kept in sync by catalog/events.py; the school edits the price on the
    # event, never here.
    event = models.OneToOneField(
        Course, on_delete=models.CASCADE, null=True, blank=True, related_name="event_package"
    )
    recurring_interval = models.CharField(max_length=20, blank=True)
    credits_rollover = models.BooleanField(default=False)
    # What the closure form proposes: off, the package comes unticked when
    # the school records a closure that gives its days back -- a Zoom /
    # online one, whose lessons do not stop when the doors close. The
    # decision itself is per closure (SchoolClosure.excluded_packages,
    # PACKAGE_EXTENSIONS.md §1); manual extensions ignore both.
    extended_by_closures = models.BooleanField(default=True)
    language = models.CharField(max_length=8, default="it")
    image_url = models.TextField(blank=True)
    # Ordine scelto dalla scuola (o da HQ per i propri): decide come li vede
    # l'allieva in vetrina, non solo l'elenco di gestione. Null in fondo, poi
    # il prezzo, cosi' i pacchetti mai riordinati restano dov'erano.
    sort_order = models.IntegerField(null=True, blank=True)
    active = models.BooleanField(default=True)

    class Meta:
        db_table = "packages"
        ordering = [models.F("sort_order").asc(nulls_last=True), "price"]

    def __str__(self):
        return self.name_en or self.name_it or f"Package {self.id}"

    def localized_name(self, locale: str = "en") -> str:
        return (
            getattr(self, f"name_{locale}", "") or self.name_en or self.name_it or self.name_fr or self.name_es or ""
        )

    def validity_delta(self):
        """Calendar-aware validity: N real months (Sep 15 + 3 → Dec 15, so the
        last covered day is Dec 14) or N exact days."""
        from dateutil.relativedelta import relativedelta

        if self.validity_unit == self.ValidityUnit.MONTHS:
            return relativedelta(months=self.validity_days)
        return timedelta(days=self.validity_days)


class SubscriptionCatalog(UUIDTimeStampedModel):
    class PeriodUnit(models.TextChoices):
        DAYS = "days", "Days"
        WEEKS = "weeks", "Weeks"
        MONTHS = "months", "Months"
        YEARS = "years", "Years"

    school = models.ForeignKey("schools.School", on_delete=models.CASCADE, related_name="subscriptions")
    name_it = models.CharField(max_length=255, blank=True)
    name_en = models.CharField(max_length=255, blank=True)
    name_fr = models.CharField(max_length=255, blank=True)
    name_es = models.CharField(max_length=255, blank=True)
    description_it = models.TextField(blank=True)
    description_en = models.TextField(blank=True)
    period_value = models.IntegerField(default=1)
    period_unit = models.CharField(max_length=10, choices=PeriodUnit.choices, default=PeriodUnit.MONTHS)
    access_count = models.IntegerField(null=True, blank=True)  # null = unlimited
    lesson_type_restriction = models.CharField(max_length=60, default="all")
    price = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    auto_renewal = models.BooleanField(default=True)
    is_vip = models.BooleanField(default=False)
    is_popular = models.BooleanField(default=False)
    priority_booking_hours = models.IntegerField(default=0)
    freeze_days_allowed = models.IntegerField(default=0)
    stripe_product_id = models.CharField(max_length=255, blank=True)
    stripe_price_id = models.CharField(max_length=255, blank=True)
    color = models.CharField(max_length=20, default="#6B1F3A")
    language = models.CharField(max_length=8, default="it")
    image_url = models.TextField(blank=True)
    active = models.BooleanField(default=True)

    class Meta:
        db_table = "subscriptions_catalog"

    def __str__(self):
        return self.name_en or self.name_it or f"Subscription {self.id}"


class AttendanceStatus(UUIDTimeStampedModel):
    """School-defined attendance outcomes (migration 039)."""

    school = models.ForeignKey("schools.School", on_delete=models.CASCADE, related_name="attendance_statuses")
    name = models.CharField(max_length=120)
    color = models.CharField(max_length=20, blank=True)
    burns_credit = models.BooleanField(default=False)
    is_default = models.BooleanField(default=False)
    sort_order = models.IntegerField(default=0)

    class Meta:
        db_table = "attendance_statuses"
        ordering = ["sort_order"]
        constraints = [
            # SCH-R2-23: a school could otherwise create two statuses named
            # "Present" with nothing to tell them apart. Same idiom as
            # commerce.DiscountCode's (school, code) constraint.
            models.UniqueConstraint(fields=["school", "name"], name="uniq_school_attendance_status_name"),
        ]

    def __str__(self):
        return self.name
