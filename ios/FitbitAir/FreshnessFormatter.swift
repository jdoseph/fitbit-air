import Foundation

/// What the dashboard shows about data freshness.
struct FreshnessPresentation: Equatable, Sendable {
    /// `"Last synced 5 min ago"` or `"Not synced yet"`.
    let lastSyncedText: String
    /// `"Checked just now"` etc., when this device has fetched successfully.
    let lastFetchedText: String?
    let isStale: Bool
    /// Banner text when `isStale`.
    let staleMessage: String?
}

/// Pure, deterministic (locale-independent) "Last synced …" and stale-banner logic.
enum FreshnessFormatter {
    static let notSyncedText = "Not synced yet"
    static let defaultStaleMessage = "Data may be out of date."

    /// `"just now"`, `"N min ago"`, `"N hr ago"`, `"1 day ago"`, `"N days ago"`.
    /// Future timestamps (clock skew) read as `"just now"`.
    static func relative(_ date: Date, now: Date) -> String {
        let seconds = Int(now.timeIntervalSince(date))
        if seconds < 60 {
            return "just now"
        }
        let minutes = seconds / 60
        if minutes < 60 {
            return "\(minutes) min ago"
        }
        let hours = minutes / 60
        if hours < 24 {
            return "\(hours) hr ago"
        }
        let days = hours / 24
        return days == 1 ? "1 day ago" : "\(days) days ago"
    }

    static func presentation(freshness: FreshnessInfo?, lastFetchedAt: Date?, now: Date) -> FreshnessPresentation {
        let lastSyncedText: String
        if let synced = freshness?.lastSyncedDate {
            lastSyncedText = "Last synced " + relative(synced, now: now)
        } else {
            lastSyncedText = notSyncedText
        }

        let isStale = freshness?.isStale ?? false
        var staleMessage: String?
        if isStale {
            let reason = freshness?.staleReason?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            staleMessage = reason.isEmpty ? defaultStaleMessage : reason
        }

        return FreshnessPresentation(
            lastSyncedText: lastSyncedText,
            lastFetchedText: lastFetchedAt.map { "Checked " + relative($0, now: now) },
            isStale: isStale,
            staleMessage: staleMessage
        )
    }
}
