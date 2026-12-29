"""No-progress escalation (§2.6.3 single verified trials, no retry counts; table.G_).

A failure path that fires again under the same mission goal at the same place (overlapping rig
footprints, else the same map region) escalates: the second stuck after a verified recover tows out
(S_TOW(repeat)), a tow that is unavailable there stops safely, and the same failure where the escalation
already ran stops safely. A trip-planner failure stops safely with the failing status logged.

The bound test runs every state of the table in stationary worlds (the observation never changes, so
nothing outside the machine makes progress) and requires END, or a goal-completing row, within the
bound derived from the table: each guarded failure path fires at most twice per place and goal (the row,
then its escalation), and between two guarded firings the unguarded rows cannot revisit a machine
configuration without looping, so at most (#states + 1) of them run."""
from __future__ import annotations

import itertools

import pytest

from ets2bot.contracts import LaneRef, SkillStatus
from ets2bot.mission import goals as G
from ets2bot.mission import table as T

from p8_helpers import (  # noqa: F401 (repo_knowledge_untouched is a fixture)
    StubSkill,
    at,
    force_state,
    lane_route,
    machine,
    make_ctx,
    obs,
    rest_stop,
    transitions,
    repo_knowledge_untouched,
)

LANE_A = LaneRef("road", 5, 1, forward=True)
LANE_A2 = LaneRef("road", 5, 0, forward=False)   # the opposite direction of the same road item
LANE_B = LaneRef("road", 9, 1, forward=True)
DEST = {"company.id": "rt_log", "city.id": "bern", "company": "RT Log", "city": "伯尔尼"}
CRASH = (("player.fined", {"fine.offence": "crash", "fine.amount": 300}),)


def job(**kw):
    m = {"job_active": True, "destination": dict(DEST)}
    m.update(kw)
    return m


def square(x0: float, z0: float, side: float) -> list[list[float]]:
    return [[x0, z0], [x0 + side, z0], [x0 + side, z0 + side], [x0, z0 + side]]


def drive_world(**over):
    """Recover verifies on a lane, the planner always has a route, the leg fails with the kind in
    data (or runs when none), tow verifies on a place change."""
    s = {
        "boot": StubSkill("boot", verify=lambda o: o.process == "RUNNING" and o.sim == "LIVE"),
        "menus": StubSkill("menus", verify=lambda o: o.sim == "LIVE"),
        "plan_trip": StubSkill("plan_trip", verify=lambda o: True, data={"route": lane_route()}),
        "drive_leg": StubSkill("drive_leg", fail=lambda o: True, why_fail="stuck", data={"kind": "stuck"}),
        "recover": StubSkill("recover", verify=lambda o: o.place == "ON_LANE"),
        "tow": StubSkill("tow", verify=lambda o: o.place_ref == LANE_B),
        "exit_area": StubSkill("exit_area", verify=lambda o: o.place == "ON_LANE"),
        "safe_stop": StubSkill("safe_stop", verify=lambda o: True),
        "unknown": StubSkill("unknown", fail=lambda o: True),
    }
    s.update(over)
    return s


def drive(m, o, n, t0=1.0):
    t = t0
    for _ in range(n):
        m.step(at(o, t))
        t += 1.0
        if m.finished:
            break
    return t


def errors(ctx, text):
    return [r for r in ctx.log.records("error") if text in r["data"]["why"]]


# ----------------------------------------------------------------------------- the stuck loop
def test_second_stuck_at_the_same_place_after_a_verified_recover_tows(tmp_path):
    ctx = make_ctx(tmp_path)
    m = machine(ctx, drive_world())
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE_A)
    force_state(m, "S_DRIVE", o)
    drive(m, o, 5)
    tr = transitions(m)
    assert tr[:5] == [("S_DRIVE", "S_RECOVER(stuck)", "failed"), ("S_RECOVER(stuck)", "SELECT", "verified"),
                      ("SELECT", "S_PLAN", "predicate"), ("S_PLAN", "S_DRIVE", "verified"),
                      ("S_DRIVE", "S_TOW(repeat)", "failed")]
    rep = errors(ctx, "no progress")
    assert len(rep) == 1 and rep[0]["data"]["first"] and rep[0]["data"]["region"] == ["road", 5]
    first = [r for r in ctx.log.records("transition") if r["data"]["to"] == "S_RECOVER(stuck)"][0]
    assert rep[0]["data"]["first"] == [first["id"]]       # cites the first occurrence


def test_the_other_lane_of_the_same_item_is_the_same_place(tmp_path):
    ctx = make_ctx(tmp_path)
    m = machine(ctx, drive_world())
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE_A)
    force_state(m, "S_DRIVE", o)
    m.step(at(o, 1.0))
    assert m.state == "S_RECOVER(stuck)"
    o2 = at(o, 2.0, place_ref=LANE_A2)
    drive(m, o2, 3, 2.0)
    assert m.state == "S_TOW(repeat)"


def test_a_stuck_at_another_place_recovers_again(tmp_path):
    ctx = make_ctx(tmp_path)
    m = machine(ctx, drive_world())
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE_A)
    force_state(m, "S_DRIVE", o)
    m.step(at(o, 1.0))
    ob = at(o, 2.0, place_ref=LANE_B)
    drive(m, ob, 3, 2.0)                                  # recover -> plan -> drive -> stuck at B
    tr = transitions(m)
    assert tr[-1] == ("S_DRIVE", "S_RECOVER(stuck)", "failed") and tr.count(tr[-1]) == 2
    assert "S_TOW(repeat)" not in [d for _, d, _ in tr] and not errors(ctx, "no progress")


def test_footprints_decide_the_place_when_both_are_reported(tmp_path):
    # the same road item, disjoint footprints: two places
    fp = {"fp": square(0.0, 0.0, 2.0)}
    leg = StubSkill("drive_leg", fail=lambda o: True, why_fail="stuck", data=lambda o: {"kind": "stuck",
                                                                                         "footprint": [fp["fp"]]})
    ctx = make_ctx(tmp_path)
    m = machine(ctx, drive_world(drive_leg=leg))
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE_A)
    force_state(m, "S_DRIVE", o)
    m.step(at(o, 1.0))
    fp["fp"] = square(100.0, 0.0, 2.0)
    t = drive(m, o, 3, 2.0)                               # recover -> plan -> drive -> stuck
    assert transitions(m)[-1] == ("S_DRIVE", "S_RECOVER(stuck)", "failed")
    # different road items, an overlapping footprint (the item boundary): the same place
    fp["fp"] = square(1.0, 1.0, 2.0)
    drive(m, at(o, t, place_ref=LANE_B), 3, t)
    assert transitions(m)[-1] == ("S_DRIVE", "S_TOW(repeat)", "failed")


def test_tow_unavailable_stops_safely(tmp_path):
    ctx = make_ctx(tmp_path)
    m = machine(ctx, drive_world(tow=StubSkill("tow", fail=lambda o: True, why_fail="no tow here")))
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE_A)
    force_state(m, "S_DRIVE", o)
    drive(m, o, 10)
    tr = transitions(m)
    assert ("S_TOW(repeat)", "S_SAFE_STOP(tow_unavailable)", "failed") in tr
    assert m.finished
    # no tow skill registered is a software fault, not an unavailable tow
    ctx2 = make_ctx(tmp_path / "noskill")
    skills = drive_world()
    del skills["tow"]
    m2 = machine(ctx2, skills)
    force_state(m2, "S_DRIVE", o)
    drive(m2, o, 10)
    assert ("S_TOW(repeat)", T.SOFTWARE_FAULT_STOP, "failed") in transitions(m2)


def test_the_same_failure_where_the_tow_already_ran_stops(tmp_path):
    ctx = make_ctx(tmp_path)
    m = machine(ctx, drive_world())
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE_A)
    force_state(m, "S_DRIVE", o)
    t = drive(m, o, 5)
    assert m.state == "S_TOW(repeat)"
    ob = at(o, t, place_ref=LANE_B)                       # the tow moved the rig to B
    m.step(ob)
    assert transitions(m)[-2:] == [("S_TOW(repeat)", "SELECT", "verified"), ("SELECT", "S_PLAN", "predicate")]
    m.step(at(ob, t + 1))                                 # plan -> drive
    m.step(at(o, t + 2))                                  # back at A (the route leads there) and stuck again
    assert transitions(m)[-1] == ("S_DRIVE", "S_SAFE_STOP(no_progress)", "failed")


def test_a_new_goal_is_a_new_trial(tmp_path):
    trip = []
    ctx = make_ctx(tmp_path, trip=trip)
    m = machine(ctx, drive_world())
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE_A)
    force_state(m, "S_DRIVE", o)
    m.step(at(o, 1.0))
    assert m.goal.kind == "DELIVER"
    trip.append(rest_stop())                              # the trip planner now has a due rest stop
    drive(m, o, 3, 2.0)                                   # recover -> plan -> drive -> stuck at A again
    assert m.goal.kind == "SLEEP_AT"
    assert transitions(m)[-1] == ("S_DRIVE", "S_RECOVER(stuck)", "failed")
    assert not errors(ctx, "no progress")


def test_a_completed_goal_step_clears_the_record(tmp_path):
    ctx = make_ctx(tmp_path)
    m = machine(ctx, drive_world())
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE_A)
    force_state(m, "S_DRIVE", o)
    m.step(at(o, 1.0))
    assert m.trials()
    progress = next(tr for tr, eff in T.EFFECTS.items() if "progress" in eff)
    m._apply_effect("progress", progress, at(o, 2.0), m.goal, T.PredCtx(machine=m), None)
    assert m.trials() == {}


def test_crash_twice_at_the_same_place_tows(tmp_path):
    ctx = make_ctx(tmp_path)
    m = machine(ctx, drive_world(drive_leg=StubSkill("drive_leg")))
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE_A)
    force_state(m, "S_DRIVE", o)
    m.step(at(o, 1.0, events=CRASH))
    assert m.state == "S_RECOVER(collision)"
    m.step(at(o, 2.0))                                    # recover verified -> plan
    m.step(at(o, 3.0))                                    # plan verified -> drive
    m.step(at(o, 4.0, events=CRASH))
    assert transitions(m)[-1] == ("S_DRIVE", "S_TOW(repeat)", "predicate")


def test_offroad_twice_uses_the_last_known_region(tmp_path):
    ctx = make_ctx(tmp_path)
    m = machine(ctx, drive_world(drive_leg=StubSkill("drive_leg"),
                                 recover=StubSkill("recover", verify=lambda o: o.place == "ON_LANE")))
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE_A)
    off = at(o, 1.0, place="OFF_ROAD", place_ref=None)
    force_state(m, "S_DRIVE", o)
    m.step(at(o, 0.5))
    m.step(off)
    assert m.state == "S_RECOVER(offroad)"
    for t in (2.0, 3.0, 4.0):                             # back on A, plan, drive
        m.step(at(o, t))
    m.step(at(off, 5.0))
    assert transitions(m)[-1] == ("S_DRIVE", "S_TOW(repeat)", "predicate")


def test_turning_around_twice_at_the_same_place_tows(tmp_path):
    ctx = make_ctx(tmp_path)
    m = machine(ctx, drive_world(plan_trip=StubSkill("plan_trip", fail=lambda o: True, data={"kind": "no_route"})))
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE_A)
    force_state(m, "S_PLAN", o)
    drive(m, o, 3)
    assert [d for _, d, _ in transitions(m)][:4] == ["S_EXIT_AREA(turn_around)", "SELECT", "S_PLAN", "S_TOW(repeat)"]


def test_ui_failure_twice_under_the_same_goal_stops(tmp_path):
    ctx = make_ctx(tmp_path)
    take = StubSkill("take_job", fail=lambda o: o.sim == "PAUSED" and o.screen == "JOB_LIST",
                     why_fail="job list unparseable")
    m = machine(ctx, drive_world(take_job=take))
    none = {"job_active": False}
    seq = []
    for i in range(2):
        t = 10.0 * i
        seq += [obs(t=t, mission=none), obs(t=t + 1, mission=none, sim="PAUSED", screen="JOB_LIST"),
                obs(t=t + 2, mission=none)]
    for o in seq:
        m.step(o)
    assert ("S_GET_JOB", "S_SAFE_STOP(no_progress)", "failed") in transitions(m)
    assert transitions(m).count(("S_GET_JOB", "S_MENU", "failed")) == 1
    # no place_ref at all: the same-place decision is taken on an unknown region, and it is logged
    of = [r for r in ctx.log.records("open_fact") if r["data"].get("quantity", "").startswith("same place")]
    assert of and of[0]["data"]["regions"] == [None, None]


def test_a_pre_rd8_road_ref_is_unknown_not_guessed(tmp_path):
    """A replayed record without the road direction: no region (never guessed from the item alone);
    the repeat still counts (no evidence the rig left), with the decision logged."""
    from ets2bot.eventlog import UndirectedRoadRef
    old = UndirectedRoadRef(5, 1)
    ctx = make_ctx(tmp_path)
    m = machine(ctx, drive_world())
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=old)
    assert G.place_region(o) is None
    force_state(m, "S_DRIVE", o)
    drive(m, o, 5)
    assert transitions(m)[4] == ("S_DRIVE", "S_TOW(repeat)", "failed")
    assert [r for r in ctx.log.records("open_fact") if r["data"].get("quantity", "").startswith("same place")]


# ----------------------------------------------------------------------------- trip plan failure
def test_trip_plan_failure_stops_safely_with_the_evidence(tmp_path):
    ctx = make_ctx(tmp_path)
    plan = StubSkill("plan_trip", fail=lambda o: True, why_fail="trip plan failed: ValueError('no fuel stop')",
                     data={"kind": "trip_plan", "preconditions_verified": False})
    m = machine(ctx, drive_world(plan_trip=plan))
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE_A, vehicle={"pbrake": True})
    force_state(m, "S_PLAN", o)
    drive(m, o, 3)
    tr = transitions(m)
    assert tr[0] == ("S_PLAN", "S_SAFE_STOP(trip_plan)", "failed")
    assert tr[1] == ("S_SAFE_STOP(trip_plan)", T.END, "verified") and m.finished
    ev = errors(ctx, "trip planner failed")
    assert len(ev) == 1
    d = ev[0]["data"]
    assert "no fuel stop" in d["why"] and d["status"]["kind"] == "trip_plan" and d["to"] == "S_SAFE_STOP(trip_plan)"
    assert d["facets"]["place"] == "ON_LANE"


def test_trip_plan_row_precedes_the_turn_around():
    rows = [t for t in T.TABLE if t.src == "S_PLAN" and t.on == "failed"]
    assert [r.dst for r in rows[:4]] == [T.SOFTWARE_FAULT_STOP, T.ROUTE_INFEASIBLE_STOP, T.SIGNAL_UNOBSERVED_STOP,
                                         "S_SAFE_STOP(trip_plan)"]
    assert rows[-1].dst == "S_EXIT_AREA(turn_around)" and rows[-1].predicate is None


# ----------------------------------------------------------------------------- same place
def test_same_place_rules():
    a = G.footprint_hulls([square(0, 0, 2)])
    b = G.footprint_hulls([square(2, 0, 2)])              # touching edge
    c = G.footprint_hulls([square(2.5, 0, 2)])
    assert G.same_place({"footprint": a, "region": ("road", 1)}, {"footprint": b, "region": ("road", 2)})
    assert not G.same_place({"footprint": a, "region": ("road", 1)}, {"footprint": c, "region": ("road", 1)})
    assert G.same_place({"footprint": None, "region": ("road", 1)}, {"footprint": c, "region": ("road", 1)})
    assert not G.same_place({"footprint": None, "region": ("road", 1)}, {"footprint": None, "region": ("prefab", 1)})
    assert G.same_place({"footprint": None, "region": None}, {"footprint": None, "region": ("road", 1)})
    # an articulated rig: two bodies; the trailer overlapping counts
    rig = G.footprint_hulls([square(0, 0, 2), square(0, -10, 2)])
    assert G.footprint_hulls([square(1, -9, 1)]) and G.footprints_overlap(rig, G.footprint_hulls([square(1, -9, 1)]))
    assert G.footprint_hulls(None) is None and G.footprint_hulls([[["x", 1]]]) is None
    assert G.footprint_hulls([[[float("nan"), 0.0], [1.0, 1.0]]]) is None


def test_place_region_of_every_place_kind():
    assert G.place_region(obs(place="ON_LANE", place_ref=LANE_A)) == ("road", 5)
    assert G.place_region(obs(place="IN_JUNCTION", place_ref=7)) == ("prefab", 7)
    assert G.place_region(obs(place="IN_COMPANY", place_ref=(11, True))) == ("prefab", 11)
    assert G.place_region(obs(place="IN_PARKING", place_ref={"prefabUid": "1f"})) == ("prefab", 31)
    lay = {"x": 1.0, "y": 2.0, "prefabPath": "p"}
    assert G.place_region(obs(place="IN_PARKING", place_ref=lay))[0] == "poi"
    assert G.place_region(obs(place="OFF_ROAD", place_ref=None)) is None


# ----------------------------------------------------------------------------- the bound
ALL_STATES = sorted(set(T.STATES) | {d for d in T.destinations() if d not in (T.SELECT, T.END)})
SKILLS = sorted({s.skill for s in T.STATES.values() if s.skill and s.skill != "body_fault"})
KEYS = sorted({e.split(":", 1)[1] for effs in T.EFFECTS.values() for e in effs if e.startswith("note:")})
# derived (module docstring): each guarded path twice per place and goal, at most (#states + 1) unguarded
# rows between two guarded ones (the SELECT pseudo-state included)
BOUND = (2 * len(KEYS) + 1) * (len(ALL_STATES) + 2)

PLACES = {
    "lane": dict(place="ON_LANE", place_ref=LANE_A),
    "yard": dict(place="IN_COMPANY", place_ref=(11, False)),
    "parking": dict(place="IN_PARKING", place_ref={"prefabUid": "1f"}),
    "unknown": dict(place="UNKNOWN", place_ref=None),
    "offroad": dict(place="OFF_ROAD", place_ref=None),
    "unknown_classified": dict(place="UNKNOWN", place_ref=None, screen="DESKTOP"),   # LIVE, screen read
    "paused": dict(place="ON_LANE", place_ref=LANE_A, sim="PAUSED", screen="DESKTOP"),
}


def stationary_skills(verify: set[str]) -> dict:
    """Skills in ``verify`` claim verified at every tick, all others fail at every tick."""
    return {n: (StubSkill(n, verify=lambda o: True, data={"route": lane_route()}) if n in verify
                else StubSkill(n, fail=lambda o: True, data={"kind": "stuck"})) for n in SKILLS}


def progress_rows():
    return {(t.dst, t.on, t.why) for t, eff in T.EFFECTS.items() if "progress" in eff}


def run_bounded(ctx, start: str, place: str, verify: set[str]) -> tuple[str, list]:
    m = machine(ctx, stationary_skills(verify))
    o = obs(t=0.0, mission=job(), **PLACES[place])
    force_state(m, start, o)
    prog = progress_rows()
    for i in range(BOUND):
        m.step(at(o, 1.0 + i))
        if m.finished:
            return "end", transitions(m)
        if any((d, on, w) in prog for _t, _s, d, on, w in m.history):
            return "progress", transitions(m)
    return "bound", transitions(m)


WORLDS = [frozenset()] + [frozenset({s}) for s in SKILLS] + [frozenset(SKILLS) - {s} for s in SKILLS] \
    + [frozenset(SKILLS)]


@pytest.mark.parametrize("place", sorted(PLACES))
def test_every_state_ends_or_progresses_within_the_derived_bound(tmp_path, place, monkeypatch):
    stuck = []
    for i, start in enumerate(ALL_STATES):
        ctx = make_ctx(tmp_path / str(i))                 # one store per start state (any knowledge state holds)
        monkeypatch.setattr(ctx.log, "_write", lambda rec: None)   # records stay in memory; no file I/O
        for w in WORLDS:
            how, tr = run_bounded(ctx, start, place, set(w))
            if how == "bound":
                stuck.append((start, sorted(w), tr[-6:]))
    assert not stuck, f"{len(stuck)} runs exceed the bound {BOUND}; first: {stuck[0]}"


def test_without_the_record_the_stuck_loop_is_endless(tmp_path, monkeypatch):
    """The loop P9b found: stuck -> recover (verified) -> plan -> drive -> stuck. With the record
    disabled the stationary world exceeds the bound; with it, it tows out (test above)."""
    from ets2bot.mission.machine import MissionMachine
    world = set(SKILLS) - {"drive_leg"}
    how, _ = run_bounded(make_ctx(tmp_path / "on"), "S_DRIVE", "lane", world)
    assert how in ("end", "progress")
    monkeypatch.setattr(MissionMachine, "repeat_level", lambda self, *a: T.FIRST)
    how, tr = run_bounded(make_ctx(tmp_path / "off"), "S_DRIVE", "lane", world)
    assert how == "bound"
    assert ("S_DRIVE", "S_RECOVER(stuck)", "failed") in tr[-8:]


def test_live_at_an_unnamed_place_does_not_cycle_through_the_menus(tmp_path):
    """LIVE, a classified screen, a place the map cannot name: S_UNKNOWN verifies (screen classified)
    -> S_MENU verifies (LIVE) -> SELECT (place unknown) -> S_UNKNOWN. Without a goal step in between the
    second pass stops."""
    ctx = make_ctx(tmp_path)
    m = machine(ctx, stationary_skills(set(SKILLS)))
    o = obs(t=0.0, mission=job(), **PLACES["unknown_classified"])
    force_state(m, "S_MENU", o)
    for i in range(8):
        m.step(at(o, 1.0 + i))
    tr = transitions(m)
    assert tr[:4] == [("S_MENU", "SELECT", "verified"), ("SELECT", "S_UNKNOWN", "predicate"),
                      ("S_UNKNOWN", "S_MENU", "verified"), ("S_MENU", "SELECT", "verified")]
    assert ("S_UNKNOWN", "S_SAFE_STOP(no_progress)", "verified") in tr and m.finished


def test_the_bound_is_derived_from_the_table():
    assert KEYS and len(ALL_STATES) >= len(T.STATES)
    assert BOUND == (2 * len(KEYS) + 1) * (len(ALL_STATES) + 2)


# ----------------------------------------------------------------------------- held time (rd57)
E8_TIMEOUT_DST = {"S_DRIVE": "S_RECOVER(stuck)", "S_ENTER_AREA": "S_RECOVER(stuck)", "S_EXIT_AREA": "S_TOW",
                  "S_RECOVER": "S_TOW"}
E8_SKILL = {"S_DRIVE": "drive_leg", "S_ENTER_AREA": "enter_area", "S_EXIT_AREA": "exit_area", "S_RECOVER": "recover"}


def _e8_machine(tmp_path, state, data, bound):
    skill = StubSkill(E8_SKILL[state], data=data, timeout_s=bound)
    ctx = make_ctx(tmp_path)
    m = machine(ctx, drive_world(**{E8_SKILL[state]: skill}))
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE_A)
    force_state(m, state, o)
    return ctx, m, o


def _first_timeout(m, o, ts):
    for t in ts:
        m.step(at(o, t))
        if m.history:
            return t, transitions(m)[0]
    return None, None


@pytest.mark.parametrize("state", sorted(E8_TIMEOUT_DST))
def test_e8_timeouts_count_only_unheld_time(tmp_path, state):
    """rd57 (§2.7, P9b S11): the E8 timeouts of S_DRIVE, S_ENTER_AREA, S_EXIT_AREA and S_RECOVER count only
    unheld time. The skill counts it (data["unheld"]) and the machine compares that with Skill.timeout(ctx),
    not its own time since the mark: a hold in force longer than the bound (a creep to a closed line's wall)
    does not fire; the same unheld time past the bound does (here the skill's check finds a fault class there,
    rd63). Without the count, all time counts, as before."""
    assert T.STATES[state].timeout.kind == "skill" and T.STATES[state].timeout.check
    bound = 4.0
    h0, h1 = 1.0, 7.0                                    # a rule hold in force on [h0, h1] (the skill's count)

    def unheld(o):
        return o.t - max(0.0, min(o.t, h1) - h0)
    ctx, m, o = _e8_machine(tmp_path / "held", state, lambda o: {"unheld": unheld(o), "expiry_fault": "plant"}, bound)
    t, tr = _first_timeout(m, o, [float(k) for k in range(1, 20)])
    assert t == h1 - h0 + bound + 1.0                    # unheld 5 s > 4 s; at total 10 s unheld is 4 s: no
    assert tr == (state, E8_TIMEOUT_DST[state], "timeout")
    f = [r for r in ctx.log.records("skill_failed") if r["state"] == state][-1]
    assert "unheld time 5.000 s" in f["data"]["why"] and "rd57" in f["data"]["why"]
    ctx, m, o = _e8_machine(tmp_path / "none", state, {"expiry_fault": "plant"}, bound)
    t, tr = _first_timeout(m, o, [float(k) for k in range(1, 20)])
    assert t == bound + 1.0 and tr == (state, E8_TIMEOUT_DST[state], "timeout")


@pytest.mark.parametrize("bad", [-1.0, float("nan"), float("inf"), "3", True])
def test_an_unheld_count_that_is_not_a_time_is_not_used(tmp_path, bad):
    """A skill's data["unheld"] that is not a finite time >= 0 is a defect: one error record, and the
    machine's own time since the mark counts (all time, the bound before rd57)."""
    ctx, m, o = _e8_machine(tmp_path, "S_DRIVE", {"unheld": bad, "expiry_fault": "plant"}, 4.0)
    t, tr = _first_timeout(m, o, [float(k) for k in range(1, 20)])
    assert t == 5.0 and tr == ("S_DRIVE", "S_RECOVER(stuck)", "timeout")
    assert len(errors(ctx, "data['unheld']")) == 1


# ----------------------------------------------------------------------------- an expiry is a check (rd63)
class _CheckedLeg(StubSkill):
    """An E8 skill under rd63, as the table sees it: unheld time counts on (data["unheld"] = t since entry);
    at each expiry it tests the fault classes; ``faults`` maps an expiry's number (0, 1, ...) to the class
    found, and with none it re-arms for another ``bound`` (eta.record) and goes on."""

    def __init__(self, name, bound, faults):
        super().__init__(name)
        self.bound, self.armed, self.faults, self.expiries = bound, bound, dict(faults), 0
        self.fault = None

    def tick(self, ctx, o):
        self.ticks += 1
        u = o.t - self.starts[-1][0]
        if self.fault is None and u > self.armed:
            self.fault = self.faults.get(self.expiries)
            self.expiries += 1
            if self.fault is None:
                self.armed += self.bound                    # a record on a correct drive: re-arm, go on
        d = {"unheld": u}
        if self.fault is not None:
            d["expiry_fault"] = self.fault
        return SkillStatus("running", "checked leg", d)

    def timeout(self, ctx):
        return self.armed


def _checked(tmp_path, state, faults, bound=4.0):
    skill = _CheckedLeg(E8_SKILL[state], bound, faults)
    ctx = make_ctx(tmp_path)
    m = machine(ctx, drive_world(**{E8_SKILL[state]: skill}))
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE_A)
    force_state(m, state, o)
    return ctx, m, o, skill


@pytest.mark.parametrize("state", sorted(E8_TIMEOUT_DST))
def test_an_e8_expiry_is_a_check_not_a_verdict(tmp_path, state):
    """rd63 (P7 S11 GREEN): the bound is the running sample maximum, so a correct drive sets new records. At an
    expiry the skill tests the fault classes; none found, it logs eta.record, re-arms and goes on, and the
    machine fires nothing. The failure exit is the timeout row, on the class the check found."""
    rows = [t for t in T.TABLE if t.src == state and t.on == "timeout"]
    assert rows and all(t.predicate is T.EXPIRY_FAULT or T.EXPIRY_FAULT.name in t.predicate.name for t in rows)
    ctx, m, o, skill = _checked(tmp_path, state, {2: "hold_not_in_force"})
    t, tr = _first_timeout(m, o, [float(k) for k in range(1, 20)])
    assert skill.expiries == 3 and t == 3 * 4.0 + 1.0      # two records re-armed; the third expiry is a fault
    assert tr == (state, E8_TIMEOUT_DST[state], "timeout")
    f = [r for r in ctx.log.records("skill_failed") if r["state"] == state][-1]
    assert "'hold_not_in_force' (rd63)" in f["data"]["why"]
    assert not errors(ctx, "rd63")


def test_an_expiry_without_a_fault_class_is_no_verdict(tmp_path):
    """rd63: an expiry the skill reports no fault class for (it did not check, or did not re-arm) fires no row:
    the failure exit needs evidence. One error record says so; a class not in EXPIRY_FAULTS is no evidence."""
    for k, data in enumerate(({}, {"expiry_fault": "slow"})):
        ctx, m, o = _e8_machine(tmp_path / str(k), "S_DRIVE", data, 4.0)
        t, tr = _first_timeout(m, o, [float(j) for j in range(1, 20)])
        assert t is None and m.state == "S_DRIVE"
        assert len(errors(ctx, "no verdict")) == 1
    assert T.EXPIRY_FAULTS == {"no_plan", "unbound_slow", "hold_not_in_force", "plant"}


# ----------------------------------------------------------------------------- rd83: the mission bound
AREA_BOUND = {"kind": "area_bound", "preconditions_verified": False, "end_cause": "bound"}


def _bound_fail(name, **data):
    return StubSkill(name, fail=lambda o: True, why_fail="the mission bound ended the area search (rd83)",
                     data={**AREA_BOUND, **data})


def test_a_bound_end_at_a_rest_spot_drops_it_from_this_plan_and_learns_nothing(tmp_path):
    """rd83: S_ENTER_AREA ended by the mission bound is not a verdict: the spot is dropped from this trip plan
    only (the goal moves on), nothing is written to knowledge."""
    trip = [rest_stop()]
    ctx = make_ctx(tmp_path, trip=trip)
    m = machine(ctx, drive_world(enter_area=_bound_fail("enter_area")))
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE_A)
    force_state(m, "S_ENTER_AREA", o)
    assert m.goal.kind == "SLEEP_AT"
    m.step(at(o, 1.0))
    assert transitions(m)[0] == ("S_ENTER_AREA", "SELECT", "failed")
    assert m.goal.kind == "DELIVER" and not ctx.knowledge.get("bad_rest_spots")
    rec = [r["data"] for r in ctx.log.records("knowledge") if r["data"].get("kind") == "dropped_stop"]
    assert len(rec) == 1 and rec[0]["written"] is False


@pytest.mark.parametrize("state", ["S_EXIT_AREA(yard)", "S_RECOVER(stuck)"])
def test_a_bound_end_of_an_exit_or_recovery_tows_and_learns_no_tow_yard(tmp_path, state):
    """rd83: S_EXIT_AREA and S_RECOVER ended by the bound take their row, the tow; no tow_yards record."""
    ctx = make_ctx(tmp_path)
    m = machine(ctx, drive_world(exit_area=_bound_fail("exit_area"), recover=_bound_fail("recover")))
    o = obs(t=0.0, mission=job(), place="IN_COMPANY(1)", place_ref=0x5A)
    force_state(m, state, o)
    m.step(at(o, 1.0))
    assert transitions(m)[0] == (state, "S_TOW", "failed")
    assert not ctx.knowledge.get("tow_yards")


def test_a_bound_end_at_the_last_delivery_pose_cancels_without_marking_the_destination(tmp_path):
    """rd83: the last delivery pose's failure row is S_CANCEL_JOB; by the bound it is S_CANCEL_JOB(bound), whose
    cancel learns no bad destination (not a verdict)."""
    ctx = make_ctx(tmp_path)
    m = machine(ctx, drive_world(enter_area=_bound_fail("enter_area", poses_left=0),
                                 cancel_job=StubSkill("cancel_job", verify=lambda o: True)))
    o = obs(t=0.0, mission=job(), place="IN_COMPANY(1)", place_ref=0x5A)
    force_state(m, "S_ENTER_AREA", o)
    assert m.goal.kind == "DELIVER"
    m.step(at(o, 1.0))
    assert transitions(m)[0] == ("S_ENTER_AREA", "S_CANCEL_JOB(bound)", "failed")
    m.step(at(o, 2.0, events=(("job.cancelled", {}),)))
    assert transitions(m)[1] == ("S_CANCEL_JOB(bound)", "SELECT", "verified")
    assert not ctx.knowledge.get("bad_destinations")
