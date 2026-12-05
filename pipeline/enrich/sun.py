# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""Sun position once per minute (astral, NOAA solar equations), headlights and glare.

astral is used because it is small, pure Python, accurate to well under 0.1°
for this purpose, and also gives sunrise / sunset times for the headlight rule.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from importlib.metadata import version
from typing import Any, Dict, List, Optional

from astral import Observer
from astral.sun import azimuth, elevation, sunrise, sunset

from .geo import angle_diff


def minute_key(t_ms: int) -> str:
    """UTC minute label, e.g. 2026-12-01T17:46Z."""
    return datetime.fromtimestamp(t_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%MZ")


def _events(obs: Observer, around: datetime, elev_deg: float) -> List[tuple]:
    """Sunrise/sunset events for the day before, of and after ``around`` (UTC)."""
    ev = []
    for k in (-1, 0, 1):
        d = (around + timedelta(days=k)).date()
        for name, fn in (("sunrise", sunrise), ("sunset", sunset)):
            try:
                # astral uses the sun's centre at -0.833° (refraction + radius) by default.
                ev.append((fn(obs, d, tzinfo=timezone.utc), name))
            except ValueError:
                pass                                   # no sunrise/sunset that day (polar)
    return sorted(ev)


def headlights_required(t: datetime, obs: Observer, elev: float, cfg: Dict[str, Any]) -> bool:
    """True from ``headlights_buffer_min`` after sunset until the same before sunrise."""
    buf = timedelta(minutes=float(cfg["headlights_buffer_min"]))
    ev = _events(obs, t, float(cfg["sunrise_sunset_elevation_deg"]))
    last_set = max((e for e, n in ev if n == "sunset" and e <= t), default=None)
    if last_set is None:
        return elev < float(cfg["sunrise_sunset_elevation_deg"])
    next_rise = min((e for e, n in ev if n == "sunrise" and e > last_set), default=None)
    if next_rise is None:
        return elev < float(cfg["sunrise_sunset_elevation_deg"])
    return last_set + buf <= t <= next_rise - buf


def sun_for_trip(minutes: List[str], lat: float, lon: float, cfg: Dict[str, Any]) -> Dict[str, Any]:
    """sun.json content: one record per UTC minute (computed at the start of the minute)."""
    s = cfg["sun"]
    obs = Observer(latitude=lat, longitude=lon)
    src = f"astral {version('astral')} (NOAA solar equations)"
    out = {}
    for m in minutes:
        t = datetime.strptime(m, "%Y-%m-%dT%H:%MZ").replace(tzinfo=timezone.utc)
        el = float(elevation(obs, t))
        az = float(azimuth(obs, t))
        out[m] = {"minuteUtc": m, "elevationDeg": round(el, 2), "azimuthDeg": round(az, 2),
                  "headlightsRequired": headlights_required(t, obs, el, s), "source": src,
                  "latitude": round(lat, 3), "longitude": round(lon, 3)}
    return out


def glare_risk(sun_rec: Optional[Dict[str, Any]], course: Optional[float], course_ok: bool,
               cfg: Dict[str, Any]) -> Optional[bool]:
    """Low sun ahead: elevation in [min, max] and azimuth within the limit of the course.
    None when the course is unreliable or there is no sun record."""
    if sun_rec is None or not course_ok or course is None:
        return None
    s = cfg["sun"]
    el = sun_rec["elevationDeg"]
    return bool(float(s["glare_min_elevation_deg"]) <= el <= float(s["glare_max_elevation_deg"])
                and angle_diff(sun_rec["azimuthDeg"], course) <= float(s["glare_max_azimuth_diff_deg"]))
