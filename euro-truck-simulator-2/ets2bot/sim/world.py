"""The simulated game: plant + traffic + map surface + event ring, stepped in 60 Hz frames.

Frame order (as in the game with the ets2auto plugin):
  1. frame start: read the published control block (SimBridge.control_frame), queue button edges
     (blinkers, parking brake, engine, lights) and act on the queued presses whose toggle delay has
     run out, feed throttle / brake / steering to the plant;
  2. physics: plant.step, traffic.step;
  3. checks: per-wheel paved surface, rig footprint vs AI / parked boxes -> gameplay events;
  4. frame end: publish the telemetry struct (what SimBridge.read() copies), metrics hook.

Frame times (SDK scssdk_telemetry_event.h: per frame, PAUSED / STARTED if changed, then FRAME_START
with render_time / simulation_time / paused_simulation_time, then the channel callbacks): a frame's
block carries the times its own step simulated to, with the state after that step. A running frame
advances all three by its step; a paused frame takes no physics step, so render and simulation time
advance ("changes even if the physics simulation is currently paused") and paused_simulation_time does
not ("stops when the physics simulation is paused"): the first paused frame carries the same
paused_simulation_time as the last running frame. The initial snapshot (before any frame) precedes the
first frame by one frame step. write_tick_ms is the frame's end on the simulated timeline.

Gameplay events written to the telemetry event ring (Bridge.new_events() reads them):
  * `player.fined` `fine.offence=crash;fine.amount=220;` on each new contact with a vehicle
    (id, keys and amount as logged by the plugin in the real game: game.log.txt);
  * `player.fined` `fine.offence=red_signal;fine.amount=200;` when the truck's front axle passes
    a red light's stop position (amount from the same log);
  * `sim.off_paved` `wheel=<i>;x=..;z=..;` when a wheel leaves the paved surface (sim only;
    the game has no such event). Wheel indices: truck wheels first, then trailer wheels.

Toggle delays (input-to-telemetry, P12's live E10 pre-flight, data/ui_timing.json):
  * a toggle press (rising edge at a frame start, the frame that applies the control seq) acts at the
    first frame whose paused simulation time is at least the press frame's plus its delay D; the state
    changes then (telemetry and physics alike), so paused frames do not count and a later press is
    evaluated against the state at its own acting frame;
  * D per (input, target), the E10 key `toggle.<input>.<target>` with Body's targets (§3.7): the
    input's own state after the press (blinkers, parking brake, hazard `on` | `off`), engineelect `off`
    (stops a running or starting engine) | `electric` (electrics on), engine `on`, light the next state
    of the cycle. The target is taken from the state at the press;
  * the mode picks D from that key's record (`ToggleDelays`): `median` (default) the median of its
    samples; `max` its max_s, Body's 95/95 window (the worst case: a pending toggle's live_held stays
    below it); `sample` a draw from its samples, seeded per run (`toggle_seed`);
  * a press with no key or no record of its own (lighton / lightoff, engineelect switching the
    electrics off with the engine off; any key before the pre-flight has sampled it) takes the same
    statistic of the pooled samples of the non-engine toggles: one press-to-telemetry pipeline, the
    population ENGINE_START is measured against. The records are read when the world is built;
  * the samples are Body's upper bounds (§3.7: from the last read before the applied press to the first
    read showing the state), so they include the pre-flight's read bracket and D is the late end of the
    game's delay: a run's Body sample is D plus its own read bracket.
  * No records: D = 0 (the press acts at its frame) and the source says so.

Engine and electrics (the game's behaviour, P12's live E10 pre-flight):
  * `engineelect` with the engine running (or starting) stops it and switches the electrics off;
    with the engine off it toggles the electrics;
  * `engine` with the electrics on and the engine off starts it: the press acts after its toggle delay
    (above), then engine_enabled shows 1 at the first frame at least ENGINE_START after that, counted
    in paused simulation time (no progress in paused frames); with the electrics off it does nothing.
    The engine key's record is the whole press-to-running time, so its delay is the record's statistic
    less ENGINE_START, and the start is added on top: median 1.3166 s, max 1.35 s, as recorded;
  * ENGINE_START (`engine_start_delay`) is taken from the measured E10 records in
    data/ui_timing.json: the Hodges-Lehmann shift (median of all pairwise differences) of the
    `toggle.engine.on` samples over the pooled samples of the other toggles. Both come from the same
    pre-flight, so the shared press-to-telemetry pipeline and read bracket cancel and the shift is the
    start itself (1.25 s from the record).
"""
from __future__ import annotations

import ctypes
import json
import math
import os
from dataclasses import dataclass

import numpy as np

from ..shm import E2A_MAX_EVENTS, Telemetry
from .bridge import SimBridge, input_names
from .clock import SimClock
from .plant import Pedals, Plant, PlantState, fwd, right
from .rig import load_rig
from .traffic import TrafficSim, rect

TAU = 2.0 * math.pi
UI_TIMING = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                         "data", "ui_timing.json")
CRASH_FINE = 220            # game.log.txt: "player.fined fine.offence=crash;fine.amount=220;"
RED_SIGNAL_FINE = 200       # game.log.txt: "player.fined fine.offence=red_signal;fine.amount=200;"


@dataclass
class StartPose:
    x: float
    z: float
    heading: float              # fraction, SDK convention
    v: float = 0.0
    trailer_heading: float | None = None      # default: in line with the truck
    delta: float = 0.0
    gear: int = 0
    parking_brake: bool = False
    engine: bool = True


ENGINE_KEY = "engine.on"
TOGGLE_DELAY_MODES = ("median", "max", "sample")
# inputs whose press changes a toggle state (the sim's `_act`); other inputs are logged only
TOGGLES = ("lblinker", "rblinker", "flasher4way", "parkingbrake", "engineelect", "engine", "lighton",
           "lightoff", "light")


_RECORDS: dict = {}          # (path, mtime_ns, size) -> toggle_records result (the file is read once per version)


def toggle_records(path: str = UI_TIMING) -> tuple[dict[str, tuple[np.ndarray, float]], str]:
    """{"<input>.<target>": (samples s, max_s)} of the E10 `toggle.*` records that hold samples, and their
    source; ({}, why) when there are none."""
    try:
        st = os.stat(path)
        tag = (os.path.abspath(path), st.st_mtime_ns, st.st_size)
    except OSError as e:
        return {}, f"no E10 records ({type(e).__name__}: {e})"
    if tag not in _RECORDS:
        _RECORDS[tag] = _read_toggle_records(path)
    rec, src = _RECORDS[tag]
    return {k: (a.copy(), mx) for k, (a, mx) in rec.items()}, src


def _read_toggle_records(path: str) -> tuple[dict[str, tuple[np.ndarray, float]], str]:
    try:
        with open(path, encoding="utf-8") as f:
            rec = json.load(f)["records"]
        out = {}
        for k, v in rec.items():
            val = (v or {}).get("value") or {}
            s = val.get("samples_s")
            if not k.startswith("toggle.") or not s:
                continue
            a = np.asarray(s, float)
            mx = val.get("max_s")
            out[k[len("toggle."):]] = (a, float(a.max() if mx is None else mx))
    except (OSError, KeyError, ValueError, TypeError, AttributeError) as e:
        return {}, f"no E10 records ({type(e).__name__}: {e})"
    if not out:
        return {}, f"no E10 records ({os.path.basename(path)}: no toggle samples)"
    return out, os.path.basename(path)


def engine_start_delay(path: str = UI_TIMING) -> tuple[float | None, str]:
    """(engine start delay in s of paused simulation time, its source) from the E10 records (module
    docstring); (None, why) when the records are missing."""
    rec, src = toggle_records(path)
    if ENGINE_KEY not in rec:
        return None, f"no E10 engine record ({src})"
    eng = rec[ENGINE_KEY][0]
    others = [a for k, (a, _) in rec.items() if k != ENGINE_KEY]
    if not others:
        return None, "no E10 record of another toggle"
    inst = np.concatenate(others)
    d = float(np.median(np.subtract.outer(eng, inst)))
    return d, (f"{src}: Hodges-Lehmann shift of toggle.engine.on (n {len(eng)}) over the "
               f"other toggles (n {len(inst)})")


class ToggleDelays:
    """Input-to-telemetry delay D of each toggle press (module docstring "Toggle delays"): per (input,
    target) from its E10 record, else the pooled non-engine records; `mode` median | max | sample,
    `seed` the per-run seed of `sample`."""

    def __init__(self, mode: str = "median", seed: int | None = None, path: str = UI_TIMING) -> None:
        if mode not in TOGGLE_DELAY_MODES:
            raise ValueError(f"toggle delay mode {mode!r}: one of {TOGGLE_DELAY_MODES}")
        self.mode, self.seed = mode, seed
        self.rec, self.source = toggle_records(path)
        self.engine_start, self.engine_start_source = engine_start_delay(path)
        others = [k for k in self.rec if k != ENGINE_KEY]
        self.pool = ((np.concatenate([self.rec[k][0] for k in others]), max(self.rec[k][1] for k in others))
                     if others else None)
        self._rng = np.random.default_rng(seed) if mode == "sample" else None

    def _stat(self, samples: np.ndarray, mx: float) -> float:
        if self.mode == "median":
            return float(np.median(samples))
        if self.mode == "max":
            return float(mx)
        return float(samples[self._rng.integers(len(samples))])

    def delay(self, name: str, target: str | None) -> tuple[float, str]:
        """(D in s of paused simulation time, the record used: its key, "pooled" or "none"). For engine.on
        D is the press's share: the record less ENGINE_START, which the world adds on top."""
        key = f"{name}.{target}" if target else None
        if key in self.rec:
            (a, mx), used = self.rec[key], key
        elif self.pool is not None:
            (a, mx), used = self.pool, "pooled"
        else:
            return 0.0, "none"
        d = self._stat(a, mx)
        if key == ENGINE_KEY and used == key and self.engine_start is not None:
            d = max(d - self.engine_start, 0.0)
        return d, used

    def describe(self) -> dict:
        return {"mode": self.mode, "seed": self.seed, "source": self.source,
                "keys": sorted(self.rec), "pooled_n": 0 if self.pool is None else int(len(self.pool[0]))}


def _poly_overlap(a: np.ndarray, b: np.ndarray) -> bool:
    """Separating-axis test for two convex quadrilaterals."""
    for poly in (a, b):
        for i in range(len(poly)):
            e = poly[(i + 1) % len(poly)] - poly[i]
            n = np.array([-e[1], e[0]])
            pa, pb = a @ n, b @ n
            if pa.max() < pb.min() or pb.max() < pa.min():
                return False
    return True


def _poly_gap(a: np.ndarray, b: np.ndarray) -> float:
    """Smallest distance between two convex polygons' outlines (0 when they overlap)."""
    if _poly_overlap(a, b):
        return 0.0
    best = math.inf
    for P, Q in ((a, b), (b, a)):
        for i in range(len(Q)):
            q1, q2 = Q[i], Q[(i + 1) % len(Q)]
            d = q2 - q1
            u = np.clip(((P - q1) @ d) / max(float(d @ d), 1e-12), 0.0, 1.0)
            best = min(best, float(np.min(np.linalg.norm(P - (q1 + u[:, None] * d), axis=1))))
    return best


class ProvisionalModel(RuntimeError):
    """An ident model is the provisional fallback (architecture.md 7), not an identified plant."""


def check_models(lon, steer, allow_provisional: bool = False) -> None:
    bad = [n for n, m in (("longitudinal", lon), ("steering", steer)) if getattr(m, "provisional", False)]
    if bad and not allow_provisional:
        raise ProvisionalModel(f"provisional {' and '.join(bad)} model (data/ident/*.json missing); the simulator "
                               f"needs the identified plant (pass allow_provisional=True only for plumbing)")


class World:
    def __init__(self, start: StartPose, clock: SimClock | None = None, md=None, mapgeo=None,
                 lon=None, steer=None, mass_kg: float | None = None, snapshot_path: str | None = None,
                 speed_limit: float | None = None, check_paved: bool = True, allow_provisional: bool = False,
                 toggle_delay: str = "median", toggle_seed: int = 0) -> None:
        if lon is None or steer is None:
            from .. import ident
            lon = lon or ident.load_longitudinal()
            steer = steer or ident.load_steering()
        check_models(lon, steer, allow_provisional)
        self.provisional = bool(getattr(lon, "provisional", False) or getattr(steer, "provisional", False))
        self.clock = clock or SimClock()
        self.snap, self.tmpl, self.geom = load_rig(snapshot_path)
        self.md = md
        if mapgeo is None and md is not None:
            from .mapgeo import MapGeometry
            mapgeo = MapGeometry(md)
        self.mapgeo = mapgeo
        a = start.heading * TAU
        at = (start.trailer_heading if start.trailer_heading is not None else start.heading) * TAU
        st = PlantState(start.x, start.z, a, at, v=start.v, delta=start.delta, gear=start.gear,
                        parking_brake=start.parking_brake, engine=start.engine, electric=True)
        if start.v > 0 and st.gear == 0:
            st.gear = 1
        self.plant = Plant(self.geom, lon, steer, st, mass_kg=mass_kg, terrain=mapgeo, frame=self.clock.frame)
        self.traffic = TrafficSim(self)
        self.bridge = SimBridge(self)
        self.ets2la_loaded = True
        self.paused = False
        self.sdk_active = True
        self.check_paved = check_paved and mapgeo is not None
        self.paved_extra: list[np.ndarray] = []   # scenario polygons added to the paved surface (S13 lay-by)
        self.speed_limit = float(self.tmpl.nav_speed_limit if speed_limit is None else speed_limit)
        self.speed_limit_fn = None          # optional fn(world) -> m/s (overrides speed_limit)
        self.listeners: list = []           # fn(world) after every frame (metrics)
        self.events: list[tuple[float, str, dict]] = []
        self.buttons_log: list[tuple[float, str]] = []
        self.contacts: set[str] = set()
        self.crash_log: list[tuple[float, str]] = []
        self.red_runs: list[tuple[float, tuple]] = []    # (time, Light.key)
        self._light_side: dict[tuple, float] = {}
        self.semaphore_range: float | None = None   # ETS2LA gathering range (m), stated by the scenario
        self.off_wheels: set[int] = set()
        self.frames = 0
        self.t_frame = self.clock.now()
        self.t0 = self.t_frame
        self.paused_s = 0.0                 # simulated time spent in paused frames (paused_simulation_time stops)
        self._engine_on_at: float | None = None   # live time (live_s) at which a started engine runs
        self._effects: list[tuple[float, int, str]] = []   # (live time it acts, order, input): pressed toggles
        self.toggle_log: list[dict] = []    # per toggle press: press / act time (live_s), target, record, D
        self.set_toggle_delay(toggle_delay, toggle_seed)
        # telemetry state
        self.lblinker = bool(self.tmpl.lblinker)
        self.rblinker = bool(self.tmpl.rblinker)
        self.hazard = bool(self.tmpl.hazard)
        self.light_low = bool(self.tmpl.light_low)
        self.light_parking = bool(self.tmpl.light_parking)
        self._prev_buttons: frozenset[int] = frozenset()
        self._axes = [0.0] * 32
        self._game_time = float(self.tmpl.game_time)
        self._rest_stop = float(self.tmpl.rest_stop)
        self._nav0 = (float(self.tmpl.nav_distance), float(self.tmpl.nav_time))
        self._odo0 = float(self.tmpl.odometer)
        self._tel = Telemetry.from_buffer_copy(bytes(memoryview(self.tmpl).cast("B")))
        self._ev_seq = 0
        self._publish()
        self.clock.on_advance(self.step_to)

    # ------------------------------------------------------------------ time
    def tick_ms(self, t: float | None = None) -> int:
        """GetTickCount64 equivalent on the simulated timeline (ms, never 0)."""
        t = self.clock.now() if t is None else t
        return int(round((t - self.t0) * 1000.0)) + 1_000_000

    def live_s(self) -> float:
        """Paused simulation time since the start (s) at the start of the current frame (before its step):
        the frame-start time less the paused frames. A frame's block carries live_s() + its step."""
        return self.t_frame - self.t0 - self.paused_s

    def set_toggle_delay(self, mode: str = "median", seed: int = 0) -> None:
        """The toggle delay mode (module docstring "Toggle delays"): median | max | sample (seeded by
        `seed`). A scenario input; set before the first press (a pending press keeps its delay)."""
        self.toggle = ToggleDelays(mode, seed)
        self.engine_start, self.engine_start_source = self.toggle.engine_start, self.toggle.engine_start_source

    def step_to(self, t: float) -> None:
        fr = self.clock.frame
        while self.t_frame + fr <= t + 1e-9:
            self._frame(self.t_frame, fr)
            self.t_frame += fr

    # ------------------------------------------------------------------ helpers for traffic / checks
    def height_at(self, xz) -> float:
        if self.mapgeo is not None:
            h = self.mapgeo.height(float(xz[0]), float(xz[1]))
            if h is not None:
                return h
        return float(self.plant.s.y)

    def player_speed_heading(self) -> tuple[float, float]:
        return float(self.plant.s.v), float(self.plant.s.a)

    @property
    def feed_range(self) -> float:
        """R̂ of this sim's semaphore feed (architecture.md 2.4.2 "Beyond the report distance", rd39): the radius about
        the rear-axle centre within which every light is reported, derived from what SimTraffic.semaphores
        gathers. That gate is the horizontal distance from the player position, the SDK truck.world.placement
        the plugin measures from (docs/ETS2LA_PLUGIN.md "Coordinate conventions"; processing/traffic.cpp
        `get_distance_to(truck_pos)`), at most `semaphore_range`. The rear-axle centre lies |rear_axle_z|
        behind that point in the horizontal plane (Plant.rear_axle), so the largest disc about it inside the
        gathering disc has radius semaphore_range - |rear_axle_z|: every light within it is within
        semaphore_range of the player (triangle inequality), and for every larger radius some light is not.
        As in the plugin, the list holds the 40 nearest (3-D distance from the player), so the statement holds
        while fewer than 40 lights are gathered. inf when no range is stated (every light reported)."""
        if self.semaphore_range is None:
            return math.inf
        return max(0.0, float(self.semaphore_range) - abs(float(self.geom.rear_axle_z)))

    def player_polys(self) -> list[tuple[np.ndarray, float]]:
        """Truck and trailer body rectangles (legal-dimension outline, rig.Body) with their yaws."""
        rb, s = self.geom.body, self.plant.s
        p = np.array([s.x, s.z])
        out = []
        zc = 0.5 * (rb.tractor_front + rb.tractor_rear)
        out.append((rect(p - fwd(s.a) * zc, s.a, rb.tractor_rear - rb.tractor_front, rb.width), s.a))
        if rb.has_trailer:
            o = self.plant.trailer_origin()
            tc = 0.5 * (rb.trailer_front + rb.trailer_rear)
            out.append((rect(o - fwd(s.at) * tc, s.at, rb.trailer_rear - rb.trailer_front, rb.width), s.at))
        return out

    def emit(self, eid: str, data: dict) -> None:
        self.events.append((self.t_frame, eid, dict(data)))
        e = self._tel.events[self._ev_seq % E2A_MAX_EVENTS]
        e.seq = self._ev_seq
        e.game_time = int(self._game_time)
        e.id = eid.encode()[:31]
        e.data = "".join(f"{k}={v};" for k, v in data.items()).encode()[:479]
        self._ev_seq += 1
        self._tel.event_seq = self._ev_seq

    # ------------------------------------------------------------------ frame
    def _target(self, name: str) -> str | None:
        """Body's E10 target of a press of `name` in the current state (§3.7); None: no such key."""
        s = self.plant.s
        if name in ("lblinker", "rblinker", "flasher4way", "parkingbrake"):
            on = {"lblinker": self.lblinker, "rblinker": self.rblinker, "flasher4way": self.hazard,
                  "parkingbrake": s.parking_brake}[name]
            return "off" if on else "on"
        if name == "engineelect":
            if s.engine or self._engine_on_at is not None:
                return "off"
            return None if s.electric else "electric"
        if name == "engine":
            return "on"
        if name == "light":
            return "parking" if not self.light_parking else ("low" if not self.light_low else "off")
        return None

    def _buttons(self, pressed: frozenset[int], now: float) -> None:
        """Rising edges of this frame: each toggle press is queued to act after its delay (`toggle`)."""
        _, names = input_names()
        for idx in sorted(pressed - self._prev_buttons):
            name = names[idx] if idx < len(names) else str(idx)
            self.buttons_log.append((now, name))
            if name not in TOGGLES:
                continue
            target = self._target(name)
            d, used = self.toggle.delay(name, target)
            t = self.live_s()
            self._effects.append((t + d, len(self.toggle_log), name))
            self.toggle_log.append({"t": now, "live_s": t, "name": name, "target": target, "record": used,
                                    "delay_s": d})
        self._prev_buttons = pressed

    def _act_toggles(self) -> None:
        """Apply the queued presses whose delay has run out (in order), then a finished engine start."""
        t = self.live_s()
        due = sorted(e for e in self._effects if e[0] <= t + 1e-9)
        if due:
            self._effects = [e for e in self._effects if e[0] > t + 1e-9]
        for when, _, name in due:
            self._act(name, when)
        if self._engine_on_at is not None and t >= self._engine_on_at - 1e-9:
            self.plant.s.engine = True
            self._engine_on_at = None

    def _act(self, name: str, when: float) -> None:
        """The game acting on one press (`when`: the live time its delay ran out)."""
        s = self.plant.s
        if name == "lblinker":
            if self.lblinker:
                self.lblinker = False
            else:
                self.lblinker, self.rblinker = True, False
        elif name == "rblinker":
            if self.rblinker:
                self.rblinker = False
            else:
                self.rblinker, self.lblinker = True, False
        elif name == "flasher4way":
            self.hazard = not self.hazard
        elif name == "parkingbrake":
            s.parking_brake = not s.parking_brake
        elif name == "engineelect":
            # the game (live E10 pre-flight): stops a running or starting engine together with the
            # electrics; with the engine off it toggles the electrics
            if s.engine or self._engine_on_at is not None:
                s.engine = s.electric = False
                self._engine_on_at = None
            else:
                s.electric = not s.electric
        elif name == "engine":
            if s.electric and not s.engine and self._engine_on_at is None:
                if self.engine_start is None:
                    s.engine = True             # no E10 record: no start delay known (engine_start_source)
                else:
                    self._engine_on_at = when + self.engine_start   # the start, on top of the press's delay
        elif name == "lighton":
            self.light_parking = self.light_low = True
        elif name == "lightoff":
            self.light_parking = self.light_low = False
        elif name == "light":
            # off -> parking -> low -> off
            if not self.light_parking:
                self.light_parking = True
            elif not self.light_low:
                self.light_low = True
            else:
                self.light_parking = self.light_low = False

    def _frame(self, now: float, dt: float) -> None:
        self.frames += 1
        live, axes, buttons, steer_log = self.bridge.control_frame(now)
        self._axes = axes
        if self.paused:
            self.paused_s += dt             # no physics step: paused_simulation_time stays (module docstring)
            self._publish(dt)
            return
        self._buttons(buttons, now)
        self._act_toggles()
        pl = self.plant
        if steer_log:
            for t_pub, u in steer_log:
                pl.set_steer(pl.t - (now - t_pub), u)
        else:
            pl.set_steer(pl.t, axes[0])
        pl.step(Pedals(axes[0], axes[1], axes[2]), dt)
        self.traffic.step(now, dt)
        gm = dt * float(self.tmpl.local_scale) / 60.0           # game minutes
        self._game_time += gm
        self._rest_stop -= gm
        self._checks(now)
        self._publish(dt)
        for fn in self.listeners:
            fn(self)

    def paved(self, pts) -> np.ndarray:
        """Paved test of world points: the map's paved surface (mapgeo) or a scenario polygon."""
        ok = np.asarray(self.mapgeo.paved(pts), bool)
        if self.paved_extra:
            from matplotlib.path import Path as _P
            q = np.asarray(pts, float).reshape(-1, 2)
            for poly in self.paved_extra:
                ok = ok | _P(poly).contains_points(q)
        return ok

    def _checks(self, now: float) -> None:
        s = self.plant.s
        if self.check_paved:
            pts = self.plant.wheel_points()
            ok = self.paved(pts)
            for i in range(len(pts)):
                if not ok[i] and i not in self.off_wheels:
                    self.off_wheels.add(i)
                    self.emit("sim.off_paved", {"wheel": i, "x": f"{pts[i][0]:.2f}", "z": f"{pts[i][1]:.2f}"})
                elif ok[i]:
                    self.off_wheels.discard(i)
        mine = self.player_polys()
        cur = set()
        p = np.array([s.x, s.z])
        r_me = max(float(np.max(np.linalg.norm(m - p, axis=1))) for m, _ in mine)
        for tag, poly in self.traffic.polys():
            c = poly.mean(axis=0)
            if float(np.linalg.norm(c - p)) > r_me + float(np.max(np.linalg.norm(poly - c, axis=1))):
                continue                                  # bounding circles apart: no contact possible
            if any(_poly_overlap(m, poly) for m, _ in mine):
                cur.add(tag)
        for tag in sorted(cur - self.contacts):
            self.emit("player.fined", {"fine.offence": "crash", "fine.amount": CRASH_FINE})
            self.crash_log.append((now, tag))
        self.contacts = cur
        # red lights: the front axle crossing a light's stop line while it shows red / orange-to-red
        fa = self.plant.truck_point(0.0, self.geom.front_axle_z)
        groups = set()
        for lt in self.traffic.lights:
            if lt.key in groups:
                continue                  # another model of the same signal group: same lines, same state
            groups.add(lt.key)
            for k, (stop, d) in enumerate(lt.stop_lines()):
                along = float((fa - stop) @ d)
                lat = abs(float((fa - stop) @ np.array([-d[1], d[0]])))
                prev = self._light_side.get((lt.key, k))
                self._light_side[(lt.key, k)] = along
                if prev is not None and prev < 0.0 <= along and lat <= lt.reach and lt.is_stop(now):
                    self.emit("player.fined", {"fine.offence": "red_signal", "fine.amount": RED_SIGNAL_FINE})
                    self.red_runs.append((now, lt.key))

    # ------------------------------------------------------------------ telemetry
    def _publish(self, dt: float = 0.0) -> None:
        """Publish the frame starting at t_frame whose step is `dt` (0: the initial snapshot); a paused frame
        has already added its dt to paused_s (module docstring "Frame times")."""
        t, s, g, pl = self._tel, self.plant.s, self.geom, self.plant
        t_end = self.t_frame + dt
        t.seq += 2
        t.frame += 1
        t.write_tick_ms = self.tick_ms(t_end)
        t.sdk_active = 1 if self.sdk_active else 0
        t.paused = 1 if self.paused else 0
        t.input_active = 1
        t.input_registered = 1
        t.game_time = int(self._game_time)
        t.rest_stop = int(math.floor(self._rest_stop))
        us = int(round((t_end - self.t0) * 1e6))
        t.render_time_us = self.tmpl.render_time_us + us
        t.simulation_time_us = self.tmpl.simulation_time_us + us
        # SDK paused_simulation_time: "Similar to simulation time however it stops when the physics simulation
        # is paused." (scssdk_telemetry_event.h): the same end-of-step time less the frames spent paused
        t.paused_simulation_time_us = self.tmpl.paused_simulation_time_us + int(round(
            (t_end - self.t0 - self.paused_s) * 1e6))
        P = t.placement
        P.x, P.y, P.z = float(s.x), float(s.y), float(s.z)
        P.heading = (s.a / TAU) % 1.0
        P.pitch = math.atan(s.grade) / TAU
        P.roll = 0.0
        ad = s.yaw_rate
        # local frame: +x right, +y up, -z forward. Origin velocity: v fwd - rear_axle_z a' right
        t.local_velocity[0] = float(-g.rear_axle_z * ad)
        t.local_velocity[1] = 0.0
        t.local_velocity[2] = float(-s.v)
        t.local_angular_velocity[0] = 0.0
        t.local_angular_velocity[1] = float(ad / TAU)
        t.local_angular_velocity[2] = 0.0
        t.local_acceleration[0] = float(-s.v * ad)
        t.local_acceleration[1] = 0.0
        t.local_acceleration[2] = float(-s.accel)
        t.speed = float(s.v)
        t.engine_rpm = float(self.tmpl.engine_rpm) if s.engine else 0.0
        t.gear = int(s.gear)
        t.displayed_gear = int(s.gear) if s.gear != 0 else int(self.tmpl.displayed_gear)
        a = self._axes
        live = self.bridge.pub_enabled
        t.input_steering, t.input_throttle, t.input_brake, t.input_clutch = (float(a[0]), float(a[1]), float(a[2]), float(a[3]))
        md = float(pl.st_model.max_delta)
        t.effective_steering = float(-s.delta / md) if md > 0 else 0.0
        pe = self.plant.eff
        t.effective_throttle, t.effective_brake, t.effective_clutch = float(pe.throttle), float(pe.brake), float(a[3])
        t.cruise_control = 0.0
        km = (s.odometer) / 1000.0
        t.odometer = float(self._odo0 + km)
        nd0, nt0 = self._nav0
        t.nav_distance = float(max(0.0, nd0 - s.odometer)) if nd0 > 0 else 0.0
        t.nav_time = float(nt0 * t.nav_distance / nd0) if nd0 > 0 else 0.0
        lim = self.speed_limit_fn(self) if self.speed_limit_fn is not None else self.speed_limit
        t.nav_speed_limit = float(lim)
        t.parking_brake = 1 if s.parking_brake else 0
        t.engine_enabled = 1 if s.engine else 0
        t.electric_enabled = 1 if s.electric else 0
        t.lblinker, t.rblinker = int(self.lblinker), int(self.rblinker)
        # the lamp's on/off flashing is not modelled: lamp state = switch state
        t.light_lblinker = int(self.lblinker or self.hazard)
        t.light_rblinker = int(self.rblinker or self.hazard)
        t.hazard = int(self.hazard)
        t.light_parking, t.light_low = int(self.light_parking), int(self.light_low)
        t.light_brake = int(a[2] > 0.0 or s.parking_brake)
        t.light_reverse = int(s.gear < 0)
        dfrac = s.delta / TAU
        for i in range(int(t.wheel_count)):
            t.wheel_steering[i] = float(dfrac) if t.wheel_steerable[i] else 0.0
            t.wheel_on_ground[i] = 1
        tr = t.trailer[0]
        if g.has_trailer:
            o = pl.trailer_origin()
            tr.placement.x, tr.placement.z = float(o[0]), float(o[1])
            tr.placement.y = float(s.yt)
            tr.placement.heading = (s.at / TAU) % 1.0
            # trailer velocity in its own frame: kingpin velocity projected
            vk = s.v * fwd(s.a) + g.hitch_offset * ad * right(s.a)
            tr.local_velocity[0] = float(vk @ right(s.at))
            tr.local_velocity[2] = float(-(vk @ fwd(s.at)))

    def snapshot(self) -> Telemetry:
        out = Telemetry()
        ctypes.memmove(ctypes.addressof(out), ctypes.addressof(self._tel), ctypes.sizeof(Telemetry))
        return out

    # ------------------------------------------------------------------ convenience
    def run_for(self, seconds: float) -> None:
        """Advance the world without any controller (pure physics / traffic)."""
        self.clock.sleep(seconds)
