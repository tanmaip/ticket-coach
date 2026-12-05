# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""Helpers for telling real values from missing ones.

The app writes ``not_calibrated``, ``not_detected`` or ``not_supported`` when a
value could not be measured. These helpers classify cells without ever turning
such text into a number.
"""
from __future__ import annotations

import math
import numbers
from typing import Any, Dict

import pandas as pd

import config


def is_missing(value: Any) -> bool:
    """True for null/NaN, empty strings and the app's sentinel texts."""
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    if isinstance(value, str):
        return value == "" or value in config.SENTINELS
    return False


def real_mask(series: pd.Series) -> pd.Series:
    """Boolean mask: cells holding a real value (number or other text)."""
    return ~series.map(is_missing).astype(bool)


def numeric(series: pd.Series) -> pd.Series:
    """Numbers only: every non-numeric cell (including sentinel text) becomes NaN.

    Use this for calculations. It never maps text to zero, and it returns a new
    Series; the original table keeps its text.
    """
    def conv(v: Any) -> float:
        # numbers.Real covers Python and numpy ints/floats (and bools, as 1/0).
        if isinstance(v, numbers.Real):
            return float(v)
        return float("nan")
    return series.map(conv).astype(float)


def value_breakdown(series: pd.Series) -> Dict[str, float]:
    """Share of cells that are real, each sentinel, or null (shares add up to 1)."""
    n = len(series)
    if n == 0:
        return {"rows": 0}
    out: Dict[str, float] = {"rows": n}
    real = real_mask(series)
    out["real"] = round(float(real.mean()), 4)
    for s in sorted(config.SENTINELS):
        out[s] = round(float((series == s).mean()), 4)
    nulls = series.map(lambda v: v is None or (isinstance(v, float) and math.isnan(v)) or v == "")
    out["null"] = round(float(nulls.mean()), 4)
    return out
