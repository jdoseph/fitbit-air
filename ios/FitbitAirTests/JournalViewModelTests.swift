import Foundation
import XCTest
@testable import FitbitAir

// MARK: - Test double (no URLSession, no network)

/// Records every request; answers immediately via responders, or suspends calls of the
/// kinds listed in `suspendedKinds` until the test resumes them.
private final class MockJournalFetcher: JournalFetching, @unchecked Sendable {
    enum Kind: Hashable {
        case day
        case save
        case impact
    }

    struct Call {
        let kind: Kind
        let url: URL
        let token: String
        let update: JournalDayUpdateRequest?
    }

    private let lock = NSLock()
    private var storedCalls: [Call] = []
    private var storedSuspended: Set<Kind> = []
    private var storedDayResponder: (URL) -> Result<JournalDayResponse, Error>
    private var storedSaveResponder: (JournalDayUpdateRequest) -> Result<JournalDayResponse, Error>
    private var storedImpactResult: Result<JournalImpactResponse, Error>
    private var pendingDay: [CheckedContinuation<JournalDayResponse, Error>] = []
    private var pendingSave: [CheckedContinuation<JournalDayResponse, Error>] = []
    private var pendingImpact: [CheckedContinuation<JournalImpactResponse, Error>] = []
    private var waiters: [(kind: Kind, count: Int, continuation: CheckedContinuation<Void, Never>)] = []

    init(
        day: @escaping (URL) -> Result<JournalDayResponse, Error> = { .success(makeDay(date: dateQuery($0) ?? today)) },
        save: @escaping (JournalDayUpdateRequest) -> Result<JournalDayResponse, Error> = { .success(applying($0)) },
        impact: Result<JournalImpactResponse, Error> = .success(makeImpact())
    ) {
        storedDayResponder = day
        storedSaveResponder = save
        storedImpactResult = impact
    }

    var suspendedKinds: Set<Kind> {
        get { locked { storedSuspended } }
        set { locked { storedSuspended = newValue } }
    }

    var dayResponder: (URL) -> Result<JournalDayResponse, Error> {
        get { locked { storedDayResponder } }
        set { locked { storedDayResponder = newValue } }
    }

    var saveResponder: (JournalDayUpdateRequest) -> Result<JournalDayResponse, Error> {
        get { locked { storedSaveResponder } }
        set { locked { storedSaveResponder = newValue } }
    }

    var impactResult: Result<JournalImpactResponse, Error> {
        get { locked { storedImpactResult } }
        set { locked { storedImpactResult = newValue } }
    }

    var calls: [Call] { locked { storedCalls } }

    func requests(_ kind: Kind) -> [Call] {
        calls.filter { $0.kind == kind }
    }

    // MARK: JournalFetching

    func fetchDay(from url: URL, token: String) async throws -> JournalDayResponse {
        let (suspend, immediate) = locked { () -> (Bool, Result<JournalDayResponse, Error>?) in
            let suspend = storedSuspended.contains(.day)
            return (suspend, suspend ? nil : storedDayResponder(url))
        }
        if !suspend, let immediate {
            record(Call(kind: .day, url: url, token: token, update: nil))
            return try immediate.get()
        }
        return try await withCheckedThrowingContinuation { continuation in
            locked { pendingDay.append(continuation) }
            record(Call(kind: .day, url: url, token: token, update: nil))
        }
    }

    func saveDay(_ update: JournalDayUpdateRequest, to url: URL, token: String) async throws -> JournalDayResponse {
        let (suspend, immediate) = locked { () -> (Bool, Result<JournalDayResponse, Error>?) in
            let suspend = storedSuspended.contains(.save)
            return (suspend, suspend ? nil : storedSaveResponder(update))
        }
        if !suspend, let immediate {
            record(Call(kind: .save, url: url, token: token, update: update))
            return try immediate.get()
        }
        return try await withCheckedThrowingContinuation { continuation in
            locked { pendingSave.append(continuation) }
            record(Call(kind: .save, url: url, token: token, update: update))
        }
    }

    func fetchImpact(from url: URL, token: String) async throws -> JournalImpactResponse {
        let (suspend, immediate) = locked { () -> (Bool, Result<JournalImpactResponse, Error>) in
            (storedSuspended.contains(.impact), storedImpactResult)
        }
        if !suspend {
            record(Call(kind: .impact, url: url, token: token, update: nil))
            return try immediate.get()
        }
        return try await withCheckedThrowingContinuation { continuation in
            locked { pendingImpact.append(continuation) }
            record(Call(kind: .impact, url: url, token: token, update: nil))
        }
    }

    // MARK: Control

    /// Suspends until at least `count` calls of `kind` have been made.
    func waitForCalls(_ kind: Kind, _ count: Int) async {
        await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
            lock.lock()
            if storedCalls.filter({ $0.kind == kind }).count >= count {
                lock.unlock()
                continuation.resume()
                return
            }
            waiters.append((kind: kind, count: count, continuation: continuation))
            lock.unlock()
        }
    }

    /// Resumes the suspended day fetch at `index` (0 = oldest still pending).
    func resumeDay(at index: Int = 0, with result: Result<JournalDayResponse, Error>) {
        let continuation: CheckedContinuation<JournalDayResponse, Error>? = locked {
            pendingDay.indices.contains(index) ? pendingDay.remove(at: index) : nil
        }
        continuation?.resume(with: result)
    }

    func resumeSave(with result: Result<JournalDayResponse, Error>) {
        let continuation: CheckedContinuation<JournalDayResponse, Error>? = locked {
            pendingSave.isEmpty ? nil : pendingSave.removeFirst()
        }
        continuation?.resume(with: result)
    }

    func resumeImpact(with result: Result<JournalImpactResponse, Error>) {
        let continuation: CheckedContinuation<JournalImpactResponse, Error>? = locked {
            pendingImpact.isEmpty ? nil : pendingImpact.removeFirst()
        }
        continuation?.resume(with: result)
    }

    private func record(_ call: Call) {
        lock.lock()
        storedCalls.append(call)
        let counts = Dictionary(grouping: storedCalls, by: \.kind).mapValues(\.count)
        let ready = waiters.filter { (counts[$0.kind] ?? 0) >= $0.count }
        waiters.removeAll { (counts[$0.kind] ?? 0) >= $0.count }
        lock.unlock()
        ready.forEach { $0.continuation.resume() }
    }

    private func locked<T>(_ body: () -> T) -> T {
        lock.lock()
        defer { lock.unlock() }
        return body()
    }
}

// MARK: - Builders

private let today = "2026-03-01"
private let base = TodayEndpoint.defaultBaseURL
private let habits: [(id: Int, slug: String, name: String)] = [
    (1, "alcohol", "Alcohol"),
    (3, "late_meal", "Late Meal"),
    (4, "screens_before_bed", "Screens Before Bed"),
]

private func makeDay(date: String, values: [String: Bool] = [:]) -> JournalDayResponse {
    JournalDayResponse(
        date: date,
        entries: habits.map { habit in
            let value = values[habit.slug]
            return JournalEntry(
                tagId: habit.id,
                tagSlug: habit.slug,
                displayName: habit.name,
                sortOrder: habit.id * 10,
                value: value,
                loggedAt: value == nil ? nil : "\(date)T15:30:00Z"
            )
        }
    )
}

/// Server-side echo of a partial upsert applied to an otherwise unlogged day.
private func applying(_ update: JournalDayUpdateRequest) -> JournalDayResponse {
    var values: [String: Bool] = [:]
    for entry in update.entries {
        values[entry.tagSlug] = entry.value
    }
    return makeDay(date: update.date ?? today, values: values)
}

private func dateQuery(_ url: URL) -> String? {
    URLComponents(url: url, resolvingAgainstBaseURL: false)?
        .queryItems?
        .first { $0.name == "date" }?
        .value
}

private func makeMetric(delta: Double?) -> MetricImpact {
    MetricImpact(
        status: delta == nil ? .insufficientData : .ok,
        delta: delta,
        yesMean: delta == nil ? nil : 50.0,
        noMean: delta.map { 50.0 - $0 },
        yesDays: delta == nil ? 4 : 12,
        noDays: delta == nil ? 6 : 18,
        detail: nil
    )
}

private func makeImpact(alcoholDelta: Double? = -32.3) -> JournalImpactResponse {
    JournalImpactResponse(
        minGroupDays: 5,
        window: "all",
        impacts: [
            TagImpact(
                tagId: 1,
                tagSlug: "alcohol",
                displayName: "Alcohol",
                sortOrder: 10,
                recovery: makeMetric(delta: alcoholDelta),
                sleep: makeMetric(delta: alcoholDelta)
            ),
        ]
    )
}

@MainActor
private func entryValue(_ viewModel: JournalViewModel, _ slug: String) -> Bool?? {
    viewModel.day?.entries.first { $0.tagSlug == slug }.map(\.value)
}

// MARK: - Tests

final class JournalViewModelTests: XCTestCase {
    @MainActor
    func testInitialLoadIdleToLoadingToLoadedForwardsToken() async {
        let fetcher = MockJournalFetcher()
        fetcher.suspendedKinds = [.day, .impact]
        let viewModel = JournalViewModel(fetcher: fetcher)
        XCTAssertEqual(viewModel.dayState, .idle)
        XCTAssertEqual(viewModel.impactState, .idle)

        let task = Task { await viewModel.loadInitial(baseURL: base, token: "secret") }
        await fetcher.waitForCalls(.day, 1)
        XCTAssertEqual(viewModel.dayState, .loading)
        XCTAssertEqual(fetcher.requests(.day).map(\.url.absoluteString), ["http://localhost:8000/journal"])

        let day = makeDay(date: today, values: ["late_meal": false])
        fetcher.resumeDay(with: .success(day))
        await fetcher.waitForCalls(.impact, 1)
        XCTAssertEqual(viewModel.dayState, .loaded(day))
        XCTAssertEqual(viewModel.impactState, .loading)
        XCTAssertEqual(fetcher.requests(.impact).map(\.url.absoluteString), ["http://localhost:8000/journal/impact"])

        let impact = makeImpact()
        fetcher.resumeImpact(with: .success(impact))
        await task.value
        XCTAssertEqual(viewModel.impactState, .loaded(impact))
        XCTAssertEqual(viewModel.todayDate, today)
        XCTAssertEqual(viewModel.selectedDate, today)
        XCTAssertTrue(viewModel.isShowingToday)
        XCTAssertFalse(viewModel.canStepForward)
        XCTAssertEqual(fetcher.calls.map(\.token), ["secret", "secret"])
    }

    @MainActor
    func testPagingBackAndForwardIsBlockedPastToday() async {
        let fetcher = MockJournalFetcher()
        let viewModel = JournalViewModel(fetcher: fetcher)
        await viewModel.loadInitial(baseURL: base)

        await viewModel.stepDay(by: 1, baseURL: base)
        XCTAssertEqual(fetcher.requests(.day).count, 1, "cannot page past today")
        XCTAssertEqual(viewModel.selectedDate, today)

        await viewModel.stepDay(by: -1, baseURL: base)
        XCTAssertEqual(fetcher.requests(.day).last?.url.absoluteString, "http://localhost:8000/journal?date=2026-02-28")
        XCTAssertEqual(viewModel.selectedDate, "2026-02-28")
        XCTAssertEqual(viewModel.day?.date, "2026-02-28")
        XCTAssertEqual(viewModel.todayDate, today)
        XCTAssertTrue(viewModel.canStepForward)
        XCTAssertFalse(viewModel.isShowingToday)

        await viewModel.stepDay(by: -1, baseURL: base)
        XCTAssertEqual(viewModel.selectedDate, "2026-02-27")

        await viewModel.stepDay(by: 1, baseURL: base)
        XCTAssertEqual(viewModel.selectedDate, "2026-02-28")

        await viewModel.jumpToToday(baseURL: base)
        XCTAssertEqual(fetcher.requests(.day).last?.url.absoluteString, "http://localhost:8000/journal?date=2026-03-01")
        XCTAssertEqual(viewModel.selectedDate, today)
        XCTAssertFalse(viewModel.canStepForward)
    }

    @MainActor
    func testOutOfOrderDayResponseNeverOverwritesNewerSelection() async {
        let fetcher = MockJournalFetcher()
        let viewModel = JournalViewModel(fetcher: fetcher)
        await viewModel.loadInitial(baseURL: base)
        fetcher.suspendedKinds = [.day]

        let first = Task { await viewModel.stepDay(by: -1, baseURL: base) }
        await fetcher.waitForCalls(.day, 2)
        XCTAssertEqual(viewModel.selectedDate, "2026-02-28")
        let second = Task { await viewModel.stepDay(by: -1, baseURL: base) }
        await fetcher.waitForCalls(.day, 3)
        XCTAssertEqual(fetcher.requests(.day).last?.url.absoluteString, "http://localhost:8000/journal?date=2026-02-27")

        // Newer request (index 1) answers first, then the stale one arrives.
        let newer = makeDay(date: "2026-02-27")
        fetcher.resumeDay(at: 1, with: .success(newer))
        await second.value
        fetcher.resumeDay(at: 0, with: .success(makeDay(date: "2026-02-28")))
        await first.value

        XCTAssertEqual(viewModel.dayState, .loaded(newer))
        XCTAssertEqual(viewModel.selectedDate, "2026-02-27")
    }

    @MainActor
    func testToggleNilTrueNilSendsPartialPutAndRefreshesImpact() async throws {
        let fetcher = MockJournalFetcher()
        let viewModel = JournalViewModel(fetcher: fetcher)
        await viewModel.loadInitial(baseURL: base, token: "secret")
        XCTAssertEqual(entryValue(viewModel, "alcohol"), .some(nil))

        fetcher.suspendedKinds = [.save]
        let setTask = Task { await viewModel.toggle(tagSlug: "alcohol", to: true, baseURL: base, token: "secret") }
        await fetcher.waitForCalls(.save, 1)
        // Optimistic update while the PUT is in flight.
        XCTAssertEqual(entryValue(viewModel, "alcohol"), .some(true))
        XCTAssertEqual(viewModel.savingTagSlugs, ["alcohol"])

        let put = try XCTUnwrap(fetcher.requests(.save).first)
        XCTAssertEqual(put.url.absoluteString, "http://localhost:8000/journal")
        XCTAssertEqual(put.token, "secret")
        XCTAssertEqual(
            put.update,
            JournalDayUpdateRequest(date: today, entries: [JournalEntryUpsertInput(tagSlug: "alcohol", value: true)])
        )

        let saved = makeDay(date: today, values: ["alcohol": true])
        fetcher.resumeSave(with: .success(saved))
        await setTask.value
        XCTAssertEqual(viewModel.dayState, .loaded(saved))
        XCTAssertTrue(viewModel.savingTagSlugs.isEmpty)
        XCTAssertNil(viewModel.saveError)
        XCTAssertEqual(fetcher.requests(.impact).count, 2, "impact refreshes after a save")

        // Tapping the active "Yes" again clears it (explicit null).
        fetcher.suspendedKinds = []
        await viewModel.toggle(tagSlug: "alcohol", to: true, baseURL: base, token: "secret")
        XCTAssertEqual(
            fetcher.requests(.save).last?.update,
            JournalDayUpdateRequest(date: today, entries: [JournalEntryUpsertInput(tagSlug: "alcohol", value: nil)])
        )
        XCTAssertEqual(entryValue(viewModel, "alcohol"), .some(nil))
        XCTAssertEqual(fetcher.requests(.impact).count, 3)
    }

    @MainActor
    func testToggleSwitchesYesToNo() async {
        let fetcher = MockJournalFetcher(day: { _ in .success(makeDay(date: today, values: ["late_meal": true])) })
        let viewModel = JournalViewModel(fetcher: fetcher)
        await viewModel.loadInitial(baseURL: base)

        await viewModel.toggle(tagSlug: "late_meal", to: false, baseURL: base)
        XCTAssertEqual(fetcher.requests(.save).last?.update?.entries, [JournalEntryUpsertInput(tagSlug: "late_meal", value: false)])
        XCTAssertEqual(entryValue(viewModel, "late_meal"), .some(false))
    }

    @MainActor
    func testToggleOnPastDaySendsSelectedDate() async {
        let fetcher = MockJournalFetcher()
        let viewModel = JournalViewModel(fetcher: fetcher)
        await viewModel.loadInitial(baseURL: base)
        await viewModel.stepDay(by: -1, baseURL: base)

        await viewModel.toggle(tagSlug: "screens_before_bed", to: true, baseURL: base)
        XCTAssertEqual(fetcher.requests(.save).last?.update?.date, "2026-02-28")
        XCTAssertEqual(viewModel.day?.date, "2026-02-28")
    }

    @MainActor
    func testFailedSaveRollsBackAndSetsSaveError() async {
        let original = makeDay(date: today, values: ["late_meal": false])
        let fetcher = MockJournalFetcher(
            day: { _ in .success(original) },
            save: { _ in .failure(TodayClientError.httpStatus(500)) }
        )
        let viewModel = JournalViewModel(fetcher: fetcher)
        await viewModel.loadInitial(baseURL: base)

        await viewModel.toggle(tagSlug: "late_meal", to: true, baseURL: base)
        XCTAssertEqual(viewModel.dayState, .loaded(original), "optimistic change reverted, still loaded")
        XCTAssertEqual(viewModel.saveError.map { $0.contains("500") }, true)
        XCTAssertTrue(viewModel.savingTagSlugs.isEmpty)
        XCTAssertEqual(fetcher.requests(.impact).count, 1, "no impact refresh after a failed save")

        viewModel.dismissSaveError()
        XCTAssertNil(viewModel.saveError)
    }

    @MainActor
    func testCancelledSaveDoesNotSetErrorOrClobberLoadedState() async {
        let fetcher = MockJournalFetcher(save: { _ in .failure(CancellationError()) })
        let viewModel = JournalViewModel(fetcher: fetcher)
        await viewModel.loadInitial(baseURL: base)

        await viewModel.toggle(tagSlug: "alcohol", to: false, baseURL: base)
        XCTAssertNil(viewModel.saveError)
        XCTAssertNotNil(viewModel.day)
        XCTAssertTrue(viewModel.savingTagSlugs.isEmpty)
    }

    @MainActor
    func testPullToRefreshKeepsLoadedDataVisible() async {
        let fetcher = MockJournalFetcher()
        let viewModel = JournalViewModel(fetcher: fetcher)
        await viewModel.loadInitial(baseURL: base)
        let first = viewModel.dayState
        let firstImpact = viewModel.impactState
        fetcher.suspendedKinds = [.day, .impact]

        let refresh = Task { await viewModel.refresh(baseURL: base) }
        await fetcher.waitForCalls(.day, 2)
        XCTAssertEqual(viewModel.dayState, first, "pull-to-refresh must not blank the list")
        XCTAssertEqual(fetcher.requests(.day).last?.url.absoluteString, "http://localhost:8000/journal?date=2026-03-01")

        let updated = makeDay(date: today, values: ["alcohol": true])
        fetcher.resumeDay(with: .success(updated))
        await fetcher.waitForCalls(.impact, 2)
        XCTAssertEqual(viewModel.impactState, firstImpact)
        fetcher.resumeImpact(with: .success(makeImpact(alcoholDelta: -30.0)))
        await refresh.value
        XCTAssertEqual(viewModel.dayState, .loaded(updated))
        XCTAssertEqual(viewModel.impact?.impacts.first?.recovery.delta, -30.0)
    }

    @MainActor
    func testCancellationDuringInitialLoadRestoresIdle() async {
        let fetcher = MockJournalFetcher()
        fetcher.suspendedKinds = [.day, .impact]
        let viewModel = JournalViewModel(fetcher: fetcher)

        let task = Task { await viewModel.loadInitial(baseURL: base) }
        await fetcher.waitForCalls(.day, 1)
        XCTAssertEqual(viewModel.dayState, .loading)
        fetcher.resumeDay(with: .failure(CancellationError()))
        await fetcher.waitForCalls(.impact, 1)
        XCTAssertEqual(viewModel.dayState, .idle)
        XCTAssertNil(viewModel.selectedDate)
        fetcher.resumeImpact(with: .failure(URLError(.cancelled)))
        await task.value
        XCTAssertEqual(viewModel.impactState, .idle)
        XCTAssertNil(viewModel.todayDate)
    }

    @MainActor
    func testURLErrorCancelledNeverClobbersLoadedState() async {
        let fetcher = MockJournalFetcher()
        let viewModel = JournalViewModel(fetcher: fetcher)
        await viewModel.loadInitial(baseURL: base)
        let loaded = viewModel.dayState
        let loadedImpact = viewModel.impactState

        fetcher.dayResponder = { _ in .failure(URLError(.cancelled)) }
        fetcher.impactResult = .failure(CancellationError())
        await viewModel.refresh(baseURL: base)
        XCTAssertEqual(viewModel.dayState, loaded)
        XCTAssertEqual(viewModel.impactState, loadedImpact)
    }

    @MainActor
    func testCancelledPagingRestoresPreviousDay() async {
        let fetcher = MockJournalFetcher()
        let viewModel = JournalViewModel(fetcher: fetcher)
        await viewModel.loadInitial(baseURL: base)
        let loaded = viewModel.dayState

        fetcher.dayResponder = { _ in .failure(CancellationError()) }
        await viewModel.stepDay(by: -1, baseURL: base)
        XCTAssertEqual(viewModel.dayState, loaded)
        XCTAssertEqual(viewModel.selectedDate, today)
    }

    @MainActor
    func testUnauthorizedShowsTokenMessage() async {
        let fetcher = MockJournalFetcher(
            day: { _ in .failure(TodayClientError.unauthorized) },
            impact: .failure(TodayClientError.httpStatus(401))
        )
        let viewModel = JournalViewModel(fetcher: fetcher)
        await viewModel.loadInitial(baseURL: base, token: "wrong")

        XCTAssertEqual(
            viewModel.dayState,
            .error(message: TodayClientError.unauthorizedMessage, attemptedURL: "http://localhost:8000/journal")
        )
        XCTAssertEqual(
            viewModel.impactState,
            .error(message: TodayClientError.unauthorizedMessage, attemptedURL: "http://localhost:8000/journal/impact")
        )
    }

    @MainActor
    func testSilentImpactRefreshFailureKeepsLastImpacts() async {
        let fetcher = MockJournalFetcher()
        let viewModel = JournalViewModel(fetcher: fetcher)
        await viewModel.loadInitial(baseURL: base)
        let impacts = viewModel.impactState

        fetcher.impactResult = .failure(TodayClientError.httpStatus(503))
        await viewModel.toggle(tagSlug: "alcohol", to: true, baseURL: base)
        XCTAssertEqual(viewModel.impactState, impacts)
        XCTAssertNil(viewModel.saveError)
    }

    @MainActor
    func testInvalidBaseURLIsRejectedWithoutNetwork() async {
        let fetcher = MockJournalFetcher()
        let viewModel = JournalViewModel(fetcher: fetcher)

        await viewModel.loadInitial(baseURL: "ftp://example.com")
        guard case .error(let message, let attemptedURL) = viewModel.dayState else {
            return XCTFail("expected error state, got \(viewModel.dayState)")
        }
        XCTAssertTrue(message.contains("Invalid backend URL"), message)
        XCTAssertEqual(attemptedURL, "ftp://example.com")
        guard case .error = viewModel.impactState else {
            return XCTFail("expected impact error state, got \(viewModel.impactState)")
        }
        XCTAssertTrue(fetcher.calls.isEmpty)

        await viewModel.loadInitial(baseURL: "   ")
        XCTAssertTrue(fetcher.calls.isEmpty)
    }

    @MainActor
    func testToggleWithoutLoadedDayIsNoOp() async {
        let fetcher = MockJournalFetcher()
        let viewModel = JournalViewModel(fetcher: fetcher)
        await viewModel.toggle(tagSlug: "alcohol", to: true, baseURL: base)
        XCTAssertTrue(fetcher.calls.isEmpty)
        XCTAssertEqual(viewModel.dayState, .idle)
    }

    // MARK: - Endpoint URLs

    func testJournalEndpointURLs() throws {
        let lan = "http://192.168.1.42:8000/"
        XCTAssertEqual(try JournalEndpoint.tagsURL(baseURL: lan).absoluteString, "http://192.168.1.42:8000/journal/tags")
        XCTAssertEqual(try JournalEndpoint.impactURL(baseURL: lan).absoluteString, "http://192.168.1.42:8000/journal/impact")
        XCTAssertEqual(try JournalEndpoint.journalURL(baseURL: lan).absoluteString, "http://192.168.1.42:8000/journal")
        XCTAssertEqual(try JournalEndpoint.journalURL(baseURL: lan, date: nil).absoluteString, "http://192.168.1.42:8000/journal")
        XCTAssertEqual(try JournalEndpoint.journalURL(baseURL: lan, date: "").absoluteString, "http://192.168.1.42:8000/journal")
        XCTAssertEqual(try JournalEndpoint.journalURL(baseURL: lan, date: "  ").absoluteString, "http://192.168.1.42:8000/journal")
        XCTAssertEqual(
            try JournalEndpoint.journalURL(baseURL: lan, date: "2026-02-28").absoluteString,
            "http://192.168.1.42:8000/journal?date=2026-02-28"
        )
        // Sub-path preserved, stale query/fragment dropped, trailing slashes collapsed.
        XCTAssertEqual(
            try JournalEndpoint.journalURL(baseURL: " https://mac.tailnet.ts.net/api//?x=1#frag ", date: " 2026-02-28 ").absoluteString,
            "https://mac.tailnet.ts.net/api/journal?date=2026-02-28"
        )
        XCTAssertThrowsError(try JournalEndpoint.journalURL(baseURL: "ftp://example.com"))
        XCTAssertThrowsError(try JournalEndpoint.impactURL(baseURL: ""))
        XCTAssertThrowsError(try JournalEndpoint.tagsURL(baseURL: "not a url"))
    }

    func testRequestBuilderAttachesBearerToken() throws {
        let url = try JournalEndpoint.journalURL(baseURL: base)
        let body = try JSONEncoder().encode(
            JournalDayUpdateRequest(date: today, entries: [JournalEntryUpsertInput(tagSlug: "alcohol", value: nil)])
        )
        let request = URLSessionTodayClient.makeRequest(url: url, method: "PUT", token: " secret ", body: body)
        XCTAssertEqual(request.httpMethod, "PUT")
        XCTAssertEqual(request.value(forHTTPHeaderField: "Authorization"), "Bearer secret")
        XCTAssertEqual(request.value(forHTTPHeaderField: "Content-Type"), "application/json")
    }
}
