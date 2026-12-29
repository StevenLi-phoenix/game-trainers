"""Mission transition table, as data (docs/architecture.md §2.6.3, §3.8; package P8).

Everything the mission machine decides is in this module: the states and their skills, the
timeout derivation per state, the global preemptions, the goal-to-state selection, and every
transition (verified / failed / timeout / predicate) with its reason, plus the knowledge each
transition writes (§2.6.4). ``machine.py`` only evaluates these rows; it contains no sequencing.

Rows
----
``TABLE`` is one ``list[contracts.Transition]``:

* ``src == "*"``      global preemptions (§2.6.3 first table), evaluated first every tick, in order;
* ``src == "SELECT"`` goal-to-state selection (§2.6.3 "Goal-to-state selection"), evaluated in order
                      whenever a row's destination is ``SELECT``;
* ``src == "S_X"``    rows of state S_X for every argument; ``src == "S_X(arg)"`` rows of that
                      argument only. When a state with an argument has rows of its own for an ``on``
                      kind, they replace the generic rows of that kind.

Destinations: a state (``"S_X"`` or ``"S_X(arg)"``), ``SELECT`` (re-derive the state from the
observation and the goal) or ``END`` (the machine finishes).

Predicates are ``Pred`` objects: ``Callable[[Observation, Goal], bool]`` as §3.8 types them, with an
optional third argument ``pc`` (``PredCtx``) that the machine passes: the observation and goal at
state entry, the skill's last status, the knowledge store, the current state's spec. A predicate
that needs ``pc`` returns False without it.

Skill outcome conventions (for P9a / P9b skills)
------------------------------------------------
``SkillStatus.data`` keys the table reads:

* ``kind``                   failure kind, e.g. ``stuck``, ``offroad``, ``collision``, ``route_invalid``,
                             ``no_plan``, ``no_route``, ``no_hud``, ``precondition``, ``unknown_screen``,
                             ``route_infeasible`` (P3 LanePlanFailure: safe stop in every state),
                             ``signal_unobserved`` (rd34: held at a stop line whose signal the feed never
                             reported: safe stop in every state), ``no_acceptable_job`` (rd43, take_job only:
                             the positional walk past known-bad cancels found no card at its position:
                             S_GET_JOB's safe stop);
* ``preconditions_verified`` True when every precondition of the trial was observed true (§2.6.3:
                             "a trial counts only when all its preconditions are observed true").
                             Knowledge is written only for such trials;
* ``route``                  S_PLAN: the LaneRoute (verification of "LaneRoute exists": >= 1 span,
                             length > 0, not a LanePlanFailure; a plan-failure value is route_infeasible);
* ``infeasible``             with kind ``route_infeasible``: P3's evidence dict (logged with the stop);
* ``signal``                 with kind ``signal_unobserved``: OF36's evidence (prefab uid, semaphore id, the
                             feed's list), logged in full by the skill's ``signal_unobserved`` event; the
                             machine's records keep the scalars;
* (every key)                with kind ``no_acceptable_job``: the status data is the stop's evidence, logged in
                             full in the error record (rd43: the recorded list frames and the cancelled jobs'
                             ids, under keys take_job chooses); plain values (scalars, lists, dicts) as they
                             are, any other object by its type name;
* ``pose`` / ``poses_left``  S_ENTER_AREA / S_DELIVER for DELIVER: the goal pose tried (its key, distinct per
                             pose) and how many untried poses of the destination remain (0 -> cancel the job).
                             The set is every map goal pose of the destination, finite: the company mark
                             (spawn type 13) and each unload spot once per direction of its axis until OF39
                             settles the type's sense (rd56). A skill that does not report them (S_DELIVER's
                             deliver, a UI skill, does not know the pose) has the ones of the verified status
                             whose row entered the state directly (``PredCtx.arrival``: S_ENTER_AREA at the
                             pose it reached), so the learned key and the same-place test are per pose;
* ``key``                    optional explicit knowledge key (else derived from the goal);
* ``step``                   UI skills: the name of the UI step in progress (progress mark);
* ``trial``                  UI skills, on a running status (§2.6.3 "UI steps" rule 1): ``{step, screen, t}``,
                             an input sent on an idle screen whose effect is pending. The machine checks the
                             claim on the observation: a trial on an observation that is not idle
                             (``Observation.screen_idle`` False, or None: no decision yet) is a software
                             fault (an input on a busy screen, or without idle evidence);
* ``no_effect``              UI skills, on a running status (rule 3): ``{step, screen, t, why}``, idle on the
                             same screen (same class and reading) since the input: the counted trial failed.
                             In a state with ``idle_ends`` it fires the state's timeout row, except for
                             ``activate`` at a LIVE prompt (``StateSpec.live_activate``, rd15): no verdict
                             (the skill's ``no_dialog`` at the end of its window is);
* ``retarget``               S_DRIVE (P9b drive_leg): the goal_ident (as a list) the skill re-targeted its leg
                             to in place, e.g. after TripPlanner.check replaced a stop. The machine adopts it
                             as the visit's goal reference: the skill's own re-target is no GOAL_CHANGED;
                             a mission goal that differs from it is;
* ``series_left``            S_SLEEP (P9a): the cycles of the attended first-sleep series still to run
                             (§2.6.3 rd15; activate -> SLEEP_DIALOG -> 取消). A visit that reports it > 0 runs
                             the series, an experiment (``LiveActivate.series_key``);
* ``progress``               skill-timed states: any value; a value not reported before in this visit
                             restarts the progress watchdog (a value counts once: positive evidence);
* ``unheld``                 skill-timed states (rd57; the E8 timeouts of S_DRIVE, S_ENTER_AREA, S_EXIT_AREA,
                             S_RECOVER): the skill's own count of the unheld time (s) on its watchdog interval
                             (S_DRIVE: the current node interval; the area modes: the attempt). When reported,
                             the machine compares it, not its own time since the mark, with
                             ``Skill.timeout(ctx)``: time held by a rule hold in force does not count;
* ``expiry_fault``           the E8 states (rd63): an expiry is a check. At the tick its watchdog expires
                             (unheld time > the armed bound) the skill tests the fault classes at that tick:
                             one found, this key names it (``EXPIRY_FAULTS``: ``no_plan`` the fallback,
                             ``unbound_slow``, ``hold_not_in_force``, ``plant`` rd40's test from the timer's
                             start) and the bound stays as it expired, so the state's timeout row fires; none
                             found, the skill logs ``eta.record``, re-arms (``timeout(ctx)`` returns the new
                             bound) and goes on, and the machine sees no expiry;
* ``at_goal``                S_EXIT_AREA (rd74; P9b exit_area): True when the exit verified at a start whose
                             gate node is a goal node of the next leg (its leg is empty, P9b EmptyLeg): with an
                             area goal the next state is S_ENTER_AREA, not selection (S_PLAN would route past
                             the gate and back);
* ``file``                   S_IDENT: the experiment file written;
* ``decision``               S_BODY_FAULT: ``cleared`` / ``absent`` (the trial did not count) or
                             ``verified`` (the toggle's input path is broken).

Structured causes (for skills that read the event log)
------------------------------------------------------
A row whose consequence a skill reads back from the event log carries a cause (``CAUSES``): its
``transition`` record has the field ``cause`` (a name, one of the ``CAUSE_*`` constants) and the cause's
own fields, so the skill matches on a field, never on the row's ``why`` or ``predicate`` text. The
fields are computed on the observation the row fired on (for a SELECT row, the record ``from`` SELECT).

* ``cause == "dest_known_bad"`` (``CAUSE_DEST_KNOWN_BAD``, §3.4 rd29 / rd43): SELECT -> S_CANCEL_JOB,
  the accepted job's destination is known bad by its telemetry ids. ``dest`` is its ``bad_destinations``
  key (``company.id@city.id``). take_job reads it to take the card after the cancelled one (rd43).

Timeouts (§2.6.3 "timeout (derived)" and "UI steps", §4.2 rows "UI step end, OCR period, load time"
and "T_enter, T_deliver, T_sleep_ui, tow transition")
---------------------------------------------------------------------------------------------
A UI step ends on idle evidence, not on a duration (§2.6.3 "UI steps", rd9): in a state with
``idle_ends`` the skill's ``no_effect`` fires the timeout row (the destinations are the rows' own);
while the screen is busy (LOADING, changing, or progressing) the step waits. A duration bounds a step
only as a backstop, and only from a key that holds n >= 59 samples of one situation (§2.7 95/95,
Wilks): seeded and learned keys alike, ``ui.step`` never (``NEVER_BOUND``). Below that a busy phase
that never ends is not ended by the bot (OF28 (c)); the machine logs ``open_fact`` once.

``TimeoutSpec.kind``:

* ``step``  per UI step: the watchdog restarts at every progress mark, which needs positive evidence:
            a classified screen other than the last classified screen of the visit (UNKNOWN_SCREEN and
            PAUSE_EMPTY are one class, "no signature matched": a change within it, to it, or back to
            the same classified screen is OCR noise, not progress), or a step name the skill has not
            reported before in this visit, or a ``trial`` not reported before. Bound = max over ``alts``.
* ``total`` from state entry. Bound = max over ``alts`` of the sum of the keys in the alternative.
* ``skill`` ``Skill.timeout(ctx)``, derived by the skill (plan time x (1 + E8 bound), fill time,
            stop time from the model, ...), re-read every tick; a ``data["progress"]`` value not seen
            before in this visit restarts it (the §2.6.3 S_DRIVE progress watchdog). The E8 timeouts
            count only unheld time (rd57): a tick is held when the executed plan's binding names a rule
            hold in force at that tick (a C6 wall in a closed interval, the leg's stop_at_end or a goal
            wall, an observed vehicle's C2 requirement). The skill counts it (P9b) and reports
            ``data["unheld"]``; the machine compares that with the bound. Unheld time is never more than
            the total, so E8's 95/95 bound stays valid and no parameter is added. ``TimeoutSpec.check``
            (the E8 states, rd63): an expiry is a check, not a verdict. The bound is the running sample
            maximum, so every new record on a correct drive exceeds it; only evidence of a fault class at
            the expiry tick (``data["expiry_fault"]``) takes the failure exit, so the E8 timeouts apply from
            the first sample. An expiry the skill reports no fault for is no verdict: the machine fires no
            row and logs an error once (the skill did not check, or did not re-arm).
* ``tick``  decided in one tick (S_BODY_FAULT, §2.6.3 timeout column "decided in one tick"): a skill
            still running after its first tick has timed out. No duration is involved.
* ``none``  no timeout (S_HANDS_OFF: a person is at the game, F-HANDS).

``activate`` at a LIVE HUD prompt (§2.6.3, decision, rd15) is the exception to the idle
evidence rule: the world renders behind the prompt, so idle on the prompt is no evidence that the game
did nothing (OF28 (a), (d)). ``StateSpec.live_activate`` names the states (S_SLEEP, S_DELIVER), the
skill's activate steps, the screen that verifies them and the failure kind of the absent effect
(``no_dialog``). The skill judges the step by the window of the E10 key ``step:<S>@<prompt>|activate``
(``activate_key``): from the applied press to the first read of the expected screen; it folds every
arrival into the key and, only at n >= 59, fails ``no_dialog`` at the window's end. Below n >= 59 there
is no verdict: the hold continues, the step waits, ``open_fact`` once. The rows of that failure are the
state's failed rows (S_SLEEP: spot bad with every precondition verified; S_DELIVER: S_MENU). The machine,
for a trial of such a step on a LIVE observation until the expected screen is read: fires no row on the
skill's ``no_effect`` on the prompt; reads no ``step`` / ``total`` backstop (and the wait does not count
toward it afterwards); folds nothing; and treats ``no_dialog`` with no window (n < 59), or earlier than
the trial's ``t`` + the key's maximum, as a software fault (cause ``verdict_before_window``). NO_GAME
still preempts.

The attended first-sleep series (rd15, ``LiveActivate.series_key``) is an experiment, not a normal
visit: it runs from the first SLEEP_DIALOG of the visit (the arrival of an activate sent while the skill
reports cycles left) to the final one (the arrival of the activate sent with none left). That interval
counts toward no backstop (none is read while it runs) and is cut from the visit's duration, so the
``state:S_SLEEP@..`` sample is the normal flow the visit contains: entry -> first dialog, then final
dialog -> 确认 -> rest. A series without a final arrival (stopped early on the dialog) folds no sample.

Keys are ``ui_timing`` knowledge records (``data/ui_timing.json``, value ``max_s`` and ``n``), seeded
from the old run logs by ``scripts/ui_timing_seed.py`` and extended live by the machine (``step:<S>@..``,
``state:<S>@..``). An alternative with a missing key, or a key below n >= 59, is skipped; when no
alternative is complete the state has no duration bound (``open_fact``, once per run).

Provenance (U1): this module has no numeric constants. Timeouts come from ``ui_timing`` (§4.2,
E10, category M) or from the skills (§4.2 rows, categories M/I/R).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Callable

from ..contracts import Goal, LanePlanFailure, LaneRoute, Observation, SkillStatus, StopPlan, Transition
from . import goals as G

SELECT = "SELECT"
END = "END"
ANY = "*"

# ---------------------------------------------------------------------- facet values (§2.6.1)
NO_GAME, LOADING, RUNNING = "NO_GAME", "LOADING", "RUNNING"
PAUSED, LIVE = "PAUSED", "LIVE"
SETTINGS, NO_VEHICLE, JOB_LIST, RESULTS = "SETTINGS", "NO_VEHICLE", "JOB_LIST", "RESULTS"
DELIVERY_DIALOG, SLEEP_DIALOG = "DELIVERY_DIALOG", "SLEEP_DIALOG"
UNKNOWN_SCREEN, PAUSE_EMPTY, NOT_READ = "UNKNOWN_SCREEN", "PAUSE_EMPTY", "NOT_READ"
UNCLASSIFIED_SCREENS = frozenset({UNKNOWN_SCREEN, PAUSE_EMPTY, NOT_READ})
UNCLASSIFIED = "UNCLASSIFIED"     # the class of UNKNOWN_SCREEN and PAUSE_EMPTY: "no signature matched"


def screen_class(screen: str | None) -> str | None:
    """A screen reading's class (§2.6.3 "UI steps": UNKNOWN_SCREEN and PAUSE_EMPTY are one class).
    None for no reading (NOT_READ)."""
    if screen is None or screen == NOT_READ:
        return None
    return UNCLASSIFIED if screen in UNCLASSIFIED_SCREENS else screen


# ---------------------------------------------------------------------- predicates
@dataclass
class PredCtx:
    """What a predicate may read besides the observation and the goal (filled by the machine)."""
    entry: Observation | None = None          # observation at state entry
    entry_goal: Goal | None = None            # goal at state entry
    goal_ref: tuple | None = None             # goal_ident the visit works toward: the entry goal's, or the
                                              # skill's last reported ``retarget`` (GOAL_CHANGED compares to it)
    status: SkillStatus | None = None         # the skill's status this tick
    knowledge: Any = None                     # contracts.Knowledge
    spec: "StateSpec | None" = None           # the current state's spec
    arg: str | None = None                    # the current state's argument
    machine: Any = None                       # read-only: ident mode flags
    events: tuple = ()                        # events observed since state entry (this tick included)
    arrival: dict | None = None               # POSE_KEYS of the verified status whose row entered this state
                                              # directly (S_ENTER_AREA -> S_DELIVER: the pose reached, rd56)


class Pred:
    """A named predicate. ``p(obs, goal)`` or ``p(obs, goal, pc)``. ``&``, ``|``, ``~`` compose."""

    __slots__ = ("name", "fn")

    def __init__(self, name: str, fn: Callable[[Observation, Goal, PredCtx], bool]) -> None:
        self.name = name
        self.fn = fn

    def __call__(self, obs: Observation, goal: Goal | None = None, pc: PredCtx | None = None) -> bool:
        return bool(self.fn(obs, goal, pc if pc is not None else PredCtx()))

    def __and__(self, o: "Pred") -> "Pred":
        return Pred(f"({self.name} & {o.name})", lambda ob, g, pc: self.fn(ob, g, pc) and o.fn(ob, g, pc))

    def __or__(self, o: "Pred") -> "Pred":
        return Pred(f"({self.name} | {o.name})", lambda ob, g, pc: self.fn(ob, g, pc) or o.fn(ob, g, pc))

    def __invert__(self) -> "Pred":
        return Pred(f"~{self.name}", lambda ob, g, pc: not self.fn(ob, g, pc))

    def __repr__(self) -> str:
        return f"Pred({self.name})"


def P(name: str, fn: Callable[[Observation], bool]) -> Pred:
    """A predicate of the observation alone."""
    return Pred(name, lambda ob, g, pc: fn(ob))


def _st(pc: PredCtx) -> dict:
    return (pc.status.data or {}) if pc is not None and pc.status is not None else {}


def _events(ob: Observation, prefix: str):
    """Events of this tick's observation with a name prefix."""
    return [(n, a) for n, a in (ob.events or ()) if str(n).startswith(prefix)]


def _events_since_entry(ob: Observation, pc: PredCtx, prefix: str):
    """Events since state entry: an event is in exactly one observation, while the skill may
    report its verdict a tick later (the machine accumulates them in ``pc.events``)."""
    evs = pc.events if pc is not None and pc.events else (ob.events or ())
    return [(n, a) for n, a in evs if str(n).startswith(prefix)]


TRUE = Pred("true", lambda ob, g, pc: True)

# process / simulation / screen
IS_RUNNING = P("process=RUNNING", lambda ob: ob.process == RUNNING)
NOT_RUNNING = P("process!=RUNNING", lambda ob: ob.process != RUNNING)
NO_GAME_OR_LOADING = P("process in (NO_GAME, LOADING)", lambda ob: ob.process in (NO_GAME, LOADING))
IS_NO_GAME = P("process=NO_GAME", lambda ob: ob.process == NO_GAME)
IS_LIVE = P("sim=LIVE", lambda ob: ob.sim == LIVE)
IS_PAUSED = P("sim=PAUSED", lambda ob: ob.sim == PAUSED)
STOP_REQUESTED = P("stop_requested", lambda ob: bool(ob.stop_requested))


def SCREEN(*values: str) -> Pred:
    vs = frozenset(values)
    return P(f"screen in {sorted(vs)}" if len(vs) > 1 else f"screen={values[0]}", lambda ob: ob.screen in vs)


SETTINGS_OPEN = SCREEN(SETTINGS)
SETTINGS_CLOSED = P("screen read and != SETTINGS, or LIVE",
                    lambda ob: ob.sim == LIVE or (ob.screen != SETTINGS and ob.screen != NOT_READ))
SCREEN_CLASSIFIED = P("screen classified", lambda ob: ob.screen not in UNCLASSIFIED_SCREENS)


# place
def PLACE(*kinds: str) -> Pred:
    ks = frozenset(kinds)
    return P(f"place in {sorted(ks)}" if len(ks) > 1 else f"place={kinds[0]}", lambda ob: G.place_kind(ob) in ks)


ON_LANE = PLACE("ON_LANE")
ON_ROAD = PLACE(*G.ROAD_PLACES)
OFF_ROAD = PLACE("OFF_ROAD")
PLACE_UNKNOWN = PLACE("PLACE_UNKNOWN")
IN_AREA = PLACE(*G.AREA_PLACES)
IN_COMPANY = PLACE("IN_COMPANY")
AT_PUMP = PLACE("AT_PUMP")
AT_MARK = PLACE("AT_MARK")
PLACE_KNOWN = PLACE(*(G.ROAD_PLACES | G.AREA_PLACES))
RIG_IN_TRIGGER = P("rig_in_trigger", lambda ob: bool(ob.rig_in_trigger))
PLACE_CHANGED = Pred("place changed since entry",
                     lambda ob, g, pc: pc.entry is not None
                     and (G.place_kind(ob), repr(ob.place_ref)) != (G.place_kind(pc.entry), repr(pc.entry.place_ref)))

# vehicle / mission
JOB_ACTIVE = P("job_active", G.job_active)
CRASH = P("event player.fined{crash} or collision observed",
          lambda ob: any((a or {}).get("fine.offence") == "crash" or (a or {}).get("offence") == "crash"
                         for _, a in _events(ob, "player.fined"))
          or bool(G.vval(ob, "collision", default=False)))
DELIVERED = Pred("event job.delivered since entry", lambda ob, g, pc: bool(_events_since_entry(ob, pc, "job.delivered")))
CANCELLED = Pred("event job.cancelled, or job_active 1 -> 0 since entry",
                 lambda ob, g, pc: bool(_events_since_entry(ob, pc, "job.cancelled"))
                 or (pc.entry is not None and G.job_active(pc.entry) and not G.job_active(ob)))
REST_UP = Pred("rest_left > rest_left at entry",
               lambda ob, g, pc: pc.entry is not None
               and _num(G.mval(ob, "rest_left", "rest_stop")) > _num(G.mval(pc.entry, "rest_left", "rest_stop")))
FUEL_UP = Pred("fuel > fuel at entry",
               lambda ob, g, pc: pc.entry is not None
               and _num(G.mval(ob, "fuel")) > _num(G.mval(pc.entry, "fuel")))
STOPPED_HELD = P("v = 0 (estimator standstill) and parking brake",
                 lambda ob: G.standstill(ob) is True and G.parking_brake(ob))


def _num(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return float("nan")                      # comparisons with nan are False: not verified


# goal
def GOAL(*kinds: str) -> Pred:
    ks = frozenset(kinds)
    return Pred(f"goal in {sorted(ks)}" if len(ks) > 1 else f"goal={kinds[0]}",
                lambda ob, g, pc: g is not None and g.kind in ks)


GOAL_AREA_HERE = Pred("rig inside the goal's area", lambda ob, g, pc: g is not None and G.goal_area_here(ob, g))
AREA_GOAL = GOAL("SLEEP_AT", "REFUEL_AT", "DELIVER")


def goal_ident(g: Goal | None):
    """Identity of a goal for change detection: kind plus the stop / destination key."""
    if g is None:
        return None
    t = g.target
    if isinstance(t, StopPlan):
        return g.kind, G.stop_key(t), t.kind
    if isinstance(t, G.DeliverTarget):
        return g.kind, t.key
    return g.kind, None


GOAL_CHANGED = Pred("mission goal changed since entry (or since the skill's own re-target)",
                    lambda ob, g, pc: pc.entry_goal is not None and goal_ident(g) != (
                        pc.goal_ref if pc.goal_ref is not None else goal_ident(pc.entry_goal)))

# skill status
def KIND(*kinds: str) -> Pred:
    ks = frozenset(kinds)
    return Pred(f"status kind in {sorted(ks)}" if len(ks) > 1 else f"status kind={kinds[0]}",
                lambda ob, g, pc: _st(pc).get("kind") in ks)


PRECOND = Pred("preconditions verified", lambda ob, g, pc: _st(pc).get("preconditions_verified") is True)

# A software fault is not an observation about the world: a skill's start / tick raised or returned no
# SkillStatus, no skill is registered for the state, or a table predicate raised. The machine makes the
# status (kind SOFTWARE_FAULT, the traceback in the error record); no skill reports this kind itself, and
# no verified-failure row may see it: every state's first failed row takes it to the safe stop.
SOFTWARE_FAULT = "software_fault"
IS_SOFTWARE_FAULT = KIND(SOFTWARE_FAULT)
SOFTWARE_FAULT_STOP = "S_SAFE_STOP(software_fault)"


# "LaneRoute exists" means a route the executor can follow: a contracts.LaneRoute with at least one lane
# span and a finite length above 0. P3 returns a plan it cannot make as a value, contracts.LanePlanFailure (a
# LaneRoute subclass with no spans, length 0 and the evidence in `failure`), so a non-None route proves
# nothing. A route that fails this test is a plan failure; its evidence is logged with the safe stop.
def route_failure(route) -> dict | None:
    """The plan-failure evidence of a LaneRoute value, or None when `route` is a drivable LaneRoute or no
    LaneRoute at all (None: no route was made, the "no_route" case). A LanePlanFailure gives its own
    evidence (P3's `failure`: kind no_lane_band / no_lane_plan, the items and their error terms); any other
    LaneRoute without a span or a positive finite length gives its span count and length."""
    if not isinstance(route, LaneRoute):
        return None
    if isinstance(route, LanePlanFailure):
        return {"source": "LanePlanFailure", "steps": [list(s) for s in (route.steps or [])],
                **dict(route.failure or {})}
    n, length = len(route.spans or ()), route.length
    if n == 0 or not (isinstance(length, (int, float)) and math.isfinite(length) and length > 0):
        return {"source": "LaneRoute", "kind": "empty_route", "spans": n, "length": length}
    return None


def drivable_route(route) -> bool:
    return isinstance(route, LaneRoute) and route_failure(route) is None


def plan_failure_evidence(data: dict | None) -> dict | None:
    """The evidence a skill's status carries for an infeasible route: the skill's own `infeasible` dict
    (P9b's Planning.infeasible, from P3's LanePlanFailure), else the failure of the LaneRoute in `route`."""
    d = data or {}
    ev = d.get("infeasible")
    if isinstance(ev, dict) and ev:
        return dict(ev)
    return route_failure(d.get("route"))


ROUTE_READY = Pred("LaneRoute exists (a LaneRoute with >= 1 span and length > 0; a LanePlanFailure is not one)",
                   lambda ob, g, pc: drivable_route(_st(pc).get("route")))
# A route the map and the identified model do not admit (P3's LanePlanFailure: no lane keeps a band,
# OF27, or no lane continues at a join). Planning is a function of the map, the ego lane, the goal and the
# model's error bounds; no state of this table changes the map or the model, so a re-plan repeats the
# same inputs and the same failure, and a manoeuvre (turn around, recover) is not a remedy for a map
# verdict. Every state's second failed row (after the software fault) takes it to the safe stop, with the
# evidence logged. It matches the kind P9b reports and a skill status whose route is a plan failure (a
# "verified" claim with a LanePlanFailure, turned into kind "unverified" by the machine, included).
ROUTE_INFEASIBLE = "route_infeasible"
ROUTE_INFEASIBLE_STOP = "S_SAFE_STOP(route_infeasible)"
IS_ROUTE_INFEASIBLE = Pred(f"route infeasible (status kind={ROUTE_INFEASIBLE}, or its route is a plan failure)",
                           lambda ob, g, pc: _st(pc).get("kind") == ROUTE_INFEASIBLE
                           or route_failure(_st(pc).get("route")) is not None)
# A stop line closed only by a mapped signal the traffic feed never reported (§2.4.2 rd34, §6.1, OF36:
# P6 executor.SignalUnobserved, raised by the driving skills). Waiting adds nothing: a gathered light
# appears on the first tick it is in range, so no state of this table makes the signal observable; a
# recovery or a re-plan is no remedy either. Every state's third failed row (after the software fault and
# the infeasible route) takes it to the safe stop, nothing is written to knowledge, and the evidence is the
# skill's ``signal_unobserved`` event.
SIGNAL_UNOBSERVED = "signal_unobserved"
SIGNAL_UNOBSERVED_STOP = "S_SAFE_STOP(signal_unobserved)"
IS_SIGNAL_UNOBSERVED = KIND(SIGNAL_UNOBSERVED)
# take_job's positional walk past known-bad cancels (§3.4 "Job selection", rd43). After an acceptance at list
# position i that ended in S_CANCEL_JOB because the job's ids showed a known-bad destination (SELECT's
# JOB_ACTIVE & DEST_KNOWN_BAD row, then S_CANCEL_JOB's ENTRY_DEST_KNOWN_BAD row, which learns nothing), the
# next take_job accepts the card at i + 1. With no card at that position every card was tried and cancelled:
# a further cancel is a penalty and a clock jump with no deliverable outcome. The S_MENU retry is no remedy
# either: take_job reads its position from the event log, so it starts at the same position and fails the
# same way, and the retry's no-progress guard would end the run under the wrong cause one visit later. So
# S_GET_JOB's first failed row of its own (after the three of every state, before the S_MENU retry and its
# guard) takes it to the safe stop. Nothing is written to knowledge: every destination of the walk was
# already recorded. The bound on the walk is the list's own card count (take_job's); the table adds no
# count. The error record carries the status data in full (FULL_EVIDENCE_KINDS, stop_evidence).
NO_ACCEPTABLE_JOB = "no_acceptable_job"
NO_ACCEPTABLE_JOB_STOP = "S_SAFE_STOP(no_acceptable_job)"
IS_NO_ACCEPTABLE_JOB = KIND(NO_ACCEPTABLE_JOB)
FULL_EVIDENCE_KINDS = frozenset({NO_ACCEPTABLE_JOB})


def _plain(v):
    """A JSON-plain copy: scalars as they are, lists / tuples / dicts element by element, any other object by
    its type name (as the machine's scalar summary names one)."""
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    if isinstance(v, dict):
        return {str(k): _plain(x) for k, x in v.items()}
    return f"<{type(v).__name__}>"


def stop_evidence(data: dict | None) -> dict | None:
    """The evidence an error record (effect ``report_error``) carries in full: an infeasible route's
    (plan_failure_evidence), else, for a status kind in FULL_EVIDENCE_KINDS, the status data itself."""
    ev = plan_failure_evidence(data)
    if ev is not None:
        return ev
    d = data or {}
    return _plain(d) if d.get("kind") in FULL_EVIDENCE_KINDS else None


# An E8 expiry is a check, not a verdict (rd63): the fault classes the skill tests at the expiry tick (rd57's
# list; P9b's check). The timeout rows of the E8 states fire only on one of them.
EXPIRY_FAULTS = frozenset({"no_plan", "unbound_slow", "hold_not_in_force", "plant"})
EXPIRY_FAULT = Pred(f"the expiry's check found a fault class (expiry_fault in {sorted(EXPIRY_FAULTS)}, rd63)",
                    lambda ob, g, pc: _st(pc).get("expiry_fault") in EXPIRY_FAULTS)

POSE_KEYS = ("pose", "poses_left")


def visit_pose(data: dict | None, arrival: dict | None) -> dict:
    """The goal pose a visit works at and the untried poses left (POSE_KEYS): the skill's own report, else
    the arrival's (rd56: S_DELIVER's deliver does not know the pose S_ENTER_AREA reached)."""
    d, a = data or {}, arrival or {}
    return {k: d[k] if k in d else a.get(k) for k in POSE_KEYS}


def _pose(pc: PredCtx) -> dict:
    return visit_pose(_st(pc), pc.arrival if pc is not None else None)


AT_GOAL = Pred("the exit ended at a start whose gate node is a goal node (at_goal, rd74)",
               lambda ob, g, pc: _st(pc).get("at_goal") is True)
NO_POSE_LEFT = Pred("no untried goal pose left (of every map goal pose: the mark, each unload spot per direction, rd56)",
                    lambda ob, g, pc: _pose(pc).get("poses_left") == 0)
FILE_WRITTEN = Pred("experiment file written", lambda ob, g, pc: bool(_st(pc).get("file")))

# state flags (preemptions)
EXPECTS_PAUSE = Pred("state expects a pause", lambda ob, g, pc: pc.spec is not None and pc.spec.expects_pause)
EXPECTS_LOADING = Pred("state expects a load", lambda ob, g, pc: pc.spec is not None and pc.spec.expects_loading)
DRIVING_STATE = Pred("driving state", lambda ob, g, pc: pc.spec is not None and pc.spec.driving)
MOVING_STATE = Pred("state moves the rig", lambda ob, g, pc: pc.spec is not None and pc.spec.moves)

# knowledge / machine
def _known_bad_dest(o: Observation | None, pc: PredCtx) -> str | None:
    """The bad_destinations key of the job destination that ``o`` shows (the telemetry ids, as the machine
    derives the DELIVER target), when the store holds it; else None."""
    if o is None or pc.knowledge is None:
        return None
    t = G.job_destination(o, getattr(pc.machine, "ctx", None))
    if t is None:
        return None
    return t.key if t.key in (pc.knowledge.get("bad_destinations") or {}) else None


# §3.4 "No name is readable on the card yet" (rd29): until OF35, take_job accepts the first card, and the job's
# telemetry ids (company.id@city.id, the bad_destinations key) show its destination only after 接受任务. A
# destination known bad then goes to S_CANCEL_JOB, the existing response to an undeliverable place, before the
# drive instead of after it. Its SELECT row comes after the screen rows (a delivery dialogue shown at that
# destination delivers: it is deliverable now) and before every place row (the cancel needs no place). The
# cancel that follows learns nothing (ENTRY_DEST_KNOWN_BAD): the record exists and the cancel observed nothing
# about the destination, so no second evidence record is written.
DEST_KNOWN_BAD = Pred("job destination known bad (bad_destinations, by the telemetry ids)",
                      lambda ob, g, pc: _known_bad_dest(ob, pc) is not None)
ENTRY_DEST_KNOWN_BAD = Pred("job destination at state entry already known bad (bad_destinations)",
                            lambda ob, g, pc: _known_bad_dest(pc.entry, pc) is not None)
# The SELECT -> S_CANCEL_JOB record says why the cancel was entered as a field (rd43: take_job reads it to
# walk to the next card): the cause name and the destination's bad_destinations key.
CAUSE_DEST_KNOWN_BAD = "dest_known_bad"


def _cause_dest_known_bad(ob: Observation, g: Goal | None, pc: PredCtx) -> dict:
    return {"cause": CAUSE_DEST_KNOWN_BAD, "dest": _known_bad_dest(ob, pc)}


KNOWN_TOW_YARD = Pred("yard needed a tow before (tow_yards)",
                      lambda ob, g, pc: pc.knowledge is not None and G.place_uid(ob) is not None
                      and f"{G.place_uid(ob):x}" in pc.knowledge.get("tow_yards"))
IDENT_PENDING = Pred("--ident experiment pending",
                     lambda ob, g, pc: pc.machine is not None and getattr(pc.machine, "ident_pending", False))


# body faults (§3.7 BodyFault channel, §2.6.3 body-fault preemption)
def fault_id(f) -> tuple:
    """Identity of a latched fault: the toggle and the clock time its hold started. A toggle that
    latches again after ``Body.clear`` has a new ``t_hold`` and is a new fault."""
    return getattr(f, "name", None), getattr(f, "t_hold", None)


def oldest_undecided(ob: Observation, decided) -> object | None:
    """The oldest fault in ``body_faults`` (least ``t_hold``) not yet decided by S_BODY_FAULT."""
    fs = [f for f in (getattr(ob, "body_faults", None) or ()) if fault_id(f) not in decided]
    if not fs:
        return None
    return min(fs, key=lambda f: (_num(getattr(f, "t_hold", None)), str(getattr(f, "name", ""))))


def _decided(pc: PredCtx):
    return getattr(pc.machine, "decided_faults", ()) if pc is not None and pc.machine is not None else ()


def body_fault_subject(ob: Observation, pc: PredCtx) -> tuple[object | None, str | None]:
    """S_BODY_FAULT(f): f = the oldest undecided fault; the state argument is its toggle name."""
    f = oldest_undecided(ob, _decided(pc))
    return f, (None if f is None else str(getattr(f, "name", None)))


BODY_FAULT_UNDECIDED = Pred("body_faults holds an undecided fault",
                            lambda ob, g, pc: oldest_undecided(ob, _decided(pc)) is not None)
PB_FAULT = P("latched parkingbrake fault",
             lambda ob: any(getattr(f, "name", None) == "parkingbrake" for f in (getattr(ob, "body_faults", None) or ())))
STANDSTILL = P("v = 0 (estimator standstill)", lambda ob: G.standstill(ob) is True)


def DECISION(*values: str) -> Pred:
    vs = frozenset(values)
    return Pred(f"body-fault decision in {sorted(vs)}", lambda ob, g, pc: _st(pc).get("decision") in vs)


# ---------------------------------------------------------------------- states
@dataclass(frozen=True)
class TimeoutSpec:
    kind: str                                   # "step" | "total" | "skill" | "tick" | "none"
    alts: tuple[tuple[str, ...], ...] = ()
    why: str = ""
    check: bool = False                         # rd63: an expiry is a check; the rows need the skill's fault evidence


# ``activate`` at a LIVE HUD prompt (§2.6.3 "activate at a LIVE HUD prompt", decision, rd15)
ACTIVATE = "activate"              # the input's name in its E10 key (§5 E10 ``step:<S>@<prompt>|activate``)


def activate_key(state: str, prompt: str | None) -> str:
    """The E10 window key of ``activate`` at a LIVE prompt: ``step:<S>@<prompt>|activate`` (§5 E10), the
    prompt as its screen class (``screen_class``)."""
    return f"step:{base(state)}@{screen_class(prompt) or '-'}|{ACTIVATE}"


@dataclass(frozen=True)
class LiveActivate:
    """A state's ``activate`` at a LIVE HUD prompt (rd15): rule 3 does not judge it; its verdict is the
    end of the window of ``activate_key`` at n >= 59 (§2.6.3)."""
    steps: frozenset[str]              # the skill's step names of the activate hold (P9a: ``<flow>.activate``)
    expects: frozenset[str]            # the screen whose first classification is the effect (ends the window)
    verdict_kinds: frozenset[str] = frozenset()   # the skill's failure kinds that claim the effect is absent
    series_key: str | None = None      # status key: the attended series' cycles still to run (rd15; P9a)


@dataclass(frozen=True)
class StateSpec:
    name: str
    skill: str | None                           # §2.6.3 skill column (None: no skill, no input)
    timeout: TimeoutSpec
    expects_pause: bool = False                 # a PAUSED sim is part of this state's flow
    expects_loading: bool = False               # a LOADING process is this flow's effect (bounded by its timeout)
    driving: bool = False                       # OFF_ROAD preempts to S_RECOVER(offroad)
    moves: bool = False                         # a crash preempts to S_RECOVER(collision)
    preemptible: bool = True                    # False: no preemption (S_SAFE_STOP)
    idle_ends: bool = False                     # §2.6.3 "UI steps" rule 3: the skill's no_effect fires the timeout row
    live_activate: LiveActivate | None = None   # rd15: activate at a LIVE prompt, judged by its E10 window only
    doc: str = ""
    # the state's subject, chosen at entry from the observation: (object, argument). Used when a row's
    # destination names the state without an argument (S_BODY_FAULT -> S_BODY_FAULT(<toggle>)).
    subject: Callable[[Observation, "PredCtx"], tuple[object | None, str | None]] | None = None


def _ui_step(state: str, *flow_keys: str) -> TimeoutSpec:
    return TimeoutSpec("step", tuple((k,) for k in flow_keys) + ((f"step:{state}",),),
                       "idle evidence ends a step (§2.6.3 UI steps); backstop: the step's measured maximum, "
                       "only at n >= 59 samples of its situation")


# ``ui.step`` pools the latencies of different steps, so its maximum bounds none of them (§2.6.3 "UI
# steps", rd9): it is kept as a record and never read as a bound (no alternative names it).
NEVER_BOUND = frozenset({"ui.step"})


SKILL_TIMED = TimeoutSpec("skill", (), "derived by the skill (§2.6.3 timeout column)")
E8_TIMED = TimeoutSpec("skill", (), "T x (1 + E8 bound) of unheld time (rd57), derived and re-armed by the skill; "
                       "an expiry is a check: the failure exit only on evidence of a fault class (rd63)", check=True)

STATES: dict[str, StateSpec] = {s.name: s for s in [
    StateSpec("S_BOOT", "boot",
              TimeoutSpec("total", (("load",), ("state:S_BOOT",)),
                          "backstop only: the boot situation's measured maximum at n >= 59 (UI steps rule 4)"),
              expects_pause=True, expects_loading=True,
              doc="launch, dismiss dialogs, continue profile, 驾驶"),
    StateSpec("S_MENU", "menus", _ui_step("S_MENU", "menu.desktop_to_drive"), expects_pause=True, idle_ends=True,
              doc="classify the screen and act per screen"),
    StateSpec("S_UNKNOWN", "unknown", _ui_step("S_UNKNOWN"), expects_pause=True, idle_ends=True,
              doc="§2.6.1 unknown-state procedure: stop if moving, no UI input, re-read OCR, after the max "
                  "UI latency ui.wake() once, then the pause toggle only if paused"),
    StateSpec("S_HANDS_OFF", None, TimeoutSpec("none", (), "F-HANDS: a person is at the game; wait"),
              expects_pause=True, doc="no input while the settings pages are open"),
    StateSpec("S_GET_JOB", "take_job",
              _ui_step("S_GET_JOB", "quick_job.no_vehicle_to_list", "quick_job.accept_to_active"),
              expects_pause=True, expects_loading=True, idle_ends=True,
              doc="NO_VEHICLE -> 是, JOB_LIST -> choose -> 接受任务 -> confirm"),
    StateSpec("S_PLAN", "plan_trip", SKILL_TIMED, driving=True, moves=True,
              doc="route, lane DP, trip plan; timeout = measured compute budget"),
    StateSpec("S_DRIVE", "drive_leg", E8_TIMED, driving=True, moves=True,
              doc="executor, road mode; progress watchdog: unheld time on the node interval > predicted time to "
                  "the next route node x (1 + E8) (rd57: held time does not count), a check (rd63); no total "
                  "timeout"),
    StateSpec("S_ENTER_AREA", "enter_area", E8_TIMED, driving=True, moves=True,
              doc="area mode to the trigger, pump or mark; timeout = plan time-to-goal x (1 + E8), unheld time "
                  "only (rd57)"),
    StateSpec("S_SLEEP", "sleep",
              TimeoutSpec("total", (("sleep.engine_off_to_dialog", "sleep.confirm_to_rest"),
                                    ("state:S_SLEEP",)),
                          "idle evidence (UI steps); activate at the LIVE prompt: its window "
                          "step:S_SLEEP@<prompt>|activate at n >= 59, judged by the skill (rd15); backstop: "
                          "the measured flow, each key at n >= 59"),
              expects_pause=True, expects_loading=True, idle_ends=True,
              live_activate=LiveActivate(frozenset({"sleep.activate"}), frozenset({SLEEP_DIALOG}),
                                         frozenset({"no_dialog"}), series_key="series_left"),
              doc="engine off, PARK_HOLD, activate, confirm in SLEEP_DIALOG"),
    StateSpec("S_REFUEL", "refuel", SKILL_TIMED,
              doc="hold activate; timeout = (capacity - fuel) / fill rate measured in the first second"),
    StateSpec("S_DELIVER", "deliver",
              _ui_step("S_DELIVER", "deliver.prompt_to_dialog", "deliver.skip_to_delivered",
                       "deliver.delivered_to_results"),
              expects_pause=True, idle_ends=True,
              live_activate=LiveActivate(frozenset({"deliver.activate"}), frozenset({DELIVERY_DIALOG}),
                                         frozenset({"no_dialog"})),
              doc="activate at HUD_DELIVER, choose 跳过, confirm"),
    StateSpec("S_RESULTS", "results",
              _ui_step("S_RESULTS", "deliver.delivered_to_results", "results.continue_to_desktop"),
              expects_pause=True, expects_loading=True, idle_ends=True, doc="现在显示结果, then 继续"),
    StateSpec("S_EXIT_AREA", "exit_area", E8_TIMED, driving=True, moves=True,
              doc="area mode to the lane gates; turn-around; timeout = plan time x (1 + E8), unheld time only "
                  "(rd57)"),
    StateSpec("S_RECOVER", "recover", E8_TIMED, moves=True,
              doc="stop; learn the contact (yard obstacles); area-mode plan back to a lane; timeout = plan time "
                  "x (1 + E8), unheld time only (rd57)"),
    StateSpec("S_TOW", "tow",
              TimeoutSpec("total", (("tow.request_to_confirm", "tow.confirm_to_moved"),
                                    ("state:S_TOW",)),
                          "idle evidence (UI steps); backstop: the measured tow flow, each key at n >= 59"),
              expects_pause=True, expects_loading=True, idle_ends=True,
              doc="F7 -> 拖上道路; if greyed out -> service"),
    StateSpec("S_CANCEL_JOB", "cancel_job", _ui_step("S_CANCEL_JOB"), expects_pause=True, idle_ends=True,
              doc="Esc -> CURRENT_JOB -> 放弃 -> 是; then mark the destination bad"),
    StateSpec("S_BODY_FAULT", "body_fault", TimeoutSpec("tick", (), "decided in one tick (§2.6.3)"),
              expects_pause=True, expects_loading=True, subject=body_fault_subject,
              doc="preconditions_ok false: Body.clear(f.name), not counted; true: verified fault -> "
                  "S_SAFE_STOP(body_fault)"),
    StateSpec("S_SAFE_STOP", "safe_stop", SKILL_TIMED, expects_pause=True, preemptible=False,
              doc="normal stop, PARK_HOLD, release_all, pause; with a latched parkingbrake fault: normal "
                  "stop, release the brake at v = 0, pause; timeout = stop time from the model"),
    StateSpec("S_IDENT", "ident_live", SKILL_TIMED,
              doc="§5 live experiment (only with --ident <E>); timeout = the experiment's own duration"),
]}

# Skill names the P9 packages may use for the §2.6.3 skill column (P9a file listing).
SKILL_ALIASES: dict[str, tuple[str, ...]] = {
    "sleep": ("sleep_dialog",),
    "deliver": ("deliver_dialog",),
    "refuel": ("refuel_hold",),
}


# ---------------------------------------------------------------------- knowledge writes
@dataclass(frozen=True)
class Learn:
    """A knowledge record written when the transition fires (§2.6.4)."""
    kind: str
    key: Callable[[Observation, Goal, PredCtx], str | None]
    value: Callable[[Observation, Goal, PredCtx], dict]
    needs_preconditions: bool = True            # only a trial with all preconditions observed counts


def _entry_target(pc: PredCtx):
    return pc.entry_goal.target if pc is not None and pc.entry_goal is not None else None


def _stop_key(ob, g, pc):
    return _st(pc).get("key") or (G.stop_key(_entry_target(pc)) if isinstance(_entry_target(pc), StopPlan) else None)


def _stop_value(why):
    def f(ob, g, pc):
        t = _entry_target(pc)
        return {"poi": t.poi if isinstance(t, StopPlan) else None, "why": why,
                "kind": t.kind if isinstance(t, StopPlan) else None}
    return f


def _dest_pose_key(ob, g, pc):
    if _st(pc).get("key"):
        return _st(pc)["key"]
    t = _entry_target(pc)
    if not isinstance(t, G.DeliverTarget):
        return None
    pose = _pose(pc).get("pose")
    return t.key if pose is None else f"{t.key}#{pose}"


def _dest_pose_value(ob, g, pc):
    k = _dest_pose_key(ob, g, pc)
    prev = {}
    if pc.knowledge is not None and k is not None:
        prev = pc.knowledge.get("delivery_failures").get(k) or {}
    return {"count": int(prev.get("count", 0)) + 1}


def _yard_key(ob, g, pc):
    u = G.place_uid(ob)
    if u is None and pc.entry is not None:
        u = G.place_uid(pc.entry)
    return None if u is None else f"{u:x}"


def _dest_key(ob, g, pc):
    t = _entry_target(pc)
    return t.key if isinstance(t, G.DeliverTarget) else None


def _dest_value(ob, g, pc):
    t = _entry_target(pc)
    return t.legacy_entry() if isinstance(t, G.DeliverTarget) else {}


LEARN_BAD_REST = Learn("bad_rest_spots", _stop_key, _stop_value("no way in, or no sleep offered, with preconditions verified"))
LEARN_BAD_STATION = Learn("bad_stations", _stop_key, _stop_value("no way to the pump, or no refuel prompt at it"))
LEARN_DELIVERY_FAIL = Learn("delivery_failures", _dest_pose_key, _dest_pose_value)
LEARN_TOW_YARD = Learn("tow_yards", _yard_key, lambda ob, g, pc: {"why": "no way out of the yard"})
LEARN_BAD_DEST = Learn("bad_destinations", _dest_key, _dest_value, needs_preconditions=False)


# ---------------------------------------------------------------------- rows
TRANSITIONS: list[Transition] = []
LEARN: dict[Transition, Learn] = {}
EFFECTS: dict[Transition, tuple[str, ...]] = {}
# row -> its structured cause: (ob, g, pc) -> {"cause": CAUSE_*, <fields>} (module docstring, "Structured causes")
CAUSES: dict[Transition, Callable[[Observation, Goal | None, "PredCtx"], dict]] = {}
# effect "disagree:<name>": (predicate on the observation the row fired on, what the disagreement is)
DISAGREEMENTS: dict[str, tuple[Pred, str]] = {
    "at_mark": (AT_MARK, "the place facet reads AT_MARK (HUD_DELIVER on screen) while deliver found no prompt "
                         "(no_hud): P7's facet and P9a's skill disagree (rd65)"),
}
# Effects the machine applies when a row fires:
#   "serve_stop"  the entry goal's stop is served (goals skip it until the next trip plan);
#   "ident_done"  the --ident experiment has run;
#   "fault_decided"  the S_BODY_FAULT fault is decided: it never preempts again while latched;
#   "note:<key>"     record this failure's place (G_ rows, no-progress rule below);
#   "escalated:<key>" the escalation of that failure ran at this place;
#   "report:<key>"   log the repeat with the first occurrence's event-log id (error record);
#   "skip_stop"      the entry goal's stop is skipped for this run (as served; no knowledge written);
#   "drop_stop"      rd83: the entry goal's stop is dropped from this trip plan only (as served until the next
#                    plan): the mission bound ended its area search, not a verdict; no knowledge written;
#   "progress"       a goal step completed: the no-progress record is cleared;
#   "report_error"   log the failing status as an error record (evidence: stop_evidence);
#   "disagree:<name>" when DISAGREEMENTS[name]'s predicate holds on the observation the row fired on, log an
#                    error record (cause "facet_disagreement"): a facet and the skill's verdict disagree.


def T(src: str, on: str, pred: Pred | None, dst: str, why: str,
      learn: Learn | None = None, effects: tuple[str, ...] = (),
      cause: Callable[[Observation, Goal | None, "PredCtx"], dict] | None = None) -> Transition:
    tr = Transition(src=src, on=on, predicate=pred, dst=dst, why=why)
    TRANSITIONS.append(tr)
    if learn is not None:
        LEARN[tr] = learn
    if effects:
        EFFECTS[tr] = tuple(effects)
    if cause is not None:
        CAUSES[tr] = cause
    return tr


# ---------------------------------------------------------------------- no-progress escalation
# §2.6.3: retry counts are deleted; a trial counts once. A failure row that fires AGAIN under the same
# mission goal at the same place (goals.same_place: overlapping rig footprints when the skill reports them,
# else the same map region; an unknown region does not show that the rig left), after the path it chose
# the first time (recover, menus, re-plan, ...) ran, is evidence that this path does not make progress
# from here. The same holds for a verified row that leads back to where it came from without a goal step
# in between (S_UNKNOWN's two verified rows). The record key is the failure path: "<src>-><dst>" (the kinds and the
# timeout of one state that lead to the same state are one path), and the recovery alone for a row into
# S_RECOVER(...) (a second need of the same recovery at the same place, however it was detected:
# stuck -> recover (verified) -> plan -> drive -> stuck). ``G_`` registers such a row with two guards in
# front of it:
#   1. again where its escalation already ran  -> S_SAFE_STOP(no_progress)
#   2. again at the same place, same goal      -> the escalation (tow out / safe stop / skip the stop)
#   3. the row itself, which records the place (effect ``note:<key>``)
# The record is per goal; a goal-completing verified row (effect ``progress``) clears it.
NO_PROGRESS_STOP = "S_SAFE_STOP(no_progress)"
TOW_REPEAT = "S_TOW(repeat)"
FIRST, AGAIN, AGAIN_ESCALATED = "first", "again", "again_escalated"     # MissionMachine.repeat_level


def _level(pc: PredCtx, key: str, ob: Observation, g: Goal | None) -> str:
    return pc.machine.repeat_level(key, ob, g, pc.status) if pc is not None and pc.machine is not None else FIRST


def REPEAT(key: str) -> Pred:
    return Pred(f"again at the same place under the same goal [{key}]",
                lambda ob, g, pc: _level(pc, key, ob, g) in (AGAIN, AGAIN_ESCALATED))


def REPEAT_ESCALATED(key: str) -> Pred:
    return Pred(f"again where its escalation already ran [{key}]",
                lambda ob, g, pc: _level(pc, key, ob, g) == AGAIN_ESCALATED)


def _and(p: Pred | None, q: Pred) -> Pred:
    return q if p is None else p & q


def G_(src: str, on: str, pred: Pred | None, dst: str, why: str, esc: str, learn: Learn | None = None,
       effects: tuple[str, ...] = (), esc_effects: tuple[str, ...] = ()) -> Transition:
    key = dst if dst.split("(", 1)[0] == "S_RECOVER" else f"{src}->{dst}"
    if esc != NO_PROGRESS_STOP:
        T(src, on, _and(pred, REPEAT_ESCALATED(key)), NO_PROGRESS_STOP,
          f"{why}; again where its escalation ({esc}) already ran", effects=(f"report:{key}",))
    T(src, on, _and(pred, REPEAT(key)), esc, f"{why}; again at the same place under the same goal",
      effects=(f"report:{key}", f"escalated:{key}") + tuple(esc_effects))
    return T(src, on, pred, dst, why, learn=learn, effects=tuple(effects) + (f"note:{key}",))


# --- global preemptions (§2.6.3), in this order
T(ANY, "predicate", STOP_REQUESTED, "S_SAFE_STOP", "stop requested (data/STOP, F-STOP)")
T(ANY, "predicate", IS_NO_GAME | (NO_GAME_OR_LOADING & ~EXPECTS_LOADING), "S_BOOT",
  "process NO_GAME, or LOADING outside a flow whose effect is a load")
T(ANY, "predicate", SETTINGS_OPEN, "S_HANDS_OFF", "settings pages open: a person is at the game (F-HANDS)")
T(ANY, "predicate", IS_PAUSED & ~EXPECTS_PAUSE, "S_MENU", "paused and the active skill did not expect a pause")
G_(ANY, "predicate", CRASH & MOVING_STATE, "S_RECOVER(collision)", "crash fine or collision observed", TOW_REPEAT)
G_(ANY, "predicate", OFF_ROAD & DRIVING_STATE, "S_RECOVER(offroad)", "place OFF_ROAD while in a driving state",
   TOW_REPEAT)
T(ANY, "predicate", BODY_FAULT_UNDECIDED, "S_BODY_FAULT",
  "body_faults holds a fault not yet decided by S_BODY_FAULT (the oldest first)")

# --- goal-to-state selection (§2.6.3), in this order
T(SELECT, "predicate", GOAL("STOP"), "S_SAFE_STOP", "goal STOP")
T(SELECT, "predicate", NOT_RUNNING, "S_BOOT", "process not RUNNING")
T(SELECT, "predicate", SETTINGS_OPEN, "S_HANDS_OFF", "settings pages open")
T(SELECT, "predicate", SCREEN(NO_VEHICLE, JOB_LIST), "S_GET_JOB", "no own truck / job list shown: quick job (F-JOB)")
T(SELECT, "predicate", SCREEN(RESULTS), "S_RESULTS", "results screen shown")
T(SELECT, "predicate", SCREEN(DELIVERY_DIALOG) & GOAL("DELIVER"), "S_DELIVER", "delivery dialogue shown")
T(SELECT, "predicate", SCREEN(SLEEP_DIALOG) & GOAL("SLEEP_AT"), "S_SLEEP", "sleep dialogue shown")
T(SELECT, "predicate", IS_PAUSED, "S_MENU", "paused")
T(SELECT, "predicate", IDENT_PENDING & IS_LIVE, "S_IDENT", "--ident experiment pending (game LIVE)")
T(SELECT, "predicate", GOAL("GET_JOB"), "S_GET_JOB", "goal GET_JOB")
T(SELECT, "predicate", JOB_ACTIVE & DEST_KNOWN_BAD, "S_CANCEL_JOB",
  "the job's destination (telemetry ids) is known bad: cancel before the drive (§3.4 rd29)",
  cause=_cause_dest_known_bad)
T(SELECT, "predicate", PLACE_UNKNOWN, "S_UNKNOWN", "place unknown (map not loaded)")
T(SELECT, "predicate", OFF_ROAD, "S_RECOVER(offroad)", "off the paved area")
T(SELECT, "predicate", GOAL("SLEEP_AT") & GOAL_AREA_HERE & RIG_IN_TRIGGER, "S_SLEEP", "whole rig in the rest spot's trigger")
T(SELECT, "predicate", GOAL("REFUEL_AT") & GOAL_AREA_HERE & AT_PUMP, "S_REFUEL", "at the pump")
T(SELECT, "predicate", GOAL("DELIVER") & AT_MARK, "S_DELIVER", "at the delivery mark")
T(SELECT, "predicate", GOAL_AREA_HERE, "S_ENTER_AREA", "inside the goal's area (finish here)")
T(SELECT, "predicate", IN_AREA & KNOWN_TOW_YARD, "S_TOW", "in a yard that needed a tow before")
T(SELECT, "predicate", IN_AREA, "S_EXIT_AREA(yard)", "in a yard / car park with the goal elsewhere")
T(SELECT, "predicate", ON_ROAD, "S_PLAN", "on the road: plan the leg")
T(SELECT, "predicate", TRUE, "S_UNKNOWN", "no selection rule matched the observation")

# --- S_BOOT
T("S_BOOT", "verified", IS_RUNNING & IS_LIVE, SELECT, "RUNNING and LIVE")
T("S_BOOT", "predicate", IS_RUNNING & SCREEN(NO_VEHICLE, JOB_LIST), "S_GET_JOB", "no own truck: quick job (F-JOB)")
T("S_BOOT", "failed", None, "S_BOOT(relaunch)", "boot gave up: relaunch (quit_game, launch_game)")
T("S_BOOT", "timeout", None, "S_BOOT(relaunch)", "measured max load time exceeded: relaunch")
T("S_BOOT(relaunch)", "failed", None, "S_SAFE_STOP", "relaunch failed")
T("S_BOOT(relaunch)", "timeout", None, "S_SAFE_STOP", "relaunch exceeded the measured load time")

# --- S_MENU
T("S_MENU", "verified", IS_RUNNING & IS_LIVE, SELECT, "LIVE")
T("S_MENU", "predicate", SCREEN(NO_VEHICLE, JOB_LIST), "S_GET_JOB", "no own truck: quick job (F-JOB)")
T("S_MENU", "predicate", SCREEN(RESULTS), "S_RESULTS", "results screen shown")
G_("S_MENU", "failed", None, "S_UNKNOWN", "UNKNOWN_SCREEN or no menu action: unknown procedure (§2.6.1)",
   NO_PROGRESS_STOP)
G_("S_MENU", "timeout", None, "S_UNKNOWN", "no screen change within the max UI latency", NO_PROGRESS_STOP)

# --- S_UNKNOWN (§2.6.1 unknown-state procedure)
# The two verified rows lead back into goal selection / the menus, which can lead here again with no
# goal step in between (LIVE at a place the map cannot name: S_UNKNOWN -> S_MENU -> SELECT -> S_UNKNOWN);
# they are guarded like the failure rows.
G_("S_UNKNOWN", "verified", IS_RUNNING & IS_LIVE & PLACE_KNOWN, SELECT, "known place while LIVE", NO_PROGRESS_STOP)
G_("S_UNKNOWN", "verified", SCREEN_CLASSIFIED, "S_MENU", "the screen is classified again", NO_PROGRESS_STOP)
T("S_UNKNOWN", "failed", None, "S_SAFE_STOP", "still unknown after wake and pause toggle (full OCR logged)")
T("S_UNKNOWN", "timeout", None, "S_SAFE_STOP", "still unknown after the max UI latency per step")

# --- S_HANDS_OFF (no skill: the rows are evaluated on the observation alone)
T("S_HANDS_OFF", "verified", SETTINGS_CLOSED, "S_MENU", "settings closed")
T("S_HANDS_OFF", "failed", NOT_RUNNING, "S_BOOT", "the game left while the settings were open")
T("S_HANDS_OFF", "timeout", None, "S_MENU", "never fires: no timeout while a person is at the game (F-HANDS)")

# --- S_GET_JOB
T("S_GET_JOB", "verified", JOB_ACTIVE & IS_LIVE, SELECT, "job_active 0 -> 1 and LIVE", effects=("progress",))
T("S_GET_JOB", "failed", IS_NO_ACCEPTABLE_JOB, NO_ACCEPTABLE_JOB_STOP,
  "no card at the list position after known-bad cancels (§3.4 rd43): every card was tried and cancelled, and a "
  "further cancel is a penalty with no deliverable outcome; safe stop with the list frames and the cancelled "
  "jobs' ids logged", effects=("report_error",))
G_("S_GET_JOB", "failed", None, "S_MENU", "list empty or unparseable: menus, then goal selection retries",
   NO_PROGRESS_STOP)
G_("S_GET_JOB", "timeout", None, "S_MENU", "no UI progress within the max latency of the quick-job steps",
   NO_PROGRESS_STOP)

# --- S_PLAN
T("S_PLAN", "verified", ROUTE_READY, "S_DRIVE", "LaneRoute exists")
T("S_PLAN", "failed", KIND("trip_plan"), "S_SAFE_STOP(trip_plan)",
  "trip planner failed: driving without a trip plan would break the fuel and rest bounds (§2.7)",
  effects=("report_error",))
G_("S_PLAN", "failed", None, "S_EXIT_AREA(turn_around)", "no route ahead: turn around", TOW_REPEAT)
G_("S_PLAN", "timeout", None, "S_RECOVER(plan_timeout)", "measured compute budget exceeded: stop, re-establish, re-plan",
   TOW_REPEAT)

# --- S_DRIVE
T("S_DRIVE", "verified", IS_RUNNING & IS_LIVE & AREA_GOAL, "S_ENTER_AREA", "footprint in the goal approach region")
T("S_DRIVE", "verified", IS_RUNNING & IS_LIVE, SELECT, "leg end reached, goal is not an area")
T("S_DRIVE", "predicate", GOAL_CHANGED, SELECT, "the mission goal changed under the leg")
G_("S_DRIVE", "failed", KIND("stuck", "no_plan"), "S_RECOVER(stuck)", "stuck", TOW_REPEAT)
G_("S_DRIVE", "failed", KIND("offroad"), "S_RECOVER(offroad)", "off-road", TOW_REPEAT)
G_("S_DRIVE", "failed", KIND("collision"), "S_RECOVER(collision)", "collision", TOW_REPEAT)
G_("S_DRIVE", "failed", KIND("route_invalid"), "S_PLAN", "route invalid: re-plan", TOW_REPEAT)
G_("S_DRIVE", "failed", None, "S_RECOVER(stuck)", "drive failed", TOW_REPEAT)
G_("S_DRIVE", "timeout", EXPIRY_FAULT, "S_RECOVER(stuck)",
   "no progress: unheld time on the node interval > the predicted time to the next node x (1 + E8) (rd57), "
   "and the check found a fault class (rd63)", TOW_REPEAT)

# --- S_ENTER_AREA
T("S_ENTER_AREA", "verified", GOAL("SLEEP_AT") & RIG_IN_TRIGGER, "S_SLEEP", "whole rig in the trigger")
T("S_ENTER_AREA", "verified", GOAL("REFUEL_AT") & AT_PUMP, "S_REFUEL", "at the pump (HUD_REFUEL)")
T("S_ENTER_AREA", "verified", GOAL("DELIVER") & AT_MARK, "S_DELIVER", "at the mark (HUD_DELIVER)")
# rd83: the mission bound ended the area search (skill kind "area_bound": end cause bound, budget_rows or
# preempted): not a verdict (rd63). A rest or fuel spot is dropped from this trip plan only (the next candidate);
# the last delivery pose takes S_CANCEL_JOB(bound), which learns no bad destination; nothing is written.
T("S_ENTER_AREA", "failed", KIND("area_bound") & (GOAL("SLEEP_AT") | GOAL("REFUEL_AT")), SELECT,
  "the mission bound ended the search (rd83): not a verdict; the spot dropped from this plan only, nothing learned",
  effects=("drop_stop",))
T("S_ENTER_AREA", "failed", KIND("area_bound") & GOAL("DELIVER") & NO_POSE_LEFT, "S_CANCEL_JOB(bound)",
  "the mission bound ended the last delivery pose's search (rd83): the job is cancelled, not a verdict on the "
  "destination, nothing learned")
G_("S_ENTER_AREA", "failed", KIND("area_bound") & GOAL("DELIVER"), SELECT,
   "the mission bound ended this delivery pose's search (rd83): not a verdict, the next pose, nothing learned",
   NO_PROGRESS_STOP)
T("S_ENTER_AREA", "failed", GOAL("DELIVER") & NO_POSE_LEFT, "S_CANCEL_JOB",
  "no HUD_DELIVER at every map goal pose of the destination (the mark and each unload spot in both directions "
  "until OF39, rd56: a finite set)", learn=LEARN_DELIVERY_FAIL)
G_("S_ENTER_AREA", "failed", GOAL("DELIVER"), SELECT, "goal pose failed: the next pose", NO_PROGRESS_STOP,
   learn=LEARN_DELIVERY_FAIL)
G_("S_ENTER_AREA", "failed", GOAL("SLEEP_AT"), SELECT, "search proves no plan: rest spot bad", SELECT,
   learn=LEARN_BAD_REST, esc_effects=("skip_stop",))
G_("S_ENTER_AREA", "failed", GOAL("REFUEL_AT"), SELECT, "search proves no plan: station bad", SELECT,
   learn=LEARN_BAD_STATION, esc_effects=("skip_stop",))
G_("S_ENTER_AREA", "failed", None, SELECT, "enter area failed", NO_PROGRESS_STOP)
G_("S_ENTER_AREA", "timeout", EXPIRY_FAULT, "S_RECOVER(stuck)",
   "unheld time > plan time-to-goal x (1 + E8) (rd57), and the check found a fault class (rd63)", TOW_REPEAT)
T("S_ENTER_AREA(pump)", "verified", AT_PUMP, "S_REFUEL(pump)", "at the pump pose (HUD_REFUEL)")
T("S_ENTER_AREA(pump)", "failed", KIND("area_bound"), SELECT,
  "the mission bound ended the search (rd83): not a verdict; the station dropped from this plan only, nothing "
  "learned", effects=("drop_stop",))
G_("S_ENTER_AREA(pump)", "failed", None, SELECT, "no way to the pump pose: station bad", SELECT,
   learn=LEARN_BAD_STATION, esc_effects=("skip_stop",))

# --- S_SLEEP
T("S_SLEEP", "verified", REST_UP, SELECT, "rest_stop > value at entry", effects=("serve_stop", "progress"))
G_("S_SLEEP", "failed", KIND("precondition"), "S_ENTER_AREA", "a precondition was not observed: not a trial", SELECT,
   esc_effects=("skip_stop",))
T("S_SLEEP", "failed", PRECOND, SELECT, "no SLEEP_DIALOG at the end of the activate window (no_dialog, n >= 59) "
  "with every precondition verified: spot bad", learn=LEARN_BAD_REST)
G_("S_SLEEP", "failed", None, "S_MENU", "sleep UI failure", NO_PROGRESS_STOP)
T("S_SLEEP", "timeout", PRECOND, SELECT, "no sleep within the measured flow (n >= 59), preconditions verified: "
  "spot bad", learn=LEARN_BAD_REST)
G_("S_SLEEP", "timeout", None, "S_MENU", "idle without effect, or the measured flow exceeded (n >= 59)",
   NO_PROGRESS_STOP)

# --- S_REFUEL
T("S_REFUEL", "verified", FUEL_UP, SELECT, "fuel increased at the pump", effects=("serve_stop", "progress"))
G_("S_REFUEL", "failed", KIND("no_hud"), "S_ENTER_AREA(pump)", "no HUD_REFUEL: once more with the pump pose goal",
   SELECT, esc_effects=("skip_stop",))
G_("S_REFUEL", "failed", None, SELECT, "refuel failed: station bad", SELECT, learn=LEARN_BAD_STATION,
   esc_effects=("skip_stop",))
T("S_REFUEL", "timeout", FUEL_UP, SELECT, "fill time bound reached with fuel added", effects=("serve_stop", "progress"))
G_("S_REFUEL", "timeout", None, SELECT, "fill time bound reached, no fuel added: station bad", SELECT,
   learn=LEARN_BAD_STATION, esc_effects=("skip_stop",))
G_("S_REFUEL(pump)", "failed", None, SELECT, "no HUD_REFUEL at the pump pose either: station bad", SELECT,
   learn=LEARN_BAD_STATION, esc_effects=("skip_stop",))

# --- S_DELIVER
T("S_DELIVER", "verified", SCREEN(RESULTS) | DELIVERED, "S_RESULTS", "RESULTS screen or job.delivered",
  effects=("progress",))
# rd65: no HUD_DELIVER at this pose goes to S_ENTER_AREA, whose targets exclude the learned poses (P9b
# _delivery_poses), so it drives to the next one: the other sense of an rd56 pair, the next spot, or the mark.
# Not SELECT: SELECT chooses from facets and goals and holds no memory of attempts, so where the place still
# reads AT_MARK it re-entered S_DELIVER at the same pose. SELECT's AT_MARK row stays; AT_MARK read with deliver's
# no_hud is a disagreement of P7's facet and P9a's skill, logged as evidence ("disagree:at_mark").
T("S_DELIVER", "failed", KIND("no_hud") & NO_POSE_LEFT, "S_CANCEL_JOB",
  "no HUD_DELIVER at every map goal pose of the destination (the mark and each unload spot in both directions "
  "until OF39, rd56: a finite set)", learn=LEARN_DELIVERY_FAIL, effects=("disagree:at_mark",))
G_("S_DELIVER", "failed", KIND("no_hud"), "S_ENTER_AREA",
   "no HUD_DELIVER at this pose: the pose learned, S_ENTER_AREA to the next untried one (rd65)", NO_PROGRESS_STOP,
   learn=LEARN_DELIVERY_FAIL, effects=("disagree:at_mark",), esc_effects=("disagree:at_mark",))
G_("S_DELIVER", "failed", None, "S_MENU", "delivery UI failure, or no DELIVERY_DIALOG at the end of the activate "
   "window (no_dialog, n >= 59)", NO_PROGRESS_STOP)
G_("S_DELIVER", "timeout", None, "S_MENU", "idle without effect, or a step's maximum exceeded (n >= 59)",
   NO_PROGRESS_STOP)

# --- S_RESULTS
T("S_RESULTS", "verified", (IS_LIVE & ~SCREEN(RESULTS)) | SCREEN(NO_VEHICLE), SELECT,
  "LIVE and not RESULTS, or NO_VEHICLE (quick job ended)", effects=("progress",))
G_("S_RESULTS", "failed", None, "S_MENU", "results UI failure", NO_PROGRESS_STOP)
G_("S_RESULTS", "timeout", None, "S_MENU", "no UI progress within the max latency", NO_PROGRESS_STOP)

# --- S_EXIT_AREA
T("S_EXIT_AREA", "verified", AT_GOAL & AREA_GOAL, "S_ENTER_AREA",
  "the exit ended at a start whose gate node is a goal node: its leg is empty, enter the goal's area (rd74)")
T("S_EXIT_AREA", "verified", ON_LANE, SELECT, "ON_LANE with the rig aligned")
G_("S_EXIT_AREA", "failed", KIND("area_bound"), "S_TOW",
   "the mission bound ended the search (rd83): tow, not a verdict, nothing learned", TOW_REPEAT)
G_("S_EXIT_AREA", "failed", IN_COMPANY, "S_TOW", "no plan out of the yard: tow (yard learned)", TOW_REPEAT,
   learn=LEARN_TOW_YARD)
G_("S_EXIT_AREA", "failed", None, "S_TOW", "no plan: tow", TOW_REPEAT)
G_("S_EXIT_AREA", "timeout", EXPIRY_FAULT, "S_TOW",
   "unheld time > plan time x (1 + E8) (rd57), and the check found a fault class (rd63): tow", TOW_REPEAT)

# --- S_RECOVER
T("S_RECOVER", "verified", ON_LANE, SELECT, "back on a lane")
G_("S_RECOVER", "failed", KIND("area_bound"), "S_TOW",
   "the mission bound ended the search (rd83): tow, not a verdict, nothing learned", TOW_REPEAT)
G_("S_RECOVER", "failed", None, "S_TOW", "no plan back to a lane: tow", TOW_REPEAT)
G_("S_RECOVER", "timeout", EXPIRY_FAULT, "S_TOW",
   "unheld time > plan time x (1 + E8) (rd57), and the check found a fault class (rd63): tow", TOW_REPEAT)

# --- S_TOW
T("S_TOW", "verified", PLACE_CHANGED & PLACE_KNOWN, SELECT, "place changed to a mapped place")
G_("S_TOW", "failed", None, "S_MENU", "tow UI failure", NO_PROGRESS_STOP)
G_("S_TOW", "timeout", None, "S_MENU", "no teleport within E10 + measured tow transition", NO_PROGRESS_STOP)
T(TOW_REPEAT, "failed", None, "S_SAFE_STOP(tow_unavailable)",
  "tow out of a place where the recovery path failed again is unavailable: nothing left to try")
T(TOW_REPEAT, "timeout", None, "S_SAFE_STOP(tow_unavailable)",
  "no teleport within E10 + measured tow transition: tow unavailable")

# --- S_CANCEL_JOB
T("S_CANCEL_JOB", "verified", CANCELLED & ENTRY_DEST_KNOWN_BAD, SELECT,
  "job.cancelled; its destination was already known bad (§3.4 rd29): nothing new to learn", effects=("progress",))
T("S_CANCEL_JOB(bound)", "verified", CANCELLED, SELECT,
  "job.cancelled after the mission bound ended the last pose's search (rd83): not a verdict, the destination "
  "is not learned", effects=("progress",))
T("S_CANCEL_JOB", "verified", CANCELLED, SELECT, "job.cancelled: destination marked bad", learn=LEARN_BAD_DEST,
  effects=("progress",))
G_("S_CANCEL_JOB", "failed", None, "S_MENU", "cancel UI failure", NO_PROGRESS_STOP)
G_("S_CANCEL_JOB", "timeout", None, "S_MENU", "no UI progress within the max latency", NO_PROGRESS_STOP)

# --- S_BODY_FAULT (§2.6.3, §3.7 BodyFault channel): decided once per fault
T("S_BODY_FAULT", "verified", DECISION("cleared", "absent"), SELECT,
  "preconditions_ok false: the trial did not count; Body.clear; goal selection re-enters the interrupted "
  "state", effects=("fault_decided",))
T("S_BODY_FAULT", "failed", DECISION("verified"), "S_SAFE_STOP(body_fault)",
  "verified toggle fault: the input path is broken outside the bot's control", effects=("fault_decided",))
T("S_BODY_FAULT", "failed", None, "S_SAFE_STOP(body_fault)", "body fault not decidable (clear refused)",
  effects=("fault_decided",))
T("S_BODY_FAULT", "timeout", None, "S_SAFE_STOP(body_fault)", "not decided in one tick", effects=("fault_decided",))

# --- S_SAFE_STOP
T("S_SAFE_STOP", "verified", NOT_RUNNING | (PB_FAULT & STANDSTILL & IS_PAUSED) | (~PB_FAULT & STOPPED_HELD), END,
  "v = 0 and parking brake; with a latched parkingbrake fault v = 0 and PAUSED (or no game to stop)")
T("S_SAFE_STOP", "failed", None, END, "safe stop failed: ending (inputs released by the skill)")
T("S_SAFE_STOP", "timeout", None, END, "stop time from the model exceeded: ending")

# --- S_IDENT
T("S_IDENT", "verified", FILE_WRITTEN, "S_SAFE_STOP", "experiment file written", effects=("ident_done",))
T("S_IDENT", "failed", None, "S_SAFE_STOP", "fine, damage or wheel lift: abort the experiment", effects=("ident_done",))
T("S_IDENT", "timeout", None, "S_SAFE_STOP", "the experiment's own duration exceeded", effects=("ident_done",))

# --- software faults (§2.6.3 unattended robustness), infeasible routes and unobserved signals (rd34): the
# first three failed rows of every state that has failed rows of its own (S_SAFE_STOP excluded: its failed
# row ends the run)
_SW_SRCS = list(dict.fromkeys(t.src for t in TRANSITIONS
                              if t.on == "failed" and t.src not in (ANY, SELECT)
                              and t.src.split("(", 1)[0] != "S_SAFE_STOP"))
_n_rows = len(TRANSITIONS)
for _src in _SW_SRCS:
    T(_src, "failed", IS_SOFTWARE_FAULT, SOFTWARE_FAULT_STOP,
      "software fault (exception, no skill, a predicate raised): not an observation about the world, "
      "so no manoeuvre and no knowledge; safe stop with the traceback logged", effects=("report_error",))
    T(_src, "failed", IS_ROUTE_INFEASIBLE, ROUTE_INFEASIBLE_STOP,
      "route infeasible (P3 LanePlanFailure): a verdict on the map and the identified model that no "
      "re-plan or manoeuvre changes; safe stop with P3's evidence logged", effects=("report_error",))
    T(_src, "failed", IS_SIGNAL_UNOBSERVED, SIGNAL_UNOBSERVED_STOP,
      "signal unobserved (§2.4.2 rd34, OF36): held at a stop line whose signal the feed never reported; "
      "waiting adds nothing, so no recovery and no knowledge; safe stop, the evidence in the skill's "
      "signal_unobserved event", effects=("report_error",))
TRANSITIONS[:] = TRANSITIONS[_n_rows:] + TRANSITIONS[:_n_rows]

TABLE: list[Transition] = list(TRANSITIONS)


# ---------------------------------------------------------------------- state names
def base(state: str) -> str:
    return state.split("(", 1)[0]


def arg(state: str) -> str | None:
    return state[state.index("(") + 1: state.rindex(")")] if "(" in state else None


def destinations(table: list[Transition] = TABLE) -> set[str]:
    return {t.dst for t in table}
