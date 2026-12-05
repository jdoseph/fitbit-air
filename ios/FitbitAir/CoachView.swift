import SwiftUI
import UIKit

/// Coach tab: ask box plus a pull-to-refresh feed of insight / plan change / Q&A /
/// budget-paused cards. Pull-only: nothing is pushed to the device.
struct CoachView: View {
    @AppStorage("backendBaseURL") private var backendBaseURL: String = TodayEndpoint.defaultBaseURL
    @AppStorage("backendAPIToken") private var backendAPIToken: String = ""
    @StateObject private var viewModel = CoachViewModel()
    @State private var isShowingSettings = false
    @FocusState private var isAskFieldFocused: Bool

    var body: some View {
        NavigationStack {
            ScrollView {
                ZStack(alignment: .top) {
                    // Non-hit-testing filler so the tap-to-dismiss background below
                    // covers the empty area under short feeds, not just the content.
                    Color.clear
                        .containerRelativeFrame(.vertical)
                    VStack(alignment: .leading, spacing: 16) {
                        AskBox(viewModel: viewModel, isFocused: $isAskFieldFocused) {
                            Task { await viewModel.submitQuestion(baseURL: backendBaseURL, token: backendAPIToken) }
                        }
                        content
                            // Simultaneous so Retry / Open Settings buttons still fire.
                            .simultaneousGesture(TapGesture().onEnded { dismissKeyboard() })
                    }
                    .padding()
                }
                .frame(maxWidth: .infinity)
                .background {
                    // Taps on padding, gaps between cards, and empty space below the feed.
                    Color.clear
                        .contentShape(Rectangle())
                        .onTapGesture { dismissKeyboard() }
                }
            }
            .scrollDismissesKeyboard(.interactively)
            .refreshable {
                await viewModel.refresh(baseURL: backendBaseURL, token: backendAPIToken)
            }
            .background(Color(uiColor: .systemGroupedBackground))
            .navigationTitle("Coach")
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button {
                        isShowingSettings = true
                    } label: {
                        Image(systemName: "gearshape")
                    }
                    .accessibilityLabel("Settings")
                }
                ToolbarItemGroup(placement: .keyboard) {
                    Spacer()
                    Button("Done") { dismissKeyboard() }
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

    private func dismissKeyboard() {
        isAskFieldFocused = false
    }

    @ViewBuilder
    private var content: some View {
        switch viewModel.state {
        case .idle, .loading:
            ProgressView("Loading coach feed…")
                .frame(maxWidth: .infinity, minHeight: 240)
        case .loaded(let feed):
            CoachFeedList(feed: feed)
        case .error(let message, let attemptedURL):
            CoachErrorStateView(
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

// MARK: - Ask box

private struct AskBox: View {
    @ObservedObject var viewModel: CoachViewModel
    var isFocused: FocusState<Bool>.Binding
    let onSend: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .center, spacing: 8) {
                TextField("Ask your coach…", text: $viewModel.questionText, axis: .vertical)
                    .lineLimit(1...4)
                    .textFieldStyle(.roundedBorder)
                    .focused(isFocused)
                    .submitLabel(.send)
                    .onSubmit {
                        if viewModel.canSubmitQuestion { onSend() }
                    }
                    .disabled(viewModel.isSubmittingQuestion)

                if viewModel.isSubmittingQuestion {
                    ProgressView()
                        .frame(minWidth: 56)
                } else {
                    Button("Send", action: onSend)
                        .buttonStyle(.borderedProminent)
                        .disabled(!viewModel.canSubmitQuestion)
                }
            }

            if let message = viewModel.askErrorMessage {
                HStack(alignment: .top, spacing: 6) {
                    Image(systemName: "exclamationmark.circle.fill")
                        .foregroundStyle(.orange)
                    Text(message)
                        .font(.footnote)
                        .fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 0)
                    Button {
                        viewModel.dismissAskError()
                    } label: {
                        Image(systemName: "xmark")
                            .font(.caption)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("Dismiss error")
                }
            }
        }
        .padding()
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(Color(uiColor: .secondarySystemGroupedBackground))
        )
    }
}

// MARK: - Feed

private struct CoachFeedList: View {
    let feed: FeedResponse

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if feed.cards.isEmpty {
                EmptyFeedHint()
            } else {
                ForEach(feed.cards) { card in
                    CoachCardView(card: card)
                }
            }
            BudgetFooter(budget: feed.budget)
        }
    }
}

private struct EmptyFeedHint: View {
    var body: some View {
        VStack(spacing: 8) {
            Image(systemName: "sparkles")
                .font(.system(size: 36))
                .foregroundStyle(.secondary)
            Text("No coach cards yet")
                .font(.headline)
            Text("Ask a question above, or generate a morning brief with `POST /coach/brief`, then pull to refresh.")
                .font(.footnote)
                .foregroundStyle(.secondary)
                .multilineTextAlignment(.center)
        }
        .frame(maxWidth: .infinity, minHeight: 200)
        .padding()
    }
}

private struct BudgetFooter: View {
    let budget: CoachBudget

    private var summary: String {
        let spent = String(format: "%.2f", budget.monthSpendUSD)
        let cap = String(format: "%.2f", budget.monthlyCapUSD)
        return "\(budget.chicagoMonth): $\(spent) of $\(cap) · \(budget.dailyCallsUsed)/\(budget.dailyCallLimit) calls today"
    }

    var body: some View {
        Text(summary)
            .font(.caption)
            .foregroundStyle(.secondary)
            .frame(maxWidth: .infinity, alignment: .center)
            .padding(.top, 4)
    }
}

/// Visual style per card type so insight / plan change / Q&A / paused cards look distinct.
struct CoachCardStyle {
    let systemImage: String
    let badge: String
    let tint: Color

    static func style(for type: FeedCardType) -> CoachCardStyle {
        switch type {
        case .insight:
            return CoachCardStyle(systemImage: "lightbulb.fill", badge: "Insight", tint: .accentColor)
        case .planChange:
            return CoachCardStyle(systemImage: "calendar.badge.clock", badge: "Plan Change", tint: .teal)
        case .qa:
            return CoachCardStyle(systemImage: "bubble.left.and.bubble.right.fill", badge: "Q&A", tint: .purple)
        case .budgetPaused:
            return CoachCardStyle(systemImage: "exclamationmark.triangle.fill", badge: "Budget Paused", tint: .orange)
        case .unknown(let raw):
            return CoachCardStyle(systemImage: "square.text.square", badge: raw, tint: .secondary)
        }
    }
}

private struct CoachCardView: View {
    let card: FeedCard

    private var style: CoachCardStyle { CoachCardStyle.style(for: card.cardType) }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline) {
                Image(systemName: style.systemImage)
                    .foregroundStyle(style.tint)
                Text(style.badge)
                    .font(.caption.weight(.semibold))
                    .padding(.horizontal, 10)
                    .padding(.vertical, 4)
                    .background(Capsule().fill(style.tint.opacity(0.2)))
                Spacer()
            }

            Text(card.title)
                .font(.headline)
                .fixedSize(horizontal: false, vertical: true)

            if card.cardType == .qa, let question = card.question, !question.isEmpty {
                Text("“\(question)”")
                    .font(.subheadline.italic())
                    .foregroundStyle(.secondary)
                    .padding(.leading, 8)
                    .overlay(alignment: .leading) {
                        Rectangle()
                            .fill(style.tint.opacity(0.6))
                            .frame(width: 3)
                    }
                    .fixedSize(horizontal: false, vertical: true)
            }

            Text(card.body)
                .font(.body)
                .fixedSize(horizontal: false, vertical: true)

            Text(footer)
                .font(.caption)
                .foregroundStyle(.secondary)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding()
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(background)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .strokeBorder(stroke, lineWidth: 1)
        )
        .accessibilityElement(children: .combine)
    }

    private var footer: String {
        var parts: [String] = []
        if let target = card.targetDate {
            parts.append(target)
        }
        if let created = card.createdDate {
            parts.append(created.formatted(date: .abbreviated, time: .shortened))
        } else {
            parts.append(card.createdAt)
        }
        return parts.joined(separator: " · ")
    }

    private var background: Color {
        switch card.cardType {
        case .planChange:
            return Color.teal.opacity(0.14)
        case .budgetPaused:
            return Color.orange.opacity(0.18)
        case .insight, .qa, .unknown:
            return Color(uiColor: .secondarySystemGroupedBackground)
        }
    }

    private var stroke: Color {
        switch card.cardType {
        case .planChange:
            return Color.indigo.opacity(0.35)
        case .budgetPaused:
            return Color.red.opacity(0.5)
        case .insight, .qa, .unknown:
            return Color.clear
        }
    }
}

// MARK: - Error

private struct CoachErrorStateView: View {
    let message: String
    let attemptedURL: String
    let onRetry: () -> Void
    let onOpenSettings: () -> Void

    var body: some View {
        VStack(spacing: 16) {
            Image(systemName: "wifi.exclamationmark")
                .font(.system(size: 44))
                .foregroundStyle(.secondary)
            Text("Couldn't load the coach feed")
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
        .frame(maxWidth: .infinity, minHeight: 240)
        .padding()
    }
}

#Preview {
    CoachView()
}
