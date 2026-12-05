# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""Tests for step 2 (enrichment). No network: Overpass and Open-Meteo answers
come from tests/fixtures, and opening a socket fails the test."""
from __future__ import annotations

import json
import socket
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from astral import Observer
from astral.sun import azimuth, elevation, sunset

from conftest import ROOT
from fixtures.build_fixtures import LAT0, LON0, ll
from pipeline.enrich import http
from pipeline.enrich.geo import LocalProjection
from pipeline.enrich.map_match import Network, build_segments, distance_ahead, parse_osm, snap_fixes, stop_ahead
from pipeline.enrich.road import parse_maxspeed
from pipeline.enrich.schools import match_schools
from pipeline.enrich.settings import load_settings
from pipeline.enrich.sun import glare_risk, sun_for_trip
from pipeline.enrich.weather import weather_for_trip

FIX = Path(__file__).resolve().parent / "fixtures"
CFG = load_settings()
MM = CFG["map_match"]


# --- No network; fixture answers ---------------------------------------------

def network():
    osm = parse_osm(json.loads((FIX / "overpass_test_area.json").read_text()))
    proj = LocalProjection(LAT0, LON0)
    return Network(osm, proj), osm, proj


def fx(x, y, course, mph, t_ms=0):
    return {"x": x, "y": y, "course": course, "speedMph": mph, "t_ms": t_ms}


# --- maxspeed and segment records ------------------------------------------------

@pytest.mark.parametrize("raw, mph, kind", [
    ("45 mph", 45.0, "value"), ("45", 28.0, "value"), ("72", 44.7, "value"), ("70 km/h", 43.5, "value"),
    ("none", None, "none"), ("signals", None, "unparsed"), ("US:urban", None, "unparsed"),
    ("50;30", None, "unparsed"), (None, None, "missing"),
])
def test_parse_maxspeed(raw, mph, kind):
    assert parse_maxspeed(raw) == (mph, kind)


def test_segment_records():
    net, _, _ = network()
    segs = build_segments({100, 101, 102, 103, 105}, net, CFG["inferred_speed_limits_mph"])
    fwy, fr, elm, oak, work = (segs[k] for k in ["100", "101", "102", "103", "105"])
    # mph tag
    assert (fwy["speedLimitMph"], fwy["limitSource"], fwy["oneway"], fwy["dividedHighway"], fwy["lanes"]) == \
        (70.0, "osm", True, True, 3)
    # bare number = km/h
    assert (fr["speedLimitMph"], fr["limitSource"], fr["maxspeedRaw"]) == (44.7, "osm", "72")
    # missing → inferred from the road-class table; conditional stored, not applied
    assert (elm["speedLimitMph"], elm["limitSource"]) == (30.0, "inferred_from_road_class")
    assert elm["maxspeedConditional"] == "20 mph @ (Mo-Fr 07:00-08:00)"
    assert elm["oneway"] is False and elm["stopNodes"][0]["distanceAlongWayM"] == pytest.approx(380, abs=0.5)
    assert elm["stopNodes"][0]["directionKnown"] is False and elm["limitConfidence"] == "low"
    assert fwy["limitConfidence"] == "high" and fwy["limitSourceWayIds"] is None
    # restrictions and signals
    assert oak["turnRestrictions"] == [{"relationId": 300, "restriction": "no_left_turn", "role": "from"}]
    assert oak["signalNodes"][0]["distanceAlongWayM"] == pytest.approx(200, abs=0.5)
    # construction: work zone, no limit guessed
    assert work["workZone"] is True and work["limitSource"] == "unknown" and work["speedLimitMph"] is None
    assert all(s["source"] == "osm" and s["osmDataTimestamp"] == "2026-11-30T12:00:00Z" for s in segs.values())


# --- Snapping ------------------------------------------------------------------

def test_oneway_driven_both_directions():
    net, _, _ = network()
    north = snap_fixes([fx(-298, y, 0, 25) for y in range(-380, -99, 20)], net, MM)
    south = snap_fixes([fx(-302, y, 180, 25) for y in range(-100, -381, -20)], net, MM)
    for m in north:
        assert m["osmWayId"] == 103 and m["travelAgainstOneway"] is False and m["snapConfidence"] >= 0.8
    for m in south:
        assert m["osmWayId"] == 103 and m["travelAgainstOneway"] is True and m["snapConfidence"] >= 0.8


def test_frontage_road_next_to_freeway_picked_by_course():
    net, _, _ = network()
    # Midway between the eastbound freeway (y=0) and the westbound frontage road (y=20).
    west = snap_fixes([fx(x, 10, 270, 40) for x in range(400, -401, -20)], net, MM)
    east = snap_fixes([fx(x, 10, 90, 40) for x in range(-400, 401, 20)], net, MM)
    assert {m["osmWayId"] for m in west} == {101}
    assert {m["osmWayId"] for m in east} == {100}
    # Even a little closer to the freeway, westbound traffic stays on the frontage road.
    closer = snap_fixes([fx(x, 7, 270, 40) for x in range(400, -401, -20)], net, MM)
    assert {m["osmWayId"] for m in closer} == {101}
    # Never flagged as wrong-way (null where confidence is below 0.8, which it is midway between two roads).
    assert all(m["travelAgainstOneway"] is not True for m in west + east)
    on_road = snap_fixes([fx(x, 19, 270, 40) for x in range(400, -401, -20)], net, MM)
    assert all(m["osmWayId"] == 101 and m["travelAgainstOneway"] is False for m in on_road)


def test_low_speed_fix_keeps_previous_segment():
    net, _, _ = network()
    fixes = [fx(x, -200, 90, 20) for x in range(-560, -319, 20)]       # eastbound on Pine
    fixes.append(fx(-301, -195, None, 1.0))                             # stopped at Oak: 1 m from Oak, 5 m from Pine
    fixes.append(fx(-301, -195, 0, 2.0))                                # creeping, course unreliable
    m = snap_fixes(fixes, net, MM)
    assert {r["osmWayId"] for r in m[:-2]} == {104}
    assert m[-2]["osmWayId"] == 104 and m[-1]["osmWayId"] == 104
    # At normal speed heading north, the same spot switches to Oak.
    m2 = snap_fixes(fixes[:-2] + [fx(-301, -180, 0, 20)], net, MM)
    assert m2[-1]["osmWayId"] == 103


def test_distance_to_signal_and_stop_in_direction_of_travel():
    net, _, _ = network()
    segs = build_segments({102, 103}, net, CFG["inferred_speed_limits_mph"])
    north = snap_fixes([fx(-300, -300, 0, 25)], net, MM)[0]
    south = snap_fixes([fx(-300, -150, 180, 25)], net, MM)[0]
    assert distance_ahead(north["_along"], north["_forward"], segs["103"]["signalNodes"]) == pytest.approx(100, abs=1)
    assert distance_ahead(south["_along"], south["_forward"], segs["103"]["signalNodes"]) == pytest.approx(50, abs=1)
    past = snap_fixes([fx(-300, -120, 0, 25)], net, MM)[0]                # signal already behind
    assert distance_ahead(past["_along"], past["_forward"], segs["103"]["signalNodes"]) is None
    elm = snap_fixes([fx(300, -250, 0, 25)], net, MM)[0]
    d, nid = stop_ahead(elm["_along"], elm["_forward"], segs["102"]["stopNodes"], segs["102"]["lengthM"], 30)
    assert d == pytest.approx(230, abs=1) and nid == segs["102"]["stopNodes"][0]["nodeId"]


# --- Schools ---------------------------------------------------------------------

SCHEDULES = {
    "districts": {"test_isd": {"timezone": "America/Chicago", "school_days": [{"from": "2026-08-12", "to": "2026-12-18"}],
                               "weekdays": ["mon", "tue", "wed", "thu", "fri"],
                               "windows": [{"label": "arrival", "start": "07:15", "end": "08:15"}]}},
    "schools": {"x": {"name": "Test Elementary School", "district": "test_isd"}},
}
# 2026-12-01 is a Tuesday. 07:30 CST = 13:30 UTC; 10:00 CST = 16:00 UTC.
T_ACTIVE = int(datetime(2026, 12, 1, 13, 30, tzinfo=timezone.utc).timestamp() * 1000)
T_QUIET = int(datetime(2026, 12, 1, 16, 0, tzinfo=timezone.utc).timestamp() * 1000)


def test_school_nearby_with_and_without_schedule():
    _, osm, proj = network()
    fixes = [fx(-400, -200, 90, 20, T_ACTIVE), fx(300, -150, 0, 20, T_ACTIVE), fx(0, 0, 90, 60, T_ACTIVE)]
    near, schools = match_schools(fixes, osm, proj, 300, SCHEDULES)
    assert near[0] == ["way/200"] and near[1] == ["node/201"] and near[2] is None
    with_sched, without = schools["way/200"], schools["node/201"]
    assert with_sched["schoolName"] == "Test Elementary School" and with_sched["likelyActive"] == "yes"
    assert with_sched["closestDistanceM"] == pytest.approx(60, abs=1)
    assert without["likelyActive"] == "unknown" and without["scheduleKey"] is None
    for s in schools.values():
        assert s["confidence"] == "low" and s["label"] == "possible school zone" and s["source"] == "osm"
    # Outside the window: a schedule exists but the zone was likely not active.
    _, quiet = match_schools([fx(-400, -200, 90, 20, T_QUIET)], osm, proj, 300, SCHEDULES)
    assert quiet["way/200"]["likelyActive"] == "no"
    # No schedule file at all → unknown.
    _, none = match_schools([fx(-400, -200, 90, 20, T_ACTIVE)], osm, proj, 300, {})
    assert none["way/200"]["likelyActive"] == "unknown"


# --- Sun -------------------------------------------------------------------------

def _minute(dt):
    return dt.strftime("%Y-%m-%dT%H:%MZ")


def test_headlights_required_at_dusk():
    obs = Observer(latitude=LAT0, longitude=LON0)
    ss = sunset(obs, datetime(2026, 12, 1).date(), tzinfo=timezone.utc)
    keys = {k: _minute(ss + timedelta(minutes=m)) for k, m in [("noon", -300), ("dusk10", 10), ("dusk45", 45)]}
    sun = sun_for_trip(sorted(set(keys.values())), LAT0, LON0, CFG)
    assert sun[keys["noon"]]["headlightsRequired"] is False
    assert sun[keys["dusk10"]]["headlightsRequired"] is False      # within the Texas half hour after sunset
    assert sun[keys["dusk45"]]["headlightsRequired"] is True
    pre_dawn = _minute(datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc))   # 06:00 CST, sunrise ~07:15
    assert sun_for_trip([pre_dawn], LAT0, LON0, CFG)[pre_dawn]["headlightsRequired"] is True


def test_glare_low_sun_ahead():
    obs = Observer(latitude=LAT0, longitude=LON0)
    t = datetime(2026, 12, 1, 21, 0, tzinfo=timezone.utc)
    while elevation(obs, t) > 8:                                     # step to a low afternoon sun
        t += timedelta(minutes=1)
    key = _minute(t)
    rec = sun_for_trip([key], LAT0, LON0, CFG)[key]
    az = rec["azimuthDeg"]
    assert 0 < rec["elevationDeg"] <= 15 and 180 < az < 270            # low, in the south-west
    assert glare_risk(rec, az + 20, True, CFG) is True
    assert glare_risk(rec, az + 90, True, CFG) is False
    assert glare_risk(rec, az, False, CFG) is None                     # course unreliable
    high = sun_for_trip(["2026-12-01T18:00Z"], LAT0, LON0, CFG)["2026-12-01T18:00Z"]
    assert glare_risk(high, high["azimuthDeg"], True, CFG) is False    # sun too high


# --- Weather ---------------------------------------------------------------------

def test_weather_forecast_vs_archive_and_nulls(tmp_path, fake_fetch):
    recent = weather_for_trip(["2026-12-01T17:00Z"], LAT0, LON0, cache=tmp_path, offline=False, cfg=CFG,
                              now=datetime(2026, 12, 2, tzinfo=timezone.utc))
    h = recent["hours"]["2026-12-01T17:00Z"]
    assert h["endpoint"] == "forecast" and h["visibilityM"] == 24140.0 and h["nullReasons"] == {}
    old = weather_for_trip(["2026-11-01T21:00Z"], LAT0, LON0, cache=tmp_path, offline=False, cfg=CFG,
                           now=datetime(2026, 12, 2, tzinfo=timezone.utc))
    o = old["hours"]["2026-11-01T21:00Z"]
    assert o["endpoint"] == "archive"
    assert o["visibilityM"] is None and o["nullReasons"]["visibilityM"] == "not offered by the archive endpoint"
    assert o["weatherCode"] == 63 and o["weatherDescription"] == "moderate rain" and o["precipitationMm"] == 1.2
    assert "visibility" not in fake_fetch[-1]                           # never asked the archive for it
    n = len(fake_fetch)
    again = weather_for_trip(["2026-11-01T21:00Z"], LAT0, LON0, cache=tmp_path, offline=True, cfg=CFG)
    assert again["hours"] == old["hours"] and len(fake_fetch) == n      # served from the cache


# --- End to end ----------------------------------------------------------------

START = int(datetime(2026, 12, 1, 17, 0, tzinfo=timezone.utc).timestamp() * 1000)


def frontage_trip(make_trip):
    """67 s westbound on the frontage road (15 m/s), then 10 s stopped."""
    rows = []
    for i in range(77):
        x = 500 - 15 * min(i, 66)
        lat, lon = ll(x, 20)
        moving = i < 67
        rows.append({"tripId": "T-ENRICH", "timestampMs": START + i * 1000, "latitude": lat, "longitude": lon,
                     "speedMps": 15.0 if moving else 0.0, "courseDeg": 270.0 if moving else None,
                     "horizontalAccuracyM": 4.0 + (i % 2) * 0.1})   # a live (not repeated) fix
    meta = {"trip_id": "T-ENRICH", "trip_start_ms": START, "trip_end_ms": START + 77_000, "heat_events": [],
            "calibration": {"ran": False}}
    return make_trip("enrich_trip", gps=rows, motion=None, driver=None, road=None, phone_health=None,
                     meta=meta, safety_score=None)


def test_end_to_end_outputs_and_byte_identical_rerun(make_trip, tmp_path, fake_fetch):
    from trip_analysis import analyze
    folder = frontage_trip(make_trip)
    cache = tmp_path / "cache"
    out1, out2 = tmp_path / "o1", tmp_path / "o2"
    rep, _ = analyze(folder, out1, enrich=True, cache_dir=cache)
    calls_after_first = len(fake_fetch)
    rep2, _ = analyze(folder, out2, enrich=True, offline=True, cache_dir=cache)
    assert len(fake_fetch) == calls_after_first                   # second run: cache only
    for name in ["enriched.jsonl", "segments.json", "weather.json", "sun.json", "schools.json",
                 "data_quality.json", "aligned_1hz.csv"]:
        a, b = (out1 / name).read_bytes(), (out2 / name).read_bytes()
        if name == "data_quality.json":                           # differs only in the output path
            a, b = a.replace(str(out1).encode(), b""), b.replace(str(out2).encode(), b"")
        assert a == b, name

    rows = [json.loads(l) for l in (out1 / "enriched.jsonl").read_text().splitlines()]
    assert list(rows[0].keys()) == ["t_ms", "t_s", "lat", "lon", "stale", "speedMph", "speedValid", "speedSource",
                                    "speedFromPositionMph", "courseDeg", "accuracyM", "osmWayId",
                                    "snapConfidence", "travelAgainstOneway", "distanceToSignalM", "distanceToStopSignM",
                                    "nearSchool", "weatherHour", "sunMinute", "glareRisk", "speedToLimitRatio"]
    moving = rows[:67]
    assert {r["osmWayId"] for r in moving} == {101}
    assert all(r["travelAgainstOneway"] is False for r in moving if r["snapConfidence"] >= 0.8)
    assert moving[10]["speedToLimitRatio"] == pytest.approx(33.55 / 44.7, abs=0.01)
    assert rows[-1]["speedToLimitRatio"] == 0.0 and rows[-1]["glareRisk"] is None    # stopped: no course
    assert rows[0]["speedValid"] is True and rows[0]["speedSource"] == "gps_doppler"
    assert rows[0]["weatherHour"] == "2026-12-01T17:00Z" and rows[0]["sunMinute"] == "2026-12-01T17:00Z"

    segs = json.loads((out1 / "segments.json").read_text())
    assert list(segs) == ["101"]
    sl = rep["speed_limit"]
    assert sl["status"] == "enriched" and sl["segment_count"] == 1
    shares = sl["share_seconds_by_limit_source"]
    assert shares["osm"] == 1.0 and sum(shares.values()) == pytest.approx(1.0)
    assert set(shares) == {"user_confirmed", "osm", "inferred_from_neighbor", "inferred_from_road_class",
                           "no_limit", "unmatched"}
    assert sl["failed_lookups"] == [] and sl["mean_snap_confidence"] > 0.8
    dq_text = (out1 / "data_quality.json").read_text()
    dq = json.loads(dq_text)
    assert dq["speed_limit"] == sl
    assert dq["weather"]["endpoint"] == "forecast" and dq["weather"]["status"] == "ok"
    # No coordinates in data_quality.json: the bounding box lives in debug/.
    assert "bbox" not in dq_text and "30.26" not in dq_text and "-97.7" not in dq_text
    assert json.loads((out1 / "debug" / "overpass.json").read_text())["bbox_south_west_north_east"]
    # Distances to signals / stops only come from confident matches.
    assert all(r["distanceToSignalM"] is None and r["distanceToStopSignM"] is None
               for r in rows if (r["snapConfidence"] or 0) < 0.8)


def test_without_enrich_has_placeholder(make_trip, run):
    report, _, _ = run(make_trip())
    assert report["speed_limit"]["status"] == "not_enriched"


# --- Speed-limit continuity, overrides, stop direction, not_oneway ------------------

def test_untagged_way_between_same_name_neighbors_inherits_their_limit():
    net, _, _ = network()
    seg = build_segments({111}, net, CFG["inferred_speed_limits_mph"])["111"]
    assert seg["maxspeedRaw"] is None
    assert (seg["speedLimitMph"], seg["limitSource"], seg["limitConfidence"]) == (45.0, "inferred_from_neighbor", "medium")
    assert seg["limitSourceWayIds"] == [110, 112]


def test_neighbors_that_disagree_fall_back_to_class_default():
    net, _, _ = network()
    seg = build_segments({121}, net, CFG["inferred_speed_limits_mph"])["121"]
    assert (seg["speedLimitMph"], seg["limitSource"], seg["limitConfidence"]) == (40.0, "inferred_from_road_class", "low")
    assert seg["neighborValuesMph"] == [35.0, 45.0] and seg["limitSourceWayIds"] is None


def test_override_beats_osm_tag():
    net, _, _ = network()
    ov = {"100": {"limit_mph": 65, "note": "65 sign at mile 3", "seen_date": "2026-12-01"}}
    seg = build_segments({100}, net, CFG["inferred_speed_limits_mph"], ov)["100"]
    assert seg["maxspeedRaw"] == "70 mph"
    assert (seg["speedLimitMph"], seg["limitSource"], seg["limitConfidence"]) == (65.0, "user_confirmed", "high")
    assert seg["overrideNote"] == "65 sign at mile 3" and seg["overrideSeenDate"] == "2026-12-01"


def _cedar_stop(y_from, course):
    net, _, _ = network()
    seg = build_segments({130}, net, CFG["inferred_speed_limits_mph"])["130"]
    m = snap_fixes([fx(700, y_from, course, 15)], net, MM)[0]
    return seg, stop_ahead(m["_along"], m["_forward"], seg["stopNodes"], seg["lengthM"], 30)


def test_stop_node_at_near_end_is_not_counted_when_entering():
    seg, (d, nid) = _cedar_stop(-398, 0)           # entered from the south end, heading north
    near_node = next(n for n in seg["stopNodes"] if n["distanceAlongWayM"] == 10.0)
    far_node = next(n for n in seg["stopNodes"] if n["distanceAlongWayM"] == 390.0)
    assert near_node["directionKnown"] is False
    assert nid != near_node["nodeId"]                # 8 m ahead, but it is for traffic leaving southbound
    assert nid == far_node["nodeId"] and d == pytest.approx(388, abs=1)


def test_stop_node_at_far_end_is_counted_when_approaching():
    seg, (d, nid) = _cedar_stop(-60, 0)
    far_node = next(n for n in seg["stopNodes"] if n["distanceAlongWayM"] == 390.0)
    assert nid == far_node["nodeId"] and d == pytest.approx(50, abs=1)


def test_stop_direction_tag_is_used():
    seg, (d, nid) = _cedar_stop(-5, 180)             # southbound, entered from the north end
    tagged = next(n for n in seg["stopNodes"] if n["direction"] == "backward")
    assert tagged["directionKnown"] is True
    assert nid == tagged["nodeId"] and d == pytest.approx(195, abs=1)
    seg, (d, nid) = _cedar_stop(-300, 0)             # northbound: the backward-only sign is skipped
    assert nid != tagged["nodeId"]


def test_two_way_road_is_not_oneway():
    net, _, _ = network()
    m = snap_fixes([fx(700, y, 0, 20) for y in range(-350, -100, 20)], net, MM)
    assert all(r["travelAgainstOneway"] == "not_oneway" for r in m if r["snapConfidence"] >= 0.8)
    assert any(r["snapConfidence"] >= 0.8 for r in m)
    far = snap_fixes([fx(720, -200, 0, 20)], net, MM)[0]     # 20 m off: low confidence → null
    assert far["snapConfidence"] < 0.8 and far["travelAgainstOneway"] is None


def test_position_delta_speed_never_used_for_speed_to_limit(make_trip, tmp_path, fake_fetch):
    from trip_analysis import analyze
    folder = frontage_trip(make_trip)
    lines = (folder / "gps.jsonl").read_text().splitlines()
    rows = [json.loads(l) for l in lines]
    for r in rows[20:30]:
        r["speedMps"] = None                          # GPS speed missing, positions fine
    (folder / "gps.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    out = tmp_path / "o"
    analyze(folder, out, enrich=True, cache_dir=tmp_path / "cache")
    er = [json.loads(l) for l in (out / "enriched.jsonl").read_text().splitlines()]
    assert len(er) == len(rows)                       # nothing dropped
    for r in er[20:30]:
        assert r["speedValid"] is False and r["speedMph"] is None
        assert r["speedSource"] == "position_delta" and r["speedFromPositionMph"] == pytest.approx(33.55, abs=0.5)
        assert r["speedToLimitRatio"] is None         # position speed is never compared with the limit


def test_single_sided_neighbor_limit_is_low_confidence():
    net, _, _ = network()
    seg = build_segments({141}, net, CFG["inferred_speed_limits_mph"])["141"]
    assert (seg["speedLimitMph"], seg["limitSource"], seg["limitConfidence"]) == (45.0, "inferred_from_neighbor", "low")
    assert seg["limitSourceWayIds"] == [140] and seg["neighborSides"] == ["way_start"]
    assert seg["neighborNearestM"] == 0.0
    # Further along the same road: still one side, now 200 m away.
    far = build_segments({142}, net, CFG["inferred_speed_limits_mph"])["142"]
    assert far["limitConfidence"] == "low" and far["neighborNearestM"] == pytest.approx(200, abs=1)


def test_neighbor_sides_follow_the_direction_of_travel():
    net, _, _ = network()
    east = build_segments({111}, net, CFG["inferred_speed_limits_mph"], travel_forward={111: True})["111"]
    assert east["neighborSides"] == ["after", "before"] and east["limitConfidence"] == "medium"
    west = build_segments({141}, net, CFG["inferred_speed_limits_mph"], travel_forward={141: False})["141"]
    assert west["neighborSides"] == ["after"]        # driving west, way 140 (west of it) is ahead
    sides = {n["wayId"]: n["side"] for n in east["neighborWays"]}
    assert sides == {110: "before", 112: "after"}
