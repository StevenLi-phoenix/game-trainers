"""Executor: one non-blocking decision step of the receding-horizon search (docs/architecture.md §2.2, §2.3,
§3.7; package P6).

    drive = Drive(ctx, DriveTask("road", route, goal, allow_reverse=actions.reverse_identified()))
    status = drive.tick(obs)          # once per tick (dt); never sleeps, never loops
    drive.abort()                     # normal stop, then PARK_HOLD (on the following ticks)

One tick:
  0. the runner (P12) owns `bridge.enabled` / `axes_enabled` and `pump()` (§2.2 "Input path: one owner"):
     the executor never writes them and raises `InputsDisabled` when a tick finds them off;
  1. read the bridge (telemetry) once;
  2. world state (P5 `world.WorldEstimator`) with the lag states u_t, u_b from this executor's own
     command history (`rig.lag_from_history`, §2.3.1 L2 "Initial values"); the job's online estimators fed
     (ident.OnlineE3 here; ident.OnlineE1 after step 6 with the input held from this tick, §2.3.1 L1/L4);
  3. monitors (observations only, §3.7): collision (`player.fined` with a crash offence in the telemetry
     event ring), off-road (§2.6.1 place OFF_ROAD: the measured footprint outside every paved polygon of the
     map by more than the raster's error bound; road mode tests the map's paved raster around the rig, not
     the route's lane band, which is C1's with its start-state allowance), stuck (rd40: the rig stands, parking
     brake released, while the open-loop prediction of the inputs actually sent since the move-off exceeds the
     measured speed by more than v_stand plus the E4 q975 of predicted - measured speed at that horizon),
     arrival (front within the C1 stopping bound of the route end);
  4. on a replan tick (every dt_r; an in-budget replan runs while a Body pulse is held, §2.2 "Pulses and
     replans"; only the blocking calls, the rig init, the start-up benchmark and the first solve, wait one
     tick, `deferred`, while a button is still down after this tick's input send): lane DP (P3
     `lanedp.lane_plan`, re-run at the start, when an intent completes or is dropped, when a lane-change window without an intent comes within the DP's own
     intent room, and when the ego leaves the route lanes), allowed area (P2 `lanegraph.AllowedArea`,
     rebuilt when the plan's reach leaves the raster or the route / intent changes), forecast and rules
     (P5), action set (P1 `actions`), the measured state propagated through every input already sent
     or to be held until the new plan's first input acts (P1 `rig.step`, §2.3.6 "Delay and drift"),
     and the search (P4 `search.Searcher.solve`, anytime, clock budget dt_r - t_io, work budget
     budget_rows);
  5. the plan's input for the current time: the decision step is dt_r (Plan.dt), plan step k holds its
     inputs over the whole step [t0 + k dt_r, t0 + (k+1) dt_r), sent t_d earlier, on every tick inside it
     (§2.3.3); u is the continuous level of the plan (P1 `steer_input`, |u| <= u_lim); a step with
     |u| > u_cov(v) is logged `extrapolated` with |u|/u_cov (drive log `extrapolated`, and per plan
     `plan_extrapolated`, §2.3.1 L4); a normal brake level is a law, commanded each tick as
     min(pedal, P1 `actions.normal_brake`) at the state where the command takes effect (the read state
     propagated through the sent commands, §2.3.3 rd20); through `bridge.set_axes` only, after the arcade
     mapping (below);
  6. Body at the end of the tick, after its last input send (`Body.observe` takes the tick's first read,
     before any input send, for the applied check of the last pulse, rd13): blinkers from `Plan.blinker`,
     parking brake from the arcade mapping, engine on, lights `low`, hazard off (§3.7 "Hazard", rd14; a
     move-off releases PARK_HOLD only once the hazard is observed off). A toggle is a pulse,
     `bridge.press(name, T_frame,max)`, released by the bridge at its first pump at least T_frame,max after
     the press. A pulse starts only when the next tick's first read comes at least T_frame,max after it
     (else one tick later; no starvation), so that read sees it applied and the next input send releases it;
  7. one drive-log row (P6 `drivelog`).

Replan period (§2.3.6 rule (b), §4.1 "dt_r, search budget", E11, rd36, rd49; `ReplanTiming`): dt_r is the
smallest multiple of dt for which the p99 of t_over + minimum search fits in every case of T_near's definition
(t_over: the per-replan work outside the search's rows; the minimum search: its rows of items 5(a) and 5(d),
SearchStats t_dive_s + t_near_s). It is measured at start-up by a benchmark on rd49's three free problems built
from the live state on the route's lane (in C and in a committed move at v_truck_max, a move-off's first
in-motion root; `_bench_cases`) and re-measured online at every replan in motion; a change takes effect at a
replan. rd49: a replan whose root stands under PARK_HOLD (`_rest_hold`, every command until the new plan acts
PARK_HOLD) has no deadline: it runs through the rd44 gate like the first solve, and it is no sample.
budget_rows = floor((dt_r - t_over p99) / c_row), c_row the kernel's p99 cost per full-row equivalent
(`Searcher.row_cost_s`). The measurement is per process (one machine): every Drive shares it. Deterministic sim
runs pass a fixed (dt_r, budget_rows) measured by P4's micro-benchmark and stop at budget_rows only (no clock
budget).

Area handover (§2.3.8): with `DriveTask.stop_at_end` the route end s_h gets a permanent stop wall in the
RuleSet (the front's wall, like a C6 red wall), and a lay-by entry off a road item is signalled as a turn
to the area's side (`entry_turn`: a TurnSpec at s_h, so rules.turn_signal switches the indicator on 3.0 s
of travel before it).

Area mode (rd47, §2.3.8, §3.6): `DriveTask("area", None, goal)` drives P4a's `search_area.AreaSearcher`
(`_AreaSearch`: solve / fallback / last_stats) on P2's AllowedArea(mode="area"), built once from the static
patch rd61 names (roadjoin.prefab_patch's paved areas and kept solids of every prefab holding a point of the
footprint or the goal, the lanes near the square; no vehicles, no learned contacts; `_ensure_area_mode`). The
problem has mode "area", no togo, the command pipe at p.actions.dt, v_allow constant at min(nav_speed_limit
now, 25 m/s) and no stop walls, the measured mark phase (`_mark_track`, P4a's `_mark_phase`) and the plan in
effect as incumbent (its steps at dt); the inflation carries (dt_r/dt)·e_int(v, dt). The first solve (no plan
yet) runs through the rd44 gate without a budget. Arrival: standing, and the search's found, complete plan
stands at rest (its at-goal hold); the mark: both reference points measured over it. An area drive in a
process whose timing holds no area sample, or only road cases, benchmarks ReplanTiming.AREA (the area problem
solved at budget 0 from the live root); a road drive likewise its three cases after an area drive; dt_r is
never lowered. An area replan in motion is no rule (b) sample (AreaStats reports no minimum search).

The plant test at an E8 expiry (rd63, §2.7): `plant_follows(t_ref)` is rd40's inequality from the measured
state at t_ref through the inputs sent since, for P9b's expiry check; one reference is tracked per tick.

Intents (§2.3.7): the DP creates them; the executor searches with the intent hypothetically (not
committed, t_signal_on None: the search takes t_on = t0); a plan with intent_status "committed" switches
the indicator on now (Plan.blinker carries the side) and commits the intent, whose t_signal_on becomes the
clock time at which telemetry first shows the lever (World.blinker_since). "completing" with the whole
footprint in the target lane, or "dropped", ends the intent; Plan.blinker then carries the rules signal
(off on a plain road, within one replan, ≤ 0.5 s, R79 §5.6.4.6.8.1) and the DP is re-run from the
current lane. The allowed area includes the target lane from the time the intent exists (built with a
committed copy, since lanegraph adds the target lane only for committed intents): with t_on = t0 the
search cannot start a lateral move within T_signal,min of now, so a pending plan stays in its lane.

Arcade plant mapping (§2.3.1, docs/notes.md):
  * at a standstill (|v| ≤ E5 v_stand) a brake command is not sent; the rig is held by the parking brake
    (PARK_HOLD), because a brake pedal held at a standstill selects reverse;
  * if telemetry shows g = -1 at a standstill while reverse is not identified, the brake is released at
    once and the brake time that produced it is logged as an E5 bound on t_rev (event `timing`);
  * the parking brake is released when the plan applies throttle.

Route under the rig (`plan_route`, `lead_in`): the node route starts at the exit node of the ego's lane item
(a road lane or a prefab branch); the lane DP's lead-in is that one item, so the spans are extended
backwards (DEVIATION P6-D2: the DP span from rig_back behind the reference point; DEVIATION P6-D3: whole
predecessor lanes from the LaneBook when the rig's rear is still on the previous item), so the allowed
area holds the whole inflated footprint at t0. Where lanes overlap (a merge inside a prefab) the ego's lane
is the route lane that contains the rear-axle point (`_ego_ref`), so the DP is not re-run onto a branch the
trailer is not on.
OPEN FACT P6-OF-dp-start (left open): the leg's lane DP is solved twice at start-up,
in `plan_route` and again in the Drive's first `_lane_dp`, and the second cannot reuse the first: their DP
starts come from two projections of the same pose, 1.7 cm apart on S1 (plan_route: the ego lane's line,
rescaled by the node-to-node item length, -(1 - frac)·L_item - rig_back; the Drive: footprint_route_s on the
route frame, ego_s[0] - rig_back), so the results differ (first span s0, lex T). The duplicate (3.1 s on S1)
runs at rest on PARK_HOLD, off the real-time path; one convention would be a behaviour change.

Provenance (U1, §4): T_loop (§4.1 "T_loop", M: 0.031 s, E1 logs), dt = max(T_loop, t_d) (§4.1 "dt", R),
dt_r and budget_rows by rule (b) (§4.1 "dt_r, search budget", M; Q_RT = 0.99 is the rule's p99),
the E4 speed-error quantiles (I), the raster error bound
(1/2 + 1/sqrt 2)·cell (lanegraph.AllowedArea docstring, P), R79 / legal limits (L, contracts), every model
value from ident (I). Computation-only numbers are marked "computation": they change cost, never the
plan (raster square size, DP re-run triggers). No gains, no PID, no tracker.
"""
from __future__ import annotations

import copy
import dataclasses
import inspect
import bisect
import math
from dataclasses import dataclass, field

import numpy as np

from . import actions as ACT
from . import rig as RIG
from .body import forbidden
from .contracts import (ActionSet, BodyCommand, DriveStatus, DriveTask, GoalSpec, Intent, LaneRef,
                        LaneSpan, LegalLimits, LonLevel, R79Limits, SearchProblem, STATE_DIM, TurnSpec)

__all__ = ["Drive", "plan_route", "entry_turn", "T_LOOP", "ReplanTiming", "shared_timing", "InputsDisabled",
           "SearchReportMissing", "SignalUnobserved"]

# §4.1 "T_loop" (M): median telemetry write_tick_ms step of the E1 logs = 0.031 s (§2.3.3). OPEN FACT
# (reported): no ident loader exposes it; E11 re-measures it at runtime (logged as `t_loop_meas`).
T_LOOP = 0.031
# §2.3.6 rule (b) / §4.1 "dt_r, search budget" (M): dt_r fits the p99 of t_over + minimum search (rd36, rd49).
Q_RT = 0.99
# P: the sample count from which the empirical p99 lies below the sample maximum (ceil(1 / (1 - 0.99))); the
# start-up benchmark takes this many samples per candidate multiple while the rig stands.
N_BENCH = math.ceil(1.0 / (1.0 - Q_RT) - 1e-9)       # 1e-9: float guard (P) -> 100
# DEPRECATED, not used by the executor: the fixed multiple of the first draft (dt_r = 2·dt, from P4's S1
# measurement). Kept only because P3 reads it (lanedp._Timing e_drift, tests/p3/p3_helpers.py);
# reported for P3 to read the measured dt_r (shared_timing(dt).dt_r(), or ActionSet.dt_r) instead.
REPLAN_STEPS = 2
LEGAL = LegalLimits()
R79 = R79Limits()
IX, IZ, IPSI, ITH, IDE, IV, IG, IUT, IUB = range(STATE_DIM)


RASTER_ERR = 0.5 + 1.0 / math.sqrt(2.0)   # P: AllowedArea.clearance may be too small by this many cells


class InputsDisabled(RuntimeError):
    """A tick found `bridge.enabled` / `axes_enabled` off: the runner (P12) is their only writer (§2.2), so
    a driving tick without them is a wiring error, not a state the executor may repair."""


class SearchReportMissing(RuntimeError):
    """The search does not report what rule (b) of §2.3.6 measures (`last_stats.t_min_s`, `row_cost_s`)."""


class SignalUnobserved(RuntimeError):
    """§2.4.2 "A mapped signal missing from the feed" (rd34, OF36): `Drive.tick` raises it when the rig stands
    held at a route stop line closed only because its mapped signal is not in the ETS2LA semaphore feed (P5
    `rules.Rules.unobserved`). No timeout and no waiting: a gathered light appears on its first tick in range,
    so the leg ends at the line with S_SAFE_STOP(signal_unobserved) (P9b `drive_skills.signal_evidence`).
    `evidence`: {"prefab_uid", "semaphore_id", "semaphores": the feed's full list at that tick, ...} (the
    drivelog "signal_unobserved" record; drivelog module docstring); the three OF36 fields are also
    attributes. The tick has applied its inputs (the standing plan holds the rig) and written its log row."""

    def __init__(self, msg: str, evidence: dict) -> None:
        super().__init__(msg)
        self.evidence = dict(evidence)
        self.prefab_uid = self.evidence.get("prefab_uid")
        self.semaphore_id = self.evidence.get("semaphore_id")
        self.semaphores = self.evidence.get("semaphores")


class ReplanTiming:
    """§2.3.6 rule (b), §4.1 "dt_r, search budget" (M), E11: the replan period and the work budget.

    A sample is t_over + t_min of one replan (rd36, rd49), both on the search clock: t_over = every piece of
    per-replan work from the state read to the control write apart from the search's rows (the drive log's
    t_over), t_min = the minimum search's rows (items 5(a) and 5(d): SearchStats t_dive_s + t_near_s; a search
    that reports only t_min_s, items 5(a), 5(b), 5(d) with its setup, gives that, and t_over then excludes the
    whole solve). Samples are kept per multiple k of dt in use (the search's cost depends on dt_r through
    N = T_h / dt_r) and per case (rd49: the near part's length depends on the case of T_near's definition) as
    counts per bin j = ceil(sample / dt) (exact for the rule, O(1) per sample). k fits when the empirical p99 of
    every case sampled at k is <= k·dt (below N_BENCH samples that is the maximum, so a bound above).
      * start-up (`benchmark`): rd49's E11 problems, one per case (CASES: in C at v_truck_max, a committed move
        at v_truck_max, a move-off's first in-motion root), at k = 1, 2, ... until one fits; between a failing
        k and its p99 bin j only the multiples k+1 .. j-1 need a test, since j fits (the cost falls as dt_r
        grows, §2.3.6);
      * online (`add` at the k in use, case ONLINE): every replan in motion; a k whose p99 over every sample
        at it (the start-up cases' and the online ones pooled, `p99_pooled`, so that one outlier among them does
        not move it) no longer fits grows to that p99 bin. dt_r never shrinks online: samples at k say nothing
        about a smaller multiple.
        rd49: a replan whose root is at rest under PARK_HOLD has no deadline and is no sample (counted in
        `n_rest`); the deadline starts at the first root in motion.
    budget_rows = floor((dt_r - t_over) / c_row): t_over the p99 of every online t_over sample (the caller's
    t_io before the first), c_row = the search kernel's p99 seconds per full-row equivalent
    (`Searcher.row_cost_s`); unmeasured -> 0 (the minimum search only).
    `fixed=(dt_r, budget_rows)`: deterministic sim / tests, values from P4's micro-benchmark.
    `report(k)`: the read-only summary the runner stores in its E11 gate record (P12)."""

    CASES = ("in_C", "move", "move_off")        # rd49 (A), (B), (C)
    ONLINE = "online"
    # rd47 area drives (P6): the start-up sample of an area drive in a process with no measurement (no route,
    # so rd49's road problems cannot be posed): t_over + the area search's minimum (its solve at budget 0 from
    # the live root: the root, the deadline checks, the fallback). A road drive still measures CASES.
    AREA = "area"
    # rd49 (B) is measured provisionally: the road search has no move mode yet (P4: every intent plan reports
    # intent_status "pending"), so the "move" case measures keep-mode recentring across one lane width under
    # the intent's area and u_J levels; it measures the R79 move once P4 lands move mode (no change here)
    PROVISIONAL = ("move",)

    def __init__(self, dt: float, fixed: tuple | None = None) -> None:
        self.dt = float(dt)
        self.fixed = None if fixed is None else (float(fixed[0]), int(fixed[1]))
        self.bins: dict[tuple[int, str], dict[int, int]] = {}      # (k, case) -> {bin j: count}
        self.k: int | None = None
        self.row_cost: float | None = None
        self.n = 0
        self.n_rest = 0                          # rd49: at-rest replans (no deadline, not sampled)
        self._t_over: list[float] = []           # online t_over samples, sorted

    @property
    def deterministic(self) -> bool:
        return self.fixed is not None

    def dt_r(self) -> float | None:
        if self.fixed is not None:
            return self.fixed[0]
        return None if self.k is None else self.k * self.dt

    @staticmethod
    def _p99(b: dict | None) -> int | None:
        if not b:
            return None
        n = sum(b.values())
        need = n - int(math.floor(n * (1.0 - Q_RT) + 1e-9))          # 1e-9: float guard (P)
        c = 0
        for j in sorted(b):
            c += b[j]
            if c >= need:
                return j
        return max(b)

    def p99_bin(self, k: int, case: str | None = None) -> int | None:
        """The p99 bin of `case` at multiple k; case None: the largest over every case sampled at k."""
        if case is not None:
            return self._p99(self.bins.get((int(k), case)))
        js = [self._p99(b) for (kk, _c), b in self.bins.items() if kk == int(k) and b]
        return max(js) if js else None

    def p99_pooled(self, k: int) -> int | None:
        """The p99 bin of every sample at multiple k, the cases pooled (the online growth test)."""
        pool: dict[int, int] = {}
        for (kk, _c), b in self.bins.items():
            if kk == int(k):
                for j, n in b.items():
                    pool[j] = pool.get(j, 0) + n
        return self._p99(pool)

    def fits(self, k: int) -> bool:
        j = self.p99_bin(k)
        return j is not None and j <= k

    def has_cases(self, cases) -> bool:
        """Every case of `cases` has a start-up sample at some multiple."""
        got = {c for (_k, c), b in self.bins.items() if b}
        return all(c in got for c in cases)

    def sample(self, k: int, t_over: float, t_min: float, case: str = ONLINE) -> None:
        x = float(t_over) + float(t_min)
        if not (math.isfinite(x) and x >= 0.0):
            return
        j = max(1, int(math.ceil(x / self.dt - 1e-9)))                # 1e-9: float guard (P)
        b = self.bins.setdefault((int(k), str(case)), {})
        b[j] = b.get(j, 0) + 1
        self.n += 1

    def add(self, t_over: float, t_min: float, row_cost: float | None, *, at_rest: bool = False) -> None:
        """One online sample at the multiple in use; grows dt_r when its p99 no longer fits. at_rest (rd49):
        the replan's root stood under PARK_HOLD, so it had no deadline: not a sample."""
        if self.fixed is not None or self.k is None:
            return
        if at_rest:
            self.n_rest += 1
            return
        self.sample(self.k, t_over, t_min, self.ONLINE)
        if math.isfinite(float(t_over)) and float(t_over) >= 0.0:
            bisect.insort(self._t_over, float(t_over))
        self._row(row_cost)
        j = self.p99_pooled(self.k)
        if j is not None and j > self.k:
            self.k = j

    def t_over_p99(self) -> float | None:
        """p99 of the online t_over samples (the empirical quantile: the smallest sample with at least Q_RT of
        them at or below it), None before the first."""
        s = self._t_over
        if not s:
            return None
        i = len(s) - int(math.floor(len(s) * (1.0 - Q_RT) + 1e-9))     # 1e-9: float guard (P)
        return s[min(max(i, 1), len(s)) - 1]

    def _row(self, row_cost) -> None:
        if row_cost is not None and math.isfinite(float(row_cost)) and float(row_cost) > 0.0:
            self.row_cost = float(row_cost)

    def benchmark(self, run, n: int, k_max: int | None = None) -> int:
        """Start-up measurement. `run(k)` solves rd49's problems at dt_r = k·dt with no budget (the minimum
        search) and returns (samples, row_cost), samples = [(case, t_over, t_min), ...] (one per case of
        CASES; a plain (t_over, t_min, row_cost) is one sample of case "in_C"); n runs per tested multiple.
        Returns the number of run() calls.
        The fit predicate (every case's p99(k) <= k·dt) is monotone in k (no case's cost rises with dt_r
        while k·dt does), and a multiple that fails with p99 bin j (the largest over its cases) makes j
        fit; so the smallest fitting multiple is found by bisection between the failing multiple and j.
        Bound: k <= k_max, the largest multiple whose start-up requirement (§2.3.6 "Delay and drift")
        holds - above it the problem is infeasible whatever the search costs, so a p99 bin above k_max ends
        the benchmark there. At most n·(1 + ceil(log2 k_max)) runs (with n = N_BENCH, the count a p99
        estimate needs)."""
        if self.fixed is not None:
            return 0
        k_prev = self.k                            # a second benchmark (other cases) never lowers dt_r
        calls = [0]

        def measure(k: int) -> bool:
            for _ in range(n):
                got = run(k)
                calls[0] += 1
                if len(got) == 3 and not isinstance(got[0], (list, tuple)):
                    samples, rc = [("in_C", got[0], got[1])], got[2]
                else:
                    samples, rc = got
                for case, t_over, t_min in samples:
                    self.sample(k, t_over, t_min, case)
                self._row(rc)
            return self.fits(k)
        if measure(1):
            self.k = max(1, k_prev or 0)
            return calls[0]
        hi = int(self.p99_bin(1))                  # fits (monotonicity)
        if k_max is not None and hi > k_max:
            self.k = max(hi, k_prev or 0)          # the requirement fails there: reported, nothing tuned
            return calls[0]
        lo = 2
        while lo < hi:
            mid = (lo + hi) // 2
            if measure(mid):
                hi = mid
            else:
                lo = mid + 1
                hi = max(lo, min(hi, int(self.p99_bin(mid))))
        self.k = max(hi, k_prev or 0)
        return calls[0]

    def budget_rows(self, dt_r: float, t_io: float) -> int:
        """floor((dt_r - t_over) / c_row), t_over the online p99 (`t_over_p99`), the caller's t_io before the
        first online sample; 0 without a measured row cost (the minimum search only)."""
        if self.fixed is not None:
            return self.fixed[1]
        c = self.row_cost
        if c is None:
            return 0
        to = self.t_over_p99()
        to = float(t_io) if to is None else to
        return max(int(math.floor(max(float(dt_r) - to, 0.0) / c)), 0)

    def report(self, k: int | None = None) -> dict:
        """Read-only summary at multiple k (None: the k in use), for the runner's E11 gate record (P12):
        k, dt_r, per case its sample count and p99 bin at k, the binding case (the largest p99 bin at k),
        t_over_p99, n_rest, the provisionally measured cases, deterministic."""
        k = self.k if k is None else int(k)
        cases = {}
        area = (self.AREA,) if any(c == self.AREA for (_k, c) in self.bins) else ()
        for c in self.CASES + area + (self.ONLINE,):
            b = self.bins.get((k, c)) if k is not None else None
            cases[c] = {"n": int(sum(b.values())) if b else 0, "p99_bin": self._p99(b)}
        got = [(v["p99_bin"], c) for c, v in cases.items() if v["p99_bin"] is not None]
        return {"k": k, "dt_r": self.dt_r() if k is None or k == self.k else k * self.dt, "cases": cases,
                "binding": max(got)[1] if got else None, "t_over_p99": self.t_over_p99(),
                "n_rest": int(self.n_rest), "provisional": list(self.PROVISIONAL),
                "deterministic": self.deterministic}


class _AreaSearch:
    """An area-mode Drive's search (rd47, §3.6): P4a's search_area.AreaSearcher through its frozen interface
    (solve(p, t_start) at the search clock, fallback(p), last_stats), in the road searcher's call shape. P4's
    Searcher delegates area solves too, but neither its fallback nor its last_stats does (reported)."""

    def __init__(self, area, clock) -> None:
        self.area, self.clock = area, clock
        self.row_cost_s = None

    @property
    def last_stats(self):
        return self.area.last_stats

    def solve(self, p):
        return self.area.solve(p, float(self.clock.now()))

    def fallback(self, p):
        return self.area.fallback(p)


_TIMING: dict = {}


def shared_timing(dt: float) -> ReplanTiming:
    """The process's E11 measurement for decision step dt (one machine, one process; every Drive)."""
    key = float(dt)
    if key not in _TIMING:
        _TIMING[key] = ReplanTiming(key)
    return _TIMING[key]


def _get(o, name, default=None):
    if o is None:
        return default
    if isinstance(o, dict):
        return o.get(name, default)
    return getattr(o, name, default)


def _fwd(psi):
    return np.array([-math.sin(psi), -math.cos(psi)])


# OF39 (rd54, §2.3.8): the HUD prompts (mission.screens values, §2.6.1) whose first tick the drive log records
# against the spawn points of the types the prompt belongs to (ts-map TsSpawnPointType, §2.3.8 "Source of the
# spawn-type meanings": 3 gas; 13 company; 2/19/20 unload easy/medium/hard, 25 long trailer). HUD_DELIVER comes
# up at the company point and at an unload spot (§2.6.2 S_DELIVER: "spawn type 13 and unload spots");
# HUD_SKIP_PARK (跳过泊车, the advisor's prompt at an unload spot, which deliver.py accepts as the delivery
# prompt) is the unload prompt.
SPAWN_UNLOAD = (2, 19, 20, 25)
PROMPT_SPAWN_KINDS = {"HUD_REFUEL": (3,), "HUD_DELIVER": (13,) + SPAWN_UNLOAD, "HUD_SKIP_PARK": SPAWN_UNLOAD}
_NOT_READ = "NOT_READ"                # mission.screens.NOT_READ: no screen read this tick


def _psi_of(u) -> float:
    """The heading psi (rig.py convention, forward = (-sin psi, -cos psi)) of a world direction u."""
    return math.atan2(-float(u[0]), -float(u[1]))


def _level(name, thr, brk, park, normal=True) -> LonLevel:
    return LonLevel(name, float(thr), float(brk), bool(park), bool(normal))


# =====================================================================================================
# route at the start of a drive (used by the mission's drive skill and the tests)
# =====================================================================================================

def ego_lane(book, X, geom) -> tuple:
    """(LaneGeom, LaneRef) of the lane under the ego's rear-axle point (§2.5 lane match), or (None, None)."""
    from .world import match_lanes
    x, z, psi = float(X[IX]), float(X[IZ]), float(X[IPSI])
    c = np.array([x, z])
    f = _fwd(psi)
    r = np.array([math.cos(psi), -math.sin(psi)])
    hw = float(geom.w) / 2.0
    box = np.array([c + f * geom.tractor_front - r * hw, c + f * geom.tractor_front + r * hw,
                    c - f * geom.tractor_rear + r * hw, c - f * geom.tractor_rear - r * hw])
    g, _occ = match_lanes(c, box, psi, book.near(x, z), occupied=False)   # only the primary is used
    return (g, g.ref) if g is not None else (None, None)


def rig_back(X, geom) -> float:
    """Length of route needed behind the reference point: the rig's rear footprint extent along the
    heading plus e_max (≥ the inflation, the §2.3.6 start-up requirement) plus the clearance error bound and
    one footprint sample spacing (P), so C1 holds at the rear when the spans start there."""
    from .lanegraph import W, raster_cell
    cell = raster_cell(W, float(geom.w))
    pts = RIG.footprint_points(np.asarray(X, float)[None], geom, cell)[0]
    f = _fwd(float(X[IPSI]))
    back = float(np.max(-(pts - np.array([float(X[IX]), float(X[IZ])])) @ f))
    e_max = (W - float(geom.w)) / 2.0
    return max(back, 0.0) + e_max + (RASTER_ERR + 1.0) * cell


def plan_route(md, X, geom, book, goal_nodes, goal: GoalSpec, limits, steer, *, sigma_T=math.inf,
               v_traffic=None):
    """A leg planned from a route: P3's lane-aware routing loop `lanedp.plan_route` (§2.4.4; P2 `routing.route_time`,
    least time, from the exit node of the ego's lane item to `goal_nodes`, then the lane DP from the ego's lane,
    routing around the items where no lane plan can be made, rd10). Returns (LaneRoute, intents, ego_ref, ego_s),
    the route a LanePlanFailure when no route-around plans either, or None (no ego lane, or no node route).
    ego_s = minus the remaining length of the ego's item (the item is the DP's lead-in). `steer` is the loop's
    steering model: its a_y,valid band table (`routing.ay_bands`, rd27) gives routing's and the DP's curve speeds
    (`routing.v_curve`). Re-planning lanes on a fixed route (Drive's in-leg replan) stays `lane_plan`."""
    from . import ident, lanedp
    from .lanegraph import item_length
    g, ref = ego_lane(book, X, geom)
    if g is None:
        return None
    if ref.kind == "road":
        r = md.roads[ref.item]
        fwd = bool(g.key[2]) if len(g.key) > 2 else (g.forward is not False)
        n_exit, n_entry = (r.b, r.a) if fwd else (r.a, r.b)
    elif ref.kind == "prefab" and len(g.key) > 2:
        # a prefab lane (junction): its branch's entry and exit nodes (lanedp accepts a prefab lead-in)
        pf = md.prefabs[ref.item]
        br = book.lg.branches(pf)[int(g.key[2])]
        n_entry, n_exit = md.prefab_node_uid(pf, br.start), md.prefab_node_uid(pf, br.end)
    else:
        return None
    d_exit = md._exit_dir(md.nodes[n_exit], ref.item)
    s, _, _, _ = g.line.project(np.array([[float(X[IX]), float(X[IZ])]]), extend=True)
    frac = min(max(float(s[0]) / max(g.line.s_end, 1e-300), 0.0), 1.0)
    L_item = item_length(md, n_entry, n_exit, ref.item)
    ego_s = -(1.0 - frac) * L_item
    # the DP's spans start at ego_s: start them behind the rig's rear so the allowed area holds the whole
    # inflated footprint (rig_back_s, DEVIATION P6-D2), not before the lead-in item's start
    ego_s = max(ego_s - rig_back(X, geom), -L_item)
    # geom: the run's RigGeometry (E7 dims when the runner has them), so the DP's e_max = (W - w)/2 uses the
    # measured w, not lanedp's legal-width fallback (§2.3.4)
    try:
        route, intents = lanedp.plan_route(md, [(n_exit, d_exit, 0.0)], set(goal_nodes), ref, ego_s, limits,
                                           v_traffic or (lambda rf, ss: math.inf), sigma_T, goal, geom=geom,
                                           models=(ident.load_longitudinal(), steer))
    except ValueError as e:
        if str(e) != "no route to the goal":            # lanedp.plan_route's statement: no node route at all
            raise
        return None
    return lead_in(route, book, X, geom), intents, ref, ego_s


def _book_lane(book, span: LaneSpan):
    """The LaneBook lane (P5 world, P2 geometry) a route span lies on: same LaneRef, nearest centreline
    (parallel prefab branches share a LaneRef; the span's own points select the branch)."""
    cands = [g for g in book.item_lanes(span.ref.item) if g.ref == span.ref]
    if not cands:
        return None
    c = np.asarray(span.centre, float)

    def dist(g):
        _, lat, _, inside = g.line.project(c, extend=False)
        return float(np.max(np.abs(lat))) if np.any(inside) else math.inf
    g = min(cands, key=dist)
    return g if math.isfinite(dist(g)) else None


def _fit(g, pts: np.ndarray) -> float:
    """How far the footprint points over lane g stick out of its band (max |lat| - W/2 over the points whose
    foot lies on g); inf when none does."""
    inside, s, lat = g.contains(pts)
    _, _, _, on = g.line.project(pts, extend=False)
    if not np.any(on):
        return math.inf
    return float(np.max(np.abs(lat[on]) - g.width_at(s[on]) / 2.0))


def lead_in(route, book, X, geom):
    """`route` with spans prepended over the lanes the rig still occupies behind the lane DP's lead-in item
    (DEVIATION P6-D3). The DP's spans start at most one item behind the ego's exit node (lanedp clamps
    ego_s to the lead-in item), so a rig whose rear is still on the previous item (a prefab or a short
    road behind it) has part of its footprint outside every span, and the allowed area (built from the
    spans, §2.3.4) violates C1 at t0. The prepended spans are the LaneBook predecessors of the first span's
    lane (P5 world / P2 lanegraph geometry; at a junction the predecessor whose band holds the footprint),
    whole lanes (item granularity, like the DP's own lead-in item) until rig_back behind the reference point
    is covered; no lane change, no stop or turn there. Each prepended span carries its lane's e_map over the
    stretch it covers (P2 `LaneGraph.span_e_map`, §2.3.4)."""
    if route is None or not route.spans:
        return route
    from .world import RouteGeo
    X = np.asarray(X, float)
    s_ref = float(RouteGeo(route).project(X[None, :2])[0][0])
    sp0 = route.spans[0]
    deficit = float(sp0.s0) - (s_ref - rig_back(X, geom))
    if not deficit > 0.0:
        return route
    g = _book_lane(book, sp0)
    if g is None:
        return route
    from .lanegraph import W, raster_cell
    pts = RIG.footprint_points(X[None], geom, raster_cell(W, float(geom.w)))[0]
    pre: list[LaneSpan] = []
    s_end, left = float(sp0.s0), deficit
    v0 = float(np.asarray(sp0.v_prior, float)[0])
    while left > 0.0:
        preds = book.predecessors(g)
        if not preds:
            break
        g = min(preds, key=lambda h: _fit(h, pts))
        ln = g.line
        use = ln.length                      # the whole predecessor lane (item granularity, as the DP lead-in)
        P = ln.p
        sP = ln.s
        _, tg = ln.at(np.minimum(sP, ln.s_end - 1e-9))
        width = g.width_at(sP)
        vp = np.interp(sP, ln.s, np.asarray(g.v_prior, float)) if g.v_prior is not None and             np.size(g.v_prior) == len(ln.p) else np.full(len(P), v0)     # no prior: the span's own (D)
        sp = LaneSpan(g.ref, s_end - use, P, width, np.arctan2(tg[:, 1], tg[:, 0]), vp,
                      {"left": None, "right": None}, sp0.traffic, e_map=math.nan)
        # a map lane: its §2.3.4 representation error over the stretch the span covers (P2, M/D)
        pre.insert(0, dataclasses.replace(sp, e_map=float(book.lg.span_e_map(sp))))
        s_end -= use
        left -= use
    if not pre:
        return route
    return dataclasses.replace(route, spans=pre + list(route.spans))


def entry_turn(route, goal: GoalSpec | None):
    """§2.3.8 "Signal": a lay-by entry is signalled as a turn (StVO §9(1) sentence 1; HC r.103), indicator to
    the area's side from 3.0 s of travel before s_h. Returns `route` with a TurnSpec("turn", side, s_h, s_h)
    appended (rules.turn_signal then gives the R79 3.0 s lead and keeps it on while the front is short of
    s_h, i.e. until the area-mode skill takes over), or `route` unchanged:
      * only where the lane route ends on a road item (a lay-by: s_h is the polygon edge at the near-side
        lane). A prefab area's lane route ends inside the prefab, and its entry branch is already a TurnSpec
        of the route (P2);
      * the side is the sign of the goal region's centroid offset from the last span's centreline (world
        Polyline convention, + = right of travel); a goal without a polygon or pose has no side: unchanged."""
    if route is None or not route.spans or goal is None:
        return route
    sp = route.spans[-1]
    if sp.ref.kind != "road":
        return route
    if goal.polygon is not None and len(np.asarray(goal.polygon)):
        q = np.asarray(goal.polygon, float).reshape(-1, 2).mean(axis=0)
    elif goal.pose is not None:
        q = np.array([float(goal.pose[0]), float(goal.pose[1])])
    else:
        return route
    from .world import Polyline
    try:
        lat = float(Polyline(sp.centre, sp.s0).project(q[None], extend=True)[1][0])
    except ValueError:                       # a degenerate span polyline
        return route
    if not (math.isfinite(lat) and lat != 0.0):
        return route
    s_h = float(route.length)
    if any(t.kind == "turn" and t.s_branch == s_h for t in route.turns):
        return route
    ts = TurnSpec("turn", "right" if lat > 0.0 else "left", s_h, s_h)
    return dataclasses.replace(route, turns=list(route.turns) + [ts])


_MISS = object()


class SteerBands:
    """rig.RigSteering with `a_y_valid_at` memoised per speed band (computation only, exact): a_y,valid is
    piecewise constant on the identified bands (rig._IdentRig.a_y_valid, searchsorted side="left" on the
    band upper edges), so one evaluation per band of the union of every rig's edges reproduces it. The
    search tabulates a_y,valid on a fine speed grid each solve; the plain RigSteering costs ~40 us a call.
    A Python float (the search's scalar calls) finds its band by bisect_left on the edges as a list, the same
    index as np.searchsorted(side="left") (NaN: the end, as numpy orders it), without numpy's scalar overhead."""

    def __init__(self, rs) -> None:
        self.rs = rs
        rigs = getattr(rs, "rigs", None) or []
        self._edges = np.unique(np.concatenate([np.asarray(r.ay_hi, float) for r in rigs])) if rigs else None
        self._edges_l = self._edges.tolist() if self._edges is not None else None
        self._memo: dict = {}

    def __getattr__(self, name):
        if name in ("rs", "_edges", "_edges_l", "_memo"):
            raise AttributeError(name)
        return getattr(self.rs, name)

    def a_y_valid_at(self, v):
        if type(v) is float and self._edges_l is not None:
            x = abs(v)
            j = bisect.bisect_left(self._edges_l, x) if x == x else len(self._edges_l)
            got = self._memo.get(j, _MISS)
            if got is _MISS:
                got = self._memo[j] = self.rs.a_y_valid_at(v)
            return got
        if self._edges is None or np.ndim(v):
            return self.rs.a_y_valid_at(v)
        j = int(np.searchsorted(self._edges, abs(float(v)), side="left"))
        if j not in self._memo:
            self._memo[j] = self.rs.a_y_valid_at(float(v))
        return self._memo[j]

    def refresh(self) -> None:
        self.rs.refresh()


# =====================================================================================================
# Drive
# =====================================================================================================

@dataclass
class _Sent:
    t: float                    # clock time of the set_axes call
    steer: float
    thr: float
    brk: float
    park: bool
    law: bool = False           # a scheduled (not yet sent) normal brake level: brk is its pedal, commanded as
    #                             actions.normal_brake at the state where it takes effect (§2.3.3 rd20, _law_brake)


@dataclass
class TickInfo:
    """What the last tick decided (read by the tests' sim recorder and the drive log)."""
    t: float = math.nan
    replan: bool = False
    status: str = ""
    why: str = ""
    plan: object = None
    cmd: tuple = (0.0, 0.0, 0.0)
    level: str = ""
    compute_s: float = 0.0
    t_io: float = 0.0
    budget_s: float = 0.0
    budget_rows: int | None = None
    t_min_s: float | None = None
    e_map: float | None = None
    dt_r: float | None = None
    extrapolated: float | None = None     # |u|/u_cov of the input sent this tick when |u| > u_cov (§2.3.1 L4)
    deferred: bool = False                # a toggle button was down at the tick start: no computation (§2.2)
    emergency: bool = False
    binding: str = ""
    intent_status: str = "none"
    blinker: str = "off"
    planned_lane_changes: int = 0
    notes: list = field(default_factory=list)
    # rd36 (§2.3.6 (b), E11) on replan ticks, s on the search clock: t_over = state read to control write minus
    # the search's rows, one-off start-up work (t_setup) excluded; t_rows = SearchStats t_dive_s + t_bnb_s +
    # t_near_s; t_min_rows = t_dive_s + t_near_s (the minimum search's rows); t_lanedp = the lane DP run here
    t_over: float | None = None
    t_rows: float | None = None
    t_min_rows: float | None = None
    t_lanedp: float | None = None
    t_setup: float | None = None
    # rd49: this replan's root stood under PARK_HOLD (Drive._rest_hold), so it had no deadline and is no rule (b)
    # sample (ReplanTiming.add at_rest)
    no_deadline: bool = False
    # rd66 (§2.3.6 item 5 (b)): the replan's plan is the anchored incumbent (verified at an earlier root, not
    # re-verified at this one), and the root time it was verified at; P4's SearchStats anchored / anchor_t0 (set by
    # Searcher.solve and Searcher.fallback); None when the search reports neither
    anchored: bool | None = None
    anchor_t0: float | None = None
    # rd66 diagnostic (why the previous anchor was not a candidate (P4's anchor_drop: "box",
    # "walls", "occupancy", "lane", "grid", "expired", "dt", "mode"; "" when it was, or there was none)
    anchor_drop: str | None = None
    # P11 S12 (§1.2 A-RT, drivelog `fallback`): the input sent (or held) at this tick is a fallback's: the plan in
    # effect has found = False (P4 Searcher.fallback, the no-plan tail), or the executor's own stop inputs (no
    # plan to follow); eff_plan_id the id of the plan whose step was sent (None: none)
    fallback: bool = False
    eff_plan_id: int | None = None
    # rd57 (§2.7 "Held time", P9b's E8 watchdog): the executed plan's (the one whose step was sent at this tick,
    # eff_plan_id) binding, its stop walls as (s, t_from, t_to, name) with P4's names ("light#i" for index i of
    # its rules' stop_walls, "goal" for the stop_at_end wall at the route end), and lead_observed: for a "lead" /
    # "follow" binding, whether a vehicle the plan's forecast held as a lead is in this tick's observed traffic
    # (None for any other binding). `binding` above is the newest plan's (unchanged).
    eff_binding: str = ""
    eff_walls: list | None = None
    lead_observed: bool | None = None


# the DriveStatus states that end a drive for its caller (the drive skill fails the leg on each, drive_skills
# LegDrive._tick): the Drive releases its buffers on them (Drive.release)
_ENDS = ("stuck", "offroad", "collision", "no_plan", "route_invalid")


class Drive:
    """§3.7 Drive (road mode). Keyword extensions: `searcher` (default `search.Searcher` with the identified
    models and the current-rig steering), `search_clock` (the clock the search budget is measured on;
    default ctx.clock; the deterministic sim tests pass the wall clock time.perf_counter), `timing` (a `ReplanTiming`;
    default the process's shared E11 measurement; deterministic sim tests and replays pass
    `ReplanTiming(dt, fixed=(dt_r, budget_rows))`), `drivelog` (a `drivelog.DriveLog`), `e6`
    (predict.load_e6() result), `sigma_T` (E8), `limits` (default ctx.limits)."""

    def __init__(self, ctx, task: DriveTask, *, searcher=None, drivelog=None, e6=None, sigma_T: float | None = None,
                 limits=None, search_clock=None, timing: ReplanTiming | None = None) -> None:
        from . import ident, predict
        from .world import WorldEstimator, bridge_tick_ms
        self.ctx = ctx
        self.task = task
        self.clock = ctx.clock
        self.bridge = ctx.bridge
        models = ctx.models
        self.longi, self.steer_id = models[0], models[1]            # §2.2: (longitudinal, steering)
        self.t_d = float(self.steer_id.delay)
        self.dt = ACT.decision_step(T_LOOP, self.t_d)
        # the run's timing (the runner's / harness's ctx.timing, or the caller's): no benchmark then; else this
        # process's shared measurement (one E11 start-up benchmark per process)
        if timing is None:
            timing = getattr(ctx, "timing", None)
        self.timing = timing if timing is not None else shared_timing(self.dt)
        # dt_r: the measured replan period from the first replan on (before it, only the raster square's
        # reach bound reads it: the smallest multiple, dt; computation only)
        self.dt_r = self.timing.dt_r() or self.dt
        self._dt_r_checked = None             # dt_r at which the start-up requirement was last evaluated
        self._e_map_last: float | None = None
        self._e_map_flagged = False
        self._setup_s = 0.0               # this tick's one-off start-up work (rig init, first lane DP / area)
        self._replanned = False
        self.standstill = ident.load_standstill()
        self.v_stand = float(self.standstill.v_max)
        self.e6 = e6 if e6 is not None else predict.load_e6()
        # E8 sigma_T (lane DP time resolution): not identified -> inf (no time difference is resolvable;
        # OPEN FACT, reported)
        self.sigma_T = math.inf if sigma_T is None else float(sigma_T)
        self.limits = limits if limits is not None else ctx.limits
        # OF8 rear detection range: only the live ETS2LA reader may raise the stored bound; the runner (P12)
        # sets ctx.persist_range from the traffic source (False in the sim and without a runner)
        # EgoState.t = the telemetry frame's own time (P5): the write_tick_ms source carries the frame's stamp
        # to the clock; every propagation of the measured state starts there (_replan). Live, the runner (P12)
        # passes the plugin's stamp clock shm.tick_ms as ctx.tick_ms (shm.Bridge has no tick_ms, and this
        # package never imports shm, §2.1); without it (the sim, the tests) the bridge's own source stands
        tick_src = getattr(ctx, "tick_ms", None)
        self.est = WorldEstimator(ctx.md, (self.longi, self.steer_id), ctx.clock,
                                  persist_range=bool(getattr(ctx, "persist_range", False)),
                                  rig_dims=getattr(ctx, "rig_dims", None),
                                  tick_ms=tick_src if callable(tick_src) else bridge_tick_ms(ctx.bridge))
        self.searcher = searcher
        self._own_searcher = searcher is None   # made by this Drive (_make_searcher): release() drops it
        self.search_clock = search_clock if search_clock is not None else ctx.clock
        self.dlog = drivelog
        self.route = entry_turn(task.route, task.goal) if task.stop_at_end else task.route
        self.goal = task.goal
        self.allow_reverse = bool(task.allow_reverse) and ACT.reverse_identified()
        self.intent: Intent | None = None
        self.intents: list[Intent] = []
        self.plan = None
        self.prev_plan = None
        self._eff_plan = None             # the plan whose step the last sent input is (its declared emergency)
        self._fb_sent = False             # the last sent input is a fallback's (TickInfo.fallback)
        # rd20 (P1): the route's chord grade per span ((s_lo, s_hi, grade) along the route, from the map's node
        # heights), cached per route; the T_frame,max fallback when Body has none (ident frame.json)
        self._rg_route = None
        self._rg: list = []
        self._frame_seed: float | None = None
        self._frame_seed_read = False
        self._frame_missing_logged = False
        self.plan_id = 0
        self.ticks = 0
        self.info = TickInfo()
        self.history: list[_Sent] = []
        self._hist_trim_t: float | None = None           # rd63: the oldest kept command's time after a trim
        self.area = None
        self._area_key = None
        self._area_c = None
        self.paved = None                     # road mode: the map's paved polygons around the rig (off-road)
        self._area_reach = None
        self._area_half = None                # rd69: the item area's virtual square (half) at the last replan
        self._area_ikey = None                # rd69: the intent (from_ref, to_ref) the item area holds
        self._ri_route = None                 # rd69: the route's items with their route-s ranges (_route_items)
        self._ri: list = []
        self.forecast = None
        self.steer = None                 # rig.RigSteering of the current rig (§2.3.1 L1)
        self.online = None
        self.online_e1 = None             # ident.OnlineE1 of this job (§2.3.1 L4)
        self._press_refused = False       # the previous tick refused Body a new pulse (_press_ok)
        self._hazard_wait = False         # a move-off held on PARK_HOLD until the hazard is observed off
        self._e1_t = None
        self.geom = None
        self._t_next_replan = -math.inf
        self._dp_due = True
        self._aborting = False
        self._held = False
        self._done = None
        self._brake_since: float | None = None
        self._rev_logged = False
        self._stuck_ref = None
        # rd63: the recent ticks' measured states (EgoState.t, X, mass, grade), kept as long as the command
        # history, and the one reference plant_follows tracks
        self._meas: list = []
        self._meas_trimmed = False
        self._plant_ref: dict | None = None
        self.replan_intervals: list[float] = []
        self.compute: list[float] = []
        self._t_last_replan = None
        self.lane_changes_done = 0
        self.events: list[tuple] = []
        self._last_world = None
        self._t_meas = math.nan                          # the time the last measured state describes (EgoState.t)
        self._b_sample = None             # (row_cost, at_rest, t_solve) of this tick's replan: its rule (b) sample
        self._t_loop_samples: list[float] = []
        self._last_wt = None
        self._last_v = 0.0
        # rd36 timing on the search clock (real live, wall time.perf_counter in the deterministic sim): tick start, one-off work
        self._tw0 = 0.0
        self._setup_w = 0.0
        self._lanedp_w = 0.0
        # rd34 (§2.4.2, OF36): the rules the current plan was made with (their `unobserved` walls), b_n of the
        # last replan (the logging window's stopping distance), and the passive semaphore log's state
        self._plan_rules = None
        self._b_n_last: float | None = None
        self._lights: dict = {}           # light key -> "reported" | "never" (resolved lights)
        self._sig_unrep: dict = {}        # light key -> (t, tick, d_route) first seen ahead and unreported
        self._pf_sems: dict = {}          # prefab uid -> semaphore ids of all its approaches
        self._sig_log_error = False
        self._sig_route = None            # the route whose lights the passive log indexes
        self._sig_stops: list = []
        self._sig_s: list = []
        self._sig_i = 0
        self.signal_unobserved: dict | None = None    # the evidence of the last SignalUnobserved raised
        # rd54 (OF39): the prompt the passive spawn log saw last (None: none up), and its one-time error flag
        self._prompt_on: str | None = None
        self._prompt_log_error = False
        # rd47 area mode: the mark pass measured so far (0: neither reference point over the mark, 1: the
        # tractor's, 2: both), the area square's build record
        self._mark_phase = 0
        self._area_info: dict | None = None

    # ------------------------------------------------------------------ public
    def abort(self) -> None:
        """Normal stop then PARK_HOLD: the following ticks apply the incumbent's brake-to-stop tail
        (search.fallback, C9) and hold the stopped rig with the parking brake. Non-blocking."""
        self._aborting = True

    def tick(self, obs=None) -> DriveStatus:
        """One decision step (§3.7). A tick that raises, or returns a state that ends the drive for its caller
        (_ENDS: the drive skill fails the leg on it), releases the drive's large buffers first (`release`)."""
        try:
            st = self._tick(obs)
        except BaseException:
            self.release()
            raise
        if st.state in _ENDS:
            self.release()
        return st

    def release(self) -> None:
        """Free this drive's large buffers (a mission runs many legs, and an area raster
        is up to about 1 GB): the AllowedArea, the paved raster, the plans (newest, previous, in effect), the
        occupancy forecast, and the search's state when this Drive made its searcher (a searcher passed in keeps
        its own). The Drive's caller calls it where it stops ticking the Drive: the leg verified after arrival
        (the drive skill ticks an arrived Drive while it holds at s_h), a cancel once the rig holds, a
        replacement. The Drive calls it itself when a tick raises or ends the drive (_ENDS). Idempotent; a later
        tick rebuilds what it needs (the area, the forecast, a searcher of its own) from scratch."""
        self.area = None
        self._area_key = None
        self._area_c = None
        self._area_reach = None
        self._area_half = None
        self._area_ikey = None
        self.paved = None
        self.plan = None
        self.prev_plan = None
        self._eff_plan = None
        self.forecast = None
        if self._own_searcher:
            self.searcher = None

    def _tick(self, obs=None) -> DriveStatus:
        t_start = float(self.clock.now())
        self._tw0 = float(self.search_clock.now())       # rd36: the state read starts here (t_over)
        self._setup_w = self._lanedp_w = 0.0
        self.ticks += 1
        info = TickInfo(t=t_start)
        self._require_inputs()
        tel = self.bridge.read()
        self._measure_loop(tel)
        self._setup_s = 0.0
        # 1. Body's read of this tick, before any input send: the applied check of the last tick's pulses
        # (§3.7 rd13: the first read before the release's pump); Body presses at the end of the tick (_finish)
        self._observe_body(t_start)
        # §2.2 "Pulses and replans": a blocking call (rig init, the start-up benchmark, the first solve) starts
        # only when no Body button is down after the executor's own input send (that send pumps; the bridge
        # releases a press at its first pump at least T_frame,max after it); otherwise it waits one tick. At
        # start-up the held axes are re-sent (set_axes() with no values changes nothing)
        if self.geom is None:
            t_x = float(self.clock.now())
            self.bridge.set_axes()
            if self._down(t_x):
                return self._defer(info)
            t_a = float(self.clock.now())
            tw_a = float(self.search_clock.now())
            self._init_rig(tel)
            self._setup_s += float(self.clock.now()) - t_a
            self._setup_w += float(self.search_clock.now()) - tw_a
        elif self.searcher is None:
            self._make_searcher()                     # dropped by release(): a fresh one
        # 2. world state with the propagated lag states
        u_lag = RIG.lag_from_history(self._lon_history(), t_start, self.longi)
        self.est.u_lag = u_lag
        world = self.est.update(tel, self.ctx.traffic, self.route)
        self._last_world = world
        X = np.asarray(world.ego.X, float)
        # the measured state's time (P5 EgoState.t: the telemetry frame's measurement time, on this clock). The
        # frame is up to one frame period older than the tick start, so every propagation of X starts there
        # (_replan, _benchmark, _effect_brake), and the lag states it carries are the history's at that time
        t_meas = float(world.ego.t)
        if math.isfinite(t_meas) and t_meas != t_start:
            u_lag = RIG.lag_from_history(self._lon_history(), t_meas, self.longi)
            self.est.u_lag = u_lag
            X = X.copy()
            X[IUT], X[IUB] = u_lag
            world.ego.X = X
        self._t_meas = t_meas
        self._last_v = float(X[IV])
        self._plant_record(world, X)                       # rd63: the record and the tracked reference
        self._feed_online(tel, X, t_start)
        self._signals_observe(world, X, t_start)          # OF36 passive semaphore log (observation only)
        self._prompt_observe(obs, X, t_start)              # OF39 passive spawn-prompt log (observation only)
        # 3. monitors
        st = self._monitors(world, tel, X, t_start)
        if st is not None and st.state in ("collision",):
            self._stop_inputs(t_start, tel, X)
            return self._finish(info, st, tel, X)
        if self.task.mode == "area":
            self._mark_track(X)
        # 4. replan: an in-budget replan runs while a pulse is held (§2.2, rd13); the first solve and the
        # start-up benchmark are blocking calls and wait for the release (at most one tick)
        if t_start >= self._t_next_replan - 1e-9 or self.plan is None:
            # the current plan's input for now is applied before the search (it is held while computing)
            t_x = float(self.clock.now())
            self._apply(t_start, tel, X, info, pre=True)
            # rd49: a replan whose root stands under PARK_HOLD has no deadline (it cannot move the footprint);
            # like the first solve it runs through the gate and the rig holds PARK_HOLD until it returns
            # rd47: an area drive's first solve (no plan yet, also after a start-up benchmark tick) is one too
            blocking = ((not self._replanned) or self.timing.dt_r() is None or self._rest_hold(tel, X)
                        or (self.task.mode == "area" and self.plan is None))
            if blocking and self._down(t_x):
                info.deferred = True                     # the blocking solve runs at the next tick
            else:
                # rd44: the start-up work at a standstill (first lane DP and area, benchmark, first solve) runs
                # through the mission runner's gate ctx.run_blocking (P12); moving (a Drive built in place by a
                # re-target) it is not on PARK_HOLD: called directly, P12's T_hb check reports a long one
                gate = blocking and abs(float(X[IV])) <= self.v_stand
                ok = (self._blocking(self._replan, world, tel, X, t_start, info) if gate
                      else self._replan(world, tel, X, t_start, info))
                if ok is not None:
                    self._stop_inputs(t_start, tel, X)
                    return self._finish(info, ok, tel, X)
                info.replan = True
        # 5./6. inputs for the current time
        now = float(self.clock.now())
        self._apply(now, tel, X, info)
        if info.replan:
            # rd36: state read to control write, minus the search's rows and the one-off start-up work
            info.t_setup, info.t_lanedp = self._setup_w, self._lanedp_w
            info.t_over = float(self.search_clock.now()) - self._tw0 - self._setup_w - float(info.t_rows or 0.0)
            self._rule_b_sample(info)
        st = st or self._status(world, X)
        if st.state == "running":
            u = self._signal_held(world, X)
            if u is not None:
                # §2.4.2 "At the line" (rd34): held at a line closed only by an unobserved mapped signal. The
                # inputs of this tick are applied (the standing plan holds the rig) and its row is logged; the
                # leg ends with S_SAFE_STOP(signal_unobserved) (P9b), no timeout and no waiting
                ev = self._signal_evidence(world, X, u, t_start)
                self.signal_unobserved = ev
                k = self._light_key(u.stop)
                if self.dlog is not None:
                    fields = {f: ev[f] for f in ("prefab_uid", "semaphore_id", "s", "pos", "d_line", "d_route",
                                                 "prefab_semaphores", "v", "list_len", "list_full", "cover")}
                    if self._lights.get(k) is None:
                        seen = self._sig_unrep.get(k)
                        self.dlog.signal("never_reported", t_start, self.ticks, at="safe_stop", **fields,
                                         t_tracked=seen[0] if seen else None,
                                         d_route_tracked=seen[2] if seen else None)
                    self.dlog.signal("signal_unobserved", t_start, self.ticks,
                                     **{f: v for f, v in ev.items() if f not in ("t", "tick")})
                self._lights[k] = "never"
                why = (f"held at the stop line of prefab {ev['prefab_uid']:#x}, semaphore {ev['semaphore_id']}: "
                       f"the mapped signal is not in the feed ({ev['list_len']} semaphores reported; §2.4.2 rd34, "
                       "OF36)")
                self._emit("drive", "drive", what="signal_unobserved", prefab_uid=ev["prefab_uid"],
                           semaphore_id=ev["semaphore_id"], list_len=ev["list_len"], d_route=ev["d_route"])
                # the log row's status only: the tick raises, it returns no DriveStatus
                self._finish(info, DriveStatus("signal_unobserved", why, *self._progress(world), self.plan), tel, X)
                raise SignalUnobserved(why, ev)
        return self._finish(info, st, tel, X)

    def _blocking(self, fn, *args, **kw):
        """rd44 (§2.2 "Long computation and the heartbeat"): a blocking call through the mission runner's gate
        `ctx.run_blocking` (P12: pending presses released and pumped, then nothing held, throttle 0 and the
        parking brake on or the game paused, else InputsHeld); a context without it (package sims and tests
        without the runner) calls fn directly."""
        gate = getattr(self.ctx, "run_blocking", None)
        return gate(fn, *args, **kw) if callable(gate) else fn(*args, **kw)

    def _down(self, t_x: float) -> tuple[str, ...]:
        """The Body buttons still down after a pump at clock time t_x (Body.held(t_x)); () without a Body."""
        fn = getattr(getattr(self.ctx, "body", None), "held", None)
        if not callable(fn):
            return ()
        try:
            return tuple(fn(t_x))
        except TypeError:                                  # a Body whose held() takes no time
            return tuple(fn())

    def _defer(self, info) -> DriveStatus:
        """The start-up tick with a Body button down after the input send: no rig init, no estimate, no search;
        the start-up work runs at a later tick (the bridge releases the press at its next pump)."""
        st = DriveStatus("running", "deferred: a toggle button is down, the blocking rig init waits for its "
                         "release (§2.2 pulses and replans)", 0.0, math.inf, None)
        info.deferred = True
        info.status, info.why = st.state, st.why
        self.info = info
        self._emit("drive", "drive", what="startup_deferred", held=list(self._down(float(self.clock.now()))))
        return st

    # ------------------------------------------------------------------ setup
    def _require_inputs(self) -> None:
        """§2.2 "Input path: one owner": the runner enables inputs; the executor only checks (it never writes
        the flags and never pumps). Tests without the runner set the flags in their fixture."""
        en, ax = bool(getattr(self.bridge, "enabled", False)), bool(getattr(self.bridge, "axes_enabled", False))
        if not (en and ax):
            raise InputsDisabled(f"bridge.enabled={en}, axes_enabled={ax}: the runner (P12) enables inputs "
                                 "before a driving tick (architecture.md §2.2)")

    def _make_searcher(self) -> None:
        """This Drive's own searcher (none passed in): P4a's AreaSearcher in area mode, P4's Searcher otherwise,
        with the rig's steering and the identified models."""
        extras = {"lead_decel": getattr(self.e6, "lead_decel", None),
                  "sigma_v": getattr(self.longi, "sigma_v", None)}
        if self.task.mode == "area":
            from .search_area import AreaSearcher
            self.searcher = _AreaSearch(AreaSearcher((self.longi, self.steer), self.search_clock), self.search_clock)
        else:
            from .search import Searcher
            self.searcher = Searcher((self.steer, self.longi, extras), self.search_clock)

    def _init_rig(self, tel) -> None:
        from . import ident
        from .world import telemetry_configs
        self.geom = self.est._geometry(tel)
        try:
            self.online = ident.OnlineE3(self.steer_id, L_ref=self.geom.L)
        except Exception:
            self.online = None
        # §2.3.1 L4 "Guarded online": OnlineE1 scores this job's δ-rate residuals above u_cov; it can only
        # lower u_lim within the job. OPEN FACT until ident publishes it (logged once): u_lim from the model.
        cls = getattr(ident, "OnlineE1", None)
        self.online_e1 = None
        if cls is None:
            self._emit("open_fact", "drive", what="OnlineE1", note="ident publishes no OnlineE1 yet: u_lim is "
                       "the steering model's (no online tightening this job)")
        else:
            self.online_e1 = cls(self.steer_id)
            self._e1_t = None
        cargo = float(_get(tel, "job_cargo_mass", 0.0) or 0.0)
        snap = getattr(self.est, "_snap", None) or {}
        total = None
        try:
            from .world import _rig_mass
            m = _rig_mass(tel, snap)
            total = m if math.isfinite(m) else None
        except Exception:
            total = None
        try:
            self.steer = RIG.RigSteering(self.steer_id, self.geom, cargo_mass_kg=cargo, total_mass_kg=total,
                                         online=self.online)
        except ValueError:
            self.steer = RIG.RigSteering(self.steer_id, self.geom, cargo_mass_kg=cargo, online=self.online)
        self.steer = SteerBands(self.steer)
        if self.searcher is None:
            self._make_searcher()
        # the axes' initial state starts the command history (lag_from_history convention)
        self.history.append(_Sent(float(self.clock.now()) - self._settle(), float(_get(tel, "input_steering", 0.0) or 0.0),
                                  float(_get(tel, "input_throttle", 0.0) or 0.0),
                                  float(_get(tel, "input_brake", 0.0) or 0.0), bool(_get(tel, "parking_brake", 0))))
        if self.dlog is not None:
            self.dlog.header(tel, dt=self.dt, dt_r=self.timing.dt_r(), timing_fixed=self.timing.fixed,
                             t_loop=T_LOOP, steering=repr(self.steer_id),
                             steer_bootstrap=ACT.steer_bootstrap(self.steer),
                             longitudinal=repr(self.longi), standstill=repr(self.standstill),
                             e6=repr(self.e6), allow_reverse=self.allow_reverse, task_mode=self.task.mode)

    def _settle(self) -> float:
        """Time after which the initial pedal state counts as settled (delays + lags, lag_from_history)."""
        lo = self.longi
        return sum(float(getattr(lo, k, 0.0) or 0.0) for k in ("throttle_delay", "throttle_lag", "brake_delay",
                                                                 "brake_lag")) + self.dt

    def _measure_loop(self, tel) -> None:
        wt = _get(tel, "write_tick_ms")
        if wt is not None and self._last_wt is not None and int(wt) > self._last_wt:
            self._t_loop_samples.append((int(wt) - self._last_wt) / 1000.0)
        self._last_wt = int(wt) if wt is not None else None

    def _feed_online(self, tel, X, t) -> None:
        """Every tick: OnlineE3 (L_eff, a_y residuals), §2.3.1 L1/L4."""
        if self.online is not None:
            try:
                self.online.update(t, float(X[IV]), float(X[IDE]), float(_get(_get(tel, "placement"), "heading")),
                                   paused=bool(int(_get(tel, "paused", 0) or 0)))
            except Exception:
                pass

    def _feed_e1(self, tel, X, t) -> None:
        """Every tick, after this tick's inputs are sent: ident.OnlineE1 (§2.3.1 L4 "Guarded online") with the
        tick's time, |v| and wheel angle (drive log `delta`) and the steering input held from this tick on
        (drive log `cmd_steer`: the last one sent), the samples of ident's offline E1 definition. OnlineE1
        applies the delay itself. A failed bin lowers u_lim for the rest of the job, from the next replan;
        its record is logged."""
        if self.online_e1 is None or X is None or not self.history or self._e1_t == t:
            return
        self._e1_t = t
        rec = self.online_e1.update(t, float(X[IV]), float(self.history[-1].steer), float(X[IDE]),
                                    paused=bool(int(_get(tel, "paused", 0) or 0)))
        if rec is not None:
            self._emit("e1_online_failure", "drive", **{str(k): v for k, v in dict(rec).items()})

    def _lon_history(self) -> list:
        return [(h.t, h.thr, h.brk) for h in self.history]

    # ------------------------------------------------------------------ monitors
    def _c1_outline(self) -> str:
        """§2.3.2 "Two outlines": C1 uses the body outline against the lane band (road mode; also every lane
        relation here: lane match, the rear extent behind the reference, intent completion) and the outer
        outline (mirrors) where the allowed area ends at the paved edge (area mode). The executor checks no
        other vehicle itself (C2 is the search's, P4/P5); the emergency shoulder strip is not marked in the
        road-mode area (P2), so road mode is body throughout (open fact P6-OF-shoulder)."""
        return "outer" if self.task.mode == "area" else "body"

    def _monitors(self, world, tel, X, t) -> DriveStatus | None:
        for eid, attrs in getattr(world, "events", []) or []:
            self.events.append((t, eid, attrs))
            if eid == "player.fined" and "crash" in str(attrs.get("fine.offence", "")).lower():
                return DriveStatus("collision", f"telemetry event player.fined ({attrs.get('fine.offence')})",
                                   *self._progress(world), self.plan)
        # off-road (§2.6.1 place OFF_ROAD, -> S_RECOVER(offroad)): the measured footprint (no inflation) outside
        # every paved polygon beyond the raster bound. Road mode: the body outline against the map's paved
        # raster (`_paved_at`) united with the route's allowed area (its synthetic change strips); the route's
        # lane band alone is C1's (the search's, with the start-state allowance for an excursion at the root,
        # §2.3.4), not off-road. Area mode: the outer outline against the patch's paved area (the allowed area
        # there ends at the paved edge).
        if self.area is not None and self.geom is not None:
            pts = RIG.footprint_points(X[None], self.geom, float(self.area.cell), outline=self._c1_outline())[0]
            c = np.asarray(self.area.clearance(pts), float)
            where = "the allowed area"
            if self.task.mode == "road":
                # a point is off-road only outside both the map's paved union and the route's allowed area, per
                # point the larger clearance: C1 also allows the synthetic target lane of a committed change or
                # merge where no mapped lane exists (P2 lanegraph._intent_lanes, the span offset by its width),
                # which the no-route union does not hold (P2). Both rasters have the area's cell.
                sq = self._paved_at(X, pts)
                if sq is not None:
                    c = np.maximum(np.asarray(sq.clearance(pts), float), c)
                where = "every paved polygon and the route's allowed area"
            if np.isfinite(c).all() and float(c.min()) < -RASTER_ERR * float(self.area.cell):
                return DriveStatus("offroad", f"footprint {float(-c.min()):.2f} m outside {where}",
                                   *self._progress(world), self.plan)
        # stuck (rd40): the plant does not follow the inputs it was given. Standing (|v| <= v_stand, parking
        # brake released) while the open-loop prediction of the inputs actually sent since the reference (the
        # move-off, _stuck_reference) exceeds the measured speed by more than v_stand plus the E4 q975 of
        # predicted - measured speed at that horizon. A planned stop predicts its own stop and never fires.
        park = bool(int(_get(tel, "parking_brake", 0) or 0))
        v = abs(float(X[IV]))
        ref = self._stuck_ref
        if ref is not None and v <= self.v_stand:
            v_pred = self._stuck_v_pred(world)
            q975 = self._q975(float(self._t_meas) - ref["t"])
            if not park and math.isfinite(v_pred) and math.isfinite(q975) and v_pred - v > q975 + self.v_stand:
                return DriveStatus("stuck", f"standing while the inputs sent since the move-off at t={ref['t']:.2f} "
                                   f"predict v={v_pred:.2f} m/s (E4 q975 of predicted - measured {q975:.2f})",
                                   *self._progress(world), self.plan)
        if v > self.v_stand:
            self._stuck_ref = None
        return None

    def _stuck_reference(self, X, t_tick: float, level) -> None:
        """rd40: the stuck reference is the first tick at rest (|v| <= v_stand) with a forward level applied (a
        move-off): the input this tick sent (history[-1], sent at t_tick) has throttle, no parking brake and is no
        reverse level. It holds the measured state at its own time (EgoState.t), where the prediction starts.
        The monitor resets it whenever |v| > v_stand."""
        if self._stuck_ref is not None or X is None or not self.history or not math.isfinite(self._t_meas):
            return
        h = self.history[-1]
        if h.t != t_tick or not h.thr > 0.0 or h.park or str(level or "").startswith("R_"):
            return
        if abs(float(X[IV])) > self.v_stand:
            return
        t = float(self._t_meas)
        self._stuck_ref = {"t": t, "Y": np.array(X, float), "t_Y": t}

    def _stuck_v_pred(self, world) -> float:
        """rd40's prediction: the identified model (rig.step, delays and lags included) run from the state at
        the reference through the inputs sent at each tick since (the history, the drivelog's act_lon), never a
        plan's states; advanced incrementally to this tick's measured-state time."""
        ref = self._stuck_ref
        t = float(self._t_meas)
        if t > ref["t_Y"]:
            ego = getattr(world, "ego", None)
            m = getattr(ego, "mass_kg", None)
            m = float(m) if m is not None and math.isfinite(float(m)) else None
            grade = float(getattr(ego, "grade", 0.0) or 0.0)
            ref["Y"] = self._propagate(ref["Y"], ref["t_Y"], t, m, grade, sched=False)
            ref["t_Y"] = t
        return abs(float(ref["Y"][IV]))

    def _q975(self, h: float) -> float:
        """q975 of the E4 open-loop speed error, signed predicted - measured (ident speed_error_band; the
        sign as in §2.3.5 "C4 margin": a true speed below the plan is the upper tail), at horizon h: 0 at
        h = 0 (the root is measured), linear to the shortest identified horizon, interpolated between them,
        held above the longest (ident convention); NaN without E4."""
        fn = getattr(self.longi, "speed_error_band", None)
        hs = getattr(self.longi, "_se_h", None)
        if not callable(fn) or hs is None or not len(hs):
            return math.nan
        h0, h1 = float(np.min(hs)), float(np.max(hs))
        if h <= 0.0:
            return 0.0
        if h < h0:
            return max(float(fn(h0)[1]), 0.0) * h / h0
        return float(fn(min(h, h1))[1])

    # ------------------------------------------------------------------ rd63: the plant test at an E8 expiry
    def plant_follows(self, t_ref: float) -> tuple[bool | None, dict]:
        """rd63 (§2.7 "An expiry is a check, not a verdict"): rd40's test with a given reference, for P9b's E8
        expiry check. Whether the plant follows its inputs since t_ref, the measured-state time (EgoState.t, on
        this drive's clock, as obs.t) at the timer's start. The reference is this drive's measured state at
        t_ref: the latest tick whose measured state is not later than t_ref. The prediction is the identified
        model (rig.step, delays and lags included) run from it through the inputs actually sent since (the
        history: steering, throttle, brake, parking brake; never a plan's states), piece by piece to each later
        tick's measured-state time with that tick's mass and grade, up to the last measured state. rd40's
        inequality, for a moving or a standing rig: the plant does not follow when the predicted speed exceeds
        the measured one by more than v_stand plus the E4 q975 of predicted - measured speed at the horizon h =
        t - t_ref (`_q975`: 0 at h = 0, held above E4's longest horizon).
        Returns (True: follows, False: does not, None: not testable) and the evidence {t_ref, t_state (the
        reference state's time), t (the last measured state's), h, v_pred, v, q975, v_stand, excess (v_pred - v
        - q975 - v_stand: > 0 is the fault), tracked, compute_s, why}. None: no measured state at or before t_ref
        is kept (the records span the command history, at least 2048 ticks), the commands sent since it are no
        longer all kept, t_ref is later than the last measured state, or no E4 band. A timer that started before
        this drive's first tick (a new Drive) has the drive's first measured state as its reference; a call before
        any is recorded arms it (None, "no measured state recorded yet") and the first recorded state becomes the
        reference.
        Cost: the first call for a t_ref runs the model over [t_ref, t]; from then on the drive advances that
        reference at every tick (one tick of the model), so a call at the timer's start makes the call at expiry
        O(1). A call with another t_ref replaces the tracked one."""
        tc = float(self.search_clock.now())
        t_ref = float(t_ref)
        ev = {"t_ref": t_ref, "t_state": math.nan, "t": float(self._t_meas), "h": math.nan, "v_pred": math.nan,
              "v": math.nan, "q975": math.nan, "v_stand": float(self.v_stand), "excess": math.nan, "tracked": False,
              "compute_s": 0.0, "why": ""}

        def out(res, why=""):
            ev["why"] = why
            ev["compute_s"] = float(self.search_clock.now()) - tc
            return res, ev
        ref = self._plant_ref
        if ref is not None and ref["t_ref"] == t_ref:
            ev["tracked"] = True
        else:
            ref = self._plant_reference(t_ref)
            if isinstance(ref, str):
                return out(None, ref)
            self._plant_ref = ref
            self._plant_advance()
        if ref.get("pending"):
            return out(None, "no measured state recorded yet: armed, the reference is this drive's first measured "
                             "state")
        if ref.get("why"):
            return out(None, ref["why"])
        t_last, X, _m, _g = self._meas[-1]
        h = float(ref["t_Y"]) - float(ref["t_state"])
        v_pred, v = abs(float(ref["Y"][IV])), abs(float(X[IV]))
        q = self._q975(h)
        ev.update(t_state=float(ref["t_state"]), t=float(ref["t_Y"]), h=h, v_pred=v_pred, v=v, q975=q)
        if not (math.isfinite(q) and math.isfinite(v_pred)):
            return out(None, "no E4 band (longitudinal speed_error_band)" if not math.isfinite(q) else
                       "the prediction is not finite")
        ev["excess"] = v_pred - v - (q + float(self.v_stand))
        return out(not (v_pred - v > q + float(self.v_stand)))

    def _plant_record(self, world, X) -> None:
        """rd63: this tick's measured state (EgoState.t, X, mass, grade) and one tick of the tracked reference."""
        t = float(self._t_meas)
        if not math.isfinite(t) or (self._meas and t <= self._meas[-1][0]):
            return
        ego = getattr(world, "ego", None)
        m = getattr(ego, "mass_kg", None)
        m = float(m) if m is not None and math.isfinite(float(m)) else None
        self._meas.append((t, np.array(X, float), m, float(getattr(ego, "grade", 0.0) or 0.0)))
        if len(self._meas) > 4096:                      # computation: as long as the command history
            self._meas = self._meas[-2048:]
            self._meas_trimmed = True
        ref = self._plant_ref
        if ref is not None and ref.get("pending"):
            # armed before this drive's first measured state: the attempt's first measured state is the reference
            ref.update(t_state=t, Y=np.array(X, float), t_Y=t, pending=False)
        elif ref is not None:
            self._plant_advance()

    def _plant_reference(self, t_ref: float):
        """rd63: the tracked reference for t_ref (dict), or why there is none (str)."""
        if not self._meas:
            return {"t_ref": t_ref, "t_state": math.nan, "Y": None, "t_Y": math.nan, "why": "", "pending": True}
        if t_ref > self._meas[-1][0]:
            return f"t_ref {t_ref:.3f} is later than the last measured state ({self._meas[-1][0]:.3f})"
        i = bisect.bisect_right(self._meas, t_ref, key=lambda r: r[0]) - 1
        if i < 0 and not self._meas_trimmed:
            i = 0                     # the timer started before this drive's first tick: its first measured state
        if i < 0:
            return (f"no measured state at or before t_ref {t_ref:.3f} is kept (the oldest is "
                    f"{self._meas[0][0]:.3f})")
        t0, X0, _m, _g = self._meas[i]
        if self._hist_trim_t is not None and self._hist_trim_t > t0 - self._d_max():
            return (f"the commands sent since t_ref {t_ref:.3f} are no longer all kept (the oldest kept was sent "
                    f"at {self.history[0].t:.3f})")
        return {"t_ref": t_ref, "t_state": float(t0), "Y": np.array(X0, float), "t_Y": float(t0), "i": i, "why": ""}

    def _d_max(self) -> float:
        lo = self.longi
        return max(float(self.t_d), float(getattr(lo, "throttle_delay", 0.0) or 0.0),
                   float(getattr(lo, "brake_delay", 0.0) or 0.0))

    def _plant_advance(self) -> None:
        """rd63: the tracked reference's prediction to the last measured state, one piece per recorded tick
        after it (each with that tick's mass and grade), through the window of sent commands of each piece."""
        ref = self._plant_ref
        if ref is None or ref.get("why") or ref.get("pending") or not self.history:
            return
        d_max = self._d_max()
        key = (lambda h: h.t)
        j = bisect.bisect_right(self._meas, ref["t_Y"], key=lambda r: r[0])
        for t, _X, m, g in self._meas[j:]:
            a = float(ref["t_Y"])
            i0 = max(bisect.bisect_right(self.history, a - d_max, key=key) - 1, 0)
            i1 = max(bisect.bisect_left(self.history, t, key=key), i0 + 1)
            try:
                ref["Y"] = self._propagate(ref["Y"], a, t, m, g, sched=False, sent=self.history[i0:i1])
            except Exception as e:  # noqa: BLE001 - reported as not testable, never a verdict
                ref["why"] = f"the prediction failed: {type(e).__name__}: {e}"
                return
            ref["t_Y"] = float(t)

    def _progress(self, world) -> tuple[float, float]:
        es = getattr(world, "ego_s", None)
        s = float(es[0]) if es else math.nan
        eta = math.inf
        if self.route is not None and math.isfinite(s):
            ref = self._ego_ref(world)
            try:
                eta = float(self.route.togo(ref, s)) if ref is not None else math.inf
            except Exception:
                eta = math.inf
        return s, eta

    def _ego_ref(self, world):
        """The ego's lane (§2.5 match at the rear-axle point). §2.5 picks, among the lanes containing the
        point, the one with the least heading error; where lanes overlap (a merge or split inside a prefab)
        that can be a lane next to the route's own while the point is still inside the route lane: then the
        route lane is the ego's lane (it is a containing lane; no threshold), so the DP is not re-run on a
        branch the rest of the rig is not on."""
        book = getattr(world, "book", None)
        if book is None or self.geom is None:
            return None
        X = world.ego.X
        ref = ego_lane(book, X, self.geom)[1]
        if ref is None or self.route is None or any(sp.ref == ref for sp in self.route.spans):
            return ref
        from .world import lane_geom_from_span
        q = np.array([[float(X[IX]), float(X[IZ])]])
        for i, sp in enumerate(self.route.spans):
            try:
                if bool(lane_geom_from_span(sp, i).contains(q)[0][0]):
                    return sp.ref
            except ValueError:                     # a degenerate span polyline
                continue
        return ref

    def _status(self, world, X) -> DriveStatus:
        s, eta = self._progress(world)
        es = getattr(world, "ego_s", None)
        standing = abs(float(X[IV])) <= self.v_stand
        if self.route is not None and es and math.isfinite(es[1]) and standing:
            infl = self._inflation(float(X[IV])) if self.area is not None else 0.0
            cell = float(self.area.cell) if self.area is not None else 0.0
            # C1 / the stop wall stop the front at least `inflation` plus the test's representation term
            # before the route end; the clearance error bound and one footprint sample spacing (cell) bound
            # how much earlier (P)
            e_rep = max(self._e_map_last or 0.0, cell / 2.0)
            togo_m = self.route.length - float(es[1])
            if togo_m <= infl + e_rep + (RASTER_ERR + 1.0) * cell:
                return DriveStatus("arrived", f"front {togo_m:.2f} m before the route end", s, 0.0, self.plan)
            # §2.3.8 handover at s_h: standing, and the search proved (found, complete) that the optimal plan
            # stays at a standstill because of the goal wall
            pl = self.plan
            if self.task.stop_at_end and pl is not None and bool(getattr(pl, "found", False)) and \
                    bool(pl.complete) and str(pl.binding) == "goal" and len(pl.states) and \
                    bool(np.all(np.abs(np.asarray(pl.states, float)[:, IV]) <= self.v_stand)):
                return DriveStatus("arrived", f"standing at the stop wall, front {togo_m:.2f} m before s_h",
                                   s, 0.0, pl)
        if self.task.mode == "area" and standing and not self._aborting:
            st = self._area_arrived(s, eta)
            if st is not None:
                return st
        pl = self.plan
        if pl is not None and standing and not self._aborting and not bool(getattr(pl, "found", True)) and \
                bool(pl.complete):
            return DriveStatus("no_plan", "the search proved that no plan satisfies C1-C9 (standing)", s, eta, pl)
        why = "aborting" if self._aborting else (self.plan.binding if self.plan is not None else "")
        return DriveStatus("running", why, s, eta, self.plan)

    # ------------------------------------------------------------------ replan
    def _replan(self, world, tel, X, t_start, info) -> DriveStatus | None:
        from . import predict
        from . import rules as RL
        if self._t_last_replan is not None:
            self.replan_intervals.append(t_start - self._t_last_replan)
        self._t_last_replan = t_start
        v = abs(float(X[IV]))
        m = world.ego.mass_kg if math.isfinite(world.ego.mass_kg) else None
        grade = float(world.ego.grade or 0.0)
        area_mode = self.task.mode == "area"
        # rd47/rd49: a drive measures its own mode's start-up cases (road: rd49's three, area: ReplanTiming.AREA)
        # when a drive of the other mode measured dt_r from its cases and the shared timing holds none of this
        # mode's (the benchmark never lowers dt_r)
        own, other = ((ReplanTiming.AREA,), ReplanTiming.CASES) if area_mode else \
            (ReplanTiming.CASES, (ReplanTiming.AREA,))
        startup = (not self.timing.deterministic) and (
            self.timing.dt_r() is None or (any(self.timing.has_cases((c,)) for c in other)
                                           and not self.timing.has_cases(own)))
        first = not self._replanned          # this Drive's first replan: its lane DP and area are built here
        self._replanned = True
        t_a = float(self.clock.now())
        tw_a = float(self.search_clock.now())
        # lane DP (P3; road mode)
        st = self._lane_dp(world, X, v) if not area_mode else None
        self._lanedp_w += float(self.search_clock.now()) - tw_a
        if st is not None:
            self._t_next_replan = t_start + self.dt_r
            return st
        # allowed area (P2): road mode along the route; area mode the paved area of the prefabs under the rig
        # and the goal, built once (rd47, §3.6)
        b_n = ACT.normal_decel(v, m, grade, self.longi, R79)
        self._b_n_last = float(b_n)
        if area_mode:
            st = self._ensure_area_mode(X)
            if st is not None:
                self._t_next_replan = t_start + self.dt_r
                return st
        else:
            st = self._ensure_area(X, v, b_n)
            if st is not None:
                self._t_next_replan = t_start + self.dt_r
                return st
        if first:
            self._setup_s += float(self.clock.now()) - t_a      # the first lane DP and area: start-up work
            self._setup_w += float(self.search_clock.now()) - tw_a
        e_map = self._e_map()
        # rules (P5); §2.3.8: a permanent front wall at s_h for an area leg
        b_max = float(self.longi.b_max(v, m, grade))
        rules = RL.rules_for(world, self.route, self.limits, b_n, b_max, LEGAL, self.clock)
        if area_mode:
            # rd47 "C4 with no route": v_allow constant over the plan, min(nav_speed_limit now, 25 m/s) (a plan's
            # own arclength is not route s); no route, so no stop walls
            va = self._area_v_allow(world)
            rules = dataclasses.replace(rules, stop_walls=[], v_allow=lambda s: np.full(np.shape(s), va))
        if self.task.stop_at_end and self.route is not None:
            rules = dataclasses.replace(rules, stop_walls=list(rules.stop_walls) +
                                        [(float(self.route.length), float(world.ego.t), math.inf)])
        # longitudinal levels (P1)
        gear = int(np.sign(float(X[IG]))) if X[IG] == X[IG] else 1
        lv = tuple(ACT.longitudinal_levels(float(X[IV]), m, grade, gear if gear else 1, self.longi, b_n,
                                           v_stand=self.v_stand, allow_reverse=self.allow_reverse))
        # replan period (§2.3.6 rule (b), E11): the start-up benchmark when this process has no measurement
        if startup:
            # the start-up tick's I/O without its one-off work (rig init, the first lane DP and area build):
            # the I/O of a regular replan; the online samples then measure the real one (rule (b))
            t_io_b = max(float(self.clock.now()) - t_start - self._setup_s, 0.0)
            if area_mode:
                self._benchmark_area(world, X, t_start, t_io_b, v, m, grade, b_n, rules, lv, e_map)
            else:
                self._benchmark(world, X, t_start, t_io_b, v, m, grade, b_n, rules, lv, e_map)
        dt_r = float(self.timing.dt_r())
        if dt_r != self._dt_r_checked and not area_mode:
            st = self._requirement(dt_r, e_map)
            self._dt_r_checked = dt_r
            if st is not None:
                self.dt_r = dt_r
                self._t_next_replan = t_start + dt_r
                return st
        if startup and not self.timing.deterministic:
            # the benchmark held this tick; the first solve is posed at the next tick from a fresh measurement
            # (the rig stands on its held inputs meanwhile)
            self.dt_r = dt_r
            self._t_next_replan = float(self.clock.now())
            info.dt_r = dt_r
            return None
        self.dt_r = dt_r                                  # a change takes effect at this replan
        self._t_next_replan = t_start + dt_r
        # forecast (P5)
        infl = self._inflation(v)
        if not math.isfinite(infl):
            return DriveStatus("no_plan", self._e_int_missing(dt_r), math.nan, math.inf, self.plan)
        T_h = self._horizon_guess(v, b_n)
        self.forecast = predict.OccupancyForecast(world, self.route, self.e6.sigma_pred, T_h, self.dt, b_n=b_n,
                                                  inflation=infl)
        acts = ActionSet(steer=self._steer_levels(v), lon=lv, dt=self.dt, dt_r=dt_r)
        # delay propagation (§2.3.6): the measured state through every input sent or held until the new
        # plan's first input acts: T_c = t_io + budget = dt_r (at least t_io), then t_d
        t_call = float(self.clock.now())
        t_io = t_call - t_start
        budget = max(dt_r - t_io, 0.0)
        t_send0 = t_call + budget
        t_x = float(world.ego.t)            # from the measured state's own time (EgoState.t), not the tick start
        if not math.isfinite(t_x):
            return DriveStatus("no_plan", f"the measured state has no time (P5 EgoState.t = {t_x!r})", math.nan,
                               math.inf, self.plan)
        start = self._propagate(X, t_x, t_send0 + self.t_d, m, grade, t_tick=t_start)
        t0 = t_send0 + self.t_d
        # rd49: the root at rest under PARK_HOLD (the rig stands on it now and every command until the new plan
        # acts is PARK_HOLD): no deadline; t0 is posed as usual (a late return applies by time index, as the
        # first solve)
        rest = (self._rest_hold(tel, X) and abs(float(start[IV])) <= self.v_stand
                and all(c.park and c.thr <= 0.0 for c in self._scheduled(t_start, t_send0)))
        info.no_deadline = bool(rest)
        intent = self.intent
        hyp = intent
        if intent is not None and not intent.committed:
            hyp = dataclasses.replace(intent, t_signal_on=None, committed=False)
        rows = self.timing.budget_rows(dt_r, t_io)
        # the incumbent is the previous plan shifted by whole decision steps (§2.3.6 5(b)): only a plan made
        # at the same dt_r can be shifted so (a dt_r change at this replan starts without one); area plans step
        # at dt (rd47: replans seeded with the incumbent)
        plan_dt = self.dt if area_mode else dt_r
        inc = self.plan if self.plan is not None and math.isclose(float(self.plan.dt), plan_dt) else None
        # the problem's inflation at the root's speed too (the search's own step inflation is evaluated from the
        # root, rd24/rd25): the propagated start is faster than the measured state while accelerating
        infl_p = max(infl, self._inflation(float(start[IV])))
        # rd47 (§2.3.8): an area drive's first solve (no plan yet) has no budget at a standstill (it runs through
        # ctx.run_blocking, rd44)
        unbudgeted = self.timing.deterministic or rest or (area_mode and self.plan is None and v <= self.v_stand)
        p = self._problem(start, t0, acts, self.forecast, rules, hyp, infl_p, e_map,
                          math.inf if unbudgeted else budget, rows, inc, m, grade, dt_r)
        if self._aborting:
            plan = self.searcher.fallback(p)
        else:
            tw_s = float(self.search_clock.now())
            plan = self.searcher.solve(p)
            t_solve = float(self.search_clock.now()) - tw_s
            ss = getattr(self.searcher, "last_stats", None)
            if ss is not None:
                # rd36: the search's rows (dive, B&B, near part) and the minimum search's rows (dive, near);
                # a search without these SearchStats fields leaves them unlogged (t_over then holds its rows)
                dive, bnb, near = (getattr(ss, n, None) for n in ("t_dive_s", "t_bnb_s", "t_near_s"))
                if dive is not None and bnb is not None and near is not None:
                    info.t_rows = float(dive) + float(bnb) + float(near)
                    info.t_min_rows = float(dive) + float(near)
                info.notes = [str(q) for q in (getattr(ss, "notes", None) or ())]
            if area_mode:
                # rd47: an area replan reports no minimum search (AreaStats has no t_min_s), so in motion it is
                # no rule (b) sample; at rest it counts as an at-rest replan (rd49)
                self._b_sample = (None, True, t_solve) if rest else None
                info.t_min_s = None
            else:
                t_min, row_cost = self._search_report()
                # the rule (b) sample (t_over + the minimum search's rows) is taken at the control write, where
                # t_over is known (_rule_b_sample)
                self._b_sample = (row_cost, bool(rest), t_solve)
                info.t_min_s = t_min
        # rd66: the anchor of the plan this replan returned (P4's SearchStats; None: not reported)
        ss = getattr(self.searcher, "last_stats", None)
        a, a_t0 = getattr(ss, "anchored", None), getattr(ss, "anchor_t0", None)
        info.anchored = None if a is None else bool(a)
        info.anchor_t0 = None if a_t0 is None else float(a_t0)
        a_d = getattr(ss, "anchor_drop", None)
        info.anchor_drop = None if a_d is None else str(a_d)
        self.plan_id += 1
        plan._id = self.plan_id
        self.prev_plan = self.plan
        self.plan = plan
        self._plan_rules = rules                          # rd34: the walls (and `unobserved`) this plan obeys
        # rd57: the plan's own walls (P4's names) and the ids of the vehicles its forecast held as leads
        plan._walls = self._named_walls(rules)
        plan._lead_ids = frozenset(int(ld.obj.id) for ld in (getattr(self.forecast, "leads", None) or ()))
        info.compute_s = float(self.clock.now()) - t_start
        info.t_io, info.budget_s, info.budget_rows, info.e_map, info.dt_r = t_io, budget, rows, e_map, dt_r
        self.compute.append(info.compute_s)
        if not area_mode:
            self._intent_update(plan, world)
        return None

    def _problem(self, start, t0, acts, forecast, rules, intent, infl, e_map, budget_s, budget_rows, incumbent,
                 m, grade, dt_r, area=None) -> SearchProblem:
        area = self.area if area is None else area
        am = self.task.mode == "area"
        # rd47: an area problem has no togo (no route) and its pipe at p.actions.dt (area rows step at dt)
        p = SearchProblem(mode="area" if am else "road", start=start, t0=t0, geom=self.geom, actions=acts,
                          area=area, occupancy=forecast, rules=rules, intent=intent,
                          togo=None if am else self._togo_fn(area), horizon=None,
                          goal=self.goal, inflation=infl, e_map=e_map, budget_s=budget_s,
                          budget_rows=int(budget_rows), incumbent=incumbent)
        extra = [("mass_kg", m), ("grade", grade), ("lon_pipe", self._lon_pipe(t0, self.dt if am else dt_r)),
                 ("allow_reverse", self.allow_reverse),
                 ("previous_steer", self.history[-1].steer if self.history else 0.0),
                 ("stop_at_end", bool(self.task.stop_at_end))]
        if am:
            extra.append(("mark_phase", int(self._mark_phase)))      # the measured pass so far (_mark_track)
        for k, val in extra:
            object.__setattr__(p, k, val)
        return p

    def _search_report(self) -> tuple[float | None, float | None]:
        """(t_min, row_cost) of the last solve: the minimum search's clock time (items 5(a), 5(b), 5(d)) and
        the kernel's p99 seconds per full-row equivalent (§2.3.6 rule (b)). A measured (not fixed) timing
        cannot run without them: SearchReportMissing (reported, not worked around)."""
        st = getattr(self.searcher, "last_stats", None)
        t_min = getattr(st, "t_min_s", None) if st is not None else None
        rc = getattr(self.searcher, "row_cost_s", None)
        if not self.timing.deterministic and t_min is None:
            raise SearchReportMissing("search.Searcher reports no last_stats.t_min_s: dt_r cannot be measured "
                                      "(architecture.md §2.3.6 rule (b)); run with a fixed ReplanTiming")
        return (None if t_min is None else float(t_min)), (None if rc is None else float(rc))

    def _benchmark(self, world, X, t_start, t_io, v, m, grade, b_n, rules, lv, e_map) -> None:
        """E11 start-up benchmark (§2.3.6 rule (b), rd36, rd49): at each tested multiple k of dt
        (ReplanTiming.benchmark), the minimum search (no budget, no rows, no incumbent) on rd49's three problems,
        one per case of T_near's definition, built from the live state on the route's lane at the ego's route
        arclength (`_bench_cases`): in_C (centred, at v_truck_max), move (a committed lane change into the route's
        lane, at v_truck_max), move_off (a move-off's first in-motion root at the §2.3.4 heading envelope). Each
        is free: no tracked objects, no signals, no stop walls, and v_allow = v_truck_max (E11 measures at
        v_truck_max; a posted limit below it would fail C4 at the root). One sample per case, as the online
        ones (_rule_b_sample): t_over = t_io (this tick's I/O without its one-off work) + the case's own setup
        and the solve outside its rows, t_min = the minimum search's rows. N_BENCH runs per multiple while the
        rig stands; one per multiple while it moves (the inputs are held open loop meanwhile), the online samples
        then refine it."""
        from . import predict
        free = copy.copy(world)
        free.objects, free.signals = [], []
        v_top = float(LEGAL.v_truck_max)
        rules_free = dataclasses.replace(rules, stop_walls=[], v_allow=lambda s: np.full(np.shape(s), v_top))
        if hasattr(rules_free, "unobserved"):
            rules_free = dataclasses.replace(rules_free, unobserved=[])
        cases = self._bench_cases(world, X, t_start, m, grade)

        def run(k: int):
            dt_r = k * self.dt
            self.dt_r = dt_r
            # the problems as this tick would pose them (send time from the tick start, not from the clock: the
            # benchmark's own run time must not lengthen the propagation of later samples)
            t_send0 = t_start + t_io + max(dt_r - t_io, 0.0)
            t0 = t_send0 + self.t_d
            out, rc = [], None
            for name, make in cases:
                tw = float(self.search_clock.now())
                start, hist, it, area = make(t0, dt_r)
                keep = self.history
                self.history = hist                      # the case's own commands (its pipe and steering)
                try:
                    v0 = float(start[IV])
                    b_n0 = ACT.normal_decel(v0, m, grade, self.longi, R79)
                    lv0 = tuple(ACT.longitudinal_levels(v0, m, grade, 1, self.longi, b_n0, v_stand=self.v_stand,
                                                        allow_reverse=self.allow_reverse))
                    infl = self._inflation(v0)
                    fc = predict.OccupancyForecast(free, self.route, self.e6.sigma_pred,
                                                   self._horizon_guess(v0, b_n0), self.dt, b_n=b_n0,
                                                   inflation=infl)
                    acts = ActionSet(steer=self._steer_levels(v0, it), lon=lv0, dt=self.dt, dt_r=dt_r)
                    em = max(float(e_map), float(getattr(area, "e_map", 0.0) or 0.0)) if area is not None \
                        else e_map
                    p = self._problem(start, t0, acts, fc, rules_free, it, infl, em, 0.0, 0, None, m, grade, dt_r,
                                      area=area)
                    tw_s = float(self.search_clock.now())
                    self.searcher.solve(p)
                    t_solve = float(self.search_clock.now()) - tw_s
                finally:
                    self.history = keep
                t_work = float(self.search_clock.now()) - tw
                t_min, rc = self._search_report()
                if t_min is None:
                    raise SearchReportMissing("search.Searcher reports no last_stats.t_min_s (benchmark)")
                over, mn = self._split_rows(t_work, t_solve, t_min)
                out.append((name, t_io + over, mn))
            return out, rc
        n = N_BENCH if v <= self.v_stand else 1
        k_max = self._k_max(e_map)
        if k_max is None:
            self.timing.k = 1                       # the requirement fails at dt already: reported by the caller
            calls = 0
        else:
            calls = self.timing.benchmark(run, n, k_max)
        self._emit("timing", "drive", what="E11_benchmark", dt_r=self.timing.dt_r(), n_per_multiple=n,
                   solves=calls * len(cases), runs=calls, k_max=k_max, cases=[c for c, _ in cases],
                   bins={f"{k}:{c}": dict(b) for (k, c), b in self.timing.bins.items()},
                   row_cost_s=self.timing.row_cost, t_io=t_io)

    def _split_rows(self, t_work: float, t_solve: float, t_min_s: float) -> tuple[float, float]:
        """(t_over part, t_min) of a replan's work t_work around one solve of t_solve (search clock), from the
        search's last_stats (rd36): with SearchStats t_dive_s, t_bnb_s, t_near_s, t_over = t_work - their sum
        and t_min = t_dive_s + t_near_s (the minimum search's rows); a search reporting only t_min_s (setup and
        items 5(a), 5(b), 5(d)): t_over = t_work - t_solve and t_min = t_min_s."""
        ss = getattr(self.searcher, "last_stats", None)
        dive, bnb, near = (getattr(ss, n, None) for n in ("t_dive_s", "t_bnb_s", "t_near_s"))
        if dive is not None and bnb is not None and near is not None:
            return max(t_work - (float(dive) + float(bnb) + float(near)), 0.0), float(dive) + float(near)
        return max(t_work - t_solve, 0.0), float(t_min_s)

    def _bench_cases(self, world, X, t_start, m, grade) -> list:
        """rd49's E11 problems as (case, make(t0, dt_r) -> (start, command history, intent, area)), on the
        route's lane frame (P2 lane_frame) at the ego's reference-point arclength s (World.ego_s), the rig
        straight (θ = δ = 0):
          in_C:     the rear axle on the lane centre, heading along the lane, v_truck_max, coasting (pedal lags
                    and pipe 0: the commands that hold the state's lags);
          move:     as in_C but on the lane beside the route's lane (offset by its width, P2's rule where no
                    mapped lane is known: the span's mapped neighbour, else the left side), with a committed
                    R79 lane change into the route's lane (ReplanTiming.PROVISIONAL: the search's move mode is
                    P4's), signalled since t_signal_min (the earliest a move may start), its window over the
                    rig's footprint from the root to the horizon at v_truck_max, and the allowed area built with
                    it (the live area's square);
          move_off: the rig at rest on the lane centre with heading error 2·e_max/l_rig (§2.3.4 envelope, rd49),
                    parking brake on and lags settled, given U_l's top forward level at rest (rd38) one decision
                    step before t0: the root at t0 is the move-off's first in-motion root (propagated, `sched`
                    off, through those commands), its pipe theirs."""
        from .lanegraph import W, AllowedArea, lane_frame
        fr = lane_frame(self.route)
        es = getattr(world, "ego_s", None)
        if es and math.isfinite(float(es[0])):
            s = float(es[0])
        else:
            s = float(fr.project(np.asarray(X, float)[None, :2])[0][0])
        v_top = float(LEGAL.v_truck_max)
        geom = self.geom
        l_rig = float(geom.tractor_front) + float(geom.tractor_rear)
        if geom.L2 is not None:
            l_rig = float(geom.tractor_front) - float(geom.a) + float(geom.trailer_rear)
        e_max = (W - float(geom.w)) / 2.0

        def pose(s_, d_, dpsi=0.0, v_=0.0):
            p = fr.point(np.array([s_]), np.array([d_]))[0]
            i = int(fr.seg_of(np.array([s_]))[0])
            t = np.asarray(fr.a[i], float)
            t = t / float(np.hypot(t[0], t[1]))
            Y = np.zeros(STATE_DIM)
            Y[IX], Y[IZ] = float(p[0]), float(p[1])
            Y[IPSI] = math.atan2(-float(t[0]), -float(t[1])) + dpsi      # rig.py: forward = (-sin ψ, -cos ψ)
            Y[IV], Y[IG] = v_, 1.0
            return Y

        t_far = float(t_start) - self._settle()
        coast = [_Sent(t_far, 0.0, 0.0, 0.0, False)]

        X_c = pose(s, 0.0, v_=v_top)
        cases = [("in_C", lambda t0, dt_r: (X_c, coast, None, None))]

        # move: from the lane beside the route's lane into it
        to_ref = fr.ref_at(s)
        sp = next((q for q in self.route.spans if q.ref == to_ref), None)
        nb = dict(getattr(sp, "neighbours", None) or {}) if sp is not None else {}
        frm = "left" if nb.get("left") is not None or nb.get("right") is None else "right"
        from_ref = nb.get(frm) or dataclasses.replace(to_ref, item=-1)     # not a map lane: P2's offset strip
        w_l = float(fr.width_at(s))
        X_m = pose(s, w_l if frm == "left" else -w_l, v_=v_top)
        b_n_top = ACT.normal_decel(v_top, m, grade, self.longi, R79)
        T_h = self._horizon_guess(v_top, b_n_top)
        it = Intent("lane_change", "right" if frm == "left" else "left", from_ref, to_ref, s - l_rig,
                    s + v_top * T_h + l_rig, float(t_start) - float(R79.t_signal_min), True)
        from . import lanegraph as LG
        IA = getattr(LG, "ItemArea", None)
        if IA is not None:
            # rd69: the committed intent's item area over the route area's virtual square and window
            c_m = tuple(float(q) for q in self._area_c)
            area_m = IA(self.ctx.md, self.route, float(self.area.cell), self._e_max(), intent=it)
            area_m.set_root(c_m, float(self._area_half))
            area_m.hold(self._area_window(np.asarray(c_m, float), float(self._area_half)))
        else:
            area_m = AllowedArea(self.ctx.md, self.route, tuple(float(q) for q in self._area_c),
                                 float(self.area.half), float(self.area.cell), "road", intent=it)
        cases.append(("move", lambda t0, dt_r: (X_m, coast, it, area_m)))

        # move_off: the first in-motion root
        X_r = pose(s, 0.0, dpsi=2.0 * e_max / l_rig)
        lv_r = ACT.longitudinal_levels(0.0, m, grade, 1, self.longi, ACT.normal_decel(0.0, m, grade, self.longi, R79),
                                       v_stand=self.v_stand, allow_reverse=self.allow_reverse)
        top = max((q for q in lv_r if not q.parking_brake), key=lambda q: (float(q.throttle), -float(q.brake)))

        def move_off(t0, dt_r):
            t_m = t0 - self.t_d - dt_r                    # the move-off plan's first send
            hist = [_Sent(t_m - self._settle(), 0.0, 0.0, 0.0, True),
                    _Sent(t_m, 0.0, float(top.throttle), float(top.brake), False)]
            keep = self.history
            self.history = hist
            try:
                Y = self._propagate(X_r, t_m, t0, m, grade, sched=False)
            finally:
                self.history = keep
            return Y, hist, None, None
        cases.append(("move_off", move_off))
        return cases

    def _rest_hold(self, tel, X) -> bool:
        """rd49: the rig stands under PARK_HOLD now: |v| <= v_stand (E5), telemetry shows the parking brake on,
        and the input held (the last one sent) is PARK_HOLD (parking brake, no throttle)."""
        if not self.history:
            return False
        h = self.history[-1]
        return (abs(float(X[IV])) <= self.v_stand and bool(int(_get(tel, "parking_brake", 0) or 0))
                and bool(h.park) and float(h.thr) <= 0.0)

    def _rule_b_sample(self, info) -> None:
        """The online rule (b) sample of this tick's replan (§2.3.6, rd36, rd49), at the control write:
        ReplanTiming.add(t_over, t_min) with t_over and t_min split as in `_split_rows` (the drive log's t_over
        and t_min_rows when the search reports its rows); an at-rest replan (`no_deadline`) is not a sample."""
        got, self._b_sample = self._b_sample, None
        if got is None or self.timing.deterministic or info.t_over is None:
            return
        row_cost, rest, t_solve = got
        if rest:
            self.timing.add(0.0, 0.0, row_cost, at_rest=True)          # no deadline: counted, not sampled
            return
        if info.t_rows is not None and info.t_min_rows is not None:
            t_over, t_min = float(info.t_over), float(info.t_min_rows)
        elif info.t_min_s is not None:
            t_over, t_min = max(float(info.t_over) - float(t_solve), 0.0), float(info.t_min_s)
        else:
            return
        self.timing.add(t_over, t_min, row_cost, at_rest=bool(rest))

    def _requirement_total(self, dt_r: float, e_map: float) -> tuple[float, float, float, float]:
        """(e_q + e_drift, r/2, total, e_max) of the §2.3.6 start-up requirement at dt_r, at v_allow's cap."""
        from .lanegraph import W, raster_cell
        v_top = float(LEGAL.v_truck_max)
        dt_keep = self.dt_r
        self.dt_r = dt_r
        try:
            infl = self._inflation(v_top)
        finally:
            self.dt_r = dt_keep
        r = float(self.area.cell) if self.area is not None else raster_cell(W, float(self.geom.w))
        e_max = (W - float(self.geom.w)) / 2.0
        return infl, r / 2.0, infl + max(float(e_map), r / 2.0), e_max

    def _e_int_missing(self, dt_r: float) -> str:
        return (f"e_int is not measured at dt_r={dt_r:.3f} s (P1 rig.e_int_at, rd24): the inflation e_q and so "
                "C1 cannot be verified")

    def _k_max(self, e_map: float) -> int | None:
        """The largest multiple of dt whose start-up requirement holds (e_q and e_drift grow with dt_r, so the
        requirement fails from some multiple on); None when it fails at dt already. A multiple without a
        measured e_int fails it (its inflation is unknown, `_e_int`)."""
        k = 0
        while True:
            _, _, total, e_max = self._requirement_total((k + 1) * self.dt, e_map)
            if not total < e_max:
                return k or None
            k += 1

    def _requirement(self, dt_r: float, e_map: float) -> DriveStatus | None:
        """§2.3.6 "Delay and drift": e_q + e_drift + max(e_map, r/2) < e_max at the measured dt_r, evaluated
        at the fastest speed a plan may reach (v_allow's cap); logged. If it fails the problem is reported
        infeasible (nothing is tuned to make it pass)."""
        infl, r_half, total, e_max = self._requirement_total(dt_r, e_map)
        self._emit("timing", "drive", what="E11_requirement", dt_r=dt_r, e_q_plus_e_drift=infl, e_map=e_map,
                   r_half=r_half, total=total, e_max=e_max, v=float(LEGAL.v_truck_max))
        if total < e_max:
            return None
        if not math.isfinite(infl):
            return DriveStatus("no_plan", self._e_int_missing(dt_r), math.nan, math.inf, self.plan)
        return DriveStatus("no_plan", f"start-up requirement fails at dt_r={dt_r:.3f} s: e_q + e_drift + "
                           f"max(e_map, r/2) = {total:.3f} m >= e_max = {e_max:.3f} m", math.nan, math.inf, self.plan)

    def _steer_levels(self, v: float, intent: Intent | None = None):
        """P1 actions.steer_levels at v for the current rig (§2.3.3); u_J only with an intent on an R79-class
        road (P5 rules.lc_regime_of of the intent's road items; prefabs are "general"). `intent`: the problem's
        (default the drive's own)."""
        it = self.intent if intent is None else intent
        r79 = False
        if it is not None:
            from .rules import lc_regime_of
            items = [ref.item for ref in (it.from_ref, it.to_ref) if ref is not None and ref.kind == "road"]
            r79 = any(lc_regime_of(self.ctx.md, i) == "r79" for i in items)
        # OnlineE1's failed bins lower u_lim for the rest of the job (§2.3.1 L4)
        return ACT.steer_levels(float(v), self.steer, r79, R79, online=self.online_e1)

    def _u_lim(self, v: float) -> float:
        """C5 input bound u_lim(v) (§2.3.1 L4, §2.3.3): P1 actions.u_lim_at with this job's OnlineE1."""
        return float(ACT.u_lim_at(abs(float(v)), self.steer, self.online_e1))

    def _u_cov(self, v: float) -> float:
        """E1 coverage u_cov(v) (median rule, §2.3.3): P1 actions.u_cov_at."""
        return float(ACT.u_cov_at(abs(float(v)), self.steer))

    def _extrapolated(self, u: float, v: float) -> float | None:
        """§2.3.1 L4: a step with |u| > u_cov(v) is flagged `extrapolated` with its |u|/u_cov; else None."""
        c = self._u_cov(v)
        if c > 0.0 and abs(float(u)) > c:
            return abs(float(u)) / c
        return None

    def _plan_extrapolated(self, plan) -> str:
        """The plan's extrapolated steps as "k:|u|/u_cov" (u_cov at the step's predicted speed)."""
        if plan is None or not len(plan.steer):
            return ""
        out = []
        for k, u in enumerate(np.asarray(plan.steer, float)):
            r = self._extrapolated(float(u), float(np.asarray(plan.states)[k][IV]))
            if r is not None:
                out.append(f"{k}:{r:.3f}")
        return " ".join(out)

    def _e_map(self) -> float:
        """SearchProblem.e_map (§2.3.4): P2's maximum lane-centreline deviation from the map curve on this
        stretch (AllowedArea.e_map, else the maximum of LaneSpan.e_map over the route). Without either (an
        area or route that carries none): the raster's representation term r/2 (the bound the raster test
        already uses, so the lane-frame test is no less conservative), flagged in the event log once."""
        val = getattr(self.area, "e_map", None) if self.area is not None else None
        if val is None and self.route is not None:
            vals = [float(getattr(sp, "e_map")) for sp in self.route.spans if getattr(sp, "e_map", None) is not None]
            val = max(vals) if vals else None
        if val is not None and math.isfinite(float(val)):
            self._e_map_last = float(val)
            return float(val)
        from .lanegraph import W, raster_cell
        r = float(self.area.cell) if self.area is not None else raster_cell(W, float(self.geom.w))
        if not self._e_map_flagged:
            self._emit("open_fact", "drive", what="e_map", note="no e_map on the area or route spans: r/2 used",
                       value=r / 2.0)
            self._e_map_flagged = True
        self._e_map_last = r / 2.0
        return r / 2.0

    def _lane_dp(self, world, X, v) -> DriveStatus | None:
        from . import lanedp
        if self.route is None:
            return DriveStatus("route_invalid", "no lane route", math.nan, math.inf, self.plan)
        es = getattr(world, "ego_s", None)
        ref = self._ego_ref(world)
        due = self._dp_due
        if self.intent is None and not due and es and math.isfinite(es[0]):
            # a change window without an intent inside the DP's own intent room v·(T_signal + T_lc)
            for w in self.route.lc_windows:
                if w.s_open >= es[0] and w.s_open - es[0] <= lanedp.room(v) and \
                        not any(it.from_ref == w.from_ref and it.to_ref == w.to_ref for it in self.intents):
                    due = True
            if ref is not None and self.intent is None and not any(sp.ref == ref for sp in self.route.spans):
                due = True                       # the ego left the route's lanes (no intent explains it)
        if not due:
            return None
        if ref is None or not (es and math.isfinite(es[0])):
            return DriveStatus("route_invalid", "ego not on a lane of the route", math.nan, math.inf, self.plan)
        fc = self.forecast
        vt = (lambda rf, s: fc.lane_speed(rf, s)) if fc is not None else (lambda rf, s: math.inf)
        goal_nodes = {self.route.steps[-1][0]} if self.route.steps else set()
        from . import routing
        # rd27 (§2.3.1 L3, §2.4.1): the identified a_y,valid band table, every speed below the cap (curve speeds
        # by routing.v_curve inside routing), the DP's own table (RigSteering's `kinematic` is the identified one)
        a_y = routing.ay_bands(self.steer if self.steer is not None else self.steer_id)

        # the reroute cost goes into the new route (lanedp keeps it in the route's togo): it must not capture the
        # Drive, or Drive -> route -> togo -> reroute -> Drive is a reference cycle that keeps the Drive and its
        # area raster alive until the cyclic collector runs (the p6 suite's 15.6 GB)
        md, limits = self.ctx.md, self.limits

        def reroute(node, d):
            got = routing.route_time_cost(md, [(node, d, 0.0)], goal_nodes, limits, a_y)
            return got[1] if got and got[0] else math.inf
        try:
            s_dp = float(es[0]) - rig_back(world.ego.X, self.geom)
            if self.route.spans:
                s_dp = max(s_dp, float(self.route.spans[0].s0))      # not before the current route's start
            # es is the route's arclength along its planned lanes (RouteGeo); lane_plan's ego_s is the DP's
            # s on the same steps (item lengths): lanedp converts (module docstring "Route coordinate s")
            s_dp = lanedp.dp_s(self.route, s_dp)
            route, intents = lanedp.lane_plan(self.ctx.md, self.route.steps, ref, s_dp, self.limits, vt,
                                              self.sigma_T, reroute, self.goal, geom=self.geom)
            route = lead_in(route, self.est.book, world.ego.X, self.geom)
            if self.task.stop_at_end:
                route = entry_turn(route, self.goal)
        except Exception as e:                         # the DP cannot place the ego on this route
            return DriveStatus("route_invalid", f"lane DP: {e!r}", float(es[0]), math.inf, self.plan)
        if route.lex and route.lex[0] > 0:
            return DriveStatus("route_invalid", f"lane DP misses the route (lex {route.lex[:2]})", float(es[0]),
                               math.inf, self.plan)
        self.route = route
        self.intents = list(intents)
        self.intent = next((it for it in self.intents if it.to_ref is not None), None)
        self._dp_due = False
        self.area = None                                 # route changed: rebuild the raster
        self.plan = None                                 # a new route frame: no incumbent across routes
        return None

    def _intent_update(self, plan, world) -> None:
        it = self.intent
        if it is None:
            return
        stt = plan.intent_status
        if not it.committed and stt == "committed":
            self.intent = dataclasses.replace(it, committed=True, t_signal_on=None)
            self._emit("intent", "committed", side=it.side, from_ref=it.from_ref, to_ref=it.to_ref)
        elif it.committed and it.t_signal_on is None and world.ego.blinker == it.side and \
                getattr(world, "blinker_since", None) is not None:
            self.intent = dataclasses.replace(it, t_signal_on=float(world.blinker_since))
        if stt == "dropped" or (stt == "completing" and self._in_target(plan)):
            self._emit("intent", stt, side=it.side, expansions=plan.expansions, complete=plan.complete,
                       lex=plan.lex)
            if stt == "completing":
                self.lane_changes_done += 1
            self.intent = None
            self._dp_due = True
            self.area = None

    def _in_target(self, plan) -> bool:
        """The whole measured footprint in the target lane (search phase 2 at the root)."""
        it = self.intent
        if it is None or self.area is None or it.to_ref not in list(self.area.lanes):
            return False
        X = self._last_world.ego.X
        pts = RIG.footprint_points(np.asarray(X, float)[None], self.geom, float(self.area.cell))[0]
        lid = np.asarray(self.area.lane_at(pts)).reshape(-1)
        return bool((lid == list(self.area.lanes).index(it.to_ref)).all())

    # ------------------------------------------------------------------ area mode (rd47, §2.3.8, §3.6)
    def _area_v_allow(self, world) -> float:
        """rd47 "C4 with no route": min(nav_speed_limit now, v_truck_max); no posted limit (0 or not finite):
        v_truck_max."""
        v_top = float(LEGAL.v_truck_max)
        vl = float(getattr(world.ego, "v_limit_now", math.nan))
        return min(vl, v_top) if (math.isfinite(vl) and vl > 0.0) else v_top

    def _goal_points(self) -> np.ndarray:
        """The goal's points: GoalSpec.polygon (trigger, pose), else its pose point (gate, mark)."""
        g = self.goal
        if getattr(g, "polygon", None) is not None and len(g.polygon):
            return np.asarray(g.polygon, float).reshape(-1, 2)
        if getattr(g, "pose", None) is not None:
            return np.array([[float(g.pose[0]), float(g.pose[1])]])
        return np.zeros((0, 2))

    def _ensure_area_mode(self, X) -> DriveStatus | None:
        """rd47 (§2.3.4, §3.6): the area raster, AllowedArea(mode="area"), built once (the yard does not move;
        parked vehicles are C2's, from the forecast, not the raster). Its patch is the static part rd61 names:
        RoadPatch's paved areas and lanes minus the solids it keeps, without vehicles or learned contacts. The
        lanes near the square, and the paved areas and kept solids of every prefab that holds a point of the
        rig's footprint or of the goal (roadjoin.prefab_patch: map colours 0/1 drivable, 2/3 obstacles; a prefab
        holds a point when the point lies in one of its paved polygons or within W/2 of one of its branches);
        no such prefab: the lanes only (roadjoin.RoadPatch). The square holds the footprint, the goal and those
        prefabs' paved polygons, plus l_rig (the farthest a footprint point lies from the rear axle) and two
        cells (the clearance's bilinear stencil)."""
        if self.area is not None:
            return None
        from matplotlib.path import Path as MplPath
        from . import roadjoin as RJ
        from .lanegraph import W, raster_cell
        md = self.ctx.md
        if md is None:
            return DriveStatus("no_plan", "area mode needs the map (ctx.md)", math.nan, math.inf, None)
        geom = self.geom
        cell = float(raster_cell(W, float(geom.w)))
        l_rig = float(geom.tractor_front) + float(geom.tractor_rear)
        if geom.L2 is not None:
            l_rig = float(geom.tractor_front) - float(geom.a) + float(geom.trailer_rear)
        fp = np.asarray(RIG.footprint_points(np.asarray(X, float)[None], geom, cell, outline="outer")[0], float)
        pts = np.vstack([fp, self._goal_points()])

        def square(P):
            lo, hi = P.min(axis=0), P.max(axis=0)
            return tuple(((lo + hi) / 2.0).tolist()), float(np.max(hi - lo) / 2.0) + l_rig + 2.0 * cell
        center, half = square(pts)
        kept = []
        cand = sorted({u for q in pts for u in md.items_near(float(q[0]), float(q[1]), 0.0) if u in md.prefabs})
        for uid in cand:
            pf = md.prefabs[uid]
            rp = RJ.prefab_patch(md, pf, center=center, half=half, with_vehicles=False)
            inside = any(bool(MplPath(np.asarray(a, float)).contains_points(pts).any()) for a in rp.areas)
            if not inside:
                for _br, w in md.prefab_branches(pf):
                    w = np.asarray(w, float)
                    if len(w) < 2:
                        continue
                    a, b = w[:-1], w[1:]
                    ab = b - a
                    L2 = np.maximum(np.einsum("ij,ij->i", ab, ab), 1e-300)
                    tt = np.clip(np.einsum("kij,ij->ki", pts[:, None, :] - a[None], ab) / L2, 0.0, 1.0)
                    d = np.linalg.norm(pts[:, None, :] - (a[None] + tt[..., None] * ab[None]), axis=2)
                    if float(d.min()) <= W / 2.0:
                        inside = True
                        break
            if inside:
                kept.append((uid, rp))
        allp = [pts] + [np.asarray(a, float) for _u, rp in kept for a in rp.areas]
        center, half = square(np.vstack(allp))
        lanes_patch = RJ.RoadPatch(md, None, center=center, half=half, with_vehicles=False)
        import types
        patch = types.SimpleNamespace(
            lanes=list(lanes_patch.lanes),
            areas=[a for _u, rp in kept for a in rp.areas],
            solids=[s for _u, rp in kept for s in rp.solids],
            obstacles=[], learned=[])
        area = self._allowed_area(md, None, center, half, cell, "area", patch=patch)
        if isinstance(area, DriveStatus):
            return area
        self.area = area
        self._area_c = np.asarray(center, float)
        self._area_info = {"center": list(center), "half": half, "cell": cell,
                           "prefabs": [int(u) for u, _rp in kept], "candidates": [int(u) for u in cand]}
        self._emit("drive", "drive", what="area_raster", **self._area_info)
        return None

    def _mark_track(self, X) -> None:
        """rd47 mark pass, measured (§2.3.8, P9b's crossing) between the previous tick's measured state and this
        one, by P4a's single definition (search_area._mark_phase: phase 0 -> 1 when the tractor's reference point,
        RigGeometry.tractor_ref ahead of the rear axle, crosses the mark with |lateral| <= w/2; 1 -> 2 likewise
        for the trailer's, trailer_ref ahead of the kingpin). Passed to the search as `mark_phase` (P4a's root
        starts each solve at phase 0; reported). Without the reference offsets nothing is tracked (the search
        refuses the goal, rd47 P1)."""
        g = self.goal
        if getattr(g, "kind", None) != "mark" or g.pose is None or self.geom is None or self._mark_phase >= 2:
            return
        geom = self.geom
        tr, tl = getattr(geom, "tractor_ref", None), getattr(geom, "trailer_ref", None)
        if tr is None or tl is None:
            return
        import types
        from .search_area import _mark_phase
        X = np.asarray(X, float).copy()
        prev, self._mark_prev = getattr(self, "_mark_prev", None), X
        if prev is None:
            return
        G = types.SimpleNamespace(mark=np.array([float(g.pose[0]), float(g.pose[1])]), ref=(float(tr), float(tl)))
        self._mark_phase = int(_mark_phase(G, geom, prev, X, self._mark_phase))

    def _area_arrived(self, s: float, eta: float) -> DriveStatus | None:
        """rd47 arrival in area mode, standing: the mark measured passed by both reference points (_mark_track);
        any other goal (tested at rest, held by PARK_HOLD): the search proved (found, complete) that the plan
        from here stays at rest, i.e. the root is in the goal (AreaSearcher's at-goal hold plan)."""
        g = self.goal
        if getattr(g, "kind", None) == "mark":
            if self._mark_phase >= 2:
                return DriveStatus("arrived", "both reference points passed the mark, standing", s, 0.0, self.plan)
            return None
        pl = self.plan
        # a plan with no step proves nothing (P4a's incumbent-proven plan has none; reported)
        if pl is not None and bool(getattr(pl, "found", False)) and bool(pl.complete) and len(pl.steer) and \
                bool(np.all(np.abs(np.asarray(pl.states, float)[:, IV]) <= self.v_stand)):
            return DriveStatus("arrived", f"at the {getattr(g, 'kind', 'goal')} goal, held", s, 0.0, pl)
        return None

    def _benchmark_area(self, world, X, t_start, t_io, v, m, grade, b_n, rules, lv, e_map) -> None:
        """E11 start-up benchmark of an area drive (rd47; ReplanTiming.AREA): with no route rd49's road problems
        cannot be posed, so the sample is the area problem as this tick poses it (live root, live forecast, no
        incumbent) solved at budget 0 (the area search's minimum: root, deadline checks, fallback): t_over = t_io
        + the problem's build + the solve's work outside it, t_min = the solve. N_BENCH runs per multiple while
        the rig stands, one while it moves (ReplanTiming.benchmark)."""
        from . import predict
        t_x = float(world.ego.t)

        def run(k: int):
            dt_r = k * self.dt
            self.dt_r = dt_r
            t_send0 = t_start + t_io + max(dt_r - t_io, 0.0)
            t0 = t_send0 + self.t_d
            tw = float(self.search_clock.now())
            start = self._propagate(X, t_x, t0, m, grade, t_tick=t_start)
            v0 = abs(float(start[IV]))
            infl = self._inflation(v0)
            fc = predict.OccupancyForecast(world, None, self.e6.sigma_pred, self._horizon_guess(v0, b_n), self.dt,
                                           b_n=b_n, inflation=infl)
            acts = ActionSet(steer=self._steer_levels(v0), lon=lv, dt=self.dt, dt_r=dt_r)
            p = self._problem(start, t0, acts, fc, rules, None, infl, e_map, 0.0, 0, None, m, grade, dt_r)
            tw_s = float(self.search_clock.now())
            self.searcher.solve(p)
            t_solve = float(self.search_clock.now()) - tw_s
            t_work = float(self.search_clock.now()) - tw
            return [(ReplanTiming.AREA, t_io + max(t_work - t_solve, 0.0), t_solve)], None
        n = N_BENCH if v <= self.v_stand else 1
        calls = self.timing.benchmark(run, n, None)
        self._emit("timing", "drive", what="E11_benchmark", dt_r=self.timing.dt_r(), n_per_multiple=n,
                   solves=calls, runs=calls, k_max=None, cases=[ReplanTiming.AREA],
                   bins={f"{k}:{c}": dict(b) for (k, c), b in self.timing.bins.items()},
                   row_cost_s=self.timing.row_cost, t_io=t_io)

    def _horizon_guess(self, v, b_n) -> float:
        """Forecast grid length: the previous plan's horizon, else §2.3.6 T_stop ≈ d_b + τ_b + t_d + v/b_n.
        The forecast extends itself when the search queries beyond it (predict._extend)."""
        if self.plan is not None and len(self.plan.steer):
            return len(self.plan.steer) * float(self.plan.dt) + self.dt_r
        lo = self.longi
        return float(getattr(lo, "brake_delay", 0.0) or 0.0) + float(getattr(lo, "brake_lag", 0.0) or 0.0) + \
            self.t_d + self.dt_r + v / max(b_n, 1e-300)

    def _reach(self, v, b_n, X=None) -> float:
        """The raster square's reach from the rig (computation bound for the square, never a plan input): the
        larger of
          * the moving part of §2.3.6's horizon at the fastest allowed speed v_top = max(v, v_truck_max):
            v_top·(max(T_stop(v_top), t_signal_max + T_lc) + dt_r), with the doc's T_stop = d_b + τ_b + t_d +
            v_top/b_n (the stop C9 needs, the lane change C7 needs, one replan), and
          * the previous plan's own rows: the farthest of its states from the rig X (where its rows really go),
        plus the rig length. Not the previous plan's length times v_top: P4's plan at rest on S13-uk-rb-right
        (P11 smoke) was an 11,271-step PARK_HOLD (near part 699 s at dt_r 0.062 s) that stands
        still, and 699 s at 25 m/s made a 17.5 km reach, a 35 km half square, n = 143,513 cells per side and a
        76.7 GiB allocation. inf when b_n <= 0 (no normal stop: the caller refuses the area)."""
        v_top = max(abs(float(v)), float(LEGAL.v_truck_max))
        T = self._cap_time(v_top, b_n)
        if not math.isfinite(T):
            return math.inf
        m, grade = self._mass_grade()
        d_tail = self._d_tail_interim(v_top, m, grade, abs(float(v)), b_n)
        if not math.isfinite(d_tail):
            return math.inf
        l_rig = self._l_rig()
        d_plan = 0.0
        pl = self.plan
        S = getattr(pl, "states", None) if pl is not None else None
        if S is not None and X is not None and len(S):
            S = np.asarray(S, float)
            d = np.hypot(S[:, IX] - float(X[IX]), S[:, IZ] - float(X[IZ]))
            d = d[np.isfinite(d)]
            d_plan = float(d.max()) if len(d) else 0.0
        # rd67: half_need = max(v_top·T_h + d_tail, d_inc) + l_rig + r (interim: T_h is the cap's, P4's
        # Searcher.extent pending), half_cap = v_top·T + d_tail + l_rig + r; the allocation stays 2·reach until the
        # decision, so a need beyond the cap is only logged (area.truncated, at each build)
        r = self.area_cell()
        self._extent = {"half_need": max(v_top * T + d_tail, d_plan) + l_rig + r,
                        "half_cap": v_top * T + d_tail + l_rig + r, "T_h": T, "term": "cap (interim)",
                        "d_inc": d_plan, "d_tail": d_tail, "d_tail_source": "interim: P1 models (P4 extent pending)",
                        "v_top": v_top}
        return max(v_top * T + d_tail, d_plan) + l_rig

    def _cap_time(self, v_top: float, b_n: float) -> float:
        """rd67's cap time max(T_stop(v_top), t_signal_max + T_lc) + dt_r, T_stop = d_b + τ_b + t_d + v_top/b_n
        (the doc's T_stop); inf when b_n <= 0."""
        if not (float(b_n) > 0.0):
            return math.inf
        lo = self.longi
        T_stop = float(getattr(lo, "brake_delay", 0.0) or 0.0) + float(getattr(lo, "brake_lag", 0.0) or 0.0) + \
            self.t_d + v_top / float(b_n)
        T_lc = ACT.lane_change_time(LEGAL_W(), R79.a_lat_move, R79.jerk_avg)
        return max(T_stop, R79.t_signal_max + T_lc) + float(self.dt_r)

    def _l_rig(self) -> float:
        g = self.geom
        if g.L2 is not None:
            return float(g.tractor_front) - float(g.a) + float(g.trailer_rear)
        return float(g.tractor_front) + float(g.tractor_rear)

    def _mass_grade(self) -> tuple:
        """(mass, grade) of the last estimate; (None, 0.0) before the first (the model's reference mass)."""
        w = self._last_world
        if w is None:
            return None, 0.0
        m = w.ego.mass_kg if math.isfinite(w.ego.mass_kg) else None
        return m, float(w.ego.grade or 0.0)

    def area_cell(self) -> float:
        """The road raster's cell r = lanegraph.raster_cell(W, geom.w) (§2.3.4), as _ensure_area builds it."""
        from .lanegraph import W, raster_cell
        return float(raster_cell(W, float(self.geom.w)))

    def area_half_cap(self, v: float = 0.0, b_n: float | None = None) -> float:
        """rd67's half_cap (m): v_top·(max(T_stop(v_top), t_signal_max + T_lc) + dt_r) + d_tail(v_top) + l_rig + r,
        v_top = max(|v|, v_truck_max); b_n None: actions.normal_decel(v_top, m, grade, longi, R79) at the last
        estimate's mass and grade (before the first: the model's reference mass, grade 0). d_tail is the interim
        bound (`_d_tail_interim`) until P4's Searcher.extent lands. Needs the rig's geometry (after the first
        tick's rig init), the longitudinal model and dt_r; no area, no plan. inf when b_n <= 0."""
        v_top = max(abs(float(v)), float(LEGAL.v_truck_max))
        m, grade = self._mass_grade()
        if b_n is None:
            b_n = ACT.normal_decel(v_top, m, grade, self.longi, R79)
        T = self._cap_time(v_top, b_n)
        if not math.isfinite(T):
            return math.inf
        d_tail = self._d_tail_interim(v_top, m, grade)          # root-free: P4's nb_lo
        return v_top * T + d_tail + self._l_rig() + self.area_cell()

    def _d_tail_interim(self, v_top: float, m, grade: float, v0: float | None = None, b_n0: float | None = None) -> float:
        """rd67 d_tail(v_top) = v'·t_p + v'²/(2·b_low), v' = v_top + a_up·t_p + V_lag: the C9 brake-to-stop
        distance after the horizon's end. INTERIM (decision) until P4's Searcher.extent gives P4's
        own terms: each term bounds P4's (search._Ctx.t_stop_ub, rd25) from P1's model (ident.LongitudinalModel:
        A = (u_t p - (1 - u_t) e_p)/max(v, v_c) - r0 - r2 v² - λ g sin θ - min(k_b u_b, b_sat)), so the
        distance is at least P4's:
          t_p = P·dt_r + max(d_t, d_b), P = max(n_t, n_b) at dt_r (P4's own);
          a_up = A(0, 1, 0) at the lowest grade of G (A at full throttle is largest at v = 0);
          V_lag = L_t·τ_t + L_b·τ_b, |u0 - c| <= 1: L_t = A(0, 1, 0) - A(0, 0, 0) = (p + e_p)/v_c, the largest
            throttle sensitivity; L_b = k_b, the brake axis' largest slope;
          b_low = the least of -max A(v, 0, c_lo(g), g) over v in [0, v'] and g in G: c_lo(g) the least of the
            B_n pedal at the root (inputs_for(-b_n), down to the pedal grid) and P4's nb_lo (p* at 0, v_c and
            1.25·v_top + 1, above P4's table top), A's largest over [0, v'] at 0, v_c, v' and the drag
            optimum (e_p/(2 r2))^(1/3) (A is concave on [v_c, v']).
        G: the grade the replan passes P4 (the measured one) and every route chord grade. inf when b_low <= 0 or the
        model has no parameters (params_for)."""
        lo = self.longi
        pf = getattr(lo, "params_for", None)
        if not callable(pf):
            return math.inf
        Pm = pf(m)
        d_t = float(getattr(lo, "throttle_delay", 0.0) or 0.0)
        d_b = float(getattr(lo, "brake_delay", 0.0) or 0.0)
        dt_r = float(self.dt_r)
        P = max(ACT.command_pipe_length(d_t, self.t_d, dt_r), ACT.command_pipe_length(d_b, self.t_d, dt_r))
        t_p = P * dt_r + max(d_t, d_b)
        G = sorted({float(grade)} | {float(g) for (_a, _b, g) in self._route_grades()})
        a_up = max(0.0, float(lo.accel(0.0, 1.0, 0.0, m, G[0])))
        L_t = float(lo.accel(0.0, 1.0, 0.0, m, 0.0)) - float(lo.accel(0.0, 0.0, 0.0, m, 0.0))
        L_b = float(Pm["k_b"])
        tau_t = float(getattr(lo, "throttle_lag", 0.0) or 0.0)
        tau_b = float(getattr(lo, "brake_lag", 0.0) or 0.0)
        v1 = float(v_top) + a_up * t_p + abs(L_t) * tau_t + abs(L_b) * tau_b
        v_c, e_p, r2 = float(Pm["v_c"]), float(Pm["e_p"]), float(Pm["r2"])
        cand = [0.0, min(v_c, v1), v1]
        if e_p > 0.0 and r2 > 0.0:
            cand.append(min(max((e_p / (2.0 * r2)) ** (1.0 / 3.0), v_c), v1))
        AX = float(ACT._AXIS_STEPS)
        a_ref = float(R79.a_rear)
        s_top = 1.25 * float(v_top) + 1.0
        b_low = math.inf
        for g in G:
            p_star = np.asarray(ACT._normal_pedal(np.array([0.0, v_c, s_top]), m, g, lo, a_ref, Pm), float)
            c = math.floor(float(np.min(p_star)) * AX) / AX
            if v0 is not None and b_n0 is not None and math.isfinite(float(b_n0)):
                c = min(c, math.floor(float(lo.inputs_for(-float(b_n0), float(v0), m, g)[1]) * AX) / AX)
            a = max(float(lo.accel(q, 0.0, c, m, g)) for q in cand)
            b_low = min(b_low, -a)
        if not b_low > 0.0:
            return math.inf
        return v1 * t_p + v1 * v1 / (2.0 * b_low)

    def _ensure_area(self, X, v, b_n) -> DriveStatus | None:
        from .lanegraph import W, raster_cell
        key = (id(self.route), None if self.intent is None else (self.intent.from_ref, self.intent.to_ref))
        p = np.array([float(X[IX]), float(X[IZ])])
        reach = self._reach(v, b_n, X)
        if not (np.isfinite(p).all() and math.isfinite(reach)):
            return DriveStatus("no_plan", f"no allowed area: centre {p.tolist()}, reach {reach} (b_n {float(b_n)})",
                               math.nan, math.inf, self.plan)
        from . import lanegraph as LG
        IA = getattr(LG, "ItemArea", None)
        if IA is not None:
            return self._ensure_item_area(IA, p)
        if self.area is not None and key == self._area_key:
            # the raster square holds every point within `half` of its centre: rebuild when the plan's
            # reach from the ego would leave it (computation)
            if float(np.max(np.abs(p - self._area_c))) + reach <= self.area.half:
                return
        it = self.intent
        it_c = dataclasses.replace(it, committed=True) if it is not None else None
        cell = raster_cell(W, float(self.geom.w))
        half = 2.0 * reach                    # computation: one rebuild per `reach` of travel
        ex = getattr(self, "_extent", None)
        if ex and ex["half_need"] > ex["half_cap"]:
            # rd67: the need beyond the cap (logged; the allocation change waits for the decision)
            self._emit("drive", "drive", what="area.truncated", half_alloc=half, **ex)
        area = self._allowed_area(self.ctx.md, self.route, (float(p[0]), float(p[1])), half, cell, "road",
                                  intent=it_c)
        if isinstance(area, DriveStatus):
            return area
        self.area = area
        self._area_key = key
        self._area_c = p
        self._area_reach = reach
        return None

    def _ensure_item_area(self, IA, p) -> DriveStatus | None:
        """rd69 (§2.3.4, P2's per-item rasters): the route's ItemArea, held per replan over a virtual square centred
        on the root with half min(half_need, half_cap) (rd67; C1 reads every point outside it as not allowed), and
        holding the window's items (`_area_window`). A new ItemArea on a reroute (a new route object); a new
        commitment is `set_intent` on the same one. half_need > half_cap logs `area.truncated`; a hold that
        builds or drops items logs `area.hold`; P2's AreaTooLarge is a no_plan status (`area.too_large`)."""
        from .lanegraph import W, raster_cell
        ex = self._extent
        half = min(float(ex["half_need"]), float(ex["half_cap"]))
        if ex["half_need"] > ex["half_cap"]:
            self._emit("drive", "drive", what="area.truncated", half_alloc=half, **ex)
        it = self.intent
        it_c = dataclasses.replace(it, committed=True) if it is not None else None
        ikey = None if it is None else (it.from_ref, it.to_ref)
        center = (float(p[0]), float(p[1]))

        def build():
            if not isinstance(self.area, IA) or self._area_key != id(self.route):
                self.area = None
                self.area = IA(self.ctx.md, self.route, raster_cell(W, float(self.geom.w)), self._e_max(),
                               intent=it_c)
                self._area_key, self._area_ikey = id(self.route), ikey
            elif self._area_ikey != ikey:
                self.area.set_intent(it_c)
                self._area_ikey = ikey
            r0 = self.area.set_root(center, half)
            r1 = self.area.hold(self._area_window(p, half))
            return r0, r1
        got = self._item_call(build, "road", center, half)
        if isinstance(got, DriveStatus):
            self.area = None
            return got
        r0, r1 = got
        if r1.get("built") or r1.get("dropped"):
            self._emit("drive", "drive", what="area.hold", built=list(r1.get("built") or ()),
                       dropped=list(r1.get("dropped") or ()), build_s=float(r0.get("build_s", 0.0)) +
                       float(r1.get("build_s", 0.0)), cells=r1.get("cells"), half=half)
        self._area_c = p
        self._area_half = half
        self._area_reach = half
        return None

    def _e_max(self) -> float:
        """e_max = (W - w)/2 (§2.3.4): the rig's lateral room in a legal lane."""
        from .lanegraph import W
        return (float(W) - float(self.geom.w)) / 2.0

    def _item_call(self, fn, mode, center, half):
        """Run an ItemArea call; P2's refusal (lanegraph.AreaTooLarge: the held cells exceed the available
        memory) is the no_plan status, logged `area.too_large` (rd67 memory guard); anything else propagates."""
        from . import lanegraph as LG
        refused = getattr(LG, "AreaTooLarge", None)
        try:
            return fn()
        except Exception as e:  # noqa: BLE001 - only P2's refusal is a status
            if refused is None or not isinstance(e, refused):
                raise
            self._emit("drive", "drive", what="area.too_large", mode=mode, center=list(map(float, center)),
                       half=float(half), why=str(e))
            return DriveStatus("no_plan", f"P2 refused the {mode} item area: {e}", math.nan, math.inf, self.plan)

    def _route_items(self) -> list:
        """(s0, s1, item, lo, hi) per route span: its route-s range (s0 plus its centreline's length, as
        `_route_grades` measures it) and its centreline's bounding box, cached per route."""
        r = self.route
        if self._ri_route is r:
            return self._ri
        out = []
        for sp in (r.spans if r is not None else ()):
            c = np.asarray(sp.centre, float).reshape(-1, 2)
            if not len(c):
                continue
            ln = float(np.sum(np.hypot(*np.diff(c, axis=0).T))) if len(c) > 1 else 0.0
            out.append((float(sp.s0), float(sp.s0) + ln, int(sp.ref.item), c.min(axis=0), c.max(axis=0)))
        self._ri_route, self._ri = r, out
        return out

    def _area_window(self, p, half) -> list:
        """rd69's window: the route items within `half` ahead of the rig's reference point and l_rig behind it
        along the route (route arclength bounds the distance a row covers, so every row in the virtual square lies
        on them), from the rig's route position (world.ego_s); off the route, the items whose span centreline,
        widened by half a legal lane and the item area's pad, meets the square."""
        from .lanegraph import W
        es = getattr(self._last_world, "ego_s", None) if self._last_world is not None else None
        rows = self._route_items()
        if es and math.isfinite(float(es[0])):
            s_lo, s_hi = float(es[0]) - self._l_rig(), float(es[0]) + float(half)
            got = {it for (s0, s1, it, _lo, _hi) in rows if s1 >= s_lo and s0 <= s_hi}
        else:
            pad = float(getattr(self.area, "pad", 0.0) or 0.0) + float(W) / 2.0
            got = {it for (_s0, _s1, it, lo, hi) in rows
                   if np.all(lo - pad <= np.asarray(p, float) + half) and np.all(hi + pad >= np.asarray(p, float) - half)}
        return sorted(got)

    def _allowed_area(self, md, route, center, half, cell, mode, **kw):
        """P2 AllowedArea, or the no_plan status when P2 refuses the square (lanegraph.AreaTooLarge, raised
        before any allocation) or its centre / half is not finite."""
        from . import lanegraph as LG
        if not (math.isfinite(float(center[0])) and math.isfinite(float(center[1])) and math.isfinite(float(half))):
            return DriveStatus("no_plan", f"no {mode} area: centre {tuple(center)}, half {half}", math.nan, math.inf,
                               self.plan)
        refused = getattr(LG, "AreaTooLarge", None)
        try:
            return LG.AllowedArea(md, route, center, half, cell, mode, **kw)
        except Exception as e:  # noqa: BLE001 - only P2's refusal is a status; anything else propagates
            if refused is None or not isinstance(e, refused):
                raise
            self._emit("drive", "drive", what="area.too_large", mode=mode, center=list(map(float, center)),
                       half=float(half), cell=float(cell), why=str(e))
            return DriveStatus("no_plan", f"P2 refused the {mode} area: {e}", math.nan, math.inf, self.plan)

    def _paved_at(self, X, pts):
        """The map's paved polygons around the rig (§2.6.1 OFF_ROAD: "the footprint is not inside any paved
        polygon"): P2 AllowedArea without a route and with the shoulder strips, i.e. every lane of every item
        near the square in both directions, the prefabs' branch bands and road polygons, and the near-side
        shoulders, at the route area's cell. The square is centred on the rig with half size 2·ext (ext = the
        footprint's extent from the reference point; computation: one rebuild per ext of travel) and rebuilt
        when a footprint point comes within the bilinear stencil (2 cells) of its blocked border."""
        p = np.array([float(X[IX]), float(X[IZ])])
        cell = float(self.area.cell)
        P = np.asarray(pts, float)
        from . import lanegraph as LG
        IA = getattr(LG, "ItemArea", None)
        if IA is not None:
            # rd69: the paved union on P2's items near the rig, over the virtual square of the footprint's extent
            ext = float(np.max(np.abs(P - p)))
            center = (float(p[0]), float(p[1]))

            def build():
                if not isinstance(self.paved, IA):
                    self.paved = None
                    self.paved = IA(self.ctx.md, None, cell, self._e_max(), emergency=True)
                self.paved.set_root(center, ext)
                self.paved.hold(LG.items_near(self.ctx.md, center, ext))
                return self.paved
            got = self._item_call(build, "paved", center, ext)
            if isinstance(got, DriveStatus):
                self.paved = None
                return None
            return got
        sq = self.paved
        if sq is not None:
            c0 = sq.lo + sq.n * sq.cell / 2.0
            if float(np.max(np.abs(P - c0))) <= sq.half - 2.0 * cell:
                return sq
        ext = float(np.max(np.abs(P - p)))
        sq = self._allowed_area(self.ctx.md, None, (float(p[0]), float(p[1])), 2.0 * ext, cell, "road",
                                emergency=True)
        if isinstance(sq, DriveStatus):
            return None                       # refused (logged): the off-road test uses the route's area alone
        self.paved = sq
        return self.paved

    def _inflation(self, v) -> float:
        """SearchProblem.inflation = e_q + e_drift (§2.3.6 "Delay and drift"; each check adds its own
        representation term, e_map or r/2, §2.3.4), at the largest input |u| = u_lim, for a step starting at
        speed v: e_q = v²·k·u_lim·dt_r³/(6·L_eff) + e_int(v), the lateral effect of one decision step at the
        largest level plus the measured integration error of a step from v (rd24, `_e_int`);
        e_drift = ½·(σ_ay ⊕ v²·h1(v)·u_lim·(dt_r + t_d)/L_eff)·(dt_r + t_d)², the second term the
        |u|-proportional δ-rate noise (§2.3.1 L4: h1 = SteeringModel.h1_at, 0.5·k(v) until published).
        NaN when e_int is not measured at dt_r: the inflation is then unknown (no check passes with it)."""
        st = self.steer if self.steer is not None else self.steer_id
        av = abs(float(v))
        k = float(st.k(av))
        Le = st.L_eff(av)
        Le = float(Le) if Le is not None else float(self.geom.L)
        u_lim = self._u_lim(av)
        e_q = av * av * k * u_lim * self.dt_r ** 3 / (6.0 * Le)
        s_ay = float(getattr(st, "sigma_ay", 0.0) or 0.0)
        h1 = float(ACT.h1_at(av, st))       # P1: SteeringModel.h1_at, else the §2.3.1 L4 bootstrap 0.5·k(v)
        T = self._dt_r_measured() + self.t_d
        e_drift = 0.5 * math.hypot(s_ay, av * av * h1 * u_lim * T / Le) * T ** 2
        if self.task.mode == "area":
            # rd47 "e_int": area rows step at dt, so over a replan period the inflation carries (dt_r/dt)·e_int(v,
            # dt) from the k = 1 table (§3.2, rd42)
            try:
                e_int = (self.dt_r / self.dt) * float(RIG.e_int_at(av, self.dt))
            except ValueError:
                e_int = math.nan
            return e_q + e_int + e_drift
        return e_q + self._e_int(av) + e_drift

    def _e_int(self, v: float) -> float:
        """e_int(|v|) (m): the measured RK4 integration error of a decision step starting at speed |v|, at the
        drive's dt_r (P1 rig.e_int_at, rd24; part of e_q, as the search's own step inflation). NaN when no
        table is measured at this dt_r (rig.e_int_at's ValueError): the start-up requirement then fails at
        it and a replan there reports no plan, as the search rejects C1 at such a dt_r."""
        try:
            return float(RIG.e_int_at(abs(float(v)), self.dt_r))
        except ValueError:
            return math.nan

    def _dt_r_measured(self) -> float:
        """The replan interval for e_drift: its measured p99 once a p99 is defined (n ≥ 1/(1-0.99), P),
        never below the nominal dt_r."""
        n = len(self.replan_intervals)
        if n >= 100:
            return max(self.dt_r, float(np.quantile(self.replan_intervals[-1000:], 0.99)))
        return self.dt_r

    def _togo_fn(self, area=None):
        area, geom = (self.area if area is None else area), self.geom

        def togo(Xs):
            Xs = np.atleast_2d(np.asarray(Xs, float))
            psi = Xs[:, IPSI]
            fx = Xs[:, IX] - geom.tractor_front * np.sin(psi)
            fz = Xs[:, IZ] - geom.tractor_front * np.cos(psi)
            val = np.asarray(area.togo_at(np.stack([fx, fz], axis=1)), float)
            return np.where(np.isfinite(val), val, np.inf)
        return togo

    def _lon_pipe(self, t0, dt_r) -> list:
        """Commands already sent (or held) and still inside their pure delay at t0 - t_d, oldest first, one per
        decision step dt_r (§2.3.1 L2: command_pipe_length steps per channel at the search's step)."""
        lo = self.longi
        n = max(ACT.command_pipe_length(float(getattr(lo, "throttle_delay", 0.0) or 0.0), self.t_d, dt_r),
                ACT.command_pipe_length(float(getattr(lo, "brake_delay", 0.0) or 0.0), self.t_d, dt_r))
        out = []
        for j in range(n):
            ts = t0 - self.t_d - (n - j) * dt_r
            h = self._sent_at(ts)
            # a sent command is a fixed pedal (a normal level's law was evaluated when it was sent): normal=False,
            # so rig.step does not cap it again (§2.3.3 rd20)
            out.append(_level("PIPE", h.thr, h.brk, h.park, normal=False))
        return out

    def _scheduled(self, t_from: float, t_send0: float, last: "_Sent | None" = None) -> list:
        """Commands the coming ticks t_from + j·dt (< t_send0, the new plan's first send time) will send: the
        plan in effect at each (the ticks between replans apply it by time index). A normal brake level is
        marked `law` (its brake is resolved at its effect state by _propagate). `last`: the command held when
        no plan step is in effect (default: the last one sent)."""
        out = []
        last = self.history[-1] if last is None else last
        j = 1
        while t_from + j * self.dt < t_send0 - 1e-9:                    # 1e-9: float guard (P)
            ts = t_from + j * self.dt
            got = self._plan_input(ts)
            if got is not None:
                u, lv = got
                thr, brk, park = float(lv.throttle), float(lv.brake), bool(lv.parking_brake)
                if abs(float(self._last_v)) <= self.v_stand and brk > 0.0 and thr <= 0.0:
                    park, brk = True, 0.0                                 # the arcade mapping of _apply
                law = bool(lv.normal) and brk > 0.0 and not park
                out.append(_Sent(ts, float(u), thr, brk, park, law))
            else:
                out.append(dataclasses.replace(last, t=ts))
            j += 1
        return out

    def _law_brake(self, brk: float, Y, thr: float, m, grade, h: float) -> float:
        """§2.3.3 "A normal brake level is a law, not a fixed pedal" (rd20, §7 P6): the command of a normal brake
        level is min(pedal, actions.normal_brake(v, u_b, m, grade, longi, R79, h)) from the state Y (v, u_b) for
        the hold h, at the grade given: P1's contract keeps the deceleration <= b_n over [0, h] from that state
        at that grade (the law is non-increasing in grade, so the largest grade on the way covers every one).
        rig.step's rule (rig._prepare): forward travel only (neutral with a throttle counts as forward), and a
        model without identified parameters keeps the pedal."""
        brk = float(brk)
        if not brk > 0.0 or not callable(getattr(self.longi, "params_for", None)):
            return brk
        g = float(Y[IG])
        if g == 0.0 and (float(thr) > 0.0 or float(Y[IUT]) > 0.0):
            g = 1.0
        if not g > 0.0:
            return brk
        cap = ACT.normal_brake(max(float(Y[IV]), 0.0), float(Y[IUB]), m, float(grade), self.longi, R79, float(h))
        return min(brk, float(cap))

    def _effect_brake(self, brk: float, t_send: float, X, t_x: float, cur: "_Sent") -> float:
        """The brake to send at t_send for a normal brake level of pedal `brk` (rd20, P1's call): the law at the
        measured state X (at t_x, not a propagated one) for the hold h = (t_send - t_x) + dt + T_frame,max (a
        command acts until the first frame after the next send, `_brake_hold`), at the largest grade over the
        distance reachable within h (`_grade_max`)."""
        w = self._last_world
        m = w.ego.mass_kg if w is not None and math.isfinite(w.ego.mass_kg) else None
        grade = float(w.ego.grade or 0.0) if w is not None else 0.0
        X = np.asarray(X, float)
        h = self._brake_hold(float(t_send) - float(t_x))
        return self._law_brake(brk, X, cur.thr, m, self._grade_max(grade, X, h, m), h)

    def _t_frame_max(self) -> float | None:
        """T_frame,max (E11): Body's (its frame tracker), else ident frame.json's; None when neither has one."""
        body = getattr(self.ctx, "body", None)
        fn = getattr(body, "t_frame_max", None)
        T = fn() if callable(fn) else None
        if T is None:
            if not self._frame_seed_read:
                from . import ident
                self._frame_seed_read = True
                try:
                    self._frame_seed = ident.load_frame().T_frame_max
                except (OSError, ValueError, KeyError):
                    self._frame_seed = None
            T = self._frame_seed
        return None if T is None else float(T)

    def _brake_hold(self, lead: float) -> float:
        """rd20 (P1): how long a command acts, counted from the state it is computed from, `lead` s before its
        send: until the first frame after the next send, lead + dt + T_frame,max. Without any T_frame,max the
        frame term is left out (an open fact, logged once)."""
        T = self._t_frame_max()
        if T is None:
            if not self._frame_missing_logged:
                self._frame_missing_logged = True
                self._emit("open_fact", "drive", what="T_frame_max",
                           note="no T_frame,max (Body or frame.json): the brake law's hold omits the frame term")
            T = 0.0
        lead = float(lead) if math.isfinite(float(lead)) else 0.0      # no measurement time: from the send
        return max(lead, 0.0) + float(self.dt) + float(T)

    def _route_grades(self) -> list:
        """(s_lo, s_hi, grade) per route span: the chord grade along travel of the span's map item, (h_b - h_a)
        / item length over the route's (a, b, item) steps (lanegraph.route_items / item_length; MapData node
        heights h). The map has node heights only, so a vertical curve inside an item is not in it."""
        r, md = self.route, self.ctx.md
        if r is None or md is None:
            return []
        if self._rg_route is r:
            return self._rg
        from .lanegraph import item_length, route_items
        gi: dict = {}
        for a, b, item in route_items(md, r.steps):
            na, nb = md.nodes.get(a), md.nodes.get(b)
            if na is None or nb is None:
                continue
            L = float(item_length(md, a, b, item))
            if L > 0.0 and math.isfinite(L):
                gi.setdefault(int(item), []).append((float(nb.h) - float(na.h)) / L)
        out = []
        for sp in r.spans:
            g = gi.get(int(sp.ref.item))
            if not g:
                continue
            c = np.asarray(sp.centre, float)
            ln = float(np.sum(np.hypot(*np.diff(c, axis=0).T))) if len(c) > 1 else 0.0
            out.append((float(sp.s0), float(sp.s0) + ln, max(g)))
        self._rg_route, self._rg = r, out
        return out

    def _grade_max(self, grade: float, X, H: float, m) -> float:
        """rd20 (P1): the largest grade over the distance reachable within H from the measured state X: the
        measured grade, and the route's chord grades (`_route_grades`) over [s_rear, s_front + v·H + a·H²/2],
        a = A(0, 1, 0) at grade -1 (P1's bound on any speed-up, tests/p1/test_p1_brake.py _sim_stop), at the
        route s of this tick's measurement (World.ego_s). Without a route (area mode) the measured grade."""
        g = float(grade)
        es = getattr(self._last_world, "ego_s", None) if self._last_world is not None else None
        rg = self._route_grades()
        if not rg or not es or not all(math.isfinite(float(q)) for q in es):
            return g
        v = max(float(X[IV]), 0.0)
        a_up = max(0.0, float(self.longi.accel(0.0, 1.0, 0.0, m, -1.0)))
        H = max(float(H), 0.0)
        lo, hi = min(float(es[2]), float(es[0])), float(es[1]) + v * H + 0.5 * a_up * H * H
        for s_lo, s_hi, gr in rg:
            if s_hi >= lo and s_lo <= hi:
                g = max(g, float(gr))
        return g

    def _sent_at(self, ts: float, hist=None) -> _Sent:
        hist = self.history if hist is None else hist
        best = hist[0]
        for h in hist:
            if h.t <= ts:
                best = h
            else:
                break
        return best

    def _propagate(self, X, t_from: float, t_to: float, m, grade, cur: "_Sent | None" = None,
                   t_tick: float | None = None, sched: bool = True, sent: list | None = None) -> np.ndarray:
        """rig.step through [t_from, t_to] with the commands that leave their pure delays in each piece:
        steering sent t_d earlier, throttle / brake / parking brake d_t / d_b earlier (the history holds the
        input set at this tick, which stays until the new plan's first input is sent). t_from: the time X
        describes (EgoState.t, the measured frame's time). `cur`: a command being sent now and not yet in the
        history (the coming ticks are then scheduled from its time); else the coming ticks are t_tick + j·dt
        (this tick's start; default t_from). Each command is a fixed pedal (normal=False: a sent normal level's
        law was evaluated when it was sent); a scheduled normal brake level (`law`) is resolved once, at the
        state where it takes effect (_law_brake). sched=False: the sent commands only (a past interval, rd40);
        `sent`: those commands (default the history; a window of it holding the one in effect at t_from minus
        the largest delay, rd63's computation)."""
        lo = self.longi
        d_s, d_t, d_b = self.t_d, float(getattr(lo, "throttle_delay", 0.0) or 0.0), \
            float(getattr(lo, "brake_delay", 0.0) or 0.0)
        Y = np.asarray(X, float).copy()
        if not np.isfinite(Y).all():
            Y = np.nan_to_num(Y)
        if not sched:
            hist = list(self.history if sent is None else sent)
        elif cur is None:
            hist = self.history + self._scheduled(t_from if t_tick is None else t_tick, t_to - self.t_d)
        else:
            hist = self.history + [cur] + self._scheduled(cur.t, t_to - self.t_d, last=cur)
        cuts = {t_from, t_to}
        for h in hist:
            for d in (d_s, d_t, d_b):
                if t_from < h.t + d < t_to:
                    cuts.add(h.t + d)
        cuts = sorted(cuts)
        law: dict[int, float] = {}                   # id(scheduled law command) -> its resolved brake
        X0 = Y.copy()                                # the reach of the grade bound counts from t_from
        for a, b in zip(cuts[:-1], cuts[1:]):
            if b - a <= 0.0:
                continue
            hs, ht, hb = self._sent_at(a - d_s, hist), self._sent_at(a - d_t, hist), self._sent_at(a - d_b, hist)
            brk = hb.brk
            if hb.law:
                if id(hb) not in law:                # its first piece starts where it takes effect (a cut)
                    # rd20: a future send's law from the state where it takes effect (its own measurement is not
                    # known yet): hold dt + T_frame,max from there, the largest grade reachable by its end
                    h = self._brake_hold(0.0)
                    law[id(hb)] = self._law_brake(hb.brk, Y, ht.thr, m,
                                                  self._grade_max(grade, X0, (a - t_from) + h, m), h)
                brk = law[id(hb)]
            lvl = _level("PROP", ht.thr, brk, hb.park, normal=False)
            Y = RIG.step(Y[None], np.array([hs.steer]), np.array([lvl], dtype=object), b - a, self.geom,
                         self.steer, self.longi, m, grade)[0]
        return Y

    # ------------------------------------------------------------------ inputs
    def _plan_input(self, now: float):
        """(steer, LonLevel) of the plan step acting at now + t_d: the current plan from its t0 on, before it
        the previous plan (still the one in effect), else None."""
        return self._in_effect(now)[1]

    def _in_effect(self, now: float):
        """(plan, (steer, LonLevel)) of the plan step acting at now + t_d (_plan_input), or (None, None)."""
        for plan in (self.plan, self.prev_plan):
            got = self._step_of(plan, now)
            if got is not None:
                return plan, got
        return None, None

    def _step_of(self, plan, now: float):
        """(u, LonLevel) of the plan step k whose interval [t0 + k·dt_r, t0 + (k+1)·dt_r) contains now + t_d:
        Plan.dt is the decision step dt_r and each step's inputs hold for the whole step (§2.3.3, §3.6), so
        every tick inside it sends the same inputs. u is the continuous input of P1 steer_input, in [-u_lim, u_lim]."""
        if plan is None or not len(plan.steer):
            return None
        k = int(math.floor((now + self.t_d - plan.t0) / plan.dt + 1e-9))   # 1e-9: float guard (P)
        if k < 0:
            return None
        k = min(k, len(plan.steer) - 1)
        return float(plan.steer[k]), plan.lon[k]

    def _apply(self, now: float, tel, X, info, pre: bool = False) -> None:
        eff, got = self._in_effect(now)
        if got is not None:
            self._eff_plan = eff
            self._fb_sent = not bool(getattr(eff, "found", True))   # a re-sent held input keeps its source
        if got is None:
            last = self.history[-1]
            # §3.7 "Hazard" (rd14): a held input that is not PARK_HOLD at a standstill is re-decided when the
            # hazard shows on (it may have come on since the input was sent)
            hz_hold = (self._hazard_on(tel) and abs(float(X[IV])) <= self.v_stand
                       and (not last.park or last.thr > 0.0))
            if not pre and not hz_hold:
                return                                   # nothing new is in effect: keep the held input
            if pre:
                u, lv = 0.0, _level("HOLD", 0.0, last.brk, last.park)
            else:
                u, lv = last.steer, _level("HOLD", last.thr, last.brk, last.park)
        else:
            u, lv = got
        thr, brk, park = float(lv.throttle), float(lv.brake), bool(lv.parking_brake)
        v = abs(float(X[IV]))
        gear = int(_get(tel, "gear", 0) or 0)
        # arcade mapping: a brake at a standstill selects reverse -> hold with the parking brake instead
        if v <= self.v_stand and brk > 0.0 and thr <= 0.0:
            park, brk = True, 0.0
        if self._held and thr <= 0.0:
            park, brk = True, 0.0
        if gear < 0 and v <= self.v_stand and not self.allow_reverse:
            if not self._rev_logged:
                held = (now - self._brake_since) if self._brake_since is not None else math.nan
                self._emit("timing", "drive", what="E5_t_rev_bound", brake_held_s=held,
                           note="g = -1 seen at a standstill: the brake time is an upper bound on t_rev")
                self._rev_logged = True
            park, brk = True, 0.0
        if thr > 0.0:
            park = False
            self._held = False
        # §3.7 "Hazard" (rd14): PARK_HOLD is released for a move-off only after the observed hazard is off
        # (Body switches it off, one confirmation); until then the rig stays on PARK_HOLD
        if v <= self.v_stand and not park and self._hazard_on(tel):
            if not self._hazard_wait:
                self._emit("drive", "drive", what="move_off_waits_for_hazard_off", t=now)
            self._hazard_wait = True
            park, brk, thr = True, 0.0, 0.0
        else:
            self._hazard_wait = False
        if self._aborting and v <= self.v_stand:
            park, brk, thr, u = True, 0.0, 0.0, 0.0
            self._held = True
        if got is not None and bool(lv.normal) and brk > 0.0 and not park:
            # §2.3.3 rd20 (§7 P6): a plan step's normal brake level is commanded as actions.normal_brake each tick
            brk = self._effect_brake(brk, now, X, self._t_meas, _Sent(now, float(u), thr, brk, park))
        if brk > 0.0 and v <= self.v_stand:
            self._brake_since = self._brake_since if self._brake_since is not None else now
        elif brk <= 0.0:
            self._brake_since = None
        for n in ("steering", "throttle", "brake"):
            assert not forbidden(n)
        self.bridge.set_axes(steering=float(u), throttle=thr, brake=brk)
        self.history.append(_Sent(now, float(u), thr, brk, park))
        if len(self.history) > 4096:                    # computation: keep the settled prefix short
            self.history = self.history[-2048:]
            self._hist_trim_t = float(self.history[0].t)   # rd63: commands before this one are gone
        info.cmd = (float(u), thr, brk)
        info.level = lv.name
        info.extrapolated = self._extrapolated(float(u), v) if self.steer is not None else None
        self._park_cmd = park

    @staticmethod
    def _hazard_on(tel) -> bool:
        return bool(int(_get(tel, "hazard", 0) or 0))

    def _stop_inputs(self, now, tel, X) -> None:
        """No plan to follow: release the pedals' drive, brake normally while moving, hold when stopped."""
        v = abs(float(X[IV]))
        brk = 0.0
        if v > self.v_stand and self.plan is not None:
            got = self._plan_input(now)
            if got is not None and not got[1].parking_brake:
                brk = float(got[1].brake)
                if bool(got[1].normal) and brk > 0.0:              # a normal level: its law (§2.3.3 rd20)
                    brk = self._effect_brake(brk, now, X, self._t_meas, _Sent(now, 0.0, 0.0, brk, False))
        self.bridge.set_axes(steering=0.0, throttle=0.0, brake=brk)
        self._park_cmd = v <= self.v_stand
        self.history.append(_Sent(now, 0.0, 0.0, brk, self._park_cmd))
        self._fb_sent = True

    def _press_ok(self, t_tick: float, now: float) -> bool:
        """A Body pulse may start now (at the end of the tick): when the next tick's first read and input send
        (at t_tick + dt) come at least T_frame,max after the press, so a frame has applied it by that read
        (Body's applied check, rd13) and that send releases it (a blocking call there does not wait). No
        starvation: after a refusal the next tick presses anyway. Never delays a replan."""
        body = getattr(self.ctx, "body", None)
        fn = getattr(body, "t_frame_max", None)
        T = fn() if callable(fn) else None
        # with T_frame,max > dt no next read can come T_frame,max later (the reads before t + T_frame,max carry
        # the applied check then), so waiting a tick gains nothing
        ok = (T is None or float(T) > self.dt or (now - t_tick) + float(T) <= self.dt + 1e-12
              or self._press_refused)
        self._press_refused = not ok
        return ok

    def _observe_body(self, t: float) -> None:
        body = getattr(self.ctx, "body", None)
        fn = getattr(body, "observe", None)
        if callable(fn):
            fn(t)

    def _body(self, tel, now, t_tick) -> None:
        """Body at the end of the tick, after the tick's last input send, with this tick's decisions: the
        plan's blinker, the parking brake of the input sent (arcade mapping), engine on, lights `low`, hazard
        off (§3.7 "Hazard", rd14: HC r.116 "MUST NOT use hazard warning lights while driving")."""
        body = getattr(self.ctx, "body", None)
        if body is None:
            return
        now = float(now)
        blinker = getattr(self.plan, "blinker", "off") if self.plan is not None else "off"
        park = getattr(self, "_park_cmd", bool(_get(tel, "parking_brake", 0)))
        # §3.7 Lights: `low` in every state in which the executor drives (StVO §17(1)/(2), HC r.113-115)
        cmd = BodyCommand(blinker=blinker, lights="low", engine=True, parking_brake=bool(park), hazard=False)
        try:
            takes = "press" in inspect.signature(body.update).parameters
        except (TypeError, ValueError):
            takes = False
        if takes:                                         # P6 Body; a contracts.Body without it pulses at once
            body.update(now, cmd, press=self._press_ok(float(t_tick), now))
        else:
            body.update(now, cmd)
        self.info_blinker = blinker

    # ------------------------------------------------------------------ bookkeeping
    # ------------------------------------------------------------------ semaphores (rd34, §2.4.2, OF36)
    @staticmethod
    def _light_key(stop) -> tuple:
        """A mapped light across route changes: its prefab, semaphore id and line position (StopLine.s is
        the route's own arclength)."""
        return int(stop.prefab_uid), int(stop.semaphore_id), (float(stop.pos[0]), float(stop.pos[1]))

    def _prefab_semaphores(self, world, uid: int) -> list | None:
        """The semaphore ids of every approach of prefab `uid` (lanegraph branches carrying a semaphore curve),
        None when the map has no such prefab (OF36: the prefab's ids are logged with the list)."""
        if uid in self._pf_sems:
            return self._pf_sems[uid]
        ids = None
        book = getattr(world, "book", None)
        pf = getattr(self.ctx.md, "prefabs", {}).get(uid) if self.ctx.md is not None else None
        if pf is not None and book is not None and getattr(book, "lg", None) is not None:
            ids = sorted({int(br.stop[1]) for br in book.lg.branches(pf) if br.stop is not None})
        self._pf_sems[uid] = ids
        return ids

    @staticmethod
    def _sem_list(sigs, x: float, z: float) -> list:
        """The feed's full semaphore list of this tick (one entry per record, World.signals order)."""
        out = []
        for g in sigs:
            st = g.stop
            out.append({"id": int(g.id), "kind": getattr(g, "kind", "light"), "state": int(g.state),
                        "time_remaining": float(g.time_remaining), "x": float(g.pos[0]), "z": float(g.pos[1]),
                        "d": float(math.hypot(float(g.pos[0]) - x, float(g.pos[1]) - z)),
                        "match": getattr(g, "match", "none"),
                        "stop": [int(st.prefab_uid), int(st.semaphore_id), float(st.s)] if st is not None else None,
                        "stops": [[int(q.prefab_uid), int(q.semaphore_id), float(q.s)]
                                  for q in Drive._governed(g)]})
        return out

    @staticmethod
    def _governed(g) -> tuple:
        """The route stop lines a World.signals record governs: P5 SignalTrack.stops (the lines of the light
        model it matched; only match "model" governs any, world.match_light_model), else its `stop` alone (a
        record without `stops`)."""
        st = tuple(getattr(g, "stops", None) or ())
        if not st and getattr(g, "stop", None) is not None:
            st = (g.stop,)
        return st

    def _light_fields(self, world, stop, x: float, z: float, s_front: float) -> dict:
        return {"prefab_uid": int(stop.prefab_uid), "semaphore_id": int(stop.semaphore_id), "s": float(stop.s),
                "pos": [float(stop.pos[0]), float(stop.pos[1])],
                "d_line": float(math.hypot(float(stop.pos[0]) - x, float(stop.pos[1]) - z)),
                "d_route": float(stop.s) - s_front,
                "prefab_semaphores": self._prefab_semaphores(world, int(stop.prefab_uid))}

    def _signals_observe(self, world, X, t: float) -> None:
        """OF36 passive log (drivelog semaphore records): each route light's first report ("first_report",
        censored when it was reported on the first tick this Drive saw it ahead), a light never reported when
        the front reaches its line ("never_reported", at "line"), and the feed's full list every tick while a
        light lies ahead within the normal stopping distance ("tick"). Observation only: nothing here feeds
        the plan. A failure is logged once and never stops the drive (evidence logging)."""
        if self.dlog is None or self.route is None:
            return
        try:
            self._signals_observe1(world, X, t)
        except Exception as e:  # noqa: BLE001 -- the passive log never stops the rig
            if not self._sig_log_error:
                self._sig_log_error = True
                self._emit("drive", "drive", what="signal_log_error", error=repr(e))

    def _signals_observe1(self, world, X, t: float) -> None:
        from bisect import bisect_right
        from . import rules as RL
        from .world import ETS2LA_LIST_MAX
        stops = list(getattr(self.route, "stops", None) or ())
        es = getattr(world, "ego_s", None)
        if not stops or not es or not math.isfinite(float(es[1])):
            return
        sf = float(es[1])
        x, z, v = float(X[IX]), float(X[IZ]), max(float(X[IV]), 0.0)
        tick = self.ticks
        sigs = list(getattr(world, "signals", None) or ())
        rep: dict = {}                    # light key -> (the record, the line it governs)
        for g in sigs:
            for st in self._governed(g):
                rep.setdefault(self._light_key(st), (g, st))
        n = len(sigs)
        full = n >= ETS2LA_LIST_MAX
        cover = float(getattr(world, "signal_cover", 0.0) or 0.0)
        if self._sig_route is not self.route:
            # a new route: its lights ahead that the feed does not report now are seen unreported now
            self._sig_route = self.route
            self._sig_stops = sorted(stops, key=lambda st: float(st.s))
            self._sig_s = [float(st.s) for st in self._sig_stops]
            self._sig_i = bisect_right(self._sig_s, sf)
            for st in self._sig_stops[self._sig_i:]:
                k = self._light_key(st)
                if k not in rep and k not in self._lights and k not in self._sig_unrep:
                    self._sig_unrep[k] = (t, tick, float(st.s) - sf)
        # first reports (a light ahead of the front)
        for k, (g, gst) in rep.items():
            if k in self._lights or float(gst.s) < sf:
                continue
            self._lights[k] = "reported"
            seen = self._sig_unrep.get(k)
            self.dlog.signal("first_report", t, tick, **self._light_fields(world, gst, x, z, sf),
                             d_sem=float(math.hypot(float(g.pos[0]) - x, float(g.pos[1]) - z)),
                             match=getattr(g, "match", "none"), state=int(g.state),
                             time_remaining=float(g.time_remaining), v=v, list_len=n, list_full=full,
                             censored=seen is None, t_tracked=seen[0] if seen else None,
                             d_route_tracked=seen[2] if seen else None)
        # lines the front reached this tick
        while self._sig_i < len(self._sig_s) and self._sig_s[self._sig_i] <= sf:
            st = self._sig_stops[self._sig_i]
            self._sig_i += 1
            k = self._light_key(st)
            if k in self._lights:
                continue
            seen = self._sig_unrep.get(k)
            self._lights[k] = "never" if seen is not None else "unseen"
            if seen is not None:
                self.dlog.signal("never_reported", t, tick, at="line", **self._light_fields(world, st, x, z, sf),
                                 v=v, list_len=n, list_full=full, cover=cover, t_tracked=seen[0],
                                 d_route_tracked=seen[2])
        # the full list while a light lies ahead within the normal stopping distance
        b_n = self._b_n_last
        if b_n is None or not self._sig_i < len(self._sig_s):
            return
        d_stop = RL.full_stop_distance(v, b_n, self.t_d)
        near = []
        j = self._sig_i
        while j < len(self._sig_s) and self._sig_s[j] - sf <= d_stop:
            st = self._sig_stops[j]
            near.append({**self._light_fields(world, st, x, z, sf), "reported": self._light_key(st) in rep})
            j += 1
        if near:
            self.dlog.signal("tick", t, tick, x=x, z=z, v=v, s_front=sf, d_stop=d_stop, b_n=b_n, cover=cover,
                             list_len=n, list_full=full, lights=near, semaphores=self._sem_list(sigs, x, z))

    def _prompt_observe(self, obs, X, t: float) -> None:
        """OF39 passive log (rd54; drivelog "spawn_prompt" record): at the first tick of each HUD_REFUEL,
        HUD_DELIVER or unload prompt (HUD_SKIP_PARK) in the observation's screen, the tractor's and the
        trailer's headings against the spawn axes of the nearby prefabs' spawn points of the prompt's types
        (PROMPT_SPAWN_KINDS; P2 lanegraph.spawn_points, the one loader). A prompt counts again after a read
        screen without it; a tick without a read (NOT_READ, or no observation) changes nothing. Observation
        only: nothing here feeds the plan. A failure is logged once and never stops the drive."""
        if self.dlog is None or obs is None:
            return
        scr = getattr(obs, "screen", None)
        if scr is None or scr == _NOT_READ:
            return
        if scr not in PROMPT_SPAWN_KINDS:
            self._prompt_on = None
            return
        if scr == self._prompt_on:
            return
        self._prompt_on = scr
        try:
            self.dlog.signal("spawn_prompt", t, self.ticks, **self._prompt_fields(scr, X))
        except Exception as e:  # noqa: BLE001 -- the passive log never stops the rig
            if not self._prompt_log_error:
                self._prompt_log_error = True
                self._emit("drive", "drive", what="prompt_log_error", error=repr(e))

    def _prompt_fields(self, scr: str, X) -> dict:
        """The "spawn_prompt" record (drivelog module docstring) of prompt `scr` at the measured state X."""
        from .lanegraph import spawn_points
        from .search_area import ref_points
        g = self.geom
        trailer = g is not None and g.L2 is not None
        if g is not None:
            ref = (float(getattr(g, "tractor_ref", None) or 0.0), float(getattr(g, "trailer_ref", None) or 0.0))
            p_t, p_l, psi1, psi2 = ref_points(np.asarray(X, float), g, ref)
            # the radius the prefabs are looked up in: the rig length (every point under the rig lies within it
            # of the tractor's reference point)
            l_rig = float(g.tractor_front) + float(g.tractor_rear)
            if trailer:
                l_rig = float(g.tractor_front) - float(g.a) + float(g.trailer_rear)
        else:
            p_t, p_l, psi1, psi2 = np.array([X[IX], X[IZ]], float), None, float(X[IPSI]), None
            l_rig = 0.0
        f_t = _fwd(psi1)
        f_l = _fwd(psi2) if trailer else None
        kinds = PROMPT_SPAWN_KINDS[scr]
        md = self.ctx.md
        pts = []
        if md is not None:
            uids = sorted(u for u in md.items_near(float(p_t[0]), float(p_t[1]), l_rig) if u in md.prefabs)
            for uid in uids:
                for sp in spawn_points(md, uid, kinds):
                    a = np.asarray(sp.axis, float)
                    q = np.asarray(sp.pos, float)
                    psi_a = _psi_of(a)
                    r = {"prefab_uid": int(uid), "kind": int(sp.kind), "index": int(sp.index),
                         "pos": [float(q[0]), float(q[1])], "axis": [float(a[0]), float(a[1])],
                         "d_tractor": float(np.hypot(*(p_t - q))),
                         "cos_tractor": float(f_t @ a),
                         "ang_tractor": float(math.remainder(psi1 - psi_a, 2.0 * math.pi)),
                         "d_trailer": None, "cos_trailer": None, "ang_trailer": None}
                    if trailer:
                        r.update(d_trailer=float(np.hypot(*(p_l - q))), cos_trailer=float(f_l @ a),
                                 ang_trailer=float(math.remainder(psi2 - psi_a, 2.0 * math.pi)))
                    pts.append(r)
        pts.sort(key=lambda r: (r["d_tractor"], r["prefab_uid"], r["kind"], r["index"]))
        return {"prompt": scr, "kinds": list(kinds), "x": float(X[IX]), "z": float(X[IZ]),
                "v": float(X[IV]), "trailer": bool(trailer), "radius": l_rig,
                "psi_tractor": float(psi1), "fwd_tractor": [float(f_t[0]), float(f_t[1])],
                "ref_tractor": [float(p_t[0]), float(p_t[1])],
                "psi_trailer": float(psi2) if trailer else None,
                "fwd_trailer": [float(f_l[0]), float(f_l[1])] if trailer else None,
                "ref_trailer": [float(p_l[0]), float(p_l[1])] if trailer else None,
                "points": pts}

    def _signal_held(self, world, X):
        """§2.4.2 "At the line" (rd34, OF36; rd39): the UnobservedSignal whose line holds the rig, else None. Held:
        standing (|v| <= v_stand), the current plan standing over its whole horizon, and the front at most the
        standstill gap s0 (C2, §2.3.5; the plan's rules, else its lower bound LegalLimits.s0_tunnel) before the
        wall of a line closed only because the feed has not reported its mapped signal (P5 Rules.unobserved of
        the plan's rules, with a wall, and still unreported in this tick's feed). Within s0 of the line no
        vehicle can stand between the front and the line (C2 keeps s0 behind it), so the closed line holds the
        rig, not a queue; it stays closed until the feed reports the light, so the leg ends (no waiting).
        rd39: beyond the report distance D_g(L) the line has no wall (UnobservedSignal.wall None, s_report set)
        and holds nothing; a line the front has passed without release keeps its wall at max(s_line, s_front)
        (the hold), and the rig standing at it counts as at the line, so an overrun ends the leg the same way."""
        rules = self._plan_rules
        unobs = tuple(getattr(rules, "unobserved", ()) or ()) if rules is not None else ()
        if not unobs or abs(float(X[IV])) > self.v_stand:
            return None
        pl = self.plan
        if pl is None or not len(pl.states) or \
                not bool(np.all(np.abs(np.asarray(pl.states, float)[:, IV]) <= self.v_stand)):
            return None
        es = getattr(world, "ego_s", None)
        if not es or not math.isfinite(float(es[1])):
            return None
        sf = float(es[1])
        s0 = float(getattr(rules, "s0", math.nan))
        gap = s0 if math.isfinite(s0) else float(LEGAL.s0_tunnel)
        rep = {self._light_key(st) for g in (getattr(world, "signals", None) or ()) for st in self._governed(g)}
        best = None
        for u in unobs:
            w = getattr(u, "wall", None)
            if w is None:                                 # rd39: beyond D_g(L), no wall
                continue
            # the wall's position: the line, or the front where a passed line is held (rd39 hold)
            d = 0.0 if sf >= float(u.stop.s) else max(float(w[0]), float(u.stop.s)) - sf
            if 0.0 <= d <= gap and self._light_key(u.stop) not in rep and (best is None or d < best[0]):
                best = (d, u)
        return best[1] if best is not None else None

    def _signal_evidence(self, world, X, u, t: float) -> dict:
        """OF36's evidence at S_SAFE_STOP(signal_unobserved): the line's prefab uid and semaphore id, the feed's
        full list, and the context (drivelog "signal_unobserved" record)."""
        from .world import ETS2LA_LIST_MAX
        es = getattr(world, "ego_s", None)
        sf = float(es[1]) if es else math.nan
        x, z, v = float(X[IX]), float(X[IZ]), max(float(X[IV]), 0.0)
        sigs = list(getattr(world, "signals", None) or ())
        return {**self._light_fields(world, u.stop, x, z, sf), "semaphores": self._sem_list(sigs, x, z),
                "within_cover": bool(u.within_cover), "d_rules": float(u.d),
                "cover": float(getattr(world, "signal_cover", 0.0) or 0.0), "list_len": len(sigs),
                "list_full": len(sigs) >= ETS2LA_LIST_MAX, "x": x, "z": z, "v": v, "s_front": sf, "t": t,
                "tick": self.ticks}

    def _finish(self, info: TickInfo, st: DriveStatus, tel, X) -> DriveStatus:
        self._body(tel, float(self.clock.now()), info.t)
        self._feed_e1(tel, X, info.t)
        self._stuck_reference(X, info.t, info.level)
        plan = self.plan
        info.status, info.why = st.state, st.why
        info.plan = plan
        # §1.2 A-BRAKE: the emergency declared for the input sent at this tick, i.e. by the plan whose step it is
        # (the newest plan acts from its t0 = the next send + t_d on; until then the previous plan's step is sent)
        eff = self._eff_plan
        info.emergency = bool(eff.emergency) if eff is not None else False
        info.fallback = bool(self._fb_sent)
        info.eff_plan_id = getattr(eff, "_id", None) if eff is not None else None
        info.eff_binding = str(getattr(eff, "binding", "") or "") if eff is not None else ""
        info.eff_walls = list(getattr(eff, "_walls", None) or []) if eff is not None else None
        info.lead_observed = self._lead_observed(eff)
        if plan is not None:
            info.binding = str(plan.binding)
            info.intent_status = str(plan.intent_status)
            info.blinker = str(plan.blinker)
        info.planned_lane_changes = len(self.route.lc_windows) if self.route is not None else 0
        self.info = info
        if self.dlog is not None:
            self._log_row(info, tel, X, st)
        return st

    def _log_row(self, info, tel, X, st) -> None:
        plan = self.plan
        it = self.intent
        es = getattr(self._last_world, "ego_s", None) if self._last_world is not None else None
        body = getattr(self.ctx, "body", None)
        lv = None
        if plan is not None and len(plan.lon):
            lv = plan.lon[0]
        self.dlog.row(info.t, tel, tick=self.ticks, replan=info.replan, plan_id=getattr(plan, "_id", None),
                      plan_t0=getattr(plan, "t0", None), plan_n=len(plan.steer) if plan is not None else 0,
                      act_steer=info.cmd[0], act_lon=info.level, act_thr=info.cmd[1], act_brk=info.cmd[2],
                      act_park=getattr(self, "_park_cmd", None), cmd=info.cmd,
                      maneuver=(it.kind if it is not None else ""), intent_side=(it.side if it is not None else ""),
                      intent_status=info.intent_status, intent_committed=(it.committed if it is not None else ""),
                      t_signal_on=(it.t_signal_on if it is not None else None), blinker_cmd=info.blinker,
                      binding=info.binding, lex=(plan.lex if plan is not None else ()),
                      emergency=info.emergency, complete=(plan.complete if plan is not None else None),
                      found=(getattr(plan, "found", None) if plan is not None else None),
                      rows=(getattr(plan, "rows", None) if plan is not None else None),
                      expansions=(plan.expansions if plan is not None else None), compute_s=info.compute_s,
                      budget_s=info.budget_s, budget_rows=info.budget_rows, t_min_s=info.t_min_s,
                      e_map=info.e_map, t_io=info.t_io, dt_r=self.dt_r, deferred=info.deferred,
                      extrapolated=info.extrapolated,
                      plan_extrapolated=(self._plan_extrapolated(plan) if info.replan else None),
                      inflation=(self._inflation(float(X[IV])) if self.geom is not None else None),
                      lane=self._ego_ref(self._last_world) if self._last_world is not None else None,
                      s_ref=(es[0] if es else None), s_front=(es[1] if es else None),
                      x_pred=(plan.states[0][IX] if plan is not None else None),
                      z_pred=(plan.states[0][IZ] if plan is not None else None),
                      v_pred=(plan.states[0][IV] if plan is not None else None),
                      status=st.state, why=st.why, body_held=(body.held() if hasattr(body, "held") else ()),
                      body_faults=len(body.faults()) if body is not None else 0,
                      t_over=info.t_over, t_rows=info.t_rows, t_min_rows=info.t_min_rows, t_lanedp=info.t_lanedp,
                      t_setup=info.t_setup, notes="; ".join(info.notes) if info.notes else None,
                      walls=self._plan_walls() if info.replan else None,
                      no_deadline=(1 if info.no_deadline else 0) if info.replan else None,
                      anchored=info.anchored if info.replan else None,
                      anchor_t0=info.anchor_t0 if info.replan else None,
                      anchor_drop=info.anchor_drop if info.replan else None,
                      fallback=1 if info.fallback else 0, eff_plan_id=info.eff_plan_id,
                      eff_binding=info.eff_binding if info.eff_plan_id is not None else None)

    def _named_walls(self, rules) -> list:
        """rd57: the stop walls of `rules` as (s, t_from, t_to, name), named as P4's search names them
        (search._Ctx.walls): "goal" for the stop_at_end wall (the one _replan appends last, at the route end),
        "light#i" for index i of rules.stop_walls otherwise."""
        ws = list(getattr(rules, "stop_walls", None) or ()) if rules is not None else []
        goal_i = len(ws) - 1 if (self.task.stop_at_end and self.route is not None and ws) else -1
        return [(float(w[0]), float(w[1]), float(w[2]), "goal" if i == goal_i else f"light#{i}")
                for i, w in enumerate(ws)]

    def _lead_observed(self, eff) -> bool | None:
        """rd57: for an executed plan bound by a lead ("lead": C2 occupancy, "follow": the following
        requirement), whether a vehicle its forecast held as a lead (predict.OccupancyForecast.leads) is in this
        tick's observed traffic (World.objects); None for any other binding or no plan."""
        if eff is None or str(getattr(eff, "binding", "")) not in ("lead", "follow"):
            return None
        ids = getattr(eff, "_lead_ids", None) or frozenset()
        objs = getattr(self._last_world, "objects", None) or () if self._last_world is not None else ()
        return any(int(getattr(o, "id", -1)) in ids for o in objs)

    def _plan_walls(self) -> list | None:
        """The walls the newest plan was searched against (its rules' stop_walls, (s, t_from, t_to) each: route
        arclength m, clock s; P4 traces proven-infeasible replans with them), for the replan row."""
        rules = self._plan_rules
        if rules is None:
            return None
        return [[float(x) for x in w] for w in (getattr(rules, "stop_walls", None) or ())]

    def _emit(self, kind, state, **data) -> None:
        log = getattr(self.ctx, "log", None)
        if log is None:
            return
        try:
            log.emit(kind, state, **data)
        except Exception:
            pass


def LEGAL_W() -> float:
    from .lanegraph import W
    return float(W)
