# Slice 02 — iOS App, XcodeGen, Sideload CI & Seed CLI Default

**Product:** Fitbit Air (personal WHOOP-replacement MVP for Joseph Do)
**Target:** SwiftUI iOS 17+ app (`FitbitAir` / `FitbitAir.app`, bundle ID `com.jdoseph.fitbitair`), XcodeGen (`ios/project.yml`), XCTest, GitHub Actions macOS CI
**Distribution:** Unsigned `.ipa` artifact built on GitHub Actions, sideloaded and re-signed weekly via Sideloadly with a free Apple ID (no local Mac, no paid Apple Developer Program)

## Goal

Deliver a minimal, single-screen iOS 17+ SwiftUI app that fetches `GET /today` from the Slice 1 Python backend on the local network and renders today's Recovery (with green/yellow/red zone color), Strain, Sleep, and ACWR zone, with pull-to-refresh, loading/error/unavailable states, and an `@AppStorage`-backed backend URL setting. Generate the Xcode project solely via XcodeGen, verify decoding and view-model logic in XCTest without network calls, build/test/package an unsigned `FitbitAir.ipa` in GitHub Actions on `macos-15`, default the backend `fitbit-air-seed` CLI `--end-date` to `date.today()`, and document weekly free-Apple-ID sideloading in `README.md`.

## Non-goals

Explicitly out of scope for Slice 2:
- **HealthKit**, **Strava**, or **Google Health** integrations
- **Authentication / authorization** or TLS certificate pinning
- **Push notifications**, **widgets**, **Live Activities**, or background refresh
- **Multiple screens**, tabs, date pickers, or **history charts**
- **TestFlight / App Store** distribution or **paid Apple Developer signing**
- **Paid-account capabilities** (Push, App Groups, iCloud, HealthKit) or any `.entitlements` file
- **Committed `.xcodeproj`** or local Mac build prerequisites
- **Backend changes** beyond defaulting the `fitbit-air-seed` CLI `--end-date` to `date.today()`

## Layout

```text
.github/workflows/
  ci.yml                             # Existing pytest workflow (unchanged, must stay green)
  ios.yml                            # New macOS XcodeGen + XCTest + unsigned IPA workflow
.gitignore                           # Add *.xcodeproj/, ios/FitbitAir/Info.plist, ios/build/, *.ipa, DerivedData/
README.md                            # Add iOS sideloading + LAN backend section; update seed default note
docs/specs/slice-02-ios.md
ios/
  project.yml                        # Single source of truth for XcodeGen (no committed .xcodeproj)
  FitbitAir/
    FitbitAirApp.swift               # @main SwiftUI App entry point -> TodayView
    Models.swift                     # Codable types mirroring GET /today JSON verbatim
    TodayClient.swift                # URL builder, TodayFetching protocol, URLSession implementation
    TodayViewModel.swift             # @MainActor @Observable state machine (idle/loading/loaded/error)
    TodayView.swift                  # Single-screen dashboard, cards, pull-to-refresh, toolbar Settings button
    SettingsSheet.swift              # Compact modal sheet editing @AppStorage("backendBaseURL")
  FitbitAirTests/
    Fixtures/
      today_all_ok.json              # Real /today payload: all 4 metrics "ok"
      today_insufficient_baseline.json  # Real /today payload: seeded day 1 (recovery & acwr insufficient_baseline)
      today_empty_zero_load.json     # Real /today payload: sleep/recovery missing_data, acwr zero_chronic_load, strain 0.0
    TodayModelTests.swift            # Fixture decoding + status/optional/unknown-status tests
    TodayViewModelTests.swift        # State transitions + URL building via mock TodayFetching (no network)
src/fitbit_air/seed.py               # CLI --end-date default -> date.today(); seed_database() keeps 2026-03-01
tests/test_seed.py                   # Update CLI default assertion + add pytest for CLI default end-date
```

**Backend seed CLI nit (`src/fitbit_air/seed.py`):**
- Keep `DEFAULT_END_DATE = date(2026, 3, 1)` and `seed_database(..., end_date: date = DEFAULT_END_DATE)` unchanged so Slice 1 deterministic tests keep passing.
- Add `def _today() -> date: return date.today()`, set CLI `--end-date` parser `default=None` (`help="last seeded day, YYYY-MM-DD (default: today)"`), and resolve `None` to `_today()` inside `main()`.
- Update `tests/test_seed.py::test_console_script_entry_point` (which currently asserts `"2026-03-01"` when invoking the CLI without `--end-date`) and add a dedicated test verifying the CLI defaults `--end-date` to today while `seed_database()` still defaults to `2026-03-01`.

## `project.yml` outline

`ios/project.yml` generates `ios/FitbitAir.xcodeproj` and `ios/FitbitAir/Info.plist` (both gitignored) via `xcodegen generate`. No `.entitlements` file or `CODE_SIGN_ENTITLEMENTS` setting may be declared.

```yaml
name: FitbitAir
options:
  deploymentTarget:
    iOS: "17.0"
  createIntermediateGroups: true
settings:
  base:
    SWIFT_VERSION: "5.9"
    MARKETING_VERSION: "0.1.0"
    CURRENT_PROJECT_VERSION: "1"
    DEVELOPMENT_TEAM: ""
    TARGETED_DEVICE_FAMILY: "1"
targets:
  FitbitAir:
    type: application
    platform: iOS
    deploymentTarget: "17.0"
    sources:
      - path: FitbitAir
    info:
      path: FitbitAir/Info.plist
      properties:
        CFBundleDisplayName: Fitbit Air
        UILaunchScreen: {}
        UISupportedInterfaceOrientations:
          - UIInterfaceOrientationPortrait
        NSLocalNetworkUsageDescription: >-
          Fitbit Air connects to your Fitbit Air backend on your local Wi-Fi network to load today's metrics.
        NSAppTransportSecurity:
          NSAllowsLocalNetworking: true
    settings:
      base:
        PRODUCT_NAME: FitbitAir
        PRODUCT_BUNDLE_IDENTIFIER: com.jdoseph.fitbitair
        GENERATE_INFOPLIST_FILE: NO
  FitbitAirTests:
    type: bundle.unit-test
    platform: iOS
    deploymentTarget: "17.0"
    sources:
      - path: FitbitAirTests
    dependencies:
      - target: FitbitAir
    settings:
      base:
        PRODUCT_BUNDLE_IDENTIFIER: com.jdoseph.fitbitair.tests
        GENERATE_INFOPLIST_FILE: YES
schemes:
  FitbitAir:
    build:
      targets:
        FitbitAir: all
        FitbitAirTests: [test]
    test:
      targets:
        - FitbitAirTests
```

Notes:
- Explicit `PRODUCT_BUNDLE_IDENTIFIER: com.jdoseph.fitbitair` (lowercase) prevents XcodeGen from deriving mixed-case `com.jdoseph.FitbitAir`.
- `UILaunchScreen: {}` ensures full-screen modern iPhone scaling rather than legacy letterboxed mode.
- `FitbitAirTests/Fixtures/*.json` are bundled into `FitbitAirTests.xctest` resources via the `FitbitAirTests` source group and loaded via `Bundle(for: TodayModelTests.self)`.

## Data model

Swift `Decodable` (or `Codable`), `Equatable`, `Sendable` types in `ios/FitbitAir/Models.swift` mirroring `src/fitbit_air/models.py` (`TodayResponse`, `RecoveryOut`, `StrainOut`, `SleepOut`, `AcwrOut`) and `src/fitbit_air/scoring.py` literals verbatim, using explicit `CodingKeys` for snake_case keys so a default `JSONDecoder()` always works:

```swift
enum MetricStatus: Equatable, Sendable, Decodable {
    case ok, missingData, insufficientBaseline, zeroChronicLoad, invalidData
    case unknown(String)

    init(from decoder: Decoder) throws {
        let raw = try decoder.singleValueContainer().decode(String.self)
        switch raw {
        case "ok": self = .ok
        case "missing_data": self = .missingData
        case "insufficient_baseline": self = .insufficientBaseline
        case "zero_chronic_load": self = .zeroChronicLoad
        case "invalid_data": self = .invalidData
        default: self = .unknown(raw)
        }
    }
    var displayLabel: String { /* "OK", "Missing data", "Insufficient baseline", "Zero chronic load", "Invalid data", or raw */ }
}

enum RecoveryZone: String, Decodable, Equatable, Sendable { case green, yellow, red }
enum AcwrZone: String, Decodable, Equatable, Sendable {
    case undertraining
    case sweetSpot = "sweet_spot"
    case caution
    case highRisk = "high_risk"
}

struct TodayResponse: Decodable, Equatable, Sendable {
    let date: String                // YYYY-MM-DD
    let recovery: RecoveryMetric
    let strain: StrainMetric
    let sleep: SleepMetric
    let acwr: AcwrMetric
}
struct RecoveryMetric: Decodable, Equatable, Sendable {
    let value: Int?                 // 0..100 when ok, else nil
    let zone: RecoveryZone?         // green/yellow/red when ok, else nil
    let status: MetricStatus
    let detail: String?
}
struct StrainMetric: Decodable, Equatable, Sendable {
    let value: Double?              // 0.0..21.0 (1 decimal); 0.0 on rest/empty day
    let totalTrimp: Double?         // JSON: "total_trimp"
    let status: MetricStatus
    let detail: String?
    enum CodingKeys: String, CodingKey { case value, totalTrimp = "total_trimp", status, detail }
}
struct SleepMetric: Decodable, Equatable, Sendable {
    let value: Int?                 // 0..100 when ok, else nil
    let status: MetricStatus
    let detail: String?
}
struct AcwrMetric: Decodable, Equatable, Sendable {
    let value: Double?              // 2 decimals when ok, else nil
    let zone: AcwrZone?             // undertraining/sweet_spot/caution/high_risk when ok, else nil
    let acuteLoad: Double?          // JSON: "acute_load" (0.0 on zero_chronic_load; nil on insufficient_baseline)
    let chronicLoad: Double?        // JSON: "chronic_load" (0.0 on zero_chronic_load; nil on insufficient_baseline)
    let status: MetricStatus
    let detail: String?
    enum CodingKeys: String, CodingKey {
        case value, zone, acuteLoad = "acute_load", chronicLoad = "chronic_load", status, detail
    }
}
```

Optional handling rules:
- Every numeric metric (`value`, `totalTrimp`, `acuteLoad`, `chronicLoad`), `zone`, and `detail` is optional because non-`"ok"` responses emit JSON `null` (and `zero_chronic_load` emits `value: null, zone: null` alongside non-null `acute_load: 0.0, chronic_load: 0.0`).
- Helper `statusReason(status:detail:)` returns `detail` when non-empty, falling back to `status.displayLabel` so the UI never displays a blank reason.

## UI states

Single screen (`TodayView` inside a `NavigationStack`, titled `"Fitbit Air"`) with a date subtitle (`response.date`), a `ScrollView` with `.refreshable { await viewModel.refresh(baseURL: backendBaseURL) }`, and a toolbar gear button presenting a compact modal `SettingsSheet` (not a separate navigation screen) bound to `@AppStorage("backendBaseURL")` (default `"http://localhost:8000"`). Saving in `SettingsSheet` dismisses and triggers a reload.

| State | Trigger | Rendering |
|---|---|---|
| **Loading** | Initial `.task` or explicit Retry when no data is loaded | Centered `ProgressView("Loading today's metrics…")` inside scrollable container |
| **Loaded (all ok)** | `GET /today` returns `200` and metrics are `.ok` | 4 cards: **Recovery** (hero card tinted `.green`/`.yellow`/`.red` from `zone`, integer score + zone pill), **Strain** (`%.1f` + `TRIMP %.1f` subtitle), **Sleep** (integer score), **ACWR** (`%.2f` + zone label `Undertraining`/`Sweet Spot`/`Caution`/`High Risk` + acute/chronic subtitle) |
| **Loaded (partial / empty)** | `GET /today` returns `200` with one or more metrics `status != .ok` | Each non-`.ok` card renders neutral styling, `—` value placeholder, status badge, and `detail ?? status.displayLabel`. When `recovery`, `sleep`, and `acwr` are all non-`.ok` (e.g. empty DB, where `strain` is still `0.0 / ok`), show an empty-data notice banner at top hinting to seed the backend DB |
| **Error** | Invalid URL, timeout/unreachable host, non-2xx HTTP status, or JSON decode failure | Error view showing the concise reason, attempted URL, **Retry** button, and **Open Settings** button (so Joseph can fix a changed LAN IP immediately) |
| **Pull-to-refresh** | User pulls down on `ScrollView` | Keeps existing `.loaded` cards visible during reload; ignores `CancellationError` / `URLError.cancelled` so cancelling a pull never clobbers valid data |

## ATS decision

- **iOS 17+ behavior:** Starting in iOS 17, default ATS (with no exception keys) blocks cleartext HTTP to IP-literal addresses. Setting `NSAllowsLocalNetworking = true` explicitly permits cleartext HTTP to **unqualified hostnames** (`localhost`), **`.local` Bonjour/mDNS names** (`my-mac.local`), and **IP-literal addresses** (including RFC 1918 LAN hosts such as `192.168.x.x`, `10.x.x.x`, `172.16.x.x`, and `127.0.0.1`), while continuing to enforce HTTPS for all public internet domains.
- **Interaction with `NSAllowsArbitraryLoads`:** On iOS 10+ (including iOS 17+), the presence of `NSAllowsLocalNetworking` causes iOS to **ignore** `NSAllowsArbitraryLoads`. The only case `NSAllowsLocalNetworking` does not cover is a user entering a plain-`http://` non-`.local` FQDN (e.g. `http://fitbit.home.arpa` or a public plain-HTTP host); supporting that would require removing `NSAllowsLocalNetworking` and enabling `NSAllowsArbitraryLoads = true` globally, which disables ATS for all internet traffic.
- **Decision:** Set **`NSAllowsLocalNetworking = true` only** (do **not** set `NSAllowsArbitraryLoads`). Joseph's workflow targets `http://localhost:8000` (simulator) and `http://<LAN-IP>:8000` or `http://<host>.local:8000` (same Wi-Fi); this keeps full ATS protection on public domains and avoids unnecessary global ATS bypass. (Any remote FQDN can use `https://` with zero ATS changes.)
- **Local Network privacy:** Include **`NSLocalNetworkUsageDescription`** in `Info.plist` (required iOS 14+); denying the system prompt blocks LAN IP and `.local` traffic regardless of ATS.

## Tests

### iOS (`FitbitAirTests` — XCTest, zero network)
1. **Fixture JSON decoding (`TodayModelTests`):** Commit 3 real `/today` JSON responses captured from the Slice 1 FastAPI app under `ios/FitbitAirTests/Fixtures/`:
   - `today_all_ok.json` (worked-example / day-60 response: `recovery 80/green`, `strain 13.3/123.6`, `sleep 89`, `acwr 1.18/sweet_spot/100.0/85.0`, all `"ok"`, `detail: null`)
   - `today_insufficient_baseline.json` (seeded day 1 `2026-01-01`: `sleep`/`strain` `"ok"`, `recovery` & `acwr` `"insufficient_baseline"` with `null` values/zones and non-empty `detail`)
   - `today_empty_zero_load.json` (DB with 28-day-old history and zero workouts/today rows: `sleep`/`recovery` `"missing_data"`, `strain` `0.0 / ok`, `acwr` `"zero_chronic_load"` with `value: null, zone: null, acute_load: 0.0, chronic_load: 0.0`)
   - Plus unit checks for `"invalid_data"` and unknown future status strings decoding to `.unknown(raw)` without throwing.
2. **ViewModel & URL logic (`TodayViewModelTests`):** Inject a mock `TodayFetching` protocol (`func fetchToday(from url: URL) async throws -> TodayResponse`) — zero `URLSession` / network calls:
   - State transitions: `idle` -> `loading` (verified while suspended on an async continuation) -> `loaded(response)`.
   - Error transitions: thrown error -> `.error(...)`; invalid base URL -> `.error(...)` without calling fetcher; cancelled refresh preserves existing `.loaded` state.
   - URL building (`TodayEndpoint.makeURL(baseURL:)`): default `http://localhost:8000` -> `/today`; single & multiple trailing slashes (`http://192.168.1.42:8000/`, `///`) normalized without `//today`; leading/trailing whitespace trimmed; subpath preserved (`https://host/api/` -> `https://host/api/today`); empty string and non-`http`/`https` schemes rejected.

### Python (`tests/test_seed.py`)
- Add a pytest verifying `fitbit_air.seed.main(["--db", str(path)])` without `--end-date` seeds ending on `date.today()` (e.g. monkeypatching `fitbit_air.seed._today`), while `seed_database(path)` retains its `2026-03-01` default. Update `test_console_script_entry_point` for the new CLI default. All existing `pytest` suites remain green.

## CI workflow steps

New workflow `.github/workflows/ios.yml` (existing `.github/workflows/ci.yml` untouched):
- **Triggers:** `push` and `pull_request` targeting `main` with `paths: ["ios/**", ".github/workflows/ios.yml"]`, plus `workflow_dispatch`.
- **Runner:** `runs-on: macos-15`.
- **Steps (in order):**
  1. `actions/checkout@v4`.
  2. **Select Xcode:** `maxim-lobanov/setup-xcode@v1` with `xcode-version: latest-stable`, then run `xcodebuild -version` to log the active toolchain.
  3. **Install XcodeGen:** `brew install xcodegen`.
  4. **Generate project:** run `xcodegen generate` in `working-directory: ios` (produces `ios/FitbitAir.xcodeproj` and `ios/FitbitAir/Info.plist`).
  5. **Pick available iPhone Simulator:** query `xcrun simctl list devices available -j` via `python3`, pick an available `iPhone` device UDID on the highest installed `iOS` runtime `>= 17`, fail fast if none found, export `SIM_UDID` to `$GITHUB_ENV`.
  6. **Run XCTest:** `xcodebuild test -project ios/FitbitAir.xcodeproj -scheme FitbitAir -destination "id=$SIM_UDID" -derivedDataPath ios/build/DerivedData` (ad-hoc simulator signing, zero network; prints XCTest pass/fail summary).
  7. **Unsigned Release device build:** `xcodebuild build -project ios/FitbitAir.xcodeproj -scheme FitbitAir -configuration Release -destination "generic/platform=iOS" -derivedDataPath ios/build/DerivedData CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO CODE_SIGN_IDENTITY=""`.
  8. **Package & verify IPA:** copy `ios/build/DerivedData/Build/Products/Release-iphoneos/FitbitAir.app` into `ios/build/ipa/Payload/FitbitAir.app`; verify `PlistBuddy -c "Print :CFBundleIdentifier"` equals `com.jdoseph.fitbitair`; zip `(cd ios/build/ipa && zip -qry ../FitbitAir.ipa Payload)`; verify `unzip -l ios/build/FitbitAir.ipa` contains `Payload/FitbitAir.app/Info.plist`.
  9. **Upload artifact:** `actions/upload-artifact@v4` with `name: FitbitAir.ipa`, `path: ios/build/FitbitAir.ipa`, `if-no-files-found: error`.

## README additions

Update `README.md` with:
1. Updated seed note reflecting that `uv run fitbit-air-seed` now defaults `--end-date` to today (pass `--end-date 2026-03-01` for the fixed Slice 1 window).
2. A new **`## iOS App (Sideloading)`** section covering:
   - **Download `.ipa`:** Open GitHub **Actions** -> latest green **iOS** workflow run -> download the `FitbitAir.ipa` artifact and unzip the GitHub wrapper archive to get `FitbitAir.ipa`.
   - **iPhone setup (iOS 16+):** Enable **Settings -> Privacy & Security -> Developer Mode** (reboots phone); after first install, trust the certificate under **Settings -> General -> VPN & Device Management**.
   - **Sideload & weekly re-signing with Sideloadly (free Apple ID):** Drag `FitbitAir.ipa` into Sideloadly, enter your free Apple ID, and click **Start**. Explicitly note free-account limits: **7-day expiry** (re-sign weekly via Sideloadly or its Wi-Fi auto-refresh) and **3 active sideloaded apps** max per device.
   - **Run backend on LAN Wi-Fi:** With iPhone and Mac/PC on the same Wi-Fi network, seed and bind Uvicorn to all interfaces:
     ```bash
     uv run fitbit-air-seed --db fitbit_air.db
     FITBIT_AIR_DB=fitbit_air.db uv run uvicorn fitbit_air.api:app --host 0.0.0.0 --port 8000
     ```
   - **Configure in-app Settings:** Find the Mac/PC LAN IP (e.g. `http://192.168.1.42:8000`), open Fitbit Air -> gear icon -> enter the URL -> Save & Refresh, and accept the iOS Local Network permission prompt.

## Acceptance checklist

1. **AC-1 (XcodeGen & git hygiene):** `ios/project.yml` is committed; zero `.xcodeproj` directories and zero `.entitlements` files exist in git; `.gitignore` ignores `*.xcodeproj/`, generated `ios/FitbitAir/Info.plist`, `ios/build/`, and `*.ipa`; no paid-account capabilities are configured.
2. **AC-2 (Bundle ID, ATS & Info.plist):** Generated `FitbitAir.app/Info.plist` has `CFBundleIdentifier == com.jdoseph.fitbitair`, `MinimumOSVersion >= 17.0`, `UILaunchScreen` present, `NSAppTransportSecurity.NSAllowsLocalNetworking == true`, no `NSAllowsArbitraryLoads`, and a non-empty `NSLocalNetworkUsageDescription`.
3. **AC-3 (Swift Codable contract & fixtures):** `ios/FitbitAir/Models.swift` mirrors `src/fitbit_air/models.py` and `scoring.py` fields/statuses exactly; all 3 real `/today` JSON fixtures (`today_all_ok.json`, `today_insufficient_baseline.json`, `today_empty_zero_load.json`) are committed under `ios/FitbitAirTests/Fixtures/`.
4. **AC-4 (Single-screen UI & Settings):** `TodayView` displays recovery (green/yellow/red zone color), strain, sleep, and ACWR zone from `GET /today`, supports pull-to-refresh, renders loading / error (with Retry + Settings) / non-`ok` status reasons, and persists backend base URL via `@AppStorage` defaulting to `http://localhost:8000`.
5. **AC-5 (XCTest unit tests, zero network):** `FitbitAirTests` decodes all 3 JSON fixtures (plus `invalid_data` and unknown status) and verifies ViewModel `loading -> loaded`, error handling, cancellation safety, and URL normalization (including trailing slashes and invalid URLs) via an injectable `TodayFetching` protocol without network access.
6. **AC-6 (iOS CI green with XCTest results):** `.github/workflows/ios.yml` runs on `macos-15`, selects Xcode, installs XcodeGen, generates the project, picks an available iPhone simulator robustly, and passes `xcodebuild test` with visible XCTest pass output.
7. **AC-7 (Unsigned `.ipa` artifact valid):** CI builds Release for `generic/platform=iOS` with `CODE_SIGNING_ALLOWED=NO` and uploads artifact named `FitbitAir.ipa`; unzipping `FitbitAir.ipa` produces `Payload/FitbitAir.app` whose `Info.plist` has `CFBundleIdentifier == com.jdoseph.fitbitair`.
8. **AC-8 (Backend seed CLI default & pytest green):** `uv run fitbit-air-seed` defaults `--end-date` to `date.today()`; `seed_database()` keeps default `2026-03-01`; `tests/test_seed.py` tests the CLI default; `.github/workflows/ci.yml` is unchanged and `uv run pytest` passes with zero failures.
9. **AC-9 (README instructions complete):** `README.md` documents downloading `FitbitAir.ipa` from Actions, sideloading and weekly re-signing with Sideloadly on a free Apple ID (7-day expiry, 3-app limit, iOS 16+ Developer Mode), running `uv run uvicorn fitbit_air.api:app --host 0.0.0.0 --port 8000` on same Wi-Fi, and setting the LAN IP in Settings.
10. **AC-10 (Scope hygiene):** None of the listed Non-goals exist in the repository.
