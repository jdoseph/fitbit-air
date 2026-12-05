import SwiftUI

@main
struct FitbitAirApp: App {
    /// When the app is launched as the XCTest host, skip the real UI so no network request is made.
    private let isRunningUnitTests = ProcessInfo.processInfo.environment["XCTestConfigurationFilePath"] != nil

    var body: some Scene {
        WindowGroup {
            if isRunningUnitTests {
                Text("Running unit tests")
            } else {
                TabView {
                    TodayView()
                        .tabItem { Label("Today", systemImage: "heart.text.square") }
                    CoachView()
                        .tabItem { Label("Coach", systemImage: "sparkles") }
                    JournalView()
                        .tabItem { Label("Journal", systemImage: "checklist") }
                    TrendsView()
                        .tabItem { Label("Trends", systemImage: "chart.xyaxis.line") }
                }
            }
        }
    }
}
