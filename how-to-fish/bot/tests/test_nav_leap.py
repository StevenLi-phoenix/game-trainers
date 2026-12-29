"""Offline tests for 'leap' edges (hops over steep risers on fine grids) and the hazard-proximity guard for teleports / rescues."""
from __future__ import annotations

import numpy as np
import pytest

from bot import nav
from bot.nav import NavGrid, NavParams, find_path

CELL = 0.25


def staircase(risers=3, rise=1.0, tread=1.5, ramp_cells=4, nz=40, ground=0.0):
    """Ground at `ground`, then `risers` steps: a 45-degree ramp of `ramp_cells` cells (too steep to walk: ok mask False in the middle) rising `rise`,
    then a flat tread of `tread` m.  Runs along +x; uniform in z."""
    xs = [ground] * 20
    h = ground
    for _ in range(risers):
        for i in range(1, ramp_cells + 1):
            xs.append(h + rise * i / ramp_cells)
        h += rise
        xs.extend([h] * int(tread / CELL))
    row = np.array(xs, dtype=np.float32)
    return np.tile(row, (nz, 1))


def make(H, **kw):
    return NavGrid.from_heightfield(H, cell=CELL, water_y=-5.0, x0=0.0, z0=0.0, params=NavParams(cell=CELL), **kw)


def test_leaps_are_built_on_fine_grids_only():
    g = make(staircase())
    assert g.leaps, "no leap edges on a 0.25 m grid with steep risers"
    coarse = NavGrid.from_heightfield(staircase(), cell=0.5, water_y=-5.0, params=NavParams(cell=0.5))
    assert not coarse.leaps


def test_a_staircase_of_steep_risers_is_climbed_with_leaps(monkeypatch):
    H = staircase(risers=3, rise=1.0)
    g = make(H)
    n = H.shape[1]
    start = g.point(5, 20)
    goal = g.point(n - 3, 20)
    r = find_path(g, start, goal)
    assert r["ok"], r
    assert r["jumps"] >= 3                                        # one leap per riser
    assert r["snap_dist"] < 0.5
    # without leap edges the top is not reachable
    monkeypatch.setattr(nav, "LEAP_CELL_MAX", 0.0)
    g2 = make(H)
    assert not g2.leaps
    r2 = find_path(g2, start, goal, max_snap=1.0)
    assert (not r2["ok"]) or r2["snap_dist"] > 1.0


def test_a_riser_higher_than_the_jump_is_not_leapt():
    g = make(staircase(risers=1, rise=1.6))
    n = g.nx
    r = find_path(g, g.point(5, 20), g.point(n - 3, 20), max_snap=1.0)
    assert (not r["ok"]) or r["snap_dist"] > 1.0


def test_banning_a_leap_replans_without_it():
    g = make(staircase(risers=1, rise=1.0))
    n = g.nx
    a, b = g.point(5, 20), g.point(n - 3, 20)
    r = find_path(g, a, b)
    assert r["ok"] and r["jumps"] >= 1
    k = [i for i, kd in enumerate(r["kinds"]) if kd == "jump"][0]
    takeoff = r["points"][k - 1]
    nb = g.ban_jump_edges(takeoff[0], takeoff[2], radius=20.0, ttl=60.0)
    assert nb > 0
    r2 = find_path(g, a, b, max_snap=1.0)
    assert (not r2["ok"]) or r2["snap_dist"] > 1.0


def test_hazard_near_and_is_dry_keep_teleports_off_lava():
    H = np.full((60, 80), 2.0, dtype=np.float32)
    hz = np.zeros(H.shape, dtype=bool)
    hz[:, 40:44] = True                                          # a lava river along z, x 10..11 m
    g = NavGrid.from_heightfield(H, cell=CELL, water_y=-1.0, params=NavParams(cell=CELL))
    g.hz = hz
    assert nav.hazard_near(g, 10.5, 7.0, 0.5)
    assert nav.hazard_near(g, 9.0, 7.0, 2.0)
    assert not nav.hazard_near(g, 5.0, 7.0, 2.0)
    assert not nav._is_dry(g, 9.5, 7.0)                           # 1 m beside the river: not an acceptable teleport / rescue landing
    assert nav._is_dry(g, 5.0, 7.0)
    d = nav.nearest_dry(g, (10.2, 2.0, 7.0), max_dist=10.0)
    assert d["ok"] and not nav.hazard_near(g, d["pos"][0], d["pos"][2], 1.4)
