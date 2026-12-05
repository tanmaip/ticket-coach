# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""Step one of the trip-analysis backend: load, validate and align one trip.

The pipeline is :func:`analyze` → data_quality.json, aligned_1hz.csv and a
console summary. See README.md for the outputs.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import pandas as pd

from .aligned import build_aligned, write_aligned
from .gps import GpsResult, clean_gps
from .loading import Trip, load_trip
from .report import build_report
from .summary import summary_text
from .timebase import add_t, trip_window

__all__ = ["analyze", "load_trip", "summary_text"]


def analyze(trip_folder: Path, output_folder: Path, *, enrich: bool = False, offline: bool = False,
            cache_dir: Optional[Path] = None, config_path: Optional[Path] = None,
            schedules_path: Optional[Path] = None,
            overrides_path: Optional[Path] = None) -> Tuple[Dict[str, Any], str]:
    """Run step one (and step two with ``enrich``) on ``trip_folder``.

    Writes the outputs to ``output_folder`` and returns the report dict and the
    console summary text. Problems in the data are recorded in the report.
    Raises only if the output folder cannot be written, or, with ``offline``,
    when the enrichment cache lacks something (``OfflineCacheMiss``; the
    step-one outputs are still written, with the failure recorded).
    """
    trip_folder, output_folder = Path(trip_folder), Path(output_folder)
    output_folder.mkdir(parents=True, exist_ok=True)

    trip = load_trip(trip_folder)
    window = trip_window(trip)
    outside = add_t(trip, window)
    try:
        gps = clean_gps(trip.table("gps"), window, trip.doc("safety_score"))
        gps_error = None
    except Exception as exc:  # noqa: BLE001
        gps, gps_error = GpsResult(clean=pd.DataFrame()), f"gps cleaning: {type(exc).__name__}: {exc}"

    report = build_report(trip, window, outside, gps)
    if not trip_folder.is_dir():
        report["errors"].insert(0, f"trip folder not found: {trip_folder}")
    if gps_error:
        report["errors"].append(gps_error)

    try:
        aligned = build_aligned(trip, window, gps)
        write_aligned(aligned, output_folder / "aligned_1hz.csv")
        report["aligned_1hz"] = {"rows": int(len(aligned)), "columns": list(aligned.columns)}
    except Exception as exc:  # noqa: BLE001
        report["errors"].append(f"aligned_1hz: {type(exc).__name__}: {exc}")

    offline_miss = None
    if enrich:
        from pipeline.enrich.http import OfflineCacheMiss
        from pipeline.enrich.run import enrich as run_enrich
        try:
            res = run_enrich(gps.clean, window, output_folder, offline=offline,
                             cache_override=cache_dir, config_path=config_path,
                             schedules_path=schedules_path, overrides_path=overrides_path)
            report["speed_limit"], report["weather"] = res["speed_limit"], res["weather"]
        except OfflineCacheMiss as exc:
            offline_miss = exc
            report["speed_limit"] = {"status": "failed_offline", "error": str(exc)}
        except Exception as exc:  # noqa: BLE001
            report["speed_limit"] = {"status": "failed", "error": f"{type(exc).__name__}: {exc}"}
            report["errors"].append(f"enrichment: {type(exc).__name__}: {exc}")

    (output_folder / "data_quality.json").write_text(json.dumps(report, indent=2, default=_json_default) + "\n")
    if offline_miss is not None:
        raise offline_miss
    return report, summary_text(report)


def _json_default(o: Any) -> Any:
    """numpy scalars → Python numbers for json.dumps."""
    if hasattr(o, "item"):
        return o.item()
    return str(o)
