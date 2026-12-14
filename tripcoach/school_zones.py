# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""School zones (enrichment v1.1).

A driven road segment within ``school_zones.radius_m`` (default 300 m) of an
OSM school is a zone. Status:
- confirmed: the school is in config/confirmed_zones.yaml → school_zones;
- mapped:    OSM tags a school-zone limit or time rule on that road
             (maxspeed:conditional mentioning school or a time window,
             school_zone=*, hazard=school_zone, maxspeed:variable=school_zone);
- candidate: otherwise (a school is nearby, nothing confirms a zone).
The zone limit comes from the confirmed entry, the OSM conditional limit, or
``school_zones.default_limit_mph``. Bell windows come from config/school_hours.yaml.
"""
from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Optional, Tuple

from pipeline.enrich.geo import point_segment
from pipeline.enrich.schools import active_at, distance_to_school, schedule_for, school_shapes

_MPH = re.compile(r"(\d+)\s*mph", re.IGNORECASE)


def _mapped_rule(tags: Dict[str, str]) -> Tuple[bool, Optional[float], Optional[str]]:
    """(is a mapped school zone, limit mph, raw rule) from a way's OSM tags."""
    cond = tags.get("maxspeed:conditional", "") or ""
    hint = (tags.get("school_zone") or tags.get("hazard") == "school_zone"
            or tags.get("maxspeed:variable") == "school_zone" or "school" in cond.lower())
    m = _MPH.search(cond)
    if hint or (m and "@" in cond):
        return True, float(m.group(1)) if m else None, cond or None
    return False, None, None


def _way_distance(way, x: float, y: float) -> float:
    best = math.inf
    for a, b in zip(way.pts, way.pts[1:]):
        best = min(best, point_segment(x, y, a[0], a[1], b[0], b[1])[0])
    return best


def build_zones(osm, net, proj, segments: Dict[str, Any], cfg: Dict[str, Any], school_hours: Dict[str, Any],
                confirmed: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """School zones on the driven roads, keyed by school id ("way/123")."""
    radius = float(cfg["school_zones"]["radius_m"])
    default_limit = float(cfg["school_zones"]["default_limit_mph"])
    conf_zones = {str(k): (v or {}) for k, v in ((confirmed or {}).get("school_zones") or {}).items()}
    zones: Dict[str, Dict[str, Any]] = {}
    for s in school_shapes(osm, proj):
        pts = s["points"] + [p for r in s["rings"] for p in r]
        if not pts:
            continue
        cx = sum(p[0] for p in pts) / len(pts)
        cy = sum(p[1] for p in pts) / len(pts)
        sx0, sx1 = min(p[0] for p in pts), max(p[0] for p in pts)
        sy0, sy1 = min(p[1] for p in pts), max(p[1] for p in pts)
        ways = []
        for wid_s in segments:
            w = net.ways.get(int(wid_s))
            if w is None:
                continue
            wx0, wx1 = min(p[0] for p in w.pts), max(p[0] for p in w.pts)
            wy0, wy1 = min(p[1] for p in w.pts), max(p[1] for p in w.pts)
            if wx0 > sx1 + radius or wx1 < sx0 - radius or wy0 > sy1 + radius or wy1 < sy0 - radius:
                continue                                  # bounding boxes too far apart
            # distance from the school (point or polygon) to the way: check the way's vertices and the
            # school's own vertices against the way
            d = min(min(distance_to_school(px, py, s) for px, py in _dense(w.pts)),
                    min(_way_distance(w, px, py) for px, py in pts))
            if d <= radius:
                ways.append(int(wid_s))
        if not ways:
            continue
        sid = s["id"]
        entry = conf_zones.get(sid)
        if entry is None and s.get("name"):
            entry = next((v for k, v in conf_zones.items()
                          if str(v.get("name", "")).strip().lower() == s["name"].strip().lower()), None)
        if entry is not None and entry.get("not_a_zone"):
            if not entry.get("way_ids"):
                continue                                      # you ruled this school's zone out entirely
            ways = [w for w in ways if w not in set(int(x) for x in entry["way_ids"])]
            if not ways:
                continue
            entry = None                                      # only some roads ruled out
        mapped = [(_mapped_rule(net.ways[w].tags), w) for w in ways]
        mapped_hits = [(lim, rule, w) for (is_m, lim, rule), w in mapped if is_m]
        if entry is not None:
            driver = entry.get("by") == "driver"
            own = entry.get("limit_mph") or (next((lim for lim, _, _ in mapped_hits if lim is not None), None) if driver else None)
            status, limit = "confirmed", float(own or default_limit)
            if entry.get("way_ids"):
                ways = [w for w in ways if w in set(int(x) for x in entry["way_ids"])] or ways
            source = "driver" if driver else "config/confirmed_zones.yaml"
        elif mapped_hits:
            status = "mapped"
            limit = next((lim for lim, _, _ in mapped_hits if lim is not None), default_limit)
            source = "osm"
        else:
            status, limit, source = "candidate", default_limit, "default_limit"
        sched, key = schedule_for(s, school_hours)
        lat, lon = proj.latlon(cx, cy)
        zones[sid] = {
            "schoolId": sid, "schoolName": s.get("name"), "status": status,
            "limitMph": limit, "limitSource": source, "wayIds": sorted(ways),
            "mappedRules": [{"wayId": w, "rule": rule} for _, rule, w in mapped_hits] or None,
            "bellWindows": (sched or {}).get("windows"), "scheduleKey": key,
            "timezone": (sched or {}).get("timezone"), "note": (entry or {}).get("note"),
            "lat": round(lat, 6), "lon": round(lon, 6), "radiusM": radius,
            "_shape": s, "_sched": sched,
        }
    return zones


def _dense(pts, step: float = 20.0):
    """Way vertices plus points every ``step`` metres along it."""
    out = [pts[0]]
    for a, b in zip(pts, pts[1:]):
        L = math.hypot(b[0] - a[0], b[1] - a[1])
        n = int(L // step)
        for k in range(1, n + 1):
            f = k * step / L
            out.append((a[0] + f * (b[0] - a[0]), a[1] + f * (b[1] - a[1])))
        out.append(b)
    return out


def point_zone(x: float, y: float, way_id: Optional[int], zones: Dict[str, Dict[str, Any]]) -> Optional[Tuple[str, float]]:
    """(school id, distance) of the nearest zone whose road this point is on and
    whose school is within the zone radius, else None."""
    best = None
    if way_id is None:
        return None
    for sid, z in zones.items():
        if way_id not in z["wayIds"]:
            continue
        d = distance_to_school(x, y, z["_shape"])
        if d <= z["radiusM"] and (best is None or d < best[1]):
            best = (sid, d)
    return best


def zone_active(t_ms: int, zone: Dict[str, Any]) -> Any:
    """True / False inside or outside a bell window on a school day; "unknown" without a schedule."""
    if not zone.get("_sched"):
        return "unknown"
    return bool(active_at(t_ms, zone["_sched"]))


def public(zones: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Zones without internal fields, for context.json."""
    return {k: {kk: vv for kk, vv in v.items() if not kk.startswith("_")} for k, v in sorted(zones.items())}
