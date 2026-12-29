"""Closed-loop driving along a planned path, with safety supervision and logging.

`drive_path()` is the low-level primitive: follow an (N, 2) world path to its end and stop.
Higher layers (route planning, job state machine) call it with route segments.
"""
from __future__ import annotations

import csv
import math
import os
import time
from dataclasses import dataclass, field

import numpy as np

from .follow import FollowParams, PathFollower
from .shm import Bridge, s
from .vehicle import Geometry, Vehicle, front_wheel_angle, pose_of

LOG_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "logs")


@dataclass
class DriveResult:
    ok: bool
    reason: str
    distance: float
    duration: float
    max_cte: float
    events: list = field(default_factory=list)


class Supervisor:
    """Detects situations where the autopilot must stop: collisions, AEBS, pause, lost telemetry."""

    def __init__(self, t0) -> None:
        self.wear0 = self._wear(t0)
        self.last_speed = t0.speed
        self.stuck_since: float | None = None

    @staticmethod
    def _wear(t) -> float:
        return t.wear_cabin + t.wear_chassis + t.wear_engine + t.wear_transmission + t.trailer[0].wear_body

    def check(self, t, want_throttle: float, now: float, dt: float) -> str:
        if t.paused:
            return "paused"
        w = self._wear(t)
        if w - self.wear0 > 0.003:
            self.wear0 = w
            return "damage"
        # deceleration over >= 0.2 s: per-tick differences are noisy enough that our own full
        # emergency braking (~6-8 m/s^2) used to read as an impact
        self.last_speed = t.speed
        hist = getattr(self, "_vhist", None)
        if hist is None:
            hist = self._vhist = []
        hist.append((now, t.speed))
        while len(hist) > 2 and now - hist[1][0] >= 0.2:
            hist.pop(0)
        t_old, v_old = hist[0]
        if now - t_old >= 0.15:
            decel = (v_old - t.speed) / (now - t_old)
            if decel > 10.0 and t.speed > 1.0:
                return "impact"
        if want_throttle > 0.3 and abs(t.speed) < 0.3:
            self.stuck_since = self.stuck_since or now
            if now - self.stuck_since > 6.0:
                return "stuck"
        else:
            self.stuck_since = None
        return ""


STOP_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "STOP")


def stop_requested() -> bool:
    """Graceful stop: create data/STOP. Never hard-kill a driving process - in the arcade
    gearbox an idle truck creeps in gear, so the parking brake must be set on the way out."""
    return os.path.exists(STOP_FILE)


def arcade_guard(v, t, thr: float, brk: float) -> tuple[float, float]:
    """Arcade (simple automatic) transmission: holding the brake at standstill selects reverse,
    and in reverse the throttle pedal brakes. Hold with the parking brake instead and get out of
    reverse before accelerating."""
    spd = t.speed
    if t.gear < 0:
        if spd < -0.3:
            return 0.6, 0.0          # rolling backwards: throttle = brake in reverse
        return 0.0, 0.0              # wait for neutral
    if thr <= 0.0 and brk > 0.0 and abs(spd) < 0.5:
        if not t.parking_brake:
            v.parking_brake(True)
        return 0.0, 0.0
    if thr > 0.0 and t.parking_brake:
        v.parking_brake(False)
    return thr, brk


def drive_path(path: np.ndarray, vehicle: Vehicle | None = None, params: FollowParams | None = None,
               speed_caps: np.ndarray | None = None, hz: float = 30.0, timeout: float | None = None,
               on_tick=None, log_name: str | None = None, traffic: bool = True, speed_limit: bool = True,
               park_at_end: bool = True, stop_after_m: float | None = None) -> DriveResult:
    v = vehicle or Vehicle()
    br: Bridge = v.br
    t = v.t()
    geom = Geometry.from_telemetry(t)
    fol = PathFollower(path, geom, params, speed_caps)
    sup = Supervisor(t)
    tm = None
    if traffic:
        try:
            from .traffic import TrafficMonitor
            tm = TrafficMonitor(fol.path)
        except Exception as e:  # pragma: no cover
            print("traffic monitor unavailable:", e)
    front_off = -geom.front_axle_z + 1.0   # bumper ~1 m ahead of the front axle
    if not t.engine_enabled:
        v.engine_on()
    v.lights_on()
    if t.parking_brake:
        v.parking_brake(False)
    os.makedirs(LOG_DIR, exist_ok=True)
    log_path = os.path.join(LOG_DIR, (log_name or time.strftime("drive_%Y%m%d_%H%M%S")) + ".csv")
    f = open(log_path, "w", newline="")
    w = csv.writer(f)
    w.writerow(["t", "x", "z", "hdg", "v", "v_t", "idx", "cte", "herr", "delta_cmd", "delta", "steer", "thr", "brk",
                "limit", "why"])
    period = 1.0 / hz
    start = time.monotonic()
    last = start
    x0, z0 = t.placement.x, t.placement.z
    dist = 0.0
    max_cte = 0.0
    reason, ok = "", False
    held_since = None           # standing behind a parked / stopped vehicle in our lane
    try:
        while True:
            now = time.monotonic()
            dt = now - last
            last = now
            t = br.read()
            if not br.alive(t):
                reason = "telemetry lost"
                break
            pose = pose_of(t)
            v_cap = None
            why_cap = ""
            if speed_limit and t.nav_speed_limit > 1.0:
                v_cap = t.nav_speed_limit
                why_cap = "limit"
            if tm is not None:
                for c in tm.limits(fol.state.idx, front_off, max(t.speed, 0.0)):
                    if v_cap is None or c.v_max < v_cap:
                        v_cap, why_cap = c.v_max, c.reason
            steer, thr, brk = fol.step(pose, t, max(dt, 1e-3), v_cap)
            st = fol.state
            max_cte = max(max_cte, abs(st.cte))
            why = sup.check(t, thr, now, dt)
            if why:
                reason = why
                break
            if st.aborted:
                reason = st.aborted
                break
            if on_tick:
                cmd = on_tick(t, fol)
                if cmd == "stop":
                    reason = "stopped by caller"
                    break
                if isinstance(cmd, tuple):  # (throttle, brake) override, e.g. from perception
                    thr, brk = cmd
            thr, brk = arcade_guard(v, t, thr, brk)
            br.set_axes(steering=steer, throttle=thr, brake=brk)
            dist += math.hypot(t.placement.x - x0, t.placement.z - z0)
            x0, z0 = t.placement.x, t.placement.z
            w.writerow([round(now - start, 3), round(pose.x, 2), round(pose.z, 2), round(pose.heading, 5),
                        round(t.speed, 2), round(st.v_target, 2), st.idx, round(st.cte, 3), round(st.heading_err, 4),
                        round(st.info.get("delta", 0.0), 4), round(front_wheel_angle(t), 4), round(steer, 3),
                        round(thr, 3), round(brk, 3), round(v_cap, 2) if v_cap is not None else "", why_cap])
            if st.done:
                ok, reason = True, "arrived"
                break
            if why_cap.startswith("lead#P") and abs(t.speed) < 0.5:
                held_since = held_since or now
                if now - held_since > 8.0:
                    # it will not move: hand over to the bypass manoeuvre (reason like "stuck")
                    reason = "blocked"
                    break
            else:
                held_since = None
            if stop_requested():
                reason = "stop requested"
                break
            if stop_after_m is not None and dist >= stop_after_m:
                reason = "distance reached"
                break
            if timeout and now - start > timeout:
                reason = "timeout"
                break
            sleep = period - (time.monotonic() - now)
            if sleep > 0:
                time.sleep(sleep)
    finally:
        # come to a controlled stop
        end = time.monotonic() + 8.0
        while time.monotonic() < end:
            t = br.read()
            if abs(t.speed) < 0.2:
                break
            if t.gear < 0:   # arcade reverse: throttle pedal brakes
                br.set_axes(steering=0.0, throttle=0.6, brake=0.0)
            else:
                br.set_axes(steering=0.0, throttle=0.0, brake=0.5 if ok else 0.8)
            time.sleep(0.05)
        br.set_axes(steering=0.0, throttle=0.0, brake=0.0)
        if park_at_end and abs(br.read().speed) < 0.3:
            v.parking_brake(True)
        br.set_axes(steering=0.0, throttle=0.0, brake=0.0)
        f.close()
    return DriveResult(ok, reason, dist, time.monotonic() - start, max_cte, [fol.state.idx, len(fol.path)])


def reverse_straight(meters: float, vehicle: Vehicle | None = None, v_max: float = 1.2, timeout: float = 40.0) -> float:
    """Back up `meters` keeping the trailer in line (reverse_arc with a straight trailer path).
    Returns the distance actually covered."""
    return reverse_arc(meters, vehicle, 0.0, v_max=v_max, timeout=timeout, log=None)


def _reverse_pedals(t, v_max: float) -> tuple[float, float]:
    """(throttle, brake) to back up at ~v_max with the arcade transmission: the brake pedal at a
    standstill selects reverse, then the brake pedal drives backwards and the throttle brakes."""
    spd = -t.speed   # positive when moving backwards
    if t.gear > 0 and t.speed > 0.3:
        return 0.0, 0.6
    if spd < v_max * 0.7:
        return 0.0, 0.35
    if spd > v_max:
        return (0.3 if t.gear < 0 else 0.0), 0.0
    return 0.0, 0.15


def _yaws(t) -> tuple[float, float]:
    """Truck and trailer yaw (rad); the trailer's is the truck's without a trailer."""
    a = t.placement.heading * 2 * math.pi
    return a, (t.trailer[0].placement.heading * 2 * math.pi if t.trailer[0].connected else a)


def reverse_arc(meters: float, vehicle: Vehicle | None = None, kappa_t: float = 0.0, v_max: float = 1.2,
                timeout: float | None = None, log=print) -> float:
    """Back up `meters` (path length of the truck origin, as yard.Segment.length) so that the
    trailer follows an arc of curvature `kappa_t` (1/m, + = right as in yard.step_rig; 0 = straight
    back, keeping / bringing the trailer in line). Without a trailer the truck follows the arc.

    Control (yard.RevArcCtl, which the planner simulates): trailer heading reference -> articulation
    reference -> truck curvature -> front wheel angle -> lateral.SteerActuator. The wheels are first
    set at a standstill to the controller's initial command (the planner assumes that), then the
    rig backs up at ~1 m/s. Aborts beyond yard.REV_ART_MAX articulation, on damage or STOP.
    Returns the distance covered (backwards positive)."""
    from .lateral import SteerActuator
    from .yard import REV_ART_MAX, RevArcCtl, Rig
    v = vehicle or Vehicle()
    br = v.br
    t = br.read()
    if not t.engine_enabled:
        v.engine_on()
    rig = Rig.from_telemetry(t)
    ctl = RevArcCtl(rig, kappa_t)
    if timeout is None:
        timeout = 20.0 + 3.0 * meters
    a, at = _yaws(t)
    th_ref, d0 = ctl.start(_wrap(a - at), at)
    # 1. pre-steer at a standstill (held by the parking brake: the brake pedal would select reverse)
    if abs(t.speed) < 0.3 and abs(front_wheel_angle(t) - d0) > 0.03:
        if not t.parking_brake:
            v.parking_brake(True)
        act = SteerActuator()
        end = time.monotonic() + 5.0
        while time.monotonic() < end and not stop_requested():
            t = br.read()
            dl = front_wheel_angle(t)
            if abs(dl - d0) < 0.02:
                break
            br.set_axes(steering=act.command(d0, dl, 0.0, time.monotonic()), throttle=0.0, brake=0.0)
            time.sleep(0.03)
        br.set_axes(steering=0.0, throttle=0.0, brake=0.0)      # rate-type input: 0 holds the wheels
        t = br.read()
    if t.parking_brake:
        v.parking_brake(False)
    # 2. back up
    act = SteerActuator()
    p = t.placement
    a, at = _yaws(t)
    last = (p.x, p.z, p.x + math.sin(a) * rig.rear_axle_z, p.z + math.cos(a) * rig.rear_axle_z)
    wear0 = Supervisor._wear(t)
    start = time.monotonic()
    d = 0.0
    phi = phi_ref = _wrap(a - at)
    phi_max = abs(phi)
    why = "timeout"
    prog_t, prog_d = start, 0.0
    try:
        while time.monotonic() - start < timeout:
            t = br.read()
            now = time.monotonic()
            p = t.placement
            a, at = _yaws(t)
            fx, fz = -math.sin(a), -math.cos(a)
            rx, rz = p.x - fx * rig.rear_axle_z, p.z - fz * rig.rear_axle_z
            dx, dz = p.x - last[0], p.z - last[1]
            step = math.hypot(dx, dz)
            d += -step if dx * fx + dz * fz > 0 else step          # truck origin path, backwards +
            th_ref = ctl.advance(th_ref, -((rx - last[2]) * fx + (rz - last[3]) * fz))
            last = (p.x, p.z, rx, rz)
            phi = _wrap(a - at)
            phi_max = max(phi_max, abs(phi))
            if d >= meters - 0.3 * abs(t.speed):
                why = "distance"
                break
            if Supervisor._wear(t) - wear0 > 0.003:
                why = "damage"
                break
            if d > prog_d + 0.15:
                prog_t, prog_d = now, d
            elif now - prog_t > 4.0:
                why = "stalled"          # pushing against something that does not damage the rig
                break
            if stop_requested():
                why = "stop requested"
                break
            if abs(phi) > math.radians(REV_ART_MAX):
                why = "articulation limit"
                break
            d_ref, phi_ref, th_ref = ctl.command(phi, at, th_ref)
            st = act.command(d_ref, front_wheel_angle(t), t.speed, now)
            thr, brk = _reverse_pedals(t, v_max)
            br.set_axes(steering=st, throttle=thr, brake=brk)
            time.sleep(0.03)
    finally:
        end = time.monotonic() + 6.0
        while time.monotonic() < end and abs(br.read().speed) > 0.15:
            if br.read().gear > 0:
                br.set_axes(steering=0.0, throttle=0.0, brake=0.6)
            else:
                br.set_axes(steering=0.0, throttle=0.6, brake=0.0)   # throttle brakes in reverse
            time.sleep(0.03)
        br.set_axes(steering=0.0, throttle=0.0, brake=0.0)
        v.parking_brake(True)
    if log:
        log(f"reverse_arc: {d:.1f}/{meters:.1f} m, trailer kappa {kappa_t:+.3f}: art {math.degrees(phi):+.0f} deg "
            f"(ref {math.degrees(phi_ref):+.0f}, max {math.degrees(phi_max):.0f}) - {why}")
    return d


def _wrap(a: float) -> float:
    return math.atan2(math.sin(a), math.cos(a))


def articulation(t) -> float:
    """Truck yaw minus trailer yaw, radians in (-pi, pi]; 0 without a trailer."""
    if not t.trailer[0].connected:
        return 0.0
    d = (t.placement.heading - t.trailer[0].placement.heading) * 2 * math.pi
    return math.atan2(math.sin(d), math.cos(d))


LAST_STRAIGHTEN_STALLED = False


def straighten_trailer(vehicle: Vehicle | None = None, target_deg: float = 12.0, max_m: float = 30.0,
                       v_max: float = 1.5, log=print) -> bool:
    """Pull forward steering against the articulation until the trailer is roughly in line.
    (Positive steer = right; a truck yawed right of its trailer (art < 0) steers left.)"""
    v = vehicle or Vehicle()
    br = v.br
    t = br.read()
    if not t.trailer[0].connected:
        return True
    if not t.engine_enabled:
        v.engine_on()
    if t.parking_brake:
        v.parking_brake(False)
    x0, z0 = t.placement.x, t.placement.z
    wear0 = Supervisor._wear(t)
    ok = False
    start = time.monotonic()
    prog_t, prog_p = start, (x0, z0)
    global LAST_STRAIGHTEN_STALLED
    LAST_STRAIGHTEN_STALLED = False
    try:
        while time.monotonic() - start < 90:
            t = br.read()
            art = articulation(t)
            if abs(math.degrees(art)) < target_deg:
                ok = True
                break
            if math.hypot(t.placement.x - x0, t.placement.z - z0) > max_m:
                break
            if Supervisor._wear(t) - wear0 > 0.003 or stop_requested():
                break
            now = time.monotonic()
            if math.hypot(t.placement.x - prog_p[0], t.placement.z - prog_p[1]) > 0.15:
                prog_t, prog_p = now, (t.placement.x, t.placement.z)
            elif now - prog_t > 4.0:
                # pushing against something (gate post, kerb, AEBS hold): give up, the caller backs off
                log(f"straighten: no progress for 4 s - blocked ahead")
                LAST_STRAIGHTEN_STALLED = True
                break
            steer = float(np.clip(art / math.radians(35), -1.0, 1.0))
            if t.gear < 0:
                thr, brk = (0.6, 0.0) if t.speed < -0.3 else (0.0, 0.0)
            elif t.speed < v_max * 0.7:
                thr, brk = 0.35, 0.0
            elif t.speed > v_max:
                thr, brk = 0.0, 0.3
            else:
                thr, brk = 0.12, 0.0
            br.set_axes(steering=steer, throttle=thr, brake=brk)
            time.sleep(0.03)
    finally:
        end = time.monotonic() + 6
        while time.monotonic() < end and abs(br.read().speed) > 0.15:
            br.set_axes(steering=0.0, throttle=0.0, brake=0.6)
            time.sleep(0.03)
        br.set_axes(steering=0.0, throttle=0.0, brake=0.0)
        v.parking_brake(True)
    log(f"straighten_trailer: art {math.degrees(articulation(br.read())):.0f} deg, ok={ok}")
    return ok
