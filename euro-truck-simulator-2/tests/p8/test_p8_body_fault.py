"""S_BODY_FAULT (§2.6.3, §3.7 BodyFault channel), both branches:

* a fault with ``preconditions_ok`` false: the trial did not count -> ``Body.clear(f.name)``, logged,
  goal selection re-enters the interrupted state;
* a fault with ``preconditions_ok`` true: verified -> ``S_SAFE_STOP(body_fault)``; the fault stays
  latched and never preempts again; with a ``parkingbrake`` fault S_SAFE_STOP is verified by
  v = 0 and PAUSED (not by the parking brake).
"""
from __future__ import annotations

from ets2bot.mission import table as T

from p8_helpers import (  # noqa: F401 (repo_knowledge_untouched is a fixture)
    FakeBody,
    StubSkill,
    at,
    fault,
    force_state,
    machine,
    make_ctx,
    obs,
    rest_stop,
    transitions,
    repo_knowledge_untouched,
)

POI = {"prefabUid": "661b8d8fcb84aaaa", "x": 1.0, "y": 2.0}


def sleeping_machine(tmp_path, body):
    """The machine in S_SLEEP at a rest spot (the state a body fault interrupts)."""
    ctx = make_ctx(tmp_path, trip=[rest_stop()], body=body)
    sleep = StubSkill("sleep")
    ss = StubSkill("safe_stop", verify=lambda o: True)
    m = machine(ctx, {"sleep": sleep, "safe_stop": ss})
    o = obs(t=0.0, place="IN_PARKING", place_ref=dict(POI), rig_in_trigger=True)
    force_state(m, "S_SLEEP", o)
    return ctx, m, sleep, o


def test_not_a_trial_is_cleared_and_the_interrupted_state_resumes(tmp_path):
    f = fault("engineelect", ok=False, t_hold=3.0, wanted=False, seen=True)
    body = FakeBody([f])
    ctx, m, sleep, o = sleeping_machine(tmp_path, body)
    m.step(at(o, 1.0, body_faults=body.faults()))
    assert m.state == "S_BODY_FAULT(engineelect)" and sleep.aborts == 1
    assert m.subject is f
    m.step(at(o, 1.1, body_faults=body.faults()))            # decided in this tick
    assert body.cleared == ["engineelect"]
    assert transitions(m) == [("S_SLEEP", "S_BODY_FAULT", "predicate"),
                              ("S_BODY_FAULT(engineelect)", "SELECT", "verified"),
                              ("SELECT", "S_SLEEP", "predicate")]
    assert m.state == "S_SLEEP" and len(sleep.starts) == 2   # re-entered: the skill commands the toggle afresh
    recs = ctx.log.records("body.fault")
    assert len(recs) == 1 and recs[0]["data"]["verdict"] == "not_counted" and recs[0]["data"]["cleared"] is True
    assert recs[0]["data"]["fault"]["name"] == "engineelect"
    # the estimator's next observation has no fault (Body.clear unlatched it): nothing preempts
    m.step(at(o, 1.2, body_faults=body.faults()))
    assert m.state == "S_SLEEP"


def test_a_decided_fault_seen_once_more_does_not_preempt_again(tmp_path):
    """An observation taken before the clear still shows the fault: it is decided, so no loop."""
    f = fault("lblinker", ok=False)
    ctx, m, sleep, o = sleeping_machine(tmp_path, FakeBody([f]))
    m.step(at(o, 1.0, body_faults=(f,)))
    m.step(at(o, 1.1, body_faults=(f,)))
    assert m.state == "S_SLEEP"
    m.step(at(o, 1.2, body_faults=(f,)))                     # stale observation
    assert m.state == "S_SLEEP"
    assert [h[2] for h in m.history].count("S_BODY_FAULT") == 1


def test_a_relatch_after_clear_is_a_new_fault(tmp_path):
    f1 = fault("lblinker", ok=False, t_hold=1.0)
    f2 = fault("lblinker", ok=True, t_hold=5.0)
    ctx, m, sleep, o = sleeping_machine(tmp_path, FakeBody([f1]))
    m.step(at(o, 1.0, body_faults=(f1,)))
    m.step(at(o, 1.1, body_faults=(f1,)))
    m.step(at(o, 2.0, body_faults=()))
    m.step(at(o, 6.0, body_faults=(f2,)))
    assert m.state == "S_BODY_FAULT(lblinker)" and m.subject is f2


def test_verified_fault_goes_to_safe_stop_and_stays_latched(tmp_path):
    f = fault("lblinker", ok=True, wanted="left", seen="off")
    body = FakeBody([f])
    ctx = make_ctx(tmp_path, body=body)
    drive = StubSkill("drive_leg")
    ss = StubSkill("safe_stop", verify=lambda o: o.vehicle.get("standstill") is True and o.vehicle.get("pbrake"))
    m = machine(ctx, {"drive_leg": drive, "safe_stop": ss})
    o = obs(t=0.0, vehicle={"speed": 20.0, "standstill": False})
    force_state(m, "S_DRIVE", o)
    m.step(at(o, 1.0, body_faults=(f,)))
    m.step(at(o, 1.1, body_faults=(f,)))
    assert m.state == "S_SAFE_STOP(body_fault)"
    assert body.cleared == []                               # stays latched
    assert T.fault_id(f) in m.decided_faults
    rec = ctx.log.records("body.fault")[-1]["data"]
    assert rec["verdict"] == "verified" and rec["fault"]["preconditions_ok"] is True
    failed = [r for r in ctx.log.records("skill_failed") if r["state"] == "S_BODY_FAULT(lblinker)"]
    assert failed and failed[0]["data"]["status"]["decision"] == "verified"
    # stopping: not yet verified (moving); then v = 0 and parking brake -> END
    m.step(at(o, 2.0, body_faults=(f,), vehicle={"speed": 5.0, "standstill": False, "pbrake": False}))
    assert m.state == "S_SAFE_STOP(body_fault)"
    m.step(at(o, 3.0, body_faults=(f,), vehicle={"speed": 0.0, "standstill": True, "pbrake": True}))
    assert m.finished and m.history[-1][1:4] == ("S_SAFE_STOP(body_fault)", "END", "verified")


def test_parkingbrake_fault_safe_stop_is_verified_by_standstill_and_pause(tmp_path):
    f = fault("parkingbrake", ok=True, wanted=True, seen=False)
    ctx = make_ctx(tmp_path, body=FakeBody([f]))
    # the safe-stop stub claims success as soon as it is standing; the machine checks the table's predicate
    ss = StubSkill("safe_stop", verify=lambda o: o.vehicle.get("standstill") is True)
    m = machine(ctx, {"drive_leg": StubSkill("drive_leg"), "safe_stop": ss})
    o = obs(t=0.0, vehicle={"speed": 20.0, "standstill": False})
    force_state(m, "S_DRIVE", o)
    m.step(at(o, 1.0, body_faults=(f,)))
    m.step(at(o, 1.1, body_faults=(f,)))
    assert m.state == "S_SAFE_STOP(body_fault)"
    m.step(at(o, 2.0, body_faults=(f,), vehicle={"speed": 3.0, "standstill": False}))
    assert not m.finished
    # standing, brake released (arcade braking at standstill would select reverse), not yet paused
    m.step(at(o, 3.0, body_faults=(f,), sim="PAUSED", vehicle={"speed": 0.0, "standstill": True, "pbrake": False}))
    assert m.finished and m.history[-1][1:4] == ("S_SAFE_STOP(body_fault)", "END", "verified")


def test_safe_stop_predicate_with_and_without_parkingbrake_fault():
    row = next(t for t in T.TABLE if t.src == "S_SAFE_STOP" and t.on == "verified")
    pb = (fault("parkingbrake", ok=True),)
    held_live = obs(vehicle={"standstill": True, "pbrake": True})
    free_paused = obs(sim="PAUSED", vehicle={"standstill": True, "pbrake": False})
    moving_paused = obs(sim="PAUSED", vehicle={"standstill": False, "pbrake": False})
    assert row.predicate(held_live, None) is True
    assert row.predicate(free_paused, None) is False
    assert row.predicate(at(held_live, 0.0, body_faults=pb), None) is False      # the brake is not the test
    assert row.predicate(at(free_paused, 0.0, body_faults=pb), None) is True
    assert row.predicate(at(moving_paused, 0.0, body_faults=pb), None) is False
    assert row.predicate(obs(process="NO_GAME", sim="NA"), None) is True         # nothing left to stop


def test_oldest_undecided_fault_first(tmp_path):
    a = fault("light", ok=False, t_hold=7.0)
    b = fault("rblinker", ok=False, t_hold=2.0)
    body = FakeBody([a, b])
    ctx, m, sleep, o = sleeping_machine(tmp_path, body)
    m.step(at(o, 8.0, body_faults=body.faults()))
    assert m.state == "S_BODY_FAULT(rblinker)"
    m.step(at(o, 8.1, body_faults=body.faults()))            # rblinker cleared -> S_SLEEP
    m.step(at(o, 8.2, body_faults=body.faults()))            # light is next
    assert m.state == "S_BODY_FAULT(light)"
    m.step(at(o, 8.3, body_faults=body.faults()))
    assert body.cleared == ["rblinker", "light"] and m.state == "S_SLEEP"


def test_pause_and_settings_rows_come_before_the_body_fault_row(tmp_path):
    f = fault("lblinker", ok=False)
    ctx = make_ctx(tmp_path, body=FakeBody([f]))
    m = machine(ctx, {"drive_leg": StubSkill("drive_leg"), "menus": StubSkill("menus")})
    force_state(m, "S_DRIVE", obs(t=0.0))
    m.step(obs(t=1.0, sim="PAUSED", screen="PAUSE_EMPTY", body_faults=(f,)))
    assert m.state == "S_MENU"
    m.step(obs(t=2.0, sim="PAUSED", screen="SETTINGS", body_faults=(f,)))
    assert m.state == "S_HANDS_OFF"


def test_clear_refused_goes_to_safe_stop(tmp_path):
    f = fault("light", ok=False)
    body = FakeBody([f], clear_raises=True)
    ctx, m, sleep, o = sleeping_machine(tmp_path, body)
    m.step(at(o, 1.0, body_faults=(f,)))
    m.step(at(o, 1.1, body_faults=(f,)))
    assert m.state == "S_SAFE_STOP(body_fault)"
    assert ctx.log.records("body.fault")[-1]["data"]["cleared"] is False


def test_a_registered_body_fault_skill_replaces_the_built_in(tmp_path):
    f = fault("light", ok=False)
    body = FakeBody([f])
    ctx = make_ctx(tmp_path, body=body)
    own = StubSkill("body_fault", verify=lambda o: True, data={"decision": "cleared"})
    m = machine(ctx, {"body_fault": own, "drive_leg": StubSkill("drive_leg"), "plan_trip": StubSkill("plan_trip")})
    force_state(m, "S_DRIVE", obs(t=0.0))
    m.step(obs(t=1.0, body_faults=(f,)))
    m.step(obs(t=1.1, body_faults=(f,)))
    assert own.ticks == 1 and body.cleared == []
    assert transitions(m)[-2:] == [("S_BODY_FAULT(light)", "SELECT", "verified"), ("SELECT", "S_PLAN", "predicate")]


def test_body_fault_facet_change_is_logged(tmp_path):
    f = fault("lblinker", ok=False)
    ctx, m, sleep, o = sleeping_machine(tmp_path, FakeBody([f]))
    m.step(at(o, 1.0, body_faults=(f,)))
    ch = [r for r in ctx.log.records("obs_change") if r["data"]["facet"] == "body_faults"]
    assert ch and ch[-1]["data"]["new"] == [["lblinker", 1.0, False]]
