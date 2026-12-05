import Foundation

// Decodable mirror of the Slice 9 backend `GET /trends` and `GET /reports/{weekly,monthly}`
// contract (`src/fitbit_air/trends_models.py`). Explicit CodingKeys map snake_case keys so a
// default `JSONDecoder()` always works.

// MARK: - Forward-compatible enums

/// `chart_type` of a trend: `"line"` or `"bar"`.
enum TrendChartType: Equatable, Sendable, Decodable {
    case line
    case bar
    /// A chart type this app version does not know yet (forward compatible).
    case unknown(String)

    init(rawValue raw: String) {
        switch raw {
        case "line": self = .line
        case "bar": self = .bar
        default: self = .unknown(raw)
        }
    }

    init(from decoder: Decoder) throws {
        let raw = try decoder.singleValueContainer().decode(String.self)
        self.init(rawValue: raw)
    }
}

/// `status` of a trend, report metric, workouts or VO2 max section.
enum TrendStatus: Equatable, Sendable, Decodable {
    case ok
    case missingData
    case unknown(String)

    init(rawValue raw: String) {
        switch raw {
        case "ok": self = .ok
        case "missing_data": self = .missingData
        default: self = .unknown(raw)
        }
    }

    init(from decoder: Decoder) throws {
        let raw = try decoder.singleValueContainer().decode(String.self)
        self.init(rawValue: raw)
    }
}

/// Weekly Target Cardio Load band status.
enum CardioLoadStatus: Equatable, Sendable, Decodable {
    case below
    case inTarget
    case above
    case insufficientData
    case invalidData
    case unknown(String)

    init(rawValue raw: String) {
        switch raw {
        case "below": self = .below
        case "in": self = .inTarget
        case "above": self = .above
        case "insufficient_data": self = .insufficientData
        case "invalid_data": self = .invalidData
        default: self = .unknown(raw)
        }
    }

    init(from decoder: Decoder) throws {
        let raw = try decoder.singleValueContainer().decode(String.self)
        self.init(rawValue: raw)
    }
}

/// Coach summary status on a report.
enum ReportSummaryStatus: Equatable, Sendable, Decodable {
    case ok
    case cached
    case pausedBudget
    case dailyLimit
    case unavailable
    case noData
    case unknown(String)

    init(rawValue raw: String) {
        switch raw {
        case "ok": self = .ok
        case "cached": self = .cached
        case "paused_budget": self = .pausedBudget
        case "daily_limit": self = .dailyLimit
        case "unavailable": self = .unavailable
        case "no_data": self = .noData
        default: self = .unknown(raw)
        }
    }

    init(from decoder: Decoder) throws {
        let raw = try decoder.singleValueContainer().decode(String.self)
        self.init(rawValue: raw)
    }

    /// `true` when a summary text is expected (`ok` / `cached`).
    var hasSummary: Bool {
        self == .ok || self == .cached
    }
}

// MARK: - Request-side catalog

/// The 12 canonical `GET /trends?metric=` keys.
enum TrendMetric: String, CaseIterable, Identifiable, Sendable {
    case recovery
    case readiness
    case strain
    case sleepScore = "sleep_score"
    case sleepDuration = "sleep_duration"
    case hrv
    case rhr
    case azm
    case steps
    case workoutsCount = "workouts_count"
    case workoutsMinutes = "workouts_minutes"
    case vo2max

    var id: String { rawValue }

    var label: String {
        switch self {
        case .recovery: return "Recovery"
        case .readiness: return "Readiness"
        case .strain: return "Strain"
        case .sleepScore: return "Sleep Score"
        case .sleepDuration: return "Sleep Duration"
        case .hrv: return "HRV"
        case .rhr: return "Resting HR"
        case .azm: return "Active Zone Minutes"
        case .steps: return "Steps"
        case .workoutsCount: return "Workouts"
        case .workoutsMinutes: return "Workout Minutes"
        case .vo2max: return "VO2 Max"
        }
    }

    var unit: String {
        switch self {
        case .recovery, .readiness, .sleepScore: return "score"
        case .strain: return "strain"
        case .sleepDuration: return "hr"
        case .hrv: return "ms"
        case .rhr: return "bpm"
        case .azm, .workoutsMinutes: return "min"
        case .steps: return "steps"
        case .workoutsCount: return "workouts"
        case .vo2max: return "mL/kg/min"
        }
    }
}

/// `GET /trends?range=` keys with their compact segmented-control titles.
enum TrendRange: String, CaseIterable, Identifiable, Sendable {
    case week
    case month
    case sixMonths = "6m"

    var id: String { rawValue }

    var title: String {
        switch self {
        case .week: return "W"
        case .month: return "M"
        case .sixMonths: return "6M"
        }
    }
}

// MARK: - GET /trends

struct TrendPoint: Decodable, Equatable, Sendable, Identifiable {
    var id: String { bucketStart }

    let bucketStart: String
    let bucketEnd: String
    let value: Double?
    let sampleDays: Int

    enum CodingKeys: String, CodingKey {
        case bucketStart = "bucket_start"
        case bucketEnd = "bucket_end"
        case value
        case sampleDays = "sample_days"
    }
}

struct TrendSummary: Decodable, Equatable, Sendable {
    let average: Double?
    let min: Double?
    let max: Double?
    let latest: Double?
    let latestDate: String?
    let nonNullDays: Int
    let totalDays: Int

    enum CodingKeys: String, CodingKey {
        case average
        case min
        case max
        case latest
        case latestDate = "latest_date"
        case nonNullDays = "non_null_days"
        case totalDays = "total_days"
    }
}

struct TrendResponse: Decodable, Equatable, Sendable {
    let metric: String
    let label: String
    let unit: String
    let chartType: TrendChartType
    let range: String
    let granularity: String
    let startDate: String
    let endDate: String
    let status: TrendStatus
    let detail: String?
    let summary: TrendSummary
    let points: [TrendPoint]

    enum CodingKeys: String, CodingKey {
        case metric
        case label
        case unit
        case chartType = "chart_type"
        case range
        case granularity
        case startDate = "start_date"
        case endDate = "end_date"
        case status
        case detail
        case summary
        case points
    }

    /// Known metric for this response, if this app version recognizes it.
    var trendMetric: TrendMetric? { TrendMetric(rawValue: metric) }
}

// MARK: - GET /reports/*

struct CardioLoadTarget: Decodable, Equatable, Sendable {
    let status: CardioLoadStatus
    let unit: String
    let actualLoad: Double?
    let targetLow: Double?
    let targetHigh: Double?
    let baselineWeeklyLoad: Double?
    let priorWeeksCounted: Int
    let currentWeekDays: Int
    let detail: String?

    enum CodingKeys: String, CodingKey {
        case status
        case unit
        case actualLoad = "actual_load"
        case targetLow = "target_low"
        case targetHigh = "target_high"
        case baselineWeeklyLoad = "baseline_weekly_load"
        case priorWeeksCounted = "prior_weeks_counted"
        case currentWeekDays = "current_week_days"
        case detail
    }
}

struct ReportMetricSummary: Decodable, Equatable, Sendable {
    let average: Double?
    let previousAverage: Double?
    let change: Double?
    let unit: String
    let daysWithData: Int
    let previousDaysWithData: Int
    let status: TrendStatus

    enum CodingKeys: String, CodingKey {
        case average
        case previousAverage = "previous_average"
        case change
        case unit
        case daysWithData = "days_with_data"
        case previousDaysWithData = "previous_days_with_data"
        case status
    }
}

/// One labeled row of the per-metric report grid.
struct ReportMetricRow: Equatable, Sendable, Identifiable {
    var id: String { metric.rawValue }

    let metric: TrendMetric
    let summary: ReportMetricSummary
}

struct ReportMetrics: Decodable, Equatable, Sendable {
    let recovery: ReportMetricSummary
    let readiness: ReportMetricSummary
    let strain: ReportMetricSummary
    let sleepScore: ReportMetricSummary
    let sleepDuration: ReportMetricSummary
    let hrv: ReportMetricSummary
    let rhr: ReportMetricSummary
    let azm: ReportMetricSummary
    let steps: ReportMetricSummary

    enum CodingKeys: String, CodingKey {
        case recovery
        case readiness
        case strain
        case sleepScore = "sleep_score"
        case sleepDuration = "sleep_duration"
        case hrv
        case rhr
        case azm
        case steps
    }

    /// Rows in the backend's display order.
    var rows: [ReportMetricRow] {
        [
            ReportMetricRow(metric: .recovery, summary: recovery),
            ReportMetricRow(metric: .readiness, summary: readiness),
            ReportMetricRow(metric: .strain, summary: strain),
            ReportMetricRow(metric: .sleepScore, summary: sleepScore),
            ReportMetricRow(metric: .sleepDuration, summary: sleepDuration),
            ReportMetricRow(metric: .hrv, summary: hrv),
            ReportMetricRow(metric: .rhr, summary: rhr),
            ReportMetricRow(metric: .azm, summary: azm),
            ReportMetricRow(metric: .steps, summary: steps),
        ]
    }
}

struct ReportWorkouts: Decodable, Equatable, Sendable {
    let count: Int?
    let previousCount: Int?
    let countChange: Int?
    let totalMinutes: Double?
    let previousTotalMinutes: Double?
    let minutesChange: Double?
    let trackedDays: Int
    let previousTrackedDays: Int
    let status: TrendStatus

    enum CodingKeys: String, CodingKey {
        case count
        case previousCount = "previous_count"
        case countChange = "count_change"
        case totalMinutes = "total_minutes"
        case previousTotalMinutes = "previous_total_minutes"
        case minutesChange = "minutes_change"
        case trackedDays = "tracked_days"
        case previousTrackedDays = "previous_tracked_days"
        case status
    }
}

struct ReportVo2Max: Decodable, Equatable, Sendable {
    let latest: Double?
    let latestDate: String?
    let cardioFitnessLevel: String?
    let previousLatest: Double?
    let previousLatestDate: String?
    let change: Double?
    let status: TrendStatus
    let detail: String?

    enum CodingKeys: String, CodingKey {
        case latest
        case latestDate = "latest_date"
        case cardioFitnessLevel = "cardio_fitness_level"
        case previousLatest = "previous_latest"
        case previousLatestDate = "previous_latest_date"
        case change
        case status
        case detail
    }
}

struct ReportResponse: Decodable, Equatable, Sendable {
    let periodType: String
    let periodStart: String
    let periodEnd: String
    let previousPeriodStart: String
    let previousPeriodEnd: String
    let metrics: ReportMetrics
    let workouts: ReportWorkouts
    let cardioLoad: CardioLoadTarget?
    let vo2max: ReportVo2Max
    let summary: String?
    let summaryStatus: ReportSummaryStatus
    let summaryDetail: String?
    let summaryCreatedAt: String?

    enum CodingKeys: String, CodingKey {
        case periodType = "period_type"
        case periodStart = "period_start"
        case periodEnd = "period_end"
        case previousPeriodStart = "previous_period_start"
        case previousPeriodEnd = "previous_period_end"
        case metrics
        case workouts
        case cardioLoad = "cardio_load"
        case vo2max
        case summary
        case summaryStatus = "summary_status"
        case summaryDetail = "summary_detail"
        case summaryCreatedAt = "summary_created_at"
    }
}

// MARK: - Pure formatting & chart helpers

/// A contiguous run of non-null trend points, plotted as its own line series so missing
/// days render as genuine gaps instead of straight lines interpolated across them.
struct TrendLineSegment: Equatable, Sendable, Identifiable {
    let id: Int
    let points: [TrendPoint]
}

enum TrendsFormatting {
    static let missingValue = "—"

    private static let monthAbbreviations = [
        "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
    ]

    /// Gregorian/UTC calendar: bucket dates are UTC midnights, so chart units and axis ticks use it too.
    static var utcCalendar: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.locale = Locale(identifier: "en_US_POSIX")
        calendar.timeZone = TimeZone(secondsFromGMT: 0) ?? .gmt
        return calendar
    }

    /// Strict `YYYY-MM-DD` -> UTC midnight (`en_US_POSIX`, Gregorian); `nil` for invalid days.
    static func parseISODate(_ ymd: String) -> Date? {
        let trimmed = ymd.trimmingCharacters(in: .whitespacesAndNewlines)
        let parts = trimmed.split(separator: "-", omittingEmptySubsequences: false)
        guard parts.count == 3,
              parts[0].count == 4, parts[1].count == 2, parts[2].count == 2,
              parts.allSatisfy({ $0.allSatisfy(\.isASCII) && $0.allSatisfy(\.isNumber) }),
              let year = Int(parts[0]), let month = Int(parts[1]), let day = Int(parts[2])
        else {
            return nil
        }
        let calendar = utcCalendar
        guard let date = calendar.date(from: DateComponents(year: year, month: month, day: day)) else {
            return nil
        }
        let check = calendar.dateComponents([.year, .month, .day], from: date)
        guard check.year == year, check.month == month, check.day == day else { return nil }
        return date
    }

    /// `date` shifted by whole UTC days.
    static func addingDays(_ days: Int, to date: Date) -> Date {
        utcCalendar.date(byAdding: .day, value: days, to: date) ?? date.addingTimeInterval(Double(days) * 86_400)
    }

    /// Splits `points` into contiguous non-null runs (ids `0, 1, ...`); all-null -> `[]`.
    static func lineSegments(from points: [TrendPoint]) -> [TrendLineSegment] {
        var segments: [TrendLineSegment] = []
        var current: [TrendPoint] = []
        for point in points {
            if point.value != nil {
                current.append(point)
            } else if !current.isEmpty {
                segments.append(TrendLineSegment(id: segments.count, points: current))
                current = []
            }
        }
        if !current.isEmpty {
            segments.append(TrendLineSegment(id: segments.count, points: current))
        }
        return segments
    }

    /// Fraction digits used for a backend unit.
    static func decimals(forUnit unit: String) -> Int {
        switch unit {
        case "steps": return 0
        case "hr": return 2
        default: return 1
        }
    }

    /// Unit suffix shown after a number (`score` / `strain` are unitless in the UI).
    static func displayUnit(_ unit: String) -> String {
        switch unit {
        case "score", "strain": return ""
        default: return unit
        }
    }

    /// e.g. `"75.0"`, `"64.5 ms"`, `"7.35 hr"`, `"10,234 steps"`; `nil` -> `"—"`.
    static func formatValue(_ value: Double?, unit: String) -> String {
        guard let value, value.isFinite else { return missingValue }
        return withUnit(number(abs(value) < 0.000_000_1 ? 0 : value, decimals: decimals(forUnit: unit)), unit: unit)
    }

    /// e.g. `"+4.4"`, `"-0.9 bpm"`, `"+1,000 steps"`, `"0.0"`; `nil` -> `"—"`.
    static func formatSignedChange(_ value: Double?, unit: String) -> String {
        guard let value, value.isFinite else { return missingValue }
        let digits = decimals(forUnit: unit)
        let magnitude = number(abs(value), decimals: digits)
        let isZero = magnitude == number(0, decimals: digits)
        let sign = isZero ? "" : (value > 0 ? "+" : "-")
        return withUnit(sign + magnitude, unit: unit)
    }

    /// e.g. `"Feb 23 – Mar 1, 2026"`, `"Dec 29, 2025 – Jan 4, 2026"`; raw strings if unparseable.
    static func formatPeriodRange(start: String, end: String) -> String {
        guard let startDate = parseISODate(start), let endDate = parseISODate(end) else {
            return "\(start) – \(end)"
        }
        let calendar = utcCalendar
        let s = calendar.dateComponents([.year, .month, .day], from: startDate)
        let e = calendar.dateComponents([.year, .month, .day], from: endDate)
        let startText = "\(monthName(s.month)) \(s.day ?? 0)"
        let endText = "\(monthName(e.month)) \(e.day ?? 0), \(e.year ?? 0)"
        if s.year == e.year {
            return "\(startText) – \(endText)"
        }
        return "\(startText), \(s.year ?? 0) – \(endText)"
    }

    /// e.g. `"Mar 1"` for axis labels and "latest" captions; raw string if unparseable.
    static func formatShortDate(_ ymd: String) -> String {
        guard let date = parseISODate(ymd) else { return ymd }
        return formatShortDate(date)
    }

    static func formatShortDate(_ date: Date) -> String {
        let c = utcCalendar.dateComponents([.month, .day], from: date)
        return "\(monthName(c.month)) \(c.day ?? 0)"
    }

    /// e.g. `"238–322 TRIMP"`, or `"Need more history"` when no band could be computed.
    static func formatCardioBand(_ cardio: CardioLoadTarget) -> String {
        guard let low = cardio.targetLow, let high = cardio.targetHigh else {
            return "Need more history"
        }
        return "\(number(low, decimals: 0))–\(number(high, decimals: 0)) TRIMP"
    }

    static func cardioStatusLabel(_ status: CardioLoadStatus) -> String {
        switch status {
        case .below: return "Below"
        case .inTarget: return "In"
        case .above: return "Above"
        case .insufficientData: return "Need more history"
        case .invalidData: return "Invalid data"
        case .unknown: return "Unknown"
        }
    }

    /// Plain banner text for a missing summary; `nil` when a summary is shown (`ok` / `cached`).
    static func summaryStatusMessage(status: ReportSummaryStatus, detail: String?) -> String? {
        let trimmedDetail = detail?.trimmingCharacters(in: .whitespacesAndNewlines)
        let fallbackDetail = (trimmedDetail?.isEmpty ?? true) ? nil : trimmedDetail
        switch status {
        case .ok, .cached:
            return nil
        case .pausedBudget:
            return "Coach paused: monthly budget reached. Report numbers are still up to date; summaries resume next month."
        case .dailyLimit:
            return "Daily coach limit reached. The summary will be generated when you check back tomorrow."
        case .noData:
            return "No data recorded in this period to summarize."
        case .unavailable, .unknown:
            return fallbackDetail ?? "Coach summary is unavailable right now."
        }
    }

    /// `"6 of 7 days"`.
    static func formatCoverage(_ summary: TrendSummary) -> String {
        "\(summary.nonNullDays) of \(summary.totalDays) days"
    }

    // MARK: Private

    private static func monthName(_ month: Int?) -> String {
        guard let month, (1...12).contains(month) else { return "?" }
        return monthAbbreviations[month - 1]
    }

    private static func withUnit(_ text: String, unit: String) -> String {
        let suffix = displayUnit(unit)
        return suffix.isEmpty ? text : "\(text) \(suffix)"
    }

    /// Locale-independent fixed-point formatting with `,` thousands grouping.
    private static func number(_ value: Double, decimals: Int) -> String {
        let raw = String(format: "%.\(decimals)f", abs(value))
        let pieces = raw.split(separator: ".", maxSplits: 1, omittingEmptySubsequences: false)
        let integerPart = String(pieces[0])
        var grouped = ""
        for (index, character) in integerPart.reversed().enumerated() {
            if index > 0 && index % 3 == 0 {
                grouped.append(",")
            }
            grouped.append(character)
        }
        var result = String(grouped.reversed())
        if pieces.count > 1 {
            result += "." + pieces[1]
        }
        let isNegativeNonZero = value < 0 && raw.contains(where: { $0 != "0" && $0 != "." })
        return isNegativeNonZero ? "-" + result : result
    }
}
