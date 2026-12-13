# Package validity extensions

**Status: implemented (2026-09-21), branch `feat/package-extensions`.**

A package's expiry (`StudentPackage.expires_at`) is set once, at purchase.
This is the one mechanism that moves it forward afterwards, for two reasons
— and the ledger that keeps every move explainable and reversible.

## 1. School closures give their days back

A closure (`SchoolClosure`) can opt in with `extends_packages` (checkbox in
Settings → Closure days, default **off**: for many schools the Christmas
break is part of the deal, for a flood it is not). When it does:

- **Which packages.** Every package of the school whose covered days — from
  its start (`starts_at` for a buy-ahead, else `purchased_at`) to its last
  covered day — touch the closure, even by one day. Status `active` or
  `exhausted` (a school refund brings an exhausted package back with its old
  expiry, so it must carry the extension too).
- **Which packages, decided per closure.** `SchoolClosure.excluded_packages`
  (catalog package ids) lists the ones this closure leaves alone: in the
  closure form, ticking "give these days back" shows the school's catalog
  packages (active, no drop-ins or event tickets) as checkboxes, and the
  school unticks the ones whose lessons go on while the doors are shut — a
  Zoom package (Carlo's phase 2, 2026-09-21). The proposal comes from
  `Package.extended_by_closures` (checkbox in the package form, default
  on): off, the package arrives unticked (deactivated packages are listed
  too — students still hold them) — and from the courses the closure lets
  go on (§1b): a package whose courses all go on arrives unticked too. The
  flag-based proposal alone fills the list when a
  create leaves it empty (`SchoolClosure.fill_excluded_packages`: the API
  when the field is unsaid, the Django admin always), and an HQ-owned
  package flagged off — which the school's list cannot show — is added
  server-side to whatever the form sent. Only a full-day closure may opt in
  (a partial one is refused with 400). Editing the list later resettles the
  purchases like a re-dated closure would; a hand-picked date is never
  touched. A grant with no catalog package is never left out. The Settings
  list shows the days given back, how many packages carry them and the
  ones left out (names resolved client-side, in the reader's language).
- **How many days.** The **whole closure length**, not only the part inside
  the package's window (Carlo's decision, 2026-09-21).
- **Where they land.** After the old expiry, counted as **open days**: every
  day the school is shut for the whole day is skipped, not counted — this
  closure's own tail beyond the old expiry, and any other whole-day closure
  whether or not it gives days back. Each closure that gives days back does
  so once, when its turn comes in date order; a closure that falls inside the
  window only because another one stretched it gets its turn too.
- **Example.** One-month package bought Dec 1 (covers through Dec 31), school
  closed Dec 24 – Jan 2 (10 days). Owed 10; Jan 1 and 2 skipped; new expiry
  Jan 13 00:00, last usable day Jan 12. With a second closure Jan 10 – 11
  that also gives days back: the first walk skips Jan 10 – 11 too (Jan 3 – 9,
  Jan 12 – 14), then the second gives its two (Jan 15 – 16) → expiry Jan 17.

## 1b. Courses that go on while the school is closed

**Added 2026-12-13.** A closure blocks the whole day for the whole school:
no new booking, no new lesson, for the room and for Zoom alike
(`catalog.services.date_in_school_closure`). The form above already told the
school to leave a Zoom package out of the days given back "because its
lessons go on" — and they did not: the Zoom students got no days back and
could not book either.

`SchoolClosure.open_courses` (course ids) names the courses that go on
during THIS closure. Carlo's decision: by course, not by "online", so the
school decides each one — the Zoom classes, a Christmas workshop, a course
held elsewhere.

- **What it changes.** A lesson of one of those courses on a closure day is
  an ordinary lesson: students can book it, the school can add it, move it
  there, and the weekly generator does not skip the day for that course.
  Every other lesson stays blocked as before. A lesson with no course is
  always blocked. When two closures cover the same day, a course goes on
  only if both name it.
- **What it does not change.** Lessons already on the calendar are still
  neither cancelled nor refunded by a closure; the desk can still enrol a
  student by hand on any day; a brand-new course is in no closure's list,
  so its lessons skip the closures already saved until the school adds it
  ("Edit" on the closure's row, below). Changing a schedule's weekday moves
  its lessons with no closure check, for every course — as it did before.
  And it says which lessons take place, **not who gets days back**: that is
  still `extends_packages` / `excluded_packages`, and changing the courses
  of a saved closure moves no package.
- **How the two meet, in the form.** "Some courses go on during the
  closure" lists the school's active courses (special events while HQ's
  approval stands). The package checklist below then says, for each
  package, what the courses chosen mean for it — by the booking engine's
  own rule, read on each course's lessons: a lesson carries its own
  delivery mode, so a room course with a Zoom day counts for both kinds of
  package. The lessons read are those of the closure's own days — the form
  asks again with `?from=&to=` whenever the dates change, so one Zoom class
  next week does not make a room course "on Zoom" over Christmas — and the
  ones ahead for a course with none on those days
  (`bookings.services.package_covers_course`, served by
  `GET /api/school/closures/form-options/` as `coverage`):
  - every course it can book goes on → proposed **unticked** (it loses
    nothing);
  - some go on → stays ticked, and says so;
  - none goes on **and** the school unticked it → a warning: whoever holds
    it can neither book nor get the days back. This is the case the form
    used to produce silently.

  A package the school ticked or unticked by hand keeps the school's choice
  when the courses change, and the list the form sends is the school's
  answer, empty included: only a closure created with no list at all (the
  admin, a bare API call, a role that cannot read the catalog — the form
  then shows no list and sends none) is filled with the proposal.
- **Editing a saved closure.** "Edit" on a row of the Settings list fills
  the same form with the saved closure and saves it with a `PATCH` of
  **only what the school changed**: a package list sent back as it was
  would still be completed by the server (an HQ package flagged out since)
  and a corrected note must take days away from no one. Every tick of a
  saved closure counts as the school's own: changing the courses there
  shows what they mean for each package and moves no tick. When the
  closure already extended packages and the dates or the packages change,
  the form warns first that the expiries are recomputed
  (`schools/signals.py` does it on save, as it always did for the admin).
  A course the closure names and the form no longer lists (deactivated, an
  event back in approval) shows as one entry that can be taken off; ids a
  saved closure already holds are not validated again, so a course or a
  package deleted since does not block the save. A partial closure (Django
  admin only) has no "Edit": the form writes whole days. Not covered:
  moving the dates of a closure that gave no days back can still shift, by
  the overlap, the days another closure gave — with no warning, as when
  such a closure is created or removed.
- **The school calendar.** A closure day on which some courses go on shows
  an open lock and "· some courses go on" after the note, instead of
  reading as shut for everyone. A course goes on only if every closure
  covering the day names it, so a second closure on top closes the day
  again there too (`CalendarClient.tsx`, `someCoursesGoOn`).
- **Where it lives.** Rule: `catalog/services.py` (`date_in_school_closure`
  with `course_id`, `lesson_in_school_closure`, `prime_closure_cache`).
  Readers: `bookings/services.py` (booking, spot alerts),
  `catalog/course_views.py` (adding, generating and moving lessons),
  `catalog/serializers.py` + `students/views.py` (the `school_closed` flag
  students see). Tests: `schools/tests/test_closure_open_courses.py`.

## 2. One student, by hand

`POST /api/school/credits/packages/<id>/extend/` with `{expires_at:
"YYYY-MM-DD", note}` — from the usage modal (Students → package usage →
"Extend validity"). The package then covers the whole picked day in the
school's timezone. Forward only (`expiry_not_later`): a shorter validity
would strand lessons already booked. Section `manualCredits`, like a grant.
The note is the school's; the student sees the days and the new date.

The hand-picked date becomes the package's **base**: the closures that had
already given their days are absorbed in it (they are not given again, and
deleting one of them later moves nothing), while a closure that gives days
back and falls inside the new window gives them on top — so the response's
`expires_at` can be later than the day picked, and the ledger says why.

## 3. How it is computed: a recompute, never a patch

`students/extensions.settle(sp)` recomputes the expiry from scratch every
time anything relevant happens, and every entry point ends there:

| Moment | Seam |
|---|---|
| Closure saved (created, re-dated, type or opt-in changed) | `schools/signals.py` post_save → `resettle_school(school, closure=…)` |
| Closure deleted (API, Django admin, bulk delete) | `schools/signals.py` pre_delete → `resettle_school(school, ignore=…)` |
| Package created (Stripe purchase, manual grant, anything else) | `students/signals.py` post_save(created) → `settle(sp)` |
| Hand-picked date | `extend_manually` → manual ledger row → `settle(sp)` |

`settle` takes the base (the last manual row's date, else the expiry at
purchase = the first ledger row's `expires_before`), walks the school's
closures that give days back in date order — each one that falls in the
running window adds its length in open days and gets exactly one live
ledger row, refreshed to the replayed values — and revokes live rows whose
closure no longer holds. The package row is locked for the duration, so a
closure batch and a purchase settling the same package take turns. Result:
the same expiry whatever the order closures were recorded, re-dated, toggled
or deleted in, and a ledger that always explains the stored date.

A change to a closure's notes alone moves nothing. Moving a closure to
another school is refused by the API (the serializer drops `school` on
update); the admin path is covered by the signals all the same.

## 4. Left alone, on purpose

- **Stripe-billed subscriptions** (`stripe_subscription_id` set): every
  renewal webhook rewrites `expires_at` (commerce/webhooks.py) and the
  charge date would have to move with the window. Refused with `409
  managed_by_stripe`; skipped by closures. **Phase 2**, together with
  "renew now" (Stripe `pause_collection` / `trial_end`). Recurring
  packages assigned by hand (no Stripe subscription) are ordinary packages
  here.
- **Drop-in and special-event tickets**: their expiry is the lesson itself.
- **Packages with no expiry**: nothing to extend.
- **Packages a closure left out** (`excluded_packages`): that closure skips
  them; the manual path still takes them (`refusal_code` does not look at
  the list, nor at `Package.extended_by_closures`, which only proposes).
- **Chained buy-ahead packages** (`start=after_current` sets the next
  package's `starts_at` to the current one's `expires_at` at purchase time):
  a closure straddling the boundary gives its full length to both, and the
  next package's start does not move when the current one is extended — the
  two overlap for those days and the earlier-expiring one is drained first.
  Known and accepted for now.

## 5. Where it lives

- Rule and ledger: `students/extensions.py`, `StudentPackageExtension`
  (kind `closure` | `manual`, `days` owed or asked, `expires_before/after`
  snapshots, closure period snapshot, `created_by`, `revoked_at`). One live
  closure row per package and closure (partial unique index).
- Shared helpers: `School.tzinfo()` / `School.end_of_day(day)` /
  `schools.models.zone_or_utc` — the one timezone fallback, also used by the
  booking engine and the drop-in expiry; `SchoolClosure.last_day`.
- Read side: usage modal (`/api/school/student-usage/packages/<id>/` →
  `extensions`), student credit history (`type: school_extension`, zero
  credits, `days`, `expires_after`, closure period — not counted as usage
  on the package card), Settings list (`extended_count`), Django admin
  (read-only ledger).
- Nothing else had to change: the booking engine checks `expires_at`
  against the lesson's date and never flips a package to "expired" by
  itself; reminders, reports and the student's page read the same column.
  The Django admin makes `expires_at` read-only once the ledger explains it
  (a date typed there would be undone by the next recompute).
- Known, accepted for now: `resettle_school` runs synchronously in the
  closure request, a handful of statements per package under row locks. A
  school with hundreds of live packages will feel a Christmas closure take
  a few seconds; batching the ledger writes is the next step if it does.
- Tests: `students/tests/test_package_extensions.py`.
