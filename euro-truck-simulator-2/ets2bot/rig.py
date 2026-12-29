"""Kinematic tractor-semitrailer plant, rig geometry and footprint (docs/architecture.md §2.3.1, §2.3.2, §3.2).

Package P1. Types come from `ets2bot.contracts` (§3.2 signatures are normative).

Frames and conventions (SCS world frame, x east, z south, y up):
  * yaw psi = 2*pi*heading; forward f(psi) = (-sin psi, -cos psi); right r(psi) = (cos psi, -sin psi);
    psi grows counter-clockwise (to the left), delta > 0 is a left (CCW) wheel angle, u > 0 is right;
  * truck-local frame: -z forward, +x right; a local point (lx, lz) is at P + lx*r - lz*f;
  * the state row is [x, z, psi1, theta, delta, v, g, u_t, u_b] (§3.2, STATE_DIM = 9); (x, z) is the
    REAR-AXLE CENTRE (§2.3.1, P1 deviation D1 adopted): the point without lateral slip, from which every
    RigGeometry length is measured. The placement is `rear + f(psi1) * z_rear`.

Plant (§2.3.1; Altafini, "Some properties of the general n-trailer", IJC 2001; off-axle hitch):
    x' = -v sin psi1, z' = -v cos psi1, psi1' = v tan(delta) / L_eff(|v|)   (E3 yaw gain, decision L1)
    psi2' = (v sin theta - a psi1' cos theta)/L2, theta = psi1 - psi2     (geometric L2, a: L1b)
    delta' = -k(|v|) u - c(|v|) delta,  |delta| <= max_delta              (ident.SteeringModel, E1/E2)
    u_t' = (thr - u_t)/tau_t, u_b' = (brk - u_b)/tau_b                    (E4 lags, decision L2)
    v' = A(v, u_t, u_b, m, grade)                                         (ident.LongitudinalModel, E4)
thr, brk are the commands leaving their pure delays in this step (the caller's per-node command pipe,
n_c = ceil(max(0, d_c - t_d)/dt) steps, actions.command_pipe_length); tau = 0 makes u the command.
Arcade transmission (§2.3.1, docs/notes.md, same rules as ets2bot/sim/plant.py), on
the effective pedals: g = +1: throttle drives, brake brakes; g = -1: the brake pedal drives backwards and
the throttle brakes; g = 0: no drive, and a throttle input selects g = +1 at once. Braking is friction:
it stops the rig and never reverses it; at a standstill the rig moves only once A(0, u_t, u_b) > 0. The
parking brake acts as a full service brake at once (its strength and lag are not identified; the sim
does the same). Reverse plans are disabled until E5 (actions, OF18); g = -1 rows are still integrated.
Input delay t_d: `step` applies its inputs from the start of the step. A plan is expressed in time
shifted by t_d: the executor propagates the measured state through the input already sent but not yet
effective (`step(X, u_prev, lon_prev, t_d, ...)`, §2.3.6 "Delay and drift"), and the input chosen for
plan step k then acts over plan step k. This is exact for every dt >= t_d, and dt = max(T_loop, t_d).

Integration (§2.3.6 item 3): vectorised classical RK4 over rows at the step dt; the lag states take
their exact exponential values at the RK4 stage times. The non-smooth plant events inside a step, the
friction stop (v reaches 0 under braking), the release from the hold (A(0, u(t)) turns positive as the
lagged pedals move) and the steering lock (|delta| reaches max_delta), are located (cubic Hermite
interpolant of the RK4 step; exact lag states for the release) and the step is split there; the rest
of the step runs in the new regime, so each RK4 segment integrates a smooth field.
"""
from __future__ import annotations

import bisect
import dataclasses
import json
import math
import os
import struct
import sys
from typing import Sequence

import numpy as np

from .contracts import STATE_DIM, ActionSet, LegalLimits, LonLevel, RigGeometry

__all__ = ["geometry_from_telemetry", "step", "footprint_points", "steady_offtracking",
           "state_from_telemetry", "lag_from_history", "derivative", "jackknife_limit", "RigSteering",
           "min_turn_radius", "lateral_target", "mirror_half", "OUTLINES", "STATE_DIM", "speed_knots",
           "integration_error", "e_int_at", "e_int_table_at", "e_int_dt_rs", "reload_e_int", "E_INT_FILE", "E_INT_SUBSTEPS",
           "plant_knots", "speed_reach", "e_int_windows", "e_int_speeds", "e_int_table", "E_INT_WINDOW_SAMPLES"]

# P: full turn in radians (heading is a fraction of a turn, §4.1 "δ, ψ1, ψ2, v, gear" M).
TAU = 2.0 * math.pi
# P: the §3.2 state row and its column indices.
_STATE_ROW = ("x", "z", "psi1", "theta", "delta", "v", "g", "u_t", "u_b")
assert len(_STATE_ROW) == STATE_DIM
IX, IZ, IPSI, ITH, IDE, IV, IG, IUT, IUB = range(STATE_DIM)
# L: Directive 96/53/EC Annex I values, quoted in ets2bot.contracts.LegalLimits (§4.1 rows "w",
# "tractor front, trailer rear, trailer front swing").
_LEGAL = LegalLimits()
# L/D: 96/53/EC Annex I 1.2(b) gives LegalLimits.w_body_conditioned to "superstructures of conditioned
# vehicles" (bodies built for goods at controlled temperature, insulated side walls). The SCS trailer
# `body.type` tokens of such bodies, as listed in the map's cargo bodyTypes (data/map/europe-cargoes.json), are these two. Counting
# "insulated" as conditioned can only widen the bound (conservative).
CONDITIONED_BODIES = frozenset({"refrigerated", "insulated"})
# P: IEEE-754 double precision. Root bracketing iterates until the bracket is one ulp wide; a bisection
# step halves it, so nmant + 1 = 53 halvings of [0, 1] always reach that.
_EPS = float(np.finfo(float).eps)
_ROOT_ITERS = int(np.finfo(float).nmant) + 1
# P: termination guard of the event splitting in `step`. A step has at most one lock event and as many
# stop / release events as the at-rest acceleration of two exponential lag states changes sign (a few);
# the guard only bounds the loop.
_MAX_SEGMENTS = _ROOT_ITERS


# ============================================================================================ telemetry
def _get(o, name, default=None):
    if isinstance(o, dict):
        return o.get(name, default)
    return getattr(o, name, default)


def _text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).split(b"\0", 1)[0].decode("utf-8", "replace")
    return str(v)


def _truck_wheels(t) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(z, steerable, radius) of the truck's wheels; only the first `wheel_count` entries are valid
    (the SDK leaves stale positions after them: the recorded snapshot has two)."""
    if not int(_get(t, "truck_cfg_valid", 1) or 0):
        raise ValueError("telemetry has no valid truck configuration (truck_cfg_valid == 0)")
    n = int(_get(t, "wheel_count", 0) or 0)
    if n <= 0:
        raise ValueError("telemetry reports no truck wheels (wheel_count == 0)")
    wp, st, rad = _get(t, "wheel_pos"), _get(t, "wheel_steerable"), _get(t, "wheel_radius")
    z = np.array([float(wp[i][2]) for i in range(n)])
    s = np.array([bool(st[i]) for i in range(n)])
    r = np.array([float(rad[i]) for i in range(n)]) if rad is not None else np.zeros(n)
    if not s.any() or s.all():
        raise ValueError("telemetry needs both steerable and non-steerable truck wheels")
    return z, s, r


def _trailer0(t):
    trs = _get(t, "trailer")
    if trs is None:
        return None
    try:
        tr = trs[0]
    except (IndexError, KeyError, TypeError):
        return None
    conn = int(_get(tr, "connected", 0) or 0)
    valid = int(_get(tr, "cfg_valid", 1) or 0)
    if not (conn and valid and int(_get(tr, "wheel_count", 0) or 0) > 0):
        return None
    return tr


def jackknife_limit(w: float, front_swing: float, tractor_front_from_kingpin: float) -> float:
    """θ_max (§2.3.2): smallest |theta| at which the trailer meets the tractor outside its front swing.

    Model (2-D, legal dimensions): every point of the semi-trailer ahead of the kingpin lies inside the
    front-swing circle of radius R = `front_swing` about the kingpin (96/53/EC Annex I: "any point at the
    front of the semi-trailer" within LegalLimits.kingpin_front_swing). That part can never touch anything outside the circle, and
    the part of the tractor inside it (fifth wheel, chassis) is under the trailer by construction. The
    tractor parts that can be hit are those ahead of the kingpin and outside the circle (the cab region
    C = tractor rectangle, x > 0, |p| > R). The trailer body behind the kingpin is the strip
    |y_2| <= w/2. Rotating the strip by theta, its edge first reaches C at C's corner
    P* = (sqrt(R^2 - (w/2)^2), w/2), where the edge line p.l2 = w/2 passes P*:
        R sin(phi* + theta) = w/2,  phi* = asin(w/(2R))  ->  theta_max = pi - 2 asin(w/(2R)).
    If the tractor front is inside the circle beside the cab corner, C is empty and theta_max = pi.
    """
    h = 0.5 * w
    if not (0.0 < h < front_swing):
        raise ValueError(f"half width {h} must lie in (0, front swing {front_swing})")
    x_star = math.sqrt(front_swing ** 2 - h ** 2)
    if tractor_front_from_kingpin <= x_star:
        return math.pi
    return math.pi - 2.0 * math.asin(h / front_swing)


def geometry_from_telemetry(t, cfg: dict[str, dict[str, str]], dims: dict | None = None) -> RigGeometry:
    """Rig geometry from telemetry (§2.3.2), legal dimensions where telemetry has none.

    `t`: a Telemetry-like object (shm.Telemetry fields; attribute or dict access). `cfg`: Bridge.configs()
    (used for the trailer `body.type`). `dims`: measured values (§3.2, §5 E7, OF6), any of
      tractor_front  E7 TractorBox.front (m ahead of the rear axle); replaces the legal front
      tractor_rear   E7 TractorBox.rear (m behind the rear axle); replaces the rear-tyre lower bound
      tractor_w      2 * TractorBox.half_width_body (m): the tractor body width
      mirror_half    TractorBox.half_width (m, mirrors included): the tractor's outer half-width
      mirror_rear, mirror_front   TractorBox.mirror_rear / mirror_front (m ahead of the rear axle): the
                     mirrors' fore-aft extent; both or neither (None counts as absent)
      trailer_w      the trailer width (E7 trailer box); replaces the legal 2.55 / 2.60 m
                     ("w" is accepted as the same key: a trailer record's width)
      trailer_front, trailer_rear, front_swing   E7 trailer box (m about the kingpin; front-swing radius)
      source         a provenance string.
    The runner passes {"tractor_front": box.front, "tractor_rear": box.rear, "tractor_w":
    2*box.half_width_body, "mirror_half": box.half_width, "mirror_rear": box.mirror_rear, "mirror_front":
    box.mirror_front} (§3.2 load_tractor_box note). Derived (§2.3.2): w = max(tractor_w, trailer width)
    (the body outline, C1 on lanes and e_max = (W - w)/2); mirror_half = the box half_width, w/2 without
    one; the outer outline widens the tractor to it over [mirror_rear, mirror_front], or over the tractor's
    whole length when the extent is absent (C2, and C1 at the paved edge). Unknown keys raise KeyError.
    Mark reference offsets (rd47, §2.3.8 mark pass, P4a): tractor_ref, the truck placement ahead of the rear
    axle, and trailer_ref, the trailer placement ahead of the kingpin (None without a trailer). A placement is
    its vehicle space's origin (the frame of wheel_pos and hook_position), and -z is forward there, so the
    origin lies z ahead of a local point at z: tractor_ref = the rear axle's z, trailer_ref = the trailer's
    hook_position z (M)."""
    cfg = cfg or {}
    dims = dict(dims or {})
    src = str(dims.pop("source", "measured:dims (§5 E7)"))
    z, steer_mask, rad = _truck_wheels(t)
    z_front, z_rear = float(z[steer_mask].mean()), float(z[~steer_mask].mean())
    L = z_rear - z_front                                           # M (§4.1 "L, a, L2")
    hook = _get(t, "hook_position")
    a = float(hook[2]) - z_rear                                    # M (§4.1 "L, a, L2")
    prov = {
        "L": "telemetry:wheel_pos,wheel_steerable (M, §4.1 'L, a, L2'): mean z non-steerable - mean z steerable",
        "a": "telemetry:hook_position.z - rear axle z (M, §4.1 'L, a, L2'); negative = ahead of the rear axle",
    }
    tractor_ref = z_rear                                           # M (rd47): the origin of wheel_pos's frame
    prov["tractor_ref"] = ("telemetry:wheel_pos (M, rd47): the truck placement (the vehicle-space origin of "
                           "wheel_pos) ahead of the rear axle = the rear axle's z (-z forward)")
    # §3.2 RigGeometry.track_half (M): half the track at the wheel centres of the front (steerable) axle,
    # max |x| of telemetry wheel_pos. The tyre edge lies outside it by half a tyre width, which telemetry
    # does not give; the wheel centre touches the boundary later, so it is the conservative stand-in for
    # C7's upper bound.
    wp = _get(t, "wheel_pos")
    track_half = max(abs(float(wp[i][0])) for i in range(len(z)) if steer_mask[i])
    prov["track_half"] = ("telemetry:wheel_pos x of the steerable (front) axle wheels (M): max |x|, the wheel "
                          "centres (tyre edge is half a tyre width further out; conservative for C7's upper "
                          "bound)")
    tr = _trailer0(t)
    L2 = None
    trailer_ref = None
    body_type = ""
    if tr is not None:
        m = int(_get(tr, "wheel_count"))
        twp = _get(tr, "wheel_pos")
        L2 = float(np.mean([float(twp[i][2]) for i in range(m)])) - float(_get(tr, "hook_position")[2])
        prov["L2"] = ("telemetry:trailer[0].wheel_pos,trailer[0].hook_position (M, §4.1 'L, a, L2'): "
                      "mean trailer wheel z - kingpin z")
        trailer_ref = float(_get(tr, "hook_position")[2])         # M (rd47): the origin of hook_position's frame
        prov["trailer_ref"] = ("telemetry:trailer[0].hook_position (M, rd47): the trailer placement (its "
                               "vehicle-space origin) ahead of the kingpin = the kingpin's z (-z forward)")
        tcfg = cfg.get("trailer.0") or cfg.get("trailer") or {}
        body_type = str(tcfg.get("body.type", "")) or _text(_get(tr, "body_type"))
    else:
        prov["L2"] = "no trailer connected (telemetry trailer[0].connected == 0)"
        prov["trailer_ref"] = "no trailer"

    conditioned = body_type in CONDITIONED_BODIES
    w_legal = _LEGAL.w_body_conditioned if conditioned else _LEGAL.w_body
    w_legal_prov = (f"law:96/53/EC I.1.2(b) {w_legal:.2f} m conditioned body ({body_type}) (L, §4.1 'w'; "
                    f"LegalLimits.w_body_conditioned)" if conditioned
                    else f"law:96/53/EC I.1.2(a) {w_legal:.2f} m (L, §4.1 'w'; LegalLimits.w_body)")
    # R: articulated length - kingpin-to-rear = front of the rig ahead of the kingpin; the kingpin is -a
    # ahead of the rear axle (M).
    front_of_kingpin = _LEGAL.len_articulated - _LEGAL.kingpin_to_rear
    tractor_front = front_of_kingpin - a
    prov["tractor_front"] = (f"law:96/53/EC I.1.1 {_LEGAL.len_articulated:.2f} - I.1.6 {_LEGAL.kingpin_to_rear:.2f}"
                             f" = {front_of_kingpin:.2f} m ahead of the kingpin (L/R, §4.1; LegalLimits."
                             "len_articulated - LegalLimits.kingpin_to_rear) + kingpin offset -a (M)")
    # §2.3.2 decision R1: the E7 tractor box (game model data) when available (dims["tractor_rear"]); until
    # then the rear edge of the rearmost tyre, a measured LOWER BOUND (M). No law bounds the overhang.
    tractor_rear = float(np.max(z + rad)) - z_rear
    prov["tractor_rear"] = ("telemetry:wheel_pos+wheel_radius rear tyre edge (M), LOWER BOUND until the E7 "
                            "tractor box exists (§2.3.2 R1, OF19); pass it as dims['tractor_rear']")
    front_swing = _LEGAL.kingpin_front_swing
    prov["front_swing"] = (f"law:96/53/EC Annex I 4.4 front swing radius {front_swing:.2f} m (L, §4.1; "
                           "LegalLimits.kingpin_front_swing)")
    if L2 is not None:
        trailer_front = front_swing
        trailer_rear = _LEGAL.kingpin_to_rear
        prov["trailer_front"] = (f"law:96/53/EC Annex I 4.4 {trailer_front:.2f} m ahead of the kingpin (L, §4.1;"
                                 " LegalLimits.kingpin_front_swing); the rectangle front at the swing radius "
                                 "covers every legal front (conservative)")
        prov["trailer_rear"] = (f"law:96/53/EC I.1.6 {trailer_rear:.2f} m kingpin to rear (L, §4.1; "
                                "LegalLimits.kingpin_to_rear)")
    else:
        trailer_front = trailer_rear = 0.0
        prov["trailer_front"] = prov["trailer_rear"] = "no trailer"

    if "w" in dims:                                                # a trailer record's width
        if "trailer_w" in dims and float(dims["trailer_w"]) != float(dims["w"]):
            raise ValueError("dims 'w' and 'trailer_w' are the same key (the trailer width) and differ")
        dims["trailer_w"] = dims.pop("w")
    vals = {"tractor_front": tractor_front, "tractor_rear": tractor_rear, "trailer_front": trailer_front,
            "trailer_rear": trailer_rear, "front_swing": front_swing}
    measured = {"tractor_w": None, "mirror_half": None, "trailer_w": None}
    extent = {}
    for k in ("mirror_rear", "mirror_front"):
        if k in dims:
            x = dims.pop(k)
            if x is not None:
                x = float(x)
                if not math.isfinite(x):
                    raise ValueError(f"dims[{k!r}] = {x!r} must be finite (m ahead of the rear axle)")
                extent[k] = x
    for k, v in dims.items():
        if k not in vals and k not in measured:
            raise KeyError(f"unknown dims key {k!r}; allowed: {sorted(set(vals) | set(measured) | {'w', 'source'})}")
        x = float(v)
        if not (math.isfinite(x) and x > 0.0):
            raise ValueError(f"dims[{k!r}] = {v!r} must be a positive finite length (m)")
        if L2 is None and k in ("trailer_front", "trailer_rear", "trailer_w"):
            continue
        if k in measured:
            measured[k] = x
            continue
        vals[k] = x
        what = "the legal front" if k == "tractor_front" else (
            "the rear-tyre lower bound" if k == "tractor_rear" else "the legal bound")
        prov[k] = f"{src} (M, replaces {what})"
    # §2.3.2 "rig body width w": max(tractor body width, trailer width); the trailer width is the E7 trailer
    # box, else the legal width (which bounds real trailers, not the game's models); without a trailer and
    # without a box, the legal width.
    parts = []
    if measured["tractor_w"] is not None:
        parts.append((measured["tractor_w"], f"tractor body {measured['tractor_w']:.4f} m = 2 TractorBox."
                                             f"half_width_body ({src}, M)"))
    if L2 is not None:
        tw = measured["trailer_w"]
        parts.append((tw, f"trailer {tw:.4f} m ({src}, M)") if tw is not None else (w_legal, w_legal_prov))
    elif not parts:
        parts.append((w_legal, w_legal_prov))
    w = max(x for x, _ in parts)
    prov["w"] = "max(" + "; ".join(t for _, t in parts) + f") = {w:.4f} m (§2.3.2 'rig body width w')"
    if measured["mirror_half"] is not None:
        mirror_half = measured["mirror_half"]
        if measured["tractor_w"] is not None and mirror_half < 0.5 * measured["tractor_w"]:
            raise ValueError("dims mirror_half (box half_width, mirrors included) is below tractor_w / 2")
        prov["mirror_half"] = (f"{src}: TractorBox.half_width {mirror_half:.4f} m, mirrors included (M), over "
                               "the tractor's whole length until E7 gives the mirrors' z-span (§2.3.2, OF30)")
    else:
        mirror_half = 0.5 * w
        prov["mirror_half"] = "no tractor box: w/2 (§2.3.2 'tractor outer half-width')"
    vals["w"] = w
    if extent:
        if len(extent) != 2:
            raise ValueError("dims mirror_rear and mirror_front come together (the mirrors' fore-aft extent)")
        m_r, m_f = extent["mirror_rear"], extent["mirror_front"]
        if not (-vals["tractor_rear"] <= m_r < m_f <= vals["tractor_front"]):
            raise ValueError(f"mirror extent [{m_r}, {m_f}] m must lie within the tractor "
                             f"[-{vals['tractor_rear']}, {vals['tractor_front']}] m")
        prov["mirror_extent"] = (f"{src}: TractorBox.mirror_rear..mirror_front = {m_r:.4f}..{m_f:.4f} m ahead of "
                                 "the rear axle, the union of the mirror pieces' z-ranges (M, §2.3.2)")
    else:
        m_r = m_f = None
        prov["mirror_extent"] = "none: the outer outline widens the tractor over its whole length (§2.3.2)"

    if L2 is not None:
        theta_max = jackknife_limit(vals["w"], vals["front_swing"], vals["tractor_front"] + a)
        prov["theta_max"] = ("R (§2.3.2, §4.1 'θ_max'): pi - 2 asin(w / (2 R_swing)), the trailer body edge "
                             "meeting the tractor outside the front-swing circle (rig.jackknife_limit)")
    else:
        theta_max = math.pi
        prov["theta_max"] = "no trailer: no articulation (P)"
    return RigGeometry(L=L, a=a, L2=L2, w=vals["w"], mirror_half=mirror_half, track_half=track_half,
                       tractor_front=vals["tractor_front"], tractor_rear=vals["tractor_rear"],
                       trailer_front=vals["trailer_front"], trailer_rear=vals["trailer_rear"],
                       theta_max=theta_max, provenance=prov, mirror_rear=m_r, mirror_front=m_f,
                       tractor_ref=tractor_ref, trailer_ref=trailer_ref)


def _wrap(a):
    return (a + math.pi) % TAU - math.pi


def state_from_telemetry(t, u_lag: tuple[float, float] | None = None, *,
                         lag_from_telemetry: bool = False) -> np.ndarray:
    """The §3.2 state row [x, z, psi1, theta, delta, v, g, u_t, u_b] from telemetry; (x, z) = rear-axle
    centre (§2.3.1, D1 adopted).

    psi1 = 2 pi heading; theta = psi1 - 2 pi trailer[0].heading (wrapped; 0 without trailer);
    delta = bicycle-equivalent angle of the steerable wheels (the vehicle.front_wheel_angle rule named in
    §2.3.1: atan of the mean tangent of 2 pi wheel_steering); v = speed; g = sign(gear).
    Lag states (§2.3.1 L2 "Initial values"): `u_lag` = (u_t, u_b) propagated from the executor's command
    history (`lag_from_history`); or, once E4 has confirmed that telemetry effective_throttle /
    effective_brake are the lagged inputs, `lag_from_telemetry=True` reads them. Without either the two
    columns are NaN (unknown): `step` refuses such a row."""
    z, steer_mask, _ = _truck_wheels(t)
    z_rear = float(z[~steer_mask].mean())
    pl = _get(t, "placement")
    psi1 = TAU * float(_get(pl, "heading"))
    f1 = np.array([-math.sin(psi1), -math.cos(psi1)])
    rear = np.array([float(_get(pl, "x")), float(_get(pl, "z"))]) - f1 * z_rear
    tr = _trailer0(t)
    theta = 0.0
    if tr is not None:
        theta = _wrap(psi1 - TAU * float(_get(_get(tr, "placement"), "heading")))
    ws = _get(t, "wheel_steering")
    n = len(z)
    tans = [math.tan(TAU * float(ws[i])) for i in range(n) if steer_mask[i]]
    delta = math.atan(float(np.mean(tans))) if tans else 0.0
    gear = int(_get(t, "gear", 0) or 0)
    g = float(np.sign(gear))
    if u_lag is not None:
        ut, ub = (float(x) for x in u_lag)
    elif lag_from_telemetry:
        ut, ub = float(_get(t, "effective_throttle")), float(_get(t, "effective_brake"))
    else:
        ut = ub = math.nan
    return np.array([rear[0], rear[1], psi1, theta, delta, float(_get(t, "speed")), g, ut, ub])


def _lag_channel(history, col: int, t_now: float, delay: float, tau: float) -> float:
    """Effective input at t_now: piecewise-constant commands (sent at history[i][0]) through a pure delay
    and a first-order lag (exact exponential per constant piece). Before the first entry the first
    command is taken as held long enough to have settled (start the history with the axes' initial
    state, e.g. (t0, 0, 0))."""
    u = float(history[0][col])
    t_prev = None
    c_prev = u
    for i, row in enumerate(history):
        t_on = float(row[0]) + delay                     # this command leaves the pure delay at t_on
        if t_on > t_now:
            break
        if t_prev is not None and tau > 0.0:
            u = c_prev + (u - c_prev) * math.exp(-(t_on - t_prev) / tau)
        elif t_prev is not None:
            u = c_prev
        t_prev, c_prev = t_on, float(row[col])
    if t_prev is not None:
        u = c_prev + (u - c_prev) * math.exp(-(t_now - t_prev) / tau) if tau > 0.0 else c_prev
    return float(u)


def lag_from_history(history, t_now: float, longi) -> tuple[float, float]:
    """(u_t, u_b) at t_now from the executor's command history [(t_sent, throttle, brake), ...] (sorted)
    through longi's identified pure delays and first-order lags (§2.3.1 L2 "Initial values", the
    fallback while E4 has not confirmed telemetry's effective pedals)."""
    if not len(history):
        raise ValueError("empty command history")
    return (_lag_channel(history, 1, t_now, float(getattr(longi, "throttle_delay", 0.0)),
                         float(getattr(longi, "throttle_lag", 0.0))),
            _lag_channel(history, 2, t_now, float(getattr(longi, "brake_delay", 0.0)),
                         float(getattr(longi, "brake_lag", 0.0))))


# ============================================================================================ yaw gain
def _interp_const(v, centres: np.ndarray, vals: np.ndarray):
    """Linear between band centres, constant beyond the outermost bands (§2.3.1 L1 convention)."""
    return np.interp(np.abs(np.asarray(v, dtype=float)), centres, vals)


def _interp_scalar(x: float, xp: list, fp: list) -> float:
    """np.interp(x, xp, fp) for one finite double x, in numpy's own operations and order (its arr_interp:
    the bracket xp[j] <= x < xp[j + 1] by bisection, fp[j] at a knot, slope (fp[j+1] - fp[j])/(xp[j+1] - xp[j])
    times (x - xp[j]) plus fp[j], the other end when that is NaN; fp[0] / fp[-1] outside): bit-identical, without
    numpy's per-call overhead."""
    n = len(xp)
    if n == 1:
        return fp[0] if x <= xp[0] else fp[-1]
    if x < xp[0]:
        return fp[0]
    if x > xp[-1]:
        return fp[-1]
    j = bisect.bisect_right(xp, x) - 1
    if j == n - 1 or xp[j] == x:
        return fp[j]
    slope = (fp[j + 1] - fp[j]) / (xp[j + 1] - xp[j])
    y = slope * (x - xp[j]) + fp[j]
    if y != y:
        y = slope * (x - xp[j + 1]) + fp[j + 1]
        if y != y and fp[j] == fp[j + 1]:
            y = fp[j]
    return y


def _scalar_table(xp, *fps):
    """(xp, *fps) as lists of doubles for _interp_scalar / bisect, or None when xp is not strictly increasing
    and finite or a column is not finite (then the numpy path is kept)."""
    cols = [np.asarray(q, float).reshape(-1) for q in (xp, *fps)]
    x = cols[0]
    if not len(x) or any(len(q) != len(x) or not np.all(np.isfinite(q)) for q in cols) or not np.all(np.diff(x) > 0.0):
        return None
    return tuple([float(q) for q in col] for col in cols)


def _scalar_arg(v):
    """|v| as a double when v is one real number that is not NaN (the scalar paths), else None."""
    if type(v) is float or type(v) is int or (isinstance(v, np.floating) and not isinstance(v, np.ndarray)):
        x = abs(float(v))
        return x if x == x else None
    return None


def _ident_kc(steer):
    """(v_pts, k_pts, c_pts) for the scalar path when steer's k and c are ident.SteeringModel's (np.interp of
    |v| on those tables, returned as a float for a scalar), else None."""
    from . import ident  # noqa: PLC0415
    t = type(steer)
    if getattr(t, "k", None) is not ident.SteeringModel.k or getattr(t, "c", None) is not ident.SteeringModel.c:
        return None
    return _scalar_table(steer.v_pts, steer.k_pts, steer.c_pts)


class _IdentRig:
    """One identified rig of E3 (kinematic.json "rigs" entry, or the file's top level)."""

    def __init__(self, label: str, d: dict) -> None:
        self.label = label
        le = d.get("L_eff_by_speed") or []
        self.centres = np.array([0.5 * (r["v"][0] + r["v"][1]) for r in le], dtype=float)
        self.L = np.array([r["L_eff_m"] for r in le], dtype=float)
        self.ci = np.array([r["L_eff_ci95"] for r in le], dtype=float).reshape(-1, 2)
        self.bands = [(float(r["v"][0]), float(r["v"][1])) for r in le]
        ay = d.get("by_speed") or d.get("a_y_valid_by_speed") or []
        self.ay_hi = np.array([r["v"][1] for r in ay], dtype=float)
        self.ay = np.array([r["a_y_valid"] for r in ay], dtype=float)
        self.cargo_mass_kg = d.get("cargo_mass_kg")
        self.total_mass_kg = d.get("total_mass_kg")

    def ay_table(self):
        """(ay_hi, ay) as lists for a_y_valid_at's scalar path (_scalar_table), built at first use."""
        d = self.__dict__
        if "_ay_tab" not in d:
            d["_ay_tab"] = _scalar_table(self.ay_hi, self.ay)
        return d["_ay_tab"]

    def a_y_valid(self, v) -> np.ndarray:
        """Value of the speed band containing |v|; the outermost band's value beyond (§2.3.3 table)."""
        j = np.searchsorted(self.ay_hi, np.abs(np.asarray(v, dtype=float)), side="left")
        return self.ay[np.minimum(j, len(self.ay) - 1)]


def _ident_rigs(kin: dict | None) -> list[_IdentRig]:
    if not kin:
        return []
    rigs = [_IdentRig(str(k), d) for k, d in (kin.get("rigs") or {}).items() if d.get("L_eff_by_speed")]
    if not rigs and kin.get("L_eff_by_speed"):
        top = dict(kin)
        top.setdefault("by_speed", kin.get("a_y_valid_by_speed"))
        rigs = [_IdentRig(str((kin.get("rig") or {}).get("period", "file")), top)]
    return [r for r in rigs if len(r.L) and len(r.ay)]


class RigSteering:
    """Steering model of the current rig (§2.3.1 decisions L1, L3): ident's SteeringModel actuator
    (k, c, delay, max_delta) with this rig's tractor yaw gain L_eff(|v|) and the C5 bound a_y,valid(v).

    L_eff per speed band of the prior rig, whichever of the two has the narrower 95 % interval:
      * prior: the identified rig nearest in mass (kinematic.json "rigs"); its interval is the envelope
        of all identified rigs' CI95 at that band centre (each rig read with the same convention);
      * current-rig estimate: `online.estimate(v_lo, v_hi) -> (L_eff, ci_lo, ci_hi) | None`, the E3
        online estimator over this job's ticks (fed by the executor; call `refresh()` after updates).
    Values are linear between band centres and constant beyond the outermost bands. Without an E3 file
    the yaw gain is the geometric L and the model is provisional (live driving refused, §5).
    Mass covariate: total mass when every identified rig records one, else cargo mass (kinematic.json
    records cargo mass only; OF16 asks whether mass is the right covariate at all).
    a_y,valid(v): the identified rig `rig_id`'s band value, else (a new rig) the band-wise minimum over
    the identified rigs (L3); the outermost band's value beyond the logged speeds (§2.3.3, OF16)."""

    def __init__(self, steer, geom: RigGeometry, *, cargo_mass_kg: float | None = None,
                 total_mass_kg: float | None = None, rig_id: str | None = None, online=None) -> None:
        self.base = steer
        self.geom = geom
        self.online = online
        self.rig_id = rig_id
        self.prior_mass_key: str | None = None
        self.delay = float(steer.delay)
        self.max_delta = getattr(steer, "max_delta", None)
        kin = getattr(steer, "kinematic", None)
        self.rigs = _ident_rigs(kin)
        self.kinematic_provisional = (not self.rigs) or bool((kin or {}).get("provisional", True))
        self.provisional = bool(getattr(steer, "provisional", True)) or self.kinematic_provisional
        self.prior = self._nearest(cargo_mass_kg, total_mass_kg) if self.rigs else None
        self.refresh()

    def __getattr__(self, name):
        if name == "base":
            raise AttributeError(name)
        return getattr(self.base, name)

    def k(self, v):
        x = _scalar_arg(v)
        if x is not None:
            tab = self._kc_table()
            if tab is not None:                          # ident's np.interp on (v_pts, k_pts), in Python
                return float(_interp_scalar(x, tab[0], tab[1]))
        return self.base.k(v)

    def c(self, v):
        x = _scalar_arg(v)
        if x is not None:
            tab = self._kc_table()
            if tab is not None:
                return float(_interp_scalar(x, tab[0], tab[2]))
        return self.base.c(v)

    def _kc_table(self):
        """The base model's (v_pts, k_pts, c_pts) for the scalar path (_ident_kc), built at first use."""
        d = self.__dict__
        if "_kc_tab" not in d:
            d["_kc_tab"] = _ident_kc(self.base)
        return d["_kc_tab"]

    def _nearest(self, cargo, total) -> _IdentRig:
        if len(self.rigs) == 1:
            return self.rigs[0]
        if total is not None and all(r.total_mass_kg is not None for r in self.rigs):
            key, m = "total_mass_kg", float(total)
        elif cargo is not None and all(r.cargo_mass_kg is not None for r in self.rigs):
            key, m = "cargo_mass_kg", float(cargo)
        else:
            raise ValueError("choosing the L_eff prior needs the rig mass (cargo_mass_kg or total_mass_kg)")
        self.prior_mass_key = key
        return min(self.rigs, key=lambda r: abs(float(getattr(r, key)) - m))

    def refresh(self) -> None:
        """Recompute the per-band selection (after the online estimator has new data)."""
        if self.prior is None:
            self.centres = None
            self.sources = ["geometric L (no E3 file, provisional)"]
            return
        p = self.prior
        lo = np.min([_interp_const(p.centres, r.centres, r.ci[:, 0]) for r in self.rigs], axis=0)
        hi = np.max([_interp_const(p.centres, r.centres, r.ci[:, 1]) for r in self.rigs], axis=0)
        L, ci_lo, ci_hi = p.L.copy(), lo, hi
        src = [f"prior:{p.label}"] * len(L)
        if self.online is not None:
            for j, (a, b) in enumerate(p.bands):
                est = self.online.estimate(a, b)
                if est is None:
                    continue
                Lo, Llo, Lhi = (float(x) for x in est)
                if all(math.isfinite(x) for x in (Lo, Llo, Lhi)) and (Lhi - Llo) < (ci_hi[j] - ci_lo[j]):
                    L[j], ci_lo[j], ci_hi[j], src[j] = Lo, Llo, Lhi, "online"
        self.centres, self._L, self._lo, self._hi, self.sources = p.centres, L, ci_lo, ci_hi, src
        self.__dict__.pop("_L_tab", None)                # L_eff's scalar table, rebuilt from these

    def L_eff(self, v):
        if self.centres is None:
            return np.full(np.shape(v), float(self.geom.L)) if np.ndim(v) else float(self.geom.L)
        x = _scalar_arg(v)
        if x is not None:
            d = self.__dict__
            if "_L_tab" not in d:                        # built at first use after refresh()
                d["_L_tab"] = _scalar_table(self.centres, self._L)
            tab = d["_L_tab"]
            if tab is not None:                          # np.interp's path, in Python (_interp_scalar)
                return float(_interp_scalar(x, tab[0], tab[1]))
        out = _interp_const(v, self.centres, self._L)
        return out if np.ndim(v) else float(out)

    def L_eff_interval(self, v) -> tuple:
        """95 % interval of the selected L_eff at |v| (same interpolation)."""
        if self.centres is None:
            return (math.nan, math.nan)
        return (_interp_const(v, self.centres, self._lo), _interp_const(v, self.centres, self._hi))

    def yaw_rate(self, v, delta):
        """psi1' = v tan(delta) / L_eff(|v|) (§2.3.1)."""
        return np.asarray(v, dtype=float) * np.tan(np.asarray(delta, dtype=float)) / self.L_eff(v)

    def a_y_valid_at(self, v):
        """C5 bound a_y,valid(v, rig) (m/s^2); None without an E3 file (no verified bound at all)."""
        if not self.rigs:
            return None
        own = [r for r in self.rigs if self.rig_id is not None and r.label == self.rig_id]
        x = _scalar_arg(v)
        if x is not None:
            tabs = [r.ay_table() for r in (own or self.rigs)]
            if all(t is not None for t in tabs):
                # each rig's band value (searchsorted 'left' on increasing band ends = bisect_left); their least
                # (np.min's value: finite values, and no zero whose sign a tie could choose)
                vals = [t[1][min(bisect.bisect_left(t[0], x), len(t[1]) - 1)] for t in tabs]
                if len(vals) == 1 or 0.0 not in vals:
                    return min(vals)
        vals = np.min([r.a_y_valid(v) for r in (own or self.rigs)], axis=0)
        return vals if np.ndim(v) else float(vals)


def min_turn_radius(steer, geom: RigGeometry) -> float:
    """R_min = L_eff(0) / tan(max_delta) (§2.4.4 floors, §4.1 s0): the rear-axle radius at full lock at
    walking speed, with the rig's identified yaw gain (RigSteering), else the geometric L (provisional)."""
    md = getattr(steer, "max_delta", None)
    if md is None or not md > 0.0:
        raise ValueError("the steering model has no max_delta")
    yr_ok = callable(getattr(steer, "L_eff", None)) and not getattr(steer, "kinematic_provisional", True)
    L = float(steer.L_eff(0.0)) if yr_ok else float(geom.L)
    return L / math.tan(float(md))


# ============================================================================================ plant
def _vcall(fn, *args, shape: tuple | None = None) -> np.ndarray:
    """Call an ident model function on arrays; fall back to element-wise calls for scalar-only models.
    `shape`: the known broadcast shape of the arguments (saves recomputing it)."""
    if shape is None:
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


_TABLE: list = [None, None]          # single-entry identity cache: (levels object, (n, 3) array)


def _level_table(levels) -> np.ndarray:
    if isinstance(levels, ActionSet):
        levels = levels.lon
    if _TABLE[0] is levels:
        return _TABLE[1]
    tab = np.array([[lv.throttle, lv.brake, float(lv.parking_brake), float(lv.normal)] for lv in levels],
                   dtype=float)
    _TABLE[0], _TABLE[1] = levels, tab
    return tab


def _commands(lon, levels, n: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """(throttle command, brake command, parking brake, brake level normal) leaving the pure delays in this
    step, per row.
    `lon`: (N, 2) ActionSet indices (column 0 = throttle channel, 1 = brake / parking channel; needs
    `levels`) or LonLevels of that shape; a 1-D `lon` uses the same level for both channels (n_c = 0)."""
    if isinstance(lon, LonLevel):
        lon = [lon]
    arr = lon if isinstance(lon, np.ndarray) else np.asarray(lon, dtype=object)
    if arr.ndim == 0:
        arr = arr.reshape(1)
    if arr.dtype == object and arr.size and isinstance(arr.flat[0], LonLevel):
        tab = np.array([[lv.throttle, lv.brake, float(lv.parking_brake), float(lv.normal)] for lv in arr.ravel()],
                       dtype=float)
        idx = np.arange(arr.size).reshape(arr.shape)
    else:
        if levels is None:
            raise TypeError("lon holds indices into the ActionSet table: pass levels=<ActionSet or its .lon>")
        tab = _level_table(levels)
        idx = np.asarray(arr, dtype=int)
    if idx.ndim == 1:
        idx = np.stack([idx, idx], axis=1)
    if idx.ndim != 2 or idx.shape[1] != 2:
        raise ValueError("lon must have shape (N, 2) (throttle channel, brake channel) or (N,)")
    if len(idx) == 1 and n != 1:
        idx = np.broadcast_to(idx, (n, 2))
    if len(idx) != n:
        raise ValueError(f"{len(idx)} longitudinal inputs for {n} state rows")
    # P: parking and normal stored 0.0 / 1.0
    return tab[idx[:, 0], 0], tab[idx[:, 1], 1], tab[idx[:, 1], 2] > 0.5, tab[idx[:, 1], 3] > 0.5


class _Rows:
    """Per-row inputs of one step and the regime of the current segment: `stopped` (friction holds the
    rig at rest) and `lock` (+1 / -1: the wheel is at +/- max_delta and the input pushes it outward;
    0: free). A free row integrates the smooth field, so a crossing is located on its continuation."""
    __slots__ = ("u", "d", "ct", "cb", "park", "fwd", "rev", "gd", "stopped", "lock")

    def take(self, idx) -> "_Rows":
        o = _Rows()
        for k in self.__slots__:
            setattr(o, k, getattr(self, k)[idx])
        return o


class _Model:
    __slots__ = ("L", "a", "L2", "md", "steer", "yaw", "longi", "m", "tau_t", "tau_b")


def _lag_at(Y: np.ndarray, q: _Rows, mdl: _Model, s: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Exact lag states s after the segment start (constant commands): u = c + (u0 - c) exp(-s / tau)."""
    ut0, ub0 = Y[:, IUT], Y[:, IUB]
    et = np.exp(-s / mdl.tau_t) if mdl.tau_t > 0.0 else 0.0
    eb = np.exp(-s / mdl.tau_b) if mdl.tau_b > 0.0 else 0.0
    return q.ct + (ut0 - q.ct) * et, q.cb + (ub0 - q.cb) * eb


def _model_pedals(Y: np.ndarray, q: _Rows) -> tuple[np.ndarray, np.ndarray]:
    """(drive, brake) inputs of the longitudinal map from the effective pedals (arcade mapping)."""
    ut, ub = Y[:, IUT], Y[:, IUB]
    drive = np.where(q.rev, ub, np.where(q.fwd, ut, 0.0))
    brk = np.where(q.park, 1.0, np.where(q.rev, ut, ub))
    return drive, brk


def _field(Y: np.ndarray, q: _Rows, mdl: _Model) -> np.ndarray:
    """Time derivative of the state columns (the g column is constant)."""
    psi, th, de, v = Y[:, IPSI], Y[:, ITH], Y[:, IDE], Y[:, IV]
    shp = v.shape
    av = np.abs(v)
    k = _vcall(mdl.steer.k, av, shape=shp)
    c = _vcall(mdl.steer.c, av, shape=shp)
    dde = -k * q.u - c * de
    if mdl.md is not None:             # at the lock the wheel can only move back inward
        dde = np.where(q.lock > 0, np.minimum(dde, 0.0), np.where(q.lock < 0, np.maximum(dde, 0.0), dde))
    drive, brk = _model_pedals(Y, q)
    acc = _vcall(mdl.longi.accel, q.d * v, drive, brk, mdl.m, q.gd, shape=shp)
    dv = np.where(q.stopped, 0.0, q.d * acc)
    if mdl.yaw is not None:
        w1 = _vcall(mdl.yaw, v, de, shape=shp)
    else:
        w1 = v * np.tan(de) / mdl.L
    F = np.zeros_like(Y)
    F[:, IX] = -v * np.sin(psi)
    F[:, IZ] = -v * np.cos(psi)
    F[:, IPSI] = w1
    if mdl.L2 is not None:
        F[:, ITH] = w1 - (v * np.sin(th) - mdl.a * w1 * np.cos(th)) / mdl.L2
    F[:, IDE] = dde
    F[:, IV] = dv
    if mdl.tau_t > 0.0:
        F[:, IUT] = (q.ct - Y[:, IUT]) / mdl.tau_t
    if mdl.tau_b > 0.0:
        F[:, IUB] = (q.cb - Y[:, IUB]) / mdl.tau_b
    return F


def _rk4(Y: np.ndarray, h: np.ndarray, q: _Rows, mdl: _Model) -> tuple[np.ndarray, np.ndarray]:
    """Classical RK4 for the mechanical states; the lag states take their exact values at the stage
    times (linear first-order ODE with a constant command), so the field is exact in them."""
    H = h[:, None]
    half = 0.5 * h
    ut_h, ub_h = _lag_at(Y, q, mdl, half)
    ut_1, ub_1 = _lag_at(Y, q, mdl, h)
    k1 = _field(Y, q, mdl)
    Y2 = Y + 0.5 * H * k1
    Y2[:, IUT], Y2[:, IUB] = ut_h, ub_h
    k2 = _field(Y2, q, mdl)
    Y3 = Y + 0.5 * H * k2
    Y3[:, IUT], Y3[:, IUB] = ut_h, ub_h
    k3 = _field(Y3, q, mdl)
    Y4 = Y + H * k3
    Y4[:, IUT], Y4[:, IUB] = ut_1, ub_1
    k4 = _field(Y4, q, mdl)
    Yn = Y + (H / 6.0) * (k1 + 2.0 * k2 + 2.0 * k3 + k4)
    Yn[:, IUT], Yn[:, IUB] = ut_1, ub_1
    return Yn, k1


def _hermite_root(y0, y1, g0, g1) -> np.ndarray:
    """First zero in (0, 1] of the cubic Hermite interpolant p(s) with p(0)=y0 > 0, p(1)=y1 <= 0,
    p'(0)=g0, p'(1)=g1 (derivatives scaled by the step). Safeguarded Newton on the bracket [lo, hi]."""
    lo = np.zeros_like(y0)
    hi = np.ones_like(y0)
    s = np.clip(y0 / np.where(y0 - y1 > 0.0, y0 - y1, 1.0), 0.0, 1.0)      # secant start

    def p(s):
        s2, s3 = s * s, s * s * s
        return ((2 * s3 - 3 * s2 + 1) * y0 + (s3 - 2 * s2 + s) * g0 + (-2 * s3 + 3 * s2) * y1
                + (s3 - s2) * g1)

    def dp(s):
        s2 = s * s
        return (6 * s2 - 6 * s) * (y0 - y1) + (3 * s2 - 4 * s + 1) * g0 + (3 * s2 - 2 * s) * g1

    for _ in range(_ROOT_ITERS):
        ps = p(s)
        pos = ps > 0.0
        lo = np.where(pos, s, lo)
        hi = np.where(pos, hi, s)
        if np.all(hi - lo <= _EPS):
            break
        d = dp(s)
        with np.errstate(divide="ignore", invalid="ignore"):
            sn = s - ps / d
        bad = ~np.isfinite(sn) | (sn <= lo) | (sn >= hi)
        s = np.where(bad, 0.5 * (lo + hi), sn)
    return hi


def _first_positive(fn, n: int) -> np.ndarray:
    """Smallest fraction s in (0, 1] with fn(s) > 0, where fn(0) <= 0 < fn(1) and fn has one sign change
    (vectorised over n rows). Regula falsi (Illinois) alternating with bisection: the bracket at least
    halves every two evaluations, so it reaches one ulp within 2 (nmant + 1) evaluations."""
    lo, hi = np.zeros(n), np.ones(n)
    flo, fhi = fn(lo), fn(hi)
    for it in range(2 * _ROOT_ITERS):
        if np.all(hi - lo <= _EPS):
            break
        if it % 2:
            s = 0.5 * (lo + hi)
        else:
            with np.errstate(divide="ignore", invalid="ignore"):
                s = lo - flo * (hi - lo) / (fhi - flo)
            s = np.where(np.isfinite(s) & (s > lo) & (s < hi), s, 0.5 * (lo + hi))
        fs = fn(s)
        pos = fs > 0.0
        lo, flo = np.where(pos, lo, s), np.where(pos, 0.5 * flo, fs)   # Illinois: halve the kept end
        hi, fhi = np.where(pos, s, hi), np.where(pos, fs, fhi)
    return hi


def _prepare(X, u_s, lon, geom, steer, longi, mass_kg, grade, levels, dt=None, r79=None):
    X2 = np.atleast_2d(np.asarray(X, dtype=float))
    if X2.shape[1] != STATE_DIM:
        raise ValueError(f"state rows must have {STATE_DIM} columns {_STATE_ROW}")
    n = len(X2)
    ct, cb, park, normal = _commands(lon, levels, n)
    mdl = _Model()
    mdl.L, mdl.a, mdl.L2 = float(geom.L), float(geom.a), (None if geom.L2 is None else float(geom.L2))
    md = getattr(steer, "max_delta", None)
    mdl.md = None if md is None else float(md)
    mdl.steer, mdl.longi, mdl.m = steer, longi, mass_kg
    # yaw gain: the identified E3 model (§2.3.1 L1); the geometric L only without an E3 fit (provisional)
    yr = getattr(steer, "yaw_rate", None)
    mdl.yaw = yr if callable(yr) and not getattr(steer, "kinematic_provisional", True) else None
    mdl.tau_t = float(getattr(longi, "throttle_lag", 0.0) or 0.0)
    mdl.tau_b = float(getattr(longi, "brake_lag", 0.0) or 0.0)
    Y = X2.copy()
    if mdl.tau_t == 0.0:                       # tau = 0: the lag state is the delayed command
        Y[:, IUT] = ct
    if mdl.tau_b == 0.0:
        Y[:, IUB] = cb
    if not np.all(np.isfinite(Y[:, IUT]) & np.isfinite(Y[:, IUB])):
        raise ValueError("lag states u_t, u_b unknown (NaN): initialise them (state_from_telemetry u_lag, "
                         "§2.3.1 L2)")
    g = Y[:, IG]
    g = np.where((g == 0.0) & ((ct > 0.0) | (Y[:, IUT] > 0.0)), 1.0, g)   # neutral + throttle -> forward
    Y[:, IG] = g
    v = Y[:, IV]
    d = np.where(g > 0.0, 1.0, np.where(g < 0.0, -1.0, np.where(v < 0.0, -1.0, 1.0)))
    gd = d * np.broadcast_to(np.asarray(grade, dtype=float), (n,))
    if dt is not None:
        # §2.3.3 normal levels over a stop (decision): a normal brake level's command is capped by
        # actions.normal_brake, which keeps the deceleration <= b_n over the step at this row's speed and
        # brake lag state; B_n (the strongest normal brake level) then holds b_n as the rig slows. Forward
        # travel (reverse is not identified, E5); models without identified parameters keep the pedal.
        nb = normal & (cb > 0.0) & ~park & (g > 0.0)
        if nb.any() and callable(getattr(longi, "params_for", None)):
            from . import actions  # noqa: PLC0415
            from .contracts import R79Limits  # noqa: PLC0415
            cap = actions.normal_brake(np.maximum(Y[nb, IV], 0.0), Y[nb, IUB], mass_kg, gd[nb], longi,
                                       r79 if r79 is not None else R79Limits(), float(dt))
            cb = cb.copy()
            cb[nb] = np.minimum(cb[nb], cap)
            if mdl.tau_b == 0.0:
                Y[nb, IUB] = cb[nb]
    q = _Rows()
    q.u = np.broadcast_to(np.asarray(u_s, dtype=float), (n,)).astype(float)
    q.d, q.ct, q.cb, q.park = d, ct, cb, park
    q.fwd, q.rev = g > 0.0, g < 0.0
    q.gd = gd
    # rolling against the selected gear is outside the identified map: such a row starts at rest
    Y[:, IV] = np.where(d * Y[:, IV] < 0.0, 0.0, Y[:, IV])
    q.lock = np.zeros(n)
    if mdl.md is not None:
        de0, av0 = Y[:, IDE], np.abs(Y[:, IV])
        raw = -_vcall(steer.k, av0, shape=(n,)) * q.u - _vcall(steer.c, av0, shape=(n,)) * de0
        q.lock = np.where((de0 >= mdl.md) & (raw > 0.0), 1.0,
                          np.where((de0 <= -mdl.md) & (raw < 0.0), -1.0, 0.0))
    q.stopped = np.zeros(n, dtype=bool)
    rest = Y[:, IV] == 0.0
    if rest.any():                     # at rest the rig moves only if A(0, ...) > 0 (friction holds it)
        q.stopped[rest] = _rest_accel(Y[rest], q.take(rest), mdl) <= 0.0
    return X2, Y, q, mdl


def _rest_accel(Y: np.ndarray, q: _Rows, mdl: _Model) -> np.ndarray:
    drive, brk = _model_pedals(Y, q)
    return _vcall(mdl.longi.accel, np.zeros(len(Y)), drive, brk, mdl.m, q.gd, shape=(len(Y),))


def derivative(X: np.ndarray, u_s, lon, geom: RigGeometry, steer, longi, mass_kg: float,
               grade, *, levels=None) -> np.ndarray:
    """Continuous-time state derivative (rows like X; the g column is 0): the vector field `step`
    integrates, at the state's own regime (standstill/lock as at the start of a step)."""
    X2, Y, q, mdl = _prepare(X, u_s, lon, geom, steer, longi, mass_kg, grade, levels)
    F = _field(Y, q, mdl)
    return F if np.ndim(X) == 2 else F[0]


def step(X: np.ndarray, u_s: np.ndarray, lon: np.ndarray, dt: float, geom: RigGeometry,
         steer: "ident.SteeringModel", longi: "ident.LongitudinalModel",  # noqa: F821
         mass_kg: float, grade: np.ndarray | float, *, levels: ActionSet | Sequence[LonLevel] | None = None,
         r79=None) -> np.ndarray:
    """Vectorised RK4 over rows; u_s in {-1,0,1}.

    lon: (N, 2) indices into the ActionSet table: column 0 = the level whose throttle command leaves
    its pure delay in this step, column 1 = the level whose brake / parking-brake command does (the
    caller keeps the per-node command pipe, §2.3.1 L2); a 1-D lon uses one level for both channels.
    `levels` (keyword, addition to §3.2): the table `lon` indexes, an ActionSet or its `.lon` tuple;
    `lon` may instead hold LonLevel objects (e.g. Plan.lon), then `levels` is not needed.
    The lag states follow their commands with longi.throttle_lag / brake_lag (exact exponential).
    Yaw: psi1' = steer.yaw_rate(v, delta) when `steer` carries an E3 fit (RigSteering: the current-rig
    selection of §2.3.1 L1), else v tan(delta) / geom.L (provisional). Trailer row: geom.L2, geom.a
    (L1b). `grade` = rise/run along the truck's forward direction. Validity is not checked here: C5 uses
    steer.a_y_valid_at(v) in the search. A normal brake level (LonLevel.normal, brake > 0) is a law, not
    a fixed pedal: its command is min(pedal, actions.normal_brake(...)) at the row's speed and brake lag
    state, so the deceleration stays <= b_n over the step and B_n holds b_n over a stop (§2.3.3, decision
   ; `r79` (keyword): the a_ref source, default R79Limits()). Returns the rows after `dt`."""
    if not dt > 0.0:
        raise ValueError("dt must be positive")
    X2, Y, q, mdl = _prepare(X, u_s, lon, geom, steer, longi, mass_kg, grade, levels, dt=dt, r79=r79)
    n = len(Y)
    h_rem = np.full(n, float(dt))
    active = np.arange(n)
    md = mdl.md
    for _ in range(_MAX_SEGMENTS):
        if active.size == 0:
            break
        qa = q.take(active)
        Ya, ha = Y[active], h_rem[active]
        Yn, f0 = _rk4(Ya, ha, qa, mdl)
        s0, s1 = qa.d * Ya[:, IV], qa.d * Yn[:, IV]
        stop_ev = (~qa.stopped) & (s0 > 0.0) & (s1 < 0.0)
        if md is not None:
            lock_ev = (qa.lock == 0) & (np.abs(Ya[:, IDE]) <= md) & (np.abs(Yn[:, IDE]) > md)
        else:
            lock_ev = np.zeros(len(active), dtype=bool)
        rel_ev = np.zeros(len(active), dtype=bool)
        if qa.stopped.any():               # held at rest: does the lagged drive overcome the hold?
            st = np.flatnonzero(qa.stopped)
            rel_ev[st] = _rest_accel(Yn[st], qa.take(st), mdl) > 0.0
        ev = stop_ev | lock_ev | rel_ev
        done = ~ev
        Y[active[done]] = Yn[done]
        if not ev.any():
            break
        e = np.flatnonzero(ev)
        qe = qa.take(e)
        Ye0, he = Ya[e], ha[e]
        frac = np.full((3, len(e)), np.inf)          # rows: stop, lock, release
        se, le, re_ = stop_ev[e], lock_ev[e], rel_ev[e]
        if se.any() or le.any():
            f1 = _field(Yn[e], qe, mdl)
            if se.any():
                dd = qe.d[se]
                frac[0, se] = _hermite_root(s0[e][se], s1[e][se], dd * f0[e][se, IV] * he[se],
                                            dd * f1[se, IV] * he[se])
            if le.any():
                sg = np.sign(Yn[e][le, IDE])
                frac[1, le] = _hermite_root(md - sg * Ye0[le, IDE], md - sg * Yn[e][le, IDE],
                                            -sg * f0[e][le, IDE] * he[le], -sg * f1[le, IDE] * he[le])
        if re_.any():
            r = np.flatnonzero(re_)
            Yr, qr, hr = Ye0[r], qe.take(r), he[r]

            def g_rest(s, Yr=Yr, qr=qr, hr=hr):
                Ys = Yr.copy()
                Ys[:, IUT], Ys[:, IUB] = _lag_at(Yr, qr, mdl, s * hr)
                return _rest_accel(Ys, qr, mdl)
            frac[2, r] = _first_positive(g_rest, len(r))
        kind = np.argmin(frac, axis=0)
        fr = frac[kind, np.arange(len(e))]
        Ye, _ = _rk4(Ye0, he * fr, qe, mdl)
        is_stop, is_lock, is_rel = kind == 0, kind == 1, kind == 2
        Ye[is_stop, IV] = 0.0
        Ye[is_lock, IDE] = np.sign(Ye[is_lock, IDE]) * md if md is not None else Ye[is_lock, IDE]
        rows = active[e]
        Y[rows] = Ye
        h_rem[rows] = he * (1.0 - fr)
        if is_stop.any():                  # held unless the lagged drive already exceeds the hold
            sr = np.flatnonzero(is_stop)
            q.stopped[rows[sr]] = _rest_accel(Ye[sr], qe.take(sr), mdl) <= 0.0
        q.stopped[rows[is_rel]] = False
        if md is not None:
            q.lock[rows[is_lock]] = np.sign(Ye[is_lock, IDE])
        keep = h_rem[rows] > 0.0
        active = rows[keep]
    else:
        raise RuntimeError("step: event splitting did not terminate")      # guard, never expected
    return Y if np.ndim(X) == 2 else Y[0]


# ============================================================================================ footprint
def _perimeter(front: float, rear: float, half_w: float, spacing: float) -> np.ndarray:
    """(P, 2) local (s = ahead, y = right) boundary samples of the rectangle [-rear, front] x [-hw, hw];
    corners included, consecutive samples at most `spacing` apart."""
    corners = np.array([[front, -half_w], [front, half_w], [-rear, half_w], [-rear, -half_w]])
    pts = []
    for i in range(4):
        p0, p1 = corners[i], corners[(i + 1) % 4]
        ln = float(np.hypot(*(p1 - p0)))
        m = max(1, math.ceil(ln / spacing)) if math.isfinite(spacing) else 1
        s = np.arange(m)[:, None] / m
        pts.append(p0 + s * (p1 - p0))
    return np.concatenate(pts)


_FP: list = [None, None, None]        # single-entry cache: (geom, (spacing, outline), (tractor, trailer) templates)
OUTLINES = ("body", "outer")          # §2.3.2 "Two outlines"


def mirror_half(geom) -> float:
    """The tractor's outer half-width (§3.2 RigGeometry.mirror_half); w/2 for a geometry-like object without
    the field (a hand-built stand-in)."""
    m = getattr(geom, "mirror_half", None)
    return 0.5 * float(geom.w) if m is None else float(m)


def _templates(geom: RigGeometry, spacing: float, outline: str = "body"):
    if _FP[0] is geom and _FP[1] == (spacing, outline):
        return _FP[2]
    hw = 0.5 * geom.w
    hm = max(hw, mirror_half(geom))                # never narrower than the body outline
    m_r, m_f = getattr(geom, "mirror_rear", None), getattr(geom, "mirror_front", None)
    tm = None
    if outline == "body" or (m_r is not None and m_f is not None):
        tt = _perimeter(geom.tractor_front, geom.tractor_rear, hw, spacing)
        if outline == "outer":                     # the mirror block over [mirror_rear, mirror_front] (§2.3.2)
            tm = _perimeter(float(m_f), -float(m_r), hm, spacing)
    else:                                          # no extent known: mirrors over the tractor's whole length
        tt = _perimeter(geom.tractor_front, geom.tractor_rear, hm, spacing)
    tl = _perimeter(geom.trailer_front, geom.trailer_rear, hw, spacing) if geom.L2 is not None else None
    if tm is not None:                             # tractor-frame points, appended after the trailer's
        tl = (tl, tm)
    _FP[0], _FP[1], _FP[2] = geom, (spacing, outline), (tt, tl)
    return tt, tl


def footprint_points(X: np.ndarray, geom: RigGeometry, spacing: float,
                     outline: str = "body") -> np.ndarray:  # (N, P, 2)
    """Boundary sample points (world x, z) of the tractor rectangle, then the trailer rectangle (§2.3.2).

    Samples include the corners and are at most `spacing` apart along every edge (spacing = the raster
    cell, so no gap exceeds one cell). `spacing = math.inf` returns the 4 corners of each body.
    The tractor rectangle is [-tractor_rear, tractor_front] about the rear axle; the trailer rectangle is
    [-trailer_rear, trailer_front] about the kingpin, which is -a ahead of the rear axle.
    `outline` (§2.3.2 "Two outlines", §3.2): "body", both rectangles at half-width w/2 (C1 against the lane
    band, e_max); "outer" (C2, and C1 where the allowed area ends at the paved edge): the body outline plus
    the mirror block [mirror_rear, mirror_front] x [-mirror_half, mirror_half] about the rear axle (its
    perimeter samples after the trailer's: tractor, trailer, mirror block), or, when the geometry has no
    mirror extent, the tractor widened to max(w/2, mirror_half) over its whole length. The outer outline
    contains the body outline and equals it outside the mirror extent."""
    if not spacing > 0.0:
        raise ValueError("spacing must be positive")
    if outline not in OUTLINES:
        raise ValueError(f"outline must be one of {OUTLINES}, got {outline!r}")
    X2 = np.atleast_2d(np.asarray(X, dtype=float))
    tt, tl = _templates(geom, spacing, outline)
    psi = X2[:, IPSI]
    sn, cs = np.sin(psi), np.cos(psi)
    rx, rz = X2[:, IX], X2[:, IZ]
    # world = ref + s f + y r, f = (-sin, -cos), r = (cos, -sin)
    px = [rx[:, None] - np.outer(sn, tt[:, 0]) + np.outer(cs, tt[:, 1])]
    pz = [rz[:, None] - np.outer(cs, tt[:, 0]) - np.outer(sn, tt[:, 1])]
    tm = None
    if isinstance(tl, tuple):
        tl, tm = tl
    if tl is not None:
        kx, kz = rx + geom.a * sn, rz + geom.a * cs              # kingpin = rear - a f1
        psi2 = psi - X2[:, ITH]
        sn2, cs2 = np.sin(psi2), np.cos(psi2)
        px.append(kx[:, None] - np.outer(sn2, tl[:, 0]) + np.outer(cs2, tl[:, 1]))
        pz.append(kz[:, None] - np.outer(cs2, tl[:, 0]) - np.outer(sn2, tl[:, 1]))
    if tm is not None:
        px.append(rx[:, None] - np.outer(sn, tm[:, 0]) + np.outer(cs, tm[:, 1]))
        pz.append(rz[:, None] - np.outer(cs, tm[:, 0]) - np.outer(sn, tm[:, 1]))
    return np.stack([np.concatenate(px, axis=1), np.concatenate(pz, axis=1)], axis=2)


def steady_offtracking(delta: float, geom: RigGeometry, *, L_eff: float | None = None) -> float:
    """Steady-circle off-tracking R1 - R2 (§2.3.1): R1 = L_eff/tan|delta| (rear axle), R2 = sqrt(R1^2 + a^2
    - L2^2) (trailer axle). `L_eff` (keyword, addition to §3.2): the identified yaw gain at the speed of
    interest (RigSteering.L_eff(v)); default the geometric geom.L. Computed as (L2^2 - a^2)/(R1 + R2)
    (same value, no cancellation). 0 without a trailer or for delta = 0; ValueError when no steady circle
    exists (R1^2 + a^2 < L2^2)."""
    if geom.L2 is None:
        return 0.0
    tn = abs(math.tan(delta))
    if tn == 0.0:
        return 0.0
    R1 = (geom.L if L_eff is None else float(L_eff)) / tn
    rad = R1 * R1 + geom.a * geom.a - geom.L2 * geom.L2
    if rad < 0.0:
        raise ValueError(f"no steady circle: kingpin radius {math.sqrt(R1 * R1 + geom.a ** 2):.3f} m < L2")
    R2 = math.sqrt(rad)
    return (geom.L2 * geom.L2 - geom.a * geom.a) / (R1 + R2)


def _swing(R1: float, geom: RigGeometry) -> tuple[float, float]:
    """(r_in - R1, r_out - R1) of the steady-circle footprint with the rear axle on radius R1 > w/2 (§2.3.6
    item 1 "Target set"), without cancellation. Tractor rectangle about the rear axle, s in [-tractor_rear,
    tractor_front], half width w/2, centre at lateral -R1: nearest point (0, -w/2) at R1 - w/2, farthest the
    outer corner at s = l_t = max(tractor_front, tractor_rear), sqrt(l_t^2 + (R1 + w/2)^2). Trailer: kingpin
    radius sqrt(R1^2 + a^2), trailer axle R2 = sqrt(R1^2 + a^2 - L2^2) (R1 - R2 = steady_offtracking); its
    rectangle spans [-trailer_rear, trailer_front] about the kingpin, the axle L2 behind it: nearest R2 - w/2
    (the axle lies under the body), farthest the outer corner at l_tr = max(trailer_front + L2,
    trailer_rear - L2) from the axle. sqrt(l^2 + (r + hw)^2) - r = hw + l^2 / (sqrt(...) + r + hw)."""
    hw = 0.5 * float(geom.w)
    lt = max(float(geom.tractor_front), float(geom.tractor_rear))
    rt = math.hypot(lt, R1 + hw)
    inner, outer = -hw, hw + lt * lt / (rt + R1 + hw)
    if geom.L2 is not None:
        rad = R1 * R1 + geom.a * geom.a - geom.L2 * geom.L2
        if rad < 0.0:
            raise ValueError(f"no steady circle: kingpin radius {math.sqrt(R1 * R1 + geom.a ** 2):.3f} m < L2")
        R2 = math.sqrt(rad)
        off = (geom.L2 * geom.L2 - geom.a * geom.a) / (R1 + R2)            # R1 - R2
        ltr = max(float(geom.trailer_front) + geom.L2, float(geom.trailer_rear) - geom.L2)
        inner = min(inner, -off - hw)
        outer = max(outer, -off + hw + ltr * ltr / (math.hypot(ltr, R2 + hw) + R2 + hw))
    return inner, outer


# lateral_target's last (key, value): the key is the bits of kappa and of the geometry fields it reads
_LT_LAST: list = [None, None]
_LT_FIELDS = ("w", "a", "L2", "tractor_front", "tractor_rear", "trailer_front", "trailer_rear")


def _lt_key(k: float, geom) -> tuple | None:
    """lateral_target's inputs as bits (kappa, then (type, bits) of each geometry field it reads, None for None),
    or None (not cached) when a field is not a real number or None."""
    out = [struct.pack("<d", k)]
    for name in _LT_FIELDS:
        x = getattr(geom, name)
        if x is None:
            out.append(None)
        elif isinstance(x, (float, int)) and not isinstance(x, bool):
            out.append((type(x), struct.pack("<d", float(x))))
        else:
            return None
    return tuple(out)


def lateral_target(kappa: float, geom: RigGeometry) -> float:
    """d_T(kappa) (§2.3.6 item 1 "Target set", §7 P1 row): the rear-axle offset from the lane centre (m, left
    positive) that gives the steady-circle footprint of the whole rig equal clearance to both lane edges on a
    lane of curvature kappa (1/m, left positive). The footprint is concentric with the lane, radii [r_in,
    r_out] about its centre; with the lane centre on R_c = 1/|kappa| the clearances r_in - (R_c - W/2) and
    (R_c + W/2) - r_out are equal when r_in + r_out = 2 R_c, independent of the lane width W. The root is
    taken in the rear-axle radius R1 (d_T = R_c - R1 towards the curve centre): g(R1) = (r_in + r_out)/2 - R_c
    = R1 + (inner + outer)/2 - R_c (_swing), increasing in R1, and -inf where no steady circle exists (R1 <=
    w/2, or the kingpin radius sqrt(R1^2 + a^2) < L2), which keeps it monotone. 0 on a straight. ValueError
    when the root lies at the edge of that domain (no steady circle fits).

    Computation guards (§2.3.6 item 4 "Numerical loops", rd25), both proven counts:
      * Bracket: lo = w/2 > 0 (g(lo) = -inf). hi doubles from hi0 = max(R_c, w/2, sqrt(L2^2 - a^2)) until g(hi)
        >= 0. inner >= -(R1 - R2) - w/2 and outer >= w/2, so (r_in + r_out)/2 >= R1 - (R1 - R2)/2 >= R1/2 (R2 >=
        0): g(R1) >= R1/2 - R_c >= 0 at every valid R1 >= 2 R_c. 2 hi0 is valid (> w/2, and (2 hi0)^2 >= 4 (L2^2
        - a^2) clears the kingpin condition through any rounding) and >= 2 R_c, so at most one doubling; a
        second failing check is the defect guard:defect (RuntimeError).
      * Bisection to adjacent doubles, on the integer grid of u0 = ulp(lo): x_n = lo + n u0 correctly rounded
        (lo = m0 u0 exactly, x_n = ldexp(m0 + n, e)), non-decreasing in n, between n = 0 (g < 0) and N =
        ceil((hi - lo)/u0) (x_N >= hi, g >= 0). Integer halving keeps g(x_lo) < 0 <= g(x_hi) and reaches n_hi =
        n_lo + 1 in exactly ceil(log2 N) steps at most; x_{n_lo}, x_{n_hi} then differ (their signs do) and
        are adjacent doubles (every double >= lo lies on u0's grid, and two reals u0 apart round to equal or
        adjacent doubles above lo). u0 > lo 2^-(nmant + 1), so N < (hi/lo) 2^(nmant + 1) and ceil(log2 N) <=
        ceil(log2(hi/lo)) + nmant + 1 (replaces nmant + 12). The loop runs that count; not adjacent after it
        is the defect guard:defect."""
    k = float(kappa)
    if k == 0.0:
        return 0.0
    key = _lt_key(k, geom)
    if key is not None and _LT_LAST[0] == key:          # the same inputs as the last call: its value
        return _LT_LAST[1]
    Rc = 1.0 / abs(k)
    hw = 0.5 * float(geom.w)
    L2 = geom.L2
    a = float(geom.a)
    # _swing(R1, geom) with its geometry terms computed once (the same operations in the same order)
    lt = max(float(geom.tractor_front), float(geom.tractor_rear))
    lt2 = lt * lt
    if L2 is not None:
        ga2, gL22 = geom.a * geom.a, geom.L2 * geom.L2
        num = gL22 - ga2
        ltr = max(float(geom.trailer_front) + geom.L2, float(geom.trailer_rear) - geom.L2)
        ltr2 = ltr * ltr
    a2 = a * a
    L22 = L2 * L2 if L2 is not None else None
    hypot, sqrt = math.hypot, math.sqrt

    def g(R1):
        if not R1 > hw:
            return -math.inf
        if L2 is not None and R1 * R1 + a2 - L22 < 0.0:
            return -math.inf
        inner, outer = -hw, hw + lt2 / (hypot(lt, R1 + hw) + R1 + hw)
        if L2 is not None:
            rad = R1 * R1 + ga2 - gL22
            if rad < 0.0:
                raise ValueError(f"no steady circle: kingpin radius {math.sqrt(R1 * R1 + geom.a ** 2):.3f} m < L2")
            R2 = sqrt(rad)
            off = num / (R1 + R2)
            inner = min(inner, -off - hw)
            outer = max(outer, -off + hw + ltr2 / (hypot(ltr, R2 + hw) + R2 + hw))
        return R1 + 0.5 * (inner + outer) - Rc

    lo = hw
    r_dom = math.sqrt(max(0.0, L2 * L2 - a * a)) if L2 is not None else 0.0
    hi = max(Rc, hw, r_dom)
    for _ in range(2):                                    # proven: at most one doubling (docstring)
        if g(hi) >= 0.0:
            break
        hi *= 2.0
    else:
        raise RuntimeError(f"guard:defect lateral_target bracket: g({hi / 2.0}) < 0 after the proven doubling "
                           f"(R_c = {Rc}, w/2 = {hw})")
    fm, e = math.frexp(lo)                                # lo = fm 2^e, fm in [0.5, 1)
    nm = sys.float_info.mant_dig                          # nmant + 1
    eu = e - nm                                           # u0 = 2^eu = ulp(lo)
    m0 = int(math.ldexp(fm, nm))                          # lo = m0 u0 exactly

    def x_of(n):
        return math.ldexp(m0 + n, eu)

    n_lo, n_hi = 0, math.ceil(math.ldexp(hi, -eu)) - m0
    count = (n_hi - 1).bit_length()                       # ceil(log2 N) <= ceil(log2(hi/lo)) + nmant + 1
    for _ in range(count):
        n = (n_lo + n_hi) // 2
        if g(x_of(n)) < 0.0:
            n_lo = n
        else:
            n_hi = n
    if n_hi - n_lo != 1:
        raise RuntimeError(f"guard:defect lateral_target bisection: {n_hi - n_lo} grid steps left after the "
                           f"proven count {count} (R_c = {Rc})")
    ra, rb = x_of(n_lo), x_of(n_hi)
    ga, gb = g(ra), g(rb)
    if ga == -math.inf:
        raise ValueError(f"no steady circle on R_c = {Rc:.3f} m: the equal-clearance rear-axle radius is at the "
                         f"edge of the steady circles ({rb:.3f} m; w/2 = {hw:.3f} m)")
    R1 = ra if abs(ga) <= abs(gb) else rb
    x = Rc - R1
    out = x if k > 0.0 else -x                  # towards the centre: left for kappa > 0
    if key is not None:
        _LT_LAST[:] = [key, out]
    return out


# =================================================================================== integration error
# §2.3.6 "Delay and drift" (rd24): e_q = v^2 k u_lim dt_r^3/(6 L_eff) + e_int(v). e_int is measured (M) by
# scripts/measure_e_int.py and written to E_INT_FILE, one table per admissible dt_r = k dt (rd36), which
# e_int_at reads by exact key.
E_INT_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "ident",
                          "e_int.json")
# Reference integration: the same RK4 on 2**6 substeps. RK4's local error is O(h^5), so the reference's own
# error over the step is (1/64)^4 ~ 6e-8 of the single-step error measured (as tests/p1/test_p1_plant.py).
E_INT_SUBSTEPS = 2 ** 6
# Samples per crossing window (e_int_speeds): the window's error profile has features ~ 1/16 of its width
# (the crossing time within the step), so 2**7 samples resolve each feature with ~ 8 points.
E_INT_WINDOW_SAMPLES = 2 ** 7


def speed_knots(steer, v_cap: float) -> np.ndarray:
    """The identified model's speed knots (§2.3.6 item 2 "Speed grid"; read from the model's tables as
    search._model_knots does): the E1 k, c knots (`v_pts`), the E3 L_eff knots and a_y,valid band edges, the
    E1 coverage band edges, the rig's E3 L_eff band edges (RigSteering.prior.bands, where L_eff steps), plus
    v_cap (v_allow's cap) and 0 (e_int remains at standstill, rd24)."""
    vals = [0.0, float(v_cap)]
    for name in ("v_pts", "_leff_v", "centres"):
        x = getattr(steer, name, None)
        if x is not None:
            vals += [float(q) for q in np.asarray(x, float).reshape(-1)]
    for name in ("_ayv", "_cov"):
        tab = getattr(steer, name, None)
        if tab:
            for row in tab:
                vals += [float(row[0]), float(row[1])]
    prior = getattr(steer, "prior", None)
    for a, b in (getattr(prior, "bands", None) or ()):
        vals += [float(a), float(b)]
    return np.unique(np.asarray([q for q in vals if math.isfinite(q) and 0.0 <= q <= float(v_cap)], float))


def plant_knots(steer, longi, mass_kg: float, v_cap: float) -> np.ndarray:
    """The speeds in (0, v_cap) where the plant's field (module docstring) has a kink in v, which `step` does
    not split at (rd24): the L_eff knots (RigSteering: linear between the E3 band centres; else the model's
    `_leff_v`) in psi1' = v tan(delta)/L_eff(|v|), the k, c knots `v_pts` in delta', and the longitudinal
    model's v_c in drive/max(v, v_c) (ident.LongitudinalModel). A step whose speed crosses one has an RK4
    error that depends on the crossing time (e_int_speeds)."""
    vals = []
    leff = getattr(steer, "centres", None)
    if leff is None:
        leff = getattr(steer, "_leff_v", None)
    for x in (leff, getattr(steer, "v_pts", None)):
        if x is not None:
            vals += [float(q) for q in np.asarray(x, float).reshape(-1)]
    pf = getattr(longi, "params_for", None)
    if pf is not None:
        vc = pf(mass_kg).get("v_c")
        if vc is not None:
            vals.append(float(vc))
    return np.unique(np.asarray([q for q in vals if math.isfinite(q) and 0.0 < q < float(v_cap)], float))


def speed_reach(longi, mass_kg: float, v_cap: float) -> tuple[float, float]:
    """(a_up, b_dn): the largest speed gain and loss rates of the plant's forward rows at grade 0 (m/s^2, >= 0).
    The identified acceleration is increasing in the throttle state and decreasing in the brake state (both
    in [0, 1]; the parking brake acts as the full service brake), so over every row a_up = max A(v, 1, 0) and
    b_dn = max -A(v, 0, 1) over v in [0, v_cap]: drive/max(v, v_c) is non-increasing in v and the drag
    r0 + r2 v^2 non-decreasing (r2 >= 0), so A(v, 1, 0) is largest at v = 0 and -A(v, 0, 1) at v_cap or at 0
    (the engine drag e_p/max(v, v_c)); both are evaluated at 0, v_c and v_cap."""
    pf = getattr(longi, "params_for", None)
    vs = [0.0, float(v_cap)]
    if pf is not None and pf(mass_kg).get("v_c") is not None:
        vs.append(min(float(pf(mass_kg)["v_c"]), float(v_cap)))
    up = max(float(longi.accel(v, 1.0, 0.0, mass_kg, 0.0)) for v in vs)
    dn = max(-float(longi.accel(v, 0.0, 1.0, mass_kg, 0.0)) for v in vs)
    return max(up, 0.0), max(dn, 0.0)


def e_int_windows(steer, longi, mass_kg: float, dt: float, v_cap: float) -> list[tuple[float, float]]:
    """The crossing windows (rd24): the start speeds whose one-step speed range [v - b_dn dt, v + a_up dt]
    (speed_reach) contains a plant knot (plant_knots), i.e. [knot - a_up dt, knot + b_dn dt] clipped to
    [0, v_cap], overlapping ones merged."""
    a_up, b_dn = speed_reach(longi, mass_kg, v_cap)
    out: list[list[float]] = []
    for q in plant_knots(steer, longi, mass_kg, v_cap):
        lo, hi = max(0.0, q - a_up * dt), min(float(v_cap), q + b_dn * dt)
        if out and lo <= out[-1][1]:
            out[-1][1] = max(out[-1][1], hi)
        else:
            out.append([lo, hi])
    return [(a, b) for a, b in out]


def e_int_speeds(steer, longi, mass_kg: float, dt: float, v_cap: float,
                 n_win: int = E_INT_WINDOW_SAMPLES) -> np.ndarray:
    """The start speeds at which e_int is measured (rd24): every crossing window (e_int_windows) at spacing
    w/n_win, w = (a_up + b_dn) dt the width of one knot's window; the gaps between windows, where the field is
    smooth over the whole step and e_int varies smoothly in v, at spacing <= w; plus 0, v_cap and the model's
    speed knots (speed_knots)."""
    a_up, b_dn = speed_reach(longi, mass_kg, v_cap)
    w = (a_up + b_dn) * dt
    vals = list(speed_knots(steer, v_cap))
    edges = [0.0]
    for lo, hi in e_int_windows(steer, longi, mass_kg, dt, v_cap):
        vals += list(np.linspace(lo, hi, max(2, int(math.ceil((hi - lo) / w * n_win)) + 1)))
        edges += [lo, hi]
    edges.append(float(v_cap))
    for lo, hi in zip(edges[0::2], edges[1::2]):           # the gaps
        if hi > lo:
            vals += list(np.linspace(lo, hi, max(2, int(math.ceil((hi - lo) / w)) + 1)))
    return np.unique(np.asarray(vals, float))


def _steady_theta(delta: float, L: float, geom: RigGeometry) -> float | None:
    """Steady articulation on the circle of wheel angle delta: L2 = R1 sin(theta) - a cos(theta), R1 = L/tan|delta|;
    None where the trailer has no steady circle (L2 >= the kingpin radius)."""
    R1 = L / math.tan(abs(delta))
    r = math.hypot(R1, float(geom.a))
    if geom.L2 is None or float(geom.L2) >= r:
        return None
    return math.copysign(math.asin(float(geom.L2) / r) + math.atan2(float(geom.a), R1), delta)


def integration_error(speeds, dt: float, geom: RigGeometry, steer, longi, mass_kg: float, *, u_lim: float = 1.0,
                      n_sub: int = E_INT_SUBSTEPS, chunk: int = 32) -> np.ndarray:
    """e_int(v) per start speed (§2.3.6 "Delay and drift", rd24): the largest footprint difference over one step
    of length dt between RK4 at dt (`step`) and n_sub substeps, the largest displacement of a body corner of
    either body (a rigid body's displacement is affine in the point, so its maximum is at a corner). Rows: the
    input range u in {-u_lim, 0, +u_lim}; every forward longitudinal level of the speed as a fixed pedal (a
    normal brake level is a law whose command is held over the step); the lag states at their extremes,
    (u_t, u_b) in {0, 1}^2; wheel angles 0 and +-delta_lim(v), each with the trailer straight and, where it
    exists, at its steady articulation. Level grade 0. Rows are independent, so `chunk` speeds are stepped
    together (their fixed-pedal levels concatenated)."""
    from . import actions  # noqa: PLC0415  (actions imports rig lazily too)
    from .contracts import R79Limits  # noqa: PLC0415
    speeds = np.asarray(speeds, float).reshape(-1)
    out = np.zeros(len(speeds))
    for c0 in range(0, len(speeds), int(chunk)):
        rows, us, lons, owner, levels = [], [], [], [], []
        for si, v in enumerate(speeds[c0:c0 + int(chunk)]):
            v = float(v)
            b_n = actions.normal_decel(v, mass_kg, 0.0, longi, R79Limits())
            lv = [dataclasses.replace(x, normal=False)
                  for x in actions.longitudinal_levels(v, mass_kg, 0.0, 1, longi, b_n)]
            off = len(levels)
            levels += lv
            dl = actions.delta_lim(v, steer)
            L = float(steer.L_eff(v))
            for delta in (0.0, dl, -dl):
                thetas = [0.0]
                if delta:
                    th = _steady_theta(delta, L, geom)
                    if th is not None:
                        thetas.append(th)
                for theta in thetas:
                    for ut0, ub0 in ((0.0, 0.0), (1.0, 0.0), (0.0, 1.0), (1.0, 1.0)):
                        for u in (-float(u_lim), 0.0, float(u_lim)):
                            for j in range(len(lv)):
                                rows.append([3.0, -7.0, 0.7, theta, delta, v, 1.0, ut0, ub0])
                                us.append(u)
                                lons.append(off + j)
                                owner.append(si)
        X, u, lon, lvt = np.array(rows), np.array(us), np.array(lons), tuple(levels)
        Y1 = step(X, u, lon, dt, geom, steer, longi, mass_kg, 0.0, levels=lvt)
        Yr = X.copy()
        for _ in range(int(n_sub)):
            Yr = step(Yr, u, lon, dt / n_sub, geom, steer, longi, mass_kg, 0.0, levels=lvt)
        ca, cb = footprint_points(Y1, geom, math.inf), footprint_points(Yr, geom, math.inf)
        err = np.max(np.linalg.norm(ca - cb, axis=2), axis=1)
        res = np.zeros(min(int(chunk), len(speeds) - c0))
        np.maximum.at(res, np.asarray(owner), err)
        out[c0:c0 + len(res)] = res
    return out


def e_int_table(dt: float, geom: RigGeometry, steer, longi, mass_kg: float, v_cap: float, **kw) -> dict:
    """The e_int table at decision step dt (rd24): {"dt_r_s", "speeds_mps" (e_int_speeds), "e_int_m"
    (integration_error), "windows_mps" (e_int_windows), "knots_mps" (plant_knots), "reach_mps2" (speed_reach)},
    the form E_INT_FILE holds and e_int_at reads."""
    vs = e_int_speeds(steer, longi, mass_kg, dt, v_cap)
    return {"dt_r_s": float(dt), "v_cap_mps": float(v_cap), "speeds_mps": [float(q) for q in vs],
            "e_int_m": [float(q) for q in integration_error(vs, dt, geom, steer, longi, mass_kg, **kw)],
            "windows_mps": [list(w) for w in e_int_windows(steer, longi, mass_kg, dt, v_cap)],
            "knots_mps": [float(q) for q in plant_knots(steer, longi, mass_kg, v_cap)],
            "reach_mps2": list(speed_reach(longi, mass_kg, v_cap))}


_E_INT_CACHE: dict = {}


def _e_int_prepared(tab: dict) -> dict:
    """The table's arrays and per-window bounds (e_int_at), computed once per table."""
    if "_wb" not in tab:
        vs = np.asarray(tab["speeds_mps"], float)
        e = np.asarray(tab["e_int_m"], float)
        wb = []
        for lo, hi in tab["windows_mps"]:
            ev = e[(vs >= lo) & (vs <= hi)]
            wb.append((float(lo), float(hi), float(np.max(ev)) + 0.5 * float(np.max(np.abs(np.diff(ev)), initial=0.0))))
        tab["_vs"], tab["_e"], tab["_wb"] = vs, e, wb
    return tab


def _e_int_doc(path: str) -> dict:
    """The e_int file at `path`, read once per process: identified data (as P2's country_imperial), written only
    by the offline measurement script, never during a drive; a rewritten file is read by the next process, or
    after reload_e_int() in the writer's own."""
    if path not in _E_INT_CACHE:
        with open(path, encoding="utf-8") as f:
            _E_INT_CACHE[path] = json.load(f)
    return _E_INT_CACHE[path]


def reload_e_int(path: str | None = None) -> None:
    """Forget the e_int file read at `path` (default: every one), so that the next e_int_at reads it again: for
    a writer in the reading process (scripts/measure_e_int.py calls it after writing)."""
    if path is None:
        _E_INT_CACHE.clear()
    else:
        _E_INT_CACHE.pop(path, None)


def e_int_dt_rs(path: str | None = None) -> list[float]:
    """The replan periods dt_r (s) the e_int file holds a table for, ascending (rd36)."""
    doc = _e_int_doc(path or E_INT_FILE)
    tabs = doc.get("tables")
    return sorted(float(k) for k in tabs) if tabs else [float(doc["dt_r_s"])]


def e_int_table_at(dt: float | None, path: str | None = None) -> dict:
    """The file's e_int table for dt_r = dt, selected by exact key (rd36: tables[repr(dt_r)], dt_r = k dt as the
    executor's ReplanTiming.dt_r() forms it); a file in the single-table form of rd24 (no "tables") must match
    exactly too. dt None: the file's top-level table (dt_r = 2 dt). ValueError for a dt_r without a table."""
    doc = _e_int_doc(path or E_INT_FILE)
    tabs = doc.get("tables")
    if dt is None:
        return _e_int_prepared(doc)
    key = repr(float(dt))
    if tabs is None:
        if float(dt) != float(doc["dt_r_s"]):
            raise ValueError(f"e_int was measured at dt_r = {doc['dt_r_s']!r} s, not {key} s: re-measure with "
                             f"scripts/measure_e_int.py --dt-r {key}")
        return _e_int_prepared(doc)
    if key not in tabs:
        raise ValueError(f"e_int has no table at dt_r = {key} s (measured: {', '.join(sorted(tabs, key=float))}): "
                         f"measure it with scripts/measure_e_int.py --dt-r {key}")
    return _e_int_prepared(tabs[key])


def e_int_at(v: float, dt: float | None, *, path: str | None = None, table: dict | None = None) -> float:
    """e_int(|v|) (m) for a step starting at speed |v|, from the measured table (§2.3.6 "Delay and drift",
    rd24): E_INT_FILE, written by scripts/measure_e_int.py and read once per process (reload_e_int), or `table`
    (e_int_table). The profile between
    samples is bounded by its samples' largest value plus half their largest step (a profile whose slope is at
    most the largest sampled step per spacing exceeds its samples by at most that, at a kink-shaped peak):
    inside a crossing window (a step from there can cross a plant knot, and its error depends on the crossing
    time, with kinks where the largest row changes) over the whole window's samples; elsewhere, where e_int is
    smooth in v, over the two bracketing samples; above v_cap the value at v_cap. `dt`: the decision step the
    caller integrates with, dt_r; the file holds one table per admissible dt_r = k dt (rd36), selected by
    exact key (e_int_table_at); ValueError for a dt_r without a table, or for a `table` measured at another
    dt_r (re-measure: scripts/measure_e_int.py --dt-r). `dt` is required (rd42: an omitted step would silently
    select the file's top-level table); None, passed explicitly, is for offline tools and tests only: the
    file's top-level table (dt_r = 2 dt), or `table` unchecked."""
    if table is not None:
        tab = _e_int_prepared(table)
        if dt is not None and float(dt) != float(tab["dt_r_s"]):
            raise ValueError(f"the e_int table was measured at dt_r = {tab['dt_r_s']!r} s, not {float(dt)!r} s "
                             "(scripts/measure_e_int.py --dt-r)")
    else:
        tab = e_int_table_at(dt, path)
    vs, e = tab["_vs"], tab["_e"]
    av = min(abs(float(v)), float(vs[-1]))
    best = 0.0
    for lo, hi, b in tab["_wb"]:
        if lo <= av <= hi:
            best = max(best, b)
    i = int(np.searchsorted(vs, av))
    if vs[min(i, len(vs) - 1)] == av:
        best = max(best, float(e[min(i, len(vs) - 1)]))
    else:
        best = max(best, max(float(e[i - 1]), float(e[i])) + 0.5 * abs(float(e[i]) - float(e[i - 1])))
    return best


# ==================================================================================== speed sensitivity e_v
# OF38 (rd52, §2.3.5 "Lateral constraints get no margin of their own"; P1). This section was added for OF38 and
# changes no function above it. e_v(v_hat, tau) bounds the path's remaining dependence on the speed error, through
# L_eff(v), k(v), c(v) and the keep law's own speed terms: the largest footprint difference between the keep-mode
# closed loop at the plan's speed v_hat and at the ends of the rd52 box's speed interval, under the same lateral
# law (actions.lateral_step -> actions.steer_input applied to each run's own state), compared at EQUAL DISTANCE
# TRAVELLED (the kinematic part depends on distance, not time; the along-route shift is the box's position side
# m_s, E4's distance-travelled error). rd76: measured over C5's set, where the keep law is defined at every speed of
# the box (keep_domain_margin >= 0), with no excluded runs, and tabulated by that authority margin mu. Measured by
# scripts/measure_e_v.py into E_V_FILE, one table per admissible dt_r = k dt (as e_int, rd36), selected by exact key;
# read by e_v_at.
E_V_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "ident", "e_v.json")


class _EvConstSpeed:
    """Longitudinal stand-in with A = 0 for the e_v rollouts: each row keeps its own constant speed (the speed
    run of OF38: the plan at v_hat, the rig at an end of B(tau)'s speed interval)."""
    throttle_lag = brake_lag = throttle_delay = brake_delay = 0.0

    def accel(self, v, throttle, brake, mass_kg=None, grade=0.0):
        return np.zeros(np.broadcast(np.asarray(v, float), np.asarray(throttle, float),
                                     np.asarray(brake, float)).shape)


_EV_LONGI = _EvConstSpeed()
_EV_COAST = (LonLevel("COAST", 0.0, 0.0, False, True),)


def keep_lane_state(X: np.ndarray, kappa: float) -> tuple[np.ndarray, np.ndarray]:
    """(d, psi_e) of the rear axle of state rows X in the frame of the constant-curvature lane through the origin
    with heading 0 there (forward -z, left -x; the frame of tests/p1/test_p1_steer.py `_lane_of`): d the offset
    to the left of the centreline, psi_e the heading error (left positive). The centre of curvature is at
    (-1/kappa, 0); the centreline point at angle phi from the start is (-1/kappa, 0) + (cos phi, -sin phi)/kappa,
    with lane heading phi there, so the foot of a point at w from the centre has sign(kappa) (cos phi, -sin phi)
    = w/|w|."""
    X2 = np.atleast_2d(np.asarray(X, float))
    x, z, psi = X2[:, IX], X2[:, IZ], X2[:, IPSI]
    k = float(kappa)
    if k == 0.0:
        d, phi = -x, np.zeros(len(x))
    else:
        sg = 1.0 if k > 0.0 else -1.0
        wx, wz = x + 1.0 / k, z
        d = sg * (1.0 / abs(k) - np.hypot(wx, wz))
        phi = np.arctan2(-sg * wz, sg * wx)
    pe = np.mod(psi - phi + math.pi, TAU) - math.pi
    return d, pe


def keep_limits(v: float, kappa: float, geom: RigGeometry, steer, r79=None) -> tuple | None:
    """The keep-mode chain's target and bounds at constant speed v on a lane of constant curvature kappa, as
    search._Ctx.chain forms them (§2.3.6 item 1; on a constant curvature the look-ahead curvature kappa_p is
    kappa): (d_T, a_lim, j_lim) with a_lim = min(a_y,valid(v), v^2/R_min(v)) - v^2 |kappa| (actions.lateral_limits
    "general"), j_lim = actions.j_avail(v, a_lim, kappa) and d_T = lateral_target(kappa). None where the chain
    does not exist (v = 0, no verified a_y,valid, a_lim <= 0 or j_lim <= 0): the law then holds delta (u_0)."""
    from . import actions  # noqa: PLC0415
    if r79 is None:
        from .contracts import R79Limits  # noqa: PLC0415
        r79 = R79Limits()
    v = float(v)
    if not v > 0.0:
        return None
    a_gen, _ = actions.lateral_limits("general", v, steer, r79, kappa=kappa)
    if a_gen is None:
        return None
    a_lim = float(a_gen) - v * v * abs(float(kappa))
    if not a_lim > 0.0:
        return None
    j_lim = float(actions.j_avail(v, a_lim, kappa, steer))
    if not j_lim > 0.0:
        return None
    try:
        dT = float(lateral_target(kappa, geom))
    except ValueError:              # no steady circle on this curvature: no target, no chain
        return None
    return dT, a_lim, j_lim


def _lane_state1(x: float, z: float, psi: float, kappa: float) -> tuple[float, float]:
    """keep_lane_state for one rear-axle pose (x, z, psi), in scalar arithmetic (the same operations and values)."""
    k = float(kappa)
    if k == 0.0:
        d, phi = -x, 0.0
    else:
        sg = 1.0 if k > 0.0 else -1.0
        wx, wz = x + 1.0 / k, z
        d = sg * (1.0 / abs(k) - float(np.hypot(wx, wz)))     # numpy's hypot (math.hypot rounds differently)
        phi = math.atan2(-sg * wz, sg * wx)
    return d, (psi - phi + math.pi) % TAU - math.pi


def keep_input(X: np.ndarray, kappa: float, dt_r: float, geom: RigGeometry, steer, plan=None, *,
               limits=None, r79=None, u_lim=None) -> float:
    """The keep-mode step input at constant speed on a constant curvature: search._Ctx._keep_input21 without a
    longitudinal action (the tube's form, a = a1 = 0, v1 = v, kappa1 = kappa): u = actions.steer_input(
    actions.lateral_step(x, d_T, a_lim, j_lim, dt_r, plan), ...) on the chain state x = (d, v sin psi_e,
    actions.lane_accel(v, 0, psi_e, d, delta, kappa)); the hold u_0 = -c delta / k (clipped) where the chain does
    not exist (keep_limits None); the standstill rule at v = 0 (search's v_stand is 0 in motion).
    u_lim = actions.u_lim_at(v) at the row's own speed. `limits`: keep_limits(v, kappa, ...) when the caller has
    it (constant per run; False for "no chain"); `plan`: the run's actions.LatPlan (one per rollout, as search's);
    `u_lim`: actions.u_lim_at(v) when the caller has it (constant per run)."""
    from . import actions  # noqa: PLC0415
    v = max(float(X[IV]), 0.0)
    de = float(X[IDE])
    ul = float(actions.u_lim_at(v, steer)) if u_lim is None else float(u_lim)
    d, pe = _lane_state1(float(X[IX]), float(X[IZ]), float(X[IPSI]), kappa)
    if not v > 0.0:
        return float(actions.steer_input(0.0, de, v, kappa, dt_r, steer, ul, psi_e=pe, d=d, a=0.0,
                                         v_stand=math.nextafter(0.0, math.inf)))
    lim = keep_limits(v, kappa, geom, steer, r79) if limits is None else limits
    if lim is False or lim is None:
        u0 = -float(steer.c(v)) * de / float(steer.k(v))
        return min(max(u0, -ul), ul)
    dT, a_lim, j_lim = lim
    x = (d, v * math.sin(pe), float(actions.lane_accel(v, 0.0, pe, d, de, kappa, steer)))
    j = actions.lateral_step(x, dT, a_lim, j_lim, dt_r, plan=plan)
    return float(actions.steer_input(j, de, v, kappa, dt_r, steer, ul, psi_e=pe, d=d, a=0.0))


def keep_rollouts(X0: np.ndarray, kappa, n_steps, dt_r: float, geom: RigGeometry, steer, mass_kg: float):
    """Exact-plant rollouts (rig.step at dt_r, constant speed per row) of the keep-mode closed loop (keep_input,
    one actions.LatPlan per row) from the rows X0 on lanes of constant curvature kappa (per row), each for its
    own n_steps. Returns (S, U, fail): S (R, N + 1, STATE_DIM) the states at the step ends (NaN past a row's
    end), U (R, N) the inputs held over each step, N = max(n_steps), fail (R,) the step at which the law raised
    (ValueError from actions.lateral_step: the chain state left the set its construction exists for, or its
    RuntimeError "guard:defect"; the row stops there, as search's near rollout does) or -1. The law is scalar (per
    row, its u_lim and keep_limits once per run: the speed is constant); the plant step is vectorised over the rows
    still running."""
    from . import actions  # noqa: PLC0415
    from .contracts import R79Limits  # noqa: PLC0415
    X = np.array(np.atleast_2d(np.asarray(X0, float)))
    R = len(X)
    kap = np.broadcast_to(np.asarray(kappa, float), (R,)).astype(float)
    n = np.broadcast_to(np.asarray(n_steps, int), (R,)).astype(int)
    N = int(n.max()) if R else 0
    S = np.full((R, N + 1, STATE_DIM), np.nan)
    U = np.full((R, N), np.nan)
    S[:, 0] = X
    r79 = R79Limits()
    lims, uls = [], []
    for r in range(R):
        lim = keep_limits(float(X[r, IV]), float(kap[r]), geom, steer, r79)
        lims.append(False if lim is None else lim)
        uls.append(float(actions.u_lim_at(max(float(X[r, IV]), 0.0), steer)))
    plans = [actions.LatPlan() for _ in range(R)]
    fail = np.full(R, -1, int)
    for k in range(N):
        act = [r for r in np.flatnonzero(n > k) if fail[r] < 0]
        u = []
        for r in act:
            try:
                u.append(keep_input(X[r], float(kap[r]), dt_r, geom, steer, plans[r], limits=lims[r], r79=r79,
                                    u_lim=uls[r]))
            except ValueError:
                fail[r] = k
                u.append(math.nan)
            except RuntimeError as exc:         # actions' own computation guard ("guard:defect"), as search's
                if not str(exc).startswith("guard:defect"):
                    raise
                fail[r] = k
                u.append(math.nan)
        act = np.array([r for r in act if fail[r] < 0], int)
        u = np.array([x for x in u if x == x])
        if not len(act):
            if not (n > k + 1).any():
                break
            continue
        X[act] = step(X[act], u, np.zeros(len(act), int), dt_r, geom, steer, _EV_LONGI, mass_kg, 0.0,
                      levels=_EV_COAST)
        S[act, k + 1] = X[act]
        U[act, k] = u
    return S, U, fail


def _corner_gap(Ya: np.ndarray, Yb: np.ndarray, geom: RigGeometry) -> np.ndarray:
    """Per row, the largest distance between corresponding body corners (both bodies) of the rows Ya and Yb: the
    largest footprint difference (a rigid body's displacement is affine in the point, so its largest is at a
    corner; the corners are footprint_points(Y, geom, inf))."""
    return np.max(np.linalg.norm(footprint_points(Ya, geom, math.inf) - footprint_points(Yb, geom, math.inf),
                                 axis=2), axis=1)


def equal_distance_gap(S_slow: np.ndarray, v_slow: float, S_fast: np.ndarray, U_fast: np.ndarray, v_fast: float,
                       k_max: int, dt_r: float, geom: RigGeometry, steer, mass_kg: float) -> np.ndarray:
    """Per row, the largest footprint difference (_corner_gap) between two constant-speed runs at equal distance
    travelled, over the slower run's step ends k = 0..k_max (distance s_k = k dt_r v_slow): the slower run's
    state at its step end against the faster run's state at the same distance, time t = s_k / v_fast. That is
    the faster run's step end j = floor(t / dt_r) continued by the exact plant over t - j dt_r with that step's
    held input (rig.step; exact in the plant's sense: the held input is what acts inside the step). The rows
    share the speed pair, so every k is one vectorised step. S_* (R, ., STATE_DIM) and U_fast (R, .) as
    keep_rollouts returns them; the faster run must reach step ceil(k_max v_slow / v_fast)."""
    R = len(S_slow)
    best = np.zeros(R)
    ratio = float(v_slow) / float(v_fast)
    zero = np.zeros(R, int)
    for k in range(int(k_max) + 1):
        q = k * ratio
        j = int(math.floor(q))
        h = (q - j) * float(dt_r)
        Yf = S_fast[:, j]
        if h > 0.0:
            Yf = step(Yf, U_fast[:, j], zero, h, geom, steer, _EV_LONGI, mass_kg, 0.0, levels=_EV_COAST)
        best = np.maximum(best, _corner_gap(S_slow[:, k], Yf, geom))
    return best


def _partial(S_fast, U_fast, rows, q, dt_r, geom, steer, mass_kg) -> np.ndarray:
    """The faster run's exact states (equal_distance_gap's continuation) at fractional step positions q (per row)."""
    out = []
    for r, x in zip(rows, q):
        j = int(math.floor(x))
        h = (x - j) * float(dt_r)
        Y = S_fast[r, j]
        if h > 0.0:
            Y = step(Y[None], U_fast[r, j:j + 1], np.zeros(1, int), h, geom, steer, _EV_LONGI, mass_kg, 0.0,
                     levels=_EV_COAST)[0]
        out.append(Y)
    return np.array(out)


def equal_distance_profile(S_slow: np.ndarray, v_slow: float, S_fast: np.ndarray, U_fast: np.ndarray,
                           v_fast: float, k_max: int, dt_r: float, geom: RigGeometry, steer, mass_kg: float):
    """equal_distance_gap's comparison at every slower step end k = 0..k_max at once: (G, err), G (R, k_max + 1) the
    footprint difference per row and k, err the largest |exact - interpolated| gap found at the checked points.
    The faster run's state between its step ends is the cubic Hermite interpolant of the plant's own trajectory:
    the step-end states and the state derivative (rig.derivative) at both ends under the step's held input, so
    every column is C^1 and its error is O(dt_r^4) where the field is smooth inside the step (a lock event inside
    a step is not). Each row's largest-gap point is recomputed with the exact continuation (_partial), and the
    larger of the exact and the interpolated value is kept there; err reports the largest difference found
    (computation check; e_v.json records it per table as interp_err_m)."""
    R = len(S_slow)
    K = int(k_max)
    ratio = float(v_slow) / float(v_fast)
    q = np.arange(K + 1) * ratio
    j = np.floor(q).astype(int)
    th = q - j
    h = float(dt_r)
    # derivatives at the start and end of every faster step that holds a comparison point inside it
    inner = th > 0.0
    Yf = S_fast[:, j].copy()                                 # (R, K + 1, D): exact where th == 0
    if inner.any():
        js = np.unique(j[inner])
        A = S_fast[:, js].reshape(-1, STATE_DIM)
        B = S_fast[:, js + 1].reshape(-1, STATE_DIM)
        u = U_fast[:, js].reshape(-1)
        zero = np.zeros(len(u), int)
        F0 = derivative(A, u, zero, geom, steer, _EV_LONGI, mass_kg, 0.0, levels=_EV_COAST).reshape(R, len(js), -1)
        F1 = derivative(B, u, zero, geom, steer, _EV_LONGI, mass_kg, 0.0, levels=_EV_COAST).reshape(R, len(js), -1)
        pos = np.searchsorted(js, j[inner])
        t = th[inner][None, :, None]
        h00, h10 = 2 * t ** 3 - 3 * t ** 2 + 1, t ** 3 - 2 * t ** 2 + t
        h01, h11 = -2 * t ** 3 + 3 * t ** 2, t ** 3 - t ** 2
        P0, P1 = S_fast[:, js][:, pos], S_fast[:, js + 1][:, pos]
        Yi = h00 * P0 + h10 * h * F0[:, pos] + h01 * P1 + h11 * h * F1[:, pos]
        Yi[..., IV] = P0[..., IV]
        Yi[..., IG] = P0[..., IG]
        Yf[:, inner] = Yi
    Ys = S_slow[:, :K + 1]
    G = _corner_gap(Ys.reshape(-1, STATE_DIM), Yf.reshape(-1, STATE_DIM), geom).reshape(R, K + 1)
    G = np.where(np.isnan(G), math.inf, G)        # a run stopped where the law raised (keep_rollouts): no bound
    err = 0.0
    km = np.argmax(G, axis=1)
    chk = [r for r in range(R) if th[km[r]] > 0.0 and math.isfinite(G[r, km[r]])]
    if chk:
        Ye = _partial(S_fast, U_fast, chk, q[km[chk]], dt_r, geom, steer, mass_kg)
        ge = _corner_gap(Ys[chk, km[chk]], Ye, geom)
        for r, g in zip(chk, ge):
            err = max(err, abs(float(g) - float(G[r, km[r]])))
            G[r, km[r]] = max(float(g), float(G[r, km[r]]))
    return G, err


def _ayv_min(steer, lo: float, hi: float) -> float:
    """The least a_y,valid over speeds [lo, hi] (RigSteering.a_y_valid_at is piecewise constant on the E3 bands,
    the band of |v| by searchsorted 'left' on the band ends): its value at lo, at hi and just above every band end
    inside, over the rigs it reads."""
    lo, hi = max(float(lo), 0.0), max(float(hi), float(lo), 0.0)
    cand = [lo, hi]
    for r in getattr(steer, "rigs", None) or []:
        for e in np.asarray(getattr(r, "ay_hi", []), float):
            if lo <= e < hi:
                cand.append(math.nextafter(float(e), math.inf))
    vals = [steer.a_y_valid_at(x) for x in cand]
    if any(q is None for q in vals):
        return math.nan
    return float(min(vals))


def c5_curvature(v_hat: float, v_lo: float, v_hi: float, geom: RigGeometry, steer, *, r79=None,
                 iters: int = 2 * _ROOT_ITERS) -> float:
    """kappa_adm >= 0: the largest lane curvature on which a keep-mode row at v_hat, centred (the chain's target
    (d_T, 0, 0): rear axle at d_T, psi_e = 0, tan(delta_t) = L_eff(v_hat) kappa / (1 - kappa d_T)), passes the
    rd52 C5 test over the box's speed interval [v_lo, v_hi], v_hi^2 tan(delta_t) / L_eff(v_hi) <= the least
    a_y,valid over [v_lo, v_hi] (§2.3.5 rd52 "C5"), and has its keep chain (keep_limits at v_hat: a_lim > 0, the
    steady circle exists). Each condition only tightens as kappa grows, so the admitted set is an interval [0,
    kappa_adm]; kappa_adm is bracketed by bisection of [0, a_gen(v_hat)/v_hat^2] (`iters` halvings, a computation
    count; the admitted end is returned). 0 at v_hat = 0."""
    from . import actions  # noqa: PLC0415
    if r79 is None:
        from .contracts import R79Limits  # noqa: PLC0415
        r79 = R79Limits()
    v = float(v_hat)
    if not v > 0.0:
        return 0.0
    a_gen, _ = actions.lateral_limits("general", v, steer, r79, kappa=0.0)
    if a_gen is None:
        return 0.0
    ay_min = _ayv_min(steer, v_lo, v_hi)
    L0, L1 = float(steer.L_eff(v)), float(steer.L_eff(float(v_hi)))

    def ok(k: float) -> bool:
        if keep_limits(v, k, geom, steer, r79) is None:
            return False
        try:
            dT = lateral_target(k, geom)
        except ValueError:
            return False
        tan_d = L0 * k / (1.0 - k * dT)
        return float(v_hi) ** 2 * tan_d / L1 <= ay_min

    lo, hi = 0.0, float(a_gen) / (v * v)
    if ok(hi):
        return hi
    for _ in range(int(iters)):
        mid = 0.5 * (lo + hi)
        if mid <= lo or mid >= hi:
            break
        if ok(mid):
            lo = mid
        else:
            hi = mid
    return lo


def centred_corners(v_hat: float, kappa: float, dt_r: float, geom: RigGeometry, steer) -> np.ndarray:
    """The keep-mode start states of the e_v runs on a lane of constant curvature kappa at v_hat (rows of
    STATE_DIM): the centre and the 8 corners of the centred set C(v_hat) (actions.centred: |d - d_T| <=
    j_r dt_r^3/6, |d'| <= j_r dt_r^2/2, |d''| <= j_r dt_r, j_r = v^2 h95/L_eff) as chain states (d, v sin psi_e,
    lane_accel), mapped to the physical state: d = d_T + e0, psi_e = asin(e1 / v), delta from lane_accel(v, 0,
    psi_e, d, delta, kappa) = e2; the trailer at the target's steady articulation (_steady_theta of the target
    wheel angle; 0 on a straight); rear axle at the lane's origin, speed v_hat, forward gear, lag states 0."""
    from . import actions  # noqa: PLC0415
    v, k, h = float(v_hat), float(kappa), float(dt_r)
    L = float(steer.L_eff(v))
    j = v * v * actions.h95_at(v, steer) / L
    b = (j * h ** 3 / 6.0, j * h * h / 2.0, j * h)
    dT = float(lateral_target(k, geom))
    th = 0.0
    if k != 0.0:
        t_ = _steady_theta(math.atan(L * k / (1.0 - k * dT)), L, geom)
        th = 0.0 if t_ is None else float(t_)
    rows = []
    for s0, s1, s2 in [(0, 0, 0)] + [(a, b_, c) for a in (-1, 1) for b_ in (-1, 1) for c in (-1, 1)]:
        e0, e1, e2 = s0 * b[0], s1 * b[1], s2 * b[2]
        d = dT + e0
        pe = math.asin(e1 / v)
        cp = math.cos(pe)
        tan_d = L * (e2 / (v * cp) + k * v * cp / (1.0 - k * d)) / v
        rows.append([-d, 0.0, pe, th, math.atan(tan_d), v, 1.0, 0.0, 0.0])
    return np.array(rows)


def _poly_roots_in(c, lo: float, hi: float) -> list:
    """The real roots in (lo, hi) at which the polynomial with coefficients c (highest first, degree <= 3) changes
    sign (a root without a sign change is no extremum of the function it is the derivative of): closed form up to
    degree 2 (the cancellation-free pair), for degree 3 both ends of a bisection bracket (adjacent doubles) on every
    stretch between the derivative's roots where the sign changes."""
    c = [float(x) for x in c]
    while c and c[0] == 0.0:
        c = c[1:]
    n = len(c) - 1
    if n <= 0:
        return []
    if n == 1:
        r = -c[1] / c[0]
        return [r] if lo < r < hi else []
    if n == 2:
        A, B, C = c
        D = B * B - 4.0 * A * C
        if not D > 0.0:
            return []
        qq = -0.5 * (B + math.copysign(math.sqrt(D), B))
        return sorted(r for r in (qq / A, C / qq) if lo < r < hi)

    def P(x: float) -> float:
        return ((c[0] * x + c[1]) * x + c[2]) * x + c[3]

    cuts = [lo] + _poly_roots_in((3.0 * c[0], 2.0 * c[1], c[2]), lo, hi) + [hi]
    out = []
    for a, b in zip(cuts[:-1], cuts[1:]):
        if not (math.isfinite(a) and math.isfinite(b)):
            continue
        fa, fb = P(a), P(b)
        if not ((fa < 0.0 < fb) or (fb < 0.0 < fa)):
            continue
        neg_a = fa < 0.0
        for _ in range(4 * _ROOT_ITERS):
            m = 0.5 * (a + b)
            if m <= a or m >= b:
                break
            fm = P(m)
            if fm == 0.0:
                a = b = m
                break
            if (fm < 0.0) == neg_a:
                a = m
            else:
                b = m
        out += [x for x in {a, b} if lo < x < hi]
    return sorted(out)


class _KeepDomain:
    """keep_domain_margin's speed structure for one speed interval [v_lo, v_hi] (rd76), shared by the rows tested
    over it: the evaluation speeds that do not depend on the row (the interval's ends above the standstill
    threshold, the L_eff knots inside it, and both sides of every a_y,valid band edge inside it: a_y,valid is
    piecewise constant on the E3 bands), the pieces between consecutive knots and edges (on each, L_eff(v) = p + q v
    and a_y,valid is constant), and a_gen(v) = min(a_y,valid(v), v^2/R_min(v)) at the shared speeds (the value
    actions.lateral_limits("general") returns: actions.lock_accel is v^2 tan(max_delta)/L_eff(v))."""

    def __init__(self, v_lo: float, v_hi: float, steer, v_stand: float) -> None:
        from . import actions  # noqa: PLC0415
        self.steer = steer
        self._lock = actions.lock_accel
        self._lane_accel = actions.lane_accel
        va = max(float(v_lo), math.nextafter(float(v_stand), math.inf))
        vb = float(v_hi)
        self.pts = None
        self.pieces: list = []
        self.bad = False
        md = getattr(steer, "max_delta", None)
        self.tm = math.tan(float(md)) if md is not None and float(md) > 0.0 else None
        if not vb >= va:
            return                                   # no speed of the interval above v_stand: nothing to test
        knots, edges = [], []
        for name in ("centres", "_leff_v"):          # RigSteering / ident.SteeringModel L_eff knots
            x = getattr(steer, name, None)
            if x is not None:
                knots += [float(q) for q in np.asarray(x, float).reshape(-1)]
        for r in getattr(steer, "rigs", None) or []:  # RigSteering: the E3 band ends of every rig
            edges += [float(q) for q in np.asarray(getattr(r, "ay_hi", []), float).reshape(-1)]
        for row in getattr(steer, "_ayv", None) or []:  # ident.SteeringModel: (lo, hi, a) bands
            edges += [float(row[0]), float(row[1])]
        pts, brk = {va, vb}, {va, vb}
        for x in knots:
            if va < x < vb:
                pts.add(x)
                brk.add(x)
        for e in edges:
            if va < e < vb:
                brk.add(e)
            for x in (math.nextafter(e, -math.inf), e, math.nextafter(e, math.inf)):
                if va <= x <= vb:
                    pts.add(x)
        b = sorted(brk)
        for b0, b1 in zip(b[:-1], b[1:]):
            L0, L1 = float(steer.L_eff(b0)), float(steer.L_eff(b1))
            q = (L1 - L0) / (b1 - b0)
            self.pieces.append((b0, b1, L0 - q * b0, q))
        self.pts = sorted(pts)
        self.ag = [self.a_gen(v) for v in self.pts]
        self.bad = any(a is None for a in self.ag)

    def a_gen(self, v: float):
        ayv = self.steer.a_y_valid_at(v)
        if ayv is None:
            return None
        return min(float(ayv), float(self._lock(v, self.steer)))

    def margin(self, a, psi_e: float, d: float, delta: float, kappa) -> float:
        """keep_domain_margin's mu for one row over this interval (its docstring)."""
        if self.pts is None:
            return math.inf
        if self.bad:
            return -math.inf
        ks = [float(x) for x in kappa] if isinstance(kappa, (tuple, list, np.ndarray)) else [float(kappa)]
        am = max(abs(float(x)) for x in a) if isinstance(a, (tuple, list, np.ndarray)) else abs(float(a))
        pe, d, de = float(psi_e), float(d), float(delta)
        C = am * abs(math.sin(pe))                   # |a sin(psi_e)| at its largest over the interval
        cp = math.cos(pe)
        beta = cp * math.tan(de)
        cand = []
        for k in ks:
            f = 1.0 - k * d
            if not f > 0.0:
                return -math.inf                     # at or beyond the centre of curvature (lane_accel's domain)
            alpha = -k * cp * cp / f
            # v^2 |kappa| + |d''_v| = C + max over s = +-1 of v^2 (a_s + b_s / L_eff(v)), a_s = |kappa| + s alpha,
            # b_s = s beta (d''_v = a sin(psi_e) + v^2 (alpha + beta / L_eff(v)), actions.lane_accel)
            for s in (1.0, -1.0):
                a_s, b_s = abs(k) + s * alpha, s * beta
                for b0, b1, p, q in self.pieces:
                    if q == 0.0:
                        continue                     # L_eff constant: v^2 (a_s + b_s/L) is monotone in v > 0
                    # a_y,valid regime, mu = 1 - (C + v^2 (a_s + b_s/L))/A: d/dv [v^2 (a_s + b_s/L)] = 0 where
                    # 2 a_s L^2 + b_s L + b_s p = 0 (L = p + q v)
                    for L in _poly_roots_in((2.0 * a_s, b_s, b_s * p), -math.inf, math.inf):
                        v = (L - p) / q
                        if b0 < v < b1:
                            cand.append(v)
                    if self.tm is not None and C > 0.0:
                        # lock regime, mu = 1 - (C L/v^2 + a_s L + b_s)/tan(max_delta): a_s q v^3 - C q v - 2 C p = 0
                        cand += _poly_roots_in((a_s * q, 0.0, -C * q, -2.0 * C * p), b0, b1)
        best = math.inf
        for v, ag in list(zip(self.pts, self.ag)) + [(v, self.a_gen(v)) for v in cand]:
            if ag is None:
                return -math.inf
            for k in ks:
                al = ag - v * v * abs(k)
                if not al > 0.0:
                    return -math.inf
                dd = abs(float(self._lane_accel(v, 0.0, pe, d, de, k, self.steer))) + C
                m = (al - dd) / ag
                if m < best:
                    best = m
        return best


def keep_domain_margin(v_lo: float, v_hi: float, a, psi_e: float, d: float, delta: float, kappa, steer, *,
                       v_stand: float | None = None) -> float:
    """mu, the keep law's authority margin over a row's box (rd76, §2.3.5 C5 "The keep law's domain over the whole
    box"): the least, over the evaluation speeds v of [v_lo, v_hi] above the standstill threshold v_stand and over
    both kappa extremes, of (a_lim(v) - |d''_v|) / a_gen(v), with
      a_gen(v) = min(a_y,valid(v), v^2/R_min(v))   (actions.lateral_limits("general")),
      a_lim(v) = a_gen(v) - v^2 |kappa|            (the keep chain's bound, keep_limits),
      d''_v    = actions.lane_accel(v, a, psi_e, d, delta, kappa), with its a sin(psi_e) term bounded by its largest
                 magnitude over the interval: |d''_v| <= |lane_accel(v, 0, ...)| + max|a| |sin(psi_e)|.
    The row is in the law's domain at every speed of its box (C5-feasible under rd76) iff mu >= 0: an evaluation
    speed with a_lim <= 0, or without a verified a_y,valid, returns -inf. mu < 1 except on a straight lane with
    d''_v = 0 (mu = 1).
    Evaluation speeds (exact, rd76 "Evaluated exactly"): the interval's ends, the L_eff knots and both sides of the
    a_y,valid band edges inside it, and on each piece between them (L_eff = p + q v linear, a_y,valid constant) the
    critical points of v^2 (alpha + beta/L_eff(v)) per sign branch of |d''_v| (the roots of a quadratic in L_eff)
    and, where a sin(psi_e) != 0 and the lock binds, of the lock-regime ratio (a cubic): mu(v) is the least of the
    two regimes' smooth branch functions, each extreme at a piece end or at such a root, so the least over these
    speeds is the least over the interval. Below the threshold the chain is not used (§2.3.6 "At standstill"); no
    speed above it: +inf (nothing to test).
      v_lo, v_hi: the box's speed interval [v_hat - m_v-(tau), v_hat + m_v+(tau)] (m/s; v_lo may be <= 0);
      a: the row's longitudinal acceleration (m/s^2), a number or the (lo, hi) range over the interval;
      psi_e, d, delta: the row's heading error (rad), offset (m) and wheel angle (rad), lane frame (lane_accel);
      kappa: the lane curvature (1/m), a number or the extremes (kappa_lo, kappa_hi) over the row's position interval
        (|d''_v| + v^2 |kappa| is convex in kappa, so they suffice);
      v_stand: the E5 standstill threshold (m/s); default ident.load_standstill().v_max (read per call)."""
    if v_stand is None:
        from . import ident  # noqa: PLC0415
        v_stand = ident.load_standstill().v_max
    return _KeepDomain(v_lo, v_hi, steer, v_stand).margin(a, psi_e, d, delta, kappa)


def _t_star(v: float, tau: float, pos_lo, tau_max: float) -> float:
    """t* >= tau: the time after which the rd52 box's slowest rig, at position v t - m_s-(t) (m_s- = pos_lo.v, rd62's
    position-quantile curve: q975 of E4's open-loop position error, running maximum, 0 at the root), has reached the
    plan's distance v tau; tau_max when it has not by then. The last crossing, found exactly: the curve is piecewise
    linear with knots pos_lo.T and pos_lo.t_c (search._Margin), so v t - m_s-(t) - v tau is linear between them;
    bisection to adjacent doubles on the last stretch where it is still negative."""
    t0, ts = float(tau), float(tau_max)
    if not v > 0.0:
        return ts

    def g(t: float) -> float:
        return v * t - float(pos_lo.v(t)) - v * t0

    if g(ts) < 0.0:
        return ts
    kn = {t0, ts}
    kn.update(float(x) for x in (getattr(pos_lo, "T", None) or []) if t0 < float(x) < ts)
    tc = float(getattr(pos_lo, "t_c", math.inf))
    if t0 < tc < ts:
        kn.add(tc)
    kn = sorted(kn)
    for i in range(len(kn) - 2, -1, -1):
        if g(kn[i]) < 0.0:
            a, b = kn[i], kn[i + 1]
            for _ in range(4 * _ROOT_ITERS):
                m = 0.5 * (a + b)
                if m <= a or m >= b:
                    break
                if g(m) < 0.0:
                    a = m
                else:
                    b = m
            return b
    return t0


def _admitted_end(f, lo: float, hi: float, tol: float) -> float:
    """The admitted end of a bracket [lo, hi] of f's sign change, f(lo) >= 0 > f(hi) (f not evaluated at the ends
    here: lo admitted, hi not), narrowed by the Illinois false position until it is at most tol wide (bisection
    where the false position falls outside it); returns the end with f >= 0."""
    flo, fhi = None, None
    side = 0
    for _ in range(4 * _ROOT_ITERS):
        if hi - lo <= tol:
            break
        if flo is None or fhi is None or not (fhi < 0.0 <= flo):
            x = 0.5 * (lo + hi)
        else:
            x = (lo * fhi - hi * flo) / (fhi - flo)
            if not lo < x < hi:
                x = 0.5 * (lo + hi)
        fx = f(x)
        if fx >= 0.0:
            lo, flo = x, fx
            if side == 1 and fhi is not None:
                fhi *= 0.5
            side = 1
        else:
            hi, fhi = x, fx
            if side == -1 and flo is not None:
                flo *= 0.5
            side = -1
    return lo


# The e_v sampling (OF38, rd76; computation choices of density, not margins): the rejection share's uniform
# curvature grid over C5's rd52 interval [0, kappa_adm] (E_V_SHARE_N + 1 curvatures x the 9 starts of C), and the
# precision of the curvature that puts a start of C at a mu knot (kappa_adm 2^-E_V_TARGET_ITERS, _admitted_end).
E_V_SHARE_N = 2 ** 5
E_V_TARGET_ITERS = 20


def e_v_speed_row(v_hat: float, dt_r: float, taus, box_up, box_lo, pos_lo, tau_max: float, geom: RigGeometry, steer,
                  mass_kg: float, mu_grid, *, v_stand: float, n_share: int = E_V_SHARE_N,
                  target_iters: int = E_V_TARGET_ITERS, steer_alt=None) -> dict:
    """The e_v cells of one plan speed (OF38 under rd76): per horizon tau_i of `taus` (ascending, > 0, the last one
    tau_max) and per mu cell [mu_grid[j], mu_grid[j + 1]) (the last up to 1; mu_grid ascending from 0), the largest
    equal-distance footprint gap over the sampled rows whose keep_domain_margin over B(tau_i)'s speed interval falls
    in the cell.

    box_up, box_lo: the rd52 box's speed sides (.v(tau): m_v+, m_v-; search._Margin of E4's speed quantiles);
    pos_lo: the position side m_s- (.v(tau); search._Margin of E4's position quantile q975, rd62), for t*.
    Per tau_i, with [v_lo, v_hi] = [v_hat - m_v-(tau_i), v_hat + m_v+(tau_i)] and kappa_adm,i = c5_curvature over it
    (rd52's C5 test on C's centre):
      * rejection share: the rows (C's centre and 8 corners, centred_corners) on the curvatures f kappa_adm,i / n_share,
        f = 0..n_share, whose keep_domain_margin is < 0 (the rows C5's rd76 test removes from rd52's set);
      * sampled rows: each start r of C on kappa = 0 and, per mu knot mu_j, on the largest kappa in [0, kappa_adm,i]
        at which start r has mu >= mu_j (_admitted_end, to within kappa_adm,i 2^-target_iters; kappa_adm,i where its mu
        stays at or above mu_j; none where its mu is below mu_j already at kappa = 0): every start at every cell's
        lower end, the most adverse curvature of that start in the cell, the domain's edge (mu_j = 0) included. A
        sampled row with mu < 0 is outside the domain (rejected, counted); every other row is measured, none
        excluded;
      * a row's gap: the plan, the keep closed loop at constant v_hat, against the same law (keep_rollouts) from the
        same state at constant v+ = v_hi (compared at the plan's step ends up to tau_i), v- = v_lo and v-* = v_hat -
        m_v-(t*_i) (compared at their own step ends up to the plan's distance v_hat tau_i and time tau_max; t*_i:
        _t_star with rd62's m_s-), at equal distance travelled (equal_distance_profile), the largest over the
        compared step ends and the speeds. A speed end at or below 0 travels no distance: gap 0 (the root's). A run
        the law stopped (lateral_step raised) before the comparison's end gives gap inf, kept (no exclusion), and is
        listed in "defects" (a defect of the rd76 domain test: the row was admitted).
    Horizons with the same speed interval (the box is flat beyond its last rising horizon) share the sampled rows
    and the runs (each run as long as its longest use; a comparison reads its prefix). `steer_alt` (attribution
    only): the steering model of the speed runs; default `steer`. kappa < 0 is the mirror image (odd symmetry,
    tests/p1/test_p1_ev.py), covered through C's corners.
    Returns: "cells" (n_tau x M: the largest gap per cell, NaN where no row fell), "counts" (n_tau x M), "share"
    (per tau), "n_share_rows", "rejected", "sampled" (per tau, the sampled rows' rejected and total counts),
    "kappa_adm", "kappa_edge" (C's centre's mu = 0 curvature, kappa_adm where it stays positive), "mu_min" (the
    least admitted mu), "m_up", "m_lo", "t_star", "m_lo_star", "worst" (per tau, the arg-max row), "defects",
    "interp_err_m"."""
    taus = [float(t) for t in taus]
    grid = [float(x) for x in mu_grid]
    M = len(grid)
    v, h = float(v_hat), float(dt_r)
    st_a = steer if steer_alt is None else steer_alt
    n_tau = len(taus)
    out = {"v_hat_mps": v, "cells": [[math.nan] * M for _ in taus], "counts": [[0] * M for _ in taus],
           "share": [0.0] * n_tau, "n_share_rows": 0, "rejected": [0] * n_tau, "sampled": [0] * n_tau,
           "kappa_adm": [0.0] * n_tau, "kappa_edge": [0.0] * n_tau, "mu_min": [math.nan] * n_tau,
           "m_up": [float(box_up.v(t)) for t in taus], "m_lo": [float(box_lo.v(t)) for t in taus],
           "t_star": [_t_star(v, t, pos_lo, tau_max) for t in taus], "worst": [None] * n_tau, "defects": [],
           "interp_err_m": 0.0}
    out["m_lo_star"] = [float(box_lo.v(t)) for t in out["t_star"]]
    if not v > 0.0:
        out["cells"] = [[0.0] * M for _ in taus]     # the plan travels no distance: the root's gap
        return out

    def cell(mu: float) -> int:
        return max(int(np.searchsorted(grid, mu, side="right")) - 1, 0)

    corners: dict = {}

    def starts_at(kappa: float) -> np.ndarray:
        if kappa not in corners:
            corners[kappa] = centred_corners(v, kappa, h, geom, steer)
        return corners[kappa]

    def mu_of(dom, kappa: float, r: int) -> float:
        X = starts_at(kappa)[r:r + 1]
        dd, pe = keep_lane_state(X, kappa)
        return dom.margin(0.0, float(pe[0]), float(dd[0]), float(X[0, IDE]), kappa)

    groups: dict = {}                                # the speed interval -> its horizons
    for i in range(n_tau):
        groups.setdefault((out["m_up"][i], out["m_lo"][i]), []).append(i)
    n_s = len(starts_at(0.0))
    for (mu_p, ml), I in groups.items():
        vlo, vhi = v - ml, v + mu_p
        ka = c5_curvature(v, vlo, vhi, geom, steer)
        dom = _KeepDomain(vlo, vhi, steer, v_stand)
        # rejection share over rd52's C5 set (uniform in kappa)
        rej = 0
        for f in range(int(n_share) + 1):
            kf = ka * f / int(n_share)
            rej += sum(1 for r in range(n_s) if not mu_of(dom, kf, r) >= 0.0)
        share = rej / ((int(n_share) + 1) * n_s)
        out["n_share_rows"] = (int(n_share) + 1) * n_s
        # the sampled rows: every start at every mu knot's curvature
        rows = {}                                    # (kappa, start) -> mu
        k_edge = ka if mu_of(dom, ka, 0) >= 0.0 else 0.0
        for r in range(n_s):
            m0 = mu_of(dom, 0.0, r)
            rows[(0.0, r)] = m0
            m_ka = mu_of(dom, ka, r)
            lo_prev = 0.0
            for mj in sorted(grid, reverse=True):
                if not m0 >= mj:
                    continue
                if m_ka >= mj:
                    kj = ka
                else:
                    kj = _admitted_end(lambda x: mu_of(dom, x, r) - mj, lo_prev, ka, ka * 2.0 ** -int(target_iters))
                lo_prev = kj
                if mj == 0.0 and r == 0:
                    k_edge = kj
                rows[(kj, r)] = mu_of(dom, kj, r)
        adm = [(kappa, r, mu) for (kappa, r), mu in sorted(rows.items()) if mu >= 0.0]
        n_rej = len(rows) - len(adm)
        mu_min = min((mu for _, _, mu in adm), default=math.nan)
        # per horizon: its speed ends and comparison lengths
        uses: dict = {}                              # v_alt -> [(tau index, side, k_m, n_a)]
        K = {}
        for i in I:
            t = taus[i]
            K[i] = int(math.floor(t / h + 1e-9))
            out["kappa_adm"][i], out["kappa_edge"][i], out["mu_min"][i] = ka, k_edge, mu_min
            out["share"][i], out["sampled"][i], out["rejected"][i] = share, len(rows), n_rej
            if vhi > v:
                uses.setdefault(vhi, []).append((i, "+", K[i], int(math.ceil(K[i] * v / vhi)) + 1))
            mls = out["m_lo_star"][i]
            for side, m_ in (("-", ml), ("-*", mls)):
                vm = v - m_
                if vm > 0.0 and vm < v and not (side == "-*" and m_ == ml):
                    k_m = int(math.floor(min(v * t / vm, float(tau_max)) / h + 1e-9))
                    uses.setdefault(vm, []).append((i, side, k_m, k_m))
        gaps = {i: [0.0] * len(adm) for i in I}
        g_side = {i: [(None, None)] * len(adm) for i in I}
        if adm and uses:
            Xp = np.array([starts_at(kappa)[r] for kappa, r, _ in adm])
            kp = np.array([kappa for kappa, _, _ in adm])
            Sp, Up, Fp = keep_rollouts(Xp, kp, max(K.values()) + 1, h, geom, steer, mass_kg)
            for va, us in sorted(uses.items()):
                k_max = max(u[2] for u in us)
                Xa = Xp.copy()
                Xa[:, IV] = va
                Sa, Ua, Fa = keep_rollouts(Xa, kp, max(u[3] for u in us), h, geom, st_a, mass_kg)
                if va > v:
                    G, err = equal_distance_profile(Sp, v, Sa, Ua, va, k_max, h, geom, st_a, mass_kg)
                else:
                    G, err = equal_distance_profile(Sa, va, Sp, Up, v, k_max, h, geom, steer, mass_kg)
                out["interp_err_m"] = max(out["interp_err_m"], err)
                cum = np.maximum.accumulate(G, axis=1)       # (rows, k): the largest gap up to k
                for i, side, k_m, _ in us:
                    g = cum[:, k_m]
                    for n, (kappa, r, mu) in enumerate(adm):
                        x = float(g[n])
                        if not math.isfinite(x):
                            out["defects"].append({"tau_s": taus[i], "kappa": float(kappa), "start": int(r),
                                                   "mu": float(mu), "side": side, "v_alt": float(va),
                                                   "plan_step": int(Fp[n]), "alt_step": int(Fa[n])})
                            x = math.inf
                        if g_side[i][n][0] is None or x > gaps[i][n]:
                            gaps[i][n], g_side[i][n] = max(gaps[i][n], x), (side, va)
        for i in I:
            c, cn = out["cells"][i], out["counts"][i]
            for n, (kappa, r, mu) in enumerate(adm):
                g = gaps[i][n]
                j = cell(mu)
                c[j] = g if not c[j] >= g else c[j]
                cn[j] += 1
                w = out["worst"][i]
                if w is None or g > w["gap_m"]:
                    side, va = g_side[i][n]
                    out["worst"][i] = {"kappa": float(kappa), "kappa_frac": float(kappa / ka) if ka else 0.0,
                                       "mu": float(mu), "side": side, "v_alt": None if va is None else float(va),
                                       "start": int(r), "gap_m": g}
    return out


def e_v_table_values(cells) -> tuple[np.ndarray, dict]:
    """The e_v lookup values from the measured cells (rd76): `cells` (speeds x horizons x mu cells, e_v_speed_row's
    "cells" stacked; NaN: no sampled row in the cell, inf: a defect row). Per (speed, horizon):
      * an empty cell takes the value of the nearest filled cell below and above it (the larger of the two; one
        side's alone at the ends): no row of that speed and horizon fell there (e.g. below the least mu C5 admits);
      * monotonicity check: e_v should not increase with mu; every pair of consecutive filled cells is tested;
      * the lookup value of cell j (rows with mu in [mu_j, mu_{j+1})) is the larger of its two bracketing entries,
        max(e_j, e_{j+1}) (the knot rule of §2.3.6 item 2: where the check holds that is e_j itself); the top cell
        keeps its own;
      * then the running maximum over the horizons (non-decreasing in tau, for the next-horizon lookup).
    Returns (E, summary): E (speeds x horizons x mu cells), summary {"pairs", "violations", "max_increase_m",
    "max_increase_at" [speed, horizon, cell], "filled"}."""
    R = np.array(cells, dtype=float)
    V, T, M = R.shape
    F = R.copy()
    viol = pairs = filled = 0
    worst_inc, worst_at = 0.0, None
    for a in range(V):
        for b in range(T):
            x = R[a, b]
            have = np.flatnonzero(~np.isnan(x))
            if not len(have):
                F[a, b] = 0.0
                filled += M
                continue
            for j in range(M):
                if np.isnan(x[j]):
                    lo = have[have < j]
                    hi = have[have > j]
                    vals = ([x[lo[-1]]] if len(lo) else []) + ([x[hi[0]]] if len(hi) else [])
                    F[a, b, j] = max(vals)
                    filled += 1
            for j0, j1 in zip(have[:-1], have[1:]):
                pairs += 1
                if x[j1] > x[j0]:
                    viol += 1
                    inc = float(x[j1] - x[j0])
                    if inc > worst_inc:
                        worst_inc, worst_at = inc, [int(a), int(b), int(j0)]
    L = F.copy()
    L[:, :, :-1] = np.maximum(F[:, :, :-1], F[:, :, 1:])
    E = np.maximum.accumulate(L, axis=1)
    return E, {"pairs": pairs, "violations": viol, "max_increase_m": worst_inc, "max_increase_at": worst_at,
               "filled": filled}


_E_V_CACHE: dict = {}


def _e_v_doc(path: str) -> dict:
    """The e_v file at `path`, read once per process (as _e_int_doc); reload_e_v() forgets it. Only e_v_at /
    e_v_table_at / e_v_dt_rs read it: a missing file is an error there and nowhere else."""
    if path not in _E_V_CACHE:
        if not os.path.exists(path):
            raise FileNotFoundError(f"e_v file {path} not found: measure it with scripts/measure_e_v.py (OF38)")
        with open(path, encoding="utf-8") as f:
            _E_V_CACHE[path] = json.load(f)
    return _E_V_CACHE[path]


def reload_e_v(path: str | None = None) -> None:
    """Forget the e_v file read at `path` (default: every one), so that the next e_v_at reads it again."""
    if path is None:
        _E_V_CACHE.clear()
    else:
        _E_V_CACHE.pop(path, None)


def e_v_dt_rs(path: str | None = None) -> list[float]:
    """The replan periods dt_r (s) the e_v file holds a table for, ascending."""
    return sorted(float(k) for k in _e_v_doc(path or E_V_FILE)["tables"])


def _e_v_prepared(tab: dict) -> dict:
    """The table's arrays, computed once per table: speeds (ascending), horizons (ascending, 0 first), the mu knots
    (ascending, 0 first) and the (speed, horizon, mu cell) lookup values, non-decreasing in the horizon."""
    if "_vs" not in tab:
        tab["_vs"] = np.asarray(tab["speeds_mps"], float)
        tab["_ts"] = np.asarray(tab["taus_s"], float)
        tab["_mu"] = np.asarray(tab["mu_grid"], float)
        tab["_e"] = np.asarray(tab["e_v_m"], float)
    return tab


def e_v_table_at(dt_r: float, path: str | None = None) -> dict:
    """The file's e_v table for dt_r, selected by exact key tables[repr(dt_r)] (rd36, as e_int_table_at);
    ValueError for a dt_r without a table."""
    tabs = _e_v_doc(path or E_V_FILE)["tables"]
    key = repr(float(dt_r))
    if key not in tabs:
        raise ValueError(f"e_v has no table at dt_r = {key} s (measured: {', '.join(sorted(tabs, key=float))}): "
                         f"measure it with scripts/measure_e_v.py --dt-r {key}")
    tab = tabs[key]
    if "mu_grid" not in tab:
        raise ValueError(f"the e_v table at dt_r = {key} s has no mu grid (measured before rd76): re-measure it "
                         "with scripts/measure_e_v.py")
    return _e_v_prepared(tab)


def e_v_at(v_hat, tau: float, dt_r: float, mu: float, *, path: str | None = None, table: dict | None = None) -> float:
    """e_v (m) at plan speed v_hat, plan horizon tau and authority margin mu (OF38, rd52, rd76): the bound P4 adds to
    the lateral inflation of a C5-feasible row at box horizon tau (min(tau, the row's time to rest)). mu is the
    row's keep_domain_margin over B(tau)'s speed interval. From E_V_FILE (written by scripts/measure_e_v.py, read
    once per process, reload_e_v) or `table`; one table per dt_r = k dt, selected by exact key (ValueError for a
    dt_r without a table, or for a `table` measured at another dt_r).
      * mu: the entry of the next grid mu at or below mu (the table's "mu_grid", 0 first; the cell [mu_j, mu_j+1)).
        The stored entry is already the larger of the cell's two bracketing knots' values where the measured e_v
        increases with mu (e_v_table_values). mu < 0 or NaN: ValueError (outside the keep law's domain over the box:
        C5 rejects the row under rd76, so it has no e_v). mu = +inf (no box speed above the standstill threshold):
        the top cell.
      * tau <= 0: 0 (the root is measured; B(0) is a point).
      * Between horizons: the value at the next horizon at or above tau. The table is non-decreasing in tau (a
        running maximum), so this is conservative wherever e_v itself is non-decreasing between the horizons
        (sampled, not proven: scripts/measure_e_v.py, "lookup_form"). ValueError beyond the table's last horizon
        (the longest row time it was measured to; re-measure with a larger --tau-max).
      * Between speeds: the larger of the two bracketing samples plus half their difference (the rd24 envelope
        of e_int_at), its largest over the horizons up to the selected one (the envelope of two non-decreasing
        columns is not itself non-decreasing: this keeps e_v_at non-decreasing in tau at every speed); at a
        sample its value; above the last speed (v_cap) the value at v_cap, as e_int_at.
      * v_hat as a pair (v_lo, v_hi): the largest over [v_lo, v_hi] (the samples inside, the envelope at both
        ends), for a row whose plan speed varied over [0, tau]: the speeds it passed through.
      * +inf where the table holds a defect (lateral_step raised on a sampled row the domain test admits, summary
        "defect_rows"): the row is kept, so no finite bound is claimed there."""
    if table is not None:
        if "mu_grid" not in table:
            raise ValueError("the e_v table has no mu grid (measured before rd76): re-measure it with "
                             "scripts/measure_e_v.py")
        tab = _e_v_prepared(table)
        if float(dt_r) != float(tab["dt_r_s"]):
            raise ValueError(f"the e_v table was measured at dt_r = {tab['dt_r_s']!r} s, not {float(dt_r)!r} s "
                             "(scripts/measure_e_v.py --dt-r)")
    else:
        tab = e_v_table_at(dt_r, path)
    m = float(mu)
    if not m >= 0.0:
        raise ValueError(f"mu = {m!r} < 0: the row is outside the keep law's domain over its box "
                         "(keep_domain_margin, rd76): C5 rejects it, and e_v has no entry")
    t = float(tau)
    if not t > 0.0:
        return 0.0
    ts, vs, mg, E = tab["_ts"], tab["_vs"], tab["_mu"], tab["_e"]
    if t > float(ts[-1]):
        raise ValueError(f"e_v was measured to tau = {float(ts[-1])!r} s, not {t!r} s "
                         "(scripts/measure_e_v.py --tau-max)")
    j = max(int(np.searchsorted(mg, m, side="right")) - 1, 0)
    c = int(np.searchsorted(ts, t, side="left"))
    col = E[:, c, j]
    cols = E[:, :c + 1, j]

    def at(x: float) -> float:
        x = min(abs(float(x)), float(vs[-1]))
        i = int(np.searchsorted(vs, x))
        if vs[i] == x:
            return float(col[i])
        a, b = cols[i - 1], cols[i]
        with np.errstate(invalid="ignore"):   # two inf samples (defect cells) are inf, not inf - inf
            e = np.where(a == b, a, np.maximum(a, b) + 0.5 * np.abs(b - a))
        return float(np.max(e))

    if isinstance(v_hat, (tuple, list)):
        lo, hi = sorted((min(abs(float(v_hat[0])), float(vs[-1])), min(abs(float(v_hat[1])), float(vs[-1]))))
        best = max(at(lo), at(hi))
        inside = (vs > lo) & (vs < hi)
        if inside.any():
            best = max(best, float(np.max(col[inside])))
        return best
    return at(v_hat)


__all__ += ["E_V_FILE", "keep_lane_state", "keep_limits", "keep_input", "keep_rollouts", "equal_distance_gap",
            "c5_curvature", "centred_corners", "equal_distance_profile", "keep_domain_margin", "e_v_speed_row",
            "e_v_table_values", "E_V_SHARE_N", "E_V_TARGET_ITERS", "e_v_at", "e_v_table_at", "e_v_dt_rs",
            "reload_e_v"]
