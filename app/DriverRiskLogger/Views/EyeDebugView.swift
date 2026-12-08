// Copyright (c) 2026 Tanmai Potluri
// SPDX-License-Identifier: Apache-2.0

import SwiftUI

/// First milestone: live eye openness, so eye-state reading can be checked at
/// the real mounting distance, in daylight and at night, before a drive.
struct EyeDebugView: View {
    @ObservedObject var camera: DriverCameraLogger
    @EnvironmentObject private var trips: TripManager
    @AppStorage(SettingsKey.eyeClosedThreshold) private var threshold = 0.30
    @AppStorage(SettingsKey.eyeClosedMinMs) private var closedMinMs = 500.0

    var body: some View {
        let s = camera.live
        VStack(spacing: 0) {
            CameraOverlayPreview(image: camera.previewImage, live: camera.live)
                .frame(height: 260)
                .overlay(alignment: .bottomLeading) {
                    Text("Preview is mirrored (~10 fps); logged data is not")
                        .font(.caption2).padding(4)
                        .background(.black.opacity(0.5)).foregroundStyle(.white)
                }

            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    if !DriverCameraLogger.isSupported {
                        Text("This iPhone has no front camera.").foregroundStyle(.red)
                    }
                    if let e = camera.errorMessage {
                        Text(e).foregroundStyle(.red)
                    }

                    Text(stateText(s))
                        .font(.title.bold())
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 10)
                        .background(stateColor(s).opacity(0.85))
                        .foregroundStyle(.white)
                        .clipShape(RoundedRectangle(cornerRadius: 10))

                    OpennessBar(label: "Left eye", value: s.leftOpenness, threshold: threshold)
                    OpennessBar(label: "Right eye", value: s.rightOpenness, threshold: threshold)

                    VStack(alignment: .leading) {
                        Text("Closed threshold: \(threshold, specifier: "%.2f")  (applies within 1 s)")
                            .font(.subheadline)
                        Slider(value: $threshold, in: 0.05...0.8, step: 0.01)
                        Stepper("Closed for at least \(Int(closedMinMs)) ms", value: $closedMinMs, in: 100...3000, step: 100)
                            .font(.subheadline)
                    }

                    Group {
                        row("Blinks (since screen opened/trip start)", "\(s.blinkTotal)")
                        row("Face distance", s.faceDistance.map { String(format: "%.2f m", $0) })
                        row("Ambient light", s.ambient.map { String(format: "%.0f", $0) })
                        row("Camera fps", "\(s.fps)")
                        row("Head pitch / yaw / roll",
                            [s.headPitch, s.headYaw, s.headRoll].map { fmt($0) }.joined(separator: " / "))
                        row("Gaze yaw / pitch", "not supported (needs ARKit)")
                        row("Jaw open", s.jawOpen.map { String(format: "%.2f", $0) })
                        row("Yawning", s.yawning ? "YES" : "no")
                        row("Left hand", handText(s.hands.left))
                        row("Right hand", handText(s.hands.right))
                    }
                    .font(.subheadline.monospacedDigit())

                    Text("Check: open eyes should read near 1.0, closed near 0.0. Nod up → pitch rises; turn to your right → yaw rises. Try it at the real mount distance, in daylight and in the dark.")
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                }
                .padding()
            }
        }
        .navigationTitle("Eye debug")
        .navigationBarTitleDisplayMode(.inline)
        .onAppear {
            UIApplication.shared.isIdleTimerDisabled = true
            camera.acquirePreview()
            camera.setPreviewFrames(true)
        }
        .onDisappear {
            camera.setPreviewFrames(false)
            camera.releasePreview()
            trips.refreshIdleTimer()
        }
    }

    private func stateText(_ s: DriverLiveState) -> String {
        if !s.faceTracked { return "NO FACE" }
        if s.eyesClosed { return "EYES CLOSED" }
        if s.belowThreshold { return "closing…" }
        return "eyes open"
    }

    private func stateColor(_ s: DriverLiveState) -> Color {
        if !s.faceTracked { return .gray }
        if s.eyesClosed { return .red }
        if s.belowThreshold { return .orange }
        return .green
    }

    private func fmt(_ v: Double?) -> String {
        v.map { String(format: "%.0f°", $0) } ?? "–"
    }

    private func handText(_ h: HandDetection?) -> String {
        guard let h else { return "not seen" }
        return String(format: "x %.2f  y %.2f  (%.2f)", h.x, h.y, h.confidence)
    }

    private func row(_ label: String, _ value: String?) -> some View {
        HStack {
            Text(label).foregroundStyle(.secondary)
            Spacer()
            Text(value ?? "–")
        }
    }
}

struct OpennessBar: View {
    let label: String
    let value: Double?
    let threshold: Double

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack {
                Text(label)
                Spacer()
                Text(value.map { String(format: "%.2f", $0) } ?? "–").monospacedDigit().bold()
            }
            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    RoundedRectangle(cornerRadius: 4).fill(Color.secondary.opacity(0.2))
                    RoundedRectangle(cornerRadius: 4)
                        .fill((value ?? 0) < threshold ? Color.red : Color.green)
                        .frame(width: geo.size.width * CGFloat(min(max(value ?? 0, 0), 1)))
                    Rectangle()
                        .fill(Color.primary)
                        .frame(width: 2)
                        .offset(x: geo.size.width * CGFloat(threshold) - 1)
                }
            }
            .frame(height: 22)
        }
    }
}
