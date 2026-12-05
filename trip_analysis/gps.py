# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""GPS cleaning and distance."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Optional

import numpy as np
import pandas as pd

import config
from .timebase import TripWindow
from .values import numeric


@dataclass
class GpsResult:
    """Cleaned fixes plus what was dropped and why."""

    clean: pd.DataFrame
    total_fixes: int = 0
    dropped: Dict[str, int] = field(default_factory=dict)
    kept_invalid_speed: int = 0
    position_speed_filled: int = 0
    stale: int = 0

    @property
    def fresh(self) -> pd.DataFrame:
        """Kept fixes that are not stale (used for distance, gaps, coverage, alignment, snapping)."""
        if self.clean.empty or "stale" not in self.clean.columns:
            return self.clean
        return self.clean.loc[~self.clean["stale"]].reset_index(drop=True)
    distance_m: float = 0.0
    app_distance_m: Optional[float] = None


def haversine_m(lat1, lon1, lat2, lon2) -> np.ndarray:
    """Great-circle distance in metres (inputs in degrees, scalars or arrays)."""
    p1, p2 = np.radians(lat1), np.radians(lat2)
    dp = p2 - p1
    dl = np.radians(lon2) - np.radians(lon1)
    a = np.sin(dp / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2) ** 2
    return 2 * config.EARTH_RADIUS_M * np.arcsin(np.sqrt(np.clip(a, 0, 1)))


def clean_gps(gps: pd.DataFrame, window: TripWindow, safety_score: Optional[dict]) -> GpsResult:
    """Drop unusable fixes and compute the driven distance.

    A fix is dropped for the first reason that applies, in this order:

    1. ``before_trip_start``: timestamp before the trip started (a stale fix);
    2. ``after_trip_end``: timestamp after the trip ended;
    3. ``missing_position``: no numeric latitude / longitude;
    4. ``poor_accuracy``: horizontalAccuracyM missing or worse than
       ``config.GPS_MAX_ACCURACY_M``.

    A fix with exactly the same latitude, longitude and horizontal accuracy as the
    previous kept fix is a repeated (cached) fix: it is kept with ``stale`` True and
    left out of distance, gaps, snapping and speed.

    A missing or negative speed does NOT drop the fix (its position is still
    good). Such fixes get ``speedValid`` False and ``speedMps`` NaN. For them,
    ``speedFromPositionMph`` is the distance / time to the previous kept fix
    when both fixes are within ``config.POSITION_SPEED_MAX_ACCURACY_M`` and at most
    ``config.POSITION_SPEED_MAX_GAP_S`` apart, and only when the distance moved is
    more than ``POSITION_SPEED_MIN_MOVE_FACTOR`` × the larger accuracy or both
    accuracies are ≤ ``POSITION_SPEED_FINE_ACCURACY_M`` (otherwise it is GPS noise).
    The previous fix is the previous non-stale one. ``speedSource`` is "gps_doppler"
    (valid GPS speed), "position_delta" (speed from positions) or None.
    Position-delta speed is only for stop and low-speed checks, never for speeding.

    The distance is the haversine sum over consecutive kept fixes.
    """
    reasons = ["before_trip_start", "after_trip_end", "missing_position", "poor_accuracy"]
    res = GpsResult(clean=pd.DataFrame(), dropped={r: 0 for r in reasons})
    if isinstance(safety_score, dict):
        v = safety_score.get("totalDistanceDrivenMeters")
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            res.app_distance_m = float(v)
    if gps.empty or "timestampMs" not in gps.columns:
        return res

    res.total_fixes = len(gps)
    lat, lon = numeric(gps.get("latitude", pd.Series(index=gps.index, dtype=object))), \
        numeric(gps.get("longitude", pd.Series(index=gps.index, dtype=object)))
    acc = numeric(gps.get("horizontalAccuracyM", pd.Series(index=gps.index, dtype=object)))
    speed = numeric(gps.get("speedMps", pd.Series(index=gps.index, dtype=object)))

    conditions = {
        "before_trip_start": gps["timestampMs"] < (window.start_ms if window.start_ms is not None else -np.inf),
        "after_trip_end": gps["timestampMs"] > (window.end_ms if window.end_ms is not None else np.inf),
        "missing_position": lat.isna() | lon.isna(),
        "poor_accuracy": acc.isna() | (acc > config.GPS_MAX_ACCURACY_M),
    }
    remaining = pd.Series(True, index=gps.index)
    for r in reasons:
        hit = remaining & conditions[r]
        res.dropped[r] = int(hit.sum())
        remaining &= ~hit

    clean = gps.loc[remaining].copy()
    clean["latitude"] = lat[remaining]
    clean["longitude"] = lon[remaining]
    sp = speed[remaining]
    valid = sp.notna() & (sp >= 0)
    clean["speedMps"] = sp.where(valid)
    clean["speedValid"] = valid
    clean["horizontalAccuracyM"] = acc[remaining]
    if "courseDeg" in clean.columns:
        clean["courseDeg"] = numeric(clean["courseDeg"])
    clean = clean.sort_values("timestampMs").reset_index(drop=True)

    # Stale: identical position and accuracy to the previous kept fix (a cached fix).
    same = ((clean["latitude"] == clean["latitude"].shift()) & (clean["longitude"] == clean["longitude"].shift())
            & (clean["horizontalAccuracyM"] == clean["horizontalAccuracyM"].shift()))
    clean["stale"] = same.fillna(False).astype(bool)
    clean.loc[clean["stale"], "speedMps"] = np.nan
    clean.loc[clean["stale"], "speedValid"] = False
    res.stale = int(clean["stale"].sum())
    res.kept_invalid_speed = int((~clean["speedValid"] & ~clean["stale"]).sum())

    # Speed from positions, for fresh fixes without a valid GPS speed, against the previous fresh fix.
    n = len(clean)
    pos_mph = np.full(n, np.nan)
    fresh_idx = np.flatnonzero(~clean["stale"].values)
    if len(fresh_idx) >= 2:
        lat_, lon_ = clean["latitude"].values, clean["longitude"].values
        acc_, t_ = clean["horizontalAccuracyM"].values, clean["timestampMs"].values / 1000.0
        a, b = fresh_idx[:-1], fresh_idx[1:]
        dt = t_[b] - t_[a]
        d = haversine_m(lat_[a], lon_[a], lat_[b], lon_[b])
        worst = np.maximum(acc_[a], acc_[b])
        real_move = (d > config.POSITION_SPEED_MIN_MOVE_FACTOR * worst) | (worst <= config.POSITION_SPEED_FINE_ACCURACY_M)
        ok = ((~clean["speedValid"].values[b]) & (dt > 0) & (dt <= config.POSITION_SPEED_MAX_GAP_S)
              & (worst <= config.POSITION_SPEED_MAX_ACCURACY_M) & real_move)
        pos_mph[b] = np.where(ok, d / np.where(dt > 0, dt, 1) * config.MPS_TO_MPH, np.nan)
    clean["speedFromPositionMph"] = np.round(pos_mph, 2)
    clean["speedSource"] = np.where(clean["speedValid"], "gps_doppler",
                                    np.where(~np.isnan(pos_mph), "position_delta",
                                             np.where(clean["stale"], "stale", None)))
    clean["speedSource"] = clean["speedSource"].where(clean["speedSource"].notna(), None)
    res.position_speed_filled = int(np.sum(~np.isnan(pos_mph)))
    res.clean = clean

    fresh = res.fresh
    if len(fresh) >= 2:
        d = haversine_m(fresh["latitude"].values[:-1], fresh["longitude"].values[:-1],
                        fresh["latitude"].values[1:], fresh["longitude"].values[1:])
        res.distance_m = float(np.nansum(d))
    return res


def fix_speed_mph(fixes: pd.DataFrame) -> pd.Series:
    """GPS speed in mph where valid, else the position-derived speed (NaN if neither)."""
    sp = fixes["speedMps"] * config.MPS_TO_MPH if "speedMps" in fixes.columns else pd.Series(np.nan, index=fixes.index)
    pos = fixes["speedFromPositionMph"] if "speedFromPositionMph" in fixes.columns else pd.Series(np.nan, index=fixes.index)
    return sp.where(sp.notna(), pos)


def gps_gaps_by_motion(fresh: pd.DataFrame, start_s: float, end_s: float, min_gap_s: float,
                       moving_mph: float) -> Dict[str, Dict[str, float]]:
    """No-fix gaps longer than ``min_gap_s``, split by whether the car was moving.

    A gap is "moving" when the speed on either side of it is above ``moving_mph``,
    "stationary" when the known side(s) are at or below it, and "unknown" when
    neither side has a speed. Gaps at the very start / end have only one side.
    """
    out = {k: {"count": 0, "total_seconds": 0.0, "longest_seconds": 0.0} for k in ("moving", "stationary", "unknown")}
    if fresh.empty:
        return out
    t = fresh["t"].values
    v = fix_speed_mph(fresh).values
    inside = (t >= start_s) & (t <= end_s)
    t, v = t[inside], v[inside]
    edges = [(start_s, None, t[0] if len(t) else end_s, v[0] if len(v) else np.nan)] if len(t) else []
    edges += [(t[i], v[i], t[i + 1], v[i + 1]) for i in range(len(t) - 1)]
    if len(t):
        edges.append((t[-1], v[-1], end_s, None))
    for a, va, b, vb in edges:
        span = b - a
        if span <= min_gap_s:
            continue
        sides = [x for x in (va, vb) if x is not None and not np.isnan(x)]
        kind = "unknown" if not sides else ("moving" if max(sides) > moving_mph else "stationary")
        g = out[kind]
        g["count"] += 1
        g["total_seconds"] = round(g["total_seconds"] + float(span), 1)
        g["longest_seconds"] = round(max(g["longest_seconds"], float(span)), 1)
    return out


def gaps(times_s: pd.Series, start_s: float, end_s: float, min_gap_s: float) -> Dict[str, float]:
    """Stretches longer than ``min_gap_s`` with no sample, including before the
    first and after the last sample of the window."""
    pts = np.sort(times_s.dropna().values)
    edges = np.concatenate([[start_s], pts[(pts >= start_s) & (pts <= end_s)], [end_s]])
    spans = np.diff(edges)
    long = spans[spans > min_gap_s]
    return {
        "count": int(len(long)),
        "total_seconds": round(float(long.sum()), 1),
        "longest_seconds": round(float(long.max()), 1) if len(long) else 0.0,
    }
