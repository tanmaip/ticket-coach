// Copyright (c) 2026 Tanmai Potluri
// SPDX-License-Identifier: Apache-2.0

import Foundation
import AVFoundation

/// Owns the camera hardware: one capture session running the front (driver)
/// and back (road) cameras together with AVCaptureMultiCamSession, or the
/// front camera alone when the phone cannot run both.
///
/// Frames arrive upright (portrait) and NOT mirrored, on the queues given at
/// init. Support is checked once at launch and reported in metadata.json.
final class CameraRig: NSObject, AVCaptureVideoDataOutputSampleBufferDelegate {
    /// Result of the startup check, written to metadata.json as `dual_camera`.
    struct Support: Codable {
        var multiCamSupported: Bool
        /// "multi_cam" (front + back), "front_only", or "none".
        var mode: String
        var frontDevice: String?
        var backDevice: String?
        var frontFormat: String?
        var backFormat: String?
        var hardwareCost: Double?
        var systemPressureCost: Double?
        var reason: String?
    }

    private(set) var support: Support
    let frontDevice: AVCaptureDevice?
    let backDevice: AVCaptureDevice?
    var isMultiCam: Bool { support.mode == "multi_cam" }

    /// Called for every front frame on `frontQueue`, with the frame time as system uptime.
    var onFront: ((CMSampleBuffer, TimeInterval) -> Void)?
    /// Called for every back frame on `backQueue`.
    var onBack: ((CMSampleBuffer, TimeInterval) -> Void)?
    /// Session interruptions / errors, on main.
    var onStatus: ((String?) -> Void)?

    /// How to turn delivered buffers upright (.up when the connection rotates them).
    private(set) var frontOrientation: CGImagePropertyOrientation = .up
    private(set) var backOrientation: CGImagePropertyOrientation = .up

    private let session: AVCaptureSession
    private let sessionQueue = DispatchQueue(label: "CameraRig.session")
    private let frontQueue: DispatchQueue
    private let backQueue: DispatchQueue
    private let frontOutput = AVCaptureVideoDataOutput()
    private let backOutput = AVCaptureVideoDataOutput()
    private var backConnection: AVCaptureConnection?
    private var configured = false
    private var wantBack = false
    private var observers: [NSObjectProtocol] = []

    init(frontQueue: DispatchQueue, backQueue: DispatchQueue) {
        self.frontQueue = frontQueue
        self.backQueue = backQueue
        let front = AVCaptureDevice.default(.builtInWideAngleCamera, for: .video, position: .front)
        frontDevice = front

        // Look for a front + back pair the phone can run at the same time.
        var back: AVCaptureDevice?
        let multi = AVCaptureMultiCamSession.isMultiCamSupported
        var reason: String?
        if multi, let front {
            let discovery = AVCaptureDevice.DiscoverySession(
                deviceTypes: [.builtInWideAngleCamera], mediaType: .video, position: .unspecified)
            let backCandidate = AVCaptureDevice.default(.builtInWideAngleCamera, for: .video, position: .back)
            if let b = backCandidate,
               discovery.supportedMultiCamDeviceSets.contains(where: { $0.contains(front) && $0.contains(b) }) {
                back = b
            } else {
                reason = "no supported front + back camera pair"
            }
        } else if front == nil {
            reason = "no front camera"
        } else {
            reason = "AVCaptureMultiCamSession is not supported on this iPhone"
        }
        backDevice = back
        session = back != nil ? AVCaptureMultiCamSession() : AVCaptureSession()
        support = Support(multiCamSupported: multi,
                          mode: front == nil ? "none" : (back != nil ? "multi_cam" : "front_only"),
                          frontDevice: front?.localizedName, backDevice: back?.localizedName,
                          reason: reason)
        super.init()

        let nc = NotificationCenter.default
        observers.append(nc.addObserver(forName: AVCaptureSession.wasInterruptedNotification, object: session, queue: .main) { [weak self] _ in
            self?.onStatus?("Camera paused (app not on screen). Camera data logs not_detected until you return.")
        })
        observers.append(nc.addObserver(forName: AVCaptureSession.interruptionEndedNotification, object: session, queue: .main) { [weak self] _ in
            self?.onStatus?(nil)
        })
        observers.append(nc.addObserver(forName: AVCaptureSession.runtimeErrorNotification, object: session, queue: .main) { [weak self] n in
            let e = n.userInfo?[AVCaptureSessionErrorKey] as? Error
            self?.onStatus?("Camera error: \(e?.localizedDescription ?? "unknown"). Restarting…")
            self?.sessionQueue.asyncAfter(deadline: .now() + 1) { self?.session.startRunning() }
        })
    }

    deinit { observers.forEach { NotificationCenter.default.removeObserver($0) } }

    // MARK: Control (any thread; work happens on the session queue)

    func start() {
        sessionQueue.async {
            if !self.configured { self.configure() }
            if !self.session.isRunning { self.session.startRunning() }
        }
    }

    func stop() {
        sessionQueue.async {
            if self.session.isRunning { self.session.stopRunning() }
        }
    }

    /// Turn road (back camera) frames on or off. Off saves power and heat.
    func setBackEnabled(_ on: Bool) {
        sessionQueue.async {
            self.wantBack = on
            self.backConnection?.isEnabled = on
        }
    }

    /// Switch the front camera format and zoom (standard / wide view).
    /// Calls `done(ok)` on main; ok = false if the phone could not run it.
    func setFrontFormat(_ format: AVCaptureDevice.Format?, zoomToMinimum: Bool, done: @escaping (Bool) -> Void) {
        sessionQueue.async {
            guard let d = self.frontDevice else { DispatchQueue.main.async { done(false) }; return }
            let old = d.activeFormat
            self.session.beginConfiguration()
            var ok = true
            do {
                try d.lockForConfiguration()
                if let format, format != d.activeFormat { d.activeFormat = format }
                Self.set30fps(d)
                let lo = d.minAvailableVideoZoomFactor, hi = d.maxAvailableVideoZoomFactor
                d.videoZoomFactor = zoomToMinimum ? lo : min(max(1, lo), hi)
                d.unlockForConfiguration()
            } catch { ok = false }
            self.session.commitConfiguration()
            if let multi = self.session as? AVCaptureMultiCamSession, multi.hardwareCost > 1.0 {
                // Too much for the hardware together with the back camera: undo.
                self.session.beginConfiguration()
                if (try? d.lockForConfiguration()) != nil {
                    d.activeFormat = old
                    Self.set30fps(d)
                    d.unlockForConfiguration()
                }
                self.session.commitConfiguration()
                ok = false
            }
            self.support.frontFormat = Self.describe(d.activeFormat)
            DispatchQueue.main.async { done(ok) }
        }
    }

    /// Formats the front camera can use in this session (multi-cam needs multi-cam formats).
    var frontFormats: [AVCaptureDevice.Format] {
        guard let d = frontDevice else { return [] }
        return d.formats.filter { f in
            (!isMultiCam || f.isMultiCamSupported)
                && f.videoSupportedFrameRateRanges.contains { $0.maxFrameRate >= 30 && $0.minFrameRate <= 30 }
                && CMFormatDescriptionGetMediaSubType(f.formatDescription) == kCVPixelFormatType_420YpCbCr8BiPlanarFullRange
        }
    }

    /// Field of view across the upright (portrait) image, degrees.
    static func portraitHorizontalFov(_ d: AVCaptureDevice?) -> Double? {
        guard let d else { return nil }
        let dims = CMVideoFormatDescriptionGetDimensions(d.activeFormat.formatDescription)
        let long = Double(max(dims.width, dims.height)), short = Double(min(dims.width, dims.height))
        let longFov = Double(d.activeFormat.videoFieldOfView) * .pi / 180
        guard longFov > 0, long > 0 else { return nil }
        // The digital zoom narrows the view.
        let z = Double(d.videoZoomFactor)
        return 2 * atan(tan(longFov / 2) * short / long / max(1, z)) * 180 / .pi
    }

    static func describe(_ f: AVCaptureDevice.Format) -> String {
        let d = CMVideoFormatDescriptionGetDimensions(f.formatDescription)
        return "\(d.width)x\(d.height)@30"
    }

    // MARK: Setup (session queue)

    private func configure() {
        configured = true
        guard let front = frontDevice else { return }
        let settings: [String: Any] = [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_420YpCbCr8BiPlanarFullRange]
        for out in [frontOutput, backOutput] {
            out.videoSettings = settings
            out.alwaysDiscardsLateVideoFrames = true
        }
        frontOutput.setSampleBufferDelegate(self, queue: frontQueue)
        backOutput.setSampleBufferDelegate(self, queue: backQueue)

        session.beginConfiguration()
        defer {
            session.commitConfiguration()
            if let multi = session as? AVCaptureMultiCamSession {
                support.hardwareCost = (Double(multi.hardwareCost) * 100).rounded() / 100
                support.systemPressureCost = (Double(multi.systemPressureCost) * 100).rounded() / 100
            }
        }

        if let multi = session as? AVCaptureMultiCamSession, let back = backDevice {
            guard let fIn = try? AVCaptureDeviceInput(device: front),
                  let bIn = try? AVCaptureDeviceInput(device: back),
                  multi.canAddInput(fIn), multi.canAddInput(bIn) else {
                support.mode = "front_only"; support.reason = "could not add both cameras"
                return
            }
            multi.addInputWithNoConnections(fIn)
            multi.addInputWithNoConnections(bIn)
            multi.addOutputWithNoConnections(frontOutput)
            multi.addOutputWithNoConnections(backOutput)
            pickFormat(front, preferWidth: 1280)
            pickFormat(back, preferWidth: 1280)
            if let p = fIn.ports(for: .video, sourceDeviceType: front.deviceType, sourceDevicePosition: .front).first {
                let c = AVCaptureConnection(inputPorts: [p], output: frontOutput)
                if multi.canAddConnection(c) { multi.addConnection(c); frontOrientation = Self.upright(c) }
            }
            if let p = bIn.ports(for: .video, sourceDeviceType: back.deviceType, sourceDevicePosition: .back).first {
                let c = AVCaptureConnection(inputPorts: [p], output: backOutput)
                if multi.canAddConnection(c) {
                    multi.addConnection(c)
                    backOrientation = Self.upright(c)
                    c.isEnabled = wantBack
                    backConnection = c
                }
            }
            if multi.hardwareCost > 1.0 {
                // Lower the back camera to 15 fps to fit the hardware budget.
                if (try? back.lockForConfiguration()) != nil {
                    back.activeVideoMinFrameDuration = CMTime(value: 1, timescale: 15)
                    back.activeVideoMaxFrameDuration = CMTime(value: 1, timescale: 15)
                    back.unlockForConfiguration()
                }
            }
            support.frontFormat = Self.describe(front.activeFormat)
            support.backFormat = Self.describe(back.activeFormat)
        } else {
            guard let fIn = try? AVCaptureDeviceInput(device: front), session.canAddInput(fIn),
                  session.canAddOutput(frontOutput) else { support.mode = "none"; return }
            session.addInput(fIn)
            session.addOutput(frontOutput)
            pickFormat(front, preferWidth: 1280)
            if let c = frontOutput.connection(with: .video) { frontOrientation = Self.upright(c) }
            support.frontFormat = Self.describe(front.activeFormat)
        }
    }

    /// 30 fps format closest to `preferWidth` on its long edge.
    private func pickFormat(_ d: AVCaptureDevice, preferWidth: Int32) {
        let candidates = d.formats.filter { f in
            (!isMultiCam || f.isMultiCamSupported)
                && f.videoSupportedFrameRateRanges.contains { $0.maxFrameRate >= 30 && $0.minFrameRate <= 30 }
                && CMFormatDescriptionGetMediaSubType(f.formatDescription) == kCVPixelFormatType_420YpCbCr8BiPlanarFullRange
        }
        let best = candidates.min { a, b in
            let da = CMVideoFormatDescriptionGetDimensions(a.formatDescription)
            let db = CMVideoFormatDescriptionGetDimensions(b.formatDescription)
            // Prefer 16:9 at the requested width, then the closest width.
            func score(_ x: CMVideoDimensions) -> Int32 {
                abs(max(x.width, x.height) - preferWidth) + (x.width * 9 == x.height * 16 ? 0 : 10_000)
            }
            return score(da) < score(db)
        }
        guard (try? d.lockForConfiguration()) != nil else { return }
        if let best { d.activeFormat = best }
        Self.set30fps(d)
        d.unlockForConfiguration()
    }

    private static func set30fps(_ d: AVCaptureDevice) {
        let t = CMTime(value: 1, timescale: 30)
        if d.activeFormat.videoSupportedFrameRateRanges.contains(where: { $0.maxFrameRate >= 30 && $0.minFrameRate <= 30 }) {
            d.activeVideoMinFrameDuration = t
            d.activeVideoMaxFrameDuration = t
        }
    }

    /// Rotate frames to portrait in the connection and turn mirroring off.
    private static func upright(_ c: AVCaptureConnection) -> CGImagePropertyOrientation {
        if c.isVideoMirroringSupported {
            c.automaticallyAdjustsVideoMirroring = false
            c.isVideoMirrored = false
        }
        if c.isVideoRotationAngleSupported(90) {
            c.videoRotationAngle = 90
            return .up
        }
        return .right   // landscape buffers: Vision and clips rotate them instead
    }

    // MARK: Frames

    func captureOutput(_ output: AVCaptureOutput, didOutput sampleBuffer: CMSampleBuffer,
                       from connection: AVCaptureConnection) {
        var pts = sampleBuffer.presentationTimeStamp
        if let clock = session.synchronizationClock {
            pts = CMSyncConvertTime(pts, from: clock, to: CMClockGetHostTimeClock())
        }
        let uptime = pts.seconds   // host time clock = system uptime, like Core Motion
        if output === frontOutput { onFront?(sampleBuffer, uptime) } else { onBack?(sampleBuffer, uptime) }
    }
}

extension CameraRig: @unchecked Sendable {}
