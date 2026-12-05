# Fitbit Air — Architecture

Source of truth for **Fitbit Air**: goal, current implementation, planned architecture, WHOOP + Google Health parity matrix, slice roadmap, hard constraints, and decisions.

## 1. Goal

Fitbit Air is a personal all-in-one replacement for both the current **WHOOP** app [1] and the **Google Health** app (which replaced the Fitbit app on May 19, 2026 [12][13]), built strictly for **Joseph Do** (single user, personal use, timezone `America/Chicago`). It turns physiology from Joseph's **Google Fitbit Air** tracker [30], workouts, and logged habits into Sleep, Strain, Recovery, training-load (ACWR), and longevity insights on iPhone, backed by a Claude-powered coach agent (Claude Haiku 5.5, hard cap about $5/month [34]) with persistent memory.

The backend runs on **Joseph's own computer** (no paid hosting); the iPhone reaches it over the free **Tailscale Personal** plan [32], at home and away. Sync and coach jobs run only while that computer is awake, so the app always shows data freshness ("last synced ...").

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
    api["Backend: FastAPI + Scoring on Joseph's computer (Done; Tailscale access Planned)"]
    app["iPhone App: SwiftUI, Sideloaded (In progress)"]

    subgraph Coaching["Coach and Evals (Planned)"]
        coach["Coach Agent: Claude Haiku 5.5 + Memory, $5/mo cap (Planned)"]
        evals["Rubric Evals via Batch API (Planned)"]
    end

    ci["GitHub Actions CI (Done / Evals Planned)"]

    gh -.-> importer
    strava -.-> importer
    importer -.-> db
    app <-->|"GET /today, /feed, /evals (pull, Tailscale HTTPS)"| api
    api <--> db
    db -.->|"reads metrics, scores, memory"| coach
    coach -.->|"writes feed items, memory, API usage"| db
    evals -.->|"grades coach outputs"| coach
    evals -.->|"eval results and usage pulled into SQLite"| db
    ci -.->|"runs rubric suite"| evals
```

*Solid arrows: implemented or in progress. Dashed arrows: planned or parked. Import and coach jobs run only while Joseph's computer is awake.*

## 4. Feature Parity Matrix

The legacy Fitbit Web API and Fitbit OAuth endpoints were turned off on **November 2, 2026** [23]; all Google/Fitbit ingestion targets **Google Health API v4** (`health.googleapis.com`). Joseph wears the **Google Fitbit Air** [30]: optical HR (2-second sampling), 3-axis accelerometer + gyroscope, red/IR SpO2 sensors, device temperature sensor (skin temperature variation), and vibration motor; no display, no on-device GPS (uses phone GPS), no altimeter, no NFC, and **no ECG**. SpO2 and skin temperature availability varies by region.

| Feature | WHOOP | Google Health app | Fitbit Air plan | Slice | Notes (data limits) |
| --- | --- | --- | --- | --- | --- |
| Recovery | 1–99% daily Recovery (HRV, RHR, sleep, resp. rate; green/yellow/red) [1][2] | Mapped to Readiness score [16] | **Build** (core done; add resp. rate/temp context) | 1, 4 | Derived from API `daily-heart-rate-variability`, `daily-resting-heart-rate`, `sleep` [23]. |
| Readiness score | Covered by Recovery [1] | 0–100 Readiness from HRV, RHR, 7-day sleep patterns [16] | **Derive** (unified with Recovery + 7d sleep debt) | 1, 5 | Google Health API does not expose Google's computed Readiness score; derived from raw vitals + `sleep` [23]. |
| Strain (day + activity) | 0–21 cardiovascular + muscular Strain & Recovery-based Strain Target [1] | Cardio Load (HR intensity + duration) + weekly Target Load [13][17] | **Build** (daily TRIMP 0–21 done; add per-workout strain, target range, weekly load) | 1, 4, 9 | API lacks Google's Cardio Load score; derive from `exercise` + 1-sec `heart-rate` / `time-in-heart-rate-zone` [23]. |
| Sleep (perf., need, stages, consistency, sleep coach) | 0–100% performance, stages, need (base + debt + strain − naps), consistency, Sleep Planner [1][4] | Sleep Score, stages (Awake/Light/REM/Deep), weekly consistency, Gemini coach (Sleep Profile retired) [12][13][14] | **Build** (duration + efficiency done; add stages, debt/need, consistency, bedtime coach) | 1, 5 | API `sleep` (`.sleep.readonly`) exposes AWAKE/LIGHT/REM/DEEP stages [23][25]; need, consistency, and score derived locally. |
| HRV | Overnight RMSSD baseline & trends [2] | Overnight HRV in Vitals + out-of-range alerts [14] | **Build** (import + 30d baseline/trends) | 1, 4 | API exposes `daily-heart-rate-variability` & interval `heart-rate-variability` (sleep-only, compatible HR wearable) [23]. |
| RHR | Daily resting heart rate & baseline [2] | Daily RHR in Vitals + Focus areas [14] | **Build** (import + 30d baseline/trends) | 1, 4 | API exposes `daily-resting-heart-rate` and 1-sec `heart-rate` [23]. |
| Respiratory rate | Overnight breaths/min in Health Monitor & Recovery [1][4] | Overnight breathing rate in Vitals + alerts [14] | **Build** (import + baseline range alerts) | 4, 5 | API exposes `daily-respiratory-rate` & `respiratory-rate-sleep-summary` (recorded during sleep) [23]. |
| SpO2 | Nightly blood oxygen saturation in Health Monitor [2] | Nightly SpO2 in Vitals (EOV graph retired) [13][14] | **Build** (import + baseline range alerts) | 4, 5 | API exposes `daily-oxygen-saturation` & 1-min `oxygen-saturation`; v4 filters motion/low-confidence strictly (gaps expected) [23][26]. Fitbit Air has red/IR SpO2 sensors; availability varies by region [30]. |
| Skin temperature | Nightly skin temp deviation in Health Monitor [2] | Daily/weekly skin temp variation in Vitals (minute graph retired) [13][14] | **Build** (import + nightly deviation alerts) | 4, 5 | API exposes `daily-sleep-temperature-derivations` (relative) & `v4beta` `skin-temperature-sensors` (Google Fitbit Edge, Pixel Watch 4/5 only) [23]. Fitbit Air reports skin temperature variation, so use the relative derivations; availability varies by region [30]. |
| Stress monitor | Real-time 0–3 Stress Monitor (HR/HRV) + breathwork (Peak+) [1][5] | Resilience (Optimal/Balanced/Low), EDA body responses, mindfulness [13][21] | **Derive** (non-exercise daytime HR elevation proxy + breathwork timer) | 10 | API omits EDA/cEDA and Resilience; `moods` is `.mindfulness.writeonly` and HRV is sleep-only, so daytime stress approximates via 1-sec `heart-rate` vs. RHR [23][24]. |
| Healthspan / WHOOP Age / pace of aging | WHOOP Age & Pace of Aging from longevity metrics (Peak+) [1][5][11] | None (multi-month metric trends only) [14] | **Derive (heuristic)** (transparent wellness pace index from VO2 max, RHR, HRV, sleep, AZM) | 12 | WHOOP's formula is proprietary; non-clinical local composite once multi-month history exists. |
| Heart screener / ECG | On-demand Lead-I ECG for AFib (WHOOP MG/Life; FDA K243236) [5][9] | 30-sec Lead-I ECG in Health Guardian (Pixel Watch, Edge, Charge 5/6, Sense 1/2) [15] | **n/a** (Fitbit Air has no ECG sensor) | — | Fitbit Air has no ECG sensor [30], so there are no ECG readings to import; capture would also need electrical sensors + FDA clearance [9][15]. |
| Irregular rhythm notifications (IRN) | Background AFib screening (MG/Life) [5][7] | Passive AFib alerts in Health Guardian (most Fitbit/Pixel devices) [15] | **Import-only (view)**; detection/push not feasible | 13 | Fitbit Air supports IRN (optical, background, firmware 1.245.19+, region-limited) [31]. Cleared AFib classification runs in Google's pipeline and free Apple ID lacks push [29]. API exposes past alerts via `irregular-rhythm-notification` (`.irn.readonly`) [23][24]. |
| Blood pressure insights | Daily systolic/diastolic estimates (MG/Life; July 2025 FDA warning letter) [5][10][11] | Health Guardian Blood pressure trends (wellness-only; Pixel Watch 3–5, Edge/Air) [15] | **Not feasible** (optional manual cuff log only) | — | Proprietary PPG estimation + medical-device regulation [10]; Google Health API has **no** blood-pressure data type [23]. |
| VO2 max / cardio fitness | Weekly VO2 max estimate [1][5] | VO2 max from GPS runs & 3P apps (renamed from Cardio Fitness) [13] | **Build** (import + trend chart) | 9 | API exposes `daily-vo2-max`, `vo2-max`, and `run-vo2-max` (`.activity_and_fitness.readonly`) [23]. Needs GPS runs; Fitbit Air has no on-device GPS, so runs use phone GPS [30]. |
| Workouts / activity auto-detect | Activity tracking, strain & HR zones [1] | Exercise tracking, auto-detected activities, GPS & workout video library [14] | **Build (import + manual log)**; auto-detect stays on wearable | 4, 9 | API exposes read/write `exercise`, `time-in-heart-rate-zone`, and GPS (`.location.readonly`) [23][24]. Auto-detect requires wearable firmware; Fitbit Air GPS comes from the phone [30]. |
| Strength trainer | Sets/reps/weight + wrist accelerometer muscular load [1][5] | Workout logging + editable sets/reps/weights in Coach plans [14] | **Build (manual sets/reps/weight + volume load)**; wrist kinematics not feasible | 11 | Google Health API exposes no raw IMU/accelerometer stream [23]; muscular load estimated from logged tonnage + workout HR. |
| Steps / active minutes / Active Zone Minutes | Cycle step count & HR zones (no AZM) [1][3] | Steps, active minutes, Active Zone Minutes (1x mod., 2x vig./peak; 150/wk) [18] | **Build** (import + daily/weekly targets) | 4, 9 | API exposes 1-min `steps`, `active-minutes`, `active-zone-minutes`, `distance`, `floors`, `active-energy-burned` [23]. No `floors` from Fitbit Air (no altimeter) [30]. |
| Journal / behaviors & impact | 160+ daily behaviors + recovery impact correlations [1] | Mood/symptom logs + Coach nutrition/sleep correlations [14][22] | **Build** (daily habit check-in + statistical Recovery/Sleep impact engine) | 7 | Local SQLite tables; requires ~5+ logged "yes" and "no" days per tag before reporting impact deltas. |
| Weekly / Monthly performance assessments | Legacy MPA retired July 2025; replaced by W/M/6M trends + Weekly Plan [1][6] | W/M/Y trends + monthly Health Guardian summary [14][15] | **Build** (automated weekly/monthly rollups + Coach narrative in feed) | 9 | Computed locally from SQLite history (ACWR, sleep consistency, strain/recovery balance, journal deltas). |
| AI coach | WHOOP Coach conversational AI [1] | Google Health Coach built with Gemini (Premium; chat, adaptive plans, Today cards) [12][13][14] | **Build** (Claude Haiku 5.5 + structured memory -> in-app feed + Q&A; rubric-graded) | 6, 8 | Pull-only feed & eval viewer in iOS app (push notifications unavailable under free Apple ID [29]). Hard cap about $5/month for coach + evals; feed shows "coach paused: budget reached" when hit [34]. |
| Advanced Labs / blood tests | Quest Diagnostics blood panel ordering, clinician review & in-app results [11] | US provider medical-records/lab sync + Coach summaries [12][14] | **Import-only (manual/CSV/PDF upload)**; lab ordering/EHR sync not feasible | 13 | Google Health API does not expose synced medical records [23]; ordering/EHR links require clinical partners/HIPAA infra. |
| Women's health / menstrual cycle | Cycle phase coaching, period predictions, hormonal insights [1][8] | Cycle health calendar, period/fertile predictions, irregularity trends [14][20] | **Build (optional/toggleable local module)** | 14 | API `menstrual-period`, `ovulation-test`, and `symptoms` are **write-only** (`.reproductive_health.writeonly`, `.logged_symptoms.writeonly`) [23][24]; cannot import history. |
| Pregnancy | Trimester Pregnancy Insights adjusting RHR/HRV baselines [8] | Pregnancy mode pausing cycle alerts & adapting Coach [20] | **Build (optional/toggleable local mode)** | 14 | Same API write-only limit as cycle tracking; baseline adjustment runs locally if enabled. |
| Community / teams | Teams, leaderboards, group chat [1] | Friends & Family weekly steps/cardio-load leaderboards (Groups/Feed/DMs removed) [13][14] | **Not feasible / Out of scope** | — | Single-user app (`user_profile.id = 1`); Google Health API exposes no social/leaderboard endpoints [23]. |
| Smart alarm | On-strap Haptic Alarm (exact time or when fully rested) [1] | On-device Smart Wake (vibrates during light sleep up to 30 min early) [19] | **Not feasible (wrist haptics)**; keep on wearable | — | Google Health API cannot set or trigger wearable alarms [23]; sideloaded iPhone app lacks wearable BLE alarm control. |
| Nutrition / water / weight logging | Basic meal/hydration/weight tags in Journal [1] | Calories, macros (voice/photo/manual), water, weight/body fat [14][22] | **Build** (API sync + quick log) | 11 | API exposes read/write `nutrition-log`, `food`, `hydration-log`, `weight`, and `body-fat` [23][24]. |

## 5. Slice Roadmap

One PR per slice, ordered MVP-first. Cut features (Blood pressure PPG, Community/Teams, Smart alarm) are intentionally excluded; ECG is n/a on Fitbit Air.

| # | Slice | Scope | Matrix features covered | Status |
| --- | --- | --- | --- | --- |
| 1 | Core | SQLite schema, pure scoring (`scoring.py`), seed CLI, `GET /today`, Python CI | Recovery (base), Strain (daily), Sleep (base), HRV/RHR (base), ACWR | **Done** |
| 2 | iOS shell | SwiftUI app reading `GET /today`; macOS CI building unsigned `.ipa` for weekly sideloading | Mobile shell for Slice 1 metrics | **Done** |
| 3 | Local server & Tailscale access | FastAPI + SQLite as a run-on-login service on Joseph's computer; `tailscale serve` HTTPS to the MagicDNS name [33] (verify iOS ATS) with bearer auth; job runner with catch-up on wake; timezone `America/Chicago`; in-app profile settings for max HR, resting HR, sleep need; "last synced ..." timestamps + stale-data states in the app; local SQLite backups | Infra for all planned slices; profile calibration | **Done** |
| 4 | Google Health core import | Google OAuth 2.0 (GCP Testing mode, weekly re-auth with the sideload) + sync at 07:00 and every 2 hours daytime (while the computer is awake; catch up on wake) pulling sleep, RHR, HRV, resp. rate, SpO2, skin temp, steps/AZM, workouts, 1-sec HR; per-activity Strain | HRV, RHR, Resp. rate, SpO2, Skin temp, Steps/AZM, Workouts, Activity Strain | **Done** *(scheduled sync in open PR)* |
| 5 | Sleep detail & vitals | Store/render sleep stages, sleep debt/need, consistency, bedtime coach, unified Readiness view, out-of-range vitals alerts | Sleep (full), Readiness score, Vitals alerts (SpO2/temp/resp.) | **Done** |
| 6 | Coach feed & memory | Claude Haiku 5.5 (`claude-haiku-5-5`) coach + persistent memory/plan tables writing insights & plan changes to SQLite; `GET /feed`, Q&A endpoint, iOS Coach tab; budget guard (SQLite usage ledger, $5/month hard cap, 20 calls/day, prompts under 100K tokens, "coach paused: budget reached" card) — see §7 item 7 | AI coach (in-app feed + memory + Q&A) | **Done** |
| 7 | Journal & behavior impact | Daily habit check-in UI/API + statistical Recovery/Sleep impact correlation engine | Journal / behaviors & impact | **Done** |
| 8 | Rubric evals (CI + app) | Fixed 30-scenario dataset & rubric grader running in CI via the Batch API (max 20 runs/month); CI uploads results + token usage as an artifact that the local backend pulls into SQLite (counted toward the $5 cap); `GET /evals` and display in iOS app | AI coach quality & safety verification | **Planned** |
| 9 | Trends & weekly/monthly reports | W/M/6M charts, weekly Target Cardio Load, VO2 max import/trends, automated weekly & monthly performance reports + Coach summary | Weekly/Monthly assessments, Cardio Load target, VO2 max, AZM/Workout trends | **In progress (PR open)** |
| 10 | Stress proxy & breathwork | Non-exercise daytime HR-elevation stress timeline from 1-sec HR + guided breathwork timer | Stress monitor (derived proxy) | **Planned** |
| 11 | Strength & nutrition/weight | Manual sets/reps/weight logger (volume + HR strain) + Google Health read/write sync for nutrition, water, weight/body fat | Strength trainer (manual), Nutrition / water / weight | **Planned** |
| 12 | Healthspan index | Multi-month heuristic longevity / pace-of-aging composite from VO2 max, RHR, HRV, sleep, AZM, strength | Healthspan / pace of aging (heuristic) | **Planned** |
| 13 | Clinical imports (read-only) | Viewer for Google Health `irregular-rhythm-notification` + manual/CSV/PDF blood-test biomarker import for Coach | IRN (import), Advanced Labs (manual import) | **Planned** |
| 14 | Cycle & pregnancy module | Local-only toggleable cycle/pregnancy tracker & baseline adjustment (cannot import from Google Health API) | Women's health, Pregnancy | **Optional / Deferred** |
| 15 | Strava import | Optional Strava workout ingestion into `workouts` if Google Health leaves gaps | Workouts (fallback source) | **Parked** |
| 16 | HealthKit spike | Test whether a free-Apple-ID sideload keeps the HealthKit entitlement; drop HealthKit if it fails (never use the paid Apple Developer Program) | Optional iPhone data source | **Optional / Gated** |

## 6. Hard Constraints

- **Free Apple ID weekly sideload (7-day expiry):** Re-signed weekly with a free Apple ID. Never require or sign up for the paid Apple Developer Program; any feature that needs it (APNs push [29], HealthKit if the Slice 16 spike fails) is dropped. Coaching updates live in an **in-app Coach/Insights feed** fetched via API on app open/refresh.
- **No paid hosting:** The backend runs on Joseph's own computer and is reached only over the free Tailscale Personal plan [32]. Jobs run only while the computer is awake; the app must show "last synced ..." and handle stale data gracefully.
- **Coach AI budget:** Hard cap about $5/month total for coach + evals, enforced in code (see §7 item 7).
- **Google Health OAuth in GCP Testing mode:** Refresh tokens expire every 7 days [28]; re-auth weekly alongside the sideload.
- **Strava is parked:** Do not integrate or depend on Strava unless Joseph explicitly unparks it.
- **Public repo — no committed secrets:** Never commit API keys, OAuth credentials/tokens, or personal health databases. Inject secrets exclusively via runtime environment variables and GitHub Actions secrets.
- **One PR per slice:** Every slice ships in its own pull request; Joseph reviews and merges. No direct pushes to `main`.
- **Stack & CI:** Backend uses Python 3.13, FastAPI, stdlib `sqlite3`, and `uv` (`uv sync --locked`, `uv run pytest`). GitHub Actions runs Python tests (and coach rubric evals in Slice 8) on `ubuntu-latest`, plus a macOS runner for building the unsigned `.ipa` once Slice 2 merges.
- **Single-user design:** Built strictly for Joseph Do (`user_profile.id = 1`); avoid multi-user tenancy overhead.

## 7. Decisions (Dec 1, 2026)

Joseph answered the open decisions in PR review:

1. **Wearable:** Joseph wears the **Google Fitbit Air** [30]: optical HR (2-second sampling), accelerometer + gyroscope, red/IR SpO2, device temperature sensor (skin temperature variation), and vibration motor; no display, on-device GPS, altimeter, NFC, or ECG. ECG is n/a. Irregular Rhythm Notifications are supported (optical, background, firmware 1.245.19+, region-limited) [31] and stay import-only. SpO2 and skin temperature availability varies by region.
2. **Hosting:** The backend runs on Joseph's own computer; no paid hosting. The iPhone reaches it through the free **Tailscale Personal** plan [32], at home and away. Serve HTTPS to the MagicDNS name with `tailscale serve`, which provisions TLS certificates automatically once HTTPS is enabled for the tailnet [33]. *To verify:* iOS App Transport Security may block plain `http://` to a Tailscale `100.x` IP or `*.ts.net` name (a public-style domain, not `.local`); `tailscale serve` HTTPS avoids any ATS exception, otherwise confirm `NSAllowsLocalNetworking` covers the `100.x` IP. Sync and coach jobs run only while the computer is awake and catch up on wake; the app shows "last synced ..." and handles stale data. Built in Slice 3.
3. **HealthKit:** Allowed only if it works with a free Apple ID. Hard gate: never require or sign up for the paid Apple Developer Program. If the Slice 16 spike fails, HealthKit is dropped.
4. **Google Health API access:** Single-user GCP app in OAuth "Testing" mode (cap 100 test users [27]); the 7-day refresh-token expiry [28] is accepted, with weekly re-auth paired with the weekly sideload. Joseph has used this access successfully before. Public verification (annual CASA audit [27]) is not pursued.
5. **Data sync cadence:** Pull at 07:00 `America/Chicago` plus every 2 hours daytime, with manual pull via API (upgradable to webhooks later). Runs only while the computer is awake; a missed run catches up on wake.
6. **Coach feed refresh cadence (pull-only, no push):** Daily morning brief after the 07:00 sync plus post-workout/plan-change cards; the iPhone app pulls `GET /feed` on open and pull-to-refresh. Generation runs only while the computer is awake and catches up on wake.
7. **Coach model & cost cap:** **Claude Haiku 5.5** (`claude-haiku-5-5`), the cheapest capable Claude model. Pricing [34]: $0.10 / MTok input and $0.50 / MTok output for prompts up to 100K tokens (5x above 100K, so every prompt stays under 100K); cache reads $0.01 / MTok; Batch API 50% off. Hard cap: about **$5/month total** for coach + evals.
   - *Coach estimate (per day; output includes thinking tokens):* 1 morning brief (20K in / 4K out) + 1 post-workout or plan card (10K / 2K) + 3 Q&A (15K / 2K each) = 5 calls, 75K input, 12K output. Per 30-day month: 2.25M x $0.10 = $0.23 input + 0.36M x $0.50 = $0.18 output = **about $0.41**.
   - *Eval estimate (per CI run):* 30 fixed scenarios x (coach call 15K / 2K + grader call 20K / 1K) = 1.05M input, 90K output = $0.105 + $0.045 = $0.15, halved by the Batch API to **$0.075**. At most 20 runs/month = **$1.50**.
   - *Total:* about **$1.91/month** (no prompt-cache savings assumed), leaving about $3 of headroom.
   - *Enforcement:* (a) a SQLite usage ledger records cost from each API response's token usage (coach calls directly, eval runs when their results are pulled in); once month-to-date spend (calendar month, `America/Chicago`) reaches $5, the backend stops calling Claude and posts a **"coach paused: budget reached"** feed card. (b) Daily ceiling of **20 coach calls** (4x the estimate; at about 30K in / 4K out per call that is $0.10/day, $3/month worst case, still under $5 with evals). (c) Every prompt is checked to stay under 100K tokens (target 30K or less) and output capped with `max_tokens`. (d) Evals use the Batch API, the fixed 30-scenario set, and at most 20 runs/month (PRs touching coach code + manual dispatch).
8. **History & coach memory retention:** Keep all raw SQLite rows indefinitely; give the coach a rolling 30–60 day metric window plus structured memory (goals, active plan, injuries/constraints, last 14 days of coach notes).
9. **Timezone & profile calibration:** Timezone is `America/Chicago` (Dallas, Texas). Real `max_hr_bpm` / `default_rhr_bpm` / `default_sleep_need_min` replace the placeholders (`190`, `55.0`, `480`) through the in-app profile settings added in Slice 3, before Slice 4 import makes scores real.
10. **Cut list:** Permanently cut Blood Pressure PPG estimation, Community/Teams, and wrist Smart Alarm. ECG is n/a (no sensor on Fitbit Air). IRN and blood labs stay import-only. Slice 14 (Cycle/Pregnancy) stays deferred unless requested.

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
30. Google Store — Google Fitbit Air tech specs: https://store.google.com/us/product/google_fitbit_air_specs?hl=en-US
31. Google Health Help — Irregular rhythm notifications (Fitbit Air support): https://support.google.com/googlehealth/answer/14236719?hl=en
32. Tailscale — Pricing (Personal plan, free): https://tailscale.com/pricing
33. Tailscale Docs — Tailscale Serve (automatic HTTPS certificates): https://tailscale.com/kb/1312/serve
34. Anthropic — Claude API pricing: https://platform.claude.com/docs/en/about-claude/pricing
35. Google Health API — RPC v4 reference (`ActiveZoneMinutes` is 1/min fat burn, 2/min cardio & peak; `ActiveZoneMinutesRollupValue.sum_in_*_heart_zone` are already-weighted zone AZM): https://developers.google.com/health/reference/rpc/google.devicesandservices.health.v4
