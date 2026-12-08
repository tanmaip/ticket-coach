// Copyright (c) 2026 Tanmai Potluri
// SPDX-License-Identifier: Apache-2.0

import Foundation
import CoreGraphics

/// UserDefaults keys. Everything here can be changed in the app's Settings
/// screen, with no rebuild needed.
enum SettingsKey {
    /// Optional free-text note about where the phone is mounted. Saved in
    /// metadata.json only; nothing in the app depends on it.
    static let mountNote = "mountNote"

    static let logGPS = "logGPS"
    static let logMotion = "logMotion"
    static let logHealth = "logHealth"
    static let logCamera = "logCamera"
    /// Road camera (road.jsonl); needs the driver camera logger and a phone that runs both cameras.
    static let logRoad = "logRoad"
    /// Trips without any camera: the screen may auto-lock and GPS + motion keep
    /// recording in the background (driver.jsonl, road.jsonl and clips are not written).
    static let cameraFreeTrips = "cameraFreeTrips"

    static let motionHz = "motionHz"
    static let healthIntervalSec = "healthIntervalSec"

    /// Eye openness (0 = closed, 1 = open) below which an eye counts as closed.
    static let eyeClosedThreshold = "eyeClosedThreshold"
    /// How long openness must stay below the threshold before eyes_closed_flag = 1.
    /// Shorter closures are counted as blinks.
    static let eyeClosedMinMs = "eyeClosedMinMs"

    static let yawnJawThreshold = "yawnJawThreshold"
    static let yawnMinMs = "yawnMinMs"

    static let handHz = "handHz"
    static let handMinConfidence = "handMinConfidence"

    static let calibrationSeconds = "calibrationSeconds"
    /// Minimum diagonal-edge score for a seat belt strap to count as seen
    /// during calibration.
    static let seatBeltMinScore = "seatBeltMinScore"

    // Night and changing light
    /// A signal locks as calibrated once it passes for this many seconds in a row.
    static let lockSeconds = "lockSeconds"
    /// In low light, calibration keeps running up to this long while signals are still unlocked.
    static let calibrationMaxSeconds = "calibrationMaxSeconds"
    /// ARKit ambient intensity below which the scene counts as low light (~1000 = well lit).
    static let lowLightAmbient = "lowLightAmbient"
    /// A detection must be missing this many seconds in a row before driver.csv says not_detected.
    static let dropoutHoldSec = "dropoutHoldSec"
    /// Length of the second calibration pass at the widest camera view.
    static let wideTestSeconds = "wideTestSeconds"

    // Export
    /// Also write the raw streams as CSV next to the JSON Lines files (off by default).
    static let writeCSV = "writeCSV"
    static let vehicleId = "vehicleId"
    static let vehicleName = "vehicleName"
    static let driverId = "driverId"
    static let driverName = "driverName"

    // Safety events (basic on-phone detection)
    static let harshBrakeG = "harshBrakeG"
    static let harshAccelG = "harshAccelG"
    static let harshTurnG = "harshTurnG"
    /// Fixed speed limit for speeding events, km/h. 0 = unknown, no speeding events.
    static let speedLimitKmh = "speedLimitKmh"
    /// Behavior label given to Record Now events (source userGenerated).
    static let recordNowLabel = "recordNowLabel"
}

enum AppDefaults {
    static func register() {
        UserDefaults.standard.register(defaults: [
            SettingsKey.mountNote: "",
            SettingsKey.logGPS: true,
            SettingsKey.logMotion: true,
            SettingsKey.logHealth: true,
            SettingsKey.logCamera: true,
            SettingsKey.logRoad: true,
            SettingsKey.cameraFreeTrips: false,
            SettingsKey.motionHz: 100.0,
            SettingsKey.healthIntervalSec: 5.0,
            SettingsKey.eyeClosedThreshold: 0.30,
            SettingsKey.eyeClosedMinMs: 500.0,
            SettingsKey.yawnJawThreshold: 0.55,
            SettingsKey.yawnMinMs: 1500.0,
            SettingsKey.handHz: 10.0,
            SettingsKey.handMinConfidence: 0.5,
            SettingsKey.calibrationSeconds: 10.0,
            SettingsKey.seatBeltMinScore: 0.32,
            SettingsKey.lockSeconds: 2.0,
            SettingsKey.calibrationMaxSeconds: 20.0,
            SettingsKey.lowLightAmbient: 400.0,
            SettingsKey.dropoutHoldSec: 3.0,
            SettingsKey.wideTestSeconds: 6.0,
            SettingsKey.writeCSV: false,
            SettingsKey.vehicleId: "test-vehicle",
            SettingsKey.vehicleName: "Test vehicle",
            SettingsKey.driverId: "",
            SettingsKey.driverName: "",
            SettingsKey.harshBrakeG: 0.40,
            SettingsKey.harshAccelG: 0.35,
            SettingsKey.harshTurnG: 0.40,
            SettingsKey.speedLimitKmh: 0.0,
            SettingsKey.recordNowLabel: "genericDistraction",
        ])
    }
}

/// Snapshot of the driver-camera settings. Re-read once per second by the
/// camera logger so changes apply live.
struct DriverThresholds {
    var eyeThreshold: Double
    var eyeHysteresis: Double = 0.05
    var eyeClosedMinMs: Int64
    var blinkMinMs: Int64 = 50
    var yawnThreshold: Double
    var yawnHysteresis: Double = 0.05
    var yawnMinMs: Int64
    var handHz: Double
    var handMinConfidence: Float
    var seatBeltMinScore: Double
    var lowLightAmbient: Double
    var dropoutHoldSec: Int
    /// In low light the hand detector accepts weaker detections (this factor × min confidence, floor 0.2).
    var lowLightConfidenceFactor: Double = 0.6

    func handConfidence(lowLight: Bool) -> Float {
        lowLight ? max(0.2, handMinConfidence * Float(lowLightConfidenceFactor)) : handMinConfidence
    }

    static func current() -> DriverThresholds {
        let d = UserDefaults.standard
        return DriverThresholds(
            eyeThreshold: d.double(forKey: SettingsKey.eyeClosedThreshold),
            eyeClosedMinMs: Int64(d.double(forKey: SettingsKey.eyeClosedMinMs)),
            yawnThreshold: d.double(forKey: SettingsKey.yawnJawThreshold),
            yawnMinMs: Int64(d.double(forKey: SettingsKey.yawnMinMs)),
            handHz: max(1, d.double(forKey: SettingsKey.handHz)),
            handMinConfidence: Float(d.double(forKey: SettingsKey.handMinConfidence)),
            seatBeltMinScore: d.double(forKey: SettingsKey.seatBeltMinScore),
            lowLightAmbient: d.double(forKey: SettingsKey.lowLightAmbient),
            dropoutHoldSec: max(1, Int(d.double(forKey: SettingsKey.dropoutHoldSec).rounded()))
        )
    }

    var asDictionary: [String: Double] {
        [
            "eye_closed_threshold": eyeThreshold,
            "eye_hysteresis": eyeHysteresis,
            "eye_closed_min_ms": Double(eyeClosedMinMs),
            "blink_min_ms": Double(blinkMinMs),
            "yawn_jaw_threshold": yawnThreshold,
            "yawn_min_ms": Double(yawnMinMs),
            "vision_sample_hz": handHz,
            "hand_min_confidence": Double(handMinConfidence),
            "seat_belt_min_score": seatBeltMinScore,
            "low_light_ambient_intensity": lowLightAmbient,
            "low_light_hand_confidence_factor": lowLightConfidenceFactor,
            "dropout_hold_s": Double(dropoutHoldSec),
        ]
    }
}
