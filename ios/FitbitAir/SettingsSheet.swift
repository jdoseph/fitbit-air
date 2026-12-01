import SwiftUI

/// Compact modal sheet editing the persisted backend base URL, API token and profile calibration.
struct SettingsSheet: View {
    @Binding var backendBaseURL: String
    @Binding var apiToken: String
    let profileClient: any ProfileFetching
    let onSave: (String, String) -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var draft: String
    @State private var tokenDraft: String

    // Profile calibration
    @State private var maxHR = ""
    @State private var restingHR = ""
    @State private var sleepNeed = ""
    @State private var loadedProfile: UserProfilePayload?
    @State private var isLoadingProfile = false
    @State private var profileLoadError: String?
    @State private var isSaving = false
    @State private var saveError: String?

    init(
        backendBaseURL: Binding<String>,
        apiToken: Binding<String>,
        profileClient: any ProfileFetching = URLSessionTodayClient(),
        onSave: @escaping (String, String) -> Void
    ) {
        _backendBaseURL = backendBaseURL
        _apiToken = apiToken
        self.profileClient = profileClient
        self.onSave = onSave
        _draft = State(initialValue: backendBaseURL.wrappedValue)
        _tokenDraft = State(initialValue: apiToken.wrappedValue)
    }

    private var resolvedURL: URL? {
        try? TodayEndpoint.makeURL(baseURL: draft)
    }

    private var trimmedToken: String {
        tokenDraft.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private var profileFieldsTouched: Bool {
        [maxHR, restingHR, sleepNeed].contains { !$0.trimmingCharacters(in: .whitespaces).isEmpty }
    }

    /// `PUT /profile` only once the profile loaded or the user typed into it, so first-time
    /// URL/token setup never fails on an empty calibration form.
    private var shouldSubmitProfile: Bool {
        loadedProfile != nil || profileFieldsTouched
    }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("https://my-mac.tailnet-name.ts.net", text: $draft)
                        .keyboardType(.URL)
                        .textContentType(.URL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .submitLabel(.done)
                        .onSubmit(save)
                } header: {
                    Text("Backend URL")
                } footer: {
                    if let url = resolvedURL {
                        Text("Requests \(url.absoluteString)")
                    } else {
                        Text("Enter an http:// or https:// address, e.g. your Mac's Tailscale https://<mac>.<tailnet>.ts.net URL.")
                            .foregroundStyle(.red)
                    }
                }

                Section {
                    SecureField("Paste token", text: $tokenDraft)
                        .textContentType(.password)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                } header: {
                    Text("API Token")
                } footer: {
                    Text("On the Mac: grep FITBIT_AIR_API_TOKEN ~/.config/fitbit-air/env")
                }

                Section {
                    LabeledContent("Max HR") {
                        TextField("190", text: $maxHR)
                            .keyboardType(.numberPad)
                            .multilineTextAlignment(.trailing)
                    }
                    LabeledContent("Default Resting HR") {
                        TextField("55", text: $restingHR)
                            .keyboardType(.decimalPad)
                            .multilineTextAlignment(.trailing)
                    }
                    LabeledContent("Default Sleep Need (min)") {
                        TextField("480", text: $sleepNeed)
                            .keyboardType(.numberPad)
                            .multilineTextAlignment(.trailing)
                    }
                } header: {
                    HStack {
                        Text("Profile Calibration")
                        if isLoadingProfile {
                            Spacer()
                            ProgressView()
                        }
                    }
                } footer: {
                    if let profileLoadError {
                        VStack(alignment: .leading, spacing: 4) {
                            Text("Couldn't load profile: \(profileLoadError)")
                            Button("Retry") { Task { await loadProfile() } }
                        }
                    } else if loadedProfile == nil && !isLoadingProfile {
                        Text("Loads from the server once the URL and token are set.")
                    }
                }

                if let saveError {
                    Section {
                        Text(saveError)
                            .foregroundStyle(.red)
                    }
                }

                Section {
                    Button("Reset to \(TodayEndpoint.defaultBaseURL)") {
                        draft = TodayEndpoint.defaultBaseURL
                    }
                }
            }
            .navigationTitle("Settings")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    if isSaving {
                        ProgressView()
                    } else {
                        Button("Save & Refresh", action: save)
                            .disabled(resolvedURL == nil)
                    }
                }
            }
            .task {
                await loadProfile()
            }
        }
        .presentationDetents([.medium, .large])
    }

    /// Fetches `GET /profile` when URL + token look valid; failures stay inline so the
    /// URL and token remain editable offline.
    @MainActor
    private func loadProfile() async {
        guard !trimmedToken.isEmpty,
              let url = try? TodayEndpoint.makeURL(baseURL: draft, path: "/profile")
        else { return }
        isLoadingProfile = true
        profileLoadError = nil
        defer { isLoadingProfile = false }
        do {
            let profile = try await profileClient.fetchProfile(from: url, token: trimmedToken)
            let fields = ProfileValidation.fieldStrings(for: profile)
            maxHR = fields.maxHR
            restingHR = fields.restingHR
            sleepNeed = fields.sleepNeed
            loadedProfile = profile
        } catch {
            if !TodayViewModel.isCancellation(error) {
                profileLoadError = TodayViewModel.message(for: error)
            }
        }
    }

    private func save() {
        guard resolvedURL != nil, !isSaving else { return }
        Task { await performSave() }
    }

    @MainActor
    private func performSave() async {
        saveError = nil
        let urlValue = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        let tokenValue = trimmedToken

        var payload: UserProfilePayload?
        if shouldSubmitProfile {
            switch ProfileValidation.validate(
                maxHR: maxHR, restingHR: restingHR, sleepNeed: sleepNeed, name: loadedProfile?.name
            ) {
            case .success(let valid):
                payload = valid
            case .failure(let error):
                saveError = error.localizedDescription
                return
            }
        }

        backendBaseURL = urlValue
        apiToken = tokenValue

        if let payload {
            isSaving = true
            defer { isSaving = false }
            do {
                let url = try TodayEndpoint.makeURL(baseURL: urlValue, path: "/profile")
                loadedProfile = try await profileClient.updateProfile(payload, to: url, token: tokenValue)
            } catch {
                saveError = "Saved URL and token, but updating the profile failed: " + TodayViewModel.message(for: error)
                return
            }
        }

        dismiss()
        onSave(urlValue, tokenValue)
    }
}
