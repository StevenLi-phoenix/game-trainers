"""Lane-level map queries for the metrics and for building scenario traffic paths.

`LaneIndex.locate(x, z, heading)`: which road carriageway lane a point is in (road uid, travel
direction, lane index from the divider as in MapData.lane_offset, offset from the lane centre),
or which prefab branch band it is on. Road lane centres are the planner's: `lanegraph.road_lane`
(the look rule mirrored in left-hand traffic, moved to the game's lane positions by the measured
per-lane shift, snapped to the prefab lane ends), so sim traffic, lane metrics and planner share one
lane geometry; prefab lanes are MapData.prefab_branches. The paved check (mapgeo) keeps its own,
independent lane positions. Cached per item.

`lane_path(md, ...)`: an AI vehicle's route: the lane polyline under a start point continued
through the following items (prefab branch / road lane whose start is nearest the previous end,
the straightest one first), joined with mapdata._join (lanegraph road lanes already meet the
prefab lane ends where the lane counts agree, so the path follows the planner's lane geometry).
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from ..mapdata import LANE_W, MapData, PathSeg, _join, angdiff, heading_to_angle
from ..lanegraph import lane_graph


def _road_lanes(md: MapData, road, forward: bool, step: float = 1.0) -> list[np.ndarray]:
    """Lane centre polylines of a road for one travel direction (lanegraph.road_lane, snapped)."""
    lg = lane_graph(md)
    return [lg.road_lane(road.uid, forward, k, step) for k in range(max(1, md.lane_counts(road, forward)))]

TAU = 2.0 * math.pi


@dataclass
class LaneHit:
    kind: str               # "road" | "prefab"
    item: int
    forward: bool           # road: travelling a -> b
    lane: int               # road: lane index (0 = nearest the divider); prefab: branch index
    n_lanes: int
    lat: float              # signed offset from the lane centre (+ = right of travel)
    tangent: np.ndarray     # unit travel direction of the lane there
    s: float                # arclength along the road centre line (travel direction) / branch
    lat_road: float = 0.0   # road: signed offset from the road centre line (+ = right of travel)
    lht: bool = False       # road: left-hand traffic item (lanegraph traffic side)


class _Line:
    __slots__ = ("p", "s", "d", "L2")

    def __init__(self, p: np.ndarray) -> None:
        self.p = np.asarray(p, float)
        self.d = np.diff(self.p, axis=0)
        self.L2 = np.maximum(np.sum(self.d * self.d, axis=1), 1e-12)
        self.s = np.concatenate([[0.0], np.cumsum(np.sqrt(self.L2))])

    def project(self, q: np.ndarray) -> tuple[float, float, np.ndarray, bool]:
        """(s, signed lateral + = right, unit tangent, within the line's length)."""
        a = self.p[:-1]
        u = np.sum((q - a) * self.d, axis=1) / self.L2
        uc = np.clip(u, 0.0, 1.0)
        c = a + self.d * uc[:, None]
        dist = np.linalg.norm(q - c, axis=1)
        k = int(np.argmin(dist))
        t = self.d[k] / math.sqrt(self.L2[k])
        rel = q - c[k]
        lat = float(rel[0] * -t[1] + rel[1] * t[0])
        inside = not ((k == 0 and u[k] < 0.0) or (k == len(self.d) - 1 and u[k] > 1.0))
        return float(self.s[k] + uc[k] * math.sqrt(self.L2[k])), lat, t, inside


class LaneIndex:
    def __init__(self, md: MapData) -> None:
        self.md = md
        self._roads: dict[int, tuple] = {}
        self._prefabs: dict[int, list] = {}

    def _road(self, uid: int):
        got = self._roads.get(uid)
        if got is None:
            md = self.md
            road = md.roads[uid]
            c = md.road_center(road, 1.0)
            dirs = []
            for fw in (True, False):
                n = md.lane_counts(road, fw)
                if n:
                    lanes = [_Line(w) for w in _road_lanes(md, road, fw, 1.0)]
                    dirs.append((fw, n, lanes, _Line(c if fw else c[::-1])))
            got = self._roads[uid] = (road, dirs, lane_graph(md).is_lht(uid))
        return got

    def _prefab(self, uid: int):
        got = self._prefabs.get(uid)
        if got is None:
            pf = self.md.prefabs[uid]
            got = self._prefabs[uid] = [(i, br, _Line(w)) for i, (br, w) in enumerate(self.md.prefab_branches(pf))
                                        if len(w) >= 2]
        return got

    def locate(self, x: float, z: float, heading: float, max_angle: float = math.pi / 2) -> LaneHit | None:
        """The lane the point is in, travelling roughly along `heading` (SDK fraction).
        Roads first (a point on a road carriageway); otherwise the nearest prefab branch band."""
        md = self.md
        q = np.array([x, z])
        ang = heading_to_angle(heading)
        best = None
        for uid in md.items_near(x, z, 2 * LANE_W):
            if uid in md.roads:
                road, dirs, lht = self._road(uid)
                for fw, n, lanes, centre in dirs:
                    s, lat_c, t, inside = centre.project(q)
                    if not inside:
                        continue
                    if abs(angdiff(math.atan2(t[1], t[0]), ang)) > max_angle:
                        continue
                    lats = [ln.project(q)[1] for ln in lanes]
                    k = int(np.argmin(np.abs(lats)))
                    if abs(lats[k]) > LANE_W / 2.0:
                        continue
                    hit = LaneHit("road", uid, fw, k, n, lats[k], t, s, lat_c, lht)
                    if best is None or best[0] > 0 or abs(hit.lat) < abs(best[1].lat):
                        best = (0, hit)
        if best is not None:
            return best[1]
        for uid in md.items_near(x, z, 2 * LANE_W):
            if uid in md.prefabs and md.prefabs[uid].token in md.descs:
                for i, br, line in self._prefab(uid):
                    s, lat, t, inside = line.project(q)
                    if not inside or abs(lat) > LANE_W / 2.0:
                        continue
                    if abs(angdiff(math.atan2(t[1], t[0]), ang)) > max_angle:
                        continue
                    hit = LaneHit("prefab", uid, True, i, 1, lat, t, s)
                    if best is None or abs(hit.lat) < abs(best[1].lat):
                        best = (1, hit)
        return best[1] if best is not None else None

    def lane_line(self, hit: LaneHit) -> np.ndarray:
        """World polyline of the lane `hit` is in (travel direction)."""
        md = self.md
        if hit.kind == "road":
            return _road_lanes(md, md.roads[hit.item], hit.forward, 1.0)[hit.lane]
        return next(line.p for i, _, line in self._prefab(hit.item) if i == hit.lane)


def lane_path(md: MapData, x: float, z: float, heading: float, length: float, lane_shift: int = 0,
              prefer=None, with_end: bool = False):
    """An AI route of `length` m starting at the lane under (x, z) (shifted `lane_shift` lane
    indices on a road: + = away from the divider, i.e. to the right in right-hand traffic and to the
    left in left-hand traffic), continued item by item through the map.

    At each item end the continuation is the lane / branch whose start is within 3 m of the end
    (the joint tolerance mapdata._snap_roads uses), preferring `prefer(candidates)` if given, else
    the one with the smallest heading change, then the nearest start.
    with_end=True returns (path, exit node uid of the last item)."""
    li = LaneIndex(md)
    hit = li.locate(x, z, heading)
    if hit is None:
        raise ValueError(f"no lane at ({x:.1f}, {z:.1f})")
    segs: list[PathSeg] = []
    if hit.kind == "road":
        road = md.roads[hit.item]
        lanes = _road_lanes(md, road, hit.forward, 1.0)
        k = int(np.clip(hit.lane + lane_shift, 0, len(lanes) - 1))
        w = lanes[k]
        j = min(int(np.argmin(np.linalg.norm(w - np.array([x, z]), axis=1))), len(w) - 2)
        segs.append(PathSeg("road", hit.item, w[j:]))
        node = road.b if hit.forward else road.a
    else:
        pf = md.prefabs[hit.item]
        _, br, line = next(e for e in li._prefab(hit.item) if e[0] == hit.lane)
        j = min(int(np.argmin(np.linalg.norm(line.p - np.array([x, z]), axis=1))), len(line.p) - 2)
        segs.append(PathSeg("prefab", hit.item, line.p[j:]))
        node = md.prefab_node_uid(pf, br.end)
    total = float(np.sum(np.linalg.norm(np.diff(segs[0].pts, axis=0), axis=1)))
    prev_item = hit.item
    guard = 0
    while total < length and guard < 200:
        guard += 1
        end = segs[-1].pts[-1]
        tdir = segs[-1].pts[-1] - segs[-1].pts[-2]
        tdir = tdir / (np.linalg.norm(tdir) + 1e-9)
        n = md.nodes.get(node)
        if n is None:
            break
        nxt = n.fwd if n.bwd == prev_item else n.bwd
        if nxt == prev_item or nxt == 0:
            break
        cands = []
        if nxt in md.roads:
            road = md.roads[nxt]
            fw = road.a == node
            for kk, w in enumerate(_road_lanes(md, road, fw, 1.0)):
                cands.append(("road", nxt, w, road.b if fw else road.a))
        elif nxt in md.prefabs and md.prefabs[nxt].token in md.descs:
            pf = md.prefabs[nxt]
            i0 = md.prefab_node_index(pf, node)
            for br, w in md.prefab_branches(pf):
                if br.start == i0 and len(w) >= 2:
                    cands.append(("prefab", nxt, w, md.prefab_node_uid(pf, br.end)))
        cands = [c for c in cands if float(np.linalg.norm(c[2][0] - end)) < 3.0]
        if not cands:
            break
        if prefer is not None:
            pick = prefer(cands, end, tdir)
        else:
            def key(c):
                w = c[2]
                h0 = math.atan2(tdir[1], tdir[0])
                t1 = w[-1] - w[max(-4, -len(w))]
                turn = abs(angdiff(math.atan2(t1[1], t1[0]), h0))
                return (round(turn, 1), float(np.linalg.norm(w[0] - end)))
            pick = min(cands, key=key)
        kind, item, w, node = pick
        segs.append(PathSeg(kind, item, w))
        total += float(np.sum(np.linalg.norm(np.diff(w, axis=0), axis=1)))
        prev_item = item
    path = _join([s.pts for s in segs])      # lanegraph road lanes already meet the prefab lane ends
    return (path, node) if with_end else path


def lane_back(md: MapData, x: float, z: float, heading: float, dist: float, lane_shift: int = 0) -> np.ndarray:
    """The lane polyline that leads to (x, z) (travel direction), at least `dist` m long when the
    map allows: the lane under the point cut there, preceded item by item by the lane / branch
    whose end is within 3 m of the current start (mapdata._snap_roads joint tolerance; the
    straightest one first)."""
    li = LaneIndex(md)
    hit = li.locate(x, z, heading)
    if hit is None:
        raise ValueError(f"no lane at ({x:.1f}, {z:.1f})")
    q = np.array([x, z])
    if hit.kind == "road":
        road = md.roads[hit.item]
        lanes = _road_lanes(md, road, hit.forward, 1.0)
        w = lanes[int(np.clip(hit.lane + lane_shift, 0, len(lanes) - 1))]
        node = road.a if hit.forward else road.b
    else:
        pf = md.prefabs[hit.item]
        _, br, line = next(e for e in li._prefab(hit.item) if e[0] == hit.lane)
        w = line.p
        node = md.prefab_node_uid(pf, br.start)
    j = int(np.argmin(np.linalg.norm(w - q, axis=1)))
    parts = [w[:j + 1]]
    total = float(np.sum(np.linalg.norm(np.diff(parts[0], axis=0), axis=1)))
    cur = hit.item
    for _ in range(200):
        if total >= dist:
            break
        start = parts[0][0]
        tdir = parts[0][min(1, len(parts[0]) - 1)] - start
        n = md.nodes.get(node)
        if n is None:
            break
        prev = n.bwd if n.fwd == cur else n.fwd
        if prev in (0, cur):
            break
        cands = []
        if prev in md.roads:
            road = md.roads[prev]
            fw = road.b == node
            for w2 in _road_lanes(md, road, fw, 1.0):
                cands.append((prev, w2, road.a if fw else road.b))
        elif prev in md.prefabs and md.prefabs[prev].token in md.descs:
            pf = md.prefabs[prev]
            i1 = md.prefab_node_index(pf, node)
            for br, w2 in md.prefab_branches(pf):
                if br.end == i1 and len(w2) >= 2:
                    cands.append((prev, w2, md.prefab_node_uid(pf, br.start)))
        cands = [c for c in cands if float(np.linalg.norm(c[1][-1] - start)) < 3.0]
        if not cands:
            break

        def key(c):
            w2 = c[1]
            t1 = w2[-1] - w2[max(0, len(w2) - 4)]
            return (round(abs(angdiff(math.atan2(t1[1], t1[0]), math.atan2(tdir[1], tdir[0]))), 1),
                    float(np.linalg.norm(w2[-1] - start)))
        item, w2, node = min(cands, key=key)
        parts.insert(0, w2)
        total += float(np.sum(np.linalg.norm(np.diff(w2, axis=0), axis=1)))
        cur = item
    return _join(parts)


def through_path(md: MapData, x: float, z: float, heading: float, back: float, ahead: float,
                 lane_shift: int = 0) -> tuple[np.ndarray, float]:
    """Lane polyline from `back` m before (x, z) to `ahead` m after it; returns (path, s of the point)."""
    b = lane_back(md, x, z, heading, back, lane_shift)
    f = lane_path(md, x, z, heading, ahead, lane_shift)
    s_pt = float(np.sum(np.linalg.norm(np.diff(b, axis=0), axis=1)))
    return _join([b, f]), s_pt
