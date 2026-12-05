# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""Review: the driver confirms or dismisses doubtful events before anything counts.

Stage 3 marks doubtful events (``needsReview``) and review-only observations:
- any low-confidence event;
- any event from an unverified detector (phone in hand, yawning);
- a candidate school zone (a school within 300 m, no mapped or confirmed rule);
- a red light seen in fewer than 2 camera frames.

Questions are grouped, one per group and place (``reviewKey``):
"Phone in hand: 14 times, mostly on Oak Parkway and State Highway 99.
Were you holding the phone?"  yes / no / some.

Answers (03_events/review.json):
- yes: the group's confidence rises one level and it can count;
- no: the events are dismissed ("Dismissed by driver");
- not sure / some / unanswered: shown as "Unconfirmed", never counted as possible tickets.
A "yes, flashing" answer on a school zone is also saved to config/confirmed_zones.yaml
with the date, so later trips (and this one, once rerun) treat the zone as confirmed.
A zone already in that file is never asked about again.
"""
from __future__ import annotations

import html
import json
import threading
import webbrowser
from collections import Counter
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional

from .detect.core import CONFIDENCES, load_yaml
from .home import Home

LABEL = {
    "speeding": "Speeding", "school_zone_speeding": "School-zone speeding", "rolling_stop": "Rolling stop",
    "ran_stop_sign": "Ran a stop sign", "red_light": "Red light", "right_on_red_without_stop": "Right on red without stopping",
    "following_too_closely": "Following too closely", "phone_use": "Phone in hand", "no_seat_belt": "No seat belt",
    "wrong_way": "Wrong way", "prohibited_turn": "Prohibited turn", "harsh_acceleration": "Harsh acceleration",
    "harsh_braking": "Harsh braking", "harsh_cornering": "Harsh cornering", "eyes_closed": "Eyes closed",
    "frequent_yawning": "Frequent yawning",
}
OPTIONS = {"yes_no_some": [("yes", "Yes"), ("no", "No"), ("some", "Some of them")],
           "zone": [("yes", "Yes, flashing"), ("no", "No"), ("not_sure", "Not sure")],
           "default": [("yes", "Yes"), ("no", "No"), ("not_sure", "Not sure")]}


def clock(iso: str) -> str:
    d = datetime.fromisoformat(iso)
    return f"{d.hour % 12 or 12}:{d.minute:02d}"


def _ampm(iso: str) -> str:
    return "AM" if datetime.fromisoformat(iso).hour < 12 else "PM"


def _span(items: List[Dict[str, Any]]) -> str:
    a, b = items[0]["start"], items[-1]["end"]
    if clock(a) == clock(b):
        return f"{clock(a)} {_ampm(a)}"
    return f"{clock(a)}–{clock(b)} {_ampm(b)}"


def _roads(items: List[Dict[str, Any]]) -> str:
    c = Counter(e.get("roadName") or "an unnamed road" for e in items)
    top = [r for r, _ in c.most_common(2)]
    return " and ".join(top)


# --- Questions ------------------------------------------------------------------------

def build_questions(doc: Dict[str, Any], confirmed: Dict[str, Any]) -> List[Dict[str, Any]]:
    """One question per review key, in time order of the first event."""
    zones_done = {str(k) for k in ((confirmed or {}).get("school_zones") or {})}
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for e in list(doc.get("events") or []) + list(doc.get("observations") or []):
        if e.get("needsReview") and e.get("reviewKey"):
            groups.setdefault(e["reviewKey"], []).append(e)
    out = []
    for key, items in sorted(groups.items(), key=lambda kv: min(e["startMs"] for e in kv[1])):
        items.sort(key=lambda e: e["startMs"])
        n = len(items)
        times = f"{n} time{'s' if n != 1 else ''}"
        typ = items[0]["type"]
        label = LABEL.get(typ, typ.replace("_", " ").capitalize())
        q = {"key": key, "type": typ, "eventIds": [e["id"] for e in items], "count": n,
             "reasons": sorted({r for e in items for r in e.get("reviewReasons") or []}), "answer": None,
             "answeredAt": None}
        if key.startswith("school_zone|"):
            zone_id = key.split("|", 1)[1]
            if zone_id in zones_done:
                continue                                   # already confirmed: never re-ask
            m = items[0]["metrics"]
            q.update(kind="school_zone", options="zone",
                     text=f"Possible school zone on {_roads(items)} near {m.get('school') or 'a school'}, "
                          f"{_span(items)}. Were the zone lights flashing?",
                     zone={"zoneId": zone_id, "school": m.get("school"), "limitMph": m.get("zoneLimitMph"),
                           "wayIds": sorted({w for e in items for w in (e["metrics"].get("wayIds") or e.get("osmWayIds") or [])}),
                           "date": items[0]["start"][:10]})
        elif key == "phone_use":
            q.update(kind="detector", options="yes_no_some",
                     text=f"Phone in hand: {times}, mostly on {_roads(items)}. Were you holding the phone?")
        elif key == "frequent_yawning":
            q.update(kind="detector", options="default",
                     text=f"Frequent yawning: {times} ({_span(items)}). Were you yawning a lot "
                          f"(not talking or singing)?")
        elif key.startswith("red_light|"):
            q.update(kind="red_light", options="default",
                     text=f"Red light on {_roads(items)} at {_span(items)}, seen in only one camera frame. "
                          f"Was the light red when you crossed?")
        else:
            why = items[0].get("confidenceReason") or "low confidence"
            q.update(kind="low_confidence", options="default",
                     text=f"{label} on {_roads(items)}: {times}, {_span(items)} ({why}). Did this happen?")
        out.append(q)
    return out


def path(home: Home, trip_id: str) -> Path:
    return home.stage_dir(trip_id, "events") / "review.json"


def load(home: Home, trip_id: str) -> Dict[str, Any]:
    p = path(home, trip_id)
    if p.exists():
        try:
            return json.loads(p.read_text())
        except ValueError:
            pass
    return {"tripId": trip_id, "questions": []}


def _write(p: Path, data: Dict[str, Any]) -> None:
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    tmp.replace(p)


def refresh(home: Home, trip_id: str, doc: Dict[str, Any], out_dir: Path, previous: Optional[Path] = None) -> Dict[str, Any]:
    """(Re)build the questions for a new events.json, keeping earlier answers by key."""
    old: Dict[str, Dict[str, Any]] = {}
    for src in (previous, out_dir / "review.json"):
        if src and src.exists():
            try:
                for q in json.loads(src.read_text()).get("questions") or []:
                    if q.get("answer"):
                        old[q["key"]] = q
            except ValueError:
                pass
    qs = build_questions(doc, load_yaml(home.config / "confirmed_zones.yaml"))
    for q in qs:
        if q["key"] in old:
            q["answer"], q["answeredAt"] = old[q["key"]]["answer"], old[q["key"]].get("answeredAt")
    # Answers to questions that no longer exist are kept, so a later rerun can still use them.
    keep = [q for k, q in old.items() if k not in {x["key"] for x in qs}]
    data = {"tripId": trip_id, "questions": qs, "earlierAnswers": keep}
    _write(out_dir / "review.json", data)
    return data


def open_questions(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [q for q in data.get("questions") or [] if not q.get("answer")]


def answer(home: Home, trip_id: str, answers: Dict[str, str]) -> Dict[str, Any]:
    """Save answers ({key: yes|no|some|not_sure|""}); confirm school zones answered yes."""
    data = load(home, trip_id)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    valid = {"yes", "no", "some", "not_sure"}
    for q in data.get("questions") or []:
        a = answers.get(q["key"])
        if a is None:
            continue
        a = a or None
        if a is not None and a not in valid:
            raise ValueError(f"answer for {q['key']!r} must be one of {sorted(valid)}")
        if a != q.get("answer"):
            q["answer"], q["answeredAt"] = a, (now if a else None)
            if a == "yes" and q.get("kind") == "school_zone":
                confirm_zone(home, q["zone"], trip_id)
    _write(path(home, trip_id), data)
    return data


# --- Saving a confirmed school zone ---------------------------------------------------

def confirm_zone(home: Home, zone: Dict[str, Any], trip_id: str) -> bool:
    """Add a school zone to config/confirmed_zones.yaml (text insert, so comments stay).
    Returns False if the zone is already there."""
    f = home.config / "confirmed_zones.yaml"
    existing = load_yaml(f)
    if str(zone["zoneId"]) in {str(k) for k in (existing.get("school_zones") or {})}:
        return False
    text = f.read_text() if f.exists() else "speed_limits: {}\n\nschool_zones: {}\n"
    lines = [f'  "{zone["zoneId"]}":',
             f"    limit_mph: {zone.get('limitMph') or 20:g}"]
    if zone.get("wayIds"):
        lines.append(f"    way_ids: [{', '.join(str(w) for w in zone['wayIds'])}]")
    lines += [f'    note: "zone lights seen flashing (review of trip {trip_id}); '
              f'{(zone.get("school") or "school").replace(chr(34), "")}; check the posted limit"',
              f"    seen_date: {zone.get('date')}"]
    block = "\n".join(lines) + "\n"
    out, done = [], False
    for line in text.splitlines(keepends=True):
        if not done and line.split("#")[0].strip() in ("school_zones: {}", "school_zones:"):
            out.append("school_zones:\n" + block)
            done = True
        else:
            out.append(line)
    if not done:
        out.append(("\n" if text and not text.endswith("\n") else "") + "school_zones:\n" + block)
    f.write_text("".join(out))
    return True


# --- Applying answers (used by the report) ----------------------------------------------

def _category(e: Dict[str, Any]) -> str:
    if e["kind"] == "good_habit":
        return "good_habit"
    return "possible_ticket" if e["kind"] == "violation" and e.get("couldBeCited") else "worth_a_look"


def apply(doc: Dict[str, Any], data: Dict[str, Any]) -> Dict[str, Any]:
    """Split events into counted / unconfirmed / dismissed after the driver's answers.
    Returns copies with ``reviewStatus`` and ``reviewAnswer`` set; confirmed events get
    their confidence raised one level and their uncapped kind, weight and citation."""
    answers = {q["key"]: q.get("answer") for q in (data.get("questions") or []) + (data.get("earlierAnswers") or [])}
    counted, unconfirmed, dismissed = [], [], []
    for e0 in list(doc.get("events") or []) + list(doc.get("observations") or []):
        e = dict(e0)
        is_obs = e["id"].startswith("O")
        e["observation"] = is_obs
        if not e.get("needsReview"):
            e["reviewStatus"], e["reviewAnswer"] = "counted", None
            counted.append(e)
            continue
        a = answers.get(e.get("reviewKey"))
        e["reviewAnswer"] = a
        if a == "yes":
            ic = e.get("ifConfirmed") or {}
            e["confidence"] = CONFIDENCES[min(2, CONFIDENCES.index(e["confidence"]) + 1)]
            e["confidenceReason"] = f"confirmed by you in review; was: {e.get('confidenceReason')}"
            e["kind"] = ic.get("kind", e["kind"])
            if ic.get("weight") and ic["weight"] != e["weight"]:
                e["weightReasons"] = list(e.get("weightReasons") or []) + [f"set to {ic['weight']}: confirmed by you"]
                e["weight"] = ic["weight"]
            if "couldBeCited" in ic:
                e["couldBeCited"] = ic["couldBeCited"]
            e["category"] = _category(e)
            e["reviewStatus"] = "confirmed"
            counted.append(e)
        elif a == "no":
            e["reviewStatus"] = "dismissed"
            dismissed.append(e)
        else:
            e["reviewStatus"] = "unconfirmed"
            unconfirmed.append(e)
    key = lambda e: e["startMs"]
    return {"counted": sorted(counted, key=key), "unconfirmed": sorted(unconfirmed, key=key),
            "dismissed": sorted(dismissed, key=key), "answers": answers}


# --- Terminal -------------------------------------------------------------------------

def ask_cli(home: Home, trip_id: str, everything: bool = False, inp=input, out=print) -> Dict[str, Any]:
    data = load(home, trip_id)
    qs = (data.get("questions") or []) if everything else open_questions(data)
    answers: Dict[str, str] = {}
    keys = {"y": "yes", "n": "no", "s": "some", "?": "not_sure"}
    for i, q in enumerate(qs, 1):
        opts = OPTIONS[q.get("options", "default")]
        hint = " / ".join(f"[{'?' if v == 'not_sure' else v[0]}] {lbl}" for v, lbl in opts)
        out(f"\n{i}/{len(qs)}  {q['text']}")
        while True:
            a = inp(f"   {hint} / [enter] skip: ").strip().lower()
            if not a:
                break
            v = keys.get(a[0])
            if v and v in {x for x, _ in opts}:
                answers[q["key"]] = v
                break
            out("   Please answer with one of the letters shown.")
    return answer(home, trip_id, answers)


# --- Local web page -------------------------------------------------------------------

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Review trip {trip}</title><style>
body{{font:15px/1.45 -apple-system,BlinkMacSystemFont,"Helvetica Neue",Arial,sans-serif;color:#1a1a1a;max-width:860px;margin:24px auto;padding:0 16px}}
h1{{font-size:22px;margin:0 0 4px}} p.sub{{color:#555;margin:0 0 18px}}
.q{{border:1px solid #ddd;border-radius:8px;padding:12px 14px;margin:10px 0;display:flex;gap:14px;align-items:center;justify-content:space-between}}
.q .t{{flex:1}} .q .why{{font-size:13px;color:#666;margin-top:3px}}
.opts{{display:flex;gap:6px;flex-wrap:wrap}} .opts input{{display:none}}
.opts label{{border:2px solid #bbb;border-radius:6px;padding:6px 11px;cursor:pointer;white-space:nowrap;user-select:none}}
.opts input:checked+label{{border-color:#1a1a1a;background:#1a1a1a;color:#fff}}
button{{font:inherit;font-weight:600;padding:9px 20px;border-radius:8px;border:0;background:#c2410c;color:#fff;cursor:pointer;margin-top:10px}}
#msg{{margin-left:12px;font-weight:600}}
</style></head><body>
<h1>Review trip {trip}</h1>
<p class="sub">Answer what you can. <b>Yes</b> counts the events, <b>No</b> dismisses them, <b>Not sure</b> leaves them unconfirmed (never counted as possible tickets). A "Yes, flashing" school zone is saved to config/confirmed_zones.yaml for later trips.</p>
<form id="f">{rows}</form>
<button id="save" type="button">Save</button><span id="msg"></span>
<script>
document.getElementById('save').onclick=async()=>{{
  const answers={{}};
  document.querySelectorAll('.q').forEach(q=>{{const c=q.querySelector('input:checked');answers[q.dataset.key]=c?c.value:'';}});
  const r=await fetch('/save',{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{answers}})}});
  document.getElementById('msg').textContent=r.ok?'Saved. You can close this tab.':'Could not save: '+await r.text();
}};
</script></body></html>"""


def page_html(trip_id: str, data: Dict[str, Any]) -> str:
    rows = []
    for i, q in enumerate(data.get("questions") or []):
        opts = "".join(
            f'<input type="radio" name="q{i}" id="q{i}{v}" value="{v}"{" checked" if q.get("answer") == v else ""}>'
            f'<label for="q{i}{v}">{html.escape(lbl)}</label>' for v, lbl in OPTIONS[q.get("options", "default")])
        why = "; ".join(q.get("reasons") or [])
        rows.append(f'<div class="q" data-key="{html.escape(q["key"])}"><div class="t">{html.escape(q["text"])}'
                    f'<div class="why">Asked because: {html.escape(why)}</div></div><div class="opts">{opts}</div></div>')
    if not rows:
        rows.append("<p>Nothing to review on this trip.</p>")
    return PAGE.format(trip=html.escape(trip_id), rows="".join(rows))


def make_server(home: Home, trip_id: str, port: int = 0):
    """A one-page server on 127.0.0.1; ``server.saved`` is set once answers are saved."""
    saved = threading.Event()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):  # quiet
            pass

        def _send(self, code, body, ctype="text/html; charset=utf-8"):
            b = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            if self.path not in ("/", "/index.html"):
                return self._send(404, "not found", "text/plain")
            self._send(200, page_html(trip_id, load(home, trip_id)))

        def do_POST(self):
            if self.path != "/save":
                return self._send(404, "not found", "text/plain")
            try:
                n = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(n) or b"{}")
                answer(home, trip_id, {str(k): str(v) for k, v in (payload.get("answers") or {}).items()})
            except (ValueError, TypeError) as exc:
                return self._send(400, str(exc), "text/plain")
            self._send(200, "saved", "text/plain")
            saved.set()

    server = ThreadingHTTPServer(("127.0.0.1", port), H)
    server.saved = saved
    return server


def ask_web(home: Home, trip_id: str, open_browser: bool = True, timeout_s: Optional[float] = None) -> Dict[str, Any]:
    server = make_server(home, trip_id)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    print(f"Review page: {url}  (answer, press Save; Ctrl-C to stop without saving)", flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        server.saved.wait(timeout_s)
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
    return load(home, trip_id)


def summary(data: Dict[str, Any]) -> str:
    qs = data.get("questions") or []
    if not qs:
        return "Review: nothing to review on this trip."
    c = Counter(q.get("answer") or "open" for q in qs)
    parts = [f"{c[k]} {lbl}" for k, lbl in (("yes", "yes"), ("no", "no"), ("some", "some"), ("not_sure", "not sure"),
                                            ("open", "unanswered")) if c[k]]
    return f"Review: {len(qs)} question{'s' if len(qs) != 1 else ''} ({', '.join(parts)})."
