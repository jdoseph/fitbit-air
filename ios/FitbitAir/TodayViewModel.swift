import Foundation
import Combine

/// Drives the single Today screen: idle -> loading -> loaded / error.
@MainActor
final class TodayViewModel: ObservableObject {
    enum State: Equatable {
        case idle
        case loading
        case loaded(TodayResponse)
        case error(message: String, attemptedURL: String)
    }

    @Published private(set) var state: State = .idle
    /// When `GET /today` last succeeded on this device (drives the "Checked …" label).
    @Published private(set) var lastFetchedAt: Date?

    private let fetcher: any TodayFetching
    private let now: () -> Date

    init(fetcher: any TodayFetching, now: @escaping () -> Date = { Date() }) {
        self.fetcher = fetcher
        self.now = now
    }

    convenience init() {
        self.init(fetcher: URLSessionTodayClient())
    }

    /// The currently displayed response, if any.
    var response: TodayResponse? {
        if case .loaded(let response) = state { return response }
        return nil
    }

    /// Loads `GET /today` from `baseURL`, sending `token` as a bearer token when non-blank.
    ///
    /// - Existing `.loaded` data stays visible while reloading (pull-to-refresh).
    /// - Cancellation (`CancellationError` / `URLError.cancelled`) never clobbers the
    ///   previous state; a cancelled first load falls back to the pre-load state.
    func refresh(baseURL: String, token: String = "") async {
        let url: URL
        do {
            url = try TodayEndpoint.makeURL(baseURL: baseURL)
        } catch {
            state = .error(message: Self.message(for: error), attemptedURL: baseURL)
            return
        }

        let previous = state
        if response == nil {
            state = .loading
        }

        do {
            let response = try await fetcher.fetchToday(from: url, token: token)
            state = .loaded(response)
            lastFetchedAt = now()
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

    nonisolated static func isCancellation(_ error: Error) -> Bool {
        if error is CancellationError { return true }
        if let urlError = error as? URLError, urlError.code == .cancelled { return true }
        return false
    }

    nonisolated static func message(for error: Error) -> String {
        if let clientError = error as? TodayClientError, let description = clientError.errorDescription {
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
