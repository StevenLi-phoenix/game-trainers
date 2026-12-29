"""Tests for bot/aim.py.  The 'game' below is an independent, deliberately naive re-implementation of the game's
integration (PhysX-style semi-implicit Euler with damping for rigidbodies; explicit Euler for ProjectileManager
projectiles) so the solver is checked against step-by-step simulation, not against its own formulas."""
import math
import os
import random
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
from bot import aim  # noqa: E402

DT = 0.01
G = 9.81


# ------------------------------------------------------------------ naive "game"
class FakeFish:
    """Free rigidbody: Item.SetDamp lerp -> FixedUpdate gravity -> damping -> move."""

    def __init__(self, pos, vel, drag=0.0, drag_now=None, max_speed=None, floor_y=None):
        self.p, self.v = list(pos), list(vel)
        self.default = drag
        self.d = drag if drag_now is None else drag_now
        self.max_speed = max_speed
        self.floor_y = floor_y

    def step(self):
        self.d = self.d + (self.default - self.d) * (5.0 * DT)            # Item.SetDamp
        self.v[1] -= G * DT                                               # gravity
        f = 1.0 / (1.0 + self.d * DT)                                     # linear damping
        self.v = [c * f for c in self.v]
        if self.max_speed:
            n = math.sqrt(sum(c * c for c in self.v))
            if n > self.max_speed:
                self.v = [c * self.max_speed / n for c in self.v]
        self.p = [a + b * DT for a, b in zip(self.p, self.v)]
        if self.floor_y is not None and self.p[1] <= self.floor_y:
            self.p[1] = self.floor_y
            self.v = [0.0, 0.0, 0.0]


class FakeBullet:
    """ProjectileManager: scan segment, pos += v*dt, v += down*g*dt."""

    def __init__(self, pos, vel, g):
        self.p, self.v, self.g = list(pos), list(vel), g

    def step(self):
        old = list(self.p)
        self.p = [a + b * DT for a, b in zip(self.p, self.v)]
        self.v[1] -= self.g * DT
        return old, list(self.p)          # the swept segment of this step


def seg_point_dist(a, b, c):
    ab = [y - x for x, y in zip(a, b)]
    ac = [y - x for x, y in zip(a, c)]
    L2 = sum(x * x for x in ab)
    u = 0.0 if L2 == 0 else max(0.0, min(1.0, sum(x * y for x, y in zip(ab, ac)) / L2))
    q = [x + u * y for x, y in zip(a, ab)]
    return math.sqrt(sum((y - x) ** 2 for x, y in zip(q, c)))


def shoot_and_measure(sol, target_fish_factory, speed, g, latency, window=8):
    """Run the fake game: fish observed at step 0, bullet spawned at step `latency/DT` from sol.muzzle along sol.dir.
    Returns the minimum distance between the bullet's swept segment and the fish over steps near the predicted hit."""
    fish = target_fish_factory()
    n_spawn = int(round(latency / DT))
    for _ in range(n_spawn):
        fish.step()
    vel = [c * speed for c in sol.dir]
    bullet = FakeBullet(sol.muzzle, vel, g)
    n_hit = int(round(sol.t_flight / DT))
    best = 1e9
    for k in range(1, n_hit + window + 1):
        fish.step()
        seg = bullet.step()
        if k >= n_hit - window:
            best = min(best, seg_point_dist(seg[0], seg[1], fish.p))
    return best


# ------------------------------------------------------------------ 1. camera conventions
def test_known_directions():
    assert aim.angles_to_dir(0, 0) == pytest.approx((0, 0, 1))
    assert aim.angles_to_dir(90, 0) == pytest.approx((1, 0, 0), abs=1e-12)
    assert aim.angles_to_dir(180, 0) == pytest.approx((0, 0, -1), abs=1e-12)
    # Unity: +pitch (euler X) looks DOWN
    assert aim.angles_to_dir(0, 30)[1] == pytest.approx(-0.5)
    assert aim.angles_to_dir(0, -90)[1] == pytest.approx(1.0)


def test_angle_roundtrip():
    rnd = random.Random(1)
    for _ in range(500):
        yaw, pitch = rnd.uniform(-179.9, 179.9), rnd.uniform(-89, 89)
        y2, p2 = aim.dir_to_angles(aim.angles_to_dir(yaw, pitch))
        assert aim.angle_diff(yaw, y2) == pytest.approx(0, abs=1e-9)
        assert p2 == pytest.approx(pitch, abs=1e-9)


def test_angle_diff_wraps():
    assert aim.angle_diff(350, 10) == pytest.approx(20)
    assert aim.angle_diff(10, 350) == pytest.approx(-20)
    assert aim.angle_diff(0, 180) == pytest.approx(180)
    assert aim.angle_diff(-170, 170) == pytest.approx(-20)
    assert aim.angle_diff(720 + 5, 3) == pytest.approx(-2)


def test_camera_basis_orthonormal_left_handed():
    r, u, f = aim.camera_basis(33, -20)
    assert aim._dot(r, u) == pytest.approx(0, abs=1e-12)
    assert aim._dot(r, f) == pytest.approx(0, abs=1e-12)
    assert aim._norm(u) == pytest.approx(1)
    assert aim._cross(r, u) == pytest.approx(f)            # Unity: right x up = forward
    assert aim.camera_basis(0, 0)[0] == pytest.approx((1, 0, 0))
    assert aim.camera_basis(90, 0)[0] == pytest.approx((0, 0, -1), abs=1e-12)


def test_mouse_accumulator_roundtrip():
    dpc = aim.deg_per_count(1.0)
    assert dpc == pytest.approx(0.025)
    acc = aim.MouseAccumulator(dpc)
    tot_x = tot_y = 0
    for _ in range(100):                                    # 100 frames of 0.0123 deg yaw, -0.0077 deg pitch
        dx, dy = acc.counts(0.0123, -0.0077)
        tot_x += dx
        tot_y += dy
    assert tot_x * dpc == pytest.approx(100 * 0.0123, abs=dpc)
    assert tot_y * dpc == pytest.approx(-100 * 0.0077, abs=dpc)
    # ADS zoom scales sensitivity
    assert aim.deg_per_count(1.0, 30, 90) == pytest.approx(0.025 / 3)


# ------------------------------------------------------------------ 2. weapons
def test_bow_curve_endpoints_and_monotone():
    assert aim.bow_speed(0.0) == pytest.approx(5.0)
    assert aim.bow_speed(1.0) == pytest.approx(50.0)
    prev = -1
    for i in range(101):
        s = aim.bow_speed(i / 100)
        assert s >= prev
        prev = s
    assert aim.bow_charge_time(2.0) == pytest.approx(0.5)
    assert aim.bow_damage(250, 1.0) == 250


def test_weapon_table_sanity():
    for name, w in aim.WEAPONS.items():
        assert w.speed > 0 and w.interval > 0 and w.mag >= 1 and len(w.damage) >= 11, name
    assert aim.WEAPONS["bow"].gravity == 20.0
    assert all(w.gravity == 0.0 for k, w in aim.WEAPONS.items() if k != "bow")


# ------------------------------------------------------------------ 3. prediction + intercept
def test_projectile_closed_form_matches_stepping():
    m, v, g = (1.0, 2.0, 3.0), (10.0, 20.0, -5.0), 20.0
    steps = aim.simulate_projectile(m, v, g, 150)
    b = FakeBullet(m, v, g)
    for n in range(1, 151):
        b.step()
        assert b.p == pytest.approx(steps[n])
        assert aim.projectile_position(m, v, g, n * DT) == pytest.approx(steps[n], abs=1e-9)


def test_trajectory_matches_fake_game_with_drag_relax():
    fish = FakeFish((0, 5, 10), (4, 12, -3), drag=0.0, drag_now=10.0)
    tgt = aim.Target(pos=(0, 5, 10), vel=(4, 12, -3), drag=0.0, drag_now=10.0)
    tr = aim.Trajectory(tgt, 3.0, DT)
    for k in range(1, 300):
        fish.step()
        assert tr.points[k] == pytest.approx(tuple(fish.p), abs=1e-9)
    assert tr.at(1.234) == pytest.approx(
        tuple(a + (b - a) * 0.4 for a, b in zip(tr.points[123], tr.points[124])), abs=1e-9)


def test_floor_clamp():
    tgt = aim.Target(pos=(0, 3, 0), vel=(1, 5, 0), floor_y=0.0)
    tr = aim.Trajectory(tgt, 4.0, DT)
    assert tr.t_land is not None and 1.0 < tr.t_land < 2.0
    assert tr.at(3.5)[1] == 0.0 and tr.at(3.5)[0] == pytest.approx(tr.at(tr.t_land)[0])


def _linear_closed_form(D, V, s):
    a = aim._dot(V, V) - s * s
    b = 2 * aim._dot(D, V)
    c = aim._dot(D, D)
    if abs(a) < 1e-12:
        return -c / b
    disc = b * b - 4 * a * c
    r = [(-b - math.sqrt(disc)) / (2 * a), (-b + math.sqrt(disc)) / (2 * a)]
    r = [x for x in r if x > 0]
    return min(r)


def test_solver_matches_closed_form_for_linear_target():
    m = (0.0, 1.7, 0.0)
    for pos, vel, s in [((30, 2, 40), (5, 0, -3), 350.0), ((-20, 8, 60), (-9, 4, 2), 900.0), ((10, 1, 15), (2, 0, 7), 100.0)]:
        tgt = aim.Target(pos=pos, vel=vel, mode="linear")
        sol = aim.solve_intercept(m, tgt, s)
        D = tuple(p - q for p, q in zip(pos, m))
        t = _linear_closed_form(D, vel, s)
        assert sol.t_flight == pytest.approx(t, rel=1e-3, abs=2e-3)
        hit = tuple(p + v * t for p, v in zip(pos, vel))
        assert aim.angular_separation(sol.dir, tuple(h - q for h, q in zip(hit, m))) < 0.05


@pytest.mark.parametrize("weapon", ["pistol", "assault_rifle", "smg", "sniper_rifle"])
@pytest.mark.parametrize("latency", [0.0, 0.12])
def test_bullet_hits_launched_fish(weapon, latency):
    cam = (0.0, 1.7, 0.0)
    pos, vel = (10.0, 2.0, 25.0), (2.0, 16.0, 5.0)           # fish thrown out of the water
    tgt = aim.launched_fish(pos, vel, radius=0.3)
    sol = aim.solve_for_weapon(cam, tgt, weapon, latency=latency)
    assert sol is not None
    spec = aim.WEAPONS[weapon]
    off = (0, 0, spec.model_forward_len) if spec.scoped_origin else (0, 0, 0)
    best = shoot_and_measure(sol, lambda: FakeFish(pos, vel, max_speed=150.0), spec.speed, 0.0, latency)
    assert best < 0.25, (weapon, best)
    # the angles we would feed the mouse reproduce the direction
    assert aim.angular_separation(aim.angles_to_dir(sol.yaw, sol.pitch), sol.dir) < 1e-6
    assert off is not None


def test_bullet_hits_fish_with_drag_just_released():
    cam = (0.0, 1.7, 0.0)
    pos, vel = (-6.0, 1.0, 30.0), (-1.0, 22.0, 3.0)
    tgt = aim.launched_fish(pos, vel, just_released=True)    # damping 10 relaxing to 0 at 5/s
    sol = aim.solve_aim(cam, tgt, 350.0, 0.0, latency=0.05)
    assert sol is not None
    best = shoot_and_measure(sol, lambda: FakeFish(pos, vel, drag=0.0, drag_now=10.0, max_speed=150.0), 350.0, 0.0, 0.05)
    assert best < 0.25


def test_bullet_hits_fish_with_nonzero_steady_drag():
    cam = (0.0, 1.7, 0.0)
    pos, vel = (5.0, 3.0, 20.0), (0.0, 12.0, 8.0)
    tgt = aim.Target(pos=pos, vel=vel, drag=0.4)
    sol = aim.solve_aim(cam, tgt, 900.0, 0.0)
    best = shoot_and_measure(sol, lambda: FakeFish(pos, vel, drag=0.4), 900.0, 0.0, 0.0)
    assert best < 0.25


def test_arrow_hits_stationary_target_both_arcs():
    cam = (0.0, 1.7, 0.0)
    tgt = aim.Target(pos=(15.0, 6.0, 60.0), mode="linear", radius=0.3)
    speed, g = aim.weapon_projectile(aim.WEAPONS["bow"], 1.0)
    assert (speed, g) == (pytest.approx(50.0), 20.0)
    lo = aim.solve_intercept(cam, tgt, speed, g, prefer="low")
    hi = aim.solve_intercept(cam, tgt, speed, g, prefer="high")
    assert lo is not None and hi is not None
    assert lo.t_flight < hi.t_flight and lo.pitch > hi.pitch      # high arc looks up more (more negative pitch)
    for sol in (lo, hi):
        pts = aim.simulate_projectile(sol.muzzle, tuple(c * speed for c in sol.dir), g, int(sol.t_flight / DT) + 3)
        k = int(round(sol.t_flight / DT))
        err = min(seg_point_dist(pts[i], pts[i + 1], tgt.pos) for i in range(max(0, k - 2), min(len(pts) - 1, k + 3)))
        assert err < 0.05, err                                      # swept-segment miss distance (<5 cm)


def test_arrow_hits_launched_fish():
    cam = (0.0, 1.7, 0.0)
    pos, vel = (-4.0, 2.0, 22.0), (3.0, 13.0, 4.0)
    tgt = aim.launched_fish(pos, vel)
    sol = aim.solve_for_weapon(cam, tgt, "bow", charge=1.0, latency=0.1)
    assert sol is not None and sol.gravity == 20.0
    best = shoot_and_measure(sol, lambda: FakeFish(pos, vel, max_speed=150.0), 50.0, 20.0, 0.1)
    assert best < 0.25


def test_muzzle_offset_fixed_point():
    cam = (0.0, 1.7, 0.0)
    off = (0.25, -0.2, 0.6)
    pos, vel = (12.0, 3.0, 30.0), (-1.0, 9.0, 4.0)
    tgt = aim.launched_fish(pos, vel)
    sol = aim.solve_aim(cam, tgt, 350.0, 0.0, muzzle_offset_cam=off, latency=0.05)
    assert sol is not None
    expect = tuple(c + o for c, o in zip(cam, aim.cam_local_to_world(sol.yaw, sol.pitch, off)))
    assert sol.muzzle == pytest.approx(expect, abs=1e-4)
    assert sol.muzzle != pytest.approx(cam, abs=0.05)
    best = shoot_and_measure(sol, lambda: FakeFish(pos, vel, max_speed=150.0), 350.0, 0.0, 0.05)
    assert best < 0.25


def test_hitscan_mode_aims_at_latency_position():
    cam = (0.0, 1.7, 0.0)
    tgt = aim.Target(pos=(0.0, 1.7, 20.0), vel=(5.0, 0.0, 0.0), mode="linear")
    sol = aim.solve_intercept(cam, tgt, None, latency=0.2)
    assert sol.impact == pytest.approx((1.0, 1.7, 20.0))
    assert sol.yaw == pytest.approx(math.degrees(math.atan2(1.0, 20.0)))
    assert aim.solve_intercept(cam, tgt, float("inf"), latency=0.0).yaw == pytest.approx(0.0)


def test_no_solution_cases():
    cam = (0.0, 1.7, 0.0)
    # target outruns the projectile
    fast = aim.Target(pos=(0, 1.7, 30), vel=(0, 0, 400), mode="linear")
    assert aim.solve_intercept(cam, fast, 350.0) is None
    # beyond arrow range (v^2/g ~ 125 m)
    far = aim.Target(pos=(0, 1.7, 200), mode="linear")
    assert aim.solve_intercept(cam, far, 50.0, 20.0) is None
    # beyond the 400 m cull
    very_far = aim.Target(pos=(0, 1.7, 450), mode="linear")
    assert aim.solve_intercept(cam, very_far, 1000.0) is None
    # target below the water kill plane
    under = aim.Target(pos=(0, -4.0, 20), mode="linear")
    assert aim.solve_intercept(cam, under, 350.0, water_y=0.0) is None
    assert aim.solve_intercept(cam, under, 350.0, water_y=None) is not None
    # fish already fell back below the surface before the bullet can get there
    dive = aim.Target(pos=(0, 1.0, 30), vel=(0, 0, 0), mode="ballistic", floor_y=-5.0)
    assert aim.solve_intercept(cam, dive, 350.0, 0.0, water_y=0.0, latency=0.0) is not None
    assert aim.solve_intercept(cam, dive, 350.0, 0.0, water_y=0.0, latency=1.5) is None


def test_hit_tolerance_scales_with_range():
    near = aim.hit_tolerance_deg(5, 0.3)
    far = aim.hit_tolerance_deg(50, 0.3)
    assert near > far > 0
    assert far == pytest.approx(math.degrees(math.atan(0.3 / 50)))


# ------------------------------------------------------------------ 4. melee
def test_melee_reach_and_tolerance():
    cam = (0.0, 1.7, 0.0)
    ok = aim.melee_check(cam, (0.0, 1.7, 1.0), 0.3, "knife")
    assert ok.hittable and ok.yaw == pytest.approx(0.0) and ok.pitch == pytest.approx(0.0)
    assert ok.tolerance_deg > 20
    edge = aim.melee_check(cam, (0.0, 1.7, 2.25), 0.3, "knife")        # 1.5 + 0.5 + 0.3 = 2.3 max
    assert edge.hittable and 0 < edge.tolerance_deg < 10
    far = aim.melee_check(cam, (0.0, 1.7, 2.35), 0.3, "knife")
    assert not far.hittable and far.tolerance_deg == 0
    # target above: pitch is negative (looking up)
    up = aim.melee_check(cam, (0.0, 2.7, 1.0), 0.3, "knife")
    assert up.hittable and up.pitch < 0
    # tolerance shrinks with distance
    assert aim.melee_check(cam, (0, 1.7, 1.0), 0.3).tolerance_deg > aim.melee_check(cam, (0, 1.7, 2.0), 0.3).tolerance_deg
    # sweeping geometry check: aiming at the reported edge of the tolerance still hits, just outside misses
    t = aim.melee_check(cam, (0.0, 1.7, 2.0), 0.3)
    for sgn, expect in ((0.98, True), (1.05, False)):
        d = aim.angles_to_dir(sgn * t.tolerance_deg, 0.0)
        assert aim._sweep_hits(cam, d, (0.0, 1.7, 2.0), 1.5, 0.8) == expect


def test_melee_timing():
    k = aim.MELEE["knife"]
    assert aim.melee_cycle_time(k) == pytest.approx(0.2 + 0.4 / 3.0)
    assert aim.melee_check((0, 0, 0), (0, 0, 1.0), 0.3, k).swing_time == pytest.approx(0.2)
    assert aim.melee_cycle_time(aim.MELEE["brass_knuckles"]) == pytest.approx(0.1)


# ------------------------------------------------------------------ 5. rod
def test_rod_timing_and_ballistics():
    assert aim.rod_charge_time(1.0) == pytest.approx(1.0 / 1.5)
    assert aim.rod_release_delay(1.0) == pytest.approx(0.625 / 5.0)
    p = aim.pitch_for_cast_range(20.0, 25.0, 1.5)
    assert p is not None and p < 0                                   # throw upward
    v = tuple(20.0 * c for c in aim.angles_to_dir(0.0, p))
    t, pos = aim.ballistic_landing((0.0, 1.5, 0.0), v, 0.0)
    assert pos[2] == pytest.approx(25.0, abs=0.35)
    assert aim.pitch_for_cast_range(10.0, 100.0) is None


def test_negative_control_no_lead_misses():
    """Sanity: aiming straight at the observed position (no lead / no drop) must NOT hit, so the other tests are meaningful."""
    cam = (0.0, 1.7, 0.0)
    pos, vel = (10.0, 2.0, 25.0), (2.0, 16.0, 5.0)
    d = aim._unit(tuple(p - c for p, c in zip(pos, cam)))
    bad = aim.AimSolution(d, *aim.dir_to_angles(d), 0.08, 0.08, pos, cam, 350.0, 0.0, 1.0)
    assert shoot_and_measure(bad, lambda: FakeFish(pos, vel), 350.0, 0.0, 0.0) > 1.0


def test_solver_speed():
    import time
    cam = (0.0, 1.7, 0.0)
    tgt = aim.launched_fish((10.0, 2.0, 25.0), (2.0, 16.0, 5.0))
    t0 = time.perf_counter()
    for _ in range(20):
        assert aim.solve_for_weapon(cam, tgt, "bow", latency=0.1, muzzle_offset_cam=(0.2, -0.2, 0.5)) is not None
    assert (time.perf_counter() - t0) / 20 < 0.05
