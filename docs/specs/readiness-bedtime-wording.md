# Readiness & Bedtime Coach Wording (`readiness-bedtime-wording`)

**Product:** Fitbit Air (personal WHOOP + Google Health replacement for Joseph Do)
**Stack:** Python 3.13, FastAPI, Pydantic, `pytest`, `uv` (backend); Swift 5 / SwiftUI / XCTest, iOS 17+ (iPhone app, compiled and tested in macOS CI)
**Source of Truth:** `docs/ARCHITECTURE.md` (§1, §4, §5, §6), `docs/specs/slice-05-sleep-vitals.md`
**Branch:** `feature/readiness-bedtime-wording`

---

## Goal

Fix two awkward user-facing strings on the Slice 5 Readiness & Sleep screens so both read naturally and match the formatting already used across the iPhone cards—without changing any scoring math, SQLite schema, or structured numeric/time API fields:

1. **Readiness breakdown line (Problem 1):** Replace `"Recovery 63 − 25 pt sleep debt"` with plain English: `"Recovery 63, minus 25 pts for sleep debt"` (singular `"1 pt"`, and `"Recovery <R>"` with no penalty clause when the penalty is `0` or absent).
2. **Bedtime coach rationale (Problem 2):** Replace 24-hour clock times and raw minute counts (e.g., `"Aim for 20:35 to get 574 min of sleep before your usual 06:40 wake time, helping pay down 315 min of 7-day sleep debt."`) with 12-hour `AM`/`PM` clock times and `h`/`m` durations matching the Sleep cards verbatim (e.g., `"Aim for 8:35 PM to get 9h 34m of sleep before your usual 6:40 AM wake time, helping pay down 5h 15m of 7-day sleep debt."`).

### Why this is needed

1. **Problem 1 (`ios/FitbitAir/VitalsView.swift`, lines 124–129):**
   - `ReadinessCard.breakdown(_:)` currently builds `"Recovery \(recovery) − \(penalty) pt sleep debt"` using the Unicode minus sign `−` (U+2212) and singular `"pt"` for all penalties, which reads ambiguously like an inline arithmetic expression or dash rather than a plain-English explanation.
   - When `debtPenalty` is `0` or `nil`, it currently falls back to `"No sleep debt penalty"` without showing the base Recovery score at all.
   - Because `ReadinessCard` is a `private struct`, `breakdown(_:)` is not unit-tested in `FitbitAirTests`.
   - The backend (`GET /readiness`, `src/fitbit_air/sleep_detail.py:score_readiness`, `src/fitbit_air/sleep_vitals_models.py:ReadinessOut`) emits purely structured fields (`value`, `zone`, `recovery_score`, `recovery_zone`, `sleep_debt_min`, `debt_penalty`, `status`, `detail`) and contains **no** readiness breakdown sentence.

2. **Problem 2 (`src/fitbit_air/sleep_detail.py`, lines 702–726):**
   - `suggest_bedtime(...)` interpolates `format_clock_hhmm(...)` (`"20:35"`, `"06:40"`, hardcoded `"07:00"`) and raw integer minutes (`"{target_sleep_min} min"`, `"{sleep_debt_min} min"`, `"+30 min"`) directly into `BedtimeCoachResult.rationale`, which `GET /sleep` serializes as `bedtime_coach.rationale`.
   - Meanwhile, the iOS Sleep cards (`ios/FitbitAir/SleepDetailView.swift`) display every structured time and duration directly above that rationale using `SleepVitalsFormatting.formatClockTime(_:)` (`ios/FitbitAir/SleepVitalsModels.swift:358-374`, e.g., `"8:35 PM"`, `"6:40 AM"`) and `SleepVitalsFormatting.formatMinutes(_:)` (`ios/FitbitAir/SleepVitalsModels.swift:349-354`, e.g., `"9h 34m"`, `"5h 15m"`, `"7h 0m"`, `"45m"`).
   - `BedtimeCoachCard` (`ios/FitbitAir/SleepDetailView.swift:270-275`) renders `coach.rationale` verbatim via `Text(rationale)`, producing a jarring mismatch inside the same card (`Bedtime: 8:35 PM`, `Target sleep: 9h 34m`, followed by `"Aim for 20:35 to get 574 min of sleep..."`).

---

## Design & Contract

### Layout

```text
docs/specs/readiness-bedtime-wording.md              # This spec
src/fitbit_air/
  sleep_detail.py                                    # Add format_clock_12h & format_duration_hm; use them in suggest_bedtime() rationale
ios/FitbitAir/
  SleepVitalsModels.swift                            # Add SleepVitalsFormatting.formatReadinessBreakdown(recoveryScore:debtPenalty:)
  VitalsView.swift                                   # ReadinessCard calls SleepVitalsFormatting.formatReadinessBreakdown; remove private breakdown(_:)
tests/
  test_sleep_detail_scoring.py                       # Unit tests for format_clock_12h, format_duration_hm, and all 4 suggest_bedtime rationales
  test_sleep_vitals_api.py                           # Update EXPECTED_SLEEP rationale; assert exact GET /sleep rationale sentences across branches
ios/FitbitAirTests/
  Fixtures/sleep_detail_ok.json                      # Sync bedtime_coach.rationale with updated server output (structured fields unchanged)
  Fixtures/sleep_detail_missing.json                 # Sync bedtime_coach.rationale with updated server output (structured fields unchanged)
  Slice05Tests.swift                                 # Unit tests for formatReadinessBreakdown, fixture rationale assertions, and formatter edge cases
```

**Explicitly untouched:** `src/fitbit_air/scoring.py`, `src/fitbit_air/api.py`, `src/fitbit_air/models.py`, `src/fitbit_air/sleep_vitals_models.py`, `src/fitbit_air/sleep_vitals_api.py`, `src/fitbit_air/sleep_vitals_db.py`, `src/fitbit_air/db.py`, `src/fitbit_air/migrations/`, `src/fitbit_air/seed.py`, `src/fitbit_air/jobs.py`, `src/fitbit_air/google_health_sync.py`, `src/fitbit_air/coach_service.py`, `ios/FitbitAir/SleepDetailView.swift`, `ios/FitbitAir/TodayView.swift`, `ios/FitbitAir/CoachView.swift`, `ios/FitbitAirTests/Fixtures/readiness_ok.json`, `ios/FitbitAirTests/Fixtures/readiness_insufficient_baseline.json`, `README.md`.

---

### Architectural Choice: Single Source of Truth & API Compatibility

Each wording bug is fixed **strictly at its existing source**, with zero sentence duplication across Python and Swift and zero breaking changes to structured API fields:

1. **Problem 1 (Readiness breakdown) -> Fixed in iOS (`SleepVitalsModels.swift` + `VitalsView.swift`) only:**
   - **Why iOS is the single source:** `VitalsView.swift` is already the only place this subtitle exists; `GET /readiness` (`ReadinessOut`) has no breakdown string field, matching `TodayView.swift` (which formats compact subtitles like `"TRIMP 123.4"` and `"Acute 10.0 / Chronic 9.5"` client-side from structured server numbers).
   - **Why NOT add a server `breakdown` field on `GET /readiness`:** Because `VitalsView.swift` currently hardcodes `"Recovery \(recovery) − \(penalty) pt sleep debt"`, fixing Problem 1 on the iPhone requires an iOS edit regardless. Adding a new server field would either leave older servers returning `nil` (requiring a duplicate Swift fallback formatter—violating single-formatter discipline) or break backward compatibility and `EXPECTED_READINESS` schema stability for no benefit.
   - Moving the pure logic out of `private struct ReadinessCard` into `SleepVitalsFormatting.formatReadinessBreakdown(recoveryScore:debtPenalty:)` keeps all Slice 5 client display formatters together in one testable namespace (`SleepVitalsFormatting`) with a single implementation.

2. **Problem 2 (Bedtime coach rationale) -> Fixed on the server (`src/fitbit_air/sleep_detail.py`) only:**
   - **Why the server is the single source:** `suggest_bedtime(...)` already owns the 4-branch rationale precedence logic and emits `bedtime_coach.rationale`, while `BedtimeCoachCard` (`ios/FitbitAir/SleepDetailView.swift:270-275`) already renders `Text(rationale)` verbatim without touching it.
   - **Why NOT rewrite or rebuild `rationale` in iOS:** Rebuilding the sentence in Swift would duplicate all 4 branching rules across Python and Swift while leaving `GET /sleep` (used by `curl`, API tests, and future clients) returning raw 24-hour times and minute counts. Regex-rewriting `rationale` in iOS would be brittle and still leave the API string broken.
   - `SleepDetailView.swift` requires **zero** code edits. Note that `SleepVitalsFormatting.formatClockTime(_:)` and `SleepVitalsFormatting.formatMinutes(_:)` in `ios/FitbitAir/SleepVitalsModels.swift` remain the sole formatters for the structured numeric/`HH:MM` card rows (`Bedtime`, `Wake`, `Target sleep`, `Time in bed`, `Asleep`, `In bed`, `7-day sleep debt`, `Typical bedtime`, `Typical wake time`); the server helpers `format_clock_12h` and `format_duration_hm` follow their exact rules so prose and cards always agree.

#### API Surface Impact

| Endpoint | Affected field(s) | Unchanged structured fields |
| --- | --- | --- |
| `GET /sleep` | **`bedtime_coach.rationale`** (string content only) | `bedtime_coach.suggested_bedtime` (`"HH:MM"` 24h), `bedtime_coach.target_wake_time` (`"HH:MM"` 24h), `bedtime_coach.target_sleep_min` (int), `bedtime_coach.target_in_bed_min` (int), `bedtime_coach.basis`, `bedtime_coach.status`, `bedtime_coach.detail`; `consistency.typical_bedtime` & `typical_wake_time` (`"HH:MM"` 24h); `duration.start_time` & `end_time` (ISO-8601 UTC); all `*_min`, `*_pct`, and `*_sd_min` fields |
| `GET /readiness` | **None** (zero schema or value changes) | All 8 `readiness.*` fields (`value`, `zone`, `recovery_score`, `recovery_zone`, `sleep_debt_min`, `debt_penalty`, `status`, `detail`) |
| `GET /vitals`, `GET /today` | **None** | Completely unchanged |

---

### 1. Server Display Formatters & Bedtime Coach Rationale (`src/fitbit_air/sleep_detail.py`)

`sleep_detail.py` must remain pure (stdlib + `fitbit_air.scoring` only; zero new imports, zero I/O, preserving `test_sleep_detail_is_pure_stdlib_plus_scoring`).

#### 1a. `format_clock_12h(minutes_from_midnight: float) -> str`

Place alongside `format_clock_hhmm(minutes_from_midnight: float) -> str` (currently lines 375–377):

```python
def format_clock_12h(minutes_from_midnight: float) -> str:
    """Format minutes after local midnight as 12-hour clock time (e.g. '8:35 PM')."""
    total = round(minutes_from_midnight) % 1440
    hour24, minute = divmod(total, 60)
    hour12 = 12 if hour24 % 12 == 0 else hour24 % 12
    suffix = "AM" if hour24 < 12 else "PM"
    return f"{hour12}:{minute:02d} {suffix}"
```

Exact format rules (matching `SleepVitalsFormatting.formatClockTime(_:)` in `ios/FitbitAir/SleepVitalsModels.swift:358-374` verbatim):
- Wraps and rounds via `round(minutes_from_midnight) % 1440` identically to `format_clock_hhmm`, so `format_clock_12h(m)` always equals `SleepVitalsFormatting.formatClockTime(format_clock_hhmm(m))`.
- 12-hour clock (`1`–`12`), **no leading zero** on the hour (`"6:40 AM"`, `"8:35 PM"`, `"12:05 AM"`).
- Two-digit zero-padded minutes (`00`–`59`).
- Single ASCII space (`" "`, U+0020) followed by uppercase `"AM"` (`hour24 < 12`) or `"PM"` (`hour24 >= 12`).
- Midnight (`0` / `1440`) -> `"12:00 AM"`; `5` -> `"12:05 AM"`; noon (`720`) -> `"12:00 PM"`; `725` -> `"12:05 PM"`.

| `minutes_from_midnight` | `format_clock_hhmm` (unchanged) | `format_clock_12h` | Matches `SleepVitalsFormatting.formatClockTime` |
| ---: | --- | --- | --- |
| `0` | `"00:00"` | `"12:00 AM"` | Yes |
| `5` | `"00:05"` | `"12:05 AM"` | Yes |
| `59` | `"00:59"` | `"12:59 AM"` | Yes |
| `60` | `"01:00"` | `"1:00 AM"` | Yes |
| `400` | `"06:40"` | `"6:40 AM"` | Yes |
| `420` | `"07:00"` | `"7:00 AM"` | Yes |
| `719` | `"11:59"` | `"11:59 AM"` | Yes |
| `720` | `"12:00"` | `"12:00 PM"` | Yes |
| `725` | `"12:05"` | `"12:05 PM"` | Yes |
| `780` | `"13:00"` | `"1:00 PM"` | Yes |
| `1235` | `"20:35"` | `"8:35 PM"` | Yes |
| `1300` | `"21:40"` | `"9:40 PM"` | Yes |
| `1439` | `"23:59"` | `"11:59 PM"` | Yes |
| `1440` | `"00:00"` | `"12:00 AM"` | Yes |
| `-90.0` | `"22:30"` | `"10:30 PM"` | Yes |
| `419.6` | `"07:00"` | `"7:00 AM"` | Yes |

#### 1b. `format_duration_hm(minutes: int | float) -> str`

Place immediately below `format_clock_12h`:

```python
def format_duration_hm(minutes: int | float) -> str:
    """Format a duration in minutes as 'Xh Ym' or 'Ym', matching iOS SleepVitalsFormatting.formatMinutes."""
    total = max(0, round(minutes))
    hours, rest = divmod(total, 60)
    return f"{hours}h {rest}m" if hours > 0 else f"{rest}m"
```

> **Exact parity note on whole hours (`minutes % 60 == 0`):** Inspection of `SleepVitalsFormatting.formatMinutes(_:)` in `ios/FitbitAir/SleepVitalsModels.swift:348-354` (`return hours > 0 ? "\(hours)h \(rest)m" : "\(rest)m"`) and its pinned test in `ios/FitbitAirTests/Slice05Tests.swift:324-329` (`XCTAssertEqual(SleepVitalsFormatting.formatMinutes(420), "7h 0m")`) confirms that the iOS Sleep cards (`SleepSummaryCard`, `SleepStagesCard`, `SleepNeedDebtCard`, and the `Target sleep` / `Time in bed` rows directly above `rationale` in `BedtimeCoachCard` in `ios/FitbitAir/SleepDetailView.swift`) **emit `"Xh 0m"` when minutes are `0`** (e.g., `60 -> "1h 0m"`, `120 -> "2h 0m"`, `420 -> "7h 0m"`, `480 -> "8h 0m"`, `540 -> "9h 0m"`), and omit hours only when `< 60` (`45 -> "45m"`, `0 -> "0m"`), with unpadded minutes (`125 -> "2h 5m"`). `format_duration_hm` matches `SleepVitalsFormatting.formatMinutes(_:)` **verbatim** rather than dropping `0m` (so `60 -> "1h 0m"`, not `"1h"`), ensuring card rows and rationale prose match identically without breaking existing Slice 5 iOS formatting or `testFormatMinutes`.

Exact format rules:
- Clamps negative inputs to `0` (`max(0, round(minutes))`), matching Swift `max(0, minutes)`.
- When `total < 60`: `"{rest}m"` (e.g., `0 -> "0m"`, `30 -> "30m"`, `45 -> "45m"`, `59 -> "59m"`).
- When `total >= 60`: `"{hours}h {rest}m"` with a single ASCII space between `h` and `{rest}m` and **no** leading zero on `{rest}` (e.g., `60 -> "1h 0m"`, `125 -> "2h 5m"`, `315 -> "5h 15m"`, `480 -> "8h 0m"`, `574 -> "9h 34m"`).

| `minutes` | `format_duration_hm` | Matches `SleepVitalsFormatting.formatMinutes` |
| ---: | --- | --- |
| `-5` | `"0m"` | Yes |
| `0` | `"0m"` | Yes |
| `30` | `"30m"` | Yes |
| `45` | `"45m"` | Yes |
| `59` | `"59m"` | Yes |
| `60` | `"1h 0m"` | Yes |
| `120` | `"2h 0m"` | Yes |
| `125` | `"2h 5m"` | Yes |
| `300` | `"5h 0m"` | Yes |
| `315` | `"5h 15m"` | Yes |
| `420` | `"7h 0m"` | Yes |
| `480` | `"8h 0m"` | Yes |
| `530` | `"8h 50m"` | Yes |
| `540` | `"9h 0m"` | Yes |
| `574` | `"9h 34m"` | Yes |

#### 1c. `suggest_bedtime(...)` Rationale Templates (`src/fitbit_air/sleep_detail.py`, lines 702–726)

All calculations, rounding (`BEDTIME_ROUNDING_STEP_MIN = 5`), caps (`MAX_TARGET_IN_BED_MIN = 720`), guards (`invalid_data`), branch precedence order, and structured output fields (`suggested_bedtime = format_clock_hhmm(bed_rounded)`, `target_wake_time = format_clock_hhmm(wake_rounded)`, `target_sleep_min`, `target_in_bed_min`, `basis`, `status`, `detail`) remain **100% unchanged**.

Compute display strings once from the already-computed integers:

```python
bed_label = format_clock_12h(bed_rounded)
wake_label = format_clock_12h(wake_rounded)
sleep_label = format_duration_hm(target_sleep_min)
buffer_label = format_duration_hm(IN_BED_BUFFER_MIN)
```

Exact rationale templates (strictly in existing precedence order):

1. **`basis == "default_schedule"`:**
   ```python
   rationale = (
       f"Using a default {wake_label} wake time and {sleep_label} sleep need "
       f"(+{buffer_label} wind-down). Log at least 4 nights with sleep times to personalize."
   )
   ```
   - Example (`base=480, rec=None, wake=None, nights=0`):
     `"Using a default 7:00 AM wake time and 8h 0m sleep need (+30m wind-down). Log at least 4 nights with sleep times to personalize."`

2. **`basis == "personalized"` and `consistency_score is not None and consistency_score < 70`:**
   ```python
   rationale = (
       f"Aim for {bed_label} to get {sleep_label} of sleep before your "
       f"usual {wake_label} wake time. Holding this bedtime will improve your "
       f"weekly consistency ({consistency_score}/100)."
   )
   ```
   - Example (`base=480, rec=500, wake=420.0, nights=5, consistency=65, debt=300`):
     `"Aim for 10:10 PM to get 8h 20m of sleep before your usual 7:00 AM wake time. Holding this bedtime will improve your weekly consistency (65/100)."`

3. **`basis == "personalized"` and `sleep_debt_min is not None and sleep_debt_min >= 60`:**
   ```python
   debt_label = format_duration_hm(sleep_debt_min)
   rationale = (
       f"Aim for {bed_label} to get {sleep_label} of sleep before your "
       f"usual {wake_label} wake time, helping pay down {debt_label} of "
       "7-day sleep debt."
   )
   ```
   - Prompt example (`base=480, rec=574, wake=400.0, nights=7, consistency=80, debt=315` -> `suggested_bedtime="20:35"`, `target_wake_time="06:40"`):
     `"Aim for 8:35 PM to get 9h 34m of sleep before your usual 6:40 AM wake time, helping pay down 5h 15m of 7-day sleep debt."`
   - Worked API example (`sleep_detail_ok.json` / `EXPECTED_SLEEP`: `21:40`, `530`, `07:00`, `debt=120`):
     `"Aim for 9:40 PM to get 8h 50m of sleep before your usual 7:00 AM wake time, helping pay down 2h 0m of 7-day sleep debt."`
   - Worked scoring example (`21:00`, `555`, `06:45`, `debt=300`):
     `"Aim for 9:00 PM to get 9h 15m of sleep before your usual 6:45 AM wake time, helping pay down 5h 0m of 7-day sleep debt."`

4. **`basis == "personalized"` (otherwise):**
   ```python
   rationale = (
       f"Aim for {bed_label} to get {sleep_label} of sleep before your "
       f"usual {wake_label} wake time."
   )
   ```
   - Worked scoring example (`22:10`, `500`, `07:00`, `consistency=85`, `debt=0`):
     `"Aim for 10:10 PM to get 8h 20m of sleep before your usual 7:00 AM wake time."`
   - Late-wake midnight-wrap example (`00:30`, `480`, `09:00`, `consistency=75`, `debt=0`):
     `"Aim for 12:30 AM to get 8h 0m of sleep before your usual 9:00 AM wake time."`

---

### 2. Readiness Breakdown Formatter (`ios/FitbitAir/SleepVitalsModels.swift`)

Add a single pure formatting helper to `enum SleepVitalsFormatting` (keeping `formatMinutes(_:)`, `formatClockTime(_:)`, and `formatSignedDelta(_:unit:)` untouched):

```swift
/// Plain-English Readiness breakdown subtitle:
/// - `recoveryScore: 63, debtPenalty: 25` -> `"Recovery 63, minus 25 pts for sleep debt"`
/// - `recoveryScore: 72, debtPenalty: 1`  -> `"Recovery 72, minus 1 pt for sleep debt"`
/// - `recoveryScore: 80, debtPenalty: 0`  -> `"Recovery 80"`
/// - `recoveryScore: 80, debtPenalty: nil` -> `"Recovery 80"`
/// - `recoveryScore: nil, debtPenalty: ...` -> `nil`
static func formatReadinessBreakdown(recoveryScore: Int?, debtPenalty: Int?) -> String? {
    guard let recovery = recoveryScore else {
        return nil
    }
    guard let penalty = debtPenalty, penalty > 0 else {
        return "Recovery \(recovery)"
    }
    let unit = penalty == 1 ? "pt" : "pts"
    return "Recovery \(recovery), minus \(penalty) \(unit) for sleep debt"
}
```

Exact rules:
- Uses the plain English word `"minus"`—never `-`, `–`, or `−` (U+2212).
- Singular `"1 pt"` when `debtPenalty == 1`; plural `"\(penalty) pts"` when `debtPenalty > 1`.
- When `debtPenalty` is `0`, negative (defensive), or `nil`: emits `"Recovery \(recovery)"` with **no** penalty clause.
- When `recoveryScore` is `nil` (defensive; `score_readiness` always populates `recovery_score` when `status == "ok"`): returns `nil` so the view omits the subtitle cleanly.

| `recoveryScore` | `debtPenalty` | `formatReadinessBreakdown` output |
| ---: | ---: | --- |
| `63` | `25` | `"Recovery 63, minus 25 pts for sleep debt"` |
| `80` | `5` | `"Recovery 80, minus 5 pts for sleep debt"` |
| `72` | `1` | `"Recovery 72, minus 1 pt for sleep debt"` |
| `80` | `0` | `"Recovery 80"` |
| `80` | `nil` | `"Recovery 80"` |
| `80` | `-3` | `"Recovery 80"` |
| `nil` | `5` | `nil` |
| `nil` | `nil` | `nil` |

---

### 3. Readiness Card Update (`ios/FitbitAir/VitalsView.swift`)

In `private struct ReadinessCard` (currently lines 100–138):
- Replace `Text(Self.breakdown(readiness))` with:
  ```swift
  if let breakdown = SleepVitalsFormatting.formatReadinessBreakdown(
      recoveryScore: readiness.recoveryScore,
      debtPenalty: readiness.debtPenalty
  ) {
      Text(breakdown)
          .font(.subheadline)
          .foregroundStyle(.secondary)
          .fixedSize(horizontal: false, vertical: true)
  }
  ```
- Delete the now-obsolete `static func breakdown(_ readiness: ReadinessInfo) -> String` method (lines 124–129) so `SleepVitalsFormatting.formatReadinessBreakdown` is the single formatter in the codebase.
- `.fixedSize(horizontal: false, vertical: true)` ensures the slightly longer plain-English sentence wraps cleanly on narrow screens and larger Dynamic Type sizes without truncating.
- `ios/FitbitAir/SleepDetailView.swift` stays untouched (`BedtimeCoachCard` line 271 already displays `Text(rationale)` with `.fixedSize(horizontal: false, vertical: true)`).

---

### 4. Tests & Fixtures (`tests/`, `ios/FitbitAirTests/`)

#### 4a. Server Unit Tests (`tests/test_sleep_detail_scoring.py`)

1. **`test_format_clock_12h`:** Parametrized unit tests covering:
   - Midnight: `0 -> "12:00 AM"`, `1440 -> "12:00 AM"`
   - Just after midnight: `5 -> "12:05 AM"`, `59 -> "12:59 AM"`
   - Early morning (no leading zero): `60 -> "1:00 AM"`, `400 -> "6:40 AM"`, `420 -> "7:00 AM"`
   - Just before noon: `719 -> "11:59 AM"`
   - Noon & just after noon: `720 -> "12:00 PM"`, `725 -> "12:05 PM"`
   - Afternoon / evening (no leading zero): `780 -> "1:00 PM"`, `1235 -> "8:35 PM"`, `1300 -> "9:40 PM"`, `1439 -> "11:59 PM"`
   - Wraparound & float rounding: `-90.0 -> "10:30 PM"`, `419.6 -> "7:00 AM"`
2. **`test_format_duration_hm`:** Parametrized unit tests covering:
   - Under 1 hour: `0 -> "0m"`, `1 -> "1m"`, `30 -> "30m"`, `45 -> "45m"`, `59 -> "59m"`
   - Exact hours (matching iOS `formatMinutes`): `60 -> "1h 0m"`, `120 -> "2h 0m"`, `300 -> "5h 0m"`, `420 -> "7h 0m"`, `480 -> "8h 0m"`, `540 -> "9h 0m"`
   - Mixed hours & minutes (including single-digit minute without leading zero): `65 -> "1h 5m"`, `125 -> "2h 5m"`, `315 -> "5h 15m"`, `574 -> "9h 34m"`
   - Negative clamp: `-5 -> "0m"`
3. **`test_bedtime_coach_rationales`:** Update all 4 existing rationale assertions to the new format AND add:
   - The exact prompt case: `suggest_bedtime(480, 574, 400.0, 7, 80, 315)` -> `suggested_bedtime == "20:35"`, `target_wake_time == "06:40"`, `target_sleep_min == 574`, `rationale == "Aim for 8:35 PM to get 9h 34m of sleep before your usual 6:40 AM wake time, helping pay down 5h 15m of 7-day sleep debt."`
   - An after-midnight bedtime case: `suggest_bedtime(480, 480, 540.0, 4, 75, 0)` -> `suggested_bedtime == "00:30"`, `target_wake_time == "09:00"`, `rationale == "Aim for 12:30 AM to get 8h 0m of sleep before your usual 9:00 AM wake time."`
4. **Unchanged assertions:** `test_bedtime_coach_worked_examples`, `test_bedtime_coach_guards_and_cap`, `test_readiness_worked_examples`, and `test_sleep_detail_is_pure_stdlib_plus_scoring` remain unchanged and green.

#### 4b. API-Level Tests (`tests/test_sleep_vitals_api.py`)

1. **`EXPECTED_SLEEP` (`test_sleep_worked_example_payload`):** Update ONLY `EXPECTED_SLEEP["bedtime_coach"]["rationale"]` to:
   `"Aim for 9:40 PM to get 8h 50m of sleep before your usual 7:00 AM wake time, helping pay down 2h 0m of 7-day sleep debt."`
   Verify all structured fields (`suggested_bedtime == "21:40"`, `target_wake_time == "07:00"`, `target_sleep_min == 530`, `target_in_bed_min == 560`, `consistency.typical_bedtime == "00:00"`, `duration.start_time`/`end_time`, `need_and_debt.*_min`) stay unchanged.
2. **`test_empty_db_sleep`:** Assert exact `default_schedule` sentence on `GET /sleep`:
   `"Using a default 7:00 AM wake time and 8h 0m sleep need (+30m wind-down). Log at least 4 nights with sleep times to personalize."`
3. **Additional API-level branch assertions (`test_sleep_bedtime_coach_rationale_branches`):**
   - **Low-consistency personalized branch (`consistency < 70`):** Seed 4 nights with erratic bed/wake timestamps (480 min asleep / 480 need, 0 workouts, usual wake `07:00`, consistency `0`) and assert `GET /sleep` returns exact `rationale == "Aim for 10:30 PM to get 8h 0m of sleep before your usual 7:00 AM wake time. Holding this bedtime will improve your weekly consistency (0/100)."` with `suggested_bedtime == "22:30"` and `target_wake_time == "07:00"`.
   - **Plain personalized branch (zero/low debt, consistency `>= 70`):** Seed 4 consistent `23:00`–`07:00` nights (480 min asleep / 480 need, 0 workouts) and assert `GET /sleep` returns exact `rationale == "Aim for 10:30 PM to get 8h 0m of sleep before your usual 7:00 AM wake time."` with `suggested_bedtime == "22:30"` and `target_wake_time == "07:00"`.
4. **`EXPECTED_READINESS` (`test_readiness_worked_example_payload`):** Completely untouched, proving `GET /readiness` schema and math do not change.

#### 4c. iOS Fixtures & XCTests (`ios/FitbitAirTests/`)

Because Problem 1 modifies `ios/FitbitAir/SleepVitalsModels.swift` and `ios/FitbitAir/VitalsView.swift`, iOS tests and fixtures are updated as well:

1. **Fixtures (`ios/FitbitAirTests/Fixtures/`):**
   - `sleep_detail_ok.json` line 63: update `"rationale"` to `"Aim for 9:40 PM to get 8h 50m of sleep before your usual 7:00 AM wake time, helping pay down 2h 0m of 7-day sleep debt."` (all other fields untouched).
   - `sleep_detail_missing.json` line 63: update `"rationale"` to `"Using a default 7:00 AM wake time and 8h 0m sleep need (+30m wind-down). Log at least 4 nights with sleep times to personalize."` (all other fields untouched).
2. **`ios/FitbitAirTests/Slice05Tests.swift`:**
   - In `Slice05DecodingTests.testSleepDetailOKFixture` and `testSleepDetailMissingFixture`: assert the decoded `sleep.bedtimeCoach.rationale` matches the updated fixture sentences while keeping existing structured assertions (`suggestedBedtime`, `targetWakeTime`, `targetInBedMin`, etc.) intact.
   - In `Slice05EndpointAndFormattingTests`:
     - Add `testFormatReadinessBreakdown()` asserting all 8 rows of the Section 2 table (including `63 / 25 -> "Recovery 63, minus 25 pts for sleep debt"`, `80 / 5 -> "Recovery 80, minus 5 pts for sleep debt"`, `72 / 1 -> "Recovery 72, minus 1 pt for sleep debt"`, `80 / 0 -> "Recovery 80"`, `80 / nil -> "Recovery 80"`, `80 / -3 -> "Recovery 80"`, `nil / 5 -> nil`, `nil / nil -> nil`).
     - Extend `testFormatClockTime()` with `"12:00" -> "12:00 PM"`, `"00:05" -> "12:05 AM"`, `"20:35" -> "8:35 PM"`, `"06:40" -> "6:40 AM"`.
     - Extend `testFormatMinutes()` with `59 -> "59m"`, `60 -> "1h 0m"`, `125 -> "2h 5m"`, `315 -> "5h 15m"`, `574 -> "9h 34m"` (keeping existing `420 -> "7h 0m"`, `465 -> "7h 45m"`, `45 -> "45m"`, `0 -> "0m"`).
3. **CI / Environment Note:** Linux dev/CI environments cannot run `xcodebuild` or compile SwiftUI/XCTest. All Swift code compiles and `FitbitAirTests` executes **only in GitHub Actions macOS CI** (`.github/workflows/ios.yml` on `macos-15`, which runs automatically on PRs touching `ios/**`). All Swift changes must be valid Swift 5 / iOS 17+ and verified green in the macOS `iOS / build` check on the PR.

---

## Out of Scope

- Scheduled Google Health sync (`feature/scheduled-sync`, LaunchAgent / `JobRunner` registration).
- Coach keyboard dismiss fix (PR #8).
- Any scoring math changes (`scoring.py`, `score_readiness`, `score_sleep_need_and_debt`, `score_sleep_consistency`, `suggest_bedtime` rounding/caps/thresholds).
- Changing `SleepVitalsFormatting.formatMinutes(_:)` whole-hour formatting (cards stay `"Xh 0m"`, e.g., `"7h 0m"`, `"8h 0m"`).
- Changing any structured API field names, types, or encodings (`"HH:MM"` 24h strings, integer minutes, ISO-8601 UTC timestamps, or `GET /readiness` schema).
- SQLite migrations, seed data changes, or Claude coach prompt changes.

---

## Acceptance Checklist

Every item below must be verified by an independent reviewer against the diff before approval:

1. [ ] **Server 12-hour clock formatter (`src/fitbit_air/sleep_detail.py`):** `format_clock_12h(minutes_from_midnight)` formats 12-hour times with no leading hour zero, 2-digit zero-padded minutes, and a single space before `AM`/`PM` (matching `SleepVitalsFormatting.formatClockTime` in `ios/FitbitAir/SleepVitalsModels.swift`), handling midnight (`0` / `1440` -> `"12:00 AM"`), `5` -> `"12:05 AM"`, noon (`720` -> `"12:00 PM"`), `400` -> `"6:40 AM"`, `1235` -> `"8:35 PM"`, and negative wraparound (`-90.0` -> `"10:30 PM"`).
2. [ ] **Server duration formatter (`src/fitbit_air/sleep_detail.py`):** `format_duration_hm(minutes)` matches `SleepVitalsFormatting.formatMinutes` in `ios/FitbitAir/SleepVitalsModels.swift` verbatim: `0 -> "0m"`, `45 -> "45m"`, `59 -> "59m"`, `60 -> "1h 0m"`, `125 -> "2h 5m"`, `315 -> "5h 15m"`, `420 -> "7h 0m"`, `480 -> "8h 0m"`, `574 -> "9h 34m"`, and negative clamp (`-5 -> "0m"`).
3. [ ] **All 4 `suggest_bedtime(...)` rationale branches updated (`src/fitbit_air/sleep_detail.py`):** No 24-hour clock times (`"07:00"`, `"20:35"`) or raw `"min"` durations remain in any `rationale` branch (`default_schedule`, low consistency, sleep debt `>= 60`, and plain personalized). The prompt example (`480, 574, 400.0, 7, 80, 315`) yields `"Aim for 8:35 PM to get 9h 34m of sleep before your usual 6:40 AM wake time, helping pay down 5h 15m of 7-day sleep debt."`.
4. [ ] **Structured API fields & scoring math unchanged:** `bedtime_coach.suggested_bedtime`, `bedtime_coach.target_wake_time`, `bedtime_coach.target_sleep_min`, `bedtime_coach.target_in_bed_min`, `consistency.typical_bedtime`, `consistency.typical_wake_time`, `duration.start_time`/`end_time`, all `*_min` fields, `GET /readiness`, `GET /vitals`, and `GET /today` are unchanged in schema, types, and values; `sleep_detail.py` purity test (`test_sleep_detail_is_pure_stdlib_plus_scoring`) remains green.
5. [ ] **Readiness breakdown formatter & single source of truth (`ios/FitbitAir/SleepVitalsModels.swift`, `ios/FitbitAir/VitalsView.swift`):** `SleepVitalsFormatting.formatReadinessBreakdown(recoveryScore:debtPenalty:)` returns `"Recovery 63, minus 25 pts for sleep debt"` for `(63, 25)`, `"Recovery 72, minus 1 pt for sleep debt"` for `(72, 1)`, `"Recovery 80"` for `(80, 0)` and `(80, nil)` (no penalty clause), and `nil` when `recoveryScore == nil`. `ReadinessCard` calls it (with `.fixedSize(horizontal: false, vertical: true)`), old `ReadinessCard.breakdown(_:)` is removed, and no `−` minus sign remains in the Readiness card wording.
6. [ ] **Zero formatting duplication:** Bedtime coach `rationale` is formatted only on the server (`SleepDetailView.swift` is untouched and renders `coach.rationale` verbatim); Readiness breakdown is formatted only in `SleepVitalsFormatting.formatReadinessBreakdown` (no breakdown string added to `GET /readiness`).
7. [ ] **Server unit tests complete (`tests/test_sleep_detail_scoring.py`):** Dedicated unit tests verify `format_clock_12h` (including `12:00 AM`, `12:00 PM`, `12:05 AM`, `6:40 AM`, `8:35 PM`, wraparound), `format_duration_hm` (including `0m`, `59m`, `60 -> "1h 0m"`, `125 -> "2h 5m"`, `315 -> "5h 15m"`, `574 -> "9h 34m"`), and exact `suggest_bedtime` rationales across all 4 branches plus the prompt example and after-midnight wraparound.
8. [ ] **API-level sentence assertions complete (`tests/test_sleep_vitals_api.py`):** Exact `GET /sleep` `bedtime_coach.rationale` sentences are asserted for all 4 branches (worked-example personalized+debt, empty-DB `default_schedule`, personalized low-consistency, and personalized zero-debt), while structured fields and `EXPECTED_READINESS` remain intact.
9. [ ] **iOS fixtures & XCTests updated (`ios/FitbitAirTests/`):** `sleep_detail_ok.json` and `sleep_detail_missing.json` have updated `bedtime_coach.rationale` strings (other fields untouched); `Slice05Tests.swift` asserts decoded `bedtimeCoach.rationale`, tests every `formatReadinessBreakdown` case (plural, singular `"1 pt"`, `0`, `nil`, missing recovery), and covers cross-parity `formatClockTime`/`formatMinutes` edge cases.
10. [ ] **No unintended scope creep:** `src/fitbit_air/scoring.py`, `src/fitbit_air/api.py`, `src/fitbit_air/models.py`, `src/fitbit_air/sleep_vitals_models.py`, `src/fitbit_air/sleep_vitals_api.py`, `src/fitbit_air/migrations/`, `ios/FitbitAir/SleepDetailView.swift`, `ios/FitbitAir/TodayView.swift`, and `ios/FitbitAir/CoachView.swift` are untouched; no `.xcodeproj`/`.entitlements` or secrets committed.
11. [ ] **CI green on both platforms:** `uv run pytest -q` passes locally and in GitHub Actions `CI / test` (`ubuntu-latest`), AND GitHub Actions `iOS / build` (`macos-15`, Xcode 16+ compiling `FitbitAir` and running `FitbitAirTests`) passes with zero failures.
