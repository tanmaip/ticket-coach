# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""Good habits. Only from channels that ran and passed; each names a place, time or number."""
from __future__ import annotations

from typing import Any, Dict, List

from .core import Event, TripData


def school_zone_slowed(td: TripData, th) -> List[Event]:
    """Slowed to about the target speed through a school zone during bell hours."""
    st = th["good_habits"]
    zones = td.context.get("schoolZones") or {}
    out = []
    for sid, z in zones.items():
        pts = [p for p in td.fresh if p.get("schoolZone") == sid and p.get("schoolZoneActive") is True]
        speeds = [v for p in pts if (v := td.doppler_mph(p)) is not None]
        if len(speeds) < 3:
            continue
        top = max(speeds)
        if top > st["school_zone_target_mph"] + st["school_zone_tolerance_mph"]:
            continue
        status = z.get("status")
        conf = "high" if status in ("confirmed", "mapped") else "medium"
        out.append(Event("slowed_for_school_zone", "good_habit", pts[0]["t_ms"], pts[-1]["t_ms"] + 1000,
                         f"Slowed for the school zone at {z.get('schoolName') or 'a school'}",
                         f"Stayed at or under {top:.0f} mph through the {status} school zone during bell hours.",
                         {"maxSpeedMph": round(top, 1), "zoneStatus": status, "school": z.get("schoolName")},
                         {"targetMph": st["school_zone_target_mph"], "toleranceMph": st["school_zone_tolerance_mph"]},
                         conf, "zone confirmed or mapped" if conf == "high" else "candidate zone (inferred)",
                         "none", [], None, points=pts))
    return out


def smooth_acceleration(td: TripData, th, harsh_events: List[Event]) -> List[Event]:
    """Smooth speed-ups all trip, measured from the GPS speed change (the phone's own
    accelerometer also picks up the phone moving in its mount, so it is not used here).
    Fires when the ``smooth_percentile`` of speed-ups is under ``smooth_max_g`` and any
    harsh accelerations were brief (under ``smooth_brief_harsh_s``) and rare."""
    st = th["good_habits"]
    moving = th["moving_mph"]
    acc = sorted(s["gpsAccelG"] for s in td.motion
                 if s.get("gpsAccelG") is not None and s["gpsAccelG"] > 0.02 and (s.get("speedMph") or 0) > moving)
    if len(acc) < 50:
        return []
    pct = st.get("smooth_percentile", 0.95)
    p95 = acc[min(len(acc) - 1, int(pct * len(acc)))]
    starts = [e for e in harsh_events if e.type == "harsh_acceleration"]
    brief = [e for e in starts if (e.metrics.get("secondsOverThreshold") or 0) < st.get("smooth_brief_harsh_s", 1.0)]
    minutes = (td.motion[-1]["t_ms"] - td.motion[0]["t_ms"]) / 60000
    allowed = st.get("smooth_brief_harsh_per_15min", 1) * max(1.0, minutes / 15)
    if p95 >= st["smooth_max_g"] or len(brief) != len(starts) or len(brief) > allowed:
        return []
    extra = f"; {len(brief)} brief hard start{'s' if len(brief) != 1 else ''} under {st.get('smooth_brief_harsh_s', 1.0):g} s" if brief else ""
    return [Event("smooth_acceleration", "good_habit", td.motion[0]["t_ms"], td.motion[-1]["t_ms"],
                  "Smooth acceleration all trip",
                  f"{pct:.0%} of speed-ups were under {p95:.2f} g (from GPS speed){extra}.",
                  {"maxAccelG": round(acc[-1], 3), "p95AccelG": round(p95, 3), "briefHarshStarts": len(brief)},
                  {"smoothMaxG": st["smooth_max_g"], "percentile": pct},
                  "medium", "GPS speed change, 1 sample a second", "none", [], None)]


def held_the_limit(td: TripData, th, speeding_events: List[Event]) -> List[Event]:
    """Share of moving time at or under the limit, on high-confidence roads only."""
    st = th["good_habits"]
    min_snap = th["speeding"]["high_confidence_min_snap"]
    pts = []
    for p in td.fresh:
        seg, v = td.segment(p), td.doppler_mph(p)
        if (seg and v is not None and v >= th["moving_mph"] and seg.get("speedLimitMph")
                and seg.get("limitSource") in ("osm", "user_confirmed") and (p.get("snapConfidence") or 0) >= min_snap):
            pts.append((p, v, seg["speedLimitMph"]))
    minutes = len(pts) / 60
    if minutes < st["held_limit_min_minutes"]:
        return []
    tol = st.get("held_limit_tolerance_mph", 0)
    share = sum(1 for _, v, lim in pts if v <= lim + tol) / len(pts)
    if share < st["held_limit_min_share"]:
        return []
    roads = sorted({(td.segment(p) or {}).get("roadName") for p, _, _ in pts} - {None})
    return [Event("held_the_limit", "good_habit", pts[0][0]["t_ms"], pts[-1][0]["t_ms"] + 1000,
                  "Held the speed limit",
                  f"At or under the limit (within {tol:g} mph) {share:.0%} of {minutes:.1f} moving minutes on map-tagged roads"
                  + (f" ({', '.join(roads[:4])}{'…' if len(roads) > 4 else ''})" if roads else "") + ".",
                  {"shareAtOrUnder": round(share, 3), "movingMinutes": round(minutes, 1), "roads": roads},
                  {"minShare": st["held_limit_min_share"], "minMinutes": st["held_limit_min_minutes"], "toleranceMph": tol},
                  "high", "map-tagged or confirmed limits with a strong road match", "none", [], None,
                  points=[p for p, _, _ in pts])]


def full_stops(td: TripData, checks: List[Dict[str, Any]]) -> List[Event]:
    if not checks or any(c["outcome"] not in ("full_stop", "careful_approach") for c in checks):
        return []
    roads = sorted({c["road"] for c in checks if c.get("road")})
    return [Event("full_stops", "good_habit", checks[0]["t_ms"], checks[-1]["t_ms"] + 1000,
                  "Full stops at every stop sign",
                  f"Came to a full stop at all {len(checks)} stop sign{'s' if len(checks) != 1 else ''}"
                  + (f" ({', '.join(roads)})" if roads else "") + ".",
                  {"stopSigns": len(checks)}, {}, "medium", "stop signs are mapped, GPS samples once a second",
                  "none", [], None)]


def blind_corner_stops(td: TripData, checks: List[Dict[str, Any]], th) -> List[Event]:
    """A double stop at a corner the driver confirmed as blind is a good habit, when the first stop was at the line."""
    corners = set(td.context.get("blindCorners") or [])
    line = (th["stop_sign"].get("careful_approach") or {}).get("first_stop_line_m", 8)
    good = [c for c in checks if c["outcome"] == "careful_approach" and c["nodeId"] in corners
            and (c.get("firstStopDistanceM") is None or c["firstStopDistanceM"] <= line)]
    if not good:
        return []
    roads = sorted({c["road"] for c in good if c.get("road")})
    return [Event("blind_corner_stops", "good_habit", good[0]["t_ms"], good[-1]["t_ms"] + 1000,
                  "Stopped, crept and stopped again at a blind corner",
                  f"Made your first stop at the line and a second one to look at {len(good)} blind corner{'s' if len(good) != 1 else ''}"
                  + (f" ({', '.join(roads)})" if roads else "") + ".",
                  {"blindCorners": len(good)}, {}, "medium", "stop signs are mapped, GPS samples once a second", "none", [], None)]
