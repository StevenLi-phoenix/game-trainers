"""P0 done-tests (docs/architecture.md §7, P0 row).

- everything in §3 imports from ets2bot.contracts;
- every dataclass constructs;
- shm.Bridge and ets2la_mem.ETS2LA satisfy BridgeLike / TrafficLike structurally (runtime_checkable),
  checked on the classes; shm.Bridge's read-only accessors (published_seq, applied_seq, frame_counter) run
  on ctypes blocks in this process (shm._map replaced): no shared memory is opened or created;
- RealClock satisfies Clock.

Fixture numbers below are arbitrary test data (only types and plumbing are under test), except where a
comment names the architecture.md value being checked.
"""
from __future__ import annotations

import ast
import dataclasses
import inspect
import math
import re
import subprocess
import sys
import textwrap
import typing
from pathlib import Path

import numpy as np
import pytest

from ets2bot import contracts as C
from ets2bot.clock import RealClock

REPO = Path(__file__).resolve().parents[2]

# Every name §3.1-§3.9 introduces.
SPEC_NAMES = {
    # §3.1
    "Clock", "BridgeLike", "TrafficLike", "OcrLine", "ScreenLike",
    # §3.2
    "RigGeometry", "geometry_from_telemetry", "TractorBox", "load_tractor_box", "STATE_DIM", "step", "footprint_points", "steady_offtracking",
    "e_int_at", "e_int_dt_rs", "e_int_table_at", "reload_e_int",
    # §3.3
    "LonLevel", "SteerLevels", "ActionSet", "decision_step", "longitudinal_levels", "normal_decel",
    "lane_change_time", "time_to_offset", "min_shift_length", "steer_levels", "j_avail", "lateral_profile",
    "lateral_step", "steer_input", "centred", "u_lim_at", "LatProfile", "lock_accel", "u_cov_at", "h1_at",
    "n_lat", "centred_margin", "delta_lim", "recovery_turn", "drift_jerk", "lateral_j_lim", "normal_brake",
    "lane_accel", "n_lat_ub", "LatPlan",
    # §3.4
    "LaneRef", "LaneSpan", "LaneChangeWindow", "TurnSpec", "StopLine", "GoalSpec", "LaneRoute", "Intent",
    "AllowedArea", "turn_of", "is_roundabout", "TrafficSide", "traffic_side", "stop_lines", "SpeedLimits", "route_time", "game_route",
    "lane_plan", "LcRegime", "lc_regime", "ParallelSection", "parallel_sections", "plan_route", "LanePlanFailure",
    "LaneFrame", "lane_frame", "Handover", "layby_handover", "band_handover", "prefab_handover_branches",
    "junction_surface", "SpawnPoint", "spawn_points", "dp_s", "out_s",
    "AyBands", "ay_table", "ay_bands", "v_curve", "time_graph", "route_time_cost",
    # §3.5
    "EgoState", "TrackedObject", "SignalObs", "WorldState", "WorldEstimator", "OccupancyForecast", "RuleSet",
    "R79Limits", "rules_for", "v_s_min",
    "LegalLimits", "UnobservedSignal", "Rules",
    # §3.6
    "SearchProblem", "Plan", "Searcher", "AreaSearcher",
    # §3.7
    "DriveTask", "DriveStatus", "Drive", "SignalUnobserved", "BodyCommand", "BodyFault", "ToggleLatency", "Body",
    # §3.8
    "Observation", "StateEstimator", "Goal", "SkillStatus", "Skill", "Transition", "MissionMachine", "Context",
    # §3.9
    "StopPlan", "NOT_GIVEN", "TripPlanner", "StopDecision", "AreaTimer", "Knowledge", "EventLog",
}

SPEC_FUNCTIONS = {  # name -> owning module (§3 headings / §7)
    "geometry_from_telemetry": "ets2bot.rig", "step": "ets2bot.rig", "footprint_points": "ets2bot.rig",
    "steady_offtracking": "ets2bot.rig", "decision_step": "ets2bot.actions",
    "e_int_at": "ets2bot.rig", "e_int_dt_rs": "ets2bot.rig", "e_int_table_at": "ets2bot.rig",
    "reload_e_int": "ets2bot.rig",
    "longitudinal_levels": "ets2bot.actions", "normal_decel": "ets2bot.actions",
    "lane_change_time": "ets2bot.actions", "time_to_offset": "ets2bot.actions",
    "min_shift_length": "ets2bot.actions", "steer_levels": "ets2bot.actions", "j_avail": "ets2bot.actions",
    "lateral_profile": "ets2bot.actions", "lateral_step": "ets2bot.actions", "steer_input": "ets2bot.actions",
    "centred": "ets2bot.actions", "u_lim_at": "ets2bot.actions", "lock_accel": "ets2bot.actions",
    "u_cov_at": "ets2bot.actions", "h1_at": "ets2bot.actions", "n_lat": "ets2bot.actions",
    "centred_margin": "ets2bot.actions", "load_tractor_box": "ets2bot.ident",
    "delta_lim": "ets2bot.actions", "recovery_turn": "ets2bot.actions",
    "drift_jerk": "ets2bot.actions", "lateral_j_lim": "ets2bot.actions", "normal_brake": "ets2bot.actions",
    "lane_accel": "ets2bot.actions", "n_lat_ub": "ets2bot.actions",
    "lc_regime": "ets2bot.lanegraph", "parallel_sections": "ets2bot.lanegraph", "plan_route": "ets2bot.lanedp",
    "v_s_min": "ets2bot.rules",
    "turn_of": "ets2bot.lanegraph", "is_roundabout": "ets2bot.lanegraph", "stop_lines": "ets2bot.lanegraph",
    "traffic_side": "ets2bot.lanegraph",
    "route_time": "ets2bot.routing", "game_route": "ets2bot.routing", "lane_plan": "ets2bot.lanedp",
    "rules_for": "ets2bot.rules",
    "lane_frame": "ets2bot.lanegraph", "layby_handover": "ets2bot.lanegraph", "band_handover": "ets2bot.lanegraph",
    "prefab_handover_branches": "ets2bot.lanegraph", "junction_surface": "ets2bot.lanegraph",
    "spawn_points": "ets2bot.lanegraph", "dp_s": "ets2bot.lanedp", "out_s": "ets2bot.lanedp",
    "ay_table": "ets2bot.routing", "ay_bands": "ets2bot.routing", "v_curve": "ets2bot.routing",
    "time_graph": "ets2bot.routing", "route_time_cost": "ets2bot.routing",
}

DATACLASSES = {
    "OcrLine", "RigGeometry", "TractorBox", "LonLevel", "SteerLevels", "ActionSet", "ParallelSection", "LaneRef", "LaneSpan", "LaneChangeWindow", "TurnSpec",
    "StopLine", "GoalSpec", "LaneRoute", "Intent", "EgoState", "TrackedObject", "SignalObs", "WorldState",
    "RuleSet", "R79Limits", "LegalLimits", "SearchProblem", "Plan", "DriveTask", "DriveStatus", "BodyCommand", "BodyFault",
    "Observation",
    "Goal", "SkillStatus", "Transition", "Context", "StopPlan", "LanePlanFailure", "StopDecision", "Handover",
    "UnobservedSignal", "Rules", "SpawnPoint",
}

TYPEDDICTS = {"ToggleLatency"}                                                     # §3.7

CONSTANTS = {"STATE_DIM", "NOT_GIVEN"}                                             # §3.2, §3.9 module-level values

P_CONSTANTS = {"KMH_PER_MPS", "KG_PER_T", "G_STANDARD", "ALPHA_95"}   # §3.5: category-P named constants

ALIASES = {"TrafficSide", "LcRegime", "AyBands"}                                              # §3 module-level type aliases

PROTOCOLS = SPEC_NAMES - DATACLASSES - set(SPEC_FUNCTIONS) - ALIASES - CONSTANTS - TYPEDDICTS


def _module_classes():
    return {k: v for k, v in vars(C).items() if inspect.isclass(v) and v.__module__ == C.__name__}


# --------------------------------------------------------------------------------------- imports / shape

def test_every_spec_name_imports():
    missing = sorted(n for n in SPEC_NAMES if not hasattr(C, n))
    assert not missing, missing
    assert C.STATE_DIM == len(C._STATE_ROW)


def test_classification_is_exhaustive():
    """Every public class in contracts is a §3 dataclass or Protocol, and none is unaccounted for."""
    public = {k for k in _module_classes() if not k.startswith("_")}
    assert public == DATACLASSES | PROTOCOLS | TYPEDDICTS
    for n in TYPEDDICTS:
        assert typing.is_typeddict(getattr(C, n)), n
    for n in DATACLASSES:
        assert dataclasses.is_dataclass(getattr(C, n)), n
    for n in PROTOCOLS:
        assert getattr(getattr(C, n), "_is_protocol", False), n


def test_protocols_are_runtime_checkable():
    for n in PROTOCOLS:
        isinstance(object(), getattr(C, n))   # raises TypeError if not runtime_checkable


def test_type_hints_resolve():
    """All annotations of the dataclasses and protocols resolve (no dangling forward references). Names that
    contracts imports only under TYPE_CHECKING (`ident`, `TimeGraph`) resolve from their own modules."""
    import importlib
    tc = {"ident": importlib.import_module("ets2bot.ident"),
          "TimeGraph": importlib.import_module("ets2bot.routing").TimeGraph}
    for n in DATACLASSES | PROTOCOLS | TYPEDDICTS:
        cls = getattr(C, n)
        typing.get_type_hints(cls)
        for name, fn in vars(cls).items():
            fn = getattr(fn, "__func__", fn)
            if inspect.isfunction(fn):
                typing.get_type_hints(fn, globalns={**vars(C), **tc})


@pytest.mark.parametrize("name", sorted(SPEC_FUNCTIONS))
def test_function_stubs_name_their_owner(name):
    fn = getattr(C, name)
    params = inspect.signature(fn).parameters
    req = [p for p in params.values() if p.default is inspect.Parameter.empty]
    args = [None] * sum(p.kind is not p.KEYWORD_ONLY for p in req)
    kwargs = {p.name: None for p in req if p.kind is p.KEYWORD_ONLY}
    with pytest.raises(NotImplementedError, match=SPEC_FUNCTIONS[name].replace(".", r"\.")):
        fn(*args, **kwargs)


def test_contracts_does_not_import_io_modules():
    """§2.1: code below the mission layer never imports shm or ets2la_mem; contracts is imported by all."""
    code = ("import sys, ets2bot.contracts, ets2bot.clock; "
            "bad = [m for m in ('ets2bot.shm', 'ets2bot.ets2la_mem', 'ets2bot.screen', 'ets2bot.winput', "
            "'ets2bot.ui', 'ets2bot.ident') if m in sys.modules]; print(bad); sys.exit(1 if bad else 0)")
    r = subprocess.run([sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


# --------------------------------------------------------------------------------------- R79 / ActionSet

def test_r79_defaults_are_the_regulation_values():
    r = C.R79Limits()
    # §3.5 / §4.1 values (UN R79 Rev.3 Amend.2 §5.6.4.4, §5.6.4.6.4, §5.6.4.6.5, §5.6.4.6.7, §5.6.4.7)
    assert (r.t_signal_min, r.t_signal_max, r.t_lc_max) == (3.0, 5.0, 10.0)
    assert (r.a_lat_move, r.jerk_avg, r.jerk_window) == (1.0, 5.0, 0.5)
    assert (r.a_rear, r.t_B, r.t_G, r.t_signal_off) == (3.0, 0.4, 1.0, 0.5)
    assert r.t_lat_min == 1.0         # §5.6.4.6.4 "not ... earlier than 1 second after the start of the procedure"
    assert r.v_rear_cap == pytest.approx(130 / 3.6)
    with pytest.raises(dataclasses.FrozenInstanceError):
        r.t_B = 0.0  # type: ignore[misc]
    assert [f.name for f in dataclasses.fields(C.R79Limits)] == [
        "t_signal_min", "t_signal_max", "t_lc_max", "a_lat_move", "jerk_avg", "jerk_window",
        "a_rear", "t_B", "t_G", "v_rear_cap", "t_signal_off", "t_lat_min"]


def test_legal_limits_are_the_cited_values():
    g = C.LegalLimits()
    # 96/53/EC Annex I 1.2 (a)/(b), 1.1, 1.6, 4.4
    assert (g.w_body, g.w_body_conditioned) == (2.55, 2.60)
    assert (g.len_articulated, g.kingpin_to_rear, g.kingpin_front_swing) == (16.50, 12.00, 2.04)
    # 92/6/EEC Art. 3(1) as replaced by 2002/85/EC: 90 km/h
    assert g.v_truck_max == pytest.approx(90 / 3.6)
    # UK Highway Code r.126: 2 s; 4 s for a large vehicle in a tunnel; doubled when wet; 5 m stopped in a tunnel
    assert (g.t_gap, g.t_gap_tunnel_large, g.t_gap_wet_factor, g.s0_tunnel) == (2.0, 4.0, 2.0, 5.0)
    assert g.t_gap_wet_factor * g.t_gap == g.t_gap_tunnel_large      # §2.3.5: T_follow = 4 s either way
    # StVO § 4(3): 50 m, Autobahn, > 50 km/h, > 3,5 t
    assert g.d_truck == 50.0
    assert g.d_truck_v_above == pytest.approx(50 / 3.6)
    assert g.d_truck_mass_above == pytest.approx(3500.0)
    assert [f.name for f in dataclasses.fields(C.LegalLimits)] == [
        "w_body", "w_body_conditioned", "len_articulated", "kingpin_to_rear", "kingpin_front_swing",
        "v_truck_max", "t_gap", "t_gap_tunnel_large", "t_gap_wet_factor", "s0_tunnel",
        "d_truck", "d_truck_v_above", "d_truck_mass_above"]
    assert all(f.type == "float" for f in dataclasses.fields(C.LegalLimits))
    # b_n is derived (§2.3.3: min(b_max, R79Limits.a_rear)), never a LegalLimits field; AASHTO is withdrawn
    assert not any("b_n" in f.name or "decel" in f.name for f in dataclasses.fields(C.LegalLimits))
    src = inspect.getsource(C.LegalLimits)
    assert "R79Limits.a_rear" in src and "AASHTO" not in inspect.getsource(C)
    with pytest.raises(dataclasses.FrozenInstanceError):
        g.t_gap = 0.0  # type: ignore[misc]


def test_legal_limits_exported():
    ns: dict = {}
    exec("from ets2bot.contracts import *", ns)
    assert ns["LegalLimits"] is C.LegalLimits and ns["R79Limits"] is C.R79Limits
    from ets2bot.contracts import LegalLimits  # noqa: F401


def test_legal_limits_every_field_cited():
    """Each LegalLimits field is preceded by a comment carrying a clause citation (U1 provenance)."""
    src = inspect.getsource(C.LegalLimits)
    lines = src.splitlines()
    cites = ("96/53/EC", "92/6/EEC", "Highway Code", "rule 126", "StVO", "(same URL", "Same rule 126", "->")
    for f in dataclasses.fields(C.LegalLimits):
        i = next(k for k, ln in enumerate(lines) if ln.strip().startswith(f"{f.name}:"))
        k = i - 1
        block = []
        while k >= 0 and (lines[k].strip().startswith("#") or ":" in lines[k] and "float =" in lines[k]):
            if lines[k].strip().startswith("#"):
                block.append(lines[k])
            k -= 1
        assert any(c in ln for ln in block for c in cites), f.name


def test_p_constants():
    """§3.5: category-P constants are named constants in contracts.py, each with its definition."""
    assert (C.KMH_PER_MPS, C.KG_PER_T, C.G_STANDARD, C.ALPHA_95) == (3.6, 1000.0, 9.80665, 0.05)
    assert C.R79Limits().v_rear_cap == 130 / 3.6
    assert C.LegalLimits().v_truck_max == 90 / 3.6 and C.LegalLimits().d_truck_mass_above == 3500.0
    src = inspect.getsource(C)
    for n in P_CONSTANTS:
        line = next(ln for ln in src.splitlines() if re.match(rf"{n}(: float)? = ", ln))
        assert "# P:" in line, n






def test_traffic_side_literal():
    assert typing.get_args(C.TrafficSide) == ("right", "left")
    assert typing.get_type_hints(C.LaneSpan)["traffic"] == C.TrafficSide


def test_action_set_branching():
    """§3.3 "# len(lon); x2 while a lane-change start is open": ActionSet carries no intent, so len(lon)."""
    lv = [C.LonLevel(f"L{i}", 0.0, 0.0, False, True) for i in range(5)]
    st = C.SteerLevels(u_lim=1.0, u_cov=1.0, u_d=0.1, u_J=None)
    assert C.ActionSet(st, tuple(lv), 0.06, 0.12).branching == 5
    assert C.ActionSet(st, (), 0.06, 0.12).branching == 0


def _lv(row):
    return [None if np.isnan(x) else round(float(x), 12) for x in row]


def test_steer_levels_order_and_nan():
    """§3.3 SteerLevels.levels: (rows, 7) in the order u_0, +-u_lim, u_0 +- u_J, u_0 +- u_d, clipped to
    +-u_lim; a level within u_d of an earlier one is NaN. Values are binary fractions (exact in floats)."""
    st = C.SteerLevels(u_lim=1.0, u_cov=1.0, u_d=0.125, u_J=0.5)
    out = st.levels(np.array([0.0, -0.75, 0.25]), k=1.0, c=1.0)      # u_0 = -c*delta/k = 0, 0.75, -0.25
    assert out.shape == (3, 7)
    assert _lv(out[0]) == [0.0, 1.0, -1.0, 0.5, -0.5, 0.125, -0.125]
    # u_0 = 0.75: u_0+u_J -> clipped to 1.0 == +u_lim (dropped); u_0+u_d = 0.875 kept (0.125 from both)
    assert _lv(out[1]) == [0.75, 1.0, -1.0, None, 0.25, 0.875, 0.625]
    assert _lv(out[2]) == [-0.25, 1.0, -1.0, 0.25, -0.75, -0.125, -0.375]


def test_steer_levels_without_u_j_and_close_levels():
    st = C.SteerLevels(u_lim=1.0, u_cov=1.0, u_d=0.25, u_J=None)
    out = st.levels(np.array([-0.875]), k=1.0, c=1.0)                 # u_0 = 0.875, within u_d of +u_lim
    assert _lv(out[0]) == [0.875, None, -1.0, None, None, None, 0.625]
    # u_J smaller than u_d: u_0 +- u_J are within u_d of u_0 -> NaN
    out = C.SteerLevels(1.0, 1.0, 0.25, 0.125).levels(np.zeros(1), 1.0, 1.0)
    assert _lv(out[0]) == [0.0, 1.0, -1.0, None, None, 0.25, -0.25]


def test_steer_levels_ignore_u_cov():
    """§3.3: u_cov only flags a step above it as `extrapolated`; the levels are bounded by u_lim alone."""
    d = np.array([0.0, -0.75, 0.25])
    a = C.SteerLevels(u_lim=1.0, u_cov=1.0, u_d=0.125, u_J=0.5).levels(d, 1.0, 1.0)
    b = C.SteerLevels(u_lim=1.0, u_cov=0.25, u_d=0.125, u_J=0.5).levels(d, 1.0, 1.0)
    np.testing.assert_array_equal(a, b)


def test_steer_levels_u_d_exactly_kept_for_any_delta():
    """u_0 +- u_d lie exactly u_d from u_0 and survive for non-binary values too (no float tolerance)."""
    st = C.SteerLevels(u_lim=10.0, u_cov=10.0, u_d=0.1, u_J=None)
    delta = np.linspace(-1.0, 1.0, 2001)
    out = st.levels(delta, k=0.7, c=1.3)
    assert not np.isnan(out[:, [0, 1, 2, 5, 6]]).any()
    assert np.isnan(out[:, [3, 4]]).all()


def test_ocrline_fields_match_screen_ocrline():
    """§3.1 OcrLine '= screen.OcrLine fields' (read from source; importing screen changes DPI awareness)."""
    tree = ast.parse((REPO / "ets2bot" / "screen.py").read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "OcrLine")
    src_fields = [(s.target.id, ast.unparse(s.annotation)) for s in cls.body if isinstance(s, ast.AnnAssign)]
    ours = [(f.name, f.type) for f in dataclasses.fields(C.OcrLine)]
    assert ours == src_fields


# --------------------------------------------------------------------------------------- fakes

class FakeClock:
    def __init__(self):
        self.t = 0.0

    def now(self) -> float:
        return self.t

    def sleep_until(self, t: float) -> None:
        self.t = max(self.t, t)


class FakeBridge:
    enabled = False
    axes_enabled = False

    def read(self): return None
    def alive(self, t=None) -> bool: return True
    def new_events(self, t=None): return []
    def configs(self, t=None): return {}
    def set_axes(self, steering=None, throttle=None, brake=None, clutch=None) -> None: ...
    def press(self, name, duration=0.12) -> None: ...
    def hold(self, name, on=True) -> None: ...
    def pump(self) -> None: ...
    def release_all(self) -> None: ...
    def published_seq(self) -> int: return 0
    def applied_seq(self) -> int: return 0
    def frame_counter(self) -> int: return 0


class FakeTraffic:
    def traffic(self): return []
    def parked(self): return []
    def semaphores(self): return []
    def route(self): return []


class FakeScreen:
    def window_exists(self): return True
    def focused(self): return True
    def read(self): return []
    def click(self, x, y): ...
    def key(self, name): ...
    def launch(self): ...


class FakeArea:
    e_map = 0.0
    holes = np.zeros((1, 1), dtype=bool)
    def clearance(self, pts): return np.zeros(len(pts))
    def lane_at(self, pts): return -np.ones(len(pts), dtype=int)
    def s_at(self, pts): return np.zeros(len(pts))


class FakeOccupancy:
    def collides(self, fp, t): return np.zeros(len(t), dtype=bool)
    def rear_gap_ok(self, X, t, target): return np.ones(len(t), dtype=bool)
    def lane_speed(self, ref, s): return 0.0


class FakeLimits:
    def prior(self, md, item, s=None): return 0.0
    def variant(self, md, item, forward, s=None): return None
    def observe(self, item, v_limit, *, forward=None, s=None): ...
    def source(self, md, item, forward, s): return "prior"
    def along(self, route): return np.zeros(1), np.zeros(1)


class FakeLaneFrame:
    @classmethod
    def from_route(cls, route, reach=None): return cls()
    @classmethod
    def from_polyline(cls, p, s0=0.0, reach=None): return cls()
    def point(self, s, d=0.0): return np.zeros(2)
    def project(self, q, s_hint=None): return np.zeros(1), np.zeros(1), np.zeros(1, int)
    def width_at(self, s): return np.zeros(1)
    def ref_at(self, s): return C.LaneRef("road", 1, 0, forward=True)


class FakeKnowledge:
    def get(self, kind): return {}
    def put(self, kind, key, value, evidence): ...


class FakeLog:
    def emit(self, kind, state, **data): ...


class FakeLatProfile:
    d0 = dd0 = ddd0 = 0.0
    d_T = a_lim = j_lim = 1.0
    T = 0.0
    segments = ()

    def jerk(self, t): return 0.0
    def state(self, t): return (self.d_T, 0.0, 0.0)


class FakeBody:
    def update(self, t, cmd): ...
    def faults(self): return ()
    def clear(self, name): ...


class FakeLatPlan:                      # §3.3 LatPlan has no members: any object satisfies it
    pass


class FakeAreaSearcher:
    def __init__(self, models, clock): ...
    def solve(self, p, t_start): return None


class FakeSignalUnobserved(RuntimeError):     # §3.7 rd34: executor.SignalUnobserved's shape
    def __init__(self, msg, evidence):
        super().__init__(msg)
        self.evidence = dict(evidence)
        self.prefab_uid = self.evidence.get("prefab_uid")
        self.semaphore_id = self.evidence.get("semaphore_id")
        self.semaphores = self.evidence.get("semaphores")


class FakeAreaTimer:
    def plan_time(self, md, which, goal, pose, dest=None): return None


class FakeTripPlanner:
    def plan(self, md, obs, route): return []
    def check(self, s, fuel, bound=None, *, rest_left=C.NOT_GIVEN, s_reach=None):
        return C.StopDecision("none", (), False, True, None, None)


class FakeSkill:
    name = "fake"

    def start(self, ctx, obs, goal): ...
    def tick(self, ctx, obs): return C.SkillStatus("running", "")
    def timeout(self, ctx): return 0.0
    def abort(self, ctx): ...


def test_fakes_satisfy_protocols():
    pairs = [(FakeClock(), C.Clock), (FakeBridge(), C.BridgeLike), (FakeTraffic(), C.TrafficLike),
             (FakeScreen(), C.ScreenLike), (FakeArea(), C.AllowedArea), (FakeOccupancy(), C.OccupancyForecast),
             (FakeLimits(), C.SpeedLimits), (FakeKnowledge(), C.Knowledge), (FakeLog(), C.EventLog),
             (FakeSkill(), C.Skill), (FakeBody(), C.Body), (FakeLatProfile(), C.LatProfile),
             (FakeAreaTimer(), C.AreaTimer), (FakeTripPlanner(), C.TripPlanner), (FakeLaneFrame(), C.LaneFrame),
             (FakeLatPlan(), C.LatPlan), (FakeAreaSearcher(None, None), C.AreaSearcher),
             (FakeSignalUnobserved("m", {"prefab_uid": 1}), C.SignalUnobserved)]
    for obj, proto in pairs:
        assert isinstance(obj, proto), proto.__name__
    assert not isinstance(object(), C.BridgeLike)
    assert not isinstance(FakeTraffic(), C.BridgeLike)


# --------------------------------------------------------------------------------------- dataclasses construct

def _all_instances() -> dict[str, object]:
    ref = C.LaneRef("road", 1, 1, forward=True)
    pref = C.LaneRef("prefab", 2, 0, exit_rank=1)
    # rig numbers: the recorded-telemetry values quoted in architecture.md §4.1 (L, a, L2); the rest arbitrary
    geom = C.RigGeometry(L=3.55, a=-0.45, L2=7.28, w=2.55, mirror_half=1.275, track_half=1.0, tractor_front=4.0,
                         tractor_rear=1.0,
                         trailer_front=2.04, trailer_rear=12.0, theta_max=1.0,
                         provenance={"L": "telemetry:wheel_pos", "w": "law:96/53/EC I.1.2"})
    lon = (C.LonLevel("FULL", 1.0, 0.0, False, True), C.LonLevel("COAST", 0.0, 0.0, False, True),
           C.LonLevel("PARK_HOLD", 0.0, 1.0, True, True))
    tbox = C.TractorBox(front=4.9, rear=1.2, half_width=1.4, half_width_body=1.25,
                        source="def/vehicle/truck/x/chassis.pmd")
    steer = C.SteerLevels(u_lim=1.0, u_cov=1.0, u_d=0.125, u_J=None)
    acts = C.ActionSet(steer, lon, 0.06, 0.12)
    par = C.ParallelSection(prefab_uid=2, lane_a=pref, lane_b=C.LaneRef("prefab", 2, 0, exit_rank=1, branch=1),
                            s0=1.0, s1=20.0)
    M = 4
    span = C.LaneSpan(ref, 0.0, np.zeros((M, 2)), np.full(M, 4.5), np.zeros(M), np.full(M, 25.0),
                      {"left": None, "right": pref}, traffic="right", e_map=0.0)   # synthetic span: 0.0 explicit
    win = C.LaneChangeWindow(ref, pref, "left", 10.0, 100.0)
    turn = C.TurnSpec("turn", "right", 50.0, 70.0)
    stop = C.StopLine(60.0, 2, 7, (1.0, 2.0))
    goal = C.GoalSpec("route_end")
    goal_poly = C.GoalSpec("trigger", polygon=np.zeros((4, 2)), pose=(0.0, 0.0, 0.0), body="trailer")
    route = C.LaneRoute(steps=[(1, 2, 0)], spans=[span], lc_windows=[win], turns=[turn], stops=[stop],
                        length=100.0, togo=lambda r, s: 0.0, goal=goal, lex=(0, 0.0))
    intent = C.Intent("lane_change", "left", ref, pref, 10.0, 100.0, None, False)
    X = np.zeros(C.STATE_DIM)
    ego = C.EgoState(t=0.0, X=X, accel=0.0, yaw_rate=0.0, geom=geom, mass_kg=1.0, grade=0.0,
                     blinker="off", v_limit_now=25.0)
    obj = C.TrackedObject(id=3, box=np.zeros((4, 2)), v=0.0, a=0.0, heading=0.0, length=1.0, width=1.0,
                          lanes=(ref,), parked=False)
    sig = C.SignalObs(id=7, pos=(1.0, 2.0), state=0, time_remaining=0.0, stop=stop)
    world = C.WorldState(ego, [obj], [sig], [("player.fined", {"fine.offence": "crash", "fine.amount": "1"})])
    rules = C.RuleSet(v_allow=lambda s: np.zeros_like(s), stop_walls=[(60.0, 0.0, 1.0)], follow_T=2.0,
                      follow_D_truck=lambda v, r: 0.0, s0=0.0, lc=C.R79Limits(), signal="off", t_signal_on=None)
    plan = C.Plan(t0=0.0, dt=0.12, steer=np.zeros(2), lat_mode=["keep", "move"], lon=[lon[0], lon[1]],
                  states=np.zeros((3, C.STATE_DIM)), lanes=[ref, None], blinker="off", intent_status="none",
                  lex=(0, 0, 0, 0.0, 0, 0), emergency=False, found=True, complete=True, rows=6, expansions=2,
                  compute_s=0.0, binding="limit")
    prob = C.SearchProblem(mode="road", start=X, t0=0.0, geom=geom, actions=acts, area=FakeArea(),
                           occupancy=FakeOccupancy(), rules=rules, intent=intent,
                           togo=lambda Xs: np.zeros(len(Xs)), horizon=1.0, goal=None, inflation=0.0,
                           e_map=0.0, budget_s=0.0, budget_rows=0, incumbent=plan)
    task = C.DriveTask("road", route, goal, allow_reverse=False, stop_at_end=True)
    dstat = C.DriveStatus("running", "", 0.0, 0.0, plan)
    body = C.BodyCommand("left", lights="low", engine=True, parking_brake=False)
    fault = C.BodyFault(name="lblinker", wanted="left", seen="off", t_hold=0.0, live_held=1.0,
                        preconditions_ok=True)
    line = C.OcrLine("继续", 1, 2, 3, 4)
    obs = C.Observation(t=0.0, process="RUNNING", sim="LIVE", screen="DRIVING", screen_lines=(line,),
                        screen_idle=False, place="ON_LANE", place_ref=ref, rig_in_trigger=False, vehicle={"speed": 0.0},
                        mission={"job_active": 1}, events=(("job.delivered", {}),), stop_requested=False,
                        body_faults=(fault,))
    g = C.Goal("DELIVER", None)
    sk = C.SkillStatus("verified", "observed")
    tr = C.Transition("S_DRIVE", "predicate", lambda o, gl: True, "S_STOP", "stop requested")
    ctx = C.Context(bridge=FakeBridge(), traffic=FakeTraffic(), screen=FakeScreen(), clock=FakeClock(),
                    md=None, models=None, knowledge=FakeKnowledge(), log=FakeLog(), limits=FakeLimits(),
                    trip=None, body=FakeBody())
    sp = C.StopPlan("rest", goal_poly, None, 1000.0, 60.0, "rest due")
    inf = float("inf")
    fail = C.LanePlanFailure([(1, 2, 0)], [], [], [], [], 0.0, lambda r, s: inf, goal, (inf,) * 6,
                             failure={"kind": "no_lane_plan", "message": "no lane continues", "joins": [],
                                      "excluded": []})
    dec = C.StopDecision("keep", (sp,), False, True, 30.0, None)
    hand = C.Handover(s=120.0, side="right", point=(1.0, 2.0), how="layby_edge", edge=(0, 1))
    unobs = C.UnobservedSignal(stop, d=40.0, within_cover=False, wall=None, s_report=20.0)
    spawn = C.SpawnPoint(kind=3, index=0, pos=(1.0, 2.0), axis=(0.0, -1.0))
    rules_u = C.Rules(**{f.name: getattr(rules, f.name) for f in dataclasses.fields(C.RuleSet)}, unobserved=(unobs,))
    return {
        "OcrLine": line, "RigGeometry": geom, "TractorBox": tbox, "LonLevel": lon[0], "SteerLevels": steer, "ActionSet": acts, "ParallelSection": par, "LaneRef": pref,
        "LaneSpan": span, "LaneChangeWindow": win, "TurnSpec": turn, "StopLine": stop, "GoalSpec": goal_poly,
        "LaneRoute": route, "Intent": intent, "EgoState": ego, "TrackedObject": obj, "SignalObs": sig,
        "WorldState": world, "RuleSet": rules, "R79Limits": C.R79Limits(), "LegalLimits": C.LegalLimits(), "SearchProblem": prob, "Plan": plan,
        "DriveTask": task, "DriveStatus": dstat, "BodyCommand": body, "BodyFault": fault, "Observation": obs, "Goal": g,
        "SkillStatus": sk, "Transition": tr, "Context": ctx, "StopPlan": sp, "LanePlanFailure": fail,
        "StopDecision": dec, "Handover": hand, "UnobservedSignal": unobs, "Rules": rules_u, "SpawnPoint": spawn,
    }


def test_every_dataclass_constructs():
    inst = _all_instances()
    assert set(inst) == DATACLASSES
    for name, obj in inst.items():
        assert type(obj) is getattr(C, name), name


def test_defaults():
    assert C.TurnSpec("roundabout_exit", "left", 0.0, 1.0).approach_side == "none"
    assert C.TurnSpec("roundabout_exit", "left", 0.0, 1.0, approach_side="right").approach_side == "right"
    assert C.LaneRef("road", 1, 1, forward=True).exit_rank == -1
    assert C.LaneRef("road", 1, 1, forward=True).branch == 0
    assert C.LaneRef("prefab", 2, 1, exit_rank=1, branch=0) != C.LaneRef("prefab", 2, 1, exit_rank=1, branch=3)
    assert C.LaneRef("prefab", 2, 1, exit_rank=1).forward is None                          # prefab: None
    # §3.4 LaneRef direction: (road, uid, 0) is two centrelines on a two-way road; forward makes the ref unique
    assert C.LaneRef("road", 1, 0, forward=True) != C.LaneRef("road", 1, 0, forward=False)
    assert [f.name for f in dataclasses.fields(C.LaneRef)] == ["kind", "item", "lane", "exit_rank", "branch", "forward"]
    assert [f.name for f in dataclasses.fields(C.LaneRef) if f.kw_only] == ["exit_rank", "branch", "forward"]
    g = C.GoalSpec("pose")
    assert (g.polygon, g.pose, g.body, g.whole_rig) == (None, None, "rig", True)
    assert C.BodyCommand("off", "off", False, True).hazard is False
    assert C.DriveTask("area", None, g, allow_reverse=False).stop_at_end is False
    assert C.R79Limits().t_lat_min < C.R79Limits().t_signal_min   # §5.6.4.6.4: 1 s move start before the 3-5 s touch


def test_laneref_positional_misuse_raises():
    """§3.4 decision: every field after `lane` is keyword-only, so LaneRef("prefab", 7, 1, 2, 3)
    raises instead of mis-assigning fields."""
    with pytest.raises(TypeError):
        C.LaneRef("prefab", 7, 1, 2, 3)
    with pytest.raises(TypeError):
        C.LaneRef("prefab", 7, 1, 2)
    r = C.LaneRef("prefab", 7, 1, exit_rank=2, branch=3)
    assert (r.exit_rank, r.branch, r.forward) == (2, 3, None)


def test_lanespan_e_map_is_required():
    """§3.4 decision: LaneSpan.e_map has no default (a span nobody measured cannot claim an exact
    centreline)."""
    f = {x.name: x for x in dataclasses.fields(C.LaneSpan)}["e_map"]
    assert f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING
    ref = C.LaneRef("road", 1, 0, forward=True)
    with pytest.raises(TypeError):
        C.LaneSpan(ref, 0.0, np.zeros((2, 2)), np.ones(2), np.zeros(2), np.ones(2), {}, traffic="right")


def test_lane_plan_failure_is_a_lane_route_value():
    """§3.4 decision: LanePlanFailure is a LaneRoute subclass (empty plan + `failure` dict); the
    isinstance test is the only test, and each instance owns its failure dict."""
    assert issubclass(C.LanePlanFailure, C.LaneRoute)
    f = _all_instances()["LanePlanFailure"]
    assert isinstance(f, C.LaneRoute) and isinstance(f, C.LanePlanFailure)
    assert not isinstance(_all_instances()["LaneRoute"], C.LanePlanFailure)
    assert [x.name for x in dataclasses.fields(C.LanePlanFailure)] == \
        [x.name for x in dataclasses.fields(C.LaneRoute)] + ["failure"]
    a = C.LanePlanFailure([], [], [], [], [], 0.0, lambda r, s: 0.0, C.GoalSpec("route_end"), ())
    b = C.LanePlanFailure([], [], [], [], [], 0.0, lambda r, s: 0.0, C.GoalSpec("route_end"), ())
    assert a.failure == {} and a.failure is not b.failure


def test_trip_check_signature_and_not_given():
    """§3.9 TripPlanner.check(s, fuel, bound=None, *, rest_left=NOT_GIVEN, s_reach=None); NOT_GIVEN is one
    module-level sentinel, distinct from None (= no rest timer)."""
    sig = inspect.signature(C.TripPlanner.check)
    P = inspect.Parameter
    assert [(n, q.kind) for n, q in sig.parameters.items()] == [
        ("self", P.POSITIONAL_OR_KEYWORD), ("s", P.POSITIONAL_OR_KEYWORD), ("fuel", P.POSITIONAL_OR_KEYWORD),
        ("bound", P.POSITIONAL_OR_KEYWORD), ("rest_left", P.KEYWORD_ONLY), ("s_reach", P.KEYWORD_ONLY)]
    assert sig.parameters["rest_left"].default is C.NOT_GIVEN and C.NOT_GIVEN is not None
    assert sig.parameters["bound"].default is None and sig.parameters["s_reach"].default is None
    assert repr(C.NOT_GIVEN) == "NOT_GIVEN" and type(C.NOT_GIVEN) is C._NotGiven
    assert C.__annotations__["NOT_GIVEN"] == "Final"                       # §3.9 `NOT_GIVEN: Final = _NotGiven()`
    assert not hasattr(C.NOT_GIVEN, "__dict__")                            # no state
    d = C.StopDecision("none", (), False, True, None, None)
    assert (d.passed, d.replaced, d.unbounded, d.rest_clock) == ((), (), frozenset(), "given")


def test_footprint_outline_and_tractor_box_widths():
    """§3.2 E7 box: footprint_points(..., outline="body" | "outer"), default "body"; TractorBox keeps both
    half-widths (half_width includes the mirrors)."""
    q = inspect.signature(C.footprint_points).parameters["outline"]
    assert q.default == "body"
    assert [f.name for f in dataclasses.fields(C.TractorBox)] == ["front", "rear", "half_width", "half_width_body",
                                                                  "source", "mirror_rear", "mirror_front"]


def test_mirror_extent_fields_are_trailing_defaults():
    """§3.2 rd15 (decision): RigGeometry and TractorBox end with mirror_rear, mirror_front, both
    None by default, so no existing constructor changes. rd47/rd51: RigGeometry then ends with the mark
    reference offsets tractor_ref, trailer_ref, also None by default."""
    for cls, tail in ((C.RigGeometry, ["mirror_rear", "mirror_front", "tractor_ref", "trailer_ref"]),
                      (C.TractorBox, ["mirror_rear", "mirror_front"])):
        fs = dataclasses.fields(cls)
        k = len(tail)
        assert [f.name for f in fs[-k:]] == tail, cls.__name__
        assert all(f.default is None for f in fs[-k:]), cls.__name__
        assert all(f.default is dataclasses.MISSING for f in fs[:-k] if f.default_factory is dataclasses.MISSING)
    box = C.TractorBox(4.9, 1.2, 1.6, 1.3, "x")
    assert (box.mirror_rear, box.mirror_front) == (None, None)


def test_observation_screen_evidence_is_a_trailing_field():
    """§3.8 rd15: screen_evidence is a real dataclass field (dict | None, default None), the last one;
    screen_idle is bool | None (None = no decision)."""
    fs = dataclasses.fields(C.Observation)
    assert fs[-1].name == "screen_evidence" and fs[-1].default is None
    obs = _all_instances()["Observation"]
    assert obs.screen_evidence is None
    ev = {"decision": None, "why": ["one usable read: two are needed"], "reads": [0.0]}
    obs2 = dataclasses.replace(obs, screen_idle=None, screen_evidence=ev)
    assert obs2.screen_evidence == ev and obs2.screen_idle is None
    assert typing.get_type_hints(C.Observation)["screen_idle"] == (bool | None)


def test_body_init_and_toggle_latency():
    """§3.7 rd15: Body.__init__(bridge, clock, latency, *, log=None, frame=None, t_frame_max=None);
    ToggleLatency = {max_s, n, median}."""
    sig = inspect.signature(C.Body.__init__)
    P = inspect.Parameter
    assert [(n, q.kind) for n, q in sig.parameters.items()] == [
        ("self", P.POSITIONAL_OR_KEYWORD), ("bridge", P.POSITIONAL_OR_KEYWORD), ("clock", P.POSITIONAL_OR_KEYWORD),
        ("latency", P.POSITIONAL_OR_KEYWORD), ("log", P.KEYWORD_ONLY), ("frame", P.KEYWORD_ONLY),
        ("t_frame_max", P.KEYWORD_ONLY)]
    assert all(sig.parameters[k].default is None for k in ("log", "frame", "t_frame_max"))
    assert list(typing.get_type_hints(C.ToggleLatency)) == ["max_s", "n", "median"]
    rec: C.ToggleLatency = {"max_s": 0.13, "n": 59, "median": 0.05}
    assert rec["n"] == 59


def test_speedlimits_source_order_members():
    """§3.4 rd15: SpeedLimits.variant / .source, and observe(item, v_limit, *, forward=None, s=None)."""
    sig = inspect.signature(C.SpeedLimits.observe)
    assert [n for n, q in sig.parameters.items() if q.kind is q.KEYWORD_ONLY] == ["forward", "s"]
    assert typing.get_args(typing.get_type_hints(C.SpeedLimits.source)["return"]) == ("measured", "map", "prior")
    assert list(inspect.signature(C.SpeedLimits.variant).parameters) == ["self", "md", "item", "forward", "s"]


def test_steer_input_step_end_target_keywords():
    """§3.3 rd21: steer_input(..., u_lim, *, psi_e, d, a, a1=None, v_stand=0.0, v1=None, kappa1=None): psi_e, d
    and a are required keywords; `recover` is withdrawn (rd17)."""
    ps = inspect.signature(C.steer_input).parameters
    E = inspect.Parameter.empty
    kw = [(n, q.default) for n, q in ps.items() if q.kind is q.KEYWORD_ONLY]
    assert kw == [("psi_e", E), ("d", E), ("a", E), ("a1", None), ("v_stand", 0.0), ("v1", None), ("kappa1", None)]
    assert "recover" not in ps
    with pytest.raises(TypeError):                                  # a call without psi_e, d, a is rejected
        C.steer_input(0.0, 0.0, 10.0, 0.0, 0.06, None, 1.0)


def test_route_time_bound_keyword():
    """§3.4 rd21/rd28: route_time(..., transition_extra=None, *, excluded=None, bound=False); route_time_cost
    takes the same keywords."""
    for fn in (C.route_time, C.route_time_cost):
        ps = inspect.signature(fn).parameters
        assert [(n, q.default) for n, q in ps.items() if q.kind is q.KEYWORD_ONLY] == [("excluded", None),
                                                                                        ("bound", False)], fn
    assert C.AyBands is tuple


def test_step_levels_and_r79_keywords():
    """§3.2 rd20: rig.step(..., grade, *, levels=None, r79=None)."""
    ps = inspect.signature(C.step).parameters
    assert {n: q.default for n, q in ps.items() if q.kind is q.KEYWORD_ONLY} == {"levels": None, "r79": None}


def test_lateral_step_plan_keyword_and_latplan():
    """§3.3 rd33: lateral_step(x, d_T, a_lim, j_lim, dt_r, *, plan=None); LatPlan is the construction's state,
    made by actions.LatPlan() (the contracts Protocol cannot be instantiated)."""
    ps = inspect.signature(C.lateral_step).parameters
    assert [(n, q.default) for n, q in ps.items() if q.kind is q.KEYWORD_ONLY] == [("plan", None)]
    assert list(ps)[:5] == ["x", "d_T", "a_lim", "j_lim", "dt_r"]
    with pytest.raises(TypeError):
        C.LatPlan()


def test_area_searcher_interface():
    """§3.6 rd37: AreaSearcher(models, clock).solve(p, t_start) -> Plan."""
    assert list(inspect.signature(C.AreaSearcher.__init__).parameters) == ["self", "models", "clock"]
    assert list(inspect.signature(C.AreaSearcher.solve).parameters) == ["self", "p", "t_start"]


def test_e_int_step_is_required():
    """§3.2 rd42: e_int_at's step `dt` is required (dt_r in road mode, dt in area mode); path and table are
    keyword-only. e_int_table_at(dt, path=None) takes dt None only as an explicit argument (offline tools);
    e_int_dt_rs(path=None); reload_e_int() takes nothing."""
    ps = inspect.signature(C.e_int_at).parameters
    assert [(n, q.kind, q.default) for n, q in ps.items()] == [
        ("v", inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.empty),
        ("dt", inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.empty),
        ("path", inspect.Parameter.KEYWORD_ONLY, None), ("table", inspect.Parameter.KEYWORD_ONLY, None)]
    ps = inspect.signature(C.e_int_table_at).parameters
    assert [(n, q.default) for n, q in ps.items()] == [("dt", inspect.Parameter.empty), ("path", None)]
    assert [(n, q.default) for n, q in inspect.signature(C.e_int_dt_rs).parameters.items()] == [("path", None)]
    assert not inspect.signature(C.reload_e_int).parameters


def test_world_state_rd39_fields_are_trailing_defaults():
    """§3.5 rd39: WorldState.released (frozenset of route.stops indices) and feed_range (None: not measured) are
    the last fields, with defaults, so a positional WorldState(ego, objects, signals, events) is unchanged."""
    names = [f.name for f in dataclasses.fields(C.WorldState)]
    assert names[-2:] == ["released", "feed_range"]
    w = _all_instances()["WorldState"]
    assert w.released == frozenset() and w.feed_range is None


def test_rules_and_unobserved_signal():
    """§3.5 rd34/rd39: Rules is a RuleSet plus `unobserved`, kept by dataclasses.replace; an UnobservedSignal
    beyond the report distance has wall None and its report point s_report; s_report defaults to None."""
    inst = _all_instances()
    r = inst["Rules"]
    assert issubclass(C.Rules, C.RuleSet) and isinstance(r, C.RuleSet)
    assert [f.name for f in dataclasses.fields(C.Rules)] == \
        [f.name for f in dataclasses.fields(C.RuleSet)] + ["unobserved"]
    assert C.Rules(**{f.name: getattr(r, f.name) for f in dataclasses.fields(C.RuleSet)}).unobserved == ()
    assert dataclasses.replace(r, s0=1.0).unobserved == r.unobserved
    u = inst["UnobservedSignal"]
    assert u.wall is None and u.s_report == 20.0
    near = C.UnobservedSignal(u.stop, 5.0, True, (60.0, 0.0, float("inf")))
    assert near.s_report is None


def test_signal_unobserved_interface():
    """§3.7 rd34: SignalUnobserved(msg, evidence) with evidence and the three OF36 attributes. The doc's base
    RuntimeError is the implementation's (a Protocol is not an exception class)."""
    assert list(inspect.signature(C.SignalUnobserved.__init__).parameters) == ["self", "msg", "evidence"]
    assert set(C.SignalUnobserved.__annotations__) == {"evidence", "prefab_uid", "semaphore_id", "semaphores"}
    e = FakeSignalUnobserved("m", {"prefab_uid": 77, "semaphore_id": 13, "semaphores": []})
    assert isinstance(e, RuntimeError) and isinstance(e, C.SignalUnobserved)
    assert (e.prefab_uid, e.semaphore_id, e.semaphores) == (77, 13, [])
    assert not isinstance(RuntimeError("m"), C.SignalUnobserved)


def test_mark_reference_offsets_and_area_holes():
    """§3.2 rd47/rd51: RigGeometry.tractor_ref / trailer_ref (float | None = None); §3.4 rd51: AllowedArea.holes
    is a member of the interface (an area without it does not satisfy AllowedArea); §3.4 rd50:
    junction_surface(md, pf_uid) -> list[np.ndarray]."""
    hints = typing.get_type_hints(C.RigGeometry)
    assert hints["tractor_ref"] == hints["trailer_ref"] == (float | None)
    g = _all_instances()["RigGeometry"]
    assert (g.tractor_ref, g.trailer_ref) == (None, None)
    assert "holes" in C.AllowedArea.__annotations__
    assert typing.get_type_hints(C.AllowedArea)["holes"] is np.ndarray

    no_holes = type("NoHoles", (), {k: v for k, v in vars(FakeArea).items() if k != "holes"})
    assert isinstance(FakeArea(), C.AllowedArea) and not isinstance(no_holes(), C.AllowedArea)
    assert list(inspect.signature(C.junction_surface).parameters) == ["md", "pf_uid"]


def test_spawn_points_interface():
    """§3.4 rd54: SpawnPoint(kind, index, pos, axis), frozen, no defaults; spawn_points(md, pf_uid, kinds=None)."""
    assert [(f.name, f.default is dataclasses.MISSING) for f in dataclasses.fields(C.SpawnPoint)] ==         [("kind", True), ("index", True), ("pos", True), ("axis", True)]
    ps = inspect.signature(C.spawn_points).parameters
    assert [(n, q.default) for n, q in ps.items()] == [("md", inspect.Parameter.empty),
                                                        ("pf_uid", inspect.Parameter.empty), ("kinds", None)]


def test_goalspec_route_is_a_trailing_default():
    """§3.4 rd64: GoalSpec.route (the next leg's LaneRoute for a gate goal) is the last field, None by default,
    so every existing GoalSpec(kind, ...) construction is unchanged."""
    fs = dataclasses.fields(C.GoalSpec)
    assert fs[-1].name == "route" and fs[-1].default is None
    assert typing.get_type_hints(C.GoalSpec)["route"] == (C.LaneRoute | None)
    inst = _all_instances()
    assert inst["GoalSpec"].route is None
    g = C.GoalSpec("gate", pose=(0.0, 0.0, 0.0), route=inst["LaneRoute"])
    assert g.route is inst["LaneRoute"] and dataclasses.replace(g, body="rig").route is g.route


def test_searcher_extent_interface():
    """§3.6 rd67: Searcher.extent(p) -> (T_h(X), term, d_tail(v_top)), a member of the Searcher interface."""
    assert list(inspect.signature(C.Searcher.extent).parameters) == ["self", "p"]
    assert typing.get_type_hints(C.Searcher.extent, globalns=vars(C))["return"] == tuple[float, str, float]
    assert "extent" in C.Searcher.__protocol_attrs__


def test_lane_plan_keywords_and_route_s():
    """§3.4 rd75: lane_plan and plan_route take keyword-only actions=None and vt_end=inf (∞: range end not
    known); dp_s / out_s(route, s) convert between the output route s (LaneSpan.s0) and the DP's s."""
    for fn in (C.lane_plan, C.plan_route):
        ps = inspect.signature(fn).parameters
        assert [(n, q.default) for n, q in ps.items() if q.kind is q.KEYWORD_ONLY] == \
            [("actions", None), ("vt_end", math.inf)], fn.__name__
        assert list(ps)[-3] == "s_rear", fn.__name__
    for fn in (C.dp_s, C.out_s):
        assert list(inspect.signature(fn).parameters) == ["route", "s"], fn.__name__


def test_goalspec_body_syncs_whole_rig():
    """§3.4 "whole_rig ... equals body == "rig" (P0 syncs)": an explicit non-rig body clears whole_rig."""
    for body in ("tractor", "trailer"):
        assert C.GoalSpec("pose", body=body).whole_rig is False
        assert C.GoalSpec("pose", body=body, whole_rig=True).whole_rig is False
    assert C.GoalSpec("trigger", body="rig").whole_rig is True
    assert C.GoalSpec("pose", whole_rig=False).whole_rig is False      # legacy caller: kept as given


def test_track_half_is_a_rig_geometry_field():
    """§3.2: RigGeometry.track_half (front-axle half track from telemetry wheel_pos), required, after
    w, mirror_half."""
    names = [f.name for f in dataclasses.fields(C.RigGeometry)]
    assert names.index("mirror_half") == names.index("w") + 1
    assert names.index("track_half") == names.index("mirror_half") + 1
    assert dataclasses.fields(C.RigGeometry)[names.index("track_half")].default is dataclasses.MISSING
    a, b = C.SkillStatus("running", ""), C.SkillStatus("running", "")
    assert a.data == {} and a.data is not b.data


def test_frozen_dataclasses_are_frozen():
    inst = _all_instances()
    for name in ("RigGeometry", "LonLevel", "ActionSet", "LaneRef", "LaneChangeWindow", "TurnSpec", "StopLine",
                 "Intent", "R79Limits", "LegalLimits", "BodyFault", "Observation", "Goal", "Transition",
                 "StopDecision", "Handover", "UnobservedSignal", "SpawnPoint"):
        f = dataclasses.fields(getattr(C, name))[0].name
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(inst[name], f, None)


# --------------------------------------------------------------------------------------- real I/O classes

def _protocol_members(proto) -> set[str]:
    return set(proto.__protocol_attrs__)


def _signature_compatible(proto_fn, impl_fn) -> str | None:
    """None if impl accepts every call the protocol signature allows (same names, kinds, order, defaults;
    extra impl parameters optional). Otherwise a reason."""
    ps = list(inspect.signature(proto_fn).parameters.values())
    iparams = list(inspect.signature(impl_fn).parameters.values())
    named = [p for p in iparams if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)]
    for k, p in enumerate(ps):
        if k >= len(named) or named[k].name != p.name:
            return f"parameter {k} {p.name!r} missing or out of order"
        q = named[k]
        if q.kind != p.kind:
            return f"{p.name}: kind {q.kind} != {p.kind}"
        if p.default is not inspect.Parameter.empty and q.default != p.default:
            return f"{p.name}: default {q.default!r} != {p.default!r}"
    for q in named[len(ps):]:
        if q.default is inspect.Parameter.empty:
            return f"extra required parameter {q.name!r}"
    return None


def _check_methods(proto, cls):
    bad = {}
    for m in _protocol_members(proto):
        pfn = getattr(proto, m, None)
        if pfn is None or not callable(pfn):      # data member (annotation only)
            continue
        ifn = getattr(cls, m, None)
        if ifn is None or not callable(ifn):
            bad[m] = "missing"
            continue
        why = _signature_compatible(pfn, ifn)
        if why:
            bad[m] = why
    assert not bad, f"{cls.__name__} vs {proto.__name__}: {bad}"


def _init_assigned_attrs(cls) -> set[str]:
    tree = ast.parse(textwrap.dedent(inspect.getsource(cls.__init__)))
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == "self":
                    out.add(t.attr)
    return out


def test_shm_bridge_satisfies_bridgelike():
    from ets2bot.shm import Bridge
    _check_methods(C.BridgeLike, Bridge)
    data = {m for m in _protocol_members(C.BridgeLike) if not callable(getattr(C.BridgeLike, m, None))}
    assert data == {"enabled", "axes_enabled"}
    assert data <= _init_assigned_attrs(Bridge)          # set in __init__ (not run here: it maps memory)
    bare = object.__new__(Bridge)                        # no __init__: no CreateFileMapping
    for a in data:
        setattr(bare, a, False)
    assert isinstance(bare, C.BridgeLike)


def _local_bridge(monkeypatch, ctrl_seq: int = 0):
    """shm.Bridge over ctypes blocks in this process: shm._map is replaced, so __init__ runs without
    CreateFileMapping (no shared memory is opened or created)."""
    import ctypes
    from ets2bot import shm
    bufs = []
    # the control block already in the mapping (left by an earlier writer), as __init__ finds it
    pre = shm.Control()
    pre.seq = ctrl_seq
    pre.button_count = 1
    pre.button_names[0].value = b"parkingbrake"

    def fake_map(name, size):
        b = ctypes.create_string_buffer(size)
        bufs.append(b)
        if name == shm.CTRL_NAME:
            ctypes.memmove(b, ctypes.addressof(pre), ctypes.sizeof(pre))
        return ctypes.addressof(b)
    monkeypatch.setattr(shm, "_map", fake_map)
    br = shm.Bridge()
    br._bufs = bufs                                      # keep the blocks alive with the bridge
    return br


def test_shm_bridge_read_only_accessors(monkeypatch):
    """§3.1 decision: published_seq() = seq of the last control block pump() published (even,
    increasing); applied_seq() = Control.last_seq_applied; frame_counter() = telemetry `frame`."""
    br = _local_bridge(monkeypatch, ctrl_seq=40)
    assert br.published_seq() == 40                      # before the first pump: the block in the mapping
    br.pump()
    assert br.published_seq() == br._c.seq == 42
    br.press("parkingbrake", 0.05)                       # Body's pulse: s_press = published_seq() after it
    s_press = br.published_seq()
    assert s_press == 44 and s_press % 2 == 0
    assert br._c.buttons[0] == 1
    br._c.last_seq_applied = 42                          # the plugin has not applied the press yet
    assert br.applied_seq() == 42 and br.applied_seq() < s_press
    br._c.last_seq_applied = 44
    assert br.applied_seq() >= s_press
    br._t.seq, br._t.frame = 8, 123456789012
    assert br.frame_counter() == 123456789012
    assert isinstance(br.frame_counter(), int) and isinstance(br.applied_seq(), int)
    # a torn control block left in the mapping (odd seq): the last complete block is the even seq below it
    assert _local_bridge(monkeypatch, ctrl_seq=41).published_seq() == 40


def test_shm_frame_counter_follows_the_seqlock(monkeypatch):
    """frame_counter retries while the plugin writes (odd seq) and when the seq changed across the read."""
    br = _local_bridge(monkeypatch)

    class Scripted:                                      # telemetry block whose fields change between reads
        def __init__(self, seqs, frames):
            self._s, self._f = list(seqs), list(frames)

        @property
        def seq(self):
            return self._s.pop(0) if len(self._s) > 1 else self._s[0]

        @property
        def frame(self):
            return self._f.pop(0) if len(self._f) > 1 else self._f[0]
    # initial frame read, then: seq 3 (writing) -> retry; seq 4, frame 7, seq 6 (changed) -> retry;
    # seq 6, frame 8, seq 6 -> 8
    br._t = Scripted([3, 4, 6, 6, 6], [5, 7, 8])
    assert br.frame_counter() == 8


def test_ets2la_satisfies_trafficlike():
    from ets2bot.ets2la_mem import ETS2LA
    _check_methods(C.TrafficLike, ETS2LA)
    assert issubclass(ETS2LA, C.TrafficLike)             # method-only protocol: class-level check
    assert isinstance(object.__new__(ETS2LA), C.TrafficLike)


# --------------------------------------------------------------------------------------- RealClock

def test_realclock_satisfies_clock():
    _check_methods(C.Clock, RealClock)
    assert issubclass(RealClock, C.Clock)
    clk = RealClock()
    assert isinstance(clk, C.Clock)
    t0 = clk.now()
    t1 = clk.now()
    assert t1 >= t0
    clk.sleep_until(t0 - 1.0)                            # past deadline: returns immediately
    target = clk.now() + 0.005
    clk.sleep_until(target)
    assert clk.now() >= target
