# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""Small hand-made trips for the tests.

``make_trip`` writes a 20-second trip folder in the app's format. Each test
overrides only what it needs (rows of one file, calibration, etc.).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Callable, Dict, List, Optional

import pytest
import socket
import urllib.parse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

START = 1_700_000_000_000
DURATION_S = 20
TRIP_ID = "T-TEST"


def gps_rows(n: int = DURATION_S, lat0: float = 40.0, step_deg: float = 0.0001) -> List[dict]:
    """One fix per second moving north by ``step_deg`` (~11.1 m) each second."""
    return [{"tripId": TRIP_ID, "timestampMs": START + i * 1000 + 200, "latitude": lat0 + i * step_deg,
             "longitude": -75.0, "speedMps": 11.1, "courseDeg": 0.0, "horizontalAccuracyM": 5.0}
            for i in range(n)]


def motion_rows(hz: int = 10) -> List[dict]:
    return [{"tripId": TRIP_ID, "timestampMs": START + k * (1000 // hz), "accelXG": 0.0, "accelYG": -1.0,
             "accelZG": 0.0, "userAccelXG": 0.0, "userAccelYG": 0.0, "userAccelZG": 0.0}
            for k in range(DURATION_S * hz)]


def driver_rows(**override) -> List[dict]:
    """One row per second; ``override`` replaces fields in every row."""
    rows = []
    for i in range(DURATION_S):
        r = {"tripId": TRIP_ID, "timestampMs": START + i * 1000, "leftEyeOpenness": 0.9, "rightEyeOpenness": 0.88,
             "eyesClosedFlag": 0, "blinkCount": 0, "yawnFlag": 0, "phoneInHandFlag": 0, "seatBeltFlag": 1,
             "faceDetectedFlag": 1, "handsOnWheelFlag": 1, "gazeYawDeg": "not_supported"}
        r.update(override)
        rows.append(r)
    return rows


def road_rows(status: str = "ok") -> List[dict]:
    rows = []
    for i in range(DURATION_S):
        r = {"tripId": TRIP_ID, "timestampMs": START + i * 1000, "roadStatus": status}
        if status == "ok":
            r.update({"leadVehicleFlag": 0, "laneOffsetM": 0.1, "trafficFlow": "free_flow"})
        else:
            r.update({"leadVehicleFlag": "not_detected", "laneOffsetM": "not_detected", "trafficFlow": "free_flow"})
        rows.append(r)
    return rows


def health_rows() -> List[dict]:
    return [{"tripId": TRIP_ID, "timestampMs": START + i * 1000, "batteryLevel": 0.9 - i * 0.001,
             "thermalState": "nominal", "event": "interval"} for i in range(0, DURATION_S, 5)]


def calibration(face="calibrated", hands="calibrated", phone="calibrated", belt="calibrated") -> Dict:
    return {"ran": True, "face": {"status": face}, "hands": {"status": hands},
            "phone_in_hand": {"status": phone}, "seat_belt": {"status": belt}}


def metadata(**override) -> Dict:
    m = {"trip_id": TRIP_ID, "trip_start_ms": START, "trip_end_ms": START + DURATION_S * 1000,
         "calibration": calibration(), "heat_events": []}
    m.update(override)
    return m


def write_jsonl(path: Path, rows: Optional[List[dict]]):
    """None → file not written (missing); [] → empty file."""
    if rows is None:
        return
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


@pytest.fixture
def make_trip(tmp_path) -> Callable[..., Path]:
    """Build a trip folder. Pass a file's rows/doc to replace it, or None to leave it out."""
    def _make(name="trip", *, gps=..., motion=..., driver=..., road=..., phone_health=...,
              meta=..., safety_score=..., raw: Optional[Dict[str, str]] = None) -> Path:
        folder = tmp_path / name
        folder.mkdir()
        write_jsonl(folder / "gps.jsonl", gps_rows() if gps is ... else gps)
        write_jsonl(folder / "motion.jsonl", motion_rows() if motion is ... else motion)
        write_jsonl(folder / "driver.jsonl", driver_rows() if driver is ... else driver)
        write_jsonl(folder / "road.jsonl", road_rows() if road is ... else road)
        write_jsonl(folder / "phone_health.jsonl", health_rows() if phone_health is ... else phone_health)
        m = metadata() if meta is ... else meta
        if m is not None:
            (folder / "metadata.json").write_text(json.dumps(m))
        ss = {"totalDistanceDrivenMeters": 211} if safety_score is ... else safety_score
        if ss is not None:
            (folder / "safety_score.json").write_text(json.dumps(ss))
        (folder / "safety_events.json").write_text(json.dumps({"data": [], "pagination": {"endCursor": "", "hasNextPage": False}}))
        (folder / "markers.json").write_text("[]")
        for fname, text in (raw or {}).items():
            (folder / fname).write_text(text)
        return folder
    return _make


@pytest.fixture
def run(tmp_path):
    """Analyse a trip folder; returns (report, summary text, output folder)."""
    from trip_analysis import analyze

    def _run(folder: Path):
        out = tmp_path / f"out_{folder.name}"
        report, text = analyze(folder, out)
        return report, text, out
    return _run


def channel(report: Dict, name: str) -> Dict:
    return next(c for c in report["channels_usable"] if c["channel"] == name)


# --- No network; fixture answers (shared by enrichment and tripcoach tests) -------------

FIX = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("a test tried to open a network connection")
    monkeypatch.setattr(socket.socket, "connect", refuse)


@pytest.fixture
def fake_fetch(monkeypatch):
    """Serve Overpass / Open-Meteo from fixtures; records every call."""
    from pipeline.enrich import http
    calls = []

    def fetch(url, *, data, http_cfg):
        calls.append(url)
        if "overpass" in url:
            return (FIX / "overpass_test_area.json").read_bytes()
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        day = q["start_date"][0]
        archive = "archive" in url
        tmpl = json.loads((FIX / ("open_meteo_archive_2026-11-01.json" if archive
                                  else "open_meteo_forecast_2026-12-01.json")).read_text())
        tmpl["hourly"]["time"] = [f"{day}T{h:02d}:00" for h in range(24)]
        asked = q["hourly"][0].split(",")
        tmpl["hourly"] = {k: v for k, v in tmpl["hourly"].items() if k == "time" or k in asked}
        return json.dumps(tmpl).encode()

    monkeypatch.setattr(http, "fetch", fetch)
    return calls
