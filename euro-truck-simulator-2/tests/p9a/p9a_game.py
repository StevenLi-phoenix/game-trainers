"""A scripted ETS2 for the P9a tests: the real StateEstimator and MissionMachine over fake I/O.

* Telemetry: the recorded snapshot of the player's rig (`data/sim/rig_snapshot.json`, `ets2bot.sim.rig`),
  a real `shm.Telemetry` struct; a test changes only the fields its flow is about.
* Screen: `screens.FakeScreen`; its frames are recorded OCR readings (`frames.py`) where a recording
  exists, scripted lines otherwise. `on_input` runs the test's reactions (the game's response).
* Bridge: records every semantic hold (`hold(name, down)`) and every toggle pulse (`press(name, T)`, the P6
  Body's only input since rd9: pulses, not holds); a press of anything but a toggle, axes and pumps are
  forbidden (the skills never press). The control seq of each press and hold is reported (`published_seq`)
  and the game applies it at its next frame (`applied_seq`, the plugin's last_seq_applied), as read_control
  does.
* Body: by default a fake that applies the commanded engine / parking brake to the telemetry; with
  ``real_body=True`` the P6 Body (ets2bot/body.py), whose toggle pulses the game answers (GameToggles).
  The Body's toggle pulses are not skill inputs.
* The game renders a frame per tick (telemetry `frame`), and its simulation clock
  (`paused_simulation_time_us`) advances by the tick while the simulation is not paused.
* Knowledge: in memory, seeded with the repository's measured UI timings (read only, `Knowledge().get`).
* Log: the real `EventLog` writing into the test's tmp directory.

Per tick the harness records the skill inputs (screen inputs and bridge holds), the Body's toggle pulses,
the observation's screen_idle with its evidence reads, and the skill's status data, so a test can assert
"at most one input per tick" and "inputs only on idle observations" (§2.6.3 UI steps rule 1).
"""
from __future__ import annotations

import dataclasses
from typing import Callable

from ets2bot.body import TOGGLE_NAMES
from ets2bot.body import Body as RealBody
from ets2bot.contracts import Context, OcrLine
from ets2bot.eventlog import EventLog
from ets2bot.knowledge import Knowledge
from ets2bot.mission import observe as O
from ets2bot.mission import screens as S
from ets2bot.mission.machine import MissionMachine
from ets2bot.mission.skills import make_ui_skills
from ets2bot.sim.rig import _configs, load_snapshot, template_telemetry

SEED_TIMING: dict = Knowledge().get("ui_timing")       # the repository's measured UI timings (read only)

# Test fixture: the scripted game's tick period. It is shorter than the measured OCR period, so one
# reading is held for several ticks (exercises "act only on a reading taken after the input").
TICK_S = 0.1


def bound(*keys: str, timing: dict | None = None) -> float:
    """The measured max_s of the first measured key (the skills' rule: the specific transition, then
    the generic ui.step)."""
    tm = SEED_TIMING if timing is None else timing
    return next(float(tm[k]["max_s"]) for k in keys if k in tm)


def table_bound(*keys: str, timing: dict | None = None) -> float:
    """Max over single-key alternatives (the table's TimeoutSpec "step": max over the alternatives)."""
    tm = SEED_TIMING if timing is None else timing
    return max(float(tm[k]["max_s"]) for k in keys if k in tm)


class MemKnowledge:
    def __init__(self, data: dict) -> None:
        self.data = {k: {kk: dict(vv) for kk, vv in v.items()} for k, v in data.items()}
        self.puts: list[tuple[str, str, dict, dict]] = []

    def get(self, kind: str) -> dict:
        return {k: dict(v) for k, v in self.data.get(kind, {}).items()}

    def put(self, kind: str, key: str, value: dict, evidence: dict) -> None:
        assert evidence.get("log_id") and "predicates" in evidence, "knowledge write without evidence"
        self.data.setdefault(kind, {})[str(key)] = dict(value)
        self.puts.append((kind, str(key), dict(value), dict(evidence)))


class Bridge:
    enabled = True
    axes_enabled = False

    def __init__(self, game: "Game") -> None:
        self.g = game
        self.t = game.t
        self.held: set[str] = set()
        self.holds: list[tuple[float, str, bool]] = []
        self.presses: list[tuple[float, str, float]] = []      # (clock time, toggle, press length T)
        self.seq = 0                                            # control seq of the last press
        self.applied = 0                                        # the seq the game applied (its last frame)
        self._queue: list = []
        self._first = True

    def read(self):
        return self.t

    def alive(self, t=None) -> bool:
        return self.g.alive

    def push(self, name: str, attrs: dict | None = None) -> None:
        self._queue.append((name, dict(attrs or {})))

    def new_events(self, t=None):
        if self._first:                                   # shm.Bridge baseline rule
            self._first = False
            self._queue.clear()
            return []
        out, self._queue = self._queue, []
        return out

    def configs(self, t=None):
        return _configs(self.t)

    def hold(self, name: str, down: bool) -> None:
        if name in TOGGLE_NAMES:
            raise AssertionError(f"§3.7: hold({name!r}) - toggles are the Body's, pulsed (press)")
        down = bool(down)
        self.seq += 1                                       # shm.Bridge.hold pumps: a new control block
        self.holds.append((self.g.clock.now(), name, down))
        (self.held.add if down else self.held.discard)(name)
        self.g.react(("hold", name, down))

    def press(self, name: str, duration: float = 0.0) -> None:
        """The P6 Body's toggle pulse (§3.7, rd9). Skills never press: a UI input is a screen key / click or
        a semantic hold."""
        if name not in TOGGLE_NAMES:
            raise AssertionError(f"§3.7: press({name!r}) - only the Body pulses, and only toggles")
        self.seq += 1
        self.presses.append((self.g.clock.now(), name, float(duration)))
        self.g.react(("press", name, float(duration)))

    def published_seq(self) -> int:
        return self.seq

    def applied_seq(self) -> int:
        return self.applied

    def set_axes(self, *a, **k):
        raise AssertionError("UI skills never set driving axes")

    def pump(self, *a, **k):
        raise AssertionError("UI skills never pump inputs")

    def release_all(self, *a, **k):
        self.held.clear()


class GameToggles:
    """The game's response to the Body's toggle pulses (a press toggles; body.py's input table):
    parkingbrake, engineelect (stops a running engine, else toggles the electrics), engine (starter),
    light (off -> parking -> low -> off), lblinker / rblinker, flasher4way."""

    def __init__(self, game: "Game", confirms: set[str] | None = None) -> None:
        self.g = game
        self.confirms = confirms                 # None: every toggle responds; else only these names

    def __call__(self, g: "Game", ev: tuple) -> None:
        _kind, name, _T = ev
        if self.confirms is not None and name not in self.confirms:
            return
        t = g.t
        if name == "parkingbrake":
            t.parking_brake = int(not t.parking_brake)
        elif name == "engineelect":
            if t.engine_enabled:
                t.engine_enabled = 0
            else:
                t.electric_enabled = int(not t.electric_enabled)
        elif name == "engine":
            t.engine_enabled = 1
        elif name == "light":
            p, lo = bool(t.light_parking), bool(t.light_low)
            t.light_parking, t.light_low = (1, 0) if not p else ((1, 1) if not lo else (0, 0))
        elif name == "lblinker":
            t.lblinker, t.rblinker = int(not t.lblinker), 0
        elif name == "rblinker":
            t.rblinker, t.lblinker = int(not t.rblinker), 0
        elif name == "flasher4way":
            t.hazard = int(not t.hazard)


class Body:
    """Fake Body: applies the command's engine / parking brake directly (no bridge input)."""

    def __init__(self, game: "Game") -> None:
        self.g = game
        self.cmds: list = []

    def update(self, t, cmd) -> None:
        self.cmds.append(cmd)
        if self.g.body_confirms:
            self.g.t.engine_enabled = int(bool(cmd.engine))
            self.g.t.parking_brake = int(bool(cmd.parking_brake))

    def faults(self):
        return ()

    def clear(self, name: str) -> None:
        pass


class SimClock:
    def __init__(self, t0: float) -> None:
        self.t = float(t0)

    def now(self) -> float:
        return self.t

    def sleep_until(self, t: float) -> None:
        self.t = max(self.t, float(t))


class Estimator(O.StateEstimator):
    """The real estimator; the place facet (map-derived, md=None here), rig_in_trigger and standstill
    can be set by the test."""
    place: tuple[str, object] | None = None
    rig_in_trigger: bool | None = None
    standstill: bool | None = None

    def update(self):
        obs = super().update()
        ch: dict = {}
        if obs.process == "RUNNING":
            if self.place is not None:
                ch.update(place=self.place[0], place_ref=self.place[1])
            if self.rig_in_trigger is not None:
                ch["rig_in_trigger"] = self.rig_in_trigger
            if self.standstill is not None:
                ch["vehicle"] = {**obs.vehicle, "standstill": self.standstill}
        if ch:
            obs = dataclasses.replace(obs, **ch)
            self.last = obs
        return obs


class Game:
    def __init__(self, tmp_path, frame=(), *, live: bool = False, timing: dict | None = None,
                 knowledge: dict | None = None, screen: S.FakeScreen | None = None, real_body: bool = False,
                 toggle_latency: dict | None = None, toggles_confirm: set[str] | None = None) -> None:
        self.clock = SimClock(1000.0)
        self.t = template_telemetry(load_snapshot())
        self.t.sdk_active = 1
        self.t.paused = 0 if live else 1
        self.t.speed = 0.0
        self.t.job_active = 0
        self.alive = True
        self.body_confirms = True
        self.bridge = Bridge(self)
        self.screen = screen if screen is not None else S.FakeScreen(frame)
        if screen is not None:
            self.screen.show(frame)
        self.screen.on_input = lambda fs, ev: self.react(ev)
        self.current = frame
        data = {"ui_timing": dict(SEED_TIMING if timing is None else timing)}
        data.update(knowledge or {})
        self.knowledge = MemKnowledge(data)
        self.log = EventLog(self.clock, path=str(tmp_path / "p9a_events.jsonl"))
        if real_body:                    # the P6 Body over this bridge; the game answers its toggle holds
            self.body = RealBody(self.bridge, self.clock, dict(toggle_latency or {}), log=self.log)
        else:
            self.body = Body(self)
        self.ctx = Context(bridge=self.bridge, traffic=None, screen=self.screen, clock=self.clock, md=None,
                           models=None, knowledge=self.knowledge, log=self.log, limits=None, trip=None,
                           body=self.body)
        self.est = Estimator(self.ctx)
        self.skills = make_ui_skills(self.est)
        self.status = None                                 # the skill status of the current tick
        for sk in set(self.skills.values()):
            sk.tick = self._recording(sk.tick)
        self.handlers: list[tuple[Callable[[tuple], bool], Callable[["Game", tuple], None]]] = []
        self.pending: list[tuple[float, Callable[["Game"], None]]] = []
        self.every_tick: list[Callable[["Game"], None]] = []
        self.apply_lag = 0                                 # frames between a published seq and its apply
        self._seq_hist: list[int] = []
        self.machine: MissionMachine | None = None
        self.ticks: list[dict] = []
        self.obs = None
        if real_body:
            self.on(lambda ev: ev[0] == "press", GameToggles(self, toggles_confirm))

    def _recording(self, tick):
        def f(ctx, obs):
            self.status = tick(ctx, obs)
            return self.status
        return f

    # ------------------------------------------------------------- scripting the game
    def on(self, match: Callable[[tuple], bool], action: Callable[["Game", tuple], None]) -> None:
        self.handlers.append((match, action))

    def later(self, dt: float, fn: Callable[["Game"], None]) -> None:
        self.pending.append((self.clock.now() + dt, fn))

    def react(self, ev: tuple) -> None:
        self.at_input = self.current                       # the frame the input was sent on
        for match, action in list(self.handlers):
            if match(ev):
                action(self, ev)

    def show(self, frame, *, paused: bool | None = None) -> None:
        self.current = frame
        self.screen.show(frame)
        if paused is not None:
            self.t.paused = int(paused)

    def set_live(self, frame=()) -> None:
        self.show(frame, paused=False)

    # ------------------------------------------------------------- running
    def start(self, state: str) -> MissionMachine:
        self.machine = MissionMachine(self.ctx, skills=self.skills, initial=state)
        return self.machine

    def tick(self):
        self.clock.t += TICK_S
        now = self.clock.now()
        due = [p for p in self.pending if p[0] <= now]
        self.pending = [p for p in self.pending if p[0] > now]
        for _t, fn in due:
            fn(self)
        for fn in self.every_tick:
            fn(self)
        self.t.frame += 1                                  # the game renders a frame per tick
        # read_control applies the control block at the game's next frame, or `apply_lag` frames later
        self._seq_hist.append(self.bridge.seq)
        self.bridge.applied = self._seq_hist[-1 - self.apply_lag] if len(self._seq_hist) > self.apply_lag else 0
        if not self.t.paused:
            self.t.paused_simulation_time_us += int(round(TICK_S * 1e6))
        n_in, n_hold, n_press = len(self.screen.inputs), len(self.bridge.holds), len(self.bridge.presses)
        state = self.machine.state
        self.status = None
        self.obs = self.est.update()
        ev = dict(self.est.screen_evidence or {})          # the evidence this observation's screen_idle rests on
        self.machine.step(self.obs)
        v = self.obs.vehicle or {}
        st = self.status
        self.ticks.append({"data": dict(getattr(st, "data", None) or {}),
                           "reads": list(ev.get("reads") or ()), "frames": list(ev.get("frames") or ()),
                           "evidence": ev,
                           "t": now, "state": state, "screen": self.obs.screen, "sim": self.obs.sim,
                           "pbrake": v.get("pbrake"), "engine": v.get("engine"),
                           "hazard": (v.get("blinkers") or {}).get("hazard"),
                           "inputs": self.screen.inputs[n_in:],
                           "holds": self.bridge.holds[n_hold:],
                           "toggles": self.bridge.presses[n_press:],
                           "idle": self.obs.screen_idle})
        return self.obs

    def run_until(self, cond: Callable[["Game"], bool], seconds: float) -> bool:
        end = self.clock.now() + seconds
        while self.clock.now() < end:
            self.tick()
            if cond(self):
                return True
        return False

    def left(self, state: str) -> Callable[["Game"], bool]:
        return lambda g: any(h[1] == state for h in g.machine.history)

    def run_state(self, state: str, seconds: float) -> tuple:
        """Start in `state`, run until it is left; returns its first exit (from, to, on, why)."""
        self.start(state)
        assert self.run_until(self.left(state), seconds), f"{state} not left within {seconds} s"
        return self.exit_of(state)

    def exit_of(self, state: str) -> tuple:
        for h in self.machine.history:
            if h[1] == state:
                return h[1:]
        raise AssertionError(f"{state} never left: {self.machine.history}")

    def exit_time(self, state: str) -> float:
        return next(h[0] for h in self.machine.history if h[1] == state)

    # ------------------------------------------------------------- inspection
    def inputs(self, kind: str | None = None) -> list[tuple]:
        return [e for e in self.screen.inputs if kind is None or e[0] == kind]

    def records(self, kind: str) -> list[dict]:
        return self.log.records(kind)

    def max_inputs_per_tick(self) -> int:
        """The skill's own inputs per tick (screen inputs and holds; the Body's toggle pulses are the
        Body's, §3.7)."""
        return max((len(r["inputs"]) + len(r["holds"]) for r in self.ticks), default=0)

    def skill_holds(self) -> list[tuple[float, str, bool]]:
        return list(self.bridge.holds)

    def toggle_presses(self) -> list[tuple[float, str, float]]:
        return list(self.bridge.presses)

    def input_ticks(self) -> list[dict]:
        """The ticks on which the skill sent a UI input: a key, click or wake, or a hold pressed (a launch
        is not one, nor a hold release)."""
        return [r for r in self.ticks
                if any(e[0] != "launch" for e in r["inputs"]) or any(h[2] for h in r["holds"])]

    def assert_inputs_on_idle(self) -> None:
        """§2.6.3 UI steps rule 1: every UI input was sent on an observation whose screen_idle is True,
        resting on two reads between which the game rendered (frame counter advanced), both after the
        previous UI input (or release), and reported as a trial."""
        last = None
        for r in self.ticks:
            if r in self.input_ticks():
                assert r["idle"] is True, r
                assert len(r["reads"]) == 2 and r["frames"][2] > r["frames"][0], r
                assert last is None or all(x > last for x in r["reads"]), (last, r)
                assert "trial" in r["data"], r
                last = r["t"]
            elif any(not h[2] for h in r["holds"]):
                last = r["t"]
        busy = [x for x in list(self.machine.history) + self.records("skill_failed") if "input_on_busy_screen" in str(x)]
        assert not busy, busy

    def first_idle_after(self, t: float) -> float:
        """The first tick after t whose observation is idle with both reads after t."""
        return next(r["t"] for r in self.ticks
                    if r["t"] > t and r["idle"] is True and all(x > t for x in r["reads"]))

    def t_input(self, i: int = 0) -> float:
        """The tick time of the i-th UI input tick."""
        return self.input_ticks()[i]["t"]

    def open_facts(self) -> list[str]:
        return [r["data"].get("quantity") for r in self.records("open_fact")]


# ------------------------------------------------------------------ event matchers
def click_in(rect: tuple[float, float, float, float]) -> Callable[[tuple], bool]:
    x0, y0, x1, y1 = rect
    return lambda ev: ev[0] == "click" and x0 <= ev[1] <= x1 and y0 <= ev[2] <= y1


def key_is(name: str) -> Callable[[tuple], bool]:
    return lambda ev: ev == ("key", name)


def hold_is(name: str, down: bool = True) -> Callable[[tuple], bool]:
    return lambda ev: ev == ("hold", name, down)


def launched(ev: tuple) -> bool:
    return ev == ("launch",)


def in_rect(xy, rect) -> bool:
    x0, y0, x1, y1 = rect
    return x0 <= xy[0] <= x1 and y0 <= xy[1] <= y1


def L(text: str, x: int, y: int, w: int, h: int) -> OcrLine:
    return OcrLine(text, x, y, w, h)
