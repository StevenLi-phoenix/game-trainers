"""P1 test plant, through the ident API (docs/architecture.md §7, last paragraph):

  * `models`: `ets2bot.ident.load_steering()` / `load_longitudinal()`: the identified models when
    data/ident/*.json exist, else ident's own provisional plant (old lateral.py tables; longitudinal map
    from physics + game defs), `provisional = True`. ident's provisional map has no 95 % band (NaN), and
    levels cannot be derived without one, so the fixture then wraps it with a SYNTHETIC band (marked);
  * `SyntheticLongitudinal`: a synthetic map with the structure of the E4 model
        A = (u_t p - (1 - u_t) e_p) / max(v, v_c) - (r0 + r2 v^2) - g sin(atan(grade)) - min(k_b u_b, b_sat)
    with synthetic coefficients and band, for the level-derivation properties;
  * `ProvisionalSteering`: the old lateral.py tables read from the module (fallback if ident is absent).
Synthetic coefficients and bands are test inputs, not bot parameters; the tests assert properties that
hold for any such map.
"""
from __future__ import annotations

import inspect
import json
import os
import types

import numpy as np
import pytest
import scipy.constants
import scipy.stats

from ets2bot import lateral

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SIM_SNAPSHOT = os.path.join(REPO, "data", "sim", "rig_snapshot.json")
IDENT_SNAPSHOT = os.path.join(REPO, "data", "ident", "rig_snapshot.json")

# P: two-sided 95 % normal quantile (§4.1 "95 % band", statistical convention).
Z95 = float(scipy.stats.norm.ppf(0.975))


class ProvisionalSteering:
    """ident.SteeringModel API over the old lateral.py tables (§7: provisional)."""
    provisional = True

    def __init__(self) -> None:
        self.v_pts = np.asarray(lateral.V_PTS, float)
        self.k_pts = np.asarray(lateral.K_PTS, float)
        self.c_pts = np.asarray(lateral.C_PTS, float)
        self.max_delta = float(lateral.MAX_DELTA)
        self.delay = float(inspect.signature(lateral.SteerActuator.__init__).parameters["delay"].default)

    def k(self, v):
        return np.interp(np.abs(v), self.v_pts, self.k_pts)

    def c(self, v):
        return np.interp(np.abs(v), self.v_pts, self.c_pts)


class SyntheticLongitudinal:
    """ident.LongitudinalModel API: accel, inputs_for, a_max, b_max, provisional, plus band95."""
    provisional = True
    g = scipy.constants.g                      # P

    def __init__(self, p=6.0, v_c=3.0, e_p=0.5, r0=0.05, r2=1e-5, k_b=12.0, b_sat=6.0, sigma=0.2,
                 sigma_slope=0.0) -> None:
        self.p, self.v_c, self.e_p, self.r0, self.r2 = p, v_c, e_p, r0, r2
        self.k_b, self.b_sat = k_b, b_sat
        self.sigma, self.sigma_slope = sigma, sigma_slope

    def accel(self, v, throttle, brake, mass, grade):
        v = np.asarray(v, float)
        ut = np.asarray(throttle, float)
        ub = np.asarray(brake, float)
        drive = (ut * self.p - (1.0 - ut) * self.e_p) / np.maximum(v, self.v_c)
        return (drive - (self.r0 + self.r2 * v * v) - self.g * np.sin(np.arctan(grade))
                - np.minimum(self.k_b * ub, self.b_sat))

    def band95(self, v, throttle, brake, mass, grade):
        """Half-width of the 95 % prediction interval (synthetic residual sigma, optionally growing with
        the brake input)."""
        ub = np.asarray(brake, float)
        return Z95 * self.sigma * (1.0 + self.sigma_slope * ub) + 0.0 * np.asarray(v, float)

    def a_max(self, v, mass_kg=None, grade=0.0):
        return self.accel(v, 1.0, 0.0, mass_kg, grade)

    def b_max(self, v, mass_kg=None, grade=0.0):
        return -self.accel(v, 0.0, 1.0, mass_kg, grade)

    def inputs_for(self, a, v, mass, grade):
        """(throttle, brake) reaching acceleration a (inverse of the linear blends)."""
        a0 = float(self.accel(v, 0.0, 0.0, mass, grade))
        if a >= a0:
            span = float(self.accel(v, 1.0, 0.0, mass, grade)) - a0
            return min(1.0, (a - a0) / span), 0.0
        return 0.0, min(1.0, (a0 - a) / self.k_b)


class ZeroAccel:
    """Longitudinal stand-in with A = 0: constant speed, for purely kinematic checks."""
    provisional = True

    def accel(self, v, throttle, brake, mass, grade):
        return np.zeros(np.broadcast_shapes(np.shape(v), np.shape(throttle), np.shape(brake), np.shape(grade)))

    def band95(self, v, throttle, brake, mass, grade):
        return np.ones(np.broadcast_shapes(np.shape(v), np.shape(throttle), np.shape(brake)))


class NoCentring(ProvisionalSteering):
    """Provisional steering with c = 0: u = 0 then holds delta exactly (steady-circle checks)."""

    def c(self, v):
        return np.zeros(np.shape(v))


# synthetic residual scale for the band added to a band-less (provisional) map: a test input
SIGMA_SYNTHETIC = 0.2


class SyntheticBand:
    """Wraps a longitudinal model whose 95 % band is unknown (NaN) with a synthetic constant band."""
    provisional = True

    def __init__(self, base, sigma: float = SIGMA_SYNTHETIC) -> None:
        self.base, self.sigma = base, sigma

    def __getattr__(self, name):
        return getattr(self.base, name)

    def accel(self, v, throttle, brake, mass_kg=None, grade=0.0):
        return self.base.accel(v, throttle, brake, mass_kg, grade)

    def band95(self, v, throttle, brake, mass_kg=None, grade=0.0):
        shape = np.broadcast_shapes(np.shape(v), np.shape(throttle), np.shape(brake), np.shape(grade))
        return np.full(shape, Z95 * self.sigma) if shape else Z95 * self.sigma


class Lagged:
    """Wraps a longitudinal model with the per-channel pure delay and first-order lag of E4 (§2.3.1 L2).
    Default values: the preliminary E4 fit quoted in §4.1 row "d_t, τ_t, d_b, τ_b" (test inputs)."""
    provisional = True

    def __init__(self, base, throttle_delay=0.1, throttle_lag=0.3, brake_delay=0.0, brake_lag=0.3) -> None:
        self.base = base
        self.throttle_delay, self.throttle_lag = throttle_delay, throttle_lag
        self.brake_delay, self.brake_lag = brake_delay, brake_lag

    def __getattr__(self, name):
        if name == "base":
            raise AttributeError(name)
        return getattr(self.base, name)

    def accel(self, v, throttle, brake, mass_kg=None, grade=0.0):
        return self.base.accel(v, throttle, brake, mass_kg, grade)

    def band95(self, v, throttle, brake, mass_kg=None, grade=0.0):
        return self.base.band95(v, throttle, brake, mass_kg, grade)


class ConstLeff(ProvisionalSteering):
    """Provisional actuator with an identified-style constant yaw gain L_eff != L and c = 0 (steady-circle
    check of the L_eff path)."""
    kinematic_provisional = False

    def __init__(self, L_eff: float) -> None:
        super().__init__()
        self.L = float(L_eff)

    def c(self, v):
        return np.zeros(np.shape(v))

    def L_eff(self, v):
        return np.full(np.shape(v), self.L) if np.ndim(v) else self.L

    def yaw_rate(self, v, delta):
        return np.asarray(v, float) * np.tan(np.asarray(delta, float)) / self.L


def _load_ident():
    try:
        from ets2bot import ident  # noqa: PLC0415
    except ImportError:
        return None
    return ident.load_steering(), ident.load_longitudinal()


@pytest.fixture(scope="session")
def models():
    """(steering, longitudinal) through the ident API; identified when available, else provisional (§7)."""
    got = _load_ident()
    if got is None:
        return ProvisionalSteering(), SyntheticLongitudinal()
    st, lo = got
    if not np.isfinite(float(lo.band95(10.0, 0.0, 0.5, None, 0.0))):
        lo = SyntheticBand(lo)
    return st, lo


@pytest.fixture(scope="session")
def steer_prov():
    return ProvisionalSteering()


def _ns(o):
    """Recursively turn decoded-JSON dicts into attribute namespaces (Telemetry-like)."""
    if isinstance(o, dict):
        return types.SimpleNamespace(**{k: _ns(v) for k, v in o.items()})
    if isinstance(o, list):
        return [_ns(v) for v in o]
    return o


@pytest.fixture(scope="session")
def sim_snapshot():
    with open(SIM_SNAPSHOT, encoding="utf-8") as f:
        return json.load(f)


@pytest.fixture(scope="session")
def ident_snapshot():
    with open(IDENT_SNAPSHOT, encoding="utf-8") as f:
        return json.load(f)


@pytest.fixture(scope="session")
def telem_raw(sim_snapshot):
    """The recorded Telemetry struct, byte-exact (ctypes), and its configs."""
    from ets2bot.shm import Telemetry  # noqa: PLC0415  (test only; the bot below the mission layer never imports shm)
    import ctypes  # noqa: PLC0415
    raw = bytes.fromhex(sim_snapshot["raw_hex"])
    assert len(raw) == ctypes.sizeof(Telemetry)
    return Telemetry.from_buffer_copy(raw), sim_snapshot["configs"]


@pytest.fixture(scope="session")
def telem_decoded(sim_snapshot):
    if "telemetry" not in sim_snapshot:            # scripts/snapshot_sim.py records raw_hex only
        pytest.skip("the snapshot has no decoded telemetry")
    return _ns(sim_snapshot["telemetry"]), sim_snapshot["configs"]


@pytest.fixture(scope="session")
def geom(telem_raw):
    from ets2bot import rig  # noqa: PLC0415
    t, cfg = telem_raw
    return rig.geometry_from_telemetry(t, cfg)


@pytest.fixture(scope="session")
def classes():
    """The test-plant classes (test modules cannot import conftest)."""
    return types.SimpleNamespace(ProvisionalSteering=ProvisionalSteering, SyntheticLongitudinal=SyntheticLongitudinal,
                                 ZeroAccel=ZeroAccel, NoCentring=NoCentring, Lagged=Lagged, ConstLeff=ConstLeff,
                                 ns=_ns, Z95=Z95)


@pytest.fixture(scope="session")
def t_loop():
    """T_loop: executor.T_LOOP (§4.1 "T_loop" (M), the median telemetry write_tick step of the E1 logs, 0.031 s),
    from which the executor and the mission runner form dt = decision_step(T_loop, t_d) and dt_r = k dt: the
    keys of the e_int tables (rd36, scripts/measure_e_int.py). The identified E3 budget "T_loop_s" is the
    same median up to its float rounding."""
    from ets2bot import executor  # noqa: PLC0415
    return float(executor.T_LOOP)


@pytest.fixture(scope="session")
def dt(models, t_loop):
    """Decision step dt = max(T_loop, t_d) from the model (§2.3.3)."""
    from ets2bot.actions import decision_step  # noqa: PLC0415
    return decision_step(t_loop, float(models[0].delay))


@pytest.fixture(scope="session")
def rig_steer(models, geom, ident_snapshot):
    """RigSteering of the recorded rig (cargo mass from the ident snapshot's job): the §2.3.1 L1 yaw gain."""
    from ets2bot import rig  # noqa: PLC0415
    return rig.RigSteering(models[0], geom, cargo_mass_kg=float(ident_snapshot["job_cargo_mass"]))


@pytest.fixture(scope="session")
def lon_lag(models):
    """The longitudinal model with the preliminary E4 delays and lags (§4.1), when it has none itself."""
    lo = models[1]
    if float(getattr(lo, "throttle_lag", 0.0) or 0.0) > 0.0 or float(getattr(lo, "brake_lag", 0.0) or 0.0) > 0.0:
        return lo
    return Lagged(lo)
