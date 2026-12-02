import XCTest
@testable import FitbitAir

final class JournalModelTests: XCTestCase {
    // MARK: - Helpers

    private func fixtureData(_ name: String) throws -> Data {
        let bundle = Bundle(for: JournalModelTests.self)
        let url = bundle.url(forResource: name, withExtension: "json")
            ?? bundle.url(forResource: name, withExtension: "json", subdirectory: "Fixtures")
        let resolved = try XCTUnwrap(url, "Missing fixture \(name).json in \(bundle.bundlePath)")
        return try Data(contentsOf: resolved)
    }

    private func encodedObject(_ request: JournalDayUpdateRequest) throws -> [String: Any] {
        let data = try JSONEncoder().encode(request)
        return try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
    }

    private func metric(
        _ status: JournalImpactStatus,
        delta: Double? = nil,
        yesMean: Double? = nil,
        noMean: Double? = nil,
        yesDays: Int,
        noDays: Int
    ) -> MetricImpact {
        MetricImpact(
            status: status,
            delta: delta,
            yesMean: yesMean,
            noMean: noMean,
            yesDays: yesDays,
            noDays: noDays,
            detail: nil
        )
    }

    private static let causalVerbs = ["causes", "improves", "hurts", "reduces", "boosts", "leads to"]

    private func assertNonCausal(_ text: String, file: StaticString = #filePath, line: UInt = #line) {
        let lowered = text.lowercased()
        for verb in Self.causalVerbs {
            XCTAssertFalse(lowered.contains(verb), "\"\(text)\" contains causal verb \"\(verb)\"", file: file, line: line)
        }
    }

    // MARK: - Fixture decoding

    func testDecodesJournalDayFixture() throws {
        let day = try JSONDecoder().decode(JournalDayResponse.self, from: fixtureData("journal_day"))
        XCTAssertEqual(day.date, "2026-03-01")
        XCTAssertEqual(day.entries.count, 10)
        XCTAssertEqual(day.entries.map(\.sortOrder), Array(stride(from: 10, through: 100, by: 10)))

        let alcohol = try XCTUnwrap(day.entries.first { $0.tagSlug == "alcohol" })
        XCTAssertEqual(alcohol.id, 1)
        XCTAssertEqual(alcohol.displayName, "Alcohol")
        XCTAssertNil(alcohol.value)
        XCTAssertNil(alcohol.loggedAt)

        let lateMeal = try XCTUnwrap(day.entries.first { $0.tagSlug == "late_meal" })
        XCTAssertEqual(lateMeal.value, false)
        XCTAssertEqual(lateMeal.loggedAt, "2026-03-01T14:00:00Z")

        let screens = try XCTUnwrap(day.entries.first { $0.tagSlug == "screens_before_bed" })
        XCTAssertEqual(screens.value, true)
        XCTAssertEqual(screens.tagId, 4)
    }

    func testDecodesJournalImpactFixture() throws {
        let response = try JSONDecoder().decode(JournalImpactResponse.self, from: fixtureData("journal_impact"))
        XCTAssertEqual(response.minGroupDays, 5)
        XCTAssertEqual(response.window, "all")
        XCTAssertEqual(response.impacts.count, 10)

        let alcohol = response.impacts[0]
        XCTAssertEqual(alcohol.tagSlug, "alcohol")
        XCTAssertTrue(alcohol.hasReportedImpact)
        XCTAssertEqual(alcohol.recovery.status, .ok)
        XCTAssertEqual(alcohol.recovery.delta, -32.3)
        XCTAssertEqual(alcohol.recovery.yesMean, 42.9)
        XCTAssertEqual(alcohol.recovery.noMean, 75.2)
        XCTAssertEqual(alcohol.recovery.yesDays, 12)
        XCTAssertEqual(alcohol.recovery.noDays, 18)
        XCTAssertNil(alcohol.recovery.detail)

        let magnesium = try XCTUnwrap(response.impacts.first { $0.tagSlug == "magnesium" })
        XCTAssertEqual(magnesium.sleep.delta, 18.4)

        let lateMeal = try XCTUnwrap(response.impacts.first { $0.tagSlug == "late_meal" })
        XCTAssertFalse(lateMeal.hasReportedImpact)
        XCTAssertEqual(lateMeal.recovery.status, .insufficientData)
        XCTAssertNil(lateMeal.recovery.delta)
        XCTAssertNil(lateMeal.recovery.yesMean)
        XCTAssertEqual(lateMeal.recovery.yesDays, 4)
        XCTAssertEqual(lateMeal.recovery.noDays, 6)
        XCTAssertEqual(
            lateMeal.sleep.detail,
            "Need at least 5 yes and 5 no days with a score (have 4 yes, 6 no)."
        )
    }

    func testUnknownImpactStatusDecodesForwardCompatibly() throws {
        let json = """
        {"status": "needs_more_sleep_data", "delta": null, "yes_mean": null, "no_mean": null,
         "yes_days": 1, "no_days": 2, "detail": "future"}
        """
        let decoded = try JSONDecoder().decode(MetricImpact.self, from: Data(json.utf8))
        XCTAssertEqual(decoded.status, .unknown("needs_more_sleep_data"))
        XCTAssertEqual(decoded.yesDays, 1)
    }

    func testDecodesTagsResponse() throws {
        let json = """
        {"tags": [{"id": 8, "slug": "stretching_mobility", "display_name": "Stretching / Mobility",
                   "sort_order": 80, "active": true}]}
        """
        let decoded = try JSONDecoder().decode(JournalTagsResponse.self, from: Data(json.utf8))
        XCTAssertEqual(
            decoded.tags,
            [JournalTag(id: 8, slug: "stretching_mobility", displayName: "Stretching / Mobility", sortOrder: 80, active: true)]
        )
    }

    // MARK: - Encoding

    func testUpdateRequestEncodesExplicitNull() throws {
        let request = JournalDayUpdateRequest(
            date: "2026-03-01",
            entries: [
                JournalEntryUpsertInput(tagSlug: "alcohol", value: nil),
                JournalEntryUpsertInput(tagSlug: "magnesium", value: true),
                JournalEntryUpsertInput(tagSlug: "late_meal", value: false),
            ]
        )
        let object = try encodedObject(request)
        XCTAssertEqual(object["date"] as? String, "2026-03-01")
        let entries = try XCTUnwrap(object["entries"] as? [[String: Any]])
        XCTAssertEqual(entries.count, 3)

        XCTAssertEqual(entries[0]["tag_slug"] as? String, "alcohol")
        XCTAssertTrue(entries[0].keys.contains("value"), "value key must be present to clear")
        XCTAssertTrue(entries[0]["value"] is NSNull)

        XCTAssertEqual(entries[1]["tag_slug"] as? String, "magnesium")
        XCTAssertEqual(entries[1]["value"] as? Bool, true)
        XCTAssertEqual(entries[2]["value"] as? Bool, false)

        let raw = String(decoding: try JSONEncoder().encode(request.entries[0]), as: UTF8.self)
        XCTAssertTrue(raw.contains("\"value\":null"), raw)
    }

    func testUpdateRequestWithoutDateOmitsDate() throws {
        let object = try encodedObject(JournalDayUpdateRequest(date: nil, entries: []))
        XCTAssertNil(object["date"])
        XCTAssertEqual((object["entries"] as? [Any])?.count, 0)
    }

    // MARK: - Date stepper

    func testDateStepperTransitions() {
        XCTAssertEqual(JournalDateStepper.shift("2026-03-01", byDays: -1), "2026-02-28")
        XCTAssertEqual(JournalDateStepper.shift("2026-01-31", byDays: 1), "2026-02-01")
        XCTAssertEqual(JournalDateStepper.shift("2026-04-30", byDays: 1), "2026-05-01")
        XCTAssertEqual(JournalDateStepper.shift("2026-12-31", byDays: 1), "2027-01-01")
        XCTAssertEqual(JournalDateStepper.shift("2027-01-01", byDays: -1), "2026-12-31")
        XCTAssertEqual(JournalDateStepper.shift("2028-02-28", byDays: 1), "2028-02-29")
        XCTAssertEqual(JournalDateStepper.shift("2028-02-29", byDays: 1), "2028-03-01")
        XCTAssertEqual(JournalDateStepper.shift("2028-03-01", byDays: -1), "2028-02-29")
        XCTAssertEqual(JournalDateStepper.shift("2027-02-28", byDays: 1), "2027-03-01")
        // US DST transitions do not skip or repeat days.
        XCTAssertEqual(JournalDateStepper.shift("2026-03-08", byDays: 1), "2026-03-09")
        XCTAssertEqual(JournalDateStepper.shift("2026-11-01", byDays: 1), "2026-11-02")
        XCTAssertEqual(JournalDateStepper.shift("2026-03-01", byDays: 0), "2026-03-01")
        XCTAssertEqual(JournalDateStepper.shift("2026-03-01", byDays: -60), "2025-12-31")
    }

    func testDateStepperRejectsInvalidDates() {
        XCTAssertNil(JournalDateStepper.shift("2026-02-30", byDays: 1))
        XCTAssertNil(JournalDateStepper.shift("2026-3-1", byDays: 1))
        XCTAssertNil(JournalDateStepper.shift("bad", byDays: 1))
        XCTAssertNil(JournalDateStepper.shift("", byDays: 1))
        XCTAssertNil(JournalDateStepper.shift("2027-02-29", byDays: 1))
    }

    // MARK: - Impact copy

    func testSignedDelta() {
        XCTAssertEqual(JournalImpactFormatter.signedDelta(18.4), "+18.4")
        XCTAssertEqual(JournalImpactFormatter.signedDelta(-32.3), "-32.3")
        XCTAssertEqual(JournalImpactFormatter.signedDelta(0.0), "0.0")
        XCTAssertEqual(JournalImpactFormatter.signedDelta(-0.0), "0.0")
        XCTAssertEqual(JournalImpactFormatter.signedDelta(9.5), "+9.5")
    }

    func testReportedCopyIsNonCausal() {
        let alcohol = metric(.ok, delta: -32.3, yesMean: 42.9, noMean: 75.2, yesDays: 12, noDays: 18)
        let caption = JournalImpactFormatter.caption(for: alcohol, tagName: "Alcohol")
        XCTAssertEqual(caption, "Associated with -32.3 pts on days you logged Alcohol")
        let summary = JournalImpactFormatter.summary(for: alcohol)
        XCTAssertEqual(summary, "-32.3 pts (42.9 vs 75.2 · 12y / 18n)")
        assertNonCausal(caption ?? "")
        assertNonCausal(summary)
        assertNonCausal(JournalImpactFormatter.headerNote)
        XCTAssertTrue(JournalImpactFormatter.headerNote.contains("association, not proof of causation"))
    }

    func testInsufficientDataCopyNeverShowsZero() {
        let lateMeal = metric(.insufficientData, yesDays: 4, noDays: 6)
        XCTAssertNil(JournalImpactFormatter.caption(for: lateMeal, tagName: "Late Meal"))
        let summary = JournalImpactFormatter.summary(for: lateMeal)
        XCTAssertEqual(summary, "Not enough data (4/5 yes, 6/5 no)")
        XCTAssertFalse(summary.contains("0.0"))
        XCTAssertEqual(JournalImpactFormatter.progress(lateMeal), "4/5 yes · 6/5 no")
        assertNonCausal(summary)

        let unknown = metric(.unknown("future"), yesDays: 0, noDays: 0)
        XCTAssertEqual(JournalImpactFormatter.summary(for: unknown), "Not enough data (0/5 yes, 0/5 no)")
    }

    func testZeroDeltaIsNeutral() {
        let flat = metric(.ok, delta: 0.0, yesMean: 70.0, noMean: 70.0, yesDays: 5, noDays: 5)
        XCTAssertEqual(JournalImpactFormatter.summary(for: flat), "0.0 pts (70.0 vs 70.0 · 5y / 5n)")
    }
}
