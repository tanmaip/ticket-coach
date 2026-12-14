# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""Tests for the tripcoach pipeline: every stage-3 rule on small synthetic trips,
the stage-2 additions (road type, jurisdictions, school zones, motion), the
status / staleness rules and the command line. No network."""
from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest

from conftest import ROOT
from tripcoach.detect import habits, rules
from tripcoach.detect.core import Event, TripData, enforcement_windows, load_yaml, merge_runs, runs
from tripcoach.detect.run import detect, events_document, report_input

TH = load_yaml(ROOT / "config" / "thresholds.yaml")
CAL = load_yaml(ROOT / "config" / "enforcement_calendar.yaml")
OFF = load_yaml(ROOT / "config" / "offenses.yaml")
T0 = int(datetime(2026, 12, 1, 18, 0, tzinfo=timezone.utc).timestamp() * 1000)   # Tue 12:00 CST


# --- Synthetic 02_enriched -----------------------------------------------------------

def seg(way=1, limit=40.0, source="osm", conf="high", name="Main Street", rtype="secondary arterial", **kw):
    return {"osmWayId": way, "roadName": name, "roadClass": "secondary", "roadType": rtype, "speedLimitMph": limit,
            "limitSource": source, "limitConfidence": conf, "oneway": False, "lanes": 2, "stopNodes": [],
            "signalNodes": [], "turnRestrictions": [], "lengthM": 1000.0, **kw}


def pt(t_s, speed, way=1, snap=0.95, lat=30.2672, lon=-97.7431, **kw):
    p = {"t_ms": T0 + int(t_s * 1000), "t_s": t_s, "lat": lat, "lon": lon + t_s * 1e-4, "stale": False,
         "speedMph": speed, "speedValid": speed is not None, "speedSource": "gps_doppler" if speed is not None else None,
         "speedFromPositionMph": None, "courseDeg": 90.0, "accuracyM": 4.0, "osmWayId": way, "snapConfidence": snap,
         "travelAgainstOneway": False, "distanceToSignalM": None, "distanceToStopSignM": None, "nearSchool": None,
         "glareRisk": False, "glareLikely": False, "roadType": "secondary arterial", "city": "Sampleton", "county": "Example",
         "jurisdiction": "Sampleton|Example", "schoolZone": None, "schoolZoneStatus": None, "schoolZoneLimitMph": None,
         "schoolZoneActive": None, "stopSignNodeId": None, "signalNodeId": None}
    p.update(kw)
    return p


def ctx(**kw):
    c = {"timezone": "America/Chicago", "tripId": "T",
         "calibration": {"ran": True, **{k: {"status": "calibrated", "detail": "ok"}
                                         for k in ("face", "hands", "seat_belt", "phone_in_hand")}},
         "channels": [{"channel": n, "usable": True, "reason": "ok"} for n in
                      ("gps", "motion", "face", "phone_in_hand", "seat_belt", "hands_on_wheel", "road_camera")],
         "schoolZones": {}, "jurisdictions": {"Sampleton|Example": {"likelyAgency": ["Sampleton Police Department"],
                                                               "likelyCourt": ["Sampleton Municipal Court"]}},
         "weather": {"hours": {}}, "sun": {}, "window": {"durationS": 600}}
    c.update(kw)
    return c


def trip(points, segments=None, sensors=None, motion=None, **ckw):
    segs = {str(s["osmWayId"]): s for s in (segments or [seg()])}
    return TripData(points=points, segments=segs, context=ctx(**ckw), quality={"gps": {"distance_m": 1000}},
                    sensors={s["t_ms"]: s for s in (sensors or [])}, motion=motion or [])


def drive(seconds, speed, start=0, **kw):
    return [pt(start + i, speed if not callable(speed) else speed(i), **kw) for i in range(seconds)]


def sens(t_s, driver=None, road=None):
    return {"t_ms": T0 + int(t_s * 1000), "t_s": t_s, "driver": driver, "roadCam": road}


def types(evs):
    return [e.type for e in evs]


# --- Runs and merging -------------------------------------------------------------

def test_runs_and_merge():
    rs = runs([(t * 1000, t in (1, 2, 3, 8, 9), t) for t in range(12)], 1000, 1000)
    assert [(r.start_ms, r.end_ms) for r in rs] == [(1000, 4000), (8000, 10000)]
    merged = merge_runs(rs, 10_000)
    assert len(merged) == 1 and merged[0].items == [1, 2, 3, 8, 9]


# --- Speeding ----------------------------------------------------------------------

def test_speeding_duration_sets_confidence_and_weight_bands():
    for dur, conf, weight in [(8, "low", "low"), (20, "medium", "medium"), (65, "high", "high")]:
        pts = drive(10, 38) + drive(dur, 52, start=10) + drive(5, 38, start=10 + dur)
        evs = rules.speeding(trip(pts), TH, OFF, [])
        assert len(evs) == 1, dur
        e = evs[0]
        assert (e.confidence, e.weight) == (conf, weight), dur
        assert e.could_be_cited["band"] == "11–15 mph over" and e.metrics["peakMph"] == 52


def test_speeding_needs_five_seconds_and_more_than_ten_over():
    log = []
    assert rules.speeding(trip(drive(10, 38) + drive(4, 52, start=10) + drive(5, 38, start=14)), TH, OFF, log) == []
    assert log[0]["outcome"] == "below minimum duration"
    assert rules.speeding(trip(drive(30, 44)), TH, OFF, []) == []          # 4 over is not enough
    assert rules.speeding(trip(drive(30, 50)), TH, OFF, []) == []          # exactly 10 over is not more than 10
    assert len(rules.speeding(trip(drive(30, 51)), TH, OFF, [])) == 1      # 11 over is


def test_speeding_band_and_acceleration_sentence():
    pts = drive(5, 38) + [pt(5 + i, 40 + i * 2) for i in range(10)] + drive(10, 58, start=15)
    e = rules.speeding(trip(pts), TH, OFF, [])[0]
    assert e.could_be_cited["band"] == "16–20 mph over"
    assert e.metrics["acceleration"].startswith("Crossed 40 and kept accelerating")
    assert "peaking at 58.0 mph" in e.metrics["acceleration"] and e.metrics["accelToPeakG"] > 0


def test_speeding_confidence_from_limit_source():
    def conf(**s):
        pts = drive(70, 52)
        return rules.speeding(trip(pts, [seg(**s)]), TH, OFF, [])[0].confidence
    assert conf(source="user_confirmed") == "high"
    assert conf(source="osm") == "high"
    assert conf(source="inferred_from_neighbor", conf="medium") == "medium"
    assert conf(source="inferred_from_neighbor", conf="low") == "low"
    assert conf(source="inferred_from_road_class", conf="low") == "low"
    weak = rules.speeding(trip(drive(70, 52, snap=0.7)), TH, OFF, [])[0]
    assert weak.confidence == "low" and "weak road match" in weak.confidence_reason


def test_speeding_ignores_position_speed_and_merges_close_stretches():
    pts = [pt(i, None, speedFromPositionMph=60) for i in range(20)]
    assert rules.speeding(trip(pts), TH, OFF, []) == []
    pts = drive(6, 52) + drive(5, 38, start=6) + drive(6, 52, start=11)          # 5 s apart → one event
    evs = rules.speeding(trip(pts), TH, OFF, [])
    assert len(evs) == 1 and evs[0].duration_s >= 17


# --- School zones ------------------------------------------------------------------

def zone_ctx(status):
    return {"way/9": {"schoolId": "way/9", "schoolName": "Oak School", "status": status, "limitMph": 20.0, "radiusM": 300}}


@pytest.mark.parametrize("status,conf", [("mapped", "medium"), ("confirmed", "high")])
def test_school_zone_speeding_confidence_by_status(status, conf):
    pts = drive(8, 30, schoolZone="way/9", schoolZoneStatus=status, schoolZoneLimitMph=20.0, schoolZoneActive=True)
    e = rules.school_zone_speeding(trip(pts, schoolZones=zone_ctx(status)), TH, OFF, [])[0]
    assert e.confidence == conf and e.weight == "high" and not e.review_only   # medium base, +1 for 10 over
    assert e.could_be_cited["offense"] == "Speeding in a school zone"


def test_candidate_school_zone_never_creates_a_violation():
    pts = drive(8, 30, schoolZone="way/9", schoolZoneStatus="candidate", schoolZoneLimitMph=20.0, schoolZoneActive=True)
    td = trip(pts, schoolZones=zone_ctx("candidate"))
    ob = rules.school_zone_speeding(td, TH, OFF, [])[0]
    assert ob.review_only and ob.review_key == "school_zone|way/9" and ob.could_be_cited is None
    assert ob.if_confirmed["couldBeCited"]["offense"] == "Speeding in a school zone"
    result = detect(td, TH, CAL, OFF)
    assert not [e for e in result["events"] if e.type == "school_zone_speeding"]
    assert [o.type for o in result["observations"]] == ["school_zone_speeding"]
    assert "limit not confirmed" in result["observations"][0].title


def test_school_zone_inactive_or_slow_is_not_speeding_and_slowing_is_a_good_habit():
    off = drive(8, 30, schoolZone="way/9", schoolZoneLimitMph=20.0, schoolZoneActive=False)
    assert rules.school_zone_speeding(trip(off, schoolZones=zone_ctx("candidate")), TH, OFF, []) == []
    slow = drive(8, 19, schoolZone="way/9", schoolZoneLimitMph=20.0, schoolZoneActive=True)
    td = trip(slow, schoolZones=zone_ctx("mapped"))
    assert rules.school_zone_speeding(td, TH, OFF, []) == []
    g = habits.school_zone_slowed(td, TH)
    assert len(g) == 1 and g[0].confidence == "high" and g[0].kind == "good_habit"
    assert habits.school_zone_slowed(trip(slow, schoolZones=zone_ctx("candidate")), TH)[0].confidence == "medium"


# --- Stop signs ----------------------------------------------------------------------

def stop_trip(speeds, motion=None):
    node = {"nodeId": 77, "lat": 30.2672, "lon": -97.7431 + 10 * 1e-4, "distanceAlongWayM": 500.0, "direction": None,
            "directionKnown": False}
    pts = []
    for i, v in enumerate(speeds):
        pts.append(pt(i, v, stopSignNodeId=77 if i < 10 else None,
                      distanceToStopSignM=max(0, 25 - i * 2.5) if i < 10 else None))
    return trip(pts, [seg(stopNodes=[node])], motion=motion)


@pytest.mark.parametrize("vmin,outcome", [(0.5, "full_stop"), (4.0, "rolling_stop"), (12.0, "ran_stop_sign")])
def test_stop_sign_outcomes(vmin, outcome):
    speeds = [20, 15, 10, vmin, vmin + 1, 10, 15, 20, 20, 20, 20, 20]
    evs, checks = rules.stop_signs(stop_trip(speeds), TH, OFF, [])
    assert checks[0]["outcome"] == outcome
    if outcome == "full_stop":
        assert evs == []
    else:
        assert evs[0].type == outcome and evs[0].confidence == "medium" and evs[0].could_be_cited


def test_stop_sign_stillness_counts_as_full_stop_and_full_stops_habit():
    motion = [{"t_ms": T0 + 3000 + k * 100, "still": True} for k in range(7)]
    td = stop_trip([20, 15, 10, 3, 3, 10, 15, 20, 20, 20, 20, 20], motion=motion)
    evs, checks = rules.stop_signs(td, TH, OFF, [])
    assert evs == [] and checks[0]["outcome"] == "full_stop" and checks[0]["stillS"] >= 0.5
    assert habits.full_stops(td, checks)[0].type == "full_stops"


# --- Red lights ----------------------------------------------------------------------

def signal_trip(states, speeds, courses=None):
    pts = []
    for i, v in enumerate(speeds):
        pts.append(pt(i, v, signalNodeId=55 if i <= 5 else None, distanceToSignalM=max(1, 30 - i * 6) if i <= 5 else None,
                      courseDeg=(courses or [90] * len(speeds))[i]))
    sensors = [sens(i, road={"roadStatus": "ok", "trafficLightState": s}) for i, s in enumerate(states)]
    return trip(pts, sensors=sensors)


def test_red_light_and_right_on_red():
    td = signal_trip(["none", "none", "red", "red", "red", "red", "none", "none", "none", "none"], [25] * 10)
    evs, seen = rules.red_lights(td, TH, OFF, [])
    assert seen and evs[0].type == "red_light" and evs[0].confidence == "medium"
    right = signal_trip(["red"] * 10, [15] * 10, courses=[90] * 6 + [180] * 4)
    evs, _ = rules.red_lights(right, TH, OFF, [])
    assert evs[0].type == "right_on_red_without_stop"
    stopped = signal_trip(["red"] * 10, [15, 10, 5, 0.5, 0.5, 3, 8, 10, 12, 12], courses=[90] * 6 + [180] * 4)
    assert rules.red_lights(stopped, TH, OFF, [])[0] == []


def test_red_light_not_checked_without_light_state():
    td = signal_trip(["none"] * 10, [25] * 10)
    result = detect(td, TH, CAL, OFF)
    assert any(n["check"] == "red_lights" and "no light state" in n["reason"] for n in result["notChecked"])


# --- Following, phone, seat belt ---------------------------------------------------------

def test_following_too_closely():
    road = lambda h: {"roadStatus": "ok", "leadVehicleFlag": 1, "leadVehicleHeadwayS": h, "leadVehicleDistanceM": 9.0}
    pts = drive(12, 40)
    td = trip(pts, sensors=[sens(i, road=road(0.6)) for i in range(5)])
    e = rules.following(td, TH, OFF, [])[0]
    assert e.type == "following_too_closely" and e.confidence == "medium" and e.metrics["minHeadwayS"] == 0.6
    assert rules.following(trip(pts, sensors=[sens(i, road=road(0.6)) for i in range(2)]), TH, OFF, []) == []
    slow = trip(drive(12, 20), sensors=[sens(i, road=road(0.6)) for i in range(8)])
    assert rules.following(slow, TH, OFF, []) == []


def test_phone_unverified_is_capped_until_confirmed_and_school_zone_ban_kept_for_review():
    pts = drive(10, 30)
    phone = [sens(i, driver={"phoneInHandFlag": 1}) for i in range(5)]
    e = rules.phone(trip(pts, sensors=phone), TH, OFF, [])[0]
    assert (e.kind, e.confidence, e.could_be_cited, e.weight) == ("risk_factor", "low", None, "low")
    assert e.review_key == "phone_use" and e.needs_review and e.title.startswith("Phone in hand")
    zone = drive(10, 18, schoolZone="way/9", schoolZoneActive=True)
    z = rules.phone(trip(zone, sensors=phone), TH, OFF, [])[0]
    assert z.kind == "risk_factor" and z.weight == "low" and z.could_be_cited is None     # capped: worth a look
    assert z.if_confirmed["kind"] == "violation" and z.if_confirmed["weight"] == "high"
    assert "school crossing zone" in z.if_confirmed["couldBeCited"]["offense"]
    th_ok = {**TH, "detectors": {"phone_in_hand": {"verified": True}}}
    v = rules.phone(trip(zone, sensors=phone), th_ok, OFF, [])[0]
    assert v.kind == "violation" and v.confidence == "medium" and not v.needs_review
    short = [sens(i, driver={"phoneInHandFlag": 1}) for i in range(3)]
    assert rules.phone(trip(pts, sensors=short), TH, OFF, []) == []


def test_phone_and_seat_belt_not_checked_when_calibration_failed():
    cal = ctx()["calibration"]
    cal["seat_belt"] = {"status": "low_light", "detail": "too dark"}
    cal["phone_in_hand"] = {"status": "not_calibrated", "detail": "detector error"}
    result = detect(trip(drive(20, 30), calibration=cal), TH, CAL, OFF)
    nc = {n["check"]: n["reason"] for n in result["notChecked"]}
    assert nc["seat_belt"] == "calibration failed, low light"
    assert "phone detector" in nc["phone_use"]


def test_seat_belt_only_when_calibrated():
    belt = [sens(i, driver={"seatBeltFlag": 0}) for i in range(15)]
    e = rules.seat_belt(trip(drive(20, 30), sensors=belt), TH, OFF, [])[0]
    assert e.type == "no_seat_belt" and e.could_be_cited


# --- Map-based -----------------------------------------------------------------------

def test_wrong_way():
    pts = drive(3, 25) + [pt(3 + i, 25, travelAgainstOneway=True) for i in range(4)]
    e = rules.wrong_way(trip(pts), TH, OFF, [])[0]
    assert e.type == "wrong_way" and e.weight == "high"


def test_prohibited_turns():
    a = seg(1, name="Oak", turnRestrictions=[{"relationId": 5, "restriction": "no_left_turn", "role": "from"}])
    b = seg(2, name="Pine", turnRestrictions=[{"relationId": 5, "restriction": "no_left_turn", "role": "to"}])
    c = seg(3, name="Elm")
    pts = drive(3, 20, way=1) + drive(3, 20, start=3, way=2)
    assert rules.prohibited_turns(trip(pts, [a, b, c]), TH, OFF, [])[0].metrics["restriction"] == "no_left_turn"
    only = seg(1, turnRestrictions=[{"relationId": 6, "restriction": "only_right_turn", "role": "from"}])
    pts = drive(3, 20, way=1) + drive(3, 20, start=3, way=3)
    assert rules.prohibited_turns(trip(pts, [only, b, c]), TH, OFF, [])[0].metrics["restriction"] == "only_right_turn"
    pts = drive(3, 20, way=1) + drive(3, 20, start=3, way=3)
    assert rules.prohibited_turns(trip(pts, [a, b, c]), TH, OFF, []) == []


# --- Harsh events and linking ------------------------------------------------------------

def motion_burst(t_s, longG=None, latG=None, gps=None, n=5, speed=30):
    return [{"t_ms": T0 + int(t_s * 1000) + k * 100, "longG": longG, "latG": latG, "gpsAccelG": gps,
             "speedMph": speed, "still": False} for k in range(n)]


def test_harsh_needs_sustained_g_and_gps_agreement():
    td = trip(drive(30, 30), motion=motion_burst(5, longG=0.4, gps=0.3))
    e = rules.harsh(td, TH, [])
    assert types(e) == ["harsh_acceleration"] and e[0].weight == "low" and "Smooth-driving tip" in e[0].description
    assert rules.harsh(trip(drive(30, 30), motion=motion_burst(5, longG=0.4, gps=0.05)), TH, []) == []   # wobble
    assert rules.harsh(trip(drive(30, 30), motion=motion_burst(5, longG=0.4, gps=0.3, n=2)), TH, []) == []  # 0.2 s
    assert types(rules.harsh(trip(drive(30, 30), motion=motion_burst(5, latG=0.35)), TH, [])) == ["harsh_cornering"]


def test_harsh_links_raise_incident_weight_and_cut_in_sets_none():
    pts = drive(8, 38) + drive(20, 52, start=8)
    td = trip(pts, motion=motion_burst(5, longG=0.4, gps=0.3))
    result = detect(td, TH, CAL, OFF)
    sp = next(e for e in result["events"] if e.type == "speeding")
    assert sp.weight == "high" and any("carried you over the limit" in r for r in sp.weight_reasons)
    assert sp.confidence == "medium"                                   # weight never changes confidence
    cut = [sens(4, road={"roadStatus": "ok", "cutInFlag": 1})]
    td = trip(drive(20, 30), sensors=cut, motion=motion_burst(5, longG=-0.45, gps=-0.3))
    br = next(e for e in detect(td, TH, CAL, OFF)["events"] if e.type == "harsh_braking")
    assert br.weight == "none" and any("cut in" in r for r in br.weight_reasons)


def test_harsh_during_phone_use_raises_phone_weight():
    phone = [sens(i, driver={"phoneInHandFlag": 1}) for i in range(2, 8)]
    td = trip(drive(20, 30), sensors=phone, motion=motion_burst(4, latG=0.4))
    ph = next(e for e in detect(td, TH, CAL, OFF)["events"] if e.type == "phone_use")
    assert any("during phone use" in r for r in ph.weight_reasons)
    assert ph.weight == "low" and ph.if_confirmed["weight"] == "medium"      # unverified: capped until confirmed


# --- Drowsiness ----------------------------------------------------------------------

def test_drowsiness_eyes_closed_and_yawning():
    eyes = [sens(5 + i, driver={"eyesClosedFlag": 1}) for i in range(3)]
    e = rules.drowsiness(trip(drive(20, 40), sensors=eyes), TH, [])
    assert types(e) == ["eyes_closed"] and e[0].weight == "high"
    one = [sens(5, driver={"eyesClosedFlag": 1})]
    assert rules.drowsiness(trip(drive(20, 40), sensors=one), TH, []) == []
    parked = [sens(5 + i, driver={"eyesClosedFlag": 1}) for i in range(3)]
    assert rules.drowsiness(trip(drive(20, 0), sensors=parked), TH, []) == []           # not moving
    yawns = [sens(t, driver={"yawnFlag": 1, "faceDetectedFlag": 1}) for t in (10, 100, 200)]
    y = rules.drowsiness(trip(drive(300, 40), sensors=yawns), TH, [])
    assert types(y) == ["frequent_yawning"] and y[0].confidence == "low"
    assert not any("impair" in (x.description + x.title).lower() for x in e + y)


# --- Good habits ---------------------------------------------------------------------

def test_smooth_acceleration_and_held_the_limit():
    # The phone's own accelerometer wobbles (0.4 g); the GPS speed change is gentle: still smooth.
    mo = [{"t_ms": T0 + k * 100, "longG": 0.4 if k % 7 == 0 else 0.12, "latG": 0.0,
           "gpsAccelG": 0.05 + (k % 10) * 0.01, "speedMph": 30, "still": False} for k in range(1200)]
    td = trip(drive(200, 38), motion=mo)
    g = habits.smooth_acceleration(td, TH, [])[0]
    assert g.metrics["p95AccelG"] < 0.25 and g.metrics["briefHarshStarts"] == 0
    brief = Event("harsh_acceleration", "risk_factor", T0, T0 + 400, "", "", {"secondsOverThreshold": 0.4}, {}, "medium", "")
    long_ = Event("harsh_acceleration", "risk_factor", T0, T0 + 2000, "", "", {"secondsOverThreshold": 1.5}, {}, "medium", "")
    assert habits.smooth_acceleration(td, TH, [brief])[0].metrics["briefHarshStarts"] == 1
    assert habits.smooth_acceleration(td, TH, [long_]) == []
    assert habits.smooth_acceleration(td, TH, [brief, brief]) == []        # 2 in 2 minutes: too many
    h = habits.held_the_limit(td, TH, [])[0]
    assert h.metrics["shareAtOrUnder"] == 1.0 and h.confidence == "high"
    near = trip(drive(150, 38) + drive(50, 42, start=150))                 # 2 over: within the tolerance
    assert habits.held_the_limit(near, TH, [])[0].metrics["shareAtOrUnder"] == 1.0
    over = trip(drive(150, 38) + drive(50, 46, start=150))
    assert habits.held_the_limit(over, TH, []) == []
    low_conf = trip(drive(200, 38), [seg(source="inferred_from_road_class", conf="low")])
    assert habits.held_the_limit(low_conf, TH, []) == []            # high-confidence roads only


# --- Night and enforcement windows -------------------------------------------------------

def test_enforcement_windows_raise_weight_not_confidence():
    late = int(datetime(2026, 12, 6, 7, 30, tzinfo=timezone.utc).timestamp() * 1000)   # Sun 01:30 CST
    assert set(enforcement_windows(late, CAL)) == {"late_night", "weekend_night"}
    xmas = int(datetime(2026, 12, 24, 18, 0, tzinfo=timezone.utc).timestamp() * 1000)
    assert enforcement_windows(xmas, CAL) == ["holiday:Christmas and New Year"]
    pts = [dict(p, t_ms=p["t_ms"] - T0 + late) for p in drive(8, 38) + drive(20, 52, start=8)]
    sp = next(e for e in detect(trip(pts), TH, CAL, OFF)["events"] if e.type == "speeding")
    assert "late_night" in sp.context and sp.weight == "high" and sp.confidence == "medium"


# --- Outputs -------------------------------------------------------------------------

def test_events_document_and_report_input_have_no_coordinates():
    pts = drive(8, 38) + drive(20, 52, start=8)
    td = trip(pts)
    doc = events_document(td, detect(td, TH, CAL, OFF), "T")
    e = next(e for e in doc["events"] if e["type"] == "speeding")
    for k in ("type", "kind", "start", "end", "roadName", "roadType", "city", "county", "likelyAgency",
              "likelyCourt", "metrics", "threshold", "confidence", "confidenceReason", "context", "weight",
              "weightReasons", "couldBeCited", "location"):
        assert k in e
    assert e["likelyAgency"] == ["Sampleton Police Department"] and e["category"] == "possible_ticket"
    text = json.dumps(report_input(td, doc))
    for k in ('"lat"', '"lon"', '"latitude"', '"longitude"', '"location"'):
        assert k not in text


def test_harsh_links_to_tickets_within_the_window():
    # Hard braking 5 s after a rolling stop, and cornering while speeding, both link and raise weight.
    node = {"nodeId": 77, "lat": 30.2672, "lon": -97.7431 + 10 * 1e-4, "distanceAlongWayM": 500.0, "direction": None,
            "directionKnown": False}
    speeds = [20, 15, 10, 4.0, 5.0, 10, 15, 20, 20, 20, 20, 20] + [20] * 10
    pts = [pt(i, v, stopSignNodeId=77 if i < 10 else None, distanceToStopSignM=max(0, 25 - i * 2.5) if i < 10 else None)
           for i, v in enumerate(speeds)]
    td = trip(pts, [seg(stopNodes=[node])], motion=motion_burst(14, longG=-0.45, gps=-0.3))
    res = detect(td, TH, CAL, OFF)["events"]
    stop = next(e for e in res if e.type == "rolling_stop")
    br = next(e for e in res if e.type == "harsh_braking")
    assert br.id in stop.linked and any("late stop" in r for r in stop.weight_reasons) and stop.weight == "medium"
    far = trip(pts, [seg(stopNodes=[node])], motion=motion_burst(26, longG=-0.45, gps=-0.3))   # 13 s after the stop window: no link
    stop2 = next(e for e in detect(far, TH, CAL, OFF)["events"] if e.type == "rolling_stop")
    assert not stop2.linked and stop2.weight == "low"
    sp = drive(8, 38) + drive(20, 52, start=8)
    sp_ev = next(e for e in detect(trip(sp, motion=motion_burst(12, latG=0.4)), TH, CAL, OFF)["events"] if e.type == "speeding")
    assert any("cornering hard while speeding" in r for r in sp_ev.weight_reasons)


# --- Merging, caps, red-light frames, steady following -------------------------------------

def test_same_type_events_under_60s_apart_merge_keeping_worst_values_and_total_duration():
    from tripcoach.detect.core import merge_events
    a = Event("harsh_cornering", "risk_factor", T0, T0 + 1000, "Harsh cornering", "a.", {"peakG": 0.32, "secondsOverThreshold": 0.4},
              {}, "medium", "r", "low", ["base low"])
    b = Event("harsh_cornering", "risk_factor", T0 + 50_000, T0 + 52_000, "Harsh cornering", "b.",
              {"peakG": 0.51, "secondsOverThreshold": 1.2}, {}, "medium", "r", "medium", ["base medium"])
    c = Event("harsh_cornering", "risk_factor", T0 + 200_000, T0 + 201_000, "Harsh cornering", "c.",
              {"peakG": 0.33, "secondsOverThreshold": 0.3}, {}, "medium", "r", "low", ["base low"])
    out = merge_events([c, b, a], 60_000)
    assert len(out) == 2
    m = out[0]
    assert m.metrics["peakG"] == 0.51 and m.metrics["secondsOverThreshold"] == 1.6       # worst value, summed time
    assert m.weight == "medium" and len(m.occurrences) == 2 and "Combined 2 detections" in m.description
    assert (m.start_ms, m.end_ms) == (T0, T0 + 52_000)
    # In the pipeline: two speeding stretches 30 s apart become one event.
    pts = drive(6, 52) + drive(30, 38, start=6) + drive(6, 52, start=36)
    sp = [e for e in detect(trip(pts), TH, CAL, OFF)["events"] if e.type == "speeding"]
    assert len(sp) == 1 and sp[0].metrics["peakMph"] == 52 and len(sp[0].occurrences) == 2


def test_low_confidence_events_are_at_most_medium_weight_and_need_review():
    pts = drive(70, 52)                                     # 60 s+ over → base weight high
    late = int(datetime(2026, 12, 6, 7, 30, tzinfo=timezone.utc).timestamp() * 1000)
    pts = [dict(p, t_ms=p["t_ms"] - T0 + late) for p in pts]
    td = trip(pts, [seg(source="inferred_from_road_class", conf="low")])
    sp = next(e for e in detect(td, TH, CAL, OFF)["events"] if e.type == "speeding")
    assert sp.confidence == "low" and sp.weight == "medium" and sp.if_confirmed["weight"] == "high"
    assert sp.needs_review and sp.review_key == "speeding|Main Street"


def test_red_light_needs_two_frames_else_review_only():
    one = signal_trip(["none", "none", "none", "red", "none", "none", "none", "none", "none", "none"], [25] * 10)
    res = detect(one, TH, CAL, OFF)
    assert not [e for e in res["events"] if e.type == "red_light"]
    ob = res["observations"][0]
    assert ob.type == "red_light" and ob.review_only and ob.weight == "medium" and ob.review_key.startswith("red_light|")


def test_following_needs_steady_tracking_and_ignores_one_frame_jumps():
    def rc(d, h):
        return {"roadStatus": "ok", "leadVehicleFlag": 1, "leadVehicleHeadwayS": h, "leadVehicleDistanceM": d}
    lost = {"roadStatus": "ok", "leadVehicleFlag": 0}
    # Flickering detector (the real 88F9 pattern): lead seen every other second, distances jumping.
    flicker = [sens(i, road=rc(d, h) if d else lost) for i, (d, h) in
               enumerate([(53, 4.2), (None, 0), (5, 0.4), (9, 0.8), (None, 0), (70, 8.3), (7, 0.6), (None, 0), (6, 0.5), (None, 0)])]
    assert rules.following(trip(drive(12, 40), sensors=flicker), TH, OFF, []) == []
    # Steady track with one glitch frame (40 m): bridged, not measured; one 7 s close follow.
    steady = [sens(i, road=rc(d, d / 18)) for i, d in enumerate([20, 18, 9, 9, 40, 9, 9, 9, 9, 20])]
    e = rules.following(trip(drive(12, 40), sensors=steady), TH, OFF, [])
    assert len(e) == 1 and e[0].duration_s == 7 and e[0].metrics["minDistanceM"] == 9
    assert e[0].metrics["meanHeadwayS"] == 0.5


# --- Stage 2 pieces ------------------------------------------------------------------

def test_road_types():
    from tripcoach.enrich_stage import road_type
    assert [road_type(h) for h in ("motorway", "trunk", "primary", "secondary", "tertiary", "residential", "service")] == \
        ["motorway", "primary arterial", "primary arterial", "secondary arterial", "collector", "residential", "service"]


def write_tiger(cache: Path):
    """A made-up county with one city and one CDP (unincorporated), around the fixture area."""
    from shapefile_writer import square, write_polygons
    from fixtures.build_fixtures import LAT0, LON0
    t = cache / "tiger"
    t.mkdir(parents=True, exist_ok=True)
    write_polygons(t / "tl_2024_us_county", [({"STATEFP": "48", "NAME": "Travis"}, [square(LON0 - 1, LAT0 - 1, LON0 + 1, LAT0 + 1)])],
                   [("STATEFP", 2), ("NAME", 40)])
    write_polygons(t / "tl_2024_48_place", [
        ({"NAME": "Testville", "CLASSFP": "C1", "FUNCSTAT": "A"}, [square(LON0 - 0.1, LAT0 - 0.0045, LON0 + 0.1, LAT0 + 0.1)]),
        ({"NAME": "Somewhere CDP", "CLASSFP": "U1", "FUNCSTAT": "S"}, [square(LON0 - 0.1, LAT0 - 0.1, LON0 + 0.1, LAT0 - 0.0045)]),
    ], [("NAME", 40), ("CLASSFP", 2), ("FUNCSTAT", 1)])


def test_jurisdiction_lookup_and_likely_agency(tmp_path):
    from fixtures.build_fixtures import LAT0, LON0
    from tripcoach import jurisdiction as jur
    write_tiger(tmp_path)
    cfg = {"jurisdiction": {"county_url": "x/tl_2024_us_county.zip", "place_url": "x/tl_2024_{statefp}_place.zip"},
           "http": {"user_agent": "test"}}
    j = jur.lookup([LAT0, LAT0 - 0.02], [LON0, LON0], tmp_path, cfg, offline=True)
    assert j.city == ["Testville", "unincorporated"] and j.county == ["Travis", "Travis"]
    rules_ = load_yaml(ROOT / "config" / "jurisdiction.yaml")
    inside = jur.likely("Testville", "Travis", rules_)
    assert inside["likelyAgency"][0] == "Testville Police Department" and inside["likelyCourt"][0] == "Testville Municipal Court"
    outside = jur.likely("unincorporated", "Travis", rules_)
    assert outside["likelyAgency"][0] == "Travis County Sheriff's Office"
    assert outside["likelyCourt"] == ["Travis County Justice of the Peace Court"]


def test_school_zone_status_and_activity():
    from fixtures.build_fixtures import LAT0, LON0
    from pipeline.enrich.geo import LocalProjection
    from pipeline.enrich.map_match import Network, parse_osm
    from tripcoach import school_zones as sz
    osm = parse_osm(json.loads((ROOT / "tests" / "fixtures" / "overpass_test_area.json").read_text()))
    proj = LocalProjection(LAT0, LON0)
    net = Network(osm, proj)
    segs = {str(w): {} for w in (102, 104)}           # Elm (has a time-conditional limit) and Pine
    cfg = {"school_zones": {"radius_m": 300, "default_limit_mph": 20}}
    hours = load_yaml(ROOT / "config" / "school_hours.yaml")
    zones = sz.build_zones(osm, net, proj, segs, cfg, hours, {})
    assert zones["way/200"]["status"] == "candidate" and 104 in zones["way/200"]["wayIds"]
    assert zones["node/201"]["status"] == "mapped" and zones["node/201"]["limitMph"] == 20.0
    confirmed = {"school_zones": {"way/200": {"limit_mph": 15}}}
    assert sz.build_zones(osm, net, proj, segs, cfg, hours, confirmed)["way/200"]["status"] == "confirmed"
    ruled_out = {"school_zones": {"way/200": {"not_a_zone": True}}}
    assert "way/200" not in sz.build_zones(osm, net, proj, segs, cfg, hours, ruled_out)
    z = zones["way/200"]
    morning = int(datetime(2026, 12, 1, 13, 30, tzinfo=timezone.utc).timestamp() * 1000)   # Tue 07:30 CST
    noon = int(datetime(2026, 12, 1, 18, 0, tzinfo=timezone.utc).timestamp() * 1000)
    sat = int(datetime(2026, 12, 5, 13, 30, tzinfo=timezone.utc).timestamp() * 1000)
    holiday = int(datetime(2026, 11, 24, 13, 30, tzinfo=timezone.utc).timestamp() * 1000)
    assert [sz.zone_active(t, z) for t in (morning, noon, sat, holiday)] == [True, False, False, False]
    assert sz.zone_active(morning, {"_sched": None}) == "unknown"


def test_motion_10hz_signs_and_stillness():
    from tripcoach.enrich_stage import motion_10hz
    n = 300                                            # 3 s at 100 Hz, accelerating forward along phone y
    t = [T0 + k * 10 for k in range(n)]
    m = pd.DataFrame({"timestampMs": t, "userAccelXG": 0.0, "userAccelYG": [0.4] * 150 + [0.0] * 150,
                      "userAccelZG": 0.0, "accelXG": 0.0, "accelYG": 0.0, "accelZG": -1.0,
                      "gyroXRadS": 0.0, "gyroYRadS": 0.0, "gyroZRadS": 0.0})
    m["accelYG"] = m["userAccelYG"]
    gps = pd.DataFrame({"timestampMs": [T0, T0 + 1000, T0 + 2000, T0 + 3000], "speedMps": [5, 9, 9, 9],
                        "speedFromPositionMph": [None] * 4})
    out = motion_10hz(m, gps, {"output_hz": 10, "smooth_s": 0.1})
    early = [r for r in out if r["t_ms"] < T0 + 1000]
    late = [r for r in out if r["t_ms"] >= T0 + 2000]
    # The GPS speed change is known from the midpoint of the first two fixes (0.5 s) on.
    assert all(r["longG"] and r["longG"] > 0.3 for r in early[5:10])
    assert all(r["longG"] is None for r in early[:5])
    assert all(r["still"] for r in late)


# --- Status, staleness and the command line ----------------------------------------------

@pytest.fixture
def home(tmp_path, monkeypatch, fake_fetch):
    """A tripcoach home with the real config, a fake TIGER cache and fixture network answers."""
    h = tmp_path / "home"
    shutil.copytree(ROOT / "config", h / "config")
    shutil.copytree(ROOT / "templates", h / "templates")
    shutil.copy(ROOT / "config.py", h / "config.py")
    for pkg in ("tripcoach", "pipeline", "trip_analysis"):
        (h / pkg).mkdir()                              # code hash needs the folders; empty is fine
    write_tiger(h / "cache")
    monkeypatch.setenv("TRIPCOACH_HOME", str(h))
    from tripcoach.report import build
    monkeypatch.setattr(build, "html_to_pdf", lambda html, pdf: pdf.write_bytes(b"%PDF-1.4 stub"))
    return h


def raw_trip(make_trip):
    from test_enrich import frontage_trip
    return frontage_trip(make_trip)


def test_cli_import_run_status_open(home, make_trip, capsys, monkeypatch):
    from tripcoach.cli import main
    folder = raw_trip(make_trip)
    assert main(["import", str(folder)]) == 0
    tid = capsys.readouterr().out.splitlines()[0]
    assert tid == "T-ENRICH" and (home / "trips" / tid / "01_raw" / "gps.jsonl").exists()
    assert main(["detect", tid]) == 1
    assert "has not run" in capsys.readouterr().err
    assert main(["run", tid]) == 0
    out = capsys.readouterr().out
    assert "Enriched" in out and "Testville" in out and "Found" in out and "Report:" in out
    assert "coaching text unavailable" in out
    trip_dir = home / "trips" / tid
    for f in ("02_enriched/enriched.jsonl", "02_enriched/segments.json", "02_enriched/context.json",
              "02_enriched/data_quality.json", "02_enriched/summary.html", "03_events/events.json",
              "03_events/trip_report_input.json", "03_events/debug/detections.csv", "03_events/summary.html",
              "04_report/report.html", "04_report/report.pdf", "04_report/map.png", "status.json"):
        assert (trip_dir / f).exists(), f
    st = json.loads((trip_dir / "status.json").read_text())
    assert st["stages"]["enriched"]["ok"] and st["stages"]["events"]["configHashes"]["config/thresholds.yaml"]
    assert st["stages"]["enriched"]["code"]["gitCommit"]
    # Second run: everything up to date.
    assert main(["run", tid]) == 0 and "up to date (skipped)" in capsys.readouterr().out
    # Changing a threshold makes stage 3 stale; changing enrichment config makes detect refuse.
    th = home / "config" / "thresholds.yaml"
    th.write_text(th.read_text() + "\n# edited\n")
    assert main(["status", tid]) == 0
    assert "stale" in capsys.readouterr().out
    en = home / "config" / "enrichment.yaml"
    en.write_text(en.read_text() + "\n# edited\n")
    assert main(["detect", tid]) == 1
    assert "out of date" in capsys.readouterr().err
    opened = []
    monkeypatch.setattr("webbrowser.open", lambda url: opened.append(url))
    assert main(["open", tid, "enriched"]) == 0 and opened[0].endswith("02_enriched/summary.html")
    assert main(["open", tid, "report"]) == 0 and opened[1].endswith("04_report/report.html")


def test_enriched_v1_fields_are_frozen_and_v11_is_additive(home, make_trip, capsys):
    from pipeline.enrich.run import COLUMNS
    from tripcoach.cli import main
    from tripcoach.enrich_stage import V11_COLUMNS
    folder = raw_trip(make_trip)
    main(["import", str(folder)])
    tid = capsys.readouterr().out.splitlines()[0]
    assert main(["enrich", tid]) == 0
    rows = [json.loads(l) for l in (home / "trips" / tid / "02_enriched" / "enriched.jsonl").read_text().splitlines()]
    keys = list(rows[0].keys())
    assert keys[:len(COLUMNS)] == COLUMNS                      # v1 order and names unchanged
    assert set(keys[len(COLUMNS):]) <= set(V11_COLUMNS)
    assert all("workZone" not in r for r in rows)              # absent unless tagged
    assert rows[0]["city"] == "Testville" and rows[0]["roadType"] == "primary arterial"
    ctx_ = json.loads((home / "trips" / tid / "02_enriched" / "context.json").read_text())
    assert ctx_["enrichmentVersion"] == "1.1" and "visibilityUnder1000ft" in next(iter(ctx_["weather"]["hours"].values()))
    assert ctx_["jurisdictions"]["Testville|Travis"]["likelyCourt"][0] == "Testville Municipal Court"


def test_offline_enrich_with_empty_map_cache_fails_clearly(home, make_trip, capsys):
    from tripcoach.cli import main
    folder = raw_trip(make_trip)
    assert main(["import", str(folder)]) == 0
    tid = capsys.readouterr().out.splitlines()[0]
    assert main(["enrich", tid, "--offline"]) == 1
    err = capsys.readouterr().err
    assert "offline" in err.lower() and "02_enriched" in err
    assert not (home / "trips" / tid / "02_enriched" / "enriched.jsonl").exists()      # no partial output


def test_import_refuses_different_files_with_same_id(home, make_trip, capsys):
    from tripcoach.cli import main
    folder = raw_trip(make_trip)
    assert main(["import", str(folder)]) == 0
    assert main(["import", str(folder)]) == 0 and "already imported" in capsys.readouterr().out
    (folder / "extra.txt").write_text("x")
    assert main(["import", str(folder)]) == 1 and "already exists" in capsys.readouterr().err


# --- Grace around a change of limit, and the speed and acceleration view -------------------

def test_grace_zone_uses_the_higher_limit_around_a_change_of_limit():
    # Limit drops from 55 to 35 at t=20 s; the driver is still at 55 for 3 s after the sign: inside the grace.
    segs = [seg(way=1, limit=55.0), seg(way=2, limit=35.0)]
    pts = drive(20, 55) + drive(3, 55, start=20, way=2) + drive(20, 36, start=23, way=2)
    td = trip(pts, segs)
    eff = rules.effective_limits(td, 4)
    assert eff[T0 + 21_000] == 55.0 and eff[T0 + 30_000] == 35.0            # inside the grace: the old, higher limit; later the new one
    assert rules.speeding(td, TH, OFF, []) == []                            # 20 over the new limit for 3 s, within grace, and brief
    # Without any grace the same slowing is a violation of 20 over for the 3 s... which is brief anyway: use a longer overshoot.
    slow = drive(20, 55) + drive(12, 55, start=20, way=2) + drive(10, 36, start=32, way=2)
    evs = rules.speeding(trip(slow, segs), TH, OFF, [])
    assert len(evs) == 1 and evs[0].duration_s < 12                          # the first 4 s after the change do not count


def test_speed_stretches_split_at_ten_over_and_mark_guessed_limits():
    pts = drive(10, 38) + drive(8, 44, start=10) + drive(10, 38, start=18) + drive(8, 53, start=28) + drive(5, 38, start=36)
    td = trip(pts, [seg(source="inferred_from_road_class", conf="low")])
    got = rules.speed_stretches(td, TH)
    assert [(s["band"], s["peakOver"]) for s in got] == [("within10", 4.0), ("over10", 13.0)]
    assert all(s["limitIsGuess"] for s in got) and all(s["durationS"] >= 3 for s in got)
    verified = rules.speed_stretches(trip(pts), TH)
    assert not any(s["limitIsGuess"] for s in verified)
    assert got[0]["accelAvgG"] is not None and got[0]["accelPeakG"] is not None
    assert rules.speed_stretches(trip(drive(30, 38)), TH) == []
    # only the over-10 stretch is a violation; the other is in the view only
    assert len(rules.speeding(trip(pts), TH, OFF, [])) == 1


# --- Event sources: what each source can detect, and how ---------------------------------------

from tripcoach.detect.core import EventSources  # noqa: E402

DEFS = EventSources(load_yaml(ROOT / "config" / "event_sources.yaml"))


def run_source(source, defs=DEFS, pts=None, **ckw):
    pts = pts if pts is not None else drive(10, 38) + drive(30, 55, start=10) + drive(5, 38, start=40)
    return detect(trip(pts, source=source, **ckw), TH, CAL, OFF, defs)


def kinds(result):
    return sorted({e.type for e in result["events"]})


def test_a_trip_with_no_source_is_a_dashcam_file_trip():
    assert trip(drive(5, 38)).source == "dashcam-file"
    assert trip(drive(5, 38), source="phone").source == "phone"


def test_the_phone_never_produces_what_needs_a_camera_even_when_the_data_is_there():
    res = run_source("phone")
    assert "speeding" in kinds(res)
    for check in ("red_lights", "following_distance", "phone_use", "seat_belt", "drowsiness"):
        assert res["checks"][check]["status"] == "not_applicable", check
        assert "phone source" in res["checks"][check]["detail"]
    assert not {"red_light", "following_too_closely", "phone_use", "no_seat_belt", "eyes_closed", "frequent_yawning"} & set(kinds(res))
    # The same trip as a dashcam recording still runs the camera checks (they find nothing here, but they run).
    assert run_source("dashcam-file")["checks"]["following_distance"]["status"] == "ran"


def test_the_definitions_for_the_source_set_the_thresholds():
    # 12 over is a violation at 10, and not at 15: only for the source whose definition says 15.
    defs = EventSources({"events": {"speeding": {"phone": {"thresholds": {"speeding": {"over_mph": 15}}},
                                                 "dashcam-file": {"thresholds": {"speeding": {"over_mph": 10}}}}}})
    pts = drive(10, 38) + drive(30, 52, start=10) + drive(5, 38, start=40)
    assert kinds(run_source("phone", defs, pts)) == []
    assert kinds(run_source("dashcam-file", defs, pts)) == ["speeding"]
    # The base thresholds are not changed by the merge.
    assert TH["speeding"]["over_mph"] == 10 and defs.thresholds_for(TH, "phone")["speeding"]["over_mph"] == 15
    assert defs.thresholds_for(TH, "phone")["speeding"]["min_duration_s"] == TH["speeding"]["min_duration_s"]


def test_a_source_caps_confidence_and_a_type_it_has_no_entry_for_is_never_produced():
    capped = EventSources({"events": {"speeding": {"phone": {"max_confidence": "low"}}}})
    assert [e.confidence for e in run_source("phone", capped)["events"] if e.type == "speeding"] == ["low"]
    assert "at most low from a phone source" in next(e for e in run_source("phone", capped)["events"] if e.type == "speeding").confidence_reason
    none = EventSources({"events": {"speeding": {"dashcam-file": {}}}})
    assert "speeding" not in kinds(run_source("phone", none))
    assert "speeding" in kinds(run_source("dashcam-file", none))


def test_the_events_document_says_which_source_made_it():
    from tripcoach.detect.run import events_document
    td = trip(drive(20, 38), source="phone")
    assert events_document(td, detect(td, TH, CAL, OFF, DEFS), "T")["source"] == "phone"
    assert events_document(trip(drive(20, 38)), detect(trip(drive(20, 38)), TH, CAL, OFF, DEFS), "T")["source"] == "dashcam-file"


def test_every_event_type_in_the_pack_is_listed_with_at_least_one_source():
    from tripcoach.report import build
    for t in build.TYPE_LABEL:
        assert t in DEFS.events and DEFS.events[t], t
    assert all(set(by) <= set(DEFS.sources) for by in DEFS.events.values())
    # Rolling stops stay a possible violation on the phone: it has an entry, with no cap below "high".
    assert DEFS.supports("rolling_stop", "phone") and DEFS.max_confidence("rolling_stop", "phone") == "high"
    assert not DEFS.supports("following_too_closely", "phone") and DEFS.supports("following_too_closely", "dashcam-file")


# --- Weight caps and headlines by source ----------------------------------------------------

def test_a_rolling_stop_from_the_phone_is_low_weight_and_never_a_headline_but_a_dashcam_keeps_its_weight():
    assert DEFS.max_weight("rolling_stop", "phone") == "low" and DEFS.max_weight("rolling_stop", "dashcam-file") is None
    assert not DEFS.headline("rolling_stop", "phone") and DEFS.headline("rolling_stop", "dashcam-file") and DEFS.headline("speeding", "phone")
    heavy = EventSources({"events": {"speeding": {"phone": {"max_weight": "low"}, "dashcam-file": {}}}})
    assert [e.weight for e in run_source("phone", heavy)["events"] if e.type == "speeding"] == ["low"]
    capped = next(e for e in run_source("phone", heavy)["events"] if e.type == "speeding")
    assert any("at most low from a phone source" in r for r in capped.weight_reasons)
    assert [e.weight for e in run_source("dashcam-file", heavy)["events"] if e.type == "speeding"] != ["low"]


# --- Vehicle types ----------------------------------------------------------------------

from tripcoach.detect.core import VehicleTypes  # noqa: E402

VT = VehicleTypes(load_yaml(ROOT / "config" / "vehicle_types.yaml"))


def braking(g, vehicle=None):
    pts = drive(30, 30)
    td = trip(pts, motion=motion_burst(5, longG=-g, gps=-g, n=5))
    if vehicle:
        td.context["vehicle"] = vehicle
    return [e.type for e in detect(td, TH, CAL, OFF, DEFS, VT)["events"] if e.type == "harsh_braking"]


def test_each_car_type_has_its_own_harsh_thresholds_and_an_unknown_car_keeps_the_base():
    assert braking(0.31) == ["harsh_braking"]                                              # no car: the base 0.30
    assert braking(0.31, {"bodyType": "sedan"}) == []                                       # a sedan brakes harder before it is harsh (0.35)
    assert braking(0.31, {"bodyType": "truck"}) == ["harsh_braking"]                        # a truck is harsh from 0.28
    assert braking(0.37, {"bodyType": "sedan"}) == ["harsh_braking"]
    assert braking(0.31, {"bodyType": "unheard-of"}) == ["harsh_braking"]                   # an unknown type is the base
    assert VT.thresholds_for(TH, {"bodyType": "suv"})["harsh"]["accel_g"] == 0.27 and VT.thresholds_for(TH, None) is TH
    assert TH["harsh"]["g"] == 0.30 and "accel_g" not in TH["harsh"]                         # the base is never changed
    assert VT.thresholds_for(TH, {"bodyType": "suv"})["harsh"]["g"] == 0.30                  # cornering keeps the base


def test_speed_creep_weighs_more_in_a_powerful_quiet_car_only():
    assert VT.powerful_and_quiet({"powertrain": "electric"}) and VT.powerful_and_quiet({"powertrain": "hybrid", "hp": 300})
    assert not VT.powerful_and_quiet({"powertrain": "hybrid", "hp": 120}) and not VT.powerful_and_quiet({"powertrain": "gas", "hp": 500}) and not VT.powerful_and_quiet(None)
    pts = drive(10, 38) + drive(30, 55, start=10) + drive(5, 38, start=40)

    def weight(vehicle):
        td = trip(pts)
        if vehicle:
            td.context["vehicle"] = vehicle
        return next(e for e in detect(td, TH, CAL, OFF, DEFS, VT)["events"] if e.type == "speeding")
    plain, quiet = weight(None), weight({"bodyType": "sedan", "powertrain": "electric"})
    assert plain.weight == "medium" and quiet.weight == "high"
    assert any("speed creeps up" in r for r in quiet.weight_reasons) and not any("speed creeps up" in r for r in plain.weight_reasons)


def test_the_events_document_records_the_car():
    from tripcoach.detect.run import events_document
    td = trip(drive(20, 38)); td.context["vehicle"] = {"bodyType": "suv", "powertrain": "gas", "hp": 250}
    assert events_document(td, detect(td, TH, CAL, OFF, DEFS, VT), "T")["vehicle"]["bodyType"] == "suv"
    assert "vehicle" not in events_document(trip(drive(20, 38)), detect(trip(drive(20, 38)), TH, CAL, OFF, DEFS, VT), "T")


def phone_th():
    import copy
    t = copy.deepcopy(TH)
    t["school_zone_speeding"]["require_driver_confirmation"] = True
    return t


def test_phone_school_zone_is_only_a_question_until_the_driver_confirms_it():
    pts = drive(8, 30, schoolZone="way/9", schoolZoneLimitMph=20.0, schoolZoneActive=True)
    for status in ("mapped", "candidate"):                         # even a mapped rule is not enough on phone data
        ob = rules.school_zone_speeding(trip(pts, schoolZones=zone_ctx(status)), phone_th(), OFF, [])[0]
        assert ob.review_only and ob.could_be_cited is None
    mapped = rules.school_zone_speeding(trip(pts, schoolZones=zone_ctx("mapped")), phone_th(), OFF, [])[0]
    assert "not confirmed by you" in mapped.confidence_reason and mapped.review_reasons == ["school zone not confirmed by you"]
    # The driver said yes: a possible violation, in soft words, on hours that are only likely active.
    zones = zone_ctx("confirmed"); zones["way/9"]["limitSource"] = "driver"
    e = rules.school_zone_speeding(trip(pts, schoolZones=zones), phone_th(), OFF, [])[0]
    assert not e.review_only and e.title.startswith("Possible speeding in a school zone") and "likely active" in e.description
    # A zone confirmed from a posted sign (config) keeps the plain wording; and without the policy nothing changes.
    plain = rules.school_zone_speeding(trip(pts, schoolZones=zone_ctx("confirmed")), phone_th(), OFF, [])[0]
    assert plain.title.startswith("Speeding in a school zone")
    assert not rules.school_zone_speeding(trip(pts, schoolZones=zone_ctx("mapped")), TH, OFF, [])[0].review_only


def test_zones_passed_in_likely_hours_are_listed_once_for_the_app_to_ask_about():
    from tripcoach.detect.run import school_zones_passed
    pts = drive(8, 15, schoolZone="way/9", schoolZoneLimitMph=20.0, schoolZoneActive=True)
    assert school_zones_passed(trip(pts, schoolZones=zone_ctx("mapped"))) == [{"zoneId": "way/9", "school": "Oak School", "status": "mapped", "likelyActive": True}]
    assert school_zones_passed(trip(pts, schoolZones=zone_ctx("confirmed"))) == []          # already answered
    off = drive(8, 15, schoolZone="way/9", schoolZoneLimitMph=20.0, schoolZoneActive=False)
    assert school_zones_passed(trip(off, schoolZones=zone_ctx("mapped"))) == []              # not in school hours


# --- Blind corners: stop, creep forward, stop again, then go --------------------------

def blind_trip(speeds, corners=()):
    td = stop_trip(speeds)
    td.context["blindCorners"] = list(corners)
    return td


CAREFUL = [20, 15, 8, 0.5, 3, 0.5, 8, 15, 20, 20, 20, 20]
AT_THE_LINE = [20, 20, 20, 20, 15, 10, 8, 0.5, 3, 0.5, 12, 20]            # the first stop 7.5 m from the stop sign


def test_stop_creep_stop_is_a_careful_approach_not_a_rolling_stop():
    # The same speeds with no second stop (a creep of 3 mph at best) are a rolling stop.
    rolled = [20, 15, 8, 4, 3, 4, 8, 15, 20, 20, 20, 20]
    evs, checks = rules.stop_signs(blind_trip(rolled), TH, OFF, [])
    assert checks[0]["outcome"] == "rolling_stop" and evs[0].type == "rolling_stop"
    evs, checks = rules.stop_signs(blind_trip(CAREFUL), TH, OFF, [])
    assert checks[0]["outcome"] == "careful_approach" and evs == []
    assert habits.full_stops(blind_trip(CAREFUL), checks)[0].type == "full_stops"          # it still counts as stopping at the sign
    # A long or fast creep between the stops is not careful: the second "stop" is a separate rolling event.
    fast = [20, 15, 8, 0.5, 12, 0.5, 8, 15, 20, 20, 20, 20]
    assert rules.stop_signs(blind_trip(fast), TH, OFF, [])[1][0]["outcome"] == "full_stop"


def test_at_a_confirmed_blind_corner_the_double_stop_is_a_good_habit_and_only_the_first_stop_is_coached():
    td = blind_trip(AT_THE_LINE, corners=[77])
    evs, checks = rules.stop_signs(td, TH, OFF, [])
    good = habits.blind_corner_stops(td, checks, TH)
    assert evs == [] and len(good) == 1 and good[0].type == "blind_corner_stops" and good[0].kind == "good_habit"
    # Not confirmed: no habit. First stop far from the line (the stop signs's distance is 25 m minus 2.5 m a second): coached, no habit.
    assert habits.blind_corner_stops(blind_trip(AT_THE_LINE), rules.stop_signs(blind_trip(AT_THE_LINE), TH, OFF, [])[1], TH) == []
    early = [20, 0.5, 3, 0.5, 8, 15, 20, 20, 20, 20, 20, 20]
    td2 = blind_trip(early, corners=[77])
    evs2, checks2 = rules.stop_signs(td2, TH, OFF, [])
    assert checks2[0]["outcome"] == "careful_approach" and [e.type for e in evs2] == ["rolling_stop"] and evs2[0].weight == "low"
    assert "First stop" in evs2[0].title and habits.blind_corner_stops(td2, checks2, TH) == []
