# Ticket Coach Collector (iPhone)

The reference data collector for Ticket Coach. It records a drive on an iPhone and writes one folder of files per trip in the format described in [docs/data-contract.md](../docs/data-contract.md). You then import that folder with `tripcoach import`.

This is a working prototype. The driver-camera detectors (phone in hand, seat belt, drowsiness) are unverified, so the pipeline treats them as low confidence.

## What it records

| Source | What | Rate |
| --- | --- | --- |
| GPS | Position, accuracy, speed, heading, altitude | About 1 Hz |
| Motion | Accelerometer (with and without gravity) and gyroscope, in the phone's own frame | 100 Hz by default (Settings) |
| Driver camera (front) | Signals only: face found, eye openness, eyes closed, yawn, hands, phone in hand, seat belt. Uses Apple Vision on the phone. | About 1 Hz |
| Road camera (back) | Signals only: car ahead with distance, headway and time to collision; traffic light state; stop signs; lane position and changes; cut-ins; pedestrians and cyclists. Uses Apple Vision and the bundled YOLOv3-Tiny model on the phone. | About 1 Hz |
| Phone health | Battery level, charging state, thermal state, Low Power Mode | Every 5 s and on every change |

Both cameras run together only on phones that support `AVCaptureMultiCamSession` (iPhone XS or XR and newer). On other phones the road camera is off and only the driver camera runs. When the phone gets hot, the app drops road-camera processing first. If it reaches critical heat, it turns both cameras off and keeps GPS, motion and phone health running. The trip's `metadata.json` records each of these heat events.

Before a camera trip, a short calibration checks the face, hands, phone-in-hand and seat-belt detectors. A channel that fails calibration writes `not_calibrated` rather than guessing, and the pipeline skips those checks.

### Background recording

Background recording covers GPS and motion only, plus phone health. iOS stops the cameras when the phone locks, so a camera trip keeps the screen on and dims it after 10 seconds without a touch. With **Camera-free trips** turned on in Settings, both cameras stay off, the screen can lock, and GPS, motion and phone health keep recording in the background. Those trips have no `driver.jsonl` or `road.jsonl`.

## Output files

Trips are saved on the phone in `Documents/Trips/<trip_id>/`. You can also reach them from the Files app under *On My iPhone*. The trip id is the local start time plus a random suffix, for example `20260101-080000-AB12`. To export a stopped trip, go to the **Trips** list and tap **Share files** or **Share .zip**. You can send it by AirDrop, save it to Files, and so on.

| File | Data contract | Notes |
| --- | --- | --- |
| `metadata.json` | metadata.json (recommended) | Trip id, start and end, phone model, iOS and app version, calibration results, heat events, file list and settings |
| `gps.jsonl` | Tier 1: GPS (required) | |
| `motion.jsonl` | Tier 2a: Motion | |
| `driver.jsonl` | Tier 2b: Driver camera signals | Camera trips only |
| `road.jsonl` | Tier 2c: Road camera signals | Camera trips on multi-camera phones. Always written on camera trips, with `roadStatus` showing when the camera was off. |
| `phone_health.jsonl` | Device housekeeping | Read for the data-quality report only |
| `safety_events.json`, `safety_score.json` | Device housekeeping | The phone's own harsh-driving events and summary, with the vehicle and driver labels from Settings. The pipeline runs its own detection and does not rely on these. |
| `markers.json` | Device housekeeping | One entry per **Record Now** tap |
| `*.csv` | Not read | The same rows as CSV, only when **Also write CSV** is on in Settings |
| `*.mp4` | Not read | **Record Now** clips (see Privacy) |

All timestamps are Unix milliseconds (`timestampMs`). Values the phone couldn't measure are `null` or a status word (`not_supported`, `not_calibrated`, `not_detected`), never 0.

To analyse a trip on your computer:

```
tripcoach import ~/Downloads/20260101-080000-AB12
tripcoach run <trip_id>
```

## Privacy

- **Video stays on the phone.** Camera frames are processed in memory on the phone, and only the resulting signals (numbers and flags) are written to the trip files. The app does not record the drive, makes no network calls and uploads nothing.
- **Clips are saved only when you ask.** Tapping **Record Now** saves a short driver and road clip (`.mp4`) to the trip folder on the phone. Without that tap, a trip contains no video.
- **You choose what leaves the phone.** **Share files** and **Share .zip** send everything in the trip folder, including any Record Now clips. To share signals only, delete the clips in the Files app (*On My iPhone › Ticket Coach Collector › Trips › <trip_id>*) before you share. To share a clip on its own, long-press it there and tap **Share**. `tripcoach` never reads video.
- GPS is logged only between **Start** and **Stop**.
- Your trip files contain your exact routes. Don't commit them or post them publicly. The repo's `.gitignore` already excludes `trips/`.

## Requirements

- iOS 17.0 or later on an iPhone. The Simulator builds and runs the interface, but it has no cameras or motion data.
- Xcode 16 or later. The project uses Xcode 16's folder-synchronized groups. It was last built with Xcode 27.2.
- No third-party packages, Pods or Swift packages. The only bundled third-party file is the YOLOv3-Tiny Core ML model (see [NOTICE](../NOTICE)).

## Build and run with your own signing team

The project ships with no development team and a placeholder bundle ID, `com.example.ticketcoach.collector`.

1. Open `app/DriverRiskLogger.xcodeproj` in Xcode.
2. Select the **DriverRiskLogger** target, then **Signing & Capabilities**.
3. Under **Team**, choose your own Apple ID or team. A free personal team works for your own phone.
4. Change **Bundle Identifier** to one you own, for example `com.yourname.ticketcoach.collector`.
5. Connect your iPhone, select it as the run destination, and press Run. The first time, trust the developer certificate on the phone: **Settings > General > VPN & Device Management**.

Please don't commit your team ID or bundle ID back to the repo.

To check that it compiles without signing:

```
cd app
xcodebuild -project DriverRiskLogger.xcodeproj -scheme DriverRiskLogger \
  -destination 'generic/platform=iOS Simulator' \
  CODE_SIGNING_ALLOWED=NO build
```

The Xcode target, scheme and Swift types keep the app's original internal name, `DriverRiskLogger`. The name users see on the phone is **Ticket Coach Collector**.

## Settings

Every threshold (eye-closed time, harsh-braking g, motion rate and so on) is in the app's **Settings** screen and stored in `UserDefaults`, so you can change them without rebuilding. The vehicle and driver labels you enter there go into `safety_events.json`. Leave them generic if you plan to share trips.

## License

Apache 2.0, like the rest of the repo. YOLOv3-Tiny is by Joseph Redmon and Ali Farhadi. See [NOTICE](../NOTICE).
