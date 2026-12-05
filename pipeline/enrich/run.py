# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""Enrichment orchestration (step 2).

Works only from step 1's cleaned GPS table. Each source is looked up at the
rate it changes, and per-fix rows only point to it:
- road data: once per OSM way (segments.json), fix → osmWayId
- weather: once per UTC hour (weather.json), fix → weatherHour
- sun: once per UTC minute (sun.json), fix → sunMinute
- schools: once per school (schools.json), fix → nearSchool

All outputs are written with sorted keys and fixed rounding, and nothing
depends on the current time once the cache is filled, so a re-run from the
cache is byte-identical.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

from .geo import LocalProjection, point_segment
from .http import LookupFailed, OfflineCacheMiss
from .map_match import (LIMIT_SOURCES, Network, build_segments, distance_ahead, fetch_osm, parse_osm, snap_fixes,
                        stop_ahead, stop_applies, trip_bbox)
from .schools import match_schools
from .settings import cache_dir, load_overrides, load_schedules, load_settings
from .sun import glare_risk, minute_key, sun_for_trip
from .weather import hour_key, weather_for_trip

MPS_TO_MPH = 2.2369362920544

#: enriched.jsonl columns, in order.
COLUMNS = ["t_ms", "t_s", "lat", "lon", "stale", "speedMph", "speedValid", "speedSource", "speedFromPositionMph",
           "courseDeg", "accuracyM", "osmWayId", "snapConfidence",
           "travelAgainstOneway", "distanceToSignalM", "distanceToStopSignM", "nearSchool", "weatherHour",
           "sunMinute", "glareRisk", "speedToLimitRatio"]


def _num(v: Any) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) else f


def _dump(path: Path, obj: Any) -> None:
    path.write_text(json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False) + "\n")


@dataclass
class EnrichResult:
    """Everything enrichment computed, before anything is written."""
    cfg: Dict[str, Any]
    window: Any
    rows: List[Dict[str, Any]] = field(default_factory=list)
    segments: Dict[str, Any] = field(default_factory=dict)
    wx: Dict[str, Any] = field(default_factory=dict)
    sun: Dict[str, Any] = field(default_factory=dict)
    schools: Dict[str, Any] = field(default_factory=dict)
    stop_report: List[Dict[str, Any]] = field(default_factory=list)
    bbox: Any = None
    osm: Any = None
    net: Any = None
    proj: Any = None
    osm_cache_file: Optional[Path] = None
    failed: List[str] = field(default_factory=list)
    mid: Any = None
    skipped: Optional[str] = None

    def sections(self) -> Dict[str, Any]:
        """The speed_limit and weather blocks for data_quality.json."""
        if self.skipped:
            s = {"status": "skipped", "reason": self.skipped, "failed_lookups": []}
            return {"speed_limit": s, "weather": s}
        return {"speed_limit": speed_limit_section(self.rows, self.segments, self.window, self.failed, self.osm),
                "weather": weather_section(self.wx)}


def enrich(gps_clean: pd.DataFrame, window, out_dir: Path, **kw) -> Dict[str, Any]:
    """Compute enrichment and write the v1 files (enriched.jsonl, segments.json,
    weather.json, sun.json, schools.json, debug/) to ``out_dir``. Used by
    the legacy v1 layout; `tripcoach enrich` uses :func:`compute` and its own layout.

    Returns {"speed_limit": ..., "weather": ...} for data_quality.json. Raises
    :class:`OfflineCacheMiss` when ``offline`` and the cache lacks something;
    in that case nothing is written.
    """
    res = compute(gps_clean, window, **kw)
    if not res.skipped:
        write_v1(res, out_dir)
    return res.sections()


def compute(gps_clean: pd.DataFrame, window, *, offline: bool = False,
            cache_override: Optional[Path] = None, config_path: Optional[Path] = None,
            schedules_path: Optional[Path] = None, overrides_path: Optional[Path] = None,
            now=None, refresh_map: bool = False) -> EnrichResult:
    """Run enrichment in memory (map match, limits, schools, weather, sun).

    ``refresh_map`` fetches OpenStreetMap data again even when it is cached
    (the cached copy is kept if the fetch fails).
    """
    cfg = load_settings(config_path)
    cache = cache_dir(cfg, cache_override)
    failed: List[str] = []

    # 1. Fixes from the cleaned GPS table.
    fixes: List[Dict[str, Any]] = []
    for r in gps_clean.itertuples(index=False):
        sp = _num(getattr(r, "speedMps", None))
        valid = bool(getattr(r, "speedValid", sp is not None and sp >= 0))
        fixes.append({"t_ms": int(r.timestampMs), "t_s": round(float(r.t), 3),
                      "lat": float(r.latitude), "lon": float(r.longitude),
                      "speedMph": round(sp * MPS_TO_MPH, 2) if valid and sp is not None else None,
                      "speedValid": valid,
                      "speedSource": getattr(r, "speedSource", "gps_doppler" if valid else None),
                      "speedFromPositionMph": _num(getattr(r, "speedFromPositionMph", None)),
                      "course": _num(getattr(r, "courseDeg", None)),
                      "accuracyM": _num(getattr(r, "horizontalAccuracyM", None)),
                      "stale": bool(getattr(r, "stale", False))})
    if not fixes:
        return EnrichResult(cfg=cfg, window=window, skipped="no cleaned GPS fixes")

    lats, lons = [f["lat"] for f in fixes], [f["lon"] for f in fixes]
    mid_lat, mid_lon = (min(lats) + max(lats)) / 2, (max(lons) + min(lons)) / 2
    proj = LocalProjection(round(mid_lat, 4), round(mid_lon, 4))
    for f in fixes:
        f["x"], f["y"] = proj.xy(f["lat"], f["lon"])
    mm = cfg["map_match"]
    low = float(mm["low_speed_mph"])
    min_conf = float(mm["wrong_way_min_confidence"])
    end_window = float(mm["stop_sign_end_window_m"])

    # 2. Map data (one query per trip) and snapping.
    bbox = trip_bbox(lats, lons, float(cfg["overpass"]["bbox_padding_m"]), float(cfg["overpass"]["bbox_round_deg"]))
    osm = None
    osm_cache_file = None
    try:
        from .map_match import osm_cache_path
        before = osm_cache_path(bbox, cache)
        mtime = before.stat().st_mtime if before.exists() else None
        doc, osm_cache_file = fetch_osm(bbox, cache=cache, offline=offline, cfg=cfg, refresh=refresh_map)
        if refresh_map and mtime is not None and osm_cache_file.stat().st_mtime == mtime:
            failed.append("overpass: map refresh failed, used the cached map data")
        osm = parse_osm(doc)
    except LookupFailed as e:
        failed.append(f"overpass: {e}")
    segments: Dict[str, Any] = {}
    schools: Dict[str, Any] = {}
    stop_report: List[Dict[str, Any]] = []
    # Stale (repeated) fixes are not snapped, not matched to schools and get no speed facts.
    fresh = [f for f in fixes if not f["stale"]]
    no_match = {"osmWayId": None, "snapConfidence": None, "travelAgainstOneway": None,
                "distanceToSignalM": None, "distanceToStopSignM": None, "_along": None, "_forward": None}
    if osm is not None:
        net = Network(osm, proj)
        fresh_matches = snap_fixes(fresh, net, mm)
        segments = build_segments({m["osmWayId"] for m in fresh_matches if m["osmWayId"] is not None}, net,
                                  cfg["inferred_speed_limits_mph"], load_overrides(overrides_path),
                                  float(mm["neighbor_search_m"]),
                                  travel_forward=travel_directions(fresh_matches, min_conf))
        counted = set()
        for f, m in zip(fresh, fresh_matches):
            seg = segments.get(str(m["osmWayId"])) if m["osmWayId"] is not None else None
            if seg is None or m["snapConfidence"] is None or m["snapConfidence"] < min_conf:
                continue                                  # distances only from confident matches
            m["distanceToSignalM"] = distance_ahead(m["_along"], m["_forward"], seg["signalNodes"])
            m["signalNodeId"] = node_ahead(m["_along"], m["_forward"], seg["signalNodes"])
            d, nid = stop_ahead(m["_along"], m["_forward"], seg["stopNodes"], seg["lengthM"], end_window)
            m["distanceToStopSignM"] = d
            m["stopSignNodeId"] = nid
            if nid is not None:
                counted.add(nid)
        stop_report = stop_nodes_report(fresh, fresh_matches, net, segments, counted, min_conf, end_window)
        fresh_near, schools = match_schools(fresh, osm, proj, float(cfg["school_zone_radius_m"]),
                                            load_schedules(schedules_path))
        by_id = {id(f): (m, s) for f, m, s in zip(fresh, fresh_matches, fresh_near)}
        matches = [by_id[id(f)][0] if id(f) in by_id else dict(no_match) for f in fixes]
        near = [by_id[id(f)][1] if id(f) in by_id else None for f in fixes]
    else:
        matches = [dict(no_match) for _ in fixes]
        near = [None] * len(fixes)

    # 3. Weather per hour, sun per minute, over the whole trip window.
    start = window.start_ms if window.start_ms is not None else fixes[0]["t_ms"]
    end = window.end_ms if window.end_ms is not None else fixes[-1]["t_ms"]
    hours = sorted({hour_key(t) for t in range(start - start % 3_600_000, end + 1, 3_600_000)} | {hour_key(end)})
    minutes = sorted({minute_key(t) for t in range(start - start % 60_000, end + 1, 60_000)} | {minute_key(end)})
    wx = weather_for_trip(hours, mid_lat, mid_lon, cache=cache, offline=offline, cfg=cfg, now=now)
    failed += wx["failed"]
    sun = sun_for_trip(minutes, round(mid_lat, 3), round(mid_lon, 3), cfg)

    # 4. Per-fix rows.
    rows = []
    for f, m, school in zip(fixes, matches, near):
        seg = segments.get(str(m["osmWayId"])) if m["osmWayId"] is not None else None
        limit = seg["speedLimitMph"] if seg else None
        course_ok = (not f["stale"] and f["course"] is not None and f["speedMph"] is not None
                     and f["speedMph"] >= low)        # GPS speed only
        sm = minute_key(f["t_ms"])
        row = {
            "t_ms": f["t_ms"], "t_s": f["t_s"], "lat": round(f["lat"], 7), "lon": round(f["lon"], 7),
            "stale": f["stale"],
            "speedMph": f["speedMph"], "speedValid": f["speedValid"], "speedSource": f["speedSource"],
            "speedFromPositionMph": f["speedFromPositionMph"],
            "courseDeg": round(f["course"], 1) if f["course"] is not None else None,
            "accuracyM": round(f["accuracyM"], 1) if f["accuracyM"] is not None else None,
            "osmWayId": m["osmWayId"], "snapConfidence": m["snapConfidence"],
            "travelAgainstOneway": m["travelAgainstOneway"],
            "distanceToSignalM": m["distanceToSignalM"], "distanceToStopSignM": m["distanceToStopSignM"],
            "nearSchool": school, "weatherHour": hour_key(f["t_ms"]), "sunMinute": sm,
            "glareRisk": glare_risk(sun.get(sm), f["course"], course_ok, cfg),
            "speedToLimitRatio": round(f["speedMph"] / limit, 3) if limit and f["speedMph"] is not None else None,
            # Not in the v1 columns; used by enrichment v1.1 / stage 3.
            "_course_ok": course_ok, "_x": f["x"], "_y": f["y"],
            "_stopSignNodeId": m.get("stopSignNodeId"), "_signalNodeId": m.get("signalNodeId"),
            "_along": m.get("_along"),
        }
        rows.append(row)

    return EnrichResult(cfg=cfg, window=window, rows=rows, segments=segments, wx=wx, sun=sun, schools=schools,
                        stop_report=stop_report, bbox=bbox, osm=osm, net=net if osm is not None else None,
                        proj=proj, osm_cache_file=osm_cache_file, failed=failed, mid=(mid_lat, mid_lon))


def write_v1(res: EnrichResult, out_dir: Path) -> None:
    """The v1 file layout (legacy single-folder output)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / "enriched.jsonl").open("w") as fh:
        for r in res.rows:
            fh.write(json.dumps({k: r[k] for k in COLUMNS}, ensure_ascii=False) + "\n")
    _dump(out_dir / "segments.json", res.segments)
    _dump(out_dir / "weather.json", {"latitude": res.wx["latitude"], "longitude": res.wx["longitude"],
                                     "hours": res.wx["hours"]})
    _dump(out_dir / "sun.json", res.sun)
    _dump(out_dir / "schools.json", res.schools)
    write_debug(res, out_dir / "debug")


def write_debug(res: EnrichResult, debug: Path) -> None:
    """Coordinates stay out of data_quality.json; debugging details go here."""
    debug.mkdir(parents=True, exist_ok=True)
    _dump(debug / "overpass.json", {"bbox_south_west_north_east": list(res.bbox) if res.bbox else None,
                                    "cache_file": res.osm_cache_file.name if res.osm_cache_file else None,
                                    "osm_data_timestamp": res.osm.timestamp if res.osm else None})
    _dump(debug / "stop_nodes.json", res.stop_report)


def node_ahead(along, forward, nodes) -> Optional[int]:
    """Id of the next node ahead in the direction of travel (like distance_ahead)."""
    if along is None or forward is None or not nodes:
        return None
    ahead = [(n["distanceAlongWayM"] - along if forward else along - n["distanceAlongWayM"], n["nodeId"]) for n in nodes]
    ahead = [a for a in ahead if a[0] >= 0]
    return min(ahead)[1] if ahead else None


def travel_directions(matches, min_conf: float) -> Dict[int, bool]:
    """Per way: True if the car mostly drove it in the way's drawing direction
    (from confident fixes with a known direction)."""
    votes: Dict[int, List[bool]] = {}
    for m in matches:
        if m["osmWayId"] is not None and m.get("_forward") is not None and (m["snapConfidence"] or 0) >= min_conf:
            votes.setdefault(m["osmWayId"], []).append(m["_forward"])
    return {w: sum(v) * 2 >= len(v) for w, v in votes.items()}


def speed_limit_section(rows, segments, window, failed, osm) -> Dict[str, Any]:
    """Share of trip seconds by limitSource. Each second takes the last fix in it.
    ``no_limit``: matched way without a limit value; ``unmatched``: no fix or no way."""
    n = max(1, int(math.ceil(window.duration_s))) if window.duration_s else max(1, len(rows))
    per_sec: Dict[int, str] = {}
    last = "unmatched"
    for r in rows:
        sec = int(math.floor(r["t_s"]))
        if not r.get("stale"):                # a stale fix repeats the previous fresh one
            seg = segments.get(str(r["osmWayId"])) if r["osmWayId"] is not None else None
            last = "unmatched" if seg is None else ("no_limit" if seg["speedLimitMph"] is None else seg["limitSource"])
        if 0 <= sec < n:
            per_sec[sec] = last
    keys = [k for k in LIMIT_SOURCES if k != "unknown"] + ["no_limit", "unmatched"]
    counts = {k: 0 for k in keys}
    for v in per_sec.values():
        counts[v] += 1
    counts["unmatched"] += n - len(per_sec)
    confs = [r["snapConfidence"] for r in rows if r["snapConfidence"] is not None]
    return {
        "status": "enriched",
        "share_seconds_by_limit_source": {k: round(c / n, 4) for k, c in counts.items()},
        "mean_snap_confidence": round(sum(confs) / len(confs), 3) if confs else None,
        "fixes_unmatched": sum(1 for r in rows if r["osmWayId"] is None),
        "segment_count": len(segments),
        "osm_data_timestamp": osm.timestamp if osm else None,
        "failed_lookups": failed,
    }


def weather_section(wx: Dict[str, Any]) -> Dict[str, Any]:
    """data_quality.json → weather: which endpoint, which fields were null and why."""
    hours = wx["hours"]
    endpoints = sorted({h.get("endpoint") for h in hours.values() if h.get("endpoint")})
    reasons: Dict[str, str] = {}
    for h in hours.values():
        for k, v in (h.get("nullReasons") or {}).items():
            reasons.setdefault(k, v)
    return {
        "status": "ok" if not wx["failed"] else "partial",
        "source": "open-meteo",
        "endpoint": endpoints[0] if len(endpoints) == 1 else (endpoints or None),
        "hours": len(hours),
        "null_fields": dict(sorted(reasons.items())),
        "failed_lookups": wx["failed"],
    }


def stop_nodes_report(fixes, matches, net, segments, counted, min_conf, end_window) -> List[Dict[str, Any]]:
    """Every highway=stop node within 30 m of the route, and whether it was counted (debug/stop_nodes.json)."""
    route = [(f["x"], f["y"]) for f in fixes]
    # Directions the car travelled on each way, from confident fixes.
    travelled: Dict[int, set] = {}
    for m in matches:
        if m["osmWayId"] is not None and m["_forward"] is not None and (m["snapConfidence"] or 0) >= min_conf:
            travelled.setdefault(m["osmWayId"], set()).add(m["_forward"])
    out = []
    for nid in sorted(net.osm.nodes):
        lat, lon, tags = net.osm.nodes[nid]
        if tags.get("highway") != "stop":
            continue
        x, y = net.proj.xy(lat, lon)
        dist = min((point_segment(x, y, a[0], a[1], b[0], b[1])[0] for a, b in zip(route, route[1:])),
                   default=math.hypot(x - route[0][0], y - route[0][1]))
        if dist > 30:
            continue
        ways = sorted(net.node_ways.get(nid, []))
        driven = [w for w in ways if str(w) in segments]
        node_rec = None
        for w in driven:
            node_rec = next((n for n in segments[str(w)]["stopNodes"] if n["nodeId"] == nid), node_rec)
        if nid in counted:
            reason = "counted"
        elif not driven:
            reason = "on a way that was not driven (e.g. a cross street)"
        else:
            w = driven[0]
            dirs = travelled.get(w, set())
            seg = segments[str(w)]
            applies = [fwd for fwd in dirs if stop_applies(node_rec, fwd, seg["lengthM"], end_window)]
            if not dirs:
                reason = "no confident moving fix on this way (snap confidence < 0.8 or stopped)"
            elif applies:
                reason = "applies, but no confident fix before reaching it"
            elif node_rec and node_rec["directionKnown"]:
                reason = f"direction tag '{node_rec['direction']}' is for the other direction of travel"
            else:
                reason = f"no direction tag and not within {end_window:.0f} m of the end being driven toward"
        out.append({"nodeId": nid, "routeDistanceM": round(dist, 1), "wayIds": ways, "drivenWayIds": driven,
                    "direction": node_rec["direction"] if node_rec else (tags.get("direction") or None),
                    "directionKnown": node_rec["directionKnown"] if node_rec else bool(tags.get("direction")),
                    "distanceAlongWayM": node_rec["distanceAlongWayM"] if node_rec else None,
                    "counted": nid in counted, "reason": reason})
    return out
