# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""Minimal polygon shapefile (.shp/.dbf/.shx) writer for tests: lets the TIGER
boundary code run offline on made-up cities and counties."""
from __future__ import annotations

import struct
from pathlib import Path
from typing import Dict, List, Sequence, Tuple

Ring = Sequence[Tuple[float, float]]          # (lon, lat), closed


def write_polygons(stem: Path, records: List[Tuple[Dict[str, str], List[Ring]]], fields: List[Tuple[str, int]]) -> None:
    """Write ``stem``.shp/.dbf/.shx with one polygon record per (attributes, rings)."""
    recs = []
    for _, rings in records:
        pts = [p for r in rings for p in r]
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        parts, off = [], 0
        for r in rings:
            parts.append(off)
            off += len(r)
        body = struct.pack("<i4d2i", 5, min(xs), min(ys), max(xs), max(ys), len(rings), len(pts))
        body += struct.pack(f"<{len(parts)}i", *parts)
        body += b"".join(struct.pack("<2d", x, y) for x, y in pts)
        recs.append(body)
    allx = [p[0] for _, rs in records for r in rs for p in r]
    ally = [p[1] for _, rs in records for r in rs for p in r]
    shp, shx = bytearray(), bytearray()
    offset = 50
    for i, body in enumerate(recs, 1):
        shp += struct.pack(">2i", i, len(body) // 2) + body
        shx += struct.pack(">2i", offset, len(body) // 2)
        offset += 4 + len(body) // 2

    def header(total_bytes: int) -> bytes:
        return (struct.pack(">7i", 9994, 0, 0, 0, 0, 0, total_bytes // 2) + struct.pack("<2i", 1000, 5)
                + struct.pack("<8d", min(allx), min(ally), max(allx), max(ally), 0, 0, 0, 0))
    Path(f"{stem}.shp").write_bytes(header(100 + len(shp)) + bytes(shp))
    Path(f"{stem}.shx").write_bytes(header(100 + len(shx)) + bytes(shx))
    # dBASE III
    rec_len = 1 + sum(w for _, w in fields)
    hdr_len = 32 + 32 * len(fields) + 1
    dbf = bytearray(struct.pack("<4BIHH20x", 3, 126, 1, 1, len(records), hdr_len, rec_len))
    for name, width in fields:
        dbf += name.encode().ljust(11, b"\0") + b"C" + b"\0" * 4 + bytes([width, 0]) + b"\0" * 14
    dbf += b"\r"
    for attrs, _ in records:
        dbf += b" " + b"".join(str(attrs.get(n, "")).encode().ljust(w)[:w] for n, w in fields)
    dbf += b"\x1a"
    Path(f"{stem}.dbf").write_bytes(bytes(dbf))


def square(lon0: float, lat0: float, lon1: float, lat1: float) -> Ring:
    return [(lon0, lat0), (lon1, lat0), (lon1, lat1), (lon0, lat1), (lon0, lat0)]
