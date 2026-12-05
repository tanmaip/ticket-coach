# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""The data-quality report (data_quality.json) and the channel usability rules."""
from __future__ import annotations

import math
from typing import Any, Callable, Dict, List, Optional

import numpy as np
import pandas as pd

import config
from .gps import GpsResult, gaps, gps_gaps_by_motion
from .loading import Trip
from .timebase import TripWindow
from .values import numeric, real_mask, value_breakdown

# Column names in the app's JSON Lines files (camelCase), with snake_case fallbacks.
DRIVER_FIELDS = {
    "face_detected": ["faceDetectedFlag", "face_detected_flag"],
    "phone_in_hand": ["phoneInHandFlag", "phone_in_hand_flag"],
    "seat_belt": ["seatBeltFlag", "seat_belt_flag"],
    "hands_on_wheel": ["handsOnWheelFlag", "hands_on_wheel_flag"],
    "left_eye_openness": ["leftEyeOpenness", "left_eye_openness"],
    "right_eye_openness": ["rightEyeOpenness", "right_eye_openness"],
    "eyes_closed": ["eyesClosedFlag", "eyes_closed_flag"],
    "blink_count": ["blinkCount", "blink_count"],
    "yawn": ["yawnFlag", "yawn_flag"],
}
EYE_FIELDS = ["left_eye_openness", "right_eye_openness", "eyes_closed", "blink_count"]
NON_VALUE_COLUMNS = {"tripId", "trip_id", "time", "timestampMs", "timestamp_ms", "t"}

# Calibration keys in metadata.json (snake_case) per channel.
CALIBRATION_KEYS = {"face": "face", "hands_on_wheel": "hands", "phone_in_hand": "phone_in_hand", "seat_belt": "seat_belt"}


def col(df: pd.DataFrame, names: List[str]) -> Optional[pd.Series]:
    """The first of ``names`` present in ``df``, else ``None``."""
    for n in names:
        if n in df.columns:
            return df[n]
    return None


def coverage(df: pd.DataFrame, mask: Optional[pd.Series], duration_s: float) -> float:
    """Share of trip seconds that have at least one row where ``mask`` is true.

    Rows outside the trip window do not count. 0 when there is no data.
    """
    if df.empty or mask is None or "t" not in df.columns or duration_s <= 0:
        return 0.0
    t = df.loc[mask.astype(bool), "t"]
    t = t[(t >= 0) & (t < duration_s)]
    seconds = int(math.ceil(duration_s))
    return round(min(1.0, t.floordiv(1).nunique() / seconds), 4)


def _pct(x: float) -> str:
    return f"{x * 100:.0f}%"


def _safe(section: str, errors: List[str], fn: Callable[[], Any]) -> Any:
    """Run one report section; on failure, record the error and return a stub."""
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 - every section must be isolated
        errors.append(f"{section}: {type(exc).__name__}: {exc}")
        return {"error": f"{type(exc).__name__}: {exc}"}


def build_report(trip: Trip, window: TripWindow, outside: Dict[str, int], gps: GpsResult) -> Dict[str, Any]:
    """Assemble the whole data-quality report as a JSON-ready dict."""
    errors: List[str] = []
    dur = window.duration_s
    rep: Dict[str, Any] = {
        "trip_folder": str(trip.folder),
        "trip_id": (trip.doc("metadata") or {}).get("trip_id") if isinstance(trip.doc("metadata"), dict) else None,
        "trip_window": {
            "start_ms": window.start_ms, "end_ms": window.end_ms,
            "start_source": window.start_source, "end_source": window.end_source,
            "duration_s": round(dur, 1), "notes": window.notes,
        },
        "thresholds": {
            "gps_max_accuracy_m": config.GPS_MAX_ACCURACY_M, "gps_gap_s": config.GPS_GAP_S,
            "motion_gap_s": config.MOTION_GAP_S, "usable_min_share": config.USABLE_MIN_SHARE,
            "gps_carry_forward_s": config.GPS_CARRY_FORWARD_S,
        },
    }

    def files_section():
        out = {}
        for name, st in trip.status.items():
            d = st.as_dict()
            d["rows_outside_trip_window"] = outside.get(name, 0)
            df = trip.tables.get(name)
            if df is not None and not df.empty:
                d["rows_before_start"] = df.attrs.get("rows_before_start", 0)
                d["rows_after_end"] = df.attrs.get("rows_after_end", 0)
            out[name] = d
        return out
    rep["files"] = _safe("files", errors, files_section)

    rep["gps"] = _safe("gps", errors, lambda: gps_section(trip, window, gps))
    rep["motion"] = _safe("motion", errors, lambda: motion_section(trip, window))
    rep["driver"] = _safe("driver", errors, lambda: driver_section(trip))
    rep["road"] = _safe("road", errors, lambda: road_section(trip))
    rep["phone_health"] = _safe("phone_health", errors, lambda: phone_health_section(trip))
    rep["calibration"] = _safe("calibration", errors, lambda: calibration_section(trip))
    rep["channels_usable"] = _safe("channels_usable", errors,
                                   lambda: channels_section(trip, window, gps, rep.get("calibration", {})))
    rep["errors"] = errors
    # Filled in by enrichment (trip_analysis.analyze(..., enrich=True)).
    rep["speed_limit"] = {"status": "not_enriched", "note": "run with enrichment (tripcoach enrich)"}
    rep["weather"] = {"status": "not_enriched", "note": "run with enrichment (tripcoach enrich)"}
    rep["problems"] = _safe("problems", errors, lambda: rank_problems(trip, rep, gps))
    return rep


def gps_section(trip: Trip, window: TripWindow, g: GpsResult) -> Dict[str, Any]:
    raw = trip.table("gps")
    acc_all = numeric(raw["horizontalAccuracyM"]) if "horizontalAccuracyM" in raw.columns else pd.Series(dtype=float)
    acc_kept = g.clean["horizontalAccuracyM"] if not g.clean.empty else pd.Series(dtype=float)
    by_motion = gps_gaps_by_motion(g.fresh, 0.0, window.duration_s, config.GPS_GAP_S, config.GAP_MOVING_MPH)
    out = {
        "total_fixes": g.total_fixes,
        "kept_fixes": int(len(g.clean)),
        "dropped_fixes": g.dropped,
        "dropped_total": int(sum(g.dropped.values())),
        # Kept: position is good, speed is not (null or negative). Not dropped any more.
        "kept_invalid_speed": g.kept_invalid_speed,
        "kept_invalid_speed_with_position_speed": g.position_speed_filled,
        "horizontal_accuracy_m": {
            "median_all": _r(acc_all.median()), "worst_all": _r(acc_all.max()),
            "median_kept": _r(acc_kept.median()), "worst_kept": _r(acc_kept.max()),
        },
        "gaps_longer_than_s": config.GPS_GAP_S,
        "stale_fixes": g.stale,
        "no_fix_gaps_while_moving": by_motion["moving"],
        "no_fix_gaps_while_stationary": by_motion["stationary"],
        "no_fix_gaps_speed_unknown": by_motion["unknown"],
        "no_fix_gaps": gaps(g.fresh["t"], 0.0, window.duration_s, config.GPS_GAP_S) if not g.fresh.empty
        else {"count": 1 if window.duration_s > config.GPS_GAP_S else 0,
              "total_seconds": round(window.duration_s, 1), "longest_seconds": round(window.duration_s, 1)},
        "distance_m": round(g.distance_m, 1),
        "app_total_distance_driven_m": g.app_distance_m,
    }
    if g.app_distance_m:
        diff = g.distance_m - g.app_distance_m
        out["distance_difference_m"] = round(diff, 1)
        out["distance_difference_share"] = round(diff / g.app_distance_m, 4)
    return out


def motion_section(trip: Trip, window: TripWindow) -> Dict[str, Any]:
    m = trip.table("motion")
    if m.empty:
        return {"rows": 0, "note": trip.status["motion"].error}
    t = m["t"].sort_values()
    spacing = t.diff().dropna()
    med = float(spacing.median()) if len(spacing) else float("nan")
    return {
        "rows": int(len(m)),
        "median_spacing_s": _r(med, 4),
        "sample_rate_hz": _r(1 / med if med and med > 0 else float("nan"), 1),
        "gaps_longer_than_s": config.MOTION_GAP_S,
        "gaps": gaps(t, 0.0, window.duration_s, config.MOTION_GAP_S),
    }


def driver_section(trip: Trip) -> Dict[str, Any]:
    d = trip.table("driver")
    if d.empty:
        return {"rows": 0, "note": trip.status["driver"].error}
    face = col(d, DRIVER_FIELDS["face_detected"])
    face_share = float((numeric(face) == 1).mean()) if face is not None else None
    fields = {}
    for key in ["phone_in_hand", "seat_belt", "hands_on_wheel", *EYE_FIELDS]:
        s = col(d, DRIVER_FIELDS[key])
        fields[key] = value_breakdown(s) if s is not None else {"rows": 0, "note": "column missing"}
    return {"rows": int(len(d)), "face_detected_share": _r(face_share, 4), "fields": fields}


def road_section(trip: Trip) -> Dict[str, Any]:
    r = trip.table("road")
    if r.empty:
        return {"rows": 0, "note": trip.status["road"].error}
    status = r["roadStatus"] if "roadStatus" in r.columns else pd.Series(["unknown"] * len(r))
    counts = status.astype(str).value_counts(normalize=True).round(4).to_dict()
    fields = {c: _r(float(real_mask(r[c]).mean()), 4) for c in r.columns
              if c not in NON_VALUE_COLUMNS and c != "roadStatus"}
    return {
        "rows": int(len(r)),
        "status_share": counts,
        "active_share": _r(float((status == config.ROAD_ACTIVE_STATUS).mean()), 4),
        "dropped_heat_share": _r(float((status == "dropped_heat").mean()), 4),
        "field_real_share": fields,
    }


def phone_health_section(trip: Trip) -> Dict[str, Any]:
    ph = trip.table("phone_health")
    meta = trip.doc("metadata") if isinstance(trip.doc("metadata"), dict) else {}
    out: Dict[str, Any] = {"rows": int(len(ph))}
    if not ph.empty:
        if "thermalState" in ph.columns:
            out["thermal_state_counts"] = {str(k): int(v) for k, v in ph["thermalState"].value_counts().items()}
        if "batteryLevel" in ph.columns:
            b = numeric(ph["batteryLevel"]).dropna()
            out["battery_start"] = _r(b.iloc[0], 3) if len(b) else None
            out["battery_end"] = _r(b.iloc[-1], 3) if len(b) else None
        if "event" in ph.columns:
            ev = ph["event"].astype(str)
            out["event_counts"] = {str(k): int(v) for k, v in ev.value_counts().items()}
    out["heat_events"] = meta.get("heat_events", []) if isinstance(meta, dict) else []
    out["ended_early_reason"] = meta.get("ended_early_reason") if isinstance(meta, dict) else None
    return out


def calibration_section(trip: Trip) -> Dict[str, Any]:
    meta = trip.doc("metadata")
    cal = meta.get("calibration") if isinstance(meta, dict) else None
    if not isinstance(cal, dict):
        return {"ran": False, "note": "no calibration block in metadata.json",
                **{k: "unknown" for k in ["face", "hands", "phone_in_hand", "seat_belt"]}}
    out: Dict[str, Any] = {"ran": bool(cal.get("ran", False))}
    for k in ["face", "hands", "phone_in_hand", "seat_belt"]:
        v = cal.get(k)
        out[k] = v.get("status", "unknown") if isinstance(v, dict) else "unknown"
        if isinstance(v, dict) and v.get("detail"):
            out[f"{k}_detail"] = v["detail"]
    return out


def channels_section(trip: Trip, window: TripWindow, g: GpsResult, cal: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Usable = real values for ≥ USABLE_MIN_SHARE of the trip, and calibration passed where it applies."""
    dur = window.duration_s
    d, r, m = trip.table("driver"), trip.table("road"), trip.table("motion")
    out = []

    def add(name: str, share: float, source: str, calib_key: Optional[str] = None, why_missing: Optional[str] = None):
        calib = cal.get(CALIBRATION_KEYS[calib_key]) if calib_key else None
        cal_ok = calib_key is None or calib == config.CALIBRATION_PASSED
        enough = share >= config.USABLE_MIN_SHARE
        usable = bool(enough and cal_ok)
        if why_missing and share == 0:
            reason = why_missing
        elif not cal_ok:
            reason = f"calibration {calib}" + (f"; real values for {_pct(share)} of the trip" if share else "")
        elif not enough:
            reason = f"real values for only {_pct(share)} of the trip (need {_pct(config.USABLE_MIN_SHARE)})"
        else:
            reason = f"real values for {_pct(share)} of the trip" + ("; calibration passed" if calib_key else "")
        out.append({"channel": name, "usable": usable, "reason": reason, "coverage": share,
                    "source": source, **({"calibration": calib} if calib_key else {})})

    def missing_note(name: str) -> Optional[str]:
        st = trip.status.get(name)
        return f"{name}.jsonl: {st.error}" if st is not None and st.error and trip.table(name).empty else None

    gps_share = coverage(g.fresh, pd.Series(True, index=g.fresh.index), dur) if not g.fresh.empty else 0.0
    add("gps", gps_share, "gps.jsonl (cleaned fixes)",
        why_missing=missing_note("gps") or ("no GPS fix passed cleaning" if g.total_fixes else None))
    add("motion", coverage(m, pd.Series(True, index=m.index), dur), "motion.jsonl", why_missing=missing_note("motion"))

    def driver_cov(key: str) -> float:
        s = col(d, DRIVER_FIELDS[key]) if not d.empty else None
        return coverage(d, real_mask(s), dur) if s is not None else 0.0
    dm = missing_note("driver")
    add("face", driver_cov("left_eye_openness"), "driver.jsonl leftEyeOpenness", "face", dm)
    add("phone_in_hand", driver_cov("phone_in_hand"), "driver.jsonl phoneInHandFlag", "phone_in_hand", dm)
    add("seat_belt", driver_cov("seat_belt"), "driver.jsonl seatBeltFlag", "seat_belt", dm)
    add("hands_on_wheel", driver_cov("hands_on_wheel"), "driver.jsonl handsOnWheelFlag", "hands_on_wheel", dm)

    road_share = 0.0
    road_why = missing_note("road")
    if not r.empty and "roadStatus" in r.columns:
        # Active = status ok AND frames actually analysed that second (the app keeps
        # status "ok" while iOS has paused the camera, e.g. app not on screen).
        active = r["roadStatus"] == config.ROAD_ACTIVE_STATUS
        if "roadFrameCount" in r.columns:
            active = active & (numeric(r["roadFrameCount"]).fillna(0) > 0)
        road_share = coverage(r, active, dur)
        if road_share == 0 and not active.any() and (r["roadStatus"] == config.ROAD_ACTIVE_STATUS).any():
            road_why = "roadStatus ok but no road frames were analysed (camera paused?)"
        elif road_share == 0:
            top = r["roadStatus"].astype(str).value_counts().idxmax()
            road_why = f"road camera never active (roadStatus {top} for {_pct(float((r['roadStatus'] == top).mean()))} of rows)"
    add("road_camera", road_share, "road.jsonl roadStatus == ok and roadFrameCount > 0", why_missing=road_why)
    return out


def rank_problems(trip: Trip, rep: Dict[str, Any], g: GpsResult) -> List[Dict[str, Any]]:
    """All data problems found, most severe first (severity is a rough 0–3 score)."""
    probs: List[Dict[str, Any]] = []
    dur = rep["trip_window"]["duration_s"] or 0

    def add(sev: float, text: str):
        probs.append({"severity": round(sev, 2), "problem": text})

    for e in rep.get("errors", []):
        add(3.0, f"analysis error: {e}")
    for note in rep["trip_window"]["notes"]:
        add(2.0, note)
    # Missing/empty stream files show up through their unusable channels instead.
    channel_files = {"gps", "motion", "driver", "road"}
    for name, st in trip.status.items():
        if name in channel_files and st.error and (not st.exists or st.empty):
            continue
        if st.error and (not st.exists or st.empty):
            sev = {"metadata": 2.9, "gps": 2.9, "motion": 2.4, "driver": 2.4, "road": 1.6,
                   "phone_health": 1.6, "safety_score": 1.2, "safety_events": 1.0}.get(name, 0.5)
            add(sev, f"{name}: {st.error}")
        elif st.bad_lines:
            add(1.2, f"{name}: {st.bad_lines} unreadable lines skipped")
    for ch in rep.get("channels_usable", []) if isinstance(rep.get("channels_usable"), list) else []:
        if not ch["usable"]:
            add(2.0 + (1 - ch["coverage"]) * 0.8, f"{ch['channel']} unusable: {ch['reason']}")
    for name, n in ((k, v.get("rows_outside_trip_window", 0)) for k, v in rep.get("files", {}).items() if isinstance(v, dict)):
        rows = trip.status[name].rows or 1
        if n:
            add(1.0 + min(1.0, n / rows), f"{name}: {n} rows outside the trip window")
    gq = rep.get("gps", {})
    if g.total_fixes:
        share = sum(g.dropped.values()) / g.total_fixes
        if share > 0.1:
            add(1.3 + share, f"gps: {_pct(share)} of fixes dropped ({', '.join(f'{k} {v}' for k, v in g.dropped.items() if v)})")
    # Only gaps while moving are a problem; a parked phone without a fix loses nothing.
    nf = gq.get("no_fix_gaps_while_moving", {}) if isinstance(gq, dict) else {}
    if dur and nf.get("count", 0) and nf.get("total_seconds", 0) > 0.02 * dur:
        add(1.4 + nf["total_seconds"] / dur, f"gps: {nf['total_seconds']:.0f} s without a fix while moving, in {nf['count']} gaps "
                                             f"(longest {nf['longest_seconds']:.0f} s)")
    if isinstance(gq, dict) and gq.get("stale_fixes", 0) > 0.1 * max(1, gq.get("kept_fixes", 1)):
        add(1.3, f"gps: {gq['stale_fixes']} stale (repeated) fixes")
    if isinstance(gq, dict) and abs(gq.get("distance_difference_share", 0) or 0) > config.DISTANCE_MISMATCH_SHARE:
        add(1.8, f"gps distance {gq['distance_m']:.0f} m vs app {gq['app_total_distance_driven_m']:.0f} m "
                 f"({gq['distance_difference_share'] * 100:+.0f}%)")
    mq = rep.get("motion", {})
    if isinstance(mq, dict) and dur and mq.get("gaps", {}).get("total_seconds", 0) > 0.05 * dur:
        add(1.4, f"motion: {mq['gaps']['total_seconds']:.0f} s of gaps longer than {config.MOTION_GAP_S} s")
    for ev in (rep.get("phone_health", {}) or {}).get("heat_events", []) or []:
        action = ev.get("action", "") if isinstance(ev, dict) else str(ev)
        sev = {"trip_ended_heat": 2.8, "cameras_off_heat": 2.3, "road_dropped_heat": 1.7}.get(action)
        if sev:
            add(sev, f"heat: {action} at {ev.get('time', '?')} ({ev.get('thermal_state', '?')})")
    probs.sort(key=lambda p: -p["severity"])
    return probs


def _r(v: Any, digits: int = 2) -> Any:
    """Round floats for the report; NaN/None become None (JSON null)."""
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return v
    return None if math.isnan(f) else round(f, digits)
