# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""Tests for step one of the trip analysis (run with: pytest)."""
from __future__ import annotations

import csv
import json

import pandas as pd
import pytest

from conftest import DURATION_S, ROOT, START, TRIP_ID, calibration, channel, driver_rows, metadata, road_rows
from trip_analysis.values import numeric, value_breakdown

ALL = ["gps", "motion", "face", "phone_in_hand", "seat_belt", "hands_on_wheel", "road_camera"]


def usable(report):
    return {c["channel"]: c["usable"] for c in report["channels_usable"]}


def test_healthy_trip_all_channels_usable(make_trip, run):
    report, text, out = run(make_trip())
    assert usable(report) == {c: True for c in ALL}
    assert report["errors"] == []
    assert report["trip_window"]["duration_s"] == DURATION_S
    assert (out / "data_quality.json").exists() and (out / "aligned_1hz.csv").exists()
    assert "Usable channels: gps, motion, face" in text


# --- Empty and missing files -------------------------------------------------

def test_empty_motion_file_is_reported_and_unusable(make_trip, run):
    report, _, _ = run(make_trip(motion=[]))
    f = report["files"]["motion"]
    assert f["exists"] and f["empty"] and f["rows"] == 0
    m = channel(report, "motion")
    assert m["usable"] is False and "empty" in m["reason"]
    # everything else is unaffected
    assert all(v for k, v in usable(report).items() if k != "motion")


def test_empty_driver_file_makes_all_driver_channels_unusable(make_trip, run):
    report, _, out = run(make_trip(driver=[]))
    for name in ["face", "phone_in_hand", "seat_belt", "hands_on_wheel"]:
        assert channel(report, name)["usable"] is False
    assert usable(report)["gps"] and usable(report)["road_camera"]
    assert len(pd.read_csv(out / "aligned_1hz.csv")) == DURATION_S


def test_missing_files_do_not_crash(make_trip, run):
    folder = make_trip(gps=None, motion=None, driver=None, road=None, phone_health=None, safety_score=None)
    (folder / "markers.json").unlink()
    report, text, out = run(folder)
    assert report["files"]["gps"]["exists"] is False
    assert report["files"]["markers"]["error"] == "file missing"
    assert not any(usable(report).values())
    assert report["errors"] == []
    assert "Biggest data problems" in text


def test_missing_trip_folder_is_recorded(tmp_path, run):
    report, _, _ = run(tmp_path / "does_not_exist")
    assert any("trip folder not found" in e for e in report["errors"])


def test_bad_json_lines_are_skipped_and_counted(make_trip, run):
    lines = "".join(json.dumps(r) + "\n" for r in driver_rows()) + "{not json\n[1, 2]\n"
    report, _, _ = run(make_trip(raw={"driver.jsonl": lines}))
    assert report["files"]["driver"]["bad_lines"] == 2
    assert report["files"]["driver"]["rows"] == DURATION_S


# --- not_calibrated / not_detected stay text and count as missing ------------

def test_not_calibrated_values_make_channel_unusable(make_trip, run):
    folder = make_trip(driver=driver_rows(phoneInHandFlag="not_calibrated"),
                       meta=metadata(calibration=calibration(phone="not_calibrated")))
    report, _, out = run(folder)
    ph = channel(report, "phone_in_hand")
    assert ph["usable"] is False
    assert "not_calibrated" in ph["reason"]
    share = report["driver"]["fields"]["phone_in_hand"]
    assert share["real"] == 0.0 and share["not_calibrated"] == 1.0
    # The aligned table keeps the text, it never becomes 0.
    with open(out / "aligned_1hz.csv") as fh:
        col = [row["phoneInHandFlag"] for row in csv.DictReader(fh)]
    assert set(col) == {"not_calibrated"}
    # Other driver channels are fine.
    assert channel(report, "face")["usable"] and channel(report, "seat_belt")["usable"]


def test_not_detected_values_without_calibration_problem_still_unusable(make_trip, run):
    report, _, _ = run(make_trip(driver=driver_rows(seatBeltFlag="not_detected")))
    sb = channel(report, "seat_belt")
    assert sb["usable"] is False and "only 0%" in sb["reason"]


def test_failed_calibration_overrides_good_values(make_trip, run):
    report, _, _ = run(make_trip(meta=metadata(calibration=calibration(hands="low_light"))))
    h = channel(report, "hands_on_wheel")
    assert h["usable"] is False and "low_light" in h["reason"]


def test_sentinels_are_never_numbers():
    s = pd.Series([1, 0, "not_calibrated", "not_detected", "not_supported", None, 0.5])
    n = numeric(s)
    assert n.isna().tolist() == [False, False, True, True, True, True, False]
    assert (n == 0).tolist() == [False, True, False, False, False, False, False]   # only the real 0 is zero
    b = value_breakdown(s)
    assert b["real"] == pytest.approx(3 / 7, abs=1e-3)


# --- GPS ---------------------------------------------------------------------

def test_stale_gps_fix_before_trip_start_is_dropped(make_trip, run):
    from conftest import gps_rows
    stale = {"tripId": TRIP_ID, "timestampMs": START - 30_000, "latitude": 41.0, "longitude": -75.0,
             "speedMps": 0.0, "courseDeg": None, "horizontalAccuracyM": 8.0}
    report, _, _ = run(make_trip(gps=[stale] + gps_rows()))
    g = report["gps"]
    assert g["dropped_fixes"]["before_trip_start"] == 1
    assert g["kept_fixes"] == DURATION_S
    assert report["files"]["gps"]["rows_outside_trip_window"] == 1
    # The stale fix is ~111 km away; it must not be in the distance (19 steps of ~11.1 m).
    assert g["distance_m"] == pytest.approx(19 * 11.12, rel=0.01)
    assert channel(report, "gps")["usable"]


def test_drop_reasons_and_null_speed_is_kept(make_trip, run):
    from conftest import gps_rows
    rows = gps_rows()
    rows[3]["horizontalAccuracyM"] = 35.0
    rows[4]["horizontalAccuracyM"] = None
    rows[5]["speedMps"] = None
    rows[6]["latitude"] = "not_detected"
    report, _, _ = run(make_trip(gps=rows))
    g = report["gps"]
    assert g["dropped_fixes"] == {"before_trip_start": 0, "after_trip_end": 0, "missing_position": 1, "poor_accuracy": 2}
    assert g["kept_fixes"] == DURATION_S - 3 and g["kept_invalid_speed"] == 1


def test_distance_is_compared_with_app_distance(make_trip, run):
    report, _, _ = run(make_trip(safety_score={"totalDistanceDrivenMeters": 100}))
    g = report["gps"]
    assert g["app_total_distance_driven_m"] == 100
    assert g["distance_difference_share"] > 1.0
    assert any("gps distance" in p["problem"] for p in report["problems"])


def test_gps_carried_forward_at_most_three_seconds(make_trip, run):
    from conftest import gps_rows
    rows = [r for i, r in enumerate(gps_rows()) if i in (0, 10)]
    report, _, out = run(make_trip(gps=rows))
    df = pd.read_csv(out / "aligned_1hz.csv")
    lat = df["latitude"]
    assert lat[:4].notna().all()            # t=0 real, t=1..3 carried
    assert lat[4:10].isna().all()           # then empty, never invented
    assert lat[10] == pytest.approx(40.001)
    assert report["gps"]["no_fix_gaps"]["count"] >= 1


# --- Road camera ---------------------------------------------------------------

def test_road_dropped_for_heat_whole_trip(make_trip, run):
    heat = [{"time": "x", "time_ms": START, "thermal_state": "serious", "action": "road_dropped_heat"}]
    report, text, out = run(make_trip(road=road_rows("dropped_heat"), meta=metadata(heat_events=heat)))
    rc = channel(report, "road_camera")
    assert rc["usable"] is False and "dropped_heat" in rc["reason"]
    assert report["road"]["dropped_heat_share"] == 1.0 and report["road"]["active_share"] == 0.0
    assert report["road"]["field_real_share"]["leadVehicleFlag"] == 0.0
    assert report["phone_health"]["heat_events"] == heat
    # Driver and sensors are still usable.
    assert all(v for k, v in usable(report).items() if k != "road_camera")
    df = pd.read_csv(out / "aligned_1hz.csv")
    assert set(df["roadStatus"]) == {"dropped_heat"}


def test_road_not_supported_is_unusable(make_trip, run):
    report, _, _ = run(make_trip(road=road_rows("not_supported")))
    assert channel(report, "road_camera")["usable"] is False


# --- Time window -------------------------------------------------------------

def test_missing_end_time_falls_back_to_data(make_trip, run):
    m = metadata()
    del m["trip_end_ms"]
    report, _, _ = run(make_trip(meta=m))
    w = report["trip_window"]
    assert w["end_source"] == "data" and w["notes"]
    assert any("trip_end_ms" in p["problem"] for p in report["problems"])


def test_rows_outside_window_are_counted_and_t_is_seconds(make_trip, run):
    rows = driver_rows()
    rows.append({**rows[-1], "timestampMs": START + 60_000})
    report, _, out = run(make_trip(driver=rows))
    assert report["files"]["driver"]["rows_outside_trip_window"] == 1
    df = pd.read_csv(out / "aligned_1hz.csv")
    assert df["t"].tolist() == list(range(DURATION_S))


# --- Road camera --------------------------------------------------------------------

def test_road_status_ok_but_no_frames_is_unusable(make_trip, run):
    rows = road_rows("ok")
    for i, r in enumerate(rows):
        r["roadFrameCount"] = 5 if i < 3 else 0          # camera paused after 3 s, status stays "ok"
    report, _, _ = run(make_trip(road=rows))
    rc = channel(report, "road_camera")
    assert rc["usable"] is False and rc["coverage"] == pytest.approx(3 / DURATION_S)


# --- Fixes without a valid speed ---------------------------------------------------

def test_stationary_sequence_with_speed_minus_one_keeps_all_positions(make_trip, run):
    from conftest import gps_rows
    from trip_analysis import load_trip
    from trip_analysis.gps import clean_gps
    from trip_analysis.timebase import add_t, trip_window
    rows = gps_rows(step_deg=0.0)                     # parked: same position every second
    for i, r in enumerate(rows):
        r["speedMps"] = -1.0
        r["courseDeg"] = None
        r["horizontalAccuracyM"] = 4.0 + (i % 2) * 0.5   # live fixes: the accuracy estimate changes
    folder = make_trip(gps=rows)
    report, _, out = run(folder)
    g = report["gps"]
    assert g["kept_fixes"] == DURATION_S and g["dropped_total"] == 0 and g["kept_invalid_speed"] == DURATION_S
    trip = load_trip(folder); w = trip_window(trip); add_t(trip, w)
    clean = clean_gps(trip.table("gps"), w, None).clean
    assert (~clean["speedValid"]).all() and clean["speedMps"].isna().all()
    # Position speed: 0 mph between identical positions, except the first fix (no previous one).
    assert clean["speedFromPositionMph"].iloc[0] != clean["speedFromPositionMph"].iloc[0]   # NaN
    assert (clean["speedFromPositionMph"].iloc[1:] == 0.0).all()
    assert set(clean["speedSource"].iloc[1:]) == {"position_delta"} and clean["speedSource"].iloc[0] is None
    # The aligned table has every position but no speed.
    df = pd.read_csv(out / "aligned_1hz.csv")
    assert df["latitude"].notna().all() and df["speedMps"].isna().all()


def test_gap_from_null_speed_fixes_no_longer_appears(make_trip, run):
    from conftest import gps_rows
    rows = gps_rows()
    for r in rows[5:13]:                              # 8 s of fixes with no speed
        r["speedMps"] = None
    report, _, _ = run(make_trip(gps=rows))
    assert report["gps"]["no_fix_gaps"]["count"] == 0
    assert report["gps"]["kept_fixes"] == DURATION_S
    assert channel(report, "gps")["coverage"] == 1.0


def test_position_speed_needs_good_accuracy_and_short_gap(make_trip, run):
    from conftest import gps_rows
    from trip_analysis import load_trip
    from trip_analysis.gps import clean_gps
    from trip_analysis.timebase import add_t, trip_window
    rows = gps_rows()                                 # 11.1 m per second ≈ 24.9 mph
    late = rows[14]
    for r in (rows[5], rows[9], late):
        r["speedMps"] = None
    rows[8]["horizontalAccuracyM"] = 15.0             # previous fix of 9 is too inaccurate
    del rows[13]                                       # previous kept fix of `late` is now 12 ...
    rows[12]["timestampMs"] -= 500                     # ... 2.5 s earlier
    folder = make_trip(gps=rows)
    trip = load_trip(folder); w = trip_window(trip); add_t(trip, w)
    c = clean_gps(trip.table("gps"), w, None).clean.set_index("timestampMs")
    t = lambda i: rows[i]["timestampMs"]
    assert c.loc[t(5), "speedSource"] == "position_delta"
    assert c.loc[t(5), "speedFromPositionMph"] == pytest.approx(24.9, abs=0.3)
    assert c.loc[t(9), "speedSource"] is None and c.loc[t(9), "speedFromPositionMph"] != c.loc[t(9), "speedFromPositionMph"]
    assert c.loc[late["timestampMs"], "speedSource"] is None   # 2.5 s since the previous kept fix
    assert c.loc[t(4), "speedSource"] == "gps_doppler"


# --- Stale fixes, position-speed noise, gaps while moving ----------------------------

def _clean(folder):
    from trip_analysis import load_trip
    from trip_analysis.gps import clean_gps
    from trip_analysis.timebase import add_t, trip_window
    trip = load_trip(folder); w = trip_window(trip); add_t(trip, w)
    return clean_gps(trip.table("gps"), w, None)


def test_run_of_identical_cached_fixes_is_stale(make_trip, run):
    from conftest import gps_rows
    rows = gps_rows()
    for i in range(11, 15):                          # 4 s of the phone repeating fix 10
        rows[i].update({k: rows[10][k] for k in ("latitude", "longitude", "horizontalAccuracyM", "speedMps")})
    folder = make_trip(gps=rows)
    res = _clean(folder)
    assert res.stale == 4 and res.clean["stale"].sum() == 4
    assert not res.clean.loc[res.clean["stale"], "speedValid"].any()
    report, _, out = run(folder)
    g = report["gps"]
    assert g["stale_fixes"] == 4 and g["kept_fixes"] == DURATION_S
    # Distance comes from fresh fixes only: 10 → 15 is one 5-step jump, total still ~19 steps.
    assert g["distance_m"] == pytest.approx(19 * 11.12, rel=0.01)
    # The repeated fixes do not hide a gap: fix 10 → 15 is 5 s without a new fix, while moving.
    assert g["no_fix_gaps_while_moving"]["count"] == 1
    assert g["no_fix_gaps_while_moving"]["longest_seconds"] == pytest.approx(5.0, abs=0.01)


def test_position_speed_null_when_move_is_within_noise(make_trip):
    from conftest import gps_rows
    rows = gps_rows(step_deg=7 / 111_195)            # 7 m per second
    for r in rows:
        r["speedMps"] = None
        r["horizontalAccuracyM"] = 8.0               # 7 m < 2 × 8 m: could be noise
    c = _clean(make_trip(gps=rows)).clean
    assert c["speedFromPositionMph"].isna().all() and c["speedSource"].isna().all()
    for r in rows:
        r["horizontalAccuracyM"] = 5.0               # both ≤ 5 m: trusted
    c = _clean(make_trip("fine", gps=rows)).clean
    assert c["speedFromPositionMph"].iloc[1:].round(1).eq(round(7 * 2.23694, 1)).all()


def test_gaps_split_into_moving_and_stationary(make_trip, run):
    from conftest import gps_rows
    rows = gps_rows()
    for r in rows[:8]:
        r["speedMps"] = 0.0                          # parked for the first 8 s ...
    del rows[3:7]                                    # ... with a 5 s gap while parked
    del rows[12:17]                                  # and a 6 s gap while driving at 11 m/s
    report, _, _ = run(make_trip(gps=rows))
    g = report["gps"]
    assert g["no_fix_gaps_while_stationary"]["count"] == 1
    assert g["no_fix_gaps_while_moving"]["count"] == 1
    probs = [p["problem"] for p in report["problems"]]
    assert any("while moving" in p for p in probs)
