# Slice 03 — Local Server, Tailscale HTTPS, Job Runner, Profile & Backups

**Product:** Fitbit Air (personal WHOOP + Google Health replacement for Joseph Do)
**Host & Stack:** macOS LaunchAgent (`launchd`), Python 3.13, FastAPI, Uvicorn, stdlib `sqlite3` / `zoneinfo` / `secrets`, Tailscale Personal (`tailscale serve` HTTPS), SwiftUI iOS 17+ (`FitbitAir`)
**Source of Truth:** `docs/ARCHITECTURE.md` §5 (Slice 3), §6, §7 (items 2, 5, 9)

## Goal

Turn the Slice 1/2 local prototype into an always-ready personal backend running on Joseph's Mac on login (`127.0.0.1` only), reachable securely from iPhone at home and away via `tailscale serve` HTTPS with bearer token authentication, standardized on `America/Chicago` time. Add additive SQLite migrations, a generic wake-tolerant job runner with catch-up on startup/wake, automated local SQLite backups outside the repo, `GET`/`PUT /profile` calibration endpoints wired into iOS Settings, and "Last synced …" / stale-data states in both the API and iPhone app.

## Non-goals

Explicitly out of scope for Slice 3 (and owned by other parallel slices):
- **Google Health OAuth / import jobs** or any external API sync (Slice 4)
- **Sleep stages, SpO2, skin temp, respiratory rate, or vitals alerts** (Slice 4/5)
- **Claude coach agent, coach feed, memory, usage ledger, or rubric evals** (Slice 6/8)
- **Strava** integration (parked) or **HealthKit** (Slice 16)
- **Paid hosting, Docker, reverse proxies other than Tailscale Serve, or Tailscale Funnel (public internet exposure)**
- **macOS Keychain / iOS Keychain entitlements** or paid Apple Developer capabilities
- **Multi-user auth, OAuth/JWT, or TLS certificate pinning**
- **Rebuilding `TodayView` layout** or adding new tabs/screens/charts

## Layout

Parallel-safety rule: Slices 4 and 6 are being built concurrently. Keep new logic in Slice 3-owned files; make only minimal, localized edits to shared files (no reformatting); leave `ios/project.yml`, `ios/FitbitAir/FitbitAirApp.swift`, and `.github/workflows/{ci,ios}.yml` untouched.

```text
.env.example                                              # New: placeholder env template (zero secrets)
.gitignore                                                # Localized edit: add `!.env.example` under `.env.*`
pyproject.toml                                            # Localized edit: add `fitbit-air-serve` console script (zero new deps)
README.md                                                 # Localized edit: add Slice 3 Mac server + Tailscale section
docs/specs/slice-03-local-server.md                       # This spec
scripts/
  launchd/
    com.jdoseph.fitbitair.server.plist.template           # New: LaunchAgent plist template
  install-launchagent.sh                                  # New: idempotent macOS LaunchAgent + env/token setup
  uninstall-launchagent.sh                                # New: unload & remove plist (preserves DB/backups/env)
src/fitbit_air/
  migrations/
    __init__.py                                           # New: additive SQL migrator (`apply_migrations`)
    003_local_server.sql                                  # New: `job_state` & `job_runs` tables
  timeutil.py                                             # New: `America/Chicago` zoneinfo clock & UTC ISO helpers
  config.py                                               # New: stdlib env-file loader & typed config readers
  auth.py                                                 # New: FastAPI bearer token dependency (`require_bearer_token`)
  jobs.py                                                 # New: generic job registry, Chicago schedules, catch-up runner
  backup.py                                               # New: SQLite online backup (`conn.backup`) + retention + built-in job
  server.py                                               # New: `fitbit-air-serve` CLI (env load, catch-up, scheduler loop, uvicorn)
  db.py                                                   # Localized edit ONLY: invoke `apply_migrations(conn)` in `init_db`
  models.py                                               # Localized edit: add `FreshnessOut`, `ProfileOut`, `ProfileUpdate`, `JobStatusOut`, `StatusResponse`, optional `TodayResponse.freshness`
  api.py                                                  # Localized edit: `/health`, bearer auth, Chicago `_today()`, `/profile`, `/status`, `freshness` on `/today`
tests/
  test_api.py                                             # Localized edit: send bearer header; verify `freshness` & worked-example fields
  test_auth_and_profile.py                                # New: 401/200 auth, `/health`, `GET`/`PUT /profile` validation & scoring impact
  test_timezone.py                                        # New: frozen UTC times verifying `America/Chicago` "today" across midnight & DST
  test_migrations.py                                      # New: additive migrator idempotence & `schema_migrations` tracking
  test_jobs.py                                            # New: registry, Chicago schedule slots, fake-clock catch-up & wake recovery
  test_backup.py                                          # New: `conn.backup()` consistency, Chicago filenames, temp-dir retention
ios/
  FitbitAir/
    FreshnessFormatter.swift                              # New: pure relative "Last synced …" & stale banner logic
    ProfileValidation.swift                               # New: pure profile field parser/validator
    Models.swift                                          # Localized edit: `FreshnessInfo`, `UserProfilePayload`, optional `TodayResponse.freshness`
    TodayClient.swift                                     # Localized edit: `Authorization: Bearer` header builder, 401 message, `ProfileFetching`
    TodayViewModel.swift                                  # Localized edit: pass token, track `lastFetchedAt` (injectable clock)
    TodayView.swift                                       # Localized edit: `@AppStorage("backendAPIToken")`, freshness row, stale banner
    SettingsSheet.swift                                   # Localized edit: API token field + 3 profile calibration fields + save flow
  FitbitAirTests/
    TodayViewModelTests.swift                             # Localized edit: update stub signature for `token`
    Slice03Tests.swift                                    # New: bearer header, profile validation, last-synced formatting, stale banner (zero network)
```

## Auth & config

### Environment file & `.env.example`
- Live runtime config lives **outside the repo** at `~/.config/fitbit-air/env` (`chmod 600`), never committed.
- Committed `.env.example` contains placeholder keys only (add `!.env.example` directly after `.env.*` in `.gitignore`):
  ```dotenv
  FITBIT_AIR_DB=~/.local/share/fitbit-air/fitbit_air.db
  FITBIT_AIR_API_TOKEN=replace-with-token-generated-by-install-script
  FITBIT_AIR_BACKUP_DIR=~/.local/share/fitbit-air/backups
  FITBIT_AIR_BACKUP_RETENTION=14
  FITBIT_AIR_HOST=127.0.0.1
  FITBIT_AIR_PORT=8000
  FITBIT_AIR_STALE_HOURS=4
  ```
- `src/fitbit_air/config.py` implements a stdlib-only `load_env_file(path)` called by `fitbit-air-serve` (NOT on module import, so `pytest` never picks up a developer's personal `~/.config/fitbit-air/env`). Existing `os.environ` values take precedence over the file; `~` is expanded on path variables.

### Bearer token authentication (`src/fitbit_air/auth.py`)
- **Unauthenticated liveness route:** `GET /health` -> `200 OK` `{"status": "ok"}`. Exposes zero health data, zero DB queries, and zero secrets so `launchd` and Joseph can `curl http://127.0.0.1:8000/health` locally.
- **All other API routes** (`GET /today`, `GET /profile`, `PUT /profile`, `GET /status`, and future slices' routes) depend on `require_bearer_token`:
  - Reads `FITBIT_AIR_API_TOKEN` per request (stripped).
  - **Fail-closed:** if `FITBIT_AIR_API_TOKEN` is unset or empty, return HTTP `401` (`WWW-Authenticate: Bearer`) — never leave routes open by accident.
  - Parses `Authorization: Bearer <token>` (case-insensitive scheme `bearer`, non-empty token) and compares via `hmac.compare_digest`.
  - Missing header, malformed scheme, or mismatched token -> HTTP `401` with header `WWW-Authenticate: Bearer`.
- Token generation: `scripts/install-launchagent.sh` generates the token locally via `secrets.token_urlsafe(32)` and writes it only to `~/.config/fitbit-air/env` (keychain-free). Never log the token.

## Launchd & install

### CLI entry point (`fitbit-air-serve`)
- Registered in `pyproject.toml`: `[project.scripts]` -> `fitbit-air-serve = "fitbit_air.server:main"`.
- Flags: `--env-file PATH` (default `$FITBIT_AIR_ENV_FILE` or `~/.config/fitbit-air/env`), `--host` (default `$FITBIT_AIR_HOST` or `127.0.0.1`), `--port` (default `$FITBIT_AIR_PORT` or `8000`), `--no-jobs` (optional debug toggle).
- Startup flow: load env file -> fail fast with actionable error if `FITBIT_AIR_API_TOKEN` is blank -> initialize/migrate SQLite DB -> build default job registry -> run immediate catch-up (`runner.run_due_jobs(trigger="catch_up")`) -> start background daemon thread ticking every 60 seconds (checking `now >= next_scheduled_at` so wake-from-sleep triggers catch-up even without process restart) -> serve `fitbit_air.api:app` via `uvicorn.run(..., host=host, port=port)` bound strictly to `127.0.0.1` by default -> stop scheduler cleanly on shutdown.

### LaunchAgent plist (`scripts/launchd/com.jdoseph.fitbitair.server.plist.template`)
- Label: `com.jdoseph.fitbitair.server`, installed to `~/Library/LaunchAgents/com.jdoseph.fitbitair.server.plist`.
- Keys: `RunAtLoad = true`, `KeepAlive = true`, `ThrottleInterval = 10`, `WorkingDirectory = __REPO_DIR__`, `StandardOutPath = __LOG_DIR__/server.out.log`, `StandardErrorPath = __LOG_DIR__/server.err.log` (where `__LOG_DIR__` is `$HOME/Library/Logs/fitbit-air`).
- **`ProgramArguments` (venv-safe on macOS):** `launchd` runs with a minimal `PATH` that excludes `uv` (`~/.local/bin`, `/opt/homebrew/bin`). Invoke the `uv sync` venv console script directly by absolute path so it works reliably on login without `uv` on `PATH`:
  ```xml
  <key>ProgramArguments</key>
  <array>
    <string>__VENV_BIN__/fitbit-air-serve</string>
    <string>--env-file</string>
    <string>__ENV_FILE__</string>
  </array>
  ```
- Zero secrets appear in the plist.

### Scripts (`scripts/install-launchagent.sh`, `scripts/uninstall-launchagent.sh`)
- `install-launchagent.sh`: verifies `<repo>/.venv/bin/fitbit-air-serve` exists (instructing `uv sync` if missing); creates `~/.config/fitbit-air`, `~/.local/share/fitbit-air/backups`, and `~/Library/Logs/fitbit-air`; creates `~/.config/fitbit-air/env` (`chmod 600`) with a generated `secrets.token_urlsafe(32)` token **only if the file does not already exist** (idempotent — preserves existing token/settings on re-run); renders the plist template to `~/Library/LaunchAgents/`; on macOS runs `launchctl bootout` (ignoring not-loaded) then `launchctl bootstrap gui/$(id -u)` + `launchctl kickstart -k`; prints verification commands and next steps (without printing the raw token into shell history logs unnecessarily — prints `grep FITBIT_AIR_API_TOKEN ~/.config/fitbit-air/env`).
- `uninstall-launchagent.sh`: boots out `com.jdoseph.fitbitair.server`, removes the plist file, leaves `~/.config/fitbit-air/env`, DB, and backups intact (prints their paths + `tailscale serve reset` reminder).

## Tailscale + ATS decision

### One-time Tailscale Serve HTTPS setup
1. Install **Tailscale** (free **Personal** plan) on Joseph's Mac and iPhone; sign into the **same Tailscale account** on both devices.
2. Open the **Tailscale Admin Console -> DNS** (`https://login.tailscale.com/admin/dns`):
   - Confirm **MagicDNS** is **enabled**.
   - **Explicitly enable HTTPS Certificates** (**HTTPS Certificates -> Enable HTTPS**) so Tailscale provisions trusted Let's Encrypt TLS certificates for `*.ts.net` nodes.
3. On the Mac, proxy HTTPS on the tailnet to the loopback-only backend:
   ```bash
   tailscale serve --bg http://127.0.0.1:8000
   tailscale serve status
   ```
   (If the macOS GUI app CLI is not on `PATH`, use `/Applications/Tailscale.app/Contents/MacOS/Tailscale serve --bg http://127.0.0.1:8000`.)
4. The backend is now reachable exclusively inside Joseph's private tailnet at `https://<mac-name>.<tailnet-name>.ts.net` (do **not** enable Tailscale Funnel).

### iOS App Transport Security (ATS) finding & decision
- **`*.ts.net` over plain HTTP is blocked by ATS:** iOS ATS enforces HTTPS for public-style domains, and `*.ts.net` is a public DNS suffix (not `.local`).
- **`100.x.y.z` over plain HTTP is unreliable on iOS 17+:** `ios/project.yml` already sets `NSAllowsLocalNetworking = true`, which covers unqualified hosts (`localhost`), `.local` Bonjour names, and RFC 1918 LAN IP literals (`192.168.0.0/16`, `10.0.0.0/8`, `172.16.0.0/12`). However, Tailscale assigns addresses from `100.64.0.0/10` — IANA **Shared Address Space / CGNAT (RFC 6598)**, not RFC 1918 — and iOS 17 tightened ATS handling of raw IP addresses, so `100.64.0.0/10` may **not** be treated as local networking. Do **not** rely on `http://100.x.y.z` or `http://*.ts.net`.
- **Decision:** **`tailscale serve` HTTPS** (`https://<mac>.<tailnet>.ts.net`) is the supported phone path, both at home and away. Keep `ios/project.yml` ATS settings unchanged (`NSAllowsLocalNetworking: true` only; **never** add `NSAllowsArbitraryLoads` or weaken ATS). Plain `http://192.168.x.x:8000` (with manual `--host 0.0.0.0`) remains a home-Wi-Fi fallback only.
- **Sources:**
  - Tailscale Serve (automatic HTTPS): https://tailscale.com/kb/1312/serve
  - Tailscale Enabling HTTPS Certificates: https://tailscale.com/kb/1153/enabling-https
  - Tailscale `100.x` CGNAT addresses: https://tailscale.com/kb/1015/100.x-addresses
  - IETF RFC 6598 (`100.64.0.0/10` Shared Address Space): https://datatracker.ietf.org/doc/html/rfc6598
  - Apple Developer Docs — `NSAllowsLocalNetworking`: https://developer.apple.com/documentation/bundleresources/information-property-list/nsapptransportsecurity/nsallowslocalnetworking
  - Apple Developer Docs — Preventing Insecure Network Connections (ATS): https://developer.apple.com/documentation/security/preventing-insecure-network-connections

## Job runner & catch-up

### Additive SQLite migration (`src/fitbit_air/migrations/`)
- `migrations/__init__.py` exports `apply_migrations(conn)`: creates `schema_migrations(version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)` if absent, iterates `sorted(Path(__file__).parent.glob("*.sql"))`, skips already-recorded versions, executes unapplied SQL files, and records each version with a UTC ISO-8601 timestamp.
- `db.py` calls `apply_migrations(conn)` inside `init_db(conn)` (which `get_connection` already calls) without altering existing Slice 1 `CREATE TABLE IF NOT EXISTS` statements. Future slices drop `004_*.sql`, `006_*.sql` alongside `003_local_server.sql`.
- `src/fitbit_air/migrations/003_local_server.sql` (idempotent, new tables only):
  ```sql
  CREATE TABLE IF NOT EXISTS job_state (
      job_name          TEXT PRIMARY KEY,
      category          TEXT NOT NULL DEFAULT 'maintenance' CHECK (category IN ('sync', 'maintenance', 'coach')),
      last_attempt_at   TEXT NULL,
      last_success_at   TEXT NULL,
      last_error_at     TEXT NULL,
      last_error        TEXT NULL,
      last_status       TEXT NULL CHECK (last_status IN ('ok', 'error')),
      next_scheduled_at TEXT NULL
  );

  CREATE TABLE IF NOT EXISTS job_runs (
      id          INTEGER PRIMARY KEY AUTOINCREMENT,
      job_name    TEXT NOT NULL,
      trigger     TEXT NOT NULL CHECK (trigger IN ('scheduled', 'catch_up', 'manual')),
      started_at  TEXT NOT NULL,
      finished_at TEXT NULL,
      status      TEXT NOT NULL CHECK (status IN ('ok', 'error')),
      error       TEXT NULL,
      detail      TEXT NULL
  );

  CREATE INDEX IF NOT EXISTS idx_job_runs_name_started
      ON job_runs (job_name, started_at DESC);
  ```
- All persisted timestamps are UTC whole-second ISO-8601 (`YYYY-MM-DDTHH:MM:SSZ`) for exact SQLite lexicographic ordering and clean Swift `ISO8601DateFormatter` decoding.

### Registry, schedules & catch-up (`src/fitbit_air/jobs.py`)
- **`ChicagoSchedule`:** sorted `times: tuple[time, ...]` evaluated in `ZoneInfo("America/Chicago")`, with constructor `ChicagoSchedule.every_n_hours(start=time(7, 0), end=time(21, 0), step_hours=2)` so Slice 4's `07:00` + every-2-hours daytime cadence (§7 item 5) plugs in directly. Methods: `next_slot_after(utc_dt) -> datetime` (UTC) and `latest_slot_at_or_before(utc_dt) -> datetime` (UTC).
- **`JobDefinition`:** `name: str`, `schedule: ChicagoSchedule`, `handler: Callable[[JobContext], str | None]`, `category: Literal["sync", "maintenance", "coach"] = "maintenance"`.
- **`JobRegistry` & extension hook:** `register(job: JobDefinition)` (rejects duplicate names), `list_jobs()`, and module-level `register_default_job(job)` / `build_default_registry()` so Slice 4 (`google_health_sync`) and Slice 6 (`coach_morning_brief`) register without editing runner internals. Slice 3 registers **only** `sqlite_backup` (do NOT implement sync or coach job bodies).
- **`JobRunner(db_path, registry, clock=now_utc)`:**
  - `is_due(job, state, now)`: due when `state is None` (never attempted — runs once on first start), or `state.next_scheduled_at` is set and `now >= parse_utc_iso(state.next_scheduled_at)`, or `state.next_scheduled_at is None` and `now >= job.schedule.next_slot_after(parse_utc_iso(state.last_attempt_at))`.
  - `run_due_jobs(trigger="catch_up" | "scheduled")`: runs each due job **at most once** per call (no backlog storm after multi-day sleep), inserts a row in `job_runs`, and upserts `job_state`:
    - On success: updates `last_attempt_at`, `last_success_at`, `last_status = "ok"`, `next_scheduled_at = schedule.next_slot_after(now)` (preserves historical `last_error_at`).
    - On exception: catches and logs error, updates `last_attempt_at`, `last_error_at`, `last_error`, `last_status = "error"`, `next_scheduled_at = schedule.next_slot_after(now)` (preserves `last_success_at` and never crashes the server or blocks subsequent jobs).
  - `run_job(name, trigger="manual")`: executes a single registered job on demand.

## Timezone

- `src/fitbit_air/timeutil.py` defines `APP_TIMEZONE_NAME = "America/Chicago"` and `APP_TZ = ZoneInfo("America/Chicago")`, plus `now_utc(clock)`, `now_chicago(clock)`, `today_chicago(clock)`, `format_utc_iso(dt)`, and `parse_utc_iso(s)`.
- Every time-sensitive operation in Slice 3 uses `APP_TZ` and **never** the host's local `TZ` (`date.today()` / naive `datetime.now()`):
  1. `GET /today` when `?date` is omitted (`api._today()` delegates to `today_chicago()`).
  2. `ChicagoSchedule` slot resolution (including CST/CDT transitions via `ZoneInfo`).
  3. SQLite backup filenames.
- `api.py` keeps `_today()` (or injectable clock helper) easily monkeypatchable for deterministic frozen-UTC tests.

## Profile API

`user_profile` (`id = 1`) already has `name`, `max_hr_bpm`, `default_rhr_bpm`, and `default_sleep_need_min` — **no table rewrite**. Both endpoints require bearer auth:

- **`GET /profile`** -> `200 OK` (`ProfileOut`):
  ```json
  {"name": "Joseph Do", "max_hr_bpm": 190, "default_rhr_bpm": 55.0, "default_sleep_need_min": 480}
  ```
- **`PUT /profile`** (`ProfileUpdate`) -> `200 OK` (`ProfileOut`) or `422 Unprocessable Entity`:
  - Fields: `max_hr_bpm: int`, `default_rhr_bpm: float`, `default_sleep_need_min: int`, optional `name: str | None = None` (omitting `name` preserves the existing stored name; if provided, must be non-empty after stripping).
  - Validation: `max_hr_bpm > 0`, `default_rhr_bpm > 0` (and finite), `default_rhr_bpm < max_hr_bpm`, `default_sleep_need_min > 0`.
  - Persists via existing `db.upsert_user_profile(...)`. Subsequent `GET /today` calls immediately use the new calibration (sleep need fallback and TRIMP HR reserve).

## Last-synced contract

- Freshness computation (`compute_freshness(conn, now=None, stale_threshold_hours=None)` in `jobs.py`):
  - Threshold: `FITBIT_AIR_STALE_HOURS` (default `4`, integer `>= 1`).
  - `last_synced_at`: most recent `last_success_at` among `"sync"`-category jobs if any exist (Slice 4+), otherwise most recent `last_success_at` across all rows in `job_state` (`None` if no job has ever succeeded).
  - `is_stale` / `stale_reason` (evaluated in order):
    1. `last_synced_at is None` -> `is_stale = True`, `"No successful sync job recorded yet."`
    2. Any job in `job_state` has `next_scheduled_at` earlier than `now` -> `is_stale = True`, `"A scheduled job run is overdue (computer may have been asleep)."`
    3. `(now - last_synced_at) > timedelta(hours=stale_threshold_hours)` -> `is_stale = True`, `"Last successful sync was more than <N> hours ago."`
    4. Otherwise -> `is_stale = False`, `stale_reason = None`.
- **`GET /today`** adds an **additive optional** `freshness` object (existing 4 metric keys untouched; clients ignoring unknown keys and Slice 2 fixtures missing `freshness` both stay valid):
  ```json
  "freshness": {
    "last_synced_at": "2026-03-01T13:00:00Z",
    "is_stale": false,
    "stale_reason": null,
    "stale_threshold_hours": 4
  }
  ```
- **`GET /status`** (bearer-authenticated) returns `{"status": "ok", "timezone": "America/Chicago", "server_time": "...", "freshness": {...}, "jobs": [JobStatusOut, ...]}` listing every row in `job_state`.

## Backups

- `src/fitbit_air/backup.py` implements `backup_sqlite(db_path, backup_dir, *, retention=14, clock=None) -> BackupResult`:
  - Uses SQLite's online backup API (`src_conn.backup(dst_conn)`) into a temporary file inside `backup_dir`, closes it, and atomically renames (`os.replace`) to `fitbit_air-YYYYMMDD-HHMMSS.db` formatted in `America/Chicago` (appending `-1`, `-2` only if an identical second collides).
  - Default `backup_dir`: `~/.local/share/fitbit-air/backups` (from `FITBIT_AIR_BACKUP_DIR`); **never** write backups inside the git worktree.
  - Retention (`FITBIT_AIR_BACKUP_RETENTION`, default `14`, must be `>= 1`): sorts `fitbit_air-*.db` lexicographically and deletes the oldest files beyond the newest `retention` backups.
- Built-in job `"sqlite_backup"` (`category="maintenance"`, schedule `03:30 America/Chicago` — outside the 02:00 DST fold/gap) invokes `backup_sqlite` and records the created filename in `job_runs.detail`.

## iOS changes (minimal)

Keep changes strictly localized; do not alter `ios/project.yml` (XcodeGen auto-includes new Swift files in `ios/FitbitAir/` and `ios/FitbitAirTests/`) or `FitbitAirApp.swift`.

1. **Auth token (`TodayClient.swift`, `TodayViewModel.swift`, `TodayView.swift`, `SettingsSheet.swift`):**
   - Persist token in `@AppStorage("backendAPIToken")` (default `""`; keychain-free).
   - Add `TodayEndpoint.makeURL(baseURL:path:)` (keeping `makeURL(baseURL:)` delegating to `path: "/today"`).
   - Add pure static `URLSessionTodayClient.makeRequest(url:method:token:body:) -> URLRequest` that attaches `Authorization: Bearer <trimmedToken>` whenever the trimmed token is non-empty.
   - Surface HTTP `401` clearly in `TodayClientError`: `"Unauthorized (HTTP 401). Check your API token in Settings."`
2. **Profile calibration (`SettingsSheet.swift`, `ProfileValidation.swift`, `Models.swift`, `TodayClient.swift`):**
   - `ProfileFetching` protocol (`fetchProfile(from:token:)`, `updateProfile(_:to:token:)`) conformed to by `URLSessionTodayClient`.
   - `SettingsSheet` adds an **API Token** (`SecureField`) section and a **Profile Calibration** section (`Max HR`, `Default Resting HR`, `Default Sleep Need (min)`). On appear, fetches `GET /profile` when URL + token are valid (failing gracefully if offline so URL/token remain editable).
   - `ProfileValidation` enforces positive integer Max HR, positive finite Resting HR `< Max HR`, and positive integer Sleep Need.
   - Saving persists URL + token, submits `PUT /profile` when profile fields were loaded or edited (skipping `PUT /profile` during first-time URL/token setup when profile has not loaded yet; showing inline error if `PUT /profile` fails), and on success dismisses and refreshes `TodayViewModel` so scores immediately reflect the new calibration.
3. **Freshness & stale banner (`FreshnessFormatter.swift`, `Models.swift`, `TodayViewModel.swift`, `TodayView.swift`):**
   - `TodayResponse` gains optional `let freshness: FreshnessInfo?` (default `nil` in initializer so existing tests/fixtures remain valid).
   - `TodayViewModel` records `lastFetchedAt: Date?` on successful fetch (using injectable `now: () -> Date`).
   - `FreshnessFormatter.presentation(freshness:lastFetchedAt:now:)` formats `"Last synced <relative>"` (or `"Not synced yet"`), optional `"Checked <relative>"`, and `isStale` / `staleMessage`.
   - `TodayDashboard` displays the compact `"Last synced …"` caption under the date and renders a non-blocking `StaleDataBanner` above the cards when `isStale` is true.

## Tests

### Python (`uv run pytest`)
- **Existing tests (`tests/test_api.py`):** Update client fixture to configure `FITBIT_AIR_API_TOKEN` and send `Authorization: Bearer <token>`; verify all worked-example metric fields + additive `freshness` field. All Slice 1/2 tests remain green.
- **`tests/test_auth_and_profile.py`:** `GET /health` returns `200` with no header; missing, malformed, wrong, or unset-env token returns `401` with `WWW-Authenticate: Bearer` on `/today`, `/profile`, and `/status`; valid token returns `200`; `GET /profile` returns defaults; `PUT /profile` persists valid values and immediately changes `GET /today` sleep/strain scores; invalid inputs (`max_hr_bpm <= 0`, `default_rhr_bpm <= 0`, `default_rhr_bpm >= max_hr_bpm`, `default_sleep_need_min <= 0`, blank `name`) return `422`.
- **`tests/test_timezone.py`:** Frozen UTC timestamps (`2026-03-02T05:30:00Z` -> `2026-03-01` in Chicago vs `2026-03-02` in UTC/NY; `2026-03-02T06:30:00Z` -> `2026-03-02` in Chicago; plus CDT summer case `2026-07-02T04:30:00Z` -> `2026-07-01`) prove `GET /today` without `?date` always uses `America/Chicago`.
- **`tests/test_migrations.py`:** `apply_migrations` / `init_db` creates `schema_migrations`, `job_state`, `job_runs` and is idempotent across repeated calls.
- **`tests/test_jobs.py`:** Fake-clock tests verify missed scheduled slot triggers catch-up once on startup, immediate restart does not re-run before `next_scheduled_at`, multi-day sleep triggers single catch-up, error records `last_error_at`/`last_error` without clobbering `last_success_at`, daytime `07:00` + 2-hour cadence computes expected Chicago slots, and `compute_freshness` flips stale after 4h or overdue schedule.
- **`tests/test_backup.py`:** Writes backup via `conn.backup()` to `tmp_path` (never repo), verifies copied DB opens and passes `PRAGMA integrity_check` with expected rows, verifies Chicago-time filename format, and verifies retention deletes oldest files beyond `N`.

### iOS (`FitbitAirTests` — XCTest, zero network)
- Update `TodayViewModelTests` stubs to accept/record `token`.
- Add `ios/FitbitAirTests/Slice03Tests.swift` covering:
  - `URLSessionTodayClient.makeRequest` attaches `Authorization: Bearer <token>` when non-empty and omits it when blank/whitespace; `/profile` URL normalization.
  - `ProfileValidation` accepts valid numbers and rejects `<= 0`, non-numeric, and `defaultRHR >= maxHR`.
  - `FreshnessFormatter` relative `"Last synced …"` output (minutes/hours/never), `lastFetchedAt` label, and stale banner logic (`isStale == true`, `false`, `nil` freshness).
  - Decoding `TodayResponse` both **with** `freshness` and **without** `freshness` (existing Slice 2 fixtures stay green).

## README additions

Add a **`## Local Server & Tailscale Access (Slice 3)`** section to `README.md` with copy-pasteable commands covering:
1. **One-time Tailscale setup (Mac + iPhone):** install Tailscale Personal on both devices, sign in with the same account, enable **MagicDNS**, **explicitly enable HTTPS Certificates** in Tailscale Admin -> DNS, and run `tailscale serve --bg http://127.0.0.1:8000` (`tailscale serve status` to get the `https://<mac>.<tailnet>.ts.net` URL).
2. **Install the Mac run-on-login service:** `uv sync && ./scripts/install-launchagent.sh`, noting env/token location (`~/.config/fitbit-air/env`), how to read the token (`grep FITBIT_AIR_API_TOKEN ~/.config/fitbit-air/env`), and log path (`~/Library/Logs/fitbit-air/`).
3. **Verify locally:** `curl http://127.0.0.1:8000/health` (expects `200`), `curl -i http://127.0.0.1:8000/today` (expects `401`), and `curl -H "Authorization: Bearer <token>" http://127.0.0.1:8000/today` (expects `200`).
4. **Configure the iPhone app:** paste `https://<mac>.<tailnet>.ts.net` and the API token into Settings, set real Max HR / Resting HR / Sleep Need, tap **Save & Refresh**.
5. **Backups & uninstall:** backup directory (`~/.local/share/fitbit-air/backups/`, 14-backup retention) and uninstall command (`./scripts/uninstall-launchagent.sh` + `tailscale serve reset`).

## Acceptance checklist

1. **AC-1 (Tests & CI green):** `uv run pytest` passes with zero failures (including updated `tests/test_api.py` and all new Slice 3 test modules); iOS XCTest suite passes with zero network calls; `.github/workflows/ci.yml` and `.github/workflows/ios.yml` remain intact and green.
2. **AC-2 (Bearer auth & `/health`):** Unauthenticated or wrong-token requests to `/today`, `/profile`, and `/status` (and requests when `FITBIT_AIR_API_TOKEN` is unset) return HTTP `401` with `WWW-Authenticate: Bearer`; requests with valid `Authorization: Bearer <token>` return `200`; `GET /health` returns `200` without authentication.
3. **AC-3 (`America/Chicago` timezone):** `GET /today` without `?date`, job schedule evaluation, and backup filenames use `zoneinfo.ZoneInfo("America/Chicago")`; pytest proves frozen UTC times that fall on "yesterday" vs. "today" in Chicago (including CST/CDT) resolve to the exact Chicago date regardless of host `TZ`.
4. **AC-4 (Job runner & catch-up):** `JobRegistry` + `JobRunner` persist `job_state` and `job_runs`, expose a registration hook supporting `07:00` + every-2-hours daytime Chicago cadences, run missed jobs once on startup/wake catch-up (verified via fake clock), and register only `sqlite_backup` (no Google Health or coach job bodies).
5. **AC-5 (Additive migration):** `src/fitbit_air/migrations/003_local_server.sql` and `apply_migrations` run idempotently from `init_db`/`get_connection` without modifying existing Slice 1 `CREATE TABLE IF NOT EXISTS` statements.
6. **AC-6 (Local SQLite backups):** `backup_sqlite` uses `sqlite3.Connection.backup()` to write integrity-checked, Chicago-timestamped copies to a directory outside the repo (default `~/.local/share/fitbit-air/backups/`, temp dir in tests) and enforces last-`N` (default 14) retention.
7. **AC-7 (Profile calibration API):** `GET /profile` and `PUT /profile` validate (`max_hr_bpm > 0`, `default_rhr_bpm > 0`, `default_rhr_bpm < max_hr_bpm`, `default_sleep_need_min > 0`, non-blank `name` if given), persist to existing `user_profile` without schema rewrite, and immediately affect `GET /today` scoring.
8. **AC-8 (Freshness & status contract):** `GET /today` exposes additive optional `freshness` (`last_synced_at`, `is_stale`, `stale_reason`, `stale_threshold_hours`) and `GET /status` exposes per-job timestamps; `is_stale` triggers when never synced, overdue, or older than `FITBIT_AIR_STALE_HOURS` (default `4`).
9. **AC-9 (iOS Settings, token, profile & freshness UI + XCTest):** `SettingsSheet` edits backend URL, API token, and the 3 profile calibration fields and refreshes `TodayView` after saving; `TodayView` displays `"Last synced …"` and a stale banner when `freshness.isStale` is true; XCTest verifies `Authorization: Bearer` header construction, profile validation, relative timestamp formatting, and stale banner logic with zero network.
10. **AC-10 (LaunchAgent & CLI):** `fitbit-air-serve` CLI, `scripts/launchd/com.jdoseph.fitbitair.server.plist.template` (venv `ProgramArguments`, `KeepAlive`, `RunAtLoad`, logs under `~/Library/Logs/fitbit-air/`), `scripts/install-launchagent.sh`, and `scripts/uninstall-launchagent.sh` exist; server binds `127.0.0.1` only and loads `~/.config/fitbit-air/env`.
11. **AC-11 (Tailscale HTTPS + ATS decision & README):** Spec documents the ATS finding (`*.ts.net` and RFC 6598 `100.64.0.0/10` CGNAT) with sources and locks in `tailscale serve` HTTPS with zero ATS weakening (`NSAllowsLocalNetworking: true` only, no `NSAllowsArbitraryLoads`); `README.md` contains copy-pasteable setup, HTTPS-enable, install, curl verification, Settings, backup, and uninstall steps.
12. **AC-12 (Secrets & parallel-safety hygiene):** `.env.example` (placeholders only) is committed with `!.env.example` in `.gitignore`; zero secrets, tokens, `.db` files, or backups are committed; `ios/project.yml` and `FitbitAirApp.swift` are untouched; none of the Non-goals exist in the worktree.
