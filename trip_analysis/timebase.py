# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""Trip time window and the shared ``t`` column (seconds since trip start)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

import pandas as pd

import config
from .loading import Trip


@dataclass
class TripWindow:
    """Start and end of the trip in Unix ms, and where they came from."""

    start_ms: Optional[int]
    end_ms: Optional[int]
    start_source: str
    end_source: str
    notes: List[str] = field(default_factory=list)

    @property
    def duration_s(self) -> float:
        if self.start_ms is None or self.end_ms is None:
            return 0.0
        return max(0.0, (self.end_ms - self.start_ms) / 1000.0)


def _meta_int(meta: Optional[dict], *keys: str) -> Optional[int]:
    """First key present in ``meta`` holding a number (snake_case or camelCase)."""
    if not isinstance(meta, dict):
        return None
    for k in keys:
        v = meta.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return int(v)
    return None


def trip_window(trip: Trip) -> TripWindow:
    """Read the trip window from metadata.json.

    Falls back to the first / last timestamp seen in the data when metadata is
    missing or has no end time (the app writes the end time at Stop, so a
    missing end means the app was killed mid-trip). Fallbacks are noted.
    """
    meta = trip.doc("metadata")
    start = _meta_int(meta, "trip_start_ms", "tripStartMs")
    end = _meta_int(meta, "trip_end_ms", "tripEndMs")
    w = TripWindow(start, end, "metadata" if start is not None else "data",
                   "metadata" if end is not None else "data")

    stamps = [df["timestampMs"] for df in trip.tables.values() if "timestampMs" in df.columns and not df.empty]
    data_min = int(min(s.min() for s in stamps)) if stamps else None
    data_max = int(max(s.max() for s in stamps)) if stamps else None
    if start is None:
        w.start_ms = data_min
        w.notes.append("metadata has no trip_start_ms; using the earliest timestamp in the data")
    if end is None:
        w.end_ms = data_max
        w.notes.append("metadata has no trip_end_ms (app stopped early?); using the latest timestamp in the data")
    if w.start_ms is not None and w.end_ms is not None and w.end_ms < w.start_ms:
        w.notes.append("trip_end_ms is before trip_start_ms; window treated as empty")
        w.end_ms = w.start_ms
    return w


def add_t(trip: Trip, window: TripWindow) -> Dict[str, int]:
    """Add the ``t`` column (seconds since trip start) to every table.

    Returns, per table, how many rows fall outside [start, end]. Rows are not
    removed here; GPS cleaning decides what to drop.
    """
    outside: Dict[str, int] = {}
    for name, df in trip.tables.items():
        if df.empty or "timestampMs" not in df.columns or window.start_ms is None:
            outside[name] = 0
            continue
        df["t"] = (df["timestampMs"] - window.start_ms) / 1000.0
        before = df["timestampMs"] < window.start_ms
        after = df["timestampMs"] > window.end_ms if window.end_ms is not None else False
        outside[name] = int((before | after).sum())
        outside_before = int(before.sum())
        df.attrs["rows_before_start"] = outside_before
        df.attrs["rows_after_end"] = int(outside[name] - outside_before)
    return outside
