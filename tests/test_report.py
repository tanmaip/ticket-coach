# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""Stage 4 (the trip report): every event shown, no-event trips, map privacy,
coaching fallback and checks, PDF, status. No network, no API calls."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from conftest import ROOT
from tripcoach.home import Home
from tripcoach.report import build, coaching, static_map

TZ = "-06:00"
T0 = 1_796_307_680_000                       # 2026-12-03 08:21:20 CST (a Thursday)
LAT0, LON0 = 30.2672, -97.7431


def ev(i, typ, kind, category, weight="low", confidence="medium", t=60, lat=None, **kw):
    e = {"id": f"E{i:02d}", "type": typ, "kind": kind, "category": category,
         "title": typ.replace("_", " ").capitalize(), "description": f"Measured thing number {i}.",
         "start": f"2026-12-03T08:{22 + t // 60:02d}:{t % 60:02d}{TZ}", "end": f"2026-12-03T08:{22 + t // 60:02d}:{t % 60:02d}{TZ}",
         "startMs": T0 + t * 1000, "endMs": T0 + t * 1000 + 5000, "durationS": 5.0,
         "roadName": "North Elm Drive", "roadType": "secondary arterial", "city": "Testville", "county": "Example",
         "likelyAgency": ["Testville Police Department", "Texas Department of Public Safety", "Example County Sheriff's Office"],
         "likelyCourt": ["Testville Municipal Court", "Example County Justice of the Peace Court"],
         "metrics": {}, "threshold": {}, "confidence": confidence, "confidenceReason": "test reason",
         "context": [], "weight": weight, "weightReasons": [f"base {weight}: test"], "couldBeCited": None,
         "linkedEvents": [], "location": {"lat": lat if lat is not None else LAT0 + t * 1e-4, "lon": LON0}}
    e.update(kw)
    return e


def sample_events():
    return [
        ev(1, "harsh_cornering", "risk_factor", "worth_a_look", "low", t=60,
           description="Peak 0.35 g at about 20 mph. Smooth-driving tip: ease into turns."),
        ev(2, "speeding", "violation", "possible_ticket", "medium", "high", t=120,
           metrics={"acceleration": "Crossed 40 and kept accelerating gently, about 0.04 g, peaking at 45.8 mph.", "peakMph": 45.8},
           durationS=9.0, couldBeCited={"offense": "Speeding", "statute": "x", "band": "1–10 mph over"},
           context=["school_zone_active", "low_visibility"]),
        ev(3, "school_zone_speeding", "violation", "possible_ticket", "high", "low", t=180,
           couldBeCited={"offense": "Speeding in a school zone", "statute": "x", "band": "21+ mph over"}),
        ev(4, "slowed_for_school_zone", "good_habit", "good_habit", "none", t=240,
           metrics={"maxSpeedMph": 19.3, "zoneStatus": "mapped", "school": "Oak School"}),
        ev(5, "smooth_acceleration", "good_habit", "good_habit", "none", "high", t=300, metrics={"maxAccelG": 0.21}),
        ev(6, "held_the_limit", "good_habit", "good_habit", "none", "low", t=360,
           metrics={"shareAtOrUnder": 0.93, "movingMinutes": 12.0}),
    ]


def make_trip(home: Path, tid: str, events, n_points=400):
    """A trip with 02_enriched (context, route) and 03_events, as stage 3 leaves them."""
    t = home / "trips" / tid
    for d in ("01_raw", "02_enriched", "03_events"):
        (t / d).mkdir(parents=True, exist_ok=True)
    pts = [{"t_ms": T0 + i * 1000, "lat": LAT0 + i * 1e-4, "lon": LON0, "stale": False} for i in range(n_points)]
    (t / "02_enriched" / "enriched.jsonl").write_text("".join(json.dumps(p) + "\n" for p in pts))
    ctx = {"tripId": tid, "osmDataTimestamp": "2026-12-04T00:00:00Z", "jurisdictionSource": "US Census TIGER/Line 2024",
           "weather": {"source": "open-meteo", "hours": {}},
           "sun": {"m1": {"elevationDeg": 12.0}, "m2": {"elevationDeg": 13.0}}}
    (t / "02_enriched" / "context.json").write_text(json.dumps(ctx))
    counts = {"possible_ticket": 0, "worth_a_look": 0, "good_habit": 0}
    for e in events:
        counts[e["category"]] += 1
    checks = {c: {"status": "ran", "detail": ""} for c in build.CHECK_TYPES}
    checks["seat_belt"] = {"status": "not_checked", "detail": "calibration failed, low light"}
    checks["red_lights"] = {"status": "not_applicable", "detail": ""}
    doc = {"eventsVersion": "1.0", "enrichmentVersion": "1.1", "tripId": tid, "events": events, "counts": counts,
           "notChecked": [{"check": "seat_belt", "reason": "calibration failed, low light"}], "checks": checks,
           "stopSigns": [{"nodeId": 1, "outcome": "full_stop", "minSpeedMph": 0.3, "road": "Elm", "time": "x"}]}
    (t / "03_events" / "events.json").write_text(json.dumps(doc))
    ri = {"eventsVersion": "1.0", "tripId": tid,
          "trip": {"start": f"2026-12-03T08:21:20{TZ}", "end": f"2026-12-03T08:46:21{TZ}", "durationMin": 25.0,
                   "distanceKm": 15.64, "cities": ["Testville"], "counties": ["Example"], "roads": []},
          "conditions": {"weather": [{"hourUtc": "h", "description": "fog", "temperatureC": 17.1, "precipitationMm": 0,
                                      "visibilityUnder1000ft": True}], "weatherNote": "", "darkMinutes": 0, "glareFixes": 0},
          "dataQuality": {"channels": [{"channel": "gps", "usable": True, "reason": ""},
                                       {"channel": "road_camera", "usable": True, "reason": ""},
                                       {"channel": "seat_belt", "usable": False, "reason": ""}],
                          "problems": [], "postedLimitDistanceShare": 0.72},
          "counts": counts, "checks": checks, "notChecked": doc["notChecked"],
          "events": [{k: v for k, v in e.items() if k != "location"} for e in events], "stopSigns": doc["stopSigns"]}
    (t / "03_events" / "trip_report_input.json").write_text(json.dumps(ri))
    return t


@pytest.fixture
def rhome(tmp_path, monkeypatch):
    h = tmp_path / "home"
    (h / "config").mkdir(parents=True)
    shutil.copy(ROOT / "config" / "report.yaml", h / "config" / "report.yaml")
    shutil.copytree(ROOT / "templates", h / "templates")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    return Home(h)


def html_of(home, tid):
    return (home.stage_dir(tid, "report") / "report.html").read_text()


# --- Content ------------------------------------------------------------------------

def test_only_possible_tickets_get_cards_with_linked_harsh_events(rhome):
    events = sample_events()
    events[0]["metrics"] = {"peakG": 0.35, "secondsOverThreshold": 0.6, "speedMph": 20}     # E01 harsh cornering
    lone = ev(10, "harsh_braking", "risk_factor", "worth_a_look", "low", t=500, metrics={"peakG": 0.4})
    yawn = ev(11, "frequent_yawning", "risk_factor", "worth_a_look", "low", "low", t=520, metrics={"yawns": 4})
    events[1]["linkedEvents"] = ["E01"]                                                     # E02 speeding
    events[1]["weightReasons"] = ["base low: 9 s over the limit", "+1: cornering hard while speeding"]
    make_trip(rhome.root, "T1", events + [lone, yawn])
    res = build.run(rhome, "T1", offline=True, pdf=False)
    html = html_of(rhome, "T1")
    assert "appendix" not in html.lower() and "worth a look" not in html.lower()
    fix = html.split("To fix")[1]
    # Cards: school-zone speeding (high) → speeding (medium); nothing for the harsh events or yawning on their own.
    assert fix.count('<article class="card') == 2
    assert fix.index("School-zone speeding <span") < fix.index("Speeding <span") and "· 1 time<" in fix
    assert "Harsh braking" not in html and "yawn" not in html.lower()
    speeding_card = fix.split("Speeding <span")[1].split("</article>")[0]
    assert "Linked harsh driving" in speeding_card and "Hard cornering 0.35 g at 8:23 AM" in speeding_card
    assert "cornering hard while speeding" in speeding_card                                # raised the weight
    # Two tiles only.
    assert html.count('<div class="tile ') == 2 and '<div class="n">2</div><div class="l">possible tickets' in html
    assert "Thursday, Dec 3, 2026 · 8:21–8:46 AM · 25 min · 9.7 mi" in html
    assert "Example County" in html and "posted limits on 72% of distance" in html
    assert "Crossed 40 and kept accelerating gently, about 0.04 g, peaking at 45.8 mph for 9 s." in html
    assert "Testville PD → Testville Municipal Court · possibly DPS or deputy → Example County JP court" in html
    assert "Speeding · 1–10 mph over" in html
    assert "$" not in html and "fine" not in html.lower().replace("define", "")           # no fine amounts
    assert "seat belt (calibration failed, low light)" in html
    assert "coaching text unavailable" in html.lower() and "coaching text unavailable" in res["summary"]
    assert "Generated with Ticket Coach, by Tanmai Potluri" in html
    assert html.startswith("<!doctype html>")                          # licence header stays out of reports
    # Weather and light icons (inline SVG, no emoji).
    assert 'data-icon="fog"' in html and 'data-icon="sun"' in html and html.count("<svg") == 2
    # Two habits in the green box (highest confidence first), the third on the "Also" line.
    keep = html.split('class="keep"')[1].split("To fix")[0]
    assert keep.index("Smooth acceleration") < keep.index("Slowed for a school zone") < keep.index("Also:")
    legend = html.split('class="legend"')[1].split("</div>")[0]
    assert "School-zone speeding ×1" in legend and "Speeding ×1" in legend and "Harsh" not in legend


def test_icons_follow_conditions():
    assert [build.weather_icon(d) for d in ("Clear sky", "Overcast", "light rain showers", "fog", "Slight snow fall")] == \
        ["sun", "cloud", "rain", "fog", "snow"]
    assert [build.light_icon(x) for x in ("Daylight", "Dusk", "Dawn", "Night")] == ["sun", "low_sun", "low_sun", "moon"]
    for svg in build.ICONS.values():
        assert 'stroke="currentColor"' in svg and 'fill="none"' in svg and "#" not in svg      # prints in grayscale


def test_no_events_trip_still_gets_a_report_led_by_good_habits(rhome):
    habits = [e for e in sample_events() if e["kind"] == "good_habit"]
    make_trip(rhome.root, "T2", habits)
    build.run(rhome, "T2", offline=True, pdf=False)
    html = html_of(rhome, "T2")
    assert html.index("Keep doing this") < html.index("No possible tickets on this trip")
    make_trip(rhome.root, "T3", [])
    build.run(rhome, "T3", offline=True, pdf=False)
    assert "No good habits were measured" in html_of(rhome, "T3")
    assert coaching.KEEP_IT_UP in html_of(rhome, "T3")


def test_html_has_no_coordinates(rhome):
    make_trip(rhome.root, "T4", sample_events())
    build.run(rhome, "T4", offline=True, pdf=False)
    html = html_of(rhome, "T4")
    for k in ('"lat"', '"lon"', "latitude", "longitude"):
        assert k not in html
    assert f"{LAT0 + 0.01:.4f}" not in html and f"{LON0:.2f}" not in html


# --- Map ----------------------------------------------------------------------------

def test_trim_hides_ends_and_short_trips_trim_less():
    pts = [(LAT0 + i * 1e-4, LON0) for i in range(400)]       # ~11 m apart, ~4.4 km
    keep, used = static_map.trim_route(pts, 500)
    assert used == 500 and 40 <= keep[0] <= 47 and 352 <= keep[-1] <= 359
    short = pts[:40]                                          # ~430 m: trim at most a quarter each end
    keep, used = static_map.trim_route(short, 500)
    assert used < 120 and keep


def test_map_draws_offline_without_tiles(tmp_path):
    pts = [(LAT0 + i * 1e-4, LON0) for i in range(200)]
    marks = [{"lat": LAT0 + 0.01, "lon": LON0, "style": "ticket", "label": "1"},
             {"lat": LAT0 + 0.0001, "lon": LON0, "style": "look", "label": "2"}]       # inside the hidden start
    png, info = static_map.render(pts, marks, {}, tmp_path, trim=True, trim_m=500, offline=True)
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and info["trimmedM"] == 500 and info["tilesMissing"] > 0


def test_map_uses_cached_tiles_and_fetches_missing_ones(tmp_path, monkeypatch):
    from PIL import Image
    import io
    buf = io.BytesIO()
    Image.new("RGB", (256, 256), (200, 220, 200)).save(buf, "PNG")
    calls = []
    monkeypatch.setattr(static_map, "fetch_tile", lambda url: calls.append(url) or buf.getvalue())
    pts = [(LAT0 + i * 1e-4, LON0) for i in range(200)]
    cfg = {"tile_url": "https://tiles.example/{z}/{x}/{y}.png", "tile_size": 256}
    _, info = static_map.render(pts, [], cfg, tmp_path, trim=False, trim_m=0)
    assert calls and info["tilesMissing"] == 0
    n = len(calls)
    static_map.render(pts, [], cfg, tmp_path, trim=False, trim_m=0)
    assert len(calls) == n                                    # second time: all from cache/tiles


# --- Coaching -----------------------------------------------------------------------

def _split(events):
    to_fix = sorted((e for e in events if e["kind"] != "good_habit"),
                    key=lambda e: (build.WEIGHT_ORDER[e["weight"]], e["startMs"]))
    return to_fix, [e for e in events if e["kind"] == "good_habit"]


def test_coaching_without_key_uses_templates(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    to_fix, habits = _split(sample_events())
    out = coaching.coaching({"events": sample_events()}, to_fix, habits, {}, tmp_path, tmp_path)
    assert out["source"] == "template" and out["note"] == coaching.UNAVAILABLE
    assert out["oneThing"] == coaching.TIPS["school_zone_speeding"]          # highest weight
    assert set(out["howToAvoid"]) == {"E01", "E02", "E03"} and set(out["goodHabits"]) == {"E04", "E05", "E06"}


def test_dotenv_key_and_checked_claude_lines_are_used_and_cached(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    (tmp_path / ".env").write_text('# secret\nexport ANTHROPIC_API_KEY="sk-test"\n')
    assert coaching.api_key(tmp_path) == "sk-test"
    events = sample_events()
    to_fix, habits = _split(events)
    ri = {"events": events}
    answer = {"oneThing": "Slow down before school zones during bell hours.",
              "howToAvoid": [{"eventId": "E01", "text": "Brake before the turn, not in it."},
                             {"eventId": "E02", "text": "You hit 45.8 mph; ease off at 40."},          # numbers from input
                             {"eventId": "E03", "text": "You were going 63 mph, which is a $200 fine."},  # invented → rejected
                             {"eventId": "E99", "text": "Not an event."}],
              "goodHabits": [{"eventId": "E04", "text": "You kept it slow by the school."}]}
    calls = []
    monkeypatch.setattr(coaching, "call_claude", lambda key, cfg, user: calls.append((key, user)) or answer)
    out = coaching.coaching(ri, to_fix, habits, {"model": "m", "effort": "low"}, tmp_path, tmp_path / "cache")
    assert calls[0][0] == "sk-test" and '"lat"' not in calls[0][1]
    assert out["source"] == "claude" and out["oneThing"].startswith("Slow down")
    assert out["howToAvoid"]["E02"] == "You hit 45.8 mph; ease off at 40."
    assert out["howToAvoid"]["E03"] == coaching.TIPS["school_zone_speeding"]
    assert "howToAvoid:E03" in out["rejected"] and "goodHabits:E05" in out["rejected"]
    assert out["goodHabits"]["E05"] == events[4]["description"]
    coaching.coaching(ri, to_fix, habits, {"model": "m", "effort": "low"}, tmp_path, tmp_path / "cache")
    assert len(calls) == 1                                    # cached answer reused


def test_failed_call_falls_back_with_reason(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    def boom(*a):
        raise ConnectionError("offline")
    monkeypatch.setattr(coaching, "call_claude", boom)
    to_fix, habits = _split(sample_events())
    out = coaching.coaching({"events": sample_events()}, to_fix, habits, {}, tmp_path, tmp_path)
    assert out["source"] == "template" and "offline" in out["reason"]
    assert coaching.coaching({}, to_fix, habits, {}, tmp_path, tmp_path, enabled=False)["reason"] == "coaching turned off"


def test_report_with_claude_lines(rhome, monkeypatch):
    make_trip(rhome.root, "T5", sample_events())
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setattr(coaching, "call_claude", lambda *a: {"oneThing": "Leave more room in school zones.",
                                                              "howToAvoid": [], "goodHabits": []})
    res = build.run(rhome, "T5", offline=True, pdf=False)
    html = html_of(rhome, "T5")
    assert "Leave more room in school zones." in html and "coaching text unavailable" not in html.lower()
    assert "coaching by Claude" in res["summary"]


# --- Formatting ---------------------------------------------------------------------

def test_agency_line_outside_a_city():
    line = build.agency_line(["Example County Sheriff's Office", "Example County Constable", "Texas Department of Public Safety"],
                             ["Example County Justice of the Peace Court"])
    assert line == "Example County Sheriff → Example County JP court · possibly constable or DPS → same court"
    assert build.clock_range(f"2026-12-03T11:50:00{TZ}", f"2026-12-03T12:10:00{TZ}") == "11:50 AM–12:10 PM"


# --- PDF and the command line ---------------------------------------------------------

def _chromium_ok():
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            p.chromium.launch().close()
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _chromium_ok(), reason="Playwright Chromium not installed")
def test_real_pdf(rhome):
    make_trip(rhome.root, "T6", sample_events())
    build.run(rhome, "T6", offline=True, pdf=True)
    pdf = (rhome.stage_dir("T6", "report") / "report.pdf").read_bytes()
    assert pdf.startswith(b"%PDF") and b"/MediaBox [0 0 612 792]" in pdf          # US letter


def test_cli_report_refuses_without_stage3_and_goes_stale_on_config(rhome, monkeypatch, capsys):
    from tripcoach import status
    from tripcoach.cli import main
    monkeypatch.setattr(build, "html_to_pdf", lambda html, pdf: pdf.write_bytes(b"%PDF-1.4 stub"))
    make_trip(rhome.root, "T7", sample_events())
    assert main(["--home", str(rhome.root), "report", "T7"]) == 1
    assert "has not run" in capsys.readouterr().err
    # Pretend stage 3 ran (record it as done for the current files).
    status.record(rhome, "T7", "events", ok=True, **status.begin(rhome, "T7", "events"))
    status.record(rhome, "T7", "enriched", ok=True, **status.begin(rhome, "T7", "enriched"))
    monkeypatch.setattr(status, "state", lambda h, t, s, _orig=status.state: ("done", "") if s in ("enriched", "events") else _orig(h, t, s))
    assert main(["--home", str(rhome.root), "report", "T7", "--offline"]) == 0
    assert "Wrote report.html and report.pdf" in capsys.readouterr().out
    assert status.state(rhome, "T7", "report")[0] == "done"
    cfg = rhome.root / "config" / "report.yaml"
    cfg.write_text(cfg.read_text() + "\n# edited\n")
    st, why = status.state(rhome, "T7", "report")
    assert st == "stale" and "report.yaml" in why
