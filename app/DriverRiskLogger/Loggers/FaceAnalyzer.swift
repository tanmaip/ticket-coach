// Copyright (c) 2026 Tanmai Potluri
// SPDX-License-Identifier: Apache-2.0

import Foundation
import Vision
import CoreGraphics

/// Driver face values from Vision face landmarks (replaces ARKit face tracking,
/// which cannot run together with multi-camera capture).
///
/// - Eye openness: eye aspect ratio (eye height / eye width from the landmark
///   outline, roll-independent), scaled so the driver's own open-eye value from
///   calibration is 1 and a closed eye is 0.
/// - Head pitch / yaw / roll: Vision's face pose angles.
/// - Yawn: mouth aspect ratio of the inner lips, scaled to 0...1 like ARKit's jawOpen.
/// - Face distance: estimated from the face box width and the camera's field of view.
/// - Gaze is not available (written as not_supported).
/// Uses the normal colour image, so it is weaker in the dark than ARKit's TrueDepth tracking.
final class FaceAnalyzer {
    /// Eye aspect ratio of a closed eye.
    static let closedEAR = 0.06
    /// Default open-eye aspect ratio until calibration measures the driver's own.
    static let defaultOpenEAR = 0.28
    /// Typical face-box width, metres (for the distance estimate).
    static let faceWidthM = 0.16

    private let rectsRequest: VNDetectFaceRectanglesRequest = {
        let r = VNDetectFaceRectanglesRequest()
        r.revision = VNDetectFaceRectanglesRequestRevision3   // gives pitch as well as yaw/roll
        return r
    }()
    private let landmarksRequest: VNDetectFaceLandmarksRequest = {
        let r = VNDetectFaceLandmarksRequest()
        r.revision = VNDetectFaceLandmarksRequestRevision3    // 76-point constellation
        return r
    }()

    struct Output {
        var sample = FrameSample()
        /// Raw eye aspect ratio (mean of both eyes), for calibration.
        var rawEAR: Double?
    }

    /// - openEAR: the driver's open-eye aspect ratio from calibration.
    /// - horizontalFovDeg: field of view across the upright image, for the distance estimate.
    func analyze(_ pb: CVPixelBuffer, orientation: CGImagePropertyOrientation,
                 openEAR: Double, horizontalFovDeg: Double?) -> Output {
        var out = Output()
        let handler = VNImageRequestHandler(cvPixelBuffer: pb, orientation: orientation, options: [:])
        guard (try? handler.perform([rectsRequest])) != nil,
              let face = (rectsRequest.results ?? []).max(by: { $0.boundingBox.width < $1.boundingBox.width })
        else { return out }

        landmarksRequest.inputFaceObservations = [face]
        guard (try? handler.perform([landmarksRequest])) != nil,
              let lm = landmarksRequest.results?.first?.landmarks,
              let eyeA = lm.leftEye, let eyeB = lm.rightEye
        else { return out }

        // Upright image size in pixels.
        let w = Double(CVPixelBufferGetWidth(pb)), h = Double(CVPixelBufferGetHeight(pb))
        let rotated = [.left, .right, .leftMirrored, .rightMirrored].contains(orientation)
        let size = CGSize(width: rotated ? h : w, height: rotated ? w : h)

        let a = Self.shape(eyeA.pointsInImage(imageSize: size))
        let b = Self.shape(eyeB.pointsInImage(imageSize: size))
        guard let ea = a, let eb = b else { return out }
        // The image is not mirrored, so the driver's own left eye is the one further right.
        let (left, right) = ea.center.x > eb.center.x ? (ea, eb) : (eb, ea)
        let span = max(0.05, openEAR - Self.closedEAR)
        func openness(_ ear: Double) -> Double { min(1, max(0, (ear - Self.closedEAR) / span)) }

        var s = FrameSample()
        s.leftOpen = openness(left.ratio)
        s.rightOpen = openness(right.ratio)
        out.rawEAR = (left.ratio + right.ratio) / 2

        if let lips = lm.innerLips, let m = Self.shape(lips.pointsInImage(imageSize: size)) {
            s.jawOpen = min(1, max(0, (m.ratio - 0.05) / 0.75))
        } else {
            s.jawOpen = 0
        }
        // Vision angles are radians; signs follow Vision (check on the Eye debug screen).
        s.headPitch = face.pitch.map { $0.doubleValue * 180 / .pi }
        s.headYaw = face.yaw.map { $0.doubleValue * 180 / .pi }
        s.headRoll = face.roll.map { $0.doubleValue * 180 / .pi }
        if let fov = horizontalFovDeg, face.boundingBox.width > 0.01 {
            s.faceDistance = Self.faceWidthM / (2 * tan(fov * .pi / 360) * Double(face.boundingBox.width))
        }
        out.sample = s
        return out
    }

    private struct Shape { var ratio: Double; var center: CGPoint }

    /// Height / width of a closed outline, measured along its own long axis so
    /// head roll does not change it.
    private static func shape(_ pts: [CGPoint]) -> Shape? {
        guard pts.count >= 4 else { return nil }
        var best = (0, 1, 0.0)
        for i in 0..<pts.count {
            for j in (i + 1)..<pts.count {
                let d = hypot(pts[i].x - pts[j].x, pts[i].y - pts[j].y)
                if d > best.2 { best = (i, j, Double(d)) }
            }
        }
        let p = pts[best.0], q = pts[best.1]
        let width = best.2
        guard width > 1 else { return nil }
        let ux = Double(q.x - p.x) / width, uy = Double(q.y - p.y) / width
        var above = 0.0, below = 0.0
        for r in pts {
            let d = Double(r.x - p.x) * -uy + Double(r.y - p.y) * ux   // signed distance from the corner line
            above = max(above, d); below = max(below, -d)
        }
        let cx = pts.map { Double($0.x) }.reduce(0, +) / Double(pts.count)
        let cy = pts.map { Double($0.y) }.reduce(0, +) / Double(pts.count)
        return Shape(ratio: (above + below) / width, center: CGPoint(x: cx, y: cy))
    }
}
