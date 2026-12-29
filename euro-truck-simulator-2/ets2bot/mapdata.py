"""Road network from parsed game map data (truckermudgeon/maps parser output, see docs/MAPDATA.md).

Coordinates: map (x, y) == game world (x, z); node `z` is the game height. Node `rotation` r is the
travel direction angle in that plane: direction = (cos r, sin r). (Game heading fraction h maps to
direction (-sin 2πh, -cos 2πh).)

What this module provides:
  * MapData.load(dir)             - loads + caches nodes / roads / prefabs / looks / prefab descriptions
  * road lane geometry            - cubic Hermite centre line (tangent length = chord) + lane offsets
  * prefab lane geometry          - navCurve chains from an entry node to an exit node
  * a directed graph over (node, direction) states and A* routing
  * route -> lane-level world path with lane selection / lane-change blending
"""
from __future__ import annotations

import heapq
import json
import math
import os
import pickle
from dataclasses import dataclass, field

import numpy as np

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "map")
BLOCKED_FILE = os.path.join(os.path.dirname(DATA_DIR), "blocked_edges.json")
LANE_W = 4.5          # default lane width (m)
CACHE_VERSION = 3


def _uid(v) -> int:
    if isinstance(v, int):
        return v
    if isinstance(v, str):
        return int(v, 16)
    raise TypeError(v)


# ------------------------------------------------------------------ geometry helpers
def hermite(p0, r0: float, p1, r1: float, step: float = 2.0, n: int | None = None) -> np.ndarray:
    """Cubic Hermite between two oriented points, tangent length = chord (SCS convention)."""
    p0 = np.asarray(p0, float)
    p1 = np.asarray(p1, float)
    d = float(np.linalg.norm(p1 - p0))
    if n is None:
        n = max(2, int(math.ceil(d / step)) + 1)
    t = np.linspace(0.0, 1.0, n)[:, None]
    m0 = np.array([math.cos(r0), math.sin(r0)]) * d
    m1 = np.array([math.cos(r1), math.sin(r1)]) * d
    t2, t3 = t * t, t * t * t
    return ((2 * t3 - 3 * t2 + 1) * p0 + (t3 - 2 * t2 + t) * m0 + (-2 * t3 + 3 * t2) * p1 + (t3 - t2) * m1)


def tangents(pts: np.ndarray) -> np.ndarray:
    d = np.gradient(pts, axis=0)
    n = np.linalg.norm(d, axis=1, keepdims=True)
    return d / np.maximum(n, 1e-9)


def offset_right(pts: np.ndarray, off) -> np.ndarray:
    """Offset a polyline to the right of its travel direction (right of (dx,dz) is (-dz, dx))."""
    t = tangents(pts)
    right = np.stack([-t[:, 1], t[:, 0]], axis=1)
    off = np.asarray(off, float)
    if off.ndim == 0:
        off = np.full(len(pts), float(off))
    return pts + right * off[:, None]


def polylen(pts: np.ndarray) -> float:
    return float(np.sum(np.linalg.norm(np.diff(pts, axis=0), axis=1))) if len(pts) > 1 else 0.0


def rot(p, theta: float, o=(0.0, 0.0)):
    c, s = math.cos(theta), math.sin(theta)
    px, py = p[0] - o[0], p[1] - o[1]
    return (c * px - s * py + o[0], s * px + c * py + o[1])


def heading_to_angle(h: float) -> float:
    """Game heading fraction -> map direction angle r."""
    a = h * 2 * math.pi
    return math.atan2(-math.cos(a), -math.sin(a))


def angdiff(a: float, b: float) -> float:
    return (a - b + math.pi) % (2 * math.pi) - math.pi


# ------------------------------------------------------------------ data classes
@dataclass(slots=True)
class Node:
    uid: int
    x: float
    y: float      # game z
    h: float      # game y (height)
    r: float      # direction angle
    fwd: int      # forward item uid
    bwd: int      # backward item uid


@dataclass(slots=True)
class Road:
    uid: int
    look: str
    a: int        # start node
    b: int        # end node
    length: float
    divided: bool
    hidden: bool


@dataclass(slots=True)
class Prefab:
    uid: int
    token: str
    nodes: list[int]
    origin: int
    hidden: bool


@dataclass(slots=True)
class Look:
    left: list[str]
    right: list[str]
    offset: float
    lane_offset: float


@dataclass
class Branch:
    """One drivable lane path through a prefab, in prefab space."""
    start: int            # prefab-desc node index
    end: int
    lane: int             # order of the input lane at `start` (0 = closest to divider)
    pts: np.ndarray       # (N, 2) prefab-space points
    semaphores: list[int] = field(default_factory=list)


@dataclass
class PrefabDesc:
    nodes: list[tuple[float, float, float]]   # (x, y, rotation) per node
    branches: list[Branch]


@dataclass(slots=True)
class CompanyItem:
    uid: int
    token: str
    city: str
    prefab: int
    node: int


# ------------------------------------------------------------------ loading
def _read(dirpath: str, name: str):
    with open(os.path.join(dirpath, f"europe-{name}.json"), "r", encoding="utf-8") as f:
        return json.load(f)


def _prefab_branches(desc: dict) -> list[Branch]:
    curves = desc["navCurves"]
    end_of = {}
    for ni, nd in enumerate(desc["nodes"]):
        for ci in nd["outputLanes"]:
            end_of[ci] = ni
    out: list[Branch] = []
    for ni, nd in enumerate(desc["nodes"]):
        for order, ci0 in enumerate(nd["inputLanes"]):
            # DFS over curve chains (per-path visited set: roundabout loops terminate)
            stack = [(ci0, [ci0])]
            while stack:
                ci, chain = stack.pop()
                if ci in end_of:
                    pts = []
                    sems = []
                    for c in chain:
                        cv = curves[c]
                        seg = hermite((cv["start"]["x"], cv["start"]["y"]), cv["start"]["rotation"],
                                      (cv["end"]["x"], cv["end"]["y"]), cv["end"]["rotation"], step=1.5)
                        pts.append(seg if not pts else seg[1:])
                        if cv.get("semaphoreId") is not None:
                            sems.append(cv["semaphoreId"])
                    out.append(Branch(ni, end_of[ci], order, np.concatenate(pts), sems))
                    continue
                for nx in curves[ci]["nextLines"]:
                    if nx not in chain and len(chain) < 64:
                        stack.append((nx, chain + [nx]))
    return out


class MapData:
    def __init__(self) -> None:
        self.nodes: dict[int, Node] = {}
        self.roads: dict[int, Road] = {}
        self.prefabs: dict[int, Prefab] = {}
        self.looks: dict[str, Look] = {}
        self.descs: dict[str, PrefabDesc] = {}
        self.companies: list[CompanyItem] = []
        self.cities: dict[str, dict] = {}
        self._grid: dict[tuple[int, int], list[int]] | None = None
        self._adj: dict[tuple[int, int], list[tuple[int, int, int, float]]] | None = None
        self._branch_cache: dict[int, list] = {}

    # ---- load
    @classmethod
    def load(cls, dirpath: str = DATA_DIR, use_cache: bool = True) -> "MapData":
        cache = os.path.join(dirpath, "ets2bot-cache.pkl")
        if use_cache and os.path.exists(cache):
            with open(cache, "rb") as f:
                ver, md = pickle.load(f)
            if ver == CACHE_VERSION:
                return md
        md = cls()
        for n in _read(dirpath, "nodes"):
            u = _uid(n["uid"])
            md.nodes[u] = Node(u, n["x"], n["y"], n["z"], n["rotation"], _uid(n["forwardItemUid"]),
                               _uid(n["backwardItemUid"]))
        for r in _read(dirpath, "roads"):
            u = _uid(r["uid"])
            md.roads[u] = Road(u, r["roadLookToken"], _uid(r["startNodeUid"]), _uid(r["endNodeUid"]), r["length"],
                               bool(r.get("maybeDivided")), bool(r.get("hidden")))
        for p in _read(dirpath, "prefabs"):
            u = _uid(p["uid"])
            md.prefabs[u] = Prefab(u, p["token"], [_uid(x) for x in p["nodeUids"]], p["originNodeIndex"],
                                   bool(p.get("hidden")))
        for lk in _read(dirpath, "roadLooks"):
            md.looks[lk["token"]] = Look(list(lk["lanesLeft"]), list(lk["lanesRight"]), float(lk.get("offset") or 0.0),
                                         float(lk.get("laneOffset") or 0.0))
        for d in _read(dirpath, "prefabDescriptions"):
            md.descs[d["token"]] = PrefabDesc([(nd["x"], nd["y"], nd["rotation"]) for nd in d["nodes"]],
                                              _prefab_branches(d))
        for c in _read(dirpath, "companies"):
            md.companies.append(CompanyItem(_uid(c["uid"]), c["token"], c["cityToken"], _uid(c["prefabUid"]),
                                            _uid(c["nodeUid"])))
        for c in _read(dirpath, "cities"):
            md.cities[c["token"]] = {"name": c["name"], "x": c["x"], "y": c["y"]}
        if use_cache:
            with open(cache, "wb") as f:
                pickle.dump((CACHE_VERSION, md), f, protocol=pickle.HIGHEST_PROTOCOL)
        return md

    def blocked(self) -> set:
        """Route edges (item, to_node) learned to be impassable (closed roads with an invisible
        wall, ...); to_node 0 = the whole item. Persisted in data/blocked_edges.json."""
        b = getattr(self, "_blocked", None)
        if b is None:
            b = set()
            try:
                with open(BLOCKED_FILE, encoding="utf-8") as f:
                    b = {(int(i, 16), int(n, 16)) for i, n in json.load(f)}
            except (OSError, ValueError):
                pass
            self._blocked = b
        return b

    def is_blocked(self, item: int, to_node: int) -> bool:
        b = self.blocked()
        return (item, to_node) in b or (item, 0) in b

    def block_edge(self, item: int, to_node: int) -> None:
        b = self.blocked()
        b.add((item, to_node))
        with open(BLOCKED_FILE, "w", encoding="utf-8") as f:
            json.dump(sorted([f"{i:x}", f"{n:x}"] for i, n in b), f, indent=1)
        self._adj = None
        if hasattr(self, "_linked"):
            del self._linked

    def __getstate__(self):
        d = dict(self.__dict__)
        d["_grid"] = None
        d["_adj"] = None
        d["_blocked"] = None
        d.pop("_linked", None)
        d["_branch_cache"] = {}
        return d

    # ---- spatial index over items (roads + prefabs), 128 m cells keyed by node positions
    CELL = 128.0

    def _cell(self, x: float, y: float) -> tuple[int, int]:
        return int(math.floor(x / self.CELL)), int(math.floor(y / self.CELL))

    def grid(self) -> dict[tuple[int, int], list[int]]:
        if self._grid is None:
            g: dict[tuple[int, int], set[int]] = {}

            def add(uid: int, pts) -> None:
                for x, y in pts:
                    g.setdefault(self._cell(x, y), set()).add(uid)

            for r in self.roads.values():
                a, b = self.nodes.get(r.a), self.nodes.get(r.b)
                if a and b:
                    pts = hermite((a.x, a.y), a.r, (b.x, b.y), b.r, step=self.CELL / 2)
                    add(r.uid, pts)
            for p in self.prefabs.values():
                ns = [self.nodes[n] for n in p.nodes if n in self.nodes]
                if ns:
                    xs = [n.x for n in ns]
                    ys = [n.y for n in ns]
                    # cover the prefab's node bbox
                    for cx in range(self._cell(min(xs), 0)[0] - 1, self._cell(max(xs), 0)[0] + 2):
                        for cy in range(self._cell(0, min(ys))[1] - 1, self._cell(0, max(ys))[1] + 2):
                            g.setdefault((cx, cy), set()).add(p.uid)
            self._grid = {k: list(v) for k, v in g.items()}
        return self._grid

    def items_near(self, x: float, y: float, radius: float = 64.0) -> list[int]:
        g = self.grid()
        c0 = self._cell(x - radius, y - radius)
        c1 = self._cell(x + radius, y + radius)
        out: set[int] = set()
        for cx in range(c0[0], c1[0] + 1):
            for cy in range(c0[1], c1[1] + 1):
                out.update(g.get((cx, cy), ()))
        return list(out)

    # ---- lane geometry
    def lane_counts(self, road: Road, forward: bool) -> int:
        lk = self.looks.get(road.look)
        if not lk:
            return 1
        return len(lk.right if forward else lk.left)

    def road_center(self, road: Road, step: float = 2.0) -> np.ndarray:
        a, b = self.nodes[road.a], self.nodes[road.b]
        return hermite((a.x, a.y), a.r, (b.x, b.y), b.r, step=step)

    def lane_offset(self, road: Road, forward: bool, lane: int) -> float:
        """Right offset of lane centre from the road centre line, for travel direction `forward`
        (a->b). lane 0 = innermost (closest to the divider)."""
        lk = self.looks.get(road.look)
        if lk is None:
            return LANE_W / 2
        nl = len(lk.right) if forward else len(lk.left)
        no = len(lk.left) if forward else len(lk.right)
        base = (lk.lane_offset if (road.divided and lk.lane_offset) else lk.offset) / 2.0
        if no == 0 and nl > 0:
            # one-way road: the centre line lies on a lane boundary - ceil(nl/2) lanes left of it.
            # Even counts are symmetric; 1 / 3 lanes sit half a lane left. (Checked against the
            # prefab lane ends of ~3000 one-way roads: the old "centred" rule was 2.25 m off for
            # odd counts - a sideways jump at every prefab, and fake hairpins in the speed profile.)
            return (lane - (nl + 1) // 2 + 0.5) * LANE_W
        return base + (lane + 0.5) * LANE_W

    def road_lane(self, road: Road, forward: bool, lane: int, step: float = 2.0) -> np.ndarray:
        c = self.road_center(road, step)
        if not forward:
            c = c[::-1]
        return offset_right(c, self.lane_offset(road, forward, lane))

    def prefab_xform(self, pf: Prefab):
        desc = self.descs[pf.token]
        ox, oy, orot = desc.nodes[pf.origin]
        on = self.nodes[pf.nodes[0]]
        theta = on.r - orot
        start = (on.x - ox, on.y - oy)

        def f(pts: np.ndarray) -> np.ndarray:
            c, s = math.cos(theta), math.sin(theta)
            px = pts[:, 0] + start[0] - on.x
            py = pts[:, 1] + start[1] - on.y
            return np.stack([c * px - s * py + on.x, s * px + c * py + on.y], axis=1)
        return f

    def prefab_node_index(self, pf: Prefab, node_uid: int) -> int:
        """Index into the prefab description's node list for a map node uid."""
        n = len(pf.nodes)
        # map nodeUids are rotated so that nodeUids[0] corresponds to desc node `origin`
        for i, u in enumerate(pf.nodes):
            if u == node_uid:
                return (i + pf.origin) % n
        return -1

    def prefab_node_uid(self, pf: Prefab, desc_index: int) -> int:
        n = len(pf.nodes)
        return pf.nodes[(desc_index - pf.origin) % n]

    def prefab_branches(self, pf: Prefab) -> list[tuple[Branch, np.ndarray]]:
        """Branches of a placed prefab with world-space points (cached)."""
        got = self._branch_cache.get(pf.uid)
        if got is None:
            desc = self.descs.get(pf.token)
            if desc is None:
                got = []
            else:
                f = self.prefab_xform(pf)
                got = [(b, f(b.pts)) for b in desc.branches]
            self._branch_cache[pf.uid] = got
        return got

    # ---- graph over (node uid, dir) where dir 1 = travelling along node rotation, 0 = against
    def item_of(self, node: Node, d: int) -> int:
        return node.fwd if d == 1 else node.bwd

    def _exit_dir(self, node: Node, item_uid: int) -> int:
        """Direction state after leaving `item_uid` through `node`."""
        return 1 if node.bwd == item_uid else 0

    def adjacency(self) -> dict:
        if self._adj is not None:
            return self._adj
        adj: dict[tuple[int, int], list[tuple[int, int, int, float]]] = {}
        for r in self.roads.values():
            a, b = self.nodes.get(r.a), self.nodes.get(r.b)
            if not a or not b:
                continue
            lk = self.looks.get(r.look)
            cost = r.length * self._road_cost_factor(lk)
            if (lk is None or lk.right) and not self.is_blocked(r.uid, b.uid):
                # a -> b; entering at a in the direction that leads into the road
                da = 1 if a.fwd == r.uid else 0
                adj.setdefault((a.uid, da), []).append((b.uid, self._exit_dir(b, r.uid), r.uid, cost))
            if (lk is None or lk.left) and not self.is_blocked(r.uid, a.uid):
                db = 1 if b.fwd == r.uid else 0
                adj.setdefault((b.uid, db), []).append((a.uid, self._exit_dir(a, r.uid), r.uid, cost))
        for pf in self.prefabs.values():
            desc = self.descs.get(pf.token)
            if desc is None:
                continue
            seen = set()
            for br in desc.branches:
                key = (br.start, br.end)
                if key in seen or br.start == br.end:
                    continue
                seen.add(key)
                try:
                    nu = self.prefab_node_uid(pf, br.start)
                    nv = self.prefab_node_uid(pf, br.end)
                except (IndexError, ZeroDivisionError):
                    continue
                a, b = self.nodes.get(nu), self.nodes.get(nv)
                if not a or not b or self.is_blocked(pf.uid, nv):
                    continue
                da = 1 if a.fwd == pf.uid else 0
                cost = polylen(br.pts) * 1.15 + 15.0  # junction penalty
                adj.setdefault((a.uid, da), []).append((b.uid, self._exit_dir(b, pf.uid), pf.uid, cost))
        self._adj = adj
        return adj

    @staticmethod
    def _road_cost_factor(lk: Look | None) -> float:
        if lk is None:
            return 1.3
        lanes = " ".join(lk.left + lk.right)
        if "freeway" in lanes or "motorway" in lanes:
            return 0.8
        if "expressway" in lanes or "divided" in lanes:
            return 0.95
        if "local" in lanes or "slow" in lanes:
            return 1.4
        return 1.1

    def route(self, starts: list[tuple[int, int, float]], goal_nodes: set[int], max_iter: int = 3_000_000):
        """A* from start states [(node, dir, initial_cost)] to any node in goal_nodes.
        Returns list of (node_uid, dir, item_uid_used_to_reach) or None."""
        adj = self.adjacency()
        goals = [self.nodes[g] for g in goal_nodes if g in self.nodes]
        if not goals:
            return None

        def hfun(u: int) -> float:
            n = self.nodes[u]
            return min(math.hypot(n.x - g.x, n.y - g.y) for g in goals) * 1.1  # weighted A*

        pq = []
        best: dict[tuple[int, int], float] = {}
        prev: dict[tuple[int, int], tuple[tuple[int, int], int] | None] = {}
        for n, d, c in starts:
            s = (n, d)
            best[s] = c
            prev[s] = None
            heapq.heappush(pq, (c + hfun(n), c, s))
        it = 0
        while pq and it < max_iter:
            it += 1
            _, c, s = heapq.heappop(pq)
            if c > best.get(s, math.inf):
                continue
            if s[0] in goal_nodes:
                out = []
                cur = s
                while cur is not None:
                    p = prev[cur]
                    out.append((cur[0], cur[1], p[1] if p else 0))
                    cur = p[0] if p else None
                return out[::-1]
            for v, dv, item, w in adj.get(s, ()):
                nc = c + w
                t = (v, dv)
                if nc < best.get(t, math.inf):
                    best[t] = nc
                    prev[t] = (s, item)
                    heapq.heappush(pq, (nc + hfun(v), nc, t))
        return None

    # ---- companies
    def company_nodes(self, company: str, city: str) -> list[CompanyItem]:
        return [c for c in self.companies if c.token == company and c.city == city]


# ------------------------------------------------------------------ route -> lane-level path
@dataclass
class PathSeg:
    kind: str            # "road" | "prefab"
    item: int
    pts: np.ndarray
    semaphores: list[int] = field(default_factory=list)


def _road_lanes(md: MapData, road: Road, forward: bool, step: float = 2.0) -> list[np.ndarray]:
    n = max(1, md.lane_counts(road, forward))
    c = md.road_center(road, step)
    if not forward:
        c = c[::-1]
    return [offset_right(c, md.lane_offset(road, forward, k)) for k in range(n)]


def _choose_branch(md: MapData, pf: Prefab, n_in: int, n_out: int, near: np.ndarray | None, next_hint=None):
    i0 = md.prefab_node_index(pf, n_in)
    i1 = md.prefab_node_index(pf, n_out)
    cands = [(b, w) for b, w in md.prefab_branches(pf) if b.start == i0 and b.end == i1]
    if not cands:
        return None
    if near is not None:
        cands.sort(key=lambda bw: float(np.linalg.norm(bw[1][0] - near)))
    elif next_hint is not None:
        cands.sort(key=lambda bw: float(np.linalg.norm(bw[1][-1] - next_hint)))
    else:
        cands.sort(key=lambda bw: -bw[0].lane)  # outermost (rightmost) by default
    return cands[0]


def build_path(md: MapData, steps: list[tuple[int, int, int]], start_pts: np.ndarray | None = None,
               step: float = 2.0) -> tuple[np.ndarray, list[PathSeg]]:
    """Turn a routed node sequence into a continuous lane-level polyline.

    Lane choice: each prefab picks the branch whose exit is closest to the lane needed by the next
    prefab; roads blend laterally from the lane matching the previous segment's end to the lane that
    feeds the next prefab's chosen branch (lane change spread over the road)."""
    items = []
    for i in range(1, len(steps)):
        items.append((steps[i - 1][0], steps[i][0], steps[i][2]))
    # first pass: choose prefab branches backwards (so each branch knows where the next wants us)
    chosen: dict[int, tuple] = {}
    hint = None
    for k in range(len(items) - 1, -1, -1):
        a, b, it = items[k]
        if it in md.prefabs:
            got = _choose_branch(md, md.prefabs[it], a, b, None, hint)
            if got is not None:
                chosen[k] = got
                hint = got[1][0]
        elif it in md.roads:
            pass
    segs: list[PathSeg] = []
    prev_end = start_pts[-1] if start_pts is not None and len(start_pts) else None
    for k, (a, b, it) in enumerate(items):
        if it in md.roads:
            road = md.roads[it]
            fwd = road.a == a
            lanes = _road_lanes(md, road, fwd, step)
            # target lane: the one nearest to the next prefab branch start
            nxt = None
            for j in range(k + 1, min(k + 3, len(items))):
                if j in chosen:
                    nxt = chosen[j][1][0]
                    break
            l_end = int(np.argmin([np.linalg.norm(l[-1] - nxt) for l in lanes])) if nxt is not None else len(lanes) - 1
            l_beg = int(np.argmin([np.linalg.norm(l[0] - prev_end) for l in lanes])) if prev_end is not None else l_end
            if l_beg == l_end or len(lanes[0]) < 3:
                pts = lanes[l_end]
            else:
                # blend over the middle of the road (or the whole road if short)
                n = len(lanes[0])
                w = np.clip((np.arange(n) / (n - 1) - 0.2) / 0.5, 0.0, 1.0)
                w = 3 * w ** 2 - 2 * w ** 3
                pts = lanes[l_beg] * (1 - w)[:, None] + lanes[l_end] * w[:, None]
            segs.append(PathSeg("road", it, pts))
        elif it in md.prefabs:
            got = chosen.get(k)
            if got is None:
                got = _choose_branch(md, md.prefabs[it], a, b, prev_end)
            if got is None:
                na, nb = md.nodes[a], md.nodes[b]
                pts = hermite((na.x, na.y), na.r if steps[k][1] == 1 else na.r + math.pi,
                              (nb.x, nb.y), nb.r if steps[k + 1][1] == 1 else nb.r + math.pi, step=step)
                segs.append(PathSeg("prefab", it, pts))
            else:
                segs.append(PathSeg("prefab", it, got[1], list(got[0].semaphores)))
        else:
            na, nb = md.nodes[a], md.nodes[b]
            segs.append(PathSeg("other", it, np.array([[na.x, na.y], [nb.x, nb.y]])))
        prev_end = segs[-1].pts[-1]
    _snap_roads(segs)
    parts = [start_pts] if start_pts is not None and len(start_pts) else []
    parts += [s.pts for s in segs]
    path = _join(parts)
    return path, segs


def _snap_roads(segs: list[PathSeg], max_jump: float = 3.0) -> None:
    """Road lanes come from the look's lane offsets, whose meaning varies between looks
    ("no offset" looks carry offset 4.75, "1m offset" ones 1.0 ...); prefab lanes are exact. Shift
    each road segment sideways so it meets the neighbouring prefab lane ends (the shift blends
    linearly along the road; a chain of roads inherits it from the nearest prefab)."""
    n = len(segs)
    d0: list = [None] * n      # shift needed at the road's start / end
    d1: list = [None] * n
    for i, sg in enumerate(segs):
        if sg.kind != "road" or len(sg.pts) < 2:
            continue
        if i > 0 and segs[i - 1].kind == "prefab" and len(segs[i - 1].pts):
            d = segs[i - 1].pts[-1] - sg.pts[0]
            if 0.3 < np.linalg.norm(d) < max_jump:
                d0[i] = d
            elif np.linalg.norm(d) <= 0.3:
                d0[i] = np.zeros(2)
        if i + 1 < n and segs[i + 1].kind == "prefab" and len(segs[i + 1].pts):
            d = segs[i + 1].pts[0] - sg.pts[-1]
            if 0.3 < np.linalg.norm(d) < max_jump:
                d1[i] = d
            elif np.linalg.norm(d) <= 0.3:
                d1[i] = np.zeros(2)
    # road -> road joints: propagate along chains (forward, then backward)
    for _ in range(2):
        for i in range(1, n):
            if segs[i].kind == "road" and segs[i - 1].kind == "road":
                if d0[i] is None and d1[i - 1] is not None:
                    d0[i] = d1[i - 1]
                if d1[i - 1] is None and d0[i] is not None:
                    d1[i - 1] = d0[i]
            if segs[i].kind == "road":
                if d1[i] is None and d0[i] is not None:
                    d1[i] = d0[i]
                if d0[i] is None and d1[i] is not None:
                    d0[i] = d1[i]
        for i in range(n - 2, -1, -1):
            if segs[i].kind == "road" and segs[i + 1].kind == "road":
                if d1[i] is None and d0[i + 1] is not None:
                    d1[i] = d0[i + 1]
            if segs[i].kind == "road" and d0[i] is None and d1[i] is not None:
                d0[i] = d1[i]
    for i, sg in enumerate(segs):
        if sg.kind != "road" or d0[i] is None or d1[i] is None:
            continue
        if not (np.any(d0[i]) or np.any(d1[i])):
            continue
        p = sg.pts
        s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(p, axis=0), axis=1))])
        w = (s / max(s[-1], 1e-6))[:, None]
        sg.pts = p + (1.0 - w) * d0[i] + w * d1[i]


def _join(parts: list[np.ndarray]) -> np.ndarray:
    out: list[np.ndarray] = []
    for p in parts:
        if not len(p):
            continue
        if out:
            last = out[-1][-1]
            # drop leading points that are (nearly) duplicates or step backwards
            k = 0
            while k < len(p) - 1 and np.linalg.norm(p[k] - last) < 0.5:
                k += 1
            p = p[k:]
        out.append(p)
    return np.concatenate(out) if out else np.zeros((0, 2))


# ------------------------------------------------------------------ map matching
@dataclass
class Match:
    kind: str
    item: int
    dist: float
    pts: np.ndarray        # remaining geometry ahead of the truck (world)
    exit_node: int
    exit_dir: int


def match_pose(md: MapData, x: float, y: float, heading_frac: float, radius: float = 40.0,
               max_angle: float = math.radians(50)) -> list[Match]:
    """Candidate lane geometries near the truck that point roughly along its heading.
    Each candidate carries the remaining lane points and the node/dir to continue routing from."""
    ang = heading_to_angle(heading_frac)
    p = np.array([x, y])
    out: list[Match] = []
    for uid in md.items_near(x, y, radius):
        cands = []
        if uid in md.roads:
            road = md.roads[uid]
            for fwd in (True, False):
                if md.lane_counts(road, fwd) == 0:
                    continue
                exit_uid = road.b if fwd else road.a
                en = md.nodes[exit_uid]
                for lane in _road_lanes(md, road, fwd):
                    cands.append(("road", lane, exit_uid, md._exit_dir(en, uid)))
        elif uid in md.prefabs:
            pf = md.prefabs[uid]
            for br, w in md.prefab_branches(pf):
                try:
                    eu = md.prefab_node_uid(pf, br.end)
                except ZeroDivisionError:
                    continue
                en = md.nodes.get(eu)
                if en is None:
                    continue
                cands.append(("prefab", w, eu, md._exit_dir(en, uid)))
        for kind, pts, eu, ed in cands:
            if len(pts) < 2:
                continue
            d = np.linalg.norm(pts - p, axis=1)
            i = int(np.argmin(d))
            if d[i] > radius:
                continue
            j = min(i + 1, len(pts) - 1)
            i0 = max(j - 1, 0)
            seg = pts[j] - pts[i0]
            if np.linalg.norm(seg) < 1e-6:
                continue
            a = math.atan2(seg[1], seg[0])
            if abs(angdiff(a, ang)) > max_angle:
                continue
            out.append(Match(kind, uid, float(d[i]), pts[i:], eu, ed))
    out.sort(key=lambda m: m.dist)
    return out
