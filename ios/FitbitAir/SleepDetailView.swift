import SwiftUI
import UIKit

/// Sleep detail: summary, stages, need & 7-day debt, weekly consistency, bedtime coach.
struct SleepDetailView: View {
    let date: String
    let baseURL: String
    let apiToken: String

    @StateObject private var viewModel = SleepDetailViewModel()

    var body: some View {
        ScrollView {
            content
                .padding()
        }
        .refreshable {
            await viewModel.refresh(baseURL: baseURL, token: apiToken, date: date)
        }
        .background(Color(uiColor: .systemGroupedBackground))
        .navigationTitle("Sleep")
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
            ProgressView("Loading sleep…")
                .frame(maxWidth: .infinity, minHeight: 320)
        case .loaded(let response):
            SleepDetailContent(response: response)
        case .error(let message, let attemptedURL):
            SleepVitalsErrorView(
                title: "Couldn't load sleep",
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

private struct SleepDetailContent: View {
    let response: SleepDetailResponse

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text(response.date)
                .font(.subheadline)
                .foregroundStyle(.secondary)
            SleepSummaryCard(score: response.sleepScore, duration: response.duration)
            SleepStagesCard(stages: response.stages)
            SleepNeedDebtCard(need: response.needAndDebt)
            SleepConsistencyCard(consistency: response.consistency)
            BedtimeCoachCard(coach: response.bedtimeCoach)
        }
    }
}

private struct SleepSummaryCard: View {
    let score: SleepMetric
    let duration: SleepDurationInfo

    var body: some View {
        SleepVitalsCard(title: "Sleep Summary", systemImage: "bed.double.fill", status: score.status) {
            if score.status.isOK, let value = score.value {
                Text("\(value)")
                    .font(.system(size: 48, weight: .bold, design: .rounded))
                    .monospacedDigit()
            } else {
                SleepVitalsMissingText(status: score.status, detail: score.detail)
            }
            if duration.status.isOK, let asleep = duration.timeAsleepMin, let inBed = duration.timeInBedMin {
                SleepVitalsRow(label: "Asleep", value: SleepVitalsFormatting.formatMinutes(asleep))
                SleepVitalsRow(label: "In bed", value: SleepVitalsFormatting.formatMinutes(inBed))
                if let efficiency = duration.efficiencyPct {
                    SleepVitalsRow(label: "Efficiency", value: String(format: "%.1f%%", efficiency))
                }
            } else if score.status.isOK {
                SleepVitalsMissingText(status: duration.status, detail: duration.detail)
            }
        }
    }
}

private struct SleepStage: Identifiable {
    let name: String
    let minutes: Int
    let pct: Double
    let color: Color
    var id: String { name }
}

private struct SleepStagesCard: View {
    let stages: SleepStagesInfo

    private var segments: [SleepStage] {
        guard stages.status.isOK,
              let deep = stages.deepMin, let rem = stages.remMin,
              let light = stages.lightMin, let awake = stages.awakeMin,
              let deepPct = stages.deepPct, let remPct = stages.remPct,
              let lightPct = stages.lightPct, let awakePct = stages.awakePct
        else { return [] }
        return [
            SleepStage(name: "Deep", minutes: deep, pct: deepPct, color: .indigo),
            SleepStage(name: "REM", minutes: rem, pct: remPct, color: .purple),
            SleepStage(name: "Light", minutes: light, pct: lightPct, color: .blue),
            SleepStage(name: "Awake", minutes: awake, pct: awakePct, color: .orange),
        ]
    }

    var body: some View {
        SleepVitalsCard(title: "Sleep Stages", systemImage: "chart.bar.fill", status: stages.status) {
            let segments = self.segments
            if segments.isEmpty {
                // Never render fake 0 min / 0% bars for missing or empty stage rows.
                SleepVitalsMissingText(status: stages.status, detail: stages.detail)
            } else {
                StagesBar(segments: segments)
                    .frame(height: 18)
                    .accessibilityHidden(true)
                ForEach(segments) { stage in
                    HStack {
                        Circle().fill(stage.color).frame(width: 10, height: 10)
                        Text(stage.name)
                        Spacer()
                        Text(SleepVitalsFormatting.formatMinutes(stage.minutes))
                            .monospacedDigit()
                        Text(String(format: "%.1f%%", stage.pct))
                            .monospacedDigit()
                            .foregroundStyle(.secondary)
                            .frame(minWidth: 56, alignment: .trailing)
                    }
                    .font(.subheadline)
                }
                if let restorative = stages.restorativeMin, let restorativePct = stages.restorativePct {
                    Divider()
                    SleepVitalsRow(
                        label: "Restorative (Deep + REM)",
                        value: SleepVitalsFormatting.formatMinutes(restorative) + " · " + String(format: "%.1f%%", restorativePct)
                    )
                }
            }
        }
    }
}

private struct StagesBar: View {
    let segments: [SleepStage]

    var body: some View {
        GeometryReader { proxy in
            let total = max(segments.reduce(0) { $0 + $1.minutes }, 1)
            HStack(spacing: 0) {
                ForEach(segments) { stage in
                    Rectangle()
                        .fill(stage.color)
                        .frame(width: proxy.size.width * CGFloat(stage.minutes) / CGFloat(total))
                }
            }
            .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
        }
    }
}

private struct SleepNeedDebtCard: View {
    let need: SleepNeedDebtInfo

    var body: some View {
        SleepVitalsCard(title: "Sleep Need & 7-Day Debt", systemImage: "moon.zzz.fill", status: need.status) {
            if need.status.isOK, let recommended = need.recommendedNeedMin {
                Text("Tonight: " + SleepVitalsFormatting.formatMinutes(recommended))
                    .font(.title2.weight(.bold))
                    .monospacedDigit()
                if let base = need.baseNeedMin {
                    SleepVitalsRow(label: "Base need", value: SleepVitalsFormatting.formatMinutes(base))
                }
                if let debtContribution = need.debtContributionMin {
                    SleepVitalsRow(label: "Debt repayment", value: "+" + SleepVitalsFormatting.formatMinutes(debtContribution))
                }
                if let strainContribution = need.strainContributionMin {
                    SleepVitalsRow(label: "Strain adjustment", value: "+" + SleepVitalsFormatting.formatMinutes(strainContribution))
                }
                if let debt = need.debtMin {
                    Divider()
                    SleepVitalsRow(label: "7-day sleep debt", value: SleepVitalsFormatting.formatMinutes(debt))
                }
            } else {
                SleepVitalsMissingText(status: need.status, detail: need.detail)
            }
            Text("Based on \(need.nightsCounted) of \(need.windowDays) nights · naps are not tracked")
                .font(.caption)
                .foregroundStyle(.secondary)
        }
    }
}

private struct SleepConsistencyCard: View {
    let consistency: SleepConsistencyInfo

    var body: some View {
        SleepVitalsCard(title: "Weekly Consistency", systemImage: "calendar", status: consistency.status) {
            if consistency.status.isOK, let value = consistency.value {
                Text("\(value)")
                    .font(.system(size: 34, weight: .bold, design: .rounded))
                    .monospacedDigit()
                if let bedSd = consistency.bedtimeSdMin {
                    SleepVitalsRow(label: "Bedtime variability", value: String(format: "± %.1f min", bedSd))
                }
                if let wakeSd = consistency.wakeSdMin {
                    SleepVitalsRow(label: "Wake variability", value: String(format: "± %.1f min", wakeSd))
                }
                if let bedtime = consistency.typicalBedtime {
                    SleepVitalsRow(label: "Typical bedtime", value: SleepVitalsFormatting.formatClockTime(bedtime))
                }
                if let wake = consistency.typicalWakeTime {
                    SleepVitalsRow(label: "Typical wake time", value: SleepVitalsFormatting.formatClockTime(wake))
                }
            } else {
                SleepVitalsMissingText(status: consistency.status, detail: consistency.detail)
            }
            Text("\(consistency.nightsCounted) of \(consistency.windowDays) nights")
                .font(.caption)
                .foregroundStyle(.secondary)
        }
    }
}

private struct BedtimeCoachCard: View {
    let coach: BedtimeCoachInfo

    var body: some View {
        SleepVitalsCard(
            title: "Bedtime Coach",
            systemImage: "alarm.fill",
            status: coach.status,
            pill: coach.status.isOK ? coach.basis?.displayLabel : nil
        ) {
            if coach.status.isOK, let bedtime = coach.suggestedBedtime, let wake = coach.targetWakeTime {
                HStack(alignment: .firstTextBaseline, spacing: 24) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Bedtime").font(.caption).foregroundStyle(.secondary)
                        Text(SleepVitalsFormatting.formatClockTime(bedtime))
                            .font(.title2.weight(.bold))
                            .monospacedDigit()
                    }
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Wake").font(.caption).foregroundStyle(.secondary)
                        Text(SleepVitalsFormatting.formatClockTime(wake))
                            .font(.title2.weight(.bold))
                            .monospacedDigit()
                    }
                }
                if let sleep = coach.targetSleepMin {
                    SleepVitalsRow(label: "Target sleep", value: SleepVitalsFormatting.formatMinutes(sleep))
                }
                if let inBed = coach.targetInBedMin {
                    SleepVitalsRow(label: "Time in bed", value: SleepVitalsFormatting.formatMinutes(inBed))
                }
                if let rationale = coach.rationale {
                    Text(rationale)
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            } else {
                SleepVitalsMissingText(status: coach.status, detail: coach.detail)
            }
        }
    }
}

// MARK: - Shared Slice 5 building blocks (also used by VitalsView)

/// Rounded card with a header (title, optional pill or status badge) and custom content.
struct SleepVitalsCard<Content: View>: View {
    let title: String
    let systemImage: String
    let status: MetricStatus
    var pill: String? = nil
    var tint: Color? = nil
    @ViewBuilder let content: () -> Content

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline) {
                Label(title, systemImage: systemImage)
                    .font(.headline)
                Spacer()
                if !status.isOK {
                    SleepVitalsPill(text: status.displayLabel, color: nil)
                } else if let pill {
                    SleepVitalsPill(text: pill, color: tint)
                }
            }
            content()
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding()
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(cardFill)
        )
    }

    private var cardFill: Color {
        if status.isOK, let tint {
            return tint.opacity(0.22)
        }
        return Color(uiColor: .secondarySystemGroupedBackground)
    }
}

struct SleepVitalsPill: View {
    let text: String
    let color: Color?

    var body: some View {
        Text(text)
            .font(.caption.weight(.semibold))
            .foregroundStyle(color == nil ? Color.secondary : Color.primary)
            .padding(.horizontal, 10)
            .padding(.vertical, 4)
            .background(Capsule().fill(color.map { $0.opacity(0.45) } ?? Color(uiColor: .tertiarySystemFill)))
    }
}

struct SleepVitalsRow: View {
    let label: String
    let value: String

    var body: some View {
        HStack {
            Text(label)
                .foregroundStyle(.secondary)
            Spacer()
            Text(value)
                .monospacedDigit()
        }
        .font(.subheadline)
    }
}

/// Neutral "—" + reason for non-ok sections (never fake zero values).
struct SleepVitalsMissingText: View {
    let status: MetricStatus
    let detail: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("—")
                .font(.system(size: 34, weight: .bold, design: .rounded))
                .foregroundStyle(.secondary)
            Text(statusReason(status: status, detail: detail))
                .font(.footnote)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
}

struct SleepVitalsErrorView: View {
    let title: String
    let message: String
    let attemptedURL: String
    let onRetry: () -> Void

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
            Button("Retry", action: onRetry)
                .buttonStyle(.borderedProminent)
        }
        .frame(maxWidth: .infinity, minHeight: 320)
        .padding()
    }
}

#Preview {
    NavigationStack {
        SleepDetailView(date: "2026-03-01", baseURL: TodayEndpoint.defaultBaseURL, apiToken: "")
    }
}
