"""Drive log: one CSV row per executor tick plus a JSON header (docs/architecture.md §5 logging, OF17;
docs/notes.md "Logging"; package P6).

    log = DriveLog(path)                          # <path>.csv and <path>.meta.json
    log.header(telemetry, models=..., task=...)   # once: rig identity, cargo, models, dt (notes.md: header)
    log.row(t, telemetry, cmd=(u, thr, brk), plan=plan, extra={...})
    log.close()

Every field of the notes.md logging list and of scripts/ident/live_experiment.py LOG_COLS (same names, so
the ident scripts read the drive logs as they read the experiment logs), plus the executor's decision:
plan id and t0, chosen action (steer input, longitudinal level), manoeuvre (intent kind / side / status),
blinker command and lever state, binding constraint, lexicographic value, emergency / complete flags
(`emergency`: declared by the plan whose step the row's sent input is, which until the newest plan's t0 is the
previous plan's, §1.2 A-BRAKE; the other plan fields are the newest plan's), expansions, search compute and budget, the tick's t_io, the replan period, the ego lane and route s.
Precision (notes.md): delta 6 decimals, speed 4 decimals; other floats are written with repr precision of
float32 telemetry (the struct's own resolution), so nothing is rounded away.
`paused` rows are kept (E-fits drop them; notes.md). The log never raises from `row`: an OS error is
counted in `write_errors` and the run continues.
No numeric constants besides the notes.md decimal counts (P).

Replan overhead (rd36, §2.3.6 (b), E11): on replan rows, `t_over` is the per-replan work from the tick's state
read to the control write minus the search's rows (SearchStats t_dive_s + t_bnb_s + t_near_s), the one-off
start-up work excluded (`t_setup`); `t_rows` the search's rows, `t_min_rows` the minimum search's rows (dive and
near part, items 5(a) and 5(d)), `t_lanedp` the lane DP run on that tick (inside t_over). Seconds on the Drive's
search clock (the real clock live; in the deterministic sim tests the wall clock time.perf_counter,
p6_sim.WallClock). Empty on other rows.

Walls (decision, for P4's traces of proven-infeasible replans): on replan rows, `walls` is the JSON
list of the walls the newest plan was searched against, its rules' stop_walls, each [s, t_from, t_to] (route
arclength m; clock s, the same clock as `t`), full precision, non-finite times as the strings "inf" / "nan";
"[]" when there is none. Empty on other rows.

No deadline (rd49, §2.3.6 rule (b)): on replan rows, `no_deadline` is 1 when the replan's root stood under
PARK_HOLD (the rig at rest with the parking brake on and every command until the new plan acts PARK_HOLD): it
ran without a deadline and is not a rule (b) sample; 0 for every other replan. Empty on other rows.

Fallback (P11 S12, §1.2 A-RT / A-LIM; every row): `fallback` is 1 when the input the row sends (or holds) is a
fallback's: the plan in effect, the one whose step is sent (until the newest plan's t0 the previous plan), has
found = False (P4 Searcher.fallback / the search's no-plan tail, §3.6), or the executor sent its own stop inputs
(no plan to follow: collision, no plan, abort); else 0. `eff_plan_id` is the id of the plan in effect (its
`plan_id` on the row that made it; empty before the first plan acts) and `eff_binding` its binding (rd57: the
executed plan's; empty before the first plan acts). `found`, `binding` and the other plan fields are the newest
plan's (above), so a replan row and the rows until its t0 can differ from `fallback` / `eff_binding`.

Anchor (rd66, §2.3.6 item 5 (b)): on replan rows, `anchored` is 1 when the newest plan is the anchored incumbent
(verified at an earlier root, not re-verified at this one), 0 when it was verified at this root; `anchor_t0` is
the root time it was verified at (its t0 for a fresh plan, the anchor's t_0 for an anchored one; empty for a
fallback that found no plan); `anchor_drop` (a diagnostic) why the previous anchor was not a candidate at this
replan (P4's names: box, walls, occupancy, lane, grid, expired, dt, mode), empty when it was or there was none.
All three are P4's SearchStats `anchored` / `anchor_t0` / `anchor_drop` (Searcher.solve and Searcher.fallback
set them), empty when the search reports none (area mode, a stub) and on other rows. `lex`
writes a nested value flat (rd66's L1 tuple first: its three numbers, then the rest), which keeps the column's
tokens in lexicographic order.

Record log (the semaphore log of rd34, §2.4.2, OF36, and the spawn-prompt records of rd54, OF39):
`<path>.signals.jsonl`, one JSON object per line, written by `signal()` (kept in `signal_rows` when the log has
no path). Every object has "rec" (its type), "t" (the stack's clock) and "tick". The first line is {"rec":
"schema", "schema": SIGNALS_SCHEMA, "version": SIGNALS_VERSION}. Version 2: P5's light matcher
(world.match_light_model) replaced the nearest-line / id matching, so `match` takes its labels (below), lines
are those a record governs (`stops`), and the "spawn_prompt" record was added; `read_signals` still reads
version 1 files, whose `match` is the old matcher's "id" / "position" / "none" and which have no
"spawn_prompt" records.
Distances are m: `d_line` from the ego reference point (World ego X, Z) to the stop line's map position (the
distance rules.UnobservedSignal.d uses), `d_route` the route arclength from the front to the line, `d_sem` from
the ego reference point to the reported semaphore's position. A mapped light is a route stop line
(contracts.StopLine: prefab_uid, semaphore_id, s, pos); it is reported when a feed record governs it
(world.SignalTrack.stops: the route lines of the light model the record matched; only match "model" governs
any).
  "first_report"      the first tick the feed reports a route light: prefab_uid, semaphore_id, s, pos, d_line,
                      d_route, d_sem, match, state, time_remaining, v, list_len, list_full (the list at its
                      capacity 40), censored (true: the light was reported on the first tick this Drive saw it
                      ahead, so its real first-report distance is at least d_line), t_tracked / d_route_tracked
                      (the first tick it was seen ahead unreported, else null).
  "never_reported"    the light was never reported by the time the front reached the line (at = "line"), or
                      when the rig stands held at it (at = "safe_stop", S_SAFE_STOP(signal_unobserved)): the
                      same light fields, list_len, list_full, cover, v, t_tracked, d_route_tracked.
  "tick"              every tick while a route light lies ahead within the normal stopping distance d_stop =
                      v·t_d + v²/(2·b_n) (rules.full_stop_distance at b_n): x, z, v, s_front, d_stop, b_n, cover
                      (World.signal_cover), list_len, list_full, lights (those within d_stop: prefab_uid,
                      semaphore_id, s, d_line, d_route, reported), semaphores (the feed's full list this tick).
  "signal_unobserved" the S_SAFE_STOP(signal_unobserved) evidence (executor.SignalUnobserved.evidence):
                      prefab_uid, semaphore_id, semaphores (the full list), s, pos, d_line, d_route, within_cover,
                      cover, list_len, list_full, prefab_semaphores (the semaphore ids of every approach of the
                      prefab), x, z, v, s_front.
  "spawn_prompt"      OF39 (rd54): the first tick of each HUD_REFUEL, HUD_DELIVER or unload prompt (HUD_SKIP_PARK)
                      read on the screen (again only after a read screen without it): prompt, kinds (the spawn
                      types looked up, executor.PROMPT_SPAWN_KINDS), x, z (rear axle), v, trailer (bool),
                      radius (the rig length the prefabs were looked up in, mapdata.items_near), psi_tractor /
                      psi_trailer (rad, rig.py convention: forward = (-sin psi, -cos psi)), fwd_tractor /
                      fwd_trailer (world forward unit vectors), ref_tractor / ref_trailer (the telemetry
                      placement points, RigGeometry.tractor_ref / trailer_ref), and points: every spawn point of
                      those types of the nearby prefabs (lanegraph.spawn_points), nearest the tractor's point
                      first, as {prefab_uid, kind, index, pos, axis (the file's axis), d_tractor, cos_tractor,
                      ang_tractor, d_trailer, cos_trailer, ang_trailer}: cos the forward · axis, ang the heading
                      less the axis's heading in (-pi, pi]. The trailer fields are null without a trailer. One
                      sign of cos per spawn type settles its sense (OF39).
A semaphores entry is {id, kind ("light" / "gate"), state, time_remaining, x, z, d (ego reference point to it),
match (world.SignalTrack.match, P5 match_light_model: "model" / "ambiguous" / "id" / "conflict" / "none"),
stop ([prefab_uid, semaphore_id, s] of the governed line the onset gap is taken at, or null), stops (every
governed line, [prefab_uid, semaphore_id, s] each)}. "model": the equal light models show one group;
"ambiguous": more than one group; "id": the reported id differs from the matched group (OF3); "conflict":
lights of one group disagree this tick; "none": no model there. Only "model" governs lines.
OF36: D_g is the least first-report d_line over the uncensored "first_report" records; "never_reported"
records are counted separately.
"""
from __future__ import annotations

import csv
import json
import math
import os

__all__ = ["DriveLog", "COLUMNS", "SIGNALS_SCHEMA", "SIGNALS_VERSION", "SIGNALS_READS", "SIGNAL_RECORDS",
           "signals_path", "read_signals"]

SIGNALS_SCHEMA = "ets2bot.drivelog.signals"     # the semaphore log's schema name (rd34, OF36)
SIGNALS_VERSION = 2
SIGNALS_READS = (1, 2)                          # the versions read_signals reads (module docstring)
SIGNAL_RECORDS = ("schema", "first_report", "never_reported", "tick", "signal_unobserved", "spawn_prompt")

TAU = 2.0 * math.pi            # P: rotations -> radians (only for the wheel-angle column)
DELTA_DECIMALS = 6             # notes.md logging: delta with 6 decimals
SPEED_DECIMALS = 4             # notes.md logging: v with 4 decimals

# scripts/ident/live_experiment.py LOG_COLS (same names and meaning) ...
_IDENT_COLS = ["t", "exp", "step", "phase", "x", "y", "z", "heading", "pitch", "roll", "speed", "vx", "vy", "vz",
               "ax", "ay", "az", "wx", "wy", "wz", "rpm", "gear", "displayed_gear", "cmd_steer", "cmd_thr",
               "cmd_brk", "in_steer", "in_thr", "in_brk", "eff_steer", "eff_thr", "eff_brk", "delta", "cte",
               "wheels_on_ground", "parking_brake", "motor_brake", "retarder", "air_pressure", "brake_temp",
               "fuel", "game_time", "local_scale", "write_tick_ms", "cargo_mass", "paused", "wear_sum",
               "trailer_x", "trailer_z", "trailer_heading", "nav_limit"]
# ... the remaining notes.md / OF17 fields ...
_EXTRA_TEL = ["frame", "simulation_time_us", "render_time_us", "trailer_y", "trailer_pitch", "trailer_connected",
              "engine_enabled", "electric_enabled", "lblinker", "rblinker", "hazard", "light_parking", "light_low",
              "cruise_control", "wheel_steering", "wheel_on_ground", "odometer", "nav_distance"]
# ... and the executor's decision.
_DECISION = ["tick", "replan", "plan_id", "plan_t0", "plan_n", "act_steer", "act_lon", "act_thr", "act_brk",
             "act_park", "maneuver", "intent_side", "intent_status", "intent_committed", "t_signal_on",
             "blinker_cmd", "binding", "lex", "emergency", "complete", "found", "rows", "expansions", "compute_s",
             "budget_s", "budget_rows", "t_min_s", "e_map", "extrapolated", "plan_extrapolated",
             "t_io", "dt_r", "deferred", "inflation", "lane", "s_ref", "s_front", "v_allow", "x_pred", "z_pred", "v_pred",
             "status", "why", "body_held", "body_faults", "notes",
             "t_over", "t_rows", "t_min_rows", "t_lanedp", "t_setup",      # rd36 replan overhead (module docstring)
             "walls",                                                      # the plan's walls (module docstring)
             "no_deadline",                                                # rd49 at-rest replan (module docstring)
             "fallback", "eff_plan_id", "eff_binding",                     # the input's source (module docstring)
             "anchored", "anchor_t0", "anchor_drop"]                       # rd66 anchor (module docstring)
COLUMNS = _IDENT_COLS + _EXTRA_TEL + _DECISION


def _get(o, name, default=None):
    if o is None:
        return default
    if isinstance(o, dict):
        return o.get(name, default)
    return getattr(o, name, default)


def _txt(v) -> str:
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).split(b"\0", 1)[0].decode("utf-8", "replace")
    return "" if v is None else str(v)


def _num(v, nd: int | None = None):
    if v is None:
        return ""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return _txt(v)
    if not math.isfinite(f):
        return repr(f)
    if nd is not None:
        return f"{f:.{nd}f}"
    if f == int(f) and abs(f) < 2 ** 53:
        return str(int(f))
    return repr(f)


def _vec(v) -> tuple:
    try:
        return float(v[0]), float(v[1]), float(v[2])
    except (TypeError, IndexError, KeyError):
        return (math.nan,) * 3


def _wheels(t) -> int:
    try:
        return int(_get(t, "wheel_count", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _delta(t) -> float:
    """Bicycle-equivalent wheel angle (rad, CCW +), the vehicle.front_wheel_angle rule (rig.py)."""
    n = _wheels(t)
    ws, st = _get(t, "wheel_steering"), _get(t, "wheel_steerable")
    if ws is None or st is None or n <= 0:
        return math.nan
    tans = [math.tan(TAU * float(ws[i])) for i in range(n) if int(st[i])]
    return math.atan(sum(tans) / len(tans)) if tans else 0.0


def telemetry_fields(t) -> dict:
    """The notes.md / LOG_COLS telemetry part of one row."""
    if t is None:
        return {}
    pl = _get(t, "placement")
    lv, la, aw = _vec(_get(t, "local_velocity")), _vec(_get(t, "local_acceleration")), \
        _vec(_get(t, "local_angular_velocity"))
    n = _wheels(t)
    wog = _get(t, "wheel_on_ground")
    ws = _get(t, "wheel_steering")
    tr = None
    try:
        tr = _get(t, "trailer")[0]
    except (TypeError, IndexError, KeyError):
        tr = None
    tpl = _get(tr, "placement") if tr is not None else None
    wear = 0.0
    for k in ("wear_engine", "wear_transmission", "wear_cabin", "wear_chassis", "wear_wheels"):
        wear += float(_get(t, k, 0.0) or 0.0)
    if tr is not None:
        for k in ("wear_chassis", "wear_wheels", "wear_body"):
            wear += float(_get(tr, k, 0.0) or 0.0)
    return {
        "x": _num(_get(pl, "x")), "y": _num(_get(pl, "y")), "z": _num(_get(pl, "z")),
        "heading": _num(_get(pl, "heading")), "pitch": _num(_get(pl, "pitch")), "roll": _num(_get(pl, "roll")),
        "speed": _num(_get(t, "speed"), SPEED_DECIMALS),
        "vx": _num(lv[0]), "vy": _num(lv[1]), "vz": _num(lv[2]),
        "ax": _num(la[0]), "ay": _num(la[1]), "az": _num(la[2]),
        "wx": _num(aw[0]), "wy": _num(aw[1]), "wz": _num(aw[2]),
        "rpm": _num(_get(t, "engine_rpm")), "gear": _num(_get(t, "gear")),
        "displayed_gear": _num(_get(t, "displayed_gear")),
        "in_steer": _num(_get(t, "input_steering")), "in_thr": _num(_get(t, "input_throttle")),
        "in_brk": _num(_get(t, "input_brake")),
        "eff_steer": _num(_get(t, "effective_steering")), "eff_thr": _num(_get(t, "effective_throttle")),
        "eff_brk": _num(_get(t, "effective_brake")),
        "delta": _num(_delta(t), DELTA_DECIMALS),
        "wheels_on_ground": "".join(str(int(wog[i])) for i in range(n)) if wog is not None else "",
        "parking_brake": _num(_get(t, "parking_brake")), "motor_brake": _num(_get(t, "motor_brake")),
        "retarder": _num(_get(t, "retarder_level")), "air_pressure": _num(_get(t, "air_pressure")),
        "brake_temp": _num(_get(t, "brake_temperature")), "fuel": _num(_get(t, "fuel")),
        "game_time": _num(_get(t, "game_time")), "local_scale": _num(_get(t, "local_scale")),
        "write_tick_ms": _num(_get(t, "write_tick_ms")), "cargo_mass": _num(_get(t, "job_cargo_mass")),
        "paused": _num(_get(t, "paused")), "wear_sum": _num(wear),
        "trailer_x": _num(_get(tpl, "x")) if tpl is not None else "",
        "trailer_y": _num(_get(tpl, "y")) if tpl is not None else "",
        "trailer_z": _num(_get(tpl, "z")) if tpl is not None else "",
        "trailer_heading": _num(_get(tpl, "heading")) if tpl is not None else "",
        "trailer_pitch": _num(_get(tpl, "pitch")) if tpl is not None else "",
        "trailer_connected": _num(_get(tr, "connected")) if tr is not None else "",
        "nav_limit": _num(_get(t, "nav_speed_limit")),
        "frame": _num(_get(t, "frame")), "simulation_time_us": _num(_get(t, "simulation_time_us")),
        "render_time_us": _num(_get(t, "render_time_us")),
        "engine_enabled": _num(_get(t, "engine_enabled")), "electric_enabled": _num(_get(t, "electric_enabled")),
        "lblinker": _num(_get(t, "lblinker")), "rblinker": _num(_get(t, "rblinker")),
        "hazard": _num(_get(t, "hazard")), "light_parking": _num(_get(t, "light_parking")),
        "light_low": _num(_get(t, "light_low")), "cruise_control": _num(_get(t, "cruise_control")),
        "wheel_steering": " ".join(_num(ws[i]) for i in range(n)) if ws is not None else "",
        "wheel_on_ground": "".join(str(int(wog[i])) for i in range(n)) if wog is not None else "",
        "odometer": _num(_get(t, "odometer")), "nav_distance": _num(_get(t, "nav_distance")),
    }


def header_fields(t) -> dict:
    """notes.md header fields: rig identity (truck id, trailer id), cargo, wheel layout."""
    if t is None:
        return {}
    tr = None
    try:
        tr = _get(t, "trailer")[0]
    except (TypeError, IndexError, KeyError):
        tr = None
    n = _wheels(t)
    return {"truck_id": _txt(_get(t, "truck_id")), "truck_name": _txt(_get(t, "truck_name")),
            "truck_brand": _txt(_get(t, "truck_brand")),
            "trailer_id": _txt(_get(tr, "id")) if tr is not None else "",
            "trailer_body_type": _txt(_get(tr, "body_type")) if tr is not None else "",
            "trailer_connected": int(_get(tr, "connected", 0) or 0) if tr is not None else 0,
            "job_cargo": _txt(_get(t, "job_cargo")), "job_cargo_id": _txt(_get(t, "job_cargo_id")),
            "job_cargo_mass": float(_get(t, "job_cargo_mass", 0.0) or 0.0),
            "wheel_count": n,
            "wheel_pos": [list(_vec(_get(t, "wheel_pos")[i])) for i in range(n)] if _get(t, "wheel_pos") is not None else [],
            "wheel_steerable": [int(_get(t, "wheel_steerable")[i]) for i in range(n)]
            if _get(t, "wheel_steerable") is not None else [],
            "game_version": _num(_get(t, "game_version")), "telemetry_version": _num(_get(t, "telemetry_version"))}


class DriveLog:
    """CSV drive log with a JSON header file. `path` without extension; `None` keeps rows in memory only
    (`rows`, for tests)."""

    def __init__(self, path: str | None, *, keep: bool = False) -> None:
        self.path = path
        self.keep = keep or path is None
        self.rows: list[dict] = []
        self.signal_rows: list[dict] = []          # semaphore log records (kept when `keep` or no path)
        self.meta: dict = {}
        self.write_errors = 0
        self._f = None
        self._w = None
        self._sf = None                            # <path>.signals.jsonl, opened at the first record
        self._sf_tried = False
        if path is not None:
            try:
                os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
                self._f = open(path + ".csv", "w", newline="", encoding="utf-8")
                self._w = csv.DictWriter(self._f, fieldnames=COLUMNS, extrasaction="ignore")
                self._w.writeheader()
            except OSError:
                self.write_errors += 1
                self._f = self._w = None

    def header(self, t, **info) -> None:
        self.meta = {"columns": COLUMNS, **header_fields(t), **{k: _jsonable(v) for k, v in info.items()}}
        if self.path is None:
            return
        try:
            with open(self.path + ".meta.json", "w", encoding="utf-8") as f:
                json.dump(self.meta, f, indent=1)
        except OSError:
            self.write_errors += 1

    def row(self, t_clock: float, tel, **dec) -> dict:
        r = {"t": _num(t_clock), "exp": "drive", "step": _num(dec.get("tick")), "phase": dec.get("status", "")}
        r.update(telemetry_fields(tel))
        for k, v in dec.items():
            if k in ("cmd",):
                continue
            r[k] = _cell(v) if k != "walls" or v is None else json.dumps(_jval(v))
        cmd = dec.get("cmd")
        if cmd is not None:
            r["cmd_steer"], r["cmd_thr"], r["cmd_brk"] = (_num(c) for c in cmd[:3])
        if self.keep:
            self.rows.append(r)
        if self._w is not None:
            try:
                self._w.writerow(r)
            except OSError:
                self.write_errors += 1
        return r

    def signal(self, rec: str, t_clock: float, tick: int | None, **fields) -> dict:
        """One record-log record (module docstring, rd34 / OF36, rd54 / OF39): {"rec", "t", "tick", **fields}, written
        as one JSON line to <path>.signals.jsonl after the schema line. Never raises (OS errors are counted)."""
        r = {"rec": rec, "t": _jnum(t_clock), "tick": tick}
        r.update({k: _jval(v) for k, v in fields.items()})
        if self.keep:
            self.signal_rows.append(r)
        if self.path is not None:
            if self._sf is None and not self._sf_tried:
                self._sf_tried = True
                try:
                    self._sf = open(signals_path(self.path), "w", encoding="utf-8")
                    self._sf.write(json.dumps({"rec": "schema", "schema": SIGNALS_SCHEMA,
                                               "version": SIGNALS_VERSION, "records": list(SIGNAL_RECORDS)}) + "\n")
                except OSError:
                    self.write_errors += 1
                    self._sf = None
            if self._sf is not None:
                try:
                    self._sf.write(json.dumps(r) + "\n")
                except (OSError, TypeError, ValueError):
                    self.write_errors += 1
        return r

    def flush(self) -> None:
        for f in (self._f, self._sf):
            if f is not None:
                try:
                    f.flush()
                except OSError:
                    self.write_errors += 1

    def close(self) -> None:
        if self._f is not None:
            try:
                self._f.close()
            except OSError:
                self.write_errors += 1
            self._f = self._w = None
        if self._sf is not None:
            try:
                self._sf.close()
            except OSError:
                self.write_errors += 1
            self._sf = None


def signals_path(path: str) -> str:
    """The record log (semaphore and spawn-prompt records) of the drive log `path` (without extension)."""
    return path + ".signals.jsonl"


def read_signals(path: str) -> list[dict]:
    """The records of a record log (`path`: the .signals.jsonl file, or the drive log path without
    extension), schema line included (its "version" tells the match labels apart, module docstring); raises
    ValueError on another schema or a version not in SIGNALS_READS."""
    p = path if path.endswith(".signals.jsonl") else signals_path(path)
    out = []
    with open(p, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    if not out or out[0].get("rec") != "schema" or out[0].get("schema") != SIGNALS_SCHEMA:
        raise ValueError(f"{p}: not a {SIGNALS_SCHEMA} file")
    if out[0].get("version") not in SIGNALS_READS:
        raise ValueError(f"{p}: {SIGNALS_SCHEMA} version {out[0].get('version')}, this reader reads "
                         f"{SIGNALS_READS}")
    return out


def _jnum(v):
    """A JSON number (non-finite floats as their repr strings, "inf" / "nan", which json cannot carry)."""
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return _txt(v)
    if not math.isfinite(f):
        return repr(f)
    return int(f) if (isinstance(v, (int,)) and not isinstance(v, bool)) else f


def _jval(v):
    if v is None or isinstance(v, (bool, str)):
        return v
    if isinstance(v, (int, float)):
        return _jnum(v)
    if isinstance(v, dict):
        return {str(k): _jval(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jval(x) for x in v]
    try:
        import numpy as _np  # noqa: PLC0415
        if isinstance(v, _np.generic):
            return _jval(v.item())
        if isinstance(v, _np.ndarray):
            return _jval(v.tolist())
    except ImportError:
        pass
    return _txt(v)


def _cell(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, (int, float)):
        return _num(v)
    if isinstance(v, (tuple, list)):
        return " ".join(_txt(_cell(x)) for x in v)
    return _txt(v)


def _jsonable(v):
    try:
        json.dumps(v)
        return v
    except (TypeError, ValueError):
        return repr(v)
