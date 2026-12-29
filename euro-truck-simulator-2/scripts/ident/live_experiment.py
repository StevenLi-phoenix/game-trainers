"""Live identification experiments (docs/notes.md "Live experiments"; architecture.md §5 E1, E2, E4, E5).

    This drives the truck. Run it only attended, on an empty straight road, in an offline single-player profile.

    .venv/Scripts/python.exe scripts/ident/live_experiment.py --confirm-live --exp E4
    .venv/Scripts/python.exe scripts/ident/live_experiment.py --confirm-live --exp E1
    .venv/Scripts/python.exe scripts/ident/live_experiment.py --confirm-live --exp E2E5
    .venv/Scripts/python.exe scripts/ident/live_experiment.py --confirm-live --exp E1x   # attended
    .venv/Scripts/python.exe scripts/ident/live_experiment.py --print-programme --exp E4   # offline
    .venv/Scripts/python.exe scripts/ident/live_experiment.py --evaluate data/ident/live/E1x_<stamp>.csv  # offline

Without --confirm-live the script refuses before it opens the game bridge. --print-programme
only prints the step programme (no game access).

E4  pedal steps on a straight lane of the current road, at several speeds: each throttle and brake
    level held >= 2 s (architecture.md §5 E4), coast between steps, FULL/COAST dithering (gear hunting),
    one full brake from <= 15 m/s. Lane keeping: ets2bot.follow.PathFollower on the lane centre
    from the map; the experiment only overrides the pedals.
E1  steering doublets (+1 then -1 for the same time, back to the start angle) at constant speed;
    the step time keeps the lateral acceleration of the step inside a_y,valid (E3).
E1x (attended; architecture.md §5 E1x, OF24) input coverage at speed: for each speed band whose u_valid
    (steering.json "coverage") is below 1, at the band's middle speed (and, above the top band, at the
    posted limit), on an empty straight: ceil(n_min_median / (2 q)) doublets (q effective samples per
    half, so n_min_median = 6 effective samples in the bin, architecture.md §4.1) from the hold level
    u_0 = -c delta / k, u_0 + du for m decision steps then u_0 - du for m steps (m = max(ceil(t_d / dt) + 1,
    s + 1), s = the band's published stride ceil(tau_int): m - 1 log intervals' delay-shifted held means lie
    inside each half, and m - 1 >= s of them contain q = floor((m - 1) / s) >= 1 thinned ticks),
    du = the next |u| bin above u_valid
    (u_valid + the width of the band's top admitted bin, at most 1), signs alternating, the lane follower
    steering in between for ln(1/ALPHA_95)/c(v) (the wheel's 95 % settling time). Before each doublet the
    predicted response with the prior band (k at its 95 % upper end, L_eff at its lower end, no correction
    by the follower) must keep C5 (|a_y| <= a_y,valid(v)) and C1 (|cte| + lateral excursion <= e_max);
    otherwise the doublet is skipped and counted. `--evaluate LOG` gives the bin the median rule's verdict
    (steercov.bin_test on the log's every s-th tick of a run: the 1 - ALPHA_95 interval of the bin's median
    input-signed residual inside the band = pass: admitted; entirely outside = fail: recorded as invalid,
    lowers u_lim; anything else, incl. fewer than 6 effective samples = undecided: recorded, nothing
    changes) and writes data/ident/e1x.json.
E2E5 parked (parking brake on, v = 0): full lock right until the wheel stops, full lock left until it
    stops, centre (E2); 0.3 s steps at standstill (E1, standstill part); brake held at standstill
    until the arcade gearbox selects reverse, timing it (E5), then out of reverse.

Safety (any trigger -> abort: pedals released, controlled stop, exit code 2):
  telemetry lost / paused / data/STOP present (autopilot.stop_requested);
  any damage (wear sum increases), any fine event, any wheel_on_ground lift while moving;
  |cross-track error| > e_max = (W - w)/2 = 0.975 m (architecture.md 2.3.4);
  speed above the posted limit (nav_speed_limit) or 90 km/h (Directive 92/6/EEC);
  ETS2LA: a vehicle in the corridor |lateral| <= W ahead within s_stop(v), or - during brake
  steps - behind within s_stop(v): s_stop = v T_gap + v^2 / (2 b_n), T_gap = 2 s (UK Highway Code
  r126), b_n = 3.4 m/s^2 (AASHTO), W = 4.5 m (map lane width);
  the lane path ahead too short for the next step, or curvature * v^2 above a_y,valid (E3);
  reverse gear while a forward step runs. ETS2LA unavailable -> refuse (no traffic check, no run).

Every tick is logged (docs/notes.md logging spec) to data/ident/live/<exp>_<date>_<time>.csv with a
json summary next to it.
"""
from __future__ import annotations

import argparse
import csv
import datetime as _dt
import json
import math
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
LIVE_DIR = os.path.join(ROOT, "data", "ident", "live")

# ---- constants and their sources (architecture.md §4.1)
LANE_W = 4.5                       # D: map lane width (mapdata.LANE_W)
TRUCK_W = 2.55                     # L: vehicle width limit, e_max = (W - w)/2 (architecture.md 2.3.4)
E_MAX = (LANE_W - TRUCK_W) / 2.0
B_N = 3.4                          # L: AASHTO Green Book stopping-sight-distance deceleration
T_GAP = 2.0                        # L: UK Highway Code rule 126
V_TRUCK_MAX = 90.0 / 3.6           # L: Directive 92/6/EEC (N3 speed limiter)
RIG_LEN = 16.5                     # L: Dir. 96/53/EC Annex I 1.1 (articulated vehicle length)
HOLD_S = 2.0                       # architecture.md §5 E4: hold each level for >= 2 s
E1_STEP_S = 0.3                    # architecture.md §5 E1: u = +-1 for 0.3 s
V_FULL_BRAKE_MAX = 15.0            # architecture.md §5 E4: full brake from <= 15 m/s
# design points of the experiment (where data are missing, data/ident/longitudinal.json "coverage"):
# brake commands in (0, 0.102) never occurred, > 0.5 rare; throttle > 0.85 never; speeds 1-17 m/s
THROTTLE_LEVELS = (0.2, 0.4, 0.6, 0.8, 1.0)
BRAKE_LEVELS = (0.02, 0.05, 0.1, 0.2, 0.3, 0.45, 0.6)
SPEEDS = (5.0, 10.0, 15.0)
V_LO = 2.0                         # below 2 m/s the identified map is not adequate (residual table)
DITHER = (10, 1.0)                 # cycles, seconds per half cycle (> throttle delay + lag ~0.5 s)
HZ = 30.0                          # control/log rate = the drive-log rate the fits used


def programme_e4(limit: float) -> list[dict]:
    """The E4 step list for a posted limit (m/s)."""
    out = []
    for vs in SPEEDS:
        if vs > min(limit, V_TRUCK_MAX) - 1.0:
            continue
        for u in THROTTLE_LEVELS:
            out.append({"kind": "throttle", "v_start": vs, "u": u, "hold": HOLD_S})
            out.append({"kind": "coast", "v_start": None, "u": 0.0, "hold": HOLD_S})
        for u in BRAKE_LEVELS:
            out.append({"kind": "brake", "v_start": vs, "u": u, "hold": HOLD_S})
        out.append({"kind": "dither", "v_start": vs, "u": 1.0, "hold": 2 * DITHER[0] * DITHER[1]})
    vfb = min(V_FULL_BRAKE_MAX, limit - 1.0, V_TRUCK_MAX - 1.0)
    out.append({"kind": "brake", "v_start": vfb, "u": 1.0, "hold": HOLD_S})
    return out


# ---------------------------------------------------------------------------------------- E1x
E1X_FILE = os.path.join(ROOT, "data", "ident", "e1x.json")


def _alpha() -> float:
    sys.path.insert(0, ROOT)
    from ets2bot.contracts import ALPHA_95
    return float(ALPHA_95)


def programme_e1x(st_model, limit: float, dt: float) -> list[dict]:
    """E1x steps from the published coverage (see the module doc). dt: the decision step (T_loop). Each
    step carries "infeasible": the reason a doublet from the straight-ahead hold (u_0 = 0, cte = 0) fails
    the predicted-response check (`e1x_doublet_ok`: C5 / C1 with the prior band), or "". An infeasible
    step would skip every doublet; the run leaves it out and it stays undetermined."""
    import steercov as SC
    cov = (st_model.spec.get("coverage") or {}).get("bands") or []
    n_med = SC.n_min_median(_alpha())
    v_cap = min(limit, V_TRUCK_MAX) - 1.0
    out = []
    rows = [b for b in cov if b.get("u_valid") is not None]
    for i, b in enumerate(rows):
        top = i == len(rows) - 1
        for v_band, vt in ([(b["v"], 0.5 * (b["v"][0] + b["v"][1]))]
                           + ([([b["v"][1], V_TRUCK_MAX], v_cap)] if top and v_cap > b["v"][1] else [])):
            uv = float(st_model.u_valid_at(vt))
            if uv >= 1.0 or vt > v_cap or vt < V_LO:
                continue
            ins = [x for x in b["bins"] if x.get("verdict", "pass" if x["inside"] else "") == "pass"]
            w = (ins[-1]["abs_u"][1] - ins[-1]["abs_u"][0]) if ins else uv
            du = min(1.0, uv + w)
            c = float(st_model.c(vt))
            settle = math.log(1.0 / _alpha()) / c
            stride = int(b.get("stride") or 1)
            m = max(int(math.ceil(float(st_model.delay) / dt - 1e-12)) + 1, stride + 1)
            q_half = (m - 1) // stride                             # effective samples per half, at least
            n_min = int(math.ceil(n_med / (2.0 * q_half)))         # doublets
            out.append({"kind": "e1x", "v_start": vt, "u": du, "u_valid": uv, "band": list(v_band),
                        "q": list(b.get("bin_band") or [b["q025"], b["q975"]]), "n": n_min, "dt": dt,
                        "stride": stride, "n_eff_per_half": q_half,
                        "hold_steps": m, "pulse_s": m * dt, "settle": settle,
                        "hold": n_min * (2 * m * dt + settle) * 2.0})
            out[-1]["infeasible"] = e1x_doublet_ok(st_model, vt, du, 0.0, 0.0, out[-1])
    return out


def e1x_predicted(v: float, du: float, dt: float, settle: float, k_hi: float, c: float, L_lo: float):
    """Excess response of one doublet (+du for dt, -du for dt, then the hold u_0; dt = the half's length,
    the step's pulse_s) over the held path, with
    delta_e' = -k (u - u_0) - c delta_e (the hold cancels c delta_0), yaw psi_e' = v delta_e / L and lateral
    y_e' = v psi_e. Exact delta_e per piece; psi_e and y_e by the trapezoid rule on dt/64 steps (the delta_e
    pieces are exponentials: the rule's error is < 1e-4 relative at this step). Returns (peak |a_y| excess,
    peak |y_e|)."""
    import numpy as np
    h = dt / 64.0
    tt = np.arange(0.0, 2 * dt + settle + h, h)
    de = np.empty_like(tt)
    d1 = -(k_hi * du / c) * (1 - math.exp(-c * dt))
    for i, x in enumerate(tt):
        if x <= dt:
            de[i] = -(k_hi * du / c) * (1 - math.exp(-c * x))
        elif x <= 2 * dt:
            de[i] = (k_hi * du / c) + (d1 - k_hi * du / c) * math.exp(-c * (x - dt))
        else:
            d2 = (k_hi * du / c) + (d1 - k_hi * du / c) * math.exp(-c * dt)
            de[i] = d2 * math.exp(-c * (x - 2 * dt))
    psi = np.r_[0.0, np.cumsum(0.5 * (de[1:] + de[:-1]) * h)] * v / L_lo
    y = np.r_[0.0, np.cumsum(0.5 * (psi[1:] + psi[:-1]) * h)] * v
    return float(np.max(np.abs(de)) * v * v / L_lo), float(np.max(np.abs(y)))


def e1x_doublet_ok(st_model, v: float, du_signed: float, u0: float, cte: float, step: dict) -> str:
    """'' when the predicted doublet keeps |u| <= 1, C5 and C1 with the prior band; else the reason."""
    import numpy as np
    if abs(u0) + abs(du_signed) > 1.0:
        return f"|u_0| + du = {abs(u0) + abs(du_signed):.3f} > 1"
    k = float(st_model.k(v))
    kc = st_model.k_ci95
    k_hi = float(np.interp(abs(v), st_model.v_pts, kc[1])) if kc is not None else k
    lo, _ = st_model.L_eff_interval(v)
    L_lo = float(lo) if np.isfinite(lo) and lo > 0 else float(st_model.L_eff(v))
    ay, y = e1x_predicted(v, abs(du_signed), step.get("pulse_s", step["dt"]), step["settle"], max(k, k_hi),
                          float(st_model.c(v)), L_lo)
    ayv = st_model.a_y_valid_at(v)
    if ayv is None or ay > ayv:
        return f"C5: predicted a_y excess {ay:.3f} > a_y,valid {ayv}"
    if abs(cte or 0.0) + y > E_MAX:
        return f"C1: |cte| {abs(cte or 0.0):.3f} + excursion {y:.4f} > e_max {E_MAX:.3f}"
    return ""


def evaluate_e1x(cols: dict, st_model, steps: list[dict]) -> list[dict]:
    """Admission per E1x step from a log's columns (t, speed, cmd_steer, delta as numpy arrays): samples as
    the E1 fit (fit_steering.assemble: forward-difference rate, held mean of the command over the
    delay-shifted interval, mid-interval delta and |v|), residual against the published k, c; the bin
    (u_valid, du] of the step's speed band, |delta| <= max_delta; effective samples = the ticks whose index
    within a run (steercov.run_ticks) is a multiple of the step's stride (the band's ceil(tau_int));
    steercov.bin_test of their input-signed residual (steercov.input_signed) against the band's `bin_band`
    (its 2.5-97.5 % band). admitted = verdict 'pass'; 'fail' lowers u_lim; 'undecided' changes nothing."""
    import numpy as np
    import steercov as SC
    from fit_steering import held_mean
    t, v, u, d = (np.asarray(cols[k], float) for k in ("t", "speed", "cmd_steer", "delta"))
    rate = np.diff(d) / np.diff(t)
    um = held_mean(t, u, st_model.delay)
    dm = 0.5 * (d[1:] + d[:-1])
    vm = np.abs(0.5 * (v[1:] + v[:-1]))
    r = rate - (-np.asarray(st_model.k(vm)) * um - np.asarray(st_model.c(vm)) * dm)
    ok = np.isfinite(r) & np.isfinite(um) & (np.abs(dm) <= st_model.max_delta)
    run, tick = SC.run_ticks(t)
    ok &= run >= 0
    out = []
    for stp in steps:
        if stp.get("kind") != "e1x":
            continue
        lo, hi = stp["band"]
        m = ok & (vm >= lo) & (vm <= hi) & (np.abs(um) > stp["u_valid"]) & (np.abs(um) <= stp["u"] + 1e-9)
        m &= SC.thin(tick, int(stp.get("stride") or 1))
        bt = SC.bin_test(SC.input_signed(r[m], um[m]), stp["q"][0], stp["q"][1], _alpha())
        ad = bt["verdict"] == "pass"
        out.append({"v": [lo, hi], "abs_u": [stp["u_valid"], stp["u"]], "stride": int(stp.get("stride") or 1),
                    **bt, "admitted": ad, "u_valid": stp["u"] if ad else None})
    return out


def write_e1x(results: list[dict], log_rel: str, path: str = E1X_FILE) -> dict:
    """Merge into data/ident/e1x.json: per speed band the largest admitted u_valid; invalid bins listed."""
    import identlib as IL
    import steercov as SC
    cur = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {"admitted": [], "invalid": []}
    cur.setdefault("undecided", [])
    for r_ in results:
        rec = dict(r_, log=log_rel)
        if r_["admitted"]:
            same = [a for a in cur["admitted"] if a["v"] == r_["v"]]
            if not same or max(a["u_valid"] for a in same) < r_["u_valid"]:
                cur["admitted"].append(rec)
        elif r_.get("verdict") == "fail":
            cur["invalid"].append(rec)
        else:
            cur["undecided"].append(rec)
    cur["rule"] = ("architecture.md §5 E1x, §2.3.1 L4, §4.1: the median rule on a bin (u_valid, du] at a speed band "
                   "(steercov.bin_test on every stride-th tick of a run, input-signed residual of the published "
                   "model, the band's bin_band): pass = admitted (SteeringModel.u_valid_at takes the largest "
                   "admitted du); fail (interval entirely outside) = invalid (SteeringModel.u_lim_at: the bin's "
                   "lower edge); undecided = recorded only")
    cur["provenance"] = IL.provenance([os.path.abspath(__file__), os.path.abspath(SC.__file__)], [], map_inputs=False)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cur, f, indent=1)
    return cur


def read_log_columns(path: str) -> dict:
    import numpy as np
    with open(path, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    return {k: np.array([float(r_[k]) for r_ in rows]) for k in ("t", "speed", "cmd_steer", "delta")}


def need_distance(step: dict, v_now: float = 0.0, a_up: float = 0.3) -> float:
    """Path length a step needs from speed v_now: run-up to v_start at a_up (the smallest identified
    full-throttle acceleration at 5-15 m/s, data/ident/longitudinal.json a_max_table, ~0.3 m/s^2),
    the hold at up to v_start + 3 m/s, then a normal stop (b_n) and the rig length."""
    vs = step["v_start"] if step["v_start"] is not None else v_now
    run = max(vs * vs - v_now * v_now, 0.0) / (2 * a_up)
    vh = max(vs, v_now) + 3.0
    return run + vh * step["hold"] + vh * vh / (2 * B_N) + RIG_LEN


# ---------------------------------------------------------------------------------------- map
def lane_path(md, lg, x: float, z: float, heading: float, need_m: float):
    """Lane centre ahead of the truck from the map: the lane it is in, chained over road items while
    they continue without a prefab. Returns (path (N, 2), info) or (None, reason)."""
    import numpy as np
    a = heading * 2 * math.pi
    fwd = np.array([-math.sin(a), -math.cos(a)])
    p0 = np.array([x, z])
    best = None
    for uid in md.items_near(x, z, 80.0):
        if uid not in md.roads:
            continue
        for forward in (True, False):
            for lane in lg.truck_lanes(uid, forward):
                pts = lg.road_lane(uid, forward, lane)
                if len(pts) < 2:
                    continue
                d = np.linalg.norm(pts - p0, axis=1)
                j = int(np.argmin(d))
                tan = pts[min(j + 1, len(pts) - 1)] - pts[max(j - 1, 0)]
                tan = tan / max(np.linalg.norm(tan), 1e-9)
                if d[j] <= LANE_W / 2 and float(tan @ fwd) > math.cos(math.radians(25)):
                    if best is None or d[j] < best[0]:
                        best = (float(d[j]), uid, forward, lane, j)
    if best is None:
        return None, "not on a road lane (no lane within W/2 aligned within 25 deg)"
    _, uid, forward, lane, j = best
    path = [lg.road_lane(uid, forward, lane)[j:]]
    length = float(np.sum(np.linalg.norm(np.diff(path[0], axis=0), axis=1)))
    chain = [(uid, forward, lane)]
    while length < need_m:
        road = md.roads[uid]
        end_node = md.nodes[road.b if forward else road.a]
        nxt = [i for i in (end_node.fwd, end_node.bwd) if i != uid and i in md.roads]
        if not nxt:
            break
        uid2 = nxt[0]
        r2 = md.roads[uid2]
        fwd2 = r2.a == end_node.uid
        end_pt = lg.road_lane_end(uid, forward, lane, 1)
        cand = [(float(np.linalg.norm(lg.road_lane_end(uid2, fwd2, ln, 0) - end_pt)), ln) for ln in lg.truck_lanes(uid2, fwd2)]
        cand = [c for c in cand if c[0] <= LANE_W / 2]
        if not cand:
            break
        lane = min(cand)[1]
        uid, forward = uid2, fwd2
        seg = lg.road_lane(uid, forward, lane)
        path.append(seg[1:])
        length += float(np.sum(np.linalg.norm(np.diff(seg, axis=0), axis=1)))
        chain.append((uid, forward, lane))
    P = np.concatenate(path)
    return P, {"length_m": length, "items": chain, "lateral_offset_m": best[0]}


# ---------------------------------------------------------------------------------------- safety
class Safety:
    def __init__(self, br, la, t0) -> None:
        from ets2bot.autopilot import Supervisor
        self.br, self.la = br, la
        self.sup = Supervisor(t0)
        self.wear0 = self._wear(t0)

    @staticmethod
    def _wear(t) -> float:
        return (t.wear_engine + t.wear_transmission + t.wear_cabin + t.wear_chassis + t.wear_wheels
                + t.trailer[0].wear_chassis + t.trailer[0].wear_wheels + t.trailer[0].wear_body + t.trailer[0].cargo_damage)

    @staticmethod
    def s_stop(v: float) -> float:
        return abs(v) * T_GAP + v * v / (2 * B_N)

    def traffic(self, t, behind: bool) -> str:
        import numpy as np
        veh = self.la.traffic()
        if veh is None:
            return "ETS2LA traffic unavailable"
        a = t.placement.heading * 2 * math.pi
        fwd = np.array([-math.sin(a), -math.cos(a)])
        right = np.array([math.cos(a), -math.sin(a)])
        p = np.array([t.placement.x, t.placement.z])
        s = self.s_stop(t.speed)
        for o in veh:
            q = np.array([o.x, o.z]) - p
            lon, lat = float(q @ fwd), float(q @ right)
            if abs(lat) > LANE_W:
                continue
            if lon > 0 and lon - o.length / 2 - 5.0 < s:          # 5 m: truck origin to front bumper (cab)
                return f"vehicle ahead at {lon:.0f} m (s_stop {s:.0f} m)"
            if behind and lon < 0 and -lon - o.length / 2 - RIG_LEN < s:
                return f"vehicle behind at {-lon:.0f} m (s_stop {s:.0f} m)"
        return ""

    def check(self, t, thr: float, now: float, dt: float, cte: float | None, braking: bool) -> str:
        from ets2bot.autopilot import stop_requested
        if not self.br.alive(t):
            return "telemetry lost"
        if stop_requested():
            return "data/STOP present"
        why = self.sup.check(t, thr, now, dt)
        if why:
            return why
        if self._wear(t) > self.wear0 + 1e-6:
            return "damage"
        for name, _ in self.br.new_events(t):
            if "fine" in name:
                return f"fine ({name})"
        if abs(t.speed) > 0.5 and any(not t.wheel_on_ground[i] for i in range(t.wheel_count)):
            return "wheel lift"
        if cte is not None and abs(cte) > E_MAX:
            return f"cross-track error {cte:+.2f} m > e_max"
        lim = t.nav_speed_limit if t.nav_speed_limit > 1.0 else V_TRUCK_MAX
        if t.speed > min(lim, V_TRUCK_MAX):
            return f"speed {t.speed:.1f} above the limit {min(lim, V_TRUCK_MAX):.1f}"
        return self.traffic(t, behind=braking)


# ---------------------------------------------------------------------------------------- logging
LOG_COLS = ["t", "exp", "step", "phase", "x", "y", "z", "heading", "pitch", "roll", "speed", "vx", "vy", "vz",
            "ax", "ay", "az", "wx", "wy", "wz", "rpm", "gear", "displayed_gear",
            "cmd_steer", "cmd_thr", "cmd_brk", "in_steer", "in_thr", "in_brk", "eff_steer", "eff_thr", "eff_brk",
            "delta", "cte", "wheels_on_ground", "parking_brake", "motor_brake", "retarder", "air_pressure",
            "brake_temp", "fuel", "game_time", "local_scale", "write_tick_ms", "cargo_mass", "paused",
            "wear_sum", "trailer_x", "trailer_z", "trailer_heading", "nav_limit"]


def log_row(w, t0, t, exp, step, phase, u, cte, wear) -> None:
    from ets2bot.vehicle import front_wheel_angle
    p = t.placement
    tr = t.trailer[0].placement
    w.writerow([round(time.monotonic() - t0, 4), exp, step, phase, round(p.x, 3), round(p.y, 3), round(p.z, 3),
                round(p.heading, 6), round(p.pitch, 6), round(p.roll, 6), round(t.speed, 4),
                *[round(float(x), 4) for x in t.local_velocity], *[round(float(x), 4) for x in t.local_acceleration],
                *[round(float(x), 5) for x in t.local_angular_velocity], round(t.engine_rpm, 1), t.gear,
                t.displayed_gear, round(u[0], 4), round(u[1], 4), round(u[2], 4), round(t.input_steering, 4),
                round(t.input_throttle, 4), round(t.input_brake, 4), round(t.effective_steering, 4),
                round(t.effective_throttle, 4), round(t.effective_brake, 4), round(front_wheel_angle(t), 5),
                "" if cte is None else round(cte, 3),
                "".join(str(int(t.wheel_on_ground[i])) for i in range(t.wheel_count)), int(t.parking_brake),
                int(t.motor_brake), t.retarder_level, round(t.air_pressure, 2), round(t.brake_temperature, 1),
                round(t.fuel, 3), t.game_time, round(t.local_scale, 3), t.write_tick_ms, round(t.job_cargo_mass, 1),
                int(t.paused), round(wear, 6), round(tr.x, 3), round(tr.z, 3), round(tr.heading, 6),
                round(t.nav_speed_limit, 2)])


# ---------------------------------------------------------------------------------------- runs
def controlled_stop(br, v, ok: bool) -> None:
    """As autopilot.drive_path's exit: brake to a stop, release, parking brake."""
    end = time.monotonic() + 8.0
    while time.monotonic() < end:
        t = br.read()
        if abs(t.speed) < 0.2:
            break
        br.set_axes(steering=0.0, throttle=0.0, brake=0.5 if ok else 0.8)
        time.sleep(0.05)
    br.set_axes(steering=0.0, throttle=0.0, brake=0.0)
    if abs(br.read().speed) < 0.3:
        v.parking_brake(True)
    br.set_axes(steering=0.0, throttle=0.0, brake=0.0)


def run_on_lane(exp: str, br, v, la, steps: list[dict], st_model, w) -> tuple[bool, str, list]:
    """Drive the lane ahead with PathFollower steering; the step programme sets the pedals (E4) or
    adds steering doublets (E1)."""
    import numpy as np
    from ets2bot.autopilot import arcade_guard
    from ets2bot.follow import FollowParams, PathFollower
    from ets2bot.lanegraph import lane_graph
    from ets2bot.mapdata import MapData
    from ets2bot.navigate import max_curvature
    from ets2bot.vehicle import Geometry, pose_of

    t = br.read()
    md = MapData.load()
    lg = lane_graph(md)
    need = need_distance(steps[0], t.speed) + sum(need_distance(s, s["v_start"] or 0.0) for s in steps[1:])
    path, info = lane_path(md, lg, t.placement.x, t.placement.z, t.placement.heading, need)
    if path is None:
        return False, f"refused: {info}", []
    a_y_valid = getattr(st_model, "a_y_valid", None)
    if a_y_valid is None:
        return False, "refused: a_y,valid (E3) not identified", []
    v_top = max((s["v_start"] or 0.0) for s in steps) + 3.0
    kmax = max_curvature(path) if len(path) > 5 else 0.0
    if kmax * v_top ** 2 > a_y_valid:
        return False, f"refused: lane not straight enough (kappa {kmax:.4f} 1/m, kappa v^2 > a_y_valid {a_y_valid:.2f})", []
    geom = Geometry.from_telemetry(t)
    fol = PathFollower(path, geom, FollowParams(v_max=v_top))
    safety = Safety(br, la, t)
    results = []
    k_step, phase, t_phase = 0, "runup", time.monotonic()
    t_start = last = time.monotonic()
    dither_i = 0
    doublet = None
    e1x = None
    ok, reason = False, ""
    try:
        while k_step < len(steps):
            if phase == "runup" and steps[k_step].get("skip"):
                k_step += 1
                continue
            now = time.monotonic()
            dt = max(now - last, 1e-3)
            last = now
            t = br.read()
            pose = pose_of(t)
            steer, thr_f, brk_f = fol.step(pose, t, dt, None)
            st = fol.state
            step = steps[k_step]
            if phase == "runup" and st.remaining < need_distance(step, t.speed):
                reason = f"lane ahead too short for step {k_step} (resume with --from-step {k_step})"
                break
            thr, brk = thr_f, brk_f
            braking = False
            if phase == "runup":
                target = step["v_start"]
                if target is None or t.speed >= target:
                    phase, t_phase = "hold", now
                else:
                    thr, brk = 1.0, 0.0
            if phase == "hold":
                el = now - t_phase
                kind = step["kind"]
                if kind == "throttle":
                    thr, brk = step["u"], 0.0
                elif kind == "coast":
                    thr, brk = 0.0, 0.0
                elif kind == "brake":
                    thr, brk, braking = 0.0, step["u"], True
                elif kind == "dither":
                    dither_i = int(el / DITHER[1])
                    thr, brk = (1.0 if dither_i % 2 == 0 else 0.0), 0.0
                elif kind == "doublet":
                    if doublet is None:
                        k = float(st_model.k(t.speed))
                        T = min(E1_STEP_S, a_y_valid * geom.wheelbase / max(t.speed ** 2 * k, 1e-6))
                        doublet = (now, T)
                    t0d, T = doublet
                    if now - t0d < T:
                        steer = step["u"]
                    elif now - t0d < 2 * T:
                        steer = -step["u"]
                    thr, brk = thr_f, brk_f
                elif kind == "e1x":
                    from ets2bot.vehicle import front_wheel_angle
                    if e1x is None:
                        e1x = {"i": 0, "t0": None, "next": now, "sign": 1.0, "skipped": [], "u0": 0.0, "du": 0.0}
                    if e1x["t0"] is None and now >= e1x["next"]:
                        k_ = float(st_model.k(t.speed))
                        u0 = -float(st_model.c(t.speed)) * front_wheel_angle(t) / k_
                        du = e1x["sign"] * step["u"]
                        why_not = e1x_doublet_ok(st_model, t.speed, du, u0, st.cte, step)
                        if why_not:
                            e1x["skipped"].append(why_not)
                            e1x["next"] = now + step["settle"]
                        else:
                            e1x.update(t0=now, u0=u0, du=du)
                    if e1x["t0"] is not None:
                        el2 = now - e1x["t0"]
                        if el2 < step.get("pulse_s", step["dt"]):
                            steer = e1x["u0"] + e1x["du"]
                        elif el2 < 2 * step.get("pulse_s", step["dt"]):
                            steer = e1x["u0"] - e1x["du"]
                        else:
                            e1x.update(t0=None, i=e1x["i"] + 1, sign=-e1x["sign"], next=now + step["settle"])
                    thr, brk = thr_f, brk_f
                done = el >= step["hold"] or (kind == "brake" and t.speed <= V_LO) or \
                    (kind in ("throttle", "dither") and t.speed >= v_top) or \
                    (kind == "e1x" and e1x is not None and e1x["i"] >= step["n"])
                if done:
                    extra = {"doublets": e1x["i"], "skipped": e1x["skipped"]} if kind == "e1x" and e1x else {}
                    results.append({"step": k_step, **step, **extra, "t_end": now - t_start, "v_end": t.speed})
                    k_step += 1
                    phase, t_phase, doublet, e1x = "runup", now, None, None
            why = safety.check(t, thr, now, dt, st.cte, braking)
            if why:
                reason = f"abort: {why}"
                break
            thr, brk = arcade_guard(v, t, thr, brk)
            br.set_axes(steering=steer, throttle=thr, brake=brk)
            log_row(w, t_start, t, exp, k_step, phase, (steer, thr, brk), st.cte, safety._wear(t))
            sl = 1.0 / HZ - (time.monotonic() - now)
            if sl > 0:
                time.sleep(sl)
        else:
            ok, reason = True, "programme complete"
    finally:
        controlled_stop(br, v, ok)
    return ok, reason, results


def run_parked(br, v, w) -> tuple[bool, str, list]:
    """E2 (full lock both ways), E1 standstill steps, E5 (reverse engagement), parking brake on."""
    from ets2bot.vehicle import front_wheel_angle
    t = br.read()
    if abs(t.speed) > 0.05:
        return False, "refused: not at a standstill", []
    if not t.parking_brake and not v.parking_brake(True):
        return False, "refused: parking brake could not be set", []
    t_start = time.monotonic()
    res = []
    safety_wear0 = Safety._wear(t)

    def hold_until_still(u: float, label: str) -> dict:
        hist = []
        t0 = time.monotonic()
        while True:
            t = br.read()
            if not br.alive(t) or t.paused:
                raise RuntimeError("telemetry lost / paused")
            if Safety._wear(t) > safety_wear0 + 1e-6:
                raise RuntimeError("damage")
            br.set_axes(steering=u, throttle=0.0, brake=0.0)
            d = front_wheel_angle(t)
            hist.append((time.monotonic(), d))
            log_row(w, t_start, t, "E2", label, "hold", (u, 0.0, 0.0), None, Safety._wear(t))
            # still: no change beyond the 1e-4 rad logging resolution over the last 0.5 s
            recent = [h for h in hist if h[0] >= hist[-1][0] - 0.5]
            if hist[-1][0] - t0 > 1.0 and max(r[1] for r in recent) - min(r[1] for r in recent) <= 1e-4:
                return {"exp": "E2", "u": u, "delta_lock": d, "t_to_lock_s": hist[-1][0] - t0}
            if hist[-1][0] - t0 > 15.0:
                return {"exp": "E2", "u": u, "delta_lock": None, "note": "no plateau within 15 s"}
            time.sleep(1.0 / HZ)

    def step(u: float, dur: float, label: str) -> None:
        t0 = time.monotonic()
        while time.monotonic() - t0 < dur + 1.0:
            t = br.read()
            cmd = u if time.monotonic() - t0 < dur else 0.0
            br.set_axes(steering=cmd, throttle=0.0, brake=0.0)
            log_row(w, t_start, t, "E1", label, "step", (cmd, 0.0, 0.0), None, Safety._wear(t))
            time.sleep(1.0 / HZ)
    try:
        res.append(hold_until_still(+1.0, "lock_right"))
        res.append(hold_until_still(-1.0, "lock_left"))
        res.append(hold_until_still(+1.0, "back_right"))      # E2 both directions from the opposite lock
        # centre: drive the wheel back to 0 with the identified rate
        for _ in range(int(20 * HZ)):
            t = br.read()
            d = front_wheel_angle(t)
            if abs(d) < 0.005:
                break
            br.set_axes(steering=1.0 if d > 0 else -1.0, throttle=0.0, brake=0.0)
            time.sleep(1.0 / HZ)
        br.set_axes(steering=0.0)
        for u in (+1.0, -1.0, -1.0, +1.0):                    # E1 standstill steps (and back)
            step(u, E1_STEP_S, f"step{u:+.0f}")
        # E5: brake held at a standstill until the gearbox selects reverse
        t0 = time.monotonic()
        t_rev = None
        while time.monotonic() - t0 < 10.0:
            t = br.read()
            br.set_axes(steering=0.0, throttle=0.0, brake=1.0)
            log_row(w, t_start, t, "E5", "brake_hold", "hold", (0.0, 0.0, 1.0), None, Safety._wear(t))
            if t.gear < 0:
                t_rev = time.monotonic() - t0
                break
            time.sleep(1.0 / HZ)
        br.set_axes(steering=0.0, throttle=0.0, brake=0.0)
        res.append({"exp": "E5", "t_reverse_s": t_rev, "note": "time from brake applied to gear < 0 at v = 0"})
        t0 = time.monotonic()
        while time.monotonic() - t0 < 5.0 and br.read().gear < 0:   # released brake at rest -> neutral
            time.sleep(0.05)
        return True, "parked programme complete", res
    except RuntimeError as e:
        return False, f"abort: {e}", res
    finally:
        br.set_axes(steering=0.0, throttle=0.0, brake=0.0)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--exp", choices=("E4", "E1", "E1x", "E2E5"))
    ap.add_argument("--evaluate", default=None, help="E1x: evaluate this log offline and update e1x.json")
    ap.add_argument("--confirm-live", action="store_true", dest="live")
    ap.add_argument("--print-programme", action="store_true")
    ap.add_argument("--limit", type=float, default=V_TRUCK_MAX, help="posted limit for --print-programme (m/s)")
    ap.add_argument("--from-step", type=int, default=0, help="resume the programme at this step (E4/E1)")
    args = ap.parse_args()
    if args.evaluate:
        sys.path.insert(0, ROOT)
        from ets2bot import ident
        st_model = ident.load_steering()
        summ = os.path.splitext(args.evaluate)[0] + ".json"
        steps = json.load(open(summ, encoding="utf-8"))["programme"] if os.path.exists(summ) else \
            programme_e1x(st_model, V_TRUCK_MAX, ident.load_t_loop())
        res = evaluate_e1x(read_log_columns(args.evaluate), st_model, steps)
        for r_ in res:
            print(r_)
        cur = write_e1x(res, os.path.relpath(args.evaluate, ROOT).replace("\\", "/"))
        print("admitted:", cur["admitted"], "-> data/ident/e1x.json")
        return 0
    if args.exp is None:
        ap.error("--exp is required")
    if args.print_programme and args.exp == "E1x":
        sys.path.insert(0, ROOT)
        from ets2bot import ident
        prog = programme_e1x(ident.load_steering(), args.limit, ident.load_t_loop())
        for s_ in prog:
            print({k: (round(v_, 4) if isinstance(v_, float) else v_) for k, v_ in s_.items()})
        print(f"{len(prog)} E1x steps")
        return 0
    if args.print_programme:
        prog = programme_e4(args.limit) if args.exp == "E4" else (
            [{"kind": "doublet", "v_start": vs, "u": u, "hold": 3.0} for vs in SPEEDS for u in (1.0, -1.0)]
            if args.exp == "E1" else [{"kind": "parked"}])
        for s in prog:
            print(s)
        tot = sum(need_distance(s, s.get("v_start") or 0.0) for s in prog if "v_start" in s)
        print(f"{len(prog)} steps; lane length when run in one go ~{tot:.0f} m (resumable with --from-step)")
        return 0
    if not args.live:
        print("refusing: live experiments drive the truck. Run them attended, with "
              "--confirm-live.", file=sys.stderr)
        return 1
    sys.path.insert(0, ROOT)
    from ets2bot import ident
    from ets2bot.ets2la_mem import ETS2LA
    from ets2bot.shm import Bridge
    from ets2bot.vehicle import Vehicle
    br = Bridge()
    t = br.read()
    if not br.alive(t) or t.paused:
        print("refusing: telemetry not alive or game paused", file=sys.stderr)
        return 1
    la = ETS2LA(keep_open=True)
    if args.exp != "E2E5" and la.traffic() is None:
        print("refusing: ETS2LA traffic not available (no traffic check, no run)", file=sys.stderr)
        return 1
    st_model = ident.load_steering()
    os.makedirs(LIVE_DIR, exist_ok=True)
    stamp = _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    base = os.path.join(LIVE_DIR, f"{args.exp}_{stamp}")
    v = Vehicle(br)
    br.enabled = True
    br.axes_enabled = True
    with open(base + ".csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(LOG_COLS)
        if args.exp == "E2E5":
            ok, reason, res = run_parked(br, v, w)
            steps = []
        else:
            lim = t.nav_speed_limit if t.nav_speed_limit > 1.0 else V_TRUCK_MAX
            steps = programme_e4(lim) if args.exp == "E4" else (
                [p_ for p_ in programme_e1x(st_model, lim, ident.load_t_loop()) if not p_["infeasible"]]
                if args.exp == "E1x" else [
                    {"kind": "doublet", "v_start": vs, "u": u, "hold": 3.0} for vs in SPEEDS if vs < lim - 1.0
                    for u in (1.0, -1.0)])
            for s_ in steps[:args.from_step]:
                s_["skip"] = True
            ok, reason, res = run_on_lane(args.exp, br, v, la, steps, st_model, w)
    br.stop()
    summary = {"exp": args.exp, "ok": ok, "reason": reason, "results": res, "programme": steps,
               "log": os.path.relpath(base + ".csv", ROOT).replace("\\", "/"),
               "truck": t.truck_id.decode(errors="replace") if isinstance(t.truck_id, bytes) else str(t.truck_id),
               "cargo_mass_kg": float(t.job_cargo_mass), "steering_model_provisional": st_model.provisional,
               "date": stamp}
    with open(base + ".json", "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=1, ensure_ascii=False)
    print(("OK: " if ok else "NOT OK: ") + reason, "->", summary["log"])
    if args.exp == "E1x":
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        res_e = evaluate_e1x(read_log_columns(base + ".csv"), st_model, steps)
        write_e1x(res_e, summary["log"])
        print("E1x:", [(r_["v"], r_["abs_u"], r_["admitted"]) for r_ in res_e])
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
