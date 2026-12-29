"""Action sets, decision step and lane-change timing (docs/architecture.md §2.3.3, §2.3.6, §2.3.7, §3.3; P1).

Steering levels (§2.3.3, decision; replaces U_s = {-1, 0, +1}): `steer_levels` gives the
SteerLevels (u_lim, u_cov, u_d, u_J) of a speed; contracts.SteerLevels.levels(delta, k, c) evaluates the
state-dependent set {u_0, +-u_lim, u_0 +- u_J, u_0 +- u_d} per row (repair alternatives, area mode).
`j_avail` is the lateral jerk the input range guarantees both ways; `lateral_profile` is the time-optimal
jerk-limited lateral transfer of the lane-frame chain (§2.3.6 item 1), whose rest-to-rest case is
`lane_change_time`. A road-mode step's input is `lateral_step` (chain jerk) then `steer_input` (continuous
u); `centred` is the set C and `centred_margin` its e_C.

Longitudinal actions (§2.3.3, §4.1 "longitudinal levels", I/R): FULL and COAST, the brake levels B1..Bm
and FULL_BRAKE, and the intermediate throttle levels T1..Tn. The brake axis carries one more anchor, B_n:
the brake input at which the identified A gives the normal deceleration b_n (`normal_decel`, §2.3.3
"Normal deceleration"). Every chain of consecutive levels between anchors (COAST -> ... -> B_n ->
... -> FULL_BRAKE and COAST -> T1 -> ... -> FULL) is mutually distinguishable under the identified map:
the 95 % prediction intervals of A at consecutive levels do not overlap, |A_i - A_j| > h_i + h_j
(h = interval half-width; equal half-widths make this "differ by more than the band"). Each chain is
the largest such set: the greedy choice of the smallest distinguishable next input, the last
intermediate dropped when it is not distinguishable from the chain's end. A brake level is normal iff
its identified deceleration is <= b_n; stronger brake levels are emergency levels (§4.1 "emergency
level"); levels without brake are normal. PARK_HOLD (parking brake, no pedal) exists only at |v| <= the
measured standstill threshold.

Inputs are points of the float32 pedal grid k / 2**24 (the control block's axes are c_float), so every
level is sent exactly as derived; B_n is the largest grid input whose deceleration does not exceed b_n.

Reverse is disabled until E5 has identified it (§2.3.1, OF18): `longitudinal_levels` refuses
gear_dir < 0 unless `allow_reverse` (DriveTask.allow_reverse, true only once `reverse_identified()`).
Reverse gear (arcade, §2.3.1): the brake pedal drives backwards and the throttle pedal brakes. Reverse
levels carry the same structure with an "R_" prefix (R_FULL = brake pedal 1, R_FULL_BRAKE = throttle 1);
their A is the identified map at |v| with the pedals swapped, as in ets2bot/sim/plant.py (E4 identifies
the forward drive only: open fact P1-OF4).
"""
from __future__ import annotations

import math
import os
import struct
import warnings

import numpy as np

from .contracts import ActionSet, LonLevel, R79Limits, SteerLevels

__all__ = ["decision_step", "longitudinal_levels", "normal_decel", "normal_brake", "lane_change_time",
           "action_set", "command_pipe_length", "reverse_identified", "REVERSE_FILE", "time_to_offset",
           "pre_signal_time", "lateral_limits", "lane_change_times", "min_shift_length", "lon_columns",
           "steer_levels", "j_avail", "lateral_profile", "LatProfile", "u_lim_at", "u_cov_at", "h95_at",
           "h1_at", "steer_bootstrap", "lateral_step", "steer_input", "centred", "centred_margin", "n_lat",
           "n_lat_ub", "LatPlan", "lock_accel", "delta_lim", "recovery_turn", "drift_jerk", "lateral_j_lim",
           "lane_accel"]

# E5 output (§2.3.1 "Reverse is disabled until E5 has identified it", OF18): reverse plans are allowed
# only once this file exists.
REVERSE_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "ident",
                            "reverse.json")

# M (§2.3.1 L4 "Rule", §2.3.3 "Input bound"): the actuator range of the plugin's analog steering axis
# (plugin/src/inputs.inc, axis `steering`, u in [-1, 1]). u_lim is this until ident's median rule lowers it.
_U_ACTUATOR = 1.0
# I (provisional, §2.3.1 L4 "The noise goes into the error budget"): h1(v) = 0.5 k(v), the top of ident's
# range of the |u| slope of the E1 half-band, until ident publishes SteeringModel.h1_at.
_H1_PER_K_BOOTSTRAP = 0.5

# P: the pedal axes are 32-bit floats in the control block (ets2bot.shm.Control.axes, c_float), so an
# input level is resolved to float32 precision: nmant + 1 = 24 bits on [0, 1].
_AXIS_BITS = int(np.finfo(np.float32).nmant) + 1
# Computation only (does not change the result): the boundary search splits the bracket into 2**12
# parts per vectorised round, so the 24 bits take 2 model calls instead of 24 scalar bisections.
_BITS_PER_ROUND = 12
# Computation only (does not change the result): a round's sample is evaluated in blocks of at most 2**9
# points, in order, up to the first block that holds a true point. On S1's band95 a block of 2**9 inputs (50
# parameter draws) costs 0.13 ms and one of 2**10 0.56 ms (its arrays leave the cache), so larger blocks cost
# more per point as well as evaluating more points past the first true one.
_BLOCK_POINTS = 2 ** 9


def decision_step(t_loop: float, t_delay: float) -> float:
    """dt = max(T_loop, t_d) (§2.3.3, §4.1 "dt", R): an input held shorter than the delay cannot be told
    apart by its effect before the next decision, and no command can be issued and observed faster than
    the telemetry update period T_loop (median `write_tick_ms` step, M)."""
    if not (t_loop > 0.0 and t_delay >= 0.0):
        raise ValueError("t_loop must be positive and t_delay non-negative")
    return max(float(t_loop), float(t_delay))


def command_pipe_length(delay: float, t_delay: float, dt: float) -> int:
    """n_c = ceil(max(0, d_c - t_d) / dt) (§2.3.1 decision L2): committed commands of one longitudinal
    channel still inside its pure delay d_c beyond the plan's time shift t_d (the per-node pipe)."""
    if not (dt > 0.0 and delay >= 0.0 and t_delay >= 0.0):
        raise ValueError("dt must be positive, delays non-negative")
    return int(math.ceil(max(0.0, float(delay) - float(t_delay)) / float(dt)))


def reverse_identified(path: str | None = None) -> bool:
    """True iff the E5 reverse identification exists (§2.3.1, OF18); until then allow_reverse = False."""
    return os.path.exists(path or REVERSE_FILE)


def _profile(W: float, A: float, J: float) -> tuple[float, float, float]:
    """(t_j, t_a, a_peak) of the time-optimal rest-to-rest move over W (see lane_change_time)."""
    t_j = A / J
    if W >= 2.0 * A ** 3 / J ** 2:
        return t_j, 0.5 * (math.sqrt(t_j * t_j + 4.0 * W / A) - 3.0 * t_j), A
    t_j = (W / (2.0 * J)) ** (1.0 / 3.0)
    return t_j, 0.0, J * t_j


def lane_change_time(W: float, a_lat_move: float, jerk_max: float) -> float:   # T_lc
    """Minimum time of a rest-to-rest lateral move over W with |a| <= a_lat_move and |j| <= jerk_max
    (§2.3.6 "T_lc", §4.1 "T_lc", R). Limits by road regime (§2.3.7, `lateral_limits`): R79-class roads
    (W, r79.a_lat_move, r79.jerk_avg); other roads (W, a_y,valid(v), v^2 k(v) / L_eff(v)).

    Time-optimal profile of the triple integrator without a velocity bound: jerk +J for t_j, 0 for t_a,
    -J for 2 t_j, 0 for t_a, +J for t_j (mirror-symmetric accelerate/decelerate halves, no cruise).
    With t_j = A/J the distance is W = A (t_j + t_a)(2 t_j + t_a), so
        t_a = (sqrt(t_j^2 + 4 W/A) - 3 t_j) / 2,   T = 4 t_j + 2 t_a,           if W >= 2 A^3/J^2;
    otherwise the acceleration bound is not reached: W = 2 J t_j^3, T = 4 t_j.
    A pointwise jerk bound is used; R79 bounds the 0.5 s moving average, which a pointwise bound implies.
    """
    if not (W > 0.0 and a_lat_move > 0.0 and jerk_max > 0.0):
        raise ValueError("W, a_lat_move and jerk_max must be positive")
    t_j, t_a, _ = _profile(float(W), float(a_lat_move), float(jerk_max))
    return 4.0 * t_j + 2.0 * t_a


def time_to_offset(d: float, a_lat_move: float, jerk_max: float, *, W: float | None = None) -> float:
    """t_touch (§2.3.6, §4.1 "T_pre, t_touch"): time at which the lane-change profile reaches lateral
    offset d, e.g. d_touch = (W - w)/2 - e (inflated footprint from the lane centre to the boundary).

    Without W: the closed form of the profile's first half, jerk +J up to a = A, then A held:
        d <= J t_j^3 / 6:  t = (6 d / J)^(1/3);   else  t = t_j + (sqrt(v_1^2 + 2 A (d - x_1)) - v_1) / A,
    with t_j = A/J, x_1 = J t_j^3/6, v_1 = J t_j^2/2. This is the W-profile's time for every W whose
    acceleration phase reaches d (true for R79's limits at W = 4.5 m, d_touch = 0.735 m). `W`
    (keyword, addition to §3.3): the exact profile of `lane_change_time(W, ...)` in all its phases and
    branches (needed where the move never reaches A or d lies beyond the acceleration phase, e.g. the
    general regime at low speed); 0 <= d <= W, the second half by the profile's point symmetry."""
    if not (d >= 0.0 and a_lat_move > 0.0 and jerk_max > 0.0):
        raise ValueError("d must be non-negative, a_lat_move and jerk_max positive")
    A, J, d = float(a_lat_move), float(jerk_max), float(d)
    if W is None:
        t_j = A / J
        x1, v1 = J * t_j ** 3 / 6.0, J * t_j ** 2 / 2.0
        if d <= x1:
            return (6.0 * d / J) ** (1.0 / 3.0)
        return t_j + (math.sqrt(v1 * v1 + 2.0 * A * (d - x1)) - v1) / A
    W = float(W)
    if not (W > 0.0 and d <= W):
        raise ValueError("need 0 <= d <= W")
    t_j, t_a, a2 = _profile(W, A, J)
    T = 4.0 * t_j + 2.0 * t_a
    if d > 0.5 * W:
        return T - time_to_offset(W - d, A, J, W=W)
    x1, v1 = J * t_j ** 3 / 6.0, J * t_j ** 2 / 2.0
    if d <= x1:
        return (6.0 * d / J) ** (1.0 / 3.0)
    x2, v2 = x1 + v1 * t_a + 0.5 * a2 * t_a * t_a, v1 + a2 * t_a
    if d <= x2:
        return t_j + (math.sqrt(v1 * v1 + 2.0 * a2 * (d - x1)) - v1) / a2
    # third phase (jerk -J for t_j): x = x2 + v2 s + a2 s^2/2 - J s^3/6, increasing on [0, t_j];
    # bisection to one ulp of the bracket (P: double precision, nmant + 1 halvings)
    lo, hi = 0.0, t_j
    for _ in range(int(np.finfo(float).nmant) + 1):
        s = 0.5 * (lo + hi)
        if x2 + v2 * s + 0.5 * a2 * s * s - J * s ** 3 / 6.0 < d:
            lo = s
        else:
            hi = s
    return t_j + t_a + hi


def pre_signal_time(t_touch: float, r79: "R79Limits") -> float:  # noqa: F821
    """T_pre = max(t_lat_min, t_signal_min - t_touch) (§2.3.6, §4.1 "T_pre, t_touch"): indicator-on to
    lateral-movement start in the fastest C7 change. The movement may start t_lat_min after the signal
    (R79 §5.6.4.6.4) and the footprint must reach the boundary no earlier than t_signal_min after it
    (§5.6.4.6, manoeuvre start = boundary touch, para. 2.4.17)."""
    return max(float(r79.t_lat_min), float(r79.t_signal_min) - float(t_touch))


def lock_accel(v: float, steer) -> float:
    """v^2 / R_min(v), R_min(v) = L_eff(v) / tan(max_delta): the lateral acceleration at full lock (the steering
    lock caps a move's acceleration at low speed, where it is below the regime's bound). inf without a
    max_delta (no lock identified)."""
    md = getattr(steer, "max_delta", None)
    if md is None or not float(md) > 0.0:
        return math.inf
    av = abs(float(v))
    return av * av * math.tan(float(md)) / float(steer.L_eff(av))


def _lock_accel_L(av: float, steer, L) -> float:
    """lock_accel at |v| = av with L = L_eff(av)."""
    md = getattr(steer, "max_delta", None)
    if md is None or not float(md) > 0.0:
        return math.inf
    return av * av * math.tan(float(md)) / L


def _j_avail_at(av: float, a: float, kappa: float, steer, u_lim, L) -> float:
    return 0.0 if av == 0.0 else _j_avail_L(av, a, kappa, steer, u_lim, L)


def _L_eff_shared(av: float, steer):
    """L_eff(av) for lock_accel and j_avail together (lateral_limits), or None when neither reads it (no lock
    angle and av = 0)."""
    md = getattr(steer, "max_delta", None)
    if av == 0.0 and (md is None or not float(md) > 0.0):
        return None
    return float(steer.L_eff(av))


def lateral_limits(regime: str, v: float, steer, r79: "R79Limits", *, kappa: float = 0.0,  # noqa: F821
                   u_lim: float | None = None) -> tuple[float | None, float]:
    """(a_lat, jerk) of the C7 lateral limits by road regime (§2.3.3, §2.3.7), at u_lim (§2.3.1 L4):
    "r79": a = min(r79.a_lat_move, v^2/R_min), jerk = min(r79.jerk_avg, j_avail(v, a, kappa)) (L);
    "general": a = min(a_y,valid(v), v^2/R_min), jerk = j_avail(v, a, kappa) (C5 and the input range, I).
    v^2/R_min = lock_accel(v): the steering lock. `steer`: the rig's steering model (rig.RigSteering).
    `kappa` (keyword): lane curvature, 1/m. `u_lim` (keyword): the input bound when the caller holds a
    tighter one than the model's (ident.OnlineE1). A general-regime bound that is not verified (no E3
    a_y,valid) is returned as None with jerk 0: no change."""
    if regime not in ("r79", "general"):
        raise ValueError(f"unknown lane-change regime {regime!r} (lanegraph.lc_regime: 'r79' | 'general')")
    av = abs(float(v))
    if regime == "r79":
        L = _L_eff_shared(av, steer)
        a = min(float(r79.a_lat_move), _lock_accel_L(av, steer, L))
        return a, min(float(r79.jerk_avg), _j_avail_at(av, a, kappa, steer, u_lim, L))
    ayv = steer.a_y_valid_at(av)
    if ayv is None:
        return None, 0.0
    L = _L_eff_shared(av, steer)
    a = min(float(ayv), _lock_accel_L(av, steer, L))
    return a, _j_avail_at(av, a, kappa, steer, u_lim, L)


def lane_change_times(regime: str, v: float, W: float, w: float, e: float, steer,
                      r79: "R79Limits", *, kappa: float = 0.0,  # noqa: F821
                      u_lim: float | None = None) -> tuple[float, float, float]:
    """(T_pre, t_touch, T_lc) of the fastest C7 one-lane change at speed v on a road of this regime
    (§2.3.6): T_lc = lane_change_time(W, limits), t_touch = time_to_offset((W - w)/2 - e, limits, W=W),
    T_pre = pre_signal_time(t_touch). `w`: rig width bound (RigGeometry.w), `e`: footprint inflation;
    `kappa`, `u_lim` as in lateral_limits. Infinite times when the limits allow no move (unverified
    bound, v = 0)."""
    a, j = lateral_limits(regime, v, steer, r79, kappa=kappa, u_lim=u_lim)
    if a is None or not (a > 0.0 and j > 0.0):
        return math.inf, math.inf, math.inf
    d = 0.5 * (float(W) - float(w)) - float(e)
    if not 0.0 <= d <= 0.5 * float(W):
        raise ValueError("the inflated footprint does not fit the lane: (W - w)/2 - e must be in [0, W/2]")
    t_touch = time_to_offset(d, a, j, W=W)
    return pre_signal_time(t_touch, r79), t_touch, lane_change_time(W, a, j)


def min_shift_length(W: float, R_min: float) -> float:
    """X_min = sqrt(W (4 R_min - W)) (§2.4.4 floors): the shortest one-lane shift of the tractor's rear
    axle on two opposite arcs of the minimum radius, each turning by phi with 2 R (1 - cos phi) = W, the
    length being 2 R sin phi. Defined for 0 < W <= 2 R_min (phi <= 90 degrees)."""
    if not (W > 0.0 and R_min > 0.0 and W <= 2.0 * R_min):
        raise ValueError("need 0 < W <= 2 R_min")
    return math.sqrt(float(W) * (4.0 * float(R_min) - float(W)))


def lon_columns(choices, n_t: int, n_b: int, pending_t=(), pending_b=()) -> np.ndarray:
    """The (N, 2) `lon` argument of rig.step for a plan of N level choices (§2.3.1 L2, §3.2): column 0 at
    step k is the level whose throttle command leaves its pure delay then, choices[k - n_t]; column 1 is
    choices[k - n_b] for the brake / parking channel. Before that, the root pipe: `pending_t` /
    `pending_b` hold the n_c commands already sent (oldest first)."""
    choices = [int(c) for c in choices]
    pt, pb = [int(c) for c in pending_t], [int(c) for c in pending_b]
    if len(pt) != n_t or len(pb) != n_b:
        raise ValueError("the root pipes must hold n_t and n_b commands")
    t_seq, b_seq = pt + choices, pb + choices
    N = len(choices)
    return np.array([t_seq[:N], b_seq[:N]], dtype=int).T.reshape(N, 2)


# ==================================================================================== steering levels
def steer_bootstrap(steer) -> dict[str, bool]:
    """Which E1 quantities are the doc's stand-ins (True) rather than published by ident (§2.3.1 L4):
    u_lim = 1 without SteeringModel.u_lim_at, h1 = 0.5 k without SteeringModel.h1_at. For the plan log."""
    return {"u_lim": not callable(getattr(steer, "u_lim_at", None)),
            "h1": not callable(getattr(steer, "h1_at", None))}


def u_lim_at(v: float, steer: "ident.SteeringModel", online: "ident.OnlineE1 | None" = None) -> float:  # noqa: F821
    """u_lim(v), the input bound of C5 (§2.3.1 L4 "Rule"): min(steer.u_lim_at(v), online.u_lim_at(v)); each
    is the actuator range 1 while it is not published (or returns None), and the result never exceeds 1."""
    av = abs(float(v))
    out = _U_ACTUATOR
    for src in (steer, online):
        fn = getattr(src, "u_lim_at", None) if src is not None else None
        val = fn(av) if callable(fn) else None
        if val is not None:
            out = min(out, float(val))
    return out


def u_cov_at(v: float, steer) -> float:
    """u_cov(v), the E1 coverage (SteeringModel.u_valid_at, median rule): a step with |u| > u_cov is flagged
    `extrapolated`; it never bounds a plan (§2.3.3 "Input bound"). 0 for a model without coverage (no
    input is covered by evidence, so every step is flagged)."""
    fn = getattr(steer, "u_valid_at", None)
    val = fn(abs(float(v))) if callable(fn) else None
    return 0.0 if val is None else float(val)


def h95_at(v: float, steer) -> float:
    """h95(v), the 95 % half-band of the E1 delta-rate residual (rad/s, §2.3.3), from SteeringModel.h95_at."""
    fn = getattr(steer, "h95_at", None)
    val = fn(abs(float(v))) if callable(fn) else None
    if val is None:
        raise ValueError("the steering model publishes no h95 (E1 coverage, steering.json 'coverage'): u_d and "
                         "the centred set are undefined (§2.3.3, §2.3.6)")
    return float(val)


def h1_at(v: float, steer) -> float:
    """h1(v) (rad/s per unit |u|), the |u| slope of the E1 residual half-band, for e_drift (§2.3.1 L4,
    §2.3.6 "Delay and drift"): SteeringModel.h1_at(v), else the bootstrap 0.5 k(v)."""
    av = abs(float(v))
    fn = getattr(steer, "h1_at", None)
    val = fn(av) if callable(fn) else None
    return _H1_PER_K_BOOTSTRAP * float(steer.k(av)) if val is None else float(val)


def steer_levels(v: float, steer: "ident.SteeringModel", r79_intent: bool,  # noqa: F821
                 r79: R79Limits, *, online=None) -> SteerLevels:
    """The steering levels of speed v (§2.3.3): u_lim = u_lim_at(v) (C5 bound), u_cov = the E1 coverage
    (flag only), u_d = h95(v)/k(v), the finest change the model can tell apart; with an r79 intent
    u_J = j_R79 L_eff(v) / (v^2 k(v)), j_R79 = r79.jerk_avg, the largest change from u_0 keeping the
    instantaneous lateral jerk v^2 |delta'|/L_eff <= j_R79 (which bounds the 0.5 s average too). At v = 0
    no steering produces lateral jerk, so there is no jerk level (u_J = None). `online` (keyword,
    addition to §3.3): ident.OnlineE1, whose failed bins lower u_lim. Evaluate per row with
    SteerLevels.levels(delta, k(v), c(v))."""
    av = abs(float(v))
    k = float(steer.k(av))
    if not k > 0.0:
        raise ValueError(f"steering gain k({av}) = {k} must be positive")
    u_J = None
    if r79_intent and av > 0.0:
        u_J = float(r79.jerk_avg) * float(steer.L_eff(av)) / (av * av * k)
    return SteerLevels(u_lim=u_lim_at(av, steer, online), u_cov=u_cov_at(av, steer), u_d=h95_at(av, steer) / k,
                       u_J=u_J)


def _delta_ss(v: float, kappa: float, steer) -> float:
    """Steady wheel angle on a lane of curvature kappa (1/m, left positive): psi1' = v tan(delta)/L_eff
    = v kappa (§2.3.1), so delta_ss = atan(L_eff(v) kappa)."""
    return math.atan(float(steer.L_eff(abs(float(v)))) * float(kappa))


def j_avail(v: float, a: float, kappa: float, steer: "ident.SteeringModel", *,  # noqa: F821
            u_lim: float | None = None) -> float:
    """Lateral jerk (m/s^3) the input range guarantees in both directions (§2.3.3 "Available jerk"), over a
    profile whose lateral acceleration (beyond the lane's) stays within a:
        j_avail = v^2 (k u_lim - |c| (|delta_ss(kappa)| + atan(L_eff |a| / v^2))) / L_eff.
    delta' = -k u - c delta with |u| <= u_lim ranges over [-k u_lim - c delta, k u_lim - c delta], so
    k u_lim - |c delta| is guaranteed both ways; the largest |delta| on the profile is the lane's steady
    angle plus the angle of the move's acceleration. This is the doc's formula for kappa >= 0 and c >= 0;
    the absolute values make it hold for a move towards either side of a curve of either sign (and for
    E1's c < 0 fit at v = 0). 0 when no jerk is guaranteed (v = 0). `u_lim` (keyword, addition to §3.3):
    a tighter bound than the model's (ident.OnlineE1); default u_lim_at(v, steer)."""
    av = abs(float(v))
    if av == 0.0:
        return 0.0
    return _j_avail_L(av, a, kappa, steer, u_lim, float(steer.L_eff(av)))


def _j_avail_L(av: float, a: float, kappa: float, steer, u_lim, L: float) -> float:
    """j_avail at |v| = av > 0 with L = L_eff(av) (also delta_ss's: atan(L_eff(av) kappa))."""
    k, c = float(steer.k(av)), float(steer.c(av))
    ul = u_lim_at(av, steer) if u_lim is None else float(u_lim)
    delta = abs(math.atan(L * float(kappa))) + math.atan(L * abs(float(a)) / (av * av))
    return max(0.0, av * av * (k * ul - abs(c) * delta) / L)


# ======================================================================================= centred set
def _j_r(v: float, steer) -> float:
    """j_r = v^2 k u_d / L_eff = v^2 h95 / L_eff: the chain jerk of the finest change (§2.3.6 item 1)."""
    av = abs(float(v))
    return av * av * h95_at(av, steer) / float(steer.L_eff(av))


def centred(x: tuple[float, float, float], d_T: float, v: float, steer: "ident.SteeringModel",  # noqa: F821
            dt_r: float) -> bool:
    """x = (d, d', d'') in C(v) (§2.3.6 item 1 "Target set"): the box one decision step of the finest change
    spans around the target (d_T, 0, 0), |d - d_T| <= j_r dt_r^3/6, |d'| <= j_r dt_r^2/2, |d''| <= j_r dt_r,
    j_r = v^2 k u_d / L_eff. Within one step a state in C cannot be told apart from the target."""
    j = _j_r(v, steer)
    h = float(dt_r)
    return (abs(float(x[0]) - float(d_T)) <= j * h ** 3 / 6.0 and abs(float(x[1])) <= j * h * h / 2.0
            and abs(float(x[2])) <= j * h)


def centred_margin(v: float, steer, dt_r: float, geom) -> float:
    """e_C(v) = j_r dt_r^3/6 + l_max j_r dt_r^2/(2 v) (§2.3.6 item 2): the largest footprint offset between a
    state of C and the target set, for a start anywhere in C (added to e in the tube's C1). l_max = the
    largest distance of a tractor corner ahead of or behind the rear axle, max(tractor_front,
    tractor_rear): a heading error psi_e = d'/v <= j_r dt_r^2/(2 v) moves it by l_max psi_e. Computed as
    l_max v h95 dt_r^2 / (2 L_eff), which is finite at v = 0 (e_C = 0 there)."""
    av, h = abs(float(v)), float(dt_r)
    L, h95 = float(steer.L_eff(av)), h95_at(av, steer)
    l_max = max(float(geom.tractor_front), float(geom.tractor_rear))
    return av * av * h95 / L * h ** 3 / 6.0 + l_max * av * h95 * h * h / (2.0 * L)


# ==================================================================================== lateral step
def _three_step(e: float, v: float, a: float, h: float) -> tuple[float, float, float]:
    """The unique jerks (j0, j1, j2), each held for h, taking the triple integrator from (e, v, a) to
    (0, 0, 0): x_3 = A^3 x + [A^2 B, A B, B] j = 0 with A^n B = (h^3 (3n^2 + 3n + 1)/6, h^2 (2n + 1)/2, h),
    solved in closed form (rows a, v, e give S = j0 + j1 + j2, 5 j0 + 3 j1 + j2, 19 j0 + 7 j1 + j2). Expanded:
    j0 = -e/h^3 - 2 v/h^2 - 11 a/(6 h), j1 = 2 e/h^3 + 3 v/h^2 + 7 a/(6 h), j2 = -e/h^3 - v/h^2 - a/(3 h), and
    d'' at the step ends a1 = -e/h^2 - 2 v/h - 5 a/6, a2 = e/h^2 + v/h + a/3."""
    r_e, r_v, r_a = -(e + 3.0 * h * v + 4.5 * h * h * a), -(v + 3.0 * h * a), -a
    P, Q, R = r_a / h, 2.0 * r_v / (h * h), 6.0 * r_e / h ** 3
    j0 = (R - 3.0 * Q + 2.0 * P) / 6.0
    j1 = (Q - P - 4.0 * j0) / 2.0
    return j0, j1, P - j0 - j1


def _three_step_ok(js, a: float, H: float, A: float, J: float, tol: float = 0.0, e: float = 0.0,
                   v: float = 0.0) -> bool:
    """The three jerks held for H each respect |j| <= J, and d'' at the block ends |d''| <= A (d'' is linear in
    between). `tol` > 0 (continuing checks of a plan already taken): the rounding allowance tol times the
    magnitudes the jerks and accelerations are computed from, |e|/H^3 + |v|/H^2 + |a|/H and |e|/H^2 + |v|/H +
    |a| (pass e, v)."""
    a1 = a + js[0] * H
    Jt = J + tol * (J + abs(e) / H ** 3 + abs(v) / H ** 2 + abs(a) / H)
    At = A + tol * (A + abs(e) / H ** 2 + abs(v) / H + abs(a))
    return all(abs(j) <= Jt for j in js) and abs(a1) <= At and abs(a1 + js[1] * H) <= At


def _in_three_step_set(e: float, v: float, a: float, h: float, A: float, J: float) -> bool:
    return _three_step_ok(_three_step(e, v, a, h), a, h, A, J)


def _stretch_bound(e: float, v: float, a: float, H: float) -> tuple[float, float]:
    """Upper bounds (on |j|, on |d''| at the block ends) of the three-step transfer at block length H from any
    state with |e|, |d'|, |d''| at most e, v, a (>= 0), by the triangle inequality on the expanded jerks and
    accelerations of _three_step (componentwise maxima of the coefficients): |j| <= 2 e/H^3 + 3 v/H^2 + 11
    a/(6 H), |d''| <= max(a, e/H^2 + 2 v/H + 5 a/6). Both decrease in H and increase in e, v, a."""
    return 2.0 * e / H ** 3 + 3.0 * v / H ** 2 + 11.0 * a / (6.0 * H), max(a, e / H ** 2 + 2.0 * v / H + 5.0 * a / 6.0)


def _stretch_m(e: float, v: float, a: float, A: float, J: float, h: float) -> int:
    """The block count m of the stretched three-step (§2.3.6 item 4, rd25): the smallest m >= 1 whose
    _stretch_bound at H = m h respects J and A, for magnitudes e, v, a (a <= A). It exists: with s = A - 5 a/6
    > 0, every term is at most its share at H_cap = max((6 e/J)^(1/3), (9 v/J)^(1/2), 11 a/(2 J), (2 e/s)^(1/2),
    4 v/s) (each jerk term <= J/3, e/H^2 and 2 v/H <= s/2), so m_cap = ceil(H_cap/h) qualifies; the predicate is
    monotone in m, and the integer bisection over [1, m_cap] takes ceil(log2 m_cap) steps."""
    s = A - 5.0 * a / 6.0
    if not (s > 0.0 and J > 0.0):
        raise ValueError(f"no stretched three-step: |d''| = {a} needs A > 5|d''|/6 (A = {A}) and J > 0")
    H_cap = max((6.0 * e / J) ** (1.0 / 3.0), math.sqrt(9.0 * v / J), 5.5 * a / J, math.sqrt(2.0 * e / s),
                4.0 * v / s, h)

    def ok(m):
        jb, ab = _stretch_bound(e, v, a, m * h)
        return jb <= J and ab <= A

    hi = max(1, math.ceil(H_cap / h))
    if not ok(hi):                     # the closed form holds in exact arithmetic; one more block absorbs rounding
        hi += 1
        if not ok(hi):
            raise RuntimeError(f"guard:defect _stretch_m: m_cap = {hi} infeasible (e={e}, v={v}, a={a}, A={A}, "
                               f"J={J}, h={h})")
    if ok(1):
        return 1
    lo = 1                             # ok(lo) false, ok(hi) true
    for _ in range((hi - lo).bit_length()):
        if hi - lo <= 1:
            break
        mid = (lo + hi) // 2
        if ok(mid):
            hi = mid
        else:
            lo = mid
    return hi


def _steps_to(T: float, h: float) -> int:
    """The smallest k >= 0 with k h >= T in floating point (the follower's step at which the profile has ended):
    ceil(T/h), corrected by one where the division rounded across an integer."""
    k = max(0, math.ceil(T / h))
    if k * h < T:
        k += 1
    elif k >= 1 and (k - 1) * h >= T:
        k -= 1
    return k


# D (rd33): rounded operations per follower step on the longest path, on quantities bounded by the chain's
# magnitudes: 22 (_advance's d component, the profile's d'' at the step end, the mean jerk and its product),
# rounded up to 32; the accumulated relative error is gamma_n <= n EPS while n EPS <= 1/2.
_FOLLOW_OPS = 32


def _residual_box(p: "LatProfile", K: int, h: float) -> tuple[float, float, float]:
    """Bounds (E_d, E_v, E_a) on |e|, |d'|, |d''| after K steps that follow the profile p with the per-step mean
    jerk (§2.3.6 item 4 "A route to the proof", rd25). Exact arithmetic: d'' equals the profile's at every step
    end (by induction, the mean jerk reproduces it), so it is 0 after K steps (K h >= T: the profile has
    ended). On a step the profile's jerk has switches of signed sizes dj_i at s_i in (0, h) from the step's
    start; the linear d'' of the mean jerk minus the profile's is the sum over i of dj_i times the linear
    interpolation of the ramp (t - s_i)_+ minus the ramp, which is >= 0 and integrates to dj_i s_i (h - s_i)/2
    in d' and dj_i s_i (h - s_i)(2 h - s_i)/6 in d (extremes over s of h^2/8 and h^3/(9 sqrt 3) per unit dj);
    d'' is exact. In the chain a residual (dd, dv, 0) at the end of step k is (dd + dv (K - k - 1) h, dv, 0) at
    step K. So the state after K steps is exactly the signed sum of these, (e_K, v_K, 0). The switches are the
    profile's segment boundaries in (0, T] (its jerk becomes 0 at T), at most 6 (pre-segment and five
    segments). Rounding (rd33): r = _FOLLOW_OPS (K + 1) EPS, E_d = |e_K| + r (M_d + M_v T + M_a T^2) (a d'
    rounding carried over the profile time T into d, and a d'' rounding through d' into d), E_v = |v_K| + r (M_v
    + M_a T), E_a = r M_a, with M_d, M_v, M_a the chain's magnitudes."""
    e_K = v_K = 0.0
    t, jprev = 0.0, None
    bounds = []
    for tau, j in p.segments:
        if jprev is not None and j != jprev:
            bounds.append((t, j - jprev))
        t += tau
        jprev = j
    if jprev is not None and jprev != 0.0:
        bounds.append((p.T, -jprev))
    for ts, dj in bounds:
        k = min(int(ts // h), K - 1)
        s = ts - k * h
        if not 0.0 < s < h:
            continue
        cv = dj * s * (h - s) / 2.0
        v_K += cv
        e_K += dj * s * (h - s) * (2.0 * h - s) / 6.0 + cv * (K - k - 1) * h
    T = K * h
    A_ = max(p.a_lim, abs(p.ddd0))
    M_d = abs(p.d0 - p.d_T) + (abs(p.dd0) + A_ * T) * T + A_ * T * T + p.j_lim * T ** 3
    M_v = abs(p.dd0) + A_ * T + p.j_lim * T * T
    M_a = A_ + p.j_lim * T
    r = _FOLLOW_OPS * (K + 1) * _EPS
    return abs(e_K) + r * (M_d + M_v * T + M_a * T * T), abs(v_K) + r * (M_v + M_a * T), r * M_a


# _box_m's rounding allowance: at block length H from a state (e, v, a), every jerk _three_step computes is within
# _BOX_ERR_C gamma_11 M_j of its exact value, M_j = |e|/H^3 + |v|/H^2 + |a|/H, and each block-end d'' of
# _three_step_ok within _BOX_ERR_C gamma_11 H M_j (the operation count is in _box_m's docstring: 108 and 116, rounded
# up to a power of two).
_BOX_ERR_C = 128.0


def _box_corners_ok(E_d: float, E_v: float, E_a: float, A: float, J: float, H: float) -> bool:
    """The box test of _box_m at block length H: the three-step transfer is feasible from all 8 corners."""
    return all(_three_step_ok(_three_step(se * E_d, sv * E_v, sa * E_a, H), sa * E_a, H, A, J)
               for se in (1.0, -1.0) for sv in (1.0, -1.0) for sa in (1.0, -1.0))


def _box_m(E_d: float, E_v: float, E_a: float, A: float, J: float, h: float) -> int:
    """The smallest m <= _stretch_m(E_d, E_v, E_a) whose three-step transfer at H = m h is feasible from every
    state of the box |e| <= E_d, |d'| <= E_v, |d''| <= E_a: for fixed H the jerks and block-end accelerations
    are linear in the state, so the feasible states form a convex polytope and the box is inside iff its 8
    corners are (_box_corners_ok, as computed). _stretch_m's m qualifies (its bound holds over the box).

    The result is the first m in 1, 2, ..., m_tri - 1 whose computed corner test passes (else m_tri), exactly as a
    scan over m gives, but found without the scan (OF38: near zero authority m_tri reaches 10^6 and more):
      * Exact values. Over the box the largest |j0|, |j1|, |d''| at the first block end are, at the corner that
        aligns the signs (_three_step's expanded forms), J0 = E_d/H^3 + 2 E_v/H^2 + 11 E_a/(6 H), J1 = 2 E_d/H^3 +
        3 E_v/H^2 + 7 E_a/(6 H), A1 = E_d/H^2 + 2 E_v/H + 5 E_a/6, each non-increasing in H; H = fl(m h) is
        non-decreasing in m.
      * Rounding of the corner test (u = EPS/2, gamma_n = n u/(1 - n u)). _three_step: r_e 5 roundings, r_v 3, P 1,
        Q 2 more, R 6 more (h**3 counted as 4: pow within 2 ulp); with |R| <= 27 M_j, |Q| <= 6 M_j, |P| <= M_j the
        errors are <= 18.7 (j0), 60.1 (j1), 107.9 (j2) gamma_11 M_j; _three_step_ok's block-end d'' (one product,
        one sum each, |a1| <= 8.84 H M_j, |j1| <= 19.2 M_j) <= 27.6 and 115.8 gamma_11 H M_j. So <= _BOX_ERR_C
        gamma_11 times M_j (jerks) or H M_j (d''); M_j <= J0, J1 and H M_j <= 6/5 A1 (coefficientwise), so the
        error is <= c times the exact value at the aligned corner, c = 6/5 _BOX_ERR_C gamma_11.
      * Certified out: J0/J, J1/J or A1/A, evaluated in floating point (<= 8 roundings each: gamma_10), above
        1 + 2 (c + gamma_10) means the exact ratio exceeds 1/(1 - c), so that corner's computed value exceeds the
        limit and the computed test fails, at this m and at every smaller m (the ratio only grows as H falls).
      * So a bisection for the last certified-out m (lo; at most bit_length(m_tri) evaluations, each a few flops)
        skips only m whose computed test fails, and the scan from lo + 1 meets the same first pass as the full
        scan. The scan runs over the rounding band where neither the certificate nor the pass is decided: the
        ratio falls by a relative 3 c (about 6e-13) or less over it, i.e. a relative band in H of at most that
        over the ratio's log-slope (>= 1 for J0, J1; >= (A1 - 5 E_a/6)/A1 >= 1/6 for A1 at A1 = A, as E_a <= A, the
        precondition of _stretch_m): a relative band in m of about 4e-12, so one or two m below 10^11."""
    m_tri = _stretch_m(E_d, E_v, E_a, A, J, h)
    if m_tri <= 1:
        return m_tri
    u = _EPS / 2.0
    g11, g10 = 11.0 * u / (1.0 - 11.0 * u), 10.0 * u / (1.0 - 10.0 * u)
    above = 1.0 + 2.0 * (1.2 * _BOX_ERR_C * g11 + g10)

    def certified_out(m: int) -> bool:
        H = m * h
        j0 = E_d / H ** 3 + 2.0 * E_v / (H * H) + 11.0 * E_a / (6.0 * H)
        j1 = 2.0 * E_d / H ** 3 + 3.0 * E_v / (H * H) + 7.0 * E_a / (6.0 * H)
        a1 = E_d / (H * H) + 2.0 * E_v / H + 5.0 * E_a / 6.0
        return max(j0 / J, j1 / J, a1 / A) > above

    lo, hi = 0, m_tri                  # certified_out(lo) (or lo = 0); hi = m_tri or not certified_out(hi)
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if certified_out(mid):
            lo = mid
        else:
            hi = mid
    for m in range(lo + 1, m_tri):
        if _box_corners_ok(E_d, E_v, E_a, A, J, m * h):
            return m
    return m_tri


class LatPlan:
    """The rd25 construction's memory for `lateral_step(..., plan=)` (§2.3.6 item 4 "Constant speed: the chain's
    step bound"): the profile planned at the last re-plan, the steps taken since, the phase ("main": follow the
    profile with the per-step mean jerk; "clean": the stretched three-step of the residual; "three": the
    three-step transfer; "done": at the target) and the bound n_ub (lateral_step's steps from the re-plan's
    state, n_lat_ub). Create one per rollout (LatPlan()) and pass it to every lateral_step call of that rollout.
    It re-plans only when the state leaves what the bound was proven for: d_T or dt_r changed, a_lim fell below
    the plan's, a jerk of the plan exceeds the current j_lim (beyond rounding), or the state at the end of the
    profile is outside the residual box (on the exact plant). A j_lim that changes but still admits the plan's
    jerks keeps the plan."""

    __slots__ = ("key", "A", "J", "p", "k", "phase", "K", "box", "m_ub", "n_ub", "m", "js", "end")

    def __init__(self) -> None:
        self.key = None
        self.phase = None

    def __repr__(self) -> str:
        return f"LatPlan(phase={self.phase}, k={getattr(self, 'k', None)}, n_ub={getattr(self, 'n_ub', None)})"


def _plan_from(plan: LatPlan, e: float, v: float, a: float, A: float, J: float, h: float, key) -> None:
    """Re-plan from (e, v, a) (target at 0): the phase and the proven bound n_ub (n_lat_ub's construction)."""
    plan.key, plan.k, plan.A, plan.J = key, 0, A, J
    if e == 0.0 and v == 0.0 and a == 0.0:
        plan.phase, plan.n_ub, plan.end = "done", 0, 0
        return
    if _in_three_step_set(e, v, a, h, A, J):
        plan.phase, plan.n_ub, plan.end = "three", 3, 3
        return
    p = lateral_profile(e, v, a, 0.0, A, J)
    K = _steps_to(p.T, h)
    box = _residual_box(p, K, h)
    m_ub = _box_m(*box, A, J, h)
    plan.phase, plan.p, plan.K, plan.box, plan.m_ub = "main", p, K, box, m_ub
    plan.n_ub = plan.end = K + 3 * m_ub


# P: relative rounding allowance of a continuing check (the plan's jerks and accelerations are computed from the
# rounded state; _FOLLOW_OPS rounded operations per step).
_PLAN_TOL = _FOLLOW_OPS * float(np.finfo(float).eps)


def _plan_step(plan: LatPlan, e: float, v: float, a: float, A: float, J: float, h: float, key) -> float:
    """One step of the construction (LatPlan) from (e, v, a), target at 0, at the current limits A, J."""
    if plan.phase is None or plan.key != key or A < plan.A:
        _plan_from(plan, e, v, a, A, J, h, key)
    elif plan.phase in ("main", "clean"):
        # re-plan when it is provably no worse: a fresh plan from here, whose proven end (n_lat_ub of this state,
        # counted from this step) is no later than the current plan's end, replaces it. Its first jerk is the
        # re-plan law's (the fresh profile's mean jerk); the guaranteed end never increases.
        cand = LatPlan()
        _plan_from(cand, e, v, a, A, J, h, key)
        if plan.k + cand.n_ub <= plan.end:
            for name in LatPlan.__slots__:
                if hasattr(cand, name):
                    setattr(plan, name, getattr(cand, name))
    for _ in range(2):                                      # at most one re-plan per step
        k = plan.k
        if plan.phase == "done" or (e == 0.0 and v == 0.0 and a == 0.0):
            plan.phase = "done"
            return _three_step(e, v, a, h)[0]               # at the target: the hold (jerk 0 to rounding)
        if plan.phase != "three" and k + 3 <= plan.end and _in_three_step_set(e, v, a, h, A, J):
            plan.phase, plan.end = "three", k + 3           # never later than the plan's end
        if plan.phase == "three":
            js = _three_step(e, v, a, h)
            if not _three_step_ok(js, a, h, A, J, _PLAN_TOL, e, v):
                _plan_from(plan, e, v, a, A, J, h, key)     # (exact plant) no longer a three-step state
                continue
            plan.k += 1
            if plan.k >= plan.end:
                plan.phase = "done"
            return max(-J, min(J, js[0]))
        if plan.phase == "main" and k >= plan.K:            # the profile has ended: the residual's transfer
            if abs(e) > plan.box[0] or abs(v) > plan.box[1] or abs(a) > plan.box[2]:
                _plan_from(plan, e, v, a, A, J, h, key)     # left the residual box (exact plant): re-plan
                continue
            m = _stretch_m(abs(e), abs(v), abs(a), A, J, h)
            for mm in range(1, m + 1):                      # the first m whose actual jerks are feasible (<= m)
                js = _three_step(e, v, a, mm * h)
                if _three_step_ok(js, a, mm * h, A, J):
                    break
            plan.phase, plan.m, plan.js, plan.end = "clean", mm, js, k + 3 * mm
        if plan.phase == "main":
            a_t = plan.p.state((k + 1) * h)[2]
            j = (a_t - a) / h
            if abs(j) > J + _PLAN_TOL * (J + (abs(a_t) + abs(a)) / h):   # off the profile, or j_lim fell: re-plan
                _plan_from(plan, e, v, a, A, J, h, key)
                continue
            plan.k += 1
            return max(-J, min(J, j))
        if plan.phase == "clean":
            j = plan.js[min((k - (plan.end - 3 * plan.m)) // plan.m, 2)]
            if abs(j) > J + _PLAN_TOL * (J + abs(plan.js[0]) + abs(plan.js[1]) + abs(plan.js[2])):  # j_lim fell
                _plan_from(plan, e, v, a, A, J, h, key)
                continue
            plan.k += 1
            if plan.k >= plan.end:
                plan.phase = "done"
            return max(-J, min(J, j))
    raise RuntimeError(f"guard:defect lateral_step plan: two re-plans in one step ({plan!r})")


def lateral_step(x: tuple[float, float, float], d_T: float, a_lim: float, j_lim: float, dt_r: float, *,
                 plan: LatPlan | None = None) -> float:
    """The step's chain jerk (§2.3.6 item 1 "Input per step"), held for dt_r.

    Without `plan` (re-plan every step): j0 of the three-step transfer to (d_T, 0, 0) when its three jerks
    respect |j| <= j_lim and d'' at the step ends respects |d''| <= a_lim (d'' is linear in between); otherwise
    the profile's mean jerk over the step, (d''_profile(dt_r) - d'')/dt_r, which reproduces the profile's d''
    at the step end. In the linear chain the transfer reaches the target exactly in three steps, and the target
    is then held (j = 0). This closed loop is not covered by n_lat_ub (rd25: its switch steps can re-plan
    without a proven bound).

    With `plan` (a LatPlan, one per rollout; rd25, §2.3.6 item 4): the construction n_lat_ub is proven for. It
    follows the profile planned at the last re-plan with the per-step mean jerk, then takes the residual to the
    target by the stretched three-step (three blocks of m steps of constant jerk, exact), and takes the
    three-step transfer wherever it applies and ends no later. Every step it re-plans when that is provably no
    worse: a fresh plan from the state whose proven end (n_lat_ub from here) is no later than the current
    plan's end replaces it, and its first jerk is the re-plan law's. It also re-plans when the state leaves
    what the bound was proven for (LatPlan). The guaranteed end never increases, so in the linear chain at
    constant limits it reaches the target within n_lat_ub(x) steps.

    With a_lim = 0 or j_lim = 0 (standstill: no lateral authority) the jerk is 0; steer_input's standstill rule
    then sets u."""
    h = float(dt_r)
    if not h > 0.0:
        raise ValueError("dt_r must be positive")
    d, dd, ddd = (float(q) for q in x)
    A, J = float(a_lim), float(j_lim)
    if not (A >= 0.0 and J >= 0.0):
        raise ValueError("a_lim and j_lim must be non-negative")
    if A == 0.0 or J == 0.0:            # no lateral authority (standstill: j_avail = 0, lock_accel = 0)
        if plan is not None:
            plan.phase = None
        return 0.0
    if plan is not None:
        return _plan_step(plan, d - float(d_T), dd, ddd, A, J, h, (float(d_T), h))
    js = _three_step(d - float(d_T), dd, ddd, h)
    if _three_step_ok(js, ddd, h, A, J):
        return js[0]
    p = lateral_profile(d, dd, ddd, d_T, A, J)
    return (p.state(h)[2] - ddd) / h


def n_lat_ub(x: tuple[float, float, float], d_T: float, a_lim: float, j_lim: float, dt_r: float) -> int:
    """A proven upper bound on lateral_step's steps to the target (d_T, 0, 0) in the linear chain at constant
    limits, for the construction (lateral_step with a LatPlan, which n_lat runs) (§2.3.6 item 4 "Constant
    speed: the chain's step bound", rd25). It replaces ceil(T_lat/dt_r) + 4 and 4 ceil(T/dt_r) + 4 as n_lat's
    n_max. 0 at the target; 3 in the three-step set; otherwise K + 3 m.

    Proof. Let e = d - d_T, h = dt_r, A = a_lim > 0, J = j_lim > 0, and P = lateral_profile(x) (time T, jerk
    piecewise constant in [-J, J], |d''| <= A after its pre-segment; at most 6 jerk switches in (0, T]).
    1. Main phase, K = the smallest k with k h >= T steps (_steps_to). The step's jerk is the mean of P's over
       the step, so |j| <= J, and d'' at each step end equals P's (induction), hence |d''| <= A there and in
       between (linear), and d'' = 0 after K steps (P has ended: target state). The state after K steps is the
       residual (e_K, v_K, 0) with |e_K| <= E_d, |v_K| <= E_v, |a_K| <= E_a (_residual_box: the exact per-switch
       residual of a step, s (h - s)/2 dj in d' and s (h - s)(2 h - s)/6 dj in d, carried to step K, plus the
       rounding of K steps).
    2. Residual phase: the stretched three-step, the three-step transfer at block length H = m h, each jerk held
       for m steps. The jerks are piecewise constant on the step grid, so following them leaves no residual:
       the state reaches the target after exactly 3 m steps. m = _box_m(E_d, E_v, E_a), the first m feasible at
       the box's 8 corners (hence over the box: linear constraints at fixed H), found within _stretch_m's m,
       which the triangle bound _stretch_bound makes feasible over the box. The plan's own m (the first m
       whose jerks are feasible from the actual residual) is at most it.
    3. Where the three-step transfer applies at step k with k + 3 <= K + 3 m, the plan takes it: exact, three
       steps, no later than the bound. A fresh plan replaces the current one only when its end (steps taken +
       this bound from the current state, by 1-2 applied there) is no later, so the guaranteed end is
       non-increasing. In the chain at constant limits no other re-plan condition arises (the state is the
       plan's to rounding, the mean jerk is within J, the residual is inside the box).
    So the target is reached within K + 3 m steps. The counts inside are proven too: _steps_to corrects one
    rounding, _stretch_m bisects integers over [1, m_cap] with m_cap in closed form; nothing iterates to a
    nominal multiple. With A = 0 or J = 0 off the target no motion is possible: ValueError (no finite bound)."""
    h = float(dt_r)
    A, J = float(a_lim), float(j_lim)
    if not (h > 0.0 and A >= 0.0 and J >= 0.0):
        raise ValueError("dt_r must be positive, a_lim and j_lim non-negative")
    e, v, a = float(x[0]) - float(d_T), float(x[1]), float(x[2])
    if e == 0.0 and v == 0.0 and a == 0.0:
        return 0
    if A == 0.0 or J == 0.0:
        raise ValueError("no lateral authority (a_lim = 0 or j_lim = 0): the chain cannot move, no finite bound")
    plan = LatPlan()
    _plan_from(plan, e, v, a, A, J, h, None)
    return int(plan.n_ub)


def n_lat(x: tuple[float, float, float], d_T: float, a_lim: float, j_lim: float, dt_r: float,
          n_max: int) -> int | None:
    """N_lat(x) (§2.3.6 item 1, rd25): lateral_step's steps to the target in the linear chain at these limits,
    for the construction (lateral_step with a LatPlan), rolled out in closed form until it takes the three-step
    transfer (then 3 more steps) or ends its residual transfer; 0 at the target. None when that is beyond n_max
    (n_max = n_lat_ub(...): reaching it without the target is the defect guard:defect, not a verdict)."""
    h = float(dt_r)
    e, v, a = float(x[0]) - float(d_T), float(x[1]), float(x[2])
    if e == 0.0 and v == 0.0 and a == 0.0:
        return 0
    if a_lim == 0.0 or j_lim == 0.0:
        return None
    plan = LatPlan()
    for n in range(int(n_max) + 1):
        if plan.phase == "done":
            return n
        if plan.phase in ("three", "clean"):            # exact from here: the plan's end, counted from the start
            end = n - plan.k + plan.end
            return end if end <= n_max else None
        j = lateral_step((e, v, a), 0.0, a_lim, j_lim, h, plan=plan)
        e, v, a = _advance(e, v, a, j, h)
    return None


def delta_lim(v: float, steer) -> float:
    """delta_lim(v) = min(delta_max, the C5 angle atan(L_eff a_y,valid / v^2)) (§2.3.5 "e_swing"): the tightest
    admissible wheel angle; at standstill the C5 angle is pi/2, so delta_max. ValueError when neither bounds it."""
    av = abs(float(v))
    md = getattr(steer, "max_delta", None)
    out = float(md) if md is not None and float(md) > 0.0 else math.inf
    ayv = steer.a_y_valid_at(av) if callable(getattr(steer, "a_y_valid_at", None)) else None
    if ayv is not None and av > 0.0:
        out = min(out, math.atan(float(steer.L_eff(av)) * float(ayv) / (av * av)))
    if not out < math.inf:
        raise ValueError("no steering lock (max_delta) identified: delta_lim is unbounded at standstill (E2)")
    return out


def recovery_turn(e: float, psi_e: float, R_min: float) -> int:
    """WITHDRAWN (rd17, decision): the standstill target is delta_ss (steer_input), and no caller
    remains; kept while §3.3 lists it, with a DeprecationWarning.
    Turn sign (+1 left, -1 right, 0 none) of the first arc of the shortest forward path with turn radius
    >= R_min from offset e = d - d_T and heading error psi_e (lane frame, left positive) to the target line
    with its heading (Dubins to a line, §2.3.5 D_rec). Free arrival point: transversality makes the line-wise
    costate 0, so a straight segment is singular only perpendicular to the line, and the path is
    arc - (perpendicular straight) - arc, the arcs at R_min. The straightening arc alone ends at
    e' = e + sign(psi_e) R_min (1 - cos psi_e); the first arc turns towards the line from e' (the second arc
    turns back), -sign(e'), or is that straightening arc, -sign(psi_e), when e' = 0."""
    warnings.warn("actions.recovery_turn is withdrawn (rd17): the standstill target is delta_ss (steer_input)",
                  DeprecationWarning, stacklevel=2)
    e, psi = float(e), float(psi_e)
    ep = e + math.copysign(2.0 * float(R_min) * math.sin(0.5 * psi) ** 2, psi) if psi != 0.0 else e
    if ep != 0.0:
        return -1 if ep > 0.0 else 1
    return 0 if psi == 0.0 else (-1 if psi > 0.0 else 1)


def _u_to(delta1: float, delta: float, k: float, c: float, h: float) -> float:
    """u held for h taking delta' = -k u - c delta from delta to delta1 exactly (unclipped)."""
    if c == 0.0:
        return -(delta1 - delta) / (k * h)
    em = math.expm1(-c * h)                               # e^(-c h) - 1, exact for small c h
    # delta1 - delta e^(-c h) as (delta1 - delta) - delta em: no cancellation, so a hold (delta1 = delta) gives
    # u_0 = -c delta/k to a few ulp
    return c * ((delta1 - delta) - delta * em) / (k * em)


def _lane_radius_factor(kappa: float, d: float) -> float:
    """1 - kappa d, the ratio of the reference point's path radius to the centreline's (> 0 on the lane's side of
    the centre of curvature)."""
    f = 1.0 - float(kappa) * float(d)
    if not f > 0.0:
        raise ValueError(f"offset d = {d} is at or beyond the centre of curvature (kappa = {kappa})")
    return f


def lane_accel(v: float, a: float, psi_e: float, d: float, delta: float, kappa: float,
               steer: "ident.SteeringModel") -> float:  # noqa: F821
    """The exact lane-frame lateral acceleration of the reference point, the tractor rear axle that the plant
    integrates (§2.3.6 item 1 "The exact lane-frame relation", rd21):
        d'' = a sin(psi_e) + v cos(psi_e) (v tan(delta)/L_eff(|v|) - kappa v cos(psi_e)/(1 - kappa d)),
    the time derivative of d' = v sin(psi_e) with psi_e' = v tan(delta)/L_eff - kappa s' and s' = v cos(psi_e)/
    (1 - kappa d). v signed, a = v' (the longitudinal model's acceleration at the state, §2.3.1 L2), psi_e the
    heading error to the lane (left positive), d the offset from the lane centreline (left positive), kappa the
    lane curvature there (left positive). The chain state is (d, v sin(psi_e), lane_accel(...)); the rd17 form
    v^2 (tan(delta)/L_eff - kappa) is its psi_e -> 0, a = 0 limit. One relation for the state passed to
    lateral_step, steer_input's step start and drift_jerk's held step."""
    v, a, pe = float(v), float(a), float(psi_e)
    L = float(steer.L_eff(abs(v)))
    cp = math.cos(pe)
    return a * math.sin(pe) + v * cp * (v * math.tan(float(delta)) / L
                                        - float(kappa) * v * cp / _lane_radius_factor(kappa, d))


def _chain_end(v: float, psi_e: float, d: float, dd: float, j: float, h: float) -> tuple[float, float, float]:
    """The chain's step (§2.3.6 item 1): d''_1 = d'' + j h, d'_1 = d' + (d'' + d''_1) h/2, d_1 = d + d' h +
    d'' h^2/2 + j h^3/6, from d' = v sin(psi_e). Returns (d''_1, d'_1, d_1)."""
    dd1 = dd + j * h
    ddot = v * math.sin(psi_e)
    return dd1, ddot + (dd + dd1) * h / 2.0, float(d) + ddot * h + dd * h * h / 2.0 + j * h ** 3 / 6.0


class _OutsideDomain(ValueError):
    """A chain step end outside the lane-frame domain |d'_1| < v1 (|sin(psi_e1)| >= 1). Internal: steer_input,
    drift_jerk and lateral_j_lim hold delta there (rd35) and never raise it."""


def _cos_from_sin(s: float) -> float:
    q = 1.0 - s * s
    if not q > 0.0:
        raise _OutsideDomain(f"chain step leaves the lane-frame domain: |sin(psi_e1)| = |d'_1/v_1| = {abs(s)} >= 1")
    return math.sqrt(q)


def _f2k(x: float) -> int:
    """The order-preserving integer key of a double (IEEE-754 bits, negated for negative values)."""
    b = struct.unpack("<q", struct.pack("<d", abs(x)))[0]
    return b if x >= 0.0 else -b


def _k2f(k: int) -> float:
    x = struct.unpack("<d", struct.pack("<q", abs(k)))[0]
    return x if k >= 0 else -x


def _wheel_at(dd1: float, ddot1: float, d1: float, v1: float, a1: float, kappa1: float, steer) -> float:
    """The wheel angle whose lane_accel at the step-end state (v1, a1, sin(psi_e1) = d'_1/v1, d_1, kappa1) is
    d''_1 (rd21): tan(delta_1) = L_eff(v1) ((d''_1 - a1 sin(psi_e1))/cos(psi_e1) + v1^2 kappa1 cos(psi_e1)/
    (1 - kappa1 d_1))/v1^2."""
    s1 = ddot1 / v1
    c1 = _cos_from_sin(s1)
    L1 = float(steer.L_eff(abs(v1)))
    return math.atan(L1 * ((dd1 - a1 * s1) / c1 + v1 * v1 * kappa1 * c1 / _lane_radius_factor(kappa1, d1))
                     / (v1 * v1))


# Computation only: Newton's method on the held step's scalar equation converges quadratically in forward
# travel (the derivative is 1 - a1 h/(2 v1) + O(psi_e1)); where it cannot start or finish inside the lane-frame
# domain within _HOLD_ITER iterations the held step is solved by bisection in sin(psi_e1) (_held_bisect,
# proven count), so the bound only selects the method.
_HOLD_ITER = 100
# P: bisection over the integer keys of the doubles in [-1, 1] (_f2k): their range 2 _f2k(1.0) < 2^63 halves to
# adjacent doubles in at most 63 + 1 steps.
_HOLD_BISECT = (2 * _f2k(1.0)).bit_length() + 1


def _held_step(v, v1, a, a1, psi_e, d, delta, kappa, kappa1, dt_r, steer) -> tuple[float, float, float]:
    """(d'', d''_1,hold, cos(psi_e1)) of the step with delta held (§2.3.6 item 1 "The drift is the held step",
    rd21): d''_1,hold = lane_accel(v1, a1, psi_e1, d_1, delta, kappa1) with psi_e1 and d_1 those of the chain's
    own step to d''_1,hold (_chain_end with j = (d''_1,hold - d'')/dt_r). With s1 = sin(psi_e1) linear in
    d''_1,hold (slope dt_r/(2 v1)) and d_1 too (slope dt_r^2/6), the equation is
        X = a1 s1 + P sqrt(1 - s1^2) - kappa1 v1^2 (1 - s1^2)/(1 - kappa1 d_1),  P = v1^2 tan(delta)/L_eff(v1),
    linear in X apart from the cos(psi_e1) factors and the curvature factor; it is solved to rounding by
    Newton's method from X = d'' (no plant integration), or, where that iterate or a later one cannot stay
    inside the lane-frame domain |s1| < 1, by bisection in s1 (_held_bisect). A step that ends at rest (v1 = 0)
    reaches no heading from the chain's d'_1: there d''_1,hold = a1 sin(psi_e1) with the heading of the step
    start, and steer_input holds delta (rd24).
    Outside the domain (rd35): where the equation has no root with |s1| < 1 (phi(s1) = X(s1) - F(s1) has no
    strict sign change over [-1, 1], X(s1) the chain's d''_1 at s1 and F the right-hand side), cos(psi_e1) is
    returned as 0 and d''_1,hold as the right-hand side at the domain edge, a1 at s1 = 1 where phi(1) <= 0, else
    -a1 at s1 = -1 (then phi(-1) >= 0): X(s1) increases in s1, so the chain end of that d''_1 has |s1| >= 1,
    and steer_input holds delta for it."""
    v, v1, a, a1, pe, d = (float(q) for q in (v, v1, a, a1, psi_e, d))
    kappa1, h = float(kappa1), float(dt_r)
    if not h > 0.0:
        raise ValueError("dt_r must be positive")
    dd = lane_accel(v, a, pe, d, delta, kappa, steer)
    if v1 == 0.0:
        return dd, a1 * math.sin(pe), math.cos(pe)
    ddot = v * math.sin(pe)
    w2 = v1 * v1
    P = w2 * math.tan(float(delta)) / float(steer.L_eff(abs(v1)))
    Q = kappa1 * w2
    scale = abs(a1) + abs(P) + abs(Q) + abs(dd)

    def g(X):
        s = (ddot + (dd + X) * h / 2.0) / v1
        c = _cos_from_sin(s)
        den = _lane_radius_factor(kappa1, d + ddot * h + (2.0 * dd + X) * h * h / 6.0)
        F = a1 * s + P * c - Q * c * c / den
        dF = (h / (2.0 * v1)) * (a1 - P * s / c + 2.0 * Q * s / den) - kappa1 * Q * c * c / (den * den) * h * h / 6.0
        return X - F, 1.0 - dF, c

    X = dd
    try:
        g(X)
    except _OutsideDomain:
        return _held_bisect(dd, ddot, d, v1, a1, P, Q, kappa1, h)
    for _ in range(_HOLD_ITER):
        r, dr, _c = g(X)
        step = r / dr
        Xn = X - step
        while True:                                     # keep the iterate inside the lane-frame domain
            try:
                g(Xn)
                break
            except ValueError:
                step *= 0.5
                Xn = X - step
                if step == 0.0:
                    raise
        if abs(Xn - X) <= 4.0 * _EPS * scale:
            return dd, Xn, g(Xn)[2]
        X = Xn
    return _held_bisect(dd, ddot, d, v1, a1, P, Q, kappa1, h)


def _held_bisect(dd, ddot, d, v1, a1, P, Q, kappa1, h) -> tuple[float, float, float]:
    """The held step (_held_step) in s1 = sin(psi_e1): phi(s1) = X(s1) - (a1 s1 + P c1 - Q c1^2/(1 - kappa1 d_1)),
    X(s1) = 2 (s1 v1 - d')/dt_r - d'' the chain's d''_1 whose step end has sin(psi_e1) = s1, c1 = sqrt(1 - s1^2),
    d_1 the chain's at X(s1). phi is continuous on [-1, 1]; a strict sign change at the ends gives a root inside
    (the domain), found by bisection over the doubles' integer keys to adjacent doubles (_HOLD_BISECT steps,
    proven), the end with the smaller |phi| returned. Without one: outside (rd35), (d'', +-a1, 0) as in
    _held_step."""
    def phi(s):
        X = 2.0 * (s * v1 - ddot) / h - dd
        c = math.sqrt(max(0.0, 1.0 - s * s))
        den = _lane_radius_factor(kappa1, d + ddot * h + (2.0 * dd + X) * h * h / 6.0)
        return X - (a1 * s + P * c - Q * c * c / den), X, c

    lo, hi = phi(-1.0), phi(1.0)
    if not (lo[0] < 0.0 < hi[0] or hi[0] < 0.0 < lo[0]):
        return (dd, a1, 0.0) if hi[0] <= 0.0 else (dd, -a1, 0.0)
    sg = 1.0 if hi[0] > 0.0 else -1.0                   # orient: sg phi(k_lo) < 0 < sg phi(k_hi)
    k_lo, k_hi = _f2k(-1.0), _f2k(1.0)
    f_lo, f_hi = lo, hi
    for _ in range(_HOLD_BISECT):
        if k_hi - k_lo <= 1:
            f = f_lo if abs(f_lo[0]) <= abs(f_hi[0]) else f_hi
            return dd, f[1], f[2]
        k = (k_lo + k_hi) // 2
        fm = phi(_k2f(k))
        if fm[0] == 0.0:
            return dd, fm[1], fm[2]
        if sg * fm[0] < 0.0:
            k_lo, f_lo = k, fm
        else:
            k_hi, f_hi = k, fm
    raise RuntimeError("drift_jerk: the held step's bisection did not end")   # guard, never reached (proof)


def drift_jerk(v: float, v1: float, a: float, a1: float, psi_e: float, d: float, delta: float, kappa: float,
               kappa1: float, dt_r: float, steer: "ident.SteeringModel") -> float:  # noqa: F821
    """j_v = (d''_1,hold - d'')/dt_r, the chain jerk of the step with delta held (§2.3.6 item 1, rd21; rd17,
    rd20): d'' = lane_accel(v, a, psi_e, d, delta, kappa) at the step start and d''_1,hold the exact relation at
    the step end with the same delta, the step's v1, a1 (speed and acceleration at the step end under the
    step's longitudinal action, §2.3.1 L2) and kappa1, and that step's own psi_e1 and d_1 (_held_step). It
    contains the speed term, the change of a sin(psi_e) and of the cos(psi_e) factors, and L_eff(v) against
    L_eff(v1); by construction steer_input(j_v, ...) with the same arguments returns delta_1 = delta, so the
    no-authority hold (rd20) is exact. At psi_e = 0 with L_eff and kappa constant (and a1 = 0) it is
    ((v1/v)^2 - 1) d''/dt_r, the step-mean form. Signed v. At v = v1 = 0: 0 (standstill rule). Where the held
    step has no root inside the lane-frame domain (rd35; _held_step) it is the jerk to the right-hand side at
    the domain edge, whose chain end lies outside: steer_input holds delta for it, and lateral_j_lim is 0.
    Never raises for the domain."""
    if float(v) == 0.0 and float(v1) == 0.0:
        if not float(dt_r) > 0.0:
            raise ValueError("dt_r must be positive")
        return 0.0
    dd, X, _ = _held_step(v, v1, a, a1, psi_e, d, delta, kappa, kappa1, dt_r, steer)
    return (X - dd) / float(dt_r)


def lateral_j_lim(j_av1: float, v: float, v1: float, a: float, a1: float, psi_e: float, d: float, delta: float,
                  kappa: float, kappa1: float, dt_r: float, steer: "ident.SteeringModel") -> float:  # noqa: F821
    """The chain's symmetric jerk bound for lateral_step (§2.3.6 item 1 "The bound", rd21):
    max(0, cos(psi_e1) j_av1 - |j_v|), j_v = drift_jerk(...) with the same arguments and psi_e1 its held step's
    step-end heading error; j_av1 = j_avail at the step-end speed v1, where steer_input realises the jerk (the
    steering's gain on the exact d'' is v1^2 cos(psi_e1)/L_eff per unit of tan(delta)). Pass it to lateral_step
    (the profile and the three-step check) and v1, a1, kappa1 to steer_input.
    Caller contract at 0 (no authority, e.g. FULL_BRAKE at 2 m/s or the first moving steps of a move-off; rd20):
    pass j = j_v to steer_input instead of lateral_step's 0; steer_input then returns delta_1 = delta (the
    hold), where asking d'' held would saturate u and turn delta by the drift's sign.
    0 where the held step has no chain end inside the lane-frame domain |d'_1| < v1 (rd35): cos(psi_e1) = 0
    there (_held_step). Never raises for the domain."""
    if float(v) == 0.0 and float(v1) == 0.0:
        if not float(dt_r) > 0.0:
            raise ValueError("dt_r must be positive")
        return max(0.0, math.cos(float(psi_e)) * float(j_av1))
    dd, X, c1 = _held_step(v, v1, a, a1, psi_e, d, delta, kappa, kappa1, dt_r, steer)
    return max(0.0, c1 * float(j_av1) - abs((X - dd) / float(dt_r)))


def steer_input(j: float, delta: float, v: float, kappa: float, dt_r: float,
                steer: "ident.SteeringModel", u_lim: float, *, psi_e: float, d: float, a: float,  # noqa: F821
                a1: float | None = None, v_stand: float = 0.0, v1: float | None = None,
                kappa1: float | None = None) -> float:
    """The steering input u, held for dt_r, that realises the step's chain jerk j (§2.3.6 item 1
    "u from the delta row's exact step solution", rd21).
    Target wheel angle: the exact lane-frame relation (lane_accel) inverted at the step end,
        tan(delta_1) = L_eff(v1) ((d''_1 - a1 sin(psi_e1))/cos(psi_e1) + v1^2 kappa1 cos(psi_e1)/(1 - kappa1 d_1))
                       / v1^2,
    with d'' = lane_accel(v, a, psi_e, d, delta, kappa) at the step start and the chain's step d''_1 = d'' + j
    dt_r, d'_1 = v sin(psi_e) + (d'' + d''_1) dt_r/2, d_1 = d + v sin(psi_e) dt_r + d'' dt_r^2/2 + j dt_r^3/6,
    sin(psi_e1) = d'_1/v1. psi_e (heading error), d (offset from the lane centreline) and a (v' at the step
    start) are required keywords. v1, a1 (keywords): speed and acceleration at the step end under the step's
    longitudinal action (None: v, a); kappa1 the lane curvature there (None: kappa). A moving step that ends
    at rest (v1 = 0) holds delta, u = u_0 = -c delta/k (rd24): the step-end relation does not depend on delta
    there, and delta_ss is the target of the next step, which starts at rest. So does a step whose chain end
    is outside the lane-frame domain, |d'_1| >= v1 (rd35): the step-end relation has no psi_e1 there, and the
    only input consistent with the held step is delta_1 = delta. Never raises for the domain.
    `j` is lateral_step's jerk at j_lim = lateral_j_lim(...), or, where that is 0 (no authority, rd20), the
    drift j_v = drift_jerk(...) with the same step arguments, for which delta_1 = delta (the hold).
    Then the exact solution of delta' = -k u - c delta over dt_r: u = -c (delta_1 - delta e^(-c dt_r)) /
    (k (1 - e^(-c dt_r))), and -(delta_1 - delta)/(k dt_r) at c = 0. Clipped to +-u_lim.
    At standstill (|v| = 0 or below `v_stand`, the E5 standstill threshold; keyword) the chain has no
    authority (§2.3.6 item 1 "At standstill", rd17): delta is steered at the full rate towards delta_ss =
    atan(L_eff kappa), the target set's wheel angle (0 on a straight), and held there: the exact step to
    delta_ss clipped to +-u_lim, which is u = +-u_lim until delta_ss is within one step and then u_0 =
    -c delta_ss / k. (`recover` and recovery_turn delta_lim are withdrawn, rd17.)"""
    v, h = float(v), float(dt_r)
    av = abs(v)
    k, c = float(steer.k(av)), float(steer.c(av))
    if not (k > 0.0 and h > 0.0):
        raise ValueError("need k(v) > 0 and dt_r > 0")
    delta = float(delta)
    if av == 0.0 or av < float(v_stand):
        u = _u_to(_delta_ss(av, kappa, steer), delta, k, c, h)
    else:
        w1 = v if v1 is None else float(v1)
        k1 = float(kappa) if kappa1 is None else float(kappa1)
        b1 = float(a) if a1 is None else float(a1)
        if w1 == 0.0:
            # rd24: a step that ends at rest holds delta (u_0); the step-end relation does not depend on delta
            # there, and its only solution consistent with the held step j_v is delta_1 = delta. delta_ss is
            # the target of the next step, which starts at rest.
            u = _u_to(delta, delta, k, c, h)
        else:
            dd = lane_accel(v, a, psi_e, d, delta, kappa, steer)
            dd1, ddot1, d1 = _chain_end(v, float(psi_e), float(d), dd, float(j), h)
            try:
                u = _u_to(_wheel_at(dd1, ddot1, d1, w1, b1, k1, steer), delta, k, c, h)
            except _OutsideDomain:
                # rd35: the chain end is outside the lane-frame domain (|sin(psi_e1)| >= 1): hold delta (u_0)
                u = _u_to(delta, delta, k, c, h)
    ul = float(u_lim)
    return min(ul, max(-ul, u))


# ================================================================================== lateral profile
# P: IEEE-754 double precision; the profile's one free parameter is bracketed to adjacent doubles.
_BITS = int(np.finfo(float).nmant) + 1
_EPS = float(np.finfo(float).eps)


class LatProfile:
    """Time-optimal jerk-limited lateral transfer (lateral_profile). `T` total time (s); `segments`
    ((duration, jerk), ...) piecewise-constant jerk from t = 0; `jerk(t)` and `state(t)` -> (d, d', d'')
    are vectorised over t; for t >= T the target state (d_T, 0, 0) holds with jerk 0."""

    __slots__ = ("d0", "dd0", "ddd0", "d_T", "a_lim", "j_lim", "T", "segments", "_t0", "_x0")

    def __init__(self, d0, dd0, ddd0, d_T, a_lim, j_lim, segments) -> None:
        self.d0, self.dd0, self.ddd0, self.d_T = float(d0), float(dd0), float(ddd0), float(d_T)
        self.a_lim, self.j_lim = float(a_lim), float(j_lim)
        self.segments = tuple((float(t), float(j)) for t, j in segments if t > 0.0)
        t0, x0 = [0.0], [(self.d0, self.dd0, self.ddd0)]
        for tau, j in self.segments:
            x0.append(_advance(*x0[-1], j, tau))
            t0.append(t0[-1] + tau)
        self.T = t0[-1]
        self._t0, self._x0 = np.array(t0), np.array(x0)

    def jerk(self, t):
        t = np.asarray(t, dtype=float)
        if not self.segments:
            return np.zeros_like(t) if t.ndim else 0.0
        jk = np.array([j for _, j in self.segments] + [0.0])
        out = jk[np.clip(np.searchsorted(self._t0, t, side="right") - 1, 0, len(jk) - 1)]
        return out if t.ndim else float(out)

    def state(self, t):
        t = np.asarray(t, dtype=float)
        tt = np.clip(np.atleast_1d(t), 0.0, None)
        i = np.clip(np.searchsorted(self._t0, tt, side="right") - 1, 0, max(len(self.segments) - 1, 0))
        if self.segments:
            jk = np.array([j for _, j in self.segments])[i]
            s = tt - self._t0[i]
            p, v, a = self._x0[i, 0], self._x0[i, 1], self._x0[i, 2]
            out = np.stack([p + v * s + a * s * s / 2.0 + jk * s ** 3 / 6.0, v + a * s + jk * s * s / 2.0,
                            a + jk * s], axis=-1)
        else:
            out = np.repeat(self._x0[:1], len(tt), axis=0)
        out[tt >= self.T] = (self.d_T, 0.0, 0.0)
        return out if t.ndim else tuple(float(x) for x in out[0])

    def __repr__(self) -> str:
        return f"LatProfile(T={self.T:.6g}, segments={self.segments})"


def _advance(p, v, a, j, tau):
    return (p + v * tau + a * tau * tau / 2.0 + j * tau ** 3 / 6.0, v + a * tau + j * tau * tau / 2.0,
            a + j * tau)


def _pattern(e0, v0, a0, a1, t2, A, J):
    """Profile +J (a0 -> a1), a1 held t2 (an arc needs a1 = A), -J (a1 -> a3), a3 held t4 (a3 = -A), +J
    (a3 -> 0), with a3 and t4 set by the final speed 0: J v2 + a1^2/2 = a3^2 + J A t4 (v2 = speed after
    the arc). Returns (final offset, durations). The caller keeps a1 >= a0 and the second part feasible."""
    t1 = (a1 - a0) / J
    e1, v1, _ = _advance(e0, v0, a0, J, t1)
    e2, v2, _ = _advance(e1, v1, a1, 0.0, t2)
    r = J * v2 + a1 * a1 / 2.0
    r = max(r, a1 * a1 if a1 < 0.0 else 0.0)     # feasibility is the caller's; this only absorbs rounding
    if r <= A * A:
        a3, t4 = -math.sqrt(r), 0.0
    else:
        a3, t4 = -A, (r - A * A) / (J * A)
    t3 = (a1 - a3) / J
    e3, v3, _ = _advance(e2, v2, a1, -J, t3)
    e4, v4, _ = _advance(e3, v3, a3, 0.0, t4)
    t5 = -a3 / J
    e5, _, _ = _advance(e4, v4, a3, J, t5)
    return e5, (t1, t2, t3, t4, t5)


def _root_increasing(f, lo, hi, flo, fhi):
    """Root of an increasing f with f(lo) <= 0 <= f(hi): Illinois regula falsi, with a bisection after
    any step that did not halve the bracket, until lo and hi are adjacent doubles."""
    side, bisect = 0, False
    for _ in range(4 * _BITS):               # guard: every second step at least halves the bracket
        width = hi - lo
        x = 0.5 * (lo + hi) if (bisect or fhi == flo) else (lo * fhi - hi * flo) / (fhi - flo)
        if not lo < x < hi:
            x = 0.5 * (lo + hi)
            if not lo < x < hi:
                break
        fx = f(x)
        if fx == 0.0:
            return x
        if fx < 0.0:
            lo, flo = x, fx
            if side < 0:
                fhi *= 0.5
            side = -1
        else:
            hi, fhi = x, fx
            if side > 0:
                flo *= 0.5
            side = 1
        bisect = (hi - lo) > 0.5 * width
    return lo if abs(flo) <= abs(fhi) else hi


# P: rounded operations in one `_pattern` evaluation of the final offset (5 segments, <= 6 each, rounded
# up to a power of two); with the magnitude of its terms this bounds the offset's rounding error.
_PATTERN_OPS = 32


def _rounding(e0, v0, A, J, dur) -> float:
    """Rounding bound of `_pattern`'s final offset: every term is at most |e0| + (|v0| + A T) T + A T^2 +
    J T^3 in magnitude (|a| <= A, |v| <= |v0| + A T on the profile of total time T)."""
    T = sum(dur)
    return _PATTERN_OPS * _EPS * (abs(e0) + (abs(v0) + A * T) * T + A * T * T + J * T ** 3)


def _solve_up(e0, v0, a0, A, J):
    """Fastest profile of the jerk pattern (+J, A, -J, -A, +J) from (e0, v0, a0), |a0| <= A, to (0, 0, 0),
    or None. One free parameter: the peak acceleration a1 in [lam_lo, A], then the arc t2 >= 0 at a1 = A;
    the final offset increases along it (more acceleration, longer motion). At the family's boundary
    lam_lo the offset may be the root itself (a state on an optimal profile's last part); a boundary
    offset within its rounding bound is taken as that root."""
    if J * v0 - a0 * a0 / 2.0 >= 0.0:            # the second part is feasible for every a1 in [a0, A]
        lam_lo = a0
    else:                                        # it needs a1 >= 0 with a1^2 >= a0^2/2 - J v0
        lam_lo = max(a0, math.sqrt(a0 * a0 / 2.0 - J * v0))
    if lam_lo <= A:
        e_lo, d_lo = _pattern(e0, v0, a0, lam_lo, 0.0, A, J)
        if e_lo >= 0.0:
            return d_lo if e_lo <= _rounding(e0, v0, A, J, d_lo) else None
        e_A, _ = _pattern(e0, v0, a0, A, 0.0, A, J)
        if e_A >= 0.0:
            a1 = _root_increasing(lambda x: _pattern(e0, v0, a0, x, 0.0, A, J)[0], lam_lo, A, e_lo, e_A)
            return _pattern(e0, v0, a0, a1, 0.0, A, J)[1]
        t_lo, f_lo = 0.0, e_A
    else:                                        # a1 = A and an arc long enough for the second part
        v1 = v0 + (A * A - a0 * a0) / (2.0 * J)
        t_lo = -(J * v1 + A * A / 2.0) / (J * A)
        f_lo, d_lo = _pattern(e0, v0, a0, A, t_lo, A, J)
        if f_lo >= 0.0:
            return d_lo if f_lo <= _rounding(e0, v0, A, J, d_lo) else None
    f = lambda t2: _pattern(e0, v0, a0, A, t2, A, J)[0]        # noqa: E731
    step = max(A / J, abs(v0) / A, math.sqrt(abs(e0) / A))      # P: the problem's own time scales
    t_hi = t_lo + step
    f_hi = f(t_hi)
    while f_hi < 0.0:                                           # the offset grows ~ t2^2: few doublings
        step *= 2.0
        t_hi = t_lo + step
        f_hi = f(t_hi)
    t2 = _root_increasing(f, t_lo, t_hi, f_lo, f_hi)
    return _pattern(e0, v0, a0, A, t2, A, J)[1]


def lateral_profile(d0: float, dd0: float, ddd0: float, d_T: float, a_lim: float,
                    j_lim: float) -> LatProfile:
    """Time-optimal transfer of the lane-frame chain d''' = j to (d_T, 0, 0) with |d''| <= a_lim and
    |j| <= j_lim (§2.3.6 item 1; Haschke, Weitnauer and Ritter, IROS 2008; Kroger and Wahl, IEEE T-RO
    26(1), 2010; no velocity bound). `dd0` = d', `ddd0` = d'' at t = 0.

    The optimal jerk is bang-bang with at most two switches, with arcs of constant acceleration where
    |d''| = a_lim (Pontryagin: the jerk switching function is quadratic in t between arcs). So it is
    one of the two mirrored patterns (+J, +A, -J, -A, +J) and (-J, -A, +J, +A, -J), segments of zero
    length allowed. Each is a one-parameter family in closed form (peak acceleration, then arc length;
    the final speed fixes the rest), and its final offset increases along the family; the parameter is
    the root of that offset, bracketed to adjacent doubles. The faster of the two patterns is returned.
    An initial |d''| > a_lim is first brought to the bound at full jerk. a_lim, j_lim > 0 (a zero
    j_avail means no lateral motion is possible: no profile)."""
    A, J = float(a_lim), float(j_lim)
    if not (A > 0.0 and J > 0.0 and math.isfinite(A) and math.isfinite(J)):
        raise ValueError("a_lim and j_lim must be positive and finite")
    e0, v0, a0 = float(d0) - float(d_T), float(dd0), float(ddd0)
    if not all(math.isfinite(x) for x in (e0, v0, a0)):
        raise ValueError("the initial state must be finite")
    pre: list[tuple[float, float]] = []
    if abs(a0) > A:                              # back inside the acceleration bound first
        s = math.copysign(1.0, a0)
        tau = (abs(a0) - A) / J
        e0, v0, _ = _advance(e0, v0, a0, -s * J, tau)
        a0 = s * A
        pre.append((tau, -s * J))
    best = None
    for sg in (1.0, -1.0):
        dur = _solve_up(sg * e0, sg * v0, sg * a0, A, J)
        if dur is not None and (best is None or sum(dur) < sum(best[1])):
            best = (sg, dur)
    if best is None:                             # unreachable: one of the two families always applies
        raise RuntimeError("lateral_profile: no profile found")
    sg, dur = best
    segs = pre + [(t, sg * j) for t, j in zip(dur, (J, 0.0, -J, 0.0, J))]
    return LatProfile(d0, dd0, ddd0, d_T, A, J, segs)


# ============================================================================================ levels
# P: grid size of the pedal axis (inputs k / _AXIS_STEPS, k = 0.._AXIS_STEPS, are float32-exact).
_AXIS_STEPS = 2 ** _AXIS_BITS


def _vcall(fn, *args) -> np.ndarray:
    shape = np.broadcast_shapes(*(np.shape(x) for x in args))
    try:
        out = np.asarray(fn(*args), dtype=float)
        if out.shape == shape:
            return out
    except (TypeError, ValueError):
        pass
    bs = np.broadcast_arrays(*[np.asarray(x, dtype=float) for x in args])
    flat = [float(fn(*(float(b.flat[i]) for b in bs))) for i in range(bs[0].size)]
    return np.array(flat, dtype=float).reshape(shape)


def _band_fn(longi):
    """Half-width of the identified 95 % prediction interval of A (§2.3.3; §4.1 "95 % band", P)."""
    fn = getattr(longi, "band95", None)
    if not callable(fn):
        raise AttributeError("the longitudinal model provides no 95 % prediction band (band95(v, throttle, "
                             "brake, mass, grade) -> half-width m/s^2): levels cannot be derived (§2.3.3)")
    return fn


def _first_true(pred, lo: int, hi: int) -> int:
    """Smallest grid index k in (lo, hi] where the monotone predicate pred(k / _AXIS_STEPS) holds; it must
    hold at hi. The bracket closes to one grid step, so the result is exact.
    Each round takes the first true point of its sample (argmax), so only the points up to it decide the
    round: pred is evaluated in increasing order, in blocks of a quarter of the sample, at most _BLOCK_POINTS
    and at least two points, and stops at the first block that holds a true point (this saves where the first
    true point lies early and adds a few calls' fixed cost where it lies late). pred is elementwise, and a
    block of two or more points gives each point the value the whole sample gives it (a one-point array can
    round differently: band95's standard deviation over the draws reduces a single column pairwise), so the
    result equals the one-call evaluation's bit for bit."""
    parts = 2 ** _BITS_PER_ROUND
    while hi - lo > 1:
        step = -(-(hi - lo) // parts)                             # ceil
        ks = np.append(np.arange(lo + step, hi, step, dtype=np.int64), hi)   # hi is known True
        n, i, j = len(ks), 0, 0
        size = max(2, min(-(-n // 4), _BLOCK_POINTS))             # quarters, at most _BLOCK_POINTS, >= 2
        while i < n:
            e = min(n, i + size)
            if n - e == 1:                                        # never leave a one-point block
                e = n
            ok = np.asarray(pred(ks[i:e] / _AXIS_STEPS), dtype=bool)
            if ok.any():
                j = i + int(np.argmax(ok))
                break
            i = e
        lo, hi = (int(ks[j - 1]) if j > 0 else lo), int(ks[j])
    return hi


def _point(fn, k: int) -> float:
    return float(fn(np.array([k / _AXIS_STEPS]))[0])


def _chain(acc, half, k_lo: int, k_hi: int) -> list[int]:
    """Grid indices strictly between k_lo and k_hi of the largest chain k_lo -> k_1 -> ... -> k_hi whose
    consecutive levels have non-overlapping 95 % intervals. `acc`, `half`: vectorised functions of the
    input u. The search assumes the separation from a level grows with the input (A monotone, band not
    growing faster)."""
    if k_hi - k_lo < 2:
        return []
    a_end, h_end = _point(acc, k_hi), _point(half, k_hi)
    a0, h0 = _point(acc, k_lo), _point(half, k_lo)

    def sep_end(a, h) -> bool:
        return abs(a_end - a) > h_end + h

    ks: list[tuple[int, float, float]] = []            # (k, A, h)
    k0 = k_lo
    while sep_end(a0, h0):
        def pred(x, a0=a0, h0=h0):
            return np.abs(acc(x) - a0) > half(x) + h0
        k = _first_true(pred, k0, k_hi)
        if k >= k_hi:
            break
        a0, h0 = _point(acc, k), _point(half, k)
        ks.append((k, a0, h0))
        k0 = k
    while ks and not sep_end(ks[-1][1], ks[-1][2]):
        ks.pop()
    return [k for k, _, _ in ks]


def _check_band(half, ks) -> None:
    h = half(np.asarray(ks, dtype=float) / _AXIS_STEPS)
    if not np.all(np.isfinite(h)):
        raise ValueError("the 95 % band of the longitudinal model is unknown (NaN: provisional model, E4 "
                         "missing); levels cannot be derived (§2.3.3)")
    if not np.all(h > 0.0):
        raise ValueError("the identified 95 % band must be positive (a zero band resolves every input)")


def normal_decel(v: float, mass_kg: float, grade: float, longi: "ident.LongitudinalModel",  # noqa: F821
                 r79: "R79Limits") -> float:   # noqa: F821
    """b_n = min(b_max(v, m, grade), a_ref), a_ref = r79.a_rear (§2.3.3 "Normal deceleration", §4.1 "b_n",
    category R from I + L): the identified full-brake deceleration, capped at the follower deceleration
    UN R79 §5.6.4.7 assumes in S_critical. `grade`: rise/run along the direction of travel (ident's
    forward-drive convention; in reverse gear pass the negated forward grade, as longitudinal_levels
    does internally). `mass_kg`: total combination mass (ident; None = the identified rig)."""
    b_max = float(longi.b_max(v, mass_kg, grade))
    if not math.isfinite(b_max):
        raise ValueError("the longitudinal model gives no finite full-brake deceleration b_max")
    return min(b_max, float(r79.a_rear))


def _coast_accel(v, grade, P: dict, g0: float):
    """A(v, u_t = 0, u_b = 0), engaged (ident.LongitudinalModel's equation, its module docstring):
    -e_p / max(v, v_c) - (r0 + r2 v^2) - lam g sin(atan(grade)); closed form from params_for(m)."""
    v = np.asarray(v, float)
    gr = np.asarray(grade, float)
    return (-P["e_p"] / np.maximum(v, P["v_c"]) - (P["r0"] + P["r2"] * v * v)
            - P["lam"] * g0 * gr / np.sqrt(1.0 + gr * gr))


def _normal_pedal(v, mass_kg, grade, longi, a_ref: float, P: dict):
    """p*(v): the largest brake input whose identified deceleration at (v, m, grade), throttle released, is
    <= b_n(v) = min(b_max(v), a_ref) (§2.3.3), vectorised. The map is linear in the brake, then saturated
    at b_sat (ident.LongitudinalModel: - min(k_b u_b, b_sat)), so the inverse is exact: 1 where b_max <=
    a_ref (every input is normal), (a_ref + A(v, 0, 0)) / k_b clipped to [0, 1] otherwise."""
    a0 = _coast_accel(v, grade, P, float(longi.g))
    bmax = -a0 + min(P["k_b"], P["b_sat"])
    p = np.clip((a_ref + a0) / P["k_b"], 0.0, 1.0)
    return np.where(bmax <= a_ref, 1.0, p)


def normal_brake(v, u_b, mass_kg: float, grade, longi: "ident.LongitudinalModel",  # noqa: F821
                 r79: R79Limits, dt: float):
    """The brake command for one step of length dt that keeps the deceleration <= b_n(v) = min(b_max(v),
    a_ref) over the whole step (§2.3.3 "Normal deceleration"; B_n held over a stop, decision),
    forward travel. Vectorised over v, u_b (effective brake, the lag state) and grade.

    The guarantee covers [0, dt] from the state (v, u_b) given, at the grade given (rd20, P6 S4;
    tests/p1/test_p1_brake.py). So the caller passes the state where the command starts acting, dt = an upper
    bound on how long it acts from there (not the nominal tick: in the sim a command acts from the frame
    boundary at or before its send to the last frame end at or before the next send; in the game from the
    first frame after its send to the first frame after the next send), and the largest grade over the
    distance reachable in that time: the command is non-increasing in grade (uphill adds deceleration), so
    it then holds at every grade on the way. A command acting longer, or on a steeper uphill, leaves the
    states it was chosen for.

    With the brake released the rig decelerates more as it slows (the engine-drag term e_p / max(v, v_c)),
    so a fixed B_n pedal exceeds b_n late in a stop; this law re-inverts the identified model every step.
    - p*(v) (_normal_pedal): the exact inverse, the largest input with deceleration <= b_n(v). On each
      smooth piece of the map (v < v_c, v > v_c: -e_p/v and -r2 v^2 are concave) p* is concave in v.
    - Reachable speeds by time t of the step: [max(v - a_cap t, 0), v + a_up t], a_cap = max(a_ref,
      deceleration A(0, 0, 0) with no input) (the most the rig decelerates with the brake at most p*),
      a_up = max(0, A(0, 1, 0)) (the most it can speed up, a throttle still in its lag included). Their
      running minimum m(t) of p* is non-increasing and concave between the times the interval reaches v_c
      or 0, so p*(v(t)) >= m(t), and u_b(t) <= m(t) needs checking only at those times and at dt.
    - Lag (first-order, tau = longi.brake_lag; u_b(t) = c + (u_b - c) e^(-t/tau), convex when falling):
      c = min(m(dt), min_k [u_b + (m(t_k) - u_b) / (1 - e^(-t_k/tau))]) over the check times t_k. It is
      never above the normal pedal m(dt); rising, u_b(t) <= c <= m(t); falling, the convex u_b(t) lies
      below the piecewise-concave m(t) at every piece end, hence everywhere. tau = 0: c = m(dt).
    - Rounded down to the pedal grid (k / _AXIS_STEPS, the grid of longitudinal_levels).
    With brake_delay > 0 the value is the command that leaves the delay in this step (the caller's pipe,
    §2.3.1 L2), evaluated at that step's state. Closed form from the identified model's parameters
    (longi.params_for(m), the equation of ident.LongitudinalModel); longi.accel is not called."""
    h = float(dt)
    if not h > 0.0:
        raise ValueError("dt must be positive")
    P = longi.params_for(mass_kg)
    a_ref = float(r79.a_rear)
    v0 = np.maximum(np.asarray(v, float), 0.0)
    ub = np.asarray(u_b, float)
    gr = np.asarray(grade, float)
    shp = np.broadcast(v0, ub, gr).shape
    v0, ub, gr = (np.broadcast_to(x, shp).astype(float) for x in (v0, ub, gr))
    v_c, k_b, e_p, r2 = float(P["v_c"]), float(P["k_b"]), float(P["e_p"]), float(P["r2"])
    sat = min(k_b, float(P["b_sat"]))
    C = P["r0"] + P["lam"] * float(longi.g) * gr / np.sqrt(1.0 + gr * gr)   # -A(v, 0, 0) - drag(v)
    a00 = -e_p / v_c - C                                                    # A(0, 0, 0)
    a_cap = np.maximum(a_ref, -a00)
    a_up = np.maximum(0.0, a00 + (P["p"] + e_p) / v_c)                    # A(0, 1, 0) = A(0, 0, 0) + (p + e_p)/v_c

    def p_at(x):                                   # _normal_pedal with the row constants hoisted
        a0 = -e_p / np.maximum(x, v_c) - r2 * x * x - C
        return np.where(sat - a0 <= a_ref, 1.0, np.clip((a_ref + a0) / k_b, 0.0, 1.0))

    with np.errstate(divide="ignore", invalid="ignore"):
        t_cd = np.where(v0 > v_c, (v0 - v_c) / a_cap, np.inf)          # down to v_c
        t_z = v0 / a_cap                                               # down to 0
        t_cu = np.where((v0 < v_c) & (a_up > 0.0), (v_c - v0) / a_up, np.inf)   # up to v_c
    T = np.stack([np.full(shp, h), t_cd, t_z, t_cu])
    T = np.where((T > 0.0) & (T < h), T, h)        # the breakpoints inside the step, else dt
    # running minimum of p* over the speeds reachable by each t: [max(v0 - a_cap t, 0), v0 + a_up t]
    lo_v, hi_v = np.maximum(v0 - a_cap * T, 0.0), v0 + a_up * T
    M = np.minimum(p_at(v0), np.minimum(p_at(lo_v), p_at(hi_v)))
    M = np.where((lo_v <= v_c) & (v_c <= hi_v), np.minimum(M, p_at(np.full(shp, v_c))), M)
    c = M[0]                                       # m(dt)
    tau = float(getattr(longi, "brake_lag", 0.0) or 0.0)
    if tau > 0.0:
        c = np.minimum(c, np.min(ub + (M - ub) / -np.expm1(-T / tau), axis=0))
    c = np.floor(np.clip(c, 0.0, 1.0) * _AXIS_STEPS) / _AXIS_STEPS
    return float(c) if np.ndim(c) == 0 else c


def _normal_index(acc_b, b_n: float) -> int:
    """Grid index of B_n on the brake axis: the largest brake input whose identified deceleration is
    <= b_n. FULL_BRAKE when b_max <= b_n (§2.3.3: then there is no emergency level); COAST (0) when the
    rig already decelerates by more than b_n without brake, so that every brake input exceeds b_n."""
    if -_point(acc_b, _AXIS_STEPS) <= b_n:
        return _AXIS_STEPS
    if -_point(acc_b, 0) > b_n:
        return 0
    return _first_true(lambda x: -acc_b(x) > b_n, 0, _AXIS_STEPS) - 1


def _f64(x) -> bytes:
    """The bits of a double: a cache key that tells -0.0 from 0.0 and NaN from itself."""
    return struct.pack("<d", float(x))


# The last call's levels (longitudinal_levels): (model, key, levels). The model is held by reference, so its id
# cannot be reused while the entry stands.
_LEVELS_LAST: list = [None, None, None]


def longitudinal_levels(v: float, mass_kg: float, grade: float, gear_dir: int,
                        longi: "ident.LongitudinalModel", b_n: float,  # noqa: F821
                        *, v_stand: float = 0.0, allow_reverse: bool = False) -> tuple[LonLevel, ...]:
    """Longitudinal levels at the current (v, m, grade) and gear direction, ordered by A descending.

    `grade`: rise/run along the truck's forward direction (as rig.step). `b_n`: the normal deceleration
    of this direction of travel, normal_decel(v, m, gear_dir * grade, longi, R79Limits()). The set
    contains B_n (the brake input with identified deceleration b_n, to the pedal grid); brake levels with
    a larger deceleration have normal=False. `v_stand` (keyword, addition to §3.3): the measured
    standstill speed threshold (§2.3.3 PARK_HOLD; §5 E5); PARK_HOLD is offered iff |v| <= v_stand. The
    default 0 offers it only at the model's exact standstill (a predicted stop); ident.load_standstill()
    gives the E5 value. `allow_reverse` (keyword): reverse levels (gear_dir < 0) only when True (E5).
    Computation: the levels depend on the inputs only through (direction, s = max(+-v, 0), +-grade, mass, b_n,
    |v| <= v_stand) and the model; the last call's result is returned when these are bit-identical and the
    model is the same object (consecutive replans at rest; while moving v differs at every replan)."""
    if gear_dir < 0 and not allow_reverse:
        raise ValueError("reverse is disabled until E5 has identified it (data/ident/reverse.json; §2.3.1, "
                         "OF18)")
    b_n = float(b_n)
    if not math.isfinite(b_n):
        raise ValueError("b_n must be finite (actions.normal_decel)")
    rev = gear_dir < 0
    d = -1.0 if rev else 1.0
    s = max(d * float(v), 0.0)
    gd = d * float(grade)
    park = abs(float(v)) <= v_stand
    tm = type(mass_kg)
    if mass_kg is not None and (tm is bool or not isinstance(mass_kg, (float, int))):   # not cached
        return _longitudinal_levels(s, gd, rev, mass_kg, longi, b_n, park)
    key = (rev, _f64(s), _f64(gd), tm, None if mass_kg is None else _f64(mass_kg), _f64(b_n), park)
    if _LEVELS_LAST[0] is longi and _LEVELS_LAST[1] == key:
        return _LEVELS_LAST[2]
    out = _longitudinal_levels(s, gd, rev, mass_kg, longi, b_n, park)
    _LEVELS_LAST[:] = [longi, key, out]
    return out


class _LonAxes:
    """accel and band95 of an ident.LongitudinalModel at one (s, mass, grade) along the throttle axis (u_b = 0)
    and the brake axis (u_t = 0), for an array of pedal inputs u in [0, 1]: the model's own operations in its
    order (LongitudinalModel._core, band95), elementwise on the same shapes, so every value is the model's bit
    for bit (np.std over the draws is called on the same (draws, n) C-ordered array). Computed once instead of
    per call: the mass scaling (_scaled, per model and mass) and every term that does not depend on u. Two
    terms are dropped as exact identities: the engaged factor 1.0 * drive, and on the throttle axis
    - min(k_b * 0, b_sat) where that is +0.0 for every parameter row (x - +0.0 == x for every double)."""

    __slots__ = ("eps", "band", "t1", "td", "b1", "bd", "kb1", "bs1", "kbd", "bsd", "v0", "g0", "zero1", "zerod")

    def __init__(self, longi, s: float, mass_kg, gd: float, th1: np.ndarray, thd: np.ndarray, eps: float) -> None:
        self.eps = eps
        self.band = (longi._band["brake"], longi._band["throttle"], longi._band["coast"])
        v = np.abs(np.asarray(s, float))
        gr = np.asarray(gd, float)
        sin_t = gr / np.sqrt(1.0 + gr * gr)
        g = longi.g
        for tag, th in (("1", th1), ("d", thd)):
            p, v_c, e_p, r0, r2, _kappa, k_b, b_sat, lam = (th[:, i].reshape(-1, 1) for i in range(th.shape[1]))
            m = np.maximum(v, v_c)
            c = r0 + r2 * v * v                                   # (r0 + r2 v v), as _core
            gs = lam * g * sin_t
            mb = np.minimum(k_b * np.asarray(0.0), b_sat)         # the throttle axis's brake term
            # throttle axis: ((u p - (1 - u) e_p) / max(v, v_c) - c) - gs [- mb, +0.0]
            setattr(self, "t" + tag, (p, e_p, m, c, gs, mb))
            setattr(self, "zero" + tag, bool(np.all(mb == 0.0)) and not bool(np.any(np.signbit(mb))))
            # brake axis: the u_t = 0 drive term and everything but the brake term, then - min(k_b u, b_sat)
            ut0 = np.asarray(0.0)
            drive = (ut0 * p - (1.0 - ut0) * e_p) / m
            setattr(self, "b" + tag, 1.0 * drive - c - gs)
            setattr(self, "kb" + tag, k_b)
            setattr(self, "bs" + tag, b_sat)
        self.v0, self.g0 = 0.0 * np.asarray(s, float), 0.0 * np.asarray(gd, float)

    def _thr(self, u, tag: str) -> np.ndarray:
        p, e_p, m, c, gs, mb = getattr(self, "t" + tag)
        ut = np.clip(np.asarray(u, float), 0.0, 1.0)
        a = ut * p                                            # the same ufuncs, in place (no new arrays)
        np.subtract(a, (1.0 - ut) * e_p, out=a)
        np.divide(a, m, out=a)
        np.subtract(a, c, out=a)
        np.subtract(a, gs, out=a)
        if not getattr(self, "zero" + tag):
            np.subtract(a, mb, out=a)
        return a

    def _brk(self, u, tag: str) -> np.ndarray:
        ub = np.clip(np.asarray(u, float), 0.0, 1.0)
        t = getattr(self, "kb" + tag) * ub
        np.minimum(t, getattr(self, "bs" + tag), out=t)
        return np.subtract(getattr(self, "b" + tag), t, out=t)

    def _half(self, A: np.ndarray, ut, ub) -> np.ndarray:
        bb, bt, bc = self.band
        h0 = np.where(ub >= self.eps, bb, np.where(ut >= self.eps, bt, bc))
        return np.hypot(h0, 1.96 * np.std(A, axis=0)) + self.v0 + self.g0

    def acc_t(self, u) -> np.ndarray:
        return self._thr(u, "1")[0]

    def acc_b(self, u) -> np.ndarray:
        return self._brk(u, "1")[0]

    def half_t(self, u) -> np.ndarray:
        return self._half(self._thr(u, "d"), np.asarray(u, float), np.asarray(0.0))

    def half_b(self, u) -> np.ndarray:
        return self._half(self._brk(u, "d"), np.asarray(0.0), np.asarray(u, float))


# The mass scaling of the last model and mass (_lon_axes): (model, mass bits, th1, thd). The model is held by
# reference, so its id cannot be reused while the entry stands.
_LON_SCALED: list = [None, None, None, None]


def _lon_axes(longi, s: float, mass_kg, gd: float) -> "_LonAxes | None":
    """_LonAxes when longi's accel and band95 are ident.LongitudinalModel's own (the same methods and
    internals) with parameter draws, the mass a float or None, else None (the caller's generic path)."""
    from . import ident  # noqa: PLC0415
    T, LM = type(longi), ident.LongitudinalModel
    if not all(getattr(T, n, None) is getattr(LM, n) for n in ("accel", "band95", "_core", "_scaled")):
        return None
    draws = getattr(longi, "_draws", None)
    if draws is None or not len(draws):
        return None
    if mass_kg is not None and (type(mass_kg) is bool or not isinstance(mass_kg, (float, int))):
        return None
    key = None if mass_kg is None else _f64(mass_kg)
    if _LON_SCALED[0] is not longi or _LON_SCALED[1] != key:
        _LON_SCALED[:] = [longi, key, longi._scaled(mass_kg), longi._scaled(mass_kg, draws)]
    return _LonAxes(longi, s, mass_kg, gd, _LON_SCALED[2], _LON_SCALED[3], float(ident._EPS_INPUT))


def _longitudinal_levels(s: float, gd: float, rev: bool, mass_kg, longi, b_n: float, park: bool) -> tuple:
    """longitudinal_levels at s = max(+-v, 0), gd = +-grade (the direction's), PARK_HOLD offered iff park."""
    band = _band_fn(longi)
    ax = _lon_axes(longi, s, mass_kg, gd)
    if ax is not None:
        acc_t, half_t, acc_b, half_b = ax.acc_t, ax.half_t, ax.acc_b, ax.half_b
    else:
        def acc_t(u):
            return _vcall(longi.accel, s, u, 0.0, mass_kg, gd)

        def half_t(u):
            return _vcall(band, s, u, 0.0, mass_kg, gd)

        def acc_b(u):
            return _vcall(longi.accel, s, 0.0, u, mass_kg, gd)

        def half_b(u):
            return _vcall(band, s, 0.0, u, mass_kg, gd)

    N = _AXIS_STEPS
    k_n = _normal_index(acc_b, b_n)
    _check_band(half_t, [0, N])
    _check_band(half_b, sorted({0, k_n, N}))
    t_ks = _chain(acc_t, half_t, 0, N)
    b_ks = _chain(acc_b, half_b, 0, k_n)
    if 0 < k_n < N:
        b_ks.append(k_n)
    b_ks += _chain(acc_b, half_b, k_n, N)

    pre = "R_" if rev else ""

    def level(name: str, drive: float, brk: float, normal: bool) -> LonLevel:
        thr_p, brk_p = (brk, drive) if rev else (drive, brk)
        return LonLevel(pre + name, float(thr_p), float(brk_p), False, bool(normal))

    # normal: no brake, or brake input <= B_n (the same as identified deceleration <= b_n, A monotone)
    out = [level("FULL", 1.0, 0.0, True)]
    out += [level(f"T{i + 1}", k / N, 0.0, True) for i, k in reversed(list(enumerate(t_ks)))]
    out.append(level("COAST", 0.0, 0.0, True))
    out += [level(f"B{i + 1}", 0.0, k / N, k <= k_n) for i, k in enumerate(b_ks)]
    out.append(level("FULL_BRAKE", 0.0, 1.0, k_n == N))
    if park:
        # standstill hold: no pedal (a held brake at a standstill selects reverse, §2.3.1); no deceleration
        # at rest, so the level is normal
        out.append(LonLevel("PARK_HOLD", 0.0, 0.0, True, True))
    return tuple(out)


def action_set(t_loop: float, t_delay: float, v: float, mass_kg: float, grade: float, gear_dir: int,
               longi, b_n: float, *, steer, dt_r: float, r79_intent: bool = False, r79: R79Limits | None = None,
               v_stand: float = 0.0, allow_reverse: bool = False) -> ActionSet:
    """The ActionSet of a search problem: steer_levels(v, steer, r79_intent, r79) and
    longitudinal_levels(...), dt = decision_step(t_loop, t_delay), and the replan period dt_r (§2.3.6:
    the smallest multiple of dt the measured compute fits, measured by the caller, E11). dt_r must be a
    multiple n >= 1 of dt to the rounding of n * dt."""
    dt = decision_step(t_loop, t_delay)
    n = round(float(dt_r) / dt)
    if n < 1 or abs(float(dt_r) - n * dt) > 4.0 * _EPS * n * dt:    # P: rounding of the product n * dt
        raise ValueError(f"dt_r = {dt_r} must be a multiple n >= 1 of dt = {dt} (§2.3.6)")
    return ActionSet(steer=steer_levels(v, steer, r79_intent, r79 if r79 is not None else R79Limits()),
                     lon=longitudinal_levels(v, mass_kg, grade, gear_dir, longi, b_n, v_stand=v_stand,
                                             allow_reverse=allow_reverse),
                     dt=dt, dt_r=float(dt_r))
