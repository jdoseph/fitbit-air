import SwiftUI
import UIKit

/// Journal tab: daily habit check-in (with past-day paging) and the Impact list.
struct JournalView: View {
    enum Pane: String, CaseIterable, Identifiable {
        case checkIn = "Check-in"
        case impact = "Impact"

        var id: String { rawValue }
    }

    @AppStorage("backendBaseURL") private var backendBaseURL: String = TodayEndpoint.defaultBaseURL
    @AppStorage("backendAPIToken") private var backendAPIToken: String = ""
    @StateObject private var viewModel = JournalViewModel()
    @State private var isShowingSettings = false
    @State private var pane: Pane = .checkIn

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
                        case .checkIn:
                            checkInContent
                        case .impact:
                            impactContent
                        }
                    }
                    .padding()
                }
                .refreshable {
                    await viewModel.refresh(baseURL: backendBaseURL, token: backendAPIToken)
                }
            }
            .background(Color(uiColor: .systemGroupedBackground))
            .navigationTitle("Journal")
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
                    Task { await viewModel.loadInitial(baseURL: savedURL, token: savedToken) }
                }
            }
            .task {
                if case .idle = viewModel.dayState {
                    await viewModel.loadInitial(baseURL: backendBaseURL, token: backendAPIToken)
                }
            }
        }
    }

    // MARK: - Check-in

    @ViewBuilder
    private var checkInContent: some View {
        VStack(alignment: .leading, spacing: 12) {
            if viewModel.selectedDate != nil {
                dateBar
            }
            if let saveError = viewModel.saveError {
                SaveErrorBanner(message: saveError) {
                    viewModel.dismissSaveError()
                }
            }
            switch viewModel.dayState {
            case .idle, .loading:
                ProgressView("Loading check-in…")
                    .frame(maxWidth: .infinity, minHeight: 320)
            case .loaded(let day):
                VStack(spacing: 10) {
                    ForEach(day.entries) { entry in
                        HabitRow(
                            entry: entry,
                            isSaving: viewModel.savingTagSlugs.contains(entry.tagSlug),
                            onTap: { tapped in
                                Task {
                                    await viewModel.toggle(
                                        tagSlug: entry.tagSlug,
                                        to: tapped,
                                        baseURL: backendBaseURL,
                                        token: backendAPIToken
                                    )
                                }
                            }
                        )
                    }
                }
            case .error(let message, let attemptedURL):
                JournalErrorView(
                    title: "Couldn't load your check-in",
                    message: message,
                    attemptedURL: attemptedURL,
                    onRetry: {
                        Task { await viewModel.refresh(baseURL: backendBaseURL, token: backendAPIToken) }
                    },
                    onOpenSettings: { isShowingSettings = true }
                )
            }
        }
    }

    private var dateBar: some View {
        HStack {
            Button {
                Task { await viewModel.stepDay(by: -1, baseURL: backendBaseURL, token: backendAPIToken) }
            } label: {
                Image(systemName: "chevron.left")
            }
            .accessibilityLabel("Previous day")

            Spacer()

            HStack(spacing: 8) {
                Text(viewModel.selectedDate ?? "")
                    .font(.headline.monospacedDigit())
                if viewModel.isShowingToday {
                    Text("Today")
                        .font(.caption.weight(.semibold))
                        .padding(.horizontal, 8)
                        .padding(.vertical, 3)
                        .background(Capsule().fill(Color.accentColor.opacity(0.2)))
                } else if viewModel.todayDate != nil {
                    Button("Today") {
                        Task { await viewModel.jumpToToday(baseURL: backendBaseURL, token: backendAPIToken) }
                    }
                    .font(.caption.weight(.semibold))
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                }
            }

            Spacer()

            Button {
                Task { await viewModel.stepDay(by: 1, baseURL: backendBaseURL, token: backendAPIToken) }
            } label: {
                Image(systemName: "chevron.right")
            }
            .disabled(!viewModel.canStepForward)
            .accessibilityLabel("Next day")
        }
        .padding(.horizontal, 4)
    }

    // MARK: - Impact

    @ViewBuilder
    private var impactContent: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text(JournalImpactFormatter.headerNote)
                .font(.footnote)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)

            switch viewModel.impactState {
            case .idle, .loading:
                ProgressView("Loading impacts…")
                    .frame(maxWidth: .infinity, minHeight: 240)
            case .loaded(let response):
                let reported = response.impacts.filter(\.hasReportedImpact)
                let pending = response.impacts.filter { !$0.hasReportedImpact }

                Text("Reported Impacts")
                    .font(.title3.weight(.semibold))
                if reported.isEmpty {
                    Text("No habit has \(response.minGroupDays) Yes and \(response.minGroupDays) No days with a score yet.")
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                } else {
                    ForEach(reported) { impact in
                        ImpactCard(impact: impact, minDays: response.minGroupDays)
                    }
                }

                if !pending.isEmpty {
                    Text("Not Enough Data Yet")
                        .font(.title3.weight(.semibold))
                        .padding(.top, 8)
                    ForEach(pending) { impact in
                        PendingImpactRow(impact: impact, minDays: response.minGroupDays)
                    }
                }
            case .error(let message, let attemptedURL):
                JournalErrorView(
                    title: "Couldn't load impacts",
                    message: message,
                    attemptedURL: attemptedURL,
                    onRetry: {
                        Task { await viewModel.refreshImpact(baseURL: backendBaseURL, token: backendAPIToken) }
                    },
                    onOpenSettings: { isShowingSettings = true }
                )
            }
        }
    }
}

// MARK: - Check-in rows

private struct HabitRow: View {
    let entry: JournalEntry
    let isSaving: Bool
    let onTap: (Bool) -> Void

    var body: some View {
        HStack(spacing: 10) {
            VStack(alignment: .leading, spacing: 2) {
                Text(entry.displayName)
                    .font(.body.weight(.medium))
                Text(statusText)
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            Spacer()
            if isSaving {
                ProgressView()
                    .controlSize(.small)
            }
            AnswerPill(title: "Yes", isSelected: entry.value == true, tint: .accentColor) {
                onTap(true)
            }
            AnswerPill(title: "No", isSelected: entry.value == false, tint: .gray) {
                onTap(false)
            }
        }
        .disabled(isSaving)
        .padding()
        .background(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .fill(Color(uiColor: .secondarySystemGroupedBackground))
        )
    }

    private var statusText: String {
        switch entry.value {
        case .some(true): return "Yes"
        case .some(false): return "No"
        case .none: return "Not logged"
        }
    }
}

private struct AnswerPill: View {
    let title: String
    let isSelected: Bool
    let tint: Color
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Text(title)
                .font(.subheadline.weight(.semibold))
                .frame(minWidth: 44)
                .padding(.horizontal, 10)
                .padding(.vertical, 6)
                .foregroundStyle(isSelected ? Color.white : Color.primary)
                .background(
                    Capsule().fill(isSelected ? tint : Color(uiColor: .tertiarySystemFill))
                )
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(isSelected ? .isSelected : [])
    }
}

private struct SaveErrorBanner: View {
    let message: String
    let onDismiss: () -> Void

    var body: some View {
        HStack(alignment: .top) {
            Label {
                Text("Couldn't save: \(message)")
                    .font(.footnote)
                    .fixedSize(horizontal: false, vertical: true)
            } icon: {
                Image(systemName: "exclamationmark.triangle")
            }
            Spacer()
            Button(action: onDismiss) {
                Image(systemName: "xmark")
            }
            .accessibilityLabel("Dismiss")
        }
        .padding()
        .background(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .fill(Color.red.opacity(0.15))
        )
    }
}

// MARK: - Impact rows

private struct ImpactCard: View {
    let impact: TagImpact
    let minDays: Int

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(impact.displayName)
                .font(.headline)
            MetricImpactRow(title: "Recovery", metric: impact.recovery, tagName: impact.displayName, minDays: minDays)
            MetricImpactRow(title: "Sleep", metric: impact.sleep, tagName: impact.displayName, minDays: minDays)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding()
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(Color(uiColor: .secondarySystemGroupedBackground))
        )
    }
}

private struct MetricImpactRow: View {
    let title: String
    let metric: MetricImpact
    let tagName: String
    let minDays: Int

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack {
                Text(title)
                    .font(.subheadline.weight(.semibold))
                Spacer()
                if metric.status == .ok, let delta = metric.delta {
                    Text(JournalImpactFormatter.signedDelta(delta))
                        .font(.title3.weight(.bold).monospacedDigit())
                        .foregroundStyle(Self.color(for: delta))
                }
            }
            Text(JournalImpactFormatter.summary(for: metric, minDays: minDays))
                .font(.caption.monospacedDigit())
                .foregroundStyle(.secondary)
            if let caption = JournalImpactFormatter.caption(for: metric, tagName: tagName) {
                Text(caption)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(10)
        .background(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .fill(background)
        )
        .accessibilityElement(children: .combine)
    }

    private var background: Color {
        guard metric.status == .ok, let delta = metric.delta else {
            return Color(uiColor: .tertiarySystemFill)
        }
        return Self.color(for: delta).opacity(0.15)
    }

    static func color(for delta: Double) -> Color {
        if delta > 0 { return .green }
        if delta < 0 { return .red }
        return .secondary
    }
}

private struct PendingImpactRow: View {
    let impact: TagImpact
    let minDays: Int

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(impact.displayName)
                .font(.subheadline.weight(.semibold))
            Text("Recovery: " + JournalImpactFormatter.progress(impact.recovery, minDays: minDays))
                .font(.caption.monospacedDigit())
                .foregroundStyle(.secondary)
            Text("Sleep: " + JournalImpactFormatter.progress(impact.sleep, minDays: minDays))
                .font(.caption.monospacedDigit())
                .foregroundStyle(.secondary)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding()
        .background(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .fill(Color(uiColor: .secondarySystemGroupedBackground))
        )
        .accessibilityElement(children: .combine)
    }
}

// MARK: - Error

private struct JournalErrorView: View {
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
        .frame(maxWidth: .infinity, minHeight: 320)
        .padding()
    }
}

#Preview {
    JournalView()
}
