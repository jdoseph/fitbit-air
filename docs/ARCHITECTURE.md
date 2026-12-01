# Fitbit Air — Architecture

Source of truth for **Fitbit Air**: goal, current implementation, planned architecture, WHOOP + Google Health parity matrix, slice roadmap, hard constraints, and open decisions.

## 1. Goal

Fitbit Air is a personal all-in-one replacement for both the current **WHOOP** app [1] and the **Google Health** app (which replaced the Fitbit app on May 19, 2026 [12][13]), built strictly for **Joseph Do** (single user, personal use). It turns wearable physiology, workouts, and logged habits into Sleep, Strain, Recovery, training-load (ACWR), and longevity insights on iPhone, backed by a Claude-powered coach agent with persistent memory.

The coach agent writes plan changes and insights to an **in-app Coach/Insights feed** stored by the backend and pulled by the iPhone app (push notifications are unavailable under a free Apple ID [29]). Automated **rubric evals** grade coach outputs in CI and persist eval results so they are viewable directly in the iPhone app.

## 2. Current Implementation (Slice 1)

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
        gh["Google Health API v4 (Planned)"]
        strava["Strava (Parked)"]
    end

    importer["Import Jobs (Planned)"]
    db[("SQLite via FITBIT_AIR_DB (Done)")]
    api["Backend: FastAPI + Scoring (Done, Hosting Planned)"]
    app["iPhone App: SwiftUI, Sideloaded (In progress)"]

    subgraph Coaching["Coach and Evals (Planned)"]
        coach["Coach Agent: Claude API + Memory (Planned)"]
        evals["Rubric Evals (Planned)"]
    end

    ci["GitHub Actions CI (Done / Evals Planned)"]

    gh -.-> importer
    strava -.-> importer
    importer -.-> db
    app <-->|"GET /today, /feed, /evals (pull)"| api
    api <--> db
    db -.->|"reads metrics, scores, memory"| coach
    coach -.->|"writes feed items and memory"| db
    evals -.->|"grades coach outputs"| coach
    evals -.->|"stores eval results"| db
    ci -.->|"runs rubric suite"| evals
```

*Solid arrows: implemented or in progress. Dashed arrows: planned or parked.*

## 4. Feature Parity Matrix

The legacy Fitbit Web API and Fitbit OAuth endpoints were turned off on **November 2, 2026** [23]; all Google/Fitbit ingestion targets **Google Health API v4** (`health.googleapis.com`). Sensor availability still depends on the wearable hardware Joseph wears.

| Feature | WHOOP | Google Health app | Fitbit Air plan | Slice | Notes (data limits) |
| --- | --- | --- | --- | --- | --- |
| Recovery | 1–99% daily Recovery (HRV, RHR, sleep, resp. rate; green/yellow/red) [1][2] | Mapped to Readiness score [16] | **Build** (core done; add resp. rate/temp context) | 1, 4 | Derived from API `daily-heart-rate-variability`, `daily-resting-heart-rate`, `sleep` [23]. |
| Readiness score | Covered by Recovery [1] | 0–100 Readiness from HRV, RHR, 7-day sleep patterns [16] | **Derive** (unified with Recovery + 7d sleep debt) | 1, 5 | Google Health API does not expose Google's computed Readiness score; derived from raw vitals + `sleep` [23]. |
| Strain (day + activity) | 0–21 cardiovascular + muscular Strain & Recovery-based Strain Target [1] | Cardio Load (HR intensity + duration) + weekly Target Load [13][17] | **Build** (daily TRIMP 0–21 done; add per-workout strain, target range, weekly load) | 1, 4, 9 | API lacks Google's Cardio Load score; derive from `exercise` + 1-sec `heart-rate` / `time-in-heart-rate-zone` [23]. |
| Sleep (perf., need, stages, consistency, sleep coach) | 0–100% performance, stages, need (base + debt + strain − naps), consistency, Sleep Planner [1][4] | Sleep Score, stages (Awake/Light/REM/Deep), weekly consistency, Gemini coach (Sleep Profile retired) [12][13][14] | **Build** (duration + efficiency done; add stages, debt/need, consistency, bedtime coach) | 1, 5 | API `sleep` (`.sleep.readonly`) exposes AWAKE/LIGHT/REM/DEEP stages [23][25]; need, consistency, and score derived locally. |
| HRV | Overnight RMSSD baseline & trends [2] | Overnight HRV in Vitals + out-of-range alerts [14] | **Build** (import + 30d baseline/trends) | 1, 4 | API exposes `daily-heart-rate-variability` & interval `heart-rate-variability` (sleep-only, compatible HR wearable) [23]. |
| RHR | Daily resting heart rate & baseline [2] | Daily RHR in Vitals + Focus areas [14] | **Build** (import + 30d baseline/trends) | 1, 4 | API exposes `daily-resting-heart-rate` and 1-sec `heart-rate` [23]. |
| Respiratory rate | Overnight breaths/min in Health Monitor & Recovery [1][4] | Overnight breathing rate in Vitals + alerts [14] | **Build** (import + baseline range alerts) | 4, 5 | API exposes `daily-respiratory-rate` & `respiratory-rate-sleep-summary` (recorded during sleep) [23]. |
| SpO2 | Nightly blood oxygen saturation in Health Monitor [2] | Nightly SpO2 in Vitals (EOV graph retired) [13][14] | **Build** (import + baseline range alerts) | 4, 5 | API exposes `daily-oxygen-saturation` & 1-min `oxygen-saturation`; v4 filters motion/low-confidence strictly (gaps expected) [23][26]. Needs SpO2 hardware. |
| Skin temperature | Nightly skin temp deviation in Health Monitor [2] | Daily/weekly skin temp variation in Vitals (minute graph retired) [13][14] | **Build** (import + nightly deviation alerts) | 4, 5 | API exposes `daily-sleep-temperature-derivations` (relative) & `v4beta` `skin-temperature-sensors` (Google Fitbit Edge, Pixel Watch 4/5 only) [23]. |
| Stress monitor | Real-time 0–3 Stress Monitor (HR/HRV) + breathwork (Peak+) [1][5] | Resilience (Optimal/Balanced/Low), EDA body responses, mindfulness [13][21] | **Derive** (non-exercise daytime HR elevation proxy + breathwork timer) | 10 | API omits EDA/cEDA and Resilience; `moods` is `.mindfulness.writeonly` and HRV is sleep-only, so daytime stress approximates via 1-sec `heart-rate` vs. RHR [23][24]. |
| Healthspan / WHOOP Age / pace of aging | WHOOP Age & Pace of Aging from longevity metrics (Peak+) [1][5][11] | None (multi-month metric trends only) [14] | **Derive (heuristic)** (transparent wellness pace index from VO2 max, RHR, HRV, sleep, AZM) | 12 | WHOOP's formula is proprietary; non-clinical local composite once multi-month history exists. |
| Heart screener / ECG | On-demand Lead-I ECG for AFib (WHOOP MG/Life; FDA K243236) [5][9] | 30-sec Lead-I ECG in Health Guardian (Pixel Watch, Edge, Charge 5/6, Sense 1/2) [15] | **Import-only (view)**; capture not feasible | 13 | Capture requires electrical sensors + FDA clearance [9][15]. API exposes past results via `electrocardiogram` (`.ecg.readonly`); note Google's Fitbit Air tracker lacks ECG [15][23][24]. |
| Irregular rhythm notifications (IRN) | Background AFib screening (MG/Life) [5][7] | Passive AFib alerts in Health Guardian (most Fitbit/Pixel devices) [15] | **Import-only (view)**; detection/push not feasible | 13 | Cleared AFib classification runs in Google's pipeline and free Apple ID lacks push [29]. API exposes past alerts via `irregular-rhythm-notification` (`.irn.readonly`) [23][24]. |
| Blood pressure insights | Daily systolic/diastolic estimates (MG/Life; July 2025 FDA warning letter) [5][10][11] | Health Guardian Blood pressure trends (wellness-only; Pixel Watch 3–5, Edge/Air) [15] | **Not feasible** (optional manual cuff log only) | — | Proprietary PPG estimation + medical-device regulation [10]; Google Health API has **no** blood-pressure data type [23]. |
| VO2 max / cardio fitness | Weekly VO2 max estimate [1][5] | VO2 max from GPS runs & 3P apps (renamed from Cardio Fitness) [13] | **Build** (import + trend chart) | 9 | API exposes `daily-vo2-max`, `vo2-max`, and `run-vo2-max` (`.activity_and_fitness.readonly`) [23]. Needs GPS runs / compatible wearable. |
| Workouts / activity auto-detect | Activity tracking, strain & HR zones [1] | Exercise tracking, auto-detected activities, GPS & workout video library [14] | **Build (import + manual log)**; auto-detect stays on wearable | 4, 9 | API exposes read/write `exercise`, `time-in-heart-rate-zone`, and GPS (`.location.readonly`) [23][24]. Auto-detect requires wearable firmware. |
| Strength trainer | Sets/reps/weight + wrist accelerometer muscular load [1][5] | Workout logging + editable sets/reps/weights in Coach plans [14] | **Build (manual sets/reps/weight + volume load)**; wrist kinematics not feasible | 11 | Google Health API exposes no raw IMU/accelerometer stream [23]; muscular load estimated from logged tonnage + workout HR. |
| Steps / active minutes / Active Zone Minutes | Cycle step count & HR zones (no AZM) [1][3] | Steps, active minutes, Active Zone Minutes (1x mod., 2x vig./peak; 150/wk) [18] | **Build** (import + daily/weekly targets) | 4, 9 | API exposes 1-min `steps`, `active-minutes`, `active-zone-minutes`, `distance`, `floors`, `active-energy-burned` [23]. |
| Journal / behaviors & impact | 160+ daily behaviors + recovery impact correlations [1] | Mood/symptom logs + Coach nutrition/sleep correlations [14][22] | **Build** (daily habit check-in + statistical Recovery/Sleep impact engine) | 7 | Local SQLite tables; requires ~5+ logged "yes" and "no" days per tag before reporting impact deltas. |
| Weekly / Monthly performance assessments | Legacy MPA retired July 2025; replaced by W/M/6M trends + Weekly Plan [1][6] | W/M/Y trends + monthly Health Guardian summary [14][15] | **Build** (automated weekly/monthly rollups + Coach narrative in feed) | 9 | Computed locally from SQLite history (ACWR, sleep consistency, strain/recovery balance, journal deltas). |
| AI coach | WHOOP Coach conversational AI [1] | Google Health Coach built with Gemini (Premium; chat, adaptive plans, Today cards) [12][13][14] | **Build** (Claude API + structured memory -> in-app feed + Q&A; rubric-graded) | 6, 8 | Pull-only feed & eval viewer in iOS app (push notifications unavailable under free Apple ID [29]). |
| Advanced Labs / blood tests | Quest Diagnostics blood panel ordering, clinician review & in-app results [11] | US provider medical-records/lab sync + Coach summaries [12][14] | **Import-only (manual/CSV/PDF upload)**; lab ordering/EHR sync not feasible | 13 | Google Health API does not expose synced medical records [23]; ordering/EHR links require clinical partners/HIPAA infra. |
| Women's health / menstrual cycle | Cycle phase coaching, period predictions, hormonal insights [1][8] | Cycle health calendar, period/fertile predictions, irregularity trends [14][20] | **Build (optional/toggleable local module)** | 14 | API `menstrual-period`, `ovulation-test`, and `symptoms` are **write-only** (`.reproductive_health.writeonly`, `.logged_symptoms.writeonly`) [23][24]; cannot import history. |
| Pregnancy | Trimester Pregnancy Insights adjusting RHR/HRV baselines [8] | Pregnancy mode pausing cycle alerts & adapting Coach [20] | **Build (optional/toggleable local mode)** | 14 | Same API write-only limit as cycle tracking; baseline adjustment runs locally if enabled. |
| Community / teams | Teams, leaderboards, group chat [1] | Friends & Family weekly steps/cardio-load leaderboards (Groups/Feed/DMs removed) [13][14] | **Not feasible / Out of scope** | — | Single-user app (`user_profile.id = 1`); Google Health API exposes no social/leaderboard endpoints [23]. |
| Smart alarm | On-strap Haptic Alarm (exact time or when fully rested) [1] | On-device Smart Wake (vibrates during light sleep up to 30 min early) [19] | **Not feasible (wrist haptics)**; keep on wearable | — | Google Health API cannot set or trigger wearable alarms [23]; sideloaded iPhone app lacks wearable BLE alarm control. |
| Nutrition / water / weight logging | Basic meal/hydration/weight tags in Journal [1] | Calories, macros (voice/photo/manual), water, weight/body fat [14][22] | **Build** (API sync + quick log) | 11 | API exposes read/write `nutrition-log`, `food`, `hydration-log`, `weight`, and `body-fat` [23][24]. |

## 5. Slice Roadmap

One PR per slice, ordered MVP-first. Cut features (Blood pressure PPG, Community/Teams, Smart alarm) are intentionally excluded.

| # | Slice | Scope | Matrix features covered | Status |
| --- | --- | --- | --- | --- |
| 1 | Core | SQLite schema, pure scoring (`scoring.py`), seed CLI, `GET /today`, Python CI | Recovery (base), Strain (daily), Sleep (base), HRV/RHR (base), ACWR | **Done** |
| 2 | iOS shell | SwiftUI app reading `GET /today`; macOS CI building unsigned `.ipa` for weekly sideloading | Mobile shell for Slice 1 metrics | **In progress (PR open)** |
| 3 | Hosting & reachability | Deploy FastAPI + persistent SQLite reachable from iPhone with bearer auth, TLS, timezone config, backups | Infra for all planned slices | **Planned** |
| 4 | Google Health core import | Google OAuth 2.0 + scheduled sync pulling sleep, RHR, HRV, resp. rate, SpO2, skin temp, steps/AZM, workouts, 1-sec HR; per-activity Strain | HRV, RHR, Resp. rate, SpO2, Skin temp, Steps/AZM, Workouts, Activity Strain | **Planned** |
| 5 | Sleep detail & vitals | Store/render sleep stages, sleep debt/need, consistency, bedtime coach, unified Readiness view, out-of-range vitals alerts | Sleep (full), Readiness score, Vitals alerts (SpO2/temp/resp.) | **Planned** |
| 6 | Coach feed & memory | Claude API coach + persistent memory/plan tables writing insights & plan changes to SQLite; `GET /feed`, Q&A endpoint, iOS Coach tab | AI coach (in-app feed + memory + Q&A) | **Planned** |
| 7 | Journal & behavior impact | Daily habit check-in UI/API + statistical Recovery/Sleep impact correlation engine | Journal / behaviors & impact | **Planned** |
| 8 | Rubric evals (CI + app) | Scenario dataset & automated rubric grader running in CI; persist grades (`GET /evals`) and display in iOS app | AI coach quality & safety verification | **Planned** |
| 9 | Trends & weekly/monthly reports | W/M/6M charts, weekly Target Cardio Load, VO2 max import/trends, automated weekly & monthly performance reports + Coach summary | Weekly/Monthly assessments, Cardio Load target, VO2 max, AZM/Workout trends | **Planned** |
| 10 | Stress proxy & breathwork | Non-exercise daytime HR-elevation stress timeline from 1-sec HR + guided breathwork timer | Stress monitor (derived proxy) | **Planned** |
| 11 | Strength & nutrition/weight | Manual sets/reps/weight logger (volume + HR strain) + Google Health read/write sync for nutrition, water, weight/body fat | Strength trainer (manual), Nutrition / water / weight | **Planned** |
| 12 | Healthspan index | Multi-month heuristic longevity / pace-of-aging composite from VO2 max, RHR, HRV, sleep, AZM, strength | Healthspan / pace of aging (heuristic) | **Planned** |
| 13 | Clinical imports (read-only) | Viewer for Google Health `electrocardiogram` & `irregular-rhythm-notification` + manual/CSV/PDF blood-test biomarker import for Coach | ECG (import), IRN (import), Advanced Labs (manual import) | **Planned** |
| 14 | Cycle & pregnancy module | Local-only toggleable cycle/pregnancy tracker & baseline adjustment (cannot import from Google Health API) | Women's health, Pregnancy | **Optional / Deferred** |
| 15 | Strava import | Optional Strava workout ingestion into `workouts` if Google Health leaves gaps | Workouts (fallback source) | **Parked** |

## 6. Hard Constraints

- **Free Apple ID weekly sideload (7-day expiry):** Re-signed weekly with a free Apple ID (no paid Apple Developer account). Paid-only capabilities such as APNs push notifications are unavailable [29], so coaching updates live in an **in-app Coach/Insights feed** fetched via API on app open/refresh.
- **Strava is parked:** Do not integrate or depend on Strava unless Joseph explicitly unparks it.
- **Public repo — no committed secrets:** Never commit API keys, OAuth credentials/tokens, or personal health databases. Inject secrets exclusively via runtime environment variables and GitHub Actions secrets.
- **One PR per slice:** Every slice ships in its own pull request; Joseph reviews and merges. No direct pushes to `main`.
- **Stack & CI:** Backend uses Python 3.13, FastAPI, stdlib `sqlite3`, and `uv` (`uv sync --locked`, `uv run pytest`). GitHub Actions runs Python tests (and coach rubric evals in Slice 8) on `ubuntu-latest`, plus a macOS runner for building the unsigned `.ipa` once Slice 2 merges.
- **Single-user design:** Built strictly for Joseph Do (`user_profile.id = 1`); avoid multi-user tenancy overhead.

## 7. Open Decisions

Batched for Joseph, each with a recommended default and one-line reason:

1. **Wearable data source:** *Default:* Confirm Joseph's primary Google Health-compatible wearable (e.g., Pixel Watch 3–5, Fitbit Charge 6 / Edge / Air) before Slice 4. *Why:* Hardware dictates which sensors exist (ECG, SpO2, skin temp, GPS VO2 max) — e.g., Google's Fitbit Air tracker lacks ECG [15].
2. **Backend hosting (home machine + Tailscale vs. small VPS / Fly.io):** *Default:* Single-node Fly.io VM with persistent volume and bearer token over HTTPS (or home server + Tailscale if always-on). *Why:* Gives 24/7 iPhone reachability and reliable sync/coach jobs for a few dollars/month without keeping a laptop awake.
3. **HealthKit in the iPhone app:** *Default:* Run a small sideloading spike before relying on HealthKit. *Why:* Apple's capabilities reference [29] lists HealthKit for free Apple Developer accounts, but it is unverified whether Sideloadly preserves the HealthKit entitlement when re-signing.
4. **Google Health API access & OAuth token lifetime:** *Default:* Run as a single-user unverified GCP app in "Testing" mode (cap 100 test users [27]) and pair weekly OAuth re-auth with the weekly sideload—or verify whether an unverified internal/personal setup avoids re-auth before Slice 4. *Why:* Legacy Fitbit Web API is off [23], GCP Testing refresh tokens expire every 7 days [28], and public verification for restricted health scopes requires an annual third-party CASA security audit [27].
5. **Data sync cadence:** *Default:* Scheduled pull at 07:00 local time plus every 2 hours daytime, with manual pull via API (upgradable to Google Health API webhooks later). *Why:* Ensures morning Recovery/Sleep are ready on waking and captures workouts well under the per-user rate limit.
6. **Coach feed refresh cadence (pull-only, no push):** *Default:* Backend generates a daily morning brief (post-07:00 sync) plus post-workout/plan-change cards; iPhone app pulls `GET /feed` on foreground open and pull-to-refresh. *Why:* Matches free-Apple-ID pull constraints while keeping the feed current whenever Joseph opens the app.
7. **Coach model & monthly cost cap:** *Default:* Latest Claude Sonnet with a hard $15/month API spend cap and daily call ceiling. *Why:* Strong physiological reasoning at pennies per daily run while bounding worst-case cost.
8. **History & coach memory retention:** *Default:* Retain all raw SQLite rows indefinitely; pass the coach a rolling 30–60 day metric window plus structured memory (goals, active plan, injuries/constraints, last 14 days of coach notes). *Why:* Single-user SQLite storage is tiny, while bounded context keeps prompts focused and cheap.
9. **Timezone & profile calibration:** *Default:* Store Joseph's IANA timezone and real `max_hr_bpm` / `default_rhr_bpm` / `default_sleep_need_min` before deploying Slice 3. *Why:* `GET /today` currently uses server local `date.today()` and placeholder defaults (`190`, `55.0`, `480`), which drift on a UTC cloud host.
10. **Parity features to cut as not feasible / out of scope:** *Default:* Permanently cut Blood Pressure PPG estimation, Community/Teams, and wrist Smart Alarm; keep ECG/IRN and blood labs strictly import-only; defer Slice 14 (Cycle/Pregnancy) unless requested. *Why:* Focuses engineering effort on high-value features supported by real API data instead of clinical-clearance or single-user dead ends.

## 8. Sources

1. WHOOP — Official iOS App Store listing: https://apps.apple.com/us/app/whoop/id933944389
2. WHOOP for Developers — Recovery data model: https://developer.whoop.com/docs/developing/user-data/recovery/
3. WHOOP for Developers — Cycle & step count data model: https://developer.whoop.com/docs/developing/user-data/cycle/
4. WHOOP for Developers — Sleep stages, need & consistency data model: https://developer.whoop.com/docs/developing/user-data/sleep/
5. WHOOP Community — WHOOP 5.0 One / Peak / Life tier overview: https://www.community.whoop.com/t/can-you-give-me-a-quick-overview-of-the-whoop-5-0-one-peak-life-tiers/566
6. WHOOP Community — Monthly Performance Assessment retirement update (July 2025): https://www.community.whoop.com/t/mpa-monthly-performance-assessment-update-july-2025/4821
7. WHOOP Community — Health category (Healthspan, WHOOP Age, ECG, IHRN): https://www.community.whoop.com/t/about-the-health-category/440
8. WHOOP Community — Women's Health category (cycle, pregnancy): https://www.community.whoop.com/t/about-the-womens-health-category/79
9. U.S. FDA — 510(k) K243236 (WHOOP ECG Feature 1.0, cleared Apr 4, 2025): https://www.accessdata.fda.gov/scripts/cdrh/cfdocs/cfpmn/pmn.cfm?ID=K243236
10. U.S. FDA — Warning Letter to WHOOP, Inc. (CMS #709755, Blood Pressure Insights, July 14, 2025): https://www.fda.gov/inspections-compliance-enforcement-and-criminal-investigations/warning-letters/whoop-inc-709755-07142025
11. Quest Diagnostics Newsroom — WHOOP Advanced Labs announcement (Sept 18, 2025): https://newsroom.questdiagnostics.com/2025-09-18-WHOOP-to-Bring-Clinical-Lab-Testing-from-Quest-Diagnostics-to-the-WHOOP-App
12. Google Blog — Introducing the Google Health app (May 7, 2026): https://blog.google/products-and-platforms/products/google-health/google-health-app/
13. Google Health Help — Changes in the Google Health app: https://support.google.com/googlehealth/answer/17068213?hl=en
14. Google Health Help — Explore the Google Health app: https://support.google.com/googlehealth/answer/14237011?hl=en
15. Google Health Help — Learn about Health Guardian features: https://support.google.com/googlehealth/answer/18538590?hl=en
16. Google Health Help — Understanding your readiness score: https://support.google.com/googlehealth/answer/14236710?hl=en
17. Google Health Help — Learn about cardio load and target load: https://support.google.com/googlehealth/answer/15402655?hl=en
18. Google Health Help — Track Active Zone Minutes or active minutes: https://support.google.com/googlehealth/answer/14236509?hl=en
19. Google Health Help — Manage alarms and Smart Wake: https://support.google.com/googlehealth/answer/14226604?hl=en
20. Google Health Help — Track your Cycle health & pregnancy: https://support.google.com/googlehealth/answer/14237115?hl=en
21. Google Health Help — Manage stress, EDA & mindfulness: https://support.google.com/googlehealth/answer/14237928?hl=en
22. Google Health Help — Track your nutrition and hydration: https://support.google.com/googlehealth/answer/14237210?hl=en
23. Google Health API — Data types & Nov 2, 2026 Fitbit Web API turn-off: https://developers.google.com/health/data-types
24. Google Health API — OAuth scopes: https://developers.google.com/health/scopes
25. Google Health API — REST v4 `users.dataTypes.dataPoints` reference: https://developers.google.com/health/reference/rest/v4/users.dataTypes.dataPoints
26. Google Health API — Fitbit Web API migration & SpO2 filtering: https://developers.google.com/health/migration/api-specifications
27. Google Health API — App verification & CASA security assessment: https://developers.google.com/health/app-verification
28. Google Identity — Using OAuth 2.0 (7-day Testing refresh-token expiry): https://developers.google.com/identity/protocols/oauth2
29. Apple Developer Help — Supported capabilities (iOS): https://developer.apple.com/help/account/reference/supported-capabilities-ios/
