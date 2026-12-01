import Foundation

/// Builds `/sleep`, `/vitals` and `/readiness` URLs from the user-entered backend base URL.
enum SleepVitalsEndpoint {
    static let sleepPath = "/sleep"
    static let vitalsPath = "/vitals"
    static let readinessPath = "/readiness"

    /// Same normalization as `TodayEndpoint.makeURL(baseURL:path:)`, plus `?date=YYYY-MM-DD`
    /// when `date` is non-blank.
    static func makeURL(baseURL: String, path: String, date: String? = nil) throws -> URL {
        let url = try TodayEndpoint.makeURL(baseURL: baseURL, path: path)
        guard let trimmed = date?.trimmingCharacters(in: .whitespacesAndNewlines), !trimmed.isEmpty else {
            return url
        }
        guard var components = URLComponents(url: url, resolvingAgainstBaseURL: false) else {
            throw TodayClientError.invalidBaseURL(baseURL)
        }
        components.queryItems = [URLQueryItem(name: "date", value: trimmed)]
        guard let withDate = components.url else {
            throw TodayClientError.invalidBaseURL(baseURL)
        }
        return withDate
    }
}

/// `GET /sleep` abstraction so the view model can be tested without `URLSession`.
protocol SleepDetailFetching: Sendable {
    func fetchSleepDetail(from url: URL, token: String) async throws -> SleepDetailResponse
}

/// `GET /vitals` + `GET /readiness` abstraction.
protocol VitalsReadinessFetching: Sendable {
    func fetchVitals(from url: URL, token: String) async throws -> VitalsResponse
    func fetchReadiness(from url: URL, token: String) async throws -> ReadinessResponse
}

extension URLSessionTodayClient: SleepDetailFetching, VitalsReadinessFetching {
    func fetchSleepDetail(from url: URL, token: String) async throws -> SleepDetailResponse {
        try await sendSleepVitals(Self.makeRequest(url: url, token: token))
    }

    func fetchVitals(from url: URL, token: String) async throws -> VitalsResponse {
        try await sendSleepVitals(Self.makeRequest(url: url, token: token))
    }

    func fetchReadiness(from url: URL, token: String) async throws -> ReadinessResponse {
        try await sendSleepVitals(Self.makeRequest(url: url, token: token))
    }

    /// Mirrors `URLSessionTodayClient.send` (private to `TodayClient.swift`): 401 ->
    /// `.unauthorized`, other non-2xx -> `.httpStatus`, bad JSON -> `.decoding`.
    private func sendSleepVitals<T: Decodable>(_ request: URLRequest) async throws -> T {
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
            throw TodayClientError.decoding(Self.describeSleepVitalsDecoding(error))
        }
    }

    private static func describeSleepVitalsDecoding(_ error: Error) -> String {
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
