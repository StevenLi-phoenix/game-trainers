"""Longitudinal plant identification from the drive logs -> data/ident/longitudinal.json

    .venv/Scripts/python.exe scripts/ident/fit_longitudinal.py            # current rig, full run
    .venv/Scripts/python.exe scripts/ident/fit_longitudinal.py --quick    # coarse grid, 30 draws
    options: --period C  --boot 200  --also A,B (comparison fits of earlier rigs)

Model (per unit effective mass m_eff = m + m_rot; structure from physics, every coefficient fitted):

    dv/dt = k * D(v, u_t) - R(v) - lam g sin(atan(grade)) - B(u_b)

    D(v, u) = (u p - (1 - u) e_p) / max(v, v_c)   engine: linear torque blend between full power
                                                  p (W/kg) at u = 1 and engine drag power e_p at
                                                  u = 0; below v_c the wheel force is capped
    R(v)    = r0 + r2 v^2                         rolling resistance + aerodynamic drag
    B(u)    = min(k_b u, b_sat)                   brake: force proportional to the input, limited
                                                  (tyre / ABS) at b_sat
    lam     = m / m_eff: gravity acts on m, the inertia is m_eff (wheels, driveline, engine);
              lam < 1 is a rig with rotating inertia, lam = 1 one without (fitted, tested below)
    k       = 1 when the drivetrain is engaged, kappa during a gear change: two-state mixture
              fitted by EM (the automatic gearbox interrupts traction for ~1.5 s at each shift;
              the gear is not logged)
    u_t, u_b: commanded throttle / brake through a pure delay d and a first-order lag tau; (d, tau)
              per input chosen on a grid by minimising the robust residual scale

Structure checks (reported, not used): brake map piecewise linear on knots at the deciles of
the brake commands; throttle map piecewise linear on knots (tests the linear blend, which is what
extrapolates the current rig's data, u_t <= 0.85, to full throttle); lam refitted on subsets
(coast only, steep, shallow) and the fit with lam = 1 for comparison.

E4 outputs (architecture.md 5): residual 95 % band by regime, the distinguishable throttle / brake levels
(levels_table), the open-loop speed and position errors vs horizon (sigma_v; the rd52 error box), gear
hunting after full-zero-full throttle reversals (hunting_check).

    --open-loop-only   extend the open-loop errors and add the position error (rd52: both by horizon, out to the
                       longest run in the data) to the published fit (--out), keeping every other field

Grade: from the map (identlib.attach_grade): logged (x, z) matched to the road it is on, road
evaluated as the game's 3D Hermite curve; samples on unmatched stretches are not used.

Acceleration: centred least-squares slope of the logged speed over a window equal to the shorter
identified force lag (the plant cannot change its acceleration faster than that, so a shorter
window adds only noise, a longer one smears real dynamics); the same centred average is applied
to every regressor, so the window does not bias the fit.

Uncertainty: bootstrap over drive-log files (each file is an independent drive), refitting with
the delays held at their identified values.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import math
import os
import sys

import numpy as np
from scipy.optimize import least_squares

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import identlib as L  # noqa: E402

NAMES = ["p", "v_c", "e_p", "r0", "r2", "kappa", "k_b", "b_sat", "lam"]
NP = len(NAMES)
# bounds encode physics only (signs, lam = m/m_eff <= 1), never a preferred value
LO = np.array([0.0, 0.5, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.05])
HI = np.array([50.0, 15.0, 20.0, 1.0, 0.01, 1.0, 50.0, 20.0, 1.0])
TH0 = np.array([6.0, 3.0, 0.5, 0.05, 1e-5, 0.2, 12.0, 6.0, 0.9])


# ------------------------------------------------------------------ data assembly
def assemble(segs, d_t, tau_t, d_b, tau_b, half, v_lo):
    cols = {k: [] for k in ("v", "a", "ut", "ub", "g", "file", "seg", "t", "thr_raw", "brk_raw")}
    for si, s in enumerate(segs):
        d = s.d
        t = d["t"]
        if len(t) < 2 * half + 3:
            continue
        a = L.local_slope(t, d["v"], half)
        thr_d, brk_d = L.delayed(t, d["thr"], d_t), L.delayed(t, d["brk"], d_b)
        ut = L.lag1(t, thr_d, tau_t)
        ub = L.lag1(t, brk_d, tau_b)
        okg = (d["gq"] == 1).astype(float)
        g = np.where(d["gq"] == 1, d["grade"], 0.0)

        def sm(x):
            return L.centred_mean(x, half)
        ut_m, ub_m, g_m, okg_m, v_m = sm(ut), sm(ub), sm(g), sm(okg), sm(d["v"])
        ok = (np.isfinite(a) & np.isfinite(ut_m) & np.isfinite(ub_m) & (okg_m > 0.999)
              & (v_m >= v_lo) & (d["v"] >= v_lo) & np.isfinite(thr_d) & np.isfinite(brk_d))
        idx = np.flatnonzero(ok)
        cols["v"].append(v_m[idx]); cols["a"].append(a[idx]); cols["ut"].append(ut_m[idx])
        cols["ub"].append(ub_m[idx]); cols["g"].append(g_m[idx]); cols["t"].append(t[idx])
        cols["file"].append(np.full(len(idx), s.file, dtype=object)); cols["seg"].append(np.full(len(idx), si))
        cols["thr_raw"].append(d["thr"][idx]); cols["brk_raw"].append(d["brk"][idx])
    return {k: np.concatenate(v) if v else np.array([]) for k, v in cols.items()}


def sub(X, idx):
    return {k: v[idx] for k, v in X.items()}


# ------------------------------------------------------------------ model
def predict(theta, X, chi, gcoef=None, brake=None, throttle=None):
    """chi = 1: drivetrain engaged; chi = 0: gear change (drive and engine drag scaled by kappa);
    a fractional chi gives the mean over the gear-change duty. Grade term: lam * g * sin(theta)
    (lam = m/m_eff, rotating inertia), or gcoef * sin(theta) when gcoef is given.
    `brake` / `throttle`: optional replacement maps (callables of the effective input) used by
    the nonparametric structure checks."""
    p, v_c, e_p, r0, r2, kappa, k_b, b_sat, lam = theta[:NP]
    v, ut, ub, g = X["v"], X["ut"], X["ub"], X["g"]
    ve = np.maximum(v, v_c)
    drive = (throttle(ut) if throttle is not None else ut * p - (1.0 - ut) * e_p) / ve
    sin_t = g / np.sqrt(1.0 + g * g)
    k = chi + (1.0 - chi) * kappa
    B = brake(ub) if brake is not None else np.minimum(k_b * ub, b_sat)
    gc = lam * L.G if gcoef is None else gcoef
    return k * drive - (r0 + r2 * v * v) - gc * sin_t - B


def robust_scale(r: np.ndarray) -> float:
    return float(1.4826 * np.median(np.abs(r - np.median(r))))


def fit_em(X, th0=None, fix_lam=None, iters=12, mixture=True, extra=None, verbose=False):
    """EM over the two drivetrain states with a Huber M-step. fix_lam: hold lam at that value
    (fix_lam = 1: plain g, no rotating inertia; used to test whether the data need lam).

    extra: optional (n_extra, lo, hi, x0, build) for structure checks; build(xe) returns the
    (brake, throttle) replacement maps for predict()."""
    th = (TH0 if th0 is None else np.asarray(th0, float))[:NP].copy()
    lo, hi = LO.copy(), HI.copy()
    if fix_lam is not None:
        lo[8], hi[8], th[8] = fix_lam - 1e-9, fix_lam + 1e-9, fix_lam
    ne = 0
    if extra is not None:
        ne, elo, ehi, ex0, build = extra
        th, lo, hi = np.r_[th, ex0], np.r_[lo, elo], np.r_[hi, ehi]
    th = np.clip(th, lo + 1e-12, hi - 1e-12)
    n = len(X["a"])
    pi_shift = 0.15 if mixture else 0.0
    w0 = np.zeros(n)
    s = 0.15

    def model(tt, chi):
        br = thr = None
        if extra is not None:
            br, thr = build(tt[len(tt) - ne:])
        return predict(tt[:NP], X, chi, None, br, thr)

    sol = None
    for it in range(iters):
        if mixture and it > 0:
            r1 = X["a"] - model(th, 1.0)
            r0_ = X["a"] - model(th, 0.0)
            l1 = (1 - pi_shift) * np.exp(-0.5 * (r1 / s) ** 2)
            l0 = pi_shift * np.exp(-0.5 * (r0_ / s) ** 2)
            w0 = l0 / np.maximum(l0 + l1, 1e-300)
            pi_shift = float(np.clip(np.mean(w0), 1e-3, 0.5))
        sw1, sw0 = np.sqrt(1.0 - w0), np.sqrt(w0)

        def res(tt):
            r = [sw1 * (X["a"] - model(tt, 1.0))]
            if mixture:
                r.append(sw0 * (X["a"] - model(tt, 0.0)))
            return np.concatenate(r)
        sol = least_squares(res, th, bounds=(lo, hi), loss="huber", f_scale=1.345 * s, x_scale="jac", max_nfev=300)
        th = sol.x
        r1 = X["a"] - model(th, 1.0)
        r0_ = X["a"] - model(th, 0.0)
        s_new = robust_scale(np.where(w0 > 0.5, r0_, r1))
        if verbose:
            print(f"   EM {it}: scale {s_new:.4f} pi_shift {pi_shift:.3f} theta {np.round(th[:NP], 4)}", flush=True)
        if it > 2 and abs(s_new - s) < 2e-5:
            s = s_new
            break
        s = s_new
    r1 = X["a"] - model(th, 1.0)
    r0_ = X["a"] - model(th, 0.0)
    return th, {"scale": s, "pi_shift": pi_shift, "w_shift": w0, "r_engaged": r1, "r_shift": r0_,
                "r_assigned": np.where(w0 > 0.5, r0_, r1)}


def hat_basis(u: np.ndarray, knots: np.ndarray) -> np.ndarray:
    """Piecewise-linear interpolation basis on `knots` (column k = hat at knots[k], k >= 1)."""
    B = np.zeros((len(u), len(knots) - 1))
    for k in range(1, len(knots)):
        left = (u - knots[k - 1]) / (knots[k] - knots[k - 1])
        if k + 1 < len(knots):
            right = (knots[k + 1] - u) / (knots[k + 1] - knots[k])
            B[:, k - 1] = np.clip(np.minimum(left, right), 0.0, 1.0)
        else:
            B[:, k - 1] = np.clip(left, 0.0, 1.0)
    return B


def decile_knots(u_raw: np.ndarray, full: bool) -> np.ndarray:
    """0, the deciles of the non-zero commands, and 1.0 if that level occurs; knots closer than
    0.025 (1/40 of the input range) are merged."""
    b = u_raw[u_raw > 0.0]
    if len(b) == 0:
        return np.array([0.0, 1.0])
    ks = [0.0, float(np.min(b))] + [float(q) for q in np.percentile(b[b < 0.99], np.arange(10, 100, 10))] \
        if (b < 0.99).any() else [0.0, float(np.min(b))]
    if full:
        ks.append(1.0)
    out: list[float] = []
    for k in sorted(ks):
        if not out or k - out[-1] >= 0.025:
            out.append(round(k, 4))
        elif k == 1.0:
            out[-1] = 1.0
    return np.array(out)


# ------------------------------------------------------------------ delay identification
def delay_search(segs, v_lo, grid_d, grid_tau, verbose=True):
    """Coordinate grid search: (d, tau) for the throttle with the brake fixed, then the brake, then
    the throttle again. Score = robust residual scale; 3-sample (minimal) derivative, so no
    smoothing is assumed while the lag is still unknown."""
    best_t = (grid_d[len(grid_d) // 2], grid_tau[len(grid_tau) // 2])
    best_b = best_t
    surf = []
    th_w = None
    for rnd, which in enumerate(("thr", "brk", "thr")):
        best = None
        for d in grid_d:
            for tau in grid_tau:
                dt_, tt_ = (d, tau) if which == "thr" else best_t
                db_, tb_ = (d, tau) if which == "brk" else best_b
                X = assemble(segs, dt_, tt_, db_, tb_, 1, v_lo)
                th, info = fit_em(X, th0=th_w, iters=5)
                surf.append({"input": which, "round": rnd, "delay_s": float(d), "lag_s": float(tau),
                             "scale": info["scale"]})
                if best is None or info["scale"] < best[0]:
                    best = (info["scale"], d, tau, th)
        th_w = best[3]
        if which == "thr":
            best_t = best[1:3]
        else:
            best_b = best[1:3]
        if verbose:
            print(f"  delay search round {rnd} ({which}): d={best[1]:.3f} s  tau={best[2]:.3f} s  scale={best[0]:.4f}",
                  flush=True)
    return best_t, best_b, surf


def flat_region(surf, which, best_scale, rel=0.01):
    """(d, tau) combinations within `rel` of the best score in the last round for that input:
    how well the data separate delay from lag."""
    last = max(s["round"] for s in surf if s["input"] == which)
    pts = [(s["delay_s"], s["lag_s"]) for s in surf if s["input"] == which and s["round"] == last
           and s["scale"] <= best_scale * (1 + rel)]
    if not pts:
        return None
    P = np.array(pts)
    return {"delay_s": [float(P[:, 0].min()), float(P[:, 0].max())], "lag_s": [float(P[:, 1].min()), float(P[:, 1].max())],
            "delay_plus_lag_s": [float((P[:, 0] + P[:, 1]).min()), float((P[:, 0] + P[:, 1]).max())],
            "criterion": f"robust residual scale within {rel:.0%} of the minimum"}


# ------------------------------------------------------------------ validation helpers
HORIZONS = (0.1, 0.25, 0.5, 1.0, 2.0, 3.0, 5.0, 10.0)
# Runs start every START_SAMPLES samples (1 s at the logs' 31 ms tick), as before; beyond the last fixed horizon
# the horizons continue at that spacing, out to the longest open-loop run in the data (rd52: the error box needs
# horizons to the longest row time, T_h + T_stop,ub at v_truck_max; the data decide how far they reach).
START_SAMPLES = 32
# A horizon's 2.5 / 97.5 % quantiles need both tails inside its sample: n * 0.025 >= 1, n >= 40 (as the h1 bins
# of E1, docs/notes.md). A horizon with fewer runs is published with its n only.
N_MIN_QUANTILE = 40


def _error_stats(e) -> dict:
    if len(e) < N_MIN_QUANTILE:
        return {"n": len(e)}
    return {"n": len(e), "rms": float(np.sqrt(np.mean(np.square(e)))), "median": float(np.median(e)),
            "q025": float(np.percentile(e, 2.5)), "q975": float(np.percentile(e, 97.5)),
            "p90_abs": float(np.percentile(np.abs(e), 90))}


# The drive logs' resolutions (ets2bot/autopilot.py writes them): t = time.monotonic() - start rounded to 1 ms,
# x and z rounded to 0.01 m, v to 0.01 m/s. time.monotonic is GetTickCount64 on Windows, which advances in steps
# of the system timer, 1/64 s (time.get_clock_info("monotonic").resolution on the logging machine; the logged
# tick intervals are 31, 32, 46, 47, 62 and 63 ms, i.e. k/64 s to the ms).
LOG_T_QUANTUM_S = 1.0 / 64.0
LOG_T_ROUND_S = 1e-3
LOG_POS_RES_M = 0.01
LOG_V_RES_M_S = 0.01


def frame_step_s() -> float:
    """The game's frame step (s): the render_time_us step between consecutive frames, measured (E11,
    data/ident/frame.json render_time_step_max_s; the step is fixed under the frame cap). Each logged position
    advances by the frame's speed times this step per frame (the logs' displacement quanta)."""
    import json  # noqa: PLC0415
    with open(os.path.join(L.OUT_DIR, "frame.json"), encoding="utf-8") as f:
        return float(json.load(f)["render_time_step_max_s"])


def frame_ages(d, F: float) -> np.ndarray:
    """Per sample, the age a_k = t_k - T_k of the logged position: t_k the logged tick time, T_k the time of the
    game frame whose position and speed the tick read (rd62). The logs hold no frame timestamps, so T_k is
    reconstructed from the positions, which advance in whole frames.
    * Frames between samples: n_k = round(ds_k / (v_k F)), ds the logged path increment and v_k the mean of the
      two samples' speeds. It is identified when half a frame's travel exceeds the increment's error bound:
      0.5 v_lo F > sqrt(2) LOG_POS_RES_M + n_k F (LOG_V_RES_M_S / 2 + |dv_k| / 2) (the x, z roundings; the speed
      rounding; the speeds of the frames in between differ from v_k by at most |dv_k|), v_lo = v_k - LOG_V_RES_M_S/2.
    * On a stretch of identified intervals, a_k = S_k + c with S_k = sum (dt_j - n_j F). The read frame is the
      latest at the tick and the logged clock lags the tick by less than one timer step (plus the ms rounding),
      so every a_k lies in the window (-q - r, F + r], q = LOG_T_QUANTUM_S, r = LOG_T_ROUND_S / 2. A stretch
      ends where S's range would exceed that window's width (an interval whose count cannot be right), and c is
      the midpoint of its feasible interval [-q - r - min S, F + r - max S].
    * A sample outside any stretch (at rest, or its counts not identified) has only the window: its midpoint.
    The plugin's publication latency, a constant, is not identified by the logs: it shifts every age alike, so a
    run's two ends cancel it except for (v_end - v_start) times the latency."""
    t, v = d["t"], d["v"]
    q, r = LOG_T_QUANTUM_S, 0.5 * LOG_T_ROUND_S
    lo_w, hi_w = -q - r, F + r
    mid = 0.5 * (lo_w + hi_w)
    a = np.full(len(t), mid)
    if len(t) < 2:
        return a
    ds = np.hypot(np.diff(d["x"]), np.diff(d["z"]))
    vb = 0.5 * (v[1:] + v[:-1])
    dv = np.abs(np.diff(v))
    with np.errstate(divide="ignore", invalid="ignore"):
        n = np.round(ds / (vb * F))
    ok = np.isfinite(n) & (n >= 1) & (0.5 * (vb - 0.5 * LOG_V_RES_M_S) * F
                                       > math.sqrt(2.0) * LOG_POS_RES_M + n * F * 0.5 * (LOG_V_RES_M_S + dv))
    inc = np.diff(t) - np.where(ok, n, 0.0) * F
    width = hi_w - lo_w
    k = 0
    m = len(t) - 1
    while k < m:
        if not ok[k]:
            k += 1
            continue
        S, smin, smax, idx = [0.0], 0.0, 0.0, [k]   # sample k starts the stretch
        j = k
        while j < m and ok[j]:
            s1 = S[-1] + inc[j]
            if max(smax, s1) - min(smin, s1) > width:
                break
            S.append(s1)
            smin, smax = min(smin, s1), max(smax, s1)
            idx.append(j + 1)
            j += 1
        c = 0.5 * ((lo_w - smin) + (hi_w - smax))
        a[idx] = np.asarray(S) + c
        k = j if j > k else k + 1
    return a


def _longest_run(segs, v_lo) -> float:
    """The longest stretch of consecutive valid samples (v >= v_lo, map grade known) in the data (s): an
    open-loop run continues while its samples are valid, so no horizon beyond it has a sample."""
    T = 0.0
    for s in segs:
        d = s.d
        if len(d["t"]) < 100:
            continue
        g = np.where(d["gq"] > 0, d["grade"], np.nan)
        ok = np.isfinite(g) & (d["v"] >= v_lo)
        edges = np.flatnonzero(np.diff(np.r_[0, ok.astype(int), 0]))
        for a, b in zip(edges[0::2], edges[1::2]):
            T = max(T, float(d["t"][b - 1] - d["t"][a]))
    return T


def simulate_check(segs, th, dly, v_lo, pi_shift, horizons=HORIZONS, extend=False):
    """Open-loop speed prediction from the logged inputs + map grade over fixed horizons, starting
    every START_SAMPLES samples (1 s); speed error = predicted - measured, position error = predicted
    - measured distance travelled since the run's start (rd52). The predicted distance is the
    trapezoid integral of the predicted speed over the log's samples; the measured one is the logged
    path's length, the sum of |(x, z)| increments, each sample moved to its tick time by v_k a_k (frame_ages,
    rd62: the logged position is the latest frame's, the logged time the tick's), so it includes any
    telemetry speed bias. Two
    variants: k = 1 (drivetrain engaged throughout) and the mean over the gear-change duty
    (chi = 1 - pi_shift while the throttle is applied). `extend`: after the fixed horizons, one horizon
    per start spacing (START_SAMPLES median log samples) out to the longest run (_longest_run), for both
    errors (architecture.md §5 E4, rd52). Returns (speed, position, measurement)
    tables; measurement = the same runs' trapezoid integral of the logged speed - the logged path length (data
    only)."""
    out, out_s = {}, {}
    hs_all = list(horizons)
    if extend:
        dt_log = float(np.median(np.concatenate([np.diff(s.d["t"]) for s in segs if len(s.d["t"]) > 1])))
        step = START_SAMPLES * dt_log
        T_run = _longest_run(segs, v_lo)
        k = 1
        while float(horizons[-1]) + k * step <= T_run:
            hs_all.append(round(float(horizons[-1]) + k * step, 3))
            k += 1
    errs_m = {h: [] for h in hs_all}
    F = frame_step_s()
    for label, chi_thr in (("engaged", 1.0), ("mean_shift_duty", 1.0 - pi_shift)):
        errs = {h: [] for h in hs_all}
        errs_s = {h: [] for h in hs_all}
        for s in segs:
            d = s.d
            t = d["t"]
            if len(t) < 100:
                continue
            ut = L.lag1(t, np.nan_to_num(L.delayed(t, d["thr"], dly[0])), dly[1])
            ub = L.lag1(t, np.nan_to_num(L.delayed(t, d["brk"], dly[2])), dly[3])
            g = np.where(d["gq"] > 0, d["grade"], np.nan)
            ok = np.isfinite(g) & (d["v"] >= v_lo)
            s_meas = np.r_[0.0, np.cumsum(np.hypot(np.diff(d["x"]), np.diff(d["z"])))] + d["v"] * frame_ages(d, F)
            s_int = np.r_[0.0, np.cumsum(0.5 * (d["v"][1:] + d["v"][:-1]) * np.diff(t))]
            for i0 in np.flatnonzero(ok)[::START_SAMPLES]:
                v = d["v"][i0]
                sp = 0.0
                hs = list(hs_all)
                i = i0
                while i + 1 < len(t) and hs and ok[i]:
                    Xi = {"v": np.array([v]), "ut": np.array([ut[i]]), "ub": np.array([ub[i]]), "g": np.array([g[i]])}
                    a = float(predict(th, Xi, chi_thr if ut[i] > 0.02 else 1.0)[0])
                    v1 = max(0.0, v + a * (t[i + 1] - t[i]))
                    sp += 0.5 * (v + v1) * (t[i + 1] - t[i])
                    v = v1
                    i += 1
                    while hs and t[i] - t[i0] >= hs[0] - 1e-9:
                        h = hs.pop(0)
                        errs[h].append(v - d["v"][i])
                        errs_s[h].append(sp - (s_meas[i] - s_meas[i0]))
                        if label == "engaged":
                            errs_m[h].append((s_int[i] - s_int[i0]) - (s_meas[i] - s_meas[i0]))
        # the fixed horizons keep their published form (every n > 0 with its quantiles); the extension ones (speed
        # and position alike, architecture.md §5 E4: both errors to the longest row time) carry quantiles only where
        # n >= N_MIN_QUANTILE
        out[label] = {f"{h:g}s": (({"n": len(e), "rms": float(np.sqrt(np.mean(np.square(e)))),
                                    "median": float(np.median(e)),
                                    "q025": float(np.percentile(e, 2.5)), "q975": float(np.percentile(e, 97.5)),
                                    "p90_abs": float(np.percentile(np.abs(e), 90))} if e else {"n": 0})
                                  if h in horizons else _error_stats(e)) for h, e in errs.items()}
        out_s[label] = {f"{h:g}s": _error_stats(e) for h, e in errs_s.items()}
    return out, out_s, {f"{h:g}s": _error_stats(e) for h, e in errs_m.items()}


def shift_runs(X, info, ut_min=0.3):
    sel = (info["w_shift"] > 0.5) & (X["ut"] > ut_min)
    seg, t, v = X["seg"], X["t"], X["v"]
    runs = []
    i, n = 0, len(sel)
    while i < n:
        if sel[i]:
            j = i
            while j + 1 < n and sel[j + 1] and seg[j + 1] == seg[i] and t[j + 1] - t[j] < 0.1:
                j += 1
            runs.append((t[j] - t[i], v[i], seg[i], t[i]))
            i = j + 1
        else:
            i += 1
    R = np.array(runs, float) if runs else np.zeros((0, 4))
    return R[R[:, 0] >= 0.3] if len(R) else R          # >= one lag constant: not a noisy sample


def shift_stats(X, info, ut_min=0.3):
    """Gear-change (traction interruption) events while the throttle is on."""
    R = shift_runs(X, info, ut_min)
    drive = X["ut"] > ut_min
    sel = (info["w_shift"] > 0.5) & drive
    return {"n_events": int(len(R)),
            "duration_s": ({"median": float(np.median(R[:, 0])), "p25": float(np.percentile(R[:, 0], 25)),
                            "p75": float(np.percentile(R[:, 0], 75))} if len(R) else None),
            "speed_at_start_m_s": np.percentile(R[:, 1], [10, 25, 50, 75, 90]).round(2).tolist() if len(R) else None,
            "fraction_of_throttle_time": float(np.mean(sel[drive])) if drive.any() else None,
            "throttle_threshold": ut_min}


def hunting_check(segs, X, info, v_edges=(0.0, 2.0, 4.0, 6.0, 8.0, 10.0, 12.0, 14.0, 16.0, 30.0)):
    """OF2 / E4: does switching between full and zero throttle make the gearbox shift?
    A reversal = commanded throttle drops from >= 0.6 to 0 and returns to >= 0.6 within 2 s.
    Gear-change events (traction interruptions found by the EM, the gear is not logged) starting
    within 3 s after the return (delay + lag + one ~1.5 s shift) are counted and compared with the
    count expected from the base rate under throttle at the same speeds (shift frequency depends
    on speed: 2 m/s speed bins); exact Poisson test of observed vs expected."""
    from scipy.stats import poisson
    R = shift_runs(X, info)
    rev_t = {}
    for si, s in enumerate(segs):
        thr, t = s.d["thr"], s.d["t"]
        hi = thr >= 0.6
        times = []
        i = 1
        while i < len(thr):
            if thr[i] <= 0.0 and hi[i - 1]:
                j = i
                while j < len(thr) and not hi[j] and t[j] - t[i] <= 2.0:
                    j += 1
                if j < len(thr) and hi[j] and t[j] - t[i] <= 2.0:
                    times.append(float(t[j]))
                i = j + 1
            else:
                i += 1
        rev_t[si] = times
    drive = X["ut"] > 0.3
    after = np.zeros(len(X["t"]), bool)
    for si, times in rev_t.items():
        m = X["seg"] == si
        for tt in times:
            after |= m & (X["t"] >= tt) & (X["t"] < tt + 3.0)
    dt = float(np.median(np.diff(X["t"][:2000]))) if len(X["t"]) > 10 else 1 / 30
    is_after = []
    for dur, v, si, t0 in R:
        m = (X["seg"] == si) & (np.abs(X["t"] - t0) < 1e-6)
        is_after.append(bool((m & after).any()))
    is_after = np.array(is_after, bool)
    vb = np.digitize(X["v"], v_edges) - 1
    ev_v = np.digitize(R[:, 1], v_edges) - 1 if len(R) else np.zeros(0, int)
    expected = 0.0
    for b in range(len(v_edges) - 1):
        t_base_b = float(np.sum(~after & drive & (vb == b))) * dt
        t_after_b = float(np.sum(after & drive & (vb == b))) * dt
        n_base_b = int(np.sum((ev_v == b) & ~is_after))
        if t_base_b > 0:
            expected += n_base_b / t_base_b * t_after_b
    n_after = int(is_after.sum())
    n_rev = int(sum(len(v) for v in rev_t.values()))
    out = {"reversals_full_zero_full_in_logs": n_rev,
           "throttle_time_after_reversal_s": float(np.sum(after & drive)) * dt,
           "events_after_reversal": n_after, "expected_from_speed_matched_base_rate": expected,
           "events_base": int((~is_after).sum()), "throttle_time_base_s": float(np.sum(~after & drive)) * dt,
           "p_value_poisson_one_sided": float(poisson.sf(n_after - 1, expected)) if expected > 0 else None}
    if n_rev < 10:
        out["verdict"] = "undetermined: fewer than 10 full-zero-full reversals in the logs"
    elif out["p_value_poisson_one_sided"] is not None and out["p_value_poisson_one_sided"] < 0.05:
        out["verdict"] = ("indicated: more gear changes after reversals than the speed-matched base rate (one-sided "
                          "p < 0.05); not conclusive, the gear is not logged and the event detector can also respond "
                          "to throttle transients; E4 live with gear logging decides")
    else:
        out["verdict"] = "not indicated at 95 % (speed-matched); E4 live with gear logging confirms"
    return out


def band_tables(info, X):
    """95 % prediction band of the acceleration: empirical 2.5 / 97.5 % quantiles of the residual
    in the engaged state (the unexplained variation over the derivative window, incl. measurement
    noise). The loader adds the parameter uncertainty (bootstrap draws) at (v, u)."""
    eng = info["w_shift"] < 0.5
    r = info["r_engaged"][eng]
    q = np.percentile(r, [2.5, 97.5])
    by_regime = {}
    for nm, m in (("coast", (X["ut"] < 0.02) & (X["ub"] < 0.02)), ("throttle", (X["ut"] >= 0.02) & (X["ub"] < 0.02)),
                  ("brake", X["ub"] >= 0.02)):
        rr = info["r_engaged"][eng & m]
        if len(rr) > 30:
            qq = np.percentile(rr, [2.5, 97.5])
            by_regime[nm] = {"n": int(len(rr)), "q025": float(qq[0]), "q975": float(qq[1]),
                             "half_width": float(0.5 * (qq[1] - qq[0]))}
    return {"residual_q025": float(q[0]), "residual_q975": float(q[1]), "residual_half_width": float(0.5 * (q[1] - q[0])),
            "by_regime": by_regime, "convention": "two-sided 95 % (architecture.md 4.1, category P)"}


def levels_table(th, draws, band, v_list=(2.0, 5.0, 10.0, 15.0, 20.0, 25.0)):
    """Distinguishable input levels (architecture.md 2.3.3): COAST, FULL and FULL_BRAKE always; an
    intermediate input is a level when its predicted acceleration interval does not overlap the
    interval of the previous level nor that of the end level (FULL or FULL_BRAKE). Interval =
    prediction +- hypot(band95 half-width of the input's regime (coast / throttle / brake),
    1.96 * bootstrap sd of the prediction)."""
    reg = band["by_regime"]
    hw = {k: reg[k]["half_width"] if k in reg else band["residual_half_width"] for k in ("coast", "throttle", "brake")}
    out = {}
    D = np.asarray(draws)[:50] if len(draws) else np.zeros((0, NP))
    grid = np.round(np.arange(0.0, 1.0001, 0.005), 3)
    for v in v_list:
        def accs(ut, ub):
            Xg = {"v": np.full(len(ut), v), "ut": np.asarray(ut, float), "ub": np.asarray(ub, float), "g": np.zeros(len(ut))}
            a = predict(th, Xg, 1.0)
            sd = np.std([predict(d, Xg, 1.0) for d in D], axis=0) if len(D) else np.zeros(len(ut))
            h0 = np.where(Xg["ub"] >= 0.02, hw["brake"], np.where(Xg["ut"] >= 0.02, hw["throttle"], hw["coast"]))
            return a, np.hypot(h0, 1.96 * sd)

        def walk(a, h):
            lv = [0]
            for i in range(1, len(grid) - 1):
                if abs(a[i] - a[lv[-1]]) > h[i] + h[lv[-1]] and abs(a[-1] - a[i]) > h[i] + h[-1]:
                    lv.append(i)
            return lv + [len(grid) - 1]
        at, ht = accs(grid, np.zeros_like(grid))
        ab, hb = accs(np.zeros_like(grid), grid)
        tl, bl = walk(at, ht), walk(ab, hb)
        out[f"{v:g}"] = {"throttle_levels": grid[tl].tolist(), "a_throttle_levels": at[tl].round(3).tolist(),
                         "half_width_throttle_levels": ht[tl].round(3).tolist(),
                         "full_vs_coast_distinguishable": bool(abs(at[-1] - at[0]) > ht[-1] + ht[0]),
                         "brake_levels": grid[bl].tolist(), "a_brake_levels": ab[bl].round(3).tolist(),
                         "half_width_brake_levels": hb[bl].round(3).tolist()}
    return out


def residual_u_v_table(X, info):
    """Median engaged-state residual by (throttle, speed) cell, brake released: where the throttle
    map is and is not adequate."""
    eng = (info["w_shift"] < 0.5) & (X["ub"] < 0.02)
    ue = [0.0, 0.02, 0.2, 0.4, 0.6, 0.75, 1.0]
    ve = [0.0, 2.0, 3.5, 5.0, 7.0, 9.0, 11.0, 13.0, 15.0, 18.0, 30.0]
    r = info["r_engaged"]
    cells = []
    for i in range(len(ue) - 1):
        for j in range(len(ve) - 1):
            m = eng & (X["ut"] >= ue[i]) & (X["ut"] < ue[i + 1]) & (X["v"] >= ve[j]) & (X["v"] < ve[j + 1])
            if m.sum() >= 20:
                cells.append({"u": [ue[i], ue[i + 1]], "v": [ve[j], ve[j + 1]], "n": int(m.sum()),
                              "median": round(float(np.median(r[m])), 3), "robust_scale": round(robust_scale(r[m]), 3)})
    return cells


def residual_tables(X, info):
    r, w = info["r_engaged"], info["w_shift"]
    eng = w < 0.5

    def st(mask):
        rr = r[mask & eng]
        return {"n": int(len(rr)), "median": float(np.median(rr)) if len(rr) else None,
                "robust_scale": robust_scale(rr) if len(rr) > 5 else None}
    reg = {"coast": st((X["ut"] < 0.02) & (X["ub"] < 0.02)),
           "throttle": st((X["ut"] >= 0.02) & (X["ub"] < 0.02)),
           "brake": st(X["ub"] >= 0.02)}
    byv = {}
    for lo, hi in ((0, 3), (3, 6), (6, 9), (9, 12), (12, 15), (15, 18), (18, 23)):
        m = (X["v"] >= lo) & (X["v"] < hi)
        if (m & eng).sum() > 30:
            byv[f"{lo}-{hi}"] = st(m)
    byg = {}
    for lo, hi in ((-1, -0.04), (-0.04, -0.02), (-0.02, -0.005), (-0.005, 0.005), (0.005, 0.02), (0.02, 0.04), (0.04, 1)):
        m = (X["g"] >= lo) & (X["g"] < hi)
        row = {}
        for nm, mm in (("coast", (X["ut"] < 0.02) & (X["ub"] < 0.02)), ("throttle", (X["ut"] >= 0.02) & (X["ub"] < 0.02)),
                       ("brake", X["ub"] >= 0.02)):
            if (m & mm & eng).sum() > 20:
                row[nm] = st(m & mm)
        byg[f"{lo:+.3f}..{hi:+.3f}"] = row
    return reg, byv, byg


# ------------------------------------------------------------------ structure checks
def brake_check(X, th, knots):
    nk = len(knots) - 1

    def build(xe):
        return (lambda ub: hat_basis(ub, knots) @ xe), None
    x0 = np.minimum(th[6] * knots[1:], th[7])
    thc, info = fit_em(X, th0=th, extra=(nk, np.zeros(nk), np.full(nk, 30.0), x0, build), iters=6)
    m = (X["ub"] > 0.02) & (info["w_shift"] < 0.5)
    return {"knots": knots.tolist(), "B_at_knots": thc[NP:].round(4).tolist(),
            "parametric_at_knots": np.minimum(th[6] * knots[1:], th[7]).round(4).tolist(),
            "brake_samples_robust_scale_knots": robust_scale(info["r_engaged"][m]) if m.any() else None,
            "samples_per_interval": [int(np.sum((X["ub"] > knots[k]) & (X["ub"] <= knots[k + 1])))
                                     for k in range(len(knots) - 1)]}


def throttle_check(X, th):
    """Throttle map phi(u) on knots: D = phi(u)/max(v, v_c) with phi(0) = -e_p; compare with the
    linear blend u p - (1 - u) e_p."""
    knots = decile_knots(X["ut"][X["ut"] > 0.02], full=bool((X["ut"] > 0.97).any()))
    u_top = float(np.percentile(X["ut"], 99.9))
    if u_top - knots[-1] >= 0.025:          # cover the top of the data range too
        knots = np.r_[knots, round(u_top, 4)]
    nk = len(knots) - 1

    def build(xe):
        def thr(ut):
            return -th_cur[2] * (1 - hat_basis(ut, knots).sum(1)) + hat_basis(ut, knots) @ xe
        return None, thr
    th_cur = th
    x0 = knots[1:] * th[0] - (1 - knots[1:]) * th[2]
    thc, info = fit_em(X, th0=th, extra=(nk, np.full(nk, -20.0), np.full(nk, 50.0), x0, build), iters=6)
    lin = knots[1:] * th[0] - (1 - knots[1:]) * th[2]
    cnt = [int(np.sum((X["ut"] > knots[k]) & (X["ut"] <= knots[k + 1]))) for k in range(nk)]
    return {"knots": knots.tolist(), "phi_at_knots_W_per_kg": thc[NP:].round(4).tolist(),
            "linear_blend_at_knots": lin.round(4).tolist(), "samples_per_interval": cnt}


# ------------------------------------------------------------------ main
def fit_period(segs_all, per, v_lo, boot, quick, verbose=True):
    segs = [s for s in segs_all if s.period == per]
    dt_med = float(np.median(np.concatenate([np.diff(s.d["t"]) for s in segs])))
    if quick:
        grid_d, grid_tau = (0.0, 0.1, 0.2, 0.3), (0.0, 0.15, 0.3, 0.5)
    else:
        grid_d = tuple(np.round(np.arange(0.0, 0.33, dt_med), 3))       # one log tick steps
        grid_tau = (0.0, 0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.4, 0.5, 0.7)
    if verbose:
        print(f"  {len(segs)} segments, {sum(len(s) for s in segs)} rows, dt {dt_med * 1000:.1f} ms; delay grid "
              f"{len(grid_d)}x{len(grid_tau)}", flush=True)
    (d_t, tau_t), (d_b, tau_b), surf = delay_search(segs, v_lo, grid_d, grid_tau, verbose)
    lag = max(min(tau_t, tau_b), dt_med)
    half = max(1, int(round(lag / dt_med / 2.0)))
    X = assemble(segs, d_t, tau_t, d_b, tau_b, half, v_lo)
    th, info = fit_em(X, verbose=verbose)
    # grade-coefficient consistency: lam refitted on coast-only and on |grade| > 3 % subsets
    coast = (X["ut"] < 0.02) & (X["ub"] < 0.02)
    steep = np.abs(X["g"]) > 0.03
    lam_sub = {}
    for nm, m in (("coast_only", coast), ("abs_grade_gt_3pct", steep), ("abs_grade_le_3pct", ~steep)):
        if m.sum() > 200:
            ths, _ = fit_em(sub(X, np.flatnonzero(m)), th0=th, iters=6)
            lam_sub[nm] = {"lam": float(ths[8]), "n": int(m.sum())}
    th_nomix, info_nomix = fit_em(X, th0=th, mixture=False)
    th_g, info_g = fit_em(X, th0=np.r_[th[:8], 1.0], fix_lam=1.0, iters=8)
    files = np.unique(X["file"])
    rng = np.random.default_rng(12345)
    by_file = {f: np.flatnonzero(X["file"] == f) for f in files}
    draws = []
    for b in range(boot):
        pick = rng.choice(files, size=len(files), replace=True)
        Xb = sub(X, np.concatenate([by_file[f] for f in pick]))
        thb, _ = fit_em(Xb, th0=th, iters=5)
        draws.append(thb)
        if verbose and (b + 1) % 25 == 0:
            print(f"  bootstrap {b + 1}/{boot}", flush=True)
    draws = np.array(draws) if draws else np.zeros((0, NP))
    r = info["r_assigned"]
    reg, byv, byg = residual_tables(X, info)
    res = {
        "segs": segs, "X": X, "theta": th, "info": info, "draws": draws, "dt": dt_med, "half": half,
        "delays": {"throttle": {"delay_s": d_t, "lag_s": tau_t, "flat_region": flat_region(surf, "thr", min(
            s["scale"] for s in surf if s["input"] == "thr" and s["round"] == 2))},
                   "brake": {"delay_s": d_b, "lag_s": tau_b, "flat_region": flat_region(surf, "brk", min(
                       s["scale"] for s in surf if s["input"] == "brk"))}},
        "grade": {"lam": float(th[8]), "lam_g_m_s2": float(th[8] * L.G),
                  "lam_boot_ci95": np.percentile(draws[:, 8], [2.5, 97.5]).tolist() if len(draws) else None,
                  "subsets": lam_sub,
                  "lam_fixed_1_fit": {"robust_scale": info_g["scale"],
                                      "params": dict(zip(NAMES[:8], th_g[:8].round(5).tolist()))}},
        "residuals": {"n": int(len(r)), "robust_scale": info["scale"], "rms": float(np.sqrt(np.mean(r ** 2))),
                      "mean": float(np.mean(r)), "median": float(np.median(r)), "p05": float(np.percentile(r, 5)),
                      "p95": float(np.percentile(r, 95)),
                      "rms_if_always_engaged": float(np.sqrt(np.mean(info["r_engaged"] ** 2))),
                      "robust_scale_without_mixture": info_nomix["scale"]},
        "by_regime": reg, "by_speed": byv, "by_grade": byg,
        "no_mixture_params": dict(zip(NAMES, th_nomix.round(5).tolist())),
        "shift": shift_stats(X, info) | {"pi_shift": info["pi_shift"]},
        "files": [str(f) for f in files],
        "coverage": {"throttle_effective_p99_9": float(np.percentile(X["ut"], 99.9)),
                     "throttle_command_max": float(np.max(X["thr_raw"])),
                     "brake_effective_max": float(np.max(X["ub"])),
                     "brake_command_levels_p": np.percentile(X["brk_raw"][X["brk_raw"] > 0], [1, 25, 50, 75, 99]).round(3).tolist()
                     if (X["brk_raw"] > 0).any() else [],
                     "brake_effective_above_sat_n": int(np.sum(X["ub"] * th[6] > th[7])),
                     "speed_p01_p99": [float(np.percentile(X["v"], 1)), float(np.percentile(X["v"], 99))]},
    }
    res["brake_check"] = brake_check(X, th, decile_knots(X["brk_raw"], full=bool((X["brk_raw"] >= 0.99).any())))
    res["throttle_check"] = throttle_check(X, th)
    res["sim"], res["sim_pos"], res["sim_meas"] = simulate_check(segs, th, (d_t, tau_t, d_b, tau_b), v_lo, info["pi_shift"],
                                                extend=True)
    res["band"] = band_tables(info, X)
    res["levels"] = levels_table(th, draws, res["band"])
    res["hunting"] = hunting_check(segs, X, info)
    res["resid_u_v"] = residual_u_v_table(X, info)
    return res


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--period", default=None, help="job period to fit (default: the latest = the current rig)")
    ap.add_argument("--boot", type=int, default=200)
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--also", default="", help="earlier periods to fit for comparison, e.g. A,B")
    ap.add_argument("--out", default="longitudinal.json")
    ap.add_argument("--open-loop-only", action="store_true",
                    help="extend the open-loop errors (speed and position) of the published fit in --out to the "
                         "longest run, from its params, delays, gear-change duty and v_min, keeping every other field")
    args = ap.parse_args()
    if args.open_loop_only:
        open_loop_only(args.out)
        return

    snap = L.load_snapshot()
    segs_all = L.load_logs(min_rows=30)
    pers = L.periods(snap)
    L.label_periods(segs_all, pers)
    L.attach_grade(segs_all)
    per = args.period or pers[-1].label
    pinfo = next(p for p in pers if p.label == per)
    current = per == pers[-1].label and snap is not None

    # clutch-slip floor: speed at idle rpm in first gear (rig snapshot: gear ratios, wheel radius,
    # idle rpm); below it the drivetrain cannot be engaged, so the model is not fitted there
    tr = (snap or {}).get("truck", {})
    idle_rpm = float((snap or {}).get("idle_rpm") or 550.0)
    if tr.get("forward_ratios"):
        r_w = float(np.mean([w["radius"] for w in tr["wheels"] if not w["steerable"]]))
        v_lo = idle_rpm * 2 * math.pi / 60 * r_w / (tr["forward_ratios"][0] * tr["differential_ratio"])
    else:
        v_lo = 0.7
    print(f"period {per}: cargo {pinfo.cargo_mass_kg} kg ({pinfo.cargo_mass_source}); v_min {v_lo:.2f} m/s", flush=True)
    res = fit_period(segs_all, per, v_lo, 30 if args.quick else args.boot, args.quick)
    th, draws = res["theta"], res["draws"]
    par = {nm: {"value": float(th[i]),
                "boot_ci95": np.percentile(draws[:, i], [2.5, 97.5]).tolist() if len(draws) else None,
                "boot_sd": float(np.std(draws[:, i])) if len(draws) else None,
                "at_bound": bool(th[i] <= LO[i] + 1e-6 or th[i] >= HI[i] - 1e-6)}
           for i, nm in enumerate(NAMES)}
    mass = snap.get("mass_total_kg") if current else None
    vgrid = np.arange(0.0, 26.0, 1.0)

    def curve(theta, ut, ub):
        Xg = {"v": vgrid, "ut": np.full_like(vgrid, ut), "ub": np.full_like(vgrid, ub), "g": np.zeros_like(vgrid)}
        return predict(theta, Xg, 1.0)
    amax_d = np.array([curve(d, 1.0, 0.0) for d in draws]) if len(draws) else None
    bmax_d = np.array([-curve(d, 0.0, 1.0) for d in draws]) if len(draws) else None
    for k, v in par.items():
        print(f"  {k:6s} {v['value']:+.5f}  CI95 {np.round(v['boot_ci95'], 5) if v['boot_ci95'] else ''}"
              f"{'  (at bound)' if v['at_bound'] else ''}")
    for k in ("delays", "grade", "residuals", "by_regime", "shift", "coverage", "brake_check", "throttle_check", "sim",
              "band", "levels", "hunting"):
        print(k, res[k])
    lam = float(th[8])
    m_rot = mass * (1.0 / lam - 1.0) if mass else None

    out = {
        "model": "longitudinal", "version": 2, "provisional": False,
        "fit_date": _dt.datetime.now().isoformat(timespec="seconds"),
        "script": "scripts/ident/fit_longitudinal.py " + " ".join(sys.argv[1:]),
        "equation": ("dv/dt = k*(u_t*p - (1-u_t)*e_p)/max(v, v_c) - (r0 + r2*v^2) - lam*g*sin(atan(grade)) "
                     "- min(k_b*u_b, b_sat);  u_t, u_b = commanded throttle/brake through delay + first-order "
                     "lag;  k = 1 drivetrain engaged, k = kappa during a gear change; all coefficients per unit "
                     "effective mass m_eff = m + m_rot, lam = m/m_eff"),
        "units": {"p": "W/kg", "e_p": "W/kg", "v_c": "m/s", "r0": "m/s^2", "r2": "1/m", "kappa": "-",
                  "k_b": "m/s^2 per unit brake", "b_sat": "m/s^2", "lam": "-"},
        "g": L.G,
        "rig": {"period": per, "cargo": pinfo.cargo, "cargo_mass_kg": pinfo.cargo_mass_kg,
                "cargo_mass_source": pinfo.cargo_mass_source,
                "truck": tr.get("id") if current else None,
                "trailer": ((snap or {}).get("trailers") or [{}])[0].get("id") if current else None,
                "mass_total_kg": mass,
                "mass_source": ("truck chassis kerb_weight + trailer_mass (game defs) + job_cargo_mass (telemetry); "
                                "data/ident/rig_snapshot.json") if mass else "unknown"},
        "params": {k: v["value"] for k, v in par.items()},
        "params_uncertainty": par,
        "params_draws": {"names": NAMES, "rows": np.asarray(draws)[:50].round(6).tolist(),
                         "note": "first 50 file-bootstrap refits, for prediction uncertainty at (v, u) in the loader"},
        "delays": res["delays"],
        "v_min_valid": v_lo,
        "v_min_valid_reason": f"idle rpm ({idle_rpm:.0f}) in first gear; below it the clutch slips (model not fitted)",
        "derivative_window": {"samples": 2 * res["half"] + 1, "seconds": round((2 * res["half"] + 1) * res["dt"], 3),
                              "reason": "centred LS slope over the shorter identified force lag; regressors averaged alike"},
        "grade_check": res["grade"] | {"note": ("lam = m/m_eff fitted; lam = 1 would be a rig without rotating "
                                                 "inertia. Refits on subsets test that one lam explains coast, "
                                                 "steep and shallow grades alike.")},
        "residuals_m_s2": res["residuals"],
        "residuals_by_regime": res["by_regime"],
        "residuals_by_speed": res["by_speed"],
        "residuals_by_grade": res["by_grade"],
        "residuals_by_throttle_and_speed": res["resid_u_v"],
        "open_loop_speed_error_m_s": res["sim"],
        "open_loop_position_error_m": res["sim_pos"],
        "open_loop_position_measurement_m": res["sim_meas"],
        "open_loop_note": OPEN_LOOP_NOTE,
        "gear_change": res["shift"] | {"kappa": float(th[5])},
        "gear_hunting": res["hunting"],
        "sigma_a_m_s2": res["residuals"]["robust_scale"],
        "sigma_a_note": ("robust (MAD) scale of the acceleration residual over the derivative window, all states; "
                         "band95 is the 2.5-97.5 % quantile half-width of the engaged-state residual"),
        "band95": res["band"],
        "levels": {"by_speed_m_s": res["levels"],
                   "rule": ("from COAST towards FULL / FULL_BRAKE, the next level is the nearest input whose predicted "
                            "acceleration interval (band95 combined with the bootstrap parameter spread, 95 %) does "
                            "not overlap the previous level's"), "grade": 0.0, "mass_kg": mass},
        "no_mixture_params": res["no_mixture_params"],
        "brake_structure_check": res["brake_check"],
        "throttle_structure_check": res["throttle_check"],
        "coverage": res["coverage"],
        "a_max_table": {"v": vgrid.tolist(), "a": curve(th, 1.0, 0.0).round(4).tolist(),
                        "ci95": [np.percentile(amax_d, 2.5, 0).round(4).tolist(), np.percentile(amax_d, 97.5, 0).round(4).tolist()]
                        if amax_d is not None else None, "grade": 0.0},
        "b_max_table": {"v": vgrid.tolist(), "b": (-curve(th, 0.0, 1.0)).round(4).tolist(),
                        "ci95": [np.percentile(bmax_d, 2.5, 0).round(4).tolist(), np.percentile(bmax_d, 97.5, 0).round(4).tolist()]
                        if bmax_d is not None else None, "grade": 0.0},
        "data": {"files": res["files"], "n_samples": int(len(res["X"]["a"])),
                 "selection": "rig period, v >= v_min_valid, grade matched on a map road (gq == 1)"},
        "mass_scaling": {"reference_mass_kg": mass, "m_rot_kg": m_rot,
                         "m_rot_from": "m_ref * (1/lam - 1): equivalent rotating mass (gear-averaged), mass independent",
                         "rule": {"m_eff": "m + m_rot", "lam": "m / m_eff",
                                  "scale_by_m_eff_ref_over_m_eff": ["p", "e_p", "r2", "k_b"],
                                  "scale_by_lam_over_lam_ref": ["r0", "b_sat"],
                                  "unchanged": ["v_c", "kappa"]},
                         "notes": ("Engine power, engine drag, aero and brake force are truck properties (force / power), "
                                   "rolling resistance and the tyre friction limit are proportional to m g; v_c = power / "
                                   "force cap is a truck property. These are physics assumptions: the logs hold one "
                                   "mass per rig, so they do not test them (docs/notes.md, open items).")},
        "provenance": L.provenance([os.path.abspath(__file__), os.path.abspath(L.__file__)], res["files"]),
    }
    if args.also:
        out["other_rigs"] = {}
        for lab in [x for x in args.also.split(",") if x]:
            pl = next(p_ for p_ in pers if p_.label == lab)
            print(f"\n=== comparison fit, period {lab}", flush=True)
            r2_ = fit_period(segs_all, lab, v_lo, 0, args.quick, verbose=False)
            out["other_rigs"][lab] = {"cargo": pl.cargo, "cargo_mass_kg": pl.cargo_mass_kg,
                                      "cargo_mass_source": pl.cargo_mass_source,
                                      "params": dict(zip(NAMES, r2_["theta"].round(5).tolist())),
                                      "delays": r2_["delays"], "grade_check": r2_["grade"],
                                      "residuals_m_s2": r2_["residuals"], "gear_change": r2_["shift"],
                                      "throttle_structure_check": r2_["throttle_check"],
                                      "brake_structure_check": r2_["brake_check"],
                                      "coverage": r2_["coverage"], "n_files": len(r2_["files"])}
            print(lab, out["other_rigs"][lab]["params"], r2_["grade"], r2_["residuals"]["robust_scale"],
                  r2_["throttle_check"], flush=True)
    path = L.write_json(args.out, out)
    print("\nwrote", L.rel(path))


OPEN_LOOP_NOTE = ("simulate_check: runs start every START_SAMPLES log samples; signed predicted - measured; speed "
                  "from the logged speed, position = distance travelled since the run's start (predicted: trapezoid "
                  "of the predicted speed; measured: the logged path length). Horizons: the fixed ones to 10 s, then "
                  "one per start spacing out to the longest valid run in the data (rd52: both errors to the "
                  "longest row time); beyond 10 s quantiles only where n >= 40 (both 2.5 % tails inside the "
                  "sample), else n alone; the position at every horizon likewise. "
                  "Each logged position is moved to its tick time (rd62): + v a, a = the age of the frame it was read "
                  "from (frame_ages: reconstructed from the frame-quantised positions, the logs hold no frame "
                  "timestamps). open_loop_position_measurement_m: the same runs' trapezoid integral of the logged "
                  "speed - that position (data only, no model): the resolution of the measured position.")


def open_loop_only(name: str) -> None:
    """Extend the published fit's open-loop errors (the same period's logs, parameters, delays, gear-change duty
    and v_min as the full run) to the longest run and add the position error, keeping every other field. The
    recomputed speed table must reproduce every published horizon exactly (same inputs, same computation),
    else nothing is written."""
    import json  # noqa: PLC0415
    path = os.path.join(L.OUT_DIR, name)
    with open(path, encoding="utf-8") as f:
        pub = json.load(f)
    th = np.array([float(pub["params"][k]) for k in NAMES])
    dl = pub["delays"]
    dly = (float(dl["throttle"]["delay_s"]), float(dl["throttle"]["lag_s"]),
           float(dl["brake"]["delay_s"]), float(dl["brake"]["lag_s"]))
    v_lo = float(pub["v_min_valid"])
    pi_shift = float(pub["gear_change"]["pi_shift"])
    snap = L.load_snapshot()
    segs_all = L.load_logs(min_rows=30)
    pers = L.periods(snap)
    L.label_periods(segs_all, pers)
    L.attach_grade(segs_all)
    per = pub["rig"]["period"]
    segs = [s for s in segs_all if s.period == per]
    # the published files are those that gave fit rows; the open-loop runs use every segment of the period, as
    # the full run does (the exact reproduction of the published speed rows below checks they are the same)
    missing = sorted(set(pub["data"]["files"]) - {s.file for s in segs})
    if missing:
        raise SystemExit(f"period {per}: the published fit's logs {missing} are not in this period now")
    sp, ps, pm = simulate_check(segs, th, dly, v_lo, pi_shift, extend=True)
    old = pub["open_loop_speed_error_m_s"]
    for label, rows in old.items():
        for h, row in rows.items():
            if sp[label].get(h) != row:
                raise SystemExit(f"open-loop speed error {label} {h}: {sp[label].get(h)} != published {row}")
    pub["open_loop_speed_error_m_s"] = sp
    pub["open_loop_position_error_m"] = ps
    pub["open_loop_position_measurement_m"] = pm
    pub["open_loop_note"] = OPEN_LOOP_NOTE
    pub["open_loop_script"] = ("scripts/ident/fit_longitudinal.py --open-loop-only, "
                               + _dt.datetime.now().isoformat(timespec="seconds"))
    # the code is now this script (it reproduces the published fields, checked above for the open-loop runs; the
    # rest of the fit is unchanged), the data the same logs (as in main)
    pub["provenance"] = L.provenance([os.path.abspath(__file__), os.path.abspath(L.__file__)], pub["data"]["files"])
    fj = os.path.join(L.OUT_DIR, "frame.json")                  # frame_step_s's input
    pub["provenance"].setdefault("inputs", {})[L.rel(fj)] = L.sha256_file(fj)
    print("longest valid run", round(_longest_run(segs, v_lo), 2), "s")
    for h in ps["engaged"]:
        print("engaged", h, "speed", sp["engaged"][h], "position", ps["engaged"][h], "measurement", pm[h])
    out = L.write_json(name, pub)
    print("wrote", L.rel(out))


if __name__ == "__main__":
    main()
