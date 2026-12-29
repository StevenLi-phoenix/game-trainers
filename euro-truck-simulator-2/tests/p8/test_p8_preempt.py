"""Preemption order (§2.6.3): the global preemptions are evaluated first every tick, in table order;
the first that holds wins; a preemption to the state the machine is already in (any argument) is a
no-op and blocks the lower rows; S_SAFE_STOP is never preempted; the pause / load / crash / off-road
rows apply only where the table's state flags say so."""
from __future__ import annotations

import dataclasses

import pytest

from p8_helpers import (  # noqa: F401 (repo_knowledge_untouched is a fixture)
    StubSkill,
    at,
    fault,
    force_state,
    machine,
    make_ctx,
    obs,
    repo_knowledge_untouched,
)

CRASH = ("player.fined", {"fine.offence": "crash", "fine.amount": 100})

# (field to clear, expected destination when this condition is the highest one that holds)
LADDER = [
    ("stop_requested", "S_SAFE_STOP"),
    ("process", "S_BOOT"),
    ("screen", "S_HANDS_OFF"),
    ("sim", "S_MENU"),
    ("events", "S_RECOVER(collision)"),
    ("place", "S_RECOVER(offroad)"),
    ("body_faults", "S_BODY_FAULT(lblinker)"),
]
CLEARED = {"stop_requested": False, "process": "RUNNING", "screen": "NOT_READ", "sim": "LIVE",
           "events": (), "place": "ON_LANE", "body_faults": ()}


def everything(t=1.0):
    """An observation where every preemption condition holds at once."""
    return obs(t=t, stop_requested=True, process="NO_GAME", screen="SETTINGS", sim="PAUSED", events=(CRASH,),
               place="OFF_ROAD", body_faults=(fault("lblinker"),))


def drive_machine(tmp_path):
    ctx = make_ctx(tmp_path)
    drive = StubSkill("drive_leg")
    skills = {"drive_leg": drive, "safe_stop": StubSkill("safe_stop"), "boot": StubSkill("boot"),
              "menus": StubSkill("menus"), "recover": StubSkill("recover")}
    m = machine(ctx, skills)
    force_state(m, "S_DRIVE", obs(t=0.0))
    return m, drive


@pytest.mark.parametrize("level", range(len(LADDER)))
def test_highest_preemption_wins(tmp_path, level):
    m, drive = drive_machine(tmp_path)
    clear = {f: CLEARED[f] for f, _ in LADDER[:level]}
    o = dataclasses.replace(everything(), **clear)
    m.step(o)
    assert m.state == LADDER[level][1]
    t, src, dst, on, why = m.history[0]
    assert (src, dst, on) == ("S_DRIVE", LADDER[level][1].split("(")[0] if level == 6 else LADDER[level][1],
                              "predicate")
    assert drive.aborts == 1                             # the interrupted skill was aborted
    tr = [r for r in m.ctx.log.records("transition") if r["data"]["from"] == "S_DRIVE"]
    assert tr and tr[0]["data"]["on"] == "predicate"


def test_no_preemption_holds_nothing_fires(tmp_path):
    m, drive = drive_machine(tmp_path)
    m.step(obs(t=1.0))
    assert m.state == "S_DRIVE" and m.history == [] and drive.ticks == 1


def test_safe_stop_is_never_preempted(tmp_path):
    ctx = make_ctx(tmp_path)
    ss = StubSkill("safe_stop")
    m = machine(ctx, {"safe_stop": ss})
    force_state(m, "S_SAFE_STOP", obs(t=0.0, vehicle={"standstill": False}))
    m.step(at(everything(), 1.0, process="RUNNING", vehicle={"standstill": False}))
    assert m.state == "S_SAFE_STOP" and m.history == [] and ss.ticks == 1


def test_preemption_to_the_current_state_blocks_lower_rows(tmp_path):
    ctx = make_ctx(tmp_path)
    m = machine(ctx, {})
    force_state(m, "S_HANDS_OFF", obs(t=0.0, sim="PAUSED", screen="SETTINGS"))
    # settings still open, and a body fault: the settings row (3) holds first and is the current state
    m.step(obs(t=1.0, sim="PAUSED", screen="SETTINGS", body_faults=(fault(),)))
    assert m.state == "S_HANDS_OFF" and m.history == []
    # S_BOOT with NO_GAME while paused-looking data: the boot row holds and is the current state
    m2 = machine(make_ctx(tmp_path / "b"), {"boot": StubSkill("boot")})
    force_state(m2, "S_BOOT", obs(t=0.0, process="NO_GAME", sim="NA"))
    m2.step(obs(t=1.0, process="NO_GAME", sim="PAUSED", body_faults=(fault(),)))
    assert m2.state == "S_BOOT" and m2.history == []


@pytest.mark.parametrize("state,skill,expected", [
    ("S_SLEEP", "sleep", "S_SLEEP"),          # the sleep flow pauses the game: expected
    ("S_DELIVER", "deliver", "S_DELIVER"),    # dialogs are a pause: expected
    ("S_DRIVE", "drive_leg", "S_MENU"),       # a pause while driving is not expected
    ("S_PLAN", "plan_trip", "S_MENU"),
])
def test_pause_preempts_only_where_not_expected(tmp_path, state, skill, expected):
    ctx = make_ctx(tmp_path)
    m = machine(ctx, {skill: StubSkill(skill), "menus": StubSkill("menus")})
    force_state(m, state, obs(t=0.0))
    m.step(obs(t=1.0, sim="PAUSED", screen="PAUSE_EMPTY"))
    assert m.state == expected


@pytest.mark.parametrize("state,skill,process,expected", [
    ("S_SLEEP", "sleep", "LOADING", "S_SLEEP"),      # the sleep transition is a load: its own timeout bounds it
    ("S_TOW", "tow", "LOADING", "S_TOW"),            # the tow teleport is a load
    ("S_SLEEP", "sleep", "NO_GAME", "S_BOOT"),       # the game left: always S_BOOT
    ("S_DRIVE", "drive_leg", "LOADING", "S_BOOT"),
])
def test_loading_preempts_outside_load_flows(tmp_path, state, skill, process, expected):
    ctx = make_ctx(tmp_path)
    m = machine(ctx, {skill: StubSkill(skill), "boot": StubSkill("boot")})
    force_state(m, state, obs(t=0.0))
    m.step(obs(t=1.0, process=process, sim="NA"))
    assert m.state == expected


@pytest.mark.parametrize("state,skill,expected", [
    ("S_DRIVE", "drive_leg", "S_RECOVER(collision)"),
    ("S_EXIT_AREA(yard)", "exit_area", "S_RECOVER(collision)"),
    ("S_GET_JOB", "take_job", "S_GET_JOB"),          # a UI state does not move the rig
])
def test_crash_preempts_moving_states(tmp_path, state, skill, expected):
    ctx = make_ctx(tmp_path)
    m = machine(ctx, {skill: StubSkill(skill), "recover": StubSkill("recover")})
    force_state(m, state, obs(t=0.0))
    m.step(obs(t=1.0, events=(CRASH,)))
    assert m.state == expected
    assert [r["data"]["event"] for r in ctx.log.records("fine")] == ["player.fined"]


@pytest.mark.parametrize("state,skill,expected", [
    ("S_DRIVE", "drive_leg", "S_RECOVER(offroad)"),
    ("S_ENTER_AREA", "enter_area", "S_RECOVER(offroad)"),
    ("S_RECOVER(stuck)", "recover", "S_RECOVER(stuck)"),   # recovery is the way back from off-road
    ("S_REFUEL", "refuel", "S_REFUEL"),
])
def test_offroad_preempts_driving_states(tmp_path, state, skill, expected):
    ctx = make_ctx(tmp_path)
    m = machine(ctx, {skill: StubSkill(skill), "recover": StubSkill("recover")})
    force_state(m, state, obs(t=0.0))
    m.step(obs(t=1.0, place="OFF_ROAD"))
    assert m.state == expected


def test_stop_request_from_any_preemptible_state(tmp_path):
    for state, skill in [("S_BOOT", "boot"), ("S_MENU", "menus"), ("S_HANDS_OFF", None), ("S_SLEEP", "sleep"),
                         ("S_BODY_FAULT", None), ("S_IDENT", "ident_live")]:
        ctx = make_ctx(tmp_path / state)
        skills = {"safe_stop": StubSkill("safe_stop")}
        if skill:
            skills[skill] = StubSkill(skill)
        m = machine(ctx, skills)
        force_state(m, state, obs(t=0.0, body_faults=(fault(),)))
        m.step(obs(t=1.0, stop_requested=True, body_faults=(fault(),)))
        assert m.state == "S_SAFE_STOP", state
