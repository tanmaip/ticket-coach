// Copyright (c) 2026 Tanmai Potluri
// SPDX-License-Identifier: Apache-2.0

import Foundation
import UIKit

/// Where trips live on disk: Documents/Trips/<trip_id>/
/// (Documents is also visible in the Files app under "On My iPhone".)
enum TripStore {
    static var root: URL {
        let docs = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
        return docs.appendingPathComponent("Trips", isDirectory: true)
    }

    /// e.g. 20260101-080000-AB12  (local start time + random suffix)
    static func makeTripID(_ date: Date) -> String {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = "yyyyMMdd-HHmmss"
        let suffix = String(UUID().uuidString.prefix(4))
        return "\(f.string(from: date))-\(suffix)"
    }

    static func createFolder(for tripId: String) throws -> URL {
        let url = root.appendingPathComponent(tripId, isDirectory: true)
        try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        return url
    }

    static func listTrips() -> [TripSummary] {
        let fm = FileManager.default
        guard let dirs = try? fm.contentsOfDirectory(at: root, includingPropertiesForKeys: [.isDirectoryKey]) else {
            return []
        }
        return dirs
            .filter { (try? $0.resourceValues(forKeys: [.isDirectoryKey]).isDirectory) == true }
            .map { dir in
                let files = ((try? fm.contentsOfDirectory(at: dir, includingPropertiesForKeys: [.fileSizeKey])) ?? [])
                    .sorted { $0.lastPathComponent < $1.lastPathComponent }
                let bytes = files.reduce(Int64(0)) { sum, f in
                    sum + Int64((try? f.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0)
                }
                return TripSummary(id: dir.lastPathComponent, folder: dir, files: files, totalBytes: bytes)
            }
            .sorted { $0.id > $1.id }
    }

    static func delete(_ trip: TripSummary) {
        try? FileManager.default.removeItem(at: trip.folder)
    }

    /// Zip a trip folder using the system's built-in zipping (NSFileCoordinator).
    static func zip(_ trip: TripSummary) throws -> URL {
        var coordError: NSError?
        var result: Result<URL, Error> = .failure(CocoaError(.fileReadUnknown))
        NSFileCoordinator().coordinate(readingItemAt: trip.folder, options: .forUploading, error: &coordError) { zipURL in
            let dest = FileManager.default.temporaryDirectory.appendingPathComponent("\(trip.id).zip")
            do {
                try? FileManager.default.removeItem(at: dest)
                try FileManager.default.copyItem(at: zipURL, to: dest)
                result = .success(dest)
            } catch {
                result = .failure(error)
            }
        }
        if let coordError { throw coordError }
        return try result.get()
    }
}

struct TripSummary: Identifiable {
    let id: String
    let folder: URL
    let files: [URL]
    let totalBytes: Int64
}

struct TripMetadata: Codable {
    var tripId: String
    var phoneModel: String
    var phoneModelIdentifier: String
    var iosVersion: String
    /// Optional free-text note only; nothing depends on it.
    var mountPosition: String?
    var tripStartTime: String
    var tripStartMs: Int64
    var tripEndTime: String?
    var tripEndMs: Int64?
    var appVersion: String
    var appBuild: String
    var timestampClock: String
    var files: [String]
    var settings: [String: Double]
    /// Pre-trip calibration: when it ran, the result per signal, the learned wheel region.
    var calibration: CalibrationResult
    /// Startup check: can the phone run the front and back cameras together?
    var dualCamera: CameraRig.Support? = nil
    var roadObjectModel: RoadModelInfo? = nil
    /// When cameras or road processing were switched off or on for heat or battery.
    var heatEvents: [HeatEvent] = []
    /// "heat" if the trip was ended because the phone stayed critically hot.
    var endedEarlyReason: String? = nil

    struct HeatEvent: Codable {
        var time: String
        var timeMs: Int64
        var thermalState: String
        var action: String
    }

    struct RoadModelInfo: Codable {
        var name: String
        var available: Bool
        var source: String
    }

    static let schemaVersion = 1
    static let source = "ios-test-app"

    /// Existing fields stay snake_case; `schemaVersion` and `source` are added
    /// at the top level with exactly those names.
    func write(to folder: URL) throws {
        let enc = JSONEncoder()
        enc.keyEncodingStrategy = .convertToSnakeCase
        let encoded = try enc.encode(self)
        guard var obj = try JSONSerialization.jsonObject(with: encoded) as? [String: Any] else {
            throw CocoaError(.coderInvalidValue)
        }
        obj["schemaVersion"] = Self.schemaVersion
        obj["source"] = Self.source
        let data = try JSONSerialization.data(withJSONObject: obj, options: [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes])
        try data.write(to: folder.appendingPathComponent("metadata.json"), options: .atomic)
    }

    static func iso(_ d: Date) -> String {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f.string(from: d)
    }
}

enum DeviceInfo {
    /// Hardware identifier such as "iPhone16,1" (maps to a model name, e.g. iPhone 15 Pro).
    static var modelIdentifier: String {
        var sys = utsname()
        uname(&sys)
        return withUnsafeBytes(of: &sys.machine) { raw in
            String(decoding: raw.prefix(while: { $0 != 0 }), as: UTF8.self)
        }
    }

    static var appVersion: String {
        Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "unknown"
    }

    static var appBuild: String {
        Bundle.main.infoDictionary?["CFBundleVersion"] as? String ?? "unknown"
    }
}
