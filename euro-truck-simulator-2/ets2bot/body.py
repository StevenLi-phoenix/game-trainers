"""Body: the only writer of toggle inputs (docs/architecture.md §3.7 Body, §4.1 "input press", §5 E10; package P6).

    body = Body(bridge, clock, latency=ident.load_toggle_latency(), frame=runner_frame_tracker)
    body.update(t, BodyCommand(blinker="right", lights="low", engine=True, parking_brake=False))
    body.faults()          # latched BodyFaults -> Observation.body_faults (StateEstimator)
    body.clear(name)       # mission only (S_BODY_FAULT)
    body.set_windows(ident.load_toggle_latency())   # the runner, after each knowledge write

Semantics (§3.7 `Body.update`, rd9 ruling: pulses, not holds; a press held across a long tick can
toggle twice). For each toggle whose telemetry state differs from the command and that is neither latched
nor pending, on a tick with the bridge enabled, the plugin alive and the simulation running (a pulse on
any other tick is an attempt that could not count, DEVIATION P6-B3):
  * pulse: `bridge.press(name, T_frame,max)`. The bridge releases the button at its first `pump()` at least
    T_frame,max after the press, so one frame samples it (T_frame,max: the longest wall-clock interval
    between two game frames, E11) and a slow tick cannot stretch it;
  * pending (rd13): s_press = `bridge.published_seq()` right after the press. The press counts as applied at
    the first read before the release's pump with `bridge.applied_seq()` >= s_press. A read is before the
    release when it is taken earlier than t_press + T_frame,max (no pump since can be the release), or when
    it is the first read after the press: the executor takes it at the start of the next tick, before that
    tick's first input send, and presses only at the end of a tick (after its last input send), so the only
    pump in between is the runner's pump that closes the press's tick, at once after the press (P6-B4).
    Body checks that at most one pump came since the end of the press's update (published_seq() minus the
    seq published at that end <= 2, the seqlock step; later presses of the same update pump too), else
    that read may follow the release. Every block published by a read before the release carries the
    button; a later read whose applied_seq() is one of those blocks (s_press <= applied_seq <= the last
    known one) also shows the press applied. A press not seen applied that way does not count: no window,
    `preconditions_ok` false. From the applied read, `live_held` = paused_simulation_time - its
    value at that read (SDK scssdk_telemetry_event.h: paused_simulation_time "stops when the physics
    simulation is paused"; simulation_time keeps running while paused and is not used), so paused time
    never counts and the frame rate and the bot's tick do not enter;
  * telemetry shows the press's target state -> confirmed (a pending toggle is judged by its own target,
    also when the command changed since; the next update then pulses towards the new command). The
    sample is the simulation time from the last read before the press was applied to the first read
    showing the state (an upper bound); it is logged as an
    event-log `timing` record with key `toggle.<name>.<target>` (field `dt`, feeds E10 through P8's
    ui_timing_seed) and kept in `samples`;
  * (name, target) in `latency` and live_held > latency[(name, target)] -> latch BodyFault(name, ...). No
    re-pulse inside Body: a latched toggle is not pulsed again until `clear(name)` (the mission's
    S_BODY_FAULT state clears a failed attempt that did not count and the skill commands it afresh);
  * (name, target) not in `latency` (fewer than N_WINDOW = 59 samples): no window; the toggle stays pending
    until confirmed (bootstrap; §6.4 step 0 fills the keys before the first drive). A pending toggle is never
    pulsed again either (a window is a 95/95 bound, so a later pulse does not meet an earlier one that is
    still in the game's pipeline).
`latency` keys: (name, target) tuples or "name.target" strings; values: the maximum (s, simulation time), or
a mapping with `max_s` and `n` (used only at n >= N_WINDOW). A key without a target is not a window.
Targets (the E10 keys, §5 E10): lblinker / rblinker / flasher4way / parkingbrake `on` | `off` (that
input's own state after the press), engineelect `off` (stops a running engine) | `electric` (electrics on),
engine `on`, light the next state of the cycle (`parking` | `low` | `off`).

A second pulse of the same input waits until the first one is released and the release was seen: an update
at or after t_press + T_frame,max (the runner's pump after it releases the button), then one more update (its
frame), then a read showing a newer frame (a press and release inside one frame is lost, bridge.cpp).
`held(t)`: the buttons still down after a pump at clock time t (the bridge's rule: t < t_press + T_frame,max);
the executor starts a blocking call (rig init, the start-up benchmark, the first solve) only when `held` is
empty after its own input send (§2.2 "Pulses and replans"; in-budget replans run while a pulse is held).
`pending()`: the toggles pulsed and not yet confirmed or latched. `observe(t)`: a read-only step (the applied
check) for the read at the start of a tick, before any input send.

Windows: `set_windows(latency)` replaces them during a run (the runner after each knowledge write), so a
key that reaches n >= 59 is a window at once (logged `body` what=windows_set).

Logs (rd13): every `timing` / `body.fault` record carries s_press, frame_press (frame_counter() after the
press) and `trail`: one entry per read until the applied check was decided (dt_s since the press,
published_seq, applied_seq, frame_counter, paused simulation time, before_release), and `why_unapplied` when
no read before the release saw the press applied. One `body.press` record per pulse once its release is
certain, with the press length bracket
(`length_min_s` = T_frame,max, the bridge's rule; `length_max_s` = the first read after a pump that came
after t_press + T_frame,max, minus t_press). An OF29 counter-example (`open_fact`, what `OF29_double_toggle`)
when one pulse toggled twice: a light step that moved the cycle by more than one state, or a confirmed state
that turns back before the press's release was seen (no other press of that input group in between).
Confirmation flags are the lever / state flags (`lblinker`, `rblinker`, `hazard`, `parking_brake`,
`engine_enabled` / `electric_enabled`, `light_parking` / `light_low`), never the flashing lamps.
Body never writes `bridge.enabled` / `axes_enabled` and never calls `pump()`: the runner owns both (§2.2);
`preconditions_ok` = bridge enabled, plugin alive and the simulation running on every tick of the attempt,
and the plugin reported the press applied.

Inputs and their effect (plugin/src/inputs.inc names; the game's and the sim's toggle semantics):
  * `lblinker` / `rblinker`: a press toggles that side and switches the other side off. With both sides
    wrong (left on, right wanted) only the side to switch on is pulsed: its press also clears the other.
    One pulse of the pair is in flight at a time: the other side is decided after its confirmation.
  * `flasher4way`: toggles `hazard`.  `parkingbrake`: toggles `parking_brake`.
  * engine: off = `engineelect` (stops a running engine, the S_SLEEP precondition); on = `engineelect`
    while the electrics are off (confirmed by `electric_enabled`), then `engine` (starter, confirmed by
    `engine_enabled`). DEVIATION P6-B1: §3.7 lists only "engineelect" as a fault name; starting the
    engine needs the `engine` input, whose faults carry the name "engine".
  * `light` (§3.7 Lights): one press advances the game's cycle off -> parking -> low -> off. The observed
    state is `low` if light_low, `parking` if light_parking and not light_low, `off` otherwise. Stepping:
    while the observed state differs from `BodyCommand.lights`, `light` is pulsed, the observed state's
    change confirms the step (its own E10 key, target = the next state), and the next step is pulsed once
    the previous press was released and seen. Power: while `electric_enabled` is false, lights are not
    commanded (no pulse, no fault; a step in progress is dropped without a sample) and the skip is logged
    once per unpowered stretch (event `body`).

Body never blocks, never advances or sleeps on the clock (it reads `clock.now()` only) and refuses the game's
ADAS inputs (`cruiectrl*`, `accmode`, `laneassist`: game ADAS is out of scope, §0) with `ForbiddenInput`.
`bridge.press` is called with T_frame,max only: the runner's E11 tracker (`frame`, an object with
`.T_frame_max`), else Body's own `ident.FrameMaxTracker` (seeded by frame.json, fed by Body's reads). Without
a T_frame,max nothing is pulsed (logged once).

Bridge accessors used (§3.1 BridgeLike, rd13): `published_seq()`, `applied_seq()` and `frame_counter()` only
(never the control block). A bridge without the seq accessors (a test double) gives no applied press: no
window starts and the sample runs from the read before the press (still an upper bound); without
`frame_counter()` the telemetry `frame` field is read.

No numeric constants (U1): every time is a clock or simulation-time difference, every window an E10
measurement, the press length an E11 measurement, N_WINDOW derived from ALPHA_95 (§2.6.3 95/95).
"""
from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass

from .contracts import ALPHA_95, BodyCommand, BodyFault, ToggleLatency

__all__ = ["Body", "ForbiddenInput", "FORBIDDEN_INPUTS", "forbidden", "TOGGLE_NAMES", "light_state",
           "N_WINDOW", "LIGHT_NEXT", "toggle_key"]

# §0 (decision): the game's own driver assistance is never used. inputs.inc names of the cruise
# control, adaptive cruise and lane assist. Any `cruiectrl*` name is refused as well (prefix rule).
FORBIDDEN_INPUTS = frozenset({"cruiectrl", "cruiectrlinc", "cruiectrldec", "cruiectrlres", "accmode",
                              "laneassist"})
TOGGLE_NAMES = ("lblinker", "rblinker", "flasher4way", "parkingbrake", "engineelect", "engine", "light")
# §2.6.3 "UI steps" / §3.7 Loaders: a key bounds a latency only as the distribution-free 95 %/95 % upper
# tolerance bound (Wilks): the maximum of n samples covers 1 - ALPHA_95 with confidence 1 - (1 - ALPHA_95)^n
# >= 1 - ALPHA_95  <=>  n >= ln(ALPHA_95) / ln(1 - ALPHA_95) = 58.4  ->  59
N_WINDOW = int(math.ceil(math.log(ALPHA_95) / math.log(1.0 - ALPHA_95)))
LIGHT_NEXT = {"off": "parking", "parking": "low", "low": "off"}       # §3.7 Lights: the game's cycle
_U32 = 1 << 32                                                       # the control seq is a uint32 (shm.py)


class ForbiddenInput(RuntimeError):
    """A game ADAS input was requested (never allowed, §0)."""


def forbidden(name: str) -> bool:
    n = str(name).lower()
    return n in FORBIDDEN_INPUTS or n.startswith("cruiectrl")


def toggle_key(name: str, target: str) -> str:
    """The E10 record key of a toggle confirmation (§3.7: `timing` toggle.<name>.<target>)."""
    return f"toggle.{name}.{target}"


def _get(o, name, default=None):
    if o is None:
        return default
    if isinstance(o, dict):
        return o.get(name, default)
    return getattr(o, name, default)


def _flag(t, name) -> bool:
    return bool(int(_get(t, name, 0) or 0))


def light_state(t) -> str:
    """§3.7 Lights, observed state from the SDK flags: `low` if light_low; `parking` if light_parking and not
    light_low; `off` otherwise."""
    if _flag(t, "light_low"):
        return "low"
    return "parking" if _flag(t, "light_parking") else "off"


# one pump advances the published seq by 2: shm.Bridge.pump writes seq | 1, then (seq | 1) + 1 from an even
# seq (the seqlock; sim.bridge.SimBridge.pump the same)
_PUMP_STEP = 2


def _seq_ge(a: int, b: int) -> bool:
    """a >= b for uint32 sequence numbers (wrap-around)."""
    return ((int(a) - int(b)) % _U32) < (_U32 >> 1)


@dataclass
class _Pending:                          # a pulsed toggle until its confirmation (or fault)
    name: str
    wanted: object
    target: str
    t_hold: float                        # clock time of the press (read after bridge.press returned)
    T: float                             # press length T_frame,max (s, wall clock)
    start_state: object                  # telemetry state at the press (light: the observed state)
    seq: int | None                      # control seq published by the press; None: not reported
    sim_before: float | None             # simulation time (s) of the last read before the press was applied
    sim_applied: float | None = None     # simulation time (s) of the first read showing it applied
    live_held: float = 0.0               # simulation time since the applied press (s)
    preconditions_ok: bool = True
    s_down: int | None = None            # published seq at the end of the press's update (button still down)
    s_known: int | None = None           # the largest published seq known to carry the button down
    unapplied: bool = False              # released without a read showing it applied: does not count
    frame_press: int | None = None       # frame_counter() right after the press
    trail: list | None = None            # the reads until the applied check was decided (diagnostics)
    why_unapplied: str | None = None


@dataclass
class _Press:                            # the last press of an input, until its release was seen
    t: float
    T: float
    target: str = ""
    seq: int | None = None               # s_press
    stage: int = 0                       # 0 down; 1 an update at >= t + T ran (its pump releases); 2 the
    frame_up: int | None = None          # update after that pump (frame noted); 3 a newer frame was read
    s_due: int | None = None             # published seq at the first read at or after t + T
    logged: bool = False                 # the body.press record was written


_GROUP = {"lblinker": "blinker", "rblinker": "blinker", "engineelect": "engine", "engine": "engine"}


@dataclass
class _Sample:
    name: str
    target: str
    latency: float | None                # simulation time, last read before applied -> confirming read (s)
    clock_s: float                       # clock time press -> confirming update (s)
    live_held: float                     # simulation time since the applied press (s)
    t_hold: float
    applied: bool


class Body:
    """§3.7 Body. `latency`: E10 windows per (name, target): keys (name, target), "toggle.<name>.<target>"
    (ident.load_toggle_latency()) or "<name>.<target>"; values seconds of paused_simulation_time, or a record
    {"max_s", "n"} used only at n >= 59 (see the module docstring); a key without an entry has no window
    (bootstrap). Keyword extensions: `log` (EventLog-like `.emit(kind, state, **data)`) for the
    `timing` records; `frame` (the runner's E11 T_frame,max source, `.T_frame_max`); `t_frame_max` (a fixed
    value, tests)."""

    def __init__(self, bridge, clock, latency: Mapping[str | tuple[str, str], ToggleLatency | float] | None, *,
                 log=None, frame=None, t_frame_max: float | None = None) -> None:
        self.bridge = bridge
        self.clock = clock
        self.log = log
        self.latency: dict[tuple[str, str], float] = {}
        self.set_windows(latency, _initial=True)
        self._fixed_T = None if t_frame_max is None else float(t_frame_max)
        self._frame_src = frame
        self._own_tracker = None
        if frame is None and t_frame_max is None:
            try:
                from . import ident
                self._own_tracker = ident.FrameMaxTracker()     # E11, seeded by frame.json
            except Exception:
                self._own_tracker = None
        self._pending: dict[str, _Pending] = {}
        self._presses: dict[str, _Press] = {}
        self._watch: dict[str, object] = {}     # confirmed toggles watched for a double toggle (OF29)
        self.of29: list[dict] = []              # OF29 counter-examples seen
        self._faults: dict[str, BodyFault] = {}
        self.samples: list[_Sample] = []
        self.last_cmd: BodyCommand | None = None
        self.last_t: float | None = None
        self._lights_skipped = False
        self._no_T_logged = False

    def set_windows(self, latency: Mapping[str | tuple[str, str], ToggleLatency | float] | None, *,
                    _initial: bool = False) -> None:
        """Replace the E10 confirmation windows (same key forms as the constructor). The runner calls it after
        each knowledge write (e.g. with ident.load_toggle_latency()), so a key that just reached n >= 59 is a
        window at once; a pending toggle uses its key's new window from the next update on (still counted
        from its applied press)."""
        self.latency, dropped = self._windows(latency or {})
        if not _initial:
            self._emit("body", what="windows_set", keys=sorted(f"{n}.{t}" for n, t in self.latency))
        if dropped:
            self._emit("open_fact", "body", what="toggle_latency_keys", keys=sorted(map(str, dropped)),
                       note=f"latency entries without a (name, target) key or with n < {N_WINDOW} samples are no "
                            "window (§3.7 Loaders: per (input, target), n >= 59)")

    # ------------------------------------------------------------------ public
    def faults(self) -> tuple[BodyFault, ...]:
        return tuple(self._faults.values())

    def clear(self, name: str) -> None:
        """Mission only: unlatch `name`; a toggle of that name still pending is dropped as well, so the next
        update pulses it afresh (once its last press was released and seen)."""
        self._faults.pop(name, None)
        self._pending.pop(name, None)

    def held(self, t: float | None = None) -> tuple[str, ...]:
        """The buttons still down after a pump at clock time `t` (default now): the bridge releases a press at
        its first pump at least T_frame,max after it."""
        now = float(self.clock.now()) if t is None else float(t)
        return tuple(n for n, p in self._presses.items() if p.stage < 2 and now < p.t + p.T)

    def pending(self) -> tuple[str, ...]:
        """The toggles pulsed and not yet confirmed (or latched)."""
        return tuple(self._pending)

    def t_frame_max(self) -> float | None:
        """The press length: the E11 T_frame,max (s)."""
        if self._fixed_T is not None:
            return self._fixed_T
        src = self._frame_src if self._frame_src is not None else self._own_tracker
        v = getattr(src, "T_frame_max", None) if src is not None else None
        return None if v is None else float(v)

    def observe(self, t=None) -> None:
        """Read-only step for the read at the start of a tick, before any input send: the applied check of
        the pending presses (rd13; see the module docstring). Non-blocking; presses nothing."""
        now = float(t) if t is not None else float(self.clock.now())
        tel = self.bridge.read()
        self._on_read(now, tel)

    def update(self, t, cmd: BodyCommand, *, press: bool = True) -> None:
        """One non-blocking step (see the module docstring). `t` is the caller's clock time of this update.
        `press` False: no new pulse starts at this update (confirmations and latches still run); the executor
        uses it to press only where the next tick's first read comes at least T_frame,max later."""
        now = float(t) if t is not None else float(self.clock.now())
        tel = self.bridge.read()
        frame = self._frame(tel)
        if self._own_tracker is not None and frame is not None:
            try:
                self._own_tracker.update(int(frame), now, _get(tel, "write_tick_ms"))
            except Exception:
                pass
        pre = self._live(tel)
        sim = self._sim_s(tel)
        self._on_read(now, tel)
        self.last_cmd, self.last_t = cmd, now
        self._advance_presses(now, frame)
        self._check_watch(tel)
        wants = self._wanted(tel, cmd)
        # toggles no longer wanted (the command changed back) are dropped without a sample; the bridge
        # releases a press on its own
        for name in list(self._pending):
            if name not in wants:
                self._pending.pop(name, None)
        for name, (wanted, seen, confirmed, start_state, target) in wants.items():
            p = self._pending.get(name)
            if p is None:
                if confirmed or name in self._faults or not press or not pre:
                    continue                      # nothing to do, latched (no re-pulse until clear), later, or
                    #                               not a LIVE tick (an attempt that could not count)
                pr = self._presses.get(name)
                if pr is not None and pr.stage < 3:
                    continue                      # the last press is not yet released and seen
                self._pulse(name, wanted, target, start_state, sim, pre)
                continue
            if not pre:
                p.preconditions_ok = False
            if p.sim_applied is not None and sim is not None:
                p.live_held = max(sim - p.sim_applied, 0.0)
            if confirmed:
                self._pending.pop(name, None)
                self._sample(p, now, sim)
                self._confirmed(p, tel)
                continue
            lim = self.latency.get((name, p.target))
            if lim is not None and p.sim_applied is not None and p.live_held > lim:
                self._pending.pop(name, None)
                ok = bool(p.preconditions_ok) and not p.unapplied
                self._faults[name] = BodyFault(name, p.wanted, seen, p.t_hold, p.live_held, ok)
                self._emit("body.fault", "body", name=name, target=p.target, wanted=p.wanted, seen=seen,
                           t_hold=p.t_hold, live_held=p.live_held, window_s=lim, preconditions_ok=ok,
                           s_press=p.seq, frame_press=p.frame_press, trail=p.trail)
        # the presses of this update are down in every block published so far (all before t_press + T)
        s_end = None
        for p in self._pending.values():
            if p.s_down is None and p.seq is not None:
                s_end = self._published_seq() if s_end is None else s_end
                p.s_down = p.s_known = s_end

    def release_all(self) -> None:
        """Drop every pending toggle (the driving task ends); presses are released by the bridge itself;
        latched faults stay."""
        self._pending.clear()

    # ------------------------------------------------------------------ internals
    def _pulse(self, name, wanted, target, start_state, sim, pre) -> None:
        if forbidden(name):
            raise ForbiddenInput(f"{name}: game ADAS inputs are never used (architecture.md §0)")
        T = self.t_frame_max()
        if T is None or not math.isfinite(T) or T <= 0.0:
            if not self._no_T_logged:
                self._emit("open_fact", "body", what="no_T_frame_max", name=name,
                           note="no T_frame,max (E11): toggles are not pulsed (§3.7: the only press length)")
                self._no_T_logged = True
            return
        self.bridge.press(name, T)
        t_p = float(self.clock.now())                 # at or after the bridge's own press time
        s_press = self._published_seq()               # rd13: the seq the press's pump published
        self._presses[name] = _Press(t_p, T, target, s_press)
        self._pending[name] = _Pending(name, wanted, target, t_p, T, start_state, s_press, sim,
                                       preconditions_ok=bool(pre), frame_press=self._frame(None), trail=[])
        g = _GROUP.get(name, name)                    # a new press of the group ends its double-toggle watches
        for n in [n for n in self._watch if _GROUP.get(n, n) == g]:
            self._watch.pop(n, None)

    def _advance_presses(self, now: float, frame) -> None:
        """One stage per update (see the module docstring): released by the runner's pump after an update at
        or after t + T, seen by a frame read after the update that follows that pump."""
        for pr in self._presses.values():
            if pr.stage == 2:
                if frame is None or pr.frame_up is None or int(frame) > pr.frame_up:
                    pr.stage = 3
            elif pr.stage == 1:
                pr.stage, pr.frame_up = 2, (int(frame) if frame is not None else None)
            elif pr.stage == 0 and now >= pr.t + pr.T:
                pr.stage = 1

    def _windows(self, latency: dict) -> tuple[dict, list]:
        out, dropped = {}, []
        for k, v in dict(latency).items():
            if isinstance(k, tuple) and len(k) == 2:
                key = (str(k[0]), str(k[1]))
            elif isinstance(k, str) and "." in k:
                n, tg = k.rsplit(".", 1)
                key = (n[len("toggle."):] if n.startswith("toggle.") else n, tg)
            else:
                dropped.append(k)
                continue
            if hasattr(v, "get"):
                n_s, mx = v.get("n"), v.get("max_s")
                if mx is None or (n_s is not None and int(n_s) < N_WINDOW):
                    dropped.append(k)
                    continue
                v = mx
            if v is None or not math.isfinite(float(v)):
                dropped.append(k)
                continue
            out[key] = float(v)
        return out, dropped

    def _published_seq(self) -> int | None:
        """bridge.published_seq() (§3.1 BridgeLike, rd13); None without the accessor."""
        f = getattr(self.bridge, "published_seq", None)
        try:
            v = f() if callable(f) else None
            return None if v is None else int(v)
        except Exception:
            return None

    def _applied_seq(self) -> int | None:
        """bridge.applied_seq(): the plugin's last_seq_applied (§3.1 BridgeLike, rd13); None without it."""
        f = getattr(self.bridge, "applied_seq", None)
        try:
            v = f() if callable(f) else None
            return None if v is None else int(v)
        except Exception:
            return None

    def _frame(self, tel) -> int | None:
        """bridge.frame_counter() (§3.1), else the telemetry `frame` field (a test double)."""
        f = getattr(self.bridge, "frame_counter", None)
        try:
            v = f() if callable(f) else _get(tel, "frame")
            return None if v is None else int(v)
        except Exception:
            return None

    def _on_read(self, now: float, tel) -> None:
        """One read (observe or update): the applied check of pending presses before their release, and the
        press-length bracket once a release is certain."""
        sim = self._sim_s(tel)
        applied = self._applied_seq()
        published = self._published_seq()
        frame = self._frame(tel)
        r = float(self.clock.now())               # the read's own clock time (the caller's t may be earlier)
        for p in self._pending.values():
            if p.sim_applied is not None or p.unapplied or p.seq is None or applied is None:
                continue                          # without the seq accessors: no applied press, no window
            # before the release: earlier than t_press + T_frame,max (no pump can have released it), or at
            # most one pump since the end of the press's update (the runner's publish closing that tick, P6-B4)
            pumps = None if (published is None or p.s_down is None) else ((int(published) - int(p.s_down)) % _U32)
            before = r < p.t_hold + p.T or pumps is None or pumps <= _PUMP_STEP
            if p.trail is not None:               # diagnostics: every read until the check is decided
                p.trail.append({"dt_s": r - p.t_hold, "published": published, "applied": applied, "frame": frame,
                                "sim_s": sim, "before_release": bool(before)})
            if before and published is not None:
                p.s_known = published             # every block published so far carries the button down
            # applied: at a read before the release, applied_seq >= s_press; after it, the plugin's latest
            # block is one known to carry the button (s_press <= applied_seq <= s_known): a frame applied it
            down_block = (p.s_known is not None and _seq_ge(applied, p.seq) and _seq_ge(p.s_known, applied))
            if _seq_ge(applied, p.seq) and (before or down_block):
                p.sim_applied = sim
            elif before:
                if sim is not None:
                    p.sim_before = sim            # the last read before the press was applied
            else:
                p.unapplied = True                # pumps since the press may include the release: not counted
                p.preconditions_ok = False
                p.why_unapplied = (f"no read before the release saw applied_seq >= s_press {p.seq}: at "
                                   f"{r - p.t_hold:.4f} s after the press (>= T_frame,max {p.T:.4f} s), "
                                   f"{pumps // _PUMP_STEP} pumps since the press's update, applied_seq {applied} "
                                   f"(> the last block known down, {p.s_known})")
        for name, pr in self._presses.items():
            if pr.logged:
                continue
            if pr.s_due is None:
                if r >= pr.t + pr.T:
                    pr.s_due = published if published is not None else -1
                continue
            if published is None or pr.s_due < 0 or published != pr.s_due:
                # a pump after a read at or after t + T: the release has happened by now
                pr.logged = True
                self._emit("body.press", "body", name=name, target=pr.target, t_press=pr.t, T_press=pr.T,
                           length_min_s=pr.T, length_max_s=r - pr.t, s_press=pr.seq)

    def _state_of(self, name: str, tel):
        if name in ("lblinker", "rblinker"):
            return (_flag(tel, "lblinker"), _flag(tel, "rblinker"))
        if name == "flasher4way":
            return _flag(tel, "hazard")
        if name == "parkingbrake":
            return _flag(tel, "parking_brake")
        if name in ("engineelect", "engine"):
            return (_flag(tel, "engine_enabled"), _flag(tel, "electric_enabled"))
        return light_state(tel)

    def _confirmed(self, p: _Pending, tel) -> None:
        """OF29 checks at a confirmation: a light step must move the cycle by exactly one state; the confirmed
        state is watched until the press's release was seen."""
        if p.name == "light":
            seen = light_state(tel)
            if seen != LIGHT_NEXT.get(str(p.start_state), seen):
                self._of29(p.name, p.target, why=f"one light pulse moved the cycle {p.start_state} -> {seen}")
        pr = self._presses.get(p.name)
        if pr is not None and pr.stage < 3:
            self._watch[p.name] = self._state_of(p.name, tel)

    def _check_watch(self, tel) -> None:
        for name, st in list(self._watch.items()):
            pr = self._presses.get(name)
            if pr is None or pr.stage >= 3:
                self._watch.pop(name, None)
                continue
            now_st = self._state_of(name, tel)
            if now_st != st:
                self._watch.pop(name, None)
                self._of29(name, pr.target, why=f"confirmed state {st} turned back to {now_st} before the "
                                                 "press's release was seen")

    def _of29(self, name: str, target: str, why: str) -> None:
        rec = {"name": name, "target": target, "why": why}
        self.of29.append(rec)
        self._emit("open_fact", "body", what="OF29_double_toggle", of="OF29", **rec,
                   note="counter-example: one pulse toggled twice (§3.7, OF29)")

    @staticmethod
    def _sim_s(tel) -> float | None:
        """The game's simulation time that stops while paused (SDK paused_simulation_time), s."""
        v = _get(tel, "paused_simulation_time_us")
        try:
            return None if v is None else float(v) / 1e6
        except (TypeError, ValueError):
            return None

    def _sample(self, p: _Pending, now: float, sim) -> None:
        lat = (float(sim) - p.sim_before) if (sim is not None and p.sim_before is not None) else None
        applied = p.sim_applied is not None
        s = _Sample(p.name, p.target, lat, now - p.t_hold, p.live_held, p.t_hold, applied)
        self.samples.append(s)
        # a sample is a valid upper bound when the read before the applied press is known, or when the bridge
        # was enabled and the game live throughout (then the press was applied at its first frame). A 0 s
        # sample is kept: it is what a telemetry without a running paused_simulation_time gives (the sim)
        fold = lat is not None and lat >= 0.0 and (applied or p.preconditions_ok)
        self._emit("timing", "body", key=toggle_key(p.name, p.target), dt=lat, fold=bool(fold),
                   what="toggle_confirm", unit="s (game simulation time, stops while paused)", name=p.name,
                   target=p.target, wanted=p.wanted, clock_s=s.clock_s, applied=applied, t_hold=p.t_hold,
                   T_press=p.T, bootstrap=(p.name, p.target) not in self.latency, s_press=p.seq,
                   frame_press=p.frame_press, trail=p.trail, why_unapplied=p.why_unapplied)

    def _live(self, tel) -> bool:
        """Preconditions of this tick: plugin alive, simulation running, bridge enabled."""
        try:
            alive = bool(self.bridge.alive(tel))
        except Exception:
            alive = False
        return alive and not _flag(tel, "paused") and bool(getattr(self.bridge, "enabled", False))

    def _wanted(self, tel, cmd: BodyCommand) -> dict:
        """name -> (wanted, seen, confirmed, start_state, target) for every toggle the command concerns now. A
        pending toggle keeps its entry until confirmed (or until the command no longer asks for it)."""
        out: dict = {}
        pend = self._pending
        lb, rb = _flag(tel, "lblinker"), _flag(tel, "rblinker")
        want_l, want_r = cmd.blinker == "left", cmd.blinker == "right"
        seen_b = "left" if lb and not rb else ("right" if rb and not lb else ("both" if lb and rb else "off"))
        bl = [n for n in ("lblinker", "rblinker") if n in pend]
        if not bl:                                 # one pulse of the pair in flight at a time: a press of one
            if want_l != lb:                       # side acts on the other (the game switches sides), so the
                bl.append("lblinker")              # other is decided only after its confirmation
            if want_r != rb:
                bl.append("rblinker")
            if len(bl) == 2:
                bl = ["lblinker"] if want_l else (["rblinker"] if want_r else bl)   # the press that switches on
        else:
            bl = bl[:1] if len(bl) == 2 else bl
        # a pending toggle is confirmed against its own press's target, also when the command changed since
        # (the next update then pulses towards the new command)
        for n in bl:
            w = want_l if n == "lblinker" else want_r
            tg = pend[n].target if n in pend else ("on" if w else "off")
            out[n] = (cmd.blinker, seen_b, (lb if n == "lblinker" else rb) == (tg == "on"), seen_b, tg)
        hz = _flag(tel, "hazard")
        if "flasher4way" in pend:
            tg = pend["flasher4way"].target
            out["flasher4way"] = (bool(cmd.hazard), hz, hz == (tg == "on"), hz, tg)
        elif bool(cmd.hazard) != hz:
            out["flasher4way"] = (bool(cmd.hazard), hz, False, hz, "on" if cmd.hazard else "off")
        pb = _flag(tel, "parking_brake")
        if "parkingbrake" in pend:
            tg = pend["parkingbrake"].target
            out["parkingbrake"] = (bool(cmd.parking_brake), pb, pb == (tg == "on"), pb, tg)
        elif bool(cmd.parking_brake) != pb:
            out["parkingbrake"] = (bool(cmd.parking_brake), pb, False, pb, "on" if cmd.parking_brake else "off")
        eng, el = _flag(tel, "engine_enabled"), _flag(tel, "electric_enabled")
        if "engine" in pend:
            out["engine"] = (True, eng, eng, eng, "on")
        elif "engineelect" in pend:
            h = pend["engineelect"]
            ok = (el if h.wanted == "electric" else (not eng))
            out["engineelect"] = (h.wanted, (eng, el), ok, h.start_state, h.target)
        elif bool(cmd.engine) != eng:
            if cmd.engine and not el:
                out["engineelect"] = ("electric", (eng, el), el, (eng, el), "electric")
            elif cmd.engine:
                out["engine"] = (True, eng, eng, eng, "on")
            else:
                out["engineelect"] = (False, (eng, el), not eng, (eng, el), "off")
        # §3.7 Lights: one step of the cycle per pulse, confirmed by any change of the observed state
        lp = light_state(tel)
        if not _flag(tel, "electric_enabled"):
            # no power: lights are not commanded (a step in progress is dropped by update, no sample)
            if lp != cmd.lights and not self._lights_skipped:
                self._emit("body", what="lights_skipped", wanted=cmd.lights, seen=lp,
                           why="electric_enabled false")
            self._lights_skipped = True
            return out
        self._lights_skipped = False
        h = pend.get("light")
        if h is not None:
            out["light"] = (h.wanted, lp, lp != h.start_state, h.start_state, h.target)
        elif cmd.lights != lp:
            out["light"] = (cmd.lights, lp, False, lp, LIGHT_NEXT[lp])
        return out

    def _emit(self, kind: str, state: str = "body", **data) -> None:
        if self.log is None:
            return
        try:
            self.log.emit(kind, state, **data)
        except Exception:
            pass
