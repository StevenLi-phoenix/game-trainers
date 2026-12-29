"""aim.py -- aimbot / ballistics math for "How to Fish" (pure Python, no game access).

Ground truth: decompiled Assembly-CSharp + serialized prefabs (see docs/notes.md for citations).

CONVENTIONS (Unity, left-handed, Y up)
    * Angles are Unity *euler* degrees exactly as PlayerCamera.cs stores them (_rot.y = yaw, _rot.x = pitch):
        yaw   0 -> +Z, 90 -> +X (turning right = yaw increases)
        pitch 0 -> horizontal, **+ = looking DOWN**, - = looking UP, clamped to [-90, 90]
        forward = (cos p * sin y, -sin p, cos p * cos y)           (PlayerCamera.cs:412-425)
    * Positions are world metres, velocities m/s, times seconds.
    * Mouse: SendInput-style relative counts, dx > 0 = right = yaw+, dy > 0 = down = pitch+ (PlayerCamera.cs:268).
      deg/count = Sensitivity * (curFov/origFov) * 0.025 (Sensitivity = PlayerPrefs "Sensitivity", default 1).

PHYSICS FACTS USED (all UNVERIFIED-at-runtime unless noted; verify with the in-game mod)
    * Time.fixedDeltaTime = 0.01 s (TimeManager asset 'Fixed Timestep' = 1411199/141120000 s), NOT 0.02.
      Read Time.fixedDeltaTime at runtime and pass dt= if different.
    * Physics.gravity = (0, -9.81, 0) (PhysicsManager asset).
    * Fish rigidbodies: mass 1, useGravity, linearDamping 0 in air (Item.SetDamp lerps current -> default at 5/s,
      Item.cs:566-581); while hooked on a rod damping is 1 (speed<=5) or 10 (Item.cs:512-526).
      Max speed clamp: alive creature 150 m/s, dead 20 m/s (RigidbodySync.cs:860-872, GameInfo asset).
    * Projectiles (bullets AND arrows) are NOT rigidbodies: ProjectileManager.FixedUpdate does
        SphereCast(pos, r=0.05, vel, |vel|*dt); pos += vel*dt; vel += down*GravityForce*dt   (explicit Euler,
      position first).  No drag.  GravityForce: 0 for every gun, 20 for arrows.  Removed beyond 400 m from the
      shooter or when y <= WaterHeight-1 (ProjectileManager.cs:283-336).
    * No weapon is hit-scan (every ProjectileType.IsHitScan == 0); the sniper is just 1000 m/s.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from bot import vec

Vec3 = Tuple[float, float, float]

# --------------------------------------------------------------------------- constants
FIXED_DT = 0.01            # TimeManager "Fixed Timestep" (see module docstring)
GRAVITY = 9.81             # Physics.gravity.y magnitude
MAX_PROJECTILE_RANGE = 400.0   # ProjectileManager._maxProjectileRange
WATER_KILL_BELOW = 1.0     # projectile removed when y <= WaterHeight - 1 (ProjectileManager.cs:299)
DEG_PER_COUNT_BASE = 0.025     # PlayerCamera.cs:268
HEADSHOT_MULTI = 1.5       # GameInfo._headShotDamageMulti; ranged hit with local z > Creature.HeadPos (Creature.cs:287)
ALIVE_CREATURE_MAX_SPEED = 150.0   # GameInfo._maxAliveCreatureVel
DEAD_ITEM_MAX_SPEED = 20.0         # GameInfo._maxItemVel (dead creatures/items)


# --------------------------------------------------------------------------- tiny vector helpers
# (shared implementations live in bot/vec.py; the private names are kept because tests and sim.py use them)
_add, _sub, _mul, _dot, _cross, _dist = vec.add, vec.sub, vec.mul, vec.dot, vec.cross, vec.dist
_norm = vec.length          # magnitude


def _unit(a: Vec3) -> Vec3:
    """Unit vector; unlike vec.norm this RAISES on a zero-length vector."""
    if vec.length(a) < 1e-12:
        raise ValueError("zero-length vector")
    return vec.norm(a)


# --------------------------------------------------------------------------- 1. camera conventions
def angles_to_dir(yaw: float, pitch: float) -> Vec3:
    """Unity euler (yaw=Y, pitch=X, degrees; +pitch = look down) -> unit forward vector."""
    y, p = math.radians(yaw), math.radians(pitch)
    cp = math.cos(p)
    return (cp * math.sin(y), -math.sin(p), cp * math.cos(y))


def dir_to_angles(v: Vec3, yaw_hint: float = 0.0) -> Tuple[float, float]:
    """Direction vector -> (yaw, pitch) in the game's euler convention. yaw in (-180, 180].
    At the poles (looking straight up/down) yaw is undefined and `yaw_hint` is returned."""
    n = _norm(v)
    if n < 1e-12:
        raise ValueError("zero-length direction")
    x, y, z = v[0] / n, v[1] / n, v[2] / n
    pitch = math.degrees(math.asin(max(-1.0, min(1.0, -y))))
    if math.hypot(x, z) < 1e-9:
        return yaw_hint, pitch
    return math.degrees(math.atan2(x, z)), pitch


def angle_diff(a: float, b: float) -> float:
    """Shortest signed difference b - a in degrees, in (-180, 180] (== Mathf.DeltaAngle(a, b))."""
    d = (b - a) % 360.0
    if d > 180.0:
        d -= 360.0
    elif d == -180.0:
        d = 180.0
    return d


def camera_basis(yaw: float, pitch: float) -> Tuple[Vec3, Vec3, Vec3]:
    """(right, up, forward) of the camera for roll == 0 (game tilt of ~1 deg ignored)."""
    f = angles_to_dir(yaw, pitch)
    y = math.radians(yaw)
    right = (math.cos(y), 0.0, -math.sin(y))
    up = _cross(f, right)
    return right, up, f


def cam_local_to_world(yaw: float, pitch: float, offset: Vec3) -> Vec3:
    """Rotate a camera-space offset (right, up, forward) into world axes."""
    r, u, f = camera_basis(yaw, pitch)
    return (
        r[0] * offset[0] + u[0] * offset[1] + f[0] * offset[2],
        r[1] * offset[0] + u[1] * offset[1] + f[1] * offset[2],
        r[2] * offset[0] + u[2] * offset[1] + f[2] * offset[2],
    )


def aim_error(cur_yaw: float, cur_pitch: float, want_yaw: float, want_pitch: float) -> Tuple[float, float]:
    """(d_yaw, d_pitch) degrees to turn from the current look angles to the wanted ones."""
    return angle_diff(cur_yaw, want_yaw), want_pitch - cur_pitch


def angular_separation(d1: Vec3, d2: Vec3) -> float:
    """Angle in degrees between two directions."""
    c = _dot(_unit(d1), _unit(d2))
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def deg_per_count(sensitivity: float = 1.0, cur_fov: Optional[float] = None, orig_fov: Optional[float] = None) -> float:
    """Degrees of rotation per raw mouse count (PlayerCamera.cs:268; SensMulti = curFov/origFov, cs:475).
    UNVERIFIED: whether PlayerLook has extra input processors / mouse acceleration (Unity uses raw input)."""
    multi = (cur_fov / orig_fov) if (cur_fov and orig_fov) else 1.0
    return sensitivity * multi * DEG_PER_COUNT_BASE


class MouseAccumulator:
    """Turns wanted rotation (degrees) into integer SendInput counts, carrying the sub-count remainder."""

    def __init__(self, dpc: float):
        self.dpc = dpc
        self._rx = 0.0
        self._ry = 0.0

    def counts(self, d_yaw: float, d_pitch: float) -> Tuple[int, int]:
        self._rx += d_yaw / self.dpc
        self._ry += d_pitch / self.dpc
        dx, dy = int(round(self._rx)), int(round(self._ry))
        self._rx -= dx
        self._ry -= dy
        return dx, dy


# --------------------------------------------------------------------------- 2. weapon table
@dataclass(frozen=True)
class WeaponSpec:
    name: str
    kind: str                  # 'gun' | 'bow'
    speed: float               # muzzle speed m/s (bow: speed at full charge)
    gravity: float             # projectile GravityForce (m/s^2, applied downward)
    spread_deg: float          # max random cone (deg) per pellet (Weapon.cs:475-481)
    pellets: int
    interval: float            # _timeBetweenShots (s)
    full_auto: bool
    mag: int
    mag_ext: int
    reload_s: float            # Reload anim length (max keyframe time of the clip; approx, UNVERIFIED anim speed)
    reload_last_s: float       # ReloadLast (empty-mag) anim length
    damage: Tuple[int, ...]    # per bullet-upgrade level (Attachments._bulletUpgrades), per pellet
    scoped_origin: bool = False   # sniper ADS>0.9: bullet starts at cam + cam.forward*model_forward_len, exact cam dir
    model_forward_len: float = 0.0
    projectile_radius: float = 0.05
    ammo_type_id: int = 0      # ProjectileManager type: 0 bullet, 3/4/5 arrow (default/suppressed/compensated)


WEAPONS: Dict[str, WeaponSpec] = {
    "assault_rifle": WeaponSpec(
        "Assault Rifle", "gun", 900.0, 0.0, 0.0, 1, 0.07, True, 30, 40, 1.717, 2.3,
        (40, 45, 50, 55, 60, 65, 70, 75, 80, 85, 90, 95, 100), False, 0.09),
    "sniper_rifle": WeaponSpec(
        "Sniper Rifle", "gun", 1000.0, 0.0, 0.0, 1, 1.0, False, 5, 8, 1.233, 1.817,
        (200, 210, 220, 230, 240, 250, 260, 270, 280, 300, 350, 400, 500), True, 0.8),
    "shotgun": WeaponSpec(
        "Shotgun", "gun", 100.0, 0.0, 6.0, 25, 0.22, False, 2, 2, 1.917, 1.833,
        (3, 4, 5, 6, 7, 8, 9, 11, 13, 15, 20, 24, 28), False, 0.09),
    "pistol": WeaponSpec(
        "Pistol", "gun", 350.0, 0.0, 0.0, 1, 0.15, False, 10, 17, 1.583, 2.25,
        (25, 28, 30, 33, 35, 40, 45, 50, 55, 60, 100, 130, 160), False, 0.17),
    "smg": WeaponSpec(
        "SMG", "gun", 350.0, 0.0, 0.0, 1, 0.05, True, 30, 40, 1.25, 1.833,
        (24, 25, 26, 27, 28, 29, 30, 32, 35, 36, 45, 60, 70), False, 0.09),
    "bow": WeaponSpec(
        "Bow", "bow", 50.0, 20.0, 0.0, 1, 1.0, False, 1, 1, 0.483, 0.483,
        (250, 275, 300, 325, 350, 375, 400, 425, 450, 475, 500), False, 0.8, 0.05, 3),
}

BOW_QUIVER_CHARGE_SPEED = (1.0, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0)   # Attachments._quiverUpgrades[].chargeSpeed
BOW_CHARGE_DURATION = 1.0                                         # Bow._chargeDuration (s) at chargeSpeed 1

# Bow._projectileSpeedCurve: Hermite keys (t, value, inSlope, outSlope) = (0, .1, .2447, .2447), (1, 1, 1.9993, 1.9993)
_BOW_K0 = (0.1, 0.24467097222805023)
_BOW_K1 = (1.0, 1.9993109703063965)


def _hermite01(t: float, p0: float, m0: float, p1: float, m1: float) -> float:
    t2, t3 = t * t, t * t * t
    return (2 * t3 - 3 * t2 + 1) * p0 + (t3 - 2 * t2 + t) * m0 + (-2 * t3 + 3 * t2) * p1 + (t3 - t2) * m1


def bow_speed_mult(charge: float) -> float:
    """Bow.GetChargeMultiplier(): speed AND damage multiplier for charge in [0, 1] (Bow.cs:111-115)."""
    c = min(1.0, max(0.0, charge))
    return max(0.0, _hermite01(c, _BOW_K0[0], _BOW_K0[1], _BOW_K1[0], _BOW_K1[1]))


def bow_speed(charge: float, base: float = 50.0) -> float:
    return base * bow_speed_mult(charge)


def bow_damage(base_damage: int, charge: float) -> int:
    return int(math.floor(base_damage * bow_speed_mult(charge) + 0.5))


def bow_charge_time(quiver_charge_speed: float = 1.0, charge: float = 1.0) -> float:
    """Seconds of holding LMB to reach `charge` (Bow.cs:178: charge += dt*chargeSpeed/_chargeDuration)."""
    return charge * BOW_CHARGE_DURATION / max(1e-6, quiver_charge_speed)


def weapon_projectile(spec: WeaponSpec, charge: float = 1.0) -> Tuple[float, float]:
    """(muzzle speed, gravity) for a weapon; bow speed depends on charge."""
    if spec.kind == "bow":
        return bow_speed(charge, spec.speed), spec.gravity
    return spec.speed, spec.gravity


# --------------------------------------------------------------------------- 3. target prediction
@dataclass
class Target:
    """Something to hit.  mode='ballistic' mirrors a free Unity rigidbody (launched fish);
    mode='linear' is constant-velocity extrapolation (swimming / flopping / walking things)."""
    pos: Vec3
    vel: Vec3 = (0.0, 0.0, 0.0)
    mode: str = "ballistic"
    gravity: float = GRAVITY          # world gravity magnitude
    gravity_scale: float = 1.0        # 0 if rigidbody.useGravity is off
    drag: float = 0.0                 # steady-state Rigidbody.linearDamping (fish: 0)
    drag_now: Optional[float] = None  # current damping if it differs (e.g. 1/10 right after leaving the rod)
    drag_relax: float = 5.0           # Item.SetDamp lerp speed toward `drag` (1/s)
    max_speed: Optional[float] = None  # rigidbody.maxLinearVelocity (alive 150, dead 20)
    floor_y: Optional[float] = None   # stop (inelastically) when y <= floor_y (ground / water surface)
    aim_offset: Vec3 = (0.0, 0.0, 0.0)  # world offset from `pos` to the point to hit (e.g. centre of mass)
    radius: float = 0.3               # approximate hit radius (m)
    damping_mode: str = "implicit"    # 'implicit': v/=(1+d*dt)   'linear': v*=max(0,1-d*dt)


def launched_fish(pos: Vec3, vel: Vec3, *, just_released: bool = False, dead: bool = False,
                  floor_y: Optional[float] = None, radius: float = 0.3) -> Target:
    """Convenience: a fish flying free after being yanked/released from the rod."""
    return Target(pos=pos, vel=vel, mode="ballistic", drag=0.0,
                  drag_now=(10.0 if _norm(vel) > 5.0 else 1.0) if just_released else None,
                  max_speed=DEAD_ITEM_MAX_SPEED if dead else ALIVE_CREATURE_MAX_SPEED,
                  floor_y=floor_y, radius=radius)


def step_rigidbody(p: Vec3, v: Vec3, dt: float, g: float, damping: float, mode: str = "implicit",
                   max_speed: Optional[float] = None) -> Tuple[Vec3, Vec3]:
    """One PhysX-like step: v += g*dt; v *= damping factor; clamp speed; p += v*dt (semi-implicit Euler)."""
    vy = v[1] - g * dt
    f = 1.0 / (1.0 + damping * dt) if mode == "implicit" else max(0.0, 1.0 - damping * dt)
    v2 = (v[0] * f, vy * f, v[2] * f)
    if max_speed is not None:
        n = _norm(v2)
        if n > max_speed:
            v2 = _mul(v2, max_speed / n)
    return _add(p, _mul(v2, dt)), v2


class Trajectory:
    """Sampled future path of a Target at the physics step dt (sample k = state after k steps)."""

    def __init__(self, target: Target, horizon: float, dt: float = FIXED_DT):
        self.dt = dt
        n = max(1, int(math.ceil(horizon / dt)) + 2)
        p, v = target.pos, target.vel
        damp = target.drag if target.drag_now is None else target.drag_now
        g = target.gravity * target.gravity_scale
        off = target.aim_offset
        self.points: List[Vec3] = [_add(p, off)]
        self.vels: List[Vec3] = [v]
        self.t_land: Optional[float] = None
        landed = False
        for k in range(n):
            if not landed:
                if target.mode == "ballistic":
                    damp += (target.drag - damp) * min(1.0, target.drag_relax * dt)   # Item.SetDamp (Item.cs:579)
                    p, v = step_rigidbody(p, v, dt, g, damp, target.damping_mode, target.max_speed)
                else:
                    p = _add(p, _mul(v, dt))
                if target.floor_y is not None and p[1] <= target.floor_y:
                    p = (p[0], target.floor_y, p[2])
                    v = (0.0, 0.0, 0.0)
                    landed = True
                    self.t_land = (k + 1) * dt
            self.points.append(_add(p, off))
            self.vels.append(v)

    @property
    def t_end(self) -> float:
        return (len(self.points) - 1) * self.dt

    def at(self, t: float) -> Vec3:
        """Position at time t after the observation (linear interpolation between physics steps)."""
        if t <= 0:
            return self.points[0]
        x = t / self.dt
        i = int(x)
        if i >= len(self.points) - 1:
            return self.points[-1]
        a = x - i
        p0, p1 = self.points[i], self.points[i + 1]
        return (p0[0] + (p1[0] - p0[0]) * a, p0[1] + (p1[1] - p0[1]) * a, p0[2] + (p1[2] - p0[2]) * a)


def predict_position(target: Target, t: float, dt: float = FIXED_DT) -> Vec3:
    """Where the aim point of `target` will be `t` seconds after the observation."""
    return Trajectory(target, t, dt).at(t)


def projectile_position(muzzle: Vec3, vel0: Vec3, gravity: float, t: float, dt: float = FIXED_DT) -> Vec3:
    """Closed form of ProjectileManager's explicit Euler (pos += v*dt; v += down*g*dt) after t = n*dt:
    p = M + v0*t - ŷ * g/2 * t*(t - dt).   (continuous extension for non-integer n)"""
    drop = 0.5 * gravity * max(0.0, t * (t - dt))
    return (muzzle[0] + vel0[0] * t, muzzle[1] + vel0[1] * t - drop, muzzle[2] + vel0[2] * t)


def simulate_projectile(muzzle: Vec3, vel0: Vec3, gravity: float, steps: int, dt: float = FIXED_DT) -> List[Vec3]:
    """Step-by-step game integration (ProjectileManager.UpdateProjectilePos). Returns positions after 0..steps steps."""
    p, v = muzzle, vel0
    out = [p]
    for _ in range(steps):
        p = _add(p, _mul(v, dt))
        v = (v[0], v[1] - gravity * dt, v[2])
        out.append(p)
    return out


@dataclass
class AimSolution:
    dir: Vec3                 # unit launch direction (== camera forward if the muzzle is aligned with the camera)
    yaw: float                # degrees, game convention
    pitch: float              # degrees, game convention (+ = down)
    t_flight: float           # projectile flight time (s) from the moment it is spawned
    t_total: float            # latency + t_flight: time from observation to impact
    impact: Vec3              # predicted aim-point position at impact
    muzzle: Vec3              # muzzle position the solution assumes
    speed: float
    gravity: float
    hit_tolerance_deg: float  # angular error that still hits a sphere of target.radius at that range


def hit_tolerance_deg(distance: float, radius: float) -> float:
    return math.degrees(math.atan2(radius, max(distance, 1e-6)))


def solve_intercept(
    muzzle: Vec3,
    target: Target,
    speed: Optional[float],
    gravity: float = 0.0,
    *,
    dt: float = FIXED_DT,
    latency: float = 0.0,
    t_max: Optional[float] = None,
    prefer: str = "low",
    water_y: Optional[float] = None,
    owner_pos: Optional[Vec3] = None,
    max_range: float = MAX_PROJECTILE_RANGE,
    shooter_vel: Vec3 = (0.0, 0.0, 0.0),
    scan_step: float = 0.005,
    yaw_hint: float = 0.0,
) -> Optional[AimSolution]:
    """Find the launch direction that makes a projectile fired from `muzzle` meet `target`.

    speed        muzzle speed m/s; None/inf/<=0 => hit-scan (aim at the target `latency` seconds ahead).
    gravity      projectile gravity (0 for bullets, 20 for arrows).
    latency      seconds between the state observation and the shot actually leaving the barrel
                 (screen capture + inference + mouse-move + input-to-fire latency).  Target and muzzle are
                 advanced by it.
    prefer       'low' = earliest intercept (flat arc), 'high' = lobbed arc (only when gravity > 0).
    water_y      WaterManager.WaterHeight: reject intercepts at y <= water_y - 1 (projectile is deleted there).
    owner_pos    shooter position for the 400 m range cull (defaults to muzzle).
    Returns None if no intercept exists (too fast/far/high, behind range cull...)."""
    M = _add(muzzle, _mul(shooter_vel, latency))
    own = owner_pos if owner_pos is not None else muzzle
    hitscan = speed is None or speed <= 0 or math.isinf(speed)
    if t_max is None:
        t_max = 8.0 if hitscan else min(8.0, max_range / speed)
    traj = Trajectory(target, latency + t_max + 2 * dt, dt)

    def reject(point: Vec3) -> bool:
        if water_y is not None and point[1] <= water_y - WATER_KILL_BELOW:
            return True
        return _dist(point, own) > max_range

    if hitscan:
        T = traj.at(latency)
        if reject(T):
            return None
        d = _sub(T, M)
        if _norm(d) < 1e-9:
            return None
        yaw, pitch = dir_to_angles(d, yaw_hint)
        return AimSolution(_unit(d), yaw, pitch, 0.0, latency, T, M, float("inf"), 0.0,
                           hit_tolerance_deg(_norm(d), target.radius))

    def w(t: float) -> Vec3:
        T = traj.at(latency + t)
        lift = 0.5 * gravity * max(0.0, t * (t - dt))
        return (T[0] - M[0], T[1] - M[1] + lift, T[2] - M[2])

    def f(t: float) -> float:
        return _norm(w(t)) - speed * t

    # scan for sign changes of f(t) = |w(t)| - speed*t
    t_lo = 1e-4
    prev_t, prev_f = t_lo, f(t_lo)
    roots: List[Tuple[float, str]] = []
    if prev_f <= 0.0:
        roots.append((t_lo, "down"))
    t = t_lo
    n_steps = int(t_max / scan_step) + 1
    for _ in range(n_steps):
        t = min(t_max, prev_t + scan_step)
        ft = f(t)
        if (prev_f > 0.0) != (ft > 0.0) and t > t_lo:
            a, b, fa = prev_t, t, prev_f
            for _i in range(60):
                m = 0.5 * (a + b)
                fm = f(m)
                if (fa > 0.0) == (fm > 0.0):
                    a, fa = m, fm
                else:
                    b = m
            roots.append((0.5 * (a + b), "down" if prev_f > 0.0 else "up"))
        prev_t, prev_f = t, ft
        if t >= t_max:
            break

    valid: List[Tuple[float, Vec3, Vec3]] = []
    for tr, _kind in roots:
        wv = w(tr)
        if _norm(wv) < 1e-9:
            continue
        d = _unit(wv)
        T = traj.at(latency + tr)
        if reject(T):
            continue
        valid.append((tr, d, T))
    if not valid:
        return None
    tr, d, T = valid[-1] if (prefer == "high" and gravity > 0) else valid[0]
    yaw, pitch = dir_to_angles(d, yaw_hint)
    return AimSolution(d, yaw, pitch, tr, latency + tr, T, M, speed, gravity,
                       hit_tolerance_deg(speed * tr, target.radius))


def solve_aim(
    cam_pos: Vec3,
    target: Target,
    speed: Optional[float],
    gravity: float = 0.0,
    *,
    muzzle_offset_cam: Vec3 = (0.0, 0.0, 0.0),
    iterations: int = 6,
    yaw_hint: float = 0.0,
    **kw,
) -> Optional[AimSolution]:
    """solve_intercept() for a muzzle that sits at a camera-space offset (right, up, forward) from the camera.

    Weapon.Shoot() spawns the bullet at FirePoint.position heading FirePoint.forward (Weapon.cs:439-449), which is
    rigidly attached to the camera rig, so the muzzle moves when you turn.  We fixed-point iterate the aim
    direction.  When the scoped sniper is used (ADS>0.9) the offset is (0, 0, model_forward_len) and the direction
    is exactly the camera's.  If your mod can read FirePoint.position/forward, prefer passing the *measured*
    muzzle to solve_intercept() and correcting with aim_error() against FirePoint.forward instead."""
    zero_off = muzzle_offset_cam == (0.0, 0.0, 0.0)
    sol = solve_intercept(cam_pos, target, speed, gravity, yaw_hint=yaw_hint, **kw)
    if sol is None or zero_off:
        return sol
    for _ in range(iterations):
        muzzle = _add(cam_pos, cam_local_to_world(sol.yaw, sol.pitch, muzzle_offset_cam))
        new = solve_intercept(muzzle, target, speed, gravity, yaw_hint=sol.yaw,
                              owner_pos=kw.get("owner_pos", cam_pos), **{k: v for k, v in kw.items() if k != "owner_pos"})
        if new is None:
            return None
        done = abs(angle_diff(sol.yaw, new.yaw)) < 1e-5 and abs(sol.pitch - new.pitch) < 1e-5
        sol = new
        if done:
            break
    return sol


def solve_for_weapon(
    cam_pos: Vec3,
    target: Target,
    weapon: "WeaponSpec | str",
    *,
    charge: float = 1.0,
    muzzle_offset_cam: Optional[Vec3] = None,
    **kw,
) -> Optional[AimSolution]:
    """Aim for a named weapon (see WEAPONS). Scoped sniper uses the exact camera ray 'model_forward_len' ahead."""
    spec = WEAPONS[weapon] if isinstance(weapon, str) else weapon
    speed, g = weapon_projectile(spec, charge)
    if muzzle_offset_cam is None:
        muzzle_offset_cam = (0.0, 0.0, spec.model_forward_len) if spec.scoped_origin else (0.0, 0.0, 0.0)
    return solve_aim(cam_pos, target, speed, g, muzzle_offset_cam=muzzle_offset_cam, **kw)


def time_of_flight_flat(distance: float, speed: float) -> float:
    return distance / speed


# --------------------------------------------------------------------------- 4. melee
@dataclass(frozen=True)
class MeleeSpec:
    name: str
    reach: float            # _range: SphereCast travel distance from the camera (Melee.cs:413)
    cast_radius: float      # _hitRadius: sphere radius (Melee.cs:413)
    forward_speed: float    # _moveForwardSpeed: attack percent/s; damage lands when it reaches 1 (Melee.cs:221-224)
    return_speed: float     # _returnSpeed percent/s
    return_pct_next: float  # new attack allowed once return percent < this (Melee.cs:500)
    both_hands: bool
    damage: Tuple[int, ...]   # per sharpness level


MELEE: Dict[str, MeleeSpec] = {
    "knife": MeleeSpec("Knife", 1.5, 0.5, 5.0, 3.0, 0.6, False,
                       (16, 18, 20, 22, 24, 26, 28, 32, 36, 40, 46, 54, 62, 80, 100, 120)),
    "brass_knuckles": MeleeSpec("Brass Knuckles", 1.5, 0.5, 10.0, 4.0, 0.5, True,
                                (5, 6, 7, 8, 9, 10, 12, 14, 16, 20, 25, 30, 35, 42, 50, 60)),
    # PlayerPunching (bare fists): same 1.5/0.5 reach, force 100 (PlayerPunching.cs:383,420); no sharpness table found.
    "fist": MeleeSpec("Fist", 1.5, 0.5, 10.0, 4.0, 0.5, True, ()),
}


@dataclass
class MeleeResult:
    hittable: bool
    yaw: float              # where to look (centre of the target)
    pitch: float
    distance: float         # camera -> target centre
    tolerance_deg: float    # max aim error (deg) that still produces a sphere-cast hit (0 if not hittable)
    reason: str = ""
    swing_time: float = 0.0  # seconds from click until damage is applied
    cycle_time: float = 0.0  # seconds between consecutive swings


def _sweep_hits(cam: Vec3, d: Vec3, centre: Vec3, reach: float, reach_r: float) -> bool:
    """Does a sphere of radius reach_r swept from cam along d (length `reach`) touch point `centre`?"""
    rel = _sub(centre, cam)
    u = max(0.0, min(reach, _dot(rel, d)))
    return _dist(rel, _mul(d, u)) <= reach_r


def melee_cycle_time(spec: MeleeSpec) -> float:
    """Approximate seconds between swings when spamming (attack phase + return until next attack is allowed).
    Two-handed (knuckles) alternate hands, so the effective gap is just the attack phase (Melee.CanAttack)."""
    attack = 1.0 / spec.forward_speed
    if spec.both_hands:
        return attack
    return attack + (1.0 - spec.return_pct_next) / spec.return_speed


def melee_check(cam_pos: Vec3, target_pos: Vec3, target_radius: float = 0.3,
                spec: MeleeSpec | str = "knife", *, yaw_hint: float = 0.0) -> MeleeResult:
    """Can a swing started now hit a sphere (centre, radius) and where should the camera point?

    Melee.FindAttackTarget does Physics.SphereCastAll(camPos, hitRadius, camForward, range) on the ItemPart layers at
    swing start; if it finds a (non-occluded, interactable) item the hand then flies to it and the hit is applied
    unconditionally when the attack percent reaches 1 -- so the target only has to be inside the cast at click time
    (no lead needed).  Walls between you and the target (IsBehindWall) are not modelled here."""
    s = MELEE[spec] if isinstance(spec, str) else spec
    rel = _sub(target_pos, cam_pos)
    dist = _norm(rel)
    reach_r = s.cast_radius + target_radius
    swing = 1.0 / s.forward_speed
    cyc = melee_cycle_time(s)
    if dist < 1e-9:
        return MeleeResult(True, yaw_hint, 0.0, 0.0, 180.0, "overlap", swing, cyc)
    d0 = _unit(rel)
    yaw, pitch = dir_to_angles(d0, yaw_hint)
    if not _sweep_hits(cam_pos, d0, target_pos, s.reach, reach_r):
        return MeleeResult(False, yaw, pitch, dist, 0.0, "too far (> reach + cast radius + target radius)", swing, cyc)
    # angular tolerance by bisection on the off-axis angle (worst-case direction is symmetric)
    perp = _cross(d0, (0.0, 1.0, 0.0))
    perp = _unit(perp) if _norm(perp) > 1e-6 else (1.0, 0.0, 0.0)
    lo, hi = 0.0, 90.0
    for _ in range(40):
        mid = 0.5 * (lo + hi)
        a = math.radians(mid)
        d = _add(_mul(d0, math.cos(a)), _mul(perp, math.sin(a)))
        if _sweep_hits(cam_pos, d, target_pos, s.reach, reach_r):
            lo = mid
        else:
            hi = mid
    return MeleeResult(True, yaw, pitch, dist, lo, "", swing, cyc)


# --------------------------------------------------------------------------- 5. fishing rod cast (partly UNVERIFIED)
ROD = {
    "pull_back_speed": 1.5,     # _castingRodRotBackSpeed: rod charge/s while RMB held (FishingRod.cs:154,502)
    "release_speed": 5.0,       # _castingRodRotSpeed: rod charge decay/s after releasing RMB (cs:151,502)
    "release_pct": 0.375,       # _releaseBaitRotPercent: bait leaves when curRot/releasePoint < this (cs:145, FishingRodCast.cs:165)
    "max_line": 30.0,           # _maxLineLength (m): hard cap on bait distance from the rod tip while casting
    "min_line": 0.5,
    "line_step": 0.5,           # _lineReelStepLength
    "bait_mass": 1.0, "bait_gravity": True, "bait_drag_air_cast": 0.0,   # Bait.CustomDrag: drag off while reeling out
    "bait_drag_underwater": 10.0,
}


def rod_charge_time(power: float) -> float:
    """Seconds to hold RMB to reach pull-back `power` in (0, 1] (curRodRot += 1.5*dt, clamped to 1)."""
    return min(1.0, max(0.0, power)) / ROD["pull_back_speed"]


def rod_release_delay(power: float) -> float:
    """Seconds between releasing RMB (at `power`) and the bait being freed (StartCast).
    curRot decays at 5/s until curRot/power < 0.375  ->  power*(1-0.375)/5."""
    return power * (1.0 - ROD["release_pct"]) / ROD["release_speed"]


def ballistic_landing(p0: Vec3, v0: Vec3, plane_y: float, gravity: float = GRAVITY, dt: float = FIXED_DT,
                      t_max: float = 30.0) -> Optional[Tuple[float, Vec3]]:
    """Drag-free flight (bait while the line pays out) until it falls to y == plane_y. Returns (t, pos) or None.
    The initial bait velocity as a function of cast power / look direction is NOT in the code (it comes from the
    animated rod tip + SpringJoint, FishingRod/Bait) -> calibrate empirically with the live mod: log bait velocity just
    after release vs power and camera pitch, fit v0 = k * power, then use pitch_for_cast_range()."""
    p, v = p0, v0
    if p[1] <= plane_y:
        return 0.0, p
    n = int(t_max / dt)
    for k in range(n):
        pn, vn = step_rigidbody(p, v, dt, gravity, 0.0)
        if pn[1] <= plane_y:
            a = (p[1] - plane_y) / max(1e-9, p[1] - pn[1])
            pos = _add(p, _mul(_sub(pn, p), a))
            return (k + a) * dt, pos
        p, v = pn, vn
    return None


def pitch_for_cast_range(v0: float, horizontal_range: float, height: float = 0.0, gravity: float = GRAVITY,
                         ) -> Optional[float]:
    """Game-convention pitch (negative = up) that lands a drag-free throw of speed v0 at `horizontal_range` m away and
    `height` m below the release point (height > 0 means target is lower). Low-arc solution; None if out of reach."""
    g, s, x = gravity, v0, horizontal_range
    if x <= 0 or s <= 0:
        return None
    # y = x tan(a) - g x^2 / (2 s^2 cos^2 a) = -height ; let u = tan(a): g x^2/(2s^2) u^2 - x u + (g x^2/(2s^2) - height) = 0
    A = g * x * x / (2 * s * s)
    disc = x * x - 4 * A * (A - height)
    if disc < 0:
        return None
    u = (x - math.sqrt(disc)) / (2 * A)
    return -math.degrees(math.atan(u))


