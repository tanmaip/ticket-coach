// Copyright (c) 2026 Tanmai Potluri
// SPDX-License-Identifier: Apache-2.0

import Foundation
import CoreLocation

/// gps.jsonl (and optional gps.csv): one row per Core Location update (about 1 Hz while driving).
/// Keeps running in the background during a trip (UIBackgroundModes = location).
final class LocationLogger: NSObject, ObservableObject, CLLocationManagerDelegate {
    static let header = [
        "trip_id", "timestamp_ms",
        "latitude", "longitude",
        "speed_mps", "course_deg",
        "altitude_m", "horizontal_accuracy_m",
    ]

    @Published private(set) var authorization: CLAuthorizationStatus
    @Published private(set) var lastLocation: CLLocation?
    @Published private(set) var lastError: String?

    private let manager: CLLocationManager
    private var writer: RowWriter?
    private var tripId = ""
    private var onLocation: ((CLLocation) -> Void)?
    /// Second listener (road logger: speed for traffic flow and headway).
    var onSpeed: ((CLLocation) -> Void)?
    private var backgroundSession: CLBackgroundActivitySession?

    override init() {
        let m = CLLocationManager()
        manager = m
        authorization = m.authorizationStatus
        super.init()
        m.delegate = self
        m.desiredAccuracy = kCLLocationAccuracyBestForNavigation
        m.activityType = .automotiveNavigation
        m.distanceFilter = kCLDistanceFilterNone
        m.pausesLocationUpdatesAutomatically = false
    }

    func requestPermission() {
        manager.requestWhenInUseAuthorization()
    }

    func start(tripId: String, writer: RowWriter, onLocation: ((CLLocation) -> Void)? = nil) {
        self.tripId = tripId
        self.onLocation = onLocation
        self.writer = writer
        if manager.authorizationStatus == .notDetermined {
            manager.requestWhenInUseAuthorization()
        }
        // Keeps updates flowing when the app goes to the background or the screen locks.
        backgroundSession = CLBackgroundActivitySession()
        manager.allowsBackgroundLocationUpdates = true
        manager.showsBackgroundLocationIndicator = true
        manager.startUpdatingLocation()
    }

    func stop() {
        manager.stopUpdatingLocation()
        manager.allowsBackgroundLocationUpdates = false
        backgroundSession?.invalidate()
        backgroundSession = nil
        writer = nil
        onLocation = nil
    }

    // MARK: CLLocationManagerDelegate

    func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
        let status = manager.authorizationStatus
        DispatchQueue.main.async { self.authorization = status }
    }

    func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        if let writer {
            for loc in locations {
                onLocation?(loc)
                onSpeed?(loc)
                writer.writeRow([
                    tripId,
                    String(SharedClock.ms(from: loc.timestamp)),
                    CSVField.num(loc.coordinate.latitude, 7),
                    CSVField.num(loc.coordinate.longitude, 7),
                    loc.speed >= 0 ? CSVField.num(loc.speed, 2) : "",
                    loc.course >= 0 ? CSVField.num(loc.course, 1) : "",
                    CSVField.num(loc.altitude, 1),
                    loc.horizontalAccuracy >= 0 ? CSVField.num(loc.horizontalAccuracy, 1) : "",
                ])
            }
        }
        let last = locations.last
        DispatchQueue.main.async { self.lastLocation = last }
    }

    func locationManager(_ manager: CLLocationManager, didFailWithError error: Error) {
        let msg = error.localizedDescription
        DispatchQueue.main.async { self.lastError = msg }
    }
}
