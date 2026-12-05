# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""Future-ready fields (additive): trip.json, event locationKey, synthetic, localTimeZone,
and 03_events/route.json."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from conftest import ROOT, gps_rows
from test_tripcoach import CAL, OFF, TH, drive, home, pt, raw_trip, seg, sens, signal_trip, trip  # noqa: F401
from tripcoach import trip_info
from tripcoach.detect.core import Event, location_key
from tripcoach.detect.run import detect, events_document, route_cell, route_fingerprint
from tripcoach.home import Home


# --- trip.json ----------------------------------------------------------------------

def _home_with_gps(tmp_path: Path, rows, profile: str = None) -> Home:
    h = Home(tmp_path / "home")
    (h.root / "config").mkdir(parents=True)
    (h.root / "config" / "school_hours.yaml").write_text("default:\n  timezone: America/Chicago\n")
    if profile is not None:
        (h.root / "config" / "profile.yaml").write_text(profile)
    raw = h.stage_dir("T", "raw")
    raw.mkdir(parents=True)
    if rows is not None:
        (raw / "gps.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return h


def test_trip_json_defaults_and_time_zone_from_first_gps_point(tmp_path):
    rows = [{"timestampMs": 1, "latitude": None, "longitude": None},              # no fix yet
            {"timestampMs": 2, "latitude": 30.2672, "longitude": -97.7431}]       # Austin
    h = _home_with_gps(tmp_path, rows)
    info = trip_info.write(h, "T")
    assert info == {"tripId": "T", "driverId": "me", "vehicleId": "car1", "localTimeZone": "America/Chicago",
                    "localTimeZoneSource": "first GPS point"}
    assert json.loads((h.trip("T") / "trip.json").read_text()) == info


def test_trip_json_profile_override_and_other_zones(tmp_path):
    h = _home_with_gps(tmp_path, [{"latitude": 33.4484, "longitude": -112.0740}],      # Phoenix: no DST
                       profile="driver_id: alex\nvehicle_id: van2\n")
    info = trip_info.build(h, "T")
    assert (info["driverId"], info["vehicleId"], info["localTimeZone"]) == ("alex", "van2", "America/Phoenix")


def test_trip_json_falls_back_to_config_without_gps(tmp_path):
    h = _home_with_gps(tmp_path, None)
    info = trip_info.build(h, "T")
    assert info["localTimeZone"] == "America/Chicago" and "config default" in info["localTimeZoneSource"]


def test_ensure_keeps_an_existing_trip_json(tmp_path):
    h = _home_with_gps(tmp_path, [{"latitude": 30.2672, "longitude": -97.7431}])
    (h.trip("T") / "trip.json").write_text(json.dumps({"tripId": "T", "driverId": "kept", "vehicleId": "v",
                                                       "localTimeZone": "America/Denver"}))
    assert trip_info.ensure(h, "T")["driverId"] == "kept"
    (h.trip("T") / "trip.json").unlink()
    assert trip_info.ensure(h, "T")["driverId"] == "me"                         # written when missing


# --- locationKey -------------------------------------------------------------------------

def _ev(typ, points, **metrics):
    return Event(typ, "violation", points[0]["t_ms"], points[-1]["t_ms"] + 1000, "", "", metrics, {},
                 "medium", "", points=points)


def test_location_key_for_stop_signs_and_signals():
    pts = drive(5, 20)
    assert location_key(trip(pts), _ev("rolling_stop", pts, stopNodeId=77)) == "node/77"
    sig = [dict(p, signalNodeId=55 if i < 3 else None) for i, p in enumerate(pts)]
    assert location_key(trip(sig), _ev("red_light", sig)) == "node/55"


def test_location_key_way_plus_50m_bucket_matches_across_trips():
    def at(offset):
        pts = [dict(p, osmWayId=1, wayOffsetM=offset) for p in drive(3, 45)]
        return location_key(trip(pts), _ev("speeding", pts))
    assert at(0.0) == at(49.9) == "way/1@0"
    assert at(50.0) == at(51.0) == "way/1@50"
    assert at(1234.5) == "way/1@1200"


def test_location_key_is_null_off_the_map_and_for_whole_trip_habits():
    pts = [dict(p, osmWayId=None, wayOffsetM=None) for p in drive(3, 30)]
    assert location_key(trip(pts), _ev("speeding", pts)) is None
    on = [dict(p, wayOffsetM=10.0) for p in drive(3, 30)]
    assert location_key(trip(on), _ev("held_the_limit", on)) is None


def test_every_event_has_location_key_synthetic_false_and_the_trip_has_a_time_zone():
    pts = [dict(p, wayOffsetM=100.0 + i * 15) for i, p in enumerate(drive(8, 38) + drive(20, 50, start=8))]
    td = trip(pts, localTimeZone="America/Chicago")
    doc = events_document(td, detect(td, TH, CAL, OFF), "T")
    assert doc["localTimeZone"] == "America/Chicago" and doc["events"]
    for e in doc["events"]:
        assert e["synthetic"] is False and "locationKey" in e
    sp = next(e for e in doc["events"] if e["type"] == "speeding")
    assert re.fullmatch(r"way/1@\d+", sp["locationKey"])
    assert sp["start"].endswith("-06:00")                                   # local time with its UTC offset


# --- route.json ----------------------------------------------------------------------------

def test_route_fingerprint_has_cells_ordered_ways_and_no_coordinates():
    pts = (drive(4, 30, way=11) + drive(3, 30, start=4, way=12) + [pt(7, 30, way=99, snap=0.4)]   # weak match: skipped
           + drive(3, 30, start=8, way=12) + drive(3, 30, start=11, way=13))
    td = trip(pts, localTimeZone="America/Chicago", window={"startMs": pts[0]["t_ms"], "durationS": 14})
    r = route_fingerprint(td)
    assert r["wayIds"] == [11, 12, 13]                                         # repeats collapsed, order kept
    assert r["startCell"] == route_cell(pts[0]["lat"], pts[0]["lon"]) and r["startCell"].startswith("g005:")
    assert r["weekday"] == "Tuesday" and r["localTimeZone"] == "America/Chicago"
    text = json.dumps(r)
    assert '"lat"' not in text and '"lon"' not in text
    assert f"{pts[0]['lat']}" not in text and f"{pts[0]['lon']:.4f}" not in text   # never exact coordinates
    # Nearby starts on another day land in the same cell.
    assert route_cell(30.26721, -97.74309) == route_cell(30.2690, -97.7420)


# --- End to end: import → enrich → detect -------------------------------------------------

def test_pipeline_writes_trip_json_way_offsets_and_route_json(home, make_trip, capsys):
    from tripcoach.cli import main
    folder = raw_trip(make_trip)
    assert main(["import", str(folder)]) == 0
    tid = capsys.readouterr().out.splitlines()[0]
    t = home / "trips" / tid
    info = json.loads((t / "trip.json").read_text())
    assert info["localTimeZone"] == "America/Chicago" and info["driverId"] == "me" and info["vehicleId"] == "car1"
    assert main(["enrich", tid]) == 0 and main(["detect", tid]) == 0
    rows = [json.loads(l) for l in (t / "02_enriched" / "enriched.jsonl").read_text().splitlines()]
    matched = [r for r in rows if r["osmWayId"] is not None]
    assert matched and all(isinstance(r["wayOffsetM"], float) for r in matched)
    ctx = json.loads((t / "02_enriched" / "context.json").read_text())
    assert ctx["localTimeZone"] == "America/Chicago" and ctx["vehicleId"] == "car1"
    route = json.loads((t / "03_events" / "route.json").read_text())
    assert route["wayIds"] == [101] and route["startCell"].startswith("g005:")
