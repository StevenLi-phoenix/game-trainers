"""Path following: pure pursuit (lateral) + curvature/stop-aware speed profile (longitudinal).

A path is an (N, 2) array of world (x, z) points, roughly evenly spaced (1–2 m), optionally with a
per-point speed cap (m/s). The follower keeps a monotonically advancing index so it never snaps
to an earlier part of a self-overlapping path (loops, roundabouts).
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

import numpy as np

from .vehicle import Geometry, Pose, SpeedPID, SteeringServo, front_wheel_angle, fwd_vec, right_vec, wrap_pi


def resample(path: np.ndarray, step: float = 1.0) -> np.ndarray:
    seg = np.linalg.norm(np.diff(path, axis=0), axis=1)
    s = np.concatenate([[0.0], np.cumsum(seg)])
    if s[-1] < step:
        return path.copy()
    ss = np.arange(0.0, s[-1], step)
    return np.stack([np.interp(ss, s, path[:, 0]), np.interp(ss, s, path[:, 1])], axis=1)


def offtrack_compensate(path: np.ndarray, trailer_len: float = 7.9, max_shift: float = 2.0,
                        span: int = 4) -> np.ndarray:
    """Shift the path the truck follows outward in curves so the trailer, which cuts inside by
    about L^2 / (2R), stays on the road (roundabouts, junction turns, splitter islands).
    The shift is smoothed so it ramps in before the curve."""
    p = np.asarray(path, float)
    n = len(p)
    if n < 2 * span + 2:
        return p
    idx = np.arange(n)
    a = p[np.maximum(idx - span, 0)]
    c = p[np.minimum(idx + span, n - 1)]
    k = curvature(p, span)
    # sign: + when the path turns left (CCW in x/z with z down is a right turn on screen;
    # only the side matters: the centre of curvature is on the side of (c - p) x (a - p))
    cr = (a[:, 0] - p[:, 0]) * (c[:, 1] - p[:, 1]) - (a[:, 1] - p[:, 1]) * (c[:, 0] - p[:, 0])
    shift = np.clip(0.5 * trailer_len ** 2 * k, 0.0, max_shift) * np.sign(cr)
    # smooth (ramp in/out over ~15 points = ~15 m at 1 m spacing)
    w = np.ones(15) / 15.0
    shift = np.convolve(np.pad(shift, 7, mode="edge"), w, mode="valid")[:n]
    t = c - a
    t = t / (np.linalg.norm(t, axis=1, keepdims=True) + 1e-9)
    nrm = np.stack([-t[:, 1], t[:, 0]], axis=1)
    # centre of curvature direction: midpoint of a, c relative to p
    mid = 0.5 * (a + c) - p
    side = np.sign(np.sum(mid * nrm, axis=1))      # + if the centre is on the +nrm side
    return p - nrm * side[:, None] * np.abs(shift)[:, None]


def smooth_path(path: np.ndarray, win: int = 9) -> np.ndarray:
    """Road routes: lane polylines are joined with ~1 m sideways steps at item boundaries, which
    read as 25-45 deg heading spikes (fake hairpins: the speed profile crawls at 1.5 m/s).
    A `win`-metre moving average removes them (a junction arc of R 12 m moves ~0.3 m inward).
    Not for yard manoeuvres - those need the planned geometry exactly."""
    p = resample(np.asarray(path, float), 1.0)
    if len(p) < win + 2:
        return p
    k = np.ones(win) / win
    h = win // 2
    xs = np.convolve(np.pad(p[:, 0], h, mode="edge"), k, mode="valid")
    zs = np.convolve(np.pad(p[:, 1], h, mode="edge"), k, mode="valid")
    out = np.stack([xs, zs], axis=1)
    out[0] = p[0]
    out[-1] = p[-1]
    return resample(out, 1.0)


def curvature(path: np.ndarray, span: int = 4) -> np.ndarray:
    """Unsigned curvature (1/m) using points i-span, i, i+span (Menger curvature)."""
    n = len(path)
    idx = np.arange(n)
    a = path[np.maximum(idx - span, 0)]
    b = path
    c = path[np.minimum(idx + span, n - 1)]
    ab = np.linalg.norm(b - a, axis=1)
    bc = np.linalg.norm(c - b, axis=1)
    ca = np.linalg.norm(a - c, axis=1)
    cross = np.abs((b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0]))
    den = ab * bc * ca
    k = np.where(den > 1e-6, 2.0 * cross / np.maximum(den, 1e-9), 0.0)
    return k


@dataclass
class FollowParams:
    v_max: float = 80 / 3.6
    a_lat: float = 1.3       # m/s^2 comfortable lateral acceleration with a trailer
    a_dec: float = 0.8       # m/s^2 planning deceleration (low: lift off early and coast - fuel economy)
    max_throttle: float = 0.7  # fuel economy: the automatic gearbox shifts up early below full throttle
    a_stop: float = 0.9      # m/s^2 deceleration for the final stop
    ld_min: float = 6.0
    ld_gain: float = 0.9     # s, lookahead = ld_min + ld_gain * v
    ld_max: float = 35.0
    stop_margin: float = 1.0  # stop this far before the path end (m)
    max_cte: float = 6.0      # abort if cross-track error exceeds this (m)
    offtrack: float = 0.0     # max outward shift in curves so the trailer does not cut inside (m)
    lateral: str = "model"    # "model": ets2bot.lateral (rate-model inversion); "pp": pure pursuit + servo


@dataclass
class FollowState:
    idx: int = 0
    cte: float = 0.0
    heading_err: float = 0.0
    v_target: float = 0.0
    remaining: float = 0.0
    done: bool = False
    aborted: str = ""
    info: dict = field(default_factory=dict)


class PathFollower:
    def __init__(self, path: np.ndarray, geom: Geometry, params: FollowParams | None = None,
                 speed_caps: np.ndarray | None = None) -> None:
        self.p = params or FollowParams()
        self.geom = geom
        self.path = resample(np.asarray(path, dtype=float), 1.0)
        if self.p.offtrack > 0:
            self.path = offtrack_compensate(self.path, max_shift=self.p.offtrack)
        n = len(self.path)
        self.s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(self.path, axis=0), axis=1))])
        k = curvature(self.path)
        v = np.minimum(self.p.v_max, np.sqrt(self.p.a_lat / np.maximum(k, 1e-4)))
        if self.p.lateral == "model":
            # the wheels turn slowly (and slower the faster we go): limit the speed so the needed
            # steering rate v * |d(delta)/ds| stays within what the game allows at that speed
            from .lateral import K_PTS, V_PTS
            dl = np.arctan(geom.wheelbase * self._signed_kappa())
            # over a +-6 m baseline: the steering follows a lookahead, not metre-scale noise
            # (np.gradient at 1 m read small lateral wiggles as hairpins and capped v at 1.5 m/s)
            if n >= 3:
                ii = np.arange(n)
                ia, ib = np.maximum(ii - 6, 0), np.minimum(ii + 6, n - 1)
                dds = np.abs(dl[ib] - dl[ia]) / np.maximum(self.s[ib] - self.s[ia], 1e-6)
            else:
                dds = np.zeros(n)
            vg = np.linspace(0.5, 30.0, 60)
            kg = np.interp(vg, V_PTS, K_PTS) * 0.6
            # largest grid speed whose allowed rate covers the need (rate need grows with v)
            ok = vg[None, :] * dds[:, None] <= kg[None, :]
            vcap = np.where(ok.any(axis=1), vg[np.maximum(0, ok.shape[1] - 1 - np.argmax(ok[:, ::-1], axis=1))], 0.5)
            vcap = np.where(ok.all(axis=1), 30.0, vcap)
            v = np.minimum(v, np.maximum(vcap, 1.5))
        if speed_caps is not None:
            caps = np.interp(np.linspace(0, 1, n), np.linspace(0, 1, len(speed_caps)), speed_caps)
            v = np.minimum(v, caps)
        # stop at the end
        end_s = self.s[-1] - self.p.stop_margin
        v_stop = np.sqrt(np.maximum(0.0, 2 * self.p.a_stop * (end_s - self.s)))
        v = np.minimum(v, v_stop)
        # backward pass: limit deceleration
        for i in range(n - 2, -1, -1):
            ds = self.s[i + 1] - self.s[i]
            v[i] = min(v[i], math.sqrt(v[i + 1] ** 2 + 2 * self.p.a_dec * ds))
        self.v_profile = v
        self.state = FollowState()
        self.servo = SteeringServo()
        if self.p.lateral == "model":
            from .lateral import PathTracker, SteerActuator
            self.tracker = PathTracker(self.path, geom.wheelbase)
            self.act = SteerActuator()
        self.pid = SpeedPID()
        self._last = None

    def _signed_kappa(self) -> np.ndarray:
        n = len(self.path)
        if n < 3:
            return np.zeros(n)
        tang = np.gradient(self.path, axis=0)
        yaw = np.unwrap(np.arctan2(-tang[:, 0], -tang[:, 1]))
        k = np.gradient(yaw, self.s)
        ker = np.ones(9) / 9.0
        return np.convolve(np.pad(k, 4, mode="edge"), ker, mode="valid")

    def _project(self, pt: np.ndarray) -> tuple[int, float]:
        """Nearest path index in a forward window, plus signed cross-track error (+ = path is to the right)."""
        i0 = self.state.idx
        i1 = min(len(self.path), i0 + 60)
        d = np.linalg.norm(self.path[i0:i1] - pt, axis=1)
        j = int(np.argmin(d)) + i0
        a = self.path[max(j - 1, 0)]
        b = self.path[min(j + 1, len(self.path) - 1)]
        tang = b - a
        tang = tang / (np.linalg.norm(tang) + 1e-9)
        rel = pt - self.path[j]
        # right of tangent in the x/z frame: right = (-tz, tx)? derive from heading conventions:
        # forward (fx, fz) -> right (−fz, fx)
        rgt = np.array([-tang[1], tang[0]])
        return j, float(np.dot(rel, rgt))

    def step(self, pose: Pose, t, dt: float, v_cap: float | None = None) -> tuple[float, float, float]:
        """Returns (steer_cmd, throttle, brake). `v_cap` (m/s) further limits the target speed
        (speed limit, lead vehicle, red light)."""
        g = self.geom
        rear = pose.point(g.rear_axle_z)
        front = pose.point(g.front_axle_z)
        j, cte = self._project(front)
        self.state.idx = j
        self.state.cte = cte
        self.state.remaining = float(self.s[-1] - self.s[j])
        v = max(pose.speed, 0.0)

        # lookahead point measured from the rear axle along the path
        ld = float(np.clip(self.p.ld_min + self.p.ld_gain * v, self.p.ld_min, self.p.ld_max))
        target_s = self.s[j] + ld - (g.wheelbase)  # path index is at the front axle; ld is from the rear axle
        k = int(np.searchsorted(self.s, target_s))
        if k >= len(self.path):
            # extend straight past the end
            tangent = self.path[-1] - self.path[-2]
            tangent /= np.linalg.norm(tangent) + 1e-9
            look = self.path[-1] + tangent * (target_s - self.s[-1])
        else:
            look = self.path[k]
        vec = look - rear
        f = fwd_vec(pose.heading)
        r = right_vec(pose.heading)
        alpha = math.atan2(float(np.dot(vec, -r)), float(np.dot(vec, f)))  # CCW-positive angle to lookahead
        dist = max(float(np.linalg.norm(vec)), 1.0)
        delta = math.atan2(2.0 * g.wheelbase * math.sin(alpha), dist)
        delta = float(np.clip(delta, -0.65, 0.65))
        if self.p.lateral == "model":
            delta = self.tracker.delta_ref(rear, pose.yaw, pose.speed)
            steer = self.act.command(delta, front_wheel_angle(t), pose.speed, time.monotonic())
        else:
            steer = self.servo.command(delta, front_wheel_angle(t))

        # heading error for diagnostics
        tang = self.path[min(j + 2, len(self.path) - 1)] - self.path[max(j - 2, 0)]
        path_yaw = math.atan2(-tang[0], -tang[1])
        self.state.heading_err = wrap_pi(path_yaw - pose.yaw)

        v_t = float(self.v_profile[j])
        if v_cap is not None:
            v_t = min(v_t, max(v_cap, 0.0))
        # the wheels turn at only ~0.3 rad/s: when they lag the command (S-bends, junctions),
        # slow down - down to a standstill, where they still turn - instead of running wide
        lag = abs(delta - front_wheel_angle(t))
        if lag > 0.08:
            v_t = min(v_t, max(0.0, 4.0 - 13.0 * lag))
        self.state.v_target = v_t
        thr, brk = self.pid.step(v_t, pose.speed, dt)
        # pulling away / climbing slowly may use more; cruising and accelerating at speed less
        # (the economy cap only near the target speed: well below it - pulling away, climbing,
        # after a slow-down - a loaded rig at 0.7 crawls at half the limit)
        thr = min(thr, self.p.max_throttle if (pose.speed > 4.0 and pose.speed > v_t - 3.0) else 1.0)
        if v_t < 0.3 and v < 0.6:
            thr, brk = 0.0, 0.5   # hold (red light / queue)
        if self.state.remaining <= self.p.stop_margin + 0.5 and v < 0.5:
            self.state.done = True
            thr, brk = 0.0, 0.6
        if abs(cte) > self.p.max_cte:
            self.state.aborted = f"cross-track error {cte:.1f} m"
        self.state.info = {"ld": ld, "alpha": alpha, "delta": delta, "look": look.tolist()}
        if self.p.lateral == "model":
            self.state.info.update(self.tracker.info, k_gain=self.act.gain)
        return steer, thr, brk
