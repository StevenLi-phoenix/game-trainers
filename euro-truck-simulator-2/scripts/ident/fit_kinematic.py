"""Kinematic-model validity (architecture.md §5 E3) -> data/ident/kinematic.json

    .venv/Scripts/python.exe scripts/ident/fit_kinematic.py [--period C]

The planner's lateral model is the kinematic bicycle: yaw rate r = v tan(delta) / L. It holds
while the tyres do not slide. From the drive logs (passive, no live experiment):

    r_meas   centred 3-sample slope of the unwrapped heading (logged `hdg`, turns, CCW +)
    r_kin    v tan(delta) / L, averaged over the same 3 samples (v logged speed, delta logged
             bicycle-equivalent front wheel angle); L = wheelbase from the rig snapshot for the
             current rig (front axle to the driven rear axle), fitted L_eff reported as a check
    a_y      v^2 tan(delta) / L, the lateral acceleration the model predicts
    e_ay     v (r_meas - r_kin), the model's lateral-acceleration error

Samples are binned by |a_y| at quantiles of the data (deciles, then 95 / 99 / 99.9 %), so the bins
follow the data density. A bin is inside the error budget (architecture.md 2.3.6) when its 95 % residual
band keeps the drift over one replan inside the lane margin:

    e_q + 1/2 * max(|q2.5|, |q97.5|) * (dt_r + t_d)^2 + r_cell/2 < e_max

with e_max = (W - w)/2, r_cell = e_max/2, dt_r = dt = max(T_loop, t_d) (T_loop: median log
interval; t_d: steering delay from data/ident/steering.json), e_q = v^2 k dt^3 / (6 L). A bin also
needs >= 40 samples (one expected sample beyond each 2.5 % tail) to have a 95 % band at all.
a_y,valid = upper edge of the last bin of the contiguous run of valid bins from zero; above it the
model is unverified (no data) or outside the budget. sigma_ay = robust scale of e_ay over the
valid bins. Reported per rig period and per speed band (terciles of speed).

The logs show the yaw-rate gain depends on speed (not on a_y): r_meas / r_kin grows from ~1 at
v < 3 m/s to 1.1-1.3 at 8-20 m/s. So the same tables are also given for the steady-state bicycle
model r = v tan(delta) / (L + K v^2) with the understeer gradient K (s^2, negative = oversteer)
fitted by Huber least squares with L at the snapshot wheelbase, and the effective wheelbase
L_eff(v) = v tan(delta) / r per speed decile.

L_eff uses the estimator and sample filter of ets2bot.ident (`yaw_samples`, `leff_sample_filter`,
`huber_inv_L`), the same code as the online per-job estimator `ident.OnlineE3`:
  * filter: |delta| <= max_delta (steering.json, per rig) and |a_y| <= a_y,valid(v) of the rig's own
    speed band (top band's value above it, architecture.md 2.3.1 L4);
  * point estimate: Huber slope of r on v tan(delta) through the origin over the band's samples;
  * L_eff_ci95: file bootstrap (each drive log an independent unit, 200 draws) - the rig's mean;
  * L_eff_ci95_within: the analytic interval of `huber_inv_L` (sandwich, AR(1)-prewhitened score),
    the interval the online estimator reports from one job's ticks;
  * tau_inv_L: the between-drive spread of 1/L_eff (robust random-effects component: MAD of the
    per-file estimates around their median, squared, minus the median within-file variance). The
    online interval adds it, because one job's samples cover few situations;
  * per_file_coverage: leave-one-out check of the online interval: the fraction of drive logs whose
    own interval (within only / within + tau) contains the median of the other logs' estimates.

Not in the logs: wheel_on_ground (lift events) - see docs/notes.md logging spec.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import identlib as L  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from ets2bot import ident as I  # noqa: E402

LANE_W = 4.5          # map lane width (architecture.md 2.3.4, verified there)
TRUCK_W = 2.55        # vehicle width limit (architecture.md 2.3.4: e_max = (4.5 - 2.55)/2)
N_MIN = 40


def robust(r) -> float:
    return float(1.4826 * np.median(np.abs(r - np.median(r)))) if len(r) else float("nan")


def assemble(segs, L_m):
    """E3 samples of every segment (ident.yaw_samples), with tick index, segment and file of each."""
    cols = {k: [] for k in ("v", "vt", "r", "dmax", "pos", "seg", "file")}
    for si, s in enumerate(segs):
        d = s.d
        if len(d["t"]) < 5:
            continue
        sm = I.yaw_samples(d["t"], d["v"], d["delta"], d["hdg"])
        ok = sm["ok"]
        for k, src in (("v", "v"), ("vt", "x"), ("r", "r"), ("dmax", "dmax"), ("pos", "i")):
            cols[k].append(sm[src][ok])
        cols["seg"].append(np.full(int(ok.sum()), si))
        cols["file"].append(np.full(int(ok.sum()), s.file, dtype=object))
    return {k: np.concatenate(v) for k, v in cols.items()}


def _adjacent(X, idx):
    a = np.zeros(len(idx), bool)
    a[1:] = (np.diff(X["pos"][idx]) == 1) & (X["seg"][idx][1:] == X["seg"][idx][:-1])
    return a


def ayv_function(by_v):
    """a_y,valid(v) from the rig's speed bands; the top band's value above it (architecture.md 2.3.1 L4)."""
    bands = [(b["v"][0], b["v"][1], b["a_y_valid"]) for b in by_v]

    def f(v):
        av = abs(v)
        for lo, hi, a in bands:
            if lo <= av <= hi:
                return a
        return bands[-1][2] if bands and av > bands[-1][1] else None
    return f


def fit_inv_L(X):
    """Huber slope of r_meas on v tan(delta) through the origin (ident.huber_inv_L): 1/L_eff."""
    res = I.huber_inv_L(X["vt"], X["r"], _adjacent(X, np.arange(len(X["v"]))))
    return res["b"]


def fit_K(X, L_m, free_L=False):
    """Huber fit of r = v tan(delta) / (L + K v^2); returns (L, K)."""
    from scipy.optimize import least_squares
    m = np.abs(X["vt"]) > 0
    x, v2, y = X["vt"][m], X["v"][m] ** 2, X["r"][m]
    s0 = robust(y - x / L_m)

    def res(p):
        Lx = p[1] if free_L else L_m
        return y - x / np.maximum(Lx + p[0] * v2, 0.5)
    p0 = [0.0, L_m] if free_L else [0.0]
    sol = least_squares(res, p0, loss="huber", f_scale=1.345 * max(s0, 1e-6))
    return (float(sol.x[1]) if free_L else L_m), float(sol.x[0])


def L_eff_table(X, rng, ayv, max_delta, L_ref, boot=200):
    """Effective wheelbase per speed decile with the ident.OnlineE3 filter and estimator (module doc)."""
    from scipy.stats import t as _t
    alpha = I._alpha95()
    edges = np.percentile(X["v"], np.arange(0, 101, 10))
    keep = I.leff_sample_filter(X["v"], X["vt"], X["dmax"], L_ref, ayv, max_delta)
    files = sorted(set(X["file"]))
    rows = []
    for lo, hi in zip(edges[:-1], edges[1:]):
        band = (X["v"] >= lo) & (X["v"] <= hi) & keep
        idx = np.flatnonzero(band)
        res = I.huber_inv_L(X["vt"][idx], X["r"][idx], _adjacent(X, idx)) if len(idx) else None
        if res is None or not np.isfinite(res["L_lo"]):
            continue
        per = {}
        for f in files:
            fi = idx[X["file"][idx] == f]
            rf = I.huber_inv_L(X["vt"][fi], X["r"][fi], _adjacent(X, fi)) if len(fi) else None
            if rf is not None:
                per[f] = rf
        bs = []
        for _ in range(boot):
            pick = rng.choice(len(files), len(files))
            ii = np.concatenate([idx[X["file"][idx] == files[k]] for k in pick])
            rb = I.huber_inv_L(X["vt"][ii], X["r"][ii], _adjacent(X, ii)) if len(ii) else None
            if rb is not None:
                bs.append(rb["b"])
        bf = np.array([r_["b"] for r_ in per.values()])
        vf = np.array([r_["se_b"] ** 2 for r_ in per.values()])
        nf = np.array([r_["n_eff"] for r_ in per.values()])

        def tau2_of(b_, v_):
            med = np.median(b_)
            return max(0.0, (1.4826 * float(np.median(np.abs(b_ - med)))) ** 2 - float(np.median(v_)))
        tau2 = tau2_of(bf, vf) if len(bf) >= 2 else float("nan")
        hit0 = hit1 = 0
        for i in range(len(bf)):
            o, ov = np.delete(bf, i), np.delete(vf, i)
            if len(o) < 2:
                continue
            q = float(_t.ppf(1 - alpha / 2, max(nf[i] - 1, 1)))
            ref = float(np.median(o))
            hit0 += abs(bf[i] - ref) <= q * np.sqrt(vf[i])
            hit1 += abs(bf[i] - ref) <= q * np.sqrt(vf[i] + tau2_of(o, ov))
        nk = max(len(bf) - 0, 0)
        rows.append({"v": [round(float(lo), 2), round(float(hi), 2)], "n": int(res["n"]), "n_eff": res["n_eff"],
                     "rho": res["rho"], "L_eff_m": res["L"],
                     "L_eff_ci95": sorted((1.0 / np.percentile(bs, 100 * (1 - alpha / 2)),
                                           1.0 / np.percentile(bs, 100 * alpha / 2))) if bs else None,
                     "L_eff_ci95_within": [res["L_lo"], res["L_hi"]],
                     "tau_inv_L": float(np.sqrt(tau2)) if np.isfinite(tau2) else None,
                     "n_files": int(len(bf)),
                     "per_file_coverage": {"within_only": int(hit0), "with_tau": int(hit1), "of": int(nk)}})
    return rows


def bins_table(X, L_m, budget, K=0.0):
    """E3 |a_y| bins and budget test (ident.ay_bins, shared with ident.OnlineE3)."""
    return I.ay_bins(X["v"], X["vt"], X["r"], L_m + K * X["v"] ** 2, budget, L_eq=L_m)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--period", default=None)
    ap.add_argument("--out", default="kinematic.json")
    args = ap.parse_args()
    snap = L.load_snapshot()
    segs_all = L.load_logs(min_rows=30)
    pers = L.periods(snap)
    L.label_periods(segs_all, pers)
    per = args.period or pers[-1].label
    L_geo = (snap or {}).get("truck", {}).get("wheelbase_m")
    st_path = os.path.join(L.OUT_DIR, "steering.json")
    st = json.load(open(st_path, encoding="utf-8")) if os.path.exists(st_path) else None
    t_d = float(st["delay"]) if st else None
    k_max = float(max(st["k_pts"])) if st else None
    out_rigs = {}
    for p in pers:
        segs = [s for s in segs_all if s.period == p.label]
        if sum(len(s) for s in segs) < 2000:
            continue
        T_loop = float(np.median(np.concatenate([np.diff(s.d["t"]) for s in segs])))
        dt = max(T_loop, t_d) if t_d is not None else T_loop
        e_max = (LANE_W - TRUCK_W) / 2
        budget = {"e_max_m": e_max, "r_cell_m": e_max / 2, "dt_s": dt, "t_drift_s": dt + (t_d or 0.0),
                  "T_loop_s": T_loop, "t_d_s": t_d, "k_max": k_max or 0.3,
                  "sigma_ay_allowed_m_s2": 2 * (e_max - e_max / 4) / (dt + (t_d or 0.0)) ** 2}
        X = assemble(segs, L_geo)
        inv_L = fit_inv_L(X)
        geo = p.label == pers[-1].label and L_geo
        use_L = L_geo if geo else 1.0 / inv_L
        rows, ay_valid, sig, e, ay = bins_table(X, use_L, budget)
        L_ss, K_ss = fit_K(X, use_L, free_L=not geo)
        L_free, K_free = fit_K(X, use_L, free_L=True)
        rows_ss, ay_valid_ss, sig_ss, _, _ = bins_table(X, L_ss, budget, K_ss)
        # per speed band (terciles)
        vq = np.percentile(X["v"], [0, 100 / 3, 200 / 3, 100])
        by_v = []
        for lo, hi in zip(vq[:-1], vq[1:]):
            m = (X["v"] >= lo) & (X["v"] <= hi)
            Xs = {k: v[m] for k, v in X.items()}
            r_s, av, sg, _, _ = bins_table(Xs, use_L, budget)
            by_v.append({"v": [round(float(lo), 2), round(float(hi), 2)], "n": int(m.sum()), "a_y_valid": av,
                         "sigma_ay": sg, "max_abs_ay_data": float(np.max(np.abs(Xs["v"] * Xs["vt"] / use_L)))})
        md = ((st or {}).get("other_rigs", {}).get(p.label, {}).get("max_delta") if p.label != pers[-1].label
              else None) or (st or {}).get("max_delta", np.inf)
        leff = L_eff_table(X, np.random.default_rng(3), ayv_function(by_v), float(md), use_L)
        cov = {k: int(sum(r_["per_file_coverage"][k] for r_ in leff)) for k in ("within_only", "with_tau", "of")}
        # understeer trend: e_ay vs a_y (robust slope through the origin) inside the valid range
        mv = np.abs(ay) <= ay_valid
        slope = float(np.sum(ay[mv] * e[mv]) / np.sum(ay[mv] ** 2)) if mv.any() else None
        vb = [b_ for b_ in rows if b_["abs_ay"][1] <= ay_valid and b_["n"] >= N_MIN]
        band_max = max((max(abs(b_["q025"]), abs(b_["q975"])) for b_ in vb), default=float("nan"))
        out_rigs[p.label] = {
            "cargo_mass_kg": p.cargo_mass_kg, "cargo_mass_source": p.cargo_mass_source,
            "L_used_m": use_L, "L_source": "rig snapshot wheelbase" if use_L == L_geo else "fitted L_eff (no geometry)",
            "L_eff_fitted_m": 1.0 / inv_L,
            "a_y_valid": ay_valid, "sigma_ay": sig, "band95_ay_max": band_max, "budget": budget,
            "speed_range_m_s": [float(np.percentile(X["v"], 1)), float(np.percentile(X["v"], 99))],
            "max_abs_ay_data": float(np.max(np.abs(ay))), "bins": rows, "by_speed": by_v,
            "e_ay_per_a_y_slope": slope, "n": int(len(e)),
            "L_eff_by_speed": leff, "L_eff_filter": {"max_delta": float(md), "a_y_valid": "by_speed (top band above)",
                                                     "L_ref_m": use_L},
            "online_interval_check": cov,
            "steady_state_model": {"L_m": L_ss, "K_s2": K_ss, "a_y_valid": ay_valid_ss, "sigma_ay": sig_ss,
                                   "bins": rows_ss, "free_L_fit": {"L_m": L_free, "K_s2": K_free},
                                   "equation": "r = v tan(delta) / (L + K v^2)"},
            "files": sorted({s.file for s in segs})}
    cur = out_rigs[per]
    budget_binding = any(not r["inside_budget"] and r["n"] >= N_MIN for r in cur["bins"])
    out = {
        "model": "kinematic_validity", "version": 1, "provisional": False,
        "fit_date": _dt.datetime.now().isoformat(timespec="seconds"),
        "script": "scripts/ident/fit_kinematic.py " + " ".join(sys.argv[1:]),
        "equation": "yaw rate r = v tan(delta) / L; a_y = v^2 tan(delta) / L; e_ay = v (r_meas - r_kin)",
        "rig": {"period": per, "truck": (snap or {}).get("truck", {}).get("id"), "wheelbase_m": L_geo},
        "a_y_valid": cur["a_y_valid"], "sigma_ay": cur["sigma_ay"],
        "sigma_ay_definition": "robust (MAD) scale of e_ay over all samples with |a_y| <= a_y_valid",
        "band95_ay_max": cur["band95_ay_max"],
        "band95_ay_max_definition": "largest 95 % residual quantile magnitude over the valid |a_y| bins (worst bin)",
        "steady_state_model": {k: cur["steady_state_model"][k] for k in ("L_m", "K_s2", "a_y_valid", "sigma_ay", "equation")},
        "L_eff_by_speed": cur["L_eff_by_speed"],
        "L_eff_method": ("ident.huber_inv_L on ident.yaw_samples passing ident.leff_sample_filter (the ident.OnlineE3 "
                         "estimator); L_eff_ci95 file bootstrap; L_eff_ci95_within analytic (sandwich, AR(1) score); "
                         "tau_inv_L between-drive spread of 1/L_eff (robust random effects), added by OnlineE3"),
        "online_interval_check": {
            "per_rig": {lab: rg["online_interval_check"] for lab, rg in out_rigs.items()},
            "definition": ("leave-one-out over drive logs and speed bands: does a log's own interval contain the median "
                           "of the other logs' estimates; within_only = the job-internal interval, with_tau = plus the "
                           "between-drive spread. A calibrated 95 % interval gives 0.95 of `of`.")},
        "speed_range_m_s": cur["speed_range_m_s"],
        "a_y_valid_by_speed": cur["by_speed"],
        "limited_by": ("error budget" if budget_binding else
                       "data coverage: every bin with a 95 % band is inside the error budget; above a_y_valid the model "
                       "is unverified, not shown invalid"),
        "rigs": out_rigs,
        "wheel_on_ground": "not logged; lift events undetermined (docs/notes.md logging spec)",
        "provenance": L.provenance([os.path.abspath(__file__), os.path.abspath(L.__file__),
                                    os.path.abspath(I.__file__)], cur["files"],
                                   map_inputs=False) | ({"steering_json_sha256": L.sha256_file(st_path)} if st else {}),
    }
    path = L.write_json(args.out, out)
    for lab, rg in out_rigs.items():
        print(f"rig {lab}: L_used {rg['L_used_m']:.3f}  L_eff {rg['L_eff_fitted_m']:.3f}  a_y_valid {rg['a_y_valid']:.3f}  "
              f"sigma_ay {rg['sigma_ay']:.4f}  max|a_y| {rg['max_abs_ay_data']:.2f}  v {np.round(rg['speed_range_m_s'], 2)}  "
              f"slope {rg['e_ay_per_a_y_slope']}")
        for b in rg["bins"]:
            print(f"   |a_y| {b['abs_ay']} n={b['n']:6d} bias {b['bias']:+.4f} scale {b['robust_scale']:.4f} "
                  f"q {b['q025']:+.3f} {b['q975']:+.3f} v~{b['v_median']:.1f} drift {b['drift_m']:.5f} ok={b['inside_budget']}")
        print("   by speed", [(b["v"], b["a_y_valid"], round(b["sigma_ay"], 4)) for b in rg["by_speed"]])
        ss = rg["steady_state_model"]
        print(f"   steady-state: L {ss['L_m']:.3f} K {ss['K_s2']:+.5f} a_y_valid {ss['a_y_valid']:.3f} sigma_ay {ss['sigma_ay']:.4f}"
              f"  free fit L {ss['free_L_fit']['L_m']:.3f} K {ss['free_L_fit']['K_s2']:+.5f}")
        print("   L_eff(v)", [(b["v"], round(b["L_eff_m"], 3), np.round(b["L_eff_ci95"], 3).tolist(),
                               np.round(b["L_eff_ci95_within"], 3).tolist(), b["tau_inv_L"] and round(b["tau_inv_L"], 4))
                              for b in rg["L_eff_by_speed"]])
        print("   online interval check", rg["online_interval_check"])
    print("budget", cur["budget"], "limited_by", out["limited_by"])
    print("wrote", L.rel(path))


if __name__ == "__main__":
    main()
