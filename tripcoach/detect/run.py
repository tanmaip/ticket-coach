# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""Stage 3: 02_enriched → 03_events. See docs/events-format.md for the output format."""
from __future__ import annotations

import csv
import json
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .. import EVENTS_VERSION
from ..home import Home
from . import habits, rules
from .core import (CONFIDENCES, WEIGHTS, Event, EventSources, TripData, VehicleTypes, context_factors, enforcement_windows, haversine_m,
                   load_yaml, local_iso, location_key, merge_events, place)

CATEGORY_LABEL = {"possible_ticket": "possible ticket", "worth_a_look": "worth a look", "good_habit": "good habit"}


def run(home: Home, trip_id: str) -> Dict[str, Any]:
    src = home.stage_dir(trip_id, "enriched")
    out = home.stage_dir(trip_id, "events")
    th = load_yaml(home.config / "thresholds.yaml")
    cal = load_yaml(home.config / "enforcement_calendar.yaml")
    offenses = load_yaml(home.config / "offenses.yaml")
    td = TripData.load(src)
    result = detect(td, th, cal, offenses, EventSources(load_yaml(home.config / "event_sources.yaml")),
                    VehicleTypes(load_yaml(home.config / "vehicle_types.yaml")))

    tmp = out.with_name(out.name + ".tmp")
    if tmp.exists():
        shutil.rmtree(tmp)
    (tmp / "debug").mkdir(parents=True)
    doc = events_document(td, result, trip_id)
    (tmp / "events.json").write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
    # Review answers survive a rerun of stage 3 (they are matched by question key).
    from .. import review
    review.refresh(home, trip_id, doc, tmp, previous=out / "review.json")
    (tmp / "trip_report_input.json").write_text(json.dumps(report_input(td, doc), indent=2, ensure_ascii=False) + "\n")
    (tmp / "route.json").write_text(json.dumps(route_fingerprint(td), indent=2) + "\n")
    (tmp / "speed.json").write_text(json.dumps(speed_document(td, result, th, trip_id), indent=2, ensure_ascii=False) + "\n")
    write_detections(tmp / "debug" / "detections.csv", result["log"], td)
    from ..html import stage3_page
    (tmp / "summary.html").write_text(stage3_page(trip_id, td, doc))
    if out.exists():
        shutil.rmtree(out)
    tmp.rename(out)
    return {"summary": summary_line(doc), "stats": doc["counts"]}


# The event types each check can produce: a check runs only when the trip's source can detect at least one of them.
CHECK_EVENTS = {
    "speeding": ["speeding"], "school_zones": ["school_zone_speeding"], "stop_signs": ["rolling_stop", "ran_stop_sign"],
    "red_lights": ["red_light", "right_on_red_without_stop"], "following_distance": ["following_too_closely"], "phone_use": ["phone_use"],
    "seat_belt": ["no_seat_belt"], "wrong_way": ["wrong_way"], "prohibited_turns": ["prohibited_turn"],
    "harsh_events": ["harsh_acceleration", "harsh_braking", "harsh_cornering"], "drowsiness": ["eyes_closed", "frequent_yawning"],
}


def detect(td: TripData, th: Dict[str, Any], cal: Dict[str, Any], offenses: Dict[str, Any],
           defs: Optional[EventSources] = None, vehicles: Optional[VehicleTypes] = None) -> Dict[str, Any]:
    """All rules, links, windows and the not-checked list (in memory). With ``defs`` (config/event_sources.yaml) detection reads only the
    definitions for the trip's source: thresholds are that source's, a check whose events the source cannot detect does not run, and an
    event type the source has no entry for is never produced. Without ``defs`` nothing is restricted (as before sources existed)."""
    source = td.source
    if defs is not None:
        th = defs.thresholds_for(th, source)
    if vehicles is not None:
        th = vehicles.thresholds_for(th, td.vehicle)          # the car's own harsh thresholds (a trip whose car is unknown keeps the base)

    def can(check: str) -> bool:
        return defs is None or defs.supports_any(CHECK_EVENTS[check], source)

    log: List[Dict[str, Any]] = []
    not_checked: List[Dict[str, str]] = []
    checks: Dict[str, Dict[str, str]] = {}
    gps_ok = (td.channel("gps") or {}).get("usable", bool(td.fresh))
    has_limits = any(s.get("speedLimitMph") for s in td.segments.values())
    events: List[Event] = []

    def note(check, ran, detail=""):
        checks[check] = {"status": ran, "detail": detail}
        if ran == "not_checked":
            not_checked.append({"check": check, "reason": detail})

    # Speeding
    if not can("speeding"):
        note("speeding", "not_applicable", f"not detected from a {source} source")
    elif not gps_ok:
        note("speeding", "not_checked", "GPS not usable")
    elif not has_limits:
        note("speeding", "not_checked", "no speed limits matched on this route")
    else:
        events += rules.speeding(td, th, offenses, log)
        note("speeding", "ran")
    # School zones
    zones = td.context.get("schoolZones") or {}
    if not can("school_zones"):
        note("school_zones", "not_applicable", f"not detected from a {source} source")
    elif not zones:
        note("school_zones", "not_applicable", "no school zones on the route")
    elif all(p.get("schoolZoneActive") == "unknown" for p in td.fresh if p.get("schoolZone")):
        note("school_zones", "not_checked", "school hours unknown (no schedule in config/school_hours.yaml)")
    else:
        events += rules.school_zone_speeding(td, th, offenses, log)
        note("school_zones", "ran")
    # Stop signs
    if can("stop_signs"):
        stop_events, stop_checks = rules.stop_signs(td, th, offenses, log)
        events += stop_events
        note("stop_signs", "ran" if stop_checks else "not_applicable",
             "" if stop_checks else "no mapped stop sign was approached with a confident road match")
    else:
        stop_events, stop_checks = [], []
        note("stop_signs", "not_applicable", f"not detected from a {source} source")
    # Red lights
    cam = td.channel("road_camera") or {}
    if not can("red_lights"):
        note("red_lights", "not_applicable", f"not detected from a {source} source")
    elif not cam.get("usable"):
        note("red_lights", "not_checked", "no light state: road camera not active" +
             (f" ({cam.get('reason')})" if cam.get("reason") else ""))
    else:
        red, seen = rules.red_lights(td, th, offenses, log)
        events += red
        note("red_lights", "ran" if seen else "not_checked", "" if seen else "no light state: road camera saw no traffic lights")
    # Following distance
    if not can("following_distance"):
        note("following_distance", "not_applicable", f"not detected from a {source} source")
    elif not cam.get("usable"):
        note("following_distance", "not_checked", "road camera not active")
    else:
        events += rules.following(td, th, offenses, log)
        note("following_distance", "ran")
    # Phone
    ph_status, ph_detail = td.calibration("phone_in_hand")
    if not can("phone_use"):
        note("phone_use", "not_applicable", f"not detected from a {source} source")
    elif ph_status != "calibrated":
        note("phone_use", "not_checked", f"phone detector: calibration {ph_status.replace('_', ' ')}"
             + (f" ({ph_detail})" if ph_detail and ph_status != "not_run" else ""))
    else:
        events += rules.phone(td, th, offenses, log)
        note("phone_use", "ran", "low confidence: detector not verified")
    # Seat belt
    sb_status, sb_detail = td.calibration("seat_belt")
    if not can("seat_belt"):
        note("seat_belt", "not_applicable", f"not detected from a {source} source")
    elif sb_status != "calibrated":
        why = {"low_light": "calibration failed, low light", "not_run": "calibration not run"}.get(
            sb_status, f"calibration failed ({sb_detail})" if sb_detail else "calibration failed")
        note("seat_belt", "not_checked", why)
    else:
        events += rules.seat_belt(td, th, offenses, log)
        note("seat_belt", "ran")
    # Wrong way / turns (map)
    if td.segments:
        if can("wrong_way"):
            events += rules.wrong_way(td, th, offenses, log)
            note("wrong_way", "ran")
        else:
            note("wrong_way", "not_applicable", f"not detected from a {source} source")
        if can("prohibited_turns"):
            events += rules.prohibited_turns(td, th, offenses, log)
            note("prohibited_turns", "ran" if any(s.get("turnRestrictions") for s in td.segments.values())
                 else "not_applicable", "" if any(s.get("turnRestrictions") for s in td.segments.values())
                 else "no turn restrictions on the roads driven")
        else:
            note("prohibited_turns", "not_applicable", f"not detected from a {source} source")
    else:
        note("wrong_way", "not_checked", "no map data")
        note("prohibited_turns", "not_checked", "no map data")
    # Harsh events
    harsh_events: List[Event] = []
    if not can("harsh_events"):
        note("harsh_events", "not_applicable", f"not detected from a {source} source")
    elif not td.motion:
        note("harsh_events", "not_checked", "no motion data")
    else:
        harsh_events = rules.harsh(td, th, log)
        events += harsh_events
        note("harsh_events", "ran")
    # Drowsiness
    f_status, f_detail = td.calibration("face")
    if not can("drowsiness"):
        note("drowsiness", "not_applicable", f"not detected from a {source} source")
    elif f_status != "calibrated":
        note("drowsiness", "not_checked", f"face tracking: calibration {f_status.replace('_', ' ')}")
    else:
        events += rules.drowsiness(td, th, log)
        note("drowsiness", "ran", "yawns: low confidence, detector not verified")

    if defs is not None:
        # A check can produce several types, of which the source may support only some: the rest are never produced.
        events = [e for e in events if defs.supports(e.type, source)]
    events = merge_events(events, int(th.get("event_merge_gap_s", 60)) * 1000)
    harsh_events = [e for e in events if e.type.startswith("harsh_")]
    link(td, events, th)

    # Good habits (only from channels that ran and passed)
    good: List[Event] = []
    if checks.get("school_zones", {}).get("status") == "ran":
        good += habits.school_zone_slowed(td, th)
    if checks.get("harsh_events", {}).get("status") == "ran":
        good += habits.smooth_acceleration(td, th, harsh_events)
    if checks.get("speeding", {}).get("status") == "ran":
        good += habits.held_the_limit(td, th, [e for e in events if e.type == "speeding"])
    good += habits.full_stops(td, stop_checks)
    good += habits.blind_corner_stops(td, stop_checks, th)

    if defs is not None:
        good = [e for e in good if defs.supports(e.type, source)]
        for ev in events + good:
            cap = defs.max_confidence(ev.type, source)
            if cap and CONFIDENCES.index(ev.confidence) > CONFIDENCES.index(cap):
                ev.confidence_reason += f"; at most {cap} from a {source} source"
                ev.confidence = cap

    # Context, enforcement windows, place
    for ev in events + good:
        ev.context = context_factors(td, ev)
        if ev.kind != "good_habit":
            windows = enforcement_windows(ev.start_ms, cal)
            ev.context += windows
            if windows:
                ev.raise_weight("enforcement window: " + ", ".join(w.split(":", 1)[-1].replace("_", " ") for w in windows))
    if vehicles is not None and vehicles.powerful_and_quiet(td.vehicle):
        for ev in events:
            if ev.type in ("speeding", "school_zone_speeding") and ev.kind != "good_habit":
                ev.raise_weight("powerful, quiet car: speed creeps up without you feeling it", int(vehicles.speed_creep.get("extra_weight", 1)))
    if defs is not None:
        for ev in events:
            cap = defs.max_weight(ev.type, source)
            if cap and WEIGHTS.index(ev.weight) > WEIGHTS.index(cap):
                ev.set_weight(cap, f"at most {cap} from a {source} source")
    review_marks(td, events, th)
    observations = sorted((e for e in events if e.review_only), key=lambda e: e.start_ms)
    events = [e for e in events if not e.review_only]
    all_events = sorted(events + good, key=lambda e: (e.start_ms, e.type))
    for i, ev in enumerate(all_events, 1):
        ev.id = f"E{i:02d}"
    # linked ids were recorded as object ids; turn them into event ids
    by_obj = {id(e): e.id for e in all_events}
    for i, ob in enumerate(observations, 1):
        ob.id = f"O{i:02d}"
    by_obj.update({id(e): e.id for e in observations})
    for ev in all_events + observations:
        ev.linked = [by_obj.get(x, x) for x in ev.linked if x in by_obj or isinstance(x, str)]
    return {"events": all_events, "observations": observations, "notChecked": not_checked, "checks": checks,
            "log": log, "stopChecks": stop_checks}


def speed_document(td: TripData, result: Dict[str, Any], th: Dict[str, Any], trip_id: str) -> Dict[str, Any]:
    """The speed and acceleration view's input for one trip: every stretch above the limit (separate from the violations)."""
    ran = (result["checks"].get("speeding") or {}).get("status") == "ran"
    return {"version": 1, "tripId": trip_id, "overMph": th["speeding"]["over_mph"], "checked": ran,
            "stretches": rules.speed_stretches(td, th) if ran else []}


def review_marks(td: TripData, events: List[Event], th: Dict[str, Any]) -> None:
    """Caps and review flags, applied after linking and enforcement windows:
    - an unverified detector's event stays at low weight (its uncapped weight is kept for review);
    - a low-confidence event is at most ``low_confidence_max_weight``;
    - every low-confidence event needs review (one question per type and road)."""
    cap = th.get("low_confidence_max_weight", "medium")
    for e in events:
        if e.kind == "good_habit":
            continue
        if any("not verified" in r for r in e.review_reasons) and WEIGHTS.index(e.weight) > WEIGHTS.index("low"):
            if WEIGHTS.index(e.weight) > WEIGHTS.index(e.if_confirmed.get("weight", "none")):
                e.if_confirmed["weight"] = e.weight
            e.set_weight("low", "detector not verified yet (confirm in review)")
        if e.confidence == "low" and WEIGHTS.index(e.weight) > WEIGHTS.index(cap):
            if WEIGHTS.index(e.weight) > WEIGHTS.index(e.if_confirmed.get("weight", "none")):
                e.if_confirmed["weight"] = e.weight
            e.set_weight(cap, "low confidence")
        if e.confidence == "low" and not e.review_only:
            if not e.review_reasons:
                e.review_reasons = [f"low confidence: {e.confidence_reason}"]
                road = place(td, e)["roadName"] or "unnamed road"
                e.review_key = f"{e.type}|{road}"
            e.if_confirmed.setdefault("kind", e.kind)
            e.if_confirmed.setdefault("weight", e.weight)
            e.if_confirmed.setdefault("couldBeCited", e.could_be_cited)


def link(td: TripData, events: List[Event], th: Dict[str, Any]) -> None:
    """Harsh events raise the weight of incidents they are part of (one level each)."""
    st = th["harsh"]
    w, wd = st["link_window_s"] * 1000, st["drowsy_link_window_s"] * 1000
    harsh = [e for e in events if e.type.startswith("harsh_")]
    for h in harsh:
        if h.type == "harsh_braking":
            cut = any(((td.sensors.get(s) or {}).get("roadCam") or {}).get("cutInFlag") == 1
                      for s in range((h.start_ms - st["cut_in_before_s"] * 1000) // 1000 * 1000, h.start_ms + 1, 1000))
            if cut:
                h.set_weight("none", "a vehicle cut in just before the braking")
                continue
        for e in events:
            if e is h or e.type.startswith("harsh_"):
                continue
            hit = None
            near = e.start_ms - w <= h.end_ms and h.start_ms <= e.end_ms + w     # within the link window
            if h.type == "harsh_acceleration" and e.type == "speeding" and \
                    e.start_ms - w <= h.end_ms and h.start_ms <= e.end_ms:
                hit = "a hard acceleration that carried you over the limit"
            elif h.type == "harsh_braking" and e.type in ("following_too_closely", "speeding", "rolling_stop",
                                                          "ran_stop_sign") and \
                    e.start_ms - w <= h.start_ms <= e.end_ms + w:
                hit = {"following_too_closely": "hard braking after following too closely",
                       "speeding": "hard braking after speeding"}.get(e.type, "hard braking for a late stop")
            elif h.type == "harsh_cornering" and e.type in ("speeding", "phone_use") and near:
                hit = "cornering hard while speeding" if e.type == "speeding" else "cornering hard during phone use"
            elif e.type in ("eyes_closed", "frequent_yawning") and e.start_ms - wd <= h.start_ms <= e.end_ms + wd:
                hit = "harsh driving within 60 s of drowsiness"
            if hit:
                e.raise_weight(hit)
                e.linked.append(id(h))
                h.linked.append(id(e))


def category(ev: Event) -> str:
    if ev.kind == "good_habit":
        return "good_habit"
    # Anything that could be cited is a possible ticket, whatever its confidence (shown separately).
    if ev.kind == "violation" and ev.could_be_cited:
        return "possible_ticket"
    return "worth_a_look"


def event_dict(td: TripData, ev: Event) -> Dict[str, Any]:
    pl = place(td, ev)
    return {
        "id": ev.id, "type": ev.type, "kind": ev.kind, "category": category(ev),
        "title": ev.title, "description": ev.description,
        "start": local_iso(ev.start_ms, td.tz), "end": local_iso(ev.end_ms, td.tz),
        "startMs": ev.start_ms, "endMs": ev.end_ms, "durationS": ev.duration_s,
        "roadName": pl["roadName"], "roadType": pl["roadType"], "city": pl["city"], "county": pl["county"],
        "likelyAgency": pl["likelyAgency"], "likelyCourt": pl["likelyCourt"],
        "metrics": ev.metrics, "threshold": ev.threshold,
        "confidence": ev.confidence, "confidenceReason": ev.confidence_reason,
        "context": ev.context, "weight": ev.weight, "weightReasons": ev.weight_reasons,
        "couldBeCited": ev.could_be_cited, "linkedEvents": ev.linked,
        "location": pl["location"],
        # added in events 1.1 (review and merging)
        "needsReview": ev.needs_review, "reviewReasons": ev.review_reasons, "reviewKey": ev.review_key or None,
        "ifConfirmed": ev.if_confirmed or None,
        "occurrences": [{"start": local_iso(o["startMs"], td.tz), "startMs": o["startMs"], "endMs": o["endMs"],
                         "durationS": o["durationS"], "severity": o["severity"]} for o in ev.occurrences],
        "osmWayIds": sorted({p["osmWayId"] for p in ev.points if p.get("osmWayId") is not None}),
        # added in events 1.2 (future-ready fields)
        "locationKey": location_key(td, ev),
        "synthetic": False,
    }


def school_zones_passed(td: TripData) -> list:
    """Zones the car was in while their hours were likely active and that the driver has not confirmed: what the app asks about, once."""
    zones = td.context.get("schoolZones") or {}
    ids = sorted({p.get("schoolZone") for p in td.fresh if p.get("schoolZone") and p.get("schoolZoneActive") is True})
    return [{"zoneId": i, "school": (zones.get(i) or {}).get("schoolName"), "status": (zones.get(i) or {}).get("status"), "likelyActive": True}
            for i in ids if i in zones and zones[i].get("status") != "confirmed"]


def events_document(td: TripData, result: Dict[str, Any], trip_id: str) -> Dict[str, Any]:
    evs = [event_dict(td, e) for e in result["events"]]
    counts = {"possible_ticket": 0, "worth_a_look": 0, "good_habit": 0}
    for e in evs:
        counts[e["category"]] += 1
    obs = [event_dict(td, e) for e in result.get("observations", [])]
    counts.update({"violation": sum(e["kind"] == "violation" for e in evs),
                   "risk_factor": sum(e["kind"] == "risk_factor" for e in evs),
                   "good_habit_events": sum(e["kind"] == "good_habit" for e in evs),
                   "needs_review": sum(e["needsReview"] for e in evs) + len(obs), "observations": len(obs)})
    passed = school_zones_passed(td)
    return {"eventsVersion": EVENTS_VERSION, "source": td.source, **({"vehicle": td.vehicle} if td.vehicle else {}),
            **({"schoolZonesPassed": passed} if passed else {}), "enrichmentVersion": td.context.get("enrichmentVersion"),
            "tripId": td.context.get("tripId") or trip_id, "localTimeZone": str(td.tz),
            "events": evs, "observations": obs,
            "notChecked": result["notChecked"], "checks": result["checks"], "counts": counts,
            "stopSigns": [{k: v for k, v in c.items() if k != "t_ms"} | {"time": local_iso(c["t_ms"], td.tz)}
                          for c in result["stopChecks"]]}


ROUTE_CELL_DEG = 0.005          # about 500 m: route.json never stores exact coordinates
ROUTE_MIN_SNAP = 0.8


def route_cell(lat: float, lon: float) -> str:
    """Grid cell id ``g005:<i>:<j>`` on a 0.005-degree grid (about 550 m north–south,
    roughly 470 m east–west in Texas)."""
    import math
    return f"g005:{math.floor(lat / ROUTE_CELL_DEG)}:{math.floor(lon / ROUTE_CELL_DEG)}"


def route_fingerprint(td: TripData) -> Dict[str, Any]:
    """03_events/route.json: start and end cells, the ordered OSM ways driven (confident
    matches, consecutive repeats collapsed), distance and local weekday. No coordinates."""
    from datetime import datetime
    fresh = [p for p in td.fresh if p.get("lat") is not None and p.get("lon") is not None]
    ways: List[int] = []
    for p in fresh:
        w = p.get("osmWayId")
        if w is not None and (p.get("snapConfidence") or 0) >= ROUTE_MIN_SNAP and (not ways or ways[-1] != w):
            ways.append(w)
    start_ms = (td.context.get("window") or {}).get("startMs") or (fresh[0]["t_ms"] if fresh else None)
    return {
        "tripId": td.context.get("tripId"),
        "startCell": route_cell(fresh[0]["lat"], fresh[0]["lon"]) if fresh else None,
        "endCell": route_cell(fresh[-1]["lat"], fresh[-1]["lon"]) if fresh else None,
        "cellSizeDeg": ROUTE_CELL_DEG,
        "wayIds": ways,
        "distanceKm": round(((td.quality.get("gps") or {}).get("distance_m") or 0) / 1000, 2),
        "weekday": datetime.fromtimestamp(start_ms / 1000, tz=td.tz).strftime("%A") if start_ms else None,
        "localTimeZone": str(td.tz),
    }


COORD_KEYS = {"lat", "lon", "latitude", "longitude", "location", "coordinates", "bbox"}


def _strip_coords(obj):
    if isinstance(obj, dict):
        return {k: _strip_coords(v) for k, v in obj.items() if k not in COORD_KEYS}
    if isinstance(obj, list):
        return [_strip_coords(v) for v in obj]
    return obj


def report_input(td: TripData, doc: Dict[str, Any]) -> Dict[str, Any]:
    """What the report agent reads: events and trip facts, with no coordinates."""
    ctx, dq = td.context, td.quality
    roads: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for p in td.fresh:
        seg = td.segment(p)
        if not seg:
            continue
        k = (seg.get("roadName") or "(unnamed)", seg.get("roadType") or "")
        r = roads.setdefault(k, {"roadName": k[0], "roadType": k[1], "seconds": 0, "limitsMph": set()})
        r["seconds"] += 1
        if seg.get("speedLimitMph"):
            r["limitsMph"].add(seg["speedLimitMph"])
    road_list = sorted(({**r, "minutes": round(r.pop("seconds") / 60, 1), "limitsMph": sorted(r["limitsMph"])}
                        for r in roads.values()), key=lambda r: -r["minutes"])
    weather = [{"hourUtc": h, "description": w.get("weatherDescription"), "temperatureC": w.get("temperatureC"),
                "precipitationMm": w.get("precipitationMm"), "visibilityUnder1000ft": w.get("visibilityUnder1000ft")}
               for h, w in sorted(((ctx.get("weather") or {}).get("hours") or {}).items())]
    sun = ctx.get("sun") or {}
    # Share of distance driven by where the speed limit came from (additive in events 1.0).
    dist: Dict[str, float] = {}
    prev = None
    for p in td.fresh:
        if prev is not None and p["t_ms"] - prev["t_ms"] <= 10_000:
            seg = td.segment(prev)
            src = (seg or {}).get("limitSource") or "unmatched"
            dist[src] = dist.get(src, 0.0) + haversine_m(prev["lat"], prev["lon"], p["lat"], p["lon"])
        prev = p
    total = sum(dist.values()) or 1.0
    by_dist = {k: round(v / total, 4) for k, v in sorted(dist.items())}
    out = {
        "eventsVersion": doc["eventsVersion"], "enrichmentVersion": doc["enrichmentVersion"], "tripId": doc["tripId"],
        "localTimeZone": doc.get("localTimeZone"),
        "trip": {"start": (ctx.get("window") or {}).get("startLocal"), "end": (ctx.get("window") or {}).get("endLocal"),
                 "durationMin": round(((ctx.get("window") or {}).get("durationS") or 0) / 60, 1),
                 "distanceKm": round(((dq.get("gps") or {}).get("distance_m") or 0) / 1000, 2),
                 "cities": ctx.get("citiesCrossed"), "counties": ctx.get("countiesCrossed"), "roads": road_list},
        "conditions": {"weather": weather, "weatherNote": (ctx.get("weather") or {}).get("note"),
                       "darkMinutes": sum(1 for v in sun.values() if v.get("headlightsRequired")),
                       "glareFixes": sum(1 for p in td.fresh if p.get("glareLikely"))},
        "dataQuality": {"channels": [{k: c.get(k) for k in ("channel", "usable", "reason")} for c in ctx.get("channels") or []],
                        "problems": [p["problem"] for p in (dq.get("problems") or [])[:6]],
                        "speedLimitSources": (dq.get("speed_limit") or {}).get("share_seconds_by_limit_source"),
                        "limitSourceDistanceShare": by_dist,
                        "postedLimitDistanceShare": round(by_dist.get("osm", 0) + by_dist.get("user_confirmed", 0), 4)},
        "counts": doc["counts"], "checks": doc["checks"], "notChecked": doc["notChecked"],
        "events": doc["events"], "observations": doc.get("observations", []), "stopSigns": doc["stopSigns"],
    }
    return _strip_coords(out)


def write_detections(path: Path, log: List[Dict[str, Any]], td: TripData) -> None:
    cols = ["rule", "type", "start", "end", "durationS", "metric", "value", "threshold", "outcome"]
    with path.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for r in sorted(log, key=lambda r: r["startMs"]):
            w.writerow({**{k: r.get(k) for k in cols if k not in ("start", "end")},
                        "start": local_iso(r["startMs"], td.tz), "end": local_iso(r["endMs"], td.tz)})


def summary_line(doc: Dict[str, Any]) -> str:
    c = doc["counts"]
    parts = [f"Found {c['possible_ticket']} possible ticket{'s' if c['possible_ticket'] != 1 else ''}, "
             f"{c['worth_a_look']} worth a look, {c['good_habit']} good habit{'s' if c['good_habit'] != 1 else ''}"
             + (f"; {c['needs_review']} doubtful (to review)" if c.get("needs_review") else "") + "."]
    if doc["notChecked"]:
        parts.append("Not checked: " + "; ".join(f"{n['check'].replace('_', ' ')} ({n['reason']})"
                                                 for n in doc["notChecked"]) + ".")
    return " ".join(parts)
