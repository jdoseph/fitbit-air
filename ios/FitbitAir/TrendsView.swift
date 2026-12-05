import Charts
import SwiftUI
import UIKit

/// Trends tab: multi-horizon metric charts (`W` / `M` / `6M`) and weekly/monthly reports.
struct TrendsView: View {
    enum Pane: String, CaseIterable, Identifiable {
        case charts = "Charts"
        case reports = "Reports"

        var id: String { rawValue }
    }

    @AppStorage("backendBaseURL") private var backendBaseURL: String = TodayEndpoint.defaultBaseURL
    @AppStorage("backendAPIToken") private var backendAPIToken: String = ""
    @StateObject private var viewModel = TrendsViewModel()
    @State private var isShowingSettings = false
    @State private var pane: Pane = .charts

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                Picker("Section", selection: $pane) {
                    ForEach(Pane.allCases) { item in
                        Text(item.rawValue).tag(item)
                    }
                }
                .pickerStyle(.segmented)
                .padding([.horizontal, .top])
                .padding(.bottom, 8)

                ScrollView {
                    Group {
                        switch pane {
                        case .charts:
                            chartsContent
                        case .reports:
                            ReportsView(
                                viewModel: viewModel,
                                onRetry: { period in
                                    Task {
                                        await viewModel.loadReport(period, baseURL: backendBaseURL, token: backendAPIToken)
                                    }
                                },
                                onOpenSettings: { isShowingSettings = true }
                            )
                        }
                    }
                    .padding()
                }
                .refreshable {
                    switch pane {
                    case .charts:
                        await viewModel.loadTrend(baseURL: backendBaseURL, token: backendAPIToken)
                    case .reports:
                        await viewModel.loadReports(baseURL: backendBaseURL, token: backendAPIToken)
                    }
                }
            }
            .background(Color(uiColor: .systemGroupedBackground))
            .navigationTitle("Trends")
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button {
                        isShowingSettings = true
                    } label: {
                        Image(systemName: "gearshape")
                    }
                    .accessibilityLabel("Settings")
                }
            }
            .sheet(isPresented: $isShowingSettings) {
                SettingsSheet(backendBaseURL: $backendBaseURL, apiToken: $backendAPIToken) { savedURL, savedToken in
                    Task {
                        await viewModel.loadTrend(baseURL: savedURL, token: savedToken)
                        if pane == .reports {
                            await viewModel.loadReports(baseURL: savedURL, token: savedToken)
                        }
                    }
                }
            }
            .task {
                await viewModel.loadTrendIfNeeded(baseURL: backendBaseURL, token: backendAPIToken)
            }
            .onChange(of: pane) { _, newPane in
                guard newPane == .reports else { return }
                Task { await viewModel.loadReportsIfNeeded(baseURL: backendBaseURL, token: backendAPIToken) }
            }
        }
    }

    // MARK: - Charts pane

    private var metricBinding: Binding<TrendMetric> {
        Binding(
            get: { viewModel.selectedMetric },
            set: { metric in
                Task { await viewModel.selectMetric(metric, baseURL: backendBaseURL, token: backendAPIToken) }
            }
        )
    }

    private var rangeBinding: Binding<TrendRange> {
        Binding(
            get: { viewModel.selectedRange },
            set: { range in
                Task { await viewModel.selectRange(range, baseURL: backendBaseURL, token: backendAPIToken) }
            }
        )
    }

    @ViewBuilder
    private var chartsContent: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(spacing: 12) {
                Menu {
                    Picker("Metric", selection: metricBinding) {
                        ForEach(TrendMetric.allCases) { metric in
                            Text(metric.label).tag(metric)
                        }
                    }
                } label: {
                    HStack(spacing: 4) {
                        Text(viewModel.selectedMetric.label)
                            .font(.headline)
                        Image(systemName: "chevron.up.chevron.down")
                            .font(.caption)
                    }
                }
                .accessibilityLabel("Metric: \(viewModel.selectedMetric.label)")

                Spacer()

                Picker("Range", selection: rangeBinding) {
                    ForEach(TrendRange.allCases) { range in
                        Text(range.title).tag(range)
                    }
                }
                .pickerStyle(.segmented)
                .frame(maxWidth: 160)
            }

            switch viewModel.trendState {
            case .idle, .loading:
                ProgressView("Loading \(viewModel.selectedMetric.label)…")
                    .frame(maxWidth: .infinity, minHeight: 280)
            case .loaded(let trend):
                TrendChartCard(trend: trend)
                TrendSummaryCard(trend: trend)
            case .error(let message, let attemptedURL):
                TrendsErrorView(
                    title: "Couldn't load trend",
                    message: message,
                    attemptedURL: attemptedURL,
                    onRetry: {
                        Task { await viewModel.loadTrend(baseURL: backendBaseURL, token: backendAPIToken) }
                    },
                    onOpenSettings: { isShowingSettings = true }
                )
            }
        }
    }
}

// MARK: - Chart

/// One plottable (non-null) point with a parsed UTC bucket date.
private struct TrendPlotPoint: Identifiable {
    let id: String
    let start: Date
    let end: Date
    let value: Double
}

private struct TrendPlotSegment: Identifiable {
    let id: Int
    let points: [TrendPlotPoint]
}

private struct TrendChartCard: View {
    let trend: TrendResponse

    private var startDate: Date? { TrendsFormatting.parseISODate(trend.startDate) }

    /// Exclusive upper bound so the last day's bar is fully visible.
    private var domainEnd: Date? {
        TrendsFormatting.parseISODate(trend.endDate).map { TrendsFormatting.addingDays(1, to: $0) }
    }

    private static func plotPoint(_ point: TrendPoint) -> TrendPlotPoint? {
        guard let value = point.value,
              let start = TrendsFormatting.parseISODate(point.bucketStart),
              let end = TrendsFormatting.parseISODate(point.bucketEnd)
        else {
            return nil
        }
        return TrendPlotPoint(id: point.bucketStart, start: start, end: TrendsFormatting.addingDays(1, to: end), value: value)
    }

    private var lineSegments: [TrendPlotSegment] {
        TrendsFormatting.lineSegments(from: trend.points).map { segment in
            TrendPlotSegment(id: segment.id, points: segment.points.compactMap(Self.plotPoint))
        }
    }

    private var bars: [TrendPlotPoint] {
        trend.points.compactMap(Self.plotPoint)
    }

    private var isBarChart: Bool {
        if case .bar = trend.chartType { return true }
        return false
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text(trend.label)
                    .font(.headline)
                Spacer()
                Text(TrendsFormatting.formatPeriodRange(start: trend.startDate, end: trend.endDate))
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            if trend.status == .missingData {
                missingCard
            } else if let startDate, let domainEnd, startDate < domainEnd {
                chart(start: startDate, end: domainEnd)
                    .frame(height: 220)
            } else {
                Text("Invalid chart dates from server.")
                    .font(.footnote)
                    .foregroundStyle(.secondary)
            }
            if trend.granularity == "weekly" {
                Text("Each bar/point is a weekly average of tracked days.")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            }
        }
        .padding()
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(Color(uiColor: .secondarySystemGroupedBackground))
        )
    }

    private var missingCard: some View {
        VStack(spacing: 10) {
            Image(systemName: "chart.xyaxis.line")
                .font(.system(size: 36))
                .foregroundStyle(.secondary)
            Text("No data in this window")
                .font(.subheadline.weight(.semibold))
            Text(trend.detail ?? "No data recorded in this window.")
                .font(.footnote)
                .foregroundStyle(.secondary)
                .multilineTextAlignment(.center)
                .fixedSize(horizontal: false, vertical: true)
        }
        .frame(maxWidth: .infinity, minHeight: 200)
        .background(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .fill(Color(uiColor: .tertiarySystemFill))
        )
    }

    @ViewBuilder
    private func chart(start: Date, end: Date) -> some View {
        let unit = trend.unit
        let label = trend.label
        if isBarChart {
            let isWeekly = trend.granularity == "weekly"
            Chart(bars) { point in
                // Vertical bars rising from 0. Only non-null buckets get a bar, so missing
                // days/weeks stay visibly empty.
                if isWeekly {
                    // 6M rolling 7-day buckets ([end - 181d, end]) don't align with calendar
                    // weeks, so place each bar at its bucket midpoint instead of `unit: .weekOfYear`.
                    BarMark(
                        x: .value("Date", Self.midpoint(of: point)),
                        y: .value(label, point.value),
                        width: .fixed(8)
                    )
                    .foregroundStyle(Color.accentColor)
                    .accessibilityLabel(Text(TrendsFormatting.formatShortDate(point.id)))
                    .accessibilityValue(Text(TrendsFormatting.formatValue(point.value, unit: unit)))
                } else {
                    BarMark(
                        x: .value("Date", point.start, unit: .day, calendar: TrendsFormatting.utcCalendar),
                        y: .value(label, point.value)
                    )
                    .foregroundStyle(Color.accentColor)
                    .accessibilityLabel(Text(TrendsFormatting.formatShortDate(point.id)))
                    .accessibilityValue(Text(TrendsFormatting.formatValue(point.value, unit: unit)))
                }
            }
            .chartXScale(domain: start...end)
            .chartYScale(domain: .automatic(includesZero: true))
            .chartXAxis { dateAxis }
            .environment(\.calendar, TrendsFormatting.utcCalendar)
        } else {
            Chart {
                ForEach(lineSegments) { segment in
                    ForEach(segment.points) { point in
                        lineMarks(point, segmentID: segment.id, label: label, unit: unit)
                    }
                }
            }
            .chartXScale(domain: start...end)
            .chartYScale(domain: .automatic(includesZero: false))
            .chartXAxis { dateAxis }
            .environment(\.calendar, TrendsFormatting.utcCalendar)
        }
    }

    private static func midpoint(of point: TrendPlotPoint) -> Date {
        point.start.addingTimeInterval(point.end.timeIntervalSince(point.start) / 2)
    }

    /// One series per contiguous run: nulls break the line instead of interpolating across
    /// missing days; the point mark keeps single-day islands visible.
    @ChartContentBuilder
    private func lineMarks(_ point: TrendPlotPoint, segmentID: Int, label: String, unit: String) -> some ChartContent {
        LineMark(
            x: .value("Date", point.start),
            y: .value(label, point.value),
            series: .value("Segment", "segment-\(segmentID)")
        )
        .foregroundStyle(Color.accentColor)
        .interpolationMethod(.linear)

        PointMark(
            x: .value("Date", point.start),
            y: .value(label, point.value)
        )
        .foregroundStyle(Color.accentColor)
        .symbolSize(24)
        .accessibilityLabel(Text(TrendsFormatting.formatShortDate(point.id)))
        .accessibilityValue(Text(TrendsFormatting.formatValue(point.value, unit: unit)))
    }

    private var dateAxis: some AxisContent {
        AxisMarks(values: .automatic(desiredCount: 5)) { value in
            AxisGridLine()
            AxisTick()
            AxisValueLabel {
                if let date = value.as(Date.self) {
                    // Format in UTC so bucket dates never shift a day in the device time zone.
                    Text(TrendsFormatting.formatShortDate(date))
                }
            }
        }
    }
}

// MARK: - Summary

private struct TrendSummaryCard: View {
    let trend: TrendResponse

    var body: some View {
        let summary = trend.summary
        VStack(alignment: .leading, spacing: 12) {
            Text("Summary")
                .font(.headline)
            LazyVGrid(columns: [GridItem(.flexible()), GridItem(.flexible())], alignment: .leading, spacing: 12) {
                stat("Average", TrendsFormatting.formatValue(summary.average, unit: trend.unit))
                stat("Latest", latestText(summary))
                stat("Min", TrendsFormatting.formatValue(summary.min, unit: trend.unit))
                stat("Max", TrendsFormatting.formatValue(summary.max, unit: trend.unit))
                stat("Coverage", TrendsFormatting.formatCoverage(summary))
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding()
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(Color(uiColor: .secondarySystemGroupedBackground))
        )
    }

    private func latestText(_ summary: TrendSummary) -> String {
        let value = TrendsFormatting.formatValue(summary.latest, unit: trend.unit)
        guard summary.latest != nil, let date = summary.latestDate else { return value }
        return "\(value) (\(TrendsFormatting.formatShortDate(date)))"
    }

    private func stat(_ title: String, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title)
                .font(.caption)
                .foregroundStyle(.secondary)
            Text(value)
                .font(.body.weight(.semibold).monospacedDigit())
        }
        .accessibilityElement(children: .combine)
    }
}

// MARK: - Error

struct TrendsErrorView: View {
    let title: String
    let message: String
    let attemptedURL: String
    let onRetry: () -> Void
    let onOpenSettings: () -> Void

    var body: some View {
        VStack(spacing: 16) {
            Image(systemName: "wifi.exclamationmark")
                .font(.system(size: 44))
                .foregroundStyle(.secondary)
            Text(title)
                .font(.headline)
            Text(message)
                .font(.subheadline)
                .multilineTextAlignment(.center)
                .fixedSize(horizontal: false, vertical: true)
            Text(attemptedURL)
                .font(.footnote.monospaced())
                .foregroundStyle(.secondary)
                .textSelection(.enabled)
            HStack(spacing: 12) {
                Button("Retry", action: onRetry)
                    .buttonStyle(.borderedProminent)
                Button("Open Settings", action: onOpenSettings)
                    .buttonStyle(.bordered)
            }
        }
        .frame(maxWidth: .infinity, minHeight: 280)
        .padding()
    }
}

#Preview {
    TrendsView()
}
