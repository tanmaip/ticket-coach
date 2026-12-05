# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""Hourly weather from Open-Meteo at the trip midpoint.

- Trips older than ``archive_min_age_days`` use the historical archive
  (ERA5 reanalysis; it lags a few days). Newer trips use the forecast
  endpoint with past dates. Which one was used is recorded per hour.
- Fields an endpoint does not offer are null, with the reason recorded.
- Cache: one file per rounded position and UTC hour, so a re-run (and
  ``--offline``) gives the same values whatever today's date is.
"""
from __future__ import annotations

import json
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from .http import OfflineCacheMiss, cached_json

#: Our field name → (Open-Meteo variable, unit label).
FIELDS = {
    "temperatureC": ("temperature_2m", "°C"),
    "precipitationMm": ("precipitation", "mm"),
    "visibilityM": ("visibility", "m"),
    "cloudCoverPct": ("cloud_cover", "%"),
    "weatherCode": ("weather_code", "WMO code"),
    "windSpeedKmh": ("wind_speed_10m", "km/h"),
}

#: Variables each endpoint is asked for. The archive (ERA5) has no visibility;
#: asking for it would fail the whole request, so it is left out and recorded as null.
ENDPOINT_VARIABLES = {
    "forecast": [v for v, _ in FIELDS.values()],
    "archive": ["temperature_2m", "precipitation", "cloud_cover", "weather_code", "wind_speed_10m"],
}

#: WMO weather interpretation codes (as documented by Open-Meteo).
WMO = {
    0: "clear sky", 1: "mainly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "depositing rime fog",
    51: "light drizzle", 53: "moderate drizzle", 55: "dense drizzle", 56: "light freezing drizzle",
    57: "dense freezing drizzle", 61: "slight rain", 63: "moderate rain", 65: "heavy rain",
    66: "light freezing rain", 67: "heavy freezing rain", 71: "slight snow", 73: "moderate snow",
    75: "heavy snow", 77: "snow grains", 80: "slight rain showers", 81: "moderate rain showers",
    82: "violent rain showers", 85: "slight snow showers", 86: "heavy snow showers", 95: "thunderstorm",
    96: "thunderstorm with slight hail", 99: "thunderstorm with heavy hail",
}


def hour_key(t_ms: int) -> str:
    """UTC hour label, e.g. 2026-12-01T17:00Z."""
    return datetime.fromtimestamp(t_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:00Z")


def _round(v: float, step: float) -> float:
    return round(round(v / step) * step, 4)


def weather_for_trip(hours: List[str], lat: float, lon: float, *, cache: Path, offline: bool,
                     cfg: Dict[str, Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    """weather.json content: one record per UTC hour in ``hours``.

    Returns {"hours": {...}, "failed": [...]} where failed lists lookups that
    could not be made (online failures only; offline misses raise).
    """
    w = cfg["weather"]
    rlat, rlon = _round(lat, float(w["round_deg"])), _round(lon, float(w["round_deg"]))
    base = cache / "weather" / f"{rlat:.4f}_{rlon:.4f}"
    out: Dict[str, Any] = {}
    failed: List[str] = []
    missing_days = sorted({h[:10] for h in hours if not (base / f"{h[:13]}.json").exists()})
    if missing_days and offline:
        raise OfflineCacheMiss(f"--offline: weather for {rlat},{rlon} on {', '.join(missing_days)} is not in the "
                               f"cache ({base}). Run once without --offline to fetch it.")
    now = now or datetime.now(timezone.utc)
    for day in missing_days:
        age_days = (now.date() - datetime.fromisoformat(day).date()).days
        endpoint = "archive" if age_days > int(w["archive_min_age_days"]) else "forecast"
        url = w["archive_url"] if endpoint == "archive" else w["forecast_url"]
        params = {"latitude": rlat, "longitude": rlon, "start_date": day, "end_date": day, "timezone": "GMT",
                  "hourly": ",".join(ENDPOINT_VARIABLES[endpoint])}
        full = f"{url}?{urllib.parse.urlencode(params)}"
        raw_path = base / f"raw_{endpoint}_{day}.json"
        try:
            doc = cached_json(raw_path, offline=False, what="weather", url=full, data=None, http_cfg=cfg["http"])
        except Exception as e:  # noqa: BLE001 - recorded, not fatal
            failed.append(f"weather {day}: {e}")
            continue
        _split_hours(doc, endpoint, base, rlat, rlon)
    for h in hours:
        p = base / f"{h[:13]}.json"
        if p.exists():
            out[h] = json.loads(p.read_text())
        else:
            out[h] = {"hourUtc": h, "source": "open-meteo", "endpoint": None,
                      **{k: None for k in FIELDS}, "weatherDescription": None,
                      "nullReasons": {k: "lookup failed" for k in FIELDS}}
    return {"hours": out, "failed": failed, "latitude": rlat, "longitude": rlon}


def _split_hours(doc: Dict[str, Any], endpoint: str, base: Path, rlat: float, rlon: float) -> None:
    """Write one cache file per hour from an Open-Meteo hourly response."""
    hourly = doc.get("hourly") or {}
    times = hourly.get("time") or []
    for i, t in enumerate(times):
        key = t[:13] + ":00Z"
        rec: Dict[str, Any] = {"hourUtc": key, "source": "open-meteo", "endpoint": endpoint,
                               "latitude": rlat, "longitude": rlon}
        reasons = {}
        for ours, (var, unit) in FIELDS.items():
            arr = hourly.get(var)
            if arr is None:
                rec[ours] = None
                reasons[ours] = f"not offered by the {endpoint} endpoint"
            elif i >= len(arr) or arr[i] is None:
                rec[ours] = None
                reasons[ours] = f"{endpoint} endpoint returned null for this hour"
            else:
                rec[ours] = arr[i]
        code = rec.get("weatherCode")
        rec["weatherDescription"] = WMO.get(int(code)) if isinstance(code, (int, float)) else None
        rec["nullReasons"] = reasons
        base.mkdir(parents=True, exist_ok=True)
        (base / f"{t[:13]}.json").write_text(json.dumps(rec, sort_keys=True))
