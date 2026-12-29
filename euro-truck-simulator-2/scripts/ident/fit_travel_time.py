"""Travel-time prediction error (architecture.md §2.7 "ETA", §2.4.4 sigma_T, §5 E8), passive, from the drive logs.

E8 proper is the new executor's logged legs: lane-DP time-to-go at the start of a leg vs the time the
leg took (event log). No such leg is logged yet. This script evaluates the same kind of prediction on
the logged delivery drives (data/logs/job_*.csv, the old drive loop), so that the error terms that do
not depend on the executor are identified now: starts from standstill, junctions, lights, traffic,
curves.

Prediction (the v_expected rule of §2.7, from what each log shows):
  T_pred = sum ds / v_exp,  v_exp = min(posted limit, v_cap, sqrt(a_y,valid / |kappa|))
  * posted limit: the logged `limit` where `why` = "limit" (telemetry nav_speed_limit); under a traffic
    cap (`why` = lead / light) the last posted limit of the log is carried (limits are piecewise constant);
  * v_cap: the speed cap of the logging driver (ets2bot/run.py FollowParams v_max = 80 km/h). The new
    executor's cap is the 90 km/h limiter; using the logging driver's cap keeps its slower highway speed
    out of the error, so the error measures only what the prediction does not model;
  * curve: kappa = d(heading)/ds of the driven path (least squares over the ticks within one lane width
    W of travel, §4.1), a_y,valid of the rig (kinematic.json, the band at that speed).
Actual: the elapsed time over the same ticks; tick intervals above 3x the median (pauses, loop stalls;
the identlib split rule) are left out of both. Error e = T_actual - T_pred per log (one log = one drive
of a leg), relative error r = e / T_pred.

Status: provisional (provisional_reason in the json): the logged driver's own slowness dominates.

Outputs:
  bound(T_pred) = r_up * T_pred, with r_up the upper end of the two-sided 95 % band of r over the logs
  (ALPHA_95; the largest observed while n < 1 / (ALPHA_95 / 2));
  sigma_T = the robust scale (1.4826 MAD) of e over the logs (s), the resolution at which two predicted
  times of a leg are distinguishable.

    .venv/Scripts/python.exe scripts/ident/fit_travel_time.py      # writes data/ident/travel_time.json
"""
from __future__ import annotations

import json
import math
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import identlib as L  # noqa: E402
from ets2bot import ident as I  # noqa: E402
from ets2bot.contracts import ALPHA_95  # noqa: E402

OUT = os.path.join(I.DATA_DIR, "travel_time.json")
KMH = 3.6
V_CAP_LOGGING_DRIVER = 80 / KMH        # ets2bot/run.py deliver drive: FollowParams(v_max=80 / 3.6)
W_LANE = I.LANE_W                      # §4.1 lane width: the curvature window


def _limits(path: str, n: int) -> np.ndarray:
    import csv
    with open(path, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    lim = np.full(len(rows), np.nan)
    last = np.nan
    for i, r in enumerate(rows):
        if r.get("why") == "limit" and r.get("limit"):
            try:
                last = float(r["limit"])
            except ValueError:
                pass
        lim[i] = last
    return lim


def curvature(x, z, hdg, window_m: float) -> np.ndarray:
    psi = np.unwrap(np.asarray(hdg, float) * 2 * np.pi)
    s = np.r_[0.0, np.cumsum(np.hypot(np.diff(x), np.diff(z)))]
    k = np.zeros(len(s))
    lo = np.searchsorted(s, s - window_m / 2, "left")
    hi = np.searchsorted(s, s + window_m / 2, "right")
    for i in range(len(s)):
        a, b = lo[i], hi[i]
        if b - a >= 3 and s[b - 1] - s[a] > 0:
            ss, pp = s[a:b] - s[a:b].mean(), psi[a:b] - psi[a:b].mean()
            k[i] = float(np.sum(ss * pp) / np.sum(ss * ss))
    return k


def main() -> None:
    st = I.load_steering()
    files = sorted(f for f in os.listdir(L.LOG_DIR) if f.startswith("job_") and f.endswith(".csv"))
    rows, used = [], []
    for f in files:
        p = os.path.join(L.LOG_DIR, f)
        d = L._read_csv(p)
        if d is None or len(d["t"]) < 30:
            continue
        lim_full = _limits(p, len(d["t"]))
        n = min(len(lim_full), len(d["t"]))
        t, x, z, hdg = d["t"][:n], d["x"][:n], d["z"][:n], d["hdg"][:n]
        ds = np.hypot(np.diff(x), np.diff(z))
        dist = float(ds.sum())
        if dist < W_LANE:
            continue
        kap = curvature(x, z, hdg, W_LANE)
        km = 0.5 * (np.abs(kap[:-1]) + np.abs(kap[1:]))
        vm = 0.5 * (np.abs(d["v"][:n][:-1]) + np.abs(d["v"][:n][1:]))
        ayv = np.array([st.a_y_valid_at(v) or st.a_y_valid for v in vm])
        v_curve = np.where(km > 0, np.sqrt(ayv / np.maximum(km, 1e-12)), np.inf)
        lim = lim_full[:n][:-1]
        v_post = np.where(np.isfinite(lim) & (lim > 1.0), lim, np.inf)
        v_exp = np.minimum(np.minimum(v_post, V_CAP_LOGGING_DRIVER), v_curve)
        dt = np.diff(t)
        ok = (dt > 0) & (dt <= 3.0 * float(np.median(dt)))      # the log split rule: gaps (pauses, stalls) out
        T_pred = float(np.sum((ds / v_exp)[ok]))
        T_act = float(np.sum(dt[ok]))
        rows.append({"file": f, "world_m": dist, "T_pred_s": T_pred, "T_actual_s": T_act, "error_s": T_act - T_pred,
                     "rel_error": (T_act - T_pred) / T_pred if T_pred > 0 else float("nan"),
                     "posted_limit_known_fraction": float(np.mean(np.isfinite(lim)))})
        used.append(f)
    r = np.array([x["rel_error"] for x in rows])
    e = np.array([x["error_s"] for x in rows])
    n = len(rows)
    n_min = 1.0 / (ALPHA_95 / 2)
    if n >= n_min:
        r_lo, r_up = (float(np.percentile(r, q, method="inverted_cdf")) for q in (100 * ALPHA_95 / 2, 100 * (1 - ALPHA_95 / 2)))
        rule = "two-sided 95 % band of r (empirical quantiles, inverted_cdf)"
    else:
        r_lo, r_up = float(r.min()), float(r.max())
        rule = f"n = {n} < 1/(ALPHA_95/2) = {n_min:.0f}: the band is the observed range of r"
    sigma = float(1.4826 * np.median(np.abs(e - np.median(e))))
    out = {
        "version": 1, "provisional": True, "transferred": True,
        "provisional_reason": ("the logged drives are the old drive loop's: its own speed control (80 km/h cap, slow "
                               "junctions, long stops behind lead vehicles; median actual / predicted time "
                               f"{1 + float(np.median(r)):.2f}) dominates the error, which the new executor does not "
                               "share; E8 needs the new executor's legs (event log). tripplan treats a provisional "
                               "model as absent (bound and sigma_T 0)"),
        "sigma_T_s": sigma, "rel_error_upper": r_up, "rel_error_lower": r_lo, "rel_error_median": float(np.median(r)),
        "bound": "bound(T_pred) = rel_error_upper x T_pred (s): upper bound of actual - predicted",
        "band_rule": rule,
        "sigma_rule": "1.4826 x MAD of e = T_actual - T_pred over the logs (s)",
        "prediction": ("T_pred = sum ds / min(posted limit, v_cap of the logging driver = 80 km/h, sqrt(a_y,valid / "
                       "|kappa|)); kappa from the driven path over one lane width W"),
        "n_logs": n, "T_pred_range_s": [float(min(x["T_pred_s"] for x in rows)), float(max(x["T_pred_s"] for x in rows))],
        "logs": rows,
        "transfer_note": ("evaluated on the old drive loop's delivery drives (no new-executor leg is logged): the error "
                          "covers starts, junctions, lights, traffic and curves, not the new executor's own speed "
                          "control. Re-identify from the event log (E8: lane-DP togo at leg start vs actual)."),
        "undetermined": ["the new executor's legs (event log), E8 passive",
                         "dependence of the error on leg length: one leg per log, logs of 0.1-6 km"],
        "provenance": L.provenance([os.path.abspath(__file__), os.path.abspath(L.__file__)], used, map_inputs=False),
    }
    out["provenance"].setdefault("inputs", {})[L.rel(I.KIN_FILE)] = L.sha256_file(I.KIN_FILE)
    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=1)
    for x in rows:
        print(f"{x['file']:16s} {x['world_m']:7.0f} m  T_pred {x['T_pred_s']:6.1f}  T_act {x['T_actual_s']:6.1f}  "
              f"e {x['error_s']:6.1f} s  r {x['rel_error']:+.3f}  limit known {x['posted_limit_known_fraction']:.2f}")
    print(f"n {n}: sigma_T {sigma:.1f} s; r band [{r_lo:+.3f}, {r_up:+.3f}] ({rule}); median r {np.median(r):+.3f}")
    print("wrote", L.rel(OUT))


if __name__ == "__main__":
    main()
