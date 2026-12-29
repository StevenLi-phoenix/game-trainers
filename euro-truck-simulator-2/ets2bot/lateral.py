"""Lateral control: model-based steering (replaces pure pursuit + the fixed-gain servo).

Plant, identified from the drive logs (see scripts/steer_id.py): the semantic steering input is
rate-type, the game scales its effect down with speed and self-centres the wheels:

    d(delta)/dt = -k(v) * u - c(v) * delta        delta: front wheel angle, CCW/left +
                                                  u: steering input in [-1, 1], + = right
    k: 0.29 rad/s at a standstill ... 0.06 at 50 km/h;  c: 0 at a standstill, ~0.2 1/s when moving

Inner loop (SteerActuator): invert that model so the wheel angle follows a reference with a time
constant `tau`, predicting through the input/telemetry delay.

Outer loop (PathTracker): the rear axle is the bicycle-model reference point. Desired lateral error
dynamics e'' + 2*zeta*w*e' + w^2*e = 0 around the path give the curvature command
    kappa = kappa_path(preview) - 2*zeta*w*sin(psi - psi_path)/v - w^2*e/v^2
with w = min(w_max, v / l_min) so that at low speed it behaves like a geometric controller with an
`l_min` lookahead, and at speed the correction is gentle (no weaving). The path curvature is
previewed by the actuator lag so the wheels are already turned when the curve arrives.
"""
from __future__ import annotations

import math

import numpy as np

V_PTS = np.array([0.0, 0.5, 2.5, 6.0, 10.0, 14.0, 22.0, 30.0])
K_PTS = np.array([0.29, 0.288, 0.178, 0.121, 0.065, 0.057, 0.045, 0.040])
C_PTS = np.array([0.0, 0.0, 0.103, 0.216, 0.204, 0.239, 0.25, 0.25])

MAX_DELTA = 0.65


def wrap(a: float) -> float:
    return (a + math.pi) % (2 * math.pi) - math.pi


class SteerActuator:
    """Wheel-angle reference -> semantic steering input, through the identified rate model."""

    def __init__(self, tau: float = 0.25, delay: float = 0.06, ref_smooth: float = 0.15) -> None:
        self.tau = tau
        self.delay = delay
        self.ref_smooth = ref_smooth
        self.gain = 1.0                     # online correction of k (slow, bounded)
        self._ref_f: float | None = None
        self._ref_rate = 0.0
        self._last_t: float | None = None
        self._last_u = 0.0
        self._hist: list[tuple[float, float, float, float]] = []    # (t, delta, u, v)

    def model(self, v: float) -> tuple[float, float]:
        av = abs(v)
        return float(np.interp(av, V_PTS, K_PTS)) * self.gain, float(np.interp(av, V_PTS, C_PTS))

    def _adapt(self, now: float, delta: float, v: float) -> None:
        """Compare the measured wheel rate with the model over the last ~0.15 s; nudge the gain."""
        self._hist.append((now, delta, self._last_u, v))
        if len(self._hist) > 8:
            self._hist.pop(0)
        if len(self._hist) < 6:
            return
        t0, d0, _, _ = self._hist[0]
        dt = now - t0
        if dt < 0.08:
            return
        us = np.array([h[2] for h in self._hist[:-1]])
        if np.min(np.abs(us)) < 0.2 or np.max(np.abs(us)) > 0.97 or np.ptp(np.sign(us)) > 0:
            return          # only while the input is clearly one way and not saturated
        rate = (delta - d0) / dt
        k, c = self.model(v)
        um = float(np.mean(us))
        pred = -k * um - c * 0.5 * (delta + d0)
        if abs(pred) < 0.01:
            return
        ratio = float(np.clip((rate + c * 0.5 * (delta + d0)) / (-k * um), 0.3, 3.0))
        self.gain = float(np.clip(self.gain * (1.0 + 0.03 * (ratio - 1.0)), 0.5, 2.0))

    def command(self, ref: float, delta: float, v: float, now: float) -> float:
        ref = float(np.clip(ref, -MAX_DELTA, MAX_DELTA))
        dt = 0.03 if self._last_t is None else max(1e-3, now - self._last_t)
        self._last_t = now
        # smooth the reference and estimate its rate (feed-forward)
        if self._ref_f is None:
            self._ref_f = ref
        a = min(1.0, dt / self.ref_smooth)
        prev = self._ref_f
        self._ref_f = (1 - a) * self._ref_f + a * ref
        self._ref_rate = 0.7 * self._ref_rate + 0.3 * (self._ref_f - prev) / dt
        self._adapt(now, delta, v)
        k, c = self.model(v)
        # where the wheel will be when this input takes effect
        d_pred = delta + self.delay * (-k * self._last_u - c * delta)
        want_rate = self._ref_rate + (self._ref_f - d_pred) / self.tau
        u = -(want_rate + c * d_pred) / max(k, 1e-3)
        u = float(np.clip(u, -1.0, 1.0))
        self._last_u = u
        return u


class PathTracker:
    """Curvature command for the rear axle to follow a path (N x 2, ~1 m spacing)."""

    def __init__(self, path: np.ndarray, wheelbase: float, zeta: float = 0.9, w_max: float = 0.6,
                 l_min: float = 6.0, preview_t: float = 0.35, smooth_m: float = 6.0) -> None:
        self.path = np.asarray(path, float)
        self.L = wheelbase
        self.zeta, self.w_max, self.l_min, self.preview_t = zeta, w_max, l_min, preview_t
        n = len(self.path)
        seg = np.linalg.norm(np.diff(self.path, axis=0), axis=1)
        self.s = np.concatenate([[0.0], np.cumsum(seg)])
        tang = np.gradient(self.path, axis=0) if n >= 2 else np.array([[0.0, -1.0]])
        self.yaw = np.unwrap(np.arctan2(-tang[:, 0], -tang[:, 1]))
        if n >= 3:
            k = np.gradient(self.yaw, self.s, edge_order=1)
            w = max(1, int(round(smooth_m)))
            ker = np.ones(2 * w + 1) / (2 * w + 1)
            k = np.convolve(np.pad(k, w, mode="edge"), ker, mode="valid")
        else:
            k = np.zeros(n)
        self.kappa = k
        self.idx = 0
        self.info: dict = {}

    def project(self, pt: np.ndarray) -> tuple[int, float, float]:
        """Nearest index (monotonic, forward window), signed lateral error (+ = left of path),
        path yaw there."""
        i0 = self.idx
        i1 = min(len(self.path), i0 + 80)
        d = np.linalg.norm(self.path[i0:i1] - pt, axis=1)
        j = int(np.argmin(d)) + i0
        self.idx = j
        yaw = float(self.yaw[j])
        left = np.array([-math.cos(yaw), math.sin(yaw)])
        # interpolate between segment points for a smooth error
        e = float(np.dot(pt - self.path[j], left))
        return j, e, yaw

    def delta_ref(self, rear: np.ndarray, yaw: float, v: float) -> float:
        j, e, pyaw = self.project(rear)
        epsi = wrap(yaw - pyaw)
        ve = max(abs(v), 1.0)
        w = min(self.w_max, ve / self.l_min)
        s_prev = self.s[j] + max(v, 0.0) * self.preview_t
        kp = float(np.interp(s_prev, self.s, self.kappa))
        kap = kp - 2.0 * self.zeta * w * math.sin(epsi) / ve - (w * w) * e / (ve * ve)
        dl = math.atan(self.L * kap)
        self.info = {"e": e, "epsi": epsi, "kappa_path": kp, "kappa": kap, "w": w}
        return float(np.clip(dl, -MAX_DELTA, MAX_DELTA))
