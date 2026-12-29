"""A reported light is the prefab model whose map placement equals its model origin, exactly within float32
round-off (world.match_light_model); the lines it governs are its group's, the .ppd record id
(world.light_group, data/map/ppd_semaphore_ids.json). P7's S11 defect: the old fallback gave a light the
nearest stop line of its prefab over all approaches, and the description index named the wrong light: in
un_1400p the index gives the main road's group-0 lines the side road's minor light (record 0, group 1)."""
from __future__ import annotations

import math
from types import SimpleNamespace as NS

import numpy as np
import pytest

from ets2bot import rules as R
from ets2bot import world as WO
from ets2bot.contracts import StopLine
from ets2bot.world import WorldEstimator

from p5util import FixedClock

UN_1400P = 6467220074791436289        # S11 first light (our line at s 80.7, semaphore id 0)
UN_14009 = 6320698426001981441        # S11 second light (our line at s 218.4, semaphore id 0)


def _report(m, state=R.LIGHT_RED, rid=0, dx=0.0, flip=False):
    """The record the plugin gives for model m: sector-relative float32 position and rotation (local -Z
    along the model heading), state, id."""
    X, Z = m.x + dx, m.y
    cx, cz = math.floor(X / 512), math.floor(Z / 512)
    xr, zr = float(np.float32(X - cx * 512)), float(np.float32(Z - cz * 512))
    h = m.heading + (math.pi if flip else 0.0)
    a = math.atan2(-math.cos(h), -math.sin(h))                       # yaw whose local -Z is (cos h, sin h)
    q = [float(np.float32(c)) for c in (math.cos(a / 2), 0.0, math.sin(a / 2), 0.0)]
    return {"type": 1, "state": state, "time_remaining": 5.0, "id": rid, "x": xr, "z": zr, "cx": cx, "cz": cz,
            "qw": q[0], "qx": q[1], "qy": q[2], "qz": q[3], "world_position": (cx * 512 + xr, 0.0, cz * 512 + zr)}


class _TL:
    def __init__(self, recs):
        self.recs = recs

    def semaphores(self):
        return list(self.recs)


def _lines(md, uid):
    """{semaphoreId: [StopLine]}: the start of every first navCurve of a group (architecture.md 2.4.2), placed."""
    from ets2bot.sim import scenarios as SC
    pf = md.prefabs[uid]
    xf = md.prefab_xform(pf)
    out = {}
    for sid, ls in sorted(SC._desc_lines(pf.token).items()):
        out[sid] = [StopLine(100.0 + 10 * sid + k, uid, sid, tuple(float(v) for v in xf(np.array([p]))[0]))
                    for k, (p, _) in enumerate(ls)]
    return out


def _match(md, m, **kw):
    r = _report(m, **kw)
    return WO.match_light_model(md, (r["world_position"][0], r["world_position"][2]), (r["x"], r["z"]),
                                (r["qw"], r["qx"], r["qy"], r["qz"]), r["id"])


def _d(m, st):
    return math.hypot(m.x - st.pos[0], m.y - st.pos[1])


def _est(md):
    est = WorldEstimator(None, None, FixedClock(0.0))
    est.md = md
    return est


def test_un_1400p_each_light_governs_its_own_group(md):
    ms = WO.prefab_light_models(md, UN_1400P)
    lines = _lines(md, UN_1400P)
    pf = md.prefabs[UN_1400P]
    assert [WO.light_group(md, pf, k) for k in range(3)] == [1, 0, 0]        # not the description index
    # record 0 (minor, type 3) stands 3.50 m from the side road's line, 9.59 m from the main road's nearest
    assert min(_d(ms[0], st) for st in lines[1]) == pytest.approx(3.50, abs=0.01)
    assert min(_d(ms[0], st) for st in lines[0]) == pytest.approx(9.59, abs=0.01)
    assert [_match(md, m)[:3] for m in ms] == [("model", UN_1400P, 1), ("model", UN_1400P, 0),
                                               ("model", UN_1400P, 0)]
    # through the estimator: the main road's lines take the main road's lights, the side road's red is not ours
    route = NS(stops=sorted(lines[0] + lines[1], key=lambda st: st.s))
    sig, _ = _est(md).signals(_TL([_report(ms[0], R.LIGHT_RED), _report(ms[1], R.LIGHT_GREEN),
                                   _report(ms[2], R.LIGHT_GREEN)]), route, 0.0, 0.0, 10.0, np.array([ms[0].x, ms[0].y]))
    assert [g.match for g in sig] == ["model"] * 3
    assert set(sig[0].stops) == set(lines[1]) and set(sig[1].stops) == set(sig[2].stops) == set(lines[0])
    for st in lines[0]:
        assert all(g.state == R.LIGHT_GREEN for g in sig if R.governs(g, st))
    for st in lines[1]:
        assert [g.state for g in sig if R.governs(g, st)] == [R.LIGHT_RED]


def test_the_match_is_exact_to_float32_round_off(md):
    m = WO.prefab_light_models(md, UN_1400P)[1]
    r = _report(m)
    tol = WO.model_position_tolerance(m, (r["x"], r["z"]))
    assert tol < 1e-4                                                  # a tenth of a millimetre
    assert _match(md, m, dx=0.5 * tol)[0] == "model"
    assert _match(md, m, dx=2.0 * tol)[0] == "none"                   # no distance is picked: 2·tol is out
    assert _match(md, m, flip=True)[0] == "none"                      # the same spot facing the other way
    assert _match(md, m, rid=1)[0] == "id"                            # an id > 0 against the group: unmatched
    assert _match(md, m, rid=0)[0] == "model"                         # id 0 (traffic list too) says nothing


def test_un_14009_copies_on_one_pole_are_one_group(md, monkeypatch):
    ms = WO.prefab_light_models(md, UN_14009)
    lines = _lines(md, UN_14009)
    # record 0's placement is shared by records 3, 6, 9, 12, 16, 27 (record 20 stands there facing the other
    # way): all group 0, so the match is one group
    how, uid, g, ks = _match(md, ms[0])
    assert (how, uid, g) == ("model", UN_14009, 0) and [k for _, k in ks] == [0, 3, 6, 9, 12, 16, 27]
    assert _match(md, ms[1])[:3] == ("model", UN_14009, 0) and _match(md, ms[2])[:3] == ("model", UN_14009, 1)
    route = NS(stops=sorted(lines[0] + lines[1], key=lambda st: st.s))
    est = _est(md)
    sig, _ = est.signals(_TL([_report(ms[0], R.LIGHT_GREEN), _report(ms[2], R.LIGHT_RED)]), route, 0.0, 0.0,
                         10.0, np.array([ms[0].x, ms[0].y]))
    assert set(sig[0].stops) == set(lines[0]) and set(sig[1].stops) == set(lines[1])
    # two reports of one group that disagree: neither is believed
    sig, _ = est.signals(_TL([_report(ms[0], R.LIGHT_GREEN), _report(ms[3], R.LIGHT_RED)]), route, 1.0, 0.0,
                         10.0, np.array([ms[0].x, ms[0].y]))
    assert [g.match for g in sig] == ["conflict", "conflict"] and all(g.stops == () for g in sig)
    # under the description index the seven copies would be seven groups: nothing could tell which reported
    monkeypatch.setattr(WO, "light_group", lambda md_, pf, k: int(k))
    assert _match(md, ms[0])[0] == "ambiguous"


def test_a_pose_holding_two_groups_is_ambiguous(md):
    # greece_37007: records 2 and 5 share one placement but carry ids 0 and 20 (P7)
    uid = next(u for u, pf in md.prefabs.items() if pf.token == "greece_37007")
    ms = WO.prefab_light_models(md, uid)
    assert _d(ms[2], NS(pos=(ms[5].x, ms[5].y))) <= WO.model_position_tolerance(ms[2], (511.9, 511.9))
    how, _, _, ks = _match(md, ms[2])
    assert how == "ambiguous" and {k for _, k in ks} >= {2, 5}


def test_unknown_group_ids_leave_the_light_unmatched(md, monkeypatch):
    m = WO.prefab_light_models(md, UN_1400P)[1]
    monkeypatch.setattr(WO, "_PPD_IDS", {})                           # no id file: never the index
    assert _match(md, m)[0] == "nogroup"


def test_d_light_is_the_farthest_model_of_the_group(md):
    lines = _lines(md, UN_1400P)
    ms = WO.prefab_light_models(md, UN_1400P)
    WO._LIGHT_LINE.clear()
    for st in lines[0]:                                              # group 0: records 1 and 2
        d = WO.light_line_distance(md, st)
        assert d == pytest.approx(max(_d(ms[1], st), _d(ms[2], st)))
    assert max(WO.light_line_distance(md, st) for st in lines[0]) == pytest.approx(19.8, abs=0.05)
    WO._LIGHT_LINE.clear()
