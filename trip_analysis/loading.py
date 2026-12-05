# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""Loading a trip folder into pandas tables and dicts.

Nothing here raises for a missing, empty or partly broken file: the problem is
recorded in :class:`FileStatus` and loading continues with an empty table.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

import config


@dataclass
class FileStatus:
    """What happened when one file was loaded."""

    name: str
    path: str
    exists: bool = False
    empty: bool = True
    rows: int = 0
    bad_lines: int = 0
    error: Optional[str] = None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "file": Path(self.path).name,
            "exists": self.exists,
            "empty": self.empty,
            "rows": self.rows,
            "bad_lines": self.bad_lines,
            "error": self.error,
        }


@dataclass
class Trip:
    """Everything loaded from one trip folder.

    ``tables`` maps a stream name (``gps``, ``motion``, ...) to a DataFrame,
    which is empty when the file was missing or empty. ``docs`` maps a JSON
    document name (``metadata``, ...) to its parsed content, or ``None``.
    """

    folder: Path
    tables: Dict[str, pd.DataFrame] = field(default_factory=dict)
    docs: Dict[str, Any] = field(default_factory=dict)
    status: Dict[str, FileStatus] = field(default_factory=dict)

    def table(self, name: str) -> pd.DataFrame:
        """The table for ``name``, or an empty DataFrame."""
        return self.tables.get(name, pd.DataFrame())

    def doc(self, name: str) -> Any:
        """The parsed JSON document for ``name``, or ``None``."""
        return self.docs.get(name)


def load_jsonl(path: Path, name: str) -> "tuple[pd.DataFrame, FileStatus]":
    """Read a JSON Lines file.

    Each non-blank line must be one JSON object. Lines that are not valid JSON
    objects are skipped and counted in ``bad_lines``. Values are kept exactly as
    written, so text such as ``"not_calibrated"`` stays text (the column then
    has ``object`` dtype).
    """
    st = FileStatus(name=name, path=str(path))
    if not path.exists():
        st.error = "file missing"
        return pd.DataFrame(), st
    st.exists = True
    records: List[dict] = []
    try:
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    st.bad_lines += 1
                    continue
                if isinstance(obj, dict):
                    records.append(obj)
                else:
                    st.bad_lines += 1
    except OSError as exc:  # unreadable file
        st.error = f"could not read: {exc}"
        return pd.DataFrame(), st

    df = pd.DataFrame.from_records(records) if records else pd.DataFrame()
    if "timestampMs" in df.columns:
        # Timestamps are the one field that must be numeric; rows without one cannot be placed in time.
        ts = pd.to_numeric(df["timestampMs"], errors="coerce")
        no_time = int(ts.isna().sum())
        if no_time:
            st.bad_lines += no_time
            st.error = f"{no_time} rows without a numeric timestampMs were skipped"
        df = df.loc[ts.notna()].copy()
        df["timestampMs"] = ts[ts.notna()].astype("int64")
        df = df.sort_values("timestampMs", kind="stable").reset_index(drop=True)
    elif not df.empty:
        st.error = "no timestampMs column"
    st.rows = len(df)
    st.empty = st.rows == 0
    if st.empty and st.error is None:
        st.error = "file is empty"
    return df, st


def load_json(path: Path, name: str) -> "tuple[Any, FileStatus]":
    """Read a whole-file JSON document; ``None`` if missing, empty or invalid."""
    st = FileStatus(name=name, path=str(path))
    if not path.exists():
        st.error = "file missing"
        return None, st
    st.exists = True
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        st.error = f"could not read: {exc}"
        return None, st
    if not text:
        st.error = "file is empty"
        return None, st
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as exc:
        st.error = f"invalid JSON: {exc.msg} (line {exc.lineno})"
        return None, st
    if isinstance(doc, list):
        st.rows = len(doc)
    elif isinstance(doc, dict) and isinstance(doc.get("data"), list):
        st.rows = len(doc["data"])
    else:
        st.rows = 1
    st.empty = st.rows == 0
    return doc, st


def load_trip(folder: Path) -> Trip:
    """Load every known file in ``folder`` (see ``config.JSONL_FILES`` and ``config.JSON_FILES``)."""
    trip = Trip(folder=Path(folder))
    for name in config.JSONL_FILES:
        df, st = load_jsonl(trip.folder / f"{name}.jsonl", name)
        trip.tables[name] = df
        trip.status[name] = st
    for name in config.JSON_FILES:
        doc, st = load_json(trip.folder / f"{name}.json", name)
        trip.docs[name] = doc
        trip.status[name] = st
    return trip
