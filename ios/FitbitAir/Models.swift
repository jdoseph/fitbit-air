import Foundation

// Codable mirror of the Slice 1 backend `GET /today` contract
// (`src/fitbit_air/models.py` + status/zone literals in `src/fitbit_air/scoring.py`).
// Explicit CodingKeys map snake_case keys so a default `JSONDecoder()` always works.

/// Per-metric status emitted by the backend scorers.
enum MetricStatus: Equatable, Sendable, Decodable {
    case ok
    case missingData
    case insufficientBaseline
    case zeroChronicLoad
    case invalidData
    /// A status string this app version does not know yet (forward compatible).
    case unknown(String)

    init(rawValue raw: String) {
        switch raw {
        case "ok": self = .ok
        case "missing_data": self = .missingData
        case "insufficient_baseline": self = .insufficientBaseline
        case "zero_chronic_load": self = .zeroChronicLoad
        case "invalid_data": self = .invalidData
        default: self = .unknown(raw)
        }
    }

    init(from decoder: Decoder) throws {
        let raw = try decoder.singleValueContainer().decode(String.self)
        self.init(rawValue: raw)
    }

    var isOK: Bool { self == .ok }

    var displayLabel: String {
        switch self {
        case .ok: return "OK"
        case .missingData: return "Missing data"
        case .insufficientBaseline: return "Insufficient baseline"
        case .zeroChronicLoad: return "Zero chronic load"
        case .invalidData: return "Invalid data"
        case .unknown(let raw): return raw
        }
    }
}

enum RecoveryZone: String, Decodable, Equatable, Sendable {
    case green, yellow, red

    var displayLabel: String {
        switch self {
        case .green: return "Green"
        case .yellow: return "Yellow"
        case .red: return "Red"
        }
    }
}

enum AcwrZone: String, Decodable, Equatable, Sendable {
    case undertraining
    case sweetSpot = "sweet_spot"
    case caution
    case highRisk = "high_risk"

    var displayLabel: String {
        switch self {
        case .undertraining: return "Undertraining"
        case .sweetSpot: return "Sweet Spot"
        case .caution: return "Caution"
        case .highRisk: return "High Risk"
        }
    }
}

struct TodayResponse: Decodable, Equatable, Sendable {
    let date: String  // YYYY-MM-DD
    let recovery: RecoveryMetric
    let strain: StrainMetric
    let sleep: SleepMetric
    let acwr: AcwrMetric
    /// Slice 3 additive field; absent from older backends and Slice 2 fixtures.
    let freshness: FreshnessInfo?

    init(
        date: String,
        recovery: RecoveryMetric,
        strain: StrainMetric,
        sleep: SleepMetric,
        acwr: AcwrMetric,
        freshness: FreshnessInfo? = nil
    ) {
        self.date = date
        self.recovery = recovery
        self.strain = strain
        self.sleep = sleep
        self.acwr = acwr
        self.freshness = freshness
    }

    /// True when every baseline-driven metric lacks data (e.g. an unseeded backend DB).
    var looksEmpty: Bool {
        !recovery.status.isOK && !sleep.status.isOK && !acwr.status.isOK
    }
}

struct RecoveryMetric: Decodable, Equatable, Sendable {
    let value: Int?  // 0..100 when ok, else nil
    let zone: RecoveryZone?  // green/yellow/red when ok, else nil
    let status: MetricStatus
    let detail: String?
}

struct StrainMetric: Decodable, Equatable, Sendable {
    let value: Double?  // 0.0..21.0 (1 decimal); 0.0 on rest/empty day
    let totalTrimp: Double?  // JSON: "total_trimp"
    let status: MetricStatus
    let detail: String?

    enum CodingKeys: String, CodingKey {
        case value
        case totalTrimp = "total_trimp"
        case status
        case detail
    }
}

struct SleepMetric: Decodable, Equatable, Sendable {
    let value: Int?  // 0..100 when ok, else nil
    let status: MetricStatus
    let detail: String?
}

struct AcwrMetric: Decodable, Equatable, Sendable {
    let value: Double?  // 2 decimals when ok, else nil
    let zone: AcwrZone?  // undertraining/sweet_spot/caution/high_risk when ok, else nil
    let acuteLoad: Double?  // JSON: "acute_load"
    let chronicLoad: Double?  // JSON: "chronic_load"
    let status: MetricStatus
    let detail: String?

    enum CodingKeys: String, CodingKey {
        case value
        case zone
        case acuteLoad = "acute_load"
        case chronicLoad = "chronic_load"
        case status
        case detail
    }
}

/// Slice 3 `freshness` object on `GET /today` / `GET /status`.
struct FreshnessInfo: Decodable, Equatable, Sendable {
    let lastSyncedAt: String?  // UTC ISO-8601, e.g. "2026-03-01T13:00:00Z"
    let isStale: Bool
    let staleReason: String?
    let staleThresholdHours: Int

    enum CodingKeys: String, CodingKey {
        case lastSyncedAt = "last_synced_at"
        case isStale = "is_stale"
        case staleReason = "stale_reason"
        case staleThresholdHours = "stale_threshold_hours"
    }

    init(lastSyncedAt: String?, isStale: Bool, staleReason: String?, staleThresholdHours: Int) {
        self.lastSyncedAt = lastSyncedAt
        self.isStale = isStale
        self.staleReason = staleReason
        self.staleThresholdHours = staleThresholdHours
    }

    /// `lastSyncedAt` parsed as a `Date`, or `nil` if absent/unparseable.
    var lastSyncedDate: Date? {
        guard let lastSyncedAt else { return nil }
        return try? Date(lastSyncedAt, strategy: .iso8601)
    }
}

/// Body of `GET /profile` and `PUT /profile`. `name == nil` is omitted on encode,
/// so the server keeps the stored name.
struct UserProfilePayload: Codable, Equatable, Sendable {
    var name: String?
    var maxHrBpm: Int
    var defaultRhrBpm: Double
    var defaultSleepNeedMin: Int

    enum CodingKeys: String, CodingKey {
        case name
        case maxHrBpm = "max_hr_bpm"
        case defaultRhrBpm = "default_rhr_bpm"
        case defaultSleepNeedMin = "default_sleep_need_min"
    }
}

/// Human-readable reason for a metric's status: the backend `detail` when non-empty,
/// otherwise the status label, so the UI never shows a blank reason.
func statusReason(status: MetricStatus, detail: String?) -> String {
    if let detail, !detail.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
        return detail
    }
    return status.displayLabel
}
