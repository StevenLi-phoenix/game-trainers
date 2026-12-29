"""Measure e_v(v_hat, tau, mu), the footprint's sensitivity to the speed error (docs/architecture.md §2.3.5 rd52 "Lateral
constraints get no margin of their own", OF38, and rd76 "The keep law's domain over the whole box"; P1), at every
replan period dt_r = k dt that data/ident/e_int.json holds a table for, and write the tables to data/ident/e_v.json
(rig.E_V_FILE), keyed by repr(dt_r); rig.e_v_at(v_hat, tau, dt_r, mu) selects the table by exact key.

e_v(v_hat, tau, mu) = the largest footprint (body corner) difference between the keep-mode closed loop at the plan's
speed v_hat and the same law, from the same state, at the ends of the rd52 box's speed interval, v_hat + m_v+(tau)
and v_hat - m_v-(tau) (and v_hat - m_v-(t*), t* the box's slowest rig's arrival at the plan's distance under rd62's
position quantile), compared at equal distance travelled, over the rows C5 admits under rd76 (the keep law defined
at every speed of the box: rig.keep_domain_margin mu >= 0), by mu: rig.e_v_speed_row, which documents the
definition and the coverage, and rig.e_v_table_values, the table rule. The box is the planner's own (search._Margin
of search._e4_tails: E4's open-loop speed quantiles, running maximum, extrapolated beyond the last horizon; the
position side from LongitudinalModel.position_error_band at error_horizons("position"), the same construction,
rd62). The rig is the recorded one the P1 tests use (scripts/measure_e_int.py _rig()).

Grids (derived unless marked):
  * dt_r: the keys of e_int.json (rig.e_int_dt_rs(); k dt, k = 1..k_max of measure_e_int, dt =
    actions.decision_step(executor.T_LOOP, t_d)).
  * tau: 0, dt_r, every E4 horizon in (dt_r, tau_max), tau_max; tau_max = the longest row time T_h + T_stop,ub at
    v_truck_max (rd52 "E4 adds"): T_h(v_truck_max) = max(T_stop, T_pre + T_lc, T_rec, T_start) (§2.3.6) with
    T_stop <= T_stop,ub (search.Searcher.t_stop_ub's bound at the worst pipe and lag state), T_pre <=
    max(t_lat_min, t_signal_min) (t_touch >= 0), T_lc = actions.lane_change_times on a straight, both regimes,
    T_rec = T_start = 0 (in motion, no allowance record).
  * v_hat: rig.speed_knots(steer, v_cap) (the model's knots, 0 and v_cap) filled so that no gap exceeds
    V_FILL (a computation choice).
  * mu (per table): 0 and 2^-j, j = 1..J (dyadic: e_v changes with mu in steps, at the mu spread of the centred
    set C, from C's centre to its corners: below it the rows are C's corners near their domain edge, above it rows
    nearer C's centre); J = ceil(log2(1 / Delta)) + 1, Delta the least spread over the table's speeds (mu_spread, at
    kappa = 0 over B(dt_r), where the spread is least), so every speed's step lies at least one full cell above the
    bottom knot (mu_grid).
  * kappa and starts per (v_hat, tau): rig.e_v_speed_row (each start of C at every mu knot's curvature within C5's
    rd52 interval; the rejection share on rig.E_V_SHARE_N + 1 uniform curvatures).
Lookup between samples: rig.e_v_at, recorded per table as "lookup_form".

    uv run python scripts/measure_e_v.py [--dt-r SECONDS] [--v-cap 25] [--tau-max S] [--workers N] [--out PATH]
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime
import json
import math
import os
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import measure_e_int as _MEI  # noqa: E402  (the recorded rig and dt, shared with e_int)

V_CAP = _MEI.V_CAP
# computation choice: the largest spacing of the v_hat grid (the model's knots are always samples)
V_FILL = 1.0
LOOKUP_FORM = ("rig.e_v_at: mu < 0 -> ValueError (not C5-feasible, rd76); the mu cell of the next knot at or below "
               "mu, whose entry is the larger of its two bracketing knots' measured values (rig.e_v_table_values); "
               "tau <= 0 -> 0; between horizons the value at the next horizon at or above tau (the table is a "
               "running maximum in tau); between speeds the larger bracketing sample plus half their step (the rd24 "
               "envelope); above v_cap the value at v_cap; beyond the last horizon a ValueError. Between samples "
               "(v_hat, tau, kappa, start) the bound is sampled, not proven.")


def speed_grid(steer, v_cap: float) -> list[float]:
    """rig.speed_knots(steer, v_cap), each gap wider than V_FILL split evenly."""
    from ets2bot import rig  # noqa: PLC0415
    kn = [float(x) for x in rig.speed_knots(steer, v_cap)]
    out = [kn[0]]
    for a, b in zip(kn[:-1], kn[1:]):
        n = int(math.ceil((b - a) / V_FILL - 1e-12))
        out += [a + (b - a) * i / n for i in range(1, n)] + [b]
    return out


def box(longi):
    """The rd52 box's sides as the planner forms them: search._Margin of search._e4_tails (h, -q025, q975)."""
    from ets2bot import search  # noqa: PLC0415
    t = search._e4_tails(longi)
    if t is None:
        raise SystemExit("E4 open-loop speed quantiles missing in longitudinal.json: no box, no e_v")
    h, up, lo = t
    return [float(x) for x in h], search._Margin(h, up), search._Margin(h, lo)


def pos_box(longi):
    """The rd52 box's position sides under rd62: m_s+ = -q025, m_s- = q975 of LongitudinalModel.position_error_band at
    error_horizons("position") (E4's open-loop position error), each search._Margin's curve (0 at the root, linear
    to the first horizon, running maximum, extrapolated along the last segment, never below the running maximum):
    the planner's own construction (search._e4_pos_tails). Returns (horizons, m_s+, m_s-)."""
    import numpy as np  # noqa: PLC0415
    from ets2bot import search  # noqa: PLC0415
    hp = np.asarray(longi.error_horizons("position"), float)
    if not len(hp):
        raise SystemExit("E4 open-loop position quantiles missing in longitudinal.json: no t* (rd62)")
    b = [longi.position_error_band(float(x)) for x in hp]
    up = np.array([-float(q[0]) for q in b])
    lo = np.array([float(q[1]) for q in b])
    ok = np.isfinite(up) & np.isfinite(lo) & (hp > 0.0)
    return [float(x) for x in hp[ok]], search._Margin(hp[ok], up[ok]), search._Margin(hp[ok], lo[ok])


def mu_spread(steer, geom, speeds, dt_r: float, box_up, box_lo, v_stand: float) -> tuple[float, float]:
    """(Delta, v): the least, over the speeds v_hat > 0, of the mu spread of the centred set C at kappa = 0 over
    B(dt_r)'s speed interval, 1 - min over C's 9 starts of rig.keep_domain_margin (C's centre has mu = 1 there)."""
    from ets2bot import rig  # noqa: PLC0415
    best = (math.inf, math.nan)
    for v in speeds:
        if not v > 0.0:
            continue
        dom = rig._KeepDomain(v - box_lo.v(dt_r), v + box_up.v(dt_r), steer, v_stand)
        X = rig.centred_corners(v, 0.0, dt_r, geom, steer)
        d, pe = rig.keep_lane_state(X, 0.0)
        m = min(dom.margin(0.0, float(pe[r]), float(d[r]), float(X[r, rig.IDE]), 0.0) for r in range(len(X)))
        best = min(best, (1.0 - m, float(v)))
    return best


def mu_grid(delta: float) -> list[float]:
    """0 and 2^-j, j = J..1, J = ceil(log2(1/delta)) + 1 (module docstring)."""
    J = int(math.ceil(math.log2(1.0 / float(delta)))) + 1
    return [0.0] + [2.0 ** -j for j in range(J, 0, -1)]


def t_stop_ub(v: float, dt_r: float, geom, steer, longi, mass: float, t_d: float) -> float:
    """T_stop,ub at speed v and replan period dt_r: search.Searcher.t_stop_ub's bound (rd25) at its worst root
    pipe and lag state (every pipe command the largest throttle of the level set, u_t0 = 1, u_b0 at the end
    farther from B_n's brake), on search._Plant's tables as the Searcher builds them (s_top, h)."""
    from ets2bot import actions, ident, search  # noqa: PLC0415
    from ets2bot.contracts import LegalLimits, R79Limits  # noqa: PLC0415
    r79 = R79Limits()
    b_n = float(actions.normal_decel(v, mass, 0.0, longi, r79))
    lv = list(actions.longitudinal_levels(v, mass, 0.0, 1, longi, b_n))
    cmd = [(float(x.throttle), float(x.brake), bool(x.parking_brake)) for x in lv]
    bn = [i for i, (t, b, pk) in enumerate(cmd) if lv[i].normal and t == 0.0 and not pk and b > 0.0]
    i_bn = max(bn, key=lambda i: cmd[i][1])
    nbf = bool(lv[i_bn].normal) and cmd[i_bn][1] > 0.0 and not cmd[i_bn][2]
    n_t = actions.command_pipe_length(float(longi.throttle_delay or 0.0), t_d, dt_r)
    n_b = actions.command_pipe_length(float(longi.brake_delay or 0.0), t_d, dt_r)
    P = max(n_t, n_b)
    s_top = max(float(v), float(LegalLimits().v_truck_max)) * 1.25 + 1.0
    pl = search._Plant(search._Models((steer, longi)), geom, mass, 0.0, dt_r, s_top, s_top / float(2 ** search._V_BITS),
                       [])
    pl._nb_setup(r79)
    ct, cb = cmd[i_bn][0], cmd[i_bn][1]
    t_p = P * dt_r + max(pl.d_t, pl.d_b)
    ct_hist = max([c[0] for c in cmd] + [0.0]) if P else 0.0
    a_up = max(0.0, pl.acc_range(ct_hist, 0.0, 0.0, float(pl.s_grid[-1]))[1])
    L_t, L_b = pl.sens()
    V = L_t * max(abs(1.0 - ct), abs(ct)) * pl.tau_t + L_b * max(abs(1.0 - cb), abs(cb)) * pl.tau_b
    vs = max(float(ident.load_standstill().v_max), 0.0)
    v_top = max(float(v), 0.0) + a_up * t_p + V
    c_min = min(cb, pl.nb_lo()) if nbf else cb
    b1 = -pl.acc_range(ct, c_min, vs, max(v_top, vs))[1]
    b0 = -pl.acc_range(ct, c_min, 0.0, vs)[1]
    if not (b1 > 0.0 and b0 > 0.0):
        return math.inf
    return t_p + max(v_top - vs, 0.0) / b1 + vs / b0


def tau_max(dt_r: float, geom, steer, longi, mass: float, t_d: float) -> dict:
    """The longest row time T_h + T_stop,ub at v_truck_max (module docstring), with its parts."""
    from ets2bot import actions, mapdata  # noqa: PLC0415
    from ets2bot.contracts import LegalLimits, R79Limits  # noqa: PLC0415
    r79 = R79Limits()
    v = float(LegalLimits().v_truck_max)
    T_s = t_stop_ub(v, dt_r, geom, steer, longi, mass, t_d)
    T_pre = max(float(r79.t_lat_min), float(r79.t_signal_min))
    T_lc = {}
    for reg in ("r79", "general"):
        # e = 0 and the rig's width: T_lc does not depend on them; T_pre is bounded above independently of t_touch
        T_lc[reg] = float(actions.lane_change_times(reg, v, mapdata.LANE_W, float(geom.w), 0.0, steer, r79)[2])
    T_h = max(T_s, T_pre + max(T_lc.values()), 0.0)
    return {"tau_max_s": T_h + T_s, "v_truck_max_mps": v, "T_stop_ub_s": T_s, "T_pre_ub_s": T_pre, "T_lc_s": T_lc,
            "T_h_s": T_h}


def tau_grid(dt_r: float, horizons, t_max: float) -> list[float]:
    """dt_r, the E4 horizons in (dt_r, t_max), t_max. A plan row's horizon is a multiple of dt_r (or its time to
    rest), so no column below dt_r: e_v_at maps every tau in (0, dt_r] to the dt_r column (the first step)."""
    return sorted({float(dt_r)} | {float(x) for x in horizons if float(dt_r) < float(x) < t_max} | {float(t_max)})


def _row(args) -> dict:
    """One v_hat row of one table (worker)."""
    dt_r, v, taus, t_max, grid = args
    from ets2bot import ident, rig  # noqa: PLC0415
    geom, st0, steer, longi, mass = _MEI._rig()
    _, bu, bl = box(longi)
    _, _, pl = pos_box(longi)
    t0 = time.perf_counter()
    r = rig.e_v_speed_row(v, dt_r, taus, bu, bl, pl, t_max, geom, steer, mass, grid,
                          v_stand=float(ident.load_standstill().v_max))
    r["seconds"] = time.perf_counter() - t0
    return r


def _worst(rows, taus, n: int) -> list:
    """The n largest per-horizon worst rows of a table (v_hat, tau and the row)."""
    cand = []
    for r in rows:
        for t, w in zip(taus, r["worst"]):
            if w is not None:
                cand.append(dict(w, v_hat_mps=r["v_hat_mps"], tau_s=t))
    return sorted(cand, key=lambda w: -w["gap_m"])[:n]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dt-r", type=float, action="append", default=None,
                    help="a replan period (s) to measure (repeatable); added to the existing file")
    ap.add_argument("--v-cap", type=float, default=V_CAP)
    ap.add_argument("--tau-max", type=float, default=None, help="override the longest row time (s)")
    ap.add_argument("--workers", type=int, default=1, help="processes (default 1: serial)")
    ap.add_argument("--speeds", default=None, help="comma-separated v_hat grid (default: speed_grid)")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    import numpy as np  # noqa: PLC0415
    from ets2bot import ident, rig  # noqa: PLC0415
    out_path = args.out or rig.E_V_FILE
    geom, st0, steer, longi, mass = _MEI._rig()
    dt = _MEI._dt(st0)
    t_d = float(st0.delay)
    horizons, bu, bl = box(longi)
    hp, pu, pl = pos_box(longi)
    v_stand = float(ident.load_standstill().v_max)
    tables: dict = {}
    if args.dt_r:
        dt_rs = [float(x) for x in args.dt_r]
        if os.path.exists(out_path):
            with open(out_path, encoding="utf-8") as f:
                tables = dict(json.load(f).get("tables") or {})
    else:
        dt_rs = [float(x) for x in rig.e_int_dt_rs()]
    vs = [float(x) for x in args.speeds.split(",")] if args.speeds else speed_grid(steer, args.v_cap)
    jobs, meta = [], {}
    for dt_r in dt_rs:
        tm = tau_max(dt_r, geom, steer, longi, mass, t_d)
        if args.tau_max is not None:
            tm["tau_max_s"] = float(args.tau_max)
            tm["override"] = True
        taus = tau_grid(dt_r, horizons, tm["tau_max_s"])
        spread = mu_spread(steer, geom, vs, dt_r, bu, bl, v_stand)
        grid = mu_grid(spread[0])
        meta[dt_r] = (tm, taus, grid, spread)
        jobs += [(dt_r, v, taus, tm["tau_max_s"], grid) for v in vs]
    t0 = time.perf_counter()
    if args.workers > 1:
        with cf.ProcessPoolExecutor(max_workers=args.workers) as ex:
            rows = list(ex.map(_row, jobs))
    else:
        rows = []
        for j in jobs:
            rows.append(_row(j))
            c = [x for q in rows[-1]["cells"] for x in q if x == x]
            print(f"  dt_r {j[0]!r} v {j[1]:.3f}: max cell {max(c):.3e} m, share <= {max(rows[-1]['share']):.3f}, "
                  f"{len(rows[-1]['defects'])} defects, {rows[-1]['seconds']:.1f} s", flush=True)
    wall = time.perf_counter() - t0
    for dt_r in dt_rs:
        tm, taus, grid, spread = meta[dt_r]
        rr = [r for j, r in zip(jobs, rows) if j[0] == dt_r]
        k = round(dt_r / dt)
        E, chk = rig.e_v_table_values([r["cells"] for r in rr])
        E = np.concatenate([np.zeros((E.shape[0], 1, E.shape[2])), E], axis=1)   # tau = 0: the root, 0
        cells = np.array([r["cells"] for r in rr], float)
        counts = np.array([r["counts"] for r in rr], int)
        defects = [dict(d, v_hat_mps=r["v_hat_mps"]) for r in rr for d in r["defects"]]
        by_cell = []
        for j in range(len(grid)):
            c = cells[:, :, j]
            if np.all(np.isnan(c)):
                by_cell.append(None)
                continue
            a, b = np.unravel_index(int(np.nanargmax(c)), c.shape)
            by_cell.append({"mu_lo": grid[j], "gap_m": float(c[a, b]), "v_hat_mps": rr[a]["v_hat_mps"],
                            "tau_s": taus[b], "rows": int(counts[:, :, j].sum())})
        moving = counts[[i for i, r in enumerate(rr) if r["v_hat_mps"] > 0.0]]
        tables[repr(dt_r)] = {
            "dt_r_s": dt_r, "k": k if dt_r == k * dt else None, "v_cap_mps": float(args.v_cap),
            "speeds_mps": [r["v_hat_mps"] for r in rr],
            "taus_s": [0.0] + taus,
            "mu_grid": grid,
            "e_v_m": E.tolist(),
            "rejected_share": [r["share"] for r in rr],
            "summary": {
                "rejected_share": "per (speeds_mps, taus_s[1:]): the share of C's rows on rig.E_V_SHARE_N + 1 "
                                  "uniform curvatures of [0, kappa_adm] (rd52's C5 set) whose keep_domain_margin "
                                  f"is < 0 ({rr[-1]['n_share_rows']} rows per cell)",
                "rejected_share_max": float(max(max(r["share"]) for r in rr)),
                "mu_spread": {"delta": spread[0], "v_hat_mps": spread[1]},
                "monotone_in_mu": chk,
                "rows": int(counts.sum()),
                "empty_cells": int((moving == 0).sum()), "cells": int(moving.size),
                "sampled_rejected": int(sum(sum(r["rejected"]) for r in rr)),
                "defects": len(defects), "defect_rows": defects[:16],
                "worst": _worst(rr, taus, 12),
                "worst_by_mu_cell": by_cell,
                "m_v_up_mps": rr[0]["m_up"], "m_v_lo_mps": rr[0]["m_lo"],
                "interp_err_m": max(r["interp_err_m"] for r in rr),
            },
            "tau_max": tm,
            "lookup_form": LOOKUP_FORM,
            "seconds": sum(r["seconds"] for r in rr),
            "measured": datetime.datetime.now().isoformat(timespec="seconds"),
        }
    tables = dict(sorted(tables.items(), key=lambda kv: float(kv[0])))
    out = {
        "what": "e_v(v_hat, tau, mu) per replan period dt_r (OF38, rd52, rd76): the largest footprint (body corner) "
                "difference between the keep-mode closed loop (actions.lateral_step with a LatPlan -> "
                "actions.steer_input, exact plant rig.step) at the plan speed v_hat and at the ends of the rd52 box's "
                "speed interval, compared at equal distance travelled, over the rows C5 admits under rd76 "
                "(rig.keep_domain_margin mu >= 0), by mu cell; running maximum in tau. P4 adds "
                "e_v_at(v_hat, tau, dt_r, mu) to the lateral inflation of a C5-feasible row.",
        "producer": "P1 scripts/measure_e_v.py (rig.e_v_speed_row per (dt_r, v_hat))",
        "measured": datetime.datetime.now().isoformat(timespec="seconds"),
        "dt_s": dt,
        "dt_source": "actions.decision_step(executor.T_LOOP, t_d)",
        "dt_r_source": "the keys of data/ident/e_int.json (rig.e_int_dt_rs)",
        "mass_kg": mass,
        "rig": {"L": geom.L, "a": geom.a, "L2": geom.L2, "source": os.path.relpath(_MEI.SIM_SNAPSHOT, REPO)},
        "box": "search._Margin(search._e4_tails(longi)): m_v+ = -q025, m_v- = q975 of E4's open-loop speed error, "
               "running maximum, extrapolated beyond the last horizon; m_s- for t* = q975 of E4's open-loop position "
               "error (LongitudinalModel.position_error_band, rd62), the same construction",
        "v_stand_mps": v_stand,
        "m_s_lo_m": {repr(t): float(pl.v(t)) for t in (dt, 0.1, 1.0, 3.0, 5.0, 10.0, 20.0)},
        "inputs": {"longitudinal.json": _provenance(os.path.join(REPO, "data", "ident", "longitudinal.json")),
                   "steering": "ident.load_steering() + rig.RigSteering (data/ident)",
                   "e_int.json": _provenance(rig.E_INT_FILE)},
        "coverage": {
            "v_hat": f"rig.speed_knots(steer, v_cap) filled to spacing <= {V_FILL} m/s (computation choice)",
            "tau": "0, dt_r, every E4 horizon in (dt_r, tau_max), tau_max (tables[].tau_max)",
            "mu": "tables[].mu_grid: 0 and 2^-j, j = 1..J, J = ceil(log2(1/Delta)) + 1, Delta the least mu spread of "
                  "C over the table's speeds (tables[].summary.mu_spread); a row uses the cell of the next knot at "
                  "or below its mu",
            "rows": "per (v_hat, tau): each of C's 9 starts (rig.centred_corners: centre and corners, trailer at the "
                    "target's steady articulation) on kappa = 0 and on the largest kappa in [0, kappa_adm] (C5's rd52 "
                    "interval, c5_curvature) at which that start's mu reaches each knot; kappa < 0 by mirror "
                    "symmetry. Rows with mu < 0 are outside the keep law's domain (counted: summary.sampled_"
                    "rejected); every other row is measured, none excluded",
            "speed_runs": "v_hat + m_v+(tau) (compared at the plan's step ends up to tau), v_hat - m_v-(tau) and "
                          "v_hat - m_v-(t*) (at their own step ends up to distance v_hat tau, time tau_max); a speed "
                          "end <= 0 has no run",
            "defects": "an admitted row whose run actions.lateral_step stopped before the comparison's end: gap inf "
                       "in its cell (kept), listed in summary.defect_rows (summary.defects counts them)",
            "table": "rig.e_v_table_values: empty cells from their filled neighbours, the monotonicity check in mu "
                     "(summary.monotone_in_mu), each cell's entry the larger of its two bracketing knots' values, "
                     "running maximum in tau",
        },
        "wall_seconds": wall,
        "tables": tables,
    }
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    tmp = out_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, separators=(",", ":"))
    os.replace(tmp, out_path)
    rig.reload_e_v(out_path)
    print(f"dt = {dt!r} s; {len(dt_rs)} tables, {len(vs)} speeds, {wall:.0f} s wall -> {out_path}")
    for dt_r in dt_rs:
        t = tables[repr(dt_r)]
        sm = t["summary"]
        print(f"  k {t['k']}: tau_max {t['tau_max']['tau_max_s']:.3f} s, {len(t['taus_s'])} horizons, "
              f"{len(t['mu_grid'])} mu cells, max e_v {float(np.max(t['e_v_m'])):.3e} m, share <= "
              f"{sm['rejected_share_max']:.3f}, {sm['defects']} defects, monotone violations "
              f"{sm['monotone_in_mu']['violations']}/{sm['monotone_in_mu']['pairs']}, {t['seconds']:.0f} s")


def _provenance(path: str) -> dict:
    """Size and modification time of an input file (what the table was measured from)."""
    import hashlib  # noqa: PLC0415
    with open(path, "rb") as f:
        b = f.read()
    return {"path": os.path.relpath(path, REPO), "bytes": len(b), "sha256": hashlib.sha256(b).hexdigest(),
            "mtime": datetime.datetime.fromtimestamp(os.path.getmtime(path)).isoformat(timespec="seconds")}


if __name__ == "__main__":
    main()
