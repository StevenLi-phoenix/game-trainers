"""Vehicle abstraction over the shared-memory bridge.

Conventions (SCS world frame): x east, y up, z south. Heading fraction h (CCW, 0 = north/-z):
    forward f = (-sin(2πh), -cos(2πh)),  right r = (cos(2πh), -sin(2πh))   [in (x, z)]
Truck local frame: -z forward, +x right, +y up. The placement origin is between the axles;
the SDK reports wheel positions in this frame, from which we derive wheelbase and axle positions.

Steering: the semantical `steering` input behaves as a *rate* command (like keyboard steering):
effective steering integrates at ~0.39/s per unit command at standstill, positive command = right.
`SteeringServo` closes the loop on the measured front-wheel angle (truck.wheel.steering).
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass

import numpy as np

from .shm import Bridge, Telemetry, s

TAU = 2.0 * math.pi


def fwd_vec(heading: float) -> np.ndarray:
    a = heading * TAU
    return np.array([-math.sin(a), -math.cos(a)])


def right_vec(heading: float) -> np.ndarray:
    a = heading * TAU
    return np.array([math.cos(a), -math.sin(a)])


def yaw_of(vec: np.ndarray) -> float:
    """Heading fraction of a direction vector (x, z)."""
    return (math.atan2(-vec[0], -vec[1]) / TAU) % 1.0


def wrap_pi(a: float) -> float:
    return (a + math.pi) % TAU - math.pi


@dataclass
class Geometry:
    front_axle_z: float = -1.64   # local z of the steered axle (negative = ahead of origin)
    rear_axle_z: float = 2.17     # local z of the driven axle group centre
    hook_z: float = 2.03
    trailer_kingpin_to_axle: float = 7.9

    @property
    def wheelbase(self) -> float:
        return self.rear_axle_z - self.front_axle_z

    @classmethod
    def from_telemetry(cls, t: Telemetry) -> "Geometry":
        g = cls()
        if t.truck_cfg_valid and t.wheel_count:
            fz = [t.wheel_pos[i][2] for i in range(t.wheel_count) if t.wheel_steerable[i]]
            rz = [t.wheel_pos[i][2] for i in range(t.wheel_count) if not t.wheel_steerable[i]]
            if fz:
                g.front_axle_z = float(np.mean(fz))
            if rz:
                g.rear_axle_z = float(np.mean(rz))
            g.hook_z = float(t.hook_position[2])
        tr = t.trailer[0]
        if tr.cfg_valid and tr.wheel_count:
            az = float(np.mean([tr.wheel_pos[i][2] for i in range(tr.wheel_count)]))
            g.trailer_kingpin_to_axle = az - float(tr.hook_position[2])
        return g


@dataclass
class Pose:
    x: float
    z: float
    y: float
    heading: float  # fraction
    speed: float    # m/s signed

    @property
    def yaw(self) -> float:
        return self.heading * TAU

    @property
    def xz(self) -> np.ndarray:
        return np.array([self.x, self.z])

    def point(self, local_z: float, local_x: float = 0.0) -> np.ndarray:
        """World (x, z) of a point given in truck-local coordinates (z backward, x right)."""
        return self.xz - fwd_vec(self.heading) * local_z + right_vec(self.heading) * local_x


def pose_of(t: Telemetry) -> Pose:
    p = t.placement
    return Pose(p.x, p.z, p.y, p.heading, t.speed)


def front_wheel_angle(t: Telemetry) -> float:
    """Bicycle-model steer angle (rad, CCW/left positive) from the steerable wheels."""
    vals = [t.wheel_steering[i] for i in range(min(t.wheel_count, 16)) if t.wheel_steerable[i]]
    if not vals:
        return 0.0
    # average of tangents ~ bicycle-equivalent angle for Ackermann geometry
    return math.atan(float(np.mean([math.tan(v * TAU) for v in vals])))


class SteeringServo:
    """Turns a desired front-wheel angle into the rate-type semantical steering command."""

    def __init__(self, kp: float = 14.0, kff: float = 2.5, deadband: float = 0.002) -> None:
        self.kp = kp
        self.kff = kff
        self.deadband = deadband
        self._last_target: float | None = None
        self._last_t: float | None = None
        self.max_rate = 0.27  # rad/s per unit command (measured at standstill; refined online)
        self._rate_f = 0.0

    def command(self, target: float, actual: float, now: float | None = None) -> float:
        now = time.monotonic() if now is None else now
        ff = 0.0
        if self._last_target is not None and self._last_t is not None and now > self._last_t:
            dt = now - self._last_t
            rate = (target - self._last_target) / dt
            # the target jitters tick to tick; an unfiltered derivative made the (rate-type)
            # command flip between -1 and +1, so the wheels barely moved. Low-pass and clip it.
            a = min(1.0, dt / 0.35)
            self._rate_f = (1 - a) * self._rate_f + a * rate
            ff = float(np.clip(self.kff * self._rate_f / max(self.max_rate, 1e-3), -0.6, 0.6))
        self._last_target, self._last_t = target, now
        err = target - actual
        if abs(err) < self.deadband:
            err = 0.0
        u = self.kp * err + ff
        # positive semantic command steers right (reduces the CCW angle)
        return float(np.clip(-u, -1.0, 1.0))


class SpeedPID:
    def __init__(self, kp: float = 0.35, ki: float = 0.06, kd: float = 0.0, brake_gain: float = 0.25) -> None:
        self.kp, self.ki, self.kd, self.brake_gain = kp, ki, kd, brake_gain
        self.i = 0.0
        self.prev = None

    def reset(self) -> None:
        self.i = 0.0
        self.prev = None

    def step(self, v_target: float, v: float, dt: float, accel_ff: float = 0.0) -> tuple[float, float]:
        """Returns (throttle, brake) in 0..1."""
        err = v_target - v
        # anti-windup: do not integrate while the (capped) throttle is saturated
        if not (err > 0 and self.kp * err + self.ki * self.i >= 0.7):
            self.i = float(np.clip(self.i + err * dt, -8.0, 8.0))
        d = 0.0 if self.prev is None or dt <= 0 else (err - self.prev) / dt
        self.prev = err
        u = self.kp * err + self.ki * self.i + self.kd * d + accel_ff
        if u >= 0:
            return float(min(u, 1.0)), 0.0
        # small negative: just coast; larger: brake
        if u > -0.15 and err > -1.5:
            return 0.0, 0.0
        return 0.0, float(min(-u * self.brake_gain / 0.35, 1.0))


class Vehicle:
    """High-level actions with telemetry confirmation."""

    def __init__(self, bridge: Bridge | None = None) -> None:
        self.br = bridge or Bridge()
        self.br.enabled = True
        self.br.axes_enabled = True

    def t(self) -> Telemetry:
        return self.br.read()

    def wait_for(self, pred, timeout: float = 3.0, poll: float = 0.05) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.br.pump()
            if pred(self.t()):
                return True
            time.sleep(poll)
        return False

    def ensure(self, button: str, pred, timeout: float = 2.0, attempts: int = 3) -> bool:
        """Press a toggle button until the telemetry predicate holds."""
        for _ in range(attempts):
            if pred(self.t()):
                return True
            self.br.press(button)
            if self.wait_for(pred, timeout):
                return True
        return pred(self.t())

    def engine_on(self) -> bool:
        """Ignition sequence (1.62): electricity on (`engineelect`), then starter (`engine`)."""
        for _ in range(3):
            t = self.t()
            if t.engine_enabled:
                return True
            if not t.electric_enabled:
                self.br.press("engineelect", 0.2)
                self.wait_for(lambda t: t.electric_enabled, 2.0)
            self.br.press("engine", 0.2)
            if self.wait_for(lambda t: t.engine_enabled, 4.0):
                return True
        return bool(self.t().engine_enabled)

    def engine_off(self) -> bool:
        # 1.62: the start/stop key (E, semantic `engineelect`) stops a running engine; the
        # `engine` (starter) input does not
        if self.ensure("engineelect", lambda t: not t.engine_enabled, 3.0, attempts=2):
            return True
        return self.ensure("engine", lambda t: not t.engine_enabled, 3.0)

    def lights_on(self) -> bool:
        """Low beam on (driving without lights at night is fined: no_lights; lights in daylight are
        free). `lighton` switches them on directly; `light` cycles off -> parking -> low."""
        if self.t().light_low:
            return True
        self.br.press("lighton")
        if self.wait_for(lambda t: bool(t.light_low), 1.0):
            return True
        return self.ensure("light", lambda t: bool(t.light_low), 1.0, attempts=3)

    def parking_brake(self, on: bool) -> bool:
        return self.ensure("parkingbrake", lambda t: bool(t.parking_brake) == on)

    def blinker(self, side: str | None) -> None:
        t = self.t()
        want_l, want_r = side == "left", side == "right"
        if bool(t.lblinker) != want_l:
            self.br.press("lblinker")
            time.sleep(0.15)
        t = self.t()
        if bool(t.rblinker) != want_r:
            self.br.press("rblinker")
            time.sleep(0.15)

    def hazard(self, on: bool) -> bool:
        return self.ensure("flasher4way", lambda t: bool(t.hazard) == on)

    def describe(self) -> str:
        t = self.t()
        p = t.placement
        return (f"pos=({p.x:.1f},{p.y:.1f},{p.z:.1f}) hdg={p.heading:.4f} v={t.speed*3.6:.1f}km/h gear={t.gear} "
                f"eng={t.engine_enabled} pbrake={t.parking_brake} steer={t.effective_steering:+.3f} "
                f"delta={math.degrees(front_wheel_angle(t)):+.1f}deg truck={s(t.truck_name)}")
