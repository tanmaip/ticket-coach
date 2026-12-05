# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""status.json: which stages ran, when, with which config, input and code.

A stage is
- "done":    it ran successfully and nothing it depends on has changed since;
- "stale":   it ran, but its input folder or one of its config files changed after;
- "failed":  its last run failed (the reason is recorded);
- "not run": it never ran.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import __version__
from .home import STAGE_DIRS, Home

#: Config files each stage depends on (in config/, except config.py in the home folder).
STAGE_CONFIG = {
    "enriched": ["config/enrichment.yaml", "config/school_hours.yaml", "config/confirmed_zones.yaml",
                 "config/jurisdiction.yaml", "config.py"],
    "events": ["config/thresholds.yaml", "config/enforcement_calendar.yaml", "config/offenses.yaml"],
    "report": ["config/report.yaml", "templates/report.html"],
}
#: The folder each stage reads.
STAGE_INPUT = {"enriched": "raw", "events": "enriched", "report": "events"}
#: Files in an input folder that do not affect the next stage.
IGNORED_INPUT = {"summary.html", "debug"}


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def file_hash(path: Path) -> Optional[str]:
    if not path.exists():
        return None
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def folder_fingerprint(folder: Path) -> Optional[str]:
    """Hash of every file's relative path and content (summary.html and debug/ excluded)."""
    if not folder.is_dir():
        return None
    h = hashlib.sha256()
    for p in sorted(folder.rglob("*")):
        rel = p.relative_to(folder)
        if not p.is_file() or rel.parts[0] in IGNORED_INPUT or p.name.startswith("."):
            continue
        h.update(str(rel).encode())
        h.update((file_hash(p) or "").encode())
    return h.hexdigest()[:16]


def config_hashes(home: Home, stage: str) -> Dict[str, Optional[str]]:
    return {name: file_hash(home.root / name) for name in STAGE_CONFIG.get(stage, [])}


def code_version(home: Home) -> Dict[str, Any]:
    """Package version, git commit (if the folder is a git repository) and a hash of the source."""
    commit = None
    try:
        out = subprocess.run(["git", "-C", str(home.root), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=5)
        if out.returncode == 0:
            commit = out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    h = hashlib.sha256()
    for pkg in ("tripcoach", "pipeline", "trip_analysis"):
        for p in sorted((home.root / pkg).rglob("*.py")):
            h.update(p.read_bytes())
    return {"package": __version__, "gitCommit": commit or "not a git repository", "codeHash": h.hexdigest()[:16]}


def load(home: Home, trip_id: str) -> Dict[str, Any]:
    p = home.trip(trip_id) / "status.json"
    if p.exists():
        try:
            return json.loads(p.read_text())
        except ValueError:
            pass
    return {"tripId": trip_id, "stages": {}}


def save(home: Home, trip_id: str, data: Dict[str, Any]) -> None:
    p = home.trip(trip_id) / "status.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    tmp.replace(p)


def record(home: Home, trip_id: str, stage: str, **fields: Any) -> None:
    data = load(home, trip_id)
    data.setdefault("stages", {})[stage] = fields
    save(home, trip_id, data)


def begin(home: Home, trip_id: str, stage: str) -> Dict[str, Any]:
    """Facts captured when a stage starts (what it read)."""
    inp = STAGE_INPUT.get(stage)
    return {"startedAt": now_iso(),
            "inputFingerprint": folder_fingerprint(home.stage_dir(trip_id, inp)) if inp else None,
            "configHashes": config_hashes(home, stage), "code": code_version(home)}


def state(home: Home, trip_id: str, stage: str) -> Tuple[str, str]:
    """(state, reason) for one stage, using the rules in the module docstring."""
    rec = load(home, trip_id).get("stages", {}).get(stage)
    if stage == "raw":
        return ("done", "") if home.stage_dir(trip_id, "raw").is_dir() else ("not run", "")
    if not rec:
        return "not run", ""
    if not rec.get("ok"):
        return "failed", rec.get("error") or "unknown error"
    inp = STAGE_INPUT.get(stage)
    if inp and folder_fingerprint(home.stage_dir(trip_id, inp)) != rec.get("inputFingerprint"):
        return "stale", f"{STAGE_DIRS[inp]}/ changed after it ran"
    changed = [n for n, h in config_hashes(home, stage).items() if (rec.get("configHashes") or {}).get(n) != h]
    if changed:
        return "stale", f"{', '.join(changed)} changed after it ran"
    if inp and inp != "raw":
        up, why = state(home, trip_id, inp)
        if up != "done":
            return "stale", f"stage {STAGE_DIRS[inp]} is {up}" + (f" ({why})" if why else "")
    return "done", ""
