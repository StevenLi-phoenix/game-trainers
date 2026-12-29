"""Fuel consumption (architecture.md §2.7 "Fuel", §5 E9), passive, from the drives logged so far.

Data. The old drive loop (ets2bot/run.py, delivery legs) logged one `economy:` line per drive to
data/run.log: telemetry `fuel` before minus after (litres, 0.1 L resolution) and the `nav_distance`
delta in km, plus, for the later drives, a `pace:` line with the `game_time` delta (whole game
minutes). The drive's ticks are in data/logs/job_<start>.csv (pose, speed, throttle). Fuel is not in the
per-tick logs, so each drive gives one total.

Units (P10's question). The world (map and pose coordinates, speeds) is in metres. The game counts
distance and time in game units: game time = real time x telemetry `local_scale`, and the SDK applies
the same scale to distance (scssdk: "scale applied to distance and time to compensate for the scale of
the map"). `local_scale` is 19 outside cities and 3 in them (telemetry). For each drive this script
compares nav_distance delta / world distance driven (the distance scale) and game-time delta / real
time (the time scale).

Model (physics). The engine burns fuel in proportion to its work, counted in game time: fuel rate
(L per real s) = s * c_W * P+, where P+ = m_eff max(0, u_t p - (1 - u_t) e_p) v / max(v, v_c) is the
identified engine power at the wheels (longitudinal.json, the drive's rig, with its pedal delay and lag;
m_eff = m + m_rot) and s the local scale. Per drive, c_W,i = dL_i / (s_i W_i) with W_i = int P+ dt;
a constant c_W across drives supports the structure.

For planning (tripplan: litres per world metre at speed v, cargo mass, grade), the engine work per metre
is the steady-state resistance work plus the acceleration work of the driving:
  work / m = m_eff (max(0, r0 + r2 v^2 + lam g sin(theta)) + a_acc)
with the identified resistance of the rig at that mass (longitudinal.json, mass scaling) and a_acc the
engine work per metre and kg beyond the steady-state work, a_acc,i = (W_i - W_ss,i) / (m_eff d_i), where
W_ss,i = int m_eff max(0, r0 + r2 v^2 + lam g sin(theta)) v dt along the logged trajectory (the logged
drives are short and start from standstill, so a_acc is large for a long leg: conservative).

  mean(v, cargo, grade)  = s * c_W,mean * m_eff * (max(0, r0 + r2 v^2 + lam g sin(theta)) + a_acc,mean)
  upper(v, cargo, grade) = s * c_W,up   * m_eff * (max(0, r0,up + r2,up v^2 + lam,up g sin(theta)) + a_acc,up)
  c_W,mean = geometric mean over drives; c_W,up = max(largest observed, the upper end of the 95 %
  prediction interval of log c_W for a new drive: Student t, n - 1 dof); a_acc,mean = mean, a_acc,up =
  the same prediction bound for log a_acc; r0,up, r2,up, lam,up = the upper ends of the longitudinal
  bootstrap intervals.
  s defaults to the largest scale observed in the drives (upper) and their median (mean); pass the
  place's local_scale when known.

Online (ident.OnlineE9). `replay_online` feeds each drive's ticks to OnlineE9 (fuel readings only at
the start and the end: the old logs have no per-tick fuel) and records, per drive, the online engine work,
steady-state work, distance, c_W and a_acc against the offline values above, and the coverage check of the
online bound: at every tenth of the drive's distance, the a_acc bound from the ticks so far (horizon = the
rest of the drive) against the a_acc of the rest; once with the between-drive spread from all drives
(in-sample) and once leaving the checked drive out. `project` gives the bound after a motorway leg from
the replays' statistics (see its doc).

    .venv/Scripts/python.exe scripts/ident/fit_fuel.py          # writes data/ident/fuel.json
"""
from __future__ import annotations

import json
import math
import os
import re
import sys

import numpy as np
from scipy.stats import t as student_t

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import identlib as L  # noqa: E402
from ets2bot import ident as I  # noqa: E402
from ets2bot.contracts import ALPHA_95  # noqa: E402

OUT = os.path.join(I.DATA_DIR, "fuel.json")
RES_L = 0.1          # economy line: litres with 1 decimal
RES_RATE = 0.1       # L/100km with 1 decimal
RES_MIN = 1.0        # game_time in whole minutes
RES_M = 1.0          # deliver drive distance in whole metres


def drives_from_run_log() -> list[dict]:
    lines = open(L.RUN_LOG, encoding="utf-8", errors="replace").read().splitlines()
    out, prev = [], None
    for i, ln in enumerate(lines):
        m = re.match(r"(\d\d:\d\d:\d\d) deliver drive: (.*) (\d+) m$", ln)
        if m:
            prev = {"reason": m.group(2), "m": int(m.group(3)), "line": i + 1}
            continue
        m = re.match(r"(\d\d:\d\d:\d\d) economy: ([\d.]+) L over (\d+) km = ([\d.]+) L/100km "
                     r"\(game average ([\d.]+)\)", ln)
        if not m:
            continue
        pace = None
        if i + 1 < len(lines):
            mp = re.match(r"\d\d:\d\d:\d\d pace: (\d+) game min over", lines[i + 1])
            if mp:
                pace = int(mp.group(1))
        out.append({"end": m.group(1), "line": i + 1, "litres": float(m.group(2)), "rate_l_100km": float(m.group(4)),
                    "game_avg_l_100km": float(m.group(5)), "drive": prev, "game_min": pace})
    return out


def _start_sod(name: str) -> float:
    s = re.search(r"_(\d{6})\.csv$", name).group(1)
    return L._sod(f"{s[:2]}:{s[2:4]}:{s[4:]}")


def rig_params(lon_spec: dict, label: str, snap_mass: dict) -> dict | None:
    """Identified longitudinal coefficients, delays and masses of the rig of period `label`."""
    ms = lon_spec["mass_scaling"]
    if label == lon_spec["rig"]["period"]:
        p = dict(lon_spec["params"])
        dl = lon_spec["delays"]
        m_total = float(lon_spec["rig"]["mass_total_kg"])
        src = "longitudinal.json params (identified rig)"
    else:
        o = (lon_spec.get("other_rigs") or {}).get(label)
        if o is None:
            return None
        p, dl = dict(o["params"]), o["delays"]
        # tare of this rig is not in the game defs read (only the current rig's): taken as the current rig's
        m_total = snap_mass["tare_kg"] + float(o["cargo_mass_kg"])
        src = (f"longitudinal.json other_rigs.{label}; total mass = current rig tare + cargo "
               f"(assumption: tare of rig {label} not in the defs)")
    m_rot = float(ms["m_rot_kg"]) if label == lon_spec["rig"]["period"] else m_total * (1.0 / p["lam"] - 1.0)
    return {"p": p, "delays": dl, "m_total": m_total, "m_rot": m_rot, "m_eff": m_total + m_rot, "source": src}


def lon_model_for(lon_spec: dict, label: str, tare_kg: float):
    """(LongitudinalModel, cargo_kg) of the rig of period `label`: the fitted rig itself, or an
    `other_rigs` entry with the mass assumption of `rig_params` (current tare + that rig's cargo)."""
    import copy
    if label == lon_spec["rig"]["period"]:
        return I.LongitudinalModel(lon_spec), float(lon_spec["rig"]["cargo_mass_kg"])
    o = lon_spec["other_rigs"][label]
    sp = copy.deepcopy(lon_spec)
    sp["params"] = dict(o["params"])
    sp["delays"] = o["delays"]
    m_tot = tare_kg + float(o["cargo_mass_kg"])
    sp["mass_scaling"] = dict(sp["mass_scaling"], reference_mass_kg=m_tot,
                              m_rot_kg=m_tot * (1.0 / float(o["params"]["lam"]) - 1.0))
    sp.pop("params_draws", None)
    return I.LongitudinalModel(sp), float(o["cargo_mass_kg"])


def replay_online(segs, drives: list, fuel_spec: dict, lon_spec: dict, checkpoints: int = 10,
                  ref_states: list | None = None, order_every: int = 10) -> list:
    """Each drive tick by tick through ident.OnlineE9 (see the module doc). `drives`: the rows of
    fuel.json "drives"; `checkpoints`: the drive is checked at every 1/checkpoints of its distance (P).
    Order check (in_sample "order"): at every order_every-th tick and the last, upper >= mean at the
    tick's own state (v, cargo, grade, local_scale) and at each of `ref_states` [(v, cargo_kg, grade,
    local_scale)], horizons None and inf; at every tick, the ticks where mean's order constraint is
    active (prior-weighted coefficient above the unlimited-horizon bound)."""
    fm = I.FuelModel(fuel_spec)
    tare = float(fuel_spec["mass"]["tare_kg"])
    out = []
    for row in drives:
        if "a_acc_m_s2" not in row:
            continue
        ss = [sg for sg in segs if sg.file == row["file"]]
        lm, cargo = lon_model_for(lon_spec, ss[0].period, tare)
        oth = np.log([d["a_acc_m_s2"] for d in drives if "a_acc_m_s2" in d and d["file"] != row["file"]])
        res = {"file": row["file"]}
        for mode in ("in_sample", "leave_one_out"):
            o = I.OnlineE9(fm, lm)
            if mode == "leave_one_out":
                o.tau_log_a = float(np.std(oth, ddof=1))
            nt = sum(len(sg.d["t"]) for sg in ss)
            marks = [row["world_m"] * k / checkpoints for k in range(1, checkpoints)]
            snaps, k = [], 0
            order = {"states": 0, "upper_lt_mean": 0, "min_upper_over_mean": float("inf"),
                     "constraint_active_ticks": {"c": 0, "a_acc": 0}}
            for sg in ss:
                d = sg.d
                gr = np.where(np.isfinite(d["grade"]), d["grade"], 0.0)
                for i in range(len(d["t"])):
                    k += 1
                    f = 0.0 if k == 1 else (-row["litres"] if k == nt else None)   # fuel drop from the start
                    o.update(d["t"][i], d["v"][i], d["thr"][i], gr[i], fuel=f, local_scale=row["scale_used"],
                             x=d["x"][i], z=d["z"][i], cargo_kg=cargo)
                    if mode == "in_sample":
                        if o._combine(fm.a_acc_mean, o.tau_a, o.a_acc()) > o.a_acc_upper(math.inf):
                            order["constraint_active_ticks"]["a_acc"] += 1
                        if o._combine(fm.c_mean, o.tau_c, o.c_W()) > o.c_upper(math.inf):
                            order["constraint_active_ticks"]["c"] += 1
                        if k % order_every == 0 or k == nt:
                            for st in [(d["v"][i], cargo, gr[i], row["scale_used"])] + list(ref_states or []):
                                me = float(o.mean(*st))
                                for hz in (None, math.inf):
                                    up = float(o.upper(*st, horizon_m=hz))
                                    order["states"] += 1
                                    order["upper_lt_mean"] += int(up < me)
                                    if me > 0.0:
                                        order["min_upper_over_mean"] = min(order["min_upper_over_mean"], up / me)
                    if snaps is not None and len(snaps) < len(marks) and o.distance_m >= marks[len(snaps)]:
                        snaps.append((o.distance_m, o._a.sy,
                                      o.a_acc_upper(horizon_m=row["world_m"] - o.distance_m)))
            Y, D = o._a.sy, o.distance_m
            checks = [{"at": Dk / D, "rest_a_acc": (Y - Yk) / (D - Dk), "bound": Uk,
                       "covered": bool((Y - Yk) / (D - Dk) <= Uk)} for Dk, Yk, Uk in snaps]
            res[mode] = {"covered": sum(c["covered"] for c in checks), "n": len(checks), "checks": checks}
            if mode == "in_sample":
                res[mode]["order"] = order
            if mode == "in_sample":
                a = o.a_acc()
                res.update({"engine_work_J": o.work_J, "steady_work_J": o.steady_work_J, "world_m": o.distance_m,
                            "c_W_l_per_J": o._c.sy / o._c.sx if o._c.n == 1 and o._c.sx > 0 else None,
                            "c_W_estimate": o.c_W(), "a_acc": a, "kappa_a": a["se"] * math.sqrt(D),
                            "c_upper": o.c_upper(), "a_acc_upper": o.a_acc_upper(),
                            "prior_c_upper": fm.c_up, "prior_a_acc_upper": fm.a_acc_up})
        out.append(res)
    return out


def project(fuel_spec: dict, replays: list, v: float, cargo_kg: float, scale: float, distances_m: list) -> list:
    """Expected OnlineE9 bound after a leg of D world metres driven at v from one standstill start, flat,
    with the identified model holding at v: R_a = v^2 / (2 D) (the start's kinetic energy; at constant speed
    P+ = P_ss), se_a = kappa_a / sqrt(D) with kappa_a the largest se sqrt(D) of the replays (stationary
    per-metre noise, city drives: an upper value for a motorway), R_c = c_mean, se_c = kappa_c / sqrt(D) with
    kappa_c^2 = sum (c_i - c_bar)^2 d_i / (n - 1) over the drives (includes the between-drive spread: an
    upper value); then OnlineE9's rule with horizon = D. The mean is OnlineE9's: the precision-weighted
    combination of the prior mean (tau) and R (se), at most the unlimited-horizon bound. Rows: D, a_acc and
    c bounds and means, upper and mean (L per world metre)."""
    fm = I.FuelModel(fuel_spec)
    o = I.OnlineE9(fm, I.LongitudinalModel(json.load(open(I.LON_FILE, encoding="utf-8"))))
    from scipy.stats import norm
    q = float(norm.ppf(1.0 - ALPHA_95 / 2.0))           # n_eff -> large over a leg
    kap_a = max(r["kappa_a"] for r in replays)
    drv = [d for d in fuel_spec["drives"] if "c_W_l_per_J" in d]
    cw = np.array([d["c_W_l_per_J"] for d in drv])
    dd = np.array([d["world_m"] for d in drv])
    cbar = float(np.sum(cw * dd) / np.sum(dd))
    kap_c = math.sqrt(float(np.sum((cw - cbar) ** 2 * dd)) / (len(cw) - 1))
    rows = []
    for D in distances_m:
        Ra, Rc = 0.5 * v * v / D, fm.c_mean
        se_a, se_c = kap_a / math.sqrt(D), kap_c / math.sqrt(D)
        Ua = max(min(fm.a_acc_up, Ra + q * math.sqrt(2.0 * se_a ** 2 + (o.tau_log_a * Ra) ** 2)), Ra)
        Uc = max(min(fm.c_up, Rc + q * math.sqrt(2.0 * se_c ** 2 + (o.tau_log_c * Rc) ** 2)), Rc)
        Ua_inf = max(min(fm.a_acc_up, Ra + q * math.sqrt(se_a ** 2 + (o.tau_log_a * Ra) ** 2)), Ra)
        Uc_inf = max(min(fm.c_up, Rc + q * math.sqrt(se_c ** 2 + (o.tau_log_c * Rc) ** 2)), Rc)
        Ma = min(o._combine(fm.a_acc_mean, o.tau_a, {"R": Ra, "se": se_a}), Ua_inf)
        Mc = min(o._combine(fm.c_mean, o.tau_c, {"R": Rc, "se": se_c}), Uc_inf)
        sp = dict(fuel_spec, c_upper_l_per_J=Uc, a_acc_upper_m_s2=Ua, c_mean_l_per_J=Mc, a_acc_mean_m_s2=Ma)
        f2 = I.FuelModel(sp)
        rows.append({"D_m": D, "a_acc_upper": Ua, "c_upper": Uc, "a_acc_mean": Ma, "c_mean": Mc,
                     "upper_l_per_m": float(f2.upper(v, cargo_kg, 0.0, scale)),
                     "mean_l_per_m": float(f2.mean(v, cargo_kg, 0.0, scale))})
    return rows, {"kappa_a": kap_a, "kappa_c": kap_c, "c_bar_distance_weighted": cbar, "q": q,
                  "tau_log_a": o.tau_log_a, "tau_log_c": o.tau_log_c}


def main() -> None:
    lon_spec = json.load(open(I.LON_FILE, encoding="utf-8"))
    snap = L.load_snapshot() or {}
    snap_mass = {"tare_kg": float(snap["mass_total_kg"]) - float(snap["job_cargo_mass"])}
    g = float(lon_spec["g"])
    pers = L.periods(snap)
    segs = L.load_logs(min_rows=30)
    L.label_periods(segs, pers)
    L.attach_grade(segs)
    files = sorted({s.file for s in segs if s.file.startswith("job_")})
    rows, used_logs = [], []
    for d in drives_from_run_log():
        end = L._sod(d["end"])
        cand = [f for f in files if _start_sod(f) < end]
        if not cand or d["drive"] is None:
            continue
        f = max(cand, key=_start_sod)
        ss = [s for s in segs if s.file == f]
        rig = rig_params(lon_spec, ss[0].period, snap_mass)
        x = np.concatenate([s.d["x"] for s in ss])
        z = np.concatenate([s.d["z"] for s in ss])
        dist = float(np.sum(np.hypot(np.diff(x), np.diff(z))))
        if abs(dist - d["drive"]["m"]) > max(5.0, 0.01 * dist):
            print(f"skip {f}: log distance {dist:.0f} m != run.log {d['drive']['m']} m")
            continue
        T = float(ss[-1].d["t"][-1] - ss[0].d["t"][0])
        km_nav = 100.0 * d["litres"] / d["rate_l_100km"]
        km_nav_lo = 100.0 * (d["litres"] - RES_L / 2) / (d["rate_l_100km"] + RES_RATE / 2)
        km_nav_hi = 100.0 * (d["litres"] + RES_L / 2) / (d["rate_l_100km"] - RES_RATE / 2)
        s_dist = km_nav * 1000.0 / dist
        s_time = d["game_min"] * 60.0 / T if d["game_min"] is not None else None
        W = Wss = Wgq = 0.0
        if rig is not None:
            p = rig["p"]
            for s in ss:
                t, v, thr = s.d["t"], np.abs(s.d["v"]), s.d["thr"]
                ut = np.nan_to_num(L.lag1(t, L.delayed(t, thr, rig["delays"]["throttle"]["delay_s"]),
                                          rig["delays"]["throttle"]["lag_s"]))
                pw = rig["m_eff"] * np.maximum(0.0, ut * p["p"] - (1 - ut) * p["e_p"]) * v / np.maximum(v, p["v_c"])
                gr = np.where(np.isfinite(s.d["grade"]), s.d["grade"], 0.0)
                sin_t = gr / np.sqrt(1 + gr * gr)
                pss = rig["m_eff"] * np.maximum(0.0, p["r0"] + p["r2"] * v * v + p["lam"] * g * sin_t) * v
                dt = np.diff(t)
                W += float(np.sum(pw[:-1] * dt))
                Wss += float(np.sum(pss[:-1] * dt))
                Wgq += float(np.sum((s.d["gq"][:-1] > 0) * dt))
        s_use = s_time if s_time is not None else s_dist
        row = {"file": f, "run_log_line": d["line"], "end": d["end"], "period": ss[0].period,
               "litres": d["litres"], "world_m": dist, "real_s": T, "nav_km": km_nav,
               "nav_km_interval": [km_nav_lo, km_nav_hi], "game_min": d["game_min"],
               "scale_distance": s_dist, "scale_time": s_time, "scale_used": s_use,
               "scale_used_from": "game_time / real time" if s_time is not None else "nav_distance / world distance",
               "litres_per_world_km": d["litres"] / dist * 1000.0, "litres_per_100_game_km": d["rate_l_100km"],
               "game_avg_l_100km": d["game_avg_l_100km"], "grade_known_fraction": Wgq / T if T > 0 else 0.0}
        if rig is not None and W > 0 and Wss > 0:
            row.update({"rig_source": rig["source"], "m_eff_kg": rig["m_eff"], "engine_work_J": W,
                        "steady_work_J": Wss, "work_ratio": W / Wss,
                        "a_acc_m_s2": (W - Wss) / (rig["m_eff"] * dist),
                        "c_W_l_per_J": d["litres"] / (s_use * W)})
        rows.append(row)
        used_logs.append(f)
    fit = [r for r in rows if "c_W_l_per_J" in r]
    n = len(fit)
    if n < 2:
        raise SystemExit(f"{n} usable drives: not enough for E9")
    lw = np.log([r["c_W_l_per_J"] for r in fit])
    q = float(student_t.ppf(1 - ALPHA_95 / 2, n - 1))
    c_mean = float(np.exp(lw.mean()))
    c_up = float(max(np.exp(lw.mean() + q * lw.std(ddof=1) * math.sqrt(1 + 1 / n)), np.exp(lw.max())))
    acc = np.array([r["a_acc_m_s2"] for r in fit])
    la = np.log(acc)
    a_mean = float(acc.mean())
    a_up = float(max(np.exp(la.mean() + q * la.std(ddof=1) * math.sqrt(1 + 1 / n)), acc.max()))
    for r in fit:          # check: the drive's fuel from its own engine work and the mean coefficient
        r["litres_pred_from_work"] = c_mean * r["scale_used"] * r["engine_work_J"]
        r["litres_pred_rel_error"] = r["litres_pred_from_work"] / r["litres"] - 1.0
    scales = np.array([r["scale_used"] for r in fit])
    pu = lon_spec["params_uncertainty"]
    p_ref = lon_spec["params"]
    ms = lon_spec["mass_scaling"]
    up = {k: max(float(p_ref[k]), float(pu[k]["boot_ci95"][1])) for k in ("r0", "r2", "lam")}
    out = {
        "version": 1, "provisional": False,
        "model": ("litres per world metre = s * c * m_eff * (max(0, r0(m) + r2(m) v^2 + lam(m) g sin(atan grade)) "
                  "+ a_acc); m = tare + cargo, m_eff = m + m_rot, r0/lam/r2 by the longitudinal mass scaling"),
        "units": {"c": "L per J of engine work at the wheels, per unit local scale",
                  "s": "local_scale (game s per real s)",
                  "a_acc": "m/s^2 (engine work per metre and kg_eff beyond the steady-state work)",
                  "output": "L per world metre (map / pose metres)"},
        "c_mean_l_per_J": c_mean, "c_upper_l_per_J": c_up,
        "c_rule": (f"c_W,i = litres / (s_i * engine work_i); mean: geometric mean over {n} drives; upper: "
                   f"max(largest observed, exp(mean log + t(1-ALPHA_95/2, n-1) sd sqrt(1+1/n))), the 95 % "
                   f"prediction bound for a new drive"),
        "c_cv_log": float(lw.std(ddof=1)),
        "a_acc_mean_m_s2": a_mean, "a_acc_upper_m_s2": a_up,
        "a_acc_rule": (f"a_acc,i = (W_i - W_ss,i) / (m_eff d_i); mean over {n} drives; upper: as c, max(largest "
                       f"observed, the 95 % prediction bound of log a_acc for a new drive)"),
        "scale_default": {"upper": float(scales.max()), "mean": float(np.median(scales)),
                          "rule": "largest / median scale of the drives (pass the place's local_scale when known)"},
        "resistance": {"r0": float(p_ref["r0"]), "r2": float(p_ref["r2"]), "lam": float(p_ref["lam"]),
                       "r0_up": up["r0"], "r2_up": up["r2"], "lam_up": up["lam"], "g": g,
                       "source": "longitudinal.json params and params_uncertainty boot_ci95 upper ends"},
        "mass": {"reference_mass_kg": float(ms["reference_mass_kg"]), "m_rot_kg": float(ms["m_rot_kg"]),
                 "tare_kg": snap_mass["tare_kg"], "lam_ref": float(p_ref["lam"]),
                 "source": "rig snapshot (game defs) and longitudinal.json mass_scaling"},
        "units_finding": {
            "distance_scale_nav_over_world": [r["scale_distance"] for r in rows],
            "time_scale_game_over_real": [r["scale_time"] for r in rows],
            "litres_per_100_game_km": [r["litres_per_100_game_km"] for r in rows],
            "litres_per_world_km": [r["litres_per_world_km"] for r in rows],
            "game_avg_l_100km": [r["game_avg_l_100km"] for r in rows],
            "conclusion": ("nav_distance, fuel_avg_consumption and fuel_range count game km = world km x "
                           "local_scale: the game's own average (fuel_avg_consumption) agrees with litres per "
                           "nav km, not with litres per world km (x local_scale apart). The odometer is not in "
                           "any log; drivelog.py now logs it (ratio odometer delta / world distance = local scale "
                           "if it counts game km)")},
        "drives": rows,
        "undetermined": [
            "speed dependence above 17 m/s (aero r2, undetermined in E4; upper uses the bootstrap upper end)",
            "mass dependence: two rigs, one mass each; the scaling is the longitudinal physics",
            "idle consumption (engine on, standing): no drive isolates it; inside c via the logged stops",
            "per-tick fuel: the new drive log adds fuel; E9 refits from it (passive)",
            "within-job c_W noise (no per-tick fuel yet): OnlineE9's c interval and the projection's kappa_c "
            "(between-drive spread, an upper value) until a drive log with fuel per tick exists",
            "motorway a_acc and resistance at 25 m/s: the projection assumes the identified model there; "
            "OnlineE9 measures both on the first motorway leg (W from the throttle includes any extra "
            "resistance)"],
        "provenance": L.provenance([os.path.abspath(__file__), os.path.abspath(L.__file__),
                                     os.path.abspath(I.__file__)], used_logs),
    }
    out["provenance"].setdefault("inputs", {})[L.rel(I.LON_FILE)] = L.sha256_file(I.LON_FILE)
    # order-check states: P10's case (below) and the current rig at the offline default (cargo = the
    # snapshot's job_cargo_mass, local_scale = fuel.json scale_default mean), v = 25 m/s, flat
    fm_d = I.FuelModel(out)
    CARGO_CUR, S_CUR = float(snap["job_cargo_mass"]), fm_d.scale_mean
    rep = replay_online(segs, rows, out, lon_spec, ref_states=[(25.0, 20000.0, 0.0, 19.0),
                                                              (25.0, CARGO_CUR, 0.0, S_CUR)])
    # projection case: P10's report (20 t cargo, local_scale 19 outside cities, 600 L tank); v = 25 m/s, the
    # 90 km/h truck speed limiter (Directive 92/6/EEC as amended by 2002/85/EC); D = 10 km (architecture.md §6 S1,
    # free motorway), 370 game km / 19 (P10's range under the offline bound), and the D at which one 600 L
    # tank is the bound's fuel (fixed point, by bisection)
    V_MW, CARGO_P10, S_OUT, TANK_P10 = 25.0, 20000.0, 19.0, 600.0
    pr0, _ = project(out, rep, V_MW, CARGO_P10, S_OUT, [10e3])

    def tank_gap(D):
        return project(out, rep, V_MW, CARGO_P10, S_OUT, [D])[0][0]["upper_l_per_m"] * D - TANK_P10
    lo_d, hi_d = 1e3, 1e7
    for _ in range(100):
        mid = math.sqrt(lo_d * hi_d)
        lo_d, hi_d = (mid, hi_d) if tank_gap(mid) < 0 else (lo_d, mid)
    proj, stats = project(out, rep, V_MW, CARGO_P10, S_OUT, [10e3, 370e3 / S_OUT, hi_d])
    proj_cur, _ = project(out, rep, V_MW, CARGO_CUR, S_CUR, [10e3, 370e3 / S_OUT, hi_d])
    fm0 = I.FuelModel(out)
    out["online"] = {
        "estimator": "ets2bot.ident.OnlineE9 (rule in its doc and docs/notes.md)",
        "replay": rep,
        "coverage": {m: [sum(r[m]["covered"] for r in rep), sum(r[m]["n"] for r in rep)]
                     for m in ("in_sample", "leave_one_out")},
        "projection": {"case": {"v_m_s": V_MW, "cargo_kg": CARGO_P10, "local_scale": S_OUT, "grade": 0.0,
                                "tank_l": TANK_P10},
                       "prior_upper_l_per_m": float(fm0.upper(V_MW, CARGO_P10, 0.0, S_OUT)),
                       "prior_mean_l_per_m": float(fm0.mean(V_MW, CARGO_P10, 0.0, S_OUT)),
                       "rows": proj, "stats": stats, "rule": project.__doc__.strip(),
                       "current_rig": {"case": {"v_m_s": V_MW, "cargo_kg": CARGO_CUR, "local_scale": S_CUR,
                                                "grade": 0.0},
                                       "prior_upper_l_per_m": float(fm0.upper(V_MW, CARGO_CUR, 0.0, S_CUR)),
                                       "prior_mean_l_per_m": float(fm0.mean(V_MW, CARGO_CUR, 0.0, S_CUR)),
                                       "rows": proj_cur}},
        "order": {"states": sum(r["in_sample"]["order"]["states"] for r in rep),
                  "upper_lt_mean": sum(r["in_sample"]["order"]["upper_lt_mean"] for r in rep),
                  "min_upper_over_mean": min(r["in_sample"]["order"]["min_upper_over_mean"] for r in rep),
                  "constraint_active_ticks": {k: sum(r["in_sample"]["order"]["constraint_active_ticks"][k]
                                                     for r in rep) for k in ("c", "a_acc")}},
    }
    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=1)
    for r in rows:
        print(f"{r['file']} {r['period']} {r['litres']:5.1f} L  world {r['world_m']:6.0f} m  T {r['real_s']:5.0f} s  "
              f"s_d {r['scale_distance']:5.2f} s_t {r['scale_time'] or float('nan'):5.2f}  "
              f"L/100 game km {r['litres_per_100_game_km']:5.1f}  L/world km {r['litres_per_world_km']:5.2f}  "
              f"W/Wss {r.get('work_ratio', float('nan')):4.2f}  c_W {r.get('c_W_l_per_J', float('nan')):.3e}  "
              f"a_acc {r.get('a_acc_m_s2', float('nan')):.4f}")
    print(f"c_W mean {c_mean:.3e}  upper {c_up:.3e} L/J (cv log {lw.std(ddof=1):.3f}); a_acc mean {a_mean:.4f} "
          f"upper {a_up:.4f} m/s2; check (fuel from own work, mean c):",
          [round(r["litres_pred_rel_error"], 3) for r in fit])
    fm = I.load_fuel(OUT)
    for v in (15.0, 22.0, 25.0):
        print(f"  v {v} m/s flat, cargo {snap['job_cargo_mass']:.0f} kg: mean {fm.mean(v, snap['job_cargo_mass'], 0.0) * 1e3:.2f}"
              f"  upper {fm.upper(v, snap['job_cargo_mass'], 0.0) * 1e3:.2f} L/world km (s default); upper at 5 % grade "
              f"{fm.upper(v, snap['job_cargo_mass'], 0.05) * 1e3:.2f}")
    for r in rep:
        print(f"  online {r['file']}: W {r['engine_work_J'] / next(d for d in rows if d['file'] == r['file'])['engine_work_J'] - 1:+.1e} "
              f"a_acc {r['a_acc']['R']:.4f} [{r['a_acc']['lo']:.4f}, {r['a_acc']['hi']:.4f}] -> upper {r['a_acc_upper']:.4f} "
              f"(prior {r['prior_a_acc_upper']:.4f}); coverage {r['in_sample']['covered']}/{r['in_sample']['n']}, "
              f"leave-one-out {r['leave_one_out']['covered']}/{r['leave_one_out']['n']}")
    pj = out["online"]["projection"]
    print(f"  projection v {V_MW} cargo {CARGO_P10:.0f} s {S_OUT}: prior upper {pj['prior_upper_l_per_m'] * 1e3:.2f}, "
          f"mean {pj['prior_mean_l_per_m'] * 1e3:.2f} L/world km")
    for r in proj:
        print(f"    after {r['D_m'] / 1e3:6.1f} km: a_acc_up {r['a_acc_upper']:.4f} c_up {r['c_upper']:.3e} -> upper "
              f"{r['upper_l_per_m'] * 1e3:.2f} L/world km, mean {r['mean_l_per_m'] * 1e3:.2f}; {TANK_P10:.0f} L = "
              f"{TANK_P10 / r['upper_l_per_m'] * S_OUT / 1e3:.0f} game km")
    pc = pj["current_rig"]
    print(f"  current rig v {V_MW} cargo {CARGO_CUR:.0f} s {S_CUR:.2f}: prior upper {pc['prior_upper_l_per_m'] * 1e3:.2f}, "
          f"mean {pc['prior_mean_l_per_m'] * 1e3:.2f} L/world km")
    for r in proj_cur:
        print(f"    after {r['D_m'] / 1e3:6.1f} km: a_acc up {r['a_acc_upper']:.4f} mean {r['a_acc_mean']:.4f} -> upper "
              f"{r['upper_l_per_m'] * 1e3:.2f} L/world km, mean {r['mean_l_per_m'] * 1e3:.2f}")
    print("  order upper >= mean:", out["online"]["order"])
    print("wrote", L.rel(OUT))


if __name__ == "__main__":
    main()
