import SwiftUI
import UIKit

/// Readiness & Vitals: compact unified Readiness card, in-app out-of-range alerts, and
/// nightly respiratory rate / SpO2 / skin temperature cards. No ECG, no push, no SMS.
struct VitalsView: View {
    let date: String
    let baseURL: String
    let apiToken: String

    @StateObject private var viewModel = VitalsViewModel()

    var body: some View {
        ScrollView {
            content
                .padding()
        }
        .refreshable {
            await viewModel.refresh(baseURL: baseURL, token: apiToken, date: date)
        }
        .background(Color(uiColor: .systemGroupedBackground))
        .navigationTitle("Readiness & Vitals")
        .navigationBarTitleDisplayMode(.inline)
        .task {
            if case .idle = viewModel.state {
                await viewModel.refresh(baseURL: baseURL, token: apiToken, date: date)
            }
        }
    }

    @ViewBuilder
    private var content: some View {
        switch viewModel.state {
        case .idle, .loading:
            ProgressView("Loading vitals…")
                .frame(maxWidth: .infinity, minHeight: 320)
        case .loaded(let payload):
            VitalsContent(payload: payload)
        case .error(let message, let attemptedURL):
            SleepVitalsErrorView(
                title: "Couldn't load vitals",
                message: message,
                attemptedURL: attemptedURL,
                onRetry: {
                    Task { await viewModel.refresh(baseURL: baseURL, token: apiToken, date: date) }
                }
            )
        }
    }
}

// MARK: - Loaded

private struct VitalsContent: View {
    let payload: VitalsViewModel.Payload

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text(payload.vitals.date)
                .font(.subheadline)
                .foregroundStyle(.secondary)

            ReadinessCard(readiness: payload.readiness.readiness)

            if !payload.vitals.alerts.isEmpty {
                Text("Out-of-Range Alerts")
                    .font(.headline)
                ForEach(payload.vitals.alerts) { alert in
                    VitalsAlertBanner(alert: alert)
                }
            }

            VitalCard(
                title: "Respiratory Rate",
                systemImage: "lungs.fill",
                metric: payload.vitals.respiratoryRate,
                formatValue: { String(format: "%.1f", $0) + " breaths/min" }
            )
            VitalCard(
                title: "Blood Oxygen (SpO2)",
                systemImage: "drop.fill",
                metric: payload.vitals.spo2,
                formatValue: { String(format: "%.1f%%", $0) }
            )
            VitalCard(
                title: "Skin Temperature",
                systemImage: "thermometer.medium",
                metric: payload.vitals.skinTemp,
                formatValue: { SleepVitalsFormatting.formatSignedDelta($0, unit: "°C") }
            )

            Text("In-app wellness alerts only, compared with your prior 30-night baseline. Not a medical device; Fitbit Air has no ECG.")
                .font(.caption)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
}

private struct ReadinessCard: View {
    let readiness: ReadinessInfo

    var body: some View {
        SleepVitalsCard(
            title: "Readiness",
            systemImage: "bolt.heart.fill",
            status: readiness.status,
            pill: readiness.zone?.displayLabel,
            tint: readiness.zone.map(Self.color(for:))
        ) {
            if readiness.status.isOK, let value = readiness.value {
                Text("\(value)")
                    .font(.system(size: 48, weight: .bold, design: .rounded))
                    .monospacedDigit()
                if let breakdown = SleepVitalsFormatting.formatReadinessBreakdown(
                    recoveryScore: readiness.recoveryScore,
                    debtPenalty: readiness.debtPenalty
                ) {
                    Text(breakdown)
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            } else {
                SleepVitalsMissingText(status: readiness.status, detail: readiness.detail)
            }
        }
    }

    static func color(for zone: RecoveryZone) -> Color {
        switch zone {
        case .green: return .green
        case .yellow: return .yellow
        case .red: return .red
        }
    }
}

private func severityColor(_ severity: AlertSeverity) -> Color? {
    switch severity {
    case .critical: return .red
    case .warning: return .orange
    case .none, .unknown: return nil
    }
}

private func metricLabel(_ metric: String) -> String {
    switch metric {
    case "respiratory_rate": return "Respiratory Rate"
    case "spo2": return "Blood Oxygen (SpO2)"
    case "skin_temp": return "Skin Temperature"
    default: return metric
    }
}

private struct VitalsAlertBanner: View {
    let alert: VitalsAlertInfo

    var body: some View {
        let color = severityColor(alert.severity) ?? .orange
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline) {
                Label(metricLabel(alert.metric), systemImage: "exclamationmark.triangle.fill")
                    .font(.subheadline.weight(.semibold))
                Spacer()
                SleepVitalsPill(text: alert.severity.displayLabel, color: color)
            }
            Text(alert.message)
                .font(.footnote)
                .fixedSize(horizontal: false, vertical: true)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding()
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(color.opacity(0.18))
        )
        .accessibilityElement(children: .combine)
    }
}

private struct VitalCard: View {
    let title: String
    let systemImage: String
    let metric: VitalMetricInfo
    let formatValue: (Double) -> String

    var body: some View {
        let alertColor = metric.hasAlert ? severityColor(metric.alertSeverity) : nil
        SleepVitalsCard(
            title: title,
            systemImage: systemImage,
            status: metric.status,
            pill: metric.hasAlert ? metric.alertSeverity.displayLabel : nil,
            tint: alertColor
        ) {
            if let value = metric.value, metric.status != .missingData, metric.status != .invalidData {
                Text(formatValue(value))
                    .font(.title2.weight(.bold))
                    .monospacedDigit()
                if let mean = metric.baselineMean, let sd = metric.baselineSd {
                    SleepVitalsRow(label: "30-day baseline", value: baselineText(mean: mean, sd: sd))
                }
                if let z = metric.zScore {
                    SleepVitalsRow(label: "z-score", value: String(format: "%+.2f", z))
                }
                if metric.status.isOK == false {
                    // e.g. insufficient baseline: the reading is real, the comparison is not yet.
                    Text(statusReason(status: metric.status, detail: metric.detail))
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            } else {
                SleepVitalsMissingText(status: metric.status, detail: metric.detail)
            }
        }
    }

    private func baselineText(mean: Double, sd: Double) -> String {
        if metric.metric == "skin_temp" {
            return SleepVitalsFormatting.formatSignedDelta(mean, unit: "°C") + String(format: " ± %.2f", sd)
        }
        return String(format: "%.1f ± %.1f", mean, sd)
    }
}

#Preview {
    NavigationStack {
        VitalsView(date: "2026-03-01", baseURL: TodayEndpoint.defaultBaseURL, apiToken: "")
    }
}
