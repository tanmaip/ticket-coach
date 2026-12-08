// Copyright (c) 2026 Tanmai Potluri
// SPDX-License-Identifier: Apache-2.0

import SwiftUI
import UIKit

/// The main screen of this app (iOS 26 deprecates UIScreen.main).
@MainActor
enum AppScreen {
    static var screen: UIScreen? {
        UIApplication.shared.connectedScenes.compactMap { ($0 as? UIWindowScene)?.screen }.first
    }
}

/// "Screen dark" mode during trips, to cut heat from the display.
///
/// iOS stops camera capture when the app goes to the background or the phone
/// locks, so during a camera trip the screen must stay on. Instead, after
/// ``idleSeconds`` without a touch the app shows a pure black overlay (OLED
/// pixels off) and turns the brightness to the minimum. Any tap brings the
/// normal screen and the saved brightness back for another ``idleSeconds``.
///
/// The saved brightness is also written to UserDefaults while dark, so if the
/// app crashes or is killed, the next launch restores it (``restoreAfterCrash``).
@MainActor
final class DarkModeController: ObservableObject {
    static let idleSeconds: TimeInterval = 10
    static let minimumBrightness: CGFloat = 0.0
    private static let savedKey = "darkModeSavedBrightness"
    private static let savedAtKey = "darkModeSavedAt"
    /// Older saved values are not restored after a crash (the user may have changed brightness since).
    private static let restoreWindow: TimeInterval = 2 * 3600

    @Published private(set) var isDark = false
    /// Called with "dark_mode_on" / "dark_mode_off" (phone_health.jsonl events).
    var onEvent: ((String) -> Void)?

    private var tripRunning = false
    private var appActive = true
    private var lastTouch = Date()
    private var timer: Timer?
    private var savedBrightness: CGFloat?

    /// If the app died while dark, put the user's brightness back.
    static func restoreAfterCrash() {
        let d = UserDefaults.standard
        defer { d.removeObject(forKey: savedKey); d.removeObject(forKey: savedAtKey) }
        guard let b = d.object(forKey: savedKey) as? Double,
              let at = d.object(forKey: savedAtKey) as? Date,
              Date().timeIntervalSince(at) < restoreWindow else { return }
        AppScreen.screen?.brightness = CGFloat(b)
    }

    func tripStarted() {
        tripRunning = true
        lastTouch = Date()
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.tick() }
        }
    }

    /// Call before the phone-health logger stops, so dark_mode_off is logged.
    func tripEnded() {
        tripRunning = false
        timer?.invalidate()
        timer = nil
        exitDark()
    }

    /// Any touch anywhere in the app.
    func touched() {
        lastTouch = Date()
        if isDark { exitDark() }
    }

    func scenePhaseChanged(_ phase: ScenePhase) {
        appActive = phase == .active
        if appActive {
            lastTouch = Date()                 // back on screen: count the 10 s from now
        } else {
            exitDark()                         // never leave the phone at minimum brightness
        }
    }

    private func tick() {
        guard tripRunning, appActive, !isDark, Date().timeIntervalSince(lastTouch) >= Self.idleSeconds else { return }
        enterDark()
    }

    private func enterDark() {
        guard let screen = AppScreen.screen else { return }
        if savedBrightness == nil {
            savedBrightness = screen.brightness
            UserDefaults.standard.set(Double(screen.brightness), forKey: Self.savedKey)
            UserDefaults.standard.set(Date(), forKey: Self.savedAtKey)
        }
        screen.brightness = Self.minimumBrightness
        isDark = true
        onEvent?("dark_mode_on")
    }

    private func exitDark() {
        if let b = savedBrightness {
            AppScreen.screen?.brightness = b
        }
        savedBrightness = nil
        UserDefaults.standard.removeObject(forKey: Self.savedKey)
        UserDefaults.standard.removeObject(forKey: Self.savedAtKey)
        if isDark {
            isDark = false
            onEvent?("dark_mode_off")
        }
    }
}

/// Full-screen black overlay: only a dim red dot and the elapsed trip time.
struct DarkOverlay: View {
    let tripStart: Date?
    let onTap: () -> Void

    var body: some View {
        ZStack(alignment: .topTrailing) {
            Color.black.ignoresSafeArea()
            HStack(spacing: 6) {
                Circle().fill(Color.red).frame(width: 7, height: 7)
                if let tripStart {
                    TimelineView(.periodic(from: .now, by: 1)) { ctx in
                        Text(Self.elapsed(since: tripStart, now: ctx.date))
                            .font(.caption2.monospacedDigit())
                            .foregroundStyle(Color.red)
                    }
                }
            }
            .opacity(0.35)
            .padding(.top, 6)
            .padding(.trailing, 14)
            .accessibilityElement(children: .combine)
            .accessibilityLabel("Recording. Screen dark to reduce heat. Tap to wake.")
        }
        .contentShape(Rectangle())
        .onTapGesture(perform: onTap)
        .statusBarHidden(true)
        .persistentSystemOverlays(.hidden)
    }

    private static func elapsed(since start: Date, now: Date) -> String {
        let s = max(0, Int(now.timeIntervalSince(start)))
        return String(format: "%d:%02d:%02d", s / 3600, (s / 60) % 60, s % 60)
    }
}

/// Sees every touch in the window (buttons, lists, scrolling) without taking it,
/// so any tap counts as activity for dark mode.
final class TouchSensor: UIGestureRecognizer {
    var onTouch: (() -> Void)?

    override init(target: Any?, action: Selector?) {
        super.init(target: target, action: action)
        cancelsTouchesInView = false
        delaysTouchesBegan = false
        delaysTouchesEnded = false
    }

    override func touchesBegan(_ touches: Set<UITouch>, with event: UIEvent) {
        onTouch?()
        state = .failed                       // never recognise: other gestures work as normal
    }

    override func canPrevent(_ preventedGestureRecognizer: UIGestureRecognizer) -> Bool { false }
    override func canBePrevented(by preventingGestureRecognizer: UIGestureRecognizer) -> Bool { false }
}

/// Installs a ``TouchSensor`` on the window that hosts it (once).
struct WindowTouchInstaller: UIViewRepresentable {
    let onTouch: () -> Void

    func makeUIView(context: Context) -> InstallerView {
        let v = InstallerView()
        v.onTouch = onTouch
        v.isUserInteractionEnabled = false
        return v
    }

    func updateUIView(_ uiView: InstallerView, context: Context) {
        uiView.onTouch = onTouch
    }

    final class InstallerView: UIView {
        var onTouch: (() -> Void)?
        private weak var sensor: TouchSensor?

        override func didMoveToWindow() {
            super.didMoveToWindow()
            guard let window, sensor == nil else { return }
            let s = TouchSensor(target: nil, action: nil)
            s.onTouch = { [weak self] in self?.onTouch?() }
            window.addGestureRecognizer(s)
            sensor = s
        }
    }
}
