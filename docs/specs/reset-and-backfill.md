# Reset Sample Data & Backfill Real History (`reset-and-backfill`)

**Product:** Fitbit Air (personal WHOOP + Google Health replacement for Joseph Do)
**Stack:** Python 3.13, SQLite (stdlib `sqlite3`, no ORM), `httpx`, `pytest`, `uv`
**Source of Truth:** `docs/ARCHITECTURE.md` (§5, §6, §7)
**Branch:** `feature/reset-and-backfill`

---

## Goal

Give Joseph a single, safe CLI command (`fitbit-air-reset`)—plus a `--days N` convenience flag on `fitbit-air-sync`—to wipe old synthetic sample data and pull a longer real wearable history from Google Health API v4 (default **60 days** ending today in `America/Chicago`).

### Why this is needed

`fitbit-air-seed` writes 60 days of synthetic rows across `daily_sleep`, `daily_rhr`, `daily_hrv`, `workouts` (`external_id IS NULL`), `sleep_stages` (`external_id = 'seed-sleep-YYYY-MM-DD'`), `daily_respiratory_rate`, `daily_spo2`, `daily_skin_temp`, and `journal_entries`. Running `fitbit-air-sync` afterward defaults to a 14-day initial lookback, which:

1. Leaves days 15–60 populated with synthetic rows, skewing the 28-day ACWR chronic training-load baseline and 30-day Recovery/Vitals baselines.
2. Never overwrites seeded rows in `workouts` (Google Health upserts by `external_id`, whereas seeded workouts have `external_id IS NULL`), so fake workouts remain even inside the 14-day synced window.
3. Leaves seeded rows behind on dates where Google Health has no reading (e.g., rest days or missing SpO2 nights).

Because daily tables (`daily_sleep`, `daily_rhr`, `daily_hrv`, `daily_respiratory_rate`, `daily_spo2`, `daily_skin_temp`) have no provenance column, the clean, migration-free solution is to atomically clear all wearable/health metric tables + sync cursors (after verifying Google OAuth and taking an automatic SQLite backup) and immediately backfill real history from Google Health.

---

## Design & Contract

### Layout

```text
docs/specs/reset-and-backfill.md       # This spec
pyproject.toml                         # Add script: fitbit-air-reset = "fitbit_air.reset:main"
README.md                              # Document switching from sample data via fitbit-air-reset + fitbit-air-sync --days
src/fitbit_air/
  reset.py                             # New: clear_wearable_data(), reset_and_backfill(), fitbit-air-reset CLI
  google_health_sync.py                # Minimal edit: add --days N (mutually exclusive with --from)
tests/
  test_reset_and_backfill.py           # New: offline unit + integration tests using the strict Google Health v4 mock
```

**Explicitly untouched:** `ios/` (no iOS changes), `src/fitbit_air/migrations/` (no new schema migration; migrations remain `003..007`), `src/fitbit_air/jobs.py`, `src/fitbit_air/scoring.py`, `src/fitbit_air/api.py`, `src/fitbit_air/google_health_client.py`.

---

### Table Classification

1. **Always cleared by `clear_wearable_data()` (11 tables, single atomic SQLite transaction):**
   - `daily_sleep`
   - `daily_rhr`
   - `daily_hrv`
   - `workouts` (also delete the `'workouts'` row from `sqlite_sequence` **only if** `sqlite_sequence` exists in `sqlite_master`, so fresh/empty DBs never fail)
   - `sleep_stages`
   - `daily_respiratory_rate`
   - `daily_spo2`
   - `daily_skin_temp`
   - `daily_activity`
   - `hr_samples`
   - `google_health_sync_state` (must be cleared so per-type sync cursors do not retain stale `last_synced_date` values)

2. **Opt-in cleared ONLY when `clear_journal=True` (`--clear-journal`):**
   - `journal_entries` (default `False`: real user-logged habit check-ins cannot be re-fetched from Google Health, so never delete them silently)

3. **Always preserved (NEVER deleted or overwritten):**
   - `user_profile` (preserves Joseph's calibrated `max_hr_bpm`, `default_rhr_bpm`, `default_sleep_need_min`, `name`)
   - `coach_goals`, `coach_plans`, `coach_constraints`, `coach_notes`, `coach_feed`
   - `api_usage_ledger` (**critical:** enforces the $5/month hard budget cap in `docs/ARCHITECTURE.md` §7.7)
   - `job_state`, `job_runs`
   - `journal_tags` (10 built-in habit definitions)
   - `schema_migrations`

---

### Python API (`src/fitbit_air/reset.py`)

- Constants:
  - `DEFAULT_BACKFILL_DAYS = 60`
  - `WEARABLE_DATA_TABLES: tuple[str, ...]` — the 11 tables listed above.
- Dataclasses:
  - `ClearSummary(db_path: str, deleted_rows: dict[str, int], dry_run: bool)` (where `deleted_rows` maps each targeted table name to the row count deleted—or that *would* be deleted on `dry_run=True`—and exposes a `.total_deleted` property or `sum(deleted_rows.values())`).
  - `ResetResult(db_path: str, backup_path: Path | None, cleared: ClearSummary, sync: GoogleHealthSyncResult | None, dry_run: bool)`
- Functions:
  - `clear_wearable_data(conn: sqlite3.Connection, *, clear_journal: bool = False, dry_run: bool = False, commit: bool = True) -> dict[str, int]`
    - Counts existing rows in each target table (`WEARABLE_DATA_TABLES`, plus `"journal_entries"` if `clear_journal=True`). If `dry_run=True`, performs **no writes** (and handles missing tables cleanly as `0` in case of an unmigrated read-only DB).
    - If `dry_run=False`, deletes all rows from every target table (and cleans `'workouts'` in `sqlite_sequence` when present) inside a single transaction (`with conn:` when `commit=True`).
    - Returns `{table_name: row_count}`.
  - `reset_and_backfill(...) -> ResetResult`
    - Parameters: `db_path: Path | str | None = None`, `*, days: int | None = None`, `start_date: date | None = None`, `end_date: date | None = None`, `clear_only: bool = False`, `clear_journal: bool = False`, `dry_run: bool = False`, `backup: bool = True`, `backup_dir: Path | str | None = None`, `token_path: Path | str | None = None`, `http_client: httpx.Client | None = None`, `sleep_fn: Callable[[float], None] = time.sleep`.
    - Exact execution order (fail-safe):
      1. **Validate inputs & resolve date window** (in `America/Chicago`):
         - Reject `clear_only=True` combined with explicit `start_date`, `end_date`, or `days` (`ValueError`).
         - Reject both `start_date` and `days` specified together (`ValueError`).
         - Reject `days < 1` (`ValueError`).
         - When not `clear_only`: `resolved_end = end_date or today_chicago()`; if `start_date is None`, `lookback = DEFAULT_BACKFILL_DAYS if days is None else days` and `resolved_start = resolved_end - timedelta(days=lookback - 1)`. Reject `resolved_start > resolved_end` (`ValueError`).
      2. **Pre-flight Google Health auth check** (when `not clear_only`):
         - Call `ensure_valid_access_token(token_path=token_path, http_client=http)` **before** taking a backup or mutating SQLite.
         - If `GoogleOAuthNotConfiguredError` or `GoogleAuthError` is raised, **zero rows are deleted** and **no backup is created**.
      3. **Automatic pre-clear backup** (when `not dry_run` and `backup=True`):
         - If the resolved DB path is a real file on disk (`db_path != ":memory:"` and `Path(db_path).is_file()`), call `backup_sqlite(db_path, backup_dir=backup_dir, retention=config.backup_retention())` and store `backup_path`.
         - On `dry_run=True`, `backup=False`, `:memory:`, or a not-yet-created DB file: skip backup (`backup_path = None`).
      4. **Clear wearable tables**:
         - On `dry_run=True`: if the DB file exists on disk, open a read-only SQLite connection (`?mode=ro`, never creating or mutating the file) and count rows; if the DB file does not exist, report `0` for every target table.
         - On `dry_run=False`: open via `db.get_connection(resolved_db)` and run `clear_wearable_data(conn, clear_journal=clear_journal, dry_run=False, commit=True)` in one atomic transaction.
      5. **Backfill from Google Health** (when `not clear_only`):
         - Call `run_google_health_sync(resolved_db, start_date=resolved_start, end_date=resolved_end, dry_run=dry_run, token_path=token_path, http_client=http, sleep_fn=sleep_fn)`.
         - Reuses the existing strict Google Health v4 client (`>=` and `<` filters, `<= 14`-day `CivilDateTime` rollups, 1-day `heart-rate` chunks, per-type sync state recording).

---

### CLI: `fitbit-air-reset` (`python -m fitbit_air.reset`)

Loads the same env file as `fitbit-air-serve` / `fitbit-air-sync` (`config.load_env_file(config.env_file_path(args.env_file))`) so bare `uv run fitbit-air-reset` operates on the live server database (`$FITBIT_AIR_DB`, else `~/.local/share/fitbit-air/fitbit_air.db`).

Flags:
- `--days N` — Inclusive `America/Chicago` lookback in days (positive int, default `60` when neither `--from` nor `--clear-only` is given; mutually exclusive with `--from`).
- `--from YYYY-MM-DD` — Inclusive start date (`America/Chicago`; mutually exclusive with `--days`).
- `--to YYYY-MM-DD` — Inclusive end date (`America/Chicago`; default: today).
- `--clear-only` — Clear wearable data without contacting Google Health or syncing (cannot be combined with `--days`, `--from`, or `--to`).
- `--clear-journal` — Also clear `journal_entries` (still preserves `journal_tags`).
- `--dry-run` — Preview row counts to clear (and run dry-run Google Health fetch unless `--clear-only`) without creating a backup or modifying SQLite.
- `--no-backup` — Skip the automatic pre-clear SQLite backup.
- `--backup-dir PATH` — Override backup directory (default: `config.backup_dir()`).
- `--db PATH` — Override SQLite path.
- `--token-path PATH` — Override OAuth token file path.
- `--env-file PATH` — Override env file path.

Output & error handling:
- On success (exit code `0`), print a concise, human-readable summary showing:
  - Backup path created (or why skipped, e.g., `--dry-run` / `--no-backup` / new DB).
  - Cleared (or would-clear) row counts per table + total, and a clear note of what was preserved (`user_profile`, coach memory/feed/budget ledger, job history, `journal_tags`, and `journal_entries` unless `--clear-journal`).
  - Google Health backfill summary (date range, status, per-data-type `fetched`/`written`, workouts imported) when not `--clear-only`, plus any partial-scope warnings to `stderr`.
- If sync fails **after** clearing has already committed, print to `stderr`:
  - The error details.
  - The pre-clear backup file path (if one was created) so Joseph can restore if desired.
  - The exact resume command: `uv run fitbit-air-sync --from YYYY-MM-DD --to YYYY-MM-DD` (so he can finish the backfill without re-clearing).
- Exit codes (matching `fitbit-air-sync`):
  - `0` — Success (including `--dry-run` and `--clear-only`).
  - `1` — API / network / backup / unexpected runtime error.
  - `2` — Invalid CLI arguments / date range.
  - `3` — `GoogleOAuthNotConfiguredError` or `GoogleAuthError` (including all-403), with the same clear re-auth / configuration hints as `fitbit-air-sync`.

---

### CLI Enhancement: `fitbit-air-sync --days N`

Add `--days N` (positive int >= 1) to `fitbit-air-sync`:
- Mutually exclusive with `--from` (exits with code `2` if both are passed).
- Computes `start_date = (args.end_date or today_chicago()) - timedelta(days=args.days - 1)` and passes it to `run_google_health_sync(...)`.
- When neither `--days` nor `--from` is passed, behavior is 100% unchanged (catch up from per-type `last_synced_date - 1d`, or 14-day initial lookback).

---

## Acceptance Checklist

Every item below must be verified before approval:

- [ ] **Entry points:** `fitbit-air-reset` is registered in `pyproject.toml` (`fitbit_air.reset:main`) and runnable via both `uv run fitbit-air-reset` and `uv run python -m fitbit_air.reset`.
- [ ] **Default 60-day backfill:** Bare `fitbit-air-reset` loads `~/.config/fitbit-air/env` (or `--env-file`), resolves `$FITBIT_AIR_DB`, clears all 11 wearable tables + sync cursors, and backfills **60 inclusive `America/Chicago` days** ending today from Google Health.
- [ ] **Clears all sample wearable data:** After seeding with `fitbit-air-seed` and running `fitbit-air-reset`, all 11 wearable tables (`daily_sleep`, `daily_rhr`, `daily_hrv`, `workouts`, `sleep_stages`, `daily_respiratory_rate`, `daily_spo2`, `daily_skin_temp`, `daily_activity`, `hr_samples`, `google_health_sync_state`) contain **only** freshly synced real data—zero leftover `external_id IS NULL` workouts, zero `seed-sleep-*` rows, and zero out-of-window seeded rows.
- [ ] **Fixes skewed ACWR & baselines end-to-end:** Integration test seeds 60 days, runs `fitbit-air-reset` against mocked real Google Health data, and proves via `GET /today` that:
  - When real history has < 28 days, ACWR reports `insufficient_baseline` (not a skewed ratio computed from leftover sample days).
  - When real history has >= 28 days, ACWR and Recovery reflect only the real synced data.
- [ ] **Preserves critical non-wearable tables:** Tests explicitly populate and assert zero loss/mutation after `fitbit-air-reset` for:
  - `user_profile` (non-default calibrated `max_hr_bpm`, `default_rhr_bpm`, `default_sleep_need_min`)
  - `coach_goals`, `coach_plans`, `coach_constraints`, `coach_feed`, `coach_notes`
  - `api_usage_ledger` (budget cap rows preserved!)
  - `job_state`, `job_runs`
  - `journal_tags`
  - `journal_entries` (preserved by default)
- [ ] **Opt-in `--clear-journal`:** Passing `--clear-journal` deletes all rows in `journal_entries` while keeping all 10 rows in `journal_tags` intact.
- [ ] **Pre-flight OAuth check protects DB:** When Google OAuth is unconfigured or the token is missing/expired (`GoogleOAuthNotConfiguredError` / `GoogleAuthError`), `fitbit-air-reset` exits with code `3`, deletes **zero** rows, and creates **no** backup file.
- [ ] **Automatic pre-clear backup:** On a real DB file, `fitbit-air-reset` creates an online backup via `backup_sqlite` before clearing (unless `--no-backup` or `--dry-run`) containing the pre-clear data, and prints the backup path. If sync fails after clearing, `stderr` prints both the backup path and the resume `fitbit-air-sync --from ... --to ...` command.
- [ ] **`--dry-run` is strictly read-only:** Creates no backup, creates no DB file if missing, modifies zero rows in SQLite, prints would-clear counts per table, and runs dry-run sync (unless `--clear-only`).
- [ ] **`--clear-only`:** Clears wearable tables (and `journal_entries` if `--clear-journal`) without requiring Google OAuth or making any HTTP requests; rejects `--days`, `--from`, or `--to` with exit code `2`.
- [ ] **Fresh/empty DB safety:** Running `clear_wearable_data` / `fitbit-air-reset --clear-only` on a brand-new database with zero prior inserts (where `sqlite_sequence` does not yet exist) succeeds cleanly without `OperationalError`.
- [ ] **60-day strict Google Health mock test:** A test covering a 60-day backfill verifies strict Google Health v4 compliance using the strict filter grammar (`>=` and `<` only) and `CivilDateTime` rollup shape (`<= 14`-day chunks: 5 chunks for 60 days; 60 1-day `heart-rate` chunks), and verifies `google_health_sync_state` is updated cleanly afterward.
- [ ] **`fitbit-air-sync --days N`:** Supports `--days N` (positive int, mutually exclusive with `--from`), computes the inclusive `America/Chicago` window ending at `--to` (or today), and leaves default catch-up behavior unchanged when omitted.
- [ ] **No unintended scope creep:** `ios/`, `src/fitbit_air/migrations/`, `src/fitbit_air/jobs.py`, `src/fitbit_air/scoring.py`, `src/fitbit_air/api.py`, and `src/fitbit_air/google_health_client.py` are untouched; no secrets committed.
- [ ] **Docs updated:** `README.md` clearly explains in plain words how to switch from sample data to real Google Health history with `uv run fitbit-air-reset` (including `--days`, `--clear-journal`, `--dry-run`, `--clear-only`, backup location) and `uv run fitbit-air-sync --days N`.
- [ ] **Verification green:** `uv run pytest -q` passes with zero failures/skips in new tests, and GitHub Actions `test` and `build` checks are green.

---

## Out of Scope

- Updating `"Last synced"` (`job_state` / `FreshnessOut`) when running manual syncs (Slice 2).
- Automatic scheduled Google Health sync via LaunchAgent or in-server timer (Slice 3).
- Readiness / bedtime coach wording changes (Slice 4).
- Reviving PR #8 (coach keyboard dismiss) or any changes under `ios/`.
- Adding a new SQLite migration or `source` provenance column to daily tables.
- Exposing a destructive reset endpoint over HTTP (`api.py` stays read/normal-write only).
- Deleting or resetting `user_profile`, `coach_*`, `api_usage_ledger`, `job_state`, `job_runs`, or `journal_tags`.
- Weakening Google Health v4 filter/rollup validation or test mocks.
