# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""City and county from US Census TIGER/Line boundaries, and the likely
enforcing agency and court (config/jurisdiction.yaml).

The county file (all US) and the place file for the trip's state are downloaded
once into cache/tiger/ and read with a small built-in shapefile reader (no extra
dependencies). Only incorporated places count as cities; census-designated
places (CDPs) are unincorporated.
"""
from __future__ import annotations

import io
import struct
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

UNINCORPORATED = "unincorporated"


# --- Shapefile reading ------------------------------------------------------------

@dataclass
class Shape:
    """One polygon record: attributes, bounding box (lon/lat) and rings."""
    attrs: Dict[str, str]
    bbox: Tuple[float, float, float, float]        # xmin, ymin, xmax, ymax
    rings: List[np.ndarray] = field(default_factory=list)


def read_dbf(path: Path) -> List[Dict[str, str]]:
    """All records of a dBASE file as dicts of stripped strings."""
    data = path.read_bytes()
    n, header_len, rec_len = struct.unpack("<IHH", data[4:12])
    fields = []
    pos = 32
    while data[pos] != 0x0D:
        name = data[pos:pos + 11].split(b"\0")[0].decode("latin-1")
        flen = data[pos + 16]
        fields.append((name, flen))
        pos += 32
    out = []
    for i in range(n):
        rec = data[header_len + i * rec_len: header_len + (i + 1) * rec_len]
        off = 1                                         # deletion flag
        row = {}
        for name, flen in fields:
            row[name] = rec[off:off + flen].decode("latin-1", "replace").strip()
            off += flen
        out.append(row)
    return out


def read_polygons(shp: Path, dbf: Path, bbox_filter: Optional[Tuple[float, float, float, float]] = None) -> List[Shape]:
    """Polygon records (shape type 5) whose bounding box overlaps ``bbox_filter``."""
    attrs = read_dbf(dbf)
    data = shp.read_bytes()
    pos, i, out = 100, 0, []
    while pos + 8 <= len(data):
        _, content_words = struct.unpack(">II", data[pos:pos + 8])
        start, end = pos + 8, pos + 8 + content_words * 2
        stype = struct.unpack("<i", data[start:start + 4])[0]
        if stype == 5:
            xmin, ymin, xmax, ymax = struct.unpack("<4d", data[start + 4:start + 36])
            if bbox_filter is None or not (xmax < bbox_filter[0] or xmin > bbox_filter[2]
                                           or ymax < bbox_filter[1] or ymin > bbox_filter[3]):
                nparts, npoints = struct.unpack("<ii", data[start + 36:start + 44])
                parts = list(struct.unpack(f"<{nparts}i", data[start + 44:start + 44 + 4 * nparts]))
                pts_off = start + 44 + 4 * nparts
                pts = np.frombuffer(data, dtype="<f8", count=npoints * 2, offset=pts_off).reshape(-1, 2)
                bounds = parts + [npoints]
                rings = [pts[bounds[k]:bounds[k + 1]].copy() for k in range(nparts)]
                out.append(Shape(attrs[i] if i < len(attrs) else {}, (xmin, ymin, xmax, ymax), rings))
        pos, i = end, i + 1
    return out


def points_in_shape(lon: np.ndarray, lat: np.ndarray, shape: Shape) -> np.ndarray:
    """Even-odd rule over all rings (so holes work)."""
    inside = np.zeros(len(lon), dtype=bool)
    xmin, ymin, xmax, ymax = shape.bbox
    cand = (lon >= xmin) & (lon <= xmax) & (lat >= ymin) & (lat <= ymax)
    if not cand.any():
        return inside
    x, y = lon[cand], lat[cand]
    res = np.zeros(len(x), dtype=bool)
    for ring in shape.rings:
        x1, y1 = ring[:-1, 0], ring[:-1, 1]
        x2, y2 = ring[1:, 0], ring[1:, 1]
        for xa, ya, xb, yb in zip(x1, y1, x2, y2):
            if ya == yb:
                continue
            crosses = ((ya > y) != (yb > y)) & (x < (xb - xa) * (y - ya) / (yb - ya) + xa)
            res ^= crosses
    inside[cand] = res
    return inside


# --- Downloads ------------------------------------------------------------------

def _ensure_shapefile(url: str, folder: Path, offline: bool, user_agent: str) -> Tuple[Path, Path]:
    """Download and unzip a TIGER zip once; returns (.shp, .dbf)."""
    stem = url.rsplit("/", 1)[-1].replace(".zip", "")
    shp, dbf = folder / f"{stem}.shp", folder / f"{stem}.dbf"
    if shp.exists() and dbf.exists():
        return shp, dbf
    if offline:
        from pipeline.enrich.http import OfflineCacheMiss
        raise OfflineCacheMiss(f"--offline: Census boundaries {stem} are not in the cache ({folder}). "
                               f"Run once without --offline to download them.")
    folder.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": user_agent})
    with urllib.request.urlopen(req, timeout=600) as resp:
        blob = resp.read()
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        for ext in (".shp", ".dbf", ".shx", ".prj"):
            name = stem + ext
            if name in z.namelist():
                tmp = folder / (name + ".tmp")
                tmp.write_bytes(z.read(name))
                tmp.replace(folder / name)
    return shp, dbf


# --- Lookup ---------------------------------------------------------------------

@dataclass
class Jurisdictions:
    """Per-point city / county, and the boundaries crossed (for the summary map)."""
    city: List[str]
    county: List[str]
    state_fp: Optional[str]
    shapes: Dict[str, Shape]           # "city:<name>" / "county:<name>" → shape, for the map
    source: str


def lookup(lats: Sequence[float], lons: Sequence[float], cache: Path, cfg: Dict[str, Any],
           offline: bool = False) -> Jurisdictions:
    """City (incorporated place or "unincorporated") and county for every point."""
    jc = cfg["jurisdiction"]
    ua = cfg["http"]["user_agent"]
    lat, lon = np.asarray(lats, dtype=float), np.asarray(lons, dtype=float)
    n = len(lat)
    box = (float(lon.min()), float(lat.min()), float(lon.max()), float(lat.max())) if n else (0, 0, 0, 0)
    folder = cache / "tiger"
    shp, dbf = _ensure_shapefile(jc["county_url"], folder, offline, ua)
    counties = read_polygons(shp, dbf, box)
    county = np.array([""] * n, dtype=object)
    state_fp = None
    shapes: Dict[str, Shape] = {}
    for s in counties:
        hit = points_in_shape(lon, lat, s)
        if hit.any():
            county[hit] = s.attrs.get("NAME", "")
            state_fp = state_fp or s.attrs.get("STATEFP")
            shapes[f"county:{s.attrs.get('NAME')}"] = s
    city = np.array([UNINCORPORATED] * n, dtype=object)
    if state_fp:
        shp, dbf = _ensure_shapefile(jc["place_url"].format(statefp=state_fp), folder, offline, ua)
        for s in read_polygons(shp, dbf, box):
            # Incorporated, active places only (CLASSFP C*, FUNCSTAT A); CDPs are unincorporated.
            if not str(s.attrs.get("CLASSFP", "")).startswith("C") or s.attrs.get("FUNCSTAT", "A") != "A":
                continue
            hit = points_in_shape(lon, lat, s)
            if hit.any():
                city[hit] = s.attrs.get("NAME", "")
                shapes[f"city:{s.attrs.get('NAME')}"] = s
    return Jurisdictions([str(c) for c in city], [str(c) if c else None for c in county], state_fp, shapes,
                         jc.get("source_label", "US Census TIGER/Line"))


def jurisdiction_key(city: str, county: Optional[str]) -> str:
    return f"{city}|{county or 'unknown'}"


def likely(city: str, county: Optional[str], rules: Dict[str, Any]) -> Dict[str, Any]:
    """Likely agencies and courts for a place, from config/jurisdiction.yaml."""
    inside = city and city != UNINCORPORATED
    r = rules.get("inside_city" if inside else "outside_city", {})
    fill = {"city": city if inside else "", "county": county or "unknown"}
    return {"city": city, "county": county,
            "likelyAgency": [a.format(**fill) for a in r.get("agencies", [])],
            "likelyCourt": [c.format(**fill) for c in r.get("courts", [])],
            "label": "likely"}


def simplify_ring(ring: np.ndarray, max_points: int = 400) -> List[List[float]]:
    """Every n-th vertex, for drawing boundaries on the summary map ([lat, lon] pairs)."""
    step = max(1, len(ring) // max_points)
    pts = ring[::step]
    return [[round(float(y), 5), round(float(x), 5)] for x, y in pts]
