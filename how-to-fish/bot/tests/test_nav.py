"""Offline tests for bot/nav.py: planning on synthetic heightfields (wall, ramp, cliff, gap, unreachable goal), grid building
from a fake raycast server, and closed-loop following on a small kinematic simulator (virtual clock, no game)."""
from __future__ import annotations

import math

import numpy as np
import pytest

from bot import nav
from bot.nav import NavGrid, NavParams, find_path, walk_path, nav_go_to

CELL = 0.5
WATER = -1.0


def field(nx=60, nz=60, h=0.5):
    return np.full((nz, nx), h, dtype=np.float32)


def grid_from(H, **kw):
    return NavGrid.from_heightfield(H, cell=CELL, water_y=WATER, **kw)


def xz(ix, iz):
    return (ix * CELL, iz * CELL)


def pt(ix, iz, y=0.5):
    return (ix * CELL, y, iz * CELL)


def straight_len(a, b):
    return math.hypot(a[0] - b[0], a[2] - b[2])


# ---------------------------------------------------------------------------------------------------- planning
def test_open_field_is_one_straight_segment():
    g = grid_from(field())
    r = find_path(g, pt(5, 5), pt(50, 40))
    assert r["ok"], r
    assert len(r["points"]) == 2                          # string pulling collapsed the zig-zag
    assert r["kinds"] == ["start", "walk"]
    assert r["length"] == pytest.approx(straight_len(r["points"][0], r["points"][1]), rel=1e-6)


def test_wall_with_gap_goes_through_the_gap():
    H = field()
    H[:, 29:32] = 6.0                                     # tall wall (6 m) across the field...
    H[40:46, 29:32] = 0.5                                 # ...with a gap at z = 20..23 m
    g = grid_from(H)
    r = find_path(g, pt(5, 10), pt(55, 10))
    assert r["ok"], r
    assert any(40 * CELL <= p[2] <= 46 * CELL for p in r["points"][1:-1])       # passes the gap
    assert all(k in ("start", "walk") for k in r["kinds"])
    assert r["length"] > straight_len(pt(5, 10), pt(55, 10)) + 10                # a real detour
    # no waypoint inside the wall
    for p in r["points"]:
        h = g.height_at(p[0], p[2])
        assert h is not None and h < 1.0


def test_unreachable_goal_snaps_to_nearest_reachable_cell():
    H = field()
    H[:, 29:32] = 6.0                                     # closed wall, no gap
    g = grid_from(H)
    r = find_path(g, pt(5, 10), pt(50, 10))
    assert r["ok"], r
    assert r["snap_dist"] > 10.0                          # nearest reachable cell is on OUR side of the wall
    assert r["points"][-1][0] < 29 * CELL
    assert not find_path(g, pt(5, 10), pt(50, 10), max_snap=5.0)["ok"]


def test_goal_inside_obstacle_snaps_to_next_walkable_cell():
    H = field()
    H[20:26, 30:36] = 5.0                                 # a 3x3 m block (NPC counter / shop shelf)
    g = grid_from(H)
    goal = pt(33, 23, 5.0)                                # centre of the block
    r = find_path(g, pt(5, 5), goal)
    assert r["ok"], r
    assert 0.5 < r["snap_dist"] < 3.5
    assert r["points"][-1][1] < 1.0                       # ended on the ground next to the block, not on its top


def test_ramp_is_walkable_but_steep_slope_is_not():
    H = field()
    for ix in range(20, 40):                              # 30 deg ramp up (rise 0.29 m per 0.5 m cell)
        H[:, ix] = 0.5 + (ix - 20) * 0.29
    H[:, 40:] = 0.5 + 20 * 0.29
    g = grid_from(H)
    r = find_path(g, pt(5, 10), pt(50, 10, H[10, 50]))
    assert r["ok"] and r["jumps"] == 0, r
    assert r["snap_dist"] < 0.5

    H2 = field()
    for ix in range(20, 40):                              # 60 deg ramp: rise 0.87 m per cell, not walkable
        H2[:, ix] = 0.5 + (ix - 20) * 0.87
    H2[:, 40:] = 0.5 + 20 * 0.87
    g2 = grid_from(H2)
    assert not g2.ok[10, 30]
    r2 = find_path(g2, pt(5, 10), pt(50, 10))
    assert r2["ok"] and r2["snap_dist"] > 10.0            # plateau behind the steep face is unreachable


def test_cliff_jump_up_drop_down_and_too_high():
    H = field()
    H[:, 30:] = 1.3                                       # 0.8 m ledge: jumpable (<= 1.1 m)
    g = grid_from(H)
    up = find_path(g, pt(5, 10), pt(50, 10, 1.3))
    assert up["ok"] and up["jumps"] == 1 and up["snap_dist"] < 0.5, up
    k = up["kinds"].index("jump")
    assert up["points"][k][1] == pytest.approx(1.3, abs=0.05) and up["points"][k - 1][1] == pytest.approx(0.5, abs=0.05)
    down = find_path(g, pt(50, 10, 1.3), pt(5, 10))
    assert down["ok"] and "drop" in down["kinds"] and down["snap_dist"] < 0.5

    H = field()
    H[:, 30:] = 2.9                                       # 2.4 m cliff: can step off (drop <= 2.5) but not climb
    g = grid_from(H)
    assert find_path(g, pt(50, 10, 2.9), pt(5, 10))["snap_dist"] < 0.5
    up = find_path(g, pt(5, 10), pt(50, 10, 2.9))
    assert up["ok"] and up["snap_dist"] > 10.0            # top is unreachable from below

    H = field()
    H[:, 30:] = 4.5                                       # 4 m cliff: neither direction
    g = grid_from(H)
    assert find_path(g, pt(50, 10, 4.5), pt(5, 10))["snap_dist"] > 10.0


def test_gap_deep_water_blocks_and_bridge_crosses():
    H = field()
    H[:, 28:34] = -6.0                                    # 3 m wide river of deep water across the whole field
    g = grid_from(H)
    r = find_path(g, pt(5, 10), pt(50, 10))
    assert r["ok"] and r["snap_dist"] > 10.0              # other bank unreachable (no swimming)
    H[18:22, 28:34] = 0.5                                 # bridge
    g = grid_from(H)
    r = find_path(g, pt(5, 10), pt(50, 10))
    assert r["ok"] and r["snap_dist"] < 0.5, r
    assert any(18 * CELL - 0.1 <= p[2] <= 22 * CELL + 0.1 for p in r["points"][1:-1]) or all(
        18 * CELL - 0.1 <= p[2] <= 22 * CELL + 0.1 for p in r["points"] if 28 * CELL <= p[0] <= 34 * CELL)


def test_shallow_water_is_wadeable_but_costs_more():
    H = field()
    for i, ix in enumerate(range(17, 25)):                # smooth shores down to a 0.2 m deep ford and back up
        H[:, ix] = 0.5 - (i + 1) * 0.2125
        H[:, 59 - ix] = 0.5 - (i + 1) * 0.2125
    H[:, 25:35] = -1.2
    H[2:4, :] = 0.5                                       # dry strip along the top
    g = grid_from(H)
    assert g.wade[10, 30] and g.ok[10, 30]
    r = find_path(g, pt(5, 10), pt(50, 10))
    assert r["ok"] and r["snap_dist"] < 0.5               # wading is allowed...
    r2 = find_path(g, pt(5, 3), pt(50, 3))                # ...and the dry strip is preferred when it is on the way
    assert r2["ok"] and r2["length"] < 46


def test_learned_blocks_force_a_detour():
    g = grid_from(field())
    r0 = find_path(g, pt(5, 20), pt(50, 20))
    g.add_blocked_disc(13.0, 10.0, r=2.0)
    r1 = find_path(g, pt(5, 20), pt(50, 20))
    assert r1["ok"] and r1["length"] > r0["length"] + 0.5
    g.clear_learned()
    assert find_path(g, pt(5, 20), pt(50, 20))["length"] == pytest.approx(r0["length"])


def test_grid_cache_roundtrip(tmp_path):
    H = field()
    H[:, 29:32] = 6.0
    g = grid_from(H, island=7)
    p = str(tmp_path / "island7_0.5.npz")
    g.save(p)
    g2 = NavGrid.load(p, expect_key=nav.params_key(g.params))
    assert g2 is not None and np.array_equal(g.E, g2.E) and np.array_equal(g.ok, g2.ok) and g2.island == 7
    assert NavGrid.load(p, expect_key="nav-0|stale") is None


# ---------------------------------------------------------------------------------------------------- build_grid on a fake raycast server
class FakeWorld:
    """Analytic scene: ground height function + AABB boxes (x0, x1, z0, z1, y0, y1).  Raycast / SphereCast like the mod."""

    def __init__(self, ground, boxes=()):
        self.ground, self.boxes = ground, list(boxes)

    def top(self, x, z):
        y = self.ground(x, z)
        for b in self.boxes:
            x0, x1, z0, z1, y0, y1 = b[:6]
            if len(b) > 6 and b[6]:                           # ceiling-only mesh: invisible to rays from above (one-sided)
                continue
            if x0 <= x <= x1 and z0 <= z <= z1 and y0 <= y1:
                y = max(y, y1)
        return y

    def normal(self, x, z):
        e = 0.05
        gx = (self.top(x + e, z) - self.top(x - e, z)) / (2 * e)
        gz = (self.top(x, z + e) - self.top(x, z - e)) / (2 * e)
        n = np.array([-gx, 1.0, -gz])
        n /= np.linalg.norm(n)
        return [float(v) for v in n]

    def sphere_hits(self, c, r):
        x, y, z = c
        if y - r < self.ground(x, z) - 1e-6 and y > self.ground(x, z):      # touching the ground from above
            return True
        for b in self.boxes:
            x0, x1, z0, z1, y0, y1 = b[:6]
            if x0 - r <= x <= x1 + r and z0 - r <= z <= z1 + r and y0 - r <= y <= y1 + r:
                return True
        return False

    def ray(self, q):
        f = np.array(q["from"], dtype=float)
        if "to" in q:
            d = np.array(q["to"], dtype=float) - f
            mx = float(np.linalg.norm(d))
            d = d / mx
        else:
            d = np.array(q["dir"], dtype=float)
            mx = float(q.get("max", 1000.0))
        r = float(q.get("radius", 0.0))
        if r == 0.0 and d[1] < -0.99:
            x, z = f[0], f[2]
            y = self.top(x, z)
            if f[1] >= y and f[1] - y <= mx:
                return {"ok": True, "hit": True, "point": [x, y, z], "normal": self.normal(x, z), "dist": f[1] - y}
            return {"ok": True, "hit": False}
        n = max(2, int(mx / 0.05))
        started_inside = self.sphere_hits(f, r)
        for i in range(1, n + 1):
            c = f + d * (mx * i / n)
            if self.sphere_hits(c, r) and not (started_inside and i < 3):
                return {"ok": True, "hit": True, "point": list(c), "normal": [0, 1, 0], "dist": mx * i / n}
        return {"ok": True, "hit": False}


class FakeRayGC:
    def __init__(self, world, centre=(0.0, 0.0), water=WATER):
        self.world, self.centre, self.water = world, centre, water
        self.n_rays = 0

    def state(self, **kw):
        return {"island": {"active": 1, "cur": 1, "cur_island_pos": [self.centre[0], 0, self.centre[1]], "is_loading": False},
                "physics": {"water_height": self.water}}

    def call(self, cmd, raise_on_error=True, **kw):
        assert cmd == "raycast"
        rays = kw["rays"]
        assert len(rays) <= 256
        self.n_rays += len(rays)
        return {"ok": True, "results": [self.world.ray(q) for q in rays]}


def island_world():
    """Island: dry plateau 0.5 m high in a 30x30 m square at the origin, sea (-6) around it; a wall (1.5 m x 12 m, tall) at x = 3,
    a 0.6 m step (walk), a 0.9 m ledge (jump) at x = -4, a low beam at head height at z = 8 (ceiling blocks)."""
    def ground(x, z):
        if abs(x) > 15 or abs(z) > 15:
            return -6.0
        return 0.5 + (0.6 if x < -4.1 else 0.0) + (0.9 if (x < -9.1) else 0.0)
    boxes = [(2.5, 3.5, -10.0, 4.0, 0.0, 6.0),             # wall with an opening at z in [4, 15]
             (-3.0, 1.0, 7.5, 8.5, 2.0, 2.5, True)]        # one-sided ceiling slab 1.5 m above the plateau (y=0.5): too low to walk under
    return FakeWorld(ground, boxes)


def test_build_grid_from_raycasts_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setattr(nav, "DATA_DIR", str(tmp_path))
    gc = FakeRayGC(island_world())
    g = nav.build_grid(gc, island=2, cell=0.5, scan_radius=40.0, margin=4.0, save=True)
    assert (tmp_path / "island2_0.5.npz").exists()
    assert g.island == 2
    cx, cz = g.cell_of(0.0, 0.0)
    assert g.ok[cz, cx] and g.dry[cz, cx]
    reach = nav.reachable_mask(g, g.cell_of(-1.0, 0.0))
    assert not reach[g.cell_of(3.0, 0.0)[1], g.cell_of(3.0, 0.0)[0]]      # top of the wall: isolated plateau, not reachable
    assert reach[g.cell_of(0.0, 0.0)[1], g.cell_of(0.0, 0.0)[0]]
    assert not g.ok[g.cell_of(0.0, 8.0)[1], g.cell_of(0.0, 8.0)[0]]        # under the beam: no headroom
    # wall blocks the straight way, the opening at z > 4 lets us through
    r = find_path(g, (-1.0, 0.5, 0.0), (6.0, 0.5, 0.0))
    assert r["ok"] and r["snap_dist"] < 0.6, r
    assert max(p[2] for p in r["points"]) > 4.0
    # step of 0.6 m at x=-4 is a jump edge; 0.9 m at x=-9 too
    r = find_path(g, (0.0, 0.5, -12.0), (-12.0, 2.0, -12.0))
    assert r["ok"] and r["jumps"] >= 1 and r["snap_dist"] < 0.6, r
    # the cached file loads and verifies against the same fake world
    gc.n_rays = 0
    g2 = nav.get_grid(gc, island=2, cell=0.5)
    assert g2.ok.sum() == g.ok.sum() and gc.n_rays < 100               # fingerprint check only, no rebuild


# ---------------------------------------------------------------------------------------------------- following on a kinematic sim
class SimGame:
    """Kinematic stand-in for GameClient: WASD relative to the camera yaw, Space jump (v=9, g=29.8), a ground-height grid, hidden
    extra walls.  Virtual clock; nav._now/_sleep are patched to it.  Each protocol call costs 4 ms."""

    def __init__(self, truth: NavGrid, pos, yaw=0.0, hidden_walls=None, call_cost=0.004):
        self.G = truth
        self.hidden = hidden_walls if hidden_walls is not None else np.zeros(truth.H.shape, dtype=bool)
        self.t = 1000.0
        self.x, self.z = pos[0], pos[2]
        self.feet = float(truth.height_at(pos[0], pos[2]))
        self.vy = 0.0
        self.yaw = yaw
        self.keys = set()
        self.grounded = True
        self.speed = 0.0
        self.cost = call_cost
        self.teleports = []
        self.poison = []                                        # state.poison_pools entries (test hook)
        self.swim = False
        self.walked = 0.0
        self.max_keys_down = 0
        self.lava_secs = 0.0                                    # time spent GROUNDED on a hazard cell of the truth grid (test hook)

    # --- clock
    def now(self):
        return self.t

    def sleep(self, dt):
        self.advance(dt)

    def advance(self, dt):
        n = max(1, int(round(dt / 0.01)))
        for _ in range(n):
            self._step(dt / n)
        self.t += dt

    def _blocked_cell(self, x, z, feet):
        ix, iz = self.G.cell_of(x, z)
        if not self.G.inside(ix, iz) or math.isnan(float(self.G.H[iz, ix])) or self.hidden[iz, ix]:
            return True
        return float(self.G.H[iz, ix]) - feet > 0.25                       # taller than a step and not airborne above it

    def _step(self, dt):
        fwd = ("W" in self.keys) - ("S" in self.keys)
        strafe = ("D" in self.keys) - ("A" in self.keys)
        v = 7.5 if "SHIFT" in self.keys else 5.0
        r = math.radians(self.yaw)
        fx, fz = math.sin(r), math.cos(r)
        rx, rz = fz, -fx
        dx, dz = fwd * fx + strafe * rx, fwd * fz + strafe * rz
        n = math.hypot(dx, dz)
        vx = vz = 0.0
        if n > 0:
            vx, vz = dx / n * v, dz / n * v
        nx_, nz_ = self.x + vx * dt, self.z + vz * dt
        if not self._blocked_cell(nx_, nz_, self.feet):
            self.walked += math.hypot(nx_ - self.x, nz_ - self.z)
            self.x, self.z = nx_, nz_
        elif not self._blocked_cell(nx_, self.z, self.feet):
            self.x = nx_
        elif not self._blocked_cell(self.x, nz_, self.feet):
            self.z = nz_
        else:
            vx = vz = 0.0
        self.speed = math.hypot(vx, vz)
        ground = self.G.height_at(self.x, self.z)
        ground = self.feet if ground is None or math.isnan(ground) else ground
        if ground < self.G.water_y - 0.87:                          # deep water: the player floats at the surface (swimming)
            self.feet, self.vy, self.grounded, self.swim = self.G.water_y - 0.87, 0.0, False, True
            return
        self.swim = False
        if self.grounded:
            ixh, izh = self.G.cell_of(self.x, self.z)
            if self.G.inside(ixh, izh) and self.G.hz[izh, ixh]:
                self.lava_secs += dt
        self.vy -= 29.8 * dt
        self.feet += self.vy * dt
        if self.feet <= ground:
            self.feet, self.vy, self.grounded = ground, 0.0, True
        else:
            self.grounded = False

    # --- GameClient surface used by nav
    def _c(self):
        self.t += self.cost

    def state(self, **kw):
        self._c()
        return {"player": {"pos": [self.x, self.feet + 0.87, self.z], "feet_pos": [self.x, self.feet, self.z], "grounded": self.grounded,
                           "swimming": self.swim, "head_underwater": False, "dead": False, "velocity": [self.speed * math.sin(math.radians(self.yaw)), 0,
                                                                          self.speed * math.cos(math.radians(self.yaw))],
                           "camera": {"yaw": self.yaw, "pitch": 0.0}},
                "island": {"active": 1, "is_loading": False}, "boat": None, "other_players_present": False,
                "poison_pools": list(self.poison)}

    def key_down(self, k):
        self._c()
        self.keys.add(k.upper())
        self.max_keys_down = max(self.max_keys_down, len(self.keys))

    def key_up(self, k):
        self._c()
        self.keys.discard(k.upper())

    def tap(self, key, ms=80, wait=True):
        self._c()
        if key.lower() == "space" and self.grounded:
            self.vy, self.grounded = 9.0, False
        elif key.upper() in ("W", "A", "S", "D"):
            self.keys.add(key.upper())
            self.advance(max(ms, 20) / 1000.0)
            self.keys.discard(key.upper())
        return {"ok": True}

    def look_at(self, yaw=None, pitch=None, target=None, tolerance=0.1, timeout=4.0, wait=True, **kw):
        self._c()
        if yaw is not None:
            self.yaw = yaw % 360.0
        return {"ok": True, "status": "started"}

    def call(self, cmd, raise_on_error=True, **kw):
        self._c()
        return {"ok": True}

    def teleport(self, pos, yaw=None):
        self._c()
        self.teleports.append(tuple(pos))
        self.x, self.z, self.feet, self.vy = pos[0], pos[2], float(self.G.height_at(pos[0], pos[2])), 0.0
        return {"ok": True}


@pytest.fixture
def clock(monkeypatch):
    def install(sim):
        monkeypatch.setattr(nav, "_now", sim.now)
        monkeypatch.setattr(nav, "_sleep", sim.sleep)
        return sim
    return install


def wall_world():
    H = field(80, 60)
    H[:, 38:41] = 6.0
    H[40:46, 38:41] = 0.5                                  # gap
    return H


def test_follow_through_gap_arrives_without_teleport(clock):
    g = grid_from(wall_world())
    sim = clock(SimGame(g, pt(5, 10), yaw=180.0))
    r = nav_go_to(sim, pt(70, 10), tol=1.5, timeout=60, grid=g)
    assert r["ok"], r
    assert r["teleports"] == 0 and r["replans"] == 0
    assert math.hypot(sim.x - 35.0, sim.z - 5.0) < 1.6
    assert not sim.keys                                    # everything released
    assert r["dist_walked"] < 1.5 * straight_len(pt(5, 10), pt(70, 10)) + 10


def test_follow_jumps_a_ledge(clock):
    H = field(80, 40)
    H[:, 30:] = 1.3
    g = grid_from(H)
    sim = clock(SimGame(g, pt(5, 10), yaw=0.0))
    r = nav_go_to(sim, pt(60, 10, 1.3), tol=1.5, timeout=40, grid=g)
    assert r["ok"] and r["teleports"] == 0, r
    assert r["jumps"] >= 1
    assert sim.feet == pytest.approx(1.3, abs=0.05)


def test_hidden_wall_triggers_unstick_then_replan_not_teleport(clock):
    g = grid_from(field(80, 40))
    hidden = np.zeros(g.H.shape, dtype=bool)
    hidden[6:14, 38:41] = True                             # invisible barrier the planner does not know (z 3 .. 7 m)
    sim = clock(SimGame(g, pt(5, 10), yaw=90.0, hidden_walls=hidden))
    r = nav_go_to(sim, pt(60, 10), tol=1.5, timeout=60, grid=g)
    assert r["ok"], r
    assert r["teleports"] == 0
    assert r["replans"] >= 1 or r["unsticks"] >= 1         # the obstacle was noticed (stuck detection), and walked around
    assert not sim.teleports and not sim.keys


def test_sealed_hidden_wall_ends_in_counted_teleport(clock):
    g = grid_from(field(80, 40))
    hidden = np.zeros(g.H.shape, dtype=bool)
    hidden[:, 38:41] = True                                # invisible wall across the whole island
    sim = clock(SimGame(g, pt(5, 10), yaw=90.0, hidden_walls=hidden))
    r = nav_go_to(sim, pt(60, 10), tol=1.5, timeout=120, grid=g, max_replans=2)
    assert r["replans"] == 2
    assert r["teleports"] >= 1 and len(sim.teleports) == r["teleports"]
    assert not sim.keys


def test_no_teleport_when_disabled_and_stuck(clock):
    g = grid_from(field(80, 40))
    hidden = np.zeros(g.H.shape, dtype=bool)
    hidden[:, 38:41] = True
    sim = clock(SimGame(g, pt(5, 10), yaw=90.0, hidden_walls=hidden))
    r = nav_go_to(sim, pt(60, 10), tol=1.5, timeout=120, grid=g, teleport_fallback=False)
    assert not r["ok"] and r["teleports"] == 0 and not sim.teleports


def test_goal_in_collider_ends_snapped(clock):
    H = field(80, 40)
    H[6:20, 40:54] = 5.0                                   # 7 x 7 m block
    g = grid_from(H)
    sim = clock(SimGame(g, pt(5, 10), yaw=90.0))
    r = nav_go_to(sim, pt(47, 13, 5.0), tol=1.5, timeout=40, grid=g)
    assert r["ok"] and r["reason"] == "ok_snapped", r
    assert r["snapped"] and 0.5 < r["snap_dist"] < 4.0
    assert r["goal_dist"] < 4.5


def test_keys_released_when_the_game_raises(clock):
    g = grid_from(field(80, 40))
    sim = clock(SimGame(g, pt(5, 10), yaw=90.0))
    plan = find_path(g, pt(5, 10), pt(60, 10))
    calls = {"n": 0}
    orig = sim.state

    def boom(**kw):
        calls["n"] += 1
        if calls["n"] > 6:
            raise RuntimeError("connection lost")
        return orig(**kw)
    sim.state = boom
    with pytest.raises(RuntimeError):
        walk_path(sim, plan, grid=g, timeout=30)
    assert not sim.keys


def test_already_there_and_dead_player(clock):
    g = grid_from(field(40, 40))
    sim = clock(SimGame(g, pt(5, 10)))
    assert nav_go_to(sim, pt(6, 10), tol=1.5, grid=g)["reason"] == "already there"
    st = sim.state

    def dead(**kw):
        s = st(**kw)
        s["player"]["dead"] = True
        return s
    sim.state = dead
    r = nav_go_to(sim, pt(30, 10), tol=1.5, grid=g)
    assert not r["ok"] and "dead" in r["reason"]


# ---------------------------------------------------------------------------------------------------- walk_to_dynamic
def test_dynamic_chase_moving_target_few_replans(clock):
    H = field(120, 60)
    H[20:40, 50:54] = 6.0                                   # a wall segment in the way of the first leg
    g = grid_from(H)
    sim = clock(SimGame(g, pt(5, 10), yaw=90.0))
    t_start = sim.t

    def target(s):
        t = sim.t - t_start
        return (10.0 + 2.0 * min(t, 12.0), 0.5, 5.0 + 6.0 * math.sin(t * 0.25))      # 2 m/s drift + 6 m wobble

    r = nav.walk_to_dynamic(sim, target, tol=1.5, timeout=40, grid=g)
    assert r["ok"] and r["reason"] == "arrived", r
    assert r["plans"] <= 12                                  # not one plan per tick (~25 ticks / s)
    assert r["goal_dist"] <= 1.6
    assert not sim.keys and not sim.teleports


def test_dynamic_target_lost_and_stop_fn(clock):
    g = grid_from(field(80, 40))
    sim = clock(SimGame(g, pt(5, 10), yaw=90.0))
    t0 = sim.t
    r = nav.walk_to_dynamic(sim, lambda s: (35.0, 0.5, 5.0) if sim.t - t0 < 2.0 else None, tol=1.0, timeout=30, grid=g)
    assert not r["ok"] and r["reason"] == "target_lost" and not sim.keys
    sim2 = clock(SimGame(g, pt(5, 10), yaw=90.0))
    r = nav.walk_to_dynamic(sim2, lambda s: (35.0, 0.5, 5.0), tol=1.0, timeout=30, grid=g, stop_fn=lambda s: s["player"]["pos"][0] > 10.0)
    assert not r["ok"] and r["reason"] == "stopped"


def test_dynamic_unreachable_target_ends_snapped(clock):
    H = field(80, 40)
    H[:, 38:42] = 6.0                                        # sealed wall
    g = grid_from(H)
    sim = clock(SimGame(g, pt(5, 10), yaw=90.0))
    r = nav.walk_to_dynamic(sim, (30.0, 0.5, 5.0), tol=1.5, timeout=40, grid=g, max_snap=20.0)
    assert r["ok"] and r["reason"] == "arrived_snapped", r
    assert sim.x < 19.0 and not sim.teleports


# ---------------------------------------------------------------------------------------------------- precise / face / strictness
def test_precise_ends_within_0p4_of_an_off_grid_point(clock):
    g = grid_from(field(80, 40))
    sim = clock(SimGame(g, pt(5, 10), yaw=90.0))
    goal = (30.13, 0.5, 11.27)                              # not on a cell centre
    r = nav_go_to(sim, goal, tol=1.5, timeout=40, grid=g, precise=True, face=(40.0, 0.5, 11.27))
    assert r["ok"] and r["reason"] == "ok", r
    assert r["goal_dist"] <= 0.4 + 1e-6
    assert r["bearing_from_goal"] is None or 0 <= r["bearing_from_goal"] < 360
    assert abs(((sim.yaw - 90.0 + 180) % 360) - 180) < 3.0      # faces +x (the face point)
    assert not sim.keys


def test_precise_fails_without_moving_when_goal_is_not_standable(clock):
    H = field(80, 40)
    H[6:20, 40:54] = 5.0                                    # 7 x 7 m solid block
    g = grid_from(H)
    sim = clock(SimGame(g, pt(5, 10), yaw=90.0))
    x0, z0 = sim.x, sim.z
    goal = pt(47, 13, 5.0)
    r = nav_go_to(sim, goal, tol=1.5, timeout=40, grid=g, precise=True)
    assert not r["ok"] and r["reason"] == "goal_not_walkable" and r["snap_dist"] > 0.5 and r["nearest"], r
    assert (sim.x, sim.z) == (x0, z0)                       # did not walk anywhere
    r2 = nav_go_to(sim, goal, tol=1.5, timeout=40, grid=g)  # the normal call snaps and says so
    assert r2["ok"] and r2["reason"] == "ok_snapped" and r2["snapped"] and r2["snap_dist"] > 0.5


def test_ok_means_within_tol(clock):
    g = grid_from(field(80, 40))
    for goal in ((30.0, 0.5, 9.9), (31.7, 0.5, 4.2), (12.2, 0.5, 18.1)):
        sim = clock(SimGame(g, pt(5, 10), yaw=90.0))
        r = nav_go_to(sim, goal, tol=1.0, timeout=40, grid=g)
        assert r["ok"] and r["goal_dist"] <= 1.0 + 1e-6, (goal, r)


def test_every_call_logs_one_info_line(clock, caplog):
    import logging
    g = grid_from(field(80, 40))
    sim = clock(SimGame(g, pt(5, 10), yaw=90.0))
    with caplog.at_level(logging.INFO, logger="bot.nav"):
        nav_go_to(sim, pt(40, 10), tol=1.5, timeout=30, grid=g)
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("nav_go_to goal=")]
    assert len(lines) == 1 and "goal_dist=" in lines[0] and "teleports=0" in lines[0] and "snapped=False" in lines[0], lines


def test_start_snaps_to_the_goals_component_not_a_nearby_pocket():
    H = field()
    H[:, 20:23] = -6.0                                        # a river splits the field; a lone 3x3 cell islet sits on the near bank
    H[8:11, 18:21] = 0.5 + 0.0
    H[9:12, 14:17] = 0.5
    H[5:15, 12:18] = -6.0                                     # carve a moat around a pocket so it is disconnected from the main field
    H[8:11, 13:16] = 0.5                                      # the pocket (3x3) inside the moat
    g = grid_from(H)
    labels, sizes = g.components()
    assert len(sizes) >= 2
    start = (13.5 * CELL, 0.5, 9.5 * CELL)                    # standing in the pocket's neighbourhood: nearest cell is the pocket
    goal = pt(5, 30)
    r = find_path(g, start, goal)
    # the nearest cell to `start` is in the pocket, but the goal lives in the main field: the start snaps to the main field
    assert r["ok"] and r["snap_dist"] < 0.5, r
    assert labels[g.cell_of(*xz(*(0, 0)))[1], g.cell_of(*xz(0, 0))[0]] == labels[g.cell_of(pt(5, 30)[0], pt(5, 30)[2])[1], g.cell_of(pt(5, 30)[0], pt(5, 30)[2])[0]]


# ---------------------------------------------------------------------------------------------------- lava (volcano island)
class LavaGC(FakeRayGC):
    """FakeRayGC + `find` for ExtraLava (solid lava slab on the ground) / MainLava (trigger box) and path / trigger info on rays."""

    SOLID = (6.0, 9.0, -4.0, 4.0)            # x0 x1 z0 z1 of the solid lava slab (flush with the ground)
    TRIG = (-4.0, 0.0, -4.0, 4.0)            # footprint of the MainLava trigger volume (y -2 .. 20)

    def call(self, cmd, raise_on_error=True, **kw):
        if cmd == "find":
            if kw["component"] == "ExtraLava":
                return {"ok": True, "results": [{"path": "Level/LavaSlab", "name": "LavaSlab"}]}
            if kw["component"] == "MainLava":
                x0, x1, z0, z1 = self.TRIG
                return {"ok": True, "results": [{"path": "Level/MainLavaCollider", "layer": "Ignore Raycast", "colliders": [
                    {"is_trigger": True, "layer": "Ignore Raycast", "bounds_center": [(x0 + x1) / 2, 9.0, (z0 + z1) / 2],
                     "bounds_size": [x1 - x0, 22.0, z1 - z0]}]}]}
        assert cmd == "raycast"
        out = []
        for q in kw["rays"]:
            x, z = q["from"][0], q["from"][2]
            if q.get("triggers"):
                x0, x1, z0, z1 = self.TRIG
                inside = x0 <= x <= x1 and z0 <= z <= z1
                out.append({"ok": True, "hit": inside, "is_trigger": True, "path": "Level/MainLavaCollider", "point": [x, 20.0, z]} if inside
                           else {"ok": True, "hit": False})
                continue
            r = self.world.ray(q)
            sx0, sx1, sz0, sz1 = self.SOLID
            if r.get("hit") and "dir" in q and sx0 <= x <= sx1 and sz0 <= z <= sz1:
                r["path"] = "Level/LavaSlab"
            elif r.get("hit"):
                r["path"] = "Level/Island"
            out.append(r)
        self.n_rays += len(out)
        return {"ok": True, "results": out}


def test_lava_cells_carry_a_hazard_cost_and_goals_in_lava_snap_to_the_rim(tmp_path, monkeypatch):
    monkeypatch.setattr(nav, "DATA_DIR", str(tmp_path))
    world = FakeWorld(lambda x, z: 0.5 if abs(x) <= 15 and abs(z) <= 15 else -6.0)
    gc = LavaGC(world)
    g = nav.build_grid(gc, island=2, cell=0.5, scan_radius=40.0, margin=4.0, save=False)
    cx, cz = g.cell_of(7.5, 0.0)
    assert g.hz[cz, cx] and g.ok[cz, cx]                           # solid lava slab: standable ground, but a HAZARD (cost, not a wall)
    assert g.haz_rate[cz, cx] == pytest.approx(10.0) and g.haz_end[cz, cx] == np.inf
    tx, tz = g.cell_of(-2.0, 0.0)
    assert g.hz[tz, tx] and g.ok[tz, tx]                           # inside the trigger volume: same
    ox, oz = g.cell_of(-10.0, 0.0)
    assert g.ok[oz, ox] and not g.hz[oz, ox] and g.haz_rate[oz, ox] == 0.0      # ordinary ground next to it is fine
    # a path from the west side to a goal in the lava ends at the rim (never inside it) and says it snapped
    r = find_path(g, (-12.0, 0.5, 8.0), (-2.0, 0.5, 0.0))
    assert r["ok"] and r["snap_dist"] > 1.0
    for p in r["points"]:
        c = g.cell_of(p[0], p[2])
        assert not g.hz[c[1], c[0]]
    # the route from one side of the slab to the other goes around it (the detour is far cheaper than 40 hp of burning)
    r2 = find_path(g, (4.0, 0.5, 0.0), (12.0, 0.5, 0.0))
    assert r2["ok"] and r2["snap_dist"] < 0.5 and max(abs(p[2]) for p in r2["points"]) > 4.0
    assert nav.hazard_dmg_est(g, r2)["dmg"] == pytest.approx(0.0)


# ---------------------------------------------------------------------------------------------------- dry land only
def lake_field():
    """40 x 30 m dry ground (0.5 m) with a deep lake (x 20..30 m) and a wading ford (-1.3 m) strip along z 10..12 m."""
    H = field(80, 60)
    H[:, 40:60] = -6.0                                        # deep lake
    H[20:24, 40:60] = -1.3                                    # shallow ford across the lake (wade, below water + 0.3)
    for i, ix in enumerate(range(60, 66)):                    # gently sloping banks so a swimmer can wade out (36 deg)
        H[20:24, ix] = -1.3 + (i + 1) * 0.3
    for i, ix in enumerate(range(34, 40)):
        H[20:24, ix] = 0.5 - (ix - 33) * 0.3
    return H


def test_nearest_dry_skips_water_and_shallows_and_respects_reachability():
    g = grid_from(lake_field())
    d = nav.nearest_dry(g, (25.0, 0.5, 5.0))                  # a point in the lake
    assert d["ok"] and g.H[d["cell"][1], d["cell"][0]] > WATER + 0.3
    assert d["dist"] < 6.0 and d["pos"][1] > 0.0
    ford = nav.nearest_dry(g, (25.0, -1.3, 11.0))             # standing in the ford: the dry cell is NOT in the ford
    assert ford["ok"] and ford["pos"][1] > WATER + 0.3
    far = nav.nearest_dry(g, (25.0, 0.5, 5.0), max_dist=2.0)  # nothing dry within 2 m
    assert not far["ok"] and "no dry" in far["reason"]
    # reach_from: only the same walkable component (the other bank is joined by the ford -> same component)
    same = nav.nearest_dry(g, (25.0, 0.5, 5.0), reach_from=(5.0, 0.5, 5.0))
    assert same["ok"]


def test_last_resort_teleport_never_targets_water():
    g = grid_from(lake_field())
    pts = [pt(5, 22), pt(42, 22, -1.3), pt(48, 22, -1.3), pt(70, 22)]      # waypoints: dry, ford, ford, far bank (dry)
    plan = {"points": pts, "kinds": ["start", "walk", "walk", "walk"]}
    r = {"pos": list(pts[0]), "idx": 0}
    tp = nav._teleport_ahead(None, plan, r, g)
    assert tp is not None and g.height_at(tp[0], tp[2]) > WATER + 0.3
    assert tp[0] == pytest.approx(pts[3][0])                                # skipped both ford waypoints
    plan2 = {"points": [pt(5, 22), pt(42, 22, -1.3), pt(48, 22, -1.3)], "kinds": ["start", "walk", "walk"]}
    tp2 = nav._teleport_ahead(None, plan2, {"pos": list(plan2["points"][0]), "idx": 0}, g)
    assert tp2 is not None and g.height_at(tp2[0], tp2[2]) > WATER + 0.3    # falls back to the nearest dry cell, not the ford
    only_water = {"points": [pt(45, 22, -1.3), pt(50, 22, -1.3)], "kinds": ["start", "walk"]}
    tp3 = nav._teleport_ahead(None, only_water, {"pos": list(only_water["points"][0]), "idx": 0}, g)
    assert tp3 is None or g.height_at(tp3[0], tp3[2]) > WATER + 0.3


def bowl_field():
    """A round-ish lake centred at x = 20 m: 4 m wide deep core, gently shelving banks (0.24 m per m) up to dry ground at ~7 m."""
    H = field(80, 60)
    for ix in range(80):
        d = abs(ix * CELL - 20.0)
        H[:, ix] = -6.0 if d <= 2.0 else min(0.5, -1.9 + 0.24 * (d - 2.0))
    return H


def test_rescue_from_water_swims_to_the_nearest_dry_cell(clock):
    g = grid_from(bowl_field())
    sim = clock(SimGame(g, (20.0, 0.5, 10.0), yaw=40.0))                    # floating in the deep core, ~7 m from dry ground
    sim.swim = True
    r = nav.rescue_from_water(sim, grid=g, timeout=12.0)
    assert r["ok"], r
    assert r["secs"] < 8.0
    assert g.height_at(sim.x, sim.z) > WATER + 0.3 and not sim.swim
    assert not sim.keys


def test_rescue_from_water_noop_on_land_and_fails_without_dry_land(clock):
    g = grid_from(lake_field())
    sim = clock(SimGame(g, pt(10, 10), yaw=0.0))
    r = nav.rescue_from_water(sim, grid=g)
    assert r["ok"] and r["secs"] == 0.0 and not sim.keys
    H = field(60, 60)
    H[:, :] = -6.0                                                           # all deep water
    gw = grid_from(H)
    sim2 = clock(SimGame(gw, (15.0, 0.5, 15.0), yaw=0.0))
    sim2.swim = True
    r2 = nav.rescue_from_water(sim2, grid=gw, timeout=3.0)
    assert not r2["ok"] and not sim2.keys


# ---------------------------------------------------------------------------------------------------- reachable() + npc_stand_points()
def test_reachable_grid_goal_levels_pockets_and_walls():
    H = field(80, 60)
    H[:, 39:42] = 6.0                                     # tall wall across x 19.5..21 m ...
    H[44:50, 39:42] = 0.5                                 # ... with a gap at z 22..25 m
    H[10:20, 60:70] = 3.0                                 # a 2.5 m high roof-like platform: only reachable via a jump? (2.5 m > jump) -> no
    g = grid_from(H)
    r = nav.reachable_grid(g, pt(5, 30), pt(70, 30))
    assert r["reachable"] and r["ok"] and r["length"] > 35.0 and r["snap_dist"] < 0.6
    # goal on the platform: the nearest REACHABLE cell is the ground beside it -> far off in height / position -> not reachable
    r2 = nav.reachable_grid(g, pt(5, 30), (32.0, 3.0, 7.5))
    assert not r2["reachable"] and not r2["ok"] and r2["reason"]
    # a point on the wall top
    assert not nav.reachable_grid(g, pt(5, 30), (20.2, 6.0, 15.0))["reachable"]
    # max_len
    assert not nav.reachable_grid(g, pt(5, 30), pt(70, 30), max_len=20.0)["reachable"]


class StandGC(FakeRayGC):
    """FakeRayGC + player, one NPC (state.npcs with mouth_pos) and its trigger capsule (find colliders)."""

    def __init__(self, world, npc_pos, player_pos, cap_centre):
        super().__init__(world)
        self.npc_pos, self.player_pos, self.cap = npc_pos, player_pos, cap_centre

    def state(self, **kw):
        s = super().state(**kw)
        s["player"] = {"pos": [self.player_pos[0], self.player_pos[1] + 0.87, self.player_pos[2]], "feet_pos": list(self.player_pos)}
        s["npcs"] = [{"id": 7, "name": "Test NPC", "pos": list(self.npc_pos), "mouth_pos": [self.npc_pos[0], self.npc_pos[1] + 1.46, self.npc_pos[2]]}]
        return s

    def call(self, cmd, raise_on_error=True, **kw):
        if cmd == "find":
            return {"ok": True, "results": [{"name": "Test NPC", "colliders": [
                {"type": "CapsuleCollider", "is_trigger": True, "radius": 0.5, "bounds_center": list(self.cap), "bounds_size": [1.0, 1.8, 1.0]}]}]}
        return super().call(cmd, raise_on_error, **kw)


def stand_scene(yaw):
    """Deck (floor 1.0) at x in [-20, 0]; lower ground (0.5) elsewhere; the NPC stands on the deck at (-2, 1.0, 0)."""
    def ground(x, z):
        if abs(x) > 40 or abs(z) > 40:
            return -6.0
        return 1.0 if -20.0 <= x <= 0.0 else 0.5
    world = FakeWorld(ground)
    npc_pos = (-0.5, 1.0, 0.0)
    gc = StandGC(world, npc_pos, (-10.0, 1.0, 10.0), (-0.5, 1.9, 0.0))
    g = NavGrid.from_heightfield(np.array([[ground(x * CELL - 40.0, z * CELL - 40.0) for x in range(160)] for z in range(160)], dtype=np.float32),
                                 cell=CELL, water_y=WATER, x0=-40.0, z0=-40.0)
    return gc, g, {"id": 7, "name": "Test NPC", "pos": npc_pos, "yaw": yaw}


def test_npc_stand_points_front_arc_floor_height_and_reachability(tmp_path):
    gc, g, npc = stand_scene(yaw=90.0)                    # faces +x: the front is the lower ground (0.5) beyond the deck edge at x = 0
    r = nav.npc_stand_points(gc, npc, grid=g)
    assert not r["ok"] and r["rejected"]["floor"] > 0     # every front-arc ring point lies off the deck: floor 0.5 vs NPC feet 1.0 -> dy 0.5 > 0.4
    gc, g, npc = stand_scene(yaw=270.0)                   # faces -x: the front is the deck
    r = nav.npc_stand_points(gc, npc, grid=g)
    assert r["ok"] and r["points"], r
    for p in r["points"]:
        dx, dz = p["pos"][0] - npc["pos"][0], p["pos"][2] - npc["pos"][2]
        bearing = math.degrees(math.atan2(dx, dz)) % 360.0
        assert abs(nav._angdiff(bearing, 270.0)) <= 45.0 + 1e-6            # inside the front arc
        assert abs(p["floor"] - 1.0) <= 0.4 and p["path_len"] is not None
    best = r["points"][0]["pos"]
    assert math.hypot(best[0] - npc["pos"][0], best[2] - npc["pos"][2]) < 2.0 and best[0] < npc["pos"][0]   # nearest in front, on the facing line


def test_npc_stand_points_unreachable_candidates_are_dropped():
    gc, g, npc = stand_scene(yaw=270.0)
    g.ok[:] = g.ok & ~((g.x0 + np.arange(g.nx)[None, :] * g.cell < -1.2) & (g.x0 + np.arange(g.nx)[None, :] * g.cell > -6.5))   # cut a trench into the deck
    gc.player_pos = (10.0, 0.5, 0.0)                      # the player stands east of the NPC, the front (west) is behind the trench
    g._derive()
    r = nav.npc_stand_points(gc, npc, grid=g, start=(10.0, 0.5, 0.0))
    assert r["rejected"]["unreachable"] > 0


def test_failed_jump_is_banned_and_the_planner_finds_another_ledge_cell(clock):
    H = field(80, 60)
    H[:, 30:] = 1.3                                        # the planner sees a 0.8 m ledge everywhere (jump edges)
    plan_g = grid_from(H)
    Ht = field(80, 60)
    Ht[:, 30:] = 1.3
    Ht[0:30, 29:31] = 3.0                                  # truth: a 2.5 m wall at z < 15 m (cannot be jumped), the ledge at z >= 15 m can
    sim = clock(SimGame(grid_from(Ht), pt(5, 10), yaw=0.0))
    r = nav_go_to(sim, pt(60, 10, 1.3), tol=1.5, timeout=80, grid=plan_g, teleport_fallback=False)
    assert r["ok"], r
    assert r.get("jump_bans", 0) >= 1 and r["teleports"] == 0
    assert not sim.keys


def test_a_ledge_that_never_works_ends_without_teleport_and_with_banned_edges(clock):
    H = field(80, 40)
    H[:, 30:] = 1.3
    plan_g = grid_from(H)
    Ht = field(80, 40)
    Ht[:, 30:] = 3.0                                       # truth: unjumpable everywhere
    sim = clock(SimGame(grid_from(Ht), pt(5, 10), yaw=0.0))
    r = nav_go_to(sim, pt(60, 10, 1.3), tol=1.5, timeout=90, grid=plan_g, teleport_fallback=False)
    assert not r["ok"] and r["teleports"] == 0 and not sim.teleports
    assert r.get("jump_bans", 0) >= 1 and plan_g._banned                  # the failed take-offs are remembered
    assert not sim.keys
