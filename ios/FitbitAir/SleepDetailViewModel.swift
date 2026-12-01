import Foundation
import Combine

/// Drives `SleepDetailView` from `GET /sleep`: idle -> loading -> loaded / error.
@MainActor
final class SleepDetailViewModel: ObservableObject {
    enum State: Equatable {
        case idle
        case loading
        case loaded(SleepDetailResponse)
        case error(message: String, attemptedURL: String)
    }

    @Published private(set) var state: State = .idle

    private let fetcher: any SleepDetailFetching

    init(fetcher: any SleepDetailFetching) {
        self.fetcher = fetcher
    }

    convenience init() {
        self.init(fetcher: URLSessionTodayClient())
    }

    var response: SleepDetailResponse? {
        if case .loaded(let response) = state { return response }
        return nil
    }

    /// Loads `GET /sleep?date=` with the same resilience rules as `TodayViewModel.refresh`:
    /// loaded data stays visible while reloading, and cancellation never clobbers state.
    func refresh(baseURL: String, token: String = "", date: String? = nil) async {
        let url: URL
        do {
            url = try SleepVitalsEndpoint.makeURL(baseURL: baseURL, path: SleepVitalsEndpoint.sleepPath, date: date)
        } catch {
            state = .error(message: TodayViewModel.message(for: error), attemptedURL: baseURL)
            return
        }

        let previous = state
        if response == nil {
            state = .loading
        }

        do {
            let response = try await fetcher.fetchSleepDetail(from: url, token: token)
            state = .loaded(response)
        } catch {
            if TodayViewModel.isCancellation(error) {
                if case .loading = state {
                    state = previous
                }
                return
            }
            state = .error(message: TodayViewModel.message(for: error), attemptedURL: url.absoluteString)
        }
    }
}
