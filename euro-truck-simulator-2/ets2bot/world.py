"""World estimator (package P5): docs/architecture.md §2.5, §3.5.

`WorldEstimator.update(t, traffic, route)` turns one telemetry snapshot `t` (shm.Telemetry fields, the
same `t` the §3.1 BridgeLike methods take; attribute or dict access) and one `TrafficLike` read into a
`WorldState`:

* ego: the §3.2 state row X = (x, z, psi1, theta, delta, v, g, u_t, u_b) from P1
  `rig.state_from_telemetry` ((x, z) = rear-axle centre, rig.py DEVIATION D1; u_t, u_b per §2.3.1 L2 from
  `WorldEstimator.u_lag` (the executor's propagated command history) or, once E4 confirms it, from
  telemetry (`lag_from_telemetry`); else NaN, which `rig.step` refuses), the longitudinal acceleration and yaw rate from the
  telemetry local vectors, the geometry from P1 `rig.geometry_from_telemetry`, the combination mass, the
  grade (tan of the telemetry pitch), the indicator switch and `nav_speed_limit`;
* other vehicles: ETS2LA `traffic()` boxes (each vehicle and each of its trailers) and `parked()` boxes.
  Lane match (§2.5): the candidate lanes are those whose polygon (centre ± W/2) contains the box centre;
  the match is the argmin of the heading difference (no threshold); a box overlapping a further lane
  polygon also occupies that lane; a box on no lane polygon is matched to no lane. Lanes come from P2
  `lanegraph` (road lanes in both travel directions, every prefab branch);
* lights: ETS2LA `semaphores()` matched to the route's stop lines (§2.4.2 "by prefab instance id, with
  position as fallback"), with the state onset recorded for the C6 amber rule;
* events: the telemetry event ring, entries new since the previous update.

`World` (a `WorldState` subclass) also carries what `predict` and `rules` need and the §3.5 dataclasses
have no field for: the lane book (lane geometry and successors), the occupied lane geometry of every
object, the identified models and delay, b_n, the blinker onset time, the semaphore coverage and the
ego's route arclength. Consumers read those through `getattr` and degrade on a plain `WorldState`.

Conventions. SCS world frame, +X east, +Z south; yaw psi with forward (-sin psi, -cos psi) (§2.3.1);
`TrackedObject.heading` is this yaw in radians. Lateral offsets are + to the right of travel.
LaneRef identity (§3.4, decision): a prefab LaneRef carries `branch`, the index of its path
among the paths of the prefab with the same (entry rank, exit rank), ordered lexicographically by their
navCurve index sequence (`prefab_branch_ranks`, the §3.4 definition; the lane DP uses the same one), so
one prefab ref = one centreline. A road `LaneRef` carries `forward` (travel from the item's start node to
its end node), the direction of the lane geometry it names (`lanegraph.road_lane(uid, forward, lane)`); all
refs are built by keyword (fields after `lane` are keyword-only). Geometry is keyed internally by
`LaneGeom.key` = ("road", uid, forward, lane) / ("prefab", uid, mapdata branch index). `TrackedObject.lanes`
lists the LaneRefs of every occupied lane, primary first: the primary road lane is the heading argmin, so
its `forward` is the vehicle's direction of travel on that item; an overlapped lane keeps its own
direction (it names that lane). On a prefab curve shared by several branches there is one LaneRef per
branch (more than two when the curve is shared).

Rear detection range (OF8, §4.1 V_smin row): `World.rear_range` is the largest distance in any direction
at which ETS2LA reported a vehicle while its list was below capacity, a lower bound of the range. It starts
from the value persisted in data/ident/traffic_range.json (`load_traffic_range`, {"range_m": R}; seeded
by ident from recorded ETS2LA boxes) and is written back as a running maximum only when the caller
passes `persist_range=True`: only the mission layer knows that the `TrafficLike` is the live ETS2LA reader
(§2.1: nothing here imports ets2la_mem), and a simulated source must never raise the stored bound.

No time-module calls (§2.1): time comes from the `Clock`. Never imports `shm` or `ets2la_mem`.

Provenance of the numbers in this module (U1, §4):
  * 2*pi (`TAU`): P, rotations -> radians (SCS heading / pitch / angular velocity are in rotations);
  * ETS2LA semaphore type codes 1 (light) / 2 (gate) and list capacity 40: P, plugin interface
    (src/processing/traffic.cpp, `std::array<SemaphoreObject, 40>`, docs/ETS2LA_PLUGIN.md);
  * lane width W = lanegraph.W (§4.1 "W (lane width)", D);
  * candidate search radius = mapdata.MapData.CELL (P: one cell of the geometry service's spatial grid,
    the resolution at which items are registered);
  * the combination mass: data/ident/rig_snapshot.json `mass_total_kg` (M/D: game defs) with the cargo
    replaced by the live `job_cargo_mass` (M);
  * b_n = actions.normal_decel(v, m, grade along travel, longi, R79Limits()) (P1; = min(b_max, a_rear),
    §2.3.3; I and L); v_stand = ident.load_standstill().v_max (E5, I) for C10 "moving": the loader P4
    and the executor read (data/ident/standstill.json), also the `World` default (`standstill_v_max`);
  * rear_range: M (OF8 lower bound, measured ETS2LA box distances), persisted (§4.1 V_smin row);
  * rig geometry: P1 `rig.geometry_from_telemetry(t, cfg, dims)`, dims = `rig_dims` (§3.2: the E7 tractor
    box rear, M) when given, else its telemetry/legal bounds (tractor rear: tyre edge, lower bound, OF19).
No other numeric literal appears (0, 1, 2 as neutral elements / exact arithmetic).
"""
from __future__ import annotations

import contextlib
import dataclasses
import json
import math
import os
from dataclasses import dataclass, field
from typing import Literal

import numpy as np

from .contracts import (Clock, EgoState, LaneRef, LaneRoute, LaneSpan, R79Limits, SignalObs, StopLine,
                        TrackedObject, TrafficLike, WorldState)
from .contracts import _STATE_ROW

TAU = 2.0 * math.pi                      # P: one rotation in radians
ETS2LA_LIST_MAX = 40                     # P: plugin list capacity (std::array<..., 40>)
SEM_TYPE_LIGHT = 1                       # P: plugin semaphore type code "traffic light"
SEM_TYPE_GATE = 2                        # P: plugin semaphore type code "gate"
# P: named positions in the §3.2 state row (contracts._STATE_ROW); never unpack the row positionally
IX, IZ, IPSI, IV, IG = (_STATE_ROW.index(n) for n in ("x", "z", "psi1", "v", "g"))
IXZ = [IX, IZ]
TRAFFIC_RANGE_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "ident",
                                  "traffic_range.json")     # §4.1 V_smin row, OF8 (persisted lower bound)
_RIG_SNAPSHOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "ident",
                             "rig_snapshot.json")


def wrap(a):
    """Angle(s) wrapped to [-pi, pi)."""
    if np.ndim(a):
        return (np.asarray(a, float) + math.pi) % TAU - math.pi
    return (float(a) + math.pi) % TAU - math.pi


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


# =====================================================================================================
# Polyline geometry (shared by world, predict, rules)
# =====================================================================================================

class Polyline:
    """A lane centreline in world (x, z) with arclength `s` (offset by `s0`) and the SCS right normal.

    A unit tangent (tx, tz) has its right-hand normal (-tz, tx) (heading 0 = north (0, -1) -> right =
    east (1, 0)). Lateral offsets are + to the right of travel.
    """

    __slots__ = ("p", "d", "seg", "u", "n", "s", "length", "s0")

    def __init__(self, pts, s0: float = 0.0) -> None:
        p = np.asarray(pts, float).reshape(-1, 2)
        if len(p) > 1:
            keep = np.concatenate([[True], np.any(np.diff(p, axis=0) != 0.0, axis=1)])
            p = p[keep]
        if len(p) < 2:
            raise ValueError("a polyline needs two distinct points")
        self.p = p
        self.d = np.diff(p, axis=0)
        self.seg = np.linalg.norm(self.d, axis=1)
        self.u = self.d / self.seg[:, None]
        self.n = np.stack([-self.u[:, 1], self.u[:, 0]], axis=1)
        self.s0 = float(s0)
        self.s = self.s0 + np.concatenate([[0.0], np.cumsum(self.seg)])
        self.length = float(self.s[-1] - self.s0)

    @property
    def s_end(self) -> float:
        return float(self.s[-1])

    def project(self, q, extend: bool = True) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """Nearest-segment projection of points q (K, 2).

        Returns (s, lat, seg index, inside): `lat` + = right of travel; `inside` is False when the foot
        point lies before the first or after the last vertex. With `extend`, such points are projected
        on the straight extension of the end segment (s < s0 or s > s_end)."""
        q = np.asarray(q, float).reshape(-1, 2)
        a = self.p[:-1]
        rel = q[:, None, :] - a[None, :, :]                                   # (K, V, 2)
        u = np.einsum("kvj,vj->kv", rel, self.d) / (self.seg * self.seg)[None, :]
        uc = np.clip(u, 0.0, 1.0)
        foot = a[None, :, :] + uc[:, :, None] * self.d[None, :, :]
        dist2 = np.sum((q[:, None, :] - foot) ** 2, axis=2)
        k = np.argmin(dist2, axis=1)
        kk = np.arange(len(q))
        uk = u[kk, k]
        before = (k == 0) & (uk < 0.0)
        after = (k == len(self.seg) - 1) & (uk > 1.0)
        ue = np.where((before | after) & extend, uk, uc[kk, k])
        s = self.s[k] + ue * self.seg[k]
        lat = np.einsum("kj,kj->k", q - a[k], self.n[k])
        return s, lat, k, ~(before | after)

    def at(self, s) -> tuple[np.ndarray, np.ndarray]:
        """Point(s) and unit tangent(s) at arclength s (straight extension beyond both ends)."""
        s = np.asarray(s, float)
        flat = s.reshape(-1)
        k = np.clip(np.searchsorted(self.s, flat, side="right") - 1, 0, len(self.seg) - 1)
        pt = self.p[k] + (flat - self.s[k])[:, None] * self.u[k]
        return pt.reshape(s.shape + (2,)), self.u[k].reshape(s.shape + (2,))

    def heading_at(self, s) -> np.ndarray:
        """SCS yaw (rad) of the travel direction at s: direction (-sin psi, -cos psi) (§2.3.1)."""
        _, t = self.at(s)
        return np.arctan2(-t[..., 0], -t[..., 1])


def yaw_of(direction) -> float:
    """SCS yaw (rad) of a world (x, z) direction: forward = (-sin yaw, -cos yaw) (§2.3.1)."""
    return math.atan2(-float(direction[0]), -float(direction[1]))


def forward_of(yaw) -> np.ndarray:
    yaw = np.asarray(yaw, float)
    return np.stack([-np.sin(yaw), -np.cos(yaw)], axis=-1)


def point_in_polygon(pts: np.ndarray, poly: np.ndarray) -> np.ndarray:
    """Even-odd rule, vectorised over points (K, 2) for one polygon (M, 2)."""
    pts = np.asarray(pts, float).reshape(-1, 2)
    x, y = pts[:, 0][:, None], pts[:, 1][:, None]
    a = poly
    b = np.roll(poly, -1, axis=0)
    ya, yb = a[:, 1][None, :], b[:, 1][None, :]
    xa, xb = a[:, 0][None, :], b[:, 0][None, :]
    cond = (ya > y) != (yb > y)
    with np.errstate(divide="ignore", invalid="ignore"):
        xc = xa + (y - ya) * (xb - xa) / (yb - ya)
    hit = cond & (x < xc)
    return (np.count_nonzero(hit, axis=1) % 2) == 1


def quat_rotate(q, v) -> np.ndarray:
    """Rotate v (3,) by the unit quaternion q = (w, x, y, z): v + 2w(u×v) + 2u×(u×v) (P)."""
    w = float(q[0])
    u = np.asarray(q[1:4], float)
    v = np.asarray(v, float)
    t = 2.0 * np.cross(u, v)
    return v + w * t + np.cross(u, t)


def box_of(o) -> tuple[np.ndarray, np.ndarray, float, float, float]:
    """(corners (4, 2) FL, FR, RR, RL; centre (2,); yaw rad; length; width) of an ETS2LA box: an
    ets2la_mem Box (its `footprint()`) or a dict with the same fields (x, z, qw..qz, length, width)."""
    q = (_get(o, "qw"), _get(o, "qx"), _get(o, "qy"), _get(o, "qz"))
    f3 = quat_rotate(q, (0.0, 0.0, -1.0))                       # local -Z is forward (ETS2LA Box.forward)
    r3 = quat_rotate(q, (1.0, 0.0, 0.0))
    f = np.array([f3[0], f3[2]])
    r = np.array([r3[0], r3[2]])
    f = f / max(float(np.linalg.norm(f)), np.finfo(float).tiny)
    r = r / max(float(np.linalg.norm(r)), np.finfo(float).tiny)
    c = np.array([float(_get(o, "x")), float(_get(o, "z"))])
    hl, hw = float(_get(o, "length")) / 2.0, float(_get(o, "width")) / 2.0
    fp = getattr(o, "footprint", None)
    if callable(fp):
        corners = np.asarray(fp(), float)
    else:
        corners = np.array([c + sf * hl * f + sr * hw * r for sf, sr in ((1, -1), (1, 1), (-1, 1), (-1, -1))])
    return corners, c, yaw_of(f), 2.0 * hl, 2.0 * hw


# =====================================================================================================
# Lane geometry
# =====================================================================================================

@dataclass
class LaneGeom:
    """Geometry of one lane: centreline (travel direction), width per vertex, speed prior, class.

    `key`: unambiguous identity ("road", uid, forward, lane) / ("prefab", uid, branch index) / ("span", i).
    `curves`: prefab only, (navCurve indices, branch arclength at each curve start) for the physical lane
    under a point (branches sharing a curve are one physical lane there)."""
    ref: LaneRef
    line: Polyline
    width: np.ndarray                    # (M,) m   §4.1 "W (lane width)" (D)
    v_prior: np.ndarray | None = None    # (M,) m/s §4.1 "limit ahead" (M/D), None = unknown
    motorway: bool | None = None         # StVO §4(3) "auf Autobahnen" (D: road look lane class)
    key: tuple = ()
    forward: bool | None = None
    curves: tuple | None = None
    _poly: np.ndarray | None = field(default=None, repr=False, compare=False)
    _zr: tuple | None = field(default=None, repr=False, compare=False)

    def polygon(self) -> np.ndarray:
        """Lane polygon: centre ± width/2 (§2.3.4 "the planned lane polygon (centre ± W/2)"); cached."""
        if self._poly is not None:
            return self._poly
        p = self.line.p
        w = self._width_at_vertices()
        nv = _vertex_normals(self.line)
        left = p - nv * (w[:, None] / 2.0)
        right = p + nv * (w[:, None] / 2.0)
        self._poly = np.concatenate([right, left[::-1]], axis=0)
        return self._poly

    def z_range(self) -> tuple[float, float]:
        """(min, max) z of the lane polygon's vertices; cached."""
        if self._zr is None:
            z = self.polygon()[:, 1]
            self._zr = (float(z.min()), float(z.max()))
        return self._zr

    def _width_at_vertices(self) -> np.ndarray:
        return _per_vertex(self.width, len(self.line.p))

    def width_at(self, s) -> np.ndarray:
        return np.interp(np.asarray(s, float), self.line.s, self._width_at_vertices())

    def contains(self, q) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """(inside, s, lat) of points: inside = foot within the lane length and |lat| <= width/2."""
        s, lat, _, inside = self.line.project(q, extend=False)
        return inside & (np.abs(lat) <= self.width_at(s) / 2.0), s, lat

    def overlaps_box(self, corners: np.ndarray) -> bool:
        """The box (4 corners) meets the lane strip: its lateral interval in the lane frame meets
        [-w/2, w/2] and its longitudinal interval meets the lane's arclength range. Exact for a straight
        lane; on a curved lane the box is projected corner by corner (box small against the radius)."""
        s, lat, _, _ = self.line.project(corners, extend=True)
        sm = float(np.mean(s))
        hw = float(self.width_at(sm)) / 2.0
        return bool(lat.max() >= -hw and lat.min() <= hw and s.max() >= self.line.s[0] and s.min() <= self.line.s[-1])

    def phys_id(self, s: float) -> tuple:
        """Identity of the physical lane at arclength s (a prefab navCurve, or the road lane)."""
        if self.curves is None or self.key[:1] != ("prefab",):
            return self.key
        cur, s_cur = self.curves
        i = int(np.clip(np.searchsorted(np.asarray(s_cur), s - self.line.s0, side="right") - 1, 0, len(cur) - 1))
        return ("prefab", self.key[1], "curve", int(cur[i]))


def _per_vertex(arr, n: int) -> np.ndarray:
    a = np.asarray(arr, float).reshape(-1)
    if len(a) == n:
        return a
    if len(a) == 1:
        return np.full(n, float(a[0]))
    return np.interp(np.linspace(0.0, 1.0, n), np.linspace(0.0, 1.0, len(a)), a)


def _vertex_normals(line: Polyline) -> np.ndarray:
    n = np.vstack([line.n[:1], line.n[:-1] + line.n[1:], line.n[-1:]])
    return n / np.maximum(np.linalg.norm(n, axis=1, keepdims=True), np.finfo(float).tiny)


def lane_geom_from_span(span: LaneSpan, i: int = -1) -> LaneGeom:
    return LaneGeom(span.ref, Polyline(span.centre, span.s0), np.asarray(span.width, float),
                    np.asarray(span.v_prior, float) if span.v_prior is not None else None, None, ("span", i))


def concat_geoms(geoms: list[LaneGeom]) -> LaneGeom:
    """One path geometry through consecutive lanes (first lane's ref/key/class; widths concatenated)."""
    g0 = geoms[0]
    if len(geoms) == 1:
        return g0
    pts = [g0.line.p]
    w = [g0._width_at_vertices()]
    for g in geoms[1:]:
        pts.append(g.line.p)
        w.append(g._width_at_vertices())
    return LaneGeom(g0.ref, Polyline(np.concatenate(pts), g0.line.s0), np.concatenate(w), None, g0.motorway,
                    g0.key, g0.forward, g0.curves)


class LaneBook:
    """All lanes of the map near a point, from P2 `lanegraph` (cached per item), and their successors."""

    def __init__(self, md, lg=None) -> None:
        from .lanegraph import W as LANE_W, lane_graph
        self.md = md
        self.lg = lg if lg is not None else lane_graph(md)
        self.W = LANE_W
        self._items: dict[int, list[LaneGeom]] = {}
        self._succ: dict[tuple, list[LaneGeom]] = {}
        self._mw_prefab: dict[int, bool | None] = {}
        self._branch_rank: dict[str, dict[int, int]] = {}

    def branch_ranks(self, pf) -> dict[int, int]:
        """`prefab_branch_ranks` of a prefab, cached per token."""
        got = self._branch_rank.get(pf.token)
        if got is None:
            got = self._branch_rank[pf.token] = prefab_branch_ranks(self.lg.branches(pf))
        return got

    def lanes_of(self, ref: LaneRef) -> list[LaneGeom]:
        """Every lane geometry whose LaneRef equals `ref` exactly (`forward` and `branch` included): one
        centreline per full ref (§3.4); empty when the map has no such lane."""
        return [g for g in self.item_lanes(ref.item) if g.ref == ref]

    # ------------------------------------------------------------------ lanes
    def item_lanes(self, uid: int) -> list[LaneGeom]:
        got = self._items.get(uid)
        if got is not None:
            return got
        from .lanegraph import token_class
        md, lg = self.md, self.lg
        out: list[LaneGeom] = []
        if uid in md.roads:
            for fw in (True, False):
                toks = lg.lane_tokens(uid, fw)
                for k in range(lg.lane_count(uid, fw)):
                    pts = lg.road_lane(uid, fw, k)
                    try:
                        line = Polyline(pts)
                    except ValueError:
                        continue
                    mw = (token_class(toks[k]) == "motorway") if k < len(toks) else None
                    out.append(LaneGeom(LaneRef("road", uid, k, forward=fw), line, np.full(len(line.p), self.W), None, mw,
                                        ("road", uid, fw, k), fw))
        elif uid in md.prefabs:
            pf = md.prefabs[uid]
            mw = self.prefab_motorway(uid)
            rank = self.branch_ranks(pf)
            for br in lg.branches(pf):
                try:
                    line = Polyline(lg.branch_pts(pf, br))
                except ValueError:
                    continue
                out.append(LaneGeom(LaneRef("prefab", uid, br.lane, exit_rank=br.exit_rank,
                                            branch=rank[br.index]), line,
                                    np.full(len(line.p), self.W), None, mw, ("prefab", uid, br.index), None,
                                    (br.curves, br.s_curve)))
        self._items[uid] = out
        return out

    def near(self, x: float, z: float) -> list[LaneGeom]:
        out: list[LaneGeom] = []
        for uid in self.md.items_near(x, z, self.md.CELL):
            out.extend(self.item_lanes(uid))
        return out

    def road_motorway(self, uid: int, fw: bool | None = None) -> bool | None:
        from .lanegraph import token_class
        if uid not in self.md.roads:
            return None
        dirs = (True, False) if fw is None else (fw,)
        toks = [t for d in dirs for t in self.lg.lane_tokens(uid, d)]
        if not toks:
            return None
        return any(token_class(t) == "motorway" for t in toks)

    def prefab_motorway(self, uid: int) -> bool | None:
        """A prefab lane is a motorway lane when every road attached to the prefab is (D)."""
        if uid in self._mw_prefab:
            return self._mw_prefab[uid]
        md = self.md
        flags = []
        for nu in md.prefabs[uid].nodes:
            n = md.nodes.get(nu)
            if n is None:
                continue
            for it in (n.fwd, n.bwd):
                if it in md.roads:
                    f = self.road_motorway(it)
                    if f is not None:
                        flags.append(f)
        out = (all(flags) if flags else None)
        self._mw_prefab[uid] = out
        return out

    def motorway_of(self, ref: LaneRef) -> bool | None:
        if ref.kind == "road":
            return self.road_motorway(ref.item)
        return self.prefab_motorway(ref.item) if ref.item in self.md.prefabs else None

    # ------------------------------------------------------------------ successors
    def successors(self, g: LaneGeom) -> list[LaneGeom]:
        """Lanes a vehicle on `g` continues into at its end node (§2.4.2 rank correspondence via
        lanegraph.connect; every branch of the entry lane at a prefab)."""
        if g.key in self._succ:
            return self._succ[g.key]
        md, lg = self.md, self.lg
        out: list[LaneGeom] = []
        try:
            if g.key[0] == "road":
                _, uid, fw, k = g.key
                road = md.roads[uid]
                nu = road.b if fw else road.a
                n_lanes = lg.lane_count(uid, fw)
                from_ends = np.array([lg.road_lane_end(uid, fw, j, 1) for j in range(n_lanes)])
                out = self._enter(nu, uid, from_ends, k)
            elif g.key[0] == "prefab":
                _, uid, bi = g.key
                pf = md.prefabs[uid]
                br = lg.branches(pf)[bi]
                nu = md.prefab_node_uid(pf, br.end)
                from_ends = lg.prefab_lane_ends(pf, br.end, "out")
                out = self._enter(nu, uid, from_ends, br.exit_rank)
        except (KeyError, IndexError, ValueError):
            out = []
        self._succ[g.key] = out
        return out

    def _enter(self, nu: int, from_item: int, from_ends: np.ndarray, lane: int) -> list[LaneGeom]:
        md, lg = self.md, self.lg
        node = md.nodes.get(nu)
        if node is None:
            return []
        nxt = md.item_of(node, md._exit_dir(node, from_item))
        if nxt in md.roads:
            r2 = md.roads[nxt]
            fw2 = r2.a == nu
            n2 = lg.lane_count(nxt, fw2)
            starts = np.array([lg.road_lane_end(nxt, fw2, j, 0) for j in range(n2)]) if n2 else np.zeros((0, 2))
            k2 = lg.connect(from_ends, lane, starts)
            if k2 is None:
                return []
            return [g for g in self.item_lanes(nxt) if g.key == ("road", nxt, fw2, k2)]
        if nxt in md.prefabs:
            pf = md.prefabs[nxt]
            ni = md.prefab_node_index(pf, nu)
            if ni < 0:
                return []
            starts = lg.prefab_lane_ends(pf, ni, "in")
            rank = lg.connect(from_ends, lane, starts)
            if rank is None:
                return []
            idx = {br.index for br in lg.branches(pf, entry_idx=ni, lane=rank)}
            return [g for g in self.item_lanes(nxt) if g.key[2] in idx]
        return []

    def predecessors(self, g: LaneGeom) -> list[LaneGeom]:
        """Lanes that continue into g at its start node (the inverse of `successors`)."""
        key = ("pred",) + tuple(g.key)
        if key in self._succ:
            return self._succ[key]
        md = self.md
        out: list[LaneGeom] = []
        try:
            if g.key[0] == "road":
                _, uid, fw, _ = g.key
                road = md.roads[uid]
                nu = road.a if fw else road.b
            elif g.key[0] == "prefab":
                _, uid, bi = g.key
                pf = md.prefabs[uid]
                nu = md.prefab_node_uid(pf, self.lg.branches(pf)[bi].start)
            else:
                nu = None
            node = md.nodes.get(nu) if nu is not None else None
            if node is not None:
                prev = node.bwd if node.fwd == g.key[1] else node.fwd
                for h in (self.item_lanes(prev) if prev in md.roads or prev in md.prefabs else []):
                    if any(x.key == g.key for x in self.successors(h)):
                        out.append(h)
        except (KeyError, IndexError, ValueError):
            out = []
        self._succ[key] = out
        return out

    def paths_back(self, g: LaneGeom, dist: float) -> list[LaneGeom]:
        """g extended backwards through its predecessors over at least `dist` metres (or until the lane
        graph ends); arclength keeps g's own origin (predecessor points get s < g.line.s0)."""
        out: list[LaneGeom] = []
        stack = [([g], 0.0)]
        while stack:
            chain, run = stack.pop()
            prev = [h for h in self.predecessors(chain[0]) if h.key not in {c.key for c in chain}] if run < dist else []
            if not prev:
                if len(chain) == 1:
                    out.append(g)
                else:
                    pre = concat_geoms(chain[:-1])
                    full = concat_geoms(chain)
                    out.append(LaneGeom(g.ref, Polyline(full.line.p, g.line.s0 - pre.line.length), full.width,
                                        None, g.motorway, g.key, g.forward, g.curves))
                continue
            for h in prev:
                stack.append(([h] + chain, run + h.line.length))
        return out

    def exit_node(self, g: LaneGeom) -> int | None:
        """Exit node uid of a prefab branch lane (None for other lanes)."""
        if not g.key or g.key[0] != "prefab":
            return None
        try:
            _, uid, bi = g.key
            pf = self.md.prefabs[uid]
            return int(self.md.prefab_node_uid(pf, self.lg.branches(pf)[bi].end))
        except (KeyError, IndexError, ValueError, TypeError):
            return None

    def next_junction_exits(self, g: LaneGeom, s_from: float, max_dist: float) -> dict[int, frozenset[int]]:
        """§2.4.5 rule 2a: {prefab uid: exit node uids} of every continuation of lane g (from arclength
        s_from) through the first prefab it reaches within `max_dist` metres. A lane already inside a
        prefab gives that prefab and its own exit. Empty when no prefab is reached (lane graph end or
        beyond max_dist)."""
        out: dict[int, set[int]] = {}
        if g.key and g.key[0] == "prefab":
            e = self.exit_node(g)
            return {int(g.key[1]): frozenset({e})} if e is not None else {}
        stack = [(g, g.line.s_end - s_from, {g.key})]
        while stack:
            h, run, seen = stack.pop()
            for n in self.successors(h):
                if n.key in seen:
                    continue
                if n.key and n.key[0] == "prefab":
                    e = self.exit_node(n)
                    if e is not None:
                        out.setdefault(int(n.key[1]), set()).add(e)
                    continue
                if run + n.line.length <= max_dist:
                    stack.append((n, run + n.line.length, seen | {n.key}))
        return {k: frozenset(v) for k, v in out.items()}

    def paths(self, g: LaneGeom, s_from: float, dist: float) -> list[LaneGeom]:
        """Every continuation of lane g from arclength s_from over at least `dist` metres (or until the
        lane graph ends), each as one concatenated LaneGeom."""
        out: list[LaneGeom] = []
        stack = [([g], g.line.s_end - s_from)]
        while stack:
            chain, run = stack.pop()
            if run >= dist:
                out.append(concat_geoms(chain))
                continue
            nxt = [h for h in self.successors(chain[-1]) if h.key not in {c.key for c in chain}]
            if not nxt:
                out.append(concat_geoms(chain))
                continue
            for h in nxt:
                stack.append((chain + [h], run + h.line.length))
        return out


def prefab_branch_ranks(branches) -> dict[int, int]:
    """§3.4 `LaneRef.branch` (D): mapdata branch index -> index of the path among the paths of the prefab
    with the same (entry rank, exit rank), ordered lexicographically by their navCurve index sequence."""
    groups: dict[tuple[int, int], list] = {}
    for b in branches:
        groups.setdefault((int(b.lane), int(b.exit_rank)), []).append(b)
    out: dict[int, int] = {}
    for bs in groups.values():
        for k, b in enumerate(sorted(bs, key=lambda x: tuple(x.curves))):
            out[int(b.index)] = k
    return out


def _siblings(a: LaneRef, b: LaneRef) -> bool:
    """Parallel paths of one prefab between the same entry and exit ranks (refs differing in branch only)."""
    return (a.kind == b.kind == "prefab" and a.item == b.item and a.lane == b.lane
            and a.exit_rank == b.exit_rank)


def _bits_of(a) -> bytes:
    a = np.asarray(a, float)
    return str(a.shape).encode() + a.tobytes()


_MATCH_SLOT: list = [None]          # the last match_lanes call: (key, candidates, best, occupied)


def match_lanes(centre: np.ndarray, corners: np.ndarray, yaw: float, cands: list[LaneGeom],
                occupied: bool = True) -> tuple[LaneGeom | None, list[LaneGeom]]:
    """§2.5 lane match of one box. Returns (primary lane, every occupied lane with the primary first).

    primary = argmin over the lanes whose polygon (`LaneGeom.polygon`, centre ± W/2) contains the box
    centre (even-odd rule) of |wrap(yaw − lane yaw at the centre's foot point)| (no threshold). Among the
    containing parallel paths of that prefab with the same entry and exit ranks (siblings differing in
    `LaneRef.branch`, a toll fan), the path is resolved geometrically (§3.4): least |lateral offset| of the
    centre, then least heading difference. occupied = the primary plus every other lane whose strip the
    box overlaps. No containing lane -> (None, []). `occupied=False`: the occupied list is not computed
    ([primary]; for callers that use only the primary).

    Exact speed-ups, the result is the one of the full evaluation: a lane whose polygon's z range does not
    straddle the centre is skipped (`point_in_polygon` counts no edge there: every edge has both ends on
    one side of the centre's z, so the even-odd count is 0); the last call is memoised on its exact inputs
    (centre, corners and yaw by their bits, the candidate lane objects by identity: a LaneBook's lanes are
    built once and not modified), so repeated calls on one tick's state reuse it."""
    c = np.asarray(centre, float)
    key = (_bits_of(c), _bits_of(corners), float(yaw).hex(), bool(occupied))
    cands = list(cands)
    got = _MATCH_SLOT[0]
    if got is not None and got[0] == key and len(got[1]) == len(cands) and \
            all(a is b for a, b in zip(got[1], cands)):
        return got[2], list(got[3])
    best, occ = _match_lanes(c, corners, yaw, cands, occupied)
    _MATCH_SLOT[0] = (key, cands, best, list(occ))
    return best, occ


def _match_lanes(centre: np.ndarray, corners: np.ndarray, yaw: float, cands: list[LaneGeom],
                 occupied: bool) -> tuple[LaneGeom | None, list[LaneGeom]]:
    best, best_d = None, math.inf
    inside: list[tuple[LaneGeom, float, float]] = []
    z = float(centre[1])
    for g in cands:
        z_lo, z_hi = g.z_range()
        if z >= z_hi or z < z_lo:
            continue                                # no edge straddles z: outside (even-odd count 0)
        if not point_in_polygon(centre[None], g.polygon())[0]:
            continue
        s, lat, _, _ = g.line.project(centre[None], extend=False)
        d = abs(float(wrap(yaw - float(g.line.heading_at(s[0])))))
        inside.append((g, abs(float(lat[0])), d))
        if d < best_d:
            best, best_d = g, d
    if best is None:
        return None, []
    sib = [(lat, d, i) for i, (g, lat, d) in enumerate(inside) if g is best or _siblings(g.ref, best.ref)]
    if len(sib) > 1:
        best = inside[min(sib)[2]][0]
    occ = [best]
    if not occupied:
        return best, occ
    for g in cands:
        if g is best:
            continue
        if g.overlaps_box(corners):
            occ.append(g)
    return best, occ


class RouteGeo:
    """The route's spans as polylines in route arclength (LaneSpan.s0 + distance along the span)."""

    def __init__(self, route: LaneRoute | None) -> None:
        self.route = route
        self.spans: list[LaneSpan] = []
        self.lines: list[Polyline] = []
        if route is not None:
            for sp in route.spans:
                try:
                    self.lines.append(Polyline(sp.centre, sp.s0))
                    self.spans.append(sp)
                except ValueError:
                    continue
        # axis-aligned bounds of each centreline: every clipped foot point lies on the polyline, hence in
        # its box, so the distance to the box is a lower bound of the distance `project` compares
        self._lo = np.array([ln.p.min(axis=0) for ln in self.lines]).reshape(-1, 2)
        self._hi = np.array([ln.p.max(axis=0) for ln in self.lines]).reshape(-1, 2)

    def __bool__(self) -> bool:
        return bool(self.lines)

    _memo: dict | None = None           # the open `memo()` block's results by query bits; None outside one

    @contextlib.contextmanager
    def memo(self):
        """Within the block, `project` of a query it has already projected in the block (the same float64
        values bit for bit, the same shape) returns a copy of that result instead of projecting again. The
        spans are fixed at construction and `project` is a function of the query alone, so the copy is
        what a fresh call returns, bit for bit. A nested block uses the outer block's results; the results
        are dropped when the outermost block exits."""
        if self._memo is not None:
            yield self
            return
        self._memo = {}
        try:
            yield self
        finally:
            self._memo = None

    def project(self, q) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """(route s, lateral offset, span index) of points: the nearest span centreline (distance to the
        foot point clipped to the span; ties -> the lowest span index; a non-finite point -> NaN, NaN, -1).

        Exact pruning of the all-span loop: per point, the span whose bounding box is nearest is evaluated
        first; its distance is an upper bound of the minimum, and only spans whose box distance (a lower
        bound) does not exceed it can attain the minimum, so only those are evaluated. Each span is
        projected with the same `Polyline.project` / `at` arithmetic as before (row-wise, independent of
        the other points), so (s, lat, index) are identical to the full loop. Inside a `memo()` block a
        repeated query returns a copy of its first result."""
        memo = self._memo
        if memo is None:
            return self._project(q)
        q = np.asarray(q, float).reshape(-1, 2)
        key = q.tobytes()
        got = memo.get(key)
        if got is None:
            got = memo[key] = self._project(q)
        return got[0].copy(), got[1].copy(), got[2].copy()

    def _project(self, q) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        q = np.asarray(q, float).reshape(-1, 2)
        K, n = len(q), len(self.lines)
        best_s = np.full(K, np.nan)
        best_lat = np.full(K, np.nan)
        best_i = np.full(K, -1, int)
        ok = np.isfinite(q).all(axis=1)
        if n == 0 or not ok.any():
            return best_s, best_lat, best_i
        qi = np.nonzero(ok)[0]
        qq = q[qi]
        dx = np.maximum(np.maximum(self._lo[None, :, 0] - qq[:, None, 0], qq[:, None, 0] - self._hi[None, :, 0]), 0.0)
        dz = np.maximum(np.maximum(self._lo[None, :, 1] - qq[:, None, 1], qq[:, None, 1] - self._hi[None, :, 1]), 0.0)
        lb = np.hypot(dx, dz)                                               # (K', n) lower bounds
        D = np.full(lb.shape, np.inf)
        S = np.full(lb.shape, np.nan)
        LAT = np.full(lb.shape, np.nan)
        done = np.zeros(lb.shape, bool)

        def evaluate(i: int, rows: np.ndarray) -> None:
            ln = self.lines[i]
            sv, lat, _, _ = ln.project(qq[rows], extend=True)
            foot, _ = ln.at(np.clip(sv, ln.s[0], ln.s[-1]))
            D[rows, i] = np.linalg.norm(qq[rows] - foot, axis=1)
            S[rows, i] = sv
            LAT[rows, i] = lat
            done[rows, i] = True

        first = np.argmin(lb, axis=1)
        for i in np.unique(first):
            evaluate(int(i), np.nonzero(first == i)[0])
        ub = D.min(axis=1)
        need = (lb <= ub[:, None]) & ~done
        for i in np.nonzero(need.any(axis=0))[0]:
            evaluate(int(i), np.nonzero(need[:, i])[0])
        k = np.argmin(D, axis=1)                                            # first minimum = lowest index
        r = np.arange(len(qq))
        hit = D[r, k] < np.inf
        best_s[qi[hit]] = S[r, k][hit]
        best_lat[qi[hit]] = LAT[r, k][hit]
        best_i[qi[hit]] = k[hit]
        return best_s, best_lat, best_i

    def project_all(self, q) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Reference: the unpruned loop over every span (the definition `project` reproduces exactly)."""
        q = np.asarray(q, float).reshape(-1, 2)
        best_d = np.full(len(q), np.inf)
        best_s = np.full(len(q), np.nan)
        best_lat = np.full(len(q), np.nan)
        best_i = np.full(len(q), -1, int)
        for i, ln in enumerate(self.lines):
            s, lat, _, _ = ln.project(q, extend=True)
            foot, _ = ln.at(np.clip(s, ln.s[0], ln.s[-1]))
            d = np.linalg.norm(q - foot, axis=1)
            better = d < best_d
            best_d = np.where(better, d, best_d)
            best_s = np.where(better, s, best_s)
            best_lat = np.where(better, lat, best_lat)
            best_i = np.where(better, i, best_i)
        return best_s, best_lat, best_i

    def span_at_s(self, s: float) -> int:
        """Index of the span covering route arclength s (the last one starting at or before s)."""
        best = -1
        for i, ln in enumerate(self.lines):
            if ln.s[0] <= s <= ln.s[-1]:
                best = i
        if best >= 0:
            return best
        starts = np.array([ln.s[0] for ln in self.lines])
        if not len(starts):
            return -1
        k = int(np.searchsorted(starts, s, side="right")) - 1
        return max(k, 0)

    def width_at(self, s) -> np.ndarray:
        s = np.atleast_1d(np.asarray(s, float))
        out = np.empty(len(s))
        for j, sj in enumerate(s):
            i = self.span_at_s(float(sj))
            ln = self.lines[i]
            out[j] = np.interp(sj, ln.s, _per_vertex(self.spans[i].width, len(ln.s)))
        return out

    def point_at(self, s) -> np.ndarray:
        """Route centreline point(s) at route arclength s (the covering span; straight extension)."""
        s = np.atleast_1d(np.asarray(s, float))
        out = np.empty((len(s), 2))
        idx = np.array([self.span_at_s(float(x)) for x in s])
        for i in np.unique(idx):
            sel = idx == i
            out[sel], _ = self.lines[int(i)].at(s[sel])
        return out

    def v_prior_at(self, s: float) -> float:
        i = self.span_at_s(float(s))
        if i < 0 or self.spans[i].v_prior is None:
            return math.inf
        ln = self.lines[i]
        v = float(np.interp(s, ln.s, _per_vertex(self.spans[i].v_prior, len(ln.s))))
        return v if (math.isfinite(v) and v > 0.0) else math.inf

    def heading_at(self, s: float) -> float:
        i = self.span_at_s(float(s))
        return float(self.lines[i].heading_at(s))

    def item_end(self, i: int) -> float:
        """Route s at which the map item of span i ends (consecutive spans of the same item merged)."""
        item = (self.spans[i].ref.kind, self.spans[i].ref.item)
        end = self.lines[i].s_end
        for j in range(i + 1, len(self.spans)):
            if (self.spans[j].ref.kind, self.spans[j].ref.item) != item:
                break
            end = max(end, self.lines[j].s_end)
        return end


def standstill_v_max() -> float:
    """E5 measured standstill threshold (m/s): `ident.load_standstill().v_max`, the value P4 and the
    executor use (§2.3.3, §5 E5, I); the `World.v_stand` default, so a World built without the estimator
    agrees with them too."""
    from . import ident
    return float(ident.load_standstill().v_max)


# =====================================================================================================
# WorldState extensions (private; carry estimator context through the fixed §3.5 signatures)
# =====================================================================================================

@dataclass
class SignalTrack(SignalObs):
    """SignalObs plus the match provenance and what the C6 amber rule needs ("at amber onset")."""
    kind: Literal["light", "gate"] = "light"
    match: Literal["model", "ambiguous", "nogroup", "id", "conflict", "none"] = "none"   # match_light_model; "conflict":
    #                                       lights of its group disagree this tick (none of them governs)
    t_onset: float | None = None          # clock time the current state started (first seen if not seen)
    onset_seen: bool = False              # True: the transition into the state was observed
    onset_gap: float | None = None        # stop-line s - ego front s at the onset (m)
    onset_v: float | None = None          # ego speed at the onset (m/s)
    stops: tuple = ()                     # every route stop line this light governs (its model's own lines);
    #                                       `stop` is the latest of them, None when the light governs none


@dataclass
class World(WorldState):
    """WorldState plus estimator context (see the module docstring)."""
    md: object = None
    book: LaneBook | None = None
    object_geoms: list = field(default_factory=list)  # per object: occupied LaneGeoms (primary first)
    route_geo: RouteGeo | None = None
    longi: object = None                             # ident.LongitudinalModel (E4)
    steer: object = None                             # ident.SteeringModel (E1, E2)
    t_delay: float | None = None                     # identified input delay t_d (§4.1 "k(v), c(v), t_d")
    delta_max: float | None = None                   # identified δ_max (E2)
    b_n: float | None = None                         # §2.3.3 normal deceleration at the current (v, m, grade)
    blinker_since: float | None = None               # clock time the current blinker side came on
    signal_cover: float = 0.0                        # farthest semaphore reported while the list was below
    #   capacity (m, running maximum). Not proven complete within it (OF36, rd34): rules closes an unreported
    #   mapped signal at every distance and uses this only as evidence (UnobservedSignal.within_cover)
    ego_s: tuple[float, float, float] | None = None  # route s of (reference, front, rear) of the ego
    provisional: tuple[str, ...] = ()                # names of provisional inputs (§7)
    v_stand: float = field(default_factory=lambda: standstill_v_max())   # E5 measured standstill threshold
    #                                                  (C10 "moving"), the loader P4 and the executor read
    rear_range: float = 0.0                          # ETS2LA detection range lower bound, any direction (OF8; C3b)
    object_signals: list | None = None               # per object: indicator "left"/"right"/"off"/None
    #   (C10 rule 2a). ETS2LA reports no indicator state of other vehicles, so this stays None (unknown).
    t_read: float = math.nan                         # clock time of this update's reads: the light states'
    #   observation time (rules); ego.t <= t_read is the telemetry frame's own time (WorldEstimator)
    ego_t_source: str = "read"                       # what ego.t is: "write_tick_ms" (the frame's stamp) or
    #   "read" (the read time: no tick source or no frame stamp)
    #   (WorldState.released, rd39: indices into route.stops released on this LaneRoute; WorldState.feed_range,
    #   rd39: R̂ about the rear axle, the estimator's `feed_range`, None: not measured)
    signal_list_full: bool = False                   # this tick's semaphore list at its capacity (40): D_g unusable
    b_max: float | None = None                       # identified full braking at the measured state (release (b))
    feed_reports: tuple = ()                         # this tick's uncensored first reports: (id, (x, z), d_sem m)
    line_latch: dict = field(default_factory=dict)   # rd39: line_key -> (d_on, v_on) of the closed interval in force


# =====================================================================================================
# Estimator
# =====================================================================================================

def telemetry_events(t, last_seq: int | None) -> tuple[list[tuple[str, dict[str, str]]], int | None]:
    """New entries of the telemetry event ring since `last_seq` (same rule as shm.Bridge.new_events;
    the ring size is the struct's own array length, P). The first call only records the sequence."""
    seq = _get(t, "event_seq")
    ring = _get(t, "events")
    if seq is None or ring is None:
        return [], last_seq
    seq = int(seq)
    if last_seq is None:
        return [], seq
    n = len(ring)
    out = []
    for k in range(max(last_seq, seq - n), seq):
        e = ring[k % n]
        data = _text(_get(e, "data"))
        kv = {}
        for part in data.split(";"):
            if "=" in part:
                a, b = part.split("=", 1)
                kv[a] = b
        out.append((_text(_get(e, "id")), kv))
    return out, seq


def telemetry_configs(t) -> dict[str, dict[str, str]]:
    """Bridge.configs() from the telemetry fields (id -> key/value dict), without importing shm."""
    cs = _get(t, "configs")
    if cs is None:
        return {}
    if isinstance(cs, dict):
        return cs
    n = int(_get(t, "config_count", len(cs)) or 0)
    out = {}
    for c in list(cs)[:n]:
        kv = {}
        for part in _text(_get(c, "data")).split(";"):
            if "=" in part:
                a, b = part.split("=", 1)
                kv[a] = b
        out[_text(_get(c, "id"))] = kv
    return out


def _rig_mass(t, snapshot: dict | None) -> float:
    """Combination mass: the identified rig's total (game defs, M/D) with the cargo replaced by the live
    job_cargo_mass (M). NaN without the rig snapshot (open fact: kerb/tare are not in telemetry)."""
    if not snapshot or snapshot.get("mass_total_kg") is None:
        return math.nan
    cargo_ref = float(snapshot.get("job_cargo_mass") or 0.0)
    cargo_now = float(_get(t, "job_cargo_mass", 0.0) or 0.0)
    return float(snapshot["mass_total_kg"]) - cargo_ref + cargo_now


TRACTOR_REAR_OPEN = ("no E7 tractor box: tractor rear = rear tyre edge lower bound, front = legal, mirror "
                     "half width = w/2 (§2.3.2 R1, OF19, OF30)")


def rig_dims_of(rig_dims) -> dict | None:
    """The `dims` of `rig.geometry_from_telemetry` (§3.2) from the runner's `ctx.rig_dims`: a mapping is
    passed through (keys as rig.geometry_from_telemetry allows); an E7 `contracts.TractorBox` gives the
    §3.2 mapping {"tractor_front": box.front, "tractor_rear": box.rear, "tractor_w": 2·box.half_width_body,
    "mirror_half": box.half_width, "mirror_rear": box.mirror_rear, "mirror_front": box.mirror_front} (body
    outline for C1 and e_max; outer outline for C2, the tractor widened to mirror_half over the mirrors'
    fore-aft extent [mirror_rear, mirror_front] ahead of the rear axle, §2.3.2 rd11/rd15; None there: the
    box has no mirror piece)."""
    if rig_dims is None:
        return None
    if hasattr(rig_dims, "items"):
        return dict(rig_dims)
    if hasattr(rig_dims, "rear"):
        out = {"tractor_front": float(rig_dims.front), "tractor_rear": float(rig_dims.rear),
               "tractor_w": 2.0 * float(rig_dims.half_width_body),        # body width = 2 half widths (P)
               "mirror_half": float(rig_dims.half_width),
               "source": f"E7 tractor box ({getattr(rig_dims, 'source', '?')})"}
        for k in ("mirror_rear", "mirror_front"):                          # rd15 mirror fore-aft extent
            if hasattr(rig_dims, k):
                val = getattr(rig_dims, k)
                out[k] = None if val is None else float(val)
        return out
    raise TypeError(f"rig_dims must be a dims mapping or a TractorBox, got {type(rig_dims).__name__}")


def load_traffic_range(path: str | None = TRAFFIC_RANGE_FILE) -> float:
    """Persisted OF8 lower bound of the ETS2LA detection range (m); 0 when absent or unreadable."""
    if path is None:
        return 0.0
    try:
        with open(path, encoding="utf-8") as f:
            r = float(json.load(f).get("range_m", 0.0))
    except (OSError, ValueError, TypeError, AttributeError):
        return 0.0
    return r if (math.isfinite(r) and r > 0.0) else 0.0


def save_traffic_range(path: str, range_m: float) -> float:
    """Write the running maximum (the larger of `range_m` and the stored value) atomically; returns it."""
    r = max(float(range_m), load_traffic_range(path))
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"range_m": r,
                   "definition": "largest distance in any direction (ego reference point to box centre) at "
                                 "which ETS2LA reported a vehicle while its list was below capacity; a lower "
                                 "bound of the detection range (architecture.md OF8, V_smin row)"}, f, indent=1)
    os.replace(tmp, path)
    return r


_SEM_REC: dict = {}       # prefab description token -> semaphore model (x, y, rotation) in prefab space, by index
_LIGHT_LINE: dict = {}    # id(md) -> (md, {(prefab uid, semaphore id, pos): d_light or None})
_LIGHT_MODELS: dict = {}  # id(md) -> (md, {cell: [LightModel, ...]}, {prefab uid: (LightModel, ...)})
_U32 = 2.0 ** -24         # float32 unit round-off (half the spacing at 1.0)
_MODEL_CELL = 64.0        # bucket size of the model index (m): a lookup grid only, never a match distance
# The heading of a light model on both sides of the match: two float32 quaternion products in the game's
# placement chain (prefab rotation, then model rotation; 4u per component each), the stored components (u/2
# each), the norm over 4 components (at most 2x the largest) and the rotation angle of a quaternion (2x).
_HEADING_TOL = 2.0 * 2.0 * (2 * 4.0 + 0.5) * _U32


def _semaphore_models(token: str) -> tuple:
    """Prefab-space (x, y, rotation) of every semaphore model of a prefab description, by index (the
    description's semaphore list; rotation = the heading of the model's local -Z in the map plane, the
    export's convention). Read once per process from the map export (europe-prefabDescriptions.json, D)."""
    if not _SEM_REC:
        from .mapdata import DATA_DIR
        with open(os.path.join(DATA_DIR, "europe-prefabDescriptions.json"), encoding="utf-8") as f:
            for d in json.load(f):
                sems = d.get("semaphores") or []
                if sems:
                    _SEM_REC[d["token"]] = tuple((float(s["x"]), float(s["y"]), float(s.get("rotation", 0.0)))
                                                 for s in sems)
        _SEM_REC.setdefault("", ())           # marks the export read (also when it has no semaphores)
    return _SEM_REC.get(token, ())


_PPD_IDS: dict | None = None   # prefab description token -> the .ppd semaphore records' own ids, by index


def _ppd_semaphore_ids() -> dict:
    """{token: (id of record 0, 1, ...)} from data/map/ppd_semaphore_ids.json (P7: the game's
    .ppd semaphore record `id`, which the map export drops; same parser run, record for record the export's
    order). A token whose list is not as long as the description's semaphore list is left out. Missing
    file: {} (every light unmatched, never the description index)."""
    global _PPD_IDS
    if _PPD_IDS is None:
        from .mapdata import DATA_DIR
        out: dict = {}
        try:
            with open(os.path.join(DATA_DIR, "ppd_semaphore_ids.json"), encoding="utf-8") as f:
                raw = json.load(f).get("ids") or {}
        except FileNotFoundError:
            raw = {}
        for tok, ids in raw.items():
            if len(ids) == len(_semaphore_models(tok)):
                out[tok] = tuple(int(v) for v in ids)
        _PPD_IDS = out
    return _PPD_IDS


def light_group(md, pf, index: int) -> int | None:
    """The signal group, i.e. the navCurve `semaphoreId` a StopLine carries, that semaphore model `index` of
    placed prefab `pf` shows: the .ppd record's own `id` (a navCurve's semaphoreId names it, P7:
    of 4,309 signalised curves the id puts a model of the group nearer the curve start on 2,964, the index
    on 208; only 70 of 781 prefabs have id = index throughout). None when the record's id is not known.
    Every semaphore-id <-> light mapping goes through here (matcher, d_light)."""
    ids = _ppd_semaphore_ids().get(pf.token)
    if ids is None or not 0 <= int(index) < len(ids):
        return None
    return ids[int(index)]


@dataclass(frozen=True, slots=True)
class LightModel:
    """One semaphore model of a placed prefab, in the map plane (prefab_xform, the transform every stop line
    and lane of the stack uses)."""
    prefab_uid: int
    index: int                  # position in the description's semaphore list
    x: float
    y: float                    # game z
    heading: float              # rad: direction of the model's local -Z (export `rotation` + prefab turn)
    arm: float                  # |model - prefab origin node| in prefab space (m), the rotation's lever arm
    node_rel: float             # the origin node's largest sector-relative coordinate magnitude (m)


def _f32_half_spacing(v: float) -> float:
    """Half the float32 spacing at |v|: the round-off of a float32 holding v."""
    return float(np.spacing(np.float32(abs(v)))) / 2.0


def _sector_rel(v: float) -> float:
    from .ets2la_mem import SECTOR_SIZE
    return v - SECTOR_SIZE * math.floor(v / SECTOR_SIZE)


def _light_model_index(md):
    """({cell: [LightModel]}, {prefab uid: models}) of every semaphore model of every placed prefab whose
    description has semaphores (built once per map)."""
    ent = _LIGHT_MODELS.get(id(md))
    if ent is not None and ent[0] is md:
        return ent[1], ent[2]
    grid: dict = {}
    by_pf: dict = {}
    for uid, pf in md.prefabs.items():
        desc = md.descs.get(pf.token)
        sems = _semaphore_models(pf.token) if desc is not None else ()
        if not sems or pf.origin >= len(desc.nodes) or not pf.nodes or pf.nodes[0] not in md.nodes:
            continue
        ox, oy, orot = desc.nodes[pf.origin]
        on = md.nodes[pf.nodes[0]]
        theta = on.r - orot
        P = md.prefab_xform(pf)(np.array([(x, y) for x, y, _ in sems], float))
        nrel = max(abs(_sector_rel(on.x)), abs(_sector_rel(on.y)))
        ms = tuple(LightModel(int(uid), k, float(P[k, 0]), float(P[k, 1]),
                              math.remainder(sems[k][2] + theta, 2.0 * math.pi),
                              float(math.hypot(sems[k][0] - ox, sems[k][1] - oy)), nrel)
                   for k in range(len(sems)))
        by_pf[int(uid)] = ms
        for m in ms:
            grid.setdefault((math.floor(m.x / _MODEL_CELL), math.floor(m.y / _MODEL_CELL)), []).append(m)
    _LIGHT_MODELS[id(md)] = (md, grid, by_pf)
    return grid, by_pf


def prefab_light_models(md, pf_uid: int) -> tuple:
    """The LightModels of placed prefab `pf_uid` (by description index), () when it has none."""
    return _light_model_index(md)[1].get(int(pf_uid), ())


def model_position_tolerance(m: LightModel, rel: tuple[float, float]) -> float:
    """The largest horizontal distance between a reported model origin and the map's placement of the same
    model that float32 round-off allows (derived, D): the reported sector-relative coordinates are float32
    (half their spacing per axis), so is the game's copy of the origin node (half its spacing per axis), and
    the game rotates the model's prefab-space arm in float32 (the prefab rotation from two quaternions, 4u +
    3u per entry, the matrix-vector product 2u, the arm's difference u: 10u per component, over two
    components). Our side is float64 from the export's float32 values: negligible."""
    r = math.hypot(_f32_half_spacing(rel[0]), _f32_half_spacing(rel[1]))
    n = math.sqrt(2.0) * _f32_half_spacing(m.node_rel)
    return r + n + 10.0 * math.sqrt(2.0) * _U32 * m.arm


def quat_heading(q) -> float | None:
    """Heading (rad, map plane) of a reported light's local -Z: the horizontal part of q (0, 0, -1) q*, q =
    (w, x, y, z) object-local to world (ets2la_mem); None without a usable quaternion."""
    try:
        w, x, y, z = (float(v) for v in q)
    except (TypeError, ValueError):
        return None
    n2 = w * w + x * x + y * y + z * z
    if not (n2 > 0.0 and math.isfinite(n2)):
        return None
    fx = -2.0 * (x * z + w * y) / n2
    fz = -(1.0 - 2.0 * (x * x + y * y) / n2)
    if fx == 0.0 and fz == 0.0:
        return None
    return math.atan2(fz, fx)


def match_light_model(md, pos, rel=None, quat=None, reported_id: int = 0):
    """(how, prefab uid, group, ((prefab uid, model index), ...)) for a reported light at world `pos` (x, z).

    The light is the semaphore model whose map placement equals the reported model origin: within the
    float32 round-off of both (`model_position_tolerance`), and, when the light reports its rotation, with
    the same heading within the float32 round-off of the placement quaternions (`_HEADING_TOL`). The lines
    it governs are its group's (`light_group`).
      "model": the equal models all show one group of one prefab (coincident copies on one pole).
      "ambiguous": equal models show more than one group; nothing tells which one reported.
      "nogroup": the equal models' group ids are not known (`light_group` None).
      "id": a reported id > 0 differs from the matched group (OF3: what the plugin's id names is open).
      "none": no model is there (a traffic-list light, or a model the map does not place).
    Lights are never matched by the nearest stop line (a light can stand 3.5 m from another group's line),
    and the reported id never selects a model (the traffic list's lights carry 0 too)."""
    if md is None or pos is None:
        return "none", None, None, ()
    x, y = float(pos[0]), float(pos[1])
    if not (math.isfinite(x) and math.isfinite(y)):
        return "none", None, None, ()
    if rel is None or rel[0] is None or rel[1] is None:
        rel = (_sector_rel(x), _sector_rel(y))
    rel = (float(rel[0]), float(rel[1]))
    h = quat_heading(quat) if quat is not None else None
    grid, _ = _light_model_index(md)
    cx, cy = math.floor(x / _MODEL_CELL), math.floor(y / _MODEL_CELL)
    hit = []
    for i in (-1, 0, 1):
        for j in (-1, 0, 1):
            for m in grid.get((cx + i, cy + j), ()):
                if math.hypot(m.x - x, m.y - y) > model_position_tolerance(m, rel):
                    continue
                if h is not None and abs(math.remainder(m.heading - h, 2.0 * math.pi)) > _HEADING_TOL:
                    continue
                hit.append(m)
    if not hit:
        return "none", None, None, ()
    groups = {(m.prefab_uid, light_group(md, md.prefabs[m.prefab_uid], m.index)) for m in hit}
    ks = tuple(sorted((m.prefab_uid, m.index) for m in hit))
    if all(g is None for _, g in groups):
        return "nogroup", None, None, ks
    if len(groups) != 1:
        return "ambiguous", None, None, ks
    (uid, g), = groups
    if int(reported_id) > 0 and int(reported_id) != g:
        return "id", uid, g, ks
    return "model", uid, g, ks


def light_line_distance(md, stop: StopLine) -> float | None:
    """d_light(L) (rd39, section 2.4.2): the largest horizontal distance from a light mapped to stop line L
    (a model of L's prefab instance showing L's group, `light_group`) to L's stop point, from the map data
    (D). None when the prefab or a model of that group is not in the map."""
    ent = _LIGHT_LINE.get(id(md))
    if ent is None or ent[0] is not md:
        ent = _LIGHT_LINE[id(md)] = (md, {})
    key = (int(stop.prefab_uid), int(stop.semaphore_id), tuple(stop.pos))
    if key in ent[1]:
        return ent[1][key]
    out = None
    pf = md.prefabs.get(int(stop.prefab_uid)) if md is not None else None
    if pf is not None and pf.token in md.descs:
        sid = int(stop.semaphore_id)
        ds = [math.hypot(m.x - float(stop.pos[0]), m.y - float(stop.pos[1]))
              for m in prefab_light_models(md, int(stop.prefab_uid)) if light_group(md, pf, m.index) == sid]
        out = float(max(ds)) if ds else None
    ent[1][key] = out
    return out


def _quat_of(sm):
    """A reported light's rotation (w, x, y, z), None when the record has none."""
    q = tuple(_get(sm, k) for k in ("qw", "qx", "qy", "qz"))
    if all(v is not None for v in q):
        return q
    q = _get(sm, "q")
    return tuple(q) if q is not None else None


def _feed_range_of(traffic) -> float | None:
    """The traffic source's stated gathering radius R̂ (`feed_range`, an attribute or a zero-argument
    callable; the sim states its scenario range there), else None."""
    f = getattr(traffic, "feed_range", None) if traffic is not None else None
    if callable(f):
        f = f()
    try:
        return None if f is None else float(f)
    except (TypeError, ValueError):
        return None


def line_key(stop: StopLine) -> tuple:
    """A stop line's identity across LaneRoutes (its route s is per route): prefab, semaphore id, point."""
    return (int(stop.prefab_uid), int(stop.semaphore_id), tuple(float(x) for x in stop.pos))


def bridge_tick_ms(bridge):
    """The clock that stamps the telemetry's `write_tick_ms`, as a zero-argument callable returning ms, or
    None when the bridge exposes none: `bridge.tick_ms` when the bridge has it, else the simulated world's
    (`sim.SimBridge.world.tick_ms`, the GetTickCount64 equivalent on the simulated timeline). The live
    plugin stamps `write_tick_ms` with GetTickCount64() at each frame end (plugin/src/bridge.cpp
    `publish`), which is `shm.tick_ms`; this module never imports shm (§2.1), so the live bridge provides
    it as `Bridge.tick_ms` or the caller passes `shm.tick_ms` itself."""
    f = getattr(bridge, "tick_ms", None)
    if callable(f):
        return f
    f = getattr(getattr(bridge, "world", None), "tick_ms", None)
    return f if callable(f) else None


class WorldEstimator:
    """§3.5 WorldEstimator. `models` = (ident.LongitudinalModel, ident.SteeringModel) or None.

    Measurement time. `EgoState.t` is the time the telemetry frame describes, on `clock` (`frame_time`):
    the frame's SCS render time (µs) carried to the clock by the lower envelope of (read − render time);
    else its `write_tick_ms` (the plugin's frame-end stamp, whole ms) carried to the clock by the age the
    frame's own tick source reads now, t = now - (tick_ms() - write_tick_ms) / 1000, with `now` and
    `tick_ms()` read together (`tick_ms`: the bridge's tick source, `bridge_tick_ms`). The published frame
    is the plant's last frame, up to one frame period older than the read; stamping it with the read time
    puts the root v·age behind the true trajectory. With neither, the read time stands (`World.ego_t_source`
    says which). The ETS2LA objects and lights carry no frame time:
    objects share the ego's time (the forecast origin), the lights keep the read time `World.t_read`
    (their `time_remaining` is counted from it).

    Stop lines (rd39, §2.4.2 C6). The estimator keeps, per LaneRoute, the released lines
    (`World.released`, indices into route.stops) and, per line, the latch (d_on, v_on) of the closed interval
    in force: the front's gap to the line and the speed at the first tick that interval covered the
    observation time (its observed onset, or the light's first report if first reported in it). A line is
    released at the first tick the measured front (largest route s of the body outline) is at or past it and
    (a) none of its intervals (`rules.stop_line_intervals`, the ones `rules_for` derives) covers the
    observation time, or (b) the crossing was forced (`rules.crossing_forced` on the latch). Released lines
    stay released for the rest of the route; a new LaneRoute starts afresh, except that a line released on
    the previous route that the front is still at or past keeps its release (the same physical line,
    `line_key`; the DP re-run while the rig straddles a line must not call a lawful crossing back).
    R̂ (`feed_range`, about the rear axle): the caller's value (the sim: the scenario's stated range; live:
    the persisted least first report), else the traffic source's `feed_range` attribute when it has one;
    with `learn_feed_range` (live) every uncensored first report (a light never reported before this session,
    the previous and this tick's lists below capacity, not the session's first read) closer than R̂ lowers it
    (`World.feed_reports` lists them for the log and the persisted record).

    Keywords (additions to §3.5): `range_file` (persisted detection range, None = start at 0),
    `persist_range` (write new maxima back; the live caller only, see the module docstring), `tick_ms`
    (above; also settable as the attribute `tick_ms`), `feed_range`, `learn_feed_range` (above), `rig_dims`
    (the measured rig `dims` of `rig.geometry_from_telemetry`, §3.2: the runner's `ctx.rig_dims`, e.g.
    {"tractor_rear": E7 box.rear, "source": ...}, or an E7 `contracts.TractorBox`; also settable as the
    attribute `rig_dims`). Without a tractor_rear the geometry keeps the rear-tyre-edge lower bound
    (§2.3.2 R1) and `World.provisional` names it (OF19)."""

    def __init__(self, md, models, clock: Clock, *, range_file: str | None = TRAFFIC_RANGE_FILE,
                 persist_range: bool = False, rig_dims=None, tick_ms=None, feed_range: float | None = None,
                 learn_feed_range: bool = False) -> None:
        self.md = md
        self.clock = clock
        self.tick_ms = tick_ms              # the source of write_tick_ms (bridge_tick_ms), None = read time
        self._env: dict | None = None       # render-time envelope (frame_time): least offset, last u
        # rd39 stop-line memory and the feed's reach R̂
        self.feed_range = None if feed_range is None else float(feed_range)
        self.learn_feed_range = bool(learn_feed_range)
        self._rel_route: LaneRoute | None = None
        self._released: set[tuple] = set()      # line_key of the lines released on self._rel_route
        self._latch: dict[tuple, tuple[float, float]] = {}
        self._sem_seen: set[tuple] = set()      # every light key reported this session
        self._sem_prev: bool | None = None      # previous read: None = none yet, else its list was below capacity
        self._list_full = False
        self._feed_reports: list = []
        lon, st = (models if models is not None else (None, None))
        self.longi, self.steer = lon, st
        self.book = LaneBook(md) if md is not None else None
        if md is not None and hasattr(md, "prefabs") and hasattr(md, "descs"):
            _light_model_index(md)          # the light-model index (match_light_model, d_light): built here,
            #                                 once per map (4 s on the Europe map), not on a driving tick
        self._geom = None
        self._geom_key = None
        self._ev_seq: int | None = None
        self._blink = "off"
        self._blink_since: float | None = None
        self._sig: dict[tuple, SignalTrack] = {}
        self._cover = 0.0
        self._geo: RouteGeo | None = None   # the last route's RouteGeo (`_route_geo`: rebuilt when the route changes)
        self._geo_spans: tuple = ()
        # OF8 (until E6): the largest distance in any direction at which ETS2LA reported a vehicle while its
        # list was below capacity, a measured lower bound of the detection range (C3b S_rear), persisted
        self.range_file = range_file
        self.persist_range = bool(persist_range) and range_file is not None
        self._rear_range = load_traffic_range(range_file)
        self._frame_vehicles: list = []
        try:
            with open(_RIG_SNAPSHOT, encoding="utf-8") as f:
                self._snap = json.load(f)
        except (OSError, ValueError):
            self._snap = None
        self.cfg: dict | None = None        # Bridge.configs() override (else parsed from telemetry)
        self.rig_dims = rig_dims            # §3.2 geometry dims (E7 tractor box), None = legal/telemetry bounds
        # §2.3.1 L2 lag-state initial values: set by the caller each tick (rig.lag_from_history) or switched
        # to telemetry effective_throttle / effective_brake after E4 confirms they are the lagged inputs
        self.u_lag: tuple[float, float] | None = None
        self.lag_from_telemetry = False
        # C10 "moving vehicle": the measured standstill threshold (E5), read exactly as P4 and the executor
        # read it (`ident.load_standstill().v_max`, data/ident/standstill.json), so every package agrees;
        # no fallback value of its own (an unreadable file raises, as in the executor)
        from . import ident
        self.standstill = ident.load_standstill()
        self.v_stand = float(self.standstill.v_max)

    # ------------------------------------------------------------------ ego
    def _geometry(self, t):
        from . import rig
        tr = _get(t, "trailer")
        tr0 = None
        try:
            tr0 = tr[0] if tr is not None else None
        except (IndexError, KeyError, TypeError):
            tr0 = None
        dims = rig_dims_of(self.rig_dims)
        key = (_text(_get(t, "truck_id")), int(_get(tr0, "connected", 0) or 0) if tr0 is not None else 0,
               _text(_get(tr0, "id")) if tr0 is not None else "", int(_get(t, "wheel_count", 0) or 0),
               tuple(sorted(dims.items())) if dims else ())
        if self._geom is None or key != self._geom_key:
            cfg = self.cfg if self.cfg is not None else telemetry_configs(t)
            self._geom = rig.geometry_from_telemetry(t, cfg, dims)
            self._geom_key = key
        return self._geom

    def ego(self, t, now: float) -> EgoState:
        from . import rig
        X = rig.state_from_telemetry(t, self.u_lag, lag_from_telemetry=self.lag_from_telemetry)
        la = _get(t, "local_acceleration")
        av = _get(t, "local_angular_velocity")
        accel = -float(la[2]) if la is not None else math.nan          # local -z is forward (P)
        yaw_rate = TAU * float(av[1]) if av is not None else math.nan    # rotations/s about +y (P)
        pl = _get(t, "placement")
        grade = math.tan(TAU * float(_get(pl, "pitch", 0.0) or 0.0))     # rise/run along forward (P)
        lb, rb = int(_get(t, "lblinker", 0) or 0), int(_get(t, "rblinker", 0) or 0)
        blinker = "left" if lb and not rb else ("right" if rb and not lb else "off")
        if blinker != self._blink:
            self._blink = blinker
            self._blink_since = now if blinker != "off" else None
        return EgoState(now, X, accel, yaw_rate, self._geometry(t), _rig_mass(t, self._snap), grade, blinker,
                        float(_get(t, "nav_speed_limit", 0.0) or 0.0))

    # ------------------------------------------------------------------ objects
    def objects(self, traffic: TrafficLike) -> tuple[list[TrackedObject], list[list[LaneGeom]]]:
        objs: list[TrackedObject] = []
        geoms: list[list[LaneGeom]] = []
        boxes = []
        self._frame_vehicles = list(traffic.traffic() or [])
        for v in self._frame_vehicles:
            boxes.append((v, int(_get(v, "id", 0)), float(_get(v, "speed", 0.0)),
                          float(_get(v, "acceleration", 0.0)), False))
            for k, tr in enumerate(_get(v, "trailers", ()) or ()):
                vid = int(_get(v, "id", 0))
                # P: Cantor pairing of (vehicle id, trailer index), negated: unique, never a vehicle id
                boxes.append((tr, -((vid + k) * (vid + k + 1) // 2 + k + 1), float(_get(v, "speed", 0.0)),
                              float(_get(v, "acceleration", 0.0)), False))
        for p in (traffic.parked() or []):
            boxes.append((p, int(_get(p, "id", 0)), 0.0, 0.0, True))
        for o, oid, v, a, parked in boxes:
            corners, c, yaw, L, Wd = box_of(o)
            occ: list[LaneGeom] = []
            if self.book is not None:
                _, occ = match_lanes(c, corners, yaw, self.book.near(float(c[0]), float(c[1])))
            refs = tuple(dict.fromkeys(g.ref for g in occ))
            objs.append(TrackedObject(oid, corners, v, a, yaw, L, Wd, refs, parked))
            geoms.append(occ)
        return objs, geoms

    # ------------------------------------------------------------------ signals
    def _prefab_stops(self, pf_uid: int) -> list[tuple[int, np.ndarray]]:
        """(semaphoreId, stop point) of every semaphore curve of the prefab (all approaches)."""
        md, lg = self.md, self.book.lg
        pf = md.prefabs.get(pf_uid)
        if pf is None:
            return []
        out = []
        for br in lg.branches(pf):
            if br.stop is None:
                continue
            _, sid, s_br = br.stop
            p = lg.branch_pts(pf, br)
            sc = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(p, axis=0), axis=1))])
            out.append((sid, p[min(int(np.searchsorted(sc, s_br)), len(p) - 1)]))
        return out

    def signals(self, traffic: TrafficLike, route: LaneRoute | None, now: float, ego_front_s: float,
                v_ego: float, ego_xz: np.ndarray) -> tuple[list[SignalTrack], float]:
        raw = traffic.semaphores()
        sems = list(raw or [])
        recs = []
        for sm in sems:
            wp = _get(sm, "world_position")
            pos = np.array([float(wp[0]), float(wp[2])]) if wp is not None else \
                np.array([float(_get(sm, "x")), float(_get(sm, "z"))])
            recs.append((sm, pos))
        # rd39: the list at its capacity (D_g unusable this tick), and the uncensored first reports (R̂, live)
        full = len(recs) >= ETS2LA_LIST_MAX
        self._list_full = full
        self._feed_reports = []
        for sm, pos in recs:
            k = (int(_get(sm, "id", 0) or 0), round(float(pos[0]), 2), round(float(pos[1]), 2))
            if k in self._sem_seen:
                continue
            self._sem_seen.add(k)
            if self._sem_prev is True and not full:
                d_sem = float(np.hypot(*(pos - np.asarray(ego_xz, float))))
                self._feed_reports.append((k[0], (float(pos[0]), float(pos[1])), d_sem))
                if self.learn_feed_range and (self.feed_range is None or d_sem < self.feed_range):
                    self.feed_range = d_sem
        self._sem_prev = None if raw is None else (not full)
        # coverage (M): the farthest semaphore ever reported while the list was below capacity (evidence for
        # OF36; R̂ itself is `feed_range`, and an unreported mapped signal is closed within D_g, rd39).
        if recs:
            dmax = max(float(np.hypot(*(p - ego_xz))) for _, p in recs)
            if len(recs) < ETS2LA_LIST_MAX:
                self._cover = max(self._cover, dmax)
        out: list[SignalTrack] = []
        grp_of: list = []
        live: set = set()
        stops = list(route.stops) if route is not None else []
        for sm, pos in recs:
            stype = int(_get(sm, "type", SEM_TYPE_LIGHT))
            kind = "gate" if stype == SEM_TYPE_GATE else "light"
            sid = int(_get(sm, "id", 0) or 0)
            how, pf_m, grp, ks = match_light_model(self.md, pos, (_get(sm, "x"), _get(sm, "z")),
                                                   _quat_of(sm), sid)
            mine: tuple = ()
            if how == "model":
                mine = tuple(st for st in stops if int(st.prefab_uid) == pf_m and int(st.semaphore_id) == grp)
            # the line the onset gap is taken at: the first not behind the front, else the last
            ahead = [st for st in mine if not (math.isfinite(ego_front_s) and float(st.s) < ego_front_s)]
            stop = (min(ahead, key=lambda st: float(st.s)) if ahead
                    else max(mine, key=lambda st: float(st.s))) if mine else None
            state = int(_get(sm, "state", 0))
            tr = float(_get(sm, "time_remaining", math.nan))
            key = ("model", ks) if ks else ("free", sid, tuple(pos))
            prev = self._sig.get(key)
            gap = (float(stop.s) - ego_front_s) if (stop is not None and math.isfinite(ego_front_s)) else None
            if prev is not None and prev.state == state:
                rec = SignalTrack(sid, (float(pos[0]), float(pos[1])), state, tr, stop, kind, how, prev.t_onset,
                                  prev.onset_seen, prev.onset_gap, prev.onset_v, mine)
            else:
                # the state's onset: observed (a transition), or the light's first report (rd39: latched
                # there too, so a light first reported in amber keeps the state of its first report)
                seen = prev is not None
                rec = SignalTrack(sid, (float(pos[0]), float(pos[1])), state, tr, stop, kind, how, now, seen,
                                  gap, v_ego if gap is not None else None, mine)
            self._sig[key] = rec
            live.add(key)
            out.append(rec)
            grp_of.append((pf_m, grp) if how == "model" else None)
        # lights of one group (coincident copies, or several poles) that disagree: none of them is believed
        states: dict = {}
        for rec, g in zip(out, grp_of):
            if g is not None:
                states.setdefault(g, set()).add(rec.state)
        bad = {g for g, ss in states.items() if len(ss) > 1}
        if bad:
            out = [dataclasses.replace(rec, stop=None, stops=(), match="conflict") if g in bad else rec
                   for rec, g in zip(out, grp_of)]
        self._sig = {k: v for k, v in self._sig.items() if k in live}
        return out, self._cover

    # ------------------------------------------------------------------ update
    def _observe_range(self, vehicles: list, ego: EgoState) -> None:
        """OF8 lower bound of the detection range: the distance from the ego reference point to the box
        centre of each reported vehicle (any direction: the list is a memory read of the game's traffic,
        which has no direction), over frames whose list was below capacity; trailers are not reported
        vehicles and are not counted. A new maximum is written back when `persist_range`."""
        if not vehicles or len(vehicles) >= ETS2LA_LIST_MAX:
            return
        p0 = np.asarray(ego.X[IXZ], float)
        r = self._rear_range
        for v in vehicles:
            _, c, _, _, _ = box_of(v)
            d = np.asarray(c, float) - p0
            r = max(r, float(np.hypot(d[0], d[1])))
        if r > self._rear_range:
            self._rear_range = r
            if self.persist_range:
                try:
                    self._rear_range = save_traffic_range(self.range_file, r)
                except OSError:
                    pass                    # the in-memory bound stays valid; the file keeps its lower one

    def _route_geo(self, route: LaneRoute | None) -> RouteGeo:
        """RouteGeo of `route`, reused while the route is the same object with the same span objects (a
        RouteGeo is a pure function of the spans and is never modified; LaneSpan arrays are not modified
        in place), so every tick of one route gets the geometry a fresh build gives."""
        spans = tuple(route.spans) if route is not None else ()
        g = self._geo
        if g is None or g.route is not route or len(spans) != len(self._geo_spans) or \
                any(a is not b for a, b in zip(spans, self._geo_spans)):
            g = self._geo = RouteGeo(route)
            self._geo_spans = spans
        return g

    def _read_clock(self) -> tuple[float, int | None]:
        """(clock now, tick_ms() at the same instant): the tick source is read on both sides of the clock
        and the pair kept when both reads agree (a tick edge between them is read again; the live tick is
        15.6 ms, so one retry is enough, and the third pair stands whatever it reads)."""
        src = self.tick_ms
        if src is None:
            return float(self.clock.now()), None
        for _ in range(3):
            k0 = int(src())
            now = float(self.clock.now())
            if int(src()) == k0:
                break
        return now, k0

    def frame_time(self, t, now: float, tick: int | None) -> tuple[float, str]:
        """(the time the telemetry frame `t` describes on the clock, its source), never later than now.

        1. "render_time_us": the frame's own SCS render time (µs, frame_start's `render_time`, published
           with the frame; plugin/src/ets2auto_shared.h) carried to the clock by the lower envelope of
           (read time − render time) over the frames read this session: a read is never earlier than its
           frame, so each difference is the offset plus that read's age (≥ 0), and the least one seen is the
           offset (approached from above; no window). Used only while it agrees with the tick stamp (2.)
           within that stamp's own bound, 1 ms (write_tick_ms and tick_ms() are whole ms): the render time
           is not a wall clock live (paused 60 s probe: steps of 0 to 110 ms between 60 Hz
           frames, 0.84 s ahead of QPC after 60 s), so live, with the 15.6 ms GetTickCount64 tick, it mostly
           falls back. The envelope restarts when the render time runs back (a new game session) or puts the
           frame older than the tick age by more than that bound (the offset rose, which a running minimum
           cannot follow).
        2. "write_tick_ms": now less the frame's age on its own tick source (whole ms).
        3. "read": now (neither available)."""
        wt = _get(t, "write_tick_ms")
        age_tick = None
        if tick is not None and wt is not None and int(wt) > 0:
            age_tick = max(int(tick) - int(wt), 0) / 1000.0
        u_us = _get(t, "render_time_us")
        u = int(u_us) * 1e-6 if (u_us is not None and int(u_us) > 0) else None
        if u is not None and age_tick is not None:
            bound = 1e-3 + 4.0 * math.ulp(now)         # the tick age's whole-ms bound (+ float64 noise)
            env = self._env
            if env is not None and u < env["u"]:
                env = None                              # the render time ran back: a new session
            o = now - u
            if env is None or o < env["min"]:
                env = {"min": o, "u": u}
            if (now - (u + env["min"])) - age_tick > bound:
                env["min"] = o                          # the offset rose (the envelope is stale): restart
            env["u"] = u
            self._env = env
            t_r = min(u + env["min"], now)
            if abs(t_r - (now - age_tick)) <= bound:
                return t_r, "render_time_us"
        if age_tick is not None:
            return now - age_tick, "write_tick_ms"
        return now, "read"

    def update(self, t, traffic: TrafficLike, route: LaneRoute | None) -> World:
        now, tick = self._read_clock()
        t_meas, t_src = self.frame_time(t, now, tick)
        ego = self.ego(t, t_meas)
        geo = self._route_geo(route)
        ego_s = None
        if geo:
            from .rules import footprint_route_s
            ego_s = footprint_route_s(ego.X, ego.geom, geo, lane_w=self.book.W if self.book else None)
        objs, geoms = self.objects(traffic) if traffic is not None else ([], [])
        if traffic is not None:
            self._observe_range(self._frame_vehicles, ego)
        sigs, cover = self.signals(traffic, route, now, ego_s[1] if ego_s else math.nan, max(float(ego.X[IV]), 0.0),
                                   ego.X[IXZ]) if traffic is not None else ([], self._cover)
        events, self._ev_seq = telemetry_events(t, self._ev_seq)
        prov = []
        dims = rig_dims_of(self.rig_dims)
        if not dims or "tractor_rear" not in dims:
            prov.append(TRACTOR_REAR_OPEN)
        t_d = delta_max = None
        if self.steer is not None:
            t_d = float(self.steer.delay)
            delta_max = float(self.steer.max_delta)
            if getattr(self.steer, "provisional", False):
                prov.append("steering")
        if getattr(self.standstill, "provisional", False):
            prov.append("standstill")
        b_n = b_max = None
        if self.longi is not None:
            if getattr(self.longi, "provisional", False):
                prov.append("longitudinal")
            m = ego.mass_kg if math.isfinite(ego.mass_kg) else None
            # §2.3.3 b_n = actions.normal_decel (P1); grade along the direction of travel (negated in reverse)
            g_dir = -1.0 if float(ego.X[IG]) < 0.0 else 1.0
            try:
                from .actions import normal_decel
                b_n = float(normal_decel(abs(float(ego.X[IV])), m, g_dir * ego.grade, self.longi, R79Limits()))
            except (ValueError, TypeError, AttributeError, ArithmeticError):
                b_n = None
            # full braking at the measured state, as the executor passes it to rules_for (release (b))
            try:
                b_max = float(self.longi.b_max(abs(float(ego.X[IV])), m, float(ego.grade or 0.0)))
            except (ValueError, TypeError, AttributeError, ArithmeticError):
                b_max = None
        fr = self.feed_range if self.feed_range is not None else _feed_range_of(traffic)
        released = self._release(route, ego, ego_s, sigs, now, b_max, t_d, fr)
        return World(ego, objs, sigs, events, md=self.md, book=self.book, object_geoms=geoms, route_geo=geo,
                     longi=self.longi, steer=self.steer, t_delay=t_d, delta_max=delta_max, b_n=b_n,
                     blinker_since=self._blink_since, signal_cover=cover, ego_s=ego_s, provisional=tuple(prov),
                     v_stand=self.v_stand, rear_range=self._rear_range, t_read=now, ego_t_source=t_src,
                     released=released, feed_range=fr, signal_list_full=self._list_full, b_max=b_max,
                     feed_reports=tuple(self._feed_reports), line_latch=dict(self._latch))

    def _release(self, route: LaneRoute | None, ego: EgoState, ego_s, sigs: list, t_obs: float,
                 b_max: float | None, t_d: float | None, feed_range: float | None) -> frozenset:
        """rd39 release memory (class docstring): update the per-line latch of the closed interval in force
        and release the lines the measured front is at or past when open or forced; returns the released
        indices into route.stops."""
        from . import rules as RL
        if route is None:
            return frozenset()
        s_front = float(ego_s[1]) if ego_s else math.nan
        stops = list(route.stops)
        if route is not self._rel_route:
            # a new LaneRoute starts afresh; a line released on the previous one that the front is still at or
            # past keeps its release (the same physical line: a lawful crossing is not called back)
            keep = {line_key(st) for st in stops if math.isfinite(s_front) and s_front >= float(st.s)}
            self._released = self._released & keep
            self._rel_route = route
        if not math.isfinite(s_front):
            return frozenset(i for i, st in enumerate(stops) if line_key(st) in self._released)
        v = max(float(ego.X[IV]), 0.0)
        latch: dict[tuple, tuple[float, float]] = {}
        for st in stops:
            k = line_key(st)
            if k in self._released:
                continue
            sig = next((g for g in sigs if RL.governs(g, st)), None)
            d_g = RL.line_report_distance(st, feed_range, self._list_full, ego.geom, self.md) if sig is None else None
            gap = float(st.s) - s_front
            iv, _ = RL.stop_line_intervals(st, sig, t_obs, gap, v, b_max, t_d, d_g)
            closed = RL.covers(iv, t_obs)
            if closed:
                latch[k] = self._latch.get(k, (gap, v))      # first tick in force: its onset (or first report)
            if s_front >= float(st.s):
                if not closed or RL.crossing_forced(*latch[k], b_max, t_d):
                    self._released.add(k)
                    latch.pop(k, None)
        self._latch = latch
        return frozenset(i for i, st in enumerate(stops) if line_key(st) in self._released)
