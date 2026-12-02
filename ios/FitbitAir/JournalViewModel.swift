import Foundation
import Combine

/// Generic idle -> loading -> loaded / error state for one Journal request.
enum LoadState<Value: Equatable & Sendable>: Equatable {
    case idle
    case loading
    case loaded(Value)
    case error(message: String, attemptedURL: String)

    var value: Value? {
        if case .loaded(let value) = self { return value }
        return nil
    }
}

/// Pure `YYYY-MM-DD` day arithmetic on a fixed Gregorian calendar in UTC, so paging is
/// immune to the device time zone and DST transitions.
enum JournalDateStepper {
    private static var calendar: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(secondsFromGMT: 0) ?? .gmt
        return calendar
    }

    /// Returns `isoDate` shifted by `delta` days, or `nil` if `isoDate` is not a valid `YYYY-MM-DD` date.
    static func shift(_ isoDate: String, byDays delta: Int) -> String? {
        guard let date = parse(isoDate),
              let shifted = calendar.date(byAdding: .day, value: delta, to: date)
        else {
            return nil
        }
        return format(shifted)
    }

    static func parse(_ isoDate: String) -> Date? {
        let parts = isoDate.split(separator: "-", omittingEmptySubsequences: false)
        guard parts.count == 3,
              parts[0].count == 4, parts[1].count == 2, parts[2].count == 2,
              parts.allSatisfy({ $0.allSatisfy(\.isASCII) && $0.allSatisfy(\.isNumber) }),
              let year = Int(parts[0]), let month = Int(parts[1]), let day = Int(parts[2])
        else {
            return nil
        }
        let components = DateComponents(year: year, month: month, day: day)
        guard let date = calendar.date(from: components) else { return nil }
        // Reject non-existent days (e.g. 2026-02-30) that Calendar would roll over.
        let check = calendar.dateComponents([.year, .month, .day], from: date)
        guard check.year == year, check.month == month, check.day == day else { return nil }
        return date
    }

    static func format(_ date: Date) -> String {
        let c = calendar.dateComponents([.year, .month, .day], from: date)
        return String(format: "%04d-%02d-%02d", c.year ?? 0, c.month ?? 0, c.day ?? 0)
    }
}

/// Non-causal copy for impact results (association only, never causation).
enum JournalImpactFormatter {
    static let defaultMinDays = 5
    static let headerNote = "Compares days you logged Yes vs. No (at least 5 each). Shows association, not proof of causation."

    /// `"+18.4"`, `"-32.3"`, or `"0.0"`.
    static func signedDelta(_ value: Double) -> String {
        value == 0 ? "0.0" : String(format: "%+.1f", value)
    }

    static func oneDecimal(_ value: Double) -> String {
        String(format: "%.1f", value)
    }

    /// e.g. `"Associated with -32.3 pts on days you logged Alcohol"`; `nil` when not reported.
    static func caption(for metric: MetricImpact, tagName: String) -> String? {
        guard metric.status == .ok, let delta = metric.delta else { return nil }
        return "Associated with \(signedDelta(delta)) pts on days you logged \(tagName)"
    }

    /// e.g. `"-32.3 pts (42.9 vs 75.2 · 12y / 18n)"`, or `"Not enough data (4/5 yes, 6/5 no)"`.
    static func summary(for metric: MetricImpact, minDays: Int = defaultMinDays) -> String {
        guard metric.status == .ok, let delta = metric.delta else {
            return notEnoughData(metric, minDays: minDays)
        }
        var text = "\(signedDelta(delta)) pts"
        if let yes = metric.yesMean, let no = metric.noMean {
            text += " (\(oneDecimal(yes)) vs \(oneDecimal(no)) · \(metric.yesDays)y / \(metric.noDays)n)"
        }
        return text
    }

    static func notEnoughData(_ metric: MetricImpact, minDays: Int = defaultMinDays) -> String {
        "Not enough data (\(metric.yesDays)/\(minDays) yes, \(metric.noDays)/\(minDays) no)"
    }

    /// e.g. `"4/5 yes · 6/5 no"`.
    static func progress(_ metric: MetricImpact, minDays: Int = defaultMinDays) -> String {
        "\(metric.yesDays)/\(minDays) yes · \(metric.noDays)/\(minDays) no"
    }
}

/// Drives the Journal tab: daily check-in (with past-day paging) and the Impact list.
@MainActor
final class JournalViewModel: ObservableObject {
    @Published private(set) var dayState: LoadState<JournalDayResponse> = .idle
    @Published private(set) var impactState: LoadState<JournalImpactResponse> = .idle
    /// Server "today" (America/Chicago), captured from an unparameterized `GET /journal`.
    @Published private(set) var todayDate: String?
    @Published private(set) var selectedDate: String?
    @Published private(set) var savingTagSlugs: Set<String> = []
    @Published private(set) var saveError: String?

    private let fetcher: any JournalFetching
    /// Monotonic ID so an out-of-order response from an earlier tap never wins.
    private var dayRequestID = 0
    private var impactRequestID = 0

    init(fetcher: any JournalFetching) {
        self.fetcher = fetcher
    }

    convenience init() {
        self.init(fetcher: URLSessionJournalClient())
    }

    var day: JournalDayResponse? { dayState.value }
    var impact: JournalImpactResponse? { impactState.value }

    var canStepForward: Bool {
        guard let selectedDate, let todayDate else { return false }
        return selectedDate < todayDate
    }

    var isShowingToday: Bool {
        selectedDate != nil && selectedDate == todayDate
    }

    // MARK: - Loading

    /// Fetches today's check-in (`GET /journal`, no `?date=`) and impacts.
    func loadInitial(baseURL: String, token: String = "") async {
        await loadDay(date: nil, baseURL: baseURL, token: token)
        await loadImpact(baseURL: baseURL, token: token, silently: false)
    }

    /// Pull-to-refresh: reloads the selected day and impacts, keeping loaded data visible.
    func refresh(baseURL: String, token: String = "") async {
        await loadDay(date: selectedDate, baseURL: baseURL, token: token)
        await loadImpact(baseURL: baseURL, token: token, silently: false)
    }

    func refreshImpact(baseURL: String, token: String = "") async {
        await loadImpact(baseURL: baseURL, token: token, silently: false)
    }

    /// Pages the check-in by `delta` days; never past `todayDate`.
    func stepDay(by delta: Int, baseURL: String, token: String = "") async {
        guard let current = selectedDate,
              let target = JournalDateStepper.shift(current, byDays: delta)
        else {
            return
        }
        if let todayDate, target > todayDate {
            return
        }
        await loadDay(date: target, baseURL: baseURL, token: token)
    }

    func jumpToToday(baseURL: String, token: String = "") async {
        await loadDay(date: todayDate, baseURL: baseURL, token: token)
    }

    private func loadDay(date: String?, baseURL: String, token: String) async {
        let url: URL
        do {
            url = try JournalEndpoint.journalURL(baseURL: baseURL, date: date)
        } catch {
            dayState = .error(message: TodayViewModel.message(for: error), attemptedURL: baseURL)
            return
        }

        dayRequestID += 1
        let requestID = dayRequestID
        let previousState = dayState
        let previousSelected = selectedDate

        if let date {
            selectedDate = date
        }
        // Keep the loaded day visible on a same-day refresh; show loading when paging.
        let isSameDayRefresh = dayState.value.map { date == nil || $0.date == date } ?? false
        if !isSameDayRefresh {
            dayState = .loading
        }

        do {
            let response = try await fetcher.fetchDay(from: url, token: token)
            guard requestID == dayRequestID else { return }
            dayState = .loaded(response)
            selectedDate = response.date
            if date == nil {
                todayDate = response.date
            }
        } catch {
            guard requestID == dayRequestID else { return }
            if TodayViewModel.isCancellation(error) {
                if case .loading = dayState {
                    dayState = previousState
                    selectedDate = previousSelected
                }
                return
            }
            dayState = .error(message: TodayViewModel.message(for: error), attemptedURL: url.absoluteString)
        }
    }

    private func loadImpact(baseURL: String, token: String, silently: Bool) async {
        let url: URL
        do {
            url = try JournalEndpoint.impactURL(baseURL: baseURL)
        } catch {
            if !silently {
                impactState = .error(message: TodayViewModel.message(for: error), attemptedURL: baseURL)
            }
            return
        }

        impactRequestID += 1
        let requestID = impactRequestID
        let previousState = impactState
        if impactState.value == nil && !silently {
            impactState = .loading
        }

        do {
            let response = try await fetcher.fetchImpact(from: url, token: token)
            guard requestID == impactRequestID else { return }
            impactState = .loaded(response)
        } catch {
            guard requestID == impactRequestID else { return }
            if TodayViewModel.isCancellation(error) {
                if case .loading = impactState {
                    impactState = previousState
                }
                return
            }
            // A failed background refresh after a save keeps the last good impacts.
            if silently, impactState.value != nil {
                return
            }
            impactState = .error(message: TodayViewModel.message(for: error), attemptedURL: url.absoluteString)
        }
    }

    // MARK: - Check-in

    /// Tapping the active answer clears it (`nil`, "Not logged"); otherwise sets `tappedValue`.
    /// Optimistic: the entry flips locally, then a single-entry partial `PUT /journal` runs.
    func toggle(tagSlug: String, to tappedValue: Bool, baseURL: String, token: String = "") async {
        guard var day = dayState.value,
              let index = day.entries.firstIndex(where: { $0.tagSlug == tagSlug }),
              !savingTagSlugs.contains(tagSlug)
        else {
            return
        }

        let url: URL
        do {
            url = try JournalEndpoint.journalURL(baseURL: baseURL)
        } catch {
            saveError = TodayViewModel.message(for: error)
            return
        }

        let original = day.entries[index]
        let newValue: Bool? = original.value == tappedValue ? nil : tappedValue
        day.entries[index].value = newValue
        if newValue == nil {
            day.entries[index].loggedAt = nil
        }
        dayState = .loaded(day)
        saveError = nil
        savingTagSlugs.insert(tagSlug)
        defer { savingTagSlugs.remove(tagSlug) }

        let request = JournalDayUpdateRequest(
            date: day.date,
            entries: [JournalEntryUpsertInput(tagSlug: tagSlug, value: newValue)]
        )
        do {
            let response = try await fetcher.saveDay(request, to: url, token: token)
            applySaved(response, savedSlug: tagSlug)
            await loadImpact(baseURL: baseURL, token: token, silently: true)
        } catch {
            if TodayViewModel.isCancellation(error) {
                return
            }
            revert(original, onDate: day.date)
            saveError = TodayViewModel.message(for: error)
        }
    }

    func dismissSaveError() {
        saveError = nil
    }

    /// Replaces the shown day with the server response, keeping other in-flight optimistic edits.
    private func applySaved(_ response: JournalDayResponse, savedSlug: String) {
        guard let current = dayState.value, current.date == response.date else { return }
        var merged = response
        for i in merged.entries.indices {
            let slug = merged.entries[i].tagSlug
            guard slug != savedSlug, savingTagSlugs.contains(slug),
                  let local = current.entries.first(where: { $0.tagSlug == slug })
            else {
                continue
            }
            merged.entries[i] = local
        }
        dayState = .loaded(merged)
    }

    private func revert(_ original: JournalEntry, onDate date: String) {
        guard var current = dayState.value, current.date == date,
              let index = current.entries.firstIndex(where: { $0.tagSlug == original.tagSlug })
        else {
            return
        }
        current.entries[index] = original
        dayState = .loaded(current)
    }
}
