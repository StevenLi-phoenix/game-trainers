"""P1 RigSteering (§2.3.1 decisions L1 and L3): the current rig's yaw gain L_eff(|v|) (nearest-mass prior
vs online estimate, narrower 95 % interval wins) and the C5 bound a_y,valid(v, rig)."""
from __future__ import annotations

import math

import numpy as np
import pytest

from ets2bot import rig


@pytest.fixture(scope="module")
def e3(models):
    st = models[0]
    if not (getattr(st, "kinematic", None) or {}).get("rigs"):
        pytest.skip("no E3 rigs in data/ident/kinematic.json")
    return st


def _rigs(st):
    return {k: v for k, v in st.kinematic["rigs"].items() if v.get("L_eff_by_speed")}


def test_prior_is_the_nearest_identified_rig_in_mass(e3, geom, ident_snapshot):
    rigs = _rigs(e3)
    for label, d in rigs.items():
        rs = rig.RigSteering(e3, geom, cargo_mass_kg=float(d["cargo_mass_kg"]))
        assert rs.prior.label == label and rs.prior_mass_key == "cargo_mass_kg"
    # the recorded job (ident snapshot) maps to the rig with the closest cargo mass
    m = float(ident_snapshot["job_cargo_mass"])
    best = min(rigs, key=lambda k: abs(float(rigs[k]["cargo_mass_kg"]) - m))
    assert rig.RigSteering(e3, geom, cargo_mass_kg=m).prior.label == best
    if len(rigs) > 1:
        with pytest.raises(ValueError, match="mass"):
            rig.RigSteering(e3, geom)


def test_L_eff_interpolation_convention(rig_steer):
    """Linear between band centres, constant beyond the outermost bands (§2.3.1 L1)."""
    p = rig_steer.prior
    np.testing.assert_allclose(rig_steer.L_eff(p.centres), p.L, rtol=1e-15)
    mid = 0.5 * (p.centres[0] + p.centres[1])
    assert rig_steer.L_eff(mid) == pytest.approx(0.5 * (p.L[0] + p.L[1]), rel=1e-15)
    assert rig_steer.L_eff(0.0) == p.L[0] and rig_steer.L_eff(-0.0) == p.L[0]
    assert rig_steer.L_eff(10 * p.centres[-1]) == p.L[-1]
    assert rig_steer.L_eff(-p.centres[3]) == pytest.approx(p.L[3], rel=1e-15)      # |v|
    v, d = np.array([1.0, 7.0, 25.0]), np.array([0.01, -0.02, 0.003])
    np.testing.assert_allclose(rig_steer.yaw_rate(v, d), v * np.tan(d) / rig_steer.L_eff(v), rtol=1e-15)


def test_prior_interval_is_the_envelope_of_all_rigs(rig_steer):
    p = rig_steer.prior
    lo, hi = rig_steer.L_eff_interval(p.centres)
    per = np.array([[np.interp(p.centres, r.centres, r.ci[:, 0]), np.interp(p.centres, r.centres, r.ci[:, 1])]
                    for r in rig_steer.rigs])
    np.testing.assert_array_equal(lo, per[:, 0].min(axis=0))
    np.testing.assert_array_equal(hi, per[:, 1].max(axis=0))
    assert np.all(lo <= p.ci[:, 0]) and np.all(hi >= p.ci[:, 1]) and np.all(lo <= p.L) and np.all(p.L <= hi)
    assert all(s == f"prior:{p.label}" for s in rig_steer.sources)


class _Online:
    """Stand-in for the E3 online estimator: per band (v_lo, v_hi) -> (L_eff, ci_lo, ci_hi) or None."""

    def __init__(self, table):
        self.table = table

    def estimate(self, v_lo, v_hi):
        return self.table.get((v_lo, v_hi))


def test_online_estimate_wins_where_its_interval_is_narrower(e3, geom, rig_steer):
    p = rig_steer.prior
    lo, hi = rig_steer.L_eff_interval(p.centres)
    w = hi - lo
    b_narrow, b_wide = p.bands[1], p.bands[-1]
    L_on = float(p.L[1]) + 0.25 * float(w[1])            # synthetic online values (test inputs)
    table = {b_narrow: (L_on, L_on - 0.25 * w[1], L_on + 0.25 * w[1]),        # half the prior width
             b_wide: (float(p.L[-1]) + 0.1, float(p.L[-1]) - w[-1], float(p.L[-1]) + w[-1])}   # twice
    rs = rig.RigSteering(e3, geom, cargo_mass_kg=float(p.cargo_mass_kg), online=_Online(table))
    assert rs.sources[1] == "online" and rs.L_eff(p.centres[1]) == pytest.approx(L_on, rel=1e-15)
    assert rs.sources[-1] == f"prior:{p.label}" and rs.L_eff(p.centres[-1]) == p.L[-1]
    assert all(s == f"prior:{p.label}" for i, s in enumerate(rs.sources) if i != 1)
    # refresh() picks up new online data
    table[p.bands[0]] = (float(p.L[0]), float(p.L[0]) - 0.1 * w[0], float(p.L[0]) + 0.1 * w[0])
    rs.refresh()
    assert rs.sources[0] == "online"


def test_a_y_valid_bound(e3, geom, rig_steer):
    """C5 (L3): the rig's own band value for an identified rig; band-wise minimum over the identified
    rigs for a new rig; the outermost band's value beyond the logged speeds."""
    rigs = _rigs(e3)
    vs = [0.5, 5.0, 15.0, 40.0]

    def band_value(d, v):
        bands = d["by_speed"]
        for b in bands:
            if abs(v) <= b["v"][1]:
                return b["a_y_valid"]
        return bands[-1]["a_y_valid"]
    for label, d in rigs.items():
        own = rig.RigSteering(e3, geom, cargo_mass_kg=float(d["cargo_mass_kg"]), rig_id=label)
        assert [own.a_y_valid_at(v) for v in vs] == [band_value(d, v) for v in vs]
    new = [rig_steer.a_y_valid_at(v) for v in vs]
    assert new == [min(band_value(d, v) for d in rigs.values()) for v in vs]
    np.testing.assert_array_equal(rig_steer.a_y_valid_at(np.array(vs)), new)


def test_without_e3_the_geometric_L_is_provisional(geom, classes, models):
    rs = rig.RigSteering(classes.ProvisionalSteering(), geom)
    assert rs.provisional and rs.kinematic_provisional and rs.a_y_valid_at(10.0) is None
    assert rs.L_eff(12.0) == geom.L and np.all(rs.L_eff(np.array([1.0, 20.0])) == geom.L)
    assert all(math.isnan(x) for x in rs.L_eff_interval(5.0))
    # the actuator is the wrapped model's
    st = models[0]
    rs2 = rig.RigSteering(st, geom, cargo_mass_kg=1.0)
    assert rs2.delay == st.delay and rs2.max_delta == st.max_delta
    assert rs2.k(5.0) == st.k(5.0) and rs2.c(5.0) == st.c(5.0)
