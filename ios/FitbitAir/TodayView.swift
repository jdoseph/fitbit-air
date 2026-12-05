import SwiftUI
import UIKit

/// Single-screen dashboard for today's Recovery, Strain, Sleep and ACWR.
struct TodayView: View {
    @AppStorage("backendBaseURL") private var backendBaseURL: String = TodayEndpoint.defaultBaseURL
    @AppStorage("backendAPIToken") private var backendAPIToken: String = ""
    @StateObject private var viewModel = TodayViewModel()
    @State private var isShowingSettings = false

    var body: some View {
        NavigationStack {
            ScrollView {
                content
                    .padding()
            }
            .refreshable {
                await viewModel.refresh(baseURL: backendBaseURL, token: backendAPIToken)
            }
            .background(Color(uiColor: .systemGroupedBackground))
            .navigationTitle("Fitbit Air")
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
                    Task { await viewModel.refresh(baseURL: savedURL, token: savedToken) }
                }
            }
            .task {
                if case .idle = viewModel.state {
                    await viewModel.refresh(baseURL: backendBaseURL, token: backendAPIToken)
                }
            }
        }
    }

    @ViewBuilder
    private var content: some View {
        switch viewModel.state {
        case .idle, .loading:
            ProgressView("Loading today's metrics…")
                .frame(maxWidth: .infinity, minHeight: 320)
        case .loaded(let response):
            TodayDashboard(
                response: response,
                lastFetchedAt: viewModel.lastFetchedAt,
                baseURL: backendBaseURL,
                apiToken: backendAPIToken
            )
        case .error(let message, let attemptedURL):
            ErrorStateView(
                message: message,
                attemptedURL: attemptedURL,
                onRetry: {
                    Task { await viewModel.refresh(baseURL: backendBaseURL, token: backendAPIToken) }
                },
                onOpenSettings: {
                    isShowingSettings = true
                }
            )
        }
    }
}

// MARK: - Loaded

private struct TodayDashboard: View {
    let response: TodayResponse
    var lastFetchedAt: Date? = nil
    var baseURL: String = TodayEndpoint.defaultBaseURL
    var apiToken: String = ""

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text(response.date)
                .font(.subheadline)
                .foregroundStyle(.secondary)

            // Re-render every minute so the relative "Last synced …" text stays current.
            TimelineView(.periodic(from: .now, by: 60)) { context in
                let freshness = FreshnessFormatter.presentation(
                    freshness: response.freshness,
                    lastFetchedAt: lastFetchedAt,
                    now: context.date
                )
                VStack(alignment: .leading, spacing: 12) {
                    Text([freshness.lastSyncedText, freshness.lastFetchedText].compactMap { $0 }.joined(separator: " · "))
                        .font(.caption)
                        .foregroundStyle(.secondary)

                    if freshness.isStale, let message = freshness.staleMessage {
                        StaleDataBanner(message: message)
                    }
                }
            }

            if response.looksEmpty {
                EmptyDataBanner()
            }

            MetricCard(
                title: "Recovery",
                systemImage: "heart.fill",
                value: response.recovery.value.map { "\($0)" },
                subtitle: nil,
                status: response.recovery.status,
                detail: response.recovery.detail,
                tint: response.recovery.zone.map(Self.color(for:)),
                pill: response.recovery.zone?.displayLabel,
                isHero: true
            )

            MetricCard(
                title: "Strain",
                systemImage: "flame.fill",
                value: response.strain.value.map { String(format: "%.1f", $0) },
                subtitle: response.strain.totalTrimp.map { "TRIMP " + String(format: "%.1f", $0) },
                status: response.strain.status,
                detail: response.strain.detail
            )

            NavigationLink {
                SleepDetailView(date: response.date, baseURL: baseURL, apiToken: apiToken)
            } label: {
                MetricCard(
                    title: "Sleep",
                    systemImage: "bed.double.fill",
                    value: response.sleep.value.map { "\($0)" },
                    subtitle: nil,
                    status: response.sleep.status,
                    detail: response.sleep.detail,
                    showsDisclosure: true
                )
            }
            .buttonStyle(.plain)

            MetricCard(
                title: "ACWR",
                systemImage: "chart.line.uptrend.xyaxis",
                value: response.acwr.value.map { String(format: "%.2f", $0) },
                subtitle: Self.acwrSubtitle(response.acwr),
                status: response.acwr.status,
                detail: response.acwr.detail,
                pill: response.acwr.zone?.displayLabel
            )

            NavigationLink {
                VitalsView(date: response.date, baseURL: baseURL, apiToken: apiToken)
            } label: {
                ReadinessVitalsEntryCard()
            }
            .buttonStyle(.plain)
        }
    }

    static func color(for zone: RecoveryZone) -> Color {
        switch zone {
        case .green: return .green
        case .yellow: return .yellow
        case .red: return .red
        }
    }

    static func acwrSubtitle(_ acwr: AcwrMetric) -> String? {
        guard let acute = acwr.acuteLoad, let chronic = acwr.chronicLoad else { return nil }
        return "Acute " + String(format: "%.1f", acute) + " / Chronic " + String(format: "%.1f", chronic)
    }
}

private struct MetricCard: View {
    let title: String
    let systemImage: String
    let value: String?
    let subtitle: String?
    let status: MetricStatus
    let detail: String?
    var tint: Color? = nil
    var pill: String? = nil
    var isHero: Bool = false
    var showsDisclosure: Bool = false

    private var isOK: Bool { status.isOK }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline) {
                Label(title, systemImage: systemImage)
                    .font(.headline)
                Spacer()
                if !isOK {
                    StatusBadge(status: status)
                } else if let pill {
                    Text(pill)
                        .font(.caption.weight(.semibold))
                        .padding(.horizontal, 10)
                        .padding(.vertical, 4)
                        .background(Capsule().fill(pillBackground))
                }
                if showsDisclosure {
                    Image(systemName: "chevron.right")
                        .font(.footnote.weight(.semibold))
                        .foregroundStyle(.tertiary)
                }
            }

            Text(isOK ? (value ?? "—") : "—")
                .font(.system(size: isHero ? 56 : 34, weight: .bold, design: .rounded))
                .monospacedDigit()
                .foregroundStyle(isOK ? Color.primary : Color.secondary)

            if isOK, let subtitle {
                Text(subtitle)
                    .font(.subheadline)
                    .foregroundStyle(.secondary)
            }

            if !isOK {
                Text(statusReason(status: status, detail: detail))
                    .font(.footnote)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding()
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(cardBackground)
        )
        .accessibilityElement(children: .combine)
    }

    private var cardBackground: Color {
        if isOK, let tint {
            return tint.opacity(0.22)
        }
        return Color(uiColor: .secondarySystemGroupedBackground)
    }

    private var pillBackground: Color {
        if let tint {
            return tint.opacity(0.45)
        }
        return Color(uiColor: .tertiarySystemFill)
    }
}

/// Entry point to the Readiness & Vitals screen (Slice 5).
private struct ReadinessVitalsEntryCard: View {
    var body: some View {
        HStack(spacing: 12) {
            Image(systemName: "heart.text.square.fill")
                .font(.title2)
                .foregroundStyle(.pink)
            VStack(alignment: .leading, spacing: 2) {
                Text("Readiness & Vitals")
                    .font(.headline)
                Text("Unified readiness, breathing rate, SpO2 & skin temp")
                    .font(.footnote)
                    .foregroundStyle(.secondary)
            }
            Spacer()
            Image(systemName: "chevron.right")
                .font(.footnote.weight(.semibold))
                .foregroundStyle(.tertiary)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding()
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(Color(uiColor: .secondarySystemGroupedBackground))
        )
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
    }
}

private struct StatusBadge: View {
    let status: MetricStatus

    var body: some View {
        Text(status.displayLabel)
            .font(.caption.weight(.semibold))
            .foregroundStyle(.secondary)
            .padding(.horizontal, 10)
            .padding(.vertical, 4)
            .background(Capsule().fill(Color(uiColor: .tertiarySystemFill)))
    }
}

private struct EmptyDataBanner: View {
    var body: some View {
        Label {
            VStack(alignment: .leading, spacing: 4) {
                Text("No data for today yet")
                    .font(.subheadline.weight(.semibold))
                Text("On the server, run `uv run fitbit-air-seed` (seeds the same DB the server uses), then pull to refresh.")
                    .font(.footnote)
                    .foregroundStyle(.secondary)
            }
        } icon: {
            Image(systemName: "tray")
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding()
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(Color.orange.opacity(0.15))
        )
    }
}

private struct StaleDataBanner: View {
    let message: String

    var body: some View {
        Label {
            VStack(alignment: .leading, spacing: 4) {
                Text("Data may be stale")
                    .font(.subheadline.weight(.semibold))
                Text(message)
                    .font(.footnote)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        } icon: {
            Image(systemName: "clock.badge.exclamationmark")
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding()
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(Color.yellow.opacity(0.18))
        )
        .accessibilityElement(children: .combine)
    }
}

// MARK: - Error

private struct ErrorStateView: View {
    let message: String
    let attemptedURL: String
    let onRetry: () -> Void
    let onOpenSettings: () -> Void

    var body: some View {
        VStack(spacing: 16) {
            Image(systemName: "wifi.exclamationmark")
                .font(.system(size: 44))
                .foregroundStyle(.secondary)
            Text("Couldn't load today's metrics")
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
        .frame(maxWidth: .infinity, minHeight: 320)
        .padding()
    }
}

#Preview {
    TodayView()
}
