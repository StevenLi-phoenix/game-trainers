"""Mission state machine (docs/architecture.md §2.6.3, §3.8; package P8).

``MissionMachine.step(obs)`` runs once per tick (§2.2). Each tick, in this order:

1. every discrete facet change, fine and gameplay event is logged (``obs_change`` / ``fine``);
2. the mission goal is computed (``goals.mission_goal``, §2.6.2);
3. the global preemptions (``table`` rows with ``src == "*"``) are evaluated in table order; the first
   that holds fires, unless the machine is already in that state (any argument);
4. the active skill ticks (``Skill.tick``: non-blocking, one step);
5. the state's ``predicate`` rows are evaluated;
6. a ``verified`` status fires the first ``verified`` row whose predicate holds ON THE OBSERVATION.
   A skill that reports verified while no row's predicate holds has not been verified: the machine
   turns it into a failure of kind ``unverified`` (no knowledge is written for it);
7. a ``failed`` status fires the first matching ``failed`` row;
8. otherwise the timeout is checked (``table.TimeoutSpec``); on expiry the skill is aborted and the
   first matching ``timeout`` row fires. A skill-timed state whose skill reports ``data["unheld"]`` (rd57:
   the E8 timeouts count only unheld time, counted by the skill) is timed by that count, not by the time
   since the mark. In a state whose timeout is a check (``TimeoutSpec.check``, the E8 states, rd63) an
   expiry with no matching row (no fault class reported) is no verdict: no row fires, an error is logged.

A row whose destination is ``SELECT`` re-derives the state from the observation and the (re-computed)
goal with the ``SELECT`` rows; ``END`` finishes the machine. Knowledge writes and effects attached to a
row (``table.LEARN``, ``table.EFFECTS``) are applied when it fires, before the selection, and every
knowledge record cites the event-log id of the transition that justified it (§2.6.4).

The machine contains no sequencing of its own: every decision is a table row (§2.6.3). What it adds
is bookkeeping: entry observation and goal, events since entry, progress marks, timing records.

Robustness for unattended runs: a software fault is not an observation about the world, so it never
selects a manoeuvre. A skill whose start / tick raises or returns no SkillStatus, a state with no skill
registered, and a table predicate that raises all become a failure of kind ``table.SOFTWARE_FAULT``
(``cause`` exception / bad_status / no_skill / predicate, the traceback in the error record and in the
status); every state's first failed row takes it to ``S_SAFE_STOP(software_fault)`` with the skill
aborted (in S_SAFE_STOP itself the run ends). A skill that catches an exception of its own code may
report the same kind; it must never report it for an observation. A knowledge write that is refused is logged and the run
goes on.

No progress (§2.6.3 single verified trials, ``table.G_``): every guarded failure row records where it
fired (``note:<key>``: the goal identity, the rig footprint the skill reported in ``data["footprint"]``,
the map region of the place facet, or the last known region while OFF_ROAD, and the goal pose tried:
the skill's ``pose``, else the one of the verified status whose row entered the state directly, rd56).
``repeat_level(key, obs, goal, status)`` is ``AGAIN`` when that row is about to fire again under the
same goal at the same place (``goals.same_place``), ``AGAIN_ESCALATED`` when its escalation already ran
there; the table's guard rows read it. A goal-completing row (``progress``) clears the record. Every repeat is logged as an
``error`` record citing the first occurrence's event-log id.

Body faults (§2.6.3, §3.7): the body-fault preemption enters ``S_BODY_FAULT(<toggle>)`` for the
oldest fault in ``obs.body_faults`` not yet decided (``decided_faults``, keyed by toggle name and
``t_hold``). The fault is the state's subject (``subject``). The row that leaves the state carries the
``fault_decided`` effect, so a fault is decided once: a verified fault stays latched and never
preempts again. A decided fault that has left ``body_faults`` (cleared) is forgotten. The skill
``body_fault`` is built in (``BodyFaultSkill``) because no P9 package lists it and ``Body.clear`` is
the mission's call (§3.7); a ``skills["body_fault"]`` passed in replaces it.

Timing (§5 E10 passive collection): every progress mark of a UI-timed state emits a ``timing`` record
``step:<state>`` and every verified visit end ``state:<state>``; for UI-timed states the machine folds
them into the ``ui_timing`` knowledge (``max_s`` = maximum observed, ``n``, ``samples_s``). A key,
seeded or learned, is a bound only once its maximum is the distribution-free 95 %/95 % upper tolerance
bound, n >= 59 (the §2.7 E8 rule, Wilks); below that it is a record, not a bound (logged once with its
confidence 1 - 0.95^n), and ``ui.step``, which pools different steps, is never one (rd9). The record is
kept and goes on folding.
A window maximum over situations that can be told apart is a 95/95 bound for none of them (a cold game
load and a resume from the paused desktop are both S_BOOT visits), so a learned key carries the
observable situation of its sample: ``state:<S>@<entry>`` with the entry condition (``situation``: the
process; while RUNNING also the sim and the classified screen), ``step:<S>@<screen>|<input>`` with the
interval's start (the last classified screen and the input sent at the mark that opened it). The bare
``state:<S>`` / ``step:<S>`` records of earlier runs mix situations: they are kept and never read.

UI steps (§2.6.3 "UI steps", rd9): a step ends on idle evidence, not on a duration. The UI skills
report their trials on a running status: ``data["trial"]`` (an input sent on an idle screen, its effect
pending) and ``data["no_effect"]`` (idle on the same screen since the input: the counted trial failed).
The machine checks both on the observation (``Observation.screen_idle``, P7; True idle, False busy,
None no decision yet): a trial on an observation that is not idle is a software fault (cause
``input_on_busy_screen``, or ``input_without_idle_evidence`` with no decision); a no_effect verdict on
an idle observation fires the state's timeout row (on a busy one or with no decision it is no verdict
yet); an observation without the field at all is taken as reported (open fact once). A verdict fires the
state's timeout row (states with ``StateSpec.idle_ends``; S_BOOT's timeout is the backstop only) before
any duration is looked at. While the screen is busy the step waits; at n >= 59 the situation's maximum
is the backstop. After a no_effect verdict, a screen that changes without a new input is logged as an
OF28 (a) counter-example (``open_fact``).
``activate`` at a LIVE HUD prompt (rd15, ``StateSpec.live_activate``: S_SLEEP, S_DELIVER) is the
exception: rule 3 does not judge it. The skill judges it by the window of ``step:<S>@<prompt>|activate``
(from the applied press; it folds every arrival and fails ``no_dialog`` at the window's end, only at
n >= 59; below that it waits and logs ``open_fact`` once). The machine fires no row on the skill's
no_effect on the prompt (logged as an error once), reads no duration backstop while the activate is
pending (its time does not count toward the backstop afterwards), folds nothing for it, and treats a
``no_dialog`` before the trial's t + the key's maximum, or with no window (n < 59), as a software fault
(cause ``verdict_before_window``). The attended first-sleep series (the skill reports ``series_left``)
runs from the visit's first dialog to the final one: no backstop is read while it runs, and it is cut
from the backstop's elapsed time and from the visit's ``state:`` sample (only the normal flow counts).

Provenance (U1): no numeric constants. Timeouts: ``ui_timing`` knowledge (§4.2, E10, M) or the
skill's ``timeout`` (§4.2 rows, M/I/R); an unmeasured bound is logged as ``open_fact`` and the state
then has no timeout until it is measured.
"""
from __future__ import annotations

import math
import traceback
from typing import Any

from ..contracts import Goal, Observation, SkillStatus, Transition
from ..eventlog import jsonable, obs_changes
from . import goals as G
from . import table as T

INF = float("inf")
NO_FACET = "no_facet"   # P: _idle_facet of an observation without the screen_idle field (not None: no decision)


# §2.7 E8 rule (decision), applied to every learned ui_timing key: the maximum of n samples
# covers TOL_COVER of the distribution with confidence 1 - TOL_COVER**n (Wilks 1941).
TOL_COVER = 0.95        # R: §4.2 row "ETA and its error bound": the 95/95 bound's coverage (§2.7)
TOL_CONF = 0.95         # R: §4.2 row "ETA and its error bound": the 95/95 bound's confidence (§2.7)
N_TOL = math.ceil(math.log(1 - TOL_CONF) / math.log(TOL_COVER))  # R: §2.7: n >= ln 0.05 / ln 0.95 = 58.4
LEARNED_PREFIXES = ("step:", "state:")  # P: the keys this machine folds live (_timing)


class _PredicateFault(Exception):
    """A table predicate raised: a software fault (handled in ``step``)."""

    def __init__(self, why: str, tb: str) -> None:
        super().__init__(why)
        self.why, self.tb = why, tb


def _software_status(why: str, cause: str, tb: str | None = None) -> SkillStatus:
    data = {"kind": T.SOFTWARE_FAULT, "cause": cause, "preconditions_verified": False}
    if tb is not None:
        data["traceback"] = tb
    return SkillStatus("failed", why, data)


def situation(obs: Observation) -> str:
    """The observable entry condition of a visit (§2.6.1 process / sim / screen facets): the process; while
    RUNNING also the sim and the classified screen ("-" when no signature matched or none was read)."""
    if obs.process != T.RUNNING:
        return str(obs.process)
    sc = obs.screen if obs.screen not in T.UNCLASSIFIED_SCREENS else "-"
    return f"{obs.process}/{obs.sim}/{sc}"


def _scalar_summary(d: dict | None) -> dict:
    """Status data for the log: scalars as they are, anything else by its type name (a LaneRoute or a
    Plan in the data is not dumped into every record)."""
    out = {}
    for k, v in (d or {}).items():
        if v is None or isinstance(v, (bool, int, float, str)):
            out[str(k)] = v
        else:
            out[str(k)] = f"<{type(v).__name__}>"
    return out


def _progress_key(p) -> Any:
    """A skill's progress value as a set key (a value counts once per visit: §2.6.3 positive evidence)."""
    try:
        hash(p)
        return p
    except TypeError:
        return repr(p)


def _trial_id(tr: dict):
    """A trial report's identity (step, screen, t): one input."""
    return tuple(_progress_key(tr.get(k)) for k in ("step", "screen", "t"))


def facets(obs: Observation) -> dict:
    """The observation values recorded with transitions and as knowledge evidence."""
    return {
        "t": obs.t, "process": obs.process, "sim": obs.sim, "screen": obs.screen,
        "screen_idle": getattr(obs, "screen_idle", None), "place": obs.place, "place_ref": jsonable(obs.place_ref), "rig_in_trigger": bool(obs.rig_in_trigger),
        "stop_requested": bool(obs.stop_requested),
        "speed": G.speed(obs), "standstill": G.standstill(obs), "parking_brake": G.parking_brake(obs),
        "engine": G.vval(obs, "engine"), "job_active": G.job_active(obs),
        "rest_left": G.mval(obs, "rest_left", "rest_stop"), "fuel": G.mval(obs, "fuel"),
        "events": [n for n, _ in (obs.events or ())],
        "body_faults": [[getattr(f, "name", None), getattr(f, "preconditions_ok", None)]
                        for f in (getattr(obs, "body_faults", None) or ())],
    }


def _goal_repr(g: Goal | None):
    return None if g is None else {"kind": g.kind, "id": jsonable(T.goal_ident(g))}


class MissionMachine:
    """`contracts.MissionMachine` (§3.8).

    ``MissionMachine(ctx, table, skills)``; keyword extras: ``states`` (default ``table.STATES``),
    ``ident`` (the ``--ident <E>`` experiment name: S_IDENT is selected once the game is LIVE) and
    ``initial`` (default ``S_BOOT``, the §2.2 start from any process state).

    ``skills`` maps skill names (§2.6.3 skill column, ``table.STATES[s].skill``) to `Skill` objects.
    A state with an argument looks up ``"<skill>(<arg>)"`` first, then ``"<skill>"``, then the
    ``table.SKILL_ALIASES`` names, so a P9 package may register one generic skill or one per argument.
    """

    def __init__(self, ctx, table: list[Transition] | None = None, skills: dict | None = None, *,
                 states: dict | None = None, ident: str | None = None, initial: str = "S_BOOT") -> None:
        self.ctx = ctx
        self.table: list[Transition] = list(T.TABLE if table is None else table)
        self.skills: dict = dict(skills or {})
        self.states: dict = dict(T.STATES if states is None else states)
        self.learn = T.LEARN
        self.effects = T.EFFECTS
        self.skills.setdefault("body_fault", BodyFaultSkill(self))
        kn = getattr(ctx, "knowledge", None)     # refused / late knowledge writes go to the run's log
        if kn is not None and hasattr(kn, "log") and kn.log is None:
            try:
                kn.log = ctx.log
            except Exception:
                pass
        self.ident = ident
        self.ident_done = False
        self.decided_faults: set = set()      # fault_id of every fault S_BODY_FAULT has decided
        self.initial = initial
        self.finished = False
        self.state: str | None = None
        self.goal: Goal | None = None
        self.history: list[tuple[float, str, str, str, str]] = []    # (t, from, to, on, why)
        self._preempt = [t for t in self.table if t.src == T.ANY]
        self._select = [t for t in self.table if t.src == T.SELECT]
        self._rows: dict[tuple[str, str], list[Transition]] = {}
        for t in self.table:
            if t.src not in (T.ANY, T.SELECT):
                self._rows.setdefault((t.src, t.on), []).append(t)
        self._prev_obs: Observation | None = None
        self._served: list = []
        self._dest = None
        self._dest_job = None
        self._goal_id = None
        self._reported_run: set = set()            # once-per-run notes (the visit's are _reported)
        self._trials: dict[str, list[dict]] = {}   # G_ key -> [{goal, region, footprint, pose, log_id, escalated}]
        self._last_region = None
        self._of28: dict | None = None             # the last no_effect verdict, until a new input (OF28 (a))
        self._reset_visit()

    # ------------------------------------------------------------------ public
    @property
    def ident_pending(self) -> bool:
        return self.ident is not None and not self.ident_done

    @property
    def log(self):
        return self.ctx.log

    def step(self, obs: Observation) -> None:
        if self.finished:
            return
        try:
            self._step(obs)
        except _PredicateFault as f:
            self._software_fault(obs, _software_status(f.why, "predicate", f.tb))

    def _software_fault(self, obs: Observation, status: SkillStatus) -> None:
        """A software fault outside a skill status (a predicate raised): the state's software-fault row,
        the skill aborted. In S_SAFE_STOP (no such row) the run ends."""
        self._status = status
        pc = self._pc(status)
        goal = self.goal if self.goal is not None else Goal("STOP", None)
        self.log.emit("skill_failed", self.state, skill=self._skill_name, why=status.why,
                      status=_scalar_summary(status.data), facets=facets(obs))
        tr = next((t for t in self._rows_for("failed") if t.predicate is T.IS_SOFTWARE_FAULT), None)
        if tr is None:
            end = T.base(self.state or "") == "S_SAFE_STOP"
            tr = Transition(src=self.state, on="failed", predicate=None,
                            dst=T.END if end else T.SOFTWARE_FAULT_STOP,
                            why="software fault" + (" in the safe stop: ending" if end else ": safe stop"))
        self._fire(tr, obs, goal, pc, "failed", abort=True)

    def _step(self, obs: Observation) -> None:
        self._log_obs(obs)
        region = G.place_region(obs)
        if region is not None:
            self._last_region = region
        present = {T.fault_id(f) for f in (getattr(obs, "body_faults", None) or ())}
        self.decided_faults &= present         # a cleared fault is gone; a new latch is a new fault
        self._events.extend(obs.events or ())
        goal = self._compute_goal(obs)
        if self.state is None:
            self._enter(self.initial, obs, goal, cause="start")
        # 3. global preemptions
        if self.spec is not None and self.spec.preemptible:
            pc = self._pc(self._status)
            for tr in self._preempt:
                if self._holds(tr, obs, goal, pc):
                    if T.base(tr.dst) != T.base(self.state):
                        self._fire(tr, obs, goal, pc, "predicate", abort=True)
                        return
                    break                      # already there: lower preemptions are not evaluated
        # 4. skill tick
        status = self._tick(obs, goal)
        self._status = status
        if self._adopt_retarget(status):
            goal = self._compute_goal(obs)     # the skill changed the trip in this tick: the goal after it
        fault = self._ui_trial(obs, status)    # §2.6.3 "UI steps": the skill's input claims, on the observation
        if fault is not None:
            self._software_fault(obs, fault)
            return
        pc = self._pc(status)
        # 5. predicate rows
        for tr in self._rows_for("predicate"):
            if self._holds(tr, obs, goal, pc):
                self._fire(tr, obs, goal, pc, "predicate", abort=True)
                return
        # 6. verified
        if status.state == "verified":
            tr = self._first("verified", obs, goal, pc)
            if tr is not None:
                self.log.emit("skill_verified", self.state, skill=self._skill_name, why=status.why,
                              status=_scalar_summary(status.data), predicate=self._pname(tr),
                              facets=facets(obs))
                self._fire(tr, obs, goal, pc, "verified", abort=False)
                return
            data = dict(status.data or {})
            data.update(kind="unverified", preconditions_verified=False)
            status = SkillStatus("failed", "skill reported verified, but no verification predicate of "
                                 f"{self.state} holds on the observation ({status.why})", data)
            self._status = status
            pc = self._pc(status)
        # 7. failed (a software fault aborts the skill: it did not end its own action)
        if status.state == "failed":
            self.log.emit("skill_failed", self.state, skill=self._skill_name, why=status.why,
                          status=_scalar_summary(status.data), facets=facets(obs))
            tr = self._first("failed", obs, goal, pc)
            sw = (status.data or {}).get("kind") == T.SOFTWARE_FAULT
            self._fire_or_select(tr, obs, goal, pc, "failed", abort=sw)
            return
        # 8. progress and timeout: idle evidence first (a no_effect verdict), then the n >= 59 backstop
        self._progress(obs, status)
        idle_why = self._idle_why
        why = idle_why
        if why is None and self._act is None and not self._series_running():
            why = self._expired(obs)           # not while an activate (its window) or the attended series runs
        if why is not None:
            tr = self._first("timeout", obs, goal, pc)
            if idle_why is None and self.spec.timeout.check:
                if tr is None:                 # rd63: an expiry is a check; no fault evidence, no verdict
                    self._error_once(("expiry", self.state),
                                     f"{why}: the skill reported no fault class at the expiry (rd63: "
                                     f"expiry_fault in {sorted(T.EXPIRY_FAULTS)}); no verdict, the skill did not "
                                     f"check or did not re-arm")
                    return
                why = f"{why}; the check found {(status.data or {}).get('expiry_fault')!r} (rd63)"
            self.log.emit("skill_failed", self.state, skill=self._skill_name, why=why,
                          status=_scalar_summary(status.data), facets=facets(obs))
            if idle_why is not None:
                self._watch_of28(obs, status)
            self._fire_or_select(tr, obs, goal, pc, "timeout", abort=True)

    # ------------------------------------------------------------------ goal
    def _adopt_retarget(self, status: SkillStatus) -> bool:
        """The skill's own re-target (``data["retarget"]``: the goal_ident it now works toward, P9b
        drive_leg after TripPlanner.check replaced a stop) becomes the visit's goal reference, so that
        GOAL_CHANGED does not abort the leg the skill re-targeted. True when it changed this tick (the
        trip changed in the skill's tick: the goal is recomputed)."""
        rt = (status.data or {}).get("retarget")
        if not isinstance(rt, (list, tuple)):
            return False
        new = tuple(rt)
        if new == self._goal_ref:
            return False
        self.log.emit("obs_change", self.state or "-", facet="goal_ref", old=jsonable(self._goal_ref),
                      new=jsonable(new), by=self._skill_name, why="the skill re-targeted its action")
        self._goal_ref = new
        return True

    def _compute_goal(self, obs: Observation) -> Goal:
        ja = G.job_active(obs)
        if ja != self._dest_job or (ja and self._dest is None):
            self._dest = G.job_destination(obs, self.ctx) if ja else None
            self._dest_job = ja
        stops = G.trip_stops(getattr(self.ctx, "trip", None))
        self._served = [s for s in self._served if any(s is x for x in stops)]
        goal = G.mission_goal(obs, stops, self._dest, served=self._served, is_bad=self._stop_bad)
        gid = T.goal_ident(goal)
        if gid != self._goal_id:
            self.log.emit("obs_change", self.state or "-", facet="goal", old=jsonable(self._goal_id),
                          new=jsonable(gid))
            self._goal_id = gid
        self.goal = goal
        return goal

    def _stop_bad(self, stop) -> bool:
        key = G.stop_key(stop)
        if key is None or self.ctx.knowledge is None:
            return False
        kind = "bad_stations" if stop.kind == "fuel" else "bad_rest_spots"
        try:
            return key in self.ctx.knowledge.get(kind)
        except Exception as e:                                   # knowledge unreadable: not bad
            self._error_once(("stop_bad", kind), f"knowledge.get({kind}) failed: {e!r}")
            return False

    # ------------------------------------------------------------------ states
    def _reset_visit(self) -> None:
        self.spec = None
        self.arg = None
        self.skill = None
        self._skill_name = None
        self._status = SkillStatus("running", "not started")
        self._entry_obs = None
        self._entry_goal = None
        self._goal_ref: tuple | None = None    # goal_ident the visit works toward (entry, or the skill's re-target)
        self.subject = None                    # the state's subject (S_BODY_FAULT: the BodyFault)
        self._ticks = 0
        self._t_entry = 0
        self._t_mark = 0
        self._steps_seen: set = set()
        self._screen_read = False              # a screen reading was seen in this visit
        self._last_classified: str | None = None   # the last classified screen read in this visit
        self._progress_seen: set = set()
        self._trials_seen: set = set()         # data["trial"] ids reported in this visit (§2.6.3 UI steps)
        self._trial_marks: set = set()         # trials that made a progress mark
        self._idle_why: str | None = None      # this tick: a no_effect verdict that fires the timeout row
        self._act: dict | None = None          # rd15: the pending activate at a LIVE prompt (its window)
        self._live_trials: set = set()         # trial ids of activates at a LIVE prompt (rule 3 does not judge them)
        self._interval_window = False          # the open step interval was opened by such an activate
        self._series: dict | None = None       # rd15: the attended series of this visit {cut0, cut1}
        self._excl: list = []                  # intervals that count toward no backstop (merged, sorted)
        self._entry_situation = "-"            # situation(entry obs): the state: key's qualifier
        self._step_situation = "-|-"           # the open step interval's start: "<screen>|<input>"
        self._events: list = []
        self._ui_bound = INF
        self._start_error: SkillStatus | None = None
        self._reported: set = set()
        self._arrival: dict | None = None      # PredCtx.arrival: the pose the entering verified row reached

    def _enter(self, state: str, obs: Observation, goal: Goal, cause: str, arrival: dict | None = None) -> None:
        b = T.base(state)
        spec = self.states.get(b)
        if spec is None:                       # a table defect; the coverage test rules it out
            self.log.emit("error", state, why=f"no state spec for {state!r}; going to S_UNKNOWN")
            state, b, spec = "S_UNKNOWN", "S_UNKNOWN", self.states["S_UNKNOWN"]
        subject = None
        if spec.subject is not None:
            subject, a = spec.subject(obs, T.PredCtx(knowledge=self.ctx.knowledge, machine=self,
                                                     events=tuple(obs.events or ())))
            if T.arg(state) is None and a is not None:
                state = f"{b}({a})"
        self._reset_visit()
        self._arrival = dict(arrival) if arrival else None
        self.subject = subject
        self.state, self.spec, self.arg = state, spec, T.arg(state)
        self._entry_obs, self._entry_goal = obs, goal
        self._goal_ref = T.goal_ident(goal)
        self._t_entry = self._t_mark = obs.t
        self._screen_reading(obs.screen)
        self._entry_situation = situation(obs)
        self._step_situation = f"{self._last_classified or '-'}|-"
        self.skill, self._skill_name = self._resolve_skill(spec)
        self.log.emit("skill_start", state, skill=self._skill_name, cause=cause, goal=_goal_repr(goal),
                      **({"arrival": self._arrival} if self._arrival else {}),
                      timeout_kind=spec.timeout.kind, facets=facets(obs))
        if spec.skill is not None and self.skill is None:
            self._start_error = _software_status(f"no skill registered for {spec.skill!r}", "no_skill")
            self.log.emit("error", state, why=self._start_error.why, kind=T.SOFTWARE_FAULT, cause="no_skill")
        elif self.skill is not None:
            try:
                self.skill.start(self.ctx, obs, goal)
            except Exception as e:
                tb = traceback.format_exc()
                self._start_error = _software_status(f"skill.start raised {e!r}", "exception", tb)
                self.log.emit("error", state, why=self._start_error.why, kind=T.SOFTWARE_FAULT,
                              cause="exception", traceback=tb)
        if spec.timeout.kind in ("step", "total"):
            self._ui_bound = self._ui_timing_bound(spec)

    def _resolve_skill(self, spec):
        if spec.skill is None:
            return None, None
        names = []
        if self.arg is not None:
            names.append(f"{spec.skill}({self.arg})")
        names.append(spec.skill)
        names.extend(T.SKILL_ALIASES.get(spec.skill, ()))
        for n in names:
            if n in self.skills:
                return self.skills[n], n
        return None, spec.skill

    def _rows_for(self, on: str) -> list[Transition]:
        own = self._rows.get((self.state, on))
        if own is not None and self.state != T.base(self.state):
            return own
        return self._rows.get((T.base(self.state), on), [])

    # ------------------------------------------------------------------ skill
    def _tick(self, obs: Observation, goal: Goal) -> SkillStatus:
        self._ticks += 1
        if self.spec.skill is None:            # no skill: the rows are the observation (S_HANDS_OFF)
            pc = self._pc(None)
            for on in ("verified", "failed"):
                for tr in self._rows_for(on):
                    if tr.predicate is not None and self._holds(tr, obs, goal, pc):
                        return SkillStatus(on, f"observed: {self._pname(tr)}")
            return SkillStatus("running", "waiting on the observation")
        if self._start_error is not None:
            return self._start_error
        try:
            st = self.skill.tick(self.ctx, obs)
        except Exception as e:
            tb = traceback.format_exc()
            self.log.emit("error", self.state, why=f"skill.tick raised {e!r}", kind=T.SOFTWARE_FAULT,
                          cause="exception", traceback=tb)
            return _software_status(f"skill.tick raised {e!r}", "exception", tb)
        if not isinstance(st, SkillStatus) or st.state not in ("running", "verified", "failed"):
            self.log.emit("error", self.state, why=f"skill.tick returned {st!r}", kind=T.SOFTWARE_FAULT,
                          cause="bad_status")
            return _software_status(f"skill.tick returned {st!r}", "bad_status")
        return st

    def _abort_skill(self) -> None:
        if self.skill is None:
            return
        try:
            self.skill.abort(self.ctx)
        except Exception as e:
            self.log.emit("error", self.state, why=f"skill.abort raised {e!r}", traceback=traceback.format_exc())

    # ------------------------------------------------------------------ predicates
    def _pc(self, status: SkillStatus | None) -> T.PredCtx:
        return T.PredCtx(entry=self._entry_obs, entry_goal=self._entry_goal, goal_ref=self._goal_ref, status=status,
                         knowledge=self.ctx.knowledge, spec=self.spec, arg=self.arg, machine=self,
                         events=tuple(self._events), arrival=self._arrival)

    def _holds(self, tr: Transition, obs: Observation, goal: Goal, pc: T.PredCtx) -> bool:
        if tr.predicate is None:
            return True
        try:
            if isinstance(tr.predicate, T.Pred):
                return bool(tr.predicate(obs, goal, pc))
            return bool(tr.predicate(obs, goal))     # a plain Callable[[Observation, Goal], bool] (§3.8)
        except Exception as e:
            tb = traceback.format_exc()
            why = f"predicate {self._pname(tr)} of {tr.src} {tr.on} -> {tr.dst} raised {e!r}"
            self.log.emit("error", self.state or "-", why=why, kind=T.SOFTWARE_FAULT, cause="predicate",
                          traceback=tb)
            raise _PredicateFault(why, tb) from e

    def _first(self, on: str, obs, goal, pc) -> Transition | None:
        for tr in self._rows_for(on):
            if self._holds(tr, obs, goal, pc):
                return tr
        return None

    @staticmethod
    def _pname(tr: Transition) -> str | None:
        p = tr.predicate
        return None if p is None else getattr(p, "name", getattr(p, "__name__", repr(p)))

    # ------------------------------------------------------------------ transitions
    def _fire_or_select(self, tr, obs, goal, pc, on, abort) -> None:
        if tr is None:                         # a table defect; the coverage test rules it out
            self.log.emit("error", self.state, why=f"no {on} row of {self.state} matched; goal selection")
            tr = Transition(src=self.state, on=on, predicate=None, dst=T.SELECT, why=f"no {on} row matched")
        self._fire(tr, obs, goal, pc, on, abort)

    def _fire(self, tr: Transition, obs: Observation, goal: Goal, pc: T.PredCtx, on: str, abort: bool) -> None:
        src = self.state
        if abort:
            self._abort_skill()
        dt = obs.t - self._t_entry
        self.log.emit("transition", src, **{"from": src, "to": tr.dst, "on": on, "why": tr.why,
                                            **self._cause(tr, obs, goal, pc),
                                            "predicate": self._pname(tr), "facets": facets(obs),
                                            "status": {"state": pc.status.state if pc.status else None,
                                                       "why": pc.status.why if pc.status else None,
                                                       "data": _scalar_summary(pc.status.data if pc.status else None)},
                                            "goal": _goal_repr(goal), "dt_state": dt})
        tid = self.log.last_id
        self.history.append((obs.t, src, tr.dst, on, tr.why))
        self._timing_visit_end(on, dt, obs)
        self._apply_learn(tr, obs, goal, pc, tid)
        for eff in self.effects.get(tr, ()):
            self._apply_effect(eff, tr, obs, goal, pc, tid)
        dst = tr.dst
        if dst == T.END:
            self.finished = True
            self.state = T.END
            return
        cause = f"{src} {on}: {tr.why}"
        arrival = None                         # rd56: the pose a verified row reached, for the state it enters
        if on == "verified" and dst != T.SELECT and pc.status is not None:
            arrival = {k: v for k, v in (pc.status.data or {}).items() if k in T.POSE_KEYS} or None
        if dst == T.SELECT:
            goal = self._compute_goal(obs)
            dst, why, pname, cause_fields = self._selection(obs, goal)
            self.log.emit("transition", T.SELECT, **{"from": T.SELECT, "to": dst, "on": "predicate",
                                                     "why": why, **cause_fields,
                                                     "predicate": pname, "facets": facets(obs),
                                                     "goal": _goal_repr(goal), "after": src})
            self.history.append((obs.t, T.SELECT, dst, "predicate", why))
            cause = f"{cause} -> SELECT: {why}"
        self._enter(dst, obs, goal, cause=cause, arrival=arrival)

    def _selection(self, obs: Observation, goal: Goal) -> tuple[str, str, str | None, dict]:
        """The first SELECT row that holds: its destination, reason, predicate name and structured cause
        fields (table.CAUSES; {} for a row without one)."""
        pc = T.PredCtx(knowledge=self.ctx.knowledge, machine=self, events=tuple(obs.events or ()))
        try:
            for tr in self._select:
                if self._holds(tr, obs, goal, pc):
                    return tr.dst, tr.why, self._pname(tr), self._cause(tr, obs, goal, pc)
        except _PredicateFault as f:
            return T.SOFTWARE_FAULT_STOP, f"software fault in goal selection: {f.why}", None, {}
        return "S_UNKNOWN", "no selection row matched", None, {}

    def _cause(self, tr: Transition, obs: Observation, goal: Goal | None, pc: T.PredCtx) -> dict:
        """The row's structured cause fields for its transition record (table.CAUSES), {} without one. The
        row already holds, so a cause that raises does not change the decision: the record gets
        ``cause`` None and ``cause_fault``, and the traceback goes to an error record."""
        fn = T.CAUSES.get(tr)
        if fn is None:
            return {}
        try:
            return dict(fn(obs, goal, pc))
        except Exception as e:
            self.log.emit("error", self.state or "-", why=f"cause of {tr.src} {tr.on} -> {tr.dst} raised {e!r}",
                          kind=T.SOFTWARE_FAULT, traceback=traceback.format_exc())
            return {"cause": None, "cause_fault": repr(e)}

    # ------------------------------------------------------------------ no progress (table.G_ rows)
    def _snapshot(self, obs: Observation, goal: Goal, status: SkillStatus | None) -> dict:
        data = (status.data or {}) if status is not None else {}
        return {"goal": T.goal_ident(goal), "region": G.place_region(obs) or self._last_region,
                "footprint": G.footprint_hulls(data.get("footprint")),
                "pose": repr(T.visit_pose(data, self._arrival)["pose"])}

    def _matches(self, key: str, snap: dict) -> list[dict]:
        out = []
        for e in self._trials.get(key, ()):
            if e["goal"] != snap["goal"] or e["pose"] != snap["pose"]:
                continue
            same, how = G.same_place_how(e, snap)
            if same and how == "unknown" and ("same_place", key, e["log_id"]) not in self._reported_run:
                self._reported_run.add(("same_place", key, e["log_id"]))
                self.log.emit("open_fact", self.state or "-", quantity=f"same place [{key}]",
                              first=e["log_id"], regions=[jsonable(e["region"]), jsonable(snap["region"])],
                              why="no footprint pair and a map region unknown (off the map, or a road ref "
                                  "without direction): counted as the same place (no evidence the rig left)")
            if same:
                out.append(e)
        return out

    def repeat_level(self, key: str, obs: Observation, goal: Goal, status: SkillStatus | None) -> str:
        """``table.FIRST``: this failure row has not fired here under this goal; ``table.AGAIN``: it has;
        ``table.AGAIN_ESCALATED``: and its escalation already ran here."""
        m = self._matches(key, self._snapshot(obs, goal, status))
        if not m:
            return T.FIRST
        return T.AGAIN_ESCALATED if any(e["escalated"] for e in m) else T.AGAIN

    def trials(self) -> dict[str, list[dict]]:
        """The no-progress record (read-only copy, for the log and tests)."""
        return {k: [dict(e) for e in v] for k, v in self._trials.items()}

    # ------------------------------------------------------------------ knowledge and effects
    def _apply_learn(self, tr, obs, goal, pc, log_id) -> None:
        lr = self.learn.get(tr)
        if lr is None:
            return
        if lr.needs_preconditions and not T.PRECOND(obs, goal, pc):
            self.log.emit("knowledge", self.state, kind=lr.kind, written=False,
                          why="not a trial: preconditions not all observed true (§2.6.3)", transition=log_id)
            return
        try:
            key = lr.key(obs, goal, pc)
            if key is None:
                self.log.emit("knowledge", self.state, kind=lr.kind, written=False,
                              why="no key derivable from the goal / status", transition=log_id)
                return
            value = lr.value(obs, goal, pc)
            evidence = {"log_id": log_id, "t_clock": obs.t, "state": self.state, "why": tr.why,
                        "predicates": {"predicate": self._pname(tr), "holds": True, **facets(obs),
                                       "status": _scalar_summary(pc.status.data if pc.status else None)}}
            self.ctx.knowledge.put(lr.kind, key, value, evidence)
            self.log.emit("knowledge", self.state, kind=lr.kind, key=key, written=True, value=value,
                          transition=log_id)
        except Exception as e:
            self.log.emit("error", self.state, why=f"knowledge write {lr.kind} refused: {e!r}", transition=log_id)

    def _apply_effect(self, eff: str, tr: Transition, obs: Observation, goal: Goal, pc: T.PredCtx,
                      log_id: str | None) -> None:
        kind, _, key = eff.partition(":")
        if kind == "disagree":
            pred, what = T.DISAGREEMENTS[key]
            if self._holds(Transition(src=tr.src, on=tr.on, predicate=pred, dst=tr.dst, why=what), obs, goal, pc):
                self.log.emit("error", self.state, why=what, cause="facet_disagreement", transition=log_id,
                              to=tr.dst, facets=facets(obs), status=_scalar_summary(pc.status.data if pc.status
                                                                                   else None))
            return
        if kind == "note":
            snap = self._snapshot(obs, goal, pc.status)
            if not self._matches(key, snap):
                self._trials.setdefault(key, []).append(dict(snap, log_id=log_id, t=obs.t, escalated=False))
            return
        if kind == "escalated":
            for e in self._matches(key, self._snapshot(obs, goal, pc.status)):
                e["escalated"] = True
            return
        if kind == "report":
            first = self._matches(key, self._snapshot(obs, goal, pc.status))
            self.log.emit("error", self.state, why=f"no progress: {tr.why}", to=tr.dst, transition=log_id,
                          first=[e["log_id"] for e in first], region=jsonable(first[0]["region"]) if first else None,
                          goal=_goal_repr(goal))
            return
        if eff == "progress":
            self._trials.clear()
        elif eff == "report_error":
            st = pc.status
            ev = T.stop_evidence(st.data if st else None)    # an infeasible route's / rd43 evidence, in full
            self.log.emit("error", self.state, why=f"{tr.why}: {st.why if st else None}", to=tr.dst,
                          transition=log_id, status=_scalar_summary(st.data if st else None), facets=facets(obs),
                          **({"evidence": ev} if ev is not None else {}))
        elif eff in ("serve_stop", "skip_stop", "drop_stop"):
            t = self._entry_goal.target if self._entry_goal is not None else None
            if t is not None and not any(t is s for s in self._served):
                self._served.append(t)
            if eff == "drop_stop":
                self.log.emit("knowledge", self.state, kind="dropped_stop", written=False, transition=log_id,
                              key=G.stop_key(t) if hasattr(t, "poi") else None,
                              why="the mission bound ended the area search (rd83): not a verdict; dropped from "
                                  "this trip plan only")
            if eff == "skip_stop":
                self.log.emit("knowledge", self.state, kind="skipped_stop", written=False, transition=log_id,
                              key=G.stop_key(t) if hasattr(t, "poi") else None,
                              why="the same failure again at this stop: skipped for this run, not marked bad "
                                  "(the trials' preconditions were not all observed)")
        elif eff == "ident_done":
            self.ident_done = True
        elif eff == "fault_decided" and self.subject is not None:
            self.decided_faults.add(T.fault_id(self.subject))

    # ------------------------------------------------------------------ progress, timeouts, timing
    def _progress(self, obs: Observation, status: SkillStatus) -> None:
        kind = self.spec.timeout.kind
        data = status.data or {}
        if kind == "step":
            mark, what = False, None
            prev = self._last_classified
            if self._screen_reading(obs.screen):
                mark, what = True, f"screen {prev or 'unclassified'} -> {obs.screen}"
            stp = data.get("step")
            new_step = None
            if stp is not None and stp not in self._steps_seen:
                self._steps_seen.add(stp)
                new_step = stp
                if not mark:
                    mark, what = True, f"step {stp}"
            tri = data.get("trial")
            act = False
            if isinstance(tri, dict) and _trial_id(tri) not in self._trial_marks:
                self._trial_marks.add(_trial_id(tri))        # an input (a step name may repeat across screens)
                new_step = new_step or tri.get("step")
                act = _trial_id(tri) in self._live_trials
                if not mark:
                    mark, what = True, f"input {tri.get('step')}"
            if mark:
                dt = obs.t - self._t_mark
                if not self._interval_window:  # an activate's interval: the skill folds its window (rd15)
                    self._timing(self._learned_key("step"), dt, obs, what)   # the interval that ended
                self._t_mark = obs.t
                self._interval_window = act
                self._step_situation = f"{self._last_classified or '-'}|{T.ACTIVATE if act else (new_step or '-')}"
                self._ui_bound = INF if act else self._ui_timing_bound(self.spec)
        elif kind == "skill":
            p = data.get("progress")
            k = _progress_key(p)
            if p is not None and k not in self._progress_seen:
                self._progress_seen.add(k)
                self._t_mark = obs.t

    def _screen_reading(self, screen: str) -> bool:
        """Fold one screen reading into the visit; True when it is positive evidence of UI progress: a
        classified screen (a signature matched) other than the last classified screen of this visit,
        read after the visit's first reading. NOT_READ is no reading. UNKNOWN_SCREEN and PAUSE_EMPTY
        both mean "no signature matched" (table.UNCLASSIFIED_SCREENS): one class, never evidence, so
        OCR noise on a static screen (PAUSE_EMPTY <-> UNKNOWN_SCREEN, or a classified screen <->
        UNKNOWN_SCREEN) cannot restart the step watchdog, and the return to the same classified screen
        after an unclassified reading is not a change either."""
        if screen == T.NOT_READ:
            return False
        first = not self._screen_read
        self._screen_read = True
        if screen in T.UNCLASSIFIED_SCREENS or screen == self._last_classified:
            return False
        self._last_classified = screen
        return not first

    # ------------------------------------------------------------------ UI steps (§2.6.3, rd9)
    def _idle_facet(self, obs: Observation):
        """``Observation.screen_idle`` (P7, three-state since rd15): True idle (the last two reads, both
        started >= T_frame,max after the input release, show nothing changed), False busy, None no decision
        yet (fewer than two usable reads). ``NO_FACET`` for an observation that has no such field at all
        (not a contracts.Observation of rd9 or later): its claims are taken as reported, logged once per
        run."""
        if not hasattr(obs, "screen_idle"):
            if "no_screen_idle" not in self._reported_run:
                self._reported_run.add("no_screen_idle")
                self.log.emit("open_fact", self.state or "-", quantity="Observation.screen_idle",
                              why="the observation has no screen_idle field (§3.8, P7): trial and no_effect "
                                  "claims are taken as the skill reports them, not checked")
            return NO_FACET
        v = obs.screen_idle
        return None if v is None else bool(v)

    def _ui_trial(self, obs: Observation, status: SkillStatus) -> SkillStatus | None:
        """The skill's UI trial reports (§2.6.3 "UI steps"; P9a): ``data["trial"]`` = an input sent on an
        idle screen, its effect pending (rule 1); ``data["no_effect"]`` = idle on the same screen since the
        input, the counted trial failed (rule 3). Both are checked on the observation. Returns a software
        fault status for an input on a screen that is not idle; sets ``_idle_why`` for a no_effect verdict
        that fires the timeout row this tick."""
        self._idle_why = None
        data = status.data or {}
        tri = data.get("trial") if isinstance(data.get("trial"), dict) else None
        new = tri is not None and _trial_id(tri) not in self._trials_seen
        self._of28_check(obs, new)
        if new:
            self._trials_seen.add(_trial_id(tri))
            idle = self._idle_facet(obs)
            if idle is False or idle is None:
                busy = idle is False
                return _software_status(
                    f"input {tri.get('step')!r} sent on {tri.get('screen')!r} while the observation is "
                    f"{'not idle' if busy else 'without an idle decision (screen_idle None)'} (screen {obs.screen}, "
                    f"process {obs.process}): §2.6.3 UI steps rule 1, inputs only on an idle screen",
                    "input_on_busy_screen" if busy else "input_without_idle_evidence")
        left = self._series_left(data)
        if new:
            self._activate_trial(obs, tri, left)
        fault = self._activate_window(obs, status)
        if fault is not None:
            return fault
        ne = data.get("no_effect") if isinstance(data.get("no_effect"), dict) else None
        if ne is None or self.spec is None:
            return None
        if _trial_id(ne) in self._live_trials:
            self._error_once(("activate_no_effect", self.state, _trial_id(ne)),
                             f"no_effect reported for {ne.get('step')!r} at the LIVE prompt {ne.get('screen')}: no "
                             "verdict, idle on a LIVE prompt is no evidence (§2.6.3 \"activate at a LIVE HUD "
                             "prompt\", OF28 (d)); the window of its E10 key decides")
            return None
        if not self.spec.idle_ends:
            self._error_once(("no_effect", self.state, _trial_id(ne)),
                             f"no_effect reported in {self.state} ({ne.get('step')} on {ne.get('screen')}): this "
                             "state's timeout is the n >= 59 backstop only (§2.6.3 table); the skill keeps acting")
            return None
        idle = self._idle_facet(obs)
        if idle is False or idle is None:
            self._error_once(("no_effect_busy", self.state, _trial_id(ne)),
                             f"no_effect reported ({ne.get('step')} on {ne.get('screen')}) on an observation that "
                             f"{'is not idle' if idle is False else 'has no idle decision (screen_idle None)'}: "
                             "not a verdict yet (§2.6.3 UI steps)")
            return None
        self._idle_why = (f"no effect: idle on {ne.get('screen')} since input {ne.get('step')!r} at t={ne.get('t')} "
                          f"({ne.get('why')}): the counted trial failed (§2.6.3 UI steps rule 3)")
        return None

    # ------------------------------------------------------------------ activate at a LIVE prompt (rd15)
    # The skill judges the window (P9a ``UiSkill.window``): it starts at the applied press (the bridge's
    # applied_seq >= the hold's published_seq), folds every arrival into the key and fails at the window's
    # end at n >= 59 (S_SLEEP / S_DELIVER: ``no_dialog``). The machine neither folds nor judges it (one
    # sample per arrival; the trial's t precedes the applied press, so a verdict from t would come early).
    # It checks the claim: such a failure before t + the key's maximum, or below n >= 59, is a fault.
    def _activate_trial(self, obs: Observation, tri: dict, left: float | None = None) -> None:
        """A new trial. One of the state's activate steps (``StateSpec.live_activate``) sent on a LIVE
        observation (a HUD prompt over the world) is pending until the expected screen is read: rule 3 does
        not judge it (§2.6.3 "activate at a LIVE HUD prompt"). Any new trial ends a pending one: the
        activate is no longer the pending input."""
        la = self.spec.live_activate if self.spec is not None else None
        if la is None:
            return
        if self._act is not None:
            self._act_close(obs)
        if tri.get("step") not in la.steps or obs.process != T.RUNNING or obs.sim != T.LIVE:
            return
        key = T.activate_key(self.state, tri.get("screen"))
        t0 = _finite(tri.get("t"))
        if t0 is None:
            t0 = obs.t
            self._error_once(("activate_t", self.state, _trial_id(tri)),
                             f"trial {tri.get('step')!r} has no clock time t: its window is checked from the "
                             "observation it was reported with")
        self._live_trials.add(_trial_id(tri))
        self._act = {"key": key, "t0": t0, "step": tri.get("step"), "screen": tri.get("screen"),
                     "expects": la.expects, "verdicts": la.verdict_kinds, "max": self._window_max(key),
                     "series_left": left}

    def _window_max(self, key: str) -> float | None:
        """The window of ``key``: its maximum at n >= N_TOL samples (§2.7 95/95, Wilks), else None (no
        failure verdict exists). Quiet: the skill that judges the window logs its open_fact once."""
        try:
            timings = self.ctx.knowledge.get("ui_timing") if self.ctx.knowledge is not None else {}
            rec = timings.get(key)
        except Exception as e:
            rec = None
            self.log.emit("error", self.state, why=f"ui_timing unreadable: {e!r}")
        v = _max_s(rec)
        return v if v is not None and _n_of(rec) >= N_TOL else None

    def _activate_window(self, obs: Observation, status: SkillStatus) -> SkillStatus | None:
        """The pending activate, this tick: the expected screen ends it. A failure kind that claims the
        absent effect (``LiveActivate.verdict_kinds``) while the key has no window (n < 59), or earlier
        than the trial's t + the key's maximum, is returned as a software fault. The trial's t is not
        later than the applied press, so a skill that judges from the applied press never trips this."""
        w = self._act
        if w is None:
            return None
        if obs.screen in w["expects"]:
            self._series_arrival(obs, w)
            self._act_close(obs)
            return None
        data = status.data or {}
        if status.state != "failed" or data.get("kind") not in w["verdicts"]:
            return None
        dt = obs.t - w["t0"]
        if w["max"] is not None and dt >= w["max"]:
            return None                        # the verdict at the window's end: the failed rows decide
        bound = f"max {w['max']:.3f} s" if w["max"] is not None else f"no window below n >= {N_TOL}"
        return _software_status(
            f"{data.get('kind')} reported {dt:.3f} s after {w['step']!r} on {w['screen']}, before the end of the "
            f"window of {w['key']} ({bound}): activate at a LIVE prompt has no failure verdict before it "
            "(§2.6.3, rd15)", "verdict_before_window")

    def _act_close(self, obs: Observation) -> None:
        """End the pending activate. Its time is not part of the state's duration backstop (a ``total``
        bound would otherwise expire on a flow that waited for a slow dialog)."""
        w, self._act = self._act, None
        self._exclude(w["t0"], obs.t)

    # ------------------------------------------------------------------ the attended first-sleep series (rd15)
    def _series_left(self, data: dict) -> float | None:
        """The series' cycles still to run, as the skill reports them (``LiveActivate.series_key``); a value
        > 0 marks this visit as running the attended series (an experiment, §2.6.3 rd15)."""
        la = self.spec.live_activate if self.spec is not None else None
        if la is None or la.series_key is None:
            return None
        left = _finite(data.get(la.series_key))
        if left is not None and left > 0 and self._series is None:
            self._series = {"cut0": None, "cut1": None}
        return left

    def _series_arrival(self, obs: Observation, w: dict) -> None:
        """An arrival of the expected dialog. The first one of a series visit (its activate sent with
        cycles left) starts the cut; the arrival of the activate sent with none left (the final dialog,
        the one that is confirmed) ends it."""
        sr, left = self._series, w.get("series_left")
        if sr is None or left is None:
            return
        if sr["cut0"] is None:
            if left > 0:
                sr["cut0"] = obs.t
            return
        if sr["cut1"] is None and not left > 0:
            sr["cut1"] = obs.t
            self._exclude(sr["cut0"], obs.t)
            self.log.emit("timing", self.state, key=f"series:{T.base(self.state)}", dt=obs.t - sr["cut0"], fold=False,
                          what="attended first-sleep series (§2.6.3 rd15), first dialog -> final dialog: an "
                               "experiment, cut from the backstops and from the visit's duration")

    def _series_running(self) -> bool:
        sr = self._series
        return sr is not None and sr["cut0"] is not None and sr["cut1"] is None

    def _series_cut(self) -> float | None:
        """The series' time to cut from the visit's duration: 0 without a series, None for a series that
        did not reach its final dialog (no clean cut)."""
        sr = self._series
        if sr is None or sr["cut0"] is None:
            return 0
        return None if sr["cut1"] is None else sr["cut1"] - sr["cut0"]

    def _exclude(self, a: float, b: float) -> None:
        """[a, b] counts toward no backstop (merged with the visit's other such intervals)."""
        if not b > a:
            return
        out: list = []
        for x, y in sorted(self._excl + [(a, b)]):
            if out and x <= out[-1][1]:
                out[-1] = (out[-1][0], max(out[-1][1], y))
            else:
                out.append((x, y))
        self._excl = out

    def _elapsed(self, obs: Observation) -> float:
        """The backstop's elapsed time: since the mark, without the excluded intervals."""
        lo, hi = self._t_mark, obs.t
        return hi - lo - sum(max(0, min(y, hi) - max(x, lo)) for x, y in self._excl)

    def _watch_of28(self, obs: Observation, status: SkillStatus) -> None:
        """OF28 (a): after a no_effect verdict, a screen that changes without a new input is a
        counter-example to "the game responds in the first frame after the input"."""
        ne = (status.data or {}).get("no_effect") or {}
        self._of28 = {"state": self.state, "step": ne.get("step"), "screen": ne.get("screen"),
                      "class": T.screen_class(ne.get("screen")), "t_input": ne.get("t"), "t_verdict": obs.t,
                      "record": self.log.last_id}

    def _of28_check(self, obs: Observation, new_input: bool) -> None:
        w = self._of28
        if w is None:
            return
        if new_input:                          # a new input: a later change is its effect
            self._of28 = None
            return
        if obs.process == T.LOADING:
            now = T.LOADING
        elif obs.process != T.RUNNING:
            return                             # no game: not a response of the game
        else:
            now = T.screen_class(obs.screen)
        if now is None or now == w["class"]:
            return
        self._of28 = None
        self.log.emit("open_fact", self.state or "-", quantity="OF28 (a) idle evidence", counter_example=True,
                      state_of_verdict=w["state"], step=w["step"], screen_before=w["screen"],
                      screen_after=obs.screen, process=obs.process, t_input=w["t_input"],
                      t_verdict=w["t_verdict"], dt_after_verdict_s=obs.t - w["t_verdict"], verdict=w["record"],
                      why="the screen changed after a no_effect verdict without a new input: the game's "
                          "response began later than the first frame after the input (§2.6.3 UI steps)")

    def _expired(self, obs: Observation) -> str | None:
        """Why the state has timed out this tick, or None."""
        to = self.spec.timeout
        if to.kind == "tick":
            return f"timeout: not decided in its first tick ({to.why})" if self._ticks >= 1 else None
        bound = self._bound_now()
        unheld = self._unheld()
        el = self._elapsed(obs) if unheld is None else unheld
        if not el > bound:
            return None
        if unheld is not None:
            return (f"timeout: unheld time {el:.3f} s on the skill's interval > bound {bound:.3f} s "
                    f"(rd57: held time does not count; {to.kind}: {to.why})")
        since = "last progress mark" if self._t_mark != self._t_entry else "state entry"
        if el != obs.t - self._t_mark:
            since += " (activate windows and the attended series excluded)"
        return (f"timeout: {el:.3f} s since the {since} > bound {bound:.3f} s "
                f"({to.kind}: {to.why})")

    def _unheld(self) -> float | None:
        """rd57: the skill's own count of the unheld time on its watchdog interval (``data["unheld"]``) in a
        skill-timed state, or None: not reported, and the machine's time since the mark counts. A value that is
        not a finite number >= 0 is a skill defect: logged once and not used."""
        if self.spec.timeout.kind != "skill" or self._status is None:
            return None
        d = self._status.data or {}
        if "unheld" not in d:
            return None
        v = d["unheld"]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
            self._error_once(("unheld", self.state), f"data['unheld'] = {v!r} is not a time >= 0 s: not used")
            return None
        return float(v)

    def _bound_now(self) -> float:
        to = self.spec.timeout
        if to.kind in ("none", "tick"):
            return INF
        if to.kind in ("step", "total"):
            return self._ui_bound
        if self.skill is None:
            return INF
        try:
            v = float(self.skill.timeout(self.ctx))
        except Exception as e:
            self._error_once(("timeout", self.state), f"skill.timeout raised {e!r}: no timeout")
            return INF
        if math.isnan(v) or v < 0:
            self._error_once(("timeout", self.state), f"skill.timeout returned {v!r}: no timeout")
            return INF
        return v

    def _ui_timing_bound(self, spec) -> float:
        try:
            timings = self.ctx.knowledge.get("ui_timing") if self.ctx.knowledge is not None else {}
        except Exception as e:
            timings = {}
            self.log.emit("error", self.state, why=f"ui_timing unreadable: {e!r}")
        cands = []
        for alt in spec.timeout.alts:
            keys = [self._learned_key(k.split(":", 1)[0], k) if k.startswith(LEARNED_PREFIXES) else k for k in alt]
            vals = [self._usable_max(k, timings.get(k)) for k in keys]
            if alt and all(v is not None for v in vals):
                cands.append(sum(vals))
        if cands:
            return max(cands)
        if ("no_bound", T.base(self.state)) not in self._reported_run:
            self._reported_run.add(("no_bound", T.base(self.state)))
            self.log.emit("open_fact", self.state, quantity=f"timeout of {self.state}",
                          needs=[list(a) for a in spec.timeout.alts], needs_n=N_TOL,
                          why="no alternative holds n >= 59 samples (§2.6.3 UI steps, §4.2 E10): no duration "
                              "bound; idle evidence ends a step, a busy phase that never ends is not ended "
                              "by the bot (OF28 (c))")
        return INF

    def _usable_max(self, key: str, rec) -> float | None:
        """``max_s`` of a ui_timing record as a duration bound (§2.6.3 "UI steps", rd9). Any key, seeded
        or learned, is one only at n >= N_TOL samples of one situation (§2.7 95/95, Wilks); below that it
        is a record, not a bound: ignored, its confidence logged once per run. ``table.NEVER_BOUND``
        (``ui.step``, which pools different steps) is never a bound. The record is kept."""
        v = _max_s(rec)
        if v is None:
            return None
        if key in T.NEVER_BOUND:
            if ("pooled", key) not in self._reported_run:
                self._reported_run.add(("pooled", key))
                self.log.emit("open_fact", self.state or "-", quantity=f"ui_timing {key}", max_s=v,
                              why=f"{key} pools different steps: a bound of none of them (§2.6.3 UI steps); "
                                  "never read as a timeout")
            return None
        n = _n_of(rec)
        if n >= N_TOL:
            return v
        if ("low_n", key, n) not in self._reported_run:
            self._reported_run.add(("low_n", key, n))
            self.log.emit("open_fact", self.state or "-", quantity=f"ui_timing {key}", n=n, max_s=v,
                          needs_n=N_TOL, confidence=1 - TOL_COVER ** n,
                          why=f"maximum of {n} sample(s) is not a 95/95 bound (n >= {N_TOL}, §2.7): a record, "
                              "not a timeout, until then; the record is kept and folds on")
        return None

    def _timing(self, key: str, dt: float, obs: Observation, what: str | None = None) -> None:
        self.log.emit("timing", self.state, key=key, dt=dt, what=what)
        if self.spec.timeout.kind not in ("step", "total") or self.ctx.knowledge is None:
            return
        log_id = self.log.last_id
        try:
            cur = self.ctx.knowledge.get("ui_timing").get(key) or {}
            old = _max_s(cur)
            samples = list(cur.get("samples_s") or []) + [dt]
            value = {"max_s": dt if old is None else max(old, dt), "n": int(cur.get("n", 0)) + 1,
                     "samples_s": samples, "unit": "s",
                     "how": "live: MissionMachine timing records (§5 E10 passive), maximum observed"}
            self.ctx.knowledge.put("ui_timing", key, value,
                                   {"log_id": log_id, "t_clock": obs.t, "state": self.state,
                                    "predicates": {"dt_s": dt, "what": what, "screen": obs.screen}})
        except Exception as e:
            self.log.emit("error", self.state, why=f"ui_timing fold of {key} refused: {e!r}")

    def _timing_visit_end(self, on: str, dt: float, obs: Observation) -> None:
        if self.spec is None:
            return
        cut = self._series_cut()
        if on == "verified" and cut is None:
            self.log.emit("timing", self.state, key=self._learned_key("state"), dt=dt, fold=False,
                          what="visit verified; the attended series reached no final dialog: no clean cut, "
                               "not a sample (§2.6.3 rd15)")
        elif on == "verified" and cut:
            self._timing(self._learned_key("state"), dt - cut, obs,
                         f"visit verified; the attended series ({cut:.3f} s, first dialog -> final dialog) cut")
        elif on == "verified":
            self._timing(self._learned_key("state"), dt, obs, "visit verified")
        else:
            # not a sample of the transition's duration (it failed, or its own bound cut it off):
            # E10 must not fold it, or every timeout would raise the next bound
            self.log.emit("timing", self.state, key=self._learned_key("state"), dt=dt, what=f"visit {on}",
                          fold=False)

    def _learned_key(self, prefix: str, base: str | None = None) -> str:
        """``state:<S>@<entry situation>`` / ``step:<S>@<interval start>`` of the current visit."""
        b = base if base is not None else f"{prefix}:{T.base(self.state)}"
        return f"{b}@{self._entry_situation if prefix == 'state' else self._step_situation}"

    # ------------------------------------------------------------------ logging
    def _log_obs(self, obs: Observation) -> None:
        st = self.state or "-"
        for facet, old, new in obs_changes(self._prev_obs, obs):
            self.log.emit("obs_change", st, facet=facet, old=jsonable(old), new=jsonable(new))
        for name, attrs in obs.events or ():
            if str(name).startswith("player.fined"):
                self.log.emit("fine", st, event=name, attrs=jsonable(attrs), facets=facets(obs))
            else:
                self.log.emit("obs_change", st, facet="event", new={"name": name, "attrs": jsonable(attrs)})
        self._prev_obs = obs

    def _error_once(self, key, why: str) -> None:
        if key in self._reported:
            return
        self._reported.add(key)
        self.log.emit("error", self.state or "-", why=why)


class BodyFaultSkill:
    """Skill ``body_fault`` of ``S_BODY_FAULT(f)`` (§2.6.3). It sends no game input. It decides the
    fault the machine entered the state for (``machine.subject``) from the fault record, in its first
    tick:

    * ``f.preconditions_ok`` false: the hold was not a trial (a pause, a settings page or a reload
      explains it; §2.6.3 retry rule). ``ctx.body.clear(f.name)``, a ``body.fault`` record with verdict
      ``not_counted``; status verified, decision ``cleared``. Goal selection then re-enters the
      interrupted state, whose skill commands the toggle afresh.
    * true: the failure is verified (the toggle's input path is broken outside the bot's control). A
      ``body.fault`` record with verdict ``verified`` and the evidence; the fault stays latched; status
      failed, decision ``verified`` (the table goes to ``S_SAFE_STOP(body_fault)``).
    * no fault (already gone): status verified, decision ``absent``.

    A ``Body.clear`` that is missing or raises leaves the fault latched: status failed, decision None
    (the table's catch-all goes to ``S_SAFE_STOP``)."""

    name = "body_fault"

    def __init__(self, machine: "MissionMachine") -> None:
        self._m = machine
        self._fault = None

    def start(self, ctx, obs: Observation, goal: Goal) -> None:
        self._fault = self._m.subject

    def tick(self, ctx, obs: Observation) -> SkillStatus:
        f = self._fault
        state = self._m.state
        if f is None:
            return SkillStatus("verified", "no undecided body fault (already cleared)",
                               {"decision": "absent", "preconditions_verified": False})
        rec = jsonable(f)
        name = getattr(f, "name", None)
        if not getattr(f, "preconditions_ok", False):
            clear = getattr(getattr(ctx, "body", None), "clear", None)
            if clear is None:
                ctx.log.emit("body.fault", state, verdict="not_counted", cleared=False, fault=rec,
                             why="ctx.body has no clear(): the fault stays latched")
                return SkillStatus("failed", "preconditions_ok false but Body.clear is not available",
                                   {"decision": None, "fault": name, "preconditions_verified": False})
            try:
                clear(name)
            except Exception as e:
                ctx.log.emit("body.fault", state, verdict="not_counted", cleared=False, fault=rec,
                             why=f"Body.clear raised {e!r}", traceback=traceback.format_exc())
                return SkillStatus("failed", f"Body.clear({name!r}) raised {e!r}",
                                   {"decision": None, "fault": name, "preconditions_verified": False})
            ctx.log.emit("body.fault", state, verdict="not_counted", cleared=True, fault=rec,
                         why="preconditions_ok false: the hold was not a trial (§2.6.3); cleared")
            return SkillStatus("verified", f"{name}: hold not a trial; cleared",
                               {"decision": "cleared", "fault": name, "preconditions_verified": False})
        ctx.log.emit("body.fault", state, verdict="verified", cleared=False, fault=rec, facets=facets(obs),
                     why="hold exceeded the E10 confirmation latency with every precondition observed")
        return SkillStatus("failed", f"{name}: verified toggle fault (input path broken outside the bot)",
                           {"decision": "verified", "kind": "body_fault", "fault": name,
                            "preconditions_verified": True})

    def timeout(self, ctx) -> float:
        return INF                              # the state's timeout is "tick" (decided in one tick)

    def abort(self, ctx) -> None:
        self._fault = None


def _n_of(rec) -> int:
    """The sample count ``n`` of a ui_timing record (0 when absent or malformed)."""
    try:
        return int(rec.get("n") or 0)
    except (TypeError, ValueError, AttributeError):
        return 0


def _finite(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _max_s(rec) -> float | None:
    if not isinstance(rec, dict):
        return None
    try:
        v = float(rec.get("max_s"))
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) and v >= 0 else None
