"""ets2bot.ident: API contract, inverse consistency, provisional fallback, provenance.

The properties tested hold for any map of the identified structure; the numbers themselves are
data (data/ident/*.json, docs/notes.md), not asserted here except through these properties.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import math
import os
import subprocess
import sys

import numpy as np
import pytest

from ets2bot import ident

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HAVE_LON = os.path.exists(ident.LON_FILE)
HAVE_ST = os.path.exists(ident.STEER_FILE)
HAVE_SS = os.path.exists(ident.STAND_FILE)
V = np.array([1.0, 3.0, 5.0, 10.0, 15.0, 20.0, 25.0])


@pytest.fixture(scope="module")
def lon():
    return ident.load_longitudinal()


@pytest.fixture(scope="module")
def st():
    return ident.load_steering()


# ------------------------------------------------------------------------------------- API shape
def test_signatures_exact():
    L, S = ident.LongitudinalModel, ident.SteeringModel
    assert list(inspect.signature(L.accel).parameters) == ["self", "v", "throttle", "brake", "mass_kg", "grade"]
    assert list(inspect.signature(L.inputs_for).parameters) == ["self", "a", "v", "mass_kg", "grade"]
    assert list(inspect.signature(L.a_max).parameters) == ["self", "v", "mass_kg", "grade"]
    assert list(inspect.signature(L.b_max).parameters) == ["self", "v", "mass_kg", "grade"]
    for m in (L.accel, L.inputs_for, L.a_max, L.b_max):
        ps = inspect.signature(m).parameters
        assert ps["mass_kg"].default is None and ps["grade"].default == 0.0
    assert list(inspect.signature(S.k).parameters) == ["self", "v"]
    assert list(inspect.signature(S.c).parameters) == ["self", "v"]
    assert list(inspect.signature(ident.load_longitudinal).parameters)[0] == "path"
    assert list(inspect.signature(ident.load_steering).parameters)[0] == "path"


def test_models_have_flags_and_attributes(lon, st):
    assert isinstance(lon.provisional, bool) and isinstance(st.provisional, bool)
    assert isinstance(st.delay, float) and st.delay >= 0.0
    assert isinstance(st.max_delta, float) and st.max_delta > 0.0
    assert isinstance(lon.accel(10.0, 0.5, 0.0), float)
    assert isinstance(st.k(10.0), float) and isinstance(st.c(10.0), float)


@pytest.mark.skipif(not (HAVE_LON and HAVE_ST), reason="identified files not present")
def test_identified_files_are_not_provisional(lon, st):
    assert not lon.provisional and not st.provisional


# ------------------------------------------------------------------------------------- longitudinal
def test_accel_monotone_in_inputs(lon):
    u = np.linspace(0.0, 1.0, 41)
    for v in V:
        a_t = lon.accel(np.full_like(u, v), u, np.zeros_like(u))
        a_b = lon.accel(np.full_like(u, v), np.zeros_like(u), u)
        assert np.all(np.diff(a_t) > 0.0), v
        assert np.all(np.diff(a_b) <= 1e-12), v


def test_amax_bmax_definitions(lon):
    for v in V:
        assert lon.a_max(v) == pytest.approx(lon.accel(v, 1.0, 0.0))
        assert lon.b_max(v) == pytest.approx(-lon.accel(v, 0.0, 1.0))
        assert lon.b_max(v) > 0.0
        # uphill: less acceleration, more deceleration
        assert lon.a_max(v, grade=0.05) < lon.a_max(v) < lon.a_max(v, grade=-0.05)
        assert lon.b_max(v, grade=0.05) > lon.b_max(v) > lon.b_max(v, grade=-0.05)


def test_inputs_for_inverts_accel(lon):
    for v in V:
        for g in (-0.04, 0.0, 0.04):
            lo, hi = -lon.b_max(v, grade=g), lon.a_max(v, grade=g)
            for a in np.linspace(lo, hi, 25)[1:-1]:
                thr, brk = lon.inputs_for(a, v, grade=g)
                assert 0.0 <= thr <= 1.0 and 0.0 <= brk <= 1.0 and thr * brk == 0.0
                assert lon.accel(v, thr, brk, grade=g) == pytest.approx(a, abs=1e-9)
            assert lon.inputs_for(hi + 1.0, v, grade=g) == (1.0, 0.0)
            assert lon.inputs_for(lo - 1.0, v, grade=g) == (0.0, 1.0)


def test_mass_scaling(lon):
    m_ref = lon.mass_ref_kg
    if not m_ref:
        pytest.skip("no reference mass")
    for v in V:
        assert lon.accel(v, 0.6, 0.0) == pytest.approx(lon.accel(v, 0.6, 0.0, mass_kg=m_ref))
        assert lon.a_max(v, mass_kg=1.5 * m_ref) < lon.a_max(v) < lon.a_max(v, mass_kg=0.7 * m_ref)
    # a lighter rig brakes harder at the same pedal (below the friction limit)
    assert lon.accel(10.0, 0.0, 0.1, mass_kg=0.7 * m_ref) < lon.accel(10.0, 0.0, 0.1)


def test_vectorised_matches_scalar(lon):
    v = np.array([2.0, 8.0, 16.0])
    a = lon.accel(v, 0.3, 0.0, None, np.array([0.0, 0.02, -0.03]))
    for i in range(3):
        assert a[i] == pytest.approx(lon.accel(float(v[i]), 0.3, 0.0, None, [0.0, 0.02, -0.03][i]))


@pytest.mark.skipif(not HAVE_LON, reason="identified longitudinal file not present")
def test_band95_positive_and_shaped(lon):
    u = np.linspace(0.0, 1.0, 11)
    h = lon.band95(np.full_like(u, 10.0), u, np.zeros_like(u), None, 0.0)
    assert h.shape == u.shape and np.all(np.isfinite(h)) and np.all(h > 0.0)
    assert lon.band95(10.0, 0.0, 0.5) > 0.0
    assert np.isfinite(lon.sigma_v(1.0)) and lon.sigma_v(1.0) > 0.0
    assert lon.sigma_a > 0.0


def test_frame_ages_recover_the_frame_tick_offset():
    """rd62: fit_longitudinal.frame_ages reconstructs the age of each logged position (tick time - the read
    frame's time) from frame-quantised positions on the logs' clock (1/64 s timer, ms rounding, cm positions).
    Synthetic drive: frames every F, ticks every 34 ms with jitter, the latest frame read at each tick. Every
    age is within its window, and on the stretch the error is far below the window."""
    sys.path.insert(0, os.path.join(REPO, "scripts", "ident"))
    import fit_longitudinal as FL  # noqa: PLC0415
    F = 1.0 / 60.0
    rng = np.random.default_rng(7)
    t_true = np.cumsum(np.r_[0.5, 0.034 + rng.uniform(-0.002, 0.002, 1500)])
    T = np.floor((t_true - 0.003) / F) * F                    # the latest frame, published 3 ms before
    v_of = lambda x: 12.0 + 0.2 * x                           # noqa: E731
    s_true = 12.0 * T + 0.1 * T * T
    t_log = np.round(np.floor(t_true / FL.LOG_T_QUANTUM_S) * FL.LOG_T_QUANTUM_S - 0.5, 3)
    d = {"t": t_log, "x": np.round(s_true, 2), "z": np.zeros_like(T), "v": np.round(v_of(T), 2)}
    a = FL.frame_ages(d, F)
    true_age = t_log - (T - 0.5)
    lo, hi = -FL.LOG_T_QUANTUM_S - 0.5e-3, F + 0.5e-3
    err = a - (true_age - np.median(true_age - a))                # the constant (publication latency) is not identified
    assert np.all((a >= lo - 1e-12) & (a <= hi + 1e-12))
    assert np.percentile(np.abs(err), 99) < 0.1 * (hi - lo)


@pytest.mark.skipif(not HAVE_LON, reason="identified longitudinal file not present")
def test_open_loop_error_bands(lon):
    """E4 open-loop errors (rd52): the speed and position bands are the published engaged tables' quantiles at
    their horizons (those with quantiles), linear between them, NaN outside."""
    tab = lon.spec.get("open_loop_position_error_m")
    if not tab:
        pytest.skip("no open-loop position error in the identified file")
    for which, key, band in (("speed", "open_loop_speed_error_m_s", lon.speed_error_band),
                             ("position", "open_loop_position_error_m", lon.position_error_band)):
        rows = lon.spec[key]["engaged"]
        hs = lon.error_horizons(which)
        assert np.all(np.diff(hs) > 0)
        assert sorted(hs.tolist()) == sorted(float(k.rstrip("s")) for k, r in rows.items() if "q025" in r)
        for h in hs:
            r = rows[f"{h:g}s"]
            assert band(float(h)) == (r["q025"], r["q975"])
        lo_, hi_ = band(0.5 * (hs[0] + hs[1]))
        r0, r1 = rows[f"{hs[0]:g}s"], rows[f"{hs[1]:g}s"]
        assert lo_ == pytest.approx(0.5 * (r0["q025"] + r1["q025"])) and hi_ == pytest.approx(0.5 * (r0["q975"]
                                                                                                     + r1["q975"]))
        assert all(math.isnan(x) for x in band(float(hs[-1]) + 1.0) + band(0.5 * float(hs[0])))
    # rd52: both errors reach beyond the fixed horizons, on the same runs' horizons
    assert np.array_equal(lon.error_horizons("position"), lon.error_horizons("speed"))
    assert lon.error_horizons("speed")[-1] > 10.0
    with pytest.raises(ValueError):
        lon.error_horizons("yaw")


# ------------------------------------------------------------------------------------- steering
def test_steering_tables(st):
    assert np.all(np.diff(st.v_pts) > 0)
    vs = np.linspace(0.0, 30.0, 61)
    assert np.all(np.isfinite(st.k(vs))) and np.all(np.isfinite(st.c(vs)))
    assert st.k(-5.0) == st.k(5.0)
    assert st.k(1e3) == pytest.approx(float(st.k_pts[-1]))       # constant beyond the last knot


@pytest.mark.skipif(not HAVE_ST, reason="identified steering file not present")
def test_kinematic_validity_loaded(st):
    assert st.a_y_valid is not None and st.a_y_valid > 0.0
    assert st.sigma_ay is not None and st.sigma_ay > 0.0
    L = st.L_eff(np.array([1.0, 10.0]))
    assert np.all(L > 0.0)
    assert st.yaw_rate(10.0, 0.0) == 0.0


# ------------------------------------------------------------------------------------- standstill
def test_standstill_api():
    ss = ident.load_standstill()
    assert isinstance(ss.provisional, bool) and isinstance(ss.v_max, float) and ss.v_max >= 0.0
    assert ss.is_standstill(0.0) is True and ss.is_standstill(1.0) is False
    assert ss.is_standstill(-ss.v_max) and not ss.is_standstill(np.nextafter(ss.v_max, 1.0))
    assert ss.is_standstill(np.array([0.0, 2 * ss.v_max + 1.0])).tolist() == [True, False]


@pytest.mark.skipif(not HAVE_SS, reason="identified standstill file not present")
def test_standstill_identified():
    ss = ident.load_standstill()
    assert not ss.provisional and ss.v_max > 0.0 and ss.n_samples > 0 and ss.n_runs > 0


# ------------------------------------------------------------------------------------- provisional
def test_provisional_fallback(monkeypatch, tmp_path):
    monkeypatch.setattr(ident, "LON_FILE", str(tmp_path / "missing_lon.json"))
    monkeypatch.setattr(ident, "STEER_FILE", str(tmp_path / "missing_st.json"))
    monkeypatch.setattr(ident, "STAND_FILE", str(tmp_path / "missing_ss.json"))
    lon_p, st_p, ss_p = ident.load_longitudinal(), ident.load_steering(), ident.load_standstill()
    assert lon_p.provisional and st_p.provisional and ss_p.provisional
    assert ss_p.v_max == 0.0
    assert st_p.max_delta == 0.65 and st_p.delay == 0.06
    assert lon_p.a_max(10.0) > 0.0 and lon_p.b_max(10.0) > 0.0
    with pytest.raises(FileNotFoundError):
        ident.load_longitudinal(str(tmp_path / "explicit_missing.json"))


# ------------------------------------------------------------------------------------- provenance
def _sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        h.update(f.read())
    return h.hexdigest()


@pytest.mark.parametrize("name", ["longitudinal.json", "steering.json", "kinematic.json", "standstill.json",
                                  "frame.json", "fuel.json", "travel_time.json"])
def test_provenance_matches_current_code_and_logs(name):
    """architecture.md §5: each json records its data hash and its code. A mismatch means the json is stale:
    rerun the script."""
    p = os.path.join(ident.DATA_DIR, name)
    if not os.path.exists(p):
        pytest.skip(f"{name} not present")
    with open(p, encoding="utf-8") as f:
        prov = json.load(f)["provenance"]
    for rel, digest in prov["scripts"].items():
        assert _sha(os.path.join(REPO, rel)) == digest, f"{rel} changed since {name} was written"
    logs_dir = os.path.join(REPO, "data", "logs")
    for log, d16 in prov["logs"].items():
        assert _sha(os.path.join(logs_dir, log))[:16] == d16, f"data/logs/{log} changed since {name} was written"
    for rel, digest in prov.get("inputs", {}).items():
        if rel.startswith("data/ident/"):        # inputs this package wrote (rig snapshot, longitudinal.json)
            assert _sha(os.path.join(REPO, rel)) == digest, f"{rel} changed since {name} was written"


# ------------------------------------------------------------------------------------- live script
def test_live_experiment_refuses_without_flag():
    r = subprocess.run([sys.executable, os.path.join(REPO, "scripts", "ident", "live_experiment.py"), "--exp", "E4"],
                       cwd=REPO, capture_output=True, text=True, timeout=60)
    assert r.returncode == 1 and "refusing" in r.stderr


# ------------------------------------------------------------------------------------- E3: L4 and online
@pytest.mark.skipif(not HAVE_ST, reason="identified steering file not present")
def test_a_y_valid_transferred_above_top_band(st):
    top_hi = st._ayv[-1][1]
    assert st.a_y_valid_at(top_hi + 5.0) == st._ayv[-1][2] and st.a_y_valid_extrapolated(top_hi + 5.0)
    assert not st.a_y_valid_extrapolated(top_hi - 1e-3) and st.a_y_valid_at(top_hi - 1e-3) is not None


@pytest.mark.skipif(not HAVE_ST, reason="identified steering file not present")
def test_intervals_widen_above_top_band(st):
    vc = float(st._leff_v[-1])
    w = [np.subtract(*st.L_eff_interval(vc + d))[()] * -1 for d in (0.0, 2.0, 4.0)]
    assert w[0] > 0 and w[2] - w[1] == pytest.approx(w[1] - w[0], rel=1e-9)   # linear growth
    assert st.L_eff(vc + 4.0) == pytest.approx(st.L_eff(vc))                   # value held constant
    vk = float(st.v_pts[-1])
    lo, hi = st.k_interval(vk + 10.0)
    assert lo >= 0.0 and hi > st.k_interval(vk)[1] and st.k_extrapolated(vk + 1.0)


def _synthetic_ticks(L_true, v, n, rng, dt=1 / 30, noise=2e-4):
    """Ticks of a rig whose yaw rate is v tan(delta) / L_true; heading noise (turns) on each tick."""
    t = np.arange(n) * dt
    delta = 0.02 * np.sin(2 * np.pi * t / 7.0) + 0.01 * np.sin(2 * np.pi * t / 2.3)
    psi = np.cumsum(np.r_[0.0, (v * np.tan(delta[:-1]) / L_true) * dt])
    hdg = (psi / (2 * np.pi) + noise * rng.standard_normal(n)) % 1.0
    return t, np.full(n, v), delta, hdg


@pytest.mark.skipif(not HAVE_ST, reason="identified steering file not present")
def test_online_recovers_L_and_interval(st):
    rng = np.random.default_rng(0)
    o = ident.OnlineE3(st)
    assert o.estimate(5.0, 15.0) == pytest.approx((np.nan,) * 3, nan_ok=True)        # no samples yet
    for tk in zip(*_synthetic_ticks(3.0, 10.0, 3000, rng)):
        o.update(*tk)
    L, lo, hi = o.estimate(5.0, 15.0)
    assert lo < 3.0 < hi and abs(L - 3.0) < 0.05
    assert all(np.isnan(o.estimate(20.0, 25.0)))
    n = o.n_samples()
    assert not o.update(o._win[-1][0], 10.0, 0.0, 0.0)                              # repeated frame ignored
    o.set_rig(("truck", "trailer", 1.0))
    assert o.n_samples() == 0 and all(np.isnan(o.estimate(5.0, 15.0))) and n > 0      # new rig resets


@pytest.mark.skipif(not HAVE_ST, reason="identified steering file not present")
def test_online_equals_offline_estimator(st):
    """Fed tick by tick, OnlineE3 gives the offline estimator's value on the same samples."""
    import csv
    path = os.path.join(REPO, "data", "logs", "job_170305.csv")
    if not os.path.exists(path):
        pytest.skip("log not present")
    with open(path, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    cols = {k: np.array([float(r[k]) for r in rows]) for k in ("t", "v", "delta", "hdg")}
    dt = np.diff(cols["t"])
    if np.any(dt <= 0) or np.any(dt > 3 * np.median(dt)):
        pytest.skip("log has gaps")
    o = ident.OnlineE3(st)
    for i in range(len(cols["t"])):
        o.update(cols["t"][i], cols["v"][i], cols["delta"][i], cols["hdg"][i])
    sm = ident.yaw_samples(cols["t"], cols["v"], cols["delta"], cols["hdg"])
    keep = sm["ok"] & ident.leff_sample_filter(sm["v"], sm["x"], sm["dmax"], o.L_ref, st.a_y_valid_at, st.max_delta)
    band = keep & (sm["v"] >= 8.0) & (sm["v"] <= 12.0)
    idx = np.flatnonzero(band)
    adj = np.r_[False, np.diff(sm["i"][idx]) == 1]
    off = ident.huber_inv_L(sm["x"][idx], sm["r"][idx], adj, tau_b=st.tau_inv_L(10.0))
    on = o.fit(8.0, 12.0)
    assert on["n"] == off["n"] and on["b"] == pytest.approx(off["b"], rel=1e-9)
    assert on["se_total"] == pytest.approx(off["se_total"], rel=1e-9)


@pytest.mark.skipif(not HAVE_ST, reason="identified steering file not present")
def test_online_a_y_guard_only_tightens(st):
    rng = np.random.default_rng(1)
    o = ident.OnlineE3(st, a_y_valid=10.0)
    t, v, d, _ = _synthetic_ticks(3.0, 20.0, 600, rng)
    hdg = rng.uniform(0.0, 1.0, len(t))                  # heading garbage: residuals far outside the budget
    for tk in zip(t, v, d, hdg):
        o.update(*tk)
    m = o.a_y_valid_measured(15.0, 25.0)
    assert m is not None and m >= 0.0
    assert o.a_y_valid_guard(15.0, 25.0, transferred=5.0) == pytest.approx(min(5.0, m))
    assert o.a_y_valid_guard(15.0, 25.0, transferred=m / 2 if m > 0 else 0.0) <= m
    clean = ident.OnlineE3(st)
    for tk in zip(*_synthetic_ticks(3.0, 10.0, 600, rng)):
        clean.update(*tk)
    assert clean.a_y_valid_measured(5.0, 15.0) is None and clean.a_y_valid_guard(5.0, 15.0, 1.2) == 1.2


# ------------------------------------------------------------------------------------- E11 frame period
def test_frame_periods_uses_consecutive_frames_only():
    frame = [10, 10, 11, 12, 14, 15, 16]
    rt = [0, 0, 16666, 33332, 66664, 83330, 83330]          # repeat dropped; skip 12->14; restart 15->16
    fp = ident.frame_periods(frame, rt)
    assert fp["period_s"] == pytest.approx([0.016666, 0.016666, 0.016666]) and fp["n_skipped"] == 1
    assert fp["n_nonpositive"] == 1


def test_frame_loader_and_record(monkeypatch, tmp_path):
    fr = ident.load_frame()
    assert isinstance(fr.provisional, bool)
    if os.path.exists(ident.FRAME_FILE):
        rec = fr.ui_timing_record()
        assert rec["max_s"] == fr.T_frame_max > 0 and rec["unit"] == "s" and rec["n"] == fr.n_frames
        with open(ident.FRAME_FILE, encoding="utf-8") as f:
            spec = json.load(f)
        assert fr.T_frame_max == max(spec["render_time_step_max_s"], spec["wall_clock_bound_s"] or 0.0)
    monkeypatch.setattr(ident, "FRAME_FILE", str(tmp_path / "missing.json"))
    pf = ident.load_frame()
    assert pf.provisional and pf.T_frame_max is None and pf.ui_timing_record() is None
    with pytest.raises(FileNotFoundError):
        ident.load_frame(str(tmp_path / "missing.json"))


# ------------------------------------------------------------------------------------- E9 fuel, E8 travel time
@pytest.mark.skipif(not os.path.exists(ident.FUEL_FILE), reason="fuel.json not present")
def test_fuel_model_shapes_and_physics():
    fm = ident.load_fuel()
    assert not fm.provisional
    v = np.array([5.0, 15.0, 25.0])
    for cargo in (0.0, 20_000.0):
        up, mn = fm.upper(v, cargo, 0.0), fm.mean(v, cargo, 0.0)
        assert up.shape == v.shape and np.all(up >= mn) and np.all(mn > 0)
    assert fm.upper(20.0, 30_000.0, 0.0) > fm.upper(20.0, 10_000.0, 0.0)          # heavier burns more
    assert fm.upper(20.0, 20_000.0, 0.05) > fm.upper(20.0, 20_000.0, 0.0) >= fm.upper(20.0, 20_000.0, -0.05)
    assert fm.mean(20.0, 20_000.0, 0.0, local_scale=3.0) == pytest.approx(
        fm.mean(20.0, 20_000.0, 0.0, local_scale=19.0) * 3.0 / 19.0)              # litres per world metre ~ scale
    assert isinstance(fm.upper(20.0, 20_000.0, 0.0), float)


def test_fuel_and_travel_provisional_fallback(monkeypatch, tmp_path):
    monkeypatch.setattr(ident, "FUEL_FILE", str(tmp_path / "missing.json"))
    monkeypatch.setattr(ident, "TRAVEL_FILE", str(tmp_path / "missing.json"))
    f, tt = ident.load_fuel(), ident.load_travel_time()
    assert f.provisional and tt.provisional and tt.bound(100.0) == 0.0 and tt.sigma_T == 0.0
    with pytest.raises(FileNotFoundError):
        ident.load_fuel(str(tmp_path / "missing.json"))


@pytest.mark.skipif(not os.path.exists(ident.TRAVEL_FILE), reason="travel_time.json not present")
def test_travel_time_model():
    tt = ident.load_travel_time()
    assert tt.sigma_T >= 0 and tt.bound(100.0) >= 0 and tt.bound(200.0) == pytest.approx(2 * tt.bound(100.0))


# ------------------------------------------------------------------------------------- E9 online
def _fuel_ticks(n, v=20.0, thr=0.5, dt=1 / 30):
    t = np.arange(n) * dt
    return t, np.full(n, v), np.full(n, thr), v * t


def test_ratio_running_sums_equal_array_estimator():
    rng = np.random.default_rng(3)
    x = rng.uniform(0.0, 1.0, 500)
    y = 0.3 * x + np.convolve(rng.standard_normal(520), np.ones(21) / 21, "valid") * 0.05   # correlated noise
    adj = np.ones(500, bool)
    adj[[0, 200, 201]] = False
    acc = ident._RatioAcc()
    for yi, xi, ai in zip(y, x, adj):
        acc.add(float(yi), float(xi), bool(ai))
    a, b = acc.estimate(), ident.ratio_estimate(y, x, adj)
    for k in ("R", "se", "q", "n_eff", "rho", "lo", "hi"):
        assert a[k] == pytest.approx(b[k], rel=1e-9), k


@pytest.mark.skipif(not (os.path.exists(ident.FUEL_FILE) and HAVE_LON), reason="fuel / longitudinal json not present")
def test_online_fuel_starts_at_prior_and_tightens_only():
    fm, lm = ident.load_fuel(), ident.load_longitudinal()
    o = ident.OnlineE9(fm, lm)
    v, g = np.array([10.0, 25.0]), np.array([0.0, 0.03])
    assert o.c_W() is None and o.a_acc() is None
    assert np.all(o.upper(v, 20_000.0, g, 19.0) == fm.upper(v, 20_000.0, g, 19.0))      # no data: the prior
    for c_true in (0.5 * fm.c_mean, 3.0 * fm.c_up):            # below the prior, and above its upper bound
        twin, o = ident.OnlineE9(fm, lm), ident.OnlineE9(fm, lm)
        for tk in zip(*_fuel_ticks(3000)):
            twin.update(tk[0], tk[1], tk[2], 0.0, x=tk[3], z=0.0, local_scale=19.0, cargo_kg=20_000.0)
            o.update(tk[0], tk[1], tk[2], 0.0, fuel=500.0 - c_true * twin.scaled_work_J, x=tk[3], z=0.0,
                     local_scale=19.0, cargo_kg=20_000.0)
        est = o.c_W()
        assert est["R"] == pytest.approx(c_true, rel=1e-9)
        U = o.c_upper()
        assert est["R"] <= U <= max(fm.c_up, est["R"])                 # tighten only; never below the observed
        if c_true > fm.c_up:
            assert U == pytest.approx(c_true, rel=1e-9)               # rises to the observed, no further
        else:
            assert U < fm.c_up
        a = o.a_acc()
        assert a["R"] <= o.a_acc_upper() <= max(fm.a_acc_up, a["R"])
        assert o.distance_m == pytest.approx(20.0 * 2999 / 30, rel=1e-9)
    n = o._c.n
    o.update(1000.0, 20.0, 0.5, 0.0, fuel=600.0, x=2e4, z=0.0)                         # refuel (and a break)
    o.update(1000.0, 20.0, 0.5, 0.0, fuel=599.0)                                       # repeated frame: ignored
    assert o._c.n == n
    o.set_rig(("truck", "trailer", 1.0))
    assert o.c_W() is None and o.a_acc() is None and o.distance_m == 0.0                # new rig resets


@pytest.mark.skipif(not (os.path.exists(ident.FUEL_FILE) and HAVE_LON), reason="fuel / longitudinal json not present")
def test_online_fuel_replays_the_six_drives():
    """The logged E9 drives fed tick by tick give the offline engine work, steady-state work, distance, c_W
    and a_acc (scripts/ident/fit_fuel.py), and a bound between the job's estimate and the prior."""
    sys.path.insert(0, os.path.join(REPO, "scripts", "ident"))
    import fit_fuel as FF
    import identlib as IL
    with open(ident.FUEL_FILE, encoding="utf-8") as f:
        spec = json.load(f)
    with open(ident.LON_FILE, encoding="utf-8") as f:
        lon_spec = json.load(f)
    drives = [d for d in spec["drives"] if "a_acc_m_s2" in d]
    if not all(os.path.exists(os.path.join(REPO, "data", "logs", d["file"])) for d in drives):
        pytest.skip("logs not present")
    segs = IL.load_logs(min_rows=30)
    IL.label_periods(segs, IL.periods(IL.load_snapshot()))
    IL.attach_grade(segs, verbose=False)
    snap = IL.load_snapshot() or {}
    refs = [(25.0, 20000.0, 0.0, 19.0), (25.0, float(snap.get("job_cargo_mass", 20000.0)), 0.0, None), (5.0, 0.0, 0.05, 3.0)]
    rep = FF.replay_online(segs, drives, spec, lon_spec, checkpoints=2, ref_states=refs)
    assert len(rep) == len(drives)
    for r, d in zip(rep, drives):
        for k in ("engine_work_J", "steady_work_J", "world_m", "c_W_l_per_J"):
            assert r[k] == pytest.approx(d[k], rel=1e-9), (d["file"], k)
        assert r["a_acc"]["R"] == pytest.approx(d["a_acc_m_s2"], rel=1e-9)
        assert r["a_acc"]["R"] <= r["a_acc_upper"] <= max(r["prior_a_acc_upper"], r["a_acc"]["R"])
        assert r["c_W_estimate"] is None and r["c_upper"] == r["prior_c_upper"]      # one fuel pair per drive
        od = r["in_sample"]["order"]                       # upper >= mean in every replayed state checked
        assert od["states"] > 0 and od["upper_lt_mean"] == 0 and od["min_upper_over_mean"] >= 1.0, (d["file"], od)


def test_online_fuel_mean_never_above_upper():
    """Prior-data conflict: a job whose c is far below the prior mean with se ~ tau_c. The precision-weighted
    mean alone would exceed the job's bound; mean() is held at the unlimited-horizon bound, so
    mean <= upper for every horizon and state. The same for a_acc."""
    o = ident.OnlineE9(ident.load_fuel(), ident.load_longitudinal())
    o.distance_m = 2000.0
    c_est = {"R": 0.5 * o.prior.c_mean, "se": o.tau_c, "q": 1.96, "lo": 0.0, "hi": 0.0, "n": 10, "n_eff": 10.0, "rho": 0.0}
    a_est = {"R": 0.0, "se": o.tau_a, "q": 1.96, "lo": 0.0, "hi": 0.0, "n": 10, "n_eff": 10.0, "rho": 0.0}
    o.c_W = lambda: c_est
    o.a_acc = lambda: a_est
    assert o._combine(o.prior.c_mean, o.tau_c, c_est) > o.c_upper(math.inf)           # the conflict is real
    assert o.c_mean() == pytest.approx(o.c_upper(math.inf))
    for hz in (None, 1.0, 2000.0, 1e6, math.inf):
        assert o.c_mean() <= o.c_upper(hz) and o.a_acc_mean() <= o.a_acc_upper(hz)
        for st in ((25.0, 20000.0, 0.0, 19.0), (3.0, 0.0, 0.08, 3.0), (15.0, 25956.0, -0.004, None)):
            assert float(o.mean(*st)) <= float(o.upper(*st, horizon_m=hz))



# ------------------------------------------------------------------------------------- E1 coverage, E1x
def _steercov():
    sys.path.insert(0, os.path.join(REPO, "scripts", "ident"))
    import steercov
    return steercov


def test_coverage_bin_test_median_rule():
    SC = _steercov()
    rng = np.random.default_rng(5)
    r = rng.standard_normal(1000) * 0.001
    bt = SC.bin_test(r, -0.002, 0.002)
    assert bt["inside_spread"] and bt["inside_median"]
    wide = rng.standard_normal(400) * 0.003                  # spread beyond the band, zero median
    bt = SC.bin_test(wide, -0.002, 0.002)
    assert bt["inside_median"] and not bt["inside_spread"]
    bt = SC.bin_test(r + 0.0025, -0.002, 0.002)              # biased: a gain error
    assert not bt["inside_median"] and not bt["inside_spread"] and bt["verdict"] == "fail" and bt["fail_median"]
    few = SC.bin_test(r[:SC.n_min_median() - 1] + 0.0025, -0.002, 0.002)  # too few samples: undecided, not fail
    assert few["verdict"] == "undecided" and not few["inside"] and not few["fail_median"] and not few["tested"]
    assert bt["inside"] == bt["inside_" + SC.PUBLISHED_RULE]
    rows, uv, alt = SC.u_bins(np.r_[np.linspace(0, 0.1, 800), np.linspace(0.1, 0.2, 200)],
                              r + np.r_[np.zeros(800), np.full(200, 0.0025)], -0.002, 0.002)
    assert uv <= 0.1 + 1e-9 and rows[0]["inside"] and alt["median"] <= 0.1 + 1e-9
    assert SC.PUBLISHED_RULE == "median"                     # architecture.md §2.3.1 L4 
    # a gain error on inputs of both signs: r = -g k u keeps a signed median of 0, the input-signed one moves
    u = np.where(np.arange(1000) % 2 == 0, 0.5, -0.5)
    rg = rng.standard_normal(1000) * 0.0005 - 0.0024 * np.sign(u)      # r = -g k u, |g k u| = 0.0024
    bs, bi = SC.bin_test(rg, -0.003, 0.003), SC.bin_test(SC.input_signed(rg, u), -0.003, 0.003)
    assert bs["inside_median"] and abs(bs["median"]) < abs(bi["median"])       # the signed median stays near 0
    bi2 = SC.bin_test(SC.input_signed(rg, u), -0.002, 0.002)
    assert bi2["verdict"] == "fail" and bi2["median"] == pytest.approx(-0.0024, abs=1e-4)
    # across a band edge: undecided (neither pass nor fail)
    x = np.r_[-0.0035, -0.001, 0.0, 0.0005, 0.001, 0.0015, 0.0018, 0.0019]
    assert SC.bin_test(x, -0.002, 0.002)["verdict"] == "undecided"
    # ident.median_rule (OnlineE1) is steercov's median test
    for n in (5, 6, 7, 12, 40, 97, 400):
        for shift in (0.0, 0.0015, 0.004):
            x = rng.standard_normal(n) * 0.001 + shift
            a_, b_ = ident.median_rule(x, -0.002, 0.002), SC.bin_test(x, -0.002, 0.002)
            assert a_["verdict"] == b_["verdict"] and a_["inside"] == b_["inside_median"]
            assert a_["failed"] == b_["fail_median"] and (n < 6 or a_["median_ci"] == b_["median_ci"])


def test_n_min_median_and_online_schedule():
    """architecture.md §4.1 (rd7): the median interval exists from n = ceil(log2(2/alpha)) = 6; a 'fail' (interval
    entirely outside the band) has probability <= alpha at every n >= 6 when the true median is inside;
    online test i at n_eff = 7 2^i, level alpha 2^-(i+1): the interval exists at each, the levels sum to
    <= alpha. The two-way reading ('not inside' = failed) has no such bound at small n."""
    SC = _steercov()
    from scipy.stats import binom
    a = 0.05
    assert SC.n_min_median() == ident.n_min_median() == 6
    assert 2 * 0.5 ** 5 > a >= 2 * 0.5 ** 6
    assert SC.n_min_median(a / 2) == ident.n_min_median(a / 2) == 7 == math.ceil(math.log2(4 / a))
    for n in range(6, 401):
        j = max(int(binom.ppf(a / 2, n, 0.5)), 1)
        assert binom.cdf(j - 1, n, 0.5) <= a / 2 + 1e-12          # P(X_(j) > median) <= alpha/2, each side
    tot = 0.0
    for i in range(12):
        n_i, a_i = ident.online_e1_test(i)
        assert n_i == 7 * 2 ** i and a_i == pytest.approx(a * 2.0 ** -(i + 1))
        assert 2 * 0.5 ** n_i <= a_i and n_i >= ident.n_min_median(a_i)
        tot += a_i
    assert tot <= a
    rng = np.random.default_rng(3)                              # no gain error, band = the 2.5-97.5 % quantiles
    for n in (6, 7, 11, 40):
        x = np.sort(rng.standard_normal((20000, n)), axis=1)
        j = max(int(binom.ppf(a / 2, n, 0.5)), 1)
        lo, hi = x[:, j - 1], x[:, n - j]
        q0, q1 = -1.959964, 1.959964
        fail = np.mean((lo > q1) | (hi < q0))
        not_inside = np.mean((lo < q0) | (hi > q1))
        assert fail <= a
        if n <= 11:
            assert not_inside > a                               # 'not passed' is not 'failed'


def test_kendall_crit_and_sen_upper_bound():
    """Sen (1968) one-sided 95 % upper bound of the Theil-Sen slope from the exact null distribution of
    Kendall's S: no bound below m = 4 (1/m! > alpha), at m = 4 the largest pairwise slope (S = -6, P = 1/24);
    P(S <= s_crit) <= alpha < P(S <= s_crit + 2) against brute force over all permutations; the bound covers
    the true slope with probability >= 95 % (Monte Carlo)."""
    import itertools
    SC = _steercov()
    assert SC.m_min_theil_sen() == 4 and SC.kendall_lower_crit(3)[0] is None
    assert SC.kendall_lower_crit(4) == (-6, pytest.approx(1 / 24))
    for m in (5, 6, 7):
        N = m * (m - 1) // 2
        S = [N - 2 * sum(1 for i in range(m) for j in range(i + 1, m) if p_[i] > p_[j])
             for p_ in itertools.permutations(range(m))]
        sc, pc = SC.kendall_lower_crit(m)
        assert pc == pytest.approx(np.mean(np.array(S) <= sc)) and pc <= 0.05 < np.mean(np.array(S) <= sc + 2)
    x = np.array([0.1, 0.2, 0.4, 0.7])
    ts = SC.theil_sen_upper(x, np.array([1.0, 1.3, 1.1, 2.0]))
    i, j = np.triu_indices(4, 1)
    sl = (np.array([1.0, 1.3, 1.1, 2.0])[j] - np.array([1.0, 1.3, 1.1, 2.0])[i]) / (x[j] - x[i])
    assert ts["upper"] == pytest.approx(sl.max()) and ts["slope"] == pytest.approx(np.median(sl))
    assert SC.theil_sen_upper(x[:3], np.ones(3))["upper"] is None
    rng = np.random.default_rng(21)
    for m in (4, 8, 13):
        hit = [SC.theil_sen_upper(xx, 0.3 * xx + rng.normal(0, 0.1, m))["upper"] >= 0.3
               for xx in (np.sort(rng.uniform(0, 1, m)) for _ in range(1500))]
        assert np.mean(hit) >= 0.95 - 0.015


def test_geyer_tau_on_ar1_with_gaps():
    """Geyer's initial positive sequence estimate of tau_int on AR(1) runs with 30 % of the ticks missing:
    (1 + phi)/(1 - phi) within 10 %; runs do not pair across their ends; stride = ceil(tau_int)."""
    SC = _steercov()
    rng = np.random.default_rng(8)
    for phi in (0.0, 0.3, 0.6):
        xs, sg, tk = [], [], []
        for k in range(20):
            e = rng.standard_normal(3000)
            x = np.zeros(3000)
            for i in range(1, 3000):
                x[i] = phi * x[i - 1] + e[i]
            xs.append(x + 5.0 * k)                              # per-run offsets: pairs across runs would show
            sg.append(np.full(3000, k))
            tk.append(np.arange(3000))
        x, sg, tk = np.concatenate(xs), np.concatenate(sg), np.concatenate(tk)
        m = rng.random(len(x)) < 0.7
        g = SC.geyer_tau(x[m] - np.repeat(5.0 * np.arange(20), 3000)[m], sg[m], tk[m])
        assert g["tau"] == pytest.approx((1 + phi) / (1 - phi), rel=0.1) and g["converged"]
        assert SC.stride_of(g["tau"]) == math.ceil(g["tau"])
    assert SC.stride_of(0.7) == 1
    run, tick = SC.run_ticks(np.r_[np.arange(10) * 0.03, 2.0 + np.arange(5) * 0.03])
    assert list(run[:9]) == [0] * 9 and run[9] == -1 and list(tick[10:]) == [0, 1, 2, 3]
    assert list(SC.thin(np.arange(7), 3)) == [True, False, False, True, False, False, True]


def test_h1_theil_sen_and_u_lim_rule():
    """h1 (architecture.md §2.3.1 L4, decision): per bin with n_eff >= 40 the half-band H_b = (q97.5 -
    q2.5)/2 at the bin's median |u|; h1 = max(0, Sen's upper bound of the Theil-Sen slope), from >= 4 bins.
    On a half-band 0.002 + s1 |u| the bound lies above s1 and the Theil-Sen slope near it; on a flat
    half-band h1 is near 0, never negative; fewer than 4 bins give none. u_lim = 1 without a failing bin above
    the coverage, else the lowest failing bin's lower edge (a gain error in the top 5 % of |u|)."""
    SC = _steercov()
    rng = np.random.default_rng(11)
    n = 20000
    u = rng.uniform(0.0, 0.5, n)
    s1 = 0.01
    r = rng.standard_normal(n) * (0.002 + s1 * u) / 1.959964      # 95 % half-band = 0.002 + s1 |u|
    q0, q1 = np.percentile(r, [2.5, 97.5])
    rows, uv, alt = SC.u_bins(u, r, q0, q1)
    he = SC.h1_theil_sen(rows)
    ent = [b_ for b_ in rows if b_["n_eff"] >= SC.n_min_band()]
    assert he["n_bins"] == len(ent) >= 4 and he["h1"] == he["upper"] >= he["slope"]
    assert he["slope"] == pytest.approx(s1, rel=0.3) and he["h1"] >= s1
    for b_ in ent:
        q = np.percentile(r[(u >= b_["abs_u_exact"][0]) & (u <= b_["abs_u_exact"][1])], [2.5, 97.5])
        assert b_["half_band"] == pytest.approx((q[1] - q[0]) / 2) and b_["abs_u_exact"][0] <= b_["abs_u_median_eff"]
    pts = he["points"]
    assert [p_[0] for p_ in pts] == sorted(p_[0] for p_ in pts)
    flat = SC.h1_theil_sen(SC.u_bins(u, rng.standard_normal(n) * 0.002, q0, q1)[0])
    assert flat["h1"] is not None and 0.0 <= flat["h1"] < 0.25 * s1
    few = [dict(b_, half_band=None) if i_ >= 3 else b_ for i_, b_ in enumerate(rows)]
    assert SC.h1_theil_sen(few)["h1"] is None and SC.h1_theil_sen(few)["n_bins"] == 3
    small = SC.u_bins(u[:300], r[:300], q0, q1)[0]                  # 30 samples per bin: no H_b
    assert all(b_["half_band"] is None for b_ in small if b_["n_eff"] < 40)
    assert SC.u_lim_rule(rows, alt["median"]) == (1.0, None)
    rb = r + np.where(u > np.percentile(u, 95), 0.01, 0.0)
    rows_b, _, alt_b = SC.u_bins(u, rb, q0, q1)                     # the band from the unbiased residual
    ul, bb = SC.u_lim_rule(rows_b, alt_b["median"])
    assert bb is not None and ul == pytest.approx(alt_b["median"]) and ul <= np.percentile(u, 95) + 1e-9
    assert [b_ for b_ in rows_b if b_["abs_u_exact"] == bb][0]["verdict"] == "fail"


def test_h1_at_fallback(st):
    """SteeringModel.h1_at (architecture.md §2.3.1 L4): a band's own h1 where it has one; elsewhere k(v) max h1/k
    over the rig's bands (h1 / min k over each band); a rig without one takes the identified rigs' maximum
    (other_rigs h1_over_k_max); None only when no rig has one."""
    bands = [{"v": [0.0, 2.0], "h1": None}, {"v": [2.0, 4.0], "h1": 0.05}, {"v": [4.0, 6.0], "h1": 0.02},
             {"v": [6.0, 8.0], "h1": None}]
    spec = dict(st.spec, v_pts=[0.0, 2.0, 4.0, 6.0, 8.0], k_pts=[0.3, 0.28, 0.25, 0.2, 0.18],
                coverage={"bands": [dict(b_, h95=0.01, u_valid=1.0, u_lim=1.0) for b_ in bands]},
                other_rigs={"A": {"h1_over_k_max": 0.9}})
    m = ident.SteeringModel(spec)
    rho = max(0.05 / 0.25, 0.02 / 0.2)
    assert [x[2] for x in m.h1_over_k()] == pytest.approx([0.05 / 0.25, 0.02 / 0.2])
    assert m.h1_over_k_max() == (pytest.approx(rho), "rig")
    assert m.h1_at(3.0) == pytest.approx(0.05) and m.h1_at(5.0) == pytest.approx(0.02)
    assert m.h1_at(1.0) == pytest.approx(rho * float(m.k(1.0)))
    assert m.h1_at(7.0) == pytest.approx(rho * float(m.k(7.0)))
    assert m.h1_at(20.0) == pytest.approx(rho * 0.18)                     # held above the top band
    none = ident.SteeringModel(dict(spec, coverage={"bands": [dict(b_, h1=None, h95=0.01, u_valid=1.0, u_lim=1.0)
                                                               for b_ in bands]}))
    assert none.h1_over_k_max() == (pytest.approx(0.9), "identified rigs")
    assert none.h1_at(5.0) == pytest.approx(0.9 * float(none.k(5.0)))
    assert ident.SteeringModel(dict(spec, coverage={}, other_rigs={})).h1_at(5.0) is None
    assert ident.provisional_steering().h1_at(5.0) is None
    if st.coverage_bands and any(b_.get("h1") is not None for b_ in st.coverage_bands):
        for b_ in st.coverage_bands:
            vm = 0.5 * (b_["v"][0] + b_["v"][1])
            h = st.h1_at(vm)
            assert h is not None and h >= 0.0
            if b_.get("h1") is None:
                assert h == pytest.approx(st.h1_over_k_max()[0] * float(st.k(vm)))


def test_undecided_bin_above_coverage_leaves_u_lim_at_1(st, tmp_path):
    """architecture.md §2.3.1 L4 (rd8): only 'fail' lowers u_lim. A bin above the coverage whose median interval
    crosses the band edge (or has fewer than 6 effective samples) is undecided: u_lim stays 1 offline
    (steer_coverage -> SteeringModel.u_lim_at), in E1x (write_e1x -> load_steering) and online (OnlineE1)."""
    SC = _steercov()
    rng = np.random.default_rng(12)
    n = 4000
    u = np.r_[rng.uniform(0.0, 0.6, n), np.linspace(0.6, 1.0, 100)]
    # above 0.6: half the residuals beyond the band's lower edge, half at 0: the median interval spans both
    r = np.r_[rng.standard_normal(n) * 0.008, np.where(np.arange(100) % 2 == 0, -0.03, 0.0) + rng.standard_normal(100) * 1e-4]
    v = np.full(len(u), 5.0)
    cov = SC.steer_coverage(v, u, r, np.array([4.34, 7.45]))
    b = cov["bands"][0]
    above = [x for x in b["bins"] if x["abs_u_exact"][0] >= b["u_valid"] - 1e-12]
    und = [x for x in above if x["verdict"] == "undecided" and x["tested"]]
    assert b["u_valid"] < 1.0 and und and not [x for x in b["bins"] if x["verdict"] == "fail"]
    top = und[0]
    assert top["median_ci"][0] < b["bin_band"][0] < top["median_ci"][1]          # across the edge
    assert b["u_lim"] == 1.0 and b["u_lim_failing_bin"] is None
    spec = dict(st.spec, coverage=cov)
    m = ident.SteeringModel(spec)
    assert m.u_lim_at(5.0) == 1.0 and m.u_cov_at(5.0) == pytest.approx(b["u_valid"]) and b["u_valid"] < 1.0
    # E1x: an undecided result is recorded, not invalid
    sys.path.insert(0, os.path.join(REPO, "scripts", "ident"))
    import live_experiment as LE
    if True:
        td = str(tmp_path)
        sp = os.path.join(td, "steering.json")
        with open(sp, "w", encoding="utf-8") as f:
            json.dump(spec, f)
        res = [{**top, "v": [4.34, 7.45], "abs_u": [b["u_valid"], 1.0], "admitted": False, "u_valid": None}]
        cur = LE.write_e1x(res, "synthetic", path=os.path.join(td, "e1x.json"))
        assert not cur["invalid"] and len(cur["undecided"]) == 1
        assert ident.load_steering(sp).u_lim_at(5.0) == 1.0
        res[0]["verdict"] = "fail"
        LE.write_e1x(res, "synthetic", path=os.path.join(td, "e1x.json"))
        assert ident.load_steering(sp).u_lim_at(5.0) == pytest.approx(b["u_valid"])


@pytest.mark.skipif(not HAVE_ST, reason="identified steering file not present")
def test_h95_and_u_valid_by_band(st):
    bands = st.spec.get("coverage", {}).get("bands")
    if not bands:
        pytest.skip("steering.json has no coverage")
    for b in bands:
        vm = 0.5 * (b["v"][0] + b["v"][1])
        assert st.h95_at(vm) == pytest.approx(b["h95"]) and st.u_valid_at(vm) == pytest.approx(b["u_valid"])
        assert 0.0 <= st.u_valid_at(vm) <= 1.0 and st.h95_at(vm) > 0.0
    top = bands[-1]
    assert st.u_valid_at(top["v"][1] + 8.0) == pytest.approx(top["u_valid"]) and st.u_valid_extrapolated(top["v"][1] + 8.0)
    assert st.h95_at(top["v"][1] + 8.0) == pytest.approx(top["h95"])
    st2 = ident.load_steering()
    st2._e1x = [(top["v"][1], 30.0, min(1.0, top["u_valid"] + 0.05))]         # an E1x admission raises it
    assert st2.u_valid_at(top["v"][1] + 1.0) == pytest.approx(min(1.0, top["u_valid"] + 0.05))
    assert st2.u_valid_at(0.5 * (top["v"][0] + top["v"][1])) == pytest.approx(top["u_valid"])
    # h1 and u_lim (architecture.md §2.3.1 L4): the band values, held above the top band; u_lim = 1 unless a bin
    # above u_cov failed the median rule; an E1x failure lowers it to the failed bin's lower edge
    for b in bands:
        vm = 0.5 * (b["v"][0] + b["v"][1])
        h1 = st.h1_at(vm)
        assert (b.get("h1") is None and (h1 is None or h1 == pytest.approx(st.h1_over_k_max()[0] * float(st.k(vm)))))\
            or (h1 == pytest.approx(b["h1"]) and h1 >= 0.0)
        assert st.u_lim_at(vm) == pytest.approx(b["u_lim"])
        assert b["u_lim"] == 1.0 or (b["u_lim_failing_bin"][0] == b["u_lim"] and b["u_lim"] >= b["u_valid"])
        above = [x for x in b["bins"] if x["abs_u_exact"][0] >= b["u_valid"] - 1e-12]
        assert (b["u_lim"] < 1.0) == any(x["verdict"] == "fail" for x in above)      # only 'fail' lowers it
        assert b["stride"] == max(1, math.ceil(b["tau_int"] - 1e-9)) and b["n_eff"] <= b["n"]
        assert all(x["n_eff"] <= x["n_raw"] and x["n"] == x["n_eff"] for x in b["bins"])
        assert st.u_cov_at(vm) == st.u_valid_at(vm)
    assert st.u_lim_at(top["v"][1] + 8.0) == pytest.approx(top["u_lim"])
    if top.get("h1") is not None:
        assert st.h1_at(top["v"][1] + 8.0) == pytest.approx(top["h1"])
    st2._e1x_invalid = [(top["v"][0], top["v"][1], 0.3)]
    assert st2.u_lim_at(0.5 * (top["v"][0] + top["v"][1])) == pytest.approx(min(top["u_lim"], 0.3))
    assert ident.provisional_steering().u_lim_at(10.0) == 1.0


def _e1x_log(st, v, du, n_doublets, gain=1.0, dt=0.031, sub=64, m=None):
    """Synthetic E1x log: doublets +du/-du of m decision steps each (the programme's hold_steps), the plant
    delta' = -gain k u(t - t_d) - c delta."""
    k, c, d = float(st.k(v)), float(st.c(v)), st.delay
    m = m if m is not None else int(math.ceil(d / dt - 1e-12)) + 1
    period = 2 * m * dt + 0.5
    T = n_doublets * period
    t = np.arange(0.0, T, dt)
    ph = np.mod(t, period)
    u = np.where(ph < m * dt - 1e-9, du, np.where(ph < 2 * m * dt - 1e-9, -du, 0.0))
    h = dt / sub
    tf = np.arange(0.0, T, h)
    idx = np.floor((tf - d) / dt).astype(int)                       # the logged command, zero-order hold, delayed
    uf = np.where(idx < 0, 0.0, u[np.clip(idx, 0, len(u) - 1)])
    de = np.zeros(len(tf))
    for i in range(1, len(tf)):
        de[i] = de[i - 1] + h * (-gain * k * uf[i - 1] - c * de[i - 1])
    delta = np.interp(t, tf, de)
    return {"t": t, "speed": np.full(len(t), v), "cmd_steer": u, "delta": delta}


@pytest.mark.skipif(not HAVE_ST, reason="identified steering file not present")
def test_e1x_admits_a_linear_bin_and_rejects_a_gain_error(st):
    bands = st.spec.get("coverage", {}).get("bands")
    if not bands:
        pytest.skip("steering.json has no coverage")
    sys.path.insert(0, os.path.join(REPO, "scripts", "ident"))
    import live_experiment as LE
    top = bands[-1]
    v = top["v"][1] + 5.0
    uv = st.u_valid_at(v)
    du = min(1.0, uv + 0.1)
    stride = int(top["stride"])
    mh = max(math.ceil(st.delay / 0.031 - 1e-12) + 1, stride + 1)
    step = {"kind": "e1x", "band": [top["v"][1], 30.0], "u_valid": uv, "u": du, "q": top["bin_band"],
            "stride": stride}
    ok = LE.evaluate_e1x(_e1x_log(st, v, du, 120, m=mh), st, [step])[0]
    bad = LE.evaluate_e1x(_e1x_log(st, v, du, 120, gain=2.0, m=mh), st, [step])[0]
    assert ok["n"] >= _steercov().n_min_median() and ok["admitted"] and ok["u_valid"] == du and ok["verdict"] == "pass"
    assert not bad["admitted"] and bad["u_valid"] is None and bad["verdict"] == "fail"
    prog = LE.programme_e1x(st, 25.0, ident.load_t_loop())
    assert all(p_["u"] > p_["u_valid"] and p_["u"] <= 1.0 for p_ in prog)
    for p_ in prog:
        assert p_["hold_steps"] == max(math.ceil(st.delay / p_["dt"] - 1e-12) + 1, p_["stride"] + 1)
        assert p_["n_eff_per_half"] == (p_["hold_steps"] - 1) // p_["stride"] >= 1
        assert p_["n"] * 2 * p_["n_eff_per_half"] >= _steercov().n_min_median()
    one = LE.evaluate_e1x(_e1x_log(st, v, du, 120, m=1), st, [step])[0]       # one step per half: no clean sample
    assert one["n"] < ok["n"]
    for p_ in prog:
        assert p_["infeasible"] == LE.e1x_doublet_ok(st, p_["v_start"], p_["u"], 0.0, 0.0, p_)
    feas = [p_ for p_ in prog if not p_["infeasible"]]
    assert feas
    s0 = feas[-1]
    assert LE.e1x_doublet_ok(st, s0["v_start"], s0["u"], 0.0, 0.0, s0) == ""
    assert LE.e1x_doublet_ok(st, s0["v_start"], s0["u"], 0.0, LE.E_MAX, s0).startswith("C1")
    assert "> 1" in LE.e1x_doublet_ok(st, s0["v_start"], 0.6, 0.6, 0.0, s0)



# ------------------------------------------------------------------------------------- E1 online
def test_online_e1_replays_the_offline_samples(st):
    """A logged drive fed tick by tick gives the offline E1 samples (fit_steering.assemble) and residuals."""
    sys.path.insert(0, os.path.join(REPO, "scripts", "ident"))
    import fit_steering as FS
    import identlib as IL
    files = (st.spec.get("data") or {}).get("files") or []
    if not files or not os.path.exists(os.path.join(REPO, "data", "logs", files[-1])):
        pytest.skip("logs not present")
    segs = [sg for sg in IL.load_logs(min_rows=30) if sg.file == files[-1]]
    o = ident.OnlineE1(st, keep_samples=True)
    for sg in segs:
        o.update(0.0, 0.0, 0.0, 0.0, paused=True)
        d = sg.d
        for i in range(len(d["t"])):
            o.update(d["t"][i], d["v"][i], d["steer"][i], d["delta"][i])
    X = FS.assemble(segs, st.delay)
    m = np.abs(X["delta"]) <= st.max_delta
    r_off = X["rate"][m] - (-np.asarray(st.k(X["v"][m])) * X["u"][m] - np.asarray(st.c(X["v"][m])) * X["delta"][m])
    on = np.array(o.samples)
    assert len(on) == int(m.sum()) > 100
    for j, key in ((2, "v"), (3, "u"), (4, "delta"), (5, "rate")):
        np.testing.assert_allclose(on[:, j], X[key][m], rtol=1e-9, atol=1e-12)
    np.testing.assert_allclose(on[:, 6], r_off, rtol=1e-9, atol=1e-12)
    np.testing.assert_array_equal(on[:, 7].astype(int), X["tick"][m])        # the thinning phase, as offline


def _e1_ticks(st, v, u_level, n_ticks, gain=1.0, dt=0.031, hold=4, sub=64):
    """Ticks of the plant delta' = -gain k u(t - t_d) - c delta at constant v, the sent input +-u_level held
    for `hold` ticks (zero-order hold, delayed by the identified t_d), integrated exactly per substep.
    u_level: a level, or one level per hold block (cycled)."""
    k, c, d = float(st.k(v)), float(st.c(v)), st.delay
    t = np.arange(n_ticks) * dt
    blk = np.arange(n_ticks) // hold
    lv = np.atleast_1d(np.asarray(u_level, float))[blk % len(np.atleast_1d(u_level))]
    u = np.where(blk % 2 == 0, lv, -lv)
    h = dt / sub
    tf = np.arange(0.0, t[-1] + 0.5 * h, h)
    idx = np.floor((tf - d) / dt + 1e-9).astype(int)
    uf = np.where(idx < 0, 0.0, u[np.clip(idx, 0, n_ticks - 1)])
    a = math.exp(-c * h)
    de = np.zeros(len(tf))
    for i in range(1, len(tf)):
        de[i] = de[i - 1] * a - gain * k * uf[i - 1] * (1.0 - a) / c
    return t, u, np.interp(t, tf, de)


def test_online_e1_lowers_u_lim_only_on_a_gain_error(st):
    """Inputs above the coverage on the exact linear plant pass; with a 25 % gain error the bin fails at its
    first test (n_eff = 7, level alpha/2) and u_lim drops to the bin's lower edge, for the rest of the job
    only; a bin whose residuals straddle the band edge is undecided and leaves u_lim alone."""
    bands = st.spec.get("coverage", {}).get("bands")
    if not bands or bands[-1].get("edges") is None:
        pytest.skip("steering.json has no coverage bins")
    top = bands[-1]
    v = 0.5 * (top["v"][0] + top["v"][1])
    if top["u_valid"] >= 0.5:
        pytest.skip("top band coverage already above the test input")
    n_tk = 200 * int(top["stride"])
    t, u, dl = _e1_ticks(st, v, 0.5, n_tk)
    o = ident.OnlineE1(st)
    assert not [r for r in (o.update(t[i], v, u[i], dl[i]) for i in range(len(t))) if r]
    st_bins = [b for b in o.status() if b["v"] == list(top["v"])][0]["bins"]
    tested = [b for b in st_bins if b["last_test"]]
    assert max(b["n"] for b in st_bins) >= ident.online_e1_test(0)[0] and o.u_lim_at(v) == st.u_lim_at(v)
    assert tested and all(b["last_test"][2] == "pass" for b in tested)
    t, u, dl = _e1_ticks(st, v, 0.5, n_tk, gain=1.25)
    o = ident.OnlineE1(st)
    recs = [r for r in (o.update(t[i], v, u[i], dl[i]) for i in range(len(t))) if r]
    assert recs and recs[0]["n"] == ident.online_e1_test(0)[0] and recs[0]["abs_u"][0] >= top["u_valid"]
    assert recs[0]["verdict"] == "fail" and recs[0]["alpha"] == pytest.approx(ident.online_e1_test(0)[1])
    assert o.u_lim_at(v) == pytest.approx(recs[0]["abs_u"][0]) and o.u_lim_at(v) < st.u_lim_at(v)
    assert o.u_lim_at(top["v"][1] + 5.0) == o.u_lim_at(v)                       # held above the top band
    assert o.u_lim_at(0.5 * (bands[0]["v"][0] + bands[0]["v"][1])) == st.u_lim_at(0.5)   # other bands untouched
    low = o.u_lim_at(v)
    t, u, dl = _e1_ticks(st, v, 0.5, 400)                                       # good data later: still lowered
    o.update(0.0, 0.0, 0.0, 0.0, paused=True)
    for i in range(len(t)):
        o.update(1000.0 + t[i], v, u[i], dl[i])
    assert o.u_lim_at(v) == low
    o.set_rig("another rig")
    assert o.u_lim_at(v) == st.u_lim_at(v) and not o.failures
    # undecided: two input levels in one bin above u_cov, the gain error putting one level's residual inside
    # the band and the other's outside -> every interval crosses the band edge
    # (continuous levels in the widest bin above u_cov; the gain error set so that the residual's median over
    # the bin's effective samples sits on the band's lower edge)
    ob = ident.OnlineE1(st, keep_samples=True)
    e = [b for b in ob._bands if b["v"] == tuple(top["v"])][0]
    lo, hi = max(e["bins"], key=lambda bb: bb[1] - bb[0])
    lv = np.random.default_rng(2).uniform(lo + 0.1 * (hi - lo), hi, size=4000)
    n_tk = 400 * int(top["stride"])
    t, u, dl = _e1_ticks(st, v, lv, n_tk)
    for i in range(len(t)):
        ob.update(t[i], v, u[i], dl[i])
    S = np.array(ob.samples)
    au = np.abs(S[:, 3])
    sel = (au >= lo) & (au <= hi) & (S[:, 7].astype(int) % int(top["stride"]) == 0)
    g = -e["q"][0] / (float(st.k(v)) * float(np.median(au[sel])))
    t, u, dl = _e1_ticks(st, v, lv, n_tk, gain=1.0 + g)
    ob = ident.OnlineE1(st)
    recs = [r for r in (ob.update(t[i], v, u[i], dl[i]) for i in range(len(t))) if r]
    bins_ = [b for b in ob.status() if b["v"] == list(top["v"])][0]["bins"]
    tb = [b for b in bins_ if b["abs_u"] == [lo, hi]][0]
    assert not recs and tb["last_test"] is not None and tb["last_test"][2] == "undecided" and tb["n"] >= 28
    assert ob.u_lim_at(v) == st.u_lim_at(v) == 1.0


def test_load_tractor_box(tmp_path, monkeypatch):
    """architecture.md §3.2 / §5 E7: data/ident/rig_dims.json; None until an accepted box exists for the truck id and
    chassis; chassis names '4x2', '4x2.sii' and '4x2.iveco.hiway.chassis' agree; the result is a
    contracts.TractorBox with half_width_body (an entry without it, or with a body wider than the mirrors,
    does not count) and, rd15, mirror_rear / mirror_front (an entry without them does not count; both null =
    no mirror part, only with half_width == half_width_body; the extent must lie within [-rear, front])."""
    import dataclasses
    from ets2bot import contracts
    from ets2bot.contracts import TractorBox
    p = str(tmp_path / "rig_dims.json")
    assert ident.load_tractor_box("vehicle.iveco.hiway", "4x2.sii", p) is None           # no file
    if not os.path.exists(ident.RIG_DIMS_FILE):
        assert ident.load_tractor_box("vehicle.iveco.hiway", "4x2.sii") is None
    M = {"mirror_rear": 1.9, "mirror_front": 2.4}
    rows = [{"truck_id": "vehicle.iveco.hiway", "chassis": "4x2", "front": 2.6, "rear": 1.4, "half_width": 1.6,
             "half_width_body": 1.27, "source": "base_vehicle.scs:/vehicle/truck/iveco_hiway/truck.pmg", "accepted": True,
             **M},
            {"truck_id": "vehicle.iveco.hiway", "chassis": "4x4", "front": 2.6, "rear": 1.4, "half_width": 1.6,
             "half_width_body": 1.27, "source": "x", "accepted": True},                   # no mirror extent (pre-rd15)
            {"truck_id": "vehicle.iveco.hiway", "chassis": "4x4m", "front": 2.6, "rear": 1.4, "half_width": 1.27,
             "half_width_body": 1.27, "source": "x", "accepted": True, "mirror_rear": None, "mirror_front": None},
            {"truck_id": "vehicle.iveco.hiway", "chassis": "4x4n", "front": 2.6, "rear": 1.4, "half_width": 1.6,
             "half_width_body": 1.27, "source": "x", "accepted": True, "mirror_rear": None, "mirror_front": None},
            {"truck_id": "vehicle.iveco.hiway", "chassis": "4x4o", "front": 2.6, "rear": 1.4, "half_width": 1.6,
             "half_width_body": 1.27, "source": "x", "accepted": True, "mirror_rear": 2.4, "mirror_front": 2.7},
            {"truck_id": "vehicle.iveco.hiway", "chassis": "8x4", "front": 2.6, "rear": 1.4, "half_width": 1.6,
             "source": "x", "accepted": True, **M},                                       # no half_width_body
            {"truck_id": "vehicle.iveco.hiway", "chassis": "6x2r", "front": 2.6, "rear": 1.4, "half_width": 1.2,
             "half_width_body": 1.27, "source": "x", "accepted": True, **M},              # body wider than mirrors
            {"truck_id": "vehicle.iveco.hiway", "chassis": "6x2", "front": 2.6, "rear": 2.4, "half_width": 1.27,
             "source": "x", "accepted": False},
            {"truck_id": "vehicle.iveco.hiway", "chassis": "6x4", "front": 2.6, "rear": float("nan"),
             "half_width": 1.27, "source": "x", "accepted": True}]
    with open(p, "w", encoding="utf-8") as f:
        json.dump({"tractors": rows, "trailers": []}, f)
    for tid in ("vehicle.iveco.hiway", "iveco.hiway"):
        for ch in ("4x2", "4x2.sii", "4x2.iveco.hiway.chassis"):
            b = ident.load_tractor_box(tid, ch, p)
            assert isinstance(b, TractorBox) and (b.front, b.rear, b.half_width, b.half_width_body) == (2.6, 1.4, 1.6, 1.27)
            assert b.source.endswith("truck.pmg")
    assert ident.load_tractor_box("vehicle.iveco.hiway", "6x2.sii", p) is None             # not accepted
    assert ident.load_tractor_box("vehicle.iveco.hiway", "6x4.sii", p) is None             # not finite
    assert ident.load_tractor_box("vehicle.iveco.hiway", "8x4.sii", p) is None             # no half_width_body
    assert ident.load_tractor_box("vehicle.iveco.hiway", "6x2r.sii", p) is None            # body > mirrors
    assert ident.load_tractor_box("vehicle.iveco.hiway", "4x4.sii", p) is None             # extent not stated
    assert ident.load_tractor_box("vehicle.iveco.hiway", "4x4m.sii", p) is not None        # no mirrors, body width
    assert ident.load_tractor_box("vehicle.iveco.hiway", "4x4n.sii", p) is None            # null extent, wider box
    assert ident.load_tractor_box("vehicle.iveco.hiway", "4x4o.sii", p) is None            # extent beyond the front
    # the rd15 contract (P0 adds the two fields): the loader passes them whenever TractorBox declares them
    @dataclasses.dataclass(frozen=True)
    class TB15:
        front: float; rear: float; half_width: float
        half_width_body: float
        source: str
        mirror_rear: float | None = None
        mirror_front: float | None = None
    monkeypatch.setattr(contracts, "TractorBox", TB15)
    b = ident.load_tractor_box("vehicle.iveco.hiway", "4x2.sii", p)
    assert isinstance(b, TB15) and (b.mirror_rear, b.mirror_front) == (1.9, 2.4)
    b = ident.load_tractor_box("vehicle.iveco.hiway", "4x4m.sii", p)
    assert (b.mirror_rear, b.mirror_front) == (None, None) and b.half_width == b.half_width_body
    assert ident.load_tractor_box("vehicle.daf.xf", "4x2.sii", p) is None
    assert list(inspect.signature(ident.load_tractor_box).parameters) == ["truck_id", "chassis", "path"]











# ------------------------------------------------------------------------------------- E8 online
def test_online_e8_windows_bound_and_pauses():
    e8 = ident.OnlineE8()
    assert e8.rho_up(60.0) is None and e8.bound(60.0) is None and e8.sigma_T(60.0) == 0.0 and e8.n == 0
    assert ident.OnlineE8.n_required() == 59                       # ln 0.05 / ln 0.95 = 58.4
    for a, p in [(10.0, 9.0), (12.0, 10.0), (30.0, 31.0), (5.0, 5.0)]:
        e8.add(a, p)
    assert e8.n == 4 and e8.version == 4 and e8.rho_up(0.0) == pytest.approx(12.0 / 10.0)
    assert e8.windows(15.0) == [(22.0, 19.0), (30.0, 31.0)]        # the 5 s tail is not a window
    assert e8.rho_up(15.0) == pytest.approx(22.0 / 19.0) and e8.rho_lo(15.0) == pytest.approx(30.0 / 31.0)
    assert e8.bound(15.0) == pytest.approx((22.0 / 19.0 - 1.0) * 15.0) and e8.factor(15.0) == pytest.approx(3.0 / 19.0)
    assert e8.confidence(15.0) == pytest.approx(1.0 - 0.95 ** 2)
    assert e8.rho_up(1000.0) == pytest.approx(57.0 / 55.0) and e8.n_windows(1000.0) == 1   # longest available
    assert e8.rho_up(1.0) == pytest.approx(12.0 / 10.0)
    assert e8.sigma_T(15.0) == pytest.approx(15.0 * (22.0 / 19.0 - 30.0 / 31.0) / 2.0)
    assert e8.add(1.0, 0.0) is None and e8.add(float("nan"), 1.0) is None
    e8.start(10.0, t=100.0, kind="area")
    e8.tick(103.0)
    e8.tick(110.0, paused=True)                                   # 7 s paused: excluded
    rec = e8.stop(112.0)
    assert rec["actual_s"] == pytest.approx(5.0) and rec["kind"] == "area"
    assert e8.rho_up(5.0, kind="area") == pytest.approx(0.5)


# ------------------------------------------------------------------------------------- E10 / E11 loaders
def test_toggle_latency_loader(monkeypatch):
    """E10 (architecture.md §3.7): load_toggle_latency returns {"toggle.<name>.<target>": {max_s, n, median}} for every
    record with a target; Body keeps exactly the keys with n >= 59 as windows (one source, no raw records in
    the runner); max_s covers every sample; n counts the samples; keys without a target are left out."""
    from ets2bot.body import Body, N_WINDOW
    assert N_WINDOW == 59
    if os.path.exists(ident.UI_TIMING_FILE):
        lat = ident.load_toggle_latency()
        assert isinstance(lat, dict) and all(k.startswith("toggle.") and k.count(".") >= 2 for k in lat)
        for k, v in lat.items():
            assert set(v) == {"max_s", "n", "median"} and v["max_s"] > 0 and isinstance(v["n"], int)
            assert v["median"] is None or 0 < v["median"] <= v["max_s"]
        win, dropped = Body._windows(None, lat)
        assert set(win) == {tuple(k[len("toggle."):].rsplit(".", 1)) for k, v in lat.items() if v["n"] >= N_WINDOW}
        assert all(win[tuple(k[len("toggle."):].rsplit(".", 1))] == v["max_s"] for k, v in lat.items() if v["n"] >= 59)
    smp = [0.067] * 58 + [0.1, 0.12]
    rec = {"records": {"toggle.lblinker.on": {"value": {"max_s": 0.1, "n": 60, "samples_s": smp}},
                       "toggle.engine.on": {"value": {"max_s": 1.35, "n": 10, "samples_s": [1.0] * 10}},
                       "toggle.light.low": {"value": {"max_s": 0.1, "n": 70}},
                       "toggle.blinker_left": {"value": {"max_s": 0.4}},
                       "sleep.confirm_to_rest": {"value": {"max_s": 7.0}}}}
    monkeypatch.setattr(ident, "_read", lambda p: rec)
    lat = ident.load_toggle_latency(ident.STEER_FILE if HAVE_ST else __file__)
    assert lat == {"toggle.lblinker.on": {"max_s": 0.12, "n": 60, "median": pytest.approx(0.067)},
                   "toggle.engine.on": {"max_s": 1.35, "n": 10, "median": 1.0},
                   "toggle.light.low": {"max_s": 0.1, "n": 70, "median": None}}
    win, dropped = Body._windows(None, lat)
    assert win == {("lblinker", "on"): 0.12, ("light", "low"): 0.1} and dropped == ["toggle.engine.on"]
    assert ident.load_toggle_latency(os.path.join(REPO, "no_such_file.json")) == {}


@pytest.mark.skipif(not HAVE_ST, reason="identified steering file not present")
def test_t_loop_loader():
    with open(ident.STEER_FILE, encoding="utf-8") as f:
        T = json.load(f)["delay_search"]["log_dt_s"]
    assert ident.load_t_loop() == T
    if os.path.exists(ident.FRAME_FILE):
        assert ident.t_loop_check(T)["consistent"]


def test_frame_max_tracker_running_max():
    fm = ident.FrameModel({"T_frame_max_s": 0.0232, "render_time_step_max_s": 1 / 60,
                           "write_tick_ms_check": {"steps_ms": [0, 15, 16, 31, 32]}})
    tr = ident.FrameMaxTracker(fm)
    assert tr.T_frame_max == pytest.approx(0.0232) and tr.tick_quantum_ms == 16.0
    starts = list(np.arange(0.0, 0.5, 1 / 60))
    starts += [starts[-1] + 0.04]                                     # one 40 ms frame
    starts += list(starts[-1] + np.arange(1, 10) / 60)
    for poll in np.arange(0.0005, starts[-1] + 0.01, 0.001):         # 1 ms reads
        f = int(np.searchsorted(starts, poll, side="right")) - 1
        tr.update(f, poll)
    true_max = float(np.max(np.diff(starts)))
    assert tr.n > 0 and true_max <= tr.measured_max <= true_max + 0.002   # bracket: within two read steps
    assert tr.T_frame_max == pytest.approx(tr.measured_max)
    tr.update(0, 10.0)                                                # game restart: max kept
    assert tr.T_frame_max == pytest.approx(tr.measured_max)
    slow = ident.FrameMaxTracker(fm)
    for i, poll in enumerate(np.arange(0.0, 1.0, 0.031)):            # 31 ms reads: frames skipped
        slow.update(int(poll * 60), poll, write_tick_ms=int(poll * 1000) // 16 * 16)
    assert slow.n_skipped > 0 and slow.T_frame_max >= 0.0232
