# Slice 06 — Coach Feed, Structured Memory & Budget Guard

**Product:** Fitbit Air (personal WHOOP + Google Health replacement for Joseph Do, single user `user_profile.id = 1`, timezone `America/Chicago`)
**Stack:** Python 3.13, FastAPI, stdlib `sqlite3` (no ORM), official `anthropic` Python SDK (`claude-haiku-5-5`), `uv`, `pytest`; SwiftUI iOS 17+, XcodeGen, `XCTest`
**Source of truth:** [`docs/ARCHITECTURE.md`](../ARCHITECTURE.md) §3–§7 (Slice 6; §7 items 6, 7, 8)

## 1. Goal & non-goals

### Goal
Deliver the Fitbit Air AI coach backend and iOS Coach tab with persistent structured memory (goals, active plan, injuries/constraints, coach notes), pull-only in-app feed generation (`GET /feed`, `POST /coach/ask`, `POST /coach/brief`) backed by **Claude Haiku 5.5** (`claude-haiku-5-5`), a code-enforced budget guard (SQLite usage ledger, `$5.00/month` hard cap in `America/Chicago` with a deduplicated `"coach paused: budget reached"` feed card, `20 calls/day` ceiling, `< 100K` token prompt guard, `max_tokens` output cap), a zero-network `fake` client mode for local demos and CI, and an iOS two-tab shell (`Today` | `Coach`) tested with `pytest` and `XCTest` without live network calls.

### Non-goals
Explicitly out of scope for Slice 6:
- **Slice 8 rubric evals:** Batch API eval runners, rubric graders, `GET /evals`, or CI eval jobs (the usage ledger includes a `source` column so Slice 8 can later log eval spend cleanly, nothing more)
- **Slice 4 Google Health import / OAuth** or any new wearable metric types
- **Slice 3 Tailscale / local server ops:** launch agents, bearer auth, profile settings UI, or "last synced ..." timestamps
- **Push notifications / SMS** or background refresh (feed is strictly pull-only; generation runs on demand while the computer is awake)
- **Live Anthropic API calls in `pytest` or CI**
- **Multi-user tenancy** (strictly `user_profile.id = 1`)
- **Changing seed defaults, existing scoring formulas (`scoring.py`), or the `GET /today` contract**
- **Memory-management HTTP CRUD endpoints or an iOS memory editor UI** (memory table CRUD lives in the SQLite repository module; the coach reads memory into prompts and writes plan updates / coach notes)

## 2. Layout of new and changed files

Designed for **parallel-safety** with Slices 3 and 4 (branching concurrently from `origin/main`): schema changes are strictly additive in a new migration file, coach logic/routes/models live in new modules, and edits to shared files are localized to a few lines.

```text
docs/specs/slice-06-coach-feed.md          # This spec

# Shared backend files (minimal localized edits only)
pyproject.toml                             # Add "anthropic" to [project].dependencies
uv.lock                                    # Refreshed via `uv lock`
src/fitbit_air/db.py                       # 1 import + 1 call `apply_migrations(conn)` inside `init_db` (DO NOT rewrite/move `DDL`)
src/fitbit_air/api.py                      # 1 import + 1 line `app.include_router(coach_router)` (DO NOT alter `GET /today`)

# New backend modules
src/fitbit_air/migrations/
  __init__.py                              # Tiny idempotent SQL migration runner (`apply_migrations`)
  006_coach_feed.sql                       # Additive `CREATE TABLE/INDEX IF NOT EXISTS` DDL for Slice 6
src/fitbit_air/coach_models.py             # Frozen dataclasses + Pydantic request/response schemas for feed, memory, usage, coach API
src/fitbit_air/coach_db.py                 # Repository functions for memory tables, `coach_feed`, and `api_usage_ledger`
src/fitbit_air/coach_budget.py             # Verified Haiku 5.5 cost math, America/Chicago time helpers, token estimator, budget guards
src/fitbit_air/coach_client.py             # Anthropic SDK wrapper, injectable client protocol, `FakeAnthropicClient`, env resolution
src/fitbit_air/coach_service.py            # Prompt assembly (30-60d metrics + memory), structured response parsing, brief & ask orchestration
src/fitbit_air/coach_api.py                # FastAPI `APIRouter` exposing `GET /feed`, `POST /coach/ask`, `POST /coach/brief`

# New backend tests (existing test_*.py files remain unchanged and passing)
tests/test_coach_db.py                     # Migration idempotency, upgrade of Slice 1 DB, memory CRUD & 14-day note window
tests/test_coach_budget.py                 # Cost formula, $5 cap + dedupe, Chicago month boundary, 20/day cap, <100K prompt guard
tests/test_coach_api.py                    # /feed, /coach/brief, /coach/ask with mocked client, fake mode, missing API key

# Shared iOS file (minimal localized edit only; DO NOT edit TodayView.swift, Models.swift, Today*.swift, SettingsSheet.swift, or project.yml)
ios/FitbitAir/FitbitAirApp.swift           # Replace `TodayView()` with 2-tab `TabView` (Today | Coach); preserve `isRunningUnitTests` guard

# New iOS sources (auto-included by XcodeGen folder source `FitbitAir`)
ios/FitbitAir/CoachModels.swift            # Codable mirror of /feed and /coach/ask JSON with explicit CodingKeys
ios/FitbitAir/CoachClient.swift            # `CoachEndpoint`, `CoachClientError`, `CoachService` protocol, `URLSessionCoachClient`
ios/FitbitAir/CoachViewModel.swift         # @MainActor ObservableObject driving feed refresh + ask submission + cancellation safety
ios/FitbitAir/CoachView.swift              # Coach tab UI: ask box, pull-to-refresh feed, distinct insight/plan_change/qa/budget_paused cards

# New iOS tests & fixtures (auto-included by XcodeGen folder source `FitbitAirTests`)
ios/FitbitAirTests/Fixtures/
  feed_sample.json                         # Real GET /feed payload containing insight, plan_change, qa, and budget_paused cards
  coach_ask_sample.json                    # Real POST /coach/ask 200 OK payload
ios/FitbitAirTests/CoachModelTests.swift   # Fixture decoding, CodingKeys, unknown card type fallback, error body decoding
ios/FitbitAirTests/CoachViewModelTests.swift  # Mock CoachService tests (zero HTTP): refresh, ask->refresh, budget-paused refresh, URL normalization
```

**Unchanged files (do not edit):** `src/fitbit_air/scoring.py`, `src/fitbit_air/seed.py`, `src/fitbit_air/models.py`, `ios/project.yml`, `ios/FitbitAir/TodayView.swift`, `ios/FitbitAir/TodayViewModel.swift`, `ios/FitbitAir/TodayClient.swift`, `ios/FitbitAir/Models.swift`, `ios/FitbitAir/SettingsSheet.swift`, `.github/workflows/ci.yml`, `.github/workflows/ios.yml`, and all existing tests.

## 3. Data model (additive DDL & migration runner)

### Migration runner (`src/fitbit_air/migrations/__init__.py`)
- `apply_migrations(conn: sqlite3.Connection) -> list[str]`:
  1. Executes `CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY, applied_at TEXT NOT NULL);`.
  2. Lists all `*.sql` files in `Path(__file__).resolve().parent` sorted lexicographically by filename.
  3. For each file whose filename is not yet present in `schema_migrations`, executes its UTF-8 contents with `conn.executescript(sql)` and inserts `(filename, utc_now_iso)` via `INSERT OR IGNORE INTO schema_migrations`.
  4. Returns the list of newly applied migration filenames.
- `src/fitbit_air/db.py::init_db(conn)` keeps its existing `DDL` string untouched and simply calls `apply_migrations(conn)` immediately after `conn.executescript(DDL)` (before `conn.commit()`). Existing Slice 1 databases automatically acquire the new tables the next time `get_connection` or `init_db` runs, with all existing rows intact and `init_db` remaining idempotent.

### Timestamp & date conventions
- All `created_at` and `updated_at` timestamps are UTC ISO-8601 strings formatted `YYYY-MM-DDTHH:MM:SSZ` (fixed width, zero fractional seconds) so SQLite lexicographical ordering matches chronological order across DST transitions and Swift's default `ISO8601DateFormatter` parses them without extra options.
- `chicago_date` (`YYYY-MM-DD`) and `chicago_month` (`YYYY-MM`) are derived in Python via `dt.astimezone(ZoneInfo("America/Chicago"))` at write time.
- All rows in `coach_goals`, `coach_plans`, `coach_constraints`, `coach_notes`, `coach_feed`, and `api_usage_ledger` are **retained indefinitely** (status transitions supersede/resolve/archive rows rather than deleting history).

### Additive DDL (`src/fitbit_air/migrations/006_coach_feed.sql`)

```sql
CREATE TABLE IF NOT EXISTS coach_goals (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL DEFAULT 1 CHECK (user_id = 1) REFERENCES user_profile(id),
    title       TEXT    NOT NULL CHECK (length(trim(title)) > 0),
    detail      TEXT    NOT NULL DEFAULT '',
    target_date TEXT    NULL     CHECK (target_date IS NULL OR length(target_date) = 10),
    status      TEXT    NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'completed', 'archived')),
    created_at  TEXT    NOT NULL,
    updated_at  TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS coach_plans (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL DEFAULT 1 CHECK (user_id = 1) REFERENCES user_profile(id),
    title       TEXT    NOT NULL CHECK (length(trim(title)) > 0),
    summary     TEXT    NOT NULL CHECK (length(trim(summary)) > 0),
    status      TEXT    NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'superseded', 'completed')),
    created_at  TEXT    NOT NULL,
    updated_at  TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS coach_constraints (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL DEFAULT 1 CHECK (user_id = 1) REFERENCES user_profile(id),
    kind        TEXT    NOT NULL DEFAULT 'constraint' CHECK (kind IN ('injury', 'constraint')),
    description TEXT    NOT NULL CHECK (length(trim(description)) > 0),
    status      TEXT    NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'resolved')),
    created_at  TEXT    NOT NULL,
    updated_at  TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS coach_feed (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER NOT NULL DEFAULT 1 CHECK (user_id = 1) REFERENCES user_profile(id),
    card_type     TEXT    NOT NULL CHECK (card_type IN ('insight', 'plan_change', 'qa', 'budget_paused')),
    title         TEXT    NOT NULL CHECK (length(trim(title)) > 0),
    body          TEXT    NOT NULL CHECK (length(trim(body)) > 0),
    question      TEXT    NULL,
    target_date   TEXT    NULL CHECK (target_date IS NULL OR length(target_date) = 10),
    chicago_month TEXT    NULL CHECK (chicago_month IS NULL OR length(chicago_month) = 7),
    created_at    TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS coach_notes (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id        INTEGER NOT NULL DEFAULT 1 CHECK (user_id = 1) REFERENCES user_profile(id),
    note_date      TEXT    NOT NULL CHECK (length(note_date) = 10),
    content        TEXT    NOT NULL CHECK (length(trim(content)) > 0),
    source_card_id INTEGER NULL REFERENCES coach_feed(id),
    created_at     TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS api_usage_ledger (
    id                          INTEGER PRIMARY KEY AUTOINCREMENT,
    source                      TEXT    NOT NULL DEFAULT 'coach' CHECK (source IN ('coach', 'eval')),
    operation                   TEXT    NOT NULL,
    model                       TEXT    NOT NULL,
    input_tokens                INTEGER NOT NULL CHECK (input_tokens >= 0),
    output_tokens               INTEGER NOT NULL CHECK (output_tokens >= 0),
    cache_creation_input_tokens INTEGER NOT NULL DEFAULT 0 CHECK (cache_creation_input_tokens >= 0),
    cache_read_input_tokens     INTEGER NOT NULL DEFAULT 0 CHECK (cache_read_input_tokens >= 0),
    thinking_tokens             INTEGER NOT NULL DEFAULT 0 CHECK (thinking_tokens >= 0),
    cost_usd                    REAL    NOT NULL CHECK (cost_usd >= 0.0),
    chicago_date                TEXT    NOT NULL CHECK (length(chicago_date) = 10),
    chicago_month               TEXT    NOT NULL CHECK (length(chicago_month) = 7),
    created_at                  TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_coach_feed_created ON coach_feed (created_at DESC, id DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_coach_feed_budget_paused_month
    ON coach_feed (chicago_month)
    WHERE card_type = 'budget_paused';
CREATE INDEX IF NOT EXISTS idx_coach_notes_date ON coach_notes (note_date);
CREATE INDEX IF NOT EXISTS idx_api_usage_chicago_month ON api_usage_ledger (chicago_month);
CREATE INDEX IF NOT EXISTS idx_api_usage_source_date ON api_usage_ledger (source, chicago_date);
```

### Repository operations (`src/fitbit_air/coach_db.py`)
- **Goals:** `create_goal(conn, title, detail="", target_date=None, now=None)`, `list_goals(conn, active_only=True)`, `update_goal_status(conn, goal_id, status, now=None)`.
- **Plans:** `set_active_plan(conn, title, summary, now=None)` (marks any existing `'active'` row `'superseded'` and inserts the new `'active'` row in one transaction), `get_active_plan(conn)`, `list_plans(conn)`.
- **Constraints / injuries:** `create_constraint(conn, description, kind="constraint", now=None)`, `list_constraints(conn, active_only=True)`, `update_constraint_status(conn, constraint_id, status, now=None)`.
- **Coach notes:** `add_coach_note(conn, note_date, content, source_card_id=None, now=None)`, `list_recent_coach_notes(conn, target_date, days=14)` (inclusive `[target_date - (days - 1)d, target_date]`, i.e., `[D - 13d, D]` for `days=14`, ordered `note_date ASC, id ASC`), `list_all_coach_notes(conn)`.
- **Feed:** `insert_feed_card(conn, card_type, title, body, question=None, target_date=None, chicago_month=None, now=None)`, `ensure_budget_paused_card(conn, chicago_month, target_date, body, now=None)` (returns existing `budget_paused` card for `chicago_month` if one already exists; otherwise inserts one with `title = "coach paused: budget reached"` and returns it), `list_feed_cards(conn, limit=50)` (ordered `created_at DESC, id DESC`).
- **Usage ledger:** `record_usage(conn, source, operation, model, input_tokens, output_tokens, cost_usd, cache_creation_input_tokens=0, cache_read_input_tokens=0, thinking_tokens=0, now=None)`, `get_month_spend_usd(conn, chicago_month)` (`SUM(cost_usd)` across all sources), `get_daily_coach_call_count(conn, chicago_date)` (`COUNT(*)` where `source = 'coach'`).

## 4. Budget rules and cost formula

### Verified Anthropic constants (`src/fitbit_air/coach_budget.py`)
Verified against official Anthropic docs (`https://platform.claude.com/docs/en/about-claude/pricing` and `https://platform.claude.com/docs/en/models/haiku-5-5/overview`):
- `MODEL_ID = "claude-haiku-5-5"`
- `INPUT_RATE_USD_PER_MTOK = 0.10` (prompts `<= 100,000` tokens; prompts `> 100,000` tokens jump 5x to `$0.50 / MTok` input and `$2.50 / MTok` output, so every prompt MUST stay `< 100,000` tokens)
- `OUTPUT_RATE_USD_PER_MTOK = 0.50`
- `MONTHLY_BUDGET_CAP_USD = 5.00`
- `DAILY_COACH_CALL_LIMIT = 20`
- `PROMPT_TOKEN_HARD_LIMIT = 100_000` (refuse if estimated tokens `>= 100_000`)
- `PROMPT_TOKEN_TARGET = 30_000`
- `MAX_OUTPUT_TOKENS = 4096`
- `CHICAGO_TZ = ZoneInfo("America/Chicago")`
- `BUDGET_PAUSED_PHRASE = "coach paused: budget reached"`

### Cost formula
Computed strictly from API response `usage` using the verified `<= 100K` rates only (never invent separate cache or thinking prices, and include cache/thinking tokens if present on `usage` so cost is never under-counted):

```python
billable_input_tokens = input_tokens + cache_creation_input_tokens + cache_read_input_tokens
billable_output_tokens = output_tokens + thinking_tokens
cost_usd = (
    billable_input_tokens * INPUT_RATE_USD_PER_MTOK
    + billable_output_tokens * OUTPUT_RATE_USD_PER_MTOK
) / 1_000_000.0
```

- Missing or `None` optional attributes on `response.usage` (`cache_creation_input_tokens`, `cache_read_input_tokens`, `thinking_tokens`) default to `0`.
- Store unrounded IEEE-754 `float` in `api_usage_ledger.cost_usd` so `SUM(cost_usd)` has no rounding drift.
- **Worked examples (pinned by tests):**
  - `input=20_000, output=4_000` -> `$0.004`
  - `input=1_000_000, output=1_000_000` -> `$0.60`
  - `input=10_000, cache_creation=5_000, cache_read=5_000, output=2_000, thinking=1_000` -> `billable_in=20_000 ($0.002) + billable_out=3_000 ($0.0015) = $0.0035`

### Conservative prompt token estimator
Zero-network, deterministic estimator used prior to every call:
```python
def estimate_prompt_tokens(system_prompt: str, user_prompt: str) -> int:
    total_bytes = len(system_prompt.encode("utf-8")) + len(user_prompt.encode("utf-8"))
    return 256 + math.ceil(total_bytes / 3)
```
Dividing UTF-8 bytes by `3` (more conservative than typical ~4 chars/token) plus 256 framing tokens guarantees we stay safely below Anthropic's 100,000-token pricing cliff without needing a network token-count call.

### Pre-call enforcement order (enforced before ANY live or fake client call)
Given current aware UTC timestamp `now` converted to `now_chi = now.astimezone(CHICAGO_TZ)`, `month_key = now_chi.strftime("%Y-%m")`, and `day_key = now_chi.strftime("%Y-%m-%d")`:

1. **Monthly cap check (`>= $5.00`):** Query `month_spend = get_month_spend_usd(conn, month_key)` (across all `source` values). If `month_spend >= 5.00`, **stop without calling the client**, call `ensure_budget_paused_card(...)`, and raise `MonthlyBudgetReachedError(card=...)`.
2. **Daily 20-call ceiling:** Query `daily_calls = get_daily_coach_call_count(conn, day_key)` (`source = 'coach'` only). If `daily_calls >= 20`, **stop without calling the client** and raise `DailyLimitReachedError` (**do NOT insert a `budget_paused` card**).
3. **Prompt size hard guard (`< 100,000` tokens):** Compute `est_tokens = estimate_prompt_tokens(system_prompt, user_prompt)`. If `est_tokens >= 100_000`, **stop without calling the client** and raise `PromptTooLargeError` (no ledger row, no `budget_paused` card).
4. **Projected monthly cap check:** Compute worst-case call cost `max_call_cost = compute_cost_usd(est_tokens, MAX_OUTPUT_TOKENS)`. If `month_spend + max_call_cost > 5.00`, **stop without calling the client**, call `ensure_budget_paused_card(...)`, and raise `MonthlyBudgetReachedError(card=...)`.

**Paused-card deduplication rule:** `ensure_budget_paused_card` queries `coach_feed WHERE card_type = 'budget_paused' AND chicago_month = ?`. If a row exists, it returns that existing row without inserting a new one (backed by unique partial index `idx_coach_feed_budget_paused_month`). If none exists, it inserts one row with:
- `card_type = "budget_paused"`
- `title = "coach paused: budget reached"` (exact phrase)
- `body = f"Monthly coach budget cap ($5.00 USD for {month_key}, America/Chicago) reached (${month_spend:.2f} spent). coach paused: budget reached — resumes on the 1st of next month (America/Chicago)."`
- `chicago_month = month_key`, `target_date = day_key`

**Month reset:** Strictly calendar month in `America/Chicago` (`YYYY-MM`), NOT UTC. Example: `2026-03-31T23:30:00-05:00` (`2026-04-01T04:30:00Z`) belongs to `2026-03`; `2026-04-01T00:05:00-05:00` (`2026-04-01T05:05:00Z`) belongs to `2026-04` and starts with `$0.00` spent.

## 5. Coach behavior

### Model & output limits
- Always invoke `client.messages.create(model="claude-haiku-5-5", max_tokens=4096, system=system_prompt, messages=[{"role": "user", "content": user_prompt}])`.
- Extract response text by joining `block.text` across content blocks where `getattr(block, "type", None) == "text"`.

### Prompt assembly (`src/fitbit_air/coach_service.py`)
Target date `D` defaults to `now.astimezone(CHICAGO_TZ).date()` (overridable via optional request `date`). Every coach prompt stays well under the `30,000`-token soft target and includes:
1. **System prompt:** Role (personal recovery/training coach for Joseph Do), grounding rules (cite actual scores and data gaps honestly, never invent missing metrics, respect active injuries/constraints), and required JSON output schema.
2. **User profile:** `name`, `max_hr_bpm`, `default_rhr_bpm`, `default_sleep_need_min` from `user_profile (id = 1)`.
3. **Today's scores for `D`:** Assembled via existing `fitbit_air.api.build_today(conn, D)` (which calls existing pure functions in `scoring.py` over `daily_sleep`, `daily_rhr`, `daily_hrv`, `workouts`).
4. **Rolling 30–60 day metric window:** Default `60` days (`[D - 59d, D]`, compact per-day rows of date, sleep score & hours asleep, RHR, HRV, strain/TRIMP, and workout sport/duration/avg HR computed with existing `scoring.score_sleep` / `scoring.score_strain` plus 7-day and 30-day summary averages). If assembled prompt tokens exceed `PROMPT_TOKEN_TARGET` (`30,000`), automatically shrink the metric window to `30` days (`[D - 29d, D]`) and trim long note bodies before running the `< 100,000` hard guard.
5. **Structured persistent memory:**
   - Active goals (`coach_goals`, `status = 'active'`)
   - Active plan (`coach_plans`, `status = 'active'`, if any)
   - Active injuries / constraints (`coach_constraints`, `status = 'active'`)
   - Last 14 days of coach notes (`coach_notes` for `[D - 13d, D]`, inclusive)
6. **Task section:** Either a morning brief / daily insight instruction (`POST /coach/brief`) or Joseph's question (`POST /coach/ask`).

### Structured response parsing & card types
The system prompt requests a JSON object (parser strips optional markdown code fences and falls back cleanly to plain text if output is non-JSON):

```json
{
  "card_type": "insight",
  "title": "Short card title",
  "body": "Concise, actionable coaching response.",
  "coach_note": "Optional 1-sentence note to retain for 14 days, or null",
  "plan_update": {
    "title": "Optional updated plan title",
    "summary": "Optional updated plan summary"
  }
}
```

- **Card types (`coach_feed.card_type`):**
  - `insight`: daily morning brief / physiological insight.
  - `plan_change`: training plan adjustment (also updates `coach_plans` via `set_active_plan` whenever `plan_update` has non-empty `title` and `summary`).
  - `qa`: Q&A answer card storing the user's trimmed question in `question` and the coach's answer in `body`.
  - `budget_paused`: generated only by the monthly `$5.00` guard (never by Claude).
- **Brief flow (`POST /coach/brief`):** Writes 1 card to `coach_feed` (`"plan_change"` if `plan_update` is non-null or `card_type == "plan_change"`, else `"insight"`). Updates `coach_plans` if `plan_update` is present; writes `coach_notes` (`note_date = D`) if `coach_note` is non-empty.
- **Ask flow (`POST /coach/ask`):** Writes 1 `"qa"` card to `coach_feed` (with `question` and answer `body`). If `plan_update` is non-null, updates `coach_plans` AND writes a companion `"plan_change"` card to `coach_feed`. Writes `coach_notes` (`note_date = D`) if `coach_note` is non-empty.
- **Plain-text fallback:** If Claude's text is not valid JSON, store the trimmed text as `body` with default `title` (`f"Morning Brief — {D.isoformat()}"` for brief; `"Coach Answer"` for ask), `coach_note = None`, `plan_update = None`.

## 6. API contracts

All routes live in `src/fitbit_air/coach_api.py` (`router = APIRouter()`) mounted onto `app` in `src/fitbit_air/api.py`, resolving `FITBIT_AIR_DB` per request via existing `api.get_db_path`.

### `GET /feed`
Lists feed cards newest first (`ORDER BY created_at DESC, id DESC`) plus current budget status.
- **Query params:** `limit` (optional `int`, default `50`, `1 <= limit <= 200`; invalid -> `422`).
- **`200 OK` response:**
```json
{
  "cards": [
    {
      "id": 2,
      "card_type": "plan_change",
      "title": "Shift today to Zone 2",
      "body": "HRV dipped below baseline; swap intervals for 35 min easy aerobic work.",
      "question": null,
      "target_date": "2026-03-01",
      "created_at": "2026-03-01T13:15:00Z"
    },
    {
      "id": 1,
      "card_type": "insight",
      "title": "Morning Brief — 2026-03-01",
      "body": "Recovery is green (80) and ACWR is 1.18 (sweet spot). Ready for planned work.",
      "question": null,
      "target_date": "2026-03-01",
      "created_at": "2026-03-01T13:00:00Z"
    }
  ],
  "budget": {
    "chicago_month": "2026-03",
    "month_spend_usd": 0.004,
    "monthly_cap_usd": 5.0,
    "chicago_date": "2026-03-01",
    "daily_calls_used": 2,
    "daily_call_limit": 20,
    "paused": false
  }
}
```
(`budget.paused` is `true` iff `month_spend_usd >= 5.0` or a `budget_paused` card already exists for `chicago_month`.)

### `POST /coach/ask`
Answers a user question, stores the Q&A card in `coach_feed` (so `GET /feed` includes it), records usage in `api_usage_ledger`, and returns the answer and stored card.
- **Request JSON:**
```json
{
  "question": "Should I run intervals today?",
  "date": "2026-03-01"
}
```
  - `question`: required string; trimmed length `1..4000` (empty/whitespace or `> 4000` -> `422`).
  - `date`: optional `YYYY-MM-DD` string (defaults to current `America/Chicago` date; malformed -> `422`).
- **`200 OK` response:**
```json
{
  "question": "Should I run intervals today?",
  "answer": "Recovery is green (80) and ACWR is 1.18 (sweet spot), so intervals fit today.",
  "card": {
    "id": 3,
    "card_type": "qa",
    "title": "Intervals today",
    "body": "Recovery is green (80) and ACWR is 1.18 (sweet spot), so intervals fit today.",
    "question": "Should I run intervals today?",
    "target_date": "2026-03-01",
    "created_at": "2026-03-01T14:00:00Z"
  },
  "plan_change_card": null,
  "usage": {
    "model": "claude-haiku-5-5",
    "input_tokens": 2500,
    "output_tokens": 450,
    "cost_usd": 0.000475
  }
}
```

### `POST /coach/brief`
Generates a morning brief / insight (or plan-change) card on demand while the computer is awake, stores it in `coach_feed`, and records usage in `api_usage_ledger`.
- **Request JSON (body optional; `{}` or omitted body accepted):**
```json
{
  "date": "2026-03-01"
}
```
  - `date`: optional `YYYY-MM-DD` string (defaults to current `America/Chicago` date; malformed -> `422`).
- **`200 OK` response:**
```json
{
  "card": {
    "id": 1,
    "card_type": "insight",
    "title": "Morning Brief — 2026-03-01",
    "body": "Recovery is green (80) with HRV above baseline and ACWR at 1.18.",
    "question": null,
    "target_date": "2026-03-01",
    "created_at": "2026-03-01T13:00:00Z"
  },
  "usage": {
    "model": "claude-haiku-5-5",
    "input_tokens": 2500,
    "output_tokens": 450,
    "cost_usd": 0.000475
  }
}
```

### Shared error status codes (`POST /coach/ask` and `POST /coach/brief`)
| Status | `code` | Trigger & side effects |
|---|---|---|
| `422` | *(FastAPI validation)* | Blank/overlong `question` or malformed `date` |
| `429` | `"monthly_budget_reached"` | Chicago month spend `>= $5.00` or projected spend `> $5.00`. No client call. Ensures single `budget_paused` card for current Chicago month and returns `{"detail": "coach paused: budget reached", "code": "monthly_budget_reached", "card": { ... }}` |
| `429` | `"daily_limit_reached"` | `>= 20` coach calls today (`America/Chicago`). No client call. **No** `budget_paused` card inserted. Returns `{"detail": "...", "code": "daily_limit_reached"}` |
| `400` | `"prompt_too_large"` | Estimated prompt `>= 100,000` tokens. No client call, no ledger row, no card. Returns `{"detail": "...", "code": "prompt_too_large"}` |
| `503` | `"missing_api_key"` | Live mode with `ANTHROPIC_API_KEY` unset/empty. No crash. Returns `{"detail": "...", "code": "missing_api_key"}` |
| `503` | `"upstream_error"` | Anthropic SDK / network error in live mode (caught cleanly; no unhandled 500 traceback) |

## 7. Fake client & environment variables

| Env var | Default | Behavior |
|---|---|---|
| `FITBIT_AIR_DB` | `fitbit_air.db` | Existing SQLite DB path (resolved per request) |
| `ANTHROPIC_API_KEY` | *(unset)* | Required **only** in live mode (`FITBIT_AIR_COACH_CLIENT=live` or unset). Never committed; `.env` and `.env.*` are gitignored |
| `FITBIT_AIR_COACH_CLIENT` | `live` | `live` uses `anthropic.Anthropic(api_key=...)`; `fake` uses `FakeAnthropicClient` with zero network calls and no API key required; any other non-empty value fails clearly with HTTP `503` |

### `FakeAnthropicClient` contract (`src/fitbit_air/coach_client.py`)
- Implements the same `messages.create(model=..., max_tokens=..., system=..., messages=...)` interface as `anthropic.Anthropic`.
- Always passes through the exact same budget, daily-limit, prompt-size, ledger, and feed code paths as live mode.
- Returns deterministic canned JSON and deterministic usage (`input_tokens=2500`, `output_tokens=450`, cost `$0.000475`):
  - For **brief** calls: deterministic `"insight"` card referencing the target date, plus a short `coach_note`.
  - For **ask** calls: deterministic answer referencing the user's question; if the question contains `"plan"` (case-insensitive), also includes a deterministic `plan_update` so local `curl` demos can exercise `insight`, `qa`, AND `plan_change` cards with zero live Anthropic calls.
- Local demo flow with zero live calls:
  ```bash
  FITBIT_AIR_DB=/tmp/demo.db FITBIT_AIR_COACH_CLIENT=fake uv run uvicorn fitbit_air.api:app --port 8000
  curl -X POST http://localhost:8000/coach/brief
  curl -X POST http://localhost:8000/coach/ask -H 'Content-Type: application/json' -d '{"question":"Adjust my plan for a sore knee"}'
  curl http://localhost:8000/feed
  ```

## 8. iOS UI behavior

### Root navigation (`ios/FitbitAir/FitbitAirApp.swift`)
- Keep the existing `isRunningUnitTests` guard unchanged so XCTest never triggers live network calls.
- Replace the root `TodayView()` with a two-tab `TabView`:
  1. `TodayView()` — `.tabItem { Label("Today", systemImage: "heart.text.square") }`
  2. `CoachView()` — `.tabItem { Label("Coach", systemImage: "sparkles") }`
- Do **not** rewrite `TodayView.swift`. Both tabs read the same `@AppStorage("backendBaseURL")` (default `"http://localhost:8000"`).

### Coach tab (`ios/FitbitAir/CoachView.swift` & `CoachViewModel.swift`)
- Wrapped in a `NavigationStack` titled `"Coach"` with a toolbar gear button presenting the existing `SettingsSheet` (reused unchanged).
- **Pull-only feed:** `ScrollView` with `.refreshable { await viewModel.refresh(baseURL: backendBaseURL) }` and initial `.task` load when `state == .idle`. No push notifications. Existing `.loaded` cards stay visible during pull-to-refresh; `CancellationError` / `URLError.cancelled` never clobbers loaded data.
- **Ask box:** Compact form/row at top of the Coach view with `TextField("Ask your coach…", text: $viewModel.questionText)` and a **Send** button (disabled while trimmed text is empty or `isSubmittingQuestion == true`; shows `ProgressView` while submitting). Submitting calls `POST /coach/ask`, clears the input on success, and immediately refreshes `GET /feed`. On HTTP `429` with `code == "monthly_budget_reached"`, displays the concise error message AND still refreshes `GET /feed` so the newly created paused card appears immediately.
- **Empty & error states:** Empty feed shows a neutral empty-state hint; load errors show reason, attempted URL, **Retry**, and **Open Settings** (mirroring `TodayView`).
- **Visually distinct card styling:**
  - **Insight (`.insight`):** Blue/accent icon (`lightbulb.fill`), `"Insight"` capsule badge, neutral card background, `title`, `body`, date/timestamp footer.
  - **Plan Change (`.planChange`):** Teal/indigo-tinted card background with subtle accent stroke, `calendar.badge.clock` icon, `"Plan Change"` capsule badge, `title`, `body`, date/timestamp footer.
  - **Q&A (`.qa`):** Purple/secondary-accented icon (`bubble.left.and.bubble.right.fill`), `"Q&A"` capsule badge, distinct quoted prompt line for `card.question`, answer `body`, date/timestamp footer.
  - **Budget Paused (`.budgetPaused`):** Warning orange/red-tinted card background with warning stroke, `exclamationmark.triangle.fill` icon, `"Budget Paused"` capsule badge, displays `card.title` (containing exact phrase `"coach paused: budget reached"`) and `card.body`.
  - **Unknown (`.unknown(raw)`):** Forward-compatible neutral fallback card using `raw` as badge label.

### Swift Codable & client contract (`CoachModels.swift`, `CoachClient.swift`)
- Explicit `CodingKeys` on all snake_case fields (`card_type`, `target_date`, `created_at`, `chicago_month`, `month_spend_usd`, `monthly_cap_usd`, `chicago_date`, `daily_calls_used`, `daily_call_limit`, `plan_change_card`, `input_tokens`, `output_tokens`, `cost_usd`) so default `JSONDecoder()` always works.
- `CoachEndpoint` mirrors `TodayEndpoint` URL normalization (trims whitespace, requires `http`/`https` with non-empty host, drops query/fragment, strips trailing slashes, preserves subpaths, appends `/feed` or `/coach/ask`).
- `CoachService` protocol (`fetchFeed(from:)`, `askCoach(at:question:)`) injected into `CoachViewModel` so XCTest never touches `URLSession`.

## 9. Testing plan

### Backend (`uv run pytest`, zero network calls)
1. **`tests/test_coach_db.py`:**
   - `init_db` runs `006_coach_feed.sql` idempotently; upgrading a pre-existing Slice 1 DB adds all 6 new tables/indexes without losing existing rows.
   - Goals, plans (`set_active_plan` supersedes prior active plan without deleting), constraints/injuries CRUD, and single-user `CHECK (user_id = 1)` enforcement.
   - Coach notes persist indefinitely while `list_recent_coach_notes(conn, D, days=14)` returns strictly `[D - 13d, D]`.
   - `list_feed_cards` returns cards newest first (`created_at DESC, id DESC`).
2. **`tests/test_coach_budget.py`:**
   - Exact cost math at `$0.10 / MTok` input and `$0.50 / MTok` output, including `cache_creation_input_tokens`, `cache_read_input_tokens`, and `thinking_tokens`.
   - Monthly `$5.00` cap: when ledger is already `>= $5.00` for the current Chicago month, mock client is NOT called, HTTP `429` (`code == "monthly_budget_reached"`) is returned, a `budget_paused` card containing exact `"coach paused: budget reached"` appears in `GET /feed`, and a second blocked attempt does NOT insert a duplicate paused card.
   - Chicago month boundary: `$5.00` spent at `2026-03-31T23:30:00-05:00` (`2026-04-01T04:30:00Z`) still blocks at `2026-03-31T23:45:00-05:00` (`2026-04-01T04:45:00Z`, already April in UTC!) and allows calls at `2026-04-01T00:05:00-05:00`.
   - Daily 20-call cap: 20 `source='coach'` rows in current Chicago day block the 21st call with HTTP `429` (`code == "daily_limit_reached"`), no client call, and no `budget_paused` card; prior-day calls and `source='eval'` rows do not trigger the daily coach limit (while `source='eval'` rows DO count toward the `$5.00` monthly cap).
   - Prompt-too-large guard: prompt estimating `>= 100,000` tokens returns HTTP `400` (`code == "prompt_too_large"`), never calls the mock client, and inserts no ledger/feed row.
3. **`tests/test_coach_api.py`:**
   - `POST /coach/brief` and `POST /coach/ask` with an injected mock client (zero network): assert mock received `model="claude-haiku-5-5"` and `max_tokens=4096`; assert prompt contains today's scores, rolling metric window, active goals/plan/constraints, and recent (<=14d) coach notes while excluding >14d notes; verify cards stored and returned via `GET /feed`, `plan_update` updates `coach_plans` and writes a `plan_change` card, and blank questions return HTTP `422`.
   - Missing `ANTHROPIC_API_KEY` in live mode returns HTTP `503` (`code == "missing_api_key"`) without crashing.
   - `FITBIT_AIR_COACH_CLIENT=fake` works end-to-end without `ANTHROPIC_API_KEY`, writes feed cards and fake usage ledger rows.
4. **Regression:** All existing `tests/test_scoring.py`, `tests/test_db.py`, `tests/test_seed.py`, and `tests/test_api.py` (`GET /today`) pass unchanged.

### iOS (`FitbitAirTests` via `xcodebuild test`, zero network calls)
1. **`CoachModelTests.swift`:** Decodes committed `feed_sample.json` and `coach_ask_sample.json` via default `JSONDecoder()`; asserts all `CodingKeys` snake_case fields, all 4 `FeedCardType` cases including `"coach paused: budget reached"`, `.unknown(...)` forward compatibility, optional nulls, and `CoachErrorBody` decoding.
2. **`CoachViewModelTests.swift`:** Injects mock `CoachService` (stub + suspending doubles matching `TodayViewModelTests`): tests `CoachEndpoint` URL building (`/feed`, `/coach/ask`, trailing slashes, invalid URLs), `idle -> loading -> loaded`, pull-to-refresh preserving loaded feed, cancellation safety, `submitQuestion` -> clear input -> refresh feed, blank-question no-op, and `429 monthly_budget_reached` error triggering feed refresh.
3. **Regression:** Existing `TodayModelTests` and `TodayViewModelTests` pass unchanged.

## 10. Acceptance checklist

1. **AC-1 (Dependencies & secrets hygiene):** `anthropic` is added to `pyproject.toml`, `uv.lock` is refreshed, `uv sync --locked` passes under Python 3.13, and zero API keys or `.env` files are committed.
2. **AC-2 (Additive migration & memory persistence):** `src/fitbit_air/migrations/006_coach_feed.sql` and `apply_migrations(conn)` idempotently create `coach_goals`, `coach_plans`, `coach_constraints`, `coach_notes`, `coach_feed`, and `api_usage_ledger` via `db.init_db` without rewriting `db.DDL`; pre-existing Slice 1 DBs upgrade with data intact; repository CRUD keeps all rows indefinitely and queries active goals/plan/constraints plus strictly `[D - 13d, D]` (14 days) of coach notes.
3. **AC-3 (Coach agent & Anthropic SDK call):** Coach assembles today's scores and a rolling 30–60 day metric window from existing tables (`daily_sleep`, `daily_rhr`, `daily_hrv`, `workouts`, `user_profile`) via existing `scoring.py` functions plus structured memory, and calls `messages.create` with `model="claude-haiku-5-5"` and `max_tokens=4096`.
4. **AC-4 (Feed, Q&A & brief HTTP API):** `GET /feed` lists cards newest first (`id`, `card_type`, `title`, `body`, `question`, `target_date`, `created_at`) plus `budget` summary; `POST /coach/brief` generates and persists an `insight` or `plan_change` card; `POST /coach/ask` persists and returns a `qa` card (plus `plan_change` card / plan update when emitted) and rejects empty/blank questions with HTTP `422`.
5. **AC-5 (Usage ledger & verified cost formula):** Every successful coach call records tokens and `cost_usd` in `api_usage_ledger` using verified `<= 100K` rates (`$0.10 / MTok` input, `$0.50 / MTok` output), including cache and thinking tokens when present so spend is never under-counted.
6. **AC-6 (Monthly $5 cap & deduplicated paused card):** When `America/Chicago` month-to-date spend is `>= $5.00` (or projected spend `> $5.00`), no Anthropic client call occurs, HTTP `429` (`code == "monthly_budget_reached"`) is returned, a `budget_paused` card containing the exact phrase `"coach paused: budget reached"` is inserted, and repeated blocked calls in the same Chicago month do not insert duplicate paused cards.
7. **AC-7 (Chicago calendar-month reset):** Spend from a prior `America/Chicago` month (tested across the UTC/Chicago midnight boundary) does not count toward or block the new Chicago month.
8. **AC-8 (Daily 20-call cap & <100K prompt guard):** After 20 `source='coach'` calls on the current `America/Chicago` day, the 21st call is blocked before the client with HTTP `429` (`code == "daily_limit_reached"`) and inserts no `budget_paused` card; any prompt estimating `>= 100,000` tokens is blocked before the client with HTTP `400` (`code == "prompt_too_large"`).
9. **AC-9 (Fake mode & missing API key):** `FITBIT_AIR_COACH_CLIENT=fake` runs `/coach/brief`, `/coach/ask`, and `/feed` end-to-end with deterministic output, fake ledger tokens, and zero network calls without `ANTHROPIC_API_KEY`; live mode with missing/empty `ANTHROPIC_API_KEY` returns HTTP `503` (`code == "missing_api_key"`) without crashing.
10. **AC-10 (iOS Coach tab & card UX):** `FitbitAirApp.swift` presents a two-tab `TabView` (`Today` | `Coach`) without modifying `TodayView.swift`; `CoachView` supports pull-to-refresh (no push notifications), an ask box that posts to `/coach/ask` and refreshes `/feed`, and visually distinct `insight`, `plan_change`, `qa`, and `budget_paused` cards with the paused card showing `"coach paused: budget reached"`.
11. **AC-11 (Automated test suites green, zero live calls):** `uv run pytest` passes all new coach DB/budget/API tests (mocked client, zero network) and all existing `GET /today`, scoring, seed, and DB tests unchanged; `xcodebuild test` passes `CoachModelTests`, `CoachViewModelTests` (mocked `CoachService`, zero HTTP), and all existing `Today*` tests.
12. **AC-12 (Parallel-safety & scope hygiene):** Shared edits are restricted to `pyproject.toml`, `uv.lock`, `db.py` (`init_db` migration hook), `api.py` (router include), and `FitbitAirApp.swift` (`TabView`); `scoring.py` and `GET /today` are untouched; none of the listed Non-goals exist in the branch.
