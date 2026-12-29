"""Mission runner: the one unattended entry point (docs/architecture.md §2.2, §7 P12).

    python -m ets2bot.run [--max-hours H] [--no-drive | --drive]   # run.main() -> MissionRunner.live(...).run()

One process, one thread, one tick loop (§2.1, §2.2):

    obs = estimator.update()                         # P7, every tick
    bridge.enabled = bridge.axes_enabled = (state != S_HANDS_OFF)
    machine.step(obs)                                # P8 table -> the active P9a / P9b skill
    bridge.enabled = bridge.axes_enabled = (state != S_HANDS_OFF)   # the state entered this tick
    bridge.pump()                                    # the runner's one publish per tick
    clock.sleep_until(next tick)                     # period dt (§2.3.3)
    ...
    finally: bridge.stop()                           # release_all, enabled = False, pump

Input path (§2.2 "Input path: one owner"): this module is the only writer of `bridge.enabled` and
`bridge.axes_enabled`, and the only caller of `bridge.pump()` outside the bridge itself. The flags are
written before `machine.step` (as §2.2) and again after it, so the tick on which the machine enters
S_HANDS_OFF already publishes them off (reported refinement of §2.2).

Stop sources, OR-ed into `Observation.stop_requested` (the table's STOP_REQUESTED preemption -> S_SAFE_STOP):
  * the graceful-stop file (default `observe.STOP_FILE` = data/STOP, read at call time; a stale one is
    removed at start-up, as the old runner did);
  * `--max-hours H` elapsed on the run's clock (an operator input; no default: unlimited);
  * Ctrl+C once (a second Ctrl+C raises KeyboardInterrupt: `finally: bridge.stop()`).

Never exit while moving: the machine only finishes through S_SAFE_STOP -> END. If it finishes while the
game is LIVE and the rig is not at the E5 standstill (`ident.load_standstill`, §5 E5), a new machine starts
in S_SAFE_STOP. Exit is allowed when the game is not running or not LIVE (paused: the rig cannot move).
An exception escaping `estimator.update` / `machine.step` (skills' own exceptions are the machine's
software-fault rows) is a software fault too: logged, and answered once with a new machine in
`S_SAFE_STOP(software_fault)` (table.SOFTWARE_FAULT_STOP, P8's state for it); a second one, or one while in
S_SAFE_STOP, ends the run through `finally`.

Focus guard: `FocusGuardedScreen` wraps `ctx.screen`; `click`, `key` and any `wake` raise
`screens.NotFocused` unless the game is the foreground window, on top of the guards of RealScreen and
winput._send (flow note: an injected key once reached another window). Bridge inputs are not focus-gated
(§2.2: the flags are on in every state but S_HANDS_OFF).

No-drive form (`DRIVE_READY` False until P4's road search lands; `--drive` overrides): the driving skills
(`DRIVING_SKILLS`: drive_leg, enter_area, exit_area, recover, ident_live) are replaced by `RefusedDrive`, which
logs "refused to drive: search not ready (P4)" (an `error` record, kind `refuse_drive`) and requests the
stop -> S_SAFE_STOP (PARK_HOLD, release_all, pause) -> END. plan_trip (no input, seconds per planning tick)
runs only with the parking brake observed on (`PlanGate`); otherwise it is refused the same way.

OCR text: every screen classification change, and every new text on an UNKNOWN_SCREEN read, is logged
with its OCR lines (`obs_change`, facet `screen.ocr`), so misclassifications can be checked from the log.

Toggle pre-flight (`--preflight`, §6.4 step 0, §5 E10, OF29): `Preflight` takes the machine's place in the
same loop (boot to LIVE, check v = 0 and parking brake, then pulse every Body toggle key through Body until it
holds n >= 59 samples, parking brake last), folds each sample into knowledge ui_timing
(toggle.<input>.<target>), then S_SAFE_STOP; see the class docstring.

Foreground: the live runner brings the game window to the foreground once at start (`screen.focus_game`: a
window-manager call, no input injected); every input is still focus-guarded.

Start-up refusals (logged, exit code 2, inputs never enabled, nothing pumped):
  * a provisional driving model: longitudinal, steering or kinematic (§6.4 step 0, §7 "the live run refuses
    to drive on provisional models", §5 "a run refuses to start driving if a required file is missing");
  * `ctx.trip.ready` False (E9 fuel model missing, §2.7 never-dry guarantee);
  * no usable map;
  * the game window exists but the bridge is not alive: plugin never loaded, protocol version mismatch,
    SDK inactive or stale heartbeat. Without a game window the run starts (S_BOOT launches the game,
    F-BOOT) and these checks run when the window first appears (`deferred`);
  * the bridge is alive but the ETS2LA plugin is not loaded (no traffic perception, §2.5);
  * `--ident <E>`: no live experiment implementation is registered (§5 S_IDENT);
  * no E7 tractor box for the current truck (§6.4 step 0, §5 E7): `ident.load_tractor_box(truck_id, chassis)`
    is missing or returns None, or the chassis is unknown (chassis: data/ident/rig_snapshot.json
    `game_defs.chassis_matched` when it names exactly one chassis for this truck id). Checked with the bridge
    (at start, or when the window first appears). In the no-drive form it is logged as a reason the run would
    refuse to drive (an `error` record, kind `startup_drive`), not a start refusal: that run cannot drive;
  * the heartbeat check fails at start-up (§4.1 T_hb): dt + T_frame,max >= T_hb;
  * rd28 (§6.4 step 0): the steering model's a_y,valid band table is empty (`routing.ay_bands(steer) == ()`)
    or malformed (`routing.ay_table` raises ValueError); a provisional E3 is its own reason.

rd36 gate (§2.3.6 "Measured costs, the overhead, and the gate"): every driving skill is wrapped in `E11Gate`.
Once a road drive has its rig and rule (b)'s dt_r (the drive's ReplanTiming: the E11 start-up benchmark at
standstill, then online growth), `MissionRunner.e11_check` requires, at v_truck_max and u = u_lim on the
largest e_map of the route's spans: e_int measured at that dt_r (else: re-measure with
scripts/measure_e_int.py --dt-r), e_q + e_drift + max(e_map, r/2) < e_max at dt_r (`lane_band`, from the
identified models), and dt_r + T_frame,max < T_hb. A failure refuses the run (`refuse_drive`: stop request ->
S_SAFE_STOP at the drive's start-up standstill); no slower cap is traded for it. Each evaluation is a `timing`
record `runner.e11_gate`. dt_r, t_over and budget_rows themselves are the executor's ReplanTiming (P6).
rd49 (§2.3.6 "Outside C"): rule (b)'s dt_r is the smallest multiple of dt whose p99(t_over + minimum search)
fits in every case of T_near's definition, so the dt_r the gate reads already covers the worst of E11's three
problems (P6: in C with no move at v_truck_max, a committed R79 move at v_truck_max, a move-off with C beyond
the horizon; per case per multiple, then online over every replan in motion). The gate itself is unchanged:
a dt_r above the lane-band bound refuses the run. Its record carries the timing's own summary
(`ReplanTiming.report()`, P6: p99 bin per case at the k in use, the binding case, the p99 of t_over, the
at-rest count; absent on a timing without it), and a refusal names the binding case. A replan whose root is
at rest under PARK_HOLD has no deadline and is no rule (b) sample (P6's predicate); it runs through the rd44
gate below.
rd67 (§2.3.6 "AllowedArea's extent per replan", memory guard): the same gate checks the capped raster at
start-up. half_cap = `Drive.area_half_cap()` (P6) is known before any replan; its raster, ceil(2 half_cap /
r)^2 cells at P2's 86 B each (r = `Drive.area_cell()`), must fit in the physical memory available now, by P2's
own check (`lanegraph._area_size`). A failure refuses the run as an over-bound dt_r does; the record carries
the terms (key "area_cap"). At run time P2's guard alone refuses an area (no_plan, `area.too_large`).

rd44 gate (§2.2 "Long computation and the heartbeat"): every blocking call outside the control budget runs
through `ctx.run_blocking(fn, *args, **kw)` (`MissionRunner.run_blocking`): plan_trip / plan_route (P9b), the
executor's start-up work at a standstill (P6: rig init, first lane DP and area, benchmark, first solve; rd49:
every replan whose root is at rest under PARK_HOLD, one call per such replan, a Body press deferring it one
tick), an OCR
read (P7), a UI wait (P9a). It lets every pending press reach its release and pumps it, then requires no button
held, the throttle axis 0 and telemetry showing the parking brake on or the game paused; otherwise `InputsHeld`
(a software fault: every caller runs on PARK_HOLD). During the call the heartbeat goes stale with nothing held,
so the plugin's release changes nothing; the next tick pumps as usual. A T_hb violation with an input held then
means a call bypassed the gate: a defect (`error` record, check "T_hb"). No pump thread, no steps.

Context extensions set here (attributes on the §3.8 Context, like `ctx.estimator`):
  * `ctx.estimator` (the run's StateEstimator), `ctx.e8` (the run's `ident.OnlineE8`, found by
    TripPlanner.attach, fed by P9b, §2.7);
  * `ctx.run_blocking` (the rd44 gate above); a context without it (package tests without the runner) has its
    callers call fn directly;
  * `ctx.tick_ms` (live only, `build_live_context`): `shm.tick_ms`, GetTickCount64, the clock the plugin
    stamps `write_tick_ms` with at each frame end; shm.Bridge has no `tick_ms` attribute, so
    `world.bridge_tick_ms(ctx.bridge)` finds none live and the estimators take this one (P6 passes it to the
    WorldEstimator). The sim has none: `world.bridge_tick_ms` finds SimBridge.world.tick_ms. RealClock and
    shm.Bridge both stay on time.monotonic (run_blocking's release wait relies on it);
  * `ctx.tractor_box` (the E7 TractorBox) and `ctx.rig_dims` = {"tractor_front": box.front, "tractor_rear":
    box.rear, "tractor_w": 2*box.half_width_body, "mirror_half": box.half_width, "mirror_rear":
    box.mirror_rear, "mirror_front": box.mirror_front, "source": ...}, the `dims` that
    `rig.geometry_from_telemetry(t, cfg, dims)` takes (§3.2 load_tractor_box note; rd15: the mirrors'
    fore-aft extent in m ahead of the rear axle, over which the outer outline is mirror_half wide). A box
    without mirror pieces (mirror_rear / mirror_front None, half_width == half_width_body) passes neither
    key: rig then widens the tractor to mirror_half over its whole length, which for such a box
    (half_width == half_width_body) is the body outline, the same statement. Its readers:
    world.WorldEstimator (P5, `rig_dims=ctx.rig_dims`, built by executor.Drive and drive_skills) and
    observe.StateEstimator (P7, `_tractor_dims`, the keys in its `_DIMS_KEYS`);
  * `ctx.persist_range`: True only when `ctx.traffic` is the live `ets2la_mem.ETS2LA` reader; the value a
    `world.WorldEstimator(..., persist_range=...)` must take (OF8: only live ETS2LA data may raise the stored
    rear-range bound in data/ident/traffic_range.json; the sim never). The estimators are built inside
    executor.Drive and drive_skills, which read it (reported: they do not yet).

Constants (no tuned values):
  * dt = actions.decision_step(executor.T_LOOP, steering.delay): §4.1 "dt" (R) from §4.1 "T_loop" (M) and
    the identified E1 delay t_d (I); the executor's own decision step, so one mission tick = one executor tick.
  * HEARTBEAT_LIVE_MS = 600 = T_hb: §4.1 "plugin heartbeat timeout T_hb" (a plugin constant, plugin/src/bridge.cpp
    read_control; OF26). Heartbeat check (§4.1 T_hb, §2.2 "Long ticks"): the longest wall-clock interval
    between two pump() calls while any input is held, plus T_frame,max (the plugin checks once per frame),
    must stay below T_hb. T_frame,max is `ident.FrameMaxTracker` (E11 running maximum seeded by frame.json),
    fed per frame by the runner's `FramePoller` thread on the live bridge (rd13, §3.7 "What feeds it"; never
    by the tick; in the sim and in tests no poller runs, so it stays the frame.json seed). At start-up the runner's own pump interval dt is checked (a refusal);
    online every runner pump-to-pump interval is checked: with an input held during it (the bridge's
    published state at the previous runner pump, or its bot-side state before this pump) a violation is an
    `error` record (check "T_hb"); with nothing held (PARK_HOLD is a game toggle, §2.2) a long interval is a
    `timing` record, level "info". The running maximum of held intervals is a `timing` record (E11). Pumps
    from inside the bridge (set_axes/press/hold) only shorten the true heartbeat gap, so the runner's
    interval is an upper bound. Nothing is tuned.
  * 3600 s per hour (P).
"""
from __future__ import annotations

import dataclasses
import math
import os
import signal
import threading
import time
import traceback
from typing import Callable

from . import observe as O
from . import table as T
from .screens import NotFocused

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
RUN_LOG = os.path.join(ROOT, "data", "run.log")      # the old runner's text log (run.LOG)
HANDS_OFF = "S_HANDS_OFF"
SAFE_STOP = "S_SAFE_STOP"
# §4.1 "plugin heartbeat timeout T_hb" (a plugin constant, plugin/src/bridge.cpp read_control(); OF26):
# heartbeat older than 600 ms -> every input released (§2.2 "Long ticks")
HEARTBEAT_LIVE_MS = 600
T_HB = HEARTBEAT_LIVE_MS / 1e3                      # s (unit conversion, P)
RIG_SNAPSHOT = os.path.join(ROOT, "data", "ident", "rig_snapshot.json")   # E7 chassis match (M, snapshot_rig.py)
_DEFAULT = object()
S_PER_H = 3600.0                                     # P

EXIT_OK, EXIT_ERROR, EXIT_REFUSED = 0, 1, 2

# Refuse to drive (§2.2 / §5 "a run refuses to start driving"): P4's road search is being rewritten
# (decision), so the live run is built "no-drive" until it lands: the skills that move the rig
# through executor.Drive are replaced by RefusedDrive, which logs the reason and requests the stop
# (S_SAFE_STOP: PARK_HOLD, release_all, pause). `python -m ets2bot.run --drive` overrides it.
DRIVE_READY = False
NOT_READY_WHY = "search not ready (P4)"
# table skill names (base, before "(") whose skills drive the rig through executor.Drive (P9b)
DRIVING_SKILLS = ("drive_leg", "enter_area", "exit_area", "recover", "ident_live")

__all__ = ["MissionRunner", "FocusGuardedScreen", "FramePoller", "live_bridge", "RefusedDrive", "PlanGate", "StartupRefused", "InputsHeld", "build_live_context",
           "Preflight", "preflight_series", "toggle_windows", "rd9_sample", "conformant_samples", "press_ok",
           "MIRROR_EXTENT", "E11Gate", "ay_reasons", "lane_band", "lane_band_bound", "timing_report", "area_cap_check",
           "live_traffic", "DRIVE_READY", "NOT_READY_WHY", "RUN_LOG",
           "EXIT_OK", "EXIT_ERROR", "EXIT_REFUSED"]


class StartupRefused(RuntimeError):
    """The live context could not be built (e.g. the map failed to load)."""


class InputsHeld(RuntimeError):
    """rd44: a blocking call (`ctx.run_blocking`) asked to start while a button is held, the throttle axis is not
    0, or telemetry shows neither the parking brake on nor the game paused. A software fault: every caller runs
    on PARK_HOLD (§2.2 "Long computation and the heartbeat")."""


# ===================================================================================== focus guard
class FocusGuardedScreen:
    """`ScreenLike` wrapper: no input unless the game window is the foreground window.

    `click`, `key` and `wake` (when the wrapped screen has one) check `focused()` first and raise
    `screens.NotFocused` (the UI skills catch it and wait). `read`, `window_exists`, `focused` and
    `launch` (starting the game process is no input to a window) pass through; every other attribute is
    the wrapped screen's. `refused` counts the inputs this wrapper stopped."""

    _GUARDED = ("wake",)

    def __init__(self, screen) -> None:
        self.inner = screen
        self.refused = 0

    def _check(self, what: str) -> None:
        if not self.inner.focused():
            self.refused += 1
            raise NotFocused(f"runner focus guard: the game is not the foreground window; not sending {what}")

    def window_exists(self) -> bool:
        return self.inner.window_exists()

    def focused(self) -> bool:
        return self.inner.focused()

    def read(self):
        return self.inner.read()

    def click(self, x: float, y: float, hold: float | None = None) -> None:
        """`hold` (a caller's UI down time, screens.RealScreen.t_frame_max) passed through when given."""
        self._check(f"click ({float(x):.0f},{float(y):.0f})")
        if hold is None:
            self.inner.click(x, y)
        else:
            self.inner.click(x, y, hold=hold)

    def key(self, name: str, hold: float | None = None) -> None:
        """`hold` passed through when given (RealScreen.key: held past max(T_frame,max, hold))."""
        self._check(f"key {name!r}")
        if hold is None:
            self.inner.key(name)
        else:
            self.inner.key(name, hold=hold)

    def launch(self) -> None:
        self.inner.launch()

    def __getattr__(self, name: str):
        val = getattr(self.inner, name)            # AttributeError when the inner screen has none
        if name in self._GUARDED and callable(val):
            def guarded(*a, **k):
                self._check(name)
                return val(*a, **k)
            return guarded
        return val


# ===================================================================================== live context
def build_live_context(log_path: str | None = None, frame=None):
    """The §2.2 Context on the real game. Raises StartupRefused when the map cannot be loaded. `frame`: the
    runner's E11 T_frame,max tracker, Body's press length (Body's own tracker when None)."""
    from .. import ident
    from ..body import Body
    from ..clock import RealClock
    from ..contracts import Context
    from ..ets2la_mem import ETS2LA
    from ..eventlog import EventLog
    from ..knowledge import Knowledge
    from ..shm import Bridge, tick_ms
    from ..speedlimits import SpeedLimits
    from ..tripplan import TripPlanner
    from .screens import RealScreen
    bridge, clock = Bridge(), RealClock()
    try:
        from .. import navigate
        md = navigate.mapdata()
    except Exception as e:
        raise StartupRefused(f"map: navigate.mapdata() failed: {e!r}") from e

    def game_time():
        return int(bridge.read().game_time)
    log = EventLog(clock, path=log_path, game_time=game_time)
    knowledge = Knowledge()
    ctx = Context(bridge=bridge, traffic=ETS2LA(keep_open=True), screen=RealScreen(), clock=clock, md=md,
                  models=(ident.load_longitudinal(), ident.load_steering()), knowledge=knowledge, log=log,
                  limits=SpeedLimits(knowledge=knowledge), trip=TripPlanner(),
                  body=Body(bridge, clock, toggle_windows(knowledge), log=log, frame=frame))
    ctx.tick_ms = tick_ms           # the clock of the telemetry's write_tick_ms (shm.tick_ms, GetTickCount64)
    return ctx


def snapshot_chassis(truck_id: str, path: str | None = None) -> tuple[str | None, str]:
    """(chassis, why) for `truck_id` from data/ident/rig_snapshot.json (scripts/ident/snapshot_rig.py: the
    truck's chassis definitions matched to the telemetry axle masses): the one `game_defs.chassis_matched`
    entry when the snapshot's truck id is this truck and exactly one chassis matched, else None."""
    import json
    p = path or RIG_SNAPSHOT
    try:
        with open(p, encoding="utf-8") as f:
            snap = json.load(f)
    except (OSError, ValueError) as e:
        return None, f"{p} unreadable: {e!r}"
    sid = str((snap.get("truck") or {}).get("id") or "")
    if sid != truck_id:
        return None, f"{p} is for truck {sid!r}, not {truck_id!r}"
    match = list((snap.get("game_defs") or {}).get("chassis_matched") or [])
    if len(match) != 1:
        return None, f"{p} chassis_matched = {match} (exactly one needed)"
    return str(match[0]), f"{p} chassis_matched"


def held_inputs(br) -> list[str]:
    """What the bridge applies after its next publish: nothing unless `enabled`; the buttons held (presses not
    yet expired count) and, with `axes_enabled`, the non-zero axes. Read-only on the bridge's bot-side state
    (shm.Bridge / SimBridge `_held`, `_axes`: no public accessor)."""
    if not bool(getattr(br, "enabled", False)):
        return []
    out = [f"button {k}" for k in sorted(dict(getattr(br, "_held", {}) or {}))]
    if bool(getattr(br, "axes_enabled", False)):
        out += [f"axis {i}" for i, a in enumerate(list(getattr(br, "_axes", []) or [])) if float(a) != 0.0]
    return out


def live_traffic(traffic) -> bool:
    """True only for the real ETS2LA shared-memory reader (`ets2la_mem.ETS2LA`), by its class's module and
    name: sim_session replaces the module's `ETS2LA` name with a factory, so no isinstance on that name."""
    cls = type(traffic)
    return traffic is not None and cls.__module__ == "ets2bot.ets2la_mem" and cls.__name__ == "ETS2LA"


class RefusedDrive:
    """No-drive stand-in for a driving skill (`DRIVING_SKILLS`): sends nothing, logs the refusal and requests
    the stop, so the STOP_REQUESTED preemption takes the machine to S_SAFE_STOP on the next tick."""

    def __init__(self, name: str, runner: "MissionRunner", why: str) -> None:
        self.name, self.runner, self.why = name, runner, why

    def start(self, ctx, obs, goal) -> None:
        self.runner.refuse_drive(self.name, self.why, goal)

    def tick(self, ctx, obs):
        from ..contracts import SkillStatus
        return SkillStatus("running", f"refused to drive ({self.why}): S_SAFE_STOP follows",
                           {"kind": "refused", "preconditions_verified": False})

    def timeout(self, ctx) -> float:
        return math.inf                         # decided by the stop request on the next tick

    def abort(self, ctx) -> None:
        pass


class PlanGate:
    """No-drive wrapper of plan_trip (P9b, sends no input): its planning tick runs seconds without control
    (§2.2 long ticks), allowed only on PARK_HOLD. Without the parking brake observed it refuses like
    RefusedDrive (S_SAFE_STOP sets PARK_HOLD); with it, the real skill plans."""

    def __init__(self, inner, runner: "MissionRunner", why: str) -> None:
        self.inner, self.runner, self.why = inner, runner, why
        self.name = getattr(inner, "name", "plan_trip")
        self.refused = False

    def start(self, ctx, obs, goal) -> None:
        from . import goals as G
        self.refused = obs.sim == "LIVE" and not G.parking_brake(obs)
        if self.refused:
            self.runner.refuse_drive(self.name, f"{self.why}; parking brake not on: no planning tick without "
                                     "PARK_HOLD", goal)
            return
        self.inner.start(ctx, obs, goal)

    def tick(self, ctx, obs):
        from ..contracts import SkillStatus
        if self.refused:
            return SkillStatus("running", "refused (no PARK_HOLD): S_SAFE_STOP follows",
                               {"kind": "refused", "preconditions_verified": False})
        return self.inner.tick(ctx, obs)

    def timeout(self, ctx) -> float:
        return math.inf if self.refused else self.inner.timeout(ctx)

    def abort(self, ctx) -> None:
        if not self.refused:
            self.inner.abort(ctx)

    def __getattr__(self, n):
        if n == "inner":
            raise AttributeError(n)
        return getattr(self.inner, n)


# ===================================================================================== rd28 / rd36 gates
def ay_reasons(steer) -> list[str]:
    """rd28 (§6.4 step 0, §2.3.1 "No table, no live run"): the a_y,valid band table C5 evaluates,
    `routing.ay_bands(steer)`, must be non-empty, and an `ay_table` ValueError (a malformed table) fails the
    check. A provisional E3 is its own reason (`kinematic_provisional`, which ay_bands also answers with ())."""
    from .. import routing
    try:
        bands = routing.ay_bands(steer)
    except ValueError as e:
        return [f"model: the a_y,valid band table is malformed (routing.ay_table: {e}; §6.4 step 0, rd28)"]
    if bands == ():
        return ["model: the a_y,valid band table is empty (routing.ay_bands(steer) == (): no verified C5 bound; "
                "§6.4 step 0, rd28)"]
    return []


def lane_band(steer, geom, e_map: float, dt_r: float, *, t_d: float, online=None, cell: float | None = None,
              v: float | None = None, e_int: bool = True) -> dict:
    """The §2.3.6 "Delay and drift" start-up requirement e_q + e_drift + max(e_map, r/2) < e_max at v (default
    v_truck_max, `executor.LEGAL`: driving at the posted limit is the binding requirement, rd36) and the full
    steering input u = u_lim(v), from the identified models only (the runner computes the rd36 bound from them):
      e_q     = v^2 k(v) u_lim dt_r^3 / (6 L_eff(v)) + e_int(v)        (rd24; e_int = rig.e_int_at(v, dt_r): the
                table must be measured at this dt_r, else ValueError: re-measure, scripts/measure_e_int.py --dt-r)
      e_drift = 1/2 (sigma_ay (+) v^2 h1(v) u_lim T / L_eff(v)) T^2, T = dt_r + t_d, (+) the root sum of squares
      r       = the raster cell (`cell`: the drive's AllowedArea.cell, else lanegraph.raster_cell(W, w));
      e_max   = (W - w) / 2.
    u_lim = actions.u_lim_at(v, steer, online), h1 = actions.h1_at(v, steer) (P1); L_eff(v) None -> geom.L, as
    executor.Drive._inflation. `e_int=False` leaves the e_int term out: a lower bound of the left side, for
    candidate periods whose e_int is not measured (`lane_band_bound(e_int=False)`)."""
    from .. import actions as ACT
    from .. import executor as EX
    from .. import rig as RIG
    from ..lanegraph import W, raster_cell
    av = abs(float(EX.LEGAL.v_truck_max if v is None else v))
    dt_r = float(dt_r)
    k = float(steer.k(av))
    Le = steer.L_eff(av)
    Le = float(Le) if Le is not None else float(geom.L)
    u_lim = float(ACT.u_lim_at(av, steer, online))
    h1 = float(ACT.h1_at(av, steer))
    s_ay = float(getattr(steer, "sigma_ay", 0.0) or 0.0)
    T = dt_r + float(t_d)
    ei = float(RIG.e_int_at(av, dt_r)) if e_int else 0.0
    e_q = av * av * k * u_lim * dt_r ** 3 / (6.0 * Le) + ei
    e_drift = 0.5 * math.hypot(s_ay, av * av * h1 * u_lim * T / Le) * T ** 2
    w = float(geom.w)
    r = float(cell) if cell is not None else float(raster_cell(W, w))
    rep = max(float(e_map), r / 2.0)
    total = e_q + e_drift + rep
    e_max = (float(W) - w) / 2.0
    return {"v": av, "dt_r": dt_r, "u_lim": u_lim, "k": k, "L_eff": Le, "h1": h1, "sigma_ay": s_ay, "T": T,
            "e_int": ei if e_int else None, "e_q": e_q, "e_drift": e_drift, "e_map": float(e_map),
            "r_half": r / 2.0, "total": total, "e_max": e_max, "ok": bool(total < e_max)}


def lane_band_bound(steer, geom, e_map: float, dt: float, k_cap: int, *, e_int: bool = False, **kw) -> int:
    """The largest multiple k <= k_cap of dt at which `lane_band` holds (0 when it fails at dt); the left side
    grows with dt_r (e_q as dt_r^3, e_drift's noise term as T^3), so every smaller multiple holds too.
    k_cap: the heartbeat bound (the caller's).
      * `e_int=False` (default): without the e_int term, a lower bound of the left side, so an upper bound on
        the lane-band bound that needs no e_int table. scripts/measure_e_int.py takes it at e_map = 0 to
        choose the periods it measures (k = 1 .. that bound, rd36), so every multiple at which this holds on
        any route has a table;
      * `e_int=True`: the rd36 lane-band bound itself, e_int at each candidate k·dt from its own table
        (rig.e_int_at, one table per dt_r = k dt, selected by exact key). A candidate is evaluated with e_int
        only where the bound without it holds (where that fails, so does this, and no table is needed);
        ValueError when such a candidate has no table (re-measure: scripts/measure_e_int.py --dt-r).
    The gate itself is `lane_band` at the chosen dt_r with its e_int (`MissionRunner.e11_check`)."""
    k = 0
    while k < int(k_cap):
        dt_r = (k + 1) * float(dt)
        if not lane_band(steer, geom, e_map, dt_r, e_int=False, **kw)["ok"]:
            break
        if e_int and not lane_band(steer, geom, e_map, dt_r, e_int=True, **kw)["ok"]:
            break
        k += 1
    return k


def timing_report(timing) -> dict | None:
    """rd49: the drive's ReplanTiming summary of rule (b)'s measurement (`timing.report()`, P6) as plain data
    for the `runner.e11_gate` record: per E11 case at the k in use its samples and p99 bin, the binding case,
    the p99 of t_over, the at-rest count, the provisionally measured cases. None for a timing without it;
    {"error": ...} when it raises (a record, never a refusal: the gate decides on dt_r alone).
    The benchmark's bisection may end on a multiple it never sampled (a failing multiple's p99 bin, which fits by
    monotonicity): the summary at k then has no case samples, and "measured" holds the summary at the largest
    multiple below k that has them (`report(m)`). Every multiple measured below k failed, and the largest one has
    the smallest p99 bin, so its binding case is the one whose p99 bin is k: the case behind the chosen dt_r."""
    fn = getattr(timing, "report", None)
    if not callable(fn):
        return None
    try:
        rep = fn()
        if isinstance(rep, dict) and rep.get("binding") is None and rep.get("k"):
            for m in range(int(rep["k"]) - 1, 0, -1):
                got = fn(m)
                if isinstance(got, dict) and got.get("binding") is not None:
                    rep = {**rep, "measured": {"k": m, "cases": got.get("cases"), "binding": got["binding"]}}
                    break
    except Exception as e:
        return {"error": repr(e)}
    if rep is None:
        return None
    return _plain(rep) if isinstance(rep, dict) else {"value": repr(rep)}


def _plain(o):
    """JSON-ready copy: dict keys as str (the event log's json.dumps takes no tuple keys), sequences as lists,
    numpy scalars as Python numbers."""
    if isinstance(o, dict):
        return {str(k): _plain(v) for k, v in o.items()}
    if isinstance(o, (list, tuple, set, frozenset)):
        return [_plain(v) for v in o]
    if o is None or isinstance(o, (bool, int, float, str)):
        return o
    if getattr(o, "shape", None) == () and callable(getattr(o, "item", None)):
        return _plain(o.item())                # a numpy scalar
    return repr(o)


def area_cap_check(drive) -> dict:
    """rd67 (§2.3.6 "AllowedArea's extent per replan", memory guard): the start-up check of the capped raster.
    The cap half_cap = `drive.area_half_cap()` (P6; at the start-up standstill v_top = v_truck_max) is known
    before any replan. Its raster, n = ceil(2 half_cap / r) cells a side at r = `drive.area_cell()`, needs
    n^2 x 86 B (P2's `lanegraph._AREA_BYTES_PER_CELL`). The check is P2's own (`lanegraph._area_size` against
    `_available_memory()`), so start-up and the run-time guard (AreaTooLarge, logged `area.too_large`) judge the
    same quantity. Returns the record (plain data) for `runner.e11_gate`: "why" None while the raster fits, when
    the platform reports no available memory (P2's guard then passes too), or when the drive has neither method
    ("posed" False); else the refusal reason, and the run is refused as an over-bound dt_r is (e11_check)."""
    from .. import lanegraph as LG
    hc, cf = getattr(drive, "area_half_cap", None), getattr(drive, "area_cell", None)
    if not (callable(hc) and callable(cf)):
        return {"posed": False, "why": None}
    rec: dict = {"posed": True, "bytes_per_cell": int(LG._AREA_BYTES_PER_CELL)}
    try:
        half, cell = float(hc()), float(cf())
    except Exception as e:
        rec["why"] = f"rd67 area cap: half_cap cannot be evaluated: {e!r}"
        return rec
    rec.update(half_cap_m=half, cell_m=cell)
    if math.isfinite(half) and math.isfinite(cell) and half > 0.0 and cell > 0.0:
        n = int(math.ceil(2.0 * half / cell))
        rec.update(n=n, need_bytes=n * n * int(LG._AREA_BYTES_PER_CELL))
    rec["available_bytes"] = LG._available_memory()
    try:
        LG._area_size((0.0, 0.0), half, cell, "road")
        rec["why"] = None
    except LG.AreaTooLarge as e:
        rec["why"] = (f"rd67 area cap: the raster at half_cap {half:.1f} m does not fit in the memory available at "
                      f"start-up: {e}")
    except ValueError as e:
        rec["why"] = f"rd67 area cap: no finite cap (half_cap {half!r} m, cell {cell!r} m): {e}"
    return rec


def _binding_text(rb: dict | None, dt: float) -> str:
    """The rd49 clause of a refusal: which E11 case sets rule (b)'s dt_r (empty without a summary)."""
    if not rb or "error" in rb:
        return ""
    src, at = rb, ""
    if rb.get("binding") is None:
        src = rb.get("measured") or {}
        if src.get("k") is not None:
            at = f" at the last measured multiple {int(src['k'])}·dt"
    case = src.get("binding")
    if case is None:
        return ""
    j = ((src.get("cases") or {}).get(str(case)) or {}).get("p99_bin")
    out = f"; rule (b)'s dt_r is set by E11 case {case}"
    if j is not None:
        out += f" (p99 bin {int(j)}·dt = {int(j) * dt:.3f} s{at})"
    t_over = rb.get("t_over_p99")
    if t_over is not None:
        out += f", t_over p99 {float(t_over) * 1e3:.1f} ms"
    prov = rb.get("provisional")
    if prov:
        out += f" (provisional: {', '.join(str(x) for x in prov)})"
    return out


class E11Gate:
    """rd36 gate (§2.3.6 "Measured costs, the overhead, and the gate"; §6.4 step 0) around a driving skill: after
    each tick of the inner skill, the runner checks its road drive (`inner.drive`, an executor.Drive) once per
    new (dt_r, route): rule (b)'s dt_r from the drive's ReplanTiming (E11: the start-up benchmark on rd49's three
    problems, then the online growth over the replans in motion) against the lane-band bound at v_truck_max on
    the route's spans (`MissionRunner.e11_check`). A failure refuses the run (`refuse_drive`: stop request -> S_SAFE_STOP; no slower cap is traded for it),
    and this tick's status becomes 'running' so the table does not answer the refusal (the executor's own
    start-up requirement reports no_plan) with S_RECOVER."""

    def __init__(self, inner, runner: "MissionRunner") -> None:
        self.inner, self.runner = inner, runner
        self.name = getattr(inner, "name", "drive")
        self.refused: str | None = None

    def start(self, ctx, obs, goal) -> None:
        self.refused = None
        self.inner.start(ctx, obs, goal)

    def tick(self, ctx, obs):
        from ..contracts import SkillStatus
        if self.refused is None:
            st = self.inner.tick(ctx, obs)
            why = self.runner.e11_check(getattr(self.inner, "drive", None))
            if why is None:
                return st
            self.refused = why
            self.runner.refuse_drive(self.name, why)
        return SkillStatus("running", f"refused ({self.refused}): S_SAFE_STOP follows",
                           {"kind": "refused", "preconditions_verified": False})

    def timeout(self, ctx) -> float:
        return math.inf if self.refused is not None else self.inner.timeout(ctx)

    def abort(self, ctx) -> None:
        self.inner.abort(ctx)                   # the drive's own stop (Drive.abort -> PARK_HOLD) either way

    def __getattr__(self, n):
        if n == "inner":
            raise AttributeError(n)
        return getattr(self.inner, n)


def _make_skills(estimator, ident_name: str | None) -> dict:
    """P9a ∪ P9b by table name (skills.make_all); with `--ident <E>` P9b's factory gets the experiment."""
    from . import skills as SK
    if ident_name is None:
        return SK.make_all(estimator)
    from .skills.drive_skills import make_drive_skills
    out = dict(make_drive_skills(estimator, ident=ident_name))
    out.update(SK.make_ui_skills(estimator))        # make_all's merge order: P9a wins a shared name
    return out


# ===================================================================================== runner
class MissionRunner:
    """§2.2 MissionRunner over a §3.8 Context (real or sim).

    ctx          the Context; `ctx.screen` is wrapped in FocusGuardedScreen, `ctx.estimator` and `ctx.e8`
                 are set (TripPlanner.attach finds the run's online E8 there, §2.7);
    estimator    default `observe.StateEstimator(ctx)` (tests may pass a subclass);
    skills       default P9a ∪ P9b (`skills.make_all`); `ident` = the `--ident <E>` experiment name;
    stop_file    the graceful-stop file (default `observe.STOP_FILE`, read at call time);
    run_log      text log of the "cycle ->" lines (default data/run.log; None = stdout only);
    max_hours    optional run-time limit on ctx.clock (operator input);
    on_tick      tests: callable(runner, obs) after each tick's pump;
    remove_stale_stop  remove an existing stop file at start-up (the old runner's behaviour);
    tractor_box  callable(truck_id, chassis) -> TractorBox | None (default `ident.load_tractor_box`);
    chassis      callable(truck_id) -> (chassis | None, why) (default `snapshot_chassis`);
    frame_tracker  the E11 T_frame,max tracker (default `ident.FrameMaxTracker()`; None = unknown);
    frame_poller the E11 per-frame source feeding it (`FramePoller`; default: one on `ctx.bridge` when it is
                 the live shm.Bridge, else None: sim and tests keep the frame.json seed, §3.7);
    preflight    the §6.4 step 0 toggle pre-flight (`Preflight`) instead of the mission, then S_SAFE_STOP.
    """

    def __init__(self, ctx, *, estimator=None, skills: dict | None = None, ident: str | None = None,
                 stop_file: str | None = None, run_log: str | None = RUN_LOG, max_hours: float | None = None,
                 on_tick: Callable | None = None, remove_stale_stop: bool = True, table=None,
                 initial: str = "S_BOOT", e8=None, out: Callable[[str], None] | None = print,
                 no_drive: str | None = None, focus: Callable[[], bool] | None = None,
                 tractor_box=_DEFAULT, chassis=_DEFAULT, frame_tracker=_DEFAULT, preflight: bool = False,
                 frame_poller=_DEFAULT) -> None:
        from .. import actions as ACT
        from .. import executor as EX
        from .. import ident as IDENT
        from .machine import MissionMachine
        self._Machine = MissionMachine
        if not isinstance(ctx.screen, FocusGuardedScreen):
            ctx.screen = FocusGuardedScreen(ctx.screen)
        self.ctx = ctx
        self.stop_file = stop_file
        self.run_log = run_log
        self.max_hours = max_hours
        self.on_tick = on_tick
        self.remove_stale_stop = remove_stale_stop
        self.ident = ident
        self.table = T.TABLE if table is None else table
        self.initial = initial
        self.out = out
        # OF8 rear detection range (§4.1 V_smin row, P5 world.py): WorldEstimator writes new maxima to
        # data/ident/traffic_range.json only with persist_range=True, which only the live ETS2LA reader may
        # give; a simulated source must never raise the stored bound. Always set here from the source type.
        ctx.persist_range = live_traffic(getattr(ctx, "traffic", None))
        # the run's online E8 (§2.7, §5 E8): P9b feeds it, P10 reads it (TripPlanner.attach: ctx.e8)
        if getattr(ctx, "e8", None) is None:
            ctx.e8 = e8 if e8 is not None else (IDENT.OnlineE8() if hasattr(IDENT, "OnlineE8") else None)
        trip = getattr(ctx, "trip", None)
        if trip is not None and callable(getattr(trip, "attach", None)):
            trip.attach(ctx)
        self.estimator = estimator if estimator is not None else O.StateEstimator(ctx)
        ctx.estimator = self.estimator
        ctx.run_blocking = self.run_blocking    # rd44: the one gate of every blocking call
        self.blocking_calls: list[dict] = []    # one per run_blocking call (as its record)
        self.skills = skills if skills is not None else _make_skills(self.estimator, ident)
        self.preflight_mode = bool(preflight)
        if self.preflight_mode and not no_drive:
            no_drive = "toggle pre-flight run (§6.4 step 0): no driving state is entered"
        self.no_drive = no_drive
        self.toggles = None                     # the Preflight of a --preflight run
        self.focus = focus
        self.refused_drive: list[tuple] = []    # (t, state, skill, why)
        if no_drive:
            for k in list(self.skills):
                b = k.split("(", 1)[0]
                if b in DRIVING_SKILLS:
                    self.skills[k] = RefusedDrive(k, self, no_drive)
                elif b == "plan_trip":
                    self.skills[k] = PlanGate(self.skills[k], self, no_drive)
        else:
            for k in list(self.skills):
                if k.split("(", 1)[0] in DRIVING_SKILLS:
                    self.skills[k] = E11Gate(self.skills[k], self)       # rd36 gate on every road drive
        self.e11_gates: list[dict] = []         # rd36 gate records (one per new (dt_r, route e_map))
        self._e11_key: tuple | None = None
        self._e11_why: str | None = None
        # §4.1 "dt" (R) = max(§4.1 "T_loop" (M), E1 t_d (I)): the executor's decision step
        steer = ctx.models[1] if ctx.models is not None and len(ctx.models) > 1 else None
        self.dt = ACT.decision_step(EX.T_LOOP, float(getattr(steer, "delay", 0.0) or 0.0)) \
            if steer is not None else EX.T_LOOP
        try:
            self.standstill_model = IDENT.load_standstill()        # §5 E5
        except Exception:
            self.standstill_model = None
        self.machine = None
        self.history: list[tuple] = []          # (t, from, to, on, why) over every machine of the run
        self.refusals: list[str] = []
        self.ticks = 0
        self.rearms = 0
        self.errors = 0
        self.exit_reason: str | None = None
        self.stop_reason: str | None = None
        self.deferred = False                   # bridge / ETS2LA checks wait for the game window
        self.tick_max: float | None = None
        # E7 tractor box (§6.4 step 0)
        self._box_loader = getattr(IDENT, "load_tractor_box", None) if tractor_box is _DEFAULT else tractor_box
        self._chassis_of = snapshot_chassis if chassis is _DEFAULT else chassis
        self.tractor_box = None
        # §4.1 T_hb heartbeat check: T_frame,max (E11) and the runner's pump-to-pump intervals
        if frame_tracker is _DEFAULT:
            try:
                frame_tracker = IDENT.FrameMaxTracker()
            except Exception:
                frame_tracker = None
        self.fmax = frame_tracker
        if frame_poller is _DEFAULT:
            frame_poller = (FramePoller(ctx.bridge, frame_tracker) if frame_tracker is not None
                            and live_bridge(ctx.bridge) and callable(getattr(ctx.bridge, "frame_counter", None))
                            else None)
        self.poller = frame_poller
        self._tf_reported: float | None = None
        self._poll_err_logged = False
        att = getattr(ctx.screen, "attach_frame", None) if frame_tracker is not None else None
        if callable(att):
            att(frame_tracker)                  # screens.RealScreen: click waits from the running T_frame,max
        self._t_pump: float | None = None
        self._held_pub: list[str] = []          # published at the previous runner pump
        self.pump_held_max: float | None = None # longest runner pump interval with an input held (E11)
        self.hb_violations: list[tuple] = []    # (t, state, interval, T_frame_max, held)
        self.long_idle: list[tuple] = []        # (t, state, interval): long intervals with nothing held
        self._hb_unknown_logged = False
        self._ocr_last: tuple | None = None     # (screen, texts) of the last logged OCR classification
        self.ocr_logged = 0
        self.last_obs = None
        self._t_start: float | None = None
        self._sigint = 0
        self._prev_handler = None

    # ------------------------------------------------------------------ text log
    def say(self, msg: str) -> None:
        line = time.strftime("%H:%M:%S ") + msg
        if self.out is not None:
            try:
                self.out(line)
            except Exception:
                pass
        if self.run_log:
            try:
                os.makedirs(os.path.dirname(self.run_log) or ".", exist_ok=True)
                with open(self.run_log, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
            except OSError:
                pass

    def _emit(self, rec_kind: str, state, /, **data) -> None:
        log = getattr(self.ctx, "log", None)
        if log is None:
            return
        try:
            log.emit(rec_kind, state, **data)
        except Exception:
            pass

    # ------------------------------------------------------------------ start-up checks
    def _stop_path(self) -> str:
        return self.stop_file if self.stop_file is not None else O.STOP_FILE

    def _model_reasons(self) -> list[str]:
        out = []
        models = getattr(self.ctx, "models", None)
        lon = models[0] if models is not None and len(models) > 0 else None
        steer = models[1] if models is not None and len(models) > 1 else None
        if lon is None:
            out.append("model: no longitudinal model (data/ident/longitudinal.json, §5 E4)")
        elif getattr(lon, "provisional", False):
            out.append("model: longitudinal model is provisional (data/ident/longitudinal.json, §5 E4; §6.4 step 0)")
        if steer is None:
            out.append("model: no steering model (data/ident/steering.json, §5 E1)")
        else:
            if getattr(steer, "provisional", False):
                out.append("model: steering model is provisional (data/ident/steering.json, §5 E1; §6.4 step 0)")
            if getattr(steer, "kinematic_provisional", False):
                out.append("model: kinematic model is provisional (data/ident/kinematic.json, §5 E3; §6.4 step 0)")
            else:
                out += ay_reasons(steer)        # rd28: the a_y,valid band table C5 evaluates
        return out

    def e11_check(self, drive) -> str | None:
        """rd36 gate (§2.3.6 "the gate", §6.4 step 0): None while it holds or cannot be posed yet, else the
        refusal reason. Posed on a road-mode executor.Drive once its rig and rule (b)'s dt_r exist (the
        drive's ReplanTiming: the E11 start-up benchmark, then online growth; a fixed timing in sim and tests,
        taken from the last live E11 record), once per new (dt_r, largest span e_map of the drive's route):
          * e_int must be measured at this dt_r (rig.e_int_at; else re-measure: scripts/measure_e_int.py
            --dt-r <dt_r>);
          * `lane_band` at v_truck_max and u = u_lim must hold at dt_r (dt_r at or below the lane-band bound;
            the left side grows with dt_r, so this is the same statement);
          * the heartbeat bound: dt_r + T_frame,max < T_hb (§4.1 T_hb; it does not bind below the lane band).
        rd49: dt_r is rule (b)'s over every case of T_near's definition (the timing's E11 problems per multiple,
        then the replans in motion; at-rest replans under PARK_HOLD are no samples), so the gate is unchanged;
        its record carries the timing's summary (`timing_report`, key "rule_b") and a refusal names the case
        that sets dt_r.
        rd67: the capped AllowedArea raster at v_top must fit in the memory available now (`area_cap_check`,
        key "area_cap"); a failure refuses the run as an over-bound dt_r does.
        Every evaluation is a `timing` record `runner.e11_gate` with its terms."""
        if drive is None or getattr(getattr(drive, "task", None), "mode", None) != "road":
            return None
        timing = getattr(drive, "timing", None)
        dt_r = timing.dt_r() if timing is not None and callable(getattr(timing, "dt_r", None)) else None
        route = getattr(drive, "route", None)
        steer = getattr(drive, "steer", None) or getattr(drive, "steer_id", None)
        geom = getattr(drive, "geom", None)
        spans = list(getattr(route, "spans", None) or ())
        if dt_r is None or geom is None or steer is None or not spans:
            return None                         # not posed yet (the drive's first tick builds the rig)
        vals = [float(sp.e_map) for sp in spans]
        e_map = math.inf if any(not math.isfinite(x) for x in vals) else max(vals)
        key = (float(dt_r), e_map)
        if key == self._e11_key:
            return self._e11_why
        dt = float(getattr(drive, "dt", self.dt))
        tf = self._t_frame_max()
        k_cap = int(math.floor((T_HB - (tf or 0.0)) / dt))          # heartbeat bound in multiples of dt
        area = getattr(drive, "area", None)
        kw = dict(t_d=float(getattr(drive, "t_d", 0.0)), online=getattr(drive, "online_e1", None),
                  cell=getattr(area, "cell", None) if area is not None else None)
        rec = {"dt_r": float(dt_r), "dt": dt, "e_map_route": e_map, "spans": len(spans), "T_frame_max": tf,
               "T_hb": T_HB, "deterministic": bool(getattr(timing, "deterministic", False))}
        rb = timing_report(timing)              # rd49: P6's summary of rule (b)'s measurement (None without it)
        rec["rule_b"] = rb
        why = None
        try:
            k_max = lane_band_bound(steer, geom, e_map, dt, k_cap, **kw)
            rec["k_max_without_e_int"] = k_max
            rec["bound_without_e_int_s"] = k_max * dt
            try:                                # the lane-band bound with e_int at every candidate (rd36)
                k_band = lane_band_bound(steer, geom, e_map, dt, k_cap, e_int=True, **kw)
            except (ValueError, OSError) as e:   # a candidate without its table (or no file): the gate says which
                k_band, rec["k_max_error"] = None, str(e)
            rec["k_max"] = k_band
            rec["bound_s"] = None if k_band is None else k_band * dt
            if not math.isfinite(e_map):
                why = (f"rd36 gate: the route has a span without e_map ({e_map}): no lane band (§2.3.4)")
            elif not float(dt_r) + (tf or 0.0) < T_HB:
                why = (f"rd36 gate: dt_r {float(dt_r):.3f} s + T_frame,max {(tf or 0.0) * 1e3:.1f} ms >= T_hb "
                       f"{HEARTBEAT_LIVE_MS} ms (§4.1 T_hb)" + _binding_text(rb, dt))
            else:
                try:
                    lb = lane_band(steer, geom, e_map, float(dt_r), **kw)
                except ValueError as e:
                    lb = None
                    why = (f"rd36 gate: e_int is not measured at the chosen dt_r {float(dt_r):.3f} s ({e}): "
                           f"re-measure: scripts/measure_e_int.py --dt-r {float(dt_r)!r}")
                except OSError as e:
                    lb = None
                    why = (f"rd36 gate: no e_int table (rig.E_INT_FILE: {e!r}): scripts/measure_e_int.py --dt-r "
                           f"{float(dt_r)!r}")
                if lb is not None:
                    rec.update(lb)
                    if not lb["ok"]:
                        why = (f"rd36 gate: dt_r {float(dt_r):.3f} s is above the lane-band bound at v_truck_max "
                               f"{lb['v']:.1f} m/s: e_q + e_drift + max(e_map, r/2) = {lb['total']:.3f} m >= "
                               f"e_max {lb['e_max']:.3f} m (e_q {lb['e_q']:.4f}, e_drift {lb['e_drift']:.4f}, "
                               f"e_map {e_map:.3f}, r/2 {lb['r_half']:.3f}; lane-band bound "
                               + (f"{k_band}·dt = {k_band * dt:.3f} s)" if k_band is not None else
                                  f"at most {k_max}·dt without e_int)") + _binding_text(rb, dt))
        except Exception as e:                  # a model without the quantities: the gate cannot be posed
            why = f"rd36 gate: the lane band cannot be evaluated: {e!r}"
        cap = area_cap_check(drive)             # rd67: the capped raster against the memory available now
        rec["area_cap"] = cap
        if why is None and cap.get("why"):
            why = cap["why"]
        rec["ok"] = why is None
        rec["why"] = why
        self._e11_key, self._e11_why = key, why
        self.e11_gates.append(rec)
        self._emit("timing", self.machine.state if self.machine is not None else None, key="runner.e11_gate",
                   what="rd36 gate: rule (b)'s dt_r against the lane-band bound at v_truck_max on the route "
                        "(§2.3.6, §6.4 step 0)", **rec)
        self.say(f"rd36 gate: dt_r {float(dt_r):.3f} s, route e_map {e_map:.3f} m: "
                 + ("ok" if why is None else why))
        return why

    def _trip_reasons(self) -> list[str]:
        trip = getattr(self.ctx, "trip", None)
        if trip is None:
            return ["trip: no TripPlanner in the context (§2.7)"]
        ready = getattr(trip, "ready", None)
        if ready is False:
            miss = getattr(trip, "model_missing", None)
            return [f"trip: TripPlanner.ready is False (E9 fuel model missing, §2.7 never-dry){': ' + repr(miss) if miss else ''}"]
        return []

    def _map_reasons(self) -> list[str]:
        md = getattr(self.ctx, "md", None)
        if md is None or not getattr(md, "nodes", None):
            return ["map: no map data (navigate.mapdata)"]
        return []

    def _ident_reasons(self) -> list[str]:
        if self.ident is None:
            return []
        sk = self.skills.get("ident_live")
        exps = getattr(getattr(sk, "L", None), "experiments", None) or {}
        if self.ident not in exps:
            return [f"--ident {self.ident}: no live experiment implementation is registered (P9b ident_live "
                    f"experiments: {sorted(exps)}; §5 S_IDENT)"]
        return []

    def _box_reasons(self, t) -> list[str]:
        """§6.4 step 0: the E7 tractor box of the current truck (`ident.load_tractor_box(truck_id, chassis)`),
        kept as ctx.tractor_box and ctx.rig_dims (the geometry `dims`, §3.2)."""
        from ..shm import s as txt
        try:
            truck_id = txt(t.truck_id)
        except Exception:
            truck_id = str(getattr(t, "truck_id", "") or "")
        why = "§6.4 step 0, §5 E7, §2.3.2 R1"
        if self._box_loader is None:
            return [f"rig: no E7 tractor box: ident.load_tractor_box is not available ({why})"]
        try:
            chassis, src = self._chassis_of(truck_id)
        except Exception as e:
            chassis, src = None, f"chassis lookup raised {e!r}"
        if chassis is None:
            return [f"rig: no E7 tractor box for truck {truck_id!r}: chassis unknown ({src}; {why})"]
        try:
            box = self._box_loader(truck_id, chassis)
        except Exception as e:
            return [f"rig: ident.load_tractor_box({truck_id!r}, {chassis!r}) raised {e!r} ({why})"]
        if box is None:
            return [f"rig: no accepted E7 tractor box for truck {truck_id!r}, chassis {chassis!r} "
                    f"(ident.load_tractor_box returned None; {why})"]
        self.tractor_box = box
        self.ctx.tractor_box = box
        # §3.2 load_tractor_box note: dims = {tractor_front: front, tractor_rear: rear, tractor_w:
        # 2*half_width_body, mirror_half: half_width, mirror_rear, mirror_front (rd15)} (P5's world.rig_dims_of
        # builds the mapping; the mirror extent is taken from the box here whatever its version carries). The
        # mapping, not the TractorBox itself: rig.geometry_from_telemetry takes a dims mapping (dict(dims)) and
        # P7's StateEstimator reads ctx.rig_dims only when it is a dict; the box is ctx.tractor_box.
        from ..world import rig_dims_of
        dims = rig_dims_of(box)
        for k in MIRROR_EXTENT:
            v = getattr(box, k, None)
            if v is None:
                dims.pop(k, None)               # no mirror piece: rig's "no extent" (half_width = body's)
            else:
                dims[k] = float(v)
        dims["source"] = f"E7 tractor box ({getattr(box, 'source', '?')}; {truck_id}, {chassis})"
        rej = self._rig_rejects_extent(t, dims) if set(MIRROR_EXTENT) & set(dims) else None
        if rej is not None:
            # P1's geometry does not take the extent yet: every WorldEstimator built from ctx.rig_dims (Drive,
            # the drive skills, S_SAFE_STOP's ego) would raise. Without it, rig keeps mirror_half over the whole
            # tractor length (the outline before rd15, wider than the extent's), until P1 takes it
            for k in MIRROR_EXTENT:
                dims.pop(k, None)
            self._emit("open_fact", None, quantity="rd15 mirror extent",
                       why=f"rig.geometry_from_telemetry rejects the E7 mirror extent ({rej}): ctx.rig_dims "
                           "without mirror_rear / mirror_front (mirror_half over the whole tractor length)",
                       mirror_rear=getattr(box, "mirror_rear", None), mirror_front=getattr(box, "mirror_front", None))
            self.say(f"runner: rd15 mirror extent not passed: rig rejects it ({rej})")
        self.ctx.rig_dims = dims
        self._emit("knowledge", None, what="E7 tractor box", truck_id=truck_id, chassis=chassis, chassis_source=src,
                   front=float(box.front), rear=float(box.rear), half_width=float(box.half_width),
                   half_width_body=getattr(box, "half_width_body", None), mirror_rear=getattr(box, "mirror_rear", None),
                   mirror_front=getattr(box, "mirror_front", None), source=getattr(box, "source", None),
                   dims=self.ctx.rig_dims)
        return []

    def _rig_rejects_extent(self, t, dims: dict) -> str | None:
        """Why P1's rig.geometry_from_telemetry rejects the mirror-extent keys of `dims` (a KeyError naming
        one), else None (accepted, or the check cannot run: no configs, another error, which is not this
        check's)."""
        try:
            from .. import rig
            cfg_fn = getattr(self.ctx.bridge, "configs", None)
            if not callable(cfg_fn):
                return None
            rig.geometry_from_telemetry(t, cfg_fn(t), dict(dims))
        except KeyError as e:
            return str(e) if any(k in str(e) for k in MIRROR_EXTENT) else None
        except Exception:
            return None
        return None

    def _t_frame_max(self) -> float | None:
        f = self.fmax
        try:
            v = None if f is None else f.T_frame_max
        except Exception:
            v = None
        return None if v is None else float(v)

    def _hb_reasons(self) -> list[str]:
        """§4.1 T_hb at start-up: the runner's pump interval while inputs are held is at least its tick period
        dt; dt + T_frame,max must stay below T_hb."""
        tf = self._t_frame_max()
        self._emit("timing", None, key="runner.t_hb_check", dt=self.dt, T_frame_max=tf, T_hb=T_HB,
                   what="start-up heartbeat check: dt + T_frame,max < T_hb (§4.1 T_hb)")
        if tf is None:
            self._hb_unknown_logged = True
            self._emit("open_fact", None, quantity="T_frame,max",
                       why="no frame.json / FrameMaxTracker: the heartbeat check (§4.1 T_hb) uses the pump interval "
                           "alone until a frame interval is measured")
        if self.dt + (tf or 0.0) >= T_HB:
            return [f"heartbeat: tick period dt {self.dt * 1e3:.1f} ms + T_frame,max "
                    f"{(tf or 0.0) * 1e3:.1f} ms >= T_hb {HEARTBEAT_LIVE_MS} ms: held inputs would be released "
                    "between pumps (§4.1 T_hb)"]
        return []

    def _bridge_reasons(self, t=None) -> list[str]:
        """The game window exists: the bridge must be alive (our plugin, its protocol, the SDK, the heartbeat),
        and ETS2LA loaded for traffic perception (§2.5)."""
        from ..shm import PROTO_VERSION
        br = self.ctx.bridge
        try:
            t = t if t is not None else br.read()
        except Exception as e:
            return [f"bridge: telemetry read failed: {e!r}"]
        if br.alive(t):
            out = self._box_reasons(t)
            if out and self.no_drive:
                # §6.4 step 0 is the precondition for driving; a no-drive run cannot drive, so the missing
                # box is logged as a reason it would refuse to drive, not as a start refusal
                for b in out:
                    self.say(f"no-drive run: would refuse to drive: {b}")
                    self._emit("error", None, why=f"would refuse to drive: {b}", kind="startup_drive")
                out = []
            tr = getattr(self.ctx, "traffic", None)
            loaded = getattr(tr, "is_loaded", None)
            if tr is None or (callable(loaded) and not loaded()):
                out.append("traffic: the ETS2LA plugin is not loaded (no traffic perception, §2.5)")
            return out
        ver = int(getattr(t, "version", 0) or 0)
        if ver == 0:
            return ["bridge: the ets2auto plugin has not written telemetry (not installed, or the game is still "
                    "loading); start from the paused game"]
        if ver != PROTO_VERSION:
            return [f"bridge: plugin protocol version {ver}, this bot speaks {PROTO_VERSION} (install the matching "
                    "plugin DLL)"]
        if int(getattr(t, "sdk_active", 0) or 0) != 1:
            return ["bridge: SDK telemetry inactive (game shutting down or not yet in a profile)"]
        return ["bridge: telemetry heartbeat is stale (game frozen or still loading)"]

    def preflight(self) -> list[str]:
        """Every start-up refusal reason (empty = may start)."""
        reasons = self._model_reasons() + self._trip_reasons() + self._map_reasons() + self._ident_reasons()
        reasons += self._hb_reasons()
        try:
            window = bool(self.ctx.screen.window_exists())
        except Exception as e:
            window = False
            reasons.append(f"screen: window_exists failed: {e!r}")
        if window:
            reasons += self._bridge_reasons()
            self.deferred = False
        else:
            self.deferred = True
        return reasons

    def _refuse(self, reasons: list[str]) -> int:
        self.refusals = list(reasons)
        for r in reasons:
            self.say(f"refused: {r}")
            self._emit("error", None, why=f"runner start-up refused: {r}", kind="startup")
        self.exit_reason = "refused"
        self.say("runner: not started (no input was enabled)")
        return EXIT_REFUSED

    # ------------------------------------------------------------------ stop sources
    def request_stop(self, why: str) -> None:
        if self.stop_reason is None:
            self.stop_reason = why
            self.say(f"stop requested: {why}")

    def refuse_drive(self, skill: str, why: str, goal=None) -> None:
        if self.machine is not None:
            self._log_cycles()                  # the transition into this state first, then the refusal
        state = self.machine.state if self.machine is not None else None
        t = float(self.ctx.clock.now())
        self.refused_drive.append((t, state, skill, why))
        self.say(f"refused to drive: {state} would start {skill}: {why}")
        self._emit("error", state, why=f"refused to drive: {why}", kind="refuse_drive", skill=skill,
                   goal=None if goal is None else getattr(goal, "kind", str(goal)))
        self.request_stop(f"refused to drive ({why})")

    def _poll_stop(self, now: float) -> None:
        if self.stop_reason is not None:
            return
        if os.path.exists(self._stop_path()):
            self.request_stop(f"stop file {self._stop_path()}")
        elif self.max_hours is not None and self._t_start is not None and \
                now - self._t_start >= float(self.max_hours) * S_PER_H:
            self.request_stop(f"--max-hours {self.max_hours} reached")

    def _on_sigint(self, signum, frame) -> None:
        self._sigint += 1
        if self._sigint == 1:
            self.request_stop("Ctrl+C (press again to release all inputs and exit at once)")
            return
        raise KeyboardInterrupt

    def _install_sigint(self) -> None:
        if threading.current_thread() is not threading.main_thread():
            return
        try:
            self._prev_handler = signal.signal(signal.SIGINT, self._on_sigint)
        except (ValueError, OSError):
            self._prev_handler = None

    def _restore_sigint(self) -> None:
        if self._prev_handler is not None:
            try:
                signal.signal(signal.SIGINT, self._prev_handler)
            except (ValueError, OSError):
                pass
            self._prev_handler = None

    # ------------------------------------------------------------------ loop helpers
    def _new_machine(self, initial: str):
        self.machine = self._Machine(self.ctx, self.table, self.skills, ident=self.ident, initial=initial)
        self._seen = 0
        return self.machine

    def _flags(self) -> None:
        on = self.machine is None or self.machine.state is None or T.base(self.machine.state) != HANDS_OFF
        br = self.ctx.bridge
        br.enabled = br.axes_enabled = on

    def _log_cycles(self) -> None:
        h = self.machine.history
        while self._seen < len(h):
            t, src, dst, on, why = h[self._seen]
            self._seen += 1
            self.history.append((t, src, dst, on, why))
            self.say(f"cycle -> {dst} ({src} {on}: {why})")
            if T.base(src) == "S_PLAN" and on == "verified":
                try:
                    self._log_plan()
                except Exception as e:          # diagnostics must never reach the machine
                    self._emit("error", dst, why=f"runner: plan summary failed: {e!r}")

    def plan_summary(self) -> dict | None:
        """Diagnostic summary of the leg plan_trip verified (read-only view of P9b's ledger `L.leg` and the
        trip plan's stops): route length, node steps, lane spans and lane runs, lane-change windows, turns,
        stop lines, posted-limit prior range, time to go at the start, and the planned stops."""
        from . import goals as G
        sk = self.skills.get("plan_trip")
        inner = getattr(sk, "inner", sk)
        leg = getattr(getattr(inner, "L", None), "leg", None)
        route = getattr(leg, "route", None)
        if route is None:
            return None
        spans = list(getattr(route, "spans", None) or [])
        runs = []
        for sp in spans:
            key = (sp.ref.kind, sp.ref.lane)
            if runs and runs[-1][0] == key:
                runs[-1][1] += 1
            else:
                runs.append([key, 1])
        vp = [float(v) for sp in spans for v in getattr(sp, "v_prior", ())]
        def togo_at(sp):
            try:
                return None if sp is None else float(route.togo(sp.ref, float(sp.s0)))
            except Exception:
                return None
        togo = togo_at(spans[0] if spans else None)
        road0 = next((sp for sp in spans if sp.ref.kind == "road"), None)
        togo_road = togo_at(road0)
        stops = [{"kind": st.kind, "s_m": float(st.s), "eta_game_min": float(st.eta_game_min), "why": st.why,
                  "poi": (st.poi or {}).get("name") if isinstance(st.poi, dict) else None}
                 for st in G.trip_stops(getattr(self.ctx, "trip", None))]
        fail = getattr(route, "failure", None)
        fail = {"kind": fail.get("kind"), "message": str(fail.get("message", ""))[:400]}             if isinstance(fail, dict) and fail else None
        return {"leg": getattr(leg, "kind", None), "route_type": type(route).__name__, "failure": fail,
                "length_m": float(getattr(route, "length", 0.0) or 0.0), "node_steps": len(getattr(route, "steps", ()) or ()),
                "spans": len(spans), "lane_runs": [[k[0], k[1], n] for k, n in runs][:40],
                "lc_windows": len(getattr(route, "lc_windows", ()) or ()), "turns": len(getattr(route, "turns", ()) or ()),
                "stop_lines": len(getattr(route, "stops", ()) or ()),
                "v_prior_mps": [min(vp), max(vp)] if vp else None, "togo_s": togo,
                "togo_first_road_s": togo_road, "first_road_s0_m": None if road0 is None else float(road0.s0),
                "goal": repr(getattr(route, "goal", None)), "trip_stops": stops}

    def _log_plan(self) -> None:
        try:
            summ = self.plan_summary()
        except Exception as e:
            summ = {"error": repr(e)}
        if summ is None:
            return
        self._emit("plan", "S_PLAN", source="runner", what="leg summary", **summ)
        if "error" in summ:
            return
        try:                                    # diagnostics only: never let the text line raise
            def num(x):
                return "n/a" if x is None or not math.isfinite(float(x)) else f"{float(x):.0f}"
            self.say(f"plan: {summ['leg']} leg ({summ['route_type']}) {num(summ['length_m'])} m, {summ['node_steps']} node steps, "
                     f"{summ['spans']} lane spans, {summ['lc_windows']} lane-change windows, {summ['turns']} turns, "
                     f"time to go {num(summ['togo_s'])} s (first road span {num(summ['togo_first_road_s'])} s), "
                     f"{len(summ['trip_stops'])} trip stops "
                     f"{[(x['kind'], num(x['s_m'])) for x in summ['trip_stops']]}")
        except Exception as e:
            self.say(f"plan: summary not printable: {e!r}")

    def _moving(self, obs) -> bool:
        """LIVE and not at the E5 standstill (|v| <= v_max); exactly v = 0 without an E5 model (P)."""
        if obs is None or obs.process != "RUNNING" or obs.sim != "LIVE":
            return False
        v = (obs.vehicle or {}).get("speed")
        if v is None:
            return True                         # running and LIVE without a speed reading: not known stopped
        m = self.standstill_model
        if m is not None and callable(getattr(m, "is_standstill", None)):
            return not bool(m.is_standstill(float(v)))
        return float(v) != 0.0

    def _with_stop(self, obs):
        if self.stop_reason is None or obs.stop_requested:
            return obs
        obs = dataclasses.replace(obs, stop_requested=True)
        if getattr(self.estimator, "last", None) is not None:
            try:
                self.estimator.last = obs
            except Exception:
                pass
        return obs

    def _deferred_check(self, obs) -> None:
        """After a start without a game window: the bridge / ETS2LA checks once the game runs. A protocol
        mismatch is seen while it loads (the plugin writes its version at init)."""
        if not self.deferred or obs.process == "NO_GAME":
            return
        from ..shm import PROTO_VERSION
        try:
            t = self.ctx.bridge.read()
        except Exception:
            return
        ver = int(getattr(t, "version", 0) or 0)
        if obs.process == "LOADING" and ver in (0, PROTO_VERSION):
            return
        self.deferred = False
        reasons = self._bridge_reasons(t)
        if reasons:
            for r in reasons:
                self.say(f"refused after launch: {r}")
                self._emit("error", None, why=f"runner check after launch: {r}", kind="startup")
            self.request_stop("start-up check failed after the game launched")

    def _log_screen(self, obs) -> None:
        """The OCR text with the screen classification (event log `obs_change`, facet `screen.ocr`), so a
        misclassification can be checked from the log: on every OCR read whose class differs from the last
        logged one, and on an UNKNOWN_SCREEN read whose text differs from the last logged text."""
        from .screens import UNKNOWN_SCREEN
        if obs is None or not getattr(self.estimator, "ocr_ran", False):
            return
        texts = tuple(str(ln.text) for ln in obs.screen_lines)
        prev = self._ocr_last
        changed = prev is None or prev[0] != obs.screen
        if not changed and not (obs.screen == UNKNOWN_SCREEN and prev[1] != texts):
            return
        self._ocr_last = (obs.screen, texts)
        self.ocr_logged += 1
        state = self.machine.state if self.machine is not None else None
        self._emit("obs_change", state, facet="screen.ocr", old=None if prev is None else prev[0], new=obs.screen,
                   why="classification changed" if changed else "unknown screen, new text", sim=obs.sim,
                   process=obs.process, lines=[[str(ln.text), int(ln.x), int(ln.y), int(ln.w), int(ln.h)]
                                               for ln in obs.screen_lines])

    def _tick_timing(self, dur: float) -> None:
        if self.tick_max is None or dur > self.tick_max:
            self.tick_max = dur
            self._emit("timing", self.machine.state, key="runner.tick", dt=dur,
                       what="one runner tick (estimator, machine, pump), new running maximum (§5 E11)")

    def _frame_report(self, final: bool = False) -> None:
        """E11 T_frame,max from the poller (main thread: the event log is written here only): a `timing`
        record `runner.t_frame_max` at each new running value and at exit, with the poller's statistics. The
        tracker is never fed from the tick (§3.7 "What feeds it")."""
        f = self.fmax
        if f is None:
            return
        tf = self._t_frame_max()
        p = self.poller
        if p is not None and p.error is not None and not self._poll_err_logged:
            self._poll_err_logged = True
            self._emit("error", self.machine.state if self.machine else None, check="E11 poller",
                       why=f"frame poller stopped: {p.error}; T_frame,max keeps its last value")
        if tf is None or (not final and self._tf_reported is not None and tf <= self._tf_reported):
            return
        self._tf_reported = tf
        st = p.stats() if p is not None else {"poller": None, "T_frame_max": tf, "seed_s": getattr(f, "seed", None)}
        self._emit("timing", self.machine.state if self.machine else None, key="runner.t_frame_max", dt=tf,
                   final=final, source="poller" if p is not None else "seed (no poller: not the live bridge)",
                   stats=st, what="T_frame,max running value (E11, §3.7): max(seed, render step, poller brackets)")
        if final:
            self.say(f"runner: T_frame,max {tf * 1e3:.1f} ms ("
                     + (f"poller: {st['polls']} polls, {st['intervals']} frame intervals, measured max "
                        f"{(st['measured_max_s'] or 0) * 1e3:.1f} ms, seed {(st['seed_s'] or 0) * 1e3:.1f} ms, "
                        f"read max {st['read_max_s'] * 1e6:.1f} us, poll max {st['poll_max_s'] * 1e6:.1f} us, "
                        f"period mean {(st['period_mean_s'] or 0) * 1e3:.2f} ms, gap max {st['gap_max_s'] * 1e3:.1f} ms"
                        if p is not None else "no poller: the frame.json seed") + ")")

    def _pump(self) -> None:
        """The runner's publish, with the §4.1 T_hb check of the interval since its previous pump."""
        br, clock = self.ctx.bridge, self.ctx.clock
        held = sorted(set(self._held_pub) | set(held_inputs(br)))
        now = float(clock.now())
        br.pump()
        prev, self._t_pump = self._t_pump, now
        self._held_pub = held_inputs(br)
        if prev is None:
            return
        gap = now - prev
        tf = self._t_frame_max()
        if tf is None and not self._hb_unknown_logged:
            self._hb_unknown_logged = True
            self._emit("open_fact", self.machine.state if self.machine else None, quantity="T_frame,max",
                       why="T_frame,max unknown: the heartbeat check (§4.1 T_hb) uses the pump interval alone")
        bound = gap + (tf or 0.0)
        state = self.machine.state if self.machine is not None else None
        if held:
            if self.pump_held_max is None or gap > self.pump_held_max:
                self.pump_held_max = gap
                self._emit("timing", state, key="runner.pump_held_max", dt=gap, T_frame_max=tf, T_hb=T_HB,
                           held=held, what="longest runner pump-to-pump interval with an input held, running "
                                           "maximum (§4.1 T_hb, §5 E11)")
            if bound >= T_HB:
                self.hb_violations.append((now, state, gap, tf, held))
                self._emit("error", state, check="T_hb", dt=gap, T_frame_max=tf, T_hb=T_HB, held=held,
                           why=f"heartbeat check violated: pump interval {gap * 1e3:.0f} ms + T_frame,max "
                               f"{(tf or 0.0) * 1e3:.1f} ms >= T_hb {HEARTBEAT_LIVE_MS} ms with {held} held: the "
                               "plugin released every input until this pump (§4.1 T_hb, §2.2); a long call "
                               "bypassed ctx.run_blocking (rd44): a defect")
                self.say(f"T_hb violated in {state}: {gap * 1e3:.0f} ms between pumps with {held} held")
        elif bound >= T_HB:
            self.long_idle.append((now, state, gap))
            self._emit("timing", state, key="runner.pump_gap", level="info", dt=gap, T_frame_max=tf, T_hb=T_HB,
                       held=[], what=f"pump interval {gap:.3f} s + T_frame,max >= T_hb with nothing held: allowed "
                                     "(§2.2 'Long ticks': PARK_HOLD is a game toggle)")

    def run_blocking(self, fn, *args, **kw):
        """rd44 (§2.2 "Long computation and the heartbeat"): `ctx.run_blocking(fn, *args, **kw)`, the one gate of
        every blocking call outside the control budget. Returns fn's result; fn's exceptions propagate.
          1. Every pending press reaches its release: the runner sleeps on the context's clock (the bridge's own
             time base: RealClock and shm.Bridge on time.monotonic, SimClock and SimBridge on the sim clock)
             until the latest release time among the bridge's finite presses (Body's are T_frame,max long) and
             pumps that release (`_pump`, with its T_hb check).
          2. Then no button may be held (the bridge's own state, published or not: enabling the input path later
             would publish it), the throttle axis must be 0, and telemetry must show the parking brake on or the
             game paused. Otherwise `InputsHeld` (logged as an `error` record, check "run_blocking").
          3. fn runs; the runner pumps at its next tick as usual (a long gap with nothing held is `info`).
        Each call is a record: `timing` key `runner.run_blocking` (the callable, the release wait, fn's seconds on
        the context's clock: the sim clock does not advance while uncharged code computes), or the error."""
        br, clock = self.ctx.bridge, self.ctx.clock
        state = self.machine.state if self.machine is not None else None
        name = getattr(fn, "__qualname__", None) or repr(fn)
        t0 = float(clock.now())
        pumps = 0
        while pumps < 2:                    # one wait covers every press; a second pass only if the clock lagged
            rel = [float(x) for x in dict(getattr(br, "_held", {}) or {}).values() if math.isfinite(float(x))]
            if not rel:
                break
            if max(rel) > float(clock.now()):
                clock.sleep_until(max(rel))
            self._pump()
            pumps += 1
        held = sorted(int(k) for k in dict(getattr(br, "_held", {}) or {}))
        axes = list(getattr(br, "_axes", ()) or ())
        thr = float(axes[1]) if len(axes) > 1 else 0.0       # set_axes order: steering, throttle, brake, clutch
        tel = br.read()
        pb, paused = bool(int(getattr(tel, "parking_brake", 0))), bool(int(getattr(tel, "paused", 0)))
        bad = []
        if held:
            try:
                names = list(br.names()[1])
            except Exception:
                names = []
            bad.append("held: " + ", ".join(f"button {k}" + (f" ({names[k]})" if k < len(names) else "")
                                            for k in held))
        if thr != 0.0:
            bad.append(f"throttle axis {thr}")
        if not (pb or paused):
            bad.append("telemetry shows neither the parking brake on nor the game paused")
        rec = {"call": name, "release_wait_s": float(clock.now()) - t0, "release_pumps": pumps,
               "parking_brake": pb, "paused": paused}
        if bad:
            why = (f"rd44 gate: {name} would block while not on PARK_HOLD with nothing held ({'; '.join(bad)}): "
                   "a software fault (every blocking call runs on PARK_HOLD, §2.2)")
            self.blocking_calls.append({**rec, "ok": False, "why": why})
            self._emit("error", state, check="run_blocking", **rec, why=why)
            raise InputsHeld(why)
        t1 = float(clock.now())
        try:
            return fn(*args, **kw)
        finally:
            rec.update(ok=True, seconds=float(clock.now()) - t1)
            self.blocking_calls.append(rec)
            self._emit("timing", state, key="runner.run_blocking", **rec,
                       what="rd44: a blocking call through the gate (released presses pumped, nothing held, "
                            "PARK_HOLD or paused)")

    def _failover(self, where: str, exc: BaseException) -> None:
        """An exception outside the skills: log it, then S_SAFE_STOP once; again (or in S_SAFE_STOP) re-raise."""
        self.errors += 1
        tb = traceback.format_exc()
        state = self.machine.state if self.machine is not None else None
        self._emit("error", state, why=f"runner: {where} raised {exc!r}", traceback=tb)
        self.say(f"error in {where}: {exc!r}\n{tb[-1500:]}")
        if self.errors > 1 or (state is not None and T.base(state) == SAFE_STOP):
            raise exc
        self.request_stop(f"error in {where}")
        old = getattr(self.machine, "skill", None)
        if old is not None and callable(getattr(old, "abort", None)):
            try:
                old.abort(self.ctx)
            except Exception as e:
                self._emit("error", state, why=f"runner: abort of the active skill raised {e!r}")
        self.rearms += 1
        self._new_machine(T.SOFTWARE_FAULT_STOP)
        self.say(f"cycle -> {T.SOFTWARE_FAULT_STOP} ({state} error: {where} raised {exc!r})")

    # ------------------------------------------------------------------ run
    def run(self, install_sigint: bool = True) -> int:
        """Start-up checks, then the §2.2 loop. Returns EXIT_OK, or EXIT_REFUSED when a check fails
        (nothing enabled, nothing pumped). An exception that ends the loop propagates after bridge.stop()."""
        if self.poller is not None:
            self.poller.start()                 # E11: per-frame T_frame,max for the whole run (read-only)
        reasons = self.preflight()
        if reasons:
            self._stop_poller()
            return self._refuse(reasons)
        clock, br = self.ctx.clock, self.ctx.bridge
        stop_path = self._stop_path()
        if self.remove_stale_stop and os.path.exists(stop_path):
            try:
                os.remove(stop_path)
                self.say(f"removed a stale stop file {stop_path}")
            except OSError as e:
                self._stop_poller()
                return self._refuse([f"stop file {stop_path} exists and cannot be removed: {e!r}"])
        if self.deferred:
            self.say("runner: no game window: S_BOOT launches the game; the bridge checks run when it appears")
        elif not self.ctx.screen.focused():
            ok = False
            if self.focus is not None:
                try:
                    ok = bool(self.focus())     # window manager call only: no input is injected
                except Exception as e:
                    self.say(f"runner: bringing the game to the foreground failed: {e!r}")
            self.say("runner: brought the game to the foreground" if ok and self.ctx.screen.focused() else
                     "runner: the game is not the foreground window: no UI input until it is (focus guard)")
        if self.no_drive:
            self.say(f"runner: no-drive run: {self.no_drive}; a driving state ends in S_SAFE_STOP")
        self._emit("timing", None, key="runner.dt", dt=self.dt,
                   what="tick period dt = max(T_loop, t_d) (§4.1 dt, R)")
        self.say(f"runner: start (dt {self.dt:.3f} s, stop file {stop_path}, "
                 f"traffic range persisted: {bool(getattr(self.ctx, 'persist_range', False))}"
                 f"{', max ' + str(self.max_hours) + ' h' if self.max_hours is not None else ''})")
        if install_sigint:
            self._install_sigint()
        self._t_start = float(clock.now())
        if self.preflight_mode:
            self.toggles = self.machine = Preflight(self)
            self._seen = 0
        else:
            self._new_machine(self.initial)
        t_next = self._t_start
        try:
            while True:
                t0 = float(clock.now())
                self.t_tick = t0                # the tick's start (Preflight's press gate, `press_ok`)
                self._poll_stop(t0)
                try:
                    obs = self._with_stop(self.estimator.update())
                    self.last_obs = obs
                    self._deferred_check(obs)
                    self._log_screen(obs)
                    obs = self._with_stop(obs)
                    self._flags()
                    self.machine.step(obs)
                except KeyboardInterrupt:
                    raise
                except Exception as e:
                    self._failover("estimator.update / machine.step", e)
                    obs = self.last_obs
                self._log_cycles()
                self._flags()
                self._pump()
                self._frame_report()
                self.ticks += 1
                self._tick_timing(float(clock.now()) - t0)
                if self.on_tick is not None:
                    self.on_tick(self, obs)
                if self.machine.finished and self.toggles is not None and self.machine is self.toggles:
                    self._log_cycles()
                    self.request_stop(f"pre-flight ended: {self.toggles.outcome}")
                    self.say(f"cycle -> {SAFE_STOP} (pre-flight ended: {self.toggles.outcome})")
                    self._new_machine(SAFE_STOP)
                elif self.machine.finished:
                    if self._moving(obs):
                        self.rearms += 1
                        self.request_stop("machine ended while moving")
                        self.say(f"cycle -> {SAFE_STOP} (END while moving: never exit while moving)")
                        self._new_machine(SAFE_STOP)
                    else:
                        self.exit_reason = (self.history[-1][4] if self.history else "finished")
                        break
                t_next += self.dt
                now = float(clock.now())
                if t_next < now:
                    t_next = now                # behind: the next tick starts now (no burst)
                clock.sleep_until(t_next)
        finally:
            try:
                br.stop()
            finally:
                self._stop_poller()
                try:
                    self._frame_report(final=True)
                except Exception:
                    pass
                self._restore_sigint()
                st = self.last_obs
                self.say(f"runner: exit ({self.exit_reason or 'exception'}; "
                         f"{'game ' + st.process + '/' + st.sim if st is not None else 'no observation'}; "
                         f"{self.ticks} ticks)")
        return EXIT_OK

    def _stop_poller(self) -> None:
        p = getattr(self, "poller", None)
        if p is not None:
            p.stop(timeout=1.0)

    # ------------------------------------------------------------------ live
    @classmethod
    def live(cls, *, max_hours: float | None = None, ident: str | None = None, run_log: str | None = RUN_LOG,
             events_path: str | None = None, no_drive: str | None = None,
             preflight: bool = False) -> "MissionRunner | None":
        """The runner on the real game (§2.2). Returns None after logging the reason when the context
        cannot be built."""
        from .. import ident as _ident
        try:
            fmax = _ident.FrameMaxTracker()
        except Exception:
            fmax = None
        try:
            ctx = build_live_context(events_path, frame=fmax)
        except StartupRefused as e:
            r = cls.__new__(cls)
            r.run_log, r.out = run_log, print
            r.say(f"refused: {e}")
            r.say("runner: not started (no input was enabled)")
            return None
        from .. import screen as _screen
        return cls(ctx, ident=ident, run_log=run_log, max_hours=max_hours, no_drive=no_drive,
                   focus=_screen.focus_game, preflight=preflight,
                   frame_tracker=fmax if fmax is not None else _DEFAULT)


# ===================================================================== §3.7 E11 frame poller (rd13)
# P: the smallest positive interval time.sleep takes on Windows (CPython >= 3.11 sleeps on a high-resolution
# waitable timer whose due time is in 100 ns units): the platform's shortest sleep (§3.7 "Poll period"). The
# realized period is what the timer gives (about 1 ms); the bound uses the measured read times only.
POLL_SLEEP_S = 1e-7


# §3.2 rd15: the E7 box's mirror fore-aft extent (m ahead of the rear axle), carried into ctx.rig_dims
MIRROR_EXTENT = ("mirror_rear", "mirror_front")


def press_ok(t_tick: float, now: float, T: float | None, dt: float, refused: bool) -> bool:
    """executor.Drive._press_ok's rule (rd13, P6): a Body pulse may start at `now` (the end of the tick, after
    its last send) when the next tick's first read (t_tick + dt) comes at least T_frame,max after it, so a
    frame has applied the press by that read; after a refusal the next tick presses anyway (no starvation).
    T unknown: no gate."""
    return T is None or (float(now) - float(t_tick)) + float(T) <= float(dt) + 1e-12 or bool(refused)


def live_bridge(bridge) -> bool:
    """True only for the real shared-memory bridge (`shm.Bridge`), by its class's module and name."""
    cls = type(bridge)
    return bridge is not None and cls.__module__ == "ets2bot.shm" and cls.__name__ == "Bridge"


class FramePoller:
    """§3.7 "What feeds it" (rd13, decision): the per-frame source of T_frame,max. A daemon thread
    reads `bridge.frame_counter()` in a loop with `time.perf_counter()` around each read and feeds
    `tracker.update(frame, t)` (ident.FrameMaxTracker, no write_tick_ms) on every read, so the tracker's bound
    of an interval F -> F+1 is the read bracket: (the read first showing F+1) - (the last read before F was
    first seen). A read showing a value already seen is timed at its start and a read showing a new value at
    its end: each is the conservative end of the role it can play in a bracket. (A read that is the only one
    showing its frame is timed at its end and also starts the next-but-one bracket, which it can shorten by
    at most its own duration, logged as `read_max_s`; that needs a frame shorter than two poll periods.)
    Between reads it sleeps POLL_SLEEP_S. Each poll holds the interpreter lock for a few microseconds
    (`poll_max_s`, read + update); it runs for the whole live run, so the executor's E11 benchmark measures
    dt_r with it running (§2.3.6 (b)). Only the live runner starts one: sim and tests keep the tracker's seed
    (frame.json), never a tracker fed with sim ticks (§3.7)."""

    def __init__(self, bridge, tracker, *, clock: Callable[[], float] = time.perf_counter,
                 sleep: Callable[[float], None] = time.sleep, period: float = POLL_SLEEP_S) -> None:
        self.bridge, self.tracker = bridge, tracker
        self._clock, self._sleep, self.period = clock, sleep, float(period)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.polls = 0
        self.changes = 0
        self.read_max_s = 0.0                  # longest frame_counter() read
        self.poll_max_s = 0.0                  # longest read + tracker update (the lock-held part)
        self.gap_max_s = 0.0                   # longest interval between two read starts (the realized period)
        self.t_first: float | None = None
        self.t_last: float | None = None
        self.error: str | None = None
        self._last_f: int | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="e11-frame-poller", daemon=True)
        self._thread.start()

    def stop(self, timeout: float | None = None) -> None:
        self._stop.set()
        th = self._thread
        if th is not None and th is not threading.current_thread():
            th.join(timeout)

    @property
    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def step(self) -> int:
        """One poll: read, feed, account. Returns the frame read."""
        clock = self._clock
        t0 = clock()
        f = int(self.bridge.frame_counter())
        t1 = clock()
        new = f != self._last_f
        self._last_f = f
        self.tracker.update(f, t1 if new else t0)
        t2 = clock()
        if self.t_last is not None:
            self.gap_max_s = max(self.gap_max_s, t0 - self.t_last)
        else:
            self.t_first = t0
        self.t_last = t0
        self.read_max_s = max(self.read_max_s, t1 - t0)
        self.poll_max_s = max(self.poll_max_s, t2 - t0)
        self.polls += 1
        self.changes += int(new)
        return f

    def _run(self) -> None:
        try:
            while not self._stop.is_set():
                self.step()
                self._sleep(self.period)
        except Exception as e:                 # the poller must never end the run: the tracker keeps its value
            self.error = repr(e)

    def stats(self) -> dict:
        tr = self.tracker
        span = (self.t_last - self.t_first) if (self.t_first is not None and self.t_last is not None) else None
        return {"polls": self.polls, "frame_changes": self.changes, "intervals": getattr(tr, "n", None),
                "skipped": getattr(tr, "n_skipped", None), "measured_max_s": getattr(tr, "measured_max", None),
                "T_frame_max": getattr(tr, "T_frame_max", None), "seed_s": getattr(tr, "seed", None),
                "read_max_s": self.read_max_s, "poll_max_s": self.poll_max_s, "gap_max_s": self.gap_max_s,
                "period_mean_s": (span / (self.polls - 1)) if (span is not None and self.polls > 1) else None,
                "error": self.error}


# ===================================================================== §6.4 step 0 toggle pre-flight
PREFLIGHT = "S_PREFLIGHT"


# rd9 (§3.7 Body, §5 E10): Body's `toggle_confirm` timing records carry their definition; this is the clock
# its `unit` names ("s (game simulation time, stops while paused)": paused_simulation_time_us)
RD9_CLOCK = "game simulation time"


def rd9_sample(d) -> bool:
    """rd9: an E10 toggle sample is a record of P6's pulse Body, `what` toggle_confirm, with `fold` true, the
    press reported applied by the plugin (`applied` true) and dt in game simulation time (its `unit`), finite
    and >= 0. Anything else (wall time, old-log seeds, a press never reported applied) is not a sample."""
    if not isinstance(d, dict):
        return False
    dt = d.get("dt_s", d.get("dt"))
    return (d.get("what") == "toggle_confirm" and d.get("fold") is True and d.get("applied") is True
            and RD9_CLOCK in str(d.get("unit") or "") and isinstance(dt, (int, float))
            and not isinstance(dt, bool) and math.isfinite(float(dt)) and float(dt) >= 0.0)


def _sample_def(key: str, d: dict, log_id) -> dict:
    """The stored definition of one sample (from Body's record): what rd9_sample checks, plus its log id."""
    return {"dt_s": float(d.get("dt_s", d.get("dt"))), "key": key, "what": d.get("what"), "fold": d.get("fold"),
            "applied": d.get("applied"), "unit": d.get("unit"), "log_id": log_id}


class _EventIndex:
    """Body toggle_confirm records by event-log id (`<run>#<seq>` -> <events_dir>/<run>.jsonl), each file
    read once."""

    def __init__(self, events_dir: str | None) -> None:
        self.dir = events_dir
        self._files: dict[str, dict] = {}

    def get(self, log_id) -> dict | None:
        if not isinstance(log_id, str) or "#" not in log_id or not self.dir:
            return None
        run = log_id.split("#", 1)[0]
        recs = self._files.get(run)
        if recs is None:
            import json
            recs = {}
            try:
                with open(os.path.join(self.dir, run + ".jsonl"), encoding="utf-8") as f:
                    for ln in f:
                        try:
                            r = json.loads(ln)
                        except ValueError:
                            continue
                        if r.get("kind") == "timing" and (r.get("data") or {}).get("what") == "toggle_confirm":
                            recs[r.get("id")] = r
            except OSError:
                pass
            self._files[run] = recs
        return recs.get(log_id)


def conformant_samples(knowledge, key: str, events_dir: str | None = None, index: "_EventIndex | None" = None
                       ) -> tuple[list[dict], list[dict], int]:
    """(rd9 samples of `key` with their definitions, the stored samples excluded with why, stored count). A
    record with per-sample definitions (`samples`) is judged by them; one without (written before they were
    stored) by the Body records its evidence names (event-log ids resolved in `events_dir`). A stored sample
    whose definition cannot be found does not count."""
    try:
        val = knowledge.get("ui_timing").get(key) or {}
    except Exception:
        return [], [], 0
    stored = int(val.get("n") or 0)
    if isinstance(val.get("samples"), list):
        ok = [dict(x) for x in val["samples"] if rd9_sample(x)]
        bad = [dict(x, why="definition not rd9") for x in val["samples"] if not rd9_sample(x)]
        bad += [dict(x) for x in val.get("excluded") or []]
        extra = stored - len(val["samples"])
        if extra > 0:
            bad.append({"n": extra, "why": "stored without a per-sample definition"})
        return ok, bad, stored
    idx = index if index is not None else _EventIndex(events_dir)
    try:
        ev = knowledge.evidence("ui_timing", key)
    except Exception:
        ev = []
    ids: list = []
    for e in ev:
        pr = e.get("predicates") or {}
        for i in (list(pr.get("log_ids")) if pr.get("log_ids") else [e.get("log_id")]):
            if i is not None and i not in ids:
                ids.append(i)
    ok, seen = [], set()
    for i in ids:
        r = idx.get(i)
        d = (r or {}).get("data") or {}
        if r is not None and d.get("key") == key and rd9_sample(d) and i not in seen:
            seen.add(i)
            ok.append(_sample_def(key, d, i))
    bad = []
    if stored > len(ok):
        bad.append({"n": stored - len(ok), "why": "no rd9 Body record found for it (event-log ids of its evidence)"})
    return ok, bad, stored


def toggle_windows(knowledge=None) -> dict:
    """Body's E10 windows (§3.7 Loaders): ident.load_toggle_latency of the knowledge root's ui_timing file,
    passed straight to Body ({"toggle.<name>.<target>": {max_s, n, median}}; Body keeps a key as a window only
    at n >= 59). One source: the loader's n is the count of a record's `samples_s`, and the pre-flight keeps
    only rd9 samples there (`Preflight._store`; a record it finds with other samples is rewritten at its
    check, those kept under `excluded`), so it is the rd9 n."""
    from .. import ident
    return ident.load_toggle_latency(knowledge.path("ui_timing") if knowledge is not None else None)


def _on(tel, name: str) -> bool:
    try:
        return int(getattr(tel, name, 0) or 0) != 0
    except (TypeError, ValueError):
        return False


class _Series:
    """One toggle series of the pre-flight: its E10 keys, the observed state, and `step(state)` -> the
    BodyCommand field and value of the next pulse and the (input, target) that pulse confirms."""

    def __init__(self, name: str, keys: tuple, observe: Callable, step: Callable) -> None:
        self.name, self.keys, self.observe, self.step = name, keys, observe, step


def preflight_series() -> list[_Series]:
    """§6.4 step 0 order: left and right blinker (on, off), the hazard (on, off; rd14), the light cycle steps,
    engine off and on, the parking brake last (release, then apply at once). Each series ends in its starting
    state. The targets are Body's (§3.7 module docstring "Targets"). engineelect.electric is not a declared
    key: Body samples it in the engine series when the game's engineelect also switches the electrics off
    (it does, live), and a series also waits for every key Body sampled in it."""
    from ..body import LIGHT_NEXT, light_state, toggle_key

    def blinker(side: str, inp: str) -> _Series:
        return _Series(inp, (toggle_key(inp, "on"), toggle_key(inp, "off")),
                       lambda tel: "on" if _on(tel, inp) else "off",
                       lambda st: (("blinker", side), (inp, "on")) if st == "off"
                       else (("blinker", "off"), (inp, "off")))

    return [
        blinker("left", "lblinker"),
        blinker("right", "rblinker"),
        # rd14 (§3.7, §6.4 step 0): the hazard is commanded, so its keys are sampled too
        _Series("flasher4way", (toggle_key("flasher4way", "on"), toggle_key("flasher4way", "off")),
                lambda tel: "on" if _on(tel, "hazard") else "off",
                lambda st: (("hazard", True), ("flasher4way", "on")) if st == "off"
                else (("hazard", False), ("flasher4way", "off"))),
        _Series("light", tuple(toggle_key("light", s) for s in ("parking", "low", "off")), light_state,
                lambda st: (("lights", LIGHT_NEXT[st]), ("light", LIGHT_NEXT[st]))),
        # off = engineelect (stops a running engine, the electrics stay on); on = the starter `engine`
        _Series("engine", (toggle_key("engineelect", "off"), toggle_key("engine", "on")),
                lambda tel: "on" if _on(tel, "engine_enabled") else "off",
                lambda st: (("engine", False), ("engineelect", "off")) if st == "on"
                else (("engine", True), ("engine", "on"))),
        _Series("parkingbrake", (toggle_key("parkingbrake", "off"), toggle_key("parkingbrake", "on")),
                lambda tel: "on" if _on(tel, "parking_brake") else "off",
                lambda st: (("parking_brake", False), ("parkingbrake", "off")) if st == "on"
                else (("parking_brake", True), ("parkingbrake", "on"))),
    ]


class _BodyLogTee:
    """Body's `log` during the pre-flight: forwards every record, and hands each `toggle_confirm` timing
    record (Body's own key, dt and fold decision) and its event-log id to the pre-flight."""

    def __init__(self, inner, sink: Callable) -> None:
        self.inner, self.sink = inner, sink

    def emit(self, kind: str, state, **data):
        r = self.inner.emit(kind, state, **data) if self.inner is not None else None
        if kind == "timing" and data.get("what") == "toggle_confirm":
            self.sink(dict(data), getattr(self.inner, "last_id", None))
        return r

    def __getattr__(self, name):
        return getattr(self.inner, name)


class Preflight:
    """§6.4 step 0 toggle pre-flight (decision, §5 E10, OF29), the runner's `--preflight` mode.

    Takes the machine's place in the runner loop (attributes `state`, `history`, `finished`, `skill`,
    `step(obs)`); the runner still writes the flags and pumps every tick (§2.2). Phases:
      * S_BOOT: the P9a boot skill until it verifies RUNNING and LIVE (a run starts from the paused game);
      * check (LIVE, once E5 has a verdict): v = 0 (E5 standstill), parking brake on, electric power on,
        blinkers off, bridge alive, a T_frame,max for the press (the hazard may be on: rd14's safe stop on
        the carriageway leaves it on; its series then runs off, on). Not met: it ends, no pulse;
      * S_PREFLIGHT(<series>): per series (`preflight_series`), one toggle at a time: the BodyCommand differs
        from the starting state in one field and `ctx.body.update` pulses it (Body's rule: `bridge.press(
        name, T_frame,max)`, latency in game simulation time from the press the plugin reports applied to
        telemetry confirmation). Each `toggle_confirm` record Body folds (`fold` true) is added to
        knowledge `ui_timing` key toggle.<input>.<target> (max_s / n / samples_s) at the next tick with
        no button down, so an interrupted run keeps its samples and no press is stretched by the write
        (a held file is P8 Knowledge's own retry: it keeps the sample and writes it late; any write error
        that still reaches the pre-flight ends it, no second retry here). Keys outside the series that Body samples on the way (engineelect.
        electric: the game's engineelect also switches the electrics off) are stored the same way. A series whose keys all hold n >= 59 (N_TOL, the 95/95 rule) is
        skipped, and a series ends, in its starting state, once they do. Parking brake last: released,
        then applied at once; at the first tick without an E5 standstill the series stops with the brake
        applied (a release still pending is dropped, `body.clear`, and the brake commanded on).
    It ends (`finished`) when done, on the stop request (data/STOP, max-hours), a latched Body fault, the
    game not RUNNING or motion; the runner then runs S_SAFE_STOP (PARK_HOLD, release_all, pause) and exits.
    It never ends with a press in flight (Body pending, a button held, or a release no frame has shown).
    Inputs: only Body's toggles (Body refuses cruiectrl, accmode and laneassist) and the boot skill's UI.
    A pulse that never confirms has no window before n >= 59 (bootstrap): the pre-flight waits on it and the
    person ends the run with data/STOP (attended, §6.4)."""

    def __init__(self, runner: "MissionRunner") -> None:
        from .machine import N_TOL
        self.runner, self.ctx = runner, runner.ctx
        self.n_tol = N_TOL
        self.state = "S_BOOT"
        self.history: list[tuple] = []
        self.finished = False
        self.outcome: str | None = None
        self.skill = None
        self._boot_started = False
        self.series = preflight_series()
        self.i = 0                              # current series
        self.base = None                        # the BodyCommand of the starting state
        self.cmd = None
        self.expect: tuple | None = None        # (input, target) of the pulse in progress
        self._from = None                       # the observed state when that pulse was commanded
        self.start: dict = {}                   # series name -> starting observed state
        self.counts: dict[str, int] = {}
        self.new: dict[str, list[float]] = {}   # key -> this run's folded samples (s, simulation time)
        self.unfolded: list[dict] = []          # Body samples with fold false (not samples of the key)
        self._unwritten: dict[str, list] = {}   # key -> rd9 samples waiting for a tick without a button down
        self.write_error: str | None = None     # a knowledge write that raised: the pre-flight ends
        self._press_refused = False             # the previous update refused Body a new pulse (`press_ok`)
        self._wrote = False                     # a toggle record was written since Body last took its windows
        self.windows_set = 0
        self.press_refusals = 0
        self.lost: dict[str, int] = {}          # key -> samples of a write that raised (not stored)
        self.seen: dict[str, set] = {}          # series name -> keys Body sampled during it
        self.audit: dict[str, dict] = {}        # key -> {stored, rd9, excluded} at the check
        self._ok: dict[str, list] = {}          # key -> its rd9 samples as stored (definitions)
        self._bad: dict[str, list] = {}         # key -> its stored samples excluded (by definition)
        lp = getattr(getattr(runner.ctx, "log", None), "path", None)
        from ..eventlog import EVENTS_DIR
        self.events_dir = os.path.dirname(lp) if lp else EVENTS_DIR
        self._index = _EventIndex(self.events_dir)
        self.halt: str | None = None            # why the series stopped (motion)
        self._end: str | None = None            # the outcome, once no press is in flight
        self._quiet: tuple | None = None        # ("pumped",) then ("frame", F): the in-flight-press rule
        self._tee = None
        self.pulses = 0
        self.t_end: float | None = None         # clock time the pre-flight ended (before S_SAFE_STOP)
        self.end: dict = {}                     # series name -> observed state then

    # ------------------------------------------------------------------ machine-like surface
    def _go(self, dst: str, on: str, why: str) -> None:
        t = float(self.ctx.clock.now())
        self._emit("transition", **{"from": self.state, "to": dst, "on": on, "why": why})
        self.history.append((t, self.state, dst, on, why))
        self.state = dst

    def _finish(self, why: str) -> None:
        self._write_all()
        self.t_end = float(self.ctx.clock.now())
        try:
            tel = self._tel()
            self.end = {s.name: s.observe(tel) for s in self.series}
        except Exception:
            self.end = {}
        self.outcome = why
        self.finished = True
        self.skill = None
        body = getattr(self.ctx, "body", None)
        if self._tee is not None and body is not None and getattr(body, "log", None) is self._tee:
            body.log = self._tee.inner
        self._tee = None
        self._summary()

    def _emit(self, kind: str, **data) -> None:
        self.runner._emit(kind, self.state, source="preflight", **data)

    def step(self, obs) -> None:
        if self.finished:
            return
        stop = getattr(self.runner, "stop_reason", None)
        if self.state == "S_BOOT":
            self._boot(obs, stop)
        elif self.state == "check":
            self._check(obs, stop)
        else:
            self._sample(obs, stop)

    # ------------------------------------------------------------------ phases
    def _boot(self, obs, stop) -> None:
        if stop:
            self._finish(f"stop requested before the pre-flight: {stop}")
            return
        sk = self.runner.skills.get("boot")
        if sk is None:
            if obs.process == "RUNNING" and obs.sim == "LIVE":
                self._go("check", "verified", "RUNNING and LIVE")
                self._check(obs, stop)
            else:
                self._finish("no boot skill: the game is not LIVE")
            return
        self.skill = sk
        from ..contracts import Goal
        if not self._boot_started:
            sk.start(self.ctx, obs, Goal("STOP", None))
            self._boot_started = True
        st = sk.tick(self.ctx, obs)             # the skill's own verification (RUNNING and LIVE) ends it
        if st.state == "verified":
            self.skill = None
            self._go("check", "verified", st.why)
            self._check(obs, stop)
        elif st.state == "failed":
            self._finish(f"boot failed: {st.why}")

    def _tel(self):
        return self.ctx.bridge.read()

    def _check(self, obs, stop) -> None:
        from . import goals as G
        if stop:
            self._finish(f"stop requested: {stop}")
            return
        if obs.process != "RUNNING" or obs.sim != "LIVE":
            self._finish(f"pre-flight needs the game LIVE ({obs.process}/{obs.sim})")
            return
        still = G.standstill(obs)
        if still is None:
            return                              # E5: the pedals' settle times first (LIVE ticks)
        body, tel = self.ctx.body, self._tel()
        why = []
        if still is not True:
            why.append("v != 0 (no E5 standstill)")
        if not _on(tel, "parking_brake"):
            why.append("parking brake off")
        if not _on(tel, "electric_enabled"):
            why.append("electric power off (the light steps need it)")
        if _on(tel, "lblinker") or _on(tel, "rblinker"):
            why.append("a blinker on")
        if not self.ctx.bridge.alive(tel):
            why.append("bridge not alive")
        tf = body.t_frame_max() if callable(getattr(body, "t_frame_max", None)) else None
        if tf is None:
            why.append("no T_frame,max (E11): Body has no press length")
        if body.pending() or body.faults():
            why.append(f"Body not idle (pending {list(body.pending())}, faults {[f.name for f in body.faults()]})")
        if why:
            self._finish("pre-flight preconditions not met: " + "; ".join(why))
            return
        from ..body import light_state
        from ..contracts import BodyCommand
        # the hazard keeps its observed state (rd14: a safe stop on the carriageway leaves it on)
        self.base = BodyCommand(blinker="off", lights=light_state(tel), engine=_on(tel, "engine_enabled"),
                                parking_brake=True, hazard=_on(tel, "hazard"))
        self.cmd = self.base
        keys = list(dict.fromkeys([k for s in self.series for k in s.keys]
                                  + [k for k in self._records() if str(k).startswith("toggle.")]))
        for s in self.series:
            self.start[s.name] = s.observe(tel)
        recs = self._records()
        for k in keys:
            ok, bad, n = conformant_samples(self.ctx.knowledge, k, index=self._index)
            self.counts[k] = len(ok)
            self._ok[k], self._bad[k] = ok, bad
            self.audit[k] = {"stored": n, "rd9": len(ok), "excluded": bad}
            val = (recs.get(k) or {})
            if n and (not isinstance(val.get("samples"), list) or len(ok) != n):
                self._store(k, ok, bad, why="rd9: stored samples judged by their recorded definition")
        self._emit("knowledge", what="E10 toggle samples at the pre-flight start (rd9)", audit=self.audit)
        if self._wrote:
            self._set_windows()
        self._tee = _BodyLogTee(getattr(body, "log", None), self._on_sample)
        body.log = self._tee
        self.runner.say("pre-flight: start (rd9 samples) " + ", ".join(
            f"{k} n={n}" + (f" (stored {self.audit[k]['stored']})" if self.audit[k]["stored"] != n else "")
            for k, n in self.counts.items())
                        + f" (n >= {self.n_tol} wanted; starting state {self.start}; T_frame,max {tf:.4f} s)")
        self._next_series(tel)

    def _records(self) -> dict:
        kn = getattr(self.ctx, "knowledge", None)
        try:
            return kn.get("ui_timing") if kn is not None else {}
        except Exception:
            return {}

    def _done(self, s: _Series) -> bool:
        keys = set(s.keys) | self.seen.get(s.name, set())
        return all(self.counts.get(k, 0) >= self.n_tol for k in keys)

    def _next_series(self, tel) -> None:
        while self.i < len(self.series) and self._done(self.series[self.i]) \
                and self.series[self.i].observe(tel) == self.start[self.series[self.i].name]:
            self.i += 1
        if self.i >= len(self.series):
            self._end = f"done: every toggle key holds n >= {self.n_tol}"
            self._go(PREFLIGHT, "verified", self._end)
            return
        s = self.series[self.i]
        self._go(f"{PREFLIGHT}({s.name})", "series", f"{s.name}: keys {list(s.keys)}")

    def _sample(self, obs, stop) -> None:
        from . import goals as G
        body = self.ctx.body
        now = float(self.ctx.clock.now())
        if obs.process != "RUNNING":
            self._finish(f"game not running ({obs.process})")
            return
        tel = self._tel()
        pub = [h for h in (getattr(self.runner, "_held_pub", None) or []) if str(h).startswith("button")]
        if not pub and not body.held(now):
            # the file write is the pre-flight's only long computation: never while a button is down (none
            # published by the runner's last pump, none Body still holds), so a press stays T_frame,max long
            # (§3.7 Body: no long computation unless `held` is empty; OF29)
            self._write_all()
        if self.write_error is not None and self._end is None:
            self._end = f"knowledge write failed: {self.write_error}"
            self.cmd, self.expect = self.base, None
        faults = list(body.faults() or ())
        if faults and self._end is None:
            self._end = f"Body latched {[f.name for f in faults]}: a pulse stayed unconfirmed past its window"
            self.cmd, self.expect = self.base, None
        if stop and self._end is None:
            self._end = f"stop requested: {stop}"
            self.cmd, self.expect = self.base, None
        s = self.series[self.i] if self.i < len(self.series) else None
        if obs.sim == "LIVE" and s is not None:
            still = G.standstill(obs)
            moving = (still is not True) if s.name == "parkingbrake" else (still is False)
            if moving and self.halt is None:
                self.halt = (f"v != 0 in the {s.name} series (E5 standstill {still}): the series stops with "
                             "the parking brake applied")
                self.runner.say(f"pre-flight: {self.halt}")
                self.cmd, self.expect = self.base, None
                if "parkingbrake" in body.pending() and not _on(tel, "parking_brake"):
                    body.clear("parkingbrake")  # a pending release is never re-pulsed by Body: drop it
                if self._end is None:
                    self._end = self.halt
        if self._end is not None:
            self.cmd = self.base
            self._update_body(body)
            if self._quiet_now(body, tel, now):
                self._finish(self._end)
            return
        if obs.sim == "LIVE" and not body.pending():
            st = s.observe(tel)
            if self.expect is not None and (st == self.expect[1]
                                            or (self.expect[0] == "light" and st != self._from)):
                self.expect = None              # confirmed (a light step: any change of the observed state)
            if self.expect is None:
                if self._done(s) and st == self.start[s.name]:
                    self.cmd = self.base
                    self.i += 1
                    self._next_series(tel)
                    if self._end is not None:
                        self._update_body(body)
                        return
                    s = self.series[self.i]
                    st = s.observe(tel)
                (field, value), self.expect = s.step(st)
                self._from = st
                self.cmd = dataclasses.replace(self.base, **{field: value})
                self.pulses += 1
        self._update_body(body)

    def _update_body(self, body) -> None:
        """Body's update as the step's last act (nothing but the runner's pump follows it), at the clock time
        of the call, so the press time is taken at the end of the tick as executor.Drive does (rd13, P6); a
        new pulse only where `press_ok` allows it (Body.update `press`)."""
        import inspect
        now = float(self.ctx.clock.now())
        t_tick = getattr(self.runner, "t_tick", None)
        fn = getattr(body, "t_frame_max", None)
        T = fn() if callable(fn) else None
        ok = True if t_tick is None else press_ok(t_tick, now, T, self.runner.dt, self._press_refused)
        if not ok:
            self.press_refusals += 1
        self._press_refused = not ok
        try:
            takes = "press" in inspect.signature(body.update).parameters
        except (TypeError, ValueError):
            takes = False
        if takes:
            body.update(now, self.cmd, press=ok)
        else:
            body.update(now, self.cmd)

    def _quiet_now(self, body, tel, now: float) -> bool:
        """No press in flight, the parking brake on: nothing pending, no button down, then (Body's release
        rule) the update after the release pump and a read showing a newer frame than that update's."""
        quiet = not body.pending() and not body.held(now) and _on(tel, "parking_brake")
        if not quiet:
            self._quiet = None
            return False
        frame = getattr(tel, "frame", None)
        if self._quiet is None:
            self._quiet = ("pumped",)
            return False
        if self._quiet[0] == "pumped":
            self._quiet = ("frame", frame)
            return False
        return frame is None or self._quiet[1] is None or int(frame) > int(self._quiet[1])

    # ------------------------------------------------------------------ samples
    def _on_sample(self, d: dict, log_id) -> None:
        key = d.get("key")
        if not isinstance(key, str) or not rd9_sample(d):
            self.unfolded.append({"key": key, "dt": d.get("dt"), "fold": d.get("fold"), "applied": d.get("applied"),
                                  "unit": d.get("unit"), "why": "not an rd9 sample"})
            return
        if self.i < len(self.series):
            self.seen.setdefault(self.series[self.i].name, set()).add(key)
        self.new.setdefault(key, []).append(float(d["dt"]))
        # stored at the next tick without a button down (`_sample`)
        self._unwritten.setdefault(key, []).append(_sample_def(key, d, log_id))

    def _write(self, key: str) -> None:
        """Add the key's waiting samples to knowledge ui_timing, after its rd9 samples already stored;
        `counts` is the stored rd9 n."""
        pend = self._unwritten.get(key) or []
        if not pend:
            return
        if key not in self._ok:                 # a key first sampled now (none stored at the check)
            self._ok[key], self._bad[key], _n = conformant_samples(self.ctx.knowledge, key, index=self._index)
        self._store(key, self._ok[key] + pend, self._bad[key], why="§6.4 step 0 toggle pre-flight: Body rd9 samples")

    def _store(self, key: str, samples: list[dict], excluded: list[dict], why: str) -> None:
        """Write the key's record: its rd9 samples (with their definitions) and the stored samples excluded
        (by definition, with why; kept in the record, not deleted)."""
        pend = self._unwritten.get(key)
        kn = getattr(self.ctx, "knowledge", None)
        if kn is None:
            self.counts[key] = len(samples)
            if pend is not None:
                pend.clear()
            return
        dts = [x["dt_s"] for x in samples]
        value = {"max_s": max(dts) if dts else None, "n": len(samples), "samples_s": dts, "samples": samples,
                 "excluded": excluded, "unit": "s (game simulation time, stops while paused)",
                 "what": f"toggle confirmation {key[len('toggle.'):]} (Body toggle_confirm, §3.7)",
                 "how": "rd9 samples only (Body toggle_confirm: fold, applied, game simulation time; `samples` "
                        "holds each one's definition), maximum observed"}
        try:
            kn.put("ui_timing", key, value,
                   {"log_id": samples[-1]["log_id"] if samples else None, "t_clock": float(self.ctx.clock.now()),
                    "state": self.state, "predicates": {"why": why, "n": len(samples),
                                                        "added": [x["log_id"] for x in (pend or [])],
                                                        "excluded": len(excluded)}})
        except Exception as e:
            # P8 Knowledge retries a held file itself (put no longer raises for it): an error here is another
            # failure, so no retry; the samples are counted as lost and the pre-flight ends (`_sample`)
            n_lost = len(pend or [])
            self.lost[key] = self.lost.get(key, 0) + n_lost
            self.write_error = f"ui_timing put of {key} raised {e!r}"
            self._emit("error", why=f"{self.write_error}: {n_lost} sample(s) not stored; the pre-flight ends")
            if pend is not None:
                pend.clear()
            return
        self.counts[key] = len(samples)
        self._wrote = True
        self._ok[key], self._bad[key] = list(samples), list(excluded)
        if pend is not None:
            pend.clear()

    def _write_all(self) -> None:
        for k in list(self._unwritten):
            self._write(k)
        if self._wrote:
            self._set_windows()

    def _set_windows(self) -> None:
        """P6 Body.set_windows(ident.load_toggle_latency()) after the knowledge writes of toggle samples, so a
        key that just reached n >= 59 is Body's window at once (the S_SAFE_STOP after the pre-flight
        included). Body without it: the windows stay those it was built with."""
        self._wrote = False
        fn = getattr(self.ctx.body, "set_windows", None)
        if not callable(fn):
            return
        try:
            fn(toggle_windows(self.ctx.knowledge))
            self.windows_set += 1
        except Exception as e:
            self._emit("error", why=f"Body.set_windows(ident.load_toggle_latency()) raised {e!r}")

    def table(self) -> dict[str, dict]:
        """{key: {n, max_s, median_s, new}}: n / max / median over every stored sample of the key (knowledge
        ui_timing after the run) and this run's folded count."""
        import statistics
        keys = list(dict.fromkeys([k for s in self.series for k in s.keys] + sorted(self.counts)))
        out = {}
        for k in keys:
            ok, _bad, _n = conformant_samples(self.ctx.knowledge, k, index=self._index)
            smp = [x["dt_s"] for x in ok]
            out[k] = {"n": len(smp), "max_s": max(smp) if smp else None,
                      "median_s": statistics.median(smp) if smp else None, "new": len(self.new.get(k, []))}
        return out

    def _summary(self) -> None:
        try:
            tab = self.table()
        except Exception as e:
            self._emit("error", why=f"pre-flight summary failed: {e!r}")
            return
        self._emit("knowledge", what="E10 toggle pre-flight", outcome=self.outcome, pulses=self.pulses,
                   table=tab, unfolded=self.unfolded, lost=self.lost, write_error=self.write_error)
        lost = sum(self.lost.values())
        if self.start:
            same = self.end == self.start
            self.runner.say(f"pre-flight: end state {self.end} " + ("= starting state" if same else
                                                                     f"!= starting state {self.start}"))
        self.runner.say(f"pre-flight: {self.outcome} ({self.pulses} pulses, {len(self.unfolded)} not folded"
                        + (f", {lost} sample(s) not stored: {self.write_error}" if lost else "") + ")")
        for k, d in tab.items():
            mx = "n/a" if d["max_s"] is None else f"{float(d['max_s']):.4f}"
            md = "n/a" if d["median_s"] is None else f"{float(d['median_s']):.4f}"
            self.runner.say(f"pre-flight: {k}: n {d['n']} (+{d['new']}), max {mx} s, median {md} s")


def finite_or_none(x) -> float | None:
    """Helper for argument parsing: a finite positive number, else None."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) and v > 0 else None
