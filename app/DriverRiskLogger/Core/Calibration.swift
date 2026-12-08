// Copyright (c) 2026 Tanmai Potluri
// SPDX-License-Identifier: Apache-2.0

import Foundation
import CoreGraphics

enum SignalStatus: String, Codable {
    case calibrated
    case notCalibrated = "not_calibrated"
    /// Failed, and the cabin was too dark during calibration. Logged as
    /// not_calibrated in driver.csv like any other failure.
    case lowLight = "low_light"
}

/// Which front-camera view the session runs with.
enum CameraViewMode: String, Codable {
    /// The default face-tracking format (30 fps), default zoom.
    case standard
    /// The widest format the phone offers for face tracking, at minimum zoom.
    case wide
}

/// What the front camera offers, and what the wide-view step did.
/// Written to metadata.json as calibration.camera.
struct CameraViewReport: Codable {
    struct Option: Codable {
        var format: String               // e.g. "1280x720@30"
        var widthPx: Int
        var heightPx: Int
        var fps: Int
        var aspect: String               // e.g. "16:9"
        /// Field of view with the phone upright (portrait). nil if the phone does not report it.
        var fovPortraitVerticalDeg: Double?
        var fovPortraitHorizontalDeg: Double?
        var deviceType: String?
    }

    var options: [Option]
    /// "capture_device" when the FOVs come from the camera, otherwise "aspect_ratio_estimate".
    var fovSource: String
    var zoomMin: Double?
    var zoomMax: Double?
    var zoomDefault: Double?
    var standardView: String
    /// Format + zoom used for the wide view, or nil if no wider view exists.
    var widestView: String?
    var wideViewZoom: Double?
    var wideViewAvailable: Bool
    var wideViewTried = false
    var standardViewResult: [String: String]?
    var wideViewResult: [String: String]?
    var faceWorseAtWide: Bool?
    /// "standard" or "wide": the view the trip runs with.
    var selectedView = CameraViewMode.standard
    /// "default" (no wide step), "auto" (wide view adopted), or "driver" (picked on the result screen).
    var selectedBy = "default"
}

struct SignalResult: Codable, Equatable {
    var status: SignalStatus
    var detail: String
    /// Seconds into calibration at which the signal locked (calibrated only).
    var lockedAfterS: Double?
    /// The lock happened under the relaxed low-light rules.
    var lockedInLowLight: Bool?
    var isCalibrated: Bool { status == .calibrated }

    static func ok(_ detail: String, lockedAfterS: Double? = nil, lowLight: Bool? = nil) -> SignalResult {
        SignalResult(status: .calibrated, detail: detail, lockedAfterS: lockedAfterS, lockedInLowLight: lowLight)
    }
    static func failed(_ detail: String) -> SignalResult { SignalResult(status: .notCalibrated, detail: detail) }
    static func lowLight(_ detail: String) -> SignalResult { SignalResult(status: .lowLight, detail: detail) }
}

/// Outcome of the pre-trip calibration. Written to metadata.json as the
/// "calibration" block, and used during the trip to decide which driver.csv
/// signals are logged and which are written as not_calibrated.
/// A signal that is calibrated here stays calibrated for the whole trip.
struct CalibrationResult: Codable {
    struct FaceBaseline: Codable {
        var headPitchDeg: Double
        var headYawDeg: Double
        var headRollDeg: Double
        var distanceM: Double
        /// The driver's open-eye aspect ratio; eye openness 1.0 = this value.
        var eyeAspectOpen: Double?
    }

    /// Lighting while calibration ran, and the camera lock applied afterwards.
    struct Lighting: Codable {
        var lowLight: Bool
        var lowLightThresholdAmbient: Double
        /// Share of camera frames whose ambient intensity was below the threshold.
        var lowLightShare: Double
        var ambientIntensityMean: Double?
        var ambientIntensityMin: Double?
        var ambientIntensityMax: Double?
        var colorTemperatureKMean: Double?
        /// ARKit camera exposure (shutter) time, seconds.
        var exposureDurationSMean: Double?
        /// ARKit camera exposure offset, EV.
        var exposureOffsetEvMean: Double?
        var screenBrightnessRaised: Bool = false
        var exposureLocked: Bool = false
        var whiteBalanceLocked: Bool = false
        var lockedExposureDurationS: Double?
        var lockedIso: Double?
        var lockedWhiteBalanceGains: [Double]?
        var lockError: String?
        /// Scene exposure value at ISO 100 (higher = brighter), from the front camera.
        var ev100Mean: Double?
    }

    var ran: Bool
    var calibrationTime: String?
    var calibrationTimeMs: Int64?
    var durationS: Double
    var lockSeconds: Double?
    var face: SignalResult
    var hands: SignalResult
    var seatBelt: SignalResult
    var phoneInHand: SignalResult
    /// Learned steering-wheel region [x, y, width, height], normalized 0...1 in
    /// the upright, NON-mirrored camera image, origin top-left.
    var wheelRegion: [Double]?
    /// Which diagonal the belt strap runs along in the image (0 or 1).
    var seatBeltDiagonal: Int?
    /// Score the strap must reach during the trip to count as present.
    var seatBeltTripThreshold: Double?
    var faceBaseline: FaceBaseline?
    var lighting: Lighting?
    /// Raw shares from this pass, used to compare views.
    var stats: PassStats?
    var camera: CameraViewReport?

    struct PassStats: Codable {
        var frames: Int
        var faceShare: Double
        var visionRuns: Int
        var bothHandsShare: Double
    }

    var statusMap: [String: String] {
        ["face": face.status.rawValue, "hands": hands.status.rawValue,
         "seat_belt": seatBelt.status.rawValue, "phone_in_hand": phoneInHand.status.rawValue]
    }

    static let notRun = CalibrationResult(
        ran: false, calibrationTime: nil, calibrationTimeMs: nil, durationS: 0, lockSeconds: nil,
        face: .failed("calibration not run"),
        hands: .failed("calibration not run"),
        seatBelt: .failed("calibration not run"),
        phoneInHand: .failed("calibration not run"),
        wheelRegion: nil, seatBeltDiagonal: nil, seatBeltTripThreshold: nil, faceBaseline: nil, lighting: nil,
        stats: nil, camera: nil
    )

    var wheelRect: CGRect? {
        guard let a = wheelRegion, a.count == 4 else { return nil }
        return CGRect(x: a[0], y: a[1], width: a[2], height: a[3])
    }

    var signals: [(name: String, result: SignalResult)] {
        [("Face tracking", face), ("Hands", hands), ("Seat belt", seatBelt), ("Phone-in-hand", phoneInHand)]
    }

    var anyLowLight: Bool { signals.contains { $0.result.status == .lowLight } }
}

enum CalibrationSignal: String, CaseIterable {
    case face, hands, seatBelt, phone
}

/// Live calibration progress shown on the calibration screen.
struct CalibrationLiveStatus: Equatable {
    var elapsedS = 0.0
    var locked: [CalibrationSignal: Double] = [:]   // signal → seconds into calibration
    var lowLightNow = false
    var lowLightSeen = false
    var allLocked: Bool { locked.count == CalibrationSignal.allCases.count }
}

/// Collects samples during calibration (processing queue only).
///
/// Each signal is checked over a sliding window of `lockSeconds` (default 2 s).
/// The first time a window passes, the signal LOCKS as calibrated and stays
/// calibrated, whatever happens later (a streetlight sweeping across the face,
/// a hand briefly lost). In low light the pass rules are relaxed.
struct CalibrationAccumulator {
    struct Rules {
        var lockSeconds: Double
        var minBeltScore: Double
        var lowLightAmbient: Double
        var visionHz: Double
    }

    private struct F {
        var t: TimeInterval
        var tracked: Bool
        var pitch: Double?, yaw: Double?, roll: Double?, distance: Double?
        var ambient: Double?, colorTemp: Double?, exposure: Double?, exposureOffset: Double?
        var ev100: Double?, rawEAR: Double?
    }
    private struct V {
        var t: TimeInterval
        var handsOK: Bool
        var left: CGPoint?, right: CGPoint?
        var belt: BeltScores?
        var phoneRan: Bool
        var phoneError: String?
    }
    private struct Lock {
        var atS: Double
        var lowLight: Bool
        var detail: String
    }

    let rules: Rules
    let startDate = Date()
    private var startUptime: TimeInterval?
    private var frames: [F] = []
    private var visions: [V] = []
    private var locks: [CalibrationSignal: Lock] = [:]
    private var lastEval: TimeInterval = 0

    // Learned at lock time
    private var beltDiagonal: Int?
    private var beltThreshold: Double?
    private var baseline: CalibrationResult.FaceBaseline?

    init(rules: Rules) { self.rules = rules }

    // MARK: Input

    mutating func add(frame s: FrameSample, uptime t: TimeInterval) {
        if startUptime == nil { startUptime = t }
        frames.append(F(t: t, tracked: s.faceTracked, pitch: s.headPitch, yaw: s.headYaw, roll: s.headRoll,
                        distance: s.faceDistance, ambient: s.ambient, colorTemp: s.colorTemperature,
                        exposure: s.exposureDuration, exposureOffset: s.exposureOffset,
                        ev100: s.ev100, rawEAR: s.rawEAR))
        if t - lastEval >= 0.2 { evaluate(now: t) }
    }

    mutating func add(vision v: VisionResult) {
        if startUptime == nil { startUptime = v.uptime }
        visions.append(V(t: v.uptime, handsOK: v.handsOK,
                         left: v.hands.left.map { CGPoint(x: $0.x, y: $0.y) },
                         right: v.hands.right.map { CGPoint(x: $0.x, y: $0.y) },
                         belt: v.beltScores, phoneRan: v.phoneRan, phoneError: v.phoneError))
    }

    // MARK: Live state

    /// Ambient light is below the low-light threshold over the last lock window.
    func isLowLightNow() -> Bool {
        guard let now = frames.last?.t else { return false }
        return Self.isLow(frames.filter { $0.t >= now - rules.lockSeconds }, rules.lowLightAmbient)
    }

    var status: CalibrationLiveStatus {
        var st = CalibrationLiveStatus()
        if let s = startUptime, let last = frames.last?.t { st.elapsedS = last - s }
        st.locked = locks.mapValues(\.atS)
        st.lowLightNow = isLowLightNow()
        st.lowLightSeen = lowLightShare >= 0.5 || st.lowLightNow
        return st
    }

    /// Wheel region implied by the hand positions seen so far.
    func liveWheel() -> CGRect? { Self.wheelRegion(from: handPoints) }

    private var handPoints: [CGPoint] { visions.flatMap { [$0.left, $0.right].compactMap { $0 } } }

    private var lowLightShare: Double {
        let lit = frames.compactMap(\.ambient)
        guard !lit.isEmpty else { return 0 }
        return Double(lit.filter { $0 < rules.lowLightAmbient }.count) / Double(lit.count)
    }

    // MARK: Locking

    private mutating func evaluate(now: TimeInterval) {
        lastEval = now
        guard let start = startUptime, now - start >= rules.lockSeconds - 0.05 else { return }
        let from = now - rules.lockSeconds
        let fw = frames.filter { $0.t >= from }
        let vw = visions.filter { $0.t >= from }
        let low = Self.isLow(fw, rules.lowLightAmbient)
        let at = ((now - start) * 10).rounded() / 10
        let tag = low ? " (low-light rules)" : ""

        // Face: found in most frames of the window, head steady.
        if locks[.face] == nil, fw.count >= Int(10 * rules.lockSeconds) {
            let tracked = fw.filter(\.tracked)
            let share = Double(tracked.count) / Double(fw.count)
            let spread = max(Self.std(tracked.compactMap(\.pitch)), Self.std(tracked.compactMap(\.yaw)))
            if share >= (low ? 0.6 : 0.8) && spread <= (low ? 8 : 6) {
                locks[.face] = Lock(atS: at, lowLight: low, detail: String(
                    format: "locked after %.1f s: face in %@ of frames, head steady (±%.0f°)%@", at, pct(share), spread, tag))
                func r(_ v: Double, _ k: Double) -> Double { (v * k).rounded() / k }
                baseline = .init(headPitchDeg: r(Self.mean(tracked.compactMap(\.pitch)), 10),
                                 headYawDeg: r(Self.mean(tracked.compactMap(\.yaw)), 10),
                                 headRollDeg: r(Self.mean(tracked.compactMap(\.roll)), 10),
                                 distanceM: r(Self.mean(tracked.compactMap(\.distance)), 100),
                                 eyeAspectOpen: Self.openEAR(tracked.compactMap(\.rawEAR)))
            }
        }

        // Hands: both visible in most Vision runs of the window.
        let minRuns = max(3, Int(rules.visionHz * rules.lockSeconds * 0.5))
        if locks[.hands] == nil {
            let ok = vw.filter(\.handsOK)
            if ok.count >= minRuns {
                let both = Double(ok.filter { $0.left != nil && $0.right != nil }.count) / Double(ok.count)
                if both >= (low ? 0.4 : 0.6) {
                    locks[.hands] = Lock(atS: at, lowLight: low, detail: String(
                        format: "locked after %.1f s: both hands visible in %@ of samples%@", at, pct(both), tag))
                }
            }
        }

        // Seat belt: diagonal strap below the face in most samples of the window.
        if locks[.seatBelt] == nil {
            let scores = vw.compactMap(\.belt)
            if scores.count >= minRuns {
                let need = rules.minBeltScore * (low ? 0.8 : 1)
                let share = Double(scores.filter { max($0.a, $0.b) >= need }.count) / Double(scores.count)
                if share >= 0.6 {
                    let d = Self.mean(scores.map(\.a)) >= Self.mean(scores.map(\.b)) ? 0 : 1
                    let median = Self.median(scores.map { d == 0 ? $0.a : $0.b })
                    beltDiagonal = d
                    beltThreshold = max(need * 0.9, median * 0.75)
                    locks[.seatBelt] = Lock(atS: at, lowLight: low, detail: String(
                        format: "locked after %.1f s: strap seen in %@ of samples (score %.2f)%@", at, pct(share), median, tag))
                }
            }
        }

        // Phone-in-hand: the detector ran several times in the window with no errors.
        if locks[.phone] == nil {
            let runs = vw.filter(\.phoneRan)
            if runs.count >= 3 && !vw.contains(where: { $0.phoneError != nil }) {
                locks[.phone] = Lock(atS: at, lowLight: low, detail: String(
                    format: "locked after %.1f s: detector ran %d times without errors", at, runs.count))
            }
        }
    }

    // MARK: Result

    mutating func finish(durationS: Double) -> CalibrationResult {
        if let last = frames.last?.t { evaluate(now: last) }
        let lowLight = lowLightShare >= 0.5 || isLowLightNow()

        func result(_ sig: CalibrationSignal, failure: String) -> SignalResult {
            if let l = locks[sig] { return .ok(l.detail, lockedAfterS: l.atS, lowLight: l.lowLight) }
            return lowLight ? .lowLight("too dark: " + failure) : .failed(failure)
        }

        // Failure reasons use the whole calibration, so they explain what went wrong.
        let tracked = frames.filter(\.tracked)
        let faceShare = frames.isEmpty ? 0 : Double(tracked.count) / Double(frames.count)
        let spread = max(Self.std(tracked.compactMap(\.pitch)), Self.std(tracked.compactMap(\.yaw)))
        let faceWhy: String
        if frames.count < 20 { faceWhy = "camera delivered too few frames (\(frames.count))" }
        else if faceShare < 0.6 { faceWhy = "face found in only \(pct(faceShare)) of frames" }
        else { faceWhy = String(format: "face never steady for %.0f s (head moved ±%.0f°)", rules.lockSeconds, spread) }

        let ok = visions.filter(\.handsOK)
        let both = ok.isEmpty ? 0 : Double(ok.filter { $0.left != nil && $0.right != nil }.count) / Double(ok.count)
        let wheel = Self.wheelRegion(from: handPoints)
        let handsWhy = ok.count < 3
            ? "hand detector ran only \(ok.count) times (errors: \(visions.count - ok.count))"
            : "both hands visible in only \(pct(both)) of samples"
        var hands = result(.hands, failure: handsWhy)
        if hands.isCalibrated && wheel == nil { hands = .failed("could not learn a wheel region") }

        let scores = visions.compactMap(\.belt)
        let beltWhy: String
        if scores.count < 3 {
            beltWhy = "chest area not visible (face needed to locate it; \(scores.count) usable samples)"
        } else {
            let best = Self.median(scores.map { max($0.a, $0.b) })
            beltWhy = String(format: "strap not seen steadily (score %.2f, need %.2f)", best, rules.minBeltScore)
        }

        let errors = visions.compactMap(\.phoneError)
        let phoneRuns = visions.filter(\.phoneRan).count
        let phoneWhy = errors.isEmpty ? "detector ran only \(phoneRuns) times"
                                      : "detector error: \(errors.last ?? "unknown")"
        // A detector error is never a lighting problem.
        let phone = locks[.phone].map { SignalResult.ok($0.detail, lockedAfterS: $0.atS, lowLight: $0.lowLight) }
            ?? (errors.isEmpty ? result(.phone, failure: phoneWhy) : .failed(phoneWhy))

        let face = result(.face, failure: faceWhy)
        let belt = result(.seatBelt, failure: beltWhy)

        return CalibrationResult(
            ran: true,
            calibrationTime: TripMetadata.iso(startDate),
            calibrationTimeMs: SharedClock.ms(from: startDate),
            durationS: (durationS * 10).rounded() / 10,
            lockSeconds: rules.lockSeconds,
            face: face,
            hands: hands,
            seatBelt: belt,
            phoneInHand: phone,
            wheelRegion: hands.isCalibrated ? wheel.map {
                [$0.minX, $0.minY, $0.width, $0.height].map { (Double($0) * 1000).rounded() / 1000 }
            } : nil,
            seatBeltDiagonal: belt.isCalibrated ? beltDiagonal : nil,
            seatBeltTripThreshold: belt.isCalibrated ? beltThreshold.map { ($0 * 1000).rounded() / 1000 } : nil,
            faceBaseline: face.isCalibrated ? baseline : nil,
            lighting: lighting(lowLight: lowLight),
            stats: .init(frames: frames.count, faceShare: (faceShare * 100).rounded() / 100,
                         visionRuns: ok.count, bothHandsShare: (both * 100).rounded() / 100),
            camera: nil
        )
    }

    private func lighting(lowLight: Bool) -> CalibrationResult.Lighting {
        let amb = frames.compactMap(\.ambient)
        func r(_ v: Double?, _ digits: Double) -> Double? { v.map { ($0 * digits).rounded() / digits } }
        func m(_ a: [Double]) -> Double? { a.isEmpty ? nil : Self.mean(a) }
        return .init(
            lowLight: lowLight,
            lowLightThresholdAmbient: rules.lowLightAmbient,
            lowLightShare: (lowLightShare * 100).rounded() / 100,
            ambientIntensityMean: r(m(amb), 1),
            ambientIntensityMin: r(amb.min(), 1),
            ambientIntensityMax: r(amb.max(), 1),
            colorTemperatureKMean: r(m(frames.compactMap(\.colorTemp)), 1),
            exposureDurationSMean: r(m(frames.compactMap(\.exposure)), 100000),
            exposureOffsetEvMean: r(m(frames.compactMap(\.exposureOffset)), 100),
            ev100Mean: r(m(frames.compactMap(\.ev100)), 10)
        )
    }

    // MARK: helpers

    private static func isLow(_ fw: [F], _ threshold: Double) -> Bool {
        let a = fw.compactMap(\.ambient)
        return !a.isEmpty && mean(a) < threshold
    }

    /// Box around the central 80% of hand positions, padded so a hand moving
    /// around the rim still counts as on the wheel.
    static func wheelRegion(from pts: [CGPoint]) -> CGRect? {
        guard pts.count >= 6 else { return nil }
        let xs = pts.map { Double($0.x) }.sorted()
        let ys = pts.map { Double($0.y) }.sorted()
        func pctl(_ a: [Double], _ p: Double) -> Double { a[Int((Double(a.count - 1) * p).rounded())] }
        var minX = pctl(xs, 0.1) - 0.07, maxX = pctl(xs, 0.9) + 0.07
        var minY = pctl(ys, 0.1) - 0.08, maxY = pctl(ys, 0.9) + 0.08
        if maxX - minX < 0.25 { let c = (minX + maxX) / 2; minX = c - 0.125; maxX = c + 0.125 }
        if maxY - minY < 0.2 { let c = (minY + maxY) / 2; minY = c - 0.1; maxY = c + 0.1 }
        minX = max(0, minX); minY = max(0, minY); maxX = min(1, maxX); maxY = min(1, maxY)
        guard maxX > minX, maxY > minY else { return nil }
        return CGRect(x: minX, y: minY, width: maxX - minX, height: maxY - minY)
    }

    /// Open-eye aspect ratio: 80th percentile of the window, so blinks do not pull it down.
    static func openEAR(_ a: [Double]) -> Double? {
        guard a.count >= 5 else { return nil }
        let s = a.sorted()
        return (s[Int(Double(s.count - 1) * 0.8)] * 1000).rounded() / 1000
    }

    static func mean(_ a: [Double]) -> Double { a.isEmpty ? 0 : a.reduce(0, +) / Double(a.count) }

    static func std(_ a: [Double]) -> Double {
        guard a.count > 1 else { return 0 }
        let m = mean(a)
        return (a.reduce(0) { $0 + ($1 - m) * ($1 - m) } / Double(a.count)).squareRoot()
    }

    static func median(_ a: [Double]) -> Double {
        guard !a.isEmpty else { return 0 }
        let s = a.sorted()
        return s[s.count / 2]
    }
}

private func pct(_ v: Double) -> String { "\(Int((v * 100).rounded()))%" }
