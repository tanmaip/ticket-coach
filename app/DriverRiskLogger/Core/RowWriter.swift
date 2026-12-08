// Copyright (c) 2026 Tanmai Potluri
// SPDX-License-Identifier: Apache-2.0

import Foundation

/// Thread-safe, buffered writer for one raw stream (gps, motion, driver,
/// phone_health). Callers hand it pre-formatted cells in header order; it
/// writes them as JSON Lines (`<name>.jsonl`, always) and optionally as CSV
/// (`<name>.csv`, when "Also write CSV" is on). All formatting happens on the
/// writer's own queue, so callers never wait.
///
/// JSON Lines rules:
/// - `trip_id` becomes `tripId`; `timestamp_ms` becomes `time` (RFC 3339, ms, UTC)
///   plus `timestampMs` (the same instant in Unix ms).
/// - Every other column keeps its CSV name, converted to camelCase
///   (`speed_mps` → `speedMps`, `left_eye_openness` → `leftEyeOpenness`).
/// - Numeric cells become JSON numbers, empty cells become null, and text
///   such as `not_calibrated` / `not_detected` stays a JSON string.
final class RowWriter {
    struct Formats: OptionSet {
        let rawValue: Int
        static let jsonl = Formats(rawValue: 1)
        static let csv = Formats(rawValue: 2)
    }

    let baseName: String
    let fileNames: [String]
    private let queue: DispatchQueue
    private var csv: Output?
    private var jsonl: Output?
    private let jsonKeys: [String]
    private var clock = RFC3339.Cache()

    private let countLock = NSLock()
    private var _rowCount = 0
    var rowCount: Int {
        countLock.lock(); defer { countLock.unlock() }
        return _rowCount
    }

    private final class Output {
        let url: URL
        var handle: FileHandle?
        var buffer = Data()
        init(url: URL, initial: Data) throws {
            self.url = url
            guard FileManager.default.createFile(atPath: url.path, contents: initial) else {
                throw CocoaError(.fileWriteUnknown, userInfo: [NSFilePathErrorKey: url.path])
            }
            let h = try FileHandle(forWritingTo: url)
            try h.seekToEnd()
            handle = h
        }
        func flush() {
            guard let handle, !buffer.isEmpty else { return }
            do { try handle.write(contentsOf: buffer) } catch {
                NSLog("RowWriter: write failed for \(url.lastPathComponent): \(error)")
            }
            buffer.removeAll(keepingCapacity: true)
        }
        func close() {
            flush()
            try? handle?.synchronize()
            try? handle?.close()
            handle = nil
        }
    }

    private var lastFlush = Date()

    init(folder: URL, baseName: String, header: [String], formats: Formats) throws {
        self.baseName = baseName
        self.queue = DispatchQueue(label: "RowWriter.\(baseName)", qos: .utility)
        self.jsonKeys = header.map(Self.jsonKey)
        var names: [String] = []
        if formats.contains(.jsonl) {
            jsonl = try Output(url: folder.appendingPathComponent("\(baseName).jsonl"), initial: Data())
            names.append("\(baseName).jsonl")
        }
        if formats.contains(.csv) {
            let headerLine = Data((header.joined(separator: ",") + "\n").utf8)
            csv = try Output(url: folder.appendingPathComponent("\(baseName).csv"), initial: headerLine)
            names.append("\(baseName).csv")
        }
        fileNames = names
    }

    /// Fields must already be formatted (see `CSVField`).
    func writeRow(_ fields: [String]) {
        countLock.lock(); _rowCount += 1; countLock.unlock()
        queue.async {
            if let csv = self.csv, csv.handle != nil {
                csv.buffer.append(contentsOf: (fields.joined(separator: ",") + "\n").utf8)
            }
            if let jsonl = self.jsonl, jsonl.handle != nil {
                jsonl.buffer.append(contentsOf: self.jsonLine(fields).utf8)
            }
            let big = (self.csv?.buffer.count ?? 0) + (self.jsonl?.buffer.count ?? 0) >= 64 * 1024
            if big || Date().timeIntervalSince(self.lastFlush) > 2 { self.flushOnQueue() }
        }
    }

    /// Write buffered rows to disk soon (for rare rows).
    func flush() {
        queue.async { self.flushOnQueue() }
    }

    func close() {
        queue.sync {
            csv?.close()
            jsonl?.close()
        }
    }

    private func flushOnQueue() {
        lastFlush = Date()
        csv?.flush()
        jsonl?.flush()
    }

    // MARK: JSON Lines

    private func jsonLine(_ fields: [String]) -> String {
        var s = "{"
        for (i, raw) in fields.enumerated() where i < jsonKeys.count {
            if i > 0 { s += "," }
            let key = jsonKeys[i]
            if key == "timestampMs", let ms = Int64(raw) {
                s += "\"time\":\"\(clock.string(ms: ms))\",\"timestampMs\":\(raw)"
            } else {
                s += "\"\(key)\":" + Self.jsonValue(raw)
            }
        }
        return s + "}\n"
    }

    static func jsonKey(_ column: String) -> String {
        let parts = column.split(separator: "_")
        guard let first = parts.first else { return column }
        return String(first) + parts.dropFirst().map { $0.prefix(1).uppercased() + $0.dropFirst() }.joined()
    }

    /// Number if the cell is numeric, null if empty, otherwise a JSON string.
    static func jsonValue(_ raw: String) -> String {
        if raw.isEmpty { return "null" }
        if isNumber(raw) { return raw }
        var text = raw
        if text.count >= 2, text.hasPrefix("\""), text.hasSuffix("\"") {   // undo CSV quoting
            text = String(text.dropFirst().dropLast()).replacingOccurrences(of: "\"\"", with: "\"")
        }
        return jsonString(text)
    }

    static func jsonString(_ s: String) -> String {
        var out = "\""
        for c in s.unicodeScalars {
            switch c {
            case "\"": out += "\\\""
            case "\\": out += "\\\\"
            case "\n": out += "\\n"
            case "\r": out += "\\r"
            case "\t": out += "\\t"
            default:
                if c.value < 0x20 { out += String(format: "\\u%04x", c.value) } else { out.unicodeScalars.append(c) }
            }
        }
        return out + "\""
    }

    private static func isNumber(_ s: String) -> Bool {
        guard let f = s.unicodeScalars.first, f == "-" || ("0"..."9").contains(f) else { return false }
        guard s.unicodeScalars.allSatisfy({ ("0"..."9").contains($0) || $0 == "." || $0 == "-" || $0 == "e" || $0 == "E" || $0 == "+" })
        else { return false }
        return Double(s)?.isFinite == true
    }
}

/// All mutable state is confined to the writer's serial queue or guarded by a lock.
extension RowWriter: @unchecked Sendable {}

/// RFC 3339 UTC timestamps with millisecond precision, e.g. 2026-11-30T15:40:28.455Z.
enum RFC3339 {
    static func string(ms: Int64) -> String {
        var c = Cache()
        return c.string(ms: ms)
    }

    static func string(_ date: Date) -> String { string(ms: SharedClock.ms(from: date)) }

    /// Reuses the date-and-time part within the same second (motion runs at 100 Hz).
    struct Cache {
        private var second: Int64 = .min
        private var prefix = ""

        mutating func string(ms: Int64) -> String {
            let sec = Int64((Double(ms) / 1000).rounded(.down))
            let frac = Int(ms - sec * 1000)
            if sec != second {
                second = sec
                var t = time_t(sec)
                var tm = tm()
                gmtime_r(&t, &tm)
                prefix = "\(pad(Int(tm.tm_year) + 1900, 4))-\(pad(Int(tm.tm_mon) + 1, 2))-\(pad(Int(tm.tm_mday), 2))T"
                    + "\(pad(Int(tm.tm_hour), 2)):\(pad(Int(tm.tm_min), 2)):\(pad(Int(tm.tm_sec), 2))"
            }
            return prefix + "." + pad(frac, 3) + "Z"
        }

        private func pad(_ v: Int, _ width: Int) -> String {
            let s = String(v)
            return s.count >= width ? s : String(repeating: "0", count: width - s.count) + s
        }
    }
}

/// Formatting helpers. Missing or invalid values become empty cells (null in JSON).
enum CSVField {
    static func num(_ v: Double?, _ digits: Int) -> String {
        guard let v, v.isFinite else { return "" }
        return String(format: "%.\(digits)f", v)
    }

    static func flag(_ v: Bool?) -> String {
        guard let v else { return "" }
        return v ? "1" : "0"
    }

    static func int(_ v: Int?) -> String {
        guard let v else { return "" }
        return String(v)
    }

    static func text(_ s: String) -> String {
        if s.contains(",") || s.contains("\"") || s.contains("\n") {
            return "\"" + s.replacingOccurrences(of: "\"", with: "\"\"") + "\""
        }
        return s
    }
}
