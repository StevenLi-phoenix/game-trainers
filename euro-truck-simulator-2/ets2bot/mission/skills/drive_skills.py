"""P9b drive skills: the tick-based `Skill`s of the driving states (docs/architecture.md §2.6.3, §3.8; §7 P9b).

    skills = make_drive_skills(estimator)        # merged by ets2bot.mission.skills.make_all
    MissionMachine(ctx, TABLE, skills)

Skill names (table.STATES skill column; a state argument is looked up as "<skill>(<arg>)" first):

  plan_trip                     S_PLAN: node route + lane DP from the ego lane to the job destination (P6
                                `executor.plan_route` = P2 routing + P3 lanedp), the full trip plan (P10
                                `ctx.trip.plan`, on PARK_HOLD only), then the leg to the next mission goal.
                                A P3 LanePlanFailure (isinstance) is never used as a route (§3.4 rd10): on
                                the job leg, or with no reachable candidate of a needed kind left, the
                                verified kind "route_infeasible" with P3's failure dict; a rest / fuel
                                candidate with a failed leg is dropped from the plan (not written to
                                knowledge) and the next goal is taken. drive_leg's re-target likewise.
  drive_leg                     S_DRIVE: P6 `executor.Drive` in road mode on the leg route (the executor drives
                                at the posted limit; no speed is chosen here). Every leg goal is an area (rest
                                trigger, pump, mark), so every leg is an area leg (§2.3.8 "Road-to-area
                                handover"): `DriveTask.stop_at_end`, the stop wall at the lane route's end
                                s_h, the entry signalled by the executor (`executor.entry_turn`). Done at s_h
                                with v = 0 and PARK_HOLD observed. Every LIVE tick: P10's O(1)
                                `TripPlanner.check`; a replaced stop re-targets the leg in place.
  enter_area, enter_area(pump)  S_ENTER_AREA: area mode (§2.3.8) to the rest trigger (`GoalSpec.body` "rig"),
                                the pump pose ("tractor"), or the delivery mark (a forward pass of both
                                reference points, ended by the first AT_MARK) then the unload spots
                                ("trailer"). Sleep precondition: the whole rig inside the trigger (P7
                                `Observation.rig_in_trigger`, table RIG_IN_TRIGGER).
  exit_area(yard|turn_around)   S_EXIT_AREA: area mode to a (gate, truck lane) start of the area from which
                                the next leg plans (§3.4 rd29: `leg_starts`, ranked by `rank_leg_starts`,
                                each planned once by `plan_leg_start`, shared with P9a's take_job) / the
                                opposite lane.
  recover(collision|offroad|stuck|plan_timeout)
                                S_RECOVER: normal stop, PARK_HOLD, hazard lights on (§3.7 "Hazard"),
                                contact record; hazard lights commanded off and observed off, then area
                                mode back to a lane; a no-plan proof fails the skill (table -> S_TOW).
  safe_stop, safe_stop(body_fault)
                                S_SAFE_STOP: normal stop, PARK_HOLD, brake released once the parking brake
                                holds (arcade: a brake held at a standstill selects reverse), E5 standstill
                                confirmed, hazard lights on and observed (§3.7 "Hazard": not at
                                IN_COMPANY / IN_PARKING / AT_PUMP / AT_MARK), release_all, pause. Latched
                                parkingbrake fault: brake released at v = 0, then pause (no PARK_HOLD, so
                                no hazard command).
  ident_live                    S_IDENT: hook for the attended live experiments (E3x, E5, E7); refuses unless
                                the factory was given the experiment name explicitly (`ident=`).

Input path (§2.2 "Input path: one owner"): the runner (P12) is the only writer of bridge `enabled` /
`axes_enabled`. No skill writes them; a skill that sends inputs and finds them off on a LIVE tick fails
with kind "inputs_disabled" (not a trial) and sends nothing (the executor raises `InputsDisabled` alike).

Signal unobserved (§2.4.2 rd34, OF36): the executor raises `executor.SignalUnobserved` (evidence: prefab_uid,
semaphore_id, semaphores, the feed's full list) when it holds the rig at a stop line closed only by a mapped
signal the feed never reported; every driving skill then fails with kind "signal_unobserved" (the table's
S_SAFE_STOP(signal_unobserved); its stop puts the hazard on by place, §3.7 rd14) and logs the evidence in full
(event "signal_unobserved"). Raised while already stopping, it is logged and the stop goes on.

Pose goals (§2.3.8 "Goals" rd47: pump spawn 3, body "tractor"; unload spots, body "trailer"): the area skill
supplies GoalSpec.polygon when the trial starts (`with_pose_polygon`): the tested body's outline at the spawn
pose, its placement point on the pose (`body_ref`: P1's RigGeometry tractor_ref / trailer_ref), grown by the
raster cell r. Without a reference offset the target is no trial (no_plan). The spawn rows come from P2's
one loader, lanegraph.spawn_points (rd54); the mark (type 13) is passed against its axis, the pump poses are
P10's tripplan.pump_poses (rd61: one, two or none per pump, all tried in order), and an unload spot, whose sense is unverified (OF39), is one target per
sense of its axis.

Failures of drive_leg, enter_area, exit_area and recover carry `data["footprint"]`: the rig footprint at
that tick as world (x, z) rings, one per body (rig.footprint_points at the raster cell), which the
machine's same-place test (goals.same_place) compares.

E8 (§2.7, online): the estimator is `ident.OnlineE8`, found on the run (the trip planner's source
`ctx.trip.travel`, else `ctx.e8`, `ctx.models.e8`, `ctx.models.online_e8`); data/ident/travel_time.json is
not loaded. Timeouts are T x rho_up(T) (`tripplan.area_timeout`), not applied before the first sample.
P9b feeds the estimator: one sample per interval between two consecutive route items passed in S_DRIVE
(predicted = the lane-DP togo difference held at the interval's start) and one per completed area-mode
attempt (predicted = the first complete plan's time-to-goal); LIVE time only; each logged as `eta.sample`.
sigma_T is the rule sigma(T_s) of the same source, evaluated by the lane DP at its own T_s.
Held time (§2.7 rd57): the E8 timeouts (the S_DRIVE watchdog, S_ENTER_AREA, S_EXIT_AREA, S_RECOVER) count
unheld time only. A tick is held when its executor tick's binding names a rule hold in force at that tick
(`hold_in_force`: a C6 or goal wall whose closed interval covers it, an observed vehicle's C2 requirement);
the status reports it as data["unheld"] (table status key), which the machine compares with the bound.
An expiry is a check, not a verdict (§2.7 rd63): at unheld > bound the skill tests this tick for rd57's fault
classes (`_expiry`: no plan, unbound slow under A-LIM's threshold, a claimed hold not in force, the plant not
following its inputs by P6's rd40 test from the timer's start). Evidence leaves the bound, so the machine's
comparison takes the failure exit (data["expiry_fault"], table key); none is a record (`eta.record`): re-armed for
another T x (1 + E8 bound) of unheld time, the drive continues.
Drive buffers (P6 `executor.Drive.release`: a mission runs many legs, an area raster is
up to about 1 GB): wherever the skills stop ticking a Drive they free it (`release_drive`): a skill's verified or
failed status, after the tick's own verify has read the Drive (gate_aligned reads drive.area), so a leg is freed
once the hold at s_h ends it; a Drive replaced (a re-targeted leg, the next area target, a skill restarted); an
aborted Drive (Ledger.stopping) once the stop sequence holds the rig, or when a new Drive replaces it. At most
one Drive's rasters are held at a time.

The mission bound of an area solve at rest (rd83, §2.3.8): the executor runs the solve in slices on PARK_HOLD
(Drive.area_open); between slices the area skill decides (AreaBound, level_rule) from the margins M_rest and M_late
(P10 TripPlanner.area_bound_terms, real s, of a planned trip only: rd85), the failure row's time T_F
(mission_bound_terms: the tow.* records plus the tow's charged game time, rd85; P10's t_next; the S_CANCEL_JOB
record) and the open list's least f
(Drive.area_stats.f_min): continue, or Drive.end_area("bound"). It sets the f-bound ub (Drive.set_area_bound, only
falling) and, at the visit's first slice, budget_rows = floor(B0 / c_row) for the visit's Drives together. The
end cause decides what the failure says: "bound", "budget_rows", "preempted" are no verdict (kind "area_bound",
the failure row, nothing learned); "exhausted_ub" is no verdict for the stores, which hold no ub; "exhausted" is
the trial's verdict as before. Every decision's terms go to the `area.budget` log.

P10 (§2.2 "Trip re-evaluation while moving", §2.7 "Re-evaluation"): the full plan costs seconds (a long tick,
allowed only while nothing is held), so plan_trip calls TripPlanner.plan only on PARK_HOLD (at a standstill
without it, it commands PARK_HOLD first; moving: the leg is planned with the current stops), and not again
while the rig has not moved on the same job route and the planner is not stale (a new E8 sample).
While moving, drive_leg calls TripPlanner.check(s, fuel, bound, rest_left=, s_reach=) every LIVE tick
(s = route m from the plan pose on the plan's job route; s_reach = s + the executor's normal-level stopping
distance, the §2.3.6 T_stop model); on a changed stop it re-targets the leg in place (new leg, new Drive).
TripPlanner.attach(ctx) is called once per planner.

Rules kept here (§0, §2.6.3, §7):
  * a tick never blocks: one executor tick / one input / one computation, then return;
  * verification comes from the Observation only (place, rig_in_trigger, speed, parking brake, sim,
    the vehicle pose); the executor's status only says what it did;
  * single verified trials: every goal pose / gate / pump is tried once per visit (and DELIVER poses once
    per session, plus the table's knowledge record); no retry counts;
  * timeouts are derived (§2.6.3): plan / predicted time × (1 + E8 bound), the stop time from the E4 model,
    E10 latencies, the E5 pedal settle time. A missing measurement is an OPEN FACT: the skill logs
    `open_fact` and returns inf (the P8 convention "no timeout until measured").

Provenance of every number used (U1, §4):
  * W (lanegraph.W, §4.1 "W", D), the rig width / lengths (rig geometry from telemetry + game defs, M/D),
    e_max = (W - w)/2 and the lane-fit heading bound 2 e_max / l_rig (§2.3.4, R);
  * E5 standstill v_max and pedal_settle_s (ident.load_standstill, I);
  * E4 longitudinal map, brake delay / lag, band95 (ident.load_longitudinal, I); b_n = actions.normal_decel
    (§4.1 "b_n", R); the strongest normal brake level of actions.longitudinal_levels (§4.1 levels, I/R);
  * steering delay t_d (ident.load_steering, I);
  * the a_y,valid band table of the gate ranking's routing time (routing.ay_bands of the steering model:
    kinematic.json a_y_valid_by_speed, E3, I; the curve speed is routing.v_curve, §2.4.1, rd27);
  * E8 window bound rho_up(T) and sigma(T_s) (online, ident.OnlineE8, §2.7 / §4.2 rows "ETA and its error
    bound", "sigma_T", I); before the first sample: no E8 timeout, sigma_T = 0 (§2.7, §4.1 sigma_T row);
  * E10 toggle latencies Body.latency[(name, target)] for parkingbrake on and flasher4way on / off (the
    sample runs from the commanding tick's read to the first read showing the state, body.py, so it bounds
    a wait from the commanding tick's progress mark) (§4.2, M);
  * no UI duration bound (§2.6.3 "UI steps", rd9): a UI effect (the safe stop's pause input, a HUD prompt
    after the arrival) is judged at the first P7 idle evidence (Observation.screen_idle) whose reads both
    started T_frame,max (E11) or more after its cause; ui_timing maxima are records, not bounds, and
    "ui.step" is never one (table NEVER_BOUND);
  * the spawn-type numbers 2/19/20/25 (unload easy/medium/hard, long trailer) and 13 (company) of the map
    export (§2.3.8, ts-map TsSpawnPointType, D);
  * the raster cell (lanegraph.raster_cell(W, w), §2.3.4, D/R) as the footprint sample spacing;
  * no other numeric constant. Computation-only numbers are marked "computation".
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass, field

import numpy as np

from ...contracts import (GoalSpec, Goal, LanePlanFailure, LaneRoute, Observation, R79Limits, SkillStatus,
                         StopPlan, STATE_DIM)
from .. import goals as G
from .. import screens as S
from .. import table as TBL
from .ui_skills import live, num, observed_cmd

__all__ = ["make_drive_skills", "DRIVE_SKILL_NAMES", "DriveSkill", "Ledger"]

INF = math.inf
IX, IZ, IPSI, ITH, IDE, IV, IG, IUT, IUB = range(STATE_DIM)
PAUSE_STEP = "safe_stop.pause"        # the safe stop's one UI input (Esc), its trial step name
PAUSE_EXPECT = frozenset({S.DESKTOP})  # Esc while LIVE needs idle evidence, so OCR runs while LIVE (as P9a)
PB = "parkingbrake"                   # Body / plugin toggle name (body.py)
HZ = "flasher4way"                    # Body / plugin toggle name of the hazard warning lights (body.py)
# §3.7 "Hazard" (rd14): the places off the carriageway where the hazard lights stay off (place facet, P7)
NO_HAZARD_PLACES = ("IN_COMPANY", "IN_PARKING", "AT_PUMP", "AT_MARK")


def hazard_seen(obs: Observation) -> bool:
    """The observed hazard switch state (vehicle facet blinkers.hazard, telemetry `hazard`)."""
    v = obs.vehicle or {}
    if v.get("blinker_hazard") is not None:
        return bool(v["blinker_hazard"])
    b = v.get("blinkers")
    return bool(b.get("hazard")) if isinstance(b, dict) else False


def hazard_wanted(obs: Observation) -> bool:
    """§3.7 "Hazard" (rd14) for a rig standing involuntarily (v = 0, PARK_HOLD verified) in S_SAFE_STOP or
    S_RECOVER before it moves: on, unless the place is IN_COMPANY, IN_PARKING, AT_PUMP or AT_MARK. A
    carriageway, a junction, its shoulder and an unknown place count alike (StVO §15 sentence 1: whether the
    rig can be recognised in time is not observed, so the duty takes its safe value; §16(2); HC r.116, 276,
    283)."""
    return G.place_kind(obs) not in NO_HAZARD_PLACES


SIGNAL_FIELDS = ("prefab_uid", "semaphore_id", "semaphores")   # OF36 evidence: the prefab, its light, the list


def signal_evidence(e) -> dict:
    """OF36's evidence carried by P6's executor.SignalUnobserved (§2.4.2 "A mapped signal missing from the
    feed", rd34): `e.evidence`, with prefab_uid (the signalised prefab), semaphore_id (the mapped light never
    reported) and semaphores (the feed's full list at that tick), and whatever else P6 puts there."""
    return dict(e.evidence)


def log_signal_unobserved(sk, ctx, e, **extra) -> dict:
    """Event "signal_unobserved": OF36's three fields at the top level, the exception's whole evidence dict
    and message alongside (rd34: the run logs the prefab uid, the semaphore id and the full list)."""
    ev = signal_evidence(e)
    sk.log(ctx, "signal_unobserved", **{k: ev.get(k) for k in SIGNAL_FIELDS}, evidence=ev, message=str(e),
           of="OF36", **extra)
    return ev


def frame_max(sk, ctx, what: str) -> float | None:
    """T_frame,max (E11) of this run: the running maximum of the run's own ident.FrameMaxTracker, the one
    the runner passes as `frame` to Body (and to the screen and its heartbeat check), read through
    ctx.body.t_frame_max(); else the StateEstimator's (its frame source, else the screen's tracker); only
    without either (tests, sim) the frame.json seed (ident.load_frame), with E11.provisional while that
    seed is provisional. None (open fact E11) when nothing is measured; `what` names the wait it bounds."""
    for src in (getattr(ctx, "body", None), sk.est(ctx)):
        f = getattr(src, "t_frame_max", None)
        if callable(f):
            v = num(f())
            if v is not None:
                return v
    from ... import ident
    try:
        fr = ident.load_frame()
    except (OSError, ValueError, KeyError):
        fr = None                                     # no frame record: not measured
    tf = num(getattr(fr, "T_frame_max", None)) if fr is not None else None
    if tf is None:
        sk.open_fact(ctx, "E11", f"T_frame,max not measured (no frame tracker, no frame.json): {what} has no "
                     "bound")
        return None
    if getattr(fr, "provisional", False):
        sk.open_fact(ctx, "E11.provisional", "no run frame tracker: T_frame,max is frame.json's provisional seed "
                     f"(running.foreground not measured yet); {what} uses it")
    return tf


def toggle_bound(sk, ctx, name: str, target: str) -> float:
    """Bound of a Body toggle wait, from the progress mark of the tick that commands it (§3.7 Body, E10).
    Body's sample runs from the last read before the press was applied to the first read showing the state
    (body.py) and its window is Body.latency[(name, target)] (n >= 59, simulation time). The press counts
    only if a read sees it applied before its release, the first pump at least T_frame,max (E11) after the
    press; reads come once per decision step dt = max(T_loop, t_d) (§4.1 "dt"), so the read before the
    applied one is at most (ceil(T_frame,max / dt) - 1) dt after the commanding tick's read. Bound = that
    + the window; inf with an open fact before the window or T_frame,max is measured (§3.7 bootstrap)."""
    lat = getattr(getattr(ctx, "body", None), "latency", None) or {}
    b = num(lat.get((name, target))) if isinstance(lat, dict) else None
    if b is None:
        sk.open_fact(ctx, f"E10.{name}.{target}", f"E10 confirmation latency of {name} -> {target} not measured "
                     "(Body.latency, n >= 59): the wait for it has no bound")
        return INF
    from ... import actions as ACT
    from ...executor import T_LOOP
    tf = frame_max(sk, ctx, f"the {name} wait")
    if tf is None:
        return INF
    dt = float(ACT.decision_step(T_LOOP, float(ctx.models[1].delay)))
    return b + max(0.0, math.ceil(tf / dt) - 1.0) * dt


_R79 = R79Limits()

DRIVE_SKILL_NAMES = ("plan_trip", "drive_leg", "enter_area", "enter_area(pump)", "exit_area", "exit_area(yard)",
                     "exit_area(turn_around)", "recover", "recover(collision)", "recover(offroad)",
                     "recover(stuck)", "recover(plan_timeout)", "safe_stop", "safe_stop(body_fault)",
                     "ident_live")


# =====================================================================================================
# small helpers
# =====================================================================================================

def _wrap(a: float) -> float:
    return (a + math.pi) % (2.0 * math.pi) - math.pi


def _fwd(psi: float) -> np.ndarray:
    """Unit forward of an SCS heading angle (rad): world.forward_of's convention (-sin, -cos)."""
    return np.array([-math.sin(psi), -math.cos(psi)])


def _yaw_of(d) -> float:
    """Inverse of _fwd (world.yaw_of's convention)."""
    return math.atan2(-float(d[0]), -float(d[1]))


def _speed(obs: Observation) -> float | None:
    return num(G.speed(obs))


def _gear(obs: Observation) -> int:
    g = num(G.vval(obs, "gear"))
    return int(g) if g is not None else 0


def _pose(obs: Observation) -> tuple[float, float, float] | None:
    v = obs.vehicle or {}
    x, z, yaw = num(v.get("x")), num(v.get("z")), num(v.get("yaw"))
    if x is None or z is None or yaw is None:
        return None
    return x, z, yaw


def _theta(obs: Observation) -> float | None:
    """Articulation angle psi1 - psi2 from the vehicle facet (rad); None without a trailer heading."""
    v = obs.vehicle or {}
    a, b = num(v.get("yaw")), num(v.get("trailer_yaw"))
    if a is None or b is None or not v.get("trailer", True):
        return None
    return _wrap(a - b)


def inputs_enabled(ctx) -> bool:
    """The plugin input path is on (bridge `enabled` and `axes_enabled`). Read only: the runner (P12) is the
    only writer of both flags (§2.2 "Input path: one owner")."""
    br = ctx.bridge
    return bool(getattr(br, "enabled", False)) and bool(getattr(br, "axes_enabled", False))


def footprint_rings(X, geom) -> list:
    """The rig footprint of state X as world (x, z) rings, one per body (tractor, then trailer):
    rig.footprint_points sampled at the raster cell lanegraph.raster_cell(W, w) (§2.3.2, §2.3.4), split at
    the tractor template's point count (rig._templates, the same samples footprint_points uses)."""
    from ... import rig as RIG
    from ...lanegraph import W, raster_cell
    cell = raster_cell(W, float(geom.w))
    pts = RIG.footprint_points(np.asarray(X, float).reshape(1, -1), geom, cell)[0]
    n_tr = len(RIG._templates(geom, cell)[0])
    rings = [pts[:n_tr]] + ([pts[n_tr:]] if len(pts) > n_tr else [])
    return [np.asarray(r, float).tolist() for r in rings]


def ref_points(ctx, obs: Observation) -> dict:
    """The two telemetry placement points (the positions the game holds for the vehicles, §2.3.8 "Delivery
    mark"): {"tractor": (x, z, yaw), "trailer": (x, z, yaw) | None}; tractor from the vehicle facet, trailer
    from the telemetry's trailer[0].placement."""
    out = {"tractor": _pose(obs), "trailer": None}
    try:
        tel = ctx.bridge.read()
        trs = getattr(tel, "trailer", None)
        tr = trs[0] if trs is not None else None
        if tr is not None and int(getattr(tr, "connected", 0) or 0):
            pl = tr.placement
            yaw = num((obs.vehicle or {}).get("trailer_yaw"))
            out["trailer"] = (float(pl.x), float(pl.z), yaw if yaw is not None else 2.0 * math.pi * float(pl.heading))
    except (AttributeError, IndexError, TypeError, ValueError):
        pass
    return out


def _offset(p, m) -> dict | None:
    """Offset of a reference point p = (x, z, yaw) from the mark m = (x, z): world (dx, dz) and the body
    frame (along its forward, lateral to its right: rig.footprint_points' f, r convention)."""
    if p is None:
        return None
    d = np.array([p[0] - m[0], p[1] - m[1]], float)
    f = _fwd(p[2])
    r = np.array([math.cos(p[2]), -math.sin(p[2])])
    return {"dx": float(d[0]), "dz": float(d[1]), "along": float(d @ f), "lateral": float(d @ r)}


# Spawn-point types of the map export (§2.3.8 "Source of the spawn-type meanings": ts-map TsSpawnPointType,
# counts per prefab class checked; D): unload easy / medium / hard, long trailer; company point.
UNLOAD_EASY, UNLOAD_MEDIUM, UNLOAD_HARD, LONG_TRAILER, COMPANY_POS = 2, 19, 20, 25, 13
UNLOAD_KINDS = (UNLOAD_EASY, UNLOAD_MEDIUM, UNLOAD_HARD, LONG_TRAILER)


def with_body(spec: GoalSpec, body: str) -> GoalSpec:
    """`spec` with the footprint its goal test uses (§2.3.8 "Which body a goal tests"; `whole_rig` kept equal
    to body == "rig", the contracts' sync rule)."""
    import dataclasses
    return dataclasses.replace(spec, body=body, whole_rig=(body == "rig"))


def rest_goal(spec: GoalSpec) -> GoalSpec:
    """Rest trigger (hud_parking): every footprint point of the whole rig inside (§2.3.8)."""
    return with_body(spec, "rig")


def pump_goal(spec: GoalSpec) -> GoalSpec:
    """Pump (spawn type 3): the tractor's footprint in the pose rectangle (§2.3.8: the tank and the
    HUD_REFUEL test belong to the truck)."""
    return with_body(spec, "tractor")


def body_ref(geom, body: str) -> float | None:
    """The body's placement point (the position the game holds for the vehicle, the point a spawn point
    places) ahead of the body's own reference, m (§2.3.8 rd47 question 4, P1's RigGeometry): tractor_ref, ahead
    of the rear axle (telemetry wheel_pos; §2.3.1 D1: placement = rear + f(psi1)·z_rear); trailer_ref, ahead of
    the kingpin (the trailer's hook_position). None when the geometry has none (no trailer)."""
    v = getattr(geom, f"{body}_ref", None) if body in ("tractor", "trailer") else None
    return None if v is None else float(v)


def pose_polygon(geom, body: str, pose, ref: float, r: float) -> np.ndarray | None:
    """GoalSpec.polygon of a pose goal (§2.3.8 "Goals" rd47: the body's outline at the spawn pose, grown by
    r): the tested body's outline as rig.footprint_points "body" (tractor [-tractor_rear, tractor_front] about
    the rear axle, trailer [-trailer_rear, trailer_front] about the kingpin, both at half-width w/2), placed
    with its placement point (`ref` ahead of the reference, body_ref) at the spawn pose (x, z, yaw; yaw the
    body's heading, f = (-sin, -cos)), every side moved out by r. (4, 2) corners: front-left, front-right,
    rear-right, rear-left. None for a trailer goal of a rig without a trailer (geom.L2 None)."""
    if body == "tractor":
        lo, hi = -float(geom.tractor_rear), float(geom.tractor_front)
    elif body == "trailer" and geom.L2 is not None:
        lo, hi = -float(geom.trailer_rear), float(geom.trailer_front)
    else:
        return None
    lo, hi, hw = lo - ref - r, hi - ref + r, 0.5 * float(geom.w) + r
    x, z, yaw = (float(c) for c in pose)
    o, f, rt = np.array([x, z]), _fwd(yaw), np.array([math.cos(yaw), -math.sin(yaw)])
    return np.array([o + hi * f - hw * rt, o + hi * f + hw * rt, o + lo * f + hw * rt, o + lo * f - hw * rt])


def with_pose_polygon(spec: GoalSpec, geom) -> tuple[GoalSpec | None, dict]:
    """A pose goal with its GoalSpec.polygon (rd47; P4a's area search requires it): pose_polygon of the tested
    body (spec.body: "tractor" at a pump, "trailer" at an unload spot) at spec.pose, with r the area raster
    cell (lanegraph.raster_cell(W, w), §2.3.4 r = e_max/2). Returns (spec, record); (None, record) when the
    polygon cannot be derived (no pose, body "rig", no reference offset, no trailer)."""
    import dataclasses
    from ...lanegraph import W, raster_cell
    rec: dict = {"body": spec.body, "pose": None if spec.pose is None else [float(c) for c in spec.pose]}
    if spec.pose is None or spec.body not in ("tractor", "trailer"):
        return None, dict(rec, why=f"pose goal of body {spec.body!r} with pose {spec.pose}: no tested body outline")
    ref = body_ref(geom, spec.body)
    if ref is None:
        return None, dict(rec, why=f"no {spec.body} reference offset (RigGeometry.{spec.body}_ref is None)")
    r = float(raster_cell(W, float(geom.w)))
    poly = pose_polygon(geom, spec.body, spec.pose, ref, r)
    rec.update(ref=ref, r=r)
    if poly is None:
        return None, dict(rec, why="trailer goal without a trailer (RigGeometry.L2 None)")
    return dataclasses.replace(spec, polygon=poly), dict(rec, polygon=poly.tolist())


def _goal_id(goal: Goal | None):
    from ..table import goal_ident
    return goal_ident(goal)


def _events(obs: Observation) -> list[str]:
    return [str(n) for n, _ in (obs.events or ())]


def _emit(ctx, kind: str, /, **data) -> None:
    lg = getattr(ctx, "log", None)
    if lg is None:
        return
    try:
        lg.emit(kind, None, **data)
    except Exception:
        pass


# =====================================================================================================
# route geometry (observation-side checks)
# =====================================================================================================

class Track:
    """A LaneRoute's span centrelines as segments in route arclength (spans keep their own s frame)."""

    def __init__(self, route) -> None:
        A, B, SA, SB, HW = [], [], [], [], []
        for sp in route.spans:
            c = np.asarray(sp.centre, float)
            if len(c) < 2:
                continue
            seg = np.linalg.norm(np.diff(c, axis=0), axis=1)
            s = float(sp.s0) + np.r_[0.0, np.cumsum(seg)]
            w = np.broadcast_to(np.asarray(sp.width, float), (len(c),))
            A.append(c[:-1]); B.append(c[1:]); SA.append(s[:-1]); SB.append(s[1:])
            HW.append(0.5 * np.minimum(w[:-1], w[1:]))
        self.length = float(route.length)
        if A:
            self.a, self.b = np.concatenate(A), np.concatenate(B)
            self.sa, self.sb, self.hw = np.concatenate(SA), np.concatenate(SB), np.concatenate(HW)
        else:
            self.a = self.b = np.zeros((0, 2))
            self.sa = self.sb = self.hw = np.zeros(0)

    def project(self, q, s_lo: float = -INF, s_hi: float = INF) -> tuple[float, float, float] | None:
        """(route s, lateral distance, lane half width) of the nearest centreline point among the segments
        overlapping [s_lo, s_hi] (default: all), None if none."""
        if not len(self.a):
            return None
        q = np.asarray(q, float)
        if s_lo > -INF or s_hi < INF:
            m = (self.sb >= s_lo) & (self.sa <= s_hi)
            if not m.any():
                return None
            a, b, sa, sb, hw = self.a[m], self.b[m], self.sa[m], self.sb[m], self.hw[m]
        else:
            a, b, sa, sb, hw = self.a, self.b, self.sa, self.sb, self.hw
        d = b - a
        L2 = np.maximum(np.einsum("ij,ij->i", d, d), np.finfo(float).tiny)
        t = np.clip(np.einsum("ij,ij->i", q - a, d) / L2, 0.0, 1.0)
        p = a + t[:, None] * d
        dist = np.linalg.norm(p - q, axis=1)
        i = int(np.argmin(dist))
        return float(sa[i] + t[i] * (sb[i] - sa[i])), float(dist[i]), float(hw[i])


def rig_length(geom) -> float:
    """l_rig: extent along the heading of the straight rig's footprint (rig.footprint_points, M/D)."""
    from ... import rig as RIG
    from ...lanegraph import W, raster_cell
    X = np.zeros((1, STATE_DIM))
    pts = RIG.footprint_points(X, geom, raster_cell(W, float(geom.w)))[0]
    f = _fwd(0.0)
    proj = pts @ f
    return float(proj.max() - proj.min())


def lane_frame_heading(route, X, geom, l_rig: float, area=None) -> tuple[bool, dict]:
    """rd64 (§2.3.8 "At a curved exit", "Verify"): the heading part of the gate goal test, in the lane frame
    of the next leg's route (lanegraph.lane_frame, P2), as P4a's search_area._gate_lane_goal makes it, so the
    goal implies the verify:
      |psi1 - psi_L(s_1)| <= tol and |theta - (psi_L(s_1) - psi_L(s_2))| <= tol, tol = 2 e_max / l_rig,
      e_max = (W(s_1) - w)/2;
    psi_L the frame's tangent heading (search_area.frame_psi, P4a's), s_1 the projection of the tractor's
    rear axle, s_2 that of the trailer's axle (L2 behind the kingpin, which lies a behind the rear axle); no
    trailer: the theta term is not tested. X: the measured state row (STATE_DIM). The frame: the gate goal's
    own (search_area.gate_frame(route, area): the route's first spans up to the first one wholly outside the
    attempt's area raster) when P4a exposes it and the attempt's area raster is given, else the whole route's
    (the two agree inside the goal region; only a route coming back near the yard could project elsewhere).
    Returns (ok, record)."""
    from ... import lanegraph as LG
    from ... import search_area as SA
    frame_psi = getattr(SA, "frame_psi", None) or SA._frame_psi
    IX, IZ, IPSI, ITH = 0, 1, 2, 3                       # contracts STATE_DIM layout (rig.py, search_area.py)
    x = np.asarray(X, float).reshape(-1)
    psi, th = float(x[IPSI]), float(x[ITH])
    f = _fwd(psi)
    o = np.array([float(x[IX]), float(x[IZ])])
    pts = [o]
    trailer = getattr(geom, "L2", None) is not None
    if trailer:
        kp = o - float(geom.a) * f
        pts.append(kp - float(geom.L2) * _fwd(psi - th))
    gf = getattr(SA, "gate_frame", None) if area is not None else None
    fr = None
    if callable(gf):
        try:
            fr = gf(route, area)
        except ValueError:                       # no span reaches the raster: the goal has no frame either
            fr = None
    used = "gate" if fr is not None else "route"
    if fr is None:
        fr = LG.lane_frame(route)
    sv, _, _ = fr.project(np.asarray(pts, float))
    s1 = float(sv[0])
    p1 = float(frame_psi(fr, s1)[0])
    tol = (float(fr.width_at(np.array([s1]))[0]) - float(geom.w)) / float(l_rig)
    e_psi = float(_wrap_pi(psi - p1))
    rec = {"s_1": s1, "psi_L1": p1, "tol": tol, "e_psi": e_psi,
           "frame": used}
    ok = abs(e_psi) <= tol
    if trailer:
        s2 = float(sv[1])
        e_th = float(_wrap_pi(th - _wrap_pi(p1 - float(frame_psi(fr, s2)[0]))))
        rec.update(s_2=s2, e_theta=e_th)
        ok = ok and abs(e_th) <= tol
    return bool(ok), rec


def _wrap_pi(a: float) -> float:
    return (float(a) + math.pi) % (2.0 * math.pi) - math.pi


def lane_fit_bound(geom) -> float:
    """§2.3.4 heading envelope: a rig of length l_rig stays inside the lane band e_max = (W - w)/2 only if
    |heading error| <= 2 e_max / l_rig (W: lanegraph.W, D; w, l_rig: rig geometry, M/D)."""
    from ...lanegraph import W
    e_max = (float(W) - float(geom.w)) / 2.0
    return 2.0 * e_max / rig_length(geom)


# =====================================================================================================
# the ledger shared by one make_drive_skills() call
# =====================================================================================================

@dataclass
class Leg:
    goal_id: object
    kind: str                       # "deliver" | "prefab" | "layby"
    route: object                   # LaneRoute; its end is the handover point s_h (§2.3.8)
    goal: GoalSpec
    stop_at_end: bool = True        # an area leg: the executor's stop wall at s_h (DriveTask.stop_at_end)
    nodes: frozenset = frozenset()

    @property
    def s_end(self) -> float:
        return float(self.route.length)


def goal_key(spec: GoalSpec | None) -> tuple | None:
    """Identity of a goal region (computation: exact map values, no rounding): kind and the polygon / pose
    values (not the body, which P9b sets on P10's targets, §2.3.8)."""
    if spec is None:
        return None
    poly = None if spec.polygon is None else np.asarray(spec.polygon, float).tobytes()
    pose = None if spec.pose is None else tuple(float(v) for v in spec.pose)
    return (spec.kind, poly, pose)


class AreaTimes:
    """`tripplan.AreaTimer` from this run's own area-mode plans (§2.3.8, §2.7 T_enter / T_exit): the
    time-to-goal of the first complete plan of each S_ENTER_AREA / S_EXIT_AREA attempt, recorded per goal
    region. The entry's first solve starts at the handover point s_h with v = 0 (§2.3.8 "Handover"), which is
    the road exit pose plan_time(..., "enter") asks for; the exit's starts at the parked pose. None for a
    region not yet planned in this run: P4's area mode has no entry point that plans from a map pose without
    the rig there (search._solve_area, OPEN FACT until then)."""

    def __init__(self) -> None:
        self.t: dict = {}

    def record(self, which: str, spec: GoalSpec | None, T: float, dest=None) -> None:
        k = (which, goal_key(spec) if which != "deliver" else repr(dest))
        if T is not None and math.isfinite(T) and T >= 0.0:
            self.t[k] = float(T)

    def plan_time(self, md, which: str, goal: GoalSpec | None, pose: tuple, dest=None) -> float | None:
        return self.t.get((which, goal_key(goal) if which != "deliver" else repr(dest)))


@dataclass
class Ledger:
    estimator: object = None
    drive_factory: object = None
    ident: str | None = None
    experiments: dict = field(default_factory=dict)
    area_times: AreaTimes = field(default_factory=AreaTimes)
    plan_pose: tuple | None = None   # pose of the last full P10 plan (origin of StopPlan.s)
    plan_job: object = None          # the job route that plan was made on (TripPlanner.check's s runs on it)
    exit_start: str | None = None    # rd85: the start key the last exit verified at (S_PLAN keeps P10's plan_start)
    s_trip: float | None = None      # the last route s of TripPlanner.check (drive_leg): rd83's area_bound_terms s
    last_entered: GoalSpec | None = None             # P10 target of the last verified entry (AreaTimes "exit")
    leg: Leg | None = None
    job_route: object = None
    stopping: object = None          # an aborted executor.Drive still braking to a stop (normal stop)
    tried: dict = field(default_factory=dict)        # single trials: target key -> set of tried pose keys
    open_facts: set = field(default_factory=set)
    attached: set = field(default_factory=set)      # id() of trip planners attach()ed to the run's ctx
    trip_key: tuple | None = None                   # job route node steps of the last P10 plan
    dropped: set = field(default_factory=set)       # stop keys of this full plan whose leg is a LanePlanFailure
    moved: bool = True                              # an executor was ticked since the last P10 plan
    _world: object = None
    _world_md: object = None
    _ego_est: object = None
    _standstill: object = False      # False = not loaded yet; None = not available
    _rig: tuple | None = None
    sigma_last: tuple | None = None  # (T_s, sigma_T) of the last lane DP's evaluation of the E8 rule
    e8_samples: int = 0

    # ---- models (loaded once)
    def standstill(self):
        if self._standstill is False:
            from ... import ident
            try:
                self._standstill = ident.load_standstill()
            except (OSError, ValueError, KeyError):
                self._standstill = None
        return self._standstill

    # ---- E8 online (§2.7): the run's ident.OnlineE8; travel_time.json is not loaded by any consumer
    @staticmethod
    def e8(ctx):
        """The run's online E8 estimator (anything with rho_up(T)): the trip planner's source first, so P10
        and P9b read and feed one instance; else ctx.e8 / ctx.models.e8 / ctx.models.online_e8 (the places
        TripPlanner.attach looks). None: no estimator on the run."""
        trip = getattr(ctx, "trip", None)
        models = getattr(ctx, "models", None)
        for src in (getattr(trip, "travel", None), getattr(ctx, "e8", None), getattr(models, "e8", None),
                    getattr(models, "online_e8", None)):
            if src is not None and callable(getattr(src, "rho_up", None)):
                return src
        return None

    def ensure_e8(self, ctx):
        """The run's online E8 estimator; when the run has none (no runner placed one), one ident.OnlineE8 is
        created and put on ctx.e8, where TripPlanner.attach finds it, so P10 and P9b share it (§2.7: P9b
        feeds it). None if ident has no OnlineE8."""
        src = self.e8(ctx)
        if src is not None:
            return src
        from ... import ident
        cls = getattr(ident, "OnlineE8", None)
        if cls is None:
            return None
        src = cls()
        try:
            ctx.e8 = src
        except AttributeError:
            return None
        trip = getattr(ctx, "trip", None)
        if trip is not None and hasattr(trip, "travel") and getattr(trip, "travel", None) is None:
            trip.travel = src                 # a planner attached before the estimator existed
        _emit(ctx, "e8", what="created", why="no online E8 estimator on the run: ident.OnlineE8 put on ctx.e8")
        return src

    def feed_e8(self, ctx, kind: str, predicted_s: float, actual_s: float, **info) -> None:
        """One E8 sample (§2.7 "Samples"): rho = actual / predicted, LIVE time only, the prediction made at
        the interval's start. Fed to ident.OnlineE8.add(actual_s, predicted_s, kind) and logged as
        `eta.sample` (with ident's record when it returns one)."""
        if not (predicted_s is not None and actual_s is not None and math.isfinite(predicted_s)
                and math.isfinite(actual_s) and predicted_s > 0.0 and actual_s >= 0.0):
            return
        src = self.ensure_e8(ctx)
        rec = None
        if src is not None and callable(getattr(src, "add", None)):
            try:
                rec = src.add(float(actual_s), float(predicted_s), kind=kind)
            except (TypeError, ValueError) as e:
                _emit(ctx, "error", why=f"OnlineE8.add failed: {e!r}")
        self.e8_samples += 1
        _emit(ctx, "eta.sample", kind=kind, predicted_s=float(predicted_s), actual_s=float(actual_s),
              rho=float(actual_s) / float(predicted_s), fed=src is not None, record=rec, **info)

    def sigma_rule(self, ctx):
        """sigma_T(T_s) of §2.7 for the lane DP (lanedp evaluates it at its own T_s, the median predicted
        duration of the route's lane-pair stretches): tripplan.E8View.sigma of the run's source; 0 before the
        first window and without a source (§2.7 "Before the first window, sigma_T = 0"). The evaluation is
        kept (sigma_last) for executor.Drive, which takes sigma_T as a number."""
        from ...tripplan import E8View
        src = self.e8(ctx)
        view = E8View(src) if src is not None else None

        def rule(T_s: float) -> float:
            s = float(view.sigma(T_s)) if view is not None else 0.0
            self.sigma_last = (float(T_s), s)
            return s
        return rule

    def sigma_drive(self) -> float:
        """sigma_T for executor.Drive: the rule's value at the T_s of the last lane DP (plan_trip); 0 before
        any (the rule's value at T_s = 0, no lane-pair stretch measured)."""
        return float(self.sigma_last[1]) if self.sigma_last is not None else 0.0

    # ---- ego state for planning (P5 WorldEstimator.ego, P1 geometry)
    def world(self, ctx):
        if self._world is None or self._world_md is not ctx.md:
            from ...world import WorldEstimator
            self._world = WorldEstimator(ctx.md, ctx.models, ctx.clock,
                                         persist_range=getattr(ctx, "persist_range", False),
                                         rig_dims=getattr(ctx, "rig_dims", None))
            self._world_md = ctx.md
        return self._world

    def ego(self, ctx, tel=None):
        """P5 EgoState (X, geometry, mass, grade) from one telemetry read; a map-free estimator (no lane
        book: cheap enough for a braking tick)."""
        if self._ego_est is None:
            from ...world import WorldEstimator
            self._ego_est = WorldEstimator(None, ctx.models, ctx.clock,
                                           persist_range=getattr(ctx, "persist_range", False),
                                           rig_dims=getattr(ctx, "rig_dims", None))
        tel = tel if tel is not None else ctx.bridge.read()
        return self._ego_est.ego(tel, float(ctx.clock.now()))

    def rig(self, ctx, geom) -> tuple[float, float]:
        """(l_rig, lane-fit heading bound) of the current rig geometry (cached per geometry object)."""
        if self._rig is None or self._rig[0] is not geom:
            self._rig = (geom, rig_length(geom), lane_fit_bound(geom))
        return self._rig[1], self._rig[2]


# =====================================================================================================
# the stop sequence (safe_stop, recover): normal stop, PARK_HOLD, brake released, E5 standstill
# =====================================================================================================

class Stopper:
    """Phases: "brake" (moving: the aborted Drive's own brake-to-stop tail, else the strongest normal brake
    level, steering untouched) -> "park" (|v| <= v_max: parking brake commanded through Body, the brake kept
    until telemetry shows the parking brake, released at once if reverse engages) -> "release" (pedals
    commanded to 0 until an observation shows both at 0) -> "settle" (E5: |v| <= v_max with both pedals
    released for their pedal_settle_s, counted from that observation as the estimator's standstill facet
    counts it) -> "hazard" (§3.7 "Hazard", rd14: from the first observation showing PARK_HOLD the hazard
    lights are commanded on, or off at IN_COMPANY / IN_PARKING / AT_PUMP / AT_MARK; waits until they show
    the commanded state; skipped when they already do) -> "held".
    With `use_parking=False` (latched parkingbrake fault): "brake" -> "released" (brake released at v = 0)."""

    def __init__(self, skill: "DriveSkill") -> None:
        self.sk = skill
        self.phase = "brake"
        self.t_rel: float | None = None           # first observation showing both pedals released
        self.t_cmd_rel: float | None = None       # tick the pedal release was commanded
        self.v0: float | None = None
        self.T_brake: float | None = None
        self.t_rev_logged = False
        self.hz_want: bool | None = None          # §3.7 hazard command once PARK_HOLD is verified
        self.t_hud: float | None = None           # HUD reading requested (AT_PUMP decision, §2.6.1 place table)

    def v_max(self) -> float | None:
        m = self.sk.L.standstill()
        return float(m.v_max) if m is not None else None

    def settle_s(self) -> float | None:
        m = self.sk.L.standstill()
        ps = getattr(m, "pedal_settle_s", None) if m is not None else None
        return num(ps.get("brake")) if isinstance(ps, dict) else None

    def settle_bound(self, ctx) -> float:
        """Bound of the settle phase: the larger pedal settle time (E5 pedal_settle_s; each pedal's released
        time is >= 0 when the phase starts, so neither needs longer than its settle time) plus one decision
        step dt (the facet turns True on the first tick at or after that count)."""
        m = self.sk.L.standstill()
        ps = getattr(m, "pedal_settle_s", None) if m is not None else None
        vals = [num(ps.get(n)) for n in ("throttle", "brake")] if isinstance(ps, dict) else [None]
        dt = self.tick_dt(ctx)
        if any(x is None for x in vals) or dt is None:
            return INF
        return max(vals) + dt

    def tick_dt(self, ctx) -> float | None:
        """Decision step dt = max(T_loop, t_d) (§4.1 "dt"; executor.T_LOOP, E1 delay): the tick period."""
        from ... import actions as ACT
        from ...executor import T_LOOP
        return float(ACT.decision_step(T_LOOP, float(ctx.models[1].delay)))

    def release_bound(self, ctx) -> float:
        """Bound of the release phase (pedals commanded to 0 until an observation shows both at 0): the
        frame that takes the published input starts within T_frame,max and publishes it within another
        T_frame,max (E11: the run's frame tracker, frame_max, M); the next tick reads it within one decision
        step dt = max(T_loop, t_d) (§4.1 "dt"; executor.T_LOOP, E1)."""
        tf = frame_max(self.sk, ctx, "the pedal release readback")
        if tf is None:
            return INF
        dt = self.tick_dt(ctx)
        return INF if dt is None else 2.0 * tf + dt

    def mass_grade(self, ctx) -> tuple:
        """(mass or None = the identified rig, grade) of the P5 ego state (an exception is a software fault)."""
        ego = self.sk.L.ego(ctx)
        return (ego.mass_kg if math.isfinite(ego.mass_kg) else None), float(ego.grade or 0.0)

    def brake_input(self, ctx, v: float, gear: int, mg: tuple | None = None) -> float:
        """Brake input of the strongest normal level at (v, m, grade) (actions.longitudinal_levels, I/R)."""
        from ... import actions as ACT
        lon = ctx.models[0]
        m, grade = mg if mg is not None else self.mass_grade(ctx)
        gd = -1 if gear < 0 else 1
        b_n = ACT.normal_decel(abs(v), m, gd * grade, lon, _R79)
        vm = self.v_max() or 0.0
        lv = ACT.longitudinal_levels(abs(v), m, grade, gd, lon, b_n, v_stand=vm, allow_reverse=False)
        br = [l for l in lv if l.normal and l.brake > 0.0 and l.throttle <= 0.0 and not l.parking_brake]
        return float(max(br, key=lambda l: l.brake).brake) if br else 0.0

    def step(self, ctx, obs: Observation, use_parking: bool = True) -> str:
        sk = self.sk
        v = _speed(obs)
        vm = self.v_max()
        if vm is None:
            sk.open_fact(ctx, "E5", "no E5 standstill model (ident.load_standstill): v_max = 0 is used (the "
                         "strict reading, as world.py does)")
            vm = 0.0
        if self.sk.L.standstill() is not None and getattr(self.sk.L.standstill(), "provisional", False):
            sk.open_fact(ctx, "E5.provisional", "E5 standstill model is provisional (v_max = 0)")
        if v is None:
            return self.phase
        first = self.v0 is None
        if first:
            self.v0, self.t_obs0 = abs(v), float(obs.t)
            self._quad_start(ctx, vm)
        gear = _gear(obs)
        if abs(v) > vm:
            self.t_rel = self.t_cmd_rel = None
            if self.phase not in ("brake",):
                sk.log(ctx, "stop", what="moving again", v=v, phase=self.phase)
            self.phase = "brake"
            drv = sk.L.stopping
            sk.L.moved = True
            from ...executor import SignalUnobserved
            try:
                if drv is not None:
                    drv.tick(obs)                 # executor: incumbent's brake-to-stop tail (C9), lane kept
            except SignalUnobserved as e:
                # rd34 while already stopping: the evidence is logged, the stop goes on at the normal brake level
                log_signal_unobserved(sk, ctx, e, during="stop")
                release_drive(drv)                # (the Drive frees itself on a raising tick; idempotent)
                sk.L.stopping = drv = None
            except Exception as e:
                # a software fault of the stopping Drive (S11: MemoryError rebuilding its road raster
                # after the fault that started this stop): the stop must not end on it, so it goes on at the
                # normal brake level without that Drive, the fault logged with its traceback
                import traceback
                sk.log(ctx, "error", why=f"the stopping Drive's tick raised {e!r}: the stop goes on at the normal "
                       "brake level without it", cause="stopping_drive_fault", traceback=traceback.format_exc())
                release_drive(drv)
                sk.L.stopping = drv = None
            if drv is None:
                ctx.bridge.set_axes(throttle=0.0, brake=self.brake_input(ctx, v, gear))
            if first:                             # the command went out t_cmd - t_obs after the observation
                self.t_cmd0 = float(ctx.clock.now())
            self._quad_step(ctx)
            return self.phase
        # |v| <= v_max (the trigger only: the E5 rule needs the pedals released)
        if sk.L.stopping is not None:
            release_drive(sk.L.stopping)          # a cancel once the rig holds: nothing ticks that Drive again
            sk.L.stopping = None                  # the executor stopped; this sequence holds the rig now
        if not use_parking:
            ctx.bridge.set_axes(throttle=0.0, brake=0.0)
            self.t_rel = self.t_rel if self.t_rel is not None else float(obs.t)
            self.phase = "released"
            return self.phase
        held = G.parking_brake(obs)
        # §3.7 "Hazard": once v = 0 and PARK_HOLD is verified, the rig stands involuntarily (S_SAFE_STOP,
        # S_RECOVER before move-off): hazard lights on, except at the places off the carriageway
        if held and self.hz_want is None:
            self.hz_want = self._hazard_decision(ctx, obs)
        hz = {"hazard": self.hz_want} if self.hz_want is not None else {}
        cmd = observed_cmd(obs, parking_brake=True, **hz)
        body = getattr(ctx, "body", None)
        if body is not None and cmd is not None:
            body.update(float(obs.t), cmd)
        elif body is None:
            sk.open_fact(ctx, "no_body", "ctx.body is missing: PARK_HOLD cannot be commanded")
        if gear < 0 and not self.t_rev_logged:
            sk.log(ctx, "timing", what="E5_t_rev_bound", t=obs.t,
                   note="g = -1 seen at a standstill during the stop: brake released at once")
            self.t_rev_logged = True
        if held or gear < 0:
            if self.t_cmd_rel is None:
                ctx.bridge.set_axes(throttle=0.0, brake=0.0)
                self.t_cmd_rel = float(obs.t)
            if self.t_rel is None:
                rel = (obs.vehicle or {}).get("pedal_released_s")
                if isinstance(rel, dict) and any(rel.get(n) is None for n in ("throttle", "brake")):
                    self.phase = "release"        # commanded; telemetry does not show both pedals at 0 yet
                    return self.phase
                self.t_rel = float(obs.t)         # first observation with both released (E5's count start)
            st = self.settle_s()
            if st is None:
                sk.open_fact(ctx, "E5.pedal_settle", "E5 pedal_settle_s['brake'] missing: standstill with the "
                             "pedals released cannot be confirmed")
                self.phase = "settle"
            elif held and self._settled(obs, st):
                # held once the hazard lights show the commanded state too (§3.7 "Hazard")
                self.phase = "held" if hazard_seen(obs) == self.hz_want else "hazard"
            else:
                self.phase = "settle"
        else:
            ctx.bridge.set_axes(throttle=0.0)     # brake kept until the parking brake holds (arcade)
            self.phase = "park"
        return self.phase

    def _hazard_decision(self, ctx, obs: Observation) -> bool | None:
        """§3.7 "Hazard" at the first observations with PARK_HOLD: True (on) unless the place facet is
        IN_COMPANY / IN_PARKING / AT_PUMP / AT_MARK (False). AT_PUMP is "inside a gas-station prefab and hud
        == HUD_REFUEL" (P7 place table, §2.6.1), and the HUD is read while LIVE only on a skill's request:
        with the rig inside a gas-station prefab and no reading, the HUD is requested and the decision waits
        (None) for the first idle evidence read after the request (§2.6.3 "UI steps", rd9: no duration);
        not AT_PUMP there: on. AT_MARK lies inside a company prefab, IN_COMPANY without the HUD."""
        sk = self.sk
        if not hazard_wanted(obs):
            return self._decided(ctx, obs, False, "place")
        if obs.screen != S.NOT_READ or not self._in_gas_station(ctx):
            return self._decided(ctx, obs, True, "place")
        if self.t_hud is None:
            self.t_hud = float(obs.t)
            sk._expect(ctx, {S.HUD_REFUEL, S.HUD_DELIVER})
            if sk.est(ctx) is None or not hasattr(sk.est(ctx), "expect_screen"):
                return self._decided(ctx, obs, True, "no estimator to read the HUD")
            return None
        if sk.idle_since(ctx, obs, self.t_hud):
            return self._decided(ctx, obs, True, f"idle on {obs.screen} after the HUD request: not AT_PUMP")
        return None

    def _decided(self, ctx, obs: Observation, want: bool, why: str) -> bool:
        if self.t_hud is not None:
            self.sk._expect(ctx, ())               # the HUD request ends with the decision
        self.sk.log(ctx, "stop", what="hazard", on=want, place=obs.place, screen=obs.screen, why=why,
                    rule="§3.7 Hazard: on at an involuntary standstill except IN_COMPANY / IN_PARKING / "
                         "AT_PUMP / AT_MARK")
        return want

    def _in_gas_station(self, ctx) -> bool:
        """The rig centre lies in a gas-station prefab (P7 PlaceResult.prefabs of this tick, PlaceMap gas)."""
        info = getattr(self.sk.est(ctx), "place_info", None)
        uids = tuple(getattr(info, "prefabs", ()) or ())
        if not uids or getattr(ctx, "md", None) is None:
            return False
        from ..observe import place_map
        pm = place_map(ctx.md)
        return any(bool(getattr(pm.prefab(u), "gas", False)) for u in uids)

    def _settled(self, obs: Observation, st: float) -> bool:
        """E5 confirmation as the estimator states it (§5 E5, P7 observe "standstill"): its standstill facet
        when it reports one (|v| <= v_max with both pedals released for their settle times, counted from the
        first tick telemetry shows them released, LIVE time only); without the facet (no E5 model in the
        estimator) the same rule on its pedal_released_s with this skill's E5 model; without either, the
        time since the release command."""
        veh = obs.vehicle or {}
        f = veh.get("standstill")
        if f is not None:
            return bool(f)
        rel = veh.get("pedal_released_s")
        m = self.sk.L.standstill()
        ps = getattr(m, "pedal_settle_s", None) if m is not None else None
        if isinstance(rel, dict) and isinstance(ps, dict):
            for name in ("throttle", "brake"):
                need, have = num(ps.get(name)), num(rel.get(name))
                if need is None or have is None or have < need:
                    return False
            return True
        return float(obs.t) - self.t_rel >= st

    def bound(self, ctx) -> float:
        """Bound of the current phase (from its start; the phase name is the progress mark)."""
        if self.phase == "brake":
            if self.T_brake is None:
                self._quad_step(ctx, finish_only=True)
            return self.T_brake if self.T_brake is not None else INF
        if self.phase == "park":
            return toggle_bound(self.sk, ctx, PB, "on")
        if self.phase == "hazard":
            # undecided: the HUD reading that decides AT_PUMP is UI evidence, no duration (§2.6.3 "UI steps",
            # rd9); decided: the toggle's E10 confirmation window
            if self.hz_want is None:
                return INF
            return toggle_bound(self.sk, ctx, HZ, "on" if self.hz_want else "off")
        if self.phase == "release":
            return self.release_bound(ctx)
        if self.phase == "settle":
            return self.settle_bound(ctx)
        if self.phase == "released":
            st = self.settle_s()
            return st if st is not None else INF
        return INF

    # §2.3.6 T_stop with the E4 95 % band: d_b + tau_b + t_d + integral dv / a_lo(v) from v_max to v0,
    # a_lo = identified deceleration of the strongest normal brake level at v minus its band95 (I), plus
    # the measured latency of the first brake command. One level-set evaluation per tick (actions.
    # longitudinal_levels is the expensive part), so no tick blocks: the bound is inf until it is complete.
    QUAD_N = 8                                    # computation: trapezoid nodes in v (decel ~ constant in v)

    def _quad_start(self, ctx, vm: float) -> None:
        self._mg = self.mass_grade(ctx)
        self._qv = list(np.linspace(vm, self.v0, self.QUAD_N)) if self.v0 > vm else []
        self._qi: list[float] = []
        self._qbad = False

    def _quad_step(self, ctx, finish_only: bool = False) -> None:
        if self.T_brake is not None or not hasattr(self, "_qv"):
            return
        lon = ctx.models[0]
        if self._qv and not finish_only:
            v = float(self._qv[len(self._qi)]) if len(self._qi) < len(self._qv) else None
            if v is not None:
                m, grade = self._mg
                b = self.brake_input(ctx, v, 1, self._mg)
                a = -float(lon.accel(v, 0.0, b, m, grade)) - float(np.nan_to_num(lon.band95(v, 0.0, b, m, grade),
                                                                                   nan=INF))
                if not (a > 0.0 and math.isfinite(a)):
                    self._qbad = True
                    self.sk.open_fact(ctx, "E4.stop_band", "E4 band95 leaves no guaranteed deceleration at the "
                                      "normal brake level: stop time unbounded")
                self._qi.append(1.0 / a if a > 0.0 and math.isfinite(a) else INF)
        if len(self._qi) < len(self._qv):
            return
        if self._qbad:
            self.T_brake = INF
            return
        t_fix = (float(getattr(lon, "brake_delay", 0.0) or 0.0) + float(getattr(lon, "brake_lag", 0.0) or 0.0)
                 + float(getattr(ctx.models[1], "delay", 0.0) or 0.0))
        lat = getattr(self, "t_cmd0", self.t_obs0) - self.t_obs0
        integral = float(np.trapezoid(self._qi, self._qv)) if len(self._qv) > 1 else 0.0
        self.T_brake = lat + t_fix + integral


# =====================================================================================================
# base class
# =====================================================================================================

HOLD_WALLS = ("goal", "light#")      # binding names of a wall hold: the stop_at_end / goal wall, a C6 line (search.py)
HOLD_VEHICLE = ("lead", "follow")    # binding names of a C2 occupancy / following requirement (search._REASON)


def hold_in_force(info) -> str | None:
    """§2.7 "Held time" (rd57): the rule hold the executor tick `info` (executor.TickInfo) is held by, or None
    (unheld). P6's fields of the executed plan (the one whose step was sent at the tick): `eff_binding`,
    `eff_walls` ((s, t_from, t_to, name), P4's names: "light#i" a C6 line, an observed light or rd34's closed
    unobserved one; "goal" the leg's stop_at_end wall) and `lead_observed`. Held when the binding names
      * a wall whose closed interval [t_from, t_to] covers the tick (info.t), or
      * a C2 occupancy or following requirement ("lead", "follow") of a vehicle observed at the tick.
    Unheld: every other binding (limit, curve, actuator, ...), no binding, no executed plan, a fallback tick
    (the no-plan stop), and a named hold that is not in force at the tick."""
    if info is None or bool(getattr(info, "fallback", False)):
        return None
    b = str(getattr(info, "eff_binding", "") or "")
    t = getattr(info, "t", None)
    if not b or t is None or not math.isfinite(float(t)):
        return None
    t = float(t)
    if b == HOLD_WALLS[0] or b.startswith(HOLD_WALLS[1]):
        for w in getattr(info, "eff_walls", None) or ():
            if len(w) >= 4 and str(w[3]) == b and float(w[1]) <= t <= float(w[2]):
                return b
        return None
    if b in HOLD_VEHICLE:
        return b if getattr(info, "lead_observed", None) is True else None
    return None


# rd63 (§2.7 "An expiry is a check, not a verdict"): P6's rd40 test with a given reference,
# executor.Drive.plant_follows(t_ref) -> (bool | None, dict): True the plant follows the inputs sent since the
# measured state at t_ref, False it does not, None not testable (evidence["why"]). The first call for a t_ref
# replays the interval; after it the drive advances that reference every tick, so the skill calls it once at
# the timer's start (arming, h = 0) and again at the expiry with the same t_ref (O(1)). A Drive without it
# (fakes): the plant class is not evidenced.
PLANT_TEST = "plant_follows"
EXPIRY_FAULTS = ("no_plan", "unbound_slow", "hold_not_in_force", "plant")     # rd63's four classes (rd57's list)


def release_drive(d) -> None:
    """Free Drive d's large buffers where its caller stops ticking it (P6 executor.Drive.release: the area and
    paved rasters, the plans, the forecast, its own searcher). Idempotent. None, or an injected drive without
    the method (a test fake), has nothing to free."""
    fn = getattr(d, "release", None)
    if callable(fn):
        fn()


def _plant_call(fn, t_ref: float) -> tuple[bool | None, dict]:
    """P6's plant test result as (verdict, evidence): a bare verdict gets an empty evidence dict."""
    r = fn(float(t_ref))
    return (r[0], dict(r[1] or {})) if isinstance(r, tuple) else (r, {})


def claims_hold(binding: str, mode: str) -> bool:
    """rd63 "hold not in force": the binding names a rule hold (rd57): a C6 line ("light", "light#i"), an
    observed vehicle's occupancy or following requirement ("lead", "follow"), or in road mode the stop_at_end
    / goal wall ("goal"). An area plan's "goal" is no hold: an area problem has no walls (rd47, executor
    stop_walls = []) and P4 labels every area plan "goal", the goal set of the model it plans to."""
    b = str(binding or "")
    if b in HOLD_VEHICLE or b == "light" or b.startswith(HOLD_WALLS[1]):
        return True
    return b == HOLD_WALLS[0] and mode == "road"


def e4_q975(longi, h: float) -> float:
    """q975 of the E4 open-loop speed error (ident speed_error_band, signed predicted - measured: a true speed
    below the plan is the upper tail, A-LIM's e_lo) at horizon h: 0 at h = 0 (the root is measured), linear to
    the shortest identified horizon, interpolated between them, held above the longest (the executor's _q975
    and ametrics.e4_tails convention). NaN without E4."""
    fn = getattr(longi, "speed_error_band", None)
    eh = getattr(longi, "error_horizons", None)
    hs = np.asarray(eh("speed") if callable(eh) else getattr(longi, "_se_h", ()), float)
    if not callable(fn) or not len(hs) or not math.isfinite(h):
        return math.nan
    h0, h1 = float(np.min(hs)), float(np.max(hs))
    if h <= 0.0:
        return 0.0
    if h < h0:
        return max(float(fn(h0)[1]), 0.0) * h / h0
    return float(fn(min(h, h1))[1])


def alim_threshold(longi, v: float, v_limit: float | None, mode: str, dt_r: float | None, mass_kg, grade) \
        -> tuple[float, dict]:
    """rd63 "unbound slow" (§1.2 A-LIM): v_allow - m_v(dt_r) - e_lo(dt_r) - dv_res, with
      * v_allow = min(nav_speed_limit, v_truck_max) (A-LIM; Dir. 92/6/EEC); area mode's constant v_allow
        (rd47 "C4 with no route", executor._area_v_allow: v_truck_max where no limit is posted);
      * m_v(dt_r) the C4 margin (rules.speed_margin over rules.e4_margin_table, P5);
      * e_lo(dt_r) = q975 of E4's open-loop speed error (e4_q975);
      * dv_res = (a_FULL - a_COAST)(v, m, grade) dt_r (§2.3.3 longitudinal resolution per decision step).
    NaN (the class not evidenced) without E4, without dt_r, or on a road tick with no posted limit (A-LIM is
    defined on road ticks with one); the record says why."""
    from ...contracts import LegalLimits
    from ... import rules as RU
    v_top = float(LegalLimits().v_truck_max)
    posted = v_limit is not None and math.isfinite(float(v_limit)) and float(v_limit) > 0.0
    if not posted and mode == "road":
        return math.nan, {"alim": "no posted limit at the tick (A-LIM is defined on road ticks with one)"}
    if longi is None or dt_r is None or not (math.isfinite(float(dt_r)) and float(dt_r) > 0.0):
        return math.nan, {"alim": "no longitudinal model or no dt_r"}
    dt_r = float(dt_r)
    v_allow = min(float(v_limit), v_top) if posted else v_top
    m_v = float(RU.speed_margin(dt_r, dt_r, RU.e4_margin_table(longi)))
    e_lo = e4_q975(longi, dt_r)
    a_full = float(longi.accel(abs(v), 1.0, 0.0, mass_kg, grade))
    a_coast = float(longi.accel(abs(v), 0.0, 0.0, mass_kg, grade))
    dv_res = max((a_full - a_coast) * dt_r, 0.0)
    thr = v_allow - m_v - e_lo - dv_res
    rec = {"v_allow": v_allow, "m_v": m_v, "e_lo": e_lo, "dv_res": dv_res, "dt_r": dt_r, "v_alim": thr}
    if not math.isfinite(thr):
        rec["alim"] = "no E4 open-loop speed band (m_v, e_lo)"
        return math.nan, rec
    return thr, rec


def _progress_key(p):
    """A progress value as the machine keys it (a value counts once per visit; mission.machine)."""
    try:
        hash(p)
        return p
    except TypeError:
        return repr(p)


class DriveSkill:
    """`contracts.Skill` base: per-visit state reset in start(); tick() wraps _tick(); statuses carry
    `progress` (the watchdog mark) and the table's keys."""

    name = "drive_skill"
    sends_inputs = True             # ticks the executor / sends axes or toggles (needs the runner's input path)
    reports_footprint = False       # failures carry data["footprint"] (machine same-place test)
    mode = "road"                   # the executor mode of its Drive (rd63's area / road A-LIM v_allow, holds)

    def __init__(self, ledger: Ledger, name: str | None = None, arg: str | None = None) -> None:
        self.L = ledger
        if name is not None:
            self.name = name
        self.arg = arg
        self._reset()

    def _reset(self) -> None:
        self.goal: Goal | None = None
        self.t0: float | None = None
        release_drive(getattr(self, "drive", None))     # a restart replaces the earlier visit's Drive
        self.drive = None
        self.progress = None
        self._bound = INF
        self._err: str | None = None
        self.live_t = 0.0               # LIVE (unpaused) time since start (E8 samples exclude paused time)
        self._t_prev: float | None = None
        # rd57 (§2.7 "Held time"): unheld and held LIVE time since the machine's last progress mark, the last
        # tick's (t, held), this tick's hold (hold_in_force of the executor tick), the progress keys seen this
        # visit (the machine's marks). Whether _bound is an E8 bound: the _bound setter clears it.
        self.unheld_s = 0.0
        self.held_s = 0.0
        self._hold_prev: tuple | None = None
        self._held_now: str | None = None
        self._hold_seen: set = set()
        # rd63: the executor tick of this skill tick (TickInfo), the E8 timer's predicted duration T and start
        # (the machine's last progress mark), the re-arms on this interval
        self._info_now = None
        self._e8_T: float | None = None
        self._t_mark: float | None = None
        self._plant_armed = None            # (drive, mark) the plant test is armed for (P6: armed at the start)
        self._plant_t_ref: float | None = None   # its reference: the latest measured state at or before the mark
        self.records = 0
        self._inputs_logged = False

    # ---- Skill protocol
    def start(self, ctx, obs: Observation, goal: Goal) -> None:
        self._reset()
        self.goal = goal
        self.t0 = float(obs.t)
        self._t_prev = float(obs.t)
        self._on_start(ctx, obs, goal)

    def tick(self, ctx, obs: Observation) -> SkillStatus:
        t = float(obs.t)
        if self._t_prev is not None and obs.sim == "LIVE":
            self.live_t += max(0.0, t - self._t_prev)     # paused ticks do not count (§2.7, as Body's rule)
        self._t_prev = t
        if self._hold_prev is not None and obs.sim == "LIVE" and t > self._hold_prev[0]:
            # rd57: the interval since the last tick is held when that tick was; LIVE time only (E8's samples
            # are LIVE time, so unheld time never exceeds what they measure)
            if self._hold_prev[1]:
                self.held_s += t - self._hold_prev[0]
            else:
                self.unheld_s += t - self._hold_prev[0]
        self._held_now = None
        self._info_now = None
        if self._err is not None:
            st = self.failed(self._err[1], self._err[0])
        elif self.sends_inputs and live(obs) and not inputs_enabled(ctx):
            st = self._inputs_off(ctx, "")
        else:
            from ...executor import InputsDisabled, SignalUnobserved
            try:
                st = self._tick(ctx, obs)
            except InputsDisabled as e:
                st = self._inputs_off(ctx, str(e))
            except SignalUnobserved as e:
                st = self._signal_unobserved(ctx, obs, e)
        if st.state == "failed" and self.reports_footprint and "footprint" not in st.data:
            fp = self._footprint(ctx)
            if fp is not None:
                st.data["footprint"] = fp
        p = (st.data or {}).get("progress")
        if p is not None and _progress_key(p) not in self._hold_seen:
            self._hold_seen.add(_progress_key(p))           # the machine's progress mark: a new interval
            self.unheld_s = self.held_s = 0.0
            self._t_mark, self.records = t, 0
        self._hold_prev = (t, self._held_now is not None)
        if self._bound_e8 and math.isfinite(self._bound):
            self._arm_plant(ctx)
            if st.state == "running" and self.unheld_s > self._bound:
                self._expiry(ctx, obs, st)                  # rd63: re-armed (a record) or left to fire (a fault)
            # table status key `unheld` (s, LIVE): every status while an E8 bound is the state's bound (rd57)
            st.data["unheld"] = float(self.unheld_s)
        if st.state in ("verified", "failed"):
            # the machine leaves the state: nothing ticks this Drive again. Freed after _tick, whose verify has
            # read it (gate_aligned: drive.area); drive_leg's leg once the hold at s_h ends it (P6 Drive.release)
            release_drive(self.drive)
        return st

    def _expiry(self, ctx, obs: Observation, st: SkillStatus) -> list[str]:
        """rd63 (§2.7 "An expiry is a check, not a verdict"): at an E8 expiry (unheld time > the bound) the
        rig's progress is tested at this tick; only evidence of a fault class (rd57's list) takes the failure
        exit, which the machine then takes on its own comparison (data["unheld"] > timeout(ctx): the bound is
        left as it is; data["expiry_fault"] names the first class found, table EXPIRY_FAULTS; the evidence, every
        class found included, is the e8 event "expiry: fault evidenced").
        The classes, from this tick's executor TickInfo:
          * no_plan: the executed plan is the fallback (info.fallback), or there is no plan;
          * unbound_slow: no binding and v below A-LIM's threshold (alim_threshold; area mode's v_allow);
          * hold_not_in_force: the binding names a rule hold (claims_hold) that is not in force (hold_in_force);
          * plant: the plant does not follow its inputs: P6's rd40 test (PLANT_TEST) with the reference at the
            timer's start (the machine's last progress mark).
        None of them: the expiry is a record on a correct drive: event `eta.record` (n windows, the ratio so
        far, the confidence 1 - 0.95^n), re-armed for another T x (1 + the current E8 bound) of unheld time
        (the bound grows by _e8(T) now; the unheld count runs on from the mark), and the drive continues. A
        class that cannot be tested at the tick (no executor tick, no E4, no posted limit, no plant test) is
        not evidence; its reason is in the record. Returns the fault classes found."""
        info = self._info_now
        v = _speed(obs)
        v = abs(float(v)) if v is not None else math.nan
        T = self._e8_T
        ev = {"t": float(obs.t), "progress": self.progress, "unheld": float(self.unheld_s),
              "live": float(self.unheld_s + self.held_s), "bound": float(self._bound), "T_pred": T,
              "t_mark": self._t_mark, "v": v, "mode": self.mode, "records": self.records}
        faults: list[str] = []
        if info is None:
            ev["info"] = "no executor tick at the expiry"
        else:
            b = str(getattr(info, "eff_binding", "") or "")
            ev.update(binding=b, fallback=bool(getattr(info, "fallback", False)))
            if ev["fallback"] or getattr(info, "plan", None) is None:
                faults.append("no_plan")
            elif claims_hold(b, self.mode):
                if hold_in_force(info) is None:
                    faults.append("hold_not_in_force")
            elif not b:
                ego = self.L.ego(ctx)
                models = getattr(ctx, "models", None) or (None,)
                dt_r = getattr(info, "dt_r", None) or getattr(self.drive, "dt", None)
                thr, rec = alim_threshold(models[0], v, getattr(ego, "v_limit_now", None), self.mode, dt_r,
                                          getattr(ego, "mass_kg", None), getattr(ego, "grade", 0.0))
                ev.update(rec)
                if math.isfinite(thr) and v < thr:
                    faults.append("unbound_slow")
        ok, pev = self._plant_test(ctx)
        ev["plant"] = pev
        if ok is False:
            faults.append("plant")
        if faults:
            ev["fault"] = faults
            self.log(ctx, "e8", what="expiry: fault evidenced (rd63): the failure exit", **ev)
            # table status key `expiry_fault` (P8, rd63): the one key the timeout row reads, one class of
            # EXPIRY_FAULTS (the first found, in the order tested); the full evidence is the e8 event above
            st.data["expiry_fault"] = faults[0]
            return faults
        src = self.L.e8(ctx)
        rec = src.record(float(T)) if src is not None and callable(getattr(src, "record", None)) else {}
        self.records += 1
        self.log(ctx, "eta.record", n=rec.get("n_windows"), confidence=rec.get("confidence"),
                 rho_up=rec.get("rho_up"), ratio=ev["live"] / T if T else None,
                 ratio_unheld=ev["unheld"] / T if T else None, **ev)
        self._set_e8_bound(self._bound + self._e8(ctx, float(T)))
        return faults

    def _arm_plant(self, ctx) -> None:
        """Arm P6's plant test at the timer's start (the machine's last progress mark): one call (h = 0) while
        the drive is cheap to ask, so the call at an expiry advances a tracked reference instead of replaying
        the interval on the control path. Again for a new mark or a new Drive.
        The reference is rd63's "measured state when the interval began": the latest measured state at or
        before the mark, the one the mark's tick was computed from. The mark is the observation time obs.t,
        and the executor's last measured state (EgoState.t) can be older than it (S11 RED: mark 10.168, state
        10.167), which P6's test refuses as a t_ref later than its last state; its evidence names that state's
        time ("t"), so the reference is taken there."""
        fn = getattr(self.drive, PLANT_TEST, None) if self.drive is not None else None
        if not callable(fn) or self._t_mark is None or self._plant_armed == (id(self.drive), self._t_mark):
            return
        self._plant_armed = (id(self.drive), self._t_mark)
        t_ref = float(self._t_mark)
        ok, data = _plant_call(fn, t_ref)
        t_last = num(data.get("t"))
        if ok is None and t_last is not None and t_last < t_ref:
            t_ref = t_last
            ok, data = _plant_call(fn, t_ref)
        self._plant_t_ref = t_ref
        if ok is None:
            self.log(ctx, "e8", what="plant test not testable at the timer's start (rd63)", t_mark=self._t_mark,
                     t_ref=t_ref, progress=self.progress, why=data.get("why"))

    def _plant_test(self, ctx) -> tuple[bool | None, dict]:
        """rd63 "plant": P6's rd40 inequality with the reference at the timer's start (PLANT_TEST on the
        Drive). (None, why) when it cannot be run: no Drive, no timer start, or the executor has no such test
        yet (an open fact). An exception is a software fault (§2.6.3)."""
        fn = getattr(self.drive, PLANT_TEST, None) if self.drive is not None else None
        if not callable(fn):
            self.open_fact(ctx, "rd63.plant_test", f"executor Drive has no {PLANT_TEST}(t_ref) (P6, rd63): the "
                           "plant class is not evidenced at an E8 expiry")
            return None, {"why": f"no Drive.{PLANT_TEST}"}
        if self._t_mark is None:
            return None, {"why": "no timer start"}
        armed = self._plant_armed == (id(self.drive), self._t_mark) and self._plant_t_ref is not None
        ok, data = _plant_call(fn, self._plant_t_ref if armed else float(self._t_mark))
        return (None if ok is None else bool(ok)), {"follows": ok, "t_mark": self._t_mark, **data}

    def _drive_ticked(self) -> None:
        """After this tick's Drive.tick: the hold it is held by (rd57; executor TickInfo `info`)."""
        self._info_now = getattr(self.drive, "info", None)
        self._held_now = hold_in_force(self._info_now)

    @property
    def _bound(self) -> float:
        """The state's bound (timeout(ctx)). Any assignment is a bound that is not E8's (park hold, ident
        experiment, INF); _set_e8_bound marks an E8 one."""
        return getattr(self, "_bound_v", INF)

    @_bound.setter
    def _bound(self, b: float) -> None:
        self._bound_v = float(b)
        self._bound_e8 = False

    def _set_e8_bound(self, b: float) -> None:
        """An E8 timeout (the S_DRIVE watchdog, the area attempts): counted on unheld time (rd57)."""
        self._bound = b
        self._bound_e8 = True

    def _arm_e8(self, ctx, T: float | None) -> None:
        """Arm the E8 timeout of a predicted duration T: T x (1 + E8 bound) (_e8; inf before the first
        sample); T is kept for rd63's re-arm and record."""
        self._e8_T = None if T is None else float(T)
        self._set_e8_bound(self._e8(ctx, self._e8_T))

    def _inputs_off(self, ctx, why: str) -> SkillStatus:
        """§2.2: the runner owns bridge.enabled / axes_enabled; a skill never sets them. A LIVE tick without
        them sends nothing and fails (not a trial: the precondition "inputs reach the game" is false)."""
        if not self._inputs_logged:
            self._inputs_logged = True
            self.log(ctx, "error", why="inputs not enabled on a LIVE tick: the runner (P12) owns "
                     "bridge.enabled / axes_enabled (§2.2)" + (f"; {why}" if why else ""))
        return self.failed("bridge inputs not enabled by the runner (§2.2): nothing sent", "inputs_disabled")

    def _signal_unobserved(self, ctx, obs: Observation, e) -> SkillStatus:
        """§2.4.2 rd34: the executor holds the rig at a stop line closed only by a mapped signal the feed never
        reported (executor.SignalUnobserved). Waiting adds nothing (a gathered light appears on the first tick
        it is in range), so the skill fails with kind "signal_unobserved" -> S_SAFE_STOP(signal_unobserved),
        whose stop puts the hazard lights on by place (§3.7 "Hazard", rd14). OF36's evidence (prefab uid,
        semaphore id, the full list) is logged in full as event "signal_unobserved" and kept in
        data["signal"] (the machine's skill_failed record keeps scalars only); nothing goes to knowledge.
        Preconditions: LIVE and the rig at a standstill (held at the line). No timeout is involved."""
        ev = log_signal_unobserved(self, ctx, e, place=obs.place, v=_speed(obs))
        return self.failed(f"signal unobserved at the stop line: prefab {ev.get('prefab_uid')}, semaphore "
                           f"{ev.get('semaphore_id')} not in the feed's list ({len(ev.get('semaphores') or ())} "
                           "lights reported; §2.4.2 rd34, OF36)", "signal_unobserved",
                           live(obs) and self.standstill(obs), signal=ev)

    def _footprint(self, ctx) -> list | None:
        """World (x, z) rings per body of the rig at this tick (footprint_rings of the P5 ego state)."""
        ego = self.L.ego(ctx)                         # an exception is a software fault (§2.6.3)
        return footprint_rings(ego.X, ego.geom)

    def timeout(self, ctx) -> float:
        """The state's bound. Under an E8 bound (§2.7 "Held time", rd57) the status reports data["unheld"],
        the unheld LIVE time since the machine's last progress mark, and the machine compares that with it."""
        return float(self._bound)

    def abort(self, ctx) -> None:
        self._abort_drive(ctx)
        self._expect(ctx, ())

    # ---- legs (S_PLAN, and drive_leg acting on a stop TripPlanner.check replaced)
    def _no_route_why(self, obs, what: str, P: "Planning | None" = None) -> str:
        if P is not None and P.infeasible is not None:
            f = P.infeasible
            return (f"route infeasible to {what} (P3 {f.get('kind')}): {f.get('message')}; items "
                    f"{[(i.get('kind'), i.get('uid')) for i in f.get('items', []) or []]}")
        if G.place_kind(obs) == "IN_JUNCTION":
            return f"no route to {what}: the ego is in a junction prefab (executor.plan_route needs a road lane)"
        return f"no node route / lane DP from the ego lane to {what}"

    def _goal_leg(self, ctx, obs, stops, P: "Planning"):
        """The mission goal from `stops` and its leg (§3.4 rd10). A rest or fuel candidate whose leg is a
        P3 LanePlanFailure cannot be reached: it is dropped from the plan (removed from the planner's stops
        and kept in the drop set of this full plan, logged with P3's evidence; nothing is written to
        knowledge, the place is not bad) and the next goal is taken. A failed job leg is returned as is, and
        so is "no reachable candidate left": a dropped stop's kind (rest / fuel) has no other stop in the
        plan (P10 planned it because it is needed, and P9b cannot ask P10 for another, OPEN FACT P10.drop).
        P.infeasible is then set: the caller fails with route_infeasible. Returns (goal, leg, why)."""
        stops = [st for st in stops if G.stop_key(st) is None or G.stop_key(st) not in self.L.dropped]
        dropped: list = []
        while True:
            P.infeasible = None
            goal = G.mission_goal(obs, stops, P.dest, (), _is_bad(ctx))
            if goal.kind == "DELIVER" and P.job is None and P.dest is not None and P.dest.items:
                P.job_route()
            leg, why = self._leg(ctx, obs, goal, P)
            if leg is not None or P.infeasible is None or not isinstance(goal.target, StopPlan):
                break
            self._drop_stop(ctx, goal.target, P.infeasible)
            dropped.append((goal.target, P.infeasible))
            stops = [st for st in stops if st is not goal.target]
        if leg is not None:
            for st, ev in dropped:
                kinds = [k for k, ks in _SERVES.items() if st.kind in ks]
                left = [k for k in kinds if not any(o.kind in _SERVES[k] for o in stops)]
                if left:
                    P.infeasible = {**ev, "dropped": [G.stop_key(x) for x, _ in dropped],
                                    "no_candidate_left": left}
                    return goal, None, (f"no reachable {'/'.join(left)} candidate left in the plan: every planned "
                                        f"one has a LanePlanFailure leg ({ev.get('kind')}: {ev.get('message')})")
        return goal, leg, why

    def _drop_stop(self, ctx, stop: StopPlan, ev: dict) -> None:
        """§3.4: a stop candidate with a failed leg leaves the plan. TripPlanner has no call that excludes a
        candidate (OPEN FACT P10.drop): it is removed from `trip.stops` (what the machine's goal and
        TripPlanner.check's result are read from) and every later goal of this full plan skips its key."""
        key = G.stop_key(stop)
        if key is not None:
            self.L.dropped.add(key)
        trip = getattr(ctx, "trip", None)
        if trip is not None and isinstance(getattr(trip, "stops", None), list):
            trip.stops = [st for st in trip.stops if st is not stop and (key is None or G.stop_key(st) != key)]
        self.open_fact(ctx, "P10.drop", "TripPlanner has no call to exclude a stop candidate whose leg is a "
                       "LanePlanFailure (§3.4): P9b removes it from trip.stops and skips it for this full plan; "
                       "P10's own choice of the next candidate of that kind is not re-run until the next plan")
        self.log(ctx, "plan", what="stop candidate dropped", key=key, kind=stop.kind, infeasible=ev,
                 why="its leg is a P3 LanePlanFailure (§3.4): not reachable; not bad, nothing written to "
                     "knowledge")

    def _no_route(self, obs, what: str, P: "Planning", why: str | None = None,
                  other: str = "no_route") -> SkillStatus:
        """The failure of a leg without a route. A LanePlanFailure of P3 is a verified failure, kind
        "route_infeasible", with P3's evidence (the items and the terms e_q, e_drift, e_map against e_max,
        or the joins where no lane continues): a computed fact about the map and the identified model, not a
        software fault and not a missing route."""
        why = why or self._no_route_why(obs, what, P)
        if P.infeasible is not None:
            return self.failed(why, "route_infeasible", pre=True, infeasible=P.infeasible)
        return self.failed(why, other)

    def _leg(self, ctx, obs, goal: Goal, P: "Planning"):
        """The leg to `goal`. Every driving goal is an area (rest trigger, pump, mark), so the lane route ends
        at the handover point s_h with the executor's stop wall (§2.3.8, DriveTask.stop_at_end):
          * DELIVER: the job route, ending inside the destination prefab;
          * a prefab stop (rest area, fuel station): the route to its entry, ending inside the prefab;
          * a lay-by: the route along its associated road. s_h (the polygon edge at the near-side lane) is
            P2's (§7 P2 "the handover point s_h of an area leg"); P2 has no such function yet, so the route
            runs to the road item's end node (OPEN FACT, reported: the stop wall is then beyond the lay-by)."""
        md = ctx.md
        gid = _goal_id(goal)
        if goal.kind == "DELIVER":
            if P.job is None:
                return None, "DELIVER without a destination route (no job destination items on the map)"
            return Leg(gid, "deliver", P.job, GoalSpec("route_end"), True, P.job_nodes), ""
        if goal.kind not in ("SLEEP_AT", "REFUEL_AT") or not isinstance(goal.target, StopPlan):
            return None, f"goal {goal.kind} is not a driving goal"
        stop: StopPlan = goal.target
        spec = rest_goal(stop.target) if goal.kind == "SLEEP_AT" else pump_goal(stop.target)
        poi = stop.poi if isinstance(stop.poi, dict) else {}
        uid = G.ref_uid(poi.get("prefabUid")) if poi.get("prefabUid") else None
        if uid is not None:
            from ...tripplan import spot_index
            sp = next((s for s in spot_index(md) if s.uid == uid), None)
            if sp is None or not sp.entries:
                return None, f"stop prefab {uid:x} has no entry state"
            nodes = frozenset(n for n, _d in sp.entries)
            route = P.route_to(nodes, f"the stop prefab {uid:x}")
            if route is None:
                return None, self._no_route_why(obs, f"the stop prefab {uid:x}", P)
            return Leg(gid, "prefab", route, spec, True, nodes), ""
        node = _layby_node(md, poi)
        if node is None:
            return None, "lay-by without a road association (prefab-associated lay-bys are not routed)"
        route = P.route_to({node}, "the lay-by's road")
        if route is None:
            return None, self._no_route_why(obs, "the lay-by's road", P)
        self.open_fact(ctx, "P2.s_h", "P2 handover point s_h of a lay-by leg (§2.3.8: the polygon edge at the "
                       "near-side lane) is not implemented: the lane route runs to the road's end node, so the "
                       "stop wall and the entry signal lie beyond the lay-by")
        return Leg(gid, "layby", route, spec, True, frozenset({node})), ""

    # ---- hooks
    def _on_start(self, ctx, obs: Observation, goal: Goal) -> None:
        pass

    def _tick(self, ctx, obs: Observation) -> SkillStatus:
        raise NotImplementedError

    # ---- executor
    def _new_drive(self, ctx, mode: str, route, goal: GoalSpec, stop_at_end: bool = False):
        """§3.7 Drive(ctx, DriveTask). allow_reverse = actions.reverse_identified() (E5 file, OF18);
        stop_at_end for an area leg (§2.3.8 handover); sigma_T of the online E8 rule (§2.7)."""
        from ...contracts import DriveTask
        from ... import actions as ACT
        task = DriveTask(mode, route, goal, allow_reverse=ACT.reverse_identified(), stop_at_end=bool(stop_at_end))
        if self.L.stopping is not None:
            # an aborted Drive still stopping: the new Drive drives the rig from now on and nothing ticks the old
            # one again (Stopper and the exit's leg check tick only Ledger.stopping): replaced, freed
            release_drive(self.L.stopping)
            self.L.stopping = None
        if self.L.drive_factory is not None:
            return self.L.drive_factory(ctx, task)
        from ...executor import Drive
        kw = {}
        timing = getattr(ctx, "timing", None)    # the run's shared ReplanTiming (§2.3.6 rule (b)); else P6's
        if timing is not None:
            kw["timing"] = timing
        return Drive(ctx, task, sigma_T=self.L.sigma_drive(), **kw)

    def _abort_drive(self, ctx) -> None:
        d = self.drive
        self.drive = None
        if d is None:
            return
        try:
            d.abort()                               # normal stop then PARK_HOLD on its following ticks
        except Exception as e:
            self.log(ctx, "error", why=f"drive.abort raised {e!r}")
        self.L.stopping = d                         # safe_stop / recover tick it to the stop
        try:
            ctx.bridge.set_axes(throttle=0.0)       # no drive input while nobody ticks the executor
        except Exception as e:
            self.log(ctx, "error", why=f"set_axes on abort raised {e!r}")

    def est(self, ctx):
        return self.L.estimator if self.L.estimator is not None else getattr(ctx, "estimator", None)

    def idle_since(self, ctx, obs: Observation, t0: float | None) -> bool:
        """§2.6.3 "UI steps" (rd9) evidence after a cause at clock time t0 (an input release, the arrival):
        P7's Observation.screen_idle, with both reads of that evidence (StateEstimator.screen_evidence
        ["reads"]) started at least T_frame,max (E11) after t0, as P7 does after an input (a read that
        starts earlier may show a frame rendered before the cause). An estimator without the evidence
        leaves the facet alone to decide (as P9a's UiSkill.idle)."""
        if getattr(obs, "screen_idle", None) is not True:
            return False
        if t0 is None:
            return True
        e = self.est(ctx)
        ev = getattr(e, "screen_evidence", None) if e is not None else None
        if not isinstance(ev, dict):
            return True
        T = frame_max(self, ctx, "the idle-evidence read start (counted from the cause itself)")
        reads = ev.get("reads") or ()
        try:
            return bool(reads) and all(float(r) >= float(t0) + (T or 0.0) for r in reads)
        except (TypeError, ValueError):
            return False

    def _expect(self, ctx, kinds) -> None:
        e = self.est(ctx)
        if e is None or not hasattr(e, "expect_screen"):
            if kinds:
                self.open_fact(ctx, "no_estimator", "no StateEstimator reachable: the HUD prompt cannot be "
                               "requested while LIVE")
            return
        e.expect_screen(set(kinds))                   # an exception is a software fault (S_SAFE_STOP)

    def _plan_lanes(self, ctx, route) -> None:
        """§3.4: the planned route's lane refs to the estimator (observe.StateEstimator.plan_lanes), so the
        rig's ON_LANE ref keeps the planned branch where prefab branches coincide. Sent when the route
        object changes (a new leg, the executor's lane-DP re-run)."""
        if route is None or not getattr(route, "spans", None) or route is getattr(self, "_lanes_sent", None):
            return                                    # no spans (a LanePlanFailure): nothing to follow
        e = self.est(ctx)
        if e is None or not hasattr(e, "plan_lanes"):
            return
        e.plan_lanes([sp.ref for sp in route.spans])  # an exception is a software fault (S_SAFE_STOP)
        self._lanes_sent = route

    # ---- E8
    def _e8(self, ctx, T_pred: float) -> float:
        """T_pred x (1 + E8 bound) = T_pred rho_up(T_pred) (§2.6.3, §2.7; tripplan.area_timeout, the formula
        P10's T_enter / T_exit use, so both agree). inf before the first sample or without an estimator:
        the E8 timeouts are not applied then (§2.7 "Before the first sample")."""
        if not (T_pred is not None and math.isfinite(T_pred) and T_pred >= 0.0):
            return INF
        from ...tripplan import area_timeout
        src = self.L.ensure_e8(ctx)
        if src is None:
            self.open_fact(ctx, "E8", "no online E8 estimator (ident.OnlineE8) on the run: E8 timeouts not applied")
            return INF
        b = area_timeout(float(T_pred), src)
        if b is None:
            if "E8.no_sample" not in self.L.open_facts:
                self.L.open_facts.add("E8.no_sample")
                self.log(ctx, "e8", what="timeout not applied", why="no E8 sample yet (§2.7 before the first "
                         "sample)", T_pred=float(T_pred))
            return INF
        # §2.7: with n < 59 windows the same window maximum is the bound, "and its confidence 1 - 0.95^n is
        # logged with it" (ident.OnlineE8.record: rho_up, n windows, confidence)
        rec = src.record(float(T_pred)) if callable(getattr(src, "record", None)) else {}
        self.log(ctx, "e8", what="timeout", T_pred=float(T_pred), bound=float(b), progress=self.progress,
                 **{k: v for k, v in (rec or {}).items() if k != "T_s"})
        return float(b)

    # ---- statuses
    def _data(self, **data) -> dict:
        d = {} if self.progress is None else {"progress": self.progress}
        d.update(data)
        return d

    def running(self, why: str, **data) -> SkillStatus:
        return SkillStatus("running", why, self._data(**data))

    def verified(self, why: str, **data) -> SkillStatus:
        return SkillStatus("verified", why, self._data(**data))

    def failed(self, why: str, kind: str, pre: bool = False, **data) -> SkillStatus:
        return SkillStatus("failed", why, self._data(kind=kind, preconditions_verified=bool(pre), **data))

    # ---- log
    def log(self, ctx, kind: str, /, **data) -> None:
        lg = getattr(ctx, "log", None)
        if lg is None:
            return
        try:
            lg.emit(kind, None, skill=self.name, **data)
        except Exception:
            pass

    def open_fact(self, ctx, key: str, why: str) -> None:
        if key in self.L.open_facts:
            return
        self.L.open_facts.add(key)
        self.log(ctx, "open_fact", quantity=key, why=why)

    # ---- shared observation checks
    def standstill(self, obs: Observation) -> bool:
        """|speed| <= E5 v_max (the estimator's facet when it reports one)."""
        st = G.standstill(obs)
        if st is not None:
            return bool(st)
        m = self.L.standstill()
        v = _speed(obs)
        return m is not None and v is not None and bool(m.is_standstill(v))

    def no_plan_proof(self, st, obs: Observation) -> bool:
        """A no-plan result counts as a trial (preconditions_verified) only when the search ran to
        completion on a LIVE game with the rig at a standstill (§2.6.3 "a trial counts only when all its
        preconditions are observed true")."""
        plan = getattr(st, "plan", None)
        return plan is not None and bool(getattr(plan, "complete", False)) and live(obs) and self.standstill(obs)

    def aligned(self, ctx, obs: Observation) -> tuple[bool, str]:
        """ON_LANE with |theta| and |heading error| inside the §2.3.4 lane-fit bound 2 e_max / l_rig. Only a
        computed negative is "not aligned"; an exception (geometry, lane book) propagates: a software fault,
        not an observation about the world (§2.6.3)."""
        if G.place_kind(obs) != "ON_LANE":
            return False, f"place {obs.place}"
        geom = self.L.ego(ctx).geom
        _, th_max = self.L.rig(ctx, geom)
        th = _theta(obs)
        if th is not None and abs(th) > th_max:
            return False, f"|theta| {abs(th):.3f} > {th_max:.3f} rad"
        he = self._heading_err(ctx, obs)
        if he is None:
            return False, "heading error to the lane unknown"
        if abs(he) > th_max:
            return False, f"|heading error| {abs(he):.3f} > {th_max:.3f} rad"
        return True, f"ON_LANE, |theta| <= {th_max:.3f}, |heading error| {abs(he):.3f}"

    def gate_aligned(self, ctx, obs: Observation, route) -> tuple[bool, str]:
        """rd64 verify of a gate goal with the next leg's route: ON_LANE, and the heading and articulation
        within the lane frame's bound (lane_frame_heading, the gate goal test's own comparison: the goal
        implies the verify). An exception is a software fault (§2.6.3)."""
        if G.place_kind(obs) != "ON_LANE":
            return False, f"place {obs.place}"
        ego = self.L.ego(ctx)
        l_rig, _ = self.L.rig(ctx, ego.geom)
        ok, rec = lane_frame_heading(route, ego.X, ego.geom, l_rig, getattr(self.drive, "area", None))
        th = f", |theta - (psi_L(s_1) - psi_L(s_2))| {abs(rec['e_theta']):.3f}" if "e_theta" in rec else ""
        return ok, (f"ON_LANE, in the next leg's lane frame: |psi1 - psi_L(s_1)| {abs(rec['e_psi']):.3f}{th} "
                    f"{'<=' if ok else 'not all <='} {rec['tol']:.3f} rad (rd64)")

    def _heading_err(self, ctx, obs: Observation) -> float | None:
        e = self.est(ctx)
        pi = getattr(e, "place_info", None) if e is not None else None
        lane = getattr(pi, "lane", None) if pi is not None else None
        if isinstance(lane, dict) and num(lane.get("heading_err")) is not None:
            return float(lane["heading_err"])
        # no estimator detail: the lane under the rig from the P5 lane book
        p = _pose(obs)
        if p is None:
            return None
        g = _lane_under(self.L.world(ctx).book, p)
        return None if g is None else g[2]


def _lane_cands(book, pose) -> list[tuple]:
    """(LaneGeom, s, |lateral|, heading error, foot point, lane heading) for each lane of the P5 lane book
    near the pose."""
    if book is None:
        return []
    x, z, yaw = pose
    out = []
    for g in book.near(x, z):
        s, lat, _, _ = g.line.project(np.array([[x, z]]), extend=False)
        s0 = float(np.asarray(s).reshape(-1)[0])
        pt, _t = g.line.at(s0)
        h = float(g.line.heading_at(s0))
        out.append((g, s0, abs(float(np.asarray(lat).reshape(-1)[0])), _wrap(yaw - h),
                    np.asarray(pt, float).reshape(2), h))
    return out


def rig_extent(geom) -> float:
    """The rig's along-lane extent (m): tractor front + rear + trailer front + rear (RigGeometry, E7 boxes), the
    length a gate goal's lane frame runs past the gate (P2 lane_route_from's `need`, rd83: every corner of both
    bodies within [s_gate, s_end])."""
    return float(geom.tractor_front) + float(geom.tractor_rear) + float(geom.trailer_front) + float(geom.trailer_rear)


def gate_frame_route(sk, ctx, lane, *, s: float | None = None, node: int | None = None, route=None):
    """rd83 (§3.6 gate goal): the lane frame of a gate goal that has no LaneRoute (an EmptyLeg start, exit_area
    without goal nodes, the turn-around's opposite lane, recover's lane): P2's lanegraph.lane_route_from over
    the target lane from s (or the node's foot) on, `need` = rig_extent past it, the rig width w for a stepped
    lane. `route`: the known route the frame's successors follow (P2's optional argument: its span lanes, then
    its next item; least turning only where it gives neither, or without it, each such choice logged). Returns (LaneRoute, None), or (None, why) when P2 cannot build it: the lane network ends first
    (LaneRunShort), or a stepped lane needs e_q + e_drift, which this call does not pass (ValueError)."""
    from ... import lanegraph as LG
    fn = getattr(LG, "lane_route_from", None)
    if not callable(fn) or ctx.md is None:
        return None, "no P2 lanegraph.lane_route_from (or no map)"
    geom = sk.L.ego(ctx).geom
    kw = {"need": rig_extent(geom), "w": float(geom.w)}
    if route is not None and _takes(fn, "route"):
        kw["route"] = route
    if _takes(fn, "log"):                            # P2: every least-turning (fallback) choice at a fork
        kw["log"] = lambda d: sk.log(ctx, "plan", what="gate_frame.choice", **dict(d))
    try:
        return fn(ctx.md, lane, s, node=node, **kw), None
    except ValueError as e:                          # LaneRunShort is a ValueError
        return None, f"lane_route_from: {e!r}"


def _trip_route(L):
    """The current trip plan's route (the job route it was made on), else the current leg's: the route a lane
    frame's successors follow (rd83, P2's `route`); None without one."""
    for r in (L.plan_job, getattr(L.leg, "route", None) if L.leg is not None else None):
        if isinstance(r, LaneRoute) and r.spans:
            return r
    return None


def _lane_under(book, pose) -> tuple | None:
    """(LaneGeom, s, heading error, foot point, lane heading) of the nearest lane whose direction lies in the
    rig's forward half-plane (cos > 0: a geometric test, no angle threshold), else of the nearest lane."""
    c = _lane_cands(book, pose)
    if not c:
        return None
    g, s0, d, he, q, h = min(c, key=lambda e: (math.cos(e[3]) <= 0.0, e[2]))
    return g, s0, he, q, h


# =====================================================================================================
# plan_trip (S_PLAN)
# =====================================================================================================

_PARK = object()                  # PlanTrip._trip_plan: the full plan is due and needs PARK_HOLD first
_SERVES = {"rest": ("rest", "fuel+rest"), "fuel": ("fuel", "fuel+rest")}   # StopPlan.kind per need (§3.8)


class PlanTrip(DriveSkill):
    """S_PLAN: the job route, the full trip plan (P10) and the leg to the next goal. The full plan runs only
    on PARK_HOLD (§2.2 "Trip re-evaluation while moving"; it blocks for seconds, and long ticks are allowed
    only while nothing is held): at a standstill without the parking brake it commands PARK_HOLD (Body)
    first; while moving it keeps the current stops (TripPlanner.check keeps them feasible in S_DRIVE).
    rd44 (§2.2 "Long computation and the heartbeat"): the whole planning tick (job route, trip plan, legs) is
    one blocking call through the runner's gate `ctx.run_blocking` (P12), so at a standstill PARK_HOLD comes
    before any of it; the gate refuses (InputsHeld, a software fault) a planning tick not on PARK_HOLD. A
    context without the gate (package tests without the runner) plans directly."""

    name = "plan_trip"
    sends_inputs = True               # PARK_HOLD (Body toggle) before the full plan

    def _on_start(self, ctx, obs, goal) -> None:
        self.P: "Planning | None" = None

    def _tick(self, ctx, obs: Observation) -> SkillStatus:
        if not live(obs):
            return self.running(f"game not LIVE ({obs.process}/{obs.sim}): waiting")
        if self.standstill(obs) and not G.parking_brake(obs):
            return self._park(ctx, obs)               # rd44: every planning call below blocks: PARK_HOLD first
        gate = getattr(ctx, "run_blocking", None)
        return gate(self._plan, ctx, obs) if callable(gate) else self._plan(ctx, obs)

    def _plan(self, ctx, obs: Observation) -> SkillStatus:
        """The planning tick (seconds: P6 plan_route, P10's full plan, the legs), a blocking call (rd44)."""
        t_c0 = float(ctx.clock.now())
        md = ctx.md
        if self.P is None:
            P = Planning(self, ctx, obs)
            # 1. the job route (DELIVER): node route + lane DP from the ego lane (P6 plan_route = P2 + P3)
            if not P.job_route():
                return self._no_route(obs, "the destination", P)
            self.P = P
            self.L.job_route = P.job
        P = self.P
        # 2. the full trip plan (P10) on the job route, on PARK_HOLD only, and not again while the rig has
        #    not moved on the same route unless the planner is stale (a new E8 sample)
        stops = self._trip_plan(ctx, obs, md, P.job)  # a P10 exception is a software fault (S_SAFE_STOP)
        if stops is _PARK:
            return self._park(ctx, obs)
        # 3. the leg to the goal the machine will select next (same function, fresh stops); a stop candidate
        #    with a failed leg is dropped (§3.4)
        goal, leg, why = self._goal_leg(ctx, obs, stops, P)
        t_c = float(ctx.clock.now()) - t_c0
        self.log(ctx, "timing", what="plan_trip.compute", seconds=t_c, stops=len(stops), goal=goal.kind)
        if leg is None:
            return self._no_route(obs, goal.kind, P, why)
        if P.job is not None:
            self.L.job_route = P.job
        self.L.leg = leg
        self._plan_lanes(ctx, leg.route)
        # the trip plan of this tick may have changed the goal (P10 added a stop): the leg's goal_ident as the
        # skill's re-target (table status key "retarget"), so the machine recomputes the goal after this tick
        # and S_DRIVE starts with the goal the leg was planned to, not the one held at S_PLAN's entry
        return self.verified(f"leg {leg.kind} to {goal.kind}: {leg.route.length:.0f} m", route=leg.route,
                             goal=goal.kind, stops=len(G.trip_stops(getattr(ctx, "trip", None)) or stops),
                             retarget=list(leg.goal_id))

    def _trip_plan(self, ctx, obs, md, job) -> list:
        trip = getattr(ctx, "trip", None)
        if trip is None or not callable(getattr(trip, "plan", None)):
            return G.trip_stops(trip)
        attach_trip(self, ctx, trip)
        if job is None:
            return G.trip_stops(trip)
        key = tuple((int(a), int(b), int(c)) for a, b, c in job.steps)
        why = "E8 changed (trip.stale)" if _stale(trip) else None
        ps, xs = getattr(trip, "planned_start", None), self.L.exit_start
        self.L.exit_start = None                       # one S_PLAN after the exit
        if why is None and ps is not None and ps == xs:
            self.L.trip_key, self.L.moved = key, False
            self.log(ctx, "plan", what="trip kept", start=ps, why="rd85: P10 planned this trip at the start the "
                     "exit ended at (TripPlanner.plan_start, before the area search); S_PLAN reuses it")
            return G.trip_stops(trip)
        if key == self.L.trip_key and not self.L.moved and why is None:
            return G.trip_stops(trip)
        if not self.standstill(obs):
            self.log(ctx, "plan", what="trip kept", why="moving: the full trip plan runs only on PARK_HOLD "
                     "(§2.2); the leg is planned with the current stops, TripPlanner.check keeps them feasible")
            if self.L.trip_key is None:
                self.open_fact(ctx, "P10.first_plan_moving", "S_PLAN while moving before any full trip plan "
                               "(a run started on the move): no stops until the first PARK_HOLD (§2.2)")
            return G.trip_stops(trip)
        if not G.parking_brake(obs):
            return _PARK
        return trip_replan(self, ctx, obs, md, job, key, why or "job route or pose changed")

    def _park(self, ctx, obs: Observation) -> SkillStatus:
        """Standstill without the parking brake, before any planning (rd44): PARK_HOLD through Body (the only
        toggle writer), bounded by the E10 parking brake latency."""
        body = getattr(ctx, "body", None)
        cmd = observed_cmd(obs, parking_brake=True)
        if body is None:
            self.open_fact(ctx, "no_body", "ctx.body is missing: PARK_HOLD cannot be commanded")
        elif cmd is not None:
            body.update(float(obs.t), cmd)
        if self.progress != "park_hold":
            self.progress = "park_hold"
            self._bound = DriveLeg._park_bound(self, ctx)
        return self.running("standstill: PARK_HOLD before the full trip plan (§2.2 long ticks only on PARK_HOLD)")


class Planning:
    """One planning pass from the measured state (S_PLAN, or drive_leg's re-target to a stop that
    TripPlanner.check replaced): the P5 ego
    state, the lane book, the job destination and the routes (P6 executor.plan_route = P2 + P3), with the
    online E8 rule as sigma_T (§2.7)."""

    def __init__(self, sk: DriveSkill, ctx, obs: Observation) -> None:
        self.sk, self.ctx, self.obs = sk, ctx, obs
        self.dest = G.job_destination(obs, ctx)
        ego = sk.L.ego(ctx, ctx.bridge.read())
        self.X, self.geom = np.asarray(ego.X, float), ego.geom
        self.book = sk.L.world(ctx).book
        self.steer = ctx.models[1]
        sk.L.ensure_e8(ctx)
        self.sigma = sk.L.sigma_rule(ctx)
        self.job = None
        self.job_nodes: frozenset = frozenset()
        self.infeasible: dict | None = None     # P3's evidence of the last LanePlanFailure (route_to)

    def route_to(self, nodes, what: str = ""):
        """The lane route (P6 plan_route) to `nodes`, or None: no node route, or P3's LanePlanFailure (a
        statement about the map and the model: its evidence is kept in `infeasible`, never used as a route)."""
        from ... import executor as EX
        got = EX.plan_route(self.ctx.md, self.X, self.geom, self.book, set(nodes), GoalSpec("route_end"),
                            self.ctx.limits, self.steer, sigma_T=self.sigma)
        if got is None:
            return None
        route = got[0]
        if isinstance(route, LanePlanFailure):
            self.infeasible = {"to": what, "steps": [list(map(int, st)) for st in (route.steps or [])],
                               **dict(route.failure or {})}
            return None
        return route

    def job_route(self) -> bool:
        """The route to the job destination's company nodes; True also without a destination (no job route)."""
        from ... import navigate as nv
        if self.dest is None or not self.dest.items:
            return True
        self.job_nodes = frozenset(nv.company_goal_nodes(self.ctx.md, self.dest.items))
        self.job = self.route_to(self.job_nodes, "the destination")
        return self.job is not None


def _stale(trip) -> bool:
    f = getattr(trip, "stale", None)
    return bool(f()) if callable(f) else False


def attach_trip(sk: DriveSkill, ctx, trip) -> None:
    """Once per planner (P10): the run's online E8 (created on ctx.e8 when the run has none) before
    TripPlanner.attach(ctx), which takes the knowledge store, event log, speed limits and ctx.e8; the
    area-mode times of this run as its AreaTimer when none was given (§2.7 T_enter / T_exit)."""
    L = sk.L
    if id(trip) in L.attached:
        return
    L.attached.add(id(trip))
    L.ensure_e8(ctx)
    if callable(getattr(trip, "attach", None)):
        trip.attach(ctx)
    if hasattr(trip, "area_timer") and getattr(trip, "area_timer", None) is None:
        trip.area_timer = L.area_times
    if getattr(trip, "ready", True) is False:
        sk.open_fact(ctx, "E9", "TripPlanner.ready is False (E9 fuel model missing): the never-dry guarantee "
                     "does not hold; the runner must refuse to drive")


def trip_replan(sk: DriveSkill, ctx, obs, md, job, key, why: str) -> list:
    """One full P10 plan (seconds: only on PARK_HOLD, §2.2 long ticks). Records the plan pose and the job
    route it was made on (the frame of StopPlan.s, which TripPlanner.check's s and s_reach use)."""
    trip = ctx.trip
    attach_trip(sk, ctx, trip)
    t0 = float(ctx.clock.now())
    stops = list(trip.plan(md, obs, job) or [])
    L = sk.L
    L.trip_key, L.moved = key, False
    L.plan_pose, L.plan_job = _pose(obs), job
    L.s_trip = None                     # a new plan pose: s is measured from it again
    L.dropped = set()                                 # §3.4: candidates are dropped "from that plan"
    sk.log(ctx, "plan", what="trip replanned", why=why, seconds=float(ctx.clock.now()) - t0, stops=len(stops))
    return stops


def _is_bad(ctx):
    k = getattr(ctx, "knowledge", None)

    def bad(stop: StopPlan) -> bool:
        key = G.stop_key(stop)
        if key is None or k is None:
            return False
        kind = "bad_stations" if stop.kind == "fuel" else "bad_rest_spots"
        return key in (k.get(kind) or ())
    return bad


# =====================================================================================================
# drive_leg (S_DRIVE)
# =====================================================================================================

class DriveLeg(DriveSkill):
    """S_DRIVE: executor.Drive in road mode on the leg route with the stop wall at s_h (stop_at_end). Done
    (observation) at s_h with v = 0 and PARK_HOLD. The full trip plan never runs here (§2.2 "Trip
    re-evaluation while moving": plan_trip only on PARK_HOLD); every LIVE tick runs P10's O(1)
    TripPlanner.check(s, fuel, bound), which keeps the next stop feasible under the current bounds (and
    takes or passes each candidate at its handover point). When the stop it leaves differs from this leg's
    goal, the leg is re-targeted in place: a new leg to the new goal and a new Drive on it (§2.7)."""

    name = "drive_leg"
    reports_footprint = True

    def _on_start(self, ctx, obs, goal) -> None:
        leg = self.L.leg
        if leg is None:
            self._err = ("route_invalid", "no leg route (plan_trip did not run)")
            return
        if leg.goal_id != _goal_id(goal):
            self._err = ("route_invalid", f"leg planned for {leg.goal_id}, goal now {_goal_id(goal)}")
            return
        self.at_end_since: float | None = None
        self.retargets: list = []
        # TripPlanner.check's s: route s from the plan pose along the job route the plan was made on
        job = self.L.plan_job
        self.job_track = Track(job) if job is not None and getattr(job, "spans", None) else None
        p0 = self.L.plan_pose
        pr = self.job_track.project(p0[:2]) if self.job_track is not None and p0 is not None else None
        self.s_plan = pr[0] if pr is not None else None
        self._s_last: tuple | None = None
        self._use_leg(ctx, obs, leg)

    def _use_leg(self, ctx, obs, leg: "Leg") -> None:
        """Drive `leg` from here: its track, item marks (the item under the rig is not a pass), a Drive."""
        self.leg = leg
        self.track = Track(leg.route)
        self.items, self.node_t = self._items(leg.route)
        self.last = None
        self.progress = 0
        k = self._observed_item_index(obs)
        if k is not None:
            self.progress = k             # the item the rig is on at the start: not a pass (no E8 interval)
        self.mark = None                  # E8 interval start: (item index, live_t, predicted togo per item)
        release_drive(self.drive)         # a re-targeted leg replaces its Drive
        self.drive = self._new_drive(ctx, "road", leg.route, leg.goal, stop_at_end=leg.stop_at_end)
        self._arm_e8(ctx, self._next_T())

    @staticmethod
    def _items(route) -> tuple[list, list[float]]:
        """Route items in span order (the ego's lead-in item first) and the DP's togo (P3) at the first span
        of each: the progress marks of the S_DRIVE watchdog and the E8 node intervals."""
        items, t = [], []
        for sp in sorted(route.spans, key=lambda q: float(q.s0)):
            if items and items[-1] == sp.ref.item:
                continue
            if sp.ref.item in items:
                continue
            items.append(sp.ref.item)
            t.append(float(route.togo(sp.ref, float(sp.s0))))
        return items, t

    def _next_T(self) -> float:
        """Progress watchdog (§2.6.3 S_DRIVE): progress is the index of the LaneRoute item the place facet
        observes under the rig, in route order; the bound (_arm_e8) is the predicted time T from the current
        item's start to the next one's × (1 + E8) = T ρ_up(T) (§2.7); this is T. The prediction is the one held at the
        interval's start: the lane-DP togo difference on the route the executor drives at that pass (its
        lane-DP re-runs replace the leg's route), the same prediction the interval's E8 sample is taken
        against; before the first pass on this leg (the start item), the leg route's. No speed threshold,
        no distance to the goal, no chosen time."""
        i = int(self.progress or 0)
        held = self.mark[2] if self.mark is not None and self.mark[0] == i else {}

        def togo(j: int) -> float:
            v = held.get(self.items[j]) if j < len(self.items) else None
            return float(v) if v is not None else self.node_t[j]
        if i + 1 < len(self.node_t):
            T = togo(i) - togo(i + 1)
        elif i < len(self.node_t):
            T = togo(i)
        else:
            T = math.nan
        return T

    def _predicted(self) -> dict:
        """togo (s) at each route item's start on the route the executor drives now (its lane-DP re-runs
        replace the leg's route), else the leg's: the prediction held at an interval's start (§2.7)."""
        route = getattr(self.drive, "route", None)
        route = route if route is not None and getattr(route, "spans", None) else self.leg.route
        items, t = self._items(route)
        return dict(zip(items, t))

    def _node_passed(self, ctx, k: int) -> None:
        """E8 sample per interval between two consecutive route items passed (§2.7): predicted = the togo
        difference held when the interval began, actual = the LIVE time between the two passes."""
        if self.mark is not None:
            k0, t0, pred = self.mark
            a, b = pred.get(self.items[k0]), pred.get(self.items[k])
            if a is not None and b is not None and math.isfinite(a) and math.isfinite(b):
                self.L.feed_e8(ctx, "node", a - b, self.live_t - t0, skill=self.name,
                               items=[self.items[k0], self.items[k]])
        self.mark = (k, self.live_t, self._predicted())

    def _observed_item_index(self, obs: Observation) -> int | None:
        it = G.ref_uid(obs.place_ref) if G.place_kind(obs) == "IN_JUNCTION" else getattr(obs.place_ref, "item", None)
        if it is None:
            return None
        k0 = int(self.progress or 0) if isinstance(self.progress, int) else len(self.items)
        for k in range(k0, len(self.items)):
            if self.items[k] == it:
                return k
        return None

    def _at_end(self, ctx, obs: Observation) -> tuple[str, str]:
        """Observation at the leg end: "ok" = standstill, the route end s_h within the rig's own length of
        its reference point, laterally on the route's lane band, and PARK_HOLD (parking brake observed) on an
        area leg (§2.3.8 "Handover"); "wait" = all but the parking brake; "no" otherwise. No tuned distance:
        l_rig and the span width."""
        if not self.standstill(obs):
            return "no", f"not at a standstill (v = {_speed(obs)})"
        p = _pose(obs)
        if p is None:
            return "no", "no vehicle pose"
        pr = self.track.project(p[:2])
        if pr is None:
            return "no", "empty route"
        s, lat, hw = pr
        l_rig, _ = self.L.rig(ctx, self.L.ego(ctx).geom)
        rem = self.leg.s_end - s
        if lat > hw:
            return "no", f"{lat:.2f} m off the route centreline (> {hw:.2f})"
        if not (-l_rig <= rem <= l_rig):
            return "no", f"leg end {rem:.1f} m from the rig (|.| > l_rig {l_rig:.1f})"
        where = f"leg end {rem:.1f} m ahead, {lat:.2f} m lateral, standstill"
        if self.leg.stop_at_end and not G.parking_brake(obs):
            return "wait", where + "; PARK_HOLD not yet observed"
        return "ok", where + (", PARK_HOLD" if self.leg.stop_at_end else "")

    def _s_check(self, ctx, obs: Observation) -> float | None:
        """Route s from the plan pose (as StopPlan.s): the pose projected on the job route the trip plan was
        made on, minus the plan pose's projection; None without either. Per tick only the stretch the rig
        can have covered since the last projection is searched, [s_last - l_rig, s_last + l_rig + |v|·Δt]
        (kinematics and the rig length; a long job route has many segments); the whole route when that
        stretch has no point within the lane half width (first tick, or the rig left the job route)."""
        if self.job_track is None or self.s_plan is None:
            return None
        p = _pose(obs)
        if p is None:
            return None
        pr = None
        if self._s_last is not None:
            s0, t0 = self._s_last
            l_rig, _ = self.L.rig(ctx, self.L.ego(ctx).geom)
            ds = abs(_speed(obs) or 0.0) * max(float(obs.t) - t0, 0.0)
            pr = self.job_track.project(p[:2], s0 - l_rig, s0 + l_rig + ds)
            if pr is not None and pr[1] > pr[2]:
                pr = None
        if pr is None:
            pr = self.job_track.project(p[:2])
        if pr is None:
            return None
        self._s_last = (pr[0], float(obs.t))
        return float(pr[0] - self.s_plan)

    def _s_reach(self, ctx, obs: Observation, s: float) -> float:
        """TripPlanner.check's s_reach: s + the stopping distance of the executor's own plant at the normal
        level, the §2.3.6 T_stop model the executor sizes its horizon with (executor._horizon_guess):
        v·(d_b + τ_b + t_d + dt) + v²/(2·b_n), b_n = actions.normal_decel(v, m, grade) (I + R; the decision
        step dt: the stopping input goes out at the next tick at the latest). rules.full_stop_distance."""
        from ... import actions as ACT
        from ...rules import full_stop_distance
        v = abs(_speed(obs) or 0.0)
        lon = ctx.models[0]
        ego = self.L.ego(ctx)
        m, grade = (ego.mass_kg if math.isfinite(ego.mass_kg) else None), float(ego.grade or 0.0)
        b_n = ACT.normal_decel(v, m, grade, lon, _R79)
        t_fix = (float(getattr(lon, "brake_delay", 0.0) or 0.0) + float(getattr(lon, "brake_lag", 0.0) or 0.0)
                 + float(ctx.models[1].delay) + float(self._dt(ctx)))
        return float(s) + full_stop_distance(v, b_n, t_fix)

    def _dt(self, ctx) -> float:
        from ... import actions as ACT
        from ...executor import T_LOOP
        return float(ACT.decision_step(T_LOOP, float(ctx.models[1].delay)))

    def _trip_check(self, ctx, obs: Observation) -> SkillStatus | None:
        """P10's O(1) stop check every LIVE tick (§2.7 "Re-evaluation"): TripPlanner.check(s, fuel, bound,
        rest_left=, s_reach=) -> StopDecision, with s = route m from the plan pose (as StopPlan.s), the
        measured fuel (L), the run's online E8 estimator as the bound (ρ_up(T) is a function of the remaining
        duration, which only the planner knows), the game's rest clock (game min; None = no rest timer) and
        s_reach = s + the executor's normal-level stopping distance (_s_reach). On `changed` (a stop replaced
        at once, or taken at its handover point) the goal from the decision's stops replaces this leg's: the
        leg is re-targeted in place (§2.3.8: the leg ends at the new stop's s_h). No full plan here
        (plan_trip only on PARK_HOLD)."""
        trip = getattr(ctx, "trip", None)
        if trip is None or not callable(getattr(trip, "plan", None)):
            return None
        chk = getattr(trip, "check", None)
        if not callable(chk):
            self.open_fact(ctx, "P10.check", "TripPlanner.check is not available: the planned stops are not "
                           "re-checked while driving (§2.7 'Re-evaluation'); the next full plan is on PARK_HOLD")
            return None
        if not live(obs):
            return None
        s = self._s_check(ctx, obs)
        if s is None:
            self.open_fact(ctx, "P10.check.s", "no plan pose / job route of the last full trip plan: "
                           "TripPlanner.check has no route s; the stops are not re-checked on this leg")
            return None
        self.L.s_trip = float(s)                       # rd83: an area skill's area_bound_terms reads it
        fuel = num(G.mval(obs, "fuel"))                # §3.8 mission facet (telemetry fuel, L)
        rest_left = num(G.mval(obs, "rest_left", "rest_stop"))
        dec = chk(s, fuel, self.L.e8(ctx), rest_left=rest_left, s_reach=self._s_reach(ctx, obs, s))
        act = getattr(dec, "action", None)
        if act in ("pass", "replace") or getattr(dec, "ok", True) is False:
            self.log(ctx, "plan", what=f"trip check {act}",
                     passed=[repr(x) for x in getattr(dec, "passed", ()) or ()],
                     replaced=[repr(x) for x in getattr(dec, "replaced", ()) or ()], ok=getattr(dec, "ok", None),
                     rest_margin=getattr(dec, "rest_margin", None), fuel_margin=getattr(dec, "fuel_margin", None),
                     unbounded=sorted(getattr(dec, "unbounded", ()) or ()), s=s)
        if not getattr(dec, "changed", False):
            return None
        stops = [st for st in dec.stops if G.stop_key(st) is None or G.stop_key(st) not in self.L.dropped]
        goal = G.mission_goal(obs, stops, G.job_destination(obs, ctx), (), _is_bad(ctx))
        if goal.kind in ("STOP", "GET_JOB") or _goal_id(goal) == self.leg.goal_id:
            return None
        return self._retarget(ctx, obs, stops, dec)

    def _retarget(self, ctx, obs: Observation, stops, dec) -> SkillStatus | None:
        """The planner's next stop changed while driving: the leg to the new goal from the measured state
        (P6 plan_route) and a new Drive on it, in place; a new candidate whose leg is a LanePlanFailure is
        dropped (§3.4) and the next goal taken (None: that is this leg's goal, drive on). Its compute time is
        logged (a long tick while axes are held, §2.2)."""
        t0 = float(ctx.clock.now())
        P = Planning(self, ctx, obs)
        goal, leg, why = self._goal_leg(ctx, obs, stops, P)
        t_c = float(ctx.clock.now()) - t0
        old = self.leg.goal_id
        if leg is not None and _goal_id(goal) == old:
            self.log(ctx, "plan", what="leg kept", decision=repr(dec), why="the changed stop was dropped (§3.4)",
                     seconds=t_c)
            return None
        self.log(ctx, "plan", what="leg retargeted" if leg is not None else "leg retarget failed",
                 decision=repr(dec), old=list(old), new=list(_goal_id(goal)), seconds=t_c, why=why,
                 s=self._s_check(ctx, obs), v=_speed(obs))
        self.log(ctx, "timing", what="drive_leg.retarget", seconds=t_c)
        if leg is None:
            return self._no_route(obs, goal.kind, P, f"TripPlanner.check changed the goal to {goal.kind}: no "
                                  f"leg ({why})", other="route_invalid")
        if P.job is not None:
            self.L.job_route = P.job
        self.L.leg = leg
        self.retargets.append((float(obs.t), old, _goal_id(goal)))
        self._use_leg(ctx, obs, leg)
        return self.running(f"stop changed by TripPlanner.check: leg {leg.kind} to {goal.kind} "
                            f"({leg.route.length:.0f} m)", retarget=list(_goal_id(goal)))

    def _tick(self, ctx, obs: Observation) -> SkillStatus:
        if not live(obs):
            return self.running(f"game {obs.sim}: executor not ticked")
        k = self._observed_item_index(obs)
        if k is not None and isinstance(self.progress, int) and k > self.progress:
            self._node_passed(ctx, k)
            self.progress = k
            self._arm_e8(ctx, self._next_T())
        st = self.drive.tick(obs)
        self._drive_ticked()
        self._plan_lanes(ctx, getattr(self.drive, "route", None) or self.leg.route)
        self.last = st
        if not self.standstill(obs):
            self.L.moved = True
        re = self._trip_check(ctx, obs)
        if re is not None:
            return re
        if st.state == "running":
            return self.running(f"executor: {st.why}", eta_s=st.eta_s)
        if st.state == "arrived":
            ok, why = self._at_end(ctx, obs)
            if ok == "no":
                return self.failed(f"executor arrived but the observation disagrees: {why}", "route_invalid")
            if ok == "wait":
                if self.progress != "park_hold":
                    self.progress = "park_hold"
                    self._bound = self._park_bound(ctx)
                return self.running(f"at s_h: {why}")
            return self.verified(f"leg end reached: {why}", route=self.leg.route)
        if st.state == "no_plan":
            return self.failed(f"executor: {st.why}", "no_plan", pre=self.no_plan_proof(st, obs))
        return self.failed(f"executor {st.state}: {st.why}", st.state)

    def _park_bound(self, ctx) -> float:
        """PARK_HOLD confirmation: the E10 parking brake latency (Body.latency); inf before its first sample
        (§3.7 bootstrap: the toggle has no timeout until measured)."""
        return toggle_bound(self, ctx, PB, "on")


# =====================================================================================================
# area skills (S_ENTER_AREA, S_EXIT_AREA, S_RECOVER)
# =====================================================================================================

@dataclass
class Target:
    key: str
    spec: GoalSpec               # the goal given to the executor (GoalSpec.body set, §2.3.8)
    verify: str                  # "trigger" | "pump" | "mark" | "lane"
    rank: float = 0.0
    p10: GoalSpec | None = None  # the trip planner's own target (AreaTimes key for T_enter / T_exit)


# ---- rd83 (§2.3.8 "The first solve at rest: its bound, its slices"): the mission bound of an area solve at
# rest, decided by the skill between the executor's slices (P6 Drive.area_open / area_stats / set_area_bound /
# end_area / area_row_cost)
ROW_TOW = "tow"                    # S_EXIT_AREA, S_RECOVER -> S_TOW: the UI and transition time, and a fee
ROW_NEXT = "next_candidate"        # S_ENTER_AREA at a rest or fuel spot -> the next candidate: time only
ROW_CANCEL = "cancel_job"          # S_ENTER_AREA at the last delivery pose -> S_CANCEL_JOB: the job
ROW_POSE = "next_pose"             # S_ENTER_AREA at a delivery pose with poses left -> the next pose: time only
NOT_VERDICT = frozenset({"budget_rows", "bound", "preempted"})    # end causes that convict nothing (rd63)
GOAL_CUT = "goal_cut"   # P4a rd83: the gate band past the gate is shorter than the rig (the frame or the area
                        # square too short): no search, not a verdict; the target's own, so the next target is tried


def drive_end_cause(d) -> str | None:
    """The Drive's last area-search end cause (P6 info.area_end, else area_stats.end_cause), None without one."""
    end = getattr(getattr(d, "info", None), "area_end", None)
    if isinstance(end, str):
        return end
    return _stat(end, "end_cause") or _stat(getattr(d, "area_stats", None), "end_cause")


@dataclass(frozen=True)
class BoundTerms:
    """The terms of one rd83 decision, in real seconds (game min x 60 / local_scale, measured now).
    rest, late: the margins M_rest, M_late of the deadline levels (None: no term); t_f: the failure row's time
    T_F (None: no value); money: the failure row costs money (the tow's fee, the job); unbounded: the terms
    entered at their lower bound; src: where each term came from (the area.budget log); missing: per term
    ("rest", "late", "t_f") the unplanned parts that leave it unavailable (P10's rest_missing / late_missing /
    t_next_missing, "plan", "local_scale", or the T_F parts): a None margin with no missing part is no deadline
    level; with one, an unavailable margin (logged per slice, area.bound_unavailable,
    until its upper bounds are settled; the rule is unchanged)."""
    rest: float | None
    late: float | None
    t_f: float | None
    money: bool
    local_scale: float | None = None
    unbounded: frozenset = frozenset()
    src: dict = field(default_factory=dict)
    missing: dict = field(default_factory=dict)


def _state_record(tm: dict, state: str) -> float | None:
    """The largest maximum of the machine's `state:<S>` ui_timing records (any situation suffix)."""
    from .ui_skills import max_s
    vals = [max_s(v) for k, v in tm.items() if k == f"state:{state}" or k.startswith(f"state:{state}@")]
    vals = [v for v in vals if v is not None]
    return max(vals) if vals else None


def tow_option(sk, ctx, obs: Observation) -> str:
    """rd85: the option `tow` will take here: the service tow in a car park or where the road tow was refused
    before (P9a's refusal knowledge, "tow_refusals", keyed by the place), else the road tow."""
    from .ui_skills import tow_place_key
    if G.place_kind(obs) == "IN_PARKING":
        return "service"
    k = getattr(ctx, "knowledge", None)
    key = tow_place_key(G.place_kind(obs), obs.place_ref)
    try:
        refused = (k.get("tow_refusals") or {}) if k is not None else {}
    except Exception:
        refused = {}
    return "service" if key is not None and key in refused else "road"


def tow_charge_ub(sk, ctx, obs: Observation, option: str) -> tuple[float | None, dict]:
    """rd85: an upper bound of the game time (game s) the tow charges, tow_time_base + tow_time_factor x d_ub
    (def/economy_data.sii: 1800 s + 3 s/m "as crow flies"), d_ub P2's bound on the distance to the option's
    target (road: the nearest map-road point, in a yard the nearest gate node; service: the nearest service_ico
    POI). P2's call `lanegraph.tow_charge_ub(md, pos, option) -> (game s, provenance)`; None without it (an
    open fact: T_tow then has no value)."""
    from ... import lanegraph as LG
    fn = getattr(LG, "tow_charge_ub", None)
    p = _pose(obs)
    if not callable(fn) or ctx.md is None or p is None:
        sk.open_fact(ctx, "rd85.tow_charge_ub", "no P2 lanegraph.tow_charge_ub (the economy_data.sii tow terms "
                     "and d_ub): T_tow has no value, the deadline levels take T_F at its lower bound 0")
        return None, {"option": option, "why": "no P2 tow_charge_ub"}
    g_s, prov = fn(ctx.md, (float(p[0]), float(p[1])), option)
    return (None if g_s is None else float(g_s)), dict(prov or {}, option=option)


def tow_employer_pays(sk, ctx, obs: Observation) -> bool:
    """rd85 "Who pays": the fee is the player's until a tow on a job has recorded the employer line
    ("(费用将由你的雇主承担)", P9a's tow.charge record, knowledge "tow_charges" with payer "employer" and job
    True); after that, a tow on a job costs time only."""
    if not G.job_active(obs):
        return False
    k = getattr(ctx, "knowledge", None)
    try:
        recs = (k.get("tow_charges") or {}) if k is not None else {}
    except Exception:
        return False
    return any(isinstance(v, dict) and v.get("job") and v.get("payer") == "employer" for v in recs.values())


def mission_bound_terms(sk, ctx, obs: Observation, row: str) -> BoundTerms:
    """rd83's terms for the failure row `row`, now: the one place that prices T_F and the margins (rd85, swapped
    as a whole when a ruling changes them).
      Margins (rd85: every term planned, the stop test needs a lower bound of the margin): P10
      `TripPlanner.area_bound_terms` (real s) of the armed trip plan: for a stop entry with the stop (the walk
      starts at the spot), else at the leg's route s (Ledger.s_trip; 0, the plan pose, for the plan exit_area
      makes from its start before the search, rd85). No armed plan: no margin (unbounded "plan").
      T_F (real s, game time x 1 / local_scale measured now): tow: the tow.* ui_timing records (resume + F7 +
      option -> confirmation, confirm -> moved) + the charged game time's upper bound (tow_charge_ub); a fee
      unless the employer pays (tow_employer_pays: then time only). next_candidate: P10's t_next, time only.
      cancel_job: the S_CANCEL_JOB state record, the job (money). next_pose: no stored term, time only."""
    from ...contracts import NOT_GIVEN
    from .ui_skills import max_s, ui_timing
    m = obs.mission or {}
    ls = num(m.get("local_scale"))
    rest_left = num(G.mval(obs, "rest_left", "rest_stop"))
    deadline_left = num(G.mval(obs, "deadline_left"))
    # a clock the facet does not carry is not given (P10's lower bound); None in the facet: no timer / deadline
    rest_arg = rest_left if ("rest_left" in m or "rest_stop" in m) else NOT_GIVEN
    dl_arg = deadline_left if "deadline_left" in m else NOT_GIVEN
    unb: set = set()
    src: dict = {"row": row}
    rest = late = t_next = None
    miss: dict = {"rest": set(), "late": set(), "t_f": set()}
    t_next_miss: set = set()
    ok_ls = ls is not None and math.isfinite(ls) and ls > 0.0
    if not ok_ls:
        unb.add("local_scale")
        miss["rest"].add("local_scale")
        miss["late"].add("local_scale")
        t_next_miss.add("local_scale")
        src["margins"] = f"local_scale {ls!r}: game time does not convert to real seconds, no term"
    else:
        trip = getattr(ctx, "trip", None)
        fn = getattr(trip, "area_bound_terms", None)
        goal = getattr(sk, "goal", None)
        stop = goal.target if (row == ROW_NEXT and goal is not None and isinstance(goal.target, StopPlan)) else None
        s = 0.0 if sk.L.s_trip is None else float(sk.L.s_trip)
        terms = None
        kw = {}
        # rd85 (P10 in_area): while the rig is still in the start area, leaving it (S_EXIT_AREA) or recovering in
        # it (S_RECOVER), the walk begins with that area's T_exit (planned by plan_start), then the leg from s = 0
        leaving = getattr(sk, "which", None) == "exit" or getattr(sk, "name", None) == "recover"
        if callable(fn) and leaving and G.place_kind(obs) in G.AREA_PLACES and _takes(fn, "in_area"):
            kw["in_area"] = True
        if callable(fn):
            try:
                terms = fn(s, ls, stop=stop, rest_left=rest_arg, deadline_left=dl_arg,
                           fuel=num(G.mval(obs, "fuel")), bound=sk.L.e8(ctx), **kw)
            except ValueError as e:
                sk.log(ctx, "error", why=f"TripPlanner.area_bound_terms raised {e!r}: no margin (rd83)")
        if terms is not None and "plan" not in getattr(terms, "unbounded", ()):
            rest, late, t_next = terms.rest_margin, terms.late_margin, terms.t_next
            unb |= set(terms.unbounded)
            miss["rest"] |= set(getattr(terms, "rest_missing", ()) or ())
            miss["late"] |= set(getattr(terms, "late_missing", ()) or ())
            t_next_miss |= set(getattr(terms, "t_next_missing", ()) or ())
            src["margins"] = "P10 area_bound_terms" + (" (stop)" if stop is not None else f" (s {s})")
        else:
            unb.add("plan")
            miss["rest"].add("plan")
            miss["late"].add("plan")
            t_next_miss.add("plan")
            src["margins"] = "no armed trip plan: no margin (rd85: every term planned)"
    t_f, money = None, False
    if row == ROW_TOW:
        tm = ui_timing(ctx)
        a, b = max_s(tm.get("tow.request_to_confirm")), max_s(tm.get("tow.confirm_to_moved"))
        opt = tow_option(sk, ctx, obs)
        g_s, prov = tow_charge_ub(sk, ctx, obs, opt)
        if a is not None and b is not None and g_s is not None and ok_ls:
            t_f = a + b + g_s / ls
        miss["t_f"] |= {n for n, v in (("tow.request_to_confirm", a), ("tow.confirm_to_moved", b),
                                       ("tow_charge_ub", g_s)) if v is None}
        if not ok_ls:
            miss["t_f"].add("local_scale")
        money = not tow_employer_pays(sk, ctx, obs)
        src["t_f"] = {"ui_s": None if a is None or b is None else a + b, "charge_game_s": g_s, **prov,
                      "how": "tow.request_to_confirm + tow.confirm_to_moved (max_s) + charge / local_scale (rd85)"}
        src["payer"] = "player" if money else "employer (recorded on a job tow)"
    elif row == ROW_NEXT:
        t_f = t_next
        if t_f is None:
            miss["t_f"] |= t_next_miss or {"t_next"}
        src["t_f"] = "P10 area_bound_terms t_next"
    elif row == ROW_CANCEL:
        t_f, money = _state_record(ui_timing(ctx), "S_CANCEL_JOB"), True
        if t_f is None:
            miss["t_f"].add("state:S_CANCEL_JOB")
        src["t_f"] = "ui_timing state:S_CANCEL_JOB (max_s)"
    else:
        miss["t_f"].add("next_pose")
        src["t_f"] = "the next pose's attempt: no stored term"
    if t_f is None:
        unb.add("T_F")
    else:
        miss["t_f"] = set()
    return BoundTerms(rest, late, t_f, money, ls, frozenset(unb), src,
                      {k: frozenset(v) for k, v in miss.items() if v})


def _takes(fn, name: str) -> bool:
    import inspect
    try:
        return name in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False


def level_rule(bt: BoundTerms, f_min: float, elapsed: float, dt: float) -> tuple[str, str | None, float]:
    """rd83 "Rule: the bound", at one slice: ("continue" | "stop", the deciding level, ub). The choice is to
    stop now (the failure row) or to run one more slice, dt the measured time to the next decision; the levels
    are taken in the mission's order (the rest fine, lateness, money, time) and the first one that this choice
    can still change decides:
      a deadline level with M >= T_F (stopping keeps it): it decides only where one more slice would lose it,
      M - dt <= T_F: stop, the latest stop that keeps it; its M bounds every plan (ub);
      a deadline level with M < T_F (stopping loses it): continue while f_min <= M (a plan the search keeps may
      still keep it); with f_min > M neither choice keeps it;
      money (a fee, the job): the search costs none, so continue;
      time (a row that costs time only): stop at an elapsed T_F (ski rental's break-even rule, Karlin et al.
      1988); T_F also bounds the plans.
    T_F without a value enters the deadline levels at its lower bound 0; no finite term: continue (to the end)."""
    tf = bt.t_f if bt.t_f is not None else 0.0
    ub = math.inf
    for name, M in (("rest", bt.rest), ("late", bt.late)):
        if M is None or not math.isfinite(M):
            continue
        if M >= tf:
            ub = min(ub, M)
            if M - dt <= tf:
                return "stop", name, ub
            continue
        if f_min <= M:
            return "continue", name, ub
    if bt.money:
        return "continue", "money", ub
    if bt.t_f is not None:
        return ("stop" if elapsed >= bt.t_f else "continue"), "time", min(ub, bt.t_f)
    return "continue", None, ub


def _stops_at(bt: BoundTerms, tf: float, t: float) -> bool:
    """level_rule at elapsed t from the start, the margins shrinking 1 s per s (`bound_b0`), f_min = 0."""
    for M in (bt.rest, bt.late):
        if M is None or not math.isfinite(M):
            continue
        if t <= M - tf:
            if t >= M - tf:
                return True
            continue
        if M - t >= 0.0:
            return False
    if bt.money:
        return False
    return bt.t_f is not None and t >= bt.t_f


def bound_b0(bt: BoundTerms) -> float:
    """rd83 "Units": B0, the bound computed at the start from the margins then: the elapsed time at which
    level_rule stops when the margins shrink with real time (rest on PARK_HOLD) and f_min stays at its lower
    bound 0 (so B0 is the largest stop the rule can reach). The rule is constant between the breakpoints M - T_F,
    M and T_F, so it is evaluated at each and just after each. inf: the rule never stops (money, no term)."""
    tf = bt.t_f if bt.t_f is not None else 0.0
    pts = {0.0}
    for M in (bt.rest, bt.late):
        if M is not None and math.isfinite(M):
            pts |= {M - tf, M}
    if bt.t_f is not None and not bt.money:
        pts.add(bt.t_f)
    for p in sorted(x for x in pts if x >= 0.0):
        for t in (p, math.nextafter(p, math.inf)):
            if _stops_at(bt, tf, t):
                return t
    return math.inf


def _stat(stats, name: str, default=None):
    v = getattr(stats, name, default) if stats is not None else default
    return default if v is None else v


class AreaBound:
    """rd83: the mission bound of one visit's area solves at rest. The margins and the failure row are the
    visit's, so the bound is too: the time level's elapsed T_F counts from the visit's first slice, and
    budget_rows = floor(B0 / c_row) (B0 from the margins at that slice, c_row the p99 cost of an area row from
    E11's first-solve records, P6 Drive.area_row_cost) covers every Drive of the visit, each Drive getting the
    remainder (P6). Live, the margins are read every slice and the rule may stop first (§2.3.6: whichever comes
    first); in the uncharged sim the margins do not shrink and only budget_rows ends the search."""

    def __init__(self, row: str) -> None:
        self.row = row
        self.t0: float | None = None
        self.b0: float | None = None
        self.c_row: float | None = None
        self.budget_rows: int | None = None
        self.rows_done = 0                  # rows of the visit's earlier Drives
        self.compute_done = 0.0             # their compute (s)
        self.drive = None
        self.ub = math.inf
        self.t_last: float | None = None
        self.dt = 0.0
        self.stats = None
        self.level: str | None = None
        self.terms: BoundTerms | None = None
        self.end_cause: str | None = None
        self.was_open = False

    def _rows(self, d) -> int:
        r = getattr(d, "area_rows", None)
        if r is None:
            r = _stat(getattr(d, "area_stats", None), "rows", 0)
        return int(r or 0)

    def record(self, sk, ctx, what: str, **extra) -> None:
        bt = self.terms
        st = self.stats
        sk.log(ctx, "area.budget", what=what, row=self.row, level=self.level,
               t_f=None if bt is None else bt.t_f, rest_margin=None if bt is None else bt.rest,
               late_margin=None if bt is None else bt.late, money=None if bt is None else bt.money,
               local_scale=None if bt is None else bt.local_scale, b0=self.b0, c_row=self.c_row,
               budget_rows=self.budget_rows, ub=self.ub, end_cause=self.end_cause,
               f_min=_stat(st, "f_min"), rows=self.rows_done + (self._rows(self.drive) if self.drive else 0),
               unbounded=sorted(bt.unbounded) if bt is not None else None,
               src=dict(bt.src) if bt is not None else None,
               target=getattr(getattr(sk, "cur", None), "key", None), **extra)

    def step(self, sk, ctx, obs: Observation, st):
        """One tick of the visit's current Drive (after its tick): the end of a search is recorded; while the
        search is open the rule decides; a stop is Drive.end_area("bound") (P6: the incumbent if one is valid,
        else no_plan, not a verdict). Returns the status the skill goes on with."""
        d = sk.drive
        t = float(obs.t)
        stats = getattr(d, "area_stats", None)
        if stats is not None:
            self.stats = stats
        is_open = bool(getattr(d, "area_open", False))
        if not is_open:
            if self.was_open and d is self.drive:
                self.was_open = False
                info = getattr(d, "info", None)
                end = getattr(info, "area_end", None)
                self.end_cause = (end if isinstance(end, str) else _stat(end, "end_cause")) \
                    or _stat(self.stats, "end_cause") or self.end_cause
                self.record(sk, ctx, "end", status=getattr(st, "state", None))
            return st
        self.was_open = True
        bt = mission_bound_terms(sk, ctx, obs, self.row)
        self.terms = bt
        if bt.missing:
            # every slice that ran with an unavailable margin or T_F, with the
            # missing terms (the rule unchanged until their upper bounds are settled)
            sk.log(ctx, "area.bound_unavailable", row=self.row, t=t,
                   missing={k: sorted(v) for k, v in bt.missing.items()}, rest_margin=bt.rest,
                   late_margin=bt.late, t_f=bt.t_f, target=getattr(getattr(sk, "cur", None), "key", None))
        if self.t0 is None:
            t0 = getattr(d, "area_t0", None)
            self.t0 = float(t0) if t0 is not None else t
            self.b0 = bound_b0(bt)
            rc = getattr(d, "area_row_cost", None)
            c = rc() if callable(rc) else None
            self.c_row = float(c) if c is not None and math.isfinite(float(c)) and float(c) > 0.0 else None
            if math.isfinite(self.b0) and self.c_row is not None:
                self.budget_rows = int(math.floor(self.b0 / self.c_row))
            elif math.isfinite(self.b0):
                sk.open_fact(ctx, "rd83.c_row", "no p99 area-row cost (E11 first-solve records, "
                             "Drive.area_row_cost): budget_rows is not set and the visit's compute time is held "
                             "against B0 instead (cumulative compute_s)")
            self.record(sk, ctx, "start")
        if d is not self.drive:
            if self.drive is not None:
                self.rows_done += self._rows(self.drive)
                self.compute_done += float(_stat(getattr(self.drive, "area_stats", None), "compute_s", 0.0))
            self.drive = d
            rem = None if self.budget_rows is None else max(self.budget_rows - self.rows_done, 0)
            d.set_area_bound(ub=self.ub, budget_rows=rem)
        if self.t_last is not None:
            self.dt = max(t - self.t_last, 0.0)
        self.t_last = t
        f_min = float(_stat(stats, "f_min", 0.0))
        act, level, ub = level_rule(bt, f_min, t - self.t0, self.dt)
        if level != self.level:
            self.level = level
        if ub < self.ub:
            self.ub = ub
            rem = None if self.budget_rows is None else max(self.budget_rows - self.rows_done, 0)
            d.set_area_bound(ub=self.ub, budget_rows=rem)
        cause = None
        if act == "stop":
            cause = "bound"
        elif self.budget_rows is None and self.b0 is not None and math.isfinite(self.b0) and \
                self.compute_done + float(_stat(stats, "compute_s", 0.0)) >= self.b0:
            cause = "budget_rows"
        if cause is None:
            return st
        self.end_cause = cause
        self.was_open = False
        out = d.end_area(cause)
        self.record(sk, ctx, "end", status=getattr(out, "state", None))
        return out


class AreaSkill(DriveSkill):
    """One area-mode Drive per goal target; targets are single trials. Subclasses build `targets`."""

    hud: tuple = ()
    next_on_fail = False           # True: a failed target moves on to the next one within the visit
    reports_footprint = True
    which: str | None = None       # AreaTimes / tripplan.AreaTimer key: "enter" | "exit" | "deliver"
    mode = "area"

    def _on_start(self, ctx, obs, goal) -> None:
        self.targets: list[Target] = []
        self.fails: list[tuple] = []
        self.cur: Target | None = None
        self.t_arrive: float | None = None
        self.first_plan_T: float | None = None
        self.t_plan: float | None = None
        self.live_plan: float | None = None
        self.last_fail: tuple | None = None
        self.mbound: AreaBound | None = None          # rd83: the visit's mission bound (at its first slice)
        self._build(ctx, obs, goal)

    def _build(self, ctx, obs, goal) -> None:
        raise NotImplementedError

    def _fail_row(self) -> str:
        """rd83: the failure row a search stopped now takes (S_EXIT_AREA, S_RECOVER: the tow)."""
        return ROW_TOW

    def _mission_bound(self, ctx, obs, st):
        """rd83 between slices: the visit's AreaBound once its first area solve at rest is open."""
        if self.mbound is None:
            if not getattr(self.drive, "area_open", False):
                return st
            self.mbound = AreaBound(self._fail_row())
        return self.mbound.step(self, ctx, obs, st)

    def _bound_data(self) -> dict:
        """The failed status's rd83 keys: the search's end cause and the bound it ran under."""
        b = getattr(self, "mbound", None)
        if b is None:
            return {}
        return {"end_cause": b.end_cause, "ub": b.ub, "bound_level": b.level, "b0": b.b0,
                "budget_rows": b.budget_rows}

    def _tried(self) -> set:
        return self.L.tried.setdefault(self._tried_key(), set())

    def _tried_key(self):
        return (self.name, _goal_id(self.goal))

    def _next(self, ctx) -> Target | None:
        tried = self._tried()
        for t in self.targets:
            if t.key not in tried:
                return t
        return None

    def _begin(self, ctx, obs, t: Target) -> str | None:
        """Start target t's area-mode Drive. A pose goal gets its polygon here (rd47); a reason string when it
        cannot (the target is then a failed attempt that is no trial)."""
        self.cur = t
        self._tried().add(t.key)
        self.t_arrive = None
        self.first_plan_T = None
        self.live_plan = None
        self.progress = t.key
        self._bound = INF
        # mark pass state (§2.3.8 "Delivery mark")
        self.hit: float | None = None
        self.along_prev: dict = {}
        self.crossed: dict = {}
        self.ocr_gap = False
        geom = self.L.ego(ctx).geom
        self.w_half = 0.5 * float(geom.w)
        release_drive(self.drive)                                # the previous target's Drive, replaced
        self.drive = None
        if self.mbound is not None:
            self.mbound.end_cause = None                         # the new target's search has not ended
        if t.spec.kind == "pose" and t.spec.polygon is None:
            spec, rec = with_pose_polygon(t.spec, geom)          # rd47: the caller supplies the pose polygon
            self.log(ctx, "plan", what="pose_goal.polygon", target=t.key, **rec)
            if spec is None:
                return rec["why"]
            t.spec = spec
        self.drive = self._new_drive(ctx, "area", None, t.spec)
        if self.hud:
            self._expect(ctx, set(self.hud))
        return None

    def _left(self) -> int:
        tried = self._tried()
        return sum(1 for t in self.targets if t.key not in tried)

    def _verified_here(self, ctx, obs) -> tuple[bool, str]:
        """Observation only. Trigger: the whole rig inside (RIG_IN_TRIGGER) at a standstill; pump: AT_PUMP at
        a standstill; mark: AT_MARK at a standstill after the first-AT_MARK stop (§2.3.8 "Terminal test");
        spot (unload spot): AT_MARK at a standstill; lane: ON_LANE aligned at a standstill."""
        t = self.cur
        if t is None:
            return False, ""
        if t.verify == "trigger":
            return (bool(obs.rig_in_trigger) and self.standstill(obs)), "whole rig in the trigger, standstill"
        if t.verify == "pump":
            return G.place_kind(obs) == "AT_PUMP" and self.standstill(obs), "AT_PUMP (HUD_REFUEL), standstill"
        if t.verify == "mark":
            return (self.hit is not None and G.place_kind(obs) == "AT_MARK" and self.standstill(obs),
                    "AT_MARK (HUD_DELIVER), stopped after the first AT_MARK")
        if t.verify == "spot":
            return (G.place_kind(obs) == "AT_MARK" and self.standstill(obs),
                    "AT_MARK (HUD_DELIVER) at the spot, standstill")
        if t.verify == "lane":
            route = getattr(t.spec, "route", None)
            ok, why = self.aligned(ctx, obs) if route is None else self.gate_aligned(ctx, obs, route)
            return ok and self.standstill(obs), why
        return False, ""

    def _extra(self) -> dict:
        return {}

    def _reached(self) -> dict:
        """Keys of the verified status naming what was reached ({} here; enter_area: the pose)."""
        return {}

    def _tick(self, ctx, obs: Observation) -> SkillStatus:
        if self.cur is None:
            t = self._next(ctx)
            if t is None:
                return self._exhausted(ctx, obs)
            gap = self._begin(ctx, obs, t)
            if gap is not None:
                return self._trial_failed(ctx, obs, f"{t.key}: {gap}", "no_plan", False)
        if not live(obs):
            return self.running(f"game {obs.sim}: executor not ticked", **self._extra())
        if self.cur.verify == "mark":
            self._track_pass(ctx, obs)
        ok, why = self._verified_here(ctx, obs)
        if ok:
            self._completed(ctx, obs)
            return self.verified(f"{self.cur.key}: {why}", **self._reached(), **self._extra())
        st = self.drive.tick(obs)
        self._drive_ticked()
        st = self._mission_bound(ctx, obs, st)          # rd83: between the executor's slices
        self._plan_lanes(ctx, getattr(self.drive, "route", None))
        if not self.standstill(obs):
            self.L.moved = True
        self._plan_bound(ctx, st, obs)
        if self.hit is not None:
            return self._after_hit(ctx, obs, st)
        if st.state == "running":
            return self.running(f"{self.cur.key}: executor {st.why}", **self._extra())
        if st.state == "arrived":
            return self._arrived(ctx, obs, why)
        cause = self.mbound.end_cause if self.mbound is not None else None
        if cause is None and st.state == "no_plan":
            cause = drive_end_cause(self.drive)        # a search that never opened (goal_cut) has no AreaBound
        if st.state == "no_plan" and cause == GOAL_CUT:
            self.log(ctx, "error", cause=GOAL_CUT, target=self.cur.key, why=f"{self.cur.key}: the gate band past "
                     "the gate is shorter than the rig's along-lane extent (P4a goal_cut): the lane frame or the "
                     "area square is too short; no search ran")
            return self._trial_failed(ctx, obs, f"{self.cur.key}: goal_cut (P4a): the gate band is shorter than the "
                                      "rig; not a verdict", GOAL_CUT, False)
        if st.state == "no_plan" and cause in NOT_VERDICT:
            # rd83: stopped by the bound, not a verdict (rd63): the failure row, nothing learned; a stop is
            # dropped from this full plan (as a LanePlanFailure leg's, §3.4) so the next goal is the next candidate
            tgt = self.goal.target if self.goal is not None else None
            if isinstance(tgt, StopPlan) and G.stop_key(tgt) is not None:
                self.L.dropped.add(G.stop_key(tgt))
                trip = getattr(ctx, "trip", None)
                if trip is not None and isinstance(getattr(trip, "stops", None), list):
                    trip.stops = [x for x in trip.stops if x is not tgt and G.stop_key(x) != G.stop_key(tgt)]
            return self._trial_failed(ctx, obs, f"{self.cur.key}: the mission bound ended the area search "
                                      f"({cause}, level {self.mbound.level}; rd83): not a verdict", "area_bound",
                                      False)
        pre = st.state == "no_plan" and self.no_plan_proof(st, obs)
        why = f"{self.cur.key}: executor {st.state}: {st.why}"
        if st.state == "no_plan" and cause == "exhausted_ub":
            # rd83: no plan below ub, a verdict only for a later search whose ub is no larger. The knowledge
            # stores of the failure rows hold keys only (bad_rest_spots, tow_yards: no ub), so it is not written
            pre = False
            ub = self.mbound.ub if self.mbound is not None else None
            why = f"{why} (exhausted under ub {ub}: a verdict only up to ub, not written; rd83)"
        return self._trial_failed(ctx, obs, why, st.state, pre)

    def _completed(self, ctx, obs) -> None:
        """Verified: one E8 sample for the completed area-mode attempt (§2.7: predicted = the first complete
        plan's time-to-goal, actual = the LIVE time since that plan)."""
        self._done(ctx)
        if self.which == "enter":
            self.L.last_entered = self.cur.p10           # the area an exit then leaves (AreaTimes "exit")
        elif self.which == "exit":
            self.L.last_entered = None
        if self.first_plan_T is not None and self.live_plan is not None:
            self.L.feed_e8(ctx, "area", self.first_plan_T, self.live_t - self.live_plan, skill=self.name,
                           target=self.cur.key)

    # ---- the delivery mark: a forward pass of both reference points, ended by the first AT_MARK
    def _track_pass(self, ctx, obs) -> None:
        """Crossing of each reference point over the mark: its along-track offset (own body frame) changes
        sign from < 0 to >= 0 with the mark under the body (|lateral| <= w/2, the rig width, M/D). The
        screen facet must stay read (not NOT_READ) from the tractor's crossing to the trailer's: else the
        game's prompt could have been missed and a no-prompt result is not a trial."""
        m = self.cur.spec.pose
        if m is None:
            return
        rp = ref_points(ctx, obs)
        for body in ("tractor", "trailer"):
            o = _offset(rp[body], m)
            if o is None:
                continue
            prev = self.along_prev.get(body)
            if body not in self.crossed and prev is not None and prev < 0.0 <= o["along"] and \
                    self.w_half is not None and abs(o["lateral"]) <= self.w_half:
                self.crossed[body] = {"t": float(obs.t), **o}
            self.along_prev[body] = o["along"]
        if "tractor" in self.crossed and "trailer" not in self.crossed and obs.screen == S.NOT_READ:
            self.ocr_gap = True
        if "trailer" in self.crossed and self.crossed["trailer"]["t"] == float(obs.t) and obs.screen == S.NOT_READ:
            self.ocr_gap = True
        if self.hit is None and G.place_kind(obs) == "AT_MARK":
            self.hit = float(obs.t)
            m2 = (float(m[0]), float(m[1]))
            self.log(ctx, "deliver.mark_hit", target=self.cur.key, mark=list(m2), t=float(obs.t),
                     tractor=_offset(rp["tractor"], m2), trailer=_offset(rp["trailer"], m2),
                     crossed=sorted(self.crossed), v=_speed(obs))
            try:
                self.drive.abort()                 # normal stop, then PARK_HOLD (executor, §2.3.8)
            except Exception as e:
                self.log(ctx, "error", why=f"drive.abort raised {e!r}")
            self.progress = f"{self.cur.key}#hit"

    def _after_hit(self, ctx, obs, st) -> SkillStatus:
        """After the first AT_MARK the executor stops with normal levels; verified (above) once stopped with
        AT_MARK. Stopped without it (the stop carried the rig off the prompt's area): judged at the first
        idle evidence read after the standstill (§2.6.3 "UI steps", rd9), then fail. Not a trial: the prompt
        did appear at this pose."""
        if not self.standstill(obs):
            return self.running(f"{self.cur.key}: AT_MARK seen; stopping ({st.state})", **self._extra())
        if self.t_arrive is None:
            self.t_arrive = float(obs.t)
        if not self.idle_since(ctx, obs, self.t_arrive):
            return self.running(f"{self.cur.key}: stopped after AT_MARK; waiting for idle evidence read after "
                                "the stop (HUD)", **self._extra())
        self._hud_verdict(ctx, obs, "mark_lost")
        return self._trial_failed(ctx, obs, f"{self.cur.key}: AT_MARK seen, lost at the stop (idle on "
                                  f"{obs.screen})", "mark_lost", False)

    def _hud_verdict(self, ctx, obs, result: str) -> None:
        """Timing record of a HUD wait (E10 passive fold): arrival -> its verdict at the first idle evidence."""
        self.log(ctx, "timing", key="enter_area.arrival_to_idle", dt=float(obs.t) - float(self.t_arrive),
                 target=self.cur.key, screen=obs.screen, place=obs.place, result=result,
                 what="standstill at the target -> the first idle evidence after it (§2.6.3 UI steps, rd9)")

    def _mark_pass_verified(self, obs) -> tuple[bool, str]:
        """Preconditions of a no-prompt trial at the mark: both reference points observed over the mark, the
        screen read throughout the pass, LIVE, standstill."""
        miss = [b for b in ("tractor", "trailer") if b not in self.crossed]
        if miss:
            return False, f"pass not observed for {', '.join(miss)}"
        if self.ocr_gap:
            return False, "screen not read during the pass"
        return live(obs) and self.standstill(obs), "both reference points passed the mark, screen read"

    def _plan_bound(self, ctx, st, obs) -> None:
        """Timeout = time-to-goal of the first complete plan × (1 + E8), from that plan's time (§2.6.3); the
        plan time is kept for P10 (AreaTimes) and for the attempt's E8 sample."""
        plan = getattr(st, "plan", None)
        if self.first_plan_T is None and plan is not None and bool(getattr(plan, "complete", False)) \
                and bool(getattr(plan, "found", True)) and getattr(plan, "steer", None) is not None:
            self.first_plan_T = len(plan.steer) * float(plan.dt)
            self.t_plan = float(obs.t)
            self.live_plan = self.live_t
            if self.progress == self.cur.key:
                self.progress = f"{self.cur.key}#plan"
            self._arm_e8(ctx, self.first_plan_T)
            self._record_time(ctx, obs)

    def _record_time(self, ctx, obs) -> None:
        if self.which is None:
            return
        if self.which == "deliver":
            self.L.area_times.record("deliver", None, self.first_plan_T, dest=(obs.mission or {}).get("destination"))
        elif self.cur.p10 is not None:
            self.L.area_times.record(self.which, self.cur.p10, self.first_plan_T)

    def _arrived(self, ctx, obs, why) -> SkillStatus:
        if self.t_arrive is None:
            self.t_arrive = float(obs.t)
        if self.cur.verify in ("pump", "mark", "spot"):
            # §2.6.3 "UI steps" (rd9): the prompt is judged at the first idle evidence read after the arrival,
            # not on a duration (verified above when the place facet shows it)
            if not self.idle_since(ctx, obs, self.t_arrive):
                return self.running(f"{self.cur.key}: arrived; waiting for idle evidence read after the arrival "
                                    "(HUD prompt)", **self._extra())
            self._hud_verdict(ctx, obs, "no_hud")
            if self.cur.verify == "mark":
                pre, pw = self._mark_pass_verified(obs)
                return self._trial_failed(ctx, obs, f"{self.cur.key}: pass ended, no AT_MARK at the first idle "
                                          f"evidence after the stop (idle on {obs.screen}; {pw})", "no_hud", pre)
            return self._trial_failed(ctx, obs, f"{self.cur.key}: arrived, no HUD prompt at the first idle "
                                      f"evidence after the arrival (idle on {obs.screen})", "no_hud",
                                      live(obs) and self.standstill(obs))
        return self._trial_failed(ctx, obs, f"{self.cur.key}: executor arrived but {why or 'not verified'}",
                                  "not_" + self.cur.verify, live(obs) and self.standstill(obs))

    def _trial_failed(self, ctx, obs, why, kind, pre) -> SkillStatus:
        self.last_fail = (self.cur.key, kind, pre)
        self.fails.append((self.cur.key, kind, bool(pre), why))
        self._done(ctx)
        if self.next_on_fail and kind != "area_bound":   # rd83: the bound is the visit's: no next target
            self.log(ctx, "trial", target=self.cur.key, failure=kind, preconditions_verified=bool(pre), why=why)
            release_drive(self.drive)          # the failed target's Drive: nothing ticks it again
            self.drive = None
            self.cur = None
            return self.running(f"{why}; next target", **self._extra())
        return self.failed(why, kind, pre, pose=self.cur.key, **self._extra(), **self._bound_data())

    def _exhausted(self, ctx, obs) -> SkillStatus:
        """Every target tried: a no-plan result for the area counts only if every target's trial was a
        verified no-plan proof (each target is a distinct goal, §2.6.3)."""
        pre = bool(self.fails) and all(f[2] and f[1] == "no_plan" for f in self.fails)
        why = "; ".join(f"{k}: {kd}" for k, kd, _, _ in self.fails) or "no goal target"
        return self.failed(f"no plan to any target ({why})", "no_plan", pre, tried=len(self.fails), **self._extra())

    def _done(self, ctx) -> None:
        self._expect(ctx, ())


class EnterArea(AreaSkill):
    """S_ENTER_AREA (§2.3.8 goal tests by GoalSpec.body): SLEEP_AT -> the stop's trigger (body "rig": every
    footprint point inside); REFUEL_AT -> the pump pose (body "tractor"; arg "pump": the station's other
    pumps); DELIVER -> the company mark (spawn 13, a point: a forward pass carrying both reference points
    over it, ended by the first AT_MARK, then the executor's normal stop), then the unload spots (spawn
    2/19/20/25, body "trailer", the spawn's rotation)."""

    name = "enter_area"

    @property
    def which(self):
        g = self.goal
        return "deliver" if g is not None and g.kind == "DELIVER" else "enter"

    def _build(self, ctx, obs, goal) -> None:
        g = goal
        if g is None:
            self._err = ("precondition", "no goal")
            return
        if g.kind == "SLEEP_AT" and isinstance(g.target, StopPlan):
            self.hud = ()
            if not getattr(g.target.target, "whole_rig", True):
                self.log(ctx, "goal", what="rest trigger given with whole_rig False by the trip plan: tested on "
                         "the whole rig (§2.3.8 GoalSpec.body 'rig')", stop=G.stop_key(g.target))
            self.targets = [Target(f"rest:{G.stop_key(g.target)}", rest_goal(g.target.target), "trigger",
                                   p10=g.target.target)]
        elif g.kind == "REFUEL_AT" and isinstance(g.target, StopPlan):
            self.hud = (S.HUD_REFUEL,)
            self.targets = self._pumps(ctx, g.target)
        elif g.kind == "DELIVER":
            self.hud = (S.HUD_DELIVER,)
            self.targets = self._delivery_poses(ctx, g.target)
        else:
            self._err = ("precondition", f"goal {g.kind} has no area to enter")

    def _fail_row(self) -> str:
        """rd83: a rest or fuel spot -> the next candidate (time only); a delivery pose -> the next pose, or at
        the last one S_CANCEL_JOB (the job). The current target is already tried (_begin)."""
        g = self.goal
        if g is not None and g.kind == "DELIVER":
            return ROW_CANCEL if self._left() == 0 else ROW_POSE
        return ROW_NEXT

    def _tried_key(self):
        g = self.goal
        if g is not None and g.kind == "DELIVER" and isinstance(g.target, G.DeliverTarget):
            return ("deliver", g.target.key)          # DELIVER poses: once per session per destination
        if g is not None and g.kind == "REFUEL_AT":
            return ("pump", G.stop_key(g.target))
        return (self.name, _goal_id(g))

    def _pumps(self, ctx, stop: StopPlan) -> list[Target]:
        """rd61 (§2.3.8 "Pump"): one target per pose goal of the station, P10's `tripplan.pump_poses(md, spot,
        i)` (pump i's poses in try order: one, two (one per sense of the spawn axis, "+" first) or none): the
        planned pump's poses first, then the other pumps' in POI order. The planned pump is the one whose
        first pose is the trip plan's fuel target (P10: `pump_poses(md, sp, pump)[0]`); that target is used
        as given (p10=stop.target, the AreaTimes key). Keys pump:<stop>:<i>:<j> (pump i, pose j), tried once
        per stop (_tried_key): each visit (enter_area, then enter_area(pump) after no HUD_REFUEL) takes the
        next untried one, and the verified status reports the pose and the poses left (rd56's rule, as the
        unload spots). Without the map or the station in P10's spot index: the fuel target alone."""
        key = G.stop_key(stop)
        plan = Target(f"pump:{key}:plan", pump_goal(stop.target), "pump", p10=stop.target)
        uid = G.ref_uid(stop.poi.get("prefabUid")) if isinstance(stop.poi, dict) and stop.poi.get("prefabUid") else None
        if ctx.md is None or uid is None:
            return [plan]
        from ...tripplan import pump_poses, spot_index
        sp = next((s for s in spot_index(ctx.md) if s.uid == uid), None)
        if sp is None or sp.pumps is None or not len(sp.pumps):
            return [plan]
        poses = [(i, j, tuple(float(x) for x in ps)) for i in range(len(sp.pumps))
                 for j, ps in enumerate(pump_poses(ctx.md, sp, i))]
        given = tuple(float(x) for x in stop.target.pose) if stop.target.pose is not None else None
        p = next((i for i, j, ps in poses if j == 0 and ps == given), None)
        out = [] if p is not None else [plan]
        for i, j, ps in [q for q in poses if q[0] == p] + [q for q in poses if q[0] != p]:
            if (i, j) == (p, 0):
                out.append(Target(f"pump:{key}:{i}:{j}", pump_goal(stop.target), "pump", p10=stop.target))
            else:
                out.append(Target(f"pump:{key}:{i}:{j}", pump_goal(GoalSpec("pose", pose=ps)), "pump"))
        if p is None:
            self.log(ctx, "goal", what="fuel target is no pump's first pose (tripplan.pump_poses): tried first, "
                     "then every pose of the station", stop=key, pose=given)
        return out

    def _delivery_poses(self, ctx, dest) -> list[Target]:
        if not isinstance(dest, G.DeliverTarget):
            return []
        md = ctx.md
        k = getattr(ctx, "knowledge", None)
        failed = set((k.get("delivery_failures") or {}).keys()) if k is not None else set()
        out = []
        for pf_uid in sorted(dest.item_uids()):
            pf = md.prefabs.get(pf_uid)
            if pf is None:
                continue
            for key, spec, verify in _delivery_targets(md, pf):
                if f"{dest.key}#{key}" in failed:
                    continue
                out.append(Target(key, spec, verify))
        return out

    def _extra(self) -> dict:
        """The untried goal poses left (table POSE_KEYS "poses_left"): the delivery poses (rd56) and the
        station's pump poses (rd61), both finite sets tried once each."""
        if self.goal is not None and self.goal.kind in ("DELIVER", "REFUEL_AT"):
            return {"poses_left": self._left()}
        return {}

    def _reached(self) -> dict:
        """rd56: the goal pose reached (table POSE_KEYS "pose", the target key, as a failure's `pose` and the
        delivery_failures key). The machine hands it to the state entered (PredCtx.arrival): S_DELIVER's rows
        then tell the two directions of one unload spot apart."""
        return {"pose": self.cur.key}

    def _exhausted(self, ctx, obs) -> SkillStatus:
        return self.failed("no untried goal pose of the target", "no_plan", False, **self._extra())



def _delivery_targets(md, pf) -> list[tuple[str, GoalSpec, str]]:
    """The destination prefab's delivery goals (§2.3.8), as (key, GoalSpec, verify), from P2's one loader of
    the spawn file (lanegraph.spawn_points, rd54; position and the file's axis, its sense per type OF39):
      * the company point (spawn type 13, its first row): GoalSpec("mark") at the point; its yaw is the pass
        direction, against the axis (rd54: type 13 arrives facing against it; Calais, memory
        "ets2-delivery-flow"); body unused (both reference points pass over it);
      * the unload spawn points (types 2/19/20/25): GoalSpec("pose", body "trailer") at the point along the
        axis. The sense of these types is unverified and no pose goal uses it (OF39), so each spot is two
        targets, one per sense ("+": along the axis, "-": against it; the order is file order, a tie-break,
        not a claim about the sense); the game's prompt decides (§2.3.8 "the game's prompt decides first")."""
    from ...lanegraph import spawn_points
    out: list[tuple[str, GoalSpec, str]] = []
    marks = spawn_points(md, pf.uid, (COMPANY_POS,))
    if marks:
        m = marks[0]
        out.append((f"mark:{pf.uid:x}", GoalSpec("mark", pose=(float(m.pos[0]), float(m.pos[1]),
                                                                _yaw_of(-np.asarray(m.axis, float)))), "mark"))
    for i, sp in enumerate(spawn_points(md, pf.uid, UNLOAD_KINDS)):
        ax = np.asarray(sp.axis, float)
        for sense, d in (("+", ax), ("-", -ax)):
            spec = with_body(GoalSpec("pose", pose=(float(sp.pos[0]), float(sp.pos[1]), _yaw_of(d))), "trailer")
            out.append((f"spot:{pf.uid:x}:{sp.kind}:{i}:{sense}", spec, "spot"))
    return out


# =====================================================================================================
# leg starts out of an area (§3.4 "Job selection", "The plan, per start", rd29): shared by exit_area and
# P9a's take_job, so a start is ranked and planned one way only, and each plan is made once
# =====================================================================================================

@dataclass(frozen=True)
class LegStart:
    """One start of a leg out of an area (§3.4 "The plan, per start", rd29): a (road gate, truck lane) pair.
    gate: (gate node uid, exit dir, 0.0), plan_route's start state (routing.JobPlace.starts);
    lane: a truck lane leaving the gate (routing.JobPlace.gate_lanes), lanedp's ego_ref;
    j: the lane's index among the gate's lanes (map order);
    pose: (x, z, yaw) of the lane at the gate node, its first centreline point and the heading of its first
          segment (lanegraph.lane_geometry, D): the area-mode target of exit_area;
    ego_s: the lane's s at the gate node, 0 (the route's first item starts there, JobPlace)."""
    gate: tuple
    lane: object
    j: int
    pose: tuple
    ego_s: float = 0.0

    @property
    def key(self) -> str:
        return f"gate:{int(self.gate[0]):x}:{int(self.gate[1])}:{self.j}"


def _lane_pose(lg, ref) -> tuple | None:
    """(x, z, yaw) of a lane at its start: the first centreline point and the heading of the first segment
    of non-zero length (lanegraph.lane_geometry, travel order, D); None when the lane has no such segment."""
    pts = np.asarray(lg.lane_geometry(ref), float)
    for k in range(1, len(pts)):
        d = pts[k] - pts[0]
        n = float(np.linalg.norm(d))
        if n > 0.0:
            return float(pts[0][0]), float(pts[0][1]), _yaw_of(d / n)
    return None


def leg_starts(md, pf) -> list[LegStart]:
    """Every (road gate, truck lane) start of prefab `pf` in map order (§3.4 rd29, "every area exit"): each node
    of pf whose leaving state (node, md._exit_dir) has a truck-usable edge in the routing graph, and every lane
    leaving it on the routing graph's first items: P2's construction of routing.JobPlace (starts, gate_lanes),
    for any area prefab, not only a company item (routing.job_places)."""
    from ... import routing as RT
    from ...lanegraph import lane_graph
    lg = lane_graph(md)
    sg = RT.static_graph(md)
    out: list[LegStart] = []
    for u in pf.nodes:
        n = md.nodes.get(u)
        if n is None:
            continue
        d = md._exit_dir(n, pf.uid)
        if (u, d) not in sg.adj:
            continue
        for j, ref in enumerate(RT._gate_lanes(md, lg, sg, u, d)):
            pose = _lane_pose(lg, ref)
            if pose is not None:
                out.append(LegStart((int(u), int(d), 0.0), ref, j, pose))
    return out


def rank_leg_starts(md, starts, goal_nodes, limits, steer) -> tuple[list[tuple[LegStart, float]], list[LegStart]]:
    """(ranked, unroutable): `starts` in the order exit_area tries them, routing.route_time_cost from the gate
    to `goal_nodes` (P2, least time), stable (map order among equal costs); the lanes of one gate share its
    cost. a_y: the identified a_y,valid band table routing.ay_bands(steer) (rd27). A gate without a node route
    is unroutable: no leg can plan from it (lanedp.plan_route's "no route to the goal")."""
    from ... import routing as RT
    ay = RT.ay_bands(steer)
    cost: dict = {}
    ranked, dead = [], []
    for s in starts:
        g = (s.gate[0], s.gate[1])
        if g not in cost:
            got = RT.route_time_cost(md, [s.gate], set(goal_nodes), limits, ay)
            cost[g] = float(got[1]) if got and got[0] else INF
        if math.isfinite(cost[g]):
            ranked.append((s, cost[g]))
        else:
            dead.append(s)
    ranked.sort(key=lambda e: e[1])
    return ranked, dead


@dataclass(frozen=True)
class EmptyLeg:
    """The leg of a start whose gate node is itself a goal node (the next goal is at the area being left):
    routing's route is that one step, with no map item to plan lanes on (lanedp.plan_route has no lane route
    for it and raises "route without items"). Nothing is driven between the gate and the goal, so nothing on
    the leg can fail: the start's leg plans, length 0 m (§3.4 rd29: exit_area may target it)."""
    gate: tuple
    length: float = 0.0
    failure = None


_START_PLANS: dict = {}            # memo of plan_leg_start (§3.4 "The plans are memoised per start")


def _geom_key(geom) -> tuple | None:
    """The numeric fields of a RigGeometry (or stand-in): the memo key part of the run's geometry."""
    if geom is None:
        return None
    vals = vars(geom) if hasattr(geom, "__dict__") else {}
    return tuple(sorted((k, v) for k, v in vals.items() if isinstance(v, (int, float)) or v is None))


def plan_leg_start(ctx, start: LegStart, goal_nodes, geom=None):
    """The leg of one start (§3.4 "The plan, per start", rd29): one lanedp.plan_route call, starts = [gate],
    ego_ref = the start's lane, ego_s = its s at the gate (0), to `goal_nodes`, with the exclusion loop
    plan_trip uses (P3's lane-aware routing loop, as executor.plan_route calls it), the run's models
    (ctx.models: E4, E3 with its a_y,valid band table) and RigGeometry `geom`. No traffic is known before the
    exit: v_traffic = inf on every lane, so sigma_T, the overtaking threshold, has nothing to act on (inf,
    executor.plan_route's default). Returns the LaneRoute, a LanePlanFailure, None (no node route), or an
    EmptyLeg when the gate node is a goal node (no plan_route call: the route is the gate itself).
    Memoised per (map and its blocked-edge set, start, goal nodes, SpeedLimits state, models, geometry): a
    start planned at job selection is not planned again by exit_area. Blocks for the plan's compute time."""
    from ... import lanedp
    if start.gate[0] in set(goal_nodes):
        return EmptyLeg(tuple(start.gate))
    md, limits, models = ctx.md, ctx.limits, getattr(ctx, "models", None)
    blocked = md.blocked() if callable(getattr(md, "blocked", None)) else ()
    key = (id(md), len(blocked), start.gate[:2], start.lane, frozenset(goal_nodes), id(limits),
           getattr(limits, "version", 0), tuple(id(m) for m in (models or ())), _geom_key(geom))
    hit = _START_PLANS.get(key)
    if hit is not None and hit[0] is md:
        return hit[1]
    try:
        route, _intents = lanedp.plan_route(md, [start.gate], set(goal_nodes), start.lane, float(start.ego_s),
                                            limits, lambda ref, s: INF, INF, GoalSpec("route_end"), geom=geom,
                                            models=models)
    except ValueError as e:
        if str(e) != "no route to the goal":            # lanedp.plan_route's statement: no node route at all
            raise
        route = None
    for k in [k for k in _START_PLANS if k[0] == id(md) and _START_PLANS[k][0] is not md]:
        del _START_PLANS[k]                             # a map object gone: its plans go with it
    _START_PLANS[key] = (md, route)
    return route


def plan_failure(route) -> dict:
    """The record of a start whose leg does not plan (logged; nothing written to knowledge, §3.4)."""
    if route is None:
        return {"why": "no node route to the goal nodes"}
    return {"why": "LanePlanFailure", "failure": dict(route.failure or {}),
            "steps": [list(map(int, st)) for st in (route.steps or [])]}


class ExitArea(AreaSkill):
    """S_EXIT_AREA(yard), every area exit (§3.4 "Job selection" rd29): area mode to the (gate, truck lane)
    starts of the area prefab (leg_starts) from which the next leg plans, in routing.route_time_cost order
    (rank_leg_starts). The starts are walked in that order: a start not yet planned is planned
    (plan_leg_start, one per tick, on PARK_HOLD at a standstill with no Body pulse held: §2.2 "Long ticks",
    "Pulses and replans") before it is targeted, and one whose leg fails is skipped (logged `exit_area.start_rejected`, nothing written to
    knowledge). So the targets are exactly the starts whose leg planned, in route_time_cost order, each one
    trial, and the fall-through on an area-mode failure never ends at a start whose leg was not planned. No
    planned start reached -> failed no_plan (table -> S_TOW); preconditions verified only when every way out
    was tried in area mode and proved no plan (a rejected start was not tried). The next leg: the mission
    goal's nodes (_goal_nodes, as S_PLAN's leg routes to them); without any, no leg can be checked and every
    start is a target in map order (open fact). (turn_around): the nearest lane of the opposite direction."""

    name = "exit_area"
    next_on_fail = True
    which = "exit"

    def _tried_key(self):
        return (self.name, self.arg, self.t0)        # gates: once per visit (each visit re-plans)

    def _build(self, ctx, obs, goal) -> None:
        self.pending: list[LegStart] = []           # ranked starts whose leg is not decided yet
        self.at_goal_starts: set = set()            # rd74: starts whose leg is an EmptyLeg (gate = a goal node)
        self.rejected: list[dict] = []
        self.goal_nodes: frozenset = frozenset()
        self._rank: dict = {}
        self.n_starts: int | None = None            # leg starts of the area (None: no area prefab / turn-around)
        if self.arg == "turn_around":
            self.targets = self._opposite_lane(ctx, obs)
        else:
            self.targets = self._gates(ctx, obs, goal)

    def _gates(self, ctx, obs, goal) -> list[Target]:
        md = ctx.md
        uid = G.place_uid(obs)
        pf = md.prefabs.get(uid) if uid is not None else None
        if pf is None:
            return []
        starts = leg_starts(md, pf)
        self.n_starts = len(starts)
        self.goal_nodes = _goal_nodes(ctx, goal)
        if not self.goal_nodes:
            self.open_fact(ctx, "exit_area.no_next_leg", "the mission goal has no goal nodes on the map: the next "
                           "leg cannot be planned, so every start of the area is a target, in map order "
                           "(§3.4 rd29 checks the next leg)")
            out = []
            for s in starts:
                tg = self._target(s, 0.0, None, ctx)
                if tg.spec.route is None:
                    self._reject(ctx, s, {"why": f"no lane frame for the gate goal ({self._frame_why})"})
                else:
                    out.append(tg)
            return out
        ranked, dead = rank_leg_starts(md, starts, self.goal_nodes, ctx.limits, ctx.models[1])
        for s in dead:
            self._reject(ctx, s, {"why": "no node route from the gate to the goal nodes (route_time_cost)"})
        self.pending = [s for s, _c in ranked]
        self._rank = {s.key: c for s, c in ranked}
        return []

    def _target(self, s: LegStart, rank: float, route=None, ctx=None) -> Target:
        """The gate goal of start s: the lane's pose at the gate (logs, heuristic) and, rd64, the next leg's
        LaneRoute from this start (GoalSpec.route: the goal is road mode's C1 at rest in its lane frame, P4a;
        the verify the same comparison). No LaneRoute (the next leg not planned: no goal nodes; an EmptyLeg,
        whose goal is the gate itself): rd83, P2's frame over the start's lane from its gate node
        (gate_frame_route; no known route to follow: an EmptyLeg's trip plan is a leg of length 0); None when
        P2 cannot build it (`_frame_why`), and the caller rejects the start."""
        self._frame_why = None
        r = route if isinstance(route, LaneRoute) else None
        if r is None and ctx is not None:
            r, self._frame_why = gate_frame_route(self, ctx, s.lane, node=int(s.gate[0]))
        return Target(s.key, GoalSpec("gate", pose=s.pose, route=r), "lane", rank, p10=self.L.last_entered)

    def _reject(self, ctx, s: LegStart, why: dict) -> None:
        rec = dict(why, start=s.key, gate=[int(s.gate[0]), int(s.gate[1])], lane=repr(s.lane))
        self.rejected.append(rec)
        self.log(ctx, "plan", what="exit_area.start_rejected", **rec)

    def _tick(self, ctx, obs: Observation) -> SkillStatus:
        if self.cur is None and self.pending and self._next(ctx) is None:
            return self._check_next(ctx, obs)
        return super()._tick(ctx, obs)

    def _trial_failed(self, ctx, obs, why, kind, pre) -> SkillStatus:
        """As AreaSkill; when a leg check comes next with the rig moving, the failed Drive is aborted (normal
        stop then PARK_HOLD on its following ticks, which _check_next runs), not dropped: the abort comes first,
        so the trial's drop does not free a Drive that is still ticked (freed at the standstill)."""
        if self.drive is not None and self.pending and self._next(ctx) is None and not self.standstill(obs):
            self._abort_drive(ctx)                       # -> L.stopping, ticked below until the standstill
        return super()._trial_failed(ctx, obs, why, kind, pre)

    def _check_next(self, ctx, obs: Observation) -> SkillStatus:
        """Plan the next start in route_time_cost order (one plan this tick): a target if its leg plans. The plan
        blocks for seconds (a lane-aware routing loop), so it runs on PARK_HOLD at a standstill with no Body
        pulse held (§2.2 "Long ticks", "Pulses and replans"): moving, the aborted Drive (else the strongest
        normal brake level, as Stopper) stops the rig; at a standstill PARK_HOLD is commanded through Body."""
        nxt = self.pending[0].key
        if not live(obs):
            return self.running(f"leg check of {nxt}: game {obs.sim}: waiting")
        if not self.standstill(obs):
            self.progress, self._bound = f"leg_check_stop:{nxt}", INF
            drv = self.L.stopping
            if drv is not None:
                drv.tick(obs)                            # executor: incumbent's brake-to-stop tail (C9)
            else:
                v = _speed(obs)
                ctx.bridge.set_axes(throttle=0.0, brake=Stopper(self).brake_input(ctx, v or 0.0, _gear(obs)))
            return self.running(f"leg check of {nxt}: stopping first (it blocks: §2.2 long ticks on PARK_HOLD)")
        release_drive(self.L.stopping)                   # at the standstill: nothing ticks the aborted Drive again
        self.L.stopping = None
        if not G.parking_brake(obs):
            body = getattr(ctx, "body", None)
            cmd = observed_cmd(obs, parking_brake=True)
            if body is None:
                self.open_fact(ctx, "no_body", "ctx.body is missing: PARK_HOLD cannot be commanded")
            elif cmd is not None:
                body.update(float(obs.t), cmd)
            if self.progress != f"leg_check_park:{nxt}":
                self.progress, self._bound = f"leg_check_park:{nxt}", DriveLeg._park_bound(self, ctx)
            return self.running(f"leg check of {nxt}: PARK_HOLD first (§2.2 long ticks on PARK_HOLD)")
        body = getattr(ctx, "body", None)
        held = list(body.held()) if body is not None and callable(getattr(body, "held", None)) else []
        if held:
            return self.running(f"leg check of {nxt}: waiting for the release of the held pulse(s) "
                                f"{', '.join(map(str, held))} (§2.2: no blocking call while one is held)")
        self._bound = INF
        s = self.pending.pop(0)
        self.progress = f"leg_check:{s.key}"
        geom = self.L.ego(ctx).geom
        gate = getattr(ctx, "run_blocking", None)       # rd44: the leg check blocks (P12's gate; direct without it)

        def leg_and_trip():
            """rd85 "Margins before a trip plan": the leg check and, in the same gated call, P10's trip plan of
            this start's leg (route plus stops, no lane DP), whose terms the exit's mission bound reads."""
            r = plan_leg_start(ctx, s, self.goal_nodes, geom)
            if r is None or isinstance(r, LanePlanFailure):
                return r, None
            tg = self._target(s, self._rank[s.key], r, ctx)
            if tg.spec.route is None:
                return r, tg                             # no lane frame: rejected below, no trip plan for it
            self._plan_start(ctx, obs, s, r, tg)
            return r, tg
        route, tg = gate(leg_and_trip) if callable(gate) else leg_and_trip()
        if route is None or isinstance(route, LanePlanFailure):
            self._reject(ctx, s, plan_failure(route))
            return self.running(f"{s.key}: next leg does not plan ({self.rejected[-1]['why']}); "
                                f"{len(self.pending)} start(s) left to check")
        if tg.spec.route is None:
            self._reject(ctx, s, {"why": f"no lane frame for the gate goal ({self._frame_why})"})
            return self.running(f"{s.key}: no lane frame for its gate goal; {len(self.pending)} start(s) left")
        self.targets.append(tg)
        if isinstance(route, EmptyLeg):
            self.at_goal_starts.add(s.key)
        self.log(ctx, "plan", what="exit_area.start_planned", start=s.key, length_m=float(route.length),
                 at_goal=isinstance(route, EmptyLeg))
        return self.running(f"{s.key}: next leg plans ({route.length:.0f} m)")

    def _plan_start(self, ctx, obs: Observation, s: LegStart, route, tg: Target) -> None:
        """rd85: P10's TripPlanner.plan_start for start s (its leg `route` from plan_leg_start, the exit goal and
        the rig's pose now), inside the leg check's gated call. The plan's s frame is that route from the gate
        (s = 0 at the start): the Ledger's plan pose and job route are set to it, so the margins before the
        exit's first slice read s = 0 and S_PLAN keeps the plan when the exit ends at s (Ledger.exit_start)."""
        trip = getattr(ctx, "trip", None)
        fn = getattr(trip, "plan_start", None)
        if not callable(fn):
            self.open_fact(ctx, "rd85.plan_start", "no TripPlanner.plan_start: no trip plan before the exit, the "
                           "exit's mission bound has no margin (unbounded \"plan\")")
            return
        attach_trip(self, ctx, trip)
        t0 = float(ctx.clock.now())
        stops = list(fn(ctx.md, obs, s, route, exit_goal=tg.spec, exit_pose=_pose(obs)) or [])
        L = self.L
        L.trip_key, L.moved = None, False                # S_PLAN: kept by planned_start, not by the job key
        L.plan_pose = tuple(map(float, s.pose))
        L.plan_job = route if isinstance(route, LaneRoute) else None
        L.s_trip = None
        L.dropped = set()                                # §3.4: candidates are dropped "from that plan"
        self.log(ctx, "plan", what="trip planned at the start", start=s.key, stops=len(stops),
                 planned_start=getattr(trip, "planned_start", None), seconds=float(ctx.clock.now()) - t0,
                 why="rd85: the trip plan of this start's leg before the area search toward it")

    def _completed(self, ctx, obs) -> None:
        super()._completed(ctx, obs)
        cur = getattr(self, "cur", None)
        self.L.exit_start = None if cur is None else cur.key     # rd85: S_PLAN keeps this start's plan

    def _reached(self) -> dict:
        """rd74 (§3.4 "A start that is already a goal node"): verified at a start whose leg is an EmptyLeg (its
        gate node is a goal node of the next leg), the status carries data["at_goal"] = True (table status
        key): the next state is S_ENTER_AREA, not S_PLAN (whose executor.plan_route would route from the far
        node of the rig's item past the gate and back to the goal node behind the rig)."""
        cur = getattr(self, "cur", None)
        return {"at_goal": True} if cur is not None and cur.key in getattr(self, "at_goal_starts", ()) else {}

    def _exhausted(self, ctx, obs) -> SkillStatus:
        st = super()._exhausted(ctx, obs)
        if self.n_starts is not None:
            st.data["starts"] = self.n_starts               # 0: no truck lane leaves the area in P2's graph
            if self.n_starts == 0:
                st.why = (f"{st.why}; the area has no (gate, truck lane) start: no truck-usable lane leaves it in "
                          "the routing graph (leg_starts, P2)")
        if self.rejected:
            st.data["preconditions_verified"] = False     # a start was never tried in area mode
            st.data["rejected"] = list(self.rejected)
            st.why = f"{st.why}; {len(self.rejected)} start(s) whose next leg does not plan"
        return st

    def _opposite_lane(self, ctx, obs) -> list[Target]:
        p = _pose(obs)
        if p is None:
            return []
        c = [e for e in _lane_cands(self.L.world(ctx).book, p) if math.cos(e[3]) < 0.0]   # opposite direction
        if not c:
            return []
        g, s0, d, he, q, h = min(c, key=lambda e: e[2])
        r, why = gate_frame_route(self, ctx, g, s=s0, route=_trip_route(self.L))   # rd83: the lane's frame
        if r is None:
            self.log(ctx, "plan", what="exit_area.turn_around_no_frame", lane=repr(getattr(g, "ref", g)), why=why)
            return []
        return [Target(f"lane:{g.key}", GoalSpec("gate", pose=(float(q[0]), float(q[1]), float(h)), route=r),
                       "lane")]


def _layby_node(md, poi: dict | None) -> int | None:
    """The node a lay-by leg routes to (DriveSkill._leg): the end node of the lay-by's associated road in its
    direction (tripplan.layby_index, matched by knowledge.rest_key); None without a road association."""
    from ...knowledge import rest_key
    from ...tripplan import layby_index
    key = rest_key(poi) if poi else None
    lb = next((b for b in layby_index(md) if key is not None and rest_key(b.poi) == key), None)
    if lb is None or lb.assoc[0] != "road":
        return None
    r = md.roads[lb.assoc[1]]
    return r.b if lb.assoc[2] else r.a


def _goal_nodes(ctx, goal: Goal | None) -> frozenset:
    """Graph nodes of the mission goal, the ones S_PLAN's leg routes to (DriveSkill._leg): the destination's
    company nodes, a stop prefab's entries, a lay-by's road end node; empty if none."""
    from ... import navigate as nv
    if goal is None:
        return frozenset()
    if goal.kind == "DELIVER" and isinstance(goal.target, G.DeliverTarget) and goal.target.items:
        return frozenset(nv.company_goal_nodes(ctx.md, goal.target.items))
    if isinstance(goal.target, StopPlan) and isinstance(goal.target.poi, dict) and goal.target.poi.get("prefabUid"):
        from ...tripplan import spot_index
        uid = G.ref_uid(goal.target.poi["prefabUid"])
        sp = next((s for s in spot_index(ctx.md) if s.uid == uid), None)
        return frozenset(n for n, _ in sp.entries) if sp is not None else frozenset()
    if isinstance(goal.target, StopPlan) and isinstance(goal.target.poi, dict) and goal.target.poi:
        node = _layby_node(ctx.md, goal.target.poi)
        return frozenset({node}) if node is not None else frozenset()
    return frozenset()


class Recover(AreaSkill):
    """S_RECOVER(why): normal stop with PARK_HOLD (Stopper), the contact record (collision), then area mode
    back to the nearest lane in the rig's forward half-plane; verified ON_LANE aligned at a standstill.
    plan_timeout: once stopped and ON_LANE aligned, nothing to drive."""

    name = "recover"
    next_on_fail = True

    def _tried_key(self):
        return (self.name, self.arg, self.t0)

    def _build(self, ctx, obs, goal) -> None:
        self.stopper = Stopper(self)
        self.stage = "stop"
        self.contact_logged = False
        self.progress = "stop"

    def timeout(self, ctx) -> float:
        if self.stage == "stop":
            return self.stopper.bound(ctx)
        if self.stage == "hazard_off":
            return toggle_bound(self, ctx, HZ, "off")
        return super().timeout(ctx)

    def _tick(self, ctx, obs: Observation) -> SkillStatus:
        if not live(obs):
            return self.running(f"game {obs.sim}: waiting")
        if self.stage == "stop":
            ph = self.stopper.step(ctx, obs)
            self.progress = f"stop:{ph}"
            if self.arg == "collision" and not self.contact_logged:
                self._contact(ctx, obs)
            if ph != "held":
                return self.running(f"stopping ({ph})")
            self.stage = "hazard_off"
        if self.stage == "hazard_off":
            # §3.7 "Hazard": off in every state in which the executor drives; observed off before the move-off
            # (and before handing a stopped rig to the driving states)
            if hazard_seen(obs):
                self.progress = "hazard_off"
                cmd = observed_cmd(obs, parking_brake=True, hazard=False)
                body = getattr(ctx, "body", None)
                if body is None:
                    self.open_fact(ctx, "no_body", "ctx.body is missing: the hazard lights cannot be switched")
                elif cmd is not None:
                    body.update(float(obs.t), cmd)
                return self.running("held; hazard lights off before the move-off (§3.7)")
            self.stage = "lane"
            if self.arg == "plan_timeout" or self.arg == "stuck":
                ok, why = self.aligned(ctx, obs)
                if ok:
                    return self.verified(f"stopped and on the lane: {why}")
            self.targets = self._back_to_lane(ctx, obs)
            if not self.targets:
                return self.failed("no lane near the rig to return to", "no_plan", live(obs) and self.standstill(obs))
        return super()._tick(ctx, obs)

    def _contact(self, ctx, obs) -> None:
        """Collision: the telemetry crash fine carries no contact point, so no yard_obstacles disc can be
        placed (OPEN FACT); the event records the rig pose and place as evidence."""
        self.contact_logged = True
        self.log(ctx, "contact", t=obs.t, pose=_pose(obs), place=obs.place, events=_events(obs))
        self.open_fact(ctx, "contact_location", "crash fine has no contact position: yard_obstacles not written")

    def _back_to_lane(self, ctx, obs) -> list[Target]:
        p = _pose(obs)
        if p is None:
            return []
        got = _lane_under(self.L.world(ctx).book, p)
        if got is None:
            return []
        g, s0, he, q, h = got
        r, why = gate_frame_route(self, ctx, g, s=s0, route=_trip_route(self.L))   # rd83: the lane's frame
        if r is None:
            self.log(ctx, "plan", what="recover.no_frame", lane=repr(getattr(g, "ref", g)), why=why)
            return []
        return [Target(f"lane:{g.key}", GoalSpec("gate", pose=(float(q[0]), float(q[1]), float(h)), route=r),
                       "lane")]


# =====================================================================================================
# safe_stop (S_SAFE_STOP)
# =====================================================================================================

class SafeStop(DriveSkill):
    """§2.6.3 S_SAFE_STOP. Verified (here; the table re-checks): not RUNNING; or PAUSED with the rig held by
    the parking brake at an E5 standstill; or, with a latched parkingbrake fault, PAUSED at v = 0."""

    name = "safe_stop"

    def _on_start(self, ctx, obs, goal) -> None:
        self.stopper = Stopper(self)
        self.paused_sent = False
        self.released = False
        self.t_pause: float | None = None         # clock time the pause input was released
        self.trial: dict | None = None            # {step, screen, t}: the pause input (§2.6.3 UI steps rule 1)
        self.trial_on: tuple | None = None        # (process, sim, screen class) it was sent on (screen A)
        self.progress = "brake"

    def timeout(self, ctx) -> float:
        if self.progress in ("pause_idle", "pause"):
            # §2.6.3 "UI steps" (rd9): the pause input waits for idle evidence and is judged at the first idle
            # evidence after it, not on a duration ("ui.step" is never a bound, table NEVER_BOUND)
            return INF
        return self.stopper.bound(ctx)

    def _tick(self, ctx, obs: Observation) -> SkillStatus:
        if obs.process != "RUNNING":
            self._release(ctx)
            return self.verified(f"game {obs.process}: nothing to stop")
        pb_fault = any(getattr(f, "name", None) == PB for f in (obs.body_faults or ()))
        if obs.sim != "LIVE":
            if self.paused_sent and obs.sim == "PAUSED":
                return self._paused(ctx, obs, pb_fault)
            if obs.sim == "PAUSED" and self.standstill(obs) and (pb_fault or G.parking_brake(obs)):
                return self.verified("already PAUSED, stopped" + (" (parking brake fault)" if pb_fault else ", held"))
            self._release(ctx)
            return self.failed(f"game {obs.sim} before the stop completed: inputs released", "paused")
        if self.paused_sent:
            return self._judge_pause(ctx, obs)
        ph = self.stopper.step(ctx, obs, use_parking=not pb_fault)
        if ph not in ("held", "released"):
            self.progress = ph
            return self.running(f"stopping ({ph})")
        # held (or released with a parkingbrake fault): release_all, then the pause toggle (single trial)
        self._release(ctx)
        return self._pause(ctx, obs)

    def _release(self, ctx) -> None:
        if self.released:
            return
        self.released = True
        body = getattr(ctx, "body", None)
        try:
            if body is not None:
                body.release_all()
            ctx.bridge.release_all()
        except Exception as e:
            self.log(ctx, "error", why=f"release_all failed: {e!r}")

    def _pause(self, ctx, obs) -> SkillStatus:
        """The pause input (Esc), one counted UI trial (§2.6.3 "UI steps" rule 1): sent only on idle evidence
        (OCR runs while LIVE on the PAUSE_EXPECT request), reported as data["trial"] and to the estimator
        (input_released)."""
        from ..screens import NotFocused
        scr = getattr(ctx, "screen", None)
        if scr is None:
            self.open_fact(ctx, "no_screen", "ctx.screen missing: the pause toggle cannot be sent")
            return self.running("held; no screen to pause")
        self._expect(ctx, PAUSE_EXPECT)
        self.progress = "pause_idle"
        if obs.screen == S.SETTINGS:
            return self.running("held; settings pages open: no input (F-HANDS)")
        if not self.idle_since(ctx, obs, None):
            return self.running(f"held; no pause input before idle evidence (screen {obs.screen}, §2.6.3 UI "
                                "steps rule 1)")
        if not scr.focused():
            return self.running("held; the game is not in the foreground: no pause input (focus guard)")
        try:
            scr.key("esc")
        except NotFocused as e:
            return self.running(f"held; pause not sent, focus guard: {e}")
        t = float(ctx.clock.now())
        e = self.est(ctx)
        f = getattr(e, "input_released", None) if e is not None else None
        if callable(f):
            f(t)                                  # P7: the evidence for the verdict starts after this input
        self.paused_sent = True
        self.progress = "pause"
        self.t_pause = t
        self.trial = {"step": PAUSE_STEP, "screen": obs.screen, "t": t}
        self.trial_on = (obs.process, obs.sim, TBL.screen_class(obs.screen))
        self.log(ctx, "input", step=PAUSE_STEP, what="key esc", screen=obs.screen, sim=obs.sim)
        return self.running("held; pause toggle sent", trial=dict(self.trial))

    def _judge_pause(self, ctx, obs) -> SkillStatus:
        """LIVE after the pause input (PAUSED is handled before): rule 3 at the first idle evidence after it.
        Still LIVE there: the input had no effect, a failed single trial (data["no_effect"]); the rig stays
        held, the inputs released (S_SAFE_STOP failed -> END)."""
        if not self.idle_since(ctx, obs, self.t_pause):
            return self.running("pause sent; awaiting its effect (no idle evidence after it yet)",
                                trial=dict(self.trial))
        same = (obs.process, obs.sim, TBL.screen_class(obs.screen)) == self.trial_on
        ne = {**self.trial, "why": (f"idle on {obs.screen} since the input, still LIVE" if same else
                                    f"idle on {obs.screen}, still LIVE: not the pause")}
        self.log(ctx, "timing", key="ui.input_to_idle", dt=float(obs.t) - self.t_pause, step=PAUSE_STEP,
                 screen=self.trial["screen"], now=obs.screen, sim=obs.sim, result="no_effect",
                 what="UI input -> its verdict: the first idle evidence after it (§2.6.3 UI steps rule 3)")
        self._expect(ctx, ())
        return self.failed(f"pause input had no effect: {ne['why']}", "no_effect", True,
                           trial=dict(self.trial), no_effect=ne)

    def _paused(self, ctx, obs, pb_fault: bool) -> SkillStatus:
        if pb_fault:
            if self.standstill(obs):
                return self.verified("PAUSED at v = 0 (parkingbrake fault latched)", standstill=True)
            return self.failed("PAUSED but not at a standstill", "precondition")
        if self.standstill(obs) and G.parking_brake(obs):
            self._expect(ctx, ())
            return self.verified("PAUSED, parking brake on, E5 standstill confirmed", standstill=True)
        return self.failed("PAUSED but not held at a standstill", "precondition")

    def abort(self, ctx) -> None:
        # not preemptible; on END the inputs are released here (never a brake held at a standstill)
        self._release(ctx)
        if getattr(getattr(self, "stopper", None), "t_hud", None) is not None or getattr(self, "progress", "") \
                in ("pause_idle", "pause"):
            self._expect(ctx, ())                 # a pending HUD request of the hazard decision, or PAUSE_EXPECT


# =====================================================================================================
# ident_live (S_IDENT)
# =====================================================================================================

class IdentLive(DriveSkill):
    """§5 live experiments from S_IDENT only. Refuses (failed "not_enabled") unless the factory got the
    experiment name (`ident=`, from `--ident <E>`) and the goal state is LIVE. `experiments` maps the name to
    a factory(ctx) of an object with start(ctx, obs), tick(ctx, obs) -> (state, why, file), duration(ctx)
    and abort(ctx). General safety rules (§5): abort on a fine, damage or a wheel lift."""

    name = "ident_live"

    def _on_start(self, ctx, obs, goal) -> None:
        self.exp = None
        self.wear0 = _wear(obs)
        name = self.L.ident
        if not name:
            self._err = ("not_enabled", "live identification not enabled for this mission (no --ident)")
            return
        fac = self.L.experiments.get(name)
        if fac is None:
            self.open_fact(ctx, f"ident.{name}", f"no live experiment implementation registered for {name}")
            self._err = ("no_experiment", f"experiment {name} has no implementation in the mission")
            return
        self.exp = fac(ctx)
        self.exp.start(ctx, obs)
        self._bound = float(self.exp.duration(ctx))

    def _tick(self, ctx, obs: Observation) -> SkillStatus:
        why = self._unsafe(ctx, obs)
        if why is not None:
            self._abort_exp(ctx)
            return self.failed(f"experiment aborted: {why}", "abort")
        if not live(obs):
            return self.running(f"game {obs.sim}: experiment waits")
        state, why, path = self.exp.tick(ctx, obs)
        if state == "done":
            if path and os.path.exists(path):
                return self.verified(f"experiment file written: {path}", file=path)
            return self.failed(f"experiment reported done but {path!r} does not exist", "no_file")
        if state == "abort":
            return self.failed(f"experiment aborted: {why}", "abort")
        return self.running(why)

    def _unsafe(self, ctx, obs) -> str | None:
        if any(n.startswith("player.fined") for n in _events(obs)):
            return "fine"
        w = _wear(obs)
        if self.wear0 is not None and w is not None and w > self.wear0:
            return f"damage {self.wear0:.6f} -> {w:.6f}"
        tel = ctx.bridge.read()                       # an exception here is a software fault, not "no lift"
        n = int(getattr(tel, "wheel_count", 0) or 0)
        wog = getattr(tel, "wheel_on_ground", None)
        if wog is not None and n and not all(int(wog[i]) for i in range(n)):
            return "wheel lift (wheel_on_ground)"
        return None

    def _abort_exp(self, ctx) -> None:
        if self.exp is not None:
            try:
                self.exp.abort(ctx)
            except Exception as e:
                self.log(ctx, "error", why=f"experiment abort raised {e!r}")

    def abort(self, ctx) -> None:
        self._abort_exp(ctx)
        super().abort(ctx)


def _wear(obs: Observation) -> float | None:
    v = obs.vehicle or {}
    vals = [num(v.get(k)) for k in ("wear_truck", "wear_trailer", "cargo_damage")]
    vals = [x for x in vals if x is not None]
    if vals:
        return float(sum(vals))
    return num(v.get("wear"))


# =====================================================================================================
# factory
# =====================================================================================================

def make_drive_skills(estimator=None, *, ident: str | None = None, experiments: dict | None = None,
                      drive_factory=None) -> dict:
    """Every P9b skill by table name, sharing one ledger (leg route, single-trial records, models).

    estimator      the P7 StateEstimator (expect_screen for HUD prompts, place_info for the lane heading);
    ident          the experiment explicitly enabled for this mission (`--ident <E>`); None refuses S_IDENT;
    experiments    {name: factory(ctx)} live experiment implementations for ident_live;
    drive_factory  tests: callable(ctx, DriveTask) -> Drive (default executor.Drive)."""
    L = Ledger(estimator=estimator, drive_factory=drive_factory, ident=ident, experiments=dict(experiments or {}))
    out = {
        "plan_trip": PlanTrip(L),
        "drive_leg": DriveLeg(L),
        "enter_area": EnterArea(L),
        "enter_area(pump)": EnterArea(L, "enter_area", "pump"),
        "exit_area": ExitArea(L, "exit_area", "yard"),
        "exit_area(yard)": ExitArea(L, "exit_area", "yard"),
        "exit_area(turn_around)": ExitArea(L, "exit_area", "turn_around"),
        "recover": Recover(L, "recover", "stuck"),
        "safe_stop": SafeStop(L),
        "safe_stop(body_fault)": SafeStop(L, "safe_stop", "body_fault"),
        "ident_live": IdentLive(L),
    }
    for a in ("collision", "offroad", "stuck", "plan_timeout"):
        out[f"recover({a})"] = Recover(L, "recover", a)
    return out
