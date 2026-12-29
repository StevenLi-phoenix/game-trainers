"""P6 sim harness: the new stack (executor.Drive + body.Body) driving a sim scenario (ets2bot.sim).

`drive_scenario(sid, **kw)` builds the scenario (deterministic sim clock by default: sim time moves only on
the loop's sleep_until; `charged=True`: compute time acts on the plant), plans the node route and the lane
route from the start pose (routing.route_time + lanedp, via executor.plan_route), and runs the §2.2 loop: one
`Drive.tick` per decision step dt, the runner's pump, `clock.sleep_until(next tick)`. The fixture plays the
runner for the input flags (§2.2 "Tests"). Replan timing, both clocks: `harness_timing()` (the last live
E11 start-up record, else a pending pair, labelled not acceptance); §2.3.6 "Measurement load": sim and test runs never measure rule (b) under their own load. The metrics come from
ets2bot.sim.metrics.Recorder (architecture.md §1.2 A-* criteria). Nothing here talks to the game: the bridge
is the sim's SimBridge, the traffic the sim's SimTraffic.
Scenario inputs are the sim package's builder defaults (tests inputs, not bot parameters).
"""
from __future__ import annotations

import glob
import json
import math
import os
import sys
import time

import numpy as np
from ets2bot.paths import TMP as _TMP  # noqa: E402

TMP = os.path.join(_TMP, "p6")


# (dt_r, budget_rows) used when no live start-up record exists: a harness value, not an acceptance result
_PENDING = (0.062, 400)


def _live_e11_record() -> dict | None:
    """The newest live E11 start-up record in data/events (written while the game ran)."""
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    for path in sorted(glob.glob(os.path.join(root, "data", "events", "run_*.jsonl")), reverse=True):
        with open(path, encoding="utf-8") as f:
            for line in f:
                if '"E11_benchmark"' not in line:
                    continue
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                d = e.get("data") or {}
                if e.get("kind") == "timing" and e.get("game_time") is not None and d.get("dt_r"):
                    return {"file": os.path.basename(path), "id": e.get("id"), **d}
    return None


def harness_timing() -> dict:
    """The replan timing of the deterministic runs (§2.3.6 (b)): the last live E11 start-up record, else
    `_PENDING`, labelled as not acceptance. {"pair": (dt_r, budget_rows), "source", "acceptance", "tag"}."""
    rec = _live_e11_record()
    if rec is not None and rec.get("row_cost_s") and rec.get("t_io") is not None:
        from ets2bot import executor as EX
        tm = EX.ReplanTiming(float(rec["dt_r"]))
        tm.row_cost = float(rec["row_cost_s"])
        pair = (float(rec["dt_r"]), int(tm.budget_rows(float(rec["dt_r"]), float(rec["t_io"]))))
        src, acc = f"live E11 start-up record {rec['file']} {rec.get('id')}", True
    else:
        pair, src, acc = _PENDING, "pending pair, not acceptance", False
    return {"pair": pair, "source": src, "acceptance": acc, "tag": f"{pair[0]:g}_{pair[1]}" + ("" if acc else "_pending")}


def p4_timing() -> tuple[float, int]:
    """(dt_r, budget_rows) of harness_timing()."""
    dt_r, rows = harness_timing()["pair"]
    return float(dt_r), int(rows)


def p1_reason() -> str | None:
    """None when P1's actions.py implements the §3.3 steering API the executor builds on (steer_levels giving
    the contract's SteerLevels with u_lim / u_cov, u_lim_at); else why not (P1 lands it after P0's contract
    change; until then a replanning Drive cannot run)."""
    from ets2bot import actions as ACT, ident
    from ets2bot.contracts import R79Limits
    if not callable(getattr(ACT, "u_lim_at", None)):
        return "P1 actions.u_lim_at missing (§3.3, §2.3.1 L4): the executor's u_lim cannot be evaluated"
    try:
        sl = ACT.steer_levels(10.0, ident.load_steering(), False, R79Limits())
        float(sl.u_lim), float(sl.u_cov)
    except (TypeError, AttributeError, ValueError) as e:
        return f"P1 actions.steer_levels does not build the contract's SteerLevels (u_lim, u_cov): {e}"
    return None


class ListLog:
    """EventLog stand-in that keeps records in memory (emit(kind, state, **data))."""

    def __init__(self, clock):
        self.clock = clock
        self.recs = []

    def emit(self, kind, state, /, **data):
        self.recs.append({"kind": kind, "state": state, "t": self.clock.now(), "data": data})

    def records(self, kind=None):
        return [r for r in self.recs if kind is None or r["kind"] == kind]


def make_ctx(world, latency=None):
    from ets2bot import ident
    from ets2bot.body import Body
    from ets2bot.contracts import Context
    from ets2bot.sim.traffic import SimTraffic
    from ets2bot.speedlimits import SpeedLimits
    log = ListLog(world.clock)
    # §2.2 "Tests": without the runner the fixture enables the inputs (SimBridge pumps on every input call)
    world.bridge.enabled = world.bridge.axes_enabled = True
    # E10 windows: none in the sim (bootstrap, §3.7: no (name, target) key holds 59 samples here). T_frame,max:
    # the frame.json seed (E11, provisional); the sim has no wall-clock frame intervals for a live tracker
    body = Body(world.bridge, world.clock, latency if latency is not None else {}, log=log,
                t_frame_max=ident.load_frame().T_frame_max)
    return Context(bridge=world.bridge, traffic=SimTraffic(world), screen=None, clock=world.clock, md=world.md,
                   models=(ident.load_longitudinal(), ident.load_steering()), knowledge=None, log=log,
                   limits=SpeedLimits(path=None), trip=None, body=body)


class WallClock:
    """Clock protocol on the wall clock (time.perf_counter, high resolution): the search budget and the replan
    timings in the deterministic sim mode (sim time does not move while the stack computes; the budget must
    still be real elapsed time). Wall time, not process CPU time: it includes any time the process is
    descheduled under load, which is the clock the real-time criteria are judged on (A-RT, t_over).
    time.process_time is not used: it ticks at 15.6 ms on the target machine."""

    def now(self) -> float:
        return time.perf_counter()

    def sleep_until(self, t: float) -> None:      # never used by the search
        raise RuntimeError("the search clock is never slept on")


CpuClock = WallClock      # the old, wrong name: kept only for tests/p4/test_sim_first_replan.py (P4's) until renamed


def drive_scenario(sid, *, duration=None, charged=False, log_name=None, wall_limit=None, stop_on=("arrived", "collision", "stuck",
                                                                                "offroad", "no_plan", "route_invalid"),
                   on_tick=None, timing="default", stop_at_end=False, prepare=None, **kw):
    from ets2bot import executor as EX
    from ets2bot.contracts import DriveStatus, DriveTask
    from ets2bot.drivelog import DriveLog
    from ets2bot.sim import scenarios as SC
    from ets2bot.sim.runner import run
    out = {}
    if timing == "default":
        # §2.3.6 "Measurement load": the harness pair (P11 harness_timing), charged or not (never measured
        # under the test's own load)
        from ets2bot import ident
        dt = EX.ACT.decision_step(EX.T_LOOP, float(ident.load_steering().delay))
        h = harness_timing()
        out["timing_source"], out["timing_acceptance"] = h["source"], h["acceptance"]
        timing = EX.ReplanTiming(dt, fixed=tuple(h["pair"]))
    scn = SC.build(sid, charged=charged, **kw)
    if prepare is not None:
        prepare(scn)                                     # test input: edit the built scenario (e.g. its lights)
    w = scn.world

    def driver(scn, rec):
        ctx = make_ctx(w)
        tel = w.bridge.read()
        from ets2bot.world import WorldEstimator
        est = WorldEstimator(w.md, ctx.models, w.clock)
        est.u_lag = (0.0, 0.0)
        wd = est.update(tel, None, None)
        got = EX.plan_route(w.md, wd.ego.X, wd.ego.geom, est.book, scn.goal_nodes, scn.goal_spec(), ctx.limits,
                            ctx.models[1])
        if got is None:
            out["result"] = "no route"
            return "no route"
        route, intents, ref, ego_s = got
        name = log_name or f"{sid}_{time.strftime('%H%M%S')}"
        dl = DriveLog(os.path.join(TMP, "logs", name))
        drive = EX.Drive(ctx, DriveTask("road", route, scn.goal_spec(), allow_reverse=False,
                                        stop_at_end=bool(stop_at_end)), drivelog=dl,
                         search_clock=None if charged else WallClock(), timing=timing)
        if charged:
            w.clock._perf0 = time.perf_counter()      # route planning before the drive is not charged
        out.update(drive=drive, ctx=ctx, route=route, log=dl)
        T = scn.duration if duration is None else duration
        t_end = w.clock.now() + T
        t_next = w.clock.now()
        st = None
        states = {}
        walls = []
        search_s = []
        wall0 = time.perf_counter()
        while w.clock.now() < t_end:
            if wall_limit is not None and time.perf_counter() - wall0 > wall_limit:
                out["wall_limit_hit"] = True
                break
            c0 = time.perf_counter()
            try:
                st = drive.tick(None)
            except EX.SignalUnobserved as e:
                # §2.4.2 rd34: held at a line closed only by an unobserved mapped signal (the leg ends; the
                # mission's S_SAFE_STOP(signal_unobserved) is P9b's)
                out["signal_unobserved"] = e
                w.bridge.pump()
                walls.append(time.perf_counter() - c0)
                rec.note(binding=drive.info.binding, emergency=drive.info.emergency,
                         intent_status=drive.info.intent_status,
                         planned_lane_changes=drive.info.planned_lane_changes, dt_r=float(drive.dt_r))
                st = DriveStatus("signal_unobserved", str(e), math.nan, math.inf, drive.plan)
                states[st.state] = states.get(st.state, 0) + 1
                break
            w.bridge.pump()                              # the runner's once-per-tick pump (§2.2)
            walls.append(time.perf_counter() - c0)
            i = drive.info
            states[st.state] = states.get(st.state, 0) + 1
            note = {"binding": i.binding, "emergency": i.emergency, "intent_status": i.intent_status,
                    "planned_lane_changes": i.planned_lane_changes, "dt_r": float(drive.dt_r)}
            if i.replan and i.plan is not None:
                note["compute_s"] = float(i.plan.compute_s)      # search time per replan (A-RT, §1.2)
                if i.budget_s is not None:
                    note["budget_s"] = float(i.budget_s)         # dt_r - t_io of this replan (§2.3.6)
                search_s.append(float(i.plan.compute_s))
            rec.note(**note)
            if on_tick is not None:
                on_tick(drive, st, w)
            if st.state in stop_on:
                break
            t_next += drive.dt
            w.clock.sleep_until(t_next)
        dl.close()
        out["status"] = st
        out["states"] = states
        out["tick_wall"] = walls
        out["search_s"] = search_s
        return f"{st.state if st else None}: {st.why if st else ''}"

    rep = run(scn, driver)
    out["report"] = rep
    out["scn"] = scn
    return out


class MetricsMissing(RuntimeError):
    """The sim report carries no §1.2 criteria (ets2bot.sim.metrics could not evaluate the trace)."""


def criterion(rep: dict, name: str) -> dict:
    """The §1.2 criterion `name` of a sim report, as tests/replay/ametrics.evaluate defines it (P11, the single
    definition): {"pass": True | False | None, "measurable": bool, ...}; pass None = not measurable, never a
    pass. Raises MetricsMissing when the report has no criteria (with the runner's metrics_error)."""
    if "metrics_error" in rep:
        raise MetricsMissing(f"sim report without criteria: {rep['metrics_error']}")
    return rep[name]


def _detail(rep: dict, name: str, *fields) -> dict:
    """pass / measurable of a criterion plus its named fields (present only when it is measurable)."""
    c = criterion(rep, name)
    out = {"pass": c["pass"], "measurable": c["measurable"]}
    if c["measurable"]:
        out.update({f: c[f] for f in fields})
    else:
        out["why"] = c.get("why", "")
    return out


def summary(out) -> dict:
    rep = out["report"]
    d = out.get("drive")
    comp = np.array(d.compute, float) if d is not None and d.compute else np.zeros(0)
    return {
        "result": rep.get("driver_result"), "sim_s": rep.get("sim_time_s"), "dist_m": rep.get("distance_m"),
        "A-PAVE": _detail(rep, "A-PAVE", "ticks_off"), "A-COLL": _detail(rep, "A-COLL", "crash_fines", "contact_ticks"),
        "A-FINE": _detail(rep, "A-FINE", "fines"),
        "A-LIM": _detail(rep, "A-LIM", "slow_ticks", "slow_unexplained", "slow_by_binding"),
        "A-OVER": _detail(rep, "A-OVER", "ticks", "fraction"),
        "A-BRAKE": _detail(rep, "A-BRAKE", "ticks_beyond_normal"),
        "A-LC": _detail(rep, "A-LC", "executed", "planned"), "A-SIG": criterion(rep, "A-SIG"),
        "A-GAP": _detail(rep, "A-GAP", "ok", "of"), "A-REV": _detail(rep, "A-REV", "reversals", "aborted_after_touch"),
        "A-RT": criterion(rep, "A-RT"), "hard_decel_episodes": criterion(rep, "hard_decel_episodes")["count"],
        "tick_wall_p50": float(np.median(out["tick_wall"])) if out.get("tick_wall") else None,
        "tick_wall_p99": float(np.percentile(out["tick_wall"], 99)) if out.get("tick_wall") else None,
        "buttons": sorted({n for _, n in out["scn"].world.buttons_log}),
        "status": (out["status"].state + ": " + out["status"].why) if out.get("status") else None,
        "search_p99": float(np.percentile(out["search_s"], 99)) if out.get("search_s") else None,
        "dt_r": d.dt_r if d is not None else None, "wall_limit_hit": bool(out.get("wall_limit_hit")),
        "intents": [(r["state"], r["data"].get("side")) for r in out["ctx"].log.records("intent")] if out.get("ctx") else [],
        "lane_changes_planned": d.info.planned_lane_changes if d is not None else None,
    }


