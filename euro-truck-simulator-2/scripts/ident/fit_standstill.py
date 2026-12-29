"""Standstill threshold (architecture.md §2.3.3 PARK_HOLD, §5 E5: "standstill speed threshold"): the largest
telemetry |speed| a truly stationary truck reports, from the drive logs.

Stationary samples. A run of consecutive log rows with identical logged pose (x, z, hdg) bounds the
mean speed over the run by the position resolution: |dx|, |dz| < res_x, so mean |v| < sqrt(2) res_x / T.
A run counts as stationary when that bound is below what the speed log itself resolves (res_v / 2,
the rounding half-step), i.e. T >= T_min = sqrt(2) res_x / (res_v / 2). Its first and last rows are
dropped (the pose may change between them and their neighbours). Rows are classed by the pedals:
released = both commands 0 for at least t_settle before the row, where t_settle = d + tau ln(1/res_u)
is the time after which a full command, through the identified pure delay d and first-order lag tau
(data/ident/longitudinal.json), has decayed below the logged input resolution res_u; throttle / brake
= that pedal commanded within t_settle.

Threshold (pedals released). The logged speed is rounded to res_v, so the true value lies within
+-res_v/2 of it. v_max = the larger magnitude of the two-sided 95 % band (ALPHA_95, contracts.py) of
the logged signed speed, plus res_v / 2. The 95 % upper bound on the probability that a stationary
sample (or run) exceeds v_max is 1 - ALPHA_95^(1/n) when none of n did (exact binomial, zero events).

    .venv/Scripts/python.exe scripts/ident/fit_standstill.py       # writes data/ident/standstill.json
    (after fit_longitudinal.py; --longitudinal PATH reads the pedal delays from another file)
"""
from __future__ import annotations

import argparse
import csv
import datetime as _dt
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import identlib as L  # noqa: E402
from ets2bot.contracts import ALPHA_95  # noqa: E402

# Logger resolution (ets2bot/autopilot.py drive_path: round(pose.x, 2), round(t.speed, 2), round(hdg, 5))
RES_X = 0.01      # m
RES_V = 0.01      # m/s
RES_U = 0.001     # pedal command (round(thr, 3))
T_MIN = float(np.hypot(RES_X, RES_X) / (RES_V / 2))   # s


def _col(rows, k):
    out = np.full(len(rows), np.nan)
    for i, r in enumerate(rows):
        try:
            out[i] = float(r[k])
        except (KeyError, TypeError, ValueError):
            pass
    return out


def recent_max(t: np.ndarray, u: np.ndarray, window: float) -> np.ndarray:
    """max(u) over rows with t in [t_k - window, t_k] (log rows are time-ordered)."""
    lo = np.searchsorted(t, t - window, side="left")
    return np.array([np.nanmax(u[a:k + 1]) for k, a in enumerate(lo)])


def stationary_runs(path: str, settle: dict[str, float]) -> list[dict]:
    with open(path, encoding="utf-8", errors="replace") as fh:
        rows = list(csv.DictReader(fh))
    if len(rows) < 4 or not {"t", "x", "z", "hdg", "v", "thr", "brk"} <= set(rows[0]):
        return []
    t, x, z, h, v, thr, brk = (_col(rows, k) for k in ("t", "x", "z", "hdg", "v", "thr", "brk"))
    vtxt = [r["v"] for r in rows]
    thr_recent, brk_recent = recent_max(t, thr, settle["throttle"]), recent_max(t, brk, settle["brake"])
    same = (np.diff(x) == 0) & (np.diff(z) == 0) & (np.diff(h) == 0)
    out, i, n = [], 0, len(t)
    while i < n - 1:
        if not same[i]:
            i += 1
            continue
        j = i
        while j < n - 1 and same[j]:
            j += 1
        if t[j] - t[i] >= T_MIN and j - i >= 2:
            k = np.arange(i + 1, j)
            out.append({"file": os.path.basename(path), "t0": float(t[i]), "T": float(t[j] - t[i]),
                        "v": v[k], "neg": np.array([s.strip().startswith("-") for s in (vtxt[q] for q in k)]),
                        "thr": thr_recent[k], "brk": brk_recent[k]})
        i = j + 1
    return out


def summarise(v: np.ndarray, neg: np.ndarray, n_runs: int) -> dict:
    if not len(v):
        return {"n_samples": 0, "n_runs": 0}
    vals, cnt = np.unique(v + 0.0, return_counts=True)       # +0.0: -0.0 and 0.0 are one value
    # empirical quantiles (inverted CDF): the band ends are logged values (the speed is quantised)
    lo, hi = np.quantile(v, [ALPHA_95 / 2, 1 - ALPHA_95 / 2], method="inverted_cdf")
    vm = max(abs(lo), abs(hi)) + RES_V / 2
    return {"n_samples": int(len(v)), "n_runs": int(n_runs),
            "v_max_by_rule": float(vm), "n_above_v_max": int(np.sum(np.abs(v) > vm - RES_V / 2 + 1e-12)),
            "logged_value_counts": {f"{a:g}": int(c) for a, c in zip(vals, cnt)},
            "logged_negative_zero_fraction": float(np.mean(neg[v == 0])) if np.any(v == 0) else None,
            "band95_logged": [float(lo), float(hi)], "max_abs_logged": float(np.max(np.abs(v)))}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--longitudinal", default=os.path.join(L.OUT_DIR, "longitudinal.json"))
    args = ap.parse_args()
    if not os.path.exists(args.longitudinal):
        raise SystemExit(f"{args.longitudinal} missing: run fit_longitudinal.py first (pedal delays)")
    with open(args.longitudinal, encoding="utf-8") as f:
        dl = json.load(f)["delays"]
    settle = {k: float(dl[k]["delay_s"] + dl[k]["lag_s"] * np.log(1.0 / RES_U)) for k in ("throttle", "brake")}
    runs = []
    for f in L.log_files():
        runs += stationary_runs(f, settle)
    cls = {"released": lambda r: (r["thr"] == 0) & (r["brk"] == 0),
           "throttle": lambda r: (r["thr"] > 0) & (r["brk"] == 0),
           "brake": lambda r: r["brk"] > 0}
    table, rel_runs = {}, []
    for name, sel in cls.items():
        vs, ng, nr = [], [], 0
        for r in runs:
            m = sel(r)
            if m.any():
                vs.append(r["v"][m]); ng.append(r["neg"][m]); nr += 1
                if name == "released":
                    rel_runs.append({"file": r["file"], "t0_s": round(r["t0"], 3), "duration_s": round(r["T"], 3),
                                     "n": int(m.sum()), "logged_values": sorted({f"{a:g}" for a in r["v"][m]})})
        table[name] = summarise(np.concatenate(vs) if vs else np.array([]),
                                np.concatenate(ng) if ng else np.array([], bool), nr)
    rel = table["released"]
    if not rel["n_samples"]:
        raise SystemExit("no stationary samples with the pedals released")
    v_max = rel["v_max_by_rule"]
    exceed = rel["n_above_v_max"]          # stationary released samples logged above v_max - res_v/2

    def p_up(n):
        return float(1 - ALPHA_95 ** (1.0 / n))

    res = {
        "model": "standstill", "version": 1, "provisional": False,
        "fit_date": _dt.datetime.now().isoformat(timespec="seconds"),
        "script": "scripts/ident/fit_standstill.py " + " ".join(sys.argv[1:]),
        "v_max": float(v_max), "units": {"v_max": "m/s"},
        "rule": (f"stationary: identical logged pose (x, z, hdg) for T >= T_min = sqrt(2) res_x / (res_v/2) = "
                 f"{T_MIN:.3f} s (mean |v| < res_v/2), first/last rows of the run dropped; pedals released "
                 f"(commanded thr = brk = 0). v_max = max |two-sided {100 * (1 - ALPHA_95):.0f} % band of the "
                 f"logged signed speed| + res_v/2 (rounding: the true value is within res_v/2 of the logged one)"),
        "use": ("standstill observed in a tick iff |telemetry speed| <= v_max with the pedals released. Below the "
                "log resolution the noise is not resolved: v_max is an upper bound on the stationary noise, "
                "not its size. With a pedal applied the logs have no (brake) or a different (throttle) "
                "distribution: see by_inputs."),
        "resolution": {"x_m": RES_X, "v_m_s": RES_V, "u": RES_U, "T_min_s": T_MIN, "alpha_95": ALPHA_95},
        "pedal_settle_s": settle,
        "pedal_settle_rule": "t_settle = d + tau ln(1/res_u), d and tau from longitudinal.json delays",
        "n_samples": rel["n_samples"], "n_runs": rel["n_runs"],
        "exceedances_in_logs": exceed,
        "exceedance_p95_upper": {"per_sample": p_up(rel["n_samples"]), "per_run": p_up(rel["n_runs"]),
                                 "note": "zero-event binomial bound 1 - ALPHA_95^(1/n); samples within a run "
                                         "are correlated, so the per-run bound is the honest one"},
        "by_inputs": table,
        "released_runs": rel_runs,
        "rig_snapshot_speed_m_s": (L.load_snapshot() or {}).get("speed"),
        "rig_snapshot_note": "one unrounded reading, game paused, parked: consistent with |v| < v_max",
        "undetermined": ("the stationary noise below res_v/2; the brake-applied case (drive_path releases the "
                         "brake at a standstill, so no such samples); E5 (a) parked brake holds and the live "
                         "logger (speed at 1e-4 m/s) determine them"),
    }
    res["provenance"] = L.provenance([os.path.abspath(__file__), os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                      "identlib.py")], [os.path.basename(f) for f in L.log_files()], map_inputs=False)
    res["provenance"]["inputs"][L.rel(os.path.abspath(args.longitudinal))] = L.sha256_file(args.longitudinal)
    out = L.write_json("standstill.json", res)
    print(f"pedal settle {settle}")
    print(f"v_max {v_max:.4f} m/s from {rel['n_samples']} samples in {rel['n_runs']} runs "
          f"(T_min {T_MIN:.2f} s); exceedance 95 % upper bound per run {p_up(rel['n_runs']):.3f}")
    for k, s in table.items():
        print(f"  {k:9s} n={s['n_samples']:5d} runs={s['n_runs']:3d} "
              f"values={s.get('logged_value_counts')} band95={s.get('band95_logged')}")
    print("wrote", out)


if __name__ == "__main__":
    main()
