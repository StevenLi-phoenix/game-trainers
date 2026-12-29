"""boat2.py -- model-based boat driving: leave a berth, sail, berth BOW-IN, walk off (design: docs/notes.md).

    from bot import boat2
    r = boat2.sail_to_island(gc, 3)        # same interface / result keys as boat.sail_to_island

Physics (exact, from Boat.cs / BoatMotor.cs / WaterManager.cs + live inspect, docs/notes.md section 1): a 100 kg rigidbody with ISOTROPIC
damping (0.75 /s linear, 2 /s angular while the propeller is wet - no keel), thrust 800/1400/2000 N applied 4.38 m behind the centre of mass along the
motor axis, the motor swung by A/D (+-20 deg small motor, SmoothDamp 0.25 s); thrust, damping and the return force only act while the propeller is
under water.  The helm dies only when the STERN is lifted (stern aground) - so the boat is always parked bow-in (bow towards the island, stern in deep
water), leaves by reversing out along its approach line, and never swings the stern towards shallows.

Only player input (WASD at the helm, E, mouse look via look_at) and read-only queries (state, down rays, sphere casts); no boat teleport, no
inter-island teleport.  Every driving loop polls through `_Ctx.poll`, which also runs the smooth bow-following camera (seen live).
"""
from __future__ import annotations

import heapq
import json
import logging
import math
import os
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from . import paths, world
from .result import fail as _fail, ok as _ok

log = logging.getLogger(__name__)
_now = time.time
_sleep = time.sleep

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "data", "boat")
SCRATCH = os.path.join(paths.WORK_DIR, "boat2")
MODEL_VERSION = "boat2-2"          # 2: sea floor under overhangs (piers) + overhang walls

# ------------------------------------------------------------------------------------------------------------ geometry (boat frame: x starboard, z forward,
# origin = rig position = state.boat.pos; measured from the HostBoatCol colliders / propeller transform, docs section 1)
BOW_TIP = 4.1                  # z of the bow tip (capsule 3.82 + r 0.3)
TRANSOM = -3.93
PROP_Z = -4.56                 # small motor propeller hub (big motors -4.74)
COM_Z = -0.18
ARM = 4.38                     # propeller -> centre of mass (m)
HALF_BEAM = 1.5
DRAFT = 0.5                    # hull bottom below the surface when floating
FOOTPRINT: Dict[str, Tuple[float, float, str]] = {          # name: (x, z, class); class -> DEPTH[...] limit
    "prop": (0.0, -4.6, "prop"), "tr_p": (-1.1, -3.9, "prop"), "tr_s": (1.1, -3.9, "prop"),
    "aft_p": (-1.4, -2.0, "hull"), "aft_s": (1.4, -2.0, "hull"), "mid_p": (-1.5, 0.0, "hull"), "mid_s": (1.5, 0.0, "hull"),
    "fwd_p": (-1.2, 2.0, "fwdhull"), "fwd_s": (1.2, 2.0, "fwdhull"), "bow": (0.0, 3.3, "bow"), "bow_tip": (0.0, 4.1, "bow"),
}
DEPTH = dict(prop=1.2, hull=1.0, fwdhull=1.0, bow=0.9,          # min water depth under footprint points while manoeuvring (safety filter)
             berth_prop=1.3, berth_hull=0.8, berth_fwd=0.5, berth_bow=0.3,
             route=1.6, corridor=1.6, turn=1.8, open=3.0)


@dataclass
class Phys:
    """Rigid-body parameters (small motor defaults).  steer_gain / thrust_diag are the identification knobs (docs section 6)."""
    mass: float = 100.0
    inertia: float = 662.0
    c: float = 0.75
    d: float = 2.0
    c_dry: float = 0.05
    d_dry: float = 0.25
    arm: float = ARM
    smooth: float = 0.25
    force: float = 800.0
    steer_deg: float = 20.0
    start_delay: float = 1.6
    steer_gain: float = 1.0
    thrust_diag: float = 1.0

    @property
    def top_speed(self) -> float:
        return self.force / (self.mass * self.c)

    @property
    def yaw_acc(self) -> float:
        """deg/s^2 of yaw acceleration per unit of y * sin(steer angle)."""
        return math.degrees(self.arm * self.force / self.inertia) * self.steer_gain


MOTORS = {0: dict(force=800.0, steer_deg=20.0, start_delay=1.6), 1: dict(force=1400.0, steer_deg=15.0, start_delay=0.7),
          2: dict(force=2000.0, steer_deg=15.0, start_delay=0.7)}


def phys_for(motor_index) -> Phys:
    m = MOTORS.get(int(motor_index or 0), MOTORS[0])
    return Phys(force=m["force"], steer_deg=m["steer_deg"], start_delay=m["start_delay"])


@dataclass
class Ctrl:
    kpsi: float = 1.3              # 1/s: heading error -> yaw-rate reference
    rmax: float = 40.0             # deg/s
    rmax_slow: float = 25.0        # below 2 m/s
    kr: float = 6.0                # 1/s: yaw-rate error -> yaw acceleration
    lead: float = 0.2              # s: yaw-rate prediction through the motor-angle lag
    key_lead: float = 0.6          # steering key lead over the SmoothDamp
    kv: float = 1.0                # 1/s: velocity error -> desired acceleration (hovercraft guidance, drift compensation)
    max_offset: float = 45.0       # max bow offset from the desired course
    ku: float = 0.5                # speed loop gain (duty per m/s) in berth_final
    los_base: float = 6.0          # LOS lookahead = base + k * speed
    los_k: float = 2.5
    los_min: float = 8.0
    los_max: float = 35.0
    brake_dec: float = 1.5         # m/s^2 used for planned speed reductions


CTRL = Ctrl()
SPEEDS = dict(cruise=99.0, island=7.0, gate=3.0, berth=2.0, berth_min=1.0, reverse=2.5, exit=6.0)
BERTH = dict(search=34.0, corridor=35.0, corridor_half=2.8, turn_r=15.0, turn_min=12.0, turn_max=40.0, gate_extra=25.0, landing_depth=0.75,
             landing_up=0.9, axis_tol=40.0)
UNPIN = dict(hold=16.0, other=10.0, wiggle=6.0, moved=2.5, free_depth=0.9)
TICK = 0.05
HEADING_OFFSET = -90.0


# ------------------------------------------------------------------------------------------------------------ small helpers
def _adiff(a: float, b: float) -> float:
    d = (a - b) % 360.0
    return d - 360.0 if d > 180.0 else d


def _clamp(v, lo, hi):
    return lo if v < lo else hi if v > hi else v


def heading(b: dict) -> float:
    return (float(b["yaw"]) + HEADING_OFFSET) % 360.0


def fwd_vec(psi: float) -> Tuple[float, float]:
    h = math.radians(psi)
    return math.sin(h), math.cos(h)


def to_world(x0: float, z0: float, psi: float, lx: float, lz: float) -> Tuple[float, float]:
    """Boat-frame (lx starboard, lz forward) -> world (x, z) for a boat at (x0, z0) with bow heading psi."""
    fx, fz = fwd_vec(psi)
    return x0 + lx * fz + lz * fx, z0 - lx * fx + lz * fz


def bearing(a, b) -> float:
    return math.degrees(math.atan2(b[0] - a[0], b[1] - a[1])) % 360.0


def hdist(a, b) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1])


def xz(p) -> Tuple[float, float]:
    return (float(p[0]), float(p[2])) if len(p) >= 3 else (float(p[0]), float(p[1]))


def _state(gc, **kw) -> dict:
    opts = dict(creatures=False, npcs=False, items=False)
    opts.update(kw)
    return gc.state(**opts)


def water_y(s: dict) -> float:
    return float((s.get("physics") or {}).get("water_height", -1.0) or -1.0)


def current_island(s: dict) -> int:
    isl = s.get("island") or {}
    v = isl.get("active")
    if v is None:
        v = isl.get("cur", 0)
    return int(v)


def island_loading(s: dict) -> bool:
    return bool((s.get("island") or {}).get("is_loading") or (s.get("ui") or {}).get("loading_island"))


def island_unlocked(s: dict, idx: int) -> bool:
    return int((s.get("island") or {}).get("max_unlocked") or 2) - 1 >= idx


def boat_unlocked(s: dict) -> bool:
    return bool((s.get("boat") or {}).get("unlocked") or (s.get("save") or {}).get("UnlockedBoat"))


def is_driving(s: dict) -> bool:
    return bool((s.get("boat") or {}).get("driving_locally"))


# ------------------------------------------------------------------------------------------------------------ physics model
def smooth_damp(cur: float, tgt: float, vel: float, st: float, dt: float) -> Tuple[float, float]:
    """Unity Mathf.SmoothDamp (critically damped, omega = 2 / smoothTime)."""
    st = max(1e-4, st)
    omega = 2.0 / st
    x = omega * dt
    ex = 1.0 / (1.0 + x + 0.48 * x * x + 0.235 * x * x * x)
    change = cur - tgt
    temp = (vel + omega * change) * dt
    vel = (vel - omega * temp) * ex
    out = tgt + (change + temp) * ex
    if (tgt - cur > 0.0) == (out > tgt):
        out = tgt
        vel = 0.0
    return out, vel


@dataclass
class BState:
    x: float
    z: float
    vx: float = 0.0
    vz: float = 0.0
    psi: float = 0.0               # bow heading, deg (Unity yaw - 90)
    r: float = 0.0                 # yaw rate, deg/s, + = clockwise
    s: float = 0.0                 # smoothed steering input (D = +1)
    sv: float = 0.0                # SmoothDamp velocity

    def copy(self) -> "BState":
        return BState(self.x, self.z, self.vx, self.vz, self.psi, self.r, self.s, self.sv)


def model_step(b: BState, y: float, xk: float, p: Phys, dt: float, wet: bool = True) -> BState:
    """One step of the 2-D rigid-body model (docs section 1).  y = throttle (-1..1, duty allowed), xk = steering key target (-1..1)."""
    s, sv = smooth_damp(b.s, xk, b.sv, p.smooth, dt)
    fx, fz = fwd_vec(b.psi)
    sx, sz = fz, -fx                                              # starboard unit vector
    c, d = (p.c, p.d) if wet else (p.c_dry, p.d_dry)
    ax = az = alpha = 0.0
    if wet and y != 0.0:
        F = p.force * y * (p.thrust_diag if xk != 0.0 else 1.0)
        dl = -s * math.radians(p.steer_deg)                        # D (s > 0) swings the thrust to port -> stern to port -> bow clockwise
        Ff, Fs = F * math.cos(dl), F * math.sin(dl)
        ax = (Ff * fx + Fs * sx) / p.mass
        az = (Ff * fz + Fs * sz) / p.mass
        alpha = math.degrees(-p.arm * Fs * p.steer_gain / p.inertia)
    ec, ed = math.exp(-c * dt), math.exp(-d * dt)
    vx = b.vx * ec + ax * (1.0 - ec) / c
    vz = b.vz * ec + az * (1.0 - ec) / c
    r = b.r * ed + alpha * (1.0 - ed) / d
    return BState(b.x + 0.5 * (b.vx + vx) * dt, b.z + 0.5 * (b.vz + vz) * dt, vx, vz, (b.psi + 0.5 * (b.r + r) * dt) % 360.0, r, s, sv)


def stop_distance(v: float, p: Optional[Phys] = None, reverse: bool = True, latency: float = 0.1) -> float:
    """Distance (m) to stop from forward speed v: full reverse (closed form) or coasting (v / c)."""
    p = p or Phys()
    v = max(0.0, v)
    if not reverse:
        return v / p.c + v * latency
    a = p.force / p.mass
    c = p.c
    t = math.log(1.0 + c * v / a) / c
    return (v + a / c) * (1.0 - math.exp(-c * t)) / c - (a / c) * t + v * latency


# ------------------------------------------------------------------------------------------------------------ helm / estimation / camera
class Helm:
    """W/A/S/D key state with sigma-delta modulation of an analogue throttle duty (-1..1) and steering (-1..1)."""

    def __init__(self, gc):
        self.gc = gc
        self.held: set = set()
        self.acc_y = 0.0
        self.acc_s = 0.0
        self.y = 0
        self.xk = 0

    def apply(self, y_cmd: float, s_cmd: float, ready: bool = True) -> Tuple[int, int]:
        y_cmd = _clamp(float(y_cmd), -1.0, 1.0) if ready else 0.0
        s_cmd = _clamp(float(s_cmd), -1.0, 1.0)
        self.acc_y = _clamp(self.acc_y + y_cmd, -1.0, 1.0)
        y = 1 if self.acc_y >= 0.5 else -1 if self.acc_y <= -0.5 else 0
        self.acc_y -= y
        self.acc_s = _clamp(self.acc_s + s_cmd, -1.0, 1.0)
        xk = 1 if self.acc_s >= 0.5 else -1 if self.acc_s <= -0.5 else 0
        self.acc_s -= xk
        want = set()
        if y > 0:
            want.add("W")
        elif y < 0:
            want.add("S")
        if xk > 0:
            want.add("D")
        elif xk < 0:
            want.add("A")
        for k in self.held - want:
            self.gc.key_up(k)
        for k in want - self.held:
            self.gc.key_down(k)
        self.held = want
        self.y, self.xk = y, xk
        return y, xk

    def release(self):
        try:
            for k in list(self.held):
                self.gc.key_up(k)
        finally:
            self.held = set()
            self.acc_y = self.acc_s = 0.0
            self.y = self.xk = 0


class Observer:
    """Boat state estimate from state polls: pose, velocity, yaw rate (filtered finite difference), yaw acceleration, the motor's
    smoothed steering (simulated from our own keys with the exact SmoothDamp), propeller-wet history, online yaw-gain estimate."""

    def __init__(self, phys: Phys):
        self.phys = phys
        self.t: Optional[float] = None
        self.psi = 0.0
        self.r = 0.0
        self.alpha = 0.0
        self.s = 0.0
        self.sv = 0.0
        self.keys = (0, 0)
        self.wet: List[Tuple[float, bool]] = []
        self.b: Optional[BState] = None
        self.gain = 1.0
        self._win: List[Tuple[float, float, float]] = []          # (t, r, u) for the yaw-gain estimate

    def update(self, b: dict, now: float) -> BState:
        psi = heading(b)
        v = b.get("velocity") or [0.0, 0.0, 0.0]
        if self.t is None:
            self.t, self.psi = now, psi
        dt = now - self.t
        if dt > 1e-3:
            # steering smoothing over the elapsed interval with the keys that were held
            n = max(1, int(dt / 0.01))
            for _ in range(n):
                self.s, self.sv = smooth_damp(self.s, float(self.keys[1]), self.sv, self.phys.smooth, dt / n)
            r_raw = _adiff(psi, self.psi) / dt
            r_new = 0.5 * self.r + 0.5 * r_raw
            self.alpha = 0.7 * self.alpha + 0.3 * (r_new - self.r) / dt
            self.r = r_new
            u = self.keys[0] * math.sin(self.s * math.radians(self.phys.steer_deg))
            self._win.append((now, self.r, u))
            self._win = [w for w in self._win if now - w[0] <= 1.0]
            self._fit_gain()
        self.t, self.psi = now, psi
        self.wet.append((now, bool(b.get("propeller_in_water", True))))
        self.wet = [w for w in self.wet if now - w[0] <= 3.0]
        self.b = BState(float(b["pos"][0]), float(b["pos"][2]), float(v[0]), float(v[2]), psi, self.r, self.s, self.sv)
        return self.b

    def _fit_gain(self):
        w = self._win
        if len(w) < 6 or w[-1][0] - w[0][0] < 0.6:
            return
        iu = sum(0.5 * (w[k][2] + w[k + 1][2]) * (w[k + 1][0] - w[k][0]) for k in range(len(w) - 1))
        if abs(iu) < 0.12:
            return
        ir = sum(0.5 * (w[k][1] + w[k + 1][1]) * (w[k + 1][0] - w[k][0]) for k in range(len(w) - 1))
        dr = w[-1][1] - w[0][1]
        base = math.degrees(self.phys.arm * self.phys.force / self.phys.inertia)
        g = (dr + self.phys.d * ir) / (base * iu)
        self.gain = 0.92 * self.gain + 0.08 * _clamp(g, 0.35, 1.4)
        self._win = self._win[-2:]

    def keys_applied(self, y: int, xk: int):
        self.keys = (y, xk)

    def wet_frac(self, secs: float = 2.0) -> float:
        if not self.wet:
            return 1.0
        t1 = self.wet[-1][0]
        w = [x for t, x in self.wet if t1 - t <= secs]
        return sum(w) / max(1, len(w))


class ViewFollow:
    """Smooth bow-following camera for every driving loop (seen live): bow heading (also while reversing) with a small
    yaw-rate lead, pitch 6 deg down, gain 0.1, <= 35 + |r| deg/s; 90 deg/s catch-up only when the view is at the sky or > 40 deg off."""
    PITCH, PMIN, PMAX = 6.0, -5.0, 25.0
    EVERY, DEADBAND, GAIN, SPEED, SPEED_SKY = 0.3, 3.0, 0.1, 35.0, 90.0

    def __init__(self, gc):
        self.gc = gc
        self.last = -1e9
        self.calls = 0
        self.errors = 0

    def update(self, s: dict, psi: float, r: float, now: float):
        if now - self.last < self.EVERY:
            return
        self.last = now
        cam = (s.get("player") or {}).get("camera") or {}
        cp, cy = cam.get("pitch"), cam.get("yaw")
        tgt = (psi + _clamp(r * 0.25, -10.0, 10.0)) % 360.0
        if cp is not None and cy is not None and abs(_adiff(cy, tgt)) <= self.DEADBAND and abs(cp - self.PITCH) <= self.DEADBAND:
            return
        sky = cp is None or cy is None or cp < self.PMIN or cp > self.PMAX or abs(_adiff(cy, tgt)) > 40.0
        try:
            self.gc.look_at(yaw=tgt, pitch=self.PITCH, wait=False, tolerance=1.0, timeout=self.EVERY * 2.5, gain=self.GAIN,
                            max_speed=self.SPEED_SKY if sky else self.SPEED + abs(r))
            self.calls += 1
        except Exception as e:                       # never let the camera break driving
            self.errors += 1
            log.debug("boat2: view follow: %s", e)


# ------------------------------------------------------------------------------------------------------------ depth maps
SUB = 0.05                     # below-surface start height of the sea-floor / underside rays
OVERHEAD_CLEAR = 2.5           # a structure whose underside is lower than this above the water is a wall for boat + player (head ~2.2 m)
WALL_DEPTH = -5.0              # effective depth of a wall cell


class DepthMap:
    """Read-only survey of a square grid.  Up to three rays per column: `top` (first hit from above), and where that is above the water:
    `bed` (first hit DOWN from just below the surface = the sea floor under a pier deck; no hit = solid land) and `under` (first hit UP from
    just below the surface = the deck's underside).
    * seabed depth (grounding, shore direction): water - sea floor (under a pier: the floor below it; land: negative).  A column is a pier
      (overhang) only when the up ray hits an underside below the top AND the down ray finds water below it; otherwise it is land.
    * effective depth `depth` (everything that can touch the hull: planning, safety filter, berths): the seabed, except land (negative) and
      overhangs whose underside is lower than OVERHEAD_CLEAR (piers: WALL_DEPTH).
    No hit at all = deep open sea; outside the map = deep.  Maps without bed/under (old surveys): everything above the water is land."""
    OUTSIDE = 50.0

    def __init__(self, top: np.ndarray, x0: float, z0: float, step: float, wy: float, bed: Optional[np.ndarray] = None,
                 under: Optional[np.ndarray] = None):
        self.top = np.asarray(top, dtype=np.float32)
        self.x0, self.z0, self.step, self.wy = float(x0), float(z0), float(step), float(wy)
        self.nz, self.nx = self.top.shape
        nanf = np.full(self.top.shape, np.nan, dtype=np.float32)
        self.bed = nanf.copy() if bed is None else np.asarray(bed, dtype=np.float32)
        self.under = nanf.copy() if under is None else np.asarray(under, dtype=np.float32)
        wyf = np.float32(wy)
        above = np.isfinite(self.top) & (self.top > wyf - SUB)
        # an overhang needs an UNDERSIDE seen from below (air gap above the water) - the down ray from below the surface also finds the sea
        # floor under solid islands (Island 5 survey: the island terrain sits on a continuous sea-floor mesh), so `bed` alone proves nothing
        self.overhang = (above & np.isfinite(self.bed) & (self.bed < wyf - SUB) & np.isfinite(self.under)
                         & (self.under < self.top - np.float32(0.02)))
        low = self.overhang & (~np.isfinite(self.under) | (self.under < wyf + OVERHEAD_CLEAR))
        raw = np.where(np.isnan(self.top), np.float32(99.0), wyf - self.top)
        self.seabed = np.where(self.overhang, wyf - np.nan_to_num(self.bed, nan=0.0), raw).astype(np.float32)
        self.wall = (above & ~self.overhang) | low
        self.depth = np.where(low, np.float32(WALL_DEPTH), self.seabed).astype(np.float32)
        self._clear: Dict[float, np.ndarray] = {}

    def inside(self, x: float, z: float) -> bool:
        return self.x0 <= x <= self.x0 + (self.nx - 1) * self.step and self.z0 <= z <= self.z0 + (self.nz - 1) * self.step

    def idx(self, x, z):
        ix = np.rint((np.asarray(x, dtype=np.float64) - self.x0) / self.step).astype(np.int64)
        iz = np.rint((np.asarray(z, dtype=np.float64) - self.z0) / self.step).astype(np.int64)
        return ix, iz

    def depth_pts(self, xs, zs, kind: str = "eff") -> np.ndarray:
        ix, iz = self.idx(xs, zs)
        ins = (ix >= 0) & (ix < self.nx) & (iz >= 0) & (iz < self.nz)
        out = np.full(np.shape(ix), self.OUTSIDE, dtype=np.float32)
        arr = self.depth if kind == "eff" else self.seabed
        out[ins] = arr[iz[ins], ix[ins]]
        return out

    def depth_at(self, x: float, z: float, kind: str = "eff") -> float:
        return float(self.depth_pts(np.array([x]), np.array([z]), kind)[0])

    def xz_of(self, ix: int, iz: int) -> Tuple[float, float]:
        return self.x0 + ix * self.step, self.z0 + iz * self.step

    def clearance(self, thr: float, max_m: float = 40.0) -> np.ndarray:
        """Distance (m) from each cell to the nearest cell with an effective depth below thr (walls included; map border = open sea)."""
        key = round(thr, 2)
        if key not in self._clear:
            self._clear[key] = _distance_to(self.depth < thr, self.step, max_m)
        return self._clear[key]

    def clear_at(self, thr: float, x: float, z: float) -> float:
        c = self.clearance(thr)
        ix, iz = self.idx(x, z)
        ix, iz = int(ix), int(iz)
        if 0 <= ix < self.nx and 0 <= iz < self.nz:
            return float(c[iz, ix])
        return 40.0

    def arrays(self, prefix: str = "") -> dict:
        return {prefix + "top": self.top, prefix + "bed": self.bed, prefix + "under": self.under, prefix + "x0": self.x0, prefix + "z0": self.z0,
                prefix + "step": self.step, prefix + "wy": self.wy}

    def save(self, path: str, **meta):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        np.savez_compressed(path, meta=json.dumps(meta), **self.arrays())

    @classmethod
    def from_npz(cls, z, prefix: str = "") -> "DepthMap":
        bed = z[prefix + "bed"] if prefix + "bed" in z.files else None
        under = z[prefix + "under"] if prefix + "under" in z.files else None
        return cls(z[prefix + "top"], float(z[prefix + "x0"]), float(z[prefix + "z0"]), float(z[prefix + "step"]), float(z[prefix + "wy"]), bed, under)


def _distance_to(mask: np.ndarray, cell: float, max_m: float) -> np.ndarray:
    """Chamfer distance (m) to the nearest True cell; the border is NOT an obstacle."""
    big = np.float32(1e9)
    d = np.where(mask, np.float32(0.0), big).astype(np.float32)
    w1, w2 = np.float32(cell), np.float32(cell * 1.41421356)
    nz, nx = d.shape
    for _ in range(int(max_m / cell) + 2):
        nd = d.copy()
        for dx, dz, w in ((1, 0, w1), (-1, 0, w1), (0, 1, w1), (0, -1, w1), (1, 1, w2), (1, -1, w2), (-1, 1, w2), (-1, -1, w2)):
            sh = np.full(d.shape, big, dtype=np.float32)
            zs = slice(max(0, -dz), nz - max(0, dz))
            zd = slice(max(0, dz), nz - max(0, -dz))
            xs_ = slice(max(0, -dx), nx - max(0, dx))
            xd = slice(max(0, dx), nx - max(0, -dx))
            sh[zs, xs_] = d[zd, xd]
            np.minimum(nd, sh + w, out=nd)
        if np.array_equal(nd, d):
            break
        d = nd
    return np.minimum(d, np.float32(max_m))


def _column_rays(x: float, z: float, wy: float, ytop: float = 80.0) -> List[dict]:
    """top (down from high above), bed (down from just below the surface), under (up from just below the surface, 6 m)."""
    return [{"from": [float(x), wy + ytop, float(z)], "dir": [0, -1, 0], "mask": "level", "max": ytop + 120.0},
            {"from": [float(x), wy - SUB, float(z)], "dir": [0, -1, 0], "mask": "level", "max": 120.0},
            {"from": [float(x), wy - SUB, float(z)], "dir": [0, 1, 0], "mask": "level", "max": 6.0}]


class SurveyJob:
    """Incremental read-only survey of a square window (a control loop can keep running between batches): pass 1 = one down ray per
    column (top); pass 2 = for every column whose top is above the water: a down ray from just below the surface (the sea floor under
    piers; no hit = solid land) and an up ray (the deck's underside)."""
    BATCH = 4096

    def __init__(self, gc, cx: float, cz: float, radius: float, step: float, wy: float, ytop: float = 80.0):
        self.gc = gc
        n = int(round(2 * radius / step)) + 1
        self.xs = cx - radius + step * np.arange(n)
        self.zs = cz - radius + step * np.arange(n)
        X, Z = np.meshgrid(self.xs, self.zs)
        self.flat = np.stack([X.ravel(), Z.ravel()], 1)
        self.out = np.full(len(self.flat), np.nan, dtype=np.float32)
        self.bed = np.full(len(self.flat), np.nan, dtype=np.float32)
        self.under = np.full(len(self.flat), np.nan, dtype=np.float32)
        self.i = 0
        self.pass2: Optional[np.ndarray] = None
        self.j = 0
        self.wy, self.step, self.ytop = wy, step, ytop
        self.n = n

    @property
    def done(self) -> bool:
        return self.pass2 is not None and self.j >= len(self.pass2)

    def _cast(self, rays: List[dict]) -> List[Optional[float]]:
        r = self.gc.call("raycast", rays=rays, compact=True, max_rays=len(rays))
        hit = r.get("hit") or []
        py = r.get("py") or []
        return [float(py[k]) if k < len(hit) and hit[k] else None for k in range(len(rays))]

    def step_once(self) -> bool:
        if self.done:
            return True
        if self.i < len(self.flat):
            chunk = self.flat[self.i:self.i + self.BATCH]
            rays = [{"from": [float(x), self.wy + self.ytop, float(z)], "dir": [0, -1, 0], "mask": "level", "max": self.ytop + 120.0} for x, z in chunk]
            ys = self._cast(rays)
            self.out[self.i:self.i + len(chunk)] = np.array([np.nan if y is None else y for y in ys], dtype=np.float32)
            self.i += len(chunk)
            if self.i >= len(self.flat):
                self.pass2 = np.nonzero(np.isfinite(self.out) & (self.out > self.wy - SUB))[0]
            return self.done
        sel = self.pass2[self.j:self.j + self.BATCH // 2]
        rays = []
        for k in sel:
            x, z = self.flat[k]
            rays.extend(_column_rays(x, z, self.wy, self.ytop)[1:])
        ys = self._cast(rays)
        for q, k in enumerate(sel):
            b_, u_ = ys[2 * q], ys[2 * q + 1]
            self.bed[k] = np.nan if b_ is None else b_
            self.under[k] = np.nan if u_ is None else u_
        self.j += len(sel)
        return self.done

    def run(self) -> "DepthMap":
        while not self.step_once():
            pass
        return self.result()

    def result(self) -> "DepthMap":
        sh = (self.n, self.n)
        return DepthMap(self.out.reshape(sh), float(self.xs[0]), float(self.zs[0]), self.step, self.wy, self.bed.reshape(sh), self.under.reshape(sh))


def probe_columns(gc, pts: Sequence[Tuple[float, float]], wy: float) -> List[Tuple[float, float]]:
    """Live (effective depth, sea-floor depth) per point, same rules as DepthMap (3 rays per point, one compact call); 99 = open sea."""
    rays: List[dict] = []
    for x, z in pts:
        rays.extend(_column_rays(x, z, wy, 40.0))
    r = gc.call("raycast", rays=rays, compact=True, max_rays=len(rays))
    hit, py = r.get("hit") or [], r.get("py") or []

    def y(i):
        return float(py[i]) if i < len(hit) and hit[i] else None

    out = []
    for k in range(len(pts)):
        top, bed, under = y(3 * k), y(3 * k + 1), y(3 * k + 2)
        if top is None:
            out.append((99.0, 99.0))
        elif top <= wy - SUB:
            out.append((wy - top, wy - top))
        elif bed is not None and bed < wy - SUB and under is not None and under < top - 0.02:     # water under a deck (underside seen)
            sb = wy - bed
            out.append((WALL_DEPTH if under < wy + OVERHEAD_CLEAR else sb, sb))
        else:
            out.append((wy - top, wy - top))                        # solid land
    return out


def probe_depths(gc, pts: Sequence[Tuple[float, float]], wy: float, kind: str = "eff") -> List[float]:
    """Live depth at points: kind 'eff' = what the hull can hit (piers = WALL_DEPTH), 'bed' = sea floor (under piers too); 99 = open sea."""
    return [c[0] if kind == "eff" else c[1] for c in probe_columns(gc, pts, wy)]


def footprint_world(x0: float, z0: float, psi: float, names: Optional[Sequence[str]] = None) -> Dict[str, Tuple[float, float]]:
    return {n: to_world(x0, z0, psi, FOOTPRINT[n][0], FOOTPRINT[n][1]) for n in (names or FOOTPRINT)}


# ------------------------------------------------------------------------------------------------------------ route planning (static maps)
def plan_route(dm: DepthMap, start: Tuple[float, float], goal: Tuple[float, float], *, min_depth: float = DEPTH["route"], hard: float = 4.0,
               soft: float = 12.0, relax_start: float = 18.0, relax_goal: float = 8.0) -> dict:
    """A* over the depth map: cells shallower than min_depth are walls, cells closer than `hard` m to a wall are forbidden (except within
    relax_start m of the start / relax_goal of the goal, where 1.5 m clearance is enough: the boat may start in a tight spot), cost grows
    below `soft` m clearance.  String-pulled; returns {ok, reason, route [(x, z)], seg_clear [m per segment], length}."""
    clr = dm.clearance(min_depth)
    nz, nx = dm.nz, dm.nx
    st = dm.step
    sx, sz = start
    gx, gz = goal
    si, sj = (int(v) for v in dm.idx(sx, sz))
    gi, gj = (int(v) for v in dm.idx(gx, gz))
    if not (0 <= si < nx and 0 <= sj < nz and 0 <= gi < nx and 0 <= gj < nz):
        return {"ok": False, "reason": "start or goal outside the map", "route": [], "seg_clear": [], "length": 0.0}
    X = dm.x0 + st * np.arange(nx)[None, :]
    Z = dm.z0 + st * np.arange(nz)[:, None]
    if clr[sj, si] >= hard:
        relax_start = 0.0                                  # starting in open water: no need to allow tight water near the start
    if clr[gj, gi] >= hard:
        relax_goal = 0.0
    near_s = np.hypot(X - sx, Z - sz) <= relax_start
    near_g = np.hypot(X - gx, Z - gz) <= relax_goal
    c_start = float(clr[sj, si])
    relax_c = min(2.2, max(c_start - 0.25, 0.0))             # near the start: never closer to a wall / shoal than the boat is now (hull half-beam 1.5)
    allowed = (clr >= hard) | (near_s & (clr >= relax_c)) | (near_g & (clr >= 1.5))
    allowed[sj, si] = True
    allowed[gj, gi] = True
    cost = (1.0 + 3.0 * np.clip((soft - clr) / soft, 0.0, 1.0)).astype(np.float64)
    allowed_l = allowed.ravel().tolist()
    cost_l = cost.ravel().tolist()
    start_f, goal_f = sj * nx + si, gj * nx + gi
    best = {start_f: 0.0}
    came: Dict[int, int] = {}
    heap = [(0.0, 0.0, start_f)]
    done = set()
    nbrs = [(1, 0, 1.0), (-1, 0, 1.0), (0, 1, 1.0), (0, -1, 1.0), (1, 1, 1.4142), (1, -1, 1.4142), (-1, 1, 1.4142), (-1, -1, 1.4142)]
    found = False
    while heap:
        _f, g_, cur = heapq.heappop(heap)
        if cur in done:
            continue
        if cur == goal_f:
            found = True
            break
        done.add(cur)
        j, i = divmod(cur, nx)
        for di, dj, w in nbrs:
            a, b = i + di, j + dj
            if not (0 <= a < nx and 0 <= b < nz):
                continue
            n = b * nx + a
            if not allowed_l[n] or n in done:
                continue
            if di and dj and not (allowed_l[j * nx + a] and allowed_l[b * nx + i]):
                continue
            ng = g_ + st * w * cost_l[n]
            if ng < best.get(n, 1e18):
                best[n] = ng
                came[n] = cur
                h = st * math.hypot(a - gi, b - gj)
                heapq.heappush(heap, (ng + h, ng, n))
    if not found:
        return {"ok": False, "reason": "no water route", "route": [], "seg_clear": [], "length": 0.0}
    cells = [goal_f]
    while cells[-1] != start_f:
        cells.append(came[cells[-1]])
    cells.reverse()
    pts = [dm.xz_of(c % nx, c // nx) for c in cells]
    pts[0] = (sx, sz)
    pts[-1] = (gx, gz)

    def seg_ok(a, b) -> bool:
        L = hdist(a, b)
        m = max(2, int(L / (st * 0.5)))
        xs_ = np.array([a[0] + (b[0] - a[0]) * k / m for k in range(m + 1)])
        zs_ = np.array([a[1] + (b[1] - a[1]) * k / m for k in range(m + 1)])
        ix, iz = dm.idx(xs_, zs_)
        ix = np.clip(ix, 0, nx - 1)
        iz = np.clip(iz, 0, nz - 1)
        return bool(np.all(allowed[iz, ix]))

    out = [pts[0]]
    k = 0
    while k < len(pts) - 1:
        m = k + 1
        for t in range(len(pts) - 1, k, -1):
            if seg_ok(pts[k], pts[t]):
                m = t
                break
        out.append(pts[m])
        k = m
    seg_clear = []
    for a, b in zip(out, out[1:]):
        L = hdist(a, b)
        m = max(2, int(L / st))
        xs_ = np.array([a[0] + (b[0] - a[0]) * q / m for q in range(m + 1)])
        zs_ = np.array([a[1] + (b[1] - a[1]) * q / m for q in range(m + 1)])
        ix, iz = dm.idx(xs_, zs_)
        ix = np.clip(ix, 0, nx - 1)
        iz = np.clip(iz, 0, nz - 1)
        seg_clear.append(float(np.min(clr[iz, ix])))
    length = sum(hdist(a, b) for a, b in zip(out, out[1:]))
    return {"ok": True, "reason": "ok", "route": out, "seg_clear": seg_clear, "length": length}


# ------------------------------------------------------------------------------------------------------------ island models + berth finder
@dataclass
class IslandModel:
    idx: int
    coarse: DepthMap
    fine: DepthMap
    berth: Optional[dict] = None
    alternates: List[dict] = field(default_factory=list)
    meta: dict = field(default_factory=dict)

    def __post_init__(self):
        self.raw_coarse = self.coarse
        self.coarse = merge_fine(self.coarse, self.fine)

    @property
    def centre(self) -> Tuple[float, float]:
        return world.ISLANDS[self.idx].centre

    def depth_pts(self, xs, zs, kind: str = "eff") -> np.ndarray:
        d = self.coarse.depth_pts(xs, zs, kind)
        f = self.fine.depth_pts(xs, zs, kind)
        ins = f != DepthMap.OUTSIDE
        return np.where(ins, f, d)

    def clear_at(self, thr: float, x: float, z: float) -> float:
        """Distance (m) to water shallower than thr / walls (fine map where it covers the point, else the merged coarse map)."""
        dm = self.fine if self.fine.inside(x, z) else self.coarse
        c = dm.clear_at(thr, x, z)
        if dm is self.fine and c >= 0.9 * min(self.fine.x0 + (self.fine.nx - 1) * self.fine.step - x, x - self.fine.x0,
                                                 self.fine.z0 + (self.fine.nz - 1) * self.fine.step - z, z - self.fine.z0):
            c = min(c, self.coarse.clear_at(thr, x, z) + 0.0)     # near the fine map's edge the obstacle may lie outside it
        return c

    def radius(self, thr: float = DEPTH["open"]) -> float:
        """Distance from the island centre to the farthest cell shallower than thr (the island + its shelf)."""
        c = self.coarse
        iz, ix = np.nonzero(c.depth < thr)
        if len(iz) == 0:
            return 30.0
        X = c.x0 + ix * c.step
        Z = c.z0 + iz * c.step
        cx, cz = self.centre
        return float(np.max(np.hypot(X - cx, Z - cz)))


def merge_fine(coarse: DepthMap, fine: DepthMap) -> DepthMap:
    """Coarse map whose cells inside the fine map take the WORST fine column within the cell (the 3 m survey misses narrow shoals, piers and
    rounds the shelf edge; route planning near the dock must see them): the highest top, and its bed/under."""
    top, bed, under = coarse.top.copy(), coarse.bed.copy(), coarse.under.copy()
    k = max(1, int(round(coarse.step / fine.step)))
    for iz in range(coarse.nz):
        z = coarse.z0 + iz * coarse.step
        j0 = int(math.floor((z - coarse.step / 2 - fine.z0) / fine.step))
        if j0 + k < 0 or j0 >= fine.nz:
            continue
        for ix in range(coarse.nx):
            x = coarse.x0 + ix * coarse.step
            i0 = int(math.floor((x - coarse.step / 2 - fine.x0) / fine.step))
            if i0 + k < 0 or i0 >= fine.nx:
                continue
            sl = (slice(max(0, j0), min(fine.nz, j0 + k + 1)), slice(max(0, i0), min(fine.nx, i0 + k + 1)))
            eff = fine.depth[sl]
            if not eff.size:
                continue
            q = np.unravel_index(int(np.argmin(eff)), eff.shape)
            if float(eff[q]) < float(coarse.depth[iz, ix]):
                top[iz, ix] = fine.top[sl][q]
                bed[iz, ix] = fine.bed[sl][q]
                under[iz, ix] = fine.under[sl][q]
    return DepthMap(top, coarse.x0, coarse.z0, coarse.step, coarse.wy, bed, under)


def model_paths(idx: int) -> Tuple[str, str]:
    return os.path.join(DATA_DIR, "island%d.npz" % (idx + 1)), os.path.join(DATA_DIR, "island%d.json" % (idx + 1))


def model_cached(idx: int) -> bool:
    """A model of the CURRENT version exists (older surveys lack the pier layers and are rebuilt)."""
    a, b = model_paths(idx)
    if not (os.path.exists(a) and os.path.exists(b)):
        return False
    try:
        with open(b, encoding="utf-8") as f:
            return json.load(f).get("version") == MODEL_VERSION
    except Exception as e:
        log.warning("boat2: cannot read %s: %s", b, e)
        return False


def save_model(m: IslandModel) -> str:
    a, b = model_paths(m.idx)
    os.makedirs(DATA_DIR, exist_ok=True)
    np.savez_compressed(a, **(m.raw_coarse.arrays("c_")), **m.fine.arrays("f_"))
    with open(b, "w", encoding="utf-8") as f:
        json.dump({"version": MODEL_VERSION, "island": m.idx, "berth": m.berth, "alternates": m.alternates,
                   "meta": {k: v for k, v in m.meta.items() if not k.startswith("_")}}, f, indent=1)
    return a


def load_model(idx: int, allow_old: bool = False) -> Optional[IslandModel]:
    a, b = model_paths(idx)
    if not (os.path.exists(a) and os.path.exists(b)):
        return None
    try:
        z = np.load(a, allow_pickle=False)
        with open(b, encoding="utf-8") as f:
            j = json.load(f)
        if j.get("version") != MODEL_VERSION and not allow_old:
            log.info("boat2: cached island %d model is version %s -> rebuild", idx + 1, j.get("version"))
            return None
        return IslandModel(idx, DepthMap.from_npz(z, "c_"), DepthMap.from_npz(z, "f_"), j.get("berth"), j.get("alternates") or [], j.get("meta") or {})
    except Exception as e:
        log.warning("boat2: cannot read the island %d model: %s", idx + 1, e)
        return None


def _nav_grid(gc, idx: int):
    """The island's walk grid (the cache / build), or None (offline fakes, broken cache).  Tests monkeypatch this."""
    try:
        from . import nav
        g = nav.get_grid(gc)
        if g is None or getattr(g, "island", idx + 1) not in (None, idx + 1):
            return None
        # a grid built around the wrong place (stale IslandPos race) does not contain the dock: ignore it
        isl = world.ISLANDS[idx]
        if not (g.x0 - 5 <= isl.player_spawn[0] <= g.x0 + g.nx * g.cell + 5 and g.z0 - 5 <= isl.player_spawn[2] <= g.z0 + g.nz * g.cell + 5):
            log.warning("boat2: nav grid of island %d does not contain the player spawn (x0 %.0f z0 %.0f) - ignored", idx + 1, g.x0, g.z0)
            return None
        return g
    except Exception as e:
        log.warning("boat2: no nav grid for island %d: %s", idx + 1, e)
        return None


def find_berth(m: IslandModel, grid=None, *, dock_xz: Optional[Tuple[float, float]] = None, spawn_xz: Optional[Tuple[float, float]] = None,
               n_alt: int = 3) -> List[dict]:
    """Bow-in berths, best first (docs section 2).  Pure function of the depth maps (+ the nav grid for the landing check)."""
    isl = world.ISLANDS[m.idx]
    K = dock_xz or (isl.boat_spawn[0], isl.boat_spawn[2])
    S = spawn_xz or (isl.player_spawn[0], isl.player_spawn[2])
    C = m.centre
    wy = m.fine.wy
    f = m.fine
    # candidate bow tips: shallow water (the bow may touch) within the search radius of the dock spawn or the player spawn, 1 m lattice
    jj, ii = np.nonzero((f.depth >= 0.2) & (f.depth <= 0.9))
    keep = ((ii % 2) == 0) & ((jj % 2) == 0)
    ii, jj = ii[keep], jj[keep]
    PX = f.x0 + ii * f.step
    PZ = f.z0 + jj * f.step
    near = (np.hypot(PX - K[0], PZ - K[1]) <= BERTH["search"]) | (np.hypot(PX - S[0], PZ - S[1]) <= BERTH["search"] * 0.8)
    PX, PZ = PX[near], PZ[near]
    if len(PX) == 0:
        return []
    reach = None
    if grid is not None:
        try:
            from . import nav
            cs = nav.nearest_cell(grid, S[0], S[1], max_dist=6.0)
            if cs is not None:
                reach = nav.reachable_mask(grid, (cs[0], cs[1])) & grid.ok & ~grid.blocked
        except Exception as e:
            log.warning("boat2.find_berth: reachability failed: %s", e)
            reach = None
    cands = []
    lims = {"prop": DEPTH["berth_prop"], "hull": DEPTH["berth_hull"], "fwdhull": DEPTH["berth_fwd"], "bow": DEPTH["berth_bow"]}
    names = list(FOOTPRINT)
    for k in range(len(PX)):
        pb = (float(PX[k]), float(PZ[k]))
        brg_c = bearing(pb, C)
        for off in np.arange(-BERTH["axis_tol"], BERTH["axis_tol"] + 0.1, 7.5):
            psi = (brg_c + float(off)) % 360.0
            fx, fz = fwd_vec(psi)
            ox, oz = pb[0] - BOW_TIP * fx, pb[1] - BOW_TIP * fz
            pts = [to_world(ox, oz, psi, FOOTPRINT[n][0], FOOTPRINT[n][1]) for n in names]
            dep = m.depth_pts(np.array([p[0] for p in pts]), np.array([p[1] for p in pts]))
            okp = all(dep[q] >= lims[FOOTPRINT[n][2]] for q, n in enumerate(names))
            if not okp:
                continue
            # drift: pushed 1.5 m further in (return force), the stern must still float
            dx, dz = ox + 1.5 * fx, oz + 1.5 * fz
            dp = [to_world(dx, dz, psi, FOOTPRINT[n][0], FOOTPRINT[n][1]) for n in ("prop", "tr_p", "tr_s")]
            ddep = m.depth_pts(np.array([p[0] for p in dp]), np.array([p[1] for p in dp]))
            if float(np.min(ddep)) < 1.0:
                continue
            # turning point: nearest point on the axis whose turning circle (BERTH['turn_r']) is deep everywhere
            LT = None
            for L in np.arange(BERTH["turn_min"], BERTH["turn_max"] + 0.1, 2.0):
                tx, tz = to_world(ox, oz, psi, 0.0, -float(L))
                if m.clear_at(DEPTH["turn"], tx, tz) >= BERTH["turn_r"]:
                    LT = float(L)
                    break
            if LT is None:
                continue
            # corridor behind the stern
            qs = np.arange(5.0, max(BERTH["corridor"], LT + 5.0) + 0.1, 3.0)
            cx_, cz_ = [], []
            for q in qs:
                for lat in (-BERTH["corridor_half"], 0.0, BERTH["corridor_half"]):
                    w = to_world(ox, oz, psi, lat, -q)
                    cx_.append(w[0])
                    cz_.append(w[1])
            if float(np.min(m.depth_pts(np.array(cx_), np.array(cz_)))) < DEPTH["corridor"]:
                continue
            # landing (bow tip + 0.9 .. 1.7 m): walkable, wadeable, reachable from the player spawn
            land = None
            for q in (0.9, 1.3, 1.7):
                lx, lz = pb[0] + q * fx, pb[1] + q * fz
                if grid is not None:
                    ix, iz = grid.cell_of(lx, lz)
                    if not grid.inside(ix, iz):
                        continue
                    okc = bool(grid.ok[iz, ix]) and (reach is None or bool(reach[iz, ix]))
                    h = float(grid.H[iz, ix])
                    if okc and wy - BERTH["landing_depth"] <= h <= wy + 0.45 + BERTH["landing_up"]:
                        land = (lx, h, lz)
                        break
                else:
                    dd = float(m.depth_pts(np.array([lx]), np.array([lz]))[0])
                    if -(0.45 + BERTH["landing_up"]) <= dd <= BERTH["landing_depth"]:
                        land = (lx, wy - dd, lz)
                        break
            if land is None:
                continue
            prop_d = float(dep[names.index("prop")])
            walk = hdist((land[0], land[2]), S)
            score = walk + 0.3 * hdist((ox, oz), K) + 0.4 * abs(float(off)) + 4.0 * max(0.0, 1.7 - prop_d) + 0.3 * LT
            T = to_world(ox, oz, psi, 0.0, -LT)
            G = to_world(ox, oz, psi, 0.0, -(LT + BERTH["gate_extra"]))
            cands.append({"score": round(score, 2), "bow_tip": [round(pb[0], 2), round(pb[1], 2)], "axis": round(psi, 1),
                          "origin": [round(ox, 2), round(oz, 2)], "turn_point": [round(T[0], 2), round(T[1], 2)], "turn_dist": LT,
                          "gate": [round(G[0], 2), round(G[1], 2)], "landing": [round(land[0], 2), round(land[1], 2), round(land[2], 2)],
                          "prop_depth": round(prop_d, 2), "bow_depth": round(float(dep[names.index("bow_tip")]), 2),
                          "min_hull_depth": round(float(min(dep[q] for q, n in enumerate(names) if FOOTPRINT[n][2] == "hull")), 2),
                          "walk_straight": round(walk, 1), "axis_off": float(off)})
    cands.sort(key=lambda c: c["score"])
    # walking length for the best few (nav A*) and re-rank
    if grid is not None and cands:
        try:
            from . import nav
            for c in cands[:8]:
                p = nav.find_path(grid, c["landing"], (S[0], world.ISLANDS[m.idx].player_spawn[1], S[1]))
                if p.get("ok"):
                    c["walk"] = round(float(p["length"]), 1)
                    c["score"] = round(c["score"] - c["walk_straight"] + c["walk"], 2)
                else:
                    c["walk"] = None
                    c["score"] += 50.0
            cands[:8] = sorted(cands[:8], key=lambda c: c["score"])
        except Exception as e:
            log.warning("boat2.find_berth: walk lengths failed: %s", e)
    out = []
    for c in cands:                                   # distinct alternates (>= 6 m apart)
        if all(hdist(c["bow_tip"], o["bow_tip"]) >= 6.0 for o in out):
            out.append(c)
        if len(out) >= n_alt + 1:
            break
    return out


def build_island_model(gc, idx: int, *, coarse_r: float = 270.0, coarse_step: float = 3.0, fine_r: float = 45.0, fine_step: float = 0.5,
                       grid="auto", save: bool = True) -> IslandModel:
    """Survey the LOADED island idx (read-only down rays: ~33 k coarse + ~33 k fine, ~2 s) and compute its berth."""
    s = _state(gc)
    if current_island(s) != idx or island_loading(s):
        raise RuntimeError("island %d is not the loaded scene (active %s)" % (idx + 1, current_island(s)))
    wy = water_y(s)
    isl = world.ISLANDS[idx]
    t0 = _now()
    coarse = SurveyJob(gc, isl.centre[0], isl.centre[1], coarse_r, coarse_step, wy).run()
    fc = ((isl.boat_spawn[0] + isl.player_spawn[0]) / 2.0, (isl.boat_spawn[2] + isl.player_spawn[2]) / 2.0)
    fine = SurveyJob(gc, fc[0], fc[1], fine_r, fine_step, wy).run()
    m = IslandModel(idx, coarse, fine, meta={"built": time.strftime("%Y-%m-%d %H:%M:%S"), "survey_secs": round(_now() - t0, 2)})
    g = _nav_grid(gc, idx) if grid == "auto" else grid
    bs = find_berth(m, g)
    m.berth = bs[0] if bs else None
    m.alternates = bs[1:]
    m.meta["nav_grid"] = g is not None
    m.meta["secs"] = round(_now() - t0, 2)
    if m.berth is None:
        log.error("boat2: island %d: NO bow-in berth found (depth/landing constraints) - docking falls back to the dock spawn", idx + 1)
    else:
        log.info("boat2: island %d berth: bow tip %s axis %.0f, prop depth %.1f m, turn point %s, landing %s (walk %s m), %.1f s", idx + 1,
                 m.berth["bow_tip"], m.berth["axis"], m.berth["prop_depth"], m.berth["turn_point"], m.berth["landing"],
                 m.berth.get("walk", m.berth.get("walk_straight")), m.meta["secs"])
    if save:
        save_model(m)
    return m


def island_model(gc, idx: int, *, verify: bool = True) -> IslandModel:
    """Cached model of island idx (checked against the live scene by a few probe rays when it is loaded), else a fresh survey."""
    m = load_model(idx)
    s = _state(gc)
    loaded = current_island(s) == idx and not island_loading(s)
    if m is not None and (not verify or not loaded or _fingerprint_ok(gc, m, water_y(s))):
        return m
    if not loaded:
        if m is not None:
            return m
        raise RuntimeError("no model for island %d and it is not loaded" % (idx + 1))
    return build_island_model(gc, idx)


def _fingerprint_ok(gc, m: IslandModel, wy: float, n: int = 16) -> bool:
    rng = np.random.default_rng(idx_seed(m.idx))
    iz = rng.integers(0, m.fine.nz, n)
    ix = rng.integers(0, m.fine.nx, n)
    pts = [m.fine.xz_of(int(a), int(b)) for a, b in zip(ix, iz)]
    try:
        live = probe_depths(gc, pts, wy)
    except Exception as e:
        log.warning("boat2: fingerprint probe failed: %s", e)
        return True
    ref = [float(m.fine.depth[int(b), int(a)]) for a, b in zip(ix, iz)]
    good = sum(1 for a, b in zip(live, ref) if abs(min(a, 20.0) - min(b, 20.0)) < 0.4)
    ok = good >= 0.75 * n
    if not ok:
        log.warning("boat2: island %d model does not match the scene (%d/%d probes) -> resurvey", m.idx + 1, good, n)
    return ok


def idx_seed(idx: int) -> int:
    return 1000 + idx


def _nav_grid_cached(idx: int):
    """The CACHED grid of island idx (no build, no fingerprint) or None - for passive surveys that must not write nav caches."""
    try:
        from . import nav
        for c in (0.5, 0.25, 1.0):
            path = nav.grid_path(idx + 1, c)
            if os.path.exists(path):
                g = nav.NavGrid.load(path)
                isl = world.ISLANDS[idx]
                if g is not None and g.x0 - 5 <= isl.player_spawn[0] <= g.x0 + g.nx * g.cell + 5 and g.z0 - 5 <= isl.player_spawn[2] <= g.z0 + g.nz * g.cell + 5:
                    return g
    except Exception as e:
        log.warning("boat2: cached nav grid of island %d unusable: %s", idx + 1, e)
    return None


def survey_island(gc, idx: int) -> dict:
    """Recorder hook (tools/boat2_record.py --survey): build + cache the model of the loaded island; read-only (uses only an existing nav
    cache for the landing check, never builds one)."""
    t0 = _now()
    try:
        m = build_island_model(gc, idx, grid=_nav_grid_cached(idx))
        return _ok(file=model_paths(idx)[0], secs=_now() - t0, berth=m.berth)
    except Exception as e:
        return _fail("survey failed: %s" % e)


# ------------------------------------------------------------------------------------------------------------ driving context
class _Ctx:
    """Everything a driving loop needs; `poll()` is the ONLY way loops read the game while driving (it also runs the view follow)."""

    def __init__(self, gc, phys: Optional[Phys] = None, trace: Optional[list] = None):
        self.gc = gc
        self.helm = Helm(gc)
        self.view = ViewFollow(gc)
        s = _state(gc)
        b = s.get("boat") or {}
        self.phys = phys or phys_for(b.get("motor_index"))
        self.obs = Observer(self.phys)
        self.wy = water_y(s)
        self.stats = dict(unpins=0, replans=0, hazards=0, stuck=0, teleports=0)
        self.maps: List[object] = []                   # IslandModel / DepthMap objects with depth_pts(xs, zs)
        self.trace = trace
        self.s, self.b, self.est = s, b, None
        self.t0 = _now()

    def depth_pts(self, xs, zs) -> np.ndarray:
        out = np.full(np.shape(xs), DepthMap.OUTSIDE, dtype=np.float32)
        for m in self.maps:
            d = m.depth_pts(xs, zs)
            out = np.minimum(out, d)
        return out

    def clear_at(self, x: float, z: float, thr: float = DEPTH["route"]) -> float:
        """Distance (m) to water shallower than thr according to the static maps (40 = open water / unknown)."""
        best = 40.0
        for m in self.maps:
            if isinstance(m, IslandModel):
                best = min(best, m.clear_at(thr, x, z))
            elif m.inside(x, z):
                best = min(best, m.clear_at(thr, x, z))
        return best

    def poll(self) -> Tuple[dict, dict, BState]:
        s = _state(self.gc)
        now = _now()
        b = s.get("boat") or {}
        if b.get("pos") is None:
            raise RuntimeError("no boat in state")
        est = self.obs.update(b, now)
        self.view.update(s, est.psi, est.r, now)
        self.s, self.b, self.est = s, b, est
        return s, b, est

    def command(self, y: float, steer: float):
        ready = bool(self.b.get("motor_ready_for_throttle", True)) if self.b else True
        yy, xk = self.helm.apply(y, steer, ready)
        self.obs.keys_applied(yy, xk)

    def release(self):
        self.helm.release()
        self.obs.keys_applied(0, 0)

    def guard(self) -> Optional[str]:
        s, b = self.s, self.b or {}
        if not b.get("driving_locally"):
            return "no longer driving"
        if (s.get("player") or {}).get("dead"):
            return "player dead"
        if s.get("other_players_present"):
            return "other players present"
        return None

    def log_row(self, tag: str, **kw):
        if self.trace is not None and self.est is not None:
            e = self.est
            self.trace.append(dict(t=round(_now() - self.t0, 2), tag=tag, x=round(e.x, 2), z=round(e.z, 2), psi=round(e.psi, 1), r=round(e.r, 1),
                                   v=round(math.hypot(e.vx, e.vz), 2), y=self.helm.y, xk=self.helm.xk, **kw))


def steer_law(err: float, r: float, alpha: float, spd: float, s_now: float, y_exp: float, p: Phys, gain: float = 1.0) -> float:
    """Heading loop (the inverted-pendulum part, docs section 3): yaw-rate reference from the heading error, the yaw rate predicted through the
    motor-angle lag, dynamic inversion of r' = b y sin(s dmax) - d r, a key lead over the SmoothDamp.  No thrust -> no yaw moment -> 0."""
    if abs(y_exp) < 0.08:
        return 0.0
    rmax = CTRL.rmax if spd > 2.0 else CTRL.rmax_slow
    r_ref = _clamp(CTRL.kpsi * err, -rmax, rmax)
    r_pred = r + _clamp(alpha, -150.0, 150.0) * CTRL.lead
    need = CTRL.kr * (r_ref - r_pred) + p.d * r
    amax = p.yaw_acc * _clamp(gain, 0.35, 1.4)
    smax = math.sin(math.radians(p.steer_deg))
    sv = _clamp(need / (amax * y_exp), -smax, smax)
    s_cmd = math.degrees(math.asin(sv)) / p.steer_deg
    return _clamp(s_cmd + CTRL.key_lead * (s_cmd - s_now), -1.0, 1.0)


def heading_control(ctx: _Ctx, psi_d: float, y_exp: float) -> float:
    e = ctx.est
    return steer_law(_adiff(psi_d, e.psi), e.r, ctx.obs.alpha, math.hypot(e.vx, e.vz), e.s, y_exp, ctx.phys, ctx.obs.gain)


def thrust_guidance(e: BState, p: Phys, chi_d: float, U_d: float, rev: bool, max_offset: Optional[float] = None) -> Tuple[float, float]:
    """No keel = hovercraft: the hull accelerates along the thrust, so the bow (the stern when reversing) is pointed along the acceleration the
    velocity needs, a = c v_d + kv (v_d - v) (this is the drift compensation), capped to +-max_offset from the course and faded out when the
    acceleration points backwards; the throttle is a projected on the hull axis; small decelerations coast (the drag alone is c v), only strong
    ones thrust backwards.  Returns (psi_d, y)."""
    cx, cz = fwd_vec(chi_d)
    vdx, vdz = U_d * cx, U_d * cz
    ax = p.c * vdx + CTRL.kv * (vdx - e.vx)
    az = p.c * vdz + CTRL.kv * (vdz - e.vz)
    amax = p.force / p.mass if p.force > 0 else 1.0
    along = ax * cx + az * cz
    mag = math.hypot(ax, az)
    travel = chi_d
    if mag > 1e-6:
        w = _clamp((along / mag + 0.1) / 0.5, 0.0, 1.0)
        mo = CTRL.max_offset if max_offset is None else max_offset
        travel = (chi_d + w * _clamp(_adiff(math.degrees(math.atan2(ax, az)), chi_d), -mo, mo)) % 360.0
    psi_d = (travel + 180.0) % 360.0 if rev else travel
    fx, fz = fwd_vec(psi_d)
    y = _clamp((ax * fx + az * fz) / amax, -1.0, 1.0)
    sg = -1.0 if rev else 1.0
    if -0.4 < y * sg < 0.0:
        y = 0.0
    return psi_d, y


def _limits(exempt: Sequence[str] = ()) -> Dict[str, float]:
    lim = {n: DEPTH[FOOTPRINT[n][2]] for n in FOOTPRINT}
    for n in FOOTPRINT:
        if FOOTPRINT[n][2] in exempt or n in exempt:
            lim[n] = -99.0
    return lim


def _footprint_depths(ctx: _Ctx, x: float, z: float, psi: float) -> Dict[str, float]:
    names = list(FOOTPRINT)
    pts = [to_world(x, z, psi, FOOTPRINT[n][0], FOOTPRINT[n][1]) for n in names]
    d = ctx.depth_pts(np.array([p[0] for p in pts]), np.array([p[1] for p in pts]))
    return {n: float(d[k]) for k, n in enumerate(names)}


def footprint_clear(ctx: _Ctx, x: float, z: float, psi: float) -> float:
    """Smallest distance (m, static maps) from any hull footprint point to water shallower than the hull limit or to a wall / land."""
    return min(ctx.clear_at(px, pz, thr=DEPTH["hull"]) for px, pz in footprint_world(x, z, psi).values())


def _predict_escape(ctx: _Ctx, y: float, psi_d: float, *, T: float = 2.0, dt: float = 0.1, steer: Optional[float] = None) -> Optional[Tuple[float, float]]:
    """Escape-mode check (the hull starts next to a pier / shore): the move is fine as long as the footprint does not get CLOSER to obstacles
    than now (or stays >= 0.6 m away).  Returns (t, clearance) of the first violation, else None.  steer=None: the real heading law on psi_d."""
    if not ctx.maps:
        return None
    b = ctx.est.copy()
    c_now = footprint_clear(ctx, b.x, b.z, b.psi)
    alpha = ctx.obs.alpha
    for k in range(1, int(T / dt) + 1):
        sc = steer if steer is not None else steer_law(_adiff(psi_d, b.psi), b.r, alpha, math.hypot(b.vx, b.vz), b.s, y, ctx.phys, ctx.obs.gain)
        r0 = b.r
        b = model_step(b, y, sc, ctx.phys, dt)
        alpha = (b.r - r0) / dt
        if k % 2 == 0:
            c = footprint_clear(ctx, b.x, b.z, b.psi)
            if c < 0.6 and c < c_now - 0.15:
                return (k * dt, c)
    return None


def _predict_hazard(ctx: _Ctx, y: float, psi_d: float, *, T: float = 2.0, dt: float = 0.1, exempt: Sequence[str] = ()) -> Optional[Tuple[float, str, float]]:
    """Roll the model T s ahead with the current throttle and the real heading law on psi_d; returns (t, point, depth) of the first footprint point
    that would get shallower than its limit (and shallower than it is now - leaving shallows is always allowed), else None."""
    if not ctx.maps:
        return None
    lim = _limits(exempt)
    b = ctx.est.copy()
    now_d = _footprint_depths(ctx, b.x, b.z, b.psi)
    steps = int(T / dt)
    alpha = ctx.obs.alpha
    for k in range(1, steps + 1):
        sc = steer_law(_adiff(psi_d, b.psi), b.r, alpha, math.hypot(b.vx, b.vz), b.s, y, ctx.phys, ctx.obs.gain)
        r0 = b.r
        b = model_step(b, y, sc, ctx.phys, dt)
        alpha = (b.r - r0) / dt
        if k % 2 == 0 or k == steps:
            d = _footprint_depths(ctx, b.x, b.z, b.psi)
            for n, v in d.items():
                if v < lim[n] - 0.05 and v < now_d[n] - 0.1:
                    return (k * dt, n, v)
    return None


def _brake(ctx: _Ctx, max_secs: float = 2.0, below: float = 0.4) -> None:
    """Thrust against the current motion along the hull axis until slow (every tick through poll -> view follow)."""
    t0 = _now()
    while _now() - t0 < max_secs:
        _s, _b, e = ctx.poll()
        fx, fz = fwd_vec(e.psi)
        u = e.vx * fx + e.vz * fz
        if abs(u) < below:
            break
        ctx.command(-1.0 if u > 0 else 1.0, 0.0)
        _sleep(TICK)
    ctx.release()


def _route_len(route, i: int, pos) -> float:
    if i >= len(route):
        return 0.0
    return hdist(pos, route[i]) + sum(hdist(route[k], route[k + 1]) for k in range(i, len(route) - 1))


def _fan_heading(ctx: _Ctx, pos, desired: float, speed: float) -> Tuple[float, str]:
    """Open-sea obstacle fan (mini islands, unknown rocks): sphere casts at hull depth + depth probes; smallest clear deviation."""
    gc, wy = ctx.gc, ctx.wy
    L = _clamp(12.0 * speed, 60.0, 200.0)
    offs = [0] + [o for k in range(1, 7) for o in (10 * k, -10 * k)]
    rays, meta = [], []
    for a in offs:
        h = math.radians(desired + a)
        sx, cz = math.sin(h), math.cos(h)
        rays.append({"from": [pos[0], wy - 0.6, pos[1]], "to": [pos[0] + sx * L, wy - 0.6, pos[1] + cz * L], "radius": 1.6, "mask": "level"})
        meta.append((a, "cast", L))
        for d in (15.0, 30.0, 50.0, 75.0, 105.0, 140.0, 180.0):
            if d <= L:
                rays.append({"from": [pos[0] + sx * d, wy + 40.0, pos[1] + cz * d], "dir": [0, -1, 0], "mask": "level", "max": 160.0})
                meta.append((a, "depth", d))
    try:
        res = gc.call("raycast", rays=rays[:256])["results"]
    except Exception as e:
        log.warning("boat2: fan raycast failed: %s", e)
        return desired, "direct"
    clear = {a: L for a in offs}
    for (a, kind, d), r in zip(meta, res):
        if kind == "cast":
            if r.get("hit"):
                clear[a] = min(clear[a], float(r.get("dist", 0.0)))
        elif r.get("hit") and float(r["point"][1]) > wy - DEPTH["open"]:
            clear[a] = min(clear[a], d - 5.0)
    if clear[0] >= L - 0.5:
        return desired, "direct"
    for a in sorted(offs, key=lambda q: (abs(q), q)):
        if clear[a] >= L - 0.5 and min(clear.get(a - 10, L), clear.get(a + 10, L)) >= 0.5 * L:
            return (desired + a) % 360.0, "detour"
    best = max(offs, key=lambda q: (clear[q], -abs(q)))
    return (desired + best) % 360.0, "blocked"


def follow(ctx: _Ctx, route: List[Tuple[float, float]], *, mode: str = "fwd", vmax: float = SPEEDS["cruise"], end_speed: float = 0.0,
           seg_clear: Optional[List[float]] = None, accept: Optional[float] = None, stop_when: Optional[Callable[[dict], bool]] = None,
           budget: float = 120.0, phase: str = "route", exempt: Sequence[str] = (), safety: bool = True, fan: bool = False,
           on_tick: Optional[Callable[["_Ctx"], Optional[str]]] = None) -> dict:
    """Track a polyline (forward, or stern-first with mode='rev') with LOS guidance, drift compensation, the predictive heading loop, a speed
    profile (corner + stop limits), the predictive safety filter, the open-sea fan (fan=True) and the progress watchdog.
    Returns {ok, reason ('done' | 'stopped' | 'hook:<x>' | 'hazard' | 'stuck' | 'propeller_dry' | 'timeout' | guard reasons), secs, path, ...}."""
    t0 = _now()
    rev = mode == "rev"
    i = 1
    path = 0.0
    last = None
    safety_t = -1e9
    fan_t = -1e9
    fan_h, fan_hold = None, 0.0
    dry_since = None
    pivoted = False
    slow_until = -1e9
    escape = False
    if ctx.maps and ctx.est is not None:
        c0 = footprint_clear(ctx, ctx.est.x, ctx.est.z, ctx.est.psi)
        escape = c0 < 2.5
        if escape:
            log.info("boat2.%s: hull %.1f m from a pier / shore -> escape mode (moves must not get closer)", phase, c0)
    still_since = None
    best_rem, best_t = None, t0
    try:
        while True:
            now = _now()
            if now - t0 > budget:
                return _fail("timeout", phase=phase, secs=now - t0, path=path, wp=i)
            s, b, e = ctx.poll()
            g = ctx.guard()
            if g:
                return _fail(g, phase=phase, secs=now - t0)
            pos = (e.x, e.z)
            if last is not None:
                path += hdist(last, pos)
            last = pos
            if stop_when is not None and stop_when(s):
                return _ok(reason="stopped", phase=phase, secs=now - t0, path=path, wp=i)
            if on_tick is not None:
                hk = on_tick(ctx)
                if hk:
                    return _ok(reason="hook:%s" % hk, phase=phase, secs=now - t0, path=path, wp=i)
            spd = math.hypot(e.vx, e.vz)
            fx, fz = fwd_vec(e.psi)
            u_f = e.vx * fx + e.vz * fz
            u = -u_f if rev else u_f
            acc_i = accept if accept is not None else max(4.0, 0.8 * spd)
            # segment bookkeeping
            while i < len(route) - 1:
                a_, b_ = route[i - 1], route[i]
                L2 = max(1e-6, (b_[0] - a_[0]) ** 2 + (b_[1] - a_[1]) ** 2)
                t = ((pos[0] - a_[0]) * (b_[0] - a_[0]) + (pos[1] - a_[1]) * (b_[1] - a_[1])) / L2
                if t >= 1.0 or hdist(pos, b_) <= acc_i:
                    i += 1
                else:
                    break
            a_, b_ = route[i - 1], route[i]
            seg_b = bearing(a_, b_)
            L = max(1e-6, hdist(a_, b_))
            tx, tz = (b_[0] - a_[0]) / L, (b_[1] - a_[1]) / L
            along = (pos[0] - a_[0]) * tx + (pos[1] - a_[1]) * tz
            e_ct = (pos[0] - a_[0]) * tz - (pos[1] - a_[1]) * tx           # + = starboard of the track
            rem = max(0.0, L - along) + sum(hdist(route[k], route[k + 1]) for k in range(i, len(route) - 1))
            end_acc = accept if accept is not None else (max(3.0, 0.6 * spd) if end_speed > 0.5 else 1.5)
            if i == len(route) - 1 and (rem <= end_acc or along >= L):
                if end_speed <= 0.5:
                    _brake(ctx)
                return _ok(reason="done", phase=phase, secs=now - t0, path=path, wp=i, end_dist=hdist(pos, route[-1]))
            # desired course (LOS) + open-sea fan
            look = _clamp(CTRL.los_base + CTRL.los_k * spd, CTRL.los_min, CTRL.los_max)
            chi_d = (seg_b + math.degrees(math.atan2(-e_ct, look))) % 360.0
            if fan and not rev and spd > 3.0:
                if now - fan_t >= 0.5:
                    fan_t = now
                    h_, st_ = _fan_heading(ctx, pos, chi_d, spd)
                    if st_ != "direct":
                        fan_h, fan_hold = h_, now + 2.0
                        log.info("boat2.%s: obstacle ahead -> %s %.0f deg (course %.0f)", phase, st_, h_, chi_d)
                    elif now > fan_hold:
                        fan_h = None
                if fan_h is not None:
                    chi_d = fan_h
            # speed target: segment limit, corner limit, stop profile
            U_d = vmax
            if ctx.maps:                                               # near shallows: slow down by the clearance 1.5 s ahead
                cl_here = ctx.clear_at(e.x + 1.5 * e.vx, e.z + 1.5 * e.vz)
                U_d = min(U_d, _clamp(0.8 * cl_here + 1.0, 2.5, vmax))
            if slow_until > now:
                U_d = min(U_d, 2.0)
            if i < len(route) - 1:
                turn = abs(_adiff(bearing(route[i], route[i + 1]), seg_b))
                cl = seg_clear[i] if seg_clear is not None and i < len(seg_clear) else 15.0
                Uc = min(cl / (1.33 * math.sin(math.radians(min(turn, 90.0))) + 0.05),          # the slide must stay in clear water
                         ctx.phys.top_speed * (1.0 - 0.75 * _clamp((turn - 20.0) / 160.0, 0.0, 1.0)))  # and the turn must fit
                Uc = _clamp(Uc, 2.5, vmax)
                dc = max(0.0, L - along)
                U_d = min(U_d, math.sqrt(Uc * Uc + 2.0 * CTRL.brake_dec * dc))
            U_d = min(U_d, math.sqrt(end_speed * end_speed + 2.0 * CTRL.brake_dec * rem))
            if rev:
                U_d = min(U_d, SPEEDS["reverse"])
            # hovercraft guidance: point the thrust where the hull must accelerate (drift compensation), throttle = its projection on the axis
            psi_d, y = thrust_guidance(e, ctx.phys, chi_d, U_d, rev)
            err = _adiff(psi_d, e.psi)
            if not pivoted and spd < 2.0 and abs(err) > (30.0 if ctx.maps and ctx.clear_at(e.x, e.z) < 30.0 else 75.0):
                pivoted = True                                         # pointing the wrong way at a standstill: turn on the spot first
                log.info("boat2.%s: bow %.0f deg off the route at %.1f m/s -> pivot first", phase, err, spd)
                rp = pivot(ctx, psi_d)
                if not rp["ok"] and rp["reason"] in _GUARD_REASONS:
                    return _fail(rp["reason"], phase=phase, secs=_now() - t0)
                best_rem, best_t = None, _now()
                continue
            pivoted = pivoted or spd >= 2.0
            sg = -1.0 if rev else 1.0
            if abs(err) > 30.0 and y * sg >= 0.0 and u < U_d + 1.0:
                y = 0.35 * sg                  # far off the heading: just enough thrust for the yaw moment (full thrust would push the hull sideways)
            duty = y * sg
            steer = heading_control(ctx, psi_d, y)
            # predictive safety filter (escape mode while the hull is within 2.5 m of a pier / shore: only moves that do not get closer)
            if safety and now - safety_t >= 0.25:
                safety_t = now
                if escape and ctx.maps and footprint_clear(ctx, e.x, e.z, e.psi) > 3.0:
                    escape = False
                    log.info("boat2.%s: clear of the pier / shore -> normal safety filter", phase)
                if escape:
                    hz = None
                    he = _predict_escape(ctx, y, psi_d)
                    if he is not None:
                        hz = (he[0], "footprint", he[1])
                else:
                    hz = _predict_hazard(ctx, y, psi_d, exempt=exempt)
                if hz is not None and (hz[0] <= 1.0 or (slow_until > now and hz[0] <= 1.5)):
                    ctx.stats["hazards"] += 1
                    log.warning("boat2.%s: predicted contact in %.1f s (%s at %.2f m) at %s psi %.0f v %.1f -> brake", phase, hz[0], hz[1], hz[2],
                                tuple(round(v, 1) for v in pos), e.psi, spd)
                    _brake(ctx)
                    return _fail("hazard", phase=phase, secs=_now() - t0, path=path, wp=i, point=hz[1], depth=hz[2], pos=pos)
                if hz is not None:
                    if slow_until <= now:
                        log.info("boat2.%s: contact predicted in %.1f s (%s %.2f m) -> slowing down", phase, hz[0], hz[1], hz[2])
                    slow_until = now + 2.0
                    y = min(y, 0.0) if not rev else max(y, 0.0)
            ctx.command(y, steer)
            ctx.log_row(phase, psi_d=round(psi_d, 1), U_d=round(U_d, 2), ect=round(e_ct, 2), wp=i)
            # watchdog: physically stuck (thrust but no motion) / orbiting (no progress along the route)
            if abs(duty) >= 0.3 and spd < 0.6 and now - t0 > 2.5:
                still_since = still_since or now
                if now - still_since >= 3.0:
                    ctx.stats["stuck"] += 1
                    log.warning("boat2.%s: thrust but no motion for 3 s at %s (propeller %s) -> stuck", phase, tuple(round(v, 1) for v in pos),
                                b.get("propeller_in_water"))
                    ctx.release()
                    return _fail("stuck", phase=phase, secs=now - t0, path=path, wp=i, pos=pos)
            else:
                still_since = None
            if best_rem is None or rem < best_rem - 2.0:
                best_rem, best_t = rem, now
            elif now - best_t > 12.0:
                log.warning("boat2.%s: no progress along the route for 12 s at %s (%.0f m left) -> re-plan", phase, tuple(round(v, 1) for v in pos), rem)
                ctx.release()
                return _fail("no_progress", phase=phase, secs=now - t0, path=path, wp=i, pos=pos)
            if not b.get("propeller_in_water", True) and abs(duty) > 0.2:
                dry_since = dry_since or now
                if now - dry_since > 3.0 and ctx.obs.wet_frac(3.0) < 0.3:
                    ctx.release()
                    return _fail("propeller_dry", phase=phase, secs=now - t0, path=path, wp=i, pos=pos)
            else:
                dry_since = None
            _sleep(TICK)
    finally:
        ctx.release()


# ------------------------------------------------------------------------------------------------------------ manoeuvres
def assess(ctx: _Ctx) -> dict:
    """Live footprint depths (one raycast call) + depths 3 / 6 m beyond the bow and the stern.  kind: free | bow_aground | stern_aground | aground."""
    _s, b, e = ctx.poll()
    names = list(FOOTPRINT)
    pts = [to_world(e.x, e.z, e.psi, FOOTPRINT[n][0], FOOTPRINT[n][1]) for n in names]
    extra = [to_world(e.x, e.z, e.psi, 0.0, BOW_TIP + 3.0), to_world(e.x, e.z, e.psi, 0.0, BOW_TIP + 6.0),
             to_world(e.x, e.z, e.psi, 0.0, PROP_Z - 3.0), to_world(e.x, e.z, e.psi, 0.0, PROP_Z - 6.0)]
    ring = [(e.x + r_ * math.sin(math.radians(a_)), e.z + r_ * math.cos(math.radians(a_))) for r_ in (7.0, 12.0) for a_ in range(0, 360, 22)]
    cols = probe_columns(ctx.gc, pts + extra + ring, ctx.wy)
    eff = [c[0] for c in cols]
    bed = [c[1] for c in cols]
    rd = bed[len(pts) + len(extra):]                      # the shore = shallow SEA FLOOR (a pier deck over deep water is not a shore)
    d = bed[:len(pts) + len(extra)]
    fp = {n: d[k] for k, n in enumerate(names)}           # grounding: sea floor under the hull
    fpe = {n: eff[k] for k, n in enumerate(names)}        # contact with structures (pier decks, land)
    de = eff[:len(pts) + len(extra)]
    ahead, behind = min(de[-4], de[-3]), min(de[-2], de[-1])
    # up-slope ("towards the shore"): the direction of the shallowest probes on the ring; None in open water
    up = None
    shallow = [(max(0.0, DEPTH["turn"] + 1.0 - min(v, 9.0)), a_) for v, (r_, a_) in zip(rd, [(r_, a_) for r_ in (7.0, 12.0) for a_ in range(0, 360, 22)])]
    sx_ = sum(w * math.sin(math.radians(a_)) for w, a_ in shallow)
    sz_ = sum(w * math.cos(math.radians(a_)) for w, a_ in shallow)
    if math.hypot(sx_, sz_) > 0.5:
        up = math.degrees(math.atan2(sx_, sz_)) % 360.0
    fp = {n: (99.0 if fpe[n] < -0.3 else v) for n, v in fp.items()}  # structure, not sea floor: excluded from the grounding test (Island 4 pier)
    bow_low = min(fp["bow"], fp["bow_tip"]) < 0.35 or min(fp["fwd_p"], fp["fwd_s"]) < DRAFT + 0.1      # the bow bottom is 0.25 m higher
    stern_low = min(fp["tr_p"], fp["tr_s"]) < DRAFT + 0.1                                               # the propeller itself has no collider
    mid_low = min(fp["mid_p"], fp["mid_s"], fp["aft_p"], fp["aft_s"]) < DRAFT + 0.1
    wet = bool(b.get("propeller_in_water", True))
    kind = "free"
    if stern_low or not wet:
        kind = "stern_aground"
    elif bow_low and not mid_low:
        kind = "bow_aground"
    elif mid_low or bow_low:
        kind = "aground"
    walls = sorted(n for n in names if fpe[n] < -0.3)        # over a pier deck / quay (a floating hull cannot be ON ground 0.3 m above water)
    return {"kind": kind, "footprint": {k: round(v, 2) for k, v in fp.items()}, "ahead": round(ahead, 2), "behind": round(behind, 2), "wet": wet,
            "pos": (e.x, e.z), "psi": e.psi, "up": None if up is None else round(up, 1), "shore_err": None if up is None else round(_adiff(up, e.psi), 1),
            "walls": walls}


def unpin(ctx: _Ctx, why: str = "") -> dict:
    """Unified un-beaching: thrust towards the deeper end, continuously long enough to catch a wave crest (the propeller flickers), then the
    other way, then a wiggle.  ok when moved >= 2.5 m with the hull over >= 0.9 m of water and the propeller wet.  'dead_helm' when the
    propeller never touched the water."""
    ctx.stats["unpins"] += 1
    a = assess(ctx)
    if a["shore_err"] is not None:
        first = "rev" if abs(a["shore_err"]) <= 90.0 else "fwd"         # move the end that points away from the shore outwards
    else:
        first = "fwd" if a["ahead"] > a["behind"] else "rev"
    other = "rev" if first == "fwd" else "fwd"
    log.warning("boat2.unpin (%s): %s, shore at %s deg off the bow, ahead %.1f m / behind %.1f m deep, propeller %s -> %s first", why, a["kind"],
                a["shore_err"], a["ahead"], a["behind"], a["wet"], first)
    t0 = _now()
    wet_seen = a["wet"]
    start = a["pos"]
    tries = [(first, UNPIN["hold"], False), (other, UNPIN["other"], False), (first, UNPIN["wiggle"], True)]
    try:
        for dirn, hold, wiggle in tries:
            t1 = _now()
            probe_t = -1e9
            while _now() - t1 < hold:
                _s, b, e = ctx.poll()
                g = ctx.guard()
                if g:
                    return _fail(g, secs=_now() - t0)
                wet_seen = wet_seen or bool(b.get("propeller_in_water", True))
                st = 0.0
                if wiggle:
                    st = 1.0 if int((_now() - t1) / 1.5) % 2 == 0 else -1.0
                ctx.command(1.0 if dirn == "fwd" else -1.0, st)
                moved = hdist(start, (e.x, e.z))
                if moved >= UNPIN["moved"] and b.get("propeller_in_water", True) and _now() - probe_t > 0.5:
                    probe_t = _now()
                    fp = probe_depths(ctx.gc, list(footprint_world(e.x, e.z, e.psi, ("prop", "tr_p", "tr_s", "mid_p", "mid_s", "aft_p", "aft_s")).values()), ctx.wy,
                                      kind="bed")
                    if min(fp) >= UNPIN["free_depth"]:
                        ctx.release()
                        _brake(ctx, max_secs=1.2)
                        log.info("boat2.unpin: free after %.1f s (%s%s, moved %.1f m, min depth %.1f m)", _now() - t0, dirn, " wiggle" if wiggle else "",
                                 moved, min(fp))
                        return _ok(secs=_now() - t0, direction=dirn, moved=moved)
                _sleep(TICK)
            ctx.release()
        if not wet_seen:
            return _fail("dead_helm", secs=_now() - t0, detail="propeller never under water: stern on the bottom", assess=a)
        return _fail("still aground", secs=_now() - t0, assess=a)
    finally:
        ctx.release()


PIVOT = dict(phase=1.5, umax=4.0, full=25.0)


def pivot(ctx: _Ctx, psi_target: float, *, tol: float = 12.0, budget: float = 25.0, safe: bool = True) -> dict:
    """Turn in a tight spot ("back and fill"): W with the helm over, then S with the helm the other way (the yaw moment flips with the thrust,
    so both phases turn the same way and the surges cancel).  Phases of 1.5 s, cut short at 4 m/s of surge.  Physics note: the deflected
    thrust pushes the hull sideways in BOTH phases (stern kick), so a 180 deg turn still slides ~10 m to the outside (swept radius ~15 m,
    docs section 1) - the berth's turning circle is sized for that."""
    t0 = _now()
    phase_y = 1.0
    phase_t = t0
    chk_t = -1e9
    try:
        while _now() - t0 < budget:
            _s, b, e = ctx.poll()
            g = ctx.guard()
            if g:
                return _fail(g, secs=_now() - t0)
            err = _adiff(psi_target, e.psi)
            if abs(err) <= tol and abs(e.r) < 15.0:
                ctx.release()
                _brake(ctx, max_secs=1.5)
                return _ok(secs=_now() - t0, err=err)
            fx, fz = fwd_vec(e.psi)
            u = e.vx * fx + e.vz * fz
            if _now() - phase_t >= PIVOT["phase"] or (phase_y > 0 and u > PIVOT["umax"]) or (phase_y < 0 and u < -PIVOT["umax"]):
                phase_y = -1.0 if u > 0.3 else 1.0 if u < -0.3 else -phase_y
                phase_t = _now()
            if abs(err) > PIVOT["full"]:
                st = (1.0 if err > 0 else -1.0) * phase_y
            else:
                st = heading_control(ctx, psi_target, phase_y)
            if safe and _now() - chk_t >= 0.25:
                chk_t = _now()
                he = _predict_escape(ctx, phase_y, psi_target, T=1.2, steer=st)
                if he is not None:
                    log.warning("boat2.pivot: the turn would sweep the hull into a pier / shore (%.1f m in %.1f s) -> stop", he[1], he[0])
                    ctx.release()
                    _brake(ctx, max_secs=1.5)
                    return _fail("hazard", secs=_now() - t0, err=err)
            ctx.command(phase_y, st)
            ctx.log_row("pivot", err=round(err, 1))
            _sleep(TICK)
        return _fail("pivot timeout", secs=_now() - t0, err=_adiff(psi_target, ctx.est.psi))
    finally:
        ctx.release()


def _turn_point_along(ctx: _Ctx, x: float, z: float, psi: float, sign: float, max_dist: float = 40.0) -> Optional[Tuple[float, float]]:
    """First point straight ahead (sign +1) / behind (sign -1) of the boat, 2 m steps, whose turning circle (BERTH['turn_r']) is >= DEPTH['turn']
    deep everywhere (static maps)."""
    for L in np.arange(4.0, max_dist + 0.1, 2.0):
        tx, tz = to_world(x, z, psi, 0.0, sign * float(L))
        if ctx.clear_at(tx, tz, thr=DEPTH["turn"]) >= BERTH["turn_r"]:
            return (tx, tz)
    return None


def _axis_free(ctx: _Ctx, x: float, z: float, psi: float, sign: float, max_d: float = 40.0) -> float:
    """Free straight run (m) along the hull axis ahead (+1, from the bow tip) / astern (-1, from the transom) for the hull width + 0.5 m:
    distance to the first sample (1 m steps, 3 across) with an effective depth below the hull limit (shoal, land, pier deck)."""
    start = BOW_TIP if sign > 0 else TRANSOM
    for q in np.arange(0.5, max_d + 0.1, 1.0):
        pts = [to_world(x, z, psi, lat, start + sign * float(q)) for lat in (-(HALF_BEAM + 0.5), 0.0, HALF_BEAM + 0.5)]
        d = ctx.depth_pts(np.array([p[0] for p in pts]), np.array([p[1] for p in pts]))
        if float(np.min(d)) < DEPTH["hull"]:
            return float(q) - 0.5
    return max_d


def leave(ctx: _Ctx, toward: Tuple[float, float]) -> dict:
    """Get from wherever the boat lies (berth, dock spawn, drifted) to a point where it can turn freely (a BERTH['turn_r'] circle of deep water),
    moving only straight along its own axis: bow towards the shore -> reverse out (stern first); stern towards the shore -> forward; lying
    broadside along the shore -> first pivot the BOW towards the shore (back-and-fill slides the hull away from it, the bow tip stays put), then
    reverse out.  Stern on the bottom / propeller dry -> unpin first.  The turn onto the exit course is done by follow() (pivot first)."""
    t0 = _now()
    legs = []
    a = assess(ctx)
    legs.append({"leg": "assess", "ok": True, "kind": a["kind"], "ahead": a["ahead"], "behind": a["behind"], "wet": a["wet"]})
    if a["shore_err"] is not None and 60.0 < abs(a["shore_err"]) < 120.0 and a["wet"] and a["kind"] != "free":
        # lying broadside along the shore (what the return force produces): turn the BOW towards the shore with back-and-fill - the deflected
        # thrust pushes the hull away from the shore in both phases while the bow tip stays nearly put - then reverse out like from a berth
        rp = pivot(ctx, a["up"], tol=25.0, budget=20.0)
        legs.append({"leg": "pivot_bow_in", **{k: rp.get(k) for k in ("ok", "reason", "secs")}})
        a = assess(ctx)
        legs.append({"leg": "assess", "ok": True, "kind": a["kind"], "ahead": a["ahead"], "behind": a["behind"], "wet": a["wet"], "shore_err": a["shore_err"]})
    if a["kind"] not in ("free", "bow_aground") and not (a["shore_err"] is not None and abs(a["shore_err"]) <= 60.0 and a["wet"]):
        ru = unpin(ctx, "leave")
        legs.append({"leg": "unpin", **{k: ru.get(k) for k in ("ok", "reason", "secs", "direction")}})
        if not ru["ok"]:
            return _fail("leave: %s" % ru["reason"], legs=legs, secs=_now() - t0)
        a = assess(ctx)
    _s, _b, e = ctx.poll()
    x, z, psi = e.x, e.z, e.psi
    if (a["kind"] == "bow_aground" or (a["shore_err"] is not None and abs(a["shore_err"]) <= 60.0)) and ctx.maps:
        a["behind"] = max(a["behind"], a["ahead"] + 0.01)           # bow towards the shore: always out stern first
    if not ctx.maps:
        return _ok(legs=legs, secs=_now() - t0, how="no map")
    if ctx.clear_at(x, z, thr=DEPTH["turn"]) >= BERTH["turn_r"]:
        return _ok(legs=legs, secs=_now() - t0, how="open water")
    rev = a["behind"] > a["ahead"]
    free_f, free_r = _axis_free(ctx, x, z, psi, 1.0), _axis_free(ctx, x, z, psi, -1.0)
    pref_rev = rev
    if (free_r if rev else free_f) < 6.0 and (free_f if rev else free_r) >= 6.0:
        rev = not rev                                        # that end is blocked (pier / shore right there): the other way out
    elif a["shore_err"] is None and a["kind"] == "free" and max(free_f, free_r) >= 6.0:
        rev = free_r > free_f                                # no shore around (pier in deep water): the longer free run
    log.info("boat2.leave: free %.0f m ahead / %.0f m astern, shore %s, walls %s -> %s", free_f, free_r, a["shore_err"], a.get("walls"),
             "astern" if rev else "ahead" + (" (preferred astern)" if pref_rev else ""))
    free = free_r if rev else free_f
    T = _turn_point_along(ctx, x, z, psi, -1.0 if rev else 1.0, max_dist=max(6.0, min(40.0, free)))
    if T is None:
        L = _clamp(free - 2.0, 4.0, 25.0)
        T = to_world(x, z, psi, 0.0, -L if rev else L)
        log.warning("boat2.leave: no deep turning circle within %.0f m %s - moving %.0f m", free, "astern" if rev else "ahead", L)
    name = "reverse_out" if rev else "forward_out"
    rr = follow(ctx, [(x, z), T], mode="rev" if rev else "fwd", vmax=SPEEDS["reverse"] if rev else 4.0, end_speed=0.0, phase=name,
                exempt=("bow", "fwdhull") if rev else ("prop",), budget=40.0)
    legs.append({"leg": name, **{k: rr.get(k) for k in ("ok", "reason", "secs", "path")}})
    if not rr["ok"] and rr["reason"] in _GUARD_REASONS:
        return _fail("leave: %s" % rr["reason"], legs=legs, secs=_now() - t0)
    if not rr["ok"]:
        ru = unpin(ctx, "%s %s" % (name, rr["reason"]))
        legs.append({"leg": "unpin", **{k: ru.get(k) for k in ("ok", "reason", "secs", "direction")}})
        if not ru["ok"]:
            return _fail("leave: %s: %s / %s" % (name, rr["reason"], ru["reason"]), legs=legs, secs=_now() - t0)
    return _ok(legs=legs, secs=_now() - t0, how="reverse" if rev else "forward")


def berth_final(ctx: _Ctx, berth: dict, budget: float = 40.0) -> dict:
    """Final approach along the berth axis from the turn point: 2 -> 1 m/s, throttle off at the coast point (coasting needs v / c metres),
    reverse-brake if the predicted coast overshoots, stop with the bow tip at the berth (a light bow touch is fine)."""
    O = tuple(berth["origin"])
    psi_b = float(berth["axis"])
    fx, fz = fwd_vec(psi_b)
    t0 = _now()
    still_t = None
    best_rem = 1e9
    touched = False
    probe_t = -1e9
    try:
        while _now() - t0 < budget:
            s, b, e = ctx.poll()
            g = ctx.guard()
            if g:
                return _fail(g, secs=_now() - t0)
            rel = (e.x - O[0], e.z - O[1])
            d_rem = -(rel[0] * fx + rel[1] * fz)
            e_ct = rel[0] * fz - rel[1] * fx
            u = e.vx * fx + e.vz * fz
            if _now() - probe_t > 0.3:
                probe_t = _now()
                bt = probe_depths(ctx.gc, [to_world(e.x, e.z, e.psi, 0.0, BOW_TIP - 0.3)], ctx.wy)[0]
                touched = touched or bt < DEPTH["berth_bow"]
            if u < 0.25 and (d_rem < 1.5 or touched):
                ctx.release()
                return _ok(reason="berthed", secs=_now() - t0, short=round(d_rem, 2), touched=touched, ect=round(e_ct, 2))
            U_d = _clamp(0.35 * d_rem + 0.6, SPEEDS["berth_min"], SPEEDS["berth"]) if d_rem > 0 else 0.0
            spd = math.hypot(e.vx, e.vz)
            chi = (psi_b + _clamp(math.degrees(math.atan2(-e_ct, max(8.0, 3.0 * spd + 5.0))), -12.0, 12.0)) % 360.0
            psi_d, y = thrust_guidance(e, ctx.phys, chi, U_d, False, max_offset=8.0)   # keep the hull on the axis (alignment beats drift)
            aligned = abs(e_ct) < 1.2 and abs(_adiff(psi_b, e.psi)) < 12.0
            coast = max(0.0, u) / ctx.phys.c
            if (d_rem <= coast + 0.3 and (aligned or d_rem < 3.0)) or touched:
                y = -1.0 if coast > d_rem + 0.8 and not touched else 0.0
            elif not aligned and abs(_adiff(psi_d, e.psi)) > 8.0 and u < U_d + 0.5:
                y = max(y, 0.3)                                        # keep steering authority until lined up with the axis
            # thrusting but not getting closer (bow on an unexpected shoal / rock): stop here
            if y > 0.15:
                if still_t is None or d_rem < best_rem - 0.5:
                    still_t, best_rem = _now(), d_rem
                elif _now() - still_t > 3.0:
                    ctx.release()
                    return _ok(reason="stopped_short", secs=_now() - t0, short=round(d_rem, 2), touched=touched, ect=round(e_ct, 2))
            else:
                still_t = None
            steer = heading_control(ctx, psi_d, y if abs(y) > 0.08 else 0.0)
            ctx.command(y, steer)
            ctx.log_row("berth", d_rem=round(d_rem, 2), ect=round(e_ct, 2), psi_d=round(psi_d, 1), ycmd=round(y, 2), st=round(steer, 2), U_d=round(U_d, 2))
            _sleep(TICK)
        return _ok(reason="berth timeout", secs=_now() - t0, short=None)
    finally:
        ctx.release()


# ------------------------------------------------------------------------------------------------------------ boarding / walking off
def board(gc, timeout: float = 45.0) -> dict:
    """Board and take the helm.  Bow-in berth: walk to the landing point in front of the bow, hop onto the bow (W + Space), E (out-of-reach
    interact on BoatInteractable is allowed).  Otherwise / on failure: the proven boat.board (walk / swim to the driver position)."""
    from . import boat as _b1
    s = _state(gc)
    b = s.get("boat")
    if not b:
        return _fail("no boat in state")
    if not boat_unlocked(s):
        return _fail("boat keys not earned")
    if is_driving(s):
        return _ok(already=True, how="already")
    if s.get("other_players_present"):
        return _fail("other players present")
    t0 = _now()
    try:
        r = _board_bow(gc, s)
        if r["ok"]:
            return r
        log.info("boat2.board: bow boarding not possible (%s) -> boat.board", r["reason"])
    except Exception as e:
        log.warning("boat2.board: bow boarding failed: %s -> boat.board", e)
        try:
            gc.key_up("W")
        except Exception as e2:
            log.error("boat2.board: key release failed: %s", e2)
    rb = _b1.board(gc, timeout=max(15.0, timeout - (_now() - t0)))
    rb.setdefault("how", "driver_pos")
    return rb


def _board_bow(gc, s: dict) -> dict:
    from . import economy, nav
    b = s["boat"]
    psi = heading(b)
    bx, bz = to_world(b["pos"][0], b["pos"][2], psi, 0.0, BOW_TIP)
    fx, fz = fwd_vec(psi)
    land = (bx + 1.1 * fx, bz + 1.1 * fz)
    idx = current_island(s)
    g = _nav_grid(gc, idx)
    if g is None:
        return _fail("no nav grid")
    c = nav.nearest_cell(g, land[0], land[1], max_dist=0.9)
    if c is None:
        return _fail("bow is not next to walkable ground")
    h = float(g.H[c[1], c[0]])
    if h < water_y(s) - BERTH["landing_depth"] - 0.1:
        return _fail("too deep in front of the bow")
    u = economy.unequip(gc)
    if not u["ok"]:
        return _fail("cannot empty hands", inner=u)
    lx, lz = g.xz_of(c[0], c[1])
    r = nav.nav_go_to(gc, (lx, h, lz), tol=0.9, timeout=30.0, teleport_fallback=False)
    if not r["ok"]:
        return _fail("cannot walk to the bow: %s" % r.get("reason"), inner=r)
    end = _now() + 7.0
    last_jump = -1e9
    gc.key_down("W")
    try:
        while _now() < end:
            st = _state(gc)
            p = st["player"]
            if p.get("on_boat"):
                break
            bb = st["boat"]
            ps = heading(bb)
            tx, tz = to_world(bb["pos"][0], bb["pos"][2], ps, 0.0, 0.5)        # aim at the deck centre
            gc.look_at(target=(tx, p["pos"][1], tz), wait=False, tolerance=3.0, timeout=0.5)
            if _now() - last_jump > 0.6 and hdist(xz(p["pos"]), (tx, tz)) < 5.5:
                gc.tap("Space", wait=False)
                last_jump = _now()
            _sleep(0.1)
    finally:
        gc.key_up("W")
    if not (_state(gc).get("player") or {}).get("on_boat"):
        return _fail("could not hop onto the bow")
    _sleep(0.3)
    try:
        gc.interact("BoatInteractable")
    except Exception as e:
        return _fail("interact boat failed: %s" % e)
    end = _now() + 6.0
    while _now() < end:
        bb = _state(gc).get("boat") or {}
        if bb.get("driving_locally") and bb.get("motor_ready_for_throttle"):
            return _ok(driving=True, how="bow")
        _sleep(0.15)
    return _fail("not driving after interact (bow)")


def walk_off(gc, dest, *, timeout: float = 45.0) -> dict:
    """Leave the helm, walk forward over the deck and hop off the bow, then nav to `dest` (x, y, z).  Ends on DRY ground or fails.
    Teleport only through nav's own stuck fallback on the last attempt (rule: teleport only when stuck), counted in 'teleports'."""
    from . import boat as _b1, nav
    s = _state(gc)
    b = s.get("boat") or {}
    r = _b1.stop_driving(gc)
    if not r["ok"]:
        return _fail("cannot leave the helm: %s" % r["reason"])
    t0 = _now()
    hopped = False
    off_t = None
    last_jump = last_look = -1e9
    gc.key_down("W")
    try:
        while _now() - t0 < 7.0:
            st = _state(gc)
            p = st.get("player") or {}
            bb = st.get("boat") or b
            psi = heading(bb)
            tip = to_world(bb["pos"][0], bb["pos"][2], psi, 0.0, BOW_TIP)
            if _now() - last_look > 0.4:
                last_look = _now()
                gc.look_at(yaw=psi, pitch=12.0, wait=False, tolerance=2.0, timeout=0.8, gain=0.2, max_speed=90.0)
            if p.get("on_boat"):
                if hdist(xz(p["pos"]), tip) < 2.2 and _now() - last_jump > 0.7:
                    gc.tap("Space", wait=False)
                    last_jump = _now()
                    hopped = True
            else:
                off_t = off_t or _now()
                if _now() - off_t > 0.6:
                    break
            _sleep(0.08)
    finally:
        gc.key_up("W")
    g = None
    try:
        g = nav.get_grid(gc)
    except Exception as e:
        log.warning("boat2.walk_off: no nav grid: %s", e)
    teleports = 0
    nr: dict = {"ok": False, "reason": "not tried"}
    for attempt in range(3):
        p = _state(gc)["player"]
        if p.get("swimming") or p.get("head_underwater"):
            rr = nav.rescue_from_water(gc, grid=g, timeout=12.0)
            if not rr["ok"]:
                nr = rr
        nr = nav.nav_go_to(gc, dest, tol=2.5, timeout=max(10.0, timeout - (_now() - t0)), teleport_fallback=(attempt == 2), max_snap=8.0)
        teleports += int(nr.get("teleports") or 0)
        p = _state(gc)["player"]
        feet = p.get("feet_pos") or p["pos"]
        if not p.get("swimming") and (g is None or nav._is_dry(g, feet[0], feet[2])):
            return _ok(pos=p["pos"], secs=_now() - t0, hopped=hopped, teleports=teleports, goal_ok=bool(nr["ok"]), walked=nr.get("dist_walked", 0.0))
        log.warning("boat2.walk_off: not on dry land after nav (%s), feet %s - retry %d", nr.get("reason"), tuple(round(v, 1) for v in feet), attempt + 1)
        if g is not None and ("no path" in str(nr.get("reason")) or "unreachable" in str(nr.get("reason")) or "not near" in str(nr.get("reason"))):
            nd = nav.nearest_dry(g, p["pos"], max_dist=30.0)
            if nd.get("ok") and nd.get("pos"):
                dest = tuple(nd["pos"])
    return _fail("not on dry land after walking off", inner=nr, teleports=teleports)


# ------------------------------------------------------------------------------------------------------------ island to island
_GUARD_REASONS = ("no longer driving", "player dead", "other players present")


def _exit_point(m: IslandModel, toward: Tuple[float, float]) -> Tuple[float, float]:
    C = m.centre
    d = hdist(C, toward)
    ux, uz = ((toward[0] - C[0]) / d, (toward[1] - C[1]) / d) if d > 1e-3 else (0.0, 1.0)
    R = max(70.0, m.radius() + 35.0)
    for k in range(10):
        E = (C[0] + (R + 10.0 * k) * ux, C[1] + (R + 10.0 * k) * uz)
        if m.coarse.depth_at(*E) >= DEPTH["open"] and m.coarse.clear_at(DEPTH["open"], *E) >= 15.0:
            return E
    return (C[0] + (R + 100.0) * ux, C[1] + (R + 100.0) * uz)


def _gates(m: IslandModel, berth: dict) -> Tuple[Tuple[float, float], Tuple[float, float]]:
    """(gate, far gate): the far gate extends the straight run-in along the berth axis to ~45 m before the turn point when that water is open,
    so the boat is lined up (slide after the last turn decays over 1.33 s) before the slow final approach."""
    T = tuple(berth["turn_point"])
    G = tuple(berth["gate"])
    psi = float(berth["axis"])
    for L in (45.0, 38.0, 32.0):
        G2 = to_world(T[0], T[1], psi, 0.0, -L)
        if m.coarse.depth_at(*G2) >= DEPTH["open"] and m.coarse.clear_at(DEPTH["route"], *G2) >= 10.0:
            return G, G2
    return G, G


def fallback_berth(m: IslandModel) -> dict:
    """No berth passed the checks: use the game's dock spawn, bow towards the island centre, stop when the bow touches."""
    isl = world.ISLANDS[m.idx]
    K = (isl.boat_spawn[0], isl.boat_spawn[2])
    psi = bearing(K, m.centre)
    T = to_world(K[0], K[1], psi, 0.0, -15.0)
    G = to_world(K[0], K[1], psi, 0.0, -30.0)
    tip = to_world(K[0], K[1], psi, 0.0, BOW_TIP)
    return {"score": None, "bow_tip": list(tip), "axis": psi, "origin": list(K), "turn_point": list(T), "turn_dist": 15.0, "gate": list(G),
            "landing": [isl.player_spawn[0], isl.player_spawn[1], isl.player_spawn[2]], "fallback": True}


def _legrec(name: str, r: dict, *keys) -> dict:
    out = {"leg": name, "ok": r.get("ok"), "reason": r.get("reason")}
    for k in ("secs", "path") + keys:
        if k in r:
            out[k] = r[k]
    return out


def _drive_planned(ctx: _Ctx, m: IslandModel, goal: Tuple[float, float], legs: List[dict], *, name: str, end_speed: float, extra: Sequence = (),
                   vmax: float = SPEEDS["cruise"], budget: float = 150.0, deadline: float = 1e18) -> dict:
    """Plan (A* on the island map) + follow, with one re-plan after a hazard and an unpin after stuck; at most 3 attempts."""
    last = {"ok": False, "reason": "not tried"}
    for attempt in range(3):
        _s, _b, e = ctx.poll()
        rp = plan_route(m.coarse, (e.x, e.z), goal, hard=(6.0, 4.5, 3.0)[attempt], soft=15.0)
        if not rp["ok"] and attempt == 0:
            rp = plan_route(m.coarse, (e.x, e.z), goal, hard=4.0, soft=15.0)
        if not rp["ok"]:
            legs.append({"leg": name + "_plan", "ok": False, "reason": rp["reason"]})
            return _fail("%s: %s" % (name, rp["reason"]))
        route = rp["route"] + [tuple(p) for p in extra]
        clear = rp["seg_clear"] + [BERTH["turn_r"]] * len(extra)
        log.info("boat2.%s: plan %d: %d waypoints, %.0f m, min clearance %.1f m", name, attempt + 1, len(route), rp["length"],
                 min(clear) if clear else -1)
        last = follow(ctx, route, seg_clear=clear, end_speed=end_speed, vmax=vmax, phase=name, budget=min(budget, max(10.0, deadline - _now())))
        legs.append(_legrec(name, last, "point", "depth"))
        if last["ok"] or last["reason"] in _GUARD_REASONS or last["reason"] == "timeout":
            return last
        ctx.stats["replans"] += 1
        if last["reason"] in ("stuck", "propeller_dry") and assess(ctx)["kind"] != "free":
            ru = unpin(ctx, "%s %s" % (name, last["reason"]))
            legs.append(_legrec("unpin", ru, "direction"))
            if not ru["ok"]:
                return _fail("%s: %s" % (name, ru["reason"]))
    return _fail("%s: %s after 3 attempts" % (name, last["reason"]))


def sail_to_island(gc, idx: int, timeout: float = 420.0, *, disembark_after: bool = True, trace: Optional[list] = None) -> dict:
    """Travel to island idx (0-based) by boat: board -> leave the berth (unpin / reverse out / pivot) -> exit route -> open sea -> approach route ->
    bow-in berth -> walk off the bow to the player spawn.  Interface and result keys as boat.sail_to_island:
    {ok, reason, method, island, legs[...], secs, recoveries} + unbeach, replans, hazards, teleports.  On failure the helm is left."""
    t0 = _now()
    try:
        r = _sail(gc, idx, timeout, disembark_after, trace)
    except Exception as e:
        log.exception("boat2.sail_to_island crashed")
        r = _fail("exception: %s" % e)
    if not r["ok"]:
        try:
            gc.release_all()
        except Exception as e:
            log.warning("boat2: release_all failed: %s", e)
        try:
            if is_driving(_state(gc)):
                from . import boat as _b1
                _b1.stop_driving(gc)
        except Exception as e:
            log.warning("boat2.sail_to_island: could not leave the helm after a failure: %s", e)
    r.setdefault("secs", _now() - t0)
    r.setdefault("method", "boat")
    r.setdefault("island", idx)
    return r


def _sail(gc, idx: int, timeout: float, disembark_after: bool, trace: Optional[list]) -> dict:
    if idx not in world.ISLANDS:
        return _fail("bad island index %r" % (idx,))
    t0 = _now()
    deadline = t0 + timeout
    s = _state(gc)
    if s.get("player") is None:
        return _fail("no player")
    if s.get("other_players_present"):
        return _fail("other players present")
    end = _now() + 40.0
    while island_loading(s) and _now() < end:
        _sleep(0.25)
        s = _state(gc)
    src = current_island(s)
    if src == idx:
        return _ok(method="none", island=idx, already=True)
    if not boat_unlocked(s):
        return _fail("boat not unlocked (need boat keys)")
    if not island_unlocked(s, idx):
        return _fail("island %d locked (max_unlocked=%s)" % (idx + 1, (s.get("island") or {}).get("max_unlocked")))
    legs: List[dict] = []

    def done(ok: bool, reason: str = "ok", **kw) -> dict:
        st = ctx.stats if ctx is not None else {}
        res = dict(method="boat", island=idx, legs=legs, secs=_now() - t0, recoveries=st.get("unpins", 0) + st.get("replans", 0),
                   unbeach=st.get("unpins", 0), replans=st.get("replans", 0), hazards=st.get("hazards", 0), teleports=st.get("teleports", 0),
                   view_calls=ctx.view.calls if ctx is not None else 0, **kw)
        return _ok(**res) if ok else _fail(reason, **res)

    ctx = None
    rb = board(gc)
    legs.append(_legrec("board", rb, "how"))
    if not rb["ok"]:
        return done(False, "cannot board: %s" % rb["reason"])
    ctx = _Ctx(gc, trace=trace)
    src_m = None
    try:
        src_m = island_model(gc, src)
        ctx.maps = [src_m]
        legs.append({"leg": "model", "ok": True, "island": src, "berth": bool(src_m.berth)})
    except Exception as e:
        log.warning("boat2: no model of the source island %d: %s (driving with live checks only)", src + 1, e)
        legs.append({"leg": "model", "ok": False, "island": src, "reason": str(e)})
    dest = world.ISLANDS[idx]
    rl = leave(ctx, dest.centre)
    legs.extend(rl.get("legs") or [])
    if not rl["ok"]:
        return done(False, rl["reason"])
    # 1. off the source island along a planned exit route
    if src_m is not None:
        E = _exit_point(src_m, dest.centre)
        rx = _drive_planned(ctx, src_m, E, legs, name="exit", end_speed=SPEEDS["exit"], vmax=SPEEDS["cruise"], budget=120.0, deadline=deadline)
        if not rx["ok"] and rx["reason"] in _GUARD_REASONS:
            return done(False, "exit: %s" % rx["reason"])
        if not rx["ok"]:
            _s, _b, e = ctx.poll()
            if ctx.clear_at(e.x, e.z) < 15.0:                  # still next to the island: the open-sea leg would cross it
                return done(False, "exit: %s (at %.0f, %.0f)" % (rx["reason"], e.x, e.z))
            log.warning("boat2: exit route failed (%s) in open water - continuing on the open-sea fan", rx["reason"])
    # 2. open sea until the destination scene is loaded (240 m sphere)
    loaded = lambda st: current_island(st) == idx and not island_loading(st)
    dest_m = load_model(idx)
    target = tuple(dest_m.berth["gate"]) if dest_m is not None and dest_m.berth else dest.centre
    rt = {"ok": True, "reason": "not started"}
    for attempt in range(3):
        _s, _b, e = ctx.poll()
        if loaded(ctx.s):
            break
        rt = follow(ctx, [(e.x, e.z), target], vmax=SPEEDS["cruise"], end_speed=SPEEDS["cruise"], fan=True, stop_when=loaded, phase="transit",
                    budget=max(20.0, deadline - _now()), safety=src_m is not None)
        legs.append(_legrec("transit", rt))
        if rt["ok"] and rt["reason"] == "stopped":
            break
        if not rt["ok"] and rt["reason"] in _GUARD_REASONS + ("timeout",):
            return done(False, "transit: %s" % rt["reason"])
        if not rt["ok"] and rt["reason"] in ("stuck", "propeller_dry"):
            ru = unpin(ctx, "transit")
            legs.append(_legrec("unpin", ru, "direction"))
            if not ru["ok"]:
                return done(False, "transit: %s" % ru["reason"])
        target = dest.centre
    st = _state(gc)
    if not loaded(st) and not island_loading(st) and not rt.get("ok", True):
        return done(False, "transit: %s" % rt["reason"])        # (not: 'scene did not load' - the boat never got there)
    w_end = _now() + 30.0
    while island_loading(st) and _now() < w_end:
        _sleep(0.25)
        st = _state(gc)
    if current_island(st) != idx:
        return done(False, "the island %d scene did not load (active %s)" % (idx + 1, current_island(st)))
    try:
        from . import nav
        if getattr(gc, "port", None) is not None:
            nav.prefetch_grid(gc)
    except Exception as e:
        log.warning("boat2: nav.prefetch_grid failed: %s", e)
    # 3. the destination model (cached + fingerprint, else survey now: the boat coasts ~240 m offshore meanwhile)
    try:
        dest_m = island_model(gc, idx)
    except Exception as e:
        return done(False, "no model of island %d: %s" % (idx + 1, e))
    ctx.maps = [dest_m]
    berth = dest_m.berth or fallback_berth(dest_m)
    legs.append({"leg": "dest_model", "ok": True, "berth": berth.get("bow_tip"), "axis": berth.get("axis"), "fallback": bool(berth.get("fallback"))})
    # 4. approach: planned route to the gate, then along the berth axis to the turn point at gate speed
    g1, g2 = _gates(dest_m, berth)
    ra = _drive_planned(ctx, dest_m, g2, legs, name="approach", end_speed=SPEEDS["gate"], extra=[p for p in (g1, tuple(berth["turn_point"])) if p != g2],
                        vmax=SPEEDS["cruise"], budget=150.0, deadline=deadline)
    if not ra["ok"]:
        return done(False, "approach: %s" % ra["reason"])
    # 5. berth bow-in
    rbf = berth_final(ctx, berth)
    legs.append(_legrec("berth", rbf, "short", "touched", "ect"))
    if not rbf["ok"]:
        return done(False, "berth: %s" % rbf["reason"])
    # 6. verify: the propeller must stay wet (2 s, keys released) and float over >= 1.0 m
    vr = _verify_berth(ctx)
    legs.append({"leg": "verify", **vr})
    if not vr["ok"]:
        log.warning("boat2: berth check failed (%s) - backing off 3 m and berthing again", vr)
        _s, _b, e = ctx.poll()
        follow(ctx, [(e.x, e.z), to_world(e.x, e.z, e.psi, 0.0, -3.0)], mode="rev", vmax=1.5, end_speed=0.0, phase="back_off",
               exempt=("bow", "fwdhull"), budget=15.0)
        b2 = dict(berth)
        b2["origin"] = list(to_world(berth["origin"][0], berth["origin"][1], berth["axis"], 0.0, -2.0))
        rbf = berth_final(ctx, b2)
        legs.append(_legrec("berth2", rbf, "short", "touched"))
        vr = _verify_berth(ctx)
        legs.append({"leg": "verify2", **vr})
        if not vr["ok"]:
            return done(False, "berth: propeller not safely in the water (%s)" % vr.get("reason"))
    if not disembark_after:
        return done(True)
    dst = (dest.player_spawn[0], dest.player_spawn[1], dest.player_spawn[2])
    wo = walk_off(gc, dst)
    legs.append(_legrec("walk_off", wo, "hopped", "teleports"))
    ctx.stats["teleports"] += int(wo.get("teleports") or 0)
    if not wo["ok"]:
        return done(False, "cannot step ashore: %s" % wo["reason"])
    return done(True)


def _verify_berth(ctx: _Ctx, secs: float = 2.0) -> dict:
    t0 = _now()
    wet = []
    while _now() - t0 < secs:
        _s, b, _e = ctx.poll()
        wet.append(bool(b.get("propeller_in_water", True)))
        _sleep(0.1)
    a = assess(ctx)
    frac = sum(wet) / max(1, len(wet))
    pd = a["footprint"]["prop"]
    ok = frac >= 0.8 and pd >= 1.0
    return {"ok": ok, "reason": "ok" if ok else ("propeller dry %.0f %%" % (100 * (1 - frac)) if frac < 0.8 else "only %.2f m under the propeller" % pd),
            "wet": round(frac, 2), "prop_depth": pd, "bow_depth": a["footprint"]["bow_tip"]}


# ------------------------------------------------------------------------------------------------------------ identification + CLI
def fit_trace(rows: List[dict]) -> dict:
    """Fit c (coasting), a_F (thrust acceleration), d (yaw damping) and the steering gain from recorder rows (tools/boat2_record.py)."""
    segs = [r for r in rows if r.get("drv") and r.get("prop") and r.get("pos") and r.get("vel") and r.get("t") is not None]
    coast_x, coast_y, thr_w, thr_wd, yaw_x = [], [], [], [], []
    for a, b in zip(segs, segs[1:]):
        dt = float(b["t"]) - float(a["t"])
        if not (0.02 <= dt <= 0.3):
            continue
        keys_a = set(k.upper() for k in (a.get("keys") or []))
        psi_a = (float(a["yaw"]) - 90.0) % 360.0
        fx, fz = fwd_vec(psi_a)
        ua = a["vel"][0] * fx + a["vel"][2] * fz
        ub = b["vel"][0] * fx + b["vel"][2] * fz
        acc = (ub - ua) / dt
        r_ = _adiff((float(b["yaw"]) - 90.0), psi_a) / dt
        if not ({"W", "S"} & keys_a):
            coast_x.append(ua)
            coast_y.append(acc)
            yaw_x.append(r_)
        elif keys_a == {"W"}:
            thr_w.append((ua, acc))
        elif "W" in keys_a and ({"A", "D"} & keys_a):
            thr_wd.append((ua, acc))
    out: Dict[str, object] = {"n": len(segs)}
    if len(coast_x) > 10:
        x = np.array(coast_x)
        y = np.array(coast_y)
        out["c"] = round(float(-np.dot(x, y) / max(1e-6, np.dot(x, x))), 3)
    c = float(out.get("c", 0.75))
    if thr_w:
        out["a_thrust"] = round(float(np.mean([acc + c * u for u, acc in thr_w])), 2)
    if thr_wd and thr_w:
        out["diag_ratio"] = round(float(np.mean([acc + c * u for u, acc in thr_wd])) / max(1e-6, float(out["a_thrust"])), 3)
    if len(yaw_x) > 10:
        rr = np.array(yaw_x)
        out["yaw_rate_rms_coast"] = round(float(np.sqrt(np.mean(rr * rr))), 1)
    return out


IDENT_SEQ = [("W", 4.0), ("", 3.0), ("WD", 3.0), ("W", 2.0), ("WA", 3.0), ("", 2.5), ("S", 2.0), ("", 2.5), ("SD", 2.5), ("", 2.5)]


def ident(gc, out: Optional[str] = None) -> dict:
    """DRIVES THE GAME (hold the game lock): a ~30 s open-water manoeuvre sequence (IDENT_SEQ) recorded at 20 Hz (state + held keys, the same
    row format as tools/boat2_record.py), then fit_trace().  Refuses unless driving in open water (>= 3 m deep within 35 m)."""
    s = _state(gc)
    if not is_driving(s):
        return _fail("not driving (board first)")
    ctx = _Ctx(gc)
    _s, _b, e = ctx.poll()
    ring = [(e.x + r_ * math.sin(math.radians(a_)), e.z + r_ * math.cos(math.radians(a_))) for r_ in (10.0, 22.0, 35.0) for a_ in range(0, 360, 30)]
    d = probe_depths(gc, ring + [(e.x, e.z)], ctx.wy)
    if min(d) < DEPTH["open"]:
        return _fail("not in open water (min depth %.1f m within 35 m)" % min(d))
    rows = []
    try:
        for keys, secs in IDENT_SEQ:
            want = set(keys)
            for k in ctx.helm.held - want:
                gc.key_up(k)
            for k in want - ctx.helm.held:
                gc.key_down(k)
            ctx.helm.held = want
            ctx.obs.keys_applied(1 if "W" in want else -1 if "S" in want else 0, 1 if "D" in want else -1 if "A" in want else 0)
            t1 = _now()
            while _now() - t1 < secs:
                st, b, e = ctx.poll()
                if not b.get("driving_locally"):
                    return _fail("no longer driving", rows=len(rows))
                rows.append({"t": st.get("time"), "rt": round(_now(), 3), "pos": b.get("pos"), "yaw": b.get("yaw"), "vel": b.get("velocity"),
                             "speed": b.get("speed"), "prop": b.get("propeller_in_water"), "drv": True, "keys": sorted(want)})
                _sleep(TICK)
    finally:
        ctx.release()
    out = out or os.path.join(SCRATCH, "ident_%s.jsonl" % time.strftime("%Y%m%d_%H%M%S"))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r) + chr(10))
    fit = fit_trace(rows)
    return _ok(trace=out, fit=fit, rows=len(rows), observer_gain=round(ctx.obs.gain, 3))


def render_model_png(m: IslandModel, out: str, scale: int = 4) -> str:
    from PIL import Image, ImageDraw
    f = m.fine
    d = f.depth
    H, W = d.shape
    img = np.zeros((H, W, 3), np.uint8)
    land = d < 0
    img[land] = (110, 130, 60)
    for a, b, col in [(0.0, 0.5, (240, 230, 140)), (0.5, 0.9, (250, 180, 80)), (0.9, 1.3, (240, 90, 60)), (1.3, 1.8, (170, 210, 250)),
                      (1.8, 3.0, (100, 160, 240)), (3.0, 999, (30, 70, 170))]:
        img[(d >= a) & (d < b)] = col
    img = img[::-1]
    im = Image.fromarray(img).resize((W * scale, H * scale), Image.NEAREST)
    dr = ImageDraw.Draw(im)

    def px(p):
        return ((p[0] - f.x0) / f.step * scale, (H - 1 - (p[1] - f.z0) / f.step) * scale)

    isl = world.ISLANDS[m.idx]
    for p, col in (((isl.boat_spawn[0], isl.boat_spawn[2]), (255, 0, 255)), ((isl.player_spawn[0], isl.player_spawn[2]), (255, 255, 255))):
        x, y = px(p)
        dr.ellipse([x - 5, y - 5, x + 5, y + 5], outline=col, width=2)
    for k, bth in enumerate(([m.berth] if m.berth else []) + list(m.alternates)):
        col = (0, 0, 0) if k == 0 else (90, 90, 90)
        o, psi = bth["origin"], bth["axis"]
        hull = [to_world(o[0], o[1], psi, x_, z_) for x_, z_ in ((-1.4, TRANSOM), (1.4, TRANSOM), (1.5, 2.0), (0.0, BOW_TIP), (-1.5, 2.0))]
        dr.polygon([px(p) for p in hull], outline=col, width=2)
        x, y = px(bth["turn_point"])
        rr = BERTH["turn_r"] / f.step * scale
        dr.ellipse([x - rr, y - rr, x + rr, y + rr], outline=col, width=1)
        dr.line([px(bth["gate"]), px(bth["turn_point"]), px(o)], fill=col, width=1)
        lx, ly = px((bth["landing"][0], bth["landing"][2]))
        dr.rectangle([lx - 3, ly - 3, lx + 3, ly + 3], outline=(255, 0, 0), width=2)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    im.save(out)
    return out


def _cli():
    import argparse
    import sys
    from .client import GameClient
    ap = argparse.ArgumentParser(prog="python -m bot.boat2")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a1 = sub.add_parser("model", help="READ-ONLY: build (or load) the model of the loaded island and render it")
    a1.add_argument("--rebuild", action="store_true")
    a1.add_argument("--port", type=int, default=47800)
    a2 = sub.add_parser("fit", help="offline: fit model parameters from a recorder trace")
    a2.add_argument("trace")
    a4 = sub.add_parser("ident", help="DRIVES THE GAME (hold the game lock, be at the helm in open water): ~30 s manoeuvre + fit")
    a4.add_argument("--port", type=int, default=47800)
    a4.add_argument("--yes", action="store_true")
    a3 = sub.add_parser("sail", help="DRIVES THE GAME (hold the game lock): sail to island idx (0-based)")
    a3.add_argument("idx", type=int)
    a3.add_argument("--port", type=int, default=47800)
    a3.add_argument("--yes", action="store_true")
    a3.add_argument("--no-disembark", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s", stream=sys.stdout)
    if args.cmd == "fit":
        with open(args.trace, encoding="utf-8") as f:
            rows = [json.loads(line) for line in f if line.strip()]
        print(json.dumps(fit_trace(rows), indent=1))
        return
    gc = GameClient(port=args.port)
    if args.cmd == "model":
        s = _state(gc)
        idx = current_island(s)
        m = build_island_model(gc, idx) if args.rebuild else island_model(gc, idx)
        out = render_model_png(m, os.path.join(SCRATCH, "berth_i%d.png" % (idx + 1)))
        print(json.dumps({"island": idx + 1, "berth": m.berth, "alternates": m.alternates, "meta": m.meta, "png": out}, indent=1))
        return
    if args.cmd == "ident":
        if not args.yes:
            print("this drives the game: hold the game lock and pass --yes")
            return
        print(json.dumps(ident(gc), default=str, indent=1))
        return
    if args.cmd == "sail":
        if not args.yes:
            print("this drives the game: hold the game lock and pass --yes")
            return
        tr: list = []
        r = sail_to_island(gc, args.idx, disembark_after=not args.no_disembark, trace=tr)
        p = os.path.join(SCRATCH, "sail_%s.jsonl" % time.strftime("%Y%m%d_%H%M%S"))
        os.makedirs(SCRATCH, exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            for row in tr:
                f.write(json.dumps(row) + "\n")
        print(json.dumps({k: v for k, v in r.items() if k != "legs"}, default=str, indent=1))
        for leg in r.get("legs") or []:
            print("  ", json.dumps(leg, default=str))
        print("trace:", p)


if __name__ == "__main__":
    _cli()
