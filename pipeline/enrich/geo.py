# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""Small geometry helpers (local flat projection, bearings)."""
from __future__ import annotations

import math
from typing import Tuple

EARTH_R = 6_371_008.8


class LocalProjection:
    """Equirectangular projection around a reference point, in metres.
    Accurate to well under 1% over a city-sized trip."""

    def __init__(self, lat0: float, lon0: float):
        self.lat0, self.lon0 = lat0, lon0
        self.kx = math.cos(math.radians(lat0)) * EARTH_R * math.pi / 180
        self.ky = EARTH_R * math.pi / 180

    def xy(self, lat: float, lon: float) -> Tuple[float, float]:
        return (lon - self.lon0) * self.kx, (lat - self.lat0) * self.ky

    def latlon(self, x: float, y: float) -> Tuple[float, float]:
        return self.lat0 + y / self.ky, self.lon0 + x / self.kx


def bearing_xy(ax: float, ay: float, bx: float, by: float) -> float:
    """Compass bearing (0 = north, 90 = east) from a to b in projected metres."""
    return math.degrees(math.atan2(bx - ax, by - ay)) % 360


def angle_diff(a: float, b: float) -> float:
    """Smallest absolute difference between two bearings, 0..180."""
    d = abs(a - b) % 360
    return 360 - d if d > 180 else d


def point_segment(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> Tuple[float, float]:
    """(distance, fraction 0..1 along a→b) of the closest point to p on segment a-b."""
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    f = 0.0 if L2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2))
    cx, cy = ax + f * dx, ay + f * dy
    return math.hypot(px - cx, py - cy), f


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * EARTH_R * math.asin(math.sqrt(min(1.0, a)))
