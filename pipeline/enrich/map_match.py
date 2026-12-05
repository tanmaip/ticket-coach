# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""OpenStreetMap data via Overpass: one cached query per trip, then snapping
each GPS fix to a road way.

Snapping, per fix in time order:
1. Candidates: ways with a segment within ``candidate_radius_m``.
2. Score = distance part (1 at 0 m, 0 at the radius) × ``distance_weight`` +
   heading part (1 when the way's bearing matches the GPS course, 0 at 90°)
   × ``heading_weight``. Two-way roads match either direction. Driving against
   a one-way's direction is ranked ``against_oneway_penalty_deg`` worse, so the
   correct carriageway (or frontage road) wins, but a lone one-way can still be
   matched for wrong-way checks.
3. Hysteresis: the previous way is kept unless another beats it by
   ``switch_margin``. Below ``low_speed_mph`` the course is unreliable and the
   previous way is kept while it is still a candidate.
4. snapConfidence = match quality (distance and axis alignment, no one-way
   penalty) × an ambiguity factor (lower when a second way scores almost as well).
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .geo import LocalProjection, angle_diff, bearing_xy, point_segment
from .http import cached_json
from .road import oneway_value, segment_record

#: Highway values that are not for cars and are never matched.
NOT_DRIVABLE = {"footway", "path", "cycleway", "steps", "pedestrian", "bridleway", "corridor", "platform",
                "proposed", "abandoned", "elevator", "via_ferrata", "bus_stop", "crossing", "street_lamp",
                "traffic_signals", "stop", "give_way", "turning_circle", "milestone", "emergency_access_point"}


# --- Overpass ----------------------------------------------------------------

#: Highway classes fetched from Overpass (drivable roads only, to keep the query light).
DRIVABLE_REGEX = ("motorway|motorway_link|trunk|trunk_link|primary|primary_link|secondary|secondary_link|"
                  "tertiary|tertiary_link|unclassified|residential|living_street|service|road|construction|busway")

def trip_bbox(lats: List[float], lons: List[float], pad_m: float, round_deg: float) -> Tuple[float, float, float, float]:
    """(south, west, north, east) padded by ``pad_m`` and rounded outward to ``round_deg``."""
    s, n, w, e = min(lats), max(lats), min(lons), max(lons)
    dlat = pad_m / 111_320
    dlon = pad_m / (111_320 * max(0.01, math.cos(math.radians((s + n) / 2))))
    s, n, w, e = s - dlat, n + dlat, w - dlon, e + dlon
    def down(v): return round(math.floor(v / round_deg) * round_deg, 6)
    def up(v): return round(math.ceil(v / round_deg) * round_deg, 6)
    return down(s), down(w), up(n), up(e)


def overpass_query(bbox: Tuple[float, float, float, float]) -> str:
    s, w, n, e = bbox
    return (f"[out:json][timeout:120][bbox:{s},{w},{n},{e}];\n"
            "(\n"
            f"  way[\"highway\"~\"^({DRIVABLE_REGEX})$\"];\n"
            "  node[\"highway\"~\"^(traffic_signals|stop)$\"];\n"
            "  relation[\"type\"=\"restriction\"];\n"
            "  node[\"amenity\"=\"school\"];\n"
            "  way[\"amenity\"=\"school\"];\n"
            "  relation[\"amenity\"=\"school\"];\n"
            ");\n"
            "(._;>;);\n"
            "out body;\n")


def osm_cache_path(bbox, cache: Path) -> Path:
    """Cache file for one Overpass bounding box."""
    return cache / "overpass" / f"bbox_{'_'.join(f'{v:.4f}' for v in bbox)}.json"


def fetch_osm(bbox, *, cache: Path, offline: bool, cfg: Dict[str, Any], refresh: bool = False) -> Tuple[Dict[str, Any], Path]:
    """The raw Overpass JSON for ``bbox``, from the cache or one request."""
    key = "_".join(f"{v:.4f}" for v in bbox)
    path = osm_cache_path(bbox, cache)
    import urllib.parse
    data = urllib.parse.urlencode({"data": overpass_query(bbox)}).encode()
    doc = cached_json(path, offline=offline, what=f"OpenStreetMap data for bbox {key}",
                      url=cfg["overpass"]["url"], data=data, http_cfg=cfg["http"], refresh=refresh)
    return doc, path


# --- OSM model -----------------------------------------------------------------

@dataclass
class OsmData:
    nodes: Dict[int, Tuple[float, float, Dict[str, str]]] = field(default_factory=dict)
    ways: Dict[int, Dict[str, Any]] = field(default_factory=dict)
    relations: Dict[int, Dict[str, Any]] = field(default_factory=dict)
    timestamp: Optional[str] = None


def parse_osm(doc: Dict[str, Any]) -> OsmData:
    d = OsmData(timestamp=(doc.get("osm3s") or {}).get("timestamp_osm_base"))
    for el in doc.get("elements", []):
        t = el.get("type")
        if t == "node" and "lat" in el:
            d.nodes[el["id"]] = (el["lat"], el["lon"], el.get("tags", {}))
        elif t == "way":
            d.ways[el["id"]] = el
        elif t == "relation":
            d.relations[el["id"]] = el
    return d


@dataclass
class WayGeom:
    way_id: int
    tags: Dict[str, str]
    node_ids: List[int]
    pts: List[Tuple[float, float]]          # projected metres
    cum: List[float]                        # distance along the way at each point
    oneway: Any


class Network:
    """Drivable ways in projected coordinates, with a grid index of their segments."""

    CELL = 50.0

    def __init__(self, osm: OsmData, proj: LocalProjection):
        self.osm, self.proj = osm, proj
        self.ways: Dict[int, WayGeom] = {}
        self.grid: Dict[Tuple[int, int], List[Tuple[int, int]]] = defaultdict(list)
        self.node_ways: Dict[int, List[int]] = defaultdict(list)     # node id → drivable ways through it
        for wid in sorted(osm.ways):
            w = osm.ways[wid]
            tags = w.get("tags", {})
            hw = tags.get("highway")
            if not hw or hw in NOT_DRIVABLE or tags.get("area") == "yes":
                continue
            ids = [n for n in w.get("nodes", []) if n in osm.nodes]
            if len(ids) < 2:
                continue
            pts = [proj.xy(osm.nodes[n][0], osm.nodes[n][1]) for n in ids]
            cum = [0.0]
            for a, b in zip(pts, pts[1:]):
                cum.append(cum[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))
            self.ways[wid] = WayGeom(wid, tags, ids, pts, cum, oneway_value(tags))
            for n in set(ids):
                self.node_ways[n].append(wid)
            for i, (a, b) in enumerate(zip(pts, pts[1:])):
                for cell in self._cells(a, b):
                    self.grid[cell].append((wid, i))

    def _cells(self, a, b):
        c = self.CELL
        x0, x1 = sorted((a[0], b[0]))
        y0, y1 = sorted((a[1], b[1]))
        for cx in range(int(math.floor(x0 / c)), int(math.floor(x1 / c)) + 1):
            for cy in range(int(math.floor(y0 / c)), int(math.floor(y1 / c)) + 1):
                yield cx, cy

    def candidates(self, x: float, y: float, radius: float) -> Dict[int, Tuple[float, int, float, float]]:
        """way_id → (distance, segment index, fraction, segment bearing) for ways within ``radius``."""
        c = self.CELL
        cx, cy = int(math.floor(x / c)), int(math.floor(y / c))
        best: Dict[int, Tuple[float, int, float, float]] = {}
        seen = set()
        r = int(math.ceil(radius / c))
        for gx in range(cx - r, cx + r + 1):
            for gy in range(cy - r, cy + r + 1):
                for wid, i in self.grid.get((gx, gy), ()):
                    if (wid, i) in seen:
                        continue
                    seen.add((wid, i))
                    w = self.ways[wid]
                    a, b = w.pts[i], w.pts[i + 1]
                    d, f = point_segment(x, y, a[0], a[1], b[0], b[1])
                    if d <= radius and (wid not in best or d < best[wid][0]):
                        best[wid] = (d, i, f, bearing_xy(a[0], a[1], b[0], b[1]))
        return best


# --- Snapping ----------------------------------------------------------------

def _allowed_bearing(oneway: Any, seg_bearing: float) -> Optional[float]:
    if oneway is True:
        return seg_bearing
    if oneway == "reverse":
        return (seg_bearing + 180) % 360
    return None


def snap_fixes(fixes: List[Dict[str, Any]], net: Network, mm: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Snap each fix; returns per-fix match facts (same order as ``fixes``).

    Each fix needs ``x``, ``y`` (projected), ``course`` (deg or None) and ``speedMph``.
    """
    R = float(mm["candidate_radius_m"])
    dw, hwt = float(mm["distance_weight"]), float(mm["heading_weight"])
    penalty = float(mm["against_oneway_penalty_deg"])
    margin = float(mm["switch_margin"])
    low = float(mm["low_speed_mph"])
    prev: Optional[int] = None
    out = []
    for fx in fixes:
        cands = net.candidates(fx["x"], fx["y"], R)
        course = fx.get("course")
        course_ok = course is not None and fx.get("speedMph") is not None and fx["speedMph"] >= low
        rank: Dict[int, float] = {}
        quality: Dict[int, float] = {}
        for wid, (d, i, f, b) in cands.items():
            dpart = 1 - d / R
            if course_ok:
                axis = min(angle_diff(course, b), angle_diff(course, b + 180))
                allowed = _allowed_bearing(net.ways[wid].oneway, b)
                h = axis if allowed is None or angle_diff(course, allowed) <= 90 else min(180.0, axis + penalty)
                rank[wid] = dw * dpart + hwt * max(0.0, 1 - h / 90)
                quality[wid] = dw * dpart + hwt * max(0.0, 1 - axis / 90)
            else:
                rank[wid] = quality[wid] = dpart
        if not cands:
            chosen = None
        elif not course_ok and prev in cands:
            chosen = prev                            # course unreliable: hold the segment
        else:
            chosen = max(sorted(rank), key=lambda k: rank[k])
            if prev in rank and chosen != prev and rank[chosen] < rank[prev] + margin:
                chosen = prev                        # not clearly better: no flicker
        conf = 0.0
        if chosen is not None:
            others = [v for k, v in rank.items() if k != chosen]
            gap = rank[chosen] - (max(others) if others else 0.0)
            amb = 1.0 if not others else max(0.0, min(1.0, 0.5 + gap / 0.3))
            conf = round(max(0.0, min(1.0, quality[chosen] * (0.7 + 0.3 * amb))), 3)
        res = {"osmWayId": chosen, "snapConfidence": conf, "travelAgainstOneway": None,
               "distanceToSignalM": None, "distanceToStopSignM": None, "_along": None, "_forward": None}
        if chosen is not None:
            d, i, f, b = cands[chosen]
            w = net.ways[chosen]
            res["_along"] = w.cum[i] + f * (w.cum[i + 1] - w.cum[i])
            if course_ok:
                res["_forward"] = angle_diff(course, b) <= 90
                allowed = _allowed_bearing(w.oneway, b)
                if conf >= float(mm["wrong_way_min_confidence"]):
                    res["travelAgainstOneway"] = ("not_oneway" if allowed is None
                                                  else angle_diff(course, allowed) > 90)
            elif conf >= float(mm["wrong_way_min_confidence"]) and w.oneway is False:
                res["travelAgainstOneway"] = "not_oneway"      # two-way: true whatever the course
        out.append(res)
        prev = chosen
    return out


def control_nodes(w: WayGeom, osm: OsmData, value: str, proj: LocalProjection) -> List[Dict[str, Any]]:
    """Nodes of this way tagged highway=<value>, with their position along the way.

    For stop signs, ``direction`` is the node's OSM direction tag (forward /
    backward relative to the way's drawing direction, or both / all), and
    ``directionKnown`` says whether such a tag was present.
    """
    out = []
    for k, nid in enumerate(w.node_ids):
        tags = osm.nodes[nid][2]
        if tags.get("highway") == value:
            lat, lon, _ = osm.nodes[nid]
            rec = {"nodeId": nid, "lat": round(lat, 7), "lon": round(lon, 7),
                   "distanceAlongWayM": round(w.cum[k], 1)}
            if value == "stop":
                d = str(tags.get("direction", "")).lower()
                if tags.get("stop") == "all" and not d:
                    d = "both"                     # all-way stop: applies in both directions
                rec["direction"] = d if d in ("forward", "backward", "both") else None
                rec["directionKnown"] = rec["direction"] is not None
            out.append(rec)
    return out


def distance_ahead(along: Optional[float], forward: Optional[bool], nodes: List[Dict[str, Any]]) -> Optional[float]:
    """Distance along the way to the next node in the direction of travel, or None."""
    if along is None or forward is None or not nodes:
        return None
    ahead = [n["distanceAlongWayM"] - along for n in nodes if n["distanceAlongWayM"] >= along] if forward \
        else [along - n["distanceAlongWayM"] for n in nodes if n["distanceAlongWayM"] <= along]
    return round(min(ahead), 1) if ahead else None


def stop_applies(node: Dict[str, Any], forward: bool, way_length: float, end_window_m: float) -> bool:
    """Does this stop sign apply to traffic travelling ``forward`` along the way?

    - With a direction tag: forward / backward must match; both / all always apply.
    - Without one: only a node within ``end_window_m`` of the end being driven
      toward counts; a node near the end the car entered from is for the other direction.
    """
    d = node.get("direction")
    if d == "both":
        return True
    if d in ("forward", "backward"):
        return (d == "forward") == forward
    pos = node["distanceAlongWayM"]
    return pos >= way_length - end_window_m if forward else pos <= end_window_m


def stop_ahead(along: Optional[float], forward: Optional[bool], nodes: List[Dict[str, Any]],
               way_length: float, end_window_m: float) -> Tuple[Optional[float], Optional[int]]:
    """(distance, node id) of the next stop sign that applies in the direction of travel."""
    if along is None or forward is None:
        return None, None
    best: Tuple[Optional[float], Optional[int]] = (None, None)
    for n in nodes:
        if not stop_applies(n, forward, way_length, end_window_m):
            continue
        d = n["distanceAlongWayM"] - along if forward else along - n["distanceAlongWayM"]
        if d >= 0 and (best[0] is None or d < best[0]):
            best = (round(d, 1), n["nodeId"])
    return best


#: Every limitSource value, highest precedence first.
LIMIT_SOURCES = ["user_confirmed", "osm", "inferred_from_neighbor", "inferred_from_road_class", "unknown"]

CONFIDENCE = {"user_confirmed": "high", "osm": "high", "inferred_from_neighbor": "medium",
              "inferred_from_road_class": "low", "unknown": None}


def _road_key(tags: Dict[str, str]):
    """Name (or ref, if unnamed) and road class: the 'same road' test for neighbors."""
    name = tags.get("name") or tags.get("ref")
    return (name, tags.get("highway")) if name else None


def neighbor_limit(wid: int, net: Network, max_m: float) -> List[Dict[str, Any]]:
    """Tagged neighbors of an untagged way.

    Walks connected ways with the same name (or ref) and road class, through up to
    ``max_m`` of untagged road, stopping at the first tagged way on each branch.
    Returns one record per tagged way reached:
    ``{"wayId", "limitMph" (None for maxspeed=none/unreadable), "wayEnd": "start" | "end"
    (which end of *this* way the branch leaves from), "distanceM" (untagged road in between)}``.
    """
    from .road import parse_maxspeed
    start = net.ways[wid]
    key = _road_key(start.tags)
    if key is None:
        return []
    found: Dict[int, Dict[str, Any]] = {}
    seen = {wid}
    # Each branch remembers which end of the start way it left from.
    frontier = []
    half = start.cum[-1] / 2
    for k, node in enumerate(start.node_ids):
        frontier.append((node, "start" if start.cum[k] <= half else "end", 0.0))
    while frontier:
        nxt = []
        for node, end, dist in frontier:
            for nb in net.node_ways.get(node, []):
                if nb in seen:
                    continue
                w = net.ways[nb]
                if _road_key(w.tags) != key:
                    continue
                seen.add(nb)
                mph, kind = parse_maxspeed(w.tags.get("maxspeed"))
                if kind != "missing":
                    found[nb] = {"wayId": nb, "limitMph": mph if kind == "value" else None,
                                 "wayEnd": end, "distanceM": round(dist, 1)}
                elif dist + w.cum[-1] <= max_m:
                    for n2 in w.node_ids:
                        nxt.append((n2, end, dist + w.cum[-1]))
        frontier = nxt
    return [found[k] for k in sorted(found)]


def build_segments(way_ids, net: Network, inferred: Dict[str, Any], overrides: Optional[Dict[str, Any]] = None,
                   neighbor_max_m: float = 2000, travel_forward: Optional[Dict[int, bool]] = None
                   ) -> Dict[str, Dict[str, Any]]:
    """segments.json records for the matched ways, keyed by way id (string).

    Speed limit, in order of precedence:
    1. user_confirmed: config/confirmed_zones.yaml → speed_limits (limits read from a posted sign);
    2. osm: the way's own maxspeed tag;
    3. inferred_from_neighbor: no maxspeed, and every tagged way reached along the
       same road (same name/ref and class, within ``neighbor_max_m``) has the same
       limit. Confidence is medium when tagged neighbors on BOTH sides agree, low
       when they are on one side only;
    4. inferred_from_road_class: the config/enrichment.yaml table;
    5. unknown.

    ``travel_forward`` (way id → drove it in its drawing direction) turns the way
    ends into "before" / "after" along the route; without it the sides are
    "way_start" / "way_end".
    """
    from .road import parse_maxspeed
    travel_forward = travel_forward or {}
    osm = net.osm
    overrides = {str(k): v for k, v in (overrides or {}).items()}
    restr: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
    for rid in sorted(osm.relations):
        r = osm.relations[rid]
        tags = r.get("tags", {})
        if tags.get("type") != "restriction":
            continue
        kind = next((tags[k] for k in sorted(tags) if k.startswith("restriction")), None)
        for m in r.get("members", []):
            if m.get("type") == "way":
                restr[m["ref"]].append({"relationId": rid, "restriction": kind, "role": m.get("role")})

    def side(wid: int, way_end: str) -> str:
        fwd = travel_forward.get(wid)
        if fwd is None:
            return "way_start" if way_end == "start" else "way_end"
        return ("after" if way_end == "end" else "before") if fwd else ("after" if way_end == "start" else "before")

    out = {}
    for wid in sorted(way_ids):
        w = net.ways[wid]
        rec = segment_record(osm.ways[wid], inferred_table=inferred, restrictions=restr.get(wid, []),
                             signal_nodes=control_nodes(w, osm, "traffic_signals", net.proj),
                             stop_nodes=control_nodes(w, osm, "stop", net.proj), osm_timestamp=osm.timestamp)
        rec["lengthM"] = round(w.cum[-1], 1)
        rec.update({"limitSourceWayIds": None, "neighborSides": None, "neighborNearestM": None,
                    "neighborWays": None, "neighborValuesMph": None, "overrideNote": None, "overrideSeenDate": None})
        _, kind = parse_maxspeed(w.tags.get("maxspeed"))
        ov = overrides.get(str(wid))
        confidence = None
        if ov is not None and ov.get("limit_mph") is not None:
            rec["speedLimitMph"] = float(ov["limit_mph"])
            rec["limitSource"] = "user_confirmed"
            rec["overrideNote"] = ov.get("note")
            rec["overrideSeenDate"] = str(ov["seen_date"]) if ov.get("seen_date") is not None else None
        elif kind == "missing":
            nbs = neighbor_limit(wid, net, neighbor_max_m)
            if nbs:
                for n in nbs:
                    n["side"] = side(wid, n["wayEnd"])
                rec["neighborWays"] = nbs
                rec["neighborValuesMph"] = sorted({n["limitMph"] for n in nbs if n["limitMph"] is not None})
                values = {n["limitMph"] for n in nbs}
                if len(values) == 1 and None not in values:
                    sides = sorted({n["side"] for n in nbs})
                    rec["speedLimitMph"] = nbs[0]["limitMph"]
                    rec["limitSource"] = "inferred_from_neighbor"
                    rec["limitSourceWayIds"] = [n["wayId"] for n in nbs]
                    rec["neighborSides"] = sides
                    rec["neighborNearestM"] = min(n["distanceM"] for n in nbs)
                    confidence = "medium" if len(sides) == 2 else "low"
        rec["limitConfidence"] = confidence or CONFIDENCE[rec["limitSource"]]
        out[str(wid)] = rec
    return out
