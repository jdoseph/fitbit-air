import Foundation
import XCTest
@testable import FitbitAir

// MARK: - Test doubles (no URLSession, no network)

/// Returns configurable canned results immediately and records every call.
final class StubCoachService: CoachService, @unchecked Sendable {
    enum Call: Equatable {
        case feed(URL, token: String)
        case ask(URL, String, token: String)
    }

    private let lock = NSLock()
    private var storedFeedResult: Result<FeedResponse, Error>
    private var storedAskResult: Result<CoachAskResponse, Error>
    private var storedCalls: [Call] = []

    init(
        feed: Result<FeedResponse, Error> = .success(makeCoachFeed()),
        ask: Result<CoachAskResponse, Error> = .success(makeCoachAskResponse())
    ) {
        storedFeedResult = feed
        storedAskResult = ask
    }

    var feedResult: Result<FeedResponse, Error> {
        get { locked { storedFeedResult } }
        set { locked { storedFeedResult = newValue } }
    }

    var askResult: Result<CoachAskResponse, Error> {
        get { locked { storedAskResult } }
        set { locked { storedAskResult = newValue } }
    }

    var calls: [Call] {
        locked { storedCalls }
    }

    func fetchFeed(from url: URL, token: String) async throws -> FeedResponse {
        try locked { () -> Result<FeedResponse, Error> in
            storedCalls.append(.feed(url, token: token))
            return storedFeedResult
        }.get()
    }

    func askCoach(at url: URL, question: String, token: String) async throws -> CoachAskResponse {
        try locked { () -> Result<CoachAskResponse, Error> in
            storedCalls.append(.ask(url, question, token: token))
            return storedAskResult
        }.get()
    }

    private func locked<T>(_ body: () -> T) -> T {
        lock.lock()
        defer { lock.unlock() }
        return body()
    }
}

/// Suspends every call on a continuation until the test resumes it, so intermediate
/// view-model states can be observed deterministically.
final class SuspendingCoachService: CoachService, @unchecked Sendable {
    private let lock = NSLock()
    private var pendingFeeds: [CheckedContinuation<FeedResponse, Error>] = []
    private var pendingAsks: [CheckedContinuation<CoachAskResponse, Error>] = []
    private var callCount = 0
    private var feedURLs: [URL] = []
    private var feedTokens: [String] = []
    private var askQuestions: [String] = []
    private var askTokens: [String] = []
    private var callWaiters: [(count: Int, continuation: CheckedContinuation<Void, Never>)] = []

    var requestedFeedURLs: [URL] {
        lock.lock()
        defer { lock.unlock() }
        return feedURLs
    }

    var requestedFeedTokens: [String] {
        lock.lock()
        defer { lock.unlock() }
        return feedTokens
    }

    var askedQuestions: [String] {
        lock.lock()
        defer { lock.unlock() }
        return askQuestions
    }

    var askedTokens: [String] {
        lock.lock()
        defer { lock.unlock() }
        return askTokens
    }

    func fetchFeed(from url: URL, token: String) async throws -> FeedResponse {
        try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<FeedResponse, Error>) in
            self.register {
                self.pendingFeeds.append(continuation)
                self.feedURLs.append(url)
                self.feedTokens.append(token)
            }
        }
    }

    func askCoach(at url: URL, question: String, token: String) async throws -> CoachAskResponse {
        try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<CoachAskResponse, Error>) in
            self.register {
                self.pendingAsks.append(continuation)
                self.askQuestions.append(question)
                self.askTokens.append(token)
            }
        }
    }

    /// Suspends until the service has been entered at least `count` times in total.
    func waitForCalls(_ count: Int) async {
        await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
            lock.lock()
            if callCount >= count {
                lock.unlock()
                continuation.resume()
                return
            }
            callWaiters.append((count: count, continuation: continuation))
            lock.unlock()
        }
    }

    func resumeNextFeed(with result: Result<FeedResponse, Error>) {
        lock.lock()
        let continuation = pendingFeeds.isEmpty ? nil : pendingFeeds.removeFirst()
        lock.unlock()
        continuation?.resume(with: result)
    }

    func resumeNextAsk(with result: Result<CoachAskResponse, Error>) {
        lock.lock()
        let continuation = pendingAsks.isEmpty ? nil : pendingAsks.removeFirst()
        lock.unlock()
        continuation?.resume(with: result)
    }

    private func register(_ mutation: () -> Void) {
        lock.lock()
        mutation()
        callCount += 1
        let total = callCount
        let ready = callWaiters.filter { $0.count <= total }
        callWaiters.removeAll { $0.count <= total }
        lock.unlock()
        ready.forEach { $0.continuation.resume() }
    }
}

// MARK: - Builders (internal so they can be used as default arguments)

func makeCoachCard(
    id: Int,
    type: FeedCardType = .insight,
    title: String = "Morning Brief — 2026-03-01",
    body: String = "Recovery is green.",
    question: String? = nil
) -> FeedCard {
    FeedCard(
        id: id,
        cardType: type,
        title: title,
        body: body,
        question: question,
        targetDate: "2026-03-01",
        createdAt: "2026-03-01T13:00:00Z"
    )
}

func makeCoachBudget(paused: Bool = false, calls: Int = 1) -> CoachBudget {
    CoachBudget(
        chicagoMonth: "2026-03",
        monthSpendUSD: paused ? 5.0 : 0.000475,
        monthlyCapUSD: 5.0,
        chicagoDate: "2026-03-01",
        dailyCallsUsed: calls,
        dailyCallLimit: 20,
        paused: paused
    )
}

func makeCoachFeed(_ cards: [FeedCard] = [makeCoachCard(id: 1)], paused: Bool = false) -> FeedResponse {
    FeedResponse(cards: cards, budget: makeCoachBudget(paused: paused))
}

func makeCoachAskResponse(question: String = "Should I run intervals today?") -> CoachAskResponse {
    let card = makeCoachCard(id: 2, type: .qa, title: "Intervals today", body: "Yes.", question: question)
    return CoachAskResponse(
        question: question,
        answer: card.body,
        card: card,
        planChangeCard: nil,
        usage: CoachUsage(model: "claude-haiku-5-5", inputTokens: 2500, outputTokens: 450, costUSD: 0.000475)
    )
}

private let defaultBase = TodayEndpoint.defaultBaseURL
private let testToken = "test-token"
private let feedURL = URL(string: "http://localhost:8000/feed")!
private let askURL = URL(string: "http://localhost:8000/coach/ask")!

// MARK: - Feed refresh

final class CoachViewModelTests: XCTestCase {
    @MainActor
    func testIdleToLoadingToLoaded() async {
        let service = SuspendingCoachService()
        let viewModel = CoachViewModel(service: service)
        let feed = makeCoachFeed()
        XCTAssertEqual(viewModel.state, .idle)

        let task = Task { await viewModel.refresh(baseURL: defaultBase, token: testToken) }
        await service.waitForCalls(1)
        XCTAssertEqual(viewModel.state, .loading)
        XCTAssertEqual(service.requestedFeedURLs, [feedURL])
        XCTAssertEqual(service.requestedFeedTokens, [testToken])

        service.resumeNextFeed(with: .success(feed))
        await task.value
        XCTAssertEqual(viewModel.state, .loaded(feed))
        XCTAssertEqual(viewModel.feed, feed)
    }

    @MainActor
    func testPullToRefreshKeepsLoadedFeedVisible() async {
        let service = SuspendingCoachService()
        let viewModel = CoachViewModel(service: service)
        let first = makeCoachFeed([makeCoachCard(id: 1)])
        let second = makeCoachFeed([makeCoachCard(id: 2), makeCoachCard(id: 1)])

        let initial = Task { await viewModel.refresh(baseURL: defaultBase, token: testToken) }
        await service.waitForCalls(1)
        service.resumeNextFeed(with: .success(first))
        await initial.value

        let reload = Task { await viewModel.refresh(baseURL: defaultBase, token: testToken) }
        await service.waitForCalls(2)
        XCTAssertEqual(viewModel.state, .loaded(first), "pull-to-refresh must not blank the cards")

        service.resumeNextFeed(with: .success(second))
        await reload.value
        XCTAssertEqual(viewModel.state, .loaded(second))
        XCTAssertEqual(service.requestedFeedTokens, [testToken, testToken])
    }

    @MainActor
    func testEmptyFeedLoads() async {
        let empty = makeCoachFeed([])
        let service = StubCoachService(feed: .success(empty))
        let viewModel = CoachViewModel(service: service)
        await viewModel.refresh(baseURL: defaultBase, token: testToken)
        XCTAssertEqual(viewModel.state, .loaded(empty))
        XCTAssertEqual(viewModel.feed?.cards, [])
        XCTAssertEqual(service.calls, [.feed(feedURL, token: testToken)])
    }

    @MainActor
    func testErrorStateShowsReasonAndAttemptedURL() async {
        let service = StubCoachService(feed: .failure(CoachClientError.httpStatus(500, code: nil, detail: nil)))
        let viewModel = CoachViewModel(service: service)

        await viewModel.refresh(baseURL: "http://192.168.1.42:8000/", token: testToken)

        guard case .error(let message, let attemptedURL) = viewModel.state else {
            return XCTFail("expected error state, got \(viewModel.state)")
        }
        XCTAssertTrue(message.contains("500"), message)
        XCTAssertEqual(attemptedURL, "http://192.168.1.42:8000/feed")
    }

    @MainActor
    func testUnauthorizedErrorShowsTokenGuidance() async {
        let service = StubCoachService(
            feed: .failure(CoachClientError.httpStatus(401, code: nil, detail: "Not authenticated"))
        )
        let viewModel = CoachViewModel(service: service)

        await viewModel.refresh(baseURL: defaultBase, token: "wrong-token")

        guard case .error(let message, let attemptedURL) = viewModel.state else {
            return XCTFail("expected error state, got \(viewModel.state)")
        }
        XCTAssertEqual(message, TodayClientError.unauthorizedMessage)
        XCTAssertEqual(attemptedURL, feedURL.absoluteString)
    }

    @MainActor
    func testInvalidBaseURLErrorsWithoutCallingService() async {
        for bad in ["", "   ", "ftp://192.168.1.42:8000", "not a url", "http://"] {
            let service = StubCoachService()
            let viewModel = CoachViewModel(service: service)

            await viewModel.refresh(baseURL: bad, token: testToken)

            guard case .error(let message, let attemptedURL) = viewModel.state else {
                XCTFail("expected error state for \(bad.debugDescription), got \(viewModel.state)")
                continue
            }
            XCTAssertFalse(message.isEmpty)
            XCTAssertEqual(attemptedURL, bad)
            XCTAssertTrue(service.calls.isEmpty, "service must not be called for \(bad.debugDescription)")
        }
    }

    @MainActor
    func testCancelledRefreshPreservesLoadedFeed() async {
        let feed = makeCoachFeed()
        let service = StubCoachService(feed: .success(feed))
        let viewModel = CoachViewModel(service: service)
        await viewModel.refresh(baseURL: defaultBase, token: testToken)
        XCTAssertEqual(viewModel.state, .loaded(feed))

        service.feedResult = .failure(CancellationError())
        await viewModel.refresh(baseURL: defaultBase, token: testToken)
        XCTAssertEqual(viewModel.state, .loaded(feed))

        service.feedResult = .failure(URLError(.cancelled))
        await viewModel.refresh(baseURL: defaultBase, token: testToken)
        XCTAssertEqual(viewModel.state, .loaded(feed))
        XCTAssertEqual(service.calls.count, 3)
    }

    @MainActor
    func testCancelledInitialLoadDoesNotStickInLoading() async {
        let service = StubCoachService(feed: .failure(CancellationError()))
        let viewModel = CoachViewModel(service: service)
        await viewModel.refresh(baseURL: defaultBase, token: testToken)
        XCTAssertEqual(viewModel.state, .idle)
    }

    // MARK: - Ask

    @MainActor
    func testSubmitQuestionClearsInputAndRefreshesFeed() async {
        let refreshed = makeCoachFeed([makeCoachCard(id: 2, type: .qa, question: "Should I run intervals today?"), makeCoachCard(id: 1)])
        let service = StubCoachService(feed: .success(refreshed))
        let viewModel = CoachViewModel(service: service)
        viewModel.questionText = "  Should I run intervals today?  "
        XCTAssertTrue(viewModel.canSubmitQuestion)

        await viewModel.submitQuestion(baseURL: defaultBase, token: testToken)

        XCTAssertEqual(service.calls, [
            .ask(askURL, "Should I run intervals today?", token: testToken),
            .feed(feedURL, token: testToken),
        ])
        XCTAssertEqual(viewModel.questionText, "")
        XCTAssertFalse(viewModel.isSubmittingQuestion)
        XCTAssertNil(viewModel.askErrorMessage)
        XCTAssertEqual(viewModel.state, .loaded(refreshed))
    }

    @MainActor
    func testSubmittingStateDisablesSend() async {
        let service = SuspendingCoachService()
        let viewModel = CoachViewModel(service: service)
        viewModel.questionText = "Rest day?"

        let task = Task { await viewModel.submitQuestion(baseURL: defaultBase, token: testToken) }
        await service.waitForCalls(1)
        XCTAssertTrue(viewModel.isSubmittingQuestion)
        XCTAssertFalse(viewModel.canSubmitQuestion)
        XCTAssertEqual(service.askedQuestions, ["Rest day?"])
        XCTAssertEqual(service.askedTokens, [testToken])

        // A second submit while in flight is a no-op.
        await viewModel.submitQuestion(baseURL: defaultBase, token: testToken)
        XCTAssertEqual(service.askedQuestions, ["Rest day?"])

        service.resumeNextAsk(with: .success(makeCoachAskResponse(question: "Rest day?")))
        await service.waitForCalls(2)
        XCTAssertFalse(viewModel.isSubmittingQuestion)
        XCTAssertEqual(service.requestedFeedTokens, [testToken])
        service.resumeNextFeed(with: .success(makeCoachFeed()))
        await task.value
        XCTAssertEqual(viewModel.questionText, "")
    }

    @MainActor
    func testBlankQuestionIsNoOp() async {
        for blank in ["", "   ", "\n\t "] {
            let service = StubCoachService()
            let viewModel = CoachViewModel(service: service)
            viewModel.questionText = blank
            XCTAssertFalse(viewModel.canSubmitQuestion)

            await viewModel.submitQuestion(baseURL: defaultBase, token: testToken)

            XCTAssertTrue(service.calls.isEmpty)
            XCTAssertEqual(viewModel.questionText, blank)
            XCTAssertEqual(viewModel.state, .idle)
        }
    }

    @MainActor
    func testMonthlyBudgetReachedShowsErrorAndRefreshesFeed() async {
        let pausedCard = makeCoachCard(
            id: 5,
            type: .budgetPaused,
            title: coachBudgetPausedPhrase,
            body: "Monthly coach budget cap reached. coach paused: budget reached — resumes on the 1st."
        )
        let pausedFeed = makeCoachFeed([pausedCard, makeCoachCard(id: 1)], paused: true)
        let service = StubCoachService(
            feed: .success(pausedFeed),
            ask: .failure(CoachClientError.httpStatus(429, code: "monthly_budget_reached", detail: coachBudgetPausedPhrase))
        )
        let viewModel = CoachViewModel(service: service)
        viewModel.questionText = "One more?"

        await viewModel.submitQuestion(baseURL: defaultBase, token: testToken)

        XCTAssertEqual(service.calls, [
            .ask(askURL, "One more?", token: testToken),
            .feed(feedURL, token: testToken),
        ])
        XCTAssertNotNil(viewModel.askErrorMessage)
        let message = viewModel.askErrorMessage ?? ""
        XCTAssertTrue(message.lowercased().contains("budget"), message)
        XCTAssertEqual(viewModel.state, .loaded(pausedFeed))
        XCTAssertEqual(viewModel.feed?.cards.first?.cardType, .budgetPaused)
        XCTAssertEqual(viewModel.feed?.cards.first?.title, "coach paused: budget reached")
        XCTAssertTrue(viewModel.feed?.budget.paused ?? false)
        XCTAssertEqual(viewModel.questionText, "One more?", "failed ask keeps the input")
        XCTAssertFalse(viewModel.isSubmittingQuestion)
    }

    @MainActor
    func testOtherAskErrorsDoNotRefreshFeed() async {
        let errors: [Error] = [
            CoachClientError.httpStatus(429, code: "daily_limit_reached", detail: "limit"),
            CoachClientError.httpStatus(503, code: "missing_api_key", detail: "no key"),
            URLError(.timedOut),
        ]
        for error in errors {
            let service = StubCoachService(ask: .failure(error))
            let viewModel = CoachViewModel(service: service)
            viewModel.questionText = "Hi?"

            await viewModel.submitQuestion(baseURL: defaultBase, token: testToken)

            XCTAssertEqual(service.calls, [.ask(askURL, "Hi?", token: testToken)], "\(error)")
            XCTAssertNotNil(viewModel.askErrorMessage)
            XCTAssertEqual(viewModel.questionText, "Hi?")
            XCTAssertEqual(viewModel.state, .idle)
        }
    }

    @MainActor
    func testCancelledAskIsSilent() async {
        let service = StubCoachService(ask: .failure(CancellationError()))
        let viewModel = CoachViewModel(service: service)
        viewModel.questionText = "Hi?"
        await viewModel.submitQuestion(baseURL: defaultBase, token: testToken)
        XCTAssertNil(viewModel.askErrorMessage)
        XCTAssertFalse(viewModel.isSubmittingQuestion)
        XCTAssertEqual(viewModel.questionText, "Hi?")
    }

    @MainActor
    func testAskWithInvalidBaseURLDoesNotCallService() async {
        let service = StubCoachService()
        let viewModel = CoachViewModel(service: service)
        viewModel.questionText = "Hi?"
        await viewModel.submitQuestion(baseURL: "ftp://nope", token: testToken)
        XCTAssertTrue(service.calls.isEmpty)
        XCTAssertNotNil(viewModel.askErrorMessage)
    }
}

// MARK: - Requests & bearer auth

final class CoachRequestTests: XCTestCase {
    private let feedEndpoint = URL(string: "https://mac.tailnet.ts.net/feed")!
    private let askEndpoint = URL(string: "https://mac.tailnet.ts.net/coach/ask")!

    func testBearerHeaderAttachedWhenTokenPresent() throws {
        let feedRequest = URLSessionCoachClient.makeFeedRequest(url: feedEndpoint, token: "abc123")
        XCTAssertEqual(feedRequest.httpMethod, "GET")
        XCTAssertEqual(feedRequest.value(forHTTPHeaderField: "Authorization"), "Bearer abc123")
        XCTAssertEqual(feedRequest.value(forHTTPHeaderField: "Accept"), "application/json")
        XCTAssertNil(feedRequest.value(forHTTPHeaderField: "Content-Type"))
        XCTAssertNil(feedRequest.httpBody)
        XCTAssertEqual(feedRequest.timeoutInterval, 10)
        XCTAssertEqual(feedRequest.cachePolicy, .reloadIgnoringLocalCacheData)

        let askRequest = try URLSessionCoachClient.makeAskRequest(
            url: askEndpoint,
            question: "Should I run today?",
            token: "abc123"
        )
        XCTAssertEqual(askRequest.httpMethod, "POST")
        XCTAssertEqual(askRequest.value(forHTTPHeaderField: "Authorization"), "Bearer abc123")
        XCTAssertEqual(askRequest.value(forHTTPHeaderField: "Accept"), "application/json")
        XCTAssertEqual(askRequest.value(forHTTPHeaderField: "Content-Type"), "application/json")
        XCTAssertEqual(askRequest.timeoutInterval, 90)
        XCTAssertEqual(askRequest.cachePolicy, .reloadIgnoringLocalCacheData)
        let body = try XCTUnwrap(askRequest.httpBody)
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: body) as? [String: Any])
        XCTAssertEqual(object["question"] as? String, "Should I run today?")
    }

    func testBearerTokenIsTrimmed() throws {
        let feedRequest = URLSessionCoachClient.makeFeedRequest(url: feedEndpoint, token: "  abc123 \n")
        XCTAssertEqual(feedRequest.value(forHTTPHeaderField: "Authorization"), "Bearer abc123")

        let askRequest = try URLSessionCoachClient.makeAskRequest(
            url: askEndpoint,
            question: "Rest day?",
            token: "\t abc123 \n"
        )
        XCTAssertEqual(askRequest.value(forHTTPHeaderField: "Authorization"), "Bearer abc123")
    }

    func testNoAuthorizationHeaderForBlankToken() throws {
        for blank in ["", "   ", "\n\t "] {
            let feedRequest = URLSessionCoachClient.makeFeedRequest(url: feedEndpoint, token: blank)
            XCTAssertNil(feedRequest.value(forHTTPHeaderField: "Authorization"), blank.debugDescription)

            let askRequest = try URLSessionCoachClient.makeAskRequest(
                url: askEndpoint,
                question: "Rest day?",
                token: blank
            )
            XCTAssertNil(askRequest.value(forHTTPHeaderField: "Authorization"), blank.debugDescription)
        }
    }

    func testUnauthorizedErrorMessage() {
        let withDetail = CoachClientError.httpStatus(401, code: nil, detail: "Not authenticated")
        let withoutDetail = CoachClientError.httpStatus(401, code: nil, detail: nil)
        XCTAssertEqual(withDetail.errorDescription, TodayClientError.unauthorizedMessage)
        XCTAssertEqual(withoutDetail.errorDescription, TodayClientError.unauthorizedMessage)
        XCTAssertEqual(CoachViewModel.message(for: withDetail), TodayClientError.unauthorizedMessage)
    }
}

// MARK: - URL building

final class CoachEndpointTests: XCTestCase {
    private func feed(_ base: String) throws -> String {
        try CoachEndpoint.feedURL(baseURL: base).absoluteString
    }

    private func ask(_ base: String) throws -> String {
        try CoachEndpoint.askURL(baseURL: base).absoluteString
    }

    func testDefaultBaseURL() throws {
        XCTAssertEqual(try feed(TodayEndpoint.defaultBaseURL), "http://localhost:8000/feed")
        XCTAssertEqual(try ask(TodayEndpoint.defaultBaseURL), "http://localhost:8000/coach/ask")
    }

    func testTrailingSlashesAndWhitespaceAreNormalized() throws {
        XCTAssertEqual(try feed("http://192.168.1.42:8000///"), "http://192.168.1.42:8000/feed")
        XCTAssertEqual(try ask("  http://192.168.1.42:8000/  \n"), "http://192.168.1.42:8000/coach/ask")
    }

    func testSubpathIsPreserved() throws {
        XCTAssertEqual(try feed("https://host/api/"), "https://host/api/feed")
        XCTAssertEqual(try ask("https://host/api"), "https://host/api/coach/ask")
    }

    func testQueryAndFragmentAreDropped() throws {
        XCTAssertEqual(try feed("http://host:8000/api/?x=1"), "http://host:8000/api/feed")
        XCTAssertEqual(try ask("http://host:8000/?x=1&y=2#f"), "http://host:8000/coach/ask")
    }

    func testInvalidBaseURLsAreRejected() {
        for bad in ["", "   ", "ftp://host:8000", "file:///tmp", "ws://host", "localhost:8000", "http://", "https:///", "not a url"] {
            XCTAssertThrowsError(try CoachEndpoint.feedURL(baseURL: bad), bad.debugDescription) { error in
                XCTAssertEqual(error as? CoachClientError, .invalidBaseURL(bad))
            }
            XCTAssertThrowsError(try CoachEndpoint.askURL(baseURL: bad), bad.debugDescription) { error in
                XCTAssertEqual(error as? CoachClientError, .invalidBaseURL(bad))
            }
        }
    }
}
