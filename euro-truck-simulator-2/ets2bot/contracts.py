"""ets2bot boundary types and protocols: docs/architecture.md §3, verbatim (package P0).

Every type that crosses a package boundary lives here. Signatures are normative (§3 preamble).
Implementations live in the owning package's module (§7) and may add private helpers only.

How the §3 listings map onto this module:
  * dataclasses, Literals and `typing.Protocol`s in §3 are reproduced as written;
  * SPEC-FIX (S1): a §3 class whose body is only `...` and whose implementation lives in another
    package's module (AllowedArea, LaneFrame, LatPlan, SpeedLimits, WorldEstimator, OccupancyForecast,
    Searcher, AreaSearcher, Drive, SignalUnobserved, Body, StateEstimator, MissionMachine, TripPlanner,
    Knowledge, EventLog) is declared here as a
    `runtime_checkable` Protocol with the same member signatures. The implementation module defines
    the concrete class with the same name;
  * SPEC-FIX (S2): a §3 module-level function (geometry_from_telemetry, step, ... lane_plan,
    rules_for) is kept here as a signature stub that raises NotImplementedError naming the owning
    module, so implementations and tests can compare `inspect.signature` against it;
  * SPEC-FIX (S3): every Protocol is `runtime_checkable` (§7 P0 row: structural checks with
    `typing.runtime_checkable`). §3.1 imports `Protocol` and `math` (§3.4's `vt_end: float = math.inf`);
    `Final`, `Mapping` and `TypedDict`, which §3.7 and §3.9 use, are imported as well.

Provenance (U1, §4; §3.5 "Single home for legal literals"): the only numeric literals in this module are
  * the `R79Limits` defaults (category L, §4.1 R79 rows, clause text quoted at the class);
  * the `LegalLimits` defaults (category L, every non-R79 §4.1 L row, clause text quoted per field);
  * the category-P named constants KMH_PER_MPS, KG_PER_T, G_STANDARD, ALPHA_95 (each with its definition);
  * `STATE_DIM` (P: count of the §3.2 state row definition);
  * `LaneRef.exit_rank = -1` (P: "not applicable" sentinel, §3.4);
  * `LaneRef.branch = 0` (P: first index of the §3.4 branch ordering; the only one when there is one path);
  * the 0.0 offset of u_0 in `SteerLevels.levels` (P: u_0 is the reference level itself, §3.3);
  * `BridgeLike.press(duration=0.12)` (mirror of `shm.Bridge.press`; the 0.12 s default has no provenance
    and is never used: new code calls press only as Body's pulse, press(name, T_frame,max), §3.1, §3.7).
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, Literal, Callable, Sequence, runtime_checkable  # noqa: F401
from typing import Final, Iterable, Mapping, TypedDict
from dataclasses import KW_ONLY, dataclass, field
import math
import numpy as np

if TYPE_CHECKING:                                     # string annotations only; never imported at runtime
    from ets2bot import ident
    from ets2bot.routing import TimeGraph                 # §3.4 time_graph's return (routing's own class)


# Category P (§4): definitions and conventions, not measurements.
# (§3.5 block; code uses the name, never the bare number.)
KMH_PER_MPS: float = 3.6          # P: km/h per m/s: 1 m/s = 3600 s/h / 1000 m/km = 3.6 km/h
KG_PER_T: float = 1000.0          # P: kg per tonne (SI: 1 t = 10^3 kg)
G_STANDARD: float = 9.80665       # P: standard acceleration of gravity g_n, m/s² (3rd CGPM 1901; exact by definition)
ALPHA_95: float = 0.05            # P: two-sided significance level of every "95 %" prediction band (§4.1)


def _elsewhere(owner: str, section: str) -> NotImplementedError:
    return NotImplementedError(f"ets2bot.contracts holds the §{section} signature only; "
                               f"the implementation is {owner}")


# =====================================================================================================
# §3.1 I/O and clock
# =====================================================================================================

@runtime_checkable                                    # SPEC-FIX (S3)
class Clock(Protocol):
    def now(self) -> float: ...                       # s, monotonic
    def sleep_until(self, t: float) -> None: ...


@runtime_checkable                                    # SPEC-FIX (S3)
class BridgeLike(Protocol):                           # shm.Bridge, sim.SimBridge
    enabled: bool
    axes_enabled: bool
    def read(self): ...                               # Telemetry-like (shm.Telemetry fields)
    def alive(self, t=None) -> bool: ...
    def new_events(self, t=None) -> list[tuple[str, dict[str, str]]]: ...
    #   gameplay event ids (§2.6.1): those of plugin/sdk/include/common/scssdk_telemetry_common_gameplay_events.h,
    #   e.g. "job.delivered", "job.cancelled", "player.fined" (attrs "fine.offence", "fine.amount"),
    #   "player.tollgate.paid" ("pay.amount"), "player.use.ferry" / "player.use.train" ("source.*",
    #   "target.*", "pay.amount"); every id the game sends is forwarded (OF5, OF11)
    def configs(self, t=None) -> dict[str, dict[str, str]]: ...
    def set_axes(self, steering: float | None = None, throttle: float | None = None,
                 brake: float | None = None, clutch: float | None = None) -> None: ...
    def press(self, name: str, duration: float = 0.12) -> None: ...   # shm.Bridge: button down now, released
    #   at the first pump() at least `duration` later. New code calls it only as Body's pulse,
    #   press(name, T_frame,max) (§3.7); the 0.12 s default has no provenance and is never used.
    #   Other inputs: hold(name, True) ... observe the effect ... hold(name, False)
    def hold(self, name: str, on: bool = True) -> None: ...
    def pump(self) -> None: ...
    def release_all(self) -> None: ...
    # decision: read-only accessors (P0 adds them to shm.Bridge, the simulator adds them to SimBridge)
    def published_seq(self) -> int: ...   # seq of the last control block pump() published (even, increasing)
    def applied_seq(self) -> int: ...     # Control.last_seq_applied: the seq of the block the plugin applied in
    #                                       its latest frame (written by the plugin in the control block)
    def frame_counter(self) -> int: ...   # telemetry `frame` (frame_end count), a seqlock-consistent read of
    #                                       that field only: cheap enough for the E11 frame poller (§3.7)


@runtime_checkable                                    # SPEC-FIX (S3)
class TrafficLike(Protocol):                          # ets2la_mem.ETS2LA, sim.SimTraffic
    def traffic(self): ...                            # list[ets2la_mem.Vehicle] | None
    def parked(self): ...
    def semaphores(self): ...
    def route(self): ...


@dataclass
class OcrLine:                                        # = screen.OcrLine fields
    text: str; x: int; y: int; w: int; h: int


@runtime_checkable                                    # SPEC-FIX (S3)
class ScreenLike(Protocol):                           # mission/screens.RealScreen, FakeScreen
    def window_exists(self) -> bool: ...
    def focused(self) -> bool: ...
    def read(self) -> list[OcrLine]: ...              # raises NotFocused like ui.read
    def click(self, x: float, y: float) -> None: ...
    def key(self, name: str) -> None: ...             # focus-guarded (winput.NotFocused)
    def launch(self) -> None: ...


# =====================================================================================================
# §3.2 Plant and geometry (rig.py)
# =====================================================================================================

@dataclass(frozen=True)
class RigGeometry:
    L: float                       # tractor wheelbase (m)                       §4.1 "L, a, L2" (M)
    a: float                       # hitch behind rear axle (m, negative = ahead) §4.1 "L, a, L2" (M)
    L2: float | None               # kingpin -> trailer axle (m); None = no trailer  §4.1 (M)
    w: float                       # rig body width bound (m): max(2*TractorBox.half_width_body, trailer width) (§2.3.2)
    #                                §4.1 "w (body width)" (M/L: E7 boxes, else LegalLimits.w_body*)
    mirror_half: float             # m: outer half-width of the tractor (TractorBox.half_width, mirrors included) over
    #                                [mirror_rear, mirror_front]; w/2 without a box. C2 and C1 at the paved edge use it (§2.3.2)
    #                                §4.1 "tractor outer half-width (mirrors)" (M)
    track_half: float              # m: max |x| of the tractor wheel centres (telemetry wheel_pos). The tyre edge lies
    #                                outside it by half a tyre width, which telemetry does not give; the wheel centre
    #                                touches later than the edge, so it is the conservative stand-in for C7's upper bound
    #                                (M: telemetry wheel_pos; §4.1 has no row for it yet)
    tractor_front: float           # m ahead of the rear axle: E7 tractor box front, else the legal front (no box: sim only)
    #                                §4.1 "tractor front" (M: E7 box; L/R without one: LegalLimits.len_articulated)
    tractor_rear: float            # m behind the rear axle: E7 tractor box, else rear tyre edge (M, lower bound)
    #                                §4.1 "tractor rear overhang" (D / M), §2.3.2 R1, OF19
    trailer_front: float           # m ahead of the kingpin                      §4.1 (L/R: LegalLimits.kingpin_front_swing)
    trailer_rear: float            # m behind the kingpin                        §4.1 (L/R: LegalLimits.kingpin_to_rear)
    theta_max: float               # jackknife bound (rad), from geometry        §4.1 "θ_max" (R)
    provenance: dict[str, str]     # field -> "telemetry:wheel_pos" | "law:96/53/EC I.1.6" | ...
    mirror_rear: float | None = None   # m ahead of the rear axle: start of the mirrors' fore-aft extent (TractorBox,
    #                                §2.3.2; rig C 3.7581). None (no box): the outer outline equals the body outline
    #                                (M: E7 box, rig_dims.json `mirror_extent`)
    mirror_front: float | None = None  # m ahead of the rear axle: end of that extent (rig C 4.7209). Last fields, with
    #                                defaults, so no existing constructor changes (decision)
    tractor_ref: float | None = None   # m ahead of the rear axle: the truck placement (telemetry wheel_pos), the mark
    #                                reference offset (rd47; 2.00 m on the sim's rig). None: not measured
    trailer_ref: float | None = None   # m ahead of the kingpin: the trailer placement (the trailer's hook_position;
    #                                rd47). None: no trailer, or not measured



def geometry_from_telemetry(t, cfg: dict[str, dict[str, str]], dims: dict | None = None) -> RigGeometry:
    raise _elsewhere("ets2bot.rig.geometry_from_telemetry", "3.2")      # SPEC-FIX (S2)


# ident (E7): data/ident/rig_dims.json, tractor boxes per (truck id, chassis), trailer boxes per trailer id
@dataclass(frozen=True)
class TractorBox:
    front: float; rear: float; half_width: float   # m about the rear axle centre; half_width includes the mirrors
    #                                                (M: measured by E7 from the game's chassis/cabin models)
    half_width_body: float                          # m: the same box without the mirror pieces
    #                                                (M: E7, as above)
    source: str                                     # archive path of the chassis/cabin models
    mirror_rear: float | None = None                # m ahead of the rear axle: the union of the mirror pieces' z-ranges
    mirror_front: float | None = None               #   (rig_dims.json `mirror_extent`); None: no mirror piece in the model


def load_tractor_box(truck_id: str, chassis: str, path: str | None = None) -> TractorBox | None:
    # ident.load_tractor_box: None until E7 has an accepted box for this truck (acceptance: §2.3.2); the runner
    # passes dims = {"tractor_front": box.front, "tractor_rear": box.rear, "tractor_w": 2*box.half_width_body,
    # "mirror_half": box.half_width, "mirror_rear": box.mirror_rear, "mirror_front": box.mirror_front} to
    # geometry_from_telemetry; §6.4 step 0 requires it to be non-None
    raise _elsewhere("ets2bot.ident.load_tractor_box", "3.2")           # SPEC-FIX (S2)


# e_int (§2.3.6 "Delay and drift"; rd24, rd31, rd36; P1; decision, rd42). `dt` is the step the caller
# integrates its plan rows with: dt_r in road mode (= k·dt, as ReplanTiming.dt_r() forms it), the plan step dt in area
# mode (the k = 1 table). It is matched by exact key (ValueError for a step without a table) and is required: an
# omitted step would silently select the file's top-level table.
def e_int_at(v: float, dt: float, *, path: str | None = None, table: dict | None = None) -> float:
    raise _elsewhere("ets2bot.rig.e_int_at", "3.2")                     # SPEC-FIX (S2)


def e_int_dt_rs(path: str | None = None) -> list[float]:      # the steps the file holds a table for, ascending
    raise _elsewhere("ets2bot.rig.e_int_dt_rs", "3.2")                  # SPEC-FIX (S2)


def e_int_table_at(dt: float | None, path: str | None = None) -> dict:
    # dt None: the file's top-level table (dt_r = 2·dt), for offline tools and tests only, never on the live path
    raise _elsewhere("ets2bot.rig.e_int_table_at", "3.2")               # SPEC-FIX (S2)


def reload_e_int() -> None:       # the file is read once per process (P1); this drops the cached copy, e.g. after re-measuring
    raise _elsewhere("ets2bot.rig.reload_e_int", "3.2")                 # SPEC-FIX (S2)


# state rows: [x, z, psi1, theta, delta, v, g, u_t, u_b]
#   (x, z) = rear-axle centre; g = gear direction -1/0/+1; u_t, u_b = effective throttle / brake after
#   the identified pure delay and first-order lag (§2.3.1 decision L2)
# STATE_DIM provenance (P): the number of components in the state row definition above (§3.2, U9).
STATE_DIM = 9
_STATE_ROW = ("x", "z", "psi1", "theta", "delta", "v", "g", "u_t", "u_b")
assert len(_STATE_ROW) == STATE_DIM


def step(X: np.ndarray, u_s: np.ndarray, lon: np.ndarray, dt: float, geom: RigGeometry,
         steer: "ident.SteeringModel", longi: "ident.LongitudinalModel",
         mass_kg: float, grade: np.ndarray | float, *,
         levels: "ActionSet | Sequence[LonLevel] | None" = None, r79: "R79Limits | None" = None) -> np.ndarray:
    # levels: the table lon indexes (or lon holds LonLevel objects). r79: the a_ref source (default R79Limits()); a
    # normal brake level (LonLevel.normal, brake > 0) in forward travel commands min(pedal, actions.normal_brake(...))
    # at the row's speed and brake-lag state (§2.3.3, rd20)
    """Vectorised RK4 over rows; u_s in {-1,0,1}.
    lon: (N, 2) indices into the ActionSet table: column 0 = the level whose throttle command leaves
      its pure delay in this step, column 1 = the level whose brake / parking-brake command does
      (the caller keeps the per-node command pipe, §2.3.1 L2; with n_c = 0 the column is the
      current choice). The lag states u_t, u_b follow their commands with longi's tau.
    Yaw: psi1' = steer.yaw_rate(v, delta) = v tan(delta) / steer.L_eff(|v|) (E3, current-rig
      selection of §2.3.1 L1). Trailer row: geometric geom.L2, geom.a (L1b).
    Validity is not checked here: C5 uses steer.a_y_valid_at(v) in the search."""
    raise _elsewhere("ets2bot.rig.step", "3.2")                         # SPEC-FIX (S2)


def footprint_points(X: np.ndarray, geom: RigGeometry, spacing: float,
                     outline: Literal["body", "outer"] = "body") -> np.ndarray:  # (N, P, 2); outer: mirrors over [mirror_rear, mirror_front] (§2.3.2)
    raise _elsewhere("ets2bot.rig.footprint_points", "3.2")             # SPEC-FIX (S2)


def steady_offtracking(delta: float, geom: RigGeometry) -> float:
    raise _elsewhere("ets2bot.rig.steady_offtracking", "3.2")           # SPEC-FIX (S2)


# =====================================================================================================
# §3.3 Actions (actions.py)
# =====================================================================================================

@dataclass(frozen=True)
class LonLevel:
    name: str                       # "FULL" | "COAST" | "B1".. | "FULL_BRAKE" | "PARK_HOLD" | reverse levels
    throttle: float                 # §4.1 "longitudinal levels" (I/R)
    brake: float                    # §4.1 "longitudinal levels" (I/R)
    parking_brake: bool
    normal: bool                    # identified decel <= b_n = min(b_max, R79Limits.a_rear)  (§2.3.3)


@dataclass(frozen=True)
class SteerLevels:                  # §2.3.3; the levels depend on δ, so they are evaluated per row
    u_lim: float                    # input bound at this v (C5): 1, lowered where E1's median rule fails (§2.3.1 L4)
    u_cov: float                    # E1 coverage (median rule): a step above it is flagged `extrapolated`
    u_d: float                      # h95(v)/k(v): finest distinguishable change
    u_J: float | None               # j_R79*L_eff/(v**2*k), only with an r79 intent

    def levels(self, delta: np.ndarray, k: float, c: float) -> np.ndarray:
        # (rows, 7), NaN-padded: u_0 = -c*delta/k, +-u_lim, u_0 +- u_J, u_0 +- u_d; clipped to +-u_lim;
        # in that order, a level within u_d of an earlier one is NaN
        # SPEC-FIX (S6): §3.3 shows the body as "..."; this is the rule stated in the two lines above.
        #   Column order: u_0, +u_lim, -u_lim, u_0+u_J, u_0-u_J, u_0+u_d, u_0-u_d (u_J None -> NaN).
        #   u_cov does not enter the levels; a level above it is flagged `extrapolated` by the caller.
        #   "within u_d" is strict (< u_d): u_0 +- u_d lie exactly u_d from u_0 and are meant to survive.
        #   To keep that exact in floating point, the distance between two unclipped u_0-relative levels
        #   is taken from their offsets (|o_j - o_i|), not from the rounded sums; all other distances are
        #   |level_j - level_i|. "Earlier one" = an earlier column that is not NaN.
        d = np.atleast_1d(np.asarray(delta, dtype=float))
        u0 = -c * d / k
        uJ = np.nan if self.u_J is None else self.u_J
        off = np.array([0.0, np.nan, np.nan, uJ, -uJ, self.u_d, -self.u_d])   # NaN: not u_0-relative
        raw = u0[:, None] + np.where(np.isnan(off), 0.0, off)[None, :]
        raw[:, 1], raw[:, 2] = self.u_lim, -self.u_lim
        if self.u_J is None:
            raw[:, 3:5] = np.nan
        lv = np.clip(raw, -self.u_lim, self.u_lim)
        rel = ~np.isnan(off)[None, :] & (lv == raw)                           # u_0-relative, not clipped
        out = lv.copy()
        for j in range(1, lv.shape[1]):
            for i in range(j):
                dist = np.where(rel[:, i] & rel[:, j], abs(off[j] - off[i]), np.abs(lv[:, j] - lv[:, i]))
                out[:, j] = np.where(~np.isnan(out[:, i]) & (dist < self.u_d), np.nan, out[:, j])
        return out


@dataclass(frozen=True)
class ActionSet:
    steer: SteerLevels              # §2.3.3 steering levels (I/R): u_lim, u_cov, u_d, u_J
    lon: tuple[LonLevel, ...]       # §4.1 "longitudinal levels" (I/R)
    dt: float                       # executor tick = max(T_loop, t_d)
    dt_r: float                     # search decision step = replan period (§2.3.6)

    @property
    def branching(self) -> int:     # len(lon); x2 while a lane-change start is open
        # SPEC-FIX (S4): §3.3 shows the body as "...". ActionSet holds no intent state, so this returns
        # len(lon); the search doubles it while a lane-change start is open (§2.3.6).
        return len(self.lon)


def decision_step(t_loop: float, t_delay: float) -> float:
    raise _elsewhere("ets2bot.actions.decision_step", "3.3")            # SPEC-FIX (S2)


def longitudinal_levels(v: float, mass_kg: float, grade: float, gear_dir: int,
                        longi: "ident.LongitudinalModel", b_n: float) -> tuple[LonLevel, ...]:
    # contains B_n (brake input with identified decel == b_n); levels with decel > b_n get normal=False
    raise _elsewhere("ets2bot.actions.longitudinal_levels", "3.3")      # SPEC-FIX (S2)


def normal_decel(v: float, mass_kg: float, grade: float, longi: "ident.LongitudinalModel",
                 r79: "R79Limits") -> float:   # b_n = min(longi.b_max(v, m, grade), r79.a_rear)  (§2.3.3)
    raise _elsewhere("ets2bot.actions.normal_decel", "3.3")             # SPEC-FIX (S2)


def lane_change_time(W: float, a_lat_move: float, jerk_max: float) -> float:   # T_lc
    # R79-class roads: (W, r79.a_lat_move, min(r79.jerk_avg, j_avail(v, r79.a_lat_move, kappa, steer)));
    # other roads: (W, a_y_valid(v), j_avail(v, a_y_valid(v), kappa, steer))  (§2.3.3, §2.3.6)
    raise _elsewhere("ets2bot.actions.lane_change_time", "3.3")         # SPEC-FIX (S2)


def time_to_offset(d: float, a_lat_move: float, jerk_max: float) -> float:   # t_touch: the same profile reaches offset d (d < W/2)
    raise _elsewhere("ets2bot.actions.time_to_offset", "3.3")           # SPEC-FIX (S2)


def min_shift_length(W: float, R_min: float) -> float:   # X_min = sqrt(W*(4*R_min - W)), two-arc one-lane shift (§2.4.4)
    raise _elsewhere("ets2bot.actions.min_shift_length", "3.3")         # SPEC-FIX (S2)


def steer_levels(v: float, steer: "ident.SteeringModel", r79_intent: bool, r79: "R79Limits") -> SteerLevels:
    raise _elsewhere("ets2bot.actions.steer_levels", "3.3")             # SPEC-FIX (S2)


def j_avail(v: float, a: float, kappa: float, steer: "ident.SteeringModel", *, u_lim: float | None = None) -> float:
    # max(0, v**2*(k*u_lim - |c|*(|delta_ss(kappa)| + atan(L_eff*|a|/v**2)))/L_eff): the jerk the input range guarantees
    # both ways (§2.3.3); u_lim defaults to u_lim_at(v, steer)
    raise _elsewhere("ets2bot.actions.j_avail", "3.3")                  # SPEC-FIX (S2)


def lateral_profile(d0: float, dd0: float, ddd0: float, d_T: float, a_lim: float, j_lim: float) -> "LatProfile":
    # time-optimal jerk-limited transfer to (d_T, 0, 0), closed form (§2.3.6); LatProfile.T, .jerk(t), .state(t)
    raise _elsewhere("ets2bot.actions.lateral_profile", "3.3")          # SPEC-FIX (S2)


@runtime_checkable                                    # SPEC-FIX (S1): implemented by actions.LatProfile
class LatProfile(Protocol):         # result of lateral_profile (§2.3.6 item 1)
    d0: float; dd0: float; ddd0: float          # start state (d, d', d'') in the lane frame
    d_T: float; a_lim: float; j_lim: float
    T: float                                    # profile time (s)
    segments: tuple[tuple[float, float], ...]   # <= 6 (duration, jerk) pairs from t = 0

    def jerk(self, t): ...          # piecewise-constant jerk; 0 for t >= T; accepts arrays
    def state(self, t): ...         # (d, d', d''); (d_T, 0, 0) for t >= T; accepts arrays


def lock_accel(v: float, steer: "ident.SteeringModel") -> float:
    # v**2/R_min(v), R_min = L_eff(v)/tan(max_delta): the lock's cap on a profile's acceleration; inf without max_delta
    raise _elsewhere("ets2bot.actions.lock_accel", "3.3")               # SPEC-FIX (S2)


def u_cov_at(v: float, steer: "ident.SteeringModel") -> float:
    # u_cov(v), E1 coverage by the median rule (SteeringModel.u_valid_at); flags `extrapolated`; 0 without coverage
    raise _elsewhere("ets2bot.actions.u_cov_at", "3.3")                 # SPEC-FIX (S2)


def h1_at(v: float, steer: "ident.SteeringModel") -> float:
    # |u| slope of the E1 delta-rate half-band (rad/s per unit |u|) for e_drift: SteeringModel.h1_at(v), which in a band
    # without its own h1 is k(v)*max published h1/k, the largest observed ratio (§2.3.1 L4)
    raise _elsewhere("ets2bot.actions.h1_at", "3.3")                    # SPEC-FIX (S2)


def n_lat(x: tuple[float, float, float], d_T: float, a_lim: float, j_lim: float, dt_r: float,
          n_max: int) -> int | None:
    # N_lat(x): steps of the construction (lateral_step with one LatPlan, rd33) to the target in the linear chain
    # (0 at the target); None beyond n_max
    # n_max = n_lat_ub(...) (rd25): reaching it without the target is the defect guard:defect, not a verdict
    raise _elsewhere("ets2bot.actions.n_lat", "3.3")                    # SPEC-FIX (S2)


def n_lat_ub(x: tuple[float, float, float], d_T: float, a_lim: float, j_lim: float, dt_r: float) -> int:
    # proven upper bound on the construction's steps to the target in the linear chain at constant speed (§2.3.6
    # item 4 "Computation guards are proofs", rd25, rd33): 0 at the target, 3 in the three-step set, else K + 3m.
    # K = the least k with k*dt_r >= T(p): the mean jerk keeps d'' exact at the step ends, so d'' = 0 after K steps.
    # The residual (e_K, v_K, 0) = the signed sum of the per-switch terms dj*s*(h - s)/2 in d' and
    # dj*s*(h - s)*(2h - s)/6 in d, plus the rounding term (rd33). m = the least block length of the stretched
    # three-step at H = m*dt_r that is feasible at all 8 corners of the residual box (linear in the state at
    # fixed H). ValueError off the target when a_lim = 0 or j_lim = 0 (no finite bound).
    # Replaces ceil(T_lat/dt_r) + 4
    raise _elsewhere("ets2bot.actions.n_lat_ub", "3.3")                 # SPEC-FIX (S2)


def centred_margin(v: float, steer: "ident.SteeringModel", dt_r: float, geom: "RigGeometry") -> float:
    # e_C(v) = j_r*dt_r**3/6 + l_max*j_r*dt_r**2/(2*v), the tube's inflation for a start in C (§2.3.6 item 2)
    raise _elsewhere("ets2bot.actions.centred_margin", "3.3")           # SPEC-FIX (S2)


def lateral_step(x: tuple[float, float, float], d_T: float, a_lim: float, j_lim: float, dt_r: float, *,
                 plan: "LatPlan | None" = None) -> float:
    # plan=None: re-plan every step (the jerk below), not covered by n_lat_ub. With a plan: the rd25 construction,
    # updating the LatPlan in place (rd33)
    # the step's chain jerk (§2.3.6 item 1): j_0 of the three-step transfer when it respects |j| <= j_lim and
    # |d''| <= a_lim at the step ends, else the profile's mean jerk over dt_r. x = (d, v*sin(psi_e), lane_accel(...))
    # (rd21); callers pass j_lim = lateral_j_lim(...) (rd17, rd21)
    raise _elsewhere("ets2bot.actions.lateral_step", "3.3")             # SPEC-FIX (S2)


@runtime_checkable                                    # SPEC-FIX (S1): implemented by actions.LatPlan
class LatPlan(Protocol):                      # the rd25 construction's state (rd33); LatPlan() takes no arguments
    # One per rollout: passed to every lateral_step of that rollout, and copied when a search node branches.
    # Holds the key (d_T, dt_r) and the limits A, J it was planned with; p, the LatProfile of the last re-plan,
    # and k, the steps since then; the phase: main (follow p at the per-step mean jerk), clean (stretched
    # three-step of the residual), three, or done; K, the residual box (E_d, E_v, E_a), m_ub and n_ub = K + 3*m_ub;
    # and for clean: m, js = (j0, j1, j2) and end.
    # Moves: the three-step jump when k + 3 <= end; a fresh plan replaces the current one when
    # k + n_lat_ub(x) <= end, so the guaranteed end never rises. Forced re-plans, on the exact plant only: d_T or
    # dt_r changed; a_lim fell below A; a plan jerk exceeds j_lim beyond rounding; the state at the profile's end
    # is outside the residual box
    # (No members in §3.3, so the structural check accepts any object. A rollout's LatPlan is made by
    # actions.LatPlan(); a Protocol cannot be instantiated.)
    ...


def steer_input(j: float, delta: float, v: float, kappa: float, dt_r: float, steer: "ident.SteeringModel",
                u_lim: float, *, psi_e: float, d: float, a: float, a1: float | None = None,
                v_stand: float = 0.0, v1: float | None = None, kappa1: float | None = None) -> float:
    # u reaching the step's target wheel angle through the exact solution of delta' = -k u - c delta; clipped to +-u_lim.
    # The target delta_1 inverts lane_accel at the step end (rd21, §2.3.6 item 1):
    #   tan(delta_1) = L_eff(v1)*((d''_1 - a1*sin(psi_e1))/cos(psi_e1) + v1**2*kappa1*cos(psi_e1)/(1 - kappa1*d_1))/v1**2
    # with d'' = lane_accel(v, a, psi_e, d, delta, kappa) at the step start and the chain step d''_1 = d'' + j*dt_r,
    # d'_1 = v*sin(psi_e) + (d'' + d''_1)*dt_r/2, d_1 = d + v*sin(psi_e)*dt_r + d''*dt_r**2/2 + j*dt_r**3/6,
    # sin(psi_e1) = d'_1/v1. v1, a1: step-end speed and acceleration under the step's longitudinal action (None: v, a);
    # kappa1 the curvature there (None: kappa). psi_e, d (offset from the lane centreline) and a (v' at the step start)
    # are required: leaving them out was the rd21 defect.
    # At |v| = 0 or below v_stand (the E5 standstill threshold): full rate towards delta_ss = atan(L_eff*kappa), then
    # u_0 (rd17). `recover` is withdrawn
    # (v_stand default 0.0 as in §3.3, P: no threshold below |v| = 0 until E5 supplies it)
    raise _elsewhere("ets2bot.actions.steer_input", "3.3")              # SPEC-FIX (S2)


def lane_accel(v: float, a: float, psi_e: float, d: float, delta: float, kappa: float,
               steer: "ident.SteeringModel") -> float:
    # d'' = a*sin(psi_e) + v*cos(psi_e)*(v*tan(delta)/L_eff(v) - kappa*v*cos(psi_e)/(1 - kappa*d)): the exact lane-frame
    # lateral acceleration of the reference point (tractor rear axle), a = v' (§2.3.6 item 1, rd21). The chain state is
    # (d, v*sin(psi_e), lane_accel(...)); the rd17 form v**2*(tan(delta)/L_eff - kappa) is its psi_e -> 0, a = 0 limit
    raise _elsewhere("ets2bot.actions.lane_accel", "3.3")               # SPEC-FIX (S2)


def delta_lim(v: float, steer: "ident.SteeringModel") -> float:
    # min(delta_max, atan(L_eff*a_y_valid/v**2)): the tightest admissible wheel angle; delta_max at standstill (§2.3.5)
    raise _elsewhere("ets2bot.actions.delta_lim", "3.3")                # SPEC-FIX (S2)


def drift_jerk(v: float, v1: float, a: float, a1: float, psi_e: float, d: float, delta: float, kappa: float,
               kappa1: float, dt_r: float, steer: "ident.SteeringModel") -> float:
    # j_v = (d''_1,hold - d'')/dt_r, the chain jerk of the step with delta held (§2.3.6 item 1, rd21): d''_1,hold is
    # lane_accel at the step end with delta, v1, a1, kappa1 and that step's own psi_e1, d_1 (the steer_input chain step
    # with d''_1 = d''_1,hold; linear in it apart from the cos(psi_e1) factors). steer_input(j_v, ...) returns
    # delta_1 = delta. At psi_e = 0 with L_eff and kappa constant: ((v1/v)**2 - 1)*d''/dt_r (P1's step-mean form).
    # Signed v. At v = 0 with no step-end speed: 0 (standstill rule)
    raise _elsewhere("ets2bot.actions.drift_jerk", "3.3")               # SPEC-FIX (S2)


def lateral_j_lim(j_av1: float, v: float, v1: float, a: float, a1: float, psi_e: float, d: float, delta: float,
                  kappa: float, kappa1: float, dt_r: float, steer: "ident.SteeringModel") -> float:
    # max(0, cos(psi_e1)*j_av1 - |drift_jerk(...)|), j_av1 = j_avail at the step-end speed v1 (rd21): the symmetric jerk
    # bound callers pass to lateral_step; at 0 the caller passes j = j_v to steer_input, holding delta (rd20)
    raise _elsewhere("ets2bot.actions.lateral_j_lim", "3.3")            # SPEC-FIX (S2)


def normal_brake(v, u_b, mass_kg: float, grade, longi: "ident.LongitudinalModel", r79: "R79Limits",
                 dt: float):
    # the brake command for one step of length dt keeping the deceleration <= b_n(v) = min(b_max(v), a_ref) over the
    # whole step, brake lag included; forward travel; vectorised over v, u_b (effective brake) and grade; closed form
    # from longi.params_for(mass_kg); rounded down to the pedal grid; with a brake delay, the command that leaves the
    # delay in this step (§2.3.3, rd20)
    raise _elsewhere("ets2bot.actions.normal_brake", "3.3")             # SPEC-FIX (S2)


def recovery_turn(e: float, psi_e: float, R_min: float) -> int:   # withdrawn (rd17): no caller
    # +1 left / -1 right / 0: the first arc of the shortest forward path (radius >= R_min) to the target line,
    # Dubins to a line, from offset e = d - d_T and heading error psi_e: the direction only. e_allow, s_in and D_rec
    # come from the recovery reference R, the exact rate-limited rollout (§2.3.5, §2.3.6 item 4; decision)
    raise _elsewhere("ets2bot.actions.recovery_turn", "3.3")            # SPEC-FIX (S2)


def centred(x: tuple[float, float, float], d_T: float, v: float, steer: "ident.SteeringModel", dt_r: float) -> bool:
    # x in C(v): the box of one decision step at j_r = v**2*k*u_d/L_eff (§2.3.6 item 1)
    raise _elsewhere("ets2bot.actions.centred", "3.3")                  # SPEC-FIX (S2)


def u_lim_at(v: float, steer: "ident.SteeringModel", online: "ident.OnlineE1 | None" = None) -> float:
    # min(steer.u_lim_at(v), online.u_lim_at(v)); 1 while ident publishes no u_lim_at (§2.3.1 L4)
    raise _elsewhere("ets2bot.actions.u_lim_at", "3.3")                 # SPEC-FIX (S2)


# =====================================================================================================
# §3.4 Map, lanes, route (lanegraph.py, speedlimits.py, routing.py, lanedp.py)
# =====================================================================================================

@dataclass(frozen=True)
class LaneRef:
    kind: Literal["road", "prefab"]
    item: int                       # road uid / prefab uid
    lane: int                       # road lane index (0 = divider) within direction `forward` / prefab entry rank
    _: KW_ONLY                      # every field after `lane` is keyword-only (decision): a positional call
    #                                 such as LaneRef("prefab", 7, 1, 2, 3) raises instead of mis-assigning fields
    exit_rank: int = -1             # prefab: rank in the exit node's outputLanes
    #                                 (-1 provenance P: "not applicable" sentinel; ranks are >= 0)
    branch: int = 0                 # prefab: index of this path among the nav-curve paths with the same
    #                                 (item, lane, exit_rank), ordered lexicographically by their navCurve index
    #                                 sequence (D); 0 when there is one path, and on roads (§3.4 note)
    #                                 (0 provenance P: the first index of that ordering)
    forward: bool | None = None     # road: True = travel from the item's start node to its end node, False = the
    #                                 reverse; required on every road ref, one-way roads included. Prefab: None.
    #                                 Last field, so adding it moved no existing field
    #                                 (not checked here: lanegraph raises on a road ref without it, §3.4 note)


@dataclass
class LaneSpan:
    ref: LaneRef
    s0: float                       # route arclength at span start (m): the chained centreline arclength of the spans
    #                                 before it, not the DP's s (item lengths); lanedp.dp_s / out_s convert (rd75)
    centre: np.ndarray              # (M, 2) world
    width: np.ndarray               # (M,) m          §4.1 "W (lane width)" (D)
    heading: np.ndarray             # (M,) rad
    v_prior: np.ndarray             # (M,) m/s limit ahead by the §2.4.3 source order (record, map data, prior); name kept
    #                                 §4.1 "limit ahead" (M/D)
    neighbours: dict[str, LaneRef | None]   # "left"/"right" same-direction lanes (physical sides)
    traffic: "TrafficSide"          # traffic side of the span's item (§2.4.5); near side = this
    e_map: float                    # lane-frame representation error over the stretch the span covers (§2.3.4):
    #                                 lanegraph.span_e_map(span), filled by P3; blend and look-step bound included (§2.3.4; on a widened look-step band, the residual only, the band being in centre/width, rd19). Required, no default
    #                                 (decision): a span nobody measured cannot claim an exact centreline.
    #                                 A non-finite value is rejected by C1 as "e_map missing"; a span whose ref is
    #                                 not a map lane (synthetic, tests) passes 0.0 explicitly
    #                                 (§4.1 "e_map" (M/D))


# LaneRef direction (decision). Field order and kw_only as in the class above; the identity rule is
# unchanged (all fields). A road lane index counts from the divider per direction, so on a
# two-way road (road, uid, 0) named two centrelines. `forward` makes the ref unique. It is required on every road
# ref, so that two builders of the same lane produce equal refs; lanegraph raises on a road ref without it.
# LaneRef identity (decision, option (a)). Parallel prefab paths between the same entry and exit
# lanes (toll fans: dlc_fr_10 branches 7-10 all had (prefab, uid, lane=1, exit_rank=1)) are distinct lanes,
# so `branch` makes the ref unique: one ref = one centreline. Every consumer resolves geometry from the full
# ref (lanegraph.lane_geometry(ref)); no consumer picks among same-ref candidates by length or heading.
# The ego's ref inside a prefab is resolved geometrically: among the branches whose polygon contains the rig
# centre, the least lateral distance, then the least heading difference (ON_LANE, §2.6.1). Where branches
# coincide (a shared stem before the fan), they are equal geometry up to that point, and the lane DP's
# branch choice is the ref.


@dataclass(frozen=True)
class LaneChangeWindow:
    from_ref: LaneRef; to_ref: LaneRef; side: Literal["left", "right"]
    s_open: float; s_close: float   # lateral move must lie inside: the lane-pair stretch incl. parallel sections (§2.4.4)


@dataclass(frozen=True)
class TurnSpec:
    kind: Literal["turn", "roundabout_exit", "merge"]
    side: Literal["left", "right"]  # physical signal side: the side our branch leaves the through branch (turn) or the
    #                                 circulation (roundabout exit); the heading change only without a through exit (§2.4.2)
    s_branch: float; s_end: float
    approach_side: Literal["none", "left", "right"] = "none"   # roundabout approach (HC r.186, LHT only)


@dataclass(frozen=True)
class StopLine:
    s: float; prefab_uid: int; semaphore_id: int; pos: tuple[float, float]


@dataclass
class GoalSpec:
    kind: Literal["route_end", "trigger", "gate", "pose", "mark"]
    polygon: np.ndarray | None = None
    pose: tuple[float, float, float] | None = None   # x, z, yaw
    body: Literal["rig", "tractor", "trailer"] = "rig"   # the footprint the goal test uses (§2.3.8):
    #   trigger (hud_parking): "rig"; unload spot (spawn 2, 19, 20, 25): "trailer"; pump (spawn 3): "tractor";
    #   mark (spawn 13, a point): pass of both reference points over it (§2.3.8), body unused
    whole_rig: bool = True                           # kept for P9b; equals body == "rig" (P0 syncs)
    route: "LaneRoute | None" = None                 # rd64: kind "gate": the next leg's route from this start (rd29);
    #   the goal is road mode's C1 at rest in lanegraph.lane_frame(route) from the start's ego_s on

    def __post_init__(self) -> None:
        # SPEC-FIX (S7): "equals body == "rig" (P0 syncs)", synced one way: an explicit body other than "rig"
        # sets whole_rig False. A legacy whole_rig=False with body left at "rig" is kept as given (it cannot
        # be mapped to "tractor" or "trailer"); those callers must pass body (reported to their owners).
        if self.body != "rig":
            self.whole_rig = False


@dataclass
class LaneRoute:
    steps: list[tuple[int, int, int]]                # node route (mapdata.route format)
    spans: list[LaneSpan]
    lc_windows: list[LaneChangeWindow]
    turns: list[TurnSpec]
    stops: list[StopLine]
    length: float
    togo: Callable[[LaneRef, float], float]          # s of time to goal from (lane, s)
    goal: GoalSpec
    lex: tuple                                       # DP lexicographic cost of the chosen plan


@dataclass
class LanePlanFailure(LaneRoute):    # decision: a lane plan that cannot be made is a value, never raised
    failure: dict = field(default_factory=dict)
    # LaneRoute fields: steps = the node route tried; spans, lc_windows, turns, stops = []; length = 0.0;
    #   togo = inf everywhere; goal as asked; lex = (inf,) * 6 (ranked after every plan).
    # failure["kind"]: "no_lane_band" | "no_lane_plan"; failure["message"]: str
    #   "no_lane_band" (§2.3.4, OF27): items = [{kind, uid, route_index, lanes: [{lane | branch, e_q, e_drift,
    #       e_map, e (their sum), v_allow, dominant}]}], plus e_max, W, w, dt_r, t_d
    #   "no_lane_plan": joins = [{after, before, s}] where no lane continues (P2 joins_not_continued), ego
    #   "excluded": every item and join that plan_route routed around before it gave up (§3.4 below)
    # Producer: lanedp.lane_plan / plan_route return (LanePlanFailure, []); consumers test it only with
    # isinstance(route, LanePlanFailure), on this class (one class: lanedp imports it from here, §3 preamble).


@dataclass(frozen=True)
class Intent:
    kind: Literal["lane_change", "turn", "merge"]
    side: Literal["left", "right"]
    from_ref: LaneRef; to_ref: LaneRef | None
    s_open: float; s_close: float
    t_signal_on: float | None        # clock time indicator went on (None = pending)
    committed: bool


@runtime_checkable                                    # SPEC-FIX (S1): implemented by lanegraph.AllowedArea
class AllowedArea(Protocol):
    def __init__(self, md, route: LaneRoute | None, center: tuple[float, float], half: float,
                 cell: float, mode: Literal["road", "area"], patch=None, intent: Intent | None = None,
                 emergency: bool = False): ...   # emergency: + near-side shoulder strip (§2.3.4, §2.4.5 rule 8)
    e_map: float                    # representation term of the C1 test this area serves: road mode, the largest
    #                                 e_map over the lanes whose band it contains (LaneSpan.e_map for route spans);
    #                                 area mode, the raster term r/2 (§2.3.4)
    holes: np.ndarray               # bool, the raster's shape: the non-allowed cells whose 4-connected non-allowed
    #                                 component never reaches the raster border (rd47, rd51; P2). C1 rejects a
    #                                 footprint polygon that contains one
    def clearance(self, pts: np.ndarray) -> np.ndarray: ...     # signed m, bilinear EDT
    def lane_at(self, pts: np.ndarray) -> np.ndarray: ...       # lane id per point (-1 none)
    def s_at(self, pts: np.ndarray) -> np.ndarray: ...          # route arclength


def turn_of(md, pf, entry_idx: int, exit_idx: int) -> TurnSpec | None:      # §2.4.2 definition
    raise _elsewhere("ets2bot.lanegraph.turn_of", "3.4")                # SPEC-FIX (S2)


def is_roundabout(md, pf) -> bool:
    raise _elsewhere("ets2bot.lanegraph.is_roundabout", "3.4")          # SPEC-FIX (S2)


def junction_surface(md, pf_uid: int) -> list[np.ndarray]:   # rd50 (§2.3.4), P2: the lane-band polygons
    #   (centre ± W/2) of every nav curve of the prefab, plus its road-colour polygons; C1 and IN_JUNCTION read it
    raise _elsewhere("ets2bot.lanegraph.junction_surface", "3.4")       # SPEC-FIX (S2)


@dataclass(frozen=True)
class SpawnPoint:                # rd54 (§2.3.8), P2: one row of data/map/ppd_spawns.json, in world coordinates
    kind: int                    # spawn type (ts-map TsSpawnPointType: 3 gas, 13 company, 2/19/20 unload, 25 long trailer)
    index: int                   # row order within the prefab's rows
    pos: tuple[float, float]     # world (x, z)
    axis: tuple[float, float]    # world unit vector: local −Z rotated by the row's yaw. Its sense per type: OF39


def spawn_points(md, pf_uid: int, kinds: tuple[int, ...] | None = None) -> list[SpawnPoint]:   # rd54: the
    #   prefab's rows of `kinds` (None: all), in `kinds` order, then file order; the one loader of the spawn file
    raise _elsewhere("ets2bot.lanegraph.spawn_points", "3.4")           # SPEC-FIX (S2)


TrafficSide = Literal["right", "left"]


def traffic_side(md, item: int) -> TrafficSide:   # §2.4.5: item country -> measured country side (D)
    raise _elsewhere("ets2bot.lanegraph.traffic_side", "3.4")           # SPEC-FIX (S2)


def stop_lines(md, steps) -> list[StopLine]:
    raise _elsewhere("ets2bot.lanegraph.stop_lines", "3.4")             # SPEC-FIX (S2)


LcRegime = Literal["r79", "general"]


def lc_regime(md, item: int) -> LcRegime:   # §2.3.7: motorway/expressway lane class and >= 2 same-direction truck lanes -> "r79" (D)
    raise _elsewhere("ets2bot.lanegraph.lc_regime", "3.4")              # SPEC-FIX (S2)


@dataclass(frozen=True)
class ParallelSection:            # §2.4.2: where two adjacent same-direction prefab lanes coexist (D, measured by P2)
    prefab_uid: int
    lane_a: LaneRef; lane_b: LaneRef   # prefab branches (kind "prefab": entry rank, exit_rank)
    s0: float; s1: float               # arclength along lane_a, from its entry node, where the centrelines are W ± r/2 apart


def parallel_sections(md, pf_uid: int) -> list[ParallelSection]:
    raise _elsewhere("ets2bot.lanegraph.parallel_sections", "3.4")      # SPEC-FIX (S2)


@runtime_checkable                                    # SPEC-FIX (S1): implemented by lanegraph.LaneFrame
class LaneFrame(Protocol):        # §2.3.4: the one lane-frame projection for C1 (P2; P4's search uses it)
    @classmethod
    def from_route(cls, route: LaneRoute, reach: float | None = None) -> "LaneFrame": ...
    @classmethod
    def from_polyline(cls, p: np.ndarray, s0: float = 0.0, reach: float | None = None) -> "LaneFrame": ...
    def point(self, s, d=0.0) -> np.ndarray: ...            # (s, d) -> world (x, z); d left positive
    def project(self, q: np.ndarray, s_hint=None) -> tuple[np.ndarray, np.ndarray, np.ndarray]: ...   # -> (s, d, seg)
    def width_at(self, s) -> np.ndarray: ...
    def ref_at(self, s: float) -> LaneRef: ...
    # Vertices: the route's span points in s0 order, a change window's overlap kept only beyond the stretch already
    # covered; a chord that differs from its s-step by more than r/2 is a gap. Normals: vertex bisectors, so the map
    # is continuous and one-to-one within the lanes' focal distance (§2.4.2 "Folded lanes"). A point with
    # |d| <= W/2 - e_map lies within W/2 of the map curve (the C1 soundness direction). project falls back to the
    # nearest point where no root exists in the window (counted in `fallback`).


def lane_frame(route: LaneRoute, reach: float | None = None) -> LaneFrame:   # LaneFrame.from_route
    raise _elsewhere("ets2bot.lanegraph.lane_frame", "3.4")             # SPEC-FIX (S2)


@dataclass(frozen=True)
class Handover:                   # §2.3.8 handover point of an area leg
    s: float                      # s_h, route arclength
    side: str                     # "left" | "right": the area's side of the lane, the entry signal's side
    point: tuple[float, float]    # lane centre at s_h (world)
    how: str                      # "layby_edge" | "band_meets_area"
    edge: tuple[int, int] | None = None   # polygon edge used (vertex indices)


def layby_handover(route: LaneRoute, poly: np.ndarray) -> Handover | None:
    # lay-by: the start (lesser s) of the polygon edge adjoining the near-side lane, the edge whose two endpoints
    # have the least max |d| in the route's LaneFrame; None without a centreline or with the edge off the route
    raise _elsewhere("ets2bot.lanegraph.layby_handover", "3.4")         # SPEC-FIX (S2)


def band_handover(route: LaneRoute, poly: np.ndarray, *, s_from: float | None = None) -> Handover | None:
    # prefab area: inf{s >= s_from : dist(c(s), poly) <= W/2}, where the lane band first meets the area; None if never
    raise _elsewhere("ets2bot.lanegraph.band_handover", "3.4")          # SPEC-FIX (S2)


def prefab_handover_branches(md, pf_uid: int, entry_node: int, poly: np.ndarray, lane: int | None = None
                             ) -> list[tuple[LaneRef, float, str]]:
    # a route that ends at the prefab's entry node: per branch from that node (entry rank `lane`, all by default)
    # whose band meets the area, (ref, s_h along the branch, side), sorted by s_h; P3's route into the prefab
    # follows one of them and ends at its s_h
    raise _elsewhere("ets2bot.lanegraph.prefab_handover_branches", "3.4")   # SPEC-FIX (S2)


@runtime_checkable                                    # SPEC-FIX (S1): implemented by speedlimits.SpeedLimits
class SpeedLimits(Protocol):     # §2.4.3 source order (decision): record > map data > prior
    def prior(self, md, item: int, s: float | None = None) -> float: ...        # m/s: the look-default prior (source 3)
    def variant(self, md, item: int, forward: bool, s: float | None = None) -> float | None: ...
    #   m/s from the item's sector-file lane variant (source 2, P2); None when the variant is not resolved
    def observe(self, item: int, v_limit: float, *, forward: bool | None = None, s: float | None = None) -> None: ...
    #   persists a nav_speed_limit reading (source 1) for (item, forward) at s; None: the whole item (old records)
    def source(self, md, item: int, forward: bool, s: float) -> Literal["measured", "map", "prior"]: ...
    def along(self, route: LaneRoute) -> tuple[np.ndarray, np.ndarray]: ...    # (s, v_allow) by the source order


AyBands = tuple                  # ((lo m/s, hi m/s, a_y,valid m/s²), ...) from 0, contiguous; () = no curve bound (rd27)


def ay_table(x) -> AyBands:
    # a band table: sorted and checked (starts at 0, contiguous, lo < hi, 0 < a < inf; else ValueError);
    # a number a: ((0, inf, a),), one value at every speed; None, inf or (): ()
    raise _elsewhere("ets2bot.routing.ay_table", "3.4")             # SPEC-FIX (S2)


def ay_bands(steer=None) -> AyBands:
    # the table of the function C5 evaluates, steer.a_y_valid_at (§2.3.1 L3/L4, rd28): one row per band of the union
    # of the identified rigs' edges, valued by a_y_valid_at (RigSteering: the current rig's own bands, else the
    # band-wise minimum over the identified rigs), as executor.SteerBands memoises it; ident.load_steering() when
    # None; () when E3 is provisional or absent. Live driving never sees (): §6.4 step 0 refuses the run
    raise _elsewhere("ets2bot.routing.ay_bands", "3.4")             # SPEC-FIX (S2)


def v_curve(R: float, bands) -> float:
    # sup{v : u² <= a_y,valid(u)·R for every u in [0, v]} (§2.3.1 L3, rd27); a shared edge belongs to the lower band;
    # the top band's value above the top band (L4); a non-tuple goes through ay_table first; () -> inf (no bound,
    # offline only); R <= 0 -> 0
    raise _elsewhere("ets2bot.routing.v_curve", "3.4")              # SPEC-FIX (S2)


def time_graph(md, limits: SpeedLimits, steer_valid_ay: float | AyBands) -> "TimeGraph":
    # edge times with v_curve over ay_table(steer_valid_ay); memoised per (map, limits, table)
    raise _elsewhere("ets2bot.routing.time_graph", "3.4")           # SPEC-FIX (S2)


def route_time(md, starts: list[tuple[int, int, float]], goal_nodes: set[int],
               limits: SpeedLimits, steer_valid_ay: float | AyBands,
               transition_extra: Callable[[int, int, int], float] | None = None, *,
               excluded: Iterable[tuple[int, ...]] | None = None, bound: bool = False
               ) -> list[tuple[int, int, int]] | None:   # extra s per (prefab uid, in node, out node); inf = blocked
    # excluded: edges this call may not use, for this call only: (item, to node), or (prefab uid, from node, to node)
    # for one prefab transition (the exclusion loop, "LanePlanFailure" below)
    # bound=True (rd21): lower-bound edge weights, each <= the lane DP's time over the edge in any lane or branch (no
    # signal delay, no finite extra; inf kept): the L(X) of a miss (§2.4.4)
    # private-area lanes (traffic_rule.private_area) are inf outside the private components of `starts` and
    # `goal_nodes` (§2.4.1 "Private areas", rd26)
    raise _elsewhere("ets2bot.routing.route_time", "3.4")               # SPEC-FIX (S2)


def route_time_cost(md, starts, goal_nodes, limits: SpeedLimits, steer_valid_ay: float | AyBands,
                    heuristic: bool = True, transition_extra=None, *, excluded=None, bound: bool = False
                    ) -> tuple[list[tuple[int, int, int]] | None, float]:
    # route_time's search, returning (steps, time s); heuristic=False is plain Dijkstra
    raise _elsewhere("ets2bot.routing.route_time_cost", "3.4")      # SPEC-FIX (S2)


def game_route(md, traffic: TrafficLike, goal_nodes: set[int]) -> list[tuple[int, int, int]] | None:
    raise _elsewhere("ets2bot.routing.game_route", "3.4")               # SPEC-FIX (S2)


def lane_plan(md, steps, ego_ref: LaneRef, ego_s: float, limits: SpeedLimits,
              v_traffic: Callable[[LaneRef, float], float], sigma_T: float,
              reroute: Callable[[int, int], float], goal: GoalSpec,
              geom: "RigGeometry", models: tuple["ident.LongitudinalModel", "ident.SteeringModel"],
              mass_kg: float, s_rear: float, *, actions: "ActionSet | None" = None,
              vt_end: float = math.inf) -> tuple[LaneRoute, list[Intent]]:
    # models: v_curve (a_y_valid), v_DP passes (a_max, b_n), T_lc / T_pre per regime, R_min; s_rear: C3b (E6)
    # actions, vt_end: rd75 (vt_end: v_traffic is inf in every lane at s >= vt_end, in v_traffic's s: rd41's key)
    # reroute(node, dir) -> L(X) over route_time(bound=True); reroute.route(node, dir, excluded=()) -> routing's
    # least-time steps from X avoiding `excluded`, on which lane_plan computes a miss's exact value lazily, excluding
    # each failure's items and joins and asking again (the exclusion loop, rd30); no route left -> the miss is inf
    # (§2.4.4, rd21, rd30)
    raise _elsewhere("ets2bot.lanedp.lane_plan", "3.4")                 # SPEC-FIX (S2)


def plan_route(md, starts: list[tuple[int, int, float]], goal_nodes: set[int], ego_ref: LaneRef, ego_s: float,
               limits: SpeedLimits, v_traffic: Callable[[LaneRef, float], float], sigma_T: float,
               goal: GoalSpec, geom: "RigGeometry",
               models: tuple["ident.LongitudinalModel", "ident.SteeringModel"],
               mass_kg: float, s_rear: float, *, actions: "ActionSet | None" = None,
               vt_end: float = math.inf) -> tuple[LaneRoute, list[Intent]]:
    # §2.4.4 lane-aware routing loop: route_time(transition_extra) <-> lane_plan until the route repeats;
    # actions and vt_end are passed to every lane_plan it runs (rd75). Precondition (rd74): a start node in
    # goal_nodes needs an ego lead-in item (ego_s < 0), else ValueError("route without items")
    raise _elsewhere("ets2bot.lanedp.plan_route", "3.4")                # SPEC-FIX (S2)


def dp_s(route: LaneRoute, s: float) -> float:    # rd75: output route s (the spans' arclength) -> the DP's s
    raise _elsewhere("ets2bot.lanedp.dp_s", "3.4")                      # SPEC-FIX (S2)


def out_s(route: LaneRoute, s: float) -> float:   # rd75: the DP's s (item lengths from steps[0][0]) -> output s
    raise _elsewhere("ets2bot.lanedp.out_s", "3.4")                     # SPEC-FIX (S2)


# =====================================================================================================
# §3.5 World, prediction, rules (world.py, predict.py, rules.py)
# =====================================================================================================

@dataclass
class EgoState:
    t: float; X: np.ndarray          # STATE_DIM row (measured)
    accel: float; yaw_rate: float
    geom: RigGeometry; mass_kg: float; grade: float
    blinker: Literal["off", "left", "right"]
    v_limit_now: float               # nav_speed_limit     §4.1 "posted limit now" (M)


@dataclass
class TrackedObject:
    id: int; box: np.ndarray         # (4, 2) footprint corners
    v: float; a: float; heading: float; length: float; width: float
    lanes: tuple[LaneRef, ...]       # 0, 1 or 2 matched lanes
    parked: bool


@dataclass
class SignalObs:
    id: int; pos: tuple[float, float]; state: int; time_remaining: float   # §4.1 "signal schedule" (M/D)
    stop: StopLine | None


@dataclass
class WorldState:
    ego: EgoState
    objects: list[TrackedObject]
    signals: list[SignalObs]
    events: list[tuple[str, dict[str, str]]]
    released: frozenset[int] = frozenset()   # rd39: indices into route.stops released on this LaneRoute (P5); on a
    #                                          reroute, carried over for the same stop points at or behind the front (rd55)
    feed_range: float | None = None   # rd39: R̂ (m), the feed's gathering radius about the rear axle; None: not measured


@runtime_checkable                                    # SPEC-FIX (S1): implemented by world.WorldEstimator
class WorldEstimator(Protocol):
    def __init__(self, md, models, clock: Clock): ...
    def update(self, t, traffic: TrafficLike, route: LaneRoute | None) -> WorldState: ...


@runtime_checkable                                    # SPEC-FIX (S1): implemented by predict.OccupancyForecast
class OccupancyForecast(Protocol):
    def __init__(self, world: WorldState, route: LaneRoute | None, sigma_pred: Callable[[float], float],
                 horizon: float, dt: float): ...
    def collides(self, fp: np.ndarray, t: np.ndarray) -> np.ndarray: ...       # (N,P,2),(N,) -> (N,) bool
    def rear_gap_ok(self, X: np.ndarray, t: np.ndarray, target: LaneRef) -> np.ndarray: ...   # C3
    def lane_speed(self, ref: LaneRef, s: float) -> float: ...                # for lane DP


@dataclass
class RuleSet:
    v_allow: Callable[[np.ndarray], np.ndarray]       # route s -> m/s
    stop_walls: list[tuple[float, float, float]]      # (s, t_from, t_to) closed intervals (C6); s = max(s_line, s_front)
    #                                                   at a passed line not yet released (rd39)
    # follow_T: T_follow(s) of §2.3.5 from LegalLimits.t_gap / .t_gap_tunnel_large / .t_gap_wet_factor (L, r.126);
    # follow_D_truck: §4.1 "D_truck" (L, StVO §4(3); LegalLimits.d_truck*);
    # s0: §4.1 "s0 (standstill gap)" (R/L): max(s0_derived, LegalLimits.s0_tunnel) in a tunnel.
    follow_T: float; follow_D_truck: Callable[[float, LaneRef], float]; s0: float
    lc: "R79Limits"; signal: Literal["off", "left", "right"]; t_signal_on: float | None


@dataclass(frozen=True)
class UnobservedSignal:              # rules.py (rd34, rd39): a route stop line whose mapped light the feed has not reported
    stop: StopLine
    d: float                          # m, ego reference point to the line position (drivelog d_line)
    within_cover: bool                # d <= World.signal_cover (world.py's subclass of WorldState, not a
    #                                   WorldState field): evidence only (rd34)
    wall: tuple[float, float, float] | None   # its stop_walls entry; None beyond the report distance (rd39)
    s_report: float | None = None     # rd39: route s of the report point, s_line − D_g(L), when wall is None


@dataclass
class Rules(RuleSet):                # rules.py: what rules_for returns (rd34); dataclasses.replace keeps the field
    unobserved: tuple[UnobservedSignal, ...] = ()


# UN Regulation No. 79, E/ECE/324/Rev.1/Add.78/Rev.3/Amend.2 (ECE/TRANS/505/Rev.1/Add.78/Rev.3/Amend.2,
# 2 November 2018), §5.6.4 "ACSF of Category C". Category L, §4.1 rows "T_signal ...", "lateral accel of
# the move ...", "S_critical ...". Quotes checked against the text copy tmp/ets2-arch/r79.txt
# (paragraph numbers resolved with `pdftotext -raw` of the same PDF, tmp/p0/r79raw.txt; the
# layout copy's number column is misaligned on its page 6, so numbers are taken from the raw text only).
# Time origins (§2.4.16, §2.4.17, inserted by this amendment):
#   2.4.16: "A "Lane Change Procedure" in the case of ACSF of Category C starts when the direction indicator
#   lamps are activated by a deliberate action of the driver and ends when the direction indicator lamps are
#   deactivated."  -> origin of t_lat_min, t_signal_min, t_signal_max.
#   2.4.17: "A "Lane Change Manoeuvre" is part of the Lane Change Procedure and, (a) Starts when the outside
#   edge of the tyre tread of the vehicle's front wheel closest to the lane markings touches the inside edge
#   of the lane marking to which the vehicle is being manoeuvred, (b) Ends when the rear wheels of the vehicle
#   have fully crossed the lane marking."  -> the event t_signal_min/max bound (C7, RigGeometry.track_half);
#   origin of t_B and of t_lc_max.
@dataclass(frozen=True)
class R79Limits:
    # §5.6.4.6.4 (second subparagraph): "The lane change manoeuvre shall not be initiated before a period of 3.0 seconds
    #   and not later than 5.0 seconds after the deliberate action of the driver described in
    #   paragraph 5.6.4.6.2. above."  (5.6.4.6.2 = "a manual activation by the driver of the
    #   direction indicator to the intended side for the lane change")
    #   -> t_signal_min = 3.0 s, t_signal_max = 5.0 s.  Also §5.6.4.6.8.1 (f): suppressed when "The lane
    #   change manoeuvre has not commenced within 5.0 seconds following the deliberate action ...".
    # §5.6.4.6.5: "The lane change manoeuvre shall be completed in less than: (a) 5 seconds for M1, N1
    #   vehicle categories; (b) 10 seconds for M2, M3, N2, N3 vehicle categories."  -> t_lc_max = 10.0 s (N3)
    # §5.6.4.4 (a) ("The lateral acceleration induced by the system during the lane change manoeuvre:"):
    #   "Shall not exceed 1 m/s² in addition to the lateral acceleration generated by the
    #   lane curvature"  -> a_lat_move = 1.0 m/s²
    # §5.6.4.4 (closing sentence): "The moving average over half a second of the lateral jerk generated by the system
    #   shall not exceed 5 m/s³."  -> jerk_avg = 5.0 m/s³, jerk_window = 0.5 s
    # §5.6.4.7: "Scritical = (vrear - vACSF) * tB + (vrear - vACSF)2 / (2 * a) + vACSF * tG
    #   Where: vrear is The actual speed of the approaching vehicle or 130 km/h whatever value is lower
    #   ... a = 3 m/s² (Deceleration of the approaching vehicle)
    #   tB = 0.4 s (Time after the start of the lane change manoeuvre at which the deceleration of the
    #   approaching vehicle starts)  tG = 1 s (Remaining gap of the vehicles after the deceleration of
    #   the approaching vehicle)."  -> a_rear = 3.0, t_B = 0.4, t_G = 1.0, v_rear_cap = 130 km/h
    #   (130 / KMH_PER_MPS = 130 / 3.6: km/h -> m/s, category P)
    # §5.6.4.6.7: "The direction indicator shall remain active throughout the whole period of the lane
    #   change manoeuvre and shall be deactivated by the system no later than 0.5 seconds after the
    #   resumption of ACSF of Category B1 lane keeping function as described in paragraph 5.6.4.6.6.
    #   above."  -> t_signal_off = 0.5 s
    # §5.6.4.6.4 (first sentence): "The lateral movement of the vehicle towards the intended lane shall not
    #   start earlier than 1 second after the start of the lane change procedure."  -> t_lat_min = 1.0 s
    #   (raw text, same as above). The procedure starts with the indicator (5.6.4.6.2: "shall start immediately
    #   after, a manual activation by the driver of the direction indicator"; 2.4.16).
    # §5.6.4.8.1: "Vapp = 36.1 m/s (The speed of the approaching vehicle is 130 km/h i.e. 36.1 m/s)"
    #   -> v_rear_cap is also v_app of §5.6.4.8.1 (C3b).
    t_signal_min: float = 3.0; t_signal_max: float = 5.0; t_lc_max: float = 10.0
    a_lat_move: float = 1.0; jerk_avg: float = 5.0; jerk_window: float = 0.5
    a_rear: float = 3.0; t_B: float = 0.4; t_G: float = 1.0; v_rear_cap: float = 130 / KMH_PER_MPS
    t_signal_off: float = 0.5; t_lat_min: float = 1.0
    # t_lat_min: §5.6.4.6.4 "The lateral movement of the vehicle towards the intended lane shall not start
    #   earlier than 1 second after the start of the lane change procedure."  v_rear_cap is also v_app of §5.6.4.8.1.


# Every L-category value of architecture.md §4.1 other than the R79 ones (those are R79Limits). Each default is
# the value of the clause quoted above it; quotes are verbatim fragments of the official texts read
# (URL given), "..." marks an omitted part of the same sentence. Units are SI; km/h values are
# divided by KMH_PER_MPS, tonnes multiplied by KG_PER_T (category P). Field names and order: §3.5.
@dataclass(frozen=True)
class LegalLimits:                    # every non-R79 category-L value; clause text quoted per field (P0)
    # §4.1 "w (body width)". Council Directive 96/53/EC, Annex I, point 1.2 "Maximum width", consolidated
    #   text 14.08.2019, https://eur-lex.europa.eu/legal-content/EN/TXT/HTML/?uri=CELEX:01996L0053-20190814
    #   (a) "all vehicles except the vehicles referred to in point (b)": 2,55 m;
    #   (b) "superstructures of conditioned vehicles or conditioned containers or swap bodies transported by
    #   vehicles": 2,60 m.
    w_body: float = 2.55                        # 96/53/EC Annex I 1.2 (a)
    w_body_conditioned: float = 2.60            # 96/53/EC Annex I 1.2 (b)
    # §4.1 "tractor front, trailer rear, trailer front swing". 96/53/EC Annex I point 1.1 "Maximum length":
    #   "articulated vehicle" 16,50 m.  (same URL)
    len_articulated: float = 16.50              # 96/53/EC Annex I 1.1
    # 96/53/EC Annex I point 1.6: "Maximum distance between the axis of the fifth-wheel king pin and the
    #   rear of a semi-trailer" 12,00 m.  (same URL)
    kingpin_to_rear: float = 12.00              # 96/53/EC Annex I 1.6
    # 96/53/EC Annex I point 4.4 "Semi-trailers": the horizontal distance between the axis of the fifth
    #   wheel king pin and any point at the front of the semi-trailer "must not exceed 2,04 m".  (same URL;
    #   architecture.md §4.1 cited point 1.6 for this value: OF12 doc fix)
    kingpin_front_swing: float = 2.04           # 96/53/EC Annex I 4.4 ("Semi-trailers")
    # §4.1 "truck max speed". Council Directive 92/6/EEC, Article 3(1) as replaced by Directive 2002/85/EC,
    #   https://eur-lex.europa.eu/legal-content/EN/TXT/HTML/?uri=CELEX:32002L0085 : "motor vehicles of
    #   categories N2 and N3 may be used on the road only if equipped with a speed limitation device" ...
    #   "set in such a way that their speed cannot exceed 90 kilometres per hour".  (read from the amending
    #   act; the consolidated 92/6/EEC page was not reachable)
    v_truck_max: float = 90 / KMH_PER_MPS       # 92/6/EEC Art. 3(1) as replaced by 2002/85/EC
    # §4.1 "T_gap". UK Highway Code rule 126 "Stopping distances",
    #   https://www.gov.uk/guidance/the-highway-code/general-rules-techniques-and-advice-for-all-drivers-and-riders-103-to-158 :
    #   "allow at least a two-second gap between you and the vehicle in front on high-speed roads and in
    #   tunnels where visibility is reduced."
    t_gap: float = 2.0                          # UK Highway Code r.126
    # Same rule 126: "If driving a large vehicle in a tunnel, you should allow a four-second gap between you
    #   and the vehicle in front".
    t_gap_tunnel_large: float = 4.0             # UK Highway Code r.126 (large vehicle in a tunnel)
    # Same rule 126, the sentence after the two-second one: "The gap should be at least doubled on wet roads
    #   and up to ten times greater on icy roads."  -> factor 2 on t_gap (wet; the icy bound is not used)
    t_gap_wet_factor: float = 2.0               # UK Highway Code r.126 ("at least doubled on wet roads")
    # Same rule 126: "If you have to stop in a tunnel, leave at least a 5-metre gap between you and the
    #   vehicle in front."
    s0_tunnel: float = 5.0                      # UK Highway Code r.126 ("stop in a tunnel ... at least a 5-metre gap")
    # §4.1 "D_truck". StVO § 4 Abs. 3, https://www.gesetze-im-internet.de/stvo_2013/__4.html :
    #   "Wer einen Lastkraftwagen mit einer zulässigen Gesamtmasse über 3,5 t oder einen Kraftomnibus führt,
    #   muss auf Autobahnen, wenn die Geschwindigkeit mehr als 50 km/h beträgt, zu vorausfahrenden Fahrzeugen
    #   einen Mindestabstand von 50 m einhalten."
    #   -> d_truck = 50 m, applies when v > d_truck_v_above (50 km/h) and the permissible total mass exceeds
    #   d_truck_mass_above (3,5 t), on Autobahnen.
    d_truck: float = 50.0                       # StVO §4(3)
    d_truck_v_above: float = 50 / KMH_PER_MPS   # StVO §4(3)
    d_truck_mass_above: float = 3.5 * KG_PER_T   # StVO §4(3) (3,5 t); = 3500.0 kg
    # b_n basis: a_ref = R79Limits.a_rear (R79 §5.6.4.7 "a = 3 m/s² (Deceleration of the approaching
    #   vehicle)"). Referenced, not duplicated: b_n = min(b_max, a_ref) is category R (§2.3.3).


# -----------------------------------------------------------------------------------------------------
# Rule citations without a numeric value (§4.1 L rows; OF12). Same conventions as LegalLimits.
#
# lane-change signal duty (§4.1 "turn and lane-change signal duty"). StVO § 7 Abs. 5,
#   https://www.gesetze-im-internet.de/stvo_2013/__7.html : Satz 1 "In allen Fällen darf ein Fahrstreifen
#   nur gewechselt werden, wenn eine Gefährdung anderer Verkehrsteilnehmer ausgeschlossen ist."
#   Satz 2 "Jeder Fahrstreifenwechsel ist rechtzeitig und deutlich anzukündigen; dabei sind die
#   Fahrtrichtungsanzeiger zu benutzen."  CONFIRMED (full sentences).
# turn signal duty. StVO § 9 Abs. 1 Satz 1, https://www.gesetze-im-internet.de/stvo_2013/__9.html :
#   "Wer abbiegen will, muss dies rechtzeitig und deutlich ankündigen; dabei sind die
#   Fahrtrichtungsanzeiger zu benutzen."  CONFIRMED.
# keep right. StVO § 2 Abs. 2, https://www.gesetze-im-internet.de/stvo_2013/__2.html :
#   "Es ist möglichst weit rechts zu fahren, nicht nur bei Gegenverkehr, beim Überholtwerden, an Kuppen,
#   in Kurven oder bei Unübersichtlichkeit."  CONFIRMED.
# roundabout signals. Entry: StVO § 8 Abs. 1a Satz 2, https://www.gesetze-im-internet.de/stvo_2013/__8.html :
#   "Bei der Einfahrt in einen solchen Kreisverkehr ist die Benutzung des Fahrtrichtungsanzeigers
#   unzulässig."  CONFIRMED (no signal on entry). Exit: signal right under the general duty § 9 Abs. 1
#   Satz 1 (quoted above); whether leaving a roundabout is "abbiegen" in the statute's sense: OF12 open.
# amber / red rule. StVO § 37 Abs. 2 Nr. 1, https://www.gesetze-im-internet.de/stvo_2013/__37.html :
#   "Wechsellichtzeichen haben die Farbfolge Grün – Gelb – Rot – Rot und Gelb (gleichzeitig) – Grün."
#   Nr. 1 (an Kreuzungen): Gelb ordnet an: "Vor der Kreuzung auf das nächste Zeichen warten"; Rot ordnet
#   an: "Halt vor der Kreuzung".  CONFIRMED; the text has no safe-stop qualifier.
#
# Side rules (§2.4.5; near side = TrafficSide). Right-hand items: StVO; left-hand items: UK Highway Code.
# Quotes copied from architecture.md §2.4.5, checked on gesetze-im-internet.de and gov.uk
#; P0 did not re-fetch these (OF12):
#   keep near side: StVO §2(2) "Es ist möglichst weit rechts zu fahren"; HC r.160 "keep to the left";
#     HC r.264 "Keep in the left lane unless overtaking."
#   overtake far side (C10): StVO §5(1) "Es ist links zu überholen."; HC r.268 "Do not overtake on the
#     left or move to a lane on your left to overtake."
#   exception 2a (C10 lifted): StVO §5(7) Satz 1 "Wer seine Absicht, nach links abzubiegen, ankündigt und
#     sich eingeordnet hat, ist rechts zu überholen."; HC r.163 "only overtake on the left if the vehicle
#     in front is signalling to turn right, and there is room to do so"
#   roundabout exit / approach (TurnSpec.side / .approach_side): HC r.186 "Signal left after you have
#     passed the exit before the one you want"; "signal right and approach in the right-hand lane";
#     "You should not normally need to signal on approach". Right-hand: no approach signal (StVO §8(1a)
#     Satz 2, above), exit signal under §9(1) Satz 1 (above).
# -----------------------------------------------------------------------------------------------------


def rules_for(world: WorldState, route: LaneRoute, limits: SpeedLimits, b_n: float, b_max: float,
              legal: "LegalLimits", clock: Clock) -> RuleSet:
    raise _elsewhere("ets2bot.rules.rules_for", "3.5")                  # SPEC-FIX (S2)
# b_n from actions.normal_decel, b_max from ident; RuleSet.follow_T is T_follow(s) of §2.3.5.


def v_s_min(s_rear: float, r79: "R79Limits") -> float:   # C3b, R79 §5.6.4.8.1; -inf: no floor; +inf: no real root
    raise _elsewhere("ets2bot.rules.v_s_min", "3.5")                    # SPEC-FIX (S2)


# =====================================================================================================
# §3.6 Search (search.py)
# =====================================================================================================

@dataclass
class SearchProblem:
    mode: Literal["road", "area"]
    start: np.ndarray                 # STATE_DIM, measured state propagated through t_d
    t0: float
    geom: RigGeometry
    actions: ActionSet
    area: AllowedArea
    occupancy: OccupancyForecast
    rules: RuleSet
    intent: Intent | None
    togo: Callable[[np.ndarray], np.ndarray]     # terminal time-to-go (s) per state row
    horizon: float | None             # road: T_h(X) (§2.3.6); area: None (to goal)   §4.1 "T_h" (R)
    goal: GoalSpec | None
    inflation: float                  # e_q + e_drift; each check adds its own representation term (§2.3.4)
    e_map: float                      # lane-frame C1 representation term: max of LaneSpan.e_map over the route spans the
    #                                   horizon can reach and AllowedArea.e_map (§2.3.4); the start-up requirement uses it
    budget_s: float                   # clock budget of this replan: dt_r - t_over (rd36)
    budget_rows: int                  # work budget in full-row equivalents (reduced rows at their cost ratio)
    incumbent: "Plan | None"          # upper bound and fallback only; never expanded first (§2.3.6)


@dataclass
class Plan:
    t0: float; dt: float              # dt = the decision step dt_r; inputs are constant over each step
    steer: np.ndarray                 # (N,) float in [-u_lim, u_lim] (§2.3.3)
    lat_mode: list[str]               # (N,) "keep" | "move"
    lon: list[LonLevel]               # (N,)
    states: np.ndarray                # (N+1, STATE_DIM)
    lanes: list[LaneRef | None]       # lane of the rig centre per step
    blinker: Literal["off", "left", "right"]
    intent_status: Literal["none", "pending", "committed", "completing", "dropped"]
    lex: tuple                        # (L1..L6) values
    emergency: bool
    found: bool                       # a plan satisfying C1-C9 was found; False: this is the fallback tail
    complete: bool                    # search finished: optimal proven, or (found False) no plan proven by an
    #                                   exhausted open list; False = the budget ran out (§2.3.6)
    rows: int                         # model-state rows used
    expansions: int; compute_s: float
    binding: str                      # constraint that limits speed now ("limit","curve","lead#id","light#id","goal","actuator";
    #                                   "actuator": the first step applies U_l's top forward level, rd38)


@runtime_checkable                                    # SPEC-FIX (S1): implemented by search.Searcher
class Searcher(Protocol):
    def __init__(self, models, clock: Clock): ...
    def solve(self, p: SearchProblem) -> Plan: ...      # anytime; never returns an infeasible first input
    def fallback(self, p: SearchProblem) -> Plan: ...   # B_n brake-to-stop from now; where B_n crosses a wall or the
    #   hard occupancy or breaks C5, the least brake level whose stop does not, else FULL_BRAKE (rd45, rd66); the incumbent is a bound only, except an anchored one (rd66), which is a candidate
    def extent(self, p: SearchProblem) -> tuple[float, str, float]: ...   # rd67: (T_h(X), the term that set it:
    #   "stop" | "lc" | "rec" | "start", d_tail(v_top)) from the same setup solve uses; p.area may be None (P6
    #   calls it before attaching the area). No search runs; a non-finite result is refused, as in _reach
    # _solve_area(p, t_start) (p.mode == "area") is one call: self._area.solve(p, t_start), with
    # self._area = search_area.AreaSearcher((longi, steer), clock), made on first use and kept across replans (rd37)


# search_area.py (package P4a, §2.3.8; rd37). A frozen interface: P4a imports nothing private from search.py.
@runtime_checkable                                    # SPEC-FIX (S1): implemented by search_area.AreaSearcher
class AreaSearcher(Protocol):
    def __init__(self, models: tuple["ident.LongitudinalModel", "ident.SteeringModel"], clock: Clock): ...
    def solve(self, p: SearchProblem, t_start: float) -> Plan: ...
    # Forward hybrid A* to p.goal (§2.3.8) on the exact plant, rig.step at p.actions.dt, with footprints from
    # rig.footprint_points (body / outer, §2.3.2).
    # Checks: C1 by p.area.clearance (+ p.inflation and p.area.e_map = r/2); C2 by p.occupancy.collides; C4 by
    # p.rules.v_allow; C5 by steer.a_y_valid_at with |u| <= u_lim; C9 by a brake-to-stop tail, as in road mode.
    # p.horizon is None. The first solve (rig on PARK_HOLD) runs in slices under the mission's bound (rd83). Later replans start from the
    # measured state, run the fresh dive first, and keep p.incumbent (the remaining plan) as upper bound and
    # fallback only.
    # Returns a §3.6 Plan: dt = p.actions.dt (each primitive expanded into dt steps); lanes None; blinker "off";
    # intent_status "none"; lex = (time to goal,); binding "goal".
    # found/complete as for Plan: complete with found False is an exhausted open list (no forward plan: the spot
    # is bad, or S_TOW). When the budget runs out: the incumbent's brake-to-stop tail, or PARK_HOLD at rest.
    # Never an infeasible first input. Reverse levels are not in p.actions until E5.


# =====================================================================================================
# §3.7 Executor and body (executor.py, body.py)
# =====================================================================================================

@dataclass
class DriveTask:
    mode: Literal["road", "area"]
    route: LaneRoute | None
    goal: GoalSpec
    allow_reverse: bool             # False until data/ident/reverse.json (E5) exists (§2.3.1, §4.1, OF18)
    stop_at_end: bool = False         # road mode: stop wall at the route end (area handover s_h, §2.3.8)


@dataclass
class DriveStatus:
    state: Literal["running", "arrived", "stuck", "offroad", "collision", "no_plan", "route_invalid"]
    why: str
    progress_s: float; eta_s: float
    plan: Plan | None


@runtime_checkable                                    # SPEC-FIX (S1): implemented by executor.Drive
class Drive(Protocol):
    def __init__(self, ctx: "Context", task: DriveTask): ...
    def tick(self, obs: "Observation") -> DriveStatus: ...   # one decision step, non-blocking
    def abort(self) -> None: ...                             # normal stop then PARK_HOLD


@runtime_checkable                                    # SPEC-FIX (S1): implemented by executor.SignalUnobserved
class SignalUnobserved(Protocol):   # rd34: Drive.tick raises it when the rig stands at a line closed only by an
    #                                     unobserved mapped signal (Rules.unobserved); the leg ends in S_SAFE_STOP(signal_unobserved)
    # (§3.7 writes `class SignalUnobserved(RuntimeError)`. A Protocol cannot have that base and is not an exception
    # class: executor.SignalUnobserved subclasses RuntimeError, and callers catch that class.)
    def __init__(self, msg: str, evidence: dict) -> None: ...
    evidence: dict                    # the drivelog "signal_unobserved" record: {"prefab_uid", "semaphore_id", "semaphores", ...}
    prefab_uid: int | None            # = evidence.get("prefab_uid")
    semaphore_id: int | None          # = evidence.get("semaphore_id")
    semaphores: list | None           # = evidence.get("semaphores"): the feed's full list at that tick


@dataclass
class BodyCommand:
    blinker: Literal["off", "left", "right"]
    lights: Literal["off", "parking", "low"]     # the game's light state; per mission state (§3.7 Lights)
    engine: bool; parking_brake: bool; hazard: bool = False


@dataclass(frozen=True)
class BodyFault:
    name: str                       # Bridge input: "lblinker" | "rblinker" | "flasher4way" | "parkingbrake"
    #                                 | "engineelect" | "light"
    wanted: object                  # commanded state (e.g. "left", True)
    seen: object                    # telemetry state when the hold timed out
    t_hold: float                   # clock time the hold started (s)
    live_held: float                # paused_simulation_time since the press was applied (s), > latency[(name, target)]
    preconditions_ok: bool          # bridge.enabled ∧ bridge.alive() ∧ sim LIVE on every tick ∧ the plugin applied the press


class ToggleLatency(TypedDict):     # one E10 toggle key, as ident.load_toggle_latency() returns it
    max_s: float; n: int; median: float | None   # paused_simulation_time (s)
    #                                              (§4.1 "toggle confirmation window", M: E10)


@runtime_checkable                                    # SPEC-FIX (S1): implemented by body.Body
class Body(Protocol):               # one instance, ctx.body; the only writer of toggle inputs
    def __init__(self, bridge: BridgeLike, clock: Clock,
                 latency: Mapping[str | tuple[str, str], ToggleLatency | float] | None, *,
                 log=None, frame=None, t_frame_max: float | None = None): ...
        # latency (decision): ident.load_toggle_latency(), keys "toggle.<name>.<target>" (or (name, target)),
        #   values ToggleLatency records. Body keeps a key as the window latency[(name, target)] = max_s only at
        #   n >= 59; other keys are dropped and logged once (open_fact). A bare float is a window set by the caller
        #   (tests, sim) and is never produced from E10 data. log: EventLog-like, for the timing records; frame: the
        #   runner's E11 FrameMaxTracker (T_frame,max); t_frame_max: a fixed value, tests only
    def update(self, t, cmd: BodyCommand) -> None:
        """Non-blocking; called once per tick by the active skill (the executor in driving states).
        Returns nothing: faults are reported only through faults() -> Observation.body_faults.
        For each toggle whose telemetry state differs from cmd and that is neither latched nor pending
        (decision: pulses, not holds; a press held across a long tick can toggle twice):
          - pulse -> bridge.press(name, T_frame,max): the bridge releases the button at the first
            pump() at least T_frame,max after the press, so one frame samples it and a slow tick
            cannot stretch it (the pump interval while held is bounded by the T_hb check, §4.1);
          - pending: s_press = bridge.published_seq() after the press; the press counts as applied at
            the first read, before the release's pump, with bridge.applied_seq() >= s_press. From that
            read, live_held = paused_simulation_time_us - its value at that read (SDK
            scssdk_telemetry_event.h: paused_simulation_time "stops when the physics simulation is
            paused"; simulation_time keeps running while paused and is not used);
          - telemetry shows the commanded state -> confirmed; the sample, paused_simulation_time from the
            last read before the press was applied to the first read showing the state (an upper bound),
            is logged as `timing` toggle.<name>.<target> (feeds E10);
          - (name, target) in latency and live_held > latency[(name, target)] -> latch
            BodyFault(name, ...). No re-pulse inside Body: a latched toggle is not pulsed again until
            clear(name). The window is a 95/95 bound, so a later pulse does not meet an earlier pulse
            that is still in the game's pipeline;
          - (name, target) not in latency (fewer than 59 samples): no window; the toggle stays pending
            until confirmed (bootstrap, §3.7 note; §6.4 step 0 fills the keys before the first drive).
        Confirmation flags are lever/state flags, not the flashing lamps: lblinker/rblinker (not
        light_lblinker/light_rblinker), parking_brake, engine_enabled, light_parking/light_low, hazard.
        The only press duration is T_frame,max (E11); no other duration is used."""
    def faults(self) -> tuple[BodyFault, ...]: ...      # latched faults; read by StateEstimator each tick
    def clear(self, name: str) -> None: ...             # mission only (S_BODY_FAULT); unlatches name


# =====================================================================================================
# §3.8 Mission (mission/*.py)
# =====================================================================================================

@dataclass(frozen=True)
class Observation:
    t: float
    process: Literal["NO_GAME", "LOADING", "RUNNING"]
    sim: Literal["PAUSED", "LIVE", "NA"]
    screen: str                       # §2.6.1 screen values
    screen_lines: tuple[OcrLine, ...]
    screen_idle: bool | None          # §2.6.3 "UI steps": True idle, False busy, None no decision (fewer than two usable reads)
    place: str                        # §2.6.1 place values
    place_ref: object | None          # LaneRef / prefab uid / poi
    rig_in_trigger: bool
    vehicle: dict                     # speed, gear, engine, electric, pbrake, blinkers, lights, trailer, wear
    mission: dict                     # job_active, market, deadline_slack, rest_left, fuel, cap, employer_pays
    events: tuple[tuple[str, dict], ...]
    stop_requested: bool
    body_faults: tuple[BodyFault, ...]  # ctx.body.faults(), every tick (§3.7)
    screen_evidence: dict | None = None # decision: the evidence behind screen_idle (P7 compare_reads): decision
    #                                     (True / False / None), why (list[str]), reads (times), frames, screens, and the
    #                                     compared differences (text and box, pixels in signature boxes, mean luma);
    #                                     None where no read was compared. Last field, with a default


@runtime_checkable                                    # SPEC-FIX (S1): implemented by mission.observe.StateEstimator
class StateEstimator(Protocol):
    def __init__(self, ctx: "Context"): ...
    def update(self) -> Observation: ...
    def expect_screen(self, kinds: set[str]) -> None: ...   # a skill asks for OCR of HUD prompts


@dataclass(frozen=True)
class Goal:
    kind: Literal["STOP", "GET_JOB", "SLEEP_AT", "REFUEL_AT", "DELIVER"]
    target: object | None


@dataclass
class SkillStatus:
    state: Literal["running", "verified", "failed"]
    why: str
    data: dict = field(default_factory=dict)


@runtime_checkable                                    # SPEC-FIX (S3)
class Skill(Protocol):
    name: str
    def start(self, ctx: "Context", obs: Observation, goal: Goal) -> None: ...
    def tick(self, ctx: "Context", obs: Observation) -> SkillStatus: ...   # verification inside, from obs
    def timeout(self, ctx: "Context") -> float: ...                         # derived (§2.6.3)
    def abort(self, ctx: "Context") -> None: ...


@dataclass(frozen=True)
class Transition:
    src: str; on: Literal["verified", "failed", "timeout", "predicate"]
    predicate: Callable[[Observation, Goal], bool] | None
    dst: str; why: str


@runtime_checkable                                    # SPEC-FIX (S1): implemented by mission.machine.MissionMachine
class MissionMachine(Protocol):
    def __init__(self, ctx: "Context", table: list[Transition], skills: dict[str, Skill]): ...
    def step(self, obs: Observation) -> None: ...
    finished: bool


@dataclass
class Context:
    bridge: BridgeLike; traffic: TrafficLike; screen: ScreenLike; clock: Clock
    md: object; models: object; knowledge: "Knowledge"; log: "EventLog"
    limits: SpeedLimits; trip: object; body: Body


# =====================================================================================================
# §3.9 Trip, knowledge, log
# =====================================================================================================

@dataclass
class StopPlan:
    kind: Literal["rest", "fuel", "fuel+rest"]
    target: GoalSpec; poi: dict | None; s: float
    eta_game_min: float; why: str


class _NotGiven:                         # contracts (decision): no state, repr "NOT_GIVEN"
    __slots__ = ()

    def __repr__(self) -> str:
        return "NOT_GIVEN"


NOT_GIVEN: Final = _NotGiven()           # the one shared sentinel for "argument not passed", distinct from None, which is
#                                          a value (rest_left None = no rest timer). Tested with `is`; every module
#                                          imports it from contracts and none defines its own


@runtime_checkable                                    # SPEC-FIX (S1): implemented by tripplan.TripPlanner
class TripPlanner(Protocol):
    def plan(self, md, obs: Observation, route: LaneRoute) -> list[StopPlan]: ...
    def check(self, s: float, fuel: float, bound=None, *, rest_left=NOT_GIVEN,
              s_reach: float | None = None) -> "StopDecision": ...
        # O(1) per tick while moving (§2.7 "Re-evaluation"); never plans. s: route m since the plan pose (the
        # StopPlan.s frame); fuel: measured L; bound: the E8 source (default: the attached ident.OnlineE8).
        # rest_left: the measured rest clock (game min; None = no rest timer). Not given: a conservative lower
        #   bound, logged (StopDecision.rest_clock).
        # s_reach: s + the executor's stopping distance; a replacement's handover point lies beyond it.
        #   Not given: s, and the open fact "check:s_reach" is logged.


@dataclass(frozen=True)
class StopDecision:
    action: Literal["keep", "pass", "replace", "none"]   # pass: the reach passed unplanned candidates' s_h while
    #                                   the planned later stop held; replace: an inequality failed and its stop was
    #                                   replaced by the earliest reachable candidate (or a stop was added); none: no plan
    stops: tuple[StopPlan, ...]         # the remaining stops in route order
    changed: bool                       # the stops changed: the caller re-targets the leg (§2.3.8)
    ok: bool                            # both margins >= 0 (None = no constraint); False after a replacement: even
    #                                     the earliest reachable candidate fails, and it is kept (the safe value)
    rest_margin: float | None           # game min: rest_left - ETA error bound - (ETA_game + T_enter + T_sleep_ui)
    #                                     of the next rest stop, or the deliver-first inequality; None: no rest timer
    fuel_margin: float | None           # L: fuel - F_up to the next planned station; None without E9
    passed: tuple = ()                  # keys of the candidates passed (the take-or-pass decision at s_h)
    replaced: tuple = ()                # (kind, old key or None, new key)
    unbounded: frozenset = frozenset()  # rest-inequality terms without a bound (their lower bound was used)
    rest_clock: Literal["given", "clock", "predicted"] = "given"   # where rest_left came from


@runtime_checkable                                    # SPEC-FIX (S3)
class AreaTimer(Protocol):              # area-mode time-to-goal for T_enter, T_exit and the delivery entry (§2.7)
    def plan_time(self, md, which: Literal["enter", "exit", "deliver"], goal: GoalSpec | None, pose: tuple,
                  dest=None) -> float | None: ...
        # real s; math.inf: no plan exists (the spot cannot be entered: dropped); None: not planned yet (no value)


@runtime_checkable                                    # SPEC-FIX (S1): implemented by knowledge.Knowledge
class Knowledge(Protocol):
    def get(self, kind: str) -> dict: ...
    def put(self, kind: str, key: str, value: dict, evidence: dict) -> None: ...


@runtime_checkable                                    # SPEC-FIX (S1): implemented by eventlog.EventLog
class EventLog(Protocol):
    def emit(self, kind: str, state: str, **data) -> None: ...
