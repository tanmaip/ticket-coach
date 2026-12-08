// Copyright (c) 2026 Tanmai Potluri
// SPDX-License-Identifier: Apache-2.0

import Foundation
import CoreLocation
import CoreMotion

/// Behavior labels allowed in safety_events.json (Samsara safety event shape).
enum BehaviorLabel: String, CaseIterable, Identifiable {
    case braking, acceleration, harshTurn, speeding, drowsy, mobileUsage, noSeatbelt,
         laneDeparture, followingDistance, genericDistraction, crash, nearCollision

    var id: String { rawValue }

    var name: String {
        switch self {
        case .braking: return "Harsh Braking"
        case .acceleration: return "Harsh Acceleration"
        case .harshTurn: return "Harsh Turn"
        case .speeding: return "Speeding"
        case .drowsy: return "Drowsy"
        case .mobileUsage: return "Mobile Usage"
        case .noSeatbelt: return "No Seat Belt"
        case .laneDeparture: return "Lane Departure"
        case .followingDistance: return "Following Distance"
        case .genericDistraction: return "Generic Distraction"
        case .crash: return "Crash"
        case .nearCollision: return "Near Collision"
        }
    }

    /// The labels the app itself detects: motion/GPS ones, and road-camera ones
    /// (only when the road view actually saw them). Everything else comes only
    /// from a Record Now tap, with the label chosen in Settings.
    static let automated: [BehaviorLabel] = [.braking, .acceleration, .harshTurn, .speeding,
                                             .followingDistance, .laneDeparture, .nearCollision]
}

/// Basic on-phone event detection, plus the trip summary.
///
/// Motion (mount-independent):
/// - horizontal g = user acceleration with the gravity component removed,
///   smoothed over ~0.25 s;
/// - lateral g = GPS speed × yaw rate (rotation about gravity) / 9.81;
/// - longitudinal g = what is left of the horizontal g after the lateral part,
///   and it counts as braking or acceleration depending on whether GPS speed
///   fell or rose over the last ~2 s.
/// An event needs ≥ 0.3 s over its threshold while moving faster than 10 km/h.
/// Speeding needs a speed limit set in Settings; it is never guessed.
///
/// Writes safety_events.json and safety_score.json (camelCase, Samsara shapes).
final class SafetyMonitor {
    struct Config {
        var brakeG: Double
        var accelG: Double
        var turnG: Double
        var minSpeedMps = 10 / 3.6
        var speedLimitMps: Double?       // nil = unknown → no speeding events
        var speedingMinS = 5.0
        var vehicleId: String
        var vehicleName: String
        var driverId: String?
        var driverName: String?
        var recordNowLabel: BehaviorLabel

        static func current() -> Config {
            let d = UserDefaults.standard
            func text(_ k: String) -> String? {
                let s = (d.string(forKey: k) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                return s.isEmpty ? nil : s
            }
            let limit = d.double(forKey: SettingsKey.speedLimitKmh)
            return Config(
                brakeG: d.double(forKey: SettingsKey.harshBrakeG),
                accelG: d.double(forKey: SettingsKey.harshAccelG),
                turnG: d.double(forKey: SettingsKey.harshTurnG),
                speedLimitMps: limit > 0 ? limit / 3.6 : nil,
                vehicleId: text(SettingsKey.vehicleId) ?? "test-vehicle",
                vehicleName: text(SettingsKey.vehicleName) ?? "Test vehicle",
                driverId: text(SettingsKey.driverId),
                driverName: text(SettingsKey.driverName),
                recordNowLabel: BehaviorLabel(rawValue: d.string(forKey: SettingsKey.recordNowLabel) ?? "") ?? .genericDistraction
            )
        }

        var asDictionary: [String: Double] {
            ["harsh_brake_g": brakeG, "harsh_accel_g": accelG, "harsh_turn_g": turnG,
             "event_min_speed_kmh": minSpeedMps * 3.6, "speed_limit_kmh": (speedLimitMps ?? 0) * 3.6,
             "speeding_min_s": speedingMinS]
        }
    }

    struct Event {
        var timeMs: Int64
        var endMs: Int64
        var label: BehaviorLabel
        var source: String          // "automated" or "userGenerated"
        var maxG: Double
    }

    private struct Fix { var ms: Int64; var lat: Double; var lon: Double; var speed: Double? }

    /// One harsh-event candidate type being tracked in the motion stream.
    private struct Episode {
        var overSince: Int64?
        var activeStart: Int64?
        var lastOver: Int64 = 0
        var peak = 0.0
    }

    let tripId: String
    let folder: URL
    let config: Config
    private let queue = DispatchQueue(label: "SafetyMonitor", qos: .utility)

    // Queue state
    private var fixes: [Fix] = []
    private var lastGoodFix: Fix?
    private var distanceM = 0.0
    private var drivenMs: Int64 = 0
    private var overLimitMs: Int64 = 0
    private var speedingStart: Int64?
    private var speedingReported = false
    private var events: [Event] = []
    private var peakBySecond: [Int64: Double] = [:]
    private var lastMotionMs: Int64?
    private var hSmooth = 0.0
    private var yawSmooth = 0.0
    private var brake = Episode(), accel = Episode(), turn = Episode()
    private var pendingWrite = false

    init(tripId: String, folder: URL, config: Config) {
        self.tripId = tripId
        self.folder = folder
        self.config = config
        queue.async { self.writeFiles() }
    }

    static let fileNames = ["safety_events.json", "safety_score.json"]

    // MARK: Inputs (any thread)

    func addMotion(_ m: CMDeviceMotion) {
        let ms = SharedClock.ms(fromUptime: m.timestamp)
        let ua = m.userAcceleration, g = m.gravity, r = m.rotationRate
        addMotion(ms: ms, ua: (ua.x, ua.y, ua.z), g: (g.x, g.y, g.z), rot: (r.x, r.y, r.z))
    }

    /// Raw form of `addMotion(_:)`: user acceleration and gravity in g, rotation in rad/s.
    func addMotion(ms: Int64, ua: (Double, Double, Double), g: (Double, Double, Double), rot: (Double, Double, Double)) {
        queue.async { self.motion(ms: ms, ua: ua, g: g, rot: rot) }
    }

    func addLocation(_ loc: CLLocation) {
        guard loc.horizontalAccuracy >= 0 else { return }
        let fix = Fix(ms: SharedClock.ms(from: loc.timestamp), lat: loc.coordinate.latitude,
                      lon: loc.coordinate.longitude, speed: loc.speed >= 0 ? loc.speed : nil)
        let accuracy = loc.horizontalAccuracy
        queue.async { self.location(fix, accuracy: accuracy) }
    }

    func addMarker(_ m: MarkerLog.Marker) {
        // One event per Record Now incident; taps that only extended a clip are not separate events.
        guard m.status != "extended", m.status != "in_clip_max_length" else { return }
        queue.async {
            let from = m.spanStartMs ?? m.tapTimestampMs - 10_000
            let to = m.spanEndMs ?? m.tapTimestampMs + 10_000
            self.events.append(Event(timeMs: m.tapTimestampMs, endMs: to, label: self.config.recordNowLabel,
                                     source: "userGenerated", maxG: self.peak(from: from, to: to)))
            self.scheduleWrite()
        }
    }

    /// An event detected by the road camera (followingDistance, laneDeparture, nearCollision).
    func addRoadEvent(_ label: BehaviorLabel, startMs: Int64, endMs: Int64) {
        queue.async {
            self.events.append(Event(timeMs: startMs, endMs: endMs, label: label, source: "automated",
                                     maxG: self.peak(from: startMs, to: endMs)))
            self.scheduleWrite()
        }
    }

    /// Final write; `completion` runs on main when the files are on disk.
    func finish(completion: @escaping () -> Void) {
        queue.async {
            for type in [BehaviorLabel.braking, .acceleration, .harshTurn] { self.endEpisode(type, force: true) }
            self.endSpeeding()
            self.writeFiles()
            DispatchQueue.main.async(execute: completion)
        }
    }

    // MARK: Motion (queue)

    private func motion(ms: Int64, ua: (Double, Double, Double), g: (Double, Double, Double),
                        rot: (Double, Double, Double)) {
        let gLen = (g.0 * g.0 + g.1 * g.1 + g.2 * g.2).squareRoot()
        guard gLen > 0.5 else { return }
        let gu = (g.0 / gLen, g.1 / gLen, g.2 / gLen)
        let along = ua.0 * gu.0 + ua.1 * gu.1 + ua.2 * gu.2
        let hx = ua.0 - along * gu.0, hy = ua.1 - along * gu.1, hz = ua.2 - along * gu.2
        let h = (hx * hx + hy * hy + hz * hz).squareRoot()
        let yaw = rot.0 * gu.0 + rot.1 * gu.1 + rot.2 * gu.2

        let dt = lastMotionMs.map { Double(max(1, ms - $0)) / 1000 } ?? 0.01
        lastMotionMs = ms
        let a = min(1, dt / (0.25 + dt))
        hSmooth += a * (h - hSmooth)
        yawSmooth += a * (yaw - yawSmooth)

        let sec = ms / 1000
        peakBySecond[sec] = max(peakBySecond[sec] ?? 0, hSmooth)

        // Detection needs a recent GPS speed above the minimum.
        guard let fix = fixes.last, let v = fix.speed, ms - fix.ms < 3000, v >= config.minSpeedMps else {
            for type in [BehaviorLabel.braking, .acceleration, .harshTurn] { endEpisode(type, force: true) }
            return
        }
        let lat = abs(v * yawSmooth) / 9.81
        let long = (max(0, hSmooth * hSmooth - lat * lat)).squareRoot()
        let dv = speedChange(overMs: 2000)

        update(.harshTurn, over: lat >= config.turnG, value: lat, ms: ms)
        update(.braking, over: dv < -0.3 && long >= config.brakeG, value: long, ms: ms)
        update(.acceleration, over: dv > 0.3 && long >= config.accelG, value: long, ms: ms)
    }

    private func speedChange(overMs: Int64) -> Double {
        guard let last = fixes.last, let v1 = last.speed else { return 0 }
        guard let earlier = fixes.last(where: { $0.ms <= last.ms - overMs && $0.speed != nil }),
              last.ms - earlier.ms <= overMs + 2000, let v0 = earlier.speed else { return 0 }
        return v1 - v0
    }

    private func update(_ type: BehaviorLabel, over: Bool, value: Double, ms: Int64) {
        var e = episode(type)
        if over {
            e.lastOver = ms
            if e.overSince == nil { e.overSince = ms }
            if e.activeStart == nil, let since = e.overSince, ms - since >= 300 { e.activeStart = since }
            e.peak = max(e.peak, value)
        } else {
            e.overSince = nil
            if e.activeStart == nil { e.peak = 0 }
        }
        setEpisode(type, e)
        if !over { endEpisode(type, force: false, now: ms) }
    }

    /// Emits the event once the signal has been back under its threshold for 0.5 s.
    private func endEpisode(_ type: BehaviorLabel, force: Bool, now: Int64 = .max) {
        var e = episode(type)
        guard let start = e.activeStart else {
            if force { setEpisode(type, Episode()) }
            return
        }
        guard force || now - e.lastOver >= 500 else { return }
        let peakAll = peak(from: start, to: e.lastOver)
        events.append(Event(timeMs: start, endMs: e.lastOver, label: type, source: "automated",
                            maxG: max(e.peak, peakAll)))
        e = Episode()
        setEpisode(type, e)
        scheduleWrite()
    }

    private func episode(_ t: BehaviorLabel) -> Episode {
        switch t { case .braking: return brake; case .acceleration: return accel; default: return turn }
    }

    private func setEpisode(_ t: BehaviorLabel, _ e: Episode) {
        switch t { case .braking: brake = e; case .acceleration: accel = e; default: turn = e }
    }

    private func peak(from: Int64, to: Int64) -> Double {
        var p = 0.0
        var s = from / 1000
        while s <= to / 1000 { p = max(p, peakBySecond[s] ?? 0); s += 1 }
        return p
    }

    // MARK: Location (queue)

    private func location(_ fix: Fix, accuracy: Double) {
        let prev = fixes.last
        fixes.append(fix)

        if let prev, let v = fix.speed {
            let gap = fix.ms - prev.ms
            if gap > 0 && gap <= 5000 {
                if v >= 1.4 { drivenMs += gap }
                if let limit = config.speedLimitMps {
                    if v > limit {
                        overLimitMs += gap
                        if speedingStart == nil { speedingStart = prev.ms }
                        if !speedingReported, let s = speedingStart, Double(fix.ms - s) / 1000 >= config.speedingMinS {
                            speedingReported = true
                        }
                    } else {
                        endSpeeding()
                    }
                }
            }
        }

        // Distance from good fixes only; skip jumps faster than 70 m/s.
        if accuracy <= 50 {
            if let g = lastGoodFix {
                let d = CLLocation(latitude: g.lat, longitude: g.lon)
                    .distance(from: CLLocation(latitude: fix.lat, longitude: fix.lon))
                let dt = Double(fix.ms - g.ms) / 1000
                if dt > 0 && d / dt < 70 { distanceM += d }
            }
            lastGoodFix = fix
        }
    }

    private func endSpeeding() {
        if speedingReported, let s = speedingStart {
            let end = fixes.last?.ms ?? s
            events.append(Event(timeMs: s, endMs: end, label: .speeding, source: "automated",
                                maxG: peak(from: s, to: end)))
            scheduleWrite()
        }
        speedingStart = nil
        speedingReported = false
    }

    // MARK: Output (queue)

    private func scheduleWrite() {
        guard !pendingWrite else { return }
        pendingWrite = true
        queue.asyncAfter(deadline: .now() + 1) {
            self.pendingWrite = false
            self.writeFiles()
        }
    }

    private func nearestFix(_ ms: Int64) -> Fix? {
        fixes.min { abs($0.ms - ms) < abs($1.ms - ms) }
    }

    private func writeFiles() {
        let sorted = events.sorted { $0.timeMs < $1.timeMs }
        let vehicle: [String: Any] = ["id": config.vehicleId, "name": config.vehicleName]
        // Driver is optional: included only when a driver ID is set (name falls back to the ID).
        var driver: [String: Any]?
        if let id = config.driverId {
            driver = ["id": id, "name": config.driverName ?? id]
        }
        /// Exact decimal, so JSON shows 0.6 rather than 0.59999999999999998.
        func dec(_ v: Double, _ digits: Int) -> NSDecimalNumber {
            NSDecimalNumber(string: String(format: "%.\(digits)f", v))
        }

        let data: [[String: Any]] = sorted.enumerated().map { i, e in
            let fix = nearestFix(e.timeMs)
            var item: [String: Any] = [
                "id": "\(tripId)-evt-\(String(format: "%03d", i + 1))",
                "time": RFC3339.string(ms: e.timeMs),
                "location": ["latitude": fix.map { dec($0.lat, 7) as Any } ?? NSNull(),
                             "longitude": fix.map { dec($0.lon, 7) as Any } ?? NSNull()],
                "maxAccelerationGForce": dec(e.maxG, 3),
                "vehicle": vehicle,
                "behaviorLabels": [["label": e.label.rawValue, "name": e.label.name, "source": e.source]],
                "coachingState": "needsReview",
            ]
            if let driver { item["driver"] = driver }
            return item
        }
        let eventsDoc: [String: Any] = [
            "data": data,
            "pagination": ["endCursor": "", "hasNextPage": false],
        ]

        let harsh = sorted.filter { $0.source == "automated" && [.braking, .acceleration, .harshTurn].contains($0.label) }
        func count(_ l: BehaviorLabel) -> Int { harsh.filter { $0.label == l }.count }
        let score: [String: Any] = [
            "crashCount": 0,
            "harshAccelCount": count(.acceleration),
            "harshBrakingCount": count(.braking),
            "harshTurningCount": count(.harshTurn),
            "totalHarshEventCount": harsh.count,
            "timeOverSpeedLimitMs": overLimitMs,
            "totalDistanceDrivenMeters": Int(distanceM.rounded()),
            "totalTimeDrivenMs": drivenMs,
            "harshEvents": harsh.map { e -> [String: Any] in
                let type: String
                switch e.label {
                case .braking: type = "Harsh Braking"
                case .acceleration: type = "Harsh Acceleration"
                default: type = "Harsh Turn"
                }
                return ["harshEventType": type, "timestampMs": e.timeMs, "vehicleId": config.vehicleId]
            },
        ]

        for (name, doc) in [("safety_events.json", eventsDoc), ("safety_score.json", score)] {
            if let d = try? JSONSerialization.data(withJSONObject: doc, options: [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]) {
                try? d.write(to: folder.appendingPathComponent(name), options: .atomic)
            }
        }
    }
}

extension SafetyMonitor: @unchecked Sendable {}
