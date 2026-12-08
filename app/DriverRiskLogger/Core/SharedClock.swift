// Copyright (c) 2026 Tanmai Potluri
// SPDX-License-Identifier: Apache-2.0

import Foundation

/// The one clock every file uses: Unix epoch milliseconds.
///
/// Sensors stamp their samples on different clocks:
/// - CLLocation uses a wall-clock `Date`.
/// - CMDeviceMotion and ARFrame use seconds since boot (the same base as
///   `ProcessInfo.systemUptime`).
/// Both kinds are converted here to epoch milliseconds, so rows from different
/// files can be joined on `timestamp_ms`. The boot-to-wall offset is recomputed
/// on every call, so it stays correct even if the phone slept during the trip.
enum SharedClock {
    static func nowMs() -> Int64 {
        ms(from: Date())
    }

    static func ms(from date: Date) -> Int64 {
        Int64((date.timeIntervalSince1970 * 1000).rounded())
    }

    /// Convert a "seconds since boot" sensor timestamp to epoch ms.
    static func ms(fromUptime t: TimeInterval) -> Int64 {
        let offset = Date().timeIntervalSince1970 - ProcessInfo.processInfo.systemUptime
        return Int64(((offset + t) * 1000).rounded())
    }
}
