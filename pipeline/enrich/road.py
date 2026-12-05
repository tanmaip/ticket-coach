# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""OSM tags → road segment records (one per way)."""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

KMH_TO_MPH = 0.621371192
KNOTS_TO_MPH = 1.150779448

_NUM_UNIT = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(mph|km/h|kmh|kph|knots)?\s*$", re.IGNORECASE)


def parse_maxspeed(raw: Optional[str]) -> Tuple[Optional[float], str]:
    """Parse an OSM ``maxspeed`` value into mph.

    Returns ``(mph, kind)`` where kind is one of:
    - ``"value"``: a number (``"45 mph"``, ``"70 km/h"``, or a bare ``"45"``,
      which is km/h by OSM convention and is converted);
    - ``"none"``: ``maxspeed=none`` (no limit posted), mph is None;
    - ``"missing"``: no tag;
    - ``"unparsed"``: anything else (``"signals"``, ``"US:urban"``, ``"50;30"``...),
      mph is None. Nothing is guessed for these.
    """
    if raw is None or str(raw).strip() == "":
        return None, "missing"
    s = str(raw).strip()
    if s.lower() == "none":
        return None, "none"
    m = _NUM_UNIT.match(s)
    if not m:
        return None, "unparsed"
    v = float(m.group(1))
    unit = (m.group(2) or "km/h").lower()
    if unit == "mph":
        mph = v
    elif unit == "knots":
        mph = v * KNOTS_TO_MPH
    else:
        mph = v * KMH_TO_MPH
    return round(mph, 1), "value"


def oneway_value(tags: Dict[str, str]) -> Any:
    """True, False or "reverse" (oneway=-1). Motorways and roundabouts are one-way by OSM default."""
    v = str(tags.get("oneway", "")).lower()
    if v in ("yes", "true", "1"):
        return True
    if v in ("-1", "reverse"):
        return "reverse"
    if v in ("no", "false", "0"):
        return False
    if tags.get("highway") in ("motorway",) or tags.get("junction") in ("roundabout", "circular"):
        return True
    return False


def lanes_value(tags: Dict[str, str]) -> Optional[int]:
    try:
        return int(str(tags.get("lanes", "")).split(";")[0])
    except ValueError:
        return None


def segment_record(way: Dict[str, Any], *, inferred_table: Dict[str, Optional[float]],
                   restrictions: List[Dict[str, Any]], signal_nodes: List[Dict[str, Any]],
                   stop_nodes: List[Dict[str, Any]], osm_timestamp: Optional[str]) -> Dict[str, Any]:
    """Build the segments.json record for one OSM way."""
    tags = way.get("tags", {})
    hw = tags.get("highway")
    mph, kind = parse_maxspeed(tags.get("maxspeed"))
    if kind == "value":
        limit, source = mph, "osm"
    elif kind == "none":
        limit, source = None, "osm"            # tagged as "no limit"; not inferred
    elif kind == "missing" and inferred_table.get(hw) is not None:
        limit, source = float(inferred_table[hw]), "inferred_from_road_class"
    else:
        limit, source = None, "unknown"
    oneway = oneway_value(tags)
    divided = str(tags.get("dual_carriageway", "")).lower() == "yes" or (
        oneway is not False and hw in ("motorway", "trunk"))
    work = hw == "construction" or "construction" in tags or "construction:highway" in tags
    return {
        "osmWayId": way["id"],
        "roadName": tags.get("name") or tags.get("ref"),
        "roadClass": hw,
        "speedLimitMph": limit,
        "limitSource": source,
        "maxspeedRaw": tags.get("maxspeed"),
        "maxspeedConditional": tags.get("maxspeed:conditional"),   # stored, not applied in this step
        "oneway": oneway,
        "lanes": lanes_value(tags),
        "dividedHighway": bool(divided),
        "turnRestrictions": restrictions,
        "signalNodes": signal_nodes,
        "stopNodes": stop_nodes,
        "workZone": bool(work),
        "source": "osm",
        "osmDataTimestamp": osm_timestamp,
    }
