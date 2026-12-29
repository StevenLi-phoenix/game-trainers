"""P6 Body (docs/architecture.md §3.7 Body, §4.1 "input press", §5 E10, §7 P6 row; rd9 pulse ruling).

A toggle is a pulse `bridge.press(name, T_frame,max)`, released by the bridge at its first pump at least
T_frame,max after the press (never stretched by a long tick); the window per (input, target) counts game
simulation time (the SDK's paused_simulation_time, which stops while paused) from the first read before the
release whose bridge.applied_seq() reaches the press's published_seq() (rd13), is used only at n >= 59 samples,
and its end latches a BodyFault; every pulse's press length is logged and a double toggle is an OF29
counter-example;
no re-pulse inside Body (pending or latched) until clear(); the `light` cycle is stepped to each commanded
state and nothing is commanded without electrics (§3.7 Lights); the game's ADAS inputs are refused.

FakeBridge reproduces shm.Bridge's press/pump rule (a press is published at once and dropped by the first
pump at or after its release time) and the plugin's (bridge.cpp read_control: at a frame start, when live,
the published buttons are applied and `applied_seq()` = the control seq; the game toggles on a rising
edge), with a manual clock and a simulation-time counter. `run()` plays the runner: one Body update per tick,
the runner's pump after it, then the frames of the tick. The sim tests run Body on SimBridge.
Time steps, frame periods and windows here are test inputs."""
from __future__ import annotations

import ast
import math
import os
import types

import pytest

from ets2bot.body import N_WINDOW, Body, ForbiddenInput, forbidden, light_state, toggle_key
from ets2bot.contracts import BodyCommand, BodyFault, Body as BodyProto

DT = 0.031                    # test input: the decision step the executor calls Body at (§4.1 dt)
T_F = 0.0232                  # test input: T_frame,max (frame.json seed, 23.2 ms)
FRAME_US = 16_667             # test input: one game frame of simulation time (us), 2 frames per tick


class ManualClock:
    def __init__(self):
        self.t = 0.0
        self.reads = 0

    def now(self):
        self.reads += 1
        return self.t

    def sleep_until(self, t):
        raise AssertionError("Body must never sleep on the clock")


class FakeBridge:
    """Telemetry flags + shm.Bridge press/pump + the plugin's frame rule; records every input call."""

    def __init__(self, clk, broken=(), report_seq=True):
        self.clk = clk
        self.enabled = True
        self.axes_enabled = True
        self.rel = {}                        # name -> release time (shm.Bridge._held)
        self.pub = frozenset()               # published buttons
        self.prev = frozenset()              # buttons the game saw at the last frame
        self.calls = []
        self.pumps = []                      # (clock time, published buttons)
        self.seq = 0
        self.applied = 0
        self.frame = 0
        self.sim_us = 0
        self.paused = 0
        self.plugin_live = True              # read_control applies the control block
        self.report_seq = report_seq
        self.broken = set(broken)            # inputs the "game" ignores (binding missing)
        self.edges = []                      # (frame, name): rising edges the game saw
        self.st = dict(lblinker=0, rblinker=0, hazard=0, parking_brake=0, engine_enabled=1, electric_enabled=1,
                       light_parking=0, light_low=0)

    # BridgeLike
    def read(self):
        return types.SimpleNamespace(frame=self.frame, paused=self.paused, paused_simulation_time_us=self.sim_us,
                                     **self.st)

    def alive(self, t=None):
        return True

    # §3.1 BridgeLike accessors (rd13): the only ones Body uses
    def published_seq(self):
        return self.seq if self.report_seq else None

    def applied_seq(self):
        return self.applied if self.report_seq else None

    def frame_counter(self):
        return self.frame

    def press(self, name, duration=0.12):
        self.calls.append(("press", name, duration))
        self.rel[name] = self.clk.t + duration
        self.pump()

    def hold(self, name, on=True):
        raise AssertionError("Body never holds a toggle (rd9: pulses only)")

    def set_axes(self, **kw):
        raise AssertionError("Body never writes axes")

    def pump(self):
        now = self.clk.t
        for n in [n for n, t in self.rel.items() if t <= now]:
            del self.rel[n]
        self.seq += 2
        self.pub = frozenset(self.rel)
        self.pumps.append((now, self.pub))

    # the game's frame
    def step_frame(self):
        self.frame += 1
        if not self.paused:
            self.sim_us += FRAME_US
        if not self.plugin_live:
            return
        self.applied = self.seq
        buttons = self.pub
        if self.paused:                      # inputs applied, the paused game toggles nothing
            self.prev = buttons
            return
        for n in sorted(buttons - self.prev):
            self.edges.append((self.frame, n))
            if n in self.broken:
                continue
            s = self.st
            if n == "lblinker":
                s["lblinker"], s["rblinker"] = (0, s["rblinker"]) if s["lblinker"] else (1, 0)
            elif n == "rblinker":
                s["rblinker"], s["lblinker"] = (0, s["lblinker"]) if s["rblinker"] else (1, 0)
            elif n == "flasher4way":
                s["hazard"] ^= 1
            elif n == "parkingbrake":
                s["parking_brake"] ^= 1
            elif n == "engineelect":
                if s["engine_enabled"]:
                    s["engine_enabled"] = 0
                else:
                    s["electric_enabled"] ^= 1
            elif n == "engine":
                if s["electric_enabled"]:
                    s["engine_enabled"] = 1
            elif n == "light":
                if not s["light_parking"]:
                    s["light_parking"] = 1
                elif not s["light_low"]:
                    s["light_low"] = 1
                else:
                    s["light_parking"] = s["light_low"] = 0
        self.prev = buttons


def cmd(blinker="off", lights="off", engine=True, parking_brake=False, hazard=False):
    return BodyCommand(blinker=blinker, lights=lights, engine=engine, parking_brake=parking_brake, hazard=hazard)


def tick(body, br, clk, c, frames=2, **kw):
    """One runner tick: Body's update, the runner's pump, the tick's frames, the clock to the next tick."""
    body.update(clk.t, c, **kw)
    br.pump()
    for _ in range(frames):
        br.step_frame()
    clk.t += DT


def run(body, br, clk, c, n, frames=2):
    for _ in range(n):
        tick(body, br, clk, c, frames)


def make(broken=(), latency=None, **kw):
    clk = ManualClock()
    br = FakeBridge(clk, broken=broken, **{k: v for k, v in kw.items() if k == "report_seq"})
    log = types.SimpleNamespace(recs=[])
    log.emit = lambda kind, state, **d: log.recs.append((kind, d))
    b = Body(br, clk, latency or {}, log=log, t_frame_max=T_F)
    return br, clk, b, log


def presses(br, name=None):
    return [c for c in br.calls if c[0] == "press" and (name is None or c[1] == name)]


def test_protocol_and_signature():
    br, clk, b, _ = make()
    assert isinstance(b, BodyProto)
    assert b.faults() == ()
    assert N_WINDOW == 59                              # §3.7 Loaders: ln 0.05 / ln 0.95 = 58.4 -> 59


def test_update_never_blocks_or_advances_clock():
    br, clk, b, _ = make()
    t_before = clk.t
    b.update(clk.t, cmd(blinker="left", parking_brake=True, lights="low", engine=False, hazard=True))
    assert clk.t == t_before                       # the clock never moves inside update
    assert br.calls and all(c[0] == "press" and c[2] == T_F for c in br.calls)   # T_frame,max pulses only
    assert {c[1] for c in br.calls} <= {"lblinker", "parkingbrake", "light", "engineelect", "flasher4way"}


def test_pulse_confirmed_by_telemetry_with_a_simulation_time_sample():
    br, clk, b, log = make()
    tick(b, br, clk, cmd(blinker="left"))
    assert br.calls == [("press", "lblinker", T_F)]
    assert br.pumps[-1][1] == frozenset({"lblinker"})   # the runner's pump right after: still down (< T_F)
    tick(b, br, clk, cmd(blinker="left"))              # telemetry shows the lever: confirmed, sample logged
    assert br.pumps[-1][1] == frozenset()              # the first pump >= T_F after the press released it
    assert b.pending() == () and [s.name for s in b.samples] == ["lblinker"]
    rec = [d for k, d in log.recs if k == "timing"]
    assert len(rec) == 1 and rec[0]["key"] == toggle_key("lblinker", "on") == "toggle.lblinker.on"
    # simulation time from the last read before the press was applied (the press read, sim 0) to the
    # confirming read (2 frames later): an upper bound of the latency
    assert rec[0]["dt"] == pytest.approx(2 * FRAME_US / 1e6) and rec[0]["fold"] is True
    assert rec[0]["applied"] is True and rec[0]["bootstrap"] is True
    run(b, br, clk, cmd(blinker="left"), 10)
    assert presses(br) == [("press", "lblinker", T_F)]  # confirmed: nothing more is pressed


def test_switch_sides_uses_one_press():
    br, clk, b, _ = make()
    run(b, br, clk, cmd(blinker="left"), 4)
    run(b, br, clk, cmd(blinker="right"), 4)
    assert br.st["rblinker"] == 1 and br.st["lblinker"] == 0
    assert [c[1] for c in presses(br)] == ["lblinker", "rblinker"]   # the right press also cleared the left
    run(b, br, clk, cmd(blinker="off"), 4)
    assert br.st["rblinker"] == 0 and br.st["lblinker"] == 0


def test_latch_after_the_window_of_simulation_time_and_no_re_pulse():
    lat = 0.1                                      # test input: an E10 window (s of simulation time)
    br, clk, b, _ = make(broken={"lblinker"}, latency={("lblinker", "on"): lat})
    ticks = 0
    while not b.faults():
        tick(b, br, clk, cmd(blinker="left"))
        ticks += 1
        assert ticks < 100
    f = b.faults()[0]
    assert isinstance(f, BodyFault) and f.name == "lblinker" and f.wanted == "left" and f.seen == "off"
    assert lat < f.live_held <= lat + 2 * FRAME_US / 1e6 + 1e-12      # latched at the first read beyond
    assert f.preconditions_ok is True
    assert presses(br) == [("press", "lblinker", T_F)]                # one pulse in the whole window
    run(b, br, clk, cmd(blinker="left"), 50)
    assert presses(br) == [("press", "lblinker", T_F)]                # latched: never pulsed again
    b.clear("lblinker")
    tick(b, br, clk, cmd(blinker="left"))
    assert len(presses(br, "lblinker")) == 2                          # pulsed afresh after clear()


def test_window_counts_from_the_applied_press():
    """rd13: the press counts as applied at the first read before the release with applied_seq() >=
    published_seq() after the press; reads earlier than t_press + T_frame,max are before the release as
    well. Here the plugin applies the press only after a first read (taken 5 ms after the press): the window
    starts at the second read (still before t_press + T_frame,max) and the sample at the last read before."""
    lat = 0.1
    br, clk, b, log = make(broken={"parkingbrake"}, latency={("parkingbrake", "on"): lat})
    b.update(clk.t, cmd(parking_brake=True))
    s_press = br.seq
    t_p = clk.t
    clk.t += 0.005                                 # test input: a read 5 ms after the press, no frame yet
    b.observe(clk.t)
    p = b._pending["parkingbrake"]
    assert p.sim_applied is None and not p.unapplied
    br.step_frame()                                # the plugin applies the published block
    assert br.applied >= s_press
    clk.t = t_p + T_F / 2                          # still before t_press + T_frame,max
    sim_at = br.sim_us / 1e6
    b.observe(clk.t)
    assert p.sim_applied == pytest.approx(sim_at)
    clk.t = t_p + DT
    while not b.faults():
        tick(b, br, clk, cmd(parking_brake=True))
    f = b.faults()[0]
    assert lat < f.live_held <= lat + 2 * FRAME_US / 1e6 + 1e-12 and f.preconditions_ok is True


def test_press_not_seen_applied_before_its_release_does_not_count():
    """The plugin does not apply the block while the press is published (read_control not live): the first
    read after the press shows applied_seq() < s_press, the press is released, and when the plugin applies
    later blocks the press is still not counted: no window however long, preconditions_ok false, and a
    later confirmation's sample is not folded."""
    lat = 0.1
    br, clk, b, log = make(broken={"parkingbrake"}, latency={("parkingbrake", "on"): lat})
    br.plugin_live = False
    tick(b, br, clk, cmd(parking_brake=True))
    tick(b, br, clk, cmd(parking_brake=True))      # the first read after the press: not applied; released
    br.plugin_live = True
    run(b, br, clk, cmd(parking_brake=True), 40)   # 40 ticks, far beyond the window in simulation time
    p = b._pending["parkingbrake"]
    assert p.unapplied and p.sim_applied is None and b.faults() == ()
    assert presses(br) == [("press", "parkingbrake", T_F)]                # no re-pulse inside Body
    br.broken.clear()
    b.clear("parkingbrake")
    run(b, br, clk, cmd(parking_brake=True), 4)
    recs = [d for k, d in log.recs if k == "timing"]
    assert recs and recs[-1]["applied"] is True and recs[-1]["fold"] is True   # the fresh pulse counts


def test_paused_time_does_not_count():
    lat = 0.1
    br, clk, b, _ = make(broken={"parkingbrake"}, latency={("parkingbrake", "on"): lat})
    tick(b, br, clk, cmd(parking_brake=True))
    br.paused = 1
    run(b, br, clk, cmd(parking_brake=True), 200)  # 6.2 s paused: simulation time stopped
    assert b.faults() == ()
    br.paused = 0
    while not b.faults():
        tick(b, br, clk, cmd(parking_brake=True))
    f = b.faults()[0]
    assert f.live_held <= lat + 2 * FRAME_US / 1e6 + 1e-12 and f.preconditions_ok is False   # a paused tick
    assert clk.t - f.t_hold > 200 * DT
    assert presses(br) == [("press", "parkingbrake", T_F)]


def test_no_window_below_59_samples_and_none_without_a_target():
    """§3.7 Loaders: a (name, target) key is a window only at n >= 59; a key without a target is none (and
    logged as an open fact)."""
    br, clk, b, log = make(broken={"rblinker"}, latency={("rblinker", "on"): {"max_s": 0.05, "n": N_WINDOW - 1},
                                                         "lblinker": 0.05})
    assert b.latency == {}
    assert any(k == "open_fact" and d.get("what") == "toggle_latency_keys" for k, d in log.recs)
    run(b, br, clk, cmd(blinker="right"), 200)
    assert b.faults() == () and b.pending() == ("rblinker",)
    br2, clk2, b2, _ = make(broken={"rblinker"}, latency={"toggle.rblinker.on": {"max_s": 0.05, "n": N_WINDOW}})
    assert b2.latency == {("rblinker", "on"): 0.05}
    run(b2, br2, clk2, cmd(blinker="right"), 20)
    assert [f.name for f in b2.faults()] == ["rblinker"]


def test_no_timeout_without_e10_sample():
    """Bootstrap: one pulse, then the toggle waits for its confirmation with no timeout and no re-pulse; the
    mission's clear() drops the waiting toggle and the next update pulses afresh."""
    br, clk, b, _ = make(broken={"rblinker"})
    run(b, br, clk, cmd(blinker="right"), 500)
    assert b.faults() == () and b.pending() == ("rblinker",) and b.held() == ()
    assert presses(br) == [("press", "rblinker", T_F)]          # one pulse in 500 ticks
    br.broken.clear()                               # the binding works now
    b.clear("rblinker")                             # the mission's lever (S_BODY_FAULT path)
    run(b, br, clk, cmd(blinker="right"), 3)
    assert br.st["rblinker"] == 1 and b.samples and b.samples[-1].name == "rblinker"
    assert b.pending() == () and len(presses(br, "rblinker")) == 2


def test_engine_and_lights_sequences():
    br, clk, b, _ = make()
    run(b, br, clk, cmd(engine=False), 4)
    assert br.st["engine_enabled"] == 0 and br.st["electric_enabled"] == 1
    run(b, br, clk, cmd(engine=True), 4)
    assert br.st["engine_enabled"] == 1
    run(b, br, clk, cmd(lights="low"), 10)
    assert br.st["light_low"] == 1 and br.st["light_parking"] == 1
    run(b, br, clk, cmd(lights="off"), 10)
    assert br.st["light_low"] == 0 and br.st["light_parking"] == 0
    assert all(not forbidden(c[1]) for c in br.calls)


def test_adas_inputs_are_refused():
    for n in ("cruiectrl", "cruiectrlinc", "cruiectrldec", "cruiectrlres", "accmode", "laneassist"):
        assert forbidden(n)
    br, clk, b, _ = make()
    with pytest.raises(ForbiddenInput):
        b._pulse("cruiectrl", True, "on", False, 0.0, True)
    with pytest.raises(ForbiddenInput):
        b._pulse("laneassist", True, "on", False, 0.0, True)
    assert br.calls == []


class PressLog:
    """Wraps a bridge's press / pump: per press, the tick index of the press and of the pump that released
    it (the first pump whose published buttons no longer hold it), and a check that this pump is the first
    one at or after t_press + duration (the press never lasts longer)."""

    def __init__(self, br, pub=lambda br: br.pub, now=None):
        self.br, self.i, self.ev, self.pub = br, 0, [], pub
        self.now = now if now is not None else (lambda: br.clk.t)
        self.down = {}
        self._press, self._pump = br.press, br.pump

        def press(name, duration=0.12):
            assert name not in self.down, f"{name} pressed again while down"
            self.down[name] = (self.i, self.now(), float(duration))
            return self._press(name, duration)

        def pump():
            r = self._pump()
            self.check()
            return r
        br.press, br.pump = press, pump

    def check(self):
        up = set(self.pub(self.br))
        t = self.now()
        for n, (i, t_p, dur) in list(self.down.items()):
            if n not in up:
                assert t >= t_p + dur - 1e-9, (n, t, t_p, dur)          # not released before its length
                self.ev.append((n, i, self.i))
                del self.down[n]
            else:
                assert t < t_p + dur, (n, t, t_p, dur)                  # still down only before its length


@pytest.mark.parametrize("broken", [False, True], ids=["working", "broken"])
def test_toggle_pulse_spans_at_most_two_ticks(broken):
    """Every pulse is released by the first pump at least T_frame,max after the press: the runner's pump of the
    next tick, so a press spans at most 2 ticks, for every toggle, whether the binding works or never
    confirms (a broken binding with E10 windows: one pulse per window, then the latch)."""
    seq = [cmd(blinker="left"), cmd(blinker="right"), cmd(blinker="off"), cmd(parking_brake=True),
           cmd(parking_brake=False), cmd(engine=False), cmd(engine=True), cmd(lights="low"),
           cmd(lights="parking"), cmd(lights="off"), cmd(hazard=True), cmd(hazard=False)]
    names = {"lblinker", "rblinker", "flasher4way", "parkingbrake", "engineelect", "engine", "light"}
    tg = ("on", "off", "electric", "parking", "low")
    lat = {(n, t): 5 * DT for n in names for t in tg} if broken else {}   # test input: E10 windows
    br, clk, b, _ = make(broken=names if broken else (), latency=lat)
    log = PressLog(br)
    for c in seq:
        for _ in range(12):
            tick(b, br, clk, c)
            log.i += 1
    sp = log.ev
    assert sp and not log.down
    assert all(r - p <= 1 for _, p, r in sp), sp
    assert len(sp) == len(presses(br))
    if broken:
        assert len(b.faults()) >= 1
    else:
        assert b.faults() == () and b.pending() == ()


def test_press_never_outlasts_the_first_pump_after_t_frame_max_even_across_a_long_tick():
    """A long tick (no pump for 3 s) after a press: the button stays published until the next pump, which
    releases it (its time is long past t + T_frame,max) and never publishes it again; the game sees one
    rising edge."""
    br, clk, b, _ = make()
    b.update(clk.t, cmd(parking_brake=True))
    br.pump()
    br.step_frame()
    clk.t += 3.0                                    # test input: a long tick without pumps
    for _ in range(5):
        br.step_frame()
    br.pump()
    assert br.pumps[-1][1] == frozenset()
    run(b, br, clk, cmd(parking_brake=True), 5)
    assert [n for _, n in br.edges] == ["parkingbrake"] and br.st["parking_brake"] == 1
    assert presses(br) == [("press", "parkingbrake", T_F)]


def test_no_re_pulse_while_pending_and_after_the_latch_only_after_clear():
    lat = 8 * DT                                    # test input: an E10 window
    br, clk, b, _ = make(broken={"parkingbrake"}, latency={("parkingbrake", "on"): lat})
    t_press = []
    for _ in range(60):
        n = len(presses(br))
        tick(b, br, clk, cmd(parking_brake=True))
        if len(presses(br)) > n:
            t_press.append(clk.t - DT)
    assert len(t_press) == 1 and [f.name for f in b.faults()] == ["parkingbrake"]
    b.clear("parkingbrake")
    tick(b, br, clk, cmd(parking_brake=True))
    assert len(presses(br)) == 2


def test_press_false_starts_no_pulse():
    """update(..., press=False) (the executor's schedule): no new pulse starts; a pulse in progress is still
    confirmed."""
    br, clk, b, _ = make()
    tick(b, br, clk, cmd(blinker="left"), press=False)
    assert br.calls == []
    tick(b, br, clk, cmd(blinker="left"))
    assert presses(br) == [("press", "lblinker", T_F)]
    tick(b, br, clk, cmd(blinker="left", parking_brake=True), press=False)
    assert presses(br) == [("press", "lblinker", T_F)]
    assert b.pending() == () and b.samples[-1].name == "lblinker"


def test_no_pulse_on_a_tick_that_is_not_live():
    """A pulse needs the bridge enabled and the simulation running (an attempt on any other tick could not
    count, P6-B3); it starts at the first LIVE tick."""
    br, clk, b, _ = make()
    br.enabled = False
    run(b, br, clk, cmd(blinker="left"), 3)
    br.enabled, br.paused = True, 1
    run(b, br, clk, cmd(blinker="left"), 3)
    assert br.calls == []
    br.paused = 0
    run(b, br, clk, cmd(blinker="left"), 2)
    assert presses(br) == [("press", "lblinker", T_F)] and br.st["lblinker"] == 1


def test_observe_is_read_only():
    br, clk, b, _ = make()
    b.observe(clk.t)
    assert br.calls == [] and br.pumps == []


def test_held_is_the_set_still_down_after_a_pump():
    br, clk, b, _ = make()
    b.update(clk.t, cmd(blinker="left"))
    assert b.held(clk.t) == ("lblinker",) and b.held(clk.t + T_F) == ()


def test_without_the_seq_accessors_no_window_starts():
    """A bridge without published_seq() / applied_seq() (a test double): no window (as in bootstrap), the
    sample runs from the read before the press (an upper bound, folded as before rd13 when the
    preconditions held)."""
    br, clk, b, log = make(broken={"lblinker"}, latency={("lblinker", "on"): 0.05}, report_seq=False)
    run(b, br, clk, cmd(blinker="left"), 40)
    assert b.faults() == () and b.pending() == ("lblinker",)
    br.broken.clear()
    b.clear("lblinker")
    run(b, br, clk, cmd(blinker="left"), 3)
    rec = [d for k, d in log.recs if k == "timing"][-1]
    assert rec["applied"] is False and rec["dt"] == pytest.approx(2 * FRAME_US / 1e6) and rec["fold"] is True


def test_body_uses_only_the_bridgelike_accessors():
    """rd13: no control-block fallback (`_c`) and no telemetry last_seq_applied: a stray `_c` on the bridge
    or a last_seq_applied field in the telemetry is never read."""
    src = open(os.path.join(os.path.dirname(__file__), "..", "..", "ets2bot", "body.py"), encoding="utf-8").read()
    tree = ast.parse(src)
    attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    consts = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    assert "_c" not in attrs and "_c" not in consts and "last_seq_applied" not in consts
    assert {"published_seq", "applied_seq", "frame_counter"} <= consts


def test_every_pulse_logs_its_press_length():
    """rd13: one body.press record per pulse, with length_min_s = T_frame,max and length_max_s at least the
    actual press length (the time to the pump that dropped it)."""
    br, clk, b, log = make()
    log_p = PressLog(br)
    for c in (cmd(blinker="left"), cmd(blinker="off"), cmd(parking_brake=True), cmd(lights="low")):
        for _ in range(8):
            tick(b, br, clk, c)
            log_p.i += 1
    recs = [d for k, d in log.recs if k == "body.press"]
    assert len(recs) == len(presses(br)) == len(log_p.ev)
    rel = {}
    for t_pump, pub in br.pumps:                   # actual release times from the pumps
        for n, d in [(r["name"], r) for r in recs]:
            if (n, d["t_press"]) not in rel and t_pump > d["t_press"] and n not in pub:
                rel[(n, d["t_press"])] = t_pump
    for d in recs:
        actual = rel[(d["name"], d["t_press"])] - d["t_press"]
        assert d["length_min_s"] == T_F and d["length_min_s"] <= actual + 1e-12 <= d["length_max_s"] + 1e-12


class DoubleBridge(FakeBridge):
    """A game that toggles on the rising and on the falling edge (each pulse toggles twice)."""

    def step_frame(self):
        falling = self.prev - self.pub if self.plugin_live else frozenset()
        super().step_frame()
        if falling:
            saved_pub, saved_prev = self.pub, self.prev
            self.pub, self.prev = falling, frozenset()
            self.frame -= 1
            self.sim_us -= 0 if self.paused else FRAME_US
            FakeBridge.step_frame(self)
            self.pub, self.prev = saved_pub, saved_prev


class SkipBridge(FakeBridge):
    """A game whose light input advances the cycle by two states per press."""

    def step_frame(self):
        before = light_state(self.read())
        super().step_frame()
        if light_state(self.read()) != before:
            s = self.st
            if not s["light_parking"]:
                s["light_parking"] = 1
            elif not s["light_low"]:
                s["light_low"] = 1
            else:
                s["light_parking"] = s["light_low"] = 0


def test_double_toggle_is_logged_as_an_of29_counter_example():
    """rd13: a confirmed state that turns back before the press's release was seen (a game toggling on both
    edges), and a light pulse that moves the cycle by two states, are OF29 counter-examples."""
    clk = ManualClock()
    br = DoubleBridge(clk)
    log = types.SimpleNamespace(recs=[])
    log.emit = lambda kind, state, **d: log.recs.append((kind, d))
    b = Body(br, clk, {}, log=log, t_frame_max=T_F)
    run(b, br, clk, cmd(parking_brake=True), 6)
    of = [d for k, d in log.recs if k == "open_fact" and d.get("what") == "OF29_double_toggle"]
    assert of and of[0]["name"] == "parkingbrake" and b.of29
    clk2 = ManualClock()
    br2 = SkipBridge(clk2)
    log2 = types.SimpleNamespace(recs=[])
    log2.emit = lambda kind, state, **d: log2.recs.append((kind, d))
    b2 = Body(br2, clk2, {}, log=log2, t_frame_max=T_F)
    run(b2, br2, clk2, cmd(lights="parking"), 4)
    of2 = [d for k, d in log2.recs if k == "open_fact" and d.get("what") == "OF29_double_toggle"]
    assert of2 and of2[0]["name"] == "light"
    br3, clk3, b3, log3 = make()                      # the ordinary game: no counter-example
    for c in (cmd(blinker="left"), cmd(blinker="right"), cmd(parking_brake=True), cmd(lights="low")):
        run(b3, br3, clk3, c, 8)
    assert not [d for k, d in log3.recs if k == "open_fact" and d.get("what") == "OF29_double_toggle"]


def test_body_on_sim_bridge():
    """Body on the sim's SimBridge / world frame loop with the measured E10 windows: every toggle a
    T_frame,max press confirmed by telemetry, released within the next tick, nothing pressed that the game
    would treat as ADAS, the clock moved only by the test's own sleeps. The engine restart (electrics on,
    then `engine` with the sim's E10 start delay) is run until the engine shows running, bounded by the E10
    window of toggle.engine.on: Body latches a BodyFault when it runs out from the applied press."""
    from ets2bot.sim import scenarios as SC
    from ets2bot.sim.bridge import input_names
    scn = SC.build("S1", length=500.0)
    w = scn.world
    w.bridge.enabled = w.bridge.axes_enabled = True      # §2.2: the test fixture plays the runner
    from ets2bot import ident
    seed = ident.load_frame().T_frame_max              # test input: the frame.json seed (23.2 ms) < dt; the
    recs = []
    blog = types.SimpleNamespace(emit=lambda kind, state, **d: recs.append((kind, d)))
    win = ident.load_toggle_latency()                  # the measured E10 windows (keys with n >= 59)
    assert win["toggle.engine.on"]["n"] >= N_WINDOW
    b = Body(w.bridge, w.clock, win, log=blog, t_frame_max=seed)  # sim: no wall-clock frames for its tracker
    _, names_all = input_names()
    # the sim's initial telemetry and its first frame carry the same paused_simulation_time (both stamped at
    # the world's t0), so a press read on the initial snapshot would give a 0 s sample: start one tick in
    w.clock.sleep_until(w.clock.now() + DT)
    log = PressLog(w.bridge, pub=lambda br: {names_all[i] for i in br.pub_buttons}, now=w.clock.now)
    seq = [cmd(blinker="left"), cmd(blinker="right"), cmd(blinker="off"), cmd(parking_brake=True),
           cmd(parking_brake=False), cmd(engine=False), cmd(engine=True), cmd(lights="low"),
           cmd(lights="parking"), cmd(lights="off"), cmd(hazard=True), cmd(hazard=False)]
    def one_tick(c):
        t0 = w.clock.now()
        b.observe(t0)
        b.update(t0, c)
        assert w.clock.now() == t0
        w.bridge.pump()                                  # the runner's pump after the tick
        log.i += 1
        w.clock.sleep_until(t0 + DT)

    for c in seq:
        for _ in range(12):
            one_tick(c)
        # the engine start: until it shows running or Body latches the toggle.engine.on window (from the
        # press seen applied; the press must be pending and applied, else the bound would not run)
        while c.engine and not w.bridge.read().engine_enabled and not b.faults():
            p = b._pending.get("engine")
            assert p is not None and p.sim_applied is not None, p
            one_tick(c)
        t = w.bridge.read()
        assert (bool(t.lblinker), bool(t.rblinker)) == (c.blinker == "left", c.blinker == "right"), c
        assert bool(t.parking_brake) == c.parking_brake and bool(t.engine_enabled) == c.engine, c
        assert light_state(t) == c.lights and bool(t.hazard) == c.hazard, c
    assert b.faults() == () and b.pending() == ()
    assert log.ev and not log.down and all(r - p <= 1 for _, p, r in log.ev), log.ev
    # rd13: SimBridge reports both seqs and advances paused_simulation_time, so every press is seen applied
    # (its window starts) and its sample is positive simulation time
    timing = [d for k, d in recs if k == "timing"]
    assert timing and all(d["applied"] is True and d["fold"] is True for d in timing), timing
    assert all(d["dt"] > 0.0 for d in timing if d["key"] != "toggle.engine.on")
    eng = [d["dt"] for d in timing if d["key"] == "toggle.engine.on"]
    assert eng and eng[0] >= w.engine_start - 1e-9
    assert len([d for k, d in recs if k == "body.press"]) == len(log.ev)
    names = {n for _, n in w.buttons_log}
    assert names and not any(forbidden(n) for n in names)
    assert set(names) <= set(names_all)


def test_sim_press_released_by_the_first_pump_after_its_length_with_the_default_t_frame_max():
    """With Body's default T_frame,max (its own E11 tracker on the sim's telemetry, whose stamp bound with one
    read per tick exceeds dt: open fact P6-OF-tframe) a press can span 3 ticks; it still ends at the first
    pump at or after t_press + T_frame,max (PressLog's check), never later, and the toggles all confirm."""
    from ets2bot.sim import scenarios as SC
    from ets2bot.sim.bridge import input_names
    scn = SC.build("S1", length=500.0)
    w = scn.world
    w.bridge.enabled = w.bridge.axes_enabled = True
    b = Body(w.bridge, w.clock, {})
    _, names_all = input_names()
    log = PressLog(w.bridge, pub=lambda br: {names_all[i] for i in br.pub_buttons}, now=w.clock.now)
    for c in [cmd(blinker="left"), cmd(blinker="right"), cmd(blinker="off", parking_brake=True), cmd(lights="low")]:
        for _ in range(14):
            t0 = w.clock.now()
            b.update(t0, c)
            w.bridge.pump()
            log.i += 1
            w.clock.sleep_until(t0 + DT)
        t = w.bridge.read()
        assert (bool(t.lblinker), bool(t.rblinker)) == (c.blinker == "left", c.blinker == "right"), c
        assert light_state(t) == c.lights and bool(t.parking_brake) == c.parking_brake, c
    assert log.ev and not log.down and b.faults() == () and b.pending() == ()
    assert all(r - p <= 2 for _, p, r in log.ev), log.ev


def test_sim_long_tick_after_a_pulse_toggles_once():
    """The P12 hazard on SimBridge (plugin heartbeat LIVE_MS): ticks 3x the heartbeat limit right after a
    pulse. The press is dropped by the first pump after it (the bridge's rule), so the stale heartbeat
    releases nothing that the next pump would press again: one rising edge per pulse."""
    from ets2bot.sim import scenarios as SC
    from ets2bot.sim.bridge import LIVE_MS
    scn = SC.build("S1", length=500.0)
    w = scn.world
    w.bridge.enabled = w.bridge.axes_enabled = True
    b = Body(w.bridge, w.clock, {})
    long_tick = 3 * LIVE_MS / 1000.0                     # test input
    want = not bool(w.bridge.read().parking_brake)
    n0 = sum(1 for _, n in w.buttons_log if n == "parkingbrake")
    for i in range(10):
        t0 = w.clock.now()
        b.update(t0, cmd(parking_brake=want, lights=light_state(w.bridge.read())))
        w.bridge.pump()
        w.clock.sleep_until(t0 + (long_tick if i in (0, 1, 4) else DT))
    assert bool(w.bridge.read().parking_brake) == want and b.pending() == ()
    assert sum(1 for _, n in w.buttons_log if n == "parkingbrake") - n0 == 1


# ------------------------------------------------------------------ confirmation by telemetry only
class SlowBridge(FakeBridge):
    """The game samples a press on its rising edge, but the state flag shows the effect only `k` frames later,
    and the indicator lamps flash at once, independently of the lever (light_lblinker / light_rblinker):
    Body must keep the toggle pending until the lever / state flag shows the command, never confirm by the
    lamps or by time, and never press again while it waits."""

    def __init__(self, clk, k):
        super().__init__(clk)
        self.k = k
        self.due = []                                   # (frame at which the effect shows, input)
        self.st.update(light_lblinker=0, light_rblinker=0)

    def step_frame(self):
        self.frame += 1
        self.sim_us += FRAME_US
        self.applied = self.seq
        for n in sorted(self.pub - self.prev):
            self.due.append((self.frame + self.k, n))
            if n == "lblinker":
                self.st["light_lblinker"] = 1          # lamp flashes before the lever state changes
            if n == "rblinker":
                self.st["light_rblinker"] = 1
        self.prev = self.pub
        now = [n for f, n in self.due if f <= self.frame]
        self.due = [(f, n) for f, n in self.due if f > self.frame]
        saved = (self.pub, self.prev, self.frame, self.sim_us)
        self.pub, self.prev = frozenset(now), frozenset()
        FakeBridge.step_frame(self)                     # apply exactly the due inputs (rising edge)
        self.pub, self.prev, self.frame, self.sim_us = saved
        self.applied = self.seq


TOGGLES = [   # (command, input pulsed, telemetry flag(s) that must show it): §3.7 lever/state flags
    (dict(blinker="left"), "lblinker", lambda s: s["lblinker"] == 1),
    (dict(blinker="right"), "rblinker", lambda s: s["rblinker"] == 1),
    (dict(hazard=True), "flasher4way", lambda s: s["hazard"] == 1),
    (dict(parking_brake=True), "parkingbrake", lambda s: s["parking_brake"] == 1),
    (dict(engine=False), "engineelect", lambda s: s["engine_enabled"] == 0),
    (dict(lights="low"), "light", lambda s: s["light_parking"] == 1),      # one step: off -> parking
]


@pytest.mark.parametrize("c,name,shown", TOGGLES, ids=[t[1] for t in TOGGLES])
def test_toggle_pulsed_then_confirmed_by_telemetry(c, name, shown):
    k = 7                                               # test input: frames until the state flag shows it
    clk = ManualClock()
    br = SlowBridge(clk, k)
    b = Body(br, clk, {}, t_frame_max=T_F)              # no window: only telemetry ends it
    target = cmd(**c)
    tick(b, br, clk, target)
    assert br.calls == [("press", name, T_F)]
    ticks = 0
    while not shown(br.st):
        assert name in b.pending(), "dropped before telemetry showed the command"
        if name in ("lblinker", "rblinker"):
            assert br.st["light_" + name] == 1          # the lamp is on, the lever is not: still pending
        tick(b, br, clk, target)
        ticks += 1
        assert ticks < 10 * k
    tick(b, br, clk, target)                            # the first update that reads the confirming flag
    assert presses(br, name) == [("press", name, T_F)]
    assert name not in b.pending()
    assert [s.name for s in b.samples][:1] == [name]
    assert b.samples[0].clock_s == pytest.approx(clk.t - DT - b.samples[0].t_hold)
    assert all(not forbidden(x[1]) for x in br.calls)


def test_body_and_executor_sources_never_hold_sleep_or_name_adas():
    """Static guard on the P6 sources: press() only in body.Body._pulse with the T_frame,max variable (no
    literal duration), no hold() of a toggle, no sleep / sleep_until call, no pump() and no write of
    `enabled` / `axes_enabled` (the runner owns them, §2.2), and the game's ADAS input names appear (outside
    docstrings) only in body.FORBIDDEN_INPUTS and body.forbidden()."""
    root = os.path.join(os.path.dirname(__file__), "..", "..", "ets2bot")
    # the executor's rd69 item areas (lanegraph.ItemArea): their hold(items) holds map items, not an input
    ITEM_AREAS = {"self.area", "self.paved", "area_m"}
    for fn in ("body.py", "executor.py", "drivelog.py"):
        tree = ast.parse(open(os.path.join(root, fn), encoding="utf-8").read())
        skip = set()
        pulse_calls = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.ClassDef)) and node.body and \
                    isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant):
                skip.add(id(node.body[0].value))                       # docstrings
            if fn == "body.py" and ((isinstance(node, ast.Assign) and
                                     any(getattr(t, "id", "") == "FORBIDDEN_INPUTS" for t in node.targets))
                                    or (isinstance(node, ast.FunctionDef) and node.name == "forbidden")):
                skip |= {id(n) for n in ast.walk(node)}
            if fn == "body.py" and isinstance(node, ast.FunctionDef) and node.name == "_pulse":
                pulse_calls |= {id(n) for n in ast.walk(node) if isinstance(n, ast.Call)}
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                f = node.func
                name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
                if name == "hold" and fn == "executor.py" and isinstance(f, ast.Attribute) and                         ast.unparse(f.value) in ITEM_AREAS:
                    continue                                   # P2's ItemArea.hold(items) (rd69), not an input
                assert name not in ("sleep", "sleep_until", "pump", "hold"), (fn, node.lineno, name)
                if name == "press":
                    assert id(node) in pulse_calls, (fn, node.lineno)
                    assert len(node.args) == 2 and isinstance(node.args[1], ast.Name), (fn, node.lineno)
            if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):        # §2.2: the runner's flags
                tg = node.targets if isinstance(node, ast.Assign) else [node.target]
                for t in tg:
                    for e in (t.elts if isinstance(t, ast.Tuple) else [t]):
                        assert getattr(e, "attr", "") not in ("enabled", "axes_enabled"), (fn, node.lineno)
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
                v = node.value.lower()
                assert "cruiectrl" not in v and "accmode" not in v and "laneassist" not in v, (fn, node.lineno)


# ------------------------------------------------------------------ §3.7 Lights
@pytest.mark.parametrize("start,want,steps", [
    ("off", "parking", 1), ("off", "low", 2), ("parking", "low", 1), ("parking", "off", 2), ("low", "off", 1),
    ("low", "parking", 2), ("low", "low", 0)])
def test_light_steps_through_the_cycle_to_each_state(start, want, steps):
    """The `light` input steps the cycle off -> parking -> low -> off: one pulse per step, each confirmed by the
    observed state's change (an E10 sample each, key toggle.light.<next state>), until the observed state
    equals the command."""
    br, clk, b, log = make()
    br.st["light_parking"], br.st["light_low"] = int(start != "off"), int(start == "low")
    assert light_state(br.read()) == start
    run(b, br, clk, cmd(lights=want), 6 * (steps + 1))
    assert light_state(br.read()) == want
    assert len(presses(br, "light")) == steps
    assert [s.name for s in b.samples].count("light") == steps
    nxt = {"off": "parking", "parking": "low", "low": "off"}
    keys, s = [], start
    for _ in range(steps):
        s = nxt[s]
        keys.append(toggle_key("light", s))
    assert [d["key"] for k, d in log.recs if k == "timing"] == keys
    assert b.pending() == () and b.faults() == ()


def test_light_step_window_is_per_step():
    """latency[('light', target)] (E10) applies to each step: a step that never shows a change latches a fault
    after that simulation time; the toggle is not pulsed again until clear()."""
    lat = 10 * DT
    br, clk, b, _ = make(broken={"light"}, latency={("light", "parking"): lat})
    run(b, br, clk, cmd(lights="low"), 40)
    f = {x.name: x for x in b.faults()}["light"]
    assert f.wanted == "low" and f.seen == "off" and lat < f.live_held <= lat + 2 * FRAME_US / 1e6 + 1e-12
    run(b, br, clk, cmd(lights="low"), 20)
    assert len(presses(br, "light")) == 1                 # latched: no re-pulse inside Body


def test_lights_not_commanded_without_electrics():
    """While electric_enabled is false Body does not command lights: no pulse, no fault (even with a window),
    a step in progress is dropped without a sample, and the skip is logged once."""
    br, clk, b, log = make(latency={("light", "parking"): 3 * DT, ("light", "low"): 3 * DT})
    br.st["electric_enabled"], br.st["engine_enabled"] = 0, 0
    run(b, br, clk, cmd(lights="low", engine=False), 30)
    assert presses(br, "light") == [] and b.faults() == () and light_state(br.read()) == "off"
    skips = [d for k, d in log.recs if k == "body" and d.get("what") == "lights_skipped"]
    assert len(skips) == 1 and skips[0]["wanted"] == "low"
    # power returns: the lights are stepped to the command
    br.st["electric_enabled"] = 1
    run(b, br, clk, cmd(lights="low", engine=False), 20)
    assert light_state(br.read()) == "low" and b.faults() == ()
    # a step in progress when the electrics go off is dropped, without a sample or a fault
    br.broken.add("light")
    b.update(clk.t, cmd(lights="off", engine=False))
    assert "light" in b.pending()
    n = len(b.samples)
    br.st["electric_enabled"] = 0
    run(b, br, clk, cmd(lights="off", engine=False), 10)
    assert "light" not in b.pending() and len(b.samples) == n and b.faults() == ()


@pytest.mark.parametrize("k", [3, 6])
def test_blinker_side_switch_keeps_one_pulse_of_the_pair_in_flight(k):
    """Left -> right while the game shows a press only k frames later (k = 3, 6: test inputs, 1.5 and 3
    ticks): the press of one side acts on the other, so Body presses rblinker once and decides lblinker only
    after that confirmation; the switch ends on `right` with exactly one press per side change and no OF29."""
    clk = ManualClock()
    br = SlowBridge(clk, k)
    log = types.SimpleNamespace(recs=[])
    log.emit = lambda kind, state, **d: log.recs.append((kind, d))
    b = Body(br, clk, {}, log=log, t_frame_max=T_F)
    run(b, br, clk, cmd(blinker="left"), 12)
    n0 = len(presses(br))
    run(b, br, clk, cmd(blinker="right"), 12)
    t = br.read()
    assert (t.lblinker, t.rblinker) == (0, 1) and b.pending() == ()
    assert [n for _, n, _ in presses(br)[n0:]] == ["rblinker"]
    assert not [d for kk, d in log.recs if kk == "open_fact" and d.get("what") == "OF29_double_toggle"]


@pytest.mark.parametrize("on,off,name,flag", [
    (dict(blinker="left"), dict(blinker="off"), "lblinker", "lblinker"),
    (dict(hazard=True), dict(hazard=False), "flasher4way", "hazard"),
    (dict(parking_brake=True), dict(parking_brake=False), "parkingbrake", "parking_brake")])
def test_a_command_that_changes_while_pending_is_followed_not_stuck(on, off, name, flag):
    """The command flips back while its pulse is pending (the game shows a press 6 frames later, test input):
    the pending toggle is confirmed against its own press's target (the state the press makes), then Body
    pulses towards the new command; it never stays pending and never latches a fault."""
    clk = ManualClock()
    br = SlowBridge(clk, 6)
    b = Body(br, clk, {(name, "on"): 0.5, (name, "off"): 0.5}, t_frame_max=T_F)   # test input: windows
    run(b, br, clk, cmd(**on), 1)
    assert b.pending() == (name,)
    run(b, br, clk, cmd(**off), 16)
    assert getattr(br.read(), flag) == 0 and b.pending() == () and b.faults() == ()
    assert [n for _, n, _ in presses(br)] == [name, name]


def test_sim_bridge_window_starts_from_the_applied_press_and_latches_in_paused_simulation_time():
    """§7 P6 (rd13): with SimBridge (both seqs reported, paused_simulation_time_us advancing) the window
    starts at the read that shows the press applied, and a parking brake the game ignores (test input: the
    sim's effect of `parkingbrake` removed) latches a BodyFault once live_held passes the measured E10
    window of toggle.parkingbrake.on, within one tick of reads; a pause in between (test input: 10 ticks)
    is not counted (live_held stands still from the first paused frame on)."""
    from ets2bot.sim import scenarios as SC
    from ets2bot import ident
    scn = SC.build("S1", length=500.0)
    w = scn.world
    w.bridge.enabled = w.bridge.axes_enabled = True
    w.clock.sleep_until(w.clock.now() + DT)                     # past the initial snapshot (see above)
    win = ident.load_toggle_latency()
    lim = win["toggle.parkingbrake.on"]["max_s"]
    orig_act = w._act
    w._act = lambda name, when: None if name == "parkingbrake" else orig_act(name, when)
    b = Body(w.bridge, w.clock, win, t_frame_max=ident.load_frame().T_frame_max)
    c = cmd(parking_brake=True)

    def one_tick():
        t0 = w.clock.now()
        b.observe(t0)
        b.update(t0, c)
        w.bridge.pump()
        w.clock.sleep_until(t0 + DT)

    one_tick()
    p = b._pending["parkingbrake"]
    one_tick()
    assert p.sim_applied is not None                           # the window started at the next tick's read
    sim0 = p.sim_applied
    w.paused = True
    one_tick()                                                 # the pause takes effect at the next frame,
    one_tick()                                                 # which still stamps the last running one
    h1 = p.live_held
    for _ in range(8):
        one_tick()
    assert p.live_held == h1                                    # the paused ticks did not count
    assert p.live_held == pytest.approx(w.bridge.read().paused_simulation_time_us / 1e6 - sim0)
    assert b.faults() == () and p.live_held < lim
    w.paused = False
    while not b.faults():
        one_tick()
    f = b.faults()[0]
    assert f.name == "parkingbrake" and lim < f.live_held <= lim + DT + 1e-9
    assert w.clock.now() - f.t_hold > lim + 8 * DT              # by the live time: the paused ticks not counted


def test_set_windows_takes_a_new_window_during_a_run():
    """A key that reaches n >= 59 during a run (the runner hands Body the new records): the pending toggle
    gets its window at once, counted from its applied press, and latches; a record with n < 59 is still no
    window (logged)."""
    br, clk, b, log = make(broken={"flasher4way"}, latency={})
    run(b, br, clk, cmd(hazard=True), 20)
    assert b.faults() == () and b.pending() == ("flasher4way",)
    b.set_windows({"toggle.flasher4way.on": {"max_s": 0.05, "n": N_WINDOW},     # test input: a new record
                   "toggle.flasher4way.off": {"max_s": 0.05, "n": N_WINDOW - 1}})
    assert b.latency == {("flasher4way", "on"): 0.05}
    assert [d for k, d in log.recs if k == "body" and d.get("what") == "windows_set"]
    assert [d for k, d in log.recs if k == "open_fact" and d.get("what") == "toggle_latency_keys"]
    tick(b, br, clk, cmd(hazard=True))
    f = b.faults()
    assert f and f[0].name == "flasher4way" and f[0].live_held > 0.05


def test_records_carry_s_press_the_frame_and_the_read_trail():
    """The diagnostics that settle an `applied` false (rd13): every timing record has s_press, frame_press
    and the trail of reads (published_seq, applied_seq, frame_counter, before_release) until the applied
    check was decided; an applied press's trail ends at the read whose applied_seq reaches s_press, an
    unapplied one's at the first read after the release, with the reason."""
    br, clk, b, log = make()
    run(b, br, clk, cmd(blinker="left"), 4)
    rec = [d for k, d in log.recs if k == "timing"][-1]
    assert rec["applied"] is True and rec["s_press"] is not None and rec["frame_press"] is not None
    tr = rec["trail"]
    assert tr and tr[-1]["applied"] >= rec["s_press"] and all(e["before_release"] for e in tr)
    assert all(e["applied"] < rec["s_press"] for e in tr[:-1])
    assert {"dt_s", "published", "applied", "frame", "sim_s", "before_release"} <= set(tr[-1])
    br2, clk2, b2, log2 = make()
    br2.plugin_live = False                        # test input: the plugin applies nothing for 2 ticks
    run(b2, br2, clk2, cmd(parking_brake=True), 3)
    p = b2._pending["parkingbrake"]
    assert p.unapplied and "no read before the release" in p.why_unapplied
    assert [e["before_release"] for e in p.trail] == [True, False]
    assert all(e["applied"] < p.seq for e in p.trail)


def test_a_down_block_applied_after_the_first_read_still_counts():
    """The game runs no frame between the press and the next tick's read (a stall, test input), then one
    frame applies the runner's block that still carries the button, and the release pump follows: a read
    after the release whose applied_seq is that block (s_press <= applied_seq <= the last block known down)
    counts the press as applied. Once a frame has applied the release block (applied_seq above the last
    known down block) the read cannot tell, and the press does not count."""
    for frame_after_release, counted in ((False, True), (True, False)):
        br, clk, b, log = make()
        b.update(clk.t, cmd(parking_brake=True))    # press at the end of tick N: s_press
        br.pump()                                  # the runner's pump: block s_press + 2, button down
        clk.t += DT
        b.observe(clk.t)                           # tick N+1's read: no frame yet
        p = b._pending["parkingbrake"]
        assert p.sim_applied is None and not p.unapplied and p.s_known == br.seq
        br.step_frame()                            # a frame applies the down block
        br.pump()                                  # tick N+1's send at >= t + T: the release
        if frame_after_release:
            br.step_frame()                        # a frame applies the release block
        b.observe(clk.t + 0.001)                   # a read after the release
        if counted:
            assert p.sim_applied is not None and not p.unapplied
        else:
            assert p.unapplied and p.sim_applied is None and "last block known down" in p.why_unapplied
