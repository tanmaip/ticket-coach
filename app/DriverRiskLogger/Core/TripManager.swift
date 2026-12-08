// Copyright (c) 2026 Tanmai Potluri
// SPDX-License-Identifier: Apache-2.0

import Foundation
import UIKit

/// Owns the loggers and the start/stop lifecycle of a trip.
///
/// Files per trip (see app/README.md):
/// - gps / motion / driver / phone_health as .jsonl (always) and .csv (if "Also write CSV" is on)
/// - safety_events.json, safety_score.json, markers.json (+ markers.csv), metadata.json
/// - road.jsonl (+ road.csv) from the back camera
/// - Record Now clips (.mp4): driver + road
///
/// Heat and battery policy (checked every 2 s and on every thermal change):
/// - serious heat or low battery: drop road-camera processing first.
/// - critical heat: switch both cameras (and clip recording) off; GPS, motion and
///   phone health keep logging. Still critical after 60 s: end the trip cleanly.
///
/// Screen:
/// - Camera trips keep the screen awake (iOS stops cameras when the phone locks)
///   and go dark after 10 s without a touch (DarkModeController).
/// - "Camera-free trips" (setting): both cameras stay off, the screen may auto-lock,
///   and GPS + motion + phone health keep recording in the background.
@MainActor
final class TripManager: ObservableObject {
    struct ActiveTrip {
        let id: String
        let folder: URL
        let startDate: Date
        let mountNote: String?
        let calibration: CalibrationResult
        /// Started with "Camera-free trips" on: no driver/road camera.
        let cameraFree: Bool
    }

    @Published private(set) var active: ActiveTrip?
    /// A stopped trip whose last clip / safety files are still being written.
    @Published private(set) var finishingTripId: String?
    @Published private(set) var rowCounts: [String: Int] = [:]
    @Published var lastError: String?

    let location = LocationLogger()
    let motion = MotionLogger()
    let health = PhoneHealthLogger()
    let road = RoadLogger()
    let camera: DriverCameraLogger
    let clips = ClipRecorder()
    let dark = DarkModeController()

    init() {
        camera = DriverCameraLogger(roadQueue: road.queue)
        camera.clipSink = clips
        road.rig = camera.rig
        road.clipSink = clips
        let road = self.road
        camera.rig.onBack = { sb, t in road.handleBack(sb, uptime: t) }
        let health = self.health
        dark.onEvent = { health.logEvent($0) }      // dark_mode_on / dark_mode_off
        NotificationCenter.default.addObserver(forName: ProcessInfo.thermalStateDidChangeNotification,
                                               object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.checkHeatAndBattery() }
        }
    }

    /// Why road processing is dropped right now (nil = running).
    @Published private(set) var roadDropReason: String?
    @Published private(set) var camerasOffForHeat = false
    private var criticalSince: Date?
    private var coolSince: Date?
    private var heatTimer: Timer?

    private var writers: [String: RowWriter] = [:]
    private var metadata: TripMetadata?
    private var statsTimer: Timer?
    private var markerLog: MarkerLog?
    private var safety: SafetyMonitor?
    private var clipsStarted = false

    func startTrip() {
        guard active == nil else { return }
        lastError = nil
        let d = UserDefaults.standard
        let note = (d.string(forKey: SettingsKey.mountNote) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let mountNote: String? = note.isEmpty ? nil : note
        // Latest calibration from this app session; if none, every camera signal is not_calibrated.
        let calibration = camera.lastCalibration ?? .notRun
        let start = Date()
        let id = TripStore.makeTripID(start)
        let formats: RowWriter.Formats = d.bool(forKey: SettingsKey.writeCSV) ? [.jsonl, .csv] : [.jsonl]

        do {
            let folder = try TripStore.createFolder(for: id)
            var files: [String] = []

            let safetyConfig = SafetyMonitor.Config.current()
            let safety = SafetyMonitor(tripId: id, folder: folder, config: safetyConfig)
            self.safety = safety

            if d.bool(forKey: SettingsKey.logGPS) {
                let w = try makeWriter(folder, "gps", LocationLogger.header, formats)
                location.start(tripId: id, writer: w, onLocation: { safety.addLocation($0) })
                files += w.fileNames
            }
            if d.bool(forKey: SettingsKey.logMotion) {
                if motion.isAvailable {
                    let w = try makeWriter(folder, "motion", MotionLogger.header, formats)
                    motion.start(tripId: id, writer: w, hz: d.double(forKey: SettingsKey.motionHz),
                                 onSample: { safety.addMotion($0) })
                    files += w.fileNames
                } else {
                    lastError = "Device motion is not available on this phone."
                }
            }
            if d.bool(forKey: SettingsKey.logHealth) {
                let w = try makeWriter(folder, "phone_health", PhoneHealthLogger.header, formats)
                health.start(tripId: id, writer: w, interval: d.double(forKey: SettingsKey.healthIntervalSec))
                files += w.fileNames
            }

            location.onSpeed = { [road] in road.addLocation($0) }

            let markers = try MarkerLog(folder: folder, csv: formats.contains(.csv))
            markers.onAdd = { safety.addMarker($0) }
            markerLog = markers

            let cameraFree = d.bool(forKey: SettingsKey.cameraFreeTrips)
            if cameraFree {
                camera.setSuspended(true)             // no camera at all, not even the preview
            } else if d.bool(forKey: SettingsKey.logCamera) {
                if DriverCameraLogger.isSupported {
                    let w = try makeWriter(folder, "driver", DriverCameraLogger.header, formats)
                    camera.startTrip(tripId: id, writer: w, calibration: calibration)
                    files += w.fileNames

                    // Road camera: road.jsonl is always written; every value is
                    // not_supported if the phone cannot run both cameras.
                    let roadSupported = camera.rig.isMultiCam && d.bool(forKey: SettingsKey.logRoad)
                    let rw = try makeWriter(folder, "road", RoadLogger.header, formats)
                    road.onEvent = { label, s, e in safety.addRoadEvent(label, startMs: s, endMs: e) }
                    road.startTrip(tripId: id, writer: rw, supported: roadSupported)
                    files += rw.fileNames

                    let rotate = CGAffineTransform(rotationAngle: .pi / 2)
                    clips.setTransform(camera.rig.frontOrientation == .up ? .identity : rotate, for: .driver)
                    clips.setTransform(camera.rig.backOrientation == .up ? .identity : rotate, for: .road)
                    clips.start(tripId: id, folder: folder, markers: markers, health: writers["phone_health"],
                                roadExpected: roadSupported)
                    clipsStarted = true
                } else {
                    lastError = "Face tracking is not supported on this phone, so driver data is skipped."
                }
            }
            files += SafetyMonitor.fileNames + markers.fileNames + ["metadata.json"]

            var thresholds = DriverThresholds.current().asDictionary
            thresholds["motion_hz"] = d.double(forKey: SettingsKey.motionHz)
            thresholds["health_interval_sec"] = d.double(forKey: SettingsKey.healthIntervalSec)
            thresholds.merge(safetyConfig.asDictionary) { a, _ in a }
            thresholds["following_headway_s"] = RoadLogger.followingHeadwayS
            thresholds["following_min_s"] = RoadLogger.followingMinS
            thresholds["following_min_speed_kmh"] = RoadLogger.followingMinSpeedMps * 3.6
            thresholds["near_collision_ttc_s"] = RoadLogger.nearCollisionTtcS
            thresholds["lane_departure_offset_m"] = RoadLogger.departureOffsetM

            let meta = TripMetadata(
                tripId: id,
                phoneModel: UIDevice.current.model,
                phoneModelIdentifier: DeviceInfo.modelIdentifier,
                iosVersion: UIDevice.current.systemVersion,
                mountPosition: mountNote,
                tripStartTime: TripMetadata.iso(start),
                tripStartMs: SharedClock.ms(from: start),
                tripEndTime: nil,
                tripEndMs: nil,
                appVersion: DeviceInfo.appVersion,
                appBuild: DeviceInfo.appBuild,
                timestampClock: "unix_epoch_ms",
                files: files,
                settings: thresholds,
                calibration: calibration,
                dualCamera: camera.rig.support,
                roadObjectModel: .init(name: "YOLOv3Tiny", available: road.modelAvailable,
                                       source: "Apple Core ML model gallery (YOLO license)")
            )
            try meta.write(to: folder)
            metadata = meta

            active = ActiveTrip(id: id, folder: folder, startDate: start, mountNote: mountNote,
                                calibration: calibration, cameraFree: cameraFree)
            refreshIdleTimer()
            dark.tripStarted()
            statsTimer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in
                MainActor.assumeIsolated { self?.refreshCounts() }
            }
            refreshCounts()
            criticalSince = nil
            coolSince = nil
            heatTimer = Timer.scheduledTimer(withTimeInterval: 2, repeats: true) { [weak self] _ in
                MainActor.assumeIsolated { self?.checkHeatAndBattery() }
            }
            checkHeatAndBattery()
        } catch {
            lastError = "Could not start trip: \(error.localizedDescription)"
            stopLoggers(tripId: id)
        }
    }

    func stopTrip() {
        guard let trip = active else { return }
        dark.tripEnded()                              // restores brightness; logs dark_mode_off before health stops
        stopLoggers(tripId: trip.id)
        refreshCounts()

        if var meta = metadata {
            meta.heatEvents = heatEvents
            meta.endedEarlyReason = endedEarlyReason
            let end = Date()
            meta.tripEndTime = TripMetadata.iso(end)
            meta.tripEndMs = SharedClock.ms(from: end)
            do { try meta.write(to: trip.folder) } catch {
                lastError = "Could not write metadata.json: \(error.localizedDescription)"
            }
        }
        metadata = nil
        active = nil
        heatEvents = []
        endedEarlyReason = nil
        camera.setSuspended(false)
        refreshIdleTimer()
        // Turn the cameras back on for the next trip if they were off for heat.
        if camerasOffForHeat { camerasOffForHeat = false; camera.setHeatStopped(false) }
        roadDropReason = nil
        road.setDropped(nil)
    }

    // MARK: - Screen lock

    /// The phone may auto-lock unless a camera trip is running (iOS stops cameras
    /// when the phone locks). Camera-free trips let it lock; GPS, motion and phone
    /// health keep recording in the background via the location background mode.
    /// A camera trip whose cameras are off for heat still keeps the screen on, so
    /// they can come back when the phone cools.
    /// Calibration and Eye debug keep the screen on while they are open and call
    /// this when they close.
    func refreshIdleTimer() {
        let cameraTrip = active.map { !$0.cameraFree && camera.isTripCamera } ?? false
        UIApplication.shared.isIdleTimerDisabled = cameraTrip
    }

    // MARK: - Heat and battery

    private var heatEvents: [TripMetadata.HeatEvent] = []
    private var endedEarlyReason: String?

    private func heatEvent(_ action: String) {
        let now = Date()
        let state = PhoneHealthLogger.thermalText(ProcessInfo.processInfo.thermalState)
        heatEvents.append(.init(time: TripMetadata.iso(now), timeMs: SharedClock.ms(from: now),
                                thermalState: state, action: action))
        health.logEvent(action)
        // Save straight away, so the record survives even if the app is killed.
        if var meta = metadata, let folder = active?.folder {
            meta.heatEvents = heatEvents
            try? meta.write(to: folder)
        }
    }

    /// iOS reports heat only as a level (nominal / fair / serious / critical), never a temperature.
    private func checkHeatAndBattery() {
        guard active != nil else { return }
        let state = ProcessInfo.processInfo.thermalState
        let device = UIDevice.current
        let lowBattery = device.batteryLevel >= 0 && device.batteryLevel <= 0.15 && device.batteryState == .unplugged

        if state == .critical {
            if !camerasOffForHeat {
                camerasOffForHeat = true
                criticalSince = Date()
                clips.stopForHeat()
                camera.setHeatStopped(true)
                road.setDropped("cameras_off_heat")
                roadDropReason = "cameras_off_heat"
                heatEvent("cameras_off_heat")
            } else if let since = criticalSince, Date().timeIntervalSince(since) >= 60 {
                heatEvent("trip_ended_heat")
                endedEarlyReason = "heat"
                lastError = "Trip ended early: the phone stayed critically hot for 60 seconds. All data up to now is saved."
                stopTrip()
            }
            return
        }
        criticalSince = nil
        if camerasOffForHeat {
            camerasOffForHeat = false
            camera.setHeatStopped(false)
            heatEvent("cameras_resumed")
            roadDropReason = nil
        }

        if state == .serious {
            coolSince = nil
            if roadDropReason != "dropped_heat" {
                roadDropReason = "dropped_heat"
                road.setDropped("dropped_heat")
                heatEvent("road_dropped_heat")
            }
        } else if lowBattery {
            coolSince = nil
            if roadDropReason == nil {
                roadDropReason = "dropped_battery"
                road.setDropped("dropped_battery")
                heatEvent("road_dropped_battery")
            }
        } else if roadDropReason != nil {
            // Resume the road camera after 60 s at fair or nominal.
            if coolSince == nil { coolSince = Date() }
            if let c = coolSince, Date().timeIntervalSince(c) >= 60 {
                roadDropReason = nil
                coolSince = nil
                road.setDropped(nil)
                heatEvent("road_resumed")
            }
        }
    }

    private func stopLoggers(tripId: String) {
        statsTimer?.invalidate()
        statsTimer = nil
        heatTimer?.invalidate()
        heatTimer = nil
        road.stopTrip()
        road.onEvent = nil
        location.onSpeed = nil
        location.stop()
        motion.stop()
        health.stop()
        camera.stopTrip()
        // A clip may still be recording or saving: keep phone_health and the
        // markers open until it is done, then write the final safety files.
        let healthWriter = writers.removeValue(forKey: "phone_health")
        writers.values.forEach { $0.close() }
        writers.removeAll()
        let markers = markerLog
        let safety = self.safety
        markerLog = nil
        self.safety = nil

        let finalize = { [weak self] in
            healthWriter?.close()
            markers?.close()
            guard let safety else {
                if self?.finishingTripId == tripId { self?.finishingTripId = nil }
                return
            }
            safety.finish {
                if self?.finishingTripId == tripId { self?.finishingTripId = nil }
            }
        }
        finishingTripId = tripId
        if clipsStarted {
            clipsStarted = false
            clips.stop { MainActor.assumeIsolated { finalize() } }
        } else {
            finalize()
        }
    }

    private func makeWriter(_ folder: URL, _ name: String, _ header: [String],
                            _ formats: RowWriter.Formats) throws -> RowWriter {
        let w = try RowWriter(folder: folder, baseName: name, header: header, formats: formats)
        writers[name] = w
        return w
    }

    private func refreshCounts() {
        var counts: [String: Int] = [:]
        for (_, w) in writers { counts[w.fileNames.first ?? w.baseName] = w.rowCount }
        if !counts.isEmpty { rowCounts = counts }
    }
}
