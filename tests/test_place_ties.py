# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""place(): a tie between roads goes to the road at the fix nearest the event's midpoint."""
from __future__ import annotations

from test_tripcoach import pt, seg, trip
from tripcoach.detect.core import Event, most_common_near_mid, place


def test_most_common_wins_over_midpoint():
    assert most_common_near_mid([1, 2, 2, 3, 2]) == 2


def test_tie_goes_to_value_nearest_the_middle():
    assert most_common_near_mid([7, 8, 9]) == 8                 # middle index 1
    assert most_common_near_mid([7, 8, 9, 10]) == 9             # middle index 2
    assert most_common_near_mid([5, 5, 6, 6, 7, 7]) == 6        # tied pairs: 6 is at index 3 = middle


def test_tie_equally_far_takes_the_earlier():
    assert most_common_near_mid([None, 4, None, 5, None]) == 4  # both 1 from the middle → earlier


def test_none_is_ignored():
    assert most_common_near_mid([None, None]) is None
    assert most_common_near_mid([]) is None


def test_place_breaks_road_tie_at_event_midpoint():
    # Three fixes on three different roads, one each: the middle fix's road is named.
    pts = [pt(0, 30, way=1), pt(1, 30, way=2), pt(2, 30, way=3)]
    td = trip(pts, segments=[seg(1, name="Alpha Road"), seg(2, name="Beta Street"), seg(3, name="Gamma Drive")])
    ev = Event("harsh_cornering", "risk_factor", pts[0]["t_ms"], pts[-1]["t_ms"], "Harsh cornering", "",
               {}, {}, "medium", "", points=pts)
    assert place(td, ev)["roadName"] == "Beta Street"
    # Order of the fixes, not their way ids, decides.
    ev.points = list(reversed(pts))
    assert place(td, ev)["roadName"] == "Beta Street"
    # Ways 1 and 2 tie with two fixes each; way 2 has a fix at the middle index (2).
    ev.points = [pts[2], pts[0], pts[1], pts[1], pts[0]]
    assert place(td, ev)["roadName"] == "Beta Street"
