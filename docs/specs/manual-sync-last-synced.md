# Manual Sync Updates "Last synced" (`manual-sync-last-synced`)

**Product:** Fitbit Air (personal WHOOP + Google Health replacement for Joseph Do)
**Stack:** Python 3.13, FastAPI, SQLite (stdlib `sqlite3`, no ORM), `httpx`, `pytest`, `uv`
**Source of Truth:** `docs/ARCHITECTURE.md` (§1, §5, §6, §7)
**Branch:** `feature/manual-sync-last-synced`

---

## Goal

Make running a manual Google Health sync (`fitbit-air-sync` or `run_google_health_sync(...)`) update the `"Last synced"` freshness timestamp returned by `GET /today` and `GET /status`—and displayed in the iPhone app—immediately upon completion, without needing any iOS changes or schema migrations.

### Why this is needed

Currently:

1. `compute_freshness()` in `src/fitbit_air/jobs.py` reads `job_state` (preferring rows with `category = 'sync'`, falling back to `sqlite_backup` when no sync row exists).
2. `run_google_health_sync()` writes only to `google_health_sync_state` (per-data-type date cursors) and never records a run in `job_state` or `job_runs`.
3. As a result, `"Last synced"` on the iPhone Today screen shows either `"Not synced yet"` (under `--no-jobs`) or the 03:30 AM `sqlite_backup` timestamp (turning stale after 4 hours), even right after running `uv run fitbit-air-sync`.

`003_local_server.sql` already defines `job_state` (`category = 'sync'`, nullable `next_scheduled_at`) and `job_runs` (`trigger = 'manual'`), `GET /status` already lists `job_state`, and the iOS app already formats `freshness.last_synced_at` (`"YYYY-MM-DDTHH:MM:SSZ"`) as `"Last synced …"`. Wiring manual syncs into `job_state` + `job_runs` under the canonical job name `google_health_sync` fixes `"Last synced"` immediately and prepares a clean, unified history for Slice 3's scheduled sync.

---

## Design & Contract

### Layout

```text
docs/specs/manual-sync-last-synced.md  # This spec
README.md                              # Brief note under "4. First manual sync" that manual sync updates "Last synced"
src/fitbit_air/
  jobs.py                              # Extract record_job_run(...); refactor JobRunner._execute to use it
  google_health_sync.py                # Record manual google_health_sync runs in job_state + job_runs (with record_job & clock params)
tests/
  test_manual_sync_freshness.py        # New: unit + API integration tests (strict Google Health v4 mock)
  test_reset_and_backfill.py           # Update snapshot assertion: preserve sqlite_backup rows & expect google_health_sync after backfill
```

**Explicitly untouched:** `ios/` (no iOS changes needed; `FreshnessInfo` already decodes `YYYY-MM-DDTHH:MM:SSZ`), `src/fitbit_air/migrations/` (no new migration; migrations remain `003..007`), `src/fitbit_air/api.py`, `src/fitbit_air/db.py`, `src/fitbit_air/scoring.py`, `src/fitbit_air/models.py`, `src/fitbit_air/google_health_client.py`, `src/fitbit_air/google_health_db.py`, `src/fitbit_air/server.py`, `src/fitbit_air/reset.py`.

---

### 1. Reusable Job Recording Helper (`src/fitbit_air/jobs.py`)

Extract a public helper `record_job_run(...)` and refactor `JobRunner._execute()` to call it (eliminating duplicated SQL):

```python
def record_job_run(
    conn: sqlite3.Connection,
    *,
    job_name: str,
    category: Category,
    trigger: Trigger,
    started_at: datetime,
    finished_at: datetime,
    status: Literal["ok", "error"],
    error: str | None = None,
    detail: str | None = None,
    next_scheduled_at: datetime | None = None,
    commit: bool = True,
) -> JobRunResult:
```

Behavior requirements:
- Formats `started_at` and `finished_at` via `timeutil.format_utc_iso` (`"YYYY-MM-DDTHH:MM:SSZ"`). Formats `next_scheduled_at` the same way when non-`None`, else `NULL`.
- Inserts one row into `job_runs (job_name, trigger, started_at, finished_at, status, error, detail)`.
- Upserts `job_state` on `job_name`:
  - Always updates `category = excluded.category`, `last_attempt_at = excluded.last_attempt_at`, `last_status = excluded.last_status`, and **`next_scheduled_at = COALESCE(excluded.next_scheduled_at, job_state.next_scheduled_at)`**.
    - When `JobRunner._execute()` passes a `datetime` for `next_scheduled_at`, it overwrites `next_scheduled_at` exactly as before.
    - When a manual sync passes `next_scheduled_at=None`, it keeps `NULL` if unscheduled **and** preserves any existing `next_scheduled_at` if a scheduler (Slice 3) has already set one.
  - When `status == "ok"`: updates `last_success_at = excluded.last_success_at`; leaves any historical `last_error_at` and `last_error` intact (matching existing `test_jobs.py` contract).
  - When `status == "error"`: updates `last_error_at = excluded.last_error_at` and `last_error = excluded.last_error`; **preserves** any prior `last_success_at` so a failed sync never erases the previous `"Last synced"` timestamp.
- Wraps both statements atomically and commits when `commit=True`.
- Returns a `JobRunResult`.
- `compute_freshness()` stays unchanged: its existing rule (`sync_states = [s for s in states if s.category == "sync"]`) automatically picks `google_health_sync` over `sqlite_backup` as soon as a `category = "sync"` row exists, and treats `next_scheduled_at IS NULL` as not overdue.

---

### 2. Recording Manual Sync Runs (`src/fitbit_air/google_health_sync.py`)

- Export constant: `SYNC_JOB_NAME = "google_health_sync"`.
- Extend `run_google_health_sync(...)` with two backward-compatible keyword-only parameters:
  - `record_job: bool = True` — when `True` (default) and `not dry_run`, records a `trigger="manual"` run for `SYNC_JOB_NAME` (`category="sync"`) in `job_state` and `job_runs`. Passing `record_job=False` skips `job_state`/`job_runs` writes (so Slice 3's `JobRunner` handler can call `run_google_health_sync(..., record_job=False)` without double-logging into `job_runs`).
  - `clock: Clock | None = None` — optional injectable UTC clock (default `None` → `timeutil.now_utc()`) used for `started_at` / `finished_at` (and `last_synced_at` formatting) so tests can deterministically verify exact timestamps.
- Recording rules inside `run_google_health_sync(...)`:
  1. **Validation first (no recording):** `_resolve_types(data_types)` and `resolve_type_windows(...)` run *before* capturing `started_at`. Invalid arguments (`ValueError`) never create a `job_state` or `job_runs` entry.
  2. **`dry_run=True` (no recording):** Strictly read-only. Never writes to `job_state` or `job_runs` (and never creates a missing DB file).
  3. **`record_job=False` (no recording):** Skips `job_state` and `job_runs` completely (still updates `google_health_sync_state` as before).
  4. **Success (`result.status == "ok"` or `"partial"`):**
     - After `sync.record_state()`, calls `jobs.record_job_run(conn, job_name=SYNC_JOB_NAME, category="sync", trigger="manual", started_at=started_at, finished_at=now_utc(clock), status="ok", detail=detail, next_scheduled_at=None, commit=True)`.
     - `detail` concisely summarizes the sync window, status, and workout count (e.g., `"2026-03-01..2026-03-08: status=ok, workouts=3"` or `"2026-03-01..2026-03-08: status=partial (1 forbidden), workouts=3"`).
     - Partial-scope 403 syncs (where some data types succeeded and wrote real data) record `status="ok"` with `"partial"` noted in `detail` so `"Last synced"` updates.
  5. **Failure (any exception after window validation: `GoogleOAuthNotConfiguredError`, `GoogleAuthError` including all-403, `GoogleHealthApiError`, network/runtime errors):**
     - Calls `jobs.record_job_run(conn, job_name=SYNC_JOB_NAME, category="sync", trigger="manual", started_at=started_at, finished_at=now_utc(clock), status="error", error=f"{type(exc).__name__}: {exc}"[:500], next_scheduled_at=None, commit=True)` inside a best-effort `try/except sqlite3.Error` guard so a SQLite issue never masks the real exception.
     - Preserves any prior `last_success_at` and any existing `next_scheduled_at`, then re-raises the original exception unchanged.
- Existing `google_health_sync_state` behavior (`last_synced_date` cursors for incremental catch-up) stays 100% unchanged.

---

### 3. Compatibility with `fitbit-air-reset` (`tests/test_reset_and_backfill.py`)

PR #9 (`feature/reset-and-backfill`) is now merged into `main` and present on this branch. Because `fitbit-air-reset` internally calls `run_google_health_sync`, a reset + backfill will now legitimately record a `google_health_sync` run in `job_state` and `job_runs` (updating `"Last synced"` after backfill, which is desired!) while still preserving all pre-existing rows (e.g., `sqlite_backup`). Update `tests/test_reset_and_backfill.py` so `test_reset_replaces_all_sample_data_and_preserves_everything_else` checks that pre-existing `sqlite_backup` rows in `job_state`/`job_runs` are preserved AND that `google_health_sync` is recorded (while `--clear-only` and `--dry-run` still leave `job_state` and `job_runs` completely unchanged).

---

## Acceptance Checklist

Every item below must be verified before approval:

- [ ] **`jobs.record_job_run` helper & refactor:** `src/fitbit_air/jobs.py` exposes `record_job_run(...)` and `JobRunner._execute()` delegates to it with zero behavioral regressions in existing `tests/test_jobs.py`.
- [ ] **Preserves `next_scheduled_at` on manual runs:** Calling `record_job_run(..., next_scheduled_at=None)` leaves `next_scheduled_at` as `NULL` on a new row and **preserves** an existing non-`NULL` `next_scheduled_at` on conflict (tested for both `status="ok"` and `status="error"`).
- [ ] **Manual sync updates `job_state`, `job_runs`, `GET /today`, and `GET /status`:** End-to-end test using the strict Google Health v4 mock (`_build_fixture_transport` from `tests/test_google_health_sync.py`) proves that:
  - Before sync (empty `job_state` or only an old/stale `sqlite_backup` row > 4h ago), `GET /today` and `GET /status` report stale freshness (either `last_synced_at=None` or the old backup timestamp with `is_stale=True`).
  - After running `fitbit-air-sync` (via `ghsync.main(...)` or `run_google_health_sync(...)`) at a pinned UTC time `T`:
    - `job_state` has `job_name="google_health_sync"`, `category="sync"`, `last_status="ok"`, `last_success_at=format_utc_iso(T)`, `next_scheduled_at=None`.
    - `job_runs` has a row with `job_name="google_health_sync"`, `trigger="manual"`, `status="ok"`, and non-empty `detail`.
    - `GET /today` returns `freshness.last_synced_at == format_utc_iso(T)` (whole-second `...Z`), `freshness.is_stale is False`, `freshness.stale_reason is None`.
    - `GET /status` returns the matching `freshness` AND includes `google_health_sync` in `jobs`.
- [ ] **Freshness prefers manual sync over older/newer `sqlite_backup`:** Test proves that even when `sqlite_backup` ran 6 hours earlier (making `/today` stale), a manual sync immediately clears `is_stale` and updates `last_synced_at` to the sync time—and after >4 hours without another sync, `/today` turns stale again using the sync timestamp (not a newer maintenance backup).
- [ ] **Partial-scope sync (some 403s, not all) updates `"Last synced"`:** Test proves a `status="partial"` sync records `last_status="ok"` in `job_state` with `"partial"` in `job_runs.detail`, updating `last_synced_at`.
- [ ] **Failed manual sync records error without erasing `"Last synced"`:** Test covers both a mid-sync API error (e.g. HTTP 500) and auth/all-403 failure (`GoogleAuthError`):
  - `job_state` records `last_status="error"`, `last_error_at`, and `last_error`, while **preserving** the previous `last_success_at` and any existing `next_scheduled_at`.
  - `job_runs` records a `trigger="manual"`, `status="error"` row.
  - `GET /today` still returns the previous `last_synced_at` (never wiped to `None`).
  - The original exception is still raised unchanged (CLI exit codes `1` / `3` unchanged).
- [ ] **`--dry-run` never touches `job_state` or `job_runs`:** Test proves `dry_run=True` leaves `job_state`, `job_runs`, and `freshness.last_synced_at` completely unchanged (and does not create a missing DB file).
- [ ] **`record_job=False` skips job tracking:** Test proves `run_google_health_sync(..., record_job=False)` writes wearable data and `google_health_sync_state` as usual without writing to `job_state` or `job_runs` (ready for Slice 3's `JobRunner`).
- [ ] **Invalid arguments do not record bogus runs:** Calling `run_google_health_sync` with invalid `start_date > end_date` or unknown `data_types` raises `ValueError` and writes nothing to `job_state` or `job_runs`.
- [ ] **Strict Google Health v4 mock preserved:** All new sync tests use the strict v4 filter grammar (`>=` and `<` only) and `CivilDateTime` rollup validation from `tests/test_google_health_sync.py`.
- [ ] **`fitbit-air-reset` compatibility (`tests/test_reset_and_backfill.py`):** Existing `sqlite_backup` rows in `job_state` and `job_runs` are preserved after `fitbit-air-reset` backfill and `google_health_sync` is recorded; `--clear-only` and `--dry-run` leave `job_state` and `job_runs` untouched.
- [ ] **No unintended scope creep:** `ios/`, `src/fitbit_air/migrations/`, `src/fitbit_air/api.py`, `src/fitbit_air/db.py`, `src/fitbit_air/scoring.py`, `src/fitbit_air/models.py`, `src/fitbit_air/google_health_client.py`, `src/fitbit_air/google_health_db.py`, `src/fitbit_air/server.py`, and `src/fitbit_air/reset.py` are untouched; no secrets committed.
- [ ] **Docs updated:** `README.md` briefly notes under manual sync that a successful `fitbit-air-sync` updates `"Last synced"` in `/today`, `/status`, and the iPhone app (while `--dry-run` does not).
- [ ] **Verification green:** `uv run pytest -q` passes with zero failures/skips in new tests, and GitHub Actions `test` and `build` checks are green.

---

## Out of Scope

- Automatically scheduling `google_health_sync` (LaunchAgent or in-server `JobRunner` registration / `ChicagoSchedule`) — Slice 3.
- Adding an HTTP endpoint to trigger manual syncs from the iPhone app.
- Any iOS code changes (`ios/` already renders `freshness.last_synced_at` correctly).
- Any SQLite schema migration or changing `compute_freshness()` staleness thresholds/copy.
- Readiness or bedtime coach wording fixes (Slice 4) or reviving PR #8 (Slice 5).
- Resetting/clearing sample data (`feature/reset-and-backfill`, Slice 1).
