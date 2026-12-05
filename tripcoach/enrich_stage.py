# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""Stage 2: 01_raw → 02_enriched (facts about the world; no judgments about the driving).

Reuses the step-1 loader / data-quality report (trip_analysis) and the step-2
enrichment (pipeline.enrich.run.compute). Enrichment v1 fields are frozen; v1.1
only adds fields and files:

    enriched.jsonl     one line per kept GPS fix (~1 Hz): v1 fields + v1.1 fields
    segments.json      per OSM way: v1 fields + roadType
    context.json       trip-level: weather by hour, sun, schools, school zones,
                       jurisdictions crossed (likely agency / court), calibration
    sensors_1hz.jsonl  per second: driver-camera and road-camera observations
    motion_10hz.jsonl  10 Hz horizontal / longitudinal / lateral g and stillness
    data_quality.json  the step-1 report + speed_limit + weather blocks
    summary.html       map and timeline viewer
    debug/             aligned_1hz.csv, overpass.json, stop_nodes.json, boundaries.json
"""
from __future__ import annotations

import json
import math
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from pipeline.enrich.run import COLUMNS as V1_COLUMNS, compute, write_debug
from pipeline.enrich.settings import load_confirmed, load_schedules, load_settings
from trip_analysis.aligned import build_aligned, write_aligned
from trip_analysis.gps import clean_gps
from trip_analysis.loading import load_trip
from trip_analysis.report import build_report
from trip_analysis.timebase import add_t, trip_window

from . import ENRICHMENT_VERSION, jurisdiction as jur, school_zones as sz, trip_info
from .home import Home

#: OSM highway tag → plain road type.
ROAD_TYPES = {
    "motorway": "motorway", "motorway_link": "motorway",
    "trunk": "primary arterial", "trunk_link": "primary arterial",
    "primary": "primary arterial", "primary_link": "primary arterial",
    "secondary": "secondary arterial", "secondary_link": "secondary arterial",
    "tertiary": "collector", "tertiary_link": "collector",
    "unclassified": "residential", "residential": "residential", "living_street": "residential", "road": "residential",
    "service": "service", "busway": "service", "construction": "service",
}

#: enriched.jsonl v1.1 additions, in order after the v1 columns.
V11_COLUMNS = ["roadType", "lanes", "oneway", "city", "county", "jurisdiction",
               "schoolZone", "schoolZoneStatus", "schoolZoneLimitMph", "schoolZoneActive",
               "workZone", "glareLikely", "stopSignNodeId", "signalNodeId", "wayOffsetM"]

DRIVER_FIELDS = ["faceDetectedFlag", "eyesClosedFlag", "yawnFlag", "phoneInHandFlag", "seatBeltFlag",
                 "leftEyeOpenness", "rightEyeOpenness", "lowConfidenceSignals"]
ROAD_FIELDS = ["roadStatus", "leadVehicleFlag", "leadVehicleDistanceM", "leadVehicleHeadwayS", "leadVehicleTtcS",
               "cutInFlag", "laneDepartureFlag", "laneChangeFlag", "trafficLightState", "stopSignFlag",
               "pedestrianOrCyclistFlag", "trafficDensity", "trafficFlow"]
WEATHER_NOTE = ("Hourly model data at the trip midpoint: short or light rain can be missed, "
                "and conditions can differ along the route.")


def road_type(highway: Optional[str]) -> Optional[str]:
    return ROAD_TYPES.get(highway or "", "residential" if highway else None)


def _dump(path: Path, obj: Any) -> None:
    path.write_text(json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False, default=_default) + "\n")


def _default(o):
    if hasattr(o, "item"):
        return o.item()
    return str(o)


def _plain(v):
    """JSON-safe cell: numpy → python, NaN → None, text unchanged."""
    if v is None:
        return None
    if hasattr(v, "item"):
        v = v.item()
    if isinstance(v, float) and math.isnan(v):
        return None
    return v


def run(home: Home, trip_id: str, *, offline: bool = False, refresh_map: bool = False) -> Dict[str, Any]:
    """Run stage 2. Returns {"summary": str, "stats": {...}}. Raises on failure."""
    raw = home.stage_dir(trip_id, "raw")
    if not raw.is_dir():
        raise FileNotFoundError(f"trip {trip_id} has no 01_raw/ folder")
    if not (raw / "gps.jsonl").exists():
        raise ValueError("01_raw/ has no gps.jsonl: enrichment needs GPS (other sources are not supported yet)")
    out = home.stage_dir(trip_id, "enriched")
    tmp = out.with_name(out.name + ".tmp")
    if tmp.exists():
        shutil.rmtree(tmp)
    (tmp / "debug").mkdir(parents=True)

    cfg_path = home.config / "enrichment.yaml"
    cfg = load_settings(cfg_path)
    school_hours = load_schedules(home.config / "school_hours.yaml")
    confirmed = load_confirmed(home.config / "confirmed_zones.yaml")
    jrules = _yaml(home.config / "jurisdiction.yaml")

    # --- Step 1: load, time window, GPS cleaning, data quality (reused) ----------
    trip = load_trip(raw)
    window = trip_window(trip)
    outside = add_t(trip, window)
    gps = clean_gps(trip.table("gps"), window, trip.doc("safety_score"))
    report = build_report(trip, window, outside, gps)
    write_aligned(build_aligned(trip, window, gps), tmp / "debug" / "aligned_1hz.csv")

    # --- Step 2: map match, limits, schools, weather, sun (reused) ------------------
    res = compute(gps.clean, window, offline=offline, cache_override=home.cache, config_path=cfg_path,
                  schedules_path=home.config / "school_hours.yaml",
                  overrides_path=home.config / "confirmed_zones.yaml", refresh_map=refresh_map)
    if res.skipped:
        raise ValueError(f"enrichment skipped: {res.skipped}")
    report.update(res.sections())
    report["enrichmentVersion"] = ENRICHMENT_VERSION
    rows, segments = res.rows, res.segments

    # --- v1.1: road type ---------------------------------------------------------
    for seg in segments.values():
        seg["roadType"] = road_type(seg.get("roadClass"))

    # --- v1.1: city / county / likely agency and court --------------------------------
    j = jur.lookup([r["lat"] for r in rows], [r["lon"] for r in rows], home.cache, cfg, offline=offline)
    jurisdictions: Dict[str, Dict[str, Any]] = {}
    for r, city, county in zip(rows, j.city, j.county):
        key = jur.jurisdiction_key(city, county)
        r["city"], r["county"], r["jurisdiction"] = city, county, key
        if key not in jurisdictions:
            jurisdictions[key] = {**jur.likely(city, county, jrules), "fixes": 0}
        jurisdictions[key]["fixes"] += 1

    # --- v1.1: school zones -------------------------------------------------------
    zones = sz.build_zones(res.osm, res.net, res.proj, segments, cfg, school_hours, confirmed) if res.osm else {}

    # --- v1.1: weather additions --------------------------------------------------
    low_vis = float(cfg["weather"].get("low_visibility_m", 304.8))
    hours = res.wx["hours"]
    for h in hours.values():
        v = h.get("visibilityM")
        h["visibilityUnder1000ft"] = None if v is None else bool(v < low_vis)
    max_cloud = float(cfg.get("glare", {}).get("max_cloud_cover_pct", 40))

    # --- v1.1 per-point fields ------------------------------------------------------
    for r in rows:
        seg = segments.get(str(r["osmWayId"])) if r["osmWayId"] is not None else None
        r["roadType"] = seg["roadType"] if seg else None
        r["lanes"] = seg["lanes"] if seg else None
        r["oneway"] = seg["oneway"] if seg else None
        hit = None if r["stale"] else sz.point_zone(r["_x"], r["_y"], r["osmWayId"], zones)
        if hit:
            z = zones[hit[0]]
            r.update({"schoolZone": hit[0], "schoolZoneStatus": z["status"], "schoolZoneLimitMph": z["limitMph"],
                      "schoolZoneActive": sz.zone_active(r["t_ms"], z)})
        else:
            r.update({"schoolZone": None, "schoolZoneStatus": None, "schoolZoneLimitMph": None, "schoolZoneActive": None})
        r["workZone"] = True if seg and seg.get("workZone") else None          # absent unless tagged
        cloud = (hours.get(r["weatherHour"]) or {}).get("cloudCoverPct")
        g = r["glareRisk"]
        r["glareLikely"] = None if g is None or cloud is None else bool(g and cloud <= max_cloud)
        r["stopSignNodeId"] = r.get("_stopSignNodeId")
        r["signalNodeId"] = r.get("_signalNodeId")
        # Distance along the OSM way from its first node: a fixed position on the map, so the
        # same spot gets the same value on every trip (used for event locationKey).
        along = r.get("_along")
        r["wayOffsetM"] = round(along, 1) if along is not None and r["osmWayId"] is not None else None

    # --- sensors (1 Hz) and motion (10 Hz) -----------------------------------------------
    sensors = sensors_1hz(trip.table("driver"), trip.table("road"), window)
    motion = motion_10hz(trip.table("motion"), gps.fresh, cfg.get("motion", {}))

    # --- write -------------------------------------------------------------------
    with (tmp / "enriched.jsonl").open("w") as fh:
        for r in rows:
            line = {k: r[k] for k in V1_COLUMNS}
            for k in V11_COLUMNS:
                if k == "workZone" and r[k] is None:
                    continue                                         # absent unless tagged
                line[k] = r[k]
            fh.write(json.dumps(line, ensure_ascii=False, default=_default) + "\n")
    _dump(tmp / "segments.json", segments)
    _write_jsonl(tmp / "sensors_1hz.jsonl", sensors)
    _write_jsonl(tmp / "motion_10hz.jsonl", motion)
    meta = trip.doc("metadata") if isinstance(trip.doc("metadata"), dict) else {}
    tz = (school_hours.get("default") or {}).get("timezone", "America/Chicago")
    cities = sorted({c for c in j.city if c != jur.UNINCORPORATED})
    counties = sorted({c for c in j.county if c})
    info = trip_info.ensure(home, trip_id)
    context = {
        "enrichmentVersion": ENRICHMENT_VERSION,
        "tripId": meta.get("trip_id") or trip_id,
        "timezone": tz,
        "localTimeZone": info["localTimeZone"], "localTimeZoneSource": info["localTimeZoneSource"],
        "driverId": info["driverId"], "vehicleId": info["vehicleId"],
        "window": {"startMs": window.start_ms, "endMs": window.end_ms, "durationS": round(window.duration_s, 1),
                   "startLocal": _local(window.start_ms, tz), "endLocal": _local(window.end_ms, tz),
                   "notes": window.notes},
        "weather": {"source": "open-meteo", "latitude": res.wx["latitude"], "longitude": res.wx["longitude"],
                    "note": WEATHER_NOTE, "hours": hours},
        "sun": res.sun,
        "schools": res.schools,
        "schoolZones": sz.public(zones),
        "jurisdictions": jurisdictions,
        "jurisdictionSource": j.source,
        "citiesCrossed": cities,
        "unincorporatedFixes": sum(1 for c in j.city if c == jur.UNINCORPORATED),
        "countiesCrossed": counties,
        "calibration": meta.get("calibration"),
        "channels": report.get("channels_usable"),
        "dualCamera": meta.get("dual_camera"),
        "roadObjectModel": meta.get("road_object_model"),
        "heatEvents": meta.get("heat_events") or [],
        "osmDataTimestamp": res.osm.timestamp if res.osm else None,
        "failedLookups": res.failed,
    }
    _dump(tmp / "context.json", context)
    _dump(tmp / "data_quality.json", report)
    write_debug(res, tmp / "debug")
    _dump(tmp / "debug" / "boundaries.json", {
        name: [jur.simplify_ring(r) for r in shape.rings] for name, shape in j.shapes.items()})

    from .html import stage2_page
    (tmp / "summary.html").write_text(stage2_page(trip_id, rows, segments, context, report,
                                                  json.loads((tmp / "debug" / "boundaries.json").read_text())))
    # Swap in atomically: a failure above leaves the previous 02_enriched untouched.
    if out.exists():
        shutil.rmtree(out)
    tmp.rename(out)
    return {"summary": summary_line(rows, report, cities, context), "stats": {"points": len(rows)}}


def summary_line(rows, report, cities, context) -> str:
    sl = report["speed_limit"]["share_seconds_by_limit_source"]
    mapped = sl.get("osm", 0) + sl.get("user_confirmed", 0)
    zones = context["schoolZones"]
    parts = [f"Enriched {len(rows):,} points.",
             f"Limits: {mapped:.0%} map-tagged, {sl.get('inferred_from_neighbor', 0):.0%} inferred, "
             f"{sl.get('inferred_from_road_class', 0):.0%} road-class default.",
             f"{len(cities)} {'city' if len(cities) == 1 else 'cities'} crossed"
             + (f" ({', '.join(cities)})" if cities else "") + ".",
             f"{len(zones)} school zone{'s' if len(zones) != 1 else ''} on the route."]
    if context["failedLookups"]:
        parts.append(f"Failed lookups: {'; '.join(context['failedLookups'])}.")
    return " ".join(parts)


def _local(ms: Optional[int], tz: str) -> Optional[str]:
    if ms is None:
        return None
    try:
        from zoneinfo import ZoneInfo
        return datetime.fromtimestamp(ms / 1000, tz=ZoneInfo(tz)).isoformat(timespec="seconds")
    except Exception:  # noqa: BLE001
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat(timespec="seconds")


def _yaml(path: Path) -> Dict[str, Any]:
    import yaml
    if not path.exists():
        return {}
    with path.open() as fh:
        return yaml.safe_load(fh) or {}


def _write_jsonl(path: Path, rows: List[Dict[str, Any]]) -> None:
    with path.open("w") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False, default=_default) + "\n")


def sensors_1hz(driver: pd.DataFrame, road: pd.DataFrame, window) -> List[Dict[str, Any]]:
    """Per second: driver-camera and road-camera observations, exactly as logged."""
    by_sec: Dict[int, Dict[str, Any]] = {}
    for df, key, fields in ((driver, "driver", DRIVER_FIELDS), (road, "roadCam", ROAD_FIELDS)):
        if df.empty or "timestampMs" not in df.columns:
            continue
        present = [f for f in fields if f in df.columns]
        for rec in df[["timestampMs", *present]].to_dict("records"):
            sec = int(rec["timestampMs"]) // 1000 * 1000
            row = by_sec.setdefault(sec, {"t_ms": sec, "driver": None, "roadCam": None})
            row[key] = {f: _plain(rec[f]) for f in present}
    start = window.start_ms or 0
    out = []
    for sec in sorted(by_sec):
        r = by_sec[sec]
        r["t_s"] = round((sec - start) / 1000, 3)
        out.append(r)
    return out


def motion_10hz(motion: pd.DataFrame, fresh_gps: pd.DataFrame, mcfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """10 Hz horizontal g facts from the 100 Hz motion stream.

    - hG: horizontal user acceleration (gravity removed, smoothed), any direction;
    - latG: lateral g = GPS speed × yaw rate (rotation about gravity) / 9.81, signed;
    - longG: the rest of hG along the direction of travel, signed by whether GPS
      speed was rising (+) or falling (−); null when GPS speed is flat;
    - gpsAccelG: GPS speed change per second in g;
    - still: every raw sample in the 0.1 s had user acceleration and rotation
      below the "still" limits.
    """
    need = ["userAccelXG", "userAccelYG", "userAccelZG", "accelXG", "accelYG", "accelZG",
            "gyroXRadS", "gyroYRadS", "gyroZRadS"]
    if motion.empty or not all(c in motion.columns for c in need):
        return []
    hz = float(mcfg.get("output_hz", 10))
    t = motion["timestampMs"].to_numpy(dtype=float)
    ua = motion[["userAccelXG", "userAccelYG", "userAccelZG"]].apply(pd.to_numeric, errors="coerce").to_numpy()
    acc = motion[["accelXG", "accelYG", "accelZG"]].apply(pd.to_numeric, errors="coerce").to_numpy()
    rot = motion[["gyroXRadS", "gyroYRadS", "gyroZRadS"]].apply(pd.to_numeric, errors="coerce").to_numpy()
    g = acc - ua
    gn = np.linalg.norm(g, axis=1, keepdims=True)
    gu = np.divide(g, gn, out=np.zeros_like(g), where=gn > 0.5)
    along = np.sum(ua * gu, axis=1, keepdims=True)
    h = np.linalg.norm(ua - along * gu, axis=1)
    yaw = np.sum(rot * gu, axis=1)
    rate = 1000.0 / max(1.0, float(np.median(np.diff(t)))) if len(t) > 1 else 100.0
    win = max(1, int(round(float(mcfg.get("smooth_s", 0.25)) * rate)))
    hs = pd.Series(h).rolling(win, min_periods=1, center=True).mean().to_numpy()
    ys = pd.Series(yaw).rolling(win, min_periods=1, center=True).mean().to_numpy()
    still_raw = (np.linalg.norm(ua, axis=1) < float(mcfg.get("still_max_g", 0.02))) & \
                (np.linalg.norm(rot, axis=1) < float(mcfg.get("still_max_rotation_rad_s", 0.05)))

    # GPS speed (m/s) and its change, interpolated to each motion sample.
    from trip_analysis.gps import fix_speed_mph
    gp = fresh_gps.copy()
    if not gp.empty:
        gp["v"] = fix_speed_mph(gp) / 2.2369362920544
        gp = gp[gp["v"].notna()]
    if gp.empty:
        v = np.full(len(t), np.nan)
        a = np.full(len(t), np.nan)
    else:
        gt = gp["timestampMs"].to_numpy(dtype=float)
        gv = gp["v"].to_numpy(dtype=float)
        v = np.interp(t, gt, gv, left=np.nan, right=np.nan)
        if len(gt) > 1:
            dt = np.diff(gt) / 1000
            ok = (dt > 0) & (dt <= 2.5)
            mid = (gt[:-1] + gt[1:]) / 2
            acc_g = np.diff(gv) / np.where(dt > 0, dt, 1) / 9.81
            a = np.interp(t, mid[ok], acc_g[ok], left=np.nan, right=np.nan) if ok.any() else np.full(len(t), np.nan)
        else:
            a = np.full(len(t), np.nan)

    lat = v * ys / 9.81
    bins = np.floor(t / (1000 / hz)).astype(np.int64)
    df = pd.DataFrame({"bin": bins, "h": hs, "lat": lat, "yaw": ys, "a": a, "v": v, "still": still_raw})
    agg = df.groupby("bin", sort=True).agg(h=("h", "mean"), lat=("lat", "mean"), yaw=("yaw", "mean"),
                                          a=("a", "mean"), v=("v", "mean"), still=("still", "all"))
    hm, lm, am = agg["h"].to_numpy(), agg["lat"].to_numpy(), agg["a"].to_numpy()
    mag = np.sqrt(np.maximum(0.0, hm ** 2 - np.nan_to_num(lm) ** 2))
    long_g = np.where(np.isnan(am) | (np.abs(np.nan_to_num(am)) < 0.02), np.nan, np.sign(np.nan_to_num(am)) * mag)

    def r3(x):
        return None if x is None or (isinstance(x, float) and math.isnan(x)) else round(float(x), 3)
    out = []
    for b, h_, lg, la, yw, ac, vv, st in zip(agg.index, hm, long_g, lm, agg["yaw"].to_numpy(), am,
                                             agg["v"].to_numpy(), agg["still"].to_numpy()):
        out.append({"t_ms": int(b * (1000 / hz)), "hG": r3(h_), "longG": r3(lg), "latG": r3(la),
                    "yawRateRadS": r3(yw), "gpsAccelG": r3(ac),
                    "speedMph": None if math.isnan(vv) else round(float(vv) * 2.2369362920544, 2),
                    "still": bool(st)})
    return out
