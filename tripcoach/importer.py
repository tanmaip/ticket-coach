# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""tripcoach import: copy a folder of raw files into trips/<trip_id>/01_raw/."""
from __future__ import annotations

import hashlib
import json
import shutil
import stat
from datetime import datetime
from pathlib import Path
from typing import Optional, Tuple

from . import status, trip_info
from .home import Home


def _first_timestamp_ms(folder: Path) -> Optional[int]:
    """Earliest timestampMs on the first line of any .jsonl file."""
    best = None
    for p in folder.glob("*.jsonl"):
        try:
            with p.open() as fh:
                line = fh.readline()
            ts = json.loads(line).get("timestampMs") if line.strip() else None
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(ts, (int, float)) and (best is None or ts < best):
            best = int(ts)
    return best


def trip_id_for(folder: Path) -> str:
    """The app's trip id (metadata.json → trip_id) if present; otherwise the local
    start time plus a short hash of the files, like the app's ids (yyyyMMdd-HHmmss-XXXX)."""
    meta = folder / "metadata.json"
    if meta.exists():
        try:
            tid = json.loads(meta.read_text()).get("trip_id")
            if tid:
                return str(tid)
        except ValueError:
            pass
    ts = _first_timestamp_ms(folder)
    start = datetime.fromtimestamp(ts / 1000) if ts else datetime.fromtimestamp(min(
        (p.stat().st_mtime for p in folder.iterdir() if p.is_file()), default=0))
    h = hashlib.sha256()
    for p in sorted(folder.iterdir()):
        if p.is_file():
            h.update(p.name.encode())
            h.update(status.file_hash(p).encode())
    return f"{start:%Y%m%d-%H%M%S}-{h.hexdigest()[:4].upper()}"


def import_folder(home: Home, src: Path) -> Tuple[str, bool]:
    """Copy ``src``'s files into a new trip. Returns (trip id, newly imported).

    Raw files are made read-only: the pipeline never modifies them.
    """
    src = Path(src).expanduser().resolve()
    if not src.is_dir():
        raise FileNotFoundError(f"not a folder: {src}")
    files = [p for p in sorted(src.iterdir()) if p.is_file() and not p.name.startswith(".")]
    if not files:
        raise ValueError(f"no files in {src}")
    tid = trip_id_for(src)
    raw = home.stage_dir(tid, "raw")
    if raw.exists():
        same = status.folder_fingerprint(raw) == _fingerprint_of(files)
        if same:
            return tid, False
        raise FileExistsError(f"trip {tid} already exists with different raw files ({raw}). "
                              f"Delete that trip folder first if you want to replace it.")
    raw.mkdir(parents=True)
    for p in files:
        dest = raw / p.name
        shutil.copy2(p, dest)
        dest.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    for sub in ("02_enriched", "03_events", "04_report"):
        (home.trip(tid) / sub).mkdir(exist_ok=True)
    status.record(home, tid, "raw", ok=True, importedFrom=str(src), importedAt=status.now_iso(),
                  files=[p.name for p in files], inputFingerprint=status.folder_fingerprint(raw))
    trip_info.write(home, tid)
    return tid, True


def _fingerprint_of(files) -> str:
    h = hashlib.sha256()
    for p in sorted(files, key=lambda p: p.name):
        h.update(p.name.encode())
        h.update((status.file_hash(p) or "").encode())
    return h.hexdigest()[:16]
