"""Offline tests for the sprint-jump-across-lava ('gap') leaps: edge generation, A* use, hazard pricing of an airborne crossing, walk_path, nav_go_to,
and kite_step / leap_over_hazard choosing to jump instead of standing still."""
from __future__ import annotations

import math

import numpy as np
import pytest

from bot import nav
from bot.nav import find_path, nav_go_to
from bot.tests.test_nav import CELL, SimGame, clock, field, grid_from, pt  # noqa: F401


def lava_field(nx=120, nz=60, x0=40, x1=46):
    """A wall-less field with a lava strip (cells x0..x1 along the whole z extent) - no way round."""
    g = grid_from(field(nx, nz))
    g.hz[:, x0:x1] = True
    nav._combine_hazards(g, None)
    return g


def test_gap_leap_edges_exist_over_a_narrow_strip_and_not_over_a_wide_one():
    g = lava_field(x0=40, x1=45)                                    # 2.5 m strip (CELL 0.5): x 20.0 .. 22.0
    ix, iz = g.cell_of(19.5, 15.0)
    e = nav.gap_leaps_from(g, ix, iz, headings=16)
    assert e, "a 2.5 m lava strip must be jumpable"
    east = [x for x in e if abs(x["heading"] - 90.0) < 1.0]
    assert east and 2.5 <= east[0]["d"] <= 4.6 and east[0]["haz_m"] >= 2.0
    assert g.hz[east[0]["dst"][1], east[0]["dst"][0]] == False  # noqa: E712
    wide = lava_field(x0=40, x1=60)                                 # 10 m strip
    ix, iz = wide.cell_of(19.5, 15.0)
    assert not [x for x in nav.gap_leaps_from(wide, ix, iz) if abs(x["heading"] - 90.0) < 1.0]


def test_find_path_jumps_the_strip_and_prices_the_flight_at_zero_damage():
    g = lava_field(x0=40, x1=45)
    r = find_path(g, pt(10, 30), pt(100, 30))
    assert r["ok"] and "gap" in r["kinds"], r["kinds"]
    est = nav.hazard_dmg_est(g, r)
    assert est["dmg"] == pytest.approx(0.0), est                    # airborne over the lava: no contact
    # the same plan priced as a walk through the lava (kinds ignored) would be lethal
    walked = nav.hazard_dmg_est(g, r["points"])
    assert walked["dmg"] > 20.0


def test_a_wide_strip_is_still_a_priced_crossing_not_a_jump():
    g = lava_field(x0=40, x1=70)
    r = find_path(g, pt(10, 30), pt(110, 30))
    assert r["ok"] and "gap" not in r["kinds"]
    assert nav.hazard_dmg_est(g, r)["dmg"] > 40.0


def test_nav_go_to_sprint_jumps_the_lava_strip_without_touching_it(clock):
    g = lava_field(x0=40, x1=45)
    sim = clock(SimGame(g, pt(10, 30), yaw=90.0))
    r = nav_go_to(sim, pt(100, 30), tol=1.5, timeout=40, grid=g, sprint=False, max_hazard_dmg=5.0)
    assert r["ok"], r
    assert sim.lava_secs == 0.0 and not sim.teleports
    assert sim.x > 40.0


def test_a_lethal_unjumpable_crossing_is_still_refused(clock):
    g = lava_field(x0=40, x1=70)
    sim = clock(SimGame(g, pt(10, 30), yaw=90.0))
    r = nav_go_to(sim, pt(110, 30), tol=1.5, timeout=30, grid=g, max_hazard_dmg=20.0)
    assert not r["ok"] and r["reason"] == "hazard_lethal"


def test_leap_over_hazard_clears_a_burning_pool_between_us_and_the_far_side(clock):
    g = lava_field(x0=40, x1=45)
    sim = clock(SimGame(g, pt(36, 30), yaw=0.0))                    # standing 2 m before the strip
    r = nav.leap_over_hazard(sim, g, away_from=(10.0, 0.5, 15.0))   # a threat on our side (west of us)
    assert r["ok"], r
    assert sim.x > 22.5 and sim.lava_secs == 0.0


def _pen_field():
    """A 7 x 6 m pen (walls all round) whose east side opens onto a 2.5 m lava strip and open ground beyond; threat inside the pen."""
    H = np.full((60, 120), 8.0, dtype=np.float32)               # rock everywhere
    H[24:36, 26:40] = 0.5                                        # the pen: x 13..20 m, z 12..18 m
    H[24:36, 40:45] = 0.5                                        # the lava strip (x 20..22.5)
    H[16:44, 45:90] = 0.5                                        # open ground beyond
    g = grid_from(H)
    g.hz[24:36, 40:45] = True
    nav._combine_hazards(g, None)
    return g


def test_kite_step_leaps_over_the_lava_when_boxed_into_a_pen(clock):
    g = _pen_field()
    sim = clock(SimGame(g, pt(36, 30), yaw=270.0))               # (18, 15): east side of the pen, 2 m before the lava
    st = sim.state()
    k = nav.kite_step(sim, g, (14.5, 0.5, 15.0), (0.0, 0.0, 0.0), desired_range=(5.0, 9.0), state=st, escape=False, danger_hp=40.0)   # a lunge is coming: staying costs ~40 hp
    assert k["mode"] == "leap" and k["ok"], k
    assert sim.x > 22.5 and sim.lava_secs == 0.0
    nav.kite_stop(sim)


def test_kite_step_without_a_hazard_never_leaps(clock):
    g = grid_from(field(80, 80))
    sim = clock(SimGame(g, pt(40, 40), yaw=0.0))
    k = nav.kite_step(sim, g, (30.0, 0.5, 20.0), (0.0, 0.0, 0.0), desired_range=(4.0, 8.0), state=sim.state(), escape=False)
    assert k["mode"] != "leap"
    nav.kite_stop(sim)


def test_kite_step_prefers_ordinary_room_over_a_leap_when_there_is_no_danger(clock):
    g = _pen_field()
    sim = clock(SimGame(g, pt(36, 30), yaw=270.0))
    k = nav.kite_step(sim, g, (14.5, 0.5, 15.0), (0.0, 0.0, 0.0), desired_range=(5.0, 9.0), state=sim.state(), escape=False)
    assert k["mode"] != "leap"
    nav.kite_stop(sim)


# ---------------------------------------------------------------------------------------------------- keep_camera
def test_keys_for_heading_maps_world_heading_to_camera_relative_wasd():
    k = nav.keys_for_heading
    assert k(0.0, 0.0) == {"W"} and k(90.0, 0.0) == {"D"} and k(180.0, 0.0) == {"S"} and k(270.0, 0.0) == {"A"}
    assert k(45.0, 0.0) == {"W", "D"} and k(225.0, 0.0) == {"S", "A"}
    assert k(90.0, 90.0) == {"W"} and k(0.0, 90.0) == {"A"} and k(180.0, 90.0) == {"D"}           # camera turned: same world heading, other keys
    assert k(10.0, 0.0, sprint=True) == {"W", "shift"}
    # in-between angle with a clock: the two nearest combos alternate, the mean follows the angle
    seen = [frozenset(k(22.5, 0.0, t=t / 100.0)) for t in range(0, 32)]
    assert {frozenset({"W"}), frozenset({"W", "D"})} == set(seen)


def test_walk_path_keep_camera_never_turns_the_camera_and_arrives(clock):
    g = grid_from(field(120, 80))
    sim = clock(SimGame(g, pt(10, 10), yaw=0.0))                    # camera fixed looking north (+z); the goal is far to the east / north-east
    turned = []
    orig = sim.look_at
    sim.look_at = lambda *a, **kw: (turned.append(1), orig(*a, **kw))[1]
    r = nav_go_to(sim, pt(100, 60), tol=1.5, timeout=40, grid=g, keep_camera=True)
    assert r["ok"], r
    assert not turned and sim.yaw == 0.0 and not sim.teleports


def test_keep_camera_sprint_jump_over_lava_with_the_camera_pointing_away(clock):
    g = lava_field(x0=40, x1=45)
    sim = clock(SimGame(g, pt(10, 30), yaw=270.0))                  # camera looks WEST while we have to go EAST over the strip (the boss is behind us)
    turned = []
    orig = sim.look_at
    sim.look_at = lambda *a, **kw: (turned.append(1), orig(*a, **kw))[1]
    r = nav_go_to(sim, pt(100, 30), tol=1.5, timeout=40, grid=g, sprint=False, max_hazard_dmg=5.0, keep_camera=True)
    assert r["ok"], r
    assert sim.lava_secs == 0.0 and not turned and sim.yaw == 270.0
