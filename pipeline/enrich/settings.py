# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""Enrichment settings from config/enrichment.yaml, plus paths."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

import yaml

import os

#: The tripcoach home folder (config/, cache/, trips/). TRIPCOACH_HOME overrides it.
ROOT = Path(os.environ.get("TRIPCOACH_HOME") or Path(__file__).resolve().parents[2])
CONFIG_DIR = ROOT / "config"
CONFIG_PATH = CONFIG_DIR / "enrichment.yaml"
SCHEDULES_PATH = CONFIG_DIR / "school_hours.yaml"
OVERRIDES_PATH = CONFIG_DIR / "confirmed_zones.yaml"


def load_settings(path: Optional[Path] = None) -> Dict[str, Any]:
    """Parse config/enrichment.yaml. Missing sections raise a clear error."""
    p = Path(path) if path else CONFIG_PATH
    with p.open() as fh:
        cfg = yaml.safe_load(fh) or {}
    for key in ["http", "overpass", "map_match", "weather", "sun", "inferred_speed_limits_mph"]:
        if key not in cfg:
            raise ValueError(f"{p}: missing section '{key}'")
    cfg.setdefault("school_zone_radius_m", 150)
    cfg["map_match"].setdefault("stop_sign_end_window_m", 30)
    cfg["map_match"].setdefault("neighbor_search_m", 2000)
    cfg.setdefault("cache_dir", "cache")
    return cfg


def cache_dir(cfg: Dict[str, Any], override: Optional[Path] = None) -> Path:
    """The on-disk cache folder (override > config, relative to the tripcoach home folder)."""
    d = Path(override) if override else Path(cfg["cache_dir"])
    return d if d.is_absolute() else ROOT / d


def load_schedules(path: Optional[Path] = None) -> Dict[str, Any]:
    """Parse config/school_hours.yaml; empty dict if the file is missing."""
    p = Path(path) if path else SCHEDULES_PATH
    if not p.exists():
        return {}
    with p.open() as fh:
        return yaml.safe_load(fh) or {}


def load_confirmed(path: Optional[Path] = None) -> Dict[str, Any]:
    """config/confirmed_zones.yaml as a dict (speed_limits, school_zones)."""
    p = Path(path) if path else OVERRIDES_PATH
    if not p.exists():
        return {}
    with p.open() as fh:
        return yaml.safe_load(fh) or {}


def load_overrides(path: Optional[Path] = None) -> Dict[str, Any]:
    """Confirmed speed limits → {way id (str): {limit_mph, note, seen_date}}.
    Reads config/confirmed_zones.yaml → speed_limits (the older `overrides:` key also works)."""
    doc = load_confirmed(path)
    ov = doc.get("speed_limits") or doc.get("overrides") or {}
    return {str(k): (v or {}) for k, v in ov.items()}
