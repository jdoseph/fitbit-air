# Slice 07 — Journal & Behavior Impact

**Product:** Fitbit Air (personal WHOOP + Google Health replacement for Joseph Do)
**Stack:** Python 3.13, FastAPI, SQLite (stdlib `sqlite3`, no ORM), `pytest`, `uv`, SwiftUI iOS 17+ (`FitbitAir`), XcodeGen (`ios/project.yml`), XCTest
**Source of Truth:** `docs/ARCHITECTURE.md` §4 ("Journal / behaviors & impact"), §5 (Slice 7), §6, §7

## Goal

Add a local daily habit journal and statistical impact correlation engine so Joseph can check off a fixed catalog of daily behaviors (alcohol, late caffeine, late meal, etc.) for any `America/Chicago` calendar day via API or iPhone app, and see which habits are associated with higher or lower Recovery and Sleep scores once at least 5 `"yes"` days and 5 `"no"` days have been logged for that habit and score. Keep all edits to shared files minimal and additive so Slice 7 merges cleanly alongside parallel PRs (#3 and #4).

## Non-goals

Explicitly out of scope for Slice 7 (and still missing after this MVP):
- **User-created custom tags**, tag editing/deletion UI, or **160+ WHOOP behaviors** (fixed 10-habit catalog only; custom tags remain future work)
- **Free-form diary notes, journal text entries, or photos**
- **Nutrition, macros, calories, water intake, weight, or body fat logging** (Slice 11)
- **Claude AI coach, coach feed cards, coach memory, or budget ledger** (Slice 6 / PR #3 — never write journal rows into `coach_*` tables)
- **Google Health OAuth or data import** (Slice 4 / PR #4)
- **Sleep stages, vitals alerts, or Readiness UI** (Slice 5)
- **p-values, regressions, confidence intervals, ML models, or causal claims** (means and counts only; copy must express association, never causation)
- **Push notifications, SMS, HealthKit, ECG, or paid Apple Developer capabilities**
- **Modifying `GET /today` response schema or scoring formulas in `scoring.py`**

## Parallel PR conflicts & minimal-edit guardrails

Repeat this conflict summary in the Slice 7 PR description so reviewers and rebases handle shared files cleanly:

| Open PR | Branch | Shared files touched by that PR | Slice 7 mitigation |
| --- | --- | --- | --- |
| **PR #4** | `feature/slice-04-google-health-import` | `api.py`, `db.py`, `migrations/__init__.py`, `models.py`, `pyproject.toml`, `tests/test_seed.py` | Slice 7 leaves `db.py`, `migrations/__init__.py`, `models.py`, `pyproject.toml`, and `tests/test_seed.py` **untouched**; adds only 2 lines (`include_router`) at the bottom of `api.py`; uses unique table names (`journal_tags`, `journal_entries`) that never collide with PR #4 (`sleep_stages`, `daily_spo2`, `daily_respiratory_rate`, `daily_skin_temp`, `daily_activity`, `hr_samples`, `google_health_sync_state`, `workouts.external_id`). |
| **PR #3** | `feature/slice-06-coach-feed` | `006_coach_feed.sql`, `api.py` (`include_router`), `db.py`, `pyproject.toml`, `ios/FitbitAir/FitbitAirApp.swift` (`TabView`: Today \| Coach) | Slice 7 uses migration `007_journal.sql` (no collision with `006_coach_feed.sql` or `coach_*` / `api_usage_ledger`). In `FitbitAirApp.swift`, Slice 7 introduces `TabView { TodayView | JournalView }` without pre-implementing Coach; **rebase note:** once PR #3 merges, keep all three tabs in `FitbitAirApp.swift` (`Today | Coach | Journal` or `Today | Journal | Coach`). |

## Layout

Prefer new files; keep shared-file diffs tiny and strictly localized.

```text
docs/specs/slice-07-journal.md               # This spec
README.md                                    # Localized edit: add "## Journal (Slice 7)" section
src/fitbit_air/
  migrations/
    007_journal.sql                          # New: journal_tags, journal_entries, index, 10 built-in tags
  journal_models.py                          # New: dataclasses + Pydantic schemas for Journal API
  journal_db.py                              # New: catalog, check-in queries/upserts, deterministic seed helper
  journal_impact.py                          # New: pure statistical impact engine + DB-backed evaluator
  journal_api.py                             # New: FastAPI APIRouter for /journal* routes
  api.py                                     # Localized edit ONLY (2 lines at bottom): mount journal_router
  seed.py                                    # Localized edit ONLY (~3 lines): call seed_journal(..., commit=False)
tests/
  test_migrations.py                         # Localized edit ONLY (1 line): allow >1 migration in pre-slice3 test
  test_journal_impact.py                     # New: 5/5 gate, pinned math, DB integration, ordering
  test_journal_api.py                        # New: 401 auth, 200/400/422 validation, partial upsert, TZ today
  test_journal_migration_and_seed.py         # New: 007_journal idempotence, constraints, seed impact pins
ios/
  FitbitAir/
    FitbitAirApp.swift                       # Localized edit ONLY: TabView(Today | Journal)
    JournalModels.swift                      # New: Codable/Sendable models (explicit CodingKeys & null encode)
    JournalClient.swift                      # New: JournalEndpoint, JournalFetching, URLSessionJournalClient
    JournalViewModel.swift                   # New: @MainActor ObservableObject + ISO date stepper + impact formatter
    JournalView.swift                        # New: Journal tab (Check-in with day paging + Impact list)
  FitbitAirTests/
    Fixtures/
      journal_day.json                       # New: real GET /journal payload fixture
      journal_impact.json                    # New: real GET /journal/impact payload fixture
    JournalModelTests.swift                  # New: fixture decode, explicit null encode, date stepper, copy rules
    JournalViewModelTests.swift              # New: mock JournalFetching state transitions, toggle/rollback, cancel
```

**Explicitly untouched files:** `src/fitbit_air/db.py`, `src/fitbit_air/scoring.py`, `src/fitbit_air/models.py`, `src/fitbit_air/migrations/__init__.py`, `pyproject.toml`, `ios/project.yml` (XcodeGen auto-includes all files under `FitbitAir/` and `FitbitAirTests/`), `ios/FitbitAir/Models.swift`, `ios/FitbitAir/TodayClient.swift`, `ios/FitbitAir/TodayView.swift`, `ios/FitbitAir/TodayViewModel.swift`, `ios/FitbitAir/SettingsSheet.swift`, `tests/test_seed.py`, `.github/workflows/{ci,ios}.yml`.

## Data model & migration

### Migration (`src/fitbit_air/migrations/007_journal.sql`)

Applied automatically in sorted filename order by the existing runner `src/fitbit_air/migrations/__init__.py` (`apply_migrations`, invoked from `db.init_db`). Uses ONLY `CREATE TABLE IF NOT EXISTS`, `CREATE INDEX IF NOT EXISTS`, and `INSERT OR IGNORE INTO` so repeated execution is completely idempotent.

```sql
-- Slice 7: daily habit journal catalog & check-in entries (additive, idempotent).
CREATE TABLE IF NOT EXISTS journal_tags (
    id           INTEGER PRIMARY KEY,
    slug         TEXT    NOT NULL UNIQUE CHECK (length(slug) > 0),
    display_name TEXT    NOT NULL CHECK (length(display_name) > 0),
    sort_order   INTEGER NOT NULL UNIQUE,
    active       INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);

CREATE TABLE IF NOT EXISTS journal_entries (
    date       TEXT    NOT NULL CHECK (length(date) = 10),
    tag_id     INTEGER NOT NULL REFERENCES journal_tags (id) ON DELETE RESTRICT,
    value      INTEGER NOT NULL CHECK (value IN (0, 1)),
    logged_at  TEXT    NOT NULL,
    PRIMARY KEY (date, tag_id)
);

CREATE INDEX IF NOT EXISTS idx_journal_entries_tag_date
    ON journal_entries (tag_id, date);

INSERT OR IGNORE INTO journal_tags (id, slug, display_name, sort_order, active) VALUES
    (1,  'alcohol',             'Alcohol',               10,  1),
    (2,  'late_caffeine',       'Late Caffeine',         20,  1),
    (3,  'late_meal',           'Late Meal',             30,  1),
    (4,  'screens_before_bed',  'Screens Before Bed',    40,  1),
    (5,  'magnesium',           'Magnesium',             50,  1),
    (6,  'melatonin',           'Melatonin',             60,  1),
    (7,  'reading_before_bed',  'Reading Before Bed',    70,  1),
    (8,  'stretching_mobility', 'Stretching / Mobility', 80,  1),
    (9,  'high_stress_day',     'High Stress Day',       90,  1),
    (10, 'travel',              'Travel',                100, 1);
```

### Fixed built-in tag catalog (10 habits)

Seeding the 10 built-in tags via `INSERT OR IGNORE` inside `007_journal.sql` guarantees `GET /journal/tags` and `GET /journal` work immediately on a fresh production database even before `fitbit-air-seed` is run. `journal_db.py` mirrors this exact tuple as `DEFAULT_JOURNAL_TAGS` and exposes `ensure_default_tags(conn, *, commit=True)` (also idempotent `INSERT OR IGNORE`) for `seed.py` and tests.

| `id` | `slug` | `display_name` | `sort_order` | `active` |
| ---: | --- | --- | ---: | ---: |
| 1 | `alcohol` | Alcohol | 10 | 1 |
| 2 | `late_caffeine` | Late Caffeine | 20 | 1 |
| 3 | `late_meal` | Late Meal | 30 | 1 |
| 4 | `screens_before_bed` | Screens Before Bed | 40 | 1 |
| 5 | `magnesium` | Magnesium | 50 | 1 |
| 6 | `melatonin` | Melatonin | 60 | 1 |
| 7 | `reading_before_bed` | Reading Before Bed | 70 | 1 |
| 8 | `stretching_mobility` | Stretching / Mobility | 80 | 1 |
| 9 | `high_stress_day` | High Stress Day | 90 | 1 |
| 10 | `travel` | Travel | 100 | 1 |

### Tri-state answer semantics: Yes vs. No vs. Skipped / Not logged

- **Yes (`journal_entries.value = 1`, JSON `true`):** Joseph explicitly logged that the behavior occurred for `date`. Counted in the `"yes"` group.
- **No (`journal_entries.value = 0`, JSON `false`):** Joseph explicitly logged that the behavior did **not** occur for `date`. Counted in the `"no"` group.
- **Not logged / Skipped (no row in `journal_entries` for `(date, tag_id)`, JSON `null`):** Joseph did not answer that tag for `date` (or explicitly cleared an earlier answer by sending `value: null`). **Excluded from both `"yes"` and `"no"` groups** — never treated as `"no"`, because omitting a check-in is not evidence the behavior did not happen.
- **Dates & timestamps:** `journal_entries.date` is an `America/Chicago` calendar day (`YYYY-MM-DD`). `journal_entries.logged_at` is a whole-second UTC ISO-8601 string (`YYYY-MM-DDTHH:MM:SSZ` via `timeutil.format_utc_iso`).
- **ACWR isolation:** Do **not** add `journal_entries` to `db.DATA_TABLES` — logging a journal entry must never alter `db.get_earliest_data_date(conn)` or ACWR onboarding windows.

### Repository (`src/fitbit_air/journal_db.py`)

Pure SQLite repository helpers (using stdlib `sqlite3`, matching `db.py` conventions with `commit: bool = True`):
- `DEFAULT_JOURNAL_TAGS`: tuple of the 10 `(id, slug, display_name, sort_order, active)` catalog definitions above.
- `ensure_default_tags(conn, *, commit: bool = True) -> None`: runs `INSERT OR IGNORE` for all 10 `DEFAULT_JOURNAL_TAGS`.
- `list_tags(conn, *, active_only: bool = True) -> list[JournalTag]`: returns tags ordered by `sort_order ASC, id ASC`.
- `get_tags_by_slug(conn, *, active_only: bool = True) -> dict[str, JournalTag]`: slug -> `JournalTag` lookup used by `PUT /journal`.
- `get_day_entries(conn, day: DateLike) -> dict[int, JournalEntryRecord]`: `tag_id -> JournalEntryRecord(date, tag_id, value, logged_at)` for `day`.
- `list_all_active_entries(conn) -> list[tuple[int, str, int]]`: returns `(tag_id, date, value)` across all rows joined to `journal_tags WHERE active = 1`, ordered by `date ASC, tag_id ASC`.
- `apply_day_updates(conn, day: DateLike, updates: Sequence[tuple[int, bool | None]], logged_at: str, *, commit: bool = True) -> None`: inside a single transaction, upserts `(day, tag_id, 1 if val else 0, logged_at)` when `val is not None` (`ON CONFLICT (date, tag_id) DO UPDATE SET value = excluded.value, logged_at = excluded.logged_at`) and deletes `WHERE date = ? AND tag_id = ?` when `val is None`.
- `seed_journal(conn, *, start_date: date, days: int, commit: bool = False) -> int`: clears `journal_entries`, calls `ensure_default_tags(conn, commit=False)`, computes daily Sleep/Recovery scores on `conn`, writes the deterministic check-in rows specified in [Sample data](#sample-data), and returns the number of inserted rows.

## Statistical impact engine (`src/fitbit_air/journal_impact.py`)

### Rules & constants

- **`MIN_GROUP_DAYS = 5`** (hard gate from `docs/ARCHITECTURE.md` §4): a metric delta is reported **only** when `yes_days >= 5` **AND** `no_days >= 5` among days where that score is available (`status == "ok"`). If either side has `< 5` days, return `status = "insufficient_data"`, `delta = None`, `yes_mean = None`, `no_mean = None` — **never** report `0.0` for under-threshold tags.
- **Independent per-metric gating:** Recovery and Sleep are gated and computed independently for each tag (e.g., early onboarding days have `sleep.status == "ok"` while `recovery.status == "insufficient_baseline"`, so a tag may have enough days for Sleep before it has enough days for Recovery).
- **Same-date alignment:** Journal entries for `date = D` are paired with `D`'s Sleep and Recovery scores (`compute_sleep(conn, D)` and `compute_recovery(conn, D, sleep.value)`), matching morning check-in semantics (Joseph logs habits for the cycle/morning whose Recovery and Sleep he woke up to; no `D + 1` shift).
- **Window:** **All available journal history** (`window = "all"`, unbounded; single-user history is small and `ARCHITECTURE.md` §7 item 8 retains raw SQLite rows indefinitely). Days with no entry for a tag are ignored.
- **Formula & rounding:**
  - `raw_yes_mean = statistics.fmean(yes_scores)`
  - `raw_no_mean = statistics.fmean(no_scores)`
  - `raw_delta = raw_yes_mean - raw_no_mean`
  - Apply Python `round(..., 1)` **only at final output** (matching Slice 1 `scoring.py`):
    - `delta = round(raw_delta, 1)` with `-0.0` normalized to `0.0` (`0.0 if delta == 0.0 else delta`)
    - `yes_mean = round(raw_yes_mean, 1)`
    - `no_mean = round(raw_no_mean, 1)`
- **No regressions, p-values, or causal claims:** Means and counts only. Copy across backend `detail` strings and iOS UI MUST use non-causal phrasing (`"associated with"`, `"on days you logged <Tag>"`, `"correlation, not causation"`) and MUST NOT use causal verbs (`"causes"`, `"improves"`, `"hurts"`, `"reduces"`, `"boosts"`, `"leads to"`).

### Pure core function

`compute_metric_impact(yes_scores: Sequence[float], no_scores: Sequence[float], min_days: int = MIN_GROUP_DAYS) -> MetricImpactResult` performs zero I/O and uses stdlib `statistics.fmean` only:

- Returns frozen dataclass `MetricImpactResult(status: Literal["ok", "insufficient_data"], delta: float | None, yes_mean: float | None, no_mean: float | None, yes_days: int, no_days: int, detail: str | None)`.
- When `len(yes_scores) < min_days or len(no_scores) < min_days`:
  - `status = "insufficient_data"`, `delta = None`, `yes_mean = None`, `no_mean = None`, `yes_days = len(yes_scores)`, `no_days = len(no_scores)`,
  - `detail = f"Need at least {min_days} yes and {min_days} no days with a score (have {len(yes_scores)} yes, {len(no_scores)} no)."`
- Otherwise: `status = "ok"`, rounded `delta`, `yes_mean`, `no_mean`, `yes_days`, `no_days`, `detail = None`.

### Worked examples (pinned by `tests/test_journal_impact.py`)

| Case | `yes_scores` | `no_scores` | Intermediate | Expected `(status, delta, yes_mean, no_mean, yes_days, no_days)` |
| --- | --- | --- | --- | --- |
| Exact 5/5 negative | `[45, 50, 48, 52, 55]` | `[68, 72, 70, 74, 76]` | `50.0 - 72.0 = -22.0` | `("ok", -22.0, 50.0, 72.0, 5, 5)` |
| 6/7 positive fractional | `[90, 92, 95, 91, 94, 93]` | `[80, 82, 85, 81, 84, 83, 86]` | `92.5 - 83.0 = +9.5` | `("ok", 9.5, 92.5, 83.0, 6, 7)` |
| Non-terminating rounding | `[80, 80, 80, 80, 80, 81]` | `[80, 80, 80, 80, 80, 77]` | `80.1667 - 79.5 = 0.6667` | `("ok", 0.7, 80.2, 79.5, 6, 6)` |
| Equal means (zero delta) | `[70, 70, 70, 70, 70]` | `[70, 70, 70, 70, 70]` | `70.0 - 70.0 = 0.0` | `("ok", 0.0, 70.0, 70.0, 5, 5)` |
| Gate boundary 4/5 | `[50, 52, 48, 55]` | `[70, 72, 74, 68, 76]` | `yes=4 < 5` | `("insufficient_data", None, None, None, 4, 5)` |
| Gate boundary 5/4 | `[50, 52, 48, 55, 51]` | `[70, 72, 74, 68]` | `no=4 < 5` | `("insufficient_data", None, None, None, 5, 4)` |
| Empty 0/0 | `[]` | `[]` | `0 < 5` | `("insufficient_data", None, None, None, 0, 0)` |

### DB-backed algorithm (`compute_journal_impacts(conn)`)

1. Load active tags via `journal_db.list_tags(conn, active_only=True)` (ordered by `sort_order ASC, id ASC`).
2. Load all active entries via `journal_db.list_all_active_entries(conn)`.
3. Collect the sorted unique `date` strings present in those entries.
4. For each unique date `d_str` (`d = date.fromisoformat(d_str)`), compute daily scores using the existing `api.compute_sleep(conn, d)` and `api.compute_recovery(conn, d, sleep_res.value)` (imported locally inside the function body or via shared DB+scoring helper identical to `api.py`, avoiding module-level circular imports):
   - Record `sleep_ok[d_str] = sleep_res.value` iff `sleep_res.status == "ok"` and `sleep_res.value is not None`.
   - Record `recovery_ok[d_str] = rec_res.value` iff `rec_res.status == "ok"` and `rec_res.value is not None`.
5. For each active tag, partition its `(date, value)` entries:
   - `rec_yes = [recovery_ok[d] for d, v in rows if v == 1 and d in recovery_ok]`
   - `rec_no  = [recovery_ok[d] for d, v in rows if v == 0 and d in recovery_ok]`
   - `slp_yes = [sleep_ok[d]    for d, v in rows if v == 1 and d in sleep_ok]`
   - `slp_no  = [sleep_ok[d]    for d, v in rows if v == 0 and d in sleep_ok]`
   - Evaluate `recovery = compute_metric_impact(rec_yes, rec_no)` and `sleep = compute_metric_impact(slp_yes, slp_no)`.
6. Sort output items deterministically:
   - Primary: tags with at least one `"ok"` metric (`0`) before tags where both metrics are `"insufficient_data"` (`1`).
   - Secondary (within `"ok"` group): descending `max(abs(d) for d in (recovery.delta, sleep.delta) if d is not None)`.
   - Tie-breaker: `sort_order ASC`, then `tag_id ASC`.

## HTTP API

All new endpoints live on `router = APIRouter(dependencies=[Depends(require_bearer_token)])` in `src/fitbit_air/journal_api.py`, mounted with two lines at the bottom of `src/fitbit_air/api.py`:

```python
from fitbit_air.journal_api import router as journal_router

app.include_router(journal_router)
```

**Auth & shared invariants:**
- Existing `BearerAuthMiddleware` + `require_bearer_token` protect every `/journal*` route fail-closed (missing, malformed, wrong, or unset `FITBIT_AIR_API_TOKEN` -> HTTP `401` with `WWW-Authenticate: Bearer`).
- `GET /health` and `HEAD /health` stay unauthenticated.
- `GET /today` is completely untouched.
- To avoid import-order cycles while still honoring `monkeypatch.setattr(api, "_now_utc", ...)` and `monkeypatch.setattr(api, "_today", ...)`, `journal_api.py` resolves `config.db_path()` directly per request and imports `fitbit_air.api` lazily inside its `_today()` / `_now_utc()` helpers (never at module top-level).

### Pydantic schemas (`src/fitbit_air/journal_models.py`)

```python
class JournalTagOut(BaseModel):
    id: int
    slug: str
    display_name: str
    sort_order: int
    active: bool

class JournalTagsResponse(BaseModel):
    tags: list[JournalTagOut]

class JournalEntryOut(BaseModel):
    tag_id: int
    tag_slug: str
    display_name: str
    sort_order: int
    value: bool | None          # true = yes, false = no, null = not logged / skipped
    logged_at: str | None       # UTC ISO-8601 (YYYY-MM-DDTHH:MM:SSZ) or null

class JournalDayResponse(BaseModel):
    date: str                   # YYYY-MM-DD (America/Chicago)
    entries: list[JournalEntryOut]

class JournalEntryUpsert(BaseModel):
    tag_slug: str
    value: StrictBool | None    # required field; must be JSON true, false, or null (rejects "yes"/1/2)

class JournalDayUpdate(BaseModel):
    date: str | None = None     # optional YYYY-MM-DD; defaults to today in America/Chicago
    entries: list[JournalEntryUpsert]

class MetricImpactOut(BaseModel):
    status: Literal["ok", "insufficient_data"]
    delta: float | None
    yes_mean: float | None
    no_mean: float | None
    yes_days: int
    no_days: int
    detail: str | None

class TagImpactOut(BaseModel):
    tag_id: int
    tag_slug: str
    display_name: str
    sort_order: int
    recovery: MetricImpactOut
    sleep: MetricImpactOut

class JournalImpactResponse(BaseModel):
    min_group_days: int         # 5
    window: str                 # "all"
    impacts: list[TagImpactOut]
```

### Routes

#### 1. `GET /journal/tags`
- Returns HTTP `200` with `JournalTagsResponse` containing all active catalog tags ordered by `sort_order ASC, id ASC`.

```json
{
  "tags": [
    {"id": 1, "slug": "alcohol", "display_name": "Alcohol", "sort_order": 10, "active": true},
    {"id": 2, "slug": "late_caffeine", "display_name": "Late Caffeine", "sort_order": 20, "active": true}
  ]
}
```

#### 2. `GET /journal`
- **Query param:** `date` (optional, `YYYY-MM-DD`). Defaults to today in `America/Chicago` (`api._today()`). Malformed or nonexistent calendar date returns HTTP `422` (same parser rules as `GET /today`).
- **Response:** HTTP `200` with `JournalDayResponse` — one entry per active tag in catalog order, merging saved rows from `journal_entries` (`value: null, logged_at: null` when unlogged).

```json
{
  "date": "2026-03-01",
  "entries": [
    {"tag_id": 1, "tag_slug": "alcohol", "display_name": "Alcohol", "sort_order": 10, "value": null, "logged_at": null},
    {"tag_id": 3, "tag_slug": "late_meal", "display_name": "Late Meal", "sort_order": 30, "value": false, "logged_at": "2026-03-01T14:00:00Z"},
    {"tag_id": 4, "tag_slug": "screens_before_bed", "display_name": "Screens Before Bed", "sort_order": 40, "value": true, "logged_at": "2026-03-01T14:00:00Z"}
  ]
}
```

#### 3. `PUT /journal`
- **Semantics (partial upsert + `null` clears):**
  - `date` omitted or `null` -> defaults to today in `America/Chicago`.
  - Omitted tags stay untouched in SQLite.
  - `value: true` -> upserts `1` with `logged_at = format_utc_iso(api._now_utc())`.
  - `value: false` -> upserts `0` with `logged_at = format_utc_iso(api._now_utc())`.
  - `value: null` -> deletes any row for `(date, tag_id)` (clears back to unlogged/skipped; no-op if absent).
  - Empty `entries: []` -> valid no-op returning current `JournalDayResponse`.
  - All `tag_slug` checks run **before** any DB write, and all writes run inside one transaction (atomic: a bad request never writes partial rows).
- **Response:** HTTP `200` with the full updated `JournalDayResponse` for that `date`.

#### 4. `GET /journal/impact`
- Evaluates `compute_journal_impacts(conn)` over all available history and returns HTTP `200` with `JournalImpactResponse`:

```json
{
  "min_group_days": 5,
  "window": "all",
  "impacts": [
    {
      "tag_id": 1,
      "tag_slug": "alcohol",
      "display_name": "Alcohol",
      "sort_order": 10,
      "recovery": {"status": "ok", "delta": -32.3, "yes_mean": 42.9, "no_mean": 75.2, "yes_days": 12, "no_days": 18, "detail": null},
      "sleep": {"status": "ok", "delta": -2.7, "yes_mean": 88.5, "no_mean": 91.2, "yes_days": 12, "no_days": 18, "detail": null}
    },
    {
      "tag_id": 3,
      "tag_slug": "late_meal",
      "display_name": "Late Meal",
      "sort_order": 30,
      "recovery": {"status": "insufficient_data", "delta": null, "yes_mean": null, "no_mean": null, "yes_days": 4, "no_days": 6, "detail": "Need at least 5 yes and 5 no days with a score (have 4 yes, 6 no)."},
      "sleep": {"status": "insufficient_data", "delta": null, "yes_mean": null, "no_mean": null, "yes_days": 4, "no_days": 6, "detail": "Need at least 5 yes and 5 no days with a score (have 4 yes, 6 no)."}
    }
  ]
}
```

### 4xx validation matrix

| Condition | Route(s) | Status | Detail / behavior |
| --- | --- | ---: | --- |
| Missing, malformed, wrong, or unset `FITBIT_AIR_API_TOKEN` | All `/journal*` | `401` | `WWW-Authenticate: Bearer` |
| Unknown, blank, or inactive (`active = 0`) `tag_slug` | `PUT /journal` | `400` | `"Unknown or inactive tag_slug: '<slug>'"`; zero rows written |
| Duplicate `tag_slug` in same `entries` array | `PUT /journal` | `400` | `"Duplicate tag_slug in entries: '<slug>'"`; zero rows written |
| Malformed or invalid calendar `date` (e.g. `2026-02-30`, `2026-3-1`, `bad`) | `GET /journal`, `PUT /journal` | `422` | Same regex/ISO validation as `GET /today` |
| Missing `entries`, missing `value`, malformed JSON, or non-bool `value` (`"yes"`, `2`) | `PUT /journal` | `422` | Standard FastAPI / Pydantic validation error |

## Sample data (`src/fitbit_air/seed.py` & `journal_db.py`)

Keep the `seed.py` edit localized (~3 lines): inside the existing `with closing(db.get_connection(db_path)) as conn, conn:` block, right **after** the existing `for offset in range(days):` loop, call:

```python
journal_db.seed_journal(conn, start_date=start_date, days=days, commit=False)
```

**Critical invariants (so every existing `tests/test_seed.py` test stays green):**
- Never draw from `seed.py`'s existing `rng` — every seeded row in `daily_sleep`, `daily_rhr`, `daily_hrv`, `workouts`, and `user_profile` stays bit-for-bit identical.
- Run inside the existing single transaction with `commit=False` (`test_seed_does_not_commit_per_row` requires `commits == 1`; `test_reseed_is_atomic_on_failure` requires full rollback on exception).
- Clear `journal_entries` before inserting (so re-seeding clears foreign rows and is idempotent); call `ensure_default_tags(conn, commit=False)` (never delete `journal_tags`).
- Use deterministic `logged_at = f"{day.isoformat()}T14:00:00Z"` (never wall-clock `now_utc()`) so two runs produce identical SQLite rows.

### Deterministic check-in assignment (`journal_db.seed_journal`)

Compute `sleep_scores` and `rec_scores` on the open `conn` for `all_days = [start_date + timedelta(days=o) for o in range(days)]` using the same `compute_sleep` / `compute_recovery` logic. Sort:
- `rec_sorted = sorted(rec_scores.items(), key=lambda kv: (kv[1], kv[0]))` (length `R`, ascending score then earliest date)
- `slp_sorted = sorted(sleep_scores.items(), key=lambda kv: (kv[1], kv[0]))` (length `S`, ascending score then earliest date)

Helper `_split_last(days_list, yes_target, no_target, *, yes_first)`: takes `w = days_list[-(yes_target + no_target):]`. If `yes_first`, first `min(yes_target, len(w))` days get `1`, remainder get `0`; else first `min(no_target, len(w))` days get `0`, remainder get `1`. Every day appears at most once per tag even when `days < 10`.

| Tag slug | Assignment rule (clamped cleanly for any `days >= 1`) | Pinned `seed=42, days=60` result (independent of `end_date`) |
| --- | --- | --- |
| `alcohol` | `y = min(12, R // 3)`, `n = min(18, R - y)`: bottom `y` of `rec_sorted` -> `yes`, top `n` -> `no` | Recovery `ok`: **`-32.3`** (`42.9` vs `75.2`, `12y/18n`); Sleep `ok`: **`-2.7`** (`88.5` vs `91.2`, `12y/18n`) |
| `late_caffeine` | `y = min(12, S // 3)`, `n = min(18, S - y)`: bottom `y` of `slp_sorted` -> `yes`, top `n` -> `no` | Sleep `ok`: **`-16.4`** (`79.8` vs `96.2`, `12y/18n`); Recovery `ok`: **`-4.3`** (`58.8` vs `63.1`, `10y/17n`) |
| `magnesium` | `k = min(10, S // 2)`: top `k` of `slp_sorted` -> `yes`, bottom `k` -> `no` | Sleep `ok`: **`+18.4`** (`97.7` vs `79.3`, `10y/10n`); Recovery `ok`: **`+9.6`** (`69.1` vs `59.6`, `9y/9n`) |
| `late_meal` | `_split_last(all_days, 4, 6, yes_first=True)` | Both `insufficient_data` (`4y/6n`, `delta=None`) — exercises 4/5+ gate |
| `screens_before_bed` | `_split_last(all_days, 6, 4, yes_first=False)` | Both `insufficient_data` (`6y/4n`, `delta=None`) — exercises 5+/4 gate |
| `reading_before_bed` | `_split_last(all_days, 3, 3, yes_first=False)` | Both `insufficient_data` (`3y/3n`, `delta=None`) |
| `stretching_mobility` | `_split_last(all_days, 2, 2, yes_first=True)` | Both `insufficient_data` (`2y/2n`, `delta=None`) |
| `melatonin`, `high_stress_day`, `travel` | No rows seeded | Both `insufficient_data` (`0y/0n`, `delta=None`) |

Total seeded `journal_entries` rows for default `days=60, seed=42`: **110**. On `end_date`, `screens_before_bed` and `reading_before_bed` are `true`, `late_meal` and `stretching_mobility` are `false`, and the remaining 6 tags are `null`, giving an immediate mixed check-in view on first launch.

## iOS app

All new Swift sources live under `ios/FitbitAir/` and `ios/FitbitAirTests/` (automatically discovered by `ios/project.yml` directory rules; no edits to `ios/project.yml`, no `.entitlements`, no HealthKit, no push, no SMS). Joseph will re-sideload the unsigned `FitbitAir.ipa` built by `.github/workflows/ios.yml` after merge.

### 1. Navigation (`ios/FitbitAir/FitbitAirApp.swift` — minimal edit)

Wrap `TodayView()` in a 2-tab `TabView` (keeping the `isRunningUnitTests` guard intact):

```swift
TabView {
    TodayView()
        .tabItem { Label("Today", systemImage: "heart.text.square") }
    JournalView()
        .tabItem { Label("Journal", systemImage: "checklist") }
}
```

Do **not** pre-implement the Coach tab from PR #3. After PR #3 merges, rebasing keeps all three tabs (`Today`, `Coach`, `Journal`).

### 2. Models (`ios/FitbitAir/JournalModels.swift`)

All models are `Equatable`, `Sendable`, with explicit `CodingKeys` so a default `JSONDecoder()` / `JSONEncoder()` always works:
- `JournalImpactStatus: Equatable, Sendable, Decodable`: cases `.ok`, `.insufficientData` (`"insufficient_data"`), `.unknown(String)` (forward-compatible).
- `JournalTag: Decodable, Equatable, Sendable, Identifiable` (`id`, `slug`, `displayName = "display_name"`, `sortOrder = "sort_order"`, `active`).
- `JournalTagsResponse: Decodable, Equatable, Sendable` (`tags: [JournalTag]`).
- `JournalEntry: Decodable, Equatable, Sendable, Identifiable` (`id: Int { tagId }`, `tagId = "tag_id"`, `tagSlug = "tag_slug"`, `displayName = "display_name"`, `sortOrder = "sort_order"`, `value: Bool?`, `loggedAt = "logged_at"`).
- `JournalDayResponse: Decodable, Equatable, Sendable` (`date: String`, `entries: [JournalEntry]`).
- `JournalEntryUpsertInput: Encodable, Equatable, Sendable` (`tagSlug: String`, `value: Bool?`):
  - **Custom `encode(to:)` REQUIRED:** call `try container.encode(tagSlug, forKey: .tagSlug)` and `try container.encode(value, forKey: .value)` (NOT `encodeIfPresent`), so `value == nil` emits explicit JSON `"value": null` to clear an entry rather than omitting the key and triggering HTTP `422`.
- `JournalDayUpdateRequest: Encodable, Equatable, Sendable` (`date: String?`, `entries: [JournalEntryUpsertInput]`).
- `MetricImpact: Decodable, Equatable, Sendable` (`status`, `delta`, `yesMean = "yes_mean"`, `noMean = "no_mean"`, `yesDays = "yes_days"`, `noDays = "no_days"`, `detail`).
- `TagImpact: Decodable, Equatable, Sendable, Identifiable` (`id: Int { tagId }`, `tagId = "tag_id"`, `tagSlug = "tag_slug"`, `displayName = "display_name"`, `sortOrder = "sort_order"`, `recovery`, `sleep`, plus computed `var hasReportedImpact: Bool { recovery.status == .ok || sleep.status == .ok }`).
- `JournalImpactResponse: Decodable, Equatable, Sendable` (`minGroupDays = "min_group_days"`, `window`, `impacts: [TagImpact]`).

### 3. Client & URLs (`ios/FitbitAir/JournalClient.swift`)

Reuse Slice 3's `TodayEndpoint.makeURL(baseURL:path:)`, `URLSessionTodayClient.makeRequest(url:method:token:body:)`, and `TodayClientError` without modifying `TodayClient.swift`:
- `enum JournalEndpoint`:
  - `tagsURL(baseURL:)` -> `/journal/tags`
  - `journalURL(baseURL:date:)` -> `/journal` (when `date` is `nil`/empty) or `/journal?date=YYYY-MM-DD`
  - `impactURL(baseURL:)` -> `/journal/impact`
- `protocol JournalFetching: Sendable`:
  - `func fetchDay(from url: URL, token: String) async throws -> JournalDayResponse`
  - `func saveDay(_ update: JournalDayUpdateRequest, to url: URL, token: String) async throws -> JournalDayResponse`
  - `func fetchImpact(from url: URL, token: String) async throws -> JournalImpactResponse`
- `struct URLSessionJournalClient: JournalFetching` with `session: URLSession = .shared`, `timeout: TimeInterval = 10`, attaching `Authorization: Bearer <token>`, mapping `401 -> .unauthorized`, non-2xx -> `.httpStatus`, decode errors -> `.decoding`.

### 4. View model, date stepper & formatting (`ios/FitbitAir/JournalViewModel.swift`)

Follow `TodayViewModel.swift` conventions (`@MainActor final class JournalViewModel: ObservableObject`, `@Published private(set) var ...`, injectable `JournalFetching`):
- **Pure `JournalDateStepper.shift(_ isoDate: String, byDays delta: Int) -> String?`:** parses/formats `YYYY-MM-DD` using a fixed Gregorian calendar in UTC (`TimeZone(secondsFromGMT: 0)`), immune to device timezone and DST transitions.
- **Pure `JournalImpactFormatter`:**
  - `signedDelta(_ value: Double) -> String`: formats `"+18.4"`, `"-32.3"`, `"0.0"` (`String(format: "%+.1f", value)` when `value != 0`, `"0.0"` when `0`).
  - Non-causal captions: e.g. `"Associated with -32.3 pts on days you logged Alcohol"` or `"-32.3 pts (42.9 vs 75.2 · 12y / 18n)"`, and for `.insufficientData`: `"Not enough data (4/5 yes, 6/5 no)"` — never `"0.0"` and never causal verbs.
- **State & behaviors:**
  - `dayState: LoadState<JournalDayResponse>` (`.idle`, `.loading`, `.loaded`, `.error(message, attemptedURL)`)
  - `impactState: LoadState<JournalImpactResponse>`
  - `todayDate: String?` (captured from initial unparameterized `GET /journal`, so `America/Chicago` today always comes from the server), `selectedDate: String?`, `canStepForward: Bool` (`selectedDate != nil && todayDate != nil && selectedDate! < todayDate!`)
  - `savingTagSlugs: Set<String>` and `saveError: String?`
  - `loadInitial(baseURL:token:)` fetches today's check-in (`GET /journal`, no `?date=`) and impacts (`GET /journal/impact`).
  - `stepDay(by delta: Int, baseURL:token:)` / `jumpToToday(baseURL:token:)` fetches `GET /journal?date=...` (disallowed past `todayDate`). Tracks a monotonic `dayRequestID` so an out-of-order response from a previous tap never overwrites a newer selected date.
  - `toggle(tagSlug:to tappedValue: Bool, baseURL:token:)`: if current entry's `value == tappedValue`, sends `nil` (clears to unlogged); otherwise sends `tappedValue`. Applies optimistic update locally, submits single-entry partial `PUT /journal`, replaces with server response on success and silently refreshes `impactState`; on non-cancellation error, reverts the optimistic entry and sets `saveError` without clobbering `.loaded` state.
  - **Cancellation safety:** `CancellationError` and `URLError.cancelled` (reusing `TodayViewModel.isCancellation`) never overwrite `.loaded` state and restore `.idle`/previous state if cancelled during initial load.

### 5. UI (`ios/FitbitAir/JournalView.swift`)

- `NavigationStack` titled `"Journal"`, reading `@AppStorage("backendBaseURL")` and `@AppStorage("backendAPIToken")`, with toolbar gear button presenting existing `SettingsSheet` (reloading Journal on save).
- Segmented control switching between **`Check-in`** and **`Impact`**:
  - **Check-in:** date bar (`<` Previous | `selectedDate` + `"Today"` badge or `"Today"` jump button | `>` Next disabled on today), optional inline `saveError` banner, list of the 10 habits with `Yes` and `No` pill buttons (tapping the active pill clears to `"Not logged"`), pull-to-refresh.
  - **Impact:** short non-causal header note (`"Compares days you logged Yes vs. No (at least 5 each). Shows association, not proof of causation."`), **"Reported Impacts"** cards (green for positive delta, red for negative delta, neutral for `0.0`, separate Recovery & Sleep rows with yes/no means and counts), and **"Not Enough Data Yet"** section showing progress (`yesDays/5 yes · noDays/5 no`) with no numeric delta. Pull-to-refresh.
  - Loading (`ProgressView`) and Error (message, attempted URL, **Retry**, **Open Settings**) states matching `TodayView`.

## Tests

### Python (`uv run pytest`, zero network)

1. **`tests/test_journal_impact.py`:**
   - Every worked-example row from the table above (`5/5` negative `-22.0`, `6/7` positive `+9.5`, non-terminating `0.7`, equal-mean `0.0` + `-0.0` check, `4/5`, `5/4`, `0/0`).
   - DB-backed tests: unlogged days ignored; days with `recovery.status != "ok"` (e.g. first 7 baseline days or missing HRV/RHR) excluded from Recovery while still counted for Sleep; hand-seeded DB exact end-to-end pin; deterministic sort order (reported by `max(abs(delta))` desc, then `insufficient_data` by `sort_order`); inactive tags excluded.
2. **`tests/test_journal_api.py`:**
   - All 4 `/journal*` routes return `401` (`WWW-Authenticate: Bearer`) with missing, malformed, wrong, or unset `FITBIT_AIR_API_TOKEN`, and `200` with valid token; `GET /health` remains public `200`.
   - `GET /journal/tags` returns all 10 active tags in `sort_order` on a fresh unseeded DB.
   - `GET /journal` defaults to `America/Chicago` today (verified with frozen UTC instant across CST/CDT midnight via `monkeypatch.setattr(api, "_now_utc", ...)`), supports `?date=YYYY-MM-DD`, returns `422` on malformed dates.
   - `PUT /journal`: partial upsert preserves omitted tags; flips `true <-> false` updating `logged_at`; `value: null` deletes the row; empty `entries: []` is a `200` no-op; `400` on unknown `tag_slug`, blank `tag_slug`, inactive tag, or duplicate `tag_slug` (verifying zero partial writes); `422` on malformed date or non-boolean `value` (`"yes"`, `2`).
   - `GET /journal/impact`: returns `min_group_days: 5`, `window: "all"`, pinned deltas on hand-seeded DB, and all `insufficient_data` with `delta: null` on empty DB.
   - `GET /today` response unchanged.
3. **`tests/test_journal_migration_and_seed.py`:**
   - `007_journal.sql` discovered by `migration_files()`, creates tables/index, seeds 10 tags, records `"007_journal"` in `schema_migrations`, idempotent across repeated `apply_migrations`/`init_db` preserving existing entries; enforces `CHECK` and `FOREIGN KEY` constraints.
   - `seed_database` writes 10 tags + 110 entries (`seed=42, days=60`), is deterministic across paths, idempotent on re-seed (clears foreign journal entries, identical `logged_at`), works for small `days` (`1, 3, 5, 10`), and produces exact pinned impacts (`alcohol` Recovery `-32.3`, `late_caffeine` Sleep `-16.4`, `magnesium` Sleep `+18.4`, and `insufficient_data` for `late_meal` 4/6, `screens_before_bed` 6/4, `reading_before_bed` 3/3, `stretching_mobility` 2/2, `melatonin`/`high_stress_day`/`travel` 0/0).
4. **`tests/test_migrations.py` (1-line localized fix):**
   - Update line 59 in `test_migrates_pre_slice3_database` from `assert apply_migrations(raw) == ["003_local_server"]` to assert `"003_local_server" in applied` and `applied == [p.stem for p in migration_files()]`, so all existing tests stay green alongside `007_journal.sql` and future migrations.

### iOS (`FitbitAirTests` — XCTest, zero network)

Note: `xcodebuild` cannot run on the Linux dev box; all Swift sources and tests MUST be complete, syntactically valid Swift 5 / iOS 17, and verified by `.github/workflows/ios.yml` on macOS CI.

1. **Fixtures (`ios/FitbitAirTests/Fixtures/`):**
   - `journal_day.json`: real `GET /journal` response with `true`, `false`, and `null` entries.
   - `journal_impact.json`: real `GET /journal/impact` response with reported positive/negative deltas and `insufficient_data` tags.
2. **`ios/FitbitAirTests/JournalModelTests.swift`:**
   - Decodes both fixtures with default `JSONDecoder()`.
   - Unknown future impact status decodes to `.unknown(raw)` without throwing.
   - `JournalDayUpdateRequest` encodes `value: nil` explicitly as JSON `"value": null` (key present, value `NSNull`), `true` as `true`, `false` as `false`.
   - `JournalDateStepper.shift` handles month-end, year-end, and leap-day transitions.
   - `JournalImpactFormatter` formats signed 1-decimal deltas, `"0.0"`, and non-causal `"Not enough data"` copy.
3. **`ios/FitbitAirTests/JournalViewModelTests.swift`:**
   - Uses mock `JournalFetching` stub + suspending double (zero network).
   - Verifies `idle -> loading -> loaded`, bearer token forwarding, `todayDate`/`selectedDate` capture, backward/forward paging (blocked past `todayDate`), toggle `nil -> true -> nil` partial `PUT /journal` + impact refresh, failed `PUT` rollback + `saveError`, pull-to-refresh preservation, `CancellationError` / `URLError.cancelled` safety, `401` message, invalid base URL rejection, and `JournalEndpoint` URL + `?date=` normalization.

## README additions

Add a concise, plain-English **`## Journal (Slice 7)`** section to `README.md` (note: `tests/test_seed.py::test_docs_and_banner_show_working_seed_command` forbids `--db fitbit_air.db` and `FITBIT_AIR_DB=fitbit_air.db` in `README.md` — always show bare `uv run fitbit-air-seed`):
1. **Seed sample journal data:** `uv run fitbit-air-seed` (populates 60 days ending today in `America/Chicago` plus sample habit check-ins so impacts appear right away).
2. **Try it with `curl`** (using `$TOKEN` from `~/.config/fitbit-air/env`):
   - `GET /journal/tags` — list the 10 built-in habits
   - `GET /journal` — view today's check-in (add `?date=YYYY-MM-DD` for a past day)
   - `PUT /journal` — log Yes (`true`), No (`false`), or clear (`null`) for one or more habits
   - `GET /journal/impact` — view Recovery and Sleep associations
3. **Use the Journal tab on iPhone:** Download and re-sideload the updated unsigned `FitbitAir.ipa` from GitHub Actions after merge, open the **Journal** tab, tap **Yes** or **No** for each habit (tap again to clear), use `<` / `>` to check or edit past days, and switch to **Impact** to see habits associated with higher or lower Recovery and Sleep once a habit has at least 5 Yes days and 5 No days.

## Acceptance checklist

1. **AC-1 (Additive migration & table hygiene):** `src/fitbit_air/migrations/007_journal.sql` uses only `CREATE TABLE/INDEX IF NOT EXISTS` and `INSERT OR IGNORE`; defines `journal_tags`, `journal_entries` (PK `(date, tag_id)`), and `idx_journal_entries_tag_date`; has zero table/column collision with PR #3 or PR #4; leaves `migrations/__init__.py` and `db.py` untouched; is idempotent across repeated `apply_migrations` / `init_db` calls.
2. **AC-2 (Fixed catalog & tri-state semantics):** Built-in 10-habit catalog (`alcohol` through `travel`, IDs 1–10, `sort_order` 10–100, `active = 1`) is present immediately after migration; `value = 1` (yes), `value = 0` (no), and absent row (not logged/skipped, excluded from both groups, never treated as no) are enforced; `date` is `America/Chicago` `YYYY-MM-DD` and `logged_at` is UTC ISO-8601 (`...Z`).
3. **AC-3 (Impact engine & 5/5 hard gate):** `src/fitbit_air/journal_impact.py` evaluates same-date entries over all available history using existing `compute_sleep` / `compute_recovery`; gates Recovery and Sleep independently at `>= 5` yes AND `>= 5` no days (`4/5` and `5/4` return `status = "insufficient_data"`, `delta = None`, never `0.0`); computes `delta = round(fmean(yes) - fmean(no), 1)` with `-0.0` normalized to `0.0`; all 7 worked examples pass in `tests/test_journal_impact.py`.
4. **AC-4 (Journal HTTP API & validation):** `GET /journal/tags`, `GET /journal` (defaulting to `America/Chicago` today), `PUT /journal` (partial upsert + `null` clears, atomic single transaction), and `GET /journal/impact` are mounted via `include_router` in `api.py`; `GET /today` and `GET /health` are unchanged; returns `400` on unknown/blank/inactive/duplicate `tag_slug` and `422` on malformed `date` or non-boolean `value`.
5. **AC-5 (Bearer auth fail-closed):** All 4 `/journal*` routes return HTTP `401` (`WWW-Authenticate: Bearer`) on missing, malformed, wrong, or unset `FITBIT_AIR_API_TOKEN`, and `200` with a valid bearer token; `GET /health` remains unauthenticated.
6. **AC-6 (Deterministic seed & existing data preservation):** `fitbit-air-seed` / `seed_database` writes the 10-tag catalog and deterministic journal check-ins inside the existing single transaction (`commits == 1`), keeping all existing `daily_sleep` / `daily_rhr` / `daily_hrv` / `workouts` rows unchanged; default `seed=42, days=60` produces pinned `alcohol` Recovery `-32.3`, `late_caffeine` Sleep `-16.4`, `magnesium` Sleep `+18.4`, and `insufficient_data` tags (`late_meal` 4/6, `screens_before_bed` 6/4, etc.); re-seeding is deterministic and idempotent.
7. **AC-7 (iOS Journal tab & Swift conventions):** `FitbitAirApp.swift` introduces `TabView { TodayView | JournalView }` (without pre-implementing Coach); new Swift files in `ios/FitbitAir/` use explicit `CodingKeys` (default `JSONDecoder`), custom `encode(to:)` emitting explicit JSON `null`, saved `@AppStorage` base URL + bearer token, `@MainActor ObservableObject` with cancellation safety, habit check-in + past-day paging + Impact list, and zero HealthKit/push/SMS/entitlements.
8. **AC-8 (iOS XCTest & fixtures, zero network):** `journal_day.json`, `journal_impact.json`, `JournalModelTests.swift`, and `JournalViewModelTests.swift` verify decoding, explicit `null` encoding, ISO date stepping, URL building, toggle/rollback, paging, cancellation safety, and `401` handling without network access; `.github/workflows/ios.yml` builds and passes XCTest and packages unsigned `FitbitAir.ipa`.
9. **AC-9 (Python test suite green):** `uv run pytest` passes with zero failures/errors across all new Slice 7 test modules (`test_journal_impact.py`, `test_journal_api.py`, `test_journal_migration_and_seed.py`), the 1-line `test_migrations.py` fix, and all existing Slice 1–3 tests.
10. **AC-10 (README & non-causal copy):** `README.md` adds a concise plain-English `## Journal (Slice 7)` section covering `uv run fitbit-air-seed` (never `--db fitbit_air.db`), authenticated `curl` examples, opening the Journal tab, reading impacts (5/5 rule), and re-sideloading `.ipa`; no causal language appears in backend or iOS copy.
11. **AC-11 (Parallel-PR safety & scope hygiene):** `db.py`, `scoring.py`, `models.py`, `migrations/__init__.py`, `pyproject.toml`, `ios/project.yml`, `TodayView.swift`, `TodayClient.swift`, `Models.swift`, and `tests/test_seed.py` are untouched; PR description notes the `FitbitAirApp.swift` `TabView` rebase with PR #3; zero secrets and zero Non-goals exist in the diff.
