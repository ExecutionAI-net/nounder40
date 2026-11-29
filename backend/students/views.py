from django.db.models import Q
from decimal import Decimal

from rest_framework import generics, status
from rest_framework.exceptions import PermissionDenied
from rest_framework.pagination import LimitOffsetPagination
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.params import parse_date, parse_uuid, parse_uuid_list
from core.viewsets import CourseCostContextMixin, is_hq

from .models import Student, StudentDocument, StudentPackage, StudentSubscription
from .serializers import (
    StudentDocumentSerializer,
    StudentPackageSerializer,
    StudentSelfSerializer,
    StudentSubscriptionSerializer,
)


def get_student_or_404(request):
    student = Student.objects.filter(user=request.user).first()
    return student


class StudentRequiredMixin:
    permission_classes = [IsAuthenticated]

    def get_student(self):
        student = get_student_or_404(self.request)
        if student is None:
            from rest_framework.exceptions import PermissionDenied

            raise PermissionDenied("No student profile for this account.")
        return student


def _send_account_deleted_email(student, deleted_by_school=None) -> None:
    """Goodbye email, queued before the user row disappears: the values are
    captured now, the task runs after commit with plain strings.

    R2-M20c: `account_deleted` says "we are sorry you decided to delete your
    account" — false when it is the SCHOOL that deleted the profile
    (school_views.SchoolStudentDeleteView). Passing the school switches to
    `account_deleted_by_school`, which says who did it and where to ask.
    """
    from django.conf import settings
    from django.db import transaction

    from notifications.tasks import send_transactional_email_task

    to_email = student.user.email
    to_name = student.name
    locale = student.language_preference or "en"
    first_name = student.first_name or student.name.split(" ")[0]
    school_name = getattr(deleted_by_school, "name", "") or ""
    key = "account_deleted_by_school" if deleted_by_school is not None else "account_deleted"
    context = {
        "student_name": to_name, "student_first_name": first_name,
        "platform_name": "No Under 40", "school_name": school_name,
        "register_url": f"{settings.FRONTEND_URL}/{locale}/register",
    }
    transaction.on_commit(lambda: send_transactional_email_task.delay(
        to_email=to_email, to_name=to_name, key=key, context=context, locale=locale,
    ))


class StudentProfileView(StudentRequiredMixin, APIView):
    def get(self, request):
        return Response(StudentSelfSerializer(self.get_student()).data)

    def patch(self, request):
        serializer = StudentSelfSerializer(self.get_student(), data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    def delete(self, request):
        """The student deletes her own account: the user row goes, and with
        it profile, bookings, packages, documents (FK cascade). Transactions
        keep their money trail with student=NULL."""
        student = self.get_student()
        _send_account_deleted_email(student)
        request.user.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class StudentSchoolView(StudentRequiredMixin, APIView):
    """GET/POST /api/student/school/ — the student's currently selected home
    school (Student.school). Enrolls the student (SchoolStudent link) on set,
    matching the old "choose your school" first-time flow."""

    def get(self, request):
        student = self.get_student()
        if student.school_id is None:
            return Response({"school": None})
        from schools.serializers import PublicSchoolSerializer

        return Response({"school": PublicSchoolSerializer(student.school).data})

    def post(self, request):
        from schools.models import SchoolStudent
        from schools.serializers import PublicSchoolSerializer

        # SCH-R3-02: `pk=<slug>` is not a 404, it is an unhandled
        # ValidationError deep in the ORM -- a 500 on an authenticated
        # endpoint. And the caller is not doing anything wrong: the product
        # itself advertises the slug form of the shareable link
        # (`/student/book?school=<slug>`, see the comment on student/book's
        # page.tsx), and the register page forwards whatever that link
        # carried. The link resolves either way now.
        school = _active_school_by_id_or_slug(request.data.get("school_id"))
        if school is None:
            return Response({"error": "school_not_found"}, status=status.HTTP_404_NOT_FOUND)
        student = self.get_student()
        student.school = school
        student.save(update_fields=["school"])
        SchoolStudent.objects.get_or_create(school=school, student=student)
        return Response({"school": PublicSchoolSerializer(school).data})


def _active_school_by_id_or_slug(identifier):
    """An active School addressed by UUID or by slug, or None.

    The slug is the human-shareable half of `/student/book?school=…` and the
    only form a school can sensibly paste into a chat, so both must work
    wherever that link is honoured.
    """
    import uuid as _uuid

    from schools.models import School

    value = identifier if isinstance(identifier, str) else str(identifier or "")
    value = value.strip()
    if not value:
        return None
    schools = School.objects.filter(active=True)
    try:
        return schools.filter(pk=_uuid.UUID(value)).first()
    except (ValueError, AttributeError, TypeError):
        return schools.filter(slug=value).first()


class StudentPackagesView(CourseCostContextMixin, StudentRequiredMixin, generics.ListAPIView):
    serializer_class = StudentPackageSerializer

    def get_queryset(self):
        qs = (
            StudentPackage.objects.filter(student=self.get_student())
            .select_related("package", "school")
            .order_by("-purchased_at")
        )
        school = parse_uuid(self.request.query_params.get("school"), "school")
        if school:
            qs = qs.filter(school_id=school)
        return qs




class StudentSubscriptionsView(StudentRequiredMixin, generics.ListAPIView):
    serializer_class = StudentSubscriptionSerializer

    def get_queryset(self):
        qs = StudentSubscription.objects.filter(student=self.get_student()).order_by("-started_at")
        school = parse_uuid(self.request.query_params.get("school"), "school")
        if school:
            qs = qs.filter(school_id=school)
        return qs


class StudentCreditsView(StudentRequiredMixin, APIView):
    """Saldo per scuola: crediti e, soprattutto, LEZIONI.

    Il conto in lezioni si fa pacchetto per pacchetto e poi si somma — non
    convertendo il totale dei crediti: un credito non si spalma su due
    pacchetti (la prenotazione scala da uno solo), quindi 20 crediti a 20
    piu' 150 a 15 sono 1 + 10 = 11 lezioni, mentre 170 diviso "quanto" non
    vorrebbe dire niente. Stessa aritmetica di "I Miei Pacchetti", calcolata
    qui una volta sola cosi' badge, dashboard e pagina non possono divergere.

    `credits_without_lessons` sono i crediti che restano fuori dal conto
    (pacchetti illimitati, o che coprono tipi di lezione a costi diversi):
    si dichiarano invece di gonfiare un totale che sarebbe falso.
    """

    def get(self, request):
        from catalog.services import course_cost_index, student_package_lessons

        student = self.get_student()
        packages = list(
            StudentPackage.objects.filter(student=student, status="active")
            # A special-event ticket (Package.event) is not spendable credit
            .exclude(package__event__isnull=False)
            .select_related("package", "school")
            .order_by("school__name")
        )
        index = course_cost_index({p.school_id for p in packages if p.school_id})

        per_school: dict = {}
        for sp in packages:
            row = per_school.setdefault(sp.school_id, {
                "school_id": str(sp.school_id), "school_name": sp.school.name if sp.school_id else "",
                "credits": Decimal("0"), "lessons": 0,
                "credits_without_lessons": Decimal("0"), "has_lessons": False,
            })
            row["credits"] += sp.credits_remaining
            # The one rule (also the school's): None = not expressible in lessons
            _cost, _total, lessons_left = student_package_lessons(sp, index)
            if lessons_left is None:
                row["credits_without_lessons"] += sp.credits_remaining
            else:
                row["lessons"] += lessons_left
                row["has_lessons"] = True

        return Response([
            {
                "school_id": r["school_id"], "school_name": r["school_name"],
                "credits": r["credits"],
                # null, non 0: "zero lezioni" e "non traducibile in lezioni"
                # sono cose diverse e il client deve poterle distinguere.
                "lessons": r["lessons"] if r["has_lessons"] else None,
                "credits_without_lessons": r["credits_without_lessons"],
            }
            for r in per_school.values()
        ])


class StudentCreditHistoryView(StudentRequiredMixin, APIView):
    """GET /api/student/credit-history/ — per-lesson credit transaction log
    (deducted/refund/no_show) plus package purchases, newest first. Powers
    the My Packages page's per-package usage history and Credits History tab.
    Cancelled-outside-policy burns are folded into type='no_show' (both mean
    "credit lost"), matching the old frontend's icon logic, which only ever
    distinguished refund/no_show/anything-else."""

    def get(self, request):
        from bookings.models import Booking

        student = self.get_student()
        lang = student.language_preference or "en"
        bookings = (
            Booking.objects.filter(student=student, credits_deducted__gt=0)
            .select_related(
                "lesson", "lesson__course", "lesson__lesson_type", "school",
                "lesson__room", "lesson__room__location", "student_package__package",
            )
            .order_by("-booked_at")
        )
        entries = []
        for b in bookings:
            lesson = b.lesson
            course_name = (lesson.course.name.strip() if lesson.course_id and lesson.course.name else "") if lesson else ""
            lt = lesson.lesson_type if lesson else None
            lesson_name = course_name or (lt and (lt.name_en or lt.name_it or lt.code)) or "Lesson"

            if b.status == Booking.Status.NO_SHOW:
                tx_type, credits = "no_show", -b.credits_deducted
            elif b.status == Booking.Status.CANCELLED:
                tx_type = "refund" if b.credit_refunded else "no_show"
                # Rimborso = effetto NETTO zero (scalato e restituito): così i
                # conti tornano a colpo d'occhio (per Carlo: -3 e 0 → saldo 7)
                credits = 0 if b.credit_refunded else -b.credits_deducted
            else:
                tx_type, credits = "deducted", -b.credits_deducted

            room = lesson.room if lesson and lesson.room_id else None
            entries.append({
                "id": str(b.id),
                "date": (b.cancelled_at or b.booked_at).isoformat(),
                "lesson_date": lesson.date.isoformat() if lesson else None,
                # Dettagli lezione per la card in stile "Le mie lezioni"
                "lesson_start_time": lesson.start_time.isoformat() if lesson and lesson.start_time else None,
                "lesson_end_time": lesson.end_time.isoformat() if lesson and lesson.end_time else None,
                "room_name": room.name if room else None,
                "location_name": room.location.name if room and room.location_id else None,
                "is_online": bool(lesson.is_online) if lesson else False,
                # Effective instruction language: lesson override, else course
                "lesson_language": (lesson.language or (lesson.course.language if lesson.course_id else "")) if lesson else None,
                "lesson_name": lesson_name,
                "school_name": b.school.name,
                "school_id": str(b.school_id),
                "package_name": b.student_package.package.localized_name(lang) if b.student_package_id and b.student_package.package_id else None,
                "student_package_id": str(b.student_package_id) if b.student_package_id else None,
                "credits": credits,
                "type": tx_type,
                "status": b.status,
            })

        purchases = (
            StudentPackage.objects.filter(student=student)
            .select_related("package", "school")
            .order_by("-purchased_at")
        )
        for p in purchases:
            if p.status == StudentPackage.Status.DELETED and p.deleted_at is not None:
                # Taken out of her wallet by the school: what was still in it
                entries.append({
                    "id": f"deleted-{p.id}",
                    "date": p.deleted_at.isoformat(),
                    "lesson_date": None,
                    "lesson_name": "",
                    "school_id": str(p.school_id),
                    "school_name": p.school.name,
                    "package_name": p.package.localized_name(lang) if p.package_id else None,
                    "student_package_id": str(p.id),
                    "credits": -p.credits_remaining,
                    "type": "package_deleted",
                    "status": p.status,
                })
        for p in purchases:
            entries.append({
                "id": f"purchase-{p.id}",
                "date": p.purchased_at.isoformat(),
                "lesson_date": None,
                "lesson_name": p.package.localized_name(lang) if p.package_id else "Package",
                "school_name": p.school.name,
                "school_id": str(p.school_id),
                "package_name": p.package.localized_name(lang) if p.package_id else None,
                "student_package_id": str(p.id),
                "credits": p.credits_total,
                "type": "purchase",
                "status": p.status,
            })

        # The school's deductions and their reversals (ManualCreditGrant, see
        # students/credit_movements.py): the student sees the movement and its
        # credits, never the school's note.
        from students.models import ManualCreditGrant

        for m in (
            ManualCreditGrant.objects.filter(student=student)
            .exclude(kind=ManualCreditGrant.Kind.GRANT)
            .select_related("school", "package__package")
        ):
            deduction = m.kind == ManualCreditGrant.Kind.DEDUCTION
            entries.append({
                "id": f"movement-{m.id}",
                "date": m.created_at.isoformat(),
                "lesson_date": None,
                "lesson_name": "",
                "school_id": str(m.school_id),
                "school_name": m.school.name,
                "package_name": m.package.package.localized_name(lang) if m.package_id and m.package.package_id else None,
                "student_package_id": str(m.package_id) if m.package_id else None,
                "credits": -m.amount if deduction else m.amount,
                "type": "school_deduction" if deduction else "school_deduction_reversed",
                "status": m.kind,
            })

        # The school moving a package's expiry (students/extensions.py): a
        # closure giving its days back, or a hand-made extension. No credits
        # move — the row says the days and the expiry it led to. Revoked rows
        # (the closure was deleted) are gone for her too.
        from students.models import StudentPackageExtension

        by_id = {p.id: p for p in purchases}
        for e in StudentPackageExtension.objects.filter(student_package_id__in=by_id, revoked_at__isnull=True):
            sp = by_id[e.student_package_id]
            entries.append({
                "id": f"extension-{e.id}",
                "date": e.created_at.isoformat(),
                "lesson_date": None,
                "lesson_name": "",
                "school_id": str(sp.school_id),
                "school_name": sp.school.name,
                "package_name": sp.package.localized_name(lang) if sp.package_id else None,
                "student_package_id": str(e.student_package_id),
                "credits": 0,
                "type": "school_extension",
                "status": e.kind,
                "days": e.days,
                "expires_after": e.expires_after.isoformat(),
                "period_start": e.period_start.isoformat() if e.period_start else None,
                "period_end": e.period_end.isoformat() if e.period_end else None,
            })

        entries.sort(key=lambda e: e["date"], reverse=True)
        return Response(entries)


class StudentDocumentsView(StudentRequiredMixin, generics.ListCreateAPIView):
    serializer_class = StudentDocumentSerializer

    def get_queryset(self):
        return StudentDocument.objects.filter(student=self.get_student()).order_by("-uploaded_at")

    def create(self, request, *args, **kwargs):
        # Inject student BEFORE validation (not in perform_create, which runs
        # after is_valid()) — otherwise the serializer's required `student`
        # field rejects the request before we ever get a chance to set it.
        data = request.data.copy()
        data["student"] = self.get_student().id
        serializer = self.get_serializer(data=data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class StudentSchoolPackagesView(APIView):
    """GET /api/student/school-packages/?school_id= — public package catalog
    for the /student/buy page. No school_id: all schools' active packages
    (anonymous cross-network browsing). With school_id: just that school's.

    I prezzi lezione singola restano fuori dalla vetrina: si comprano dal
    calendario, sulla lezione che l'allieva sta guardando, dove il prezzo ha
    un senso e la prenotazione parte da sola. In mezzo ai pacchetti da dieci
    o venti lezioni sarebbero comunque il prodotto col peggior prezzo per
    credito, per costruzione. Restano comprabili per id: il checkout del
    drop-in passa di li' (DROP_IN_BOOKING.md §3.1)."""

    permission_classes = [AllowAny]

    def get(self, request):
        from catalog.models import Package
        from catalog.serializers import PublicPackageSerializer

        # L'ordine e' quello scelto dalla scuola (Package.Meta.ordering:
        # sort_order, poi prezzo): quello che decide in pannello e' quello
        # che l'allieva vede in vetrina.
        # school__isnull esclude i pacchetti HQ: non appartengono a nessuna
        # scuola, quindi non hanno un conto Stripe verso cui mandare i soldi e
        # il checkout non potrebbe concluderli. Finivano in vetrina e facevano
        # 500 (nessuna scuola da mostrare sulla card).
        qs = Package.objects.filter(
            active=True, is_drop_in=False, school__isnull=False
        ).select_related("school")
        school_id = parse_uuid(request.query_params.get("school_id"), "school_id")
        if school_id:
            qs = qs.filter(school_id=school_id)

        # I costi-credito dei corsi si leggono una volta sola: la vetrina
        # elenca decine di pacchetti e servono a ciascuno per dire quante
        # lezioni sono e quanto costa una (catalog/services.py).
        from catalog.services import course_cost_index

        packages = list(qs)
        context = {"course_costs": course_cost_index({p.school_id for p in packages})}
        return Response(PublicPackageSerializer(packages, many=True, context=context).data)


class StudentLessonPurchaseOptionsView(APIView):
    """GET /api/student/lessons/<pk>/purchase-options/ — cosa proporre a
    un'allieva senza crediti davanti a questa lezione (DROP_IN_BOOKING.md §3.1).

    Due opzioni, non una: comprare SOLO questa lezione (se la scuola ha un
    prezzo lezione singola che la copre) oppure un pacchetto, con la riga di
    upsell che dice quanto le costerebbe la stessa lezione comprandolo. Se la
    scuola non ha configurato un drop-in resta il solo pacchetto, cioe' il
    comportamento di oggi.

    Pubblico come il resto del catalogo (spec 9.2: sfogliare non richiede
    login): il prezzo si vede PRIMA di doversi registrare, l'account si chiede
    al momento di pagare."""

    permission_classes = [AllowAny]

    def get(self, request, pk):
        from catalog.models import Lesson

        from bookings.services import (
            _credit_cost,
            resolve_drop_in_package,
            resolve_upsell_package,
        )

        lesson = Lesson.objects.filter(pk=pk).select_related("course", "school").first()
        if lesson is None:
            return Response({"error": "lesson_not_found"}, status=404)

        cost = _credit_cost(lesson)

        def shape(pkg, *, with_unit_price):
            if pkg is None:
                return None
            row = {
                "id": str(pkg.id), "price": str(pkg.price), "credits": str(pkg.credits),
                "name_it": pkg.name_it, "name_en": pkg.name_en,
                "name_fr": pkg.name_fr, "name_es": pkg.name_es,
            }
            if with_unit_price:
                # Quanto verrebbe a costare QUESTA lezione dentro il pacchetto.
                row["price_per_lesson"] = str(
                    (Decimal(pkg.price) / Decimal(pkg.credits) * cost).quantize(Decimal("0.01"))
                )
            return row

        # QA R2-H13: book_lesson() (bookings/services.py) already grants a
        # free first lesson per student per school -- it checks
        # school.free_first_lesson / SchoolStudent.free_lesson_used BEFORE
        # ever looking at credits or packages, so POST /api/bookings/ already
        # worked for this correctly. Nothing on the frontend knew about it
        # though, so a student with no wallet coverage was only ever offered
        # a purchase flow, and one WITH coverage saw a misleading "1 credit
        # will be deducted" for a booking that would actually cost her
        # nothing. Surfacing eligibility here -- the one place the booking
        # modal already asks before deciding what to show -- lets the
        # frontend route her to the existing plain "Book" button instead.
        from bookings.services import is_special_event

        free_lesson_available = False
        # Not on a special event: a free one costs nothing anyway and a paid
        # one is payable only with its ticket (SPECIAL_EVENTS.md).
        if request.user.is_authenticated and not is_special_event(lesson):
            from schools.models import SchoolStudent

            student = Student.objects.filter(user=request.user).first()
            if student is not None and lesson.school.free_first_lesson:
                link = SchoolStudent.objects.filter(school=lesson.school, student=student).first()
                free_lesson_available = link is None or not link.free_lesson_used

        # ST-R3-09: la modale offriva "Si, prenota ora" anche su un giorno di
        # chiusura, e la risposta arrivava solo dopo il click — l'errore
        # `school_closed` sotto la scheda. La regola e' la stessa che rifiuta
        # la prenotazione (bookings.services.book_lesson), chiamata qui perche'
        # questo e' l'unico punto in cui la modale interroga il server prima di
        # decidere cosa mostrare — lo stesso posto da cui passa
        # `free_lesson_available` (R2-H13).
        from catalog.services import date_in_school_closure

        # Nessun filtro sullo stato Stripe della scuola: il drop-in si mostra
        # comunque e il rifiuto (`school_not_connected`) arriva al click, come
        # gia' succede per l'acquisto di un pacchetto (§3.1).
        return Response({
            "credit_cost": str(cost),
            "drop_in": shape(resolve_drop_in_package(lesson), with_unit_price=False),
            "upsell": shape(resolve_upsell_package(lesson), with_unit_price=True),
            "free_lesson_available": free_lesson_available,
            "school_closed": date_in_school_closure(lesson.school_id, lesson.date),
        })


class BrowseLessonsPagination(LimitOffsetPagination):
    """ST-R3-03: the browse endpoint used to end in `qs[:500]`. Rows past the
    500th were unreachable — no offset, no count, nothing in the response
    saying anything had been left out — and the page dutifully reported the
    cap as the network's size ("Mostrate 30 lezioni su 500").

    Same first page as before, so nothing that already calls this endpoint
    changes shape of data; what is new is `count` (the real total) and an
    `offset` that reaches the rest. Per-view, as the DRF settings ask for."""

    default_limit = 500
    max_limit = 500


class StudentLessonsView(APIView):
    """Browse bookable lessons across schools (scheduled, not yet started —
    a lesson drops out the moment its start time passes, in the school's own
    timezone) — PUBLIC,
    anonymous visitors can browse too (spec 9.2: booking only requires login).
    Filters (all comma-separated for multi-select, matching the booking page's
    MultiFilterSelect controls): ?school_id= ?school_slug= ?lesson_type_id= ?teacher_id=
    ?country= ?city= ?language= ?is_online= ?date= .
    Paginated: ?limit= ?offset= , response {count, next, previous, results}."""

    permission_classes = [AllowAny]
    pagination_class = BrowseLessonsPagination

    def get(self, request):
        from bookings.services import publishable_lessons_q, upcoming_lessons_q
        from catalog.models import Lesson
        from catalog.serializers import LessonBookingSerializer

        from catalog.services import LESSON_FEED_ORDER

        qs = (
            Lesson.objects.filter(status="scheduled")
            .filter(upcoming_lessons_q())
            .filter(publishable_lessons_q())  # a special event only while approved
            .select_related("school", "teacher", "lesson_type", "room", "room__location", "course", "course__event_package")
            .order_by(*LESSON_FEED_ORDER)
        )
        p = request.query_params

        def multi(param):
            raw = p.get(param)
            return [v for v in raw.split(",") if v] if raw else []

        # Gli id arrivano dal client: un valore non-UUID finiva grezzo nella
        # queryset e usciva come 500 su un endpoint anonimo (QA X-R2-04).
        def multi_uuid(param):
            return parse_uuid_list(p.get(param), param)

        school_ids = multi_uuid("school_id") or multi_uuid("school")
        if school_ids:
            qs = qs.filter(school_id__in=school_ids)
        # A shared link says /student/book?school=<slug>: the page can ask for
        # the lessons by slug at once instead of first fetching the school
        # list to turn the slug into an id (one round trip less on a slow phone).
        school_slugs = multi("school_slug")
        if school_slugs:
            qs = qs.filter(school__slug__in=school_slugs)
        lesson_type_ids = multi_uuid("lesson_type_id") or multi_uuid("lesson_type")
        # ?special_events=true: the Type filter's "special events" choice
        # (SPECIAL_EVENTS.md) -- alone, or together with real lesson types
        special_events = p.get("special_events") == "true"
        if lesson_type_ids and special_events:
            qs = qs.filter(Q(lesson_type_id__in=lesson_type_ids) | Q(course__is_special_event=True))
        elif lesson_type_ids:
            qs = qs.filter(lesson_type_id__in=lesson_type_ids)
        elif special_events:
            qs = qs.filter(course__is_special_event=True)
        teacher_ids = multi_uuid("teacher_id")
        if teacher_ids:
            qs = qs.filter(teacher_id__in=teacher_ids)
        countries = multi("country")
        if countries:
            qs = qs.filter(school__country__in=countries)
        cities = multi("city")
        if cities:
            qs = qs.filter(school__city__in=cities)
        languages = multi("language")
        if languages:
            # Per-lesson override wins; blank falls back to the course language
            qs = qs.filter(
                Q(language__in=languages) | (Q(language="") & Q(course__language__in=languages))
            )
        if p.get("is_online") in ("true", "false"):
            qs = qs.filter(is_online=(p["is_online"] == "true"))
        lesson_date = parse_date(p.get("date"), "date")
        if lesson_date:
            qs = qs.filter(date=lesson_date)

        paginator = self.pagination_class()
        page = paginator.paginate_queryset(qs, request, view=self)
        return paginator.get_paginated_response(LessonBookingSerializer(page, many=True).data)


class HQStudentsListView(APIView):
    """GET /api/hq/students/?q= — network-wide student list for HQ selectors
    (e.g. the shop's manual-sale student search).

    The whole network, with no cap: the shop's picker downloads the list once
    and filters it as HQ types, so a student left out of the response cannot
    be found at all. It used to stop at the first 1000 by name, and nothing
    said the rest was missing (Carlo, 2026-11-29). What keeps it cheap is the
    shape — id, name, e-mail and the school's name read as plain values in
    one query (one join), no model instances."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not is_hq(request.user):
            raise PermissionDenied("HQ only.")
        qs = Student.objects.order_by("name", "id")
        q = request.query_params.get("q")
        if q:
            qs = qs.filter(Q(name__icontains=q) | Q(email__icontains=q))
        return Response([
            {
                "id": str(pk), "name": name, "email": email,
                "schools": {"name": school_name} if school_id else None,
            }
            for pk, name, email, school_id, school_name in qs.values_list(
                "id", "name", "email", "school_id", "school__name"
            )
        ])
