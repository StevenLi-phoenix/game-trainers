"""The UI skills against the real P6 Body (ets2bot/body.py), not the fake.

`Body.update(t, cmd)` takes the tick's clock time and reads the telemetry itself through the bridge; the
Body pulses each toggle (parkingbrake, engineelect, light, ...) once through `bridge.press(name,
T_frame,max)` and keeps it pending until the telemetry confirms it (rd9: pulses, not holds). The scripted
game answers those pulses the way the game does (a press toggles, p9a_game.GameToggles). The skills must
act on the observed effect only: activate is held after the engine-off and the parking brake are
confirmed by telemetry, never on the command, and only on an idle observation (§2.6.3 UI steps rule 1).

Lights (§3.7 Lights, decision): parking lights in S_SLEEP; no change in the other UI states;
nothing commanded while the electrics are off (P0's ``BodyCommand.lights``, read by P6's Body).

Hazard (§3.7 Hazard warning lights, decision, rd14): in S_TOW the hazards are on while
the rig stands involuntarily (v = 0, parking brake verified), except IN_COMPANY, IN_PARKING, AT_PUMP and
AT_MARK; elsewhere and otherwise not commanded (kept as observed)."""
from __future__ import annotations

import math

import pytest

from ets2bot.body import Body as RealBody
from ets2bot.mission.skills import ui_skills as U

import p9a_frames as F
from p9a_game import TICK_S, Game, click_in, hold_is, key_is

REST0, REST_AFTER = 100, 760                           # game minutes (test fixture)


class RecordingBody(RealBody):
    """The real Body, recording the time argument of every update."""

    def __init__(self, *a, **k) -> None:
        super().__init__(*a, **k)
        self.update_args: list[tuple[object, object]] = []

    def update(self, t, cmd) -> None:
        self.update_args.append((t, cmd))
        super().update(t, cmd)


def real_body_game(tmp_path, frame=(), *, live=True, **k):
    g = Game(tmp_path, frame, live=live, real_body=True, **k)
    g.body = g.ctx.body = RecordingBody(g.bridge, g.clock, dict(k.get("toggle_latency") or {}), log=g.log)
    return g


def assert_update_times(g):
    """Every update got the tick's clock time (a number equal to the observation time), not telemetry."""
    assert g.body.update_args
    obs_times = {round(r["t"], 9) for r in g.ticks}
    for t, _cmd in g.body.update_args:
        assert isinstance(t, float) and math.isfinite(t)
        assert round(t, 9) in obs_times


def test_sleep_with_the_real_body(tmp_path):
    g = real_body_game(tmp_path)
    g.t.engine_enabled, g.t.electric_enabled, g.t.parking_brake = 1, 1, 0
    g.t.rest_stop = REST0
    g.est.rig_in_trigger = True
    g.on(hold_is("activate", True), lambda g, ev: g.later(0.5, lambda g: g.show(F.NOW2, paused=True)))

    def confirm(g, ev):
        g.t.rest_stop = REST_AFTER
        g.set_live()

    g.on(click_in(F.SLEEP_CONFIRM_RECT), confirm)
    exit_ = g.run_state("S_SLEEP", 30)
    assert exit_[:3] == ("S_SLEEP", "SELECT", "verified")
    assert_update_times(g)
    # the Body pulsed parkingbrake and engineelect once each (press length T_frame,max) and confirmed both
    toggles = [h for h in g.toggle_presses() if h[1] != "light"]
    assert sorted(h[1] for h in toggles) == ["engineelect", "parkingbrake"]
    assert all(h[2] == g.body.t_frame_max() > 0 for h in toggles)
    assert {"parkingbrake", "engineelect"} <= {s.name for s in g.body.samples} and not g.body.faults()
    assert g.t.parking_brake == 1 and g.t.engine_enabled == 0
    # parking lights (§3.7 Lights): the snapshot's low beam steps low -> off -> parking
    assert (g.t.light_parking, g.t.light_low) == (1, 0)
    # activate only on a tick whose observation shows both confirmed, never on the tick of the presses
    t_press = max(h[0] for h in toggles)
    t_confirmed = next(r["t"] for r in g.ticks if r["pbrake"] and r["engine"] is False)
    acts = g.skill_holds()
    assert [h[1:] for h in acts] == [("activate", True), ("activate", False)]
    assert acts[0][0] >= t_confirmed > t_press
    tick = next(r for r in g.ticks if r["holds"] and r["holds"][0][1:] == ("activate", True))
    assert tick["pbrake"] and tick["engine"] is False
    assert g.max_inputs_per_tick() == 1
    g.assert_inputs_on_idle()
    assert not g.bridge.held and not g.body.held()


def test_deliver_with_the_real_body(tmp_path):
    g = real_body_game(tmp_path, F.HUD_DELIVER)
    g.t.job_active, g.t.parking_brake = 1, 0
    g.est.place = ("AT_MARK", (0x1A2B, True))
    g.on(hold_is("activate", True), lambda g, ev: g.later(0.3, lambda g: g.show(F.DELIVERY_DIALOG, paused=True)))
    g.on(click_in(F.SKIP_RECT), lambda g, ev: g.show(F.DELIVERY_DIALOG_PICKED))

    def confirm(g, ev):
        g.t.job_active = 0
        g.bridge.push("job.delivered", {"revenue": "2295"})
        g.show(F.RESULTS)

    g.on(click_in(F.DELIVERY_CONFIRM_RECT), confirm)
    assert g.run_state("S_DELIVER", 30)[:3] == ("S_DELIVER", "S_RESULTS", "verified")
    assert_update_times(g)
    assert [h[1] for h in g.toggle_presses()] == ["parkingbrake"]
    t_press = g.toggle_presses()[0][0]
    t_confirmed = next(r["t"] for r in g.ticks if r["pbrake"])
    assert g.skill_holds()[0][0] >= t_confirmed > t_press         # activate once the brake is observed
    assert g.max_inputs_per_tick() == 1
    g.assert_inputs_on_idle()


def test_refuel_with_the_real_body(tmp_path):
    g = real_body_game(tmp_path, F.HUD_REFUEL)
    g.est.place = ("AT_PUMP", "pump-1")
    g.t.parking_brake = 0
    g.t.fuel, g.t.fuel_capacity = 100.0, 400.0
    rate = 20.0                                        # litres / s (test fixture)

    def fill(g):
        if "activate" in g.bridge.held:
            g.t.fuel = min(400.0, g.t.fuel + rate * TICK_S)

    g.every_tick.append(fill)
    assert g.run_state("S_REFUEL", 60)[:3] == ("S_REFUEL", "SELECT", "verified")
    assert_update_times(g)
    assert [h[1] for h in g.toggle_presses()] == ["parkingbrake"]
    g.assert_inputs_on_idle()
    assert not g.bridge.held and not g.body.held()


def test_unconfirmed_brake_blocks_activate_then_faults(tmp_path):
    """The game ignores the parkingbrake press: the skill never holds activate; with a measured toggle
    latency the Body latches a fault and the machine preempts to S_BODY_FAULT."""
    latency = {("parkingbrake", "on"): 1.0}           # an E10 toggle latency window (test fixture)
    g = real_body_game(tmp_path, F.HUD_DELIVER, toggle_latency=latency, toggles_confirm=set())
    g.t.job_active, g.t.parking_brake = 1, 0
    g.start("S_DELIVER")
    g.run_until(lambda g: g.machine.state.startswith("S_BODY_FAULT"), 10)
    assert g.machine.state.startswith("S_BODY_FAULT")
    assert [f.name for f in g.body.faults()] == ["parkingbrake"]
    assert g.skill_holds() == [] and g.inputs() == []
    assert not g.bridge.held


def light_presses(g) -> int:
    return len([h for h in g.toggle_presses() if h[1] == "light"])


@pytest.mark.parametrize("parking,low", [(1, 0), (1, 1), (0, 0)], ids=["parking", "low", "off"])
@pytest.mark.parametrize("state,frame", [("S_DELIVER", F.HUD_DELIVER), ("S_REFUEL", F.HUD_REFUEL)])
def test_ui_states_leave_the_lights(tmp_path, parking, low, state, frame):
    """§3.7 Lights: a UI state commands no change; every toggle but the parking brake stays as observed."""
    g = real_body_game(tmp_path, frame)
    g.t.job_active, g.t.parking_brake = 1, 1
    g.t.light_parking, g.t.light_low = parking, low
    g.est.place = ("AT_PUMP", "p") if state == "S_REFUEL" else ("AT_MARK", (0x1A2B, True))
    g.start(state)
    g.run_until(lambda g: False, 2)
    assert light_presses(g) == 0 and (g.t.light_parking, g.t.light_low) == (parking, low)
    assert not [h for h in g.toggle_presses() if h[1] in ("lblinker", "rblinker", "flasher4way", "engineelect")]
    assert all(c.lights == ("low" if low else "parking" if parking else "off") for _t, c in g.body.update_args)


@pytest.mark.parametrize("parking,low,presses", [(1, 1, 2), (0, 0, 1), (1, 0, 0)], ids=["low", "off", "parking"])
def test_sleep_commands_parking_lights(tmp_path, parking, low, presses):
    """S_SLEEP commands parking lights; the Body steps the cycle off -> parking -> low -> off to it."""
    g = real_body_game(tmp_path)
    g.t.engine_enabled, g.t.electric_enabled, g.t.parking_brake = 1, 1, 1
    g.t.light_parking, g.t.light_low = parking, low
    g.t.rest_stop = REST0
    g.est.rig_in_trigger = True
    g.start("S_SLEEP")
    g.run_until(lambda g: False, 2)
    assert all(c.lights == "parking" for _t, c in g.body.update_args)
    assert light_presses(g) == presses
    assert (g.t.light_parking, g.t.light_low) == (1, 0)


def test_sleep_with_the_electrics_off_does_not_wait_for_lights(tmp_path):
    """Electrics off: the Body does not command the lights (§3.7 Power); they are not a precondition of
    the sleep dialog, so activate is still held."""
    g = real_body_game(tmp_path)
    g.t.engine_enabled, g.t.electric_enabled, g.t.parking_brake = 0, 0, 1
    g.t.light_parking, g.t.light_low = 0, 0
    g.t.rest_stop = REST0
    g.est.rig_in_trigger = True
    g.start("S_SLEEP")
    g.run_until(lambda g: g.skill_holds(), 3)
    assert light_presses(g) == 0
    assert g.skill_holds()[0][1:] == ("activate", True)


# ------------------------------------------------------------------ S_TOW hazard (§3.7, rd14)
def tow_real_game(tmp_path, place, *, pbrake=1, standstill=True, hazard=0):
    """S_TOW with the real Body: the rig stopped (or not) at `place`; F7 opens the service menu."""
    g = real_body_game(tmp_path)
    g.est.place = (place, (0x77, False))
    g.est.standstill = standstill
    g.t.parking_brake, g.t.hazard = pbrake, hazard
    g.t.speed = 0.0 if standstill else 12.0
    g.on(key_is("f7"), lambda g, ev: g.show(F.SVC, paused=True) if g.t.paused == 0 else None)
    return g


@pytest.mark.parametrize("place", ["ON_LANE", "IN_JUNCTION", "PLACE_UNKNOWN"])
def test_tow_hazard_on_while_standing_in_traffic(tmp_path, place):
    """Standing involuntarily in S_TOW (v = 0, parking brake on) on a carriageway, a junction or at an
    unknown place: hazard on, one flasher4way pulse, confirmed by telemetry; F7 comes on idle evidence
    after the hazard was seen (its facet change is busy evidence), and the hazard stays commanded."""
    g = tow_real_game(tmp_path, place)
    g.start("S_TOW")
    g.run_until(lambda g: g.inputs(), 10)
    assert [h[1] for h in g.toggle_presses()] == ["flasher4way"]
    assert g.t.hazard == 1 and not g.body.faults()
    assert g.body.update_args and all(c.hazard for _t, c in g.body.update_args)
    t_pulse = g.toggle_presses()[0][0]
    t_seen = next(r["t"] for r in g.ticks if r["hazard"])
    assert t_seen > t_pulse
    assert g.inputs()[0] == ("key", "f7") and g.t_input() > t_seen
    assert any(r["data"].get("what") == "hazard_on" for r in g.records("intent"))
    g.assert_inputs_on_idle()
    g.run_until(lambda g: False, 2)                    # the menu (PAUSED): still commanded, no second pulse
    assert [h[1] for h in g.toggle_presses()] == ["flasher4way"] and g.t.hazard == 1


@pytest.mark.parametrize("hazard", [0, 1], ids=["off", "on"])
@pytest.mark.parametrize("place", sorted(U.HAZARD_EXEMPT))
def test_tow_no_hazard_at_yards_car_parks_pumps_and_marks(tmp_path, place, hazard):
    """IN_COMPANY, IN_PARKING, AT_PUMP, AT_MARK: the hazard is not commanded, so it stays as observed."""
    g = tow_real_game(tmp_path, place, hazard=hazard)
    g.start("S_TOW")
    g.run_until(lambda g: False, 3)
    assert g.toggle_presses() == [] and g.t.hazard == hazard
    assert all(c.hazard == bool(hazard) for _t, c in g.body.update_args)
    assert g.inputs()[0] == ("key", "f7")


@pytest.mark.parametrize("pbrake,standstill", [(0, True), (1, False)], ids=["brake_off", "not_standing"])
def test_tow_no_hazard_unless_standing_with_the_brake(tmp_path, pbrake, standstill):
    """On the road but the parking brake is not observed on, or the rig is not observed at v = 0: not the
    involuntary stand of §3.7, so the hazard is not commanded."""
    g = tow_real_game(tmp_path, "ON_LANE", pbrake=pbrake, standstill=standstill)
    g.start("S_TOW")
    g.run_until(lambda g: False, 3)
    assert not [h for h in g.toggle_presses() if h[1] == "flasher4way"] and g.t.hazard == 0
    assert all(c.hazard is False for _t, c in g.body.update_args)
