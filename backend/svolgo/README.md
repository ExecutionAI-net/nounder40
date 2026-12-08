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
