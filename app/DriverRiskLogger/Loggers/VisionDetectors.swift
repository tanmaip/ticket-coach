// Copyright (c) 2026 Tanmai Potluri
// SPDX-License-Identifier: Apache-2.0

import Foundation
import Vision
import CoreImage
import CoreGraphics

/// All Vision coordinates in this app are normalized 0...1 in the upright,
/// NON-mirrored front-camera image, origin top-left.

/// A hand found by Vision.
struct HandDetection {
    var x: Double            // hand centre
    var y: Double
    var confidence: Double
    var joints: [CGPoint] = []
}

struct HandPair {
    var left: HandDetection?   // driver's left hand
    var right: HandDetection?  // driver's right hand
}

/// Share of edge energy in the chest area lying along each image diagonal.
struct BeltScores {
    var a: Double   // edges running 25–65° (one diagonal)
    var b: Double   // edges running 115–155° (the other diagonal)
}

/// Output of one Vision pass. nil / false means that detector produced nothing.
struct VisionResult {
    var uptime: TimeInterval = 0
    var handsOK = false            // hand-pose request ran without error
    var hands = HandPair()
    var faceBox: CGRect?
    var beltScores: BeltScores?    // nil = chest not visible, too dark, or error
    var phoneRan = false           // phone detector ran without error this pass
    var phoneError: String?
    var phoneInHand: Bool?         // nil = could not assess (no hands visible)
}

/// Runs the Vision-based detectors on one camera frame. Use from one queue only.
final class VisionDetectors {
    private let handRequest: VNDetectHumanHandPoseRequest = {
        let r = VNDetectHumanHandPoseRequest()
        r.maximumHandCount = 2
        return r
    }()
    private let faceRequest = VNDetectFaceRectanglesRequest()
    private let classifyRequest = VNClassifyImageRequest()
    private let ciContext = CIContext(options: [.cacheIntermediates: false])

    /// - runClassifier: run the image classifier this pass (it is slower, so ~2 Hz).
    /// - classifierSelfTest: if no hands are visible, classify the whole frame anyway,
    ///   just to prove the detector runs (used during calibration).
    func run(_ pb: CVPixelBuffer,
             uptime: TimeInterval,
             minHandConfidence: Float,
             runClassifier: Bool,
             classifierSelfTest: Bool,
             previewWidth: CGFloat?,
             orientation: CGImagePropertyOrientation = .up) -> (VisionResult, CGImage?) {
        var r = VisionResult(uptime: uptime)
        // `orientation` turns the buffer into the upright portrait image, NOT mirrored
        // (as the camera sees the driver). The capture connection already rotates
        // the frames, so this is normally .up.
        let handler = VNImageRequestHandler(cvPixelBuffer: pb, orientation: orientation, options: [:])
        let upright = CIImage(cvPixelBuffer: pb).oriented(orientation)

        // Hands
        do {
            try handler.perform([handRequest])
            r.handsOK = true
            r.hands = Self.hands(from: handRequest.results ?? [], minConfidence: minHandConfidence)
        } catch {
            r.handsOK = false
        }

        // Face box (used for the overlay and to find the chest)
        if (try? handler.perform([faceRequest])) != nil {
            r.faceBox = (faceRequest.results ?? [])
                .max { $0.boundingBox.width < $1.boundingBox.width }
                .map { Self.topLeft($0.boundingBox) }
        }

        // Seat belt: diagonal strap below the face
        if let face = r.faceBox {
            let chest = CGRect(x: face.midX - 1.3 * face.width,
                               y: face.maxY + 0.25 * face.height,
                               width: 2.6 * face.width,
                               height: 1.6 * face.height)
                .intersection(CGRect(x: 0, y: 0, width: 1, height: 1))
            if !chest.isNull, chest.width > 0.1, chest.height > 0.08 {
                r.beltScores = beltScores(upright, roi: chest)
            }
        }

        // Phone in hand: a hand held up by the face (a call), or the image
        // classifier sees a phone around a hand.
        let visibleHands = [r.hands.left, r.hands.right].compactMap { $0 }
        if r.handsOK && !visibleHands.isEmpty {
            var inHand = false
            if let face = r.faceBox {
                let nearFace = face.insetBy(dx: -0.6 * face.width, dy: -0.4 * face.height)
                inHand = visibleHands.contains { nearFace.contains(CGPoint(x: $0.x, y: $0.y)) }
            }
            if runClassifier {
                for hand in visibleHands {
                    switch classifyPhone(handler, roi: Self.box(around: hand)) {
                    case .success(let hit): r.phoneRan = true; if hit { inHand = true }
                    case .failure(let e): r.phoneError = e.localizedDescription
                    }
                }
            }
            r.phoneInHand = inHand
        } else if runClassifier && classifierSelfTest {
            switch classifyPhone(handler, roi: CGRect(x: 0, y: 0, width: 1, height: 1)) {
            case .success: r.phoneRan = true
            case .failure(let e): r.phoneError = e.localizedDescription
            }
        }

        // Small preview image for the calibration screen
        var preview: CGImage? = nil
        if let w = previewWidth, upright.extent.width > 0 {
            let s = w / upright.extent.width
            let scaled = upright.transformed(by: CGAffineTransform(scaleX: s, y: s))
            preview = ciContext.createCGImage(scaled, from: scaled.extent)
        }
        return (r, preview)
    }

    // MARK: - Hands

    private static func hands(from observations: [VNHumanHandPoseObservation], minConfidence: Float) -> HandPair {
        var found: [(chirality: VNChirality, hand: HandDetection)] = []
        for obs in observations {
            guard obs.confidence >= minConfidence,
                  let points = try? obs.recognizedPoints(.all) else { continue }
            let good = points.values.filter { $0.confidence > 0.3 }
            guard !good.isEmpty else { continue }
            let joints = good.map { CGPoint(x: $0.location.x, y: 1 - $0.location.y) }
            let cx = joints.reduce(0.0) { $0 + Double($1.x) } / Double(joints.count)
            let cy = joints.reduce(0.0) { $0 + Double($1.y) } / Double(joints.count)
            found.append((obs.chirality, HandDetection(x: cx, y: cy, confidence: Double(obs.confidence), joints: joints)))
        }
        return assignHands(found)
    }

    /// Uses Vision's chirality when unambiguous, otherwise image position: in the
    /// non-mirrored image the driver's left hand is on the image's right side.
    private static func assignHands(_ found: [(chirality: VNChirality, hand: HandDetection)]) -> HandPair {
        var pair = HandPair()
        let top = Array(found.sorted { $0.hand.confidence > $1.hand.confidence }.prefix(2))
        if top.count == 2 {
            let a = top[0], b = top[1]
            if a.chirality != b.chirality && a.chirality != .unknown && b.chirality != .unknown {
                for h in top {
                    if h.chirality == .left { pair.left = h.hand } else { pair.right = h.hand }
                }
            } else {
                pair.left = a.hand.x > b.hand.x ? a.hand : b.hand
                pair.right = a.hand.x > b.hand.x ? b.hand : a.hand
            }
        } else if let a = top.first {
            switch a.chirality {
            case .left: pair.left = a.hand
            case .right: pair.right = a.hand
            default:
                if a.hand.x > 0.5 { pair.left = a.hand } else { pair.right = a.hand }
            }
        }
        return pair
    }

    // MARK: - Phone

    private func classifyPhone(_ handler: VNImageRequestHandler, roi: CGRect) -> Result<Bool, Error> {
        // Vision's regionOfInterest uses a bottom-left origin.
        classifyRequest.regionOfInterest = CGRect(x: roi.minX, y: 1 - roi.maxY, width: roi.width, height: roi.height)
        do {
            try handler.perform([classifyRequest])
            let hit = (classifyRequest.results ?? []).contains {
                $0.confidence >= 0.2 && $0.identifier.lowercased().contains("phone")
            }
            return .success(hit)
        } catch {
            return .failure(error)
        }
    }

    private static func box(around hand: HandDetection) -> CGRect {
        let xs = hand.joints.map(\.x), ys = hand.joints.map(\.y)
        let minX = xs.min() ?? hand.x, maxX = xs.max() ?? hand.x
        let minY = ys.min() ?? hand.y, maxY = ys.max() ?? hand.y
        let size = max(maxX - minX, maxY - minY, 0.1) * 2
        return CGRect(x: (minX + maxX) / 2 - size / 2, y: (minY + maxY) / 2 - size / 2, width: size, height: size)
            .intersection(CGRect(x: 0, y: 0, width: 1, height: 1))
    }

    // MARK: - Seat belt

    /// Experimental heuristic. Renders the chest area as a 64×64 grey image and
    /// measures how much of its edge energy runs along each diagonal. A belt
    /// strap adds a strong, long diagonal edge pair. Random clothing texture
    /// scores about 0.22 per diagonal.
    private func beltScores(_ upright: CIImage, roi: CGRect) -> BeltScores? {
        let ext = upright.extent
        let r = CGRect(x: ext.minX + roi.minX * ext.width,
                       y: ext.minY + (1 - roi.maxY) * ext.height,
                       width: roi.width * ext.width,
                       height: roi.height * ext.height)
        guard r.width > 8, r.height > 8 else { return nil }
        let n = 64
        let img = upright.cropped(to: r)
            .transformed(by: CGAffineTransform(translationX: -r.minX, y: -r.minY))
            .transformed(by: CGAffineTransform(scaleX: CGFloat(n) / r.width, y: CGFloat(n) / r.height))
        var px = [UInt8](repeating: 0, count: n * n)
        px.withUnsafeMutableBytes { buf in
            ciContext.render(img, toBitmap: buf.baseAddress!, rowBytes: n,
                             bounds: CGRect(x: 0, y: 0, width: n, height: n),
                             format: .L8, colorSpace: nil)
        }

        var eA = 0.0, eB = 0.0, total = 0.0
        for y in 1..<(n - 1) {
            for x in 1..<(n - 1) {
                let i = y * n + x
                let tl = Double(px[i - n - 1]), t = Double(px[i - n]), tr = Double(px[i - n + 1])
                let l = Double(px[i - 1]), rr = Double(px[i + 1])
                let bl = Double(px[i + n - 1]), b = Double(px[i + n]), br = Double(px[i + n + 1])
                let gx = (tr + 2 * rr + br) - (tl + 2 * l + bl)
                let gy = (bl + 2 * b + br) - (tl + 2 * t + tr)
                let m = (gx * gx + gy * gy).squareRoot()
                guard m > 40 else { continue }
                total += m
                var edge = atan2(gy, gx) * 180 / .pi + 90   // edge runs perpendicular to the gradient
                edge = edge.truncatingRemainder(dividingBy: 180)
                if edge < 0 { edge += 180 }
                if edge >= 25 && edge <= 65 { eA += m } else if edge >= 115 && edge <= 155 { eB += m }
            }
        }
        // Too dark or featureless to judge.
        guard total > Double(n * n) * 4 else { return nil }
        return BeltScores(a: eA / total, b: eB / total)
    }

    private static func topLeft(_ r: CGRect) -> CGRect {
        CGRect(x: r.minX, y: 1 - r.maxY, width: r.width, height: r.height)
    }
}
