// Copyright (c) 2026 Tanmai Potluri
// SPDX-License-Identifier: Apache-2.0

import SwiftUI

/// What to tell the driver when the hands were not found.
struct HandsAdvice: Equatable {
    var noWiderView: Bool
    var triedWideView: Bool
    var afterRetry: Bool

    var text: String {
        var t = ""
        if noWiderView { t += "This iPhone's front camera has no wider view. " }
        if triedWideView { t += "Your hands were also not found at the widest view. " }
        t += "Tilt the phone down or move it so the steering wheel and both hands (about 9 and 3 o'clock) are in the picture, then tap Retry."
        if afterRetry {
            t += " If it still fails, you can start the trip anyway: hands will be logged as not_calibrated."
        }
        return t
    }
}

/// Pre-trip calibration:
/// 1. 3-second countdown, then ~10 s in the standard camera view (up to 20 s when dark).
/// 2. If the face passed but the hands did not, switch to the widest view the
///    front camera offers and test again for a few seconds.
/// 3. Keep the wide view if it finds the hands (or let the driver choose when it
///    makes face tracking worse); otherwise go back and ask to tilt the phone.
/// The screen is at full brightness on a white background throughout (fill
/// light); the original brightness is restored when the screen closes.
struct CalibrationView: View {
    @ObservedObject var camera: DriverCameraLogger
    @ObservedObject var road: RoadLogger
    let onStartTrip: () -> Void
    /// Called when the screen closes (hands the screen-lock decision back to the trip manager).
    var onClose: () -> Void = {}

    @Environment(\.dismiss) private var dismiss
    @Environment(\.scenePhase) private var scenePhase
    @AppStorage(SettingsKey.calibrationSeconds) private var seconds = 10.0
    @AppStorage(SettingsKey.calibrationMaxSeconds) private var maxSeconds = 20.0
    @AppStorage(SettingsKey.wideTestSeconds) private var wideSeconds = 6.0
    @State private var savedBrightness: CGFloat?

    private enum Phase {
        case getReady(Int)
        case running(CameraViewMode)
        case switching
        case choose(standard: CalibrationResult, wide: CalibrationResult, report: CameraViewReport)
        case applying
        case result(CalibrationResult, HandsAdvice?)
    }
    @State private var phase: Phase = .getReady(3)
    @State private var attempt = 0
    @State private var applied = false

    var body: some View {
        NavigationStack {
            Group {
                switch phase {
                case .getReady, .running, .switching:
                    liveContent
                case .choose(let std, let wide, let report):
                    ViewChoiceView(standard: std, wide: wide) { mode in
                        Task { await choose(mode, standard: std, wide: wide, report: report) }
                    }
                case .applying:
                    ProgressView("Saving calibration…").frame(maxWidth: .infinity, maxHeight: .infinity)
                case .result(let r, let advice):
                    CalibrationResultView(result: r, handsAdvice: advice,
                                          onRetry: { attempt += 1 },
                                          onStartTrip: { dismiss(); onStartTrip() },
                                          onDone: { dismiss() })
                }
            }
            .navigationTitle("Calibration")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
            }
            .background(Color.white.ignoresSafeArea())
        }
        // Bright white page acts as a fill light, in light or dark mode.
        .environment(\.colorScheme, .light)
        .task(id: attempt) { await run() }
        .onAppear {
            UIApplication.shared.isIdleTimerDisabled = true
            raiseBrightness()
            camera.acquirePreview()
            camera.setPreviewFrames(true)
            road.acquirePreview()
        }
        .onDisappear {
            if applied { camera.cancelCalibration() } else { camera.abandonCalibration() }
            camera.setPreviewFrames(false)
            camera.releasePreview()
            road.releasePreview()
            restoreBrightness()
            onClose()
        }
        .onChange(of: scenePhase) { _, phase in
            // iOS puts the user's brightness back when the app leaves the screen.
            if phase == .active, savedBrightness != nil { Self.screen?.brightness = 1 }
        }
    }

    // MARK: Flow

    private func run() async {
        applied = false
        // Every attempt (including Retry) starts in the standard view.
        if camera.viewMode != .standard {
            camera.setViewMode(.standard)
        }
        for i in stride(from: 3, to: 0, by: -1) {
            phase = .getReady(i)
            try? await Task.sleep(for: .seconds(1))
            if Task.isCancelled { return }
        }
        phase = .running(.standard)
        guard let std = await camera.calibrate(seconds: seconds, maxSeconds: maxSeconds) else { return }

        var report = camera.viewOptions.report
        report.standardViewResult = std.statusMap
        var final = std
        var advice: HandsAdvice?
        let retried = attempt > 0

        if !std.hands.isCalibrated {
            if std.face.isCalibrated && report.wideViewAvailable {
                // Wide-view step: same checks again at the widest view.
                phase = .switching
                camera.setViewMode(.wide)
                try? await Task.sleep(for: .seconds(1.5))   // face tracking restarts
                if Task.isCancelled { return }
                phase = .running(.wide)
                guard let wide = await camera.calibrate(seconds: wideSeconds,
                                                        maxSeconds: max(wideSeconds, min(maxSeconds, wideSeconds * 2)))
                else { return }
                report.wideViewTried = true
                report.wideViewResult = wide.statusMap
                if wide.hands.isCalibrated {
                    let faceWorse = !wide.face.isCalibrated
                        || (std.stats?.faceShare ?? 0) - (wide.stats?.faceShare ?? 0) > 0.15
                    report.faceWorseAtWide = faceWorse
                    if faceWorse {
                        phase = .choose(standard: std, wide: wide, report: report)
                        return
                    }
                    final = wide
                    report.selectedView = .wide
                    report.selectedBy = "auto"
                } else {
                    report.faceWorseAtWide = !wide.face.isCalibrated
                    camera.setViewMode(.standard)
                    try? await Task.sleep(for: .seconds(1))
                    if Task.isCancelled { return }
                    final.hands.detail += "; also not found at the widest view"
                    advice = HandsAdvice(noWiderView: false, triedWideView: true, afterRetry: retried)
                }
            } else {
                advice = HandsAdvice(noWiderView: !report.wideViewAvailable, triedWideView: false, afterRetry: retried)
            }
        }
        await finish(final, report: report, advice: advice)
    }

    private func choose(_ mode: CameraViewMode, standard: CalibrationResult, wide: CalibrationResult,
                        report: CameraViewReport) async {
        phase = .applying
        var report = report
        report.selectedView = mode
        report.selectedBy = "driver"
        if camera.viewMode != mode {
            camera.setViewMode(mode)
            try? await Task.sleep(for: .seconds(1))   // let exposure settle before it is locked
        }
        let advice = mode == .standard
            ? HandsAdvice(noWiderView: false, triedWideView: true, afterRetry: attempt > 0) : nil
        var r = mode == .wide ? wide : standard
        if mode == .standard { r.hands.detail += "; wide view not used (face tracking worse there)" }
        await finish(r, report: report, advice: advice)
    }

    private func finish(_ result: CalibrationResult, report: CameraViewReport, advice: HandsAdvice?) async {
        var r = result
        r.camera = report
        let final = await camera.applyCalibration(r, brightnessRaised: savedBrightness != nil)
        applied = true
        phase = .result(final, advice)
    }

    // MARK: Brightness

    private static var screen: UIScreen? {
        UIApplication.shared.connectedScenes.compactMap { ($0 as? UIWindowScene)?.screen }.first
    }

    private func raiseBrightness() {
        guard savedBrightness == nil, let screen = Self.screen else { return }
        savedBrightness = screen.brightness
        screen.brightness = 1
    }

    private func restoreBrightness() {
        guard let b = savedBrightness else { return }
        Self.screen?.brightness = b
        savedBrightness = nil
    }

    // MARK: Live screen

    private var liveContent: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                CameraOverlayPreview(image: camera.previewImage, live: camera.live)
                    .overlay(alignment: .topLeading) {
                        Text(camera.viewMode == .wide ? "Wide view" : "Standard view")
                            .font(.caption.bold())
                            .padding(.horizontal, 8).padding(.vertical, 4)
                            .background(Capsule().fill(.black.opacity(0.6)))
                            .foregroundStyle(.white)
                            .padding(8)
                    }

                switch phase {
                case .getReady(let n):
                    Text("Get ready… \(n)").font(.title.bold()).frame(maxWidth: .infinity)
                case .switching:
                    Label("Hands not found. Switching to the widest camera view…", systemImage: "arrow.up.left.and.arrow.down.right")
                        .font(.headline)
                default:
                    if case .running(.wide) = phase {
                        Label("Wide view: checking hands and face again", systemImage: "arrow.up.left.and.arrow.down.right")
                            .font(.subheadline.bold())
                    }
                    ProgressView(value: camera.calibrationProgress) {
                        Text(camera.calibrationExtended
                             ? "Still dark: extending…"
                             : "Calibrating… hold still").font(.headline)
                    }
                    LockChips(status: camera.calibrationStatus)
                }
                if camera.live.lowLight || camera.calibrationStatus.lowLightNow {
                    Label("Low light: using relaxed rules. A cabin light helps.", systemImage: "moon.fill")
                        .font(.subheadline)
                        .foregroundStyle(.orange)
                }

                Text("Sit normally with both hands on the wheel (about 9 and 3 o'clock), seat belt on, looking at the road. Check that the wheel and both hands are inside the picture.")
                    .font(.subheadline)

                LiveDetectionLine(live: camera.live)
                RoadPreview(image: road.previewImage, live: road.live, supported: camera.rig.isMultiCam)
                if let b = camera.live.beltScore {
                    Text(String(format: "Seat belt score now: %.2f", b)).font(.caption).foregroundStyle(.secondary)
                }
                if let e = camera.errorMessage {
                    Text(e).foregroundStyle(.red)
                }
                if !DriverCameraLogger.isSupported {
                    Text("This iPhone does not support ARKit face tracking.").foregroundStyle(.red)
                }
            }
            .padding()
        }
    }
}

/// Shown when the wide view finds the hands but makes face tracking worse:
/// the driver picks which view the trip uses.
struct ViewChoiceView: View {
    let standard: CalibrationResult
    let wide: CalibrationResult
    let onChoose: (CameraViewMode) -> Void

    var body: some View {
        List {
            Section {
                Text("The wide view shows your hands, but face tracking is worse there. Pick the view to use for this trip.")
            }
            option("Standard view", standard, .standard,
                   note: "Better face tracking. Hands will be logged as not_calibrated.")
            option("Wide view", wide, .wide,
                   note: "Hands and wheel are tracked. Eye and head values may be less reliable.")
        }
        .scrollContentBackground(.hidden)
    }

    private func option(_ title: String, _ r: CalibrationResult, _ mode: CameraViewMode, note: String) -> some View {
        Section(title) {
            HStack(spacing: 16) {
                stat("Face", r.face.status, r.stats?.faceShare)
                stat("Hands", r.hands.status, r.stats?.bothHandsShare)
            }
            Text(note).font(.caption).foregroundStyle(.secondary)
            Button("Use \(title.lowercased())") { onChoose(mode) }
                .buttonStyle(.borderedProminent)
                .frame(maxWidth: .infinity)
        }
    }

    private func stat(_ label: String, _ status: SignalStatus, _ share: Double?) -> some View {
        HStack(spacing: 4) {
            Image(systemName: StatusStyle.icon(status)).foregroundStyle(StatusStyle.color(status))
            Text(label).bold()
            if let share { Text("\(Int((share * 100).rounded()))%").foregroundStyle(.secondary) }
        }
    }
}

/// Mirrored camera still (~10 fps) with the face box, hand joints and the
/// wheel region the app currently assumes drawn on top.
struct CameraOverlayPreview: View {
    let image: UIImage?
    let live: DriverLiveState

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            ZStack {
                if let image {
                    Image(uiImage: image)
                        .resizable()
                        .scaledToFit()
                        .overlay {
                            Canvas { ctx, size in draw(ctx, size) }
                        }
                        // Mirror image and overlays together, so it looks like a mirror.
                        .scaleEffect(x: -1, y: 1)
                } else {
                    Color.black.opacity(0.8)
                        .aspectRatio(3.0 / 4.0, contentMode: .fit)
                        .overlay { ProgressView("Starting camera…").tint(.white).foregroundStyle(.white) }
                }
            }
            .clipShape(RoundedRectangle(cornerRadius: 8))
            HStack(spacing: 12) {
                legend(.green, "face")
                legend(.blue, "left hand")
                legend(.pink, "right hand")
                legend(.yellow, "wheel region")
            }
            .font(.caption2)
        }
    }

    private func legend(_ c: Color, _ t: String) -> some View {
        HStack(spacing: 3) { Circle().fill(c).frame(width: 8, height: 8); Text(t) }
    }

    private func draw(_ ctx: GraphicsContext, _ size: CGSize) {
        func scaled(_ r: CGRect) -> CGRect {
            CGRect(x: r.minX * size.width, y: r.minY * size.height,
                   width: r.width * size.width, height: r.height * size.height)
        }
        if let w = live.assumedWheel {
            let path = Path(roundedRect: scaled(w), cornerRadius: 6)
            ctx.fill(path, with: .color(.yellow.opacity(0.15)))
            ctx.stroke(path, with: .color(.yellow), style: StrokeStyle(lineWidth: 3, dash: [8, 5]))
        }
        if let f = live.faceBox {
            ctx.stroke(Path(roundedRect: scaled(f), cornerRadius: 6), with: .color(.green), lineWidth: 3)
        }
        for (hand, color) in [(live.hands.left, Color.blue), (live.hands.right, Color.pink)] {
            guard let hand else { continue }
            for j in hand.joints {
                let p = CGPoint(x: j.x * size.width, y: j.y * size.height)
                ctx.fill(Path(ellipseIn: CGRect(x: p.x - 3, y: p.y - 3, width: 6, height: 6)), with: .color(color))
            }
            let c = CGPoint(x: hand.x * size.width, y: hand.y * size.height)
            ctx.stroke(Path(ellipseIn: CGRect(x: c.x - 10, y: c.y - 10, width: 20, height: 20)), with: .color(color), lineWidth: 3)
        }
    }
}

/// One-line live readout: is a face / each hand detected right now?
struct LiveDetectionLine: View {
    let live: DriverLiveState

    var body: some View {
        HStack(spacing: 14) {
            item("Face", live.faceTracked)
            item("Left hand", live.visionFresh ? live.hands.left != nil : nil)
            item("Right hand", live.visionFresh ? live.hands.right != nil : nil)
            if live.lowLight {
                Image(systemName: "moon.fill").foregroundStyle(.orange).accessibilityLabel("Low light")
            }
        }
        .font(.subheadline.weight(.medium))
    }

    private func item(_ label: String, _ on: Bool?) -> some View {
        HStack(spacing: 4) {
            Image(systemName: on == true ? "checkmark.circle.fill" : (on == false ? "xmark.circle.fill" : "questionmark.circle"))
                .foregroundStyle(on == true ? .green : (on == false ? .red : .gray))
            Text(label)
        }
    }
}

struct CalibrationResultView: View {
    let result: CalibrationResult
    var handsAdvice: HandsAdvice? = nil
    let onRetry: () -> Void
    let onStartTrip: () -> Void
    let onDone: () -> Void

    var body: some View {
        List {
            Section {
                ForEach(result.signals, id: \.name) { item in
                    HStack(alignment: .top, spacing: 10) {
                        Image(systemName: StatusStyle.icon(item.result.status))
                            .foregroundStyle(StatusStyle.color(item.result.status))
                            .font(.title2)
                        VStack(alignment: .leading, spacing: 2) {
                            HStack {
                                Text(item.name).font(.headline)
                                Spacer()
                                Text(StatusStyle.label(item.result.status))
                                    .foregroundStyle(StatusStyle.color(item.result.status))
                            }
                            Text(item.result.detail).font(.caption).foregroundStyle(.secondary)
                        }
                    }
                }
            } header: {
                Text("Result")
            } footer: {
                Text("Calibrated signals are locked for the whole trip. Signals marked Not calibrated or Low light are written as not_calibrated in every driver.csv row for this trip. You can still start the trip.")
            }

            if let a = handsAdvice, !result.hands.isCalibrated {
                Section {
                    Label(a.text, systemImage: "iphone.gen3.radiowaves.left.and.right")
                        .foregroundStyle(.orange)
                }
            }

            if let c = result.camera {
                Section("Camera view") {
                    LabeledContent("Used for this trip", value: c.selectedView == .wide ? "Wide (\(c.widestView ?? "?"))" : "Standard (\(c.standardView))")
                    LabeledContent("Wider view on this iPhone", value: c.wideViewAvailable ? (c.widestView ?? "yes") : "none")
                    if c.faceWorseAtWide == true {
                        Text("Face tracking was worse at the wide view.").font(.caption).foregroundStyle(.orange)
                    }
                }
            }

            if result.anyLowLight {
                Section {
                    Label("It was too dark for some signals. Turn on the cabin light or park under a streetlight, then tap Retry.",
                          systemImage: "moon.fill")
                        .foregroundStyle(.orange)
                }
            }

            if let l = result.lighting {
                Section("Lighting") {
                    LabeledContent("Light level", value: l.ambientIntensityMean.map { String(format: "%.0f%@", $0, l.lowLight ? " (low light)" : "") } ?? "–")
                    LabeledContent("Exposure", value: l.exposureDurationSMean.map { String(format: "1/%.0f s", 1 / max($0, 0.0001)) } ?? "–")
                    LabeledContent("Exposure & white balance", value: l.exposureLocked ? "locked" : "not locked")
                    if let e = l.lockError { Text(e).font(.caption).foregroundStyle(.secondary) }
                }
            }

            if let w = result.wheelRect {
                Section("Learned wheel region") {
                    Text(String(format: "x %.2f  y %.2f  w %.2f  h %.2f", w.minX, w.minY, w.width, w.height))
                        .font(.body.monospaced())
                }
            }

            Section {
                Button(action: onStartTrip) {
                    Text("Start Trip").font(.title3.bold()).frame(maxWidth: .infinity).padding(.vertical, 6)
                }
                .buttonStyle(.borderedProminent)
                .tint(.green)
                Button(action: onRetry) {
                    Text("Retry").frame(maxWidth: .infinity).padding(.vertical, 4)
                }
                .buttonStyle(.bordered)
                Button("Done (don't start yet)", action: onDone)
                    .frame(maxWidth: .infinity)
            }
        }
        .scrollContentBackground(.hidden)
    }
}

enum StatusStyle {
    static func icon(_ s: SignalStatus) -> String {
        switch s {
        case .calibrated: return "checkmark.circle.fill"
        case .notCalibrated: return "xmark.circle.fill"
        case .lowLight: return "moon.circle.fill"
        }
    }
    static func color(_ s: SignalStatus) -> Color {
        switch s {
        case .calibrated: return .green
        case .notCalibrated: return .red
        case .lowLight: return .orange
        }
    }
    static func label(_ s: SignalStatus) -> String {
        switch s {
        case .calibrated: return "Calibrated"
        case .notCalibrated: return "Not calibrated"
        case .lowLight: return "Low light"
        }
    }
}

/// Which signals have already locked during the running calibration.
struct LockChips: View {
    let status: CalibrationLiveStatus

    var body: some View {
        HStack(spacing: 8) {
            chip("Face", .face)
            chip("Hands", .hands)
            chip("Belt", .seatBelt)
            chip("Phone", .phone)
        }
        .font(.caption.weight(.semibold))
    }

    private func chip(_ label: String, _ sig: CalibrationSignal) -> some View {
        let locked = status.locked[sig] != nil
        return HStack(spacing: 3) {
            Image(systemName: locked ? "lock.fill" : "hourglass")
            Text(label)
        }
        .padding(.horizontal, 8).padding(.vertical, 4)
        .background(Capsule().fill(locked ? Color.green.opacity(0.2) : Color.gray.opacity(0.15)))
        .foregroundStyle(locked ? .green : .secondary)
    }
}

/// Small road-camera view (not mirrored) with detected vehicles, the lead
/// vehicle and lane lines, so the phone can be aimed for both cameras.
struct RoadPreview: View {
    let image: UIImage?
    let live: RoadLiveState
    let supported: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("Road camera").font(.subheadline.bold())
            if !supported {
                Text("This iPhone cannot run the front and back cameras together, so road.jsonl is written as not_supported.")
                    .font(.caption).foregroundStyle(.secondary)
            } else if let image {
                Image(uiImage: image)
                    .resizable()
                    .scaledToFit()
                    .overlay { Canvas { ctx, size in draw(ctx, size) } }
                    .clipShape(RoundedRectangle(cornerRadius: 8))
                    .frame(maxHeight: 220)
                Text("The road ahead should fill the middle of this picture, with lane lines visible and the dashboard in the bottom tenth at most.")
                    .font(.caption).foregroundStyle(.secondary)
            } else {
                Text(live.status == "off" ? "Starting road camera…" : "Road camera: \(live.status)")
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
    }

    private func draw(_ ctx: GraphicsContext, _ size: CGSize) {
        func scaled(_ r: CGRect) -> CGRect {
            CGRect(x: r.minX * size.width, y: r.minY * size.height, width: r.width * size.width, height: r.height * size.height)
        }
        for v in live.vehicles {
            ctx.stroke(Path(scaled(v)), with: .color(.orange), lineWidth: 2)
        }
        if let lead = live.leadBox {
            ctx.stroke(Path(scaled(lead)), with: .color(.red), lineWidth: 3)
        }
        for (a, b) in live.laneLines {
            var p = Path()
            p.move(to: CGPoint(x: a.x * size.width, y: a.y * size.height))
            p.addLine(to: CGPoint(x: b.x * size.width, y: b.y * size.height))
            ctx.stroke(p, with: .color(.yellow), lineWidth: 3)
        }
    }
}
