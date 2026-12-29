"""Rules every P9a skill keeps (§3.7 input rules, §3.8 Skill protocol):

* registry: every UI state of the table resolves to a P9a skill through MissionMachine's lookup;
* the Skill protocol; UI-timed states report timeout() = inf (the table derives theirs);
* terminal statuses and abort() release every hold and withdraw the screen expectation;
* clicks: the skill passes no down time; RealScreen.click derives every wait from T_frame,max
  (screens.frame_click: dwell at the target and button hold each > T_frame,max), not winput.ui_click's
  fixed sleeps;
* §2.6.3 UI steps rule 1: inputs only on idle observations, each reported as a trial;
* the estimator is found through ctx.estimator when the factory got none.
"""
from __future__ import annotations

import math
import types

import pytest

from ets2bot.contracts import Goal, Skill
from ets2bot.mission import screens as S
from ets2bot.mission import skills as SK
from ets2bot.mission import table as T
from ets2bot.mission.skills import ui_skills as U

import p9a_frames as F
from p9a_game import Game, click_in, hold_is

UI_STATES = ["S_BOOT", "S_MENU", "S_UNKNOWN", "S_GET_JOB", "S_SLEEP", "S_REFUEL", "S_DELIVER", "S_RESULTS",
             "S_TOW", "S_CANCEL_JOB"]


@pytest.mark.parametrize("state", UI_STATES + ["S_BOOT(relaunch)", "S_REFUEL(pump)"])
def test_every_ui_state_resolves_to_a_p9a_skill(tmp_path, state):
    g = Game(tmp_path)
    m = g.start(state)
    m.state, m.arg = state, T.arg(state)
    skill, name = m._resolve_skill(T.STATES[T.base(state)])
    assert skill is not None, state
    assert isinstance(skill, U.UiSkill) and isinstance(skill, Skill)
    if state == "S_BOOT(relaunch)":
        assert name == "boot(relaunch)" and skill.relaunch


def test_package_exports():
    names = set(SK.make_all())
    assert set(U.UI_SKILL_NAMES) <= names
    assert {s.skill for s in T.STATES.values() if s.name in UI_STATES} <= names
    assert set(SK.ALL) == names


def test_ui_timed_states_have_no_skill_timeout(tmp_path):
    g = Game(tmp_path)
    for name, sk in g.skills.items():
        sk.start(g.ctx, g.est.update(), Goal("STOP", None))
        if name in ("refuel", "refuel_hold"):
            assert T.STATES["S_REFUEL"].timeout.kind == "skill"
            assert sk.timeout(g.ctx) == math.inf           # no rate measured yet
        else:
            assert sk.timeout(g.ctx) == math.inf, name
        sk.abort(g.ctx)


def test_unknown_skill_inputs_are_safe(tmp_path):
    """Over every scripted and recorded screen, paused and live: the unknown skill never clicks, never
    holds a driving input, and its only key is the pause toggle while PAUSED."""
    frames = [v for k, v in vars(F).items() if k.isupper() and isinstance(v, list)]
    for fr in frames + [[]]:
        for live in (False, True):
            g = Game(tmp_path, fr, live=live)
            g.start("S_UNKNOWN")
            g.run_until(lambda g: g.machine.state != "S_UNKNOWN", 40)
            assert g.inputs("click") == [] and g.bridge.holds == []
            for r in g.ticks:
                for ev in r["inputs"]:
                    assert ev == ("key", "esc") and r["sim"] == "PAUSED"


def test_terminal_status_releases_and_withdraws(tmp_path):
    g = Game(tmp_path, F.HUD_REFUEL, live=True)
    g.est.place = ("AT_PUMP", "p")
    g.t.fuel, g.t.fuel_capacity = 100.0, 400.0
    sk = g.skills["refuel"]
    g.start("S_REFUEL")
    g.run_until(lambda g: "activate" in g.bridge.held, 5)
    assert g.est.expected == frozenset({S.HUD_REFUEL})
    g.run_until(g.left("S_REFUEL"), 30)                       # no fill: failed no_fill
    assert g.exit_of("S_REFUEL")[2] == "failed"
    assert not g.bridge.held
    nxt = g.machine.skill                                      # the next state's skill set its own set
    assert g.est.expected == (frozenset(nxt.EXPECT) if isinstance(nxt, U.UiSkill) else frozenset())
    assert g.machine.state != "S_REFUEL"


def test_abort_releases_and_withdraws(tmp_path):
    g = Game(tmp_path, F.HUD_DELIVER, live=True)
    g.t.job_active = 1
    g.start("S_DELIVER")
    g.run_until(lambda g: "activate" in g.bridge.held, 5)
    g.skills["deliver"].abort(g.ctx)
    assert not g.bridge.held and g.est.expected == frozenset()
    assert g.bridge.holds[-1][1:] == ("activate", False)


def test_clicks_go_through_real_screen_frame_click(tmp_path, monkeypatch):
    """The skill calls screen.click(x, y) with no down time; RealScreen.click then runs frame_click with
    T = the run's T_frame,max (every wait > T), never winput.ui_click's fixed sleeps."""
    sent = []
    monkeypatch.setattr(S, "frame_click", lambda x, y, T: sent.append((float(x), float(y), T)))
    monkeypatch.setattr(S._winput, "game_focused", lambda: True)
    real = S.RealScreen(frame=types.SimpleNamespace(T_frame_max=0.05))   # E11 running maximum (fixture)

    class Probe(S.FakeScreen):
        def click(self, x, y, *a, **k):
            assert not a and not k, (a, k)                 # no hold time from the skill
            real.click(x, y)
            super().click(x, y)

        def key(self, name, *a, **k):
            assert not a and not k, (a, k)
            super().key(name)

    g = Game(tmp_path, F.DESKTOP, screen=Probe())
    g.on(click_in(F.DRIVE_TILE), lambda g, ev: g.set_live())
    assert g.run_state("S_MENU", 10)[:3] == ("S_MENU", "SELECT", "verified")
    assert len(sent) == 1 and sent[0][2] == 0.05
    assert click_in(F.DRIVE_TILE)(("click", sent[0][0], sent[0][1]))
    assert real.inputs_sent == 1
    g.assert_inputs_on_idle()


def test_ui_skills_use_no_fixed_input_sleeps():
    """No skill reaches winput directly (ui_click's fixed sleeps) or sleeps: inputs go through ScreenLike."""
    import inspect
    src = inspect.getsource(U)
    for name in ("ui_click", "winput", "time.sleep", "sleep("):
        assert name not in src, name


@pytest.mark.parametrize("busy", ["no_evidence", "evidence_before_input"])
def test_no_input_without_idle_evidence_after_the_last_input(tmp_path, busy):
    """Rule 1 with the estimator's evidence: an observation reported idle whose evidence reads started
    before the run's last input (another skill's, kept in the shared ledger) or with no evidence reads
    gets no input."""
    g = Game(tmp_path, F.DESKTOP)
    g.start("S_MENU")
    g.tick()
    sk = g.skills["menus"]
    obs = g.est.update()
    obs = __import__("dataclasses").replace(obs, screen_idle=True)
    sk.ledger.acted(obs.t, "other.step")
    sk._see(g.ctx, obs)
    sk._evidence = {"reads": []} if busy == "no_evidence" else {"reads": [obs.t - 0.2, obs.t - 0.1]}
    assert not sk.idle(obs)
    sk._evidence = {"reads": [obs.t + 0.1, obs.t + 0.2]}
    assert sk.idle(obs)


def test_estimator_from_ctx(tmp_path):
    """make_ui_skills() without an estimator: the skills use ctx.estimator."""
    g = Game(tmp_path, F.HUD_DELIVER, live=True)
    g.t.job_active = 1
    g.skills = SK.make_ui_skills()
    g.ctx.estimator = g.est
    g.on(hold_is("activate", True), lambda g, ev: g.show(F.DELIVERY_DIALOG, paused=True))
    g.start("S_DELIVER")
    g.run_until(lambda g: g.bridge.holds, 5)
    assert g.bridge.holds[0][1:] == ("activate", True)


def test_without_any_estimator_it_still_acts_on_idle_observations(tmp_path):
    """No estimator reachable from the skills: they act on the observation's screen_idle alone (the
    estimator sees the input through the screen's inputs_sent count and resets its evidence)."""
    g = Game(tmp_path, F.NO_VEHICLE)
    g.skills = SK.make_ui_skills()
    for sk in set(g.skills.values()):
        sk.tick = g._recording(sk.tick)
    g.on(click_in(F.NO_VEHICLE_YES_RECT), lambda g, ev: g.show(F.JOB_LIST))
    g.start("S_GET_JOB")
    g.run_until(lambda g: len(g.inputs()) >= 2, 10)
    assert len(g.inputs()) >= 2
    g.assert_inputs_on_idle()


def test_holds_and_releases_report_input_released(tmp_path):
    """activate goes through the bridge, not ctx.screen: the skill itself calls est.input_released(t) at
    the hold and at the release, so the estimator's next evidence reads start after both."""
    g = Game(tmp_path, F.HUD_DELIVER, live=True)
    g.t.job_active = 1
    g.est.place = ("AT_MARK", (0x1A2B, True))
    calls = []
    real = g.est.input_released
    g.est.input_released = lambda t=None: (calls.append(t), real(t))[1]
    g.on(hold_is("activate", True), lambda g, ev: g.later(0.3, lambda g: g.show(F.DELIVERY_DIALOG, paused=True)))
    g.start("S_DELIVER")
    g.run_until(lambda g: len(g.bridge.holds) >= 2, 10)
    assert [h[1:] for h in g.bridge.holds] == [("activate", True), ("activate", False)]
    assert [h[0] for h in g.bridge.holds] == calls[:2]
    g.run_until(lambda g: g.inputs(), 5)                     # the next input waits for reads after the release
    g.assert_inputs_on_idle()
    t_next = g.t_input(1)
    assert t_next == g.first_idle_after(g.bridge.holds[1][0])


def test_the_fake_game_renders_a_frame_per_tick(tmp_path):
    """P7's idle needs the telemetry frame counter to advance between the two grabs: the harness game
    advances t.frame on every tick, and every idle verdict rests on an advance."""
    g = Game(tmp_path, F.DESKTOP)
    g.start("S_MENU")
    f0 = g.t.frame
    g.run_until(lambda g: False, 2)
    assert g.t.frame - f0 == len(g.ticks)
    idle = [r for r in g.ticks if r["idle"]]
    assert idle
    for r in idle:                                           # [R1 frame, frame after R1, R2 frame]
        assert len(r["frames"]) == 3 and r["frames"][2] > r["frames"][0], r
