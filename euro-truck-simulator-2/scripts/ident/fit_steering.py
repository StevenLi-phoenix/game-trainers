"""Steering actuator identification (architecture.md §5 E1, E2) -> data/ident/steering.json

    .venv/Scripts/python.exe scripts/ident/fit_steering.py [--period C] [--boot 200]

Model (rate-type semantic steering input, structure as in ets2bot/lateral.py):

    d(delta)/dt = -k(|v|) * u(t - t_d) - c(|v|) * delta          for |delta| <= max_delta

    delta: bicycle-equivalent front wheel angle (rad, CCW/left +), logged `delta`
    u:     semantic steering input in [-1, 1], + = right, logged `steer` (held between ticks)
    k, c:  piecewise linear in |v| on knots at the speed deciles of the data (resolution follows
           the data density), fitted by Huber-robust linear least squares
    t_d:   free; grid in quarter-tick steps, the robust residual scale picks it (E1)

Exact discretisation, no smoothing: over one log interval [t_i, t_i+1] the measured rate is the
forward difference (delta_i+1 - delta_i)/(t_i+1 - t_i); the model rate over the same interval is
-k * mean(u(s - t_d), s in the interval) - c * (delta_i + delta_i+1)/2. The mean of the held
input over the shifted interval is exact for a zero-order-hold command (a fractional delay mixes
the two neighbouring commands linearly). The logged delta at t_i is read before the command u_i is
sent, so t_d is the command-to-wheel delay the simulator and the planner need.

max_delta (E2): the wheel-angle range in which the rate model holds. Outward full-input samples
(the input pushes |delta| up) are binned in |delta| (0.02 rad: the resolution of the reported
value); max_delta is the lower edge of the first bin from which every higher bin has a model
residual whose 95 % bootstrap interval lies below zero (the wheel moves slower than the model:
the steering lock acts). The model is refitted on |delta| <= max_delta, alternating with the
delay search until both are stable. The hard lock (wheel still under sustained outward full
input) is reported separately from plateaus in all logs.

Coverage (architecture.md §2.3.3, §5 E1): per speed band (the knot intervals), h95 = the 95 % half-band of the
delta-rate residual of the published model and u_valid = the logged input range in which that residual
stays inside the band (steercov.steer_coverage / u_bins); ident.SteeringModel.h95_at / u_valid_at.

Uncertainty: bootstrap over drive-log files. Checks: gain at |u| >= 0.5 vs |u| < 0.5 (linearity
in u), the same fit for the other rig periods, the old lateral.py tables on the same data.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import identlib as L  # noqa: E402
import steercov as SC  # noqa: E402

OLD_V = [0.0, 0.5, 2.5, 6.0, 10.0, 14.0, 22.0, 30.0]          # ets2bot/lateral.py (comparison only)
OLD_K = [0.29, 0.288, 0.178, 0.121, 0.065, 0.057, 0.045, 0.040]
OLD_C = [0.0, 0.0, 0.103, 0.216, 0.204, 0.239, 0.25, 0.25]
OLD_MAX_DELTA = 0.65
OLD_DELAY = 0.06
LOCK_BIN = 0.02


def robust(r) -> float:
    return float(1.4826 * np.median(np.abs(r - np.median(r))))


def hat(x: np.ndarray, knots: np.ndarray) -> np.ndarray:
    """Linear-interpolation basis on knots (one column per knot); constant beyond the ends."""
    x = np.clip(x, knots[0], knots[-1])
    B = np.zeros((len(x), len(knots)))
    j = np.clip(np.searchsorted(knots, x, side="right") - 1, 0, len(knots) - 2)
    w = (x - knots[j]) / (knots[j + 1] - knots[j])
    B[np.arange(len(x)), j] = 1 - w
    B[np.arange(len(x)), j + 1] = w
    return B


def speed_knots(v: np.ndarray) -> np.ndarray:
    """0, the speed deciles, the maximum; knots closer than 0.25 m/s merged (narrower bins hold
    too few samples to separate k from c)."""
    ks = [0.0] + [float(q) for q in np.percentile(v, np.arange(10, 100, 10))] + [float(v.max())]
    out: list[float] = []
    for k in ks:
        if not out or k - out[-1] >= 0.25:
            out.append(round(k, 2))
    return np.array(out)


def held_mean(t: np.ndarray, u: np.ndarray, delay: float) -> np.ndarray:
    """Mean over [t_i - delay, t_i+1 - delay] of the zero-order-hold signal u (u_i held on
    [t_i, t_i+1)); NaN where the shifted interval starts before the first sample."""
    U = np.r_[0.0, np.cumsum(u[:-1] * np.diff(t))]

    def integ(x):
        i = np.clip(np.searchsorted(t, x, side="right") - 1, 0, len(t) - 1)
        return U[i] + u[i] * (x - t[i])
    a, b = t[:-1] - delay, t[1:] - delay
    out = (integ(b) - integ(a)) / (b - a)
    out[a < t[0] - 1e-12] = np.nan
    return out


def assemble(segs, delay):
    rows = []
    for fi, s in enumerate(segs):
        d = s.d
        t = d["t"]
        if len(t) < 5:
            continue
        rate = np.diff(d["delta"]) / np.diff(t)
        um = held_mean(t, d["steer"], delay)
        dm = 0.5 * (d["delta"][1:] + d["delta"][:-1])
        vm = np.abs(0.5 * (d["v"][1:] + d["v"][:-1]))
        ok = np.isfinite(rate) & np.isfinite(um)
        tick = np.arange(len(rate), dtype=float)              # pair index within the segment (the run)
        rows.append(np.stack([vm[ok], um[ok], dm[ok], rate[ok], np.full(ok.sum(), fi), tick[ok]], 1))
    X = np.concatenate(rows)
    files = [s.file for s in segs]
    return {"v": X[:, 0], "u": X[:, 1], "delta": X[:, 2], "rate": X[:, 3],
            "file": np.array([files[int(i)] for i in X[:, 4]], dtype=object),
            "seg": X[:, 4].astype(np.int64), "tick": X[:, 5].astype(np.int64)}


def sub(X, m):
    return {k: v[m] for k, v in X.items()}


def huber_lstsq(A, y, iters=30):
    """IRLS with Huber weights (c = 1.345 robust scales: 95 % efficiency under Gaussian noise)."""
    w = np.ones(len(y))
    s = 1.0
    c = np.zeros(A.shape[1])
    for _ in range(iters):
        sw = np.sqrt(w)
        c, *_ = np.linalg.lstsq(A * sw[:, None], y * sw, rcond=None)
        r = y - A @ c
        s = robust(r)
        kk = 1.345 * max(s, 1e-9)
        w = np.where(np.abs(r) <= kk, 1.0, kk / np.maximum(np.abs(r), 1e-12))
    return c, y - A @ c, s


def design(X, knots, split_u=False):
    Bv = hat(X["v"], knots)
    if split_u:
        small = (np.abs(X["u"]) < 0.5)[:, None]
        cols = [-(Bv * X["u"][:, None]) * small, -(Bv * X["u"][:, None]) * ~small]
    else:
        cols = [-(Bv * X["u"][:, None])]
    cols.append(-(Bv * X["delta"][:, None]))
    return np.hstack(cols)


def fit(X, knots):
    c, r, s = huber_lstsq(design(X, knots), X["rate"])
    n = len(knots)
    return c[:n], c[n:2 * n], r, s


def predict(X, knots, k, c):
    Bv = hat(X["v"], knots)
    return -(Bv @ k) * X["u"] - (Bv @ c) * X["delta"]


def lock_table(X, knots, k, c, rng):
    """Outward full input: residual (measured - model rate, outward positive) by |delta|."""
    out_full = (np.abs(X["u"]) >= 0.99) & (np.sign(-X["u"]) == np.sign(X["delta"]))
    r_out = (X["rate"] - predict(X, knots, k, c)) * np.sign(X["delta"])
    rows = []
    for lo in np.arange(0.0, 0.80, LOCK_BIN):
        m = out_full & (np.abs(X["delta"]) >= lo) & (np.abs(X["delta"]) < lo + LOCK_BIN)
        if m.sum() < 10:
            continue
        rr = r_out[m]
        boot = np.median(rng.choice(rr, size=(500, len(rr))), axis=1)
        rows.append({"abs_delta": [round(float(lo), 3), round(float(lo + LOCK_BIN), 3)], "n": int(m.sum()),
                     "v_median": float(np.median(X["v"][m])),
                     "outward_rate_median": float(np.median(X["rate"][m] * np.sign(X["delta"][m]))),
                     "residual_median": float(np.median(rr)),
                     "residual_ci95": np.percentile(boot, [2.5, 97.5]).tolist()})
    return rows


def model_valid_limit(rows):
    """Lower edge of the first bin from which every higher bin is significantly slower."""
    for i in range(len(rows)):
        if all(r["residual_ci95"][1] < 0 for r in rows[i:]):
            return rows[i]["abs_delta"][0]
    return None


def plateaus(segs, min_s=0.3):
    """Outward full input held >= min_s with the wheel still (|step| <= the 1e-4 rad logging
    resolution): the hard steering lock at that speed."""
    out = []
    for s in segs:
        d = s.d
        t, de, u, v = d["t"], d["delta"], d["steer"], d["v"]
        if len(t) < 5:
            continue
        still = np.r_[np.abs(np.diff(de)) <= 1e-4, False]
        outward = (np.abs(u) >= 0.99) & (np.sign(-u) == np.sign(de)) & (np.abs(de) > 0.3)
        m = still & outward
        i = 0
        while i < len(m):
            if m[i]:
                j = i
                while j + 1 < len(m) and m[j + 1]:
                    j += 1
                if t[j] - t[i] >= min_s:
                    out.append({"abs_delta": float(np.median(np.abs(de[i:j + 1]))), "v": float(np.median(v[i:j + 1])),
                                "duration_s": float(t[j] - t[i]), "file": s.file, "period": s.period, "t": float(t[i])})
                i = j + 1
            else:
                i += 1
    return out


def delay_search(segs, knots, dt, lim):
    grid = np.round(np.arange(0.0, 0.2 + 1e-9, dt / 4), 4)
    scores = []
    for dly in grid:
        X = assemble(segs, dly)
        scores.append(fit(sub(X, np.abs(X["delta"]) <= lim), knots)[3])
    i = int(np.argmin(scores))
    d = float(grid[i])
    if 0 < i < len(grid) - 1:                      # parabola through the minimum and neighbours
        y0, y1, y2 = scores[i - 1], scores[i], scores[i + 1]
        den = y0 - 2 * y1 + y2
        if den > 0:
            d = float(grid[i] + 0.5 * (y0 - y2) / den * (grid[1] - grid[0]))
    return d, grid, scores


def fit_rig(segs, knots, dt, rng, boot):
    lim, d = 1.0, -1.0
    for _ in range(4):                 # delay <-> model-valid range, until both are stable
        d_new, grid, scores = delay_search(segs, knots, dt, lim)
        X = assemble(segs, d_new)
        k, c, _, _ = fit(sub(X, np.abs(X["delta"]) <= lim), knots)
        lim_new = model_valid_limit(lock_table(X, knots, k, c, rng)) or float(np.max(np.abs(X["delta"])))
        stable = abs(d_new - d) < 1e-4 and abs(lim_new - lim) < 1e-9
        d, lim = d_new, lim_new
        if stable:
            break
    X = assemble(segs, d)
    Xm = sub(X, np.abs(X["delta"]) <= lim)
    k, c, r, s = fit(Xm, knots)
    kb, cb = [], []
    files = np.unique(Xm["file"])
    by = {f: np.flatnonzero(Xm["file"] == f) for f in files}
    for _ in range(boot):
        ii = np.concatenate([by[f] for f in rng.choice(files, size=len(files))])
        k_, c_, _, _ = fit(sub(Xm, ii), knots)
        kb.append(k_)
        cb.append(c_)
    return {"delay": d, "grid": grid, "scores": scores, "max_delta": lim, "X": X, "Xm": Xm, "k": k, "c": c, "r": r,
            "s": s, "kb": np.array(kb), "cb": np.array(cb), "lock_rows": lock_table(X, knots, k, c, rng)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--period", default=None)
    ap.add_argument("--boot", type=int, default=200)
    ap.add_argument("--out", default="steering.json")
    args = ap.parse_args()
    rng = np.random.default_rng(7)
    snap = L.load_snapshot()
    segs_all = L.load_logs(min_rows=30)
    pers = L.periods(snap)
    L.label_periods(segs_all, pers)
    per = args.period or pers[-1].label
    current = per == pers[-1].label
    segs = [s for s in segs_all if s.period == per]
    dt = float(np.median(np.concatenate([np.diff(s.d["t"]) for s in segs])))
    knots = speed_knots(np.abs(np.concatenate([s.d["v"] for s in segs])))
    R = fit_rig(segs, knots, dt, rng, args.boot)
    k, c, r, s, Xm = R["k"], R["c"], R["r"], R["s"], R["Xm"]

    # linearity in u
    csp, _, s_sp = huber_lstsq(design(Xm, knots, split_u=True), Xm["rate"])
    n = len(knots)
    support_big = (hat(Xm["v"], knots) * (np.abs(Xm["u"]) >= 0.5)[:, None]).sum(0)
    gain_ratio = [round(float(csp[n + j] / csp[j]), 3) if support_big[j] >= 30 and abs(csp[j]) > 1e-6 else None
                  for j in range(n)]
    by_v = {}
    for j in range(n - 1):
        mm = (Xm["v"] >= knots[j]) & (Xm["v"] < knots[j + 1])
        if mm.sum() > 30:
            by_v[f"{knots[j]:.2f}-{knots[j + 1]:.2f}"] = {"n": int(mm.sum()), "robust_scale": robust(r[mm]),
                                                          "median": float(np.median(r[mm]))}
    # E1 input coverage and residual half-band (architecture.md §2.3.3): on the published model's residuals
    from ets2bot.contracts import ALPHA_95
    assert ALPHA_95 == SC.ALPHA_95
    cov = SC.steer_coverage(Xm["v"], Xm["u"], r, knots, seg=Xm["seg"], tick=Xm["tick"])
    from ets2bot.ident import h1_over_k
    _hk = h1_over_k(cov["bands"], knots, k.round(5))   # the published k_pts, as h1_at reads them
    for bd in cov["bands"]:
        bd["h1_over_k"] = next((x[2] for x in _hk if x[0] == bd["v"][0] and x[1] == bd["v"][1]), None)
    cov["h1_over_k_max"] = max((x[2] for x in _hk), default=None)
    # old tables on the same intervals, with their own delay
    Xo = assemble(segs, OLD_DELAY)
    Xo = sub(Xo, np.abs(Xo["delta"]) <= R["max_delta"])
    r_old = Xo["rate"] - (-np.interp(Xo["v"], OLD_V, OLD_K) * Xo["u"] - np.interp(Xo["v"], OLD_V, OLD_C) * Xo["delta"])
    pl = plateaus(segs_all)
    others = {}
    for p in pers:
        if p.label == per:
            continue
        sp = [s_ for s_ in segs_all if s_.period == p.label]
        if sum(len(s_) for s_ in sp) < 2000:
            continue
        dto = float(np.median(np.concatenate([np.diff(s_.d["t"]) for s_ in sp])))
        Ro = fit_rig(sp, knots, dto, rng, 0)
        Xo_ = Ro["Xm"]
        co = SC.steer_coverage(Xo_["v"], Xo_["u"], Ro["r"], knots, seg=Xo_["seg"], tick=Xo_["tick"])
        hko = h1_over_k(co["bands"], knots, Ro["k"].round(4))   # the published "k"
        others[p.label] = {"delay_s": Ro["delay"], "max_delta": Ro["max_delta"], "k": Ro["k"].round(4).tolist(),
                           "c": Ro["c"].round(4).tolist(), "robust_scale": Ro["s"], "cargo_mass_kg": p.cargo_mass_kg,
                           "log_dt_s": dto, "n": int(len(Ro["r"])), "v_pts": knots.tolist(),
                           # the h1 fit of this rig's own residuals (same rule as coverage; architecture.md §2.3.1 L4:
                           # "a rig with no published band takes the maximum over the identified rigs")
                           "h1_bands": [{"v": b_["v"], "n": b_["n"], "stride": b_.get("stride"),
                                         "n_eff": b_.get("n_eff"), "h95": b_["h95"], "h1": b_.get("h1"),
                                         "h1_fit": {kk: (b_.get("h1_fit") or {}).get(kk) for kk in
                                                    ("n_bins", "slope", "upper", "s_crit", "k_upper", "points")},
                                         "h1_over_k": next((x[2] for x in hko if x[0] == b_["v"][0]
                                                            and x[1] == b_["v"][1]), None)}
                                        for b_ in co["bands"]],
                           "h1_over_k_max": max((x[2] for x in hko), default=None)}
    files = sorted({s_.file for s_ in segs})
    out = {
        "model": "steering", "version": 2, "provisional": False,
        "fit_date": _dt.datetime.now().isoformat(timespec="seconds"),
        "script": "scripts/ident/fit_steering.py " + " ".join(sys.argv[1:]),
        "equation": ("d(delta)/dt = -k(|v|)*u(t - delay) - c(|v|)*delta for |delta| <= max_delta; "
                     "k, c linear between v_pts, constant beyond"),
        "units": {"k": "rad/s per unit input", "c": "1/s", "delay": "s", "max_delta": "rad", "v_pts": "m/s"},
        "rig": {"period": per, "truck": (snap or {}).get("truck", {}).get("id") if current else None,
                "wheelbase_m": (snap or {}).get("truck", {}).get("wheelbase_m") if current else None},
        "v_pts": knots.tolist(), "k_pts": k.round(5).tolist(), "c_pts": c.round(5).tolist(),
        "k_ci95": [np.percentile(R["kb"], 2.5, 0).round(5).tolist(), np.percentile(R["kb"], 97.5, 0).round(5).tolist()]
        if len(R["kb"]) else None,
        "c_ci95": [np.percentile(R["cb"], 2.5, 0).round(5).tolist(), np.percentile(R["cb"], 97.5, 0).round(5).tolist()]
        if len(R["cb"]) else None,
        "v_max_data": float(np.max(Xm["v"])),
        "delay": R["delay"],
        "delay_search": {"grid_s": R["grid"].tolist(), "robust_scale": [float(x) for x in R["scores"]],
                         "log_dt_s": dt, "note": "parabolic refinement between grid points"},
        "max_delta": R["max_delta"],
        "max_delta_definition": ("largest |delta| up to which the outward full-input rate matches the model; above it "
                                 f"every {LOCK_BIN} rad bin is significantly slower (the lock acts)"),
        "lock_analysis": {"outward_full_input_by_abs_delta": R["lock_rows"]},
        "hard_lock_plateaus": pl,
        "hard_lock_note": ("outward full input held >= 0.3 s with the wheel still: the mechanical lock at that speed. "
                           "E2 (parked, full lock both ways) measures it for the current rig."),
        "residuals_rad_s": {"n": int(len(r)), "robust_scale": s, "rms": float(np.sqrt(np.mean(r ** 2))),
                            "q025": float(np.percentile(r, 2.5)), "q975": float(np.percentile(r, 97.5)), "by_speed": by_v},
        "old_lateral_tables_on_same_data": {"robust_scale": robust(r_old), "rms": float(np.sqrt(np.mean(r_old ** 2))),
                                            "n": int(len(r_old)), "v": OLD_V, "k": OLD_K, "c": OLD_C,
                                            "max_delta": OLD_MAX_DELTA, "delay": OLD_DELAY},
        "linearity_in_u": {"gain_ratio_abs_u_ge_0_5_over_lt_0_5_by_v_pt": gain_ratio, "robust_scale_split": s_sp},
        "coverage": cov,
        "other_rigs": others,
        "data": {"files": files, "n_samples": int(len(r)), "dt_s": dt},
        "provenance": L.provenance([os.path.abspath(__file__), os.path.abspath(L.__file__), os.path.abspath(SC.__file__)],
                                   files, map_inputs=False),
    }
    path = L.write_json(args.out, out)
    for kk in ("v_pts", "k_pts", "c_pts", "k_ci95", "c_ci95", "delay", "max_delta", "residuals_rad_s",
               "old_lateral_tables_on_same_data", "linearity_in_u", "other_rigs"):
        print(kk, out[kk])
    print("delay search", [(g, round(x, 5)) for g, x in zip(out["delay_search"]["grid_s"], out["delay_search"]["robust_scale"])])
    print("lock", [(r_["abs_delta"], r_["n"], round(r_["v_median"], 2), round(r_["residual_median"], 3),
                    np.round(r_["residual_ci95"], 3).tolist()) for r_ in R["lock_rows"] if r_["abs_delta"][0] >= 0.3])
    print("plateaus", [(round(p_["abs_delta"], 4), round(p_["v"], 2), round(p_["duration_s"], 2), p_["period"]) for p_ in pl])
    for bd in cov["bands"]:
        print(f"  coverage v {bd['v'][0]:5.2f}-{bd['v'][1]:5.2f} n {bd['n']:5d} h95 {bd['h95'] or float('nan'):.4f} rad/s "
              f"u_valid {bd['u_valid'] if bd['u_valid'] is not None else float('nan'):.4f} "
              f"(|u| q99 {bd.get('abs_u_q99', float('nan')):.4f}; spread rule "
              f"{bd.get('u_valid_spread_rule', float('nan')):.4f}, median rule "
              f"{bd.get('u_valid_median_rule', float('nan')):.4f}; published {cov['published_rule']}); "
              f"tau_int {bd.get('tau_int', float('nan')):.3f} stride {bd.get('stride')} n_eff {bd.get('n_eff')}; "
              f"h1 {bd.get('h1') if bd.get('h1') is None else round(bd['h1'], 5)} "
              f"(Theil-Sen {None if not bd.get('h1_fit') else bd['h1_fit'].get('slope')}, upper "
              f"{None if not bd.get('h1_fit') else bd['h1_fit'].get('upper')}, "
              f"{None if not bd.get('h1_fit') else bd['h1_fit']['n_bins']} bins, h1/k {bd.get('h1_over_k')}); "
              f"u_lim {bd.get('u_lim')} {bd.get('u_lim_failing_bin')}; above u_cov: "
              f"{[(b_['abs_u'], b_['n_eff'], b_['verdict']) for b_ in bd['bins'] if bd['u_valid'] is not None and b_['abs_u_exact'][0] >= bd['u_valid'] - 1e-12]}")
    print("h1/k max", cov["h1_over_k_max"], "other rigs",
          {kk: vv["h1_over_k_max"] for kk, vv in others.items()})
    print("wrote", L.rel(path))


if __name__ == "__main__":
    main()
