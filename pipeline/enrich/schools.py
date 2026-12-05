# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""Possible school zones: OSM schools near the route, with hand-entered schedules.

Always low confidence: a school nearby does not confirm a posted or active
school-zone limit.
"""
from __future__ import annotations

import math
from datetime import date, datetime, time, timezone
from typing import Any, Dict, List, Optional, Tuple

from .geo import LocalProjection, point_segment
from .map_match import OsmData

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore

WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def school_shapes(osm: OsmData, proj: LocalProjection) -> List[Dict[str, Any]]:
    """Every amenity=school as a point or polygon(s) in projected metres."""
    out = []
    for nid in sorted(osm.nodes):
        lat, lon, tags = osm.nodes[nid]
        if tags.get("amenity") == "school":
            out.append({"id": f"node/{nid}", "osmType": "node", "osmId": nid, "name": tags.get("name"),
                        "points": [proj.xy(lat, lon)], "rings": []})
    def ring(way) -> List[Tuple[float, float]]:
        return [proj.xy(osm.nodes[n][0], osm.nodes[n][1]) for n in way.get("nodes", []) if n in osm.nodes]
    for wid in sorted(osm.ways):
        w = osm.ways[wid]
        if w.get("tags", {}).get("amenity") == "school":
            r = ring(w)
            if len(r) >= 3:
                out.append({"id": f"way/{wid}", "osmType": "way", "osmId": wid, "name": w["tags"].get("name"),
                            "points": [], "rings": [r]})
    for rid in sorted(osm.relations):
        rel = osm.relations[rid]
        if rel.get("tags", {}).get("amenity") == "school":
            rings = [ring(osm.ways[m["ref"]]) for m in rel.get("members", [])
                     if m.get("type") == "way" and m["ref"] in osm.ways and m.get("role", "outer") in ("outer", "")]
            rings = [r for r in rings if len(r) >= 3]
            if rings:
                out.append({"id": f"relation/{rid}", "osmType": "relation", "osmId": rid,
                            "name": rel["tags"].get("name"), "points": [], "rings": rings})
    return out


def _inside(x: float, y: float, ring: List[Tuple[float, float]]) -> bool:
    inside = False
    for (ax, ay), (bx, by) in zip(ring, ring[1:] + ring[:1]):
        if (ay > y) != (by > y) and x < (bx - ax) * (y - ay) / (by - ay) + ax:
            inside = not inside
    return inside


def distance_to_school(x: float, y: float, s: Dict[str, Any]) -> float:
    """Metres from (x, y) to the school point or polygon edge (0 inside)."""
    best = math.inf
    for px, py in s["points"]:
        best = min(best, math.hypot(x - px, y - py))
    for r in s["rings"]:
        if _inside(x, y, r):
            return 0.0
        for a, b in zip(r, r[1:] + r[:1]):
            best = min(best, point_segment(x, y, a[0], a[1], b[0], b[1])[0])
    return best


def schedule_for(school: Dict[str, Any], schedules: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """The schedule that applies to a school, and its key.

    A school listed under ``schools`` (by OSM id, else exact name) uses its own
    settings, then its district's, then ``default``. A school not listed uses
    ``default`` (key "default"); with no default, there is no schedule.
    """
    entries = (schedules or {}).get("schools") or {}
    districts = (schedules or {}).get("districts") or {}
    default = (schedules or {}).get("default") or {}
    entry, key = entries.get(school["id"]), school["id"]
    if entry is None and school.get("name"):
        for k in sorted(entries):
            e = entries[k] or {}
            if str(e.get("name", "")).strip().lower() == school["name"].strip().lower():
                entry, key = e, k
                break
    if entry is None:
        return (dict(default), "default") if default.get("windows") else (None, None)
    sched = dict(default)
    sched.update(districts.get(entry.get("district"), {}) or {})
    sched.update({k: v for k, v in entry.items() if k not in ("name", "district")})
    return (sched if sched.get("windows") else None), key


def _as_date(v) -> date:
    return v if isinstance(v, date) else date.fromisoformat(str(v))


def active_at(t_ms: int, sched: Dict[str, Any]) -> bool:
    """True if ``t_ms`` falls in a school-day window of ``sched`` (local time)."""
    tz = ZoneInfo(sched.get("timezone", "America/Chicago")) if ZoneInfo else timezone.utc
    local = datetime.fromtimestamp(t_ms / 1000, tz=timezone.utc).astimezone(tz)
    d = local.date()
    if WEEKDAYS[d.weekday()] not in [w.lower() for w in sched.get("weekdays", WEEKDAYS[:5])]:
        return False
    if any(_as_date(x) == d for x in sched.get("exclude_dates", []) or []):
        return False
    if any(_as_date(h["from"]) <= d <= _as_date(h["to"]) for h in sched.get("holidays", []) or []):
        return False
    ranges = sched.get("school_days") or sched.get("school_year") or []
    if ranges and not any(_as_date(r["from"]) <= d <= _as_date(r["to"]) for r in ranges):
        return False
    now = local.time()
    for w in sched.get("windows", []):
        if time.fromisoformat(str(w["start"])) <= now <= time.fromisoformat(str(w["end"])):
            return True
    return False


def match_schools(fixes: List[Dict[str, Any]], osm: OsmData, proj: LocalProjection,
                  radius_m: float, schedules: Dict[str, Any]) -> Tuple[List[Optional[List[str]]], Dict[str, Any]]:
    """Per fix: ids of every school within ``radius_m``, nearest first (or None).
    Also returns schools.json: one record per school that was near the route."""
    shapes = school_shapes(osm, proj)
    near: List[Optional[List[str]]] = []
    rec: Dict[str, Dict[str, Any]] = {}
    for fx in fixes:
        hits = sorted(((distance_to_school(fx["x"], fx["y"], s), s["id"], s) for s in shapes), key=lambda h: (h[0], h[1]))
        hits = [h for h in hits if h[0] <= radius_m]
        near.append([h[1] for h in hits] or None)
        for d, _, s in hits:
            _record(rec, fx, d, s, schedules)
    out = {}
    for k in sorted(rec):
        r = rec[k]
        r["likelyActive"] = "unknown" if not r["_sched"] else ("yes" if r["_active"] else "no")
        out[k] = {kk: vv for kk, vv in r.items() if not kk.startswith("_")}
    return near, out


def _record(rec: Dict[str, Dict[str, Any]], fx: Dict[str, Any], d: float, s: Dict[str, Any],
            schedules: Dict[str, Any]) -> None:
    """Add one near-fix to the school's schools.json record."""
    r = rec.get(s["id"])
    if r is None:
        sched, key = schedule_for(s, schedules)
        r = rec[s["id"]] = {"schoolId": s["id"], "osmType": s["osmType"], "osmId": s["osmId"],
                            "schoolName": s.get("name"), "closestDistanceM": round(d, 1),
                            "firstNearTMs": fx["t_ms"], "lastNearTMs": fx["t_ms"],
                            "scheduleKey": key, "_sched": sched, "_active": False,
                            "label": "possible school zone", "confidence": "low", "source": "osm"}
    r["closestDistanceM"] = round(min(r["closestDistanceM"], d), 1)
    r["lastNearTMs"] = fx["t_ms"]
    if r["_sched"] and active_at(fx["t_ms"], r["_sched"]):
        r["_active"] = True
