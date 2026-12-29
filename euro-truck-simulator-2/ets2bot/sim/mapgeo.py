"""Paved surface and terrain height from the parsed map (ets2bot.mapdata), for the simulator.

Paved surface = union of
  * road carriageways: for every road, the band between the outer edges of each travel
    direction's lanes (+- LANE_W / 2), the road's outer edges widened by the look's shoulder space
    (europe-roadLooks.json `shoulderSpaceLeft/Right`; negative values, used by invisible AI roads,
    count as 0). Lane centres: `lane_offset` below = `MapData.lane_offset` (the look rule; mirrored
    in left-hand traffic) moved outward by the median offset of the prefab nav-curve lane ends from
    that rule, per look, direction and lane over the whole map (`look_lane_shifts`): the game's lanes
    as its prefabs meet them. The rule is exact for most looks and off by 0.5-5 m for others (e.g.
    un22_2m -1.6 m, balt11 -1.0 m, look1 +1.0 m). This measurement is the sim's own and stays
    independent of lanegraph's lane centres (which the AI lanes and lane metrics use, lanegeo), so
    that the paved check can catch an error in the planner's lane geometry;
  * prefab lanes: every nav-curve branch (`MapData.prefab_branches`) +- LANE_W / 2, with round
    caps of radius LANE_W / 2 at both ends (closing the joints with roads at an angle);
  * prefab "road" map points: the strips the map draws between connected road map points,
    lanes x LANE_W wide ("auto" lane counts = the lane count of the roads at that prefab's nodes);
  * prefab polygons of map colour 0 / 1 (road / paved areas: car parks, company yards, junction
    surfaces); colours 2 / 3 (buildings / hatched islands, verges) are not paved.
Everything is map data; LANE_W is the map's lane width.

The union is rasterised per CELL x CELL tile at RES (numerical resolution: a point is classified
by the centre of its RES cell, so boundary positions are exact to RES / sqrt(2)).

Terrain height: node heights (`Node.h`) interpolated linearly in arclength along road centre lines
and prefab branches. Surfaces overlap in plan where roads cross at different levels (bridges, ramps,
stacked junctions), so heights are kept per map item ("layers"): on a HRES raster, every grid point
inside an item's paved polygons gets the height of that item's own nearest centre geometry,
bilinearly interpolated. A query picks, among the layers present at the point, the one closest to
the caller's current height (`ref`: the vehicle cannot jump between levels); without `ref`, the
layer whose centre geometry is nearest. Off every paved polygon the height of the nearest centre
geometry of any item is used. Grade comes from the height difference between the axles (plant.py).
"""
from __future__ import annotations

import json
import math
import os

import numpy as np
from matplotlib.path import Path as MplPath
from scipy import ndimage

from ..mapdata import DATA_DIR, LANE_W, MapData, tangents

CELL = 64.0             # m - tile size
RES = 0.1               # m - paved raster resolution
HRES = 1.0              # m - height raster resolution
EPS = 1e-6              # m - boundary inclusion (numerical)
CHUNK = 8               # polyline vertices per strip polygon (keeps polygon bounding boxes small)
_DISC = (LANE_W / 2.0) * np.stack([np.cos(np.linspace(0, 2 * np.pi, 33)[:-1]),
                                   np.sin(np.linspace(0, 2 * np.pi, 33)[:-1])], axis=1)   # 32-gon, inscribed
SHIFT_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                          "data", "sim", "look_lane_shift.json")


SHIFT_SCHEMA = "ets2bot.sim.lane_shift/2"


def _lht_of(md: MapData):
    """Traffic handedness per road item: lanegraph's per-country measurement (docs/architecture.md 2.4.5;
    map data). look_lane_shifts cross-checks it road end by road end (handedness_check)."""
    from ..lanegraph import lane_graph
    return lane_graph(md).is_lht


def look_lane_shifts(md: MapData, path: str = SHIFT_FILE) -> dict:
    """The paved check's own lane positions: per (look, travel direction, lane) the median outward
    offset (m) of the prefab nav-curve lane ends from MapData.lane_offset (mirrored in left-hand
    traffic), over every road end attached to a prefab (map data only; cached in data/sim).

    Samples: at a road end, the nav-curve ends (MapData.prefab_branches) at that node, split by travel
    direction from the topology (a curve arriving at the road's start node feeds a->b traffic), one
    position per lane (curves of one lane share its end; same-direction lanes are LANE_W apart, so
    ends closer than LANE_W / 2 are one lane). When a direction has as many positions as the road has
    lanes, they are paired with the look-rule lanes in lateral order; the sample is the offset along
    the outward normal (right of travel, left in left-hand traffic). Applied (lane_offset): the lane's
    median, else the look's median, else 0. Built without lanegraph's lane geometry: only its
    handedness is used, and that is cross-checked here (handedness_check: per road end with both
    directions' lane ends, lanegraph left-hand vs the a->b ends lying left of the b->a ends)."""
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            got = json.load(f)
        if got.get("schema") == SHIFT_SCHEMA:
            return got
    is_lht = _lht_of(md)
    lane_s: dict[tuple, list[float]] = {}
    look_s: dict[str, list[float]] = {}
    votes: dict[str, int] = {}
    for road in md.roads.values():
        nf, nb = md.lane_counts(road, True), md.lane_counts(road, False)
        if not (nf or nb) or road.a not in md.nodes or road.b not in md.nodes or road.a == road.b:
            continue
        c = md.road_center(road, 1.0)
        if len(c) < 3:
            continue
        lh = is_lht(road.uid)
        sg = -1.0 if lh else 1.0
        for node, at_start in ((road.a, True), (road.b, False)):
            e = _lane_ends_at(md, node, c, at_start)
            if not e:
                continue
            if e[0] and e[1]:
                key = f"lanegraph_{'left' if lh else 'right'}__ab_ends_{'left' if np.mean(e[0]) < np.mean(e[1]) else 'right'}"
                votes[key] = votes.get(key, 0) + 1
            for fw, ends, n in ((True, e[0], nf), (False, e[1], nb)):
                lat = _distinct(ends)
                if not n or len(lat) != n:
                    continue
                u = sg if fw else -sg            # outward normal of this direction, in a->b right offsets
                model = [u * md.lane_offset(road, fw, k) for k in range(n)]
                order = sorted(range(n), key=lambda k: u * model[k])
                for k, v in zip(order, sorted(lat, key=lambda q: u * q)):
                    d = (v - model[k]) * u
                    lane_s.setdefault((road.look, fw, k), []).append(d)
                    look_s.setdefault(road.look, []).append(d)
    tab = {"schema": SHIFT_SCHEMA,
           "definition": "per road look and lane (f<k> / b<k>: a->b / b->a travel, k from the divider as "
                         "MapData.lane_offset): median outward offset (m) of the prefab nav-curve lane ends from "
                         "the look-rule lane (MapData.lane_offset, mirrored in left-hand traffic) at road ends "
                         "attached to a prefab; ends of one direction paired with its lanes in lateral order "
                         "when the counts agree; outward = right of travel (left in left-hand traffic)",
           "applied": "lane median, else look median, else 0",
           "lanes": {}, "n_lanes": {}, "looks": {}, "n": {}, "quartiles_m": {}, "handedness_check": votes}
    for (look, fw, k), v in sorted(lane_s.items()):
        q = f"{'f' if fw else 'b'}{k}"
        tab["lanes"].setdefault(look, {})[q] = float(np.median(v))
        tab["n_lanes"].setdefault(look, {})[q] = len(v)
    for look, v in sorted(look_s.items()):
        tab["looks"][look] = float(np.median(v))
        tab["n"][look] = len(v)
        tab["quartiles_m"][look] = [float(np.percentile(v, 25)), float(np.percentile(v, 75))]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(tab, f, indent=0, sort_keys=True)
    return tab


_SHIFTS: dict[int, tuple] = {}


def _shift_table(md: MapData) -> tuple:
    got = _SHIFTS.get(id(md))
    if got is None or got[0] is not md:
        got = _SHIFTS[id(md)] = (md, look_lane_shifts(md), _lht_of(md))
    return got


def lane_offset(md: MapData, road, forward: bool, lane: int) -> float:
    """Right offset of a lane centre from the road centre line for travel direction `forward`, as the
    paved check places it: MapData.lane_offset (mirrored in left-hand traffic) moved outward by the
    measured shift (look_lane_shifts)."""
    _, tab, is_lht = _shift_table(md)
    sg = -1.0 if is_lht(road.uid) else 1.0
    sh = tab["lanes"].get(road.look, {}).get(f"{'f' if forward else 'b'}{lane}")
    if sh is None:
        sh = tab["looks"].get(road.look, 0.0)
    return sg * (md.lane_offset(road, forward, lane) + sh)


def _lane_ends_at(md: MapData, node_uid: int, c: np.ndarray, at_start: bool):
    """Lane-end offsets (right of the road's a->b direction +) of the prefab nav curves at a road
    end node, split by travel direction: (a->b lanes, b->a lanes); None if no prefab is there."""
    n = md.nodes.get(node_uid)
    if n is None:
        return None
    pf = next((md.prefabs[x] for x in (n.fwd, n.bwd) if x in md.prefabs), None)
    if pf is None or pf.token not in md.descs:
        return None
    p0, t = (c[0], c[1] - c[0]) if at_start else (c[-1], c[-1] - c[-2])
    t = t / max(float(np.linalg.norm(t)), 1e-9)
    rn = np.array([-t[1], t[0]])
    fwd_l, bwd_l = [], []
    for br, w in md.prefab_branches(pf):
        if len(w) < 2:
            continue
        for q, arrives in ((w[-1], True), (w[0], False)):
            try:
                nu = md.prefab_node_uid(pf, br.end if arrives else br.start)
            except ZeroDivisionError:
                continue
            if nu != node_uid or abs(float((q - p0) @ t)) > 1.0:
                continue
            # a curve arriving at the road's start node feeds a->b traffic; one leaving it takes b->a
            # traffic; the other way round at the end node
            (fwd_l if arrives == at_start else bwd_l).append(float((q - p0) @ rn))
    return fwd_l, bwd_l


def _looks_shoulders() -> dict[str, tuple[float, float]]:
    with open(os.path.join(DATA_DIR, "europe-roadLooks.json"), encoding="utf-8") as f:
        return {lk["token"]: (max(0.0, float(lk.get("shoulderSpaceLeft") or 0.0)),
                              max(0.0, float(lk.get("shoulderSpaceRight") or 0.0)))
                for lk in json.load(f)}


def _strips(p: np.ndarray, lo: float, hi: float, t0=None, t1=None) -> list[np.ndarray]:
    """Polygons covering the band [lo, hi] (signed right offsets) along polyline p, in chunks.
    t0 / t1: exact unit tangents at the ends (a road's node directions), so that roads meeting at a
    node share their end edges exactly."""
    if len(p) < 2:
        return []
    t = tangents(p)
    if t0 is not None:
        t[0] = t0
    if t1 is not None:
        t[-1] = t1
    rn = np.stack([-t[:, 1], t[:, 0]], axis=1)
    L = p + rn * np.broadcast_to(np.asarray(lo, float), (len(p),))[:, None]
    R = p + rn * np.broadcast_to(np.asarray(hi, float), (len(p),))[:, None]
    out = []
    for i in range(0, len(p) - 1, CHUNK):
        j = min(i + CHUNK, len(p) - 1)
        out.append(np.vstack([L[i:j + 1], R[i:j + 1][::-1]]))
    return out


class _Item:
    __slots__ = ("polys", "lines")

    def __init__(self) -> None:
        self.polys: list[np.ndarray] = []           # paved polygons
        self.lines: list[tuple[np.ndarray, np.ndarray]] = []   # (points, heights) for the terrain


class MapGeometry:
    def __init__(self, md: MapData) -> None:
        self.md = md
        self.shoulders = _looks_shoulders()
        self._items: dict[int, _Item] = {}
        self.lane_table = _shift_table(md)[1]
        self._tiles: dict[tuple[int, int], tuple[np.ndarray, np.ndarray]] = {}
        from .. import yard as Y
        self._Y = Y

    # ---------------------------------------------------------------- per map item
    def _road(self, road) -> _Item:
        md, it = self.md, _Item()
        a, b = md.nodes.get(road.a), md.nodes.get(road.b)
        if a is None or b is None:
            return it
        c = md.road_center(road, 1.0)
        if len(c) < 2:
            return it
        s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(c, axis=0), axis=1))])
        it.lines.append((c, a.h + (b.h - a.h) * s / max(s[-1], 1e-6)))
        sl, sr = self.shoulders.get(road.look, (0.0, 0.0))
        ends = (np.array([math.cos(a.r), math.sin(a.r)]), np.array([math.cos(b.r), math.sin(b.r)]))
        bands = []
        for fw, sgn in ((True, 1.0), (False, -1.0)):
            n = md.lane_counts(road, fw)
            if n:
                # right offsets of a -> b; lanes for b -> a travel: right of that direction = left of a -> b
                offs = [sgn * lane_offset(md, road, fw, k) for k in range(n)]
                bands.append([min(offs) - LANE_W / 2.0, max(offs) + LANE_W / 2.0])
        if bands:
            # shoulders at the road's outer edges: left edge (of a -> b) + shoulderSpaceLeft, right + Right
            lo_all, hi_all = min(bd[0] for bd in bands), max(bd[1] for bd in bands)
            for bd in bands:
                if bd[0] == lo_all:
                    bd[0] -= sl
                if bd[1] == hi_all:
                    bd[1] += sr
                it.polys += _strips(c, bd[0], bd[1], *ends)
        return it

    def _prefab(self, pf) -> _Item:
        md, Y, it = self.md, self._Y, _Item()
        nodes = [md.nodes[u] for u in pf.nodes if u in md.nodes]
        h_mean = float(np.mean([n.h for n in nodes])) if nodes else 0.0
        for br, w in md.prefab_branches(pf):
            if len(w) < 2:
                continue
            try:
                n0 = md.nodes.get(md.prefab_node_uid(pf, br.start))
                n1 = md.nodes.get(md.prefab_node_uid(pf, br.end))
            except ZeroDivisionError:
                n0 = n1 = None
            s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(w, axis=0), axis=1))])
            h = (n0.h + (n1.h - n0.h) * s / max(s[-1], 1e-6)) if (n0 is not None and n1 is not None) \
                else np.full(len(w), h_mean)
            it.lines.append((w, h))
            it.polys += _strips(w, -LANE_W / 2.0, LANE_W / 2.0)
            # round caps: a lane is the set of points within LANE_W / 2 of its centre line; the caps
            # close the wedge between this curve's square end and the adjoining road's at an angle
            it.polys += [w[0] + _DISC, w[-1] + _DISC]
        raw = Y.desc_raw(pf.token) or {"mapPoints": []}
        mp = raw["mapPoints"]
        if not mp:
            return it
        xy = md.prefab_xform(pf)(np.array([[q["x"], q["y"]] for q in mp], float))
        auto = []
        for n in nodes:
            for u in (n.fwd, n.bwd):
                if u in md.roads:
                    r = md.roads[u]
                    auto.append(md.lane_counts(r, True) + md.lane_counts(r, False))
        auto_n = max(auto) if auto else 0
        for i, q in enumerate(mp):
            if q.get("type") != "road":
                continue
            for j in q.get("neighbors", []):
                if j <= i or j >= len(mp) or mp[j].get("type") != "road":
                    continue
                nl = []
                for e in (q, mp[j]):
                    lanes = 0.0
                    for k in ("lanesLeft", "lanesRight"):
                        v = e.get(k)
                        lanes += (auto_n / 2.0) if v == "auto" else float(v or 0)
                    nl.append(lanes)
                half = max(nl) * LANE_W / 2.0 + abs(float(q.get("offset") or 0.0)) / 2.0
                seg = np.array([xy[i], xy[j]])
                if half <= 0 or np.linalg.norm(seg[1] - seg[0]) < 1e-3:
                    continue
                it.polys += _strips(seg, -half, half)
        for ring in Y._rings(mp):
            if str(mp[ring[0]].get("color")) in ("0", "1"):
                it.polys.append(xy[ring])
        return it

    def item(self, uid: int) -> _Item:
        got = self._items.get(uid)
        if got is None:
            md = self.md
            if uid in md.roads:
                got = self._road(md.roads[uid])
            elif uid in md.prefabs and md.prefabs[uid].token in md.descs:
                got = self._prefab(md.prefabs[uid])
            else:
                got = _Item()
            self._items[uid] = got
        return got

    # ---------------------------------------------------------------- tiles
    def tile(self, key: tuple[int, int]) -> tuple[np.ndarray, np.ndarray]:
        got = self._tiles.get(key)
        if got is not None:
            return got
        x0, z0 = key[0] * CELL, key[1] * CELL
        n = int(round(CELL / RES))
        paved = np.zeros((n, n), bool)
        nh = int(round(CELL / HRES)) + 1
        hx = x0 + np.arange(nh) * HRES
        hz = z0 + np.arange(nh) * HRES
        hpts = np.stack(np.meshgrid(hx, hz, indexing="ij"), axis=-1).reshape(-1, 2)
        hbest = np.full(len(hpts), np.inf)
        hval = np.full(len(hpts), np.nan)
        layers: list[tuple[np.ndarray, np.ndarray]] = []
        for uid in self.md.items_near(x0 + CELL / 2, z0 + CELL / 2, CELL):
            it = self.item(uid)
            imask = np.zeros(len(hpts), bool)
            for poly in it.polys:
                bx0, bz0 = poly.min(axis=0)
                bx1, bz1 = poly.max(axis=0)
                sel = ((hpts[:, 0] >= bx0) & (hpts[:, 0] <= bx1) & (hpts[:, 1] >= bz0) & (hpts[:, 1] <= bz1)
                       & ~imask)
                if sel.any():
                    idx = np.flatnonzero(sel)
                    imask[idx[_inside(poly, hpts[idx])]] = True
            if imask.any() and it.lines:
                lb, lh = np.full(int(imask.sum()), np.inf), np.full(int(imask.sum()), np.nan)
                for pts, h in it.lines:
                    d, hh = _nearest_on_polyline(hpts[imask], pts, h)
                    m = d < lb
                    lb[m], lh[m] = d[m], hh[m]
                LH, LD = np.full(len(hpts), np.nan), np.full(len(hpts), np.nan)
                LH[imask], LD[imask] = lh, lb
                layers.append((LH.reshape(nh, nh), LD.reshape(nh, nh)))
            for poly in it.polys:
                bx0, bz0 = poly.min(axis=0)
                bx1, bz1 = poly.max(axis=0)
                i0, i1 = max(0, int((bx0 - x0) / RES)), min(n, int(math.ceil((bx1 - x0) / RES)) + 1)
                j0, j1 = max(0, int((bz0 - z0) / RES)), min(n, int(math.ceil((bz1 - z0) / RES)) + 1)
                if i0 >= i1 or j0 >= j1:
                    continue
                gx = x0 + (np.arange(i0, i1) + 0.5) * RES
                gz = z0 + (np.arange(j0, j1) + 0.5) * RES
                g = np.stack(np.meshgrid(gx, gz, indexing="ij"), axis=-1).reshape(-1, 2)
                m = _inside(poly, g).reshape(i1 - i0, j1 - j0)
                paved[i0:i1, j0:j1] |= m
            for pts, h in it.lines:
                if (pts[:, 0].max() < x0 - CELL or pts[:, 0].min() > x0 + 2 * CELL or
                        pts[:, 1].max() < z0 - CELL or pts[:, 1].min() > z0 + 2 * CELL):
                    continue
                d, hh = _nearest_on_polyline(hpts, pts, h)
                better = d < hbest
                hbest[better] = d[better]
                hval[better] = hh[better]
        hgrid = hval.reshape(nh, nh)
        if np.isnan(hgrid).all():
            hgrid = None
        got = self._tiles[key] = (paved, hgrid, layers)
        return got

    # ---------------------------------------------------------------- queries
    def paved(self, pts) -> np.ndarray:
        """bool per point (x, z): on the paved surface."""
        pts = np.atleast_2d(np.asarray(pts, float))
        out = np.zeros(len(pts), bool)
        kx = np.floor(pts[:, 0] / CELL).astype(np.int64)
        kz = np.floor(pts[:, 1] / CELL).astype(np.int64)
        for key in set(zip(kx.tolist(), kz.tolist())):
            m = (kx == key[0]) & (kz == key[1])
            pv = self.tile(key)[0]
            i = np.minimum(((pts[m, 0] - key[0] * CELL) / RES).astype(np.int64), pv.shape[0] - 1)
            j = np.minimum(((pts[m, 1] - key[1] * CELL) / RES).astype(np.int64), pv.shape[1] - 1)
            out[m] = pv[i, j]
        return out

    def paved_distance(self, x: float, z: float) -> float:
        """Distance (m) from (x, z) to the nearest paved cell of its tile (0 on the paved area;
        diagnostic only - limited to the tile)."""
        key = (int(math.floor(x / CELL)), int(math.floor(z / CELL)))
        pv = self.tile(key)[0]
        if not pv.any():
            return math.inf
        dist = ndimage.distance_transform_edt(~pv) * RES
        i = min(int((x - key[0] * CELL) / RES), pv.shape[0] - 1)
        j = min(int((z - key[1] * CELL) / RES), pv.shape[1] - 1)
        return float(dist[i, j])

    def height(self, x: float, z: float, ref: float | None = None) -> float | None:
        """Terrain height at (x, z). ref = the caller's current height (selects the level where
        surfaces overlap in plan); None = the level whose centre geometry is nearest."""
        key = (int(math.floor(x / CELL)), int(math.floor(z / CELL)))
        _, hg, layers = self.tile(key)
        if hg is None:
            return None
        u = (x - key[0] * CELL) / HRES
        v = (z - key[1] * CELL) / HRES
        i, j = min(int(u), hg.shape[0] - 2), min(int(v), hg.shape[1] - 2)
        fu, fv = u - i, v - j
        best = None
        for LH, LD in layers:
            q = LH[i:i + 2, j:j + 2]
            ok = ~np.isnan(q)
            if not ok.any():
                continue
            h = _bilinear(q, fu, fv) if ok.all() else float(q[ok].mean())
            key_ = abs(h - ref) if ref is not None else float(np.nanmin(LD[i:i + 2, j:j + 2]))
            if best is None or key_ < best[0]:
                best = (key_, h)
        if best is not None:
            return best[1]
        q = hg[i:i + 2, j:j + 2]
        if np.isnan(q).any():
            vals = q[~np.isnan(q)]
            return float(vals.mean()) if len(vals) else None
        return _bilinear(q, fu, fv)


def _bilinear(q: np.ndarray, fu: float, fv: float) -> float:
    return float(q[0, 0] * (1 - fu) * (1 - fv) + q[1, 0] * fu * (1 - fv) + q[0, 1] * (1 - fu) * fv + q[1, 1] * fu * fv)


def _inside(poly: np.ndarray, pts: np.ndarray) -> np.ndarray:
    """Points in the closed polygon (its boundary included: a point on the edge shared by two
    adjacent strips is paved). EPS is numerical only; the grown side depends on the orientation."""
    x, z = poly[:, 0], poly[:, 1]
    area2 = float(np.dot(x, np.roll(z, -1)) - np.dot(z, np.roll(x, -1)))
    return MplPath(poly).contains_points(pts, radius=EPS if area2 > 0 else -EPS)


def _distinct(lats: list[float]) -> list[float]:
    """Lane positions from nav-curve ends (several curves start from one lane): values closer than
    half a lane width are the same lane."""
    out: list[float] = []
    for v in sorted(lats):
        if not out or v - out[-1] > LANE_W / 2.0:
            out.append(v)
    return out


def _nearest_on_polyline(q: np.ndarray, p: np.ndarray, h: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Distance from each q to polyline p and the interpolated height there."""
    a, b = p[:-1], p[1:]
    d = b - a
    L2 = np.maximum(np.sum(d * d, axis=1), 1e-12)
    best = np.full(len(q), np.inf)
    hv = np.full(len(q), np.nan)
    for k in range(len(a)):
        u = np.clip(((q - a[k]) @ d[k]) / L2[k], 0.0, 1.0)
        c = a[k] + u[:, None] * d[k]
        dist = np.linalg.norm(q - c, axis=1)
        m = dist < best
        best[m] = dist[m]
        hv[m] = h[k] + (h[k + 1] - h[k]) * u[m]
    return best, hv
