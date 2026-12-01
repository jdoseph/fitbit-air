import Foundation

/// Validation failures for the Settings "Profile Calibration" fields.
enum ProfileValidationError: Error, Equatable, LocalizedError {
    case invalidMaxHR
    case invalidRestingHR
    case restingHRNotBelowMaxHR
    case invalidSleepNeed

    var errorDescription: String? {
        switch self {
        case .invalidMaxHR:
            return "Max HR must be a whole number greater than 0."
        case .invalidRestingHR:
            return "Resting HR must be a number greater than 0."
        case .restingHRNotBelowMaxHR:
            return "Resting HR must be lower than Max HR."
        case .invalidSleepNeed:
            return "Sleep need must be a whole number of minutes greater than 0."
        }
    }
}

/// Pure parser/validator mirroring the backend `PUT /profile` rules.
enum ProfileValidation {
    /// Positive integer, e.g. `"190"`; rejects decimals, signs <= 0 and non-numeric input.
    static func parsePositiveInt(_ raw: String) -> Int? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let value = Int(trimmed), value > 0 else { return nil }
        return value
    }

    /// Positive finite number, e.g. `"55"` or `"52.5"`.
    static func parsePositiveDouble(_ raw: String) -> Double? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let value = Double(trimmed), value.isFinite, value > 0 else { return nil }
        return value
    }

    static func validate(
        maxHR: String,
        restingHR: String,
        sleepNeed: String,
        name: String? = nil
    ) -> Result<UserProfilePayload, ProfileValidationError> {
        guard let maxBpm = parsePositiveInt(maxHR) else { return .failure(.invalidMaxHR) }
        guard let rest = parsePositiveDouble(restingHR) else { return .failure(.invalidRestingHR) }
        guard rest < Double(maxBpm) else { return .failure(.restingHRNotBelowMaxHR) }
        guard let sleep = parsePositiveInt(sleepNeed) else { return .failure(.invalidSleepNeed) }
        return .success(
            UserProfilePayload(name: name, maxHrBpm: maxBpm, defaultRhrBpm: rest, defaultSleepNeedMin: sleep)
        )
    }

    /// Text-field strings for a loaded profile (`55.0` -> `"55"`, `52.5` -> `"52.5"`).
    static func fieldStrings(for profile: UserProfilePayload) -> (maxHR: String, restingHR: String, sleepNeed: String) {
        let rest = profile.defaultRhrBpm
        let restText = rest.rounded() == rest && abs(rest) < 1e15 ? String(Int(rest)) : String(rest)
        return (String(profile.maxHrBpm), restText, String(profile.defaultSleepNeedMin))
    }
}
