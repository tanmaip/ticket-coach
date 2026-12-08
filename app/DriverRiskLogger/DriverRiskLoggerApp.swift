// Copyright (c) 2026 Tanmai Potluri
// SPDX-License-Identifier: Apache-2.0

import SwiftUI

@main
struct DriverRiskLoggerApp: App {
    @StateObject private var trips: TripManager
    @Environment(\.scenePhase) private var scenePhase

    init() {
        AppDefaults.register()
        _trips = StateObject(wrappedValue: TripManager())
    }

    var body: some Scene {
        WindowGroup {
            RootView(trips: trips, dark: trips.dark)
                .onAppear { DarkModeController.restoreAfterCrash() }
                .onChange(of: scenePhase) { _, phase in trips.dark.scenePhaseChanged(phase) }
        }
    }
}

/// The app's screens, the dark-mode overlay on top during trips, and a window-wide
/// touch sensor so any tap counts as activity.
struct RootView: View {
    @ObservedObject var trips: TripManager
    @ObservedObject var dark: DarkModeController

    var body: some View {
        ZStack {
            NavigationStack {
                TripView(trips: trips, location: trips.location, camera: trips.camera, clips: trips.clips)
            }
            .environmentObject(trips)
            if dark.isDark {
                DarkOverlay(tripStart: trips.active?.startDate) { dark.touched() }
                    .transition(.opacity)
                    .zIndex(1)
            }
        }
        .background(WindowTouchInstaller { dark.touched() })
    }
}
