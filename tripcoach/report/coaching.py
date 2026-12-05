# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""Coaching text for the report, and only coaching text.

Claude writes three kinds of line, reading trip_report_input.json only (no coordinates):
- "One thing for next time";
- one "How to avoid" line per event to fix;
- one sentence describing each good habit.

Everything else in the report (numbers, labels, events, confidence, map, layout)
comes from code. Each line Claude returns is checked: it must be for an event
that exists, be one short line, and contain no number that is not already in
the input. A line that fails falls back to the template text below. If there
is no API key, or the call fails, the whole report uses the template text and
says "coaching text unavailable".

The API key is read from .env in the tripcoach home folder (ANTHROPIC_API_KEY=...) at run time,
or from the environment. .env is in .gitignore.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

PROMPT_VERSION = "2"

SYSTEM = """You write short coaching lines for a private driving-trip report. The driver reads it to improve; it is coaching, not a citation.

You receive the trip's events as JSON, after the driver reviewed the doubtful ones. Only events with reviewStatus "counted" or "confirmed" count; "unconfirmed" events are uncertain and must not be treated as fact. Events are grouped by type for the report. Write:
1. "oneThing": the single most useful thing to do differently next time, one sentence. Base it on the counted groups with the highest weight; if nothing counted needs fixing, encourage the driver to keep what they did well.
2. "howToAvoid": for each group to fix (its id is the event type, e.g. "following_too_closely"), one practical sentence on how to avoid that kind of event next time, specific to where and how it happened.
3. "goodHabits": for each good habit (by event id), one sentence describing what the driver did well.

Rules:
- Use only facts in the JSON. Never invent events, places, times or numbers. If you use a number, copy it exactly as it appears in that event; otherwise leave numbers out.
- Do not mention fines, costs, points, insurance or court outcomes.
- Never suggest impairment (alcohol, drugs). Yawning or closed eyes may mean tiredness, nothing more.
- Low-confidence events are uncertain: phrase them as "if" or "when", not as fact.
- Plain English, second person, at most 18 words per line, no lists or markdown inside a line.
- Return every requested id exactly once."""

SCHEMA = {
    "type": "object",
    "properties": {
        "oneThing": {"type": "string"},
        "howToAvoid": {"type": "array", "items": {
            "type": "object", "properties": {"eventId": {"type": "string"}, "text": {"type": "string"}},
            "required": ["eventId", "text"], "additionalProperties": False}},
        "goodHabits": {"type": "array", "items": {
            "type": "object", "properties": {"eventId": {"type": "string"}, "text": {"type": "string"}},
            "required": ["eventId", "text"], "additionalProperties": False}},
    },
    "required": ["oneThing", "howToAvoid", "goodHabits"],
    "additionalProperties": False,
}

# --- Template text (used when Claude is unavailable, or a line fails the checks) ---------

TIPS = {
    "speeding": "Lift off the accelerator as you reach the limit, and check your speed after each speed-limit sign.",
    "school_zone_speeding": "During bell hours, watch for school-zone signs and be down to the zone limit before the zone starts.",
    "rolling_stop": "Stop fully behind the line and let the car settle for a moment before you go.",
    "ran_stop_sign": "Start slowing earlier so you can stop fully behind the line, then look both ways.",
    "red_light": "Treat a yellow light as the start of stopping: if you can stop safely, stop.",
    "right_on_red_without_stop": "Stop fully before the line on red, then turn right only when the way is clear.",
    "following_too_closely": "Leave at least a three-second gap: count from when the car ahead passes a fixed point.",
    "phone_use": "Set navigation and messages before you leave, and keep the phone in a mount or out of reach.",
    "no_seat_belt": "Buckle up before you shift out of park, every trip.",
    "wrong_way": "Check one-way signs before turning; if you end up going the wrong way, stop and turn around safely.",
    "prohibited_turn": "Watch for no-turn signs as you approach the intersection and plan another way round.",
    "harsh_acceleration": "Press the accelerator gradually and look further ahead so you rarely need a quick start.",
    "harsh_braking": "Look further ahead and leave more space so you can slow down gradually.",
    "harsh_cornering": "Slow down before the turn, then turn the wheel smoothly.",
    "eyes_closed": "If you feel drowsy, pull over somewhere safe and rest before driving on.",
    "frequent_yawning": "Frequent yawning can mean tiredness: take a break, get fresh air, or let someone else drive.",
}
DEFAULT_TIP = "Drive this stretch a little more slowly and smoothly next time."
KEEP_IT_UP = "Keep driving the way you did on this trip: it went well."
UNAVAILABLE = "coaching text unavailable"


def top_priority(to_fix: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The event the template "one thing" is about: highest weight, then highest
    confidence, then a possible ticket before a risk factor, then earliest."""
    w = {"high": 0, "medium": 1, "low": 2, "none": 3}
    c = {"high": 0, "medium": 1, "low": 2}
    return min(to_fix, key=lambda e: (w.get(e["weight"], 9), c.get(e["confidence"], 9),
                                      e.get("category") != "possible_ticket", e["startMs"]))


def template_text(report_input: Dict[str, Any], to_fix: List[Dict[str, Any]], habits: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "oneThing": TIPS.get(top_priority(to_fix)["type"], DEFAULT_TIP) if to_fix else KEEP_IT_UP,
        "howToAvoid": {e["id"]: TIPS.get(e["type"], DEFAULT_TIP) for e in to_fix},
        "goodHabits": {e["id"]: e["description"] for e in habits},
        "source": "template", "note": UNAVAILABLE,
    }


# --- Key ------------------------------------------------------------------------------

def read_dotenv(path: Path) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not path.exists():
        return out
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip().removeprefix("export ").strip()
        out[k] = v.strip().strip('"').strip("'")
    return out


def api_key(home_root: Path) -> Optional[str]:
    return os.environ.get("ANTHROPIC_API_KEY") or read_dotenv(home_root / ".env").get("ANTHROPIC_API_KEY") or None


# --- Checks ---------------------------------------------------------------------------

NUM = re.compile(r"(?<![\w.])\d+(?:[.,]\d+)?")


def numbers_in(text: str) -> set:
    return {n.replace(",", "") for n in NUM.findall(text)}


def line_ok(text: Any, allowed_numbers: set, max_chars: int) -> bool:
    if not isinstance(text, str):
        return False
    t = text.strip()
    if not t or len(t) > max_chars or "\n" in t:
        return False
    return numbers_in(t) <= allowed_numbers


def check(raw: Dict[str, Any], report_input: Dict[str, Any], to_fix, habits, max_chars: int) -> Dict[str, Any]:
    """Keep each Claude line that passes; fall back to the template line otherwise."""
    allowed = numbers_in(json.dumps(report_input, ensure_ascii=False))
    tmpl = template_text(report_input, to_fix, habits)
    out = {"oneThing": tmpl["oneThing"], "howToAvoid": dict(tmpl["howToAvoid"]),
           "goodHabits": dict(tmpl["goodHabits"]), "source": "claude", "note": None, "rejected": []}
    if line_ok(raw.get("oneThing"), allowed, max_chars):
        out["oneThing"] = raw["oneThing"].strip()
    else:
        out["rejected"].append("oneThing")
    for key in ("howToAvoid", "goodHabits"):
        got = {}
        for item in raw.get(key) or []:
            if isinstance(item, dict) and item.get("eventId") in out[key]:
                got[item["eventId"]] = item.get("text")
        for eid in out[key]:
            if line_ok(got.get(eid), allowed, max_chars):
                out[key][eid] = got[eid].strip()
            else:
                out["rejected"].append(f"{key}:{eid}")
    return out


# --- The call -------------------------------------------------------------------------

def _user_message(report_input: Dict[str, Any], to_fix, habits) -> str:
    from ..detect.run import _strip_coords            # second guard: never send a coordinate
    return ("Trip report input (JSON):\n" + json.dumps(_strip_coords(report_input), ensure_ascii=False, sort_keys=True) +
            "\n\nGroup ids (event types) needing a howToAvoid line: " + json.dumps([e["id"] for e in to_fix]) +
            "\nEvent ids needing a goodHabits line: " + json.dumps([e["id"] for e in habits]))


def call_claude(key: str, cfg: Dict[str, Any], user: str) -> Dict[str, Any]:
    """One Messages API call with a JSON-schema answer. Raises on any failure."""
    import anthropic
    client = anthropic.Anthropic(api_key=key, timeout=float(cfg.get("timeout_s", 90)), max_retries=2)
    resp = client.beta.messages.create(
        model=cfg.get("model", "claude-opus-5-5"),
        max_tokens=int(cfg.get("max_tokens", 4000)),
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",                 # if the model declines, the API retries on a fallback model
        output_config={"effort": cfg.get("effort", "low"),
                       "format": {"type": "json_schema", "schema": SCHEMA}},
        system=SYSTEM,
        messages=[{"role": "user", "content": user}],
    )
    if resp.stop_reason == "refusal":
        raise RuntimeError("the model declined to write coaching text")
    if resp.stop_reason == "max_tokens":
        raise RuntimeError("coaching answer was cut off (max_tokens)")
    text = "".join(b.text for b in resp.content if getattr(b, "type", None) == "text")
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("coaching answer is not a JSON object")
    return data


def coaching(report_input: Dict[str, Any], to_fix: List[Dict[str, Any]], habits: List[Dict[str, Any]],
             cfg: Dict[str, Any], home_root: Path, cache: Path, enabled: bool = True) -> Dict[str, Any]:
    """Coaching lines for the report (see the module docstring). Answers are cached by
    input, so rebuilding a report does not call the API again."""
    tmpl = template_text(report_input, to_fix, habits)
    if not enabled or not cfg.get("enabled", True):
        return {**tmpl, "reason": "coaching turned off"}
    key = api_key(home_root)
    if not key:
        return {**tmpl, "reason": "no ANTHROPIC_API_KEY in .env or the environment"}
    user = _user_message(report_input, to_fix, habits)
    h = hashlib.sha256(json.dumps([PROMPT_VERSION, SYSTEM, cfg.get("model"), cfg.get("effort"), user]).encode()).hexdigest()[:20]
    cfile = cache / "coaching" / f"{h}.json"
    raw = None
    if cfile.exists():
        try:
            raw = json.loads(cfile.read_text())
        except ValueError:
            raw = None
    if raw is None:
        try:
            raw = call_claude(key, cfg, user)
        except Exception as exc:  # noqa: BLE001 - any failure → template text, with the reason
            return {**tmpl, "reason": f"coaching call failed: {type(exc).__name__}: {str(exc)[:200]}"}
        cfile.parent.mkdir(parents=True, exist_ok=True)
        cfile.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n")
    out = check(raw, report_input, to_fix, habits, int(cfg.get("max_line_chars", 130)))
    out["reason"] = None
    return out
