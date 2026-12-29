"""Tractor-semitrailer plant: identified actuators + kinematic single-track geometry.

State (SCS world frame, x east, z south; yaw a = 2*pi*heading, forward = (-sin a, -cos a)):
  truck placement origin (x, z), truck yaw a, trailer yaw at, signed speed v (+ forward),
  bicycle front-wheel angle delta (CCW/left +), arcade gear, parking brake, engine/electrics.

Steering (identified, ets2bot.ident.SteeringModel):
    d(delta)/dt = -k(v) * u(t - delay) - c(v) * delta,   |delta| <= max_delta
  u = semantic steering input, + = right. Integrated exactly over a frame (u, k, c held).

Pedals (identified, ets2bot.ident.LongitudinalModel): each pedal command passes a pure delay
(throttle_delay / brake_delay) and a first-order lag (throttle_lag / brake_lag; exact per-frame step,
LongitudinalModel.lagged) before it acts; the arcade logic and the model see these effective pedals.

Longitudinal (identified, ets2bot.ident.LongitudinalModel.accel(v, throttle, brake, mass, grade):
the drivetrain-engaged model; gear-change traction interruptions are not simulated because their
timing is not identified), with the arcade (simple automatic) transmission as observed in the game:
  * brake held at a standstill for REVERSE_HOLD s engages reverse; in reverse the brake pedal drives
    backwards and the throttle pedal brakes (autopilot.arcade_guard, _reverse_pedals);
  * stopped in reverse with the brake released -> neutral; throttle from neutral -> forward gear.
  The pedals are mapped onto the model's (drive, brake) inputs in the current drive direction; the
  model is evaluated at the speed magnitude. Braking is friction: it stops the rig, never reverses
  it (a standstill is held while the brake decel at v=0 exceeds the net drive accel).
  Parking brake = full service brake (brake = 1): the spring brakes act on the same wheels; their
  own strength is not identified.

Kinematics (no tyre slip - no cornering stiffness is identified):
  rear axle R moves along fwd(a) at v, yaw rate a' = v tan(delta) / L, where L is the E3 effective
  wheelbase SteeringModel.L_eff(|v|) when ident provides an identified (non-provisional) E3 fit, and
  the snapshot wheelbase otherwise,
  kingpin K = R - fwd(a) * h  (h = fifth wheel behind the driven axle),
  trailer axle has no lateral slip:  at' = -(v_K . right(at)) / L2,
  v_K = v fwd(a) + h a' right(a).
Integrated with the midpoint rule per frame (1/60 s).
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field

import numpy as np

from .rig import RigGeometry

TAU = 2.0 * math.pi
REVERSE_HOLD = 0.3   # s - brake held at a standstill before reverse engages (verified live in the
                     # game, the arcade transmission)


def fwd(a: float) -> np.ndarray:
    return np.array([-math.sin(a), -math.cos(a)])


def right(a: float) -> np.ndarray:
    return np.array([math.cos(a), -math.sin(a)])


def wrap(a: float) -> float:
    return (a + math.pi) % TAU - math.pi


@dataclass
class PlantState:
    x: float
    z: float
    a: float                    # truck yaw (rad) = 2*pi*heading
    at: float                   # trailer yaw (rad)
    v: float = 0.0              # m/s, + forward
    delta: float = 0.0          # rad, + left
    y: float = 0.0              # elevation of the truck origin
    yt: float = 0.0             # elevation of the trailer origin
    grade: float = 0.0          # rise/run along the truck's forward direction
    gear: int = 0
    parking_brake: bool = False
    engine: bool = True
    electric: bool = True
    accel: float = 0.0          # m/s^2 along forward (last frame)
    yaw_rate: float = 0.0       # rad/s
    odometer: float = 0.0       # m
    stand_brake_t: float = 0.0  # s the brake has been held at a standstill


@dataclass
class Pedals:
    steer: float = 0.0
    throttle: float = 0.0
    brake: float = 0.0


class DelayLine:
    """Pure transport delay of a piecewise-constant input: value(t) = the input applied at t - delay."""

    def __init__(self, delay: float, u0: float = 0.0) -> None:
        self.delay = max(float(delay), 0.0)
        self._hist: deque = deque()
        self._now = float(u0)

    def push(self, t: float, u: float) -> None:
        u = float(u)
        last = self._hist[-1][1] if self._hist else self._now
        if u != last:
            self._hist.append((float(t), u))

    def value(self, t: float) -> float:
        while self._hist and self._hist[0][0] <= t - self.delay + 1e-12:
            self._now = self._hist.popleft()[1]
        return self._now


class Plant:
    def __init__(self, geom: RigGeometry, lon, steer, state: PlantState, mass_kg: float | None = None,
                 terrain=None, frame: float = 1.0 / 60.0) -> None:
        self.g = geom
        self.lon = lon                  # ident.LongitudinalModel
        self.st_model = steer           # ident.SteeringModel
        self.s = state
        self.mass = mass_kg
        self.terrain = terrain          # object with height(x, z) -> float | None
        self.frame = frame
        self.t = 0.0
        self.last_in = Pedals()
        # input delay lines (identified delays; 0 for a model without them)
        self._steer_d = DelayLine(getattr(steer, "delay", 0.0))
        self._thr_d = DelayLine(getattr(lon, "throttle_delay", 0.0))
        self._brk_d = DelayLine(getattr(lon, "brake_delay", 0.0))
        self.eff = Pedals()             # effective pedals (after delay and lag) acting in the last frame
        kin_ok = not getattr(steer, "kinematic_provisional", True) and callable(getattr(steer, "L_eff", None))
        self._L_eff = steer.L_eff if kin_ok else None
        self.speed_override = None      # t -> signed speed: replaces the longitudinal model (lateral-only replay)
        self._y_known = self._yt_known = False
        self._update_terrain()

    # ------------------------------------------------------------------ geometry helpers
    def rear_axle(self, s: PlantState | None = None) -> np.ndarray:
        s = s or self.s
        return np.array([s.x, s.z]) - fwd(s.a) * self.g.rear_axle_z

    def kingpin(self, s: PlantState | None = None) -> np.ndarray:
        s = s or self.s
        return np.array([s.x, s.z]) - fwd(s.a) * self.g.hook_z

    def trailer_origin(self, s: PlantState | None = None) -> np.ndarray:
        s = s or self.s
        return self.kingpin(s) + fwd(s.at) * self.g.trailer_hook_z

    def truck_point(self, local_x: float, local_z: float, s: PlantState | None = None) -> np.ndarray:
        s = s or self.s
        return np.array([s.x, s.z]) - fwd(s.a) * local_z + right(s.a) * local_x

    def wheel_points(self) -> np.ndarray:
        """World (x, z) of every wheel contact point: truck wheels, then trailer wheels."""
        s = self.s
        pts = [np.array([s.x, s.z]) - fwd(s.a) * wz + right(s.a) * wx for wx, wz in self.g.truck_wheels]
        if self.g.has_trailer:
            o = self.trailer_origin()
            pts += [o - fwd(s.at) * wz + right(s.at) * wx for wx, wz in self.g.trailer_wheels]
        return np.array(pts)

    # ------------------------------------------------------------------ inputs
    def set_steer(self, t: float, u: float) -> None:
        """Steering input value as the game receives it at time t."""
        self._steer_d.push(t, float(np.clip(u, -1.0, 1.0)))

    def set_pedals(self, t: float, throttle: float, brake: float) -> None:
        """Pedal commands as the game receives them at time t."""
        self._thr_d.push(t, float(np.clip(throttle, 0.0, 1.0)))
        self._brk_d.push(t, float(np.clip(brake, 0.0, 1.0)))

    def prime(self, history, t_end: float | None = None) -> None:
        """Settle the input delays and lags on a command history [(t, steer, throttle, brake), ...]
        with t <= the plant time (used to start a replay window mid-log). The vehicle does not move."""
        t_end = self.t if t_end is None else t_end
        rows = sorted(history)
        if not rows:
            return
        for t, u, th, br in rows:
            self.set_steer(t, u)
            self.set_pedals(t, th, br)
        t = rows[0][0]
        self.eff = Pedals(0.0, self._thr_d.value(t), self._brk_d.value(t))
        while t < t_end - 1e-9:
            dt = min(self.frame, t_end - t)
            self._lag_pedals(t, dt)
            t += dt

    def _lag_pedals(self, t: float, dt: float) -> Pedals:
        """Effective pedals for the frame [t, t + dt) (value at its start) and the lag state after it."""
        cur = Pedals(0.0, self.eff.throttle, self.eff.brake)
        ut, ub = self._thr_d.value(t), self._brk_d.value(t)
        lag = getattr(self.lon, "lagged", None)
        if lag is None:
            cur = Pedals(0.0, ut, ub)
            self.eff = cur
            return cur
        self.eff = Pedals(0.0, lag(cur.throttle, ut, dt, "throttle"), lag(cur.brake, ub, dt, "brake"))
        return cur

    # ------------------------------------------------------------------ longitudinal
    def _acc(self, v: float, drive: float, brake: float, grade: float) -> float:
        return float(self.lon.accel(v, drive, brake, self.mass, grade))

    def _longitudinal(self, p: Pedals, dt: float) -> float:
        """New signed speed after dt (also updates gear / reverse-hold state)."""
        s = self.s
        thr = float(np.clip(p.throttle, 0.0, 1.0))
        brk = float(np.clip(p.brake, 0.0, 1.0))
        standing = s.v == 0.0
        # --- arcade gear logic
        if standing:
            if s.gear >= 0 and brk > 0.0 and thr == 0.0:
                s.stand_brake_t += dt
                if s.stand_brake_t >= REVERSE_HOLD and s.engine and not s.parking_brake:
                    s.gear = -1
            else:
                s.stand_brake_t = 0.0
            if s.gear < 0 and brk == 0.0:
                s.gear = 0                       # reverse released at a standstill: neutral
            if s.gear >= 0 and thr > 0.0 and s.engine:
                s.gear = max(s.gear, 1)
        else:
            s.stand_brake_t = 0.0
        d = -1.0 if s.gear < 0 else 1.0
        drive, bp = (brk, thr) if s.gear < 0 else (thr, brk)
        if not s.engine or s.gear == 0:
            drive = 0.0
        if s.parking_brake:
            bp = 1.0
        spd = d * s.v                            # speed along the drive direction (>= 0)
        gd = d * s.grade
        if spd > 0.0:
            a = self._acc(spd, drive, bp, gd)
            spd_new = spd + a * dt
            if spd_new <= 0.0:
                # friction brings it to rest within the frame (it does not push it backwards)
                spd_new = 0.0
        else:
            a_free = self._acc(0.0, drive, 0.0, gd)
            a_brk = a_free - self._acc(0.0, drive, bp, gd)      # >= 0: what the brakes can hold
            a = a_free - a_brk if a_free > a_brk else 0.0
            spd_new = max(0.0, a * dt)
        s.accel = d * (spd_new - spd) / dt
        return d * spd_new

    # ------------------------------------------------------------------ step
    def _update_terrain(self) -> None:
        if self.terrain is None:
            return
        s = self.s
        L = max(self.g.wheelbase, 1e-3)
        ref = s.y if self._y_known else None             # the rig stays on the level it is on
        hf = self.terrain.height(*self.truck_point(0.0, self.g.front_axle_z), ref=ref)
        hr = self.terrain.height(*self.truck_point(0.0, self.g.rear_axle_z), ref=ref)
        h0 = self.terrain.height(s.x, s.z, ref=ref)
        if hf is not None and hr is not None:
            s.grade = (hf - hr) / L
        if h0 is not None:
            s.y = h0
            self._y_known = True
        if self.g.has_trailer:
            ht = self.terrain.height(*self.trailer_origin(), ref=s.yt if self._yt_known else (s.y if self._y_known else None))
            if ht is not None:
                s.yt = ht
                self._yt_known = True

    def step(self, p: Pedals, dt: float | None = None) -> None:
        """One frame. p = the commands at the frame start: its pedals enter the pedal delay lines here;
        the steering command enters through set_steer() (which carries the publication times)."""
        dt = self.frame if dt is None else dt
        s = self.s
        self.last_in = p
        self.set_pedals(self.t, p.throttle, p.brake)
        pe = self._lag_pedals(self.t, dt)
        # steering actuator
        u = self._steer_d.value(self.t)
        av = abs(s.v)
        k, c = float(self.st_model.k(av)), float(self.st_model.c(av))
        d0 = s.delta
        if c > 1e-9:
            dinf = -k * u / c
            d1 = dinf + (d0 - dinf) * math.exp(-c * dt)
        else:
            d1 = d0 - k * u * dt
        md = float(self.st_model.max_delta)
        d1 = float(np.clip(d1, -md, md))
        # longitudinal
        v0 = s.v
        if self.speed_override is not None:
            v1 = float(self.speed_override(self.t + dt))
            s.accel = (v1 - v0) / dt
        else:
            v1 = self._longitudinal(pe, dt)
        # kinematics, midpoint
        vm, dm = 0.5 * (v0 + v1), 0.5 * (d0 + d1)
        L, h, L2 = self.g.wheelbase, self.g.hitch_offset, self.g.trailer_wheelbase
        if self._L_eff is not None:
            L = float(self._L_eff(abs(vm)))
        R = self.rear_axle()

        def deriv(a: float, at: float):
            ad = vm * math.tan(dm) / L
            vk = vm * fwd(a) + h * ad * right(a)
            atd = -float(vk @ right(at)) / L2 if self.g.has_trailer else ad
            return ad, atd

        ad1, atd1 = deriv(s.a, s.at)
        am, atm = s.a + 0.5 * dt * ad1, s.at + 0.5 * dt * atd1
        ad2, atd2 = deriv(am, atm)
        R = R + fwd(am) * vm * dt
        s.a = s.a + ad2 * dt
        s.at = s.at + atd2 * dt if self.g.has_trailer else s.a
        p0 = R + fwd(s.a) * self.g.rear_axle_z
        s.odometer += abs(vm) * dt
        s.x, s.z = float(p0[0]), float(p0[1])
        s.v, s.delta = v1, d1
        s.yaw_rate = ad2
        self.t += dt
        self._update_terrain()

    @property
    def articulation(self) -> float:
        return wrap(self.s.a - self.s.at)
