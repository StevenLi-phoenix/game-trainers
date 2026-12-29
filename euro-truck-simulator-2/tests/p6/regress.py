"""P6 closed-loop regression run (not a pytest module: a full scenario takes minutes of wall time).

    PYTHONPATH=. .venv/Scripts/python.exe tests/p6/regress.py S1 --duration 60
    PYTHONPATH=. .venv/Scripts/python.exe tests/p6/regress.py S1 --duration 600 --length 3000 --wall 3600
    PYTHONPATH=. .venv/Scripts/python.exe tests/p6/regress.py S8 --param state_at_start=green

Drives one sim scenario with the P6 stack (p6_sim.drive_scenario: executor.Drive + body.Body on the
deterministic sim clock, the replan timing (dt_r, budget_rows) from p6_sim.harness_timing() (P11's single
source: published, else live E11, else the pending pair, not acceptance), compute_s on the wall clock (time.perf_counter);
--charged: compute time acts on the plant, same timing pair, §2.3.6 "Measurement load") and prints:
  * distance driven, sim time, final DriveStatus;
  * plan status per replan: ok_complete / ok_incomplete (anytime incumbent) / no_plan (the search's own
    fallback), DriveStatus per tick, the search's binding constraint per replan;
  * speed vs the posted limit (nav_speed_limit): mean, p90 and mean ratio per limit value, frames above it;
  * compute ms per replan p50 / p95 / max against dt_r, the minimum-search time t_min (p50 / p99), dt_r and
    budget_rows per replan, expansions and rows per replan (p50);
  * the §1.2 A-* metrics of ets2bot.sim.metrics.Recorder (A-PAVE, A-COLL, A-FINE, A-LIM, A-OVER, A-BRAKE,
    A-LC, A-SIG, A-GAP, A-REV, A-RT; pass None = not measurable), hard decel episodes, buttons pressed;
  * the first no_plan replans with the search's failure reasons by constraint name.
The same dict is written to tmp/p6/results/<tag>.json. `regress(sid, ...)` returns it.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import p6_sim as H  # noqa: E402

N_NO_PLAN_SHOWN = 10        # report size only (how many no_plan replans are listed in full)


def _reason_names(stats) -> dict:
    from ets2bot import search as SR
    r = dict(getattr(stats, "reasons", None) or {}) if stats is not None else {}
    names = getattr(SR, "_REASON", {})
    return {names.get(k, str(k)): int(v) for k, v in r.items()}


def regress(sid: str, *, duration: float | None = None, wall: float | None = None, charged: bool = False,
            timing="default", tag: str | None = None, **params) -> dict:
    rec = {"rep": [], "v": [], "lim": [], "t": [], "dstat": Counter(), "first_np": [], "extrap": []}

    def on_tick(d, st, w):
        tel = w.bridge.read()
        rec["v"].append(float(tel.speed))
        rec["lim"].append(float(getattr(tel, "nav_speed_limit", np.nan)))
        rec["t"].append(float(w.clock.now() - w.t0))
        rec["dstat"][st.state if st.state == "running" else f"{st.state}: {st.why}"] += 1
        i = d.info
        rec["extrap"].append(i.extrapolated)
        if i.replan and i.plan is not None:
            pl, S = i.plan, d.searcher
            found = bool(getattr(pl, "found", pl.binding != "no_plan"))
            cls = "no_plan" if not found else ("ok_complete" if pl.complete else "ok_incomplete")
            row = {"t": rec["t"][-1], "cls": cls, "compute_ms": 1e3 * float(pl.compute_s),
                   "expansions": int(pl.expansions), "work": getattr(pl, "rows", getattr(S, "_work", None)),
                   "N": len(pl.steer), "binding": pl.binding, "v": rec["v"][-1],
                   "t_min_ms": (1e3 * i.t_min_s) if i.t_min_s is not None else None,
                   "dt_r_ms": (1e3 * i.dt_r) if i.dt_r is not None else None, "budget_rows": i.budget_rows,
                   "reasons": _reason_names(getattr(S, "last_stats", None))}
            rec["rep"].append(row)
            if cls == "no_plan" and len(rec["first_np"]) < N_NO_PLAN_SHOWN:
                rec["first_np"].append(row)

    t0 = time.perf_counter()
    name = tag or f"{sid}_regress_{time.strftime('%H%M%S')}"
    out = H.drive_scenario(sid, duration=duration, wall_limit=wall, charged=charged, on_tick=on_tick,
                           log_name=name, timing=timing, **params)
    s = H.summary(out)
    rep = out["report"]
    reps = rec["rep"]
    cs = np.array([r["compute_ms"] for r in reps], float)
    v, lim = np.asarray(rec["v"], float), np.asarray(rec["lim"], float)
    d = out.get("drive")
    res = {
        "scenario": sid, "params": params, "wall_s": round(time.perf_counter() - t0, 1),
        "sim_s": s["sim_s"], "distance_m": s["dist_m"], "status": s["status"], "wall_limit_hit": s["wall_limit_hit"],
        "replans": len(reps), "plan_status": dict(Counter(r["cls"] for r in reps)),
        "drive_status_ticks": dict(rec["dstat"]), "bindings": dict(Counter(r["binding"] for r in reps)),
        "compute_ms": ({"p50": float(np.percentile(cs, 50)), "p95": float(np.percentile(cs, 95)),
                        "max": float(cs.max())} if len(cs) else None),
        "dt_r_ms": 1e3 * d.dt_r if d is not None else None,
        "dt_r_ms_per_replan": dict(Counter(round(r["dt_r_ms"], 1) for r in reps if r["dt_r_ms"] is not None)),
        "budget_rows": dict(Counter(r["budget_rows"] for r in reps)),
        "timing_fixed": d.timing.fixed if d is not None else None, "timing_source": out.get("timing_source"),
        "acceptance": out.get("timing_acceptance"),
        "t_min_ms": ({"p50": float(np.percentile(tm, 50)), "p99": float(np.percentile(tm, 99))}
                     if len(tm := np.array([r["t_min_ms"] for r in reps if r["t_min_ms"] is not None], float))
                     else None),
        "expansions_p50": float(np.median([r["expansions"] for r in reps])) if reps else None,
        "work_p50": float(np.median([r["work"] or 0 for r in reps])) if reps else None,
        "speed": {
            "mean": float(v.mean()) if len(v) else None, "max": float(v.max()) if len(v) else None,
            "frames_over_limit": int(np.sum(v > lim)) if len(v) else 0,
            "by_limit": {f"{l * 3.6:.0f} km/h": {"ticks": int(np.sum(lim == l)), "v_mean": float(v[lim == l].mean()),
                                                  "v_p90": float(np.percentile(v[lim == l], 90)),
                                                  "ratio_mean": float(np.mean(v[lim == l] / l))}
                         for l in np.unique(lim[np.isfinite(lim)]) if l > 0},
        },
        "A": {k: H.criterion(rep, k) for k in ("A-PAVE", "A-COLL", "A-FINE", "A-LIM", "A-OVER", "A-BRAKE", "A-LC",
                                               "A-SIG", "A-GAP", "A-REV", "A-RT")},
        "extrapolated": {"ticks": int(sum(x is not None for x in rec["extrap"])), "of": len(rec["extrap"]),
                         "max_u_over_u_cov": max([x for x in rec["extrap"] if x is not None], default=None)},
        "hard_decel_episodes": s["hard_decel_episodes"], "buttons": s["buttons"],
        "first_no_plan": rec["first_np"],
    }
    tt = np.asarray(rec["t"], float)
    step = max(1, int(round(5.0 / d.dt))) if d is not None else 1        # report sampling: every 5 s of sim
    res["trace_t_v_limit"] = [(round(float(tt[k]), 1), round(float(v[k]), 2), round(float(lim[k]), 2))
                              for k in range(0, len(tt), step)]
    os.makedirs(os.path.join(H.TMP, "results"), exist_ok=True)
    with open(os.path.join(H.TMP, "results", name + ".json"), "w") as f:
        json.dump(res, f, indent=1, default=str)
    return res


def _print(res: dict) -> None:
    def j(x):
        return json.dumps(x, default=str)
    print(f"{res['scenario']} {res['params']}: {res['distance_m']} m in {res['sim_s']} s sim "
          f"({res['wall_s']} s wall{', WALL LIMIT' if res['wall_limit_hit'] else ''}); status {res['status']}")
    print(f"plan status per replan ({res['replans']}): {j(res['plan_status'])}")
    print(f"drive status per tick: {j(res['drive_status_ticks'])}")
    print(f"binding per replan: {j(res['bindings'])}")
    c = res["compute_ms"] or {}
    print(f"compute ms per replan: p50 {c.get('p50', float('nan')):.1f} p95 {c.get('p95', float('nan')):.1f} "
          f"max {c.get('max', float('nan')):.1f} (dt_r per replan {j(res['dt_r_ms_per_replan'])} ms, budget_rows "
          f"{j(res['budget_rows'])}, fixed {res['timing_fixed']}: {res['timing_source']}); t_min ms {j(res['t_min_ms'])}; "
          f"expansions p50 {res['expansions_p50']}, rows p50 {res['work_p50']}")
    sp = res["speed"]
    print(f"speed: mean {sp['mean']:.2f} max {sp['max']:.2f} m/s, frames over limit {sp['frames_over_limit']}; "
          f"by limit {j(sp['by_limit'])}")
    for k, v in res["A"].items():
        print(f"{k}: {j(v)}")
    print(f"extrapolated (|u| > u_cov) ticks: {j(res['extrapolated'])}")
    print(f"hard decel episodes (ametrics diagnostic) {res['hard_decel_episodes']}, buttons {res['buttons']}")
    print(f"speed trace (t, v, limit) every 5 s: {res['trace_t_v_limit']}")
    for r in res["first_no_plan"]:
        print(f"  no_plan t={r['t']:.2f} v={r['v']:.2f} N={r['N']} exp={r['expansions']} work={r['work']} "
              f"{r['compute_ms']:.0f} ms reasons {j(r['reasons'])}")


def _param(text: str):
    k, _, v = text.partition("=")
    for conv in (int, float):
        try:
            return k, conv(v)
        except ValueError:
            pass
    return k, {"true": True, "false": False}.get(v.lower(), v)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("scenario")
    ap.add_argument("--duration", type=float, default=None, help="sim seconds (default: the scenario's)")
    ap.add_argument("--wall", type=float, default=None, help="wall-clock limit in seconds (resource limit)")
    ap.add_argument("--length", type=float, default=None, help="scenario road length (S1, S2, S3)")
    ap.add_argument("--charged", action="store_true", help="charged sim clock (compute time acts on the plant)")
    ap.add_argument("--param", action="append", default=[], help="extra scenario builder input k=v")
    ap.add_argument("--tag", default=None)
    a = ap.parse_args()
    kw = dict(_param(p) for p in a.param)
    if a.length is not None:
        kw["length"] = a.length
    _print(regress(a.scenario, duration=a.duration, wall=a.wall, charged=a.charged, tag=a.tag, **kw))
