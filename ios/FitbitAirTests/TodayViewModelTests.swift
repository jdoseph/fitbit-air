import Foundation
import XCTest
@testable import FitbitAir

// MARK: - Test doubles (no URLSession, no network)

/// Returns a configurable canned result immediately and records requested URLs and tokens.
final class StubFetcher: TodayFetching, @unchecked Sendable {
    private let lock = NSLock()
    private var storedResult: Result<TodayResponse, Error>
    private var storedURLs: [URL] = []
    private var storedTokens: [String] = []

    init(_ result: Result<TodayResponse, Error>) {
        storedResult = result
    }

    var result: Result<TodayResponse, Error> {
        get { locked { storedResult } }
        set { locked { storedResult = newValue } }
    }

    var requestedURLs: [URL] {
        locked { storedURLs }
    }

    var requestedTokens: [String] {
        locked { storedTokens }
    }

    func fetchToday(from url: URL, token: String) async throws -> TodayResponse {
        try record(url, token: token).get()
    }

    private func record(_ url: URL, token: String) -> Result<TodayResponse, Error> {
        locked {
            storedURLs.append(url)
            storedTokens.append(token)
            return storedResult
        }
    }

    private func locked<T>(_ body: () -> T) -> T {
        lock.lock()
        defer { lock.unlock() }
        return body()
    }
}

/// Suspends every fetch on a continuation until the test resumes it, so intermediate
/// view-model states can be observed deterministically.
final class SuspendingFetcher: TodayFetching, @unchecked Sendable {
    private let lock = NSLock()
    private var pending: [CheckedContinuation<TodayResponse, Error>] = []
    private var urls: [URL] = []
    private var tokens: [String] = []
    private var callWaiters: [(count: Int, continuation: CheckedContinuation<Void, Never>)] = []

    var requestedURLs: [URL] {
        lock.lock()
        defer { lock.unlock() }
        return urls
    }

    var requestedTokens: [String] {
        lock.lock()
        defer { lock.unlock() }
        return tokens
    }

    func fetchToday(from url: URL, token: String) async throws -> TodayResponse {
        try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<TodayResponse, Error>) in
            self.register(continuation, url: url, token: token)
        }
    }

    /// Suspends until `fetchToday` has been entered at least `count` times.
    func waitForCalls(_ count: Int) async {
        await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
            self.addWaiter(count: count, continuation: continuation)
        }
    }

    /// Resumes the oldest suspended fetch with `result`.
    func resumeNext(with result: Result<TodayResponse, Error>) {
        lock.lock()
        let continuation: CheckedContinuation<TodayResponse, Error>? = pending.isEmpty ? nil : pending.removeFirst()
        lock.unlock()
        continuation?.resume(with: result)
    }

    private func register(_ continuation: CheckedContinuation<TodayResponse, Error>, url: URL, token: String) {
        lock.lock()
        pending.append(continuation)
        urls.append(url)
        tokens.append(token)
        let callCount = urls.count
        let ready = callWaiters.filter { $0.count <= callCount }
        callWaiters.removeAll { $0.count <= callCount }
        lock.unlock()
        ready.forEach { $0.continuation.resume() }
    }

    private func addWaiter(count: Int, continuation: CheckedContinuation<Void, Never>) {
        lock.lock()
        if urls.count >= count {
            lock.unlock()
            continuation.resume()
            return
        }
        callWaiters.append((count: count, continuation: continuation))
        lock.unlock()
    }
}

private func makeResponse(date: String = "2026-03-01", sleep: Int = 89) -> TodayResponse {
    TodayResponse(
        date: date,
        recovery: RecoveryMetric(value: 80, zone: .green, status: .ok, detail: nil),
        strain: StrainMetric(value: 13.3, totalTrimp: 123.6, status: .ok, detail: nil),
        sleep: SleepMetric(value: sleep, status: .ok, detail: nil),
        acwr: AcwrMetric(value: 1.18, zone: .sweetSpot, acuteLoad: 100.0, chronicLoad: 85.0, status: .ok, detail: nil)
    )
}

private let defaultBase = TodayEndpoint.defaultBaseURL

// MARK: - View model

final class TodayViewModelTests: XCTestCase {
    @MainActor
    func testIdleToLoadingToLoaded() async {
        let fetcher = SuspendingFetcher()
        let viewModel = TodayViewModel(fetcher: fetcher)
        let response = makeResponse()
        XCTAssertEqual(viewModel.state, .idle)

        let task = Task { await viewModel.refresh(baseURL: defaultBase) }
        await fetcher.waitForCalls(1)
        XCTAssertEqual(viewModel.state, .loading)
        XCTAssertEqual(fetcher.requestedURLs.map(\.absoluteString), ["http://localhost:8000/today"])
        XCTAssertEqual(fetcher.requestedTokens, [""])

        fetcher.resumeNext(with: .success(response))
        await task.value
        XCTAssertEqual(viewModel.state, .loaded(response))
        XCTAssertEqual(viewModel.response, response)
    }

    @MainActor
    func testReloadKeepsLoadedDataVisibleUntilNewDataArrives() async {
        let fetcher = SuspendingFetcher()
        let viewModel = TodayViewModel(fetcher: fetcher)
        let first = makeResponse(sleep: 70)
        let second = makeResponse(sleep: 91)

        let initial = Task { await viewModel.refresh(baseURL: defaultBase) }
        await fetcher.waitForCalls(1)
        fetcher.resumeNext(with: .success(first))
        await initial.value
        XCTAssertEqual(viewModel.state, .loaded(first))

        let reload = Task { await viewModel.refresh(baseURL: defaultBase) }
        await fetcher.waitForCalls(2)
        XCTAssertEqual(viewModel.state, .loaded(first), "pull-to-refresh must not blank the cards")

        fetcher.resumeNext(with: .success(second))
        await reload.value
        XCTAssertEqual(viewModel.state, .loaded(second))
    }

    @MainActor
    func testThrownErrorProducesErrorState() async {
        let fetcher = StubFetcher(.failure(TodayClientError.httpStatus(500)))
        let viewModel = TodayViewModel(fetcher: fetcher)

        await viewModel.refresh(baseURL: "http://192.168.1.42:8000/")

        guard case .error(let message, let attemptedURL) = viewModel.state else {
            return XCTFail("expected error state, got \(viewModel.state)")
        }
        XCTAssertTrue(message.contains("500"), message)
        XCTAssertEqual(attemptedURL, "http://192.168.1.42:8000/today")
        XCTAssertEqual(fetcher.requestedURLs.count, 1)
    }

    @MainActor
    func testUnreachableHostProducesErrorState() async {
        let fetcher = StubFetcher(.failure(URLError(.cannotConnectToHost)))
        let viewModel = TodayViewModel(fetcher: fetcher)

        await viewModel.refresh(baseURL: defaultBase)

        guard case .error(let message, _) = viewModel.state else {
            return XCTFail("expected error state, got \(viewModel.state)")
        }
        XCTAssertFalse(message.isEmpty)
    }

    @MainActor
    func testDecodingFailureProducesErrorState() async {
        let fetcher = StubFetcher(.failure(TodayClientError.decoding("missing key \"date\".")))
        let viewModel = TodayViewModel(fetcher: fetcher)

        await viewModel.refresh(baseURL: defaultBase)

        guard case .error(let message, _) = viewModel.state else {
            return XCTFail("expected error state, got \(viewModel.state)")
        }
        XCTAssertTrue(message.contains("date"), message)
    }

    @MainActor
    func testInvalidBaseURLErrorsWithoutCallingFetcher() async {
        for bad in ["", "   ", "ftp://192.168.1.42:8000", "not a url", "http://"] {
            let fetcher = StubFetcher(.success(makeResponse()))
            let viewModel = TodayViewModel(fetcher: fetcher)

            await viewModel.refresh(baseURL: bad)

            guard case .error(let message, let attemptedURL) = viewModel.state else {
                XCTFail("expected error state for \(bad.debugDescription), got \(viewModel.state)")
                continue
            }
            XCTAssertFalse(message.isEmpty)
            XCTAssertEqual(attemptedURL, bad)
            XCTAssertTrue(fetcher.requestedURLs.isEmpty, "fetcher must not be called for \(bad.debugDescription)")
        }
    }

    @MainActor
    func testCancelledRefreshPreservesLoadedState() async {
        let response = makeResponse()
        let fetcher = StubFetcher(.success(response))
        let viewModel = TodayViewModel(fetcher: fetcher)
        await viewModel.refresh(baseURL: defaultBase)
        XCTAssertEqual(viewModel.state, .loaded(response))

        fetcher.result = .failure(CancellationError())
        await viewModel.refresh(baseURL: defaultBase)
        XCTAssertEqual(viewModel.state, .loaded(response))

        fetcher.result = .failure(URLError(.cancelled))
        await viewModel.refresh(baseURL: defaultBase)
        XCTAssertEqual(viewModel.state, .loaded(response))
        XCTAssertEqual(fetcher.requestedURLs.count, 3)
    }

    @MainActor
    func testCancelledInitialLoadDoesNotStickInLoading() async {
        let fetcher = StubFetcher(.failure(CancellationError()))
        let viewModel = TodayViewModel(fetcher: fetcher)

        await viewModel.refresh(baseURL: defaultBase)

        XCTAssertEqual(viewModel.state, .idle)
    }

    @MainActor
    func testRetryAfterErrorShowsLoadingThenLoaded() async {
        let fetcher = SuspendingFetcher()
        let viewModel = TodayViewModel(fetcher: fetcher)
        let response = makeResponse()

        let failing = Task { await viewModel.refresh(baseURL: defaultBase) }
        await fetcher.waitForCalls(1)
        fetcher.resumeNext(with: .failure(URLError(.timedOut)))
        await failing.value
        guard case .error = viewModel.state else {
            return XCTFail("expected error state, got \(viewModel.state)")
        }

        let retry = Task { await viewModel.refresh(baseURL: defaultBase) }
        await fetcher.waitForCalls(2)
        XCTAssertEqual(viewModel.state, .loading)
        fetcher.resumeNext(with: .success(response))
        await retry.value
        XCTAssertEqual(viewModel.state, .loaded(response))
    }
}

// MARK: - URL building

final class TodayEndpointTests: XCTestCase {
    private func url(_ base: String) throws -> String {
        try TodayEndpoint.makeURL(baseURL: base).absoluteString
    }

    func testDefaultBaseURL() throws {
        XCTAssertEqual(TodayEndpoint.defaultBaseURL, "http://localhost:8000")
        XCTAssertEqual(try url(TodayEndpoint.defaultBaseURL), "http://localhost:8000/today")
    }

    func testTrailingSlashesAreNormalized() throws {
        XCTAssertEqual(try url("http://192.168.1.42:8000/"), "http://192.168.1.42:8000/today")
        XCTAssertEqual(try url("http://192.168.1.42:8000///"), "http://192.168.1.42:8000/today")
        XCTAssertFalse(try url("http://192.168.1.42:8000///").contains("//today"))
    }

    func testWhitespaceIsTrimmed() throws {
        XCTAssertEqual(try url("  http://192.168.1.42:8000  \n"), "http://192.168.1.42:8000/today")
        XCTAssertEqual(try url("\thttp://my-mac.local:8000/ "), "http://my-mac.local:8000/today")
    }

    func testSubpathIsPreserved() throws {
        XCTAssertEqual(try url("https://host/api/"), "https://host/api/today")
        XCTAssertEqual(try url("https://host/api"), "https://host/api/today")
    }

    func testQueryAndFragmentAreDroppedBeforeSlashNormalization() throws {
        XCTAssertEqual(try url("http://host:8000/api/?x=1"), "http://host:8000/api/today")
        XCTAssertEqual(try url("http://host:8000/api//#frag"), "http://host:8000/api/today")
        XCTAssertEqual(try url("http://host:8000/?x=1&y=2#f"), "http://host:8000/today")
        XCTAssertEqual(try url("http://host:8000?x=1"), "http://host:8000/today")
    }

    func testInvalidBaseURLsAreRejected() {
        for bad in ["", "   ", "ftp://host:8000", "file:///tmp", "ws://host", "localhost:8000", "http://", "https:///", "not a url"] {
            XCTAssertThrowsError(try TodayEndpoint.makeURL(baseURL: bad), bad.debugDescription) { error in
                XCTAssertEqual(error as? TodayClientError, .invalidBaseURL(bad))
            }
        }
    }
}
