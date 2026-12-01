import Foundation

/// Errors surfaced to the UI when loading `GET /today`.
enum TodayClientError: Error, Equatable, LocalizedError {
    case invalidBaseURL(String)
    case invalidResponse
    case httpStatus(Int)
    case decoding(String)

    var errorDescription: String? {
        switch self {
        case .invalidBaseURL(let raw):
            let shown = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            return shown.isEmpty
                ? "Backend URL is empty. Enter an http:// or https:// address in Settings."
                : "Invalid backend URL \"\(shown)\". Use http:// or https:// with a host, e.g. http://192.168.1.42:8000."
        case .invalidResponse:
            return "The server returned a non-HTTP response."
        case .httpStatus(let code):
            return "The server returned HTTP \(code)."
        case .decoding(let reason):
            return "Could not read the server response: \(reason)"
        }
    }
}

/// Builds the `/today` endpoint URL from the user-entered backend base URL.
enum TodayEndpoint {
    static let defaultBaseURL = "http://localhost:8000"

    /// Trims whitespace, requires an `http`/`https` scheme with a host, drops any query or
    /// fragment, strips trailing slashes from the path, preserves any sub-path, and appends `/today`.
    static func makeURL(baseURL: String) throws -> URL {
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
            throw TodayClientError.invalidBaseURL(baseURL)
        }
        components.scheme = scheme
        // Drop query/fragment first, then strip trailing slashes from the path itself so
        // `http://host:8000/api/?x=1` becomes `/api/today` (not `/api//today`).
        components.percentEncodedQuery = nil
        components.percentEncodedFragment = nil
        var path = components.percentEncodedPath
        while path.hasSuffix("/") {
            path.removeLast()
        }
        components.percentEncodedPath = path + "/today"
        guard let url = components.url else {
            throw TodayClientError.invalidBaseURL(baseURL)
        }
        return url
    }
}

/// Abstraction over the network so the view model can be tested without `URLSession`.
protocol TodayFetching: Sendable {
    func fetchToday(from url: URL) async throws -> TodayResponse
}

/// Production fetcher backed by `URLSession`.
struct URLSessionTodayClient: TodayFetching {
    var session: URLSession = .shared
    var timeout: TimeInterval = 10

    func fetchToday(from url: URL) async throws -> TodayResponse {
        var request = URLRequest(
            url: url,
            cachePolicy: .reloadIgnoringLocalCacheData,
            timeoutInterval: timeout
        )
        request.setValue("application/json", forHTTPHeaderField: "Accept")

        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse else {
            throw TodayClientError.invalidResponse
        }
        guard (200..<300).contains(http.statusCode) else {
            throw TodayClientError.httpStatus(http.statusCode)
        }
        do {
            return try JSONDecoder().decode(TodayResponse.self, from: data)
        } catch {
            throw TodayClientError.decoding(Self.describe(error))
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
