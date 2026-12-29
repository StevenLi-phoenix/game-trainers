"""ets2bot.sim: clock, bridge (control seq, paused clock), plant, events, footprint sampling (no map needed).

The ident models are replaced by test doubles here (`_Lon`, `_Steer`): they only exercise the
plumbing and the kinematics; they are not plant models and are never used by the simulator itself.
"""
from __future__ import annotations

import math

import numpy as np
import pytest

from ets2bot.sim.clock import SimClock, TimeProxy
from ets2bot.sim.metrics import footprint_points
from ets2bot.sim.plant import REVERSE_HOLD, fwd, right
from ets2bot.sim.traffic import IDM, Agent, Box, Polyline, SimTraffic
from ets2bot.sim.world import World, StartPose


class _Lon:                         # test double: throttle 1 -> +1 m/s^2, brake 1 -> -4 m/s^2
    def accel(self, v, throttle, brake, mass_kg=None, grade=0.0):
        return 1.0 * throttle - 4.0 * brake

    def inputs_for(self, a, v, mass_kg=None, grade=0.0):
        return (max(a, 0.0), max(-a, 0.0) / 4.0)

    def a_max(self, v, mass_kg=None, grade=0.0):
        return 1.0

    def b_max(self, v, mass_kg=None, grade=0.0):
        return 4.0


class _Steer:                       # test double: pure rate actuator
    delay = 0.05
    max_delta = 0.65

    def __init__(self, k=0.3, c=0.0):
        self._k, self._c = k, c

    def k(self, v):
        return self._k

    def c(self, v):
        return self._c


def world(**kw) -> World:
    return World(StartPose(0.0, 0.0, kw.pop("heading", 0.0), v=kw.pop("v", 0.0), delta=kw.pop("delta", 0.0)),
                 lon=_Lon(), steer=kw.pop("steer", _Steer()), **kw)


def _e10() -> dict:
    """The measured E10 records (data/ui_timing.json)."""
    import json
    from ets2bot.sim.world import UI_TIMING
    with open(UI_TIMING, encoding="utf-8") as f:
        return json.load(f)["records"]


def _record(rec: dict, key: str) -> tuple[list, float]:
    """(samples, max_s) of toggle.<key>; a key without a record: the pooled non-engine toggle records."""
    v = rec.get(f"toggle.{key}")
    if v:
        return v["value"]["samples_s"], v["value"]["max_s"]
    others = [r["value"] for k, r in rec.items() if k.startswith("toggle.") and k != "toggle.engine.on"]
    return [x for o in others for x in o["samples_s"]], max(o["max_s"] for o in others)


def _stat(rec: dict, key: str, mode: str) -> float:
    s, mx = _record(rec, key)
    return float(np.median(s)) if mode == "median" else float(mx)


def _light(t) -> str:
    return "low" if t.light_low else ("parking" if t.light_parking else "off")


def test_protocols():
    from ets2bot.contracts import BridgeLike, Clock, TrafficLike
    w = world()
    assert isinstance(w.bridge, BridgeLike)
    assert isinstance(SimTraffic(w), TrafficLike)
    assert isinstance(w.clock, Clock)


def test_clock_steps_world_in_frames():
    w = world()
    w.clock.sleep(1.0)
    assert w.frames == 60
    w.clock.sleep_until(2.5)
    assert w.frames == 150 and w.clock.now() == pytest.approx(2.5)
    w.clock.sleep_until(1.0)                 # in the past: returns at once
    assert w.frames == 150


def test_timeproxy_and_spin_guard():
    c = SimClock()
    tp = TimeProxy(c)
    t0 = tp.monotonic()
    tp.sleep(0.25)
    assert tp.monotonic() - t0 == pytest.approx(0.25)
    for _ in range(5000):                   # a busy-wait loop still sees time advance
        tp.monotonic()
    assert c.spin_advances > 0
    assert tp.strftime("%Y")                # delegates formatting


def test_charged_clock_counts_compute():
    c = SimClock(charged=True)
    t0 = c.now()
    s = 0.0
    for i in range(200000):
        s += i
    assert c.now() > t0
    c.sleep_until(c.now() + 0.1)
    assert c.now() >= t0 + 0.1


def test_bridge_liveness_and_axes():
    w = world()
    br = w.bridge
    br.set_axes(steering=0.0, throttle=1.0)            # not enabled: the plugin ignores it
    w.clock.sleep(1.0)
    assert br.read().speed == 0.0
    br.enabled = br.axes_enabled = True
    br.set_axes(throttle=1.0)
    w.clock.sleep(0.5)                                  # heartbeat 0.5 s old: still live
    v1 = br.read().speed
    assert v1 > 0.3
    w.clock.sleep(1.0)                                  # no pump for > 600 ms: control dead
    t = br.read()
    assert t.input_throttle == 0.0
    assert br.alive(t)


def test_button_rising_edge_and_lost_press():
    w = world()
    br = w.bridge
    br.enabled = True
    br.press("lblinker", 0.12)
    w.clock.sleep(0.2)
    assert br.read().lblinker == 1
    br.press("rblinker", 0.12)                          # opposite side: left goes off
    w.clock.sleep(0.2)
    t = br.read()
    assert t.rblinker == 1 and t.lblinker == 0
    br.press("rblinker", 0.001)                         # released before the next frame start: lost
    w.clock.sleep(0.2)
    assert br.read().rblinker == 1
    with pytest.raises(ValueError):
        br.press("no_such_button")


def test_heading_convention_and_steering_sign():
    w = world(v=10.0, heading=0.1)
    br = w.bridge
    br.enabled = br.axes_enabled = True
    br.set_axes(steering=0.0, throttle=0.0)
    t0 = br.read()
    w.clock.sleep(1.0)
    br.pump()
    t1 = br.read()
    a = 0.1 * 2 * math.pi
    d = np.array([t1.placement.x - t0.placement.x, t1.placement.z - t0.placement.z])
    assert d @ fwd(a) > 9.0 and abs(d @ right(a)) < 1e-6
    br.set_axes(steering=1.0)                            # + = right: heading (CCW +) decreases
    for _ in range(5):
        w.clock.sleep(0.1)
        br.pump()
    t2 = br.read()
    dh = (t2.placement.heading - t1.placement.heading + 0.5) % 1.0 - 0.5
    assert dh < 0.0
    k = next(i for i in range(t2.wheel_count) if t2.wheel_steerable[i])
    assert t2.wheel_steering[k] < 0.0


def test_steady_turn_kinematics():
    st = _Steer(k=0.0, c=0.0)                            # hold the wheel angle
    w = world(v=5.0, delta=0.2, steer=st)
    br = w.bridge
    br.enabled = br.axes_enabled = True
    for _ in range(600):                                 # 60 s: trailer settles
        br.set_axes(throttle=0.0, brake=0.0)
        w.clock.sleep(0.1)
    s, g = w.plant.s, w.geom
    L, a, L2 = g.wheelbase, g.hitch_offset, g.trailer_wheelbase
    # constant speed is not held by the double (coast = 0 m/s^2): yaw rate law at the current v
    assert s.yaw_rate == pytest.approx(s.v * math.tan(0.2) / L, rel=1e-6)
    R1 = L / math.tan(0.2)
    # steady state (architecture.md 2.3.1): trailer-axle radius R2 = sqrt(R1^2 + a^2 - L2^2) about the
    # turn centre, which lies R1 to the left of the rear axle (delta > 0 = left)
    O = w.plant.rear_axle() - right(s.a) * R1
    T = w.plant.trailer_origin() - fwd(s.at) * g.trailer_axle_z
    assert float(np.linalg.norm(T - O)) == pytest.approx(math.sqrt(R1 * R1 + a * a - L2 * L2), abs=0.02)


def test_arcade_reverse():
    w = world()
    br = w.bridge
    br.enabled = br.axes_enabled = True
    br.set_axes(brake=1.0)
    for _ in range(int(REVERSE_HOLD / 0.05) + 2):
        w.clock.sleep(0.05)
        br.pump()
    assert br.read().gear == -1
    w.clock.sleep(0.4)
    br.pump()
    assert br.read().speed < 0.0                        # brake drives backwards in reverse
    v_rev = br.read().speed
    br.set_axes(brake=0.0, throttle=1.0)                # throttle brakes in reverse ...
    w.clock.sleep(0.05)
    br.pump()
    assert v_rev < br.read().speed <= 0.0
    for _ in range(40):                                 # ... then, stopped, selects forward
        w.clock.sleep(0.05)
        br.pump()
    t = br.read()
    assert t.gear == 1 and t.speed > 0.0


def test_crash_event_and_new_events():
    w = world()
    path = np.array([[0.0, -200.0], [0.0, 200.0]])       # along +z through the rig
    ag = Agent(1, Polyline(path), 200.0, 0.0, IDM(10.0, 1.6, 2.0, 0.73, 1.67, 9.8, 4.0), Box(1.8, 1.5, 4.5),
               stopped=True)
    br = w.bridge
    br.new_events()                                     # first call: baseline
    w.traffic.add(ag)
    w.clock.sleep(0.1)
    ev = br.new_events()
    assert ("player.fined", {"fine.offence": "crash", "fine.amount": "220"}) in ev
    w.clock.sleep(0.5)
    assert br.new_events() == []                        # contact persists: one fine per contact


def test_traffic_view_like_ets2la():
    w = world()
    path = np.array([[0.0, -400.0], [0.0, -10.0]])
    w.traffic.add(Agent(7, Polyline(path), 50.0, 10.0, IDM(10.0, 1.6, 2.0, 0.73, 1.67, 9.8, 4.0), Box(1.8, 1.5, 4.5)))
    w.clock.sleep(0.5)
    tr = SimTraffic(w)
    vs = tr.traffic()
    assert len(vs) == 1 and vs[0].id == 7 and vs[0].speed == pytest.approx(10.0, abs=0.05)
    assert tr.parked() == [] and tr.semaphores() == []


def test_footprint_points():
    A = np.array([[0, 0], [1, 0], [1, 1], [0, 1]], float)
    pts = footprint_points([A * 10.0], 0.5)
    gaps = np.linalg.norm(np.diff(np.vstack([pts, pts[:1]]), axis=0), axis=1)
    assert gaps.max() <= 0.5 + 1e-9


class _LonDelayed(_Lon):            # test double with pedal delay and lag, the ident API's attributes
    throttle_delay, throttle_lag = 0.2, 0.3
    brake_delay, brake_lag = 0.1, 0.0

    def lagged(self, u_eff, u_cmd_delayed, dt, which="throttle"):
        tau = self.throttle_lag if which == "throttle" else self.brake_lag
        return u_cmd_delayed if tau <= 0 else u_cmd_delayed + (u_eff - u_cmd_delayed) * math.exp(-dt / tau)


def test_pedal_delay_and_lag():
    from ets2bot.sim.plant import Pedals, Plant, PlantState
    from ets2bot.sim.rig import load_rig
    geom = load_rig()[2]
    pl = Plant(geom, _LonDelayed(), _Steer(), PlantState(0.0, 0.0, 0.0, 0.0, gear=1))
    dt = pl.frame
    v = []
    for i in range(int(2.0 / dt)):
        pl.step(Pedals(0.0, 1.0, 0.0), dt)
        v.append(pl.s.v)
    v = np.array(v)
    t = (np.arange(len(v)) + 1) * dt
    assert (v[t <= 0.2 - dt] == 0.0).all() and v[t > 0.2 + 2 * dt][0] > 0.0      # pure delay
    # first-order lag of the double: v(t) = (t - d) - tau (1 - exp(-(t - d)/tau)) for a = 1 * u_eff
    k = int(round(1.5 / dt)) - 1
    te = t[k] - 0.2
    assert v[k] == pytest.approx(te - 0.3 * (1 - math.exp(-te / 0.3)), abs=0.03)
    assert pl.eff.throttle == pytest.approx(1 - math.exp(-(2.0 - 0.2) / 0.3), abs=0.02)


def test_prime_settles_inputs():
    from ets2bot.sim.plant import Plant, PlantState
    from ets2bot.sim.rig import load_rig
    pl = Plant(load_rig()[2], _LonDelayed(), _Steer(), PlantState(0.0, 0.0, 0.0, 0.0, gear=1, v=10.0))
    pl.prime([(-2.0, 0.0, 0.6, 0.0)], 0.0)
    assert pl.eff.throttle == pytest.approx(0.6 * (1 - math.exp(-(2.0 - 0.2) / 0.3)), abs=1e-3)
    assert pl.s.v == 10.0 and pl.s.x == 0.0


def test_provisional_model_refused():
    from ets2bot.sim.world import ProvisionalModel
    lon = _Lon()
    lon.provisional = True
    with pytest.raises(ProvisionalModel):
        World(StartPose(0.0, 0.0, 0.0), lon=lon, steer=_Steer())
    w = World(StartPose(0.0, 0.0, 0.0), lon=lon, steer=_Steer(), allow_provisional=True)
    assert w.provisional


def test_replay_window_plumbing():
    """A straight coast at constant speed (the double coasts at 0 m/s^2) is reproduced exactly,
    with the model speed and with the logged speed."""
    from ets2bot.sim import replay
    from ets2bot.sim.rig import load_rig
    geom = load_rig()[2]
    h = 0.15
    a = h * 2 * math.pi
    t = np.arange(0.0, 10.0 + 1e-9, 1 / 30)
    xz = np.array([0.0, 0.0]) + np.outer(12.0 * t, fwd(a))
    W = np.column_stack([t, xz[:, 0], xz[:, 1], np.full_like(t, h), np.full_like(t, 12.0), np.zeros_like(t),
                         np.zeros_like(t), np.zeros_like(t), np.zeros_like(t)])
    for logged in (False, True):
        r = replay.simulate_window(geom, _LonDelayed(), _Steer(), None, W, pre=W[:0], logged_speed=logged)
        assert r["t_end"] == pytest.approx(10.0, abs=1e-6)
        assert r["max"]["pos"] < 0.05 and abs(r["end"]["hdg"]) < 1e-9 and abs(r["end"]["v"]) < 1e-9
    assert replay.settle_time(_LonDelayed(), _Steer()) == pytest.approx(0.2 + math.log(1000.0) * 0.3)


def test_deterministic_replay():
    def drive():
        w = world()
        br = w.bridge
        br.enabled = br.axes_enabled = True
        br.press("lblinker")
        out = []
        for i in range(200):
            br.set_axes(steering=math.sin(i / 20.0), throttle=0.5 if i < 120 else 0.0, brake=0.0 if i < 120 else 0.3)
            w.clock.sleep(1 / 30)
            t = br.read()
            out.append((t.placement.x, t.placement.z, t.placement.heading, t.speed, t.lblinker))
        return out
    assert drive() == drive()


def test_paused_simulation_time_stops_while_paused():
    """SDK frame times (scssdk_telemetry_event.h): each frame carries the times its step simulated to. The
    initial snapshot precedes the first frame by one frame step; paused_simulation_time advances with
    simulation_time while LIVE, stops while paused from the first paused frame on (PAUSED comes before
    that frame's FRAME_START, and a paused frame takes no physics step) while simulation_time and
    render_time keep running, and resumes with the first running frame."""
    w = world()
    br, fr_us = w.bridge, w.clock.frame * 1e6
    t0 = br.read()                                      # the initial snapshot
    w.clock.sleep(w.clock.frame)
    t1 = br.read()                                      # the first frame
    assert t1.frame == t0.frame + 1
    for f in ("paused_simulation_time_us", "simulation_time_us", "render_time_us"):
        assert getattr(t1, f) - getattr(t0, f) == pytest.approx(fr_us, abs=1), f
    w.clock.sleep(1.0)
    t1 = br.read()
    d_sim = t1.simulation_time_us - t0.simulation_time_us
    assert d_sim > 0 and t1.paused_simulation_time_us - t0.paused_simulation_time_us == d_sim
    w.paused = True
    w.clock.sleep(w.clock.frame)                        # the first paused frame
    tp = br.read()
    assert tp.paused == 1 and tp.frame == t1.frame + 1
    assert tp.paused_simulation_time_us == t1.paused_simulation_time_us
    assert tp.simulation_time_us - t1.simulation_time_us == pytest.approx(fr_us, abs=1)
    w.clock.sleep(0.5)
    t2 = br.read()
    assert t2.paused == 1 and t2.frame > tp.frame
    assert t2.paused_simulation_time_us == tp.paused_simulation_time_us
    assert t2.simulation_time_us - tp.simulation_time_us == pytest.approx(0.5e6, abs=1)
    w.paused = False
    w.clock.sleep(w.clock.frame)                        # the first running frame: one step
    tr = br.read()
    assert tr.paused_simulation_time_us - t2.paused_simulation_time_us == pytest.approx(fr_us, abs=1)
    w.clock.sleep(0.25)
    t3 = br.read()
    assert t3.paused_simulation_time_us - t2.paused_simulation_time_us == pytest.approx(
        t3.simulation_time_us - t2.simulation_time_us, abs=1)


def test_control_seq_published_and_applied():
    """Mirrors shm.Bridge.pump and the plugin's read_control: every pump publishes seq + 2 (uint32); at
    the start of every frame with live control the plugin copies the seq it read into last_seq_applied
    and counts frames_applied; not while disabled or with a heartbeat older than LIVE_MS."""
    from ets2bot.sim.bridge import LIVE_MS
    w = world()
    br = w.bridge
    assert br.published_seq() == 0 and br.applied_seq() == 0
    br.pump()                                           # not enabled: published, never applied
    w.clock.sleep(0.1)
    assert br.published_seq() == 2 and br.applied_seq() == 0 and br.frames_applied == 0
    br.enabled = True
    br.press("lblinker", w.clock.frame)                 # press -> pump: the press's seq
    s = br.published_seq()
    assert s == 4 and br.applied_seq() == 0
    w.clock.sleep(w.clock.frame)                        # the first frame after the pump applies it
    assert br.applied_seq() == s and br.frames_applied == 1
    br.pump()
    br.pump()                                           # two pumps between frames: the frame reads the last
    w.clock.sleep(w.clock.frame)
    assert br.applied_seq() == s + 4 == br.published_seq()
    n = br.frames_applied
    w.clock.sleep(2 * LIVE_MS / 1000.0)                 # heartbeat stale: frames stop applying
    assert br.frames_applied - n == pytest.approx(LIVE_MS / 1000.0 / w.clock.frame, abs=1)
    br.seq = 0xFFFFFFFE                                 # uint32 wrap
    br.pump()
    assert br.published_seq() == 0


def test_body_confirm_window_on_sim():
    """Body (P6) on SimBridge: the press's seq is published, applied at the next frame, the confirmation
    sample is in paused simulation time, counts as applied and is no shorter than the key's E10 delay plus
    the frame between Body's read and the applied frame; a press made just before a pause is applied
    during it but never acted on, and its window counts only LIVE time before the fault latches."""
    from ets2bot.body import Body, light_state
    from ets2bot.contracts import BodyCommand
    window = 0.5                                        # test input: an E10 window (s of simulation time)

    def cmd(tel, blinker):
        return BodyCommand(blinker=blinker, lights=light_state(tel), engine=bool(tel.engine_enabled),
                           parking_brake=bool(tel.parking_brake), hazard=bool(tel.hazard))

    def tick(w, b, blinker):
        t0 = w.clock.now()
        b.update(t0, cmd(w.bridge.read(), blinker))
        w.bridge.pump()
        w.clock.sleep_until(t0 + dt)
    w = world()
    dt = 3 * w.clock.frame                              # test input: the caller's tick, 3 sim frames
    w.bridge.enabled = True
    b = Body(w.bridge, w.clock, {("lblinker", "on"): window, ("rblinker", "on"): window},
             t_frame_max=w.clock.frame)
    for _ in range(4):
        tick(w, b, "left")
    assert w.bridge.read().lblinker == 1 and b.pending() == () and b.faults() == ()
    assert len(b.samples) == 1                          # pressed on the initial snapshot: one frame step before
    s = b.samples[-1]                                   # the first frame, so the sample is never 0 s
    D = _stat(_e10(), "lblinker.on", "median")         # the default mode
    assert s.applied and D + w.clock.frame - 2e-6 <= s.latency < D + w.clock.frame + dt, s
    # a press just before a pause
    t0 = w.clock.now()
    b.update(t0, cmd(w.bridge.read(), "right"))
    w.bridge.pump()
    assert b.pending() == ("rblinker",)
    w.paused = True
    w.clock.sleep_until(t0 + dt)                        # the tick's period: the paused frames apply the press
    for _ in range(int(2 * window / dt)):               # paused for twice the window: no fault
        tick(w, b, "right")
    assert b.faults() == () and b._pending["rblinker"].sim_applied is not None
    assert b._pending["rblinker"].live_held == 0.0
    w.paused = False
    n = 0
    while not b.faults() and n < int(4 * window / dt):
        tick(w, b, "right")
        n += 1
    f = b.faults()
    assert len(f) == 1 and f[0].name == "rblinker" and window < f[0].live_held <= window + dt + w.clock.frame, f
    assert w.bridge.read().rblinker == 0                # the press was never acted on (paused)


def test_frame_counter_is_the_telemetry_frame():
    w = world()
    br = w.bridge
    f0 = br.frame_counter()
    assert f0 == br.read().frame
    w.clock.sleep(5 * w.clock.frame)
    assert br.frame_counter() == f0 + 5 == br.read().frame
    w.paused = True                                     # frames are published while paused too
    w.clock.sleep(3 * w.clock.frame)
    assert br.frame_counter() == f0 + 8


def test_engine_start_delay_from_e10(tmp_path):
    """The start delay is the Hodges-Lehmann shift of the measured toggle.engine.on samples over the other
    toggles' samples (same pre-flight): within the range their differences span; no record -> None."""
    import json
    from ets2bot.sim.world import UI_TIMING, engine_start_delay
    d, src = engine_start_delay()
    rec = json.load(open(UI_TIMING, encoding="utf-8"))["records"]
    eng = rec["toggle.engine.on"]["value"]["samples_s"]
    inst = [x for k, v in rec.items() if k.startswith("toggle.") and k != "toggle.engine.on"
            for x in v["value"]["samples_s"]]
    assert min(eng) - max(inst) <= d <= max(eng) - min(inst) and "Hodges-Lehmann" in src
    assert engine_start_delay(str(tmp_path / "none.json"))[0] is None


def _press_and_wait(w, name, flag) -> float:
    """Press `name` for one frame; the paused simulation time from the frame that applied it to the first
    frame whose `flag(telemetry)` changed (s). Then a pump releases it and a frame sees the release."""
    br, fr = w.bridge, w.clock.frame
    v0 = flag(br.read())
    br.press(name, fr)
    s = br.published_seq()
    w.clock.sleep(fr)                                   # the frame that applies the press
    assert br.applied_seq() >= s
    p_a = br.read().paused_simulation_time_us
    guard = 2 * max(v["value"]["max_s"] for v in _e10().values() if "max_s" in v["value"])
    while flag(br.read()) == v0:
        assert (br.read().paused_simulation_time_us - p_a) / 1e6 < guard, name   # test guard: twice every record
        w.clock.sleep(fr)
    d = (br.read().paused_simulation_time_us - p_a) / 1e6
    br.pump()
    w.clock.sleep(2 * fr)
    return d


_FLAGS = {"lblinker": lambda t: t.lblinker, "rblinker": lambda t: t.rblinker, "flasher4way": lambda t: t.hazard,
          "parkingbrake": lambda t: t.parking_brake, "light": _light,
          "engineelect": lambda t: (t.engine_enabled, t.electric_enabled), "engine": lambda t: t.engine_enabled}


def _key(name: str, t) -> str | None:
    """Body's E10 key (§3.7 targets) of a press of `name` from telemetry `t`."""
    if name == "light":
        return "light." + {"off": "parking", "parking": "low", "low": "off"}[_light(t)]
    if name == "engineelect":       # electrics off with the engine off: no E10 key (None)
        return "engineelect.off" if t.engine_enabled else (None if t.electric_enabled else "engineelect.electric")
    if name == "engine":
        return "engine.on"
    return f"{name}.{'off' if _FLAGS[name](t) else 'on'}"


@pytest.mark.parametrize("mode", ["median", "max"])
def test_toggle_delay_per_key_from_e10(mode):
    """Each toggle press acts at the first frame at least D after the frame that applied it, D the E10
    statistic of its (input, target) key: the median of its samples, or max_s (the worst case); a press
    without a key of its own (engineelect switching the electrics off with the engine off) or without a
    record: the pooled non-engine records. engine.on: the record is press to running, so the press's own
    delay is the record less ENGINE_START and the start comes on top of it."""
    rec = _e10()
    w = world(toggle_delay=mode)
    w.bridge.enabled = True
    fr = w.clock.frame
    seen = set()
    for name in ("lblinker", "lblinker", "rblinker", "rblinker", "parkingbrake", "parkingbrake", "light", "light",
                 "light", "flasher4way", "flasher4way", "engineelect", "engineelect", "engineelect", "engineelect",
                 "engine"):
        k = _key(name, w.bridge.read())
        d = _press_and_wait(w, name, _FLAGS[name])
        D = _stat(rec, k, mode)
        assert D - 2e-6 <= d < D + fr, (k, d, D)
        assert w.toggle_log[-1]["record"] == (k if f"toggle.{k}" in rec else "pooled")
        seen.add(k)
    assert seen >= {k[len("toggle."):] for k in rec if k.startswith("toggle.")} | {None}   # every E10 key, pooled
    assert w.toggle_log[-1]["delay_s"] == pytest.approx(_stat(rec, "engine.on", mode) - w.engine_start)


def test_toggle_delay_counts_live_time_only():
    """A press's delay runs in paused simulation time: a pause after the applied frame holds the state back,
    and it shows D of live time after the applied frame."""
    w = world()
    br, fr = w.bridge, w.clock.frame
    br.enabled = True
    D = _stat(_e10(), _key("lblinker", br.read()), "median")
    v0 = br.read().lblinker
    br.press("lblinker", fr)
    w.clock.sleep(fr)                                   # the applied frame
    p_a = br.read().paused_simulation_time_us
    w.paused = True
    w.clock.sleep(1.0)
    assert br.read().lblinker == v0
    w.paused = False
    while br.read().lblinker == v0:
        w.clock.sleep(fr)
    assert D - 2e-6 <= (br.read().paused_simulation_time_us - p_a) / 1e6 < D + fr


def test_toggle_delay_sample_mode_is_seeded():
    """`sample`: each press draws its delay from its key's recorded samples, the same draws for the same
    seed (one seed per run), and the press acts at the first frame at least that delay after it was
    applied."""
    rec = _e10()
    n = 20                                              # test input: presses per run

    def run(seed):
        w = world(toggle_delay="sample", toggle_seed=seed)
        w.bridge.enabled = True
        out = []
        for _ in range(n):
            d = _press_and_wait(w, "lblinker", _FLAGS["lblinker"])
            e = w.toggle_log[-1]
            assert e["delay_s"] in _record(rec, e["record"])[0]
            assert e["delay_s"] - 2e-6 <= d < e["delay_s"] + w.clock.frame
            out.append(e["delay_s"])
        return out
    a = run(1)
    assert a == run(1) and a != run(2) and len(set(a)) > 1


def test_toggle_delays_without_records(tmp_path):
    from ets2bot.sim.world import ToggleDelays
    t = ToggleDelays("max", path=str(tmp_path / "none.json"))
    assert t.delay("lblinker", "on") == (0.0, "none") and t.engine_start is None
    with pytest.raises(ValueError):
        ToggleDelays("p95")


def test_engineelect_cuts_electrics_and_engine_start_delay():
    """engineelect stops the engine and the electrics together; engine does nothing without electrics;
    engineelect switches them on, then engine starts the engine: the press's delay, then the E10 start
    delay on top (the engine.on record, press to running), counted in paused simulation time only."""
    w = world()
    br = w.bridge
    br.enabled = True
    fr = w.clock.frame

    def press(name):                                    # press, a pump that releases it, wait out its delay
        br.press(name, fr)
        w.clock.sleep(2 * fr)
        br.pump()
        w.clock.sleep(w.toggle_log[-1]["delay_s"] + 2 * fr)
        t = br.read()
        return bool(t.engine_enabled), bool(t.electric_enabled)
    assert press("engineelect") == (False, False)
    assert press("engine") == (False, False)
    assert press("engineelect") == (False, True)
    T = _stat(_e10(), "engine.on", "median")
    br.press("engine", fr)
    w.clock.sleep(fr)                                   # the frame that applies the press
    p0 = br.read().paused_simulation_time_us
    w.clock.sleep(0.5)
    w.paused = True                                     # no progress while paused
    w.clock.sleep(2.0)
    assert not br.read().engine_enabled
    w.paused = False
    while not br.read().engine_enabled:
        w.clock.sleep(fr)
    t = br.read()
    assert T - 2e-6 <= (t.paused_simulation_time_us - p0) / 1e6 < T + fr
    assert press("engineelect") == (False, False)       # a running engine: both off again
    press("engineelect")
    br.press("engine", fr)
    w.clock.sleep(0.5)
    assert press("engineelect") == (False, False)       # stopped during the start: no start later
    w.clock.sleep(2.0)
    assert not br.read().engine_enabled


def _body_run(w, b, dt, cmd, ticks, track=None):
    """`ticks` Body updates with command `cmd(telemetry)`, the runner's pump after each, period dt; `track`:
    {(name, target): largest live_held while pending}."""
    for _ in range(ticks):
        t0 = w.clock.now()
        b.update(t0, cmd(w.bridge.read()))
        if track is not None:
            for p in b._pending.values():
                track[(p.name, p.target)] = max(track.get((p.name, p.target), 0.0), p.live_held)
        w.bridge.pump()
        w.clock.sleep_until(t0 + dt)


def _cmd(**kw):
    from ets2bot.body import light_state
    from ets2bot.contracts import BodyCommand

    def f(tel):
        seen = "left" if tel.lblinker else ("right" if tel.rblinker else "off")
        base = dict(blinker=seen, lights=light_state(tel), engine=bool(tel.engine_enabled),
                    parking_brake=bool(tel.parking_brake), hazard=bool(tel.hazard))
        return BodyCommand(**{**base, **kw})
    return f


def test_body_engine_restart_on_sim():
    """Body (P6) restarts the engine on SimBridge as in the game: engineelect (electric), then engine; every
    confirmation sample applied, the engine.on sample the recorded press-to-running time plus the frame
    between Body's read and the applied frame, no fault with the E10 windows."""
    from ets2bot.body import Body
    rec = _e10()
    lat = {("engine", "on"): rec["toggle.engine.on"]["value"]["max_s"],
           ("engineelect", "off"): rec["toggle.engineelect.off"]["value"]["max_s"]}
    w = world()
    dt = 3 * w.clock.frame                              # test input: the caller's tick
    w.bridge.enabled = True
    b = Body(w.bridge, w.clock, lat, t_frame_max=w.clock.frame)
    _body_run(w, b, dt, _cmd(blinker="off", hazard=False, engine=False), 10)
    t = w.bridge.read()
    assert not t.engine_enabled and not t.electric_enabled
    _body_run(w, b, dt, _cmd(blinker="off", hazard=False, engine=True), int(3 * w.engine_start / dt))
    t = w.bridge.read()
    assert t.engine_enabled and t.electric_enabled and b.faults() == () and b.pending() == ()
    keys = [(s.name, s.target) for s in b.samples]
    assert keys == [("engineelect", "off"), ("engineelect", "electric"), ("engine", "on")], keys
    assert all(s.applied for s in b.samples)
    T, fr = _stat(rec, "engine.on", "median"), w.clock.frame
    s = b.samples[-1]
    assert T + fr - 2e-6 <= s.latency < T + fr + dt, s


def _round_trip(name: str, tel) -> list[dict]:
    """BodyCommand overrides (Body's command interface, §3.7) that take input `name` from telemetry `tel`
    through every one of its targets and back: blinkers off -> on -> off, hazard and parking brake to the
    other state and back, lights once round the game's cycle, the engine (engineelect and engine) to the
    other state and back."""
    from ets2bot.body import light_state
    if name in ("lblinker", "rblinker"):
        side = "left" if name == "lblinker" else "right"
        return [dict(blinker="off"), dict(blinker=side), dict(blinker="off")]
    if name == "flasher4way":
        return [dict(hazard=not tel.hazard), dict(hazard=bool(tel.hazard))]
    if name == "parkingbrake":
        return [dict(parking_brake=not tel.parking_brake), dict(parking_brake=bool(tel.parking_brake))]
    if name == "light":
        cycle = ["off", "parking", "low"]                # §3.7 Lights: one press advances off -> parking -> low
        i0 = cycle.index(light_state(tel))
        return [dict(lights=cycle[(i0 + i) % 3]) for i in (1, 2, 3)]
    if name in ("engineelect", "engine"):
        return [dict(engine=not tel.engine_enabled), dict(engine=bool(tel.engine_enabled))]
    raise AssertionError(f"input {name!r} has an E10 window but no BodyCommand field drives it")


def test_body_windows_hold_at_the_worst_case_delay():
    """toggle_delay="max": every press takes its key's max_s, Body's E10 window. Every key Body holds a window
    for (the records with n >= N_WINDOW, as Body itself filters them) is commanded through. Body confirms
    each toggle without a fault: a pending toggle's live_held climbs to within one tick plus the applied
    read's lag (2 dt - frame) of the window and stays below it; each confirmation sample is at least the
    window."""
    from ets2bot.body import Body
    rec = _e10()
    w = world(toggle_delay="max")
    fr = w.clock.frame
    dt = 3 * fr                                         # test input: the caller's tick
    w.bridge.enabled = True
    b = Body(w.bridge, w.clock, {k: v["value"] for k, v in rec.items() if k.startswith("toggle.")}, t_frame_max=fr)
    win = dict(b.latency)                               # (name, target) -> window (s), Body's own filter
    assert win
    ticks = int(3 * max(win.values()) / dt)             # test guard: three times the longest window per step
    track: dict = {}
    done = set()
    for name in sorted({n for n, _ in win}):
        group = "engine" if name in ("engineelect", "engine") else name
        if group in done:
            continue
        done.add(group)
        for kw in _round_trip(name, w.bridge.read()):
            _body_run(w, b, dt, _cmd(**kw), ticks, track)
            assert b.pending() == () and b.faults() == (), (name, kw, b.faults())
    keys = {(s.name, s.target) for s in b.samples}
    assert set(win) <= keys, set(win) - keys
    for s in b.samples:
        m = win.get((s.name, s.target))
        if m is None:
            continue                                    # a key without a window (bootstrap): no bound
        assert s.applied and s.latency >= m - 2e-6, s
        assert m - 2 * dt + fr - 2e-6 <= track[(s.name, s.target)] < m, (s, track[(s.name, s.target)])
