import Foundation
import Combine

/// Drives `VitalsView` from `GET /vitals` + `GET /readiness`, loaded concurrently.
@MainActor
final class VitalsViewModel: ObservableObject {
    struct Payload: Equatable, Sendable {
        let vitals: VitalsResponse
        let readiness: ReadinessResponse
    }

    enum State: Equatable {
        case idle
        case loading
        case loaded(Payload)
        case error(message: String, attemptedURL: String)
    }

    @Published private(set) var state: State = .idle

    private let fetcher: any VitalsReadinessFetching

    init(fetcher: any VitalsReadinessFetching) {
        self.fetcher = fetcher
    }

    convenience init() {
        self.init(fetcher: URLSessionTodayClient())
    }

    var payload: Payload? {
        if case .loaded(let payload) = state { return payload }
        return nil
    }

    /// Loads both endpoints for `date` (default: today on the server, America/Chicago).
    /// Loaded data stays visible while reloading, and cancellation never clobbers state.
    func refresh(baseURL: String, token: String = "", date: String? = nil) async {
        let vitalsURL: URL
        let readinessURL: URL
        do {
            vitalsURL = try SleepVitalsEndpoint.makeURL(baseURL: baseURL, path: SleepVitalsEndpoint.vitalsPath, date: date)
            readinessURL = try SleepVitalsEndpoint.makeURL(
                baseURL: baseURL, path: SleepVitalsEndpoint.readinessPath, date: date
            )
        } catch {
            state = .error(message: TodayViewModel.message(for: error), attemptedURL: baseURL)
            return
        }

        let previous = state
        if payload == nil {
            state = .loading
        }

        let fetcher = self.fetcher
        do {
            async let vitals = fetcher.fetchVitals(from: vitalsURL, token: token)
            async let readiness = fetcher.fetchReadiness(from: readinessURL, token: token)
            let loaded = try await Payload(vitals: vitals, readiness: readiness)
            state = .loaded(loaded)
        } catch {
            if TodayViewModel.isCancellation(error) {
                if case .loading = state {
                    state = previous
                }
                return
            }
            state = .error(message: TodayViewModel.message(for: error), attemptedURL: vitalsURL.absoluteString)
        }
    }
}
