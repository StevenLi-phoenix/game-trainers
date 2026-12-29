"""Node route with time cost (docs/architecture.md §2.4.1, §3.4; package P2).

Graph: the `MapData.adjacency()` topology (states (node uid, dir), edges (next node, next dir, item));
its distance costs (cost factors 0.8-1.4, junction +15 / x1.15, heuristic x1.1: rejected in §4.3) are
not used. Edge cost = time (s):
  * road edge: L / min(v_allow, v_curve), L = max(map length, node chord) (the chord bound keeps the
    A* heuristic admissible; map lengths are up to 0.6 m below the chord), v_allow = the item's limit by
    the §2.4.3 source order (`SpeedLimits.road_limit`: record > map data > prior, the length-weighted
    harmonic mean over the item, capped at v_truck_max), v_curve = `v_curve(R_min, bands)` (rd27: the
    largest v with u^2 <= a_y,valid(u) R_min at every u in [0, v], a_y,valid per identified speed band)
    with R_min the exact minimum radius of the best lane of that travel direction among the lane graph's
    lanes (`LaneGraph.truck_lanes`: folded lanes excluded; centre-line curvature extrema, reference
    offsets); the lane DP uses the same function, so routing times stay its lower bound;
  * prefab edge: min over the truck-usable branches a -> b of
    L_br / min(v_allow(branch), v_curve(branch)) + Webster uniform delay r^2 / (2 C) of its signal;
    L_br = max(branch length, node chord).
  * Edges a truck cannot use are dropped (D): roads whose travel-direction lanes are all rail tokens
    (private-area no_vehicles lanes are roads: `lanegraph._TRUCK_TOKEN_PREFIX`); prefab edges whose every
    branch carries a forbidding trafficRule (`lanegraph.TRUCK_FORBIDDEN_RULES`).
A* heuristic: straight-line distance to the nearest goal node / v_truck_max (admissible and consistent:
every edge time >= its node chord / v_truck_max). No weighting.

Lower-bound weights (`bound=True`, §2.4.4 "Computed only where it decides", rd21): each edge weight is at
most the lane DP's time over that edge in any of its lanes or branches (`TimeGraph.bound_weight`): the DP's
route length of the item (`lanegraph.item_length`) at the highest speed cap the DP may take on it (road: the
routing cap; prefab: the fastest truck branch a -> b), no signal delay, no finite transition_extra (inf kept).
The DP's prefab length (the shortest branch) is below the node chord on many prefab edges, so the heuristic is
scaled by kappa = min over the edges of min(1, DP length / chord) (`_StaticGraph.bound_kappa`, derived from the
map), which keeps it consistent on these weights.

Private areas (§2.4.1 "Private areas", rd26): a road whose road lanes (both directions) are all private-area
lanes (traffic_lane.no_vehicles: traffic_rule.private_area, D) is private; so is a prefab whose every
neighbour item is private (reached only through them). Private items joined at nodes form one component
(`private_areas`: a port or business park behind one access road is one component with its yards). In every
query from starts X to goal nodes G an edge on a private item is usable only if its component touches a
start node or a goal node (`PrivateAreas.allowed`): private lanes at a leg's own two ends, never in transit.
`route_time`, `route_time_cost` and `game_route` apply it; searches of their own over the time graph use
`static_graph(md).ecomp` and `PrivateAreas.allowed` (lanedp reverse searches, tripplan's CSR).

Provenance (U1, §4): v_truck_max = `contracts.LegalLimits.v_truck_max` (§4.1 "truck max speed", L);
a_y,valid = the identified band table (`ay_bands`: ident's kinematic.json, §4.1, I, E3), or one value
at every speed when the caller passes a number; limits = `SpeedLimits` (§4.1 "limit ahead",
M/D); r and C = prefab semaphore `intervals` (§4.2 "route edge time", D/R).
OPEN FACT OF3: the phase order of `intervals` (which entries are red) is not known, so the red time r
cannot be read from the data yet. `SEMAPHORE_RED_SLOTS` is None until OF3 is settled; while it is
None the signal delay term is 0, its lower bound (route times are then optimistic at signals).
"""
from __future__ import annotations

import heapq
import math
import re
import unicodedata
from dataclasses import dataclass
from typing import Callable, Iterable

import numpy as np

from .contracts import LaneRef, LegalLimits, TrafficLike
from .lanegraph import (_TRUCK_TOKEN_PREFIX, game_names, hermite_curvature_extrema, item_length, lane_graph,
                        lane_rmin)
from .mapdata import CompanyItem

V_TRUCK_MAX = LegalLimits().v_truck_max          # §4.1 "truck max speed" (L)
SEMAPHORE_RED_SLOTS: tuple[int, ...] | None = None   # OF3: indices of `intervals` that are red (open)
PRIVATE_LANE_TOKEN = "traffic_lane.no_vehicles"      # D: def/world/traffic_lane.sii, traffic_rule.private_area


def webster_delay(intervals, red_slots: tuple[int, ...] | None = SEMAPHORE_RED_SLOTS) -> float:
    """Webster's uniform delay for random arrivals at a fixed-time signal, d = r^2 / (2 C)
    (Webster 1958, low-flow limit of C(1 - g/C)^2 / (2 (1 - x g/C))). C = sum(intervals), r = sum of the
    red slots. Unknown phase order (OF3) -> 0 (lower bound)."""
    iv = [float(x) for x in intervals or ()]
    C = sum(iv)
    if red_slots is None or C <= 0:
        return 0.0
    r = sum(iv[i] for i in red_slots if 0 <= i < len(iv))
    return r * r / (2.0 * C)


# ------------------------------------------------------------------ geometry cache (per MapData)
_RMIN: dict[int, dict[tuple[int, bool], float]] = {}


def road_rmin(md) -> dict[tuple[int, bool], float]:
    """(road uid, forward) -> exact minimum radius of the best lane of that direction (m)."""
    got = _RMIN.get(id(md))
    if got is not None:
        return got
    lg = lane_graph(md)
    roads = [r for r in md.roads.values() if r.a in md.nodes and r.b in md.nodes]
    if not roads:
        _RMIN[id(md)] = {}
        return _RMIN[id(md)]
    p0 = np.array([[md.nodes[r.a].x, md.nodes[r.a].y] for r in roads])
    p1 = np.array([[md.nodes[r.b].x, md.nodes[r.b].y] for r in roads])
    r0 = np.array([md.nodes[r.a].r for r in roads])
    r1 = np.array([md.nodes[r.b].r for r in roads])
    _, kap = hermite_curvature_extrema(p0, r0, p1, r1, *lg.road_tangents(roads))   # (K, C) signed, forward
    out: dict[tuple[int, bool], float] = {}
    for fw in (True, False):
        k = kap if fw else -kap                                    # reversed travel flips the sign
        nl = np.array([md.lane_counts(r, fw) for r in roads])
        usable = [set(lg.truck_lanes(r.uid, fw)) for r in roads]                 # the lane graph's lanes
        best = np.zeros(len(roads))
        for lane in range(int(nl.max(initial=0))):
            idx = np.array([i for i in np.nonzero(nl > lane)[0] if lane in usable[i]], int)
            if not len(idx):
                continue
            off = np.array([lg.centre_offset(roads[i], fw, lane) for i in idx])   # reference centres
            # lane_rmin with a per-curve offset: R = 1/|kappa| - o * sign(kappa)
            kk = k[:, idx]
            with np.errstate(divide="ignore", invalid="ignore"):
                R = np.where(np.abs(kk) > 0, 1.0 / np.abs(kk), np.inf) - off[None, :] * np.sign(kk)
            R = np.where(np.isnan(kk), np.inf, R)
            best[idx] = np.maximum(best[idx], np.maximum(np.min(R, axis=0), 0.0))
        for i, r in enumerate(roads):
            if usable[i]:
                out[(r.uid, fw)] = float(best[i])
    _RMIN[id(md)] = out
    return out


# ------------------------------------------------------------------ time graph
class _StaticGraph:
    """Per-MapData edge table: topology of MapData.adjacency() plus the limit-independent edge data
    (length bound, minimum radius, signal delay, which item / branches set the speed limit)."""

    def __init__(self, md) -> None:
        self.md = md
        lg = lane_graph(md)
        rmin = road_rmin(md)
        self.adj: dict[tuple[int, int], list[int]] = {}
        self.ev: list[int] = []
        self.edv: list[int] = []
        self.eitem: list[int] = []
        self.road: list[tuple[float, float, bool] | None] = []     # road edge: (L, R_min, forward)
        self.pref: list[list[tuple] | None] = []                    # prefab edge: [(L, R_min, delay, br)]
        self.ecomp: list[int] = []                                  # private component of the edge's item, -1
        pa = private_areas(md)
        pf_cache: dict[tuple[int, int, int], list[tuple] | None] = {}
        for s, edges in md.adjacency().items():
            ids = []
            for v, dv, item, _cost in edges:                        # the old distance cost is ignored
                rec = self._edge(lg, rmin, s[0], v, item, pf_cache)
                if rec is None:
                    continue
                self.ev.append(v)
                self.edv.append(dv)
                self.eitem.append(item)
                self.road.append(rec if item in md.roads else None)
                self.pref.append(rec if item in md.prefabs else None)
                self.ecomp.append(pa.comp.get(item, -1))
                ids.append(len(self.ev) - 1)
            if ids:
                self.adj[s] = ids

    def _edge(self, lg, rmin, a: int, b: int, item: int, pf_cache):
        md = self.md
        na, nb = md.nodes[a], md.nodes[b]
        chord = math.hypot(na.x - nb.x, na.y - nb.y)
        if item in md.roads:
            r = md.roads[item]
            fw = r.a == a
            if not lg.truck_lanes(item, fw):
                return None
            return (max(float(r.length), chord), rmin.get((item, fw), math.inf), fw)
        if item in md.prefabs:
            key = (item, a, b)
            if key not in pf_cache:
                pf = md.prefabs[item]
                d = lg.desc(pf)
                out = []
                for br in lg.branches(pf, md.prefab_node_index(pf, a), md.prefab_node_index(pf, b)):
                    if not lg.truck_ok(br):
                        continue
                    delay = 0.0
                    if br.stop is not None and d is not None and 0 <= br.stop[1] < len(d.sems):
                        delay = webster_delay(d.sems[br.stop[1]]["intervals"])
                    out.append((max(br.length, chord), br.r_min, delay, br))
                pf_cache[key] = out or None
            return pf_cache[key]
        return None

    def bound_kappa(self) -> float:
        """min over the edges a -> b of min(1, L_DP / chord(a, b)), L_DP = `lanegraph.item_length` (the lane
        DP's route length of the item); 1 on roads (L = max(map length, chord)). Every bound weight is
        >= L_DP / v_truck_max >= kappa * chord / v_truck_max, so kappa * (straight-line distance to the goal
        nodes) / v_truck_max is a consistent heuristic for them. Computed once per MapData."""
        k = getattr(self, "_kappa", None)
        if k is None:
            md = self.md
            k = 1.0
            for (a, _d), ids in self.adj.items():
                na = md.nodes[a]
                for e in ids:
                    if self.pref[e] is None:
                        continue
                    b = self.ev[e]
                    nb = md.nodes[b]
                    ch = math.hypot(na.x - nb.x, na.y - nb.y)
                    if ch > 0.0:
                        k = min(k, item_length(md, a, b, self.eitem[e]) / ch)
            self._kappa = k = max(k, 0.0)
        return k


class PrivateAreas:
    """§2.4.1 "Private areas" (rd26) of one MapData: comp[item uid] = component id of every private item;
    node_comps(node) = the components of the private items at that node."""

    def __init__(self, md) -> None:
        lg = lane_graph(md)
        priv: set[int] = set()
        for r in md.roads.values():
            toks = [t for fw in (True, False) for t in lg.lane_tokens(r.uid, fw) if t.startswith(_TRUCK_TOKEN_PREFIX)]
            if toks and all(t.startswith(PRIVATE_LANE_TOKEN) for t in toks):
                priv.add(r.uid)

        def neighbours(uid: int) -> list[int]:
            nodes = (md.roads[uid].a, md.roads[uid].b) if uid in md.roads else tuple(md.prefabs[uid].nodes)
            out = []
            for u in nodes:
                n = md.nodes.get(u)
                if n is None:
                    continue
                for o in (n.fwd, n.bwd):
                    if o and o != uid and (o in md.roads or o in md.prefabs):
                        out.append(o)
            return out
        nb_pf = {uid: neighbours(uid) for uid in md.prefabs}
        changed = True
        while changed:                                   # prefabs reached only through private items
            changed = False
            for uid, nb in nb_pf.items():
                if uid not in priv and nb and all(o in priv for o in nb):
                    priv.add(uid)
                    changed = True
        parent = {u: u for u in priv}

        def find(u: int) -> int:
            while parent[u] != u:
                parent[u] = parent[parent[u]]
                u = parent[u]
            return u
        for u in priv:
            for o in (nb_pf[u] if u in nb_pf else neighbours(u)):
                if o in priv:
                    a, b = find(u), find(o)
                    if a != b:
                        parent[a] = b
        roots: dict[int, int] = {}
        self.comp: dict[int, int] = {u: roots.setdefault(find(u), len(roots)) for u in sorted(priv)}
        self.n_components = len(roots)
        self.md = md

    def node_comps(self, node: int) -> frozenset[int]:
        n = self.md.nodes.get(node)
        if n is None:
            return frozenset()
        return frozenset(self.comp[o] for o in (n.fwd, n.bwd) if o in self.comp)

    def allowed(self, start_nodes: Iterable[int], goal_nodes: Iterable[int]) -> frozenset[int]:
        """The components a query from `start_nodes` to `goal_nodes` may use: those touching one of them."""
        out: set[int] = set()
        for u in list(start_nodes) + list(goal_nodes):
            out |= self.node_comps(u)
        return frozenset(out)


_PRIVATE: dict[int, PrivateAreas] = {}


def private_areas(md) -> PrivateAreas:
    """The PrivateAreas of `md` (built once per MapData instance)."""
    g = _PRIVATE.get(id(md))
    if g is None or g.md is not md:
        g = _PRIVATE[id(md)] = PrivateAreas(md)
    return g


_STATIC: dict[int, _StaticGraph] = {}


def static_graph(md) -> _StaticGraph:
    """Per-MapData static edge table; rebuilt when the learned blocked-edge set changes."""
    nb = len(md.blocked())
    g = _STATIC.get(id(md))
    if g is None or g.md is not md or g.nblocked != nb:
        g = _StaticGraph(md)
        g.nblocked = nb
        _STATIC[id(md)] = g
    return g


AyBands = tuple          # ((lo m/s, hi m/s, a_y,valid m/s^2), ...): `ay_table` output


def ay_table(x) -> AyBands:
    """Normalise an a_y,valid input to a band table ((lo, hi, a_y,valid), ...) (rd27):
      * a band table [(lo, hi, a)]: sorted by lo; it must start at 0 and be contiguous (each lo the previous
        hi) with lo < hi and 0 < a < inf (an identified table is: ident's E3 bands), else ValueError;
      * a number a: ((0, inf, a),), one value at every speed (the call form before rd27);
      * None, inf or an empty table: () (no curve speed bound, OF1)."""
    if x is None:
        return ()
    if isinstance(x, (int, float, np.integer, np.floating)):
        a = float(x)
        return () if a == math.inf else ((0.0, math.inf, a),)
    rows = tuple(sorted((float(lo), float(hi), float(a)) for lo, hi, a in x))
    for k, (lo, hi, a) in enumerate(rows):
        if not (lo < hi and 0.0 < a < math.inf) or lo != (rows[k - 1][1] if k else 0.0):
            raise ValueError(f"a_y,valid bands must start at 0, be contiguous, lo < hi, 0 < a < inf: {rows}")
    return rows


def ay_bands(steer=None) -> AyBands:
    """The a_y,valid band table of the function C5 evaluates, `steer.a_y_valid_at` (§2.3.1 L3/L4, rd28): one
    row per band of the union of the identified rigs' band edges (`rig._IdentRig.ay_hi` of every rig in
    kinematic.json "rigs"), valued by that function inside the band (it is constant there: each rig's value
    is its band containing |v|, a shared edge in the lower band, the outermost band's value beyond), as
    `executor.SteerBands` memoises it:
      * a steering model with identified `rigs` (rig.RigSteering, executor.SteerBands): its own
        `a_y_valid_at`, i.e. the current rig's own bands, else the band-wise minimum over the identified
        rigs (L3);
      * a model without rigs (ident.SteeringModel) or None (`ident.load_steering()`): no rig is named, so the
        band-wise minimum over the identified rigs (L3, as RigSteering without an identified rig_id);
        kinematic.json's top-level table covers only the last identified rig and is not read for this.
    () when E3 is provisional or absent (no identified rig with bands): no verified bound (OF1; live driving
    never sees it, §6.4 step 0). Built on every call: call it again when the rig changes."""
    if steer is None:
        from . import ident
        try:
            steer = ident.load_steering()
        except (OSError, ValueError, KeyError):
            return ()
    if getattr(steer, "kinematic_provisional", True):
        return ()
    rigs = getattr(steer, "rigs", None)
    if rigs is not None and callable(getattr(steer, "a_y_valid_at", None)):
        f = steer.a_y_valid_at
    else:
        from .rig import _ident_rigs
        rigs = _ident_rigs(getattr(steer, "kinematic", None))

        def f(v):
            return min(float(r.a_y_valid(v)) for r in rigs)
    if not rigs:
        return ()
    edges = np.unique(np.concatenate([np.asarray(r.ay_hi, float) for r in rigs]))
    rows = []
    lo = 0.0
    for hi in (float(x) for x in edges):
        if not hi > lo:
            continue
        a = f(0.5 * (lo + hi))
        if a is None:
            return ()
        rows.append((lo, hi, float(a)))
        lo = hi
    return ay_table(rows)


def v_curve(R: float, bands) -> float:
    """§2.3.1 C5 / §2.4.1 curve speed (m/s) of radius R (m) under an a_y,valid band table (rd27):
    sup{v : u^2 <= a_y,valid(u) * R for every u in [0, v]}, a_y,valid(u) the value of the identified band
    containing u (a shared band edge belongs to the lower band, as `ident.SteeringModel.a_y_valid_at`),
    the top band's value above the top band (§2.3.1 L4). The bands are scanned upward and the scan stops
    at the first band whose limit sqrt(a R) falls below its upper edge: v = max(lo, sqrt(a R)) (below lo
    the band's own speeds already fail, the speeds below lo all passed). Speeds above v that satisfy the
    inequality on their own (a higher band with a larger a_y,valid) are not reachable from 0 and are not
    counted. Routing (`TimeGraph`) and the lane DP use this one function, so L(X) stays admissible.
    `bands`: `ay_table` output (anything else is normalised by it first); () -> inf (OF1)."""
    if not isinstance(bands, tuple):
        bands = ay_table(bands)
    if not bands or not R < math.inf:
        return math.inf
    if not R > 0:
        return 0.0
    for lo, hi, a in bands:
        v = math.sqrt(a * R)
        if v < hi:
            return max(lo, v)
    return math.sqrt(bands[-1][2] * R)


class TimeGraph:
    """Edge times (s) for one (SpeedLimits state, a_y,valid band table), computed on demand and memoised.
    `steer_valid_ay`: an `ay_table` input (the identified table `ay_bands()`, or one value)."""

    def __init__(self, md, limits, steer_valid_ay) -> None:
        self.md = md
        self.limits = limits
        self.bands = ay_table(steer_valid_ay)
        self.sg = static_graph(md)
        self.version = getattr(limits, "version", 0)
        self._w: dict[int, float | None] = {}
        self._wb: dict[int, float | None] = {}

    def _vcurve(self, R: float) -> float:
        return v_curve(R, self.bands)

    def _check_version(self) -> None:
        v = getattr(self.limits, "version", 0)
        if v != self.version:
            self._w.clear()
            self._wb.clear()
            self.version = v

    def bound_weight(self, e: int, a: int) -> float | None:
        """rd21 lower bound (s) of the lane DP's time over edge e from node a, in any of its lanes or
        branches (§2.4.4: v_DP <= min(v_allow, v_curve) at every point):
          * road: the routing weight L / min(road_limit, v_truck_max, v_curve(R_min of the best lane)),
            L = max(map length, chord) = `lanegraph.item_length`: the DP's road time is that length at a
            speed no higher than the same cap (lanedp `_Plan.v_road`, the same R_min and band table);
          * prefab: `lanegraph.item_length(a, b)` (the DP's route length of the item: its shortest branch
            a -> b) at the fastest cap among the truck branches a -> b, min(branch_limit, v_truck_max,
            v_curve(r_min)) (lanedp `_Plan.v_branch`), no signal delay.
        None where no truck lane / branch serves the edge (`weight` is None: the edge stays unusable)."""
        self._check_version()
        if e in self._wb:
            return self._wb[e]
        sg, md, lim = self.sg, self.md, self.limits
        w = None
        if sg.road[e] is not None:
            w = self.weight(e)
        elif sg.pref[e] is not None:
            item = sg.eitem[e]
            v = max(min(lim.branch_limit(md, item, br), V_TRUCK_MAX, self._vcurve(R)) for _L, R, _d, br in sg.pref[e])
            if v > 0:
                w = item_length(md, a, sg.ev[e], item) / v
        self._wb[e] = w
        return w

    def edges_bound(self, s: tuple[int, int]):
        """As `edges_ids`, with the lower-bound weights `bound_weight`: (e, v, dv, item, w)."""
        sg = self.sg
        for e in sg.adj.get(s, ()):
            w = self.bound_weight(e, s[0])
            if w is not None:
                yield e, sg.ev[e], sg.edv[e], sg.eitem[e], w

    def weight(self, e: int) -> float | None:
        self._check_version()
        if e in self._w:
            return self._w[e]
        sg, md, lim = self.sg, self.md, self.limits
        item = sg.eitem[e]
        w = None
        if sg.road[e] is not None:
            L, R, fw = sg.road[e]
            sp = min(lim.road_limit(md, item, fw), V_TRUCK_MAX, self._vcurve(R))
            w = L / sp if sp > 0 else None
        elif sg.pref[e] is not None:
            for L, R, delay, br in sg.pref[e]:
                sp = min(lim.branch_limit(md, item, br), V_TRUCK_MAX, self._vcurve(R))
                if sp <= 0:
                    continue
                t = L / sp + delay
                w = t if w is None else min(w, t)
        self._w[e] = w
        return w

    def edges(self, s: tuple[int, int]):
        sg = self.sg
        for e in sg.adj.get(s, ()):
            w = self.weight(e)
            if w is not None:
                yield sg.ev[e], sg.edv[e], sg.eitem[e], w

    def edges_ids(self, s: tuple[int, int]):
        """As `edges`, with the static edge id first: (e, v, dv, item, w)."""
        sg = self.sg
        for e in sg.adj.get(s, ()):
            w = self.weight(e)
            if w is not None:
                yield e, sg.ev[e], sg.edv[e], sg.eitem[e], w

    def path_time(self, steps) -> float:
        tot = 0.0
        for i in range(1, len(steps)):
            ts = [w for v, dv, it, w in self.edges((steps[i - 1][0], steps[i - 1][1]))
                  if v == steps[i][0] and dv == steps[i][1] and it == steps[i][2]]
            if not ts:
                return math.inf
            tot += min(ts)
        return tot


_TG: dict[tuple, TimeGraph] = {}


def time_graph(md, limits, steer_valid_ay) -> TimeGraph:
    """Memoised per (map, limits object, a_y,valid band table `ay_table(steer_valid_ay)`); a SpeedLimits
    version change only clears the memoised weights."""
    sg = static_graph(md)
    key = (id(md), id(limits), ay_table(steer_valid_ay))
    g = _TG.get(key)
    if g is None or g.md is not md or g.limits is not limits or g.sg is not sg:
        g = TimeGraph(md, limits, steer_valid_ay)
        # one band table per (map, limits): a newly identified table replaces the old weights (bounded memory)
        for k in [k for k in _TG if k[:2] == key[:2]]:
            del _TG[k]
        _TG[key] = g
    return g


def _split_excluded(excluded) -> tuple[frozenset, frozenset]:
    """`excluded` -> ({(item, to node)}, {(prefab uid, from node, to node)}); see route_time."""
    ex2, ex3 = set(), set()
    for e in excluded or ():
        t = tuple(int(x) for x in e)
        if len(t) == 2:
            ex2.add(t)
        elif len(t) == 3:
            ex3.add(t)
        else:
            raise ValueError(f"excluded entry {e!r}: expected (item, to node) or (prefab, from node, to node)")
    return frozenset(ex2), frozenset(ex3)


def _search(md, tg: TimeGraph, starts, goal_nodes: set[int], heuristic: bool, transition_extra=None,
            excluded=None, bound: bool = False):
    ex2, ex3 = _split_excluded(excluded)
    goals = [md.nodes[g] for g in goal_nodes if g in md.nodes]
    if not goals:
        return None, math.inf
    ecomp = tg.sg.ecomp
    allow = private_areas(md).allowed([n for n, _d, _c in starts], goal_nodes)      # §2.4.1 private areas
    gx = np.array([g.x for g in goals])
    gy = np.array([g.y for g in goals])
    hcache: dict[int, float] = {}
    hscale = (tg.sg.bound_kappa() if bound else 1.0) / V_TRUCK_MAX
    edges = tg.edges_bound if bound else tg.edges_ids

    def h(u: int) -> float:
        if not heuristic:
            return 0.0
        x = hcache.get(u)
        if x is None:
            n = md.nodes[u]
            x = float(np.min(np.hypot(gx - n.x, gy - n.y))) * hscale
            hcache[u] = x
        return x

    pq: list = []
    best: dict[tuple[int, int], float] = {}
    prev: dict[tuple[int, int], tuple[tuple[int, int], int] | None] = {}
    for n, d, c in starts:
        if n not in md.nodes:
            continue
        s = (n, d)
        if c < best.get(s, math.inf):
            best[s] = float(c)
            prev[s] = None
            heapq.heappush(pq, (c + h(n), float(c), s))
    done: set = set()
    xmemo: dict[tuple[int, int, int], float] = {}

    def extra(item: int, u: int, v: int) -> float:
        """§2.4.1 lane-aware cost: seconds added to the prefab transition u -> v (inf = blocked); called
        once per transition and search. Must be >= 0 so the A* heuristic stays admissible."""
        k = (item, u, v)
        x = xmemo.get(k)
        if x is None:
            x = float(transition_extra(item, u, v))
            if not x >= 0.0:
                raise ValueError(f"transition_extra({item:x}, {u:x}, {v:x}) = {x}: must be >= 0 or inf")
            xmemo[k] = x
        return x

    while pq:
        _, c, s = heapq.heappop(pq)
        if s in done or c > best.get(s, math.inf):
            continue
        done.add(s)
        if s[0] in goal_nodes:
            out = []
            cur = s
            while cur is not None:
                p = prev[cur]
                out.append((cur[0], cur[1], p[1] if p else 0))
                cur = p[0] if p else None
            return out[::-1], c
        for e, v, dv, item, w in edges(s):
            if ecomp[e] >= 0 and ecomp[e] not in allow:
                continue
            if ex2 and ((item, v) in ex2 or (item, 0) in ex2):
                continue
            if ex3 and (item, s[0], v) in ex3:
                continue
            if transition_extra is not None and item in md.prefabs:
                x = extra(item, s[0], v)
                if x == math.inf:
                    continue
                if not bound:                       # bound=True: a finite extra is left out (>= 0), inf kept
                    w = w + x
            nc = c + w
            t = (v, dv)
            if nc < best.get(t, math.inf):
                best[t] = nc
                prev[t] = (s, item)
                heapq.heappush(pq, (nc + h(v), nc, t))
    return None, math.inf


def route_time(md, starts: list[tuple[int, int, float]], goal_nodes: set[int],
               limits, steer_valid_ay,
               transition_extra: Callable[[int, int, int], float] | None = None, *,
               excluded: Iterable[tuple[int, ...]] | None = None, bound: bool = False
               ) -> list[tuple[int, int, int]] | None:
    """Least-time node route (A*). starts = [(node uid, dir, initial time s)]; returns
    [(node, dir, item used to reach it)] (mapdata.route format; the first item is 0) or None.
    steer_valid_ay: the a_y,valid band table (`ay_bands()`, rd27) or one value at every speed (`ay_table`).
    transition_extra(prefab uid, in node, out node): seconds added to that prefab transition
    (>= 0; inf = blocked), §2.4.1 lane-aware cost filled by the lane DP's routing loop (§2.4.4).
    excluded: edges this search may not use, held for this call only (nothing is written to
    data/blocked_edges.json):
      * (item, to node): every edge of that road or prefab into `to node`, the semantics of
        `MapData.is_blocked` (to node 0 = every edge of the item);
      * (prefab uid, from node, to node): that one prefab transition.
    An excluded prefab transition is skipped before transition_extra is asked for it.
    bound=True (rd21): the lower-bound weights `TimeGraph.bound_weight` (each <= the lane DP's time over the
    edge in any lane or branch; no signal delay, no finite transition_extra, inf kept), the L(X) of a miss
    (§2.4.4); the private-area rule and `excluded` apply as without it."""
    tg = time_graph(md, limits, steer_valid_ay)
    steps, _ = _search(md, tg, starts, set(goal_nodes), heuristic=True, transition_extra=transition_extra,
                       excluded=excluded, bound=bound)
    return steps


def route_time_cost(md, starts, goal_nodes, limits, steer_valid_ay, heuristic: bool = True,
                    transition_extra: Callable[[int, int, int], float] | None = None, *,
                    excluded: Iterable[tuple[int, ...]] | None = None, bound: bool = False):
    """(steps, time) — the same search exposing its cost; heuristic=False is plain Dijkstra;
    `excluded` and `bound` as in route_time."""
    tg = time_graph(md, limits, steer_valid_ay)
    return _search(md, tg, starts, set(goal_nodes), heuristic, transition_extra, excluded, bound)


def game_route(md, traffic: TrafficLike, goal_nodes: set[int]) -> list[tuple[int, int, int]] | None:
    """The game's GPS route (ETS2LA route block node uids, ordered start -> end by decreasing
    distance-to-end), accepted only if every consecutive pair is an edge of our graph, the last node
    is in the goal set (§2.4.1), and no item of it is private outside the components touching its first node
    or the goal nodes (§2.4.1 "Private areas", rd26; else None and the caller uses route_time). Ambiguous
    edges (two items joining the same pair) take the first in adjacency order; the first node's direction is
    the one that makes the next pair an edge."""
    try:
        items = traffic.route()
    except Exception:
        return None
    if not items or len(items) < 2:
        return None
    seq = list(items)
    if seq[0].distance < seq[-1].distance:
        seq = seq[::-1]
    uids = [int(it.uid) for it in seq]
    if uids[-1] not in goal_nodes or any(u not in md.nodes for u in uids):
        return None
    pa = private_areas(md)
    allow = pa.allowed([uids[0]], goal_nodes)
    adj = md.adjacency()
    for d0 in (1, 0):
        steps = [(uids[0], d0, 0)]
        ok = True
        for u, v in zip(uids, uids[1:]):
            s = (u, steps[-1][1])
            nxt = [(dv, it) for vv, dv, it, _ in adj.get(s, ()) if vv == v]
            if not nxt:
                ok = False
                break
            steps.append((v, nxt[0][0], nxt[0][1]))
        if ok and all(it not in pa.comp or pa.comp[it] in allow for _u, _d, it in steps[1:]):
            return steps
    return None


# ------------------------------------------------------------------ job selection (§3.4, rd21)
def name_key(text: str) -> str:
    """The form names are compared in (P: text normalisation, no threshold): Unicode NFKC (folds full-width
    forms, "（L）" -> "(L)"), whitespace removed (the OCR's `compact` form), case folded."""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text))).casefold()


def city_tokens(text: str, names: dict | None = None) -> list[str]:
    """City tokens whose UI name in the game's language (`lanegraph.game_names`: full or short display; the
    job list shows the short one) equals `text` after `name_key`. A trailing "(code)" that is a country's
    country_code (the job list's "卢森堡(L)") keeps that country's cities only; without one, every city of
    that name. Exact equality: an OCR misreading matches nothing."""
    names = names if names is not None else game_names()
    t = name_key(text)
    by_code: dict[str, set[str]] = {}
    for tok, c in names["countries"].items():
        if c.get("code"):
            by_code.setdefault(name_key(c["code"]), set()).add(tok)
    countries = None
    m = re.fullmatch(r"(.+)\(([^()]+)\)", t)
    if m and m.group(2) in by_code:
        t, countries = m.group(1), by_code[m.group(2)]
    out = []
    for tok, c in names["cities"].items():
        if countries is not None and c.get("country") not in countries:
            continue
        if any(d and name_key(d) == t for d in (c.get("display"), c.get("short_display"))):
            out.append(tok)
    return sorted(out)


def company_tokens(text: str, names: dict | None = None) -> list[str]:
    """Company tokens whose name as the game shows it (`company_permanent` name; no company name is
    localised in the game's data) equals `text` after `name_key`. One name can be several tokens: "Sanbuilders"
    is sanbuild_bas, sanbuild_cem, ... (D)."""
    names = names if names is not None else game_names()
    t = name_key(text)
    return sorted(tok for tok, c in names["companies"].items() if c.get("display") and name_key(c["display"]) == t)


@dataclass(frozen=True)
class JobPlace:
    """One company item a job card's (city, company) names map to (§3.4 "Names to companies", rd21).
    starts: the item's road gates as route_time / lanedp.plan_route start states (gate node, exit direction,
    0.0): every node of its prefab whose leaving state has a truck-usable edge in the routing graph; empty
    when none does (yard prefabs whose nodes join no item: no road gate, so no leg plans from them).
    gate_lanes[i]: the LaneRefs of the lanes leaving starts[i]'s node on the routing graph's first items
    (road: its truck lanes in the leaving direction; prefab: its truck-usable branches from that node), the
    lanes `exit_area(yard)` hands over to (`navigate.gate_lanes`); an ego there is on the route's first
    item at ego_s = 0. goal_nodes: `navigate.company_goal_nodes` of this item, the set plan_trip routes to."""
    item: CompanyItem
    starts: tuple[tuple[int, int, float], ...]
    gate_lanes: tuple[tuple[LaneRef, ...], ...]
    goal_nodes: frozenset[int]


def _gate_lanes(md, lg, sg, u: int, d: int, item: int | None = None, branch=None) -> tuple[LaneRef, ...]:
    """LaneRefs of the lanes leaving state (u, d) on the routing graph's first items (road: its truck lanes
    in the leaving direction; prefab: its truck-usable branches from u), in edge order, each once. `item`
    keeps only that first item; `branch` = (start, end) desc node indices keeps only those branches."""
    out: list[LaneRef] = []
    for e in sg.adj.get((u, d), ()):
        it = sg.eitem[e]
        if item is not None and it != item:
            continue
        if sg.road[e] is not None:
            fw = sg.road[e][2]
            out += [LaneRef("road", it, k, forward=fw) for k in lg.truck_lanes(it, fw)]
        elif sg.pref[e] is not None:
            out += [lg.prefab_ref(it, br) for _L, _R, _dl, br in sg.pref[e]
                    if branch is None or (br.start, br.end) == tuple(branch)]
    seen: dict = {}
    for r in out:
        seen.setdefault(r, None)
    return tuple(seen)


AreaStart = tuple          # (gate node uid, direction state, lane refs): a routing start state of an area


def area_starts(md, area) -> list[AreaStart]:
    """The starts of a leg that begins in an area (§3.4 "Job selection" rd29, "every area exit"), as
    (gate node, dir, lane refs): routing start state (gate node, dir) -- route_time / route_time_cost /
    lanedp.plan_route take (node, dir, 0.0) -- and the LaneRefs of the lanes leaving it on the routing graph's
    first items, the lanes the area-mode exit can join (road: its truck lanes in the leaving direction;
    prefab: its truck-usable branches from that node). An area kind is told by what `area` is:
      * a prefab (Prefab or prefab uid: company yard, fuel station, rest area / parking): every node of the
        prefab, in `pf.nodes` order, whose leaving state (node, MapData._exit_dir) has a truck-usable edge in
        the routing graph (JobPlace.starts / gate_lanes are this list for a company item). [] when no node
        does: the area cannot be left by truck on the lane graph (no road gate, or every lane leaving it is
        not a lane, §2.4.2 "Folded lanes").
      * a lay-by (`tripplan.Layby`, or any object with its `assoc`): the one state that enters the lay-by's
        associated lane item -- road ("road", uid, forward): its start node in that direction; prefab
        ("prefab", uid, start, end): the prefab's entry at desc node `start` -- with that item's truck lanes
        (prefab: the branches start -> end). The truck joins them beside the lay-by, not at their start, so
        the area-mode target there is the lay-by's projection on the lane (tripplan Excursion.pose_out), and
        a route time from this state includes the stretch of the item behind the lay-by. [] when that
        direction of the item is not a truck lane.
    Private components (rd26) are not applied here: an area's own lanes are its leg's own end."""
    lg = lane_graph(md)
    sg = static_graph(md)
    assoc = getattr(area, "assoc", None)
    if assoc is not None:
        if assoc[0] == "road":
            r = md.roads.get(int(assoc[1]))
            if r is None:
                return []
            u = r.a if assoc[2] else r.b
            n = md.nodes.get(u)
            if n is None:
                return []
            d = 1 if n.fwd == r.uid else 0                       # the state at u that drives onto the road
            refs = _gate_lanes(md, lg, sg, u, d, item=r.uid)
            return [(int(u), int(d), refs)] if refs else []
        pf = md.prefabs.get(int(assoc[1]))
        if pf is None:
            return []
        u = md.prefab_node_uid(pf, int(assoc[2]))
        n = md.nodes.get(u)
        if n is None:
            return []
        d = 1 if n.fwd == pf.uid else 0                           # the state at u that drives into the prefab
        refs = _gate_lanes(md, lg, sg, u, d, item=pf.uid, branch=(int(assoc[2]), int(assoc[3])))
        return [(int(u), int(d), refs)] if refs else []
    pf = md.prefabs.get(int(area)) if isinstance(area, (int, np.integer)) else area
    if pf is None:
        return []
    out: list[AreaStart] = []
    for u in pf.nodes:
        n = md.nodes.get(u)
        if n is None:
            continue
        d = md._exit_dir(n, pf.uid)
        if (u, d) not in sg.adj:
            continue
        out.append((int(u), int(d), _gate_lanes(md, lg, sg, u, d)))
    return out


def job_places(md, city_text: str, company_text: str, names: dict | None = None) -> list[JobPlace]:
    """Every company item of the cities named `city_text` whose company is named `company_text`
    (city_tokens x company_tokens -> md.companies), one JobPlace each, in md.companies order; [] when a
    name matches nothing. Job selection plans every (source place, destination place) pair, and a card is
    accepted only if all of them plan (§3.4: "a name that maps to several company items in the city is
    planned for each, and all must plan")."""
    from .navigate import company_goal_nodes       # lazy: navigate is above this layer (imports shm, time)
    names = names if names is not None else game_names()
    cities = set(city_tokens(city_text, names))
    comps = set(company_tokens(company_text, names))
    if not cities or not comps:
        return []
    out = []
    for it in md.companies:
        if it.city not in cities or it.token not in comps:
            continue
        pf = md.prefabs.get(it.prefab)
        gates = area_starts(md, pf) if pf is not None else []
        out.append(JobPlace(it, tuple((u, d, 0.0) for u, d, _refs in gates), tuple(refs for _u, _d, refs in gates),
                            frozenset(company_goal_nodes(md, [it]))))
    return out


__all__ = ["route_time", "game_route", "route_time_cost", "time_graph", "TimeGraph", "webster_delay",
           "road_rmin", "SEMAPHORE_RED_SLOTS", "V_TRUCK_MAX", "JobPlace", "job_places", "city_tokens",
           "company_tokens", "name_key", "PrivateAreas", "private_areas", "PRIVATE_LANE_TOKEN",
           "v_curve", "ay_bands", "ay_table", "AyBands", "area_starts", "AreaStart"]
