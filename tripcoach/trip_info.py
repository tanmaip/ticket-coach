# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""trips/<trip_id>/trip.json: trip-level facts that do not depend on any stage.

    {"tripId", "driverId", "vehicleId", "localTimeZone", "localTimeZoneSource"}

- driverId / vehicleId come from config/profile.yaml (defaults "me" and "car1").
- localTimeZone is the IANA time zone of the trip's first GPS point
  (01_raw/gps.jsonl), looked up offline with timezonefinder. Without a usable
  GPS point it falls back to the configured default (config/school_hours.yaml),
  and localTimeZoneSource says so.

Written by `tripcoach import`; `tripcoach enrich` writes it if it is missing.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import yaml

from .home import Home

DEFAULT_DRIVER, DEFAULT_VEHICLE = "me", "car1"


def _yaml(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text()) or {}


def first_gps_point(raw: Path) -> Optional[Tuple[float, float]]:
    """(lat, lon) of the first row in gps.jsonl with real coordinates."""
    p = raw / "gps.jsonl"
    if not p.exists():
        return None
    with p.open() as fh:
        for line in fh:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            lat, lon = r.get("latitude"), r.get("longitude")
            if isinstance(lat, (int, float)) and isinstance(lon, (int, float)) and (lat, lon) != (0, 0) \
                    and -90 <= lat <= 90 and -180 <= lon <= 180:
                return float(lat), float(lon)
    return None


def time_zone_at(lat: float, lon: float) -> Optional[str]:
    from timezonefinder import TimezoneFinder
    return TimezoneFinder().timezone_at(lng=lon, lat=lat)


def build(home: Home, trip_id: str) -> Dict[str, Any]:
    profile = _yaml(home.config / "profile.yaml")
    fallback = (_yaml(home.config / "school_hours.yaml").get("default") or {}).get("timezone", "America/Chicago")
    pt = first_gps_point(home.stage_dir(trip_id, "raw"))
    tz = time_zone_at(*pt) if pt else None
    return {"tripId": trip_id,
            "driverId": str(profile.get("driver_id") or DEFAULT_DRIVER),
            "vehicleId": str(profile.get("vehicle_id") or DEFAULT_VEHICLE),
            "localTimeZone": tz or fallback,
            "localTimeZoneSource": "first GPS point" if tz else
                                   "config default (config/school_hours.yaml): no usable GPS point"}


def path(home: Home, trip_id: str) -> Path:
    return home.trip(trip_id) / "trip.json"


def write(home: Home, trip_id: str) -> Dict[str, Any]:
    info = build(home, trip_id)
    path(home, trip_id).write_text(json.dumps(info, indent=2) + "\n")
    return info


def ensure(home: Home, trip_id: str) -> Dict[str, Any]:
    """trip.json, written now if it does not exist yet (trips imported before v0.1.0)."""
    p = path(home, trip_id)
    if p.exists():
        try:
            info = json.loads(p.read_text())
            if all(k in info for k in ("driverId", "vehicleId", "localTimeZone")):
                return info
        except ValueError:
            pass
    return write(home, trip_id)
