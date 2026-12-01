import Foundation
import Combine

/// Drives the Coach tab: pull-only feed (idle -> loading -> loaded / error) plus the ask box.
@MainActor
final class CoachViewModel: ObservableObject {
    enum State: Equatable {
        case idle
        case loading
        case loaded(FeedResponse)
        case error(message: String, attemptedURL: String)
    }

    @Published private(set) var state: State = .idle
    @Published var questionText: String = ""
    @Published private(set) var isSubmittingQuestion = false
    /// Concise message from the last failed ask (cleared on the next successful ask).
    @Published private(set) var askErrorMessage: String?

    private let service: any CoachService

    init(service: any CoachService) {
        self.service = service
    }

    convenience init() {
        self.init(service: URLSessionCoachClient())
    }

    /// The currently displayed feed, if any.
    var feed: FeedResponse? {
        if case .loaded(let feed) = state { return feed }
        return nil
    }

    var trimmedQuestion: String {
        questionText.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// Send is disabled while the trimmed question is empty or a submission is in flight.
    var canSubmitQuestion: Bool {
        !trimmedQuestion.isEmpty && !isSubmittingQuestion
    }

    /// Loads `GET /feed` from `baseURL`, sending `token` as a bearer token when non-blank.
    ///
    /// - Existing `.loaded` cards stay visible while reloading (pull-to-refresh).
    /// - Cancellation (`CancellationError` / `URLError.cancelled`) never clobbers the
    ///   previous state; a cancelled first load falls back to the pre-load state.
    func refresh(baseURL: String, token: String = "") async {
        let url: URL
        do {
            url = try CoachEndpoint.feedURL(baseURL: baseURL)
        } catch {
            state = .error(message: Self.message(for: error), attemptedURL: baseURL)
            return
        }

        let previous = state
        if feed == nil {
            state = .loading
        }

        do {
            let feed = try await service.fetchFeed(from: url, token: token)
            state = .loaded(feed)
        } catch {
            if Self.isCancellation(error) {
                if case .loading = state {
                    state = previous
                }
                return
            }
            state = .error(message: Self.message(for: error), attemptedURL: url.absoluteString)
        }
    }

    /// Posts the trimmed question to `POST /coach/ask`, sending `token` as a bearer token
    /// when non-blank; on success clears the input and refreshes the feed. A `429
    /// monthly_budget_reached` shows the error AND refreshes the feed so the newly created
    /// paused card appears immediately.
    func submitQuestion(baseURL: String, token: String = "") async {
        let question = trimmedQuestion
        guard !question.isEmpty, !isSubmittingQuestion else { return }

        let url: URL
        do {
            url = try CoachEndpoint.askURL(baseURL: baseURL)
        } catch {
            askErrorMessage = Self.message(for: error)
            return
        }

        isSubmittingQuestion = true
        askErrorMessage = nil
        do {
            _ = try await service.askCoach(at: url, question: question, token: token)
            isSubmittingQuestion = false
            questionText = ""
            await refresh(baseURL: baseURL, token: token)
        } catch {
            isSubmittingQuestion = false
            if Self.isCancellation(error) {
                return
            }
            askErrorMessage = Self.message(for: error)
            if let clientError = error as? CoachClientError, clientError.isMonthlyBudgetReached {
                await refresh(baseURL: baseURL, token: token)
            }
        }
    }

    func dismissAskError() {
        askErrorMessage = nil
    }

    nonisolated static func isCancellation(_ error: Error) -> Bool {
        if error is CancellationError { return true }
        if let urlError = error as? URLError, urlError.code == .cancelled { return true }
        return false
    }

    nonisolated static func message(for error: Error) -> String {
        if let clientError = error as? CoachClientError, let description = clientError.errorDescription {
            return description
        }
        if let urlError = error as? URLError {
            switch urlError.code {
            case .timedOut:
                return "The request timed out. Is the backend running and reachable on this network?"
            case .cannotConnectToHost, .cannotFindHost, .networkConnectionLost, .notConnectedToInternet:
                return "Could not reach the backend (\(urlError.localizedDescription)) Check the URL, Wi-Fi, and Local Network permission."
            case .appTransportSecurityRequiresSecureConnection:
                return "App Transport Security blocked this plain-HTTP URL. Use a LAN IP, a .local host, localhost, or https://."
            default:
                return urlError.localizedDescription
            }
        }
        return error.localizedDescription
    }
}
