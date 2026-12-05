import Foundation
import Combine

/// Which report a request is for.
enum ReportPeriod: String, CaseIterable, Identifiable, Sendable {
    case weekly
    case monthly

    var id: String { rawValue }

    var title: String {
        switch self {
        case .weekly: return "Weekly Report"
        case .monthly: return "Monthly Report"
        }
    }
}

/// Drives the Trends tab: the Charts pane (`GET /trends`) and the lazily loaded Reports pane
/// (`GET /reports/weekly` + `GET /reports/monthly`).
@MainActor
final class TrendsViewModel: ObservableObject {
    @Published private(set) var selectedMetric: TrendMetric
    @Published private(set) var selectedRange: TrendRange
    @Published private(set) var trendState: LoadState<TrendResponse> = .idle
    @Published private(set) var weeklyReportState: LoadState<ReportResponse> = .idle
    @Published private(set) var monthlyReportState: LoadState<ReportResponse> = .idle

    private let fetcher: any TrendsFetching
    /// Monotonic IDs so an out-of-order response from an earlier selection never wins.
    private var trendRequestID = 0
    private var weeklyRequestID = 0
    private var monthlyRequestID = 0

    init(fetcher: any TrendsFetching, metric: TrendMetric = .recovery, range: TrendRange = .week) {
        self.fetcher = fetcher
        self.selectedMetric = metric
        self.selectedRange = range
    }

    convenience init() {
        self.init(fetcher: URLSessionTrendsClient())
    }

    var trend: TrendResponse? { trendState.value }
    var weeklyReport: ReportResponse? { weeklyReportState.value }
    var monthlyReport: ReportResponse? { monthlyReportState.value }

    func reportState(for period: ReportPeriod) -> LoadState<ReportResponse> {
        switch period {
        case .weekly: return weeklyReportState
        case .monthly: return monthlyReportState
        }
    }

    // MARK: - Charts

    /// Loads `GET /trends` for the current metric + range.
    ///
    /// - A same-selection reload (pull-to-refresh) keeps the loaded chart visible.
    /// - Switching metric/range shows `.loading`; a stale response from an earlier selection
    ///   is dropped via the monotonic request ID.
    /// - Cancellation never clobbers state; a cancelled first load restores the prior state.
    func loadTrend(baseURL: String, token: String = "") async {
        let metric = selectedMetric
        let range = selectedRange
        let url: URL
        do {
            url = try TrendsEndpoint.trendsURL(baseURL: baseURL, metric: metric, range: range)
        } catch {
            trendRequestID += 1
            trendState = .error(message: TodayViewModel.message(for: error), attemptedURL: baseURL)
            return
        }

        trendRequestID += 1
        let requestID = trendRequestID
        let previousState = trendState
        let isSameSelectionRefresh = trendState.value.map {
            $0.metric == metric.rawValue && $0.range == range.rawValue
        } ?? false
        if !isSameSelectionRefresh {
            trendState = .loading
        }

        do {
            let response = try await fetcher.fetchTrend(from: url, token: token)
            guard requestID == trendRequestID else { return }
            trendState = .loaded(response)
        } catch {
            guard requestID == trendRequestID else { return }
            if TodayViewModel.isCancellation(error) {
                if case .loading = trendState {
                    trendState = previousState
                }
                return
            }
            trendState = .error(message: TodayViewModel.message(for: error), attemptedURL: url.absoluteString)
        }
    }

    /// Loads the chart only if nothing has been requested yet (tab appearance).
    func loadTrendIfNeeded(baseURL: String, token: String = "") async {
        guard case .idle = trendState else { return }
        await loadTrend(baseURL: baseURL, token: token)
    }

    func selectMetric(_ metric: TrendMetric, baseURL: String, token: String = "") async {
        guard metric != selectedMetric else { return }
        selectedMetric = metric
        await loadTrend(baseURL: baseURL, token: token)
    }

    func selectRange(_ range: TrendRange, baseURL: String, token: String = "") async {
        guard range != selectedRange else { return }
        selectedRange = range
        await loadTrend(baseURL: baseURL, token: token)
    }

    // MARK: - Reports

    /// Loads (or refreshes) both reports concurrently. Only called when the Reports pane is
    /// opened, so viewing Charts never triggers a coach summary call.
    func loadReports(baseURL: String, token: String = "") async {
        async let weekly: Void = loadReport(.weekly, baseURL: baseURL, token: token)
        async let monthly: Void = loadReport(.monthly, baseURL: baseURL, token: token)
        _ = await (weekly, monthly)
    }

    /// Loads reports only if they have never been requested (first Reports pane appearance).
    func loadReportsIfNeeded(baseURL: String, token: String = "") async {
        let weeklyIdle: Bool
        if case .idle = weeklyReportState { weeklyIdle = true } else { weeklyIdle = false }
        let monthlyIdle: Bool
        if case .idle = monthlyReportState { monthlyIdle = true } else { monthlyIdle = false }
        switch (weeklyIdle, monthlyIdle) {
        case (true, true):
            await loadReports(baseURL: baseURL, token: token)
        case (true, false):
            await loadReport(.weekly, baseURL: baseURL, token: token)
        case (false, true):
            await loadReport(.monthly, baseURL: baseURL, token: token)
        case (false, false):
            return
        }
    }

    func loadReport(_ period: ReportPeriod, baseURL: String, token: String = "") async {
        let url: URL
        do {
            switch period {
            case .weekly: url = try TrendsEndpoint.weeklyReportURL(baseURL: baseURL)
            case .monthly: url = try TrendsEndpoint.monthlyReportURL(baseURL: baseURL)
            }
        } catch {
            _ = nextRequestID(period)
            setReportState(.error(message: TodayViewModel.message(for: error), attemptedURL: baseURL), for: period)
            return
        }

        let requestID = nextRequestID(period)
        let previousState = reportState(for: period)
        if previousState.value == nil {
            setReportState(.loading, for: period)
        }

        do {
            let response = try await fetcher.fetchReport(from: url, token: token)
            guard requestID == currentRequestID(period) else { return }
            setReportState(.loaded(response), for: period)
        } catch {
            guard requestID == currentRequestID(period) else { return }
            if TodayViewModel.isCancellation(error) {
                if case .loading = reportState(for: period) {
                    setReportState(previousState, for: period)
                }
                return
            }
            setReportState(
                .error(message: TodayViewModel.message(for: error), attemptedURL: url.absoluteString),
                for: period
            )
        }
    }

    // MARK: - Private

    private func nextRequestID(_ period: ReportPeriod) -> Int {
        switch period {
        case .weekly:
            weeklyRequestID += 1
            return weeklyRequestID
        case .monthly:
            monthlyRequestID += 1
            return monthlyRequestID
        }
    }

    private func currentRequestID(_ period: ReportPeriod) -> Int {
        switch period {
        case .weekly: return weeklyRequestID
        case .monthly: return monthlyRequestID
        }
    }

    private func setReportState(_ state: LoadState<ReportResponse>, for period: ReportPeriod) {
        switch period {
        case .weekly: weeklyReportState = state
        case .monthly: monthlyReportState = state
        }
    }
}
