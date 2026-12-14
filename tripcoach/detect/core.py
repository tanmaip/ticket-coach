# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""Shared pieces for stage 3: the trip data (read only from 02_enriched/), the
Event record, runs, merging, weights, context factors and enforcement windows.

Confidence = how sure the data is. Weight = how much the event matters.
Weight never changes confidence.
"""
from __future__ import annotations

import copy
import json
import math
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import yaml

WEIGHTS = ["none", "low", "medium", "high"]
CONFIDENCES = ["low", "medium", "high"]
WMO_RAIN = set(range(51, 68)) | set(range(80, 83)) | set(range(95, 100))


def load_yaml(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    with path.open() as fh:
        return yaml.safe_load(fh) or {}


# --- Trip data -----------------------------------------------------------------

DEFAULT_SOURCE = "dashcam-file"


@dataclass
class TripData:
    """Everything stage 3 reads, all from 02_enriched/."""
    points: List[Dict[str, Any]]                 # enriched.jsonl (all fixes, incl. stale)
    segments: Dict[str, Dict[str, Any]]
    context: Dict[str, Any]
    quality: Dict[str, Any]
    sensors: Dict[int, Dict[str, Any]]           # second (ms) → sensors_1hz row
    motion: List[Dict[str, Any]]

    @classmethod
    def load(cls, folder: Path) -> "TripData":
        def jl(name):
            p = folder / name
            return [json.loads(l) for l in p.read_text().splitlines() if l.strip()] if p.exists() else []
        sensors = {r["t_ms"]: r for r in jl("sensors_1hz.jsonl")}
        return cls(points=jl("enriched.jsonl"), segments=json.loads((folder / "segments.json").read_text()),
                   context=json.loads((folder / "context.json").read_text()),
                   quality=json.loads((folder / "data_quality.json").read_text()),
                   sensors=sensors, motion=jl("motion_10hz.jsonl"))

    @property
    def vehicle(self) -> Optional[Dict[str, Any]]:
        """The car the trip was in, if the trip says: {"bodyType", "powertrain", "hp"}. None is a trip whose car is unknown."""
        v = self.context.get("vehicle")
        return v if isinstance(v, dict) and v else None

    @property
    def source(self) -> str:
        """Where the trip's data came from (see config/event_sources.yaml). A trip that says nothing is a dashcam-file trip: that is
        all this pipeline processed before sources existed."""
        return self.context.get("source") or DEFAULT_SOURCE

    # Derived views ---------------------------------------------------------------

    @property
    def fresh(self) -> List[Dict[str, Any]]:
        return [p for p in self.points if not p.get("stale")]

    def segment(self, p: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        return self.segments.get(str(p["osmWayId"])) if p.get("osmWayId") is not None else None

    def doppler_mph(self, p: Dict[str, Any]) -> Optional[float]:
        """GPS Doppler speed only (never position-derived): for speeding and speed rules."""
        if p.get("stale") or not p.get("speedValid") or p.get("speedSource") != "gps_doppler":
            return None
        return p.get("speedMph")

    def any_speed_mph(self, p: Dict[str, Any]) -> Optional[float]:
        """Doppler speed, else position-derived speed: for stop and low-speed checks only."""
        v = self.doppler_mph(p)
        return v if v is not None else (None if p.get("stale") else p.get("speedFromPositionMph"))

    def speed_at(self, t_ms: int, max_gap_ms: int = 1500) -> Optional[float]:
        """Doppler speed of the nearest fresh fix within ``max_gap_ms``."""
        import bisect
        idx = self._speed_index()
        if not idx:
            return None
        k = bisect.bisect_left(idx, (t_ms, float("-inf")))
        best = None
        for j in (k - 1, k):
            if 0 <= j < len(idx):
                d = abs(idx[j][0] - t_ms)
                if d <= max_gap_ms and (best is None or d < best[0]):
                    best = (d, idx[j][1])
        return best[1] if best else None

    def _speed_index(self):
        if not hasattr(self, "_si"):
            self._si = [(p["t_ms"], v) for p in self.fresh if (v := self.doppler_mph(p)) is not None]
        return self._si

    def calibration(self, key: str) -> Tuple[str, str]:
        """(status, detail) for face / hands / seat_belt / phone_in_hand."""
        cal = self.context.get("calibration") or {}
        if not cal:
            return "not_run", "calibration not run"
        c = cal.get(key) or {}
        if cal.get("ran") is False:
            return "not_run", c.get("detail") or "calibration not run"
        return c.get("status", "not_run"), c.get("detail") or ""

    def channel(self, name: str) -> Dict[str, Any]:
        return next((c for c in self.context.get("channels") or [] if c.get("channel") == name), {})

    @property
    def tz(self):
        from zoneinfo import ZoneInfo
        # The trip's own zone (trip.json, from its first GPS point); older enrichments: the configured one.
        return ZoneInfo(self.context.get("localTimeZone") or self.context.get("timezone") or "America/Chicago")


# --- Events ----------------------------------------------------------------------

@dataclass
class Event:
    type: str
    kind: str                                    # violation | risk_factor | good_habit
    start_ms: int
    end_ms: int
    title: str
    description: str
    metrics: Dict[str, Any]
    threshold: Dict[str, Any]
    confidence: str
    confidence_reason: str
    weight: str = "low"
    weight_reasons: List[str] = field(default_factory=list)
    could_be_cited: Optional[Dict[str, Any]] = None
    points: List[Dict[str, Any]] = field(default_factory=list)       # fixes inside the event (for place / map)
    context: List[str] = field(default_factory=list)
    linked: List[str] = field(default_factory=list)
    id: str = ""
    location: Optional[Dict[str, float]] = None
    # Review (stage 3 marks doubtful events; `tripcoach review` asks about them).
    review_reasons: List[str] = field(default_factory=list)   # non-empty = needs review
    review_key: str = ""                          # events with the same key share one question
    review_only: bool = False                     # an observation: never an event unless confirmed
    if_confirmed: Dict[str, Any] = field(default_factory=dict)   # kind / weight / couldBeCited if confirmed
    occurrences: List[Dict[str, Any]] = field(default_factory=list)  # merged detections (60 s merge)

    @property
    def needs_review(self) -> bool:
        return bool(self.review_reasons)

    @property
    def duration_s(self) -> float:
        return round((self.end_ms - self.start_ms) / 1000, 1)

    def raise_weight(self, reason: str, levels: int = 1) -> None:
        if any(reason in r for r in self.weight_reasons):
            return                                          # the same reason counts once
        if self.weight == "none":
            self.weight_reasons.append(f"{reason} (weight stays none)")
            return
        i = min(len(WEIGHTS) - 1, WEIGHTS.index(self.weight) + levels)
        self.weight_reasons.append(f"+{levels}: {reason}" if i != WEIGHTS.index(self.weight) else f"{reason} (already high)")
        self.weight = WEIGHTS[i]

    def set_weight(self, w: str, reason: str) -> None:
        self.weight = w
        self.weight_reasons.append(f"set to {w}: {reason}")


#: The metric that makes one occurrence of a type worse than another (higher = worse).
SEVERITY = {
    "speeding": lambda m: m.get("peakMphOver") or 0,
    "school_zone_speeding": lambda m: m.get("peakMphOver") or 0,
    "rolling_stop": lambda m: m.get("minSpeedMph") or 0,
    "ran_stop_sign": lambda m: m.get("minSpeedMph") or 0,
    "red_light": lambda m: m.get("speedMph") or 0,
    "right_on_red_without_stop": lambda m: m.get("minSpeedMph") or 0,
    "following_too_closely": lambda m: -(m.get("minHeadwayS") or 9),
    "harsh_acceleration": lambda m: m.get("peakG") or 0,
    "harsh_braking": lambda m: m.get("peakG") or 0,
    "harsh_cornering": lambda m: m.get("peakG") or 0,
    "frequent_yawning": lambda m: m.get("yawns") or 0,
}


def severity(ev_type: str, metrics: Dict[str, Any]) -> float:
    f = SEVERITY.get(ev_type)
    return f(metrics) if f else (metrics.get("durationS") or 0)


def merge_events(events: List["Event"], gap_ms: int) -> List["Event"]:
    """Combine same-type events less than ``gap_ms`` apart into one: the worst occurrence
    gives the values, durations add up, the highest weight wins, and every occurrence is
    kept in ``occurrences``."""
    out: List[Event] = []
    groups: Dict[tuple, List[List[Event]]] = {}
    for e in sorted(events, key=lambda e: e.start_ms):
        k = (e.type, e.review_only, e.review_key)
        runs_ = groups.setdefault(k, [])
        if runs_ and e.start_ms - max(x.end_ms for x in runs_[-1]) < gap_ms:
            runs_[-1].append(e)
        else:
            runs_.append([e])
    for runs_ in groups.values():
        for grp in runs_:
            if len(grp) == 1:
                e = grp[0]
                e.occurrences = [_occurrence(e)]
                out.append(e)
                continue
            worst = max(grp, key=lambda e: severity(e.type, e.metrics))
            heavy = max(grp, key=lambda e: WEIGHTS.index(e.weight))
            m = dict(worst.metrics)
            for key in ("durationS", "secondsOverThreshold", "yawns"):
                if all(isinstance(e.metrics.get(key), (int, float)) for e in grp):
                    m[key] = round(sum(e.metrics[key] for e in grp), 1)
            total = sum((e.end_ms - e.start_ms) for e in grp) / 1000
            merged = Event(worst.type, worst.kind, grp[0].start_ms, max(e.end_ms for e in grp), worst.title,
                           f"{worst.description} Combined {len(grp)} detections less than {gap_ms // 1000} s apart "
                           f"({total:.0f} s in total).",
                           m, worst.threshold, worst.confidence, worst.confidence_reason, heavy.weight,
                           list(heavy.weight_reasons), worst.could_be_cited or next((e.could_be_cited for e in grp if e.could_be_cited), None),
                           points=[p for e in grp for p in e.points],
                           review_reasons=sorted({r for e in grp for r in e.review_reasons}),
                           review_key=worst.review_key, review_only=worst.review_only,
                           if_confirmed=dict(worst.if_confirmed),
                           occurrences=[_occurrence(e) for e in grp])
            merged.linked = [x for e in grp for x in e.linked]
            out.append(merged)
    return sorted(out, key=lambda e: e.start_ms)


def _occurrence(e: "Event") -> Dict[str, Any]:
    return {"startMs": e.start_ms, "endMs": e.end_ms, "durationS": e.duration_s,
            "severity": round(severity(e.type, e.metrics), 3), "metrics": e.metrics}


def min_conf(*cs: str) -> str:
    return min(cs, key=CONFIDENCES.index)


# --- Runs --------------------------------------------------------------------------

@dataclass
class Run:
    start_ms: int
    end_ms: int                                   # end of the last sample (start + sample period)
    items: List[Any]


def runs(samples: Iterable[Tuple[int, bool, Any]], period_ms: int, max_gap_ms: int) -> List[Run]:
    """Consecutive true samples (time-ordered (t_ms, condition, item)); a gap longer
    than ``max_gap_ms`` between true samples ends a run."""
    out: List[Run] = []
    cur: Optional[Run] = None
    last_t = None
    for t, cond, item in samples:
        if cond and cur is not None and last_t is not None and t - last_t <= max_gap_ms:
            cur.items.append(item)
            cur.end_ms = t + period_ms
        elif cond:
            cur = Run(t, t + period_ms, [item])
            out.append(cur)
        else:
            cur = None
        last_t = t if cond else None
    return out


def merge_runs(rs: List[Run], gap_ms: int) -> List[Run]:
    """Merge runs that start less than ``gap_ms`` after the previous one ended."""
    out: List[Run] = []
    for r in sorted(rs, key=lambda r: r.start_ms):
        if out and r.start_ms - out[-1].end_ms < gap_ms:
            out[-1].end_ms = max(out[-1].end_ms, r.end_ms)
            out[-1].items.extend(r.items)
        else:
            out.append(Run(r.start_ms, r.end_ms, list(r.items)))
    return out


# --- Context factors and enforcement windows --------------------------------------------

def _t(s: str) -> time:
    return time.fromisoformat(str(s))


def _d(v) -> date:
    return v if isinstance(v, date) else date.fromisoformat(str(v))


def enforcement_windows(t_ms: int, cal: Dict[str, Any]) -> List[str]:
    """Calendar tags (late_night, weekend_night, holiday:<name>) active at ``t_ms``."""
    from zoneinfo import ZoneInfo
    local = datetime.fromtimestamp(t_ms / 1000, tz=ZoneInfo(cal.get("timezone", "America/Chicago")))
    tags = []
    ln = cal.get("late_night")
    if ln and _in_window(local, _t(ln["start"]), _t(ln["end"])):
        tags.append("late_night")
    wn = cal.get("weekend_nights")
    if wn:
        days = [d.lower() for d in wn.get("days", [])]
        start, end = _t(wn["start"]), _t(wn["end"])
        names = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
        today, yesterday = names[local.weekday()], names[(local.weekday() - 1) % 7]
        if (today in days and local.time() >= start) or (yesterday in days and local.time() < end):
            tags.append("weekend_night")
    for h in cal.get("holiday_periods") or []:
        if _d(h["from"]) <= local.date() <= _d(h["to"]):
            tags.append(f"holiday:{h.get('name', 'holiday period')}")
    return tags


def _in_window(local: datetime, start: time, end: time) -> bool:
    t = local.time()
    return start <= t < end if start <= end else (t >= start or t < end)


def context_factors(td: TripData, ev: Event) -> List[str]:
    """Conditions in effect during the event (facts from 02_enriched)."""
    pts = ev.points or [p for p in td.fresh if ev.start_ms <= p["t_ms"] <= ev.end_ms]
    tags = set()
    if any(p.get("schoolZoneActive") is True for p in pts):
        tags.add("school_zone_active")
    if any(p.get("workZone") for p in pts):
        tags.add("work_zone")
    if any(p.get("glareLikely") for p in pts):
        tags.add("sun_glare")
    sun = td.context.get("sun") or {}
    minute = datetime.fromtimestamp(ev.start_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    if (sun.get(minute) or {}).get("headlightsRequired"):
        tags.add("dark")
    hour = datetime.fromtimestamp(ev.start_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:00Z")
    wx = ((td.context.get("weather") or {}).get("hours") or {}).get(hour) or {}
    if (wx.get("precipitationMm") or 0) > 0 or (wx.get("weatherCode") in WMO_RAIN):
        tags.add("rain")
    if wx.get("visibilityUnder1000ft"):
        tags.add("low_visibility")
    return sorted(tags)


def most_common_near_mid(vals: Sequence[Any]) -> Any:
    """The most common non-None value. On a tie, the tied value seen at the position nearest
    the middle of ``vals`` (the event's midpoint), earlier first: deterministic, unlike
    ``max(set(vals), key=vals.count)``, whose tie order depends on set iteration."""
    seen = [(i, v) for i, v in enumerate(vals) if v is not None]
    if not seen:
        return None
    counts: Dict[Any, int] = {}
    for _, v in seen:
        counts[v] = counts.get(v, 0) + 1
    top = max(counts.values())
    mid = len(vals) // 2
    return min(((i, v) for i, v in seen if counts[v] == top), key=lambda iv: (abs(iv[0] - mid), iv[0]))[1]


def place(td: TripData, ev: Event) -> Dict[str, Any]:
    """Road, city, county and likely agency / court where the event happened (the
    most common values over its fixes; a tie goes to the fix nearest the event's
    midpoint), plus a map position."""
    pts = ev.points or [p for p in td.fresh if ev.start_ms <= p["t_ms"] <= ev.end_ms]
    if not pts:                                                   # nearest fix
        pts = sorted(td.fresh, key=lambda p: abs(p["t_ms"] - ev.start_ms))[:1]
    def common(key):
        return most_common_near_mid([p.get(key) for p in pts])
    seg = None
    wid = common("osmWayId")
    if wid is not None:
        seg = td.segments.get(str(wid))
    jkey = common("jurisdiction")
    j = (td.context.get("jurisdictions") or {}).get(jkey) or {}
    mid = pts[len(pts) // 2] if pts else None
    return {"roadName": seg.get("roadName") if seg else None, "roadType": common("roadType"),
            "city": common("city"), "county": common("county"),
            "likelyAgency": j.get("likelyAgency") or [], "likelyCourt": j.get("likelyCourt") or [],
            "location": {"lat": mid["lat"], "lon": mid["lon"]} if mid else None}


#: Event types that describe the whole trip, not one spot.
WHOLE_TRIP_TYPES = {"smooth_acceleration", "held_the_limit", "full_stops"}
LOCATION_BUCKET_M = 50


def location_key(td: TripData, ev: "Event") -> Optional[str]:
    """The fixed map feature an event belongs to, so the same spot matches across trips:
    ``node/<id>`` for stop signs and signals, else ``way/<osmWayId>@<metres>``, the way plus
    a 50 m bucket of the distance along it (``wayOffsetM``). None for whole-trip habits or
    when the event is not on a matched road."""
    if ev.type in WHOLE_TRIP_TYPES:
        return None
    pts = ev.points or [p for p in td.fresh if ev.start_ms <= p["t_ms"] <= ev.end_ms]
    if ev.type in ("rolling_stop", "ran_stop_sign") and ev.metrics.get("stopNodeId") is not None:
        return f"node/{ev.metrics['stopNodeId']}"
    if ev.type in ("red_light", "right_on_red_without_stop"):
        sig = [p["signalNodeId"] for p in pts if p.get("signalNodeId") is not None]
        if sig:
            return f"node/{max(set(sig), key=sig.count)}"
    if not pts:
        return None
    mid = len(pts) // 2
    usable = [(abs(i - mid), p) for i, p in enumerate(pts)
              if p.get("osmWayId") is not None and p.get("wayOffsetM") is not None]
    if not usable:
        return None
    p = min(usable, key=lambda x: x[0])[1]
    bucket = int(p["wayOffsetM"] // LOCATION_BUCKET_M) * LOCATION_BUCKET_M
    return f"way/{p['osmWayId']}@{bucket}"


def local_iso(t_ms: int, tz) -> str:
    return datetime.fromtimestamp(t_ms / 1000, tz=tz).isoformat(timespec="seconds")


def haversine_m(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6_371_008.8 * math.asin(math.sqrt(min(1.0, a)))


# --- Event sources -------------------------------------------------------------------

class EventSources:
    """Which sources can detect which event types, and at what thresholds and confidence (config/event_sources.yaml)."""

    def __init__(self, doc: Dict[str, Any]):
        self.sources: Dict[str, Any] = doc.get("sources") or {}
        self.events: Dict[str, Dict[str, Any]] = doc.get("events") or {}

    def supports(self, event_type: str, source: str) -> bool:
        """A type the table does not list is not restricted; a listed type needs an entry for the source."""
        return source in self.events[event_type] if event_type in self.events else True

    def supports_any(self, event_types, source: str) -> bool:
        return any(self.supports(t, source) for t in event_types)

    def max_confidence(self, event_type: str, source: str) -> Optional[str]:
        return ((self.events.get(event_type) or {}).get(source) or {}).get("max_confidence")

    def max_weight(self, event_type: str, source: str) -> Optional[str]:
        return ((self.events.get(event_type) or {}).get(source) or {}).get("max_weight")

    def headline(self, event_type: str, source: str) -> bool:
        """False when events of this type from this source are never a headline (a hotspot, a week's or month's focus)."""
        return ((self.events.get(event_type) or {}).get(source) or {}).get("headline", True) is not False

    def note(self, event_type: str, source: str) -> Optional[str]:
        return ((self.events.get(event_type) or {}).get(source) or {}).get("note")

    def thresholds_for(self, base: Dict[str, Any], source: str) -> Dict[str, Any]:
        """The thresholds this source uses: the base values with each supported event's overrides for the source merged over them."""
        out = copy.deepcopy(base)
        for event_type, by_source in self.events.items():
            for section, over in (((by_source.get(source) or {}).get("thresholds")) or {}).items():
                out[section] = {**(out.get(section) or {}), **over}
        return out


# --- Vehicle types ---------------------------------------------------------------------

class VehicleTypes:
    """What kind of car a trip was in changes its harsh thresholds, and how much a creeping speed matters (config/vehicle_types.yaml)."""

    def __init__(self, doc: Dict[str, Any]):
        self.body_types: Dict[str, Any] = doc.get("body_types") or {}
        self.speed_creep: Dict[str, Any] = doc.get("speed_creep") or {}

    def thresholds_for(self, base: Dict[str, Any], vehicle: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """The base thresholds with the car's body type's own values merged over them; a trip with no car, or an unknown type, is unchanged."""
        over = ((self.body_types.get((vehicle or {}).get("bodyType")) or {}).get("thresholds")) or {}
        if not over:
            return base
        out = copy.deepcopy(base)
        for section, values in over.items():
            out[section] = {**(out.get(section) or {}), **values}
        return out

    def powerful_and_quiet(self, vehicle: Optional[Dict[str, Any]]) -> bool:
        v, sc = vehicle or {}, self.speed_creep
        if not v or not sc:
            return False
        powertrain = v.get("powertrain")
        quiet = powertrain in (sc.get("quiet_powertrains") or [])
        powerful = powertrain == "electric" or (v.get("hp") or 0) >= sc.get("powerful_hp", 10 ** 9)
        return quiet and powerful
