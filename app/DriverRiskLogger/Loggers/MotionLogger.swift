// Copyright (c) 2026 Tanmai Potluri
// SPDX-License-Identifier: Apache-2.0

import Foundation
import CoreMotion

/// motion.jsonl (and optional motion.csv): one row per Core Motion device-motion sample (default 100 Hz).
///
/// - accel_*      = total acceleration in g (gravity + user acceleration),
///                  i.e. what the accelerometer measures, after Core Motion calibration.
/// - gyro_*       = rotation rate in rad/s (bias-corrected).
/// - user_accel_* = acceleration with gravity removed, in g.
/// Axes are the phone's own axes (x right, y toward top of screen, z out of screen).
final class MotionLogger {
    static let header = [
        "trip_id", "timestamp_ms",
        "accel_x_g", "accel_y_g", "accel_z_g",
        "gyro_x_rad_s", "gyro_y_rad_s", "gyro_z_rad_s",
        "user_accel_x_g", "user_accel_y_g", "user_accel_z_g",
    ]

    private let manager = CMMotionManager()
    private let queue: OperationQueue = {
        let q = OperationQueue()
        q.name = "MotionLogger"
        q.maxConcurrentOperationCount = 1
        q.qualityOfService = .userInitiated
        return q
    }()

    var isAvailable: Bool { manager.isDeviceMotionAvailable }

    /// `onSample` also receives every sample (used for safety-event detection).
    func start(tripId: String, writer: RowWriter, hz: Double, onSample: ((CMDeviceMotion) -> Void)? = nil) {
        guard manager.isDeviceMotionAvailable else { return }
        manager.deviceMotionUpdateInterval = 1.0 / max(hz, 1)
        manager.startDeviceMotionUpdates(to: queue) { motion, _ in
            guard let m = motion else { return }
            onSample?(m)
            let ua = m.userAcceleration, g = m.gravity, r = m.rotationRate
            writer.writeRow([
                tripId,
                String(SharedClock.ms(fromUptime: m.timestamp)),
                CSVField.num(ua.x + g.x, 5), CSVField.num(ua.y + g.y, 5), CSVField.num(ua.z + g.z, 5),
                CSVField.num(r.x, 5), CSVField.num(r.y, 5), CSVField.num(r.z, 5),
                CSVField.num(ua.x, 5), CSVField.num(ua.y, 5), CSVField.num(ua.z, 5),
            ])
        }
    }

    func stop() {
        manager.stopDeviceMotionUpdates()
    }
}
