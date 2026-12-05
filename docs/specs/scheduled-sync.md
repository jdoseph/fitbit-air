# Scheduled Google Health Sync (`scheduled-sync`)

**Product:** Fitbit Air (personal WHOOP + Google Health replacement for Joseph Do)
**Stack:** Python 3.13, FastAPI, SQLite (stdlib `sqlite3`, no ORM), `httpx`, `pytest`, `uv`
**Source of Truth:** `docs/ARCHITECTURE.md` (§1, §5, §6, §7 items 4–5)
**Branch:** `feature/scheduled-sync`

---

## Goal

Run Google Health API v4 syncs automatically on a daytime `America/Chicago` schedule while the existing macOS LaunchAgent server (`com.jdoseph.fitbitair.server` / `fitbit-air-serve`) is running, so wearable metrics and `"Last synced"` in `GET /today`, `GET /status`, and the iPhone app stay fresh without manual CLI runs—while preventing overlap with manual `fitbit-air-sync` invocations and keeping all tests strictly offline.

### Why this is needed

Currently:

1. `fitbit-air-serve` runs `JobRunner` + `SchedulerThread` with `build_default_registry()`, which only registers `sqlite_backup` (03:30 `America/Chicago`).
2. Google Health data only refreshes when Joseph manually runs `uv run fitbit-air-sync` in Terminal.
3. All required infrastructure is already in place:
   - `src/fitbit_air/jobs.py` already provides `ChicagoSchedule.every_n_hours(...)`, `JobRegistry`, `JobRunner` (startup/wake `catch_up` + `scheduled` ticks), `SchedulerThread`, and `record_job_run(...)`.
   - `003_local_server.sql` already supports `job_state` (`category = 'sync'`, nullable `next_scheduled_at`) and `job_runs` (`trigger IN ('scheduled', 'catch_up', 'manual')`).
   - `run_google_health_sync(..., record_job=False)` already supports letting `JobRunner` own `job_state` / `job_runs` persistence without double-logging, and `compute_freshness()` already prefers `category = 'sync'` rows for `"Last synced"`.
   - `scripts/launchd/com.jdoseph.fitbitair.server.plist.template` already starts `fitbit-air-serve --env-file ~/.config/fitbit-air/env` with jobs enabled.

Wiring `google_health_sync` into the server's `JobRegistry` + `SchedulerThread` (with env configuration, in-process + cross-process locking, and safe `GoogleAuthError` handling) fulfills `docs/ARCHITECTURE.md` §5 Slice 4 and §7 item 5 with zero new migrations, zero LaunchAgent plist changes, and zero iOS changes.

---

## Design & Contract

### Layout

```text
docs/specs/scheduled-sync.md          # This spec
.env.example                          # Document optional FITBIT_AIR_SYNC_INTERVAL_HOURS=2 (0 disables)
README.md                             # Document automatic scheduled sync, env config, overlap behavior, and launchctl restart
src/fitbit_air/
  config.py                           # Add DEFAULT_SYNC_INTERVAL_HOURS = 2 and sync_interval_hours() reader
  jobs.py                             # Add JobSkipped, "skipped" JobRunResult status, skip handling in JobRunner._execute(), clear_next_scheduled_at(), cap error [:500]
  google_health_sync.py               # Add SyncInProgressError, sync_lock_path(), acquire_sync_lock() (threading.Lock + fcntl.flock),
                                      #   clock-aware resolve_type_windows(), lock_wait_seconds on run_google_health_sync()/main(),
                                      #   report_sync_error() exit code 4, build_sync_schedule(), build_google_health_sync_job()
  server.py                           # Add build_server_registry(); wire into server.main() (disabled under --no-jobs); clear stale next_scheduled_at when disabled
tests/
  test_scheduled_sync.py              # New: offline unit + integration tests (fake clock, strict Google Health v4 mock, thread + subprocess locks)
  test_config_and_server.py           # Isolate Google OAuth / sync interval env vars in clean_env; test sync_interval_hours() & conditional server registration
```

**Explicitly untouched:** `ios/` (no iOS changes needed; `FreshnessInfo` already decodes `last_synced_at`), `src/fitbit_air/migrations/` (no new schema migration; migrations remain `003..007`), `scripts/` (existing LaunchAgent plist already runs `fitbit-air-serve --env-file ~/.config/fitbit-air/env` with jobs enabled), `src/fitbit_air/api.py`, `src/fitbit_air/db.py`, `src/fitbit_air/scoring.py`, `src/fitbit_air/models.py`, `src/fitbit_air/backup.py`, `src/fitbit_air/google_auth.py`, `src/fitbit_air/google_health_client.py`, `src/fitbit_air/google_health_db.py`, `src/fitbit_air/reset.py`, `src/fitbit_air/sleep_detail.py`, `src/fitbit_air/coach_*.py`, `src/fitbit_air/journal_*.py`.

---

### 1. Configuration & Schedule (`src/fitbit_air/config.py`, `.env.example`)

#### Environment variable

- **`FITBIT_AIR_SYNC_INTERVAL_HOURS`**
  - Default constant: `DEFAULT_SYNC_INTERVAL_HOURS = 2`.
  - Typed reader in `src/fitbit_air/config.py`:
    ```python
    DEFAULT_SYNC_INTERVAL_HOURS = 2

    def sync_interval_hours() -> int:
        """Scheduled Google Health sync interval in hours (0 disables automatic sync)."""
        return get_int("FITBIT_AIR_SYNC_INTERVAL_HOURS", DEFAULT_SYNC_INTERVAL_HOURS, minimum=0)
    ```
  - Parsing rules (matching existing `config.get_int` behavior):
    - Unset or blank (`""`) → `2`.
    - `"0"` → `0` (disables scheduled `google_health_sync`; `sqlite_backup` remains unaffected).
    - Positive integer `N >= 1` → `N`.
    - Negative integer (`"-1"`) or non-integer (`"abc"`, `"2.5"`) → falls back to default `2`.

#### Exact schedule chosen (per `docs/ARCHITECTURE.md` §5 & §7 item 5)

- Use the existing `ChicagoSchedule.every_n_hours(...)` in `America/Chicago` (DST-aware via `zoneinfo`):
  - **Window:** `07:00` through `21:00` inclusive (`start=datetime.time(7, 0)`, `end=datetime.time(21, 0)`), stepping by `interval_hours`.
  - **Default (`FITBIT_AIR_SYNC_INTERVAL_HOURS=2`):** 8 daytime slots per day — `07:00, 09:00, 11:00, 13:00, 15:00, 17:00, 19:00, 21:00` `America/Chicago` (all outside the 02:00 DST gap/fold).
  - **Other values:**
    - `1` → `07:00, 08:00, ..., 21:00` (15 slots/day)
    - `3` → `07:00, 10:00, 13:00, 16:00, 19:00` (5 slots/day)
    - `4` → `07:00, 11:00, 15:00, 19:00` (4 slots/day)
    - `>= 15` (e.g. `24`) → `07:00` only (once daily at 07:00 `America/Chicago`)
    - `0` → disabled (`build_sync_schedule(0)` returns `None`)
  - After `21:00`, the next slot wraps cleanly to `07:00` the next `America/Chicago` day.
  - While Joseph's Mac is asleep across one or more missed slots, `SchedulerThread` catches up **at most once** on wake (or server startup) with `trigger="catch_up"`, matching existing `JobRunner` behavior (no backlog replay).

#### `.env.example`

Add a commented optional entry under the existing `# Google Health import` block (matching `# FITBIT_AIR_GOOGLE_TOKEN_PATH` so `tests/test_config_and_server.py::test_env_example_has_placeholders_only` stays green without requiring secrets):

```bash
# Automatic Google Health sync interval in hours (07:00-21:00 America/Chicago, default 2; 0 disables).
# FITBIT_AIR_SYNC_INTERVAL_HOURS=2
```

---

### 2. Skip-Safe Job Execution & Schedule Cleanup (`src/fitbit_air/jobs.py`)

Because `003_local_server.sql` enforces `CHECK (status IN ('ok', 'error'))` on `job_runs` and `job_state.last_status` (and no schema migration is added), a skipped scheduled sync must **neither** record an `"error"` **nor** record an `"ok"` (which would falsely advance `last_success_at` / `"Last synced"`).

Add the following minimal, generic extensions to `src/fitbit_air/jobs.py`:

1. **`JobSkipped` exception:**
   ```python
   class JobSkipped(Exception):
       """Raised by a job handler to skip a run without recording an error or moving Last synced."""
   ```
2. **`JobRunResult.status`:**
   - Widen the in-memory `JobRunResult.status` type to `Literal["ok", "error", "skipped"]`.
   - Keep `record_job_run(..., status: Literal["ok", "error"], ...)` unchanged (SQLite only ever stores `"ok"` or `"error"`).
3. **`JobRunner._execute()` handling of `JobSkipped` and error truncation:**
   - Catch `JobSkipped as exc` **before** the generic `except Exception as exc`:
     - Do **not** insert any row into `job_runs`.
     - Do **not** modify `last_attempt_at`, `last_success_at`, `last_error_at`, `last_error`, or `last_status` in `job_state`.
     - When `trigger != "manual"`, advance `next_scheduled_at` on any existing `job_state` row only:
       ```sql
       UPDATE job_state SET next_scheduled_at = ? WHERE job_name = ?
       ```
       (If a row exists, this prevents the next 60s scheduler tick from immediately re-running right after an overlapping manual sync finishes and prevents false `STALE_OVERDUE` freshness. If no row exists yet, it is a 0-row no-op so no phantom `last_success_at = NULL` row is inserted.)
     - Log at `INFO`: `log.info("job %s skipped (%s)%s", job.name, trigger, f": {reason}" if reason else "")`.
     - Return `JobRunResult(job_name=job.name, trigger=trigger, status="skipped", started_at=format_utc_iso(started), finished_at=format_utc_iso(finished), detail=reason, error=None)`.
   - In the generic `except Exception as exc` handler:
     - Cap stored error string to 500 characters (`error = f"{type(exc).__name__}: {exc}"[:500]`), matching `_record_sync_job` in `google_health_sync.py`.
     - Continue delegating to `record_job_run(..., next_scheduled_at=job.schedule.next_slot_after(started))` so failed runs preserve `last_success_at`, record `last_status="error"`, advance `next_scheduled_at`, and never crash `SchedulerThread`.
4. **Helper `clear_next_scheduled_at(conn: sqlite3.Connection, job_name: str, *, commit: bool = True) -> None`:**
   - Executes `UPDATE job_state SET next_scheduled_at = NULL WHERE job_name = ?`.
   - Used by `server.main()` when scheduled sync is disabled (e.g. `FITBIT_AIR_SYNC_INTERVAL_HOURS=0`) so a previously stored `next_scheduled_at` does not become permanently stuck in `STALE_OVERDUE` once the job is no longer scheduled.
5. **`build_default_registry()` stays untouched:**
   - Continues returning `[SQLITE_BACKUP_JOB]` plus any jobs explicitly added via `register_default_job(...)`.
   - `google_health_sync` is **never** added to `_DEFAULT_JOBS` at import time, preserving zero import side effects and keeping `tests/test_jobs.py` and `tests/test_backup.py` 100% green and offline.

---

### 3. Sync Lock, Schedule Builder & Scheduled Job (`src/fitbit_air/google_health_sync.py`)

#### 3a. Dual-layer concurrency guard (process-level + cross-process)

Prevent concurrent overlap between scheduled runs inside `fitbit-air-serve`, manual `fitbit-air-sync` CLI runs, and in-process callers using **both**:

1. **Process-level lock:** module-level `_SYNC_LOCK = threading.Lock()`.
2. **Cross-process file lock:** stdlib POSIX `fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)` (works on both macOS and Linux CI with zero external dependencies, never holds a SQLite write lock across HTTP requests, and is automatically released by the OS kernel if a process crashes or is killed).

Public symbols and exact semantics:

- `DEFAULT_CLI_LOCK_WAIT_SECONDS = 10.0`
- `LOCK_POLL_INTERVAL_SECONDS = 0.05`
- `class SyncInProgressError(RuntimeError):` — raised when either lock cannot be acquired within `wait_seconds`.
- `def sync_lock_path(db_path: Path | str) -> Path | None:`
  - Returns `None` if `str(db_path) == ":memory:"`.
  - Otherwise resolves `resolved = Path(db_path).expanduser().resolve()` and returns `resolved.parent / f"{resolved.name}.sync.lock"` (e.g. `~/.local/share/fitbit-air/fitbit_air.db.sync.lock` — outside the git repo, outside the `backups/` directory, and canonicalized across symlinks/relative paths).
- `@contextmanager def acquire_sync_lock(db_path: Path | str, *, wait_seconds: float = 0.0, poll_interval: float = LOCK_POLL_INTERVAL_SECONDS) -> Iterator[Path | None]:`
  1. Compute `deadline = time.monotonic() + max(wait_seconds, 0.0)`.
  2. Acquire `_SYNC_LOCK`:
     - If `wait_seconds <= 0`: `_SYNC_LOCK.acquire(blocking=False)`.
     - Else: `_SYNC_LOCK.acquire(timeout=max(deadline - time.monotonic(), 0.0))`.
     - On failure: raise `SyncInProgressError("Another Google Health sync is already in progress.")`.
  3. Inside `try:` (guaranteeing `_SYNC_LOCK.release()` in `finally:`):
     - Resolve `lock_path = sync_lock_path(db_path)`.
     - If `lock_path is not None`:
       - `lock_path.parent.mkdir(parents=True, exist_ok=True)`
       - Open `lock_file = open(lock_path, "a+", encoding="utf-8")`. **Never unlink** the lock file on release (prevents the classic Unix `unlink` + `flock` inode race).
       - Loop calling `fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)`:
         - On success: mark locked and break.
         - On `BlockingIOError`: compute `remaining = deadline - time.monotonic()`. If `remaining <= 0`, close `lock_file` and raise `SyncInProgressError(f"Another Google Health sync is already in progress (lock: {lock_path}).")`. Otherwise `time.sleep(min(poll_interval, remaining))` (uses real `time.sleep`, **never** the HTTP-retry `sleep_fn`, so tests passing `sleep_fn=lambda _: None` never busy-spin).
     - `yield lock_path`
  4. In `finally:`:
     - If `lock_file` was locked, call `fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)`; always close `lock_file` if opened.
     - Always call `_SYNC_LOCK.release()`.

#### 3b. Integration into `run_google_health_sync(...)` and `fitbit-air-sync` CLI

- Add optional keyword-only parameter to `resolve_type_windows(...)`:
  - `clock: Clock | None = None`
  - `resolved_end = end_date or (now_utc(clock).astimezone(LOCAL_TZ).date() if clock is not None else _today_chicago())`
  - Preserves 100% compatibility when `clock is None` (existing `_today_chicago()` monkeypatches in `tests/test_reset_and_backfill.py` keep working), while making incremental scheduled syncs 100% deterministic under a fake clock!
- Add optional keyword-only parameter to `run_google_health_sync(...)`:
  - `lock_wait_seconds: float = 0.0` (default `0.0`: fail fast with `SyncInProgressError` for programmatic/scheduled callers; callers that want to wait pass a positive value).
- Execution order inside `run_google_health_sync(...)`:
  1. Validate `data_types` (`_resolve_types`) and obvious invalid explicit bounds (`if start_date is not None and end_date is not None and start_date > end_date: raise ValueError(...)`) **before** acquiring the lock or touching disk.
  2. Resolve `resolved_db = _resolve_db_path(db_path)`.
  3. **If `dry_run=True`:** do **not** acquire the sync lock (and do not create `.sync.lock` or any missing parent directory), preserving strict read-only `--dry-run` guarantees.
  4. **If `dry_run=False`:** enter `with acquire_sync_lock(resolved_db, wait_seconds=lock_wait_seconds):` wrapping `_open_connection`, `resolve_type_windows(..., clock=clock)`, sync execution, `sync.record_state(clock)`, and `_record_sync_job(...)`!
     - Because lock acquisition happens **outside** the `try ... except Exception: _record_sync_job(..., error=...)` block, a `SyncInProgressError` **never** records an error row in `job_runs` or mutates `job_state` / `"Last synced"`.
- Extract `_format_sync_detail(result: GoogleHealthSyncResult) -> str` so manual and scheduled runs emit identical `job_runs.detail` strings (`"YYYY-MM-DD..YYYY-MM-DD: status=ok, workouts=N"` or `"YYYY-MM-DD..YYYY-MM-DD: status=partial (K forbidden), workouts=N"`).
- **Manual CLI (`main(...)` & `report_sync_error(...)`):**
  - Add keyword-only parameter `lock_wait_seconds: float = DEFAULT_CLI_LOCK_WAIT_SECONDS` (`10.0`) to `main(...)` (default waits briefly up to 10 seconds so a manual run started during a quick 2–5s background sync transparently waits and succeeds; tests can pass a small value like `0.1` for fast timeout verification).
  - In `report_sync_error(prog, exc, token_path, what="sync")`:
    - When `isinstance(exc, SyncInProgressError)`: print to `stderr`:
      ```text
      {prog}: another Google Health sync is already in progress; try again in a moment.
      ```
      and return exit code **`4`** (distinct from `0` ok, `1` API/runtime error, `2` bad CLI args, `3` Google auth error).

#### 3c. Schedule & Job builders

Export in `src/fitbit_air/google_health_sync.py`:

- Constants:
  - `SYNC_JOB_NAME = "google_health_sync"` (already exported)
  - `SYNC_SCHEDULE_START = datetime.time(7, 0)`
  - `SYNC_SCHEDULE_END = datetime.time(21, 0)`
- `def build_sync_schedule(interval_hours: int | None = None) -> jobs.ChicagoSchedule | None:`
  - Resolves `hours = config.sync_interval_hours() if interval_hours is None else interval_hours`.
  - Returns `None` if `hours <= 0`.
  - Otherwise returns `jobs.ChicagoSchedule.every_n_hours(start=SYNC_SCHEDULE_START, end=SYNC_SCHEDULE_END, step_hours=hours)`.
- `def build_google_health_sync_job(*, interval_hours: int | None = None, token_path: Path | str | None = None, http_client: httpx.Client | None = None, sleep_fn: Callable[[float], None] = time.sleep) -> jobs.JobDefinition:`
  - Calls `schedule = build_sync_schedule(interval_hours)`; raises `ValueError` if `schedule is None`.
  - Returns `jobs.JobDefinition(name=SYNC_JOB_NAME, schedule=schedule, handler=_handler, category="sync")`.
  - Handler `_handler(ctx: jobs.JobContext) -> str`:
    1. Calls:
       ```python
       result = run_google_health_sync(
           ctx.db_path,
           start_date=None,
           end_date=None,
           dry_run=False,
           token_path=token_path,
           http_client=http_client,
           sleep_fn=sleep_fn,
           record_job=False,
           clock=lambda: ctx.now,
           lock_wait_seconds=0.0,
       )
       ```
       - **Incremental window:** `start_date=None, end_date=None` reuses the existing per-data-type cursor behavior in `resolve_type_windows` (`last_synced_date - 1d` overlap per type, or 14-day initial lookback when empty) with today's date derived from `ctx.now` in `America/Chicago`.
       - **Single job-history writer:** `record_job=False` ensures `JobRunner._execute()` is the sole writer to `job_state` and `job_runs` (via `jobs.record_job_run`), using `trigger="scheduled"` or `trigger="catch_up"`, `category="sync"`, and `next_scheduled_at=job.schedule.next_slot_after(started)`.
    2. Catches `SyncInProgressError as exc` and raises `jobs.JobSkipped(str(exc)) from exc` (so a scheduled tick colliding with a running manual sync skips cleanly without recording an error or moving `"Last synced"`).
    3. Lets `GoogleAuthError` (missing token `GoogleAuthRequiredError`, expired refresh token `GoogleTokenExpiredError`, unconfigured `GoogleOAuthNotConfiguredError`, all-403 `GoogleAuthError`) and API/network errors propagate to `JobRunner._execute()`, which records a single `status="error"` `job_runs` row with a plain human-readable message (no tokens/secrets), preserves `job_state.last_success_at` (`"Last synced"`), advances `next_scheduled_at`, and keeps `SchedulerThread` running.
    4. Returns `_format_sync_detail(result)` on success (including `status="partial"` when only a subset of scopes are 403, so `"Last synced"` updates with `"partial (N forbidden)"` noted in `detail`).

---

### 4. Conditional Server Registration (`src/fitbit_air/server.py`)

Add a dedicated, testable registry builder in `src/fitbit_air/server.py` and use it in `server.main()`:

```python
def build_server_registry(
    *,
    include_google_sync: bool | None = None,
    sync_interval_hours: int | None = None,
) -> JobRegistry:
```

Behavior:

1. Starts from `registry = build_default_registry()` (which always contains `sqlite_backup` plus any jobs added via `register_default_job(...)`).
2. Resolves `interval = config.sync_interval_hours() if sync_interval_hours is None else sync_interval_hours`.
3. If `interval <= 0`: logs at `INFO` that scheduled `google_health_sync` is disabled (`FITBIT_AIR_SYNC_INTERVAL_HOURS=0`) and returns `registry` unchanged.
4. Resolves `enabled = bool(google_auth.get_client_id() and google_auth.get_client_secret()) if include_google_sync is None else include_google_sync`.
   - **Why credentials-only (not `token_path.is_file()`):**
     - When `GOOGLE_OAUTH_CLIENT_ID` and `GOOGLE_OAUTH_CLIENT_SECRET` are unset (e.g. tests or a local Slice 3 install without Google Health), `google_health_sync` is **not** registered at all—zero network attempts, zero bogus error rows.
     - When credentials **are** set in `~/.config/fitbit-air/env`, registering `google_health_sync` immediately means: (a) if Joseph authorizes at `/auth/google/start` after starting the server, scheduled sync starts working at the next slot without a second server restart, and (b) if `google_tokens.json` is missing or deleted, the scheduled run fails fast locally (<1 ms, zero network) with a clear `GoogleAuthRequiredError` visible in `GET /status` rather than silently disappearing.
5. If `enabled` and no job named `SYNC_JOB_NAME` is already in `registry`: registers `build_google_health_sync_job(interval_hours=interval)` and logs at `INFO` the interval and `America/Chicago` slots.
6. In `server.main()`:
   - Under `--no-jobs`: neither `build_server_registry()` nor `SchedulerThread` is created, and `job_state` is untouched.
   - When `not args.no_jobs`:
     - Calls `registry = build_server_registry()`.
     - If `SYNC_JOB_NAME` is **not** in `registry`: calls `jobs.clear_next_scheduled_at(conn, SYNC_JOB_NAME)` so disabling scheduled sync cleans up any previously stored `next_scheduled_at` (preventing stale `STALE_OVERDUE` banners) while keeping `last_success_at` intact.
     - Runs `runner = JobRunner(db_path, registry)`, `scheduler = SchedulerThread(runner, interval=SCHEDULER_INTERVAL_SECONDS)`, `scheduler.tick("catch_up")`, `scheduler.start()`.

---

### 5. Documentation & Joseph's Deployment Steps (`README.md`)

Update the **Google Health Sync** section of `README.md` with a concise **Automatic scheduled sync** subsection explaining:

1. **Schedule & behavior:** While `fitbit-air-serve` (the Mac LaunchAgent `com.jdoseph.fitbitair.server`) is running without `--no-jobs` and `GOOGLE_OAUTH_CLIENT_ID` / `GOOGLE_OAUTH_CLIENT_SECRET` are set in `~/.config/fitbit-air/env`, `google_health_sync` runs automatically at `07:00, 09:00, 11:00, 13:00, 15:00, 17:00, 19:00, 21:00` `America/Chicago` (every 2 hours daytime), catches up once on startup or Mac wake after sleep, uses incremental per-type cursors, and updates `"Last synced"` in `GET /today`, `GET /status`, and the iPhone app.
2. **Configuration (`~/.config/fitbit-air/env`):**
   - `FITBIT_AIR_SYNC_INTERVAL_HOURS=2` (optional; default `2`, set `0` to disable automatic sync while keeping daily `sqlite_backup`).
3. **Overlap safety:** Running `uv run fitbit-air-sync` manually while a scheduled sync is running is safe—the manual CLI waits up to 10 seconds for the active sync to finish or exits with code `4` and a clear message; a scheduled tick firing while a manual sync is running skips cleanly without recording an error or changing `"Last synced"`.
4. **Expired token handling:** Weekly GCP Testing-mode token expiry records an error in `GET /status` without crashing the server or erasing the last successful `"Last synced"` timestamp; re-visit `http://127.0.0.1:8000/auth/google/start` on the Mac to resume (no server restart needed).
5. **What Joseph must do after pulling this change:**
   - Pull latest `main` and run `uv sync`.
   - (Optional) Add `FITBIT_AIR_SYNC_INTERVAL_HOURS=...` to `~/.config/fitbit-air/env` only if overriding the default `2` hours (or setting `0` to disable); no plist reinstall is needed.
   - Restart the existing LaunchAgent:
     ```bash
     launchctl kickstart -k gui/$(id -u)/com.jdoseph.fitbitair.server
     ```
   - Verify via `GET /status` (`google_health_sync` listed in `jobs` with `next_scheduled_at`) and `tail -n 30 ~/Library/Logs/fitbit-air/server.err.log`.

---

### 6. Offline Test Plan (`tests/test_scheduled_sync.py`, `tests/test_config_and_server.py`)

All tests must be **100% offline** (zero real network calls; use the strict Google Health v4 `MockTransport` from `tests/test_google_health_sync.py` enforcing `>=`/`<` filter grammar and `CivilDateTime` rollups, or a fail-fast mock transport where zero HTTP is expected), deterministic via a **fake clock**, and completely independent of `FITBIT_AIR_COACH_CLIENT`:

1. **Schedule math & config parsing:**
   - `config.sync_interval_hours()`: unset → `2`, `"0"` → `0`, `"4"` → `4`, `"-1"` → `2`, `"bogus"` → `2`.
   - `build_sync_schedule()`:
     - default (`2`) → `(07:00, 09:00, 11:00, 13:00, 15:00, 17:00, 19:00, 21:00)`
     - `1`, `3`, `4`, `24` (`(07:00,)`)
     - `0` and `-2` → `None`
     - `next_slot_after` across CST/CDT DST transitions and overnight `21:00 → 07:00` wrap.
2. **Conditional registration & `--no-jobs` isolation:**
   - `build_default_registry()` still contains only `sqlite_backup` (no import-time registration).
   - `build_server_registry()` registers `google_health_sync` (`category="sync"`) when OAuth credentials are configured and `interval > 0`; omits it when `FITBIT_AIR_SYNC_INTERVAL_HOURS=0` or when `GOOGLE_OAUTH_CLIENT_ID` / `GOOGLE_OAUTH_CLIENT_SECRET` is unset.
   - `server.main(["--env-file", ..., "--no-jobs"])` registers/runs zero jobs even when Google credentials + `interval > 0` are set.
   - `server.main(["--env-file", ...])` with `FITBIT_AIR_SYNC_INTERVAL_HOURS=0` clears an existing `google_health_sync.next_scheduled_at` to `NULL` while preserving `last_success_at`, preventing false `STALE_OVERDUE` in `GET /status`.
   - `tests/test_config_and_server.py`: `clean_env` clears `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, `FITBIT_AIR_GOOGLE_TOKEN_PATH`, and `FITBIT_AIR_SYNC_INTERVAL_HOURS` so developer shell variables never leak into server startup tests.
3. **Scheduled execution, incremental cursors & `GET /status` freshness:**
   - Fake clock starts at `2026-03-08 07:00 America/Chicago` (`2026-03-08T12:00:00Z`, CDT).
   - `scheduler.tick("catch_up")` runs `google_health_sync` once with `trigger="catch_up"` (using strict v4 mock transport), records exactly 1 `job_runs` row (no double-logging), sets `next_scheduled_at = 2026-03-08T14:00:00Z` (`09:00 CDT`), and updates `GET /status` (`freshness.last_synced_at == "2026-03-08T12:00:00Z"`, `is_stale is False`, `google_health_sync` present in `jobs`) and `GET /today`.
   - Advancing to `08:59 CDT` → `scheduler.tick("scheduled") == []`.
   - Advancing to `09:00 CDT` → `scheduler.tick("scheduled")` runs with `trigger="scheduled"`, uses incremental per-type cursor window (`2026-03-07..2026-03-08`, 1-day overlap rather than 14-day initial lookback), appends a 2nd `job_runs` row, and advances `freshness.last_synced_at` in `GET /status` to `"2026-03-08T14:00:00Z"` and `next_scheduled_at` to `"2026-03-08T16:00:00Z"`.
   - Partial-scope 403 on a scheduled run records `status="ok"` with `"partial"` in `detail` and updates `"Last synced"`.
4. **Process-level lock (`threading.Lock`) prevents concurrent overlap:**
   - Thread 1 enters a sync whose mock transport signals an `Event` and blocks on a release `Event`.
   - While Thread 1 holds the lock:
     - A scheduled `JobRunner.run_due_jobs("scheduled")` returns `[JobRunResult(..., status="skipped")]`, makes zero HTTP requests, inserts zero `job_runs` rows, records no error, leaves `last_success_at` untouched, and advances `next_scheduled_at` on an existing `job_state` row.
     - A concurrent `run_google_health_sync(..., lock_wait_seconds=0.0)` raises `SyncInProgressError` without inserting an error row in `job_runs`.
     - A concurrent `run_google_health_sync(..., lock_wait_seconds=2.0)` waits until Thread 1 releases and then completes cleanly with zero overlapping HTTP execution (verified via an active-in-flight counter never exceeding `1`).
5. **Cross-process lock (`fcntl.flock`) prevents CLI/server overlap:**
   - Spawn a child Python subprocess (`sys.executable`) that acquires `acquire_sync_lock(db_path)` (holding `flock` on `<db_path>.sync.lock`), signals readiness on `stdout`, and blocks waiting for `stdin` EOF.
   - While child holds the lock:
     - Parent's scheduled `JobRunner.run_due_jobs("scheduled")` returns `status="skipped"`, makes zero HTTP requests, records no error in `job_runs` / `job_state`, and leaves `"Last synced"` untouched.
     - Parent's manual `ghsync.main([...], lock_wait_seconds=0.1)` exits with code `4`, prints `"already in progress"` to `stderr`, makes zero HTTP requests, and records no error in `job_runs` / `job_state`.
   - When child releases the lock mid-wait (before timeout): parent's manual `ghsync.main([...], lock_wait_seconds=2.0)` waits, acquires the lock, runs cleanly, and exits with code `0`.
   - `dry_run=True` on a nonexistent path creates neither the DB nor `.sync.lock`.
6. **Auth error path (`GoogleAuthError`):**
   - Start from a DB with a prior successful sync (`last_success_at = T1`).
   - Test missing token (`GoogleAuthRequiredError`), expired refresh token (`HTTP 400 invalid_grant` → `GoogleTokenExpiredError`), and all-403 (`GoogleAuthError`) during a scheduled tick:
     - `scheduler.tick("scheduled")` does **not** raise or crash.
     - `job_runs` gets a `("scheduled", "error")` row with a plain human-readable error mentioning re-authorization (`/auth/google/start`) and containing zero token strings.
     - `job_state` has `last_status="error"`, `last_error_at`, `last_error`, `next_scheduled_at` advanced, and `last_success_at == T1` preserved.
     - `GET /status` and `GET /today` still return `freshness.last_synced_at == T1`.
     - Sibling job (`sqlite_backup`) still runs on the same runner, and restoring a valid token allows the next scheduled tick to succeed (`last_status="ok"`) and update `"Last synced"`.

---

## Out of Scope

- Readiness or bedtime coach wording fixes.
- PR #8 keyboard dismiss fix or any changes under `ios/`.
- Backfill/reset (`fitbit-air-reset` / `src/fitbit_air/reset.py`) changes.
- Any SQLite schema migration (`src/fitbit_air/migrations/` stays unchanged at `003..007`).
- Modifying LaunchAgent plists or install scripts (`scripts/`).
- Adding an HTTP endpoint to trigger Google Health sync from the iPhone app, or Google Health webhooks.
- Changing `compute_freshness()` staleness thresholds or user-facing stale copy.
- Scheduling Coach feed generation jobs (separate slice).

---

## Acceptance Checklist

Every item below must be verified by an independent reviewer against the diff before approval:

- [ ] **1. Env configuration (`FITBIT_AIR_SYNC_INTERVAL_HOURS`):** `src/fitbit_air/config.py` exports `DEFAULT_SYNC_INTERVAL_HOURS = 2` and `sync_interval_hours()` (`0` disables; unset/blank/negative/non-int falls back to `2`). `.env.example` documents `# FITBIT_AIR_SYNC_INTERVAL_HOURS=2` without breaking `test_env_example_has_placeholders_only`.
- [ ] **2. Exact daytime `America/Chicago` schedule:** `build_sync_schedule()` uses `ChicagoSchedule.every_n_hours(start=time(7, 0), end=time(21, 0), step_hours=interval)`—yielding `07:00, 09:00, 11:00, 13:00, 15:00, 17:00, 19:00, 21:00` by default, `07:00` daily for `interval >= 15` (e.g. `24`), and `None` for `interval <= 0`—verified across CST/CDT DST transitions and overnight wrap.
- [ ] **3. Safe registration & `--no-jobs` / test isolation:** `google_health_sync` never auto-registers at import time and `build_default_registry()` remains untouched (`[sqlite_backup]` + explicit `_DEFAULT_JOBS`). `server.build_server_registry()` registers `google_health_sync` only when `interval > 0` and Google OAuth credentials (`GOOGLE_OAUTH_CLIENT_ID` & `GOOGLE_OAUTH_CLIENT_SECRET`) are set (or explicit override). `--no-jobs` disables all jobs without mutating `job_state`. When scheduled sync is disabled on a normal server start, any stale `next_scheduled_at` on `google_health_sync` is cleared while keeping `last_success_at`.
- [ ] **4. Incremental scheduled runs via `record_job_run`:** Scheduled runs use `trigger="scheduled"` on regular ticks and `trigger="catch_up"` on startup/wake, call `run_google_health_sync(..., start_date=None, end_date=None, record_job=False, clock=lambda: ctx.now, lock_wait_seconds=0.0)` so per-type cursors drive incremental catch-up (`last_synced_date - 1d`, or 14-day initial lookback) with `clock`-derived Chicago dates, and record **exactly one** `job_runs` row per run via `JobRunner._execute()` → `jobs.record_job_run()`.
- [ ] **5. `GET /status` and `GET /today` freshness end-to-end:** Offline fake-clock test with strict Google Health v4 mock proves scheduled `catch_up` and `scheduled` runs update `job_state`, `job_runs`, `GET /status` (`jobs` entry with `next_scheduled_at` + `freshness.last_synced_at`), and `GET /today` (`is_stale is False`), including partial-scope 403 runs.
- [ ] **6. Process-level lock (`threading.Lock`) prevents overlap:** Concurrent in-process threads cannot execute overlapping syncs. A scheduled run encountering contention raises `JobSkipped` and returns `status="skipped"` without inserting a `job_runs` row, recording an error, or moving `"Last synced"` (while advancing `next_scheduled_at` on any existing `job_state` row). A waiting caller (`lock_wait_seconds > 0`) runs sequentially after release with peak concurrency `<= 1`.
- [ ] **7. Cross-process lock (`fcntl.flock`) prevents CLI/server overlap:** Real subprocess test proves `<resolved_db_path>.sync.lock` prevents overlap between separate processes. While held by another process: a scheduled run skips cleanly with zero HTTP calls and zero error rows; manual `fitbit-air-sync` waits up to `lock_wait_seconds` (default `10.0s` in CLI) and either completes cleanly (exit `0`) once released or exits with code `4` and a clear `stderr` message without recording an error or moving `"Last synced"`. `dry_run=True` never creates `.sync.lock`.
- [ ] **8. `GoogleAuthError` handled cleanly without crashing scheduler:** Missing token (`GoogleAuthRequiredError`), expired refresh token (`GoogleTokenExpiredError`), and all-403 (`GoogleAuthError`) during a scheduled run record one `status="error"` `job_runs` row with a plain human-readable message (no tokens/secrets), preserve prior `last_success_at` / `"Last synced"` in `GET /status` and `GET /today`, advance `next_scheduled_at`, do not crash `SchedulerThread` or block `sqlite_backup`, and recover automatically once tokens are restored.
- [ ] **9. Strict offline tests (no network, fake clock):** `tests/test_scheduled_sync.py` and `tests/test_config_and_server.py` run 100% offline with strict Google Health v4 filter/rollup mocks, fake clocks, and isolated env fixtures (independent of `FITBIT_AIR_COACH_CLIENT`).
- [ ] **10. Docs & Joseph's rollout steps:** `README.md` clearly documents the `07:00–21:00` every-2h schedule, `FITBIT_AIR_SYNC_INTERVAL_HOURS` in `~/.config/fitbit-air/env`, overlap behavior, expired-token recovery, and restarting the LaunchAgent via `launchctl kickstart -k gui/$(id -u)/com.jdoseph.fitbitair.server`.
- [ ] **11. No unintended scope creep:** `ios/`, `src/fitbit_air/migrations/`, `scripts/`, `src/fitbit_air/api.py`, `src/fitbit_air/db.py`, `src/fitbit_air/scoring.py`, `src/fitbit_air/models.py`, `src/fitbit_air/backup.py`, `src/fitbit_air/google_auth.py`, `src/fitbit_air/google_health_client.py`, `src/fitbit_air/google_health_db.py`, `src/fitbit_air/reset.py`, `src/fitbit_air/sleep_detail.py`, `src/fitbit_air/coach_*.py`, and `src/fitbit_air/journal_*.py` are untouched; no secrets committed.
- [ ] **12. Verification green:** `uv run pytest -q` passes with zero failures/skips in new tests, and GitHub Actions checks are green.
