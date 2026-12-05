# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""Where things live: the tripcoach home folder with config/, cache/ and trips/."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

STAGE_DIRS = {"raw": "01_raw", "enriched": "02_enriched", "events": "03_events", "report": "04_report"}
STAGES = ["raw", "enriched", "events", "report"]


@dataclass(frozen=True)
class Home:
    """The tripcoach home folder. Default: the folder holding this package
    (the repository folder); override with the TRIPCOACH_HOME environment variable."""

    root: Path

    @classmethod
    def default(cls) -> "Home":
        env = os.environ.get("TRIPCOACH_HOME")
        return cls(Path(env).expanduser().resolve() if env else Path(__file__).resolve().parents[1])

    @property
    def trips(self) -> Path:
        return self.root / "trips"

    @property
    def config(self) -> Path:
        return self.root / "config"

    @property
    def cache(self) -> Path:
        return self.root / "cache"

    def trip(self, trip_id: str) -> Path:
        return self.trips / trip_id

    def stage_dir(self, trip_id: str, stage: str) -> Path:
        return self.trip(trip_id) / STAGE_DIRS[stage]

    def trip_ids(self):
        if not self.trips.is_dir():
            return []
        return sorted(p.name for p in self.trips.iterdir() if (p / STAGE_DIRS["raw"]).is_dir())
