// Copyright (c) 2026 Tanmai Potluri
// SPDX-License-Identifier: Apache-2.0

import Foundation
import UIKit

/// phone_health.csv: one row every N seconds (default 5) plus one whenever the
/// battery, charging, thermal or Low Power Mode state changes. Record Now adds
/// rows at each tap and each clip save. The `event` column says which.
@MainActor
final class PhoneHealthLogger {
    static let header = [
        "trip_id", "timestamp_ms",
        "battery_level", "charging_state", "thermal_state", "low_power_mode",
        "event",
    ]

    private var timer: Timer?
    private var observers: [NSObjectProtocol] = []
    private var writer: RowWriter?
    private var tripId = ""

    func start(tripId: String, writer: RowWriter, interval: TimeInterval) {
        self.tripId = tripId
        self.writer = writer
        UIDevice.current.isBatteryMonitoringEnabled = true
        log("trip_start")

        timer = Timer.scheduledTimer(withTimeInterval: max(interval, 1), repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.log("interval") }
        }
        let names: [Notification.Name] = [
            UIDevice.batteryStateDidChangeNotification,
            UIDevice.batteryLevelDidChangeNotification,
            ProcessInfo.thermalStateDidChangeNotification,
            .NSProcessInfoPowerStateDidChange,
        ]
        for name in names {
            observers.append(NotificationCenter.default.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated { self?.log("change") }
            })
        }
    }

    func stop() {
        timer?.invalidate()
        timer = nil
        observers.forEach { NotificationCenter.default.removeObserver($0) }
        observers.removeAll()
        UIDevice.current.isBatteryMonitoringEnabled = false
        writer = nil
    }

    /// Extra row for an event (Record Now, heat or battery actions).
    func logEvent(_ event: String) { log(event) }

    private func log(_ event: String) {
        writer?.writeRow(Self.snapshot(tripId: tripId, event: event))
    }

    /// One phone_health.csv row for right now. Index 2 = battery_level, 4 = thermal_state.
    static func snapshot(tripId: String, event: String) -> [String] {
        let device = UIDevice.current
        let level = device.batteryLevel
        return [
            tripId,
            String(SharedClock.nowMs()),
            level >= 0 ? CSVField.num(Double(level), 2) : "",
            chargingText(device.batteryState),
            thermalText(ProcessInfo.processInfo.thermalState),
            CSVField.flag(ProcessInfo.processInfo.isLowPowerModeEnabled),
            event,
        ]
    }

    private static func chargingText(_ s: UIDevice.BatteryState) -> String {
        switch s {
        case .unplugged: return "unplugged"
        case .charging: return "charging"
        case .full: return "full"
        case .unknown: return "unknown"
        @unknown default: return "unknown"
        }
    }

    static func thermalText(_ s: ProcessInfo.ThermalState) -> String {
        switch s {
        case .nominal: return "nominal"
        case .fair: return "fair"
        case .serious: return "serious"
        case .critical: return "critical"
        @unknown default: return "unknown"
        }
    }
}
