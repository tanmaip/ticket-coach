// Copyright (c) 2026 Tanmai Potluri
// SPDX-License-Identifier: Apache-2.0

import Foundation
import Vision
import CoreML
import CoreImage
import CoreGraphics

/// One analysed road-camera frame. Coordinates are normalized 0...1 in the
/// upright (portrait) image, origin top-left.
struct RoadFrame {
    struct Vehicle {
        var box: CGRect
        var label: String
        var confidence: Float
        var distanceM: Double?
    }
    struct Lane {
        var offsetM: Double          // + = car is right of the lane centre
        var leftAtBottom: Double     // lane line x at the bottom of the analysis region
        var rightAtBottom: Double
        var left: (a: Double, b: Double)    // x = a + b·y
        var right: (a: Double, b: Double)
    }
    struct SignRead {
        var value: Int
        var confidence: Double
    }

    var uptime: TimeInterval = 0
    var modelRan = false
    var vehicles: [Vehicle] = []
    var trafficLight: String?        // red / yellow / green / unknown (nil = none seen)
    var stopSign = false
    var pedestrianNearby = false
    var cyclistNearby = false
    var lane: Lane?
    var meanLuma = 0.0
    var contrast = 0.0               // std / mean of luma in the view ahead
    var blownShare = 0.0             // share of near-white pixels
    var upperBlownShare = 0.0
    var ev100: Double?
}

/// Detectors for the road camera. Not thread-safe: use from one queue.
final class RoadAnalyzer {
    static let laneWidthM = 3.6

    let modelAvailable: Bool
    private let detector: VNCoreMLRequest?
    private let humans = VNDetectHumanRectanglesRequest()

    init() {
        var req: VNCoreMLRequest?
        if let url = Bundle.main.url(forResource: "YOLOv3Tiny", withExtension: "mlmodelc"),
           let ml = try? MLModel(contentsOf: url),
           let vm = try? VNCoreMLModel(for: ml) {
            let r = VNCoreMLRequest(model: vm)
            r.imageCropAndScaleOption = .scaleFill
            req = r
        }
        detector = req
        modelAvailable = req != nil
        humans.upperBodyOnly = false
    }

    /// - hfovDeg: field of view across the upright image, for distance estimates.
    func analyze(_ pb: CVPixelBuffer, orientation: CGImagePropertyOrientation, uptime: TimeInterval,
                 hfovDeg: Double?) -> RoadFrame {
        var f = RoadFrame(uptime: uptime)
        let handler = VNImageRequestHandler(cvPixelBuffer: pb, orientation: orientation, options: [:])
        let tanHalf = tan((hfovDeg ?? 63) * .pi / 360)

        if let detector, (try? handler.perform([detector])) != nil {
            f.modelRan = true
            for case let o as VNRecognizedObjectObservation in detector.results ?? [] {
                guard let top = o.labels.first, top.confidence >= 0.35 else { continue }
                let box = Self.topLeft(o.boundingBox)
                switch top.identifier {
                case "car", "truck", "bus", "motorbike":
                    let realWidth = top.identifier == "car" ? 1.8 : (top.identifier == "motorbike" ? 0.8 : 2.5)
                    let d = box.width > 0.01 ? realWidth / (2 * tanHalf * Double(box.width)) : nil
                    f.vehicles.append(.init(box: box, label: top.identifier, confidence: top.confidence, distanceM: d))
                    if top.identifier == "motorbike", box.height > 0.12 { f.cyclistNearby = true }
                case "traffic light":
                    if box.width * box.height > 0.0004 {
                        let state = Self.lightColor(pb, orientation: orientation, box: box)
                        // Keep the biggest (closest) light.
                        if f.trafficLight == nil || state != "unknown" { f.trafficLight = state }
                    }
                case "stop sign":
                    f.stopSign = true
                case "person":
                    if box.height > 0.12 { f.pedestrianNearby = true }
                case "bicycle":
                    if box.height > 0.10 { f.cyclistNearby = true }
                default:
                    break
                }
            }
        } else if (try? handler.perform([humans])) != nil {
            // No object model: pedestrians from Vision's built-in human detector.
            f.pedestrianNearby = (humans.results ?? []).contains { $0.boundingBox.height > 0.12 }
        }

        let luma = LumaGrid(pb, orientation: orientation)
        f.lane = Self.lane(luma)
        let ahead = luma.stats(v0: 0.2, v1: 0.6)
        f.meanLuma = luma.stats(v0: 0, v1: 1).mean
        f.contrast = ahead.mean > 1 ? ahead.std / ahead.mean : 0
        f.blownShare = luma.blownShare(v0: 0, v1: 1)
        f.upperBlownShare = luma.blownShare(v0: 0, v1: 0.6)
        return f
    }

    // MARK: Lanes

    /// Bright, narrow ridges (lane paint) left and right of the image centre in
    /// the lower part of the view, each fitted with a straight line.
    private static func lane(_ g: LumaGrid) -> RoadFrame.Lane? {
        var leftPts: [(Double, Double)] = [], rightPts: [(Double, Double)] = []
        let rows = 36, v0 = 0.55, v1 = 0.92, cols = g.cols
        for r in 0..<rows {
            let v = v0 + (v1 - v0) * Double(r) / Double(rows - 1)
            let line = g.row(v)
            let mean = line.reduce(0, +) / Double(cols)
            let std = (line.reduce(0) { $0 + ($1 - mean) * ($1 - mean) } / Double(cols)).squareRoot()
            let thr = max(18, std * 0.8)
            let k = 3
            var ridges: [Int] = []
            for i in k..<(cols - k) where line[i] - (line[i - k] + line[i + k]) / 2 > thr && line[i] > mean {
                ridges.append(i)
            }
            let c = cols / 2
            if let l = ridges.filter({ $0 < c }).max() { leftPts.append((v, Double(l) / Double(cols))) }
            if let rr = ridges.filter({ $0 > c }).min() { rightPts.append((v, Double(rr) / Double(cols))) }
        }
        guard let l = fit(leftPts), let r = fit(rightPts), l.b < 0.05, r.b > -0.05 else { return nil }
        let lb = l.a + l.b * v1, rb = r.a + r.b * v1
        let width = rb - lb
        guard width > 0.15, width < 1.6 else { return nil }
        let center = (lb + rb) / 2
        let offset = (0.5 - center) / width * laneWidthM
        return .init(offsetM: offset, leftAtBottom: lb, rightAtBottom: rb, left: l, right: r)
    }

    /// Least-squares x = a + b·y, with one round of outlier rejection.
    private static func fit(_ pts: [(Double, Double)]) -> (a: Double, b: Double)? {
        func ls(_ p: [(Double, Double)]) -> (a: Double, b: Double)? {
            guard p.count >= 8 else { return nil }
            let n = Double(p.count)
            let sy = p.reduce(0) { $0 + $1.0 }, sx = p.reduce(0) { $0 + $1.1 }
            let syy = p.reduce(0) { $0 + $1.0 * $1.0 }, syx = p.reduce(0) { $0 + $1.0 * $1.1 }
            let den = n * syy - sy * sy
            guard abs(den) > 1e-9 else { return nil }
            let b = (n * syx - sy * sx) / den
            return (a: (sx - b * sy) / n, b: b)
        }
        guard let first = ls(pts) else { return nil }
        let kept = pts.filter { abs(first.a + first.b * $0.0 - $0.1) < 0.03 }
        return ls(kept)
    }

    // MARK: Traffic light colour

    /// Colour of the brightest pixels inside the box, from the chroma plane.
    private static func lightColor(_ pb: CVPixelBuffer, orientation: CGImagePropertyOrientation, box: CGRect) -> String {
        guard CVPixelBufferGetPlaneCount(pb) >= 2 else { return "unknown" }
        CVPixelBufferLockBaseAddress(pb, .readOnly)
        defer { CVPixelBufferUnlockBaseAddress(pb, .readOnly) }
        guard let yBase = CVPixelBufferGetBaseAddressOfPlane(pb, 0),
              let cBase = CVPixelBufferGetBaseAddressOfPlane(pb, 1) else { return "unknown" }
        let w = CVPixelBufferGetWidthOfPlane(pb, 0), h = CVPixelBufferGetHeightOfPlane(pb, 0)
        let yRow = CVPixelBufferGetBytesPerRowOfPlane(pb, 0), cRow = CVPixelBufferGetBytesPerRowOfPlane(pb, 1)
        let yp = yBase.assumingMemoryBound(to: UInt8.self), cp = cBase.assumingMemoryBound(to: UInt8.self)
        var sumCb = 0.0, sumCr = 0.0, n = 0.0
        let steps = 14
        for i in 0..<steps {
            for j in 0..<steps {
                let u = Double(box.minX) + Double(box.width) * (Double(i) + 0.5) / Double(steps)
                let v = Double(box.minY) + Double(box.height) * (Double(j) + 0.5) / Double(steps)
                let (x, y) = LumaGrid.bufferPoint(u: u, v: v, w: w, h: h, orientation: orientation)
                let lum = Double(yp[y * yRow + x])
                guard lum > 170 else { continue }
                let ci = (y / 2) * cRow + (x / 2) * 2
                sumCb += Double(cp[ci]); sumCr += Double(cp[ci + 1]); n += 1
            }
        }
        guard n >= 3 else { return "unknown" }
        let cb = sumCb / n, cr = sumCr / n
        if cr > 150 { return cb < 95 ? "yellow" : "red" }
        if cr < 118 { return "green" }
        return "unknown"
    }

    private static func topLeft(_ r: CGRect) -> CGRect {
        CGRect(x: r.minX, y: 1 - r.maxY, width: r.width, height: r.height)
    }
}

/// Coarse luma samples of the upright image (from the Y plane of a 420f buffer).
struct LumaGrid {
    let cols = 160, rowsN = 120
    private(set) var values: [Double] = []

    init(_ pb: CVPixelBuffer, orientation: CGImagePropertyOrientation) {
        values = Array(repeating: 0, count: cols * rowsN)
        CVPixelBufferLockBaseAddress(pb, .readOnly)
        defer { CVPixelBufferUnlockBaseAddress(pb, .readOnly) }
        let planar = CVPixelBufferGetPlaneCount(pb) > 0
        guard let base = planar ? CVPixelBufferGetBaseAddressOfPlane(pb, 0) : CVPixelBufferGetBaseAddress(pb) else { return }
        let w = planar ? CVPixelBufferGetWidthOfPlane(pb, 0) : CVPixelBufferGetWidth(pb)
        let h = planar ? CVPixelBufferGetHeightOfPlane(pb, 0) : CVPixelBufferGetHeight(pb)
        let row = planar ? CVPixelBufferGetBytesPerRowOfPlane(pb, 0) : CVPixelBufferGetBytesPerRow(pb)
        let p = base.assumingMemoryBound(to: UInt8.self)
        for j in 0..<rowsN {
            for i in 0..<cols {
                let (x, y) = Self.bufferPoint(u: (Double(i) + 0.5) / Double(cols), v: (Double(j) + 0.5) / Double(rowsN),
                                             w: w, h: h, orientation: orientation)
                values[j * cols + i] = Double(p[y * row + x])
            }
        }
    }

    /// Upright (u, v) → buffer pixel. `.right` buffers are stored rotated 90° counter-clockwise.
    static func bufferPoint(u: Double, v: Double, w: Int, h: Int, orientation: CGImagePropertyOrientation) -> (Int, Int) {
        let uu = min(max(u, 0), 0.9999), vv = min(max(v, 0), 0.9999)
        switch orientation {
        case .right: return (min(w - 1, Int(vv * Double(w))), min(h - 1, Int((1 - uu) * Double(h))))
        default: return (min(w - 1, Int(uu * Double(w))), min(h - 1, Int(vv * Double(h))))
        }
    }

    func row(_ v: Double) -> [Double] {
        let j = min(rowsN - 1, max(0, Int(v * Double(rowsN))))
        return Array(values[(j * cols)..<((j + 1) * cols)])
    }

    func stats(v0: Double, v1: Double) -> (mean: Double, std: Double) {
        let a = Int(v0 * Double(rowsN)), b = max(a + 1, Int(v1 * Double(rowsN)))
        let slice = values[(a * cols)..<(min(rowsN, b) * cols)]
        guard !slice.isEmpty else { return (0, 0) }
        let m = slice.reduce(0, +) / Double(slice.count)
        let sd = (slice.reduce(0) { $0 + ($1 - m) * ($1 - m) } / Double(slice.count)).squareRoot()
        return (m, sd)
    }

    func blownShare(v0: Double, v1: Double) -> Double {
        let a = Int(v0 * Double(rowsN)), b = max(a + 1, Int(v1 * Double(rowsN)))
        let slice = values[(a * cols)..<(min(rowsN, b) * cols)]
        guard !slice.isEmpty else { return 0 }
        return Double(slice.filter { $0 >= 250 }.count) / Double(slice.count)
    }
}

/// Speed-limit sign reading from text (US-style "SPEED LIMIT 45" signs).
/// School-zone and pedestrian-crossing signs are ignored entirely.
final class SpeedSignReader {
    private let request: VNRecognizeTextRequest = {
        let r = VNRecognizeTextRequest()
        r.recognitionLevel = .accurate
        r.usesLanguageCorrection = false
        r.minimumTextHeight = 0.02
        return r
    }()

    /// Words that mark a sign as school-zone, pedestrian, or otherwise not a regular posted limit.
    static let excludeWords = ["SCHOOL", "CHILDREN", "WHEN", "FLASHING", "ZONE", "PED", "XING", "CROSSING",
                               "PEDESTRIAN", "MINIMUM", "NIGHT", "TRUCK", "TRUCKS", "ADVISORY", "AM", "PM",
                               "EXIT", "RAMP", "CURVE"]

    struct Result {
        var reads: [RoadFrame.SignRead] = []
        var sawSchool = false
        var ran = false
    }

    func read(_ pb: CVPixelBuffer, orientation: CGImagePropertyOrientation) -> Result {
        var res = Result()
        let handler = VNImageRequestHandler(cvPixelBuffer: pb, orientation: orientation, options: [:])
        guard (try? handler.perform([request])) != nil else { return res }
        res.ran = true
        let items: [(text: String, box: CGRect, conf: Double)] = (request.results ?? []).compactMap { o in
            guard let c = o.topCandidates(1).first else { return nil }
            return (c.string.uppercased(), o.boundingBox, Double(c.confidence))
        }
        if items.contains(where: { $0.text.contains("SCHOOL") }) { res.sawSchool = true }

        for anchor in items where anchor.text.contains("LIMIT") || anchor.text.contains("SPEED") {
            // The sign area: around the "SPEED LIMIT" text, mostly below it.
            let a = anchor.box
            let area = CGRect(x: a.minX - a.width, y: a.minY - 4 * a.height, width: 3 * a.width, height: 8 * a.height)
            let nearby = items.filter { area.intersects($0.box) }
            let words = nearby.flatMap { $0.text.split(whereSeparator: { !$0.isLetter && !$0.isNumber && $0 != ":" }).map(String.init) }
            if words.contains(where: { w in Self.excludeWords.contains(w) || w.contains(":") }) { continue }
            for item in nearby {
                for token in item.text.split(whereSeparator: { !$0.isNumber }) {
                    guard let v = Int(token), v >= 10, v <= 85, v % 5 == 0 else { continue }
                    res.reads.append(.init(value: v, confidence: (item.conf + anchor.conf) / 2))
                }
            }
        }
        // One read per value per frame (a sign matches on both "SPEED" and "LIMIT"),
        // so the two-read confirmation needs two separate frames.
        var best: [Int: Double] = [:]
        for r in res.reads { best[r.value] = max(best[r.value] ?? 0, r.confidence) }
        res.reads = best.map { RoadFrame.SignRead(value: $0.key, confidence: $0.value) }
        return res
    }
}

/// Weather from Vision's built-in image classifier (rough).
final class WeatherClassifier {
    private let request = VNClassifyImageRequest()

    /// Returns (label, confidence) for snow / fog / rain, or nil if none is likely.
    func classify(_ pb: CVPixelBuffer, orientation: CGImagePropertyOrientation) -> (String, Double)? {
        let handler = VNImageRequestHandler(cvPixelBuffer: pb, orientation: orientation, options: [:])
        guard (try? handler.perform([request])) != nil else { return nil }
        var best: (String, Double)?
        for o in request.results ?? [] where o.confidence >= 0.15 {
            let label: String?
            switch o.identifier {
            case "snow", "blizzard": label = "snow"
            case "haze": label = "fog"
            case "storm", "thunderstorm": label = "rain"
            default: label = nil
            }
            if let label, Double(o.confidence) > (best?.1 ?? 0) { best = (label, Double(o.confidence)) }
        }
        return best
    }
}
