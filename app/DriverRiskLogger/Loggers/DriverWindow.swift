// Copyright (c) 2026 Tanmai Potluri
// SPDX-License-Identifier: Apache-2.0

import Foundation
import CoreGraphics

/// Values pulled from one ARKit camera frame.
struct FrameSample {
    var leftOpen: Double?      // 0 = closed, 1 = open  (1 - eyeBlinkLeft)
    var rightOpen: Double?
    var jawOpen: Double?
    var headPitch: Double?     // degrees, + = chin up
    var headYaw: Double?       // degrees, + = turned to driver's right
    var headRoll: Double?      // degrees
    var gazeYaw: Double?       // degrees, relative to the head
    var gazePitch: Double?
    var faceDistance: Double?  // metres from camera
    var ambient: Double?       // ARKit ambient light estimate (~1000 = well lit)
    var colorTemperature: Double?  // ARKit ambient colour temperature, kelvin
    var exposureDuration: Double?  // camera exposure time, seconds
    var exposureOffset: Double?    // camera exposure offset, EV
    var ev100: Double?             // scene exposure value (ISO 100)
    var rawEAR: Double?            // eye aspect ratio before scaling (calibration uses it)

    var faceTracked: Bool { leftOpen != nil }
}

/// Tracks "has this condition held continuously, and for how long".
/// Used for eyes-closed runs and yawns.
struct SustainedState {
    private(set) var activeSince: Int64?

    /// Returns the duration (ms) of an episode that just ended, if one did.
    mutating func update(enter: Bool, exit: Bool, tMs: Int64) -> Int64? {
        if let start = activeSince {
            if exit {
                activeSince = nil
                return tMs - start
            }
            return nil
        }
        if enter { activeSince = tMs }
        return nil
    }

    mutating func reset() { activeSince = nil }

    func activeDuration(at tMs: Int64) -> Int64 {
        guard let s = activeSince else { return 0 }
        return tMs - s
    }
}

/// Which driver.csv signals passed calibration, plus what was learned.
struct SignalGate {
    var face: Bool
    var hands: Bool
    var seatBelt: Bool
    var phone: Bool
    var wheel: CGRect?
    var beltDiagonal: Int
    var beltThreshold: Double

    init(_ c: CalibrationResult) {
        face = c.face.isCalibrated
        hands = c.hands.isCalibrated && c.wheelRect != nil
        seatBelt = c.seatBelt.isCalibrated && c.seatBeltDiagonal != nil && c.seatBeltTripThreshold != nil
        phone = c.phoneInHand.isCalibrated
        wheel = c.wheelRect
        beltDiagonal = c.seatBeltDiagonal ?? 0
        beltThreshold = c.seatBeltTripThreshold ?? 1
    }
}

/// Holds the last known value of one signal across short dropouts.
/// Missing for fewer than `hold` seconds in a row → last value, flagged low_confidence.
/// Missing for `hold` seconds or more → not_detected.
struct HeldSignal {
    private(set) var last: [String]?
    private(set) var missingRun = 0

    enum Outcome { case fresh([String]), held([String]), gone }

    mutating func resolve(_ fresh: [String]?, hold: Int) -> Outcome {
        if let fresh {
            last = fresh
            missingRun = 0
            return .fresh(fresh)
        }
        missingRun += 1
        if let last, missingRun < hold { return .held(last) }
        return .gone
    }
}

/// Per-trip smoothing state for driver.csv (processing queue only).
struct DriverSmoother {
    var hold: Int = 3
    var face = HeldSignal()
    var handDetector = HeldSignal()
    var leftHand = HeldSignal()
    var rightHand = HeldSignal()
    var belt = HeldSignal()
    var phone = HeldSignal()
}

/// Summarizes every camera frame and Vision pass in one 1-second window into
/// one driver.csv row.
///
/// Cell values:
/// - "not_calibrated": the signal failed (or skipped) pre-trip calibration. Every row.
/// - "not_detected":   calibrated, but the detector produced nothing for
///                     `hold` (default 3) seconds in a row.
/// - otherwise the value (flags are 1/0). Shorter dropouts repeat the last
///   known value and name the signal in low_confidence_signals.
struct DriverWindow {
    static let notCalibrated = "not_calibrated"
    static let notDetected = "not_detected"

    let startMs: Int64
    var frames = 0
    var faceFrames = 0
    var sumLeft = 0.0, sumRight = 0.0
    var sumGazeYaw = 0.0, sumGazePitch = 0.0
    var sumPitch = 0.0, sumYaw = 0.0, sumRoll = 0.0
    var sumDistance = 0.0
    var sumAmbient = 0.0, ambientCount = 0
    var gazeCount = 0
    var eyesClosed = false
    var yawn = false
    var blinks = 0

    var handSamples = 0          // hand-pose runs that succeeded
    var leftHits = 0, rightHits = 0
    var sumLX = 0.0, sumLY = 0.0, sumRX = 0.0, sumRY = 0.0

    var beltSamples = 0, beltHits = 0
    var phoneSamples = 0, phoneHits = 0

    init(startMs: Int64) { self.startMs = startMs }

    mutating func add(_ s: FrameSample, eyesClosedNow: Bool, yawningNow: Bool) {
        frames += 1
        if let a = s.ambient { sumAmbient += a; ambientCount += 1 }
        guard let l = s.leftOpen, let r = s.rightOpen else { return }
        faceFrames += 1
        sumLeft += l
        sumRight += r
        if let gy = s.gazeYaw, let gp = s.gazePitch { sumGazeYaw += gy; sumGazePitch += gp; gazeCount += 1 }
        sumPitch += s.headPitch ?? 0
        sumYaw += s.headYaw ?? 0
        sumRoll += s.headRoll ?? 0
        sumDistance += s.faceDistance ?? 0
        if eyesClosedNow { eyesClosed = true }
        if yawningNow { yawn = true }
    }

    mutating func addVision(_ v: VisionResult, gate: SignalGate) {
        if v.handsOK {
            handSamples += 1
            if let h = v.hands.left { leftHits += 1; sumLX += h.x; sumLY += h.y }
            if let h = v.hands.right { rightHits += 1; sumRX += h.x; sumRY += h.y }
        }
        if let b = v.beltScores {
            beltSamples += 1
            let score = gate.beltDiagonal == 0 ? b.a : b.b
            if score >= gate.beltThreshold { beltHits += 1 }
        }
        if let p = v.phoneInHand {
            phoneSamples += 1
            if p { phoneHits += 1 }
        }
    }

    static let header = [
        "trip_id", "timestamp_ms",
        "left_eye_openness", "right_eye_openness",
        "eyes_closed_flag", "blink_count",
        "gaze_yaw_deg", "gaze_pitch_deg",
        "head_pitch_deg", "head_yaw_deg", "head_roll_deg",
        "yawn_flag",
        "phone_in_hand_flag", "seat_belt_flag",
        "face_detected_flag", "face_confidence",
        "left_hand_visible", "right_hand_visible",
        "left_hand_x", "left_hand_y", "right_hand_x", "right_hand_y",
        "hands_on_wheel_flag", "hands_on_wheel_count",
        "frame_count", "hand_sample_count",
        "ambient_intensity", "face_distance_m",
        "low_confidence_flag", "low_confidence_signals",
    ]

    func csvRow(tripId: String, gate: SignalGate, smoother sm: inout DriverSmoother) -> [String] {
        let nc = Self.notCalibrated, nd = Self.notDetected
        let hold = sm.hold
        var lowConfidence: [String] = []

        /// Values for one signal: not_calibrated, fresh, held (flagged) or not_detected.
        func resolve(_ name: String, _ calibrated: Bool, _ signal: inout HeldSignal,
                     _ fresh: [String]?, width: Int, whenGone: [String]? = nil,
                     onHeld: ([String]) -> [String] = { $0 }) -> [String] {
            guard calibrated else { return Array(repeating: nc, count: width) }
            switch signal.resolve(fresh, hold: hold) {
            case .fresh(let v): return v
            case .held(let v): lowConfidence.append(name); return onHeld(v)
            case .gone: return whenGone ?? Array(repeating: nd, count: width)
            }
        }

        // Face: openness, closed flag, blinks, gaze, head, yawn, distance.
        let n = Double(max(faceFrames, 1))
        let faceFresh: [String]? = faceFrames == 0 ? nil : [
            CSVField.num(sumLeft / n, 3), CSVField.num(sumRight / n, 3),
            CSVField.flag(eyesClosed), String(blinks),
            // Gaze needs ARKit, which cannot run with the road camera: not_supported.
            gazeCount > 0 ? CSVField.num(sumGazeYaw / Double(gazeCount), 1) : "not_supported",
            gazeCount > 0 ? CSVField.num(sumGazePitch / Double(gazeCount), 1) : "not_supported",
            CSVField.num(sumPitch / n, 1), CSVField.num(sumYaw / n, 1), CSVField.num(sumRoll / n, 1),
            CSVField.flag(yawn), CSVField.num(sumDistance / n, 2),
        ]
        // In a held row no blinks can be counted, so blink_count is 0 rather than repeated.
        let f = resolve("face", gate.face, &sm.face, faceFresh, width: 11,
                        onHeld: { var v = $0; v[3] = "0"; return v })
        let faceGone = gate.face && f[0] == nd
        let faceDetected = !gate.face ? nc : (faceGone ? nd : CSVField.flag(faceFrames > 0))
        let faceConfidence = !gate.face ? nc : (faceGone ? nd
            : CSVField.num(frames > 0 ? Double(faceFrames) / Double(frames) : 0, 2))

        // Hands: per hand [visible, x, y]. A hand missing ≥ hold seconds is
        // visible = 0 if the detector was running, not_detected if it was not.
        if gate.hands { _ = sm.handDetector.resolve(handSamples > 0 ? [] : nil, hold: hold) }
        let detectorAlive = handSamples > 0 || sm.handDetector.missingRun < hold
        let handGone = detectorAlive ? ["0", nd, nd] : [nd, nd, nd]
        func handFresh(_ hits: Int, _ sx: Double, _ sy: Double) -> [String]? {
            hits > 0 ? ["1", CSVField.num(sx / Double(hits), 3), CSVField.num(sy / Double(hits), 3)] : nil
        }
        let lh = resolve("left_hand", gate.hands, &sm.leftHand, handFresh(leftHits, sumLX, sumLY),
                         width: 3, whenGone: handGone)
        let rh = resolve("right_hand", gate.hands, &sm.rightHand, handFresh(rightHits, sumRX, sumRY),
                         width: 3, whenGone: handGone)
        var onWheelFlag = nc, onWheelCount = nc
        if gate.hands {
            if !detectorAlive {
                onWheelFlag = nd; onWheelCount = nd
            } else {
                var c = 0
                for h in [lh, rh] {
                    if let x = Double(h[1]), let y = Double(h[2]), gate.wheel?.contains(CGPoint(x: x, y: y)) == true { c += 1 }
                }
                onWheelFlag = CSVField.flag(c > 0)
                onWheelCount = String(c)
            }
        }

        // Seat belt and phone
        let belt = resolve("seat_belt", gate.seatBelt, &sm.belt,
                           beltSamples > 0 ? [CSVField.flag(beltHits * 2 >= beltSamples)] : nil, width: 1)
        let phone = resolve("phone_in_hand", gate.phone, &sm.phone,
                            phoneSamples > 0 ? [CSVField.flag(phoneHits > 0)] : nil, width: 1)

        return [
            tripId,
            String(startMs),
            f[0], f[1], f[2], f[3], f[4], f[5], f[6], f[7], f[8], f[9],
            phone[0],
            belt[0],
            faceDetected,
            faceConfidence,
            lh[0], rh[0],
            lh[1], lh[2], rh[1], rh[2],
            onWheelFlag,
            onWheelCount,
            String(frames),
            String(handSamples),
            ambientCount > 0 ? CSVField.num(sumAmbient / Double(ambientCount), 0) : nd,
            f[10],
            CSVField.flag(!lowConfidence.isEmpty),
            lowConfidence.isEmpty ? "none" : lowConfidence.joined(separator: ";"),
        ]
    }
}
