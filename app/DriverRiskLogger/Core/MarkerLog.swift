// Copyright (c) 2026 Tanmai Potluri
// SPDX-License-Identifier: Apache-2.0

import Foundation

/// Record Now taps for one trip.
/// - markers.json: a JSON array, one object per tap, rewritten after every tap.
/// - markers.csv: the same rows, only when "Also write CSV" is on.
final class MarkerLog {
    static let csvHeader = [
        "trip_id", "timestamp_ms",            // timestamp_ms = the moment Record Now was tapped
        "clip_file", "clip_start_ms", "clip_end_ms",
        "road_clip_file", "road_clip_start_ms", "road_clip_end_ms",
        "status", "battery_level", "thermal_state", "note",
    ]

    struct Marker: Encodable {
        var tripId: String
        var tapTimestampMs: Int64
        var clipFile: String?
        var clipStartMs: Int64?
        var clipEndMs: Int64?
        /// Road-facing clip of the same tap (nil if the road camera was off or unsupported).
        var roadClipFile: String? = nil
        var roadClipStartMs: Int64? = nil
        var roadClipEndMs: Int64? = nil
        var status: String
        var batteryLevel: Double?
        var thermalState: String
        var note: String?

        var hasClip: Bool { clipFile != nil || roadClipFile != nil }
        /// Span covered by the clips (driver and road), for safety-event peaks.
        var spanStartMs: Int64? { [clipStartMs, roadClipStartMs].compactMap { $0 }.min() }
        var spanEndMs: Int64? { [clipEndMs, roadClipEndMs].compactMap { $0 }.max() }

        enum CodingKeys: String, CodingKey {
            case tripId, tapTime, tapTimestampMs, clipFile, clipStartTime, clipEndTime,
                 clipStartMs, clipEndMs, roadClipFile, roadClipStartTime, roadClipEndTime,
                 roadClipStartMs, roadClipEndMs, status, batteryLevel, thermalState, note
        }

        /// Optional values are written as null rather than left out.
        func encode(to encoder: Encoder) throws {
            var c = encoder.container(keyedBy: CodingKeys.self)
            try c.encode(tripId, forKey: .tripId)
            try c.encode(RFC3339.string(ms: tapTimestampMs), forKey: .tapTime)
            try c.encode(tapTimestampMs, forKey: .tapTimestampMs)
            try c.encode(clipFile, forKey: .clipFile)
            try c.encode(clipStartMs.map { RFC3339.string(ms: $0) }, forKey: .clipStartTime)
            try c.encode(clipEndMs.map { RFC3339.string(ms: $0) }, forKey: .clipEndTime)
            try c.encode(clipStartMs, forKey: .clipStartMs)
            try c.encode(clipEndMs, forKey: .clipEndMs)
            try c.encode(roadClipFile, forKey: .roadClipFile)
            try c.encode(roadClipStartMs.map { RFC3339.string(ms: $0) }, forKey: .roadClipStartTime)
            try c.encode(roadClipEndMs.map { RFC3339.string(ms: $0) }, forKey: .roadClipEndTime)
            try c.encode(roadClipStartMs, forKey: .roadClipStartMs)
            try c.encode(roadClipEndMs, forKey: .roadClipEndMs)
            try c.encode(status, forKey: .status)
            try c.encode(batteryLevel, forKey: .batteryLevel)
            try c.encode(thermalState, forKey: .thermalState)
            try c.encode(note, forKey: .note)
        }
    }

    let jsonURL: URL
    private let csv: RowWriter?
    private let lock = NSLock()
    private var markers: [Marker] = []
    /// Called (on any thread) after each marker is stored.
    var onAdd: ((Marker) -> Void)?

    init(folder: URL, csv: Bool) throws {
        jsonURL = folder.appendingPathComponent("markers.json")
        self.csv = csv ? try RowWriter(folder: folder, baseName: "markers", header: Self.csvHeader, formats: .csv) : nil
        try Data("[]\n".utf8).write(to: jsonURL, options: .atomic)
    }

    var fileNames: [String] { ["markers.json"] + (csv?.fileNames ?? []) }

    var all: [Marker] {
        lock.lock(); defer { lock.unlock() }
        return markers
    }

    func add(_ m: Marker) {
        lock.lock()
        markers.append(m)
        let snapshot = markers
        let enc = JSONEncoder()
        enc.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        if let data = try? enc.encode(snapshot) {
            try? data.write(to: jsonURL, options: .atomic)
        }
        lock.unlock()

        csv?.writeRow([
            m.tripId, String(m.tapTimestampMs), m.clipFile ?? "none",
            m.clipStartMs.map(String.init) ?? "none", m.clipEndMs.map(String.init) ?? "none",
            m.roadClipFile ?? "none",
            m.roadClipStartMs.map(String.init) ?? "none", m.roadClipEndMs.map(String.init) ?? "none",
            m.status, m.batteryLevel.map { CSVField.num($0, 2) } ?? "unknown", m.thermalState,
            CSVField.text(m.note ?? "none"),
        ])
        csv?.flush()
        onAdd?(m)
    }

    func close() { csv?.close() }
}

extension MarkerLog: @unchecked Sendable {}
