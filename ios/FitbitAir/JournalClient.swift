import Foundation

/// Builds `/journal*` URLs from the user-entered backend base URL, reusing
/// `TodayEndpoint.makeURL(baseURL:path:)` normalization.
enum JournalEndpoint {
    static func tagsURL(baseURL: String) throws -> URL {
        try TodayEndpoint.makeURL(baseURL: baseURL, path: "/journal/tags")
    }

    /// `/journal` when `date` is `nil`/blank (server defaults to today in America/Chicago),
    /// otherwise `/journal?date=YYYY-MM-DD`.
    static func journalURL(baseURL: String, date: String? = nil) throws -> URL {
        let url = try TodayEndpoint.makeURL(baseURL: baseURL, path: "/journal")
        let trimmed = date?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        guard !trimmed.isEmpty else { return url }
        guard var components = URLComponents(url: url, resolvingAgainstBaseURL: false) else {
            throw TodayClientError.invalidBaseURL(baseURL)
        }
        components.queryItems = [URLQueryItem(name: "date", value: trimmed)]
        guard let withQuery = components.url else {
            throw TodayClientError.invalidBaseURL(baseURL)
        }
        return withQuery
    }

    static func impactURL(baseURL: String) throws -> URL {
        try TodayEndpoint.makeURL(baseURL: baseURL, path: "/journal/impact")
    }
}

/// Abstraction over the network so the view model can be tested without `URLSession`.
protocol JournalFetching: Sendable {
    func fetchDay(from url: URL, token: String) async throws -> JournalDayResponse
    func saveDay(_ update: JournalDayUpdateRequest, to url: URL, token: String) async throws -> JournalDayResponse
    func fetchImpact(from url: URL, token: String) async throws -> JournalImpactResponse
}

/// Production journal client backed by `URLSession`.
struct URLSessionJournalClient: JournalFetching {
    var session: URLSession = .shared
    var timeout: TimeInterval = 10

    func fetchDay(from url: URL, token: String) async throws -> JournalDayResponse {
        try await send(URLSessionTodayClient.makeRequest(url: url, token: token))
    }

    func saveDay(_ update: JournalDayUpdateRequest, to url: URL, token: String) async throws -> JournalDayResponse {
        let body = try JSONEncoder().encode(update)
        return try await send(URLSessionTodayClient.makeRequest(url: url, method: "PUT", token: token, body: body))
    }

    func fetchImpact(from url: URL, token: String) async throws -> JournalImpactResponse {
        try await send(URLSessionTodayClient.makeRequest(url: url, token: token))
    }

    private func send<T: Decodable>(_ request: URLRequest) async throws -> T {
        var request = request
        request.timeoutInterval = timeout
        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse else {
            throw TodayClientError.invalidResponse
        }
        if http.statusCode == 401 {
            throw TodayClientError.unauthorized
        }
        guard (200..<300).contains(http.statusCode) else {
            throw TodayClientError.httpStatus(http.statusCode)
        }
        do {
            return try JSONDecoder().decode(T.self, from: data)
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
