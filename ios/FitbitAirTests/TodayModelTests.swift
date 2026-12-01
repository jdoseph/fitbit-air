import XCTest
@testable import FitbitAir

final class TodayModelTests: XCTestCase {
    // MARK: - Helpers

    private func fixtureData(_ name: String) throws -> Data {
        let bundle = Bundle(for: TodayModelTests.self)
        let url = bundle.url(forResource: name, withExtension: "json")
            ?? bundle.url(forResource: name, withExtension: "json", subdirectory: "Fixtures")
        let resolved = try XCTUnwrap(url, "Missing fixture \(name).json in \(bundle.bundlePath)")
        return try Data(contentsOf: resolved)
    }

    private func decodeFixture(_ name: String) throws -> TodayResponse {
        try JSONDecoder().decode(TodayResponse.self, from: fixtureData(name))
    }

    private func decode<T: Decodable>(_ type: T.Type, _ json: String) throws -> T {
        try JSONDecoder().decode(type, from: Data(json.utf8))
    }

    // MARK: - Fixtures

    func testDecodesAllOkFixture() throws {
        let today = try decodeFixture("today_all_ok")

        XCTAssertEqual(today.date, "2026-03-01")
        XCTAssertEqual(today.recovery, RecoveryMetric(value: 80, zone: .green, status: .ok, detail: nil))
        XCTAssertEqual(try XCTUnwrap(today.strain.value), 13.3, accuracy: 1e-9)
        XCTAssertEqual(try XCTUnwrap(today.strain.totalTrimp), 123.6, accuracy: 1e-9)
        XCTAssertEqual(today.strain.status, .ok)
        XCTAssertNil(today.strain.detail)
        XCTAssertEqual(today.sleep, SleepMetric(value: 89, status: .ok, detail: nil))
        XCTAssertEqual(try XCTUnwrap(today.acwr.value), 1.18, accuracy: 1e-9)
        XCTAssertEqual(today.acwr.zone, .sweetSpot)
        XCTAssertEqual(try XCTUnwrap(today.acwr.acuteLoad), 100.0, accuracy: 1e-9)
        XCTAssertEqual(try XCTUnwrap(today.acwr.chronicLoad), 85.0, accuracy: 1e-9)
        XCTAssertEqual(today.acwr.status, .ok)
        XCTAssertNil(today.acwr.detail)
        XCTAssertFalse(today.looksEmpty)
    }

    func testDecodesInsufficientBaselineFixture() throws {
        let today = try decodeFixture("today_insufficient_baseline")

        XCTAssertEqual(today.date, "2026-01-01")
        XCTAssertEqual(today.sleep.status, .ok)
        XCTAssertNotNil(today.sleep.value)
        XCTAssertEqual(today.strain.status, .ok)
        XCTAssertNotNil(today.strain.value)

        XCTAssertEqual(today.recovery.status, .insufficientBaseline)
        XCTAssertNil(today.recovery.value)
        XCTAssertNil(today.recovery.zone)
        XCTAssertFalse((today.recovery.detail ?? "").isEmpty)

        XCTAssertEqual(today.acwr.status, .insufficientBaseline)
        XCTAssertNil(today.acwr.value)
        XCTAssertNil(today.acwr.zone)
        XCTAssertNil(today.acwr.acuteLoad)
        XCTAssertNil(today.acwr.chronicLoad)
        XCTAssertFalse((today.acwr.detail ?? "").isEmpty)

        XCTAssertEqual(
            statusReason(status: today.acwr.status, detail: today.acwr.detail),
            today.acwr.detail
        )
        XCTAssertFalse(today.looksEmpty)
    }

    func testDecodesEmptyZeroLoadFixture() throws {
        let today = try decodeFixture("today_empty_zero_load")

        XCTAssertEqual(today.sleep.status, .missingData)
        XCTAssertNil(today.sleep.value)
        XCTAssertEqual(today.recovery.status, .missingData)
        XCTAssertNil(today.recovery.value)
        XCTAssertNil(today.recovery.zone)

        XCTAssertEqual(today.strain, StrainMetric(value: 0.0, totalTrimp: 0.0, status: .ok, detail: nil))

        XCTAssertEqual(today.acwr.status, .zeroChronicLoad)
        XCTAssertNil(today.acwr.value)
        XCTAssertNil(today.acwr.zone)
        XCTAssertEqual(today.acwr.acuteLoad, 0.0)
        XCTAssertEqual(today.acwr.chronicLoad, 0.0)

        XCTAssertTrue(today.looksEmpty)
    }

    // MARK: - Status decoding

    func testDecodesEveryKnownStatus() throws {
        let cases: [(String, MetricStatus)] = [
            ("ok", .ok),
            ("missing_data", .missingData),
            ("insufficient_baseline", .insufficientBaseline),
            ("zero_chronic_load", .zeroChronicLoad),
            ("invalid_data", .invalidData),
        ]
        for (raw, expected) in cases {
            let metric = try decode(SleepMetric.self, #"{"value": null, "status": "\#(raw)", "detail": null}"#)
            XCTAssertEqual(metric.status, expected, raw)
        }
    }

    func testDecodesInvalidDataStrain() throws {
        let json = #"{"value": null, "total_trimp": null, "status": "invalid_data", "detail": "Resting HR must be below max HR."}"#
        let strain = try decode(StrainMetric.self, json)
        XCTAssertEqual(strain.status, .invalidData)
        XCTAssertNil(strain.value)
        XCTAssertNil(strain.totalTrimp)
        XCTAssertEqual(strain.status.displayLabel, "Invalid data")
    }

    func testUnknownStatusDecodesWithoutThrowing() throws {
        let json = #"{"value": null, "zone": null, "status": "calibrating", "detail": null}"#
        let recovery = try decode(RecoveryMetric.self, json)
        XCTAssertEqual(recovery.status, .unknown("calibrating"))
        XCTAssertEqual(recovery.status.displayLabel, "calibrating")
        XCTAssertFalse(recovery.status.isOK)
    }

    func testDecodesAllAcwrZones() throws {
        let cases: [(String, AcwrZone, String)] = [
            ("undertraining", .undertraining, "Undertraining"),
            ("sweet_spot", .sweetSpot, "Sweet Spot"),
            ("caution", .caution, "Caution"),
            ("high_risk", .highRisk, "High Risk"),
        ]
        for (raw, zone, label) in cases {
            let json = #"{"value": 1.0, "zone": "\#(raw)", "acute_load": 1.0, "chronic_load": 1.0, "status": "ok", "detail": null}"#
            let acwr = try decode(AcwrMetric.self, json)
            XCTAssertEqual(acwr.zone, zone)
            XCTAssertEqual(acwr.zone?.displayLabel, label)
        }
    }

    func testDecodesAllRecoveryZones() throws {
        for zone in [RecoveryZone.green, .yellow, .red] {
            let json = #"{"value": 50, "zone": "\#(zone.rawValue)", "status": "ok", "detail": null}"#
            XCTAssertEqual(try decode(RecoveryMetric.self, json).zone, zone)
        }
    }

    func testMissingRequiredKeyThrows() {
        XCTAssertThrowsError(try decode(SleepMetric.self, #"{"value": 80, "detail": null}"#))
    }

    // MARK: - statusReason

    func testStatusReasonFallsBackToLabel() {
        XCTAssertEqual(statusReason(status: .missingData, detail: nil), "Missing data")
        XCTAssertEqual(statusReason(status: .zeroChronicLoad, detail: ""), "Zero chronic load")
        XCTAssertEqual(statusReason(status: .insufficientBaseline, detail: "   "), "Insufficient baseline")
        XCTAssertEqual(statusReason(status: .unknown("new_thing"), detail: nil), "new_thing")
        XCTAssertEqual(statusReason(status: .invalidData, detail: "Bad input"), "Bad input")
    }
}
