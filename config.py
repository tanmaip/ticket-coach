# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""Tunable thresholds for the trip-analysis backend.

Every number the analysis uses to decide something lives here, so it can be
changed without touching the code.
"""

# --- Files -------------------------------------------------------------------

#: Line-per-row files written by the phone app (one JSON object per line).
JSONL_FILES = ["gps", "motion", "driver", "road", "phone_health"]

#: Whole-file JSON documents written by the phone app.
JSON_FILES = ["safety_events", "safety_score", "markers", "metadata"]

#: Text values the app writes instead of a number. They are kept as text and
#: always treated as missing data, never as zero.
SENTINELS = frozenset({"not_calibrated", "not_detected", "not_supported"})

# --- GPS ---------------------------------------------------------------------

#: Fixes with a horizontal accuracy worse (larger) than this are dropped, metres.
GPS_MAX_ACCURACY_M = 20.0

#: A stretch with no GPS fix longer than this counts as a gap, seconds.
GPS_GAP_S = 3.0

#: In the aligned 1 Hz table, the last GPS value is carried forward for at most
#: this many seconds, then left empty.
GPS_CARRY_FORWARD_S = 3

#: Fixes with no valid GPS (Doppler) speed get a speed from the distance to the
#: previous kept fix, only if both fixes are at least this accurate (metres) ...
POSITION_SPEED_MAX_ACCURACY_M = 10.0
#: ... and the time between them is at most this (seconds). This speed is for
#: stop and low-speed checks only, never for speeding.
POSITION_SPEED_MAX_GAP_S = 2.0
#: ... and only when the distance moved is more than this many times the larger
#: of the two accuracies, or both accuracies are at most POSITION_SPEED_FINE_ACCURACY_M.
POSITION_SPEED_MIN_MOVE_FACTOR = 2.0
POSITION_SPEED_FINE_ACCURACY_M = 5.0

#: A no-fix gap counts as "while moving" (a data problem) when the speed on either
#: side of it is above this; otherwise it is "while stationary".
GAP_MOVING_MPH = 3.0

#: Report a distance mismatch when the GPS distance and the app's
#: totalDistanceDrivenMeters differ by more than this share.
DISTANCE_MISMATCH_SHARE = 0.10

#: Mean Earth radius for the haversine formula, metres.
EARTH_RADIUS_M = 6_371_008.8

# --- Motion ------------------------------------------------------------------

#: A spacing between motion samples longer than this counts as a gap, seconds.
MOTION_GAP_S = 0.5

# --- Channels ----------------------------------------------------------------

#: A channel is usable only if it has real values for at least this share of
#: the trip (and, where calibration applies, calibration passed).
USABLE_MIN_SHARE = 0.50

#: Calibration status that counts as passed (metadata.json → calibration).
CALIBRATION_PASSED = "calibrated"

#: Road-camera status that counts as active (road.jsonl → roadStatus).
ROAD_ACTIVE_STATUS = "ok"

# --- Units -------------------------------------------------------------------

MPS_TO_MPH = 2.2369362920544

# --- Report ------------------------------------------------------------------

#: How many problems the console summary lists.
TOP_PROBLEMS = 3
