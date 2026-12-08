// Copyright (c) 2026 Tanmai Potluri
// SPDX-License-Identifier: Apache-2.0

import SwiftUI
import CoreLocation

struct TripView: View {
    @ObservedObject var trips: TripManager
    @ObservedObject var location: LocationLogger
    @ObservedObject var camera: DriverCameraLogger
    @ObservedObject var clips: ClipRecorder
    @AppStorage(SettingsKey.mountNote) private var mountNote = ""
    @State private var showCalibration = false

    var body: some View {
        List {
            Section("Trip") {
                if let trip = trips.active {
                    LabeledContent("Trip ID") {
                        Text(trip.id).font(.body.monospaced())
                    }
                    if let note = trip.mountNote {
                        LabeledContent("Mount note", value: note)
                    }
                    TimelineView(.periodic(from: .now, by: 1)) { ctx in
                        LabeledContent("Elapsed", value: elapsed(since: trip.startDate, now: ctx.date))
                    }
                    if trip.cameraFree {
                        Label("Camera-free trip: both cameras are off. The screen may lock; GPS, motion and phone health keep recording.",
                              systemImage: "video.slash")
                            .font(.subheadline)
                            .foregroundStyle(.secondary)
                    } else {
                        CalibrationSummary(calibration: trip.calibration)
                        RecordNowPanel(clips: clips)
                        Text("The screen goes dark after 10 s without a touch to reduce heat; tap anywhere to wake it. Recording continues.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                    Button(role: .destructive) {
                        trips.stopTrip()
                    } label: {
                        Text("Stop trip").font(.title2.bold()).frame(maxWidth: .infinity).padding(.vertical, 8)
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(.red)
                } else {
                    CalibrationSummary(calibration: camera.lastCalibration)
                    Button {
                        showCalibration = true
                    } label: {
                        Text("Calibrate").font(.title3.bold()).frame(maxWidth: .infinity).padding(.vertical, 6)
                    }
                    .buttonStyle(.bordered)
                    .disabled(!DriverCameraLogger.isSupported)
                    Button {
                        trips.startTrip()
                    } label: {
                        Text("Start trip").font(.title2.bold()).frame(maxWidth: .infinity).padding(.vertical, 8)
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(.green)
                    TextField("Mount note (optional), e.g. dash centre", text: $mountNote)
                }
                LiveDetectionLine(live: camera.live)
            }

            if let err = trips.lastError {
                Section { Text(err).foregroundStyle(.red) }
            }

            Section("Status") {
                LabeledContent("Location permission", value: authText(location.authorization))
                if let l = location.lastLocation {
                    LabeledContent("Last GPS fix", value: fixText(l))
                }
                if let e = location.lastError {
                    Text("GPS: \(e)").foregroundStyle(.orange)
                }
                LabeledContent("Front camera", value: cameraText)
                LabeledContent("Road camera", value: roadText)
                if trips.camerasOffForHeat {
                    Text("Cameras are off: the phone is critically hot. GPS, motion and phone health keep logging. The trip ends automatically if it stays critical for 60 s.")
                        .foregroundStyle(.red)
                } else if let r = trips.roadDropReason {
                    Text(r == "dropped_battery" ? "Road camera paused: battery low." : "Road camera paused: phone is hot. Driver camera and sensors keep logging.")
                        .foregroundStyle(.orange)
                }
                if let e = camera.errorMessage {
                    Text(e).foregroundStyle(.orange)
                }
                if trips.active != nil {
                    ForEach(trips.rowCounts.keys.sorted(), id: \.self) { name in
                        LabeledContent(name, value: "\(trips.rowCounts[name] ?? 0) rows")
                    }
                }
            }

            Section("Tools") {
                NavigationLink("Eye debug (live)") { EyeDebugView(camera: camera) }
                NavigationLink("Settings") { SettingsView() }
                NavigationLink("Trips & export") { TripsListView() }
            }

            Section {
                Text("During a trip, keep this app open with the screen on. GPS, motion and phone health keep logging in the background, but iOS stops the camera whenever the app is not on screen.")
                    .font(.footnote)
                    .foregroundStyle(.secondary)
            }
        }
        .navigationTitle("Ticket Coach Collector")
        .fullScreenCover(isPresented: $showCalibration) {
            CalibrationView(camera: camera, road: trips.road, onStartTrip: { trips.startTrip() },
                            onClose: { trips.refreshIdleTimer() })
        }
        .onAppear {
            if location.authorization == .notDetermined { location.requestPermission() }
            camera.acquirePreview()   // keeps the live face/hands line updating
        }
        .onDisappear {
            camera.releasePreview()
        }
    }

    private var roadText: String {
        if !camera.rig.isMultiCam { return "not supported on this iPhone" }
        if let r = trips.roadDropReason { return "paused (\(r))" }
        return trips.active != nil ? "logging" : "ready"
    }

    private var cameraText: String {
        if !DriverCameraLogger.isSupported { return "face tracking not supported" }
        return camera.isRunning ? "running" : "idle"
    }

    private func elapsed(since start: Date, now: Date) -> String {
        let s = max(0, Int(now.timeIntervalSince(start)))
        return String(format: "%d:%02d:%02d", s / 3600, (s / 60) % 60, s % 60)
    }

    private func fixText(_ l: CLLocation) -> String {
        let speed = l.speed >= 0 ? String(format: "%.0f km/h", l.speed * 3.6) : "– km/h"
        return String(format: "±%.0f m, ", l.horizontalAccuracy) + speed
    }

    private func authText(_ s: CLAuthorizationStatus) -> String {
        switch s {
        case .notDetermined: return "not asked yet"
        case .restricted: return "restricted"
        case .denied: return "DENIED – enable in Settings"
        case .authorizedAlways: return "always"
        case .authorizedWhenInUse: return "while using"
        @unknown default: return "unknown"
        }
    }
}

/// Compact "Face ✓ Hands ✓ Belt ✗ Phone ✓" line for the trip screen.
struct CalibrationSummary: View {
    let calibration: CalibrationResult?

    var body: some View {
        if let c = calibration, c.ran {
            VStack(alignment: .leading, spacing: 4) {
                Text("Calibrated at \(time(c))" + (c.camera?.selectedView == .wide ? " · wide camera view" : ""))
                    .font(.caption).foregroundStyle(.secondary)
                HStack(spacing: 10) {
                    mark("Face", c.face.status)
                    mark("Hands", c.hands.status)
                    mark("Belt", c.seatBelt.status)
                    mark("Phone", c.phoneInHand.status)
                }
                .font(.subheadline)
            }
        } else {
            Text("Not calibrated: all camera signals will be logged as not_calibrated. Tap Calibrate first.")
                .font(.subheadline)
                .foregroundStyle(.orange)
        }
    }

    private func mark(_ label: String, _ status: SignalStatus) -> some View {
        HStack(spacing: 3) {
            Image(systemName: StatusStyle.icon(status))
                .foregroundStyle(StatusStyle.color(status))
            Text(label)
        }
    }

    private func time(_ c: CalibrationResult) -> String {
        guard let ms = c.calibrationTimeMs else { return "?" }
        let d = Date(timeIntervalSince1970: Double(ms) / 1000)
        return d.formatted(date: .omitted, time: .shortened)
    }
}

/// Dashcam-style "save the last 20 s + next 20 s" button for the driver camera.
struct RecordNowPanel: View {
    @ObservedObject var clips: ClipRecorder

    private var isRecording: Bool {
        if case .recording = clips.phase { return true }
        return false
    }

    var body: some View {
        VStack(spacing: 8) {
            switch clips.phase {
            case .recording(let until):
                TimelineView(.periodic(from: .now, by: 0.5)) { ctx in
                    let left = max(0, Int(until.timeIntervalSince(ctx.date).rounded(.up)))
                    let blink = Int(ctx.date.timeIntervalSince1970 * 2) % 2 == 0
                    HStack(spacing: 8) {
                        Circle().fill(.red).frame(width: 14, height: 14).opacity(blink ? 1 : 0.25)
                        Text("REC  recording next \(left) s").font(.headline.monospacedDigit())
                    }
                    .frame(maxWidth: .infinity)
                    .padding(10)
                    .background(RoundedRectangle(cornerRadius: 10).fill(Color.red.opacity(0.15)))
                    .foregroundStyle(.red)
                }
            case .saving:
                ProgressView("Saving clip…").frame(maxWidth: .infinity)
            default:
                EmptyView()
            }

            Button {
                UIImpactFeedbackGenerator(style: .heavy).impactOccurred()
                clips.recordNow()
            } label: {
                Label(isRecording ? "Extend clip (+20 s)" : "Record Now", systemImage: "record.circle")
                    .font(.title3.bold())
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 6)
            }
            .buttonStyle(.borderedProminent)
            .tint(isRecording ? .orange : .red)
            .disabled(clips.phase == .off)

            Group {
                if clips.phase == .off {
                    Text("Record Now needs the driver camera logger (Settings → Loggers).")
                } else if clips.heatPaused {
                    Text("Video buffer paused: phone is hot. Taps are logged but no clip is saved.")
                        .foregroundStyle(.orange)
                } else {
                    let d = Int(clips.bufferedSeconds[.driver] ?? 0), r = Int(clips.bufferedSeconds[.road] ?? 0)
                    Text("Buffered: driver \(d) s" + (r > 0 ? ", road \(r) s" : ", road off"))
                }
            }
            .font(.caption)
            .foregroundStyle(.secondary)

            if let b = clips.banner {
                Label(b.text, systemImage: b.ok ? "checkmark.circle.fill" : "exclamationmark.triangle.fill")
                    .font(.subheadline)
                    .foregroundStyle(b.ok ? .green : .orange)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .task(id: clips.banner?.id) {
            guard let id = clips.banner?.id else { return }
            try? await Task.sleep(for: .seconds(6))
            if clips.banner?.id == id { clips.banner = nil }
        }
    }
}
