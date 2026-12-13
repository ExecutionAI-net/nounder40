"""Da crediti a lezioni: la traduzione che serve all'allieva.

I crediti sono la nostra contabilita'. Chi compra ragiona in lezioni: quante
ne fa e quanto le costa una. Un pacchetto "100 crediti a 95 euro" non dice
niente; "5 lezioni a 19 euro l'una" si confronta con la lezione singola in un
secondo.

La conversione e' possibile solo se i tipi di lezione coperti costano tutti
lo stesso: con corsi da 11 e da 15 crediti nello stesso pacchetto non esiste
un "numero di lezioni". In quel caso non si inventa nulla e la vetrina resta
sui crediti — e' lo stesso limite che il pannello scuola segnala quando si
marca un prezzo lezione singola.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from django.db import models, transaction


def course_cost_index(school_ids) -> dict:
    """{(school_id, lesson_type_id): {(costo, is_online), ...}} per i corsi
    attivi delle scuole indicate. Una query sola: la vetrina elenca decine di
    pacchetti e calcolarlo per pacchetto sarebbe un N+1."""
    from .models import Course

    index: dict = {}
    rows = Course.objects.filter(school_id__in=list(school_ids), active=True).values_list(
        "school_id", "lesson_type_id", "credit_cost", "is_online"
    )
    for school_id, lesson_type_id, cost, is_online in rows:
        if lesson_type_id is None or cost is None:
            continue
        index.setdefault((school_id, lesson_type_id), set()).add((Decimal(cost), is_online))
    return index


def package_lesson_cost(package, index: dict) -> Decimal | None:
    """Quanti crediti costa UNA lezione fra quelle che il pacchetto copre, o
    None se i tipi coperti costano diverso (o non ci sono corsi)."""
    allowed = [t for t in (package.allowed_lesson_types or [])]
    if not allowed:
        return None

    mode = package.mode_filter or "all"
    costs = set()
    for lesson_type_id in allowed:
        for cost, is_online in index.get((package.school_id, _as_uuid(lesson_type_id)), ()):
            if mode == "online" and not is_online:
                continue
            if mode == "in_person" and is_online:
                continue
            costs.add(cost)
    if len(costs) != 1:
        return None
    cost = costs.pop()
    return cost if cost > 0 else None


def _as_uuid(value):
    import uuid

    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError):
        return value


def _closures_covering(school_id, d) -> tuple:
    """The closures of the school that cover day `d`, each as the set of
    courses it lets go on (SchoolClosure.open_courses). Empty: an open day."""
    from schools.models import SchoolClosure

    rows = SchoolClosure.objects.filter(school_id=school_id, date__lte=d).filter(
        models.Q(end_date__isnull=True, date=d) | models.Q(end_date__isnull=False, end_date__gte=d)
    ).values_list("open_courses", flat=True)
    return tuple(frozenset(map(str, open_courses or ())) for open_courses in rows)


def _closed_for(covering, course_id) -> bool:
    """Whether a lesson of `course_id` is shut out by the closures covering
    its day. A course goes on only when EVERY closure of the day names it:
    two overlapping closures do not open what one of them closes. No course
    (a date asked about on its own, a lesson whose course is gone): closed by
    any closure."""
    return any(course_id is None or str(course_id) not in open_courses for open_courses in covering)


def date_in_school_closure(school_id, d, *, course_id=None) -> bool:
    """QA #8: `SchoolClosure` (date [, end_date] range per school) was recorded
    but never checked anywhere — a student could book, and a course's weekly
    generator would happily create, a lesson on a day the school is shut.

    We treat any closure row covering `d` (date == date, or date <= d <=
    end_date when end_date is set) as blocking the WHOLE day, including a
    `type=partial` one with a `from_time`: a per-time-slot closure would need
    the lesson's start_time here too, which none of the current call sites
    (lesson generation, has no time yet decided per-date; booking, could pass
    it) plumb through consistently. Blocking the full day is the safe
    default — worst case a school marks a slot booked when it meant only the
    morning off, which they can fix by narrowing the closure, versus silently
    letting a booking through on a day the school is actually closed.

    `course_id`: the course the lesson belongs (or will belong) to. A closure
    can name the courses that go on while the doors are shut
    (`SchoolClosure.open_courses`): for those the day is not closed. Without
    it the question is about the day itself."""
    return _closed_for(_closures_covering(school_id, d), course_id)


def lesson_in_school_closure(lesson, cache: dict | None = None) -> bool:
    """The one question every reader asks: is this lesson shut out by a
    closure? `cache`: (school_id, date) -> the closures covering that day,
    kept for one request (`prime_closure_cache` fills it for a whole page)."""
    if cache is None:
        return date_in_school_closure(lesson.school_id, lesson.date, course_id=lesson.course_id)
    key = (lesson.school_id, lesson.date)
    if key not in cache:
        cache[key] = _closures_covering(*key)
    return _closed_for(cache[key], lesson.course_id)


# Lesson feeds (student calendar, public upcoming, school and teacher
# calendars) all sort by date and start time; two lessons at the same
# minute used to come back in whatever order Postgres felt like, so "Sala"
# and "Online" swapped places between one load and the next. Ties follow the
# order the school gives its courses on the Courses page (Course.sort_order,
# drag to reorder), courses without a position last, then a stable name
# and id so the order never changes (Carlo, 2026-09-21).
LESSON_FEED_ORDER = (
    "date", "start_time",
    models.F("course__sort_order").asc(nulls_last=True), "course__name", "lesson_type__sort_order", "id",
)


def prime_closure_cache(cache: dict, lessons) -> None:
    """Fill `cache[(school_id, date)]` -- the closures covering that day, as
    `_closures_covering` returns them -- for every lesson in one query (same
    rule: a row covers `d` when date == d with no end_date, or date <= d <=
    end_date). Serializers read it per lesson through
    `lesson_in_school_closure`, which cost one query per distinct (school,
    date) pair — ~3 s on a 500-lesson page. Keys already present are kept."""
    from schools.models import SchoolClosure

    pairs = {(l.school_id, l.date) for l in lessons if l.school_id and (l.school_id, l.date) not in cache}
    if not pairs:
        return
    dates = [d for _, d in pairs]
    lo, hi = min(dates), max(dates)
    by_school: dict = {}
    rows = SchoolClosure.objects.filter(school_id__in={s for s, _ in pairs}, date__lte=hi).filter(
        models.Q(end_date__isnull=True, date__gte=lo) | models.Q(end_date__isnull=False, end_date__gte=lo)
    ).values_list("school_id", "date", "end_date", "open_courses")
    for school_id, start, end, open_courses in rows:
        by_school.setdefault(school_id, []).append((start, end, frozenset(map(str, open_courses or ()))))
    for school_id, d in pairs:
        cache[(school_id, d)] = tuple(
            open_courses for start, end, open_courses in by_school.get(school_id, ())
            if (end is None and start == d) or (end is not None and start <= d <= end)
        )


@transaction.atomic
def cascade_delete_course(course) -> dict:
    """QA #7 "ghost lessons": `Lesson.course` is `SET_NULL`, so a bare
    `Course.objects...delete()` (e.g. the generic `CourseViewSet.destroy`,
    which used to do exactly that with no override) left every Lesson it had
    generated behind — course=NULL, status still "scheduled", so still on the
    calendar, still in the teacher dashboard, still bookable, with no view
    anywhere to find and clean them up.

    Policy (deliberately not "delete everything the course generated"):
      - PAST lessons: untouched. They're the historical record attendance/
        compensation reporting reads later; course=NULL on them is fine — a
        past class doesn't need its now-deleted course to still mean anything.
      - FUTURE lessons with NO confirmed booking: hard-deleted. Nothing else
        references them, so nothing is lost, and this is what actually kills
        the ghost-lesson problem instead of just tagging it.
      - FUTURE lessons WITH a confirmed booking: the booking is refunded and
        cancelled with the same bookkeeping the class-cancel endpoints already
        use (credit/access-remaining given back, `notify_lesson_cancelled_by_school`
        email), and the Lesson is marked CANCELLED rather than deleted —
        `Booking.lesson` is `on_delete=CASCADE`, so deleting the Lesson here
        would cascade-delete the very Booking row we just finished stamping as
        refunded, destroying the refund's own audit trail. A cancelled lesson
        is not bookable (`assert_bookable` rejects non-"scheduled" lessons)
        and reads clearly in the calendar (grey, "Annullata"), same as any
        other school-side cancellation.

    Called from both the course delete endpoints (`CourseViewSet.destroy` and
    `SchoolCourseDetailView.delete`) so whichever URL a client hits behaves
    the same way. Caller is still responsible for deleting the Course row
    itself afterwards.
    """
    from datetime import date as date_cls


    from bookings.models import Booking
    from bookings.services import cancel_bookings_by_school

    from .models import Lesson

    # TCH-R4-07: remember whose calendars this touches before the rows go.
    touched_teachers = set(Lesson.objects.filter(course_id=course.id).values_list("teacher_id", flat=True))

    # Deleting the course nulls Lesson.course, which would lose the inherited
    # language on booking/credit history — stamp it onto lessons first.
    if course.language:
        Lesson.objects.filter(course_id=course.id, language="").update(language=course.language)

    today = date_cls.today()
    future_lessons = list(
        Lesson.objects.filter(course_id=course.id, date__gte=today).exclude(status=Lesson.Status.CANCELLED)
    )
    future_ids = [lsn.id for lsn in future_lessons]

    bookings = (
        list(
            Booking.objects.filter(status="confirmed", lesson_id__in=future_ids).select_related(
                "student__user", "school", "lesson__lesson_type", "lesson__teacher", "lesson__room__location",
                "lesson__course__teacher", "lesson__course__room__location",
            )
        )
        if future_ids
        else []
    )
    booked_lesson_ids = {b.lesson_id for b in bookings}

    # Refund, stamp, release the seats and email -- the one school-side
    # cancellation (a special-event ticket is never refunded, SPECIAL_EVENTS.md).
    cancel_bookings_by_school(bookings)

    cancel_ids = [lid for lid in future_ids if lid in booked_lesson_ids]
    delete_ids = [lid for lid in future_ids if lid not in booked_lesson_ids]

    if cancel_ids:
        Lesson.objects.filter(id__in=cancel_ids).update(status=Lesson.Status.CANCELLED)
    deleted_count = 0
    if delete_ids:
        deleted_count, _ = Lesson.objects.filter(id__in=delete_ids).delete()

    from .realtime import broadcast_calendar_refresh

    broadcast_calendar_refresh(course.school_id, touched_teachers)  # TCH-R4-07
    return {
        "future_lessons": len(future_ids),
        "lessons_deleted": deleted_count,
        "lessons_cancelled": len(cancel_ids),
        "bookings_refunded": len(bookings),
    }


def lessons_for(credits, cost) -> int:
    """Quante lezioni intere paga quel credito. Il resto NON si arrotonda su:
    con 15 crediti e lezioni da 20 non ci si entra, e dire "1" sarebbe una
    promessa che la prenotazione poi non mantiene.

    Chi chiama decide cosa fare dello zero, perche' vuol dire cose diverse:
    in vetrina un pacchetto che non paga nemmeno una lezione e' meglio
    descriverlo in crediti (0 → None), mentre "0 lezioni rimaste" su un
    pacchetto esaurito e' l'informazione giusta.
    """
    return int(Decimal(credits) // Decimal(cost))


def translated_names(obj):
    """The four name_* columns of a catalog row (lesson type, package,
    subscription) as one object, resolved on the client in the viewer's
    language by lib/localized-name.ts; None when there is no row."""
    if obj is None:
        return None
    return {"name_en": obj.name_en, "name_it": obj.name_it, "name_fr": obj.name_fr, "name_es": obj.name_es}


def student_package_lessons(student_package, index: dict):
    """(per-lesson cost, lessons total, lessons remaining) of a bought
    package, or (None, None, None) when it cannot be told in lessons: no
    catalog row (manual credits), unlimited, no single per-lesson cost
    (mixed types), or too small to pay even one lesson — a "0 of 0 lessons"
    card says less than its credits do. Zero REMAINING is kept: "0 lessons
    left" on a used-up package is the right information. The one rule for
    the student's Packages page and wallet, the school's usage modal and
    Reports → Packages; `index` is course_cost_index([school_id])."""
    catalog = student_package.package if student_package.package_id else None
    cost = None if catalog is None or catalog.is_unlimited else package_lesson_cost(catalog, index)
    total = lessons_for(student_package.credits_total, cost) if cost is not None else 0
    if total == 0:
        return None, None, None
    return cost, total, lessons_for(student_package.credits_remaining, cost)


class CreditCostError(ValueError):
    """Raised by `_credit_cost_decimal` for a value that was actually
    provided but isn't a valid credit cost — the caller turns this into a
    400, distinct from the silent-default path."""


def credit_cost_decimal(value, default: str = "1") -> Decimal:
    """`Course.credit_cost` is a DecimalField(decimal_places=1) with
    half-credit steps (QA H-1: `int(...)` here used to silently truncate
    1.5 -> 1, invisible until students were charged the wrong amount per
    lesson). `str(value)` first — not `Decimal(value)` directly — because
    request.data hands us a JSON float (e.g. 1.5) and going through the repr
    avoids binary-float surprises for values that aren't exact halves.

    None/"" (the field genuinely wasn't provided) still falls back to
    `default`, mirroring the `... or 1` the two call sites used before. But
    QA R2-H9 found that an EXPLICITLY provided bad value was silently
    accepted instead of rejected: 0 (falsy, same as "not provided") was
    silently replaced by the default -- masking a school's actual input as
    if credit_cost=1 had been intended; a negative value was stored as-is,
    and booking a lesson with it then ADDED credits instead of deducting
    them; a non-half-step value like 1.25 wasn't rejected either, just
    silently rounded to 1.3 by the DB column's decimal_places=1 on save.
    Now only a genuinely absent value defaults; anything explicitly sent
    must be a positive, half-credit-step number or this raises
    CreditCostError for the caller to turn into a 400.

    X-R3-03: this used to live in `catalog/course_views.py`, so it guarded the
    wizard and the full-edit paths only. The plain `CourseSerializer`
    (`fields="__all__"`) behind `PATCH /api/school/courses/{id}/` -- which is
    what the course-edit page actually calls -- had no validation at all and
    happily stored -1, 0 and -0.5. It lives here now, and both go through it:
    one rule, one place."""
    if value is None or value == "":
        return Decimal(default)
    try:
        cost = Decimal(str(value))
    except InvalidOperation:
        raise CreditCostError("credit_cost must be a number")
    if cost <= 0:
        raise CreditCostError("credit_cost must be greater than zero")
    if cost % Decimal("0.5") != 0:
        raise CreditCostError("credit_cost must be in half-credit steps (e.g. 1, 1.5, 2)")
    return cost
