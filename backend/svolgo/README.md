# svolgo — one-way mirror into Svolgo CRM

Every business record of this platform is mirrored into the Danza Classica
office of [Svolgo CRM](https://svolgo.ai) (a Frappe CRM site) through its REST
API. One direction only: the office never writes back here.

| Here | In the office |
|---|---|
| School | `CRM Organization` + `danza_*` fields |
| Student, Teacher | `Contact` + `danza_*` fields (one Contact per person, matched by e-mail) |
| Everything else in `registry.py` | a module of ours (`Booking`, `Lesson`, `Payment`, …) named by our primary key |

Not mirrored: configuration (roles, e-mail templates and settings,
translations), notifications, invitations, chat, video progress, the retired
subscription engine, file bytes.

## Pieces

- `client.py` — HTTP client: retries only 429/5xx, slows down on the office's
  rate-limit headers, typed errors.
- `schema.py` + `registry.py` — what the office must hold, and how each model
  becomes a payload (same field list for both).
- `services.py` — `Syncer`: look-then-write per record, bulk `insert_many` for
  new rows, removal.
- `models.py` — `SyncState`, the ledger: office name, payload hash, last error
  (admin: *Svolgo CRM sync → Sync states*).
- `signals.py` / `tasks.py` — a save or delete is queued after commit; a
  nightly reconcile (02:30 UTC) sends whatever differs from the ledger, then
  removes from the office whatever was deleted here.
- `lesson_figures.py` — the computed figures of a Lesson (below).

## A lesson's figures

A `Lesson` also carries what Reports › Lessons shows for it and no table
stores: room cost, compensation plan and fee, revenue, profit, attended /
no-shows / cancelled bookings and the four rates. The office does its accounts
on them, so they are computed by the page's own code
(`commerce/lesson_figures.py`) — never a second copy of the rules.

- **One record per lesson, sums that match the page.** A set of concurrent
  lessons the school *pinned* (the class in the room and its Zoom stream) is
  paid once: the fee is on the lead lesson and 0 on the others, each room is
  charged to the first lesson that uses it, and `concurrent_set` carries
  the same text on all of them. A set that is not pinned stays as the payout
  sees it, each lesson on its own.
- **A cancelled lesson** pays no compensation and still pays its room, as on
  the page: a school that does not want the room counted deletes the lesson
  or takes the room off it. profit = revenue − room − compensation holds on
  every record.
- **A lesson still ahead** is an estimate on the bookings so far
  (`is_estimate`), as on the page.
- **When they are sent.** A booking, a roll call, a pin or a change on a
  concurrent lesson (one moved to another time leaves a set and joins
  another) queues the lesson once per burst, 30 s later
  (`signals._queue_lesson_refresh`). A room's cost, a plan's fees, the plan a
  teacher is on, a plan deleted or a package's price move them too, rarely:
  those arrive with the nightly reconcile, which sends every lesson whose
  payload differs. Until then a deleted plan stays in the office, its removal
  refused while lessons link to it; the reconcile sends the lessons first,
  then removes it.
- **Lessons already held do not move with them.** The platform freezes what
  a held lesson is paid at -- the room's cost, the plan's terms -- the moment
  before a room or a plan changes (`catalog/lesson_terms.py`), so such a
  change reaches only the lessons still ahead, here as on the page. This
  module freezes nothing itself: it is sent the numbers. A frozen lesson
  still links to its Compensation Plan record while the plan exists. The
  school's "recalculate at current values" (Reports › Lessons) rewrites a
  period on purpose; those lessons go up again with the nightly reconcile.
- **In bulk** they are computed a chunk at a time (`Spec.prepare`), so a run
  costs a fixed number of queries per 500 lessons, not some per lesson.

## A payment's first-purchase badge

A `Payment` also carries the badge of Pagamenti (`first_purchase`: "Primo
acquisto Singola", "Primo acquisto Pacchetto", "Primo pacchetto dopo
Singola"), computed by the page's own rule
(`commerce/report_views._first_purchases`) a chunk at a time. It depends on
the student's other purchases at that school, so a payment saved or deleted
sends her other payments there again (`signals.on_payment_change`); those
whose badge did not move are skipped by their unchanged payload.

## Adding a field to a type the office already has

The office drops a field it does not have **without an error**, and the ledger
then records the record as sent. So, after the deploy that adds the field here:

1. **Ops - Svolgo CRM sync → `schema`**, then **`schema-apply`**: adds the
   field in the office and, as soon as a type has it, blanks the ledger's
   hash of every record of that type, so nothing sent in between stays wrong
   (also when the run stops on a later type: run it again).
2. **`backfill-apply`** with `only` = that type (e.g. `lesson`), or wait for
   the nightly reconcile: the records go up again, updated in place.

## Deletions

A record deleted here is deleted in the office: our module rows, the
school's Organization and the person's Contact. A Contact that is still our
person in another role (a student who also teaches) stays, with the removed
role's `danza_*` fields blanked. Rows that outlive a deleted one with their
link set to NULL here are sent again first, so their old link does not block
the removal. A removal the office refuses (e.g. a Deal of the office still
links the Contact) stays in the ledger with its reason and is retried nightly.

## Configuration

`SVOLGO_BASE_URL`, `SVOLGO_API_KEY`, `SVOLGO_API_SECRET` (a System Manager's
key), `SVOLGO_SYNC_ENABLED` (live mirroring; keep `false` until the first load
is done), `SVOLGO_TIMEZONE` (the office's; `svolgo_check` compares).

## First run on an environment

All commands only *show* what they would do unless given `--execute`, and
refuse a Svolgo office that is not a development one unless given
`--allow-production`. On EC2 run them through the **Ops - Svolgo CRM sync**
workflow (develop only).

1. `svolgo_check` — the key works, the time zones agree.
2. `svolgo_setup_schema` → `--execute` — modules and fields.
3. `svolgo_backfill` (counts) → `--execute` — all history, oldest first,
   dependencies first; then removes what was deleted here since the last
   run. Re-runnable: unchanged records are skipped.
4. Set `SVOLGO_SYNC_ENABLED=true` and redeploy — from then on changes flow live.
