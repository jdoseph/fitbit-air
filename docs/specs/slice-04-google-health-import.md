# Slice 04 — Google Health Core Import

**Product:** Fitbit Air (personal WHOOP + Google Health replacement for Joseph Do; wearable: Google Fitbit Air; timezone: `America/Chicago`)
**Stack:** Python 3.13, FastAPI, `httpx`, SQLite (stdlib `sqlite3`, no ORM), `pytest`, `uv` (`src` layout, package `fitbit_air`)

## Goal

Add real Google Health API v4 ingestion to Fitbit Air: single-user Google OAuth 2.0 in GCP Testing mode (`/auth/google/start` and `/auth/google/callback`) with outside-repo token storage, automatic access-token refresh, and clear weekly re-auth errors; an idempotent sync engine pulling sleep, daily RHR, daily HRV, respiratory rate, SpO2, relative skin temperature, steps, Active Zone Minutes, workouts, and device-native heart-rate samples into additive SQLite tables plus existing core tables with locally computed per-activity Banister TRIMP / Strain; a clean callable Python entry point (`run_google_health_sync(...)`) ready for Slice 3's scheduler; a manual `fitbit-air-sync` CLI; offline mocked `pytest` coverage using committed v4 JSON fixtures proving rows land and `GET /today` scores change; and plain-English GCP setup instructions in `README.md`.

## Non-goals

Explicitly out of scope for Slice 4:
- **Scheduler, cron, launchd, login-item, wake catch-up runner, 07:00 / every-2-hours daemon, Tailscale Serve, bearer auth, or profile-calibration UI** (Slice 3 — built in a parallel worktree)
- **iOS app changes** (`GET /today` response schema stays unchanged)
- **Sleep-detail UI, sleep debt/need formula, sleep consistency, bedtime coach, unified Readiness view, or out-of-range vitals alerts** (Slice 5)
- **AI coach, Claude API, Coach feed, memory, budget guard, or rubric evals** (Slices 6 & 8)
- **Journal / behaviors** (Slice 7), **weekly/monthly reports or VO2 max import** (Slice 9), **daytime stress proxy** (Slice 10), **strength / nutrition / water / weight sync** (Slice 11), **Healthspan index** (Slice 12)
- **Irregular Rhythm Notifications (`irregular-rhythm-notification`, `.irn.readonly`) or blood-lab imports** (Slice 13)
- **ECG** (n/a — Google Fitbit Air has no ECG sensor) and **`v4beta` `skin-temperature-sensors`** (Google Fitbit Edge / Pixel Watch 4–5 only)
- **Cycle / pregnancy module** (Slice 14), **Strava** (Slice 15 — parked), **HealthKit** (Slice 16 — optional/gated)
- **Legacy Fitbit Web API (`api.fitbit.com`)** or legacy Fitbit OAuth (turned off November 2, 2026)
- **Any Google Health `.writeonly` scopes**, webhooks / Pub/Sub ingestion, or GCP public OAuth verification / annual CASA security assessment
- **Live network calls in `pytest`**, or committing any secrets, OAuth credentials/tokens, `.env` files, or personal SQLite databases

## Layout

New modules carry all Slice 4 logic so edits to shared files stay minimal, localized, and merge-friendly alongside parallel Slice 3 work. **Do not reformat shared files.**

```text
docs/specs/slice-04-google-health-import.md      # This spec
pyproject.toml                                    # Minimal edit: move httpx to runtime deps; add fitbit-air-sync script
uv.lock                                           # Updated lockfile via `uv lock` (no new third-party packages added)
.gitignore                                        # Minimal edit: ignore local Google OAuth token / client-secret files
README.md                                         # Minimal edit: append Google Health OAuth & sync setup guide
src/fitbit_air/
  api.py                                          # Minimal edit: mount google_auth.router (GET /today unchanged)
  db.py                                           # Minimal edit: call apply_slice_04_migration in init_db; read additive workout cols
  models.py                                       # Minimal edit: add defaulted external_id/trimp/strain fields to WorkoutRecord
  migrations/
    __init__.py                                   # New: package marker
    slice_04_google_health.py                     # New: idempotent additive migration for Slice 4
  google_auth.py                                  # New: OAuth 2.0 config, token store, refresh, FastAPI /auth/google/* router
  google_health_client.py                         # New: Google Health API v4 HTTP client (reconcile, dailyRollUp, pagination, retries)
  google_health_db.py                             # New: Slice 4 SQLite repository upserts/reads (workouts, vitals, activity, HR, sync state)
  google_health_sync.py                           # New: payload parsers, per-activity strain, run_google_health_sync(...), fitbit-air-sync CLI
tests/
  test_seed.py                                    # Minimal 1-line edit: tolerate additive columns when unpacking SELECT * FROM workouts
  test_google_auth.py                             # New: OAuth start/callback, CSRF state, token storage/refresh, 7-day expiry tests
  test_google_health_sync.py                      # New: migration, idempotent sync, pagination, CLI, and /today score-change tests
  fixtures/google_health/
    sleep.json                                    # New: realistic v4 sleep payload (main sleep + nap + stages)
    daily_resting_heart_rate.json                 # New: 8 days of daily-resting-heart-rate (2026-03-01 .. 2026-03-08)
    daily_heart_rate_variability.json             # New: 8 days of daily-heart-rate-variability
    daily_respiratory_rate.json                   # New: daily-respiratory-rate payload
    daily_oxygen_saturation.json                  # New: daily-oxygen-saturation payload (with intentional gap day)
    daily_sleep_temperature_derivations.json      # New: daily-sleep-temperature-derivations payload
    steps_daily_rollup.json                       # New: steps :dailyRollUp payload
    active_zone_minutes_daily_rollup.json         # New: active-zone-minutes :dailyRollUp payload (with omitted zero zone)
    exercise.json                                 # New: exercise sessions (with/without summary avg HR, activeDuration < wall clock)
    heart_rate_page1.json                         # New: compact representative heart-rate samples (page 1 with nextPageToken)
    heart_rate_page2.json                         # New: compact representative heart-rate samples (page 2, terminal)
```

**Packaging (`pyproject.toml`):**
- Move `"httpx"` from `[dependency-groups] dev` to `[project] dependencies` alongside `"fastapi"` and `"uvicorn"`. Using `httpx` directly for Google OAuth 2.0 and Google Health REST v4 avoids heavy Google client SDK dependencies, requires zero new packages beyond what is already in `uv.lock`, and allows deterministic offline testing via `httpx.MockTransport`.
- Add console script entry point under `[project.scripts]`:
  `fitbit-air-sync = "fitbit_air.google_health_sync:main"`
- `src/fitbit_air/scoring.py` requires **zero changes** (pure stdlib invariants in `tests/test_scoring.py` stay untouched).

## Environment variables

Empty strings are treated as unset for all optional variables (matching `api.py`'s `os.environ.get(...) or DEFAULT` convention). Never commit values or `.env` files.

| Variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `GOOGLE_OAUTH_CLIENT_ID` | For OAuth / refresh | *(none)* | GCP OAuth 2.0 Web Application client ID. |
| `GOOGLE_OAUTH_CLIENT_SECRET` | For OAuth / refresh | *(none)* | GCP OAuth 2.0 Web Application client secret. |
| `GOOGLE_OAUTH_REDIRECT_URI` | No | `http://127.0.0.1:8000/auth/google/callback` | Callback URL registered in the GCP OAuth client (locally or via Tailscale HTTPS in Slice 3). |
| `FITBIT_AIR_GOOGLE_TOKEN_PATH` | No | `~/.config/fitbit-air/google_tokens.json` | Outside-repo JSON token file path (`expanduser()` applied). Created with `0o600` file mode and `0o700` parent directory mode. |
| `FITBIT_AIR_DB` | No | `fitbit_air.db` | Existing SQLite database path; honored by `api.py` and as default `--db` in `fitbit-air-sync`. |
| `FITBIT_AIR_GOOGLE_SCOPES` | No | *(3 default read-only scopes below)* | Optional space-separated scope override for debugging/tests. |

**`.gitignore` safety additions:** Append `google_tokens.json`, `*_tokens.json`, and `client_secret*.json` as defense-in-depth in case a developer accidentally points a path inside the working tree.

## Google Health API contract

All ingestion targets **Google Health API v4** (`https://health.googleapis.com`). Legacy Fitbit Web API endpoints (`api.fitbit.com`) were shut down on November 2, 2026 and MUST NOT be used.

### Official Documentation Citations

| Source Title | URL | What this spec uses from it |
| --- | --- | --- |
| Google Health API — Data types | https://developers.google.com/health/data-types | Exact kebab-case `dataType` resource names, snake_case filter identifiers, record types (`Session`, `Daily`, `Interval`, `Sample`), storage resolutions, and Nov 2, 2026 Fitbit Web API retirement. |
| Google Health API — OAuth scopes | https://developers.google.com/health/scopes | Exact `https://www.googleapis.com/auth/googlehealth.*` scope strings, minimum 3-scope read-only set, and granular / partial-consent handling rules. |
| Google Health API — REST v4 `users.dataTypes.dataPoints` | https://developers.google.com/health/reference/rest/v4/users.dataTypes.dataPoints | Base URL (`https://health.googleapis.com`), `list` (`GET`), `:reconcile` (`GET`), `:dailyRollUp` (`POST`), `DataPoint` / `ReconciledDataPoint` / `DailyRollupDataPoint` JSON shapes, `Sleep`, `Exercise`, `HeartRate`, `Daily*`, `StepsRollupValue`, `ActiveZoneMinutesRollupValue`, `CivilTimeInterval`, `pageSize` limits, `pageToken`/`nextPageToken`, and AIP-160 filter syntax (including `sleep.interval.end_time`-only restriction and kebab-case vs snake_case rule). |
| Google Health API — Migration API specifications | https://developers.google.com/health/migration/api-specifications | SpO2 strict motion / `< 50%` confidence / `+/-3 min` buffer / `< 4 min` stretch filtering (expected gaps; no sentinel values), plus sleep/HRV/exercise v4 mappings. |
| Google Health API — App verification | https://developers.google.com/health/app-verification | Restricted-scope status of Google Health scopes, 100-test-user Testing-mode cap, unverified-app consent screen, and why public/production verification (annual CASA audit) is not pursued. |
| Google Identity — Using OAuth 2.0 (incl. Web Server flow) | https://developers.google.com/identity/protocols/oauth2 and https://developers.google.com/identity/protocols/oauth2/web-server | Authorization endpoint (`https://accounts.google.com/o/oauth2/v2/auth`), token endpoint (`https://oauth2.googleapis.com/token`), `access_type=offline`, `prompt=consent`, 7-day Testing-mode refresh-token expiry, and `HTTP 400 {"error": "invalid_grant"}` error contract. |

### Base URL & REST Methods

- **Base URL:** `https://health.googleapis.com`
- **Authorization header:** `Authorization: Bearer <access_token>`
- **Method 1 — Reconciled Data Points (`users.dataTypes.dataPoints.reconcile`):**
  ```http
  GET https://health.googleapis.com/v4/users/me/dataTypes/{dataType}/dataPoints:reconcile
  ```
  - Preferred over raw `list` (`GET .../dataPoints`) because Google merges overlapping sources into one deduplicated stream.
  - Query parameters:
    - `filter` *(string, URL-encoded AIP-160)* — time/date filter using the **snake_case** data-type prefix.
    - `pageSize` *(int)* — default `1440`, max `10000` for general metrics; **default and max `25` for `sleep` and `exercise`**.
    - `pageToken` *(string)* — set from previous response's `nextPageToken`.
    - `dataSourceFamily` *(optional string)* — omit to use Google's default (`users/me/dataSourceFamilies/all-sources`).
  - Response envelope:
    ```json
    {
      "dataPoints": [ { "dataPointName": "...", "dataSource": {}, "<camelCaseField>": {} } ],
      "nextPageToken": "..."
    }
    ```
  - Parser compatibility: extract external resource ID via `item.get("dataPointName") or item.get("name")` so fixtures/responses from either `:reconcile` (`ReconciledDataPoint.dataPointName`) or `list` (`DataPoint.name`) parse identically.
- **Method 2 — Daily Civil Roll-Ups (`users.dataTypes.dataPoints.dailyRollUp`):**
  ```http
  POST https://health.googleapis.com/v4/users/me/dataTypes/{dataType}/dataPoints:dailyRollUp
  ```
  - Used for `steps` and `active-zone-minutes` so Google reconciles sources, drops off-wrist windows, and returns 1 daily bucket per calendar day instead of 1,440 1-minute points/day.
  - Request body (`CivilTimeInterval` is closed-open `[start, end)`, so `end` is `end_date + 1 day`; `start`/`end` are `CivilDateTime` `{date, time}` — `time` defaults to midnight — not a flat `Date`; see the `:dailyRollUp` example in https://developers.google.com/health/filters):
    ```json
    {
      "range": {
        "start": {"date": {"year": 2026, "month": 3, "day": 1}, "time": {"hours": 0, "minutes": 0, "seconds": 0, "nanos": 0}},
        "end":   {"date": {"year": 2026, "month": 3, "day": 9}, "time": {"hours": 0, "minutes": 0, "seconds": 0, "nanos": 0}}
      },
      "windowSizeDays": 1,
      "pageSize": 14,
      "pageToken": ""
    }
    ```
    (Omit `pageToken` on the first page.)
  - Response envelope:
    ```json
    {
      "rollupDataPoints": [
        {
          "civilStartTime": {"date": {"year": 2026, "month": 3, "day": 1}, "time": {}},
          "civilEndTime":   {"date": {"year": 2026, "month": 3, "day": 2}, "time": {}},
          "steps": {"countSum": "9037"}
        }
      ],
      "nextPageToken": "..."
    }
    ```

### Minimum OAuth Scopes

Request **only** these 3 read-only scopes (never `.writeonly`, `.irn.readonly`, `.ecg.readonly`, `.location.readonly`, `.nutrition.readonly`, `.reproductive_health.writeonly`, `.logged_symptoms.writeonly`, or `.mindfulness.writeonly`):

1. `https://www.googleapis.com/auth/googlehealth.sleep.readonly`
2. `https://www.googleapis.com/auth/googlehealth.health_metrics_and_measurements.readonly`
3. `https://www.googleapis.com/auth/googlehealth.activity_and_fitness.readonly`

### Data-Type Matrix (All 10 Metrics in Scope)

| Metric | URL `dataType` (kebab-case) | Method | Filter / Request Window | Payload Field (camelCase) | Required Scope | Target Table(s) |
| --- | --- | --- | --- | --- | --- | --- |
| Sleep | `sleep` | `GET :reconcile` (`pageSize=25`) | `sleep.interval.end_time >= "{utc_start}" AND sleep.interval.end_time < "{utc_end}"` | `sleep` | `.sleep.readonly` | `daily_sleep`, `sleep_stages` |
| Daily RHR | `daily-resting-heart-rate` | `GET :reconcile` | `daily_resting_heart_rate.date >= "{start}" AND daily_resting_heart_rate.date < "{end+1d}"` | `dailyRestingHeartRate` | `.health_metrics_and_measurements.readonly` | `daily_rhr` |
| Daily HRV | `daily-heart-rate-variability` | `GET :reconcile` | `daily_heart_rate_variability.date >= "{start}" AND daily_heart_rate_variability.date < "{end+1d}"` | `dailyHeartRateVariability` | `.health_metrics_and_measurements.readonly` | `daily_hrv` |
| Respiratory rate | `daily-respiratory-rate` | `GET :reconcile` | `daily_respiratory_rate.date >= "{start}" AND daily_respiratory_rate.date < "{end+1d}"` | `dailyRespiratoryRate` | `.health_metrics_and_measurements.readonly` | `daily_respiratory_rate` |
| SpO2 | `daily-oxygen-saturation` | `GET :reconcile` | `daily_oxygen_saturation.date >= "{start}" AND daily_oxygen_saturation.date < "{end+1d}"` | `dailyOxygenSaturation` | `.health_metrics_and_measurements.readonly` | `daily_spo2` |
| Skin temp (relative) | `daily-sleep-temperature-derivations` | `GET :reconcile` | `daily_sleep_temperature_derivations.date >= "{start}" AND daily_sleep_temperature_derivations.date < "{end+1d}"` | `dailySleepTemperatureDerivations` | `.health_metrics_and_measurements.readonly` | `daily_skin_temp` |
| Steps | `steps` | `POST :dailyRollUp` (`<= 14d` chunks) | `range: {start, end}`, `windowSizeDays: 1` | `steps` (`StepsRollupValue`) | `.activity_and_fitness.readonly` | `daily_activity` |
| Active Zone Minutes | `active-zone-minutes` | `POST :dailyRollUp` (`<= 14d` chunks) | `range: {start, end}`, `windowSizeDays: 1` | `activeZoneMinutes` (`ActiveZoneMinutesRollupValue`) | `.activity_and_fitness.readonly` | `daily_activity` |
| Workouts / Exercise | `exercise` | `GET :reconcile` (`pageSize=25`) | `exercise.interval.start_time >= "{utc_start}" AND exercise.interval.start_time < "{utc_end}"` | `exercise` | `.activity_and_fitness.readonly` | `workouts` |
| Heart rate (1–2s) | `heart-rate` | `GET :reconcile` (`pageSize=10000`, 1-day chunks) | `heart_rate.sample_time.physical_time >= "{utc_start}" AND heart_rate.sample_time.physical_time < "{utc_end}"` | `heartRate` | `.health_metrics_and_measurements.readonly` | `hr_samples` |

### Key Payload Shapes

1. **Sleep (`sleep`):**
   ```json
   {
     "dataPointName": "users/me/dataTypes/sleep/dataPoints/sleep-2026-03-08-main",
     "sleep": {
       "interval": {
         "startTime": "2026-03-08T05:00:00Z",
         "startUtcOffset": "-21600s",
         "endTime": "2026-03-08T12:40:00Z",
         "endUtcOffset": "-18000s"
       },
       "type": "STAGES",
       "metadata": { "processed": true, "mainSleep": true, "manuallyEdited": false, "stagesStatus": "SUCCEEDED" },
       "summary": {
         "minutesInSleepPeriod": "460",
         "minutesAsleep": "420",
         "minutesAwake": "40",
         "minutesToFallAsleep": "12",
         "minutesAfterWakeUp": "8",
         "stagesSummary": [
           { "type": "AWAKE", "minutes": "40", "count": "18" },
           { "type": "LIGHT", "minutes": "225", "count": "24" },
           { "type": "DEEP",  "minutes": "90", "count": "5" },
           { "type": "REM",   "minutes": "105", "count": "6" }
         ]
       },
       "stages": [
         { "startTime": "2026-03-08T05:00:00Z", "endTime": "2026-03-08T05:12:00Z", "type": "AWAKE" }
       ]
     }
   }
   ```
   - `summary.minutesInSleepPeriod` maps to `daily_sleep.time_in_bed_min`; `summary.minutesAsleep` maps to `daily_sleep.time_asleep_min`.
   - `stagesSummary` (aggregate `AWAKE` / `LIGHT` / `DEEP` / `REM` minutes) is captured in `sleep_stages` for Slice 5 without requiring any sleep-coach UI in Slice 4.

2. **Exercise (`exercise`) & Heart Rate (`heart-rate`):**
   ```json
   {
     "dataPointName": "users/me/dataTypes/exercise/dataPoints/8896720705097069096",
     "exercise": {
       "interval": {
         "startTime": "2026-03-08T13:00:00Z",
         "startUtcOffset": "-18000s",
         "endTime": "2026-03-08T13:50:00Z",
         "endUtcOffset": "-18000s"
       },
       "exerciseType": "RUNNING",
       "activeDuration": "2700s",
       "displayName": "Run",
       "metricsSummary": {
         "caloriesKcal": 520,
         "distanceMillimeters": 7800000,
         "steps": "7200",
         "averageHeartRateBeatsPerMinute": "163",
         "activeZoneMinutes": "82"
       }
     }
   }
   ```
   ```json
   {
     "heartRate": {
       "sampleTime": { "physicalTime": "2026-03-08T13:15:00Z", "utcOffset": "-18000s" },
       "beatsPerMinute": "178"
     }
   }
   ```
   - `Exercise.metricsSummary` provides `averageHeartRateBeatsPerMinute` and zone durations, **not** max HR. Max HR (and fallback average HR when `metricsSummary.averageHeartRateBeatsPerMinute` is absent) is derived from `hr_samples` within `[interval.startTime, interval.endTime]`.

3. **Daily Vitals (`daily-*`) & Roll-Ups:**
   - `dailyRestingHeartRate`: `{"date": {"year", "month", "day"}, "beatsPerMinute": "52"}`
   - `dailyHeartRateVariability`: `{"date": {...}, "averageHeartRateVariabilityMilliseconds": 69.0, "deepSleepRootMeanSquareOfSuccessiveDifferencesMilliseconds": 72.1, "nonRemHeartRateBeatsPerMinute": "54", "entropy": 2.4}`
   - `dailyRespiratoryRate`: `{"date": {...}, "breathsPerMinute": 14.6}`
   - `dailyOxygenSaturation`: `{"date": {...}, "averagePercentage": 97.2, "lowerBoundPercentage": 95.0, "upperBoundPercentage": 99.0, "standardDeviationPercentage": 0.9}`
   - `dailySleepTemperatureDerivations`: `{"date": {...}, "nightlyTemperatureCelsius": 34.12, "baselineTemperatureCelsius": 33.95, "relativeNightlyStddev30dCelsius": 0.23}`
   - `DailyRollupDataPoint` (`steps` / `active-zone-minutes`): `steps.countSum` (int64 string) and `activeZoneMinutes.{sumInFatBurnHeartZone, sumInCardioHeartZone, sumInPeakHeartZone}` (int64 strings; proto3 may omit zero-valued fields, so missing keys default to `0`).

### Pagination, Rate Limits, SpO2 Caveats & API Quirks vs `ARCHITECTURE.md`

- **Pagination:** Follow `nextPageToken` until absent or empty. Guard against runaway loops with a hard cap (e.g., max 500 pages per query chunk) and pass `pageSize=25` for `sleep`/`exercise`, `pageSize=10000` for `heart-rate`, and `pageSize=1440` for `daily-*`.
- **Rate limits & retries:** Official Google Health API quotas are **300 requests/minute per user (~5 QPS)**, 120,000 req/min per project, and 86.4M req/day. Exceeding limits returns `HTTP 429 Too Many Requests` (`RESOURCE_EXHAUSTED`). Retry `429`, `503`, and `504` up to 3 times with exponential backoff + jitter (injectable sleep hook so tests run instantaneously).
- **Query range caps:** Rollups cap at **14 days** for high-frequency data (up to 90 days for standard types). Slice 4 chunks `:dailyRollUp` requests at `<= 14` days and `heart-rate` `:reconcile` requests at **1 day** per chunk so queries stay fast, resumable, and safely under every API range limit.
- **SpO2 filtering caveats:** Per Google Health migration docs, v4 drops minute-level SpO2 samples affected by arm movement, loose wrist fit, sensor confidence `< 50%`, a 3-minute buffer before and after invalid readings, and isolated valid stretches `< 4` consecutive minutes (no sentinel 50% values). Missing SpO2 nights are expected and non-fatal; Fitbit Air SpO2 and skin-temperature availability also varies by region.
- **Testing-mode 7-day refresh-token expiry:** Because all Google Health scopes are restricted and the GCP app stays in **External / Testing** mode (max 100 test users, no CASA audit), Google expires issued refresh tokens after **7 days**. Refreshing an expired token at `https://oauth2.googleapis.com/token` returns `HTTP 400` with `{"error": "invalid_grant", "error_description": "Token has been expired or revoked."}`. Joseph re-authorizes weekly alongside the iOS sideload.
- **Confirmed API details / quirks to respect (clarifying `ARCHITECTURE.md`):**
  1. `sleep` ONLY accepts `sleep.interval.end_time` or `sleep.interval.civil_end_time` in `filter`; filtering by `start_time` fails with `400 INVALID_DATA_POINT_FILTER_DATA_TYPE_MEMBER`.
  2. Resource paths use `kebab-case` (`/dataTypes/daily-resting-heart-rate`), while `filter` expressions MUST use `snake_case` (`daily_resting_heart_rate.date >= ...`); hyphens in `filter` fail with `400 INVALID_DATA_POINT_FILTER`. Do not mix physical (`Z`) and civil timestamps in the same filter expression.
  3. Protobuf `int64` fields serialize as JSON strings (e.g. `"163"`, `"420"`, `"9037"`), and zero values may be omitted; parsers MUST accept both string and numeric JSON values and default absent zero counters cleanly.
  4. `Exercise.metricsSummary` lacks max HR, so workout `max_hr_bpm` comes from `heart-rate` samples.

## OAuth 2.0 flow & HTTP routes

Implemented in `src/fitbit_air/google_auth.py` as a FastAPI `APIRouter` mounted into `src/fitbit_air/api.py` via `app.include_router(google_auth.router)`. **`GET /today` and its `TodayResponse` schema remain completely unchanged.**

### 1. `GET /auth/google/start`

- Validates `GOOGLE_OAUTH_CLIENT_ID` and `GOOGLE_OAUTH_CLIENT_SECRET` are set; if either is missing, returns `HTTP 503` JSON (`{"detail": "Google OAuth is not configured: set GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET."}`).
- Generates a random CSRF `state` via `secrets.token_urlsafe(32)`, stores it in an in-memory pending-state dict with a 10-minute TTL (pruning expired entries and capping at 16 entries).
- Builds redirect URL `https://accounts.google.com/o/oauth2/v2/auth` with query params:
  - `client_id`: `$GOOGLE_OAUTH_CLIENT_ID`
  - `redirect_uri`: `$GOOGLE_OAUTH_REDIRECT_URI` (default `http://127.0.0.1:8000/auth/google/callback`)
  - `response_type`: `code`
  - `scope`: space-joined scopes (`$FITBIT_AIR_GOOGLE_SCOPES` or the 3 default read-only scopes)
  - `access_type`: `offline`
  - `prompt`: `consent` (ensures weekly re-auth always issues a fresh `refresh_token`)
  - `state`: generated CSRF token
- Returns `HTTP 302 Found` (`RedirectResponse`) to the Google consent screen.

### 2. `GET /auth/google/callback`

- Query parameters: `code: str | None = None`, `state: str | None = None`, `error: str | None = None`, `error_description: str | None = None`.
- If `error` is present (e.g. `access_denied`): returns `HTTP 400` JSON `{"status": "error", "error": error, "detail": ...}`.
- Validates `code` is non-empty and `state` matches a valid, unexpired pending state, consuming it immediately (single-use replay protection). Otherwise returns `HTTP 400`.
- Exchanges `code` via `POST https://oauth2.googleapis.com/token` (form-encoded) using an injectable FastAPI dependency (`get_oauth_http_client`, defaulting to `httpx.Client(timeout=20.0)` so tests override with `httpx.MockTransport`):
  - `code`, `client_id`, `client_secret`, `redirect_uri`, `grant_type=authorization_code`.
- Non-2xx response from Google token endpoint returns `HTTP 502` with a sanitized message (never echoing secrets or tokens).
- Computes `expires_at = now_utc + timedelta(seconds=int(payload["expires_in"]))` and writes the token JSON **atomically** (write temp file in same directory -> `os.chmod(tmp, 0o600)` -> `os.replace(tmp, token_path)`) to `FITBIT_AIR_GOOGLE_TOKEN_PATH` (creating parent dir with `0o700` if needed):
  ```json
  {
    "access_token": "...",
    "refresh_token": "...",
    "token_type": "Bearer",
    "scope": "https://www.googleapis.com/auth/googlehealth.sleep.readonly ...",
    "expires_at": "2026-12-01T14:00:00+00:00",
    "obtained_at": "2026-12-01T13:00:00+00:00"
  }
  ```
  If Google omits `refresh_token` on a re-auth response, preserve an existing stored `refresh_token` if present; if none exists, return `HTTP 502` explaining no refresh token was granted.
- Compares granted `scope` against requested scopes and returns `HTTP 200` JSON (never returning `access_token`, `refresh_token`, or `client_secret`):
  ```json
  {
    "status": "ok",
    "message": "Google Health connected. In GCP Testing mode tokens expire after 7 days; re-visit /auth/google/start weekly.",
    "scopes": ["..."],
    "missing_scopes": [],
    "expires_at": "2026-12-01T14:00:00+00:00"
  }
  ```

### 3. Token Refresh & Expired-Token Errors

- Typed exception hierarchy in `google_auth.py`:
  - `GoogleAuthError(RuntimeError)`
  - `GoogleAuthRequiredError(GoogleAuthError)` — token file missing, corrupt, or lacks `refresh_token`.
  - `GoogleTokenExpiredError(GoogleAuthError)` — refresh returned `invalid_grant` (7-day Testing-mode expiry or revocation) or API returned `401` after refresh.
- `ensure_valid_access_token(*, token_path=None, http_client=None, force_refresh=False) -> str`:
  1. Loads token JSON; missing/unreadable raises `GoogleAuthRequiredError` with the resolved path and `/auth/google/start` instruction.
  2. If `not force_refresh` and `access_token` is present with `expires_at > now_utc + 60s`, returns `access_token`.
  3. Otherwise POSTs `grant_type=refresh_token` to `https://oauth2.googleapis.com/token`.
  4. On `HTTP 400` with `error == "invalid_grant"`, raises `GoogleTokenExpiredError` with a clear message telling Joseph that GCP Testing-mode tokens expire every 7 days and to re-authorize via `/auth/google/start`.
  5. On success, updates `access_token`, `expires_at`, `obtained_at`, optional rotated `refresh_token`, and atomically writes back to `token_path` (`0o600`).
- On `HTTP 401` during a Google Health API call, `google_health_client.py` calls `ensure_valid_access_token(..., force_refresh=True)` and retries the request **once**; a second `401` raises `GoogleTokenExpiredError`.

## Additive SQLite schema & migration plan

### Migration File & Idempotent `init_db`

- Create `src/fitbit_air/migrations/slice_04_google_health.py` exposing `apply_slice_04_migration(conn: sqlite3.Connection) -> None`.
- Keep the original `DDL` constant in `src/fitbit_air/db.py` **unchanged**. Update `db.init_db(conn)` to execute:
  ```python
  conn.executescript(DDL)
  apply_slice_04_migration(conn)
  conn.commit()
  ```
- `apply_slice_04_migration(conn)` MUST be safe to run on a fresh DB, an existing Slice 1 DB with rows, or repeatedly:
  1. Inspect `PRAGMA table_info(workouts)` and execute each `ALTER TABLE workouts ADD COLUMN ...` only if the column is absent.
  2. Create all new indexes and tables with `CREATE [UNIQUE] INDEX IF NOT EXISTS` and `CREATE TABLE IF NOT EXISTS`.

### Additive Alterations to `workouts`

```sql
-- Applied conditionally via PRAGMA table_info(workouts):
ALTER TABLE workouts ADD COLUMN external_id TEXT NULL;
ALTER TABLE workouts ADD COLUMN trimp       REAL NULL CHECK (trimp IS NULL OR trimp >= 0);
ALTER TABLE workouts ADD COLUMN strain      REAL NULL CHECK (strain IS NULL OR (strain >= 0 AND strain <= 21));

CREATE UNIQUE INDEX IF NOT EXISTS idx_workouts_external_id ON workouts (external_id);
```

- In SQLite, a `UNIQUE` index allows multiple `NULL` values, so existing seeded/manual rows (`external_id IS NULL`) keep working without conflict, while Google Health rows (non-NULL `external_id`) upsert idempotently via `ON CONFLICT (external_id) DO UPDATE SET ...`.
- `models.WorkoutRecord` gains 3 optional defaulted fields at the end (`external_id: str | None = None`, `trimp: float | None = None`, `strain: float | None = None`), keeping all existing callers backwards-compatible.
- `db.DATA_TABLES` stays `("daily_sleep", "daily_rhr", "daily_hrv", "workouts")` so ACWR history bounds and `seed.py` behavior stay unchanged.

### New Tables

```sql
CREATE TABLE IF NOT EXISTS daily_respiratory_rate (
    date             TEXT PRIMARY KEY CHECK (length(date) = 10),
    breaths_per_min  REAL NOT NULL CHECK (breaths_per_min > 0)
);

CREATE TABLE IF NOT EXISTS daily_spo2 (
    date             TEXT PRIMARY KEY CHECK (length(date) = 10),
    avg_pct          REAL NOT NULL CHECK (avg_pct > 0 AND avg_pct <= 100),
    lower_bound_pct  REAL NULL     CHECK (lower_bound_pct IS NULL OR (lower_bound_pct > 0 AND lower_bound_pct <= 100)),
    upper_bound_pct  REAL NULL     CHECK (upper_bound_pct IS NULL OR (upper_bound_pct > 0 AND upper_bound_pct <= 100)),
    stddev_pct       REAL NULL     CHECK (stddev_pct IS NULL OR stddev_pct >= 0)
);

CREATE TABLE IF NOT EXISTS daily_skin_temp (
    date                 TEXT PRIMARY KEY CHECK (length(date) = 10),
    nightly_c            REAL NOT NULL,
    baseline_c           REAL NULL,
    delta_c              REAL NULL,
    relative_stddev_30d  REAL NULL CHECK (relative_stddev_30d IS NULL OR relative_stddev_30d >= 0)
);

CREATE TABLE IF NOT EXISTS daily_activity (
    date          TEXT    PRIMARY KEY CHECK (length(date) = 10),
    steps         INTEGER NULL CHECK (steps IS NULL OR steps >= 0),
    azm_total     INTEGER NULL CHECK (azm_total IS NULL OR azm_total >= 0),
    azm_fat_burn  INTEGER NULL CHECK (azm_fat_burn IS NULL OR azm_fat_burn >= 0),
    azm_cardio    INTEGER NULL CHECK (azm_cardio IS NULL OR azm_cardio >= 0),
    azm_peak      INTEGER NULL CHECK (azm_peak IS NULL OR azm_peak >= 0)
);

CREATE TABLE IF NOT EXISTS hr_samples (
    sample_time  TEXT    PRIMARY KEY,
    date         TEXT    NOT NULL CHECK (length(date) = 10),
    bpm          INTEGER NOT NULL CHECK (bpm > 0 AND bpm <= 300)
);

CREATE INDEX IF NOT EXISTS idx_hr_samples_date ON hr_samples (date);

CREATE TABLE IF NOT EXISTS sleep_stages (
    date                TEXT    PRIMARY KEY CHECK (length(date) = 10),
    external_id         TEXT    NULL,
    start_time          TEXT    NULL,
    end_time            TEXT    NULL,
    awake_min           INTEGER NOT NULL DEFAULT 0 CHECK (awake_min >= 0),
    light_min           INTEGER NOT NULL DEFAULT 0 CHECK (light_min >= 0),
    deep_min            INTEGER NOT NULL DEFAULT 0 CHECK (deep_min >= 0),
    rem_min             INTEGER NOT NULL DEFAULT 0 CHECK (rem_min >= 0),
    to_fall_asleep_min  INTEGER NULL CHECK (to_fall_asleep_min IS NULL OR to_fall_asleep_min >= 0),
    after_wake_up_min   INTEGER NULL CHECK (after_wake_up_min IS NULL OR after_wake_up_min >= 0)
);

CREATE TABLE IF NOT EXISTS google_health_sync_state (
    data_type         TEXT PRIMARY KEY,
    last_synced_date  TEXT NULL CHECK (last_synced_date IS NULL OR length(last_synced_date) = 10),
    last_synced_at    TEXT NULL,
    last_status       TEXT NOT NULL DEFAULT 'never',
    last_error        TEXT NULL
);
```

**HR sample storage rationale:** Fitbit Air records optical HR every 2 seconds (~43,200 samples/day). Keeping `hr_samples` to 3 narrow columns `(sample_time, date, bpm)` without per-sample JSON blobs keeps storage compact (~30 bytes/row in SQLite), enables fast indexed lookups for workout max/avg HR (Slice 4) and daytime stress timelines (Slice 10), and guarantees idempotency via `PRIMARY KEY (sample_time)`. Bulk upserts MUST use `conn.executemany(...)` inside a single transaction per day chunk.

**Repository (`src/fitbit_air/google_health_db.py`):** Provides `upsert_workout(...)`, `upsert_respiratory_rate(...)`, `upsert_spo2(...)`, `upsert_skin_temp(...)`, `upsert_daily_steps(...)`, `upsert_daily_azm(...)`, `upsert_hr_samples(...)`, `upsert_sleep_stages(...)`, `get_hr_samples_between(conn, start_utc, end_utc)`, `get_sync_state(conn, data_type)`, and `update_sync_state(conn, data_type, ...)`. `upsert_daily_steps` and `upsert_daily_azm` use `COALESCE` on conflict so writing `steps` never overwrites `azm_*` and vice versa.

## Payload mapping, timezone & idempotency

- **Timezone:** `LOCAL_TZ = ZoneInfo("America/Chicago")` (Dallas). Local calendar date window `[start_date, end_date]` maps to half-open UTC bounds `[datetime(start_date, 00:00:00, tzinfo=LOCAL_TZ).astimezone(UTC), datetime(end_date + 1d, 00:00:00, tzinfo=LOCAL_TZ).astimezone(UTC))`, handling CST/CDT transitions accurately.
- **Sync execution order:**
  1. Daily vitals (`daily-resting-heart-rate`, `daily-heart-rate-variability`, `daily-respiratory-rate`, `daily-oxygen-saturation`, `daily-sleep-temperature-derivations`) — writes `daily_rhr` first so per-activity workout strain uses synced daily RHR.
  2. Sleep (`sleep`) — writes `daily_sleep` and `sleep_stages`.
  3. Daily activity (`steps`, `active-zone-minutes`) — writes `daily_activity`.
  4. Fetch `exercise` payloads into memory, extend the HR fetch end bound to `max(utc_end, max_exercise_end_time)` if any workout crosses midnight, then fetch & bulk-upsert `heart-rate` into `hr_samples`, and finally compute workout HR / TRIMP / Strain and upsert into `workouts`.

### Per-Type Mapping & Idempotency Keys

| Data Type | Existing / New Upsert | Idempotency Key | Mapping & Edge-Case Rules |
| --- | --- | --- | --- |
| `sleep` | `db.upsert_sleep` + `upsert_sleep_stages` | `date` (wake-up `America/Chicago` date of `interval.endTime`) | Group sessions by wake-up date; pick primary session: prefer `metadata.mainSleep == true`, tie-break by longest `minutesAsleep`, then latest `endTime` (so a short nap never overwrites main sleep). `time_in_bed_min = int(summary.minutesInSleepPeriod)` (fallback: sum of awake/asleep minutes, else rounded interval minutes). `time_asleep_min = int(summary.minutesAsleep)` (fallback: sum of non-`AWAKE` stages). `sleep_need_min = None`. Skip if `time_in_bed_min <= 0` or `time_asleep_min < 0`. Capture `stagesSummary` (`AWAKE`/`LIGHT`/`DEEP`/`REM`) into `sleep_stages`. |
| `daily-resting-heart-rate` | `db.upsert_rhr` | `date` (`YYYY-MM-DD` from `date.{year,month,day}`) | `rhr_bpm = float(beatsPerMinute)`. Skip if `<= 0`. |
| `daily-heart-rate-variability` | `db.upsert_hrv` | `date` | `rmssd_ms = float(averageHeartRateVariabilityMilliseconds)` (fallback to `deepSleepRootMeanSquareOfSuccessiveDifferencesMilliseconds` if primary field is absent). Skip if `None` or `<= 0`. |
| `daily-respiratory-rate` | `upsert_respiratory_rate` | `date` | `breaths_per_min = float(breathsPerMinute)`. Skip if `<= 0`. |
| `daily-oxygen-saturation` | `upsert_spo2` | `date` | `avg_pct = float(averagePercentage)` plus optional `lower_bound_pct`, `upper_bound_pct`, `stddev_pct`. Skip if `avg_pct <= 0` or `> 100`. Missing nights are normal. |
| `daily-sleep-temperature-derivations` | `upsert_skin_temp` | `date` | `nightly_c = float(nightlyTemperatureCelsius)`, optional `baseline_c`, `relative_stddev_30d`, `delta_c = round(nightly_c - baseline_c, 4)` if `baseline_c is not None` else `None`. |
| `steps` | `upsert_daily_steps` | `date` (`civilStartTime`) | `steps = int(steps.get("countSum", 0))`. |
| `active-zone-minutes` | `upsert_daily_azm` | `date` (`civilStartTime`) | `fat_burn = int(azm.get("sumInFatBurnHeartZone", 0))`, `cardio = int(azm.get("sumInCardioHeartZone", 0))`, `peak = int(azm.get("sumInPeakHeartZone", 0))`, `total = fat_burn + cardio + peak`. |
| `heart-rate` | `upsert_hr_samples` | `sample_time` (normalized UTC ISO-8601 `...Z`) | `date` = `America/Chicago` date of `sampleTime.physicalTime`; `bpm = int(beatsPerMinute)`. Skip if `bpm <= 0` or `> 300`. |
| `exercise` | `upsert_workout` | `external_id` (`dataPointName` or `name`; fallback `google-health:exercise:{start_utc}:{exerciseType}`) | `date` & `start_time` (`YYYY-MM-DDTHH:MM:SS`) from `interval.startTime` in `America/Chicago`. `duration_min`: prefer `activeDuration` (`"2700s"` -> `45.0`), else wall-clock interval minutes, rounded to 2 decimals. Query `hr_samples` in UTC `[interval.startTime, interval.endTime]`: `avg_hr_bpm` prefers `metricsSummary.averageHeartRateBeatsPerMinute` if `> 0`, else `round(fmean(samples), 1)` (skip workout if no positive HR exists); `max_hr_bpm = max(float(max(samples)), avg_hr_bpm)` if samples exist, else `avg_hr_bpm`. `sport`: map `RUNNING -> "running"`, `WALKING -> "walking"`, `BIKING`/`CYCLING -> "cycling"`, `WEIGHTLIFTING`/`STRENGTH_TRAINING -> "strength"`, `SWIMMING -> "swimming"`, `HIKING -> "hiking"`, else lowercase `exerciseType` (or `displayName` if `OTHER`). |

## Per-activity Strain

Reuse `src/fitbit_air/scoring.py` directly — **do not invent a new scale or duplicate Banister TRIMP math**:

- For each imported workout on local date `D`:
  - `rhr_bpm = db.get_rhr(conn, D) or profile.default_rhr_bpm`
  - `max_hr_bpm = float(profile.max_hr_bpm)`
  - Call `res = scoring.score_strain([scoring.WorkoutLoadInput(duration_min=duration_min, avg_hr_bpm=avg_hr_bpm)], rhr_bpm=rhr_bpm, max_hr_bpm=max_hr_bpm)`
  - When `res.status == "ok"`, persist `workouts.trimp = res.total_trimp` and `workouts.strain = res.value` (`0.0–21.0`, 1 decimal); otherwise `None`.
- **Worked example (same inputs as Slice 1, `rhr=55.0`, `max_hr=190.0`):**
  - 45 min at 163 bpm -> `trimp = 107.04`, per-activity `strain = 12.6`.
  - 30 min at 109 bpm -> `trimp = 16.55`, per-activity `strain = 4.5`.
  - Daily Strain on `GET /today` still sums raw `workout_trimp` across all workouts for day `D` (`123.6` -> daily `strain = 13.3`), preserving WHOOP's sub-additive logarithmic curve.

## Sync engine & CLI contract

### Callable Python API (for Slice 3 & CLI)

Exported from `src/fitbit_air/google_health_sync.py`:

```python
DEFAULT_INITIAL_LOOKBACK_DAYS = 14
DEFAULT_CATCHUP_OVERLAP_DAYS = 1

def run_google_health_sync(
    db_path: Path | str | None = None,
    *,
    start_date: date | None = None,
    end_date: date | None = None,
    dry_run: bool = False,
    token_path: Path | str | None = None,
    http_client: httpx.Client | None = None,
    data_types: Sequence[str] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> GoogleHealthSyncResult: ...
```

- **Default date window (`America/Chicago`):**
  - `resolved_end = end_date or _today_chicago()`.
  - If `start_date` is omitted: look up `google_health_sync_state` for `data_type = "all"`. If `last_synced_date` exists, start at `min(date.fromisoformat(last_synced_date) - timedelta(days=1), resolved_end)` (1-day overlap to catch late sleep/vitals processing and workout edits). On first run (no prior sync), start at `resolved_end - timedelta(days=13)` (14 inclusive days — enough to establish a 7-day Recovery baseline immediately and within Google's 14-day rollup cap).
  - Raise `ValueError` if `resolved_start > resolved_end`.
- **`dry_run=True`:** Authenticates, fetches, parses, and computes per-activity strain without inserting/updating rows or mutating `google_health_sync_state`.
- **Partial consent:** If a subset of data types return `HTTP 403` (`PERMISSION_DENIED`), record those types as `"forbidden"` with a warning and finish syncing the granted types (`result.status = "partial"`). If **every** requested data type returns `403`, raise `GoogleAuthError`.
- **Sync state update:** When `not dry_run`, upsert `google_health_sync_state` for each synced data type and for `"all"` (`last_synced_date = resolved_end.isoformat()`, `last_synced_at = utc_now_iso`, `last_status = result.status`).

### CLI (`fitbit-air-sync`)

Invocable via `uv run fitbit-air-sync` or `uv run python -m fitbit_air.google_health_sync`:
- `--db PATH` — SQLite path (default: `$FITBIT_AIR_DB` if non-empty, else `fitbit_air.db`).
- `--from YYYY-MM-DD` — Inclusive start date (`America/Chicago`; default: catch-up from last sync or 14-day initial lookback).
- `--to YYYY-MM-DD` — Inclusive end date (`America/Chicago`; default: today in `America/Chicago`).
- `--dry-run` — Fetch and parse without writing to SQLite.
- `--token-path PATH` — Override token file path (default: `$FITBIT_AIR_GOOGLE_TOKEN_PATH`, else `~/.config/fitbit-air/google_tokens.json`).
- **Output:** Concise per-type summary printed to `stdout`; warnings and actionable errors printed to `stderr`.
- **Exit codes:**
  - `0`: Sync succeeded (`ok` or `partial` with warnings on `stderr`).
  - `1`: API / network / unexpected runtime error.
  - `2`: Invalid CLI arguments or date range (`argparse`).
  - `3`: OAuth authentication error (`GoogleAuthRequiredError`, `GoogleTokenExpiredError`, or all scopes `403`) — prints plain-English instructions to re-authorize at `/auth/google/start`.

## Testing plan

**Hard rule:** Zero live network calls in `pytest`. All Google OAuth and Google Health API requests MUST use `httpx.MockTransport` serving committed fixtures under `tests/fixtures/google_health/`.

1. **Fixtures (`tests/fixtures/google_health/`):**
   - Span 8 calendar days (`2026-03-01` .. `2026-03-08`, so `2026-03-08` has 7 prior baseline days `[03-01..03-07]` for Recovery scoring!).
   - Keep `heart_rate_page1.json` and `heart_rate_page2.json` small (~10–20 representative samples covering the fixture workouts plus a couple daytime readings, linked via `nextPageToken`) so fixtures stay `< 20 KB` total.
   - Include: a main sleep + same-day nap in `sleep.json`; an intentional missing SpO2 day; a workout with `metricsSummary.averageHeartRateBeatsPerMinute` + `activeDuration < interval`; a workout without summary avg HR (testing HR-sample fallback); and an `active-zone-minutes` rollup omitting a zero-valued zone key.
2. **`tests/test_google_auth.py`:**
   - `GET /auth/google/start` returns `302` to Google OAuth with exact 3 minimum scopes, `access_type=offline`, `prompt=consent`, `response_type=code`, `redirect_uri`, and `state`; returns `503` when client env vars are missing.
   - `GET /auth/google/callback` exchanges `code` via mocked token endpoint, writes token JSON atomically to `tmp_path` with `0o600` permissions, returns `200` without leaking tokens/secrets, rejects replayed/invalid `state` (`400`), and surfaces `?error=access_denied` (`400`).
   - Automatic refresh updates the token file when `expires_at` is past; `HTTP 400 {"error": "invalid_grant"}` raises `GoogleTokenExpiredError` mentioning 7-day Testing-mode expiry and `/auth/google/start`; missing token file raises `GoogleAuthRequiredError`.
3. **`tests/test_google_health_sync.py`:**
   - **Additive migration:** Create a pre-Slice-4 DB using only original Slice 1 `DDL` + seeded rows, call `db.init_db(conn)` twice, verify existing rows survive and all new columns/tables/indexes exist.
   - **Full fixture sync & API contract checks:** Assert captured mock requests use `sleep.interval.end_time` (never `start_time`), snake_case filter prefixes vs kebab-case paths, `POST :dailyRollUp` with `CivilDateTime` `range.start`/`range.end` (the strict mock returns 400 for a flat `Date`), and pagination across `heart_rate_page1.json` -> `heart_rate_page2.json`. Assert rows exist in `daily_sleep`, `daily_rhr`, `daily_hrv`, `workouts` (with exact `external_id`, `trimp`, `strain`), `sleep_stages`, `daily_respiratory_rate`, `daily_spo2`, `daily_skin_temp`, `daily_activity`, `hr_samples`, and `google_health_sync_state`.
   - **Idempotency:** Run `run_google_health_sync` twice for the same range -> identical row counts across every table (zero duplicate workouts or HR samples); modify a fixture value and re-sync -> existing row updates in place.
   - **Edge cases:** Main sleep beats nap; SpO2 gap does not fail sync; workout HR fallback & `activeDuration` work; `America/Chicago` timezone attribution works across UTC day boundaries; catch-up window uses `last_synced_date - 1d`; `--dry-run` leaves SQLite unmodified; `401` triggers one refresh + retry; `429` triggers retry without sleeping; partial `403` completes remaining types with `status="partial"`.
   - **CLI:** `fitbit-air-sync` exits `0` against mocked HTTP and exits `3` (non-zero) with clear re-auth instructions on `stderr` when tokens are missing or expired (`invalid_grant`).
   - **End-to-end `/today` score change:** Query `GET /today?date=2026-03-08` on an empty DB (`sleep` missing, `recovery` missing, `strain == 0.0`), run fixture sync, query `GET /today?date=2026-03-08` again -> `sleep`, `strain`, and `recovery` all become `"ok"` with exact hand-verified values, and top-level response keys stay `{"date", "recovery", "strain", "sleep", "acwr"}`.
4. **Existing test compatibility (`tests/test_seed.py`):**
   - Localized 1-line edit in `test_seed_value_ranges` (`for _id, day, start, duration, avg_hr, max_hr, sport, *_extra in workouts:`) so `SELECT * FROM workouts` tolerates the 3 additive columns.

## README updates

Append a plain-English **Google Health Sync** section to `README.md` covering:
1. One-time Google Cloud project setup: create/select project, enable the **Google Health API**, configure the **OAuth consent screen** as **External** in **Testing** mode, add Joseph's Google email under **Test users**, and add the 3 read-only Google Health scopes.
2. Create an OAuth 2.0 **Web application** client ID and add `http://127.0.0.1:8000/auth/google/callback` to **Authorized redirect URIs** (noting no public verification or CASA audit is needed in Testing mode).
3. Export environment variables (`GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, optional `GOOGLE_OAUTH_REDIRECT_URI` and `FITBIT_AIR_GOOGLE_TOKEN_PATH`) — with an explicit reminder never to commit secrets or token files.
4. First authorization: start the API (`FITBIT_AIR_DB=fitbit_air.db uv run uvicorn fitbit_air.api:app`), open `http://127.0.0.1:8000/auth/google/start` in a browser, click through Google's "unverified app" Testing-mode screen, and grant permissions.
5. First manual sync: `uv run fitbit-air-sync --db fitbit_air.db` (and `--from` / `--to` / `--dry-run` examples).
6. Weekly maintenance note: Testing-mode refresh tokens expire every 7 days; when `fitbit-air-sync` reports an expired token, re-open `/auth/google/start` alongside the weekly iOS sideload.

## Acceptance checklist

1. **AC-1 (Packaging & minimal shared edits):** `httpx` is in `[project].dependencies`, `uv.lock` is in sync (`uv sync --locked` passes under Python 3.13), `fitbit-air-sync` console script is registered, `.gitignore` ignores local token/client-secret files, and no secrets, tokens, or personal DBs are committed.
2. **AC-2 (Additive migration & backwards compatibility):** `src/fitbit_air/migrations/slice_04_google_health.py` adds `workouts.external_id`, `workouts.trimp`, `workouts.strain`, `idx_workouts_external_id`, and the 7 new tables (`daily_respiratory_rate`, `daily_spo2`, `daily_skin_temp`, `daily_activity`, `hr_samples`, `sleep_stages`, `google_health_sync_state`). `db.init_db` upgrades an existing Slice 1 DB without data loss and is idempotent on repeat calls.
3. **AC-3 (OAuth routes & token security):** `GET /auth/google/start` redirects (`302`) to Google OAuth with only the 3 minimum read-only scopes, `access_type=offline`, `prompt=consent`, and CSRF `state`. `GET /auth/google/callback` validates/consumes `state`, exchanges the code via mocked HTTP, saves tokens atomically outside the repo (`FITBIT_AIR_GOOGLE_TOKEN_PATH`, mode `0o600`), and returns `200` without leaking tokens or secrets.
4. **AC-4 (Token refresh & 7-day expiry handling):** Expired access tokens refresh automatically and persist updated credentials; `invalid_grant` raises `GoogleTokenExpiredError` (and exits `fitbit-air-sync` with exit code `3`) with a clear message instructing Joseph to re-visit `/auth/google/start`.
5. **AC-5 (Google Health API v4 contract):** Client targets `https://health.googleapis.com/v4/users/me/dataTypes/{dataType}/dataPoints:reconcile` and `:dailyRollUp` only (zero legacy Fitbit Web API URLs), filters `sleep` by `sleep.interval.end_time`, uses snake_case filter prefixes, follows `nextPageToken`, and retries `429`/`503`/`504` and single `401` refreshes cleanly.
6. **AC-6 (All 10 data types mapped & stored):** Fixture sync populates `daily_sleep`, `sleep_stages`, `daily_rhr`, `daily_hrv`, `daily_respiratory_rate`, `daily_spo2`, `daily_skin_temp`, `daily_activity` (steps + AZM), `hr_samples`, `workouts`, and `google_health_sync_state` using `America/Chicago` dates, main-sleep selection, SpO2 gap tolerance, and workout HR derivation (`activeDuration` + `hr_samples` max/avg HR).
7. **AC-7 (Per-activity Strain):** Imported workouts store `trimp` and `strain` computed directly via `scoring.score_strain` / `scoring.workout_trimp` (zero changes to `src/fitbit_air/scoring.py`), matching the Slice 1 Banister TRIMP formula and `0.0–21.0` scale.
8. **AC-8 (Idempotent upserts):** Re-running `run_google_health_sync` for the same window produces identical row counts across every table (no duplicate workouts, HR samples, or daily records), and modified upstream values update in place.
9. **AC-9 (Callable sync function & CLI):** `run_google_health_sync(...)` is importable for Slice 3's scheduler, supports default catch-up (`last_synced_date - 1d` or 14-day initial window) and `dry_run=True`, and `fitbit-air-sync` supports `--db`, `--from`, `--to`, `--dry-run`, `--token-path`, exiting `0` on success and non-zero (`3`) on auth failure.
10. **AC-10 (`GET /today` unchanged contract & real score change):** `GET /today` schema is unchanged; after syncing committed fixtures into an empty DB, `GET /today?date=2026-03-08` transitions `sleep`, `strain`, and `recovery` from empty/missing to `"ok"` with exact hand-verified scores.
11. **AC-11 (Offline tests & README):** Committed fixtures under `tests/fixtures/google_health/` are compact and realistic; `uv run pytest` passes with zero live network calls, zero failures, and no changes to `ios/`; `README.md` documents the GCP Testing-mode setup, env vars, first auth, first sync, and weekly re-auth.
12. **AC-12 (Scope hygiene):** None of the listed Non-goals (scheduler/cron/Tailscale, iOS changes, Sleep Coach UI, AI coach, Strava, IRN/ECG/nutrition/write scopes, live API calls in tests) exist in the implementation.
