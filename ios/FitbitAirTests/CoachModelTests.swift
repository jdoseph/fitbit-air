import XCTest
@testable import FitbitAir

final class CoachModelTests: XCTestCase {
    // MARK: - Helpers

    private func fixtureData(_ name: String) throws -> Data {
        let bundle = Bundle(for: CoachModelTests.self)
        let url = bundle.url(forResource: name, withExtension: "json")
            ?? bundle.url(forResource: name, withExtension: "json", subdirectory: "Fixtures")
        let resolved = try XCTUnwrap(url, "Missing fixture \(name).json in \(bundle.bundlePath)")
        return try Data(contentsOf: resolved)
    }

    private func decode<T: Decodable>(_ type: T.Type, _ json: String) throws -> T {
        try JSONDecoder().decode(type, from: Data(json.utf8))
    }

    // MARK: - GET /feed fixture

    func testDecodesFeedFixtureWithAllCardTypes() throws {
        let feed = try JSONDecoder().decode(FeedResponse.self, from: fixtureData("feed_sample"))

        XCTAssertEqual(feed.cards.map(\.id), [5, 4, 3, 2, 1])
        XCTAssertEqual(
            feed.cards.map(\.cardType),
            [.budgetPaused, .qa, .planChange, .qa, .insight]
        )

        let paused = feed.cards[0]
        XCTAssertEqual(paused.title, "coach paused: budget reached")
        XCTAssertEqual(paused.title, coachBudgetPausedPhrase)
        XCTAssertTrue(paused.body.contains(coachBudgetPausedPhrase), paused.body)
        XCTAssertNil(paused.question)
        XCTAssertEqual(paused.targetDate, "2026-03-01")
        XCTAssertEqual(paused.createdAt, "2026-03-01T15:00:00Z")

        let qa = feed.cards[1]
        XCTAssertEqual(qa.question, "Should I run intervals today?")
        XCTAssertFalse(qa.body.isEmpty)

        let plan = feed.cards[2]
        XCTAssertEqual(plan.cardType, .planChange)
        XCTAssertNil(plan.question)

        let insight = feed.cards[4]
        XCTAssertEqual(insight.title, "Morning Brief — 2026-03-01")
        XCTAssertNil(insight.question)
        XCTAssertEqual(insight.targetDate, "2026-03-01")
        XCTAssertEqual(insight.createdAt, "2026-03-01T13:00:00Z")
        XCTAssertEqual(insight.createdDate, Date(timeIntervalSince1970: 1_772_370_000))

        XCTAssertEqual(feed.budget.chicagoMonth, "2026-03")
        XCTAssertEqual(feed.budget.monthSpendUSD, 5.001425, accuracy: 1e-9)
        XCTAssertEqual(feed.budget.monthlyCapUSD, 5.0, accuracy: 1e-9)
        XCTAssertEqual(feed.budget.chicagoDate, "2026-03-01")
        XCTAssertEqual(feed.budget.dailyCallsUsed, 3)
        XCTAssertEqual(feed.budget.dailyCallLimit, 20)
        XCTAssertTrue(feed.budget.paused)
    }

    // MARK: - POST /coach/ask fixture

    func testDecodesAskFixture() throws {
        let ask = try JSONDecoder().decode(CoachAskResponse.self, from: fixtureData("coach_ask_sample"))

        XCTAssertEqual(ask.question, "Should I run intervals today?")
        XCTAssertEqual(ask.answer, ask.card.body)
        XCTAssertEqual(ask.card.id, 4)
        XCTAssertEqual(ask.card.cardType, .qa)
        XCTAssertEqual(ask.card.question, ask.question)
        XCTAssertEqual(ask.card.targetDate, "2026-03-01")
        XCTAssertEqual(ask.card.createdAt, "2026-03-01T14:00:00Z")
        XCTAssertNil(ask.planChangeCard)
        XCTAssertEqual(
            ask.usage,
            CoachUsage(model: "claude-haiku-5-5", inputTokens: 2500, outputTokens: 450, costUSD: 0.000475)
        )
    }

    func testDecodesAskWithPlanChangeCard() throws {
        let json = #"""
        {
          "question": "Adjust my plan for a sore knee",
          "answer": "Swap running for cycling.",
          "card": {"id": 7, "card_type": "qa", "title": "Knee", "body": "Swap running for cycling.",
                   "question": "Adjust my plan for a sore knee", "target_date": "2026-03-01",
                   "created_at": "2026-03-01T14:00:00Z"},
          "plan_change_card": {"id": 8, "card_type": "plan_change", "title": "Knee rehab", "body": "Cycling Z2 x4.",
                               "question": null, "target_date": "2026-03-01", "created_at": "2026-03-01T14:00:00Z"},
          "usage": {"model": "claude-haiku-5-5", "input_tokens": 1, "output_tokens": 2, "cost_usd": 0.0}
        }
        """#
        let ask = try decode(CoachAskResponse.self, json)
        let plan = try XCTUnwrap(ask.planChangeCard)
        XCTAssertEqual(plan.cardType, .planChange)
        XCTAssertEqual(plan.title, "Knee rehab")
        XCTAssertNil(plan.question)
    }

    // MARK: - Card types

    func testDecodesEveryKnownCardType() throws {
        let cases: [(String, FeedCardType, String)] = [
            ("insight", .insight, "Insight"),
            ("plan_change", .planChange, "Plan Change"),
            ("qa", .qa, "Q&A"),
            ("budget_paused", .budgetPaused, "Budget Paused"),
        ]
        for (raw, expected, label) in cases {
            let card = try decode(
                FeedCard.self,
                #"{"id": 1, "card_type": "\#(raw)", "title": "t", "body": "b", "question": null, "target_date": null, "created_at": "2026-03-01T13:00:00Z"}"#
            )
            XCTAssertEqual(card.cardType, expected, raw)
            XCTAssertEqual(card.cardType.displayLabel, label)
            XCTAssertNil(card.targetDate)
            XCTAssertNil(card.question)
        }
    }

    func testUnknownCardTypeDecodesWithoutThrowing() throws {
        let card = try decode(
            FeedCard.self,
            #"{"id": 9, "card_type": "weekly_recap", "title": "t", "body": "b", "question": null, "target_date": "2026-03-01", "created_at": "2026-03-01T13:00:00Z"}"#
        )
        XCTAssertEqual(card.cardType, .unknown("weekly_recap"))
        XCTAssertEqual(card.cardType.displayLabel, "weekly_recap")
        XCTAssertEqual(CoachCardStyle.style(for: card.cardType).badge, "weekly_recap")
    }

    func testCardStylesAreDistinct() {
        let types: [FeedCardType] = [.insight, .planChange, .qa, .budgetPaused]
        let icons = types.map { CoachCardStyle.style(for: $0).systemImage }
        XCTAssertEqual(icons, [
            "lightbulb.fill",
            "calendar.badge.clock",
            "bubble.left.and.bubble.right.fill",
            "exclamationmark.triangle.fill",
        ])
        XCTAssertEqual(Set(types.map { CoachCardStyle.style(for: $0).badge }).count, 4)
    }

    func testMissingRequiredKeyThrows() {
        let json = #"{"id": 1, "title": "t", "body": "b", "question": null, "target_date": null, "created_at": "x"}"#
        XCTAssertThrowsError(try decode(FeedCard.self, json))
    }

    // MARK: - Error bodies

    func testDecodesMonthlyBudgetErrorBody() throws {
        let json = #"""
        {"detail": "coach paused: budget reached", "code": "monthly_budget_reached",
         "card": {"id": 5, "card_type": "budget_paused", "title": "coach paused: budget reached",
                  "body": "Monthly coach budget cap ($5.00 USD for 2026-03, America/Chicago) reached ($5.00 spent). coach paused: budget reached — resumes on the 1st of next month (America/Chicago).",
                  "question": null, "target_date": "2026-03-01", "created_at": "2026-03-01T15:00:00Z"}}
        """#
        let body = try decode(CoachErrorBody.self, json)
        XCTAssertEqual(body.code, CoachErrorCode.monthlyBudgetReached)
        XCTAssertEqual(body.detail, coachBudgetPausedPhrase)
        XCTAssertEqual(body.card?.cardType, .budgetPaused)
    }

    func testDecodesSimpleErrorBodies() throws {
        for code in ["daily_limit_reached", "prompt_too_large", "missing_api_key", "upstream_error"] {
            let body = try decode(CoachErrorBody.self, #"{"detail": "why", "code": "\#(code)"}"#)
            XCTAssertEqual(body, CoachErrorBody(detail: "why", code: code))
        }
    }

    func testValidationErrorBodyDecodesWithoutThrowing() throws {
        let json = #"{"detail": [{"type": "value_error", "loc": ["body", "question"], "msg": "blank"}]}"#
        let body = try decode(CoachErrorBody.self, json)
        XCTAssertNil(body.detail)
        XCTAssertNil(body.code)
        XCTAssertNil(body.card)
    }

    func testAskRequestEncodesQuestionOnly() throws {
        let data = try JSONEncoder().encode(CoachAskRequest(question: "Intervals?"))
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
        XCTAssertEqual(object as NSDictionary, ["question": "Intervals?"] as NSDictionary)
    }

    func testClientErrorMessages() {
        let budget = CoachClientError.httpStatus(429, code: "monthly_budget_reached", detail: "coach paused: budget reached")
        XCTAssertTrue(budget.isMonthlyBudgetReached)
        XCTAssertTrue((budget.errorDescription ?? "").lowercased().contains("coach paused: monthly budget reached"))

        let daily = CoachClientError.httpStatus(429, code: "daily_limit_reached", detail: "x")
        XCTAssertFalse(daily.isMonthlyBudgetReached)
        XCTAssertTrue((daily.errorDescription ?? "").contains("Daily"))

        let generic = CoachClientError.httpStatus(500, code: nil, detail: nil)
        XCTAssertEqual(generic.errorDescription, "The server returned HTTP 500.")
    }
}
