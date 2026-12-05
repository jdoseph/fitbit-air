# Slice 05 — Sleep Detail & Nightly Vitals

**Product:** Fitbit Air (personal WHOOP + Google Health replacement for Joseph Do)
**Stack:** Python 3.13, FastAPI, stdlib `sqlite3` / `zoneinfo` / `statistics`, `pytest`, SwiftUI iOS 17+ (`FitbitAir`), XcodeGen (`ios/project.yml`), XCTest
**Source of Truth:** `docs/ARCHITECTURE.md` §4 (Sleep, Readiness score, Respiratory rate, SpO2, Skin temperature), §5 (Slice 5), §6, §7 (items 1, 9, 10)
**Schema Compatibility:** `/workspace/foreman/prompts/pr4-compatible-tables.sql` (open PR #4 `feature/slice-04-google-health-import`)

## Goal

Deliver the full Sleep detail experience, Unified Readiness score, and nightly Vitals alerting on top of the Slice 1–3 backend and iPhone app:
- Add an idempotent SQL migration (`005_sleep_vitals.sql`) creating the exact four PR #4-compatible tables (`sleep_stages`, `daily_respiratory_rate`, `daily_spo2`, `daily_skin_temp`).
- Add pure, deterministic, unit-testable scoring for sleep stages, 7-day sleep debt & nightly sleep need, weekly bedtime/wake consistency, rule-based bedtime coaching, unified Readiness (derived from Recovery + 7-day sleep debt), and 30-day baseline out-of-range vitals alerts.
- Expose three bearer-authenticated endpoints (`GET /sleep`, `GET /vitals`, `GET /readiness`) defaulting to today in `America/Chicago`, without changing `GET /today` or `/health`.
- Extend the deterministic 60-day `fitbit-air-seed` fixture to populate stages, vitals, realistic alert nights, and missing SpO2 nights so Joseph can immediately inspect every UI state.
- Add SwiftUI `SleepDetailView` and `VitalsView` (including a compact Readiness card) reached via `NavigationLink` from `TodayView` (zero new root tabs), backed by fixture-driven XCTests with zero network calls.

## Non-goals

Explicitly out of scope for Slice 5 (deferred to other slices or permanently cut):
- **Google OAuth 2.0, Google Health API v4 sync, or any live external API calls** (Slice 4 / PR #4). Real sensor values arrive once PR #4 merges; Slice 5 fills screens with deterministic seed data today.
- **Changing `GET /today` response fields** (keep the Slice 1–3 JSON contract identical so PR #4 and Slice 2/3 iOS decoders stay conflict-free).
- **AI coach tab, Anthropic/Claude calls, persistent coach memory, or $5/mo budget cap** (Slice 6 / PR #3). Slice 5's bedtime coach is strictly rule-based, not a chat.
- **Journal / daily habit check-ins & correlation engine** (Slice 7).
- **Naps / nap subtraction in sleep need** — deferred because neither `main` nor PR #4 stores nap records. Do **not** invent a nap table or nap importer.
- **Nutrition/hydration/weight logging** (Slice 11), **per-workout strain UI** (Slice 9), or **HRV/RHR multi-week trend charts** beyond what Recovery/Readiness already computes (Slice 9).
- **SMS / texting, APNs push notifications, HealthKit, or paid Apple Developer capabilities** (free Apple ID weekly sideload constraint stands; alerts appear in-app only).
- **ECG / heart screener** — Fitbit Air has no ECG sensor (`ARCHITECTURE.md` §4 & §7 item 1).
- **Adding `daily_activity`, `hr_samples`, `google_health_sync_state`, or `ALTER TABLE workouts`** (owned by PR #4).

## Parallel PR conflicts

Open PRs touching shared files in parallel with Slice 5 (repeat this note in the Slice 5 PR description):
- **PR #4 (`feature/slice-04-google-health-import`):** creates the same four tables (`sleep_stages`, `daily_respiratory_rate`, `daily_spo2`, `daily_skin_temp`) and edits `api.py`, `db.py`, `migrations/__init__.py`, `models.py`, `pyproject.toml`, and `tests/test_seed.py`. PR #4 currently uses a Python migration while `main` uses `NNN_*.sql`; Slice 5 uses `005_sleep_vitals.sql` only, with identical `CREATE TABLE IF NOT EXISTS` statements, so both PRs can land on the same SQLite database.
- **PR #3 (`feature/slice-06-coach-feed`):** adds `006_coach_feed.sql`, an `include_router` line in `api.py`, a `db.py` init hook, `pyproject.toml` edits, and converts `FitbitAirApp.swift` into a `Today | Coach` `TabView`.

**Conflict-minimization rules for Slice 5:**
- Leave `db.py`, `models.py`, `scoring.py`, `migrations/__init__.py`, `pyproject.toml`, `tests/test_seed.py`, `ios/project.yml`, `ios/FitbitAir/FitbitAirApp.swift`, `ios/FitbitAir/Models.swift`, `ios/FitbitAir/TodayClient.swift`, `ios/FitbitAir/TodayViewModel.swift`, and `ios/FitbitAir/SettingsSheet.swift` **untouched**.
- Keep edits to `api.py`, `seed.py`, `tests/test_migrations.py`, `ios/FitbitAir/TodayView.swift`, and `README.md` minimal and strictly localized.
- Put all new Slice 5 logic, schemas, Swift views/view models, and tests in new Slice 5-owned files.

## Layout

```text
docs/specs/slice-05-sleep-vitals.md                      # This spec
README.md                                                # Localized edit: add short "Sleep & Vitals" section
src/fitbit_air/
  migrations/
    005_sleep_vitals.sql                                 # New: 4 PR #4-compatible CREATE TABLE IF NOT EXISTS tables
  sleep_vitals_models.py                                 # New: dataclasses + Pydantic schemas for /sleep, /vitals, /readiness
  sleep_vitals_db.py                                     # New: SQLite upserts, point/window reads, seed_sleep_vitals helper
  sleep_detail.py                                        # New: pure stdlib-only scoring (stages, need/debt, consistency, readiness, vitals, bedtime coach)
  sleep_vitals_api.py                                    # New: FastAPI APIRouter for GET /sleep, GET /vitals, GET /readiness
  api.py                                                 # Localized edit ONLY: 2 lines at bottom to include_router(sleep_vitals_router)
  seed.py                                                # Localized edit ONLY: clear & seed sleep_stages + 3 vitals inside existing transaction
tests/
  test_migrations.py                                     # Localized edit ONLY: allow 005_sleep_vitals in test_migrates_pre_slice3_database
  test_sleep_vitals_db.py                                # New: 005 migration checks, idempotence, CHECK constraints, repo window queries
  test_sleep_detail_scoring.py                           # New: pure-module check + pinned worked examples & edge cases for all 6 scorers
  test_sleep_vitals_seed.py                              # New: stages/asleep/in-bed invariants, alert nights, missing SpO2, determinism
  test_sleep_vitals_api.py                               # New: 401/200 auth, /sleep, /vitals, /readiness, Chicago date default, /today unchanged
ios/
  FitbitAir/
    SleepVitalsModels.swift                              # New: Decodable models (explicit CodingKeys) + pure display formatters
    SleepVitalsClient.swift                              # New: SleepVitalsEndpoint + protocols + URLSessionTodayClient extension
    SleepDetailViewModel.swift                           # New: @MainActor ObservableObject for GET /sleep
    VitalsViewModel.swift                                # New: @MainActor ObservableObject for GET /vitals + GET /readiness
    SleepDetailView.swift                                # New: Sleep summary, stages bar, need/debt, consistency, bedtime coach
    VitalsView.swift                                     # New: Compact Readiness card, alert banners, 3 nightly vital cards
    TodayView.swift                                      # Localized edit ONLY: NavigationLink on Sleep card + Readiness & Vitals entry card
  FitbitAirTests/
    Fixtures/
      sleep_detail_ok.json                               # New: real GET /sleep payload (all sections ok)
      sleep_detail_missing.json                          # New: real GET /sleep payload (empty DB + default_schedule coach)
      vitals_with_alert_and_missing_spo2.json            # New: real GET /vitals payload (active alert + missing SpO2)
      readiness_ok.json                                  # New: real GET /readiness payload (ok)
      readiness_insufficient_baseline.json               # New: real GET /readiness payload (insufficient_baseline)
    Slice05Tests.swift                                   # New: fixture decoding, URL builder, formatters, ViewModel states (zero network)
```

Note on `ios/project.yml`: XcodeGen already declares `sources: [{path: FitbitAir}]` and `sources: [{path: FitbitAirTests}]`, so all new `.swift` files under `ios/FitbitAir/` and all new `.swift` + fixture `.json` files under `ios/FitbitAirTests/` are compiled and bundled automatically without editing `ios/project.yml`.

## Data model & migration

### Additive migration (`src/fitbit_air/migrations/005_sleep_vitals.sql`)

Applied automatically in filename order by the existing runner `apply_migrations(conn)` in `src/fitbit_air/migrations/__init__.py` (called by `db.init_db(conn)` / `db.get_connection(...)`). Do **not** modify `migrations/__init__.py` or `db.DDL`. No Slice-5-only tables are needed; all derived scores are computed on read.

The DDL below MUST match `/workspace/foreman/prompts/pr4-compatible-tables.sql` verbatim (exact table names, column names, types, defaults, and `CHECK` constraints):

```sql
-- Slice 5: sleep stages & nightly vitals tables (PR #4-compatible, additive, idempotent).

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
```

### Repository helpers (`src/fitbit_air/sleep_vitals_db.py`)

Keep `src/fitbit_air/db.py` unchanged. `sleep_vitals_db.py` defines:
- Constant `SLEEP_VITALS_TABLES = ("sleep_stages", "daily_respiratory_rate", "daily_spo2", "daily_skin_temp")`.
- Frozen dataclasses (imported from `sleep_vitals_models.py`):
  - `SleepStagesRecord(date, external_id, start_time, end_time, awake_min, light_min, deep_min, rem_min, to_fall_asleep_min, after_wake_up_min)`
  - `RespiratoryRateRecord(date, breaths_per_min)`
  - `Spo2Record(date, avg_pct, lower_bound_pct, upper_bound_pct, stddev_pct)`
  - `SkinTempRecord(date, nightly_c, baseline_c, delta_c, relative_stddev_30d)`
- Window-bound helpers:
  - `vitals_baseline_bounds(target: date) -> tuple[date, date]`: inclusive `[target - 30d, target - 1d]` (strictly excludes `target`, identical to `db.recovery_baseline_bounds`).
  - `sleep_window_bounds(target: date) -> tuple[date, date]`: inclusive `[target - 6d, target]` (7 calendar days ending on `target`).
- Upserts (all accept `*, commit: bool = True` so `seed.py` can batch inside a single transaction with `commit=False`):
  - `upsert_sleep_stages(conn, day, *, awake_min, light_min, deep_min, rem_min, external_id=None, start_time=None, end_time=None, to_fall_asleep_min=None, after_wake_up_min=None, commit=True) -> None`
  - `upsert_respiratory_rate(conn, day, breaths_per_min, *, commit=True) -> None`
  - `upsert_spo2(conn, day, avg_pct, *, lower_bound_pct=None, upper_bound_pct=None, stddev_pct=None, commit=True) -> None`
  - `upsert_skin_temp(conn, day, nightly_c, *, baseline_c=None, delta_c=None, relative_stddev_30d=None, commit=True) -> None`
  - `clear_sleep_vitals_tables(conn, *, commit=True) -> None` (deletes all rows from `SLEEP_VITALS_TABLES`).
- Point reads (`day: date | str`):
  - `get_sleep_stages(conn, day) -> SleepStagesRecord | None`
  - `get_respiratory_rate(conn, day) -> RespiratoryRateRecord | None`
  - `get_spo2(conn, day) -> Spo2Record | None`
  - `get_skin_temp(conn, day) -> SkinTempRecord | None`
- Window reads (inclusive `BETWEEN start_date AND end_date`, ordered `ORDER BY date ASC`):
  - `get_sleep_window(conn, start_date, end_date) -> list[SleepRecord]` (reads `daily_sleep` without editing `db.py`)
  - `get_sleep_stages_window(conn, start_date, end_date) -> list[SleepStagesRecord]`
  - `get_respiratory_rate_window(conn, start_date, end_date) -> list[float]`
  - `get_spo2_window(conn, start_date, end_date) -> list[float]`
  - `get_skin_temp_delta_window(conn, start_date, end_date) -> list[float]` — selects effective nightly deviation `COALESCE(delta_c, CASE WHEN baseline_c IS NOT NULL THEN nightly_c - baseline_c ELSE NULL END)` filtered `IS NOT NULL` (never treats raw absolute `nightly_c` as a deviation when `baseline_c` and `delta_c` are both `NULL`).
- Helper `effective_skin_temp_delta(record: SkinTempRecord | None) -> float | None`: returns `None` if `record is None`, else `record.delta_c` if `record.delta_c is not None`, else `record.nightly_c - record.baseline_c` if `record.baseline_c is not None`, else `None`.

## Scoring & bedtime coach

All Slice 5 scoring lives in `src/fitbit_air/sleep_detail.py` and MUST be **pure**: stdlib + `fitbit_air.scoring` imports only, zero DB/filesystem/clock/env/network I/O. Functions NEVER raise `ZeroDivisionError` or crash on missing, non-finite (`NaN`/`Inf`), or degenerate inputs.

**Shared types & conventions:**
- Reuse `Status` (`"ok" | "missing_data" | "insufficient_baseline" | "zero_chronic_load" | "invalid_data"`), `RecoveryZone` (`"green" | "yellow" | "red"`), `recovery_zone`, `clamp`, `BASELINE_WINDOW_DAYS = 30`, and `MIN_BASELINE_DAYS = 7` from `fitbit_air.scoring`.
- Additional literals in `sleep_detail.py`:
  - `AlertSeverity = Literal["none", "warning", "critical"]`
  - `AlertDirection = Literal["high", "low"]`
  - `VitalMetricName = Literal["respiratory_rate", "spo2", "skin_temp"]`
  - `BedtimeBasis = Literal["personalized", "default_schedule"]`
- Rounding: Python built-in `round(...)` applied only at final output fields (intermediate calculations use IEEE-754 `float`). Alert severities and zones are assigned from rounded `z_score` / `value` so displayed numbers and badges never disagree.

### 1. Sleep Stages (`score_sleep_stages`)

**Signature:**
`score_sleep_stages(awake_min: int | None, light_min: int | None, deep_min: int | None, rem_min: int | None, to_fall_asleep_min: int | None = None, after_wake_up_min: int | None = None) -> SleepStagesResult`

- Guards (strictly in order):
  1. Any of `(awake_min, light_min, deep_min, rem_min)` is `None` -> `status="missing_data"`, all numeric fields `None`, `detail="No sleep stage breakdown recorded for this date."`.
  2. Any of `(awake_min, light_min, deep_min, rem_min)` `< 0`, or optional `to_fall_asleep_min < 0` or `after_wake_up_min < 0` -> `status="invalid_data"`, all numeric fields `None`, `detail="Sleep stage minutes must be >= 0."`.
  3. `total_stage_min = awake_min + light_min + deep_min + rem_min == 0` -> `status="missing_data"`, all numeric fields `None`, `detail="Sleep stage breakdown has zero total minutes."` (never render fake `0%` bars for empty rows).
- Formula (`status="ok"`, `detail=None`):
  - `total_stage_min = awake_min + light_min + deep_min + rem_min`
  - `total_asleep_stage_min = light_min + deep_min + rem_min`
  - `restorative_min = deep_min + rem_min`
  - `awake_pct = round(100.0 * awake_min / total_stage_min, 1)`
  - `light_pct = round(100.0 * light_min / total_stage_min, 1)`
  - `deep_pct = round(100.0 * deep_min / total_stage_min, 1)`
  - `rem_pct = round(100.0 * rem_min / total_stage_min, 1)`
  - `restorative_pct = round(100.0 * restorative_min / total_stage_min, 1)`
  - Pass through `to_fall_asleep_min` and `after_wake_up_min` unchanged.

**Worked examples (pinned by tests):**
| Case | `(awake, light, deep, rem)` | `total` / `asleep` / `restorative` | `(awake%, light%, deep%, rem%, rest%)` | `status` |
|---|---|---|---|---|
| Balanced night | `(40, 220, 90, 110)` | `460 / 420 / 200` | `(8.7, 47.8, 19.6, 23.9, 43.5)` | `"ok"` |
| Zero awake | `(0, 240, 100, 100)` | `440 / 440 / 200` | `(0.0, 54.5, 22.7, 22.7, 45.5)` | `"ok"` |
| All-zero row | `(0, 0, 0, 0)` | `None` | `None` | `"missing_data"` |
| Missing row | `(None, None, None, None)` | `None` | `None` | `"missing_data"` |
| Negative stage | `(-5, 200, 80, 90)` | `None` | `None` | `"invalid_data"` |

### 2. Sleep Need & 7-Day Sleep Debt (`score_sleep_need_and_debt`)

**Constants:**
- `SLEEP_DEBT_WINDOW_DAYS = 7` (inclusive window `[D - 6d, D]`)
- `MAX_SLEEP_DEBT_MIN = 360.0` (6-hour cap)
- `DEBT_REPAYMENT_FRACTION = 0.25` (tonight repays 25% of 7-day debt)
- `MAX_DEBT_CONTRIBUTION_MIN = 90.0` (cap nightly debt repayment at +90 min)
- `STRAIN_SLEEP_MIN_PER_POINT = 2.0` (0..21 strain adds 0..42 min)
- `MAX_RECOMMENDED_NEED_MIN = 660` (11-hour upper clamp, or `base_need_min` if user's base exceeds 660)

**Input dataclass:** `SleepNightInput(time_asleep_min: float, sleep_need_min: float | None = None)` (ordered **oldest -> newest** for recorded nights in `[D - 6d, D]`; unrecorded nights are omitted, never fabricated as zero sleep).

**Signature:**
`score_sleep_need_and_debt(nights: Sequence[SleepNightInput], default_sleep_need_min: float = 480.0, today_sleep_need_min: float | None = None, today_strain: float | None = None) -> SleepNeedDebtResult`

- Guards (strictly in order):
  1. Non-finite inputs (`default_sleep_need_min`, `today_sleep_need_min` if set, `today_strain` if set, or any night's `time_asleep_min`/`sleep_need_min`) -> `status="invalid_data"`.
  2. `default_sleep_need_min <= 0`, or (`today_sleep_need_min is not None and today_sleep_need_min <= 0`), or (`today_strain is not None and today_strain < 0`), or any night has `time_asleep_min < 0` or (`sleep_need_min is not None and sleep_need_min <= 0`) -> `status="invalid_data"`.
  3. Compute `base_need = round(today_sleep_need_min if today_sleep_need_min is not None else default_sleep_need_min)`.
  4. If `len(nights) == 0` -> `base_need_min=base_need`, `debt_min=None`, `debt_contribution_min=None`, `strain_contribution_min=None`, `recommended_need_min=None`, `nights_counted=0`, `window_days=7`, `status="missing_data"`, `detail="No sleep records in the 7-day window."`.
- Formula (`status="ok"`, `detail=None`):
  - Chronological running balance over `nights` (oldest -> newest in `[D - 6d, D]`):
    ```python
    debt = 0.0
    for night in nights:
        need_i = night.sleep_need_min if night.sleep_need_min is not None else default_sleep_need_min
        debt = clamp(debt + (need_i - night.time_asleep_min), 0.0, MAX_SLEEP_DEBT_MIN)
    ```
    - Shortfalls (`need_i > asleep`) increase debt.
    - Subsequent surplus sleep (`asleep > need_i`) pays down existing debt 1:1, floored at `0.0` after each night (cannot pre-bank negative debt before a shortfall).
    - Capped at `360` minutes (6 hours) after each night.
  - `debt_min = round(debt)` (`int`)
  - `debt_contribution_min = round(clamp(DEBT_REPAYMENT_FRACTION * debt, 0.0, MAX_DEBT_CONTRIBUTION_MIN))` (`int`)
  - `strain_val = 0.0 if today_strain is None else clamp(today_strain, 0.0, 21.0)`
  - `strain_contribution_min = round(STRAIN_SLEEP_MIN_PER_POINT * strain_val)` (`int`)
  - `upper_cap = max(base_need, MAX_RECOMMENDED_NEED_MIN)`
  - `recommended_need_min = min(base_need + debt_contribution_min + strain_contribution_min, upper_cap)` (`int`)
  - `nights_counted = len(nights)`, `window_days = 7`.
  - *(Naps are not subtracted; nap storage is deferred — see Non-goals.)*

**Worked examples (`default_sleep_need_min = 480`, pinned by tests):**
| Case | `nights` `(asleep, need)` oldest -> newest | `strain` | `debt_min` | `debt_contrib` | `strain_contrib` | `recommended_need_min` | `status` |
|---|---|---:|---:|---:|---:|---:|---|
| Steady 5-night deficit | `[(420, 480)] * 5` | `10.0` | `300` | `75` | `20` | `575` | `"ok"` |
| Deficit then surplus payback | `[(420, 480), (420, 480), (510, 480)]` | `0.0` | `90` | `22` | `0` | `502` | `"ok"` |
| Surplus before deficit (no pre-bank) | `[(540, 480), (420, 480)]` | `0.0` | `60` | `15` | `0` | `495` | `"ok"` |
| Capped heavy debt + max strain | `[(360, 480)] * 7` | `21.0` | `360` | `90` | `42` | `612` | `"ok"` |
| Zero debt rest day | `[(480, 480)] * 7` | `0.0` | `0` | `0` | `0` | `480` | `"ok"` |
| No sleep records | `[]` | `0.0` | `None` | `None` | `None` | `None` (`base=480`) | `"missing_data"` |

### 3. Sleep Consistency (`score_sleep_consistency`)

**Constants:**
- `CONSISTENCY_WINDOW_DAYS = 7` (inclusive `[D - 6d, D]`)
- `MIN_CONSISTENCY_NIGHTS = 4`
- `CONSISTENCY_MAX_SD_MIN = 120.0` (2-hour combined SD maps to score `0`)

**Timestamp parsing helper (`parse_local_clock_minutes`):**
- Input: ISO-8601 string `timestamp` (`YYYY-MM-DDTHH:MM:SSZ`, offset string, or naive local ISO string) and `tz_name: str = "America/Chicago"`.
- Trailing `Z`/`z` -> `+00:00`; parse via `datetime.fromisoformat`.
- If timezone-aware, convert via `.astimezone(ZoneInfo(tz_name))`; if naive, treat as already in `America/Chicago` wall time.
- Return `dt.hour * 60.0 + dt.minute + dt.second / 60.0` in `[0.0, 1440.0)`.
- Clock wrapping to avoid midnight-seam blowup:
  - **Bedtime axis (midnight-centered, seam at noon):** `bed_centered = m - 1440.0 if m >= 720.0 else m` (maps `22:30 -> -90`, `23:45 -> -15`, `00:00 -> 0`, `00:15 -> +15`).
  - **Wake-time axis (linear from midnight):** `wake = m` in `[0.0, 1440.0)`.
- Clock formatting helper `format_clock_hhmm(minutes_from_midnight: float) -> str`: `total = round(minutes_from_midnight) % 1440; return f"{total // 60:02d}:{total % 60:02d}"`.

**Signature:**
`score_sleep_consistency(night_times: Sequence[tuple[str | None, str | None]], tz_name: str = "America/Chicago") -> SleepConsistencyResult`

- Filtering & guards (strictly in order):
  1. For each `(start_time, end_time)` in `night_times`: skip if either is `None` or blank after `.strip()`. If both are non-blank, parse both with `parse_local_clock_minutes(..., tz_name)`; if either fails to parse, return `status="invalid_data"`, `detail="Invalid ISO-8601 sleep timestamp."`.
  2. `nights_counted = len(parsed_pairs)`.
  3. If `nights_counted == 0` -> `value=None`, all stats `None`, `nights_counted=0`, `window_days=7`, `status="missing_data"`, `detail="No sleep start/end timestamps in the last 7 days."`.
  4. If `nights_counted < 4` -> `value=None`, all stats `None`, `nights_counted=nights_counted`, `window_days=7`, `status="insufficient_baseline"`, `detail=f"Need at least 4 nights with bedtime and wake times in the last 7 days (have {nights_counted})."`.
- Formula (`status="ok"`, `detail=None`, using population std `statistics.pstdev`, `ddof=0`):
  - `bedtime_sd = pstdev(bed_centered_list)`
  - `wake_sd = pstdev(wake_list)`
  - `combined_sd = 0.5 * (bedtime_sd + wake_sd)`
  - `raw = 100.0 * (1.0 - combined_sd / CONSISTENCY_MAX_SD_MIN)`
  - `value = round(clamp(raw, 0.0, 100.0))` (`int`)
  - `bedtime_sd_min = round(bedtime_sd, 1)`
  - `wake_sd_min = round(wake_sd, 1)`
  - `typical_bedtime = format_clock_hhmm(fmean(bed_centered_list))`
  - `typical_wake_time = format_clock_hhmm(fmean(wake_list))`
  - Also retain unrounded `typical_wake_min = fmean(wake_list)` (or derive from `typical_wake_time`) for `suggest_bedtime`.

**Worked examples (Chicago local times, pinned by tests):**
| Case | Bedtimes (`America/Chicago`) | Wake times (`America/Chicago`) | `bedtime_sd_min` | `wake_sd_min` | `typical_bed` / `wake` | Expected `(value, status)` |
|---|---|---|---:|---:|---|---|
| Perfect schedule (4 nights) | `23:00` × 4 | `07:00` × 4 | `0.0` | `0.0` | `23:00` / `07:00` | `(100, "ok")` |
| Midnight wrap (5 nights, UTC CST inputs) | `23:30, 23:45, 00:00, 00:15, 00:30` | `06:45, 07:00, 07:00, 07:15, 07:00` | `21.2` | `9.5` | `00:00` / `07:00` | `(87, "ok")` |
| Moderate spread (4 nights) | `22:30, 23:30, 22:30, 23:30` | `06:30, 07:30, 06:30, 07:30` | `30.0` | `30.0` | `23:00` / `07:00` | `(75, "ok")` |
| Erratic clamp (4 nights) | `21:00, 01:00, 21:00, 01:00` | `05:00, 09:00, 05:00, 09:00` | `120.0` | `120.0` | `23:00` / `07:00` | `(0, "ok")` |
| Thin history (3 nights) | 3 valid pairs | 3 valid pairs | `None` | `None` | `None` / `None` | `(None, "insufficient_baseline")` |
| No timestamps | `[(None, None)]` | `[]` | `None` | `None` | `None` / `None` | `(None, "missing_data")` |

### 4. Unified Readiness (`score_readiness`)

Derived strictly from Slice 1 Recovery (`score_recovery`) plus 7-day sleep debt (`score_sleep_need_and_debt`). Does **not** replace Recovery or ignore Recovery; when 7-day sleep debt is `0`, Readiness equals Recovery identically.

**Constants:**
- `READINESS_DEBT_MIN_PER_POINT = 12.0` (`5` pts penalty per hour of 7-day sleep debt)
- `READINESS_MAX_DEBT_PENALTY = 25.0` (maximum penalty capped at `25` pts, reached at `>= 300` min debt)

**Signature:**
`score_readiness(recovery: RecoveryResult, sleep_debt_min: float | None) -> ReadinessResult`

- Guards (strictly in order):
  1. `recovery.status != "ok"` or `recovery.value is None` -> propagate `status=recovery.status`, `detail=recovery.detail`, all numeric/zone fields `None`.
  2. `sleep_debt_min is None` -> `status="missing_data"`, `detail="Missing 7-day sleep debt."`, all numeric/zone fields `None`.
  3. `not math.isfinite(sleep_debt_min)` or `sleep_debt_min < 0` -> `status="invalid_data"`, `detail="Sleep debt must be a finite number >= 0."`, all numeric/zone fields `None`.
- Formula (`status="ok"`, `detail=None`):
  - `debt_penalty = round(clamp(sleep_debt_min / READINESS_DEBT_MIN_PER_POINT, 0.0, READINESS_MAX_DEBT_PENALTY))` (`int`, `0..25`)
  - `value = int(clamp(recovery.value - debt_penalty, 0, 100))` (`int`, `0..100`)
  - `zone = recovery_zone(value)` (`>= 67` -> `"green"`, `34..66` -> `"yellow"`, `<= 33` -> `"red"`)
  - Return `value`, `zone`, `recovery_score=recovery.value`, `recovery_zone=recovery.zone`, `sleep_debt_min=round(sleep_debt_min)`, `debt_penalty=debt_penalty`, `status="ok"`, `detail=None`.

**Worked examples (pinned by tests):**
| Case | `recovery` `(val, zone, status)` | `sleep_debt_min` | `debt_penalty` | Expected `(value, zone, status)` |
|---|---|---:|---:|---|
| Zero debt (equals Recovery) | `(80, "green", "ok")` | `0` | `0` | `(80, "green", "ok")` |
| Mild 1h debt | `(80, "green", "ok")` | `60` | `5` | `(75, "green", "ok")` |
| Moderate 3h debt (drops zone) | `(80, "green", "ok")` | `180` | `15` | `(65, "yellow", "ok")` |
| Heavy 6h debt (cap 25) | `(80, "green", "ok")` | `360` | `25` | `(55, "yellow", "ok")` |
| Low recovery clamped at 0 | `(20, "red", "ok")` | `300` | `25` | `(0, "red", "ok")` |
| Propagates Recovery baseline | `(None, None, "insufficient_baseline")` | `60` | `None` | `(None, None, "insufficient_baseline")` |

### 5. Out-of-Range Nightly Vitals Alerts (`score_vital_metric`, `score_vitals`)

Evaluates overnight **respiratory rate** (`daily_respiratory_rate.breaths_per_min`), **SpO2** (`daily_spo2.avg_pct`), and **skin temperature deviation** (`daily_skin_temp.delta_c`, relative deviation only — Fitbit Air has no absolute skin-temperature sensor) against each metric's strictly prior 30-day baseline **`[D - 30d, D - 1d]`**. **In-app alerts only; zero SMS, zero push, zero ECG.**

**Constants:**
- `MIN_BASELINE_DAYS = 7` (from `scoring.py`)
- `VITAL_WARNING_Z = 2.0`, `VITAL_CRITICAL_Z = 3.0`
- Std floors (`statistics.pstdev`, `ddof=0`):
  - `RESP_RATE_STD_FLOOR = 0.5` breaths/min
  - `SPO2_STD_FLOOR = 0.5` %
  - `SKIN_TEMP_STD_FLOOR = 0.2` °C
- SpO2 absolute safety floors (applied whenever `today_value` is valid, **even when `len(baseline) < 7`**):
  - `SPO2_WARNING_FLOOR_PCT = 92.0` (`90.0 <= avg_pct < 92.0` -> at least `"warning"`, `"low"`)
  - `SPO2_CRITICAL_FLOOR_PCT = 90.0` (`avg_pct < 90.0` -> `"critical"`, `"low"`)
- Skin temp sanity bound: `MAX_SKIN_TEMP_ABS_DELTA_C = 10.0` °C (negative, zero, and positive values in `[-10.0, 10.0]` are all valid!).

**Per-metric guards & rules (`score_vital_metric`):**
1. **Missing:** `today_value is None` -> `status="missing_data"`, `value=None`, `baseline_mean=None`, `baseline_sd=None`, `baseline_days=len(baseline)`, `normal_low=None`, `normal_high=None`, `z_score=None`, `alert_severity="none"`, `alert_direction=None`. For `spo2`, `detail="No SpO2 reading recorded for this night (motion or low confidence may filter nights)."` **Missing data NEVER fires an alert.**
2. **Invalid:** any non-finite value in `today_value` or `baseline`; or for `respiratory_rate` any value `<= 0`; or for `spo2` any value `<= 0` or `> 100`; or for `skin_temp` any value with `abs(v) > 10.0` -> `status="invalid_data"`, `alert_severity="none"`, `alert_direction=None`, all computed fields `None`.
3. **SpO2 hard-floor check (runs before baseline length check):**
   - For `metric == "spo2"`:
     - If `today_value < 90.0`: `floor_severity = "critical"`, `floor_dir = "low"`
     - Else if `today_value < 92.0`: `floor_severity = "warning"`, `floor_dir = "low"`
     - Else: `floor_severity = "none"`, `floor_dir = None`
   - For `respiratory_rate` and `skin_temp`: `floor_severity = "none"`, `floor_dir = None`.
4. **Insufficient baseline:** if `len(baseline) < 7` -> `status="insufficient_baseline"`, `value=round(today_value, 2)`, `baseline_mean=None`, `baseline_sd=None`, `baseline_days=len(baseline)`, `normal_low=None`, `normal_high=None`, `z_score=None`, `alert_severity=floor_severity`, `alert_direction=floor_dir`, `detail=f"Need at least 7 baseline nights in the prior 30 days (have {len(baseline)})."`.
5. **Full baseline (`len(baseline) >= 7`, `status="ok"`, `detail=None`):**
   - `mean = fmean(baseline)`
   - `sd = max(pstdev(baseline), std_floor)`
   - `z_score = round((today_value - mean) / sd, 2)`
   - `normal_low`: `round(clamp(mean - 2.0 * sd, 0.0, 100.0), 2)` for `spo2`, `round(max(0.0, mean - 2.0 * sd), 2)` for `respiratory_rate`, `round(mean - 2.0 * sd, 2)` for `skin_temp`.
   - `normal_high`: `round(clamp(mean + 2.0 * sd, 0.0, 100.0), 2)` for `spo2`, `round(mean + 2.0 * sd, 2)` for `respiratory_rate` and `skin_temp`.
   - **Z-score alert classification (evaluated on rounded `z_score`):**
     - `respiratory_rate` & `skin_temp` (two-sided):
       - `abs(z_score) >= 3.0` -> `"critical"`, direction `"high"` if `z_score > 0` else `"low"`
       - `2.0 <= abs(z_score) < 3.0` -> `"warning"`, direction `"high"` if `z_score > 0` else `"low"`
       - `abs(z_score) < 2.0` -> `"none"`, `None`
     - `spo2` (one-sided — **low only**; higher SpO2 is never an alert!):
       - `z_score <= -3.0` -> `"critical"`, `"low"`
       - `-3.0 < z_score <= -2.0` -> `"warning"`, `"low"`
       - `z_score > -2.0` -> `"none"`, `None`
   - Combine `floor_severity` and `z_severity` by taking the higher severity (`critical > warning > none`); `alert_direction` is `"low"` when triggered by SpO2 floor or negative z-score, `"high"` when triggered by positive z-score.

**Active alerts assembly (`score_vitals`):**
- Collects one `VitalsAlert` for every metric whose `alert_severity != "none"`.
- Sorted by `(0 if severity == "critical" else 1, metric_order)` where `metric_order = {"spo2": 0, "respiratory_rate": 1, "skin_temp": 2}`.
- Deterministic `message`:
  - SpO2 hard floor (`today_value < 90.0` or `< 92.0` when `z_score is None` or floor severity exceeds z-score severity): `"SpO2 {value:.1f}% is below the {90 if value < 90 else 92}% {'critical' if value < 90 else 'warning'} floor."`
  - Otherwise: `"{Label} {formatted_value} is {abs(z_score):.2f} SD {'above' if direction == 'high' else 'below'} your 30-day baseline."` (e.g., `"Skin temperature +0.65 °C is 3.25 SD above your 30-day baseline."`, `"Respiratory rate 18.0 breaths/min is 3.00 SD above your 30-day baseline."`, `"SpO2 96.0% is 2.00 SD below your 30-day baseline."`).

**Worked examples (pinned by tests):**
Baseline fixtures:
- `RR_B = [14.0]*5 + [16.0]*5` -> exact `mean = 15.0`, `pstdev = 1.0`.
- `SPO2_B = [96.5]*5 + [97.5]*5` -> exact `mean = 97.0`, `pstdev = 0.5`.
- `TEMP_B = [-0.2]*5 + [0.2]*5` -> exact `mean = 0.0`, `pstdev = 0.2`.

| Case | Metric | Today | Baseline | `z_score` | Expected `(status, alert_severity, alert_direction)` |
|---|---|---:|---|---:|---|
| Normal RR | `respiratory_rate` | `15.5` | `RR_B` | `+0.50` | `("ok", "none", None)` |
| Warning high RR | `respiratory_rate` | `17.0` | `RR_B` | `+2.00` | `("ok", "warning", "high")` |
| Critical high RR | `respiratory_rate` | `18.0` | `RR_B` | `+3.00` | `("ok", "critical", "high")` |
| Warning low RR | `respiratory_rate` | `13.0` | `RR_B` | `-2.00` | `("ok", "warning", "low")` |
| Flat RR (0.5 floor) | `respiratory_rate` | `16.0` | `[15.0]*7` | `+2.00` | `("ok", "warning", "high")` |
| High SpO2 (good) | `spo2` | `99.0` | `SPO2_B` | `+4.00` | `("ok", "none", None)` |
| Warning low SpO2 (z) | `spo2` | `96.0` | `SPO2_B` | `-2.00` | `("ok", "warning", "low")` |
| Critical low SpO2 (z) | `spo2` | `95.5` | `SPO2_B` | `-3.00` | `("ok", "critical", "low")` |
| Hard floor SpO2 (no base) | `spo2` | `89.0` | `[]` | `None` | `("insufficient_baseline", "critical", "low")` |
| Warning floor SpO2 (no base) | `spo2` | `91.5` | `[97.0]*3` | `None` | `("insufficient_baseline", "warning", "low")` |
| Missing SpO2 | `spo2` | `None` | `SPO2_B` | `None` | `("missing_data", "none", None)` |
| Normal skin temp | `skin_temp` | `+0.20` | `TEMP_B` | `+1.00` | `("ok", "none", None)` |
| Warning high skin temp | `skin_temp` | `+0.40` | `TEMP_B` | `+2.00` | `("ok", "warning", "high")` |
| Critical high skin temp | `skin_temp` | `+0.65` | `TEMP_B` | `+3.25` | `("ok", "critical", "high")` |
| Warning low skin temp | `skin_temp` | `-0.50` | `TEMP_B` | `-2.50` | `("ok", "warning", "low")` |

### 6. Rule-Based Bedtime Coach (`suggest_bedtime`)

Strictly deterministic, rule-based planner (NOT the Slice 6 Claude coach; not a chat; never sends SMS or push notifications).

**Constants:**
- `DEFAULT_WAKE_TIME_MIN = 420` (`07:00` `America/Chicago`)
- `IN_BED_BUFFER_MIN = 30` (30-minute allowance for sleep onset + brief awakenings)
- `MAX_TARGET_IN_BED_MIN = 720` (12-hour upper bound)
- `BEDTIME_ROUNDING_STEP_MIN = 5` (round wake & bedtime to nearest 5 minutes)

**Signature:**
`suggest_bedtime(base_need_min: int, recommended_need_min: int | None, typical_wake_min: float | None, nights_with_times: int, consistency_score: int | None = None, sleep_debt_min: int | None = None) -> BedtimeCoachResult`

- Guard: `base_need_min <= 0` or (`recommended_need_min is not None and recommended_need_min <= 0`) -> `status="invalid_data"`, all suggestion fields `None`.
- Rule (`status="ok"`, `detail=None`):
  1. `target_sleep_min = recommended_need_min if recommended_need_min is not None else base_need_min`.
  2. `target_in_bed_min = min(target_sleep_min + IN_BED_BUFFER_MIN, MAX_TARGET_IN_BED_MIN)`.
  3. **Personalization vs. thin-data fallback:**
     - If `nights_with_times >= MIN_CONSISTENCY_NIGHTS` (`4`) and `typical_wake_min is not None`:
       - `basis = "personalized"`
       - `wake_rounded = (round(typical_wake_min / 5.0) * 5) % 1440`
     - Else (thin or empty history, `< 4` nights with timestamps):
       - `basis = "default_schedule"`
       - `wake_rounded = DEFAULT_WAKE_TIME_MIN` (`420` -> `"07:00"`)
  4. `bed_raw = (wake_rounded - target_in_bed_min) % 1440`
  5. `bed_rounded = (round(bed_raw / 5.0) * 5) % 1440`
  6. `suggested_bedtime = format_clock_hhmm(bed_rounded)`, `target_wake_time = format_clock_hhmm(wake_rounded)`.
  7. Deterministic `rationale` (strictly in this precedence order):
     - If `basis == "default_schedule"`:
       `"Using a default 07:00 wake time and {target_sleep_min} min sleep need (+30 min wind-down). Log at least 4 nights with sleep times to personalize."`
     - Else if `consistency_score is not None and consistency_score < 70`:
       `"Aim for {suggested_bedtime} to get {target_sleep_min} min of sleep before your usual {target_wake_time} wake time. Holding this bedtime will improve your weekly consistency ({consistency_score}/100)."`
     - Else if `sleep_debt_min is not None and sleep_debt_min >= 60`:
       `"Aim for {suggested_bedtime} to get {target_sleep_min} min of sleep before your usual {target_wake_time} wake time, helping pay down {sleep_debt_min} min of 7-day sleep debt."`
     - Else:
       `"Aim for {suggested_bedtime} to get {target_sleep_min} min of sleep before your usual {target_wake_time} wake time."`

**Worked examples (pinned by tests):**
| Case | `base` / `rec` | `typical_wake_min` / `nights` | `consistency` / `debt` | `basis` | `in_bed` | `bed` / `wake` |
|---|---:|---|---|---|---|---|
| Thin/empty data | `480 / None` | `None / 0` | `None / None` | `"default_schedule"` | `510` | `22:30` / `07:00` |
| Personalized low debt | `480 / 500` | `420.0 / 5` | `85 / 0` | `"personalized"` | `530` | `22:10` / `07:00` |
| Personalized with debt | `480 / 555` | `405.0 / 7` | `80 / 300` | `"personalized"` | `585` | `21:00` / `06:45` |
| Late wake (after midnight bed) | `480 / 480` | `540.0 / 4` | `75 / 0` | `"personalized"` | `510` | `00:30` / `09:00` |

## API

All Slice 5 routes live on `router = APIRouter(dependencies=[Depends(require_bearer_token)])` in `src/fitbit_air/sleep_vitals_api.py` and are mounted in `src/fitbit_air/api.py` via a minimal 2-line addition at the bottom of `api.py`:

```python
from fitbit_air.sleep_vitals_api import router as sleep_vitals_router

app.include_router(sleep_vitals_router)
```

**Shared API rules:**
- **Auth:** Protected by both `BearerAuthMiddleware` and `require_bearer_token` (missing, wrong, malformed, or unset `FITBIT_AIR_API_TOKEN` -> HTTP `401` with `WWW-Authenticate: Bearer`). `GET /health` remains unauthenticated.
- **No `/today` drift:** `GET /today` JSON keys and values are **completely unchanged**.
- **Date parameter:** Every route accepts optional `?date=YYYY-MM-DD`, validated/defaulted by calling `api._parse_target_date(date_param)` (malformed -> HTTP `422`; omitted -> today in `America/Chicago`, honoring monkeypatches on `api._now_utc` / `api._today`).
- **DB path:** Resolved per request via `api.get_db_path()` (`FITBIT_AIR_DB`, empty/unset falls back to `config.DEFAULT_DB_PATH`).
- **Missing/empty DB behavior:** Always returns HTTP `200` on a valid date; individual sections report `"missing_data"` or `"insufficient_baseline"` with non-empty `detail`.
- All Pydantic response models live in `src/fitbit_air/sleep_vitals_models.py` (leaving `models.py` untouched).

### `GET /sleep` (`SleepDetailResponse`)

Assembles:
1. `sleep_score`: `api.compute_sleep(conn, target)` (`SleepOut`).
2. `duration` (`SleepDurationOut`): from `db.get_sleep(conn, target)` (`time_in_bed_min`, `time_asleep_min`, `efficiency_pct = round(100.0 * clamp(asleep / in_bed, 0.0, 1.0), 1)`) plus `start_time`/`end_time` from `sleep_vitals_db.get_sleep_stages(conn, target)` when present.
3. `stages` (`SleepStagesOut`): `score_sleep_stages(...)` on `get_sleep_stages(conn, target)`.
4. `need_and_debt` (`SleepNeedDebtOut`): `score_sleep_need_and_debt(...)` over `get_sleep_window(conn, target - 6d, target)` + `user_profile.default_sleep_need_min` + today's `daily_sleep.sleep_need_min` + `api.compute_strain(conn, target).value`.
5. `consistency` (`SleepConsistencyOut`): `score_sleep_consistency(...)` over `get_sleep_stages_window(conn, target - 6d, target)`.
6. `bedtime_coach` (`BedtimeCoachOut`): `suggest_bedtime(...)` using `need_and_debt` + `consistency`.

**Example `200 OK` response (all sections `"ok"`):**
```json
{
  "date": "2026-03-01",
  "sleep_score": { "value": 89, "status": "ok", "detail": null },
  "duration": {
    "time_in_bed_min": 460,
    "time_asleep_min": 420,
    "efficiency_pct": 91.3,
    "start_time": "2026-03-01T05:00:00Z",
    "end_time": "2026-03-01T12:40:00Z",
    "status": "ok",
    "detail": null
  },
  "stages": {
    "awake_min": 40,
    "light_min": 220,
    "deep_min": 90,
    "rem_min": 110,
    "total_stage_min": 460,
    "total_asleep_stage_min": 420,
    "restorative_min": 200,
    "awake_pct": 8.7,
    "light_pct": 47.8,
    "deep_pct": 19.6,
    "rem_pct": 23.9,
    "restorative_pct": 43.5,
    "to_fall_asleep_min": 12,
    "after_wake_up_min": 8,
    "status": "ok",
    "detail": null
  },
  "need_and_debt": {
    "base_need_min": 480,
    "debt_min": 120,
    "debt_contribution_min": 30,
    "strain_contribution_min": 20,
    "recommended_need_min": 530,
    "nights_counted": 7,
    "window_days": 7,
    "status": "ok",
    "detail": null
  },
  "consistency": {
    "value": 87,
    "bedtime_sd_min": 21.2,
    "wake_sd_min": 9.5,
    "typical_bedtime": "00:00",
    "typical_wake_time": "07:00",
    "nights_counted": 5,
    "window_days": 7,
    "status": "ok",
    "detail": null
  },
  "bedtime_coach": {
    "suggested_bedtime": "21:40",
    "target_wake_time": "07:00",
    "target_sleep_min": 530,
    "target_in_bed_min": 560,
    "basis": "personalized",
    "rationale": "Aim for 21:40 to get 530 min of sleep before your usual 07:00 wake time, helping pay down 120 min of 7-day sleep debt.",
    "status": "ok",
    "detail": null
  }
}
```

**Empty DB state:** `sleep_score`, `duration`, `stages`, `need_and_debt`, and `consistency` return `status: "missing_data"` with `null` numeric/time values (except `need_and_debt.base_need_min: 480`, `nights_counted: 0`, `window_days: 7`); `bedtime_coach` returns `status: "ok"`, `basis: "default_schedule"`, `suggested_bedtime: "22:30"`, `target_wake_time: "07:00"`, `target_sleep_min: 480`, `target_in_bed_min: 510`.

### `GET /readiness` (`ReadinessResponse`)

Assembles `sleep = api.compute_sleep(conn, target)`, `recovery = api.compute_recovery(conn, target, sleep.value)`, `need_debt = score_sleep_need_and_debt(...)` over `[target - 6d, target]`, and `score_readiness(recovery, need_debt.debt_min)`.

**Example `200 OK` response:**
```json
{
  "date": "2026-03-01",
  "readiness": {
    "value": 75,
    "zone": "green",
    "recovery_score": 80,
    "recovery_zone": "green",
    "sleep_debt_min": 60,
    "debt_penalty": 5,
    "status": "ok",
    "detail": null
  }
}
```

**Empty / Day-1 state:** `value`, `zone`, `recovery_score`, `recovery_zone`, `sleep_debt_min`, and `debt_penalty` are `null`; `status` is `"missing_data"` or `"insufficient_baseline"` with `detail` propagated from Recovery.

### `GET /vitals` (`VitalsResponse`)

Reads target date `D` from `daily_respiratory_rate`, `daily_spo2`, and `daily_skin_temp` plus each table's strictly prior 30-day window `[D - 30d, D - 1d]`, and computes `score_vitals(...)`.

**Example `200 OK` response (active skin-temp alert + missing SpO2):**
```json
{
  "date": "2026-02-28",
  "respiratory_rate": {
    "metric": "respiratory_rate",
    "value": 15.1,
    "unit": "breaths/min",
    "baseline_mean": 15.0,
    "baseline_sd": 1.0,
    "baseline_days": 30,
    "normal_low": 13.0,
    "normal_high": 17.0,
    "z_score": 0.1,
    "alert_severity": "none",
    "alert_direction": null,
    "status": "ok",
    "detail": null
  },
  "spo2": {
    "metric": "spo2",
    "value": null,
    "unit": "%",
    "baseline_mean": null,
    "baseline_sd": null,
    "baseline_days": 27,
    "normal_low": null,
    "normal_high": null,
    "z_score": null,
    "alert_severity": "none",
    "alert_direction": null,
    "lower_bound_pct": null,
    "upper_bound_pct": null,
    "status": "missing_data",
    "detail": "No SpO2 reading recorded for this night (motion or low confidence may filter nights)."
  },
  "skin_temp": {
    "metric": "skin_temp",
    "value": 0.52,
    "unit": "°C",
    "baseline_mean": 0.0,
    "baseline_sd": 0.2,
    "baseline_days": 30,
    "normal_low": -0.4,
    "normal_high": 0.4,
    "z_score": 2.6,
    "alert_severity": "warning",
    "alert_direction": "high",
    "nightly_c": 34.32,
    "baseline_c": 33.8,
    "status": "ok",
    "detail": null
  },
  "alerts": [
    {
      "metric": "skin_temp",
      "severity": "warning",
      "direction": "high",
      "value": 0.52,
      "unit": "°C",
      "baseline_mean": 0.0,
      "baseline_sd": 0.2,
      "z_score": 2.6,
      "message": "Skin temperature +0.52 °C is 2.60 SD above your 30-day baseline."
    }
  ]
}
```

Note: `VitalMetricOut` is the base model for `respiratory_rate`; `Spo2MetricOut(VitalMetricOut)` adds `lower_bound_pct: float | None = None` and `upper_bound_pct: float | None = None`; `SkinTempMetricOut(VitalMetricOut)` adds `nightly_c: float | None = None` and `baseline_c: float | None = None`.

## Sample data

Extend `fitbit-air-seed` with a minimal localized edit in `src/fitbit_air/seed.py` calling `sleep_vitals_db.clear_sleep_vitals_tables(conn, commit=False)` and `sleep_vitals_db.seed_sleep_vitals(conn, seeded_nights, seed=seed, commit=False)` inside `seed_database`'s existing single `with conn:` transaction.

**Hard compatibility invariants:**
1. **Zero perturbation of Slice 1 tables:** `seed_sleep_vitals` MUST use its own isolated `random.Random(f"{seed}:sleep_vitals")` instance (never the Slice 1 `rng` and never global `random`) so `daily_sleep`, `daily_rhr`, `daily_hrv`, and `workouts` stay byte-for-byte identical for any `(days, seed, end_date)`.
2. **Single-transaction atomicity:** Every upsert passes `commit=False` so `test_seed_does_not_commit_per_row` (`commits == 1`) and `test_reseed_is_atomic_on_failure` remain green.
3. **Default CLI behavior unchanged:** `fitbit-air-seed` still seeds 60 days (`seed=42`) ending today in `America/Chicago` into the default server DB; `seed_database()` still defaults `end_date = date(2026, 3, 1)`.

**Generated values for each day `offset` in `0 .. days - 1` (`day, time_in_bed_min, time_asleep_min`):**
- **`sleep_stages` (every day, `days` rows total):**
  - `awake_min = time_in_bed_min - time_asleep_min`
  - `deep_min = round(time_asleep_min * rng.uniform(0.15, 0.23))`
  - `rem_min = round(time_asleep_min * rng.uniform(0.20, 0.27))`
  - `light_min = time_asleep_min - deep_min - rem_min`
  - **Exact invariants on every row:** `light_min + deep_min + rem_min == time_asleep_min` AND `awake_min + light_min + deep_min + rem_min == time_in_bed_min`.
  - `to_fall_asleep_min = min(awake_min, rng.randint(5, 20))`
  - `after_wake_up_min = min(awake_min - to_fall_asleep_min, rng.randint(2, 12))`
  - `wake_offset_min = round(clamp(rng.gauss(405.0, 22.0), 345.0, 495.0))` (`05:45..08:15` `America/Chicago`); build aware Chicago `end_local`, convert `end_utc = end_local.astimezone(UTC)`, set `start_utc = end_utc - timedelta(minutes=time_in_bed_min)` (exact duration even across DST), format both with `format_utc_iso(...)` (`YYYY-MM-DDTHH:MM:SSZ`); `external_id = f"seed-sleep-{day.isoformat()}"`.
- **Nightly vitals (baseline distributions, separate loop after `sleep_stages`):**
  - `daily_respiratory_rate` (every day): `round(clamp(rng.gauss(14.8, 0.5), 13.0, 16.5), 1)` breaths/min.
  - `daily_spo2` (missing nights simulate Google Health v4 filtering): skip insertion when `offset % 9 == 4` (and when `days >= 10`, explicitly skip `offset == days - 2` and always insert `offset in {days - 4, days - 6}`). Otherwise `avg_pct = round(clamp(rng.gauss(97.2, 0.5), 95.5, 99.0), 1)`, `stddev_pct = round(rng.uniform(0.4, 0.9), 2)`, `lower_bound_pct = round(max(90.0, avg_pct - 1.5), 1)`, `upper_bound_pct = round(min(100.0, avg_pct + 1.5), 1)`. For default `days=60`, `offset % 9 == 4` skips 7 nights (`4, 13, 22, 31, 40, 49, 58`), leaving 53 rows and `>= 25` baseline nights in any 30-day window after day 30.
  - `daily_skin_temp` (every day): `baseline_c = 33.8`, `delta_c = round(clamp(rng.gauss(0.0, 0.18), -0.45, 0.45), 2)`, `nightly_c = round(baseline_c + delta_c, 2)`, `relative_stddev_30d = 0.2`.
- **Deterministic alert & missing-SpO2 overrides (applied when `days >= 10`, relative to `end_date`):**
  1. `offset == days - 1` (today / `end_date`): `daily_skin_temp` -> `delta_c = 0.52, nightly_c = 34.32, baseline_c = 33.8` (`warning`, `high` skin-temp alert visible immediately when Joseph opens Vitals today, while RR & SpO2 stay normal).
  2. `offset == days - 2` (`end_date - 1d`): `daily_spo2` row absent (`missing_data`, zero SpO2 alert).
  3. `offset == days - 3` (`end_date - 2d`): `daily_respiratory_rate` -> `breaths_per_min = 17.8` (`critical`, `high`).
  4. `offset == days - 4` (`end_date - 3d`): `daily_spo2` -> `avg_pct = 89.2, lower_bound_pct = 87.5, upper_bound_pct = 91.5, stddev_pct = 1.1` (`critical`, `low` via `< 90%` floor & z-score).
  5. `offset == days - 6` (`end_date - 5d`): `daily_spo2` -> `avg_pct = 95.9, lower_bound_pct = 94.0, upper_bound_pct = 97.5, stddev_pct = 0.7` (`warning`, `low` via z-score alone, above the 92% floor).

## iOS app

All new Swift sources live under `ios/FitbitAir/` (Swift 5 language mode, iOS 17+, automatically compiled by `ios/project.yml`). **No new root tab**, **no HealthKit**, **no push notifications**, **no `.entitlements`**, and **no edits** to `FitbitAirApp.swift`, `Models.swift`, `TodayClient.swift`, `TodayViewModel.swift`, `SettingsSheet.swift`, or `ios/project.yml`.

### Navigation from `TodayView.swift` (minimal localized edit)

- Keep `TodayView`'s existing `NavigationStack`, `TodayViewModel`, `GET /today` flow, pull-to-refresh, freshness row, stale/empty banners, and Settings gear button working identically.
- Pass `baseURL: backendBaseURL, apiToken: backendAPIToken` into `TodayDashboard`.
- Wrap the existing **Sleep** `MetricCard` in a `NavigationLink` pushing `SleepDetailView(date: response.date, baseURL: baseURL, apiToken: apiToken)` with `.buttonStyle(.plain)` and a subtle `chevron.right` indicator in the card header (`showsDisclosure: true`).
- Add a compact **Readiness & Vitals** `NavigationLink` card on `TodayDashboard` below ACWR pushing `VitalsView(date: response.date, baseURL: baseURL, apiToken: apiToken)` with icon `"heart.text.square.fill"` (never an ECG icon), title `"Readiness & Vitals"`, subtitle `"Unified readiness, breathing rate, SpO2 & skin temp"`, and `chevron.right`.

### Models, Client & ViewModels

1. **`SleepVitalsModels.swift`:**
   - `Decodable, Equatable, Sendable` structs mirroring `sleep_vitals_models.py` verbatim using explicit `CodingKeys` (default `JSONDecoder()` always works):
     - `AlertSeverity` (`none`, `warning`, `critical`, `unknown(String)`)
     - `AlertDirection` (`high`, `low`)
     - `BedtimeBasis` (`personalized`, `defaultSchedule = "default_schedule"`, `unknown(String)`)
     - `SleepDetailResponse`, `SleepDurationInfo`, `SleepStagesInfo`, `SleepNeedDebtInfo`, `SleepConsistencyInfo`, `BedtimeCoachInfo`
     - `ReadinessResponse`, `ReadinessInfo`
     - `VitalsResponse`, `VitalMetricInfo` (single struct with optional `lowerBoundPct`, `upperBoundPct`, `nightlyC`, `baselineC`), `VitalsAlertInfo` (`Identifiable`)
   - Pure helper enum `SleepVitalsFormatting`:
     - `formatMinutes(_ minutes: Int) -> String` (`420 -> "7h 0m"`, `465 -> "7h 45m"`, `45 -> "45m"`, `0 -> "0m"`)
     - `formatClockTime(_ hhmm: String) -> String` (`"22:30" -> "10:30 PM"`, `"00:00" -> "12:00 AM"`, `"07:00" -> "7:00 AM"`, fallback to input on malformed string)
     - `formatSignedDelta(_ value: Double, unit: String) -> String` (`0.52, "°C" -> "+0.52 °C"`, `-0.30, "°C" -> "-0.30 °C"`, `0.0, "°C" -> "0.00 °C"`).

2. **`SleepVitalsClient.swift`:**
   - `SleepVitalsEndpoint.makeURL(baseURL: String, path: String, date: String? = nil) throws -> URL`: delegates normalization to `TodayEndpoint.makeURL(baseURL:path:)`, then attaches `URLQueryItem(name: "date", value: trimmed)` when `date` is non-empty.
   - Protocols `SleepDetailFetching: Sendable` (`fetchSleepDetail(from:token:)`) and `VitalsReadinessFetching: Sendable` (`fetchVitals(from:token:)`, `fetchReadiness(from:token:)`).
   - `extension URLSessionTodayClient: SleepDetailFetching, VitalsReadinessFetching` reusing `Self.makeRequest(url:token:)`, `session`, `timeout`, and mapping 401 / HTTP / decode errors to `TodayClientError`.

3. **`SleepDetailViewModel.swift` & `VitalsViewModel.swift`:**
   - Both are `@MainActor final class ...: ObservableObject` with `@Published private(set) var state: State = .idle` (`idle | loading | loaded(...) | error(message:attemptedURL:)`).
   - Both mirror `TodayViewModel`'s exact resilience rules:
     - Keep `.loaded` visible during pull-to-refresh.
     - Ignore `CancellationError` / `URLError.cancelled` via `TodayViewModel.isCancellation`, restoring `previous` if cancelled while `.loading`.
     - Invalid base URL transitions to `.error` without invoking the fetcher.
     - Surface HTTP 401 and network errors via `TodayViewModel.message(for:)`.
   - `VitalsViewModel` loads `GET /vitals` and `GET /readiness` concurrently (`async let`) into `VitalsViewModel.Payload(vitals:readiness:)`.

### Screen Layouts (`SleepDetailView.swift`, `VitalsView.swift`)

- **`SleepDetailView`** (`.navigationTitle("Sleep")`, `ScrollView` with `.refreshable` and `.task`):
  1. **Sleep Summary card:** score (0–100), duration (`asleep` / `in bed`), efficiency %, or neutral missing state.
  2. **Sleep Stages card:** when `stages.status.isOK`: proportional horizontal stacked bar (`Deep` indigo, `REM` purple, `Light` blue, `Awake` orange) + 4 rows with minutes and `%` + Restorative (`Deep + REM`) row. When `!stages.status.isOK`: neutral badge + `statusReason` (never fake `0 min / 0%`).
  3. **Sleep Need & 7-Day Debt card:** recommended tonight sleep need, breakdown (Base + Debt Repayment + Strain Adjustment), 7-day debt, `"Based on N of 7 nights"` caption (noting naps are not tracked).
  4. **Weekly Consistency card:** 0–100 score, bedtime SD, wake SD, typical bedtime & wake time (`formatClockTime`), `"N of 7 nights"`, or neutral `statusReason` when `< 4` nights.
  5. **Bedtime Coach card:** suggested bedtime & target wake time, target sleep & in-bed duration, `"Personalized"` / `"Default schedule"` pill, and `rationale` text (static rule-based card, not a chat).
- **`VitalsView`** (`.navigationTitle("Readiness & Vitals")`, `ScrollView` with `.refreshable` and `.task`):
  1. **Compact Readiness card:** green/yellow/red tint from `readiness.zone`, 0–100 score, zone pill, `"Recovery <R> − <P> pt sleep debt"` (or `"No sleep debt penalty"`), or neutral `—` + `statusReason`.
  2. **Out-of-Range Alerts section:** shown **only** when `!vitals.alerts.isEmpty`; orange (`warning`) or red (`critical`) banner cards with metric label, severity pill, and `alert.message`.
  3. **Nightly Vitals cards** (**Respiratory Rate**, **Blood Oxygen (SpO2)**, **Skin Temperature**): current reading, 30-day baseline mean ± SD, z-score, and alert badge when `alertSeverity != .none`. Missing SpO2 renders neutral `—`, `"Missing data"` badge, and `detail` with **no** alert styling. Footer caption notes in-app wellness alerts only (no ECG on Fitbit Air).

## Tests

### Python (`uv run pytest`, zero network)

1. **`tests/test_sleep_detail_scoring.py`:**
   - Pure-module guard verifying `sleep_detail.py` imports stdlib + `fitbit_air.scoring` only (zero `sqlite3`, `fastapi`, `httpx`, `os`, `date.today`, or `datetime.now`).
   - Exact assertions on **every row** of the 6 worked-example tables above (Stages, Need & Debt, Consistency including midnight wraparound and UTC-to-Chicago conversion, Unified Readiness, Vitals alerts including SpO2 asymmetry & `< 90%`/`< 92%` hard floors without baseline, and Bedtime Coach including thin-data `default_schedule`).
   - Crash-safety assertions (`NaN`, `Inf`, negative values, malformed ISO timestamps, empty baselines).
2. **`tests/test_sleep_vitals_db.py`:**
   - `005_sleep_vitals.sql` creates all 4 PR #4-compatible tables; re-running `apply_migrations` / `init_db` is idempotent and records `005_sleep_vitals` once.
   - `CHECK` constraint tests (`breaths_per_min <= 0`, `avg_pct > 100`, `awake_min < 0`, `relative_stddev_30d < 0` all raise `sqlite3.IntegrityError`).
   - Repository upserts & window queries strictly exclude target date `D` from `[D - 30d, D - 1d]` and include `[D - 6d, D]` for 7-day sleep/stage windows; `get_skin_temp_delta_window` omits rows where both `delta_c` and `baseline_c` are `NULL`.
3. **`tests/test_sleep_vitals_seed.py`:**
   - Default 60-day seed populates 60 `sleep_stages`, 60 `daily_respiratory_rate`, 60 `daily_skin_temp`, and 53 `daily_spo2` rows (7 missing SpO2 nights including `end_date - 1d`).
   - Exact stage invariants on every seeded night (`light + deep + rem == time_asleep_min` and `awake + light + deep + rem == time_in_bed_min`).
   - Determinism across two DB paths and idempotence on re-seed across all 4 new tables.
   - Deterministic alert nights trigger expected alerts (`end_date` skin-temp warning, `end_date - 2d` RR critical, `end_date - 3d` SpO2 critical floor, `end_date - 5d` SpO2 warning z-score) and `end_date - 1d` missing SpO2 produces zero SpO2 alert.
4. **`tests/test_sleep_vitals_api.py`:**
   - Auth: `GET /sleep`, `GET /vitals`, and `GET /readiness` return `401` (`WWW-Authenticate: Bearer`) when token is missing, wrong, malformed, or `FITBIT_AIR_API_TOKEN` is unset, and `200` with a valid bearer token; `GET /health` remains `200` without auth.
   - Date validation: malformed `?date=` returns `422` on all 3 routes; omitted `?date` resolves today in `America/Chicago` (verified with frozen UTC clock via monkeypatching `api._now_utc`).
   - Hand-seeded DB matches exact worked-example JSON payloads on `/sleep`, `/vitals`, and `/readiness`; empty DB returns `200` with `missing_data` / `default_schedule` / `alerts: []`; seeded day 1 returns `insufficient_baseline` on consistency, readiness, and vitals.
   - Regression test verifying `GET /today` JSON keys and values are completely unchanged.
5. **`tests/test_migrations.py` (minimal localized update):**
   - Update `test_migrates_pre_slice3_database` so it asserts both `"003_local_server"` and `"005_sleep_vitals"` are applied (all other existing tests in `tests/` remain unchanged and green).

### iOS (`FitbitAirTests` — XCTest, zero network)

- Commit all 5 real JSON fixtures under `ios/FitbitAirTests/Fixtures/`.
- Add `ios/FitbitAirTests/Slice05Tests.swift` verifying:
  - Decoding all 5 fixtures with default `JSONDecoder()` plus forward-compatible unknown `AlertSeverity` and `BedtimeBasis` values.
  - `SleepVitalsEndpoint.makeURL(baseURL:path:date:)` normalization, `?date=` encoding, and invalid URL rejection.
  - `SleepVitalsFormatting` (`formatMinutes`, `formatClockTime`, `formatSignedDelta`).
  - `SleepDetailViewModel` & `VitalsViewModel` state transitions (`idle -> loading -> loaded`), pull-to-refresh keeping loaded data, `CancellationError` / `URLError.cancelled` safety, 401 unauthorized messaging, and invalid base URLs never calling mock fetchers.
- Note: Linux CI cannot run `xcodebuild`; GitHub Actions macOS workflow (`.github/workflows/ios.yml`) compiles all files under `ios/FitbitAir/` and runs `FitbitAirTests` automatically on PR push. All Swift sources MUST be complete and compilable under Swift 5 / iOS 17+.

## README additions

Add a short, plain-language **`## Sleep & Vitals`** section to `README.md` (do **not** introduce `--db fitbit_air.db` or `FITBIT_AIR_DB=fitbit_air.db`, which `tests/test_seed.py::test_docs_and_banner_show_working_seed_command` forbids):
1. **Seed sample data:** `uv run fitbit-air-seed` (populates 60 days ending today, including sleep stages, nightly vitals, sample out-of-range alerts, and missing SpO2 nights).
2. **Curl the new routes with your API token:**
   ```bash
   TOKEN="$(grep FITBIT_AIR_API_TOKEN ~/.config/fitbit-air/env | cut -d= -f2-)"
   curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8000/sleep
   curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8000/vitals
   curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8000/readiness
   ```
   (Optionally add `?date=YYYY-MM-DD`; without it, dates default to today in `America/Chicago`.)
3. **Open in the iPhone app:** After updating/re-sideloading the latest unsigned `FitbitAir.ipa`, tap the **Sleep** card on Today for stages, sleep need/debt, consistency, and tonight's bedtime suggestion, or tap **Readiness & Vitals** for your unified Readiness score, nightly breathing rate, blood oxygen, skin temperature, and any in-app alerts (Fitbit Air has no ECG).

## Acceptance checklist

1. **AC-1 (PR #4-compatible migration & idempotence):** `src/fitbit_air/migrations/005_sleep_vitals.sql` creates `daily_respiratory_rate`, `daily_spo2`, `daily_skin_temp`, and `sleep_stages` using the exact `CREATE TABLE IF NOT EXISTS` column names, types, defaults, and `CHECK` constraints from `pr4-compatible-tables.sql`; `migrations/__init__.py` and `db.py` are untouched; applying migrations twice is idempotent and records `005_sleep_vitals` once; none of `daily_activity`, `hr_samples`, `google_health_sync_state`, or `ALTER TABLE workouts` exist.
2. **AC-2 (Repository layer):** `src/fitbit_air/sleep_vitals_db.py` provides upserts (with `commit: bool = True`), point reads, and window reads; `[D - 30d, D - 1d]` baseline windows strictly exclude target date `D`; `[D - 6d, D]` sleep windows include 7 calendar days ending on `D`; `effective_skin_temp_delta` uses `delta_c` (falling back to `nightly_c - baseline_c` only when `baseline_c` is non-null).
3. **AC-3 (Pure scoring module & pinned worked examples):** `src/fitbit_air/sleep_detail.py` imports stdlib + `fitbit_air.scoring` only (zero I/O); `tests/test_sleep_detail_scoring.py` asserts exact equality on every worked-example row for Sleep Stages, Sleep Need & 7-Day Debt, Sleep Consistency (including midnight wraparound), Unified Readiness (Recovery minus capped 7-day debt penalty), Vitals Alerts (two-sided RR/skin temp, low-only SpO2 + `< 90%`/`< 92%` hard floors even without 7 baseline nights, missing SpO2 never alerting), and Rule-Based Bedtime Coach (personalized + thin-data `default_schedule`).
4. **AC-4 (Missing & invalid safety):** Zero-total `sleep_stages` rows and absent rows return `status="missing_data"` (never fake `0%` bars); missing SpO2 returns `status="missing_data"` with `alert_severity="none"` and zero alerts; `NaN`/`Inf`, negative durations, invalid timestamps, and `< 4` consistency / `< 7` vitals baseline nights never raise exceptions.
5. **AC-5 (HTTP routes, auth & timezone):** `GET /sleep`, `GET /vitals`, and `GET /readiness` are mounted from `src/fitbit_air/sleep_vitals_api.py` via a minimal `include_router` in `api.py`; all three enforce bearer auth (`401` with `WWW-Authenticate: Bearer` when missing/wrong/unset), validate `?date=YYYY-MM-DD` (`422` on malformed), default to today in `America/Chicago`, and honor `FITBIT_AIR_DB` per request; `GET /health` remains unauthenticated.
6. **AC-6 (`/today` contract preserved):** `GET /today` response keys and values are unchanged from Slice 3 (verified by existing `tests/test_api.py` and Slice 5 regression check).
7. **AC-7 (Deterministic seed extension):** `fitbit-air-seed` populates all 4 new tables inside its existing single transaction (`commits == 1`) using an isolated RNG without altering any Slice 1 table rows; every seeded night satisfies `light + deep + rem == time_asleep_min` and `awake + light + deep + rem == time_in_bed_min`; default 60-day seed includes deterministic alert nights (including today's skin-temp warning) and missing SpO2 nights (including yesterday) with zero SpO2 alerts on missing nights.
8. **AC-8 (iOS screens & navigation):** `SleepDetailView` and `VitalsView` (including compact Readiness card, alert banners, and 3 vital cards) are complete, compilable SwiftUI views under `ios/FitbitAir/` reached via `NavigationLink` from `TodayView`'s Sleep card and a Readiness & Vitals entry card; `TodayView` remains functional; `FitbitAirApp.swift` and `ios/project.yml` are untouched (zero new root tabs, zero HealthKit, zero push).
9. **AC-9 (iOS decoding, client & XCTest):** `SleepVitalsModels.swift` uses explicit `CodingKeys` with default `JSONDecoder()`; `SleepDetailViewModel` and `VitalsViewModel` are `@MainActor ObservableObject` with cancellation safety reusing `TodayClient` base URL + bearer token; 5 fixtures and `ios/FitbitAirTests/Slice05Tests.swift` verify decoding, formatting, URL building, and ViewModel states with zero network calls.
10. **AC-10 (Python test suite green):** `uv run pytest` passes with zero failures/errors across all existing tests (with the localized `test_migrations.py` update) and all 4 new Slice 5 test files.
11. **AC-11 (README updated):** `README.md` includes a short plain-language `Sleep & Vitals` section showing `uv run fitbit-air-seed`, `curl` commands with `$TOKEN` for `/sleep`, `/vitals`, and `/readiness`, and how to open the Sleep and Readiness & Vitals screens in the iPhone app, while keeping `test_docs_and_banner_show_working_seed_command` green.
12. **AC-12 (Parallel-safety & scope hygiene):** `db.py`, `models.py`, `scoring.py`, `migrations/__init__.py`, `pyproject.toml`, `tests/test_seed.py`, `FitbitAirApp.swift`, and `ios/project.yml` are untouched; zero committed secrets; none of the listed Non-goals (OAuth, sync, Claude chat, SMS, naps, ECG, HealthKit, paid Apple features) exist in the diff.
