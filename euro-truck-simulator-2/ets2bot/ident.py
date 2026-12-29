"""Identified plant models (docs/notes.md; docs/architecture.md §2.3.1, §5 E1-E4).

    from ets2bot import ident
    lon = ident.load_longitudinal()      # data/ident/longitudinal.json   (E4)
    st = ident.load_steering()           # data/ident/steering.json (E1, E2) + kinematic.json (E3)
    ss = ident.load_standstill()         # data/ident/standstill.json (E5 standstill threshold)
    fr = ident.load_frame()              # data/ident/frame.json (E11 maximum game frame period)
    fuel = ident.load_fuel()             # data/ident/fuel.json (E9 litres per world metre, mean / upper)
    tt = ident.load_travel_time()        # data/ident/travel_time.json (E8 sigma_T, ETA error bound)
    ofuel = ident.OnlineE9(fuel, lon)    # E9 online per job: c_W and a_acc from this job's fuel ticks
    e8 = ident.OnlineE8()                # E8 online: ETA error bound from this run's node intervals
    fmax = ident.FrameMaxTracker()       # E11 live: running max of the wall-clock frame interval
    ident.load_toggle_latency()          # E10 toggle confirmation maxima {name: s}; {} until measured
    ident.load_t_loop()                  # T_loop (s), the logged telemetry step
    st.h95_at(v), st.h1_at(v)            # E1 residual half-band and its |u| slope (u_d, e_drift)
    st.u_valid_at(v), st.u_lim_at(v)     # E1 coverage u_cov and input bound u_lim (C5, architecture.md §2.3.1 L4)
    online = ident.OnlineE3(st)          # E3 online per job: current-rig L_eff per speed band
    e1 = ident.OnlineE1(st)              # E1 online per job: e1.update(t, v, u, delta); e1.u_lim_at(v) (only lowers)
    ident.load_tractor_box(truck_id, chassis)  # E7 tractor box (data/ident/rig_dims.json); None until accepted

Every number comes from the json files written by scripts/ident/*.py; nothing here is a setting.
When a file is missing, the loader returns the provisional plant of architecture.md §7 (the old
lateral.py tables and a longitudinal map from physical constants and game defs) with
`provisional = True`; the live run must refuse provisional models.

Longitudinal (forward driving; per unit effective mass m_eff = m + m_rot):

    dv/dt = k (u_t p - (1 - u_t) e_p) / max(v, v_c) - (r0 + r2 v^2) - lam g sin(atan(grade))
            - min(k_b u_b, b_sat)

    u_t, u_b are the effective inputs: the commanded throttle / brake through a pure delay and a
    first-order lag (throttle_delay, throttle_lag, brake_delay, brake_lag). For an input held
    longer than delay + a few lags the effective input equals the command. accel() is the
    drivetrain-engaged state (k = 1); accel_shift() the state during a gear change (k = kappa).
    v is the speed magnitude; reverse is the caller's mapping (as ets2bot/sim/plant.py does).

    mass_kg is the total combination mass (truck kerb + trailer tare + cargo). None = the mass of
    the identified rig (rig snapshot: game defs + job_cargo_mass). Another mass is handled by the
    physics scaling in longitudinal.json "mass_scaling" (an assumption the logs cannot test).

Steering (rate-type semantic input u in [-1, 1], + = right; delta CCW/left +):

    d(delta)/dt = -k(|v|) u(t - delay) - c(|v|) delta,   |delta| <= max_delta

    Kinematic validity (E3, kinematic.json): a_y_valid_at(v), L_eff(v), yaw_rate(v, delta); above the top
    identified band the values are carried (architecture.md §2.3.1 L4) and flagged (*_extrapolated), with the
    intervals L_eff_interval / k_interval widened by the slope of the two highest bands. OnlineE3 is the
    same E3 estimator run online over the current job's ticks (L1), with the a_y guard of L4.

Standstill: the truck is observed stationary in a tick iff |telemetry speed| <= v_max with both pedals
released (an upper bound on the speed a truly stationary truck reports, from stationary log runs).

Frame period (E11): T_frame_max is the longest observed game frame interval; a UI key or button held
down at least that long contains a frame start (architecture.md §3.7, §4.1). frame.json is provisional until
frames with the simulation running are measured (scripts/ident/fit_frame.py).
"""
from __future__ import annotations

import dataclasses
import json
import math
import os
from typing import Any

import numpy as np

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "ident")
LON_FILE = os.path.join(DATA_DIR, "longitudinal.json")
STEER_FILE = os.path.join(DATA_DIR, "steering.json")
RIG_DIMS_FILE = os.path.join(DATA_DIR, "rig_dims.json")
KIN_FILE = os.path.join(DATA_DIR, "kinematic.json")
STAND_FILE = os.path.join(DATA_DIR, "standstill.json")
FRAME_FILE = os.path.join(DATA_DIR, "frame.json")
FUEL_FILE = os.path.join(DATA_DIR, "fuel.json")
TRAVEL_FILE = os.path.join(DATA_DIR, "travel_time.json")
E1X_FILE = os.path.join(DATA_DIR, "e1x.json")
UI_TIMING_FILE = os.path.join(os.path.dirname(DATA_DIR), "ui_timing.json")

G0 = 9.80665                      # m/s^2, standard gravity (CGPM 1901), physical constant
_NAMES = ("p", "v_c", "e_p", "r0", "r2", "kappa", "k_b", "b_sat", "lam")
_EPS_INPUT = 0.02                 # regime split used by the fit's residual tables (fit_longitudinal.py)

# ---------------------------------------------------------------------------------------------------
# Provisional plant (architecture.md §7). Used only when the identified json is missing; provisional=True.
# Steering: the tables of ets2bot/lateral.py as they were before identification (copied, not imported,
# so lateral.py may itself load this module).
_PROV_STEER = {"v_pts": [0.0, 0.5, 2.5, 6.0, 10.0, 14.0, 22.0, 30.0],
               "k_pts": [0.29, 0.288, 0.178, 0.121, 0.065, 0.057, 0.045, 0.040],
               "c_pts": [0.0, 0.0, 0.103, 0.216, 0.204, 0.239, 0.25, 0.25],
               "delay": 0.06, "max_delta": 0.65,
               "source": "ets2bot/lateral.py tables (pre-identification), SteerActuator delay"}
# Longitudinal: physics + game defs for the rig of data/ident/rig_snapshot.json (iveco.hiway, Cursor 11
# 420 hp, 39 546 kg); constants with their sources. Not fitted; band unknown (NaN).
_PROV_MASS = 39546.0              # kg: kerb 7090 + trailer 6500 + cargo 25956 (rig_snapshot.json)
_PROV_P = 309e3 / _PROV_MASS      # W/kg: engine power 309 kW (def.scs cursor11_420hp.sii)
_PROV_CAP = 1900.0 * 15.86 * 2.64 / 0.506 / _PROV_MASS   # m/s^2: torque 1900 N m x 1st gear x diff / r_wheel
_PROV_LON = {"p": _PROV_P, "v_c": _PROV_P / _PROV_CAP, "e_p": 0.0,
             "r0": 0.0065 * G0,                           # EU Reg. 1222/2009 class C truck tyre limit 6.5 kg/t
             "r2": 0.5 * 1.225 * 6.0 / _PROV_MASS,        # ISA air density x C_d A 6 m^2 (tractor-semitrailer)
             "kappa": 1.0, "k_b": G0, "b_sat": G0,         # friction bound mu <= 1 (as ets2bot/sim/scenarios.py)
             "lam": 1.0}


def _out(x, *refs):
    """Return a Python float when every input is a scalar, else the array."""
    if all(np.ndim(r) == 0 for r in refs):
        return float(np.asarray(x).reshape(-1)[0]) if np.size(x) else float("nan")
    return x


class LongitudinalModel:
    """Longitudinal plant (E4). See the module docstring for the equation."""

    def __init__(self, spec: dict, provisional: bool = False, source: str | None = None) -> None:
        self.spec = spec
        self.provisional = bool(provisional or spec.get("provisional", False))
        self.source = source
        P = spec["params"]
        self.params = {n: float(P[n]) if n in P else (1.0 if n == "lam" else float("nan")) for n in _NAMES}
        self._theta = np.array([self.params[n] for n in _NAMES])
        self.g = float(spec.get("g", G0))
        ms = spec.get("mass_scaling") or {}
        self.mass_ref_kg = ms.get("reference_mass_kg")
        lam = self.params["lam"]
        self.m_rot_kg = (float(ms["m_rot_kg"]) if ms.get("m_rot_kg") is not None else
                         (self.mass_ref_kg * (1.0 / lam - 1.0) if self.mass_ref_kg else 0.0))
        d = spec.get("delays") or {}
        self.throttle_delay = float(d.get("throttle", {}).get("delay_s", 0.0))
        self.throttle_lag = float(d.get("throttle", {}).get("lag_s", 0.0))
        self.brake_delay = float(d.get("brake", {}).get("delay_s", 0.0))
        self.brake_lag = float(d.get("brake", {}).get("lag_s", 0.0))
        self.v_min_valid = float(spec.get("v_min_valid", 0.0))
        gc = spec.get("gear_change") or {}
        self.kappa = self.params["kappa"]
        self.shift_fraction = gc.get("pi_shift")
        self.shift_duration_s = (gc.get("duration_s") or {}).get("median")
        self.gear_hunting = spec.get("gear_hunting")
        self.sigma_a = spec.get("sigma_a_m_s2")
        b = spec.get("band95") or {}
        reg = b.get("by_regime") or {}
        allh = b.get("residual_half_width", float("nan"))
        self._band = {k: float(reg[k]["half_width"]) if k in reg else float(allh) for k in ("coast", "throttle", "brake")}
        rows = (spec.get("params_draws") or {}).get("rows") or []
        self._draws = np.array(rows, float).reshape(-1, len(_NAMES)) if rows else np.zeros((0, len(_NAMES)))
        self.levels_table = (spec.get("levels") or {}).get("by_speed_m_s")
        # E4 open-loop errors per horizon (engaged model, signed predicted - measured): speed (m/s) and, rd52,
        # distance travelled (m). A horizon published with its n only (too few runs for both 2.5 % tails) is
        # not an identified horizon.
        self._se_h, self._se = self._error_table(spec.get("open_loop_speed_error_m_s"))
        self._pe_h, self._pe = self._error_table(spec.get("open_loop_position_error_m"))

    @staticmethod
    def _error_table(tab) -> tuple[np.ndarray, dict]:
        rows = (tab or {}).get("engaged") or {}
        hs = sorted((float(k.rstrip("s")), v) for k, v in rows.items() if v.get("n") and "q025" in v)
        if not hs:
            return np.zeros(0), {}
        return np.array([h for h, _ in hs]), {q: np.array([v[q] for _, v in hs]) for q in ("rms", "q025", "q975")}

    # -------------------------------------------------------------------------------- coefficients
    def _scaled(self, mass_kg, theta: np.ndarray | None = None) -> np.ndarray:
        """Coefficients for total mass `mass_kg` (rows of theta = parameter sets)."""
        th = np.atleast_2d(self._theta if theta is None else theta).astype(float).copy()
        if mass_kg is None or not self.mass_ref_kg:
            return th
        m, m_ref = float(mass_kg), float(self.mass_ref_kg)
        lam_ref = th[:, 8]
        m_rot = m_ref * (1.0 / lam_ref - 1.0)
        m_eff = m + m_rot
        f = (m_ref + m_rot) / m_eff                     # m_eff_ref / m_eff
        lam = m / m_eff
        for i in (0, 2, 4, 6):                          # p, e_p, r2, k_b: force / power per m_eff
            th[:, i] *= f
        for i in (3, 7):                                # r0, b_sat: proportional to m g
            th[:, i] *= lam / lam_ref
        th[:, 8] = lam
        return th

    def params_for(self, mass_kg=None) -> dict[str, float]:
        return dict(zip(_NAMES, self._scaled(mass_kg)[0].tolist()))

    def _core(self, th, v, ut, ub, grade, k_state):
        v = np.abs(np.asarray(v, float))
        ut = np.clip(np.asarray(ut, float), 0.0, 1.0)
        ub = np.clip(np.asarray(ub, float), 0.0, 1.0)
        gr = np.asarray(grade, float)
        p, v_c, e_p, r0, r2, kappa, k_b, b_sat, lam = (th[:, i].reshape((-1,) + (1,) * max(
            np.ndim(v), np.ndim(ut), np.ndim(ub), np.ndim(gr))) for i in range(len(_NAMES)))
        k = 1.0 if k_state == "engaged" else kappa
        drive = (ut * p - (1.0 - ut) * e_p) / np.maximum(v, v_c)
        sin_t = gr / np.sqrt(1.0 + gr * gr)
        return k * drive - (r0 + r2 * v * v) - lam * self.g * sin_t - np.minimum(k_b * ub, b_sat)

    # -------------------------------------------------------------------------------- API
    def accel(self, v, throttle, brake, mass_kg=None, grade=0.0):
        """dv/dt (m/s^2), drivetrain engaged. Scalars give a float; arrays broadcast."""
        a = self._core(self._scaled(mass_kg), v, throttle, brake, grade, "engaged")[0]
        return _out(a, v, throttle, brake, grade)

    def accel_shift(self, v, throttle, brake, mass_kg=None, grade=0.0):
        """dv/dt during a gear change (drive and engine drag scaled by kappa)."""
        a = self._core(self._scaled(mass_kg), v, throttle, brake, grade, "shift")[0]
        return _out(a, v, throttle, brake, grade)

    def a_max(self, v, mass_kg=None, grade=0.0):
        """Acceleration at full throttle, brake released (engaged)."""
        return self.accel(v, 1.0, 0.0, mass_kg, grade)

    def b_max(self, v, mass_kg=None, grade=0.0):
        """Deceleration (positive) at full brake, throttle released."""
        a = self.accel(v, 0.0, 1.0, mass_kg, grade)
        return -a if np.ndim(a) else float(-a)

    def inputs_for(self, a, v, mass_kg=None, grade=0.0) -> tuple[float, float]:
        """(throttle, brake) in [0, 1] whose engaged acceleration is `a` at (v, mass, grade); clipped at
        full throttle / full brake when `a` is outside [-b_max, a_max]. The map is linear in the throttle
        and piecewise linear (linear, then saturated) in the brake, so the inverse is exact."""
        a = float(a)
        a0 = float(self.accel(v, 0.0, 0.0, mass_kg, grade))
        if a >= a0:
            a1 = float(self.accel(v, 1.0, 0.0, mass_kg, grade))
            if a1 <= a0:
                return 0.0, 0.0
            return float(min(1.0, (a - a0) / (a1 - a0))), 0.0
        th = self._scaled(mass_kg)[0]
        k_b, b_sat = th[6], th[7]
        need = a0 - a
        if need >= b_sat or k_b <= 0.0:
            return 0.0, 1.0
        return 0.0, float(min(1.0, need / k_b))

    def band95(self, v, throttle, brake, mass_kg=None, grade=0.0):
        """Half-width (m/s^2) of the 95 % prediction interval of accel() at (v, u): the residual band of
        the input's regime (coast / throttle / brake; fit residual quantiles) combined with the parameter
        uncertainty (1.96 sd over the file-bootstrap refits). NaN for the provisional model."""
        ut = np.asarray(throttle, float)
        ub = np.asarray(brake, float)
        h0 = np.where(ub >= _EPS_INPUT, self._band["brake"],
                      np.where(ut >= _EPS_INPUT, self._band["throttle"], self._band["coast"]))
        if len(self._draws):
            A = self._core(self._scaled(mass_kg, self._draws), v, ut, ub, grade, "engaged")
            sd = np.std(A, axis=0)
        else:
            sd = 0.0
        h = np.hypot(h0, 1.96 * sd) + 0.0 * np.asarray(v, float) + 0.0 * np.asarray(grade, float)
        return _out(h, v, throttle, brake, grade)

    def sigma_v(self, horizon_s):
        """RMS open-loop speed prediction error (m/s) after `horizon_s` of logged inputs (E4 residual,
        engaged model), interpolated in the identified horizons; NaN outside them."""
        if not len(self._se_h):
            return float("nan")
        h = np.asarray(horizon_s, float)
        r = np.interp(h, self._se_h, self._se["rms"], left=np.nan, right=np.nan)
        return _out(r, horizon_s)

    def speed_error_band(self, horizon_s) -> tuple[float, float]:
        """(2.5 %, 97.5 %) quantiles of predicted - measured speed after `horizon_s` (m/s)."""
        if not len(self._se_h):
            return float("nan"), float("nan")
        return (float(np.interp(horizon_s, self._se_h, self._se["q025"], left=np.nan, right=np.nan)),
                float(np.interp(horizon_s, self._se_h, self._se["q975"], left=np.nan, right=np.nan)))

    def position_error_band(self, horizon_s) -> tuple[float, float]:
        """(2.5 %, 97.5 %) quantiles of predicted - measured distance travelled after `horizon_s` of logged
        inputs (m; E4 open-loop run of the engaged model from a measured start, as speed_error_band; rd52's
        m_s+ = -q025, m_s- = q975), linear between the identified horizons (error_horizons("position")); NaN
        outside them (the root itself is measured: the caller's 0 at horizon 0)."""
        if not len(self._pe_h):
            return float("nan"), float("nan")
        return (float(np.interp(horizon_s, self._pe_h, self._pe["q025"], left=np.nan, right=np.nan)),
                float(np.interp(horizon_s, self._pe_h, self._pe["q975"], left=np.nan, right=np.nan)))

    def error_horizons(self, which: str = "speed") -> np.ndarray:
        """The horizons (s, ascending) at which E4 identifies the open-loop error quantiles: "speed"
        (speed_error_band) or "position" (position_error_band). A copy."""
        if which not in ("speed", "position"):
            raise ValueError(f"which = {which!r}: 'speed' or 'position'")
        return (self._se_h if which == "speed" else self._pe_h).copy()

    def lagged(self, u_eff: float, u_cmd_delayed: float, dt: float, which: str = "throttle") -> float:
        """One exact step of the first-order input lag: effective input after dt, given the command
        that left the pure delay (u_cmd_delayed)."""
        tau = self.throttle_lag if which == "throttle" else self.brake_lag
        if tau <= 0.0:
            return float(u_cmd_delayed)
        return float(u_cmd_delayed + (u_eff - u_cmd_delayed) * math.exp(-dt / tau))

    def __repr__(self) -> str:
        return (f"LongitudinalModel(provisional={self.provisional}, mass_ref_kg={self.mass_ref_kg}, "
                f"params={ {k: round(v, 5) for k, v in self.params.items()} })")


class SteeringModel:
    """Steering actuator (E1, E2) plus the kinematic-model validity (E3)."""

    def __init__(self, spec: dict, kin: dict | None = None, provisional: bool = False,
                 source: str | None = None) -> None:
        self.spec = spec
        self.provisional = bool(provisional or spec.get("provisional", False))
        self.source = source
        self.v_pts = np.asarray(spec["v_pts"], float)
        self.k_pts = np.asarray(spec["k_pts"], float)
        self.c_pts = np.asarray(spec["c_pts"], float)
        self.delay = float(spec["delay"])
        self.max_delta = float(spec["max_delta"])
        self.v_max_data = spec.get("v_max_data")
        self.residual_robust_scale = (spec.get("residuals_rad_s") or {}).get("robust_scale")
        self.kinematic = kin
        kin = kin or {}
        self.kinematic_provisional = bool(kin.get("provisional", True)) if kin else True
        self.a_y_valid = kin.get("a_y_valid")
        self.sigma_ay = kin.get("sigma_ay")
        self.speed_range = kin.get("speed_range_m_s")
        rig = kin.get("rig") or spec.get("rig") or {}
        self.wheelbase_m = rig.get("wheelbase_m")
        le = kin.get("L_eff_by_speed") or []
        self._leff_v = np.array([0.5 * (r["v"][0] + r["v"][1]) for r in le], float)
        self._leff = np.array([r["L_eff_m"] for r in le], float)
        self._leff_ci = np.array([r.get("L_eff_ci95") or [np.nan, np.nan] for r in le], float).reshape(-1, 2)
        self.k_ci95 = np.asarray(spec["k_ci95"], float) if spec.get("k_ci95") is not None else None
        # between-drive spread of 1/L_eff per band, every identified rig (envelope used by OnlineE3)
        self._tau = []
        for rg in [kin] + list((kin.get("rigs") or {}).values()):
            rows = [r for r in (rg.get("L_eff_by_speed") or []) if r.get("tau_inv_L") is not None]
            if rows:
                self._tau.append((np.array([0.5 * (r["v"][0] + r["v"][1]) for r in rows], float),
                                  np.array([r["tau_inv_L"] for r in rows], float)))
        self._ayv = [(r["v"][0], r["v"][1], r["a_y_valid"]) for r in kin.get("a_y_valid_by_speed") or []]
        # E1 coverage (architecture.md §2.3.1 L4, §2.3.3): per speed band (lo, hi, h95, u_cov, h1, u_lim); the band
        # rows themselves (bins, [q2.5, q97.5]) for OnlineE1; E1x admissions (lo, hi, u_cov) and failures
        # (lo, hi, the failed bin's lower edge)
        self.coverage_bands = list((spec.get("coverage") or {}).get("bands") or [])
        self._cov = [(float(b["v"][0]), float(b["v"][1]), b.get("h95"), b.get("u_valid"), b.get("h1"),
                      b.get("u_lim")) for b in self.coverage_bands]
        self._e1x: list = []
        self._e1x_invalid: list = []

    def k(self, v):
        """rad/s per unit input at speed |v| (linear between the identified knots, constant beyond)."""
        return _out(np.interp(np.abs(np.asarray(v, float)), self.v_pts, self.k_pts), v)

    def c(self, v):
        """1/s self-centring rate at speed |v|."""
        return _out(np.interp(np.abs(np.asarray(v, float)), self.v_pts, self.c_pts), v)

    def a_y_valid_at(self, v):
        """a_y,valid in the identified speed band containing |v|. Above the top band: the top band's
        value (architecture.md §2.3.1 L4, transfer by the linear-tyre relation; `a_y_valid_extrapolated(v)`
        is then True). None without E3 bands."""
        if not self._ayv:
            return None
        av = abs(float(v))
        for lo, hi, a in self._ayv:
            if lo <= av <= hi:
                return a
        return self._ayv[-1][2] if av > self._ayv[-1][1] else None

    def _cov_index(self, av: float) -> int | None:
        """Index of the coverage band containing |v| (the last band closed; held above the top band)."""
        rows = self._cov
        if not rows:
            return None
        for i, r in enumerate(rows):
            if r[0] <= av < r[1] or (i == len(rows) - 1 and r[0] <= av <= r[1]):
                return i
        return len(rows) - 1 if av > rows[-1][1] else 0

    def _cov_band(self, av: float):
        i = self._cov_index(av)
        return None if i is None else self._cov[i]

    def h95_at(self, v):
        """95 % half-band (rad/s) of the E1 delta-rate residual of this model in the speed band containing
        |v|, held above the top band (architecture.md §2.3.3: u_d = h95/k). None without coverage."""
        if np.ndim(v):
            return np.array([self.h95_at(x) for x in np.ravel(v)], dtype=object).reshape(np.shape(v))
        r = self._cov_band(abs(float(v)))
        return None if r is None or r[2] is None else float(r[2])

    def h1_at(self, v):
        """|u| slope (rad/s per unit |u|) of the E1 delta-rate half-band at speed |v| (architecture.md §2.3.1 L4:
        enters e_drift as v^2 h1 |u| (dt_r + t_d) / L_eff).
          * In a speed band with its own h1 (steercov.h1_theil_sen: Sen's one-sided 95 % upper bound of the
            Theil-Sen slope of the bin half-bands H_b on the bin median |u|, >= 0, from >= 4 bins of >= 40
            effective samples): that h1. Held above the top band.
          * Elsewhere (fewer than 4 such bins): k(v) * max h1/k over this rig's published bands
            (`h1_over_k`); a rig with none takes the maximum over the identified rigs (steering.json
            other_rigs[*].h1_over_k_max). h1/k is the timing ratio of the noise on the k u term.
        None only when no rig has a published h1 (then actions.h1_at uses its 0.5 k bootstrap)."""
        if np.ndim(v):
            return np.array([self.h1_at(x) for x in np.ravel(v)], dtype=object).reshape(np.shape(v))
        av = abs(float(v))
        r = self._cov_band(av)
        if r is not None and r[4] is not None:
            return float(r[4])
        rho = self.h1_over_k_max()[0]
        return None if rho is None else max(0.0, rho * float(self.k(av)))

    def h1_over_k(self) -> list:
        """[(lo, hi, h1 / min k over [lo, hi])] for this rig's bands with a published h1 (`h1_over_k`)."""
        return h1_over_k(self.coverage_bands, self.v_pts, self.k_pts)

    def h1_over_k_max(self) -> tuple[float | None, str]:
        """(rho, basis) of the h1 fallback in `h1_at`: the largest h1/k of this rig's published bands
        (basis 'rig'), else the largest of the identified rigs in steering.json other_rigs (basis
        'identified rigs'), else (None, 'none')."""
        own = [x[2] for x in self.h1_over_k()]
        if own:
            return float(max(own)), "rig"
        oth = [float(o["h1_over_k_max"]) for o in (self.spec.get("other_rigs") or {}).values()
               if isinstance(o, dict) and o.get("h1_over_k_max") is not None]
        if oth:
            return float(max(oth)), "identified rigs"
        return None, "none"

    def u_lim_at(self, v) -> float:
        """Input bound |u| <= u_lim(v) (architecture.md §2.3.1 L4, C5): 1, the actuator range, unless a |u| bin above
        the coverage u_cov failed the E1 median rule (verdict 'fail': the median's interval entirely outside the
        band; 'undecided' does not count) in the logs (steering.json coverage `u_lim`, from all
        logs of the fit) or in an attended E1x (data/ident/e1x.json "invalid"); then the failed bin's lower
        edge. Held above the top band; 1 without coverage. Online, `OnlineE1.u_lim_at` can lower it further."""
        if np.ndim(v):
            return np.array([self.u_lim_at(x) for x in np.ravel(v)], float).reshape(np.shape(v))
        av = abs(float(v))
        r = self._cov_band(av)
        ul = 1.0 if r is None or r[5] is None else float(r[5])
        i = self._cov_index(av)
        for lo, hi, u_lo in self._e1x_invalid:
            if lo <= av <= hi or (i is not None and self._cov[i][0] == lo and self._cov[i][1] == hi):
                ul = min(ul, float(u_lo))
        return ul

    def u_cov_at(self, v):
        """The E1 coverage u_cov(v) (architecture.md §2.3.1 L4): = u_valid_at."""
        return self.u_valid_at(v)

    def u_valid_at(self, v):
        """E1 input coverage u_cov at |v| (architecture.md §2.3.1 L4): the upper edge of the highest logged |u| bin
        whose delta-rate residual passes the median rule (steering.json "coverage" `u_valid`, published_rule
        'median'), held above the top band, or a bin admitted above it by the attended E1x
        (data/ident/e1x.json), whichever is larger. Steps with |u| > u_cov are extrapolated (the input map
        carried linear to u_lim). None without coverage."""
        if np.ndim(v):
            return np.array([self.u_valid_at(x) for x in np.ravel(v)], dtype=object).reshape(np.shape(v))
        av = abs(float(v))
        r = self._cov_band(av)
        base = None if r is None or r[3] is None else float(r[3])
        ext = [u for lo, hi, u in self._e1x if lo <= av <= hi]
        if ext:
            return max([base or 0.0] + ext)
        return base

    def u_valid_extrapolated(self, v) -> bool:
        """True when |v| lies above the top coverage band (u_valid_at holds the top band's value)."""
        return bool(self._cov) and abs(float(v)) > self._cov[-1][1]

    def a_y_valid_extrapolated(self, v) -> bool:
        """True when |v| lies above the top identified band (a_y_valid_at transfers the top value)."""
        return bool(self._ayv) and abs(float(v)) > self._ayv[-1][1]

    def L_eff(self, v):
        """Effective wheelbase v tan(delta) / r identified per speed band (E3); the snapshot wheelbase
        when E3 is missing. Constant beyond the identified bands."""
        if not len(self._leff):
            return self.wheelbase_m
        return _out(np.interp(np.abs(np.asarray(v, float)), self._leff_v, self._leff), v)

    def L_eff_extrapolated(self, v) -> bool:
        """True above the top L_eff band centre (value held constant, interval widened; L4)."""
        return bool(len(self._leff_v)) and abs(float(v)) > self._leff_v[-1]

    def L_eff_interval(self, v):
        """95 % interval of L_eff(|v|) (kinematic.json L_eff_ci95, linear between band centres). Above the
        top band centre v_c: the top interval widened by dL = |dL_eff/dv|_top (v - v_c), the slope of the
        two highest bands (architecture.md §2.3.1 L4). (nan, nan) without E3 intervals."""
        if not len(self._leff_v) or not np.all(np.isfinite(self._leff_ci)):
            return (float("nan"), float("nan"))
        av = np.abs(np.asarray(v, float))
        lo = np.interp(av, self._leff_v, self._leff_ci[:, 0])
        hi = np.interp(av, self._leff_v, self._leff_ci[:, 1])
        if len(self._leff_v) >= 2:
            slope = abs((self._leff[-1] - self._leff[-2]) / (self._leff_v[-1] - self._leff_v[-2]))
            dL = slope * np.maximum(av - self._leff_v[-1], 0.0)
            lo, hi = np.maximum(lo - dL, 0.0), hi + dL
        return (_out(lo, v), _out(hi, v))

    def k_extrapolated(self, v) -> bool:
        """True above the top k knot (k held constant there, interval widened; L4)."""
        return abs(float(v)) > float(self.v_pts[-1])

    def k_interval(self, v):
        """95 % interval of k(|v|) (steering.json k_ci95, linear between knots). Above the top knot: the
        top interval widened by |dk/dv|_top (v - v_top) from the two highest knots (L4)."""
        if self.k_ci95 is None:
            return (float("nan"), float("nan"))
        av = np.abs(np.asarray(v, float))
        lo = np.interp(av, self.v_pts, self.k_ci95[0])
        hi = np.interp(av, self.v_pts, self.k_ci95[1])
        if len(self.v_pts) >= 2:
            slope = abs((self.k_pts[-1] - self.k_pts[-2]) / (self.v_pts[-1] - self.v_pts[-2]))
            dk = slope * np.maximum(av - self.v_pts[-1], 0.0)
            lo, hi = np.maximum(lo - dk, 0.0), hi + dk          # k >= 0: the input moves the wheel its way
        return (_out(lo, v), _out(hi, v))

    def tau_inv_L(self, v) -> float:
        """Between-drive spread of 1/L_eff at |v| (1/m): the largest over the identified rigs (each
        linear between its band centres, constant beyond). 0 without E3 values."""
        if not self._tau:
            return 0.0
        av = abs(float(v))
        return float(max(np.interp(av, c, t) for c, t in self._tau))

    def yaw_rate(self, v, delta):
        """Tractor yaw rate (rad/s) from the E3 speed-dependent gain: v tan(delta) / L_eff(|v|)."""
        L = self.L_eff(v)
        return _out(np.asarray(v, float) * np.tan(np.asarray(delta, float)) / np.asarray(L, float), v, delta)

    def __repr__(self) -> str:
        return (f"SteeringModel(provisional={self.provisional}, delay={self.delay:.4f}, max_delta={self.max_delta:.4f}, "
                f"a_y_valid={self.a_y_valid}, sigma_ay={self.sigma_ay})")


# ===================================================================================== E3 shared
# The sample definition, the L_eff estimator and the a_y residual check are used by
# scripts/ident/fit_kinematic.py (offline, per rig) and by OnlineE3 (online, per job), so the two
# estimates are the same estimator applied to the same samples (architecture.md §2.3.1 L1, L4).
LANE_W = 4.5          # m, map lane width (architecture.md §2.3.4)
TRUCK_W = 2.55        # m, vehicle width limit (architecture.md §2.3.4): e_max = (W - w) / 2
HUBER_C = 1.345       # Huber's constant: 95 % asymptotic efficiency at the normal (Huber 1981), convention


def _alpha95() -> float:
    from .contracts import ALPHA_95      # §4.1 convention
    return float(ALPHA_95)


def n_min_band() -> int:
    """Samples a 2.5-97.5 % quantile band needs: one expected sample beyond each ALPHA_95/2 tail,
    n ALPHA_95/2 >= 1, so n >= 2/ALPHA_95 = 40 (E3 a_y bins, the E1 band h95 and bin_band)."""
    return int(round(1.0 / (_alpha95() / 2.0)))


def n_min_median(alpha: float | None = None) -> int:
    """Effective samples the E1 median rule needs (architecture.md §4.1, rd7; = scripts/ident/steercov.n_min_median):
    the smallest n at which the distribution-free 1 - alpha interval of the median exists, 2 * 0.5^n <= alpha:
    ceil(log2(2/alpha)) = 6 at alpha = 0.05. A larger minimum adds no validity: the interval decides pass,
    fail or undecided (`median_rule`)."""
    a = _alpha95() if alpha is None else float(alpha)
    n = 1
    while 2.0 * 0.5 ** n > a * (1.0 + 1e-12):
        n += 1
    return n


def online_e1_test(i: int, alpha: float | None = None) -> tuple[int, float]:
    """(n_eff, level) of OnlineE1's test i = 0, 1, ... of one bin (architecture.md §2.3.1 L4, §4.1): at n_eff =
    n_0 2^i effective samples, level alpha 2^-(i+1), so a job's false-failure probability per bin is
    <= sum_i alpha 2^-(i+1) = alpha (union bound); n_0 = n_min_median(alpha/2) = ceil(log2(4/alpha)) = 7, the
    smallest count at which test 0's interval exists (test i's exists from log2(2/alpha) + i + 1 <= 7 2^i)."""
    a = _alpha95() if alpha is None else float(alpha)
    return n_min_median(a / 2.0) * 2 ** int(i), a * 2.0 ** -(int(i) + 1)


def yaw_samples(t, v, delta, heading_turns) -> dict:
    """E3 samples of one contiguous tick sequence (no gaps, no pauses), centred on ticks 1..n-2:
    r = least-squares slope of the unwrapped heading over 3 ticks (rad/s, CCW +), x = mean of
    v tan(delta) over the same ticks, v = mean speed, dmax = max |delta|. `ok` marks forward samples
    (mean and centre speed > 0) with finite values; `i` is the centre tick index."""
    t, v, d = (np.asarray(a, float) for a in (t, v, delta))
    psi = np.unwrap(np.asarray(heading_turns, float) * 2.0 * np.pi)
    n = len(t)
    if n < 3:
        z = np.zeros(0)
        return {"v": z, "x": z, "r": z, "dmax": z, "ok": np.zeros(0, bool), "i": np.zeros(0, int)}
    T = np.stack([t[:-2], t[1:-1], t[2:]], 1)
    P = np.stack([psi[:-2], psi[1:-1], psi[2:]], 1)
    Tm, Pm = T.mean(1, keepdims=True), P.mean(1, keepdims=True)
    r = ((T - Tm) * (P - Pm)).sum(1) / np.maximum(((T - Tm) ** 2).sum(1), 1e-12)
    vt = v * np.tan(d)
    x = (vt[:-2] + vt[1:-1] + vt[2:]) / 3.0
    vm = (v[:-2] + v[1:-1] + v[2:]) / 3.0
    dmax = np.maximum.reduce([np.abs(d[:-2]), np.abs(d[1:-1]), np.abs(d[2:])])
    ok = np.isfinite(r) & np.isfinite(x) & (vm > 0) & (v[1:-1] > 0)
    return {"v": vm, "x": x, "r": r, "dmax": dmax, "ok": ok, "i": np.arange(1, n - 1)}


def leff_sample_filter(v, x, dmax, L_ref: float, a_y_valid, max_delta: float) -> np.ndarray:
    """Validity filter of the L_eff fit: inside the identified model domain, i.e. |delta| <= max_delta
    (E1/E2) over the window and |a_y| = |v x / L_ref| <= a_y,valid(v) (E3, the a_y definition of
    kinematic.json). `a_y_valid`: float, or callable of v returning a float or None (None rejects)."""
    v, x, dmax = (np.atleast_1d(np.asarray(a, float)) for a in (v, x, dmax))
    if callable(a_y_valid):
        lim = np.array([np.nan if (q := a_y_valid(float(vi))) is None else float(q) for vi in v], float)
    else:
        lim = np.full(v.shape, np.nan if a_y_valid is None else float(a_y_valid))
    return (dmax <= max_delta) & np.isfinite(lim) & (np.abs(v * x / L_ref) <= lim)


def huber_inv_L(x, y, adjacent=None, b0: float | None = None, tau_b: float = 0.0,
                tol: float | None = None) -> dict | None:
    """Huber M-estimate of b = 1/L_eff in r = b x + e (no intercept; scale = MAD of the residuals,
    re-estimated each IRLS step) with a 95 % interval.

    Interval: sandwich variance of the M-estimate, var(b) = s^2 var(sum z) / (sum x^2 psi')^2 with the
    score terms z = x psi(e/s). Consecutive ticks are correlated, so var(sum z) = sum z^2 (1+rho)/(1-rho)
    with rho the lag-1 autocorrelation of z over consecutive samples (`adjacent[i]`: sample i directly
    follows sample i-1), i.e. AR(1) prewhitening of the score (Andrews & Monahan 1992). Student t with
    n_eff - 1 degrees of freedom, n_eff = n (1-rho)/(1+rho). IRLS stops when b changes by less than
    `tol` (default 1e-12 relative, i.e. converged to rounding). `tau_b`: a between-situation spread of b added in quadrature
    (OnlineE3 passes the identified between-drive spread). Returns None when n_eff < 2 or there is no
    information (all x = 0); L_lo/L_hi are NaN when the interval of b reaches 0 (L_eff unbounded)."""
    x, y = np.asarray(x, float), np.asarray(y, float)
    n = len(x)
    sxx = float(np.dot(x, x))
    if n < 3 or sxx <= 0.0:
        return None
    b = float(np.dot(x, y) / sxx) if b0 is None or not np.isfinite(b0) else float(b0)
    tiny = np.finfo(float).eps * max(float(np.max(np.abs(y))), 1e-300)
    for _ in range(200):
        e = y - b * x
        s = max(1.4826 * float(np.median(np.abs(e - np.median(e)))), tiny)
        w = np.minimum(1.0, HUBER_C / np.maximum(np.abs(e / s), 1e-300))
        den = float(np.dot(w * x, x))
        if den <= 0.0:
            return None
        b_new = float(np.dot(w * x, y) / den)
        done = abs(b_new - b) <= (tol if tol is not None else 1e-12 * max(abs(b_new), 1e-300))
        b = b_new
        if done:
            break
    e = y - b * x
    s = max(1.4826 * float(np.median(np.abs(e - np.median(e)))), tiny)
    u = e / s
    psi = np.clip(u, -HUBER_C, HUBER_C)
    A = float(np.sum(x * x * (np.abs(u) <= HUBER_C)))
    z = x * psi
    zz = float(np.dot(z, z))
    if A <= 0.0 or zz <= 0.0:
        return None
    adj = np.ones(n - 1, bool) if adjacent is None else np.asarray(adjacent, bool)[1:]
    rho = float(np.sum((z[1:] * z[:-1])[adj]) / zz)
    if not rho < 1.0:
        return None
    f = (1.0 + rho) / (1.0 - rho)
    n_eff = n / f
    if n_eff < 2.0:
        return None
    from scipy.stats import t as _t
    se_w = s * float(np.sqrt(zz * f)) / A
    se = float(np.hypot(se_w, tau_b))
    q = float(_t.ppf(1.0 - _alpha95() / 2.0, n_eff - 1.0))
    lo, hi = b - q * se, b + q * se
    out = {"b": b, "se_b": se_w, "se_total": se, "tau_b": float(tau_b), "n": int(n), "n_eff": float(n_eff),
           "rho": rho, "scale": float(s),
           "L": 1.0 / b if b > 0 else float("nan"), "L_lo": float("nan"), "L_hi": float("nan")}
    if lo > 0.0:
        out["L_lo"], out["L_hi"] = 1.0 / hi, 1.0 / lo
    return out


def e3_budget(T_loop: float, t_d: float, k_max: float) -> dict:
    """Lane error budget of architecture.md §2.3.6 for the E3 residual check (as in kinematic.json)."""
    e_max = (LANE_W - TRUCK_W) / 2.0
    dt = max(T_loop, t_d)
    return {"e_max_m": e_max, "r_cell_m": e_max / 2.0, "dt_s": dt, "t_drift_s": dt + t_d, "T_loop_s": T_loop,
            "t_d_s": t_d, "k_max": k_max, "sigma_ay_allowed_m_s2": 2.0 * (e_max - e_max / 4.0) / (dt + t_d) ** 2}


def ay_bins(v, x, r, L, budget: dict, L_eq: float | None = None):
    """E3 |a_y| bins (deciles, then 95 / 99 / 99.9 % of |a_y|) with the budget test of architecture.md §2.3.6:
    a bin is inside when it has >= n_min_band() samples and e_q + 1/2 max(|q2.5|, |q97.5|) (dt_r + t_d)^2
    + r_cell/2 < e_max. `L`: scalar or per-sample yaw-gain length (L + K v^2, or L_eff(v)); `L_eq`: the
    length in e_q (default: L). Returns (rows, a_y_valid, sigma_ay, e_ay, a_y)."""
    v, x, r = (np.asarray(a, float) for a in (v, x, r))
    Lv = np.broadcast_to(np.asarray(L, float), v.shape)
    L_eq = float(np.median(Lv)) if L_eq is None else float(L_eq)
    n_min = n_min_band()
    ay = v * x / Lv
    e = v * (r - x / Lv)
    a = np.abs(ay)
    if not len(a):
        return [], 0.0, float("nan"), e, ay
    qs = list(np.percentile(a, np.arange(10, 100, 10))) + [float(np.percentile(a, q)) for q in (95, 99, 99.9)]
    edges = [0.0]
    for q in qs + [float(a.max())]:
        if q > edges[-1] + 1e-9:
            edges.append(float(q))
    rows = []
    for lo, hi in zip(edges[:-1], edges[1:]):
        m = (a >= lo) & (a <= hi if hi == edges[-1] else a < hi)
        if not m.any():
            continue
        em = e[m]
        q = np.percentile(em, [2.5, 97.5]) if m.sum() >= n_min else [np.nan, np.nan]
        v_hi = float(np.percentile(v[m], 99))
        drift = 0.5 * max(abs(q[0]), abs(q[1])) * budget["t_drift_s"] ** 2 if m.sum() >= n_min else np.nan
        e_q = v_hi ** 2 * budget["k_max"] * budget["dt_s"] ** 3 / (6 * L_eq)
        rows.append({"abs_ay": [round(lo, 4), round(hi, 4)], "n": int(m.sum()),
                     "bias": float(np.median(em * np.sign(ay[m]))),
                     "robust_scale": float(1.4826 * np.median(np.abs(em - np.median(em)))),
                     "q025": float(q[0]), "q975": float(q[1]), "v_median": float(np.median(v[m])), "v_p99": v_hi,
                     "drift_m": drift, "e_q_m": e_q,
                     "inside_budget": bool(m.sum() >= n_min and e_q + drift + budget["r_cell_m"] / 2 < budget["e_max_m"])})
    valid_hi = 0.0
    for rw in rows:
        if not rw["inside_budget"]:
            break
        valid_hi = rw["abs_ay"][1]
    mv = a <= valid_hi
    sig = float(1.4826 * np.median(np.abs(e[mv] - np.median(e[mv])))) if mv.any() else float("nan")
    return rows, valid_hi, sig, e, ay


def median_rule(r, band_lo: float, band_hi: float, alpha: float | None = None) -> dict:
    """The E1 median rule (architecture.md §2.3.1 L4, §4.1; the same test as scripts/ident/steercov.bin_test):
    r = effective (thinned) samples. The distribution-free 1 - alpha interval of the median, [X_(j), X_(n+1-j)]
    with j the binomial(n, 1/2) alpha/2 rank, exists from n_min_median(alpha) samples. Verdict: 'pass' = the
    interval inside [band_lo, band_hi]; 'fail' = entirely outside it (P <= alpha when the true median is
    inside); 'undecided' = anything else, including too few samples. Only 'fail' lowers u_lim.
    Returns {"n", "median", "median_ci", "tested", "verdict", "inside", "failed"}."""
    from scipy.stats import binom
    a = _alpha95() if alpha is None else float(alpha)
    r = np.sort(np.asarray(r, float))
    n = int(len(r))
    out = {"n": n, "median": float(np.median(r)) if n else float("nan"), "median_ci": [float("nan")] * 2,
           "tested": False, "verdict": "undecided", "inside": False, "failed": False}
    if n >= n_min_median(a):
        j = max(int(binom.ppf(a / 2.0, n, 0.5)), 1)
        lo, hi = float(r[j - 1]), float(r[n - j])
        v = "pass" if (band_lo <= lo and hi <= band_hi) else ("fail" if (lo > band_hi or hi < band_lo) else "undecided")
        out.update(median_ci=[lo, hi], tested=True, verdict=v, inside=v == "pass", failed=v == "fail")
    return out


class OnlineE1:
    """E1 online, per job (architecture.md §2.3.1 L4 "guarded online"): the median rule on this job's delta-rate
    residuals above the coverage u_cov, which can only lower the input bound u_lim within the job.

        online = ident.OnlineE1(ident.load_steering())
        rec = online.update(t, v, u, delta)    # every tick (P6, like OnlineE3): simulation time (s), speed
                                               # (m/s), the steering input sent (drive log `cmd_steer`, in
                                               # [-1, 1]), the wheel angle (drive log `delta`, rad); the
                                               # conventions of steering.json: delta' = -k u - c delta
                                               # rec: the failure record (log it) when a bin just failed, else None
        online.u_lim_at(v)                     # min(SteeringModel.u_lim_at(v), this job's lowered bound)
        online.failures, online.status()

    Samples: the offline E1 definition (scripts/ident/fit_steering.py `assemble`), per pair of consecutive
    ticks i, i+1: rate = (delta_i+1 - delta_i)/(t_i+1 - t_i); u = the mean over [t_i - t_d, t_i+1 - t_d] of the
    sent input held between ticks (zero-order hold, t_d = steering.json delay; no sample while that
    interval starts before the segment's first tick); delta and v the pair's means, |v|; kept when
    |delta| <= max_delta. Residual r = rate - (-k(v) u - c(v) delta), the published model; the bins score
    the input-signed residual r sign(u) (a gain error g gives -g k |u| for inputs of either sign) against
    the band's `bin_band` (its 2.5-97.5 % band; steercov.input_signed, as offline and E1x).
    Bins: per speed band (the coverage bands, held above the top band), ident's |u| bins of the band whose
    lower edge is >= u_cov, plus one bin from the top logged |u| to 1 (steering.json coverage `edges`).
    Effective samples (architecture.md §4.1): only the samples whose pair index within the segment (0 at the
    segment's first tick pair, as fit_steering.assemble's `tick`) is a multiple of the band's published
    `stride` = ceil(tau_int) (steercov.geyer_tau of the band's input-signed residual) enter the bins; a band
    without a published stride has no bins. A sample with |u| > u_cov goes to its bin; test i = 0, 1, ... of
    a bin runs when the bin holds n_eff = 7 2^i of this job's samples, at level alpha 2^-(i+1)
    (`online_e1_test`: false-failure probability <= alpha per bin per job), by `median_rule` against the
    band's bin_band. Only a 'fail' (the median's interval entirely outside the band) sets the band's bound to
    the bin's lower edge for the rest of the job (only ever lowered); pass and undecided change nothing. The
    next E1 refit, whose logs include this job, makes it persistent (steering.json `u_lim`).
    Ticks: a pause, a non-increasing time or an interval above 3x the median tick interval so far ends the
    segment (as OnlineE3); a repeated timestamp is ignored. A new rig (`rig` argument or set_rig) resets."""

    def __init__(self, steer=None, *, max_delta: float | None = None, keep_samples: bool = False) -> None:
        steer = steer if steer is not None else load_steering()
        self.steer = steer
        self.t_d = float(steer.delay)
        self.max_delta = float(max_delta if max_delta is not None else steer.max_delta)
        self.n_min = online_e1_test(0)[0]
        self.keep_samples = bool(keep_samples)
        self._bands = []
        for b in steer.coverage_bands:
            e = {"v": (float(b["v"][0]), float(b["v"][1])), "bins": [], "u_cov": None, "q": None,
                 "stride": int(b["stride"]) if b.get("stride") else None}
            if (b.get("q025") is not None and b.get("u_valid") is not None and b.get("edges")
                    and e["stride"] is not None):
                edges = [float(x) for x in b["edges"]]
                u_cov = float(b["u_valid"])
                bins = [(lo, hi) for lo, hi in zip(edges[:-1], edges[1:]) if lo >= u_cov - 1e-12]
                if edges[-1] < 1.0:
                    bins.append((edges[-1], 1.0))
                bb = b.get("bin_band") or [b["q025"], b["q975"]]
                e.update(bins=bins, u_cov=u_cov, q=(float(bb[0]), float(bb[1])), top=edges[-1],
                         r=[[] for _ in bins], i=[0 for _ in bins], last=[None for _ in bins])
            self._bands.append(e)
        self.reset_job()
        self.rig = None

    def reset_job(self) -> None:
        self._hist: list = []                 # (t, u) of the segment, the last second
        self._prev = None                     # (t, v, delta) of the previous tick
        self._t0 = None                       # the segment's first tick
        self._pair = -1                       # pair index within the segment (fit_steering.assemble `tick`)
        self._dts = np.zeros(64)
        self._n_dt = 0
        self._med_dt = float("nan")
        self._med_at = 0
        for e in self._bands:
            if e["bins"]:
                e["r"] = [[] for _ in e["bins"]]
                e["i"] = [0 for _ in e["bins"]]
                e["last"] = [None for _ in e["bins"]]
        self._lowered: dict = {}              # band index -> lowered u_lim
        self.failures: list = []
        self.samples: list = []               # (t_i, t_i+1, v, u, delta, rate, r, pair) when keep_samples

    def reset(self) -> None:
        self.reset_job()

    def set_rig(self, rig) -> None:
        if rig != self.rig:
            self.reset()
            self.rig = rig

    def _break(self) -> None:
        self._hist, self._prev, self._t0, self._pair = [], None, None, -1

    def _held_mean(self, a: float, b: float) -> float:
        H = self._hist
        tot = 0.0
        for j, (tj, uj) in enumerate(H):
            e = H[j + 1][0] if j + 1 < len(H) else math.inf
            lo, hi = max(a, tj), min(b, e)
            if hi > lo:
                tot += uj * (hi - lo)
        return tot / (b - a)

    def update(self, t: float, v: float, u: float, delta: float, paused: bool = False, rig=None) -> dict | None:
        """Feed one tick. Returns the failure record when a bin failed at this tick, else None."""
        if rig is not None:
            self.set_rig(rig)
        if paused:
            self._break()
            return None
        t, v, u, delta = float(t), float(v), float(u), float(delta)
        rec = None
        if self._prev is not None:
            tp, vp, dp = self._prev
            dt = t - tp
            if dt == 0.0:
                return None                                         # the same telemetry frame again
            if dt < 0.0:
                self._break()
            else:
                if self._n_dt == len(self._dts):
                    self._dts = np.resize(self._dts, 2 * len(self._dts))
                self._dts[self._n_dt] = dt
                self._n_dt += 1
                if self._n_dt >= 2 * self._med_at or self._n_dt <= 8:
                    self._med_dt = float(np.median(self._dts[:self._n_dt]))
                    self._med_at = self._n_dt
                if dt > 3.0 * self._med_dt:
                    self._break()
                else:
                    self._pair += 1
                    rec = self._sample(tp, t, vp, v, dp, delta)
        if self._t0 is None:
            self._t0 = t
        self._hist.append((t, u))
        while len(self._hist) > 2 and self._hist[1][0] < t - self.t_d - 1.0:
            self._hist.pop(0)
        self._prev = (t, v, delta)
        return rec

    def _sample(self, tp, t, vp, v, dp, d) -> dict | None:
        a, b = tp - self.t_d, t - self.t_d
        if a < self._t0 - 1e-12:
            return None
        rate = (d - dp) / (t - tp)
        um = self._held_mean(a, b)
        dm = 0.5 * (d + dp)
        vm = abs(0.5 * (v + vp))
        if not (math.isfinite(rate) and math.isfinite(um)) or abs(dm) > self.max_delta:
            return None
        r = rate - (-float(self.steer.k(vm)) * um - float(self.steer.c(vm)) * dm)
        if self.keep_samples:
            self.samples.append((tp, t, vm, um, dm, rate, r, self._pair))
        bi = self.steer._cov_index(vm)
        if bi is None:
            return None
        e = self._bands[bi]
        au = abs(um)
        if not e["bins"] or au <= e["u_cov"]:
            return None
        k = None
        for j, (lo, hi) in enumerate(e["bins"]):
            last_logged = hi == e["top"]
            if lo <= au < hi or (last_logged and au == hi) or (hi == 1.0 and au >= hi):
                k = j
                break
        if k is None or self._pair % e["stride"]:
            return None
        e["r"][k].append(r if um >= 0.0 else -r)
        n = len(e["r"][k])
        n_i, a_i = online_e1_test(e["i"][k])
        if n != n_i:
            return None
        e["i"][k] += 1
        mr = median_rule(e["r"][k], e["q"][0], e["q"][1], alpha=a_i)
        e["last"][k] = (n, a_i, mr["verdict"])
        if not mr["failed"]:
            return None
        lo = e["bins"][k][0]
        prev = self._lowered.get(bi, 1.0)
        self._lowered[bi] = min(prev, lo)
        rec = {"event": "e1.u_lim", "t": t, "v_band": list(e["v"]), "abs_u": list(e["bins"][k]), "n": n,
               "test": e["i"][k] - 1, "alpha": a_i, "stride": e["stride"], "verdict": mr["verdict"],
               "median": mr["median"], "median_ci": mr["median_ci"], "band": list(e["q"]),
               "u_lim": self._lowered[bi]}
        self.failures.append(rec)
        return rec

    def u_lim_at(self, v) -> float:
        """min(SteeringModel.u_lim_at(v), the bound this job's failures set in the band of |v|)."""
        if np.ndim(v):
            return np.array([self.u_lim_at(x) for x in np.ravel(v)], float).reshape(np.shape(v))
        av = abs(float(v))
        base = float(self.steer.u_lim_at(av))
        bi = self.steer._cov_index(av)
        return min(base, self._lowered.get(bi, 1.0)) if bi is not None else base

    def status(self) -> list:
        """Per band: the bins above u_cov with this job's effective sample counts, the next test's n_eff and
        the last test (n_eff, level, verdict), the stride and the bound."""
        out = []
        for i, e in enumerate(self._bands):
            out.append({"v": list(e["v"]), "u_cov": e["u_cov"], "stride": e["stride"],
                        "bins": [{"abs_u": list(bb), "n": len(rr), "next_test_n": online_e1_test(ii)[0], "last_test": la}
                                 for bb, rr, ii, la in zip(e["bins"], e.get("r") or [], e.get("i") or [],
                                                           e.get("last") or [])],
                        "u_lim": self._lowered.get(i, 1.0)})
        return out

    def __repr__(self) -> str:
        return f"OnlineE1(failures={len(self.failures)}, lowered={self._lowered})"


class OnlineE3:
    """E3 online, per job (architecture.md §2.3.1 L1 and L4): the current rig's L_eff per speed band and the
    a_y residual check of new speed bands, from this job's own ticks.

        online = ident.OnlineE3(ident.load_steering())
        online.update(t, v, delta, heading)      # every tick: simulation time (s), speed (m/s),
                                                 # bicycle-equivalent wheel angle (rad, CCW +), heading (turns)
        online.estimate(v_lo, v_hi)              # (L_eff, lo95, hi95); nan while not determined
        online.a_y_valid_measured(v_lo, v_hi)    # a_y,valid if a bin of the band fails the budget, else None

    The samples (`yaw_samples`), the validity filter (`leff_sample_filter`) and the estimator
    (`huber_inv_L`) are the ones scripts/ident/fit_kinematic.py uses offline: online and offline values
    are the same estimator on the same sample definition. Why this estimator and interval:
      * Huber M-estimate, not least squares: the yaw-rate residuals have heavy tails (contacts, kerbs,
        heading jumps), and the offline fit is Huber; RLS with Gaussian errors lets single ticks move
        the estimate.
      * The job's samples are kept (three floats per accepted tick) and the M-estimate is recomputed
        exactly, warm-started, when a band has new samples. A recursive approximation would be a
        different estimator from the offline fit; the exact refit costs O(n) and is cached per band.
      * The interval is the M-estimator's sandwich variance with AR(1) prewhitening of the score
        (`huber_inv_L`). Within one job there are no independent files to bootstrap, and 30 Hz ticks
        are correlated, so an i.i.d. variance would be too narrow. kinematic.json
        "online_interval_check" reports the empirical coverage when each logged job is one online run.
      * One job's ticks cover few situations, and L_eff differs between situations of the same rig
        (yard manoeuvres, laybys, roads). The interval therefore adds, in quadrature, the identified
        between-drive spread of 1/L_eff (`SteeringModel.tau_inv_L`, the largest over the identified
        rigs). Leave-one-out over the logged drives, the job-internal interval alone contained the
        other drives' median in about half of the cases; with the spread added, in about 4 of 5
        (kinematic.json "online_interval_check"). It is still narrower than a calibrated 95 % interval;
        the remaining between-situation deviations are heavy-tailed (docs/notes.md).
    Tick handling: a pause (`paused=True`) or a non-increasing timestamp, or an interval above 3x the
    median tick interval so far, breaks the tick sequence (the offline split rule); a repeated
    timestamp (same telemetry frame) is ignored. A new rig (`rig` argument of update(), or
    set_rig()) resets the estimator; reset() does it unconditionally."""

    def __init__(self, steer=None, *, a_y_valid=None, L_ref: float | None = None,
                 max_delta: float | None = None) -> None:
        steer = steer if steer is not None else load_steering()
        self.steer = steer
        L_ref = L_ref if L_ref is not None else steer.wheelbase_m
        if L_ref is None:
            raise ValueError("OnlineE3 needs the geometric wheelbase (kinematic.json rig) or L_ref")
        self.L_ref = float(L_ref)
        self.max_delta = float(max_delta if max_delta is not None else steer.max_delta)
        self.a_y_valid = a_y_valid if a_y_valid is not None else steer.a_y_valid_at
        self.t_d = float(steer.delay)
        self.k_max = float(np.max(steer.k_pts))
        self._win: list = []                                       # (t, v, delta, psi) of the last 3 ticks
        self._dts = np.zeros(64)
        self._n_dt = 0
        self._med_dt = float("nan")
        self._med_at = 0
        self._cap = 1024
        self._buf = np.zeros((self._cap, 3))                       # v, x, r
        self._run = np.zeros(self._cap, np.int64)
        self._n = 0
        self._run_id = 0
        self._cache: dict = {}
        self._latched: dict = {}                                   # band -> tightened a_y,valid (L4 guard)
        self._bidx: dict = {}                                      # band -> (samples scanned, indices)
        self.rig = None

    def reset(self) -> None:
        """Forget every sample (a new rig: L_eff and the a_y check belong to one rig)."""
        rig = self.rig
        self.__init__(self.steer, a_y_valid=self.a_y_valid, L_ref=self.L_ref, max_delta=self.max_delta)
        self.rig = rig

    def set_rig(self, rig) -> None:
        """Declare the current rig (any hashable key, e.g. (truck id, trailer id, cargo mass)); a change resets."""
        if rig != self.rig:
            self.reset()
            self.rig = rig

    def _break(self) -> None:
        self._win = []
        self._run_id += 1

    def update(self, t: float, v: float, delta: float, heading: float, paused: bool = False, rig=None) -> bool:
        """Feed one tick. Returns True when it completed a sample that passed the validity filter."""
        if rig is not None:
            self.set_rig(rig)
        if paused:
            self._break()
            return False
        t, v, delta = float(t), float(v), float(delta)
        psi = float(heading) * 2.0 * math.pi
        if self._win:
            dt = t - self._win[-1][0]
            if dt == 0.0:
                return False                                       # the same telemetry frame again
            if dt < 0.0:
                self._break()
            else:
                if self._n_dt == len(self._dts):
                    self._dts = np.resize(self._dts, 2 * len(self._dts))
                self._dts[self._n_dt] = dt
                self._n_dt += 1
                if self._n_dt >= 2 * self._med_at or self._n_dt <= 8:   # refreshed as the count doubles
                    self._med_dt = float(np.median(self._dts[:self._n_dt]))
                    self._med_at = self._n_dt
                if dt > 3.0 * self._med_dt:
                    self._break()
            if self._win:
                p0 = self._win[-1][3]
                psi += 2.0 * math.pi * round((p0 - psi) / (2.0 * math.pi))
        self._win.append((t, v, delta, psi))
        if len(self._win) > 3:
            self._win.pop(0)
        if len(self._win) < 3:
            return False
        w = np.array(self._win)
        smp = yaw_samples(w[:, 0], w[:, 1], w[:, 2], w[:, 3] / (2.0 * math.pi))
        ok = bool(smp["ok"][0]) and bool(leff_sample_filter(smp["v"], smp["x"], smp["dmax"], self.L_ref,
                                                            self.a_y_valid, self.max_delta)[0])
        if not ok:
            self._run_id += 1                                      # the next accepted sample is not adjacent
            return False
        if self._n == self._cap:
            self._cap *= 2
            self._buf = np.resize(self._buf, (self._cap, 3))
            self._run = np.resize(self._run, self._cap)
        self._buf[self._n] = (smp["v"][0], smp["x"][0], smp["r"][0])
        self._run[self._n] = self._run_id
        self._n += 1
        return True

    @property
    def T_loop(self) -> float:
        """Median tick interval so far (s)."""
        return float(np.median(self._dts[:self._n_dt])) if self._n_dt else float("nan")

    def samples(self) -> dict:
        """Accepted samples so far: v, x = v tan(delta), r (measured yaw rate), run id."""
        return {"v": self._buf[:self._n, 0].copy(), "x": self._buf[:self._n, 1].copy(),
                "r": self._buf[:self._n, 2].copy(), "run": self._run[:self._n].copy()}

    def _band(self, v_lo: float, v_hi: float):
        """Indices of the band's samples and their adjacency, extended incrementally per band."""
        key = (float(v_lo), float(v_hi))
        n0, idx = self._bidx.get(key, (0, np.zeros(0, np.int64)))
        if n0 < self._n:
            vv = self._buf[n0:self._n, 0]
            new = np.flatnonzero((vv >= v_lo) & (vv <= v_hi)) + n0
            idx = np.concatenate([idx, new]) if len(new) else idx
            self._bidx[key] = (self._n, idx)
        run = self._run[idx]
        adjacent = np.zeros(len(idx), bool)
        adjacent[1:] = (np.diff(idx) == 1) & (run[1:] == run[:-1])
        return idx, adjacent

    def n_samples(self, v_lo: float = 0.0, v_hi: float = math.inf) -> int:
        return int(len(self._band(v_lo, v_hi)[0]))

    def fit(self, v_lo: float, v_hi: float) -> dict | None:
        """The full `huber_inv_L` result for one speed band (cached until the band gets new samples).
        A refit starts from the previous estimate and stops when b moves by less than 1e-3 of its
        previous standard error (far below the estimate's resolution); a first fit converges fully."""
        key = (float(v_lo), float(v_hi))
        hit = self._cache.get(key)
        if hit is not None and hit[2] == self._n:
            return hit[1]
        idx, adjacent = self._band(*key)
        if hit is not None and hit[0] == len(idx):
            self._cache[key] = (hit[0], hit[1], self._n)
            return hit[1]
        prev = hit[1] if hit is not None else None
        b0 = prev["b"] if prev is not None else None
        tol = 1e-3 * prev["se_b"] if prev is not None else None
        tau = self.steer.tau_inv_L(0.5 * (key[0] + key[1])) if hasattr(self.steer, "tau_inv_L") else 0.0
        res = (huber_inv_L(self._buf[idx, 1], self._buf[idx, 2], adjacent, b0=b0, tau_b=tau, tol=tol)
               if len(idx) else None)
        self._cache[key] = (len(idx), res, self._n)
        return res

    def estimate(self, v_lo: float, v_hi: float) -> tuple[float, float, float]:
        """(L_eff, lo95, hi95) for the speed band [v_lo, v_hi] (m/s). (nan, nan, nan) while the band has no
        usable samples (none yet, n_eff < 2, or no positive yaw gain); (L_eff, nan, nan) while the 95 %
        interval of 1/L_eff still reaches 0 (L_eff unbounded)."""
        nan = float("nan")
        res = self.fit(v_lo, v_hi)
        if res is None or not np.isfinite(res["L"]):
            return (nan, nan, nan)
        return (float(res["L"]), float(res["L_lo"]), float(res["L_hi"]))

    def a_y_valid_measured(self, v_lo: float, v_hi: float, L_eff=None) -> float | None:
        """architecture.md §2.3.1 L4 guard: score the band's residuals e_ay = v (r - x / L) in the E3 |a_y| bins
        (`ay_bins`, budget of §2.3.6 with this job's T_loop). Returns the measured a_y,valid (lower edge
        of the first bin whose 95 % band fails the budget) when such a bin exists, else None (the
        transferred value stands). `L_eff`: yaw-gain length, float or callable of v (default: the
        geometric L_ref, the a_y definition of kinematic.json)."""
        idx, _ = self._band(v_lo, v_hi)
        if not len(idx):
            return None
        v, x, r = self._buf[idx, 0], self._buf[idx, 1], self._buf[idx, 2]
        L = self.L_ref if L_eff is None else (np.asarray(L_eff(v), float) if callable(L_eff) else float(L_eff))
        rows = ay_bins(v, x, r, L, e3_budget(self.T_loop, self.t_d, self.k_max), L_eq=self.L_ref)[0]
        n_min = n_min_band()
        lo_edge = 0.0
        for rw in rows:
            if rw["n"] >= n_min and not rw["inside_budget"]:
                return lo_edge
            lo_edge = rw["abs_ay"][1]
        return None

    def a_y_valid_guard(self, v_lo: float, v_hi: float, transferred: float, L_eff=None) -> float:
        """The C5 bound for the band under the L4 guard: the transferred (or identified) value, replaced for
        the rest of the job (until reset) by the measured a_y,valid once a bin of this job's samples fails
        the budget. It can only tighten: min(transferred, latched measured value)."""
        key = (float(v_lo), float(v_hi))
        m = self.a_y_valid_measured(v_lo, v_hi, L_eff)
        if m is not None:
            self._latched[key] = min(m, self._latched.get(key, math.inf))
        return float(min(float(transferred), self._latched.get(key, math.inf)))

    def __repr__(self) -> str:
        return f"OnlineE3(samples={self._n}, T_loop={self.T_loop:.4f}, L_ref={self.L_ref})"


class StandstillModel:
    """Standstill observation (architecture.md §2.3.3 PARK_HOLD, §5 E5): |speed| <= v_max, pedals released."""

    def __init__(self, spec: dict, provisional: bool = False, source: str | None = None) -> None:
        self.spec = spec
        self.provisional = bool(provisional or spec.get("provisional", False))
        self.source = source
        self.v_max = float(spec["v_max"])                  # m/s
        self.n_samples = spec.get("n_samples")
        self.n_runs = spec.get("n_runs")
        self.pedal_settle_s = spec.get("pedal_settle_s")   # pedals released at least this long (fit rule)

    def is_standstill(self, v):
        """|v| <= v_max (scalar -> bool, array -> bool array). Valid with the pedals released."""
        r = np.abs(np.asarray(v, float)) <= self.v_max
        return bool(r) if r.ndim == 0 else r

    def __repr__(self) -> str:
        return (f"StandstillModel(provisional={self.provisional}, v_max={self.v_max:.4g}, "
                f"n_samples={self.n_samples}, n_runs={self.n_runs})")


def frame_periods(frame, render_time_us) -> dict:
    """Game frame periods (s) from telemetry rows (E11, architecture.md §4.1): the `render_time_us` step between
    rows whose `frame` counter differs by exactly 1 (one frame_start to the next). Rows that skip frames
    give the sum of several periods, not one, and are counted, not used; a non-positive step (the SDK's
    timer restart) is counted, not used. Repeated rows (same frame) are dropped first."""
    f = np.asarray(frame, np.int64)
    r = np.asarray(render_time_us, np.int64)
    if len(f) == 0:
        return {"period_s": np.zeros(0), "n_skipped": 0, "n_nonpositive": 0, "index": np.zeros(0, np.int64)}
    keep = np.r_[True, np.diff(f) != 0]
    f, r, pos = f[keep], r[keep], np.flatnonzero(keep)
    df, dr = np.diff(f), np.diff(r)
    one = df == 1
    good = one & (dr > 0)
    return {"period_s": dr[good] * 1e-6, "n_skipped": int(np.sum(df > 1)), "n_nonpositive": int(np.sum(one & (dr <= 0))),
            "index": pos[1:][good]}


class FrameModel:
    """Maximum game frame period T_frame,max (architecture.md §3.7, §4.1 UI down time; §5 E11).

    A UI key or button held down for at least T_frame_max contains a frame start, so the game samples it.
    `ui_timing_record()` gives the value in the `ui_timing` knowledge schema (key "frame", field max_s)."""

    def __init__(self, spec: dict, provisional: bool = False, source: str | None = None) -> None:
        self.spec = spec
        self.provisional = bool(provisional or spec.get("provisional", False))
        self.source = source
        v = spec.get("T_frame_max_s")
        self.T_frame_max = None if v is None else float(v)          # s; None = not measured
        self.n_frames = spec.get("n_frames")
        self.covers = spec.get("covers")

    def ui_timing_record(self) -> dict | None:
        """{"max_s", "n", "unit", "what", "how", "resolution_s"} for ui_timing["frame"]; None if not measured."""
        if self.T_frame_max is None:
            return None
        return {"max_s": self.T_frame_max, "n": self.n_frames, "unit": "s", "single_step": True,
                "what": "maximum game frame interval (render_time_us step and wall-clock bound, E11)",
                "how": self.spec.get("rule"), "resolution_s": 1e-6, "provisional": self.provisional,
                "source": self.source}

    def __repr__(self) -> str:
        return f"FrameModel(provisional={self.provisional}, T_frame_max={self.T_frame_max}, n_frames={self.n_frames})"


class FuelModel:
    """Fuel consumption (architecture.md §2.7, §5 E9) in litres per WORLD metre of path (map / pose metres).

    The game burns fuel per game unit (game time = real time x local_scale; game km = world km x
    local_scale), so a world metre costs local_scale times more where the scale is larger: pass the
    place's telemetry local_scale when known; None uses the identified default (upper: the largest scale
    of the fitted drives, mean: their median). Vectorised over v (m/s), cargo_kg (kg) and grade (rise/run):
        mean  = s * c_mean * m_eff * (max(0, r0(m) + r2(m) v^2 + lam(m) g sin(atan grade)) + a_acc_mean)
        upper = s * c_up   * m_eff * (max(0, r0_up(m) + r2_up(m) v^2 + lam_up(m) g sin(atan grade)) + a_acc_up)
    with m = tare + cargo_kg, m_eff = m + m_rot and the longitudinal mass scaling; c is fuel per engine work
    at the wheels (per unit scale), a_acc the acceleration work of the logged driving (fuel.json)."""

    def __init__(self, spec: dict, provisional: bool = False, source: str | None = None) -> None:
        self.spec = spec
        self.provisional = bool(provisional or spec.get("provisional", False))
        self.source = source
        self.c_mean = float(spec["c_mean_l_per_J"])
        self.c_up = float(spec["c_upper_l_per_J"])
        r, m = spec["resistance"], spec["mass"]
        self._r = r
        self._m = m
        self.a_acc_mean = float(spec["a_acc_mean_m_s2"])
        self.a_acc_up = float(spec["a_acc_upper_m_s2"])
        self.scale_upper = float(spec["scale_default"]["upper"])
        self.scale_mean = float(spec["scale_default"]["mean"])

    def _work_per_m(self, v, cargo_kg, grade, up: bool):
        r, ms = self._r, self._m
        m = ms["tare_kg"] + np.asarray(cargo_kg, float)
        m_rot = ms["m_rot_kg"]
        m_eff = m + m_rot
        m_eff_ref = ms["reference_mass_kg"] + m_rot
        lam = m / m_eff
        r0 = (r["r0_up"] if up else r["r0"]) * lam / ms["lam_ref"]
        r2 = (r["r2_up"] if up else r["r2"]) * m_eff_ref / m_eff
        lam_g = (r["lam_up"] if up else r["lam"]) * lam / ms["lam_ref"]
        v = np.abs(np.asarray(v, float))
        gr = np.asarray(grade, float)
        sin_t = gr / np.sqrt(1.0 + gr * gr)
        acc = self.a_acc_up if up else self.a_acc_mean
        return m_eff * (np.maximum(0.0, r0 + r2 * v * v + lam_g * r["g"] * sin_t) + acc)  # J per metre

    def mean(self, v, cargo_kg, grade, local_scale=None):
        s = self.scale_mean if local_scale is None else np.asarray(local_scale, float)
        return _out(s * self.c_mean * self._work_per_m(v, cargo_kg, grade, False), v)

    def upper(self, v, cargo_kg, grade, local_scale=None):
        s = self.scale_upper if local_scale is None else np.asarray(local_scale, float)
        return _out(s * self.c_up * self._work_per_m(v, cargo_kg, grade, True), v)

    def __repr__(self) -> str:
        return f"FuelModel(provisional={self.provisional}, c_mean={self.c_mean:.3e}, c_up={self.c_up:.3e})"


class TravelTimeModel:
    """Travel-time prediction error (architecture.md §2.4.4, §2.7, §5 E8). `sigma_T` (s): the resolution at which
    two predicted times are distinguishable; `bound(T_pred_s)`: upper bound (s) of actual - predicted."""

    def __init__(self, spec: dict, provisional: bool = False, source: str | None = None) -> None:
        self.spec = spec
        self.provisional = bool(provisional or spec.get("provisional", False))
        self.source = source
        self.sigma_T = float(spec["sigma_T_s"])
        self.rel_error_upper = float(spec["rel_error_upper"])
        self.transferred = bool(spec.get("transferred", False))

    def bound(self, T_pred_s: float) -> float:
        return max(0.0, self.rel_error_upper) * float(T_pred_s)

    def __repr__(self) -> str:
        return (f"TravelTimeModel(provisional={self.provisional}, sigma_T={self.sigma_T:.3g}, "
                f"rel_error_upper={self.rel_error_upper:.3g}, transferred={self.transferred})")


def ratio_estimate(y, x, adjacent=None) -> dict | None:
    """R = sum y / sum x (the least-squares ratio estimator) with a 95 % interval: sandwich variance
    var(R) = var(sum z) / (sum x)^2 with z = y - R x, var(sum z) = sum z^2 (1+rho)/(1-rho), rho the lag-1
    autocorrelation of z over consecutive samples (`adjacent[i]`: sample i follows sample i-1), Student t
    quantile q with n_eff - 1 dof, n_eff = n (1-rho)/(1+rho): the interval rule of `huber_inv_L`. Returns
    {"R", "lo", "hi", "se", "q", "n", "n_eff", "rho"}; None when n < 3, sum x <= 0, rho >= 1 or n_eff < 2."""
    x, y = np.asarray(x, float), np.asarray(y, float)
    n = len(x)
    sx = float(np.sum(x))
    if n < 3 or not sx > 0.0:
        return None
    R = float(np.sum(y)) / sx
    z = y - R * x
    zz = float(np.dot(z, z))
    from scipy.stats import t as _t
    if zz == 0.0:
        return {"R": R, "lo": R, "hi": R, "se": 0.0, "q": float(_t.ppf(1.0 - _alpha95() / 2.0, n - 1.0)),
                "n": n, "n_eff": float(n), "rho": 0.0}
    adj = np.ones(n - 1, bool) if adjacent is None else np.asarray(adjacent, bool)[1:]
    rho = float(np.sum((z[1:] * z[:-1])[adj]) / zz)
    if not rho < 1.0:
        return None
    f = (1.0 + rho) / (1.0 - rho)
    n_eff = n / f
    if n_eff < 2.0:
        return None
    se = float(np.sqrt(zz * f)) / sx
    q = float(_t.ppf(1.0 - _alpha95() / 2.0, n_eff - 1.0))
    return {"R": R, "lo": R - q * se, "hi": R + q * se, "se": se, "q": q, "n": n, "n_eff": float(n_eff),
            "rho": rho}


class _RatioAcc:
    """`ratio_estimate` from running sums (O(1) memory per job): z = y - R x expands to sums of y^2, xy,
    x^2 and their lag-1 products over adjacent samples, so the estimate equals ratio_estimate's on the same
    samples (to the rounding of the expansion)."""
    __slots__ = ("n", "sy", "sx", "syy", "sxy", "sxx", "ayy", "ayx", "axx", "prev")

    def __init__(self) -> None:
        self.n = 0
        self.sy = self.sx = self.syy = self.sxy = self.sxx = self.ayy = self.ayx = self.axx = 0.0
        self.prev = None

    def add(self, y: float, x: float, adjacent: bool) -> None:
        if adjacent and self.prev is not None:
            py, px = self.prev
            self.ayy += y * py
            self.ayx += y * px + x * py
            self.axx += x * px
        self.n += 1
        self.sy += y
        self.sx += x
        self.syy += y * y
        self.sxy += x * y
        self.sxx += x * x
        self.prev = (y, x)

    def estimate(self) -> dict | None:
        n = self.n
        if n < 3 or not self.sx > 0.0:
            return None
        R = self.sy / self.sx
        zz = self.syy - 2.0 * R * self.sxy + R * R * self.sxx
        from scipy.stats import t as _t
        # rounding bound of the expansion: below it z is 0 to the precision of the sums
        if zz <= 8.0 * np.finfo(float).eps * (self.syy + 2.0 * abs(R * self.sxy) + R * R * self.sxx):
            return {"R": R, "lo": R, "hi": R, "se": 0.0, "q": float(_t.ppf(1.0 - _alpha95() / 2.0, n - 1.0)),
                    "n": n, "n_eff": float(n), "rho": 0.0}
        rho = (self.ayy - R * self.ayx + R * R * self.axx) / zz
        if not rho < 1.0:
            return None
        f = (1.0 + rho) / (1.0 - rho)
        n_eff = n / f
        if n_eff < 2.0:
            return None
        se = math.sqrt(zz * f) / self.sx
        q = float(_t.ppf(1.0 - _alpha95() / 2.0, n_eff - 1.0))
        return {"R": R, "lo": R - q * se, "hi": R + q * se, "se": se, "q": q, "n": n, "n_eff": float(n_eff),
                "rho": rho}


class OnlineE9:
    """E9 online, per job: the fuel coefficient c_W and the acceleration work a_acc of FuelModel from this
    job's own ticks (the pattern of OnlineE3), and a FuelModel-compatible upper / mean that use them.

        ofuel = ident.OnlineE9(ident.load_fuel(), ident.load_longitudinal())
        ofuel.update(t, v, throttle, grade, fuel, local_scale, x, z, cargo_kg=..., rig=...)  # every tick
        ofuel.upper(v, cargo_kg, grade, local_scale=None, horizon_m=None)  # L per world m (FuelModel protocol)
        ofuel.mean(v, cargo_kg, grade, local_scale=None)
        ofuel.c_W(), ofuel.a_acc()        # this job's estimates {"R", "lo", "hi", "se", "q", "n_eff", ...} or None
        ofuel.c_upper(), ofuel.a_acc_upper(), ofuel.distance_m

    Tick inputs, all from the drive log row (drivelog.COLUMNS): t simulation time (s), v `speed` (m/s),
    throttle `cmd_thr` (the command; the identified pedal delay and lag are applied here, as in the
    longitudinal fit), grade rise/run along travel (tan of the chassis pitch, or the map grade), fuel `fuel`
    (L; None/NaN = no reading), local_scale `local_scale`, x/z world position (m), paused `paused`, cargo_kg
    `cargo_mass`.
      * engine power P+ = m_eff max(0, u_t p - (1 - u_t) e_p) v / max(v, v_c) and steady-state power
        P_ss = m_eff max(0, r0 + r2 v^2 + lam g sin(atan grade)) v (identified longitudinal model at the
        cargo mass): the definitions of scripts/ident/fit_fuel.py. A replay of a logged drive reproduces
        its offline engine work, steady-state work, distance, c_W and a_acc to rounding.
      * c_W: one sample per pair of consecutive fuel readings, y = fuel drop (L), x = sum of
        local_scale P+ dt between them (J). A fuel rise (refuel) drops that pair. R = sum y / sum x.
      * a_acc: one sample per tick, y = (P+ - P_ss) dt / m_eff (J/kg), x = world distance of the tick (m).
      * both by `ratio_estimate` (AR(1)-sandwich interval, t quantile q), kept as running sums (`_RatioAcc`).
    Ticks: a pause, a non-increasing time or an interval above 3x the median interval so far ends the
    segment: no work is integrated across it (as the offline fit, which sums per segment) and the
    distance across it counts only when kinematically possible (<= max(|v0|, |v1|) dt; a teleport does not
    count). A repeated time is ignored. A new rig (`rig` argument or set_rig) resets everything.

    Upper bound (architecture.md §2.7 never dry), per coefficient, with the prior upper U0 (fuel.json):
        hi_pred = R + q se sqrt(1 + D / D_f),   U = max(min(U0, hi_pred), R)
    hi_pred is the upper end of the 95 % prediction interval of the coefficient over the next D_f world
    metres, given the D metres of this job so far (the per-metre mean over a stretch of length D has
    variance se^2 D / D_f for a stationary sequence); D_f = `horizon_m`, default D (the next stretch as
    long as the job so far). So:
      * the bound tightens below the prior only to what this job's data support (hi_pred);
      * it rises above the prior only when the job's own estimate does, and only to that estimate (R);
      * while an estimate is undetermined (None: fewer than 3 samples or n_eff < 2), U = U0.
    upper() is FuelModel.upper with (c_up, a_acc_up) replaced by (c_upper(), a_acc_upper()); the two
    95 % bounds are combined as in the offline model (each holds with >= 97.5 %).
    mean() is FuelModel.mean with each coefficient replaced by the precision-weighted combination of the
    prior mean (variance tau^2 = the between-drive variance of the six fitted drives, fuel.json `drives`)
    and the job's R (variance se^2): (mu0/tau^2 + R/se^2) / (1/tau^2 + 1/se^2), and at most the
    coefficient's upper bound for an unlimited horizon (the smallest bound for any horizon): when the
    job's data put the coefficient below the prior-weighted mean with 97.5 % confidence (prior-data
    conflict), the job's bound holds. So mean() <= upper() in every state, for every horizon (the physics
    terms of FuelModel.upper are the upper ends of the same terms).

    Both are for THIS job's driving: a_acc is the job's own acceleration work per metre. The prior's mean
    (fuel.json, a_acc_mean of the logged city / yard drives) is a different driving pattern; a motorway
    job's upper bound is below it once its own a_acc is measured (docs/notes.md, E9 online)."""

    def __init__(self, fuel: "FuelModel | None" = None, lon: "LongitudinalModel | None" = None) -> None:
        self.prior = fuel if fuel is not None else load_fuel()
        self.lon = lon if lon is not None else load_longitudinal()
        self.provisional = bool(self.prior.provisional or self.lon.provisional)
        self.source = "OnlineE9"
        self.rig = None
        drv = self.prior.spec.get("drives") or []
        cw = [float(d["c_W_l_per_J"]) for d in drv if d.get("c_W_l_per_J")]
        aa = [float(d["a_acc_m_s2"]) for d in drv if d.get("a_acc_m_s2")]
        # between-drive spread of each coefficient: absolute (prior-mean weight in mean()) and relative
        # (log sd; the between-situation term of the bound)
        self.tau_c = float(np.std(cw, ddof=1)) if len(cw) >= 2 else float("inf")
        self.tau_a = float(np.std(aa, ddof=1)) if len(aa) >= 2 else float("inf")
        self.tau_log_c = float(np.std(np.log(cw), ddof=1)) if len(cw) >= 2 and min(cw) > 0 else float("inf")
        self.tau_log_a = float(np.std(np.log(aa), ddof=1)) if len(aa) >= 2 and min(aa) > 0 else float("inf")
        self.reset()

    # ------------------------------------------------------------------ state
    def reset(self) -> None:
        """Forget the job (a new rig)."""
        self._last_t = None          # time, speed and position of the previous tick (dt and distance)
        self._last_v = 0.0
        self._last_xz = None
        self._seg = None             # (t, P+, P_ss, scale) of the previous tick within the current segment
        self._ubuf: list = []        # (t, command) of the current segment, for the pure delay
        self._y = 0.0                # lagged throttle
        self._ud_prev = 0.0
        self._dts = np.zeros(64)
        self._n_dt = 0
        self._med_dt = float("nan")
        self._med_at = 0
        self._f0 = None              # last fuel reading
        self._acc_x = 0.0            # scaled engine work since the last fuel reading
        self._c = _RatioAcc()        # c_W samples (fuel drop, scaled work)
        self._a = _RatioAcc()        # a_acc samples (excess work per kg, distance)
        self._a_next_adj = False
        self._c_next_adj = False
        self._cache: dict = {}
        self.distance_m = 0.0
        self.work_J = 0.0
        self.steady_work_J = 0.0
        self.scaled_work_J = 0.0
        self.cargo_kg = None

    def set_rig(self, rig) -> None:
        """Declare the current rig (any hashable key); a change resets."""
        if rig != self.rig:
            self.reset()
            self.rig = rig

    def _break(self) -> None:
        self._seg = None
        self._ubuf = []
        self._a_next_adj = False

    # ------------------------------------------------------------------ physics of one tick
    def _powers(self, v: float, u_t: float, grade: float, cargo_kg: float):
        m = self.prior._m["tare_kg"] + cargo_kg
        m_eff = m + self.lon.m_rot_kg
        th = self.lon._scaled(m)[0]
        p, v_c, e_p, r0, r2, lam = th[0], th[1], th[2], th[3], th[4], th[8]
        av = abs(v)
        pw = m_eff * max(0.0, u_t * p - (1.0 - u_t) * e_p) * av / max(av, v_c)
        sin_t = grade / math.sqrt(1.0 + grade * grade)
        pss = m_eff * max(0.0, r0 + r2 * av * av + lam * self.lon.g * sin_t) * av
        return pw, pss, m_eff

    def _delayed(self, t: float) -> float:
        d = self.lon.throttle_delay
        if d <= 0.0:
            return float(self._ubuf[-1][1])
        while len(self._ubuf) >= 2 and self._ubuf[1][0] <= t - d:
            self._ubuf.pop(0)
        return float(self._ubuf[0][1]) if self._ubuf[0][0] <= t - d else 0.0

    def update(self, t: float, v: float, throttle: float, grade: float = 0.0, fuel: float | None = None,
               local_scale: float | None = None, x: float | None = None, z: float | None = None,
               paused: bool = False, rig=None, cargo_kg: float | None = None) -> None:
        """Feed one tick (see the class doc). `local_scale` None: the prior's mean scale. `cargo_kg` None:
        the last value given, else the prior's reference cargo. `x`, `z` None: distance from v dt."""
        if rig is not None:
            self.set_rig(rig)
        if cargo_kg is not None:
            self.cargo_kg = float(cargo_kg)
        ms = self.prior._m
        cargo = self.cargo_kg if self.cargo_kg is not None else ms["reference_mass_kg"] - ms["tare_kg"]
        if paused:
            self._break()
            return
        t, v = float(t), float(v)
        scale = float(local_scale) if local_scale is not None and math.isfinite(local_scale) else self.prior.scale_mean
        g = float(grade) if grade is not None and math.isfinite(grade) else 0.0
        brk, ds = False, 0.0
        if self._last_t is not None:
            dt = t - self._last_t
            if dt == 0.0:
                return                                             # the same telemetry frame again
            if dt < 0.0:
                brk = True
            else:
                if self._n_dt == len(self._dts):
                    self._dts = np.resize(self._dts, 2 * len(self._dts))
                self._dts[self._n_dt] = dt
                self._n_dt += 1
                if self._n_dt >= 2 * self._med_at or self._n_dt <= 8:   # refreshed as the count doubles
                    self._med_dt = float(np.median(self._dts[:self._n_dt]))
                    self._med_at = self._n_dt
                brk = dt > 3.0 * self._med_dt
            if x is not None and self._last_xz is not None:
                ds = math.hypot(float(x) - self._last_xz[0], float(z) - self._last_xz[1])
                if brk and not ds <= max(abs(self._last_v), abs(v)) * max(dt, 0.0):
                    ds = 0.0                                       # a jump the speeds cannot explain
            elif not brk:
                ds = abs(self._last_v) * dt
        if brk:
            self._break()
        thr = float(throttle) if throttle is not None and math.isfinite(throttle) else 0.0
        self._ubuf.append((t, thr))
        u_d = self._delayed(t)
        dw = da = None
        if self._seg is None:
            self._y = u_d                                          # lag state at a segment start (lag1)
        else:
            t0, pw0, pss0, sc = self._seg
            dt = t - t0
            tau = self.lon.throttle_lag
            self._y += (1.0 - math.exp(-dt / tau) if tau > 0.0 else 1.0) * (self._ud_prev - self._y)
            dw, da = pw0 * dt, (pw0 - pss0) * dt
        self._ud_prev = u_d
        pw, pss, m_eff = self._powers(v, self._y, g, cargo)
        self.distance_m += ds
        if dw is not None:
            self.work_J += dw
            self.steady_work_J += dw - da
            self.scaled_work_J += sc * dw
            self._acc_x += sc * dw
            self._a.add(da / m_eff, ds, self._a_next_adj)
            self._a_next_adj = True
        elif ds > 0.0:
            self._a.add(0.0, ds, False)
            self._a_next_adj = False
        if fuel is not None and math.isfinite(fuel):
            f = float(fuel)
            if self._f0 is not None:
                drop = self._f0 - f
                if drop >= 0.0:
                    self._c.add(drop, self._acc_x, self._c_next_adj)
                    self._c_next_adj = True
                else:
                    self._c_next_adj = False                       # a refuel: that pair is dropped
            self._f0 = f
            self._acc_x = 0.0
        self._seg = (t, pw, pss, scale)
        self._last_t, self._last_v = t, v
        self._last_xz = (float(x), float(z)) if x is not None else None

    # ------------------------------------------------------------------ estimates
    def _est(self, which: str):
        acc = self._c if which == "c" else self._a
        hit = self._cache.get(which)
        if hit is not None and hit[0] == acc.n:
            return hit[1]
        res = acc.estimate()
        self._cache[which] = (acc.n, res)
        return res

    def c_W(self) -> dict | None:
        """This job's fuel per scaled engine work (L/J) with its 95 % interval, or None."""
        return self._est("c")

    def a_acc(self) -> dict | None:
        """This job's acceleration work per metre and kg (m/s^2) with its 95 % interval, or None."""
        return self._est("a")

    def _bound(self, U0: float, est: dict | None, tau_log: float, horizon_m) -> float:
        if est is None or not math.isfinite(tau_log):
            return float(U0)
        D = self.distance_m
        Df = D if horizon_m is None else float(horizon_m)
        ratio = D / Df if Df > 0.0 else float("inf")
        R = est["R"]
        hi = R + est["q"] * math.sqrt(est["se"] ** 2 * (1.0 + ratio) + (tau_log * R) ** 2)
        return float(max(min(U0, hi), R))

    def c_upper(self, horizon_m: float | None = None) -> float:
        return self._bound(self.prior.c_up, self.c_W(), self.tau_log_c, horizon_m)

    def a_acc_upper(self, horizon_m: float | None = None) -> float:
        return self._bound(self.prior.a_acc_up, self.a_acc(), self.tau_log_a, horizon_m)

    @staticmethod
    def _combine(mu0: float, tau: float, est: dict | None) -> float:
        if est is None:
            return float(mu0)
        if est["se"] == 0.0:
            return float(est["R"])
        w0 = 1.0 / tau ** 2 if math.isfinite(tau) and tau > 0.0 else 0.0
        w1 = 1.0 / est["se"] ** 2
        return float((w0 * mu0 + w1 * est["R"]) / (w0 + w1))

    def c_mean(self) -> float:
        return min(self._combine(self.prior.c_mean, self.tau_c, self.c_W()), self.c_upper(math.inf))

    def a_acc_mean(self) -> float:
        return min(self._combine(self.prior.a_acc_mean, self.tau_a, self.a_acc()), self.a_acc_upper(math.inf))

    def _model(self, up: bool, horizon_m=None) -> "FuelModel":
        spec = dict(self.prior.spec)
        if up:
            spec["c_upper_l_per_J"] = self.c_upper(horizon_m)
            spec["a_acc_upper_m_s2"] = self.a_acc_upper(horizon_m)
        else:
            spec["c_mean_l_per_J"] = self.c_mean()
            spec["a_acc_mean_m_s2"] = self.a_acc_mean()
        return FuelModel(spec, provisional=self.provisional, source="OnlineE9")

    def upper(self, v, cargo_kg, grade, local_scale=None, horizon_m: float | None = None):
        """FuelModel.upper with this job's tightened coefficients (litres per world metre)."""
        return self._model(True, horizon_m).upper(v, cargo_kg, grade, local_scale)

    def mean(self, v, cargo_kg, grade, local_scale=None):
        """FuelModel.mean with the prior / job precision-weighted coefficients (litres per world metre)."""
        return self._model(False).mean(v, cargo_kg, grade, local_scale)

    def __repr__(self) -> str:
        return (f"OnlineE9(rig={self.rig!r}, distance_m={self.distance_m:.0f}, c_upper={self.c_upper():.3e}, "
                f"a_acc_upper={self.a_acc_upper():.4f})")


def provisional_fuel() -> FuelModel:
    """Not identified: NaN consumption (tripplan treats a provisional model as absent: planner.ready False)."""
    nan = float("nan")
    return FuelModel({"c_mean_l_per_J": nan, "c_upper_l_per_J": nan, "a_acc_mean_m_s2": nan, "a_acc_upper_m_s2": nan,
                      "resistance": {"r0": nan, "r2": nan, "lam": nan, "r0_up": nan, "r2_up": nan, "lam_up": nan,
                                     "g": G0},
                      "mass": {"tare_kg": nan, "m_rot_kg": nan, "reference_mass_kg": nan, "lam_ref": nan},
                      "scale_default": {"upper": nan, "mean": nan}}, provisional=True, source="provisional: not identified")


def provisional_travel_time() -> TravelTimeModel:
    """Not identified: sigma_T = 0 and bound 0, their lower bounds (tripplan's own fallback)."""
    return TravelTimeModel({"sigma_T_s": 0.0, "rel_error_upper": 0.0}, provisional=True,
                           source="provisional: not identified")


def load_fuel(path: str | None = None) -> FuelModel:
    """The identified fuel model (data/ident/fuel.json); the provisional one when the default file is missing."""
    if path is None and not os.path.exists(FUEL_FILE):
        return provisional_fuel()
    p = path or FUEL_FILE
    return FuelModel(_read(p), source=p)


def load_travel_time(path: str | None = None) -> TravelTimeModel:
    """The identified travel-time error (data/ident/travel_time.json); provisional when the default file is missing."""
    if path is None and not os.path.exists(TRAVEL_FILE):
        return provisional_travel_time()
    p = path or TRAVEL_FILE
    return TravelTimeModel(_read(p), source=p)


def provisional_frame() -> FrameModel:
    """Not measured: T_frame_max None (the UI skills then keep the screen's own down time; ui_skills.py)."""
    return FrameModel({"T_frame_max_s": None}, provisional=True, source="provisional: not measured")


def load_frame(path: str | None = None) -> FrameModel:
    """The measured T_frame,max (data/ident/frame.json); the provisional one when the default file is missing."""
    if path is None and not os.path.exists(FRAME_FILE):
        return provisional_frame()
    p = path or FRAME_FILE
    return FrameModel(_read(p), source=p)


def _read(path: str) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def provisional_longitudinal() -> LongitudinalModel:
    spec = {"params": dict(_PROV_LON), "g": G0, "provisional": True,
            "mass_scaling": {"reference_mass_kg": _PROV_MASS, "m_rot_kg": 0.0},
            "band95": {"residual_half_width": float("nan"), "by_regime": {}}}
    return LongitudinalModel(spec, provisional=True, source="provisional (architecture.md §7)")


def h1_over_k(bands: list, v_pts, k_pts) -> list:
    """[(lo, hi, rho)] per coverage band with an h1 (architecture.md §2.3.1 L4): rho = h1 / min over the band of
    k(v) (k linear between v_pts, so the minimum is at a band edge or an interior knot): the smallest ratio
    with k(v) rho >= h1 everywhere in the band. Bands where that k is <= 0 give no ratio."""
    vp, kp = np.asarray(v_pts, float), np.asarray(k_pts, float)
    out = []
    for b in bands or []:
        if b.get("h1") is None:
            continue
        lo, hi = float(b["v"][0]), float(b["v"][1])
        vs = np.concatenate([[lo, hi], vp[(vp > lo) & (vp < hi)]])
        km = float(np.min(np.interp(vs, vp, kp)))
        if km > 0.0:
            out.append((lo, hi, float(b["h1"]) / km))
    return out


def provisional_steering() -> SteeringModel:
    return SteeringModel(dict(_PROV_STEER), None, provisional=True, source="provisional (architecture.md §7)")


def provisional_standstill() -> StandstillModel:
    """v_max = 0: standstill only at an exact zero reading (the ets2bot/actions.py v_stand default)."""
    return StandstillModel({"v_max": 0.0}, provisional=True, source="provisional: ets2bot/actions.py v_stand default")


def load_standstill(path: str | None = None) -> StandstillModel:
    """The identified standstill threshold; the provisional one when the default file is missing."""
    if path is None and not os.path.exists(STAND_FILE):
        return provisional_standstill()
    p = path or STAND_FILE
    return StandstillModel(_read(p), source=p)


def load_longitudinal(path: str | None = None) -> LongitudinalModel:
    """The identified longitudinal model; the provisional one (provisional=True) when the default file
    is missing. An explicit `path` that does not exist raises FileNotFoundError."""
    if path is None and not os.path.exists(LON_FILE):
        return provisional_longitudinal()
    p = path or LON_FILE
    return LongitudinalModel(_read(p), source=p)


def load_steering(path: str | None = None, kinematic_path: str | None = None) -> SteeringModel:
    """The identified steering model with the E3 validity (kinematic.json next to it when present);
    the provisional one when the default file is missing."""
    if path is None and not os.path.exists(STEER_FILE):
        return provisional_steering()
    p = path or STEER_FILE
    kp = kinematic_path or os.path.join(os.path.dirname(os.path.abspath(p)), "kinematic.json")
    kin = _read(kp) if os.path.exists(kp) else None
    m = SteeringModel(_read(p), kin, source=p)
    xp = os.path.join(os.path.dirname(os.path.abspath(p)), "e1x.json")
    if os.path.exists(xp):
        xj = _read(xp)
        m._e1x = [(float(b["v"][0]), float(b["v"][1]), float(b["u_valid"]))
                  for b in xj.get("admitted") or [] if b.get("u_valid") is not None]
        m._e1x_invalid = [(float(b["v"][0]), float(b["v"][1]), float(b["abs_u"][0]))
                          for b in xj.get("invalid") or [] if b.get("abs_u") and b.get("verdict") == "fail"]
    return m


# ===================================================================================== E7 rig dims
def _truck_key(truck_id: str) -> str:
    return str(truck_id or "").strip().removeprefix("vehicle.")


def _chassis_key(chassis: str) -> str:
    """'4x2', '4x2.sii' (rig_snapshot chassis_matched) and '4x2.iveco.hiway.chassis' (the def unit name)
    name the same chassis."""
    return str(chassis or "").strip().split("/")[-1].split(".")[0]


def load_tractor_box(truck_id: str, chassis: str, path: str | None = None):
    """The E7 tractor box of a truck (architecture.md §3.2, §5 E7, §2.3.2 R1): a contracts.TractorBox (front, rear,
    half_width with the mirrors, half_width_body without them, in m about the rear axle centre; mirror_rear,
    mirror_front: the mirrors' fore-aft extent in m ahead of the rear axle, None without mirror parts (rd15);
    source = the archive paths of the models), or None until E7 has an accepted box for this truck id and
    chassis. §6.4 step 0 requires it to be non-None; the runner passes dims = {"tractor_front": front,
    "tractor_rear": rear, "tractor_w": 2 half_width_body, "mirror_half": half_width, "mirror_rear": ...,
    "mirror_front": ...} to rig.geometry_from_telemetry.

    data/ident/rig_dims.json (docs/notes.md "rig_dims.json"; no generator is included):
        {"tractors": [{"truck_id": "vehicle.iveco.hiway", "chassis": "4x2", "front": m, "rear": m,
                       "half_width": m, "half_width_body": m, "half_width_mirror": m,
                       "mirror_rear": m | null, "mirror_front": m | null, "mirrors": [...],
                       "source": "...", "accepted": true, "checks": {...}}, ...],
         "trailers": [{"trailer_id": ..., ...}], "rule": ..., "provenance": ...}
    truck ids match with or without the telemetry's 'vehicle.' prefix; chassis by its first name token.
    An entry counts only when "accepted" is true, front, rear, half_width and half_width_body are finite and
    > 0, and half_width_body <= half_width (the mirrors only widen the box); and the entry states the mirror
    extent: mirror_rear and mirror_front both present, both null (no mirror part: then half_width ==
    half_width_body) or finite with -rear <= mirror_rear <= mirror_front <= front. An entry without them (written
    before rd15) does not count: a missing extent must not read as "no mirrors". The mirror fields are passed
    only when contracts.TractorBox declares them. The last such entry for the truck and chassis wins."""
    from .contracts import TractorBox
    p = path or RIG_DIMS_FILE
    if not os.path.exists(p):
        return None
    try:
        d = _read(p)
    except (OSError, ValueError):
        return None
    tk, ck = _truck_key(truck_id), _chassis_key(chassis)
    if not tk or not ck:
        return None
    box = None
    for e in d.get("tractors") or []:
        if _truck_key(e.get("truck_id", "")) != tk or _chassis_key(e.get("chassis", "")) != ck:
            continue
        if e.get("accepted") is not True:
            continue
        try:
            f, r, w, wb = (float(e[k]) for k in ("front", "rear", "half_width", "half_width_body"))
        except (KeyError, TypeError, ValueError):
            continue
        if not (all(math.isfinite(x) and x > 0.0 for x in (f, r, w, wb)) and wb <= w):
            continue
        if "mirror_rear" not in e or "mirror_front" not in e:
            continue
        mr, mf = e["mirror_rear"], e["mirror_front"]
        if mr is None and mf is None:
            if wb != w:
                continue
        else:
            try:
                mr, mf = float(mr), float(mf)
            except (TypeError, ValueError):
                continue
            if not (math.isfinite(mr) and math.isfinite(mf) and -r <= mr <= mf <= f):
                continue
        kw = dict(front=f, rear=r, half_width=w, half_width_body=wb, source=str(e.get("source") or p))
        if {"mirror_rear", "mirror_front"} <= {fl.name for fl in dataclasses.fields(TractorBox)}:
            kw.update(mirror_rear=mr, mirror_front=mf)
        box = TractorBox(**kw)
    return box


# ===================================================================================== E10 / E11 loaders
def load_toggle_latency(path: str | None = None) -> dict[str, dict]:
    """E10 toggle confirmation latencies per (toggle, target) (architecture.md §3.7 Body, §4.1 "toggle confirmation
    window"), from the `toggle.<name>.<target>` records of data/ui_timing.json, in Body's key form:
        {"toggle.<name>.<target>": {"max_s": s, "n": samples, "median": s}, ...}
    game simulation time from the applied press to the confirming read. Every record is returned with its n;
    Body (body.Body._windows) keeps a key as a window only at n >= N_WINDOW = 59 (95/95, §2.6.3), so this is
    the one source for the runner and Body. n = the number of samples (`samples_s`; else the record's `n`; else
    0, never a window); max_s = the largest of the record's max_s and its samples (a window covers every
    observed sample); median of the samples (None without samples). Keys without a target
    (`toggle.<name>`) are not windows and are left out. {} without the file."""
    p = path or UI_TIMING_FILE
    if not os.path.exists(p):
        return {}
    recs = _read(p).get("records") or {}
    out: dict[str, dict] = {}
    for key, rec in recs.items():
        k = str(key)
        if not k.startswith("toggle.") or k.count(".") < 2:
            continue
        val = (rec or {}).get("value") or {}
        smp = [float(x) for x in val.get("samples_s") or [] if x is not None and math.isfinite(float(x))]
        mx = [float(val["max_s"])] if val.get("max_s") is not None else []
        if not mx and not smp:
            continue
        n = len(smp) if smp else int(val.get("n") or 0)
        out[k] = {"max_s": max(mx + smp), "n": n, "median": float(np.median(smp)) if smp else None}
    return out


def t_loop_check(T_loop: float, frame_path: str | None = None) -> dict:
    """T_loop against frame.json `write_tick_ms_check` (the plugin's write_tick_ms steps): consistent when
    T_loop in ms is within the tick resolution (1 ms) of an observed step."""
    fp = frame_path or FRAME_FILE
    if not os.path.exists(fp):
        return {"checked": False, "why": "frame.json missing"}
    chk = _read(fp).get("write_tick_ms_check") or {}
    steps = [float(x) for x in chk.get("steps_ms") or []]
    if not steps:
        return {"checked": False, "why": "no write_tick_ms steps"}
    ms = T_loop * 1e3
    near = min(steps, key=lambda x: abs(x - ms))
    return {"checked": True, "T_loop_ms": ms, "nearest_step_ms": near, "steps_ms": steps,
            "consistent": abs(near - ms) <= 1.0}


def load_t_loop(path: str | None = None, check: bool = True) -> float | None:
    """T_loop (s): the logged telemetry step of the E1 fit (steering.json delay_search.log_dt_s; architecture.md
    §2.3.3, §3.7), checked against frame.json write_tick_ms_check (a warning when inconsistent). None
    without steering.json."""
    p = path or STEER_FILE
    if not os.path.exists(p):
        return None
    T = (_read(p).get("delay_search") or {}).get("log_dt_s")
    if T is None:
        return None
    T = float(T)
    if check:
        c = t_loop_check(T)
        if c.get("checked") and not c["consistent"]:
            import warnings
            warnings.warn(f"T_loop {T * 1e3:.1f} ms is not a write_tick_ms step {c['steps_ms']}")
    return T


class FrameMaxTracker:
    """E11 live (architecture.md §3.7 "T_frame,max"): running maximum of the wall-clock interval between two
    consecutive game frames, seeded by frame.json (23.2 ms paused, provisional), so it only grows.

        fmax = ident.FrameMaxTracker()
        fmax.update(frame, time.perf_counter(), write_tick_ms)   # every telemetry read
        fmax.T_frame_max                                         # s: max(seed, render step, measured)

    An interval F -> F+1 is measured when the read that first shows F+1 directly follows reads showing F.
    Its upper bound is the smaller of two valid bounds:
      * the read bracket: (time of the read first showing F+1) - (time of the last read before F was seen);
      * the plugin stamp: write_tick_ms(F+1) - write_tick_ms(F) + q, q = the tick clock's quantum (the
        largest write_tick_ms step below twice the smallest non-zero one in frame.json write_tick_ms_check,
        16 ms: each stamp is late by less than q).
    Reads that skip frames measure nothing (counted in n_skipped). A frame counter going back (game
    restart) restarts the bookkeeping, not the maximum."""

    def __init__(self, frame: "FrameModel | None" = None) -> None:
        fm = frame if frame is not None else load_frame()
        self.seed = fm.T_frame_max
        self.render_step = fm.spec.get("render_time_step_max_s")
        steps = [float(x) for x in (fm.spec.get("write_tick_ms_check") or {}).get("steps_ms") or [] if x > 0]
        self.tick_quantum_ms = max(x for x in steps if x < 2 * min(steps)) if steps else None
        self.measured_max = 0.0
        self.n = 0
        self.n_skipped = 0
        self._f = None
        self._tick = None
        self._t_last = None
        self._t_before = None

    def update(self, frame: int, t_wall: float, write_tick_ms: float | None = None) -> float | None:
        """Feed one telemetry read (frame counter, wall-clock time in s, plugin write_tick_ms). Returns the
        bound of the interval measured by this read, or None."""
        frame, t_wall = int(frame), float(t_wall)
        out = None
        if self._f is None or frame < self._f:
            self._f, self._tick, self._t_before = frame, write_tick_ms, None
            self._t_last = t_wall
            return None
        if frame == self._f:
            self._t_last = t_wall
            return None
        if frame == self._f + 1:
            ubs = []
            if self._t_before is not None:
                ubs.append(t_wall - self._t_before)
            if write_tick_ms is not None and self._tick is not None and self.tick_quantum_ms is not None:
                ubs.append((float(write_tick_ms) - float(self._tick) + self.tick_quantum_ms) / 1e3)
            if ubs:
                out = min(ubs)
                self.measured_max = max(self.measured_max, out)
                self.n += 1
        else:
            self.n_skipped += frame - self._f
        self._t_before = self._t_last
        self._f, self._tick, self._t_last = frame, write_tick_ms, t_wall
        return out

    @property
    def T_frame_max(self) -> float | None:
        vals = [x for x in (self.seed, self.render_step, self.measured_max if self.n else None) if x is not None]
        return float(max(vals)) if vals else None

    def ui_timing_record(self) -> dict | None:
        """The running value in the ui_timing schema (key "frame", field max_s)."""
        T = self.T_frame_max
        if T is None:
            return None
        return {"max_s": T, "n": self.n, "unit": "s", "single_step": True,
                "what": "maximum wall-clock game frame interval, running maximum (E11 live), seeded by frame.json",
                "how": "FrameMaxTracker: min(read bracket, write_tick_ms step + quantum) per measured interval",
                "seed_s": self.seed, "measured_max_s": self.measured_max if self.n else None,
                "n_skipped": self.n_skipped}

    def __repr__(self) -> str:
        return f"FrameMaxTracker(T_frame_max={self.T_frame_max}, n={self.n}, measured_max={self.measured_max})"


# ===================================================================================== E8 online
class OnlineE8:
    """E8 online (architecture.md §2.7, §5 E8): the ETA error bound from this run's own intervals. The
    transferred data/ident/travel_time.json (old loop) is not used.

        e8 = ident.OnlineE8()
        e8.add(actual_s, predicted_s, kind="node")   # one sample per route-node interval / area attempt
        e8.n, e8.version                             # sample count; changes with every sample (P10 re-evaluates)
        e8.rho_up(T), e8.rho_lo(T)                   # window ratio bounds for a consumer of duration T (s)
        e8.factor(T)                                 # "E8 bound" = rho_up(T) - 1 in every x (1 + E8 bound)
        e8.bound(T)                                  # ETA error bound (rho_up(T) - 1) T (s)
        e8.confidence(T), e8.n_windows(T)            # 1 - 0.95^n of the window maximum, and n
        e8.sigma_T(T_s)                              # T_s (rho_up(T_s) - rho_lo(T_s)) / 2, 0 before a window
    Or time an interval with pauses excluded: e8.start(predicted_s, t), e8.tick(t, paused), e8.stop(t).

    Feed (P9b, per completed route-node interval in S_DRIVE): at passing node i, `e8.start(predicted_s, t)`
    with predicted_s = the lane-DP time from node i to node i+1 as predicted now (togo(i) - togo(i+1) of the
    current plan); every tick `e8.tick(t, paused)`; at passing node i+1 `e8.stop(t)` (returns the eta.sample
    record to log), then `e8.start(...)` for the next interval. t = the executor's real-time clock (s).
    The instance given to P10 (`TripPlanner(e8=...)`) holds route-node intervals only: its rho_up(T) /
    rho_lo(T) / n use every sample in it. Area-mode attempts, if timed, go to a separate instance
    (kind="area", the area plan's time-to-goal as predicted_s).

    A sample is rho = actual / predicted, the prediction made at the start of the interval, paused time
    excluded. For a consumer of predicted duration T, consecutive samples (in order, of `kind` if given)
    are merged into non-overlapping windows until each window's predicted sum is >= T (an incomplete tail
    is not a window); rho_w = sum actual / sum predicted, rho_up(T) = max rho_w, rho_lo(T) = min rho_w.
    The maximum of n windows covers 1 - ALPHA_95 of the distribution with confidence 1 - (1 - ALPHA_95)^n
    (Wilks 1941), >= 1 - ALPHA_95 for n >= n_required() = 59. While no window of length T exists, the
    longest window available is used: all samples as one window. Before the first sample everything is
    None (each consumer takes its safe value, §2.7); sigma_T is 0 then."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._s: list = []                      # (actual, predicted, kind)
        self._open = None                       # (predicted, kind, t_last, active_s)
        self.version = 0

    @property
    def n(self) -> int:
        """Number of samples (all kinds)."""
        return len(self._s)

    n_samples = n

    @staticmethod
    def n_required() -> int:
        """Windows for the 95 %/95 % distribution-free bound: ln(ALPHA_95) / ln(1 - ALPHA_95) rounded up."""
        a = _alpha95()
        return int(math.ceil(math.log(a) / math.log(1.0 - a)))

    def add(self, actual_s: float, predicted_s: float, kind: str = "node") -> dict | None:
        """One sample. Returns the `eta.sample` record, or None (not a sample: predicted <= 0 or a
        non-finite value)."""
        a, p = float(actual_s), float(predicted_s)
        if not (math.isfinite(a) and math.isfinite(p)) or p <= 0.0 or a < 0.0:
            return None
        self._s.append((a, p, kind))
        self.version += 1
        return {"kind": kind, "actual_s": a, "predicted_s": p, "rho": a / p, "n": len(self._s)}

    def start(self, predicted_s: float, t: float, kind: str = "node") -> None:
        self._open = [float(predicted_s), kind, float(t), 0.0]

    def tick(self, t: float, paused: bool = False) -> None:
        if self._open is None:
            return
        t = float(t)
        if not paused:
            self._open[3] += max(0.0, t - self._open[2])
        self._open[2] = t

    def stop(self, t: float, paused: bool = False) -> dict | None:
        """Close the interval started by start(): actual = its unpaused time."""
        if self._open is None:
            return None
        self.tick(t, paused)
        p, kind, _, act = self._open
        self._open = None
        return self.add(act, p, kind)

    def samples(self, kind: str | None = None) -> list:
        return [x for x in self._s if kind is None or x[2] == kind]

    def windows(self, T: float, kind: str | None = None) -> list[tuple[float, float]]:
        """[(sum actual, sum predicted)] of the windows for duration T (see the class doc)."""
        sm = self.samples(kind)
        if not sm:
            return []
        out, A, P = [], 0.0, 0.0
        for a, p, _ in sm:
            A += a
            P += p
            if P >= T:
                out.append((A, P))
                A = P = 0.0
        if not out:                                         # no window of length T yet: the longest one
            out = [(sum(x[0] for x in sm), sum(x[1] for x in sm))]
        return out

    def n_windows(self, T: float, kind: str | None = None) -> int:
        return len(self.windows(T, kind))

    def rho_up(self, T: float, kind: str | None = None) -> float | None:
        w = self.windows(T, kind)
        return max(a / p for a, p in w) if w else None

    def rho_lo(self, T: float, kind: str | None = None) -> float | None:
        w = self.windows(T, kind)
        return min(a / p for a, p in w) if w else None

    def confidence(self, T: float, kind: str | None = None) -> float:
        return 1.0 - (1.0 - _alpha95()) ** self.n_windows(T, kind)

    def factor(self, T: float, kind: str | None = None) -> float | None:
        """The "E8 bound" of the x (1 + E8 bound) timeouts: rho_up(T) - 1; None before the first sample."""
        r = self.rho_up(T, kind)
        return None if r is None else r - 1.0

    def bound(self, T: float, kind: str | None = None) -> float | None:
        """ETA error bound (s) for a predicted duration T: (rho_up(T) - 1) T; None before the first sample."""
        f = self.factor(T, kind)
        return None if f is None else f * float(T)

    def sigma_T(self, T_s: float, kind: str | None = None) -> float:
        """Lane-DP sigma_T = T_s (rho_up(T_s) - rho_lo(T_s)) / 2 (§2.7); 0 before the first window."""
        up, lo = self.rho_up(T_s, kind), self.rho_lo(T_s, kind)
        return 0.0 if up is None else float(T_s) * (up - lo) / 2.0

    def record(self, T: float, kind: str | None = None) -> dict:
        """What a consumer logs with the bound: rho_up, n windows, confidence."""
        return {"T_s": float(T), "rho_up": self.rho_up(T, kind), "rho_lo": self.rho_lo(T, kind),
                "n_windows": self.n_windows(T, kind), "confidence": self.confidence(T, kind),
                "n_samples": len(self.samples(kind))}

    def __repr__(self) -> str:
        return f"OnlineE8(n_samples={len(self._s)})"
