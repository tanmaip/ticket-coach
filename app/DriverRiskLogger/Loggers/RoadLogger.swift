// Copyright (c) 2026 Tanmai Potluri
// SPDX-License-Identifier: Apache-2.0

import Foundation
import AVFoundation
import CoreLocation
import CoreImage
import UIKit

/// What the screens show about the road camera.
struct RoadLiveState {
    var status = "off"
    var leadDistanceM: Double?
    var laneOffsetM: Double?
    var vehicles: [CGRect] = []
    var leadBox: CGRect?
    var laneLines: [(CGPoint, CGPoint)] = []
    var speedLimit: Int?
}

/// road.jsonl (and optional road.csv): one line per second from the back camera.
///
/// Text values, so a missing value is never confused with a negative one:
/// - not_supported: the phone cannot do this at all (no simultaneous cameras,
///   no object model, or the signal cannot be seen from a road camera).
/// - not_detected: supported, but nothing could be measured this second
///   (no frames, road camera dropped for heat, lanes not visible, ...).
/// `road_status` says why: ok, not_supported, dropped_heat, dropped_battery, cameras_off_heat.
final class RoadLogger: ObservableObject {
    static let header = [
        "trip_id", "timestamp_ms",
        "road_status",
        "lead_vehicle_flag", "lead_vehicle_distance_m", "lead_vehicle_ttc_s", "lead_vehicle_headway_s",
        "lane_offset_m", "lane_departure_flag", "lane_change_flag", "turn_signal_state",
        "cut_in_flag", "cut_in_gap_m",
        "vehicle_count", "traffic_density", "traffic_flow",
        "weather", "weather_confidence",
        "visibility", "visibility_contrast", "glare_flag", "blown_out_share", "road_exposure_ev",
        "traffic_light_state", "stop_sign_flag",
        "pedestrian_or_cyclist_flag",
        "posted_speed_limit", "posted_speed_limit_unit", "posted_speed_limit_read_time", "posted_speed_limit_confidence",
        "road_frame_count",
    ]
    static let ns = "not_supported", nd = "not_detected"

    /// Thresholds for road safety events (also written to metadata settings).
    static let followingHeadwayS = 1.0
    static let followingMinS = 3.0
    static let followingMinSpeedMps = 35 / 3.6
    static let nearCollisionTtcS = 1.5
    static let departureOffsetM = 0.9

    let queue = DispatchQueue(label: "RoadLogger", qos: .userInitiated)
    private let analysisQueue = DispatchQueue(label: "RoadLogger.analysis", qos: .utility)
    private let textQueue = DispatchQueue(label: "RoadLogger.text", qos: .utility)

    weak var rig: CameraRig?
    weak var clipSink: ClipRecorder?
    /// Road safety events (label, start ms, end ms), called on the road queue.
    var onEvent: ((BehaviorLabel, Int64, Int64) -> Void)?

    // MARK: Main-thread state
    @Published private(set) var live = RoadLiveState()
    @Published private(set) var previewImage: UIImage?
    private var previewUsers = 0
    private var tripActive = false
    private var dropped: String?          // reason, while road processing is dropped

    // MARK: Road-queue state
    private let analyzer: RoadAnalyzer
    private let signReader = SpeedSignReader()
    private let weather = WeatherClassifier()
    private let ciContext = CIContext(options: [.cacheIntermediates: false])
    private var writer: RowWriter?
    private var tripId = ""
    private var supported = true
    private var status = "ok"
    private var nextEmitMs: Int64?
    private var gapTimer: DispatchSourceTimer?
    private var frames: [RoadFrame] = []           // analyses in the current second
    private var analysisInFlight = false
    private var textInFlight = false
    private var lastAnalysis: TimeInterval = 0
    private var lastText: TimeInterval = 0
    private var lastWeather: TimeInterval = 0
    private var lastPreview: TimeInterval = 0
    private var wantPreview = false

    // Temporal state
    private struct Track {
        var id: Int
        var box: CGRect
        var lastSeen: TimeInterval
        var history: [(t: TimeInterval, inLane: Bool, d: Double?)]
    }
    private var tracks: [Track] = []
    private var nextTrackId = 1
    private var leadId: Int?
    private var cutIn: (gap: Double?, at: TimeInterval)?
    private var lastOffset: (t: TimeInterval, v: Double)?
    private var departureSince: TimeInterval?
    private var departureActive: (startMs: Int64, lastMs: Int64)?
    private var laneChangeAt: TimeInterval?
    private var nearCollisionSince: Int64?
    private var nearCollisionReported = false
    private var followingSince: Int64?
    private var followingReported = false
    private var speeds: [(ms: Int64, v: Double)] = []
    private var weatherNow: (String, Double, TimeInterval)?
    private var schoolSeenAt: TimeInterval = -1000
    private var pendingSign: (value: Int, firstMs: Int64, count: Int, confSum: Double, lastT: TimeInterval)?
    private var postedLimit: (value: Int, readMs: Int64, confidence: Double)?

    init() {
        analyzer = RoadAnalyzer()
    }

    var modelAvailable: Bool { analyzer.modelAvailable }

    // MARK: Control (main thread)

    /// - supported: the phone runs front + back cameras together.
    @MainActor
    func startTrip(tripId: String, writer: RowWriter, supported: Bool) {
        queue.sync {
            self.tripId = tripId
            self.writer = writer
            self.supported = supported
            self.status = supported ? (self.dropped ?? "ok") : "not_supported"
            self.frames = []
            self.tracks = []
            self.speeds = []
            self.postedLimit = nil
            self.pendingSign = nil
            self.departureActive = nil
            let now = SharedClock.nowMs()
            self.nextEmitMs = now - now % 1000
            let t = DispatchSource.makeTimerSource(queue: queue)
            t.schedule(deadline: .now() + 1, repeating: 1)
            t.setEventHandler { [weak self] in
                guard let self else { return }
                let now = SharedClock.nowMs()
                self.emitThrough(now - now % 1000)
            }
            t.resume()
            self.gapTimer = t
        }
        tripActive = true
        updateBackCamera()
    }

    @MainActor
    func stopTrip() {
        tripActive = false
        queue.sync {
            gapTimer?.cancel()
            gapTimer = nil
            let now = SharedClock.nowMs()
            emitThrough(now - now % 1000 + 1000)
            if let d = departureActive { onEvent?(.laneDeparture, d.startMs, d.lastMs); departureActive = nil }
            nextEmitMs = nil
            writer = nil
        }
        updateBackCamera()
    }

    @MainActor
    func acquirePreview() { previewUsers += 1; queue.async { self.wantPreview = true }; updateBackCamera() }

    @MainActor
    func releasePreview() {
        previewUsers = max(0, previewUsers - 1)
        if previewUsers == 0 { queue.async { self.wantPreview = false }; previewImage = nil }
        updateBackCamera()
    }

    /// Drop road processing (heat, low battery, cameras off), or resume with nil.
    @MainActor
    func setDropped(_ reason: String?) {
        dropped = reason
        queue.async { if self.supported { self.status = reason ?? "ok" } }
        updateBackCamera()
    }

    @MainActor
    private func updateBackCamera() {
        let on = (tripActive || previewUsers > 0) && dropped == nil
        rig?.setBackEnabled(on)
        if !on {
            var l = RoadLiveState()
            l.status = dropped ?? "off"
            live = l
        }
    }

    /// GPS speed for traffic flow, headway and events.
    func addLocation(_ loc: CLLocation) {
        guard loc.speed >= 0 else { return }
        let ms = SharedClock.ms(from: loc.timestamp), v = loc.speed
        queue.async {
            self.speeds.append((ms, v))
            if self.speeds.count > 400 { self.speeds.removeFirst(self.speeds.count - 400) }
        }
    }

    // MARK: Frames (road queue)

    func handleBack(_ sb: CMSampleBuffer, uptime t: TimeInterval) {
        guard let pb = CMSampleBufferGetImageBuffer(sb) else { return }
        clipSink?.append(pb, uptime: t, stream: .road)
        guard let rig else { return }
        let orientation = rig.backOrientation
        let hfov = CameraRig.portraitHorizontalFov(rig.backDevice)

        if !analysisInFlight && t - lastAnalysis >= 0.2 {      // ~5 Hz
            analysisInFlight = true
            lastAnalysis = t
            let preview = wantPreview && t - lastPreview >= 0.33
            if preview { lastPreview = t }
            let ev = Self.ev100(rig.backDevice)
            analysisQueue.async {
                var f = self.analyzer.analyze(pb, orientation: orientation, uptime: t, hfovDeg: hfov)
                f.ev100 = ev
                var image: UIImage?
                if preview {
                    let ci = CIImage(cvPixelBuffer: pb).oriented(orientation)
                    let s = 300 / max(1, ci.extent.width)
                    let scaled = ci.transformed(by: CGAffineTransform(scaleX: s, y: s))
                    if let cg = self.ciContext.createCGImage(scaled, from: scaled.extent) { image = UIImage(cgImage: cg) }
                }
                self.queue.async {
                    self.analysisInFlight = false
                    self.merge(f)
                    if let image { DispatchQueue.main.async { self.previewImage = image } }
                }
            }
        }
        if writer != nil && !textInFlight && t - lastText >= 1.0 {   // sign reading ~1 Hz, trips only
            textInFlight = true
            lastText = t
            let doWeather = t - lastWeather >= 5
            if doWeather { lastWeather = t }
            textQueue.async {
                let signs = self.signReader.read(pb, orientation: orientation)
                let w = doWeather ? self.weather.classify(pb, orientation: orientation) : nil
                self.queue.async {
                    self.textInFlight = false
                    self.mergeSigns(signs, t: t)
                    if doWeather { self.weatherNow = w.map { ($0.0, $0.1, t) } }
                }
            }
        }
    }

    private static func ev100(_ d: AVCaptureDevice?) -> Double? {
        guard let d else { return nil }
        let t = d.exposureDuration.seconds, iso = Double(d.iso), n = Double(d.lensAperture)
        guard t > 0, iso > 0, n > 0 else { return nil }
        return log2(n * n / t) - log2(iso / 100)
    }

    // MARK: Temporal logic (road queue)

    private func merge(_ f: RoadFrame) {
        let t = f.uptime, ms = SharedClock.ms(fromUptime: t)
        frames.append(f)
        if nextEmitMs == nil && frames.count > 10 { frames.removeFirst(frames.count - 10) }   // no trip: preview only
        let speed = currentSpeed(ms)

        // Track vehicles (greedy IoU) and find the lead vehicle in our lane.
        var updated: [Track] = []
        var used = Set<Int>()
        for v in f.vehicles {
            let inLane = inOwnLane(v.box, lane: f.lane)
            var best: (Int, CGFloat)?
            for (i, tr) in tracks.enumerated() where !used.contains(i) {
                let iou = Self.iou(tr.box, v.box)
                if iou > 0.3, iou > (best?.1 ?? 0) { best = (i, iou) }
            }
            var tr: Track
            if let (i, _) = best {
                used.insert(i)
                tr = tracks[i]
                tr.box = v.box
            } else {
                tr = Track(id: nextTrackId, box: v.box, lastSeen: t, history: [])
                nextTrackId += 1
            }
            tr.lastSeen = t
            tr.history.append((t, inLane, v.distanceM))
            tr.history.removeAll { t - $0.t > 4 }
            updated.append(tr)
        }
        // Keep unmatched tracks briefly (a missed detection).
        tracks = updated + tracks.enumerated().filter { !used.contains($0.offset) && t - $0.element.lastSeen < 0.6 }.map(\.element)

        let lead = updated
            .filter { $0.history.last?.inLane == true && ($0.history.last?.d ?? 999) < 80 }
            .max { $0.box.maxY < $1.box.maxY }
        if let lead, lead.id != leadId {
            // A new lead that was outside our lane within the last 3 s is a cut-in.
            let wasOutside = lead.history.dropLast().filter { t - $0.t <= 3 && !$0.inLane }.count >= 2
            if wasOutside, let d = lead.history.last?.d, d < 40 { cutIn = (d, t) }
        }
        leadId = lead?.id

        // Near collision: TTC below the limit on two analyses in a row.
        if let lead, let ttc = Self.ttc(lead), ttc < Self.nearCollisionTtcS, (lead.history.last?.d ?? 99) < 25 {
            if nearCollisionSince == nil { nearCollisionSince = ms }
            else if !nearCollisionReported, let s = nearCollisionSince {
                nearCollisionReported = true
                onEvent?(.nearCollision, s, ms)
            }
        } else {
            nearCollisionSince = nil
            nearCollisionReported = false
        }

        // Following distance: time headway under 1 s for 3 s at speed.
        if let lead, let d = lead.history.last?.d, let v = speed, v >= Self.followingMinSpeedMps, d / v < Self.followingHeadwayS {
            if followingSince == nil { followingSince = ms }
            if !followingReported, let s = followingSince, Double(ms - s) / 1000 >= Self.followingMinS {
                followingReported = true
                onEvent?(.followingDistance, s, ms)
            }
        } else {
            followingSince = nil
            followingReported = false
        }

        // Lanes: departure when a wheel reaches the line; a jump of the lane
        // centre to the other side is our own lane change.
        if let lane = f.lane {
            let off = lane.offsetM
            if let last = lastOffset, t - last.t < 1.0, abs(off - last.v) > 1.8, (off > 0) != (last.v > 0) {
                laneChangeAt = t
                departureActive = nil      // intentional lane change, not a departure
                departureSince = nil
            }
            if abs(off) > Self.departureOffsetM {
                if departureSince == nil { departureSince = t }
                if let s = departureSince, t - s >= 0.4 {
                    if departureActive == nil { departureActive = (SharedClock.ms(fromUptime: s), ms) }
                    departureActive?.lastMs = ms
                }
            } else {
                departureSince = nil
                // A departure that ended without a lane change within 2 s.
                if let d = departureActive, Double(ms - d.lastMs) / 1000 > 2 {
                    onEvent?(.laneDeparture, d.startMs, d.lastMs)
                    departureActive = nil
                }
            }
            lastOffset = (t, off)
        }

        if wantPreview {
            var l = RoadLiveState()
            l.status = status
            l.vehicles = f.vehicles.map(\.box)
            l.leadBox = lead?.box
            l.leadDistanceM = lead?.history.last?.d
            l.laneOffsetM = f.lane?.offsetM
            if let lane = f.lane {
                func pts(_ c: (a: Double, b: Double)) -> (CGPoint, CGPoint) {
                    (CGPoint(x: c.a + c.b * 0.55, y: 0.55), CGPoint(x: c.a + c.b * 0.92, y: 0.92))
                }
                l.laneLines = [pts(lane.left), pts(lane.right)]
            }
            l.speedLimit = postedLimit?.value
            DispatchQueue.main.async { self.live = l }
        }
    }

    private func mergeSigns(_ r: SpeedSignReader.Result, t: TimeInterval) {
        if r.sawSchool { schoolSeenAt = t }
        let ms = SharedClock.ms(fromUptime: t)
        for read in r.reads {
            // Never let a school-zone limit through: low values right after a SCHOOL sign are ignored.
            if t - schoolSeenAt < 15 && read.value <= 25 { continue }
            if var p = pendingSign, p.value == read.value, t - p.lastT <= 4 {
                p.count += 1; p.confSum += read.confidence; p.lastT = t
                pendingSign = p
                if p.count == 2 {
                    // Confirmed by two reads: this is the new posted limit.
                    let conf = (p.confSum / Double(p.count) * 0.9 * 100).rounded() / 100
                    postedLimit = (p.value, p.firstMs, conf)
                }
            } else {
                pendingSign = (read.value, ms, 1, read.confidence, t)
            }
        }
    }

    private func currentSpeed(_ ms: Int64) -> Double? {
        guard let last = speeds.last, ms - last.ms < 3000 else { return nil }
        return last.v
    }

    /// Inside our lane: between the lane lines at the vehicle's bottom edge,
    /// or the centre corridor of the image when no lanes are visible.
    private func inOwnLane(_ box: CGRect, lane: RoadFrame.Lane?) -> Bool {
        let x = Double(box.midX), y = Double(box.maxY)
        if let lane {
            let l = lane.left.a + lane.left.b * y, r = lane.right.a + lane.right.b * y
            if r > l { return x > l && x < r }
        }
        return abs(x - 0.5) < 0.12
    }

    /// Time to collision from the lead's distance trend over the last 1.5 s.
    private static func ttc(_ tr: Track) -> Double? {
        let pts = tr.history.compactMap { h in h.d.map { (h.t, $0) } }.filter { (tr.history.last?.t ?? 0) - $0.0 <= 1.5 }
        guard pts.count >= 3, let last = pts.last else { return nil }
        let n = Double(pts.count)
        let st = pts.reduce(0) { $0 + $1.0 }, sd = pts.reduce(0) { $0 + $1.1 }
        let stt = pts.reduce(0) { $0 + $1.0 * $1.0 }, std = pts.reduce(0) { $0 + $1.0 * $1.1 }
        let den = n * stt - st * st
        guard abs(den) > 1e-9 else { return nil }
        let slope = (n * std - st * sd) / den      // m/s, negative = closing
        guard slope < -0.5 else { return nil }
        return last.1 / -slope
    }

    private static func iou(_ a: CGRect, _ b: CGRect) -> CGFloat {
        let i = a.intersection(b)
        guard !i.isNull else { return 0 }
        let inter = i.width * i.height
        return inter / (a.width * a.height + b.width * b.height - inter)
    }

    // MARK: Output (road queue)

    private func emitThrough(_ endExclusive: Int64) {
        guard var next = nextEmitMs else { return }
        var n = 0
        while next < endExclusive && n < 6 * 3600 {
            let inSecond = frames.filter { SharedClock.ms(fromUptime: $0.uptime) < next + 1000 }
            frames.removeAll { SharedClock.ms(fromUptime: $0.uptime) < next + 1000 }
            writer?.writeRow(row(next, inSecond))
            next += 1000
            n += 1
        }
        nextEmitMs = next
    }

    private func row(_ startMs: Int64, _ fs: [RoadFrame]) -> [String] {
        let ns = Self.ns, nd = Self.nd
        func r(_ v: Double?, _ d: Int) -> String { v.map { CSVField.num($0, d) } ?? nd }
        let flow = trafficFlow(startMs)
        let limit = postedLimit

        guard supported else {
            var cells = [tripId, String(startMs), "not_supported"]
            cells += Array(repeating: ns, count: Self.header.count - 4)
            cells.append("0")
            return cells
        }
        guard let f = fs.last else {
            // Supported, but nothing analysed this second.
            return [tripId, String(startMs), status,
                    nd, nd, nd, nd,
                    nd, nd, nd, ns,
                    nd, nd,
                    nd, nd, flow,
                    nd, nd,
                    nd, nd, nd, nd, nd,
                    nd, nd,
                    nd,
                    limit.map { String($0.value) } ?? nd, limit != nil ? "mph" : nd,
                    limit.map { RFC3339.string(ms: $0.readMs) } ?? nd, limit.map { CSVField.num($0.confidence, 2) } ?? nd,
                    "0"]
        }
        let model = analyzer.modelAvailable
        let t = f.uptime
        let speed = currentSpeed(startMs + 999)

        // Lead vehicle
        var leadFlag = model ? "0" : ns, leadDist = model ? nd : ns, leadTtc = model ? nd : ns, headway = model ? nd : ns
        if model, let id = leadId, let lead = tracks.first(where: { $0.id == id }), t - lead.lastSeen < 1 {
            leadFlag = "1"
            leadDist = r(lead.history.last?.d, 1)
            leadTtc = Self.ttc(lead).map { CSVField.num($0, 1) } ?? "not_closing"
            if let d = lead.history.last?.d, let v = speed, v > 2 { headway = CSVField.num(d / v, 2) }
        }

        // Lanes
        let lanes = fs.compactMap(\.lane)
        let offset = lanes.last.map { CSVField.num($0.offsetM, 2) } ?? nd
        let departure = lanes.isEmpty ? nd : CSVField.flag(lanes.contains { abs($0.offsetM) > Self.departureOffsetM })
        let changed = laneChangeAt.map { t - $0 < 1.0 } ?? false
        let laneChange = lanes.isEmpty && !changed ? nd : CSVField.flag(changed)

        // Cut-in
        var cutFlag = model ? "0" : ns, cutGap = model ? nd : ns
        if model, let c = cutIn, t - c.at < 1.0 { cutFlag = "1"; cutGap = r(c.gap, 1) }

        // Density
        let vehicles = f.vehicles.filter { ($0.distanceM ?? 0) < 60 }
        let close = vehicles.filter { ($0.distanceM ?? 99) < 15 }.count
        let density = !model ? ns : (vehicles.count >= 7 || close >= 3 ? "high" : (vehicles.count <= 2 && close == 0 ? "low" : "medium"))

        // Weather, visibility, glare
        let glare = f.upperBlownShare > 0.03
        var weatherLabel = nd, weatherConf = nd
        if let w = weatherNow, t - w.2 < 15 {
            weatherLabel = w.0; weatherConf = CSVField.num(w.1, 2)
        } else if glare {
            weatherLabel = "glare"; weatherConf = CSVField.num(min(1, f.upperBlownShare * 10), 2)
        } else if (f.ev100 ?? 0) > 6 {
            // Daylight with no sign of precipitation or fog.
            weatherLabel = f.contrast < 0.12 ? "fog" : "clear"
            weatherConf = f.contrast < 0.12 ? "0.40" : "0.60"
        }
        let visibility = f.contrast > 0.25 ? "good" : (f.contrast > 0.12 ? "reduced" : "poor")

        let light = !model ? ns : (fs.compactMap(\.trafficLight).last ?? "none")
        let stop = !model ? ns : CSVField.flag(fs.contains { $0.stopSign })
        let vru = CSVField.flag(fs.contains { $0.pedestrianNearby || $0.cyclistNearby })

        return [tripId, String(startMs), status,
                leadFlag, leadDist, leadTtc, headway,
                offset, departure, laneChange, ns,
                cutFlag, cutGap,
                model ? String(vehicles.count) : ns, density, flow,
                weatherLabel, weatherConf,
                visibility, CSVField.num(f.contrast, 2), CSVField.flag(glare), CSVField.num(f.blownShare, 3),
                r(f.ev100, 1),
                light, stop,
                vru,
                limit.map { String($0.value) } ?? nd, limit != nil ? "mph" : nd,
                limit.map { RFC3339.string(ms: $0.readMs) } ?? nd, limit.map { CSVField.num($0.confidence, 2) } ?? nd,
                String(fs.count)]
    }

    /// From GPS speed: complete stop, stop and go, slow, or free flow.
    private func trafficFlow(_ ms: Int64) -> String {
        let recent = speeds.filter { ms - $0.ms <= 60_000 && $0.ms <= ms + 1000 }
        guard let last = recent.last, ms + 1000 - last.ms < 5000 else { return Self.nd }
        let last3 = recent.filter { last.ms - $0.ms <= 3000 }
        if last3.allSatisfy({ $0.v < 0.5 }) && (last3.first.map { last.ms - $0.ms >= 2000 } ?? false) { return "complete_stop" }
        // Stops separated by movement in the last minute.
        var stops = 0, moving = false
        for s in recent {
            if s.v > 3 { moving = true } else if s.v < 1, moving { stops += 1; moving = false }
        }
        if stops >= 2 && last.v < 8 { return "stop_and_go" }
        let last30 = recent.filter { last.ms - $0.ms <= 30_000 }
        let mean = last30.map(\.v).reduce(0, +) / Double(max(1, last30.count))
        return mean < 30 / 3.6 ? "slow" : "free_flow"
    }
}

extension RoadLogger: @unchecked Sendable {}
