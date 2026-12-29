"""Offline tests for bot/boat.py: heading selection, closed-loop drive_to on a toy boat (with a circular island in the way),
refusals of sail_to_island, key release.  The toy boat reproduces the measured behaviour: forward = yaw - 90, D = clockwise while
going forward, ~10 m/s top speed, yaw rate ~40 deg/s at speed, no turning without speed."""
from __future__ import annotations

import math

import pytest

from bot import boat


class FakeBoatGame:
    def __init__(self, pos=(0.0, -1.4, 0.0), bow_heading=0.0, obstacles=(), shoals=(), island_active=0, max_unlocked=2, unlocked=True, top=10.0, motor=0):
        self.x, self.z = pos[0], pos[2]
        self.yaw = (bow_heading + 90.0) % 360.0          # state.boat.yaw = bow heading + 90
        self.speed = 0.0
        self.keys = set()
        self.t = 1000.0
        self.obstacles = list(obstacles)                 # (cx, cz, radius) circles = islands
        self.shoals = list(shoals)                       # (cx, cz, radius) circles of shallow water (1.3 m deep)
        self.active = island_active
        self.max_unlocked = max_unlocked
        self.unlocked = unlocked
        self.driving = True
        self.hit_obstacle = False
        self.rays = 0
        self.top, self.motor = top, motor

    # clock
    def now(self):
        return self.t

    def sleep(self, dt):
        n = max(1, int(round(dt / 0.02)))
        for _ in range(n):
            self._step(dt / n)
        self.t += dt

    def _step(self, dt):
        thr = ("W" in self.keys) - ("S" in self.keys)
        steer = ("D" in self.keys) - ("A" in self.keys)
        target = self.top * thr
        self.speed += (target - self.speed) * min(1.0, 0.5 * dt * 2.0)
        rate = steer * 40.0 * min(1.0, abs(self.speed) / 5.0) * (1.0 if self.speed >= 0 else -1.0)
        self.yaw = (self.yaw + rate * dt) % 360.0
        h = math.radians((self.yaw - 90.0) % 360.0)
        self.x += math.sin(h) * self.speed * dt
        self.z += math.cos(h) * self.speed * dt
        for cx, cz, r in self.obstacles:
            if math.hypot(self.x - cx, self.z - cz) < r:
                self.hit_obstacle = True
                self.speed = 0.0

    # protocol subset
    def _c(self):
        self.t += 0.005

    def state(self, **kw):
        self._c()
        h = math.radians((self.yaw - 90.0) % 360.0)
        return {"boat": {"pos": [self.x, -1.4, self.z], "yaw": self.yaw, "speed": abs(self.speed),
                         "velocity": [math.sin(h) * self.speed, 0, math.cos(h) * self.speed], "driving_locally": self.driving,
                         "motor_ready_for_throttle": True, "propeller_in_water": True, "unlocked": self.unlocked, "motor_index": self.motor,
                         "driver_pos": [self.x, -0.5, self.z]},
                "physics": {"water_height": -1.0},
                "island": {"active": self.active, "is_loading": False, "max_unlocked": self.max_unlocked},
                "player": {"pos": [self.x, -0.5, self.z], "dead": False, "on_boat": True, "grounded": True, "swimming": False},
                "other_players_present": False, "ui": {}}

    def key_down(self, k):
        self._c()
        self.keys.add(k.upper())

    def key_up(self, k):
        self._c()
        self.keys.discard(k.upper())

    def tap(self, k, ms=80, wait=True):
        self._c()
        return {"ok": True}

    def call(self, cmd, raise_on_error=True, **kw):
        self._c()
        assert cmd == "raycast"
        if "rays" not in kw:
            return {"ok": True, "hit": False}
        out = []
        for q in kw["rays"]:
            self.rays += 1
            fx, fz = q["from"][0], q["from"][2]
            if "to" not in q:                                     # downward depth probe
                inside = any(math.hypot(fx - cx, fz - cz) < cr for cx, cz, cr in self.obstacles)
                shoal = any(math.hypot(fx - cx, fz - cz) < cr for cx, cz, cr in self.shoals)
                out.append({"ok": True, "hit": True, "point": [fx, 1.0 if inside else (-1.3 if shoal else -4.3), fz]})
                continue
            tx, tz = q["to"][0], q["to"][2]
            r = q.get("radius", 0.0)
            dx, dz = tx - fx, tz - fz
            L = math.hypot(dx, dz)
            best = None
            n = max(2, int(L / 1.0))
            for i in range(n + 1):
                px, pz = fx + dx * i / n, fz + dz * i / n
                if any(math.hypot(px - cx, pz - cz) < cr + r for cx, cz, cr in self.obstacles):
                    best = L * i / n
                    break
            out.append({"ok": True, "hit": best is not None, "dist": best or 0.0})
        return {"ok": True, "results": out}


@pytest.fixture
def clock(monkeypatch):
    def install(sim):
        monkeypatch.setattr(boat, "_now", sim.now)
        monkeypatch.setattr(boat, "_sleep", sim.sleep)
        return sim
    return install


# ---------------------------------------------------------------------------------------------------- pure helpers
def test_choose_heading_prefers_direct_then_smallest_detour():
    length = 100.0
    clear = {a: length for a in range(-90, 91, 10)}
    assert boat.choose_heading(clear, length, 45.0, length) == (45.0, "direct")
    for a in range(-20, 21, 10):                           # an island dead ahead, +-20 deg wide
        clear[a] = 40.0
    h, st = boat.choose_heading(clear, length, 45.0, length)
    assert st == "detour" and abs(boat._adiff(h, 45.0)) in (30.0, 40.0), (h, st)
    clear = {a: 20.0 for a in range(-90, 91, 10)}          # walled in
    assert boat.choose_heading(clear, length, 0.0, length)[1] == "blocked"


def test_heading_is_yaw_minus_90():
    assert boat.heading({"yaw": 175.0}) == 85.0
    assert boat.heading({"yaw": 45.0}) == 315.0


# ---------------------------------------------------------------------------------------------------- closed loop
@pytest.mark.parametrize("start_heading", [0.0, 90.0, 200.0])
def test_drive_to_arrives_from_any_heading(clock, start_heading):
    g = clock(FakeBoatGame(bow_heading=start_heading))
    r = boat.drive_to(g, (300.0, 400.0), arrive_radius=10.0, timeout=200.0, avoid=False)
    assert r["ok"] and r["reason"] == "arrived", r
    assert math.hypot(g.x - 300.0, g.z - 400.0) < 12.0
    assert r["secs"] < 90.0
    assert not g.keys


def test_drive_to_goes_around_an_island_in_the_way(clock):
    g = clock(FakeBoatGame(bow_heading=45.0, obstacles=[(250.0, 250.0, 40.0)]))     # sits on the straight line (0,0)->(500,500)
    r = boat.drive_to(g, (500.0, 500.0), arrive_radius=12.0, timeout=300.0)
    assert r["ok"], r
    assert not g.hit_obstacle
    assert r["detours"] >= 1
    assert r["path"] > 700.0                                                          # longer than the straight line to the arrival point (~695 m)
    assert not g.keys


def test_stop_when_ends_the_leg(clock):
    g = clock(FakeBoatGame(bow_heading=90.0))
    r = boat.drive_to(g, (1000.0, 0.0), arrive_radius=10.0, stop_when=lambda s: s["boat"]["pos"][0] > 100.0, timeout=100.0)
    assert r["ok"] and r["reason"] == "stopped" and 100.0 < g.x < 160.0 and not g.keys


def test_drive_to_fails_when_not_driving_and_releases_keys(clock):
    g = clock(FakeBoatGame())
    g.driving = False
    r = boat.drive_to(g, (100.0, 100.0))
    assert not r["ok"] and r["reason"] == "not driving" and not g.keys


def test_final_approach_brakes_to_a_stop(clock):
    g = clock(FakeBoatGame(bow_heading=90.0))
    r = boat.drive_to(g, (120.0, 0.0), arrive_radius=4.0, timeout=60.0, avoid=False)
    assert r["ok"]
    assert abs(g.speed) < 2.5                                                         # braked, not coasting past at 10 m/s
    assert math.hypot(g.x - 120.0, g.z) < 12.0


# ---------------------------------------------------------------------------------------------------- refusals
def test_sail_refuses_locked_island_and_missing_keys(clock):
    g = clock(FakeBoatGame(island_active=0, max_unlocked=2))
    r = boat.sail_to_island(g, 2)
    assert not r["ok"] and "locked" in r["reason"]
    g2 = clock(FakeBoatGame(island_active=0, unlocked=False))
    r = boat.sail_to_island(g2, 1)
    assert not r["ok"] and "keys" in r["reason"]
    g3 = clock(FakeBoatGame(island_active=1))
    assert boat.sail_to_island(g3, 1)["reason"] == "ok"                               # already there
    r = boat.sail_to_island(g3, 9)
    assert not r["ok"] and "bad island" in r["reason"]


def test_depth_probes_steer_around_a_shoal_the_sphere_cast_cannot_see(clock):
    g = clock(FakeBoatGame(bow_heading=45.0, shoals=[(250.0, 250.0, 40.0)]))                # shallow patch ON the straight line
    entered = []
    orig = g._step

    def step(dt):
        orig(dt)
        if any(math.hypot(g.x - cx, g.z - cz) < cr for cx, cz, cr in g.shoals):
            entered.append((g.x, g.z))
    g._step = step
    r = boat.drive_to(g, (500.0, 500.0), arrive_radius=12.0, timeout=300.0)
    assert r["ok"], r
    assert not entered, "boat drove over the shoal"
    assert r["detours"] >= 1


def test_arrival_requires_a_slow_boat_and_brakes_before_returning(clock):
    g = clock(FakeBoatGame(bow_heading=90.0))
    r = boat.drive_to(g, (200.0, 0.0), arrive_radius=40.0, timeout=60.0, avoid=False)
    assert r["ok"] and r["reason"] == "arrived", r
    assert abs(g.speed) < 4.6                                          # not declared arrived while still doing 10 m/s through the radius
    assert math.hypot(g.x - 200.0, g.z) <= 40.0 + 1.0


def test_safe_dock_point_stays_off_the_shoal(clock):
    g = clock(FakeBoatGame(shoals=[(512.0, -118.0, 6.0)]))            # a shelf 6 m east of the target, like island 2's
    target = (506.0, -118.0)                                            # the 'dock' is right at the shelf edge
    x, z = boat.safe_dock_point(g, target, search=9.0, min_depth=2.4, margin=2.0)
    assert math.hypot(x - 512.0, z + 118.0) >= 6.0 + 2.0 - 0.5          # >= margin from the shallow circle
    assert math.hypot(x - target[0], z - target[1]) <= 9.0


@pytest.mark.parametrize("start_heading", [0.0, 100.0, 180.0, 270.0])
def test_close_target_with_small_radius_does_not_orbit(clock, start_heading):
    g = clock(FakeBoatGame(pos=(0.0, -1.4, 0.0), bow_heading=start_heading))
    r = boat.drive_to(g, (35.0, 25.0), arrive_radius=6.0, timeout=70.0, avoid=False, final_brake=False)
    assert r["ok"], r
    assert r["path"] < 250.0                                                                   # a spiral around the point would be hundreds of metres


def test_exit_route_leads_out_of_a_shoal_and_avoids_land(clock):
    # boat inside a shoal (radius 20 around the origin); land inside it at the west side; open sea beyond
    g = clock(FakeBoatGame(pos=(0.0, -1.4, 0.0), shoals=[(0.0, 0.0, 22.0)], obstacles=[(-10.0, 0.0, 4.0)]))
    route = boat.exit_route(g, (0.0, 0.0), radius=48.0, step=2.0)
    assert route, route
    assert math.hypot(route[-1][0], route[-1][1]) >= 22.0                         # ends beyond the shoal in deep water
    assert all(math.hypot(x + 10.0, z) > 4.0 for x, z in route)                   # never through the island
    # already in open water -> empty route
    g2 = clock(FakeBoatGame(pos=(0.0, -1.4, 0.0)))
    assert boat.exit_route(g2, (0.0, 0.0)) == []


@pytest.mark.parametrize("motor,top", [(0, 10.0), (1, 15.0), (2, 20.0)])
def test_drive_to_stops_in_time_with_faster_motors(clock, motor, top):
    g = clock(FakeBoatGame(bow_heading=90.0, top=top, motor=motor, obstacles=[(330.0, 0.0, 6.0)]))      # land 30 m behind the dock point
    r = boat.drive_to(g, (300.0, 0.0), arrive_radius=8.0, timeout=120.0)
    assert r["ok"] and r["reason"] == "arrived", r
    assert not g.hit_obstacle and abs(g.speed) < 4.6
    assert math.hypot(g.x - 300.0, g.z) <= 14.0


def test_safe_dock_point_never_returns_water_shallower_than_the_minimum(clock):
    g = clock(FakeBoatGame(shoals=[(0.0, 0.0, 12.0)]))                  # 0.3 m of water within 12 m of the target, 3.3 m beyond
    x, z = boat.safe_dock_point(g, (0.0, 0.0), search=9.0, min_depth=2.4)
    assert math.hypot(x, z) > 12.0                                      # widened the search instead of using the shoal
    d = boat.dock_depth(g, (x, z))
    assert d["depth"] >= boat.MIN_DOCK_DEPTH and d["ok"]
    gs = clock(FakeBoatGame(shoals=[(0.0, 0.0, 6.0)]))
    assert not boat.dock_depth(gs, (0.0, 0.0))["ok"]                    # 0.3 m of water under the hull
    gl = clock(FakeBoatGame(obstacles=[(6.0, 0.0, 3.0)]))
    assert not boat.dock_depth(gl, (3.0, 0.0), ring=2.0)["ok"]          # land on the ring
    assert boat.dock_depth(clock(FakeBoatGame()), (0.0, 0.0))["ok"]


# ---------------------------------------------------------------------------------------------------- route planner / reversing out of a pocket
def test_plan_route_goes_around_land_and_keeps_off_it(clock):
    g = clock(FakeBoatGame(pos=(0.0, -1.4, 0.0), obstacles=[(60.0, 0.0, 25.0)]))
    r = boat.plan_route(g, (0.0, 0.0), (130.0, 0.0), radius=150.0)
    assert r["ok"] and r["goal_reached"] and len(r["route"]) >= 3
    assert max(abs(z) for x, z in r["route"]) > 25.0                         # swings round the island
    for (x0, z0), (x1, z1) in zip(r["route"], r["route"][1:]):               # no leg crosses the land
        for t in [k / 20.0 for k in range(21)]:
            assert math.hypot(x0 + (x1 - x0) * t - 60.0, z0 + (z1 - z0) * t) > 25.0


def test_boat_facing_a_dock_backs_out_and_goes_around(clock):
    # the stuck pose of the main run: bow pointing at the dock (land) 5 m ahead, target beyond it
    g = clock(FakeBoatGame(pos=(5.0, -1.4, 0.0), bow_heading=285.0, obstacles=[(-20.0, 10.0, 22.0)]))
    r = boat.navigate(g, (-60.0, 50.0), arrive_radius=12.0, timeout=200.0)
    assert r["ok"], r
    assert not g.hit_obstacle
    assert math.hypot(g.x + 60.0, g.z - 50.0) <= 14.0
    assert not g.keys


def test_navigate_gives_up_with_a_fail_instead_of_looping(clock):
    g = clock(FakeBoatGame(pos=(0.0, -1.4, 0.0), bow_heading=0.0, obstacles=[(0.0, 8.0, 5.0)], shoals=[(0.0, 0.0, 6.0)]))   # boxed: shoal around us, land ahead
    g.top = 0.0                                                              # dead motor: nothing moves
    r = boat.navigate(g, (0.0, 100.0), arrive_radius=10.0, timeout=60.0)
    assert not r["ok"] and r["reason"]
    assert not g.keys


def test_drive_to_hands_over_to_the_planner_when_the_fan_is_blocked(clock):
    g = clock(FakeBoatGame(pos=(5.0, -1.4, 0.0), bow_heading=285.0, obstacles=[(-20.0, 10.0, 22.0)]))
    r = boat.drive_to(g, (-60.0, 50.0), arrive_radius=12.0, timeout=200.0)
    assert r["ok"], r                                                    # (the toy boat may touch the land once while the fan notices: it stops dead there)
    assert math.hypot(g.x + 60.0, g.z - 50.0) <= 14.0 and not g.keys
