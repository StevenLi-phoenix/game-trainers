"""S_SLEEP (flow note ets2-sleep-flow) and S_REFUEL through the real machine and estimator.

Sleep: whole rig in the trigger, engine off and parking brake through the Body, activate held until the
dialog is observed, 确认 by layout (OCR garbles the dialog). Refuel: activate held while the fuel rises;
the fill rate is measured over the first second. Refuel's activate is a counted trial: the first idle
evidence after it without a rising fuel level is its failure. Sleep's activate at the LIVE prompt is judged
by its E10 window (rd15): SLEEP_DIALOG arriving verifies it; its absence fails only at the end of
the window of step:S_SLEEP@<prompt>|activate at n >= 59, timed from the applied press; below that the hold
continues. The attended first-sleep series (59 activate -> dialog -> 取消 cycles) runs only when armed."""
from __future__ import annotations

import math

import pytest


import p9a_frames as F
from ets2bot.mission.skills import ui_skills as U

from p9a_game import TICK_S, Game, click_in, hold_is

REST0 = 100                                            # game minutes left before the rest (test fixture)
REST_AFTER = 760
SLEEP_KEY = "step:S_SLEEP@UNCLASSIFIED|activate"        # the scripted prompt reads no signature
WINDOW_S = 3.0                                         # a 95/95 window record (test fixture)


def window(key, n=U.N_95, max_s=WINDOW_S):
    from p9a_game import SEED_TIMING
    return dict(SEED_TIMING, **{key: {"max_s": max_s, "n": n}})


def sleep_game(tmp_path, dialog=F.NOW2, dialog_after=0.5, in_trigger=True, confirms=True, timing=None):
    g = Game(tmp_path, live=True, timing=timing)
    g.t.engine_enabled = 1
    g.t.parking_brake = 0
    g.t.rest_stop = REST0
    g.est.rig_in_trigger = in_trigger

    def on_activate(g, ev):
        if dialog is not None:
            g.later(dialog_after, lambda g: g.show(dialog, paused=True))

    g.on(hold_is("activate", True), on_activate)

    def confirm(g, ev):
        g.t.rest_stop = REST_AFTER
        g.set_live()

    if confirms:
        g.on(click_in(F.SLEEP_CONFIRM_RECT), confirm)
    return g


@pytest.mark.parametrize("dialog", [F.NOW2, F.SLEEP4], ids=["now2_garbled", "sleep4_read"])
def test_sleep_flow(tmp_path, dialog):
    g = sleep_game(tmp_path, dialog)
    exit_ = g.run_state("S_SLEEP", 30)
    assert exit_[:3] == ("S_SLEEP", "SELECT", "verified")
    # engine off + parking brake through the Body; the other toggles as observed
    assert g.body.cmds and all(c.engine is False and c.parking_brake is True for c in g.body.cmds)
    assert all(c.lights == "parking" for c in g.body.cmds)          # §3.7 Lights: S_SLEEP
    assert [h[1:] for h in g.bridge.holds] == [("activate", True), ("activate", False)]
    t_hold = g.bridge.holds[0][0]
    first_off = next(r["t"] for r in g.ticks if g.t.engine_enabled == 0)
    assert t_hold >= first_off                                   # activate only once the engine is off
    clicks = g.inputs("click")
    assert len(clicks) == 1 and click_in(F.SLEEP_CONFIRM_RECT)(clicks[0])
    t_click = next(r["t"] for r in g.ticks if r["inputs"])
    assert t_click > g.bridge.holds[1][0]                        # released before the click
    assert g.max_inputs_per_tick() == 1
    assert not g.bridge.held
    assert not [c for c in clicks if click_in(F.SLEEP_CANCEL_RECT)(c)]   # the series runs only when armed
    # the arrival is a window sample: from the applied press to the first read of SLEEP_DIALOG
    (rec,) = [r for r in g.records("timing") if r["data"].get("key") == SLEEP_KEY]
    t_read = next(r["t"] for r in g.ticks if r["screen"] == "SLEEP_DIALOG")
    assert math.isclose(rec["data"]["dt"], t_read - t_hold) and rec["data"]["applied"] is True
    (put,) = [p for p in g.knowledge.puts if p[1] == SLEEP_KEY]
    assert put[2]["n"] == 1 and put[2]["samples_s"] == [rec["data"]["dt"]] and put[3]["log_id"]
    g.assert_inputs_on_idle()


def test_sleep_slow_dialog_is_not_failed_by_idle_evidence(tmp_path):
    """The dialog arrives long after the static prompt reads idle (rd15: a LIVE prompt's idle is no
    evidence): no verdict on idle, activate stays held, the dialog verifies the step."""
    g = sleep_game(tmp_path, dialog_after=2.5)
    g.est.standstill = True
    exit_ = g.run_state("S_SLEEP", 30)
    assert exit_[:3] == ("S_SLEEP", "SELECT", "verified")
    t_hold, t_release = g.bridge.holds[0][0], g.bridge.holds[1][0]
    assert g.first_idle_after(t_hold) < t_hold + 2.5 <= t_release        # idle came first, and was not used
    assert all("no_effect" not in r["data"] for r in g.ticks)


def test_sleep_window_starts_at_the_applied_press(tmp_path):
    """The game applies the hold's control block three frames late: the sample runs from the last
    observation that still showed the press not applied (an upper bound), not from the hold."""
    g = sleep_game(tmp_path)
    g.apply_lag = 3
    assert g.run_state("S_SLEEP", 30)[:3] == ("S_SLEEP", "SELECT", "verified")
    t_hold = g.bridge.holds[0][0]
    t_read = next(r["t"] for r in g.ticks if r["screen"] == "SLEEP_DIALOG")
    (rec,) = [r for r in g.records("timing") if r["data"].get("key") == SLEEP_KEY]
    assert math.isclose(rec["data"]["dt"], t_read - (t_hold + g.apply_lag * TICK_S))


def test_sleep_window_from_the_hold_without_seq_reports(tmp_path):
    """A bridge that reports no seq: the window starts at the hold."""
    g = sleep_game(tmp_path)
    g.bridge.published_seq = lambda: None
    assert g.run_state("S_SLEEP", 30)[:3] == ("S_SLEEP", "SELECT", "verified")
    t_read = next(r["t"] for r in g.ticks if r["screen"] == "SLEEP_DIALOG")
    (rec,) = [r for r in g.records("timing") if r["data"].get("key") == SLEEP_KEY]
    assert math.isclose(rec["data"]["dt"], t_read - g.bridge.holds[0][0]) and rec["data"]["applied"] is False


def test_sleep_no_dialog_below_59_samples_keeps_holding(tmp_path):
    """No dialog, and the window key holds fewer than 59 samples: no failure verdict. activate stays held,
    the step waits (no duration ends it), open_fact once."""
    g = sleep_game(tmp_path, dialog=None, timing=window(SLEEP_KEY, n=U.N_95 - 1))
    g.est.standstill = True
    g.start("S_SLEEP")
    g.run_until(lambda g: False, 30)
    assert g.machine.state == "S_SLEEP"
    assert [h[1:] for h in g.bridge.holds] == [("activate", True)] and "activate" in g.bridge.held
    assert f"window:{SLEEP_KEY}" in g.open_facts()
    assert len([r for r in g.records("open_fact") if r["data"].get("quantity") == f"window:{SLEEP_KEY}"]) == 1
    assert all("no_effect" not in r["data"] for r in g.ticks)


def test_sleep_no_dialog_is_not_a_trial_without_standstill(tmp_path):
    """No dialog by the end of the 95/95 window: activate is released and the skill fails no_dialog.
    standstill is not observable (no E5 model, as before data/ident/standstill.json): not a trial, the
    spot is not bad."""
    g = sleep_game(tmp_path, dialog=None, timing=window(SLEEP_KEY))
    g.est.standstill_model = None                # StateEstimator._standstill: no model -> None
    exit_ = g.run_state("S_SLEEP", 30)
    assert exit_[:3] == ("S_SLEEP", "S_MENU", "failed")
    assert [h[1:] for h in g.bridge.holds] == [("activate", True), ("activate", False)]
    t_hold, t_release = g.bridge.holds[0][0], g.bridge.holds[1][0]
    assert t_release == g.exit_time("S_SLEEP")
    # the first read that started at or after the window's end (from the applied press: the hold here),
    # by its start (P7's screen_evidence["screen_read_t"]), not by the observation's time
    assert t_hold + WINDOW_S <= t_release <= t_hold + WINDOW_S + g.est.ocr_period + TICK_S
    (last,) = [r for r in g.ticks if r["t"] == t_release]
    assert last["evidence"]["screen_read_t"] >= t_hold + WINDOW_S
    assert all(r["evidence"]["screen_read_t"] < t_hold + WINDOW_S
               for r in g.ticks if t_hold + WINDOW_S <= r["t"] < t_release)
    st = [r for r in g.records("skill_failed") if r["state"] == "S_SLEEP"][0]["data"]["status"]
    assert st["kind"] == "no_dialog" and st["preconditions_verified"] is False
    assert not [p for p in g.knowledge.puts if p[0] == "bad_rest_spots"]
    assert not [p for p in g.knowledge.puts if p[1] == SLEEP_KEY]            # an absence is no sample
    g.assert_inputs_on_idle()


def test_sleep_no_dialog_with_every_precondition_is_a_trial(tmp_path):
    g = sleep_game(tmp_path, dialog=None, timing=window(SLEEP_KEY))
    g.est.standstill = True
    exit_ = g.run_state("S_SLEEP", 30)
    assert exit_[:3] == ("S_SLEEP", "SELECT", "failed")
    st = [r for r in g.records("skill_failed") if r["state"] == "S_SLEEP"][0]["data"]["status"]
    assert st["kind"] == "no_dialog" and st["preconditions_verified"] is True


def test_sleep_rig_not_in_trigger(tmp_path):
    g = sleep_game(tmp_path, dialog=None, in_trigger=False, timing=window(SLEEP_KEY))
    exit_ = g.run_state("S_SLEEP", 30)
    assert exit_[:3] == ("S_SLEEP", "S_ENTER_AREA", "failed")


def test_sleep_dialog_offered_then_not_confirmed_never_marks_the_spot(tmp_path):
    g = sleep_game(tmp_path, confirms=False)
    g.est.standstill = True
    exit_ = g.run_state("S_SLEEP", 40)
    # 确认 without effect: idle on the dialog, the timeout row (not PRECOND: the spot was offered)
    assert exit_[:3] == ("S_SLEEP", "S_MENU", "timeout")
    assert len(g.inputs("click")) == 1
    assert g.ticks[-1]["data"]["no_effect"]["step"] == "sleep.confirm"


def test_sleep_waits_for_the_engine(tmp_path):
    """The Body's engine-off is not confirmed by the game: activate is never held (no dialog can come),
    and no input is a trial, so no verdict and no duration end the state. The Body's own fault channel
    does (a latched toggle fault preempts to S_BODY_FAULT: test_p9a_real_body)."""
    g = sleep_game(tmp_path)
    g.body_confirms = False
    g.start("S_SLEEP")
    g.run_until(lambda g: False, 40)
    assert g.machine.state == "S_SLEEP"
    assert g.bridge.holds == [] and g.inputs() == []
    assert g.ticks[-1]["data"]["engine_off"] is False


def test_sleep_abort_releases_activate(tmp_path):
    """A preemption (settings opened by a person) aborts the skill: activate is released and the screen
    expectation withdrawn."""
    g = sleep_game(tmp_path, dialog=None)
    g.start("S_SLEEP")
    g.run_until(lambda g: "activate" in g.bridge.held, 5)
    g.show(F.SETTINGS, paused=True)
    g.run_until(lambda g: g.machine.state == "S_HANDS_OFF", 5)
    assert g.machine.state == "S_HANDS_OFF"
    assert not g.bridge.held and g.est.expected == frozenset()


# ------------------------------------------------------------------ S_REFUEL
FUEL0, CAP, RATE = 100.0, 400.0, 20.0                  # litres, litres, litres / s (test fixture)


def refuel_game(tmp_path, *, hud=True, fills=True, stop_at=None):
    g = Game(tmp_path, F.HUD_REFUEL if hud else (), live=True)
    g.est.place = ("AT_PUMP", "pump-1")
    g.t.fuel, g.t.fuel_capacity = FUEL0, CAP

    def fill(g):
        if fills and "activate" in g.bridge.held:
            top = CAP if stop_at is None else stop_at
            g.t.fuel = min(top, g.t.fuel + RATE * TICK_S)

    g.every_tick.append(fill)
    return g


def test_refuel_to_full(tmp_path):
    g = refuel_game(tmp_path)
    exit_ = g.run_state("S_REFUEL", 60)
    assert exit_[:3] == ("S_REFUEL", "SELECT", "verified")
    assert [h[1:] for h in g.bridge.holds] == [("activate", True), ("activate", False)]
    assert g.t.fuel >= CAP - RATE * TICK_S
    assert g.inputs() == []
    g.assert_inputs_on_idle()
    rate = [r for r in g.records("timing") if r["data"].get("key") == "refuel.rate"]
    assert rate and math.isclose(rate[0]["data"]["rate"], RATE, rel_tol=0.01)


def test_refuel_timeout_is_derived_from_the_measured_rate(tmp_path):
    g = refuel_game(tmp_path)
    sk = g.skills["refuel"]
    g.start("S_REFUEL")
    assert sk.timeout(g.ctx) == math.inf                         # before the rate is measured
    g.run_until(lambda g: sk.rate is not None, 10)
    expected = (sk.t_rate - sk.t0) + (CAP - sk.fuel_rate) / sk.rate
    assert math.isclose(sk.timeout(g.ctx), expected)


def test_refuel_plateau(tmp_path):
    """The game stops filling below the capacity: verified once the fuel did not change for a second."""
    g = refuel_game(tmp_path, stop_at=250.0)
    assert g.run_state("S_REFUEL", 60)[:3] == ("S_REFUEL", "SELECT", "verified")
    assert math.isclose(g.t.fuel, 250.0, rel_tol=1e-6)
    assert not g.bridge.held


def test_refuel_no_hud(tmp_path):
    """At the pump, LIVE, and the first idle evidence shows no refuel prompt: failed no_hud then."""
    g = refuel_game(tmp_path, hud=False)
    exit_ = g.run_state("S_REFUEL", 30)
    assert exit_[:3] == ("S_REFUEL", "S_ENTER_AREA(pump)", "failed")
    assert g.bridge.holds == []
    assert g.exit_time("S_REFUEL") == g.first_idle_after(g.ticks[0]["t"] - 1e-9)


def test_refuel_no_fill(tmp_path):
    """activate is held and the fuel does not rise by the first idle evidence after it: released, failed
    no_fill on that tick."""
    g = refuel_game(tmp_path, fills=False)
    exit_ = g.run_state("S_REFUEL", 30)
    assert exit_[:3] == ("S_REFUEL", "SELECT", "failed")
    assert [h[1:] for h in g.bridge.holds] == [("activate", True), ("activate", False)]
    t_hold, t_release = g.bridge.holds[0][0], g.bridge.holds[1][0]
    assert t_release == g.exit_time("S_REFUEL") == g.first_idle_after(t_hold)
    st = [r for r in g.records("skill_failed") if r["state"] == "S_REFUEL"][0]["data"]["status"]
    assert st["kind"] == "no_fill"
    assert not [p for p in g.knowledge.puts if p[0] == "bad_stations"]     # not a trial (E5)
    g.assert_inputs_on_idle()


# ------------------------------------------------------------------ the attended first-sleep series (rd15)
def series_game(tmp_path, cancels=True):
    """The sleep game whose 取消 closes the dialog back to the LIVE prompt."""
    g = sleep_game(tmp_path)
    g.est.standstill = True
    if cancels:
        g.on(click_in(F.SLEEP_CANCEL_RECT), lambda g, ev: g.set_live())
    return g


def test_first_sleep_series_is_callable_and_runs_59_cycles(tmp_path):
    """Armed (P12, attended): 59 cycles of activate -> SLEEP_DIALOG -> 取消, then the confirm; every arrival
    is a sample, so the key holds 60 and its window is a 95/95 bound from then on."""
    g = series_game(tmp_path)
    sk = U.arm_first_sleep_series(g.skills)
    assert sk is g.skills["sleep"] and sk.series_left == U.N_95 == 59
    exit_ = g.run_state("S_SLEEP", 600)
    assert exit_[:3] == ("S_SLEEP", "SELECT", "verified")
    clicks = g.inputs("click")
    assert [click_in(F.SLEEP_CANCEL_RECT)(c) for c in clicks] == [True] * U.N_95 + [False]
    assert click_in(F.SLEEP_CONFIRM_RECT)(clicks[-1])
    assert [h[1:] for h in g.bridge.holds] == [("activate", True), ("activate", False)] * (U.N_95 + 1)
    rec = g.knowledge.get("ui_timing")[SLEEP_KEY]
    assert rec["n"] == U.N_95 + 1 and len(rec["samples_s"]) == U.N_95 + 1
    assert g.skills["sleep"]._window_bound(g.ctx, SLEEP_KEY) == rec["max_s"]
    assert sk.series_left == 0 and sk.series_done == U.N_95
    assert g.max_inputs_per_tick() == 1
    g.assert_inputs_on_idle()


def test_first_sleep_series_stops_when_cancel_has_no_effect(tmp_path):
    """取消 without effect (idle on the dialog after it): the series stops and the dialog is confirmed."""
    g = series_game(tmp_path, cancels=False)
    U.arm_first_sleep_series(g.skills)
    exit_ = g.run_state("S_SLEEP", 60)
    assert exit_[:3] == ("S_SLEEP", "SELECT", "verified")
    clicks = g.inputs("click")
    assert len(clicks) == 2 and click_in(F.SLEEP_CANCEL_RECT)(clicks[0]) and click_in(F.SLEEP_CONFIRM_RECT)(clicks[1])
    assert g.skills["sleep"].series_left == 0
    assert any("取消 had no effect" in str(r["data"].get("why")) for r in g.records("error"))
    g.assert_inputs_on_idle()


def test_sleep_cancel_located_on_the_recorded_dialogs():
    """Both recorded rest dialogs show 取消 (the series' precondition): read on each, inside its button."""
    for frame in (F.SLEEP4, F.NOW2):
        xy, how = U.locate_sleep_cancel(frame)
        assert click_in(F.SLEEP_CANCEL_RECT)(("click", *xy)) and how.startswith("read")
