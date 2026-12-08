// Copyright (c) 2026 Tanmai Potluri
// SPDX-License-Identifier: Apache-2.0

import Foundation
import AVFoundation
import CoreImage
import UIKit

/// What the trip, debug and calibration screens show, refreshed ~15 times a second.
struct DriverLiveState {
    var faceTracked = false
    var leftOpenness: Double?
    var rightOpenness: Double?
    var belowThreshold = false
    var eyesClosed = false
    var blinkTotal = 0
    var headPitch: Double?
    var headYaw: Double?
    var headRoll: Double?
    var gazeYaw: Double?
    var gazePitch: Double?
    var jawOpen: Double?
    var yawning = false
    var faceDistance: Double?
    var ambient: Double?
    /// Smoothed ambient light is below the low-light threshold.
    var lowLight = false
    var fps = 0
    // From the latest Vision pass (cleared if older than 1 s)
    var visionFresh = false
    var hands = HandPair()
    var faceBox: CGRect?
    var beltScore: Double?
    var phoneInHand: Bool?
    /// Wheel region currently assumed: learned so far during calibration,
    /// otherwise the last calibration's region.
    var assumedWheel: CGRect?
}

/// Front (driver) camera logger.
/// - Frames come from `CameraRig` (multi-camera session, upright, not mirrored).
/// - Vision face landmarks (`FaceAnalyzer`, ~15 Hz) give eye openness, yawn and head pose.
///   Gaze is not available without ARKit and is written as not_supported.
/// - Vision also runs ~10 times a second for hands, face box, seat belt and phone-in-hand.
/// - Samples are summarized into one driver row per wall-clock second.
///   During a trip a row is written for every second, even if the camera
///   stopped, so gaps show up as not_detected.
final class DriverCameraLogger: NSObject, ObservableObject {
    static let header = DriverWindow.header
    static var isSupported: Bool {
        AVCaptureDevice.default(.builtInWideAngleCamera, for: .video, position: .front) != nil
    }

    /// Camera hardware for both cameras. Road frames are handed to `rig.onBack`.
    let rig: CameraRig
    /// Receives every camera frame for the Record Now buffer (set once at launch).
    weak var clipSink: ClipRecorder?

    // MARK: Main-thread state
    @Published private(set) var live = DriverLiveState()
    @Published private(set) var previewImage: UIImage?
    @Published private(set) var isRunning = false
    @Published private(set) var errorMessage: String?
    @Published private(set) var isCalibrating = false
    @Published private(set) var calibrationProgress = 0.0
    /// Calibration ran past its normal length because it is dark and signals are still unlocked.
    @Published private(set) var calibrationExtended = false
    @Published private(set) var calibrationStatus = CalibrationLiveStatus()
    /// Camera view the session runs with right now.
    @Published private(set) var viewMode: CameraViewMode = .standard
    /// Cameras switched off because the phone reached critical heat.
    @Published private(set) var heatStopped = false
    /// Cameras kept off for a camera-free trip (even for the live preview).
    @Published private(set) var suspended = false
    /// A trip is recording with this camera (driver.jsonl is being written).
    var isTripCamera: Bool { tripActive }
    /// View chosen by the last applied calibration (kept for the trip).
    private(set) var appliedViewMode: CameraViewMode = .standard
    /// What this phone's front camera offers (checked once).
    private(set) lazy var viewOptions = inspectViewOptions()
    /// Most recent calibration in this app session (nil = never calibrated).
    @Published private(set) var lastCalibration: CalibrationResult?
    private var previewUsers = 0
    private var tripActive = false
    private var progressTimer: Timer?
    private var calibrationCompletion: ((CalibrationResult?) -> Void)?
    private var calibrationToken = 0

    // MARK: Processing-queue state (front frames arrive on this queue)
    private let processingQueue = DispatchQueue(label: "DriverCamera.processing", qos: .userInitiated)
    private let visionQueue = DispatchQueue(label: "DriverCamera.vision", qos: .userInitiated)
    private var writer: RowWriter?
    private var tripId = ""
    private var gate = SignalGate(.notRun)
    private var appliedCalibration = CalibrationResult.notRun
    private var calibrator: CalibrationAccumulator?
    private var config = DriverThresholds.current()
    private var eyeState = SustainedState()
    private var yawnState = SustainedState()
    private var window: DriverWindow?
    private var nextEmitMs: Int64?          // first second not yet written (trip only)
    private var gapTimer: DispatchSourceTimer?
    private var blinkTotal = 0
    private var lastWindowFrames = 0
    private var visionInFlight = false
    private var lastVisionUptime: TimeInterval = 0
    private var lastClassifierUptime: TimeInterval = 0
    private var latestVision = VisionResult()
    private var lastLivePublish: TimeInterval = 0
    private var wantPreviewFrames = false
    private var smoother = DriverSmoother()
    private var lastFaceUptime: TimeInterval = 0
    private var lastFaceAnalysis: TimeInterval = 0
    private var ambientAvg: Double?
    private var cameraLock: CameraLock?
    /// While calibrating, auto exposure runs and the old lock is not re-applied.
    private var lockSuspended = false
    private let faceAnalyzer = FaceAnalyzer()
    /// Face analyses per second (Vision landmarks).
    private let faceHz = 15.0

    /// Exposure and white balance fixed at the end of calibration.
    private struct CameraLock {
        var duration: CMTime
        var iso: Float
        var gains: AVCaptureDevice.WhiteBalanceGains
    }

    // Vision-queue state
    private let detectors = VisionDetectors()

    /// - roadQueue: queue on which back-camera frames are delivered.
    init(roadQueue: DispatchQueue) {
        rig = CameraRig(frontQueue: processingQueue, backQueue: roadQueue)
        super.init()
        rig.onFront = { [weak self] sb, t in self?.handleFront(sb, uptime: t) }
        rig.onStatus = { [weak self] msg in self?.errorMessage = msg }
    }

    // MARK: - Control (main thread)

    func acquirePreview() {
        previewUsers += 1
        updateRunState()
    }

    func releasePreview() {
        previewUsers = max(0, previewUsers - 1)
        updateRunState()
    }

    /// Turn on the small camera image used by the calibration screen.
    func setPreviewFrames(_ on: Bool) {
        processingQueue.async { self.wantPreviewFrames = on }
        if !on { previewImage = nil }
    }

    func startTrip(tripId: String, writer: RowWriter, calibration: CalibrationResult) {
        processingQueue.sync {
            self.tripId = tripId
            self.writer = writer
            self.gate = SignalGate(calibration)
            self.window = nil
            self.blinkTotal = 0
            self.config = DriverThresholds.current()
            self.smoother = DriverSmoother(hold: self.config.dropoutHoldSec)
            let now = SharedClock.nowMs()
            self.nextEmitMs = now - now % 1000

            let t = DispatchSource.makeTimerSource(queue: processingQueue)
            t.schedule(deadline: .now() + 1, repeating: 1)
            t.setEventHandler { [weak self] in
                guard let self else { return }
                let now = SharedClock.nowMs()
                self.emitThrough(now - now % 1000 - 1000)
            }
            t.resume()
            self.gapTimer = t
        }
        tripActive = true
        updateRunState()
    }

    func stopTrip() {
        tripActive = false
        processingQueue.sync {
            gapTimer?.cancel()
            gapTimer = nil
            if let w = window { emitThrough(w.startMs + 1000) }
            window = nil
            nextEmitMs = nil
            writer = nil
            gate = SignalGate(appliedCalibration)
        }
        updateRunState()
    }

    /// Runs one calibration pass in the current view and returns its result,
    /// without applying it. It lasts `seconds`; if it is dark and some signals
    /// have not locked yet, it keeps going up to `maxSeconds`. nil = cancelled.
    @MainActor
    func calibrate(seconds: Double, maxSeconds: Double) async -> CalibrationResult? {
        await withCheckedContinuation { cont in
            startCalibration(seconds: seconds, maxSeconds: maxSeconds) {
                cont.resume(returning: $0)
            }
        }
    }

    /// Makes `result` the calibration for the next trip: keeps the current
    /// view, locks exposure and white balance, and returns the result with
    /// the lock details filled in.
    @MainActor
    func applyCalibration(_ result: CalibrationResult, brightnessRaised: Bool) async -> CalibrationResult {
        appliedViewMode = viewMode
        return await withCheckedContinuation { cont in
            processingQueue.async {
                var r = result
                r.lighting?.screenBrightnessRaised = brightnessRaised
                self.lockSuspended = false
                self.lockCamera(into: &r)
                self.appliedCalibration = r
                if self.writer == nil { self.gate = SignalGate(r) }
                DispatchQueue.main.async {
                    self.lastCalibration = r
                    cont.resume(returning: r)
                }
            }
        }
    }

    /// Calibration screen closed without applying a result: go back to the
    /// previous calibration's view and camera lock.
    @MainActor
    func abandonCalibration() {
        cancelCalibration()
        setViewMode(appliedViewMode)
        processingQueue.async {
            self.lockSuspended = false
            self.reapplyCameraLock()
        }
    }

    /// Switch the front camera between the standard and the widest view.
    /// Face tracking restarts and needs about a second to pick the face up again.
    @MainActor
    func setViewMode(_ mode: CameraViewMode) {
        guard mode != viewMode else { return }
        if mode == .wide && !viewOptions.report.wideViewAvailable { return }
        let o = viewOptions
        let previous = viewMode
        viewMode = mode
        rig.setFrontFormat(mode == .wide ? (o.widest ?? o.standard) : o.standard,
                           zoomToMinimum: mode == .wide) { [weak self] ok in
            guard let self else { return }
            if !ok {
                self.viewMode = previous
                self.errorMessage = "This camera view could not be used together with the road camera."
            }
            self.scheduleLockReapply()
        }
    }

    @MainActor
    func startCalibration(seconds: Double, maxSeconds: Double,
                          completion: @escaping (CalibrationResult?) -> Void) {
        cancelCalibration()
        calibrationToken += 1
        let token = calibrationToken
        calibrationCompletion = completion
        isCalibrating = true
        calibrationProgress = 0
        calibrationExtended = false
        calibrationStatus = CalibrationLiveStatus()
        let maxS = max(seconds, maxSeconds)
        let d = UserDefaults.standard
        let rules = CalibrationAccumulator.Rules(
            lockSeconds: max(0.5, d.double(forKey: SettingsKey.lockSeconds)),
            minBeltScore: d.double(forKey: SettingsKey.seatBeltMinScore),
            lowLightAmbient: d.double(forKey: SettingsKey.lowLightAmbient),
            visionHz: max(1, d.double(forKey: SettingsKey.handHz)))
        processingQueue.async {
            // Let the camera adapt freely while calibrating; it is locked again at the end.
            self.lockSuspended = true
            self.unlockCamera()
            self.calibrator = CalibrationAccumulator(rules: rules)
        }

        let start = Date()
        progressTimer = Timer.scheduledTimer(withTimeInterval: 0.1, repeats: true) { [weak self] timer in
            MainActor.assumeIsolated {
                guard let self else { timer.invalidate(); return }
                let elapsed = Date().timeIntervalSince(start)
                let st = self.calibrationStatus
                // Extend only when it is dark and something is still unlocked.
                let extend = elapsed >= seconds && st.lowLightSeen && !st.allLocked && elapsed < maxS
                if extend && !self.calibrationExtended { self.calibrationExtended = true }
                self.calibrationProgress = min(1, self.calibrationExtended ? elapsed / maxS : elapsed / seconds)
                if elapsed >= seconds && !extend {
                    timer.invalidate()
                    self.progressTimer = nil
                    self.finishCalibration(token: token, elapsed: elapsed)
                }
            }
        }
    }

    @MainActor
    func cancelCalibration() {
        progressTimer?.invalidate()
        progressTimer = nil
        calibrationToken += 1
        if isCalibrating {
            isCalibrating = false
            calibrationExtended = false
            processingQueue.async {
                self.calibrator = nil
            }
        }
        let c = calibrationCompletion
        calibrationCompletion = nil
        c?(nil)
    }

    @MainActor
    private func finishCalibration(token: Int, elapsed: Double) {
        processingQueue.async {
            guard var acc = self.calibrator else { return }
            let result = acc.finish(durationS: elapsed)
            self.calibrator = nil
            DispatchQueue.main.async {
                guard token == self.calibrationToken else { return }
                self.isCalibrating = false
                let c = self.calibrationCompletion
                self.calibrationCompletion = nil
                c?(result)
            }
        }
    }

    // MARK: - Exposure / white-balance lock (processing queue)

    private var captureDevice: AVCaptureDevice? { rig.frontDevice }

    /// Fix exposure and white balance at their current values, so passing
    /// streetlights do not make the image (and the detectors) swing.
    private func lockCamera(into result: inout CalibrationResult) {
        guard result.lighting != nil else { return }
        guard let d = captureDevice else {
            result.lighting?.lockError = "no front camera"
            return
        }
        do {
            try d.lockForConfiguration()
            defer { d.unlockForConfiguration() }
            if d.isExposureModeSupported(.locked) {
                d.exposureMode = .locked
                result.lighting?.exposureLocked = true
            }
            if d.isWhiteBalanceModeSupported(.locked) {
                d.whiteBalanceMode = .locked
                result.lighting?.whiteBalanceLocked = true
            }
            let lock = CameraLock(duration: d.exposureDuration, iso: d.iso, gains: d.deviceWhiteBalanceGains)
            cameraLock = lock
            result.lighting?.lockedExposureDurationS = (lock.duration.seconds * 100000).rounded() / 100000
            result.lighting?.lockedIso = Double(lock.iso).rounded()
            result.lighting?.lockedWhiteBalanceGains = [lock.gains.redGain, lock.gains.greenGain, lock.gains.blueGain]
                .map { (Double($0) * 1000).rounded() / 1000 }
        } catch {
            result.lighting?.lockError = error.localizedDescription
        }
    }

    private func unlockCamera() {
        guard let d = captureDevice, (try? d.lockForConfiguration()) != nil else { return }
        defer { d.unlockForConfiguration() }
        if d.isExposureModeSupported(.continuousAutoExposure) { d.exposureMode = .continuousAutoExposure }
        if d.isWhiteBalanceModeSupported(.continuousAutoWhiteBalance) { d.whiteBalanceMode = .continuousAutoWhiteBalance }
    }

    /// A format change can reset the camera; put the lock back.
    private func reapplyCameraLock() {
        guard !lockSuspended, let l = cameraLock, let d = captureDevice,
              (try? d.lockForConfiguration()) != nil else { return }
        defer { d.unlockForConfiguration() }
        if d.isExposureModeSupported(.custom) {
            let f = d.activeFormat
            var dur = l.duration
            if CMTimeCompare(dur, f.minExposureDuration) < 0 { dur = f.minExposureDuration }
            if CMTimeCompare(dur, f.maxExposureDuration) > 0 { dur = f.maxExposureDuration }
            d.setExposureModeCustom(duration: dur, iso: min(max(l.iso, f.minISO), f.maxISO), completionHandler: nil)
        } else if d.isExposureModeSupported(.locked) {
            d.exposureMode = .locked
        }
        if d.isWhiteBalanceModeSupported(.locked) {
            func clamp(_ g: Float) -> Float { min(max(1, g), d.maxWhiteBalanceGain) }
            let g = AVCaptureDevice.WhiteBalanceGains(redGain: clamp(l.gains.redGain),
                                                      greenGain: clamp(l.gains.greenGain),
                                                      blueGain: clamp(l.gains.blueGain))
            d.setWhiteBalanceModeLocked(with: g, completionHandler: nil)
        }
    }

    private func scheduleLockReapply() {
        processingQueue.asyncAfter(deadline: .now() + 0.6) { self.reapplyCameraLock() }
    }

    // MARK: - Camera views

    struct ViewOptions {
        var report: CameraViewReport
        var standard: AVCaptureDevice.Format?
        var widest: AVCaptureDevice.Format?
    }

    /// Lists the front-camera formats (usable together with the road camera)
    /// and zoom range this phone offers, and picks the widest. Never assumes a
    /// wider view exists.
    func inspectViewOptions() -> ViewOptions {
        let device = rig.frontDevice
        // One entry per size (the camera lists several pixel/colour variants).
        var bySize: [String: AVCaptureDevice.Format] = [:]
        for f in rig.frontFormats {
            let d = CMVideoFormatDescriptionGetDimensions(f.formatDescription)
            guard max(d.width, d.height) <= 1920 else { continue }   // keep processing cost sane
            let k = "\(d.width)x\(d.height)"
            if let old = bySize[k], old.videoFieldOfView >= f.videoFieldOfView { continue }
            bySize[k] = f
        }
        let formats = bySize.values.sorted {
            CMVideoFormatDescriptionGetDimensions($0.formatDescription).width
                < CMVideoFormatDescriptionGetDimensions($1.formatDescription).width
        }

        func aspect(_ w: Int, _ h: Int) -> String {
            func gcd(_ a: Int, _ b: Int) -> Int { b == 0 ? a : gcd(b, a % b) }
            let g = max(1, gcd(w, h)); return "\(w / g):\(h / g)"
        }
        func round1(_ v: Double) -> Double { (v * 10).rounded() / 10 }

        var options: [CameraViewReport.Option] = []
        for f in formats {
            let d = CMVideoFormatDescriptionGetDimensions(f.formatDescription)
            let w = Int(d.width), h = Int(d.height)
            let long = Double(max(w, h)), short = Double(min(w, h))
            let longFov = Double(f.videoFieldOfView)
            let shortFov = 2 * atan(tan(longFov * .pi / 360) * short / long) * 180 / .pi
            options.append(.init(format: "\(w)x\(h)@30", widthPx: w, heightPx: h, fps: 30, aspect: aspect(w, h),
                                 fovPortraitVerticalDeg: round1(longFov), fovPortraitHorizontalDeg: round1(shortFov),
                                 deviceType: device?.deviceType.rawValue))
        }

        // Standard = the format the rig starts with (16:9 near 1280 wide).
        let current = device.map { CameraRig.describe($0.activeFormat) }
        let standardIndex = options.firstIndex { $0.format == current }
            ?? options.firstIndex { $0.aspect == "16:9" && $0.widthPx == 1280 }
            ?? (options.isEmpty ? nil : 0)
        func key(_ i: Int) -> (Double, Double, Int) {
            let o = options[i]
            return (o.fovPortraitHorizontalDeg ?? 0, o.fovPortraitVerticalDeg ?? 0, -(o.widthPx * o.heightPx))
        }
        let widestIndex = options.indices.max { key($0) < key($1) }
        var widerFormat = false
        if let s = standardIndex, let w = widestIndex, s != w {
            widerFormat = key(w).0 > key(s).0 + 1 || key(w).1 > key(s).1 + 1
        }
        let zoomMin = device.map { Double($0.minAvailableVideoZoomFactor) }
        let zoomMax = device.map { Double($0.maxAvailableVideoZoomFactor) }
        let zoomDefault = device.map { min(max(1, Double($0.minAvailableVideoZoomFactor)), Double($0.maxAvailableVideoZoomFactor)) }
        let widerZoom = (zoomMin ?? 1) < (zoomDefault ?? 1) - 0.01
        let available = widerFormat || widerZoom
        let wideIndex = widerFormat ? widestIndex : standardIndex

        let report = CameraViewReport(
            options: options,
            fovSource: device == nil ? "aspect_ratio_estimate" : "capture_device",
            zoomMin: zoomMin, zoomMax: zoomMax, zoomDefault: zoomDefault,
            standardView: standardIndex.map { options[$0].format } ?? "none",
            widestView: available ? wideIndex.map { options[$0].format + String(format: " zoom %.2f", zoomMin ?? 1) } : nil,
            wideViewZoom: available ? zoomMin : nil,
            wideViewAvailable: available)
        return ViewOptions(report: report,
                           standard: standardIndex.map { formats[$0] },
                           widest: available ? wideIndex.map { formats[$0] } : nil)
    }

    private func updateRunState() {
        let shouldRun = (previewUsers > 0 || tripActive) && Self.isSupported && !heatStopped && !suspended
        if shouldRun && !isRunning {
            errorMessage = nil
            rig.start()
            isRunning = true
            scheduleLockReapply()
        } else if !shouldRun && isRunning {
            rig.stop()
            isRunning = false
        }
    }

    /// Camera-free trips: keep both cameras off until the trip ends.
    @MainActor
    func setSuspended(_ on: Bool) {
        guard on != suspended else { return }
        suspended = on
        updateRunState()
    }

    /// Critical heat: stop both cameras (and with them any clip recording).
    /// Driver rows keep being written (not_detected) so the file stays continuous.
    @MainActor
    func setHeatStopped(_ stopped: Bool) {
        guard stopped != heatStopped else { return }
        heatStopped = stopped
        errorMessage = stopped ? "Cameras off: the phone is critically hot. GPS and motion keep logging." : nil
        updateRunState()
    }

    // MARK: - Front frames (processing queue)

    private func handleFront(_ sb: CMSampleBuffer, uptime t: TimeInterval) {
        guard let pb = CMSampleBufferGetImageBuffer(sb) else { return }
        clipSink?.append(pb, uptime: t, stream: .driver)
        maybeRunVision(pb, uptime: t)

        // Face analysis at ~15 Hz; other frames only feed Vision and the clip buffer.
        guard t - lastFaceAnalysis >= 1.0 / faceHz - 0.005 else { return }
        lastFaceAnalysis = t
        let tMs = SharedClock.ms(fromUptime: t)
        let openEAR = appliedCalibration.faceBaseline?.eyeAspectOpen ?? FaceAnalyzer.defaultOpenEAR
        let out = faceAnalyzer.analyze(pb, orientation: rig.frontOrientation, openEAR: openEAR,
                                       horizontalFovDeg: CameraRig.portraitHorizontalFov(rig.frontDevice))
        var s = out.sample
        s.rawEAR = out.rawEAR
        addLighting(&s)

        rollWindowIfNeeded(tMs)
        if let a = s.ambient { ambientAvg = ambientAvg.map { $0 * 0.9 + a * 0.1 } ?? a }

        var eyesClosedNow = false
        var belowNow = false
        var yawningNow = false
        if let l = s.leftOpen, let r = s.rightOpen, let jaw = s.jawOpen {
            // Both eyes must be below the threshold (max of the two), so a wink
            // or a one-sided glitch does not count.
            let open = max(l, r)
            if let ended = eyeState.update(enter: open < config.eyeThreshold,
                                           exit: open > config.eyeThreshold + config.eyeHysteresis,
                                           tMs: tMs) {
                if ended >= config.blinkMinMs && ended < config.eyeClosedMinMs {
                    window?.blinks += 1
                    blinkTotal += 1
                }
            }
            belowNow = eyeState.activeSince != nil
            eyesClosedNow = belowNow && eyeState.activeDuration(at: tMs) >= config.eyeClosedMinMs

            _ = yawnState.update(enter: jaw > config.yawnThreshold,
                                 exit: jaw < config.yawnThreshold - config.yawnHysteresis,
                                 tMs: tMs)
            yawningNow = yawnState.activeSince != nil && yawnState.activeDuration(at: tMs) >= config.yawnMinMs
            lastFaceUptime = t
        } else if t - lastFaceUptime > Double(config.dropoutHoldSec) {
            // Only forget an eyes-closed run or yawn after a long loss of the face;
            // short flicker (e.g. a streetlight) keeps the run going.
            eyeState.reset()
            yawnState.reset()
        }

        window?.add(s, eyesClosedNow: eyesClosedNow, yawningNow: yawningNow)
        calibrator?.add(frame: s, uptime: t)

        if t - lastLivePublish >= 1.0 / 15 - 0.005 {
            lastLivePublish = t
            var st = DriverLiveState()
            st.faceTracked = s.faceTracked
            st.leftOpenness = s.leftOpen
            st.rightOpenness = s.rightOpen
            st.belowThreshold = belowNow
            st.eyesClosed = eyesClosedNow
            st.blinkTotal = blinkTotal
            st.headPitch = s.headPitch
            st.headYaw = s.headYaw
            st.headRoll = s.headRoll
            st.jawOpen = s.jawOpen
            st.yawning = yawningNow
            st.faceDistance = s.faceDistance
            st.ambient = s.ambient
            st.lowLight = isLowLight
            st.fps = lastWindowFrames
            st.visionFresh = t - latestVision.uptime < 1.0
            if st.visionFresh {
                st.hands = latestVision.hands
                st.faceBox = latestVision.faceBox
                st.beltScore = latestVision.beltScores.map { max($0.a, $0.b) }
                st.phoneInHand = latestVision.phoneInHand
            }
            st.assumedWheel = calibrator?.liveWheel() ?? appliedCalibration.wheelRect
            let cal = calibrator?.status
            DispatchQueue.main.async {
                self.live = st
                if let cal, self.isCalibrating { self.calibrationStatus = cal }
            }
        }
    }

    // MARK: - Per-frame helpers (processing queue)

    private var isLowLight: Bool { (ambientAvg ?? .infinity) < config.lowLightAmbient }

    /// Light level from the front camera's own exposure (ARKit's light estimate is
    /// not available): EV100 = log2(N²/t) - log2(ISO/100), mapped so that
    /// ~1000 ≈ a well-lit room, like ARKit's ambientIntensity.
    private func addLighting(_ s: inout FrameSample) {
        guard let d = rig.frontDevice else { return }
        let t = d.exposureDuration.seconds, iso = Double(d.iso), n = Double(d.lensAperture)
        guard t > 0, iso > 0, n > 0 else { return }
        let ev100 = log2(n * n / t) - log2(iso / 100)
        s.ev100 = ev100
        s.ambient = 1000 * pow(2, ev100 - 7.7)
        s.exposureDuration = t
        s.exposureOffset = Double(d.exposureTargetOffset)
        s.colorTemperature = Double(d.temperatureAndTintValues(for: d.deviceWhiteBalanceGains).temperature)
    }

    private func rollWindowIfNeeded(_ tMs: Int64) {
        var start = tMs - (tMs % 1000)
        if let next = nextEmitMs, start < next { start = next }   // late frame for a second already written
        if let w = window, w.startMs == start { return }
        if nextEmitMs != nil {
            emitThrough(start)
        } else if let w = window {
            lastWindowFrames = w.frames
        }
        window = DriverWindow(startMs: start)
        config = DriverThresholds.current()   // settings changes apply within a second
    }

    /// Write every second before `endExclusive` that has not been written yet.
    /// Seconds with no camera frames get an empty window (→ not_detected).
    private func emitThrough(_ endExclusive: Int64) {
        guard var next = nextEmitMs else { return }
        var written = 0
        while next < endExclusive && written < 6 * 3600 {
            if let w = window, w.startMs == next {
                lastWindowFrames = w.frames
                writer?.writeRow(w.csvRow(tripId: tripId, gate: gate, smoother: &smoother))
                window = nil
            } else {
                writer?.writeRow(DriverWindow(startMs: next).csvRow(tripId: tripId, gate: gate, smoother: &smoother))
            }
            next += 1000
            written += 1
        }
        nextEmitMs = max(next, endExclusive)
    }

    private func maybeRunVision(_ pixelBuffer: CVPixelBuffer, uptime: TimeInterval) {
        guard !visionInFlight, uptime - lastVisionUptime >= 1.0 / config.handHz else { return }
        visionInFlight = true
        lastVisionUptime = uptime

        let calibrating = calibrator != nil
        let runClassifier = (writer != nil || calibrating) && uptime - lastClassifierUptime >= 0.5
        if runClassifier { lastClassifierUptime = uptime }
        // In the dark, accept weaker hand detections.
        let minConf = config.handConfidence(lowLight: isLowLight)
        let previewWidth: CGFloat? = wantPreviewFrames ? 360 : nil
        let orientation = rig.frontOrientation

        visionQueue.async { [weak self] in
            guard let self else { return }
            let (result, image) = self.detectors.run(pixelBuffer,
                                                     uptime: uptime,
                                                     minHandConfidence: minConf,
                                                     runClassifier: runClassifier,
                                                     classifierSelfTest: calibrating,
                                                     previewWidth: previewWidth,
                                                     orientation: orientation)
            self.processingQueue.async {
                self.visionInFlight = false
                self.latestVision = result
                self.window?.addVision(result, gate: self.gate)
                self.calibrator?.add(vision: result)
            }
            if let image {
                let ui = UIImage(cgImage: image)
                DispatchQueue.main.async { self.previewImage = ui }
            }
        }
    }
}

/// Main-thread state is only touched on main; everything else on processingQueue/visionQueue.
extension DriverCameraLogger: @unchecked Sendable {}
