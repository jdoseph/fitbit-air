import Foundation

// Codable mirror of the Slice 7 backend `/journal*` contract
// (`src/fitbit_air/journal_models.py`). Explicit CodingKeys map snake_case keys so a
// default `JSONDecoder()` / `JSONEncoder()` always works.

/// Per-metric impact status emitted by `GET /journal/impact`.
enum JournalImpactStatus: Equatable, Sendable, Decodable {
    case ok
    case insufficientData
    /// A status string this app version does not know yet (forward compatible).
    case unknown(String)

    init(rawValue raw: String) {
        switch raw {
        case "ok": self = .ok
        case "insufficient_data": self = .insufficientData
        default: self = .unknown(raw)
        }
    }

    init(from decoder: Decoder) throws {
        let raw = try decoder.singleValueContainer().decode(String.self)
        self.init(rawValue: raw)
    }
}

/// One built-in habit from `GET /journal/tags`.
struct JournalTag: Decodable, Equatable, Sendable, Identifiable {
    let id: Int
    let slug: String
    let displayName: String
    let sortOrder: Int
    let active: Bool

    enum CodingKeys: String, CodingKey {
        case id
        case slug
        case displayName = "display_name"
        case sortOrder = "sort_order"
        case active
    }
}

struct JournalTagsResponse: Decodable, Equatable, Sendable {
    let tags: [JournalTag]

    enum CodingKeys: String, CodingKey {
        case tags
    }
}

/// One habit's check-in for a day. `value`: `true` = Yes, `false` = No, `nil` = not logged.
struct JournalEntry: Decodable, Equatable, Sendable, Identifiable {
    var id: Int { tagId }

    let tagId: Int
    let tagSlug: String
    let displayName: String
    let sortOrder: Int
    var value: Bool?
    var loggedAt: String?

    init(tagId: Int, tagSlug: String, displayName: String, sortOrder: Int, value: Bool?, loggedAt: String?) {
        self.tagId = tagId
        self.tagSlug = tagSlug
        self.displayName = displayName
        self.sortOrder = sortOrder
        self.value = value
        self.loggedAt = loggedAt
    }

    enum CodingKeys: String, CodingKey {
        case tagId = "tag_id"
        case tagSlug = "tag_slug"
        case displayName = "display_name"
        case sortOrder = "sort_order"
        case value
        case loggedAt = "logged_at"
    }
}

/// `GET /journal` / `PUT /journal` response: every active habit for `date` (America/Chicago).
struct JournalDayResponse: Decodable, Equatable, Sendable {
    let date: String
    var entries: [JournalEntry]

    init(date: String, entries: [JournalEntry]) {
        self.date = date
        self.entries = entries
    }

    enum CodingKeys: String, CodingKey {
        case date
        case entries
    }
}

/// One partial-upsert item for `PUT /journal`. `value == nil` clears the entry.
struct JournalEntryUpsertInput: Encodable, Equatable, Sendable {
    let tagSlug: String
    let value: Bool?

    enum CodingKeys: String, CodingKey {
        case tagSlug = "tag_slug"
        case value
    }

    /// Always emits the `value` key (explicit JSON `null` to clear); the backend
    /// rejects a missing `value` with HTTP 422.
    func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(tagSlug, forKey: .tagSlug)
        try container.encode(value, forKey: .value)
    }
}

/// `PUT /journal` body. `date == nil` lets the server default to today (America/Chicago).
struct JournalDayUpdateRequest: Encodable, Equatable, Sendable {
    let date: String?
    let entries: [JournalEntryUpsertInput]

    enum CodingKeys: String, CodingKey {
        case date
        case entries
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encodeIfPresent(date, forKey: .date)
        try container.encode(entries, forKey: .entries)
    }
}

/// Yes-vs-No comparison for one score (Recovery or Sleep).
struct MetricImpact: Decodable, Equatable, Sendable {
    let status: JournalImpactStatus
    let delta: Double?
    let yesMean: Double?
    let noMean: Double?
    let yesDays: Int
    let noDays: Int
    let detail: String?

    enum CodingKeys: String, CodingKey {
        case status
        case delta
        case yesMean = "yes_mean"
        case noMean = "no_mean"
        case yesDays = "yes_days"
        case noDays = "no_days"
        case detail
    }
}

struct TagImpact: Decodable, Equatable, Sendable, Identifiable {
    var id: Int { tagId }

    let tagId: Int
    let tagSlug: String
    let displayName: String
    let sortOrder: Int
    let recovery: MetricImpact
    let sleep: MetricImpact

    /// True when at least one score has enough Yes and No days to report a difference.
    var hasReportedImpact: Bool { recovery.status == .ok || sleep.status == .ok }

    enum CodingKeys: String, CodingKey {
        case tagId = "tag_id"
        case tagSlug = "tag_slug"
        case displayName = "display_name"
        case sortOrder = "sort_order"
        case recovery
        case sleep
    }
}

struct JournalImpactResponse: Decodable, Equatable, Sendable {
    let minGroupDays: Int
    let window: String
    let impacts: [TagImpact]

    enum CodingKeys: String, CodingKey {
        case minGroupDays = "min_group_days"
        case window
        case impacts
    }
}
