import Foundation

// Decodable mirror of the Slice 5 backend `GET /sleep`, `GET /vitals` and `GET /readiness`
// contracts (`src/fitbit_air/sleep_vitals_models.py`). Explicit CodingKeys map snake_case
// keys so a default `JSONDecoder()` always works. Statuses reuse `MetricStatus`.

/// Vitals alert severity (`none` / `warning` / `critical`), forward compatible.
enum AlertSeverity: Equatable, Sendable, Decodable {
    case none
    case warning
    case critical
    /// A severity string this app version does not know yet.
    case unknown(String)

    init(rawValue raw: String) {
        switch raw {
        case "none": self = .none
        case "warning": self = .warning
        case "critical": self = .critical
        default: self = .unknown(raw)
        }
    }

    init(from decoder: Decoder) throws {
        let raw = try decoder.singleValueContainer().decode(String.self)
        self.init(rawValue: raw)
    }

    var displayLabel: String {
        switch self {
        case .none: return "Normal"
        case .warning: return "Warning"
        case .critical: return "Critical"
        case .unknown(let raw): return raw
        }
    }
}

enum AlertDirection: String, Decodable, Equatable, Sendable {
    case high
    case low
}

/// Whether the bedtime suggestion is personalized or a thin-data default.
enum BedtimeBasis: Equatable, Sendable, Decodable {
    case personalized
    case defaultSchedule
    case unknown(String)

    init(rawValue raw: String) {
        switch raw {
        case "personalized": self = .personalized
        case "default_schedule": self = .defaultSchedule
        default: self = .unknown(raw)
        }
    }

    init(from decoder: Decoder) throws {
        let raw = try decoder.singleValueContainer().decode(String.self)
        self.init(rawValue: raw)
    }

    var displayLabel: String {
        switch self {
        case .personalized: return "Personalized"
        case .defaultSchedule: return "Default schedule"
        case .unknown(let raw): return raw
        }
    }
}

// MARK: - GET /sleep

struct SleepDetailResponse: Decodable, Equatable, Sendable {
    let date: String
    let sleepScore: SleepMetric
    let duration: SleepDurationInfo
    let stages: SleepStagesInfo
    let needAndDebt: SleepNeedDebtInfo
    let consistency: SleepConsistencyInfo
    let bedtimeCoach: BedtimeCoachInfo

    enum CodingKeys: String, CodingKey {
        case date
        case sleepScore = "sleep_score"
        case duration
        case stages
        case needAndDebt = "need_and_debt"
        case consistency
        case bedtimeCoach = "bedtime_coach"
    }
}

struct SleepDurationInfo: Decodable, Equatable, Sendable {
    let timeInBedMin: Int?
    let timeAsleepMin: Int?
    let efficiencyPct: Double?
    let startTime: String?
    let endTime: String?
    let status: MetricStatus
    let detail: String?

    enum CodingKeys: String, CodingKey {
        case timeInBedMin = "time_in_bed_min"
        case timeAsleepMin = "time_asleep_min"
        case efficiencyPct = "efficiency_pct"
        case startTime = "start_time"
        case endTime = "end_time"
        case status
        case detail
    }
}

struct SleepStagesInfo: Decodable, Equatable, Sendable {
    let awakeMin: Int?
    let lightMin: Int?
    let deepMin: Int?
    let remMin: Int?
    let totalStageMin: Int?
    let totalAsleepStageMin: Int?
    let restorativeMin: Int?
    let awakePct: Double?
    let lightPct: Double?
    let deepPct: Double?
    let remPct: Double?
    let restorativePct: Double?
    let toFallAsleepMin: Int?
    let afterWakeUpMin: Int?
    let status: MetricStatus
    let detail: String?

    enum CodingKeys: String, CodingKey {
        case awakeMin = "awake_min"
        case lightMin = "light_min"
        case deepMin = "deep_min"
        case remMin = "rem_min"
        case totalStageMin = "total_stage_min"
        case totalAsleepStageMin = "total_asleep_stage_min"
        case restorativeMin = "restorative_min"
        case awakePct = "awake_pct"
        case lightPct = "light_pct"
        case deepPct = "deep_pct"
        case remPct = "rem_pct"
        case restorativePct = "restorative_pct"
        case toFallAsleepMin = "to_fall_asleep_min"
        case afterWakeUpMin = "after_wake_up_min"
        case status
        case detail
    }
}

struct SleepNeedDebtInfo: Decodable, Equatable, Sendable {
    let baseNeedMin: Int?
    let debtMin: Int?
    let debtContributionMin: Int?
    let strainContributionMin: Int?
    let recommendedNeedMin: Int?
    let nightsCounted: Int
    let windowDays: Int
    let status: MetricStatus
    let detail: String?

    enum CodingKeys: String, CodingKey {
        case baseNeedMin = "base_need_min"
        case debtMin = "debt_min"
        case debtContributionMin = "debt_contribution_min"
        case strainContributionMin = "strain_contribution_min"
        case recommendedNeedMin = "recommended_need_min"
        case nightsCounted = "nights_counted"
        case windowDays = "window_days"
        case status
        case detail
    }
}

struct SleepConsistencyInfo: Decodable, Equatable, Sendable {
    let value: Int?
    let bedtimeSdMin: Double?
    let wakeSdMin: Double?
    let typicalBedtime: String?
    let typicalWakeTime: String?
    let nightsCounted: Int
    let windowDays: Int
    let status: MetricStatus
    let detail: String?

    enum CodingKeys: String, CodingKey {
        case value
        case bedtimeSdMin = "bedtime_sd_min"
        case wakeSdMin = "wake_sd_min"
        case typicalBedtime = "typical_bedtime"
        case typicalWakeTime = "typical_wake_time"
        case nightsCounted = "nights_counted"
        case windowDays = "window_days"
        case status
        case detail
    }
}

struct BedtimeCoachInfo: Decodable, Equatable, Sendable {
    let suggestedBedtime: String?
    let targetWakeTime: String?
    let targetSleepMin: Int?
    let targetInBedMin: Int?
    let basis: BedtimeBasis?
    let rationale: String?
    let status: MetricStatus
    let detail: String?

    enum CodingKeys: String, CodingKey {
        case suggestedBedtime = "suggested_bedtime"
        case targetWakeTime = "target_wake_time"
        case targetSleepMin = "target_sleep_min"
        case targetInBedMin = "target_in_bed_min"
        case basis
        case rationale
        case status
        case detail
    }
}

// MARK: - GET /readiness

struct ReadinessResponse: Decodable, Equatable, Sendable {
    let date: String
    let readiness: ReadinessInfo

    enum CodingKeys: String, CodingKey {
        case date
        case readiness
    }
}

struct ReadinessInfo: Decodable, Equatable, Sendable {
    let value: Int?
    let zone: RecoveryZone?
    let recoveryScore: Int?
    let recoveryZone: RecoveryZone?
    let sleepDebtMin: Int?
    let debtPenalty: Int?
    let status: MetricStatus
    let detail: String?

    enum CodingKeys: String, CodingKey {
        case value
        case zone
        case recoveryScore = "recovery_score"
        case recoveryZone = "recovery_zone"
        case sleepDebtMin = "sleep_debt_min"
        case debtPenalty = "debt_penalty"
        case status
        case detail
    }
}

// MARK: - GET /vitals

struct VitalsResponse: Decodable, Equatable, Sendable {
    let date: String
    let respiratoryRate: VitalMetricInfo
    let spo2: VitalMetricInfo
    let skinTemp: VitalMetricInfo
    let alerts: [VitalsAlertInfo]

    enum CodingKeys: String, CodingKey {
        case date
        case respiratoryRate = "respiratory_rate"
        case spo2
        case skinTemp = "skin_temp"
        case alerts
    }
}

/// One nightly vital. SpO2 adds `lowerBoundPct`/`upperBoundPct`; skin temperature adds
/// `nightlyC`/`baselineC` (`value` is the relative deviation in °C).
struct VitalMetricInfo: Decodable, Equatable, Sendable {
    let metric: String
    let value: Double?
    let unit: String
    let baselineMean: Double?
    let baselineSd: Double?
    let baselineDays: Int
    let normalLow: Double?
    let normalHigh: Double?
    let zScore: Double?
    let alertSeverity: AlertSeverity
    let alertDirection: AlertDirection?
    let lowerBoundPct: Double?
    let upperBoundPct: Double?
    let nightlyC: Double?
    let baselineC: Double?
    let status: MetricStatus
    let detail: String?

    enum CodingKeys: String, CodingKey {
        case metric
        case value
        case unit
        case baselineMean = "baseline_mean"
        case baselineSd = "baseline_sd"
        case baselineDays = "baseline_days"
        case normalLow = "normal_low"
        case normalHigh = "normal_high"
        case zScore = "z_score"
        case alertSeverity = "alert_severity"
        case alertDirection = "alert_direction"
        case lowerBoundPct = "lower_bound_pct"
        case upperBoundPct = "upper_bound_pct"
        case nightlyC = "nightly_c"
        case baselineC = "baseline_c"
        case status
        case detail
    }

    var hasAlert: Bool { alertSeverity != .none }
}

struct VitalsAlertInfo: Decodable, Equatable, Sendable, Identifiable {
    let metric: String
    let severity: AlertSeverity
    let direction: AlertDirection?
    let value: Double?
    let unit: String
    let baselineMean: Double?
    let baselineSd: Double?
    let zScore: Double?
    let message: String

    enum CodingKeys: String, CodingKey {
        case metric
        case severity
        case direction
        case value
        case unit
        case baselineMean = "baseline_mean"
        case baselineSd = "baseline_sd"
        case zScore = "z_score"
        case message
    }

    /// At most one alert per metric per night.
    var id: String { metric }
}

// MARK: - Pure display formatters

enum SleepVitalsFormatting {
    /// `420 -> "7h 0m"`, `465 -> "7h 45m"`, `45 -> "45m"`, `0 -> "0m"`.
    static func formatMinutes(_ minutes: Int) -> String {
        let total = max(0, minutes)
        let hours = total / 60
        let rest = total % 60
        return hours > 0 ? "\(hours)h \(rest)m" : "\(rest)m"
    }

    /// `"22:30" -> "10:30 PM"`, `"00:00" -> "12:00 AM"`, `"07:00" -> "7:00 AM"`;
    /// returns the input unchanged when it is not a valid `HH:MM` 24-hour time.
    static func formatClockTime(_ hhmm: String) -> String {
        let parts = hhmm.split(separator: ":", omittingEmptySubsequences: false)
        guard parts.count == 2,
              parts[1].count == 2,
              (1...2).contains(parts[0].count),
              let hour = Int(parts[0]),
              let minute = Int(parts[1]),
              (0..<24).contains(hour),
              (0..<60).contains(minute)
        else {
            return hhmm
        }
        let hour12 = hour % 12 == 0 ? 12 : hour % 12
        let suffix = hour < 12 ? "AM" : "PM"
        let paddedMinute = minute < 10 ? "0\(minute)" : "\(minute)"
        return "\(hour12):\(paddedMinute) \(suffix)"
    }

    /// `0.52, "°C" -> "+0.52 °C"`, `-0.30, "°C" -> "-0.30 °C"`, `0.0, "°C" -> "0.00 °C"`.
    static func formatSignedDelta(_ value: Double, unit: String) -> String {
        let rounded = (value * 100).rounded() / 100
        let sign = rounded > 0 ? "+" : (rounded < 0 ? "-" : "")
        return sign + String(format: "%.2f", abs(rounded)) + " " + unit
    }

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
}
