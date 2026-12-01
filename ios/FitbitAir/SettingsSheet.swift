import SwiftUI

/// Compact modal sheet editing the persisted backend base URL.
struct SettingsSheet: View {
    @Binding var backendBaseURL: String
    let onSave: (String) -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var draft: String

    init(backendBaseURL: Binding<String>, onSave: @escaping (String) -> Void) {
        _backendBaseURL = backendBaseURL
        self.onSave = onSave
        _draft = State(initialValue: backendBaseURL.wrappedValue)
    }

    private var resolvedURL: URL? {
        try? TodayEndpoint.makeURL(baseURL: draft)
    }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("http://192.168.1.42:8000", text: $draft)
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
                        Text("Enter an http:// or https:// address, e.g. your computer's LAN IP with port 8000.")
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
                    Button("Save & Refresh", action: save)
                        .disabled(resolvedURL == nil)
                }
            }
        }
        .presentationDetents([.medium, .large])
    }

    private func save() {
        guard resolvedURL != nil else { return }
        let value = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        backendBaseURL = value
        dismiss()
        onSave(value)
    }
}
