"""Geometric planning helpers: forward-only Dubins paths in the SCS world frame.

World frame: (x, z) with heading fraction h (CCW, 0 = north/-z). Internally we use the math frame
X = x, Y = -z, with yaw θ = 2πh + π/2 (CCW from +X), where Dubins formulas are standard.
"""
from __future__ import annotations

import math

import numpy as np

TAU = 2.0 * math.pi


def _mod(a: float) -> float:
    return a % TAU


def to_math(x: float, z: float, h: float) -> tuple[float, float, float]:
    return x, -z, _mod(h * TAU + math.pi / 2)


def _dubins_words(alpha: float, beta: float, d: float):
    sa, sb, ca, cb = math.sin(alpha), math.sin(beta), math.cos(alpha), math.cos(beta)
    cab = math.cos(alpha - beta)
    out = []
    # LSL
    p2 = 2 + d * d - 2 * cab + 2 * d * (sa - sb)
    if p2 >= 0:
        tmp = math.atan2(cb - ca, d + sa - sb)
        out.append(("LSL", _mod(-alpha + tmp), math.sqrt(p2), _mod(beta - tmp)))
    # RSR
    p2 = 2 + d * d - 2 * cab + 2 * d * (sb - sa)
    if p2 >= 0:
        tmp = math.atan2(ca - cb, d - sa + sb)
        out.append(("RSR", _mod(alpha - tmp), math.sqrt(p2), _mod(-beta + tmp)))
    # LSR
    p2 = -2 + d * d + 2 * cab + 2 * d * (sa + sb)
    if p2 >= 0:
        p = math.sqrt(p2)
        tmp = math.atan2(-ca - cb, d + sa + sb) - math.atan2(-2.0, p)
        out.append(("LSR", _mod(-alpha + tmp), p, _mod(-_mod(beta) + tmp)))
    # RSL
    p2 = d * d - 2 + 2 * cab - 2 * d * (sa + sb)
    if p2 >= 0:
        p = math.sqrt(p2)
        tmp = math.atan2(ca + cb, d - sa - sb) - math.atan2(2.0, p)
        out.append(("RSL", _mod(alpha - tmp), p, _mod(beta - tmp)))
    # RLR
    tmp = (6.0 - d * d + 2 * cab + 2 * d * (sa - sb)) / 8.0
    if abs(tmp) <= 1:
        p = _mod(TAU - math.acos(tmp))
        t = _mod(alpha - math.atan2(ca - cb, d - sa + sb) + p / 2.0)
        out.append(("RLR", t, p, _mod(alpha - beta - t + p)))
    # LRL
    tmp = (6.0 - d * d + 2 * cab + 2 * d * (sb - sa)) / 8.0
    if abs(tmp) <= 1:
        p = _mod(TAU - math.acos(tmp))
        t = _mod(-alpha - math.atan2(ca - cb, d + sa - sb) + p / 2.0)
        out.append(("LRL", t, p, _mod(_mod(beta) - alpha - t + p)))
    return out


def _integrate(x, y, th, word, lengths, R, step):
    pts = []
    for kind, L in zip(word, lengths):
        n = max(1, int(math.ceil(L * R / step)))
        ds = L * R / n
        for _ in range(n):
            if kind == "S":
                x += ds * math.cos(th)
                y += ds * math.sin(th)
            else:
                sgn = 1.0 if kind == "L" else -1.0
                dth = sgn * ds / R
                # exact arc step
                cx, cy = x - sgn * R * math.sin(th), y + sgn * R * math.cos(th)
                th += dth
                x, y = cx + sgn * R * math.sin(th), cy - sgn * R * math.cos(th)
            pts.append((x, y, th))
    return pts


def dubins(start: tuple[float, float, float], goal: tuple[float, float, float], R: float,
           step: float = 0.5) -> tuple[str, np.ndarray]:
    """Shortest forward Dubins path between world poses (x, z, heading_fraction).
    Returns (word, (N, 2) world xz points)."""
    x0, y0, t0 = to_math(*start)
    x1, y1, t1 = to_math(*goal)
    dx, dy = x1 - x0, y1 - y0
    D = math.hypot(dx, dy)
    d = D / R
    phi = math.atan2(dy, dx)
    alpha, beta = _mod(t0 - phi), _mod(t1 - phi)
    best = None
    for word, t, p, q in _dubins_words(alpha, beta, d):
        pts = _integrate(x0, y0, t0, word, (t, p, q), R, step)
        ex, ey, eth = pts[-1]
        err = math.hypot(ex - x1, ey - y1) + R * abs(math.atan2(math.sin(eth - t1), math.cos(eth - t1)))
        if err > 0.5:
            continue  # formula branch not valid for this geometry
        L = (t + p + q) * R
        if best is None or L < best[0]:
            best = (L, word, pts)
    if best is None:
        raise ValueError("no Dubins path")
    _, word, pts = best
    arr = np.array([(px, -py) for px, py, _ in pts])
    return word, np.vstack([[start[0], start[1]], arr])


def extend_straight(path: np.ndarray, heading: float, length: float, step: float = 1.0) -> np.ndarray:
    a = heading * TAU
    f = np.array([-math.sin(a), -math.cos(a)])
    n = int(length / step)
    ext = path[-1] + np.outer(np.arange(1, n + 1) * step, f)
    return np.vstack([path, ext])


def offset_point(x: float, z: float, heading: float, forward: float = 0.0, right: float = 0.0):
    a = heading * TAU
    f = np.array([-math.sin(a), -math.cos(a)])
    r = np.array([math.cos(a), -math.sin(a)])
    p = np.array([x, z]) + forward * f + right * r
    return float(p[0]), float(p[1])
