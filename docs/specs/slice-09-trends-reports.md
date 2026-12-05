# Slice 09 — Trends & Weekly/Monthly Reports

**Product:** Fitbit Air (personal WHOOP + Google Health replacement for Joseph Do, single user `user_profile.id = 1`, timezone `America/Chicago`)
**Stack:** Python 3.13, FastAPI, SQLite (stdlib `sqlite3`, no ORM), `httpx`, `anthropic` (`claude-haiku-5-5`), `pytest`, `uv`; SwiftUI iOS 17+ (`FitbitAir`, `Charts` / Swift Charts), XcodeGen (`ios/project.yml`), `XCTest`
**Source of Truth:** [`docs/ARCHITECTURE.md`](../ARCHITECTURE.md) §4 (Strain / Cardio Load, VO2 max, Workouts, Steps/AZM, Weekly/Monthly performance assessments), §5 (Slice 9), §6, §7 (items 1, 7, 9, 10)
**Branch:** `feature/slice-09-trends-reports`

---

## Goal

Deliver Slice 9 MVP — multi-horizon metric **Trends** (`W` / `M` / `6M`), a pure **Weekly Target Cardio Load** band, **Google Health v4 `daily-vo2-max` import**, lazily cached **Weekly & Monthly Reports** with budget-guarded Claude Haiku 5.5 summaries, and a new **Trends** tab in the iOS app rendered with Swift Charts — while holding scope tight and avoiding merge conflicts with open PRs (#8, #11, #12).

### Why

Slices 1–7 store daily sleep, recovery/vitals, workouts, steps/AZM, and journal history, and show single-day snapshots on Today/Sleep/Vitals. Joseph still lacks:
1. A multi-week/multi-month view (`7d`, `30d`, `6m`) of key physiology and activity metrics where missing days are rendered honestly as gaps instead of fake zeros.
2. A weekly Cardio Load target band grounded in his own recent 4-week load history (`below` / `in` / `above`).
3. Ingestion of Google Health's `daily-vo2-max` daily cardio-fitness estimates alongside existing daily vitals.
4. Automated weekly and monthly period rollups comparing current vs. prior period averages, workouts, cardio load, VO2 max, and a concise coach narrative — cached in SQLite and gated by the existing `$5/month` / `20 calls/day` budget guard so repeat views cost nothing and budget exhaustion degrades gracefully without erroring.

---

## Parallel PR Conflicts & Shared-File Guardrails

Repeat this conflict summary in the Slice 9 PR description so rebases and reviews stay clean:

| Open PR | Files touched by that PR | Slice 9 mitigation |
|---|---|---|
| **PR #11** (scheduled sync) | `src/fitbit_air/{config,jobs,server}.py`, `src/fitbit_air/google_health_sync.py`, `README.md`, `.env.example`, `tests/test_config_and_server.py` | Leave `config.py`, `jobs.py`, `server.py`, `README.md`, `.env.example`, and `tests/test_config_and_server.py` **untouched**. Restrict edits to `google_health_sync.py` to **4 lines total** (register `"daily-vo2-max"` in `DAILY_VITAL_TYPES` + one `elif` hook in `_Sync.daily_vitals` delegating to `ghdb`); put all VO2 max parsing and DB code in `google_health_db.py`. |
| **PR #12** (sleep/vitals polish) | `src/fitbit_air/sleep_detail.py`, `ios/FitbitAir/SleepVitalsModels.swift`, `ios/FitbitAir/VitalsView.swift`, `ios/FitbitAirTests/Slice05Tests.swift`, sleep fixtures | Leave **all** of those files completely untouched. Import `score_readiness`, `score_sleep_need_and_debt`, and `SleepNightInput` from `sleep_detail.py` unchanged. |
| **PR #8** (coach UI/handoff) | `ios/FitbitAir/CoachView.swift`, `HANDOFF.md` | Leave **both** files completely untouched. |

### Shared files touched by Slice 9 (and why)

| Shared file | Exact localized edit | Why |
|---|---|---|
| `src/fitbit_air/api.py` | 2 lines: import and `app.include_router(trends_router)` | Mount `GET /trends`, `GET /reports/weekly`, `GET /reports/monthly` onto the existing FastAPI app with bearer auth. |
| `src/fitbit_air/google_health_sync.py` | **4 lines max** (zero new imports): add `"daily-vo2-max"` to `DAILY_VITAL_TYPES` and one `elif data_type == "daily-vo2-max":` hook in `_Sync.daily_vitals` calling `ghdb.parse_daily_vo2_max` / `ghdb.upsert_daily_vo2_max` | Register `daily-vo2-max` in the sync loop with minimal merge surface against PR #11. |
| `src/fitbit_air/google_health_db.py` | Append `parse_daily_vo2_max(...)` and `upsert_daily_vo2_max(...)` at the bottom of the file | Keep VO2 max parsing and persistence out of `google_health_sync.py`. |
| `src/fitbit_air/coach_client.py` | Add `TASK_REPORT_MARKER` constant and a small branch in `_FakeMessages.create` | Let `FITBIT_AIR_COACH_CLIENT=fake` return deterministic period report summaries (while keeping brief/ask behavior unchanged). |
| `ios/FitbitAir/FitbitAirApp.swift` | 2 lines inside `TabView`: add `TrendsView().tabItem { Label("Trends", systemImage: "chart.xyaxis.line") }` | Expose the 4th root tab (`Today`, `Coach`, `Journal`, `Trends`) while preserving `isRunningUnitTests`. |
| `tests/test_migrations.py` | Add `"008_trends_reports"` to expected migration lists | Existing migration tests assert the exact ordered list of applied migrations. |
| `tests/test_google_health_sync.py` | Register `"daily-vo2-max"` in `_DAILY_TYPES`, `FIXTURE_FILES`, `ALL_TABLES`, and update `_table_counts` (`daily_vo2_max: 3`, `google_health_sync_state: 12`) | `_build_fixture_transport` (also imported by `test_reset_and_backfill.py` and `test_manual_sync_freshness.py`) must recognize and strictly validate `daily-vo2-max`. |
| `docs/ARCHITECTURE.md` | Update §5 Slice Roadmap `Status` column only | Reflect reality: Slices 1–7 Done (noting Slice 4 scheduled sync is in an open PR), Slice 8 Planned, Slice 9 In progress (PR open). |

### Strictly untouched files

- `src/fitbit_air/{config,jobs,server,sleep_detail,db,scoring,models,seed,reset,google_auth,google_health_client,coach_budget,coach_db,coach_service,coach_api}.py`
- `src/fitbit_air/migrations/__init__.py`
- `README.md`, `HANDOFF.md`, `.env.example`, `pyproject.toml`, `uv.lock` (no new Python packages and **no new environment variables**)
- `ios/project.yml` (XcodeGen already auto-includes all files under `FitbitAir/` and `FitbitAirTests/`, and `deploymentTarget: "17.0"` already includes Apple's `Charts` framework)
- `ios/FitbitAir/{CoachView,SleepVitalsModels,VitalsView,SleepDetailView,TodayView,TodayViewModel,TodayClient,Models,SettingsSheet,JournalView,JournalViewModel,JournalClient,JournalModels}.swift`
- `tests/test_config_and_server.py`, `ios/FitbitAirTests/Slice05Tests.swift`, existing sleep fixtures, `.github/workflows/*`

---

## Design & Contract

### Layout

```text
docs/specs/slice-09-trends-reports.md        # This spec
docs/ARCHITECTURE.md                         # Localized edit ONLY: §5 Status column

src/fitbit_air/
  migrations/
    008_trends_reports.sql                   # New: daily_vo2_max + report_summaries (idempotent)
  trends_scoring.py                          # New: pure stdlib + scoring module (bucketing, cardio band, period deltas)
  trends_models.py                           # New: frozen dataclasses + Pydantic schemas for /trends & /reports/*
  trends_db.py                               # New: window reads (bulk-fetch), VO2 max queries, report_summaries cache CRUD
  reports_service.py                         # New: report assembly + lazy cached budget-guarded coach summary orchestration
  trends_api.py                              # New: FastAPI APIRouter for GET /trends, GET /reports/weekly, GET /reports/monthly
  api.py                                     # Localized edit ONLY (2 lines): mount trends_router
  google_health_db.py                        # Localized edit ONLY (append): parse_daily_vo2_max + upsert_daily_vo2_max
  google_health_sync.py                      # Minimal edit ONLY (4 lines): register daily-vo2-max + parser/upsert hook
  coach_client.py                            # Localized edit ONLY: TASK_REPORT_MARKER + FakeAnthropicClient report reply

tests/
  fixtures/google_health/
    daily_vo2_max.json                       # New: verified Google Health v4 DailyVO2Max fixture (3 sparse days)
  test_migrations.py                         # Localized edit ONLY: expect 008_trends_reports
  test_google_health_sync.py                 # Localized edit ONLY: register daily-vo2-max in strict mock & counts
  test_trends_scoring.py                     # New: pure-module check, bucketing, nulls, 6m averages, cardio load band edge cases
  test_vo2max_sync.py                        # New: strict mock filter check, parser edge cases, 403 skip, 008 migration idempotence
  test_trends_and_reports_api.py             # New: /trends validation & parity, /reports/* caching, fake coach, budget/daily/unavailable paths

ios/
  FitbitAir/
    FitbitAirApp.swift                       # Localized edit ONLY (2 lines): add Trends tab to TabView
    TrendsModels.swift                       # New: Codable/Sendable models (explicit CodingKeys) + TrendsFormatting + gap splitter
    TrendsClient.swift                       # New: TrendsEndpoint, TrendsFetching protocol, URLSessionTrendsClient
    TrendsViewModel.swift                    # New: @MainActor ObservableObject for Charts & Reports with cancellation/stale-load safety
    TrendsView.swift                         # New: Trends tab (Charts | Reports segmented control, metric picker, W/M/6M, Swift Charts)
    ReportsView.swift                        # New: Weekly & Monthly report cards, cardio load band gauge, coach summary / paused banner
  FitbitAirTests/
    Fixtures/
      trends_recovery_week_with_gaps.json    # New: 7d line trend with null gaps
      trends_vo2max_missing.json             # New: 7d missing_data VO2 max trend
      trends_strain_6m.json                  # New: 26-week bar trend with a null week
      report_weekly_ok.json                  # New: weekly report with cardio_load "in", vo2max ok, summary_status "ok"
      report_monthly_paused_budget.json      # New: monthly report with summary null, summary_status "paused_budget"
    TrendsModelTests.swift                   # New: fixture decoding, CodingKeys, unknown enum fallback, TrendsFormatting, gap splitting, URLs
    TrendsViewModelTests.swift               # New: mock TrendsFetching tests (zero HTTP): trend loads, rapid switching, reports & paused state
```

---

### 1. Migration & Schema (`src/fitbit_air/migrations/008_trends_reports.sql`)

Applied automatically in filename order by `src/fitbit_air/migrations/__init__.py` (`apply_migrations`, invoked from `db.init_db`). Strictly additive and idempotent (`CREATE TABLE IF NOT EXISTS`, `CREATE INDEX IF NOT EXISTS`).

```sql
-- Slice 9: daily VO2 max import table & lazy report coach-summary cache (additive, idempotent).

CREATE TABLE IF NOT EXISTS daily_vo2_max (
    date                  TEXT PRIMARY KEY CHECK (length(date) = 10),
    vo2_max               REAL NOT NULL CHECK (vo2_max > 0 AND vo2_max <= 100),
    cardio_fitness_level  TEXT NULL CHECK (
        cardio_fitness_level IS NULL
        OR cardio_fitness_level IN ('POOR', 'FAIR', 'AVERAGE', 'GOOD', 'VERY_GOOD', 'EXCELLENT')
    ),
    estimated             INTEGER NULL CHECK (estimated IS NULL OR estimated IN (0, 1)),
    vo2_max_covariance    REAL NULL CHECK (vo2_max_covariance IS NULL OR vo2_max_covariance >= 0)
);

CREATE TABLE IF NOT EXISTS report_summaries (
    period_type   TEXT NOT NULL CHECK (period_type IN ('weekly', 'monthly')),
    period_start  TEXT NOT NULL CHECK (length(period_start) = 10),
    period_end    TEXT NOT NULL CHECK (length(period_end) = 10),
    summary_text  TEXT NOT NULL CHECK (length(trim(summary_text)) > 0),
    model         TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    PRIMARY KEY (period_type, period_start, period_end)
);

CREATE INDEX IF NOT EXISTS idx_report_summaries_created
    ON report_summaries (created_at DESC);
```

Notes:
- `daily_vo2_max.vo2_max` requires `> 0 AND <= 100` (matching `daily_rhr`, `daily_hrv`, `daily_spo2` so proto3 zero defaults are never stored as real readings).
- `report_summaries` stores **only** successfully generated summaries (never transient paused/unavailable errors), keyed by exact `(period_type, period_start, period_end)`.

---

### 2. VO2 Max Sync & Persistence (`src/fitbit_air/google_health_db.py` & `src/fitbit_air/google_health_sync.py`)

Verified against official Google Health API v4 documentation (`https://developers.google.com/health/data-types` and `users.dataTypes.dataPoints`):
- **Data type identifier (URL path):** `daily-vo2-max` (`GET /v4/users/me/dataTypes/daily-vo2-max/dataPoints:reconcile`, `pageSize=1440`)
- **Filter parameter (snake_case):** `daily_vo2_max`, Record type **Daily**, filtered strictly on civil date with closed-open comparators `>=` and `<`:
  ```text
  daily_vo2_max.date >= "YYYY-MM-DD" AND daily_vo2_max.date < "YYYY-MM-DD"
  ```
  (Produced automatically by existing `google_health_client.daily_date_filter("daily-vo2-max", start, end)` — zero edits to `google_health_client.py`.)
- **OAuth scope:** `https://www.googleapis.com/auth/googlehealth.health_metrics_and_measurements.readonly` (and `.activity_and_fitness.readonly` — both are already in `google_auth.DEFAULT_SCOPES`, so `google_auth.py` stays untouched).
- **JSON payload (`DataPoint.dailyVo2Max` -> `DailyVO2Max`):**
  ```json
  {
    "dataPointName": "users/me/dataTypes/daily-vo2-max/dataPoints/2026-03-08",
    "dailyVo2Max": {
      "date": { "year": 2026, "month": 3, "day": 8 },
      "estimated": false,
      "cardioFitnessLevel": "VERY_GOOD",
      "vo2Max": 49.1,
      "vo2MaxCovariance": 0.7
    }
  }
  ```

#### Additions to `src/fitbit_air/google_health_db.py` (appended at bottom)

- Constant `VALID_CARDIO_FITNESS_LEVELS = frozenset({"POOR", "FAIR", "AVERAGE", "GOOD", "VERY_GOOD", "EXCELLENT"})`.
- `parse_daily_vo2_max(points: Sequence[dict[str, Any]]) -> dict[str, tuple[float, str | None, bool | None, float | None]]`:
  - Reads `item.get("dailyVo2Max")` (falling back to `item.get("dailyVO2Max")` if a dict is present there).
  - Parses `date` from `{"year": int, "month": int, "day": int}`; skips missing/invalid dates.
  - Parses `vo2Max` as finite float (rejecting `bool`/`None`/`NaN`/`Inf`); skips any value not in `(0.0, 100.0]`.
  - Parses `cardioFitnessLevel`: uppercased string if in `VALID_CARDIO_FITNESS_LEVELS`, else `None` (normalizes `"CARDIO_FITNESS_LEVEL_UNSPECIFIED"`, unknown, or omitted values to `None`).
  - Parses `estimated`: `bool` if `isinstance(raw, bool)`, else `None`.
  - Parses `vo2MaxCovariance`: finite non-bool float `>= 0.0`, else `None`.
  - Returns `date_iso -> (vo2_max, cardio_fitness_level, estimated, vo2_max_covariance)`.
- `upsert_daily_vo2_max(conn, day, vo2_max, cardio_fitness_level=None, estimated=None, vo2_max_covariance=None, *, commit=True) -> None`:
  - Idempotent `INSERT ... ON CONFLICT (date) DO UPDATE SET ...`, converting `estimated` `bool | None` to `1 | 0 | None`.

#### Minimal edit in `src/fitbit_air/google_health_sync.py` (4 lines total, zero new imports)

1. Append `"daily-vo2-max"` to `DAILY_VITAL_TYPES` (1 line). `ALL_DATA_TYPES`, `resolve_type_windows`, `_Sync.run()`, and `_print_summary` pick it up automatically.
2. Inside `_Sync.daily_vitals`, add one branch (3 lines):
   ```python
   elif data_type == "daily-vo2-max":
       vo2 = ghdb.parse_daily_vo2_max(points)
       summary.written = self._write_each(
           vo2, lambda d, v: ghdb.upsert_daily_vo2_max(c, d, *v, commit=False)
       )
   ```
- **403 & empty-response behavior:** Already handled by `_Sync._guard`: HTTP 403 marks `daily-vo2-max` as `status="forbidden"` in `google_health_sync_state` (without advancing `last_synced_date`), logs a warning, marks the overall sync `status="partial"` while other types succeed, and leaves `daily_vo2_max` untouched so `GET /trends?metric=vo2max` returns `status="missing_data"`. Empty `{"dataPoints": []}` records `fetched=0, written=0` cleanly.

---

### 3. Pure Trends & Weekly Cardio Load Scoring (`src/fitbit_air/trends_scoring.py`)

Strictly **pure** module: imports **stdlib + `fitbit_air.scoring` only** (zero `sqlite3`, `fastapi`, `httpx`, `os`, `date.today`, `datetime.now`, or filesystem/network I/O). Never raises on missing, non-finite (`NaN`/`Inf`), or degenerate inputs.

#### A. Metric Catalog & Constants

12 canonical `TrendMetricKey` literals:

| `metric` | `label` | `unit` | `chart_type` | `decimals` | Source / reused scorer |
|---|---|---|---|---:|---|
| `recovery` | `"Recovery"` | `"score"` | `"line"` | `1` | `scoring.score_sleep` + `scoring.score_recovery` (`[D-30d, D-1d]` baseline); `None` when status != `"ok"` |
| `readiness` | `"Readiness"` | `"score"` | `"line"` | `1` | `scoring.score_sleep` + `scoring.score_recovery` + `sleep_detail.score_sleep_need_and_debt` + `sleep_detail.score_readiness`; `None` when status != `"ok"` |
| `strain` | `"Strain"` | `"strain"` | `"bar"` | `1` | `scoring.score_strain` (using `daily_rhr` fallback `user_profile.default_rhr_bpm`); `0.0` on tracked rest days, **`None` on untracked days** |
| `sleep_score` | `"Sleep Score"` | `"score"` | `"line"` | `1` | `scoring.score_sleep` (using `daily_sleep.sleep_need_min` fallback `user_profile.default_sleep_need_min`); `None` when status != `"ok"` |
| `sleep_duration` | `"Sleep Duration"` | `"hr"` | `"bar"` | `2` | `round(daily_sleep.time_asleep_min / 60.0, 2)`; `None` when no `daily_sleep` row |
| `hrv` | `"HRV"` | `"ms"` | `"line"` | `1` | `daily_hrv.rmssd_ms`; `None` when absent |
| `rhr` | `"Resting HR"` | `"bpm"` | `"line"` | `1` | `daily_rhr.rhr_bpm`; `None` when absent |
| `azm` | `"Active Zone Minutes"` | `"min"` | `"bar"` | `1` | `daily_activity.azm_total`; `None` when row absent or `NULL` |
| `steps` | `"Steps"` | `"steps"` | `"bar"` | `0` | `daily_activity.steps`; `None` when row absent or `NULL` |
| `workouts_count` | `"Workouts"` | `"workouts"` | `"bar"` | `1` | Count of `workouts` rows on date `D`; `0` on tracked rest days, **`None` on untracked days** |
| `workouts_minutes` | `"Workout Minutes"` | `"min"` | `"bar"` | `1` | `round(sum(duration_min), 1)` on date `D`; `0.0` on tracked rest days, **`None` on untracked days** |
| `vo2max` | `"VO2 Max"` | `"mL/kg/min"` | `"line"` | `1` | `daily_vo2_max.vo2_max`; `None` when absent |

**Tracked-day rule (prevents fake zeros on missing days):**
A calendar date `D` is **tracked** iff at least one row with `date = D` exists in any of `daily_sleep`, `daily_rhr`, `daily_hrv`, `daily_activity`, or `workouts`. On untracked days, `strain`, `workouts_count`, `workouts_minutes`, and daily TRIMP for cardio load are **`None`** (never `0`).

#### B. Window Bounds & Trend Bucketing

Constants:
- `WEEK_DAYS = 7`
- `MONTH_DAYS = 30`
- `SIX_MONTH_WEEKS = 26` (`SIX_MONTH_DAYS = 182`, inclusive `[end - 181d, end]`)

Pure helpers:
1. `trend_window_bounds(end_date: date, range_key: TrendRangeKey) -> tuple[date, date]`:
   - `"week"` -> `(end_date - 6d, end_date)` (7 inclusive days)
   - `"month"` -> `(end_date - 29d, end_date)` (30 inclusive days)
   - `"6m"` -> `(end_date - 181d, end_date)` (182 inclusive days = 26 contiguous 7-day buckets; bucket 25 ends on `end_date`)
2. `build_trend_series(start_date: date, end_date: date, range_key: TrendRangeKey, daily_values: Mapping[date, float | None], *, decimals: int) -> TrendSeriesResult`:
   - Builds the ordered daily sequence for every calendar day `d` from `start_date` through `end_date` (missing keys map to `None`; non-finite values treated as `None`).
   - **Summary statistics** (computed across all non-`None` **daily** observations in `[start_date, end_date]`):
     - `non_null_days`: count of non-`None` days; `total_days = (end_date - start_date).days + 1`.
     - If `non_null_days == 0`: `average = min = max = latest = latest_date = None`, `status = "missing_data"`.
     - Else: `average = _round_val(fmean(non_null), decimals)`, `min = _round_val(min(non_null), decimals)`, `max = _round_val(max(non_null), decimals)`, `latest = _round_val(last_val, decimals)`, `latest_date = last_date.isoformat()`, `status = "ok"`.
   - **Points:**
     - `range_key in ("week", "month")`: `granularity = "daily"`, one `TrendBucket(bucket_start=d.isoformat(), bucket_end=d.isoformat(), value=None if v is None else _round_val(v, decimals), sample_days=0 if v is None else 1)` per day (always 7 or 30 points).
     - `range_key == "6m"`: `granularity = "weekly"`, 26 contiguous 7-day buckets (`i = 0..25`, `b_start = start_date + 7*i`, `b_end = b_start + 6d`). For each bucket, collect non-`None` daily values `vals`:
       - If `len(vals) == 0`: `TrendBucket(b_start, b_end, value=None, sample_days=0)` (**never `0.0`**).
       - Else: `TrendBucket(b_start, b_end, value=_round_val(fmean(vals), decimals), sample_days=len(vals))`.
   - `_round_val(x: float, decimals: int) -> float`: `v = round(x, decimals)` (normalize `-0.0` to `0.0`).

**Worked examples (pinned by tests):**
- `end_date = 2026-03-01, range="6m"` -> `start_date = 2025-09-01`, `total_days = 182`, `len(points) == 26`, bucket 0 is `2025-09-01..2025-09-07`, bucket 25 is `2026-02-23..2026-03-01`.
- 7-day bucket with `[70.0, None, 80.0, None, None, 90.0, None]` -> `value = 80.0, sample_days = 3` (not `34.3`).
- 7-day bucket with `[None] * 7` -> `value = None, sample_days = 0`.
- Empty map `{}` for `range="week"` -> `status = "missing_data"`, 7 points all with `value = None, sample_days = 0`, `summary.non_null_days = 0`, `summary.total_days = 7`, `summary.average = None`.

#### C. Weekly Target Cardio Load (`score_weekly_cardio_load`)

Computes a target weekly Banister TRIMP band from the **prior 4 weeks** (`[end - 34d, end - 7d]`) and compares the **current week** (`[end - 6d, end]`) against it. Uses the exact same raw daily Banister TRIMP (`scoring.daily_trimp`) as `score_strain` and `score_acwr`.

**Constants:**
- `CARDIO_LOAD_BASELINE_WEEKS = 4` (28 prior days)
- `CARDIO_LOAD_MIN_PRIOR_WEEKS = 2` (minimum valid prior weeks)
- `CARDIO_LOAD_MIN_WEEK_TRACKED_DAYS = 4` (minimum tracked days for a prior week to count as a valid baseline week)
- `CARDIO_LOAD_BAND_LOW_RATIO = 0.85` (85% of prior weekly baseline mean)
- `CARDIO_LOAD_BAND_HIGH_RATIO = 1.15` (115% of prior weekly baseline mean)

**Signature:**
```python
def score_weekly_cardio_load(
    daily_loads: Sequence[float | None],
) -> CardioLoadTargetResult:
```
`daily_loads` is ordered **oldest -> newest** ending on `end_date` (standard length 35: 28 prior days + 7 current-week days; `None` = untracked day, `0.0` = tracked rest day, `> 0.0` = daily summed Banister TRIMP).

**Evaluation rules (strictly in order):**
1. **Invalid-data guard:** If any non-`None` entry is non-finite (`NaN`/`Inf`) or `< 0.0` -> `status="invalid_data"`, all numeric fields `None`, `prior_weeks_counted=0`, `current_week_days=0`, `detail="Daily cardio loads must be finite numbers >= 0."`.
2. **Current week slice:** `current_slice = daily_loads[-7:]`; `current_vals = [v for v in current_slice if v is not None]`; `current_week_days = len(current_vals)`; `actual_load = None if current_week_days == 0 else round(sum(current_vals), 1)`.
3. **Prior 4-week baseline blocks:** `prior_all = daily_loads[:-7]`. Slice up to 4 contiguous 7-day blocks walking backwards from the end of `prior_all` (for `k` in `1..4`: `hi = len(prior_all) - 7*(k - 1)`, `lo = max(0, hi - 7)`, block `prior_all[lo:hi]` when `hi > 0`). For each block:
   - `tracked = [v for v in block if v is not None]`.
   - If `len(tracked) >= 4` (`CARDIO_LOAD_MIN_WEEK_TRACKED_DAYS`): normalize to a 7-day week via `sum(tracked) * (7.0 / len(tracked))` (for a full 7/7 week this equals `sum(tracked)` identically) and append to `valid_prior_weeks`.
   - `prior_weeks_counted = len(valid_prior_weeks)`.
4. **Insufficient-data guards:**
   - If `current_week_days == 0`: return `status="insufficient_data"`, `actual_load=None`, `target_low=None`, `target_high=None`, `baseline_weekly_load=None`, `detail="No tracked days in the current week."`.
   - If `prior_weeks_counted < 2` (`CARDIO_LOAD_MIN_PRIOR_WEEKS`): return `status="insufficient_data"`, `actual_load=actual_load`, `target_low=None`, `target_high=None`, `baseline_weekly_load=None`, `detail=f"Need at least 2 prior weeks of tracked history (with >= 4 tracked days each) to compute a cardio load target (have {prior_weeks_counted})."`.
   - Compute `baseline = fmean(valid_prior_weeks)`. If `baseline <= 0.0`: return `status="insufficient_data"`, `actual_load=actual_load`, `target_low=None`, `target_high=None`, `baseline_weekly_load=0.0`, `detail="No training load recorded in the prior 4 weeks to establish a target band."`.
5. **Target band & status (`below` | `in` | `above`):**
   - `baseline_weekly_load = round(baseline, 1)`
   - `target_low = round(baseline * CARDIO_LOAD_BAND_LOW_RATIO, 1)`
   - `target_high = round(baseline * CARDIO_LOAD_BAND_HIGH_RATIO, 1)`
   - Classify strictly from the rounded values (so displayed numbers and status badge never disagree):
     - `if actual_load < target_low: status = "below"`
     - `elif actual_load > target_high: status = "above"`
     - `else: status = "in"` (inclusive on both boundaries)
   - `detail = None`.

**Worked examples (pinned by tests):**
| Case | Prior 4 weeks (`daily_loads[:-7]`) | Current week (`daily_loads[-7:]`) | `baseline` | `[low, high]` | `actual` | `prior_wks` | Expected `status` |
|---|---|---|---:|---|---:|---:|---|
| In target (exact center) | `[30]*7 + [40]*7 + [50]*7 + [40]*7` | `[40]*7` | `280.0` | `[238.0, 322.0]` | `280.0` | `4` | `"in"` |
| In target (exact low edge) | `[40]*28` | `[34]*7` | `280.0` | `[238.0, 322.0]` | `238.0` | `4` | `"in"` |
| In target (exact high edge) | `[40]*28` | `[46]*7` | `280.0` | `[238.0, 322.0]` | `322.0` | `4` | `"in"` |
| Below target | `[40]*28` | `[30]*7` | `280.0` | `[238.0, 322.0]` | `210.0` | `4` | `"below"` |
| Above target | `[40]*28` | `[50]*7` | `280.0` | `[238.0, 322.0]` | `350.0` | `4` | `"above"` |
| 2 valid prior weeks (1 partial 5/7) | `[None]*14 + [40]*5 + [None]*2 + [40]*7` | `[40]*7` | `280.0` | `[238.0, 322.0]` | `280.0` | `2` | `"in"` |
| Only 1 prior week | `[40]*7` | `[40]*7` | `None` | `None` | `280.0` | `1` | `"insufficient_data"` |
| Prior weeks <4 tracked days each | `([40]*3 + [None]*4)*4` | `[40]*7` | `None` | `None` | `280.0` | `0` | `"insufficient_data"` |
| Zero prior training load | `[0.0]*28` | `[40]*7` | `0.0` | `None` | `280.0` | `4` | `"insufficient_data"` |
| Empty current week | `[40]*28` | `[None]*7` | `None` | `None` | `None` | `4` | `"insufficient_data"` |
| Negative / NaN input | `[40]*27 + [-1.0]` | `[40]*7` | `None` | `None` | `None` | `0` | `"invalid_data"` |

#### D. Period Rollup & Comparison Helpers (`trends_scoring.py`)

- `report_period_bounds(end_date: date, period_type: Literal["weekly", "monthly"]) -> tuple[date, date, date, date]`:
  - `"weekly"` -> `(end - 6d, end, end - 13d, end - 7d)` (7d current vs. prior 7d)
  - `"monthly"` -> `(end - 29d, end, end - 59d, end - 30d)` (30d current vs. prior 30d)
- `summarize_period_comparison(current_values: Sequence[float | None], previous_values: Sequence[float | None], *, unit: str, decimals: int) -> PeriodMetricComparison`:
  - Filters out `None` / non-finite entries in each list.
  - `average = None` if no current values else `_round_val(fmean(cur), decimals)`.
  - `previous_average = None` if no previous values else `_round_val(fmean(prev), decimals)`.
  - `change = _round_val(average - previous_average, decimals)` if both non-`None`, else `None`.
  - `status = "ok"` if `average is not None` else `"missing_data"`.

---

### 4. Trends & Reports Data Layer (`src/fitbit_air/trends_db.py` & `src/fitbit_air/trends_models.py`)

Keep `src/fitbit_air/db.py` and `src/fitbit_air/models.py` completely untouched.

#### `src/fitbit_air/trends_db.py`
- **Bulk window reads (inclusive `[start_date, end_date]`, returning `dict[date, ...]`):**
  - `get_tracked_dates(conn, start_date, end_date) -> set[date]` (`UNION` over `daily_sleep`, `daily_rhr`, `daily_hrv`, `daily_activity`, `workouts`).
  - `get_sleep_by_date(conn, start_date, end_date) -> dict[date, SleepRecord]`
  - `get_rhr_by_date(conn, start_date, end_date) -> dict[date, float]`
  - `get_hrv_by_date(conn, start_date, end_date) -> dict[date, float]`
  - `get_activity_by_date(conn, start_date, end_date) -> dict[date, tuple[int | None, int | None]]` (`date -> (steps, azm_total)` from `daily_activity`)
  - `get_workouts_by_date(conn, start_date, end_date) -> dict[date, list[WorkoutRecord]]`
  - `get_vo2_max_by_date(conn, start_date, end_date) -> dict[date, Vo2MaxRecord]`
  - `get_latest_vo2_max_in_range(conn, start_date, end_date) -> Vo2MaxRecord | None` (`ORDER BY date DESC LIMIT 1`)
- **Daily metric evaluation (`compute_daily_metric_series` / `compute_daily_trimp_series`):**
  - Bulk-fetches `[start_date - 30d, end_date]` once and evaluates each day `D` in `[start_date, end_date]` using the **exact existing pure scorers** (zero formula duplication):
    - `sleep_score`: `scoring.score_sleep(rec.time_in_bed_min, rec.time_asleep_min, rec.sleep_need_min or profile.default_sleep_need_min)`
    - `strain`: `scoring.score_strain(workouts[D], rhr_bpm=rhr.get(D, profile.default_rhr_bpm), max_hr_bpm=float(profile.max_hr_bpm))` (only when `D in tracked_dates`, else `None`)
    - `recovery`: `scoring.score_recovery(hrv_today=hrv.get(D), rhr_today=rhr.get(D), sleep_score=sleep_score[D], hrv_baseline=[... in D-30d..D-1d], rhr_baseline=[... in D-30d..D-1d])`
    - `readiness`: `sleep_detail.score_sleep_need_and_debt([SleepNightInput(...) for D-6d..D], default_sleep_need_min=float(profile.default_sleep_need_min), today_sleep_need_min=..., today_strain=strain_val)` -> `sleep_detail.score_readiness(recovery_res, need_res.debt_min)`
    - `daily_trimp` (for cardio load): `scoring.daily_trimp(workouts[D], rhr.get(D, profile.default_rhr_bpm), float(profile.max_hr_bpm))` when `D in tracked_dates`, else `None`.
- **`report_summaries` cache CRUD:**
  - `get_report_summary(conn, period_type, period_start, period_end) -> ReportSummaryRecord | None`
  - `upsert_report_summary(conn, period_type, period_start, period_end, summary_text, model, created_at, *, commit=True) -> ReportSummaryRecord`

#### `src/fitbit_air/trends_models.py`
Frozen dataclasses (`Vo2MaxRecord`, `ReportSummaryRecord`) and Pydantic response models (`TrendPointOut`, `TrendSummaryOut`, `TrendResponse`, `CardioLoadTargetOut`, `ReportMetricSummaryOut`, `ReportMetricsOut`, `ReportWorkoutsOut`, `ReportVo2MaxOut`, `ReportResponse`).

---

### 5. Lazy Cached Coach Report Summaries (`src/fitbit_air/reports_service.py` & `src/fitbit_air/coach_client.py`)

No scheduler job — summaries are generated **strictly lazily** on the first `GET /reports/weekly` or `GET /reports/monthly` request for a `(period_type, period_start, period_end)` window that has data.

#### Orchestration flow (`build_report(conn, period_type, end_date, now, client_provider)`)

1. Compute all quantitative sections (`metrics`, `workouts`, `cardio_load` for weekly / `None` for monthly, `vo2max`).
2. **Empty-period short-circuit:** If every metric in `metrics` has `status == "missing_data"`, `workouts.status == "missing_data"`, and `vo2max.status == "missing_data"`, return immediately with `summary = None`, `summary_status = "no_data"`, `summary_detail = "No data recorded in this period to summarize."`, `summary_created_at = None`. (Zero client call, zero ledger row, zero cache row.)
3. **Cache check:** Call `trends_db.get_report_summary(conn, period_type, period_start, period_end)`. If present, return immediately with `summary = cached.summary_text`, `summary_status = "cached"`, `summary_detail = None`, `summary_created_at = cached.created_at`. (**Zero** client calls, **zero** ledger rows, works even if budget is later exhausted.)
4. **Client resolution:** Call `client_provider()` (defaults to `coach_client.resolve_client_from_env`). On `CoachClientConfigError as exc` (e.g., `ANTHROPIC_API_KEY` missing in live mode), return HTTP 200 with `summary = None`, `summary_status = "unavailable"`, `summary_detail = exc.detail`, `summary_created_at = None`.
5. **Compact prompt assembly:**
   - System prompt instructs Claude Haiku 5.5 to summarize Joseph's weekly/monthly period in 2–4 concise, grounded sentences citing only the provided metrics/changes/cardio load/VO2 max and active goals/constraints, returning JSON `{"summary": "..."}`.
   - User prompt embeds `TASK_REPORT_MARKER` (`"## Task: period report"`), `f"Report period: {period_type} {period_start}..{period_end}"`, compact report numbers, and active `coach_goals` + `coach_constraints` from `coach_db` (~1–2K tokens, far below `PROMPT_TOKEN_TARGET = 30_000`).
6. **Budget guard (`coach_budget.enforce_pre_call`):**
   - Call `coach_budget.enforce_pre_call(conn, system_prompt, user_prompt, now)` **before** any client call:
     - `MonthlyBudgetReachedError` -> return `summary = None`, `summary_status = "paused_budget"`, `summary_detail = "coach paused: budget reached"`, `summary_created_at = None` (note: `enforce_pre_call` has already ensured the deduplicated `budget_paused` card in `coach_feed`).
     - `DailyLimitReachedError as exc` -> return `summary = None`, `summary_status = "daily_limit"`, `summary_detail = str(exc)`, `summary_created_at = None` (no `budget_paused` card inserted).
     - `PromptTooLargeError as exc` -> return `summary = None`, `summary_status = "unavailable"`, `summary_detail = str(exc)`, `summary_created_at = None`.
7. **Model call & usage ledger:**
   - Call `client.messages.create(model=MODEL_ID, max_tokens=REPORT_MAX_OUTPUT_TOKENS, system=system_prompt, messages=[{"role": "user", "content": user_prompt}])` where `MODEL_ID = "claude-haiku-5-5"` and `REPORT_MAX_OUTPUT_TOKENS = 1024` (`<= MAX_OUTPUT_TOKENS = 4096`).
   - Catch `anthropic.APIStatusError`, `anthropic.APIConnectionError`, `anthropic.APIError` -> return `summary = None`, `summary_status = "unavailable"`, `summary_detail = "Coach service is temporarily unavailable."`, `summary_created_at = None` (never crash with 500; never cache failure).
   - Compute cost via `coach_budget.usage_cost(getattr(response, "usage", None))` and record via `coach_db.record_usage(conn, "coach", f"report_{period_type}", MODEL_ID, cost.input_tokens, cost.output_tokens, cost.cost_usd, cache_creation_input_tokens=cost.cache_creation_input_tokens, cache_read_input_tokens=cost.cache_read_input_tokens, thinking_tokens=cost.thinking_tokens, now=now)`.
8. **Response parsing & cache write:**
   - Extract text via `coach_service.response_text(response)`. Strip optional markdown code fences; if valid JSON object, take non-empty `"summary"` (else `"body"`); otherwise use trimmed plain text. If still empty, return `summary = None`, `summary_status = "unavailable"`, `summary_detail = "Coach returned an empty summary."`.
   - Persist via `trends_db.upsert_report_summary(conn, period_type, period_start, period_end, summary_text, MODEL_ID, format_utc_iso(now))` and return `summary = summary_text`, `summary_status = "ok"`, `summary_detail = None`, `summary_created_at = format_utc_iso(now)`.

#### Localized addition in `src/fitbit_air/coach_client.py`
- Export `TASK_REPORT_MARKER = "## Task: period report"`.
- In `_FakeMessages.create`, add an `elif TASK_REPORT_MARKER in prompt:` branch returning deterministic JSON `{"summary": f"(fake coach) {period_line} summary: steady progress across tracked metrics; keep training aligned with your target load and recovery."}` using the existing `FakeUsage()` (`2500` in / `450` out, `$0.000475`), leaving brief and ask branches completely unchanged.

---

### 6. HTTP API Contract (`src/fitbit_air/trends_api.py` & `src/fitbit_air/api.py`)

`router = APIRouter(dependencies=[Depends(require_bearer_token)])` mounted in `src/fitbit_air/api.py` via 2 lines (`from fitbit_air.trends_api import router as trends_router` and `app.include_router(trends_router)`).

**Shared API rules:**
- **Auth:** Bearer token required on all 3 routes (`401` with `WWW-Authenticate: Bearer` when missing/wrong/unset). `GET /health` remains public.
- **Timezone & clock:** `end` query param is optional `YYYY-MM-DD`, validated by `api._parse_target_date(end)` (`422` on malformed date, omitted -> today in `America/Chicago` honoring monkeypatches on `api._now_utc` / `api._today`). Report budget/cache timestamps use `api._now_utc()`.
- **DB path:** Resolved per request via `api.get_db_path()`.
- **No `/today` drift:** `GET /today` and all existing routes remain unchanged.

#### `GET /trends`
- **Query params:**
  - `metric`: required, one of the 12 canonical keys (`recovery`, `readiness`, `strain`, `sleep_score`, `sleep_duration`, `hrv`, `rhr`, `azm`, `steps`, `workouts_count`, `workouts_minutes`, `vo2max`). Unknown or missing -> HTTP `422`.
  - `range`: required, one of `week`, `month`, `6m`. Unknown or missing -> HTTP `422`.
  - `end`: optional `YYYY-MM-DD` (default today in `America/Chicago`). Invalid -> HTTP `422`.
- **`200 OK` example (`GET /trends?metric=recovery&range=week&end=2026-03-01`):**
  ```json
  {
    "metric": "recovery",
    "label": "Recovery",
    "unit": "score",
    "chart_type": "line",
    "range": "week",
    "granularity": "daily",
    "start_date": "2026-02-23",
    "end_date": "2026-03-01",
    "status": "ok",
    "detail": null,
    "summary": {
      "average": 75.0,
      "min": 62.0,
      "max": 86.0,
      "latest": 80.0,
      "latest_date": "2026-03-01",
      "non_null_days": 6,
      "total_days": 7
    },
    "points": [
      { "bucket_start": "2026-02-23", "bucket_end": "2026-02-23", "value": 72.0, "sample_days": 1 },
      { "bucket_start": "2026-02-24", "bucket_end": "2026-02-24", "value": null, "sample_days": 0 },
      { "bucket_start": "2026-02-25", "bucket_end": "2026-02-25", "value": 62.0, "sample_days": 1 },
      { "bucket_start": "2026-02-26", "bucket_end": "2026-02-26", "value": 76.0, "sample_days": 1 },
      { "bucket_start": "2026-02-27", "bucket_end": "2026-02-27", "value": 74.0, "sample_days": 1 },
      { "bucket_start": "2026-02-28", "bucket_end": "2026-02-28", "value": 86.0, "sample_days": 1 },
      { "bucket_start": "2026-03-01", "bucket_end": "2026-03-01", "value": 80.0, "sample_days": 1 }
    ]
  }
  ```
- **Missing data example (`GET /trends?metric=vo2max&range=week` with no VO2 max rows):** HTTP `200`, `status: "missing_data"`, `detail: "No VO2 max data recorded in this window (requires synced GPS runs or daily-vo2-max permission)."`, `summary.non_null_days: 0`, `summary.average: null`, 7 points all `value: null, sample_days: 0`.

#### `GET /reports/weekly` and `GET /reports/monthly`
- **Query params:** `end` optional `YYYY-MM-DD` (default today in `America/Chicago`; invalid -> HTTP `422`).
- **Always returns HTTP `200`** on valid authenticated requests (even when coach budget/daily limit is hit or coach client is unavailable).
- **`200 OK` example (`GET /reports/weekly?end=2026-03-01`):**
  ```json
  {
    "period_type": "weekly",
    "period_start": "2026-02-23",
    "period_end": "2026-03-01",
    "previous_period_start": "2026-02-16",
    "previous_period_end": "2026-02-22",
    "metrics": {
      "recovery": { "average": 75.0, "previous_average": 70.6, "change": 4.4, "unit": "score", "days_with_data": 7, "previous_days_with_data": 7, "status": "ok" },
      "readiness": { "average": 71.2, "previous_average": 68.0, "change": 3.2, "unit": "score", "days_with_data": 7, "previous_days_with_data": 7, "status": "ok" },
      "strain": { "average": 11.4, "previous_average": 10.2, "change": 1.2, "unit": "strain", "days_with_data": 7, "previous_days_with_data": 7, "status": "ok" },
      "sleep_score": { "average": 84.3, "previous_average": 81.0, "change": 3.3, "unit": "score", "days_with_data": 7, "previous_days_with_data": 7, "status": "ok" },
      "sleep_duration": { "average": 7.35, "previous_average": 7.05, "change": 0.3, "unit": "hr", "days_with_data": 7, "previous_days_with_data": 7, "status": "ok" },
      "hrv": { "average": 64.5, "previous_average": 61.2, "change": 3.3, "unit": "ms", "days_with_data": 7, "previous_days_with_data": 7, "status": "ok" },
      "rhr": { "average": 54.1, "previous_average": 55.0, "change": -0.9, "unit": "bpm", "days_with_data": 7, "previous_days_with_data": 7, "status": "ok" },
      "azm": { "average": null, "previous_average": null, "change": null, "unit": "min", "days_with_data": 0, "previous_days_with_data": 0, "status": "missing_data" },
      "steps": { "average": null, "previous_average": null, "change": null, "unit": "steps", "days_with_data": 0, "previous_days_with_data": 0, "status": "missing_data" }
    },
    "workouts": {
      "count": 4,
      "previous_count": 3,
      "count_change": 1,
      "total_minutes": 185.0,
      "previous_total_minutes": 140.0,
      "minutes_change": 45.0,
      "tracked_days": 7,
      "previous_tracked_days": 7,
      "status": "ok"
    },
    "cardio_load": {
      "status": "in",
      "unit": "trimp",
      "actual_load": 292.4,
      "target_low": 238.0,
      "target_high": 322.0,
      "baseline_weekly_load": 280.0,
      "prior_weeks_counted": 4,
      "current_week_days": 7,
      "detail": null
    },
    "vo2max": {
      "latest": 49.1,
      "latest_date": "2026-03-01",
      "cardio_fitness_level": "VERY_GOOD",
      "previous_latest": 48.2,
      "previous_latest_date": "2026-02-20",
      "change": 0.9,
      "status": "ok",
      "detail": null
    },
    "summary": "(fake coach) Report period: weekly 2026-02-23..2026-03-01 summary: steady progress across tracked metrics; keep training aligned with your target load and recovery.",
    "summary_status": "ok",
    "summary_detail": null,
    "summary_created_at": "2026-03-01T14:00:00Z"
  }
  ```
- On `GET /reports/monthly`: same schema with `period_type: "monthly"` (30d vs prior 30d) and `cardio_load: null`.
- On budget paused / daily limit / unavailable: `summary: null`, `summary_status: "paused_budget" | "daily_limit" | "unavailable"`, `summary_detail: "<plain reason>"`, `summary_created_at: null`.

---

### 7. iOS Trends Tab, Swift Charts & Reports UI (`ios/FitbitAir/*`)

All new Swift sources target Swift 5 / iOS 17+ (`import Charts`) and are auto-included by `ios/project.yml`.

1. **Root tab bar (`ios/FitbitAir/FitbitAirApp.swift` — 2 lines added):**
   Add a 4th tab after `JournalView()`:
   ```swift
   TrendsView()
       .tabItem { Label("Trends", systemImage: "chart.xyaxis.line") }
   ```
2. **Models & pure formatting (`ios/FitbitAir/TrendsModels.swift`):**
   - `Decodable, Equatable, Sendable` structs with explicit `CodingKeys` mirroring `trends_models.py` verbatim (default `JSONDecoder()` always works).
   - Forward-compatible `.unknown(String)` cases on `TrendChartType`, `TrendStatus`, `CardioLoadStatus`, and `ReportSummaryStatus`.
   - `TrendMetric` (12 cases, display labels, units) and `TrendRange` (`week` = `"W"`, `month` = `"M"`, `sixMonths` = `"6M"`).
   - `TrendsFormatting` pure helpers:
     - `parseISODate(_ ymd: String) -> Date?` (UTC `en_US_POSIX` `YYYY-MM-DD`).
     - `lineSegments(from points: [TrendPoint]) -> [TrendLineSegment]` — splits `points` into contiguous non-null runs so Swift Charts renders `null`s as genuine visual **gaps** rather than interpolating straight lines across missing days!
     - `formatValue(_:unit:)`, `formatSignedChange(_:unit:)`, `formatPeriodRange(start:end:)`, `formatCardioBand(_:)`, `cardioStatusLabel(_:)`, `summaryStatusMessage(status:detail:)`.
3. **Client (`ios/FitbitAir/TrendsClient.swift`):**
   - `TrendsEndpoint`: `trendsURL(baseURL:metric:range:end:)`, `weeklyReportURL(baseURL:end:)`, `monthlyReportURL(baseURL:end:)` delegating base normalization to `TodayEndpoint.makeURL(baseURL:path:)`.
   - `TrendsFetching: Sendable` protocol (`fetchTrend(from:token:)`, `fetchReport(from:token:)`).
   - `URLSessionTrendsClient: TrendsFetching` reusing `URLSessionTodayClient.makeRequest(url:token:)` (`trendTimeout = 10`, `reportTimeout = 60`), mapping 401/HTTP/decode errors to `TodayClientError`.
4. **ViewModel (`ios/FitbitAir/TrendsViewModel.swift`):**
   - `@MainActor final class TrendsViewModel: ObservableObject` holding `selectedMetric`, `selectedRange`, `trendState`, `weeklyReportState`, and `monthlyReportState`.
   - Pull-to-refresh preserves existing `.loaded` data; ignores `CancellationError` / `URLError.cancelled` via `TodayViewModel.isCancellation`; guards against stale out-of-order trend responses via a monotonic request ID when the user switches metric or range quickly; invalid base URL sets `.error` without invoking `TrendsFetching`.
   - Loads `GET /trends` on Charts tab appearance and metric/range changes; loads `GET /reports/weekly` and `GET /reports/monthly` lazily when the user opens the Reports pane (so viewing Charts never triggers a Claude report summary call prematurely).
5. **Views (`ios/FitbitAir/TrendsView.swift` & `ios/FitbitAir/ReportsView.swift`):**
   - `TrendsView`: `NavigationStack` titled `"Trends"`, `@AppStorage("backendBaseURL")` + `@AppStorage("backendAPIToken")`, toolbar gear button presenting existing `SettingsSheet` unchanged, top `Charts | Reports` segmented picker (matching `JournalView`).
   - **Charts pane:**
     - Metric picker (`Menu` style listing all 12 metrics) + `W / M / 6M` segmented control.
     - Swift Charts `Chart` over fixed X domain `[startDate, endDate]`:
       - `.line`: plots each `TrendLineSegment` from `TrendsFormatting.lineSegments(from:)` with `LineMark(..., series: .value("Segment", segment.id))` and `PointMark` so gaps break cleanly and isolated points remain visible.
       - `.bar`: plots `BarMark` only for non-`nil` points so missing days appear as empty gaps.
     - Missing-data state (`status == .missingData`): neutral empty-chart card showing `detail` (e.g., VO2 max permission/GPS guidance).
     - Summary card: Average, Min, Max, Latest (+ date), Coverage (`N of M days`).
   - **Reports pane (`ReportsView.swift`):**
     - Weekly Report card and Monthly Report card (independent load/error states, pull-to-refresh).
     - Each card shows period dates, Coach Summary (or styled paused-budget / daily-limit / unavailable / no-data status banner), Weekly Target Cardio Load band gauge + `Below` / `In` / `Above` / `Need more history` badge (weekly card), Workouts count/minutes + delta, VO2 Max latest/level/delta (or neutral missing state), and the per-metric average + signed delta grid.

---

### 8. Documentation Update (`docs/ARCHITECTURE.md`)

Update **only** the `Status` column in `docs/ARCHITECTURE.md` §5 (Slice Roadmap) to match repository reality:
- Slices **1–3, 5–7**: `**Done**`
- Slice **4** (Google Health core import): `**Done** *(scheduled sync in open PR)*`
- Slice **8** (Rubric evals): stays `**Planned**`
- Slice **9** (Trends & weekly/monthly reports): `**In progress (PR open)**`
- Slices **10–16**: unchanged.

Do **not** edit `README.md`, `HANDOFF.md`, or `.env.example`.

---

### 9. Verification & Test Plan

#### Backend (`uv run pytest`, zero network calls)
1. **`tests/test_trends_scoring.py`:**
   - Pure-module import guard verifying `trends_scoring.py` imports stdlib + `fitbit_air.scoring` only (zero DB/HTTP/clock/env I/O).
   - `trend_window_bounds` and `build_trend_series`: `week` (7d), `month` (30d), `6m` (26 weekly averages over 182d), missing days stay `None` (never `0`), non-null denominator for weekly averages, all-null bucket stays `None`, empty dataset -> `missing_data`.
   - `score_weekly_cardio_load`: exact equality on every row of the worked-example table (`below`, `in` center & both inclusive boundaries, `above`, 2-week minimum, partial 5/7 week normalization, <2 valid weeks -> `insufficient_data`, <4 tracked days/week -> `insufficient_data`, zero prior load -> `insufficient_data`, empty current week -> `insufficient_data`, negative/`NaN`/`Inf` -> `invalid_data`).
   - `report_period_bounds` and `summarize_period_comparison` (including `-0.0` normalization and one-sided missing data).
2. **`tests/test_vo2max_sync.py`:**
   - `008_trends_reports.sql` creates `daily_vo2_max` and `report_summaries` idempotently; `CHECK` constraints reject `vo2_max <= 0`, `vo2_max > 100`, invalid `cardio_fitness_level`, negative covariance, invalid `period_type`, blank `summary_text`.
   - `parse_daily_vo2_max` handles valid `dailyVo2Max` payloads, `CARDIO_FITNESS_LEVEL_UNSPECIFIED` -> `None`, omitted optional fields, out-of-range `vo2Max` skipped, invalid dates skipped.
   - Strict Google Health v4 mock sync for `daily-vo2-max`: asserts exact filter string `daily_vo2_max.date >= "2026-03-01" AND daily_vo2_max.date < "2026-03-09"` (closed-open, no `<=`, no hyphens), idempotent upsert on repeat sync, HTTP `403` marks `daily-vo2-max` forbidden while other types succeed (`status == "partial"`) and `GET /trends?metric=vo2max&range=week` returns `200` with `status == "missing_data"`.
3. **`tests/test_trends_and_reports_api.py`:**
   - Auth: `GET /trends`, `GET /reports/weekly`, `GET /reports/monthly` return `401` (`WWW-Authenticate: Bearer`) without valid bearer token.
   - `/trends` validation: `422` on unknown/missing `metric`, unknown/missing `range`, malformed `end`; default `end` honors `America/Chicago` via monkeypatched `api._now_utc`.
   - `/trends` parity & missing days: all 12 metrics return expected lengths (`7` / `30` / `26`), `recovery`/`readiness`/`strain`/`sleep_score` match `GET /today` & `GET /readiness` identically on overlapping dates, untracked days return `null` (never `0`) even for `strain` and `workouts_*`, and missing `vo2max` returns `status == "missing_data"`.
   - `/reports/weekly` and `/reports/monthly` with `FITBIT_AIR_COACH_CLIENT=fake` (zero network, no `ANTHROPIC_API_KEY`):
     - First call generates summary (`summary_status == "ok"`), writes 1 row to `api_usage_ledger` (`source="coach"`, `operation="report_weekly"` / `"report_monthly"`, `model="claude-haiku-5-5"`), and caches in `report_summaries`.
     - Repeat call for same period returns identical `summary` with `summary_status == "cached"`, **0** additional client calls, and **0** additional ledger rows.
     - Monthly budget cap (`>= $5.00` in current Chicago month): returns HTTP `200` with `summary is None`, `summary_status == "paused_budget"`, inserts deduplicated `budget_paused` card in `coach_feed`, makes zero client calls; already-cached periods still return `"cached"`.
     - Daily limit (`>= 20` coach calls today in `America/Chicago`): returns HTTP `200` with `summary is None`, `summary_status == "daily_limit"`, inserts **no** `budget_paused` card, makes zero client calls.
     - Live mode without `ANTHROPIC_API_KEY` (and mocked Anthropic SDK error): returns HTTP `200` with `summary is None`, `summary_status == "unavailable"` without crashing or caching failure.
     - Empty DB: returns HTTP `200` with `summary is None`, `summary_status == "no_data"`, zero client calls, zero ledger rows.
4. **Regression:** `tests/test_migrations.py`, `tests/test_google_health_sync.py`, `tests/test_reset_and_backfill.py`, `tests/test_manual_sync_freshness.py`, and the entire existing `uv run pytest` suite pass green.

#### iOS (`FitbitAirTests` via macOS CI `xcodebuild test`, zero network calls)
1. Commit all 5 JSON fixtures under `ios/FitbitAirTests/Fixtures/`.
2. **`TrendsModelTests.swift`:** decodes all 5 fixtures with default `JSONDecoder()`, verifies explicit `CodingKeys`, null points, unknown enum forward compatibility, `TrendsFormatting` helpers, `TrendsFormatting.lineSegments(from:)` gap splitting (leading/middle/trailing nulls, single-point island, all-null -> empty), and `TrendsEndpoint` URL building.
3. **`TrendsViewModelTests.swift`:** uses mock `TrendsFetching` (zero `URLSession`) verifying `loadTrend` transitions, pull-to-refresh preserving loaded data, cancellation safety, rapid metric/range switch stale-response protection, 401 messaging, invalid URL rejection, and `loadReports` decoding weekly + paused-budget monthly reports into `.loaded`.

---

## Out of Scope

Explicitly cut from Slice 9 MVP:
- **Scheduled/cron report generation** (reports are lazy-only on HTTP request; no `JobRunner` or LaunchAgent job).
- **Multi-metric overlay charts**, interactive drag scrubbers/tooltips, custom date-range pickers (`YTD` / `1Y` / arbitrary `start..end`), CSV/PDF export, or report sharing.
- **Per-workout detail list / GPS map view / workout HR-zone breakdown UI** or manual workout logging.
- **Syncing `vo2-max` or `run-vo2-max` interval/session types** (`daily-vo2-max` daily record type only).
- **Seeding `daily_vo2_max` or `daily_activity` in `fitbit-air-seed`**, or modifying `fitbit-air-reset` (`seed.py` and `reset.py` stay untouched).
- **Posting weekly/monthly reports automatically into `coach_feed`** (reports live on `/reports/weekly` & `/reports/monthly` and the iOS Trends -> Reports pane; only the existing `$5` budget guard writes `budget_paused` to `coach_feed`).
- **Force-regenerate / invalidate report summary endpoint** (`POST /reports/.../regenerate`).
- **Editing `README.md`, `HANDOFF.md`, `.env.example`, or adding new environment variables**.
- **Slice 8 rubric evals, Slice 10 stress proxy, Slice 11 strength/nutrition, Slice 12 healthspan index, push notifications, HealthKit, or paid Apple Developer capabilities**.

---

## Acceptance Checklist

Every item below must be verified before approval:

1. [ ] **AC-1 (Migration 008 & schema idempotence):** `src/fitbit_air/migrations/008_trends_reports.sql` creates `daily_vo2_max` and `report_summaries` (with all `CHECK` constraints and index) via `db.init_db` / `apply_migrations`; re-running migrations is idempotent and records `008_trends_reports` once; `db.py` and `migrations/__init__.py` are untouched; `tests/test_migrations.py` passes.
2. [ ] **AC-2 (Google Health v4 `daily-vo2-max` import & strict mock):** `daily-vo2-max` is registered in `DAILY_VITAL_TYPES` with a minimal (<= 4-line) edit in `google_health_sync.py` and parsing/upsert logic in `google_health_db.py`; requests hit `/v4/users/me/dataTypes/daily-vo2-max/dataPoints:reconcile` with exact closed-open filter `daily_vo2_max.date >= "YYYY-MM-DD" AND daily_vo2_max.date < "YYYY-MM-DD"`; strict mock validates grammar, parses `dailyVo2Max` (`vo2Max`, `cardioFitnessLevel`, `estimated`, `vo2MaxCovariance`), handles HTTP `403` cleanly (`status == "partial"`, `GET /trends?metric=vo2max` returns `status == "missing_data"`), and keeps `test_google_health_sync.py`, `test_reset_and_backfill.py`, and `test_manual_sync_freshness.py` green.
3. [ ] **AC-3 (Pure trends & cardio load module):** `src/fitbit_air/trends_scoring.py` imports stdlib + `fitbit_air.scoring` only (zero I/O); unit tests pin `week` (7d), `month` (30d), and `6m` (26 weekly averages over 182d) bucketing, prove missing days stay `None` (never `0`), and verify every worked-example row of `score_weekly_cardio_load` (`below` / `in` inclusive boundaries / `above` / `insufficient_data` when `< 2` valid prior weeks, `< 4` tracked days/week, zero prior load, or empty current week / `invalid_data` on negative or non-finite inputs).
4. [ ] **AC-4 (`GET /trends` contract & scorer reuse):** Bearer-authenticated `GET /trends?metric=<m>&range=week|month|6m` (optional `&end=YYYY-MM-DD`, default `America/Chicago` today) supports all 12 canonical metrics, rejects missing/invalid `metric`, `range`, or `end` with HTTP `422`, reuses existing pure scorers (`scoring.score_sleep`, `scoring.score_strain`, `scoring.score_recovery`, `sleep_detail.score_sleep_need_and_debt`, `sleep_detail.score_readiness`) with exact parity to `/today` and `/readiness`, returns `null` on untracked days (never `0`), and returns `status == "missing_data"` when no data exists (including `vo2max`).
5. [ ] **AC-5 (`GET /reports/weekly` & `GET /reports/monthly` rollups):** Both bearer-authenticated endpoints accept optional `?end=YYYY-MM-DD` (default `America/Chicago` today, `422` on malformed), return period & previous-period dates (7d vs 7d; 30d vs 30d), per-metric averages and signed changes, workouts count/minutes + changes, Weekly Target Cardio Load on weekly (`null` on monthly), and VO2 max latest/level/change (or clean `missing_data`).
6. [ ] **AC-6 (Lazy cached coach summaries & budget enforcement):** Report summaries are generated lazily on first request for a period with data, go through `coach_client`, `coach_budget.enforce_pre_call`, and `coach_db.record_usage` (`source="coach"`, `model="claude-haiku-5-5"`), and cache in `report_summaries` so repeat requests return `summary_status == "cached"` with zero client calls and zero ledger entries; `FITBIT_AIR_COACH_CLIENT=fake` works end-to-end with zero network calls and no API key; no scheduler job exists.
7. [ ] **AC-7 (Graceful report summary degradation):** When monthly `$5.00` cap is reached, daily 20-call cap is reached, API key is missing/invalid, upstream Anthropic fails, or the period has no data, `GET /reports/weekly` and `GET /reports/monthly` still return HTTP `200` with full numeric rollups, `summary: null`, and plain `summary_status` (`"paused_budget"`, `"daily_limit"`, `"unavailable"`, `"no_data"`), without caching failures; monthly budget cap ensures the deduplicated `budget_paused` feed card while daily limit does not.
8. [ ] **AC-8 (iOS Trends tab & Swift Charts):** `ios/FitbitAir/FitbitAirApp.swift` adds only the `Trends` tab (`Today`, `Coach`, `Journal`, `Trends`); new `Trends*.swift` / `ReportsView.swift` files follow existing client/model/viewmodel + Settings URL/token patterns, render all 12 metrics across `W` / `M` / `6M` using Swift Charts (`import Charts`) with `null`s rendered as genuine gaps (disconnected line segments / omitted bars), and display weekly & monthly report cards including the cardio load target band vs actual and coach summary or paused/unavailable status.
9. [ ] **AC-9 (iOS fixtures & XCTests):** All 5 JSON fixtures under `ios/FitbitAirTests/Fixtures/` plus `TrendsModelTests.swift` and `TrendsViewModelTests.swift` verify decoding (`CodingKeys`, nulls, forward-compatible enums), formatting, line gap-splitting, URL construction, and ViewModel states with zero network calls; macOS CI `xcodebuild test` passes green.
10. [ ] **AC-10 (Docs updated accurately):** `docs/ARCHITECTURE.md` §5 `Status` column marks Slices 1–7 `Done` (noting Slice 4's scheduled sync is in an open PR), Slice 8 `Planned`, and Slice 9 `In progress (PR open)`.
11. [ ] **AC-11 (Parallel-PR conflict safety & zero scope creep):** `README.md`, `HANDOFF.md`, `.env.example`, `src/fitbit_air/{config,jobs,server,sleep_detail,db,scoring,models,seed,reset,google_auth,google_health_client}.py`, `tests/test_config_and_server.py`, `ios/project.yml`, `ios/FitbitAir/{CoachView,SleepVitalsModels,VitalsView,SleepDetailView}.swift`, and `ios/FitbitAirTests/Slice05Tests.swift` are completely untouched; zero new env vars; zero committed secrets; none of the Out of Scope items are present.
12. [ ] **AC-12 (All tests green):** `uv run pytest -q` passes with zero failures/errors across all new and existing Python tests, and GitHub Actions Python + iOS workflows are green.
