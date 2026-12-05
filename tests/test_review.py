# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""Review: grouped questions, answers changing the report, confirmed school zones,
the local web page, the terminal fallback, and `run` stopping before the report."""
from __future__ import annotations

import json
import socket
import urllib.request

import pytest

from test_report import LAT0, LON0, T0, build, ev, html_of, make_trip, rhome, sample_events  # noqa: F401
from tripcoach import review

_REAL_CONNECT = socket.socket.connect          # captured before the no-network fixture patches it


def phone_ev(i, t, road, zone=False):
    cite = {"offense": "Use of a wireless device in an active school crossing zone", "statute": "x"} if zone else None
    return ev(i, "phone_use", "risk_factor", "worth_a_look", "low", "low", t=t, roadName=road,
              needsReview=True, reviewKey="phone_use", reviewReasons=["phone detector not verified"],
              ifConfirmed={"kind": "violation" if zone else "risk_factor", "weight": "high" if zone else "medium",
                           "couldBeCited": cite},
              metrics={"durationS": 6.0, "maxSpeedMph": 30.0, "inActiveSchoolZone": zone})


def zone_obs(i, t, zone_id="way/77", school="Oak Elementary"):
    e = ev(i, "school_zone_speeding", "violation", "possible_ticket", "low", "low", t=t, roadName="Cedar Road",
           needsReview=True, reviewKey=f"school_zone|{zone_id}", reviewReasons=["candidate school zone"],
           couldBeCited=None, ifConfirmed={"kind": "violation", "weight": "high",
                                           "couldBeCited": {"offense": "Speeding in a school zone", "statute": "x",
                                                            "band": "16–20 mph over"}},
           metrics={"peakMph": 38.0, "zoneLimitMph": 20.0, "peakMphOver": 18.0, "durationS": 20.0,
                    "zoneStatus": "candidate", "school": school, "zoneId": zone_id, "wayIds": [1234, 5678]})
    e["id"] = f"O{i:02d}"
    return e


def review_trip(home, tid="R1"):
    events = sample_events() + [phone_ev(7, 400, "Oak Parkway", zone=True),
                                phone_ev(8, 470, "Oak Parkway"), phone_ev(9, 560, "State Highway 99")]
    t = make_trip(home.root, tid, events)
    doc = json.loads((t / "03_events" / "events.json").read_text())
    doc["observations"] = [zone_obs(1, 600)]
    (t / "03_events" / "events.json").write_text(json.dumps(doc))
    (home.root / "config" / "confirmed_zones.yaml").write_text(
        "# Limits and zones you confirmed.\nspeed_limits: {}\n\nschool_zones: {}\n#  \"way/1\":   # example\n")
    review.refresh(home, tid, doc, t / "03_events")
    return t, doc


def test_questions_are_grouped_one_per_group_and_place(rhome):
    _, doc = review_trip(rhome)
    qs = review.load(rhome, "R1")["questions"]
    assert [q["key"] for q in qs] == ["phone_use", "school_zone|way/77"]
    ph = qs[0]
    assert ph["text"] == ("Phone in hand: 3 times, mostly on Oak Parkway and State Highway 99. "
                          "Were you holding the phone?")
    assert ph["options"] == "yes_no_some" and ph["eventIds"] == ["E07", "E08", "E09"]
    assert qs[1]["text"].startswith("Possible school zone on Cedar Road near Oak Elementary, ")
    assert qs[1]["text"].endswith("Were the zone lights flashing?")
    # High- and medium-confidence events are not asked about.
    assert not any(e["id"] in q["eventIds"] for q in qs for e in sample_events())


def test_unanswered_items_are_unconfirmed_and_never_counted(rhome):
    review_trip(rhome)
    build.run(rhome, "R1", offline=True, pdf=False)
    html = html_of(rhome, "R1")
    main = html.split('class="appendix"')[0]
    assert '<div class="n">2</div><div class="l">possible tickets' in main          # E02, E03 only
    # Only items that would be tickets if confirmed: the school-zone phone use and the possible zone.
    assert "Unconfirmed (2, not counted as tickets)" in main
    assert "phone in hand ×1" in main and "possible school zone ×1 (limit not confirmed)" in main
    assert "2 questions open" in main and "Phone in hand <span" not in main          # no card


def test_answers_change_the_report(rhome):
    review_trip(rhome)
    review.answer(rhome, "R1", {"phone_use": "yes", "school_zone|way/77": "no"})
    build.run(rhome, "R1", offline=True, pdf=False)
    main = html_of(rhome, "R1").split('class="appendix"')[0]
    # Phone confirmed: confidence low → medium; the school-zone one becomes a possible ticket (the other
    # two stay risk factors, which the report does not show).
    assert "Phone in hand <span" in main and "· 1 time" in main
    assert '<div class="n">3</div><div class="l">possible tickets' in main
    assert "Use of a wireless device in an active school crossing zone" in main
    assert "Dismissed by driver:</b> school-zone speeding ×1 (limit not confirmed)" in main
    assert "Unconfirmed (0, not counted as tickets)" in main
    applied = review.apply(json.loads((rhome.stage_dir("R1", "events") / "events.json").read_text()),
                           review.load(rhome, "R1"))
    ph = [e for e in applied["counted"] if e["type"] == "phone_use"]
    assert {e["confidence"] for e in ph} == {"medium"} and {e["reviewStatus"] for e in ph} == {"confirmed"}
    assert [e["id"] for e in applied["dismissed"]] == ["O01"]
    # "some" and "not sure" stay unconfirmed.
    review.answer(rhome, "R1", {"phone_use": "some"})
    applied = review.apply(json.loads((rhome.stage_dir("R1", "events") / "events.json").read_text()),
                           review.load(rhome, "R1"))
    assert {e["id"] for e in applied["unconfirmed"]} == {"E07", "E08", "E09"}


def test_yes_flashing_saves_the_zone_and_it_is_never_asked_again(rhome):
    t, doc = review_trip(rhome)
    review.answer(rhome, "R1", {"school_zone|way/77": "yes"})
    text = (rhome.root / "config" / "confirmed_zones.yaml").read_text()
    assert text.startswith("# Limits and zones you confirmed.") and '#  "way/1":   # example' in text   # comments kept
    from tripcoach.detect.core import load_yaml
    z = load_yaml(rhome.root / "config" / "confirmed_zones.yaml")["school_zones"]["way/77"]
    assert z["limit_mph"] == 20 and z["way_ids"] == [1234, 5678] and str(z["seen_date"]) == "2026-12-03"
    assert "flashing" in z["note"]
    # A rerun of stage 3 (or a later trip through the same zone) does not ask again.
    review.refresh(rhome, "R1", doc, t / "03_events", previous=t / "03_events" / "review.json")
    assert [q["key"] for q in review.load(rhome, "R1")["questions"]] == ["phone_use"]
    assert review.confirm_zone(rhome, {"zoneId": "way/77"}, "R1") is False           # never duplicated


def test_answers_survive_a_stage3_rerun(rhome):
    t, doc = review_trip(rhome)
    review.answer(rhome, "R1", {"phone_use": "no"})
    prev = t / "03_events" / "review.json"
    saved = prev.read_text()
    (t / "03_events" / "review.json").unlink()
    new_dir = t / "03_events.tmp"
    new_dir.mkdir()
    prev.write_text(saved)
    review.refresh(rhome, "R1", doc, new_dir, previous=prev)
    q = json.loads((new_dir / "review.json").read_text())["questions"]
    assert next(x for x in q if x["key"] == "phone_use")["answer"] == "no"


def test_terminal_fallback(rhome):
    review_trip(rhome)
    replies = iter(["s", "x", "?"])                 # some; an invalid letter; not sure
    out = []
    data = review.ask_cli(rhome, "R1", inp=lambda _: next(replies), out=out.append)
    assert {q["key"]: q["answer"] for q in data["questions"]} == {"phone_use": "some", "school_zone|way/77": "not_sure"}
    assert any("Please answer" in o for o in out)


def test_local_web_page_saves_answers(rhome, monkeypatch):
    monkeypatch.setattr(socket.socket, "connect", _REAL_CONNECT)        # localhost only
    review_trip(rhome)
    server = review.make_server(rhome, "R1")
    import threading
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    try:
        page = urllib.request.urlopen(url, timeout=5).read().decode()
        assert "Were you holding the phone?" in page and "Yes, flashing" in page and "Save" in page
        req = urllib.request.Request(url + "save", data=json.dumps({"answers": {"phone_use": "no"}}).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        assert urllib.request.urlopen(req, timeout=5).read() == b"saved"
        assert server.saved.is_set()
        bad = urllib.request.Request(url + "save", data=json.dumps({"answers": {"phone_use": "maybe"}}).encode(),
                                     method="POST")
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(bad, timeout=5)
    finally:
        server.shutdown()
        server.server_close()
    assert review.load(rhome, "R1")["questions"][0]["answer"] == "no"


def test_run_stops_before_the_report_until_reviewed(rhome, monkeypatch, capsys):
    from tripcoach import status
    from tripcoach.cli import main
    monkeypatch.setattr(build, "html_to_pdf", lambda html, pdf: pdf.write_bytes(b"%PDF-1.4 stub"))
    review_trip(rhome)
    monkeypatch.setattr(status, "state", lambda h, t, s, _o=status.state: ("done", "") if s != "report" else _o(h, t, s))
    home = ["--home", str(rhome.root)]
    assert main(home + ["run", "R1", "--offline"]) == 0
    out = capsys.readouterr().out
    assert "Stopped before the report: 2 review questions to answer" in out
    assert not (rhome.stage_dir("R1", "report") / "report.html").exists()
    assert main(home + ["run", "R1", "--offline", "--skip-review"]) == 0
    assert "2 unconfirmed" in capsys.readouterr().out
    review.answer(rhome, "R1", {"phone_use": "no", "school_zone|way/77": "not_sure"})
    assert main(home + ["run", "R1", "--offline"]) == 0          # answers changed → report stale → rebuilt
    assert "Wrote report.html" in capsys.readouterr().out


def test_grouping_caps_cards_and_map_dots(rhome):
    cite = {"offense": "x", "statute": "x"}
    types = ["speeding", "school_zone_speeding", "rolling_stop", "ran_stop_sign", "following_too_closely",
             "red_light", "wrong_way"]
    events = [ev(i + 1, t, "violation", "possible_ticket", "medium", t=60 + i * 30, couldBeCited=cite)
              for i, t in enumerate(types)]
    events += [ev(20 + k, "speeding", "violation", "possible_ticket", "low", t=400 + k * 90, couldBeCited=cite)
               for k in range(3)]
    events += [ev(30, "harsh_cornering", "risk_factor", "worth_a_look", "low", t=900)]
    events += [e for e in sample_events() if e["kind"] == "good_habit"]
    make_trip(rhome.root, "G1", events)
    build.run(rhome, "G1", offline=True, pdf=False)
    main = html_of(rhome, "G1")
    assert main.count('<article class="card') == 5
    assert "Speeding <span class=\"sub\">· 4 times" in main
    assert "More possible tickets: " in main                       # the 2 types past 5 cards are named
    from tripcoach.report.build import markers, view
    doc = json.loads((rhome.stage_dir("G1", "events") / "events.json").read_text())
    applied = review.apply(doc, {"questions": []})
    v = view("G1", doc, json.loads((rhome.stage_dir("G1", "events") / "trip_report_input.json").read_text()),
             {"sun": {}}, applied, {}, {"oneThing": "", "howToAvoid": {}, "goodHabits": {}}, None, {})
    dots = markers(v, applied)
    assert len(dots) <= 8 and sum(d["style"] == "ticket" for d in dots) == 5 and all(d["style"] != "look" for d in dots)
