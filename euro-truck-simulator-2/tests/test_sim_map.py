"""ets2bot.sim on the real map: scenario sites, paved surface, metrics detection, stack session.

Test doubles stand in for the ident models (plumbing only, see test_sim_core).
"""
from __future__ import annotations

import math
import os

import numpy as np
import pytest

from ets2bot.sim import scenarios as S
from ets2bot.sim.metrics import footprint_points

from test_sim_core import _Lon, _Steer
from ets2bot.paths import TMP  # noqa: E402


@pytest.fixture(scope="module")
def md():
    return S.mapdata()


def _clear_start(scn):
    w = scn.world
    assert w.mapgeo.paved(w.plant.wheel_points()).all()
    fp = footprint_points([m for m, _ in w.player_polys()], (4.5 - w.geom.body.width) / 4.0)
    assert w.mapgeo.paved(fp).all()
    w.clock.sleep(0.1)
    assert not w.contacts


@pytest.mark.parametrize("sid", ["S1", "S3", "S4", "S6", "S8", "S10", "S12"])
def test_scenario_builds_on_paved_ground(md, sid):
    scn = S.build(sid, lon=_Lon(), steer=_Steer())
    _clear_start(scn)
    assert scn.goal_nodes and scn.goal_pose is not None


def test_s8_lights_from_prefab(md):
    scn = S.build("S8", lon=_Lon(), steer=_Steer(), state_at_start="red")
    lights = scn.world.traffic.lights
    assert lights and [d for _, d in lights[0].phases] == [15.0, 2.0, 23.0, 2.0]
    from ets2bot.ets2la_mem import LightState
    ours = next(lt for lt in lights if lt.id == 0)
    assert ours.state_at(scn.world.clock.now())[0] == LightState.RED


def _crossed(scn) -> dict:
    """{prefab uid: Light} of the lights with a stop line the scenario's nominal path crosses (lateral within
    the light's reach, travelling along the line's direction: the sim's red-light rule)."""
    from ets2bot.sim.traffic import Polyline
    pl = Polyline(np.asarray(scn.ref_path, float)[:, :2])
    out = {}
    for lt in scn.world.traffic.lights:
        for p0, d in lt.stop_lines():
            s, _ = pl.project(p0)
            q, tg = pl.at(s)
            if np.linalg.norm(q - p0) <= lt.reach and float(np.asarray(tg) @ d) > 0.0 and 0.0 < s < pl.length:
                out[lt.prefab_uid] = lt
    return out


def test_mapped_lights_on_the_s11_route(md):
    """architecture.md 6.1 "Signals in the sim" (rd34): S11's route crosses the stop lines of three signalised
    prefabs. Their lights are instantiated from the prefab descriptions with the phase the scenario states,
    and SimTraffic reports exactly the lights within the gathering range, which is at least the stopping
    distance bound."""
    from ets2bot.ets2la_mem import LightState
    from ets2bot.sim.traffic import SimTraffic
    first = 6467220074791436289
    scn = S.build("S11", lon=_Lon(), steer=_Steer(), lights=S.LightPlan("green", 0.0, at={first: ("red", 1.0)}))
    w = scn.world
    assert w.semaphore_range == pytest.approx(S.gathering_range_min(w)) and scn.params["light_range"] == w.semaphore_range
    rep = SimTraffic(w).semaphores()
    s = w.plant.s
    dist = [math.hypot(lt.pos[0] - s.x, lt.pos[1] - s.z) for lt in w.traffic.lights]
    assert len(rep) == min(40, sum(d <= w.semaphore_range for d in dist))
    assert all(math.hypot(r.world_position[0] - s.x, r.world_position[2] - s.z) <= w.semaphore_range + 1e-6
               for r in rep)
    # instantiated on approach: walk the source along the route as the rig would
    for x, z in np.asarray(scn.ref_path, float)[:, :2]:
        w.traffic.lights.extend(w.traffic.map_lights.new_near(float(x), float(z), w.traffic.lights))
    crossed = _crossed(scn)
    assert {first, 6320698426001981441, 6290930173698181756} <= set(crossed)
    st, rem = crossed[first].state_at(w.clock.now())
    assert st == LightState.RED and rem == pytest.approx(23.0 - 1.0)
    st2, _ = crossed[6320698426001981441].state_at(w.clock.now())
    assert st2 == LightState.GREEN


@pytest.mark.parametrize("sid", ["S1", "S8", "S11"])
def test_feed_range_states_rhat(md, sid):
    """rd39 (architecture.md 2.4.2, 6.1): each scenario states its feed's R̂, World.feed_range, exposed to the stack as
    SimTraffic.feed_range: every light within R̂ of the rear-axle centre is reported, no larger radius has that
    property, and at the default range the stack's report distance of the worst line, R̂ - tractor_front -
    light_line_max, is exactly the normal stop distance D (feed_range_min - tractor_front - light_line_max)."""
    import dataclasses
    from ets2bot.sim.plant import fwd
    from ets2bot.sim.traffic import SimTraffic
    scn = S.build(sid, lon=_Lon(), steer=_Steer())
    w = scn.world
    feed = SimTraffic(w)
    o = abs(float(w.geom.rear_axle_z))
    ra = w.plant.rear_axle()
    assert math.hypot(ra[0] - w.plant.s.x, ra[1] - w.plant.s.z) == pytest.approx(o)
    assert w.feed_range == pytest.approx(w.semaphore_range - o)
    assert feed.feed_range == w.feed_range == scn.params["feed_range"]
    assert w.feed_range == pytest.approx(S.feed_range_min(w))
    assert S.stack_tractor_front(w) >= float(w.geom.rear_axle_z) - float(w.geom.body.tractor_front)
    if w.traffic.map_lights is not None:          # lights along the route, as the rig would meet them
        for x, z in np.asarray(scn.ref_path, float)[:, :2]:
            w.traffic.lights.extend(w.traffic.map_lights.new_near(float(x), float(z), w.traffic.lights))
    assert w.traffic.lights
    lt0 = w.traffic.lights[0]
    f = fwd(w.plant.s.a)
    inside = dataclasses.replace(lt0, id=9001, pos=ra - f * (w.feed_range - 0.01))   # R̂ behind the rear axle
    beyond = dataclasses.replace(lt0, id=9002, pos=ra - f * (w.feed_range + 0.01))
    w.traffic.lights.extend([inside, beyond])
    rep = feed.semaphores()
    assert len(rep) < 40
    pos = np.array([[r.world_position[0], r.world_position[2]] for r in rep])
    for lt in w.traffic.lights:
        if math.hypot(lt.pos[0] - ra[0], lt.pos[1] - ra[1]) <= w.feed_range:
            assert np.min(np.hypot(*(pos - lt.pos).T)) < 1e-6, f"light {lt.key} within R̂ not reported"
    assert np.min(np.hypot(*(pos - beyond.pos).T)) > 1e-3       # just beyond R̂, straight behind: not gathered


def test_minor_and_major_lights_run_in_opposite_phases(md):
    """notes.md Limitations "Light phases": a prefab's minor-road (type 3) and major-road (type 4) signal groups
    run half a cycle apart, so the two are never non-red together (15/2/23/2), and the stated phase stays on
    the lowest-id group; MapLights places them the same way. S11's first prefab, un_1400p: group 0 = models 1
    and 2, major (our main road, both directions), group 1 = model 0, minor (the side road)."""
    from ets2bot.ets2la_mem import LightState
    first = 6467220074791436289
    lights = sorted(S.prefab_lights(md, first), key=lambda lt: (lt.id, lt.model))
    assert [(lt.id, lt.model, lt.desc_type) for lt in lights] == [(0, 1, S.SEM_MAJOR), (0, 2, S.SEM_MAJOR),
                                                                  (1, 0, S.SEM_MINOR)]
    S.plan_offsets(lights, "red", 1.0)
    ours, ours2, side = lights
    assert ours2.t_offset == ours.t_offset                           # one group, one clock
    cyc = sum(d for _, d in ours.phases)
    st, rem = ours.state_at(0.0)
    assert st == LightState.RED and rem == pytest.approx(22.0)
    assert side.t_offset == pytest.approx(ours.t_offset + cyc / 2.0)
    ts = np.arange(0.0, cyc, 0.01)
    go = lambda lt, t: lt.state_at(t)[0] != LightState.RED          # green, amber or red-amber
    assert not any(go(ours, t) and go(side, t) for t in ts)
    assert any(ours.state_at(t)[0] == LightState.GREEN for t in ts)
    assert any(side.state_at(t)[0] == LightState.GREEN for t in ts)
    ml = S.MapLights(md, S.LightPlan(at={first: ("red", 1.0)}), 50.0)
    placed = {(lt.id, lt.model): lt for lt in ml.new_near(float(ours.pos[0]), float(ours.pos[1]), [])
              if lt.prefab_uid == first}
    assert {k: lt.t_offset for k, lt in placed.items()} == pytest.approx(
        {(lt.id, lt.model): lt.t_offset for lt in lights})



@pytest.mark.parametrize("token", ["un_1400p", "un_14009", "un_1404p"])
def test_light_groups_are_the_record_ids(md, token):
    """notes.md Limitations "The parsed record id contradicts the index reading": a light's id is its record's
    `id` (data/map/ppd_semaphore_ids.json), the group a navCurve semaphoreId names. In these descriptions
    every stop line has a model of its own group nearer than any model of another group, and more than one
    record shares a group (the index reading gives each record its own)."""
    uid = next(u for u, pf in md.prefabs.items() if pf.token == token)
    lights = S.prefab_lights(md, uid)
    raw = S._desc_semaphores(token)
    assert all(lt.id == raw[lt.model]["id"] for lt in lights)
    assert len({lt.id for lt in lights}) < len(lights)
    for lt in lights:
        for p, _ in lt.stop_lines():
            own = min(float(np.linalg.norm(o.pos - p)) for o in lights if o.key == lt.key)
            other = [float(np.linalg.norm(o.pos - p)) for o in lights if o.key != lt.key]
            assert not other or own < min(other), (token, lt.id, p)


def test_light_range_and_opt_out(md):
    scn = S.build("S8", lon=_Lon(), steer=_Steer())
    r_min = S.gathering_range_min(scn.world)
    with pytest.raises(ValueError):
        S.build("S8", lon=_Lon(), steer=_Steer(), light_range=r_min - 1.0)
    assert S.build("S8", lon=_Lon(), steer=_Steer(), light_range=r_min + 50.0).world.semaphore_range == r_min + 50.0
    assert S.build("S8", lon=_Lon(), steer=_Steer(), no_lights=True).world.traffic.map_lights is None
    # S8 keeps its own un_1404p lights; the map source leaves that prefab to it
    w = scn.world
    w.traffic.sync_lights()
    own = [lt for lt in w.traffic.lights if lt.prefab_uid == S.SNAP_LIGHT_PREFAB]
    assert own and len({(lt.key, lt.model) for lt in own}) == len(own) == len(S.prefab_lights(md, S.SNAP_LIGHT_PREFAB))


def test_lane_path_paved(md):
    path, _ = S._lane_start(md, S.MW2, -1, 2000.0)
    assert S.mapgeo().paved(path).all()


def test_old_stack_session_is_sealed(md, tmp_path_factory):
    """The unchanged stack runs in the sim; real input is blocked and the data files are redirected."""
    from ets2bot import autopilot, winput
    from ets2bot.sim.session import InputBlocked, sim_session
    scn = S.build("S1", lon=_Lon(), steer=_Steer(), duration=5.0)
    real_stop = autopilot.STOP_FILE
    with sim_session(scn.world, name="pytest_seal"):
        assert autopilot.STOP_FILE != real_stop and autopilot.STOP_FILE.startswith(os.path.join(TMP, "sim"))
        with pytest.raises(InputBlocked):
            winput._send([])
        from ets2bot.shm import Bridge
        assert Bridge() is scn.world.bridge
    assert autopilot.STOP_FILE == real_stop
    from ets2bot.sim import runner
    rep = runner.run(S.build("S1", lon=_Lon(), steer=_Steer(), duration=5.0), runner.old_stack)
    assert rep["sim_time_s"] >= 5.0 and rep["distance_m"] > 0.0
    assert "metrics_error" not in rep and rep["ticks"] == rep["frames"]      # criteria: ametrics (P11)


def test_height_keeps_level_where_surfaces_overlap(md):
    """Near Brussels two levels (39.8 m and ~48 m node heights) overlap in plan (job_161017, t = 53 s):
    the rig stays on its own level; the nearest-geometry rule alone jumped 8.5 m within 3 m."""
    mg = S.mapgeo()
    a = 0.60117 * 2 * math.pi
    p = np.array([-23907.52, 5956.77]) + 3.0 * np.array([-math.sin(a), -math.cos(a)])
    assert mg.height(*p, ref=39.8) == pytest.approx(39.82, abs=0.05)
    assert mg.height(*p, ref=48.0) == pytest.approx(48.36, abs=0.05)
