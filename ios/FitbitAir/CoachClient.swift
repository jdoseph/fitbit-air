import Foundation

/// Errors surfaced to the UI when calling `GET /feed` or `POST /coach/ask`.
enum CoachClientError: Error, Equatable, LocalizedError {
    case invalidBaseURL(String)
    case invalidResponse
    case httpStatus(Int, code: String?, detail: String?)
    case decoding(String)

    /// The backend refused the call because the monthly coach budget is exhausted.
    var isMonthlyBudgetReached: Bool {
        if case .httpStatus(429, let code, _) = self {
            return code == CoachErrorCode.monthlyBudgetReached
        }
        return false
    }

    var errorDescription: String? {
        switch self {
        case .invalidBaseURL(let raw):
            let shown = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            return shown.isEmpty
                ? "Backend URL is empty. Enter an http:// or https:// address in Settings."
                : "Invalid backend URL \"\(shown)\". Use http:// or https:// with a host, e.g. http://192.168.1.42:8000."
        case .invalidResponse:
            return "The server returned a non-HTTP response."
        case .httpStatus(let status, let code, let detail):
            switch code {
            case CoachErrorCode.monthlyBudgetReached:
                return "Coach paused: monthly budget reached. It resumes on the 1st (America/Chicago)."
            case CoachErrorCode.dailyLimitReached:
                return "Daily coach limit reached (20 calls). Try again tomorrow."
            case CoachErrorCode.promptTooLarge:
                return "The coach prompt is too large to send."
            case CoachErrorCode.missingAPIKey:
                return "The backend has no ANTHROPIC_API_KEY. Set it, or run the backend with FITBIT_AIR_COACH_CLIENT=fake."
            case CoachErrorCode.upstreamError:
                return "The coach service is unavailable right now. Try again shortly."
            default:
                if let detail, !detail.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    return "The server returned HTTP \(status): \(detail)"
                }
                return "The server returned HTTP \(status)."
            }
        case .decoding(let reason):
            return "Could not read the server response: \(reason)"
        }
    }
}

/// Builds coach endpoint URLs from the user-entered backend base URL, mirroring
/// `TodayEndpoint` normalization.
enum CoachEndpoint {
    static let feedPath = "/feed"
    static let askPath = "/coach/ask"

    static func feedURL(baseURL: String) throws -> URL {
        try makeURL(baseURL: baseURL, path: feedPath)
    }

    static func askURL(baseURL: String) throws -> URL {
        try makeURL(baseURL: baseURL, path: askPath)
    }

    /// Trims whitespace, requires an `http`/`https` scheme with a host, drops any query or
    /// fragment, strips trailing slashes from the path, preserves any sub-path, and appends `path`.
    static func makeURL(baseURL: String, path suffix: String) throws -> URL {
        var trimmed = baseURL.trimmingCharacters(in: .whitespacesAndNewlines)
        while trimmed.hasSuffix("/") {
            trimmed.removeLast()
        }
        guard !trimmed.isEmpty,
              var components = URLComponents(string: trimmed),
              let scheme = components.scheme?.lowercased(),
              scheme == "http" || scheme == "https",
              let host = components.host,
              !host.isEmpty
        else {
            throw CoachClientError.invalidBaseURL(baseURL)
        }
        components.scheme = scheme
        components.percentEncodedQuery = nil
        components.percentEncodedFragment = nil
        var path = components.percentEncodedPath
        while path.hasSuffix("/") {
            path.removeLast()
        }
        components.percentEncodedPath = path + suffix
        guard let url = components.url else {
            throw CoachClientError.invalidBaseURL(baseURL)
        }
        return url
    }
}

/// Abstraction over the network so the view model can be tested without `URLSession`.
protocol CoachService: Sendable {
    func fetchFeed(from url: URL) async throws -> FeedResponse
    func askCoach(at url: URL, question: String) async throws -> CoachAskResponse
}

/// Production client backed by `URLSession`.
struct URLSessionCoachClient: CoachService {
    var session: URLSession = .shared
    var feedTimeout: TimeInterval = 10
    /// Asking runs a model call on the backend, so allow more time.
    var askTimeout: TimeInterval = 90

    func fetchFeed(from url: URL) async throws -> FeedResponse {
        var request = URLRequest(
            url: url,
            cachePolicy: .reloadIgnoringLocalCacheData,
            timeoutInterval: feedTimeout
        )
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        return try await send(request, as: FeedResponse.self)
    }

    func askCoach(at url: URL, question: String) async throws -> CoachAskResponse {
        var request = URLRequest(
            url: url,
            cachePolicy: .reloadIgnoringLocalCacheData,
            timeoutInterval: askTimeout
        )
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONEncoder().encode(CoachAskRequest(question: question))
        return try await send(request, as: CoachAskResponse.self)
    }

    private func send<T: Decodable>(_ request: URLRequest, as type: T.Type) async throws -> T {
        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse else {
            throw CoachClientError.invalidResponse
        }
        guard (200..<300).contains(http.statusCode) else {
            let body = try? JSONDecoder().decode(CoachErrorBody.self, from: data)
            throw CoachClientError.httpStatus(http.statusCode, code: body?.code, detail: body?.detail)
        }
        do {
            return try JSONDecoder().decode(T.self, from: data)
        } catch {
            throw CoachClientError.decoding(Self.describe(error))
        }
    }

    private static func describe(_ error: Error) -> String {
        guard let decodingError = error as? DecodingError else {
            return error.localizedDescription
        }
        switch decodingError {
        case .keyNotFound(let key, _):
            return "missing key \"\(key.stringValue)\"."
        case .typeMismatch(_, let context), .valueNotFound(_, let context), .dataCorrupted(let context):
            let path = context.codingPath.map(\.stringValue).joined(separator: ".")
            return path.isEmpty ? context.debugDescription : "\(path): \(context.debugDescription)"
        @unknown default:
            return decodingError.localizedDescription
        }
    }
}
