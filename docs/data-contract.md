# Trip Data Contract

Any data source can feed the pipeline if it converts its data into this one format. A phone app, a dashcam or vehicle data each needs only a small adapter. What a trip contains decides which checks can run, and the data-quality report says which checks ran and which didn't.

## How it fits

1. **Adapter:** converts a device's native files into this contract.
2. **Import and quality** (`tripcoach import`, then the first part of `tripcoach enrich`): copies the files into `trips/<trip_id>/01_raw/` unchanged, validates them, and reports what is present.
3. **Enrichment** (`tripcoach enrich`): adds road, speed limit, zones, weather and sun from GPS alone.
4. **Detection** (`tripcoach detect`): runs only the checks the trip's tiers support, and lists the rest as not checked.

## Trip folder

One folder per trip. File names are fixed:

- `metadata.json`: trip metadata (recommended)
- `gps.jsonl`: Tier 1 (required)
- `motion.jsonl`: Tier 2a (optional)
- `driver.jsonl`: Tier 2b (optional)
- `road.jsonl`: Tier 2c (optional)
- `phone_health.jsonl`, `safety_score.json`, `safety_events.json`, `markers.json`: device housekeeping from the reference phone app (optional; read for the data-quality report only)

Device events (Tier 3) are not read in v0.1.0; see below.

All timestamps are Unix milliseconds in UTC, in a field called `timestampMs`. Units are metric in the files, with meters, m/s, g and rad/s. A value the device couldn't measure is `null`, or one of these status words: `not_supported`, `not_calibrated`, `not_detected`. A status word is always read as missing, never as 0, and a missing value is never written as 0. Field names are camelCase in the `.jsonl` files and snake_case in `metadata.json`.

Not to be confused with `trips/<trip_id>/trip.json`, which the pipeline writes itself at import (driver and vehicle ids and the trip's time zone; see [events-format.md](events-format.md)). An adapter does not write it.

## metadata.json (recommended)

| Field | Meaning |
| --- | --- |
| trip\_id | Unique ID; becomes the trip id. Without it, the id is the start time plus a short hash of the files |
| trip\_start\_ms, trip\_end\_ms | Trip window (Unix ms). Without them the window comes from the first and last samples |
| calibration | Per channel: `{ran, face, hands, phone_in_hand, seat_belt}`, each `{status, detail}`. Status `calibrated` means the channel passed; anything else (for example `low_light`) keeps that channel's checks from running |
| heat\_events | Optional: times the device throttled or switched cameras off for heat |
| files | Optional: the files the device wrote |

## Tier 1: GPS (required)

At least 1 Hz. Each line:

| Field | Required | Meaning |
| --- | --- | --- |
| timestampMs | Yes | Fix time |
| latitude, longitude | Yes | WGS84 degrees |
| horizontalAccuracyM | Yes | Horizontal accuracy in meters; fixes worse than 20 m are dropped |
| speedMps | Recommended | Device-reported (Doppler) speed; `null` or negative if unknown |
| courseDeg | Recommended | Heading |
| altitudeM | Optional | Not used yet |

**Unlocks:** speeding (with the map limit), school and work zone speeding (as "possible"), stop signs from the map at low confidence, wrong way on one-way streets, U-turns, and weather and sun context.

## Tier 2a: Motion (optional)

At least 25 Hz, ideally 100 Hz. Each line has `timestampMs` and, in the raw device frame:

| Field | Meaning |
| --- | --- |
| userAccelXG, userAccelYG, userAccelZG | Acceleration without gravity, in g |
| accelXG, accelYG, accelZG | Acceleration including gravity, in g (gives the phone's orientation) |
| gyroXRadS, gyroYRadS, gyroZRadS | Rotation rate, rad/s |

The pipeline turns these into forward, braking and lateral g itself, using gravity and the GPS speed change, so no mount orientation is needed.

**Unlocks:** harsh acceleration, braking and cornering, confirming a full stop at a stop sign, and crash detection.

## Tier 2b: Driver camera signals (optional)

About 1 Hz. Each line holds signals, never video. Flags are `1` or `0`, or a status word:

| Field | Meaning |
| --- | --- |
| timestampMs | Sample time |
| faceDetectedFlag | Face found |
| eyesClosedFlag, yawnFlag | Drowsiness signs |
| leftEyeOpenness, rightEyeOpenness | 0–1 (optional) |
| phoneInHandFlag | Phone in hand |
| seatBeltFlag | Belt strap seen |
| handsOnWheelFlag | Optional |

**Unlocks:** handheld phone use, seat belt, drowsiness context. These stay low confidence until the device is verified.

## Tier 2c: Road camera signals (optional)

About 1 Hz:

| Field | Meaning |
| --- | --- |
| timestampMs | Sample time |
| roadStatus | `ok` while the camera is running; anything else (for example `dropped_heat`) means no road data for that second |
| roadFrameCount | Frames analysed that second (optional; `0` also means no road data) |
| leadVehicleFlag | `1` when a car ahead is tracked |
| leadVehicleDistanceM, leadVehicleHeadwayS, leadVehicleTtcS | Distance, time gap and time-to-collision to the car ahead |
| trafficLightState | `red`, `yellow`, `green` or `none` |
| stopSignFlag | A stop sign seen |
| laneChangeFlag, laneDepartureFlag, laneOffsetM | Lane events and position |
| cutInFlag | A vehicle entered your lane ahead |
| pedestrianOrCyclistFlag, trafficDensity, trafficFlow | Optional context |

**Unlocks:** red light and right on red, following too closely, camera-confirmed stop signs, lane changes, and cut-in context that clears harsh braking.

## Tier 3: Device events (planned)

Ready-made events from devices such as fleet dashcams. v0.1.0 does not read them yet; this is the planned format:

| Field | Meaning |
| --- | --- |
| timestampMs, endMs | When it happened |
| type | Mapped to our names, for example following\_too\_closely or rolling\_stop |
| vendorType | The device's own label, kept as-is |
| vendorConfidence | If the device gives one |
| clipRef | Optional video file name |

Device events will be treated as evidence, not as final answers. Detection will check them against Tiers 1 and 2 when those exist, and the event will keep the vendor's label so differences between devices stay visible.

## Example sources

| Source | Typical tiers |
| --- | --- |
| Phone app (ours) | 1, 2a, 2b, 2c (the road camera may drop out for heat) |
| Consumer dashcam with GPS | 1, and video for manual review; night vision helps |
| Fleet dashcam (Samsara, Motive style) | 1, 3, sometimes 2b |
| OBD-II dongle | 1 (with true vehicle speed), partial 2a |
| Built-in car OS | 1, plus turn signal and seat belt directly |

## Rules

- A check runs only if its tiers are present and usable on this trip. Otherwise it goes in the not checked list with the reason.
- Confidence comes from the weakest input it used.
- The agent sees only the detection output (`03_events/trip_report_input.json`, with no coordinates), never these files.
