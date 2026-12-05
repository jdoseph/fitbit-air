import Foundation
import XCTest
@testable import FitbitAir

// MARK: - Fixtures

private final class Slice05BundleToken {}

private enum Slice05Fixtures {
    static func data(_ name: String) throws -> Data {
        let bundle = Bundle(for: Slice05BundleToken.self)
        let url = bundle.url(forResource: name, withExtension: "json")
            ?? bundle.url(forResource: name, withExtension: "json", subdirectory: "Fixtures")
        let resolved = try XCTUnwrap(url, "Missing fixture \(name).json in \(bundle.bundlePath)")
        return try Data(contentsOf: resolved)
    }

    static func decode<T: Decodable>(_ type: T.Type, _ name: String) throws -> T {
        try JSONDecoder().decode(type, from: data(name))
    }

    static func sleepOK() throws -> SleepDetailResponse {
        try decode(SleepDetailResponse.self, "sleep_detail_ok")
    }

    static func sleepMissing() throws -> SleepDetailResponse {
        try decode(SleepDetailResponse.self, "sleep_detail_missing")
    }

    static func vitals() throws -> VitalsResponse {
        try decode(VitalsResponse.self, "vitals_with_alert_and_missing_spo2")
    }

    static func readinessOK() throws -> ReadinessResponse {
        try decode(ReadinessResponse.self, "readiness_ok")
    }

    static func readinessInsufficient() throws -> ReadinessResponse {
        try decode(ReadinessResponse.self, "readiness_insufficient_baseline")
    }
}

// MARK: - Test doubles (no URLSession, no network)

/// Suspends each call on a continuation until the test resumes it, recording URLs/tokens.
final class Slice05Gate<Value: Sendable>: @unchecked Sendable {
    private let lock = NSLock()
    private var pending: [CheckedContinuation<Value, Error>] = []
    private var urls: [URL] = []
    private var tokens: [String] = []
    private var waiters: [(count: Int, continuation: CheckedContinuation<Void, Never>)] = []

    var requestedURLs: [URL] {
        lock.lock()
        defer { lock.unlock() }
        return urls
    }

    var requestedTokens: [String] {
        lock.lock()
        defer { lock.unlock() }
        return tokens
    }

    func wait(url: URL, token: String) async throws -> Value {
        try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Value, Error>) in
            self.register(continuation, url: url, token: token)
        }
    }

    func waitForCalls(_ count: Int) async {
        await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
            self.addWaiter(count: count, continuation: continuation)
        }
    }

    func resumeNext(with result: Result<Value, Error>) {
        lock.lock()
        let continuation: CheckedContinuation<Value, Error>? = pending.isEmpty ? nil : pending.removeFirst()
        lock.unlock()
        continuation?.resume(with: result)
    }

    private func register(_ continuation: CheckedContinuation<Value, Error>, url: URL, token: String) {
        lock.lock()
        pending.append(continuation)
        urls.append(url)
        tokens.append(token)
        let callCount = urls.count
        let ready = waiters.filter { $0.count <= callCount }
        waiters.removeAll { $0.count <= callCount }
        lock.unlock()
        ready.forEach { $0.continuation.resume() }
    }

    private func addWaiter(count: Int, continuation: CheckedContinuation<Void, Never>) {
        lock.lock()
        if urls.count >= count {
            lock.unlock()
            continuation.resume()
            return
        }
        waiters.append((count: count, continuation: continuation))
        lock.unlock()
    }
}

final class SuspendingSleepFetcher: SleepDetailFetching, @unchecked Sendable {
    let gate = Slice05Gate<SleepDetailResponse>()

    func fetchSleepDetail(from url: URL, token: String) async throws -> SleepDetailResponse {
        try await gate.wait(url: url, token: token)
    }
}

final class SuspendingVitalsFetcher: VitalsReadinessFetching, @unchecked Sendable {
    let vitalsGate = Slice05Gate<VitalsResponse>()
    let readinessGate = Slice05Gate<ReadinessResponse>()

    func fetchVitals(from url: URL, token: String) async throws -> VitalsResponse {
        try await vitalsGate.wait(url: url, token: token)
    }

    func fetchReadiness(from url: URL, token: String) async throws -> ReadinessResponse {
        try await readinessGate.wait(url: url, token: token)
    }

    func waitForCalls(_ count: Int) async {
        await vitalsGate.waitForCalls(count)
        await readinessGate.waitForCalls(count)
    }
}

/// Returns canned results immediately and counts calls.
final class StubSleepVitalsFetcher: SleepDetailFetching, VitalsReadinessFetching, @unchecked Sendable {
    private let lock = NSLock()
    private let sleepResult: Result<SleepDetailResponse, Error>
    private let vitalsResult: Result<VitalsResponse, Error>
    private let readinessResult: Result<ReadinessResponse, Error>
    private var storedURLs: [URL] = []

    init(
        sleep: Result<SleepDetailResponse, Error> = .failure(TodayClientError.invalidResponse),
        vitals: Result<VitalsResponse, Error> = .failure(TodayClientError.invalidResponse),
        readiness: Result<ReadinessResponse, Error> = .failure(TodayClientError.invalidResponse)
    ) {
        sleepResult = sleep
        vitalsResult = vitals
        readinessResult = readiness
    }

    var requestedURLs: [URL] {
        lock.lock()
        defer { lock.unlock() }
        return storedURLs
    }

    func fetchSleepDetail(from url: URL, token: String) async throws -> SleepDetailResponse {
        record(url)
        return try sleepResult.get()
    }

    func fetchVitals(from url: URL, token: String) async throws -> VitalsResponse {
        record(url)
        return try vitalsResult.get()
    }

    func fetchReadiness(from url: URL, token: String) async throws -> ReadinessResponse {
        record(url)
        return try readinessResult.get()
    }

    private func record(_ url: URL) {
        lock.lock()
        storedURLs.append(url)
        lock.unlock()
    }
}

private let slice05Base = TodayEndpoint.defaultBaseURL

// MARK: - Decoding

final class Slice05DecodingTests: XCTestCase {
    func testSleepDetailOKFixture() throws {
        let sleep = try Slice05Fixtures.sleepOK()
        XCTAssertEqual(sleep.date, "2026-03-01")
        XCTAssertEqual(sleep.sleepScore, SleepMetric(value: 89, status: .ok, detail: nil))
        XCTAssertEqual(sleep.duration.timeInBedMin, 460)
        XCTAssertEqual(sleep.duration.efficiencyPct, 91.3)
        XCTAssertEqual(sleep.duration.startTime, "2026-03-01T06:00:00Z")
        XCTAssertEqual(sleep.stages.status, .ok)
        XCTAssertEqual(sleep.stages.deepMin, 90)
        XCTAssertEqual(sleep.stages.restorativePct, 43.5)
        XCTAssertEqual(sleep.stages.toFallAsleepMin, 12)
        XCTAssertEqual(sleep.needAndDebt.recommendedNeedMin, 530)
        XCTAssertEqual(sleep.needAndDebt.debtMin, 120)
        XCTAssertEqual(sleep.needAndDebt.nightsCounted, 7)
        XCTAssertEqual(sleep.consistency.value, 87)
        XCTAssertEqual(sleep.consistency.bedtimeSdMin, 21.2)
        XCTAssertEqual(sleep.consistency.typicalBedtime, "00:00")
        XCTAssertEqual(sleep.bedtimeCoach.suggestedBedtime, "21:40")
        XCTAssertEqual(sleep.bedtimeCoach.basis, .personalized)
        XCTAssertEqual(sleep.bedtimeCoach.targetInBedMin, 560)
        XCTAssertEqual(
            sleep.bedtimeCoach.rationale,
            "Aim for 9:40 PM to get 8h 50m of sleep before your usual 7:00 AM wake time, "
                + "helping pay down 2h 0m of 7-day sleep debt."
        )
    }

    func testSleepDetailMissingFixture() throws {
        let sleep = try Slice05Fixtures.sleepMissing()
        XCTAssertEqual(sleep.sleepScore.status, .missingData)
        XCTAssertEqual(sleep.duration.status, .missingData)
        XCTAssertNil(sleep.duration.timeAsleepMin)
        XCTAssertEqual(sleep.stages.status, .missingData)
        XCTAssertNil(sleep.stages.deepPct, "missing stages must not decode as fake 0%")
        XCTAssertEqual(sleep.needAndDebt.baseNeedMin, 480)
        XCTAssertNil(sleep.needAndDebt.debtMin)
        XCTAssertEqual(sleep.needAndDebt.nightsCounted, 0)
        XCTAssertEqual(sleep.consistency.status, .missingData)
        XCTAssertEqual(sleep.bedtimeCoach.status, .ok)
        XCTAssertEqual(sleep.bedtimeCoach.basis, .defaultSchedule)
        XCTAssertEqual(sleep.bedtimeCoach.suggestedBedtime, "22:30")
        XCTAssertEqual(sleep.bedtimeCoach.targetWakeTime, "07:00")
        XCTAssertEqual(
            sleep.bedtimeCoach.rationale,
            "Using a default 7:00 AM wake time and 8h 0m sleep need (+30m wind-down). "
                + "Log at least 4 nights with sleep times to personalize."
        )
    }

    func testVitalsFixture() throws {
        let vitals = try Slice05Fixtures.vitals()
        XCTAssertEqual(vitals.date, "2026-02-28")
        XCTAssertEqual(vitals.respiratoryRate.value, 15.1)
        XCTAssertEqual(vitals.respiratoryRate.unit, "breaths/min")
        XCTAssertEqual(vitals.respiratoryRate.alertSeverity, AlertSeverity.none)
        XCTAssertNil(vitals.respiratoryRate.alertDirection)
        XCTAssertFalse(vitals.respiratoryRate.hasAlert)

        XCTAssertEqual(vitals.spo2.status, .missingData)
        XCTAssertNil(vitals.spo2.value)
        XCTAssertEqual(vitals.spo2.baselineDays, 27)
        XCTAssertEqual(vitals.spo2.alertSeverity, AlertSeverity.none)
        XCTAssertNil(vitals.spo2.lowerBoundPct)

        XCTAssertEqual(vitals.skinTemp.value, 0.52)
        XCTAssertEqual(vitals.skinTemp.unit, "°C")
        XCTAssertEqual(vitals.skinTemp.nightlyC, 34.32)
        XCTAssertEqual(vitals.skinTemp.baselineC, 33.8)
        XCTAssertEqual(vitals.skinTemp.zScore, 2.6)
        XCTAssertEqual(vitals.skinTemp.alertSeverity, .warning)
        XCTAssertEqual(vitals.skinTemp.alertDirection, .high)

        XCTAssertEqual(vitals.alerts.count, 1)
        let alert = try XCTUnwrap(vitals.alerts.first)
        XCTAssertEqual(alert.id, "skin_temp")
        XCTAssertEqual(alert.severity, .warning)
        XCTAssertEqual(alert.message, "Skin temperature +0.52 °C is 2.60 SD above your 30-day baseline.")
    }

    func testReadinessFixtures() throws {
        let ok = try Slice05Fixtures.readinessOK().readiness
        XCTAssertEqual(ok.value, 75)
        XCTAssertEqual(ok.zone, .green)
        XCTAssertEqual(ok.recoveryScore, 80)
        XCTAssertEqual(ok.recoveryZone, .green)
        XCTAssertEqual(ok.sleepDebtMin, 60)
        XCTAssertEqual(ok.debtPenalty, 5)
        XCTAssertEqual(ok.status, .ok)

        let thin = try Slice05Fixtures.readinessInsufficient().readiness
        XCTAssertEqual(thin.status, .insufficientBaseline)
        XCTAssertNil(thin.value)
        XCTAssertNil(thin.zone)
        XCTAssertFalse(statusReason(status: thin.status, detail: thin.detail).isEmpty)
    }

    func testUnknownSeverityAndBasisAreForwardCompatible() throws {
        let alertJSON = """
        {"metric": "spo2", "severity": "emergency", "direction": "low", "value": 85.0, "unit": "%",
         "baseline_mean": null, "baseline_sd": null, "z_score": null, "message": "m"}
        """
        let alert = try JSONDecoder().decode(VitalsAlertInfo.self, from: Data(alertJSON.utf8))
        XCTAssertEqual(alert.severity, .unknown("emergency"))
        XCTAssertEqual(alert.severity.displayLabel, "emergency")

        let coachJSON = """
        {"suggested_bedtime": "22:30", "target_wake_time": "07:00", "target_sleep_min": 480,
         "target_in_bed_min": 510, "basis": "ai_planned", "rationale": "r", "status": "ok", "detail": null}
        """
        let coach = try JSONDecoder().decode(BedtimeCoachInfo.self, from: Data(coachJSON.utf8))
        XCTAssertEqual(coach.basis, .unknown("ai_planned"))
        XCTAssertEqual(BedtimeBasis(rawValue: "default_schedule"), .defaultSchedule)
        XCTAssertEqual(BedtimeBasis.defaultSchedule.displayLabel, "Default schedule")
        XCTAssertEqual(AlertSeverity(rawValue: "critical"), .critical)
    }
}

// MARK: - URL builder & formatters

final class Slice05EndpointAndFormattingTests: XCTestCase {
    func testMakeURLNormalizesAndAppendsDate() throws {
        XCTAssertEqual(
            try SleepVitalsEndpoint.makeURL(baseURL: "http://192.168.1.42:8000/", path: "/sleep").absoluteString,
            "http://192.168.1.42:8000/sleep"
        )
        XCTAssertEqual(
            try SleepVitalsEndpoint.makeURL(baseURL: " http://host:8000/api/?x=1 ", path: "/vitals", date: "2026-03-01")
                .absoluteString,
            "http://host:8000/api/vitals?date=2026-03-01"
        )
        XCTAssertEqual(
            try SleepVitalsEndpoint.makeURL(baseURL: slice05Base, path: SleepVitalsEndpoint.readinessPath, date: "  ")
                .absoluteString,
            "http://localhost:8000/readiness"
        )
        XCTAssertEqual(
            try SleepVitalsEndpoint.makeURL(baseURL: slice05Base, path: "/sleep", date: " 2026-02-28\n").absoluteString,
            "http://localhost:8000/sleep?date=2026-02-28"
        )
    }

    func testMakeURLRejectsInvalidBase() {
        for bad in ["", "   ", "ftp://host", "not a url", "http://"] {
            XCTAssertThrowsError(try SleepVitalsEndpoint.makeURL(baseURL: bad, path: "/sleep", date: "2026-03-01"), bad) { error in
                XCTAssertEqual(error as? TodayClientError, .invalidBaseURL(bad))
            }
        }
    }

    func testFormatMinutes() {
        XCTAssertEqual(SleepVitalsFormatting.formatMinutes(420), "7h 0m")
        XCTAssertEqual(SleepVitalsFormatting.formatMinutes(465), "7h 45m")
        XCTAssertEqual(SleepVitalsFormatting.formatMinutes(45), "45m")
        XCTAssertEqual(SleepVitalsFormatting.formatMinutes(0), "0m")
        XCTAssertEqual(SleepVitalsFormatting.formatMinutes(59), "59m")
        XCTAssertEqual(SleepVitalsFormatting.formatMinutes(60), "1h 0m")
        XCTAssertEqual(SleepVitalsFormatting.formatMinutes(125), "2h 5m")
        XCTAssertEqual(SleepVitalsFormatting.formatMinutes(315), "5h 15m")
        XCTAssertEqual(SleepVitalsFormatting.formatMinutes(574), "9h 34m")
    }

    func testFormatClockTime() {
        XCTAssertEqual(SleepVitalsFormatting.formatClockTime("22:30"), "10:30 PM")
        XCTAssertEqual(SleepVitalsFormatting.formatClockTime("00:00"), "12:00 AM")
        XCTAssertEqual(SleepVitalsFormatting.formatClockTime("07:00"), "7:00 AM")
        XCTAssertEqual(SleepVitalsFormatting.formatClockTime("12:05"), "12:05 PM")
        XCTAssertEqual(SleepVitalsFormatting.formatClockTime("21:40"), "9:40 PM")
        XCTAssertEqual(SleepVitalsFormatting.formatClockTime("12:00"), "12:00 PM")
        XCTAssertEqual(SleepVitalsFormatting.formatClockTime("00:05"), "12:05 AM")
        XCTAssertEqual(SleepVitalsFormatting.formatClockTime("20:35"), "8:35 PM")
        XCTAssertEqual(SleepVitalsFormatting.formatClockTime("06:40"), "6:40 AM")
        for malformed in ["", "7", "25:00", "10:60", "aa:bb", "10:5", "10:30:00"] {
            XCTAssertEqual(SleepVitalsFormatting.formatClockTime(malformed), malformed)
        }
    }

    func testFormatReadinessBreakdown() {
        XCTAssertEqual(
            SleepVitalsFormatting.formatReadinessBreakdown(recoveryScore: 63, debtPenalty: 25),
            "Recovery 63, minus 25 pts for sleep debt"
        )
        XCTAssertEqual(
            SleepVitalsFormatting.formatReadinessBreakdown(recoveryScore: 80, debtPenalty: 5),
            "Recovery 80, minus 5 pts for sleep debt"
        )
        XCTAssertEqual(
            SleepVitalsFormatting.formatReadinessBreakdown(recoveryScore: 72, debtPenalty: 1),
            "Recovery 72, minus 1 pt for sleep debt"
        )
        XCTAssertEqual(
            SleepVitalsFormatting.formatReadinessBreakdown(recoveryScore: 80, debtPenalty: 0),
            "Recovery 80"
        )
        XCTAssertEqual(
            SleepVitalsFormatting.formatReadinessBreakdown(recoveryScore: 80, debtPenalty: nil),
            "Recovery 80"
        )
        XCTAssertEqual(
            SleepVitalsFormatting.formatReadinessBreakdown(recoveryScore: 80, debtPenalty: -3),
            "Recovery 80"
        )
        XCTAssertNil(SleepVitalsFormatting.formatReadinessBreakdown(recoveryScore: nil, debtPenalty: 5))
        XCTAssertNil(SleepVitalsFormatting.formatReadinessBreakdown(recoveryScore: nil, debtPenalty: nil))
    }

    func testFormatSignedDelta() {
        XCTAssertEqual(SleepVitalsFormatting.formatSignedDelta(0.52, unit: "°C"), "+0.52 °C")
        XCTAssertEqual(SleepVitalsFormatting.formatSignedDelta(-0.30, unit: "°C"), "-0.30 °C")
        XCTAssertEqual(SleepVitalsFormatting.formatSignedDelta(0.0, unit: "°C"), "0.00 °C")
        XCTAssertEqual(SleepVitalsFormatting.formatSignedDelta(-0.001, unit: "°C"), "0.00 °C")
    }
}

// MARK: - SleepDetailViewModel

final class SleepDetailViewModelTests: XCTestCase {
    @MainActor
    func testIdleToLoadingToLoaded() async throws {
        let fetcher = SuspendingSleepFetcher()
        let viewModel = SleepDetailViewModel(fetcher: fetcher)
        let response = try Slice05Fixtures.sleepOK()
        XCTAssertEqual(viewModel.state, .idle)

        let task = Task { await viewModel.refresh(baseURL: slice05Base, token: " tok ", date: "2026-03-01") }
        await fetcher.gate.waitForCalls(1)
        XCTAssertEqual(viewModel.state, .loading)
        XCTAssertEqual(fetcher.gate.requestedURLs.map(\.absoluteString), ["http://localhost:8000/sleep?date=2026-03-01"])
        XCTAssertEqual(fetcher.gate.requestedTokens, [" tok "])

        fetcher.gate.resumeNext(with: .success(response))
        await task.value
        XCTAssertEqual(viewModel.state, .loaded(response))
        XCTAssertEqual(viewModel.response, response)
    }

    @MainActor
    func testPullToRefreshKeepsLoadedData() async throws {
        let fetcher = SuspendingSleepFetcher()
        let viewModel = SleepDetailViewModel(fetcher: fetcher)
        let first = try Slice05Fixtures.sleepMissing()
        let second = try Slice05Fixtures.sleepOK()

        let initial = Task { await viewModel.refresh(baseURL: slice05Base) }
        await fetcher.gate.waitForCalls(1)
        fetcher.gate.resumeNext(with: .success(first))
        await initial.value

        let reload = Task { await viewModel.refresh(baseURL: slice05Base) }
        await fetcher.gate.waitForCalls(2)
        XCTAssertEqual(viewModel.state, .loaded(first), "pull-to-refresh must not blank the screen")
        fetcher.gate.resumeNext(with: .success(second))
        await reload.value
        XCTAssertEqual(viewModel.state, .loaded(second))
    }

    @MainActor
    func testCancellationOnFirstLoadRestoresIdle() async {
        let fetcher = SuspendingSleepFetcher()
        let viewModel = SleepDetailViewModel(fetcher: fetcher)
        let task = Task { await viewModel.refresh(baseURL: slice05Base) }
        await fetcher.gate.waitForCalls(1)
        XCTAssertEqual(viewModel.state, .loading)
        fetcher.gate.resumeNext(with: .failure(CancellationError()))
        await task.value
        XCTAssertEqual(viewModel.state, .idle)
    }

    @MainActor
    func testURLCancelledDuringReloadKeepsLoaded() async throws {
        let fetcher = SuspendingSleepFetcher()
        let viewModel = SleepDetailViewModel(fetcher: fetcher)
        let response = try Slice05Fixtures.sleepOK()
        let initial = Task { await viewModel.refresh(baseURL: slice05Base) }
        await fetcher.gate.waitForCalls(1)
        fetcher.gate.resumeNext(with: .success(response))
        await initial.value

        let reload = Task { await viewModel.refresh(baseURL: slice05Base) }
        await fetcher.gate.waitForCalls(2)
        fetcher.gate.resumeNext(with: .failure(URLError(.cancelled)))
        await reload.value
        XCTAssertEqual(viewModel.state, .loaded(response))
    }

    @MainActor
    func testUnauthorizedMessage() async {
        let fetcher = StubSleepVitalsFetcher(sleep: .failure(TodayClientError.unauthorized))
        let viewModel = SleepDetailViewModel(fetcher: fetcher)
        await viewModel.refresh(baseURL: slice05Base, token: "wrong", date: "2026-03-01")
        guard case .error(let message, let attemptedURL) = viewModel.state else {
            return XCTFail("expected error state, got \(viewModel.state)")
        }
        XCTAssertEqual(message, TodayClientError.unauthorizedMessage)
        XCTAssertEqual(attemptedURL, "http://localhost:8000/sleep?date=2026-03-01")
    }

    @MainActor
    func testNetworkErrorMessage() async {
        let fetcher = StubSleepVitalsFetcher(sleep: .failure(URLError(.cannotConnectToHost)))
        let viewModel = SleepDetailViewModel(fetcher: fetcher)
        await viewModel.refresh(baseURL: slice05Base)
        guard case .error(let message, _) = viewModel.state else {
            return XCTFail("expected error state, got \(viewModel.state)")
        }
        XCTAssertEqual(message, TodayViewModel.message(for: URLError(.cannotConnectToHost)))
    }

    @MainActor
    func testInvalidBaseURLNeverCallsFetcher() async {
        let fetcher = StubSleepVitalsFetcher()
        let viewModel = SleepDetailViewModel(fetcher: fetcher)
        await viewModel.refresh(baseURL: "ftp://nope", token: "t", date: "2026-03-01")
        guard case .error(_, let attemptedURL) = viewModel.state else {
            return XCTFail("expected error state, got \(viewModel.state)")
        }
        XCTAssertEqual(attemptedURL, "ftp://nope")
        XCTAssertTrue(fetcher.requestedURLs.isEmpty)
    }
}

// MARK: - VitalsViewModel

final class VitalsViewModelTests: XCTestCase {
    @MainActor
    func testIdleToLoadingToLoadedFetchesBothEndpoints() async throws {
        let fetcher = SuspendingVitalsFetcher()
        let viewModel = VitalsViewModel(fetcher: fetcher)
        let vitals = try Slice05Fixtures.vitals()
        let readiness = try Slice05Fixtures.readinessOK()
        XCTAssertEqual(viewModel.state, .idle)

        let task = Task { await viewModel.refresh(baseURL: slice05Base, token: "tok", date: "2026-02-28") }
        await fetcher.waitForCalls(1)
        XCTAssertEqual(viewModel.state, .loading)
        XCTAssertEqual(fetcher.vitalsGate.requestedURLs.map(\.absoluteString), ["http://localhost:8000/vitals?date=2026-02-28"])
        XCTAssertEqual(
            fetcher.readinessGate.requestedURLs.map(\.absoluteString),
            ["http://localhost:8000/readiness?date=2026-02-28"]
        )
        XCTAssertEqual(fetcher.vitalsGate.requestedTokens, ["tok"])
        XCTAssertEqual(fetcher.readinessGate.requestedTokens, ["tok"])

        fetcher.readinessGate.resumeNext(with: .success(readiness))
        fetcher.vitalsGate.resumeNext(with: .success(vitals))
        await task.value
        XCTAssertEqual(viewModel.state, .loaded(VitalsViewModel.Payload(vitals: vitals, readiness: readiness)))
        XCTAssertEqual(viewModel.payload?.vitals.alerts.count, 1)
    }

    @MainActor
    func testPullToRefreshKeepsLoadedData() async throws {
        let fetcher = SuspendingVitalsFetcher()
        let viewModel = VitalsViewModel(fetcher: fetcher)
        let vitals = try Slice05Fixtures.vitals()
        let first = VitalsViewModel.Payload(vitals: vitals, readiness: try Slice05Fixtures.readinessInsufficient())
        let second = VitalsViewModel.Payload(vitals: vitals, readiness: try Slice05Fixtures.readinessOK())

        let initial = Task { await viewModel.refresh(baseURL: slice05Base) }
        await fetcher.waitForCalls(1)
        fetcher.vitalsGate.resumeNext(with: .success(first.vitals))
        fetcher.readinessGate.resumeNext(with: .success(first.readiness))
        await initial.value
        XCTAssertEqual(viewModel.state, .loaded(first))

        let reload = Task { await viewModel.refresh(baseURL: slice05Base) }
        await fetcher.waitForCalls(2)
        XCTAssertEqual(viewModel.state, .loaded(first), "pull-to-refresh must not blank the screen")
        fetcher.vitalsGate.resumeNext(with: .success(second.vitals))
        fetcher.readinessGate.resumeNext(with: .success(second.readiness))
        await reload.value
        XCTAssertEqual(viewModel.state, .loaded(second))
    }

    @MainActor
    func testCancellationOnFirstLoadRestoresIdle() async throws {
        let fetcher = SuspendingVitalsFetcher()
        let viewModel = VitalsViewModel(fetcher: fetcher)
        let task = Task { await viewModel.refresh(baseURL: slice05Base) }
        await fetcher.waitForCalls(1)
        fetcher.vitalsGate.resumeNext(with: .failure(URLError(.cancelled)))
        fetcher.readinessGate.resumeNext(with: .success(try Slice05Fixtures.readinessOK()))
        await task.value
        XCTAssertEqual(viewModel.state, .idle)
    }

    @MainActor
    func testUnauthorizedMessage() async throws {
        let fetcher = StubSleepVitalsFetcher(
            vitals: .failure(TodayClientError.unauthorized),
            readiness: .success(try Slice05Fixtures.readinessOK())
        )
        let viewModel = VitalsViewModel(fetcher: fetcher)
        await viewModel.refresh(baseURL: slice05Base, token: "wrong")
        guard case .error(let message, let attemptedURL) = viewModel.state else {
            return XCTFail("expected error state, got \(viewModel.state)")
        }
        XCTAssertEqual(message, TodayClientError.unauthorizedMessage)
        XCTAssertEqual(attemptedURL, "http://localhost:8000/vitals")
    }

    @MainActor
    func testInvalidBaseURLNeverCallsFetcher() async {
        let fetcher = StubSleepVitalsFetcher()
        let viewModel = VitalsViewModel(fetcher: fetcher)
        await viewModel.refresh(baseURL: "  ", token: "t")
        guard case .error = viewModel.state else {
            return XCTFail("expected error state, got \(viewModel.state)")
        }
        XCTAssertTrue(fetcher.requestedURLs.isEmpty)
    }
}
