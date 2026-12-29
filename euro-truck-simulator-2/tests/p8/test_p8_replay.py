"""Replay of scripted observation sequences -> the expected transitions (§7 P8).

Each scenario is a list of observations; the stub skills verify or fail on observation predicates
only (§3.8: verification inside, from obs), and the machine must confirm every verified claim on the
observation with the table's own predicate. The scenarios follow the situations of the old
``run.cycle()``: quick job when there is no vehicle, yard exit, leg, delivery, results; rest at a
lay-by; tow out of a yard; delivery failure and job cancel; crash and recovery."""
from __future__ import annotations

import json
import os

import pytest

from ets2bot.contracts import LaneRef, SkillStatus
from ets2bot.eventlog import read_jsonl

from p8_helpers import (  # noqa: F401 (repo_knowledge_untouched is a fixture)
    StubSkill,
    at,
    force_state,
    lane_route,
    machine,
    make_ctx,
    obs,
    plan_failure,
    rest_stop,
    transitions,
    repo_knowledge_untouched,
)

LANE = LaneRef("road", 5, 1, forward=True)
DEST = {"company.id": "rt_log", "city.id": "bern", "company": "RT Log", "city": "伯尔尼"}
POI = {"prefabUid": "661b8d8fcb84aaaa", "x": 1.0, "y": 2.0, "prefabPath": "prefab2/parking/x.ppd"}


def job(**kw):
    m = {"job_active": True, "destination": dict(DEST)}
    m.update(kw)
    return m


def run(m, seq):
    for o in seq:
        m.step(o)
        if m.finished:
            break


def ui_and_drive_skills(**over):
    s = {
        "boot": StubSkill("boot", verify=lambda o: o.process == "RUNNING" and o.sim == "LIVE"),
        "menus": StubSkill("menus", verify=lambda o: o.sim == "LIVE"),
        "take_job": StubSkill("take_job", verify=lambda o: bool(o.mission.get("job_active")) and o.sim == "LIVE"),
        "exit_area": StubSkill("exit_area", verify=lambda o: o.place == "ON_LANE"),
        "plan_trip": StubSkill("plan_trip", verify=lambda o: True, data={"route": lane_route()}),
        "drive_leg": StubSkill("drive_leg", verify=lambda o: o.place != "ON_LANE",
                               data=lambda o: {"progress": o.t}),
        "enter_area": StubSkill("enter_area", verify=lambda o: o.place == "AT_MARK" or o.rig_in_trigger),
        "deliver": StubSkill("deliver", verify=lambda o: any(n == "job.delivered" for n, _ in o.events)),
        "results": StubSkill("results", verify=lambda o: o.sim == "LIVE" and o.screen != "RESULTS"),
        "sleep": StubSkill("sleep", verify=lambda o: o.mission.get("rest_left", 0) > 600),
        "tow": StubSkill("tow", verify=lambda o: o.place == "ON_LANE"),
        "cancel_job": StubSkill("cancel_job", verify=lambda o: any(n == "job.cancelled" for n, _ in o.events)),
        "recover": StubSkill("recover", verify=lambda o: o.place == "ON_LANE"),
        "safe_stop": StubSkill("safe_stop"),
    }
    s.update(over)
    return s


# ----------------------------------------------------------------------------- full mission
def test_quick_job_yard_exit_leg_delivery_results_next_job(tmp_path):
    ctx = make_ctx(tmp_path)
    skills = ui_and_drive_skills()
    m = machine(ctx, skills)
    off = obs(process="NO_GAME", sim="NA", place="PLACE_UNKNOWN", vehicle={}, mission={"job_active": False})
    yard = dict(place="IN_COMPANY", place_ref=(0x10, False))
    seq = [
        at(off, 0.0),                                                        # game not running
        at(off, 1.0, process="LOADING"),                                     # launching
        at(off, 2.0, process="RUNNING", sim="PAUSED", screen="MAIN_MENU"),
        at(off, 3.0, process="RUNNING", sim="PAUSED", screen="NO_VEHICLE"),  # no own truck (F-JOB)
        at(off, 4.0, process="RUNNING", sim="PAUSED", screen="JOB_LIST"),
        obs(t=5.0, mission=job(), **yard),                                   # job active, in the source yard
        obs(t=6.0, mission=job(), **yard),
        obs(t=7.0, mission=job(), place="ON_LANE", place_ref=LANE),          # out of the yard
        obs(t=8.0, mission=job(), place="ON_LANE", place_ref=LANE),          # route planned
        obs(t=9.0, mission=job(), place="ON_LANE", place_ref=LANE),
        obs(t=10.0, mission=job(), place="IN_COMPANY", place_ref=(0x20, True)),   # at the destination yard
        obs(t=11.0, mission=job(), place="AT_MARK", place_ref=(0x20, True), screen="HUD_DELIVER"),
        obs(t=12.0, mission=job(), sim="PAUSED", screen="DELIVERY_DIALOG", place="AT_MARK", place_ref=(0x20, True)),
        obs(t=13.0, mission=job(), sim="PAUSED", screen="DELIVERY_DIALOG", place="AT_MARK", place_ref=(0x20, True),
            events=(("job.delivered", {"revenue": 1}),)),
        obs(t=14.0, mission=job(), sim="PAUSED", screen="RESULTS", place="AT_MARK", place_ref=(0x20, True)),
        obs(t=15.0, mission={"job_active": False}, place="IN_COMPANY", place_ref=(0x20, False)),
    ]
    run(m, seq)
    assert transitions(m) == [
        ("S_BOOT", "S_GET_JOB", "predicate"),
        ("S_GET_JOB", "SELECT", "verified"), ("SELECT", "S_EXIT_AREA(yard)", "predicate"),
        ("S_EXIT_AREA(yard)", "SELECT", "verified"), ("SELECT", "S_PLAN", "predicate"),
        ("S_PLAN", "S_DRIVE", "verified"),
        ("S_DRIVE", "S_ENTER_AREA", "verified"),
        ("S_ENTER_AREA", "S_DELIVER", "verified"),
        ("S_DELIVER", "S_RESULTS", "verified"),
        ("S_RESULTS", "SELECT", "verified"), ("SELECT", "S_GET_JOB", "predicate"),
    ]
    assert m.state == "S_GET_JOB" and m.goal.kind == "GET_JOB"
    assert skills["boot"].aborts == 1                     # left by a predicate row
    # every verified claim was confirmed on the observation and logged with the predicate
    ver = ctx.log.records("skill_verified")
    assert [r["state"] for r in ver] == ["S_GET_JOB", "S_EXIT_AREA(yard)", "S_PLAN", "S_DRIVE", "S_ENTER_AREA",
                                         "S_DELIVER", "S_RESULTS"]
    assert all(r["data"]["predicate"] for r in ver)
    # the JSONL file holds the same records as the in-memory tail, in order, with unique ids
    ctx.log.close()
    on_disk = list(read_jsonl(ctx.log.path))
    assert [r["id"] for r in on_disk] == [r["id"] for r in ctx.log.tail]
    assert len({r["id"] for r in on_disk}) == len(on_disk)
    for r in on_disk:
        assert set(r) >= {"t_wall", "t_clock", "game_time", "kind", "state", "data"}
        assert not r.get("unlisted"), r["kind"]


def test_unknown_place_then_known(tmp_path):
    ctx = make_ctx(tmp_path)
    m = machine(ctx, ui_and_drive_skills(unknown=StubSkill("unknown", verify=lambda o: o.place != "PLACE_UNKNOWN")))
    run(m, [obs(t=0.0, place="PLACE_UNKNOWN", mission=job()), obs(t=1.0, place="PLACE_UNKNOWN", mission=job()),
            obs(t=2.0, place="ON_LANE", place_ref=LANE, mission=job())])
    assert transitions(m) == [("S_BOOT", "SELECT", "verified"), ("SELECT", "S_UNKNOWN", "predicate"),
                              ("S_UNKNOWN", "SELECT", "verified"), ("SELECT", "S_PLAN", "predicate")]


# ----------------------------------------------------------------------------- rest at a lay-by
def test_rest_stop_drive_enter_sleep_then_exit(tmp_path):
    stop = rest_stop(uid=POI["prefabUid"])
    ctx = make_ctx(tmp_path, trip=[stop])
    skills = ui_and_drive_skills()
    m = machine(ctx, skills)
    park = dict(place="IN_PARKING", place_ref=dict(POI))
    run(m, [
        obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE),
        obs(t=1.0, mission=job(), place="ON_LANE", place_ref=LANE),
        obs(t=2.0, mission=job(), **park),                                   # in the lay-by
        obs(t=3.0, mission=job(), rig_in_trigger=True, **park),              # whole rig in the trigger
        obs(t=4.0, mission=job(), rig_in_trigger=True, sim="PAUSED", screen="SLEEP_DIALOG",
            vehicle={"engine": False, "pbrake": True}, **park),
        obs(t=5.0, mission=job(), rig_in_trigger=True, process="LOADING", sim="NA", **park),  # sleep transition
        obs(t=6.0, mission=job(rest_left=1500), rig_in_trigger=True, **park),
    ])
    assert transitions(m) == [
        ("S_BOOT", "SELECT", "verified"), ("SELECT", "S_PLAN", "predicate"),
        ("S_PLAN", "S_DRIVE", "verified"),
        ("S_DRIVE", "S_ENTER_AREA", "verified"),
        ("S_ENTER_AREA", "S_SLEEP", "verified"),
        ("S_SLEEP", "SELECT", "verified"), ("SELECT", "S_EXIT_AREA(yard)", "predicate"),
    ]
    assert skills["sleep"].starts[0][1].kind == "SLEEP_AT"
    assert m.goal.kind == "DELIVER"                     # the stop is served: the next goal


def test_sleep_refused_with_preconditions_verified_marks_the_spot_bad(tmp_path):
    stop = rest_stop(uid=POI["prefabUid"])
    ctx = make_ctx(tmp_path, trip=[stop])
    sleep = StubSkill("sleep", fail=lambda o: o.t >= 2.0, why_fail="no SLEEP_DIALOG within E10",
                      data={"preconditions_verified": True, "kind": "no_dialog"})
    m = machine(ctx, ui_and_drive_skills(sleep=sleep))
    park = dict(place="IN_PARKING", place_ref=dict(POI), rig_in_trigger=True)
    run(m, [obs(t=0.0, mission=job(), **park), obs(t=1.0, mission=job(), **park), obs(t=2.0, mission=job(), **park)])
    assert transitions(m) == [("S_BOOT", "SELECT", "verified"), ("SELECT", "S_SLEEP", "predicate"),
                              ("S_SLEEP", "SELECT", "failed"), ("SELECT", "S_EXIT_AREA(yard)", "predicate")]
    # knowledge: legacy file (sorted list of rest keys) + evidence citing the transition record
    k = ctx.knowledge
    assert json.load(open(k.path("bad_rest_spots"), encoding="utf-8")) == [POI["prefabUid"]]
    tr = next(r for r in ctx.log.records("transition") if r["data"]["from"] == "S_SLEEP")
    ev = k.evidence("bad_rest_spots", POI["prefabUid"])
    assert len(ev) == 1 and ev[0]["log_id"] == tr["id"]
    assert ev[0]["predicates"]["status"]["preconditions_verified"] is True
    assert ev[0]["predicates"]["rig_in_trigger"] is True
    assert m.goal.kind == "DELIVER"                     # the bad stop is skipped


def test_enter_failure_without_verified_preconditions_is_not_a_trial(tmp_path):
    stop = rest_stop(uid=POI["prefabUid"])
    ctx = make_ctx(tmp_path, trip=[stop])
    enter = StubSkill("enter_area", fail=lambda o: True, data={"kind": "no_plan", "preconditions_verified": False})
    m = machine(ctx, ui_and_drive_skills(enter_area=enter))
    run(m, [obs(t=0.0, mission=job(), place="IN_PARKING", place_ref=dict(POI)),
            obs(t=1.0, mission=job(), place="IN_PARKING", place_ref=dict(POI))])
    assert transitions(m)[:3] == [("S_BOOT", "SELECT", "verified"), ("SELECT", "S_ENTER_AREA", "predicate"),
                                  ("S_ENTER_AREA", "SELECT", "failed")]
    assert not os.path.exists(ctx.knowledge.path("bad_rest_spots"))
    kn = ctx.log.records("knowledge")
    assert kn and kn[0]["data"]["written"] is False and kn[0]["data"]["kind"] == "bad_rest_spots"


# ----------------------------------------------------------------------------- tow out of a yard
def test_no_way_out_of_a_yard_tows_and_learns_the_yard(tmp_path):
    ctx = make_ctx(tmp_path)
    exit_ = StubSkill("exit_area", fail=lambda o: o.t >= 1.0, why_fail="search proves no plan",
                      data={"kind": "no_plan", "preconditions_verified": True})
    m = machine(ctx, ui_and_drive_skills(exit_area=exit_))
    yard = dict(place="IN_COMPANY", place_ref=(0x30, False))
    run(m, [obs(t=0.0, mission=job(), **yard), obs(t=1.0, mission=job(), **yard),
            obs(t=2.0, mission=job(), sim="PAUSED", screen="ROAD_ASSIST", **yard),
            obs(t=3.0, mission=job(), process="LOADING", sim="NA", **yard),
            obs(t=4.0, mission=job(), place="ON_LANE", place_ref=LANE)])
    assert transitions(m) == [("S_BOOT", "SELECT", "verified"), ("SELECT", "S_EXIT_AREA(yard)", "predicate"),
                              ("S_EXIT_AREA(yard)", "S_TOW", "failed"),
                              ("S_TOW", "SELECT", "verified"), ("SELECT", "S_PLAN", "predicate")]
    assert json.load(open(ctx.knowledge.path("tow_yards"), encoding="utf-8")) == ["30"]
    # a new run in the same yard: the yard is known, the machine tows at once
    ctx2 = make_ctx(tmp_path, knowledge_root=tmp_path / "data")
    m2 = machine(ctx2, ui_and_drive_skills())
    run(m2, [obs(t=0.0, mission=job(), **yard)])
    assert transitions(m2) == [("S_BOOT", "SELECT", "verified"), ("SELECT", "S_TOW", "predicate")]


def test_a_false_verified_claim_is_a_failure_and_writes_nothing(tmp_path):
    ctx = make_ctx(tmp_path)
    liar = StubSkill("exit_area", verify=lambda o: True, data={"preconditions_verified": True})
    m = machine(ctx, ui_and_drive_skills(exit_area=liar))
    yard = dict(place="IN_COMPANY", place_ref=(0x30, False))
    run(m, [obs(t=0.0, mission=job(), **yard), obs(t=1.0, mission=job(), **yard)])
    assert transitions(m)[-1] == ("S_EXIT_AREA(yard)", "S_TOW", "failed")
    f = [r for r in ctx.log.records("skill_failed") if r["state"] == "S_EXIT_AREA(yard)"][0]
    assert f["data"]["status"]["kind"] == "unverified"
    assert not os.path.exists(ctx.knowledge.path("tow_yards"))


# ----------------------------------------------------------------------------- delivery failure, cancel
def test_no_drop_off_at_any_pose_cancels_the_job_and_marks_the_destination(tmp_path):
    ctx = make_ctx(tmp_path)
    enter = StubSkill("enter_area", fail=lambda o: o.t >= 1.0, why_fail="no HUD_DELIVER at the last pose",
                      data={"kind": "no_hud", "pose": 3, "poses_left": 0, "preconditions_verified": True})
    skills = ui_and_drive_skills(enter_area=enter)
    m = machine(ctx, skills)
    dest_yard = dict(place="IN_COMPANY", place_ref=(0x20, True))
    run(m, [
        obs(t=0.0, mission=job(), **dest_yard),
        obs(t=1.0, mission=job(), **dest_yard),
        obs(t=2.0, mission=job(), sim="PAUSED", screen="CURRENT_JOB", **dest_yard),
        obs(t=3.0, mission=job(), sim="PAUSED", screen="CANCEL_CONFIRM", **dest_yard),
        obs(t=4.0, mission={"job_active": False}, events=(("job.cancelled", {"penalty": 1}),), **dest_yard),
    ])
    assert transitions(m) == [("S_BOOT", "SELECT", "verified"), ("SELECT", "S_ENTER_AREA", "predicate"),
                              ("S_ENTER_AREA", "S_CANCEL_JOB", "failed"),
                              ("S_CANCEL_JOB", "SELECT", "verified"), ("SELECT", "S_GET_JOB", "predicate")]
    k = ctx.knowledge
    assert json.load(open(k.path("delivery_failures"), encoding="utf-8")) == {"rt_log@bern#3": 1}
    raw = open(k.path("bad_destinations"), encoding="utf-8").read()
    assert "伯尔尼" in raw                              # ensure_ascii=False, as ui.mark_bad_destination writes it
    assert json.loads(raw) == [{"city": "伯尔尼", "city.id": "bern", "company": "RT Log", "company.id": "rt_log"}]
    ev = k.evidence("bad_destinations", "rt_log@bern")
    tr = next(r for r in ctx.log.records("transition") if r["data"]["from"] == "S_CANCEL_JOB")
    assert ev[0]["log_id"] == tr["id"] and "job.cancelled" in ev[0]["predicates"]["events"]


def test_cancel_verified_by_job_active_falling_when_the_event_is_missed(tmp_path):
    ctx = make_ctx(tmp_path)
    m = machine(ctx, ui_and_drive_skills(
        cancel_job=StubSkill("cancel_job", verify=lambda o: not o.mission.get("job_active"))))
    o = obs(t=0.0, mission=job(), place="IN_COMPANY", place_ref=(0x20, True))
    force_state(m, "S_CANCEL_JOB", o)
    run(m, [at(o, 1.0, sim="PAUSED", screen="CURRENT_JOB"), at(o, 2.0, mission={"job_active": False})])
    assert transitions(m) == [("S_CANCEL_JOB", "SELECT", "verified"), ("SELECT", "S_GET_JOB", "predicate")]


# ----------------------------------------------------------------------------- crash, recovery, failures
def test_crash_while_driving_recovers_and_replans(tmp_path):
    ctx = make_ctx(tmp_path)
    m = machine(ctx, ui_and_drive_skills(drive_leg=StubSkill("drive_leg")))
    run(m, [obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE),
            obs(t=1.0, mission=job(), place="ON_LANE", place_ref=LANE),
            obs(t=2.0, mission=job(), place="ON_LANE", place_ref=LANE,
                events=(("player.fined", {"fine.offence": "crash", "fine.amount": 300}),)),
            obs(t=3.0, mission=job(), place="ON_LANE", place_ref=LANE)])
    assert transitions(m) == [("S_BOOT", "SELECT", "verified"), ("SELECT", "S_PLAN", "predicate"),
                              ("S_PLAN", "S_DRIVE", "verified"),
                              ("S_DRIVE", "S_RECOVER(collision)", "predicate"),
                              ("S_RECOVER(collision)", "SELECT", "verified"), ("SELECT", "S_PLAN", "predicate")]
    fines = ctx.log.records("fine")
    assert len(fines) == 1 and fines[0]["state"] == "S_DRIVE"


def test_drive_failure_kinds_route_by_the_table(tmp_path):
    for kind, dst in [("stuck", "S_RECOVER(stuck)"), ("offroad", "S_RECOVER(offroad)"),
                      ("collision", "S_RECOVER(collision)"), ("route_invalid", "S_PLAN"), ("other", "S_RECOVER(stuck)")]:
        ctx = make_ctx(tmp_path / kind)
        m = machine(ctx, ui_and_drive_skills(drive_leg=StubSkill("drive_leg", fail=lambda o: True,
                                                                  data={"kind": kind})))
        o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE)
        force_state(m, "S_DRIVE", o)
        m.step(at(o, 1.0))
        assert m.state == dst, kind


def test_goal_change_under_the_leg_reselects(tmp_path):
    trip = []
    ctx = make_ctx(tmp_path, trip=trip)
    m = machine(ctx, ui_and_drive_skills(drive_leg=StubSkill("drive_leg")))
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE)
    run(m, [o, at(o, 1.0), at(o, 2.0)])
    assert m.state == "S_DRIVE"
    trip.append(rest_stop())                            # the trip planner now has a due rest stop
    m.step(at(o, 3.0))
    assert transitions(m)[-2:] == [("S_DRIVE", "SELECT", "predicate"), ("SELECT", "S_PLAN", "predicate")]
    assert m.goal.kind == "SLEEP_AT"


def test_the_drive_skills_own_retarget_does_not_abort_its_leg(tmp_path):
    """P9b: drive_leg re-targets its leg in place when TripPlanner.check replaces a stop (the trip's stops
    change inside the skill's tick) and reports ``retarget`` (the new goal_ident). That goal change is the
    skill's own: no GOAL_CHANGED, no abort, in that tick or later. A goal change the skill did not make
    (here the stop is gone again) still re-selects."""
    from ets2bot.contracts import Goal
    from ets2bot.mission import table as T
    trip = []
    stop = rest_stop()
    new_goal = list(T.goal_ident(Goal("SLEEP_AT", stop)))

    def drive_data(o):
        if o.t == 3.0:                                  # TripPlanner.check changed the stops: re-target
            trip.append(stop)
            return {"retarget": new_goal}
        return {}
    drive = StubSkill("drive_leg", data=drive_data)
    ctx = make_ctx(tmp_path, trip=trip)
    m = machine(ctx, ui_and_drive_skills(drive_leg=drive))
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE)
    run(m, [o, at(o, 1.0), at(o, 2.0)])
    assert m.state == "S_DRIVE"
    n = len(m.history)
    run(m, [at(o, 3.0), at(o, 4.0), at(o, 5.0)])
    assert m.state == "S_DRIVE" and len(m.history) == n and drive.aborts == 0
    assert m.goal.kind == "SLEEP_AT" and list(T.goal_ident(m.goal)) == new_goal
    ref = [r for r in ctx.log.records("obs_change") if r["data"]["facet"] == "goal_ref"]
    assert len(ref) == 1 and ref[0]["data"]["new"] == new_goal and ref[0]["data"]["by"] == "drive_leg"
    trip.clear()                                        # not the skill's doing: the goal changed under the leg
    m.step(at(o, 6.0))
    assert transitions(m)[n:][:1] == [("S_DRIVE", "SELECT", "predicate")] and drive.aborts == 1


def test_a_retarget_that_is_not_the_mission_goal_still_reselects(tmp_path):
    """The skill re-targets to a goal the machine's mission goal does not confirm (the trip did not change):
    the leg drives to something other than the mission goal, so GOAL_CHANGED fires."""
    from ets2bot.contracts import Goal
    from ets2bot.mission import table as T
    other = list(T.goal_ident(Goal("SLEEP_AT", rest_stop(uid="0000000000000001"))))
    drive = StubSkill("drive_leg", data=lambda o: {"retarget": other} if o.t == 3.0 else {})
    ctx = make_ctx(tmp_path, trip=[])
    m = machine(ctx, ui_and_drive_skills(drive_leg=drive))
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE)
    run(m, [o, at(o, 1.0), at(o, 2.0)])
    assert m.state == "S_DRIVE"
    n = len(m.history)
    m.step(at(o, 3.0))
    assert transitions(m)[n:][:1] == [("S_DRIVE", "SELECT", "predicate")]

def test_skill_exception_and_missing_skill_are_software_faults(tmp_path):
    """P12: plan_trip raised a TypeError and the generic failure row turned the rig around. A software
    fault is not an observation about the world: safe stop, the traceback logged, no manoeuvre."""
    from ets2bot.mission import table as T
    ctx = make_ctx(tmp_path)
    plan = StubSkill("plan_trip", raise_on="tick")
    m = machine(ctx, ui_and_drive_skills(plan_trip=plan))
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE)
    run(m, [o, at(o, 1.0)])
    assert transitions(m)[-1] == ("S_PLAN", T.SOFTWARE_FAULT_STOP, "failed") and plan.aborts == 1
    err = [r for r in ctx.log.records("error") if r["data"].get("kind") == T.SOFTWARE_FAULT]
    assert err and "RuntimeError: stub tick failure" in err[0]["data"]["traceback"]
    tr = [r for r in ctx.log.records("transition") if r["data"]["to"] == T.SOFTWARE_FAULT_STOP][0]
    st = tr["data"]["status"]["data"]
    assert st["kind"] == T.SOFTWARE_FAULT and st["cause"] == "exception" and "Traceback" in st["traceback"]
    assert not [r for r in ctx.log.records("knowledge") if r["data"].get("written")]
    ctx2 = make_ctx(tmp_path / "missing")
    skills = ui_and_drive_skills()
    del skills["plan_trip"]
    m2 = machine(ctx2, skills)
    run(m2, [o, at(o, 1.0)])
    assert transitions(m2)[-1] == ("S_PLAN", T.SOFTWARE_FAULT_STOP, "failed")
    assert any(r["data"].get("cause") == "no_skill" for r in ctx2.log.records("error"))


def test_repeated_failure_under_the_same_goal_stops_and_is_logged(tmp_path):
    ctx = make_ctx(tmp_path)
    take = StubSkill("take_job", fail=lambda o: o.sim == "PAUSED" and o.screen == "JOB_LIST",
                     why_fail="job list unparseable")
    m = machine(ctx, ui_and_drive_skills(take_job=take))
    none = {"job_active": False}
    seq = []
    for i in range(2):
        t = 10.0 * i
        seq += [obs(t=t, mission=none), obs(t=t + 1, mission=none, sim="PAUSED", screen="JOB_LIST"),
                obs(t=t + 2, mission=none)]
    run(m, seq)
    rep = [r for r in ctx.log.records("error") if r["data"]["why"].startswith("no progress")]
    assert len(rep) == 1 and rep[0]["state"] == "S_GET_JOB" and rep[0]["data"]["to"] == "S_SAFE_STOP(no_progress)"
    first = [r["id"] for r in ctx.log.records("transition")
             if r["data"]["from"] == "S_GET_JOB" and r["data"]["to"] == "S_MENU"]
    assert rep[0]["data"]["first"] == first[:1]


def test_ident_runs_once_then_safe_stop(tmp_path):
    ctx = make_ctx(tmp_path)
    ident = StubSkill("ident_live", verify=lambda o: o.t >= 2.0, data=lambda o: {"file": "data/ident/E2.json"})
    m = machine(ctx, ui_and_drive_skills(ident_live=ident), ident="E2")
    o = obs(t=0.0, mission=job(), place="IN_PARKING", place_ref=dict(POI))
    run(m, [o, at(o, 1.0), at(o, 2.0)])
    assert transitions(m) == [("S_BOOT", "SELECT", "verified"), ("SELECT", "S_IDENT", "predicate"),
                              ("S_IDENT", "S_SAFE_STOP", "verified")]
    assert m.ident_done and not m.ident_pending


def test_stop_request_ends_the_run(tmp_path):
    ctx = make_ctx(tmp_path)
    ss = StubSkill("safe_stop", verify=lambda o: o.vehicle.get("standstill") is True and o.vehicle.get("pbrake"))
    m = machine(ctx, ui_and_drive_skills(safe_stop=ss, drive_leg=StubSkill("drive_leg")))
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE, vehicle={"speed": 20.0, "standstill": False})
    run(m, [o, at(o, 1.0), at(o, 2.0), at(o, 3.0, stop_requested=True),
            at(o, 4.0, stop_requested=True, vehicle={"speed": 0.0, "standstill": True, "pbrake": True}),
            at(o, 5.0)])
    assert m.finished
    assert transitions(m)[-2:] == [("S_DRIVE", "S_SAFE_STOP", "predicate"), ("S_SAFE_STOP", "END", "verified")]
    assert m.state == "END"


def test_place_refs_as_the_estimator_builds_them():
    """P7 place_ref shapes: IN_COMPANY / AT_MARK (uid, is_dest); IN_PARKING a POI dict (prefab or
    lay-by); AT_PUMP / IN_JUNCTION the uid; ON_LANE the LaneRef."""
    from ets2bot.contracts import Goal
    from ets2bot.mission import goals as G
    from ets2bot.mission import table as T
    dest = G.DeliverTarget("rt_log", "bern")
    deliver = Goal("DELIVER", dest)
    assert G.goal_area_here(obs(place="IN_COMPANY", place_ref=(0x20, True)), deliver)
    assert not G.goal_area_here(obs(place="IN_COMPANY", place_ref=(0x20, False)), deliver)
    assert G.goal_area_here(obs(place="AT_MARK", place_ref=(0x20, True)), deliver)
    assert G.place_uid(obs(place="IN_COMPANY", place_ref=(0x20, False))) == 0x20
    prefab_poi = {"prefabUid": "661b8d8fcb84aaaa", "x": 1.0, "y": 2.0, "icon": "parking_ico"}
    layby_poi = {"x": -1234.4, "y": 567.6, "icon": "parking_ico", "fromItemType": "trigger"}
    sleep_prefab = Goal("SLEEP_AT", rest_stop(uid="661b8d8fcb84aaaa"))
    assert G.goal_area_here(obs(place="IN_PARKING", place_ref=dict(prefab_poi)), sleep_prefab)
    layby_stop = rest_stop()
    layby_stop = type(layby_stop)(kind="rest", target=layby_stop.target, poi=dict(layby_poi), s=1.0,
                                  eta_game_min=1.0, why="t")
    assert G.goal_area_here(obs(place="IN_PARKING", place_ref=dict(layby_poi)), Goal("SLEEP_AT", layby_stop))
    assert not G.goal_area_here(obs(place="IN_PARKING", place_ref=dict(prefab_poi)), Goal("SLEEP_AT", layby_stop))
    pump = type(layby_stop)(kind="fuel", target=layby_stop.target, poi={"prefabUid": "abc", "x": 0, "y": 0},
                            s=1.0, eta_game_min=1.0, why="t")
    assert G.goal_area_here(obs(place="AT_PUMP", place_ref=0xABC), Goal("REFUEL_AT", pump))
    assert T.AT_PUMP(obs(place="AT_PUMP", place_ref=0xABC)) and T.ON_ROAD(obs(place="IN_JUNCTION", place_ref=0x5))
    assert G.place_uid(obs(place="ON_LANE", place_ref=LANE)) is None
    assert G.place_uid(obs(place="ON_LANE", place_ref=LaneRef("prefab", 0x77, 0))) == 0x77


# ----------------------------------------------------------------------------- software faults
def _raising(name):
    from ets2bot.mission import table as T

    def boom(ob, g, pc):
        raise TypeError(f"{name}: a code bug")
    return T.Pred(name, boom)


def test_a_raising_predicate_is_a_software_fault_not_a_false_predicate(tmp_path):
    from ets2bot.contracts import Transition
    from ets2bot.mission import table as T
    from ets2bot.mission.machine import MissionMachine
    bad = Transition(src="S_PLAN", on="predicate", predicate=_raising("bad_pred"), dst="S_DRIVE", why="test")
    ctx = make_ctx(tmp_path)
    plan = StubSkill("plan_trip")
    m = MissionMachine(ctx, [bad] + T.TABLE, ui_and_drive_skills(plan_trip=plan))
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE)
    force_state(m, "S_PLAN", o)
    m.step(at(o, 1.0))
    assert transitions(m)[-1] == ("S_PLAN", T.SOFTWARE_FAULT_STOP, "failed") and plan.aborts == 1
    err = [r for r in ctx.log.records("error") if r["data"].get("cause") == "predicate"]
    assert err and "TypeError: bad_pred: a code bug" in err[0]["data"]["traceback"]


def test_a_software_fault_in_the_safe_stop_ends_the_run(tmp_path):
    from ets2bot.contracts import Transition
    from ets2bot.mission import table as T
    from ets2bot.mission.machine import MissionMachine
    bad = Transition(src="S_SAFE_STOP", on="verified", predicate=_raising("bad_stop"), dst=T.END, why="test")
    ctx = make_ctx(tmp_path)
    m = MissionMachine(ctx, [bad] + T.TABLE, ui_and_drive_skills(safe_stop=StubSkill("safe_stop", verify=lambda o: True)))
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE)
    force_state(m, "S_SAFE_STOP", o)
    m.step(at(o, 1.0))
    assert m.finished and transitions(m)[-1] == ("S_SAFE_STOP", T.END, "failed")


def test_a_software_fault_in_goal_selection_stops(tmp_path):
    from ets2bot.contracts import Transition
    from ets2bot.mission import table as T
    from ets2bot.mission.machine import MissionMachine
    bad = Transition(src=T.SELECT, on="predicate", predicate=_raising("bad_select"), dst="S_PLAN", why="test")
    ctx = make_ctx(tmp_path)
    m = MissionMachine(ctx, [bad] + T.TABLE, ui_and_drive_skills())
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE)
    m.step(o)                                              # S_BOOT verified -> SELECT raises
    assert transitions(m)[-2:] == [("S_BOOT", T.SELECT, "verified"), (T.SELECT, T.SOFTWARE_FAULT_STOP, "predicate")]
    assert m.state == T.SOFTWARE_FAULT_STOP


def test_lane_route_exists_needs_a_drivable_lane_route():
    """P12: P3 returns LanePlanFailure (0 m, 0 spans) as a value, and "LaneRoute exists" tested only for
    not-None. It now requires a LaneRoute with a span and a positive length; a plan failure is evidence."""
    from ets2bot.contracts import LaneRoute
    from ets2bot.mission import table as T
    good, bad = lane_route(), plan_failure()
    empty = LaneRoute([], [], [], [], [], 0.0, lambda r, s: 0.0, good.goal, (0.0,) * 6)
    assert T.drivable_route(good) and T.route_failure(good) is None
    for r in (bad, empty, None, "<LaneRoute>", object()):
        assert not T.drivable_route(r)
    assert T.route_failure(bad)["kind"] == "no_lane_band" and T.route_failure(bad)["source"] == "LanePlanFailure"
    assert T.route_failure(empty) == {"source": "LaneRoute", "kind": "empty_route", "spans": 0, "length": 0.0}
    assert T.route_failure(None) is None                  # no route at all is "no_route", not infeasible


def test_a_verified_claim_with_a_plan_failure_is_not_a_route(tmp_path):
    """A plan_trip that claims verified with a LanePlanFailure (or an empty LaneRoute) in `route`: the
    predicate does not hold, the claim becomes kind "unverified", and the plan failure in the status takes
    it to S_SAFE_STOP(route_infeasible) with P3's evidence; never S_DRIVE and never the turn-around."""
    from ets2bot.contracts import LaneRoute
    from ets2bot.mission import table as T
    empty = LaneRoute([], [], [], [], [], 0.0, lambda r, s: 0.0, lane_route().goal, (0.0,) * 6)
    for i, route in enumerate((plan_failure(), empty)):
        ctx = make_ctx(tmp_path / str(i))
        m = machine(ctx, ui_and_drive_skills(plan_trip=StubSkill("plan_trip", verify=lambda o: True,
                                                                  data={"route": route})))
        o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE)
        force_state(m, "S_PLAN", o)
        m.step(at(o, 1.0))
        assert transitions(m)[-1] == ("S_PLAN", T.ROUTE_INFEASIBLE_STOP, "failed")
        assert not any(b in ("S_DRIVE", "S_EXIT_AREA(turn_around)") for _a, b, _on in transitions(m))
        tr = [r for r in ctx.log.records("transition") if r["data"]["to"] == T.ROUTE_INFEASIBLE_STOP][0]
        assert tr["data"]["status"]["data"]["kind"] == "unverified"
        err = [r for r in ctx.log.records("error") if r["data"].get("to") == T.ROUTE_INFEASIBLE_STOP]
        assert len(err) == 1 and err[0]["data"]["evidence"] == T.route_failure(route)
        if i == 0:
            ev = err[0]["data"]["evidence"]
            assert ev["kind"] == "no_lane_band" and ev["items"][0]["uid"] == "0x9" and ev["e_max"] == 1.75
            assert "OF27" in ev["message"]


def test_route_infeasible_kind_is_a_safe_stop_with_the_evidence(tmp_path):
    """P9b's plan_trip reports P3's LanePlanFailure as kind "route_infeasible" with the evidence in
    `infeasible`: a verdict on the map and the model, so a safe stop with the evidence logged, not the
    turn-around and not a re-plan; a missing node route ("no_route") still turns around."""
    from ets2bot.mission import table as T
    evidence = {"to": "the destination", "kind": "no_lane_band", "message": "OF27: no lane band",
                "items": [{"kind": "road", "uid": "0x9", "index": 3}], "e_max": 1.75}
    ctx = make_ctx(tmp_path / "inf")
    plan = StubSkill("plan_trip", fail=lambda o: True, why_fail="route infeasible to the destination (P3 no_lane_band)",
                     data={"kind": T.ROUTE_INFEASIBLE, "preconditions_verified": True, "infeasible": evidence})
    ss = StubSkill("safe_stop", verify=lambda o: o.vehicle.get("standstill") is True and o.vehicle.get("pbrake"))
    m = machine(ctx, ui_and_drive_skills(plan_trip=plan, safe_stop=ss))
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE)
    force_state(m, "S_PLAN", o)
    m.step(at(o, 1.0))
    assert transitions(m)[-1] == ("S_PLAN", T.ROUTE_INFEASIBLE_STOP, "failed")
    err = [r for r in ctx.log.records("error") if r["data"].get("to") == T.ROUTE_INFEASIBLE_STOP]
    assert len(err) == 1 and err[0]["data"]["evidence"] == evidence
    assert "P3 no_lane_band" in err[0]["data"]["why"] and err[0]["data"]["status"]["kind"] == T.ROUTE_INFEASIBLE
    assert not [r for r in ctx.log.records("knowledge") if r["data"].get("written")]
    run(m, [at(o, 2.0 + k, vehicle={"pbrake": True}) for k in range(3)])
    assert transitions(m)[-1] == (T.ROUTE_INFEASIBLE_STOP, T.END, "verified") and m.finished
    assert all(b != "S_EXIT_AREA(turn_around)" for _a, b, _on in transitions(m))
    ctx2 = make_ctx(tmp_path / "noroute")
    m2 = machine(ctx2, ui_and_drive_skills(plan_trip=StubSkill("plan_trip", fail=lambda o: True,
                                                               data={"kind": "no_route"})))
    force_state(m2, "S_PLAN", o)
    m2.step(at(o, 1.0))
    assert transitions(m2)[-1] == ("S_PLAN", "S_EXIT_AREA(turn_around)", "failed")


def test_route_infeasible_is_the_second_failed_row_of_every_state(tmp_path):
    """The kind can come from any skill that plans a route (plan_trip, drive_leg on a changed stop): in every
    state with failed rows it resolves to the safe stop right after the software fault, before any
    manoeuvre row."""
    from ets2bot.mission import table as T
    from ets2bot.mission.machine import MissionMachine
    m = MissionMachine(make_ctx(tmp_path), T.TABLE, {})
    srcs = {t.src for t in T.TABLE if t.on == "failed" and t.src not in (T.ANY, T.SELECT)
            and T.base(t.src) != "S_SAFE_STOP"}
    assert {"S_PLAN", "S_DRIVE", "S_ENTER_AREA", "S_EXIT_AREA", "S_RECOVER"} <= {T.base(s) for s in srcs}
    for s in srcs:
        m.state = s
        rows = m._rows_for("failed")
        assert [t.dst for t in rows[:2]] == [T.SOFTWARE_FAULT_STOP, T.ROUTE_INFEASIBLE_STOP], s
        assert "report_error" in T.EFFECTS.get(rows[1], ())
    assert T.base(T.ROUTE_INFEASIBLE_STOP) in T.STATES


def test_route_infeasible_never_cancels_the_job_and_writes_no_knowledge(tmp_path):
    """rd10 (§3.4): a LanePlanFailure is kind route_infeasible, a verified computed fact. A failed job leg
    goes to S_SAFE_STOP(route_infeasible), never to S_CANCEL_JOB (a cancel costs about 12 000 EUR and
    cannot be undone), and nothing is written to knowledge, in every state: also with every precondition
    verified and no goal pose left (the data that would otherwise select the cancel rows)."""
    from ets2bot.contracts import Goal, SkillStatus
    from ets2bot.mission import table as T
    from ets2bot.mission.machine import MissionMachine
    ev = {"kind": "no_lane_band", "message": "OF27: no lane band", "items": [{"kind": "road", "uid": "0x9"}]}
    st = SkillStatus("failed", "route infeasible to the destination (P3 no_lane_band)",
                     {"kind": T.ROUTE_INFEASIBLE, "preconditions_verified": True, "poses_left": 0,
                      "infeasible": ev})
    m = MissionMachine(make_ctx(tmp_path / "rows"), T.TABLE, {})
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE)
    deliver = Goal("DELIVER", None)
    srcs = sorted({t.src for t in T.TABLE if t.on == "failed" and t.src not in (T.ANY, T.SELECT)
                   and T.base(t.src) != "S_SAFE_STOP"})
    for s_ in srcs:
        m.state = s_
        m._status = st
        tr = m._first("failed", o, deliver, m._pc(st))
        assert tr is not None and tr.dst == T.ROUTE_INFEASIBLE_STOP, s_
        assert T.LEARN.get(tr) is None, s_                     # no knowledge on this row
    # the cancel rows would have matched that status without the route_infeasible row
    cancel = [t for t in T.TABLE if t.dst == "S_CANCEL_JOB" and t.on == "failed"]
    assert cancel and all(T.base(t.src) in ("S_ENTER_AREA", "S_DELIVER") for t in cancel)
    # end to end: the job leg in S_PLAN, to the end of the run
    ctx = make_ctx(tmp_path / "run")
    ss = StubSkill("safe_stop", verify=lambda o: o.vehicle.get("standstill") is True and o.vehicle.get("pbrake"))
    plan = StubSkill("plan_trip", fail=lambda o: True, why_fail=st.why, data=dict(st.data))
    m2 = machine(ctx, ui_and_drive_skills(plan_trip=plan, safe_stop=ss))
    run(m2, [o, at(o, 1.0)] + [at(o, 2.0 + k, vehicle={"pbrake": True}) for k in range(3)])
    tr = transitions(m2)
    assert ("S_PLAN", T.ROUTE_INFEASIBLE_STOP, "failed") in tr and m2.finished
    assert all("S_CANCEL_JOB" not in (a, b) for a, b, _on in tr)
    assert not [r for r in ctx.log.records("knowledge") if r["data"].get("written")]
    for kind in ("bad_destinations", "bad_rest_spots", "bad_stations", "delivery_fail"):
        try:
            assert not os.path.exists(ctx.knowledge.path(kind)), kind
        except KeyError:                                       # not a knowledge kind of this store
            pass


def test_lane_route_exists_rejects_any_lane_plan_failure_by_type(tmp_path):
    """rd10: the predicate rejects a LanePlanFailure by isinstance, whatever its fields say (a failure
    value built with spans and a length is still a failure)."""
    from ets2bot.contracts import LanePlanFailure
    from ets2bot.mission import table as T
    good = lane_route()
    disguised = LanePlanFailure(good.steps, good.spans, [], [], [], good.length, good.togo, good.goal, good.lex,
                                failure={"kind": "no_lane_plan", "message": "test"})
    assert not T.drivable_route(disguised) and T.route_failure(disguised)["kind"] == "no_lane_plan"
    ctx = make_ctx(tmp_path)
    m = machine(ctx, ui_and_drive_skills(plan_trip=StubSkill("plan_trip", verify=lambda o: True,
                                                              data={"route": disguised})))
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE)
    force_state(m, "S_PLAN", o)
    m.step(at(o, 1.0))
    assert transitions(m)[-1] == ("S_PLAN", T.ROUTE_INFEASIBLE_STOP, "failed")


def test_a_skill_may_report_a_caught_exception_as_a_software_fault(tmp_path):
    from ets2bot.mission import table as T
    ctx = make_ctx(tmp_path)
    plan = StubSkill("plan_trip", fail=lambda o: True, why_fail="executor raised ValueError",
                     data={"kind": T.SOFTWARE_FAULT, "preconditions_verified": False})
    m = machine(ctx, ui_and_drive_skills(plan_trip=plan))
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE)
    force_state(m, "S_PLAN", o)
    m.step(at(o, 1.0))
    assert transitions(m)[-1] == ("S_PLAN", T.SOFTWARE_FAULT_STOP, "failed")


def test_signal_unobserved_is_a_safe_stop_from_every_state(tmp_path):
    """rd34 (§2.4.2, §6.1, OF36): the rig is held at a stop line whose signal the feed never reported.
    Waiting adds nothing, so in every state with failed rows the kind goes to S_SAFE_STOP(signal_unobserved)
    (the third failed row, before any manoeuvre row), with no knowledge, also with every precondition
    verified and no goal pose left. In S_DRIVE it is not the catch-all's S_RECOVER(stuck)."""
    from ets2bot.contracts import Goal, SkillStatus
    from ets2bot.mission import table as T
    from ets2bot.mission.machine import MissionMachine
    sig = {"prefab_uid": "0x5a1", "semaphore_id": 7, "semaphores": [{"id": 3}, {"id": 4}]}
    st = SkillStatus("failed", "signal unobserved at the stop line (§2.4.2 rd34, OF36)",
                     {"kind": T.SIGNAL_UNOBSERVED, "preconditions_verified": True, "poses_left": 0, "signal": sig})
    m = MissionMachine(make_ctx(tmp_path / "rows"), T.TABLE, {})
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE)
    srcs = sorted({t.src for t in T.TABLE if t.on == "failed" and t.src not in (T.ANY, T.SELECT)
                   and T.base(t.src) != "S_SAFE_STOP"})
    assert {"S_PLAN", "S_DRIVE", "S_ENTER_AREA", "S_EXIT_AREA", "S_RECOVER"} <= {T.base(s) for s in srcs}
    for s_ in srcs:
        m.state = s_
        m._status = st
        rows = m._rows_for("failed")
        assert [t.dst for t in rows[:3]] == [T.SOFTWARE_FAULT_STOP, T.ROUTE_INFEASIBLE_STOP,
                                             T.SIGNAL_UNOBSERVED_STOP], s_
        tr = m._first("failed", o, Goal("DELIVER", None), m._pc(st))
        assert tr is not None and tr.dst == T.SIGNAL_UNOBSERVED_STOP, s_
        assert T.LEARN.get(tr) is None and "report_error" in T.EFFECTS.get(tr, ()), s_
    assert T.base(T.SIGNAL_UNOBSERVED_STOP) in T.STATES
    # end to end from S_DRIVE: the safe stop, then the end of the run; no recovery, no knowledge
    ctx = make_ctx(tmp_path / "run")
    drive = StubSkill("drive_leg", fail=lambda o: o.t >= 1.0, why_fail=st.why, data=dict(st.data))
    ss = StubSkill("safe_stop", verify=lambda o: o.vehicle.get("standstill") is True and o.vehicle.get("pbrake"))
    m2 = machine(ctx, ui_and_drive_skills(drive_leg=drive, safe_stop=ss))
    force_state(m2, "S_DRIVE", o)
    run(m2, [at(o, 1.0)] + [at(o, 2.0 + k, vehicle={"pbrake": True}) for k in range(3)])
    tr = transitions(m2)
    assert tr[0] == ("S_DRIVE", T.SIGNAL_UNOBSERVED_STOP, "failed") and drive.aborts == 0
    assert tr[-1] == (T.SIGNAL_UNOBSERVED_STOP, T.END, "verified") and m2.finished
    assert all(T.base(b) != "S_RECOVER" for _a, b, _on in tr)
    assert not [r for r in ctx.log.records("knowledge") if r["data"].get("written")]
    failed = [r for r in ctx.log.records("skill_failed") if r["data"]["status"].get("kind") == T.SIGNAL_UNOBSERVED]
    assert failed and failed[0]["data"]["status"]["signal"] == "<dict>"      # scalars only; the event has it all
    err = [r for r in ctx.log.records("error") if r["data"].get("to") == T.SIGNAL_UNOBSERVED_STOP]
    assert len(err) == 1


def test_a_known_bad_destination_is_cancelled_before_the_drive(tmp_path):
    """rd29 (§3.4, OF35): take_job accepts the first card; after 接受任务 the telemetry ids show the job's
    destination. Known bad -> S_CANCEL_JOB from SELECT, before any place row (no S_PLAN, no drive), and the
    cancel writes nothing (the record and its one evidence entry stay as they were). A destination not
    known bad plans the leg; a delivery dialogue shown at a known-bad destination still delivers."""
    from ets2bot.mission import table as T
    sel = [t for t in T.TABLE if t.src == T.SELECT]
    i = next(k for k, t in enumerate(sel) if t.dst == "S_CANCEL_JOB")
    assert T.LEARN.get(sel[i]) is None and not T.EFFECTS.get(sel[i], ())
    before = {t.dst for t in sel[:i]}
    assert {"S_DELIVER", "S_RESULTS", "S_GET_JOB", "S_SLEEP"} <= before
    assert {"S_PLAN", "S_ENTER_AREA", "S_EXIT_AREA(yard)", "S_UNKNOWN"} <= {t.dst for t in sel[i + 1:]}

    entry = {"city": DEST["city"], "city.id": DEST["city.id"], "company": DEST["company"],
             "company.id": DEST["company.id"]}
    ctx = make_ctx(tmp_path / "bad")
    ctx.knowledge.put("bad_destinations", "rt_log@bern", entry, {"log_id": "test#seed", "predicates": {"test": True}})
    m = machine(ctx, ui_and_drive_skills(), initial="S_GET_JOB")
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE)
    run(m, [o, at(o, 1.0, sim="PAUSED", screen="CURRENT_JOB"),
            at(o, 2.0, mission={"job_active": False}, events=(("job.cancelled", {"penalty": 1}),))])
    assert transitions(m) == [("S_GET_JOB", "SELECT", "verified"), ("SELECT", "S_CANCEL_JOB", "predicate"),
                              ("S_CANCEL_JOB", "SELECT", "verified"), ("SELECT", "S_GET_JOB", "predicate")]
    assert len(ctx.knowledge.evidence("bad_destinations", "rt_log@bern")) == 1
    assert not [r for r in ctx.log.records("knowledge") if r["data"].get("written")]

    ctx2 = make_ctx(tmp_path / "good")
    m2 = machine(ctx2, ui_and_drive_skills(), initial="S_GET_JOB")
    m2.step(o)
    assert transitions(m2) == [("S_GET_JOB", "SELECT", "verified"), ("SELECT", "S_PLAN", "predicate")]

    ctx3 = make_ctx(tmp_path / "dialog")
    ctx3.knowledge.put("bad_destinations", "rt_log@bern", entry, {"log_id": "test#seed", "predicates": {"test": True}})
    m3 = machine(ctx3, ui_and_drive_skills())
    shown = at(o, 0.0, sim="PAUSED", screen="DELIVERY_DIALOG")
    assert m3._selection(shown, m3._compute_goal(shown))[0] == "S_DELIVER"
    assert m3._selection(o, m3._compute_goal(o))[0] == "S_CANCEL_JOB"


class _WalkingTakeJob(StubSkill):
    """take_job under rd43, as the table sees it: each visit after a known-bad cancel takes the next list
    position (the visit count stands for P9a's event-log read here, since every cancel of the walk is a
    known-bad one); with no card at the position it fails with kind no_acceptable_job and the walk's
    evidence (the recorded list frames, the cancelled jobs' ids)."""

    def __init__(self, cards: int) -> None:
        super().__init__("take_job", verify=lambda o: bool(o.mission.get("job_active")) and o.sim == "LIVE")
        self.cards = cards

    def evidence(self, pos: int) -> dict:
        return {"kind": "no_acceptable_job", "pos": pos, "cards": self.cards,
                "frames": [f"job_list_{k}.png" for k in range(pos)],
                "cancelled": [{"company.id": DEST["company.id"], "city.id": DEST["city.id"], "pos": k}
                              for k in range(pos)]}

    def tick(self, ctx, o):
        pos = len(self.starts) - 1
        if pos >= self.cards:
            self.ticks += 1
            return SkillStatus("failed", f"no card at list position {pos} ({self.cards} cards, all cancelled)",
                               self.evidence(pos))
        return super().tick(ctx, o)


def test_no_acceptable_job_row_precedes_the_menu_retry(tmp_path):
    """rd43: S_GET_JOB's first failed row of its own, after the three of every state and before the S_MENU
    retry and its no-progress guard; no knowledge, the status logged as an error record. Any other take_job
    failure still takes the retry."""
    from ets2bot.contracts import Goal
    from ets2bot.mission import table as T
    from ets2bot.mission.machine import MissionMachine
    rows = [t for t in T.TABLE if t.src == "S_GET_JOB" and t.on == "failed"]
    assert [r.dst for r in rows[:4]] == [T.SOFTWARE_FAULT_STOP, T.ROUTE_INFEASIBLE_STOP, T.SIGNAL_UNOBSERVED_STOP,
                                         T.NO_ACCEPTABLE_JOB_STOP]
    assert {r.dst for r in rows[4:]} == {"S_MENU", T.NO_PROGRESS_STOP}
    tr = rows[3]
    assert T.LEARN.get(tr) is None and T.EFFECTS.get(tr) == ("report_error",)
    assert T.base(T.NO_ACCEPTABLE_JOB_STOP) in T.STATES
    assert not [t for t in T.TABLE if t.dst == T.NO_ACCEPTABLE_JOB_STOP and t.src != "S_GET_JOB"]
    m = MissionMachine(make_ctx(tmp_path), T.TABLE, {})
    m.state = "S_GET_JOB"
    o = obs(t=0.0, mission={"job_active": False})
    walk = SkillStatus("failed", "walk ran off the list", _WalkingTakeJob(2).evidence(2))
    assert m._first("failed", o, Goal("GET_JOB", None), m._pc(walk)).dst == T.NO_ACCEPTABLE_JOB_STOP
    other = SkillStatus("failed", "job list unparseable", {"kind": "no_job"})
    assert m._first("failed", o, Goal("GET_JOB", None), m._pc(other)).dst == "S_MENU"


def test_known_bad_cancels_walk_the_list_then_stop(tmp_path):
    """rd43 with rd29's row: a two-card list whose offers are both known bad. Each acceptance goes SELECT ->
    S_CANCEL_JOB (JOB_ACTIVE & DEST_KNOWN_BAD) -> SELECT -> S_GET_JOB, writing nothing; no no-progress guard is
    on that path, so the bound is the list's own card count: two cancels, then take_job finds no card at
    position 2 -> S_SAFE_STOP(no_acceptable_job) -> END, with the walk's evidence in full in the error record."""
    from ets2bot.mission import table as T
    entry = {"city": DEST["city"], "city.id": DEST["city.id"], "company": DEST["company"],
             "company.id": DEST["company.id"]}
    ctx = make_ctx(tmp_path)
    ctx.knowledge.put("bad_destinations", "rt_log@bern", entry, {"log_id": "test#seed", "predicates": {"test": True}})
    take = _WalkingTakeJob(2)
    ss = StubSkill("safe_stop", verify=lambda o: o.vehicle.get("standstill") is True and o.vehicle.get("pbrake"))
    sk = ui_and_drive_skills(take_job=take, safe_stop=ss)
    m = machine(ctx, sk, initial="S_GET_JOB")
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE)
    none = {"job_active": False}
    seq = []
    for k in range(take.cards):                   # accept (known bad), the cancel's screen, the cancel
        t = 3.0 * k
        seq += [at(o, t), at(o, t + 1, sim="PAUSED", screen="CURRENT_JOB"),
                at(o, t + 2, mission=none, events=(("job.cancelled", {"penalty": 1}),))]
    t = 3.0 * take.cards
    seq += [at(o, t, mission=none)] + [at(o, t + 1 + k, mission=none, vehicle={"pbrake": True}) for k in range(3)]
    run(m, seq)
    loop = [("S_GET_JOB", "SELECT", "verified"), ("SELECT", "S_CANCEL_JOB", "predicate"),
            ("S_CANCEL_JOB", "SELECT", "verified"), ("SELECT", "S_GET_JOB", "predicate")]
    assert transitions(m) == loop * take.cards + [("S_GET_JOB", T.NO_ACCEPTABLE_JOB_STOP, "failed"),
                                                  (T.NO_ACCEPTABLE_JOB_STOP, T.END, "verified")]
    assert m.finished
    assert len(take.starts) == take.cards + 1 and len(sk["cancel_job"].starts) == take.cards
    assert len(ctx.knowledge.evidence("bad_destinations", "rt_log@bern")) == 1
    assert not [r for r in ctx.log.records("knowledge") if r["data"].get("written")]
    err = [r for r in ctx.log.records("error") if r["data"].get("to") == T.NO_ACCEPTABLE_JOB_STOP]
    assert len(err) == 1 and err[0]["data"]["evidence"] == take.evidence(take.cards)
    assert err[0]["data"]["status"]["frames"] == "<list>"          # the scalar summary; the evidence has it all
    causes = [r["data"] for r in ctx.log.records("transition") if r["data"].get("cause")]
    assert [(d["to"], d["cause"], d["dest"]) for d in causes] ==         [("S_CANCEL_JOB", T.CAUSE_DEST_KNOWN_BAD, "rt_log@bern")] * take.cards     # one per known-bad acceptance


def test_no_acceptable_job_is_not_the_retry_guard(tmp_path):
    """rd43 against the S_MENU retry: an earlier take_job failure at the same place under the same goal (its
    S_MENU retry noted) does not turn the walk's end into S_SAFE_STOP(no_progress): the cause stays
    no_acceptable_job."""
    from ets2bot.mission import table as T
    none = {"job_active": False}

    def visits(path, second):
        take = StubSkill("take_job", fail=lambda o: o.sim == "PAUSED" and o.screen == "JOB_LIST")
        take.data = lambda o: {"kind": "no_job"} if len(take.starts) == 1 else second
        m = machine(make_ctx(path), ui_and_drive_skills(take_job=take), initial="S_GET_JOB")
        run(m, [obs(t=0.0, mission=none), obs(t=1.0, mission=none, sim="PAUSED", screen="JOB_LIST"),
                obs(t=2.0, mission=none), obs(t=3.0, mission=none, sim="PAUSED", screen="JOB_LIST")])
        tr = transitions(m)
        assert tr[0] == ("S_GET_JOB", "S_MENU", "failed") and len(take.starts) == 2
        return tr

    tr = visits(tmp_path / "walk", _WalkingTakeJob(1).evidence(1))
    assert ("S_GET_JOB", T.NO_ACCEPTABLE_JOB_STOP, "failed") in tr
    assert ("S_GET_JOB", T.NO_PROGRESS_STOP, "failed") not in tr
    # control: the same second failure with any other kind is the retry's repeat at the same place
    tr = visits(tmp_path / "retry", {"kind": "no_job"})
    assert ("S_GET_JOB", T.NO_PROGRESS_STOP, "failed") in tr


def test_the_known_bad_cancel_carries_a_structured_cause(tmp_path):
    """rd43: take_job reads why S_CANCEL_JOB was entered from a field, not from the row's text. The
    SELECT -> S_CANCEL_JOB record of the DEST_KNOWN_BAD row has cause "dest_known_bad" and the destination's
    bad_destinations key; no other row carries a cause, and a cancel entered from S_DELIVER (an undeliverable
    place, not a known-bad one) has none."""
    from ets2bot.mission import table as T
    assert T.CAUSE_DEST_KNOWN_BAD == "dest_known_bad"
    assert [(t.src, t.dst) for t in T.CAUSES] == [(T.SELECT, "S_CANCEL_JOB")]
    entry = {"city": DEST["city"], "city.id": DEST["city.id"], "company": DEST["company"],
             "company.id": DEST["company.id"]}
    ctx = make_ctx(tmp_path / "bad")
    ctx.knowledge.put("bad_destinations", "rt_log@bern", entry, {"log_id": "test#seed", "predicates": {"test": True}})
    m = machine(ctx, ui_and_drive_skills(), initial="S_GET_JOB")
    o = obs(t=0.0, mission=job(), place="ON_LANE", place_ref=LANE)
    m.step(o)
    recs = [r["data"] for r in ctx.log.records("transition")]
    into = [d for d in recs if d["to"] == "S_CANCEL_JOB"]
    assert len(into) == 1 and into[0]["from"] == T.SELECT and into[0]["after"] == "S_GET_JOB"
    assert into[0]["cause"] == T.CAUSE_DEST_KNOWN_BAD and into[0]["dest"] == "rt_log@bern"
    assert all("cause" not in d for d in recs if d["to"] != "S_CANCEL_JOB")
    # the selection itself returns the fields it logs
    m2 = machine(ctx, ui_and_drive_skills(), initial="S_GET_JOB")
    assert m2._selection(o, m2._compute_goal(o))[3] == {"cause": T.CAUSE_DEST_KNOWN_BAD, "dest": "rt_log@bern"}
    # a cancel for an undeliverable place (S_DELIVER, no pose left) is not a known-bad one: no cause
    ctx2 = make_ctx(tmp_path / "place")
    deliver = StubSkill("deliver", fail=lambda o: True, data={"kind": "no_hud", "preconditions_verified": True,
                                                              "poses_left": 0})
    m3 = machine(ctx2, ui_and_drive_skills(deliver=deliver))
    force_state(m3, "S_DELIVER", o)
    m3.step(at(o, 1.0))
    into = [r["data"] for r in ctx2.log.records("transition") if r["data"]["to"] == "S_CANCEL_JOB"]
    assert into and all("cause" not in d for d in into)


# ----------------------------------------------------------------------------- unload spots (rd56)
SPOT_POSES = ("spot:20:2:0:+", "spot:20:2:0:-", "mark:20")     # one spot in both directions, then the mark


def _pose_walk(tmp_path, poses, report_pose=True):
    """S_ENTER_AREA reaches each pose in turn (its verified status: pose, poses_left, as P9b's enter_area);
    deliver (a UI skill: no pose) fails no_hud at each: HUD_TOO_FAR, the game refuses the delivery there."""
    ctx = make_ctx(tmp_path)
    enter = StubSkill("enter_area", verify=lambda o: o.place == "AT_MARK")

    def reached(o):
        n = len(enter.starts)
        d = {"poses_left": len(poses) - n}
        return {"pose": poses[n - 1], **d} if report_pose else d
    enter.data = reached
    deliver = StubSkill("deliver", fail=lambda o: o.screen == "HUD_TOO_FAR", why_fail="距离太远，无法跳过泊车",
                        data={"kind": "no_hud", "preconditions_verified": True})
    m = machine(ctx, ui_and_drive_skills(enter_area=enter, deliver=deliver))
    ref = (0x20, True)
    o = obs(t=0.0, mission=job(), place="IN_COMPANY", place_ref=ref)
    force_state(m, "S_ENTER_AREA", o)
    seq = []
    for k in range(len(poses)):
        t = 2.0 * k + 1.0
        seq += [at(o, t, place="AT_MARK"), at(o, t + 1.0, screen="HUD_TOO_FAR")]
    run(m, seq)
    return ctx, m


@pytest.mark.parametrize("at_goal,mission,want", [
    (True, "job", [("S_EXIT_AREA(yard)", "S_ENTER_AREA", "verified")]),
    (False, "job", [("S_EXIT_AREA(yard)", "SELECT", "verified"), ("SELECT", "S_PLAN", "predicate")]),
    (True, "none", [("S_EXIT_AREA(yard)", "SELECT", "verified"), ("SELECT", "S_GET_JOB", "predicate")]),
])
def test_exit_at_a_start_whose_gate_is_a_goal_node_enters_the_area(tmp_path, at_goal, mission, want):
    """rd74: exit_area verified at a start whose gate node is a goal node of the next leg reports
    data["at_goal"] = True; with an area goal (here DELIVER) the next state is S_ENTER_AREA, placed before the
    ON_LANE -> selection row, so S_PLAN does not route past the gate and back. Without at_goal: selection
    (S_PLAN). With at_goal but no area goal (no job: GET_JOB): selection as before."""
    ctx = make_ctx(tmp_path)
    data = {"at_goal": True} if at_goal else {}
    m = machine(ctx, ui_and_drive_skills(exit_area=StubSkill("exit_area", verify=lambda o: o.place == "ON_LANE",
                                                             data=data)))
    ms = job() if mission == "job" else {"job_active": False}
    o = obs(t=0.0, mission=ms, place="IN_COMPANY", place_ref=(0x10, False))
    force_state(m, "S_EXIT_AREA(yard)", o)
    run(m, [obs(t=1.0, mission=ms, place="ON_LANE", place_ref=LANE)])
    assert transitions(m) == want


def test_each_direction_of_an_unload_spot_is_its_own_pose(tmp_path):
    """rd56: until OF39 an unload spot is two pose goals, one per direction of its axis, at one place. deliver
    does not know the pose; S_DELIVER's rows have it, and the poses left, from S_ENTER_AREA's verified status
    (PredCtx.arrival). No HUD_DELIVER in one direction learns that pose and goes to S_ENTER_AREA for the next
    (rd65); the other direction at the same place is another pose, not a repeat; no HUD_DELIVER at the last of
    the finite set cancels."""
    ctx, m = _pose_walk(tmp_path, SPOT_POSES)
    walk = [("S_ENTER_AREA", "S_DELIVER", "verified"), ("S_DELIVER", "S_ENTER_AREA", "failed")]
    assert transitions(m) == walk * (len(SPOT_POSES) - 1) + [("S_ENTER_AREA", "S_DELIVER", "verified"),
                                                              ("S_DELIVER", "S_CANCEL_JOB", "failed")]
    k = ctx.knowledge
    assert json.load(open(k.path("delivery_failures"), encoding="utf-8")) == {f"rt_log@bern#{p}": 1 for p in SPOT_POSES}
    starts = [r["data"].get("arrival") for r in ctx.log.records("skill_start") if r["state"] == "S_DELIVER"]
    assert starts == [{"pose": p, "poses_left": len(SPOT_POSES) - 1 - i} for i, p in enumerate(SPOT_POSES)]


def test_without_the_reached_pose_both_directions_are_one_place(tmp_path):
    """The dependency the walk has on S_ENTER_AREA's verified ``pose``: without it the two directions of the
    spot are the same place under the same goal, and S_DELIVER's second no_hud is the no-progress repeat."""
    from ets2bot.mission import table as T
    ctx, m = _pose_walk(tmp_path, SPOT_POSES, report_pose=False)
    assert ("S_DELIVER", T.NO_PROGRESS_STOP, "failed") in transitions(m)


def test_only_no_hud_at_the_last_pose_cancels_the_job(tmp_path):
    """The cancel row is "no HUD_DELIVER at every map goal pose": a UI failure at the last pose (no
    DELIVERY_DIALOG at the end of the activate window) is S_DELIVER's UI failure row, not a cancel."""
    from ets2bot.mission import table as T
    rows = [t for t in T.TABLE if t.src == "S_DELIVER" and t.on == "failed" and t.dst == "S_CANCEL_JOB"]
    assert len(rows) == 1 and T.LEARN[rows[0]] is T.LEARN_DELIVERY_FAIL
    ctx = make_ctx(tmp_path)
    deliver = StubSkill("deliver", fail=lambda o: o.t >= 1.0, why_fail="no DELIVERY_DIALOG at the window's end",
                        data={"kind": "no_dialog", "preconditions_verified": True})
    m = machine(ctx, ui_and_drive_skills(deliver=deliver))
    o = obs(t=0.0, mission=job(), place="AT_MARK", place_ref=(0x20, True))
    m._log_obs(o)
    m._enter("S_DELIVER", o, m._compute_goal(o), cause="test setup", arrival={"pose": "mark:20", "poses_left": 0})
    m.step(at(o, 1.0))
    assert transitions(m)[0] == ("S_DELIVER", "S_MENU", "failed")
    assert not os.path.exists(ctx.knowledge.path("delivery_failures"))


def test_no_hud_with_the_place_at_the_mark_goes_to_the_next_pose(tmp_path):
    """rd65: S_DELIVER's no_hud goes to S_ENTER_AREA, not SELECT: where the place still reads AT_MARK, SELECT's
    AT_MARK row would re-enter S_DELIVER at the same pose. That reading with deliver's no_hud is a disagreement
    of the place facet and the skill: an error record (cause facet_disagreement) for each such failure, and
    none where the facet agrees."""
    from ets2bot.mission import table as T
    rows = [t for t in T.TABLE if t.src == "S_DELIVER" and t.on == "failed" and t.dst == "S_ENTER_AREA"]
    assert len(rows) == 1 and T.LEARN[rows[0]] is T.LEARN_DELIVERY_FAIL
    ctx = make_ctx(tmp_path)
    enter = StubSkill("enter_area", verify=lambda o: o.place == "AT_MARK")
    enter.data = lambda o: {"pose": SPOT_POSES[len(enter.starts) - 1],
                            "poses_left": len(SPOT_POSES) - len(enter.starts)}
    deliver = StubSkill("deliver", fail=lambda o: o.screen == "HUD_TOO_FAR", why_fail="距离太远，无法跳过泊车",
                        data={"kind": "no_hud", "preconditions_verified": True})
    m = machine(ctx, ui_and_drive_skills(enter_area=enter, deliver=deliver))
    o = obs(t=0.0, mission=job(), place="IN_COMPANY", place_ref=(0x20, True))
    force_state(m, "S_ENTER_AREA", o)
    run(m, [at(o, 1.0, place="AT_MARK"), at(o, 2.0, place="AT_MARK", screen="HUD_TOO_FAR"),
            at(o, 3.0, place="AT_MARK"), at(o, 4.0, screen="HUD_TOO_FAR")])
    assert transitions(m) == [("S_ENTER_AREA", "S_DELIVER", "verified"), ("S_DELIVER", "S_ENTER_AREA", "failed"),
                              ("S_ENTER_AREA", "S_DELIVER", "verified"), ("S_DELIVER", "S_ENTER_AREA", "failed")]
    assert [s_ for s_, _g in enter.starts] == [0.0, 2.0, 4.0]       # one S_ENTER_AREA visit per pose
    dis = [r for r in ctx.log.records("error") if r["data"].get("cause") == "facet_disagreement"]
    assert len(dis) == 1 and dis[0]["data"]["facets"]["place"] == "AT_MARK" and dis[0]["data"]["to"] == "S_ENTER_AREA"
    assert json.load(open(ctx.knowledge.path("delivery_failures"), encoding="utf-8")) == \
        {f"rt_log@bern#{p}": 1 for p in SPOT_POSES[:2]}
