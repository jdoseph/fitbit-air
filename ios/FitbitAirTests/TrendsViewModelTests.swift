import Foundation
import XCTest
@testable import FitbitAir

// MARK: - Test double (no URLSession, no network)

/// Records every request; answers immediately via responders, or suspends calls of the kinds
/// listed in `suspendedKinds` until the test resumes them.
private final class MockTrendsFetcher: TrendsFetching, @unchecked Sendable {
    enum Kind: Hashable {
        case trend
        case report
    }

    struct Call {
        let kind: Kind
        let url: URL
        let token: String
    }

    private let lock = NSLock()
    private var storedCalls: [Call] = []
    private var storedSuspended: Set<Kind> = []
    private var storedTrendResponder: (URL) -> Result<TrendResponse, Error>
    private var storedReportResponder: (URL) -> Result<ReportResponse, Error>
    private var pendingTrend: [CheckedContinuation<TrendResponse, Error>] = []
    private var pendingReport: [(url: URL, continuation: CheckedContinuation<ReportResponse, Error>)] = []
    private var waiters: [(kind: Kind, count: Int, continuation: CheckedContinuation<Void, Never>)] = []

    init(
        trend: @escaping (URL) -> Result<TrendResponse, Error> = { .success(makeTrend(for: $0)) },
        report: @escaping (URL) -> Result<ReportResponse, Error> = { reportResult(for: $0) }
    ) {
        storedTrendResponder = trend
        storedReportResponder = report
    }

    var suspendedKinds: Set<Kind> {
        get { locked { storedSuspended } }
        set { locked { storedSuspended = newValue } }
    }

    var trendResponder: (URL) -> Result<TrendResponse, Error> {
        get { locked { storedTrendResponder } }
        set { locked { storedTrendResponder = newValue } }
    }

    var reportResponder: (URL) -> Result<ReportResponse, Error> {
        get { locked { storedReportResponder } }
        set { locked { storedReportResponder = newValue } }
    }

    var calls: [Call] { locked { storedCalls } }

    func requests(_ kind: Kind) -> [Call] {
        calls.filter { $0.kind == kind }
    }

    // MARK: TrendsFetching

    func fetchTrend(from url: URL, token: String) async throws -> TrendResponse {
        let (suspend, immediate) = locked { () -> (Bool, Result<TrendResponse, Error>?) in
            let suspend = storedSuspended.contains(.trend)
            return (suspend, suspend ? nil : storedTrendResponder(url))
        }
        if !suspend, let immediate {
            record(Call(kind: .trend, url: url, token: token))
            return try immediate.get()
        }
        return try await withCheckedThrowingContinuation { continuation in
            locked { pendingTrend.append(continuation) }
            record(Call(kind: .trend, url: url, token: token))
        }
    }

    func fetchReport(from url: URL, token: String) async throws -> ReportResponse {
        let (suspend, immediate) = locked { () -> (Bool, Result<ReportResponse, Error>?) in
            let suspend = storedSuspended.contains(.report)
            return (suspend, suspend ? nil : storedReportResponder(url))
        }
        if !suspend, let immediate {
            record(Call(kind: .report, url: url, token: token))
            return try immediate.get()
        }
        return try await withCheckedThrowingContinuation { continuation in
            locked { pendingReport.append((url: url, continuation: continuation)) }
            record(Call(kind: .report, url: url, token: token))
        }
    }

    // MARK: Control

    /// Suspends until at least `count` calls of `kind` have been made.
    func waitForCalls(_ kind: Kind, _ count: Int) async {
        await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
            lock.lock()
            if storedCalls.filter({ $0.kind == kind }).count >= count {
                lock.unlock()
                continuation.resume()
                return
            }
            waiters.append((kind: kind, count: count, continuation: continuation))
            lock.unlock()
        }
    }

    /// Resumes the suspended trend fetch at `index` (0 = oldest still pending).
    func resumeTrend(at index: Int = 0, with result: Result<TrendResponse, Error>) {
        let continuation: CheckedContinuation<TrendResponse, Error>? = locked {
            pendingTrend.indices.contains(index) ? pendingTrend.remove(at: index) : nil
        }
        continuation?.resume(with: result)
    }

    /// Resumes every suspended report fetch using the current `reportResponder`.
    func resumeAllReports() {
        let pending = locked { () -> [(url: URL, continuation: CheckedContinuation<ReportResponse, Error>)] in
            let all = pendingReport
            pendingReport = []
            return all
        }
        for item in pending {
            item.continuation.resume(with: reportResponder(item.url))
        }
    }

    private func record(_ call: Call) {
        lock.lock()
        storedCalls.append(call)
        let counts = Dictionary(grouping: storedCalls, by: \.kind).mapValues(\.count)
        let ready = waiters.filter { (counts[$0.kind] ?? 0) >= $0.count }
        waiters.removeAll { (counts[$0.kind] ?? 0) >= $0.count }
        lock.unlock()
        ready.forEach { $0.continuation.resume() }
    }

    private func locked<T>(_ body: () -> T) -> T {
        lock.lock()
        defer { lock.unlock() }
        return body()
    }
}

// MARK: - Builders

private let base = TodayEndpoint.defaultBaseURL

private func queryValue(_ url: URL, _ name: String) -> String? {
    URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems?.first { $0.name == name }?.value
}

private func makeTrend(metric: String = "recovery", range: String = "week", values: [Double?] = [70, nil, 80]) -> TrendResponse {
    let points = values.enumerated().map { index, value -> TrendPoint in
        let ymd = String(format: "2026-02-%02d", 20 + index)
        return TrendPoint(bucketStart: ymd, bucketEnd: ymd, value: value, sampleDays: value == nil ? 0 : 1)
    }
    let present = values.compactMap { $0 }
    return TrendResponse(
        metric: metric,
        label: TrendMetric(rawValue: metric)?.label ?? metric,
        unit: TrendMetric(rawValue: metric)?.unit ?? "",
        chartType: .line,
        range: range,
        granularity: range == "6m" ? "weekly" : "daily",
        startDate: points.first?.bucketStart ?? "2026-02-20",
        endDate: points.last?.bucketEnd ?? "2026-02-20",
        status: present.isEmpty ? .missingData : .ok,
        detail: present.isEmpty ? "No data recorded in this window." : nil,
        summary: TrendSummary(
            average: present.isEmpty ? nil : present.reduce(0, +) / Double(present.count),
            min: present.min(),
            max: present.max(),
            latest: present.last,
            latestDate: nil,
            nonNullDays: present.count,
            totalDays: values.count
        ),
        points: points
    )
}

/// Echoes the requested metric/range back so tests can tell responses apart.
private func makeTrend(for url: URL) -> TrendResponse {
    makeTrend(metric: queryValue(url, "metric") ?? "recovery", range: queryValue(url, "range") ?? "week")
}

private func fixture<T: Decodable>(_ name: String, as type: T.Type) -> T? {
    let bundle = Bundle(for: TrendsViewModelTests.self)
    guard let url = bundle.url(forResource: name, withExtension: "json")
        ?? bundle.url(forResource: name, withExtension: "json", subdirectory: "Fixtures"),
        let data = try? Data(contentsOf: url)
    else {
        return nil
    }
    return try? JSONDecoder().decode(T.self, from: data)
}

private func reportResult(for url: URL) -> Result<ReportResponse, Error> {
    let name = url.path.hasSuffix("/weekly") ? "report_weekly_ok" : "report_monthly_paused_budget"
    guard let report = fixture(name, as: ReportResponse.self) else {
        return .failure(TodayClientError.decoding("missing fixture \(name)"))
    }
    return .success(report)
}

// MARK: - Tests

final class TrendsViewModelTests: XCTestCase {
    @MainActor
    func testLoadTrendIdleToLoadingToLoadedForwardsToken() async {
        let fetcher = MockTrendsFetcher()
        fetcher.suspendedKinds = [.trend]
        let viewModel = TrendsViewModel(fetcher: fetcher)
        XCTAssertEqual(viewModel.trendState, .idle)
        XCTAssertEqual(viewModel.selectedMetric, .recovery)
        XCTAssertEqual(viewModel.selectedRange, .week)

        let task = Task { await viewModel.loadTrend(baseURL: base, token: "secret") }
        await fetcher.waitForCalls(.trend, 1)
        XCTAssertEqual(viewModel.trendState, .loading)
        XCTAssertEqual(
            fetcher.requests(.trend).map(\.url.absoluteString),
            ["http://localhost:8000/trends?metric=recovery&range=week"]
        )

        let trend = makeTrend()
        fetcher.resumeTrend(with: .success(trend))
        await task.value
        XCTAssertEqual(viewModel.trendState, .loaded(trend))
        XCTAssertEqual(viewModel.trend, trend)
        XCTAssertEqual(fetcher.calls.map(\.token), ["secret"])
        XCTAssertTrue(fetcher.requests(.report).isEmpty, "Charts never trigger report (coach) calls")
    }

    @MainActor
    func testLoadTrendIfNeededOnlyLoadsOnce() async {
        let fetcher = MockTrendsFetcher()
        let viewModel = TrendsViewModel(fetcher: fetcher)
        await viewModel.loadTrendIfNeeded(baseURL: base)
        await viewModel.loadTrendIfNeeded(baseURL: base)
        XCTAssertEqual(fetcher.requests(.trend).count, 1)
    }

    @MainActor
    func testDecodedFixtureTrendLoads() async throws {
        let fixtureTrend = try XCTUnwrap(fixture("trends_recovery_week_with_gaps", as: TrendResponse.self))
        let fetcher = MockTrendsFetcher(trend: { _ in .success(fixtureTrend) })
        let viewModel = TrendsViewModel(fetcher: fetcher)
        await viewModel.loadTrend(baseURL: base)
        XCTAssertEqual(viewModel.trend?.points.map(\.value), [72.0, nil, 62.0, 76.0, nil, 86.0, 80.0])
    }

    @MainActor
    func testPullToRefreshKeepsLoadedDataVisible() async {
        let fetcher = MockTrendsFetcher()
        let viewModel = TrendsViewModel(fetcher: fetcher)
        await viewModel.loadTrend(baseURL: base)
        let first = viewModel.trend
        XCTAssertNotNil(first)

        fetcher.suspendedKinds = [.trend]
        let task = Task { await viewModel.loadTrend(baseURL: base) }
        await fetcher.waitForCalls(.trend, 2)
        XCTAssertEqual(viewModel.trend, first, "same-selection refresh keeps the chart visible")

        let refreshed = makeTrend(values: [71, 72, 73])
        fetcher.resumeTrend(with: .success(refreshed))
        await task.value
        XCTAssertEqual(viewModel.trendState, .loaded(refreshed))
    }

    @MainActor
    func testFailedRefreshShowsErrorAndRetryRecovers() async {
        let fetcher = MockTrendsFetcher()
        let viewModel = TrendsViewModel(fetcher: fetcher)
        fetcher.trendResponder = { _ in .failure(TodayClientError.httpStatus(500)) }
        await viewModel.loadTrend(baseURL: base)
        XCTAssertEqual(
            viewModel.trendState,
            .error(message: "The server returned HTTP 500.", attemptedURL: "http://localhost:8000/trends?metric=recovery&range=week")
        )
        fetcher.trendResponder = { .success(makeTrend(for: $0)) }
        await viewModel.loadTrend(baseURL: base)
        XCTAssertNotNil(viewModel.trend)
    }

    @MainActor
    func testCancellationKeepsPreviousState() async {
        let fetcher = MockTrendsFetcher()
        let viewModel = TrendsViewModel(fetcher: fetcher)
        fetcher.trendResponder = { _ in .failure(CancellationError()) }
        await viewModel.loadTrend(baseURL: base)
        XCTAssertEqual(viewModel.trendState, .idle, "cancelled first load falls back to idle")

        fetcher.trendResponder = { .success(makeTrend(for: $0)) }
        await viewModel.loadTrend(baseURL: base)
        let loaded = viewModel.trendState

        fetcher.trendResponder = { _ in .failure(URLError(.cancelled)) }
        await viewModel.loadTrend(baseURL: base)
        XCTAssertEqual(viewModel.trendState, loaded)

        // A cancelled switch to another metric restores the previously loaded chart.
        await viewModel.selectMetric(.hrv, baseURL: base)
        XCTAssertEqual(viewModel.trendState, loaded)
        XCTAssertEqual(viewModel.selectedMetric, .hrv)
    }

    @MainActor
    func testRapidMetricAndRangeSwitchDropsStaleResponses() async {
        let fetcher = MockTrendsFetcher()
        let viewModel = TrendsViewModel(fetcher: fetcher)
        await viewModel.loadTrend(baseURL: base)
        fetcher.suspendedKinds = [.trend]

        let first = Task { await viewModel.selectMetric(.hrv, baseURL: base) }
        await fetcher.waitForCalls(.trend, 2)
        XCTAssertEqual(viewModel.trendState, .loading, "switching metric shows loading, not stale data")
        let second = Task { await viewModel.selectRange(.sixMonths, baseURL: base) }
        await fetcher.waitForCalls(.trend, 3)
        XCTAssertEqual(viewModel.selectedMetric, .hrv)
        XCTAssertEqual(viewModel.selectedRange, .sixMonths)
        XCTAssertEqual(
            fetcher.requests(.trend).last?.url.absoluteString,
            "http://localhost:8000/trends?metric=hrv&range=6m"
        )

        // Newer request (index 1) answers first, then the stale one arrives.
        let newer = makeTrend(metric: "hrv", range: "6m")
        fetcher.resumeTrend(at: 1, with: .success(newer))
        await second.value
        fetcher.resumeTrend(at: 0, with: .success(makeTrend(metric: "hrv", range: "week")))
        await first.value
        XCTAssertEqual(viewModel.trendState, .loaded(newer))

        // A stale failure is ignored too.
        let third = Task { await viewModel.selectMetric(.rhr, baseURL: base) }
        await fetcher.waitForCalls(.trend, 4)
        let fourth = Task { await viewModel.selectMetric(.steps, baseURL: base) }
        await fetcher.waitForCalls(.trend, 5)
        let steps = makeTrend(metric: "steps", range: "6m")
        fetcher.resumeTrend(at: 1, with: .success(steps))
        await fourth.value
        fetcher.resumeTrend(at: 0, with: .failure(TodayClientError.httpStatus(500)))
        await third.value
        XCTAssertEqual(viewModel.trendState, .loaded(steps))
    }

    @MainActor
    func testSelectingSameMetricOrRangeDoesNotRefetch() async {
        let fetcher = MockTrendsFetcher()
        let viewModel = TrendsViewModel(fetcher: fetcher)
        await viewModel.loadTrend(baseURL: base)
        await viewModel.selectMetric(.recovery, baseURL: base)
        await viewModel.selectRange(.week, baseURL: base)
        XCTAssertEqual(fetcher.requests(.trend).count, 1)
        await viewModel.selectRange(.month, baseURL: base)
        XCTAssertEqual(fetcher.requests(.trend).last.flatMap { queryValue($0.url, "range") }, "month")
        XCTAssertEqual(viewModel.trend?.range, "month")
    }

    @MainActor
    func testUnauthorizedShowsTokenMessage() async {
        let fetcher = MockTrendsFetcher(
            trend: { _ in .failure(TodayClientError.unauthorized) },
            report: { _ in .failure(TodayClientError.unauthorized) }
        )
        let viewModel = TrendsViewModel(fetcher: fetcher)
        await viewModel.loadTrend(baseURL: base, token: "wrong")
        guard case .error(let message, _) = viewModel.trendState else {
            return XCTFail("expected error, got \(viewModel.trendState)")
        }
        XCTAssertEqual(message, TodayClientError.unauthorizedMessage)

        await viewModel.loadReports(baseURL: base, token: "wrong")
        guard case .error(let reportMessage, _) = viewModel.weeklyReportState else {
            return XCTFail("expected error, got \(viewModel.weeklyReportState)")
        }
        XCTAssertEqual(reportMessage, TodayClientError.unauthorizedMessage)
    }

    @MainActor
    func testInvalidBaseURLNeverCallsFetcher() async {
        let fetcher = MockTrendsFetcher()
        let viewModel = TrendsViewModel(fetcher: fetcher)
        await viewModel.loadTrend(baseURL: "not a url")
        guard case .error(let message, let attempted) = viewModel.trendState else {
            return XCTFail("expected error, got \(viewModel.trendState)")
        }
        XCTAssertTrue(message.contains("Invalid backend URL"))
        XCTAssertEqual(attempted, "not a url")

        await viewModel.loadReports(baseURL: "   ")
        guard case .error(let emptyMessage, _) = viewModel.monthlyReportState else {
            return XCTFail("expected error, got \(viewModel.monthlyReportState)")
        }
        XCTAssertTrue(emptyMessage.contains("Backend URL is empty"))
        if case .error = viewModel.weeklyReportState {} else {
            XCTFail("expected weekly error, got \(viewModel.weeklyReportState)")
        }
        XCTAssertTrue(fetcher.calls.isEmpty)
    }

    @MainActor
    func testLoadReportsDecodesWeeklyOkAndMonthlyPausedBudget() async throws {
        let fetcher = MockTrendsFetcher()
        fetcher.suspendedKinds = [.report]
        let viewModel = TrendsViewModel(fetcher: fetcher)
        XCTAssertEqual(viewModel.weeklyReportState, .idle)
        XCTAssertEqual(viewModel.monthlyReportState, .idle)

        let task = Task { await viewModel.loadReports(baseURL: base, token: "secret") }
        await fetcher.waitForCalls(.report, 2)
        XCTAssertEqual(viewModel.weeklyReportState, .loading)
        XCTAssertEqual(viewModel.monthlyReportState, .loading)
        XCTAssertEqual(
            Set(fetcher.requests(.report).map(\.url.absoluteString)),
            ["http://localhost:8000/reports/weekly", "http://localhost:8000/reports/monthly"]
        )
        fetcher.resumeAllReports()
        await task.value

        let weekly = try XCTUnwrap(viewModel.weeklyReport)
        XCTAssertEqual(weekly.summaryStatus, .ok)
        XCTAssertEqual(weekly.cardioLoad?.status, .inTarget)
        XCTAssertNotNil(weekly.summary)
        let monthly = try XCTUnwrap(viewModel.monthlyReport)
        XCTAssertEqual(monthly.summaryStatus, .pausedBudget)
        XCTAssertNil(monthly.summary)
        XCTAssertNil(monthly.cardioLoad)
        XCTAssertEqual(viewModel.reportState(for: .monthly), .loaded(monthly))
        XCTAssertEqual(
            TrendsFormatting.summaryStatusMessage(status: monthly.summaryStatus, detail: monthly.summaryDetail)?
                .hasPrefix("Coach paused"),
            true
        )
        XCTAssertEqual(fetcher.requests(.report).map(\.token), ["secret", "secret"])
        XCTAssertTrue(fetcher.requests(.trend).isEmpty)
    }

    @MainActor
    func testReportsLoadLazilyOnceAndRefreshKeepsData() async {
        let fetcher = MockTrendsFetcher()
        let viewModel = TrendsViewModel(fetcher: fetcher)
        await viewModel.loadReportsIfNeeded(baseURL: base)
        await viewModel.loadReportsIfNeeded(baseURL: base)
        XCTAssertEqual(fetcher.requests(.report).count, 2, "opening Reports twice loads each report once")
        let weekly = viewModel.weeklyReport
        XCTAssertNotNil(weekly)

        // Pull-to-refresh keeps loaded reports visible while reloading.
        fetcher.suspendedKinds = [.report]
        let task = Task { await viewModel.loadReports(baseURL: base) }
        await fetcher.waitForCalls(.report, 4)
        XCTAssertEqual(viewModel.weeklyReport, weekly)
        XCTAssertNotNil(viewModel.monthlyReport)
        fetcher.resumeAllReports()
        await task.value
        XCTAssertEqual(viewModel.weeklyReport, weekly)
    }

    @MainActor
    func testReportsAreIndependent() async {
        let fetcher = MockTrendsFetcher(report: { url in
            url.path.hasSuffix("/monthly") ? .failure(TodayClientError.httpStatus(503)) : reportResult(for: url)
        })
        let viewModel = TrendsViewModel(fetcher: fetcher)
        await viewModel.loadReports(baseURL: base)
        XCTAssertNotNil(viewModel.weeklyReport)
        XCTAssertEqual(
            viewModel.monthlyReportState,
            .error(message: "The server returned HTTP 503.", attemptedURL: "http://localhost:8000/reports/monthly")
        )

        // Retrying only the failed report leaves the other untouched.
        fetcher.reportResponder = { reportResult(for: $0) }
        await viewModel.loadReport(.monthly, baseURL: base)
        XCTAssertNotNil(viewModel.monthlyReport)
        XCTAssertEqual(fetcher.requests(.report).filter { $0.url.path.hasSuffix("/weekly") }.count, 1)
    }

    @MainActor
    func testReportCancellationRestoresPreviousState() async {
        let fetcher = MockTrendsFetcher(report: { _ in .failure(CancellationError()) })
        let viewModel = TrendsViewModel(fetcher: fetcher)
        await viewModel.loadReports(baseURL: base)
        XCTAssertEqual(viewModel.weeklyReportState, .idle)
        XCTAssertEqual(viewModel.monthlyReportState, .idle)
    }
}
