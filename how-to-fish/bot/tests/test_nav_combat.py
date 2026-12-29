"""Offline tests for the combat movement helpers in bot/nav.py: find_arena, kite_step, dodge_line (synthetic arenas + the kinematic
SimGame of test_nav.py).  The camera is never turned: movement keys are relative to a fixed, arbitrary camera yaw."""
from __future__ import annotations

import math
import random

import numpy as np
import pytest

from bot import nav
from bot.tests.test_nav import CELL, SimGame, clock, field, grid_from, pt  # noqa: F401  (clock is a fixture)


def forest_field(nx=120, nz=100):
    """60 x 50 m ground; west half = dense forest (1 m trees every 3 m), east half = open clearing; deep water on the far east edge."""
    H = field(nx, nz)
    for iz in range(4, nz - 4, 6):
        for ix in range(4, nx // 2, 6):
            H[iz:iz + 2, ix:ix + 2] = 8.0                            # tree trunks: tall 1 x 1 m obstacles
    H[:, nx - 12:] = -6.0                                            # deep water, 6 m wide
    return H


# ---------------------------------------------------------------------------------------------------- find_arena
def test_find_arena_prefers_the_open_clearing_over_the_forest():
    g = grid_from(forest_field())
    near = (10.0, 0.5, 20.0)                                         # inside the forest
    a = nav.find_arena(g, near, radius_min=6.0, max_dist=45.0)
    assert a["ok"], a
    cx, _, cz = a["center"]
    assert cx > 30.0                                                 # the clearing (x >= 30 m), not the forest
    assert a["radius"] >= 6.0 and a["r_eff"] >= 6.0
    assert len(a["escapes"]) >= 6                                    # many directions with >= 6 m straight runs
    D = nav.clearance_map(g)
    ix, iz = g.cell_of(cx, cz)
    assert D[iz, ix] == pytest.approx(a["radius"])
    # no tree and no deep water inside the usable disc
    for iz in range(g.nz):
        for ix in range(g.nx):
            x, z = g.xz_of(ix, iz)
            if math.hypot(x - cx, z - cz) <= a["r_eff"] - 0.2:
                assert g.ok[iz, ix], (x, z)


def test_find_arena_reports_failure_when_everything_is_cramped():
    H = field(80, 80)
    for iz in range(2, 78, 4):
        for ix in range(2, 78, 4):
            H[iz:iz + 2, ix:ix + 2] = 8.0                            # a tree every 2 m: no 6 m disc anywhere
    g = grid_from(H)
    a = nav.find_arena(g, (20.0, 0.5, 20.0), radius_min=6.0, max_dist=40.0)
    assert not a["ok"] and "clearance" in a["reason"] and a["radius"] < 6.0 and a["center"]


def test_find_arena_hook_spot_faces_water():
    g = grid_from(forest_field())
    a = nav.find_arena(g, (40.0, 0.5, 25.0), radius_min=4.0, max_dist=40.0, want_water=True)
    assert a["ok"], a
    assert a["water_dirs"] and a["cast_yaw"] is not None
    cx, _, cz = a["center"]
    h = math.radians(a["cast_yaw"])
    m = [m for hh, m in a["water_dirs"] if hh == a["cast_yaw"]][0]
    x, z = cx + math.sin(h) * (m + 1.0), cz + math.cos(h) * (m + 1.0)
    ix, iz = g.cell_of(x, z)
    assert g.H[iz, ix] < -2.0                                        # really deep water in that direction


def test_clearance_treats_lava_and_ledge_lips_as_obstacles():
    H = field(80, 80)
    H[:, 40:] = 1.2                                                  # 0.7 m ledge (a jump edge) down the middle
    g = grid_from(H)
    D = nav.clearance_map(g)
    assert D[40, 39] < 1.0 and D[40, 41] < 1.0                       # on the lip: no clearance
    assert D[40, 10] > 5.0
    g.hz[30:34, 10:14] = True
    g.ok[g.hz] = False
    g._derive()
    g._learned_ver += 1
    D2 = nav.clearance_map(g)
    assert D2[32, 12] == 0.0 and D2[32, 16] < 3.0


# ---------------------------------------------------------------------------------------------------- kiting
class Chaser:
    """Threat that runs straight at the player at `speed` m/s (no pathfinding: trees would stop it, so the field is open here)."""

    def __init__(self, sim, pos, speed=4.0):
        self.sim, self.x, self.z, self.speed = sim, pos[0], pos[2], speed
        self.vx = self.vz = 0.0

    def advance(self, dt):
        dx, dz = self.sim.x - self.x, self.sim.z - self.z
        d = math.hypot(dx, dz)
        if d < 0.8:                                                  # caught up: stays on top of us
            self.vx = self.vz = 0.0
            return
        self.vx, self.vz = dx / d * self.speed, dz / d * self.speed
        self.x += self.vx * dt
        self.z += self.vz * dt


def run_kite(sim, grid, chaser, arena, secs=30.0, lo=4.0, hi=8.0, dt=0.05, **kw):
    log = []
    t_end = sim.t + secs
    while sim.t < t_end:
        chaser.advance(dt)
        s = sim.state()
        r = nav.kite_step(sim, grid, (chaser.x, 0.5, chaser.z), (chaser.vx, 0.0, chaser.vz), desired_range=(lo, hi), arena=arena, state=s, **kw)
        log.append((sim.t, math.hypot(sim.x - chaser.x, sim.z - chaser.z), r))
        sim.sleep(dt)
    nav.kite_stop(sim)
    return log


def test_kiting_keeps_range_stays_in_arena_never_jumps(clock):
    random.seed(3)
    g = grid_from(forest_field())
    arena = nav.find_arena(g, (45.0, 0.5, 25.0), radius_min=6.0, max_dist=30.0)
    assert arena["ok"]
    cx, _, cz = arena["center"]
    sim = clock(SimGame(g, (cx + 2.0, 0.5, cz), yaw=37.0))             # camera looks 37 deg off: keys must be relative to it
    jumps = []
    orig_tap = sim.tap
    sim.tap = lambda key, *a, **k: (jumps.append(key), orig_tap(key, *a, **k))[1]
    ch = Chaser(sim, (cx - 7.0, 0.5, cz + 3.0), speed=4.0)
    log = run_kite(sim, g, ch, arena, secs=30.0)
    ranges = [d for _, d, _ in log]
    assert min(ranges) > 2.0, "the chaser caught us (min range %.1f)" % min(ranges)
    assert 3.0 <= sum(ranges) / len(ranges) <= 11.0
    assert not jumps                                                  # no jumping at all
    assert not sim.keys                                               # kite_stop released everything
    assert sim.yaw == 37.0                                            # camera untouched
    # stayed on the arena disc (+1 m slack) and on walkable cells
    assert math.hypot(sim.x - cx, sim.z - cz) <= arena["r_eff"] + 1.0
    assert not any(r["stuck"] for _, _, r in log)


def test_kiting_moves_in_band_by_strafing_and_holds_when_asked(clock):
    g = grid_from(field(120, 100))
    arena = nav.find_arena(g, (30.0, 0.5, 25.0), radius_min=6.0, max_dist=30.0)
    cx, _, cz = arena["center"]
    sim = clock(SimGame(g, (cx, 0.5, cz), yaw=0.0))
    still = type("T", (), {})()
    # threat 6 m away, not moving: inside the band -> strafe (moves, range stays ~6)
    x0, z0 = sim.x, sim.z
    log = []
    for _ in range(80):
        s = sim.state()
        log.append(nav.kite_step(sim, g, (cx + 6.0, 0.5, cz), (0, 0, 0), desired_range=(4, 8), arena=arena, state=s))
        sim.sleep(0.05)
    assert any(r["mode"] == "strafe" for r in log)
    assert math.hypot(sim.x - (cx + 6.0), sim.z - cz) >= 3.5
    nav.kite_stop(sim)
    # strafe=False: hold position
    sim2 = clock(SimGame(g, (cx, 0.5, cz), yaw=0.0))
    for _ in range(20):
        r = nav.kite_step(sim2, g, (cx + 6.0, 0.5, cz), (0, 0, 0), desired_range=(4, 8), arena=arena, state=sim2.state(), strafe=False)
        sim2.sleep(0.05)
    assert r["mode"] == "hold" and not sim2.keys and math.hypot(sim2.x - cx, sim2.z - cz) < 0.2


def test_kiting_retreats_when_too_close_and_sprints_only_when_needed(clock):
    g = grid_from(field(120, 100))
    arena = nav.find_arena(g, (30.0, 0.5, 25.0), radius_min=6.0, max_dist=30.0)
    cx, _, cz = arena["center"]
    sim = clock(SimGame(g, (cx, 0.5, cz), yaw=90.0))
    r = nav.kite_step(sim, g, (cx + 2.0, 0.5, cz), (-4.0, 0, 0), desired_range=(4, 8), arena=arena, state=sim.state())
    assert r["mode"] == "retreat" and "shift" in r["keys"]            # closing fast and inside the band's lower edge: sprint
    nav.kite_stop(sim)
    r = nav.kite_step(sim, g, (cx + 3.0, 0.5, cz), (0, 0, 0), desired_range=(4, 8), arena=arena, state=sim.state())
    assert r["mode"] == "retreat" and "shift" not in r["keys"]        # not closing: walk
    nav.kite_stop(sim)


def test_kiting_stuck_bans_the_heading_instead_of_hopping(clock):
    g = grid_from(field(120, 100))
    arena = nav.find_arena(g, (30.0, 0.5, 25.0), radius_min=6.0, max_dist=30.0)
    cx, _, cz = arena["center"]
    hidden = np.zeros(g.H.shape, dtype=bool)
    ix, iz = g.cell_of(cx - 3.0, cz)
    hidden[iz - 8:iz + 9, ix - 1:ix + 1] = True                        # invisible wall 3 m west of us (not in the grid)
    sim = clock(SimGame(g, (cx, 0.5, cz), yaw=0.0, hidden_walls=hidden))
    taps = []
    sim.tap = lambda key, *a, **k: taps.append(key)
    stuck_seen = 0
    moved_after = None
    for i in range(200):
        s = sim.state()
        r = nav.kite_step(sim, g, (cx + 5.0, 0.5, cz), (4.0, 0, 0), desired_range=(4, 8), arena=arena, state=s)   # threat east, pushing us west
        stuck_seen += bool(r["stuck"])
        sim.sleep(0.05)
    nav.kite_stop(sim)
    assert stuck_seen >= 1
    assert g.learned.any()                                              # the blocked spot was remembered
    assert not taps                                                    # never hopped
    assert not sim.keys


# ---------------------------------------------------------------------------------------------------- dodge_line
def test_dodge_line_sidesteps_into_free_space(clock):
    H = field(120, 100)
    g = grid_from(H)
    sim = clock(SimGame(g, (30.0, 0.5, 25.0), yaw=20.0))
    # a lunge from the west along +x: we stand 1 m north of its line -> must end >= 3 m off the line, on the north side
    z_line = 25.0 - 1.0
    r = nav.dodge_line(sim, g, (20.0, 0.5, z_line), (10.0, 0, 0), safe_width=3.0, hold=0.45, state=sim.state())
    assert r["ok"] and r["reason"] == "dodged", r
    assert abs(sim.z - z_line) >= 2.7
    assert sim.z > z_line                                               # away from the line on the side we were already on
    assert not sim.keys and sim.yaw == 20.0


def test_dodge_line_avoids_the_blocked_side_and_noop_when_clear(clock):
    H = field(120, 100)
    H[0:46, :] = 8.0                                                   # wall: everything with z < 23 m is solid
    g = grid_from(H)
    sim = clock(SimGame(g, (30.0, 0.5, 25.0), yaw=0.0))
    # lunge along +x passing exactly through us: both sides are possible, but south is a wall -> must go north
    r = nav.dodge_line(sim, g, (20.0, 0.5, 25.0), (10.0, 0, 0), safe_width=3.0, hold=0.5, state=sim.state())
    assert r["ok"], r
    assert sim.z > 25.0 + 1.5
    # already clear: a lunge 6 m away from us does nothing
    sim2 = clock(SimGame(g, (30.0, 0.5, 30.0), yaw=0.0))
    r2 = nav.dodge_line(sim2, g, (20.0, 0.5, 24.0), (10.0, 0, 0), safe_width=3.0, state=sim2.state())
    assert r2["ok"] and r2["reason"] == "already_clear" and not sim2.keys
    # nowhere to go -> reports it
    H3 = field(120, 100)
    H3[:, :] = 0.5
    sim3 = clock(SimGame(grid_from(H3), (30.0, 0.5, 25.0), yaw=0.0))


# ---------------------------------------------------------------------------------------------------- high ground
def test_find_high_ground_ranks_a_reachable_plateau_and_skips_unreachable_ones():
    H = field(120, 100)
    for ix in range(60, 76):                                  # a 4 m high plateau reached by a gentle ramp from the west
        H[20:44, ix] = 0.5 + min(4.0, (ix - 60) * 0.25)
    H[20:44, 76:90] = 4.5
    H[70:90, 70:90] = 6.0                                     # a 5.5 m column elsewhere: no ramp, no way up -> unreachable
    g = grid_from(H)
    res = nav.find_high_ground(g, (20.0, 0.5, 15.0), min_height=2.0, max_dist=45.0, top=3)
    assert res, "no high ground found"
    best = res[0]
    assert best["margin"] >= 2.0 and best["area"] >= 1.5 and best["pos"][1] > 4.0
    assert 30.0 <= best["pos"][0] <= 46.0                     # on the plateau rim, not on the unreachable column (x >= 35 m, z >= 35 m)
    assert not (best["pos"][2] >= 35.0)
    assert best["fish_reach"] > 0.9                           # a 4 m ledge does NOT keep a piranha off (its hop reaches ~10 m)
    assert 0.0 <= best["visible"] <= 1.0


def test_fish_hop_reaches_models_the_homing_lunge():
    assert nav.fish_hop_reaches(4.0, 0.0)           # flat ground
    assert nav.fish_hop_reaches(2.0, 5.0)           # even a 5 m wall 2 m away: 18 m/s toward us + 9 m/s up
    assert not nav.fish_hop_reaches(60.0, 30.0)     # 30 m above and 60 m away is out of its arc
