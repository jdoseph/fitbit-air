import XCTest
@testable import FitbitAir

final class TrendsModelTests: XCTestCase {
    // MARK: - Helpers

    private func fixtureData(_ name: String) throws -> Data {
        let bundle = Bundle(for: TrendsModelTests.self)
        let url = bundle.url(forResource: name, withExtension: "json")
            ?? bundle.url(forResource: name, withExtension: "json", subdirectory: "Fixtures")
        let resolved = try XCTUnwrap(url, "Missing fixture \(name).json in \(bundle.bundlePath)")
        return try Data(contentsOf: resolved)
    }

    private func decodeTrend(_ name: String) throws -> TrendResponse {
        try JSONDecoder().decode(TrendResponse.self, from: fixtureData(name))
    }

    private func decodeReport(_ name: String) throws -> ReportResponse {
        try JSONDecoder().decode(ReportResponse.self, from: fixtureData(name))
    }

    /// Re-encodes a fixture after `mutate` edits its JSON object.
    private func mutatedFixture(_ name: String, _ mutate: (inout [String: Any]) -> Void) throws -> Data {
        var object = try XCTUnwrap(JSONSerialization.jsonObject(with: fixtureData(name)) as? [String: Any])
        mutate(&object)
        return try JSONSerialization.data(withJSONObject: object)
    }

    private func point(_ day: Int, _ value: Double?) -> TrendPoint {
        let ymd = String(format: "2026-03-%02d", day)
        return TrendPoint(bucketStart: ymd, bucketEnd: ymd, value: value, sampleDays: value == nil ? 0 : 1)
    }

    private func cardio(
        _ status: CardioLoadStatus,
        low: Double? = nil,
        high: Double? = nil,
        actual: Double? = nil
    ) -> CardioLoadTarget {
        CardioLoadTarget(
            status: status,
            unit: "trimp",
            actualLoad: actual,
            targetLow: low,
            targetHigh: high,
            baselineWeeklyLoad: nil,
            priorWeeksCounted: 0,
            currentWeekDays: 0,
            detail: nil
        )
    }

    // MARK: - Fixture decoding

    func testDecodesRecoveryWeekWithNullGaps() throws {
        let trend = try decodeTrend("trends_recovery_week_with_gaps")
        XCTAssertEqual(trend.metric, "recovery")
        XCTAssertEqual(trend.trendMetric, .recovery)
        XCTAssertEqual(trend.label, "Recovery")
        XCTAssertEqual(trend.unit, "score")
        XCTAssertEqual(trend.chartType, .line)
        XCTAssertEqual(trend.range, "week")
        XCTAssertEqual(trend.granularity, "daily")
        XCTAssertEqual(trend.startDate, "2026-02-23")
        XCTAssertEqual(trend.endDate, "2026-03-01")
        XCTAssertEqual(trend.status, .ok)
        XCTAssertNil(trend.detail)
        XCTAssertEqual(trend.points.count, 7)
        XCTAssertEqual(trend.points.map(\.value), [72.0, nil, 62.0, 76.0, nil, 86.0, 80.0])
        XCTAssertEqual(trend.points[1].sampleDays, 0)
        XCTAssertEqual(trend.points[0].bucketStart, "2026-02-23")
        XCTAssertEqual(trend.points[0].bucketEnd, "2026-02-23")
        XCTAssertEqual(trend.points[0].id, "2026-02-23")
        XCTAssertEqual(trend.summary.average, 75.2)
        XCTAssertEqual(trend.summary.min, 62.0)
        XCTAssertEqual(trend.summary.max, 86.0)
        XCTAssertEqual(trend.summary.latest, 80.0)
        XCTAssertEqual(trend.summary.latestDate, "2026-03-01")
        XCTAssertEqual(trend.summary.nonNullDays, 5)
        XCTAssertEqual(trend.summary.totalDays, 7)
    }

    func testDecodesMissingVo2MaxTrend() throws {
        let trend = try decodeTrend("trends_vo2max_missing")
        XCTAssertEqual(trend.trendMetric, .vo2max)
        XCTAssertEqual(trend.unit, "mL/kg/min")
        XCTAssertEqual(trend.status, .missingData)
        XCTAssertEqual(
            trend.detail,
            "No VO2 max data recorded in this window (requires synced GPS runs or daily-vo2-max permission)."
        )
        XCTAssertEqual(trend.points.count, 7)
        XCTAssertTrue(trend.points.allSatisfy { $0.value == nil && $0.sampleDays == 0 })
        XCTAssertNil(trend.summary.average)
        XCTAssertNil(trend.summary.latest)
        XCTAssertNil(trend.summary.latestDate)
        XCTAssertEqual(trend.summary.nonNullDays, 0)
        XCTAssertTrue(TrendsFormatting.lineSegments(from: trend.points).isEmpty)
    }

    func testDecodesSixMonthStrainBarsWithNullWeek() throws {
        let trend = try decodeTrend("trends_strain_6m")
        XCTAssertEqual(trend.chartType, .bar)
        XCTAssertEqual(trend.range, "6m")
        XCTAssertEqual(trend.granularity, "weekly")
        XCTAssertEqual(trend.points.count, 26)
        XCTAssertEqual(trend.summary.totalDays, 182)
        XCTAssertEqual(trend.points.first?.bucketStart, "2025-09-01")
        XCTAssertEqual(trend.points.first?.bucketEnd, "2025-09-07")
        XCTAssertEqual(trend.points.last?.bucketEnd, "2026-03-01")
        let nullWeeks = trend.points.filter { $0.value == nil }
        XCTAssertEqual(nullWeeks.count, 1)
        XCTAssertEqual(nullWeeks.first?.sampleDays, 0)
        XCTAssertEqual(nullWeeks.first?.bucketStart, "2025-11-10")
        XCTAssertEqual(TrendsFormatting.lineSegments(from: trend.points).map(\.points.count), [10, 15])
    }

    func testDecodesWeeklyReportOk() throws {
        let report = try decodeReport("report_weekly_ok")
        XCTAssertEqual(report.periodType, "weekly")
        XCTAssertEqual(report.periodStart, "2026-02-23")
        XCTAssertEqual(report.periodEnd, "2026-03-01")
        XCTAssertEqual(report.previousPeriodStart, "2026-02-16")
        XCTAssertEqual(report.previousPeriodEnd, "2026-02-22")

        XCTAssertEqual(report.metrics.recovery.average, 75.0)
        XCTAssertEqual(report.metrics.recovery.previousAverage, 70.6)
        XCTAssertEqual(report.metrics.recovery.change, 4.4)
        XCTAssertEqual(report.metrics.recovery.daysWithData, 7)
        XCTAssertEqual(report.metrics.recovery.previousDaysWithData, 7)
        XCTAssertEqual(report.metrics.sleepScore.average, 84.3)
        XCTAssertEqual(report.metrics.sleepDuration.average, 7.35)
        XCTAssertEqual(report.metrics.rhr.change, -0.9)
        XCTAssertEqual(report.metrics.azm.status, .missingData)
        XCTAssertNil(report.metrics.steps.average)
        XCTAssertEqual(report.metrics.rows.map(\.metric), [
            .recovery, .readiness, .strain, .sleepScore, .sleepDuration, .hrv, .rhr, .azm, .steps,
        ])

        XCTAssertEqual(report.workouts.count, 4)
        XCTAssertEqual(report.workouts.previousCount, 3)
        XCTAssertEqual(report.workouts.countChange, 1)
        XCTAssertEqual(report.workouts.totalMinutes, 185.0)
        XCTAssertEqual(report.workouts.minutesChange, 45.0)
        XCTAssertEqual(report.workouts.trackedDays, 7)
        XCTAssertEqual(report.workouts.status, .ok)

        let cardio = try XCTUnwrap(report.cardioLoad)
        XCTAssertEqual(cardio.status, .inTarget)
        XCTAssertEqual(cardio.unit, "trimp")
        XCTAssertEqual(cardio.actualLoad, 292.4)
        XCTAssertEqual(cardio.targetLow, 238.0)
        XCTAssertEqual(cardio.targetHigh, 322.0)
        XCTAssertEqual(cardio.baselineWeeklyLoad, 280.0)
        XCTAssertEqual(cardio.priorWeeksCounted, 4)
        XCTAssertEqual(cardio.currentWeekDays, 7)
        XCTAssertNil(cardio.detail)

        XCTAssertEqual(report.vo2max.latest, 49.1)
        XCTAssertEqual(report.vo2max.latestDate, "2026-03-01")
        XCTAssertEqual(report.vo2max.cardioFitnessLevel, "VERY_GOOD")
        XCTAssertEqual(report.vo2max.previousLatest, 48.2)
        XCTAssertEqual(report.vo2max.previousLatestDate, "2026-02-20")
        XCTAssertEqual(report.vo2max.change, 0.9)
        XCTAssertEqual(report.vo2max.status, .ok)

        XCTAssertEqual(report.summaryStatus, .ok)
        XCTAssertTrue(report.summaryStatus.hasSummary)
        XCTAssertEqual(report.summary?.hasPrefix("(fake coach) Report period: weekly 2026-02-23..2026-03-01"), true)
        XCTAssertNil(report.summaryDetail)
        XCTAssertEqual(report.summaryCreatedAt, "2026-03-01T14:00:00Z")
    }

    func testDecodesMonthlyPausedBudgetReport() throws {
        let report = try decodeReport("report_monthly_paused_budget")
        XCTAssertEqual(report.periodType, "monthly")
        XCTAssertEqual(report.periodStart, "2026-01-31")
        XCTAssertEqual(report.previousPeriodStart, "2026-01-01")
        XCTAssertEqual(report.previousPeriodEnd, "2026-01-30")
        XCTAssertNil(report.cardioLoad)
        XCTAssertNil(report.summary)
        XCTAssertEqual(report.summaryStatus, .pausedBudget)
        XCTAssertFalse(report.summaryStatus.hasSummary)
        XCTAssertEqual(report.summaryDetail, "coach paused: budget reached")
        XCTAssertNil(report.summaryCreatedAt)
        XCTAssertEqual(report.vo2max.status, .missingData)
        XCTAssertNil(report.vo2max.latest)
        XCTAssertEqual(report.metrics.steps.average, 9876.0)
        XCTAssertNil(report.metrics.steps.previousAverage)
        XCTAssertNil(report.metrics.steps.change)
        XCTAssertEqual(report.workouts.minutesChange, 52.5)
    }

    // MARK: - CodingKeys

    func testExplicitCodingKeysUseSnakeCase() {
        XCTAssertEqual(TrendPoint.CodingKeys.bucketStart.rawValue, "bucket_start")
        XCTAssertEqual(TrendPoint.CodingKeys.sampleDays.rawValue, "sample_days")
        XCTAssertEqual(TrendSummary.CodingKeys.nonNullDays.rawValue, "non_null_days")
        XCTAssertEqual(TrendSummary.CodingKeys.latestDate.rawValue, "latest_date")
        XCTAssertEqual(TrendResponse.CodingKeys.chartType.rawValue, "chart_type")
        XCTAssertEqual(TrendResponse.CodingKeys.startDate.rawValue, "start_date")
        XCTAssertEqual(CardioLoadTarget.CodingKeys.actualLoad.rawValue, "actual_load")
        XCTAssertEqual(CardioLoadTarget.CodingKeys.baselineWeeklyLoad.rawValue, "baseline_weekly_load")
        XCTAssertEqual(ReportMetricSummary.CodingKeys.previousDaysWithData.rawValue, "previous_days_with_data")
        XCTAssertEqual(ReportMetrics.CodingKeys.sleepDuration.rawValue, "sleep_duration")
        XCTAssertEqual(ReportWorkouts.CodingKeys.minutesChange.rawValue, "minutes_change")
        XCTAssertEqual(ReportVo2Max.CodingKeys.cardioFitnessLevel.rawValue, "cardio_fitness_level")
        XCTAssertEqual(ReportResponse.CodingKeys.cardioLoad.rawValue, "cardio_load")
        XCTAssertEqual(ReportResponse.CodingKeys.summaryCreatedAt.rawValue, "summary_created_at")
    }

    func testMissingRequiredKeyFailsDecoding() throws {
        let data = try mutatedFixture("trends_recovery_week_with_gaps") { _ = $0.removeValue(forKey: "points") }
        XCTAssertThrowsError(try JSONDecoder().decode(TrendResponse.self, from: data))
    }

    // MARK: - Forward-compatible enums

    func testUnknownEnumValuesDecodeAsUnknown() throws {
        let trendData = try mutatedFixture("trends_recovery_week_with_gaps") {
            $0["chart_type"] = "area"
            $0["status"] = "partial_data"
        }
        let trend = try JSONDecoder().decode(TrendResponse.self, from: trendData)
        XCTAssertEqual(trend.chartType, .unknown("area"))
        XCTAssertEqual(trend.status, .unknown("partial_data"))

        let reportData = try mutatedFixture("report_weekly_ok") {
            $0["summary_status"] = "regenerating"
            var cardio = $0["cardio_load"] as? [String: Any] ?? [:]
            cardio["status"] = "way_above"
            $0["cardio_load"] = cardio
        }
        let report = try JSONDecoder().decode(ReportResponse.self, from: reportData)
        XCTAssertEqual(report.summaryStatus, .unknown("regenerating"))
        XCTAssertEqual(report.cardioLoad?.status, .unknown("way_above"))
        XCTAssertEqual(TrendsFormatting.cardioStatusLabel(.unknown("way_above")), "Unknown")
    }

    func testKnownEnumRawValues() {
        XCTAssertEqual(CardioLoadStatus(rawValue: "in"), .inTarget)
        XCTAssertEqual(CardioLoadStatus(rawValue: "below"), .below)
        XCTAssertEqual(CardioLoadStatus(rawValue: "above"), .above)
        XCTAssertEqual(CardioLoadStatus(rawValue: "insufficient_data"), .insufficientData)
        XCTAssertEqual(CardioLoadStatus(rawValue: "invalid_data"), .invalidData)
        XCTAssertEqual(ReportSummaryStatus(rawValue: "cached"), .cached)
        XCTAssertEqual(ReportSummaryStatus(rawValue: "daily_limit"), .dailyLimit)
        XCTAssertEqual(ReportSummaryStatus(rawValue: "unavailable"), .unavailable)
        XCTAssertEqual(ReportSummaryStatus(rawValue: "no_data"), .noData)
        XCTAssertEqual(TrendStatus(rawValue: "missing_data"), .missingData)
        XCTAssertEqual(TrendChartType(rawValue: "bar"), .bar)
    }

    // MARK: - Catalog

    func testMetricAndRangeCatalog() {
        XCTAssertEqual(TrendMetric.allCases.count, 12)
        XCTAssertEqual(TrendMetric.allCases.map(\.rawValue), [
            "recovery", "readiness", "strain", "sleep_score", "sleep_duration", "hrv", "rhr", "azm",
            "steps", "workouts_count", "workouts_minutes", "vo2max",
        ])
        XCTAssertEqual(TrendMetric.vo2max.label, "VO2 Max")
        XCTAssertEqual(TrendMetric.vo2max.unit, "mL/kg/min")
        XCTAssertEqual(TrendMetric.rhr.label, "Resting HR")
        XCTAssertEqual(TrendMetric.azm.label, "Active Zone Minutes")
        XCTAssertEqual(TrendRange.allCases.map(\.rawValue), ["week", "month", "6m"])
        XCTAssertEqual(TrendRange.allCases.map(\.title), ["W", "M", "6M"])
    }

    // MARK: - Gap splitting

    func testLineSegmentsSplitOnLeadingMiddleAndTrailingNulls() {
        let points = [
            point(1, nil), point(2, 10), point(3, 11), point(4, nil), point(5, nil),
            point(6, 12), point(7, nil), point(8, 13), point(9, 14), point(10, nil),
        ]
        let segments = TrendsFormatting.lineSegments(from: points)
        XCTAssertEqual(segments.map(\.id), [0, 1, 2])
        XCTAssertEqual(segments.map { $0.points.map(\.bucketStart) }, [
            ["2026-03-02", "2026-03-03"],
            ["2026-03-06"],
            ["2026-03-08", "2026-03-09"],
        ])
        XCTAssertTrue(segments.allSatisfy { $0.points.allSatisfy { $0.value != nil } })
    }

    func testLineSegmentsSinglePointIslandAndEdgeCases() {
        XCTAssertEqual(TrendsFormatting.lineSegments(from: []), [])
        XCTAssertEqual(TrendsFormatting.lineSegments(from: [point(1, nil), point(2, nil)]), [])
        let island = TrendsFormatting.lineSegments(from: [point(1, nil), point(2, 5), point(3, nil)])
        XCTAssertEqual(island, [TrendLineSegment(id: 0, points: [point(2, 5)])])
        let full = TrendsFormatting.lineSegments(from: [point(1, 1), point(2, 2), point(3, 3)])
        XCTAssertEqual(full.count, 1)
        XCTAssertEqual(full.first?.points.count, 3)
        let zero = TrendsFormatting.lineSegments(from: [point(1, 0), point(2, nil), point(3, 0)])
        XCTAssertEqual(zero.count, 2, "0.0 is a real value; only nil breaks a line")
    }

    // MARK: - Formatting

    func testParseISODate() throws {
        let date = try XCTUnwrap(TrendsFormatting.parseISODate("2026-03-01"))
        XCTAssertEqual(date.timeIntervalSince1970, 1_772_323_200)
        XCTAssertNotNil(TrendsFormatting.parseISODate("2024-02-29"))
        XCTAssertNil(TrendsFormatting.parseISODate("2026-02-30"))
        XCTAssertNil(TrendsFormatting.parseISODate("2026-3-1"))
        XCTAssertNil(TrendsFormatting.parseISODate("2026-03-01T00:00"))
        XCTAssertNil(TrendsFormatting.parseISODate(""))
        let next = TrendsFormatting.addingDays(1, to: date)
        XCTAssertEqual(next.timeIntervalSince(date), 86_400)
    }

    func testFormatValue() {
        XCTAssertEqual(TrendsFormatting.formatValue(75.0, unit: "score"), "75.0")
        XCTAssertEqual(TrendsFormatting.formatValue(11.44, unit: "strain"), "11.4")
        XCTAssertEqual(TrendsFormatting.formatValue(64.5, unit: "ms"), "64.5 ms")
        XCTAssertEqual(TrendsFormatting.formatValue(54.1, unit: "bpm"), "54.1 bpm")
        XCTAssertEqual(TrendsFormatting.formatValue(7.35, unit: "hr"), "7.35 hr")
        XCTAssertEqual(TrendsFormatting.formatValue(10234, unit: "steps"), "10,234 steps")
        XCTAssertEqual(TrendsFormatting.formatValue(1_234_567, unit: "steps"), "1,234,567 steps")
        XCTAssertEqual(TrendsFormatting.formatValue(999, unit: "steps"), "999 steps")
        XCTAssertEqual(TrendsFormatting.formatValue(49.1, unit: "mL/kg/min"), "49.1 mL/kg/min")
        XCTAssertEqual(TrendsFormatting.formatValue(0, unit: "min"), "0.0 min")
        XCTAssertEqual(TrendsFormatting.formatValue(nil, unit: "ms"), "—")
        XCTAssertEqual(TrendsFormatting.formatValue(Double.nan, unit: "ms"), "—")
    }

    func testFormatSignedChange() {
        XCTAssertEqual(TrendsFormatting.formatSignedChange(4.4, unit: "score"), "+4.4")
        XCTAssertEqual(TrendsFormatting.formatSignedChange(-0.9, unit: "bpm"), "-0.9 bpm")
        XCTAssertEqual(TrendsFormatting.formatSignedChange(0.3, unit: "hr"), "+0.30 hr")
        XCTAssertEqual(TrendsFormatting.formatSignedChange(1000, unit: "steps"), "+1,000 steps")
        XCTAssertEqual(TrendsFormatting.formatSignedChange(0, unit: "ms"), "0.0 ms")
        XCTAssertEqual(TrendsFormatting.formatSignedChange(-0.01, unit: "score"), "0.0")
        XCTAssertEqual(TrendsFormatting.formatSignedChange(nil, unit: "score"), "—")
    }

    func testFormatPeriodRangeAndShortDate() {
        XCTAssertEqual(TrendsFormatting.formatPeriodRange(start: "2026-02-23", end: "2026-03-01"), "Feb 23 – Mar 1, 2026")
        XCTAssertEqual(TrendsFormatting.formatPeriodRange(start: "2025-12-29", end: "2026-01-04"), "Dec 29, 2025 – Jan 4, 2026")
        XCTAssertEqual(TrendsFormatting.formatPeriodRange(start: "bad", end: "2026-03-01"), "bad – 2026-03-01")
        XCTAssertEqual(TrendsFormatting.formatShortDate("2026-03-01"), "Mar 1")
        XCTAssertEqual(TrendsFormatting.formatShortDate("nope"), "nope")
    }

    func testCardioBandAndStatusLabels() {
        XCTAssertEqual(TrendsFormatting.formatCardioBand(cardio(.inTarget, low: 238.0, high: 322.0, actual: 280)), "238–322 TRIMP")
        XCTAssertEqual(TrendsFormatting.formatCardioBand(cardio(.inTarget, low: 1190.4, high: 1610.6)), "1,190–1,611 TRIMP")
        XCTAssertEqual(TrendsFormatting.formatCardioBand(cardio(.insufficientData, actual: 280)), "Need more history")
        XCTAssertEqual(TrendsFormatting.cardioStatusLabel(.below), "Below")
        XCTAssertEqual(TrendsFormatting.cardioStatusLabel(.inTarget), "In")
        XCTAssertEqual(TrendsFormatting.cardioStatusLabel(.above), "Above")
        XCTAssertEqual(TrendsFormatting.cardioStatusLabel(.insufficientData), "Need more history")
        XCTAssertEqual(TrendsFormatting.cardioStatusLabel(.invalidData), "Invalid data")
    }

    func testSummaryStatusMessages() {
        XCTAssertNil(TrendsFormatting.summaryStatusMessage(status: .ok, detail: nil))
        XCTAssertNil(TrendsFormatting.summaryStatusMessage(status: .cached, detail: nil))
        XCTAssertEqual(
            TrendsFormatting.summaryStatusMessage(status: .pausedBudget, detail: "coach paused: budget reached")?
                .hasPrefix("Coach paused: monthly budget reached"),
            true
        )
        XCTAssertEqual(
            TrendsFormatting.summaryStatusMessage(status: .dailyLimit, detail: "x")?.hasPrefix("Daily coach limit reached"),
            true
        )
        XCTAssertEqual(
            TrendsFormatting.summaryStatusMessage(status: .noData, detail: nil),
            "No data recorded in this period to summarize."
        )
        XCTAssertEqual(
            TrendsFormatting.summaryStatusMessage(status: .unavailable, detail: "ANTHROPIC_API_KEY is not set."),
            "ANTHROPIC_API_KEY is not set."
        )
        XCTAssertEqual(
            TrendsFormatting.summaryStatusMessage(status: .unavailable, detail: "  "),
            "Coach summary is unavailable right now."
        )
        XCTAssertEqual(
            TrendsFormatting.summaryStatusMessage(status: .unknown("new"), detail: nil),
            "Coach summary is unavailable right now."
        )
    }

    func testCoverage() throws {
        let trend = try decodeTrend("trends_recovery_week_with_gaps")
        XCTAssertEqual(TrendsFormatting.formatCoverage(trend.summary), "5 of 7 days")
    }

    // MARK: - URLs

    func testTrendsEndpointURLs() throws {
        XCTAssertEqual(
            try TrendsEndpoint.trendsURL(baseURL: "http://localhost:8000", metric: .recovery, range: .week).absoluteString,
            "http://localhost:8000/trends?metric=recovery&range=week"
        )
        XCTAssertEqual(
            try TrendsEndpoint.trendsURL(
                baseURL: " https://mac.tail1234.ts.net/api/?x=1 ",
                metric: .sleepDuration,
                range: .sixMonths,
                end: "2026-03-01"
            ).absoluteString,
            "https://mac.tail1234.ts.net/api/trends?metric=sleep_duration&range=6m&end=2026-03-01"
        )
        XCTAssertEqual(
            try TrendsEndpoint.trendsURL(baseURL: "http://h:8000/", metric: .vo2max, range: .month, end: "  ").absoluteString,
            "http://h:8000/trends?metric=vo2max&range=month"
        )
        XCTAssertEqual(
            try TrendsEndpoint.weeklyReportURL(baseURL: "http://localhost:8000").absoluteString,
            "http://localhost:8000/reports/weekly"
        )
        XCTAssertEqual(
            try TrendsEndpoint.monthlyReportURL(baseURL: "http://localhost:8000/", end: "2026-03-01").absoluteString,
            "http://localhost:8000/reports/monthly?end=2026-03-01"
        )
        XCTAssertThrowsError(try TrendsEndpoint.trendsURL(baseURL: "localhost:8000", metric: .hrv, range: .week))
        XCTAssertThrowsError(try TrendsEndpoint.weeklyReportURL(baseURL: "   "))
        XCTAssertThrowsError(try TrendsEndpoint.monthlyReportURL(baseURL: "ftp://example.com"))
    }
}
