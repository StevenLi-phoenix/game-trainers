"""Lanes, branch semantics, stop lines and the allowed-area raster (docs/architecture.md §2.3.4, §2.4.2,
§3.4; package P2).

Everything here is map topology or map geometry (§4 category D) unless a provenance note says
otherwise. `ets2bot.mapdata` stays the loader and geometry service (read-only use): node / road /
prefab records, `lane_counts`, `lane_offset` (lane 0 = nearest the divider), `prefab_xform`,
`prefab_branches` (navCurve chains), `prefab_node_index` / `prefab_node_uid`.

What this module adds (all from the exported map JSON, cached in `data/map/ets2bot-lanegraph-cache.pkl`):
  * per prefab description: navCurve records (next/prev lines, `semaphoreId`, `trafficRule`), node
    `inputLanes` / `outputLanes`, semaphore `intervals`, road-colour map polygons;
  * `PrefabBranch`: each `mapdata` branch (same order as `md.prefab_branches`) with its curve chain,
    entry rank (order in the entry node's `inputLanes`), exit rank (order in the exit node's
    `outputLanes`), rules with their arclength ranges, first semaphore curve (stop line), the point
    where it leaves a navCurve cycle (roundabout), and its exact minimum radius;
  * per item: country (node `forward/backwardCountryId`, filled along the item graph where the map
    leaves it 0) and traffic handedness (measured per country from the prefab lane sides; UK = left);
  * road lanes: centres from map data. The look rule (`mapdata.lane_offset`, mirrored for left-hand
    traffic) is moved outward by the median offset of the game's prefab lane ends from it, measured per
    (look, direction, lane) over the whole map (look median as fallback; table persisted in
    `data/map/ets2bot-lane-shift.json`), along the whole road; then snapped exactly to the prefab lane
    ends by topological rank (§2.4.2), the residual blended linearly along the road;
  * the §2.4.2 definitions: `turn_of`, `is_roundabout`, `stop_lines`, `merge_of`;
  * `AllowedArea` (§2.3.4): signed EDT raster with bilinear lookup.

Numeric constants and their provenance (U1, §4):
  * W = mapdata.LANE_W = 4.5 m: §4.1 "W (lane width)" (D), verified by scripts/lane_width_check.py.
  * raster cell r = e_max / 2 with e_max = (W - w) / 2: §4.1 "e_max", "raster cell r" (R); `raster_cell`.
  * Road centre curve: the cubic Hermite of the game, with tangent vectors L f_plan at its two nodes: L the
    road's stored length (sector field = export `length`) and f_plan the plan part of the node's forward axis
    (export `rotationQuat`, forward = q (0, 0, -1) q*), along the node `rotation` (D, rd30). Evidence: the
    3D Hermite with tangent length L reproduces the stored L (median |error| 0.8 mm at heading change
    0.8-1.4 rad, 10.2 mm at 1.4-3.2 rad; tangent = chord: 203 mm and 613 mm); `road_tangents`. Prefab
    navCurves keep tangent length = chord (the `mapdata` convention; no stored length in the export).
  * Hermite sampling steps: the `mapdata` conventions (1.5 m for branches in `_prefab_branches`,
    2.0 m default for roads in `road_center`), reused so that geometry matches `mapdata` point for
    point (P: existing sampling convention of the geometry service, not a driving parameter).
  * 0.5 / 1 / 2 / 3 / 4 / 6 in formulas are the exact coefficients of the cubic Hermite basis, its
    derivatives and of the polynomial algebra below (P: mathematics).
"""
from __future__ import annotations

import json
import math
import os
import pickle
import re
import struct
import zlib
from collections import deque
from dataclasses import dataclass, replace as _dc_replace
from typing import Literal

import numpy as np
from scipy import ndimage

from .contracts import (Handover, Intent, LaneRef, LaneRoute, LaneSpan, LegalLimits, StopLine, TrafficSide,
                        TurnSpec)
from .mapdata import CACHE_VERSION as _MD_CACHE_VERSION, DATA_DIR, LANE_W, MapData, Prefab, Road, angdiff

W = LANE_W                       # §4.1 "W (lane width)" (D): 4.5 m, SCS lane convention (lane_width_check.py)
_BRANCH_STEP = 1.5               # P: mapdata._prefab_branches sampling step (must match it point for point)
_ROAD_STEP = 2.0                 # P: mapdata.road_center default sampling step
_EMAP_GRID = 16                  # P: interior grid points per segment before the golden-section search of
#                                  the deviation maximum (numerical resolution of the search, not a limit)
_EMAP_BRACKET = math.sqrt(float(np.finfo(float).eps))
#                                P: golden-section stop: a bracket of sqrt(eps) of the segment fraction. At a
#                                  smooth maximum the value error is quadratic in the bracket, so the maximum's
#                                  value is then exact to float (the standard limit of 1-D maximisation)
_FOOT_TOL = 4.0 * float(np.finfo(float).eps)
#                                P: Newton stop for a foot parameter in [0, 1]: every step below 4 eps (float
#                                  resolution of the parameter), or no step shrinking any more (the rounding
#                                  floor; Newton converges quadratically from the paired start)
_FOOT_MAX = 64                   # P: Newton failsafe cap (never reached on map curves; a numerical guard)
_AREA_BYTES_PER_CELL = 86       # M: peak bytes per raster cell of one AllowedArea build (the (n, n) arrays,
#                                  the hole labels and both EDTs): tracemalloc peak / n^2, 85.2 B in area and road
#                                  mode at n = 1000 and 2000 (tests/p2 test_area_bytes_per_cell keeps it an upper
#                                  bound), rounded up to the next byte
_ON_TOL = 1e-6                   # P: "the span centre lies on that polyline" (m): rounding of P2's own
#                                  construction (a step-band centre is the step-centre polyline cut and
#                                  interpolated, exact to float); not a geometric tolerance
_ROOT_TOL = math.sqrt(float(np.finfo(float).eps))   # P: double-root eigenvalue accuracy
# P: resolution of a comparison of two heading changes. The exported navCurve rotations derive from
# float32 quaternions; a heading carries <= 2 eps32 of rounding, a heading change (two headings) <= 4 eps32,
# the difference of two changes <= 8 eps32. Measured on the export: opposite-sign near-ties reach 6.5 eps32,
# the next gap is 2.9e3 eps32 (3.5e-4 rad), so the classification does not depend on the factor.
_HEADING_RES = 8.0 * float(np.finfo(np.float32).eps)
_CACHE_VERSION = 13              # P: file-format counter of this module's cache (not a parameter)
_CACHE = "ets2bot-lanegraph-cache.pkl"
_SHIFT_TABLE = "ets2bot-lane-shift.json"      # measured lane-shift table (D), written with the cache
_PAR_FILE = "ets2bot-parallel-sections.pkl"   # measured parallel sections (D), map-wide, per token
_PAR_VERSION = 1                 # P: file-format / algorithm counter of the parallel-section file
_JEMAP_FILE = "ets2bot-navcurve-emap.pkl"     # measured e_map per navCurve (D, rd50), map-wide, per token
_JEMAP_VERSION = 1               # P: file-format / algorithm counter of the navCurve e_map file
_FORMULA_CHECK = 0.01            # R: §2.4.2 "Road lanes" check tolerance (decision): a lane whose
#                                  prefab lane ends lie further from its look lane (median) is listed; the
#                                  listing only, the residual itself is snapped and counted in e_map


def raster_cell(W_lane: float, w_body: float) -> float:
    """§4.1 "raster cell r" (R) = e_max / 2, with §4.1 "e_max" (R) = (W - w) / 2."""
    return (W_lane - w_body) / 4.0


# =====================================================================================================
# geometry helpers (exact cubic Hermite; tangent lengths t0, t1, default = chord: roads pass `road_tangents`)
# =====================================================================================================

def _hermite_coeffs(p0, r0, p1, r1, t0=None, t1=None):
    """Power-basis coefficients of P(t) = a t^3 + b t^2 + c t + d (rows (..., 2)), vectorised. Tangent
    vectors t0 (cos r0, sin r0) and t1 (cos r1, sin r1); t0 / t1 None: the chord |p1 - p0| (prefab navCurves;
    a road passes its `LaneGraph.road_tangents`)."""
    p0 = np.asarray(p0, float)
    p1 = np.asarray(p1, float)
    r0 = np.asarray(r0, float)
    r1 = np.asarray(r1, float)
    d = np.linalg.norm(p1 - p0, axis=-1)[..., None]
    l0 = d if t0 is None else np.asarray(t0, float)[..., None]
    l1 = d if t1 is None else np.asarray(t1, float)[..., None]
    m0 = np.stack([np.cos(r0), np.sin(r0)], axis=-1) * l0
    m1 = np.stack([np.cos(r1), np.sin(r1)], axis=-1) * l1
    a = 2 * p0 + m0 - 2 * p1 + m1
    b = -3 * p0 - 2 * m0 + 3 * p1 - m1
    return a, b, m0, p0


def hermite_pt(p0, r0: float, p1, r1: float, n: int, t0=None, t1=None) -> tuple[np.ndarray, np.ndarray]:
    """n points of the Hermite and their exact unit tangents (tangent lengths t0, t1: `_hermite_coeffs`)."""
    a, b, c, d = _hermite_coeffs(p0, r0, p1, r1, t0, t1)
    t = np.linspace(0.0, 1.0, n)[:, None]
    pts = ((a * t + b) * t + c) * t + d
    der = (3 * a * t + 2 * b) * t + c
    nrm = np.linalg.norm(der, axis=1, keepdims=True)
    tan = np.where(nrm > 0, der / np.where(nrm > 0, nrm, 1.0), np.array([[math.cos(r0), math.sin(r0)]]))
    return pts, tan


def _n_samples(p0, p1, step: float) -> int:
    """mapdata.hermite's sample count for a given step."""
    d = float(np.linalg.norm(np.asarray(p1, float) - np.asarray(p0, float)))
    return max(2, int(math.ceil(d / step)) + 1)


def _cross(u: np.ndarray, v: np.ndarray) -> np.ndarray:
    return u[..., 0] * v[..., 1] - u[..., 1] * v[..., 0]


def hermite_curvature_extrema(p0, r0, p1, r1, t0=None, t1=None) -> tuple[np.ndarray, np.ndarray]:
    """Signed curvature kappa(t) of each Hermite at every candidate extremum of kappa on [0, 1]
    (end points and the real roots of d kappa / dt, a degree-5 polynomial). Returns
    (t (K, C), kappa (K, C)) for C curves, NaN-padded. kappa > 0 turns right in the map frame
    (towards +angle, since right of (dx, dz) is (-dz, dx)).

    P'(t) = A t^2 + B t + C, P'' = 2 A t + B; cross(P', P'') = -(A x B) t^2 + 2 (C x A) t + C x B;
    kappa = cross / |P'|^3; d kappa/dt = 0  <=>  2 N' S - 3 N S' = 0 with N = cross, S = |P'|^2.
    Tangent lengths t0, t1 as in `_hermite_coeffs` (roads: `LaneGraph.road_tangents`)."""
    a, b, c, _ = _hermite_coeffs(p0, r0, p1, r1, t0, t1)
    A, B, C = 3 * a, 2 * b, c
    AxB, CxA, CxB = _cross(A, B), _cross(C, A), _cross(C, B)
    N = np.stack([-AxB, 2 * CxA, CxB], axis=-1)                       # high -> low (deg 2)
    # S = |A t^2 + B t + C|^2  (deg 4)
    S = np.stack([(A * A).sum(-1), 2 * (A * B).sum(-1), (B * B).sum(-1) + 2 * (A * C).sum(-1),
                  2 * (B * C).sum(-1), (C * C).sum(-1)], axis=-1)
    dN = np.stack([2 * N[..., 0], N[..., 1]], axis=-1)
    dS = np.stack([4 * S[..., 0], 3 * S[..., 1], 2 * S[..., 2], S[..., 3]], axis=-1)
    nc = N.shape[0]
    P = np.zeros((nc, 6))
    for i in range(2):                                                # 2 N' S
        for j in range(5):
            P[:, i + j] += 2 * dN[:, i] * S[:, j]
    for i in range(3):                                                # - 3 N S'
        for j in range(4):
            P[:, i + j] -= 3 * N[:, i] * dS[:, j]
    cand = [np.zeros(nc), np.ones(nc)]
    scale = np.max(np.abs(P), axis=1)
    roots = np.full((nc, 5), np.nan)
    eps = np.finfo(float).eps * 64                                    # P: float resolution of the coefficients
    sig = np.abs(P) > (eps * scale)[:, None]
    first = np.where(sig.any(axis=1), np.argmax(sig, axis=1), 5)      # index of the leading coefficient
    for f0 in range(5):                                               # degree 5 - f0 >= 1
        rows = np.nonzero(first == f0)[0]
        if not len(rows):
            continue
        deg = 5 - f0
        co = P[rows, f0:] / P[rows, f0:f0 + 1]
        comp = np.zeros((len(rows), deg, deg))
        comp[:, 0, :] = -co[:, 1:]
        if deg > 1:
            comp[:, np.arange(1, deg), np.arange(deg - 1)] = 1.0
        ev = np.linalg.eigvals(comp)
        # P: a companion eigenvalue is accurate to ~sqrt(machine eps) at a double root (tangency)
        real = np.abs(ev.imag) <= _ROOT_TOL * np.maximum(1.0, np.abs(ev.real))
        tt = np.where(real & (ev.real >= 0) & (ev.real <= 1), ev.real, np.nan)
        roots[rows, :deg] = tt
    T = np.concatenate([np.stack(cand, axis=0), roots.T], axis=0)    # (7, C)
    Tc = np.nan_to_num(T, nan=0.0)
    num = (N[None, :, 0] * Tc + N[None, :, 1]) * Tc + N[None, :, 2]
    den = ((((S[None, :, 0] * Tc + S[None, :, 1]) * Tc + S[None, :, 2]) * Tc + S[None, :, 3]) * Tc
           + S[None, :, 4])
    with np.errstate(divide="ignore", invalid="ignore"):
        kap = num / den ** 1.5
    kap = np.where(np.isnan(T), np.nan, kap)
    return T, kap


def lane_rmin(kappa: np.ndarray, offsets) -> np.ndarray:
    """Minimum radius of a lane at constant right offset o from a centre curve, from the curvature
    extrema of the centre: R_lane(t) = 1/|kappa| - o * sign(kappa) (centre of curvature on the right
    for kappa > 0). kappa (K, C) -> (len(offsets), C); 0 where the offset curve has a cusp."""
    off = np.asarray(offsets, float).reshape(-1, 1, 1)
    with np.errstate(divide="ignore", invalid="ignore"):
        R = np.where(np.abs(kappa) > 0, 1.0 / np.abs(kappa), np.inf)[None] - off * np.sign(kappa)[None]
    R = np.where(np.isnan(kappa)[None], np.inf, R)
    return np.maximum(np.min(R, axis=1), 0.0)


# =====================================================================================================
# map extras (raw JSON not kept by MapData)
# =====================================================================================================

@dataclass
class _Desc:
    path: str
    inputs: tuple[tuple[int, ...], ...]
    outputs: tuple[tuple[int, ...], ...]
    cs: np.ndarray            # (N, 2) curve start (prefab space)
    crs: np.ndarray           # (N,)   curve start rotation
    ce: np.ndarray
    cre: np.ndarray
    nxt: tuple[tuple[int, ...], ...]
    prv: tuple[tuple[int, ...], ...]
    sem: np.ndarray           # (N,) semaphoreId or -1
    rule: tuple[str, ...]     # trafficRule or ""
    sems: tuple[dict, ...]    # semaphores: intervals, type, profile, cycle
    polys: tuple[np.ndarray, ...]   # road-colour (0) map polygons, prefab space


@dataclass(frozen=True)
class PrefabBranch:
    """One `mapdata` branch (navCurve chain from an entry lane to an exit node) with topology."""
    index: int                               # position in md.prefab_branches(pf) / desc.branches
    start: int                               # entry desc node index
    end: int                                 # exit desc node index
    lane: int                                # entry rank: order in inputLanes of `start`
    exit_rank: int                           # order in outputLanes of `end`
    curves: tuple[int, ...]
    s_curve: tuple[float, ...]               # branch arclength at each curve's start
    length: float
    rules: tuple[tuple[str, float, float], ...]   # (trafficRule, s0, s1)
    stop: tuple[int, int, float] | None      # (curve, semaphoreId, s) of the first semaphore curve
    cycle_exit_s: float | None               # roundabout exit departure point (§2.4.2): where the chain
    #                                          leaves a navCurve cycle (the island rule's exit points are in
    #                                          `Island.exit_s`; the rule is evaluated, not applied: `Island`)
    r_min: float                             # exact minimum radius over the chain's curves
    branch: int = 0                          # §3.4 LaneRef.branch: index among the branches with the same
    #                                          (lane, exit_rank), ordered by their navCurve index sequence (D)


def _rings(points: list[dict]) -> list[list[int]]:
    """Polygon rings of map points by neighbour links (same walk as yard._rings)."""
    seen: set[int] = set()
    rings = []
    for i in range(len(points)):
        if i in seen or points[i].get("type") != "polygon":
            continue
        ring, cur, prev = [], i, None
        while cur not in seen:
            seen.add(cur)
            ring.append(cur)
            nb = [n for n in points[cur].get("neighbors", []) if n != prev]
            if not nb:
                break
            prev, cur = cur, nb[0]
        if len(ring) >= 3:
            rings.append(ring)
    return rings


def _read(dirpath: str, name: str):
    with open(os.path.join(dirpath, f"europe-{name}.json"), "r", encoding="utf-8") as f:
        return json.load(f)


def _uid(v) -> int:
    return v if isinstance(v, int) else int(v, 16)


def _load_extras(dirpath: str) -> dict:
    descs: dict[str, _Desc] = {}
    for d in _read(dirpath, "prefabDescriptions"):
        cv = d["navCurves"]
        mp = d.get("mapPoints") or []
        polys = []
        for ring in _rings(mp):
            # road colour = 0 (truckermudgeon MapColor.Road), §2.3.4 "prefab's road polygons"
            if str(mp[ring[0]].get("color")) == "0":
                polys.append(np.array([[mp[i]["x"], mp[i]["y"]] for i in ring], float))
        descs[d["token"]] = _Desc(
            path=d.get("path") or "",
            inputs=tuple(tuple(nd["inputLanes"]) for nd in d["nodes"]),
            outputs=tuple(tuple(nd["outputLanes"]) for nd in d["nodes"]),
            cs=np.array([[c["start"]["x"], c["start"]["y"]] for c in cv], float).reshape(-1, 2),
            crs=np.array([c["start"]["rotation"] for c in cv], float),
            ce=np.array([[c["end"]["x"], c["end"]["y"]] for c in cv], float).reshape(-1, 2),
            cre=np.array([c["end"]["rotation"] for c in cv], float),
            nxt=tuple(tuple(c["nextLines"]) for c in cv),
            prv=tuple(tuple(c["prevLines"]) for c in cv),
            sem=np.array([-1 if c.get("semaphoreId") is None else int(c["semaphoreId"]) for c in cv], int),
            rule=tuple(c.get("trafficRule") or "" for c in cv),
            sems=tuple({"intervals": tuple(s.get("intervals") or ()), "type": s.get("type"),
                        "profile": s.get("profile"), "cycle": s.get("cycle")} for s in d.get("semaphores") or []),
            polys=tuple(polys))
    nodes = _read(dirpath, "nodes")
    nu = np.array([_uid(n["uid"]) for n in nodes], np.uint64)
    order = np.argsort(nu)
    ncountry = {"uid": nu[order],
                "fwd": np.array([n.get("forwardCountryId") or 0 for n in nodes], np.int32)[order],
                "bwd": np.array([n.get("backwardCountryId") or 0 for n in nodes], np.int32)[order]}
    # |plan part| of each node's forward axis q (0, 0, -1) q* (q = rotationQuat [w, x, y, z]): -(2(xz + wy),
    # 2(yz - wx), 1 - 2(x^2 + y^2)); the cosine of the node's pitch (D, rd30: road tangents, `road_tangents`)
    q = np.array([n["rotationQuat"] for n in nodes], float).reshape(-1, 4)
    q /= np.linalg.norm(q, axis=1, keepdims=True)          # exported in float32: |q| = 1 to its rounding
    w, x, y, z = q.T
    node_plan = np.hypot(2 * (x * z + w * y), 1 - 2 * (x * x + y * y))[order]
    del nodes, q
    looks = {lk["token"]: {"left": tuple(lk["lanesLeft"]), "right": tuple(lk["lanesRight"]),
                           "shoulder_left": float(lk.get("shoulderSpaceLeft") or 0.0),
                           "shoulder_right": float(lk.get("shoulderSpaceRight") or 0.0)}
             for lk in _read(dirpath, "roadLooks")}
    countries = {int(c["id"]): {"token": c["token"], "truckSpeedLimits": c.get("truckSpeedLimits") or {},
                                "fuelPrice": c.get("fuelPrice")} for c in _read(dirpath, "countries")}
    areas = []
    for c in _read(dirpath, "cities"):
        for a in c.get("areas") or []:
            if a.get("hidden"):
                continue
            areas.append((float(a["x"]), float(a["y"]), float(a["width"]), float(a["height"]),
                          c.get("countryToken") or "", c["token"]))
    return {"descs": descs, "ncountry": ncountry, "node_plan": node_plan, "looks": looks, "countries": countries,
            "areas": areas}


def _stamp(dirpath: str) -> tuple:
    names = ("prefabDescriptions", "nodes", "roadLooks", "countries", "cities", "roads", "prefabs")
    out = []
    for n in names:
        p = os.path.join(dirpath, f"europe-{n}.json")
        try:
            st = os.stat(p)
            out.append((n, st.st_size, int(st.st_mtime)))
        except OSError:
            out.append((n, None, None))
    return (_CACHE_VERSION, _MD_CACHE_VERSION, tuple(out))


# =====================================================================================================
# game archive data (read-only): road-look definitions and the sector files' road lane variants
# =====================================================================================================

GAME_DIR = os.environ.get("ETS2_GAME_DIR") or r"C:\Program Files (x86)\Steam\steamapps\common\Euro Truck Simulator 2"
#                                P: the install the map export was parsed from (docs/MAPDATA.md); the
#                                  environment variable ETS2_GAME_DIR overrides it
_GAME_FILE = "ets2bot-game-defs.json"       # extracted game data (D), next to the map export
_GAME_SCHEMA = "ets2bot.game_defs/1"         # P: file-format name of that file
# D: archive and sector layout as the map export's parser reads them (truckermudgeon/maps commit 43f52224,
#    packages/clis/parser/game-files/scs-archive.ts: HashFS v2 "SCS#"/"CITY", plain entries; sector-parser.ts:
#    .base version 907, road item = type 3; record offsets from the type tag: look token 61, lane variant
#    tokens (right, left) 69 / 77, start / end node uid 249 / 257, record end 269)
_HASHFS_HEADER = struct.Struct("<4shh4sIIIIQQQB")
_SECTOR_VERSION = 907
_ITEM_ROAD = 3
_ROAD_LOOK_AT, _ROAD_NODES_AT, _ROAD_END = 61, 249, 269
_TOKEN_LETTERS = "\x000123456789abcdefghijklmnopqrstuvwxyz_"   # D: SCS token alphabet (base 38)
# D: the game's lane speed classes (sector lane variant tokens, road_look lane_variant_default,
#    def country_speed_limit lane_speed_class) -> the export's truckSpeedLimits keys (its camelCase)
SPEED_CLASS = {"motorway": "motorway", "expressway": "expressway", "local_road": "localRoad",
               "slow_road": "slowRoad"}
_HEAD = 64                       # P: bytes decompressed to classify an entry (text header / sector version)


def _token(n: int) -> str:
    """SCS token (uint64, base 38) -> string."""
    out = []
    while True:
        out.append(_TOKEN_LETTERS[n % 38])
        n //= 38
        if not n:
            break
    return "".join(out).replace("\x00", "")


def _hashfs(path: str) -> list[tuple[int, int, int, int, int]] | None:
    """Plain entries of a HashFS v2 archive as (path hash, offset, compressed size, compression, size);
    None when the file is not HashFS v2 with CityHash paths."""
    with open(path, "rb") as f:
        h = f.read(_HASHFS_HEADER.size)
        if len(h) < _HASHFS_HEADER.size:
            return None
        magic, ver, _salt, hm, n, ecsz, msz, mcsz, eoff, moff, _soff, _plat = _HASHFS_HEADER.unpack(h)
        if magic != b"SCS#" or ver != 2 or hm != b"CITY":
            return None

        def blob(off: int, csz: int, usz: int) -> bytes:
            f.seek(off)
            b = f.read(csz)
            return zlib.decompress(b) if csz != usz else b
        ent = blob(eoff, ecsz, 16 * n)
        meta = blob(moff, mcsz, msz)
    out = []
    for i in range(n):
        hsh, midx, mcnt, flags, _sb = struct.unpack_from("<QIHBB", ent, 16 * i)
        if flags & 1:                                  # directory listing
            continue
        for j in range(mcnt):
            hdr = struct.unpack_from("<I", meta, 4 * (midx + j))[0]
            if hdr >> 24 != 0x80:                      # PLAIN metadata only
                continue
            pci, size, _u, off16 = struct.unpack_from("<IIII", meta, 4 * (hdr & 0xFFFFFF))
            out.append((hsh, off16 * 16, pci & 0x0FFFFFFF, (pci >> 28) & 0xF, size & 0x0FFFFFFF))
    return out


def _hashfs_read(f, off: int, csz: int, comp: int, head: int | None = None) -> bytes | None:
    """Entry bytes (only the first `head` when given); None for a compression this reader lacks
    (GDeflate / zstd: none of the entries read here uses them; the extraction counts any)."""
    f.seek(off)
    if comp == 0:
        return f.read(csz if head is None else min(csz, head))
    if comp in (1, 2):
        raw = f.read(csz if head is None else min(csz, 64 * head))
        d = zlib.decompressobj(15 if comp == 1 else -15)
        try:
            return d.decompress(raw, head) if head is not None else d.decompress(raw) + d.flush()
        except zlib.error:
            return None
    return None


def _latest(game_dir: str, names: list[str], skipped: dict) -> dict[int, tuple[str, int, int, int, int]]:
    """Path hash -> (archive, offset, csize, compression, size): the last archive in `names` order wins,
    as in the export's parser (CombinedEntries: the most recent file of a path)."""
    out = {}
    for fn in names:
        ents = _hashfs(os.path.join(game_dir, fn))
        if ents is None:
            skipped.setdefault("not_hashfs_v2", []).append(fn)
            continue
        for hsh, off, csz, comp, size in ents:
            out[hsh] = (fn, off, csz, comp, size)
    return out


def _parse_road_looks(text: str) -> dict[str, dict]:
    """road_look units of one SII text: road_offset, lane_offsets_left/right (x, y), lanes_left/right,
    lane_variant_default (D, the game's definition; the export keeps only part of it)."""
    out = {}
    txt = "\n".join(ln.split("#", 1)[0].split("//", 1)[0] for ln in text.replace("\r", "").split("\n"))
    for m in re.finditer(r"road_look\s*:\s*road\.([0-9a-z_]+)\s*\{([^{}]*)\}", txt):
        tok, body = m.group(1), m.group(2)
        e: dict = {"road_offset": 0.0, "lane_variant_default": None}
        mm = re.search(r"^\s*road_offset\s*:\s*([-+0-9.eE]+)", body, re.M)
        if mm:
            e["road_offset"] = float(mm.group(1))
        mm = re.search(r"^\s*lane_variant_default\s*:\s*([0-9a-z_]+)", body, re.M)
        if mm:
            e["lane_variant_default"] = mm.group(1)
        for side in ("left", "right"):
            e["lanes_" + side] = re.findall(r"^\s*lanes_" + side + r"\[\d*\]\s*:\s*([0-9a-z_.]+)", body, re.M)
            e["lane_offsets_" + side] = [
                [float(v) for v in xy.split(",")[:2]]
                for xy in re.findall(r"^\s*lane_offsets_" + side + r"\[\d*\]\s*:\s*\(([^)]*)\)", body, re.M)]
        out[tok] = e
    return out


def _archive_stamp(game_dir: str) -> list:
    try:
        names = sorted(fn for fn in os.listdir(game_dir) if fn.lower().endswith(".scs"))
    except OSError:
        return []
    out = []
    for fn in names:
        st = os.stat(os.path.join(game_dir, fn))
        out.append([fn, st.st_size, int(st.st_mtime)])
    return out


def _export_stamp(dirpath: str) -> list:
    out = []
    for n in ("europe-roads.json", "europe-roadLooks.json", "europe-version.txt"):
        try:
            st = os.stat(os.path.join(dirpath, n))
            out.append([n, st.st_size, int(st.st_mtime)])
        except OSError:
            out.append([n, None, None])
    return out


def extract_game_defs(md: MapData, game_dir: str = GAME_DIR, dirpath: str = DATA_DIR) -> dict:
    """Read the game archives (read-only) and write `data/map/ets2bot-game-defs.json` (D):
      * looks: every `road_look` unit of the def archives (def.scs, dlc*.scs; text SII), with the fields
        the export drops (§2.4.2 "Road lanes": road_offset and the per-lane lane_offsets);
      * road_variants: per road item of the export, the sector file's (right, left) lane variant tokens
        where one is set ("" = the look's default lanes; §2.4.3 source 2), from base_map.scs and dlc*.scs.
        A road record is accepted only where its look token and start / end node uids equal the export's;
        roads_missing lists the export roads not found.
    Archives are taken in name order, the last one winning per path, as the export's parser does."""
    t_arch = _archive_stamp(game_dir)
    names = [a[0] for a in t_arch]
    skipped: dict = {"compression": {}}
    looks: dict[str, dict] = {}
    redefined: dict[str, int] = {}
    for _hsh, (fn, off, csz, comp, _size) in _latest(
            game_dir, [n for n in names if n == "def.scs" or n.startswith("dlc")], skipped).items():
        with open(os.path.join(game_dir, fn), "rb") as f:
            head = _hashfs_read(f, off, csz, comp, _HEAD)
            if head is None:
                skipped["compression"][str(comp)] = skipped["compression"].get(str(comp), 0) + 1
                continue
            h = head.lstrip(b"\xef\xbb\xbf")
            if not h or any(c < 9 or (13 < c < 32) for c in h[:32]):
                continue                               # binary entry (BSII, models, sector files, ...)
            data = _hashfs_read(f, off, csz, comp)
        if data is None or (b"road_look :" not in data and b"road_look:" not in data):
            continue
        for tok, e in _parse_road_looks(data.decode("utf-8", "replace")).items():
            if tok in looks and looks[tok] != e:
                redefined[tok] = redefined.get(tok, 0) + 1
            looks[tok] = e
    want = {r.uid: (r.look, r.a, r.b) for r in md.roads.values()}
    variants: dict[str, list[str]] = {}
    found: set[int] = set()
    n_sec = 0
    tag = struct.pack("<I", _ITEM_ROAD)
    files: dict = {}
    try:
        for _hsh, (fn, off, csz, comp, _size) in _latest(
                game_dir, [n for n in names if n == "base_map.scs" or n.startswith("dlc")], skipped).items():
            f = files.get(fn)
            if f is None:
                f = files[fn] = open(os.path.join(game_dir, fn), "rb")
            head = _hashfs_read(f, off, csz, comp, 4)
            if head is None:
                skipped["compression"][str(comp)] = skipped["compression"].get(str(comp), 0) + 1
                continue
            if len(head) < 4 or struct.unpack("<I", head)[0] != _SECTOR_VERSION:
                continue
            b = _hashfs_read(f, off, csz, comp)
            n_sec += 1
            p = b.find(tag)
            while 0 <= p and p + _ROAD_END <= len(b):
                w = want.get(struct.unpack_from("<Q", b, p + 4)[0])
                if w is not None:
                    look, rv, lv = struct.unpack_from("<QQQ", b, p + _ROAD_LOOK_AT)
                    sn, en = struct.unpack_from("<QQ", b, p + _ROAD_NODES_AT)
                    if sn == w[1] and en == w[2] and _token(look) == w[0]:
                        uid = struct.unpack_from("<Q", b, p + 4)[0]
                        found.add(uid)
                        v = [_token(rv), _token(lv)]
                        if v[0] or v[1]:
                            variants[f"{uid:x}"] = v
                        else:
                            variants.pop(f"{uid:x}", None)
                p = b.find(tag, p + 1)
    finally:
        for f in files.values():
            f.close()
    out = {"schema": _GAME_SCHEMA,
           "category": "D (game archives, read-only; docs/architecture.md sections 2.4.2, 2.4.3, 4)",
           "source": "ets2bot/lanegraph.py extract_game_defs", "game_dir": game_dir, "archives": t_arch,
           "export": _export_stamp(dirpath), "looks": looks, "looks_redefined": redefined,
           "road_variants": variants, "sector_files": n_sec, "roads_found": len(found),
           "roads_missing": sorted(f"{u:x}" for u in want if u not in found), "skipped": skipped}
    path = os.path.join(dirpath, _GAME_FILE)
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(out, f, indent=0, sort_keys=True)
        os.replace(tmp, path)
    except OSError:
        pass                                       # read-only data dir: the data stays in memory
    return out


def game_defs(md: MapData, dirpath: str = DATA_DIR, game_dir: str = GAME_DIR) -> dict:
    """The extracted game data (`extract_game_defs`), extracted again when the export or the archives
    changed. Without the game install, an existing file is used as it is."""
    path = os.path.join(dirpath, _GAME_FILE)
    try:
        with open(path, encoding="utf-8") as f:
            got = json.load(f)
        if got.get("schema") != _GAME_SCHEMA:
            got = None
    except (OSError, ValueError, AttributeError):
        got = None
    arch = _archive_stamp(game_dir)
    if got is not None and got.get("export") == _export_stamp(dirpath) and (not arch or got.get("archives") == arch):
        return got
    if not arch:
        if got is not None:
            return got
        raise FileNotFoundError(f"lanegraph: no {_GAME_FILE} in {dirpath!r} and no game archives in "
                                f"{game_dir!r} (set ETS2_GAME_DIR to the Euro Truck Simulator 2 install)")
    return extract_game_defs(md, game_dir, dirpath)


# ------------------------------------------------------------------ CityHash64 v1.0.3
# Python port of google/cityhash (Copyright (c) 2011 Google, Inc., MIT; see THIRD_PARTY.md)
_M64 = (1 << 64) - 1
_CK0, _CK1, _CK2, _CK3 = 0xc3a5c85c97cb3127, 0xb492b66fbe98f273, 0x9ae16a3b2f90404f, 0xc949d7c7509e6557
_CKMUL = 0x9ddfea08eb382d69


def _ch_f64(s: bytes, i: int) -> int:
    return int.from_bytes(s[i:i + 8], "little")


def _ch_f32(s: bytes, i: int) -> int:
    return int.from_bytes(s[i:i + 4], "little")


def _ch_rot(v: int, r: int) -> int:
    return v if r == 0 else ((v >> r) | (v << (64 - r))) & _M64


def _ch_smix(v: int) -> int:
    return (v ^ (v >> 47)) & _M64


def _ch_h16(u: int, v: int) -> int:
    a = ((u ^ v) * _CKMUL) & _M64
    a ^= a >> 47
    b = ((v ^ a) * _CKMUL) & _M64
    b ^= b >> 47
    return (b * _CKMUL) & _M64


def _ch_wh32(s: bytes, i: int, a: int, b: int) -> tuple[int, int]:
    w, x, y, z = _ch_f64(s, i), _ch_f64(s, i + 8), _ch_f64(s, i + 16), _ch_f64(s, i + 24)
    a = (a + w) & _M64
    b = _ch_rot((b + a + z) & _M64, 21)
    c = a
    a = (a + x + y) & _M64
    b = (b + _ch_rot(a, 44)) & _M64
    return (a + z) & _M64, (b + c) & _M64


def _city64(s: bytes) -> int:
    """CityHash64 of `s` as HashFS v2 path hashes use it (D: the archives' own entry hashes): v1.0.3 up to
    64 bytes, and the long-input loop shared by v1.0.x and v1.1 above. Every one of the 68,350 paths listed
    in def.scs is found under it; v1.1's short-input forms find none of locale.scs's directories."""
    n = len(s)
    if n <= 16:
        if n > 8:
            a, b = _ch_f64(s, 0), _ch_f64(s, n - 8)
            return _ch_h16(a, _ch_rot((b + n) & _M64, n)) ^ b
        if n >= 4:
            return _ch_h16((n + (_ch_f32(s, 0) << 3)) & _M64, _ch_f32(s, n - 4))
        if n > 0:
            y = (s[0] + (s[n >> 1] << 8)) & 0xFFFFFFFF
            z = (n + (s[n - 1] << 2)) & 0xFFFFFFFF
            return (_ch_smix(((y * _CK2) ^ (z * _CK3)) & _M64) * _CK2) & _M64
        return _CK2
    if n <= 32:
        a = (_ch_f64(s, 0) * _CK1) & _M64
        b = _ch_f64(s, 8)
        c = (_ch_f64(s, n - 8) * _CK2) & _M64
        d = (_ch_f64(s, n - 16) * _CK0) & _M64
        return _ch_h16((_ch_rot((a - b) & _M64, 43) + _ch_rot(c, 30) + d) & _M64,
                       (a + _ch_rot(b ^ _CK3, 20) - c + n) & _M64)
    if n <= 64:
        z = _ch_f64(s, 24)
        a = (_ch_f64(s, 0) + (n + _ch_f64(s, n - 16)) * _CK0) & _M64
        b = _ch_rot((a + z) & _M64, 52)
        c = _ch_rot(a, 37)
        a = (a + _ch_f64(s, 8)) & _M64
        c = (c + _ch_rot(a, 7)) & _M64
        a = (a + _ch_f64(s, 16)) & _M64
        vf, vs = (a + z) & _M64, (b + _ch_rot(a, 31) + c) & _M64
        a = (_ch_f64(s, 16) + _ch_f64(s, n - 32)) & _M64
        z = _ch_f64(s, n - 8)
        b = _ch_rot((a + z) & _M64, 52)
        c = _ch_rot(a, 37)
        a = (a + _ch_f64(s, n - 24)) & _M64
        c = (c + _ch_rot(a, 7)) & _M64
        a = (a + _ch_f64(s, n - 16)) & _M64
        wf, ws = (a + z) & _M64, (b + _ch_rot(a, 31) + c) & _M64
        r = _ch_smix(((vf + ws) * _CK2 + (wf + vs) * _CK0) & _M64)
        return (_ch_smix((r * _CK0 + vs) & _M64) * _CK2) & _M64
    x = _ch_f64(s, n - 40)
    y = (_ch_f64(s, n - 16) + _ch_f64(s, n - 56)) & _M64
    z = _ch_h16((_ch_f64(s, n - 48) + n) & _M64, _ch_f64(s, n - 24))
    v = _ch_wh32(s, n - 64, n, z)
    w = _ch_wh32(s, n - 32, (y + _CK1) & _M64, x)
    x = (x * _CK1 + _ch_f64(s, 0)) & _M64
    ln = (n - 1) & ~63
    i = 0
    while True:
        x = (_ch_rot((x + y + v[0] + _ch_f64(s, i + 8)) & _M64, 37) * _CK1) & _M64
        y = (_ch_rot((y + v[1] + _ch_f64(s, i + 48)) & _M64, 42) * _CK1) & _M64
        x ^= w[1]
        y = (y + v[0] + _ch_f64(s, i + 40)) & _M64
        z = (_ch_rot((z + w[0]) & _M64, 33) * _CK1) & _M64
        v = _ch_wh32(s, i, (v[1] * _CK1) & _M64, (x + w[0]) & _M64)
        w = _ch_wh32(s, i + 32, (z + w[1]) & _M64, (y + _ch_f64(s, i + 16)) & _M64)
        z, x = x, z
        i += 64
        ln -= 64
        if ln == 0:
            break
    return _ch_h16((_ch_h16(v[0], w[0]) + _ch_smix(y) * _CK1 + z) & _M64, (_ch_h16(v[1], w[1]) + x) & _M64)


# ------------------------------------------------------------------ mounted archives
def _hashfs_index(path: str) -> dict[int, tuple[bool, int, int, int, int]] | None:
    """Every entry of a HashFS v2 archive with PLAIN (0x80) or DIRECTORY (0x81) metadata: path hash ->
    (is directory, offset, compressed size, compression, size); None when not HashFS v2 / CityHash."""
    with open(path, "rb") as f:
        h = f.read(_HASHFS_HEADER.size)
        if len(h) < _HASHFS_HEADER.size:
            return None
        magic, ver, _salt, hm, n, ecsz, msz, mcsz, eoff, moff, _soff, _plat = _HASHFS_HEADER.unpack(h)
        if magic != b"SCS#" or ver != 2 or hm != b"CITY":
            return None

        def blob(off: int, csz: int, usz: int) -> bytes:
            f.seek(off)
            b = f.read(csz)
            return zlib.decompress(b) if csz != usz else b
        ent = blob(eoff, ecsz, 16 * n)
        meta = blob(moff, mcsz, msz)
    out = {}
    for i in range(n):
        hsh, midx, mcnt, flags, _sb = struct.unpack_from("<QIHBB", ent, 16 * i)
        for j in range(mcnt):
            hdr = struct.unpack_from("<I", meta, 4 * (midx + j))[0]
            if hdr >> 24 not in (0x80, 0x81):
                continue
            pci, size, _u, off16 = struct.unpack_from("<IIII", meta, 4 * (hdr & 0xFFFFFF))
            out[hsh] = (bool(flags & 1), off16 * 16, pci & 0x0FFFFFFF, (pci >> 28) & 0xF, size & 0x0FFFFFFF)
    return out


class _GameFS:
    """Read-only view of the game's archives, mounted in name order (the last archive wins per file path,
    as in `_latest`); a directory lists the union of its entries over the archives."""

    def __init__(self, game_dir: str = GAME_DIR, names: list[str] | None = None):
        self.game_dir = game_dir
        if names is None:
            names = [a[0] for a in _archive_stamp(game_dir)]
        self.names = []
        self.idx: dict[str, dict] = {}
        for fn in names:
            ix = _hashfs_index(os.path.join(game_dir, fn))
            if ix is not None:
                self.names.append(fn)
                self.idx[fn] = ix

    def _read(self, fn: str, rec) -> bytes | None:
        with open(os.path.join(self.game_dir, fn), "rb") as f:
            return _hashfs_read(f, rec[1], rec[2], rec[3])

    def listing(self, path: str) -> list[str]:
        """Entries of directory `path` (no leading or trailing '/'), subdirectories with a leading '/'."""
        h = _city64(path.strip("/").encode("utf-8"))
        out: dict[str, None] = {}
        for fn in self.names:
            rec = self.idx[fn].get(h)
            if rec is None or not rec[0]:
                continue
            b = self._read(fn, rec)
            if not b:
                continue
            cnt = struct.unpack_from("<I", b, 0)[0]
            p = 4 + cnt
            for ln in b[4:4 + cnt]:
                out[b[p:p + ln].decode("utf-8")] = None
                p += ln
        return list(out)

    def where(self, path: str) -> str | None:
        """The archive that serves file `path` (the last one holding it)."""
        h = _city64(path.strip("/").encode("utf-8"))
        hit = None
        for fn in self.names:
            rec = self.idx[fn].get(h)
            if rec is not None and not rec[0]:
                hit = fn
        return hit

    def read(self, path: str) -> bytes | None:
        fn = self.where(path)
        if fn is None:
            return None
        return self._read(fn, self.idx[fn][_city64(path.strip("/").encode("utf-8"))])

    def sii_text(self, path: str, _seen: frozenset = frozenset()) -> str | None:
        """SII text of `path` with its @include lines expanded in place (relative to the including file's
        directory; a leading '/' is the archive root), as the game's preprocessor reads it."""
        b = self.read(path)
        if b is None:
            return None
        t = b.decode("utf-8", "replace").lstrip("﻿")
        base = path.strip("/").rsplit("/", 1)[0] if "/" in path.strip("/") else ""

        def inc(m: re.Match) -> str:
            p = m.group(1)
            full = p.lstrip("/") if p.startswith("/") else (base + "/" + p if base else p)
            if full in _seen:
                return ""
            sub = self.sii_text(full, _seen | {path.strip("/")})
            return sub if sub is not None else ""
        return re.sub(r'^[ \t]*@include[ \t]+"([^"]+)"[ \t]*$', inc, t, flags=re.M)


# ------------------------------------------------------------------ SII text
def _sii_unquote(s: str) -> str:
    """A quoted SII string's value: C escapes, \\xNN bytes decoded as UTF-8."""
    out = bytearray()
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == "\\" and i + 1 < len(s):
            nx = s[i + 1]
            if nx == "x" and i + 3 < len(s) + 0 and re.fullmatch(r"[0-9a-fA-F]{2}", s[i + 2:i + 4]):
                out.append(int(s[i + 2:i + 4], 16))
                i += 4
                continue
            out += {"n": b"\n", "t": b"\t", "r": b"\r"}.get(nx, nx.encode("utf-8"))
            i += 2
            continue
        out += ch.encode("utf-8")
        i += 1
    return out.decode("utf-8", "replace")


_SII_VALUE = re.compile(r'^\s*([A-Za-z_][A-Za-z0-9_]*)(\[\d*\])?\s*:\s*(?:"((?:[^"\\]|\\.)*)"|([^\s#"]+))')
_SII_UNIT = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*:\s*([A-Za-z0-9_.]+)\s*(\{)?\s*(?:#.*|//.*)?$")


def _sii_units(text: str) -> list[tuple[str, str, dict[str, list[str]]]]:
    """(unit type, unit name, attribute -> values in order) of every unit in a SII text (arrays keep every
    `name[]:` value; comments after '#' or '//' outside strings are dropped)."""
    out = []
    cur = None
    pending = None
    for line in text.replace("\r", "").split("\n"):
        s = line.strip()
        if not s or s.startswith("#") or s.startswith("//"):
            continue
        if cur is None:
            m = _SII_UNIT.match(line)
            if m and m.group(1) != "SiiNunit":
                pending = (m.group(1), m.group(2))
                if m.group(3):
                    cur, pending = (pending[0], pending[1], {}), None
                continue
            if s == "{" and pending is not None:
                cur, pending = (pending[0], pending[1], {}), None
            continue
        if s.startswith("}"):
            out.append(cur)
            cur = None
            continue
        m = _SII_VALUE.match(line)
        if m:
            v = _sii_unquote(m.group(3)) if m.group(3) is not None else m.group(4)
            cur[2].setdefault(m.group(1), []).append(v)
    return out


# ------------------------------------------------------------------ UI language and localised names
NAMES_SCHEMA = "ets2bot.game_names/1"


def game_home_dir() -> str:
    """The game's user directory (config.cfg, game.log.txt): $ETS2_HOME_DIR, else "Euro Truck Simulator 2" in
    the user's Documents folder (D: where the game writes them; the shell's CSIDL_PERSONAL folder)."""
    env = os.environ.get("ETS2_HOME_DIR")
    if env:
        return env
    docs = None
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0:      # 5 = CSIDL_PERSONAL
            docs = buf.value
    except (AttributeError, OSError):
        docs = None
    return os.path.join(docs or os.path.expanduser("~/Documents"), "Euro Truck Simulator 2")


def ui_language(home: str | None = None) -> tuple[str | None, str]:
    """(language, source): the UI language the game runs in (D). The last "Selected language: <lang>" line of
    game.log.txt (what the game chose at its last start), else `uset g_lang "<lang>"` in config.cfg (the
    setting), else (None, "none")."""
    home = home or game_home_dir()
    try:
        with open(os.path.join(home, "game.log.txt"), encoding="utf-8", errors="replace") as f:
            hits = re.findall(r"Selected language:\s*([A-Za-z_]+)", f.read())
        if hits:
            return hits[-1], "game.log.txt"
    except OSError:
        pass
    try:
        with open(os.path.join(home, "config.cfg"), encoding="utf-8", errors="replace") as f:
            hits = re.findall(r'^\s*uset\s+g_lang\s+"([A-Za-z_]+)"', f.read(), re.M)
        if hits:
            return hits[-1], "config.cfg"
    except OSError:
        pass
    return None, "none"


def _resolve_loc(s: str | None, keys: dict[str, str], _seen: frozenset = frozenset()) -> str | None:
    """A string with its @@key@@ references replaced by the locale's values (recursively); None when a
    referenced key is missing or circular."""
    if s is None:
        return None
    out = []
    p = 0
    for m in re.finditer(r"@@([^@]+)@@", s):
        k = m.group(1)
        if k in _seen or k not in keys:
            return None
        v = _resolve_loc(keys[k], keys, _seen | {k})
        if v is None:
            return None
        out.append(s[p:m.start()])
        out.append(v)
        p = m.end()
    out.append(s[p:])
    return "".join(out)


def extract_game_names(lang: str | None = None, game_dir: str = GAME_DIR, dirpath: str = DATA_DIR) -> dict:
    """Read the game archives (read-only) and write data/map/ets2bot-names-<lang>.json (D, §3.4 "Names to
    companies", rd21): every city, country and company the game defines, with the name its UI shows in
    `lang` (default: `ui_language()`).
      * locale: locale/<lang>/local.sii, then local.*.sii in name order, @include expanded; the
        localization_db key[] / val[] pairs, a later key replacing an earlier one;
      * defs: def/city.sii, def/country.sii, def/company.sii, then each def/<base>.*.sii in name order (the
        DLC files), @include expanded; units city_data (city_name, city_name_localized, short_city_name,
        short_city_name_localized, country: a token, lower-cased as tokens are), country_data (name,
        name_localized, country_code), company_permanent (name);
      * display: the *_localized string with its @@key@@ references resolved in the locale, else the plain
        name; a city has its full and its short display (the job list shows the short one: "法兰克福(D)"
        for frankfurt, whose full name is 美因河畔法兰克福; M, data/run.log quick-job lines) (companies have no localised name in the game's data: every company_permanent `name` is a
        literal); a city or country whose key is missing is listed in `unresolved` and keeps display None."""
    if lang is None:
        lang, lang_src = ui_language()
        if lang is None:
            raise ValueError("no UI language: give lang, or set ETS2_HOME_DIR to the game's user directory")
    else:
        lang_src = "argument"
    fs = _GameFS(game_dir)
    loc_dir = f"locale/{lang}"
    loc_files = [f"{loc_dir}/local.sii"] + sorted(
        f"{loc_dir}/{e}" for e in fs.listing(loc_dir) if re.fullmatch(r"local\..+\.sii", e))
    keys: dict[str, str] = {}
    replaced = 0
    loc_used = []
    for p in loc_files:
        t = fs.sii_text(p)
        if t is None:
            continue
        loc_used.append([p, fs.where(p)])
        for typ, _name, f in _sii_units(t):
            if typ != "localization_db":
                continue
            for k, v in zip(f.get("key", []), f.get("val", [])):
                if k in keys and keys[k] != v:
                    replaced += 1
                keys[k] = v
    if not keys:
        raise ValueError(f"no localization_db keys for language {lang!r} in {game_dir}")
    def_root = fs.listing("def")
    units: dict[str, dict[str, dict]] = {"city_data": {}, "country_data": {}, "company_permanent": {}}
    redefined: dict[str, int] = {}
    def_used = []
    for base in ("city", "country", "company"):
        files = [f"def/{base}.sii"] + sorted(f"def/{e}" for e in def_root if re.fullmatch(base + r"\..+\.sii", e))
        for p in files:
            t = fs.sii_text(p)
            if t is None:
                continue
            def_used.append([p, fs.where(p)])
            for typ, name, f in _sii_units(t):
                if typ in units:
                    if name in units[typ] and units[typ][name] != f:
                        redefined[name] = redefined.get(name, 0) + 1
                    units[typ][name] = f

    def one(f: dict, k: str) -> str | None:
        v = f.get(k)
        return v[-1] if v else None
    unresolved: dict[str, str] = {}
    countries = {}
    for name, f in units["country_data"].items():
        tok = name.split(".")[-1]
        loc = one(f, "name_localized")
        disp = _resolve_loc(loc, keys) if loc else one(f, "name")
        if loc and disp is None:
            unresolved[name] = loc
        countries[tok] = {"name": one(f, "name"), "display": disp, "code": one(f, "country_code")}
    cities = {}
    for name, f in units["city_data"].items():
        tok = name.split(".", 1)[1] if "." in name else name
        e = {}
        for fld, out_k in (("city_name", "display"), ("short_city_name", "short_display")):
            loc = one(f, fld + "_localized")
            e[out_k] = _resolve_loc(loc, keys) if loc else one(f, fld)
            if loc and e[out_k] is None:
                unresolved[name + ("" if fld == "city_name" else ".short")] = loc
        c = one(f, "country")
        cities[tok] = {"name": one(f, "city_name"), "display": e["display"], "short_name": one(f, "short_city_name"),
                       "short_display": e["short_display"], "country": c.lower() if c else None}
    companies = {}
    for name, f in units["company_permanent"].items():
        tok = name.split(".")[-1]
        nm = one(f, "name")
        disp = _resolve_loc(nm, keys) if nm and "@@" in nm else nm
        if nm and disp is None:
            unresolved[name] = nm
        companies[tok] = {"name": nm, "display": disp}
    out = {"schema": NAMES_SCHEMA, "lang": lang, "lang_source": lang_src, "game_dir": game_dir,
           "archives": _archive_stamp(game_dir), "source": "D: the game archives, read-only (lanegraph._GameFS)",
           "locale_files": loc_used, "locale_keys": len(keys), "locale_keys_replaced": replaced,
           "def_files": def_used, "redefined": redefined, "unresolved": unresolved,
           "countries": countries, "cities": cities, "companies": companies}
    os.makedirs(dirpath, exist_ok=True)
    with open(os.path.join(dirpath, f"ets2bot-names-{lang}.json"), "w", encoding="utf-8") as fo:
        json.dump(out, fo, ensure_ascii=False, indent=1)
    return out


_NAMES: dict = {}


def game_names(lang: str | None = None, game_dir: str = GAME_DIR, dirpath: str = DATA_DIR) -> dict:
    """The extract_game_names table for `lang` (default: ui_language()), read from data/map when its archive
    stamp equals the game directory's, else extracted again."""
    if lang is None:
        lang = ui_language()[0]
        if lang is None:
            raise ValueError("no UI language: give lang, or set ETS2_HOME_DIR to the game's user directory")
    k = (lang, game_dir, dirpath)
    stamp = _archive_stamp(game_dir)
    got = _NAMES.get(k)
    if got is not None and (not stamp or got["archives"] == stamp):
        return got
    p = os.path.join(dirpath, f"ets2bot-names-{lang}.json")
    try:
        with open(p, encoding="utf-8") as f:
            got = json.load(f)
        if got.get("schema") != NAMES_SCHEMA or (stamp and got.get("archives") != stamp):
            got = None
    except (OSError, ValueError):
        got = None
    if got is None:
        got = extract_game_names(lang, game_dir, dirpath)
    _NAMES[k] = got
    return got


_UNITS: dict = {}


def country_imperial(game_dir: str = GAME_DIR) -> dict[str, bool]:
    """§2.4.3 OF34: {country token: imperial_units} from the game's country definitions (D:
    def/country/<token>.sui `country_data : country.data.<token>`, field `imperial_units: true`; read-only,
    the archives in name order, the last one winning per path). Only uk sets it in the installed game.
    {} without the game install (the caller then reads km/h, the lower reading). Read once per process and
    game dir (rd31: the archive stamp costs ~14 ms per stat, and the archives do not change under a running
    process; a game update is read by the next process)."""
    got = _UNITS.get(game_dir)
    if got is not None:
        return got[1]
    stamp = _archive_stamp(game_dir) if os.path.isdir(game_dir) else []
    out: dict[str, bool] = {}
    if stamp:
        fs = _GameFS(game_dir)
        for nm in fs.listing("def/country"):
            if not nm.endswith(".sui"):
                continue
            data = fs.read("def/country/" + nm)
            if data is None:
                continue
            for typ, name, f in _sii_units(data.decode("utf-8", "replace")):
                if typ == "country_data" and name.startswith("country.data."):
                    out[name[len("country.data."):]] = (f.get("imperial_units") or ["false"])[-1] == "true"
    _UNITS[game_dir] = (stamp, out)
    return out


@dataclass(frozen=True)
class StepBand:
    """§2.3.4 "Look-change steps" lane band of a road lane stretch (`LaneGraph.step_band`). mode: "own"
    (rd15: the lane's own band; centre = the points, width = W), "widened" (rd19: widened into same-direction
    neighbours; publish centre / width / e_map on the LaneSpan), "none" (no band: route around the item or
    route_infeasible). x_in / x_out: widening (m) per point towards lane k - 1 / k + 1; delta: hull width Δ
    per point; shortfall: max of B_req - (W - Δ) (<= 0: the own lane suffices; -inf without steps)."""
    mode: str
    centre: np.ndarray
    width: np.ndarray
    e_map: float
    x_in: np.ndarray
    x_out: np.ndarray
    delta: np.ndarray
    shortfall: float
    e_res: float


# =====================================================================================================
# lane graph
# =====================================================================================================

# §2.4.3: lane type token -> speed-limit class of europe-countries.json `truckSpeedLimits` (D)
_CLASS_OF_TOKEN = (("traffic_lane.road.motorway", "motorway"), ("traffic_lane.road.expressway", "expressway"),
                   ("traffic_lane.road.local", "localRoad"), ("traffic_lane.no_vehicles", "localRoad"))
#   (no_vehicles: speed_class local_road in the game's def/world/traffic_lane.sii, D)
# lane tokens a truck may use (D: def/world/traffic_lane.sii). Rails (speed_class rail_train / rail_tram) are
# not roads. "no_vehicles" is a private-area road, not a closed one: traffic_rule.private_area plus the
# spawn rule s_cust_r, whose additional rule s_truck_r spawns trucks there; speed_class local_road. Company
# yards reach the road network through them (rd21: 282 yards had no road gate without them).
_TRUCK_TOKEN_PREFIX = ("traffic_lane.road", "traffic_lane.slow_road", "traffic_lane.no_vehicles")
# navCurve trafficRules that exclude this vehicle (D: rule names of the SCS map; a semitrailer truck is
# neither a tram, a bus, a car, nor an escorted special transport)
TRUCK_FORBIDDEN_RULES = frozenset({"rail_tram", "no_trucks", "car_only", "buses_only", "tr_bus_only",
                                   "escort_only"})


def token_class(tok: str) -> str | None:
    for pre, cls in _CLASS_OF_TOKEN:
        if tok.startswith(pre):
            return cls
    return None


class LaneGraph:
    """Lane-level view of one MapData. Build with `lane_graph(md)` (cached per MapData)."""

    def __init__(self, md: MapData, dirpath: str = DATA_DIR, use_cache: bool = True) -> None:
        self.md = md
        self.dirpath = dirpath
        cache = os.path.join(dirpath, _CACHE)
        gd = game_defs(md, dirpath)
        stamp = (_stamp(dirpath), repr((gd.get("archives"), gd.get("export"), len(gd.get("looks") or {}),
                                        len(gd.get("road_variants") or {}))))
        st = None
        if use_cache and os.path.exists(cache):
            try:
                with open(cache, "rb") as f:
                    got = pickle.load(f)
                if got.get("stamp") == stamp:
                    st = got
            except (OSError, pickle.UnpicklingError, EOFError, AttributeError):
                st = None
        if st is None:
            st = _load_extras(dirpath)
            st["stamp"] = stamp
            st["game_looks"] = gd.get("looks") or {}
            st["road_variants"] = {int(k, 16): tuple(v) for k, v in (gd.get("road_variants") or {}).items()}
            st["roads_missing"] = frozenset(int(k, 16) for k in gd.get("roads_missing") or ())
            self._x = st
            self._node_plan = st["node_plan"]
            st["item_country"] = self._build_item_country()
            st["lht"] = self._measure_lht(st["item_country"])
            (st["shift_index"], st["shift_data"], st["resid_data"], st["base_shift"],
             st["lane_shift_table"], st["formula_shift"], st["hull"]) = self._build_shifts(st["item_country"],
                                                                                         st["lht"])
            self._shift_index, self._base_shift = st["shift_index"], st["base_shift"]
            self.item_country, self.lht, self.looks = st["item_country"], st["lht"], st["looks"]
            self._folded = {}
            st["folded"], rows = self._build_folded()
            st["lane_shift_table"]["folded"] = {
                "rule": "docs/architecture.md 2.4.2 Folded lanes: 1 - kappa d - (W/2)|kappa| <= 0 at a curvature extremum "
                        "(the lane is no regular curve, or its own radius <= W/2); left out of the lane graph. "
                        "kappa_extreme: the extremum where that expression is least; lane_radius_m there",
                "lanes": rows, "counts": {"lanes": len(rows), "truck_lanes": sum(1 for r in rows if r["truck"]),
                                          "roads": len({r["road"] for r in rows})}}
            st["lane_shift_table"]["stamp"] = repr(stamp)
            self._write_shift_table(st["lane_shift_table"])
            if use_cache:
                tmp = f"{cache}.{os.getpid()}.tmp"
                try:
                    with open(tmp, "wb") as f:
                        pickle.dump(st, f, protocol=pickle.HIGHEST_PROTOCOL)
                    os.replace(tmp, cache)
                except OSError:                    # another process holds the cache open (Windows): this
                    try:                           # build stays in memory, the next one writes it
                        os.remove(tmp)
                    except OSError:
                        pass
        self._x = st
        self.descs: dict[str, _Desc] = st["descs"]
        self.looks: dict[str, dict] = st["looks"]
        self.countries: dict[int, dict] = st["countries"]
        self.city_areas: list[tuple] = st["areas"]
        self.item_country: dict[int, int] = st["item_country"]
        self.lht: frozenset[int] = st["lht"]
        self._shift_index: dict[int, int] = st["shift_index"]
        self._shift_data: np.ndarray = st["shift_data"]
        self._resid_data: np.ndarray = st["resid_data"]
        self._base_shift: np.ndarray = st["base_shift"]
        self._formula_data: np.ndarray = st["formula_shift"]
        self._hull_data: np.ndarray = st["hull"]
        self._folded: dict[int, frozenset[int]] = st["folded"]
        self._node_plan: np.ndarray = st["node_plan"]
        self.road_variants: dict[int, tuple[str, str]] = st["road_variants"]
        self.roads_missing: frozenset[int] = st["roads_missing"]
        if not os.path.exists(os.path.join(dirpath, _SHIFT_TABLE)):
            self._write_shift_table(st["lane_shift_table"])
        self._branches: dict[str, list[PrefabBranch]] = {}
        self._cycles: dict[str, frozenset[int]] = {}
        self._islands: dict[str, "Island"] = {}
        self._polys: dict[int, list[np.ndarray]] = {}
        self._jsurf: dict[str, _JunctionToken] = {}      # rd50 junction surface per description (prefab space)

    def _write_shift_table(self, table: dict) -> None:
        """Persist the measured lane-shift table (D) next to the map files, atomically."""
        path = os.path.join(self.dirpath, _SHIFT_TABLE)
        try:
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(table, f, indent=1, sort_keys=True)
            os.replace(tmp, path)
        except OSError:
            pass                                   # read-only data dir: the table stays in memory

    # ------------------------------------------------------------------ countries / handedness
    def _node_country(self, uid: int) -> tuple[int, int]:
        nc = self._x["ncountry"]
        i = int(np.searchsorted(nc["uid"], np.uint64(uid)))
        if i < len(nc["uid"]) and int(nc["uid"][i]) == uid:
            return int(nc["fwd"][i]), int(nc["bwd"][i])
        return 0, 0

    def _build_item_country(self) -> dict[int, int]:
        """Country id per road / prefab: the node country on the item's side; items the map leaves at 0
        get the country of the nearest (in item hops) item that has one (borders are nodes)."""
        md = self.md
        out: dict[int, int] = {}
        side: dict[int, list[int]] = {}
        for n in md.nodes.values():
            f, b = self._node_country(n.uid)
            if n.fwd:
                side.setdefault(n.fwd, []).append(f)
            if n.bwd:
                side.setdefault(n.bwd, []).append(b)
        for it, cs in side.items():
            cs = [c for c in cs if c]
            if cs:
                out[it] = max(set(cs), key=cs.count)
        q = deque(out)
        while q:
            it = q.popleft()
            c = out[it]
            for nu in self._item_nodes(it):
                n = md.nodes.get(nu)
                if n is None:
                    continue
                for nb in (n.fwd, n.bwd):
                    if nb and nb not in out and (nb in md.roads or nb in md.prefabs):
                        out[nb] = c
                        q.append(nb)
        return out

    def _item_nodes(self, it: int) -> list[int]:
        md = self.md
        if it in md.roads:
            r = md.roads[it]
            return [r.a, r.b]
        if it in md.prefabs:
            return list(md.prefabs[it].nodes)
        return []

    def _measure_lht(self, item_country: dict[int, int]) -> frozenset[int]:
        """Countries whose prefab nodes carry their input lanes on the LEFT of travel (majority vote
        over every prefab node with both input and output lanes): left-hand traffic, from map data."""
        md = self.md
        votes: dict[int, list[int]] = {}
        for pf in md.prefabs.values():
            d = self._x["descs"].get(pf.token)
            if d is None:
                continue
            c = item_country.get(pf.uid, 0)
            for di in range(len(d.inputs)):
                if not d.inputs[di] or not d.outputs[di]:
                    continue
                p_in, p_out = d.cs[d.inputs[di][0]], d.ce[d.outputs[di][0]]
                r = d.crs[d.inputs[di][0]]
                lat = float((p_in - p_out) @ np.array([-math.sin(r), math.cos(r)]))
                votes.setdefault(c, [0, 0])[0 if lat > 0 else 1] += 1
        return frozenset(c for c, (rv, lv) in votes.items() if c and lv > rv)

    def is_lht(self, item: int) -> bool:
        return self.item_country.get(item, 0) in self.lht

    def traffic_side(self, item: int) -> TrafficSide:
        """§2.4.5 near side of an item: "left" iff its country is measured left-hand, else "right" (D)."""
        return "left" if self.is_lht(item) else "right"

    def country(self, item: int) -> int:
        return self.item_country.get(item, 0)

    # ------------------------------------------------------------------ road lanes
    def lane_count(self, road_uid: int, forward: bool) -> int:
        return self.md.lane_counts(self.md.roads[road_uid], forward)

    def lane_tokens(self, road_uid: int, forward: bool) -> tuple[str, ...]:
        lk = self.looks.get(self.md.roads[road_uid].look)
        if lk is None:
            return ()
        return lk["right"] if forward else lk["left"]

    def truck_lanes(self, road_uid: int, forward: bool) -> list[int]:
        """Lane indices of the lane graph: the look token is a road lane (`_TRUCK_TOKEN_PREFIX`: not rail;
        private-area no_vehicles lanes included) and the lane is not folded (`folded`, §2.4.2)."""
        bad = self._folded.get((road_uid << 1) | int(forward), ())
        return [k for k, t in enumerate(self.lane_tokens(road_uid, forward))
                if t.startswith(_TRUCK_TOKEN_PREFIX) and k not in bad]

    def folded(self, road_uid: int, forward: bool) -> frozenset[int]:
        """§2.4.2 folded lanes of a road direction (any lane token): left out of `truck_lanes`."""
        return self._folded.get((road_uid << 1) | int(forward), frozenset())

    def road_variant(self, road_uid: int, forward: bool) -> str | None:
        """§2.4.3 source 2: the sector file's lane variant token of the road for this travel direction
        (right lanes = forward); "" = the look's default lanes; None when the sector files were not read
        for this road (`extract_game_defs`)."""
        if road_uid in self.roads_missing or road_uid not in self.md.roads:
            return None
        v = self.road_variants.get(road_uid)
        return "" if v is None else v[0 if forward else 1]

    def shoulders(self, road_uid: int, forward: bool) -> tuple[float, float]:
        """(left, right) shoulder space of the look for this travel direction (m; §2.3.4 emergency only)."""
        lk = self.looks.get(self.md.roads[road_uid].look)
        if lk is None:
            return 0.0, 0.0
        return (lk["shoulder_left"], lk["shoulder_right"]) if forward else (lk["shoulder_right"], lk["shoulder_left"])

    def near_shoulder(self, road_uid: int, forward: bool) -> float:
        """Width (m) of the near-side shoulder for this travel direction (§2.4.5 rule 8): the look's
        shoulderSpace on the near side (right of travel in right-hand traffic, left in left-hand)."""
        left, right = self.shoulders(road_uid, forward)
        return left if self.is_lht(road_uid) else right

    def near_shoulder_band(self, road_uid: int, forward: bool, step: float = _ROAD_STEP):
        """(centre polyline, width, unit tangents) of the near-side shoulder strip: beyond the near-most
        lane (the highest index; lane 0 is at the divider) by W/2 + width/2 on the near side. None when
        the look has no near-side shoulder or no lane in this direction."""
        n = self.lane_count(road_uid, forward)
        w = self.near_shoulder(road_uid, forward)
        if n <= 0 or w <= 0:
            return None
        pts, t = self.road_lane_tan(road_uid, forward, n - 1, step)
        sg = -1.0 if self.is_lht(road_uid) else 1.0
        nrm = np.stack([-t[:, 1], t[:, 0]], axis=1)
        return pts + sg * (W / 2.0 + w / 2.0) * nrm, w, t

    def nominal_offset(self, road: Road, forward: bool, lane: int, lht: bool | None = None) -> float:
        """Right offset of a lane centre from the road centre line: mapdata.lane_offset, mirrored for
        left-hand traffic (lane 0 stays nearest the divider)."""
        if lht is None:
            lht = self.is_lht(road.uid)
        o = self.md.lane_offset(road, forward, lane)
        return -o if lht else o

    def _travel_dirs(self, road: Road, forward: bool) -> tuple[np.ndarray, np.ndarray, int, int]:
        md = self.md
        a, b = md.nodes[road.a], md.nodes[road.b]
        ta = np.array([math.cos(a.r), math.sin(a.r)])
        tb = np.array([math.cos(b.r), math.sin(b.r)])
        if forward:
            return ta, tb, a.uid, b.uid
        return -tb, -ta, b.uid, a.uid

    def _formula_shift(self, road: Road, forward: bool, n: int) -> np.ndarray | None:
        """§2.4.2 "Road lanes" (decision): outward shift (m) of each lane centre from the look
        rule (`mapdata.lane_offset`) to the road-look definition of the game (D, `game_defs`):
          two-way look: lane k of a side (0 nearest the divider) at road_offset + (k + 1/2) W +
            lane_offsets[k].x from the road curve;
          one-way look: the export's one-way placement (lane boundary on the curve, ceil(n/2) lanes left
            of it; mapdata, measured on ~3000 one-way roads) moved by lane_offsets[k].x. P2's check on the
            prefab lane ends: 163 of 168 one-way lanes within 0.01 m (road_offset does not enter: it is 0
            on every one-way look but one, blkw1ow, whose lane the plain rule already places).
        None when the game has no definition of the look or its lane lists differ from the export's."""
        md = self.md
        lk = md.looks.get(road.look)
        d = self._x["game_looks"].get(road.look)
        if lk is None or d is None:
            return None
        side = "right" if forward else "left"
        if len(d["lanes_" + side]) != n or len(d["lanes_left"]) != len(lk.left) \
                or len(d["lanes_right"]) != len(lk.right):
            return None
        lo = d["lane_offsets_" + side]
        lx = np.array([lo[k][0] if k < len(lo) else 0.0 for k in range(n)])
        rule = np.array([md.lane_offset(road, forward, k) for k in range(n)])
        if not (lk.left and lk.right):
            return lx
        return d["road_offset"] + (np.arange(n) + 0.5) * W + lx - rule

    def _build_shifts(self, item_country: dict[int, int], lht: frozenset[int]):
        """Road lane centres (§2.4.2 "Road lanes", decision) and the measured evidence.

        1. Samples (D, evidence): at every road end attached to a prefab node whose lane list for our travel
           direction (inputLanes when travelling into the prefab, outputLanes when leaving it) has the road's
           lane count, lane k is paired with rank k (both divider-first, §2.4.2). The sample is the outward
           lateral offset (prefab lane end - look-rule lane end) . u, with u the right of travel (the left in
           left-hand traffic). Median per (look, direction, lane) and per look (table "looks").
        2. Look lane (the item's own lane curve): the road-look formula of the game (`_formula_shift`), along
           the exact normal over the whole road. Where the game has no definition of the look, the measured
           median of 1. (look median, else 0 = the rule); such looks are listed ("formula.fallback_looks").
           Per (look, direction, lane) the median residual of the prefab lane ends against it is kept
           ("formula.lanes"); lanes beyond `_FORMULA_CHECK` are listed ("formula.outside_tolerance").
        3. Look-change steps (§2.3.4 "Look-change steps", OF23): at a road-road node with equal lane counts
           whose two look lanes differ by Δ (D) with res32 < |Δ| < W - 2 res32 (the lanes pair and the join is
           continued by 5.), where the game moves the lane is not in the map. Until it is measured, the true
           centre at the join is taken to lie between the two looks' lanes: the evidence kept per end is
           [min(0, Δ), max(0, Δ)] at a step end (outward from its own look lane; -Δ on the next item) and
           [0, 0] at an end without a step. `hull_ends` applies rd22: the full hull of every look involved
           over the whole item. The lane centreline is the look lane with the midpoint snap of 5. at the step
           join; the lateral target is the full hull's midpoint along the item (`step_centre`), with e_map
           Δ/2 plus the formula residual (`step_centre_profile`). Listed in "formula.steps".
        4. Residual (snapping) at prefab ends: exact at prefab ends with a matching count (prefab lane end -
           reference end), 0 at other ends, blended linearly in arclength along the road. Applied only where
           the prefab lane end lies inside the lane's own paved band, |residual| < W/2: the blend then never
           moves the lane out of its band (a convex combination of the two end residuals). A larger residual
           leaves the road's paved cross-section, or (>= W) pairs another lane (wrong-handed prefab variant,
           lane layout off the road): left as mapped, listed in "joins_not_continued".
        5. Continuity at road-road nodes with equal counts: where the two reference ends differ (a look-change
           step of 3., a look without a definition), both ends move to their midpoint under the same condition
           (each end moves < W/2).
        Returns (index, totals (N,4): displacement from the look rule at start / end, residuals (N,4),
        reference outward shift (N,), table, look-lane outward shift (N,), hull (N,4): outward (lo, hi) at
        the start and at the end of travel, relative to the look lane)."""
        md = self.md
        descs = self._x["descs"]

        def right(t):
            return np.array([-t[1], t[0]])

        info = {}      # (road, fwd) -> (n, t0, t1, n0, n1, rule starts (n,2), rule ends (n,2), lht, look)
        for r in md.roads.values():
            if r.a not in md.nodes or r.b not in md.nodes or r.a == r.b:
                continue
            lh = item_country.get(r.uid, 0) in lht
            for fw in (True, False):
                n = md.lane_counts(r, fw)
                if n <= 0:
                    continue
                t0, t1, n0, n1 = self._travel_dirs(r, fw)
                o = np.array([(-1.0 if lh else 1.0) * md.lane_offset(r, fw, k) for k in range(n)])
                p0 = np.array([md.nodes[n0].x, md.nodes[n0].y])
                p1 = np.array([md.nodes[n1].x, md.nodes[n1].y])
                info[(r.uid, fw)] = (n, t0, t1, n0, n1, p0 + o[:, None] * right(t0)[None],
                                     p1 + o[:, None] * right(t1)[None], lh, r.look)
        # 1. samples at prefab ends
        attach: dict[tuple, np.ndarray] = {}
        attach_opp: dict[tuple, tuple] = {}
        lane_s: dict[tuple, list[float]] = {}
        look_s: dict[str, list[float]] = {}
        for (ru, fw), (n, t0, t1, n0, n1, s_pts, e_pts, lh, look) in info.items():
            for e, nu, pts, t in ((0, n0, s_pts, t0), (1, n1, e_pts, t1)):
                node = md.nodes[nu]
                other = node.bwd if node.fwd == ru else node.fwd
                pf = md.prefabs.get(other)
                if pf is None:
                    continue
                d = descs.get(pf.token)
                if d is None:
                    continue
                di = md.prefab_node_index(pf, nu)
                if di < 0 or di >= len(d.inputs):
                    continue
                lanes = d.inputs[di] if e == 1 else d.outputs[di]
                if len(lanes) != n:
                    continue
                ends = md.prefab_xform(pf)((d.cs if e == 1 else d.ce)[list(lanes)])
                attach[(ru, fw, e)] = ends
                opp = d.outputs[di] if e == 1 else d.inputs[di]
                attach_opp[(ru, fw, e)] = (md.prefab_xform(pf)((d.ce if e == 1 else d.cs)[list(opp)])
                                           if opp else np.zeros((0, 2)), pf.token)
                u = right(t) * (-1.0 if lh else 1.0)
                for k in range(n):
                    v = float((ends[k] - pts[k]) @ u)
                    lane_s.setdefault((look, fw, k), []).append(v)
                    look_s.setdefault(look, []).append(v)
        lane_med = {key: float(np.median(v)) for key, v in lane_s.items()}
        look_med = {key: float(np.median(v)) for key, v in look_s.items()}
        table = {"schema": "ets2bot.lane_shift/2",
                 "category": "D (map data: the game's prefab lane ends and road-look definitions; "
                             "docs/architecture.md section 4)",
                 "definition": "looks: outward lateral offset (m) of the prefab navCurve lane end from the "
                               "look-rule lane end (MapData.lane_offset, mirrored for left-hand traffic) at "
                               "every road end attached to a prefab node whose lane list for that travel "
                               "direction has the road's lane count; lane k paired with rank k (divider-"
                               "first); outward = right of travel (left in left-hand traffic)",
                 "statistic": "median (quartiles and sample count kept)",
                 "applied": "lane centre = the road-look formula of the game (two-way: road_offset + "
                            "(k + 1/2) W + lane_offsets[k].x; one-way: the export's one-way rule + "
                            "lane_offsets[k].x), along the whole road; plus the exact snapping residual at "
                            "prefab ends and the midpoint of the two look lanes at look-change steps, blended "
                            "linearly in arclength (docs/architecture.md 2.4.2, 2.3.4)",
                 "source": "ets2bot/lanegraph.py LaneGraph._build_shifts over data/map/europe-*.json and "
                           "data/map/" + _GAME_FILE,
                 "looks": {}}
        one_way: dict[str, bool] = {}
        for (ru, fw), rec in info.items():
            r = md.roads[ru]
            one_way[rec[8]] = not (md.lane_counts(r, True) and md.lane_counts(r, False))
        lanes_of: dict[str, list[tuple]] = {}
        for key in lane_s:
            lanes_of.setdefault(key[0], []).append(key)
        for look in sorted(one_way):
            v = look_s.get(look, [])
            ent: dict = {"n": len(v), "one_way": one_way[look]}
            if v:
                ent["shift_m"] = look_med[look]
                ent["quartiles_m"] = [float(np.percentile(v, 25)), float(np.percentile(v, 75))]
            ent["lanes"] = {f"{'f' if fw else 'b'}{k}": [lane_med[(lk, fw, k)], len(lane_s[(lk, fw, k)])]
                            for (lk, fw, k) in sorted(lanes_of.get(look, []), key=lambda x: (not x[1], x[2]))}
            table["looks"][look] = ent
        # 2. look lanes: the game's road-look formula
        flane: dict[tuple, np.ndarray] = {}
        fallback: dict[str, int] = {}
        for (ru, fw), rec in info.items():
            n, look = rec[0], rec[8]
            fs = self._formula_shift(md.roads[ru], fw, n)
            if fs is None:
                fs = np.array([lane_med.get((look, fw, k), look_med.get(look, 0.0)) for k in range(n)])
                fallback[look] = fallback.get(look, 0) + 1
            flane[(ru, fw)] = fs
        fpts = {}
        for (ru, fw), (n, t0, t1, n0, n1, s_pts, e_pts, lh, look) in info.items():
            sg = -1.0 if lh else 1.0
            bb = flane[(ru, fw)][:, None]
            fpts[(ru, fw)] = (s_pts + bb * sg * right(t0)[None], e_pts + bb * sg * right(t1)[None])
        f_res: dict[tuple, list[float]] = {}
        for (ru, fw, e), ends in attach.items():
            n, t0, t1, lh, look = info[(ru, fw)][0], info[(ru, fw)][1], info[(ru, fw)][2], info[(ru, fw)][7], \
                info[(ru, fw)][8]
            u = right(t1 if e else t0) * (-1.0 if lh else 1.0)
            fp = fpts[(ru, fw)][e]
            for k in range(n):
                f_res.setdefault((look, fw, k), []).append(float((ends[k] - fp[k]) @ u))
        f_lanes: dict[str, dict] = {}
        outside = []
        for (look, fw, k), v in sorted(f_res.items(), key=lambda x: (x[0][0], not x[0][1], x[0][2])):
            med = float(np.median(v))
            f_lanes.setdefault(look, {})[f"{'f' if fw else 'b'}{k}"] = [med, len(v)]
            if abs(med) > _FORMULA_CHECK and look not in fallback:
                outside.append({"look": look, "lane": f"{'f' if fw else 'b'}{k}", "median_m": round(med, 4),
                                "n": len(v), "one_way": one_way.get(look)})
        # P: float32 resolution of the exported world coordinates (4 ulp of the largest node coordinate):
        # a point counts as inside a band only by more than it (lane ends exactly half a lane / one lane
        # width apart, +- 2 mm on the export, are on the band edge)
        res32 = 4.0 * float(np.finfo(np.float32).eps) * max(max(abs(q.x), abs(q.y)) for q in md.nodes.values())
        reach = W - res32                                 # bands of two lanes overlap
        half = W / 2.0 - res32                            # a point is inside a lane's own band
        # 3. look-change steps: hull and reference
        hull: dict[tuple, np.ndarray] = {key: np.zeros((rec[0], 4)) for key, rec in info.items()}
        steps = []
        for (ru, fw), rec in info.items():
            n, t1, n1, lh = rec[0], rec[2], rec[4], rec[7]
            node = md.nodes[n1]                           # end of travel of (ru, fw)
            other = node.bwd if node.fwd == ru else node.fwd
            r2 = md.roads.get(other)
            if r2 is None or other == ru:
                continue
            f2 = True if r2.a == n1 else (False if r2.b == n1 else None)
            if f2 is None or (other, f2) not in info or info[(other, f2)][0] != n:
                continue
            u = right(t1) * (-1.0 if lh else 1.0)
            ea, sb = fpts[(ru, fw)][1], fpts[(other, f2)][0]
            for k in range(n):
                dlt = float((sb[k] - ea[k]) @ u)
                if not (res32 < abs(dlt) < 2.0 * half):
                    continue
                ha, hb = hull[(ru, fw)][k], hull[(other, f2)][k]
                ha[2], ha[3] = min(0.0, dlt), max(0.0, dlt)       # end of travel of (ru, fw)
                hb[0], hb[1] = min(0.0, -dlt), max(0.0, -dlt)     # start of travel of (other, f2)
                steps.append({"road": f"{ru:x}", "forward": fw, "lane": k, "next_road": f"{other:x}",
                              "next_forward": f2, "looks": [rec[8], info[(other, f2)][8]], "step_m": round(dlt, 4)})
        base: dict[tuple, np.ndarray] = {key: flane[key] for key in info}      # the look lane
        bpts = {}
        for (ru, fw), (n, t0, t1, n0, n1, s_pts, e_pts, lh, look) in info.items():
            sg = -1.0 if lh else 1.0
            bb = base[(ru, fw)][:, None]
            bpts[(ru, fw)] = (s_pts + bb * sg * right(t0)[None], e_pts + bb * sg * right(t1)[None])
        table["formula"] = {
            "check_tolerance_m": _FORMULA_CHECK, "fallback_looks": fallback, "lanes": f_lanes,
            "outside_tolerance": outside, "steps": steps,
            "counts": {"lanes": len(f_res), "within": sum(1 for (lk, _f, _k), v in f_res.items()
                                                          if lk not in fallback and abs(float(np.median(v))) <= _FORMULA_CHECK),
                       "outside": len(outside), "step_ends": len(steps), "fallback_looks": len(fallback)}}
        # 4. residuals at prefab ends (see the docstring)
        resid: dict[tuple, np.ndarray] = {}
        cuts_pf, cuts_rr = [], []
        for (ru, fw, e), ends in attach.items():
            bp = bpts[(ru, fw)][e]
            o_ends, tok = attach_opp[(ru, fw, e)]
            for k in range(len(ends)):
                dv = ends[k] - bp[k]
                dist = float(np.hypot(dv[0], dv[1]))
                if dist < half:
                    resid[(ru, fw, k, e)] = dv
                    continue
                dn = np.hypot(*(ends - bp[k]).T)
                do = np.hypot(*(o_ends - bp[k]).T) if len(o_ends) else np.zeros(0)
                if dist < reach:
                    why = "prefab lane end outside this lane's band (bands overlap partly; geometry offset)"
                elif np.any(dn < reach):
                    why = "another same-direction lane of the prefab node overlaps (rank pairing)"
                elif np.any(do < reach):
                    why = "an opposite-direction lane of the prefab node overlaps (handedness of the prefab)"
                else:
                    why = "no lane of the prefab node overlaps (prefab lane layout off the road)"
                cuts_pf.append({"road": f"{ru:x}", "forward": fw, "lane": k, "end": e, "prefab": tok,
                                "look": info[(ru, fw)][8], "jump_m": round(dist, 3), "class": why})
        # 5. continuity at road-road nodes
        zero = np.zeros(2)
        for (ru, fw), rec in info.items():
            n, n1 = rec[0], rec[4]
            node = md.nodes[n1]                           # end of travel of (ru, fw)
            other = node.bwd if node.fwd == ru else node.fwd
            r2 = md.roads.get(other)
            if r2 is None or other == ru:
                continue
            f2 = True if r2.a == n1 else (False if r2.b == n1 else None)
            if f2 is None or (other, f2) not in info or info[(other, f2)][0] != n:
                continue
            ea, sb = bpts[(ru, fw)][1], bpts[(other, f2)][0]
            for k in range(n):
                ka, kb = (ru, fw, k, 1), (other, f2, k, 0)
                pa = ea[k] + resid.get(ka, zero)
                pb = sb[k] + resid.get(kb, zero)
                if np.array_equal(pa, pb):
                    continue
                dist = float(np.hypot(*(pb - pa)))
                if dist >= 2.0 * half:                    # an end would leave its own band (as in 4.)
                    near = np.hypot(*(sb - pa).T)
                    why = ("another lane of the next road overlaps (shifted lane layout)" if np.any(near < reach)
                           else "no lane of the next road overlaps")
                    cuts_rr.append({"road": f"{ru:x}", "forward": fw, "lane": k, "next_road": f"{other:x}",
                                    "looks": [info[(ru, fw)][8], info[(other, f2)][8]],
                                    "jump_m": round(dist, 3), "class": why})
                    continue
                mid = 0.5 * (pa + pb)
                resid[ka] = mid - ea[k]
                resid[kb] = mid - sb[k]
        table["joins_not_continued"] = {
            "rule": "a road lane end is snapped to the paired lane end (prefab lane end; at a road-road node "
                    "where the two reference ends differ, their midpoint) only where the snapped end stays "
                    "inside the lane's own paved band (centre +- W/2) by more than the coordinate resolution, "
                    "i.e. it moves less than blend_bound_m; the joins below are left as the map has them",
            "W_m": W, "coordinate_resolution_m": res32, "blend_bound_m": half, "prefab": cuts_pf, "road": cuts_rr,
            "counts": {"prefab": len(cuts_pf), "road": len(cuts_rr)}}
        index: dict[int, int] = {}
        tot_chunks, res_chunks, base_chunks, f_chunks, h_chunks = [], [], [], [], []
        off = 0
        for (ru, fw), (n, t0, t1, n0, n1, s_pts, e_pts, lh, look) in info.items():
            res = np.zeros((n, 4), np.float64)
            for k in range(n):
                for e in (0, 1):
                    v = resid.get((ru, fw, k, e))
                    if v is not None:
                        res[k, 2 * e:2 * e + 2] = v
            sg = -1.0 if lh else 1.0
            bb = base[(ru, fw)][:, None]
            tot = res.copy()
            tot[:, 0:2] += bb * sg * right(t0)[None]
            tot[:, 2:4] += bb * sg * right(t1)[None]
            index[(ru << 1) | int(fw)] = off
            tot_chunks.append(tot)
            res_chunks.append(res)
            base_chunks.append(base[(ru, fw)])
            f_chunks.append(flane[(ru, fw)])
            h_chunks.append(hull[(ru, fw)])
            off += n

        def cat(c, w):
            return np.concatenate(c) if c else np.zeros((0, w))
        return (index, cat(tot_chunks, 4), cat(res_chunks, 4),
                np.concatenate(base_chunks) if base_chunks else np.zeros(0), table,
                np.concatenate(f_chunks) if f_chunks else np.zeros(0), cat(h_chunks, 4))

    def _build_folded(self) -> tuple[dict[int, frozenset[int]], list[dict]]:
        """§2.4.2 "Folded lanes are not lanes" (decision): lane k of (road, direction) at signed
        right offset d (its reference centreline, `centre_offset`) from the road curve of signed curvature
        kappa (positive = turning right, so both positive towards the same side) is a regular curve only
        where 1 - kappa d > 0, and its band of half-width W/2 is one-to-one only where its own radius
        (1 - kappa d) / |kappa| exceeds W/2. Both hold everywhere iff f(kappa) = 1 - kappa d - (W/2)|kappa|
        > 0 over the range of kappa on the road; f is concave in kappa, so its minimum is at an end of that
        range: the exact curvature extrema of the cubic (`hermite_curvature_extrema`). A lane that fails
        is left out of the lane graph (`truck_lanes`)."""
        md = self.md
        roads = [r for r in md.roads.values() if r.a in md.nodes and r.b in md.nodes and r.a != r.b]
        out: dict[int, frozenset[int]] = {}
        rows = []
        if not roads:
            return out, rows
        p0 = np.array([[md.nodes[r.a].x, md.nodes[r.a].y] for r in roads])
        p1 = np.array([[md.nodes[r.b].x, md.nodes[r.b].y] for r in roads])
        r0 = np.array([md.nodes[r.a].r for r in roads])
        r1 = np.array([md.nodes[r.b].r for r in roads])
        _, kap = hermite_curvature_extrema(p0, r0, p1, r1, *self.road_tangents(roads))   # (K, C), forward
        kmax = np.nanmax(kap, axis=0)
        kmin = np.nanmin(kap, axis=0)
        for i, r in enumerate(roads):
            for fw in (True, False):
                n = md.lane_counts(r, fw)
                if n <= 0:
                    continue
                lo, hi = (kmin[i], kmax[i]) if fw else (-kmax[i], -kmin[i])
                bad = []
                for k in range(n):
                    d = self.centre_offset(r, fw, k)
                    f = min(1.0 - kk * d - (W / 2.0) * abs(kk) for kk in (lo, hi))
                    if not f > 0.0:
                        bad.append(k)
                        kk = min((lo, hi), key=lambda q: 1.0 - q * d - (W / 2.0) * abs(q))   # where f is least
                        rows.append({"road": f"{r.uid:x}", "forward": fw, "lane": k, "look": r.look,
                                     "offset_m": round(d, 4), "kappa_extreme": float(kk),
                                     "lane_radius_m": float((1.0 - kk * d) / abs(kk)) if kk else math.inf,
                                     "truck": self.lane_tokens(r.uid, fw)[k].startswith(_TRUCK_TOKEN_PREFIX)
                                     if k < len(self.lane_tokens(r.uid, fw)) else None})
                if bad:
                    out[(r.uid << 1) | int(fw)] = frozenset(bad)
        return out, rows

    def _row(self, road_uid: int, forward: bool, lane: int) -> int | None:
        i = self._shift_index.get((road_uid << 1) | int(forward))
        return None if i is None else i + lane

    def lane_shift(self, road_uid: int, forward: bool, lane: int) -> tuple[np.ndarray, np.ndarray]:
        """Displacement (start, end; travel order; world vectors, m) of the lane end from the look rule
        (`nominal_offset`): measured outward shift plus snapping residual. Bounds for consumers."""
        i = self._row(road_uid, forward, lane)
        if i is None:
            return np.zeros(2), np.zeros(2)
        row = self._shift_data[i]
        return row[0:2].copy(), row[2:4].copy()

    def snap_residual(self, road_uid: int, forward: bool, lane: int) -> tuple[np.ndarray, np.ndarray]:
        """Snapping residual (start, end; world vectors, m) on top of the measured lane centre."""
        i = self._row(road_uid, forward, lane)
        if i is None:
            return np.zeros(2), np.zeros(2)
        row = self._resid_data[i]
        return row[0:2].copy(), row[2:4].copy()

    def base_shift(self, road_uid: int, forward: bool, lane: int) -> float:
        """Outward shift (m) of the lane's reference centreline from the look rule (`_build_shifts`): the
        road-look formula (the look lane; the snapping residual comes on top, `snap_residual`)."""
        i = self._row(road_uid, forward, lane)
        return 0.0 if i is None else float(self._base_shift[i])

    def centre_offset(self, road: Road, forward: bool, lane: int) -> float:
        """Right offset of the lane's reference centreline from the road centre line: the look rule
        (`nominal_offset`) moved outward by `base_shift` (D)."""
        sg = -1.0 if self.is_lht(road.uid) else 1.0
        return self.nominal_offset(road, forward, lane) + sg * self.base_shift(road.uid, forward, lane)

    def look_offset(self, road: Road, forward: bool, lane: int) -> float:
        """Right offset of the item's own look lane (the road-look formula, §2.4.2): the map curve of
        e_map (§2.3.4)."""
        i = self._row(road.uid, forward, lane)
        sg = -1.0 if self.is_lht(road.uid) else 1.0
        return self.nominal_offset(road, forward, lane) + sg * (0.0 if i is None else float(self._formula_data[i]))

    def hull_ends(self, road: Road, forward: bool, lane: int) -> np.ndarray:
        """Look-change hull of the lane (§2.3.4 "Look-change steps", rd22 "Along the items"): (2, 2) right
        offsets (m) of its (lo, hi) edges at the start (row 0) and the end (row 1) of travel. On a lane with a
        step at either end it is the full hull of every look involved (its own look lane and the look lane
        across each step end), the same at both ends: where along the item the game moves the lane is not in
        the data, and the far node is the only boundary it supports, so no narrowing towards it. A lane
        without steps has both rows at `look_offset`. Each edge is the look lane displaced by
        (o_edge - o_look) * right normal at each end, blended linearly in road-centre arclength (as
        `snap_residual`; equal end offsets: the look lane's parallel at that distance up to the normals'
        blend). The per-end evidence is `step_ends`."""
        o = self.look_offset(road, forward, lane)
        out = np.full((2, 2), o)
        i = self._row(road.uid, forward, lane)
        if i is None:
            return out
        sg = -1.0 if self.is_lht(road.uid) else 1.0
        h = self._hull_data[i].reshape(2, 2)                         # outward per end, relative to the look
        lo, hi = float(h[:, 0].min()), float(h[:, 1].max())          # every look involved (0 = its own)
        return out + sg * np.array([[lo, hi], [lo, hi]])

    def step_ends(self, road: Road, forward: bool, lane: int) -> tuple[bool, bool]:
        """(start, end) of travel: whether that end of the lane is a look-change step join (`formula.steps`)."""
        i = self._row(road.uid, forward, lane)
        if i is None:
            return False, False
        h = self._hull_data[i]
        return bool(np.any(h[0:2])), bool(np.any(h[2:4]))

    def _step_shift(self, road: Road, forward: bool, lane: int, n: int) -> np.ndarray | None:
        """(n, 2) displacement of the step-band centre from `road_lane_tan` at its n samples, None on a lane
        without steps. The centre is the midpoint of the full hull (`hull_ends`) plus the prefab-end
        residual blend: at a step end the lane's snap (the midpoint snap of the step join) is replaced by
        the hull midpoint, at an end without a step the hull midpoint is added to its own residual; blended
        linearly in road-centre arclength, as the residual is."""
        if not self.has_steps(road, forward, lane):
            return None
        o = self.look_offset(road, forward, lane)
        hl = self.hull_ends(road, forward, lane)
        m = 0.5 * (float(hl[0, 0]) + float(hl[0, 1])) - o           # right offset of the midpoint
        t0, t1, _, _ = self._travel_dirs(road, forward)
        r0, r1 = np.array([-t0[1], t0[0]]), np.array([-t1[1], t1[0]])
        d0, d1 = self.snap_residual(road.uid, forward, lane)
        st0, st1 = self.step_ends(road, forward, lane)
        g0 = m * r0 - (np.asarray(d0, float) if st0 else 0.0)
        g1 = m * r1 - (np.asarray(d1, float) if st1 else 0.0)
        w = self._blend_weights(road, forward, n)[:, None]
        return (1.0 - w) * g0 + w * g1

    def step_centre(self, ref: LaneRef) -> np.ndarray:
        """§2.3.4 rd22: the lateral target of a road lane with look-change steps, at the samples of
        `lane_geometry(ref)`: the full hull's midpoint along the whole item (`_step_shift`); the lane geometry
        itself on a lane without steps. `lane_geometry` stays the map's lane (lane changes are planned
        against it)."""
        fw = self._road_dir(ref)
        V = self.lane_geometry(ref)
        sh = self._step_shift(self.md.roads[ref.item], fw, ref.lane, len(V))
        return V if sh is None else V + sh

    def step_centre_profile(self, ref: LaneRef) -> tuple[np.ndarray, np.ndarray]:
        """§2.3.4 rd22 e_map per segment of `step_centre(ref)` (stations s of `lane_geometry(ref)`): the
        largest distance from its chord to the farther of the two full-hull edges (Δ/2 + e_res); equal to
        `lane_dev_profile` on a lane without steps."""
        fw = self._road_dir(ref)
        if not self.has_steps(self.md.roads[ref.item], fw, ref.lane):
            return self.lane_dev_profile(ref)
        memo = self.__dict__.setdefault("_emap_memo", {})
        key = ("road_centre", ref.item, fw, ref.lane)
        got = memo.get(key)
        if got is None:
            got = memo[key] = self._road_dev(ref.item, fw, ref.lane, centre=True)
        return got

    def has_steps(self, road: Road, forward: bool, lane: int) -> bool:
        """True if the lane has a look-change step at an end (`hull_ends` not all the look lane)."""
        i = self._row(road.uid, forward, lane)
        return i is not None and bool(np.any(self._hull_data[i]))

    @property
    def lane_shift_table(self) -> dict:
        """The per-look / per-lane shift table (persisted as data/map/ets2bot-lane-shift.json)."""
        return self._x["lane_shift_table"]

    def look_shift(self, look: str) -> dict | None:
        """Table entry of one road look: n, shift_m (median), quartiles_m, one_way, lanes."""
        return self._x["lane_shift_table"]["looks"].get(look)

    def road_tangents(self, roads) -> tuple:
        """Tangent lengths (t0, t1) of the plan road centre curves (`_hermite_coeffs`) of `roads` (a Road or
        a sequence of them): L * |f_plan| at the start and the end node, L the road's stored length and
        |f_plan| the plan part of the node's forward axis, i.e. the plan projection of the game's 3D Hermite
        whose tangent length is L (module docstring, D, rd30). Floats for one Road, arrays for a sequence."""
        one = isinstance(roads, Road)
        rs = [roads] if one else list(roads)
        uid = self._x["ncountry"]["uid"]
        cp = self._node_plan

        def scale(nodes):
            u = np.array(nodes, np.uint64)
            i = np.minimum(np.searchsorted(uid, u), len(uid) - 1)
            if not np.all(uid[i] == u):
                raise KeyError("road node missing from the node export")
            return cp[i]
        L = np.array([float(r.length) for r in rs])
        t0 = L * scale([r.a for r in rs])
        t1 = L * scale([r.b for r in rs])
        return (float(t0[0]), float(t1[0])) if one else (t0, t1)

    def road_lane(self, road_uid: int, forward: bool, lane: int, step: float = _ROAD_STEP,
                  snapped: bool = True) -> np.ndarray:
        """Lane centre polyline in travel order: exact Hermite centre (`road_tangents`), offset by
        `centre_offset` (look rule + measured shift) along the exact normal over the whole road, plus
        the snapping residual blended linearly in arclength (snapped=False: without the residual)."""
        pts, _ = self.road_lane_tan(road_uid, forward, lane, step, snapped)
        return pts

    def road_lane_tan(self, road_uid: int, forward: bool, lane: int, step: float = _ROAD_STEP,
                      snapped: bool = True) -> tuple[np.ndarray, np.ndarray]:
        md = self.md
        road = md.roads[road_uid]
        a, b = md.nodes[road.a], md.nodes[road.b]
        n = _n_samples((a.x, a.y), (b.x, b.y), step)
        c, t = hermite_pt((a.x, a.y), a.r, (b.x, b.y), b.r, n, *self.road_tangents(road))
        if not forward:
            c, t = c[::-1], -t[::-1]
        o = self.centre_offset(road, forward, lane)
        pts = c + o * np.stack([-t[:, 1], t[:, 0]], axis=1)
        if snapped:
            d0, d1 = self.snap_residual(road_uid, forward, lane)
            if d0.any() or d1.any():
                s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(c, axis=0), axis=1))])
                w = (s / s[-1])[:, None] if s[-1] > 0 else np.zeros((len(s), 1))
                pts = pts + (1.0 - w) * d0 + w * d1
        return pts, t

    def road_lane_end(self, road_uid: int, forward: bool, lane: int, end: int, snapped: bool = True) -> np.ndarray:
        """Exact lane end point (end 0 = start of travel, 1 = end of travel)."""
        md = self.md
        road = md.roads[road_uid]
        t0, t1, n0, n1 = self._travel_dirs(road, forward)
        t, nu = (t1, n1) if end else (t0, n0)
        node = md.nodes[nu]
        o = self.centre_offset(road, forward, lane)
        p = np.array([node.x, node.y]) + o * np.array([-t[1], t[0]])
        if snapped:
            d0, d1 = self.snap_residual(road_uid, forward, lane)
            p = p + (d1 if end else d0)
        return p

    def rule_lane_end(self, road_uid: int, forward: bool, lane: int, end: int) -> np.ndarray:
        """Lane end point by the look rule alone (`nominal_offset`; for comparison and tests)."""
        md = self.md
        road = md.roads[road_uid]
        t0, t1, n0, n1 = self._travel_dirs(road, forward)
        t, nu = (t1, n1) if end else (t0, n0)
        node = md.nodes[nu]
        return np.array([node.x, node.y]) + self.nominal_offset(road, forward, lane) * np.array([-t[1], t[0]])

    def rule_lane(self, road_uid: int, forward: bool, lane: int, step: float = _ROAD_STEP) -> np.ndarray:
        """Lane centre polyline by the look rule alone (for comparison and tests)."""
        md = self.md
        road = md.roads[road_uid]
        a, b = md.nodes[road.a], md.nodes[road.b]
        c, t = hermite_pt((a.x, a.y), a.r, (b.x, b.y), b.r, _n_samples((a.x, a.y), (b.x, b.y), step),
                          *self.road_tangents(road))
        if not forward:
            c, t = c[::-1], -t[::-1]
        return c + self.nominal_offset(road, forward, lane) * np.stack([-t[:, 1], t[:, 0]], axis=1)

    # ------------------------------------------------------------------ prefabs
    def desc(self, pf: Prefab) -> _Desc | None:
        return self.descs.get(pf.token)

    def cycles(self, token: str) -> frozenset[int]:
        """navCurves lying on a directed cycle of the nextLines graph (strongly connected components of
        size > 1, or a curve listing itself as next)."""
        got = self._cycles.get(token)
        if got is not None:
            return got
        d = self.descs.get(token)
        out: set[int] = set()
        if d is not None and len(d.nxt):
            from scipy.sparse import coo_matrix
            from scipy.sparse.csgraph import connected_components
            n = len(d.nxt)
            rows = [i for i, nx in enumerate(d.nxt) for j in nx if 0 <= j < n]
            cols = [j for i, nx in enumerate(d.nxt) for j in nx if 0 <= j < n]
            g = coo_matrix((np.ones(len(rows)), (rows, cols)), shape=(n, n)).tocsr()
            _, lab = connected_components(g, directed=True, connection="strong")
            size = np.bincount(lab)
            out = {i for i in range(n) if size[lab[i]] > 1 or i in d.nxt[i]}
        got = frozenset(out)
        self._cycles[token] = got
        return got

    def branches(self, pf: Prefab | int, entry_idx: int | None = None, exit_idx: int | None = None,
                 lane: int | None = None) -> list[PrefabBranch]:
        if isinstance(pf, int):
            pf = self.md.prefabs[pf]
        allb = self._branches.get(pf.token)
        if allb is None:
            allb = self._build_branches(pf.token)
            self._branches[pf.token] = allb
        return [b for b in allb if (entry_idx is None or b.start == entry_idx)
                and (exit_idx is None or b.end == exit_idx) and (lane is None or b.lane == lane)]

    def _build_branches(self, token: str) -> list[PrefabBranch]:
        """Same DFS as mapdata._prefab_branches (same order), keeping the curve chains."""
        d = self.descs.get(token)
        mdesc = self.md.descs.get(token)
        if d is None or mdesc is None:
            return []
        end_of = {}
        for ni, outs in enumerate(d.outputs):
            for ci in outs:
                end_of[ci] = ni
        chains = []
        for ni, ins in enumerate(d.inputs):
            for order, ci0 in enumerate(ins):
                stack = [(ci0, [ci0])]
                while stack:
                    ci, chain = stack.pop()
                    if ci in end_of:
                        chains.append((ni, end_of[ci], order, chain))
                        continue
                    for nx in d.nxt[ci]:
                        if nx not in chain and len(chain) < 64:      # mapdata's own DFS bound (same order)
                            stack.append((nx, chain + [nx]))
        if len(chains) != len(mdesc.branches):
            raise RuntimeError(f"lanegraph: branch DFS disagrees with mapdata for {token}")
        cyc = self.cycles(token)
        # exact curvature extrema of every curve of this desc (curves are Hermite, tangent = chord)
        if len(d.crs):
            _, kap = hermite_curvature_extrema(d.cs, d.crs, d.ce, d.cre)
            r_curve = lane_rmin(kap, [0.0])[0]
        else:
            r_curve = np.zeros(0)
        out = []
        for idx, ((ni, ne, order, chain), br) in enumerate(zip(chains, mdesc.branches)):
            pts = br.pts
            seg = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(pts, axis=0), axis=1))])
            s_curve = []
            k = 0
            for j, c in enumerate(chain):
                s_curve.append(float(seg[k]))
                n = _n_samples(d.cs[c], d.ce[c], _BRANCH_STEP)
                k += n - 1
            length = float(seg[-1])
            s_end = s_curve[1:] + [length]
            rules = tuple((d.rule[c], s_curve[j], s_end[j]) for j, c in enumerate(chain) if d.rule[c])
            stop = None
            for j, c in enumerate(chain):
                if d.sem[c] >= 0:
                    stop = (c, int(d.sem[c]), s_curve[j])
                    break
            cyc_exit = None
            last_in = [j for j, c in enumerate(chain) if c in cyc]
            if last_in and last_in[-1] + 1 < len(chain):
                cyc_exit = s_curve[last_in[-1] + 1]
            out.append(PrefabBranch(idx, ni, ne, order, d.outputs[ne].index(chain[-1]), tuple(chain),
                                    tuple(s_curve), length, rules, stop, cyc_exit,
                                    float(np.min(r_curve[chain])) if len(chain) else math.inf))
        # §3.4 LaneRef.branch: parallel paths with the same (entry rank, exit rank) - toll fans - are
        # distinct lanes; number them by their navCurve index sequence (lexicographic)
        groups: dict[tuple[int, int], list[int]] = {}
        for i, b in enumerate(out):
            groups.setdefault((b.lane, b.exit_rank), []).append(i)
        for idxs in groups.values():
            for rank, i in enumerate(sorted(idxs, key=lambda i: out[i].curves)):
                if rank:
                    out[i] = _dc_replace(out[i], branch=rank)
        # §2.4.2 island rule (decision), evaluated per description (`Island`); not applied to
        # is_roundabout / turn_of because its §6.2 check fails on the map (see `Island`)
        self._islands[token] = _island_rule(mdesc, out)
        return out

    def island(self, token: str) -> "Island | None":
        """§2.4.2 island rule of a prefab description (`Island`), None without branches."""
        if token not in self._islands:
            if token not in self._branches:
                self._branches[token] = self._build_branches(token)
            if token not in self._islands:
                return None
        return self._islands[token]

    # ------------------------------------------------------------------ LaneRef identity (§3.4)
    def prefab_ref(self, pf: Prefab | int, br: PrefabBranch) -> LaneRef:
        """The §3.4 LaneRef of one prefab branch: (prefab, uid, entry rank, exit rank, branch); unique
        within the prefab (one ref = one centreline)."""
        uid = pf if isinstance(pf, int) else pf.uid
        return LaneRef("prefab", uid, br.lane, exit_rank=br.exit_rank, branch=br.branch)

    def branch_of(self, ref: LaneRef) -> PrefabBranch:
        """The prefab branch a full LaneRef names (KeyError when none: wrong item, ranks or branch)."""
        if ref.kind != "prefab" or ref.item not in self.md.prefabs:
            raise KeyError(ref)
        for b in self.branches(ref.item):
            if (b.lane, b.exit_rank, b.branch) == (ref.lane, ref.exit_rank, ref.branch):
                return b
        raise KeyError(ref)

    def lane_geometry(self, ref: LaneRef) -> np.ndarray:
        """§3.4: the one centreline (world, travel order) of a full LaneRef. Prefab: the branch polyline
        (`branch_of`). Road: the snapped lane centre (`road_lane`) in the ref's travel direction
        `ref.forward` (required on every road ref, one-way roads included: ValueError without it; KeyError
        when the road has no such lane in that direction)."""
        if ref.kind == "prefab":
            return self.branch_pts(ref.item, self.branch_of(ref))
        fw = self._road_dir(ref)
        return self.road_lane(ref.item, fw, ref.lane)

    def _road_dir(self, ref: LaneRef) -> bool:
        """`ref.forward` of a road LaneRef, checked: §3.4 requires it on every road ref (ValueError without
        it); KeyError when the item is not a road or has no lane `ref.lane` in that direction."""
        if ref.kind != "road":
            raise ValueError(f"not a road LaneRef: {ref}")
        fw = getattr(ref, "forward", None)
        if fw is None:
            raise ValueError(f"road LaneRef without forward (§3.4: required on every road ref): {ref}")
        road = self.md.roads.get(ref.item)
        if road is None or not 0 <= ref.lane < self.md.lane_counts(road, bool(fw)):
            raise KeyError(ref)
        return bool(fw)

    def resolve_prefab_ref(self, pf: Prefab | int, x: float, z: float, yaw: float,
                           prefer: LaneRef | None = None) -> LaneRef | None:
        """§3.4 / §2.6.1 ON_LANE: the ego's ref inside a prefab, resolved geometrically. Candidates are the
        branches whose lane polygon (centreline +- W/2, square ends) contains the rig centre (x, z); the
        least lateral distance wins, then the least heading difference to the branch at the foot point.
        Where branches coincide (a shared stem before a fan) the candidates tie exactly (same navCurves,
        same points); then `prefer` (the lane DP's branch choice) is kept if it is among them, else the
        first in branch order. None when no branch polygon contains the point."""
        if isinstance(pf, int):
            pf = self.md.prefabs[pf]
        q = np.array([float(x), float(z)])
        best: list[tuple[float, float, int, PrefabBranch]] = []
        for b in self.branches(pf):
            p = _dedupe(self.branch_pts(pf, b))
            if len(p) < 2:
                continue
            seg = np.diff(p, axis=0)
            L2 = np.einsum("ij,ij->i", seg, seg)
            t = np.einsum("ij,ij->i", q[None] - p[:-1], seg) / L2
            # square ends: not before the first point or beyond the last (interior vertices are joins)
            inner = np.ones(len(seg), bool)
            inner[0] &= t[0] >= 0.0
            inner[-1] &= t[-1] <= 1.0
            if not inner.any():
                continue
            foot = p[:-1] + np.clip(t, 0.0, 1.0)[:, None] * seg
            dist = np.hypot(*(q[None] - foot).T)
            dist[~inner] = np.inf
            j = int(np.argmin(dist))
            if not dist[j] <= W / 2.0:
                continue
            dh = abs(angdiff(float(yaw), math.atan2(seg[j, 1], seg[j, 0])))
            best.append((float(dist[j]), dh, b.index, b))
        if not best:
            return None
        key = min((d, h) for d, h, _, _ in best)
        tied = [b for d, h, _, b in sorted(best, key=lambda e: e[2]) if (d, h) == key]
        refs = [self.prefab_ref(pf, b) for b in tied]
        if prefer is not None and prefer in refs:
            return prefer
        return refs[0]

    # ------------------------------------------------------------------ e_map (§2.3.4, §4.1 M/D)
    def e_map_profile(self, ref: LaneRef) -> tuple[np.ndarray, np.ndarray]:
        """§2.3.4 e_map per segment of the lane's C1 reference curve, at the stations of `lane_geometry(ref)`:
        (s at the vertices (n,), deviation per segment (n-1,)). The reference is `lane_geometry(ref)` itself
        except on a road lane with look-change steps, where it is the midpoint between the looks (rd15, rd19,
        rd22: `step_centre`) and the profile is `step_centre_profile` (Δ/2 + e_res; a widened band's own
        e_map is e_res, `step_band`). Elsewhere it is `lane_dev_profile`."""
        if ref.kind == "road" and self.has_steps(self.md.roads[ref.item], self._road_dir(ref), ref.lane):
            return self.step_centre_profile(ref)
        return self.lane_dev_profile(ref)

    def lane_dev_profile(self, ref: LaneRef) -> tuple[np.ndarray, np.ndarray]:
        """Deviation per segment of `lane_geometry(ref)` itself, for a band built on that polyline: (s at the
        vertices (n,), deviation per segment (n-1,)). The deviation of segment k is the largest distance from a
        point of the chord the polyline draws there to the item's own exact lane curve (`_max_dev`), the
        soundness direction of the lane-frame C1 (a point within W/2 - e of the polyline lies within W/2 of
        the curve):
          road lane: the exact Hermite road centre (`road_tangents`) offset along its exact
            normal by `centre_offset` (look rule + measured lane shift, constant along the item). The
            join blend (snapping residual) is not part of the curve, so the deviation includes it (the
            paved lane is the map's; decision, §2.3.4);
          prefab branch: its navCurve chain (exact Hermite per curve, prefab placement is rigid); a chord
            from the previous curve's end to the first sample of the next includes their joint gap;
          road lane with look-change steps: the farther of the two hull edges (`hull_ends`) from this lane
            centreline, one look's lane, so Δ + e_res (a band on the lane line; the C1 reference there is
            the midpoint, `e_map_profile`).
        The distance to the curve is measured at the chord point's foot on it (Newton on the cubic from
        the paired parameter, clamped to the curve's own parameter range, so an upper bound at its ends).
        Memoised per lane (prefab: per description and branch)."""
        memo = self.__dict__.setdefault("_emap_memo", {})
        if ref.kind == "prefab":
            pf = self.md.prefabs[ref.item]
            br = self.branch_of(ref)
            key = ("prefab", pf.token, br.index)
            got = memo.get(key)
            if got is None:
                got = memo[key] = self._branch_dev(pf.token, br)
            return got
        forward = self._road_dir(ref)
        key = ("road", ref.item, forward, ref.lane)
        got = memo.get(key)
        if got is None:
            got = memo[key] = self._road_dev(ref.item, forward, ref.lane)
        return got

    def e_map(self, ref: LaneRef, *, s0: float | None = None, s1: float | None = None) -> float:
        """§2.3.4 / §4.1 "e_map" (M/D): the maximum deviation of the lane's C1 reference curve
        (`e_map_profile`: `lane_geometry`; on a lane with look-change steps the midpoint, Δ/2 + e_res) from
        the exact map curve over the stretch [s0, s1] of the `lane_geometry` arclength (whole lane by
        default)."""
        return _profile_max(*self.e_map_profile(ref), s0, s1)

    def lane_dev(self, ref: LaneRef, *, s0: float | None = None, s1: float | None = None) -> float:
        """The maximum of `lane_dev_profile` over [s0, s1]: the error of a band built on `lane_geometry(ref)`
        itself (on a lane with steps Δ + e_res)."""
        return _profile_max(*self.lane_dev_profile(ref), s0, s1)

    def e_res_profile(self, ref: LaneRef) -> tuple[np.ndarray, np.ndarray]:
        """§2.3.4 rd19 e_res per segment of a road lane: the deviation of the step-band centre
        (`step_centre`, rd22) from the exact midpoint curve of the full hull: the formula residual (blend at
        prefab ends) and the chord sagitta, without the step. Equal to `lane_dev_profile` on a lane without
        steps."""
        fw = self._road_dir(ref)
        if not self.has_steps(self.md.roads[ref.item], fw, ref.lane):
            return self.lane_dev_profile(ref)
        memo = self.__dict__.setdefault("_emap_memo", {})
        key = ("road_mid", ref.item, fw, ref.lane)
        got = memo.get(key)
        if got is None:
            got = memo[key] = self._road_dev(ref.item, fw, ref.lane, mid=True)
        return got

    def step_band(self, ref: LaneRef, w: float, e_qd: float, centre: np.ndarray | None = None) -> "StepBand":
        """§2.3.4 "Look-change steps" (rd15, rd19): the lane band C1 uses on a stretch of a road lane, for a
        rig of width w (RigGeometry.w, the measured E7 box; never a fallback) and the caller's e_q + e_drift
        e_qd at v_allow. centre: the stretch's points (a LaneSpan centre cut from `lane_geometry(ref)`);
        None = the whole lane.

        Per point, the hull of the true centre is [lo, hi] (outward from the look lane: the full hull of
        `hull_ends`, rd22, over the whole item), Δ = hi - lo. The band safe under every placement is W - Δ
        wide, centred on the midpoint (`step_centre`). e_res = `e_res_profile` over the stretch; B_req = w +
        2 (e_qd + e_res).
          "own" (rd15): W - Δ >= B_req at every point (always on a lane without steps): width = W; on a lane
            without steps centre = the points and e_map = `e_map` over the stretch; on a lane with steps
            centre = the points moved to `step_centre` and e_map = `step_centre_profile` over the stretch
            (Δ/2 + e_res).
          "widened" (rd19): somewhere X = B_req - (W - Δ) > 0. X goes into the same-direction neighbour
            lanes of the lane graph only (k - 1 inward, k + 1 outward, `truck_lanes`; never past the divider,
            opposite traffic, the road edge or a non-lane): split equally with two, all to the one, each side
            at most the neighbour's free margin (W - w)/2. Band per point: [hi - W/2 - x_in, lo + W/2 +
            x_out]: centre = the point moved to `step_centre`, then (x_out - x_in)/2 along the outward normal,
            width = W - Δ + x_in + x_out (= B_req where X > 0), e_map = e_res.
          "none": the shortfall does not fit at some point (no neighbour on that side, or above the
            margins): no band on this lane (routed around, or route_infeasible).
        `lane_geometry(ref)` keeps the lane's own centreline: lane changes are planned against it. On a lane
        with steps a span publishes this centre, width and e_map in every mode (rd22: the band, the widening
        and the lateral target hold along the whole item)."""
        fw = self._road_dir(ref)
        road = self.md.roads[ref.item]
        k = ref.lane
        V = self.lane_geometry(ref)
        Pt = V if centre is None else np.asarray(centre, float).reshape(-1, 2)
        z = np.zeros(len(Pt))
        cum = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(V, axis=0).T))])
        if centre is None:
            s0, s1 = 0.0, float(cum[-1])
        else:
            s0, s1 = sorted((_poly_s(V, Pt[0]), _poly_s(V, Pt[-1])))
        e_own = self.e_map(ref, s0=s0, s1=s1)
        if not self.has_steps(road, fw, k):
            return StepBand("own", Pt, np.full(len(Pt), W), e_own, z, z, z, -math.inf, e_own)
        sv, ev = self.e_res_profile(ref)
        m = (sv[1:] >= s0) & (sv[:-1] <= s1)
        e_res = float(ev[m].max()) if m.any() else 0.0
        # station of each point: its foot on V, as a fractional sample index -> blend weight
        a, dd = V[:-1], np.diff(V, axis=0)
        L2 = np.einsum("ij,ij->i", dd, dd)
        q = Pt[:, None, :] - a[None]
        t = np.clip(np.einsum("mij,ij->mi", q, dd) / np.where(L2 > 0, L2, 1.0)[None], 0.0, 1.0)
        d2 = np.sum((q - t[..., None] * dd[None]) ** 2, axis=2)
        j = np.argmin(d2, axis=1)
        tj = t[np.arange(len(Pt)), j]
        wk = self._blend_weights(road, fw, len(V))
        wp = wk[j] + tj * (wk[j + 1] - wk[j])
        sg = -1.0 if self.is_lht(road.uid) else 1.0
        o = self.look_offset(road, fw, k)
        hl = sg * (self.hull_ends(road, fw, k) - o)                 # outward, relative to the look lane
        lo = (1.0 - wp) * hl[0, 0] + wp * hl[1, 0]
        hi = (1.0 - wp) * hl[0, 1] + wp * hl[1, 1]
        lo, hi = np.minimum(lo, hi), np.maximum(lo, hi)
        dlt = hi - lo
        sh = self._step_shift(road, fw, k, len(V))                   # step-band centre - lane centreline
        Pc = Pt + sh[j] + tj[:, None] * (sh[j + 1] - sh[j])
        sc, ec = self.step_centre_profile(ref)
        mc = (sc[1:] >= s0) & (sc[:-1] <= s1)
        e_ctr = float(ec[mc].max()) if mc.any() else 0.0
        b_req = float(w) + 2.0 * (float(e_qd) + e_res)
        X = b_req - (W - dlt)
        if not np.any(X > 0.0):
            return StepBand("own", Pc, np.full(len(Pt), W), e_ctr, z, z, dlt, float(X.max()), e_res)
        tl = set(self.truck_lanes(road.uid, fw))
        n_in, n_out = (k - 1) in tl, (k + 1) in tl
        Xp = np.maximum(X, 0.0)
        if n_in and n_out:
            x_in = x_out = 0.5 * Xp
        elif n_in or n_out:
            x_in, x_out = (Xp, z) if n_in else (z, Xp)
        else:
            x_in = x_out = z
        cap = (W - float(w)) / 2.0                                   # neighbour's free margin (W_n = W)
        fits = (n_in or n_out) and bool(np.all(x_in <= cap)) and bool(np.all(x_out <= cap))
        tan = dd[j] / np.sqrt(np.where(L2[j] > 0, L2[j], 1.0))[:, None]
        n_o = sg * np.stack([-tan[:, 1], tan[:, 0]], axis=1)          # outward unit normal at the foot
        cen = Pc + (0.5 * (x_out - x_in))[:, None] * n_o
        wid = W - dlt + x_in + x_out
        return StepBand("widened" if fits else "none", cen, wid, e_res, x_in, x_out, dlt, float(X.max()), e_res)

    def span_e_map(self, span: LaneSpan) -> float:
        """e_map of a LaneSpan (§2.3.4; contracts LaneSpan.e_map): the representation error of the band the
        span carries, over the stretch it covers (its end points projected onto `lane_geometry(span.ref)`).
        A lane without steps: `e_map` there. A road lane with look-change steps (rd15, rd19, rd22), by the
        span's own centre and width:
          centre on the lane line (`lane_geometry`, within _ON_TOL): `lane_dev`, Δ + e_res;
          a width other than W somewhere: P2's widened band (`step_band`; the only band of another width on
            such a lane): e_res (`e_res_profile`), the band being in centre / width (rd19);
          centre on the step centre (`step_centre`), width W: `e_map`, Δ/2 + e_res (the own band);
          any other centre: `lane_dev` plus the centre's largest distance from the lane line (sound: a point
            within W/2 - e of the centre is within W/2 - lane_dev of the lane line)."""
        ref = span.ref
        c = np.asarray(span.centre, float).reshape(-1, 2)
        p = self.lane_geometry(ref)
        s0, s1 = sorted((_poly_s(p, c[0]), _poly_s(p, c[-1])))
        if ref.kind != "road" or not self.has_steps(self.md.roads[ref.item], self._road_dir(ref), ref.lane):
            return self.e_map(ref, s0=s0, s1=s1)
        off = _off_polyline(p, c)
        if off <= _ON_TOL:
            return self.lane_dev(ref, s0=s0, s1=s1)
        wid = getattr(span, "width", None)
        if wid is not None and np.size(wid) and bool(np.any(np.abs(np.asarray(wid, float) - W) > _ON_TOL)):
            return _profile_max(*self.e_res_profile(ref), s0, s1)
        if _off_polyline(self.step_centre(ref), c) <= _ON_TOL:
            return self.e_map(ref, s0=s0, s1=s1)
        return self.lane_dev(ref, s0=s0, s1=s1) + off

    def _blend_weights(self, road: Road, forward: bool, n: int) -> np.ndarray:
        """Blend weights of the n lane samples (travel order): the road-centre polyline arclength fraction,
        as `road_lane_tan` blends the snapping residual."""
        a, b = self.md.nodes[road.a], self.md.nodes[road.b]
        c, _ = hermite_pt((a.x, a.y), a.r, (b.x, b.y), b.r, n, *self.road_tangents(road))
        if not forward:
            c = c[::-1]
        sc = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(c, axis=0), axis=1))])
        return sc / sc[-1] if sc[-1] > 0 else np.linspace(0.0, 1.0, n)

    def _road_dev(self, road_uid: int, forward: bool, lane: int, mid: bool = False,
                  centre: bool = False) -> tuple[np.ndarray, np.ndarray]:
        """Per-segment deviation of the lane centreline (see `e_map_profile`). On a lane with steps:
        centre=True measures the step-band centre (`step_centre`) instead of the lane centreline; mid=True
        measures the step-band centre from the full hull's midpoint curve instead of its edges (the residual
        e_res, `e_res_profile`). Stations s are those of the lane centreline in every case."""
        md = self.md
        road = md.roads[road_uid]
        a, b = md.nodes[road.a], md.nodes[road.b]
        V, _ = self.road_lane_tan(road_uid, forward, lane)          # P2's centreline (blend included)
        sv = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(V, axis=0).T))])
        if mid or centre:
            sh = self._step_shift(road, forward, lane, len(V))
            if sh is not None:
                V = V + sh
        A3, B3, C3, D3 = _hermite_coeffs((a.x, a.y), a.r, (b.x, b.y), b.r, *self.road_tangents(road))
        o = self.look_offset(road, forward, lane)
        n = len(V)
        tk = np.linspace(0.0, 1.0, n)
        edges = None
        if self.has_steps(road, forward, lane):
            hl = self.hull_ends(road, forward, lane)
            t0, t1, _, _ = self._travel_dirs(road, forward)
            r0, r1 = np.array([-t0[1], t0[0]]), np.array([-t1[1], t1[0]])
            wk = self._blend_weights(road, forward, n)
            if mid:
                hm = hl.mean(axis=1)
                edges = [((hm[0] - o) * r0, (hm[1] - o) * r1)]
            else:
                edges = [((hl[0, j] - o) * r0, (hl[1, j] - o) * r1) for j in (0, 1)]

        def dist(k: np.ndarray, u: np.ndarray) -> np.ndarray:
            """Distance of the chord point at fraction u of segment k to the exact curve the true centre
            follows: the look lane; on a lane with look-change steps the farther of the two hull edges."""
            P = V[k] + u[:, None] * (V[k + 1] - V[k])
            tt = tk[k] + u * (tk[k + 1] - tk[k])
            h0 = 1.0 - tt if not forward else tt
            if edges is None:
                return _curve_dist(A3, B3, C3, D3, P, h0, o, forward)
            d = [_blend_curve_dist(A3, B3, C3, D3, P, h0, o, forward, tk, wk, g0, g1) for g0, g1 in edges]
            return d[0] if len(d) == 1 else np.maximum(d[0], d[1])

        ev = _max_dev(dist, n - 1)
        return sv, ev

    def _branch_dev(self, token: str, br: PrefabBranch) -> tuple[np.ndarray, np.ndarray]:
        d = self.descs[token]
        V = np.asarray(self.md.descs[token].branches[br.index].pts, float)    # prefab space (rigid placement)
        segs_k, segs_c, segs_t0, segs_t1 = [], [], [], []
        off = 0
        for c in br.curves:
            nc = _n_samples(d.cs[c], d.ce[c], _BRANCH_STEP)
            t = np.linspace(0.0, 1.0, nc)
            segs_k.append(off + np.arange(nc - 1))
            segs_c.append(np.full(nc - 1, c))
            segs_t0.append(t[:-1])
            segs_t1.append(t[1:])
            off += nc - 1
        k = np.concatenate(segs_k)
        cc = np.concatenate(segs_c)
        t0 = np.concatenate(segs_t0)
        t1 = np.concatenate(segs_t1)
        if off + 1 != len(V):
            raise RuntimeError(f"lanegraph: branch sampling disagrees with mapdata for {token} #{br.index}")
        A3, B3, C3, D3 = _hermite_coeffs(d.cs[cc], d.crs[cc], d.ce[cc], d.cre[cc])

        Va, Vb = V[k], V[k + 1]

        def dist(j: np.ndarray, u: np.ndarray) -> np.ndarray:
            P = Va[j] + u[:, None] * (Vb[j] - Va[j])
            return _curve_dist(A3[j], B3[j], C3[j], D3[j], P, t0[j] + u * (t1[j] - t0[j]), 0.0, True)

        ev = _max_dev(dist, len(k))
        sv = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(V, axis=0).T))])
        return sv, ev

    def branch_pts(self, pf: Prefab | int, br: PrefabBranch) -> np.ndarray:
        if isinstance(pf, int):
            pf = self.md.prefabs[pf]
        return self.md.prefab_branches(pf)[br.index][1]

    def truck_ok(self, br: PrefabBranch) -> bool:
        """False if a curve of the branch carries a rule excluding this vehicle."""
        return not any(r in TRUCK_FORBIDDEN_RULES for r, _, _ in br.rules)

    def road_polygons(self, pf: Prefab | int) -> list[np.ndarray]:
        """The prefab's road-colour map polygons in world coordinates (§2.3.4 junction zone)."""
        if isinstance(pf, int):
            pf = self.md.prefabs[pf]
        got = self._polys.get(pf.uid)
        if got is None:
            d = self.descs.get(pf.token)
            got = [] if d is None else [self.md.prefab_xform(pf)(p) for p in d.polys]
            self._polys[pf.uid] = got
        return got

    def junction_token(self, token: str) -> _JunctionToken:
        """rd50 (§2.3.4) junction surface of a prefab description in prefab space, memoised per token: the
        lane band of every navCurve, whether a truck may use it or not and whether a branch runs on it or
        not. A curve's centreline is its Hermite sampled as mapdata samples branches (step `_BRANCH_STEP`,
        the same points), its normals the exact ones (`hermite_pt`); the band polygons are `_band_polygons`.
        Representation: the band is centre +- (W/2 - e_c), e_c the curve's own e_map (`_curve_emaps`, the
        largest distance from its sampled centreline to the exact curve), so every point of it lies within
        W/2 of the exact navCurve: the surface is sound as represented and adds no e_map term to the area
        (§2.3.4 "Where e_map lives"; the planned branch band keeps its W/2 and its e_map in the
        inflation). Map-wide e_c is 1.0 mm at the median, 6.0 cm at q99; three degenerate curves (cusps or
        loops 2-3 m long, in dlc_no_48, dlc_blke_168, rus_0j00r) have 1.7-2.3 m, and the one with e_c >= W/2
        has no band."""
        got = self._jsurf.get(token)
        if got is not None:
            return got
        d = self.descs.get(token)
        curves = []
        for c in range(0 if d is None else len(d.cs)):
            curves.append(hermite_pt(d.cs[c], d.crs[c], d.ce[c], d.cre[c],
                                     _n_samples(d.cs[c], d.ce[c], _BRANCH_STEP)))
        emap = _curve_emaps(self, token) if curves else np.zeros(0)
        polys, pieces = _band_polygons(curves, W - 2.0 * emap)
        got = self._jsurf[token] = _JunctionToken(tuple(polys), pieces, tuple(P for P, _ in curves), emap)
        return got

    def junction_bound(self, token: str) -> tuple[np.ndarray, float]:
        """(centre, radius) in prefab space of a disc holding the description's whole junction surface band
        part: each navCurve lies in the convex hull of its Bezier control points (p0, p0 + m0/3, p1 - m1/3,
        p1; tangents m = chord), and its band within W/2 of it. Cheap (no band is built); memoised."""
        memo = self.__dict__.setdefault("_jbound", {})
        got = memo.get(token)
        if got is None:
            d = self.descs.get(token)
            if d is None or not len(d.cs):
                got = (np.zeros(2), -math.inf)
            else:
                ch = np.linalg.norm(d.ce - d.cs, axis=1)[:, None] / 3.0
                m0 = np.stack([np.cos(d.crs), np.sin(d.crs)], axis=1) * ch
                m1 = np.stack([np.cos(d.cre), np.sin(d.cre)], axis=1) * ch
                cp = np.concatenate([d.cs, d.cs + m0, d.ce - m1, d.ce])
                mid = (cp.min(axis=0) + cp.max(axis=0)) / 2.0
                got = (mid, float(np.max(np.hypot(*(cp - mid).T))) + W / 2.0)
            memo[token] = got
        return got

    def prefab_lane_ends(self, pf: Prefab, desc_node: int, side: Literal["in", "out"]) -> np.ndarray:
        """World positions of a prefab node's input-lane starts ("in") or output-lane ends ("out"), by rank."""
        d = self.descs[pf.token]
        xf = self.md.prefab_xform(pf)
        if side == "in":
            ls = list(d.inputs[desc_node])
            return xf(d.cs[ls]) if ls else np.zeros((0, 2))
        ls = list(d.outputs[desc_node])
        return xf(d.ce[ls]) if ls else np.zeros((0, 2))

    def connect(self, from_ends: np.ndarray, from_lane: int, to_starts: np.ndarray) -> int | None:
        """Lane of the next item that `from_lane` continues into at a shared node: the same rank when the
        lane counts agree (§2.4.2 ranks from the node lists), else the nearest lane start (argmin)."""
        if not len(to_starts) or from_lane >= len(from_ends):
            return None
        if len(from_ends) == len(to_starts):
            return from_lane
        return int(np.argmin(np.linalg.norm(to_starts - from_ends[from_lane], axis=1)))


_GRAPHS: dict[int, LaneGraph] = {}


def lane_graph(md: MapData) -> LaneGraph:
    """The LaneGraph of `md` (built once per MapData instance; persisted in data/map)."""
    g = _GRAPHS.get(id(md))
    if g is None or g.md is not md:
        g = LaneGraph(md)
        _GRAPHS[id(md)] = g
    return g


# =====================================================================================================
# §2.4.2 definitions
# =====================================================================================================

def _point_poly_dist(q: np.ndarray, p: np.ndarray) -> float:
    """Distance of point q to polyline p."""
    a, dd = p[:-1], np.diff(p, axis=0)
    L2 = np.einsum("ij,ij->i", dd, dd)
    t = np.clip(np.einsum("ij,ij->i", q[None] - a, dd) / np.where(L2 > 0, L2, 1.0), 0.0, 1.0)
    return float(np.min(np.hypot(*(q[None] - a - t[:, None] * dd).T)))


def _poly_s(p: np.ndarray, q: np.ndarray) -> float:
    """Arclength along polyline p of the foot of q (nearest point)."""
    a, dd = p[:-1], np.diff(p, axis=0)
    L2 = np.einsum("ij,ij->i", dd, dd)
    t = np.clip(np.einsum("ij,ij->i", q[None] - a, dd) / np.where(L2 > 0, L2, 1.0), 0.0, 1.0)
    j = int(np.argmin(np.hypot(*(q[None] - a - t[:, None] * dd).T)))
    cum = np.concatenate([[0.0], np.cumsum(np.sqrt(L2))])
    return float(cum[j] + t[j] * math.sqrt(L2[j]))


def _poly_at(p: np.ndarray, cum: np.ndarray, u: float) -> np.ndarray:
    """Point of polyline p (cumulative arclength cum) at arclength u (clamped)."""
    u = min(max(float(u), 0.0), float(cum[-1]))
    j = int(min(max(np.searchsorted(cum, u, side="right") - 1, 0), len(p) - 2))
    L = cum[j + 1] - cum[j]
    f = (u - cum[j]) / L if L > 0 else 0.0
    return p[j] + f * (p[j + 1] - p[j])


def _poly_cut(p: np.ndarray, qa: np.ndarray, qb: np.ndarray) -> np.ndarray:
    """The part of polyline p between the feet of qa and qb (in p's order), end points included."""
    p = _dedupe(p)
    cum = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(p, axis=0).T))])
    a, b = sorted((_poly_s(p, qa), _poly_s(p, qb)))
    k = (cum > a) & (cum < b)
    return np.vstack([_poly_at(p, cum, a)[None], p[k], _poly_at(p, cum, b)[None]])


def _profile_max(sv: np.ndarray, ev: np.ndarray, s0: float | None = None, s1: float | None = None) -> float:
    """The largest per-segment value ev over the segments meeting [s0, s1] of the stations sv (0 if none)."""
    if not len(ev):
        return 0.0
    lo = -math.inf if s0 is None else float(s0)
    hi = math.inf if s1 is None else float(s1)
    m = (sv[1:] >= lo) & (sv[:-1] <= hi)
    return float(ev[m].max()) if m.any() else 0.0


def _off_polyline(V: np.ndarray, pts: np.ndarray) -> float:
    """The largest distance from the points pts to the open polyline V."""
    V = np.asarray(V, float).reshape(-1, 2)
    q = np.asarray(pts, float).reshape(-1, 2)
    if len(V) < 2:
        return float(np.max(np.hypot(*(q - V[0]).T))) if len(V) else math.inf
    a, d = V[:-1], np.diff(V, axis=0)
    L2 = np.where(np.einsum("ij,ij->i", d, d) > 0, np.einsum("ij,ij->i", d, d), 1.0)
    worst = 0.0
    step = max(1, 2 ** 20 // max(1, len(a)))                   # computation: point-segment pairs per batch
    for i in range(0, len(q), step):
        r = q[i:i + step, None, :] - a[None]
        t = np.clip(np.einsum("mij,ij->mi", r, d) / L2[None], 0.0, 1.0)
        worst = max(worst, float(np.max(np.min(np.sum((r - t[..., None] * d[None]) ** 2, axis=2), axis=1))))
    return math.sqrt(worst)


def _curve_dist(A3, B3, C3, D3, P: np.ndarray, h0: np.ndarray, o: float, forward: bool) -> np.ndarray:
    """Row-wise distance of points P (m, 2) to the curve C(h) = H(h) + o * n(h), H the cubic with power
    coefficients A3..D3 (shared (2,) or per row (m, 2)), n the right normal of the travel tangent (H' for
    forward, -H' otherwise), h in [0, 1]. The foot is found on H (an offset curve has its foot at the same
    parameter): Newton on (H - P).H' = 0 from h0, clamped to [0, 1]; the distance is |P - C(h*)|, exact at
    an interior foot, an upper bound where the foot is clamped to an end."""
    h = np.asarray(h0, float).reshape(-1, 1).copy()
    Q = P - D3                                  # local frame of the cubic: no cancellation of map coordinates
    last = math.inf
    for _ in range(_FOOT_MAX):
        H = ((A3 * h + B3) * h + C3) * h
        H1 = (3.0 * A3 * h + 2.0 * B3) * h + C3
        H2 = 6.0 * A3 * h + 2.0 * B3
        r = H - Q
        g = np.sum(r * H1, axis=1, keepdims=True)
        gp = np.sum(H1 * H1, axis=1, keepdims=True) + np.sum(r * H2, axis=1, keepdims=True)
        step = np.divide(g, gp, out=np.zeros_like(g), where=gp > 0)
        hn = np.clip(h - step, 0.0, 1.0)
        big = float(np.max(np.abs(hn - h))) if len(h) else 0.0
        h = hn
        if big <= _FOOT_TOL or big >= last:
            break
        last = big
    H = ((A3 * h + B3) * h + C3) * h + D3
    if o != 0.0:
        T = (3.0 * A3 * h + 2.0 * B3) * h + C3
        if not forward:
            T = -T
        T = T / np.linalg.norm(T, axis=1, keepdims=True)
        H = H + o * np.stack([-T[:, 1], T[:, 0]], axis=1)
    return np.hypot(*(P - H).T)


def _blend_curve_dist(A3, B3, C3, D3, P: np.ndarray, h0: np.ndarray, o: float, forward: bool, tk: np.ndarray,
                      wk: np.ndarray, g0: np.ndarray, g1: np.ndarray) -> np.ndarray:
    """Row-wise distance of points P (m, 2) to E(h) = H(h) + o n(h) + (1 - w) g0 + w g1 (a look-change hull
    edge, §2.3.4): H, n as in `_curve_dist`, w(tau) the piecewise-linear interpolation of wk over the travel
    parameters tk (tau = h forward, 1 - h backward; the road-centre arclength fraction, as the snapping
    residual's blend). Newton on (E - P).E' = 0 from h0, clamped to [0, 1], with the exact E' = H' + o n' +
    w' (g1 - g0) (w' the slope of the interval holding tau); the Newton derivative uses E'.E' + (E - P).H''
    (the o n'' term left out: it changes the rate, not the root). Distance |P - E(h*)|: exact at an interior
    foot, an upper bound where the foot is clamped to an end."""
    h = np.asarray(h0, float).reshape(-1, 1).copy()
    Q = P - D3                                  # local frame of the cubic
    g0 = np.asarray(g0, float)
    dg = np.asarray(g1, float) - g0
    sgn = 1.0 if forward else -1.0
    m = len(tk) - 1

    def ev(h):
        H = ((A3 * h + B3) * h + C3) * h
        H1 = (3.0 * A3 * h + 2.0 * B3) * h + C3
        H2 = 6.0 * A3 * h + 2.0 * B3
        T, dT = sgn * H1, sgn * H2
        nt = np.linalg.norm(T, axis=1, keepdims=True)
        N = np.stack([-T[:, 1], T[:, 0]], axis=1) / nt
        N1 = np.stack([-dT[:, 1], dT[:, 0]], axis=1) / nt - N * (np.sum(T * dT, axis=1, keepdims=True) / nt ** 2)
        tau = (h if forward else 1.0 - h)[:, 0]
        j = np.clip(np.searchsorted(tk, tau, side="right") - 1, 0, m - 1)
        sl = (wk[j + 1] - wk[j]) / (tk[j + 1] - tk[j])
        w = (wk[j] + (tau - tk[j]) * sl)[:, None]
        E = H + o * N + g0 + w * dg
        E1 = H1 + o * N1 + (sgn * sl)[:, None] * dg
        return E, E1, H2

    last = math.inf
    for _ in range(_FOOT_MAX):
        E, E1, H2 = ev(h)
        r = E - Q
        g = np.sum(r * E1, axis=1, keepdims=True)
        gp = np.sum(E1 * E1, axis=1, keepdims=True) + np.sum(r * H2, axis=1, keepdims=True)
        step = np.divide(g, gp, out=np.zeros_like(g), where=gp > 0)
        hn = np.clip(h - step, 0.0, 1.0)
        big = float(np.max(np.abs(hn - h))) if len(h) else 0.0
        h = hn
        if big <= _FOOT_TOL or big >= last:
            break
        last = big
    E = ev(h)[0]
    return np.hypot(*(Q - E).T)


def _max_dev(dist, m: int) -> np.ndarray:
    """Per segment k < m: max over u in [0, 1] of dist(k, u) (vectorised over segments). A grid of
    _EMAP_GRID interior fractions plus the ends brackets the maximum, golden-section search then refines
    the best bracket to `_EMAP_BRACKET`."""
    if m == 0:
        return np.zeros(0)
    k = np.arange(m)
    g = np.linspace(0.0, 1.0, _EMAP_GRID + 2)
    vals = np.stack([dist(k, np.full(m, u)) for u in g], axis=1)
    j = np.argmax(vals, axis=1)
    best = vals[k, j]
    lo = g[np.maximum(j - 1, 0)]
    hi = g[np.minimum(j + 1, len(g) - 1)]
    phi = (math.sqrt(5.0) - 1.0) / 2.0
    x1 = hi - phi * (hi - lo)
    x2 = lo + phi * (hi - lo)
    f1 = dist(k, x1)
    f2 = dist(k, x2)
    while float(np.max(hi - lo)) > _EMAP_BRACKET:
        left = f1 >= f2                                   # maximum in [lo, x2]
        hi = np.where(left, x2, hi)
        lo = np.where(left, lo, x1)
        x1n = np.where(left, hi - phi * (hi - lo), x2)
        x2n = np.where(left, x1, lo + phi * (hi - lo))
        fe = dist(k, np.where(left, x1n, x2n))
        f1, f2 = np.where(left, fe, f2), np.where(left, f1, fe)
        x1, x2 = x1n, x2n
        best = np.maximum(best, fe)
    return best


def e_map(md, ref: LaneRef, *, s0: float | None = None, s1: float | None = None) -> float:
    """§2.3.4 e_map of a lane (stretch): `LaneGraph.e_map`."""
    return lane_graph(md).e_map(ref, s0=s0, s1=s1)


def span_e_map(md, span: LaneSpan) -> float:
    """§2.3.4 e_map of a LaneSpan: `LaneGraph.span_e_map`."""
    return lane_graph(md).span_e_map(span)


def lane_geometry(md, ref: LaneRef) -> np.ndarray:
    """§3.4: the one centreline of a full LaneRef (`LaneGraph.lane_geometry`)."""
    return lane_graph(md).lane_geometry(ref)


def resolve_prefab_ref(md, pf_uid: int, x: float, z: float, yaw: float,
                       prefer: LaneRef | None = None) -> LaneRef | None:
    """§3.4: the ego's prefab ref resolved geometrically (`LaneGraph.resolve_prefab_ref`)."""
    return lane_graph(md).resolve_prefab_ref(pf_uid, x, z, yaw, prefer)


def traffic_side(md, item: int) -> TrafficSide:
    """§2.4.5: the item's country -> its measured traffic side (`LaneGraph._measure_lht`; D). On the
    current export "left" exactly on uk items."""
    return lane_graph(md).traffic_side(item)


def is_roundabout(md, pf) -> bool:
    """§2.4.2 (rd15, decision): a prefab whose navCurve nextLines graph has a cycle; roundabouts
    are navCurve cycles only (the island rule is withdrawn; `LaneGraph.island` stays as a measurement). The
    circular prefabs without a cycle (ch_2k003, dlc_balt_264, dlc_blke_117, dlc_no_48) are OF33."""
    return bool(lane_graph(md).cycles(pf.token))


def _r_half() -> float:
    """§2.4.2 r/2: half the §4.1 raster cell r (R), the planner's geometric resolution."""
    return raster_cell(W, LegalLimits().w_body) / 2.0


@dataclass(frozen=True)
class Island:
    """§2.4.2 island rule of one prefab description (prefab space), evaluated as specified (every
    entry-to-exit branch, r/2), not applied (`is_roundabout`). Measured on the map (one description per
    token): true on 153 of the 158 descriptions with a navCurve cycle; false on 5 (r2xr2_t_sw_roundabout_4m
    and _ai_straight, its uk twin, blke_r2_tram_x_r2_no_offset_t_sw_round_narrow, un_round_spec_2-2_..._55m),
    where bypass lanes that never enter the circle wind the other way; opposite orientation on 2 (the
    motorway cross hw3-2_x_hw3-2 and its uk twin); true on 44 descriptions without a cycle, nearly all
    level crossings and road x tram crossings: in right-hand traffic every lane of a crossing keeps the
    junction centre on its left (lanes are offset W/2 from the road centre line, so a through lane passes c
    at about W/2 > r/2), so all wind one way and four arms cover the circle. Of the four circular prefabs
    without a cycle, dlc_balt_264 qualifies; ch_2k003 does not (one tram track winds the other way),
    dlc_blke_117 does not (seven near-straight bypass branches wind +4..+168 deg), dlc_no_48 does not.
    c = centroid of the description's node
    positions. ok when every entry-to-exit branch keeps more than r/2 from c (`min_dist`), every branch
    winds around c in the same sense (`wind`: the sum of its polar-angle increments about c, rad; + =
    increasing polar angle atan2(z, x), i.e. turning right / clockwise in the map frame, - = anticlockwise),
    and the branches' polar-angle intervals together cover the full circle (`covered`). `exit_s` per branch
    index: the island exit point (§2.4.2 "Exit"); `exit_via` the branch index that winds farther and shares
    the curve ending there (None: no branch winds farther; the exit point is then the start of the final
    stretch over which the distance from c grows monotonically), `exit_curve` the position of that shared
    curve in our chain (-1 without one)."""
    ok: bool
    centre: tuple[float, float]
    sense: int                                   # +1 / -1 common winding sign; 0 if the branches disagree
    min_dist: float
    covered: bool
    wind: dict
    exit_s: dict
    exit_via: dict
    exit_curve: dict


def _polar_wind(p: np.ndarray, c: np.ndarray) -> tuple[float, float]:
    """(winding of polyline p about c: the sum of its polar-angle increments, rad; start polar angle).
    Each segment subtends less than pi unless it passes through c, so the sum of the wrapped vertex
    increments is the polyline's exact winding."""
    a = np.arctan2(p[:, 1] - c[1], p[:, 0] - c[0])
    da = np.diff(a)
    da = (da + math.pi) % (2.0 * math.pi) - math.pi
    return float(np.sum(da)), float(a[0])


def _covers_circle(iv: list[tuple[float, float]]) -> bool:
    """Whether intervals [a, b] of polar angle (b >= a, unwrapped) cover the full circle."""
    two = 2.0 * math.pi
    parts = []
    for a, b in iv:
        if b - a >= two:
            return True
        a0 = a % two
        b0 = a0 + (b - a)
        if b0 > two:
            parts += [(a0, two), (0.0, b0 - two)]
        else:
            parts.append((a0, b0))
    parts.sort()
    reach = 0.0
    for a, b in parts:
        if a > reach:
            return False
        reach = max(reach, b)
    return reach >= two


def _island_rule(mdesc, brs: list[PrefabBranch]) -> Island:
    """Evaluate the §2.4.2 island rule on a description (`Island`)."""
    nodes = np.asarray([(n[0], n[1]) for n in mdesc.nodes], float)
    c = nodes.mean(axis=0) if len(nodes) else np.zeros(2)
    tol = _r_half()
    wind, start, mind = {}, {}, math.inf
    for b in brs:
        p = _dedupe(np.asarray(mdesc.branches[b.index].pts, float))
        if len(p) < 2:
            continue
        w, a0 = _polar_wind(p, c)
        wind[b.index], start[b.index] = w, a0
        mind = min(mind, _point_poly_dist(c, p))
    signs = {int(np.sign(w)) for w in wind.values()}
    sense = signs.pop() if len(signs) == 1 else 0
    covered = bool(wind) and _covers_circle([(min(start[i], start[i] + w), max(start[i], start[i] + w))
                                             for i, w in wind.items()])
    ok = bool(wind) and len(wind) == len(brs) and sense != 0 and mind > tol and covered
    exit_s, exit_via, exit_curve = {}, {}, {}
    if ok:
        for b in brs:
            w = abs(wind[b.index])
            farther = [B for B in brs if abs(wind[B.index]) > w]
            jstar, via = -1, None
            for j, cu in enumerate(b.curves):
                for B in farther:
                    if cu in B.curves and j > jstar:
                        jstar, via = j, B.index
                        break
            if jstar >= 0:
                s_e = b.s_curve[jstar + 1] if jstar + 1 < len(b.curves) else b.length
            else:
                p = np.asarray(mdesc.branches[b.index].pts, float)
                cum = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(p, axis=0).T))])
                r = np.hypot(p[:, 0] - c[0], p[:, 1] - c[1])
                k = len(r) - 1
                while k > 0 and r[k - 1] < r[k]:
                    k -= 1
                s_e = float(cum[k])
            exit_s[b.index], exit_via[b.index], exit_curve[b.index] = float(s_e), via, jstar
    return Island(ok, (float(c[0]), float(c[1])), sense, float(mind), bool(covered), wind, exit_s, exit_via,
                  exit_curve)


def _cycle_turn_sign(lg: LaneGraph, token: str) -> float:
    """Sum of the heading changes over the cycle curves: < 0 = circulation turning left (the outside of
    the circle, where exits leave, is on the right)."""
    d = lg.descs[token]
    cyc = lg.cycles(token)
    return float(sum(angdiff(d.cre[c], d.crs[c]) for c in cyc))


def cycle_orientation(lg: LaneGraph, token: str) -> str:
    """§2.4.5 rule 3: "anticlockwise" when the navCurve cycle turns left (heading sum < 0 in the map
    frame, where increasing heading is a right turn), "clockwise" otherwise; "" without a cycle. (The
    island rule's common winding sense, decreasing polar angle = anticlockwise, is `Island.sense`.)"""
    if not lg.cycles(token):
        return ""
    return "anticlockwise" if _cycle_turn_sign(lg, token) < 0 else "clockwise"


def _point_in_polygon(p, poly: np.ndarray) -> bool:
    """Even-odd crossing test of a point against a closed polygon (vertices (M, 2))."""
    x, y = float(p[0]), float(p[1])
    xa, ya = poly[:, 0], poly[:, 1]
    xb, yb = np.roll(xa, -1), np.roll(ya, -1)
    cross = (ya > y) != (yb > y)
    with np.errstate(divide="ignore", invalid="ignore"):
        xi = xa + (y - ya) * (xb - xa) / (yb - ya)
    return bool(np.count_nonzero(cross & (x < xi)) % 2)


def departure_side(d: _Desc, br: PrefabBranch, cyc: frozenset[int]) -> str | None:
    """§2.4.5 rule 4: the physical side to which the branch leaves the navCurve cycle, from the geometry.
    The circulating loop is the cycle walked from the curve that continues the circulation at the
    departure point (the cycle successor of the branch's last cycle curve other than the exit curve)
    until it closes. A loop turning left (heading sum < 0; anticlockwise) has its outside on the right.
    The branch departs to the outside when the exit curve's end point lies outside the loop polygon and
    to the inside otherwise; the side follows from the loop's turning sense. None when the branch does
    not leave a cycle or no continuing cycle curve exists."""
    idx = [j for j, c in enumerate(br.curves) if c in cyc]
    if not idx or idx[-1] + 1 >= len(br.curves):
        return None
    c_last, c_exit = br.curves[idx[-1]], br.curves[idx[-1] + 1]
    cont = [c for c in d.nxt[c_last] if c in cyc and c != c_exit]
    if not cont:
        return None
    loop, turn, c = [], 0.0, cont[0]
    for _ in range(len(cyc)):
        p, _t = hermite_pt(d.cs[c], d.crs[c], d.ce[c], d.cre[c], _n_samples(d.cs[c], d.ce[c], _BRANCH_STEP))
        loop.append(p[:-1])
        turn += angdiff(float(d.cre[c]), float(d.crs[c]))
        nx = [x for x in d.nxt[c] if x in cyc]
        if not nx or nx[0] == cont[0]:
            break
        turn += angdiff(float(d.crs[nx[0]]), float(d.cre[c]))
        c = nx[0]
    poly = np.concatenate(loop)
    if len(poly) < 3:
        return None
    outside = not _point_in_polygon(d.ce[c_exit], poly)
    left_turning = turn < 0
    return "right" if outside == left_turning else "left"


def branch_heading_change(d: _Desc, br: PrefabBranch) -> float:
    """Unwrapped heading change along a branch (rad, + = right): the sum of each curve's change and of
    the heading steps between consecutive curves (a full circle counts 2 pi)."""
    h = 0.0
    for j, c in enumerate(br.curves):
        h += angdiff(float(d.cre[c]), float(d.crs[c]))
        if j:
            h += angdiff(float(d.crs[c]), float(d.cre[br.curves[j - 1]]))
    return h


def approach_classes(md, pf, entry_idx: int) -> dict[int, str]:
    """§2.4.5 rule 5, HC r.186 (left-hand traffic only): approach signal per exit node of a roundabout
    entry, by the rank of the exit's heading change from the entry heading (unwrapped along the shortest
    branch from any entry lane, i.e. in circulation order):
      * the first exit when it is a near-side turn (a turn by §2.4.2, i.e. not the through exit, with
        its heading change to the near side) -> the near side ("left");
      * an exit past straight ahead (heading change beyond the through exit of §2.4.2; beyond 0 when
        the entry has no through exit), including a full circle back to the entry -> the far side
        ("right");
      * any other exit (intermediate) -> "none".
    Right-hand traffic: every exit "none" (StVO §8(1a) sentence 2 forbids the entry signal)."""
    lg = lane_graph(md)
    d = lg.desc(pf)
    brs = lg.branches(pf, entry_idx)
    if d is None or not brs:
        return {}
    if not lg.is_lht(pf.uid):
        return {b.end: "none" for b in brs}
    best: dict[int, tuple[float, float]] = {}
    for b in brs:
        h = branch_heading_change(d, b)
        if b.end not in best or b.length < best[b.end][1]:
            best[b.end] = (h, b.length)
    dh = {e: h for e, (h, _l) in best.items()}
    near = -1.0                                         # left-hand traffic: the near side is the left
    th = through_exit({e: (h, 0.0) for e, h in dh.items()})
    straight = dh[th] if th is not None else 0.0
    first = min(dh, key=lambda e: dh[e])                # circulation order = ascending heading change
    out = {}
    for e, h in dh.items():
        if e == first and e != th and h * near > _HEADING_RES:   # the first exit, a near-side turn (§2.4.2)
            out[e] = "left"
        elif h - straight > _HEADING_RES:
            out[e] = "right"
        else:
            out[e] = "none"
    return out


def _exit_reps(d: _Desc, brs: list[PrefabBranch]) -> dict[int, tuple[float, float, PrefabBranch]]:
    """Per exit node: (net heading change wrapped to [-pi, pi), lateral offset, representative branch);
    see `exit_geometry`. Among branches with the same |net change| - the same exit reached directly and
    by a loop - the representative is the direct one (fewest full turns), then the one continuing the
    lane (least |lateral offset|), then the shorter."""
    c0 = brs[0].curves[0]
    h_in = float(d.crs[c0])
    right = np.array([-math.sin(h_in), math.cos(h_in)])
    out: dict[int, tuple[float, float, PrefabBranch]] = {}
    key: dict[int, tuple[float, float, float, float]] = {}
    for b in brs:
        c1 = b.curves[-1]
        g = (angdiff(float(d.cre[c1]), h_in), float((d.ce[c1] - d.cs[c0]) @ right), b)
        loops = abs(round((branch_heading_change(d, b) - g[0]) / (2.0 * math.pi)))   # full turns (integer)
        kb = (abs(g[0]), loops, abs(g[1]), b.length)
        if b.end not in out or kb < key[b.end]:
            out[b.end] = g
            key[b.end] = kb
    return out


def exit_geometry(d: _Desc, brs: list[PrefabBranch]) -> dict[int, tuple[float, float]]:
    """Per exit node reachable from one entry lane: (net heading change from the entry lane to the exit,
    wrapped to [-pi, pi), and the signed lateral offset of the exit point from the entry lane's line;
    + = right in the map frame). The through exit is chosen on these: "through" is the direction one
    leaves in (a loop ramp that ends 90 deg to the left is a left exit, as at a cloverleaf T). Over
    several branches to the same exit node (different exit lanes) the one continuing the lane is taken:
    least (|heading change|, |lateral offset|)."""
    return {e: (h, lat) for e, (h, lat, _b) in _exit_reps(d, brs).items()}


def _argmin_abs(geo: dict[int, tuple[float, float]]) -> list[int]:
    """Exits attaining min |heading change| at the data's heading resolution (`_HEADING_RES`)."""
    m = min(abs(h) for h, _ in geo.values())
    return sorted(e for e, (h, _) in geo.items() if abs(h) - m <= _HEADING_RES)


def through_exit(geo: dict[int, tuple[float, float]]) -> int | None:
    """§2.4.2: through = argmin_e |heading change(e)|, compared at the resolution of the exported
    rotations (`_HEADING_RES`, float32). Ties are resolved from the same geometry:
      * tied exits with the same signed heading change (parallel exits of a fork or a lane split): the
        through exit is the one in line with the entry lane, argmin |lateral offset|;
      * tied exits with opposite heading changes (mirror-symmetric choice, e.g. the stem of a T): there
        is no through exit (None); every exit is a turn.
    Returns None also when |E| <= 1."""
    if len(geo) <= 1:
        return None
    T = _argmin_abs(geo)
    if len(T) == 1:
        return T[0]
    hs = [geo[e][0] for e in T]
    if any(abs(angdiff(a, b)) > _HEADING_RES for a in hs for b in hs):
        return None
    ml = min(abs(geo[e][1]) for e in T)
    T = [e for e in T if abs(geo[e][1]) == ml]
    return T[0] if len(T) == 1 else None


def _feet(T: np.ndarray, Q: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """For points Q (m, 2): the distance to polyline T and the signed offset from the line of T's nearest
    segment (+ = right of T's direction, map frame: right of (dx, dz) is (-dz, dx))."""
    a, dd = T[:-1], np.diff(T, axis=0)
    L2 = np.einsum("ij,ij->i", dd, dd)
    r = Q[:, None, :] - a[None]
    t = np.clip(np.einsum("mij,ij->mi", r, dd) / np.where(L2 > 0, L2, 1.0), 0.0, 1.0)
    f = r - t[..., None] * dd[None]
    dist = np.hypot(f[..., 0], f[..., 1])
    j = np.argmin(dist, axis=1)
    m = np.arange(len(Q))
    rr, dj = r[m, j], dd[j]
    off = (rr[:, 0] * -dj[:, 1] + rr[:, 1] * dj[:, 0]) / np.sqrt(np.where(L2[j] > 0, L2[j], 1.0))
    return dist[m, j], off


def _leave_tol() -> float:
    """The §2.4.2 departure threshold: W/2 (D, §4.1 "W"), our centreline leaving the band of the lane it
    departs from (the through lane, the circulation). The decision text says r/2; at r/2 the rule reads a
    Hermite wobble as the departure: 55 roundabout exits of 2,701 come out on the inside of the circulation
    (an exit curve and the continuing cycle curve share their start; the longer one first bulges 0.25-0.31
    m to the inside, then leaves to the outside: blkw_r2_x_r2_sw_round_narrow and 9 more descriptions), and
    6 more turns than the 17 the decision lists. At W/2 the turn list is exactly those 17 (2,827 of 2,844
    agree with the heading side) and 10 exits leave inwards, all in two gas-station loops (ibe276, 440),
    against 32 for the loop-polygon side. Not confirmed."""
    return W / 2.0


def leave_side(P: np.ndarray, T: np.ndarray, tol: float) -> tuple[str, float] | None:
    """§2.4.2 departure side: the side ("left" / "right") on which polyline P leaves polyline T, the sign of
    P's lateral offset from T where the two first lie more than `tol` apart, and that point's arclength
    along P. The first vertex of P farther than tol from T brackets the point with the vertex before it;
    bisection on that segment to float resolution. None when P never gets farther than tol from T."""
    P = _dedupe(np.asarray(P, float))
    T = _dedupe(np.asarray(T, float))
    if len(P) < 1 or len(T) < 2:
        return None
    dist, _ = _feet(T, P)
    far = np.nonzero(dist > tol)[0]
    if not len(far):
        return None
    i = int(far[0])
    cum = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(P, axis=0).T))])
    if i == 0:
        q, s_q = P[0], 0.0
    else:
        a, b = P[i - 1], P[i]
        lo, hi = 0.0, 1.0
        while True:
            mid = 0.5 * (lo + hi)
            if not lo < mid < hi:
                break
            if _feet(T, (a + mid * (b - a))[None])[0][0] > tol:
                hi = mid
            else:
                lo = mid
        q, s_q = a + hi * (b - a), float(cum[i - 1] + hi * (cum[i] - cum[i - 1]))
    off = float(_feet(T, q[None])[1][0])
    return ("right" if off > 0 else "left"), s_q


def _from_s(p: np.ndarray, s0: float) -> np.ndarray:
    """The part of polyline p from its arclength s0 on (first point interpolated)."""
    p = _dedupe(np.asarray(p, float))
    cum = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(p, axis=0).T))])
    k = cum > s0
    return np.vstack([_poly_at(p, cum, s0)[None], p[k]])


def roundabout_exit(md, pf, br: PrefabBranch) -> tuple[float, str] | None:
    """§2.4.2 / §2.4.5 rule 4: (departure point s along the branch, exit side) of a branch that leaves a
    roundabout's navCurve cycle; None for a branch that does not enter the cycle (a bypass) or a prefab
    without a cycle. The departure point is where the chain leaves the cycle. The side is the departure side
    measured as for a turn (`leave_side`, `_leave_tol`) against the branch that winds farther: one that
    continues on the cycle after our last cycle curve (the one with the most cycle curves after it), both
    from the start of that shared curve. Without such a branch, or when the two never get that far apart,
    the loop-polygon side (`departure_side`), else the outside of the circulation."""
    lg = lane_graph(md)
    d = lg.desc(pf)
    cyc = lg.cycles(pf.token)
    if d is None or br.cycle_exit_s is None or not cyc:
        return None
    idx = [j for j, c in enumerate(br.curves) if c in cyc]
    if not idx:
        return None
    j = idx[-1]
    c_last = br.curves[j]
    via, best = None, -1
    for B in lg.branches(pf):
        if c_last not in B.curves:
            continue
        m = B.curves.index(c_last)
        if m + 1 >= len(B.curves) or B.curves[m + 1] not in cyc:
            continue
        n_more = 0
        while m + 1 + n_more < len(B.curves) and B.curves[m + 1 + n_more] in cyc:
            n_more += 1
        if n_more > best:
            best, via = n_more, B
    got = None
    if via is not None:
        P = _from_s(lg.branch_pts(pf, br), br.s_curve[j])
        T = _from_s(lg.branch_pts(pf, via), via.s_curve[via.curves.index(c_last)])
        got = leave_side(P, T, _leave_tol())
    if got is not None:
        return float(br.cycle_exit_s), got[0]
    outside = "right" if _cycle_turn_sign(lg, pf.token) < 0 else "left"
    return float(br.cycle_exit_s), (departure_side(d, br, cyc) or outside)


def heading_side(md, pf, entry_idx: int, exit_idx: int, lane: int) -> str | None:
    """The side of the unwrapped heading change of our branch (the shortest from `lane` to exit_idx)
    relative to the through exit's (relative to the entry lane without a through exit; the lateral offset
    where the change carries no sign). The §2.4.2 signal side where there is no through exit; elsewhere
    listed beside the departure side (§6.2 test_turn_definition). None when no such branch."""
    lg = lane_graph(md)
    d = lg.desc(pf)
    ours = lg.branches(pf, entry_idx, exit_idx, lane) if d is not None else []
    if not ours:
        return None
    br = min(ours, key=lambda b: b.length)
    reps = _exit_reps(d, lg.branches(pf, entry_idx, None, lane))
    geo = {e: (h, lat) for e, (h, lat, _b) in reps.items()}
    th = through_exit(geo)
    h = branch_heading_change(d, br)
    lat = geo[exit_idx][1]
    if th is not None and th != exit_idx:
        h -= branch_heading_change(d, reps[th][2])
        lat -= geo[th][1]
    return _side(h, lat)


def _side(rel_h: float, rel_lat: float) -> str:
    """Side from the signed heading change (+ = right; unwrapped, so its sign is the turning sense even
    beyond +-pi); when it carries no sign at the heading resolution (parallel exits) the signed lateral
    offset decides."""
    if abs(rel_h) > _HEADING_RES:
        return "right" if rel_h > 0 else "left"
    return "right" if rel_lat > 0 else "left"


def turn_of(md, pf, entry_idx: int, exit_idx: int, lane: int | None = None) -> TurnSpec | None:
    """§2.4.2 turn definition. entry_idx / exit_idx are prefab-description node indices
    (`md.prefab_node_index`). `lane` (extension, optional) is the entry rank; when it is None every entry
    lane whose branches reach exit_idx is evaluated in rank order and the first turn found is returned.
    Our branch is the shortest from the entry lane to exit_idx.

    * Roundabout (navCurve cycle) and a branch that enters the cycle: kind
      "roundabout_exit"; s_branch = the departure point, side = the departure side against the branch
      that winds farther (`roundabout_exit`, §2.4.5 rule 4), approach_side = HC r.186 class
      (`approach_classes`, rule 5; "none" in right-hand traffic).
    * Otherwise E = exit nodes reachable from the entry lane; |E| = 1 -> None (no choice to signal);
      through = `through_exit` (argmin |net heading change|, exact ties resolved there); our branch is a
      turn iff its exit is not the through exit. The signal side (decision) is the side on
      which our branch leaves the through branch: the sign of our centreline's lateral offset from the
      through branch's centreline where the two first lie more than W/2 apart (`leave_side`,
      `_leave_tol`: the text says r/2, see there). Without a through exit it is the side of the unwrapped
      heading change along our branch (`heading_side`).
    s_branch / s_end are arclengths along the branch (0 = branch start, s_end = branch length)."""
    lg = lane_graph(md)
    d = lg.desc(pf)
    if d is None:
        return None
    lanes = [lane] if lane is not None else sorted({b.lane for b in lg.branches(pf, entry_idx, exit_idx)})
    for ln in lanes:
        ours = [b for b in lg.branches(pf, entry_idx, exit_idx, ln)]
        if not ours:
            continue
        br = min(ours, key=lambda b: b.length)
        rb = roundabout_exit(md, pf, br)
        if rb is not None:
            app = approach_classes(md, pf, entry_idx).get(exit_idx, "none")
            return TurnSpec("roundabout_exit", rb[1], rb[0], br.length, app)
        reps = _exit_reps(d, lg.branches(pf, entry_idx, None, ln))
        if len(reps) <= 1:
            continue
        th = through_exit({e: (h, lat) for e, (h, lat, _b) in reps.items()})
        if th == exit_idx:
            continue
        side = None
        if th is not None:
            got = leave_side(lg.branch_pts(pf, br), lg.branch_pts(pf, reps[th][2]), _leave_tol())
            side = got[0] if got is not None else None
        if side is None:                                  # no through exit (or never apart): heading side
            side = heading_side(md, pf, entry_idx, exit_idx, ln)
        return TurnSpec("turn", side, 0.0, br.length)
    return None


def through_exits(md, pf, entry_idx: int, lane: int, literal: bool = False) -> list[int]:
    """Through exit(s) of one entry lane (the §6.2 uniqueness test). literal=True: every exit attaining
    the minimum |heading change| at the heading resolution (the definition without the tie rules of
    `through_exit`)."""
    lg = lane_graph(md)
    d = lg.desc(pf)
    alln = lg.branches(pf, entry_idx, None, lane)
    if d is None or not alln:
        return []
    geo = exit_geometry(d, alln)
    if literal:
        return _argmin_abs(geo)
    th = through_exit(geo)
    return [] if th is None else [th]


def _lat_sign(origin, heading: float, pts) -> float:
    """Mean signed lateral offset of pts from origin in the frame of heading (+ = right, map frame)."""
    right = np.array([-math.sin(heading), math.cos(heading)])
    return float(np.mean([(np.asarray(p, float) - np.asarray(origin, float)) @ right for p in pts]))


def merge_of(md, pf, entry_idx: int, exit_idx: int, lane: int) -> TurnSpec | None:
    """§2.4.2 lane join inside a prefab: the first curve c of our branch with trafficRule "lane_join".
    The joined lane and its side (sign only) come from the navCurve topology, in this order:
      1. other curves feed c besides our previous curve p (lanes converge at c's start): the side of
         their starts relative to p; window = p (s from p's start to c's start);
      2. other curves share c's successor: the side of their starts relative to c; window = c;
      3. c is an exit lane of a node: the joined lane is the nearest lane of that node's `outputLanes`
         not itself marked lane_join (the merge completes on the next item); the side of its end
         relative to c's end; window = c's start to the branch end.
    None when no joined lane can be identified (e.g. every exit lane of the node is lane_join; the
    item-level lane-count decrease then applies)."""
    lg = lane_graph(md)
    d = lg.desc(pf)
    if d is None:
        return None
    for br in lg.branches(pf, entry_idx, exit_idx, lane):
        for j, c in enumerate(br.curves):
            if d.rule[c] != "lane_join":
                continue
            s1 = br.s_curve[j + 1] if j + 1 < len(br.curves) else br.length
            if j > 0:
                p = br.curves[j - 1]
                feeders = [o for o in d.prv[c] if o != p]
                if feeders:
                    lat = _lat_sign(d.cs[p], float(d.crs[p]), [d.cs[o] for o in feeders])
                    return TurnSpec("merge", "right" if lat > 0 else "left", br.s_curve[j - 1], br.s_curve[j])
            others = [o for nx in d.nxt[c] for o in d.prv[nx] if o != c]
            if others:
                lat = _lat_sign(d.cs[c], float(d.crs[c]), [d.cs[o] for o in others])
                return TurnSpec("merge", "right" if lat > 0 else "left", br.s_curve[j], s1)
            for outs in d.outputs:
                if c not in outs:
                    continue
                k = outs.index(c)
                cand = sorted((abs(i - k), i) for i, o in enumerate(outs) if d.rule[o] != "lane_join")
                if not cand:
                    break
                near = [outs[i] for dist, i in cand if dist == cand[0][0]]
                if len(near) != 1:
                    break                        # joined lanes on both sides at equal rank distance
                lat = _lat_sign(d.ce[c], float(d.cre[c]), [d.ce[near[0]]])
                return TurnSpec("merge", "right" if lat > 0 else "left", br.s_curve[j], br.length)
            return None
    return None


# ----------------------------------------------------------------------------------------------------
# §2.3.7 road regime and §2.4.2 parallel sections
# ----------------------------------------------------------------------------------------------------
try:                                                    # §3.4 contract types (P0); same fields if absent
    from .contracts import LcRegime  # type: ignore[attr-defined]
except ImportError:                                     # pragma: no cover - until P0 adds the type
    LcRegime = Literal["r79", "general"]
try:
    from .contracts import ParallelSection as _ParallelSectionBase  # type: ignore[attr-defined]
except ImportError:                                     # pragma: no cover - until P0 adds the type
    @dataclass(frozen=True)
    class _ParallelSectionBase:
        prefab_uid: int
        lane_a: LaneRef
        lane_b: LaneRef
        s0: float
        s1: float

_R79_CLASSES = frozenset({"motorway", "expressway"})    # D: §2.3.7 lane classes of R79 Category C roads


def lc_regime(md, item: int, forward: bool | None = None) -> LcRegime:
    """§2.3.7 road regime (D): "r79" on a road item whose truck lanes in one travel direction are at
    least two and all motorway or expressway class (`token_class` of the look's lane tokens); "general"
    on every other item, prefabs included (a lane-pair stretch takes the strictest regime of its road
    items, §2.3.7). forward=None: either direction qualifies (the strictest of the two)."""
    if item not in md.roads:
        return "general"
    lg = lane_graph(md)
    for fw in ((True, False) if forward is None else (bool(forward),)):
        toks = lg.lane_tokens(item, fw)
        lanes = lg.truck_lanes(item, fw)
        if len(lanes) >= 2 and all(token_class(toks[k]) in _R79_CLASSES for k in lanes):
            return "r79"
    return "general"


@dataclass(frozen=True)
class ParallelSection(_ParallelSectionBase):
    """§3.4 ParallelSection (lane_a / lane_b are full refs, `LaneRef.branch` included), plus (extension)
    the positions of the two branches in `LaneGraph.branches(pf)` (desc branch order) and the physical
    side of lane_b seen from lane_a. s is along `lane_geometry(lane_a)`: arclength as the cumulative sum
    of its segment lengths (repeated points dropped)."""
    branch_a: int = -1
    branch_b: int = -1
    side: str = ""


def _dedupe(pts: np.ndarray) -> np.ndarray:
    """Drop repeated consecutive points (zero-length segments add no arclength and have no tangent)."""
    p = np.asarray(pts, float)
    if len(p) < 2:
        return p
    keep = np.concatenate([[True], np.any(p[1:] != p[:-1], axis=1)])
    return p[keep]


def _side_by_side(P, TA, A0, D, L2, first, last, w: float, tol: float):
    """Per point P[k] of lane a (unit tangent TA[k]) against candidate segments of polyline b (A0, D,
    L2 = |D|^2, first / last = the segment is b's first / last; each (K, J, ...) or (J, ...) broadcast):
    (side by side?, side value). Side by side iff the exact nearest point of b is abreast (its foot lies
    on b, not beyond b's ends), b there runs in the same direction (positive tangent dot product), and
    the distance is w +- tol. side value > 0: b is on the right of a (map frame)."""
    rel = P[:, None, :] - A0
    t = np.sum(rel * D, axis=-1) / L2
    Q = A0 + np.clip(t, 0.0, 1.0)[..., None] * D
    dd = P[:, None, :] - Q
    d2 = np.sum(dd * dd, axis=-1)
    j = np.argmin(d2, axis=1)                          # ties: the lowest segment index
    k = np.arange(len(P))
    tj = t[k, j]
    fj = np.broadcast_to(first, d2.shape)[k, j]
    lj = np.broadcast_to(last, d2.shape)[k, j]
    abreast = ~((fj & (tj < 0.0)) | (lj & (tj > 1.0)))
    Dj = np.broadcast_to(D, d2.shape + (2,))[k, j]
    tb = Dj / np.sqrt(np.broadcast_to(L2, d2.shape)[k, j])[:, None]
    same = np.sum(TA * tb, axis=1) > 0.0
    dist = np.sqrt(d2[k, j])
    q = np.broadcast_to(Q, d2.shape + (2,))[k, j]
    side = np.sum((q - P) * np.stack([-TA[:, 1], TA[:, 0]], axis=1), axis=1)
    return abreast & same & (np.abs(dist - w) <= tol), side


class _PairSetup:
    """Phase 1 of `parallel_intervals` for one polyline pair: the predicate at the evaluation points of a
    and the brackets (consecutive evaluation points with different values) to refine."""
    __slots__ = ("sv", "ok", "side", "lo", "hi", "lo_ok", "p0", "s_base", "u", "cand")

    def __init__(self, a: np.ndarray, b: np.ndarray, w: float, tol: float):
        seg = np.diff(a, axis=0)
        sl = np.linalg.norm(seg, axis=1)
        cum = np.concatenate([[0.0], np.cumsum(sl)])
        ua = seg / sl[:, None]
        A0, D = b[:-1], np.diff(b, axis=0)
        L2 = np.sum(D * D, axis=1)
        nseg = len(D)
        first = np.arange(nseg) == 0
        last = np.arange(nseg) == nseg - 1
        # evaluation points: a's vertices, a subdivision of every segment of a at spacing <= tol, and the
        # foot of each of b's vertices on its nearest segment of a. A pass through the band takes an
        # arclength >= 2 tol, so no such pass falls between two evaluation points.
        rel = b[:, None, :] - a[None, :-1, :]
        tt = np.clip(np.sum(rel * seg[None], axis=-1) / (sl * sl)[None, :], 0.0, 1.0)
        dq = rel - tt[..., None] * seg[None, :, :]
        jn = np.argmin(np.sum(dq * dq, axis=-1), axis=1)
        feet = cum[:-1][jn] + tt[np.arange(len(b)), jn] * sl[jn]
        # segments of a that b can reach (a vertex within w + tol + both segment lengths of b's
        # vertices); elsewhere the predicate is False and only the vertices are kept
        dv = np.sqrt(np.min(np.sum((a[:, None, :] - b[None, :, :]) ** 2, axis=-1), axis=1))
        reach = w + tol + float(np.sqrt(L2.max()))
        near = np.minimum(dv[:-1], dv[1:]) <= reach + sl
        m = np.where(near, np.ceil(sl / tol), 1).astype(int)
        sub = np.concatenate([cum[i] + sl[i] * np.arange(1, m[i]) / m[i] for i in np.nonzero(m > 1)[0]] + [cum])
        sv = np.unique(np.concatenate([sub, feet]))
        ia = np.clip(np.searchsorted(cum, sv, side="right") - 1, 0, len(sl) - 1)
        ev = near[ia] | near[np.maximum(ia - 1, 0)]
        ok = np.zeros(len(sv), bool)
        side = np.zeros(len(sv))
        if ev.any():
            P = a[ia[ev]] + (sv[ev] - cum[ia[ev]])[:, None] * ua[ia[ev]]
            ok[ev], side[ev] = _side_by_side(P, ua[ia[ev]], A0[None], D[None], L2[None], first[None],
                                             last[None], w, tol)
        self.sv, self.ok, self.side = sv, ok, side
        ch = np.nonzero(ok[1:] != ok[:-1])[0]
        self.lo, self.hi, self.lo_ok = sv[ch].copy(), sv[ch + 1].copy(), ok[ch].copy()
        # every bracket lies inside one segment of a (all vertices of a are evaluation points)
        ib = np.clip(np.searchsorted(cum, (self.lo + self.hi) / 2.0, side="right") - 1, 0, len(sl) - 1)
        self.p0, self.s_base, self.u = a[ib], cum[ib], ua[ib]
        # candidate segments of b per bracket: any segment that can be nearest to some point of the
        # bracket is within (nearest distance at the midpoint + half the bracket) + half the bracket
        mid = self.p0 + ((self.lo + self.hi) / 2.0 - self.s_base)[:, None] * self.u
        half = (self.hi - self.lo) / 2.0
        rel = mid[:, None, :] - A0[None]
        tq = np.clip(np.sum(rel * D[None], axis=-1) / L2[None], 0.0, 1.0)
        dm = np.sqrt(np.sum((rel - tq[..., None] * D[None]) ** 2, axis=-1))
        self.cand = [(np.nonzero(dm[i] - half[i] <= dm[i].min() + half[i])[0], A0, D, L2, first, last)
                     for i in range(len(ch))]


def _refine(setups: list[_PairSetup], w: float, tol: float) -> None:
    """Phase 2: bisection of every bracket of every pair at once, down to float exhaustion; afterwards
    lo / hi are adjacent floats around each change of the predicate."""
    rows = [(si, i) for si, st in enumerate(setups) for i in range(len(st.lo))]
    if not rows:
        return
    J = max(len(setups[si].cand[i][0]) for si, i in rows)
    T = len(rows)
    A0c = np.zeros((T, J, 2))
    Dc = np.zeros((T, J, 2))
    L2c = np.ones((T, J))
    Fc = np.zeros((T, J), bool)
    Lc = np.zeros((T, J), bool)
    lo, hi, lo_ok = np.zeros(T), np.zeros(T), np.zeros(T, bool)
    p0, sb, u = np.zeros((T, 2)), np.zeros(T), np.zeros((T, 2))
    for r, (si, i) in enumerate(rows):
        st = setups[si]
        idx, A0, D, L2, first, last = st.cand[i]
        idx = np.concatenate([idx, np.full(J - len(idx), idx[0])])   # pad with a repeated candidate
        A0c[r], Dc[r], L2c[r], Fc[r], Lc[r] = A0[idx], D[idx], L2[idx], first[idx], last[idx]
        lo[r], hi[r], lo_ok[r] = st.lo[i], st.hi[i], st.lo_ok[i]
        p0[r], sb[r], u[r] = st.p0[i], st.s_base[i], st.u[i]
    for _ in range(2100):                               # > float exponent range; ends on exhaustion
        mid = (lo + hi) / 2.0
        act = np.nonzero((mid > lo) & (mid < hi))[0]
        if not len(act):
            break
        m = mid[act]
        P = p0[act] + (m - sb[act])[:, None] * u[act]
        m_ok, _sd = _side_by_side(P, u[act], A0c[act], Dc[act], L2c[act], Fc[act], Lc[act], w, tol)
        same = m_ok == lo_ok[act]
        lo[act[same]] = m[same]
        hi[act[~same]] = m[~same]
    for r, (si, i) in enumerate(rows):
        setups[si].lo[i], setups[si].hi[i] = lo[r], hi[r]


def _intervals(st: _PairSetup) -> list[tuple[float, float, str]]:
    """Maximal intervals from the refined setup; each end is a point where the predicate holds."""
    ok, sv = st.ok, st.sv
    bnd = np.where(st.lo_ok, st.lo, st.hi)
    starts = ([float(sv[0])] if ok[0] else []) + [float(x) for x, l in zip(bnd, st.lo_ok) if not l]
    ends = [float(x) for x, l in zip(bnd, st.lo_ok) if l] + ([float(sv[-1])] if ok[-1] else [])
    # runs of True evaluation points, in order: one per interval; the side of b cannot change along a run
    runs = np.nonzero(ok & ~np.concatenate([[False], ok[:-1]]))[0]
    out = []
    for (s0, s1), i0 in zip(zip(starts, ends), runs):
        if s1 > s0:
            out.append((s0, s1, "right" if st.side[i0] > 0 else "left"))
    return out


def parallel_intervals(a: np.ndarray, b: np.ndarray, w: float = W, tol: float | None = None
                       ) -> list[tuple[float, float, str]]:
    """§2.4.2 parallel section of polyline a against polyline b (both in travel order): the maximal
    arclength intervals [s0, s1] along a over which b runs side by side at w +- tol (`_side_by_side`),
    with the physical side of b ("left" / "right"). tol defaults to r / 2 (r = §2.3.4 raster cell,
    §4.1 R). Exact for the polylines: the predicate is evaluated at a's vertices, a subdivision of a at
    spacing <= tol and the feet of b's vertices on a, and every change between two evaluation points is located by
    bisection down to the float resolution; each returned end is a point where the predicate holds (the
    interval is inside the exact set). Every interval reached by a pass through the band is found
    (evaluation spacing <= tol, a pass is >= 2 tol long); a piece shorter than tol bounded only by the
    abreast / direction conditions can be missed, below the planner's resolution r (§2.3.4). A gore
    (distance > w + tol) or a crossing ends an interval."""
    if tol is None:
        tol = raster_cell(W, LegalLimits().w_body) / 2.0
    a = _dedupe(a)
    b = _dedupe(b)
    if len(a) < 2 or len(b) < 2:
        return []
    st = _PairSetup(a, b, w, tol)
    if not st.ok.any():
        return []
    _refine([st], w, tol)
    return _intervals(st)


def _token_sections(lg: "LaneGraph", pf, tol: float) -> list[tuple[int, int, float, float, str]]:
    """(branch index a, branch index b, s0, s1, side) for every ordered branch pair of one prefab's
    description (distances and arclengths do not depend on the placement)."""
    brs = lg.branches(pf)
    pts = [_dedupe(lg.branch_pts(pf, b)) for b in brs]
    use = [len(p) >= 2 for p in pts]
    lo = [p.min(axis=0) - (W + tol) if u else None for p, u in zip(pts, use)]
    hi = [p.max(axis=0) + (W + tol) if u else None for p, u in zip(pts, use)]
    pairs, setups = [], []
    for i, bi in enumerate(brs):
        for j, bj in enumerate(brs):
            if i == j or not use[i] or not use[j]:
                continue
            if np.any(hi[i] < lo[j]) or np.any(hi[j] < lo[i]):
                continue
            st = _PairSetup(pts[i], pts[j], W, tol)
            if st.ok.any():
                pairs.append((bi.index, bj.index))
                setups.append(st)
    _refine(setups, W, tol)
    return [(ia, ib, s0, s1, sd) for (ia, ib), st in zip(pairs, setups) for s0, s1, sd in _intervals(st)]


def _curve_emap_batch(lg: "LaneGraph", tokens) -> dict[str, np.ndarray]:
    """e_map per navCurve of each description: the largest distance from the chords of the curve's samples
    (`_BRANCH_STEP`, mapdata's points) to its exact Hermite (`_max_dev`, `_curve_dist`; as `e_map_profile`
    for a branch, without the joints between curves). Vectorised over the segments of many descriptions."""
    out: dict[str, np.ndarray] = {}
    batch: list = []
    nseg = 0

    def run(batch):
        cs, crs, ce, cre, t0, t1, Va, Vb, sizes = [], [], [], [], [], [], [], [], []
        for tok, d in batch:
            for c in range(len(d.cs)):
                n = _n_samples(d.cs[c], d.ce[c], _BRANCH_STEP)
                P, _ = hermite_pt(d.cs[c], d.crs[c], d.ce[c], d.cre[c], n)
                t = np.linspace(0.0, 1.0, n)
                cs.append(np.repeat(d.cs[c][None], n - 1, axis=0))
                ce.append(np.repeat(d.ce[c][None], n - 1, axis=0))
                crs.append(np.full(n - 1, d.crs[c]))
                cre.append(np.full(n - 1, d.cre[c]))
                t0.append(t[:-1])
                t1.append(t[1:])
                Va.append(P[:-1])
                Vb.append(P[1:])
                sizes.append(n - 1)
        A3, B3, C3, D3 = _hermite_coeffs(np.concatenate(cs), np.concatenate(crs), np.concatenate(ce), np.concatenate(cre))
        T0, T1, VA, VB = np.concatenate(t0), np.concatenate(t1), np.concatenate(Va), np.concatenate(Vb)

        def dist(j: np.ndarray, u: np.ndarray) -> np.ndarray:
            Pq = VA[j] + u[:, None] * (VB[j] - VA[j])
            return _curve_dist(A3[j], B3[j], C3[j], D3[j], Pq, T0[j] + u * (T1[j] - T0[j]), 0.0, True)

        ev = np.maximum.reduceat(_max_dev(dist, len(T0)), np.concatenate([[0], np.cumsum(sizes)[:-1]]))
        k = 0
        for tok, d in batch:
            out[tok] = ev[k:k + len(d.cs)]
            k += len(d.cs)

    for tok in tokens:
        d = lg.descs.get(tok)
        if d is None or not len(d.cs):
            out[tok] = np.zeros(0)
            continue
        batch.append((tok, d))
        nseg += int(sum(_n_samples(d.cs[c], d.ce[c], _BRANCH_STEP) - 1 for c in range(len(d.cs))))
        if nseg >= 200_000:                              # computation: segments per vectorised batch
            run(batch)
            batch, nseg = [], 0
    if batch:
        run(batch)
    return out


def _curve_emaps(lg: "LaneGraph", token: str) -> np.ndarray:
    """e_map per navCurve of the description (`_curve_emap_batch`) from the map-wide table: loaded from
    data/map (stamped with the map files, the sampling step, the search grid and `_JEMAP_VERSION`), else
    measured for every placed description at the first call and persisted (atomic write), as the
    parallel-section table."""
    memo = lg.__dict__.get("_jemap_memo")
    stamp = (_stamp(lg.dirpath)[1:], _JEMAP_VERSION, _BRANCH_STEP, _EMAP_GRID, _EMAP_BRACKET)
    if memo is None:
        path = os.path.join(lg.dirpath, _JEMAP_FILE)
        try:
            with open(path, "rb") as f:
                got = pickle.load(f)
            if got.get("stamp") == stamp:
                memo = got["tokens"]
        except (OSError, pickle.UnpicklingError, EOFError, AttributeError, KeyError):
            memo = None
        if memo is None:
            memo = _curve_emap_batch(lg, sorted({q.token for q in lg.md.prefabs.values()}))
            try:
                tmp = path + ".tmp"
                with open(tmp, "wb") as f:
                    pickle.dump({"stamp": stamp, "tokens": memo}, f, protocol=pickle.HIGHEST_PROTOCOL)
                os.replace(tmp, path)
            except OSError:
                pass                                   # read-only data dir: the table stays in memory
        lg.__dict__["_jemap_memo"] = memo
    got = memo.get(token)
    if got is None:                                     # a description not placed when measured
        got = memo[token] = _curve_emap_batch(lg, [token])[token]
    return got


def _parallel_token(lg: "LaneGraph", pf) -> list[tuple[int, int, float, float, str]]:
    """Sections of the prefab's token from the map-wide table: loaded from data/map (stamped with the
    map files, W, r and `_PAR_VERSION`), else measured for every placed description at the first call
    and persisted (atomic write)."""
    memo = lg.__dict__.get("_par_memo")
    tol = raster_cell(W, LegalLimits().w_body) / 2.0
    stamp = (_stamp(lg.dirpath)[1:], _PAR_VERSION, W, tol)    # map files only (not this module's cache)
    if memo is None:
        path = os.path.join(lg.dirpath, _PAR_FILE)
        try:
            with open(path, "rb") as f:
                got = pickle.load(f)
            if got.get("stamp") == stamp:
                memo = got["tokens"]
        except (OSError, pickle.UnpicklingError, EOFError, AttributeError, KeyError):
            memo = None
        if memo is None:
            first: dict[str, Prefab] = {}
            for q in lg.md.prefabs.values():
                first.setdefault(q.token, q)
            memo = {tok: _token_sections(lg, q, tol) for tok, q in first.items()}
            try:
                tmp = path + ".tmp"
                with open(tmp, "wb") as f:
                    pickle.dump({"stamp": stamp, "tokens": memo}, f, protocol=pickle.HIGHEST_PROTOCOL)
                os.replace(tmp, path)
            except OSError:
                pass                                   # read-only data dir: the table stays in memory
        lg.__dict__["_par_memo"] = memo
    got = memo.get(pf.token)
    if got is None:                                     # a description not placed when measured
        got = memo[pf.token] = _token_sections(lg, pf, tol)
    return got


def parallel_sections(md, pf_uid: int) -> list[ParallelSection]:
    """§2.4.2 / §3.4: every parallel section of the prefab (D, measured here): for each ordered pair of
    its lanes (navCurve chains, `LaneGraph.branches`), the arclength intervals along lane_a, from its
    entry node, where lane_b's centreline runs side by side W +- r/2 away in the same direction
    (`parallel_intervals`). In a merge the section starts after the gore, in a diverge it ends at the
    split; a gore is never inside one. Both orders of a pair are listed (s is along lane_a)."""
    lg = lane_graph(md)
    pf = md.prefabs[pf_uid]
    by_index = {b.index: b for b in lg.branches(pf)}
    out = []
    for ia, ib, s0, s1, sd in _parallel_token(lg, pf):
        ba, bb = by_index[ia], by_index[ib]
        out.append(ParallelSection(pf_uid, lg.prefab_ref(pf, ba), lg.prefab_ref(pf, bb), s0, s1, ia, ib, sd))
    return out


def junction_surface(md, pf_uid: int) -> list[np.ndarray]:
    """§2.3.4 junction surface (decision, rd50), world coordinates: simple polygons whose union is
    the lane bands of all the prefab's navCurves (every branch and direction, truck lanes or not; centre +-
    (W/2 - e_c), narrowed by each curve's own e_map so that the surface lies within W/2 of the exact curves:
    `LaneGraph.junction_token`), followed by its road-colour map polygons (`LaneGraph.road_polygons`,
    possibly none). Map points are not used (rd50: rejected). A point is on the surface iff it lies in one of
    the polygons; the band polygons are one ring per curve where that ring is simple, else one piece per
    segment (`_band_polygons`). C1's raster in junctions (AllowedArea, road mode and the paved union) and
    IN_JUNCTION read it."""
    lg = lane_graph(md)
    pf = md.prefabs[pf_uid]
    jt = lg.junction_token(pf.token)
    out = []
    if jt.polys:
        xf = md.prefab_xform(pf)
        out = [xf(p) for p in jt.polys]
    return out + list(lg.road_polygons(pf))


# =====================================================================================================
# §2.3.8 prefab spawn points (decision, rd54): the one loader of data/map/ppd_spawns.json
# =====================================================================================================

_SPAWN_FILE = "ppd_spawns.json"   # D: the game's .ppd spawn rows (type, x, z, yaw), prefab space, per .ppd path


@dataclass(frozen=True)
class SpawnPoint:
    """rd54 (§2.3.8, §3.4): one row of data/map/ppd_spawns.json, in world coordinates."""
    kind: int                    # spawn type (ts-map TsSpawnPointType: 3 gas, 13 company, 2/19/20 unload, 25 long trailer)
    index: int                   # row order within the prefab's rows (all its rows, any kind)
    pos: tuple[float, float]     # world (x, z)
    axis: tuple[float, float]    # world unit vector: local -Z rotated by the row's yaw. Its sense per type: OF39


_SPAWNS: dict = {}               # path of the spawn file -> its rows per .ppd path (loaded once)


def _spawn_rows(path: str) -> dict:
    got = _SPAWNS.get(path)
    if got is None:
        try:
            with open(path, encoding="utf-8") as f:
                got = json.load(f)
        except FileNotFoundError:
            got = {}                                   # no export: no spawn rows (a bad file raises)
        _SPAWNS[path] = got
    return got


def spawn_points(md, pf_uid: int, kinds: tuple[int, ...] | None = None) -> list[SpawnPoint]:
    """rd54: the prefab's spawn rows of `kinds` (None: all), in `kinds` order, then file order. The rows are
    the .ppd file's (type, x, z, yaw) in prefab space, keyed by the description's .ppd path; the position is
    placed with `MapData.prefab_xform`, the axis is local -Z = (0, -1) rotated by yaw, (-sin yaw, -cos yaw),
    then turned with the prefab (the convention of the loaders this replaces: deliver.company_mark_pose,
    drive_skills._spawn_poses, sim/scenarios.spawn_pose). The sense of the axis is the consumer's (OF39). No
    rows (no description, no path, not in the file, no spawn file): []."""
    lg = lane_graph(md)
    pf = md.prefabs[pf_uid]
    d = lg.descs.get(pf.token)
    rows = _spawn_rows(os.path.join(lg.dirpath, _SPAWN_FILE)).get(d.path if d is not None else "", []) or []
    if not rows:
        return []
    order = None if kinds is None else {int(k): i for i, k in reversed(list(enumerate(kinds)))}
    pick = [(i, r) for i, r in enumerate(rows) if order is None or int(r[0]) in order]
    if order is not None:
        pick.sort(key=lambda t: (order[int(t[1][0])], t[0]))
    if not pick:
        return []
    xf = md.prefab_xform(pf)
    loc = np.array([[float(r[1]), float(r[2])] for _, r in pick])
    yaw = np.array([float(r[3]) for _, r in pick])
    p0 = xf(loc)
    a = xf(loc + np.stack([-np.sin(yaw), -np.cos(yaw)], axis=1)) - p0
    a /= np.linalg.norm(a, axis=1, keepdims=True)                 # a rigid placement: norm 1 up to rounding
    return [SpawnPoint(int(r[0]), int(i), (float(p0[k, 0]), float(p0[k, 1])), (float(a[k, 0]), float(a[k, 1])))
            for k, (i, r) in enumerate(pick)]


def route_items(md, steps) -> list[tuple[int, int, int]]:
    """(from node, to node, item) for each step of a node route."""
    return [(steps[i - 1][0], steps[i][0], steps[i][2]) for i in range(1, len(steps))]


def item_length(md, a: int, b: int, item: int) -> float:
    """Route length of one item: road map length (at least the chord), prefab shortest branch a -> b."""
    if item in md.roads:
        r = md.roads[item]
        na, nb = md.nodes[r.a], md.nodes[r.b]
        return max(float(r.length), math.hypot(na.x - nb.x, na.y - nb.y))
    if item in md.prefabs:
        pf = md.prefabs[item]
        bs = lane_graph(md).branches(pf, md.prefab_node_index(pf, a), md.prefab_node_index(pf, b))
        if bs:
            return min(br.length for br in bs)
    na, nb = md.nodes[a], md.nodes[b]
    return math.hypot(na.x - nb.x, na.y - nb.y)


def stop_lines(md, steps) -> list[StopLine]:
    """§2.4.2 stop lines along a node route: for every prefab item, every branch from the route's entry
    node to its exit node whose chain carries a semaphoreId gives the start point of its first such
    curve (one StopLine per entry lane; pos tells the lanes apart). s = route arclength: item lengths
    as in `item_length` plus the stop's arclength along that branch. semaphore_id = the curve's
    semaphoreId (index into the prefab description's semaphores)."""
    lg = lane_graph(md)
    out: list[StopLine] = []
    s = 0.0
    for a, b, it in route_items(md, steps):
        if it in md.prefabs:
            pf = md.prefabs[it]
            seen = set()
            for br in lg.branches(pf, md.prefab_node_index(pf, a), md.prefab_node_index(pf, b)):
                if br.stop is None:
                    continue
                c, sid, s_br = br.stop
                p = lg.branch_pts(pf, br)
                pos = p[min(int(np.searchsorted(np.concatenate([[0.0], np.cumsum(
                    np.linalg.norm(np.diff(p, axis=0), axis=1))]), s_br)), len(p) - 1)]
                key = (sid, round(float(pos[0]), 3), round(float(pos[1]), 3))
                if key in seen:
                    continue
                seen.add(key)
                out.append(StopLine(s + s_br, pf.uid, sid, (float(pos[0]), float(pos[1]))))
        s += item_length(md, a, b, it)
    out.sort(key=lambda sl: sl.s)
    return out


# =====================================================================================================
# §2.3.4 allowed area
# =====================================================================================================

def _map_ref(md, ref: LaneRef) -> bool:
    """Whether a LaneRef names a lane of the loaded map: a prefab branch (`LaneGraph.branch_of`) or a road
    lane in the ref's direction. A road ref on a map road without `forward` raises (§3.4: required on
    every road ref); refs of items not in the map (synthetic test lanes) are not map lanes."""
    lg = lane_graph(md)
    if ref.kind == "prefab":
        if ref.item not in md.prefabs:
            return False
        try:
            lg.branch_of(ref)
        except KeyError:
            return False
        return True
    if ref.item not in md.roads:
        return False
    try:
        lg._road_dir(ref)
    except KeyError:
        return False
    return True


def _strip_quads(centre: np.ndarray, width: np.ndarray, tangent: np.ndarray | None = None):
    """Quads [L_i, L_i+1, R_i+1, R_i] of the band centre +- width/2 along per-point normals."""
    c = np.asarray(centre, float)
    if tangent is None:
        d = np.gradient(c, axis=0)
        tangent = d / np.maximum(np.linalg.norm(d, axis=1, keepdims=True), 1e-12)
    nrm = np.stack([-tangent[:, 1], tangent[:, 0]], axis=1)          # right of travel
    hw = (np.asarray(width, float) / 2.0)[:, None]
    L = c - nrm * hw
    R = c + nrm * hw
    return np.stack([L[:-1], L[1:], R[1:], R[:-1]], axis=1)          # (M-1, 4, 2)


def _orient(a: np.ndarray, b: np.ndarray, c: np.ndarray) -> np.ndarray:
    """cross(b - a, c - a), row-wise (> 0: c left of a -> b)."""
    return (b[..., 0] - a[..., 0]) * (c[..., 1] - a[..., 1]) - (b[..., 1] - a[..., 1]) * (c[..., 0] - a[..., 0])


def _seg_meet(a, b, c, d, strict: bool) -> np.ndarray:
    """Whether segments ab and cd intersect, row-wise: strict = they cross at one interior point of both;
    otherwise any contact (touching and collinear overlap included, the conservative direction)."""
    o1, o2, o3, o4 = _orient(a, b, c), _orient(a, b, d), _orient(c, d, a), _orient(c, d, b)
    if strict:
        return (o1 * o2 < 0) & (o3 * o4 < 0)
    # contact needs overlapping bounding boxes (this keeps disjoint collinear segments apart, whose
    # orientations are all zero or rounding)
    box = np.all((np.minimum(a, b) <= np.maximum(c, d)) & (np.minimum(c, d) <= np.maximum(a, b)), axis=-1)
    return box & (o1 * o2 <= 0) & (o3 * o4 <= 0)


def _line_x(a, b, c, d) -> np.ndarray:
    """The crossing point of lines ab and cd (rows where they cross)."""
    r, s = b - a, d - c
    t = _orient(np.zeros_like(r), c - a, s) / _orient(np.zeros_like(r), r, s)
    return a + t[..., None] * r


_PAIRS: dict[int, tuple[np.ndarray, np.ndarray]] = {}


def _ring_pairs(m: int) -> tuple[np.ndarray, np.ndarray]:
    """The non-adjacent edge pairs (i < j) of a closed polygon of m edges (memoised per m)."""
    got = _PAIRS.get(m)
    if got is None:
        i, j = np.triu_indices(m, 2)
        k = ~((i == 0) & (j == m - 1))                   # the closing edge is adjacent to the first
        got = _PAIRS[m] = (i[k], j[k])
    return got


def _band_polygons(curves: list[tuple[np.ndarray, np.ndarray]], width) -> tuple[list[np.ndarray], np.ndarray]:
    """rd50: the lane bands P +- width/2 of centrelines (points P, unit tangents T; width one value or one per
    curve, a curve of width <= 0 has no band), vectorised over the curves.
    A band is the region swept by the normal segments of half-length width/2, ruled between consecutive
    vertices, i.e. the union of the quads [L_i, L_i+1, R_i+1, R_i] of `_strip_quads`. Returns (polygons,
    convex pieces), both in curve order:
      polygons: simple polygons whose union is the bands. Per curve one ring (one side forward, the other
        back) when every quad of the curve is simple with one orientation and the ring is simple (no two
        non-adjacent edges meet, contact included): its winding number at a point is then the number of
        quads holding the point, so its interior is their union exactly. Otherwise one polygon per quad, a
        quad whose edges cross (the inner side folds where the radius is below width/2; a cusp) as its two
        triangles, a degenerate quad dropped;
      convex pieces (K, 4, 2): the same union in convex pieces (a triangle repeats its last vertex; a
        concave quad split at its reflex vertex), for rasterisation."""
    if not curves:
        return [], np.zeros((0, 4, 2))
    n = np.array([len(P) for P, _ in curves])
    P = np.concatenate([np.asarray(P, float) for P, _ in curves])
    T = np.concatenate([np.asarray(T, float) for _, T in curves])
    cid = np.repeat(np.arange(len(curves)), n)
    wc = np.broadcast_to(np.asarray(width, float), (len(curves),))
    hw = np.repeat(wc / 2.0, n)[:, None]
    nrm = np.stack([-T[:, 1], T[:, 0]], axis=1)
    L = P - nrm * hw
    R = P + nrm * hw
    k = np.nonzero((cid[:-1] == cid[1:]) & (wc[cid[:-1]] > 0))[0]      # segment k -> k + 1 within a curve
    qc = cid[k]
    q = np.stack([L[k], L[k + 1], R[k + 1], R[k]], axis=1)              # (m, 4, 2)
    A, B, C, D = q[:, 0], q[:, 1], q[:, 2], q[:, 3]
    x_bd = _seg_meet(B, C, D, A, strict=True)                           # the normal segments cross
    x_ac = _seg_meet(A, B, C, D, strict=True) & ~x_bd                   # the side edges cross
    area = 0.5 * np.sum(q[:, :, 0] * np.roll(q[:, :, 1], -1, axis=1) - np.roll(q[:, :, 0], -1, axis=1) * q[:, :, 1],
                        axis=1)
    sg = np.sign(area)
    turn = _orient(np.roll(q, 1, axis=1), q, np.roll(q, -1, axis=1))     # (m, 4) turn at each vertex
    simple = ~x_bd & ~x_ac & (area != 0)
    convex = simple & np.all(turn * sg[:, None] >= 0, axis=1)
    nc = len(curves)
    ring_ok = (np.bincount(qc, ~simple, nc) == 0) & (np.bincount(qc, sg > 0, nc) * np.bincount(qc, sg < 0, nc) == 0)         & (wc > 0)
    start = np.concatenate([[0], np.cumsum(n)[:-1]])
    rings = {}
    cand = np.nonzero(ring_ok)[0]
    if len(cand):
        rv = [np.vstack([L[start[c]:start[c] + n[c]], R[start[c]:start[c] + n[c]][::-1]]) for c in cand]
        off = np.concatenate([[0], np.cumsum([len(r) for r in rv])[:-1]])
        V = np.concatenate(rv)
        nxt = np.concatenate([np.roll(np.arange(len(r)), -1) + o for r, o in zip(rv, off)])
        ii, jj, owner = [], [], []
        for t, (r, o) in enumerate(zip(rv, off)):
            i, j = _ring_pairs(len(r))
            ii.append(i + o)
            jj.append(j + o)
            owner.append(np.full(len(i), t))
        ii, jj, owner = np.concatenate(ii), np.concatenate(jj), np.concatenate(owner)
        meet = _seg_meet(V[ii], V[nxt[ii]], V[jj], V[nxt[jj]], strict=False)
        bad = np.bincount(owner, meet, len(cand)) > 0
        rings = {int(c): rv[t] for t, c in enumerate(cand) if not bad[t]}
    tri = {}
    for i in np.nonzero(x_bd | x_ac)[0]:
        a, b, c, d = q[i]
        if x_bd[i]:
            x = _line_x(b, c, d, a)
            tri[int(i)] = (np.array([a, b, x]), np.array([c, d, x]))
        else:
            x = _line_x(a, b, c, d)
            tri[int(i)] = (np.array([x, b, c]), np.array([x, d, a]))
    polys: list[np.ndarray] = []
    for c in range(nc):
        if c in rings:
            polys.append(rings[c])
            continue
        for i in np.nonzero(qc == c)[0]:
            if simple[i]:
                polys.append(q[i])
            elif int(i) in tri:
                polys.extend(tri[int(i)])
    pieces = [q[convex]]
    for t in tri.values():
        pieces.extend(np.vstack([x, x[-1:]])[None] for x in t)
    for i in np.nonzero(simple & ~convex)[0]:
        v = int(np.nonzero(turn[i] * sg[i] < 0)[0][0])                 # the reflex vertex
        r = np.roll(q[i], -v, axis=0)
        pieces.extend((np.vstack([r[0], r[1], r[2], r[2]])[None], np.vstack([r[0], r[2], r[3], r[3]])[None]))
    return polys, (np.concatenate(pieces) if pieces else np.zeros((0, 4, 2)))


@dataclass(frozen=True)
class _JunctionToken:
    """rd50 junction surface of one prefab description, prefab space (rigid placement: `prefab_xform`)."""
    polys: tuple[np.ndarray, ...]       # simple polygons, union = the navCurve lane bands (`_band_polygons`)
    pieces: np.ndarray                  # (K, 4, 2) the same union in convex pieces
    centres: tuple[np.ndarray, ...]     # per navCurve: its sampled centreline (mapdata's branch samples)
    e_map: np.ndarray                   # per navCurve: e_map of that centreline vs its exact Hermite (§2.3.4);
    #                                     its band is centre +- (W/2 - e_map)


class AreaTooLarge(ValueError):
    """AllowedArea refused before allocating: the requested square's raster needs more memory than the machine has
    available (`_available_memory`, measured at the call). The message names the arguments."""


def _available_memory() -> int | None:
    """Physical memory available now (bytes): GlobalMemoryStatusEx on Windows, sysconf elsewhere; None if the
    platform reports neither."""
    try:
        if os.name == "nt":
            import ctypes

            class _MS(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            ms = _MS()
            ms.dwLength = ctypes.sizeof(_MS)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)):
                return int(ms.ullAvailPhys)
            return None
        return int(os.sysconf("SC_AVPHYS_PAGES")) * int(os.sysconf("SC_PAGE_SIZE"))
    except (AttributeError, OSError, ValueError):
        return None


def _area_size(center, half, cell, mode) -> int:
    """The raster's cells a side, n = ceil(2 half / cell), after checking the arguments: a finite centre, a finite
    positive half and cell (ValueError otherwise), and the raster's peak memory, n^2 `_AREA_BYTES_PER_CELL`, within
    the physical memory available at the call (AreaTooLarge otherwise; the doc gives the square no model-free
    maximum: road mode's corridor follows the horizon T_h, which includes T_near and T_rec, §2.3.6)."""
    c = np.asarray(center, float).reshape(-1)
    h, r = float(half), float(cell)
    args = f"AllowedArea(center={tuple(float(x) for x in c)}, half={h!r} m, cell={r!r} m, mode={mode!r})"
    if c.shape != (2,) or not np.all(np.isfinite(c)) or not (math.isfinite(h) and h > 0.0) \
            or not (math.isfinite(r) and r > 0.0):
        raise ValueError(f"{args}: the centre must be two finite numbers and half, cell finite and > 0")
    n = int(math.ceil(2.0 * h / r))
    need = n * n * _AREA_BYTES_PER_CELL
    avail = _available_memory()
    if avail is not None and need > avail:
        raise AreaTooLarge(f"{args}: {n} x {n} cells need {need / 2**30:.2f} GiB at {_AREA_BYTES_PER_CELL} B per "
                           f"cell, above the {avail / 2**30:.2f} GiB of physical memory available now")
    return n


class LaneLine(np.ndarray):
    """(n, 2) float array: one lane's C1 reference centreline in travel order, carrying what its area-mode band
    needs (§2.3.4 area mode, rd70, rd72), so a copy of a patch's lane list keeps it:
      ref: the LaneRef (None for a polyline that is its own curve);
      e: (n - 1,) per segment, the band's narrowing: the lane's e_map there (`LaneGraph.e_map_profile`, the
        largest distance from the segment's chord to the exact map curve), so the band centre +- (W/2 - e) lies
        within W/2 of the exact curve (rd70 rule 1, as the junction surface's bands, rd50);
      nodes: (travel start, travel end) map node uids, (0, 0) unknown;
      ends: per travel end, the item's end normal (rd72: the node's cross-section line) as (a point on it, the
        unit normal pointing out of the lane's item), or None (unknown: the band ends on its chord's
        perpendicular);
      seams: polygons of the seams between it and the next lane of its road (rd72, `item_lanes`);
      joins: lane-end joins at its ends (rd70 rule 3, `roadjoin.lane_end_joins`): objects with `bbox()` and
        `contains(points)`, or polygons.
    Derived arrays (slices, arithmetic) inherit the attributes; only the LaneLine itself carries them right."""

    def __new__(cls, pts, ref=None, e=None, nodes=(0, 0), ends=(None, None)):
        obj = np.array(pts, float).reshape(-1, 2).view(cls)
        obj.ref = ref
        obj.e = np.zeros(max(len(obj) - 1, 0)) if e is None else np.asarray(e, float).reshape(-1)
        if len(obj.e) != max(len(obj) - 1, 0):
            raise ValueError(f"LaneLine: {len(obj)} points need {max(len(obj) - 1, 0)} segment values, got "
                             f"{len(obj.e)}")
        obj.nodes = tuple(int(u) for u in nodes)
        obj.ends = tuple(ends)
        obj.seams = []
        obj.joins = []
        return obj

    def __array_finalize__(self, obj):
        if obj is None:
            return
        self.ref = getattr(obj, "ref", None)
        self.e = getattr(obj, "e", None)
        self.nodes = getattr(obj, "nodes", (0, 0))
        self.ends = getattr(obj, "ends", (None, None))
        self.seams = getattr(obj, "seams", [])
        self.joins = getattr(obj, "joins", [])


def _end_chord(P: np.ndarray, end: int) -> tuple[np.ndarray, np.ndarray] | None:
    """(the vertex before the end, the end point) of the lane's end segment of nonzero length at its travel start
    (end 0, the segment walked backwards) or end (1); None without one."""
    d = np.diff(P, axis=0)
    nz = np.nonzero(np.hypot(d[:, 0], d[:, 1]) > 0.0)[0]
    if not len(nz):
        return None
    k = int(nz[-1] if end else nz[0])
    return (P[k], P[k + 1]) if end else (P[k + 1], P[k])


def _end_lines(md, P: np.ndarray, nodes) -> tuple:
    """rd72: per travel end, the item's end normal: the line through the node normal to the node's direction,
    as (node position, unit normal oriented out of the lane through that end); None where the node is unknown."""
    out = []
    for end in (0, 1):
        nd = md.nodes.get(int(nodes[end])) if md is not None else None
        ch = _end_chord(P, end) if len(P) >= 2 else None
        if nd is None or ch is None:
            out.append(None)
            continue
        dv = np.array([math.cos(nd.r), math.sin(nd.r)])
        out.append((np.array([nd.x, nd.y], float), dv if float(dv @ (ch[1] - ch[0])) > 0.0 else -dv))
    return tuple(out)


def _on_line(a: np.ndarray, b: np.ndarray, line) -> np.ndarray:
    """The point where the line through a, b (direction a -> b) crosses `line` (point, unit normal); b when it
    does not cross it ahead of a."""
    q, dv = line
    den = float((b - a) @ dv)
    if not den > 0.0:
        return b
    lam = float((q - a) @ dv) / den
    return a + lam * (b - a) if lam > 0.0 else b


def _road_seams(md, lg: "LaneGraph", road: Road, lanes: dict) -> None:
    """rd72 seam rule: for two lanes of the road whose exact curves are W apart (adjacent look lanes,
    `look_offset` in the forward-right coordinate, to `_ON_TOL`; on a lane with look-change steps both lanes
    with the same hull relative to their look lane, so they move together), the surface between their reference
    centrelines is allowed: the ring through both, each end vertex moved along its end chord onto the item's
    end normal (`LaneLine.ends`). Every point between the two exact curves lies within W/2 of one of them, and
    each reference centreline lies within its e < W/2 of its exact curve, so the ring lies in the union of the
    exact bands. Not across a median (curves more than W apart) or between roads. Appended to the lower lane's
    `seams`."""
    pos = []
    for (fw, k), w in lanes.items():
        sg = 1.0 if fw else -1.0
        rel = None
        if lg.has_steps(road, fw, k):
            h = sg * (lg.hull_ends(road, fw, k) - lg.look_offset(road, fw, k))   # forward-right, travel rows
            h = np.sort(h, axis=1) if fw else np.sort(h, axis=1)[::-1]         # rows in road order
            rel = h
        pos.append((sg * lg.look_offset(road, fw, k), fw, k, rel))
    pos.sort(key=lambda e: e[0])
    for (pa, fa, ka, ra), (pb, fb, kb, rb) in zip(pos, pos[1:]):
        if abs(pb - pa - W) > _ON_TOL:
            continue
        if (ra is None) != (rb is None) or (ra is not None and not np.allclose(ra, rb, rtol=0.0, atol=_ON_TOL)):
            continue
        sides = []
        for fw, k in ((fa, ka), (fb, kb)):
            w = lanes[(fw, k)]
            P = np.asarray(w, float).copy()
            if len(P) < 2:
                break
            for end in (0, 1):
                ln, ch = w.ends[end], _end_chord(P, end)
                if ln is not None and ch is not None:
                    P[-1 if end else 0] = _on_line(ch[0], ch[1], ln)
            sides.append(P if fw else P[::-1])               # road order
        if len(sides) == 2:
            lanes[(fa, ka)].seams.append(np.vstack([sides[0], sides[1][::-1]]))


def item_lanes(md, uid: int) -> list[LaneLine]:
    """§2.3.4 area mode, rd70 rule 1 (one lane model): the lanes of one map item as P2's C1 reference
    centrelines, the curves road mode's C1 and `LaneFrame` use: a road lane's `step_centre` (its snapped
    `lane_geometry`; on a lane with look-change steps the midpoint between the looks, rd22), both directions; a
    prefab branch's `lane_geometry`. Each carries its e_map per segment (`LaneGraph.e_map_profile`, the narrowing
    of its band), its travel end nodes and their end normals (rd72); a road's lanes carry its seams (rd72)."""
    lg = lane_graph(md)
    out: list[LaneLine] = []
    if uid in md.roads:
        road = md.roads[uid]
        lanes = {}
        for fw in (True, False):
            for k in range(md.lane_counts(road, fw)):
                ref = LaneRef("road", uid, k, forward=fw)
                P = lg.step_centre(ref)
                nodes = (road.a, road.b) if fw else (road.b, road.a)
                lanes[(fw, k)] = LaneLine(P, ref, lg.e_map_profile(ref)[1], nodes, _end_lines(md, P, nodes))
        _road_seams(md, lg, road, lanes)
        out.extend(lanes.values())
    elif uid in md.prefabs:
        pf = md.prefabs[uid]
        mb = md.descs[pf.token].branches if pf.token in md.descs else []
        for br in lg.branches(pf):
            ref = lg.prefab_ref(pf, br)
            P = lg.lane_geometry(ref)
            if len(P) < 2:
                continue
            b = mb[br.index]
            nodes = (md.prefab_node_uid(pf, b.start), md.prefab_node_uid(pf, b.end))
            out.append(LaneLine(P, ref, lg.e_map_profile(ref)[1], nodes, _end_lines(md, P, nodes)))
    return out


def area_lanes(md, center, radius: float) -> list[LaneLine]:
    """rd70 rule 1: `item_lanes` of every item within `radius` of `center` (`MapData.items_near`)."""
    out: list[LaneLine] = []
    for uid in md.items_near(float(center[0]), float(center[1]), float(radius)):
        out.extend(item_lanes(md, uid))
    return out


class AllowedArea:
    """§2.3.4 allowed-area raster around `center` (square of half-size `half`, cells of size `cell`).

    Road mode: the union of the route's lane-span polygons (centre +- width/2) inside the square, the
    junction surface (`junction_surface`, rd50: the lane bands of all navCurves and the road-colour map
    polygons) of every prefab span, and with a committed lane-change / merge intent the
    lane on the other side of the move along the whole intent window, across items (`_intent_lanes`:
    road neighbours as mapped, parallel prefab branches; the span offset by its width where no mapped
    lane is known). Without a route (the paved union): every lane of every item near the square, the
    prefab branch bands and the prefabs' junction surfaces. The junction surface carries no lane id; its
    enclosed islands are holes (rd47), the gores between diverging bands are not allowed.
    emergency=True (extension; emergency plans only, §2.3.4 table, §2.4.5 rule 8): also the near-side
    shoulder strip (look shoulderSpace of the near side of travel, beyond the near-most lane) of every
    road of the route in its travel direction (without a route: both directions of every road near the
    square). The strip carries no lane id.
    Area mode: `patch` (roadjoin.RoadPatch / yard.YardMap or anything with the same attributes): the bands of
    its lanes and paved `areas` (or `outline`) minus `solids` / `obstacles` and `learned` contact circles.
    Padding values of the patch are not used (§4.3: rejected / open). rd70, rd72: a lane is a polyline
    (RoadPatch: `LaneLine`, P2's reference centrelines, `area_lanes`); its band is every point whose foot on
    the centreline lies within W/2 - e of it, e its narrowing per segment (`LaneLine.e`, 0 for a plain
    polyline): per segment the rectangle, at each vertex the points whose foot is the vertex (the outer wedge,
    the smaller adjacent half-width), and where a lane's end is another lane's start (to `_ON_TOL`) the same at
    the joint, the centreline running on into the lane that continues it. An end that nothing continues lies
    on the item's end normal (`LaneLine.ends`; the chord's perpendicular when unknown). A LaneLine's `seams`
    and `joins` (rd72 seams, rd70 rule 3) are allowed as well.

    clearance(): signed distance (m, > 0 inside) by bilinear interpolation of the signed EDT of the
    cell-centre classification (inside: distance to the nearest blocked centre - cell/2, outside: minus
    the distance to the nearest allowed centre - cell/2). The square's border is blocked; points
    outside the square get -inf. Error vs the exact signed distance: exact where the bilinear stencil
    sees one straight boundary lying on cell edges; never more than cell/2 too large (the §2.3.4 bound
    added to the inflation; straight boundaries at any angle / offset, tests/p2). Too small by at most
    (1/2 + 1/sqrt 2) cell: at a cell centre the EDT value - cell/2 >= d - cell/2, and the bilinear weights
    move a 1-Lipschitz field by <= cell/sqrt 2; that bound is approached only on the medial axis (lane
    centre ridge, convex corners), i.e. it is conservative.
    e_map (attribute, §2.3.4): the lane-frame C1 representation term of this area - the largest e_map
    (`LaneGraph.e_map`: P2 centreline vs exact map curve) over the lanes whose band it contains inside
    the square (route spans by their covered stretch, `LaneSpan.e_map` when the span carries it; the
    target lane of a committed change; without a route every lane near the square; the junction surface
    adds none, its bands being narrowed by their own e_map, `LaneGraph.junction_token`). 0 when no lane
    reaches the square; a span whose ref is not a map lane adds 0 (no map curve: the span is the lane).
    Area mode has no lane frame: e_map = cell / 2, the raster term.
    lane_at(): index into `self.lanes` (LaneRef per id) of the cell containing the point, -1 none.
    s_at(): route arclength of the nearest lane centre point plus the along-track offset of the point.
    togo_at(): route.togo(lane, s) per point (extension; §2.3.4 cell content).
    holes (attribute, rd47 "C1 holes"): (n, n) bool, aligned with the cells (cell (i, j) has its centre at
    lo + (i + 1/2, j + 1/2) cell): the cells of every non-allowed component that does not touch the raster's
    border, i.e. obstacles wholly inside the allowed area (a post, a traffic island) that an outline test
    cannot see. Components are 4-connected: that marks a superset of the 8-connected holes (a non-allowed
    cell linked to the border only diagonally is marked too), and every marked cell is a non-allowed cell,
    so a footprint that contains one is not inside the allowed area at the raster's resolution.
    Refusals, before any allocation (`_area_size`): ValueError for a non-finite centre or a non-finite or
    non-positive half / cell; AreaTooLarge (a ValueError) when the raster's peak memory exceeds the physical
    memory available at the call. Both messages name the arguments.
    """

    def __init__(self, md, route: LaneRoute | None, center: tuple[float, float], half: float,
                 cell: float, mode: Literal["road", "area"], patch=None, intent: Intent | None = None,
                 emergency: bool = False):
        n = _area_size(center, half, cell, mode)           # refusals before any allocation
        self.md = md
        self.emergency = bool(emergency)
        self.route = route
        self.cell = float(cell)
        self.half = float(half)
        self.mode = mode
        self.n = n
        self.lo = np.asarray(center, float) - self.n * cell / 2.0
        n = self.n
        self.free = np.zeros((n, n), bool)
        self.lane = np.full((n, n), -1, np.int32)
        self.s = np.full((n, n), np.nan)
        self.tx = np.zeros((n, n))
        self.ty = np.zeros((n, n))
        self._lat = np.full((n, n), np.inf)
        self._prio = np.full((n, n), np.iinfo(np.int32).max, np.int32)
        self.lanes: list[LaneRef] = []
        self._togo = None
        self.e_map = 0.0
        blocked = np.zeros((n, n), bool)
        if mode == "area":
            self.e_map = self.cell / 2.0                  # raster term (no lane frame in area mode)
            self._build_area(patch, blocked)
        else:
            self._build_road(route, intent)
            if self.emergency:
                self._build_shoulders(route)
        self.free &= ~blocked
        self.holes = self._holes()
        self._edt()

    # ------------------------------------------------------------------ rasterisation
    def _cells_bbox(self, pts: np.ndarray):
        i0 = np.floor((pts.min(axis=0) - self.lo) / self.cell).astype(int)
        i1 = np.ceil((pts.max(axis=0) - self.lo) / self.cell).astype(int)
        i0 = np.clip(i0, 0, self.n)
        i1 = np.clip(i1, 0, self.n)
        if (i1 <= i0).any():
            return None
        ix = np.arange(i0[0], i1[0])
        iy = np.arange(i0[1], i1[1])
        gx, gy = np.meshgrid(ix, iy, indexing="ij")
        cx = self.lo[0] + (gx + 0.5) * self.cell
        cy = self.lo[1] + (gy + 0.5) * self.cell
        return gx.ravel(), gy.ravel(), cx.ravel(), cy.ravel()

    def _fill_polygon(self, poly: np.ndarray, target: np.ndarray, value: bool = True) -> None:
        from matplotlib.path import Path as MplPath
        poly = np.asarray(poly, float)
        if len(poly) < 3:
            return
        bb = self._cells_bbox(poly)
        if bb is None:
            return
        gx, gy, cx, cy = bb
        inside = MplPath(poly).contains_points(np.stack([cx, cy], axis=1))
        target[gx[inside], gy[inside]] = value

    def _fill_convex(self, Q: np.ndarray, target: np.ndarray) -> None:
        """Mark the cells whose centre lies in one of the convex polygons Q (K, 4, 2) (a triangle repeats a
        vertex), vectorised over pieces and cells (inside: on one side of every edge, edges included)."""
        Q = np.asarray(Q, float).reshape(-1, 4, 2)
        if not len(Q):
            return
        c = self.cell
        i0 = np.clip(np.floor((Q.min(axis=1) - self.lo) / c).astype(int), 0, self.n)
        i1 = np.clip(np.ceil((Q.max(axis=1) - self.lo) / c).astype(int), 0, self.n)
        w = i1 - i0
        keep = (w > 0).all(axis=1)
        Q, i0, w = Q[keep], i0[keep], w[keep]
        cnt = w[:, 0] * w[:, 1]
        e = np.roll(Q, -1, axis=1) - Q
        lim = 1 << 20                                        # computation: candidate cells per batch
        k0 = 0
        while k0 < len(Q):
            k1 = k0 + max(1, int(np.searchsorted(np.cumsum(cnt[k0:]), lim, side="right")))
            k = np.repeat(np.arange(k0, k1), cnt[k0:k1])
            first = np.repeat(np.cumsum(np.concatenate([[0], cnt[k0:k1 - 1]])), cnt[k0:k1])
            off = np.arange(len(k)) - first
            ix = i0[k, 0] + off // w[k, 1]
            iy = i0[k, 1] + off % w[k, 1]
            px = self.lo[0] + (ix + 0.5) * c
            py = self.lo[1] + (iy + 0.5) * c
            cr = e[k, :, 0] * (py[:, None] - Q[k, :, 1]) - e[k, :, 1] * (px[:, None] - Q[k, :, 0])
            inside = (cr >= 0).all(axis=1) | (cr <= 0).all(axis=1)
            target[ix[inside], iy[inside]] = True
            k0 = k1

    def _fill_junction(self, pf_uid: int) -> None:
        """rd50: the prefab's junction surface (`junction_surface`: its navCurve lane bands and road-colour
        polygons), allowed with no lane id. Its bands are already narrowed by their own e_map
        (`LaneGraph.junction_token`), so they add no e_map term."""
        md = self.md
        lg = lane_graph(md)
        pf = md.prefabs[pf_uid]
        mid, rad = lg.junction_bound(pf.token)
        if rad >= 0.0:
            xf = md.prefab_xform(pf)
            m = xf(mid[None])[0]
            hi = self.lo + self.n * self.cell
            gap = np.maximum(np.maximum(self.lo - m, m - hi), 0.0)
            if float(np.hypot(*gap)) <= rad:                 # the bands can reach the square
                jt = lg.junction_token(pf.token)
                self._fill_convex(xf(jt.pieces.reshape(-1, 2)).reshape(-1, 4, 2), self.free)
        for poly in lg.road_polygons(pf):
            self._fill_polygon(poly, self.free)

    def _fill_circle(self, x: float, y: float, r: float, target: np.ndarray) -> None:
        bb = self._cells_bbox(np.array([[x - r, y - r], [x + r, y + r]]))
        if bb is None:
            return
        gx, gy, cx, cy = bb
        m = np.hypot(cx - x, cy - y) <= r
        target[gx[m], gy[m]] = True

    def _fill_band(self, centre: np.ndarray, width: np.ndarray, lane_id: int, s0: float, prio: int,
                   tangent: np.ndarray | None = None) -> None:
        """Mark the band free and, per cell, keep the lane whose centre is nearest (ties: lower prio)."""
        c = np.asarray(centre, float)
        if len(c) < 2:
            return
        quads = _strip_quads(c, width, tangent)
        seg = np.diff(c, axis=0)
        sl = np.linalg.norm(seg, axis=1)
        s_cum = s0 + np.concatenate([[0.0], np.cumsum(sl)])
        u = np.divide(seg, sl[:, None], out=np.zeros_like(seg), where=sl[:, None] > 0)
        box_lo = self.lo - np.max(width)
        box_hi = self.lo + self.n * self.cell + np.max(width)
        keep = ((quads.max(axis=1) >= box_lo).all(axis=1) & (quads.min(axis=1) <= box_hi).all(axis=1))
        for i in np.nonzero(keep)[0]:
            q = quads[i]
            bb = self._cells_bbox(q)
            if bb is None:
                continue
            gx, gy, cx, cy = bb
            P = np.stack([cx, cy], axis=1)
            # convex quad (L_i, L_i+1, R_i+1, R_i): inside iff on the same side of all 4 edges
            e = np.roll(q, -1, axis=0) - q
            cr = e[None, :, 0] * (P[:, None, 1] - q[None, :, 1]) - e[None, :, 1] * (P[:, None, 0] - q[None, :, 0])
            inside = (cr >= 0).all(axis=1) | (cr <= 0).all(axis=1)
            if not inside.any():
                continue
            gx, gy, P = gx[inside], gy[inside], P[inside]
            rel = P - c[i]
            along = np.clip(rel @ u[i], 0.0, sl[i])
            lat = np.abs(rel @ np.array([-u[i, 1], u[i, 0]]))
            self.free[gx, gy] = True
            if lane_id < 0:
                continue
            better = (lat < self._lat[gx, gy]) | ((lat == self._lat[gx, gy]) & (prio < self._prio[gx, gy]))
            gx, gy = gx[better], gy[better]
            self._lat[gx, gy] = lat[better]
            self._prio[gx, gy] = prio
            self.lane[gx, gy] = lane_id
            # s of the cell centre = s at its projection; s_at() adds the point's along offset
            self.s[gx, gy] = s_cum[i] + along[better]
            self.tx[gx, gy] = u[i, 0]
            self.ty[gx, gy] = u[i, 1]

    def _lane_id(self, ref: LaneRef) -> int:
        try:
            return self.lanes.index(ref)
        except ValueError:
            self.lanes.append(ref)
            return len(self.lanes) - 1

    def _reaches(self, p: np.ndarray, width) -> bool:
        """Whether a lane band (centre p, width) can touch the square."""
        p = np.asarray(p, float)
        if not len(p):
            return False
        pad = float(np.max(width)) / 2.0 if np.size(width) else 0.0
        hi = self.lo + self.n * self.cell
        return bool(np.any(np.all((p >= self.lo - pad) & (p <= hi + pad), axis=1)))

    def _build_road(self, route: LaneRoute | None, intent: Intent | None) -> None:
        md = self.md
        lg = lane_graph(md)
        emaps = [0.0]
        if route is None:
            cx, cy = self.lo + self.n * self.cell / 2.0
            for uid in md.items_near(cx, cy, self.half * math.sqrt(2.0)):
                if uid in md.roads:
                    for fw in (True, False):
                        for k in range(md.lane_counts(md.roads[uid], fw)):
                            p, t = lg.road_lane_tan(uid, fw, k)
                            self._fill_band(p, np.full(len(p), W), -1, 0.0, 0, t)
                            if self._reaches(p, W):                  # a band on the lane line: its error
                                emaps.append(lg.lane_dev(LaneRef("road", uid, k, forward=fw)))
                elif uid in md.prefabs:
                    pf = md.prefabs[uid]
                    for br, (_, w) in zip(lg.branches(pf), md.prefab_branches(pf)):
                        self._fill_band(w, np.full(len(w), W), -1, 0.0, 0)
                        if self._reaches(w, W):
                            emaps.append(lg.e_map(lg.prefab_ref(pf, br)))
                    self._fill_junction(uid)                 # rd50: navCurve bands + road polygons
            self.e_map = max(emaps)
            return
        seen_pf = set()
        for sp in route.spans:
            lid = self._lane_id(sp.ref)
            h = np.asarray(sp.heading, float)
            self._fill_band(sp.centre, sp.width, lid, sp.s0, 0, np.stack([np.cos(h), np.sin(h)], axis=1))
            if self._reaches(sp.centre, sp.width):
                # a map lane: P2's measurement over the span's stretch (never less than the span's own
                # field, which P3 fills from span_e_map); a ref not in the map: the span's own field (0.0
                # for a synthetic lane that is its own curve; a non-finite field stays non-finite: missing)
                e = float(getattr(sp, "e_map", math.nan))
                if _map_ref(md, sp.ref):
                    e = max(e, lg.span_e_map(sp)) if math.isfinite(e) else lg.span_e_map(sp)
                emaps.append(e)
            if sp.ref.kind == "prefab" and sp.ref.item in md.prefabs and sp.ref.item not in seen_pf:
                seen_pf.add(sp.ref.item)
                self._fill_junction(sp.ref.item)              # rd50: the planned branch band U junction surface
        if intent is not None and intent.committed and intent.kind in ("lane_change", "merge") \
                and intent.to_ref is not None:
            for ref, c, s0, t, e in self._intent_lanes(route, intent, lg):
                self._fill_band(c, np.full(len(c), W), self._lane_id(ref), s0, 1, t)
                if self._reaches(c, W):
                    emaps.append(e)
        self.e_map = max(emaps) if all(math.isfinite(e) for e in emaps) else math.nan   # a missing span e_map: missing

    def _intent_lanes(self, route: LaneRoute, intent: Intent, lg: "LaneGraph"):
        """Committed lane change / merge (§2.3.4): along the whole intent window [s_open, s_close], across
        items, the lane on the other side of the move beside every route span, through the lane
        continuation. Spans before the route switches lanes (the first span on to_ref; all spans when it
        does not) get the lane on the intent side, spans after it the lane on the opposite side (the from
        lane's continuation): the rig may be in either lane anywhere in the window.
          road span: its physical neighbour on that side (`LaneSpan.neighbours`), the mapped lane
            (`lane_geometry`) cut to the span's stretch inside the window;
          prefab span: the branch running parallel on that side (`parallel_sections`, full refs), over
            the section inside the window;
          otherwise (no such lane known, a ref not in the map): the span offset by its width.
        Yields (ref, centre, route s at the first point, unit tangents, e_map of the added lane)."""
        flip = {"left": "right", "right": "left"}
        s_sw = next((sp.s0 for sp in route.spans if sp.ref == intent.to_ref), math.inf)
        for sp in route.spans:
            c = np.asarray(sp.centre, float)
            if len(c) < 2:
                continue
            seg = np.hypot(*np.diff(c, axis=0).T)
            cum = np.concatenate([[0.0], np.cumsum(seg)])
            lo = max(float(intent.s_open), float(sp.s0))
            hi = min(float(intent.s_close), float(sp.s0) + float(cum[-1]))
            if not hi > lo:
                continue
            side = intent.side if sp.s0 < s_sw else flip[intent.side]
            if sp.s0 >= s_sw and sp.ref == intent.to_ref:
                other = intent.from_ref                   # the switch item: the change's own from lane
            else:
                other = (sp.neighbours or {}).get(side) if sp.ref.kind == "road" else None
            qa, qb = _poly_at(c, cum, lo - sp.s0), _poly_at(c, cum, hi - sp.s0)
            got = []
            if sp.ref.kind == "prefab" and _map_ref(self.md, sp.ref):
                A = lg.lane_geometry(sp.ref)
                sa0 = _poly_s(A, c[0])
                a_lo, a_hi = sa0 + (lo - sp.s0), sa0 + (hi - sp.s0)
                for sec in parallel_sections(self.md, sp.ref.item):
                    if sec.lane_a != sp.ref or sec.side != side:
                        continue
                    u0, u1 = max(a_lo, sec.s0), min(a_hi, sec.s1)
                    if not u1 > u0:
                        continue
                    Acum = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(_dedupe(A), axis=0).T))])
                    B = lg.lane_geometry(sec.lane_b)
                    P = _poly_cut(B, _poly_at(_dedupe(A), Acum, u0), _poly_at(_dedupe(A), Acum, u1))
                    got.append((sec.lane_b, P, float(sp.s0) + (u0 - sa0), lg.e_map(sec.lane_b)))
            elif other is not None and _map_ref(self.md, other):
                # a lane with look-change steps at its midpoint geometry (§2.3.4 rd19: a change there is
                # planned against the lanes' own edges at the midpoint geometry), e_map the midpoint's
                B = lg.step_centre(other) if other.kind == "road" else lg.lane_geometry(other)
                got.append((other, _poly_cut(B, qa, qb), lo, lg.e_map(other)))
            if not got:                                   # no mapped lane known: the span offset by its width
                ref = intent.to_ref if sp.s0 < s_sw else intent.from_ref
                k = (cum > lo - sp.s0) & (cum < hi - sp.s0)
                C = np.vstack([qa[None], c[k], qb[None]])
                h = np.asarray(sp.heading, float)
                hh = np.interp(np.concatenate([[lo - sp.s0], cum[k], [hi - sp.s0]]), cum, np.unwrap(h))
                T = np.stack([np.cos(hh), np.sin(hh)], axis=1)
                sg = 1.0 if side == "right" else -1.0
                w = float(np.max(sp.width))
                got.append((ref, C + sg * w * np.stack([-T[:, 1], T[:, 0]], axis=1), lo, 0.0))
            for ref, P, s0, e in got:
                if len(P) < 2:
                    continue
                d = np.gradient(P, axis=0)
                nd = np.linalg.norm(d, axis=1, keepdims=True)
                T = np.divide(d, nd, out=np.zeros_like(d), where=nd > 0)
                yield ref, P, s0, T, e

    def _build_shoulders(self, route: LaneRoute | None) -> None:
        """§2.3.4 / §2.4.5 rule 8: emergency plans may also use the near-side shoulder of each road of
        the route in its travel direction (every road near the square without a route). No lane id."""
        md = self.md
        lg = lane_graph(md)
        dirs: set[tuple[int, bool]] = set()
        if route is None:
            cx, cy = self.lo + self.n * self.cell / 2.0
            for uid in md.items_near(cx, cy, self.half * math.sqrt(2.0)):
                if uid in md.roads:
                    dirs.update(((uid, True), (uid, False)))
        else:
            for a, _b, it in route_items(md, route.steps):
                if it in md.roads:
                    dirs.add((it, md.roads[it].a == a))
        for uid, fw in dirs:
            band = lg.near_shoulder_band(uid, fw)
            if band is not None:
                c, w, t = band
                self._fill_band(c, np.full(len(c), w), -1, 0.0, 2, t)

    def _fill_wedges(self, V: np.ndarray, R: np.ndarray, U1: np.ndarray, U2: np.ndarray, target: np.ndarray) -> None:
        """Mark the cells whose centre p lies within R[k] of V[k] with (p - V) . U1[k] >= 0 and (p - V) . U2[k]
        <= 0 (edges included): at a vertex where the centreline turns from direction U1 to U2, the points whose
        foot is the vertex, the outer wedge. Vectorised over wedges and cells; R <= 0 marks nothing."""
        V = np.asarray(V, float).reshape(-1, 2)
        R = np.asarray(R, float).reshape(-1)
        U1 = np.asarray(U1, float).reshape(-1, 2)
        U2 = np.asarray(U2, float).reshape(-1, 2)
        keep = R > 0.0
        V, R, U1, U2 = V[keep], R[keep], U1[keep], U2[keep]
        if not len(V):
            return
        c = self.cell
        i0 = np.clip(np.floor((V - R[:, None] - self.lo) / c).astype(int), 0, self.n)
        i1 = np.clip(np.ceil((V + R[:, None] - self.lo) / c).astype(int), 0, self.n)
        w = i1 - i0
        keep = (w > 0).all(axis=1)
        V, R, U1, U2, i0, w = V[keep], R[keep], U1[keep], U2[keep], i0[keep], w[keep]
        cnt = w[:, 0] * w[:, 1]
        lim = 1 << 20                                        # computation: candidate cells per batch
        k0 = 0
        while k0 < len(V):
            k1 = k0 + max(1, int(np.searchsorted(np.cumsum(cnt[k0:]), lim, side="right")))
            k = np.repeat(np.arange(k0, k1), cnt[k0:k1])
            first = np.repeat(np.cumsum(np.concatenate([[0], cnt[k0:k1 - 1]])), cnt[k0:k1])
            off = np.arange(len(k)) - first
            ix = i0[k, 0] + off // w[k, 1]
            iy = i0[k, 1] + off % w[k, 1]
            rx = self.lo[0] + (ix + 0.5) * c - V[k, 0]
            ry = self.lo[1] + (iy + 0.5) * c - V[k, 1]
            inside = (np.hypot(rx, ry) <= R[k]) & (rx * U1[k, 0] + ry * U1[k, 1] >= 0.0) \
                & (rx * U2[k, 0] + ry * U2[k, 1] <= 0.0)
            target[ix[inside], iy[inside]] = True
            k0 = k1

    def _fill_lane_bands(self, lanes: list) -> None:
        """rd70 rules 1-2, rd72 (area mode): the band of each lane polyline as the lane frame defines it, every
        point whose foot on the centreline lies within h = W/2 - e of it (e per segment, `LaneLine.e`; 0 for a
        plain polyline). Per segment of nonzero length the rectangle of half-width h; at each vertex between two
        segments the points whose foot is the vertex within the smaller of their h (`_fill_wedges`); at a
        joint, a lane's end that is another lane's start to `_ON_TOL` (the centreline runs on into the lane
        that continues it), the same with the smaller of the two end h. An end that nothing continues lies on
        the item's end normal (`LaneLine.ends`, rd72): the end segment's band runs between its side lines to
        that line (cut or extended); with no end normal known it ends on the chord's perpendicular. Every point
        of the rectangles and wedges lies within h of a chord point, which lies within e of the exact curve (a
        vertex within the smaller e of its two segments), so within W/2 of it."""
        from scipy.spatial import cKDTree
        segs = []                                            # per lane: (P, a, b, u, h, ends)
        for w in lanes:
            P = np.asarray(w, float).reshape(-1, 2)
            if len(P) < 2:
                continue
            e = getattr(w, "e", None)
            e = np.asarray(e, float).reshape(-1) if e is not None and np.size(e) == len(P) - 1 \
                else np.zeros(len(P) - 1)
            d = np.diff(P, axis=0)
            L = np.hypot(d[:, 0], d[:, 1])
            k = L > 0.0
            if not k.any():
                continue
            ends = getattr(w, "ends", None) or (None, None)
            segs.append((P[:-1][k], P[1:][k], d[k] / L[k][:, None], W / 2.0 - e[k], ends))
        if not segs:
            return
        H = np.array([a[0] for a, _b, _u, _h, _e in segs])
        T = np.array([b[-1] for _a, b, _u, _h, _e in segs])
        tree = cKDTree(H)
        joined = [tree.query_ball_point(q, _ON_TOL) for q in T]              # tail i -> heads j
        has_in = np.zeros(len(segs), bool)
        for js in joined:
            has_in[js] = True
        quads, wv, wr, w1, w2 = [], [], [], [], []
        for i, (a, b, u, h, ends) in enumerate(segs):
            nrm = np.stack([-u[:, 1], u[:, 0]], axis=1) * h[:, None]
            Lk = np.einsum("ij,ij->i", b - a, u)
            ts = np.zeros((len(a), 2))                                     # start edge t on the +h / -h side
            te = np.stack([Lk, Lk], axis=1)                                # end edge t
            for end, free_end in ((0, not has_in[i]), (1, not joined[i])):
                ln = ends[end] if free_end else None
                if ln is None:
                    continue
                q, dv = ln
                k = len(a) - 1 if end else 0
                den = float(u[k] @ dv) if end else -float(u[k] @ dv)
                if not den > 0.0:
                    continue
                for col, sgn in ((0, 1.0), (1, -1.0)):
                    side = a[k] + sgn * nrm[k]
                    t = float((q - side) @ dv) / float(u[k] @ dv)
                    if end:
                        te[k, col] = max(t, ts[k, col])
                    else:
                        ts[k, col] = min(t, te[k, col])
            Q = np.stack([a + nrm + ts[:, :1] * u, a + nrm + te[:, :1] * u,
                          a - nrm + te[:, 1:] * u, a - nrm + ts[:, 1:] * u], axis=1)
            quads.append(Q[h > 0.0])
            if len(a) > 1:
                wv.append(b[:-1])
                wr.append(np.minimum(h[:-1], h[1:]))
                w1.append(u[:-1])
                w2.append(u[1:])
            for j in joined[i]:
                wv.append(b[-1:])
                wr.append(np.array([min(float(h[-1]), float(segs[j][3][0]))]))
                w1.append(u[-1:])
                w2.append(segs[j][2][:1])
        self._fill_convex(np.concatenate(quads), self.free)
        if wv:
            self._fill_wedges(np.concatenate(wv), np.concatenate(wr), np.concatenate(w1), np.concatenate(w2),
                              self.free)

    def _fill_object(self, obj, target: np.ndarray) -> None:
        """Mark the cells whose centre an object with `bbox()` -> (lo, hi) and `contains(points)` holds."""
        lo, hi = obj.bbox()
        bb = self._cells_bbox(np.array([lo, hi], float))
        if bb is None:
            return
        gx, gy, cx, cy = bb
        m = np.asarray(obj.contains(np.stack([cx, cy], axis=1)), bool)
        target[gx[m], gy[m]] = True

    def _build_area(self, patch, blocked: np.ndarray) -> None:
        if patch is None:
            return
        lanes = [w for w in (getattr(patch, "lanes", None) or []) if len(w) >= 2]
        self._fill_lane_bands(lanes)
        for w in lanes:
            for poly in getattr(w, "seams", None) or []:            # rd72 seams
                self._fill_polygon(poly, self.free)
            for j in getattr(w, "joins", None) or []:              # rd70 rule 3
                if hasattr(j, "contains"):
                    self._fill_object(j, self.free)
                else:
                    self._fill_polygon(j, self.free)
        areas = list(getattr(patch, "areas", None) or [])
        if not areas and getattr(patch, "outline", None) is not None:
            areas = [patch.outline]
        for poly in areas:
            self._fill_polygon(poly, self.free)
        for poly in list(getattr(patch, "solids", None) or []) + list(getattr(patch, "obstacles", None) or []):
            self._fill_polygon(poly, blocked)
        for e in getattr(patch, "learned", None) or []:
            x, z, r = map(float, e[:3])
            self._fill_circle(x, z, r, blocked)

    def _holes(self) -> np.ndarray:
        """rd47: non-allowed cells whose 4-connected non-allowed component does not reach the square's border
        (the one-cell ring outside the square, which is not allowed, is one component and labels them)."""
        lab, _ = ndimage.label(np.pad(~self.free, 1, constant_values=True))
        return (lab[1:-1, 1:-1] != lab[0, 0]) & ~self.free

    def _edt(self) -> None:
        c = self.cell
        f = np.pad(self.free, 1, constant_values=False)          # outside the square = not allowed
        d_in = ndimage.distance_transform_edt(f, sampling=c)
        d_out = ndimage.distance_transform_edt(~f, sampling=c)
        self.sd = np.where(f, d_in - c / 2.0, -(d_out - c / 2.0))   # (n+2, n+2), centres at lo+(i-0.5)c

    # ------------------------------------------------------------------ queries
    def clearance(self, pts: np.ndarray) -> np.ndarray:
        p = np.asarray(pts, float)
        shp = p.shape[:-1]
        p = p.reshape(-1, 2)
        g = (p - self.lo) / self.cell + 0.5          # padded-array index coordinates of cell centres
        i = np.floor(g[:, 0]).astype(int)
        j = np.floor(g[:, 1]).astype(int)
        ax = g[:, 0] - i
        ay = g[:, 1] - j
        m = self.n + 2
        ok = (i >= 0) & (j >= 0) & (i < m - 1) & (j < m - 1)
        ic = np.clip(i, 0, m - 2)
        jc = np.clip(j, 0, m - 2)
        S = self.sd
        v = (S[ic, jc] * (1 - ax) * (1 - ay) + S[ic + 1, jc] * ax * (1 - ay)
             + S[ic, jc + 1] * (1 - ax) * ay + S[ic + 1, jc + 1] * ax * ay)
        inside_sq = ((p >= self.lo) & (p <= self.lo + self.n * self.cell)).all(axis=1)
        v = np.where(ok & inside_sq, v, -np.inf)
        return v.reshape(shp)

    def _cell_of(self, pts: np.ndarray):
        p = np.asarray(pts, float).reshape(-1, 2)
        ij = np.floor((p - self.lo) / self.cell).astype(int)
        ok = (ij >= 0).all(axis=1) & (ij < self.n).all(axis=1)
        ij = np.clip(ij, 0, self.n - 1)
        return p, ij, ok

    def lane_at(self, pts: np.ndarray) -> np.ndarray:
        shp = np.asarray(pts).shape[:-1]
        p, ij, ok = self._cell_of(pts)
        out = np.where(ok, self.lane[ij[:, 0], ij[:, 1]], -1)
        return out.reshape(shp)

    def s_at(self, pts: np.ndarray) -> np.ndarray:
        shp = np.asarray(pts).shape[:-1]
        p, ij, ok = self._cell_of(pts)
        ci = self.lo + (ij + 0.5) * self.cell
        s = self.s[ij[:, 0], ij[:, 1]] + ((p - ci) * np.stack([self.tx[ij[:, 0], ij[:, 1]],
                                                                 self.ty[ij[:, 0], ij[:, 1]]], axis=1)).sum(axis=1)
        return np.where(ok, s, np.nan).reshape(shp)

    def togo_at(self, pts: np.ndarray) -> np.ndarray:
        shp = np.asarray(pts).shape[:-1]
        lid = self.lane_at(pts).reshape(-1)
        s = self.s_at(pts).reshape(-1)
        out = np.full(len(lid), np.nan)
        if self.route is not None:
            for k in np.unique(lid[lid >= 0]):
                m = lid == k
                ref = self.lanes[int(k)]
                out[m] = [self.route.togo(ref, float(x)) for x in s[m]]
        return out.reshape(shp)


# =====================================================================================================
# §2.3.4 lane frame: (x, z) <-> (s, d) on the route's lane centreline
# =====================================================================================================

_ROOT_BAND = math.sqrt(float(np.finfo(float).eps))   # P: root acceptance band in the segment parameter
#                                                       (float rounding of the quadratic, ~eps * condition,
#                                                       is far inside it; a root accepted by it is clamped to
#                                                       [0, 1], moving the foot by < sqrt(eps) of a chord)


def _cr(u: np.ndarray, v: np.ndarray) -> np.ndarray:
    """z component of u x v for (..., 2) arrays (u_x v_z - u_z v_x)."""
    return u[..., 0] * v[..., 1] - u[..., 1] * v[..., 0]


class LaneFrame:
    """§2.3.4 lane frame of a lane route (or of one lane): the projection (x, z) -> (s, d) used by the
    lane-frame C1, and its inverse `point`. One definition for C1 (P4's search uses it).

    Vertices: a route's span points assembled as P4's `search._Frame` does (`from_route`), so segment
    indices agree with it: spans in s0 order, each span's points at s = span.s0 + chord arclength, the
    points of a span that overlaps the stretch already covered (a lane-change window) kept only beyond it;
    then sorted by s, keeping points that advance s and move. A segment whose chord differs from its
    s-step by more than r/2 (spans that do not join: the lane switch of a change window) is a gap: not
    projected onto (raster cell r, §4.1; P4's tolerance). s = route arclength; d = signed offset, left
    positive (P4's lane frame; in the map frame the right of (dx, dz) is (-dz, dx)).

    Map, on segment i (A = P[i], chord a = P[i+1] - A, lambda in [0, 1], s = S[i] + lambda * dS[i]):
        X(lambda, d) = A + lambda * a + d * N / |N|,   N = m[i] + lambda * (m[i+1] - m[i]),
    m[i] the unit bisector of the left normals of the lane segments on either side of vertex i (the one
    lane segment's own normal at a route end and beside a gap; a join chord shorter than r/2 between two
    spans is skipped, its direction being rounding, so both its ends get the bisector of the lane
    segments around it). Neighbouring segments share the normal line at
    their common vertex, so the map is continuous and, within the focal distance of the polyline (|d|
    below the radius of curvature of its normal field, P2's lanes: `lane_rmin` >> W/2), one-to-one:
    project(point(s, d)) = (s, d) to float accuracy (§7 P2 "projection round trip on curved lanes").
    |d| = |q - A(lambda)| >= the distance from q to the polyline, so a point with |d| <= W/2 - e_map lies
    within W/2 of the map curve: the soundness direction of the lane-frame C1 (`LaneSpan.e_map`).
    Before the first vertex / beyond the last: the end segment's line extended, with its normal.

    Inverse (`project`): cross(q - A - lambda a, N(lambda)) = 0 is a quadratic in lambda per segment; over
    the non-gap segments of the window, the root in [0, 1] (`_ROOT_BAND`) with the least |d|. A point
    with no root in the window (beyond the focal distance on the inner side of a bend, or opposite a gap)
    falls back to the nearest point of the window's non-gap segments with d = the cross product (P4's
    rule); `fallback` counts those per call. The window: every segment within `reach` m of the hint's
    segment in s (P4's `reach`); reach None: the whole frame."""

    def __init__(self, P: np.ndarray, S: np.ndarray, *, width=None, refs=None, prefab=None,
                 reach: float | None = None) -> None:
        P = np.asarray(P, float).reshape(-1, 2)
        S = np.asarray(S, float).reshape(-1)
        if len(P) != len(S) or len(P) < 2:
            raise ValueError("LaneFrame needs at least two vertices with one s each")
        if np.any(np.diff(S) <= 0) or np.any(np.all(np.diff(P, axis=0) == 0, axis=1)):
            raise ValueError("LaneFrame vertices must advance in s and in position")
        self.P, self.S = P, S
        self.M = len(S)
        self.W = None if width is None else np.broadcast_to(np.asarray(width, float), (self.M,)).copy()
        self.refs = refs
        a = np.diff(P, axis=0)
        self.a = a
        self.len = np.hypot(a[:, 0], a[:, 1])
        self.T = a / self.len[:, None]
        self.dS = np.diff(S)
        self.gap = np.abs(self.len - self.dS) > _r_half()
        self.pf = (np.zeros(self.M - 1, bool) if prefab is None
                   else np.asarray(prefab, bool).reshape(-1)[: self.M - 1].copy())
        nl = np.stack([self.T[:, 1], -self.T[:, 0]], axis=1)          # left normal per segment
        self.nl = nl
        # segments that carry a lane direction: not a gap, and not a join chord shorter than r/2 (a span's
        # end to the next span's start, 1e-12 .. 4e-3 m on S1, whose direction is rounding; sampled lane
        # chords are the 1.5 / 2.0 m mapdata steps or a whole short navCurve)
        use = ~self.gap & (self.len >= _r_half())
        m = np.empty((self.M, 2))
        for i in range(self.M):
            lft = i - 1
            while lft >= 0 and not self.gap[lft] and not use[lft]:
                lft -= 1
            rgt = i
            while rgt <= self.M - 2 and not self.gap[rgt] and not use[rgt]:
                rgt += 1
            k = [j for j in (lft, rgt) if 0 <= j <= self.M - 2 and use[j]]
            if len(k) == 2:
                v = nl[k[0]] + nl[k[1]]
                h = math.hypot(v[0], v[1])
                m[i] = v / h if h > 0.0 else nl[k[1]]
            elif k:
                m[i] = nl[k[0]]
            else:
                m[i] = nl[min(i, self.M - 2)]
        self.m = m
        self.s_lo, self.s_hi = float(S[0]), float(S[-1])
        self.reach = reach
        if reach is None:
            self.win = None
        else:
            hi = np.searchsorted(S, S + reach, side="right")
            lo = np.searchsorted(S, S - reach, side="left")
            K = int(max(np.max(hi - np.arange(self.M)), np.max(np.arange(self.M) - lo), 1))
            self.win = np.arange(-K, K + 1)
        self.fallback = 0

    # ------------------------------------------------------------------ construction from spans
    @classmethod
    def from_route(cls, route, reach: float | None = None) -> "LaneFrame":
        """The lane frame of a LaneRoute (any object with `spans` of LaneSpans), vertices as P4's
        `search._Frame` assembles them (see the class docstring)."""
        P, S, Wd, PF, REF = [], [], [], [], []
        covered = -math.inf
        for sp in sorted(route.spans, key=lambda q: float(q.s0)):
            c = np.asarray(sp.centre, float).reshape(-1, 2)
            if not len(c):
                continue
            seg = np.hypot(*np.diff(c, axis=0).T) if len(c) > 1 else np.zeros(0)
            ss = float(sp.s0) + np.concatenate([[0.0], np.cumsum(seg)])
            keep = ss > covered
            if not keep.any():
                continue
            P.append(c[keep])
            S.append(ss[keep])
            Wd.append((np.asarray(sp.width, float) * np.ones(len(c)))[keep])
            PF.append(np.full(int(keep.sum()), getattr(sp.ref, "kind", "road") == "prefab"))
            REF += [sp.ref] * int(keep.sum())
            covered = max(covered, float(ss[-1]))
        if not P:
            raise ValueError("route without centreline points")
        P, S, Wd, PF = (np.concatenate(x) for x in (P, S, Wd, PF))
        o = np.argsort(S, kind="stable")
        keep, last = [], None
        for i in o:
            if last is None or (S[i] > S[last] and (P[i, 0] != P[last, 0] or P[i, 1] != P[last, 1])):
                keep.append(i)
                last = i
        keep = np.asarray(keep, int)
        if len(keep) < 2:
            raise ValueError("route centreline has fewer than two distinct points")
        return cls(P[keep], S[keep], width=Wd[keep], refs=[REF[i] for i in keep], prefab=PF[keep][:-1],
                   reach=reach)

    @classmethod
    def from_polyline(cls, p: np.ndarray, s0: float = 0.0, reach: float | None = None) -> "LaneFrame":
        """The lane frame of one centreline (e.g. `lane_geometry(ref)`), s = s0 + chord arclength."""
        p = _dedupe(np.asarray(p, float))
        S = float(s0) + np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(p, axis=0).T))])
        return cls(p, S, reach=reach)

    # ------------------------------------------------------------------ lookups
    def seg_of(self, s) -> np.ndarray:
        return np.clip(np.searchsorted(self.S, np.asarray(s, float), side="right") - 1, 0, self.M - 2)

    def width_at(self, s) -> np.ndarray:
        if self.W is None:
            raise ValueError("LaneFrame without widths (built from a polyline)")
        return np.interp(s, self.S, self.W)

    def ref_at(self, s: float):
        if self.refs is None:
            return None
        return self.refs[int(self.seg_of(float(s)))]

    def point(self, s, d=0.0) -> np.ndarray:
        """(n, 2) points at arclength s and left offset d (the map of the class docstring)."""
        s = np.atleast_1d(np.asarray(s, float)).reshape(-1)
        d = np.broadcast_to(np.asarray(d, float), s.shape)
        i = self.seg_of(s)
        lam = (s - self.S[i]) / self.dS[i]
        inner = (s >= self.s_lo) & (s <= self.s_hi)
        lam_c = np.clip(lam, 0.0, 1.0)
        N = self.m[i] + lam_c[:, None] * (self.m[i + 1] - self.m[i])
        N = N / np.hypot(N[:, 0], N[:, 1])[:, None]
        # beyond the ends: the end segment's line, its own normal (m at a route end is that normal)
        N = np.where(inner[:, None], N, self.nl[i])
        return self.P[i] + lam[:, None] * self.a[i] + d[:, None] * N

    def project(self, q: np.ndarray, s_hint=None) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """q (n, 2) points (s_hint (n,) or scalar: the window centre; None: the whole frame) ->
        (s, d, seg): arclength, left offset, segment index (the inverse of `point`)."""
        q = np.asarray(q, float).reshape(-1, 2)
        n = len(q)
        if self.win is None or s_hint is None:
            idx = np.broadcast_to(np.arange(self.M - 1), (n, self.M - 1))
        else:
            j0 = self.seg_of(np.broadcast_to(np.asarray(s_hint, float).reshape(-1), (n,)))
            idx = np.clip(j0[:, None] + self.win[None, :], 0, self.M - 2)
        A, a = self.P[idx], self.a[idx]
        m0 = self.m[idx]
        dm = self.m[idx + 1] - m0
        r = q[:, None, :] - A
        c2 = -_cr(a, dm)
        c1 = _cr(r, dm) - _cr(a, m0)
        c0 = _cr(r, m0)
        disc = c1 * c1 - 4.0 * c2 * c0
        sq = np.sqrt(np.maximum(disc, 0.0))
        qq = -0.5 * (c1 + np.where(c1 >= 0.0, sq, -sq))
        with np.errstate(divide="ignore", invalid="ignore"):
            roots = np.stack([np.where(qq != 0.0, c0 / qq, np.nan),
                              np.where(c2 != 0.0, qq / c2, np.nan)], axis=-1)       # (n, w, 2)
        roots = np.where((disc >= 0.0)[..., None], roots, np.nan)
        live = ~self.gap[idx]
        ok = live[..., None] & np.isfinite(roots) & (roots >= -_ROOT_BAND) & (roots <= 1.0 + _ROOT_BAND)
        lam = np.clip(np.where(ok, roots, 0.0), 0.0, 1.0)
        F = A[..., None, :] + lam[..., None] * a[..., None, :]                         # (n, w, 2, 2)
        N = m0[..., None, :] + lam[..., None] * dm[..., None, :]
        v = q[:, None, None, :] - F
        dist = np.hypot(v[..., 0], v[..., 1])
        sgn = np.where(np.einsum("nwkc,nwkc->nwk", v, N) >= 0.0, 1.0, -1.0)
        key = np.where(ok, dist, np.inf).reshape(n, -1)
        # extensions before the first / beyond the last vertex (end segment line, its own normal)
        e_s, e_d, e_k = [], [], []
        for j, side in ((0, -1), (self.M - 2, +1)):
            rr = q - self.P[j]
            lj = (rr @ self.a[j]) / (self.len[j] ** 2)
            dj = rr @ self.nl[j]
            beyond = (lj < 0.0) if side < 0 else (lj > 1.0)
            in_win = (idx == j).any(axis=1) & (not self.gap[j])
            e_s.append(self.S[j] + lj * self.dS[j])
            e_d.append(dj)
            e_k.append(np.where(beyond & in_win, np.abs(dj), np.inf))
        best = np.argmin(key, axis=1)
        bk = key[np.arange(n), best]
        wi, ri = np.divmod(best, 2)
        seg = idx[np.arange(n), wi]
        lam_b = lam[np.arange(n), wi, ri]
        s = self.S[seg] + lam_b * self.dS[seg]
        d = sgn[np.arange(n), wi, ri] * dist[np.arange(n), wi, ri]
        for es, ed, ek, j in zip(e_s, e_d, e_k, (0, self.M - 2)):
            use = ek < bk
            s = np.where(use, es, s)
            d = np.where(use, ed, d)
            seg = np.where(use, j, seg)
            bk = np.where(use, ek, bk)
        miss = ~np.isfinite(bk)
        self.fallback = int(miss.sum())
        if miss.any():
            s[miss], d[miss], seg[miss] = self._nearest(q[miss], idx[miss])
        return s, d, seg

    def _nearest(self, q: np.ndarray, idx: np.ndarray):
        """P4's rule on the window's non-gap segments: the nearest point, d = cross product (left +)."""
        A, T, L = self.P[idx], self.T[idx], self.len[idx]
        r = q[:, None, :] - A
        along = np.clip(np.einsum("nwc,nwc->nw", r, T), 0.0, L)
        f = r - along[..., None] * T
        dd = np.einsum("nwc,nwc->nw", f, f)
        dd[self.gap[idx]] = np.inf
        k = np.argmin(dd, axis=1)
        ar = np.arange(len(q))
        seg = idx[ar, k]
        s = self.S[seg] + along[ar, k] * self.dS[seg] / self.len[seg]
        d = r[ar, k, 0] * T[ar, k, 1] - r[ar, k, 1] * T[ar, k, 0]
        return s, d, seg


def lane_frame(route, reach: float | None = None) -> LaneFrame:
    """§2.3.4: the lane frame of a LaneRoute (`LaneFrame.from_route`)."""
    return LaneFrame.from_route(route, reach)


class LaneRunShort(ValueError):
    """`lane_route_from`: the lane network ends (no truck lane continues a lane) before the frame runs the
    required length past its start. The message names the lane, s, the length reached and the length needed."""


def _span_lane(lg, ref: LaneRef) -> tuple[np.ndarray, np.ndarray]:
    """(points, unit tangents) of a whole lane as lanedp cuts a route's span from it: a road lane's
    `road_lane_tan`, a prefab branch's `branch_pts` with its normalised point gradient."""
    if ref.kind == "road":
        P, T = lg.road_lane_tan(ref.item, lg._road_dir(ref), ref.lane)
        return np.asarray(P, float), np.asarray(T, float)
    if ref.kind == "prefab":
        P = np.asarray(lg.branch_pts(ref.item, lg.branch_of(ref)), float)
        d = np.gradient(P, axis=0) if len(P) > 1 else np.zeros_like(P)
        nd = np.linalg.norm(d, axis=1, keepdims=True)
        return P, np.divide(d, nd, out=np.zeros_like(d), where=nd > 0)
    raise ValueError(f"lane_route_from: {ref} is not a road or prefab lane")


def _slice_lane(p: np.ndarray, t: np.ndarray, u0: float) -> tuple[np.ndarray, np.ndarray]:
    """The lane's points p / unit tangents t from its own chord arclength u0 on (clamped to the lane), the first
    point and tangent interpolated, as lanedp's `_slice` cuts a route's span."""
    s = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(p, axis=0).T))])
    u0 = min(max(float(u0), 0.0), float(s[-1]))
    j = min(max(int(np.searchsorted(s, u0, side="right")) - 1, 0), len(s) - 2)
    ds = s[j + 1] - s[j]
    f = min(max((u0 - s[j]) / ds, 0.0), 1.0) if ds > 0 else 0.0
    tt = t[j] + f * (t[j + 1] - t[j])
    nt = float(np.linalg.norm(tt))
    pa, ta = p[j] + f * (p[j + 1] - p[j]), (tt / nt if nt > 0 else t[j])
    keep = s > u0
    return np.vstack([pa[None], p[keep]]), np.vstack([ta[None], t[keep]])


def _lane_successors(md, lg, ref: LaneRef) -> list[LaneRef]:
    """The truck lanes a vehicle on `ref` continues into at its end node, as the lane book's successors
    (`world.LaneBook.successors`): the next item across the node (`MapData._exit_dir`); a road's lane by rank
    (`LaneGraph.connect` of the lane ends to the next item's lane starts), a prefab's branches from the entry
    lane of that rank; truck-usable only (`truck_lanes`, `truck_ok`)."""
    if ref.kind == "road":
        fw = lg._road_dir(ref)
        road = md.roads[ref.item]
        nu = road.b if fw else road.a
        k = ref.lane
        ends = np.array([lg.road_lane_end(ref.item, fw, j, 1) for j in range(lg.lane_count(ref.item, fw))])
    else:
        pf = md.prefabs[ref.item]
        br = lg.branch_of(ref)
        nu = md.prefab_node_uid(pf, br.end)
        k = br.exit_rank
        ends = lg.prefab_lane_ends(pf, br.end, "out")
    node = md.nodes.get(nu)
    if node is None:
        return []
    nxt = md.item_of(node, md._exit_dir(node, ref.item))
    if nxt in md.roads:
        r2 = md.roads[nxt]
        fw2 = r2.a == nu
        n2 = lg.lane_count(nxt, fw2)
        if not n2:
            return []
        k2 = lg.connect(ends, k, np.array([lg.road_lane_end(nxt, fw2, j, 0) for j in range(n2)]))
        return [LaneRef("road", nxt, k2, forward=fw2)] if k2 is not None and k2 in lg.truck_lanes(nxt, fw2) else []
    if nxt in md.prefabs:
        pf2 = md.prefabs[nxt]
        ni = md.prefab_node_index(pf2, nu)
        if ni < 0:
            return []
        rank = lg.connect(ends, k, lg.prefab_lane_ends(pf2, ni, "in"))
        if rank is None:
            return []
        return [lg.prefab_ref(pf2, b) for b in lg.branches(pf2, entry_idx=ni, lane=rank) if lg.truck_ok(b)]
    return []


def lane_route_from(md, lane, s: float | None = None, *, need: float, node: int | None = None,
                    w: float | None = None, e_qd: float | None = None, route=None, log=None) -> LaneRoute:
    """rd83 (§3.6 gate goal): the lane frame's route where a gate goal has no LaneRoute: an EmptyLeg start (its
    gate node is a goal node), exit_area without goal nodes, the turn-around's opposite lane, recover's lane.
      lane: a LaneRef, or a lane-book lane (`world.LaneGeom`, its `ref`);
      s: the lane's own arclength along `lane_geometry(ref)` from its travel start (a lane-book item lane's
        `line` s, e.g. its projection s0), or node: a map node uid, s = the node's foot on the lane (a gate lane
        leaving the gate node: 0, `LegStart.ego_s`); exactly one of the two;
      need: the length (m) the frame must run past s: the gate goal holds every corner of both bodies within
        [s_gate, s_end], s_end at most the frame's last vertex, so the caller passes the rig's along-lane
        extent (RigGeometry: tractor front + rear + trailer front + rear);
      route: the route the rig is to follow, when one exists (the trip plan for the start's leg, rd85; the
        current trip plan's route for recover / turn-around): a LaneRoute (its spans' lanes and its node steps)
        or a node route (`steps`, mapdata.route format); None: no route;
      log: a callable taking one dict, called for every successor chosen by the least-turning fallback.
    A LaneRoute of LaneSpans built as lanedp builds a route's spans of those lanes: the first the lane cut at s
    (its first point and tangent interpolated, lanedp's `_slice`), s0 = s (the frame's s is the lane's own
    arclength); then, while the frame runs less than `need` past s, the whole next lane (`_lane_successors`), s0
    = the previous s0 plus the previous span's chord length (LaneSpan convention). Of several successors: the
    route's: a lane of the route's spans, else one on the route's next item (for a prefab, a branch to the node
    the route leaves it by; a road's one lane by rank); only where the route gives none, or without a route, the
    one turning least over the length still needed (the heading change from the join to its point there),
    logged ("fallback"). The route's `choices` lists every choice: {after, chose, by: "only" | "route_lane" |
    "route_item" | "fallback", candidates}. The lane network ending first raises LaneRunShort. Per span: a road lane without look-change steps: width W,
    heading from the lane's tangents (`road_lane_tan`), e_map `span_e_map` of the span; with steps (§2.3.4
    "Look-change steps"): P2's step band over the span (`step_band(ref, w, e_qd, centre)`: centre, width,
    e_map, heading from its centre) for the rig width w (RigGeometry.w) and e_qd = e_q + e_drift (the caller's,
    as lanedp's at v_allow), ValueError without them or where the band is "none"; a prefab branch
    (`branch_pts`): width W, heading from its tangents, e_map `span_e_map`. neighbours as lanedp's (the near side
    lane + 1, the far side lane - 1; none in a prefab), traffic the item's side.
    For `search_area.gate_frame(route, area)` and the gate goal (`GoalSpec.route`), which read the spans' s0,
    centre, width, ref and e_map (`lane_frame`). Not a leg: no node steps, change windows, turns or stops;
    length = the frame's run past s; togo 0; v_prior NaN (no limit ahead is planned on it); lex ()."""
    from types import SimpleNamespace
    from .contracts import GoalSpec
    lg = lane_graph(md)
    ref = lane if isinstance(lane, LaneRef) else getattr(lane, "ref", None)
    if not isinstance(ref, LaneRef):
        raise ValueError(f"lane_route_from({lane!r}): a LaneRef or a lane with `ref` needed")
    if (s is None) == (node is None):
        raise ValueError(f"lane_route_from({ref}): exactly one of s ({s}) and node ({node}) needed")
    need = float(need)
    if not (math.isfinite(need) and need >= 0.0):
        raise ValueError(f"lane_route_from({ref}): need = {need} must be finite and >= 0")
    P0, T0 = _span_lane(lg, ref)
    if len(P0) < 2:
        raise ValueError(f"lane_route_from({ref}): the lane has fewer than two points")
    if node is not None:
        nd_ = md.nodes[int(node)]
        s = float(LaneFrame.from_polyline(P0).project(np.array([[nd_.x, nd_.y]]))[0][0])
    s = float(s)
    if not math.isfinite(s):
        raise ValueError(f"lane_route_from({ref}): s = {s} is not finite")
    L0 = float(np.sum(np.hypot(*np.diff(P0, axis=0).T)))
    s_start = min(max(s, 0.0), L0)

    def span_of(rf: LaneRef, P: np.ndarray, T: np.ndarray, s0: float) -> LaneSpan:
        width, e_map = np.full(len(P), W), None
        if rf.kind == "road":
            fw = lg._road_dir(rf)
            road = md.roads[rf.item]
            if lg.has_steps(road, fw, rf.lane):
                if w is None or e_qd is None:
                    raise ValueError(f"lane_route_from({ref}): lane {rf} has look-change steps: its step band "
                                     f"(`step_band`) needs the rig width w and e_qd")
                sb = lg.step_band(rf, float(w), float(e_qd), centre=P)
                if sb.mode == "none":
                    raise ValueError(f"lane_route_from({ref}): no step band on {rf} for w = {w}, e_qd = {e_qd}")
                P = np.asarray(sb.centre, float)
                T = np.gradient(P, axis=0) if len(P) > 1 else T
                width, e_map = np.asarray(sb.width, float) * np.ones(len(P)), float(sb.e_map)
            traffic = traffic_side(md, rf.item)
            n = md.lane_counts(road, fw)
            far = LaneRef("road", rf.item, rf.lane - 1, forward=fw) if rf.lane - 1 >= 0 else None
            near = LaneRef("road", rf.item, rf.lane + 1, forward=fw) if rf.lane + 1 < n else None
            nb = {traffic: near, {"right": "left", "left": "right"}[traffic]: far}
        else:
            traffic = traffic_side(md, rf.item)
            nb = {"left": None, "right": None}
        if e_map is None:
            e_map = float(lg.span_e_map(SimpleNamespace(ref=rf, centre=P)))   # as lanedp's _span_e_map
        return LaneSpan(rf, float(s0), P, width, np.arctan2(T[:, 1], T[:, 0]), np.full(len(P), np.nan), nb,
                        traffic, e_map=e_map)

    P, T = _slice_lane(P0, T0, s)
    spans = [span_of(ref, P, T, s_start)]
    run = float(np.sum(np.hypot(*np.diff(P, axis=0).T)))
    cur, seen = ref, {ref}
    r_refs: set = set()
    r_exit: dict[int, set[int]] = {}                 # route item -> the nodes the route leaves it by
    if route is not None:
        r_refs = {sp.ref for sp in (getattr(route, "spans", None) or ())}
        steps = getattr(route, "steps", None) if hasattr(route, "steps") else route
        for _a, b, it in route_items(md, list(steps or ())):
            r_exit.setdefault(int(it), set()).add(int(b))

    def on_route_item(c: LaneRef) -> bool:
        ex = r_exit.get(int(c.item))
        if not ex:
            return False
        if c.kind == "road":
            rr = md.roads[c.item]
            return (rr.b if lg._road_dir(c) else rr.a) in ex
        pf = md.prefabs[c.item]
        return md.prefab_node_uid(pf, lg.branch_of(c).end) in ex
    choices: list[dict] = []
    while run < need:
        cands = [c for c in _lane_successors(md, lg, cur) if c not in seen]
        if not cands:
            raise LaneRunShort(f"lane_route_from({ref}, s={s}): the lane network ends after {cur} with the frame "
                               f"{run:.2f} m past s, {need:.2f} m needed")
        t_end = T[-1] / max(float(np.linalg.norm(T[-1])), 1e-300)
        rest = need - run

        def turn(c):
            Pc, Tc = _span_lane(lg, c)
            sc = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(Pc, axis=0).T))])
            j = min(int(np.searchsorted(sc, rest)), len(Pc) - 1)
            return abs(math.atan2(t_end[0] * Tc[j, 1] - t_end[1] * Tc[j, 0], float(t_end @ Tc[j])))
        if len(cands) == 1:
            pick, by = cands, "only"
        elif [c for c in cands if c in r_refs]:
            pick, by = [c for c in cands if c in r_refs], "route_lane"
        elif [c for c in cands if on_route_item(c)]:
            pick, by = [c for c in cands if on_route_item(c)], "route_item"
        else:
            pick, by = cands, "fallback"
        nxt = min(pick, key=turn)
        rec = {"after": cur, "chose": nxt, "by": by, "candidates": len(cands), "route": route is not None}
        choices.append(rec)
        if by == "fallback" and log is not None:
            log(dict(rec, event="lane_route_from.fallback", lane=ref, s=s))
        P, T = _span_lane(lg, nxt)
        last = spans[-1]
        s0 = float(last.s0) + float(np.sum(np.hypot(*np.diff(np.asarray(last.centre, float), axis=0).T)))
        spans.append(span_of(nxt, P, T, s0))
        run += float(np.sum(np.hypot(*np.diff(P, axis=0).T)))
        cur = nxt
        seen.add(nxt)
    out = LaneRoute([], spans, [], [], [], run, lambda r, q: 0.0, GoalSpec("route_end"), ())
    out.choices = choices
    return out


# =====================================================================================================
# §2.3.8 road-to-area handover point s_h
# =====================================================================================================

def layby_handover(route, poly: np.ndarray) -> Handover | None:
    """§2.3.8 s_h of a lay-by leg: the start of the lay-by polygon's edge adjoining the near-side lane.
    The polygon vertices are projected onto the route's lane frame (`LaneFrame`, whole frame); the
    adjoining edge is the edge whose endpoints are both nearest the lane (least max |d| over its two
    endpoints; for a lay-by beside the lane, its lane-side edge); s_h = the lesser s of its endpoints,
    side = the side of that edge (sign of d, left +). None when the route has no centreline or the edge
    lies before the route start / beyond its end."""
    poly = np.asarray(poly, float).reshape(-1, 2)
    if len(poly) < 2:
        return None
    fr = LaneFrame.from_route(route)
    s, d, _ = fr.project(poly)
    k = len(poly)
    ends = [(i, (i + 1) % k) for i in range(k)] if k > 2 else [(0, 1)]
    i, j = min(ends, key=lambda e: (max(abs(d[e[0]]), abs(d[e[1]])), min(s[e[0]], s[e[1]])))
    s_h = float(min(s[i], s[j]))
    if not fr.s_lo <= s_h <= fr.s_hi:
        return None
    side = "left" if d[i] + d[j] > 0.0 else "right"
    p = fr.point(s_h)[0]
    return Handover(s_h, side, (float(p[0]), float(p[1])), "layby_edge", (int(i), int(j)))


def _poly_dist(q: np.ndarray, poly: np.ndarray) -> np.ndarray:
    """Distance from points q (n, 2) to the closed polygon `poly` (0 inside; a 1- or 2-point "polygon" is
    a point / segment)."""
    q = np.asarray(q, float).reshape(-1, 2)
    poly = np.asarray(poly, float).reshape(-1, 2)
    if len(poly) == 1:
        return np.hypot(*(q - poly[0]).T)
    A = poly
    B = np.roll(poly, -1, axis=0) if len(poly) > 2 else poly[::-1]
    dd = B - A
    L2 = np.einsum("ij,ij->i", dd, dd)
    r = q[:, None, :] - A[None]
    t = np.clip(np.einsum("nij,ij->ni", r, dd) / np.where(L2 > 0, L2, 1.0), 0.0, 1.0)
    f = r - t[..., None] * dd[None]
    out = np.hypot(f[..., 0], f[..., 1]).min(axis=1)
    if len(poly) > 2:
        inside = np.array([_point_in_polygon(x, poly) for x in q], bool)
        out[inside] = 0.0
    return out


def band_handover(route, poly: np.ndarray, *, s_from: float | None = None) -> Handover | None:
    """§2.3.8 s_h of a prefab area (rest area, fuel station, company yard): the lane position where the
    area's entry begins, the least route s >= s_from (default: the route start) at which the lane band
    (the union of the centreline's discs of radius W/2, §4.1 "W") meets the area polygon:
    inf{s : dist(c(s), poly) <= W/2} (`_band_hit`, to float resolution). side = the side of the area's
    nearest point at s_h (sign of its d; the centroid's when c(s_h) is inside the area). None
    when the band never meets the area on the route. A route that ends at the prefab's entry node reaches
    no such point inside it; the lane DP's route into the prefab is the caller's (P3), and
    `prefab_handover_branches` gives P2's part: each branch from the entry node and its s_h along it."""
    poly = np.asarray(poly, float).reshape(-1, 2)
    fr = LaneFrame.from_route(route)
    lo = fr.s_lo if s_from is None else max(float(s_from), fr.s_lo)
    return _band_hit(fr, poly, lo, W / 2.0, "band_meets_area")


def _edges(poly: np.ndarray) -> list[tuple[np.ndarray, np.ndarray]]:
    """Edges of a closed polygon (a point: one degenerate edge; two points: one segment)."""
    k = len(poly)
    if k == 1:
        return [(poly[0], poly[0])]
    if k == 2:
        return [(poly[0], poly[1])]
    return [(poly[i], poly[(i + 1) % k]) for i in range(k)]


def _pt_seg(x: np.ndarray, p0: np.ndarray, p1: np.ndarray) -> float:
    d = p1 - p0
    L2 = float(d @ d)
    t = 0.0 if L2 == 0.0 else min(max(float((x - p0) @ d) / L2, 0.0), 1.0)
    f = x - p0 - t * d
    return math.hypot(f[0], f[1])


def _first_within(A: np.ndarray, a: np.ndarray, poly: np.ndarray, h: float) -> float | None:
    """The least lambda in [0, 1] with dist(A + lambda a, poly) <= h, None if there is none. The distance
    to one edge is convex along the chord: its minimum by golden section (to `_EMAP_BRACKET`), the first
    crossing of h before it by bisection to float; entering the polygon crosses an edge (distance 0), and
    a chord starting inside has lambda = 0."""
    if _poly_dist(A, poly)[0] <= h:
        return 0.0
    g = (math.sqrt(5.0) - 1.0) / 2.0                  # P: golden ratio (mathematics)
    best = None
    for p0, p1 in _edges(poly):
        def f(lam: float) -> float:
            return _pt_seg(A + lam * a, p0, p1)
        lo, hi = 0.0, 1.0
        x1, x2 = hi - g * (hi - lo), lo + g * (hi - lo)
        f1, f2 = f(x1), f(x2)
        while hi - lo > _EMAP_BRACKET:
            if f1 <= f2:
                hi, x2, f2 = x2, x1, f1
                x1 = hi - g * (hi - lo)
                f1 = f(x1)
            else:
                lo, x1, f1 = x1, x2, f2
                x2 = lo + g * (hi - lo)
                f2 = f(x2)
        lam_s, f_s = min((x1, f1), (x2, f2), (1.0, f(1.0)), key=lambda t: t[1])
        if f_s > h:
            continue
        lo, hi = 0.0, lam_s
        while True:
            mid = 0.5 * (lo + hi)
            if not lo < mid < hi:
                break
            if f(mid) <= h:
                hi = mid
            else:
                lo = mid
        if best is None or hi < best:
            best = hi
    return best


def _band_hit(fr: LaneFrame, poly: np.ndarray, s_lo: float, half: float, how: str) -> Handover | None:
    """The least s >= s_lo at which the centreline's disc of radius `half` meets `poly` (non-gap chords of
    the frame in s order; a chord is examined only when an endpoint lies within half + its length / 2 of
    the polygon, the distance being 1-Lipschitz along it)."""
    k0 = int(fr.seg_of(s_lo))
    for k in range(k0, fr.M - 1):
        if fr.gap[k]:
            continue
        s_a = max(float(fr.S[k]), float(s_lo))
        A = fr.point(s_a)[0]
        B = fr.P[k + 1]
        a = B - A
        La = math.hypot(a[0], a[1])
        if La == 0.0:
            continue
        dA, dB = _poly_dist(np.stack([A, B]), poly)
        if min(dA, dB) - La / 2.0 > half:
            continue
        lam = _first_within(A, a, poly, half)
        if lam is None:
            continue
        s_h = s_a + lam * (float(fr.S[k + 1]) - s_a)
        c = A + lam * a
        if _poly_dist(c, poly)[0] == 0.0:
            tgt = poly.mean(axis=0)
        else:
            cand = []
            for p0, p1 in _edges(poly):
                d = p1 - p0
                L2 = float(d @ d)
                t = 0.0 if L2 == 0.0 else min(max(float((c - p0) @ d) / L2, 0.0), 1.0)
                cand.append(p0 + t * d)
            tgt = min(cand, key=lambda x: math.hypot(*(x - c)))
        _s, dq, _g = fr.project(tgt, s_h)
        side = "left" if float(dq[0]) > 0.0 else "right"
        return Handover(float(s_h), side, (float(c[0]), float(c[1])), how, None)
    return None


def prefab_handover_branches(md, pf_uid: int, entry_node: int, poly: np.ndarray, lane: int | None = None
                             ) -> list[tuple[LaneRef, float, str]]:
    """§2.3.8, P2's part of a prefab area leg whose route ends at the prefab's entry node: for every
    branch of the prefab from that node (entry rank `lane`, every rank by default) whose lane band meets
    the area polygon, (its LaneRef, s_h along the branch = `band_handover` on the branch alone, side),
    sorted by s_h. The lane route into the prefab along one of them ends at s_h (§2.3.8 "the end of the
    lane route inside the prefab")."""
    lg = lane_graph(md)
    pf = md.prefabs[pf_uid]
    k = md.prefab_node_index(pf, entry_node)
    out = []
    for br in lg.branches(pf, k, None, lane):
        p = _dedupe(lg.branch_pts(pf, br))
        if len(p) < 2:
            continue
        got = _band_hit(LaneFrame.from_polyline(p), np.asarray(poly, float).reshape(-1, 2), 0.0, W / 2.0,
                        "band_meets_area")
        if got is not None:
            out.append((lg.prefab_ref(pf, br), got.s, got.side))
    out.sort(key=lambda t: t[1])
    return out


# =====================================================================================================
# OF23 observation points (§2.3.4 "Which data", "Scheduled", rd21)
# =====================================================================================================

OF23_DELTA_M = 3.0          # D: §2.3.4 the step the list is for (Δ = 3.0 m at 588 of 624 step ends)


def of23_observation_points(md, blocking: dict | None = None, range_m: float | None = None,
                            routes: list | None = None) -> dict:
    """§2.3.4 "Scheduled" (OF23, rd21): where AI tracks across Δ = 3.0 look-change joins can be logged.
      * joins: the road-road joins of the lane-shift table's steps (`lane_shift_table["formula"]["steps"]`)
        whose largest |step| is Δ = 3.0 within the table's check tolerance (D), one per road pair: node,
        position, the two roads, the look pair (sorted, the join is crossed both ways).
      * pairs: the joins grouped by look pair, ordered by how many blocking items share the pair (`blocking`:
        {road uid: occurrences}, P3's no_lane_band items; an item counts for every pair of its own Δ = 3.0
        joins), then by the number of joins; ties by look names.
      * observation points: rest areas and gas stations (`tripplan.spot_index`, centre), lay-bys
        (`tripplan.layby_index`, centroid), company yards (`MapData.companies`, the company node). With the
        measured ETS2LA range R (OF8: `range_m`, default `world.load_traffic_range()`, the persisted lower
        bound) every point within R of a join is listed with its distance; while R is not measured (0) the
        nearest point of each kind is listed per join instead (`within_range` None), so the list is cut at
        R once E6 measures it, without a chosen radius.
      * routes: `routes` = [(name, steps)] of plannable routes (the caller's lane plans succeeded): per join
        the routes passing within R (node positions of their steps; an upper bound of the distance), or the
        nearest one while R is not measured.
    Distances are Euclidean in the map plane (m)."""
    from .tripplan import layby_index, spot_index
    from .world import load_traffic_range
    lg = lane_graph(md)
    R = float(load_traffic_range() if range_m is None else range_m)
    tab = lg.lane_shift_table["formula"]
    tol = float(tab["check_tolerance_m"])
    big: dict = {}
    for st in tab["steps"]:
        a, b = int(st["road"], 16), int(st["next_road"], 16)
        k = (min(a, b), max(a, b))
        big[k] = max(big.get(k, 0.0), abs(float(st["step_m"])))
    joins = []
    for (a, b), d in sorted(big.items()):
        if abs(d - OF23_DELTA_M) > tol or a not in md.roads or b not in md.roads:
            continue
        ra, rb = md.roads[a], md.roads[b]
        node = next((u for u in (ra.a, ra.b) if u in (rb.a, rb.b)), None)
        if node is None or node not in md.nodes:
            continue
        n = md.nodes[node]
        joins.append({"node": f"{node:x}", "x": float(n.x), "z": float(n.y), "roads": [f"{a:x}", f"{b:x}"],
                      "step_m": d, "looks": sorted([ra.look, rb.look])})
    pts: list = []
    for sp in spot_index(md):
        kind = "rest_area" if sp.rest_poi is not None else "gas"
        pts.append((kind, f"{sp.uid:x}", float(sp.centre[0]), float(sp.centre[1])))
    for lb in layby_index(md):
        pts.append(("layby", str(lb.poi.get("uid") or lb.poi.get("prefabUid") or ""), float(lb.centroid[0]),
                    float(lb.centroid[1])))
    for c in md.companies:
        n = md.nodes.get(c.node)
        if n is not None:
            pts.append(("company", f"{c.token}@{c.city}", float(n.x), float(n.y)))
    P = np.array([(x, z) for _k, _i, x, z in pts], float).reshape(-1, 2)
    kinds = sorted({k for k, _i, _x, _z in pts})
    rt = []
    for name, steps in routes or []:
        Q = np.array([(md.nodes[u].x, md.nodes[u].y) for u, _d, _it in steps if u in md.nodes], float).reshape(-1, 2)
        if len(Q):
            rt.append((name, Q))
    for j in joins:
        c = np.array([j["x"], j["z"]])
        d = np.hypot(*(P - c).T) if len(P) else np.zeros(0)
        if R > 0:
            idx = np.flatnonzero(d <= R)
            j["points"] = [[pts[i][0], pts[i][1], round(float(d[i]), 1)] for i in idx[np.argsort(d[idx])]]
        else:
            j["points"] = []
            for k in kinds:
                idx = [i for i in range(len(pts)) if pts[i][0] == k]
                if idx:
                    i = min(idx, key=lambda i: d[i])
                    j["points"].append([k, pts[i][1], round(float(d[i]), 1)])
        dr = sorted((float(np.min(np.hypot(*(Q - c).T))), name) for name, Q in rt)
        j["routes"] = ([[nm, round(x, 1)] for x, nm in dr if x <= R] if R > 0 else
                       [[nm, round(x, 1)] for x, nm in dr[:1]])
    by: dict = {}
    for j in joins:
        by.setdefault(tuple(j["looks"]), []).append(j)
    blk = {int(k, 16) if isinstance(k, str) else int(k): int(v) for k, v in (blocking or {}).items()}
    n_blk: dict = {}
    for pair, js in by.items():
        roads = {int(r, 16) for j in js for r in j["roads"]}
        n_blk[pair] = sum(v for u, v in blk.items() if u in roads)
    order = sorted(by, key=lambda pr: (-n_blk[pr], -len(by[pr]), pr))
    return {"schema": "ets2bot.of23_points/1", "delta_m": OF23_DELTA_M, "tolerance_m": tol,
            "range_m": R, "within_range": (R > 0) or None, "n_joins": len(joins),
            "n_points": {k: sum(1 for p in pts if p[0] == k) for k in kinds}, "n_routes": len(rt),
            "blocking_total": int(sum(blk.values())),
            "blocking_on_delta_joins": int(sum(n_blk.values())),
            "pairs": [{"looks": list(pr), "n_blocking": n_blk[pr], "n_joins": len(by[pr]), "joins": by[pr]}
                      for pr in order]}


__all__ = ["W", "raster_cell", "LaneGraph", "PrefabBranch", "lane_graph", "lane_geometry", "resolve_prefab_ref",
           "e_map", "span_e_map", "LaneFrame", "lane_frame", "Handover", "layby_handover", "band_handover",
           "prefab_handover_branches",
           "traffic_side", "is_roundabout", "Island",
           "lc_regime", "LcRegime", "ParallelSection", "parallel_sections", "parallel_intervals", "junction_surface", "SpawnPoint", "spawn_points",
           "AreaTooLarge", "lane_route_from", "LaneRunShort", "LaneLine", "item_lanes", "area_lanes",
           "cycle_orientation", "departure_side", "approach_classes", "branch_heading_change", "turn_of",
           "roundabout_exit", "leave_side", "heading_side",
           "exit_geometry", "through_exit",
           "through_exits", "merge_of", "stop_lines", "route_items", "item_length", "AllowedArea",
           "hermite_pt", "hermite_curvature_extrema", "lane_rmin", "token_class", "TRUCK_FORBIDDEN_RULES",
           "game_names", "extract_game_names", "ui_language", "game_home_dir", "of23_observation_points",
           "country_imperial"]
