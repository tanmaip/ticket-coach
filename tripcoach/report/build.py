# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""Stage 4: the trip report (04_report/report.html and report.pdf).

Reads 03_events/ (events.json, trip_report_input.json), trip-level context from
02_enriched/context.json, and the route from 02_enriched/enriched.jsonl for the
map. Writes nothing to earlier stages.

Code decides every number, label, event, confidence, road type, agency and
court, the map and the layout; Claude only writes coaching lines (coaching.py).
Same input → same report (the coaching answer is cached by input).
"""
from __future__ import annotations

import base64
import json
import shutil
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..detect.core import load_yaml, severity
from ..home import Home
from . import coaching as coach
from . import static_map

WEIGHT_ORDER = {"high": 0, "medium": 1, "low": 2, "none": 3}
TYPE_LABEL = {
    "speeding": "Speeding", "school_zone_speeding": "School-zone speeding", "rolling_stop": "Rolling stop",
    "ran_stop_sign": "Ran a stop sign", "red_light": "Red light", "right_on_red_without_stop": "Right on red without stopping",
    "following_too_closely": "Following too closely", "phone_use": "Phone in hand", "no_seat_belt": "No seat belt",
    "wrong_way": "Wrong way", "prohibited_turn": "Prohibited turn", "harsh_acceleration": "Harsh acceleration",
    "harsh_braking": "Harsh braking", "harsh_cornering": "Harsh cornering", "eyes_closed": "Eyes closed",
    "frequent_yawning": "Frequent yawning", "slowed_for_school_zone": "Slowed for a school zone",
    "smooth_acceleration": "Smooth acceleration", "held_the_limit": "Held the limit", "full_stops": "Full stops",
}
CONTEXT_LABEL = {"school_zone_active": "active school zone", "work_zone": "work zone", "sun_glare": "sun glare",
                 "dark": "dark", "rain": "rain", "low_visibility": "low visibility", "late_night": "late night",
                 "weekend_night": "weekend night"}
CHECK_TYPES = {
    "speeding": ["speeding"], "school_zones": ["school_zone_speeding"], "stop_signs": ["rolling_stop", "ran_stop_sign"],
    "red_lights": ["red_light", "right_on_red_without_stop"], "following_distance": ["following_too_closely"],
    "phone_use": ["phone_use"], "seat_belt": ["no_seat_belt"], "wrong_way": ["wrong_way"],
    "prohibited_turns": ["prohibited_turn"], "harsh_events": ["harsh_acceleration", "harsh_braking", "harsh_cornering"],
    "drowsiness": ["eyes_closed", "frequent_yawning"],
}
CHANNEL_LABEL = {"gps": "GPS", "motion": "motion", "face": "driver camera", "road_camera": "road camera",
                 "phone_in_hand": "phone detector", "seat_belt": "seat-belt detector", "hands_on_wheel": "hands detector"}
#: Good habits that describe the whole trip (no single spot on the map).
WHOLE_TRIP = {"smooth_acceleration", "held_the_limit", "full_stops"}


# --- Small formatters -----------------------------------------------------------------

def _dt(iso: str) -> datetime:
    return datetime.fromisoformat(iso)


def clock(iso: Optional[str]) -> str:
    if not iso:
        return "?"
    d = _dt(iso)
    return f"{d.hour % 12 or 12}:{d.minute:02d} {'AM' if d.hour < 12 else 'PM'}"


def clock_range(a: str, b: str) -> str:
    ca, cb = clock(a), clock(b)
    if ca[-2:] == cb[-2:]:
        return f"{ca[:-3]}–{cb}"
    return f"{ca}–{cb}"


def part_of_day(h: int) -> str:
    return "morning" if 5 <= h < 12 else "afternoon" if 12 <= h < 17 else "evening" if 17 <= h < 21 else "night"


def miles(km: float) -> str:
    return f"{km * 0.621371:.1f} mi"


def short_agency(a: str, primary: bool) -> str:
    if a.endswith(" Police Department"):
        return a.replace(" Police Department", " PD")
    if a == "Texas Department of Public Safety":
        return "DPS"
    if a.endswith(" County Sheriff's Office"):
        return a.replace(" Sheriff's Office", " Sheriff") if primary else "deputy"
    if a.endswith(" County Constable"):
        return a if primary else "constable"
    return a


def short_court(c: str) -> str:
    return c.replace("Justice of the Peace Court", "JP court")


def agency_line(agencies: List[str], courts: List[str]) -> str:
    if not agencies:
        return "Unknown (outside the Census boundaries we have)"
    first = f"{short_agency(agencies[0], True)} → {short_court(courts[0]) if courts else 'court unknown'}"
    others = [short_agency(a, False) for a in agencies[1:]]
    if not others:
        return first
    second_court = short_court(courts[1]) if len(courts) > 1 else "same court"
    return f"{first} · possibly {' or '.join(others)} → {second_court}"


def fmt_num(v: Any, unit: str = "", digits: int = 1) -> str:
    if v is None:
        return "?"
    if isinstance(v, float):
        v = round(v, digits)
        if v == int(v):
            v = int(v)
    return f"{v}{unit}"


def headline(e: Dict[str, Any]) -> str:
    m = e.get("metrics") or {}
    if e["type"] == "speeding" and m.get("acceleration"):
        return f"{m['acceleration'].rstrip('.')} for {fmt_num(e.get('durationS'), ' s', 0)}."
    desc = e.get("description") or e.get("title") or ""
    return desc.split(" Smooth-driving tip:")[0]           # the tip goes in "How to avoid"


def measured(e: Dict[str, Any]) -> str:
    """What was measured, for a good habit."""
    m = e.get("metrics") or {}
    t = e["type"]
    if t == "slowed_for_school_zone":
        return f"At most {fmt_num(m.get('maxSpeedMph'), ' mph')} through the {m.get('zoneStatus', '')} zone at {m.get('school', 'a school')}".replace("  ", " ")
    if t == "smooth_acceleration":
        if m.get("p95AccelG") is not None:
            return f"95% of speed-ups under {fmt_num(m.get('p95AccelG'), ' g', 2)} (GPS)"
        return f"Every speed-up under {fmt_num(m.get('maxAccelG'), ' g', 2)}; no harsh events"
    if t == "held_the_limit":
        share = m.get("shareAtOrUnder")
        return f"At or near the limit {fmt_num(share * 100 if share is not None else None, '%', 0)} of {fmt_num(m.get('movingMinutes'), ' min')} on well-mapped roads"
    if t == "full_stops":
        return f"Full stop at {fmt_num(m.get('stopSigns'))} of {fmt_num(m.get('stopSigns'))} stop signs"
    return e.get("description") or ""


def conditions(e: Dict[str, Any]) -> str:
    tags = []
    for c in e.get("context") or []:
        tags.append(c.split(":", 1)[1] + " (holiday period)" if c.startswith("holiday:") else CONTEXT_LABEL.get(c, c.replace("_", " ")))
    return ", ".join(tags).capitalize() if tags else "Nothing notable"


def cited(e: Dict[str, Any]) -> str:
    c = e.get("couldBeCited")
    if not c:
        return "Not a citable offense on its own" if e["kind"] == "risk_factor" else "No"
    return c["offense"] + (f" · {c['band']}" if c.get("band") else "")


def weight_text(e: Dict[str, Any]) -> str:
    reasons = "; ".join(e.get("weightReasons") or [])
    return e["weight"].capitalize() + (f" — {reasons}" if reasons else "")


# --- Context strip --------------------------------------------------------------------

# Small line icons (stroke only, current text colour): they print the same in grayscale.
_SVG = ('<svg class="ic" viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" '
        'stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{}</svg>')
_RAYS = "".join(f'<line x1="{12 + 7 * c:.1f}" y1="{12 + 7 * s_:.1f}" x2="{12 + 9.5 * c:.1f}" y2="{12 + 9.5 * s_:.1f}"/>'
                for c, s_ in ((1, 0), (0.707, 0.707), (0, 1), (-0.707, 0.707), (-1, 0), (-0.707, -0.707), (0, -1), (0.707, -0.707)))
_CLOUD = '<path d="M7 18h10a4 4 0 0 0 .4-8 5.5 5.5 0 0 0-10.6 1.5A3.3 3.3 0 0 0 7 18z"/>'
ICONS = {
    "sun": _SVG.format('<circle cx="12" cy="12" r="4.2"/>' + _RAYS),
    "cloud": _SVG.format(_CLOUD),
    "rain": _SVG.format('<path d="M7 14h10a4 4 0 0 0 .4-8 5.5 5.5 0 0 0-10.6 1.5A3.3 3.3 0 0 0 7 14z"/>'
                        '<line x1="8" y1="17" x2="7" y2="20"/><line x1="12" y1="17" x2="11" y2="20"/><line x1="16" y1="17" x2="15" y2="20"/>'),
    "fog": _SVG.format('<line x1="3" y1="8" x2="21" y2="8"/><line x1="5" y1="12" x2="19" y2="12"/>'
                       '<line x1="3" y1="16" x2="21" y2="16"/><line x1="7" y1="20" x2="17" y2="20"/>'),
    "snow": _SVG.format('<line x1="12" y1="3" x2="12" y2="21"/><line x1="4.2" y1="7.5" x2="19.8" y2="16.5"/>'
                        '<line x1="4.2" y1="16.5" x2="19.8" y2="7.5"/><polyline points="10,4.5 12,6 14,4.5"/>'
                        '<polyline points="10,19.5 12,18 14,19.5"/>'),
    "low_sun": _SVG.format('<path d="M6 17a6 6 0 0 1 12 0"/><line x1="2" y1="17" x2="22" y2="17"/>'
                           '<line x1="12" y1="5" x2="12" y2="8"/><line x1="4.5" y1="9.5" x2="6.6" y2="11.6"/>'
                           '<line x1="19.5" y1="9.5" x2="17.4" y2="11.6"/><line x1="7" y1="20.5" x2="17" y2="20.5"/>'),
    "moon": _SVG.format('<path d="M20 14.5A8 8 0 1 1 9.5 4a6.5 6.5 0 0 0 10.5 10.5z"/>'),
}


def weather_icon(desc: str) -> str:
    d = (desc or "").lower()
    if "snow" in d or "sleet" in d or "ice" in d:
        return "snow"
    if any(w in d for w in ("rain", "drizzle", "shower", "thunder", "storm")):
        return "rain"
    if "fog" in d or "mist" in d or "haze" in d:
        return "fog"
    if any(w in d for w in ("cloud", "overcast")):
        return "cloud"
    return "sun"


def light_icon(light: str) -> str:
    return {"Daylight": "sun", "Dawn": "low_sun", "Dusk": "low_sun", "Night": "moon"}.get(light, "sun")

def context_strip(ri: Dict[str, Any], ctx: Dict[str, Any]) -> List[Dict[str, str]]:
    start = _dt(ri["trip"]["start"])
    when = f"{'Weekend' if start.weekday() >= 5 else 'Weekday'} · {part_of_day(start.hour)}"
    when_detail = start.strftime("%A")

    hours = (ri.get("conditions") or {}).get("weather") or []
    if hours:
        descs = [h.get("description") for h in hours if h.get("description")]
        desc = max(set(descs), key=descs.count) if descs else "weather unknown"
        temps = [h["temperatureC"] for h in hours if h.get("temperatureC") is not None]
        vis_low = any(h.get("visibilityUnder1000ft") for h in hours)
        weather = desc.capitalize()
        detail = []
        detail.append("visibility under 1,000 ft" if vis_low else "visibility OK")
        if temps:
            detail.append(f"{round(sum(temps) / len(temps) * 9 / 5 + 32)} °F")
        weather_detail = " · ".join(detail)
    else:
        weather, weather_detail = "Unknown", "weather lookup failed"

    sun = list((ctx.get("sun") or {}).values())
    if sun:
        el = sorted(s.get("elevationDeg") or 0 for s in sun)[len(sun) // 2]
        light = "Daylight" if el > 0 else ("Dusk" if start.hour >= 12 else "Dawn") if el > -6 else "Night"
    else:
        light = "Unknown"
    glare = (ri.get("conditions") or {}).get("glareFixes") or 0
    light_detail = f"low sun ahead ({glare} s, glare likely)" if glare else "no glare expected"

    chans = [CHANNEL_LABEL.get(c["channel"], c["channel"]) for c in (ri.get("dataQuality") or {}).get("channels") or [] if c.get("usable")]
    if "driver camera" in chans and "road camera" in chans:
        chans = [c for c in chans if c not in ("driver camera", "road camera")] + ["both cameras"]
    dq = ri.get("dataQuality") or {}
    posted = dq.get("postedLimitDistanceShare")
    if posted is None:                                   # older stage-3 output: share of time instead
        src = dq.get("speedLimitSources") or {}
        posted = (src.get("osm") or 0) + (src.get("user_confirmed") or 0)
        posted_text = f"{round(posted * 100)}% of time on posted limits"
    else:
        posted_text = f"posted limits on {round(posted * 100)}% of distance"
    from markupsafe import Markup
    return [
        {"label": "When", "value": when, "detail": when_detail, "icon": None, "iconName": None},
        {"label": "Weather", "value": weather, "detail": weather_detail,
         "icon": Markup(ICONS[weather_icon(weather)]), "iconName": weather_icon(weather)},
        {"label": "Light", "value": light, "detail": light_detail,
         "icon": Markup(ICONS[light_icon(light)]), "iconName": light_icon(light)},
        {"label": "Data used", "value": ", ".join(chans) or "none", "detail": posted_text, "icon": None, "iconName": None},
    ]


# --- Map -------------------------------------------------------------------------------

def route_points(enriched: Path) -> List[Tuple[float, float]]:
    pts = []
    with enriched.open() as fh:
        for line in fh:
            r = json.loads(line)
            if r.get("lat") is None or r.get("lon") is None or r.get("stale"):
                continue
            pts.append((r["lat"], r["lon"]))
    return pts


# --- Assemble ---------------------------------------------------------------------------

WEIGHT_RANK = {"high": 3, "medium": 2, "low": 1, "none": 0}
MAX_CARDS = 5
MAX_DOTS = 8


def short_road(name: Optional[str]) -> str:
    if not name:
        return "unnamed road"
    for a, b in ((" Parkway", " Pkwy"), (" Boulevard", " Blvd"), (" Drive", " Dr"), (" Road", " Rd"),
                 (" Street", " St"), (" Avenue", " Ave"), ("State Highway ", "SH "), (" Expressway", " Expy")):
        name = name.replace(a, b)
    return name


def value(e: Dict[str, Any]) -> str:
    """The one number that describes an occurrence (peak value)."""
    m, t = e.get("metrics") or {}, e["type"]
    if t == "speeding":
        return f"{fmt_num(m.get('peakMph'))} in {fmt_num(m.get('limitMph'))} mph"
    if t == "school_zone_speeding":
        return f"{fmt_num(m.get('peakMph'))} in {fmt_num(m.get('zoneLimitMph'))} mph zone"
    if t in ("rolling_stop", "ran_stop_sign", "right_on_red_without_stop"):
        return f"slowest {fmt_num(m.get('minSpeedMph'))} mph"
    if t == "red_light":
        return f"{fmt_num(m.get('speedMph'))} mph, red in {fmt_num(m.get('redSeconds'))} frame(s)"
    if t == "following_too_closely":
        return f"{fmt_num(m.get('minHeadwayS'), ' s', 2)} gap for {fmt_num(m.get('durationS'), ' s', 0)}"
    if t.startswith("harsh_"):
        return f"{fmt_num(m.get('peakG'), ' g', 2)}"
    if t == "frequent_yawning":
        return f"{fmt_num(m.get('yawns'))} yawns"
    if t == "prohibited_turn":
        return (m.get("restriction") or "").replace("_", " ")
    if e["kind"] == "good_habit":
        return measured(e)
    return f"{fmt_num(m.get('durationS'), ' s', 0)}"


def _worst(events: List[Dict[str, Any]]) -> Dict[str, Any]:
    return max(events, key=lambda e: (severity(e["type"], e.get("metrics") or {}), WEIGHT_RANK.get(e["weight"], 0)))


def group_line(groups: List[Dict[str, Any]], suffix=lambda g: "") -> str:
    return ", ".join(f"{g['label'].lower()} ×{g['count']}{suffix(g)}" for g in groups)


def groups_of(events: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One group per event type, sorted by weight, then possible tickets first, then count, then time."""
    by: Dict[str, List[Dict[str, Any]]] = {}
    for e in events:
        by.setdefault(e["type"], []).append(e)
    out = []
    for typ, evs in by.items():
        evs.sort(key=lambda e: e["startMs"])
        heavy = max(evs, key=lambda e: WEIGHT_RANK.get(e["weight"], 0))
        out.append({"type": typ, "id": typ, "label": TYPE_LABEL.get(typ, typ.replace("_", " ").capitalize()),
                    "count": len(evs), "events": evs, "worst": _worst(evs), "weight": heavy["weight"],
                    "weightReasons": heavy.get("weightReasons") or [],
                    "category": "possible_ticket" if any(e["category"] == "possible_ticket" for e in evs) else "worth_a_look",
                    "confidence": min((e["confidence"] for e in evs), key=["low", "medium", "high"].index),
                    "startMs": evs[0]["startMs"]})
    out.sort(key=lambda g: (-WEIGHT_RANK.get(g["weight"], 0), g["category"] != "possible_ticket", -g["count"], g["startMs"]))
    return out


def group_agency(evs: List[Dict[str, Any]]) -> str:
    c = Counter((tuple(e.get("likelyAgency") or []), tuple(e.get("likelyCourt") or [])) for e in evs)
    (top_a, top_c), _ = c.most_common(1)[0]
    line = agency_line(list(top_a), list(top_c))
    others = []
    for (a, cts), _ in c.most_common()[1:]:
        if a:
            o = f"{short_agency(a[0], True)} → {short_court(cts[0]) if cts else 'court unknown'}"
            if o not in others and not line.startswith(o):
                others.append(o)
    return line + (f"; also {', '.join(others)}" if others else "")


def confidence_text(g: Dict[str, Any]) -> str:
    c = Counter(e["confidence"] for e in g["events"])
    if len(c) == 1:
        conf = next(iter(c))
        return f"{conf.capitalize()} ({g['worst'].get('confidenceReason') or ''})".replace(" ()", "")
    return ", ".join(f"{k} ×{c[k]}" for k in ("high", "medium", "low") if c.get(k)).capitalize()


HARSH_LABEL = {"harsh_acceleration": "hard acceleration", "harsh_braking": "hard braking",
               "harsh_cornering": "hard cornering"}


def linked_harsh(evs: List[Dict[str, Any]], by_id: Dict[str, Dict[str, Any]]) -> List[str]:
    """Harsh events stage 3 linked to these tickets (within the link window), with their peak g."""
    out, seen = [], set()
    for e in evs:
        for lid in e.get("linkedEvents") or []:
            h = by_id.get(lid)
            if not h or not h["type"].startswith("harsh_") or lid in seen:
                continue
            seen.add(lid)
            out.append((h["startMs"], f"{HARSH_LABEL[h['type']].capitalize()} {fmt_num((h.get('metrics') or {}).get('peakG'), ' g', 2)} "
                                      f"at {clock(h['start'])} on {short_road(h.get('roadName'))}"))
    return [t for _, t in sorted(out)]


def card(n: int, g: Dict[str, Any], how: str, by_id: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    w, evs = g["worst"], g["events"]
    harsh = linked_harsh(evs, by_id or {})
    rtypes = Counter(e.get("roadType") or "unknown" for e in evs)
    cite = w.get("couldBeCited") or next((e["couldBeCited"] for e in evs if e.get("couldBeCited")), None)
    if cite:
        bands = sorted({e["couldBeCited"].get("band") for e in evs if e.get("couldBeCited") and e["couldBeCited"].get("band")})
        cite_txt = cite["offense"] + (f" · worst {cite['band']}" if cite.get("band") and len(bands) > 1 else
                                      f" · {cite['band']}" if cite.get("band") else "")
    else:
        cite_txt = "Not a citable offense on its own" if g["category"] != "possible_ticket" else "No"
    reasons = "; ".join(g["weightReasons"])
    return {
        "n": n, "type": g["type"], "label": g["label"], "count": g["count"],
        "countText": f"{g['count']} time{'s' if g['count'] != 1 else ''}", "category": g["category"],
        "confidence": g["confidence"], "ids": [e["id"] for e in evs],
        "headline": f"Worst: {clock(w['start'])} on {short_road(w.get('roadName'))}. {headline(w)}",
        "occurrences": [{"id": e["id"], "time": clock(e["start"]), "road": short_road(e.get("roadName")), "value": value(e),
                         "confirmed": e.get("reviewStatus") == "confirmed"} for e in evs],
        # (label, text, full width?) — short rows pair up two to a line.
        "rows": [("Road type", ", ".join(f"{k}" + (f" ×{v}" if len(rtypes) > 1 else "") for k, v in rtypes.most_common()).capitalize(), False),
                 ("Could be cited", cite_txt, False),
                 ("Agency / court", group_agency(evs), True),
                 ("How to avoid", how, True)]
                + ([("Linked harsh driving", "; ".join(harsh) + " (raises the weight)", True)] if harsh else [])
                + [("Confidence", confidence_text(g), False),
                 ("Weight", g["weight"].capitalize() + (f" — {reasons}" if reasons else ""), False)],
    }


def view(trip_id: str, events_doc: Dict[str, Any], ri: Dict[str, Any], ctx: Dict[str, Any], applied: Dict[str, Any],
         rv: Dict[str, Any], lines: Dict[str, Any], map_png: Optional[bytes], map_info: Dict[str, Any]) -> Dict[str, Any]:
    counted = applied["counted"]
    habits_all = [e for e in counted if e["kind"] == "good_habit"]
    to_fix = [e for e in counted if e["kind"] != "good_habit"]
    tickets = [e for e in to_fix if e["category"] == "possible_ticket"]      # only these get cards
    groups = groups_of(tickets)
    by_id = {e["id"]: e for e in events_doc["events"]}
    conf_rank = {"high": 0, "medium": 1, "low": 2}
    habits_sorted = sorted(habits_all, key=lambda e: (conf_rank.get(e["confidence"], 9), e["startMs"]))
    letters = {e["id"]: chr(ord("A") + i) for i, e in enumerate(habits_sorted)}
    cards = [card(n, g, lines["howToAvoid"].get(g["type"]) or coach.TIPS.get(g["type"], coach.DEFAULT_TIP), by_id)
             for n, g in enumerate(groups[:MAX_CARDS], 1)]
    habits = [{"letter": letters[e["id"]], "id": e["id"], "label": TYPE_LABEL.get(e["type"], e["type"]),
               "time": "whole trip" if e["type"] in WHOLE_TRIP else clock(e["start"]),
               "place": ", ".join(x for x in (e.get("roadName"), e.get("city")) if x) if e["type"] not in WHOLE_TRIP else
                        ", ".join(ri["trip"].get("cities") or []),
               "measured": measured(e), "confidence": e["confidence"],
               "sentence": lines["goodHabits"].get(e["id"]) or e.get("description"),
               "description": e.get("description")} for e in habits_sorted]

    # Unconfirmed and dismissed (one line each).
    def obs_suffix(g):
        if g["type"] == "school_zone_speeding" and all(e.get("observation") for e in g["events"]):
            return " (limit not confirmed)"
        if g["type"] == "red_light" and all(e.get("observation") for e in g["events"]):
            return " (one camera frame)"
        return ""
    # Only items that would be possible tickets if confirmed (no risk factors, drowsiness or yawning).
    def citable(e):
        return bool(e.get("couldBeCited") or (e.get("ifConfirmed") or {}).get("couldBeCited"))
    unconfirmed = [e for e in applied["unconfirmed"] if citable(e)]
    unconf_groups = groups_of(unconfirmed)
    for g in unconf_groups:
        if g["type"] == "school_zone_speeding" and all(e.get("observation") for e in g["events"]):
            g["label"] = "Possible school zone"
    dism_groups = groups_of([e for e in applied["dismissed"] if citable(e)])
    n_open = sum(1 for q in rv.get("questions") or [] if not q.get("answer"))

    not_checked = [f"{n['check'].replace('_', ' ')} ({n['reason']})" for n in events_doc.get("notChecked") or []]

    trip = ri["trip"]
    start = _dt(trip["start"])
    counties = trip.get("counties") or []
    ctx_w = ctx.get("weather") or {}
    sources = [
        "speed limits from OpenStreetMap" + (f" ({ctx['osmDataTimestamp'][:10]})" if ctx.get("osmDataTimestamp") else "") +
        ", else inferred from neighbouring roads or Texas road-class defaults",
        f"weather from {(ctx_w.get('source') or 'Open-Meteo').replace('open-meteo', 'Open-Meteo')} (hourly model)",
    ]
    legend = [{"style": "ticket", "label": str(c["n"]), "text": f"{c['label']} ×{c['count']}"} for c in cards]
    legend += [{"style": "habit", "label": h["letter"], "text": h["label"]} for h in habits[:2] if h["time"] != "whole trip"]
    return {
        "tripId": trip_id,
        "header": {"date": f"{start.strftime('%A')}, {start.strftime('%b')} {start.day}, {start.year}",
                   "times": clock_range(trip["start"], trip["end"]),
                   "duration": f"{round(trip.get('durationMin') or 0)} min", "distance": miles(trip.get("distanceKm") or 0),
                   "county": ", ".join(f"{c} County" for c in counties) or "County unknown"},
        "strip": context_strip(ri, ctx),
        "counts": {"tickets": len(tickets), "habits": len(habits_all), "unconfirmed": len(unconfirmed)},
        "oneThing": lines["oneThing"], "coachingNote": lines.get("note"), "coachingSource": lines.get("source"),
        "map": ("data:image/png;base64," + base64.b64encode(map_png).decode()) if map_png else None,
        "mapInfo": map_info, "legend": legend,
        "habits": habits[:2], "moreHabits": habits[2:], "cards": cards,
        "moreGroups": group_line(groups[MAX_CARDS:]),
        "unconfirmedLine": group_line(unconf_groups, obs_suffix), "dismissedLine": group_line(dism_groups, obs_suffix),
        "openQuestions": n_open,
        "notChecked": not_checked, "sources": sources,
        "ticketIds": [e["id"] for e in tickets],
        "moreIds": [e["id"] for g in groups[MAX_CARDS:] for e in g["events"]],
    }


def markers(v: Dict[str, Any], applied: Dict[str, Any]) -> List[Dict[str, Any]]:
    """One dot per card (at the group's worst occurrence) and per shown good habit; at most 8."""
    by_id = {e["id"]: e for e in applied["counted"]}
    out = []
    for c in v["cards"]:
        worst = max((by_id[i] for i in c["ids"]), key=lambda e: severity(e["type"], e.get("metrics") or {}))
        loc = worst.get("location") or {}
        if loc.get("lat") is not None:
            out.append({"lat": loc["lat"], "lon": loc["lon"], "label": str(c["n"]),
                        "style": "ticket" if c["category"] == "possible_ticket" else "look"})
    for h in v["habits"]:
        e = by_id[h["id"]]
        loc = e.get("location") or {}
        if e["type"] not in WHOLE_TRIP and loc.get("lat") is not None:
            out.append({"lat": loc["lat"], "lon": loc["lon"], "label": h["letter"], "style": "habit"})
    return out[:MAX_DOTS]


def render_html(home: Home, v: Dict[str, Any]) -> str:
    from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape
    env = Environment(loader=FileSystemLoader(str(home.root / "templates")), autoescape=select_autoescape(["html"]),
                      undefined=StrictUndefined, trim_blocks=True, lstrip_blocks=True)
    return env.get_template("report.html").render(**v)


def html_to_pdf(html: str, pdf: Path) -> None:
    try:
        from playwright.sync_api import Error as PWError, sync_playwright
    except ImportError as exc:
        raise RuntimeError("Playwright is not installed. Run: .venv/bin/pip install playwright && "
                           ".venv/bin/playwright install chromium") from exc
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page()
            page.set_content(html, wait_until="load")
            page.emulate_media(media="print")
            page.pdf(path=str(pdf), format="Letter", print_background=True, prefer_css_page_size=True)
            browser.close()
    except PWError as exc:
        msg = str(exc).splitlines()[0]
        if "Executable doesn't exist" in str(exc):
            msg = "Chromium for Playwright is not installed. Run once: .venv/bin/playwright install chromium"
        raise RuntimeError(f"PDF failed: {msg}") from exc


def run(home: Home, trip_id: str, offline: bool = False, coaching_on: bool = True, pdf: bool = True) -> Dict[str, Any]:
    from .. import review
    ev_dir, en_dir, out = home.stage_dir(trip_id, "events"), home.stage_dir(trip_id, "enriched"), home.stage_dir(trip_id, "report")
    events_doc = json.loads((ev_dir / "events.json").read_text())
    events_doc.setdefault("observations", [])
    ri = json.loads((ev_dir / "trip_report_input.json").read_text())
    ctx = json.loads((en_dir / "context.json").read_text())
    cfg = load_yaml(home.config / "report.yaml") if (home.config / "report.yaml").exists() else {}
    privacy = cfg.get("privacy") or {}
    rv = review.load(home, trip_id)
    applied = review.apply(events_doc, rv)

    # Coaching reads trip_report_input.json (no coordinates), with the review applied.
    status_by_id = {e["id"]: e for b in ("counted", "unconfirmed") for e in applied[b]}
    ri_rev = dict(ri)
    ri_rev["events"] = [{**e, **{k: status_by_id[e["id"]][k] for k in ("reviewStatus", "confidence", "category", "kind",
                                                                       "weight", "couldBeCited")}}
                        for e in ri["events"] + ri.get("observations", []) if e["id"] in status_by_id]
    ri_rev.pop("observations", None)
    counted = applied["counted"]
    groups = groups_of([e for e in counted if e["category"] == "possible_ticket"])[:MAX_CARDS]
    to_fix = [{"id": g["type"], "type": g["type"], "weight": g["weight"], "confidence": g["worst"]["confidence"],
               "category": g["category"], "startMs": g["startMs"]} for g in groups]
    habits = [e for e in counted if e["kind"] == "good_habit"]
    lines = coach.coaching(ri_rev, to_fix, habits, cfg.get("coaching") or {}, home.root, home.cache, enabled=coaching_on)

    v = view(trip_id, events_doc, ri, ctx, applied, rv, lines, None, {})
    pts = route_points(en_dir / "enriched.jsonl")
    png, info = static_map.render(pts, markers(v, applied), cfg.get("map") or {}, home.cache,
                                  trim=bool(privacy.get("trim_ends", True)), trim_m=float(privacy.get("trim_m", 500)),
                                  offline=offline)
    v = view(trip_id, events_doc, ri, ctx, applied, rv, lines, png, info)
    html = render_html(home, v)
    shown = {i for c in v["cards"] for i in c["ids"]}
    missing = [i for i in v["ticketIds"] if i not in shown and i not in v["moreIds"]]
    if missing:                                           # every counted possible ticket must be in the report
        raise ValueError(f"report is missing possible tickets {missing}")

    tmp = out.with_name(out.name + ".tmp")
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)
    (tmp / "report.html").write_text(html)
    (tmp / "map.png").write_bytes(png)
    (tmp / "coaching.json").write_text(json.dumps({k: lines.get(k) for k in
                                                   ("source", "note", "reason", "rejected", "oneThing", "howToAvoid", "goodHabits")},
                                                  indent=2, ensure_ascii=False) + "\n")
    if pdf:
        html_to_pdf(html, tmp / "report.pdf")
    if out.exists():
        shutil.rmtree(out)
    tmp.rename(out)

    c = v["counts"]
    coach_txt = "coaching by Claude" if lines.get("source") == "claude" else f"coaching text unavailable ({lines.get('reason')})"
    files = "report.html and report.pdf" if pdf else "report.html (no PDF)"
    unconf = f", {c['unconfirmed']} unconfirmed" if c["unconfirmed"] else ""
    summary = (f"Report: {c['tickets']} possible ticket{'s' if c['tickets'] != 1 else ''} "
               f"({len(v['cards'])} card{'s' if len(v['cards']) != 1 else ''}), "
               f"{c['habits']} good habit{'s' if c['habits'] != 1 else ''}{unconf}; {coach_txt}. "
               f"Wrote {files}" + (f"; {info['tilesMissing']} map tiles unavailable" if info.get("tilesMissing") else "") + ".")
    return {"summary": summary, "stats": {"tickets": c["tickets"], "coaching": lines.get("source")}}
