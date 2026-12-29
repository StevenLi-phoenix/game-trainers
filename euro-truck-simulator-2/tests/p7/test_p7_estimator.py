"""Fake telemetry -> facets (docs/architecture.md §2.6.1, §3.8 StateEstimator; §7 P7 row).

The telemetry is the recorded snapshot of the player's rig (p7_fakes.snapshot_telemetry); each case
changes only the fields it is about. The map is not loaded here (md=None -> PLACE_UNKNOWN) except in
the place cases at the end.
"""
from __future__ import annotations

import os

import pytest

from ets2bot.contracts import BodyFault, LaneRef, Observation, StateEstimator as StateEstimatorProto
from ets2bot.mission import observe as O
from ets2bot.mission import screens as S
from p7_fakes import (DictKnowledge, FakeBody, RecLog, SimClock, TimedScreen, Trip, make_ctx, put_str,
                      snapshot_telemetry)


def live(t):
    t.paused = 0
    return t


# ------------------------------------------------------------------------------------- contract
def test_protocol_and_observation_type():
    est = O.StateEstimator(make_ctx())
    assert isinstance(est, StateEstimatorProto)
    obs = est.update()
    assert type(obs) is Observation
    assert obs.process in O.PROCESS_VALUES and obs.sim in O.SIM_VALUES
    assert obs.screen in S.SCREEN_VALUES and obs.place in O.PLACE_VALUES
    assert isinstance(obs.events, tuple) and isinstance(obs.screen_lines, tuple)
    assert isinstance(obs.body_faults, tuple)


# ------------------------------------------------------------------------------------- process / sim
def test_no_game_is_the_exact_unknown_state():
    ctx = make_ctx(screen=S.FakeScreen(window=False))
    obs = O.StateEstimator(ctx).update()
    assert (obs.process, obs.sim, obs.screen, obs.place) == ("NO_GAME", "NA", "NOT_READ", "PLACE_UNKNOWN")
    assert obs.vehicle == {} and obs.mission == {} and obs.events == () and obs.place_ref is None
    assert not obs.rig_in_trigger
    assert ctx.bridge.reads == 0                     # no window: telemetry is not read at all


@pytest.mark.parametrize("alive,sdk,expected", [(False, 1, "LOADING"), (True, 0, "LOADING"), (False, 0, "LOADING"),
                                                (True, 1, "RUNNING")])
def test_process_predicate(alive, sdk, expected):
    t = snapshot_telemetry()
    t.sdk_active = sdk
    obs = O.StateEstimator(make_ctx(t, alive=alive)).update()
    assert obs.process == expected
    assert obs.sim == ("PAUSED" if expected == "RUNNING" else "NA")
    if expected == "LOADING":
        assert obs.vehicle == {} and obs.mission == {} and obs.place == "PLACE_UNKNOWN"


def test_sim_paused_and_live():
    t = snapshot_telemetry()
    est = O.StateEstimator(make_ctx(t))
    assert est.update().sim == "PAUSED"
    t.paused = 0
    assert est.update().sim == "LIVE"


# ------------------------------------------------------------------------------------- screen facet
def _est(latency=0.4, frame=("维修保养",), knowledge=None, t=None):
    clock = SimClock()
    scr = TimedScreen(clock, latency, list(frame))
    log = RecLog()
    ctx = make_ctx(t if t is not None else snapshot_telemetry(), screen=scr, clock=clock, knowledge=knowledge,
                   log=log)
    return O.StateEstimator(ctx), ctx, clock, scr, log


def test_ocr_runs_when_paused_at_most_once_per_measured_latency():
    est, ctx, clock, scr, log = _est(latency=0.4)
    obs = est.update()                                         # first read: immediately
    assert obs.screen == "DESKTOP" and est.ocr_ran and scr.reads == 1
    assert est.ocr_period == pytest.approx(0.4)
    timing = log.kinds("timing")
    assert timing and timing[0]["key"] == "ocr" and timing[0]["dt"] == pytest.approx(0.4)
    # ticks inside the period: no read, the reading is held (same epoch)
    clock.t = 0.39
    obs = est.update()
    assert scr.reads == 1 and not est.ocr_ran and obs.screen == "DESKTOP"
    assert [ln.text for ln in obs.screen_lines] == ["维修保养"]
    clock.t = 0.4
    est.update()
    assert scr.reads == 2 and scr.read_times == [0.0, 0.4]


def test_ocr_period_from_knowledge_when_larger():
    k = DictKnowledge({"ui_timing": {"ocr": {"max_s": 1.25, "n": 3, "unit": "s"}}})
    est, ctx, clock, scr, log = _est(latency=0.4, knowledge=k)
    est.update()
    assert est.ocr_period == pytest.approx(1.25)
    clock.t = 1.2
    est.update()
    assert scr.reads == 1
    clock.t = 1.25
    est.update()
    assert scr.reads == 2


def test_ocr_period_is_the_run_maximum():
    est, ctx, clock, scr, log = _est(latency=0.3)
    est.update()
    scr.latency = 0.7
    clock.t = 0.3
    est.update()                                               # this read takes 0.7 s
    assert est.ocr_period == pytest.approx(0.7)
    scr.latency = 0.2
    clock.t = 0.3 + 0.69
    est.update()
    assert scr.reads == 2                                      # next read not before 0.3 + 0.7
    clock.t = 1.0
    est.update()
    assert scr.reads == 3 and est.ocr_period == pytest.approx(0.7)


def test_no_ocr_while_driving_without_expectation():
    est, ctx, clock, scr, log = _est(t=live(snapshot_telemetry()))
    for k in range(3):
        clock.t = k
        obs = est.update()
        assert obs.screen == "NOT_READ" and obs.screen_lines == ()
    assert scr.reads == 0


def test_expect_screen_enables_ocr_while_live_and_classifies_hud():
    est, ctx, clock, scr, log = _est(frame=("按如下按键处理运输任务 ： Enter",), t=live(snapshot_telemetry()))
    est.expect_screen({"HUD_DELIVER"})
    assert est.expected == frozenset({"HUD_DELIVER"})
    assert est.update().screen == "HUD_DELIVER"
    est.expect_screen(set())                                   # withdrawn: no OCR, reading dropped
    clock.t = 10
    assert est.update().screen == "NOT_READ" and scr.reads == 1


def test_expect_screen_rejects_unknown_values():
    est = O.StateEstimator(make_ctx())
    with pytest.raises(ValueError):
        est.expect_screen({"HUD_DELIVERY"})


def test_reading_discarded_on_epoch_change():
    t = snapshot_telemetry()
    est, ctx, clock, scr, log = _est(frame=("维修保养",), t=t)
    assert est.update().screen == "DESKTOP"
    t.paused = 0                                               # PAUSED -> LIVE: no OCR need, drop it
    clock.t = 0.1
    assert est.update().screen == "NOT_READ"
    est.expect_screen({"HUD_ENGINE_OFF"})                      # LIVE read: new epoch
    scr.show(["使用以下按钮关闭发动机 ： E"])
    clock.t = 0.5
    assert est.update().screen == "HUD_ENGINE_OFF"
    t.paused = 1                                               # LIVE -> PAUSED: the HUD reading is dropped
    clock.t = 0.6                                              # and the rate limit still holds
    obs = est.update()
    assert obs.screen == "NOT_READ" and scr.reads == 2
    clock.t = 0.9
    scr.show([])
    assert est.update().screen == "PAUSE_EMPTY"


def test_loading_reads_the_screen():
    t = snapshot_telemetry()
    est, ctx, clock, scr, log = _est(frame=("健康提醒",), t=t)
    ctx.bridge.alive_flag = False
    obs = est.update()
    assert obs.process == "LOADING" and obs.sim == "NA" and obs.screen == "HEALTH"


def test_not_focused_gives_not_read_and_retries_next_tick():
    est, ctx, clock, scr, log = _est()
    scr.is_focused = False
    obs = est.update()
    assert obs.screen == "NOT_READ" and est.read_error.startswith("not_focused")
    scr.is_focused = True
    clock.t = 0.01
    assert est.update().screen == "DESKTOP"
    assert est.read_error is None


def test_focus_lost_drops_the_held_reading():
    est, ctx, clock, scr, log = _est(latency=0.4)
    assert est.update().screen == "DESKTOP"
    scr.is_focused = False
    clock.t = 0.5
    assert est.update().screen == "NOT_READ"


def test_read_failure_is_logged_not_raised():
    est, ctx, clock, scr, log = _est()
    scr.fail = RuntimeError("winrt OCR engine died")
    assert est.update().screen == "NOT_READ"
    assert "winrt" in est.read_error and log.kinds("error")


def test_unknown_screen_paused():
    est, ctx, clock, scr, log = _est(frame=("25", "km/h"))
    assert est.update().screen == "UNKNOWN_SCREEN"


# ------------------------------------------------------------------------------------- vehicle
def test_vehicle_facet_from_telemetry():
    t = live(snapshot_telemetry())
    t.speed, t.gear, t.engine_enabled, t.electric_enabled, t.parking_brake = 12.5, 7, 1, 1, 0
    t.lblinker, t.light_lblinker, t.rblinker, t.hazard = 1, 0, 0, 0
    t.light_low, t.light_high, t.light_parking, t.light_brake, t.light_reverse = 1, 0, 1, 1, 0
    v = O.StateEstimator(make_ctx(t)).update().vehicle
    assert v["speed"] == 12.5 and v["gear"] == 7 and v["engine"] and v["electric"] and not v["pbrake"]
    assert v["blinkers"] == {"left": True, "right": False, "left_light": False, "right_light": False, "hazard": False}
    assert v["lights"] == {"parking": True, "low": True, "high": False, "brake": True, "reverse": False}
    assert v["blinker_left"] is True and v["light_low"] is True
    assert v["trailer"] is True and v["trailer_id"] == "scs_silo"
    tr = t.trailer[0]
    truck = t.wear_engine + t.wear_transmission + t.wear_cabin + t.wear_chassis + t.wear_wheels
    trailer = tr.wear_chassis + tr.wear_wheels + tr.wear_body
    assert v["wear"] == pytest.approx(truck + trailer)
    assert v["cargo_damage"] == pytest.approx(tr.cargo_damage)
    assert v["x"] == t.placement.x and v["z"] == t.placement.z
    assert v["standstill"] is None              # one LIVE tick: the pedals are not yet settled (E5)


def test_vehicle_without_trailer():
    t = snapshot_telemetry()
    t.trailer[0].connected = 0
    v = O.StateEstimator(make_ctx(t)).update().vehicle
    assert v["trailer"] is False and v["cargo_damage"] is None and v["trailer_yaw"] is None
    assert v["wear_trailer"] == 0


# ------------------------------------------------------------------------------------- mission
def test_mission_facet_job():
    t = snapshot_telemetry()
    t.game_time, t.job_delivery_time, t.rest_stop = 1000, 1600, 420
    m = O.StateEstimator(make_ctx(t, trip=Trip(eta_game_min=450.0))).update().mission
    assert m["job_active"] and m["market"] == "quick_job" and m["job_market"] == "quick_job"
    assert m["deadline_left"] == 600 and m["eta_game"] == 450.0 and m["deadline_slack"] == pytest.approx(150.0)
    assert m["rest_left"] == 420
    assert m["fuel"] == pytest.approx(t.fuel) and m["cap"] == m["fuel_capacity"] == pytest.approx(t.fuel_capacity)
    assert m["destination"] == {"company.id": "sanbuilders", "city.id": "brussel", "company": "Sanbuilders",
                                "city": "Brussel"}
    assert m["employer_pays"] is None and m["employer_pays_fuel"] is None     # OF5: no evidence yet


def test_mission_without_eta_has_no_slack():
    m = O.StateEstimator(make_ctx(trip=[])).update().mission
    assert m["deadline_slack"] is None and m["deadline_left"] is not None


def test_mission_no_job():
    t = snapshot_telemetry()
    t.job_active = 0
    m = O.StateEstimator(make_ctx(t)).update().mission
    assert not m["job_active"] and m["destination"] is None and m["deadline_left"] is None and m["market"] == ""


def test_goals_reads_the_destination():
    from ets2bot.mission import goals as G
    obs = O.StateEstimator(make_ctx()).update()
    d = G.job_destination(obs)
    assert d.key == "sanbuilders@brussel"


# ------------------------------------------------------------------------------------- events
def test_events_baseline_then_new_ones():
    est = O.StateEstimator(make_ctx())
    br = est.ctx.bridge
    br.push("job.delivered", {"revenue": "1"})                 # before the first update: baseline
    assert est.update().events == ()
    br.push("player.fined", {"fine.offence": "speeding", "fine.amount": "300"})
    br.push("player.tollgate.paid", {"pay.amount": "12"})
    ev = est.update().events
    assert ev == (("player.fined", {"fine.offence": "speeding", "fine.amount": "300"}),
                  ("player.tollgate.paid", {"pay.amount": "12"}))
    assert est.update().events == ()


def test_employer_pays_from_refuel_paid_event():
    est = O.StateEstimator(make_ctx())
    est.update()
    est.ctx.bridge.push("player.refuel.paid", {"pay.amount": "0"})
    m = est.update().mission
    assert m["employer_pays"] is True and m["employer_pays_fuel"] is True
    est.ctx.bridge.push("player.refuel.paid", {"pay.amount": "412.5"})
    assert est.update().mission["employer_pays"] is False
    put_str(est.ctx.bridge.t, "job_market", "freight_market")   # another market: no evidence
    assert est.update().mission["employer_pays"] is None


def test_event_ids_are_the_sdk_ids():
    """SDK_GAMEPLAY_EVENTS is exactly the SCS_TELEMETRY_GAMEPLAY_EVENT_* id set of the plugin's SDK."""
    import re
    hdr = os.path.join(O.ROOT, "plugin", "sdk", "include", "common", "scssdk_telemetry_common_gameplay_events.h")
    if not os.path.exists(hdr):
        pytest.skip("plugin SDK headers not present")
    text = open(hdr, encoding="utf-8", errors="replace").read()
    ids = re.findall(r'#define\s+SCS_TELEMETRY_GAMEPLAY_EVENT_(?!ATTRIBUTE_)\w+\s+"([^"]+)"', text)
    attrs = re.findall(r'#define\s+SCS_TELEMETRY_GAMEPLAY_EVENT_ATTRIBUTE_\w+\s+"([^"]+)"', text)
    assert sorted(ids) == sorted(O.SDK_GAMEPLAY_EVENTS)
    assert "player.tollgate.paid" in ids and "player.tollgate_paid" not in ids
    assert O.ATTR_PAY_AMOUNT in attrs
    assert O.EV_REFUEL_PAID not in ids                         # §2.6.1 "if present": OF5 / OF11


def test_refuel_event_without_the_sdk_amount_attribute_is_no_evidence():
    est = O.StateEstimator(make_ctx())
    est.update()
    est.ctx.bridge.push("player.refuel.paid", {"amount": "0"})
    assert est.update().mission["employer_pays"] is None


# ------------------------------------------------------------------------------------- stop, body
def test_stop_requested(monkeypatch, tmp_path):
    stop = tmp_path / "STOP"
    monkeypatch.setattr(O, "STOP_FILE", str(stop))
    est = O.StateEstimator(make_ctx())
    assert est.update().stop_requested is False
    stop.write_text("")
    assert est.update().stop_requested is True
    assert O.STOP_FILE != os.path.join(O.ROOT, "data", "STOP")


def test_stop_file_is_the_runner_one():
    from ets2bot import autopilot
    assert os.path.normcase(O.STOP_FILE) == os.path.normcase(autopilot.STOP_FILE)


def test_body_faults_and_one_record_per_new_fault():
    body = FakeBody()
    log = RecLog()
    est = O.StateEstimator(make_ctx(body=body, log=log))
    assert est.update().body_faults == ()
    f1 = BodyFault("lblinker", "left", "off", 10.0, 1.5, True)
    body.latched.append(f1)
    assert est.update().body_faults == (f1,)
    assert est.update().body_faults == (f1,)                   # persistent facet, recorded once
    f2 = BodyFault("parkingbrake", True, False, 20.0, 2.0, False)
    body.latched.append(f2)
    assert est.update().body_faults == (f1, f2)
    rec = log.kinds("body.fault")
    assert [r["name"] for r in rec] == ["lblinker", "parkingbrake"]
    assert rec[0]["live_held"] == 1.5 and rec[1]["preconditions_ok"] is False
    body.latched.clear()
    assert est.update().body_faults == ()


def test_no_body_in_context():
    assert O.StateEstimator(make_ctx(body=None)).update().body_faults == ()


# ------------------------------------------------------------------------------------- place
def test_place_unknown_without_map():
    obs = O.StateEstimator(make_ctx(md=None)).update()
    assert obs.place == "PLACE_UNKNOWN" and obs.place_ref is None and not obs.rig_in_trigger


def test_place_from_recorded_pose(md):
    """The recorded snapshot (data/sim/rig_snapshot.json; the same pose as the live read-only
    Bridge().read().placement): paused on a two-lane road near Reims."""
    t = snapshot_telemetry()
    est = O.StateEstimator(make_ctx(t, md=md))
    obs = est.update()
    assert obs.place == "ON_LANE" and isinstance(obs.place_ref, LaneRef) and obs.place_ref.kind == "road"
    info = est.place_info.lane
    assert info["forward"] is not None and abs(info["lat"]) <= O.place_map(md).W / 2
    assert est.geom_error is None and not obs.rig_in_trigger
    # paused: the pose cannot change, the result is reused
    again = est.update()
    assert (again.place, again.place_ref) == (obs.place, obs.place_ref)
    # process not RUNNING: no pose
    est.ctx.bridge.alive_flag = False
    assert est.update().place == "PLACE_UNKNOWN"


def test_place_follows_the_pose(md):
    """Moving the recorded pose along the truck's heading and to its right (map facts near the pose: a
    one-way two-lane road ending in a junction prefab 60 m ahead, no paved area beside it)."""
    import math
    t = live(snapshot_telemetry())
    est = O.StateEstimator(make_ctx(t, md=md))
    assert est.update().place == "ON_LANE"
    psi = O.TAU * t.placement.heading
    x0, z0 = t.placement.x, t.placement.z
    t.placement.x, t.placement.z = x0 - math.sin(psi) * 60.0, z0 - math.cos(psi) * 60.0
    ahead = est.update()
    assert ahead.place == "ON_LANE" and ahead.place_ref.kind == "prefab"
    t.placement.x, t.placement.z = x0 + math.cos(psi) * 30.0, z0 - math.sin(psi) * 30.0
    right = est.update()
    assert right.place == "OFF_ROAD" and right.place_ref is None


class _Limits:
    """SpeedLimits double: records observe() calls; item_s from the real implementation (no store)."""

    def __init__(self, cps=(12.5, 80.0)):
        from ets2bot.speedlimits import SpeedLimits
        self.real = SpeedLimits(path=None)
        self.calls, self.cps = [], list(cps)

    def item_s(self, md, item, forward, xy):
        return self.real.item_s(md, item, forward, xy)

    def observe(self, item, v_limit, *, forward=None, s=None):
        self.calls.append((item, v_limit, forward, s))

    def change_points(self, item, forward):
        return list(self.cps)


def test_live_speed_limit_is_recorded_per_item_direction_and_s(md):
    """rd15 §2.4.3 source 1: each LIVE tick on a road item records nav_speed_limit at the truck's item
    arclength; the telemetry limit, the ref and the item's change points are published (posted_limit)."""
    import math
    t = live(snapshot_telemetry())
    t.nav_speed_limit = 90 / 3.6
    ctx = make_ctx(t, md=md)
    ctx.limits = lim = _Limits()
    est = O.StateEstimator(ctx)
    obs = est.update()
    ref = obs.place_ref
    assert obs.place == "ON_LANE" and ref.kind == "road" and ref.forward is not None
    s = float(lim.real.item_s(md, ref.item, ref.forward, (t.placement.x, t.placement.z))[0])
    assert lim.calls == [(ref.item, 90 / 3.6, ref.forward, s)] and math.isfinite(s)
    assert est.posted_limit == {"t": obs.t, "v_limit_now": 90 / 3.6, "item": ref.item, "kind": "road",
                                "forward": ref.forward, "s": s, "limit_change_points": [12.5, 80.0]}
    t.nav_speed_limit = 0.0                       # no limit shown: not recorded, published as None
    est.update()
    assert len(lim.calls) == 1 and est.posted_limit["v_limit_now"] is None
    t.nav_speed_limit = float("nan")
    est.update()
    assert len(lim.calls) == 1 and est.posted_limit["v_limit_now"] is None
    t.nav_speed_limit, t.paused = 90 / 3.6, 1     # paused: published, not recorded
    est.update()
    assert len(lim.calls) == 1 and est.posted_limit["v_limit_now"] == 90 / 3.6
    t.paused = 0
    psi = O.TAU * t.placement.heading             # 60 m ahead: the junction prefab
    t.placement.x, t.placement.z = t.placement.x - math.sin(psi) * 60.0, t.placement.z - math.cos(psi) * 60.0
    obs = est.update()
    assert obs.place_ref.kind == "prefab" and len(lim.calls) == 1        # no item arclength on a prefab
    assert est.posted_limit["s"] is None and est.posted_limit["item"] == obs.place_ref.item
    est.ctx.bridge.alive_flag = False             # no game: nothing published
    est.update()
    assert est.posted_limit is None


def test_speed_limit_record_reaches_speedlimits(md):
    """With the real SpeedLimits (no store): two readings on the same item and direction at different s
    with different limits give a recorded change point; a failing SpeedLimits is logged once, not raised."""
    import math
    from ets2bot.speedlimits import SpeedLimits
    t = live(snapshot_telemetry())
    ctx = make_ctx(t, md=md)
    ctx.limits = SpeedLimits(path=None)
    est = O.StateEstimator(ctx)
    t.nav_speed_limit = 90 / 3.6
    ref = est.update().place_ref
    psi = O.TAU * t.placement.heading
    t.placement.x, t.placement.z = t.placement.x - math.sin(psi) * 20.0, t.placement.z - math.cos(psi) * 20.0
    t.nav_speed_limit = 70 / 3.6
    obs = est.update()
    assert obs.place_ref.item == ref.item and obs.place_ref.forward == ref.forward
    cps = est.posted_limit["limit_change_points"]
    assert len(cps) == 1 and cps[0] == pytest.approx(est.posted_limit["s"])
    assert ctx.limits.change_points(ref.item, ref.forward) == cps

    class Broken:
        def item_s(self, *a):
            raise RuntimeError("no centre")

        def change_points(self, *a):
            return []

    ctx.limits = Broken()
    est.update()
    est.update()
    errs = [d for k, _, d in ctx.log.records if k == "error"]
    assert len(errs) == 1 and "item_s" in errs[0]["why"] and est.posted_limit["s"] is None


def test_at_mark_from_the_hud_and_kept_while_paused(md):
    """Telemetry at the destination yard's delivery spawn point, the HUD prompt read while LIVE."""
    import numpy as np
    from ets2bot import yard as Y
    uid = md.company_nodes("sanbuilders", "brussel")[0].prefab
    pf = md.prefabs[uid]
    sp = next(s for s in Y.desc_raw(pf.token)["spawnPoints"] if s.get("type") == 13)
    x, z = md.prefab_xform(pf)(np.array([[sp["x"], sp["y"]]]))[0]
    t = live(snapshot_telemetry())
    t.placement.x, t.placement.z = float(x), float(z)
    clock = SimClock()
    scr = TimedScreen(clock, 0.3, ["按如下按键处理运输任务 ： Enter"])
    est = O.StateEstimator(make_ctx(t, screen=scr, clock=clock, md=md))
    obs = est.update()
    assert (obs.place, obs.place_ref) == ("IN_COMPANY", (uid, True))      # no OCR while driving
    est.expect_screen({"HUD_DELIVER"})
    obs = est.update()
    assert obs.screen == "HUD_DELIVER" and (obs.place, obs.place_ref) == ("AT_MARK", (uid, True))
    t.paused = 1
    scr.show([])
    clock.t = 5.0
    obs = est.update()
    assert obs.screen == "PAUSE_EMPTY" and obs.place == "AT_MARK"


def test_rig_in_trigger_from_telemetry(md):
    """The recorded rig placed straight along the lay-by strip: telemetry -> rig geometry
    -> footprint -> RIG_IN_TRIGGER."""
    import math
    import numpy as np
    from ets2bot import rig
    from ets2bot.sim.rig import _configs
    pm = O.place_map(md)
    poly = next(p for p, q in pm.laybys if (q["x"], q["y"]) == (-20277.1953125, 3192.49609375))
    c = poly.mean(axis=0)
    _, ev = np.linalg.eigh(np.cov((poly - c).T))
    f = ev[:, -1]
    t = live(snapshot_telemetry())
    g = rig.geometry_from_telemetry(t, _configs(t))
    mid = 0.5 * (g.tractor_front + (-g.a - g.trailer_rear))           # rig middle ahead of the rear axle
    rear = c - f * mid
    z_rear = float(np.mean([t.wheel_pos[i][2] for i in range(t.wheel_count) if not t.wheel_steerable[i]]))
    yaw = math.atan2(-f[0], -f[1])
    t.placement.x, t.placement.z = rear + f * z_rear                     # placement = rear + f * z_rear
    t.placement.heading = yaw / O.TAU
    t.trailer[0].placement.heading = yaw / O.TAU
    est = O.StateEstimator(make_ctx(t, md=md))
    obs = est.update()
    assert obs.place == "IN_PARKING" and obs.rig_in_trigger and est.geom_error is None
    t.placement.x, t.placement.z = t.placement.x + f[0] * 5.0, t.placement.z + f[1] * 5.0
    assert not est.update().rig_in_trigger


# ------------------------------------------------------------------------------------- standstill (E5)
def _e5():
    from ets2bot import ident
    m = ident.load_standstill()
    if m.provisional or not isinstance(m.pedal_settle_s, dict):
        pytest.skip("E5 not identified (data/ident/standstill.json)")
    return m


def _stand_est(m, t=None):
    clock = SimClock()
    t = t if t is not None else live(snapshot_telemetry())
    t.speed, t.input_throttle, t.input_brake = 0.0, 0.0, 0.0
    est = O.StateEstimator(make_ctx(t, clock=clock), standstill_model=m)
    return est, t, clock


def _ss(est):
    return est.update().vehicle["standstill"]


def test_identified_e5_model_is_loaded_by_default():
    m = _e5()
    est = O.StateEstimator(make_ctx())
    assert est.standstill_model is not None and est.standstill_model.v_max == m.v_max
    assert est.standstill_model.pedal_settle_s == m.pedal_settle_s


def test_standstill_after_the_identified_settle_time():
    m = _e5()
    settle = max(m.pedal_settle_s["throttle"], m.pedal_settle_s["brake"])
    est, t, clock = _stand_est(m)
    assert _ss(est) is None                                     # released from this tick on: 0 s
    clock.t = settle / 2
    assert _ss(est) is None
    clock.t = settle
    assert _ss(est) is True
    v = est.last.vehicle
    assert v["pedal_released_s"]["throttle"] == pytest.approx(settle)
    t.speed = m.v_max                                           # |v| <= v_max
    assert _ss(est) is True
    t.speed = -m.v_max
    assert _ss(est) is True


def test_moving_only_with_the_pedals_settled():
    m = _e5()
    settle = max(m.pedal_settle_s.values())
    est, t, clock = _stand_est(m)
    t.speed = 4.0 * m.v_max
    assert _ss(est) is None                                     # not settled: no evidence of motion
    clock.t = settle
    assert _ss(est) is False                                    # settled and above v_max: moving


def test_a_reading_with_a_pedal_applied_is_no_evidence():
    m = _e5()
    est, t, clock = _stand_est(m)
    assert _ss(est) is None
    clock.t = max(m.pedal_settle_s.values())
    assert _ss(est) is True
    t.input_throttle, t.speed = 0.2, 4.0 * m.v_max              # throttle applied, one "moving" reading
    clock.t += 0.1
    assert _ss(est) is None
    t.input_throttle = 0.0                                      # released again: the throttle settles anew
    clock.t += m.pedal_settle_s["throttle"] / 2
    assert _ss(est) is None
    assert est.last.vehicle["pedal_released_s"]["throttle"] == 0.0
    clock.t += 2.0 * m.pedal_settle_s["throttle"]               # well past it (float sums of tick steps)
    t.speed = 0.0
    assert _ss(est) is True


def test_each_pedal_has_its_own_settle_time():
    m = _e5()
    st, sb = m.pedal_settle_s["throttle"], m.pedal_settle_s["brake"]
    est, t, clock = _stand_est(m)
    t.input_brake = 0.5
    _ss(est)
    clock.t = 10.0 * max(st, sb)                                # throttle long settled, brake applied
    assert _ss(est) is None
    t.input_brake = 0.0
    assert _ss(est) is None                                     # brake released from this tick on
    clock.t += sb / 2.0
    assert _ss(est) is None
    clock.t += sb
    assert _ss(est) is True


def test_paused_time_does_not_settle_the_pedals():
    m = _e5()
    settle = max(m.pedal_settle_s.values())
    est, t, clock = _stand_est(m)
    _ss(est)                                                    # LIVE, released at 0
    t.paused = 1
    for k in range(1, 4):
        clock.t = k * settle                                    # long pause
        assert _ss(est) is None
    t.paused = 0
    clock.t += settle / 2.0
    assert _ss(est) is None                                     # PAUSED -> LIVE: that interval does not count
    clock.t += settle / 2.0 + settle / 4.0
    assert _ss(est) is None                                     # 3/4 of the settle time LIVE
    clock.t += settle / 2.0
    assert _ss(est) is True
    t.paused = 1                                                # a settled standstill stays while paused
    clock.t += 1.0
    assert _ss(est) is True


def test_no_or_provisional_e5_model_gives_none():
    from ets2bot import ident
    est, t, clock = _stand_est(None)
    clock.t = 100.0
    assert _ss(est) is None
    prov = ident.StandstillModel({"v_max": 0.0, "pedal_settle_s": {"throttle": 0.0, "brake": 0.0}}, provisional=True)
    est, t, clock = _stand_est(prov)
    clock.t = 100.0
    assert _ss(est) is None


def test_standstill_restarts_when_the_game_is_not_running():
    m = _e5()
    est, t, clock = _stand_est(m)
    assert _ss(est) is None
    clock.t = max(m.pedal_settle_s.values())
    assert _ss(est) is True
    est.ctx.bridge.alive_flag = False
    clock.t += 0.1
    assert est.update().vehicle == {}
    est.ctx.bridge.alive_flag = True
    clock.t += 0.1
    assert _ss(est) is None


# ------------------------------------------------------------------------------------- unknown screens
def test_unknown_screen_text_is_in_the_observation_and_the_event_log():
    rows = ["匚 078 于 VD", "CL 胃田 ． /"]                    # OCR noise recorded by the live check
    est, ctx, clock, scr, log = _est(frame=rows)
    obs = est.update()
    assert obs.screen == "UNKNOWN_SCREEN"
    assert [ln.text for ln in obs.screen_lines] == rows
    rec = log.kinds("timing")[-1]
    assert rec["screen"] == "UNKNOWN_SCREEN" and [r[0] for r in rec["lines"]] == rows
    assert all(len(r) == 5 for r in rec["lines"])               # text, x, y, w, h (game px)
    scr.show(["维修保养"])
    clock.t = 10.0
    est.update()
    assert "lines" not in log.kinds("timing")[-1]               # classified reads carry no text


def test_unknown_screen_while_loading_keeps_its_text():
    t = snapshot_telemetry()
    est, ctx, clock, scr, log = _est(frame=["正在加载"], t=t)
    ctx.bridge.alive_flag = False
    obs = est.update()
    assert obs.process == "LOADING" and obs.screen == "UNKNOWN_SCREEN"
    assert [ln.text for ln in obs.screen_lines] == ["正在加载"]
    assert log.kinds("timing")[-1]["lines"][0][0] == "正在加载"


# ------------------------------------------------------------------------------------- tractor dims (§6.4 step 0)
def test_rig_geometry_takes_the_runs_tractor_box():
    """The footprint geometry's tractor comes from ctx.rig_dims (the runner's E7 tractor box), trailer
    dims from knowledge; the geometry is rebuilt when the run's tractor dims appear."""
    from ets2bot import rig
    t = live(snapshot_telemetry())
    tid = O._txt(O._trailer0(t).id) if O._trailer0(t) is not None and int(O._trailer0(t).connected) else ""
    kn = DictKnowledge({"trailer_dims": {tid: {"trailer_rear": 9.5, "tractor_rear": 0.1, "source": "E7 trailer"}}}
                       if tid else {})
    ctx = make_ctx(t, knowledge=kn)
    est = O.StateEstimator(ctx)
    base = rig.geometry_from_telemetry(t, ctx.bridge.configs(t))
    assert est._bodies(t) is not None
    assert est._geom.tractor_rear == pytest.approx(0.1 if tid else base.tractor_rear)
    rear = base.tractor_rear + 0.75                              # a box behind the rear tyre edge
    ctx.rig_dims = {"tractor_rear": rear, "source": "E7 tractor box (test)"}
    est._bodies(t)
    assert est._geom.tractor_rear == pytest.approx(rear)        # the run's box wins over a trailer record
    if tid:
        assert est._geom.trailer_rear == pytest.approx(9.5)
    assert est._dims(tid)["source"].endswith("E7 tractor box (test)")


def test_rig_geometry_passes_the_rd11_tractor_box_and_trailer_width():
    """rd11: ctx.rig_dims carries the tractor keys (tractor_front, tractor_rear, tractor_w, mirror_half;
    rd15: the mirrors' fore-aft extent mirror_rear, mirror_front) + source; a trailer record's width may be
    "w" (= trailer_w). All reach rig.geometry_from_telemetry, which rejects unknown keys; keys it does not
    take are not passed."""
    from ets2bot import rig
    t = live(snapshot_telemetry())
    tr = O._trailer0(t)
    tid = O._txt(tr.id) if tr is not None and int(tr.connected) else ""
    kn = DictKnowledge({"trailer_dims": {tid: {"w": 2.48, "trailer_rear": 9.5, "note": "not a dims key",
                                               "source": "E7 trailer"}}} if tid else {})
    ctx = make_ctx(t, knowledge=kn)
    base = rig.geometry_from_telemetry(t, ctx.bridge.configs(t))
    box = {"tractor_front": base.tractor_front - 0.2, "tractor_rear": base.tractor_rear + 0.75,
           "tractor_w": 2.44, "mirror_half": 1.42, "mirror_rear": base.tractor_front - 1.25,
           "mirror_front": base.tractor_front - 0.31, "source": "E7 tractor box (test)"}
    ctx.rig_dims = dict(box, unrelated=1.0)                      # a key outside the dims set is dropped
    est = O.StateEstimator(ctx)
    assert est._bodies(t) is not None, est.geom_error
    g = est._geom
    assert g.tractor_front == pytest.approx(box["tractor_front"])
    assert g.tractor_rear == pytest.approx(box["tractor_rear"])
    assert g.mirror_half == pytest.approx(1.42)
    assert (g.mirror_rear, g.mirror_front) == pytest.approx((box["mirror_rear"], box["mirror_front"]))
    assert g.w == pytest.approx(max(2.44, 2.48) if tid else 2.44)  # max(tractor body, trailer width)
    d = est._dims(tid)
    assert set(d) <= O._DIMS_KEYS and "unrelated" not in d and "note" not in d
    assert O._DIMS_KEYS == {"tractor_front", "tractor_rear", "tractor_w", "mirror_half", "mirror_rear",
                            "mirror_front", "trailer_front", "trailer_rear", "front_swing", "trailer_w", "w", "source"}
    assert {"mirror_rear", "mirror_front"} <= set(d)
