"""UI steps end on idle evidence, not on a duration (§2.6.3 "UI steps", rd9; §7 P8 tests).

The UI skills (P9a) report their trials on a running status: ``data["trial"] = {step, screen, t}``, an
input sent on an idle screen whose effect is pending, and ``data["no_effect"] = {step, screen, t, why}``,
idle on the same screen since the input (the counted trial failed). The machine checks both on the
observation (``Observation.screen_idle``, P7), fires the state's own timeout row on a no_effect verdict,
waits while the screen is busy, and bounds a duration only at n >= 59 samples of one situation:
seeded keys as learned ones, ``ui.step`` never.

``activate`` at a LIVE HUD prompt (rd15, S_SLEEP and S_DELIVER) is the exception: idle on the prompt is
no evidence, so its verdict is the skill's ``no_dialog`` at the end of the window of
``step:<S>@<prompt>|activate`` at n >= 59, and below that there is none."""
from __future__ import annotations

import dataclasses
import json
import os

from ets2bot.contracts import Observation
from ets2bot.mission import table as T
from ets2bot.mission.machine import N_TOL

from p8_helpers import (  # noqa: F401 (repo_knowledge_untouched is a fixture)
    HAS_IDLE,
    StubSkill,
    at,
    machine,
    make_ctx,
    obs,
    rest_stop,
    transitions,
    repo_knowledge_untouched,
)

YES = {"step": "no_vehicle.yes", "screen": "NO_VEHICLE", "t": 1.0}


def seed(ctx, n, **max_s):
    """ui_timing records of n samples; keyword ``a__b`` is key ``a.b``."""
    for k, v in max_s.items():
        head, _, tail = k.partition("__")
        key = f"{head}:{tail}" if head in ("step", "state") else f"{head}.{tail}"
        ctx.knowledge.put("ui_timing", key, {"max_s": v, "n": n},
                          {"log_id": "test#seed", "predicates": {"test": True}})


def no_vehicle(t=0.0, **kw):
    kw.setdefault("screen_idle", True)
    return obs(t=t, sim="PAUSED", screen="NO_VEHICLE", mission={"job_active": False}, **kw)


def take_job(script, first_visit_only=False):
    """take_job stub: ``script(o)`` gives the status data of each tick; verified on job_active and LIVE.
    ``first_visit_only``: a later visit sends nothing (reports no trial)."""
    sk = StubSkill("take_job", verify=lambda o: bool(o.mission.get("job_active")) and o.sim == "LIVE")
    sk.data = (lambda o: script(o) if len(sk.starts) <= 1 else {}) if first_visit_only else script
    return sk


def get_job_machine(ctx, skill):
    return machine(ctx, {"take_job": skill, "menus": StubSkill("menus"), "unknown": StubSkill("unknown")},
                   initial="S_GET_JOB")


# ----------------------------------------------------------------------------- bounds
def test_states_whose_timeout_is_idle_evidence():
    """§2.6.3 table: the timeout cell reads "idle evidence" (plus the unknown procedure); S_BOOT's is the
    n >= 59 backstop only."""
    assert {s for s, sp in T.STATES.items() if sp.idle_ends} == {
        "S_MENU", "S_UNKNOWN", "S_GET_JOB", "S_SLEEP", "S_DELIVER", "S_RESULTS", "S_TOW", "S_CANCEL_JOB"}
    assert all("ui.step" not in alt for sp in T.STATES.values() for alt in sp.timeout.alts)
    assert T.NEVER_BOUND == frozenset({"ui.step"})


def test_a_seeded_key_below_59_or_ui_step_never_bounds_a_step(tmp_path):
    """Two reference cases: menu.desktop_to_drive with n = 53 and ui.step with n = 59. Neither is a
    bound; each is kept as a record and logged once."""
    ctx = make_ctx(tmp_path)
    seed(ctx, 53, menu__desktop_to_drive=6.0)
    seed(ctx, N_TOL, ui__step=6.0)
    seed(ctx, N_TOL - 1, **{"step__S_MENU@DESKTOP|-": 3.0})
    m = machine(ctx, {"menus": StubSkill("menus"), "unknown": StubSkill("unknown")}, initial="S_MENU")
    m.step(obs(t=0.0, sim="PAUSED", screen="DESKTOP"))
    assert m._ui_bound == float("inf")
    m.step(obs(t=1e6, sim="PAUSED", screen="DESKTOP"))
    assert m.state == "S_MENU"
    of = {r["data"]["quantity"]: r["data"] for r in ctx.log.records("open_fact")}
    assert of["ui_timing menu.desktop_to_drive"]["n"] == 53
    assert abs(of["ui_timing menu.desktop_to_drive"]["confidence"] - (1 - 0.95 ** 53)) < 1e-12
    assert of["ui_timing step:S_MENU@DESKTOP|-"]["n"] == N_TOL - 1
    assert "timeout of S_MENU" in of and "OF28 (c)" in of["timeout of S_MENU"]["why"]
    t = ctx.knowledge.get("ui_timing")
    assert t["menu.desktop_to_drive"]["n"] == 53 and t["ui.step"]["n"] == N_TOL       # records kept
    # once per run, not per visit
    m.step(obs(t=1e6 + 1, sim="PAUSED", screen="DESKTOP"))
    assert len([r for r in ctx.log.records("open_fact") if r["data"]["quantity"] == "timeout of S_MENU"]) == 1


# ----------------------------------------------------------------------------- busy: wait
def test_a_slow_busy_step_is_never_escalated(tmp_path):
    """A scripted slow step: the input on an idle NO_VEHICLE, ten minutes of LOADING, five minutes of a
    JOB_LIST whose captures keep changing, then the idle list, the next input and the job: no timeout,
    however long; every seeded maximum (1 sample) is far exceeded."""
    ctx = make_ctx(tmp_path)
    seed(ctx, 1, quick_job__no_vehicle_to_list=4.0, quick_job__accept_to_active=5.0)
    seed(ctx, N_TOL, ui__step=6.0)
    t_list = 902.0
    accept = {"step": "job_list.accept", "screen": "JOB_LIST", "t": t_list}

    def script(o):
        if o.t >= t_list:
            return {"step": "job_list.accept", "trial": accept}
        if o.t >= 1.0:
            return {"step": "no_vehicle.yes", "trial": YES}
        return {}

    skill = take_job(script)
    m = get_job_machine(ctx, skill)
    o0 = no_vehicle()
    seq = [o0, at(o0, 1.0)]                                                   # the input, on an idle screen
    seq += [at(o0, 1.0 + k, process="LOADING", sim="NA", screen="NOT_READ", screen_idle=False)
            for k in range(1, 601)]                                           # 10 min LOADING: busy
    seq += [at(o0, 601.0 + k, screen="JOB_LIST", screen_idle=False) for k in range(1, 301)]   # 5 min changing
    seq += [at(o0, t_list, screen="JOB_LIST", screen_idle=True)]              # idle on B: the skill acts on it
    seq += [at(o0, t_list + k, process="LOADING", sim="NA", screen="NOT_READ", screen_idle=False)
            for k in range(1, 121)]
    seq += [at(o0, t_list + 121.0, sim="LIVE", screen="NOT_READ", screen_idle=False, mission={"job_active": True})]
    for o in seq:
        m.step(o)
        assert m.state == "S_GET_JOB" or o is seq[-1], (o.t, m.state)
    assert transitions(m)[0] == ("S_GET_JOB", "SELECT", "verified") and skill.aborts == 0
    assert not [r for r in ctx.log.records("skill_failed") if r["state"] == "S_GET_JOB"]
    assert not [r for r in ctx.log.records("transition") if r["data"].get("on") == "timeout"]


def test_at_n_59_the_maximum_ends_a_busy_phase_that_exceeds_it(tmp_path):
    """Rule 4: the situation's maximum at n >= 59 is the backstop of a busy phase, through the same row."""
    ctx = make_ctx(tmp_path)
    seed(ctx, N_TOL, quick_job__no_vehicle_to_list=4.0)
    skill = take_job(lambda o: {"step": "no_vehicle.yes", "trial": YES} if o.t >= 1.0 else {})
    m = get_job_machine(ctx, skill)
    o0 = no_vehicle()
    m.step(o0)
    assert m._ui_bound == 4.0
    m.step(at(o0, 1.0))                                                       # the input: a mark at t = 1
    for t in (2.0, 4.0, 5.0):
        m.step(at(o0, t, process="LOADING", sim="NA", screen="NOT_READ", screen_idle=False))
        assert m.state == "S_GET_JOB", t                                      # 4.0 s since the mark is not > 4.0
    m.step(at(o0, 5.5, process="LOADING", sim="NA", screen="NOT_READ", screen_idle=False))
    assert transitions(m)[-1] == ("S_GET_JOB", "S_MENU", "timeout") and skill.aborts == 1
    f = [r for r in ctx.log.records("skill_failed") if r["state"] == "S_GET_JOB"][-1]
    assert "bound 4.000" in f["data"]["why"]


# ----------------------------------------------------------------------------- idle: the verdict
def test_idle_on_the_input_screen_fires_the_timeout_row(tmp_path):
    """Rule 3: the skill's no_effect (idle on NO_VEHICLE, unchanged since 是) fires S_GET_JOB's own timeout
    row on the tick it is reported, with no duration bound at all (nothing seeded)."""
    ctx = make_ctx(tmp_path)
    t_v = 1.8                       # the skill's verdict: T_frame,max + 2 OCR periods after the input (P7)

    def script(o):
        if o.t >= t_v:
            return {"step": "no_vehicle.yes", "trial": YES,
                    "no_effect": dict(YES, why="2 reads idle on NO_VEHICLE, lines and boxes unchanged")}
        if o.t >= 1.0:
            return {"step": "no_vehicle.yes", "trial": YES}
        return {}

    skill = take_job(script, first_visit_only=True)
    m = get_job_machine(ctx, skill)
    o0 = no_vehicle()
    m.step(o0)
    assert m._ui_bound == float("inf")
    m.step(at(o0, 1.0))
    m.step(at(o0, 1.2, screen_idle=False))                                    # reads after the input: pending
    m.step(at(o0, 1.5, screen_idle=False))
    assert m.state == "S_GET_JOB"
    m.step(at(o0, t_v, screen_idle=True))
    assert transitions(m)[-1] == ("S_GET_JOB", "S_MENU", "timeout") and m.history[-1][0] == t_v
    assert skill.aborts == 1
    f = [r for r in ctx.log.records("skill_failed") if r["state"] == "S_GET_JOB"][-1]
    assert "no effect" in f["data"]["why"] and "no_vehicle.yes" in f["data"]["why"]
    # OF28 (a): the screen changes later with no new input (S_MENU sees NO_VEHICLE and goes back to
    # S_GET_JOB, whose skill now sends nothing) -> a logged counter-example
    m.step(at(o0, 2.5, screen_idle=False))
    assert not [r for r in ctx.log.records("open_fact") if r["data"]["quantity"] == "OF28 (a) idle evidence"]
    m.step(at(o0, 3.0, screen="JOB_LIST", screen_idle=False))
    assert m.state == "S_GET_JOB"
    cx = [r for r in ctx.log.records("open_fact") if r["data"]["quantity"] == "OF28 (a) idle evidence"]
    assert len(cx) == 1 and cx[0]["data"]["counter_example"] is True
    assert cx[0]["data"]["screen_before"] == "NO_VEHICLE" and cx[0]["data"]["screen_after"] == "JOB_LIST"
    assert cx[0]["data"]["step"] == "no_vehicle.yes" and cx[0]["data"]["dt_after_verdict_s"] == 3.0 - t_v


def test_a_new_input_after_the_verdict_is_not_a_counter_example(tmp_path):
    ctx = make_ctx(tmp_path)
    esc = {"step": "menu.esc", "screen": "NO_VEHICLE", "t": 2.0}
    skill = take_job(lambda o: {"step": "no_vehicle.yes", "trial": YES,
                                "no_effect": dict(YES, why="idle, unchanged")} if o.t >= 1.5 else
                     ({"step": "no_vehicle.yes", "trial": YES} if o.t >= 1.0 else {}), first_visit_only=True)
    menus = StubSkill("menus", data=lambda o: {"step": "menu.esc", "trial": esc} if o.t >= 2.0 else {})
    m = machine(ctx, {"take_job": skill, "menus": menus, "unknown": StubSkill("unknown")}, initial="S_GET_JOB")
    o0 = no_vehicle()
    for t in (0.0, 1.0, 1.5):
        m.step(at(o0, t))
    assert m.state == "S_MENU"
    m.step(at(o0, 2.0))                                                       # S_MENU's input on the idle screen
    m.step(at(o0, 2.5, screen="JOB_LIST", screen_idle=False))
    assert m.state == "S_GET_JOB" and not m.finished
    assert not [r for r in ctx.log.records("open_fact") if r["data"]["quantity"] == "OF28 (a) idle evidence"]


def test_idle_destinations_are_the_rows_own(tmp_path):
    """S_SLEEP: idle on SLEEP_DIALOG after a counted 确认 -> the state's own timeout row. The game offered
    the dialog, so the spot is good: the trial is not one of the spot (preconditions_verified False) and
    the catch-all row goes to S_MENU, nothing learned (§2.6.3 table)."""
    ctx = make_ctx(tmp_path, trip=[rest_stop()])
    ok = {"step": "sleep.confirm", "screen": "SLEEP_DIALOG", "t": 1.0}
    sleep = StubSkill("sleep", data=lambda o: (
        {"preconditions_verified": False, "offered": True, "step": "sleep.confirm", "trial": ok,
         "no_effect": dict(ok, why="idle on the dialog")} if o.t >= 2.0 else
        {"preconditions_verified": False, "offered": True, "step": "sleep.confirm", "trial": ok}
        if o.t >= 1.0 else {}))
    m = machine(ctx, {"sleep": sleep, "exit_area": StubSkill("exit_area"), "menus": StubSkill("menus")},
                initial="S_SLEEP")
    o = obs(t=0.0, sim="PAUSED", screen="SLEEP_DIALOG", place="IN_PARKING", rig_in_trigger=True, screen_idle=True)
    m.step(o)
    m.step(at(o, 1.0))
    m.step(at(o, 1.4, screen_idle=False))
    m.step(at(o, 2.0))
    assert m.history[0][1:4] == ("S_SLEEP", "S_MENU", "timeout")
    assert bad_spots(ctx) == []


def test_no_effect_on_a_busy_observation_is_not_a_verdict(tmp_path):
    ctx = make_ctx(tmp_path)
    skill = take_job(lambda o: {"step": "no_vehicle.yes", "trial": YES, "no_effect": dict(YES, why="stale")}
                     if o.t >= 1.5 else ({"step": "no_vehicle.yes", "trial": YES} if o.t >= 1.0 else {}))
    m = get_job_machine(ctx, skill)
    o0 = no_vehicle()
    for t in (0.0, 1.0):
        m.step(at(o0, t))
    for t in (1.5, 2.0, 2.5):
        m.step(at(o0, t, screen_idle=False))
    assert m.state == "S_GET_JOB" and skill.aborts == 0
    err = [r for r in ctx.log.records("error") if "not idle: not a verdict" in r["data"]["why"]]
    assert len(err) == 1                                                      # logged once
    m.step(at(o0, 3.0, screen_idle=True))
    assert transitions(m)[-1] == ("S_GET_JOB", "S_MENU", "timeout")


def test_no_effect_in_s_boot_does_not_relaunch(tmp_path):
    """S_BOOT keeps acting on idle screens; its timeout (relaunch) is the n >= 59 backstop only."""
    ctx = make_ctx(tmp_path)
    cont = {"step": "boot.continue", "screen": "PROFILE", "t": 1.0}
    boot = StubSkill("boot", data=lambda o: {"step": "boot.continue", "trial": cont,
                                             "no_effect": dict(cont, why="idle")} if o.t >= 2.0 else
                     ({"step": "boot.continue", "trial": cont} if o.t >= 1.0 else {}))
    m = machine(ctx, {"boot": boot}, initial="S_BOOT")
    o = obs(t=0.0, sim="PAUSED", screen="PROFILE", screen_idle=True)
    for t in (0.0, 1.0, 2.0, 3.0):
        m.step(at(o, t))
    assert m.state == "S_BOOT" and boot.aborts == 0 and not m.history
    assert any("backstop only" in r["data"]["why"] for r in ctx.log.records("error"))


# ----------------------------------------------------------------------------- rule 1
def test_no_input_on_a_screen_that_is_not_idle(tmp_path):
    """Rule 1: a trial reported on an observation that is not idle is a defect of the skill (an input on
    a busy screen): software fault, safe stop, the claim in the error record; nothing counts."""
    ctx = make_ctx(tmp_path)
    skill = take_job(lambda o: {"step": "no_vehicle.yes", "trial": dict(YES, t=o.t)} if o.t >= 1.0 else {})
    m = get_job_machine(ctx, skill)
    o0 = no_vehicle()
    m.step(o0)
    m.step(at(o0, 1.0, screen_idle=False))
    assert transitions(m)[-1] == ("S_GET_JOB", T.SOFTWARE_FAULT_STOP, "failed") and skill.aborts == 1
    st = [r for r in ctx.log.records("transition") if r["data"]["to"] == T.SOFTWARE_FAULT_STOP][0]
    d = st["data"]["status"]["data"]
    assert d["kind"] == T.SOFTWARE_FAULT and d["cause"] == "input_on_busy_screen"
    assert not [r for r in ctx.log.records("knowledge") if r["data"].get("written")]


def test_a_reported_trial_counts_once(tmp_path):
    """The pending trial is reported on every running status; it is one input (one mark, one check)."""
    ctx = make_ctx(tmp_path)
    skill = take_job(lambda o: {"step": "no_vehicle.yes", "trial": YES} if o.t >= 1.0 else {})
    m = get_job_machine(ctx, skill)
    o0 = no_vehicle()
    m.step(o0)
    m.step(at(o0, 1.0))
    marks = m._t_mark
    for t in (1.5, 2.0, 2.5):
        m.step(at(o0, t, screen_idle=False))                                  # still reported: not a new input
    assert m.state == "S_GET_JOB" and m._t_mark == marks == 1.0


def test_screen_idle_none_is_no_decision(tmp_path):
    """rd15 (P7): screen_idle None means no decision yet (fewer than two usable reads). A no_effect on such
    an observation is no verdict (the row waits for idle evidence), and it is not a missing facet: no
    open fact."""
    ctx = make_ctx(tmp_path)
    skill = take_job(lambda o: {"step": "no_vehicle.yes", "trial": YES, "no_effect": dict(YES, why="idle")}
                     if o.t >= 2.0 else ({"step": "no_vehicle.yes", "trial": YES} if o.t >= 1.0 else {}))
    m = get_job_machine(ctx, skill)
    o0 = no_vehicle()
    m.step(at(o0, 0.0))
    m.step(at(o0, 1.0))
    for t in (2.0, 2.5, 1e6):
        m.step(at(o0, t, screen_idle=None))
    assert m.state == "S_GET_JOB" and m.history == [] and skill.aborts == 0
    assert not [r for r in ctx.log.records("open_fact") if r["data"]["quantity"] == "Observation.screen_idle"]
    err = [r for r in ctx.log.records("error") if "no idle decision" in r["data"]["why"]]
    assert len(err) == 1
    m.step(at(o0, 1e6 + 1.0, screen_idle=True))
    assert transitions(m)[-1] == ("S_GET_JOB", "S_MENU", "timeout")


def test_no_input_without_an_idle_decision(tmp_path):
    """Rule 1 needs idle evidence: a trial reported on an observation with no decision (None) is a defect
    of the skill, like one on a busy observation."""
    ctx = make_ctx(tmp_path)
    skill = take_job(lambda o: {"step": "no_vehicle.yes", "trial": dict(YES, t=o.t)} if o.t >= 1.0 else {})
    m = get_job_machine(ctx, skill)
    o0 = no_vehicle()
    m.step(o0)
    m.step(at(o0, 1.0, screen_idle=None))
    assert transitions(m)[-1] == ("S_GET_JOB", T.SOFTWARE_FAULT_STOP, "failed")
    st = [r for r in ctx.log.records("transition") if r["data"]["to"] == T.SOFTWARE_FAULT_STOP][0]
    assert st["data"]["status"]["data"]["cause"] == "input_without_idle_evidence"
    assert not [r for r in ctx.log.records("open_fact") if r["data"]["quantity"] == "Observation.screen_idle"]


def _legacy_type():
    """An observation type without the screen_idle field (an Observation before rd9)."""
    specs = []
    for f in dataclasses.fields(Observation):
        if f.name == "screen_idle":
            continue
        if f.default is not dataclasses.MISSING:
            specs.append((f.name, f.type, dataclasses.field(default=f.default)))
        elif f.default_factory is not dataclasses.MISSING:
            specs.append((f.name, f.type, dataclasses.field(default_factory=f.default_factory)))
        else:
            specs.append((f.name, f.type))
    return dataclasses.make_dataclass("LegacyObservation", specs, frozen=True)


def test_an_observation_without_the_field_is_taken_as_reported(tmp_path):
    """Only an observation that truly lacks the field (not a rd9+ contracts.Observation) leaves the claims
    unchecked: the no_effect verdict fires the row, and the missing field is an open fact (once)."""
    legacy = _legacy_type()
    ctx = make_ctx(tmp_path)
    skill = take_job(lambda o: {"step": "no_vehicle.yes", "trial": YES, "no_effect": dict(YES, why="idle")}
                     if o.t >= 2.0 else ({"step": "no_vehicle.yes", "trial": YES} if o.t >= 1.0 else {}))
    m = get_job_machine(ctx, skill)
    full = no_vehicle()
    o0 = legacy(**{f.name: getattr(full, f.name) for f in dataclasses.fields(legacy)})
    assert not hasattr(o0, "screen_idle")
    for t in (0.0, 1.0, 2.0):
        m.step(at(o0, t))
    assert transitions(m)[-1] == ("S_GET_JOB", "S_MENU", "timeout")
    of = [r for r in ctx.log.records("open_fact") if r["data"]["quantity"] == "Observation.screen_idle"]
    assert len(of) == 1


# ----------------------------------------------------------------------------- activate at a LIVE prompt (rd15)
PROMPT = "HUD_ENGINE_OFF"                                  # the sleep flow's LIVE prompt (P9a SleepSkill.EXPECT)
SLEEP_ACT = {"step": "sleep.activate", "screen": PROMPT, "t": 1.0}
SLEEP_KEY = f"step:S_SLEEP@{PROMPT}|activate"


def bad_spots(ctx):
    p = ctx.knowledge.path("bad_rest_spots")
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else []


def sleep_skill(no_effect_at=None, fail_at=None):
    """sleep stub: activate held at t = 1 on the LIVE prompt with every precondition verified (the trial);
    from ``no_effect_at`` it also reports idle on the prompt; from ``fail_at`` it fails ``no_dialog``."""
    def data(o):
        if o.t < 1.0:
            return {}
        d = {"preconditions_verified": True, "step": "sleep.activate", "trial": SLEEP_ACT}
        if no_effect_at is not None and o.t >= no_effect_at:
            d["no_effect"] = dict(SLEEP_ACT, why="idle on the prompt")
        if fail_at is not None and o.t >= fail_at:
            d["kind"] = "no_dialog"
        return d
    return StubSkill("sleep", data=data, fail=(lambda o: o.t >= fail_at) if fail_at is not None else None,
                     why_fail="no SLEEP_DIALOG at the end of the activate window")


def sleep_machine(ctx, skill):
    return machine(ctx, {"sleep": skill, "exit_area": StubSkill("exit_area"), "menus": StubSkill("menus")},
                   initial="S_SLEEP")


def prompt_obs(t=0.0, **kw):
    kw.setdefault("screen_idle", True)
    return obs(t=t, screen=PROMPT, place="IN_PARKING", rig_in_trigger=True, **kw)


def deliver_machine(ctx, data):
    sk = StubSkill("deliver", data=data, fail=lambda o: (data(o) or {}).get("kind") == "no_dialog",
                   why_fail="no DELIVERY_DIALOG at the end of the activate window")
    return sk, machine(ctx, {"deliver": sk, "menus": StubSkill("menus")}, initial="S_DELIVER")


DELIVER_ACT = {"step": "deliver.activate", "screen": "HUD_DELIVER", "t": 1.0}


def test_activate_at_a_live_prompt_is_marked_in_the_table():
    la = {s: sp.live_activate for s, sp in T.STATES.items() if sp.live_activate is not None}
    assert set(la) == {"S_SLEEP", "S_DELIVER"}
    assert la["S_SLEEP"].steps == {"sleep.activate"} and la["S_SLEEP"].expects == {T.SLEEP_DIALOG}
    assert la["S_DELIVER"].steps == {"deliver.activate"} and la["S_DELIVER"].expects == {T.DELIVERY_DIALOG}
    assert la["S_SLEEP"].verdict_kinds == la["S_DELIVER"].verdict_kinds == {"no_dialog"}
    assert all(T.STATES[s].idle_ends for s in la)          # rule 3 still judges the flow's other steps
    assert T.activate_key("S_DELIVER", "HUD_DELIVER") == "step:S_DELIVER@HUD_DELIVER|activate"
    assert T.activate_key("S_SLEEP(x)", "UNKNOWN_SCREEN") == f"step:S_SLEEP@{T.UNCLASSIFIED}|activate"


def test_below_59_an_activate_at_a_live_prompt_has_no_verdict(tmp_path):
    """Idle on the prompt is no verdict, and below n >= 59 there is no window: the step waits however long.
    The state's usable total backstop is not read while the activate is pending, and the wait does not
    count toward it when the dialog arrives. The machine folds nothing for the activate (the skill folds
    its window, from the applied press)."""
    ctx = make_ctx(tmp_path, trip=[rest_stop()])
    seed(ctx, N_TOL - 1, **{f"step__S_SLEEP@{PROMPT}|activate": 2.0})
    seed(ctx, N_TOL, sleep__engine_off_to_dialog=1.0, sleep__confirm_to_rest=1.0)     # total bound 2 s
    sk = sleep_skill(no_effect_at=2.0)
    m = sleep_machine(ctx, sk)
    o = prompt_obs()
    for t in (0.0, 1.0, 2.0, 3.0, 10.0, 1e6):
        m.step(at(o, t))
    assert m.state == "S_SLEEP" and m.history == [] and sk.aborts == 0
    assert bad_spots(ctx) == []
    err = [r for r in ctx.log.records("error") if "LIVE prompt" in r["data"]["why"]]
    assert len(err) == 1                                   # the no_effect claim: logged once, no verdict
    m.step(at(o, 1e6 + 1.0, sim="PAUSED", screen="SLEEP_DIALOG"))
    assert m.state == "S_SLEEP" and m.history == []        # 1 s outside the wait, of the 2 s total
    assert ctx.knowledge.get("ui_timing")[SLEEP_KEY]["n"] == N_TOL - 1      # not folded by the machine
    m.step(at(o, 1e6 + 4.0, sim="PAUSED", screen="SLEEP_DIALOG"))         # then 4 s outside it > 2 s
    assert transitions(m)[0][::2] == ("S_SLEEP", "timeout")


def test_at_n_59_the_verdict_is_the_skills_at_the_end_of_the_window(tmp_path):
    """At n >= 59 the machine still fires nothing on idle evidence or on the elapsed time: the skill's
    no_dialog at the end of the window (from the applied press, never before the trial's t + the maximum)
    is the verdict, through the state's failed rows: S_SLEEP -> spot bad (preconditions verified)."""
    ctx = make_ctx(tmp_path, trip=[rest_stop()])
    seed(ctx, N_TOL, **{f"step__S_SLEEP@{PROMPT}|activate": 2.0})
    m = sleep_machine(ctx, sleep_skill(no_effect_at=2.0, fail_at=4.0))
    o = prompt_obs()
    for t in (0.0, 1.0, 2.0, 3.0, 3.9):                     # 3.9: past t + max, the skill not yet decided
        m.step(at(o, t))
    assert m.state == "S_SLEEP" and m.history == []
    m.step(at(o, 4.0))
    assert m.history[0][1:4] == ("S_SLEEP", "SELECT", "failed")
    assert bad_spots(ctx) == ["661b8d8fcb84aaaa"]


def test_at_the_window_end_exactly_the_verdict_is_accepted(tmp_path):
    """The skill's window ends when a read at or after start + maximum shows no dialog: dt == max counts."""
    ctx = make_ctx(tmp_path, trip=[rest_stop()])
    seed(ctx, N_TOL, **{f"step__S_SLEEP@{PROMPT}|activate": 2.0})
    m = sleep_machine(ctx, sleep_skill(fail_at=3.0))
    o = prompt_obs()
    for t in (0.0, 1.0, 3.0):
        m.step(at(o, t))
    assert transitions(m)[0] == ("S_SLEEP", "SELECT", "failed")


def test_the_deliver_verdict_goes_to_s_menu(tmp_path):
    ctx = make_ctx(tmp_path)
    seed(ctx, N_TOL, **{"step__S_DELIVER@HUD_DELIVER|activate": 2.0})
    sk, m = deliver_machine(ctx, lambda o: dict({"step": "deliver.activate", "trial": DELIVER_ACT},
                                                **({"kind": "no_dialog"} if o.t >= 3.5 else {}))
                            if o.t >= 1.0 else {})
    o = obs(screen="HUD_DELIVER", screen_idle=True)
    for t in (0.0, 1.0, 2.0, 3.0):
        m.step(at(o, t))
    assert m.state == "S_DELIVER" and m.history == []
    m.step(at(o, 3.5))
    assert transitions(m)[0] == ("S_DELIVER", "S_MENU", "failed")


def test_a_no_dialog_before_the_end_of_the_window_is_a_software_fault(tmp_path):
    """Below n >= 59 there is no no_dialog verdict, and at n >= 59 none before t + the maximum: a skill
    that reports one is a defect (safe stop, no knowledge)."""
    for n, fail_at in ((None, 2.0), (N_TOL - 1, 1e6), (N_TOL, 2.5)):
        ctx = make_ctx(tmp_path / f"n{n}", trip=[rest_stop()])
        if n is not None:
            seed(ctx, n, **{f"step__S_SLEEP@{PROMPT}|activate": 2.0})
        m = sleep_machine(ctx, sleep_skill(fail_at=fail_at))
        o = prompt_obs()
        for t in (0.0, 1.0, fail_at):
            m.step(at(o, t))
        assert transitions(m)[-1] == ("S_SLEEP", T.SOFTWARE_FAULT_STOP, "failed"), n
        st = [r for r in ctx.log.records("transition") if r["data"]["to"] == T.SOFTWARE_FAULT_STOP][0]
        assert st["data"]["status"]["data"]["cause"] == "verdict_before_window"
        assert bad_spots(ctx) == []


def test_the_machine_folds_nothing_for_the_activate(tmp_path):
    """S_DELIVER (step watchdog): the skill folds its window (from the applied press); the machine folds
    neither that key nor the step interval the activate opened. The interval before it is folded as usual."""
    ctx = make_ctx(tmp_path)
    sk, m = deliver_machine(ctx, lambda o: {"step": "deliver.activate", "trial": DELIVER_ACT}
                            if o.t >= 1.0 else {})
    o = obs(screen="HUD_DELIVER", screen_idle=True)
    for t in (0.0, 1.0, 2.0):
        m.step(at(o, t))
    m.step(at(o, 3.5, sim="PAUSED", screen="DELIVERY_DIALOG"))
    assert m.state == "S_DELIVER"
    ut = ctx.knowledge.get("ui_timing")
    assert not [k for k in ut if "activate" in k]
    assert ut["step:S_DELIVER@HUD_DELIVER|-"]["n"] == 1                      # entry -> the activate


# ----------------------------------------------------------------------------- the attended first-sleep series (rd15)
CYCLES = 3                                                 # the stub's series length (the skill runs 59)


def series_visit(gap, tail):
    """An armed S_SLEEP visit, as (t, screen, data) ticks: activate on the LIVE prompt at 0.5, the first
    SLEEP_DIALOG at 1.0, then CYCLES cycles of 取消 -> prompt -> activate -> SLEEP_DIALOG, each ``gap`` s
    long; the activate after the last 取消 is sent with no cycle left, and its dialog is the final one.
    ``tail`` (t after the final dialog, data) follows. Returns (ticks, t of the final dialog)."""
    pre = {"preconditions_verified": True}
    ticks = [(0.0, PROMPT, {"series_left": CYCLES}),
             (0.5, PROMPT, dict(pre, series_left=CYCLES, step="sleep.activate",
                                trial={"step": "sleep.activate", "screen": PROMPT, "t": 0.5})),
             (1.0, "SLEEP_DIALOG", {"series_left": CYCLES, "offered": True})]
    t = 1.0
    for k in range(1, CYCLES + 1):
        left = CYCLES - k
        tc, tp, ta, td = t + gap / 4, t + gap / 2, t + 3 * gap / 4, t + gap
        ticks += [(tc, "SLEEP_DIALOG", {"series_left": left, "offered": True, "step": "sleep.cancel",
                                        "trial": {"step": "sleep.cancel", "screen": "SLEEP_DIALOG", "t": tc}}),
                  (tp, PROMPT, {"series_left": left, "offered": True}),
                  (ta, PROMPT, dict(pre, series_left=left, offered=True, step="sleep.activate",
                                    trial={"step": "sleep.activate", "screen": PROMPT, "t": ta})),
                  (td, "SLEEP_DIALOG", {"series_left": left, "offered": True})]
        t = td
    ticks += [(t + dt, scr, d) for dt, scr, d in tail]
    return ticks, t


def run_series(ctx, ticks, rest_at=None):
    cur = {}
    sk = StubSkill("sleep", data=lambda o: cur,
                   verify=lambda o: rest_at is not None and o.t >= rest_at)
    m = sleep_machine(ctx, sk)
    for t, scr, d in ticks:
        cur.clear()
        cur.update(d)
        rest = {"rest_left": 1200} if rest_at is not None and t >= rest_at else {}
        m.step(obs(t=t, screen=scr, sim="LIVE" if scr == PROMPT else "PAUSED", place="IN_PARKING",
                   rig_in_trigger=True, screen_idle=True, mission=rest))
    return m, sk


def test_the_attended_series_counts_only_the_final_confirm(tmp_path):
    """The cycles (first dialog -> final dialog) count toward no backstop, however long, and are cut from
    the visit's state: sample: it is the normal flow the visit contains (entry -> first dialog 1.0 s, then
    final dialog -> 确认 -> rest 0.5 s)."""
    ctx = make_ctx(tmp_path, trip=[rest_stop()])
    seed(ctx, N_TOL, sleep__engine_off_to_dialog=1.0, sleep__confirm_to_rest=1.0)     # total bound 2 s
    tail = [(0.2, "SLEEP_DIALOG", {"series_left": 0, "offered": True, "step": "sleep.confirm",
                                   "trial": {"step": "sleep.confirm", "screen": "SLEEP_DIALOG", "t": "final"}}),
            (0.5, PROMPT, {"series_left": 0, "offered": True})]
    ticks, t_final = series_visit(100.0, tail)
    m, sk = run_series(ctx, ticks, rest_at=t_final + 0.5)
    assert transitions(m)[0] == ("S_SLEEP", "SELECT", "verified") and len(m.history) >= 1
    assert sk.aborts == 0
    keys = [k for k in ctx.knowledge.get("ui_timing") if k.startswith("state:S_SLEEP")]
    assert keys == [f"state:S_SLEEP@RUNNING/LIVE/{PROMPT}"]
    assert ctx.knowledge.get("ui_timing")[keys[0]]["samples_s"] == [1.5]
    cut = [r for r in ctx.log.records("timing") if r["data"]["key"] == "series:S_SLEEP"]
    assert len(cut) == 1 and cut[0]["data"]["dt"] == t_final - 1.0 and cut[0]["data"]["fold"] is False


def test_after_the_series_the_backstop_counts_the_final_part(tmp_path):
    """After the final dialog the total backstop runs again, on the normal flow only: the 0.5 s before the
    first dialog's activate counts (the activate windows and the series do not), so with a 2 s bound the
    row fires once 1.5 s have passed after the final dialog, not before; nothing is folded."""
    ctx = make_ctx(tmp_path, trip=[rest_stop()])
    seed(ctx, N_TOL, sleep__engine_off_to_dialog=1.0, sleep__confirm_to_rest=1.0)     # total bound 2 s
    idle = {"series_left": 0, "offered": True}
    ticks, t_final = series_visit(100.0, [(1.5, "SLEEP_DIALOG", idle), (1.6, "SLEEP_DIALOG", idle)])
    m, sk = run_series(ctx, ticks[:-1])
    assert m.state == "S_SLEEP" and m.history == []                    # 0.5 + 1.5 = 2.0, not more
    t, scr, d = ticks[-1]
    m.step(obs(t=t, screen=scr, sim="PAUSED", place="IN_PARKING", rig_in_trigger=True, screen_idle=True))
    assert transitions(m)[0] == ("S_SLEEP", "S_MENU", "timeout")           # 0.5 + 1.6 > 2
    assert not [k for k in ctx.knowledge.get("ui_timing") if k.startswith("state:S_SLEEP")]


def test_a_series_without_its_final_dialog_folds_no_sample(tmp_path):
    """The series stops on the dialog (取消 without effect, or not locatable) and the dialog is confirmed:
    there is no final dialog to cut at, so the visit is no sample of S_SLEEP's duration."""
    ctx = make_ctx(tmp_path, trip=[rest_stop()])
    ticks, t_final = series_visit(100.0, [])
    ticks = ticks[:3] + [(1.2, "SLEEP_DIALOG", {"series_left": 0, "offered": True, "step": "sleep.confirm",
                                                "trial": {"step": "sleep.confirm", "screen": "SLEEP_DIALOG",
                                                          "t": 1.2}}),
                         (300.0, PROMPT, {"series_left": 0, "offered": True})]
    m, sk = run_series(ctx, ticks, rest_at=300.0)
    assert transitions(m)[0] == ("S_SLEEP", "SELECT", "verified")
    assert not [k for k in ctx.knowledge.get("ui_timing") if k.startswith("state:S_SLEEP")]
    rec = [r for r in ctx.log.records("timing") if str(r["data"]["key"]).startswith("state:S_SLEEP")]
    assert rec and rec[-1]["data"]["fold"] is False and "no clean cut" in rec[-1]["data"]["what"]
