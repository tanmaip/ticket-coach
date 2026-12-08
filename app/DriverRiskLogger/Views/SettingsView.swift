// Copyright (c) 2026 Tanmai Potluri
// SPDX-License-Identifier: Apache-2.0

import SwiftUI

/// All tunable values live here and in UserDefaults, so they change without a rebuild.
/// New values apply at the next trip start (camera thresholds apply within 1 second).
struct SettingsView: View {
    @AppStorage(SettingsKey.mountNote) private var mountNote = ""
    @AppStorage(SettingsKey.logGPS) private var logGPS = true
    @AppStorage(SettingsKey.logMotion) private var logMotion = true
    @AppStorage(SettingsKey.logHealth) private var logHealth = true
    @AppStorage(SettingsKey.logCamera) private var logCamera = true
    @AppStorage(SettingsKey.logRoad) private var logRoad = true
    @AppStorage(SettingsKey.cameraFreeTrips) private var cameraFreeTrips = false
    @AppStorage(SettingsKey.motionHz) private var motionHz = 100.0
    @AppStorage(SettingsKey.healthIntervalSec) private var healthInterval = 5.0
    @AppStorage(SettingsKey.eyeClosedThreshold) private var eyeThreshold = 0.30
    @AppStorage(SettingsKey.eyeClosedMinMs) private var eyeClosedMinMs = 500.0
    @AppStorage(SettingsKey.yawnJawThreshold) private var yawnThreshold = 0.55
    @AppStorage(SettingsKey.yawnMinMs) private var yawnMinMs = 1500.0
    @AppStorage(SettingsKey.calibrationSeconds) private var calibrationSeconds = 10.0
    @AppStorage(SettingsKey.seatBeltMinScore) private var seatBeltMinScore = 0.32
    @AppStorage(SettingsKey.calibrationMaxSeconds) private var calibrationMaxSeconds = 20.0
    @AppStorage(SettingsKey.lockSeconds) private var lockSeconds = 2.0
    @AppStorage(SettingsKey.lowLightAmbient) private var lowLightAmbient = 400.0
    @AppStorage(SettingsKey.dropoutHoldSec) private var dropoutHoldSec = 3.0
    @AppStorage(SettingsKey.wideTestSeconds) private var wideTestSeconds = 6.0
    @AppStorage(SettingsKey.writeCSV) private var writeCSV = false
    @AppStorage(SettingsKey.vehicleId) private var vehicleId = "test-vehicle"
    @AppStorage(SettingsKey.vehicleName) private var vehicleName = "Test vehicle"
    @AppStorage(SettingsKey.driverId) private var driverId = ""
    @AppStorage(SettingsKey.driverName) private var driverName = ""
    @AppStorage(SettingsKey.harshBrakeG) private var harshBrakeG = 0.40
    @AppStorage(SettingsKey.harshAccelG) private var harshAccelG = 0.35
    @AppStorage(SettingsKey.harshTurnG) private var harshTurnG = 0.40
    @AppStorage(SettingsKey.speedLimitKmh) private var speedLimitKmh = 0.0
    @AppStorage(SettingsKey.recordNowLabel) private var recordNowLabel = "genericDistraction"
    @AppStorage(SettingsKey.handHz) private var handHz = 10.0
    @AppStorage(SettingsKey.handMinConfidence) private var handMinConfidence = 0.5

    var body: some View {
        Form {
            Section {
                TextField("e.g. dash centre, vent left", text: $mountNote)
            } header: {
                Text("Mount note (optional)")
            } footer: {
                Text("Saved in metadata.json only. The wheel region is learned during calibration.")
            }

            Section {
                Stepper("Duration \(Int(calibrationSeconds)) s", value: $calibrationSeconds, in: 5...20, step: 1)
                Stepper("Wide-view test \(Int(wideTestSeconds)) s", value: $wideTestSeconds, in: 3...15, step: 1)
                VStack(alignment: .leading) {
                    Text("Seat belt min score: \(seatBeltMinScore, specifier: "%.2f")")
                    Slider(value: $seatBeltMinScore, in: 0.2...0.6, step: 0.01)
                }
            } header: {
                Text("Calibration")
            } footer: {
                Text("The seat belt check is an experimental edge heuristic. The calibration screen shows the live score; set the minimum between the score with and without the belt on.")
            }

            Section {
                Toggle("GPS (gps.csv)", isOn: $logGPS)
                Toggle("Motion (motion.csv)", isOn: $logMotion)
                Toggle("Phone health (phone_health.csv)", isOn: $logHealth)
                Toggle("Driver camera (driver.jsonl)", isOn: $logCamera)
                Toggle("Road camera (road.jsonl)", isOn: $logRoad)
                    .disabled(!logCamera)
            } header: {
                Text("Loggers")
            } footer: {
                Text("Turn loggers on one at a time to check each step.")
            }

            Section {
                Toggle("Also write CSV", isOn: $writeCSV)
                LabeledContent("Vehicle ID") { TextField("test-vehicle", text: $vehicleId).multilineTextAlignment(.trailing) }
                LabeledContent("Vehicle name") { TextField("Test vehicle", text: $vehicleName).multilineTextAlignment(.trailing) }
                LabeledContent("Driver ID") { TextField("optional", text: $driverId).multilineTextAlignment(.trailing) }
                LabeledContent("Driver name") { TextField("optional", text: $driverName).multilineTextAlignment(.trailing) }
            } header: {
                Text("Export")
            } footer: {
                Text("Trips are always saved as JSON (.jsonl streams plus safety_events.json, safety_score.json, markers.json). CSV copies of the streams are an optional extra. Vehicle and driver go into the safety files; leave the driver blank to omit it.")
            }

            Section {
                VStack(alignment: .leading) {
                    Text("Harsh braking ≥ \(harshBrakeG, specifier: "%.2f") g")
                    Slider(value: $harshBrakeG, in: 0.15...1.0, step: 0.05)
                }
                VStack(alignment: .leading) {
                    Text("Harsh acceleration ≥ \(harshAccelG, specifier: "%.2f") g")
                    Slider(value: $harshAccelG, in: 0.15...1.0, step: 0.05)
                }
                VStack(alignment: .leading) {
                    Text("Harsh turn ≥ \(harshTurnG, specifier: "%.2f") g")
                    Slider(value: $harshTurnG, in: 0.15...1.0, step: 0.05)
                }
                Stepper(speedLimitKmh > 0 ? "Speed limit \(Int(speedLimitKmh)) km/h" : "Speed limit: unknown (no speeding events)",
                        value: $speedLimitKmh, in: 0...200, step: 10)
                Picker("Record Now label", selection: $recordNowLabel) {
                    ForEach(BehaviorLabel.allCases) { Text($0.name).tag($0.rawValue) }
                }
            } header: {
                Text("Safety events")
            } footer: {
                Text("The app only flags harsh braking, acceleration and turns from motion (moving faster than 10 km/h, GPS needed), and speeding when you set a limit. Record Now taps become events with the label chosen here and source userGenerated.")
            }

            Section {
                Toggle("Camera-free trips", isOn: $cameraFreeTrips)
            } header: {
                Text("Screen and heat")
            } footer: {
                Text("Camera trips keep the screen on (iOS stops the cameras when the phone locks) but turn it black and dim after 10 s without a touch. Camera-free trips switch both cameras off, so the screen can lock and the phone stays cooler; GPS, motion and phone health keep recording in the background. No driver.jsonl, road.jsonl or clips are written.")
            }

            Section("Motion") {
                Picker("Sample rate", selection: $motionHz) {
                    Text("50 Hz").tag(50.0)
                    Text("100 Hz").tag(100.0)
                    Text("200 Hz").tag(200.0)
                }
            }

            Section("Phone health") {
                Stepper("Every \(Int(healthInterval)) s", value: $healthInterval, in: 1...60, step: 1)
            }

            Section {
                VStack(alignment: .leading) {
                    Text("Closed threshold: \(eyeThreshold, specifier: "%.2f")")
                    Slider(value: $eyeThreshold, in: 0.05...0.8, step: 0.01)
                }
                Stepper("Closed for ≥ \(Int(eyeClosedMinMs)) ms", value: $eyeClosedMinMs, in: 100...3000, step: 100)
            } header: {
                Text("Eyes")
            } footer: {
                Text("Openness is 0 (closed) to 1 (open). eyes_closed_flag = 1 when both eyes stay below the threshold for at least the minimum time. Shorter closures count as blinks.")
            }

            Section {
                VStack(alignment: .leading) {
                    Text("Jaw-open threshold: \(yawnThreshold, specifier: "%.2f")")
                    Slider(value: $yawnThreshold, in: 0.2...0.95, step: 0.01)
                }
                Stepper("Open for ≥ \(Int(yawnMinMs)) ms", value: $yawnMinMs, in: 500...5000, step: 250)
            } header: {
                Text("Yawn")
            }

            Section {
                Stepper("Low light: up to \(Int(calibrationMaxSeconds)) s", value: $calibrationMaxSeconds, in: 10...30, step: 1)
                Stepper("Lock after \(lockSeconds, specifier: "%.1f") s steady", value: $lockSeconds, in: 1...5, step: 0.5)
                Stepper("Low light below \(Int(lowLightAmbient))", value: $lowLightAmbient, in: 100...1000, step: 50)
                Stepper("not_detected after \(Int(dropoutHoldSec)) s missing", value: $dropoutHoldSec, in: 1...10, step: 1)
            } header: {
                Text("Night and changing light")
            } footer: {
                Text("A signal locks as calibrated once it passes for the lock time in a row, and stays calibrated for the trip. Low light compares with ARKit's light estimate (about 1000 = well lit). In driver.csv, shorter dropouts repeat the last value and are flagged low_confidence.")
            }

            Section("Hands, seat belt, phone (Vision)") {
                Stepper("\(Int(handHz)) samples / s", value: $handHz, in: 1...15, step: 1)
                VStack(alignment: .leading) {
                    Text("Min hand confidence: \(handMinConfidence, specifier: "%.2f")")
                    Slider(value: $handMinConfidence, in: 0.1...0.95, step: 0.05)
                }
            }

            Section("About") {
                LabeledContent("App version", value: "\(DeviceInfo.appVersion) (\(DeviceInfo.appBuild))")
                LabeledContent("Model", value: DeviceInfo.modelIdentifier)
                LabeledContent("Timestamps", value: "Unix epoch ms")
            }
        }
        .navigationTitle("Settings")
    }
}
