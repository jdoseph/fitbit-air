# Slice 01 — Core: Data Model, Scoring, Sample Data & API

**Product:** Fitbit Air (personal WHOOP-replacement MVP for Joseph Do)
**Stack:** Python 3.13, FastAPI, SQLite (stdlib `sqlite3`, no ORM), `pytest`, `uv` (`src` layout, package `fitbit_air`)

## Goal

Establish the runnable core of Fitbit Air: a `uv`-managed Python 3.13 repository with a SQLite schema and repository layer, pure deterministic scoring functions (sleep, strain, recovery, ACWR), a seeded 60-day fixture generator with CLI, comprehensive `pytest` tests pinning hand-verified outputs and edge cases, a `GET /today` FastAPI endpoint backed by `FITBIT_AIR_DB`, and GitHub Actions CI.

## Non-goals

Explicitly out of scope for Slice 1:
- **Strava** integration
- **Google Health** / Health Connect / Fitbit cloud integration
- **Any OAuth or external ETL / sync pipelines**
- **LLM agent** or AI coaching
- **SMS / texting** or push notifications
- **Evals** or LLM evaluation harnesses
- **Auth** (authentication, authorization, multi-user tenancy)
- **Frontend** (web, mobile, or dashboard UI)
- **Docker** / containerization
- **Deployment** (cloud hosting, Terraform/IaC, reverse proxies)

## Layout

```text
.github/workflows/ci.yml
docs/specs/slice-01-core.md
pyproject.toml
uv.lock
README.md
src/fitbit_air/
  __init__.py
  db.py          # SQLite DDL, connection helper, repository queries/upserts
  models.py      # Shared dataclasses / Pydantic response schemas
  scoring.py     # Pure scoring functions (stdlib only; zero I/O)
  seed.py        # Seeded 60-day sample data generator + CLI entry point
  api.py         # FastAPI app (`app`) exposing GET /today
tests/
  test_scoring.py
  test_db.py
  test_seed.py
  test_api.py
```

**Packaging (`pyproject.toml`):**
- `requires-python = ">=3.13"` with `hatchling` build backend (`packages = ["src/fitbit_air"]`).
- Runtime dependencies: `fastapi`, `uvicorn`.
- Dev dependency group (`[dependency-groups] dev`): `pytest`, `httpx` (required by FastAPI `TestClient`).
- CLI script entry point: `[project.scripts]` -> `fitbit-air-seed = "fitbit_air.seed:main"`.
- `README.md`: short setup, seed, API run (`uv run uvicorn fitbit_air.api:app`), and test (`uv run pytest`) instructions.

## Data model (DDL)

All dates are ISO-8601 `YYYY-MM-DD` strings; timestamps are ISO-8601 strings (`YYYY-MM-DDTHH:MM:SS`). Connections execute `PRAGMA foreign_keys = ON;`. `init_db(conn)` runs the idempotent DDL below and inserts the default single-row `user_profile` for Joseph Do.

```sql
CREATE TABLE IF NOT EXISTS user_profile (
    id                     INTEGER PRIMARY KEY CHECK (id = 1),
    name                   TEXT    NOT NULL DEFAULT 'Joseph Do',
    max_hr_bpm             INTEGER NOT NULL DEFAULT 190  CHECK (max_hr_bpm > 0),
    default_rhr_bpm        REAL    NOT NULL DEFAULT 55.0 CHECK (default_rhr_bpm > 0 AND default_rhr_bpm < max_hr_bpm),
    default_sleep_need_min INTEGER NOT NULL DEFAULT 480  CHECK (default_sleep_need_min > 0)
);

CREATE TABLE IF NOT EXISTS daily_sleep (
    date             TEXT    PRIMARY KEY CHECK (length(date) = 10),
    time_in_bed_min  INTEGER NOT NULL CHECK (time_in_bed_min >= 0),
    time_asleep_min  INTEGER NOT NULL CHECK (time_asleep_min >= 0),
    sleep_need_min   INTEGER NULL     CHECK (sleep_need_min IS NULL OR sleep_need_min > 0)
);

CREATE TABLE IF NOT EXISTS daily_rhr (
    date     TEXT PRIMARY KEY CHECK (length(date) = 10),
    rhr_bpm  REAL NOT NULL CHECK (rhr_bpm > 0)
);

CREATE TABLE IF NOT EXISTS daily_hrv (
    date      TEXT PRIMARY KEY CHECK (length(date) = 10),
    rmssd_ms  REAL NOT NULL CHECK (rmssd_ms > 0)
);

CREATE TABLE IF NOT EXISTS workouts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    date          TEXT    NOT NULL CHECK (length(date) = 10),
    start_time    TEXT    NOT NULL,
    duration_min  REAL    NOT NULL CHECK (duration_min >= 0),
    avg_hr_bpm    REAL    NOT NULL CHECK (avg_hr_bpm > 0),
    max_hr_bpm    REAL    NOT NULL CHECK (max_hr_bpm > 0),
    sport         TEXT    NULL
);

CREATE INDEX IF NOT EXISTS idx_workouts_date ON workouts (date);

INSERT OR IGNORE INTO user_profile (id) VALUES (1);
```

**Repository (`db.py`):** Provides `get_connection(db_path)` (creates parent dirs if needed, calls `init_db`), `init_db(conn)`, `get_user_profile(conn)`, `upsert_user_profile(...)`, `upsert_sleep(...)`, `upsert_rhr(...)`, `upsert_hrv(...)`, `insert_workout(...)`, `get_sleep(conn, date)`, `get_rhr(conn, date)`, `get_hrv(conn, date)`, `get_workouts(conn, date)`, `get_rhr_window(conn, start_date, end_date)`, `get_hrv_window(conn, start_date, end_date)`, `get_workouts_window(conn, start_date, end_date)`, and `get_earliest_data_date(conn)` (minimum `date` across `daily_sleep`, `daily_rhr`, `daily_hrv`, `workouts`, or `None` if all four are empty).

## Scoring

All scoring functions live in `src/fitbit_air/scoring.py` and MUST be **pure** (no DB, filesystem, clock, env, or network I/O; stdlib imports only). Every function returns a typed result object with `value`, `status`, and `detail` (`None` when `status == "ok"`, human-readable reason otherwise), plus metric-specific fields noted below.

**Shared conventions:**
- Helper: `clamp(x, lo, hi) = max(lo, min(hi, x))`.
- Rounding: Python built-in `round(...)` applied **only** at final output formatting (intermediate calculations use IEEE-754 `float`). Zone labels are assigned from the **rounded** final value so displayed values and zones never disagree.
- Status values: `"ok"`, `"missing_data"`, `"insufficient_baseline"`, `"zero_chronic_load"`, `"invalid_data"`. Functions MUST NEVER raise `ZeroDivisionError` or crash on missing/degenerate inputs.

### 1. Sleep Score (`0–100`, integer)

**Signature:** `score_sleep(time_in_bed_min: float | None, time_asleep_min: float | None, sleep_need_min: float = 480) -> SleepScoreResult`

- Missing/invalid guards (in order):
  1. `time_in_bed_min is None` or `time_asleep_min is None` -> `value=None, status="missing_data"`.
  2. `time_in_bed_min <= 0` or `sleep_need_min <= 0` or `time_asleep_min < 0` -> `value=None, status="invalid_data"` (guards `0 / 0` when `time_in_bed_min == 0`).
- Formula:
  - `duration_ratio = clamp(time_asleep_min / sleep_need_min, 0.0, 1.0)`
  - `efficiency     = clamp(time_asleep_min / time_in_bed_min, 0.0, 1.0)`
  - `raw            = 100.0 * (0.70 * duration_ratio + 0.30 * efficiency)`
  - `value          = round(clamp(raw, 0.0, 100.0))` (`int`)

**Worked examples (pinned by tests):**
| Case | `in_bed` | `asleep` | `need` | Intermediate | Expected `(value, status)` |
|---|---:|---:|---:|---|---|
| Solid night | 460 | 420 | 480 | `dur=0.875`, `eff=420/460=0.913043`, `raw=88.6413` | `(89, "ok")` |
| Short night | 360 | 300 | 480 | `dur=0.625`, `eff=300/360=0.833333`, `raw=68.75` | `(69, "ok")` |
| Clamped oversleep | 500 | 540 | 480 | `dur=1.0`, `eff=1.0`, `raw=100.0` | `(100, "ok")` |
| Zero asleep | 480 | 0 | 480 | `dur=0.0`, `eff=0.0`, `raw=0.0` | `(0, "ok")` |
| Zero in bed | 0 | 0 | 480 | division-by-zero guard | `(None, "invalid_data")` |
| Missing record | `None` | `None` | 480 | missing guard | `(None, "missing_data")` |

### 2. Strain (`0.0–21.0`, 1 decimal) via Banister TRIMP

**Signatures:**
- `workout_trimp(duration_min: float, avg_hr_bpm: float, rhr_bpm: float, max_hr_bpm: float) -> float`
- `score_strain(workouts: Sequence[WorkoutLoadInput], rhr_bpm: float = 55.0, max_hr_bpm: float = 190.0) -> StrainResult` (returns `value`, `total_trimp`, `status`, `detail`)

- Guards:
  1. `max_hr_bpm <= rhr_bpm` or `rhr_bpm <= 0` -> `value=None, total_trimp=None, status="invalid_data"`.
  2. Any workout with `duration_min < 0` or `avg_hr_bpm <= 0` -> `value=None, total_trimp=None, status="invalid_data"`.
- Per-workout Banister TRIMP (male exponential constant `1.92`, scale `0.64`):
  - `hr_ratio = clamp((avg_hr_bpm - rhr_bpm) / (max_hr_bpm - rhr_bpm), 0.0, 1.0)`
  - `trimp    = duration_min * hr_ratio * 0.64 * exp(1.92 * hr_ratio)` (`0.0` when `duration_min == 0` or `avg_hr_bpm <= rhr_bpm`)
- Day aggregation & logarithmic mapping:
  - `raw_total_trimp = sum(workout_trimp(...) for w in workouts)` (`0.0` when `workouts` is empty)
  - `raw_strain      = 6.0 * ln(1.0 + raw_total_trimp / 15.0)` (saturates at `21.0` near TRIMP `481.73`)
  - `value           = round(clamp(raw_strain, 0.0, 21.0), 1)`
  - `total_trimp     = round(raw_total_trimp, 2)`
- When assembling from SQLite for day `D`, use day `D`'s `daily_rhr.rhr_bpm` if present, else `user_profile.default_rhr_bpm`.

**Worked examples (`rhr=55.0, max_hr=190.0`, reserve `135.0`, pinned by tests):**
| Case | Workouts `(duration_min, avg_hr_bpm)` | Intermediate | Expected `(value, total_trimp, status)` |
|---|---|---|---|
| Two workouts | `(45, 163), (30, 109)` | `r1=0.80 -> t1=107.0431`; `r2=0.40 -> t2=16.5539`; `tot=123.5970`; `raw=13.3411` | `(13.3, 123.6, "ok")` |
| Clamped marathon | `(210, 163)` | `r=0.80 -> t=499.5346`; `raw=21.2113 -> clamp 21.0` | `(21.0, 499.53, "ok")` |
| Rest day | `[]` | `tot=0.0`, `raw=0.0` | `(0.0, 0.0, "ok")` |
| Zero dur + below RHR | `(0, 150), (30, 50)` | `t1=0.0`; `r2=clamp(-5/135)=0.0 -> t2=0.0` | `(0.0, 0.0, "ok")` |
| Invalid HR bounds | `(30, 140)` with `rhr=190, max=190` | `max_hr_bpm <= rhr_bpm` | `(None, None, "invalid_data")` |

### 3. Recovery Score (`0–100`, integer)

**Signature:** `score_recovery(hrv_today: float | None, rhr_today: float | None, sleep_score: float | None, hrv_baseline: Sequence[float], rhr_baseline: Sequence[float]) -> RecoveryResult` (returns `value`, `zone`, `status`, `detail`)

- Baseline window: strictly prior 30 calendar days `[D - 30d, D - 1d]` (excludes target date `D`).
- Constants: `MIN_BASELINE_DAYS = 7`, `HRV_STD_FLOOR = 5.0` ms, `RHR_STD_FLOOR = 2.0` bpm.
- Guards (strictly in this precedence order):
  1. `hrv_today is None` or `rhr_today is None` or `sleep_score is None` -> `value=None, zone=None, status="missing_data"`.
  2. `hrv_today <= 0` or `rhr_today <= 0` or any baseline entry `<= 0` -> `value=None, zone=None, status="invalid_data"`.
  3. `len(hrv_baseline) < 7` or `len(rhr_baseline) < 7` -> `value=None, zone=None, status="insufficient_baseline"`.
- Formula (using population std `statistics.pstdev`, `ddof=0`):
  - `hrv_mean = fmean(hrv_baseline)`, `hrv_sd = max(pstdev(hrv_baseline), 5.0)`
  - `rhr_mean = fmean(rhr_baseline)`, `rhr_sd = max(pstdev(rhr_baseline), 2.0)`
  - `z_hrv    = clamp((hrv_today - hrv_mean) / hrv_sd, -2.5, 2.5)` (higher HRV is better)
  - `z_rhr    = clamp((rhr_mean - rhr_today) / rhr_sd, -2.5, 2.5)` (lower RHR is better)
  - `hrv_sub  = clamp(50.0 + 20.0 * z_hrv, 0.0, 100.0)`
  - `rhr_sub  = clamp(50.0 + 20.0 * z_rhr, 0.0, 100.0)`
  - `sleep_sub = clamp(float(sleep_score), 0.0, 100.0)`
  - `raw      = 0.50 * hrv_sub + 0.25 * rhr_sub + 0.25 * sleep_sub`
  - `value    = round(clamp(raw, 0.0, 100.0))` (`int`)
- Zone (from rounded `value`): `>= 67` -> `"green"`, `34..66` -> `"yellow"`, `<= 33` -> `"red"`.

**Worked examples (pinned by tests):**
Baseline fixtures:
- `HRV_B = [50, 54, 54, 58, 58, 62, 62, 66, 66, 70]` -> exact `mean = 60.0`, `pstdev = 6.0`.
- `RHR_B = [50, 52, 52, 54, 54, 56, 56, 58, 58, 60]` -> exact `mean = 55.0`, `pstdev = 3.0`.

| Case | Inputs `(hrv, rhr, sleep)` | Baselines | Intermediate | Expected `(value, zone, status)` |
|---|---|---|---|---|
| Green day | `(69, 52, 89)` | `HRV_B`, `RHR_B` | `z_hrv=+1.5 (80)`, `z_rhr=+1.0 (70)`, `raw=40+17.5+22.25=79.75` | `(80, "green", "ok")` |
| Red day | `(48, 61, 69)` | `HRV_B`, `RHR_B` | `z_hrv=-2.0 (10)`, `z_rhr=-2.0 (10)`, `raw=5+2.5+17.25=24.75` | `(25, "red", "ok")` |
| Flat baseline (floor) | `(65, 53, 82)` | `[60]*7`, `[55]*7` | `hrv_sd=5.0`, `rhr_sd=2.0`, `z=+1.0/+1.0 (70/70)`, `raw=73.0` | `(73, "green", "ok")` |
| Upper clamp | `(90, 40, 100)` | `HRV_B`, `RHR_B` | `z_hrv=2.5 (100)`, `z_rhr=2.5 (100)`, `raw=100.0` | `(100, "green", "ok")` |
| Lower clamp | `(30, 75, 0)` | `HRV_B`, `RHR_B` | `z_hrv=-2.5 (0)`, `z_rhr=-2.5 (0)`, `raw=0.0` | `(0, "red", "ok")` |
| No baseline yet | `(65, 54, 85)` | `HRV_B[:6]`, `RHR_B[:6]` | `len=6 < 7` | `(None, None, "insufficient_baseline")` |
| Missing HRV | `(None, 54, 85)` | `HRV_B`, `RHR_B` | missing guard takes precedence | `(None, None, "missing_data")` |

### 4. Training Load ACWR (Rolling Average)

**Method choice:** **Coupled rolling average** (7-day simple mean divided by 28-day simple mean) rather than EWMA, for transparency and horizon independence. Daily load is each calendar day's raw summed Banister TRIMP (`0.0` on rest days).

**Signature:** `score_acwr(daily_loads: Sequence[float]) -> AcwrResult` (returns `value`, `zone`, `acute_load`, `chronic_load`, `status`, `detail`)

- `daily_loads` is ordered oldest -> newest, ending on target date `D`.
- When assembling from SQLite for date `D`: find `earliest = get_earliest_data_date(conn)`. If `earliest is None` or `(D - earliest).days + 1 < 28`, pass only the available days (`< 28` entries) so ACWR reports `"insufficient_baseline"` instead of padding pre-onboarding days with zeros. Once at least 28 days of history exist, pass the 28-element daily raw TRIMP list for `[D - 27d, D]` (`0.0` on rest days; each day's workouts use that day's `daily_rhr.rhr_bpm` if present, else `user_profile.default_rhr_bpm`).
- Guards (in order):
  1. Any load `< 0` -> `value=None, zone=None, acute_load=None, chronic_load=None, status="invalid_data"`.
  2. `len(daily_loads) < 28` -> `value=None, zone=None, acute_load=None, chronic_load=None, status="insufficient_baseline"`.
  3. Compute `acute = sum(daily_loads[-7:]) / 7.0` and `chronic = sum(daily_loads[-28:]) / 28.0`. If `chronic == 0.0` -> `value=None, zone=None, acute_load=round(acute, 2), chronic_load=0.0, status="zero_chronic_load"`.
- Formula:
  - `value = round(acute / chronic, 2)`
  - `acute_load = round(acute, 2)`, `chronic_load = round(chronic, 2)`
- Zone labels (from rounded `value`):
  - `< 0.80` -> `"undertraining"`
  - `0.80 <= value <= 1.30` -> `"sweet_spot"`
  - `1.30 < value <= 1.50` -> `"caution"`
  - `> 1.50` -> `"high_risk"`

**Worked examples (pinned by tests):**
| Case | `daily_loads` (oldest -> newest) | `acute` | `chronic` | Raw ratio | Expected `(value, zone, status)` |
|---|---|---:|---:|---:|---|
| Sweet spot | `[80.0]*21 + [100.0]*7` | 100.0 | 85.0 | 1.176471 | `(1.18, "sweet_spot", "ok")` |
| Caution | `[60.0]*21 + [100.0]*7` | 100.0 | 70.0 | 1.428571 | `(1.43, "caution", "ok")` |
| High risk | `[60.0]*21 + [120.0]*7` | 120.0 | 75.0 | 1.600000 | `(1.6, "high_risk", "ok")` |
| Undertraining | `[100.0]*21 + [50.0]*7` | 50.0 | 87.5 | 0.571429 | `(0.57, "undertraining", "ok")` |
| Zero chronic | `[0.0]*28` | 0.0 | 0.0 | — | `(None, None, "zero_chronic_load")` |
| No baseline | `[80.0]*27` | `None` | `None` | — | `(None, None, "insufficient_baseline")` |

## Sample data

`src/fitbit_air/seed.py` provides `seed_database(db_path: Path | str, days: int = 60, seed: int = 42, end_date: date = date(2026, 3, 1)) -> SeedSummary` and CLI `main()`:
- Uses an isolated `random.Random(seed)` instance (never mutates global `random` state).
- Initializes schema, clears existing rows in `daily_sleep`, `daily_rhr`, `daily_hrv`, `workouts` (making re-seeding idempotent), and upserts Joseph Do's default `user_profile` (`max_hr_bpm=190`, `default_rhr_bpm=55.0`, `default_sleep_need_min=480`).
- Generates `days` consecutive calendar days ending on `end_date` (default `2026-01-01` through `2026-03-01`, 60 days):
  - `daily_sleep`: `time_in_bed_min` in `420..540`, `time_asleep_min` 82%–96% of `time_in_bed_min` (`<= time_in_bed_min`), `sleep_need_min` mostly `480` with occasional `NULL` to exercise profile default fallback.
  - `daily_rhr`: centered near `55.0` bpm (`~49–62`), `daily_hrv`: centered near `60.0` ms (`~42–82`).
  - `workouts`: ~4–5 active days/week across `"running"`, `"cycling"`, `"strength"`, `"walking"`, including explicit rest days (0 workouts) and occasional 2-workout days; durations `25–90` min, `avg_hr_bpm` `110–172`, `max_hr_bpm` in `[avg_hr_bpm, 190]`.
- CLI flags (invocable via `uv run fitbit-air-seed` or `uv run python -m fitbit_air.seed`):
  - `--db PATH` (default: `$FITBIT_AIR_DB`, else `fitbit_air.db`)
  - `--days INT` (default: `60`)
  - `--seed INT` (default: `42`)
  - `--end-date YYYY-MM-DD` (default: `2026-03-01`)

## API

FastAPI app exported as `app` in `src/fitbit_air/api.py`. Reads DB path per request from env var `FITBIT_AIR_DB` (default `fitbit_air.db`) via a FastAPI dependency so tests can override it with `monkeypatch.setenv`.

### `GET /today`

- **Query parameter:** `date` (optional, `YYYY-MM-DD`). Defaults to server local `date.today()`. Invalid date format returns HTTP `422`.
- **Behavior:** Opens/initializes SQLite at `FITBIT_AIR_DB`, computes Sleep (falling back to `user_profile.default_sleep_need_min` when `daily_sleep.sleep_need_min` is `NULL`) -> Strain -> Recovery (passing Sleep's `value`) -> ACWR for the target date, and returns HTTP `200` even when metrics are missing or lack baseline (statuses explain why).

**Example `200 OK` response (all metrics available, values matching worked examples):**
```json
{
  "date": "2026-03-01",
  "recovery": {
    "value": 80,
    "zone": "green",
    "status": "ok",
    "detail": null
  },
  "strain": {
    "value": 13.3,
    "total_trimp": 123.6,
    "status": "ok",
    "detail": null
  },
  "sleep": {
    "value": 89,
    "status": "ok",
    "detail": null
  },
  "acwr": {
    "value": 1.18,
    "zone": "sweet_spot",
    "acute_load": 100.0,
    "chronic_load": 85.0,
    "status": "ok",
    "detail": null
  }
}
```

**Example partial-baseline fields (e.g., seeded day 1 `2026-01-01`):**
`recovery` returns `{"value": null, "zone": null, "status": "insufficient_baseline", "detail": "..."}` and `acwr` returns `{"value": null, "zone": null, "acute_load": null, "chronic_load": null, "status": "insufficient_baseline", "detail": "..."}`.

## CI

`.github/workflows/ci.yml`:
- Triggers on `push` to `main` and `pull_request` targeting `main`.
- Runs on `ubuntu-latest` using `actions/checkout@v4` and `astral-sh/setup-uv@v5` with `python-version: "3.13"` and caching enabled.
- Executes `uv sync --locked` followed by `uv run pytest`.

## Acceptance checklist

1. **AC-1 (Repo & uv setup):** `pyproject.toml`, `uv.lock`, `README.md`, and `src/fitbit_air/` exist; `uv sync --locked` succeeds cleanly under Python 3.13.
2. **AC-2 (SQLite schema & repository):** `init_db` creates `user_profile` (with default row `id=1` for Joseph Do), `daily_sleep`, `daily_rhr`, `daily_hrv`, `workouts`, and `idx_workouts_date`; re-running `init_db` is idempotent; window queries for recovery baselines strictly exclude target date `D` and bound `[D - 30d, D - 1d]`.
3. **AC-3 (Pure scoring module):** `src/fitbit_air/scoring.py` uses stdlib only and performs zero I/O (no `sqlite3`, `fastapi`, filesystem, or `datetime.today()` calls).
4. **AC-4 (Pinned worked examples):** `tests/test_scoring.py` asserts exact equality on every worked example table row in this spec (Sleep: 89, 69, 100, 0; Strain: 13.3/123.6, 21.0/499.53, 0.0/0.0; Recovery: 80/green, 25/red, 73/green, 100/green, 0/red; ACWR: 1.18/sweet_spot, 1.43/caution, 1.6/high_risk, 0.57/undertraining).
5. **AC-5 (Edge cases & crash safety):** `tests/test_scoring.py` verifies `None` + status (never exceptions or `ZeroDivisionError`) for missing inputs, `< 7` recovery baseline days, `< 28` ACWR days, flat baselines hitting std floors, `time_in_bed_min == 0`, zero-duration and below-RHR workouts, `max_hr_bpm <= rhr_bpm`, and 28 days of zero load (`zero_chronic_load`).
6. **AC-6 (Deterministic seeding & CLI):** Running `uv run fitbit-air-seed --db <path>` populates 60 days ending `2026-03-01`; seeding two paths with identical args produces identical table rows; re-seeding the same path twice yields identical row counts (no duplicate workouts).
7. **AC-7 (API contract):** `GET /today` honors `FITBIT_AIR_DB` per request: returns HTTP `200` with all 4 metrics `"ok"` on seeded day 60 (`?date=2026-03-01`), `"insufficient_baseline"` for recovery & ACWR on seeded day 1 (`?date=2026-01-01`), `"missing_data"`/`"insufficient_baseline"` (and `0.0` strain) on an empty DB, exact worked-example values on a hand-seeded DB, today's date when `?date` is omitted, and HTTP `422` on malformed `?date`.
8. **AC-8 (CI workflow):** `.github/workflows/ci.yml` triggers on `push` and `pull_request` to `main`, installs Python 3.13 via `uv`, and runs `uv sync --locked` and `uv run pytest`.
9. **AC-9 (Test suite green & scope hygiene):** `uv run pytest` passes with zero failures/errors, and none of the listed Non-goals exist in the codebase.
