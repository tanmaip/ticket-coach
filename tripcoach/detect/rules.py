# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""Stage 3 rules: violations and risk factors. Every threshold comes from
config/thresholds.yaml (passed in as ``th``). Each rule returns events and
appends its raw detections to ``log`` (debug/detections.csv)."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from .core import Event, TripData, haversine_m, merge_runs, min_conf, runs

MPH_TO_MS = 0.44704


def _band(over: float, bands) -> str:
    for lo, hi in bands:
        if lo <= round(over) <= hi:
            return f"{lo}–{hi} mph over" if hi < 999 else f"{lo}+ mph over"
    return f"{over:.0f} mph over"


def _cite(offenses: Dict[str, Any], key: str, **extra) -> Dict[str, Any]:
    o = offenses.get(key) or {"offense": key, "statute": None}
    return {"offense": o.get("offense"), "statute": o.get("statute"), **extra}


def _duration_band(dur_s: float, bands) -> Optional[tuple]:
    """(confidence cap, weight, label) for a duration, from thresholds speeding.duration_bands."""
    hit = None
    for lo, cap, weight in sorted(bands):
        if dur_s >= lo:
            hit = (cap, weight, f"{lo:g}+ s")
    return hit


def verified(th, detector: str) -> bool:
    """Is a camera detector verified (config thresholds.yaml → detectors)?"""
    return bool(((th.get("detectors") or {}).get(detector) or {}).get("verified"))


def _log(log, rule, typ, r_start, r_end, metric, value, threshold, outcome):
    log.append({"rule": rule, "type": typ, "startMs": r_start, "endMs": r_end,
                "durationS": round((r_end - r_start) / 1000, 1), "metric": metric,
                "value": value, "threshold": threshold, "outcome": outcome})


# --- Speeding ---------------------------------------------------------------------

def _limit_confidence(td: TripData, p, th) -> tuple:
    seg = td.segment(p) or {}
    src, conf = seg.get("limitSource"), seg.get("limitConfidence")
    snap = p.get("snapConfidence") or 0
    if src in ("user_confirmed", "osm") and snap >= th["speeding"]["high_confidence_min_snap"]:
        return "high", f"{'confirmed' if src == 'user_confirmed' else 'map-tagged'} limit, road match {snap:.2f}"
    if src == "inferred_from_neighbor" and conf == "medium":
        return "medium", "limit inferred from tagged neighbors on both sides"
    reason = {"inferred_from_neighbor": "limit inferred from a neighbor on one side only",
              "inferred_from_road_class": "limit is a road-class default",
              "user_confirmed": f"confirmed limit but weak road match ({snap:.2f})",
              "osm": f"map-tagged limit but weak road match ({snap:.2f})"}.get(src, "limit unknown")
    return "low", reason


def effective_limits(td: TripData, grace_s: float) -> Dict[int, float]:
    """The limit that counts at each sample (by t_ms). Normally the road's own. Within ``grace_s`` seconds either side of a change of
    limit, the higher of the two: where the map says the limit changes and where a driver can actually slow down are not the same place."""
    pts = []
    for p in td.fresh:
        seg = td.segment(p)
        lim = seg.get("speedLimitMph") if seg else None
        if lim is not None:
            pts.append((p["t_ms"], lim))
    eff = {t: lim for t, lim in pts}
    grace = grace_s * 1000
    for i in range(1, len(pts)):
        if pts[i][1] != pts[i - 1][1]:
            tc, hi = pts[i][0], max(pts[i][1], pts[i - 1][1])
            for t, _ in pts:
                if abs(t - tc) <= grace and eff[t] < hi:
                    eff[t] = hi
    return eff


def speeding(td: TripData, th, offenses, log) -> List[Event]:
    """GPS Doppler speed MORE than ``over_mph`` over the (effective) limit for ``min_duration_s``.
    One offense per stretch, cited by the band of the peak mph over. Up to ``over_mph`` over is not a violation:
    it shows in the speed and acceleration view instead."""
    st = th["speeding"]
    eff = effective_limits(td, st.get("grace_s", 0))
    samples = []
    for p in td.fresh:
        v, seg = td.doppler_mph(p), td.segment(p)
        lim = seg.get("speedLimitMph") if seg else None
        if v is None or lim is None:
            continue
        samples.append((p["t_ms"], v - eff[p["t_ms"]] > st["over_mph"], p))
    events = []
    rs = merge_runs(runs(samples, 1000, 3000), th["merge_gap_s"] * 1000)
    for r in rs:
        dur = (r.end_ms - r.start_ms) / 1000
        peak = max(r.items, key=lambda p: td.doppler_mph(p) - eff[p["t_ms"]])
        peak_v = td.doppler_mph(peak)
        lim = td.segment(peak)["speedLimitMph"]
        over = peak_v - lim
        if dur < st["min_duration_s"]:
            _log(log, "speeding", "speeding", r.start_ms, r.end_ms, "peak_mph_over", round(over, 1),
                 f"> {st['over_mph']} mph for {st['min_duration_s']} s", "below minimum duration")
            continue
        cap, weight, band_label = _duration_band(dur, st["duration_bands"])
        lconf = [_limit_confidence(td, p, th) for p in r.items]
        worst = min(lconf, key=lambda c: ["low", "medium", "high"].index(c[0]))
        conf = min_conf(worst[0], cap)
        reason = worst[1] + ("" if conf == worst[0] else f"; only {dur:.0f} s over, so at most {cap}")
        # The acceleration that took the car over the limit.
        before = [p for p in td.fresh if r.start_ms - 60_000 <= p["t_ms"] < r.start_ms
                  and td.doppler_mph(p) is not None and td.segment(p) and td.segment(p).get("speedLimitMph")]
        cross = next((p for p in reversed(before) if td.doppler_mph(p) <= td.segment(p)["speedLimitMph"]), None)
        if cross is not None and peak["t_ms"] > cross["t_ms"]:
            g = (peak_v - lim) * MPH_TO_MS / ((peak["t_ms"] - cross["t_ms"]) / 1000) / 9.81
            adj = "gently" if g < st["gentle_g"] else ("moderately" if g < st["moderate_g"] else "hard")
            accel = (f"Crossed {lim:.0f} and kept accelerating {adj}, about {g:.2f} g, "
                     f"peaking at {peak_v:.1f} mph.")
        else:
            g = None
            accel = f"Already above {lim:.0f} mph when this stretch began; peaked at {peak_v:.1f} mph."
        mean_over = sum(td.doppler_mph(p) - td.segment(p)["speedLimitMph"] for p in r.items) / len(r.items)
        road = td.segment(peak).get("roadName") or "an unnamed road"
        ev = Event("speeding", "violation", r.start_ms, r.end_ms,
                   f"Speeding on {road}",
                   f"{peak_v:.1f} mph in a {lim:.0f} mph limit ({over:.1f} over) for {dur:.0f} s. {accel}",
                   {"peakMph": round(peak_v, 1), "limitMph": lim, "peakMphOver": round(over, 1),
                    "meanMphOver": round(mean_over, 1), "durationS": round(dur, 1),
                    "accelToPeakG": None if g is None else round(g, 3), "acceleration": accel,
                    "limitSource": td.segment(peak).get("limitSource")},
                   {"overMph": st["over_mph"], "minDurationS": st["min_duration_s"], "crossed": f"{band_label} band"},
                   conf, reason, weight, [f"base {weight}: {dur:.0f} s over the limit"],
                   _cite(offenses, "speeding", band=_band(over, st["mph_over_bands"])), points=r.items)
        events.append(ev)
        _log(log, "speeding", "speeding", r.start_ms, r.end_ms, "peak_mph_over", round(over, 1),
             f"> {st['over_mph']} mph for {st['min_duration_s']} s", "event")
    return events


# Limits that are facts (a tagged or confirmed limit); anything else is the app's guess.
VERIFIED_LIMIT_SOURCES = ("osm", "user_confirmed")


def speed_stretches(td: TripData, th) -> List[Dict[str, Any]]:
    """Every stretch above the limit, however small: how far over, how long, and how the car accelerated after crossing.
    Separate from violations. ``band`` is "within10" when the peak was at most ``speeding.over_mph`` over, else "over10"."""
    st, sv = th["speeding"], th.get("speed_view") or {"min_over_mph": 1, "min_duration_s": 3}
    eff = effective_limits(td, st.get("grace_s", 0))
    samples = []
    for p in td.fresh:
        v, seg = td.doppler_mph(p), td.segment(p)
        lim = seg.get("speedLimitMph") if seg else None
        if v is None or lim is None:
            continue
        samples.append((p["t_ms"], v - eff[p["t_ms"]] >= sv["min_over_mph"], p))
    out = []
    for r in merge_runs(runs(samples, 1000, 3000), th["merge_gap_s"] * 1000):
        dur = (r.end_ms - r.start_ms) / 1000
        if dur < sv["min_duration_s"]:
            continue
        peak = max(r.items, key=lambda p: td.doppler_mph(p) - eff[p["t_ms"]])
        peak_v = td.doppler_mph(peak)
        seg = td.segment(peak)
        lim = seg["speedLimitMph"]
        over = peak_v - lim
        mean_over = sum(td.doppler_mph(p) - td.segment(p)["speedLimitMph"] for p in r.items) / len(r.items)
        before = [p for p in td.fresh if r.start_ms - 60_000 <= p["t_ms"] < r.start_ms
                  and td.doppler_mph(p) is not None and td.segment(p) and td.segment(p).get("speedLimitMph")]
        cross = next((p for p in reversed(before) if td.doppler_mph(p) <= td.segment(p)["speedLimitMph"]), None)
        avg_g = peak_g = None
        if cross is not None and peak["t_ms"] > cross["t_ms"]:
            path = [cross] + [p for p in td.fresh if cross["t_ms"] < p["t_ms"] <= peak["t_ms"] and td.doppler_mph(p) is not None]
            avg_g = (peak_v - td.doppler_mph(cross)) * MPH_TO_MS / ((peak["t_ms"] - cross["t_ms"]) / 1000) / 9.81
            gs = [(td.doppler_mph(b) - td.doppler_mph(a)) * MPH_TO_MS / ((b["t_ms"] - a["t_ms"]) / 1000) / 9.81
                  for a, b in zip(path, path[1:]) if b["t_ms"] > a["t_ms"]]
            peak_g = max(gs) if gs else None
        src = seg.get("limitSource")
        out.append({"startMs": r.start_ms, "endMs": r.end_ms, "roadName": seg.get("roadName"), "limitMph": lim, "limitSource": src,
                    "limitIsGuess": src not in VERIFIED_LIMIT_SOURCES, "peakMph": round(peak_v, 1), "peakOver": round(over, 1),
                    "meanOver": round(mean_over, 1), "durationS": round(dur, 1),
                    "accelAvgG": None if avg_g is None else round(avg_g, 3), "accelPeakG": None if peak_g is None else round(peak_g, 3),
                    "band": "over10" if over > st["over_mph"] else "within10"})
    return out


# --- School zone speeding ------------------------------------------------------------

def school_zone_speeding(td: TripData, th, offenses, log) -> List[Event]:
    """Over the zone limit while schoolZoneActive is true. Only mapped or confirmed zones
    produce violations; a candidate zone (school nearby, no mapped or confirmed rule)
    produces a review-only observation ("Possible school zone, limit not confirmed")."""
    st = th["school_zone_speeding"]
    samples = []
    for p in td.fresh:
        v = td.doppler_mph(p)
        if v is None or p.get("schoolZoneActive") is not True or p.get("schoolZoneLimitMph") is None:
            samples.append((p["t_ms"], False, p))
            continue
        samples.append((p["t_ms"], v - p["schoolZoneLimitMph"] > st["over_mph"], p))
    events = []
    zones = td.context.get("schoolZones") or {}
    for r in merge_runs(runs(samples, 1000, 3000), th["merge_gap_s"] * 1000):
        dur = (r.end_ms - r.start_ms) / 1000
        peak = max(r.items, key=lambda p: td.doppler_mph(p))
        z = zones.get(peak.get("schoolZone")) or {}
        lim, v = peak["schoolZoneLimitMph"], td.doppler_mph(peak)
        if dur < st["min_duration_s"]:
            _log(log, "school_zone_speeding", "school_zone_speeding", r.start_ms, r.end_ms, "peak_mph_over",
                 round(v - lim, 1), f"> {st['over_mph']} mph for {st['min_duration_s']} s", "below minimum duration")
            continue
        status = z.get("status", "candidate")
        conf = {"confirmed": "high", "mapped": "medium"}.get(status, "low")
        road = (td.segment(peak) or {}).get("roadName")
        reason = {"confirmed": "zone and limit confirmed by you",
                  "mapped": "school-zone rule mapped in OpenStreetMap",
                  "candidate": f"candidate zone (school within {z.get('radiusM', 300):.0f} m, zone and "
                               f"{lim:.0f} mph limit not confirmed): possible only"}[status]
        weight = "medium"
        cite = _cite(offenses, "school_zone_speeding", band=_band(v - lim, th["speeding"]["mph_over_bands"]))
        needs_you = bool(st.get("require_driver_confirmation"))
        if status == "mapped" and needs_you:
            reason = "school-zone rule mapped in OpenStreetMap, but not confirmed by you: possible only"
        if status == "candidate" or (needs_you and status != "confirmed"):
            ways = sorted({p["osmWayId"] for p in r.items if p.get("osmWayId") in set(z.get("wayIds") or [])})
            ob = Event("school_zone_speeding", "violation", r.start_ms, r.end_ms,
                       f"Possible school zone near {z.get('schoolName') or 'a school'}, limit not confirmed",
                       f"{v:.1f} mph during bell hours where a {lim:.0f} mph school zone may apply "
                       f"(a school within {z.get('radiusM', 300):.0f} m; "
                       f"{'not confirmed by you' if needs_you and status == 'mapped' else 'no mapped or confirmed zone'}).",
                       {"peakMph": round(v, 1), "zoneLimitMph": lim, "peakMphOver": round(v - lim, 1),
                        "durationS": round(dur, 1), "zoneStatus": status, "school": z.get("schoolName"),
                        "zoneId": peak.get("schoolZone"), "wayIds": ways},
                       {"overMph": st["over_mph"], "minDurationS": st["min_duration_s"]},
                       "low", reason, "low", ["base low: zone not confirmed"], None, points=r.items,
                       review_reasons=["candidate school zone" if status == "candidate" else "school zone not confirmed by you"], review_key=f"school_zone|{peak.get('schoolZone')}",
                       review_only=True,
                       if_confirmed={"kind": "violation", "weight": "high" if v - lim >= 10 else "medium",
                                     "couldBeCited": cite})
            events.append(ob)
            _log(log, "school_zone_speeding", "school_zone_speeding", r.start_ms, r.end_ms, "peak_mph_over",
                 round(v - lim, 1), f"> {st['over_mph']} mph", "review only: candidate zone")
            continue
        soft = needs_you and (z.get("limitSource") == "driver")        # a zone you confirmed, on phone data and likely-active hours: soft wording
        ev = Event("school_zone_speeding", "violation", r.start_ms, r.end_ms,
                   (f"Possible speeding in a school zone near {z.get('schoolName') or 'a school'}" if soft
                    else f"Speeding in a school zone near {z.get('schoolName') or 'a school'}"),
                   (f"{v:.1f} mph in a {lim:.0f} mph school zone you confirmed, in hours it is likely active ({v - lim:.1f} over) for {dur:.0f} s."
                    if soft else f"{v:.1f} mph in a {lim:.0f} mph school zone during bell hours ({v - lim:.1f} over) for {dur:.0f} s."),
                   {"peakMph": round(v, 1), "zoneLimitMph": lim, "peakMphOver": round(v - lim, 1),
                    "durationS": round(dur, 1), "zoneStatus": status, "school": z.get("schoolName")},
                   {"overMph": st["over_mph"], "minDurationS": st["min_duration_s"]},
                   conf, reason, weight, ["base medium: active school zone"], cite, points=r.items)
        if v - lim >= 10:
            ev.raise_weight("10+ mph over a school-zone limit")
        events.append(ev)
        _log(log, "school_zone_speeding", "school_zone_speeding", r.start_ms, r.end_ms, "peak_mph_over",
             round(v - lim, 1), f"> {st['over_mph']} mph", "event")
    return events


# --- Stop signs ----------------------------------------------------------------------

def _careful_approach(td: TripData, window, ca) -> Optional[Dict[str, Any]]:
    """Two stop episodes with a short, slow creep between them: the first stop's distance to the line, or None."""
    samples = [(p, td.any_speed_mph(p)) for p in window]
    samples = [(p, v) for p, v in samples if v is not None]
    episodes, cur = [], []
    for p, v in samples:
        if v <= ca["stop_mph"]:
            cur.append(p)
        elif cur:
            episodes.append(cur); cur = []
    if cur:
        episodes.append(cur)
    if len(episodes) < 2:
        return None
    first, second = episodes[0], episodes[1]
    between = [(p, v) for p, v in samples if first[-1]["t_ms"] < p["t_ms"] < second[0]["t_ms"]]
    if any(v > ca["creep_max_mph"] for _, v in between):
        return None
    if (second[0]["t_ms"] - first[-1]["t_ms"]) / 1000 > ca["creep_max_s"]:
        return None
    gap = haversine_m(first[-1]["lat"], first[-1]["lon"], second[0]["lat"], second[0]["lon"])
    if gap > ca["max_gap_m"]:
        return None
    dists = [p["distanceToStopSignM"] for p in first if p.get("distanceToStopSignM") is not None]
    return {"firstStopDistanceM": None if not dists else round(min(dists), 1), "gapM": round(gap, 1)}


def stop_signs(td: TripData, th, offenses, log) -> tuple:
    """Each counted stop sign: full stop, rolling stop or ran it, or a careful approach (stop, creep, stop again). Returns (events, checks)."""
    st = th["stop_sign"]
    nodes = {}
    for seg in td.segments.values():
        for n in seg.get("stopNodes") or []:
            nodes[n["nodeId"]] = n
    fresh = td.fresh
    checks, events = [], []
    for nid in sorted({p["stopSignNodeId"] for p in fresh if p.get("stopSignNodeId") is not None}):
        node = nodes.get(nid)
        approach = [p for p in fresh if p.get("stopSignNodeId") == nid
                    and p.get("distanceToStopSignM") is not None and p["distanceToStopSignM"] <= st["before_m"]]
        if not approach or node is None:
            continue
        last = approach[-1]["t_ms"]
        after = [p for p in fresh if last < p["t_ms"] <= last + 15_000
                 and haversine_m(p["lat"], p["lon"], node["lat"], node["lon"]) <= st["after_m"]]
        window = approach + after
        ca = st.get("careful_approach")
        careful = None
        if ca:
            wide = [p for p in fresh if last < p["t_ms"] <= last + 20_000
                    and haversine_m(p["lat"], p["lon"], node["lat"], node["lon"]) <= ca["window_after_m"]]
            careful = _careful_approach(td, approach + wide, ca)
        speeds = [v for p in window if (v := td.any_speed_mph(p)) is not None]
        t0, t1 = window[0]["t_ms"], window[-1]["t_ms"] + 1000
        still = _still_seconds(td.motion, t0 - 1000, t1 + 1000)
        vmin = min(speeds) if speeds else None
        if vmin is None and still < st["stillness_s"]:
            continue
        if careful is not None:
            outcome = "careful_approach"
        elif (vmin is not None and vmin <= st["full_stop_mph"]) or still >= st["stillness_s"]:
            outcome = "full_stop"
        elif vmin <= st["rolling_max_mph"]:
            outcome = "rolling_stop"
        else:
            outcome = "ran_stop_sign"
        conf = "medium" if len(speeds) >= 3 else "low"
        reason = ("GPS samples once a second and stop signs are mapped, not seen: medium at most"
                  if conf == "medium" else f"only {len(speeds)} speed samples in the stop window")
        road = (td.segment(approach[-1]) or {}).get("roadName")
        checks.append({"nodeId": nid, "outcome": outcome, "minSpeedMph": vmin, "stillS": still, "road": road,
                       "t_ms": last, **({"firstStopDistanceM": careful["firstStopDistanceM"]} if careful else {})})
        _log(log, "stop_sign", outcome, t0, t1, "min_speed_mph", vmin,
             f"full <= {st['full_stop_mph']} mph or still {st['stillness_s']} s; rolling <= {st['rolling_max_mph']}",
             "check")
        if outcome == "careful_approach":
            # At a corner the driver confirmed as blind, the first stop must still be made at the line; the second stop is the careful look.
            if nid in set((td.context.get("blindCorners") or [])) and ca:
                d = careful["firstStopDistanceM"]
                if d is not None and d > ca["first_stop_line_m"]:
                    events.append(Event("rolling_stop", "violation", t0, t1,
                                        "First stop short of the line at a blind corner" + (f" on {road}" if road else ""),
                                        f"At a blind corner you stopped twice, which is right, but the first stop was {d:.0f} m from the line: make it at the line.",
                                        {"minSpeedMph": None if vmin is None else round(vmin, 1), "stopNodeId": nid, "blindCorner": True,
                                         "firstStopDistanceM": d, "speedSamples": len(speeds)},
                                        {"firstStopLineM": ca["first_stop_line_m"]}, conf, reason, "low", ["base low: first stop not at the line"],
                                        None, points=window))
            continue
        if outcome == "full_stop":
            continue
        weight = "low" if outcome == "rolling_stop" else "medium"
        what = "Rolling stop" if outcome == "rolling_stop" else "Did not stop"
        events.append(Event(
            outcome, "violation", t0, t1, f"{what} at a stop sign" + (f" on {road}" if road else ""),
            f"Slowest speed within {st['before_m']} m before to {st['after_m']} m after the stop sign was "
            f"{vmin:.1f} mph" + (f"; the phone was still for {still:.1f} s" if still else "") + ".",
            {"minSpeedMph": None if vmin is None else round(vmin, 1), "stillSeconds": still, "stopNodeId": nid,
             "speedSamples": len(speeds)},
            {"fullStopMph": st["full_stop_mph"], "rollingMaxMph": st["rolling_max_mph"],
             "windowM": [st["before_m"], st["after_m"]], "stillnessS": st["stillness_s"]},
            conf, reason, weight, [f"base {weight}: {what.lower()}"], _cite(offenses, "stop_sign"), points=window))
    return events, checks


def _still_seconds(motion, t0, t1) -> float:
    """Longest run of 'still' 10 Hz motion samples between t0 and t1, in seconds."""
    best = cur = 0
    for m in motion:
        if t0 <= m["t_ms"] <= t1:
            cur = cur + 1 if m.get("still") else 0
            best = max(best, cur)
    return round(best / 10, 1)


# --- Red lights ----------------------------------------------------------------------

def red_lights(td: TripData, th, offenses, log) -> tuple:
    """Needs the road camera's light state. Returns (events, light state seen at all)."""
    st = th["red_light"]
    seen = any(((r.get("roadCam") or {}).get("trafficLightState") in ("red", "yellow", "green"))
               for r in td.sensors.values())
    if not seen:
        return [], False
    fresh = td.fresh
    events = []
    for sid in sorted({p["signalNodeId"] for p in fresh if p.get("signalNodeId") is not None}):
        app = [p for p in fresh if p.get("signalNodeId") == sid and p.get("distanceToSignalM") is not None]
        if not app or app[-1]["distanceToSignalM"] > 20:
            continue
        cross = app[-1]["t_ms"]
        states = [((td.sensors.get(s) or {}).get("roadCam") or {}).get("trafficLightState")
                  for s in range(cross // 1000 * 1000 - st["before_s"] * 1000, cross + 1, 1000)]
        if "red" not in states:
            continue
        nxt = [p for p in fresh if cross < p["t_ms"] <= cross + st["right_turn_window_s"] * 1000]
        v_cross = max([v for p in [app[-1]] + nxt[:1] if (v := td.any_speed_mph(p)) is not None], default=None)
        c0 = app[-1].get("courseDeg")
        c1 = next((p.get("courseDeg") for p in reversed(nxt) if p.get("courseDeg") is not None), None)
        turn = None if c0 is None or c1 is None else ((c1 - c0 + 180) % 360) - 180
        right = turn is not None and st["right_turn_deg"][0] <= turn <= st["right_turn_deg"][1]
        window = [p for p in fresh if cross - 3000 <= p["t_ms"] <= cross + 2000]
        vmin = min([v for p in window if (v := td.any_speed_mph(p)) is not None], default=None)
        frames = states.count("red")
        enough = frames >= st.get("min_red_frames", 2)
        conf = "medium" if enough else "low"
        reason = f"road camera saw a red light in {frames} frame{'s' if frames != 1 else ''}"
        road = (td.segment(app[-1]) or {}).get("roadName")
        if right:
            if vmin is None or vmin <= st["right_on_red_stop_mph"]:
                continue                                            # stopped, then turned: legal
            ev = Event("right_on_red_without_stop", "violation", cross - 3000, cross + 2000,
                       "Right on red without stopping" + (f" from {road}" if road else ""),
                       f"Turned right ({turn:.0f}°) on red; slowest speed {vmin:.1f} mph.",
                       {"minSpeedMph": round(vmin, 1), "turnDeg": round(turn), "redSeconds": states.count("red")},
                       {"stopMph": st["right_on_red_stop_mph"]}, conf, reason, "medium", ["base medium"],
                       _cite(offenses, "right_on_red"), points=window)
        else:
            if v_cross is None or v_cross <= st["min_speed_mph"]:
                continue
            ev = Event("red_light", "violation", cross - st["before_s"] * 1000, cross + 1000,
                       "Possible red light" + (f" on {road}" if road else ""),
                       f"Crossed the signal at {v_cross:.1f} mph with the light seen red just before.",
                       {"speedMph": round(v_cross, 1), "redSeconds": states.count("red")},
                       {"minSpeedMph": st["min_speed_mph"], "lookbackS": st["before_s"]}, conf, reason, "high",
                       ["base high: red light"], _cite(offenses, "red_light"), points=window)
        if not enough:                                   # one frame: a review question only
            ev.review_only = True
            ev.review_reasons = [f"red light seen in {frames} frame{'s' if frames != 1 else ''} only"]
            ev.review_key = f"red_light|{road or sid}"
            ev.if_confirmed = {"kind": "violation", "weight": ev.weight, "couldBeCited": ev.could_be_cited}
        events.append(ev)
        _log(log, "red_light", ev.type, ev.start_ms, ev.end_ms, "red_frames", frames,
             f">= {st.get('min_red_frames', 2)} frames", "event" if enough else "review only: one frame")
    return events, True


# --- Camera-based rules -----------------------------------------------------------

def _sec_samples(td: TripData, cond):
    return [(t, bool(cond(r, t)), r) for t, r in sorted(td.sensors.items())]


def following(td: TripData, th, offenses, log) -> List[Event]:
    """Time gap to the lead vehicle under ``headway_s`` for ``min_duration_s`` above ``min_speed_mph``."""
    st = th["following"]
    steady, glitch = _steady_lead(td, st)

    def close(t):
        rc = (td.sensors.get(t) or {}).get("roadCam") or {}
        h, v = rc.get("leadVehicleHeadwayS"), td.speed_at(t)
        return (t in steady and isinstance(h, (int, float))
                and h < st["headway_s"] and v is not None and v > st["min_speed_mph"])

    def cond(r, t):
        # A one-frame distance glitch inside a close-following stretch is bridged, not measured.
        return close(t) or (t in glitch and close(t - 1000) and close(t + 1000))
    events = []
    # Continuous seconds only: the lead-vehicle detector flickers, so gaps are not bridged here.
    for r in runs(_sec_samples(td, cond), 1000, 1000):
        dur = (r.end_ms - r.start_ms) / 1000
        good = [x for x in r.items if x["t_ms"] not in glitch]
        heads = [x["roadCam"]["leadVehicleHeadwayS"] for x in good]
        dists = [x["roadCam"].get("leadVehicleDistanceM") for x in good if isinstance(x["roadCam"].get("leadVehicleDistanceM"), (int, float))]
        if dur < st["min_duration_s"]:
            _log(log, "following", "following_too_closely", r.start_ms, r.end_ms, "min_headway_s", min(heads),
                 f"< {st['headway_s']} s for {st['min_duration_s']} s", "below minimum duration")
            continue
        v = td.speed_at(r.start_ms)
        weight = "medium" if dur >= 10 else "low"
        events.append(Event(
            "following_too_closely", "violation", r.start_ms, r.end_ms, "Following too closely",
            f"About {min(heads):.1f} s behind the vehicle ahead (closest {min(dists):.0f} m) for {dur:.0f} s at "
            f"{v or 0:.0f} mph." if dists else f"Under {st['headway_s']} s behind for {dur:.0f} s.",
            {"minHeadwayS": round(min(heads), 2), "meanHeadwayS": round(sum(heads) / len(heads), 2),
             "minDistanceM": round(min(dists), 1) if dists else None, "durationS": dur},
            {"headwayS": st["headway_s"], "minDurationS": st["min_duration_s"], "minSpeedMph": st["min_speed_mph"]},
            "medium", "road-camera distance is a single-camera estimate: medium at most", weight,
            [f"base {weight}: {dur:.0f} s"], _cite(offenses, "following_too_closely"),
            points=[p for p in td.fresh if r.start_ms <= p["t_ms"] < r.end_ms]))
        _log(log, "following", "following_too_closely", r.start_ms, r.end_ms, "min_headway_s", min(heads),
             f"< {st['headway_s']} s", "event")
    return events


def _steady_lead(td: TripData, st) -> tuple:
    """(steady, glitch): seconds where the lead vehicle has been tracked in every frame for
    ``steady_track_s`` with a usable distance, and tracked seconds whose distance is a
    one-frame jump (different from every neighbour by more than ``max_distance_jump``)."""
    def dist(t):
        rc = (td.sensors.get(t) or {}).get("roadCam") or {}
        d = rc.get("leadVehicleDistanceM")
        ok = rc.get("roadStatus") == "ok" and rc.get("leadVehicleFlag") == 1 and isinstance(d, (int, float))
        return d if ok else None
    jump = st.get("max_distance_jump", 0.5)
    tracked, glitch = set(), set()
    for t in td.sensors:
        d = dist(t)
        if d is None:
            continue
        tracked.add(t)
        nb = [x for x in (dist(t - 1000), dist(t + 1000)) if x is not None]
        if nb and all(abs(d - x) / max(d, x, 0.1) > jump for x in nb):
            glitch.add(t)                                  # tracked, but this frame's distance is a jump
    need = max(1, int(round(st.get("steady_track_s", 2))))
    steady = {t for t in tracked - glitch if all(t - k * 1000 in tracked for k in range(need))}
    return steady, glitch


def phone(td: TripData, th, offenses, log) -> List[Event]:
    """Phone-in-hand episodes longer than ``min_duration_s`` above ``min_speed_mph``. Always low confidence."""
    st = th["phone"]

    def cond(r, t):
        return (r.get("driver") or {}).get("phoneInHandFlag") == 1
    events = []
    for r in merge_runs(runs(_sec_samples(td, cond), 1000, 1000), th["merge_gap_s"] * 1000):
        dur = (r.end_ms - r.start_ms) / 1000
        speeds = [v for x in r.items if (v := td.speed_at(x["t_ms"])) is not None]
        fast = sum(1 for v in speeds if v > st["min_speed_mph"])
        if dur <= st["min_duration_s"] or fast * 2 < max(1, len(speeds)):
            _log(log, "phone", "phone_use", r.start_ms, r.end_ms, "duration_s", dur,
                 f"> {st['min_duration_s']} s above {st['min_speed_mph']} mph", "below threshold")
            continue
        pts = [p for p in td.fresh if r.start_ms <= p["t_ms"] < r.end_ms]
        in_zone = any(p.get("schoolZoneActive") is True for p in pts)
        ev = Event("phone_use", "violation" if in_zone else "risk_factor", r.start_ms, r.end_ms,
                   "Phone in hand while driving" + (" in an active school zone" if in_zone else ""),
                   f"The driver camera saw a phone in hand for {dur:.0f} s at up to {max(speeds):.0f} mph."
                   + ("" if in_zone else " Outside an active school zone the camera cannot tell texting "
                                         "(banned statewide in Texas) from a call."),
                   {"durationS": dur, "maxSpeedMph": round(max(speeds), 1), "inActiveSchoolZone": in_zone},
                   {"minDurationS": st["min_duration_s"], "minSpeedMph": st["min_speed_mph"]},
                   "low", "phone detector not verified yet", "medium",
                   ["base medium: phone use while moving"],
                   _cite(offenses, "school_zone_phone") if in_zone else None, points=pts)
        if in_zone:
            ev.raise_weight("in an active school zone (handheld ban)")
        if verified(th, "phone_in_hand"):
            ev.confidence, ev.confidence_reason = "medium", "phone detector verified"
        else:
            # Capped at "worth a look" and low weight until you confirm it in review.
            ev.if_confirmed = {"kind": ev.kind, "weight": ev.weight, "couldBeCited": ev.could_be_cited}
            ev.kind, ev.could_be_cited = "risk_factor", None
            ev.set_weight("low", "phone detector not verified yet (confirm in review)")
            ev.review_reasons = ["phone detector not verified"]
            ev.review_key = "phone_use"
        events.append(ev)
        _log(log, "phone", "phone_use", r.start_ms, r.end_ms, "duration_s", dur, f"> {st['min_duration_s']} s", "event")
    return events


def seat_belt(td: TripData, th, offenses, log) -> List[Event]:
    st = th["seat_belt"]

    def cond(r, t):
        v = td.speed_at(t)
        return (r.get("driver") or {}).get("seatBeltFlag") == 0 and v is not None and v > st["min_speed_mph"]
    events = []
    for r in merge_runs(runs(_sec_samples(td, cond), 1000, 1000), th["merge_gap_s"] * 1000):
        dur = (r.end_ms - r.start_ms) / 1000
        if dur < st["min_duration_s"]:
            continue
        events.append(Event("no_seat_belt", "violation", r.start_ms, r.end_ms, "Seat belt not seen",
                            f"No belt strap seen across the chest for {dur:.0f} s while driving.",
                            {"durationS": dur}, {"minDurationS": st["min_duration_s"], "minSpeedMph": st["min_speed_mph"]},
                            "medium", "seat-belt check is an image heuristic: medium at most", "medium",
                            ["base medium"], _cite(offenses, "seat_belt"),
                            points=[p for p in td.fresh if r.start_ms <= p["t_ms"] < r.end_ms]))
        _log(log, "seat_belt", "no_seat_belt", r.start_ms, r.end_ms, "duration_s", dur, f">= {st['min_duration_s']} s", "event")
    return events


# --- Map-based rules -----------------------------------------------------------------

def wrong_way(td: TripData, th, offenses, log) -> List[Event]:
    st = th["wrong_way"]
    samples = [(p["t_ms"], p.get("travelAgainstOneway") is True, p) for p in td.fresh]
    events = []
    for r in merge_runs(runs(samples, 1000, 3000), th["merge_gap_s"] * 1000):
        dur = (r.end_ms - r.start_ms) / 1000
        if dur < st["min_duration_s"]:
            _log(log, "wrong_way", "wrong_way", r.start_ms, r.end_ms, "duration_s", dur, f">= {st['min_duration_s']} s",
                 "below minimum duration")
            continue
        road = (td.segment(r.items[0]) or {}).get("roadName")
        events.append(Event("wrong_way", "violation", r.start_ms, r.end_ms,
                            "Wrong way on a one-way road" + (f" ({road})" if road else ""),
                            f"Course against the one-way direction for {dur:.0f} s (road match 0.8+).",
                            {"durationS": dur}, {"minDurationS": st["min_duration_s"]},
                            "medium", "one-way direction comes from map data", "high", ["base high: wrong way"],
                            _cite(offenses, "wrong_way"), points=r.items))
    return events


def prohibited_turns(td: TripData, th, offenses, log) -> List[Event]:
    """A confident move from one way to the next that a turn restriction forbids."""
    events = []
    fresh = [p for p in td.fresh if p.get("osmWayId") is not None and (p.get("snapConfidence") or 0) >= 0.8]
    for a, b in zip(fresh, fresh[1:]):
        if a["osmWayId"] == b["osmWayId"] or b["t_ms"] - a["t_ms"] > 5000:
            continue
        sa, sb = td.segment(a) or {}, td.segment(b) or {}
        to_b = {x["relationId"] for x in sb.get("turnRestrictions") or [] if x.get("role") == "to"}
        for rr in sa.get("turnRestrictions") or []:
            if rr.get("role") != "from" or not rr.get("restriction"):
                continue
            kind = rr["restriction"]
            bad = (kind.startswith("no_") and rr["relationId"] in to_b) or \
                  (kind.startswith("only_") and rr["relationId"] not in to_b)
            if not bad:
                continue
            events.append(Event("prohibited_turn", "violation", a["t_ms"], b["t_ms"] + 1000,
                                f"Turn against a {kind.replace('_', ' ')} restriction",
                                f"From {sa.get('roadName') or 'one road'} onto {sb.get('roadName') or 'another'} "
                                f"where OpenStreetMap has '{kind}' (relation {rr['relationId']}).",
                                {"restriction": kind, "relationId": rr["relationId"], "fromWay": a["osmWayId"],
                                 "toWay": b["osmWayId"]}, {"minSnapConfidence": 0.8},
                                "medium", "turn restriction comes from map data", "medium", ["base medium"],
                                _cite(offenses, "prohibited_turn"), points=[a, b]))
            break
    return events


# --- Risk factors ------------------------------------------------------------------

def harsh(td: TripData, th, log) -> List[Event]:
    """Harsh acceleration, braking or cornering: its ``g`` sustained ``min_duration_s`` (10 Hz motion). Acceleration and braking may have their own
    thresholds (``accel_g``, ``brake_g``: a car type's own), cornering and anything unset use ``g``."""
    st = th["harsh"]
    m = td.motion
    share = st.get("gps_confirm_share", 0.5)
    g_acc, g_brk, g_cor = st.get("accel_g", st["g"]), st.get("brake_g", st["g"]), st["g"]
    specs = [("harsh_acceleration", "Harsh acceleration", g_acc,
              lambda s: (s.get("longG") or 0) >= g_acc and (s.get("gpsAccelG") or 0) >= g_acc * share),
             ("harsh_braking", "Harsh braking", g_brk,
              lambda s: (s.get("longG") or 0) <= -g_brk and (s.get("gpsAccelG") or 0) <= -g_brk * share),
             ("harsh_cornering", "Harsh cornering", g_cor,
              lambda s: abs(s.get("latG") or 0) >= g_cor and (s.get("speedMph") or 0) >= 5)]
    events = []
    for typ, title, g, cond in specs:
        samples = [(s["t_ms"], cond(s), s) for s in m]
        raw = runs(samples, 100, 150)
        for r0 in raw:                              # each burst must be sustained on its own
            if (r0.end_ms - r0.start_ms) / 1000 < st["min_duration_s"]:
                _log(log, "harsh", typ, r0.start_ms, r0.end_ms, "peak_g",
                     round(max(abs(s.get("latG" if typ == "harsh_cornering" else "longG") or 0) for s in r0.items), 3),
                     f">= {g} g for {st['min_duration_s']} s", "below minimum duration")
        sustained = [r0 for r0 in raw if (r0.end_ms - r0.start_ms) / 1000 >= st["min_duration_s"]]
        for r in merge_runs(sustained, th["merge_gap_s"] * 1000):
            dur = round(len(r.items) * 0.1, 1)            # time actually over the threshold
            key = "latG" if typ == "harsh_cornering" else "longG"
            peak = max(abs(s.get(key) or 0) for s in r.items)
            if dur < st["min_duration_s"]:
                _log(log, "harsh", typ, r.start_ms, r.end_ms, "peak_g", round(peak, 3),
                     f">= {g} g for {st['min_duration_s']} s", "below minimum duration")
                continue
            v = next((s.get("speedMph") for s in r.items if s.get("speedMph") is not None), None)
            events.append(Event(typ, "risk_factor", r.start_ms, r.end_ms, title,
                                f"Peak {peak:.2f} g, {dur:.1f} s over {g} g" + (f" at about {v:.0f} mph" if v is not None else "")
                                + ". Smooth-driving tip: ease into and out of the pedals and turns.",
                                {"peakG": round(peak, 3), "secondsOverThreshold": dur, "bursts": len([x for x in sustained if r.start_ms <= x.start_ms <= r.end_ms]),
                                 "speedMph": v},
                                {"g": g, "minDurationS": st["min_duration_s"]},
                                "medium", "phone accelerometer, direction from GPS speed change", "low",
                                ["base low: alone, a smooth-driving tip"], None,
                                points=[p for p in td.fresh if r.start_ms - 1000 <= p["t_ms"] <= r.end_ms + 1000]))
            _log(log, "harsh", typ, r.start_ms, r.end_ms, "peak_g", round(peak, 3), f">= {g} g", "event")
    return events


def drowsiness(td: TripData, th, log) -> List[Event]:
    """Eyes closed 2+ consecutive seconds while moving; frequent yawning (moving, face tracked).
    Never labelled as impairment."""
    st = th["drowsiness"]
    moving = th["moving_mph"]
    status, detail = td.calibration("face")
    low_light = "low-light" in detail or "low_light" in status
    events = []

    def eyes(r, t):
        v = td.speed_at(t)
        return (r.get("driver") or {}).get("eyesClosedFlag") == 1 and v is not None and v > moving
    for r in merge_runs(runs(_sec_samples(td, eyes), 1000, 1000), th["merge_gap_s"] * 1000):
        dur = (r.end_ms - r.start_ms) / 1000
        if dur < st["eyes_closed_s"]:
            _log(log, "drowsiness", "eyes_closed", r.start_ms, r.end_ms, "seconds", dur,
                 f">= {st['eyes_closed_s']} s", "below minimum duration")
            continue
        conf = "low" if low_light else "medium"
        events.append(Event("eyes_closed", "risk_factor", r.start_ms, r.end_ms, "Eyes closed while moving",
                            f"Both eyes read as closed for {dur:.0f} consecutive seconds while moving.",
                            {"durationS": dur}, {"eyesClosedS": st["eyes_closed_s"], "movingMph": moving},
                            conf, "eye openness from face landmarks" + (" calibrated in low light" if low_light else ""),
                            "high", ["base high: eyes closed while moving"], None,
                            points=[p for p in td.fresh if r.start_ms <= p["t_ms"] < r.end_ms]))
        _log(log, "drowsiness", "eyes_closed", r.start_ms, r.end_ms, "seconds", dur, f">= {st['eyes_closed_s']} s", "event")

    def yawn(r, t):
        d = r.get("driver") or {}
        v = td.speed_at(t)
        return d.get("yawnFlag") == 1 and d.get("faceDetectedFlag") == 1 and v is not None and v > moving
    yawns = runs(_sec_samples(td, yawn), 1000, 1000)
    i = 0
    while i < len(yawns):
        window = [y for y in yawns[i:] if y.start_ms - yawns[i].start_ms <= st["yawn_window_s"] * 1000]
        if len(window) >= st["yawns_in_window"]:
            events.append(Event("frequent_yawning", "risk_factor", window[0].start_ms, window[-1].end_ms,
                                "Frequent yawning",
                                f"{len(window)} yawns within {(window[-1].end_ms - window[0].start_ms) / 60000:.0f} min "
                                f"while moving.",
                                {"yawns": len(window)}, {"yawns": st["yawns_in_window"], "windowS": st["yawn_window_s"]},
                                "low", "yawn detector not verified; talking or singing can trigger it", "medium",
                                ["base medium: possible tiredness"], None,
                                points=[p for p in td.fresh if window[0].start_ms <= p["t_ms"] <= window[-1].end_ms]))
            if verified(th, "yawn"):
                events[-1].confidence, events[-1].confidence_reason = "medium", "yawn detector verified"
            else:
                events[-1].if_confirmed = {"kind": "risk_factor", "weight": "medium", "couldBeCited": None}
                events[-1].set_weight("low", "yawn detector not verified yet (confirm in review)")
                events[-1].review_reasons = ["yawn detector not verified"]
                events[-1].review_key = "frequent_yawning"
            _log(log, "drowsiness", "frequent_yawning", window[0].start_ms, window[-1].end_ms, "yawns", len(window),
                 f">= {st['yawns_in_window']} in {st['yawn_window_s']} s", "event")
            i += len(window)
        else:
            i += 1
    return events
