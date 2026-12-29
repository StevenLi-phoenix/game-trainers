"""vec.py -- tiny 3-vector helpers on lists/tuples (single source of truth).

Inputs may be any 3-sequences (tuples or the lists JSON gives us); every vector result is a plain `(x, y, z)` tuple.
Unity axes: y is up, so the "horizontal" plane is x/z (`hdist`, `hdir`).  Pure Python, no game access.

Note: `length` is the magnitude (what combat.py / aim.py historically called `norm` / `_norm`); `norm` here is the
UNIT vector.  (world.norm is an unrelated item-NAME normaliser.)
"""
from __future__ import annotations

import math
from typing import Sequence, Tuple

Vec3 = Tuple[float, float, float]
Seq3 = Sequence[float]


def add(a: Seq3, b: Seq3) -> Vec3:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def sub(a: Seq3, b: Seq3) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def mul(a: Seq3, s: float) -> Vec3:
    return (a[0] * s, a[1] * s, a[2] * s)


def dot(a: Seq3, b: Seq3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def cross(a: Seq3, b: Seq3) -> Vec3:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def length(a: Seq3) -> float:
    """Euclidean magnitude |a|."""
    return math.sqrt(a[0] * a[0] + a[1] * a[1] + a[2] * a[2])


def dist(a: Seq3, b: Seq3) -> float:
    """3-D distance |a - b|."""
    return length(sub(a, b))


def hdist(a: Seq3, b: Seq3) -> float:
    """Horizontal (x, z) distance; y is ignored."""
    return math.hypot(a[0] - b[0], a[2] - b[2])


def norm(a: Seq3, eps: float = 1e-12) -> Vec3:
    """Unit vector along `a`; the zero vector (|a| < eps) maps to (0, 0, 0) instead of raising."""
    n = length(a)
    if n < eps:
        return (0.0, 0.0, 0.0)
    return (a[0] / n, a[1] / n, a[2] / n)


def hdir(frm: Seq3, to: Seq3) -> Tuple[float, float]:
    """Unit horizontal direction (x, z) from `frm` to `to` ((0, 0) if coincident, < 1e-6 m apart)."""
    dx, dz = to[0] - frm[0], to[2] - frm[2]
    n = math.hypot(dx, dz)
    return (dx / n, dz / n) if n > 1e-6 else (0.0, 0.0)


def lerp(a: Seq3, b: Seq3, t: float) -> Vec3:
    """a + (b - a) * t  (t is not clamped)."""
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t)
