# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""The short plain-text console summary."""
from __future__ import annotations

from typing import Any, Dict, List

import config


def _hms(seconds: float) -> str:
    s = int(round(seconds))
    return f"{s // 3600}:{(s // 60) % 60:02d}:{s % 60:02d}"


def summary_text(rep: Dict[str, Any]) -> str:
    """Trip duration, distance, usable / unusable channels, and the top problems."""
    lines: List[str] = []
    w = rep.get("trip_window", {})
    lines.append(f"Trip {rep.get('trip_id') or '?'}  ({rep.get('trip_folder')})")
    lines.append(f"  Duration: {_hms(w.get('duration_s') or 0)}"
                 + (f"  (window from {w.get('end_source')})" if w.get("end_source") != "metadata" else ""))
    g = rep.get("gps", {}) if isinstance(rep.get("gps"), dict) else {}
    dist = g.get("distance_m")
    app = g.get("app_total_distance_driven_m")
    dist_txt = f"{dist / 1000:.2f} km from cleaned GPS" if dist is not None else "unknown"
    if app is not None:
        dist_txt += f"; app reports {app / 1000:.2f} km"
    lines.append(f"  Distance: {dist_txt}")

    chans = rep.get("channels_usable", [])
    if isinstance(chans, list):
        ok = [c["channel"] for c in chans if c.get("usable")]
        bad = [c for c in chans if not c.get("usable")]
        lines.append(f"  Usable channels: {', '.join(ok) if ok else 'none'}")
        if bad:
            lines.append("  Not usable:")
            for c in bad:
                lines.append(f"    - {c['channel']}: {c['reason']}")

    probs = rep.get("problems", [])
    if isinstance(probs, list) and probs:
        lines.append(f"  Biggest data problems:")
        for i, p in enumerate(probs[: config.TOP_PROBLEMS], 1):
            lines.append(f"    {i}. {p['problem']}")
    else:
        lines.append("  No data problems found.")
    if rep.get("errors"):
        lines.append(f"  ({len(rep['errors'])} analysis errors recorded in data_quality.json)")
    return "\n".join(lines)
