import Foundation

/// Builds `/trends` and `/reports/*` URLs from the user-entered backend base URL, reusing
/// `TodayEndpoint.makeURL(baseURL:path:)` normalization.
enum TrendsEndpoint {
    /// `/trends?metric=<metric>&range=<range>[&end=YYYY-MM-DD]` (blank `end` -> server "today").
    static func trendsURL(baseURL: String, metric: TrendMetric, range: TrendRange, end: String? = nil) throws -> URL {
        let url = try TodayEndpoint.makeURL(baseURL: baseURL, path: "/trends")
        var items = [
            URLQueryItem(name: "metric", value: metric.rawValue),
            URLQueryItem(name: "range", value: range.rawValue),
        ]
        if let end = trimmedEnd(end) {
            items.append(URLQueryItem(name: "end", value: end))
        }
        return try withQuery(url, items: items, baseURL: baseURL)
    }

    static func weeklyReportURL(baseURL: String, end: String? = nil) throws -> URL {
        try reportURL(baseURL: baseURL, path: "/reports/weekly", end: end)
    }

    static func monthlyReportURL(baseURL: String, end: String? = nil) throws -> URL {
        try reportURL(baseURL: baseURL, path: "/reports/monthly", end: end)
    }

    private static func reportURL(baseURL: String, path: String, end: String?) throws -> URL {
        let url = try TodayEndpoint.makeURL(baseURL: baseURL, path: path)
        guard let end = trimmedEnd(end) else { return url }
        return try withQuery(url, items: [URLQueryItem(name: "end", value: end)], baseURL: baseURL)
    }

    private static func trimmedEnd(_ end: String?) -> String? {
        let trimmed = end?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return trimmed.isEmpty ? nil : trimmed
    }

    private static func withQuery(_ url: URL, items: [URLQueryItem], baseURL: String) throws -> URL {
        guard var components = URLComponents(url: url, resolvingAgainstBaseURL: false) else {
            throw TodayClientError.invalidBaseURL(baseURL)
        }
        components.queryItems = items
        guard let withQuery = components.url else {
            throw TodayClientError.invalidBaseURL(baseURL)
        }
        return withQuery
    }
}

/// Abstraction over the network so the view model can be tested without `URLSession`.
protocol TrendsFetching: Sendable {
    func fetchTrend(from url: URL, token: String) async throws -> TrendResponse
    func fetchReport(from url: URL, token: String) async throws -> ReportResponse
}

/// Production trends/reports client backed by `URLSession`.
struct URLSessionTrendsClient: TrendsFetching {
    var session: URLSession = .shared
    var trendTimeout: TimeInterval = 10
    /// Reports may wait on a first-time coach summary, so they get a longer timeout.
    var reportTimeout: TimeInterval = 60

    func fetchTrend(from url: URL, token: String) async throws -> TrendResponse {
        try await send(URLSessionTodayClient.makeRequest(url: url, token: token), timeout: trendTimeout)
    }

    func fetchReport(from url: URL, token: String) async throws -> ReportResponse {
        try await send(URLSessionTodayClient.makeRequest(url: url, token: token), timeout: reportTimeout)
    }

    private func send<T: Decodable>(_ request: URLRequest, timeout: TimeInterval) async throws -> T {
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
