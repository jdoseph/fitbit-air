import Foundation

// Codable mirror of the Slice 6 backend `GET /feed` and `POST /coach/ask` contracts
// (`src/fitbit_air/coach_models.py`). Explicit CodingKeys map snake_case keys so a
// default `JSONDecoder()` always works.

/// Exact phrase the backend puts in the title (and body) of a budget-paused card.
let coachBudgetPausedPhrase = "coach paused: budget reached"

/// Feed card kind emitted by the backend.
enum FeedCardType: Equatable, Sendable, Decodable {
    case insight
    case planChange
    case qa
    case budgetPaused
    /// A card type this app version does not know yet (forward compatible).
    case unknown(String)

    init(rawValue raw: String) {
        switch raw {
        case "insight": self = .insight
        case "plan_change": self = .planChange
        case "qa": self = .qa
        case "budget_paused": self = .budgetPaused
        default: self = .unknown(raw)
        }
    }

    init(from decoder: Decoder) throws {
        let raw = try decoder.singleValueContainer().decode(String.self)
        self.init(rawValue: raw)
    }

    var displayLabel: String {
        switch self {
        case .insight: return "Insight"
        case .planChange: return "Plan Change"
        case .qa: return "Q&A"
        case .budgetPaused: return "Budget Paused"
        case .unknown(let raw): return raw
        }
    }
}

struct FeedCard: Decodable, Equatable, Sendable, Identifiable {
    let id: Int
    let cardType: FeedCardType  // JSON: "card_type"
    let title: String
    let body: String
    let question: String?  // only on Q&A cards
    let targetDate: String?  // JSON: "target_date", YYYY-MM-DD
    let createdAt: String  // JSON: "created_at", YYYY-MM-DDTHH:MM:SSZ (UTC)

    enum CodingKeys: String, CodingKey {
        case id
        case cardType = "card_type"
        case title
        case body
        case question
        case targetDate = "target_date"
        case createdAt = "created_at"
    }

    /// `created_at` parsed with the default `ISO8601DateFormatter`, if well-formed.
    var createdDate: Date? {
        ISO8601DateFormatter().date(from: createdAt)
    }
}

struct CoachBudget: Decodable, Equatable, Sendable {
    let chicagoMonth: String  // JSON: "chicago_month", YYYY-MM
    let monthSpendUSD: Double  // JSON: "month_spend_usd"
    let monthlyCapUSD: Double  // JSON: "monthly_cap_usd"
    let chicagoDate: String  // JSON: "chicago_date", YYYY-MM-DD
    let dailyCallsUsed: Int  // JSON: "daily_calls_used"
    let dailyCallLimit: Int  // JSON: "daily_call_limit"
    let paused: Bool

    enum CodingKeys: String, CodingKey {
        case chicagoMonth = "chicago_month"
        case monthSpendUSD = "month_spend_usd"
        case monthlyCapUSD = "monthly_cap_usd"
        case chicagoDate = "chicago_date"
        case dailyCallsUsed = "daily_calls_used"
        case dailyCallLimit = "daily_call_limit"
        case paused
    }
}

struct FeedResponse: Decodable, Equatable, Sendable {
    let cards: [FeedCard]
    let budget: CoachBudget
}

struct CoachAskRequest: Encodable, Equatable, Sendable {
    let question: String
}

struct CoachUsage: Decodable, Equatable, Sendable {
    let model: String
    let inputTokens: Int  // JSON: "input_tokens"
    let outputTokens: Int  // JSON: "output_tokens"
    let costUSD: Double  // JSON: "cost_usd"

    enum CodingKeys: String, CodingKey {
        case model
        case inputTokens = "input_tokens"
        case outputTokens = "output_tokens"
        case costUSD = "cost_usd"
    }
}

struct CoachAskResponse: Decodable, Equatable, Sendable {
    let question: String
    let answer: String
    let card: FeedCard
    let planChangeCard: FeedCard?  // JSON: "plan_change_card"
    let usage: CoachUsage

    enum CodingKeys: String, CodingKey {
        case question
        case answer
        case card
        case planChangeCard = "plan_change_card"
        case usage
    }
}

/// Structured error body (`{"detail": "...", "code": "...", "card": {...}}`) returned by
/// `POST /coach/ask` and `POST /coach/brief`. FastAPI validation errors (422) send a
/// non-string `detail`, which decodes as `nil` instead of throwing.
struct CoachErrorBody: Decodable, Equatable, Sendable {
    let detail: String?
    let code: String?
    let card: FeedCard?

    enum CodingKeys: String, CodingKey {
        case detail
        case code
        case card
    }

    init(detail: String?, code: String?, card: FeedCard? = nil) {
        self.detail = detail
        self.code = code
        self.card = card
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        detail = try? container.decodeIfPresent(String.self, forKey: .detail)
        code = try? container.decodeIfPresent(String.self, forKey: .code)
        card = try? container.decodeIfPresent(FeedCard.self, forKey: .card)
    }
}

/// Known backend error codes.
enum CoachErrorCode {
    static let monthlyBudgetReached = "monthly_budget_reached"
    static let dailyLimitReached = "daily_limit_reached"
    static let promptTooLarge = "prompt_too_large"
    static let missingAPIKey = "missing_api_key"
    static let upstreamError = "upstream_error"
}
