// Copyright (c) 2026 Tanmai Potluri
// SPDX-License-Identifier: Apache-2.0

import SwiftUI
import UIKit

struct TripsListView: View {
    @EnvironmentObject private var trips: TripManager
    @State private var items: [TripSummary] = []
    @State private var share: ShareRequest?
    @State private var error: String?

    var body: some View {
        List {
            if let error { Text(error).foregroundStyle(.red) }
            if items.isEmpty {
                Text("No trips yet.").foregroundStyle(.secondary)
            }
            ForEach(items) { trip in
                let recording = trips.active?.id == trip.id || trips.finishingTripId == trip.id
                VStack(alignment: .leading, spacing: 6) {
                    Text(trip.id).font(.headline.monospaced())
                    Text(trip.files.map(\.lastPathComponent).joined(separator: ", "))
                        .font(.caption).foregroundStyle(.secondary)
                    Text(ByteCountFormatter.string(fromByteCount: trip.totalBytes, countStyle: .file))
                        .font(.caption).foregroundStyle(.secondary)
                    if recording {
                        Text(trips.active?.id == trip.id ? "Recording… stop the trip to export."
                                                         : "Finishing clip and safety files…")
                            .font(.caption).foregroundStyle(.orange)
                    } else {
                        HStack {
                            Button("Share files") { share = ShareRequest(items: trip.files) }
                            Button("Share .zip") {
                                do { share = ShareRequest(items: [try TripStore.zip(trip)]) }
                                catch { self.error = "Zip failed: \(error.localizedDescription)" }
                            }
                        }
                        .buttonStyle(.bordered)
                    }
                }
                .padding(.vertical, 4)
                .deleteDisabled(recording)
            }
            .onDelete { idx in
                idx.map { items[$0] }.forEach(TripStore.delete)
                reload()
            }
        }
        .navigationTitle("Trips")
        .onAppear(perform: reload)
        .refreshable { reload() }
        .sheet(item: $share) { req in
            ShareSheet(items: req.items)
        }
    }

    private func reload() { items = TripStore.listTrips() }
}

struct ShareRequest: Identifiable {
    let id = UUID()
    let items: [URL]
}

/// The system share sheet: AirDrop, Save to Files, Mail, etc.
struct ShareSheet: UIViewControllerRepresentable {
    let items: [URL]

    func makeUIViewController(context: Context) -> UIActivityViewController {
        UIActivityViewController(activityItems: items, applicationActivities: nil)
    }

    func updateUIViewController(_ vc: UIActivityViewController, context: Context) {}
}
