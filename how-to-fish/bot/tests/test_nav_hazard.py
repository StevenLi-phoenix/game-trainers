"""Offline tests for the dynamic hazard layer (poison trails, lava pools): rasterising, expiry, planning around them, escaping a ring,
kiting away from a trail-laying orbiter."""
from __future__ import annotations

import math
import random

import numpy as np
import pytest

from bot import nav
from bot.nav import find_path, nav_go_to
from bot.tests.test_nav import CELL, SimGame, clock, field, grid_from, pt  # noqa: F401


def poison(x, z, life=0.0, radius=0.5, linger=4.0):
    return {"pos": [x, 0.5, z], "life": life, "radius": radius, "linger": linger}


def test_update_hazards_rasterises_and_expires(clock):
    g = grid_from(field(80, 80))
    sim = clock(SimGame(g, pt(5, 5)))
    st = {"poison_pools": [poison(20.0, 20.0, life=1.0)]}
    r = nav.update_hazards(g, st)
    assert r["n"] == 1 and r["forbidden_cells"] > 0
    ix, iz = g.cell_of(20.0, 20.0)
    assert g.haz_forbid[iz, ix] and g.haz_life[iz, ix] == pytest.approx(3.0, abs=0.01)
    assert nav.in_hazard(g, (20.0, 0.5, 20.0)) and not nav.in_hazard(g, (23.0, 0.5, 20.0))
    cx, cz = g.cell_of(20.0 + 0.9, 20.0)
    assert g.haz_forbid[cz, cx]                                    # radius 0.5 + player 0.4 -> 0.9 m forbidden
    cx2, cz2 = g.cell_of(20.0 + 1.5, 20.0)
    assert not g.haz_forbid[cz2, cx2]
    assert g.haz_cost[cz2, cx2] > 0.0                              # soft zone beyond the edge
    nav.update_hazards(g, {"poison_pools": []})                    # the pool dies: state no longer lists it
    assert not g.haz_forbid.any()
    nav.add_hazard(g, 10.0, 10.0, 1.0, ttl=2.0, kind="manual")     # manual hazards live until their ttl
    nav.update_hazards(g, {"poison_pools": []})
    assert g.haz_forbid.any()
    sim.sleep(2.5)
    nav.update_hazards(g, {"poison_pools": []})
    assert not g.haz_forbid.any()


def test_a_star_and_find_path_go_around_a_poison_blob():
    g = grid_from(field(80, 60))
    free = nav.find_path(g, pt(5, 30), pt(70, 30))
    pts = [poison(20.0 + 0.5 * i, 15.0 + 0.1 * j) for i in range(-3, 4) for j in range(-4, 5)]     # blob 3 m x 1 m on the straight line
    nav.update_hazards(g, {"poison_pools": pts})
    r = nav.find_path(g, pt(5, 30), pt(70, 30))
    assert r["ok"] and r["length"] > free["length"] + 0.3
    for a, b in zip(r["points"], r["points"][1:]):
        for t in np.linspace(0, 1, 40):
            x, z = a[0] + (b[0] - a[0]) * t, a[2] + (b[2] - a[2]) * t
            assert not nav.in_hazard(g, (x, 0.5, z)), (x, z)


def test_nav_go_to_replans_when_poison_appears_mid_walk(clock, monkeypatch):
    g = grid_from(field(100, 60))
    sim = clock(SimGame(g, pt(5, 30), yaw=90.0))
    appeared = {"done": False}
    orig_state = sim.state

    def state(**kw):
        s = orig_state(**kw)
        if sim.x > 12.0 and not appeared["done"]:
            appeared["done"] = True
            sim.poison = [poison(28.0 + 0.4 * i, 15.0 + 0.3 * j, life=0.0, linger=600.0) for i in range(-3, 4) for j in range(-5, 6)]
            s["poison_pools"] = list(sim.poison)
        return s
    sim.state = state
    inside = []
    orig_sleep = sim.sleep

    def sleep(dt):
        orig_sleep(dt)
        inside.append(any(math.hypot(sim.x - p["pos"][0], sim.z - p["pos"][2]) < 0.9 for p in sim.poison))
    monkeypatch.setattr(nav, "_sleep", sleep)
    r = nav.nav_go_to(sim, pt(90, 30), tol=1.5, timeout=60, grid=g)
    assert r["ok"], r
    assert r.get("hazard_replans", 0) >= 1
    assert not any(inside)                                         # never stood in the poison


def test_escape_from_a_ring_crosses_at_the_part_that_expires_first(clock):
    g = grid_from(field(80, 80))
    sim = clock(SimGame(g, pt(40, 40), yaw=33.0))                  # player at (20, 20)
    pts = []
    for k in range(72):                                            # ring radius 2.2 m; every point nearly fresh (long remaining life) ...
        a = math.radians(k * 5.0)
        pts.append(poison(20.0 + 2.2 * math.sin(a), 20.0 + 2.2 * math.cos(a), life=0.2))
    for k in range(58, 64):                                        # ... except one old section (remaining ~0.7 s) around 290-315 deg
        pts[k]["life"] = 3.3
    sim.poison = pts
    for i in range(160):
        e = nav.escape_hazard_step(sim, g, sim.state(), enclosed_check=True)
        sim.sleep(0.05)
        if not e["active"] and i > 2:
            break
    nav.kite_stop(sim)
    assert not nav.in_hazard(g, (sim.x, 0.5, sim.z))
    assert not sim.keys
    ang = math.degrees(math.atan2(sim.x - 20.0, sim.z - 20.0)) % 360
    assert 250 <= ang <= 350, ang                                  # left through the old part of the ring


def test_escape_is_inactive_when_clean_and_releases_keys(clock):
    g = grid_from(field(60, 60))
    sim = clock(SimGame(g, pt(30, 30), yaw=0.0))
    sim.poison = [poison(15.0, 15.0, life=0.0)]                    # right on the player (15, 15)
    e = nav.escape_hazard_step(sim, g, sim.state())
    assert e["active"] and sim.keys
    sim.sleep(1.0)
    sim.poison = []
    e2 = nav.escape_hazard_step(sim, g, sim.state())
    assert not e2["active"] and not sim.keys


def test_kite_step_avoids_the_orbit_trail_better_than_ignoring_it(clock):
    def run(aware: bool) -> float:
        random.seed(5)
        g = grid_from(field(120, 100))
        arena = nav.find_arena(g, (30.0, 0.5, 25.0), radius_min=6.0, max_dist=30.0)
        cx, _, cz = arena["center"]
        sim = clock(SimGame(g, (cx, 0.5, cz), yaw=0.0))
        t_start = sim.t
        theta = 0.0
        prev = [cx + 3.0, cz]
        exposure = ticks = 0
        pts = []                                                   # [(x, z, born)]
        while sim.t - t_start < 20.0:
            theta += 1.3 * 0.05
            fish = [sim.x + 3.0 * math.sin(theta), sim.z + 3.0 * math.cos(theta)]
            vel = [(fish[0] - prev[0]) / 0.05, (fish[1] - prev[1]) / 0.05]
            prev = list(fish)
            pts.append((fish[0], fish[1], sim.t))
            pts = [p for p in pts if sim.t - p[2] < 4.0]
            sim.poison = [poison(x, z, life=sim.t - born) for (x, z, born) in pts[::3]]
            s = sim.state()
            if not aware:
                s["poison_pools"] = []                             # the blind kiter does not see the poison at all
            nav.kite_step(sim, g, (fish[0], 0.5, fish[1]), (vel[0], 0.0, vel[1]), desired_range=(2.0, 6.0), arena=arena, state=s,
                          strafe=True, escape=aware, lays_trail=None if aware else False)
            sim.sleep(0.05)
            ticks += 1
            exposure += any(math.hypot(sim.x - x, sim.z - z) < 0.9 for (x, z, born) in pts)
        nav.kite_stop(sim)
        return exposure / ticks

    aware = run(True)
    blind = run(False)
    assert aware < 0.5 * blind + 0.02, (aware, blind)


# ---------------------------------------------------------------------------------------------------- hazards are a COST (expected damage), not a wall
def line_path(x0, z0, x1, z1):
    return {"points": [(x0, 0.5, z0), (x1, 0.5, z1)], "kinds": ["start", "walk"]}


def blob(g, x, z, r, life=100.0, kind="poison"):
    nav.add_hazard(g, x, z, r, ttl=life, kind="manual:" + kind)
    nav.update_hazards(g, {"poison_pools": []})


def test_hazard_dmg_est_follows_the_vitals_model():
    g = grid_from(field(120, 60))
    blob(g, 30.0, 15.0, 1.0)                                       # poison puddle on the line z = 15: damage radius 1.0 + 0.4 + 0.3 = 1.7 m
    est = nav.hazard_dmg_est(g, line_path(5.0, 15.0, 55.0, 15.0), speed=5.0)
    # ~3.4 m inside at 5 m/s = 0.68 s x 2.5 hp/s + the 10 s tail at 2.5 hp/s (25 hp), refreshed while inside  ->  ~26.7 hp
    assert est["dmg"] == pytest.approx(25.0 + 2.5 * 3.4 / 5.0, abs=1.0)
    assert est["by_kind"]["poison"] == pytest.approx(est["dmg"]) and est["by_kind"]["fire"] == 0.0
    assert est["exposed_secs"] == pytest.approx(3.4 / 5.0, abs=0.15)
    # a path beside it costs nothing; the same crossing twice within the tail time does NOT double the tail (status only refreshes)
    assert nav.hazard_dmg_est(g, line_path(5.0, 20.0, 55.0, 20.0))["dmg"] == 0.0
    twice = {"points": [(5.0, 0.5, 15.0), (36.0, 0.5, 15.0), (5.0, 0.5, 15.0)], "kinds": ["start", "walk", "walk"]}
    e2 = nav.hazard_dmg_est(g, twice, speed=5.0)
    assert e2["dmg"] < 2 * est["dmg"] - 10.0                       # far less than two separate 25 hp tails
    # lethal flag against the player's health
    assert nav.hazard_dmg_est(g, line_path(5.0, 15.0, 55.0, 15.0), hp=30.0)["lethal"]
    assert not nav.hazard_dmg_est(g, line_path(5.0, 15.0, 55.0, 15.0), hp=100.0)["lethal"]


def test_hazard_that_expires_before_we_arrive_costs_nothing_and_a_carried_status_is_not_counted():
    g = grid_from(field(120, 60))
    blob(g, 30.0, 15.0, 1.0, life=3.0)                              # gone after 3 s; we are 25 m away at 5 m/s = 5 s
    assert nav.hazard_dmg_est(g, line_path(5.0, 15.0, 55.0, 15.0), speed=5.0)["dmg"] == 0.0
    assert nav.hazard_dmg_est(g, line_path(26.0, 15.0, 55.0, 15.0), speed=5.0)["dmg"] > 20.0      # close enough: still there
    blob(g, 30.0, 15.0, 1.0, life=100.0)
    base = nav.hazard_dmg_est(g, line_path(5.0, 15.0, 55.0, 15.0), speed=5.0)["dmg"]
    carried = nav.hazard_dmg_est(g, line_path(5.0, 15.0, 55.0, 15.0), speed=5.0,
                                 state={"player": {"vitals": {"poison": 100, "fire": 0}}})["dmg"]
    assert carried < base                                           # the tail we already carry would run anyway: only the extra counts


def test_lava_is_priced_by_fire_damage_and_a_forced_crossing_is_refused_when_lethal():
    g = grid_from(field(80, 40))
    g.hz[:, 40:70] = True                                          # a lava band right across the whole field (no way around): x 20..23 m
    nav._combine_hazards(g, None)
    r = find_path(g, (5.0, 0.5, 10.0), (35.0, 0.5, 10.0))
    assert r["ok"] and r["snap_dist"] < 0.5, r                      # reachable: the lava is passable at a price
    est = nav.hazard_dmg_est(g, r, speed=5.0)
    assert est["by_kind"]["fire"] > 40.0 and est["dmg"] == pytest.approx(est["by_kind"]["fire"])      # >= the 4 s x 10 hp/s tail
    assert nav.hazard_dmg_est(g, r, hp=50.0)["lethal"] and not nav.hazard_dmg_est(g, r, hp=150.0)["lethal"]


def test_nav_go_to_refuses_a_lethal_hazard_crossing_without_moving(clock):
    g = grid_from(field(80, 40))
    g.hz[:, 40:70] = True
    nav._combine_hazards(g, None)
    sim = clock(SimGame(g, pt(10, 20), yaw=90.0))
    r = nav_go_to(sim, pt(70, 20), tol=1.5, timeout=30, grid=g, max_hazard_dmg=20.0)
    assert not r["ok"] and r["reason"] == "hazard_lethal" and r["hazard_dmg"] > 40.0
    assert r["dist_walked"] == 0.0 and not sim.keys


def test_planner_crosses_a_hazard_only_when_the_detour_is_longer_than_its_price():
    # a wall across the whole 60 m field with a near gap (z 14..17 m, plugged by a hazard puddle) and a far gap (z 56..59 m): the detour is ~65 m
    H = field(240, 120)
    H[:, 100:104] = 6.0
    H[28:34, 100:104] = 0.5
    H[112:118, 100:104] = 0.5
    g = grid_from(H)
    blob(g, 51.0, 15.5, 1.0, life=1000.0)                           # poison: ~27 hp x 8 m/hp = 216 m of price -> take the 65 m detour
    r = find_path(g, (40.0, 0.5, 15.5), (65.0, 0.5, 15.5))
    assert r["ok"] and max(p[2] for p in r["points"]) > 50.0 and nav.hazard_dmg_est(g, r)["dmg"] == pytest.approx(0.0)
    nav.clear_hazards(g)
    nav.add_hazard(g, 51.0, 15.5, 1.0, ttl=1000.0, kind="manual:mild", rate=0.5, tail_s=2.0)       # 1 hp tail + 0.5 hp/s: a ~10 m price -> straight through
    nav.update_hazards(g, {"poison_pools": []})
    r2 = find_path(g, (40.0, 0.5, 15.5), (65.0, 0.5, 15.5))
    assert r2["ok"] and max(p[2] for p in r2["points"]) < 20.0
    est = nav.hazard_dmg_est(g, r2)
    assert 0.5 < est["dmg"] < 3.0 and est["by_kind"]["other"] == pytest.approx(est["dmg"])


def test_kite_step_prefers_the_cheapest_heading_when_boxed_in_by_hazards(clock):
    g = grid_from(field(80, 80))
    sim = clock(SimGame(g, pt(40, 40), yaw=0.0))                    # player at (20, 20)
    ring = [poison(20.0 + 2.5 * math.sin(math.radians(a)), 20.0 + 2.5 * math.cos(math.radians(a)), life=0.0, linger=200.0) for a in range(0, 360, 6)]
    sim.poison = ring
    # the player stands inside a closed poison ring: kiting must still move (cheapest way) instead of refusing every heading
    k = nav.kite_step(sim, g, (30.0, 0.5, 20.0), (0.0, 0.0, 0.0), desired_range=(4.0, 8.0), state=sim.state(), escape=False)
    assert k["ok"] and k["mode"] != "boxed"
    nav.kite_stop(sim)
