# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""The aligned 1 Hz table (aligned_1hz.csv)."""
from __future__ import annotations

import math
from typing import List, Optional

import numpy as np
import pandas as pd

import config
from .gps import GpsResult
from .loading import Trip
from .timebase import TripWindow

#: Driver columns copied into the table (app names), and road columns.
DRIVER_COLUMNS = ["faceDetectedFlag", "phoneInHandFlag", "eyesClosedFlag", "yawnFlag"]
ROAD_COLUMNS = ["roadStatus", "trafficFlow"]


def _per_second(df: pd.DataFrame, columns: List[str], n: int) -> pd.DataFrame:
    """Last row in each whole second ``0..n-1`` for ``columns`` (no filling)."""
    present = [c for c in columns if c in df.columns]
    if df.empty or not present or "t" not in df.columns:
        return pd.DataFrame(index=range(n), columns=present)
    d = df.loc[(df["t"] >= 0) & (df["t"] < n), ["t", *present]].copy()
    d["sec"] = d["t"].floordiv(1).astype(int)
    last = d.groupby("sec")[present].last()
    return last.reindex(range(n))


def build_aligned(trip: Trip, window: TripWindow, gps: GpsResult) -> pd.DataFrame:
    """One row per second of the trip.

    - GPS (latitude, longitude, speedMps, speedMph, courseDeg): the last cleaned
      fix in each second; if a second has none, the previous value is carried
      forward for at most ``config.GPS_CARRY_FORWARD_S`` seconds, then left empty.
    - Driver flags and road status / traffic flow: the value logged for that
      second exactly as written (text such as ``not_calibrated`` stays text);
      never filled.
    """
    n = int(math.ceil(window.duration_s))
    out = pd.DataFrame({"t": np.arange(n, dtype=int)})
    if n == 0:
        return out

    g = _per_second(gps.fresh, ["latitude", "longitude", "speedMps", "courseDeg"], n)   # stale fixes left out
    for c in ["latitude", "longitude", "speedMps", "courseDeg"]:
        s = pd.to_numeric(g[c], errors="coerce") if c in g.columns else pd.Series(np.nan, index=range(n))
        s = s.ffill(limit=config.GPS_CARRY_FORWARD_S)
        out[c] = s.values
    out.insert(out.columns.get_loc("speedMps") + 1, "speedMph", out["speedMps"] * config.MPS_TO_MPH)
    out["latitude"] = out["latitude"].round(7)
    out["longitude"] = out["longitude"].round(7)
    out["speedMps"] = out["speedMps"].round(2)
    out["speedMph"] = out["speedMph"].round(2)
    out["courseDeg"] = out["courseDeg"].round(1)

    d = _per_second(trip.table("driver"), DRIVER_COLUMNS, n)
    for c in DRIVER_COLUMNS:
        if c in d.columns:
            out[c] = d[c].values
    r = _per_second(trip.table("road"), ROAD_COLUMNS, n)
    for c in ROAD_COLUMNS:
        if c in r.columns:
            out[c] = r[c].values
    return out


def write_aligned(df: pd.DataFrame, path) -> None:
    """Write the table: empty cells for missing values, text kept as text, and
    whole-number flags written as 1 / 0 (not 1.0)."""
    out = df.copy()
    for c in DRIVER_COLUMNS:
        if c in out.columns:
            out[c] = out[c].map(lambda v: int(v) if isinstance(v, float) and not math.isnan(v) and v.is_integer() else v)
            out[c] = out[c].astype(object).where(out[c].notna(), "")
    out.to_csv(path, index=False, na_rep="")
