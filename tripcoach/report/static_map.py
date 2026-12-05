# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""Static route map for the report: a PNG drawn with Pillow on cached basemap
tiles, so the PDF needs no internet.

Markers stay readable in grayscale:
- possible ticket: filled orange circle with a white number;
- worth a look: white circle with a grey ring and a dark number;
- good habit: green rounded square with a white letter;
- start: white circle with an "S"; end: black square with an "E";
- direction: blue arrowheads along the line.
"""
from __future__ import annotations

import io
import math
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw, ImageFont

from ..detect.core import haversine_m

ORANGE, GREEN, GREY, INK, BLUE = (217, 72, 15), (43, 138, 62), (110, 110, 110), (25, 25, 25), (28, 100, 220)
USER_AGENT = "ticket-coach/0.1.0 (+https://github.com/tanmaip/ticket-coach)"


class TileUnavailable(Exception):
    pass


def fetch_tile(url: str, timeout: float = 15.0) -> bytes:
    """Download one tile (tests replace this)."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _font(size: int, bold: bool = True):
    for path in ("/System/Library/Fonts/Supplemental/Arial Bold.ttf" if bold else "/System/Library/Fonts/Supplemental/Arial.ttf",
                 "/System/Library/Fonts/Helvetica.ttc", "/Library/Fonts/Arial.ttf",
                 "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:                                   # Pillow < 10.1
        return ImageFont.load_default()


def _world(lat: float, lon: float, z: int, tile: int) -> Tuple[float, float]:
    n = tile * 2 ** z
    lat = max(-85.05, min(85.05, lat))
    s = math.sin(math.radians(lat))
    return (lon + 180) / 360 * n, (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n


def trim_route(points: Sequence[Tuple[float, float]], trim_m: float) -> Tuple[List[int], float]:
    """Indexes of the points kept after hiding ``trim_m`` at each end (less on a short
    trip: never more than a quarter of the route at each end), and the trim used."""
    if len(points) < 2:
        return list(range(len(points))), 0.0
    cum = [0.0]
    for a, b in zip(points, points[1:]):
        cum.append(cum[-1] + haversine_m(a[0], a[1], b[0], b[1]))
    trim = min(trim_m, cum[-1] / 4)
    keep = [i for i, d in enumerate(cum) if trim <= d <= cum[-1] - trim]
    return (keep or [len(points) // 2]), trim


def _nearest(points, lat, lon) -> int:
    return min(range(len(points)), key=lambda i: (points[i][0] - lat) ** 2 + (points[i][1] - lon) ** 2)


def render(points: Sequence[Tuple[float, float]], markers: List[Dict[str, Any]], cfg: Dict[str, Any],
           cache: Path, *, trim: bool, trim_m: float, offline: bool = False) -> Tuple[bytes, Dict[str, Any]]:
    """PNG bytes and facts about the drawing ({tilesMissing, trimmedM, zoom}).
    ``markers``: {lat, lon, style: ticket|look|habit, label}."""
    W, H, T = int(cfg.get("width_px", 960)), int(cfg.get("min_height_px", 400)), int(cfg.get("tile_size", 256))
    keep, used_trim = trim_route(points, trim_m) if trim else (list(range(len(points))), 0.0)
    route = [points[i] for i in keep]
    if not route:
        img = Image.new("RGB", (W, H), (240, 240, 240))
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return buf.getvalue(), {"tilesMissing": 0, "trimmedM": 0, "zoom": None}
    kept_set = set(keep)

    # Where each marker goes: its own spot, or the nearest shown end of the route if it is in a hidden end.
    placed = []
    for m in markers:
        i = _nearest(points, m["lat"], m["lon"])
        if i not in kept_set:
            i = keep[0] if i < keep[0] else keep[-1]
            lat, lon = points[i]
        else:
            lat, lon = m["lat"], m["lon"]
        placed.append({**m, "lat": lat, "lon": lon})

    # The basemap is composed at tile resolution and scaled up 2x, so map labels stay
    # readable when the image is shown at half size; the overlays are drawn at full size.
    S = 2
    lats = [p[0] for p in route] + [m["lat"] for m in placed]
    lons = [p[1] for p in route] + [m["lon"] for m in placed]
    # Frame height follows the route's shape (a tall route gets a taller map).
    bx0, by0 = _world(max(lats), min(lons), 20, T)
    bx1, by1 = _world(min(lats), max(lons), 20, T)
    aspect = (by1 - by0 + 1) / (bx1 - bx0 + 1)
    H = int(max(int(cfg.get("min_height_px", 400)), min(int(cfg.get("max_height_px", 500)), W * aspect)))
    w, h, pad = W // S, H // S, 34
    z = int(cfg.get("max_zoom", 16))
    while z > 3:
        x0, y0 = _world(max(lats), min(lons), z, T)
        x1, y1 = _world(min(lats), max(lons), z, T)
        if x1 - x0 <= w - 2 * pad and y1 - y0 <= h - 2 * pad:
            break
        z -= 1
    x0, y0 = _world(max(lats), min(lons), z, T)
    x1, y1 = _world(min(lats), max(lons), z, T)
    ox, oy = (x0 + x1) / 2 - w / 2, (y0 + y1) / 2 - h / 2

    base = Image.new("RGB", (w, h), (242, 242, 240))
    missing = 0
    url = cfg.get("tile_url", "")
    tdir = cache / "tiles" / str(cfg.get("tile_cache", "osm"))
    for tx in range(int(ox // T), int((ox + w) // T) + 1):
        for ty in range(int(oy // T), int((oy + h) // T) + 1):
            if ty < 0 or ty >= 2 ** z:
                continue
            f = tdir / str(z) / str(tx % 2 ** z) / f"{ty}.png"
            if not f.exists() and url and not offline:
                try:
                    data = fetch_tile(url.format(z=z, x=tx % 2 ** z, y=ty))
                    Image.open(io.BytesIO(data)).verify()
                    f.parent.mkdir(parents=True, exist_ok=True)
                    f.write_bytes(data)
                except Exception:                       # no network, bad tile: leave a plain background
                    pass
            if f.exists():
                try:
                    tile = Image.open(f).convert("RGB")
                    if tile.size != (T, T):
                        tile = tile.resize((T, T))
                    base.paste(tile, (int(round(tx * T - ox)), int(round(ty * T - oy))))
                    continue
                except OSError:
                    pass
            missing += 1
    img = base.resize((W, H), Image.LANCZOS)
    fade = float(cfg.get("basemap_fade", 0.35))
    if fade > 0:
        img = Image.blend(img, Image.new("RGB", (W, H), (255, 255, 255)), fade)

    d = ImageDraw.Draw(img)
    def px(lat, lon):
        x, y = _world(lat, lon, z, T)
        return (x - ox) * S, (y - oy) * S
    line = [px(*p) for p in route]
    if len(line) > 1:
        d.line(line, fill=(255, 255, 255), width=14, joint="curve")
        d.line(line, fill=INK, width=6, joint="curve")

    # Direction arrowheads, evenly spaced along the shown route.
    n_arrows = max(3, min(5, int(cfg.get("arrows", 4))))
    if len(line) > 2:
        cum = [0.0]
        for a, b in zip(line, line[1:]):
            cum.append(cum[-1] + math.dist(a, b))
        for k in range(1, n_arrows + 1):
            target = cum[-1] * k / (n_arrows + 1)
            j = next(i for i, c in enumerate(cum) if c >= target)
            a = line[max(0, j - 3)]
            b = line[min(len(line) - 1, j + 3)]
            if a == b:
                continue
            ang = math.atan2(b[1] - a[1], b[0] - a[0])
            cx, cy = line[j]
            tip = (cx + 24 * math.cos(ang), cy + 24 * math.sin(ang))
            l = (cx + 18 * math.cos(ang + 2.5), cy + 18 * math.sin(ang + 2.5))
            r = (cx + 18 * math.cos(ang - 2.5), cy + 18 * math.sin(ang - 2.5))
            d.polygon([tip, l, r], fill=BLUE, outline=(255, 255, 255))

    f_big, f_mid, f_small = _font(24), _font(19), _font(15, bold=False)
    sx, sy = line[0]
    ex, ey = line[-1]
    true_end = (ex, ey)
    if math.dist((sx, sy), (ex, ey)) < 40:              # a loop: keep both markers visible
        ex, ey = ex + 44, ey
    # Markers: possible tickets placed first (closest to their real spot). A marker that
    # would cover another moves out to the nearest free spot, with a leader line back.
    taken: List[Tuple[float, float]] = [(sx, sy), (ex, ey)]
    order = {"ticket": 0, "look": 1, "habit": 2}
    spots = []
    for m in sorted(placed, key=lambda m: order[m["style"]]):
        tx_, ty_ = px(m["lat"], m["lon"])
        x, y = tx_, ty_
        if any(math.dist((x, y), t) < 38 for t in taken):
            for ring in (44, 82, 120, 158):
                cands = [(tx_ + ring * math.cos(a * math.pi / 8), ty_ + ring * math.sin(a * math.pi / 8)) for a in range(16)]
                free = [c for c in cands if 22 < c[0] < W - 22 and 22 < c[1] < H - 34
                        and all(math.dist(c, t) >= 38 for t in taken)]
                if free:
                    x, y = free[0]
                    break
        taken.append((x, y))
        spots.append((m, (tx_, ty_), (x, y)))
    for m, (tx_, ty_), (x, y) in spots:                  # leader lines under every marker
        if (x, y) != (tx_, ty_):
            d.line([(tx_, ty_), (x, y)], fill=INK, width=2)
            d.ellipse([tx_ - 5, ty_ - 5, tx_ + 5, ty_ + 5], fill=INK, outline=(255, 255, 255))
    # Start and end.
    d.ellipse([sx - 17, sy - 17, sx + 17, sy + 17], fill=(255, 255, 255), outline=INK, width=4)
    d.text((sx, sy), "S", fill=INK, font=f_big, anchor="mm")
    if (ex, ey) != true_end:
        d.line([true_end, (ex, ey)], fill=INK, width=2)
    d.rectangle([ex - 16, ey - 16, ex + 16, ey + 16], fill=INK, outline=(255, 255, 255), width=2)
    d.text((ex, ey), "E", fill=(255, 255, 255), font=f_big, anchor="mm")

    for m, _, (x, y) in reversed(spots):                 # possible tickets drawn last, on top
        r = 18
        if m["style"] == "ticket":
            d.ellipse([x - r, y - r, x + r, y + r], fill=ORANGE, outline=(255, 255, 255), width=3)
            d.text((x, y), m["label"], fill=(255, 255, 255), font=f_big if len(m["label"]) < 2 else f_mid, anchor="mm")
        elif m["style"] == "look":
            d.ellipse([x - r, y - r, x + r, y + r], fill=(255, 255, 255), outline=GREY, width=5)
            d.text((x, y), m["label"], fill=INK, font=f_big if len(m["label"]) < 2 else f_mid, anchor="mm")
        else:
            d.rounded_rectangle([x - r, y - r, x + r, y + r], radius=7, fill=GREEN, outline=(255, 255, 255), width=3)
            d.text((x, y), m["label"], fill=(255, 255, 255), font=f_big, anchor="mm")

    attrib = cfg.get("attribution", "")
    if missing:
        attrib = "some map tiles unavailable · " + attrib
    if attrib:
        tw = d.textlength(attrib, font=f_small)
        d.rectangle([W - tw - 16, H - 26, W, H], fill=(255, 255, 255))
        d.text((W - 8, H - 13), attrib, fill=(60, 60, 60), font=f_small, anchor="rm")
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue(), {"tilesMissing": missing, "trimmedM": round(used_trim), "zoom": z}
