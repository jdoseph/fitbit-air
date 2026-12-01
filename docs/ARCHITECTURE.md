# Fitbit Air — Architecture

Source of truth for **Fitbit Air**: current implementation, planned architecture, slice roadmap, hard constraints, and open decisions.

## 1. Goal

Fitbit Air is a personal WHOOP replacement built for **Joseph Do** (single user, personal use). It turns daily wearable physiology and workout data into clear Sleep, Strain, Recovery, and training-load (ACWR) scores on iPhone, backed by a Claude-powered coach agent that tracks training context and texts plan adjustments via SMS.

## 2. Features

| Feature | Status | Notes |
| --- | --- | --- |
| Scoring core + SQLite + `GET /today` | **Done** | Slice 1 (`main`). Python backend, pure scoring, deterministic seed CLI, tests, CI. |
| iPhone app shell (SwiftUI, sideloaded) | **In progress** | Slice 2 (PR open). Displays `GET /today`; unsigned `.ipa` built on macOS CI for weekly sideloading. |
| Backend hosting reachable from iPhone | **Planned** | Reachable FastAPI + persistent SQLite outside localhost, protected for single-user access. |
| Google Health API import | **Planned** | Scheduled sync pulling sleep, RHR, HRV, and workouts into SQLite. |
| Coach agent with memory (Claude API) + SMS | **Planned** | Reads SQLite/scores and persistent memory; sends training plan changes to Joseph by SMS. |
| Rubric evals for the coach | **Planned** | Automated rubric grading of coach accuracy, safety, and tone before prompt/model changes. |
| Strava import | **Parked** | Deferred; not built or relied upon unless explicitly unparked. |

### Current Implementation (Slice 1)

Package layout under `src/fitbit_air/` (detailed spec in [`docs/specs/slice-01-core.md`](specs/slice-01-core.md)):

- `db.py` — stdlib `sqlite3` (no ORM) schema and repository. Tables: single-row `user_profile` (`id = 1`, defaults for Joseph Do: `max_hr_bpm=190`, `default_rhr_bpm=55.0`, `default_sleep_need_min=480`), `daily_sleep`, `daily_rhr`, `daily_hrv`, and `workouts` (indexed on `date`).
- `models.py` — frozen record dataclasses (`UserProfile`, `SleepRecord`, `WorkoutRecord`, `SeedSummary`) and Pydantic response schemas (`TodayResponse`, `RecoveryOut`, `StrainOut`, `SleepOut`, `AcwrOut`).
- `scoring.py` — pure, deterministic, stdlib-only functions with zero I/O; never raises on missing/degenerate inputs (returns `value`, `status` in `ok` / `missing_data` / `insufficient_baseline` / `zero_chronic_load` / `invalid_data`, and `detail`):
  - **Sleep** (`score_sleep`, `0–100` int): 70% duration vs. need (scorer default `480`; `api.py` falls back to `user_profile.default_sleep_need_min` when `sleep_need_min` is `NULL`) + 30% efficiency.
  - **Strain** (`score_strain`, `0.0–21.0` float + `total_trimp`): log-mapped daily summed Banister TRIMP (`6 * ln(1 + TRIMP / 15)`).
  - **Recovery** (`score_recovery`, `0–100` int; zones `green >= 67`, `yellow 34–66`, `red <= 33`): 50% HRV z-score + 25% RHR z-score vs. prior 30-day baseline `[D-30d, D-1d]` (min 7 days, `pstdev` floors 5 ms / 2 bpm) + 25% sleep score.
  - **ACWR** (`score_acwr`; zones `undertraining < 0.80`, `sweet_spot 0.80–1.30`, `caution > 1.30–1.50`, `high_risk > 1.50`): coupled 7-day / 28-day rolling mean of daily raw TRIMP (requires 28 days history).
- `seed.py` — deterministic fixture generator and `fitbit-air-seed` CLI (default: 60 days ending `2026-03-01`, seed `42`, changing to end today once Slice 2 merges; `--db` defaults to `$FITBIT_AIR_DB`, else `fitbit_air.db`).
- `api.py` — FastAPI app (`fitbit_air.api:app`) exposing `GET /today` (optional `?date=YYYY-MM-DD`, defaults to server local `date.today()`, returns HTTP `200` with per-metric statuses or HTTP `422` on malformed date). Resolves SQLite path per request from env var `FITBIT_AIR_DB` (empty or unset defaults to `fitbit_air.db`).

## 3. Architecture Diagram

```mermaid
flowchart LR
    subgraph Sources["Data Sources"]
        gh["Google Health API (Planned)"]
        strava["Strava (Parked)"]
    end

    importer["Import Jobs (Planned)"]
    db[("SQLite via FITBIT_AIR_DB (Done)")]
    api["Backend: FastAPI + Scoring (Done, Hosting Planned)"]
    app["iPhone App: SwiftUI, Sideloaded (In progress)"]

    subgraph Coaching["Coach and Evals (Planned)"]
        coach["Coach Agent: Claude API + Memory (Planned)"]
        evals["Rubric Evals (Planned)"]
        sms["SMS Provider (Planned)"]
    end

    phone["Joseph's Phone (SMS)"]

    gh -.-> importer
    strava -.-> importer
    importer -.-> db
    app <-->|"GET /today"| api
    api <--> db
    db -.->|"reads SQLite and scores"| coach
    evals -.->|"grades"| coach
    coach -.->|"training plan changes"| sms
    sms -.-> phone
```

*Solid arrows: implemented or in progress. Dashed arrows: planned or parked.*

## 4. Slice Roadmap

| # | Slice | Scope | Status |
| --- | --- | --- | --- |
| 1 | Core | SQLite schema (`db.py`), pure scoring (`scoring.py`), seed CLI (`seed.py`), `GET /today` (`api.py`), Python CI | **Done** |
| 2 | iOS shell | SwiftUI app reading `GET /today`; macOS GitHub Actions workflow building unsigned `.ipa` for sideloading | **In progress (PR open)** |
| 3 | Hosting & reachability | Deploy FastAPI + persistent SQLite reachable from iPhone with single-user auth/network boundary and backups | **Planned** |
| 4 | Google Health import | Authenticated sync job pulling sleep, RHR, HRV, and workouts from Google Health API into SQLite | **Planned** |
| 5 | Coach agent + memory | Claude API coach reading SQLite/scores + persistent memory/plan tables to decide training adjustments | **Planned** |
| 6 | SMS delivery | SMS provider integration delivering coach messages with quiet hours, rate limits, and delivery logging | **Planned** |
| 7 | Rubric evals | Scenario dataset and rubric grader testing coach accuracy, safety, and tone before prompt/model updates | **Planned** |
| 8 | Strava import | Optional Strava workout ingestion into `workouts` if Google Health leaves gaps | **Parked** |

## 5. Hard Constraints

- **Free Apple ID sideloading (7-day expiry):** The iPhone app is sideloaded and re-signed weekly with a free Apple ID (no paid Apple Developer account). Paid-only capabilities such as APNs push notifications are unavailable, so coaching alerts go via **SMS**, not push.
- **Strava is parked:** Do not integrate or depend on Strava unless Joseph explicitly unparks it.
- **Public repo — no committed secrets:** Never commit API keys, OAuth tokens, phone numbers, or personal health databases. Supply secrets exclusively through runtime environment variables and GitHub Actions secrets.
- **One PR per slice:** Every slice ships in its own pull request; Joseph reviews and merges. No direct pushes to `main`.
- **Stack & CI:** Backend uses Python 3.13, FastAPI, stdlib `sqlite3`, and `uv` (`uv sync --locked`, `uv run pytest`). CI runs on GitHub Actions: `ubuntu-latest` for Python tests (`.github/workflows/ci.yml`) and, once the Slice 2 PR merges, a macOS runner for building the `.ipa`.
- **Single-user design:** Built strictly for Joseph Do (`user_profile.id = 1`); avoid multi-user tenancy overhead.

## 6. Open Decisions

Questions batched for Joseph, each with a recommended default:

1. **Backend hosting (home machine + Tailscale vs. small VPS / Fly.io):**
   - *Default:* Small single-node Fly.io VM with a persistent volume and bearer token over HTTPS (or home machine + Tailscale if an always-on host is already running).
   - *Why:* Gives 24/7 iPhone reachability and reliable cron jobs for a few dollars/month without keeping a personal laptop awake; Tailscale is $0 and zero-exposure if a home server already exists.
2. **SMS provider (Twilio vs. alternatives like Telnyx or toll-free):**
   - *Default:* Twilio with US A2P 10DLC Sole Proprietor registration started before Slice 6.
   - *Why:* Mature Python SDK and low single-user volume cost, and US carriers require A2P 10DLC registration (1–2 week approval) to avoid message filtering.
3. **HealthKit in the iPhone app:**
   - *Default:* Run a small sideloading spike before relying on HealthKit.
   - *Why:* Apple's [Supported capabilities (iOS)](https://developer.apple.com/help/account/reference/supported-capabilities-ios/) lists HealthKit as available to free Apple Developer accounts, but it is unverified whether Sideloadly preserves the HealthKit entitlement when re-signing.
4. **Google Health API access and approval:**
   - *Default:* Verify exact API path (Google Health API vs. Fitbit Web API personal app) and OAuth token lifetime before starting Slice 4.
   - *Why:* API enrollment requirements or 7-day unverified Google OAuth refresh-token expiry can break unattended sync if discovered late.
5. **Data sync cadence:**
   - *Default:* Scheduled sync at 07:00 local time plus every 2 hours during the day, with manual refresh via the API.
   - *Why:* Ensures morning Recovery and Sleep are ready on waking and captures daytime workouts without hitting API rate limits.
6. **Coach agent model and monthly cost cap:**
   - *Default:* Latest Claude Sonnet for coaching runs with a hard $15/month API cap and per-day call limit.
   - *Why:* Strong physiological reasoning at pennies per daily check-in while bounding worst-case spend.
7. **History and coach memory retention:**
   - *Default:* Keep all raw SQLite metrics indefinitely; feed the coach a rolling 30–60 day metric window plus structured memory (goals, active plan, injuries/constraints, last 14 days of coach notes).
   - *Why:* Single-user SQLite rows are tiny, while bounded context keeps prompts inexpensive and focused.
8. **SMS quiet hours and frequency cap:**
   - *Default:* Quiet hours 21:00–07:00 local time; max 1 morning summary + 1 plan-change SMS per day.
   - *Why:* Avoids disturbing sleep or causing alert fatigue while still landing changes before training sessions.
9. **Timezone and profile calibration:**
   - *Default:* Store Joseph's IANA timezone and real `max_hr_bpm` / `default_rhr_bpm` / `default_sleep_need_min` via config or `user_profile` before deploying Slice 3.
   - *Why:* `GET /today` currently defaults to server local `date.today()` and placeholder defaults (`190`, `55.0`, `480`), which drift on a UTC cloud host.
