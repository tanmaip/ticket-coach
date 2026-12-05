#!/usr/bin/env python3
# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""Builds the recorded-style fixture responses used by the enrichment tests.

    python tests/fixtures/build_fixtures.py

overpass_test_area.json is an Overpass ``out body`` response for a small
made-up area in Austin, TX (local x/y metres around LAT0, LON0):

  way 100 "Test Freeway"     motorway, oneway eastbound along y = 0, maxspeed "70 mph"
  way 101 "Frontage Road"    primary, oneway WESTbound along y = +20, maxspeed "72" (km/h)
  way 102 "Elm Street"       residential, two-way, north-south at x = +300, no maxspeed,
                             maxspeed:conditional set, a stop sign (no direction tag) at y = -20,
                             20 m before its north end
  way 103 "Oak Avenue"       tertiary, oneway northbound at x = -300 (y -400 → -50), maxspeed "35 mph",
                             traffic signal at y = -200
  way 104 "Pine Street"      residential, two-way, east-west at y = -200 (x -600 → -100), no maxspeed
  way 105 "Work Lane"        construction, highway=construction
  way 200 "Test Elementary School"  amenity=school area around x -450..-350, y -320..-260
  node 201 "No Schedule Academy"    amenity=school point at x 330, y -150
  relation 300               restriction no_left_turn, from 103 via node to 104
  ways 110-112 "Maple Road"  secondary chain along y = -700 sharing end nodes: 110 "45 mph",
                             111 untagged, 112 "45 mph"  → 111 inherits 45 from its neighbors
  ways 120-122 "Birch Road"  secondary chain along y = -900: 120 "45 mph", 121 untagged, 122 "35 mph"
                             → neighbors disagree, 121 falls back to the class default
  ways 140-142 "Ash Road"    secondary chain along y = -1100: 140 "45 mph", 141 and 142 untagged
                             → 141 inherits 45 from one side only (low confidence)
  way 130 "Cedar Lane"       residential, two-way, north-south at x = +700 (y -400 → 0), stop signs
                             with no direction tag 10 m from each end (y -390 and y -10), and one
                             at y -200 tagged direction=backward (applies to southbound traffic)

open_meteo_forecast_2026-12-01.json / open_meteo_archive_2026-11-01.json are
Open-Meteo hourly responses (the archive one has no visibility, as ERA5 does not).
"""
from __future__ import annotations

import json
import math
from pathlib import Path

HERE = Path(__file__).resolve().parent
LAT0, LON0 = 30.2672, -97.7431
KX = math.cos(math.radians(LAT0)) * 6_371_008.8 * math.pi / 180
KY = 6_371_008.8 * math.pi / 180


def ll(x: float, y: float):
    return round(LAT0 + y / KY, 7), round(LON0 + x / KX, 7)


def build_overpass():
    nodes, ways = {}, []
    nid = [1000]

    def node(x, y, tags=None):
        nid[0] += 1
        lat, lon = ll(x, y)
        nodes[nid[0]] = {"type": "node", "id": nid[0], "lat": lat, "lon": lon, **({"tags": tags} if tags else {})}
        return nid[0]

    def line(pts, tags_at=None):
        tags_at = tags_at or {}
        return [node(x, y, tags_at.get(i)) for i, (x, y) in enumerate(pts)]

    fwy = line([(x, 0) for x in range(-600, 601, 100)])
    ways.append({"type": "way", "id": 100, "nodes": fwy,
                 "tags": {"highway": "motorway", "oneway": "yes", "name": "Test Freeway", "ref": "I 99",
                          "maxspeed": "70 mph", "lanes": "3"}})
    fr = line([(x, 20) for x in range(600, -601, -100)])          # drawn westbound = its direction
    ways.append({"type": "way", "id": 101, "nodes": fr,
                 "tags": {"highway": "primary", "oneway": "yes", "name": "Frontage Road", "maxspeed": "72"}})
    elm = line([(300, y) for y in range(-400, 1, 20)], {19: {"highway": "stop"}})   # y = -20 is index 19
    ways.append({"type": "way", "id": 102, "nodes": elm,
                 "tags": {"highway": "residential", "name": "Elm Street",
                          "maxspeed:conditional": "20 mph @ (Mo-Fr 07:00-08:00)"}})
    oak = line([(-300, y) for y in range(-400, -49, 50)], {4: {"highway": "traffic_signals"}})  # y = -200
    ways.append({"type": "way", "id": 103, "nodes": oak,
                 "tags": {"highway": "tertiary", "oneway": "yes", "name": "Oak Avenue", "maxspeed": "35 mph"}})
    pine_pts = [(x, -200) for x in range(-600, -99, 50)]
    pine = [n for n in line(pine_pts)]
    ways.append({"type": "way", "id": 104, "nodes": pine, "tags": {"highway": "residential", "name": "Pine Street"}})
    work = line([(500, -300), (500, -500)])
    ways.append({"type": "way", "id": 105, "nodes": work, "tags": {"highway": "construction", "name": "Work Lane",
                                                                    "construction": "residential"}})
    school = line([(-450, -320), (-350, -320), (-350, -260), (-450, -260)])
    ways.append({"type": "way", "id": 200, "nodes": school + [school[0]],
                 "tags": {"amenity": "school", "name": "Test Elementary School"}})
    lat, lon = ll(330, -150)
    nodes[201] = {"type": "node", "id": 201, "lat": lat, "lon": lon,
                  "tags": {"amenity": "school", "name": "No Schedule Academy"}}
    def chain(wid0, name, y, tags_list):
        """Three ways end to end along y, sharing their end nodes."""
        shared = [node(x, y) for x in (-600, -400, -200, 0)]
        for k, extra in enumerate(tags_list):
            mid = node((-600 + 200 * k) + 100, y)
            ways.append({"type": "way", "id": wid0 + k, "nodes": [shared[k], mid, shared[k + 1]],
                         "tags": {"highway": "secondary", "name": name, **extra}})
    chain(110, "Maple Road", -700, [{"maxspeed": "45 mph"}, {}, {"maxspeed": "45 mph"}])
    chain(120, "Birch Road", -900, [{"maxspeed": "45 mph"}, {}, {"maxspeed": "35 mph"}])
    chain(140, "Ash Road", -1100, [{"maxspeed": "45 mph"}, {}, {}])          # tagged on one side only
    cedar = line([(700, y) for y in range(-400, 1, 10)],
                 {1: {"highway": "stop"}, 20: {"highway": "stop", "direction": "backward"}, 39: {"highway": "stop"}})
    ways.append({"type": "way", "id": 130, "nodes": cedar, "tags": {"highway": "residential", "name": "Cedar Lane"}})
    rel = {"type": "relation", "id": 300, "tags": {"type": "restriction", "restriction": "no_left_turn"},
           "members": [{"type": "way", "ref": 103, "role": "from"}, {"type": "node", "ref": oak[4], "role": "via"},
                       {"type": "way", "ref": 104, "role": "to"}]}
    doc = {"version": 0.6, "generator": "Overpass API (fixture)",
           "osm3s": {"timestamp_osm_base": "2026-11-30T12:00:00Z",
                     "copyright": "The data included in this document is from www.openstreetmap.org."},
           "elements": list(nodes.values()) + ways + [rel]}
    (HERE / "overpass_test_area.json").write_text(json.dumps(doc, indent=1))


def build_weather():
    def doc(day, with_vis):
        times = [f"{day}T{h:02d}:00" for h in range(24)]
        hourly = {"time": times,
                  "temperature_2m": [10.0 + h * 0.5 for h in range(24)],
                  "precipitation": [0.0] * 20 + [0.4, 1.2, 0.0, 0.0],
                  "cloud_cover": [h * 4 for h in range(24)],
                  "weather_code": [0] * 20 + [61, 63, 3, 3],
                  "wind_speed_10m": [12.5] * 24}
        units = {"time": "iso8601", "temperature_2m": "°C", "precipitation": "mm", "cloud_cover": "%",
                 "weather_code": "wmo code", "wind_speed_10m": "km/h"}
        if with_vis:
            hourly["visibility"] = [24140.0] * 23 + [None]
            units["visibility"] = "m"
        return {"latitude": 30.25, "longitude": -97.75, "generationtime_ms": 0.1, "utc_offset_seconds": 0,
                "timezone": "GMT", "timezone_abbreviation": "GMT", "elevation": 150.0,
                "hourly_units": units, "hourly": hourly}
    (HERE / "open_meteo_forecast_2026-12-01.json").write_text(json.dumps(doc("2026-12-01", True), indent=1))
    (HERE / "open_meteo_archive_2026-11-01.json").write_text(json.dumps(doc("2026-11-01", False), indent=1))


if __name__ == "__main__":
    build_overpass()
    build_weather()
    print("fixtures written to", HERE)
