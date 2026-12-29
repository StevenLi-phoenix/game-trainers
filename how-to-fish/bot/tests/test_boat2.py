"""Offline tests for bot/boat2.py on a fake game that integrates the boat physics of docs/notes.md section 1 (exact SmoothDamp, isotropic
damping, stern thrust with the motor swing, waves, stern / bow grounding that lifts the propeller, return force) on synthetic round islands with a
sloping shelf.  `-k boat` selects them."""
from __future__ import annotations

import math

import numpy as np
import pytest

from bot import boat, boat2, world
from bot.boat2 import BState, Phys, model_step

WY = -1.0


# ---------------------------------------------------------------------------------------------------- synthetic world
DECK_Y, UNDER_Y = 1.0, 0.8                # pier deck top / underside (Island 4: "Docks y1.0")


class Isle:
    """Round island with a sloping shelf; optional piers = rectangles (x0, x1, z0, z1) of deck over the water (sea floor continues below)."""

    def __init__(self, cx, cz, r_land=22.0, slope=0.3, sea=6.0, piers=()):
        self.cx, self.cz, self.r_land, self.slope, self.sea = cx, cz, r_land, slope, sea
        self.piers = list(piers)

    def depth(self, x, z):
        """Sea-floor depth (land negative); piers do not change it."""
        r = np.hypot(np.asarray(x, float) - self.cx, np.asarray(z, float) - self.cz)
        return np.clip((r - self.r_land) * self.slope, -3.0, self.sea)

    def pier(self, x, z):
        x, z = np.asarray(x, float), np.asarray(z, float)
        m = np.zeros(np.shape(x), dtype=bool)
        for x0, x1, z0, z1 in self.piers:
            m |= (x >= x0) & (x <= x1) & (z >= z0) & (z <= z1)
        return m


class GridIsle:
    """A real island's surveyed depth map (data/boat/island<N>.npz) as fake terrain (fine map where it has data, coarse elsewhere)."""

    def __init__(self, m: boat2.IslandModel, centre):
        self.m = m
        self.cx, self.cz = centre
        self.r_land = 25.0

        self.pier_box = None                     # (x0, x1, z0, z1): cells at deck height (top +1.0) inside it are a pier over 3.3 m of water

    def _pier_cells(self, xa, za):
        if self.pier_box is None:
            return np.zeros(np.shape(xa), dtype=bool)
        x0, x1, z0, z1 = self.pier_box
        top = WY - self.m.fine.depth_pts(xa, za, kind="eff")
        return (xa >= x0) & (xa <= x1) & (za >= z0) & (za <= z1) & (np.abs(top - DECK_Y) < 0.08)

    def depth(self, x, z):
        xa, za = np.atleast_1d(np.asarray(x, float)), np.atleast_1d(np.asarray(z, float))
        d = np.minimum(self.m.depth_pts(xa, za), 6.0)
        d = np.where(d >= boat2.DepthMap.OUTSIDE - 1, 6.0, d)
        d = np.where(self._pier_cells(xa, za), 3.3, d)
        return d if np.ndim(x) else float(d[0])

    def pier(self, x, z):
        xa, za = np.atleast_1d(np.asarray(x, float)), np.atleast_1d(np.asarray(z, float))
        m = self._pier_cells(xa, za)
        return m if np.ndim(x) else bool(m[0])


def make_islands(isles):
    """world.ISLANDS replacement: dock spawn 6 m off the shore on the side facing +x, bow AWAY from the island (like the game)."""
    out = {}
    for k, I in enumerate(isles):
        dock = (I.cx + I.r_land + 6.0, WY, I.cz)
        spawn = (I.cx + I.r_land - 6.0, 0.5, I.cz)
        out[k] = world.Island(k, k + 1, "T%d" % k, (I.cx, I.cz), spawn, 0, dock, 180.0, 240.0)     # yaw 180 -> bow heading 90 (east, away)
    return out


class FakeGame:
    def __init__(self, isles, active=0, pos=None, bow=90.0, phys: Phys = None, driving=True, max_unlocked=5):
        self.isles = isles
        self.active = active
        self.loading_until = None
        self.pending = None
        self.phys = phys or Phys()
        I = isles[active]
        p = pos or (I.cx + I.r_land + 6.0, I.cz)
        self.b = BState(p[0], p[1], psi=bow)
        self.keys = set()
        self.t = 1000.0
        self.driving = driving
        self.drive_t = self.t - 5.0
        self.max_unlocked = max_unlocked
        self.cam = [bow + 120.0, -40.0]                    # starts looking at the sky
        self.look_calls = []
        self.contacts = 0
        self.bow_contacts = 0
        self.pier_contacts = 0
        self.floor_under_land = False          # Island 5: the down ray from below the surface also hits a sea floor UNDER the island
        self.contact_log = []
        self._pen_at = None
        self.player_far = False
        self.wet = True
        self.rays = 0
        st, bw, pen = self._lift(self.b)
        self.wet = 0.6 - st + 0.3 * bw + (self.wave() if pen > 0.0 else 0.0) > 0.0

    # ---- world
    def depth(self, x, z):
        d = np.full(np.shape(np.asarray(x, float)), 6.0)
        for I in self.isles:
            d = np.minimum(d, I.depth(x, z))
        return d

    def pier(self, x, z):
        m = np.zeros(np.shape(np.asarray(x, float)), dtype=bool)
        for I in self.isles:
            m = m | I.pier(x, z)
        return m

    def depth_loaded(self, x, z):
        return self.isles[self.active].depth(x, z) if self.loading_until is None else np.full(np.shape(np.asarray(x, float)), 6.0)

    def pier_loaded(self, x, z):
        return self.isles[self.active].pier(x, z) if self.loading_until is None else np.zeros(np.shape(np.asarray(x, float)), dtype=bool)

    def wave(self):
        return 0.1 * math.sin(0.4 * self.t) + 0.2 * math.sin(0.75 * self.t + 1.0)

    # ---- clock
    def now(self):
        return self.t

    def sleep(self, dt):
        n = max(1, int(round(dt / 0.01)))
        for _ in range(n):
            self._step(dt / n)
        self.t += dt

    def _lift(self, b):
        fp = boat2.footprint_world(b.x, b.z, b.psi)
        dd = {k: float(self.depth(v[0], v[1])) for k, v in fp.items()}
        stern = max(0.0, boat2.DRAFT - min(dd["tr_p"], dd["tr_s"], dd["aft_p"], dd["aft_s"]))
        bow = max(0.0, 0.25 - min(dd["bow"], dd["bow_tip"]))
        pens = {k: boat2.DRAFT - dd[k] for k in ("tr_p", "tr_s", "aft_p", "aft_s", "mid_p", "mid_s", "fwd_p", "fwd_s")}
        pens.update({"bow": 0.25 - dd["bow"], "bow_tip": 0.25 - dd["bow_tip"]})
        for k, v in fp.items():                                                # a hull point under / in a pier deck: hard wall
            if bool(self.pier(v[0], v[1])):
                pens["pier:" + k] = 1.0
        self._pen_at = max(pens, key=pens.get)
        return stern, bow, pens[self._pen_at]

    def _step(self, dt):
        y = ("W" in self.keys) - ("S" in self.keys)
        xk = ("D" in self.keys) - ("A" in self.keys)
        if not self.driving or self.t - self.drive_t < self.phys.start_delay:
            y = 0
        stern, bowl, pen0 = self._lift(self.b)
        grounded = pen0 > 0.0
        self.wet = 0.6 - stern + 0.3 * bowl + (self.wave() if grounded else 0.0) > 0.0
        nb = model_step(self.b, float(y), float(xk), self.phys, dt, wet=self.wet)
        if not self.driving and self.player_far and self.wet:                 # return force (~6 N towards the island centre)
            I = self.isles[self.active]
            d = math.hypot(I.cx - nb.x, I.cz - nb.z) or 1.0
            nb.vx += 0.06 * (I.cx - nb.x) / d * dt
            nb.vz += 0.06 * (I.cz - nb.z) / d * dt
        _s, _b, pen1 = self._lift(nb)
        if pen1 > 0.0 and pen1 > pen0:                                          # pushing deeper into the bottom
            if pen1 > 0.05:
                self.contacts += 1
                if self._pen_at in ("bow", "bow_tip"):
                    self.bow_contacts += 1
                if self._pen_at.startswith("pier"):
                    self.pier_contacts += 1
                self.contact_log.append((round(self.t, 2), round(nb.x, 1), round(nb.z, 1), round(pen1, 2), self._pen_at))
            if pen1 - pen0 < 0.01 and pen1 < 0.15:                             # soft contact: the hull rides up a little, heavy friction
                f = math.exp(-8.0 * dt)
                nb = BState(nb.x, nb.z, nb.vx * f, nb.vz * f, nb.psi, nb.r * f, nb.s, nb.sv)
            else:                                                               # hard: blocked (inelastic)
                nb = BState(self.b.x, self.b.z, 0.0, 0.0, self.b.psi, 0.0, nb.s, nb.sv)
        self.b = nb
        if self.pending is not None:
            pass
        # island loading (240 m sphere)
        if self.loading_until is not None and self.t >= self.loading_until:
            self.active, self.loading_until = self.pending, None
        for k, I in enumerate(self.isles):
            if k != self.active and self.loading_until is None and math.hypot(I.cx - self.b.x, I.cz - self.b.z) < 240.0 and k <= self.max_unlocked - 1:
                self.pending, self.loading_until = k, self.t + 1.0

    def _c(self):
        self.t += 0.004

    # ---- protocol
    def state(self, **kw):
        self._c()
        b = self.b
        fx, fz = boat2.fwd_vec(b.psi)
        drv = boat2.to_world(b.x, b.z, b.psi, 0.5, -3.0)
        ppos = [drv[0], -0.15, drv[1]] if self.driving else [self.b.x + 30.0, 0.5, self.b.z]
        return {"boat": {"pos": [b.x, WY - 0.4, b.z], "yaw": (b.psi + 90.0) % 360.0, "velocity": [b.vx, 0.0, b.vz], "speed": math.hypot(b.vx, b.vz),
                         "driving_locally": self.driving, "motor_ready_for_throttle": self.driving and self.t - self.drive_t >= self.phys.start_delay,
                         "propeller_in_water": self.wet, "unlocked": True, "motor_index": 0, "driver_pos": [drv[0], -0.55, drv[1]]},
                "physics": {"water_height": WY},
                "island": {"active": self.active, "is_loading": self.loading_until is not None, "max_unlocked": self.max_unlocked},
                "player": {"pos": ppos, "feet_pos": ppos, "dead": False, "on_boat": self.driving, "grounded": True, "swimming": False,
                           "camera": {"yaw": self.cam[0] % 360.0, "pitch": self.cam[1]}},
                "other_players_present": False, "ui": {}, "time": self.t}

    def key_down(self, k):
        self._c()
        self.keys.add(k.upper())

    def key_up(self, k):
        self._c()
        self.keys.discard(k.upper())

    def tap(self, k, ms=80, wait=True):
        self._c()
        if k.upper() == "E":
            self.driving = not self.driving
            self.drive_t = self.t
        return {"ok": True}

    def release_all(self):
        self.keys.clear()

    def look_at(self, yaw=None, pitch=None, **kw):
        self._c()
        self.look_calls.append((yaw, pitch, kw.get("max_speed")))
        if yaw is not None:
            self.cam[0] = yaw
        if pitch is not None:
            self.cam[1] = pitch
        return {"ok": True}

    def call(self, cmd, raise_on_error=True, **kw):
        self._c()
        assert cmd == "raycast"
        rays = kw.get("rays")
        if kw.get("compact"):
            xs = np.array([q["from"][0] for q in rays])
            zs = np.array([q["from"][2] for q in rays])
            y0 = np.array([q["from"][1] for q in rays])
            up = np.array([q["dir"][1] > 0 for q in rays])
            self.rays += len(rays)
            gy = WY - self.depth_loaded(xs, zs)                     # terrain: sea floor / land surface
            pm = self.pier_loaded(xs, zs)
            top = np.where(pm, DECK_Y, gy)
            land = gy >= y0
            hit = np.where(up, pm & (UNDER_Y > y0),                  # up: the deck's underside
                           np.where(y0 >= WY, True, ~land | self.floor_under_land))   # down from below the water: floor (in land: none, or
            py = np.where(up, UNDER_Y, np.where(y0 >= WY, top, np.where(land, WY - 6.0, gy)))  # the hidden floor under the island, Island 5)
            return {"ok": True, "count": len(rays), "hit": [int(h) for h in hit], "py": [float(v) for v in py], "px": list(xs), "pz": list(zs),
                    "layer": [8] * len(rays)}
        out = []
        for q in rays:
            fx_, fz_ = q["from"][0], q["from"][2]
            if "to" not in q:
                yy = DECK_Y if bool(self.pier_loaded(fx_, fz_)) else WY - float(self.depth_loaded(fx_, fz_))
                out.append({"ok": True, "hit": True, "point": [fx_, yy, fz_]})
                continue
            tx, tz = q["to"][0], q["to"][2]
            y0 = q["from"][1]
            r = q.get("radius", 0.0)
            L = math.hypot(tx - fx_, tz - fz_)
            n = max(2, int(L / 1.0))
            xs = np.array([fx_ + (tx - fx_) * k / n for k in range(n + 1)])
            zs = np.array([fz_ + (tz - fz_) * k / n for k in range(n + 1)])
            gy = WY - self.depth_loaded(xs, zs)
            hit = np.nonzero((gy > y0 - r) | (self.pier_loaded(xs, zs) & (UNDER_Y < y0 + r)))[0]
            out.append({"ok": True, "hit": bool(len(hit)), "dist": float(L * hit[0] / n) if len(hit) else 0.0})
        return {"ok": True, "results": out}


@pytest.fixture
def sim(monkeypatch, tmp_path):
    def install(g, isles=None):
        monkeypatch.setattr(boat2, "_now", g.now)
        monkeypatch.setattr(boat2, "_sleep", g.sleep)
        monkeypatch.setattr(boat, "_now", g.now)
        monkeypatch.setattr(boat, "_sleep", g.sleep)
        monkeypatch.setattr(boat2, "DATA_DIR", str(tmp_path))
        monkeypatch.setattr(boat2, "_nav_grid", lambda gc, idx: None)
        if isles is not None:
            monkeypatch.setattr(world, "ISLANDS", make_islands(isles))
        return g
    return install


def _ctx_with_model(g, idx=0):
    ctx = boat2._Ctx(g)
    m = boat2.build_island_model(g, idx, grid=None, save=False)
    ctx.maps = [m]
    return ctx, m


# ---------------------------------------------------------------------------------------------------- model numbers
def test_model_top_speed_turn_rate_and_stopping():
    p = Phys()
    b = BState(0.0, 0.0, psi=0.0)
    for _ in range(1000):
        b = model_step(b, 1.0, 0.0, p, 0.01)
    assert abs(math.hypot(b.vx, b.vz) - 10.67) < 0.1
    # full reverse from top speed: ~0.9 s / ~4.3 m (no latency)
    x0 = b.z
    t = 0.0
    while b.vz > 0.0:
        b = model_step(b, -1.0, 0.0, p, 0.01)
        t += 0.01
    assert 0.8 < t < 1.05 and 3.8 < b.z - x0 < 4.8
    assert abs(boat2.stop_distance(10.67, latency=0.0) - 4.3) < 0.2
    # steady full turn: ~52 deg/s, drift angle ~70 deg, the hull pushed to PORT first (stern kick)
    b = BState(0.0, 0.0, psi=0.0)
    first = None
    for k in range(1500):
        b = model_step(b, 1.0, 1.0, p, 0.01)
        if k == 30:
            first = b.vx
    assert first < 0.0                                              # D (turn to starboard) first accelerates the hull to port
    assert 48.0 < b.r < 56.0
    course = math.degrees(math.atan2(b.vx, b.vz))
    assert 62.0 < abs(boat2._adiff(b.psi, course)) < 78.0                   # 50 deg velocity lag + 20 deg thrust deflection
    assert 6.0 < math.hypot(b.vx, b.vz) < 7.5
    # reverse flips the yaw moment with the same magnitude
    b = BState(0.0, 0.0, psi=0.0)
    for _ in range(1500):
        b = model_step(b, -1.0, 1.0, p, 0.01)
    assert -56.0 < b.r < -48.0


def test_smooth_damp_matches_unity_time_constant():
    s, v = 0.0, 0.0
    for _ in range(25):                                             # 0.25 s at 100 Hz
        s, v = boat2.smooth_damp(s, 1.0, v, 0.25, 0.01)
    assert 0.5 < s < 0.7                                            # critically damped, omega 8/s: 1-(1+2)e^-2 = 0.59


# ---------------------------------------------------------------------------------------------------- controller
def test_heading_change_without_overshoot(sim):
    isles = [Isle(0.0, 0.0)]
    g = sim(FakeGame(isles, pos=(300.0, 0.0), bow=90.0), isles)
    ctx = boat2._Ctx(g)
    trace = []
    ctx.trace = trace
    r = boat2.follow(ctx, [(300.0, 0.0), (300.0, 300.0)], vmax=10.0, end_speed=0.0, phase="t")
    assert r["ok"], r
    psis = [row["psi"] for row in trace]
    over = max(boat2._adiff(p_, 0.0) * -1.0 for p_ in psis[len(psis) // 3:])        # turning 90 -> 0: overshoot = going below 0
    assert over < 10.0, over
    assert abs(g.b.x - 300.0) < 6.0 and abs(g.b.z - 300.0) < 6.0
    assert not g.keys


def test_follow_route_around_an_island_without_touching(sim):
    isles = [Isle(0.0, 0.0, r_land=40.0)]
    g = sim(FakeGame(isles, pos=(-150.0, 0.0), bow=90.0), isles)
    ctx, m = _ctx_with_model(g)
    r = boat2._drive_planned(ctx, m, (150.0, 10.0), [], name="t", end_speed=0.0)
    assert r["ok"], r
    assert g.contacts == 0, g.contact_log[:5]
    assert math.hypot(g.b.x - 150.0, g.b.z - 10.0) < 6.0


# ---------------------------------------------------------------------------------------------------- berth model
def test_berth_finder_returns_a_bow_in_berth(sim):
    isles = [Isle(0.0, 0.0)]
    g = sim(FakeGame(isles), isles)
    m = boat2.build_island_model(g, 0, grid=None, save=False)
    b = m.berth
    assert b is not None
    assert abs(boat2._adiff(b["axis"], boat2.bearing(b["origin"], (0.0, 0.0)))) <= 40.0          # bow towards the island centre
    assert b["prop_depth"] >= boat2.DEPTH["berth_prop"]
    land_d = float(g.depth(b["landing"][0], b["landing"][2]))
    assert land_d <= boat2.BERTH["landing_depth"] + 0.05
    assert m.depth_pts(np.array([b["turn_point"][0]]), np.array([b["turn_point"][1]]))[0] >= boat2.DEPTH["turn"]


# ---------------------------------------------------------------------------------------------------- leaving / unpinning
def _berth_pose(g, m):
    b = m.berth
    g.b = BState(b["origin"][0], b["origin"][1], psi=b["axis"])


def test_leave_a_bow_in_berth_reverses_out_and_turns(sim):
    isles = [Isle(0.0, 0.0)]
    g = sim(FakeGame(isles), isles)
    ctx, m = _ctx_with_model(g)
    _berth_pose(g, m)
    g.b.x, g.b.z = boat2.to_world(g.b.x, g.b.z, g.b.psi, 0.0, 0.8)        # pushed onto the slope by the return force
    toward = (150.0, 120.0)
    r = boat2.leave(ctx, toward)
    assert r["ok"], r
    assert r["how"] in ("reverse", "open water")
    assert any(leg["leg"] == "reverse_out" and leg["ok"] for leg in r["legs"]), r["legs"]
    assert g.contacts == 0, g.contact_log[:5]
    assert float(g.depth(g.b.x, g.b.z)) >= boat2.DEPTH["turn"]
    assert abs(boat2._adiff(g.b.psi, m.berth["axis"])) < 15.0                     # straight back along the axis, no swing in the shallows
    r2 = boat2._drive_planned(ctx, m, toward, [], name="exit", end_speed=0.0)     # then turn (pivot in the turning circle) and leave
    assert r2["ok"], r2
    assert g.contacts == 0, g.contact_log[:5]
    assert not g.keys


def test_leave_the_game_spawn_pose_goes_forward(sim):
    isles = [Isle(0.0, 0.0)]
    g = sim(FakeGame(isles, pos=(22.0 + 4.5, 0.0), bow=90.0), isles)          # stern 0.4 m from the waterline, bow to the open sea
    ctx, m = _ctx_with_model(g)
    r = boat2.leave(ctx, (600.0, 0.0))
    assert r["ok"], r
    assert not any(leg["leg"] == "reverse_out" for leg in r["legs"])
    assert g.contacts == 0


@pytest.mark.parametrize("case", ["stern", "bow"])
def test_unpin_pushes_towards_the_deeper_end(sim, case):
    isles = [Isle(0.0, 0.0)]
    if case == "stern":       # bow out to sea (east), transom over 0.15 m of water
        g = sim(FakeGame(isles, pos=(22.0 + 0.5 + 3.9, 0.0), bow=90.0), isles)
    else:                     # bow in (west), bow tip over 0.1 m
        g = sim(FakeGame(isles, pos=(22.0 + 0.35 + 4.1, 0.0), bow=270.0), isles)
    ctx, m = _ctx_with_model(g)
    a = boat2.assess(ctx)
    assert a["kind"] == ("stern_aground" if case == "stern" else "bow_aground"), a
    r = boat2.unpin(ctx, "test")
    assert r["ok"], r
    assert r["direction"] == ("fwd" if case == "stern" else "rev")
    assert float(g.depth(g.b.x, g.b.z)) > 2.0
    assert not g.keys


def test_dead_helm_is_reported_not_looped(sim):
    isles = [Isle(0.0, 0.0)]
    g = sim(FakeGame(isles, pos=(22.0 - 1.5 + 3.9, 0.0), bow=90.0), isles)        # transom 1.5 m up the beach: propeller always dry
    ctx, m = _ctx_with_model(g)
    t0 = g.t
    r = boat2.unpin(ctx, "test")
    assert not r["ok"] and r["reason"] == "dead_helm", r
    assert g.t - t0 < 45.0
    assert not g.keys


# ---------------------------------------------------------------------------------------------------- whole trips
def _stub_board_and_walk(monkeypatch, g, record):
    def fake_board(gc, timeout=45.0):
        gc.driving = True
        gc.drive_t = gc.t
        return {"ok": True, "reason": "ok", "how": "stub"}

    def fake_walk(gc, dest, timeout=45.0):
        b = gc.b
        tip = boat2.to_world(b.x, b.z, b.psi, 0.0, boat2.BOW_TIP)
        fx, fz = boat2.fwd_vec(b.psi)
        record["landing_depth"] = min(float(gc.depth(tip[0] + q * fx, tip[1] + q * fz)) for q in (0.9, 1.3, 1.7))
        record["prop_depth"] = float(gc.depth(*boat2.to_world(b.x, b.z, b.psi, 0.0, boat2.PROP_Z)))
        record["wet"] = gc.wet
        gc.tap("E")
        return {"ok": True, "reason": "ok", "teleports": 0}
    monkeypatch.setattr(boat2, "board", fake_board)
    monkeypatch.setattr(boat2, "walk_off", fake_walk)


@pytest.mark.parametrize("direction", ["out", "back"])
def test_full_trip_between_two_islands(sim, monkeypatch, direction):
    isles = [Isle(0.0, 0.0), Isle(650.0, 250.0, r_land=30.0)]
    src, dst = (0, 1) if direction == "out" else (1, 0)
    I = isles[src]
    g = sim(FakeGame(isles, active=src, pos=(I.cx + I.r_land + 6.0, I.cz), bow=90.0, driving=False), isles)
    rec = {}
    _stub_board_and_walk(monkeypatch, g, rec)
    r = boat2.sail_to_island(g, dst, timeout=400.0)
    assert r["ok"], (r["reason"], r["legs"])
    assert g.active == dst
    assert g.contacts == 0, g.contact_log[:5]
    assert r["unbeach"] == 0 and r["teleports"] == 0
    assert rec["wet"] and rec["prop_depth"] >= 1.0, rec
    assert rec["landing_depth"] <= 0.8, rec
    assert r["view_calls"] > 5
    assert all(p_ is None or p_ >= 0.0 for _y, p_, _m in g.look_calls)               # never commanded towards the sky
    assert g.cam[1] >= 0.0
    assert not g.keys
    assert r["secs"] < 300.0
    # left alone for 10 minutes the bow-in boat is pushed bow-first onto the slope and keeps its propeller wet
    g.player_far = True
    g.sleep(600.0)
    assert g.wet


def test_dead_motor_fails_with_a_reason(sim, monkeypatch):
    isles = [Isle(0.0, 0.0), Isle(650.0, 250.0, r_land=30.0)]
    g = sim(FakeGame(isles, active=0, driving=False, phys=Phys(force=0.0)), isles)
    _stub_board_and_walk(monkeypatch, g, {})
    t0 = g.t
    r = boat2.sail_to_island(g, 1, timeout=200.0)
    assert not r["ok"] and r["reason"]
    assert g.t - t0 < 260.0
    assert not g.keys


def test_refusals(sim):
    isles = [Isle(0.0, 0.0)]
    g = sim(FakeGame(isles, active=0, max_unlocked=1), isles)
    assert "locked" in boat2.sail_to_island(g, 2)["reason"] or "bad island" in boat2.sail_to_island(g, 2)["reason"]
    assert boat2.sail_to_island(g, 0)["reason"] == "ok"
    assert "bad island" in boat2.sail_to_island(g, 9)["reason"]


def test_real_island3_berth_round_trip(sim, monkeypatch):
    """Leave the computed Island 3 berth (real survey data, data/boat/island3.npz) and come back to it from 300 m out."""
    m = boat2.load_model(2, allow_old=True)
    if m is None or m.berth is None:
        pytest.skip("no cached Island 3 model")
    real = world.ISLANDS[2]
    m0 = boat2.IslandModel(0, m.coarse, m.fine, m.berth, m.alternates, m.meta)
    other = Isle(real.centre[0] - 420.0, real.centre[1] + 380.0, r_land=25.0)
    isles = [GridIsle(m0, real.centre), other]
    ent = make_islands(isles)
    ent[0] = world.Island(0, 1, "I3", real.centre, real.player_spawn, 0, real.boat_spawn, real.boat_spawn_yaw, 240.0)
    monkeypatch.setattr(world, "ISLANDS", ent)
    b = m.berth
    o = boat2.to_world(b["origin"][0], b["origin"][1], b["axis"], 0.0, 0.6)          # pushed a little onto the slope (return force)
    g = sim(FakeGame(isles, active=0, pos=o, bow=b["axis"], driving=False))
    rec = {}
    _stub_board_and_walk(monkeypatch, g, rec)
    boat2.save_model(m0)
    r = boat2.sail_to_island(g, 1, timeout=400.0)
    assert r["ok"], (r["reason"], r["legs"])
    assert g.contacts == 0, g.contact_log[:5]
    r = boat2.sail_to_island(g, 0, timeout=400.0)
    assert r["ok"], (r["reason"], r["legs"])
    assert g.contacts == 0, g.contact_log[:5]
    assert rec["wet"] and rec["prop_depth"] >= 1.0 and rec["landing_depth"] <= 0.8, rec
    assert math.hypot(g.b.x - b["origin"][0], g.b.z - b["origin"][1]) < 3.0
    assert r["unbeach"] == 0


def test_leave_from_broadside_on_the_shore(sim):
    """The pose the return force really produces (passive trace, Island 3): the hull lies along the shore with one side on the
    slope.  Expected: bow turned towards the shore with back-and-fill (the stern swings out), then out stern first; the side/stern never dig in."""
    isles = [Isle(0.0, 0.0)]
    # shore (r = 22) to the west of the boat; boat heading north (0), its port side 1.6 m from the waterline -> port side on the slope
    g = sim(FakeGame(isles, pos=(22.0 + 1.6 + 0.4, 0.0), bow=0.0), isles)
    ctx, m = _ctx_with_model(g)
    a = boat2.assess(ctx)
    assert a["shore_err"] is not None and 60.0 < abs(a["shore_err"]) < 120.0, a
    r = boat2.leave(ctx, (300.0, 0.0))
    assert r["ok"], r
    assert any(leg["leg"] == "pivot_bow_in" for leg in r["legs"]), r["legs"]
    assert any(leg["leg"] == "reverse_out" and leg["ok"] for leg in r["legs"]), r["legs"]
    assert g.contacts - g.bow_contacts == 0, g.contact_log[:8]
    assert float(g.depth(g.b.x, g.b.z)) >= boat2.DEPTH["turn"]
    r2 = boat2._drive_planned(ctx, m, (150.0, 60.0), [], name="exit", end_speed=0.0)
    assert r2["ok"], r2
    assert not g.keys


# ---------------------------------------------------------------------------------------------------- piers (Island 4, live failure )
def _pier_isles():
    # island at the origin, a 3 m wide pier from the shore 25 m out east into 6 m of water; a second island to the north-west
    I = Isle(0.0, 0.0, piers=[(18.0, 43.0, -1.5, 1.5)])
    return [I, Isle(-450.0, 420.0, r_land=25.0)]


def test_survey_sees_the_sea_floor_under_a_pier(sim):
    isles = _pier_isles()
    g = sim(FakeGame(isles, pos=(35.0, -4.2), bow=90.0), isles)
    m = boat2.build_island_model(g, 0, grid=None, save=False)
    f = m.fine
    d_eff, d_bed = f.depth_at(38.0, 0.0), f.depth_at(38.0, 0.0, kind="bed")
    assert d_eff == boat2.WALL_DEPTH, d_eff                       # the deck is a wall for the hull ...
    assert abs(d_bed - float(g.depth(38.0, 0.0))) < 0.1           # ... but not the sea floor (it is 4.8 m deep under it)
    assert f.depth_at(0.0, 0.0) < 0.0 and not f.overhang[f.idx(0.0, 0.0)[1], f.idx(0.0, 0.0)[0]]      # real land stays land
    cols = boat2.probe_columns(g, [(38.0, 0.0), (38.0, -5.0), (0.0, 0.0)], WY)
    assert cols[0][0] == boat2.WALL_DEPTH and cols[0][1] > 4.0 and cols[1][0] > 4.0 and cols[2][0] < 0.0


def test_leave_from_alongside_a_pier(sim):
    """The Island 4 situation: the game parks the boat 0.8 m off a pier deck (parallel).  The pier is neither ground nor shore: no unpin,
    no pivot into it, out along the axis (escape mode) and away, no contact with the deck."""
    isles = _pier_isles()
    g = sim(FakeGame(isles, pos=(32.0, -1.5 - 0.8 - boat2.HALF_BEAM), bow=64.0 + 26.0), isles)
    ctx, m = _ctx_with_model(g)
    a = boat2.assess(ctx)
    assert a["kind"] == "free", a                                  # live probes: the deck is not "stern aground" any more
    r = boat2.leave(ctx, (-450.0, 420.0))
    assert r["ok"], r
    assert not any(leg["leg"] in ("unpin", "pivot_bow_in") for leg in r["legs"]), r["legs"]
    r2 = boat2._drive_planned(ctx, m, boat2._exit_point(m, (-450.0, 420.0)), [], name="exit", end_speed=0.0)
    assert r2["ok"], r2
    assert g.contacts == 0 and g.pier_contacts == 0, g.contact_log[:8]
    assert not g.keys


@pytest.mark.parametrize("bow", [90.0, 270.0])
def test_full_trip_from_a_pier_parking(sim, monkeypatch, bow):
    isles = _pier_isles()
    g = sim(FakeGame(isles, active=0, pos=(30.0, -1.5 - 0.8 - boat2.HALF_BEAM), bow=bow, driving=False), isles)
    rec = {}
    _stub_board_and_walk(monkeypatch, g, rec)
    r = boat2.sail_to_island(g, 1, timeout=400.0)
    assert r["ok"], (r["reason"], r["legs"])
    assert g.contacts == 0 and g.pier_contacts == 0, g.contact_log[:8]
    assert r["unbeach"] == 0


def test_real_island4_dock_parking(sim, monkeypatch):
    """The live failure : boat at the Island 4 dock spawn next to the shop pier, sailing towards Island 5.  Terrain = the passive
    survey of (old format: the pier deck reads as land at y +1.0) with the pier cells turned into a deck over 3.3 m of water."""
    m_old = boat2.load_model(3, allow_old=True)
    if m_old is None:
        pytest.skip("no Island 4 survey")
    real = world.ISLANDS[3]
    m0 = boat2.IslandModel(0, m_old.raw_coarse, m_old.fine)
    gi = GridIsle(m0, real.centre)
    gi.pier_box = (-823.0, -805.0, -620.0, -604.0)
    dest = Isle(real.centre[0] - 420.0, real.centre[1] + 470.0, r_land=25.0)          # towards Island 5 (north-west)
    isles = [gi, dest]
    ent = make_islands(isles)
    ent[0] = world.Island(0, 1, "I4", real.centre, real.player_spawn, 0, real.boat_spawn, real.boat_spawn_yaw, 240.0)
    monkeypatch.setattr(world, "ISLANDS", ent)
    g = sim(FakeGame(isles, active=0, pos=(real.boat_spawn[0], real.boat_spawn[2]), bow=real.boat_spawn_yaw, driving=False))
    assert bool(g.pier(-815.0, -615.0)) and not bool(g.pier(-812.4, -618.0))
    rec = {}
    _stub_board_and_walk(monkeypatch, g, rec)
    r = boat2.sail_to_island(g, 1, timeout=400.0)
    assert r["ok"], (r["reason"], r["legs"])
    assert g.contacts == 0 and g.pier_contacts == 0, g.contact_log[:8]
    assert r["unbeach"] == 0
    first_assess = next(leg for leg in r["legs"] if leg["leg"] == "assess")
    assert first_assess["kind"] == "free", first_assess


def test_transit_failure_reports_the_hazard_not_the_scene(sim, monkeypatch):
    isles = [Isle(0.0, 0.0), Isle(650.0, 250.0, r_land=30.0)]
    g = sim(FakeGame(isles, active=0, driving=False), isles)
    _stub_board_and_walk(monkeypatch, g, {})
    real_follow = boat2.follow

    def follow(ctx, route, **kw):
        if kw.get("phase") == "transit":
            return boat2._fail("hazard", phase="transit")
        return real_follow(ctx, route, **kw)
    monkeypatch.setattr(boat2, "follow", follow)
    r = boat2.sail_to_island(g, 1, timeout=300.0)
    assert not r["ok"] and r["reason"].startswith("transit: hazard"), r["reason"]


def test_land_over_a_hidden_sea_floor_is_still_land(sim):
    """Island 5 survey : under the island terrain the below-surface down ray hits a continuous sea floor; without a seen underside
    the column must stay land (seabed negative), only real decks become overhangs."""
    isles = _pier_isles()
    g = sim(FakeGame(isles, pos=(35.0, -4.2), bow=90.0), isles)
    g.floor_under_land = True
    m = boat2.build_island_model(g, 0, grid=None, save=False)
    f = m.fine
    ix, iz = f.idx(0.0, 0.0)
    assert not f.overhang[int(iz), int(ix)] and f.depth_at(0.0, 0.0, kind="bed") < 0.0
    assert f.depth_at(38.0, 0.0) == boat2.WALL_DEPTH and f.depth_at(38.0, 0.0, kind="bed") > 4.0
    cols = boat2.probe_columns(g, [(0.0, 0.0), (38.0, 0.0)], WY)
    assert cols[0][1] < 0.0 and cols[1][0] == boat2.WALL_DEPTH
