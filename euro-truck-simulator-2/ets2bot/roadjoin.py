"""Get back onto the road from anywhere off it (verge, grass, a wrong turn into a car park).

The yard planner (ets2bot.yard) is reused with a different occupancy map: everything within
`road_half` of a mapped lane centre line is drivable, everything else is not. Goals are poses
a little way down nearby lanes, in their driving direction. Contacts are learned in memory for
the duration of the manoeuvre (roadside objects are not persisted - there are too many).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
from scipy import ndimage

from . import yard as Y
from .follow import resample
from .mapdata import _road_lanes, match_pose      # _road_lanes: trip._on_other_road imports it from here


GATE_W = 4.5     # yard gate opening (m): the narrow ones are signed 4.5 m


@dataclass
class RoadPatch(Y.YardMap):
    center: tuple = (0.0, 0.0)
    half: float = 70.0
    road_half: float = 3.0
    far: float = 14.0
    off_w: float = 25.0      # cost weight: footprint off the paved area
    lane_w: float = 6.0      # cost weight: footprint between / away from lanes
    lanes: list = field(default_factory=list)        # lanegraph.LaneLine per lane (rd70: `area_lanes`)
    areas: list = field(default_factory=list)       # extra paved polygons (car parks): drivable
    solids: list = field(default_factory=list)      # extra obstacle polygons
    solid_pad: list = field(default_factory=list)   # per solid: extra clearance (m), e.g. terraces around buildings
    persist_key: str = ""   # keep learned contacts across runs (yard_obstacles.json, world coordinates)
    with_vehicles: bool = True  # AI traffic and parked cars (ETS2LA plugin) are obstacles

    def __post_init__(self):
        from .lanegraph import area_lanes
        md = self.md
        cx, cz = self.center
        # rd70 rule 1 (one lane model): P2's reference centrelines, as road mode's C1 and LaneFrame use them,
        # each with its e_map per segment (the narrowing of its area-mode band), its end normals and its road's
        # seams (rd72); rule 3: the lane-end joins into lane-less prefabs
        lanes = area_lanes(md, (cx, cz), self.half + 40)
        lane_end_joins(md, lanes)
        self.lanes = lanes
        self.gates, self.learned, self.obstacles, self.padded, self.outline = [], [], [], [], None
        self.holes = []         # (solid index, gate centre, wall direction): gate openings in walls
        if self.solids and lanes:
            # a "dark" map area that a lane runs through is a painted marking / gate strip, not a
            # building (lanes never cross buildings): drivable
            from matplotlib.path import Path as MplPath
            pts = np.vstack([resample(w, 1.0) for w in lanes if len(w) >= 2])
            ends = np.array([w[i] for w in lanes if len(w) >= 2 for i in (0, -1)], float)
            keep, pads, areas = [], [], list(self.areas)
            for k, poly in enumerate(self.solids):
                poly = np.asarray(poly, float)
                near = pts[(np.abs(pts - poly.mean(axis=0)) < 80.0).all(axis=1)]
                if len(near) and int(MplPath(poly).contains_points(near).sum()) >= 2:
                    areas.append(poly)
                    continue
                # a thin strip (< 3 m) where lanes end: the yard wall with the gate. Keep the wall,
                # open a GATE_W corridor through it (and its clearance pad) where the lanes end
                sides = np.linalg.norm(np.roll(poly, -1, axis=0) - poly, axis=1)
                if len(poly) >= 3 and Y._area(poly) / max(float(sides.max()), 1e-6) < 3.0:
                    ne = ends[(np.abs(ends - poly.mean(axis=0)) < 60.0).all(axis=1)]
                    ne = np.array([q for q in ne if point_poly_dist(q[None, :], poly) < 4.0])
                    if len(ne):
                        i = int(np.argmax(sides))
                        e = (poly[(i + 1) % len(poly)] - poly[i]) / max(float(sides[i]), 1e-6)
                        c0 = poly.mean(axis=0)
                        gc = c0 + e * float((ne.mean(axis=0) - c0) @ e)
                        self.holes.append((len(keep), gc, e))
                keep.append(poly)
                pads.append(self.solid_pad[k] if k < len(self.solid_pad) else 0.0)
            self.solids, self.solid_pad, self.areas = keep, pads, areas
        if self.with_vehicles:
            vb = vehicle_boxes(self.center, self.half)
            self.solids = list(self.solids) + vb
            self.solid_pad = list(self.solid_pad) + [0.0] * (len(self.solids) - len(vb) - len(self.solid_pad)) + [0.8] * len(vb)
        if self.persist_key:
            self.learned = [tuple(map(float, e)) for e in Y.load_learned().get(self.persist_key, [])]
        self._build_grid()

    def _build_grid(self) -> None:
        res = self.res
        self.lo = np.array(self.center, float) - self.half
        n = int(2 * self.half / res) + 1
        mark = np.zeros((n, n), bool)
        for w in self.lanes:
            d = resample(np.asarray(w, float), 0.5) if len(w) >= 2 else np.asarray(w, float)
            ij = np.floor((d - self.lo) / res + 0.5).astype(int)
            ok = (ij[:, 0] >= 0) & (ij[:, 1] >= 0) & (ij[:, 0] < n) & (ij[:, 1] < n)
            mark[ij[ok, 0], ij[ok, 1]] = True
        extra = [q for w in self.lanes for q in list(getattr(w, "seams", None) or [])
                 + list(getattr(w, "joins", None) or [])]                       # rd72 seams, rd70 rule 3
        if self.areas or self.solids or extra:
            from matplotlib.path import Path as MplPath
            xs = self.lo[0] + np.arange(n) * res
            zs = self.lo[1] + np.arange(n) * res
            gx, gz = np.meshgrid(xs, zs, indexing="ij")
            cells = np.stack([gx.ravel(), gz.ravel()], axis=1)
            for poly in list(self.areas) + extra:
                if hasattr(poly, "contains"):
                    mark |= np.asarray(poly.contains(cells), bool).reshape(n, n)
                else:
                    mark |= MplPath(poly).contains_points(cells).reshape(n, n)
        dl = ndimage.distance_transform_edt(~mark) * res if mark.any() else np.full((n, n), 1e9)
        # off the paved area is not necessarily blocked (verges, grass) - only far away is;
        # being off-road is a cost (see penalty), unseen roadside objects are learned on contact
        self.dl = dl
        occ = dl > self.far
        if self.solids:
            holes = {}
            for k, gc, e in getattr(self, "holes", []):
                holes.setdefault(k, []).append((gc, e))
            for k, poly in enumerate(self.solids):
                m = MplPath(poly).contains_points(cells).reshape(n, n)
                pad = self.solid_pad[k] if k < len(self.solid_pad) else 0.0
                if pad > 0 and m.any():
                    m = ndimage.distance_transform_edt(~m) * res <= pad
                for gc, e in holes.get(k, []):
                    rel = cells - gc
                    along = np.abs(rel @ e).reshape(n, n)
                    across = np.abs(rel @ np.array([-e[1], e[0]])).reshape(n, n)
                    m &= ~((along < GATE_W / 2) & (across < pad + 4.0))
                occ |= m
        if self.learned:
            xs = self.lo[0] + np.arange(n) * res
            zs = self.lo[1] + np.arange(n) * res
            gx, gz = np.meshgrid(xs, zs, indexing="ij")
            for x, z, r in self.learned:
                occ |= np.hypot(gx - x, gz - z) < r
        dist = ndimage.distance_transform_edt(~occ) * res
        self.occ = dist < self.margin
        self.clear = dist
        self.shape = occ.shape

    def refresh(self, t) -> None:
        """New goals for the current pose (lanes "ahead" depend on the heading)."""
        if getattr(self, "fixed_goals", False):
            return
        p = t.placement
        g = lane_goals(self.md, p.x, p.z, p.heading)
        if g:
            self.gates = g

    def occupied_near(self, c, rad: float) -> int:
        return 0        # "occupied" here only means far off-road - no hint about the contact side

    def penalty(self, pts: np.ndarray) -> float:
        ij = np.clip(self.cells(pts), 0, np.array(self.shape) - 1)
        dl = self.dl[ij[:, 0], ij[:, 1]]
        # off the paved area; and (graded) away from any lane - between lanes there may be a
        # splitter island or a median the map does not describe
        return (self.off_w * float(np.mean(dl > self.road_half))
                + self.lane_w * float(np.mean(np.clip(dl - 1.9, 0.0, 1.0))))

    def guess_contact(self, rig, s) -> tuple[float, float, float] | None:
        """A blocked forward move with nothing ahead is usually a part of the rig over an
        unmapped kerb/island: the footprint point farthest from any lane, if it is clearly off
        the lanes."""
        fp = Y.footprint(rig, s)
        ij = np.clip(self.cells(fp), 0, np.array(self.shape) - 1)
        dl = self.dl[ij[:, 0], ij[:, 1]]
        k = int(np.argmax(dl))
        if dl[k] < 2.2:
            return None
        return float(fp[k, 0]), float(fp[k, 1]), 0.9

    def learn(self, x: float, z: float, r: float, body: np.ndarray | None = None) -> None:
        for i, (wx, wz, wr) in enumerate(self.learned):
            if math.hypot(wx - x, wz - z) < wr + 1.5:
                x, z, r = 0.6 * wx + 0.4 * x, 0.6 * wz + 0.4 * z, min(3.0, max(wr, r) + 0.4)
                del self.learned[i]
                break
        if body is not None:
            x, z = Y.push_out(body, x, z, r)
        self.learned.append((x, z, r))
        if self.persist_key:
            d = Y.load_learned()
            d[self.persist_key] = [[round(a, 2), round(b, 2), round(c, 2)] for a, b, c in self.learned]
            Y.save_learned(d)
        self._build_grid()


def lane_goals(md, x: float, z: float, heading: float, ahead: float = 14.0, radius: float = 35.0,
               max_angle_deg: float = 135.0) -> list[Y.Gate]:
    """Goal poses `ahead` m down each nearby lane (driving direction), nearest lanes first."""
    out = []
    seen = []
    for m in match_pose(md, x, z, heading, radius=radius, max_angle=math.radians(max_angle_deg)):
        if md.is_blocked(m.item, m.exit_node):
            continue        # learned dead end / closed road
        pts = np.asarray(m.pts, float)
        if len(pts) < 2:
            continue
        s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(pts, axis=0), axis=1))])
        if s[-1] < ahead + 4:
            continue
        p = np.array([np.interp(ahead, s, pts[:, 0]), np.interp(ahead, s, pts[:, 1])])
        q = np.array([np.interp(ahead + 3, s, pts[:, 0]), np.interp(ahead + 3, s, pts[:, 1])])
        d = (q - p) / max(np.linalg.norm(q - p), 1e-6)
        if any(np.linalg.norm(p - o) < 2.0 for o in seen):
            continue
        seen.append(p)
        out.append(Y.Gate(p, d, m.exit_node, m.exit_dir))
        if len(out) >= 6:
            break
    return out


def on_lane(md, x: float, z: float, heading: float, radius: float = 2.5, max_angle_deg: float = 30.0) -> bool:
    return any(not md.is_blocked(m.item, m.exit_node)
               for m in match_pose(md, x, z, heading, radius=radius, max_angle=math.radians(max_angle_deg)))


def join_road(md, vehicle, log=print, max_attempts: int = 12, lot=None, areas=None):
    """Plan and drive from the current (off-road) pose onto a nearby lane. True on success.
    `lot`: the paved prefab (car park, or a company yard without mapped gates) we are in.
    `areas`: extra paved polygons (a lay-by strip and its apron) that are drivable."""
    from .yard_exec import leave_yard
    br = vehicle.br
    t = br.read()
    p = t.placement
    if on_lane(md, p.x, p.z, p.heading):
        return True
    yard = lot is not None
    lot = lot if lot is not None else paved_prefab_at(md, p.x, p.z)
    if lot is not None:
        # in a car park / yard: its paved area is drivable, buildings are not
        rp = parking_patch(md, lot, t, center=(p.x, p.z), half=120.0 if yard else 90.0)
        # out through the car park's entrances (its lanes may be far away), in any direction
        rp.gates = [g for g in Y.YardMap(md, lot).gates] + lane_goals(
            md, p.x, p.z, p.heading, radius=110.0 if yard else 70.0, max_angle_deg=180.0 if yard else 135.0)
        log(f"join_road: in car park {lot.token} (building clearance {rp.building_pad:.1f} m), {len(rp.gates)} exits")
    else:
        rp = RoadPatch(md, None, center=(p.x, p.z), areas=list(areas or []))
        if areas:
            rp.building_pad = 0.0
            log(f"join_road: out of a lay-by ({len(areas)} paved area(s))")
        rp.gates = lane_goals(md, p.x, p.z, p.heading)
    if not rp.gates:
        log("join_road: no lane nearby")
        return False
    log(f"join_road: {len(rp.lanes)} lanes, {len(rp.gates)} goals")

    def done(tt):
        q = tt.placement
        if on_lane(md, q.x, q.z, q.heading):
            from .autopilot import articulation
            if abs(math.degrees(articulation(tt))) < 25:
                return Y.Gate(np.array([q.x, q.z]), np.zeros(2), 0, 0)
        return None

    # turning a rig around inside a yard takes a big search (forward, back, forward out)
    g = leave_yard(md, None, vehicle, max_attempts=min(max_attempts, 4) if yard else max_attempts, log=log, ym=rp, goal_in=0.0,
                   done_fn=done, tag="join_road", plan_time=90.0 if yard else 35.0,
                   max_exp=150000 if yard else 40000, max_hits=3 if yard else 7)
    return g is not None


def contact_estimate(vehicle):
    """The rig state where it just ran into something (call before backing away)."""
    t = vehicle.br.read()
    p = t.placement
    rig = Y.Rig.from_telemetry(t)
    st = Y.RigState(p.x, p.z, p.heading * Y.TAU, t.trailer[0].placement.heading * Y.TAU if rig.has_trailer
                    else p.heading * Y.TAU)
    return rig, st, t.input_steering


def bypass(md, vehicle, path: np.ndarray, log=print, ahead: float = 28.0, max_attempts: int = 8,
           contact: tuple | None = None, max_hits: int = 7) -> bool:
    """Blocked on the planned path (stuck / hit something): learn the contact, then plan a local
    manoeuvre (forward and reverse) around it to a point `ahead` m further down the path."""
    from .autopilot import articulation
    from .yard_exec import leave_yard
    br = vehicle.br
    t = br.read()
    p = t.placement
    path = np.asarray(path, float)
    i = int(np.argmin(np.linalg.norm(path - np.array([p.x, p.z]), axis=1)))
    s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(path, axis=0), axis=1))])
    # the goal must be clear of stopped vehicles: an accident scene / broken-down convoy blocks the
    # lane for more than 28 m - aim past its end (rig body behind the goal point included)
    try:
        parked = vehicle_boxes((p.x, p.z), 130.0, traffic=False, parked=True)
    except Exception:
        parked = []

    def clear(jj: int) -> bool:
        body = path[(s >= s[jj] - 18.0) & (s <= s[jj])]
        return not parked or all(point_poly_dist(body, b) > 2.0 for b in parked)

    j = None
    for a in (ahead, 40.0, 55.0, 70.0, 85.0, 100.0):
        jj = int(np.searchsorted(s, s[i] + a))
        if jj >= len(path) - 2:
            break
        if clear(jj):
            j, ahead = jj, a
            break
    if j is None:
        return False
    d = path[min(j + 3, len(path) - 1)] - path[j]
    d = d / max(np.linalg.norm(d), 1e-6)
    here = np.array([p.x, p.z])
    span = float(np.linalg.norm(path[j] - here))
    rp = RoadPatch(md, None, center=tuple((here + path[j]) / 2.0), half=max(70.0, span / 2.0 + 35.0))
    rp.gates = [Y.Gate(path[j].copy(), d, 0, 0)]
    rp.fixed_goals = True
    rig = Y.Rig.from_telemetry(t)
    st = Y.RigState(p.x, p.z, p.heading * Y.TAU, t.trailer[0].placement.heading * Y.TAU if rig.has_trailer
                    else p.heading * Y.TAU)
    crig, cst, csteer = contact if contact is not None else (rig, st, t.input_steering)
    c = rp.guess_contact(crig, cst) or Y.contact_point(crig, cst, "truck", csteer, False, rp)
    rp.learn(*c, body=Y.footprint(crig, cst))
    log(f"bypass: obstacle assumed at ({c[0]:.1f},{c[1]:.1f}); target {ahead:.0f} m down the path")
    g = leave_yard(md, None, vehicle, max_attempts=max_attempts, max_hits=max_hits, log=log, ym=rp,
                   goal_in=0.0, tag="bypass", plan_time=25.0)
    return g is not None


def turn_around(md, vehicle, goal_nodes: set, log=print, max_attempts: int = 14) -> bool:
    """The way ahead is blocked (dead end, closed road): manoeuvre (reversing as needed) onto a
    nearby lane - in any direction - from which the goal is still routable."""
    from .yard_exec import leave_yard
    t = vehicle.br.read()
    p = t.placement
    gates = []
    for m in match_pose(md, p.x, p.z, p.heading, radius=45.0, max_angle=math.pi):
        if md.is_blocked(m.item, m.exit_node):
            continue
        pts = np.asarray(m.pts, float)
        if len(pts) < 2:
            continue
        s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(pts, axis=0), axis=1))])
        ahead = min(14.0, max(0.0, s[-1] - 4.0))
        g = np.array([np.interp(ahead, s, pts[:, 0]), np.interp(ahead, s, pts[:, 1])])
        q = np.array([np.interp(ahead + 3, s, pts[:, 0]), np.interp(ahead + 3, s, pts[:, 1])])
        if any(np.linalg.norm(g - o.pos) < 2.0 for o in gates):
            continue
        steps = md.route([(m.exit_node, m.exit_dir, 0.0)], goal_nodes) if m.exit_node not in goal_nodes else [1]
        if not steps:
            continue
        d = (q - g) / max(np.linalg.norm(q - g), 1e-6)
        gates.append(Y.Gate(g, d, m.exit_node, m.exit_dir))
        if len(gates) >= 5:
            break
    if not gates:
        log("turn_around: no routable lane nearby")
        return False
    log(f"turn_around: {len(gates)} routable goals")
    # a turn-around in a junction / roundabout has to use all of the paved area (aprons,
    # islands' edges): weak costs so the search is not flooded
    rp = RoadPatch(md, None, center=(p.x, p.z), off_w=5.0, lane_w=0.5)
    rp.gates = gates
    rp.fixed_goals = True
    g = leave_yard(md, None, vehicle, max_attempts=max_attempts, log=log, ym=rp, goal_in=0.0,
                   tag="turn_around", plan_time=60.0)
    return g is not None


def vehicle_boxes(center, half: float, traffic: bool = True, parked: bool = True) -> list[np.ndarray]:
    """Ground footprints of AI traffic (with trailers) and parked cars around `center`, from the
    ETS2LA memory plugin - car parks are full of them and the map does not know them."""
    try:
        from .ets2la_mem import ETS2LA
        with ETS2LA() as mem:
            vs = (list(mem.traffic() or []) if traffic else []) + (list(mem.parked() or []) if parked else [])
    except Exception:
        return []
    out = []
    for vh in vs:
        for bx in [vh] + list(getattr(vh, "trailers", None) or []):
            if abs(bx.x - center[0]) > half + 10 or abs(bx.z - center[1]) > half + 10:
                continue
            if bx.length < 0.5 or bx.width < 0.5:
                continue
            out.append(np.array(bx.footprint(), float))
    return out


def prefab_rings(md, pf) -> list[tuple[np.ndarray, str, bool]]:
    """The prefab's map polygon rings in world coordinates as (ring, colour, rest surface). A dark (2) or green
    (3) ring is a rest surface when it wholly holds one of the prefab's `hud_parking` trigger polygons
    (`navigate.trigger_polygons`): the game offers sleep only with the whole rig inside that trigger, so the rig
    stands on that surface and crosses the ring to reach it; it is paved, not a solid (§2.3.4, rd68; the reason
    RoadPatch already applies to a dark ring a lane runs through). The flag roadOver cannot decide it: rd61's
    kept gas-station solids carry it too."""
    from matplotlib.path import Path as MplPath
    from .navigate import trigger_polygons
    raw = Y.desc_raw(pf.token) or {"mapPoints": []}
    mp = raw["mapPoints"]
    xf = md.prefab_xform(pf)
    trig = [np.asarray(t, float) for t, _flags in trigger_polygons(md, pf, "hud_parking")]
    out = []
    for ring in Y._rings(mp):
        q = xf(np.array([[mp[i]["x"], mp[i]["y"]] for i in ring], float))
        col = str(mp[ring[0]].get("color"))
        rest = col in ("2", "3") and len(q) >= 3 and any(MplPath(q).contains_points(t).all() for t in trig)
        out.append((q, col, rest))
    return out


def prefab_surfaces(md, pf, building_pad: float = 4.0) -> tuple[list, list, list]:
    """(paved areas, solids, solid pads) of the prefab's map rings, world coordinates: paved are the rings
    that wholly hold a rest trigger (`prefab_rings`, rd68) and the colour 0/1 rings of at least 60 m2 (car
    park surface); dark (2: buildings, painted bays) and green (3: verges with fences / lamp posts) rings are
    solids. RoadPatch then paves a solid that a lane runs through."""
    areas, solids, pads = [], [], []
    for q, col, rest in prefab_rings(md, pf):
        if rest:
            areas.append(q)
        elif col in ("2", "3"):
            solids.append(q)
            # buildings have terraces, stairs, benches around them that the map does not show
            pads.append(building_pad if col == "2" else 0.0)
        elif Y._area(q) >= 60.0:
            areas.append(q)
    return areas, solids, pads


@dataclass(frozen=True)
class LaneEndJoin:
    """rd70 rule 3 as rd72 reads it: the surface joining a lane band's end to a lane-less prefab's paved area.
    Its base is the band's end edge on the node's normal line, from p0 to p1; each line through the base,
    parallel to the node's direction d (into the prefab, the prefab's side of the node line), runs from the base
    until it enters one of the `paved` polygons; a line that never enters adds nothing. Exact per point
    (`contains`); the kept solids are subtracted afterwards, as everywhere."""
    p0: np.ndarray
    p1: np.ndarray
    d: np.ndarray
    paved: tuple

    def _frame(self):
        m = self.p1 - self.p0
        ln = float(np.hypot(*m))
        return m / ln, ln

    def runs(self, s: np.ndarray) -> np.ndarray:
        """The run of each line s (m along the base from p0): the least t >= 0 at which it enters a paved
        polygon, 0 where its base point lies inside one or on its boundary (a crossing at t >= -_ON_TOL: a ring
        edge on the node line, as most lane-less prefabs draw it, lies there to rounding), inf where it enters
        none."""
        from matplotlib.path import Path as MplPath
        from .lanegraph import _ON_TOL
        m, _ln = self._frame()
        s = np.asarray(s, float).reshape(-1)
        out = np.full(len(s), np.inf)
        base = self.p0[None] + s[:, None] * m[None]
        for Q in self.paved:
            Q = np.asarray(Q, float)
            if len(Q) < 3:
                continue
            qs, qt = (Q - self.p0) @ m, (Q - self.p0) @ self.d
            s1, t1, s2, t2 = qs, qt, np.roll(qs, -1), np.roll(qt, -1)
            for k0 in range(0, len(s), 4096):                         # computation: lines per batch
                S = s[k0:k0 + 4096, None]
                cr = ((s1[None] - S) * (s2[None] - S) <= 0.0) & (s1 != s2)[None]
                tc = t1[None] + (S - s1[None]) / np.where(s1 != s2, s2 - s1, 1.0)[None] * (t2 - t1)[None]
                tc = np.where(cr & (tc >= -_ON_TOL), np.maximum(tc, 0.0), np.inf)
                out[k0:k0 + 4096] = np.minimum(out[k0:k0 + 4096], tc.min(axis=1))
            inside = MplPath(Q).contains_points(base)
            out[inside] = 0.0
        return out

    def contains(self, pts: np.ndarray) -> np.ndarray:
        m, ln = self._frame()
        P = np.asarray(pts, float).reshape(-1, 2)
        s, t = (P - self.p0) @ m, (P - self.p0) @ self.d
        ok = (s >= 0.0) & (s <= ln) & (t >= 0.0)
        out = np.zeros(len(P), bool)
        if ok.any():
            L = self.runs(s[ok])
            out[np.nonzero(ok)[0]] = (t[ok] <= L) & np.isfinite(L)        # a line entering none adds nothing
        return out

    def t_max(self) -> float:
        """An upper bound of every finite run: the largest t of the paved boundary within the strip (its
        vertices there and its crossings of the strip's side lines); -inf when none lies there."""
        m, ln = self._frame()
        best = -math.inf
        for Q in self.paved:
            Q = np.asarray(Q, float)
            qs, qt = (Q - self.p0) @ m, (Q - self.p0) @ self.d
            k = (qs >= 0.0) & (qs <= ln) & (qt >= 0.0)
            if k.any():
                best = max(best, float(qt[k].max()))
            s2, t2 = np.roll(qs, -1), np.roll(qt, -1)
            for c in (0.0, ln):
                x = ((qs - c) * (s2 - c) <= 0.0) & (qs != s2)
                if x.any():
                    tt = qt[x] + (c - qs[x]) / (s2[x] - qs[x]) * (t2[x] - qt[x])
                    tt = tt[tt >= 0.0]
                    if len(tt):
                        best = max(best, float(tt.max()))
        return best

    def bbox(self) -> tuple[np.ndarray, np.ndarray]:
        T = max(self.t_max(), 0.0)
        P = np.array([self.p0, self.p1, self.p0 + T * self.d, self.p1 + T * self.d])
        return P.min(axis=0), P.max(axis=0)


def lane_end_joins(md, lanes: list) -> None:
    """rd70 rule 3, read by rd72 (§2.3.4 area mode): a lane band that ends at a node shared with a prefab without
    nav curves (a garage, a rest area, some gas stations) continues along the node's direction into that prefab,
    across the band's width, each line until it enters the prefab's paved area (`prefab_surfaces`); a line that
    enters none adds nothing. The base is the band's end edge on the node's normal line (`LaneLine.ends`, rd72),
    the end segment's side lines at W/2 - e there. Appends a `LaneEndJoin` to the LaneLine's `joins` wherever a
    line enters with a positive run."""
    from .lanegraph import W, lane_graph
    lg = lane_graph(md)
    memo: dict[int, list] = {}
    for w in lanes:
        ref, nodes, e = getattr(w, "ref", None), getattr(w, "nodes", (0, 0)), getattr(w, "e", None)
        ends = getattr(w, "ends", (None, None))
        P = np.asarray(w, float)
        if ref is None or len(P) < 2 or e is None or len(e) != len(P) - 1:
            continue
        d = np.diff(P, axis=0)
        nz = np.nonzero(np.hypot(d[:, 0], d[:, 1]) > 0.0)[0]
        if not len(nz):
            continue
        for end in (0, 1):
            nd, ln = md.nodes.get(nodes[end]), ends[end]
            if nd is None or ln is None:
                continue
            other = nd.bwd if nd.fwd == ref.item else (nd.fwd if nd.bwd == ref.item else 0)
            pf = md.prefabs.get(other)
            if pf is None:
                continue
            paved = memo.get(pf.uid)
            if paved is None:
                dsc = lg.descs.get(pf.token)
                paved = memo[pf.uid] = [] if dsc is not None and len(dsc.cs) else prefab_surfaces(md, pf)[0]
            if not paved:
                continue
            k = int(nz[-1] if end else nz[0])
            u = d[k] / float(np.hypot(*d[k]))
            h = W / 2.0 - float(e[k])
            q, dv = ln
            if h <= 0.0 or not abs(float(u @ dv)) > 0.0:
                continue
            nrm = h * np.array([-u[1], u[0]])
            a = P[k]
            base = [a + sg * nrm + float((q - a - sg * nrm) @ dv) / float(u @ dv) * u for sg in (1.0, -1.0)]
            j = LaneEndJoin(base[0], base[1], np.asarray(dv, float), tuple(np.asarray(x, float) for x in paved))
            if j.t_max() > 0.0:
                w.joins.append(j)


def prefab_patch(md, pf, center, half: float = 80.0, building_pad: float = 4.0, **kw) -> "RoadPatch":
    """RoadPatch around `center` where the prefab's paved map areas (`prefab_surfaces`: car park surface,
    colours 0/1, and a ring that wholly holds a rest trigger, rd68) are drivable as well as the lanes; its dark
    (2: buildings, painted bays) and green (3: verges with fences / lamp posts) rings are obstacles."""
    areas, solids, pads = prefab_surfaces(md, pf, building_pad)
    kw.setdefault("persist_key", f"world:{pf.uid:x}")
    return RoadPatch(md, None, center=center, half=half, areas=areas, solids=solids, solid_pad=pads, **kw)


def parking_patch(md, pf, t, center, half: float = 70.0) -> "RoadPatch":
    """prefab_patch with as much clearance around buildings as the current pose allows."""
    rig = Y.Rig.from_telemetry(t)
    p = t.placement
    st = Y.RigState(p.x, p.z, p.heading * Y.TAU, t.trailer[0].placement.heading * Y.TAU)
    fp = Y.footprint(rig, st)
    for pad in (4.0, 2.5, 1.0, 0.0):
        rp = prefab_patch(md, pf, center=center, half=half, building_pad=pad)
        ij = np.clip(rp.cells(fp), 0, np.array(rp.shape) - 1)
        if not rp.occ[ij[:, 0], ij[:, 1]].any():
            break
    rp.building_pad = pad
    return rp


def paved_prefab_at(md, x: float, z: float, radius: float = 120.0):
    """The rest-area / hotel / car-park prefab (one with a parking trigger) whose paved map area
    contains the point."""
    from matplotlib.path import Path as MplPath
    from .navigate import prefab_triggers
    for uid in md.items_near(x, z, radius):
        pf = md.prefabs.get(uid)
        if pf is None:
            continue
        raw = Y.desc_raw(pf.token)
        if not raw or not raw.get("mapPoints"):
            continue
        if not len(prefab_triggers(md, pf, "hud_parking")):
            continue
        mp = raw["mapPoints"]
        xf = md.prefab_xform(pf)
        for ring in Y._rings(mp):
            if str(mp[ring[0]].get("color")) in ("2", "3"):
                continue
            q = xf(np.array([[mp[i]["x"], mp[i]["y"]] for i in ring], float))
            if Y._area(q) >= 60.0 and MplPath(q).contains_point((x, z)):
                return pf
    return None


def point_poly_dist(pts: np.ndarray, poly: np.ndarray) -> float:
    """Smallest distance from any of `pts` to polygon `poly` (0 if one is inside)."""
    from matplotlib.path import Path as MplPath
    pts = np.asarray(pts, float)
    if MplPath(poly).contains_points(pts).any():
        return 0.0
    best = 1e9
    for i in range(len(poly)):
        q1, q2 = poly[i], poly[(i + 1) % len(poly)]
        d = q2 - q1
        u = np.clip(((pts - q1) @ d) / max(1e-9, float(d @ d)), 0.0, 1.0)
        best = min(best, float(np.min(np.linalg.norm(pts - (q1 + u[:, None] * d), axis=1))))
    return best


def poly_gap(a: np.ndarray, b: np.ndarray) -> float:
    """Smallest distance between two polygons' outlines (0 if they overlap)."""
    from matplotlib.path import Path as MplPath
    if MplPath(b).contains_points(a).any() or MplPath(a).contains_points(b).any():
        return 0.0
    best = 1e9
    for P, Q in ((a, b), (b, a)):
        for i in range(len(Q)):
            q1, q2 = Q[i], Q[(i + 1) % len(Q)]
            d = q2 - q1
            u = np.clip(((P - q1) @ d) / max(1e-9, float(d @ d)), 0.0, 1.0)
            best = min(best, float(np.min(np.linalg.norm(P - (q1 + u[:, None] * d), axis=1))))
    return best


def traffic_gap(vehicle) -> float:
    """Distance from our rig to the nearest AI traffic vehicle (m; large if none / no plugin)."""
    t = vehicle.br.read()
    p = t.placement
    rig = Y.Rig.from_telemetry(t)
    st = Y.RigState(p.x, p.z, p.heading * Y.TAU, t.trailer[0].placement.heading * Y.TAU)
    fp = Y.footprint(rig, st)
    gaps = [poly_gap(fp, b) for b in vehicle_boxes((p.x, p.z), 40.0, traffic=True, parked=False)]
    return min(gaps) if gaps else 1e9
