import SwiftUI
import UIKit

/// Reports pane of the Trends tab: independent Weekly and Monthly report cards.
struct ReportsView: View {
    @ObservedObject var viewModel: TrendsViewModel
    let onRetry: (ReportPeriod) -> Void
    let onOpenSettings: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 20) {
            ForEach(ReportPeriod.allCases) { period in
                reportSection(period)
            }
        }
    }

    @ViewBuilder
    private func reportSection(_ period: ReportPeriod) -> some View {
        switch viewModel.reportState(for: period) {
        case .idle, .loading:
            VStack(alignment: .leading, spacing: 8) {
                Text(period.title)
                    .font(.title3.weight(.semibold))
                ProgressView("Loading \(period.title.lowercased())…")
                    .frame(maxWidth: .infinity, minHeight: 160)
            }
        case .loaded(let report):
            ReportCard(period: period, report: report)
        case .error(let message, let attemptedURL):
            VStack(alignment: .leading, spacing: 8) {
                Text(period.title)
                    .font(.title3.weight(.semibold))
                TrendsErrorView(
                    title: "Couldn't load \(period.title.lowercased())",
                    message: message,
                    attemptedURL: attemptedURL,
                    onRetry: { onRetry(period) },
                    onOpenSettings: onOpenSettings
                )
            }
        }
    }
}

// MARK: - Report card

private struct ReportCard: View {
    let period: ReportPeriod
    let report: ReportResponse

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            VStack(alignment: .leading, spacing: 2) {
                Text(period.title)
                    .font(.title3.weight(.semibold))
                Text(TrendsFormatting.formatPeriodRange(start: report.periodStart, end: report.periodEnd))
                    .font(.subheadline)
                Text("vs. " + TrendsFormatting.formatPeriodRange(start: report.previousPeriodStart, end: report.previousPeriodEnd))
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            CoachSummarySection(report: report)

            if let cardio = report.cardioLoad {
                CardioLoadSection(cardio: cardio)
            }

            WorkoutsSection(workouts: report.workouts)

            Vo2MaxSection(vo2: report.vo2max)

            MetricGrid(rows: report.metrics.rows)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding()
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(Color(uiColor: .secondarySystemGroupedBackground))
        )
    }
}

// MARK: - Coach summary

private struct CoachSummarySection: View {
    let report: ReportResponse

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Label("Coach Summary", systemImage: "sparkles")
                .font(.subheadline.weight(.semibold))
            if report.summaryStatus.hasSummary, let summary = report.summary {
                Text(summary)
                    .font(.callout)
                    .fixedSize(horizontal: false, vertical: true)
            } else if let message = TrendsFormatting.summaryStatusMessage(
                status: report.summaryStatus,
                detail: report.summaryDetail
            ) {
                ReportStatusBanner(status: report.summaryStatus, message: message)
            }
        }
    }
}

private struct ReportStatusBanner: View {
    let status: ReportSummaryStatus
    let message: String

    private var icon: String {
        switch status {
        case .pausedBudget: return "pause.circle"
        case .dailyLimit: return "clock.badge.exclamationmark"
        case .noData: return "tray"
        default: return "exclamationmark.triangle"
        }
    }

    private var tint: Color {
        switch status {
        case .pausedBudget, .dailyLimit: return .orange
        case .noData: return .gray
        default: return .red
        }
    }

    var body: some View {
        Label {
            Text(message)
                .font(.footnote)
                .fixedSize(horizontal: false, vertical: true)
        } icon: {
            Image(systemName: icon)
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .fill(tint.opacity(0.15))
        )
        .accessibilityElement(children: .combine)
    }
}

// MARK: - Cardio load

private struct CardioLoadSection: View {
    let cardio: CardioLoadTarget

    private var badgeTint: Color {
        switch cardio.status {
        case .inTarget: return .green
        case .below: return .blue
        case .above: return .orange
        default: return .gray
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("Weekly Target Cardio Load")
                    .font(.subheadline.weight(.semibold))
                Spacer()
                Text(TrendsFormatting.cardioStatusLabel(cardio.status))
                    .font(.caption.weight(.semibold))
                    .padding(.horizontal, 8)
                    .padding(.vertical, 3)
                    .background(Capsule().fill(badgeTint.opacity(0.2)))
            }
            if let low = cardio.targetLow, let high = cardio.targetHigh {
                CardioBandGauge(low: low, high: high, actual: cardio.actualLoad)
                    .frame(height: 22)
            }
            HStack {
                Text("Actual: " + TrendsFormatting.formatValue(cardio.actualLoad, unit: "score"))
                Spacer()
                Text("Target: " + TrendsFormatting.formatCardioBand(cardio))
            }
            .font(.caption.monospacedDigit())
            .foregroundStyle(.secondary)
            if let detail = cardio.detail {
                Text(detail)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .accessibilityElement(children: .combine)
    }
}

/// Horizontal gauge: the shaded target band with a marker at the actual weekly load.
private struct CardioBandGauge: View {
    let low: Double
    let high: Double
    let actual: Double?

    var body: some View {
        GeometryReader { geometry in
            let scaleMax = max(high * 1.3, (actual ?? 0) * 1.1, 1)
            let width = geometry.size.width
            let x: (Double) -> CGFloat = { CGFloat(min(max($0 / scaleMax, 0), 1)) * width }
            ZStack(alignment: .leading) {
                Capsule()
                    .fill(Color(uiColor: .tertiarySystemFill))
                    .frame(height: 8)
                Rectangle()
                    .fill(Color.green.opacity(0.45))
                    .frame(width: max(x(high) - x(low), 2), height: 8)
                    .offset(x: x(low))
                if let actual {
                    Circle()
                        .fill(Color.accentColor)
                        .frame(width: 14, height: 14)
                        .offset(x: x(actual) - 7)
                }
            }
            .frame(maxHeight: .infinity)
        }
    }
}

// MARK: - Workouts & VO2 max

private struct WorkoutsSection: View {
    let workouts: ReportWorkouts

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("Workouts")
                .font(.subheadline.weight(.semibold))
            if workouts.status == .missingData {
                Text("No tracked days in this period.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            } else {
                HStack {
                    Text(countText)
                    Text(countChange)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Text(TrendsFormatting.formatValue(workouts.totalMinutes, unit: "min"))
                    Text(TrendsFormatting.formatSignedChange(workouts.minutesChange, unit: "min"))
                        .foregroundStyle(.secondary)
                }
                .font(.callout.monospacedDigit())
            }
        }
        .accessibilityElement(children: .combine)
    }

    private var countText: String {
        guard let count = workouts.count else { return TrendsFormatting.missingValue }
        return count == 1 ? "1 session" : "\(count) sessions"
    }

    private var countChange: String {
        guard let change = workouts.countChange else { return TrendsFormatting.missingValue }
        return change > 0 ? "+\(change)" : "\(change)"
    }
}

private struct Vo2MaxSection: View {
    let vo2: ReportVo2Max

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("VO2 Max")
                .font(.subheadline.weight(.semibold))
            if vo2.status == .missingData || vo2.latest == nil {
                Text(vo2.detail ?? "No VO2 max data recorded in this period.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                HStack {
                    Text(TrendsFormatting.formatValue(vo2.latest, unit: "mL/kg/min"))
                    if let level = vo2.cardioFitnessLevel {
                        Text(level.replacingOccurrences(of: "_", with: " ").capitalized)
                            .font(.caption.weight(.semibold))
                            .padding(.horizontal, 6)
                            .padding(.vertical, 2)
                            .background(Capsule().fill(Color.accentColor.opacity(0.15)))
                    }
                    Spacer()
                    Text(TrendsFormatting.formatSignedChange(vo2.change, unit: "score"))
                        .foregroundStyle(.secondary)
                }
                .font(.callout.monospacedDigit())
            }
        }
        .accessibilityElement(children: .combine)
    }
}

// MARK: - Metric grid

private struct MetricGrid: View {
    let rows: [ReportMetricRow]

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("Averages vs. previous period")
                .font(.subheadline.weight(.semibold))
            ForEach(rows) { row in
                HStack {
                    Text(row.metric.label)
                        .font(.footnote)
                    Spacer()
                    Text(TrendsFormatting.formatValue(row.summary.average, unit: row.summary.unit))
                        .font(.footnote.weight(.semibold).monospacedDigit())
                    Text(TrendsFormatting.formatSignedChange(row.summary.change, unit: row.summary.unit))
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(.secondary)
                        .frame(minWidth: 64, alignment: .trailing)
                }
                .accessibilityElement(children: .combine)
            }
        }
    }
}
