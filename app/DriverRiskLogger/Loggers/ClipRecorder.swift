// Copyright (c) 2026 Tanmai Potluri
// SPDX-License-Identifier: Apache-2.0

import Foundation
import AVFoundation
import VideoToolbox
import CoreMedia
import UIKit

/// The two video streams Record Now keeps.
enum ClipStream: String, CaseIterable {
    case driver, road
}

/// Dashcam-style "Record Now" for both cameras.
///
/// While a trip runs, every driver-camera and road-camera frame is H.264-encoded
/// in hardware, and the last ~20 s of each stream is kept in memory as
/// *compressed* video (a few MB per stream). Record Now takes both buffers,
/// keeps adding frames for 20 more seconds, then writes two files into the trip
/// folder on a background queue:
///   <trip_id>_clip_<tap_ms>.mp4        driver-facing
///   <trip_id>_clip_<tap_ms>_road.mp4   road-facing
/// Both are linked by the same entry in markers.json.
///
/// Safety: frames are handed over without blocking the camera queues and are
/// dropped if the encoder falls behind, so nothing here can slow the logging.
/// When the phone is seriously hot, buffering pauses and taps are skipped
/// (and logged as skipped).
final class ClipRecorder: ObservableObject {
    static let preRollS = 20.0
    static let postRollS = 20.0
    /// Extra taps extend the clip, but never past this long after the first tap.
    static let maxPostRollS = 60.0

    enum Phase: Equatable {
        case off
        case buffering
        case recording(until: Date)
        case saving
    }

    struct Banner: Equatable {
        let id = UUID()
        var text: String
        var ok: Bool
    }

    // MARK: Main-thread state
    @Published private(set) var phase: Phase = .off
    /// Seconds buffered per stream.
    @Published private(set) var bufferedSeconds: [ClipStream: Double] = [:]
    @Published private(set) var heatPaused = false
    @Published var banner: Banner?
    private var healthWriter: RowWriter?
    private var markersMain: MarkerLog?
    private var tripIdMain = ""
    private var folderMain: URL?

    // MARK: Recorder-queue state
    private let queue = DispatchQueue(label: "ClipRecorder", qos: .utility)
    private let writeQueue = DispatchQueue(label: "ClipRecorder.write", qos: .utility)
    private var streams: [ClipStream: StreamState] = [.driver: StreamState(), .road: StreamState()]
    private var clip: PendingClip?
    private var running = false
    private var hot = false
    private var lastThermalCheck: TimeInterval = 0
    private var lastBufferPublish: TimeInterval = 0
    private var writesInFlight = 0
    private var stopCompletion: (() -> Void)?

    // Shared between the camera queues, the encoder callbacks and the recorder queue.
    private let flagLock = NSLock()
    private var acceptFrames = false
    private var pendingFrames: [ClipStream: Int] = [:]
    private var transforms: [ClipStream: CGAffineTransform] = [:]

    private final class StreamState {
        var session: VTCompressionSession?
        var size = CGSize.zero
        var ring: [CMSampleBuffer] = []
    }

    private final class PendingClip {
        struct Tap {
            var ms: Int64
            var battery: String
            var thermal: String
            var status: String
        }
        let tapMs: Int64
        let out: Outputs
        let firstTapUptime: TimeInterval
        var forwardEnd: TimeInterval
        var samples: [ClipStream: [CMSampleBuffer]]
        var taps: [Tap]
        init(tapMs: Int64, out: Outputs, firstTapUptime: TimeInterval,
             samples: [ClipStream: [CMSampleBuffer]], tap: Tap) {
            self.tapMs = tapMs
            self.out = out
            self.firstTapUptime = firstTapUptime
            self.forwardEnd = firstTapUptime + ClipRecorder.postRollS
            self.samples = samples
            self.taps = [tap]
        }
        func fileName(_ s: ClipStream) -> String {
            s == .driver ? "\(out.tripId)_clip_\(tapMs).mp4" : "\(out.tripId)_clip_\(tapMs)_road.mp4"
        }
    }

    /// The files of the trip a tap belongs to (so a clip finishing after the
    /// trip ended still lands in the right trip).
    private struct Outputs: Sendable {
        var tripId: String
        var folder: URL?
        var markers: MarkerLog?
        var health: RowWriter?
        var roadExpected: Bool
    }

    private var roadExpectedMain = false

    // MARK: - Configuration

    /// How players should rotate each stream's frames (identity when frames are already upright).
    func setTransform(_ t: CGAffineTransform, for stream: ClipStream) {
        flagLock.lock(); transforms[stream] = t; flagLock.unlock()
    }

    // MARK: - Trip lifecycle (main thread)

    /// - roadExpected: the road camera is available, so a missing road clip is worth noting.
    @MainActor
    func start(tripId: String, folder: URL, markers: MarkerLog, health: RowWriter?, roadExpected: Bool) {
        tripIdMain = tripId
        folderMain = folder
        markersMain = markers
        healthWriter = health
        roadExpectedMain = roadExpected
        phase = .buffering
        bufferedSeconds = [:]
        banner = nil
        queue.async {
            for s in self.streams.values { s.ring.removeAll() }
            self.clip = nil
            self.running = true
            self.setAccept(true)
        }
    }

    /// Stops buffering. A clip still recording is saved with what it has.
    /// `completion` runs on main once every clip is written and its markers are
    /// stored. The caller then closes the marker log and phone_health writer.
    @MainActor
    func stop(completion: @escaping () -> Void) {
        setAccept(false)
        markersMain = nil
        healthWriter = nil
        phase = .off
        bufferedSeconds = [:]
        queue.async {
            self.running = false
            if let c = self.clip { self.finish(c, note: "trip_stopped") }
            for s in self.streams.values {
                s.ring.removeAll()
                if let vt = s.session { VTCompressionSessionInvalidate(vt); s.session = nil }
            }
            let done = { DispatchQueue.main.async(execute: completion) }
            if self.writesInFlight == 0 { done() } else { self.stopCompletion = done }
        }
    }

    /// Critical heat: save any clip in progress with what it has and stop buffering.
    /// (Buffering also pauses by itself at serious heat; see `checkHeat`.)
    func stopForHeat() {
        queue.async {
            if let c = self.clip { self.finish(c, note: "stopped_early_heat") }
            for s in self.streams.values { s.ring.removeAll() }
        }
    }

    // MARK: - Record Now (main thread)

    @MainActor
    func recordNow() {
        guard phase != .off else { return }
        let ms = SharedClock.nowMs()
        let uptime = ProcessInfo.processInfo.systemUptime
        let out = Outputs(tripId: tripIdMain, folder: folderMain, markers: markersMain,
                          health: healthWriter, roadExpected: roadExpectedMain)
        let health = PhoneHealthLogger.snapshot(tripId: tripIdMain, event: "record_now_tap")
        out.health?.writeRow(health)
        let battery = health[2].isEmpty ? "unknown" : health[2]
        let thermal = health[4]

        let state = ProcessInfo.processInfo.thermalState
        if state == .serious || state == .critical {
            writeMarker(out, ms: ms, status: "skipped_thermal", battery: battery, thermal: thermal,
                        note: "phone too hot; clip not recorded to protect trip logging")
            banner = Banner(text: "Clip skipped: phone is too hot (\(thermal)). Trip logging continues.", ok: false)
            return
        }
        queue.async { self.tap(out, ms: ms, uptime: uptime, battery: battery, thermal: thermal) }
    }

    private struct FileSpan { var file: String; var startMs: Int64; var endMs: Int64 }

    private func writeMarker(_ out: Outputs, ms: Int64, driver: FileSpan? = nil, road: FileSpan? = nil,
                             status: String, battery: String, thermal: String, note: String) {
        out.markers?.add(MarkerLog.Marker(
            tripId: out.tripId, tapTimestampMs: ms,
            clipFile: driver?.file, clipStartMs: driver?.startMs, clipEndMs: driver?.endMs,
            roadClipFile: road?.file, roadClipStartMs: road?.startMs, roadClipEndMs: road?.endMs,
            status: status, batteryLevel: Double(battery), thermalState: thermal,
            note: note.isEmpty ? nil : note))
    }

    // MARK: - Frames in (camera queues)

    /// Called for every camera frame. Never blocks: hands the frame to the
    /// encoder queue, or drops it if a few are already waiting.
    func append(_ pixelBuffer: CVPixelBuffer, uptime: TimeInterval, stream: ClipStream) {
        flagLock.lock()
        guard acceptFrames, (pendingFrames[stream] ?? 0) < 4 else { flagLock.unlock(); return }
        pendingFrames[stream, default: 0] += 1
        flagLock.unlock()
        queue.async { self.encode(pixelBuffer, uptime: uptime, stream: stream) }
    }

    private func setAccept(_ on: Bool) {
        flagLock.lock(); acceptFrames = on; flagLock.unlock()
    }

    private func frameDone(_ stream: ClipStream) {
        flagLock.lock(); pendingFrames[stream] = max(0, (pendingFrames[stream] ?? 0) - 1); flagLock.unlock()
    }

    // MARK: - Encoding (recorder queue)

    private func encode(_ pb: CVPixelBuffer, uptime: TimeInterval, stream: ClipStream) {
        checkHeat(uptime)
        guard running, !hot, let st = streams[stream] else { frameDone(stream); return }

        let size = CGSize(width: CVPixelBufferGetWidth(pb), height: CVPixelBufferGetHeight(pb))
        if st.session == nil || size != st.size { makeSession(st, size: size) }
        guard let session = st.session else { frameDone(stream); return }

        let pts = CMTime(seconds: uptime, preferredTimescale: 90_000)
        let status = VTCompressionSessionEncodeFrame(
            session, imageBuffer: pb, presentationTimeStamp: pts,
            duration: CMTime(value: 1, timescale: 30), frameProperties: nil, infoFlagsOut: nil
        ) { [weak self] status, _, sample in
            guard let self else { return }
            self.frameDone(stream)
            guard status == noErr, let sample else { return }
            self.queue.async { self.received(sample, stream: stream) }
        }
        if status != noErr { frameDone(stream) }
    }

    private func makeSession(_ st: StreamState, size: CGSize) {
        if let s = st.session { VTCompressionSessionInvalidate(s) }
        st.session = nil
        st.ring.removeAll()   // old frames have a different format
        var s: VTCompressionSession?
        let err = VTCompressionSessionCreate(
            allocator: nil, width: Int32(size.width), height: Int32(size.height),
            codecType: kCMVideoCodecType_H264, encoderSpecification: nil,
            imageBufferAttributes: nil, compressedDataAllocator: nil,
            outputCallback: nil, refcon: nil, compressionSessionOut: &s)
        guard err == noErr, let s else { return }
        VTSessionSetProperty(s, key: kVTCompressionPropertyKey_RealTime, value: kCFBooleanTrue)
        VTSessionSetProperty(s, key: kVTCompressionPropertyKey_ProfileLevel, value: kVTProfileLevel_H264_Main_AutoLevel)
        VTSessionSetProperty(s, key: kVTCompressionPropertyKey_AllowFrameReordering, value: kCFBooleanFalse)
        VTSessionSetProperty(s, key: kVTCompressionPropertyKey_AverageBitRate, value: NSNumber(value: 2_500_000))
        VTSessionSetProperty(s, key: kVTCompressionPropertyKey_ExpectedFrameRate, value: NSNumber(value: 30))
        // A keyframe every second, so the 20 s buffer can be trimmed to a clean start.
        VTSessionSetProperty(s, key: kVTCompressionPropertyKey_MaxKeyFrameInterval, value: NSNumber(value: 30))
        VTSessionSetProperty(s, key: kVTCompressionPropertyKey_MaxKeyFrameIntervalDuration, value: NSNumber(value: 1))
        VTCompressionSessionPrepareToEncodeFrames(s)
        st.session = s
        st.size = size
    }

    private func received(_ sample: CMSampleBuffer, stream: ClipStream) {
        guard running, let st = streams[stream] else { return }
        if st.ring.isEmpty && !Self.isKeyframe(sample) { return }
        st.ring.append(sample)
        Self.trim(&st.ring)

        let now = sample.presentationTimeStamp.seconds
        if let c = clip {
            c.samples[stream, default: []].append(sample)
            // The driver stream ends the clip (the road stream if there is no driver video).
            let primary: ClipStream = (c.samples[.driver]?.isEmpty == false) ? .driver : .road
            if stream == primary && now >= c.forwardEnd { finish(c, note: "") }
        }

        if now - lastBufferPublish >= 1 {
            lastBufferPublish = now
            var secs: [ClipStream: Double] = [:]
            for (k, s) in streams { secs[k] = s.ring.first.map { now - $0.presentationTimeStamp.seconds } ?? 0 }
            DispatchQueue.main.async { self.bufferedSeconds = secs }
        }
    }

    /// Keep at least `preRollS` seconds, starting on a keyframe.
    private static func trim(_ ring: inout [CMSampleBuffer]) {
        guard let newest = ring.last?.presentationTimeStamp.seconds else { return }
        var cut = 0
        for (i, s) in ring.enumerated() {
            if s.presentationTimeStamp.seconds > newest - preRollS { break }
            if isKeyframe(s) { cut = i }
        }
        if cut > 0 { ring.removeFirst(cut) }
    }

    private static func isKeyframe(_ s: CMSampleBuffer) -> Bool {
        guard let atts = CMSampleBufferGetSampleAttachmentsArray(s, createIfNecessary: false) as? [[CFString: Any]],
              let first = atts.first else { return true }
        return (first[kCMSampleAttachmentKey_NotSync] as? Bool) != true
    }

    /// Once a second: pause buffering while the phone is seriously hot.
    private func checkHeat(_ uptime: TimeInterval) {
        guard uptime - lastThermalCheck >= 1 else { return }
        lastThermalCheck = uptime
        let state = ProcessInfo.processInfo.thermalState
        let nowHot = state == .serious || state == .critical
        guard nowHot != hot else { return }
        hot = nowHot
        if hot {
            for s in streams.values { s.ring.removeAll() }
            if let c = clip { finish(c, note: "stopped_early_heat") }
        }
        DispatchQueue.main.async {
            self.heatPaused = nowHot
            if nowHot { self.bufferedSeconds = [:] }
        }
    }

    // MARK: - Clips (recorder queue)

    private func tap(_ out: Outputs, ms: Int64, uptime: TimeInterval, battery: String, thermal: String) {
        guard running else { return }
        if let c = clip {
            // Tapped again while recording: extend (up to the cap), never start a second clip.
            let newEnd = min(uptime + Self.postRollS, c.firstTapUptime + Self.maxPostRollS)
            let extended = newEnd > c.forwardEnd
            c.forwardEnd = max(c.forwardEnd, newEnd)
            c.taps.append(.init(ms: ms, battery: battery, thermal: thermal,
                                status: extended ? "extended" : "in_clip_max_length"))
            let until = Date().addingTimeInterval(c.forwardEnd - ProcessInfo.processInfo.systemUptime)
            DispatchQueue.main.async {
                self.phase = .recording(until: until)
                self.banner = Banner(text: extended ? "Clip extended by 20 s" : "Clip is at its maximum length", ok: true)
            }
            return
        }
        var samples: [ClipStream: [CMSampleBuffer]] = [:]
        for (k, s) in streams where !s.ring.isEmpty { samples[k] = s.ring }
        guard !samples.isEmpty else {
            let hot = hot
            DispatchQueue.main.async {
                self.writeMarker(out, ms: ms, status: "skipped_no_video", battery: battery, thermal: thermal,
                                 note: hot ? "buffer paused for heat" : "no camera video buffered yet")
                self.banner = Banner(text: "No video buffered yet, clip skipped.", ok: false)
            }
            return
        }
        let c = PendingClip(tapMs: ms, out: out, firstTapUptime: uptime, samples: samples,
                            tap: .init(ms: ms, battery: battery, thermal: thermal, status: "saved"))
        clip = c
        scheduleWatchdog(c)
        let until = Date().addingTimeInterval(Self.postRollS)
        DispatchQueue.main.async { self.phase = .recording(until: until) }
    }

    /// If the cameras stop delivering frames (app left the screen, heat), save
    /// the clip anyway shortly after its planned end.
    private func scheduleWatchdog(_ c: PendingClip) {
        let wait = max(0.5, c.forwardEnd + 2 - ProcessInfo.processInfo.systemUptime)
        queue.asyncAfter(deadline: .now() + wait) { [weak self, weak c] in
            guard let self, let c, self.clip === c else { return }
            if ProcessInfo.processInfo.systemUptime >= c.forwardEnd + 1.5 {
                self.finish(c, note: "camera_stopped")
            } else {
                self.scheduleWatchdog(c)
            }
        }
    }

    private func finish(_ c: PendingClip, note: String) {
        if clip === c { clip = nil }
        guard let folder = c.out.folder else { return }
        writesInFlight += 1
        DispatchQueue.main.async { self.phase = .saving }
        flagLock.lock(); let transforms = self.transforms; flagLock.unlock()

        writeQueue.async {
            var spans: [ClipStream: FileSpan] = [:]
            var errors: [String] = []
            for stream in ClipStream.allCases {
                guard let samples = c.samples[stream], !samples.isEmpty else { continue }
                switch Self.writeClip(samples, name: c.fileName(stream), folder: folder,
                                      transform: transforms[stream] ?? .identity) {
                case .success(let span): spans[stream] = FileSpan(file: c.fileName(stream), startMs: span.startMs, endMs: span.endMs)
                case .failure(let e): errors.append("\(stream.rawValue): \(e.localizedDescription)")
                }
            }
            var notes = [note].filter { !$0.isEmpty } + errors
            if spans[.road] == nil && c.out.roadExpected && errors.isEmpty { notes.append("no road video") }
            if spans[.driver] == nil && errors.isEmpty { notes.append("no driver video") }
            let noteText = notes.joined(separator: "; ")

            DispatchQueue.main.async {
                if spans.isEmpty {
                    for t in c.taps {
                        self.writeMarker(c.out, ms: t.ms, status: "failed", battery: t.battery,
                                         thermal: t.thermal, note: noteText)
                    }
                    self.banner = Banner(text: "Clip could not be saved: \(noteText)", ok: false)
                } else {
                    c.out.health?.writeRow(PhoneHealthLogger.snapshot(tripId: c.out.tripId, event: "clip_saved"))
                    for t in c.taps {
                        self.writeMarker(c.out, ms: t.ms, driver: spans[.driver], road: spans[.road],
                                         status: t.status, battery: t.battery, thermal: t.thermal, note: noteText)
                    }
                    let main = spans[.driver] ?? spans[.road]!
                    let secs = Int((Double(main.endMs - main.startMs) / 1000).rounded())
                    let views = spans.keys.count == 2 ? "driver + road" : (spans[.driver] != nil ? "driver only" : "road only")
                    self.banner = Banner(text: "Clip saved (\(secs) s, \(views))", ok: true)
                    UINotificationFeedbackGenerator().notificationOccurred(.success)
                }
                self.queue.async {
                    self.writesInFlight -= 1
                    DispatchQueue.main.async {
                        // A new clip may already be recording; only leave the "saving" state.
                        if self.phase == .saving { self.phase = self.markersMain == nil ? .off : .buffering }
                    }
                    if self.writesInFlight == 0, let done = self.stopCompletion {
                        self.stopCompletion = nil
                        done()
                    }
                }
            }
        }
    }

    // MARK: - File writing (write queue)

    private struct Span { var startMs: Int64; var endMs: Int64 }

    private static func writeClip(_ all: [CMSampleBuffer], name: String, folder: URL,
                                  transform: CGAffineTransform) -> Result<Span, Error> {
        guard let first = all.first, let format = first.formatDescription else {
            return .failure(CocoaError(.fileWriteUnknown))
        }
        // Only frames in the first frame's format (the encoder is rebuilt if the size changes).
        let samples = all.filter { $0.formatDescription.map { CMFormatDescriptionEqual($0, otherFormatDescription: format) } ?? false }
        let frameDur = CMTime(value: 1, timescale: 30)
        let startPTS = first.presentationTimeStamp
        let endPTS = (samples.last?.presentationTimeStamp ?? startPTS) + frameDur
        let span = Span(startMs: SharedClock.ms(fromUptime: startPTS.seconds),
                        endMs: SharedClock.ms(fromUptime: endPTS.seconds))

        // Write to a temp file and move it in when complete, so the trip folder
        // never holds a half-written clip.
        let tmp = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString + ".mp4")
        let dest = folder.appendingPathComponent(name)
        do {
            let writer = try AVAssetWriter(outputURL: tmp, fileType: .mp4)
            let input = AVAssetWriterInput(mediaType: .video, outputSettings: nil, sourceFormatHint: format)
            input.expectsMediaDataInRealTime = false
            input.transform = transform
            writer.add(input)
            let created = AVMutableMetadataItem()
            created.identifier = .commonIdentifierCreationDate
            created.value = RFC3339.string(ms: span.startMs) as NSString
            writer.metadata = [created]

            guard writer.startWriting() else { throw writer.error ?? CocoaError(.fileWriteUnknown) }
            writer.startSession(atSourceTime: startPTS)
            for s in samples {
                while !input.isReadyForMoreMediaData {
                    if writer.status != .writing { break }
                    Thread.sleep(forTimeInterval: 0.005)
                }
                if writer.status != .writing || !input.append(s) { break }
            }
            input.markAsFinished()
            writer.endSession(atSourceTime: endPTS)
            let sem = DispatchSemaphore(value: 0)
            writer.finishWriting { sem.signal() }
            sem.wait()
            guard writer.status == .completed else { throw writer.error ?? CocoaError(.fileWriteUnknown) }
            try? FileManager.default.removeItem(at: dest)
            try FileManager.default.moveItem(at: tmp, to: dest)
            return .success(span)
        } catch {
            try? FileManager.default.removeItem(at: tmp)
            return .failure(error)
        }
    }
}

extension ClipRecorder: @unchecked Sendable {}
