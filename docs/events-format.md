# Events format (events version 1.2)

Stage 3 writes `03_events/events.json`: one object per trip with an `events` list. The report and any other tool read this file; fields are only ever added, never renamed. `eventsVersion` changes when fields are added.

Stage 3 writes these files to `trips/<trip_id>/03_events/`:

| file | for | coordinates? |
|---|---|---|
| `events.json` | the full result, including a map position per event | yes (`location`) |
| `trip_report_input.json` | the same events without coordinates; **the only file the AI coaching step reads** | **none** |
| `route.json` | a route fingerprint for comparing trips (1.2) | **none** (grid cells only) |
| `review.json` | review questions and the driver's answers (`tripcoach review`); kept when stage 3 reruns | no |
| `debug/detections.csv` | every raw detection, including ones below a threshold | no |

`summary.html` is a viewer for people; nothing should parse it.

## Times and time zone

Event times (`start`, `end`) are **local time, ISO 8601 with the UTC offset** (for example `2026-12-03T08:30:22-06:00`), in the trip's IANA time zone. That zone is stored once per trip:

- `localTimeZone` at the top of `events.json` and `trip_report_input.json`;
- `trips/<trip_id>/trip.json` (see below).

`startMs` and `endMs` are Unix milliseconds (UTC), the same clock as every trip file.

## events.json

```json
{
  "eventsVersion": "1.2",
  "enrichmentVersion": "1.1",
  "tripId": "20261203-082120-ABCD",
  "localTimeZone": "America/Chicago",
  "events": [ <event>, ... ],          // sorted by start time; ids E01, E02, ...
  "observations": [ <event>, ... ],    // review-only: ids O01, ...; never counted unless confirmed
  "notChecked": [ {"check": "seat_belt", "reason": "calibration failed, low light"} ],
  "checks": { "<check>": {"status": "ran" | "not_applicable" | "not_checked", "detail": "..."} },
  "counts": { "possible_ticket": 4, "worth_a_look": 10, "good_habit": 2,
              "violation": 5, "risk_factor": 10, "good_habit_events": 2,
              "needs_review": 12, "observations": 3 },
  "stopSigns": [ {"nodeId": 123, "outcome": "full_stop" | "rolling_stop" | "ran_stop_sign",
                  "minSpeedMph": 0.4, "stillS": 1.2, "road": "Birch Street", "time": "..."} ]
}
```

Checks: `speeding`, `school_zones`, `stop_signs`, `red_lights`, `following_distance`, `phone_use`, `seat_belt`, `wrong_way`, `prohibited_turns`, `harsh_events`, `drowsiness`.
- `not_checked`: the check could not run, for the reason given. These also appear in `notChecked`.
- `not_applicable`: the check ran but there was nothing to check, for example no stop signs on the route.

### Event fields

This table lists every field stage 3 writes. It was generated from real `events.json` files, so the names and types are exact.

| field | type | meaning |
|---|---|---|
| `id` | string | `E01`… in time order (`O01`… for observations); stable within the trip |
| `type` | string | see [Types and their metrics](#types-and-their-metrics) |
| `kind` | string | `violation`, `risk_factor` or `good_habit` |
| `category` | string | `possible_ticket` (a violation with `couldBeCited`), `worth_a_look` or `good_habit` |
| `title`, `description` | string | plain-English one-liner and detail, numbers included |
| `start`, `end` | string | local time, ISO 8601 with UTC offset (see above) |
| `startMs`, `endMs` | number | Unix ms |
| `durationS` | number | seconds from `start` to `end` (for merged events this includes the gaps; the time over the threshold is in `metrics.durationS`) |
| `roadName` | string \| null | most common road during the event |
| `roadType` | string | `motorway`, `primary arterial`, `secondary arterial`, `collector`, `residential` or `service`, from the OSM `highway` tag as is (a frontage road tagged `highway=secondary` is a secondary arterial) |
| `city`, `county` | string | from US Census boundaries; a city of `unincorporated` means outside any city |
| `likelyAgency`, `likelyCourt` | string[] | most likely first; always *likely*, never certain |
| `metrics` | object | the measured values, per type (below) |
| `threshold` | object | the thresholds from `config/thresholds.yaml` that applied |
| `confidence` | string | `high`, `medium` or `low`: how sure the **data** is |
| `confidenceReason` | string | one line |
| `context` | string[] | conditions at the time (below) |
| `weight` | string | `none`, `low`, `medium` or `high`: how much it **matters** |
| `weightReasons` | string[] | the base weight, then each raise or cut, in order |
| `couldBeCited` | object \| null | `{offense, statute, band?}`; statutes are for orientation only |
| `linkedEvents` | string[] | ids of harsh events within 10 s that raised this event's weight (and, on a harsh event, the incident it is linked to) |
| `location` | object | `{lat, lon}`: map position (`events.json` only, never in `trip_report_input.json`) |
| `needsReview` | boolean | doubtful: asked about in `tripcoach review`, counted only if confirmed |
| `reviewReasons` | string[] | why: `low confidence: …`, `phone detector not verified`, `yawn detector not verified`, `candidate school zone`, `red light seen in 1 frame only` |
| `reviewKey` | string \| null | events with the same key share one question: `phone_use`, `frequent_yawning`, `school_zone\|<zoneId>`, `red_light\|<road>`, `<type>\|<road>` |
| `ifConfirmed` | object \| null | `{kind, weight, couldBeCited}` the event takes if the driver answers yes (its confidence also rises one level) |
| `occurrences` | object[] | the detections merged into this event: `{start, startMs, endMs, durationS, severity}` |
| `osmWayIds` | number[] | OSM ways the event covered |
| `locationKey` | string \| null | **(1.2)** the fixed map feature the event belongs to, so the same spot matches across trips: `node/<id>` (the OSM node) for stop signs and signals, otherwise `way/<osmWayId>@<metres>`, the OSM way plus a 50 m bucket of the distance along it from the way's first node. `null` for whole-trip habits or off-map events |
| `synthetic` | boolean | **(1.2)** `true` only for events added to a demo trip |

**Confidence and weight are separate.** Confidence says how sure the data is; weight says how much the event matters (duration, school zone, linked harsh driving, enforcement windows). **Weight never changes confidence**, and a low-confidence event is never weighted above medium.

**"Could be cited" vs "possible".** `couldBeCited` names the state offense and mph band the event *could* be cited as; it is not a citation. Any finding whose data is not certain is called "possible" in the report.

**Labels.** Field values are stable codes; the report shows friendlier labels. For example, `phone_use` appears in the report as "Phone in hand".

Context tags:
- **Conditions:** `school_zone_active`, `work_zone`, `sun_glare`, `dark` (headlights required), `rain`, `low_visibility`.
- **Enforcement windows:** `late_night`, `weekend_night`, `holiday:<name>`. These raise weight by one level and never change confidence.

### Example

One speeding event, values from a real drive. The street, city, county, agency names, coordinates and OSM ids are made up.

```json
{
  "id": "E09",
  "type": "speeding",
  "kind": "violation",
  "category": "possible_ticket",
  "title": "Speeding on North Elm Drive",
  "description": "45.8 mph in a 40 mph limit (5.8 over) for 10 s. Crossed 40 and kept accelerating gently, about 0.01 g, peaking at 45.8 mph. Combined 2 detections less than 60 s apart (19 s in total).",
  "start": "2026-12-03T08:30:22-06:00",
  "end": "2026-12-03T08:31:39-06:00",
  "startMs": 1796308222999,
  "endMs": 1796308299000,
  "durationS": 76.0,
  "roadName": "North Elm Drive",
  "roadType": "secondary arterial",
  "city": "Testville",
  "county": "Example",
  "likelyAgency": ["Testville Police Department", "Texas Department of Public Safety", "Example County Sheriff's Office"],
  "likelyCourt": ["Testville Municipal Court", "Example County Justice of the Peace Court"],
  "metrics": {"peakMph": 45.8, "limitMph": 40.0, "peakMphOver": 5.8, "meanMphOver": 5.5, "durationS": 19.0,
              "accelToPeakG": 0.014,
              "acceleration": "Crossed 40 and kept accelerating gently, about 0.01 g, peaking at 45.8 mph.",
              "limitSource": "osm"},
  "threshold": {"overMph": 5, "minDurationS": 5, "crossed": "5+ s band"},
  "confidence": "low",
  "confidenceReason": "map-tagged limit but weak road match (0.78)",
  "context": ["low_visibility", "school_zone_active"],
  "weight": "low",
  "weightReasons": ["base low: 10 s over the limit"],
  "couldBeCited": {"offense": "Speeding", "statute": "Texas Transportation Code 545.351 / 545.352", "band": "1–10 mph over"},
  "linkedEvents": [],
  "location": {"lat": 30.2702, "lon": -97.7398},
  "needsReview": true,
  "reviewReasons": ["low confidence: map-tagged limit but weak road match (0.78)"],
  "reviewKey": "speeding|North Elm Drive",
  "ifConfirmed": {"kind": "violation", "weight": "low",
                  "couldBeCited": {"offense": "Speeding", "statute": "Texas Transportation Code 545.351 / 545.352", "band": "1–10 mph over"}},
  "occurrences": [
    {"start": "2026-12-03T08:30:22-06:00", "startMs": 1796308222999, "endMs": 1796308232999, "durationS": 10.0, "severity": 5.8},
    {"start": "2026-12-03T08:31:30-06:00", "startMs": 1796308290000, "endMs": 1796308299000, "durationS": 9.0, "severity": 5.7}
  ],
  "osmWayIds": [100000001, 100000002, 100000003],
  "locationKey": "way/100000002@50",
  "synthetic": false
}
```

### Types and their metrics

| type | kind | metrics | notes |
|---|---|---|---|
| `speeding` | violation | `peakMph`, `limitMph`, `peakMphOver`, `meanMphOver`, `durationS`, `accelToPeakG`, `acceleration` (sentence), `limitSource` | GPS Doppler speed ≥ 5 mph over for ≥ 5 s. Duration caps confidence and sets the base weight: 5–14 s low, 15–59 s medium, 60 s+ high. Confidence also depends on the limit: `user_confirmed` / `osm` with road match ≥ 0.8 = high; neighbour limits on both sides = medium; otherwise low. Cited by peak band: 1–10, 11–15, 16–20, 21+ mph over. |
| `school_zone_speeding` | violation | `peakMph`, `zoneLimitMph`, `peakMphOver`, `durationS`, `zoneStatus`, `school` | while `schoolZoneActive` is true, in a mapped (medium) or confirmed (high) zone only. A candidate zone (a school within 300 m, no mapped or confirmed rule) produces a review-only observation ("Possible school zone …, limit not confirmed") instead, with `zoneId` and `wayIds` in its metrics. |
| `rolling_stop`, `ran_stop_sign` | violation | `minSpeedMph`, `stillSeconds`, `stopNodeId`, `speedSamples` | Window is 30 m before to 20 m after the node. A full stop is ≤ 1 mph, or ≥ 0.5 s of accelerometer stillness. Rolling is 1–7 mph; ran is above 7. Medium at most. |
| `red_light`, `right_on_red_without_stop` | violation | `speedMph` / `minSpeedMph`, `turnDeg`, `redSeconds` | Only with the road camera's light state; the light must read red in 2+ frames (one frame = a review-only observation). Medium at most. |
| `following_too_closely` | violation | `minHeadwayS`, `meanHeadwayS`, `minDistanceM`, `durationS` | The lead vehicle must be tracked in every frame for 2 s; then headway < 1.0 s for ≥ 3 s above 25 mph. A one-frame distance jump is bridged but not measured. Medium at most. |
| `phone_use` | risk_factor until confirmed (a violation in an active school zone once confirmed) | `durationS`, `maxSpeedMph`, `inActiveSchoolZone` | Episodes over 3 s above 8 mph. While the detector is not verified (`detectors` in `thresholds.yaml`): low confidence, low weight, no `couldBeCited`; what it becomes if confirmed is in `ifConfirmed`. Shown in the report as "Phone in hand". |
| `no_seat_belt` | violation | `durationS` | only if seat-belt calibration passed |
| `wrong_way` | violation | `durationS` | `travelAgainstOneway` for ≥ 3 s |
| `prohibited_turn` | violation | `restriction`, `relationId`, `fromWay`, `toWay` | OSM turn restrictions (`no_*`, `only_*`) |
| `harsh_acceleration`, `harsh_braking`, `harsh_cornering` | risk_factor | `peakG`, `secondsOverThreshold`, `bursts`, `speedMph` | 0.3 g sustained 0.3 s; acceleration and braking must agree with the GPS speed change. Low weight alone. Linked within 10 s to a possible ticket, it raises that ticket's weight one level: acceleration that carries the driver over the limit; hard braking after close following, speeding or a late stop; cornering while speeding or during phone use. A cut-in within 3 s before braking sets that braking's weight to none. |
| `eyes_closed` | risk_factor | `durationS` | eyes closed ≥ 2 consecutive seconds while moving |
| `frequent_yawning` | risk_factor | `yawns` | ≥ 3 yawns in 10 min while moving with the face tracked. Detector not verified: low confidence and low weight until confirmed. |
| `slowed_for_school_zone` | good_habit | `maxSpeedMph`, `zoneStatus`, `school` | |
| `smooth_acceleration` | good_habit | `maxAccelG`, `p95AccelG`, `briefHarshStarts` | 95% of GPS-measured speed-ups under 0.25 g; harsh accelerations only brief (< 1 s) and rare |
| `held_the_limit` | good_habit | `shareAtOrUnder`, `movingMinutes`, `roads` | at or within 3 mph of the limit ≥ 90% of moving time, on high-confidence roads only |
| `full_stops` | good_habit | `stopSigns` | every counted stop sign was a full stop |

Same-type events less than 60 s apart are merged into one: the worst occurrence gives the values, `durationS`, `secondsOverThreshold` and `yawns` are summed, the highest weight wins, and every detection is listed in `occurrences`.

**What the report leaves out.** Harsh acceleration, braking or cornering appears in the report only when it is linked to a possible ticket, inside that ticket's card. Standalone harsh events, drowsiness signals and events from detectors not yet verified stay in this file but not in the report.

Nothing is ever labelled as impairment.

## review.json

```json
{"tripId": "...",
 "questions": [{"key": "phone_use", "kind": "detector", "type": "phone_use", "count": 9,
                "text": "Phone in hand: 9 times, mostly on Oak Parkway and State Highway 99. Were you holding the phone?",
                "options": "yes_no_some", "eventIds": ["E03", "..."], "reasons": ["phone detector not verified"],
                "answer": "yes" | "no" | "some" | "not_sure" | null, "answeredAt": "<UTC ISO>" | null,
                "zone": {"zoneId", "school", "limitMph", "wayIds", "date"}   // school-zone questions only
               }],
 "earlierAnswers": [ ... ]}     // answers to questions a rerun no longer asks, kept for later
```

The report applies the answers:
- **yes:** the group counts. Confidence rises one level, and `ifConfirmed` is applied.
- **no:** "Dismissed by driver".
- **some, not sure or no answer:** "Unconfirmed", never counted as a possible ticket.

A yes on a school zone also adds it to `config/confirmed_zones.yaml` (with `way_ids`, the limit and `seen_date`). Stage 2 then reruns and treats the zone as confirmed, and it is never asked about again.

## trip_report_input.json

The same events (without `location`) plus trip facts. The file contains **no coordinates**: no `lat`, `lon`, `latitude`, `longitude`, `location`, `coordinates` or `bbox` keys anywhere.

```json
{
  "eventsVersion": "1.2", "enrichmentVersion": "1.1", "tripId": "...", "localTimeZone": "America/Chicago",
  "trip": {"start": "<local ISO>", "end": "...", "durationMin": 25.0, "distanceKm": 15.64,
           "cities": ["Testville", "Northport"], "counties": ["Example"],
           "roads": [{"roadName": "North Elm Drive", "roadType": "secondary arterial", "minutes": 4.6, "limitsMph": [40.0]}]},
  "conditions": {"weather": [{"hourUtc": "...", "description": "fog", "temperatureC": 17.1,
                              "precipitationMm": 0.0, "visibilityUnder1000ft": true}],
                 "weatherNote": "...", "darkMinutes": 0, "glareFixes": 0},
  "dataQuality": {"channels": [{"channel": "gps", "usable": true, "reason": "..."}],
                  "problems": ["..."], "speedLimitSources": {"osm": 0.69, "...": 0},
                  "limitSourceDistanceShare": {"osm": 0.72, "...": 0}, "postedLimitDistanceShare": 0.72},
  "counts": {...}, "checks": {...}, "notChecked": [...], "events": [...], "observations": [...], "stopSigns": [...]
}
```

`speedLimitSources` is the share of *seconds* by limit source; `limitSourceDistanceShare` is the share of *distance*, and `postedLimitDistanceShare` is the distance share on posted limits (`osm` + `user_confirmed`).

## route.json (1.2)

A route fingerprint, so later tools can recognise a routine route without storing where it starts or ends:

```json
{
  "tripId": "...",
  "startCell": "g005:6053:-19549",
  "endCell": "g005:6054:-19549",
  "cellSizeDeg": 0.005,
  "wayIds": [100000001, 100000002, 100000003],
  "distanceKm": 15.64,
  "weekday": "Thursday",
  "localTimeZone": "America/Chicago"
}
```

- `startCell` and `endCell`: grid cells `g005:<i>:<j>`, with `i = floor(lat / 0.005)` and `j = floor(lon / 0.005)`. That is about 550 m north–south and roughly 470 m east–west in Texas. They are never exact coordinates.
- `wayIds`: the OSM ways driven, in order, from confident map matches (snap ≥ 0.8), with consecutive repeats collapsed.
- `weekday`: the local weekday of the trip start.

## trip.json (1.2)

`trips/<trip_id>/trip.json` holds trip-level facts that do not depend on any stage. `tripcoach import` writes it, and `tripcoach enrich` writes it if it is missing.

```json
{"tripId": "...", "driverId": "me", "vehicleId": "car1",
 "localTimeZone": "America/Chicago", "localTimeZoneSource": "first GPS point"}
```

- `driverId` and `vehicleId`: from `config/profile.yaml` (defaults `me` and `car1`). They are ids only, never names, plates or VINs.
- `localTimeZone`: the IANA zone of the trip's first GPS point, looked up offline. Without a usable GPS point it is the configured default, and `localTimeZoneSource` says so.

Stage 2 copies these into `02_enriched/context.json` (`localTimeZone`, `localTimeZoneSource`, `driverId`, `vehicleId`). Stage 2 also adds `wayOffsetM` to each point in `enriched.jsonl`: the distance along the matched OSM way from its first node, which `locationKey` uses.

## debug/detections.csv

Columns: `rule, type, start, end, durationS, metric, value, threshold, outcome`.

`outcome` is one of:
- `event`: became an event;
- `check`: a stop-sign check;
- `below minimum duration` or `below threshold`: dropped, with the measured value, so a near-miss can still be inspected;
- `review only: candidate zone` or `review only: one frame`: became an observation.
