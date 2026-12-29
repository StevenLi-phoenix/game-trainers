"""actions._box_m without the scan over m (OF38: near zero authority the scan ran to m_tri ~ 10^6 and stalled the
near rollout): the same m as the scan, bit for bit, the rounding allowance it is built on, and a bounded number
of corner tests at near-zero authority."""
from __future__ import annotations

import math
import time
from fractions import Fraction

import numpy as np
import pytest

from ets2bot import actions

EPS = float(np.finfo(float).eps)
U = EPS / 2.0
G11 = 11.0 * U / (1.0 - 11.0 * U)
DT = (1.0 / 64.0, 0.031, 0.062, 0.31)       # replan periods: the frame quantum, k dt for k = 1, 2, 10


def _scan_box_m(E_d, E_v, E_a, A, J, h):
    """_box_m before the change (verbatim): the scan over m = 1, ..., m_tri - 1."""
    m_tri = actions._stretch_m(E_d, E_v, E_a, A, J, h)
    for m in range(1, m_tri):
        H = m * h
        if all(actions._three_step_ok(actions._three_step(se * E_d, sv * E_v, sa * E_a, H), sa * E_a, H, A, J)
               for se in (1.0, -1.0) for sv in (1.0, -1.0) for sa in (1.0, -1.0)):
            return m
    return m_tri


def _boxes(rng, n, m_max, m_min=1):
    """(E_d, E_v, E_a, A, J, h) whose scan ends by m_max: boxes scaled to a block length of m0 dt_r, m0 up to
    m_max, with E_a up to its edge A (_stretch_m's precondition E_a <= A) and the degenerate boxes."""
    out = []
    while len(out) < n:
        h = float(rng.choice(DT))
        A = 10.0 ** rng.uniform(-12.0, 1.0)
        J = 10.0 ** rng.uniform(-12.0, 2.0)
        H0 = h * 10.0 ** rng.uniform(math.log10(m_min), math.log10(m_max))
        kind = rng.integers(0, 6)
        x = rng.uniform(0.0, 1.0, 3) * (rng.uniform(0, 1, 3) > 0.2)
        E_d, E_v = x[0] * min(J * H0 ** 3, A * H0 * H0), x[1] * min(J * H0 * H0, A * H0)
        E_a = x[2] * min(J * H0, A)
        if kind == 1:                       # the d'' edge of _stretch_m's precondition: E_a -> A
            E_a = A * (1.0 - 10.0 ** rng.uniform(-9.0, -0.5))
            E_d, E_v = E_d * 1e-3, E_v * 1e-3
        elif kind == 2:
            E_d, E_v, E_a = (0.0, 0.0, 0.0)
        elif kind == 3:                     # one component only
            k = rng.integers(0, 3)
            E_d, E_v, E_a = [(E_d, 0.0, 0.0), (0.0, E_v, 0.0), (0.0, 0.0, E_a)][k]
        try:
            m_tri = actions._stretch_m(E_d, E_v, E_a, A, J, h)
        except ValueError:
            continue
        if m_min <= m_tri <= m_max:
            out.append((E_d, E_v, E_a, A, J, h))
    return out


def _threshold_boxes(rng, n, m_max):
    """Boxes on the feasibility boundary: scaled so the binding bound (J0, J1 against J or A1 against A, _box_m's
    docstring) equals its limit at H = m0 dt_r up to k ulp, k = -3..3: the m where rounding decides the test."""
    out = []
    while len(out) < n:
        h = float(rng.choice(DT))
        m0 = int(rng.integers(1, m_max))
        H = m0 * h
        A, J = 10.0 ** rng.uniform(-12.0, 1.0), 10.0 ** rng.uniform(-12.0, 2.0)
        x = rng.uniform(0.0, 1.0, 3) * (rng.uniform(0, 1, 3) > 0.3)
        if not x.any():
            continue
        x = x * np.array([H ** 3, H * H, H])
        j0 = x[0] / H ** 3 + 2 * x[1] / H ** 2 + 11 * x[2] / (6 * H)
        j1 = 2 * x[0] / H ** 3 + 3 * x[1] / H ** 2 + 7 * x[2] / (6 * H)
        a1 = x[0] / H ** 2 + 2 * x[1] / H + 5 * x[2] / 6
        lam = min(J / max(j0, j1), A / a1)
        for k in range(-3, 4):
            E = tuple(float(y) for y in x * lam * (1.0 + k * EPS))
            if E[2] > A:
                continue
            try:
                m_tri = actions._stretch_m(*E, A, J, h)
            except (ValueError, RuntimeError):
                continue
            if m_tri <= m_max:
                out.append(E + (A, J, h))
    return out


def test_box_m_is_the_scan_bit_for_bit():
    """The bisection + band scan returns the scan's m on boxes over 12+ decades of authority, the d'' edge of
    _stretch_m, one-component and zero boxes, and boxes on the feasibility boundary within 3 ulp (where rounding decides
    the corner test); m_tri up to 600 (and a few to 20 000) so the scan itself runs."""
    rng = np.random.default_rng(20261126)
    cases = _boxes(rng, 4000, 600) + _boxes(rng, 12, 20000, 1000) + _threshold_boxes(rng, 3000, 600)
    for c in cases:
        assert actions._box_m(*c) == _scan_box_m(*c), c


def test_box_m_at_near_zero_authority_is_bounded(models, monkeypatch):
    """Near zero authority (A = a_y,valid - v^2 kappa -> 0 at the C5 edge, and synthetic A down to 1e-14) m_tri is
    10^5 to 10^9: _box_m tests at most bit_length(m_tri) certificates and a few corner tests (counted), and its m
    passes the corner test while m - 1 fails it (the scan's answer: everything below is certified out)."""
    st = models[0]
    calls = [0]
    three = actions._three_step

    def counted(*a):
        calls[0] += 1
        return three(*a)

    cases = []
    for v in (3.0, 10.0, 20.0):
        ayv = float(st.a_y_valid_at(v))
        for gap in (1e-6, 1e-9, 1e-12):
            kappa = ayv / (v * v) * (1.0 - gap)
            A = ayv - v * v * kappa
            if not A > 0.0:
                continue
            J = float(actions.j_avail(v, A, kappa, st))
            if not J > 0.0:
                continue
            cases.append((1e-6, 1e-7, 0.25 * A, A, J, 0.031))
    for A in (1e-10, 1e-12, 1e-14):
        cases.append((1e-6, 1e-7, 1e-3 * A, A, 1e-6, 0.031))
    worst = 0
    for c in cases:
        m_tri = actions._stretch_m(*c)
        calls[0] = 0
        monkeypatch.setattr(actions, "_three_step", counted)
        t0 = time.perf_counter()
        m = actions._box_m(*c)
        dt = time.perf_counter() - t0
        monkeypatch.setattr(actions, "_three_step", three)
        assert 1 <= m <= m_tri
        assert actions._box_corners_ok(*c[:5], m * c[5]) or m == m_tri
        if m > 1:
            assert not actions._box_corners_ok(*c[:5], (m - 1) * c[5])
        assert calls[0] <= 8 * 16, (c, m_tri, calls[0])        # at most 16 corner tests (8 corners each)
        assert dt < 0.05, (c, m_tri, dt)
        worst = max(worst, m_tri)
    assert worst >= 10 ** 6


def test_box_m_rounding_allowance_holds():
    """The allowance _box_m certifies with (its docstring): |computed - exact| of every jerk of _three_step <=
    _BOX_ERR_C gamma_11 M_j and of each block-end d'' of _three_step_ok <= _BOX_ERR_C gamma_11 H M_j (exact
    rationals of the same double inputs), and h**3 within 2 ulp (the pow it counts as four roundings)."""
    rng = np.random.default_rng(48)
    C = actions._BOX_ERR_C
    worst_j = worst_a = 0.0
    for _ in range(3000):
        H = float(rng.choice(DT)) * float(rng.integers(1, 10 ** int(rng.integers(1, 9))))
        e, v, a = (float(x) for x in rng.uniform(-1, 1, 3) * 10.0 ** rng.uniform(-12, 2, 3))
        js = actions._three_step(e, v, a, H)
        F = [Fraction(x) for x in (e, v, a, H)]
        fe, fv, fa, fH = F
        ex = (-fe / fH ** 3 - 2 * fv / fH ** 2 - Fraction(11, 6) * fa / fH,
              2 * fe / fH ** 3 + 3 * fv / fH ** 2 + Fraction(7, 6) * fa / fH,
              -fe / fH ** 3 - fv / fH ** 2 - fa / (3 * fH))
        Mj = abs(fe) / fH ** 3 + abs(fv) / fH ** 2 + abs(fa) / fH
        for j, x in zip(js, ex):
            worst_j = max(worst_j, float(abs(Fraction(j) - x) / (G11 * Mj)))
        a1 = a + js[0] * H
        a2 = a1 + js[1] * H
        ea1, ea2 = fa + ex[0] * fH, fa + (ex[0] + ex[1]) * fH
        worst_a = max(worst_a, float(abs(Fraction(a1) - ea1) / (G11 * Mj * fH)),
                      float(abs(Fraction(a2) - ea2) / (G11 * Mj * fH)))
        p3 = H ** 3
        assert abs(Fraction(p3) - fH ** 3) <= 2 * Fraction(math.ulp(p3))
    assert worst_j <= C and worst_a <= C, (worst_j, worst_a)
