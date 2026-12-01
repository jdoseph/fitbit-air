import Foundation
import XCTest
@testable import FitbitAir

// Slice 3: bearer header, /profile URL, profile validation, freshness formatting and
// stale banner logic, additive `freshness` decoding. Zero network.

private func slice03Response(freshness: FreshnessInfo? = nil) -> TodayResponse {
    TodayResponse(
        date: "2026-03-01",
        recovery: RecoveryMetric(value: 80, zone: .green, status: .ok, detail: nil),
        strain: StrainMetric(value: 13.3, totalTrimp: 123.6, status: .ok, detail: nil),
        sleep: SleepMetric(value: 89, status: .ok, detail: nil),
        acwr: AcwrMetric(value: 1.18, zone: .sweetSpot, acuteLoad: 100.0, chronicLoad: 85.0, status: .ok, detail: nil),
        freshness: freshness
    )
}

private func isoDate(_ string: String) throws -> Date {
    try Date(string, strategy: .iso8601)
}

// MARK: - Requests & endpoints

final class Slice03RequestTests: XCTestCase {
    private let url = URL(string: "https://mac.tailnet.ts.net/today")!

    func testBearerHeaderAttachedWhenTokenPresent() {
        let request = URLSessionTodayClient.makeRequest(url: url, token: "abc123")
        XCTAssertEqual(request.value(forHTTPHeaderField: "Authorization"), "Bearer abc123")
        XCTAssertEqual(request.httpMethod, "GET")
        XCTAssertEqual(request.value(forHTTPHeaderField: "Accept"), "application/json")
        XCTAssertNil(request.httpBody)
    }

    func testBearerTokenIsTrimmed() {
        let request = URLSessionTodayClient.makeRequest(url: url, token: "  abc123 \n")
        XCTAssertEqual(request.value(forHTTPHeaderField: "Authorization"), "Bearer abc123")
    }

    func testNoAuthorizationHeaderForBlankToken() {
        for blank in ["", "   ", "\n\t "] {
            let request = URLSessionTodayClient.makeRequest(url: url, token: blank)
            XCTAssertNil(request.value(forHTTPHeaderField: "Authorization"), blank.debugDescription)
        }
    }

    func testPutRequestCarriesJSONBody() throws {
        let payload = UserProfilePayload(name: nil, maxHrBpm: 185, defaultRhrBpm: 50, defaultSleepNeedMin: 450)
        let body = try JSONEncoder().encode(payload)
        let request = URLSessionTodayClient.makeRequest(url: url, method: "PUT", token: "t", body: body)
        XCTAssertEqual(request.httpMethod, "PUT")
        XCTAssertEqual(request.httpBody, body)
        XCTAssertEqual(request.value(forHTTPHeaderField: "Content-Type"), "application/json")
        XCTAssertEqual(request.value(forHTTPHeaderField: "Authorization"), "Bearer t")
    }

    func testProfileURLNormalization() throws {
        func profile(_ base: String) throws -> String {
            try TodayEndpoint.makeURL(baseURL: base, path: "/profile").absoluteString
        }
        XCTAssertEqual(try profile("https://mac.tailnet.ts.net"), "https://mac.tailnet.ts.net/profile")
        XCTAssertEqual(try profile("  https://mac.tailnet.ts.net/// "), "https://mac.tailnet.ts.net/profile")
        XCTAssertEqual(try profile("http://host:8000/api/?x=1#f"), "http://host:8000/api/profile")
        XCTAssertEqual(
            try TodayEndpoint.makeURL(baseURL: "https://h", path: "profile").absoluteString,
            "https://h/profile"
        )
        XCTAssertEqual(try TodayEndpoint.makeURL(baseURL: "https://h/").absoluteString, "https://h/today")
        XCTAssertThrowsError(try TodayEndpoint.makeURL(baseURL: "ftp://h", path: "/profile")) { error in
            XCTAssertEqual(error as? TodayClientError, .invalidBaseURL("ftp://h"))
        }
    }

    func testUnauthorizedMessage() {
        let expected = "Unauthorized (HTTP 401). Check your API token in Settings."
        XCTAssertEqual(TodayClientError.unauthorized.errorDescription, expected)
        XCTAssertEqual(TodayClientError.httpStatus(401).errorDescription, expected)
        XCTAssertEqual(TodayViewModel.message(for: TodayClientError.unauthorized), expected)
        XCTAssertEqual(TodayClientError.httpStatus(500).errorDescription, "The server returned HTTP 500.")
    }
}

// MARK: - Profile validation

final class ProfileValidationTests: XCTestCase {
    func testAcceptsValidNumbers() {
        let result = ProfileValidation.validate(maxHR: " 190 ", restingHR: "52.5", sleepNeed: "480")
        XCTAssertEqual(
            result,
            .success(UserProfilePayload(name: nil, maxHrBpm: 190, defaultRhrBpm: 52.5, defaultSleepNeedMin: 480))
        )
        let named = ProfileValidation.validate(maxHR: "185", restingHR: "50", sleepNeed: "450", name: "Joseph Do")
        XCTAssertEqual(try named.get().name, "Joseph Do")
    }

    func testRejectsBadMaxHR() {
        for bad in ["0", "-5", "abc", "", "190.5", "  "] {
            XCTAssertEqual(
                ProfileValidation.validate(maxHR: bad, restingHR: "55", sleepNeed: "480"),
                .failure(.invalidMaxHR),
                bad.debugDescription
            )
        }
    }

    func testRejectsBadRestingHR() {
        for bad in ["0", "-1", "abc", "", "nan", "inf"] {
            XCTAssertEqual(
                ProfileValidation.validate(maxHR: "190", restingHR: bad, sleepNeed: "480"),
                .failure(.invalidRestingHR),
                bad.debugDescription
            )
        }
    }

    func testRejectsRestingAtOrAboveMax() {
        XCTAssertEqual(
            ProfileValidation.validate(maxHR: "190", restingHR: "190", sleepNeed: "480"),
            .failure(.restingHRNotBelowMaxHR)
        )
        XCTAssertEqual(
            ProfileValidation.validate(maxHR: "190", restingHR: "200.5", sleepNeed: "480"),
            .failure(.restingHRNotBelowMaxHR)
        )
    }

    func testRejectsBadSleepNeed() {
        for bad in ["0", "-30", "eight", "", "450.5"] {
            XCTAssertEqual(
                ProfileValidation.validate(maxHR: "190", restingHR: "55", sleepNeed: bad),
                .failure(.invalidSleepNeed),
                bad.debugDescription
            )
        }
    }

    func testFieldStringsForLoadedProfile() {
        let whole = ProfileValidation.fieldStrings(
            for: UserProfilePayload(name: "J", maxHrBpm: 190, defaultRhrBpm: 55.0, defaultSleepNeedMin: 480)
        )
        XCTAssertEqual(whole.maxHR, "190")
        XCTAssertEqual(whole.restingHR, "55")
        XCTAssertEqual(whole.sleepNeed, "480")
        let fractional = ProfileValidation.fieldStrings(
            for: UserProfilePayload(name: nil, maxHrBpm: 185, defaultRhrBpm: 52.5, defaultSleepNeedMin: 450)
        )
        XCTAssertEqual(fractional.restingHR, "52.5")
    }

    func testErrorMessagesAreNonEmpty() {
        for error in [ProfileValidationError.invalidMaxHR, .invalidRestingHR, .restingHRNotBelowMaxHR, .invalidSleepNeed] {
            XCTAssertFalse((error.errorDescription ?? "").isEmpty)
        }
    }
}

// MARK: - Freshness formatting & stale banner

final class FreshnessFormatterTests: XCTestCase {
    func testRelativeFormatting() throws {
        let now = try isoDate("2026-03-01T18:00:00Z")
        XCTAssertEqual(FreshnessFormatter.relative(now, now: now), "just now")
        XCTAssertEqual(FreshnessFormatter.relative(now.addingTimeInterval(-59), now: now), "just now")
        XCTAssertEqual(FreshnessFormatter.relative(now.addingTimeInterval(-60), now: now), "1 min ago")
        XCTAssertEqual(FreshnessFormatter.relative(now.addingTimeInterval(-5 * 60 - 30), now: now), "5 min ago")
        XCTAssertEqual(FreshnessFormatter.relative(now.addingTimeInterval(-3 * 3600 - 10), now: now), "3 hr ago")
        XCTAssertEqual(FreshnessFormatter.relative(now.addingTimeInterval(-26 * 3600), now: now), "1 day ago")
        XCTAssertEqual(FreshnessFormatter.relative(now.addingTimeInterval(-3 * 86400), now: now), "3 days ago")
        XCTAssertEqual(FreshnessFormatter.relative(now.addingTimeInterval(120), now: now), "just now")
    }

    func testLastSyncedMinutesAndFreshState() throws {
        let now = try isoDate("2026-03-01T13:05:00Z")
        let info = FreshnessInfo(lastSyncedAt: "2026-03-01T13:00:00Z", isStale: false, staleReason: nil, staleThresholdHours: 4)
        let presentation = FreshnessFormatter.presentation(freshness: info, lastFetchedAt: now, now: now)
        XCTAssertEqual(presentation.lastSyncedText, "Last synced 5 min ago")
        XCTAssertEqual(presentation.lastFetchedText, "Checked just now")
        XCTAssertFalse(presentation.isStale)
        XCTAssertNil(presentation.staleMessage)
    }

    func testLastSyncedHoursAndStaleBanner() throws {
        let now = try isoDate("2026-03-01T19:00:00Z")
        let reason = "Last successful sync was more than 4 hours ago."
        let info = FreshnessInfo(lastSyncedAt: "2026-03-01T13:00:00Z", isStale: true, staleReason: reason, staleThresholdHours: 4)
        let presentation = FreshnessFormatter.presentation(
            freshness: info, lastFetchedAt: now.addingTimeInterval(-600), now: now
        )
        XCTAssertEqual(presentation.lastSyncedText, "Last synced 6 hr ago")
        XCTAssertEqual(presentation.lastFetchedText, "Checked 10 min ago")
        XCTAssertTrue(presentation.isStale)
        XCTAssertEqual(presentation.staleMessage, reason)
    }

    func testNeverSyncedIsStaleWithFallbackMessage() throws {
        let now = try isoDate("2026-03-01T19:00:00Z")
        let info = FreshnessInfo(lastSyncedAt: nil, isStale: true, staleReason: nil, staleThresholdHours: 4)
        let presentation = FreshnessFormatter.presentation(freshness: info, lastFetchedAt: nil, now: now)
        XCTAssertEqual(presentation.lastSyncedText, "Not synced yet")
        XCTAssertNil(presentation.lastFetchedText)
        XCTAssertTrue(presentation.isStale)
        XCTAssertEqual(presentation.staleMessage, FreshnessFormatter.defaultStaleMessage)
    }

    func testNilFreshnessIsNotStale() throws {
        let now = try isoDate("2026-03-01T19:00:00Z")
        let presentation = FreshnessFormatter.presentation(freshness: nil, lastFetchedAt: nil, now: now)
        XCTAssertEqual(presentation.lastSyncedText, "Not synced yet")
        XCTAssertFalse(presentation.isStale)
        XCTAssertNil(presentation.staleMessage)
    }

    func testLastSyncedDateParsing() throws {
        let info = FreshnessInfo(lastSyncedAt: "2026-03-01T13:00:00Z", isStale: false, staleReason: nil, staleThresholdHours: 4)
        XCTAssertEqual(info.lastSyncedDate, try isoDate("2026-03-01T13:00:00Z"))
        XCTAssertNil(FreshnessInfo(lastSyncedAt: "garbage", isStale: true, staleReason: nil, staleThresholdHours: 4).lastSyncedDate)
    }
}

// MARK: - Decoding

final class Slice03DecodingTests: XCTestCase {
    private let base = """
    "date": "2026-03-01",
    "recovery": {"value": 80, "zone": "green", "status": "ok", "detail": null},
    "strain": {"value": 13.3, "total_trimp": 123.6, "status": "ok", "detail": null},
    "sleep": {"value": 89, "status": "ok", "detail": null},
    "acwr": {"value": 1.18, "zone": "sweet_spot", "acute_load": 100.0, "chronic_load": 85.0, "status": "ok", "detail": null}
    """

    func testDecodesTodayWithFreshness() throws {
        let json = """
        {\(base),
         "freshness": {"last_synced_at": "2026-03-01T13:00:00Z", "is_stale": false, "stale_reason": null, "stale_threshold_hours": 4}}
        """
        let today = try JSONDecoder().decode(TodayResponse.self, from: Data(json.utf8))
        XCTAssertEqual(
            today.freshness,
            FreshnessInfo(lastSyncedAt: "2026-03-01T13:00:00Z", isStale: false, staleReason: nil, staleThresholdHours: 4)
        )
        XCTAssertEqual(today, slice03Response(freshness: today.freshness))
    }

    func testDecodesTodayWithoutFreshness() throws {
        let today = try JSONDecoder().decode(TodayResponse.self, from: Data("{\(base)}".utf8))
        XCTAssertNil(today.freshness)
        XCTAssertEqual(today, slice03Response())
    }

    func testDecodesNullFreshness() throws {
        let today = try JSONDecoder().decode(TodayResponse.self, from: Data("{\(base), \"freshness\": null}".utf8))
        XCTAssertNil(today.freshness)
    }

    func testProfilePayloadCoding() throws {
        let json = #"{"name": "Joseph Do", "max_hr_bpm": 190, "default_rhr_bpm": 55.0, "default_sleep_need_min": 480}"#
        let profile = try JSONDecoder().decode(UserProfilePayload.self, from: Data(json.utf8))
        XCTAssertEqual(profile, UserProfilePayload(name: "Joseph Do", maxHrBpm: 190, defaultRhrBpm: 55, defaultSleepNeedMin: 480))

        let encoded = try JSONEncoder().encode(
            UserProfilePayload(name: nil, maxHrBpm: 185, defaultRhrBpm: 50.5, defaultSleepNeedMin: 450)
        )
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: encoded) as? [String: Any])
        XCTAssertEqual(Set(object.keys), ["max_hr_bpm", "default_rhr_bpm", "default_sleep_need_min"])
        XCTAssertEqual(object["max_hr_bpm"] as? Int, 185)
    }
}

// MARK: - View model token & lastFetchedAt

final class Slice03ViewModelTests: XCTestCase {
    @MainActor
    func testPassesTokenAndRecordsLastFetchedAt() async throws {
        let fixed = try isoDate("2026-03-01T13:05:00Z")
        let fetcher = StubFetcher(.success(slice03Response()))
        let viewModel = TodayViewModel(fetcher: fetcher, now: { fixed })
        XCTAssertNil(viewModel.lastFetchedAt)

        await viewModel.refresh(baseURL: "https://mac.tailnet.ts.net", token: "secret")

        XCTAssertEqual(fetcher.requestedTokens, ["secret"])
        XCTAssertEqual(fetcher.requestedURLs.map(\.absoluteString), ["https://mac.tailnet.ts.net/today"])
        XCTAssertEqual(viewModel.lastFetchedAt, fixed)
    }

    @MainActor
    func testFailureKeepsPreviousLastFetchedAt() async throws {
        let first = try isoDate("2026-03-01T13:05:00Z")
        var current = first
        let fetcher = StubFetcher(.success(slice03Response()))
        let viewModel = TodayViewModel(fetcher: fetcher, now: { current })
        await viewModel.refresh(baseURL: TodayEndpoint.defaultBaseURL, token: "t")
        XCTAssertEqual(viewModel.lastFetchedAt, first)

        current = first.addingTimeInterval(600)
        fetcher.result = .failure(TodayClientError.unauthorized)
        await viewModel.refresh(baseURL: TodayEndpoint.defaultBaseURL, token: "wrong")
        XCTAssertEqual(viewModel.lastFetchedAt, first)
        guard case .error(let message, _) = viewModel.state else {
            return XCTFail("expected error state, got \(viewModel.state)")
        }
        XCTAssertEqual(message, TodayClientError.unauthorizedMessage)
    }
}
