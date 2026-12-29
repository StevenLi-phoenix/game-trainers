"""Scenario builders: real map sites, scripted traffic, speed-limit schedules.

Each builder returns a `Scenario` (a ready World plus the goal, the nominal lane path and the
scenario's inputs). Builders are named after docs/architecture.md section 6.1 (S1..S13) so the
verification harness (P11) maps onto them directly; other named cases are aliases or
variants of those (see ALIASES).

Where the numbers come from:
  * sites: map data. Coordinates below were found by searching the map (`find_motorway`,
    `find_rural` in this module reproduce the search) or are the recorded rig snapshot's own job
    route (data/sim/rig_snapshot.json: Reims quarry -> Sanbuilders Brussel);
  * speed limits, AI speeds, gaps, timings, decelerations: scenario inputs - explicit keyword
    arguments of each builder, swept over ranges by `SWEEPS`;
  * AI car-following: IDM (Treiber, Hennecke, Helbing, Phys. Rev. E 62, 1805 (2000)); its
    parameters are inputs, default = that paper's reference set (T 1.6 s, s0 2 m, a 0.73 m/s^2,
    b 1.67 m/s^2, delta 4) with v0 = the scenario's traffic speed; b_max default g (tyre friction
    mu <= 1), to be replaced by the E6 maximum when ident provides it;
  * AI vehicle boxes: real ETS2LA records (rig.vehicle_template, data/sim/traffic_snapshot.json);
  * traffic-light positions and interval lengths: the prefab description (`semaphores`); the phase
    order is open fact OF3, so it is an input (`phase_order`);
  * start poses (every builder but S10, whose start is a yard trailer spot): `lane_start_pose`, the rig in
    steady motion along the lane under the builder's nominal pose: rear axle on the lane centre, heading along
    the lane, wheel angle and trailer articulation of the steady circle of the lane's curvature there (rig
    model, rig._steady_theta), so the whole footprint starts inside the lane band
    (tests/sim/test_start_poses.py);
  * signals on every route (architecture.md 6.1 "Signals in the sim", rd34): every builder's world carries
    `MapLights`, so each mapped light the rig approaches is instantiated from its prefab description
    (intervals) with the phase the scenario states (`lights=LightPlan(...)`, default LIGHTS_DEFAULT), and
    is reported within the gathering range `light_range` of the player position (default and lower bound:
    gathering_range_min, built on the identified model's stopping distance from v_truck_max at b_n, see there).
    Each scenario thereby states the feed's R̂ (rd39): `World.feed_range` = light_range - |rear_axle_z|, the
    radius about the rear-axle centre within which every light is reported, exposed to the stack as
    `SimTraffic.feed_range` and recorded in params["feed_range"].
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from ..ets2la_mem import LightState
from ..mapdata import LANE_W, MapData, angdiff
from .clock import SimClock
from .lanegeo import LaneIndex, lane_back, lane_path, through_path
from .rig import vehicle_template
from .traffic import IDM, Agent, Box, Light, Parked, Polyline, Shift, SpeedCmd
from .world import StartPose, World

TAU = 2.0 * math.pi
G = 9.80665                  # m/s^2, standard gravity (b_max default: tyre friction mu <= 1)

# ---------------------------------------------------------------------- sites (map data)
# rig snapshot: the player's rig on the on-ramp of un_1404b, Brussels, job to Sanbuilders
SNAP_POSE = (-19973.943, 2140.068, 0.888877)
SNAP_COMPANY = ("sanbuilders", "brussel")
# 2-lane motorway, 10.5 km of 2-lane motorway lanes ahead (find_motorway(lanes=2), 4.7 km from the snapshot)
MW2 = (-17932.9, 6398.4, 0.2538)
# 3-lane motorway: 2 lanes, +1 lane from an on-ramp at s = 170 m, 3 lanes to an exit taken by the
# right lane at s = 2100 m (prefab 492058369380646919, branch 0 -> 2 from lane 2) (find_motorway(lanes=3))
MW3 = (-17932.7, 6411.5, 0.7557)
MW3_EXIT_PREFAB = 492058369380646919
# rural single-carriageway local road, 3 km with 5 S-bend reversals and 2 junctions (find_rural)
RURAL = (-9822.17, 2819.91, 0.08455)
# snapshot job route features (arclength s along navigate.plan_from_pose from SNAP_POSE)
SNAP_MERGE_PREFAB = 6290937872745824905     # un_1404b at s = 106 (ramp 2 -> 1), lane drop un_1400k at s = 216
SNAP_LIGHT_PREFAB = 6306737617459544065     # un_1404p at s = 440, our branch 0 -> 2 under semaphore 0
SNAP_JUNCTION_PREFAB = 6290937869482656005  # un_14008 at s = 1010: unsignalised, crossing branches from nodes 2, 3

_MD: MapData | None = None
_MG = None


def mapdata() -> MapData:
    global _MD
    if _MD is None:
        _MD = MapData.load()
    return _MD


def mapgeo():
    global _MG
    if _MG is None:
        from .mapgeo import MapGeometry
        _MG = MapGeometry(mapdata())
    return _MG


def idm_ref(v0: float, b_max: float = G) -> IDM:
    """Treiber et al. 2000 reference parameters, desired speed v0 (scenario input)."""
    return IDM(v0=v0, T=1.6, s0=2.0, a=0.73, b=1.67, b_max=b_max, delta=4.0)


@dataclass
class Scenario:
    id: str
    name: str
    world: World
    start: StartPose
    goal_nodes: set
    goal_pose: tuple | None                  # (x, z, yaw) end of the nominal lane path
    goal_polygon: np.ndarray | None = None   # trigger polygon (S11)
    ref_path: np.ndarray | None = None       # nominal lane-centre path (metrics cross-track)
    duration: float = 600.0                  # s, run time limit (input)
    params: dict = field(default_factory=dict)
    expect: dict = field(default_factory=dict)
    triggers: dict = field(default_factory=dict)  # name -> polygon; the report says which holds the whole rig

    def goal_spec(self):
        """contracts.GoalSpec for the new stack."""
        from ..contracts import GoalSpec
        if self.goal_polygon is not None:
            return GoalSpec("trigger", polygon=self.goal_polygon, whole_rig=True)
        return GoalSpec("route_end", pose=self.goal_pose, whole_rig=True)


# ---------------------------------------------------------------------- helpers
def _yaw_of(t) -> float:
    return math.atan2(-t[0], -t[1])


def _heading(t) -> float:
    return (_yaw_of(t) / TAU) % 1.0


def _pose_on(path: np.ndarray, s: float) -> tuple[float, float, float]:
    pl = Polyline(path)
    p, t = pl.at(s)
    return float(p[0]), float(p[1]), _heading(t)


def _plen(p: np.ndarray) -> float:
    return float(np.sum(np.linalg.norm(np.diff(p, axis=0), axis=1)))


def _lane_of(md, x, z, h):
    hit = LaneIndex(md).locate(x, z, h)
    if hit is None:
        raise ValueError(f"no lane at ({x:.1f}, {z:.1f})")
    return hit


def _lane_start(md, site, lane: int | None, length: float, s0: float = 0.0):
    """Lane polyline of `lane` (index from the divider; None = the lane under the site point;
    negative = counted from the outer edge: -1 = the outermost = near-side lane, right in right-hand
    and left in left-hand traffic) and the pose s0 m along it."""
    x, z, h = site
    hit = _lane_of(md, x, z, h)
    if lane is None:
        shift = 0
    else:
        k = lane if lane >= 0 else hit.n_lanes + lane
        shift = k - hit.lane
    path, end = lane_path(md, x, z, h, length + s0, lane_shift=shift, with_end=True)
    _END[id(path)] = end
    return path, _pose_on(path, s0)


_END: dict[int, int] = {}


def _end_nodes(path: np.ndarray) -> set:
    """Exit node of the last map item of a lane path built by _lane_start."""
    return {_END[id(path)]}


def _goal_nodes_at(md, x, z, h) -> set:
    """Graph nodes ending the item under the goal point (exit node in the travel direction)."""
    hit = _lane_of(md, x, z, h)
    if hit.kind == "road":
        r = md.roads[hit.item]
        return {r.b if hit.forward else r.a}
    pf = md.prefabs[hit.item]
    br = md.prefab_branches(pf)[hit.lane][0]
    return {md.prefab_node_uid(pf, br.end)}


def _world(start: StartPose, lon, steer, mass_kg, speed_limit, realtime=False, charged=False, frame=None,
           allow_provisional=False, lights: "LightPlan | None" = None, light_range: float | None = None,
           no_lights: bool = False) -> World:
    """The scenario's world. Signals (rd34): the mapped lights with the phase `lights` (None: LIGHTS_DEFAULT),
    reported within `light_range` m of the player (None: gathering_range_min; a smaller value is an error).
    `no_lights=True` places none (a test of the unobserved-signal rule only: every signalised stop line is
    then closed, architecture.md 2.4.2)."""
    clock = SimClock(realtime=realtime, charged=charged, **({"frame": frame} if frame else {}))
    w = World(start, clock=clock, md=mapdata(), mapgeo=mapgeo(), lon=lon, steer=steer, mass_kg=mass_kg,
              speed_limit=speed_limit, allow_provisional=allow_provisional)
    r_min = gathering_range_min(w)
    if light_range is None:
        light_range = r_min
    elif not float(light_range) >= r_min:
        raise ValueError(f"light_range {light_range} m is below the stopping distance bound {r_min:.1f} m "
                         "(architecture.md 6.1 'Signals in the sim')")
    w.semaphore_range = float(light_range)
    if not no_lights:
        w.traffic.map_lights = MapLights(w.md, LIGHTS_DEFAULT if lights is None else lights, w.semaphore_range)
    return w


def _limit_schedule(world: World, sched: list[tuple[float, float]]) -> None:
    """nav_speed_limit by distance driven: [(from_m, m/s), ...] (scenario input)."""
    sched = sorted(sched)

    def fn(w):
        d = w.plant.s.odometer
        v = sched[0][1]
        for s0, lim in sched:
            if d >= s0:
                v = lim
        return v
    world.speed_limit_fn = fn


def vehicle(aid: int, path: np.ndarray, s: float, v: float, idm: IDM, kind: str = "car", **kw) -> Agent:
    tpl = vehicle_template(kind)
    body = Box(tpl["width"], tpl["height"], tpl["length"])
    trailers = [Box(t["width"], t["height"], t["length"], t["offset"]) for t in tpl["trailers"]]
    return Agent(aid, Polyline(path), s, v, idm, body, trailers, **kw)


def _rig_front_s(world: World, pl: Polyline) -> float:
    """Arclength on `pl` of the rig's front (tractor front at the current pose)."""
    return pl.project(world.plant.truck_point(0.0, world.geom.body.tractor_front))[0]


def _rig_rear_s(world: World, pl: Polyline) -> float:
    """Arclength on `pl` of the rig's rear (trailer rear, or tractor rear without a trailer)."""
    from .plant import fwd
    b, st = world.geom.body, world.plant.s
    if b.has_trailer:
        q = world.plant.trailer_origin() - fwd(st.at) * b.trailer_rear
    else:
        q = world.plant.truck_point(0.0, b.tractor_rear)
    return pl.project(q)[0]


def _snap_plan(pose: tuple | None = None):
    """navigate.plan_from_pose to the snapshot job's company from `pose` (x, z, heading; default SNAP_POSE)."""
    from .. import navigate as nv
    md = mapdata()
    x, z, h = SNAP_POSE if pose is None else pose
    goal = nv.company_goal_nodes(md, md.company_nodes(*SNAP_COMPANY))
    plan = nv.plan_from_pose(md, x, z, h, goal, "dst")
    if plan is None:
        raise RuntimeError("no route from the snapshot pose to the snapshot job's company")
    return plan, goal


def _route_from(path: np.ndarray, s_start: float, length: float) -> tuple[np.ndarray, tuple]:
    pl = Polyline(path)
    s1 = min(s_start + length, float(pl.s[-1]))
    k0, k1 = int(np.searchsorted(pl.s, s_start)), int(np.searchsorted(pl.s, s1))
    sub = path[k0:k1 + 1]
    return sub, _pose_on(path, s1)


# ---------------------------------------------------------------------- start pose on a lane (rig model)
class StartCurvatureUndefined(ValueError):
    """No steady start at a pose: the lane's curvature at the rear axle is not given by one map item
    (lane_frame_at None), or the rig has no steady circle of that curvature. `item_end`: the end point of
    the rear axle's map-item lane (where a builder may move its start to the next item), or None."""

    def __init__(self, msg: str, item_end: np.ndarray | None = None) -> None:
        super().__init__(msg)
        self.item_end = item_end


def lane_frame_at(line: np.ndarray, s: float) -> tuple[np.ndarray, float, float] | None:
    """(point, SCS yaw, signed curvature 1/m) of one map item's lane polyline at arclength s; curvature + = left,
    the sign of the rig's yaw rate and wheel angle. The polyline samples one map curve (mapdata / lanegraph); at
    an interior vertex the yaw is its bisector (the mean of its two chords' yaws, the direction the lane frame's
    vertex normal is perpendicular to, lanegraph.LaneFrame) and the curvature is the turn between the chords
    over their mean length; between two interior vertices both are linear in s and the point is on the chord.
    None on the item's first or last chord: an end vertex has a chord on one side only, and the neighbouring
    item meets it with a common point and tangent (map items join at nodes) but in general another curvature,
    so this item alone does not give the curvature there."""
    pl = Polyline(line)
    v = pl.p
    n = len(v)
    if n < 4 or not 0.0 <= s <= pl.length:
        return None
    k = int(np.clip(np.searchsorted(pl.s, s, side="right") - 1, 0, n - 2))
    if not 1 <= k <= n - 3:
        return None
    d = np.diff(v, axis=0)
    ln = np.hypot(d[:, 0], d[:, 1])
    cy = np.arctan2(-d[:, 0], -d[:, 1])                      # chord yaw (forward = (-sin, -cos))
    turn = (np.diff(cy) + math.pi) % TAU - math.pi           # turn[i - 1]: at vertex i (1 .. n-2)
    kv = turn / (0.5 * (ln[:-1] + ln[1:]))
    u = (s - pl.s[k]) / ln[k]
    y0 = cy[k - 1] + 0.5 * turn[k - 1]                       # bisector yaws of vertices k, k + 1
    y1 = cy[k] + 0.5 * turn[k]
    yaw = y0 + u * ((y1 - y0 + math.pi) % TAU - math.pi)
    return v[k] + u * d[k], float(yaw), float(kv[k - 1] + (kv[k] - kv[k - 1]) * u)


def steer_model(steer=None):
    """The steering model the world's plant gets: `steer`, or ident.load_steering() as World loads it."""
    if steer is not None:
        return steer
    from .. import ident
    return ident.load_steering()


def plant_yaw_length(steer, v: float) -> float:
    """L of the sim plant's yaw rate v tan(delta) / L at speed |v| (sim/plant.py Plant: the E3 yaw gain
    SteeringModel.L_eff(|v|) when the steering model's kinematic fit is identified, else the snapshot
    wheelbase)."""
    from .rig import load_rig
    if not getattr(steer, "kinematic_provisional", True) and callable(getattr(steer, "L_eff", None)):
        return float(steer.L_eff(abs(float(v))))
    return float(load_rig()[2].wheelbase)


_MODEL_GEOM: list = []
_LI: dict = {}


def model_geometry():
    """The rig model's geometry (contracts.RigGeometry, rig.geometry_from_telemetry) of the rig snapshot the
    sim plant is built from: its `a` and `L2` are the plant's hitch_offset and trailer_wheelbase."""
    if not _MODEL_GEOM:
        from .. import rig as RIG
        from .rig import _configs, load_rig
        tmpl = load_rig()[1]
        _MODEL_GEOM.append(RIG.geometry_from_telemetry(tmpl, _configs(tmpl)))
    return _MODEL_GEOM[0]


def _lane_index(md) -> LaneIndex:
    if id(md) not in _LI:
        _LI[id(md)] = LaneIndex(md)
    return _LI[id(md)]


def lane_start_pose(md, x: float, z: float, h: float, v: float = 0.0, steer=None, **kw) -> StartPose:
    """The rig in steady motion along the lane under the pose (x, z, h) (player placement origin, heading
    fraction) at speed v: every number from the map lane, the rig model and the scenario's v.
      * Reference point: the rear-axle centre (the point without lateral slip from which the rig model's
        lengths are measured, rig.py), the pose's rear axle (origin - fwd * rear_axle_z, snapshot geometry)
        projected onto the centreline of the lane under it (LaneIndex: the map item's lane polyline, the
        polylines lane_path / lane_back join) -> lateral offset 0, heading = the lane tangent there
        (lane_frame_at); the origin = that point + fwd * rear_axle_z.
      * kappa = the curvature of that item lane at the rear axle (lane_frame_at).
      * Wheel angle delta = atan(L kappa), L = plant_yaw_length(steer, v): the plant's yaw rate v tan(delta) / L
        is then the lane's v kappa, the rear axle on the circle R1 = L / tan|delta| = 1 / |kappa|.
      * Trailer: the steady articulation on that circle, rig._steady_theta(delta, L, model_geometry())
        (L2 = R1 sin(theta) - a cos(theta)), trailer yaw = yaw - theta (the plant's articulation is
        wrap(a - at)); kappa = 0: in line.
    StartCurvatureUndefined where lane_frame_at is None (the rear axle on an end chord of its item), the rig has no
    steady circle (_steady_theta None) or the wheel angle exceeds the steering model's max_delta. `kw`: the
    other StartPose fields (gear, parking_brake, engine)."""
    from .. import rig as RIG
    from .plant import fwd
    from .rig import load_rig
    g = load_rig()[2]
    steer = steer_model(steer)
    rear = np.array([x, z], float) - fwd(h * TAU) * g.rear_axle_z
    li = _lane_index(md)
    hit = li.locate(float(rear[0]), float(rear[1]), h)
    if hit is None:
        raise ValueError(f"no lane under the rear axle ({rear[0]:.1f}, {rear[1]:.1f})")
    line = li.lane_line(hit)
    pl = Polyline(line)
    s_r, _ = pl.project(rear)
    got = lane_frame_at(line, s_r)
    where = f"{hit.kind} {hit.item} lane {hit.lane} at s {s_r:.2f} of {pl.length:.2f} m"
    if got is None:
        raise StartCurvatureUndefined(f"lane curvature undefined at the rear axle ({where}: an end chord of "
                                      "the item)", item_end=pl.p[-1].copy())
    p, yaw, kappa = got
    L = plant_yaw_length(steer, v)
    delta = math.atan(L * kappa)
    md_max = getattr(steer, "max_delta", None)
    if md_max is not None and abs(delta) > float(md_max):
        raise StartCurvatureUndefined(f"steady wheel angle {delta:.4f} rad beyond max_delta {md_max} ({where})",
                                      item_end=pl.p[-1].copy())
    mg = model_geometry()
    theta = 0.0
    if mg.L2 is not None and kappa != 0.0:
        theta = RIG._steady_theta(delta, L, mg)
        if theta is None:
            raise StartCurvatureUndefined(f"no steady trailer circle at kappa {kappa:.5f} 1/m ({where})",
                                          item_end=pl.p[-1].copy())
    o = p + fwd(yaw) * g.rear_axle_z
    return StartPose(float(o[0]), float(o[1]), (yaw / TAU) % 1.0, v=v,
                     trailer_heading=((yaw - theta) / TAU) % 1.0, delta=float(delta), **kw)


def _start_on(md, path: np.ndarray, s: float, v: float, steer, **kw) -> StartPose:
    """lane_start_pose at the origin pose `s` m along the lane polyline `path`."""
    x, z, h = _pose_on(path, s)
    return lane_start_pose(md, x, z, h, v=v, steer=steer, **kw)


def _whole_rig_start(md, path: np.ndarray, s_max: float, v: float, steer) -> tuple[StartPose, float]:
    """(start, origin arclength) of a rig starting wholly on `path` at its beginning: origin _rig_length() m
    along it (trailer rear at the path start), at most s_max. Where the curvature at the rear axle is
    undefined there (StartCurvatureUndefined: an item joint), the rig starts wholly on the next map item of
    the path instead: trailer rear at the end of the rear axle's item, origin _rig_length() m past it."""
    s_min = 0.0
    while True:
        s = min(s_min + _rig_length(), s_max)
        try:
            return _start_on(md, path, s, v, steer), s
        except StartCurvatureUndefined as e:
            if e.item_end is None:
                raise
            s_next = Polyline(path).project(e.item_end)[0]
            if not s_next > s_min or s_next + _rig_length() > s_max:
                raise
            s_min = s_next


# ---------------------------------------------------------------------- S1
def s1_free_motorway(lon=None, steer=None, mass_kg=None, length: float = 10000.0,
                     limits_kmh: tuple = (80.0, 90.0, 60.0), v0: float = 0.0, lane: int = -1,
                     duration: float = 1200.0, **wkw) -> Scenario:
    """Free 2-lane motorway, `length` m, the posted limit stepping through `limits_kmh` in equal
    thirds of the distance (inputs). Start in the right lane (keep right) at v0."""
    md = mapdata()
    path, (x, z, h) = _lane_start(md, MW2, lane, length)
    steer = steer_model(steer)
    start = lane_start_pose(md, x, z, h, v=v0, steer=steer)
    sched = [(i * length / len(limits_kmh), lim / 3.6) for i, lim in enumerate(limits_kmh)]
    w = _world(start, lon, steer, mass_kg, sched[0][1], **wkw)
    _limit_schedule(w, sched)
    gx, gz, gh = _pose_on(path, _plen(path))
    return Scenario("S1", "free motorway", w, start, _end_nodes(path), (gx, gz, gh * TAU),
                    ref_path=path, duration=duration,
                    params={"length": length, "limits_kmh": limits_kmh, "v0": v0, "lane": lane},
                    expect={"lane_changes": 0})


# ---------------------------------------------------------------------- S2
def s2_rural(lon=None, steer=None, mass_kg=None, length: float = 3000.0, limit_kmh: float = 80.0,
             v0: float = 0.0, duration: float = 600.0, **wkw) -> Scenario:
    """Rural single-carriageway road with S-bends and junctions (real map), constant posted limit."""
    md = mapdata()
    path, (x, z, h) = _lane_start(md, RURAL, None, length)
    steer = steer_model(steer)
    start = lane_start_pose(md, x, z, h, v=v0, steer=steer)
    w = _world(start, lon, steer, mass_kg, limit_kmh / 3.6, **wkw)
    gx, gz, gh = _pose_on(path, _plen(path))
    return Scenario("S2", "rural road, S-bends and junctions", w, start, _end_nodes(path),
                    (gx, gz, gh * TAU), ref_path=path, duration=duration,
                    params={"length": length, "limit_kmh": limit_kmh, "v0": v0})


# ---------------------------------------------------------------------- S3 / stopped lead
def s3_lead_brakes(lon=None, steer=None, mass_kg=None, lead_decel: float = G, v: float = 80.0 / 3.6,
                   gap: float = 60.0, t_brake: float = 20.0, lead_kind: str = "car", stopped: bool = False,
                   limit_kmh: float = 80.0, length: float = 3000.0, duration: float = 120.0, **wkw) -> Scenario:
    """Lead vehicle `gap` m ahead in our lane, both at `v`; at `t_brake` it brakes to a stop at
    `lead_decel` (architecture.md S3: the E6 maximum AI deceleration; input until E6 exists).
    stopped=True: the lead stands still in the lane from the start ("stopped lead")."""
    md = mapdata()
    path, (x, z, h) = _lane_start(md, MW2, -1, length)
    steer = steer_model(steer)
    start = lane_start_pose(md, x, z, h, v=0.0 if stopped else v, steer=steer)
    w = _world(start, lon, steer, mass_kg, limit_kmh / 3.6, **wkw)
    pl = Polyline(path)
    s_front = _rig_front_s(w, pl)
    tpl = vehicle_template(lead_kind)
    ag = vehicle(1, path, s_front + gap + tpl["length"] / 2.0, 0.0 if stopped else v, idm_ref(v), lead_kind,
                 stopped=stopped)
    if not stopped:
        ag.speed_cmds.append(SpeedCmd(v=0.0, rate=lead_decel, t0=w.clock.now() + t_brake))
        ag.t_free = None
    w.traffic.add(ag)
    gx, gz, gh = _pose_on(path, _plen(path))
    return Scenario("S3" if not stopped else "S3b", "lead brakes" if not stopped else "stopped lead", w, start,
                    _end_nodes(path), (gx, gz, gh * TAU), ref_path=path, duration=duration,
                    params={"lead_decel": lead_decel, "v": v, "gap": gap, "t_brake": t_brake, "lead_kind": lead_kind,
                            "stopped": stopped, "limit_kmh": limit_kmh},
                    expect={"collisions": 0})


# ---------------------------------------------------------------------- S4 / S5 / lane-change neighbours
def _mw3(md, length_after_exit: float):
    """MW3 site: (left-lane path from the start pose 100 m into the 2-lane section, start pose,
    middle-lane path (the right lane of the 2-lane section, the middle one after the on-ramp gain),
    right-lane path of the 3-lane section, arclength of the exit on it, path through the exit)."""
    left, (x, z, h) = _lane_start(md, MW3, 0, 2600.0, s0=100.0)
    mid, _ = _lane_start(md, MW3, 1, 2700.0)
    x3, z3, h3 = _pose_on(left, 330.0)                  # on the 3-lane section (s = 430 from MW3)
    right3, _ = _lane_start(md, (x3, z3, h3), 2, 2200.0)
    pf = md.prefabs[MW3_EXIT_PREFAB]
    exit_w = next(w2 for b, w2 in md.prefab_branches(pf) if b.start == 0 and b.end == 2)
    s_exit, _ = Polyline(right3).project(exit_w[0])
    exit_path, end = lane_path(md, float(exit_w[0][0]), float(exit_w[0][1]), _heading(exit_w[1] - exit_w[0]),
                               length_after_exit, with_end=True)
    _END[id(exit_path)] = end
    return left, (x, z, h), mid, right3, s_exit, exit_path


def s4_exit_3lane(lon=None, steer=None, mass_kg=None, v0: float = 80.0 / 3.6, limit_kmh: float = 80.0,
                  right_gap: float = 30.0, right_v: float = 70.0 / 3.6, mid_gap: float | None = None,
                  mid_v: float = 80.0 / 3.6, after_exit: float = 300.0, duration: float = 300.0, **wkw) -> Scenario:
    """Required exit ~2 km ahead on a 3-lane motorway, starting in the left lane; the right lane
    carries a platoon (bumper gap `right_gap`, speed `right_v`, inputs); optional middle-lane platoon.
    The exit needs two lane changes to the right (topological minimum)."""
    md = mapdata()
    left, (x, z, h), mid, right3, s_exit, exit_path = _mw3(md, after_exit)
    steer = steer_model(steer)
    start = lane_start_pose(md, x, z, h, v=v0, steer=steer)
    w = _world(start, lon, steer, mass_kg, limit_kmh / 3.6, **wkw)
    aid = 1
    car = vehicle_template("car")
    k = 0
    s = car["length"] / 2.0
    while s < s_exit:                      # the platoon fills the right lane up to the exit
        w.traffic.add(vehicle(aid, right3, s, right_v, idm_ref(right_v), "car"))
        aid += 1
        s += car["length"] + right_gap
        k += 1
    if mid_gap is not None:
        pl = Polyline(mid)
        s = _rig_front_s(w, pl) + mid_gap + car["length"] / 2.0
        while s < pl.s[-1]:
            w.traffic.add(vehicle(aid, mid, s, mid_v, idm_ref(mid_v), "car"))
            aid += 1
            s += car["length"] + mid_gap
    gx, gz, gh = _pose_on(exit_path, _plen(exit_path))
    return Scenario("S4", "exit from a 3-lane motorway, dense right lane", w, start, _end_nodes(exit_path),
                    (gx, gz, gh * TAU), ref_path=None, duration=duration,
                    params={"v0": v0, "limit_kmh": limit_kmh, "right_gap": right_gap, "right_v": right_v,
                            "mid_gap": mid_gap, "mid_v": mid_v, "right_platoon": k},
                    expect={"lane_changes_min": 2, "exit_s_m": round(s_exit, 1)})


def _blinker_toward(side: str):
    def trig(world, agent):
        return bool(world.lblinker if side == "left" else world.rblinker)
    return trig


def s5_gap_closes(lon=None, steer=None, mass_kg=None, v0: float = 80.0 / 3.6, limit_kmh: float = 80.0,
                  rear_gap: float = 60.0, rear_v: float = 80.0 / 3.6, rear_v_target: float = 120.0 / 3.6,
                  rear_accel: float = 3.0, duration: float = 300.0, **wkw) -> Scenario:
    """S4's site without the platoon: a car `rear_gap` m behind in the middle lane (the target of
    our first lane change) accelerates at `rear_accel` toward `rear_v_target` as soon as our right
    indicator comes on, so the gap disappears during the signal phase (inputs)."""
    md = mapdata()
    left, (x, z, h), mid, right3, s_exit, exit_path = _mw3(md, 300.0)
    steer = steer_model(steer)
    start = lane_start_pose(md, x, z, h, v=v0, steer=steer)
    w = _world(start, lon, steer, mass_kg, limit_kmh / 3.6, **wkw)
    pl = Polyline(mid)
    car = vehicle_template("car")
    rear_s = _rig_rear_s(w, pl) - rear_gap - car["length"] / 2.0
    if rear_s < car["length"] / 2.0:
        raise ValueError("rear_gap reaches before the start of the middle-lane path")
    ag = vehicle(1, mid, rear_s, rear_v, idm_ref(rear_v), "car")
    ag.speed_cmds.append(SpeedCmd(v=rear_v_target, rate=rear_accel, trigger=_blinker_toward("right")))
    w.traffic.add(ag)
    gx, gz, gh = _pose_on(exit_path, _plen(exit_path))
    return Scenario("S5", "gap closes during the signal phase", w, start, _end_nodes(exit_path),
                    (gx, gz, gh * TAU), duration=duration,
                    params={"v0": v0, "rear_gap": rear_gap, "rear_v": rear_v, "rear_v_target": rear_v_target,
                            "rear_accel": rear_accel, "limit_kmh": limit_kmh})


def lane_change_neighbour(lon=None, steer=None, mass_kg=None, where: str = "alongside", v0: float = 80.0 / 3.6,
                          other_v: float = 80.0 / 3.6, offset: float = 0.0, limit_kmh: float = 80.0,
                          duration: float = 300.0, **wkw) -> Scenario:
    """"Car in the target lane alongside / behind during our lane change": S4's site,
    a car in the middle lane, its centre `offset` m from the truck origin along the lane
    (alongside: 0; behind: negative), at `other_v`."""
    md = mapdata()
    left, (x, z, h), mid, right3, s_exit, exit_path = _mw3(md, 300.0)
    steer = steer_model(steer)
    start = lane_start_pose(md, x, z, h, v=v0, steer=steer)
    w = _world(start, lon, steer, mass_kg, limit_kmh / 3.6, **wkw)
    pl = Polyline(mid)
    s_me = pl.project(np.array([start.x, start.z]))[0]
    w.traffic.add(vehicle(1, mid, max(5.0, s_me + offset), other_v, idm_ref(other_v), "car"))
    gx, gz, gh = _pose_on(exit_path, _plen(exit_path))
    return Scenario("LC-" + where, f"car in the target lane {where}", w, start, _end_nodes(exit_path),
                    (gx, gz, gh * TAU), duration=duration,
                    params={"where": where, "v0": v0, "other_v": other_v, "offset": offset, "limit_kmh": limit_kmh})


# ---------------------------------------------------------------------- S6 merge
def s6_onramp_merge(lon=None, steer=None, mass_kg=None, main_v: float = 50.0 / 3.6, main_gap: float = 25.0,
                    main_lanes: tuple = (1,), offset: float = 0.0, limit_kmh: float | None = None,
                    duration: float = 120.0, **wkw) -> Scenario:
    """The rig snapshot's own situation: on the on-ramp of un_1404b (Brussels), whose lane ends in
    the lane drop of un_1400k 110 m later; main-road platoons in `main_lanes` (index from the
    divider) at `main_v` with bumper gap `main_gap`, phase `offset` m (inputs).
    Start: the snapshot pose SNAP_POSE on its lane (lane_start_pose: its rear axle projected onto the centre of
    the lane under it, heading along the lane, steady wheel angle and articulation), standing; the measured
    pose's rear axle stands 1.6 m right of that lane's centre, its heading 8 degrees right of the lane's, so
    the tractor's front-right corner reaches 1.3 m past the lane's right edge into the lane beside it; the
    scenario is the merge, not a start across two lanes. The nominal path is the snapshot job's route planned
    from that start."""
    md = mapdata()
    steer = steer_model(steer)
    start = lane_start_pose(md, *SNAP_POSE, v=0.0, steer=steer)
    plan, goal = _snap_plan((start.x, start.z, start.heading))
    w = _world(start, lon, steer, mass_kg, None if limit_kmh is None else limit_kmh / 3.6, **wkw)
    pf = md.prefabs[SNAP_MERGE_PREFAB]
    car = vehicle_template("car")
    aid = 1
    for b, w2 in md.prefab_branches(pf):
        if b.start != 0 or b.lane not in main_lanes:
            continue
        p0, t0 = w2[0], w2[1] - w2[0]
        path, s_at = through_path(md, float(p0[0]), float(p0[1]), _heading(t0), 300.0, 600.0)
        s = offset % (car["length"] + main_gap)
        while s < s_at + 100.0:
            w.traffic.add(vehicle(aid, path, s, main_v, idm_ref(main_v), "car"))
            aid += 1
            s += car["length"] + main_gap
    sub, gp = _route_from(plan.path, 0.0, 600.0)
    return Scenario("S6", "on-ramp merge into traffic", w, start, _goal_nodes_at(md, gp[0], gp[1], gp[2]),
                    (gp[0], gp[1], gp[2] * TAU), ref_path=sub, duration=duration,
                    params={"main_v": main_v, "main_gap": main_gap, "main_lanes": main_lanes, "offset": offset})


# ---------------------------------------------------------------------- S7 / cut-in
def s7_slow_truck(lon=None, steer=None, mass_kg=None, v0: float = 80.0 / 3.6, truck_v: float = 60.0 / 3.6,
                  gap: float = 150.0, limit_kmh: float = 80.0, length: float = 5000.0, duration: float = 400.0,
                  **wkw) -> Scenario:
    """Slow truck `gap` m ahead in the right lane of the 2-lane motorway at `truck_v` (inputs)."""
    md = mapdata()
    path, (x, z, h) = _lane_start(md, MW2, -1, length)
    steer = steer_model(steer)
    start = lane_start_pose(md, x, z, h, v=v0, steer=steer)
    w = _world(start, lon, steer, mass_kg, limit_kmh / 3.6, **wkw)
    pl = Polyline(path)
    tpl = vehicle_template("truck")
    w.traffic.add(vehicle(1, path, _rig_front_s(w, pl) + gap + tpl["length"] / 2.0, truck_v, idm_ref(truck_v), "truck"))
    gx, gz, gh = _pose_on(path, _plen(path))
    return Scenario("S7", "slow truck ahead, 2-lane motorway", w, start, _end_nodes(path),
                    (gx, gz, gh * TAU), ref_path=path, duration=duration,
                    params={"v0": v0, "truck_v": truck_v, "gap": gap, "limit_kmh": limit_kmh})


def cut_in(lon=None, steer=None, mass_kg=None, v0: float = 80.0 / 3.6, other_v: float = 75.0 / 3.6,
           start_ahead: float = 40.0, cut_gap: float = 20.0, cut_duration: float = 3.0, limit_kmh: float = 80.0,
           length: float = 3000.0, duration: float = 200.0, **wkw) -> Scenario:
    """A car in the left lane `start_ahead` m ahead of our front moves into our lane (quintic
    lateral profile over `cut_duration`) when its rear is `cut_gap` m ahead of our front (inputs)."""
    md = mapdata()
    path, (x, z, h) = _lane_start(md, MW2, -1, length)
    left, _ = _lane_start(md, MW2, 0, length)
    steer = steer_model(steer)
    start = lane_start_pose(md, x, z, h, v=v0, steer=steer)
    w = _world(start, lon, steer, mass_kg, limit_kmh / 3.6, **wkw)
    pl_me, pl_l = Polyline(path), Polyline(left)
    car = vehicle_template("car")
    s0 = pl_l.project(w.plant.truck_point(0.0, w.geom.body.tractor_front))[0] + start_ahead + car["length"] / 2.0
    ag = vehicle(1, left, s0, other_v, idm_ref(other_v), "car")

    def trig(world, a, pl=pl_me, half=car["length"] / 2.0):
        front = world.plant.truck_point(0.0, world.geom.body.tractor_front)
        s_front = pl.project(front)[0]
        s_ag = pl.project(a.pos)[0] if a.pos is not None else 1e9
        return s_ag - half - s_front <= cut_gap
    ag.shifts.append(Shift(pl_me, cut_duration, trigger=trig))
    w.traffic.add(ag)
    gx, gz, gh = _pose_on(path, _plen(path))
    return Scenario("CUT-IN", "cut-in ahead", w, start, _end_nodes(path), (gx, gz, gh * TAU),
                    ref_path=path, duration=duration,
                    params={"v0": v0, "other_v": other_v, "start_ahead": start_ahead, "cut_gap": cut_gap,
                            "cut_duration": cut_duration, "limit_kmh": limit_kmh})


# ---------------------------------------------------------------------- S8 lights
PHASES_DEFAULT = ("green", "orange_to_red", "red", "orange_to_green")   # OF3: order unconfirmed (input)
_PHASE = {"green": LightState.GREEN, "orange_to_red": LightState.ORANGE_TO_RED, "red": LightState.RED,
          "orange_to_green": LightState.ORANGE_TO_GREEN}


@dataclass
class LightPlan:
    """The phase of the mapped lights (architecture.md 6.1 "Signals in the sim", rd34; a scenario input): at clock
    time 0 every signalised prefab's lowest-id light is `t_into` s into `state` of `phase_order` (OF3: the
    order is unconfirmed); its minor-road and major-road lights run in opposite phases (`plan_offsets`, as
    S8). The phase lengths are the prefab's `intervals`. `at`: {prefab uid: (state, t_into)} for single
    prefabs."""
    state: str = "green"
    t_into: float = 0.0
    phase_order: tuple = PHASES_DEFAULT
    at: dict = field(default_factory=dict)

    def of(self, uid: int) -> tuple[str, float]:
        st, ti = self.at.get(uid, (self.state, self.t_into))
        return str(st), float(ti)

    def describe(self) -> dict:
        return {"state": self.state, "t_into": self.t_into, "phase_order": list(self.phase_order),
                "at": {str(k): list(v) for k, v in self.at.items()}}


LIGHTS_DEFAULT = LightPlan()        # every mapped light starts its green phase at t = 0 (input)


def phase_offset(light: Light, state: str, t_into: float, phase_order=PHASES_DEFAULT) -> float:
    """Light.t_offset that puts `light` `t_into` s into phase `state` at clock time 0."""
    t = 0.0
    for name, (_, d) in zip(phase_order, light.phases):
        if name == state:
            return t + float(t_into)
        t += float(d)
    raise ValueError(f"phase {state!r} is not in the light's phases {list(phase_order)[:len(light.phases)]}")


# prefab description semaphore `type` (map data): TrafficLightMinor 3, TrafficLightMajor 4 (truckermudgeon/maps
# packages/libs/map/constants.ts TrafficSemaphoreType, the parser data/map comes from, docs/MAPDATA.md)
SEM_MINOR, SEM_MAJOR = 3, 4


def plan_offsets(lights: list[Light], state: str, t_into: float, phase_order=PHASES_DEFAULT,
                 ref: Light | None = None) -> float:
    """Set Light.t_offset of one prefab's lights from the scenario's stated phase; returns the reference's.

    The reference (`ref`; default the lowest id, the group a scenario's phase names: S8's and S11's own) is
    `t_into` s into `state` at clock time 0. Phases belong to signal groups (`Light.id`, the record id every
    model of the group carries; all its models share one offset). The description marks the models
    minor-road (type 3) or major-road (type 4); a group's type is the one of the two its models carry
    (`group_types`). The two types run in opposite phases, half the reference's cycle (the sum of its
    intervals) apart, so the minor and major approaches are never green together (for intervals with red >=
    green + amber + red-amber: 81 of the 84 descriptions with both types). A group of the reference's type,
    or of no minor/major type (none, or both), runs with the reference; with a reference group of neither
    type, the major groups do. The game's own profile timings are an open fact (notes.md Limitations, "Light
    phases"): this is the scenario's stated model."""
    ref = ref if ref is not None else min(lights, key=lambda lt: lt.id)
    off = phase_offset(ref, state, t_into, phase_order)
    half = 0.5 * sum(float(d) for _, d in ref.phases)
    gt = group_types(lights)
    own = gt.get(ref.key) if gt.get(ref.key) in (SEM_MINOR, SEM_MAJOR) else SEM_MAJOR
    opposite = SEM_MAJOR if own == SEM_MINOR else SEM_MINOR
    for lt in lights:
        lt.t_offset = off + half if gt.get(lt.key) == opposite else off
    return off


def group_types(lights: list[Light]) -> dict:
    """{Light.key (prefab uid, group id): SEM_MINOR / SEM_MAJOR / None}: the minor/major type the group's
    models carry; None where they carry neither or both (7 groups of the map carry both)."""
    seen: dict = {}
    for lt in lights:
        seen.setdefault(lt.key, set())
        if lt.desc_type in (SEM_MINOR, SEM_MAJOR):
            seen[lt.key].add(lt.desc_type)
    return {k: (next(iter(v)) if len(v) == 1 else None) for k, v in seen.items()}


def gathering_range_min(world: World) -> float:
    """Lower bound of the sim's semaphore gathering range `World.semaphore_range` (horizontal, about the player
    position; architecture.md 6.1 "Signals in the sim", rd34, rd39): feed_range_min + |rear_axle_z|, so the feed's
    R̂ = World.feed_range = semaphore_range - |rear_axle_z| is at least feed_range_min."""
    return feed_range_min(world) + abs(float(world.geom.rear_axle_z))


def feed_range_min(world: World) -> float:
    """Lower bound of the scenario's R̂ (`World.feed_range`, about the rear-axle centre; architecture.md 6.1 "Signals
    in the sim", rd39): with R̂ at least this, the report distance the stack derives, D_g(L) = R̂ -
    tractor_front - d_light(L) (architecture.md 2.4.2), is at least the normal stopping distance D for every mapped
    stop line, so a light is reported before the rig must decide on it and the report test never binds.
    Derived, none chosen:
      * D = rules.full_stop_distance(v_truck_max, b_n, t_fix), the executor's normal-level stop (drive_leg's
        `_s_reach`, the 2.3.6 T_stop model): b_n = actions.normal_decel(v_truck_max, m, 0, lon, R79) of the
        plant's identified longitudinal model and mass (the R79 cap a_rear binds: the identified b_max at
        v_truck_max exceeds it down to a 20 % downhill grade), t_fix = brake delay + brake lag + t_d (the
        identified steering delay) + dt = decision_step(T_LOOP, t_d);
      * + tractor_front, the stack's (`stack_tractor_front`: from the rear axle to the body front), since the
        stop is the front's;
      * + the largest distance from a mapped light to a stop line it governs (light_line_max, map data), the
        largest d_light(L), since a light is gathered at its model origin and decided at its line."""
    from .. import actions as ACT
    from ..contracts import LegalLimits, R79Limits
    from ..executor import T_LOOP
    from ..rules import full_stop_distance
    lon, steer = world.plant.lon, world.plant.st_model
    v = float(LegalLimits().v_truck_max)
    b_n = ACT.normal_decel(v, world.plant.mass, 0.0, lon, R79Limits())
    t_d = float(getattr(steer, "delay", 0.0) or 0.0)
    t_fix = (float(getattr(lon, "brake_delay", 0.0) or 0.0) + float(getattr(lon, "brake_lag", 0.0) or 0.0)
             + t_d + float(ACT.decision_step(T_LOOP, t_d)))
    return float(full_stop_distance(v, b_n, t_fix)) + stack_tractor_front(world) + light_line_max(world.md)


def stack_tractor_front(world: World) -> float:
    """The stack's RigGeometry.tractor_front for the sim truck (m from the rear axle to the body front): the
    larger of the sim body's own front (rear_axle_z - body.tractor_front in model z, -z forward: what
    rig.geometry_from_telemetry builds without dims) and the accepted E7 box front of the truck and chassis
    the runner passes as ctx.rig_dims (ident.load_tractor_box with mission.runner.snapshot_chassis, as
    tests/p9b run_rig_dims), so a bound built on it holds with either geometry."""
    from .. import ident
    from ..mission.runner import snapshot_chassis
    from ..shm import s as txt
    g = world.geom
    body = getattr(g, "body", None)
    own = float(g.rear_axle_z) - float(body.tractor_front) if body is not None else abs(float(g.rear_axle_z))
    truck = txt(world.tmpl.truck_id)
    chassis, _ = snapshot_chassis(truck)
    box = ident.load_tractor_box(truck, chassis) if chassis is not None else None
    return max(own, float(box.front)) if box is not None else own


_LINE_MAX: dict = {}


def light_line_max(md: MapData) -> float:
    """Largest distance (m) from a light (prefab_lights' position: every model of a signal group) to a stop
    line it governs (every line of its group), over every placed prefab description (in prefab space: a
    placement is rigid and keeps distances). Every model counts, not only the group's nearest: which of a
    group's records the game instantiates is open (notes.md Limitations)."""
    if id(md) in _LINE_MAX:
        return _LINE_MAX[id(md)]
    best = 0.0
    for token in {pf.token for pf in md.prefabs.values()}:
        lines = _desc_lines(token)
        for sem in _desc_semaphores(token):
            ln = lines.get(int(sem["id"]))
            if ln:
                p = np.array([float(sem["x"]), float(sem["y"])])
                best = max(best, max(float(np.linalg.norm(q - p)) for q, _ in ln))
    _LINE_MAX[id(md)] = best
    return best


_SIG_INDEX: dict = {}


def _signal_index(md: MapData):
    """(uids, centres (n, 2), radii) of the placed prefabs whose description has semaphores: centre = mean of
    the prefab's map nodes, semaphore models and stop lines, radius = distance to the farthest of them, so
    every light and every line it governs lies within the radius."""
    if id(md) in _SIG_INDEX:
        return _SIG_INDEX[id(md)]
    uids, cs, rs = [], [], []
    for pf in md.prefabs.values():
        sems = _desc_semaphores(pf.token)
        if not sems:
            continue
        xf = md.prefab_xform(pf)
        loc = [[q["x"], q["y"]] for q in sems] + [list(p) for ln in _desc_lines(pf.token).values() for p, _ in ln]
        pts = [xf(np.array(loc, float))]
        nodes = [(md.nodes[u].x, md.nodes[u].y) for u in pf.nodes if u in md.nodes]
        if nodes:
            pts.append(np.array(nodes, float))
        pts = np.vstack(pts)
        c = pts.mean(axis=0)
        uids.append(pf.uid)
        cs.append(c)
        rs.append(float(np.max(np.linalg.norm(pts - c, axis=1))))
    out = (list(uids), np.array(cs, float).reshape(-1, 2), np.array(rs, float))
    _SIG_INDEX[id(md)] = out
    return out


class MapLights:
    """Every mapped light, instantiated around the player (TrafficSim.map_lights; rd34). A signalised prefab
    is instantiated once, by prefab_lights with the plan's phase, when the player comes within
    `range` + its index radius of its centre: so every light within the gathering range exists when it is
    reported, and every governed stop line before the rig reaches it (the red-light check). A prefab whose
    lights the scenario placed itself (S8) is left to the scenario."""

    def __init__(self, md: MapData, plan: LightPlan, rng: float) -> None:
        self.md, self.plan, self.range = md, plan, float(rng)
        self.uids, self.c, self.r = _signal_index(md)
        self.done: set[int] = set()
        self.placed: list[int] = []         # prefab uids instantiated here, in order

    def new_near(self, x: float, z: float, present: list) -> list[Light]:
        if not len(self.uids):
            return []
        near = np.nonzero(np.hypot(self.c[:, 0] - x, self.c[:, 1] - z) <= self.range + self.r)[0]
        todo = [self.uids[i] for i in near if self.uids[i] not in self.done]
        if not todo:
            return []
        own = {lt.prefab_uid for lt in present}
        out: list[Light] = []
        for uid in todo:
            self.done.add(uid)
            if uid in own:
                continue
            lights = prefab_lights(self.md, uid, self.plan.phase_order)
            if not lights:
                continue
            st, ti = self.plan.of(uid)
            plan_offsets(lights, st, ti, self.plan.phase_order)
            self.placed.append(uid)
            out.extend(lights)
        return out


def prefab_lights(md: MapData, pf_uid: int, phase_order=PHASES_DEFAULT, t_offsets: dict | None = None,
                  id_base: int = 0) -> list[Light]:
    """Traffic lights of a placed prefab from its description, one Light per semaphore model (record) whose
    signal group governs a stop line: position (the record's x, y), interval lengths (`intervals`), id = the
    record's `id`, the signal group a navCurve's semaphoreId names (data/map/ppd_semaphore_ids.json; notes.md
    Limitations "The parsed record id contradicts the index reading"), `model` = the record's index. A
    group's models share its id, its state and its lines. Records repeated exactly (same id, type, x, y,
    rotation) are one model (un_14009 repeats records 0, 3, 6, 9, 12, 16, 27; which repeats the game
    instantiates is open). The stop lines of a group (architecture.md 2.4.2): the start point of every nav curve
    carrying its semaphoreId that is the first such curve on its chain (_desc_lines), one line per lane,
    travel direction there, reach = half a lane width. A group can govern lines of several approaches
    (un_1400p: group 0 serves two opposite entries, a model beside each), so every one is kept
    (`Light.lines`); `Light.stop` is the first. `t_offsets`: {group id: offset}."""
    pf = md.prefabs[pf_uid]
    raw = _desc_semaphores(pf.token)
    xf = md.prefab_xform(pf)
    desc = md.descs[pf.token]
    theta = md.nodes[pf.nodes[0]].r - desc.nodes[pf.origin][2]
    lines = _desc_lines(pf.token)
    out = []
    seen = set()
    for model, sem in enumerate(raw):
        sid = int(sem["id"])
        if sid not in lines:
            continue
        rec = (sid, sem.get("type"), float(sem["x"]), float(sem["y"]), float(sem.get("rotation", 0.0)))
        if rec in seen:
            continue
        seen.add(rec)
        p = xf(np.array([[sem["x"], sem["y"]]], float))[0]
        r = float(sem.get("rotation", 0.0)) + theta
        yaw = math.atan2(-math.cos(r), -math.sin(r))
        iv = [float(v) for v in sem.get("intervals") or []]
        phases = [(_PHASE[name], d) for name, d in zip(phase_order, iv)]
        ln = []
        for q, t in lines[sid]:
            a, b = xf(np.array([q, q + t], float))
            d = (b - a) / (np.linalg.norm(b - a) + 1e-12)
            ln.append((a, d))
        off = (t_offsets or {}).get(sid, 0.0)
        ty = sem.get("type")
        out.append(Light(id_base + sid, p, md.nodes[pf.nodes[0]].h if hasattr(md.nodes[pf.nodes[0]], "h") else 0.0,
                         yaw, phases, off, stop=ln[0], reach=LANE_W / 2.0, prefab_uid=int(pf_uid), lines=ln,
                         desc_type=None if ty is None else int(ty), model=model))
    return out


_DESC: dict | None = None
_LINES: dict = {}


def _desc_raw(token: str) -> dict:
    global _DESC
    if _DESC is None:
        import json
        import os
        from ..mapdata import DATA_DIR
        with open(os.path.join(DATA_DIR, "europe-prefabDescriptions.json"), encoding="utf-8") as f:
            desc = {d["token"]: {"semaphores": d.get("semaphores") or [], "navCurves": d.get("navCurves") or []}
                    for d in json.load(f)}
        ids = _semaphore_ids(DATA_DIR)
        for tok, d in desc.items():
            if not d["semaphores"]:
                continue
            got = ids.get(tok)
            if got is None or len(got) != len(d["semaphores"]):
                raise ValueError(f"{IDS_FILE}: no ids for {tok}'s {len(d['semaphores'])} semaphore records "
                                 f"(rerun scripts/semaphore_ids.py, docs/MAPDATA.md)")
            d["semaphores"] = [dict(s, id=int(i)) for s, i in zip(d["semaphores"], got)]
        _DESC = desc
    return _DESC.get(token) or {"semaphores": [], "navCurves": []}


IDS_FILE = "ppd_semaphore_ids.json"   # D: the .ppd semaphore records' `id` (scripts/semaphore_ids.py)


def _semaphore_ids(data_dir: str) -> dict:
    """{token: [record id, ...]} from data/map/ppd_semaphore_ids.json, for the game version of the export."""
    import json
    import os
    path = os.path.join(data_dir, IDS_FILE)
    if not os.path.exists(path):
        raise FileNotFoundError(f"{path} missing: run scripts/semaphore_ids.py (docs/MAPDATA.md)")
    with open(path, encoding="utf-8") as f:
        got = json.load(f)
    with open(os.path.join(data_dir, "europe-version.txt"), encoding="utf-8") as f:
        game = f.read().strip()
    if got.get("game") != game:
        raise ValueError(f"{path} is for game {got.get('game')}, the export for {game}: rerun scripts/semaphore_ids.py")
    return got["ids"]


def _desc_semaphores(token: str) -> list[dict]:
    """The description's semaphore records, each with its `id` (the signal group) added."""
    return _desc_raw(token)["semaphores"]


def _desc_lines(token: str) -> dict[int, list[tuple[np.ndarray, np.ndarray]]]:
    """{semaphoreId: [(start point, unit tangent), ...]} in prefab space: the start of every nav curve that
    carries the semaphoreId and is the first curve carrying one on some chain (no predecessor, or a
    predecessor without a semaphoreId), architecture.md 2.4.2 "Stop line"; one entry per distinct point. The
    tangent is the curve's start rotation (mapdata.hermite's convention)."""
    if token in _LINES:
        return _LINES[token]
    cv = _desc_raw(token)["navCurves"]
    out: dict[int, list] = {}
    seen = set()
    for c in cv:
        sid = c.get("semaphoreId")
        if sid is None:
            continue
        prev = [cv[j] for j in (c.get("prevLines") or []) if 0 <= j < len(cv)]
        if prev and all(q.get("semaphoreId") is not None for q in prev):
            continue
        p = np.array([float(c["start"]["x"]), float(c["start"]["y"])])
        r = float(c["start"]["rotation"])
        key = (int(sid), round(p[0], 3), round(p[1], 3))
        if key in seen:
            continue
        seen.add(key)
        out.setdefault(int(sid), []).append((p, np.array([math.cos(r), math.sin(r)])))
    _LINES[token] = out
    return out


def s8_traffic_light(lon=None, steer=None, mass_kg=None, state_at_start: str = "red", t_into: float = 0.0,
                     phase_order=PHASES_DEFAULT, v0: float = 0.0, s_start: float = 290.0, queue: int = 0,
                     limit_kmh: float | None = None, duration: float = 180.0, **wkw) -> Scenario:
    """Signalised junction un_1404p on the snapshot route (stop line ~150 m ahead of s_start).
    The light governing our branch (semaphore 0) is in `state_at_start`, `t_into` s into that
    phase, at t = 0; the other semaphores run from it by `plan_offsets` (minor and major road lights
    in opposite phases). `queue`
    cars wait at the line in our lane (inputs)."""
    md = mapdata()
    plan, goal = _snap_plan()
    x, z, h = _pose_on(plan.path, s_start)
    steer = steer_model(steer)
    start = lane_start_pose(md, x, z, h, v=v0, steer=steer)
    w = _world(start, lon, steer, mass_kg, None if limit_kmh is None else limit_kmh / 3.6, **wkw)
    lights = prefab_lights(md, SNAP_LIGHT_PREFAB, phase_order)
    ours = next(lt for lt in lights if lt.id == 0)
    plan_offsets(lights, state_at_start, t_into, phase_order, ref=ours)
    w.traffic.lights.extend(lights)
    sub, gp = _route_from(plan.path, s_start, 450.0)
    if queue:
        pl = Polyline(plan.path)

        def _off(line):
            s_l, _ = pl.project(line[0])
            return float(np.linalg.norm(pl.at(s_l)[0] - line[0]))
        p0, d0 = min(ours.lines, key=_off)          # our approach's line (semaphore 0 serves others too)
        s_line = pl.project(p0)[0]
        car = vehicle_template("car")
        for k in range(queue):
            s_c = s_line - 2.0 - car["length"] / 2.0 - k * (car["length"] + 2.0)
            ag = vehicle(100 + k, plan.path, s_c, 0.0, idm_ref(13.9), "car", stops=[(ours.key, s_line)])
            w.traffic.add(ag)
    return Scenario("S8", "traffic light", w, start, _goal_nodes_at(md, gp[0], gp[1], gp[2]), (gp[0], gp[1], gp[2] * TAU),
                    ref_path=sub, duration=duration,
                    params={"state_at_start": state_at_start, "t_into": t_into, "phase_order": phase_order,
                            "v0": v0, "s_start": s_start, "queue": queue, "intervals": [d for _, d in ours.phases]},
                    expect={"red_signal": 0})


# ---------------------------------------------------------------------- S9 unsignalised junction
def s9_crossing(lon=None, steer=None, mass_kg=None, cross_v: float = 40.0 / 3.6, t_arrive: float = 12.0,
                cross_from: int = 3, v0: float = 0.0, s_start: float = 850.0, n_cars: int = 3,
                cross_gap: float = 15.0, duration: float = 180.0, **wkw) -> Scenario:
    """Unsignalised junction un_14008 on the snapshot route (our branch 0 -> 1). Crossing cars come
    from prefab node `cross_from` at `cross_v`, the first reaching our branch at `t_arrive` s,
    then `n_cars` - 1 more at bumper gap `cross_gap` (inputs)."""
    md = mapdata()
    plan, goal = _snap_plan()
    x, z, h = _pose_on(plan.path, s_start)
    steer = steer_model(steer)
    start = lane_start_pose(md, x, z, h, v=v0, steer=steer)
    w = _world(start, lon, steer, mass_kg, None, **wkw)
    pf = md.prefabs[SNAP_JUNCTION_PREFAB]
    brs = md.prefab_branches(pf)
    ours = min((b for b in brs if b[0].start == 0 and b[0].end == 1), key=lambda e: e[0].lane)
    crossing = None
    for b, w2 in brs:
        if b.start != cross_from:
            continue
        c = _intersect(ours[1], w2)
        if c is not None:
            crossing = (w2, c)
            break
    if crossing is None:
        raise RuntimeError("no crossing branch from that node")
    w2, cpt = crossing
    path, s_at = through_path(md, float(w2[0][0]), float(w2[0][1]), _heading(w2[1] - w2[0]), 400.0, 300.0)
    pl = Polyline(path)
    s_c = pl.project(cpt)[0]
    car = vehicle_template("car")
    for k in range(n_cars):
        s = s_c - cross_v * t_arrive - car["length"] / 2.0 - k * (car["length"] + cross_gap)
        ag = vehicle(1 + k, path, max(s, 1.0), cross_v, idm_ref(cross_v), "car")
        ag.t_free = w.clock.now() + 1e9          # does not yield (worst case: crossing traffic has priority)
        w.traffic.add(ag)
    sub, gp = _route_from(plan.path, s_start, 450.0)
    return Scenario("S9", "unsignalised junction with crossing traffic", w, start, _goal_nodes_at(md, gp[0], gp[1], gp[2]),
                    (gp[0], gp[1], gp[2] * TAU), ref_path=sub, duration=duration,
                    params={"cross_v": cross_v, "t_arrive": t_arrive, "cross_from": cross_from, "v0": v0,
                            "s_start": s_start, "n_cars": n_cars, "cross_gap": cross_gap},
                    expect={"collisions": 0})


def _intersect(a: np.ndarray, b: np.ndarray):
    for i in range(len(a) - 1):
        p, r = a[i], a[i + 1] - a[i]
        for j in range(len(b) - 1):
            q, s = b[j], b[j + 1] - b[j]
            den = r[0] * s[1] - r[1] * s[0]
            if abs(den) < 1e-12:
                continue
            t = ((q - p)[0] * s[1] - (q - p)[1] * s[0]) / den
            u = ((q - p)[0] * r[1] - (q - p)[1] * r[0]) / den
            if 0.0 < t < 1.0 and 0.0 < u < 1.0:
                return p + r * t
    return None


# ---------------------------------------------------------------------- S10 yard exit
SPAWN_KINDS = {"unload_easy": 2, "unload_medium": 19, "unload_hard": 20, "company": 13}   # deliver.py constants


def spawn_pose(md: MapData, pf, kind: int):
    """World position and forward direction of the prefab's first spawn point of `kind`, from
    `lanegraph.spawn_points` (the one loader of the spawn file, architecture.md 2.3.8 rd54). Forward is the
    row's axis (local -Z rotated by yaw), except for type 13 (company mark), whose arrival faces against
    the axis (rd54, OF39). None: the prefab has no such row."""
    from ..lanegraph import spawn_points
    sp = spawn_points(md, pf.uid, (int(kind),))
    if not sp:
        return None
    a = np.array(sp[0].axis, float)
    if int(kind) == SPAWN_KINDS["company"]:
        a = -a
    return np.array(sp[0].pos, float), a


def s10_yard_exit(lon=None, steer=None, mass_kg=None, company: tuple = SNAP_COMPANY, spot: str = "unload_easy",
                  facing: str = "in", duration: float = 400.0, **wkw) -> Scenario:
    """Leave the snapshot job's destination yard (Sanbuilders, Brussel, prefab d_con_1a001) from a
    trailer spot (prefab spawn point `spot`): the trailer stands on the spot as the game places a
    delivered trailer (its forward = the spawn's forward), the tractor in line ahead of it.
    facing "out": as placed (tractor toward the spawn's forward); "in": the rig turned around on
    the spot (tractor first into it - leaving needs reversing or a turn in the yard).
    Goal: the gate lane nearest the spot, heading out."""
    md = mapdata()
    from .. import navigate as nv
    from .plant import fwd
    it = md.company_nodes(*company)[0]
    pf = md.prefabs[it.prefab]
    sp = spawn_pose(md, pf, SPAWN_KINDS[spot])
    if sp is None:
        raise RuntimeError(f"prefab {pf.token} has no {spot} spawn point")
    p_sp, f_sp = sp
    d = f_sp if facing == "out" else -f_sp
    from .rig import load_rig
    geom = load_rig()[2]
    yaw = _yaw_of(d)
    # trailer origin on the spot; kingpin = trailer origin + fwd * (-trailer_hook_z); truck origin = kingpin + fwd * hook_z
    kp = p_sp - fwd(yaw) * geom.trailer_hook_z
    o = kp + fwd(yaw) * geom.hook_z
    start = StartPose(float(o[0]), float(o[1]), _heading(d), v=0.0, parking_brake=True)
    w = _world(start, lon, steer, mass_kg, None, **wkw)
    gates = []
    for u in pf.nodes:
        n = md.nodes.get(u)
        if n is None:
            continue
        for p0, dd in nv.gate_lanes(md, pf, n):
            gates.append((u, p0, dd))
    if not gates:
        raise RuntimeError("no gate lanes")
    u, p0, dd = min(gates, key=lambda g: float(np.linalg.norm(g[1] - p_sp)))
    return Scenario("S10", "yard exit (company prefab)", w, start, {u}, (float(p0[0]), float(p0[1]), _yaw_of(dd)),
                    duration=duration, params={"company": company, "spot": spot, "facing": facing, "prefab": pf.token},
                    expect={"collisions": 0})


# ---------------------------------------------------------------------- S11 rest area / lay-by
def s11_rest_area(lon=None, steer=None, mass_kg=None, kind: str = "prefab", approach: float = 400.0,
                  v0: float = 0.0, duration: float = 300.0, **wkw) -> Scenario:
    """Enter the nearest sleep-capable parking of the snapshot pose: kind "prefab" = a rest area
    prefab (route via navigate.plan_to_rest, goal = its hud_parking trigger polygon), the rig
    starting `approach` m before the end of the route."""
    md = mapdata()
    from .. import navigate as nv
    x0, z0, h0 = SNAP_POSE
    got = nv.plan_to_rest(md, x0, z0, h0)
    if got is None:
        raise RuntimeError("no rest area reachable")
    plan, poi = got
    pf = md.prefabs.get(int(poi["prefabUid"], 16)) if poi.get("prefabUid") else None
    polys = nv.trigger_polygons(md, pf, "hud_parking") if pf is not None else []
    poly = max(polys, key=lambda e: len(e[0]))[0] if polys else nv.poi_polygon(md, poi)
    L = plan.length
    s0 = max(0.0, L - approach)
    x, z, h = _pose_on(plan.path, s0)
    steer = steer_model(steer)
    start = lane_start_pose(md, x, z, h, v=v0, steer=steer)
    w = _world(start, lon, steer, mass_kg, None, **wkw)
    sub, gp = _route_from(plan.path, s0, approach)
    return Scenario("S11", "rest area entry", w, start, nv.parking_entry_nodes(md, poi), (gp[0], gp[1], gp[2] * TAU),
                    goal_polygon=np.asarray(poly, float) if poly is not None else None, ref_path=sub, duration=duration,
                    params={"kind": kind, "approach": approach, "poi": poi.get("prefabUid") or poi.get("x")})


# ---------------------------------------------------------------------- S12 stress
def s12_stress(lon=None, steer=None, mass_kg=None, n: int = 40, v0: float = 80.0 / 3.6, traffic_v: float = 80.0 / 3.6,
               spacing: float = 25.0, limit_kmh: float = 80.0, length: float = 3000.0, duration: float = 300.0,
               **wkw) -> Scenario:
    """40 vehicles around the rig on the 2-lane motorway: both lanes filled ahead and behind at
    bumper spacing `spacing`, speed `traffic_v` (inputs); the 40 nearest is what ETS2LA reports."""
    md = mapdata()
    lane_r, (x, z, h) = _lane_start(md, MW2, -1, length, s0=600.0)
    steer = steer_model(steer)
    start = lane_start_pose(md, x, z, h, v=v0, steer=steer)
    w = _world(start, lon, steer, mass_kg, limit_kmh / 3.6, **wkw)
    paths = [_lane_start(md, MW2, k, length + 600.0)[0] for k in (0, 1)]
    car = vehicle_template("car")
    pitch = car["length"] + spacing
    slots = []                          # (distance from the rig, lane, s): nearest first, both lanes
    for k, p in enumerate(paths):
        pl = Polyline(p)
        front, rear = _rig_front_s(w, pl), _rig_rear_s(w, pl)
        for j in range(n):
            slots.append((j * pitch + spacing, k, front + spacing + car["length"] / 2.0 + j * pitch))
            sb = rear - spacing - car["length"] / 2.0 - j * pitch
            if sb > car["length"] / 2.0:
                slots.append((j * pitch + spacing, k, sb))
    slots.sort()
    for aid, (_, k, s_) in enumerate(slots[:n], start=1):
        w.traffic.add(vehicle(aid, paths[k], s_, traffic_v, idm_ref(traffic_v), "car"))
    gx, gz, gh = _pose_on(lane_r, _plen(lane_r))
    return Scenario("S12", "compute stress: 40 vehicles", w, start, _end_nodes(lane_r), (gx, gz, gh * TAU),
                    ref_path=lane_r[int(np.searchsorted(Polyline(lane_r).s, 600.0)):], duration=duration,
                    params={"n": n, "v0": v0, "traffic_v": traffic_v, "spacing": spacing, "limit_kmh": limit_kmh})


# ---------------------------------------------------------------------- S13 traffic side (both handednesses)
# Left-hand traffic is measured per country by lanegraph (architecture.md 2.4.5: uk only). Sites (map data):
BIRMINGHAM = (-46451.25, -20943.125)        # europe-cities.json, the search origin for the UK sites
# 2-lane motorways with 3.3 km of 2-lane road items and no prefab ahead, one per traffic side
# (find_clean_motorway(md, 2, 3000.0, near, traffic, limit=800): the longest such stretch among the
# 800 nearest candidates; near = BIRMINGHAM / SNAP_POSE)
UKMW2 = (-48917.0, -48613.0, 0.8848)        # 3367 m, left-hand traffic
RHMW2 = (-27969.3, 2592.1, 0.9996)          # 3330 m, right-hand traffic
# 2-lane roundabout '217' 590 m from Birmingham's centre, 4 arms (look8); navCurve cycle clockwise
UK_ROUNDABOUT = 11599704258290092
# 1-lane roundabout 'un_14051' 170 m from the snapshot pose, 4 arms (un11); cycle anticlockwise
RH_ROUNDABOUT = 6290937869608485471
# stand-alone parking triggers (lay-bys without a prefab, navigate.poi_polygon) beside 1+1 roads: the
# only one in the UK (a 150 m strip 11-38 m left of the a->b direction of road 11599704907363363,
# look6), and the nearest such strip to the snapshot pose beside a two-way road (6 m right of the
# a->b direction of road 6373737482157686784, un11)
UK_LAYBY = (-40949.66, -43410.17)
RH_LAYBY = (-22065.9, -2270.9)
# roundabout defaults: the entry arm with the longest lane path back (the other arms reach a dead-end
# map node within 60-190 m) and an exit past straight ahead (UK: right, r.186 "far") / straight on
S13_SITES = {"left": {"motorway": UKMW2, "roundabout": UK_ROUNDABOUT, "rb_entry": 2, "rb_exit": 1, "layby": UK_LAYBY},
             "right": {"motorway": RHMW2, "roundabout": RH_ROUNDABOUT, "rb_entry": 1, "rb_exit": 3, "layby": RH_LAYBY}}


def _rig_length() -> float:
    """Tractor front to trailer rear of the snapshot rig (rig geometry, straight)."""
    from .rig import load_rig
    g = load_rig()[2]
    b = g.body
    if not b.has_trailer:
        return b.tractor_rear - b.tractor_front
    return (g.hook_z - b.tractor_front) + (b.trailer_rear - g.trailer_hook_z)


def _traffic_of(md, uid: int) -> str:
    from ..lanegraph import lane_graph
    return "left" if lane_graph(md).is_lht(uid) else "right"


def s13_overtake(lon=None, steer=None, mass_kg=None, traffic: str = "left", v0: float = 80.0 / 3.6,
                 truck_v: float = 60.0 / 3.6, gap: float = 150.0, limit_kmh: float = 80.0, length: float = 2800.0,
                 duration: float = 300.0, **wkw) -> Scenario:
    """2-lane motorway in `traffic`-hand traffic, rig in the near-side lane, a slow truck `gap` m ahead
    in that lane at `truck_v` (inputs). Pass (architecture.md 6.1): keeps to the near side; overtakes on
    the far side (right in left-hand traffic) and returns (report traffic_side); C10."""
    md = mapdata()
    site = S13_SITES[traffic]["motorway"]
    path, (x, z, h) = _lane_start(md, site, -1, length)
    steer = steer_model(steer)
    start = lane_start_pose(md, x, z, h, v=v0, steer=steer)
    w = _world(start, lon, steer, mass_kg, limit_kmh / 3.6, **wkw)
    pl = Polyline(path)
    tpl = vehicle_template("truck")
    w.traffic.add(vehicle(1, path, _rig_front_s(w, pl) + gap + tpl["length"] / 2.0, truck_v, idm_ref(truck_v), "truck"))
    gx, gz, gh = _pose_on(path, _plen(path))
    return Scenario("S13", f"{traffic}-hand traffic: slow truck ahead in the near-side lane", w, start,
                    _end_nodes(path), (gx, gz, gh * TAU), ref_path=path, duration=duration,
                    params={"case": "overtake", "traffic": traffic, "v0": v0, "truck_v": truck_v, "gap": gap,
                            "limit_kmh": limit_kmh},
                    expect={"overtake_side": "right" if traffic == "left" else "left", "C10": True})


def s13_far_queue(lon=None, steer=None, mass_kg=None, traffic: str = "right", v0: float = 80.0 / 3.6,
                  queue_v: float = 40.0 / 3.6, queue_n: int = 8, queue_spacing: float = 20.0,
                  queue_ahead: float = 100.0, limit_kmh: float = 80.0, length: float = 2800.0,
                  duration: float = 300.0, **wkw) -> Scenario:
    """2-lane motorway in `traffic`-hand traffic, rig in the near-side lane at v0; a slow queue of
    `queue_n` cars in the far-side lane at `queue_v`, bumper gaps `queue_spacing`, its last car's rear
    `queue_ahead` m ahead of the rig's front (inputs). Pass: never passes on the near side (C10)."""
    md = mapdata()
    site = S13_SITES[traffic]["motorway"]
    path, (x, z, h) = _lane_start(md, site, -1, length)
    far, _ = _lane_start(md, site, -2, length + 600.0)
    steer = steer_model(steer)
    start = lane_start_pose(md, x, z, h, v=v0, steer=steer)
    w = _world(start, lon, steer, mass_kg, limit_kmh / 3.6, **wkw)
    pl = Polyline(far)
    car = vehicle_template("car")
    s_last = _rig_front_s(w, pl) + queue_ahead + car["length"] / 2.0
    for k in range(queue_n):
        w.traffic.add(vehicle(k + 1, far, s_last + k * (car["length"] + queue_spacing), queue_v, idm_ref(queue_v), "car"))
    gx, gz, gh = _pose_on(path, _plen(path))
    return Scenario("S13", f"{traffic}-hand traffic: slow queue in the far-side lane", w, start, _end_nodes(path),
                    (gx, gz, gh * TAU), ref_path=path, duration=duration,
                    params={"case": "far_queue", "traffic": traffic, "v0": v0, "queue_v": queue_v, "queue_n": queue_n,
                            "queue_spacing": queue_spacing, "queue_ahead": queue_ahead, "limit_kmh": limit_kmh},
                    expect={"C10": True})


def _arm_lane(md, node_uid: int, pt: np.ndarray, into: bool):
    """The road at a prefab node and its lane polyline (lanegraph) that ends (into=True) or starts at
    the lane end nearest `pt`; returns (lane polyline, road item)."""
    from .lanegeo import _road_lanes
    n = md.nodes[node_uid]
    road = next(md.roads[it] for it in (n.fwd, n.bwd) if it in md.roads)
    fw = (road.b == node_uid) if into else (road.a == node_uid)
    lanes = _road_lanes(md, road, fw, 1.0)
    return min(lanes, key=lambda w: float(np.linalg.norm((w[-1] if into else w[0]) - pt))), road


def s13_roundabout(lon=None, steer=None, mass_kg=None, traffic: str = "left", entry: int | None = None,
                   exit: int | None = None,
                   lane: int | None = None, via_cycle: bool = True, approach: float = 300.0, after: float = 150.0,
                   v0: float = 0.0, limit_kmh: float = 50.0, duration: float = 240.0, **wkw) -> Scenario:
    """Through the site roundabout from prefab node `entry` to node `exit` (description node indices;
    exit == entry is the full circle), entry lane rank `lane` (None: the first whose branch reaches
    `exit`), via the navCurve cycle (via_cycle=False: a bypass branch if the map has one); the rig
    starts `approach` m before the prefab on the entry arm, the route ends `after` m along the exit arm
    (inputs; entry / exit None: the site defaults in S13_SITES). The whole rig starts on the path
    (_whole_rig_start, steady on the lane; params "s_start": the origin's arclength on the path).
    Pass: circulation per the map (clockwise in left-hand traffic), exit signal; no entry signal in
    right-hand traffic; the HC r.186 approach signal in left-hand traffic (report roundabouts, A-SIG)."""
    from ..lanegraph import lane_graph
    md = mapdata()
    lg = lane_graph(md)
    site = S13_SITES[traffic]
    entry = site["rb_entry"] if entry is None else entry
    exit = site["rb_exit"] if exit is None else exit
    pf = md.prefabs[site["roundabout"]]
    cands = [b for b in lg.branches(pf, entry, exit) if (lane is None or b.lane == lane)
             and ((b.cycle_exit_s is not None) == via_cycle)]
    if not cands:
        raise ValueError(f"no branch {entry} -> {exit} (lane {lane}, via_cycle {via_cycle}) in {pf.token}")
    pb = min(cands, key=lambda b: (b.lane, b.length))
    w_br = md.prefab_branches(pf)[pb.index][1]
    w_in, _ = _arm_lane(md, md.prefab_node_uid(pf, pb.start), w_br[0], True)
    w_out, _ = _arm_lane(md, md.prefab_node_uid(pf, pb.end), w_br[-1], False)
    j = len(w_in) - 2                                   # a point on the arm road, inside its item
    back = lane_back(md, float(w_in[j][0]), float(w_in[j][1]), _heading(w_in[j] - w_in[j - 1]), approach)
    q = w_out[min(1, len(w_out) - 1)]
    fwd_p, end = lane_path(md, float(q[0]), float(q[1]), _heading(w_out[min(2, len(w_out) - 1)] - w_out[0]), after,
                           with_end=True)
    from ..mapdata import _join
    path = _join([back, w_br, fwd_p])
    steer = steer_model(steer)
    start, s_start = _whole_rig_start(md, path, _plen(back), v0, steer)
    w = _world(start, lon, steer, mass_kg, limit_kmh / 3.6, **wkw)
    gx, gz, gh = _pose_on(path, _plen(path))
    return Scenario("S13", f"{traffic}-hand traffic roundabout {pf.token}: node {entry} -> {exit}", w, start, {end},
                    (gx, gz, gh * TAU), ref_path=path, duration=duration,
                    params={"case": "roundabout", "traffic": traffic, "prefab": pf.uid, "entry": entry, "exit": exit,
                            "lane": pb.lane, "branch": pb.index, "via_cycle": via_cycle, "approach": approach,
                            "after": after, "v0": v0, "limit_kmh": limit_kmh, "s_start": round(s_start, 3)})


def layby_apron(md, poly: np.ndarray) -> tuple[np.ndarray, dict]:
    """The paved apron between a stand-alone parking trigger and its road: the map has no surface for it
    (open fact), so the sim takes the smallest convex region joining the two: the convex hull of the
    trigger polygon and the road's outer lane edge on the trigger's side (sim lane positions,
    mapgeo.lane_offset +- LANE_W / 2) over the trigger's extent along the road. Returns (hull, info)."""
    from scipy.spatial import ConvexHull
    from .mapgeo import lane_offset
    c = poly.mean(axis=0)
    road = min((md.roads[u] for u in md.items_near(float(c[0]), float(c[1]), 60.0) if u in md.roads
                and md.lane_counts(md.roads[u], True) and md.lane_counts(md.roads[u], False)),
               key=lambda r: float(np.min(np.linalg.norm(md.road_center(r, 1.0) - c, axis=1))))
    cc = md.road_center(road, 1.0)
    pl = Polyline(cc)
    s_c, lat_c = pl.project(c)[:2]
    side = 1.0 if lat_c > 0 else -1.0                   # + = right of a -> b
    fw = side > 0                                        # the direction whose lanes lie on that side (right-hand)
    from ..lanegraph import lane_graph
    if lane_graph(md).is_lht(road.uid):
        fw = not fw
    n = md.lane_counts(road, fw)
    sg = 1.0 if fw else -1.0
    edge = max(side * sg * lane_offset(md, road, fw, k) for k in range(n)) + LANE_W / 2.0
    ss = [pl.project(p)[0] for p in poly]
    pts = []
    for s in np.arange(min(ss), max(ss) + 1.0, 1.0):
        p, t = pl.at(float(min(max(s, 0.0), pl.length)))
        pts.append(p + side * edge * np.array([-t[1], t[0]]))
    allp = np.vstack([poly, np.asarray(pts)])
    return allp[ConvexHull(allp).vertices], {"road": road.uid, "side_of_ab": "right" if side > 0 else "left",
                                              "near_direction_ab": fw}


def s13_layby(lon=None, steer=None, mass_kg=None, traffic: str = "left", direction: str = "near",
              approach: float = 500.0, after: float = 300.0, v0: float = 50.0 / 3.6, limit_kmh: float = 60.0,
              duration: float = 300.0, **wkw) -> Scenario:
    """Drive the 1+1 road past the site's stand-alone lay-by with the lay-by on the `direction` side
    ("near" / "far") of travel, in the near-side lane, from `approach` m before its centre to `after`
    m past it (inputs). Pass (architecture.md 2.4.5 rule 9): "near" -> the rig ends wholly inside the
    trigger (report triggers["layby"]); "far" -> it does not enter it (no routed entry exists).
    The trigger polygon and its apron (layby_apron) are added to the paved surface.
    Start: _whole_rig_start, the whole rig on the path at its beginning, steady on the lane; where the
    lane curvature at the rear axle is undefined there, wholly on the next map item (params "s_start": the
    origin's arclength on the path)."""
    from .. import navigate as nv
    md = mapdata()
    lx, lz = S13_SITES[traffic]["layby"]
    poi = min((q for q in nv.parking_pois(md) if not q.get("prefabUid") and q.get("fromItemType") == "trigger"),
              key=lambda q: math.hypot(q["x"] - lx, q["y"] - lz))
    poly = nv.poi_polygon(md, poi)
    apron, info = layby_apron(md, poly)
    road = md.roads[info["road"]]
    fw = info["near_direction_ab"] if direction == "near" else not info["near_direction_ab"]
    from .lanegeo import _road_lanes
    lanes = _road_lanes(md, road, fw, 1.0)
    w0 = lanes[-1]
    c = poly.mean(axis=0)
    k = int(np.argmin(np.linalg.norm(w0 - c, axis=1)))
    k = min(max(k, 1), len(w0) - 1)
    hx, hz, hh = float(w0[k][0]), float(w0[k][1]), _heading(w0[k] - w0[k - 1])
    from ..mapdata import _join
    fwd_p, end = lane_path(md, hx, hz, hh, after, with_end=True)
    back = lane_back(md, hx, hz, hh, approach)
    path = _join([back, fwd_p])
    steer = steer_model(steer)
    start, s_start = _whole_rig_start(md, path, _plen(back), v0, steer)
    w = _world(start, lon, steer, mass_kg, limit_kmh / 3.6, **wkw)
    w.paved_extra = [np.asarray(poly, float), apron]
    gx, gz, gh = _pose_on(path, _plen(path))
    return Scenario("S13", f"{traffic}-hand traffic: lay-by on the {direction} side", w, start,
                    {end}, (gx, gz, gh * TAU), ref_path=path, duration=duration,
                    params={"case": "layby", "traffic": traffic, "direction": direction, "approach": approach,
                            "after": after, "v0": v0, "limit_kmh": limit_kmh, "poi": [poi["x"], poi["y"]],
                            "road": info["road"], "s_start": round(s_start, 3)},
                    expect={"layby": direction == "near"},
                    triggers={"layby": np.asarray(poly, float)})


S13_CASES = {"overtake": s13_overtake, "far_queue": s13_far_queue, "roundabout": s13_roundabout, "layby": s13_layby}


def s13_traffic_side(case: str = "overtake", **kw) -> Scenario:
    """S13 (architecture.md 6.1): `case` in S13_CASES, each with `traffic` = "left" (UK) or "right"."""
    return S13_CASES[case](**kw)


# ---------------------------------------------------------------------- registry
SCENARIOS = {
    "S1": s1_free_motorway, "S2": s2_rural, "S3": s3_lead_brakes, "S4": s4_exit_3lane, "S5": s5_gap_closes,
    "S6": s6_onramp_merge, "S7": s7_slow_truck, "S8": s8_traffic_light, "S9": s9_crossing, "S10": s10_yard_exit,
    "S11": s11_rest_area, "S12": s12_stress, "S13": s13_traffic_side, "CUT-IN": cut_in, "LC": lane_change_neighbour,
}
ALIASES = {          # short scenario names -> builder + fixed inputs
    "free_road": ("S1", {}),
    "slower_lead": ("S7", {}),
    "stopped_lead": ("S3", {"stopped": True}),
    "cut_in": ("CUT-IN", {}),
    "merge": ("S6", {}),
    "lc_alongside": ("LC", {"where": "alongside", "offset": 0.0}),
    "lc_behind": ("LC", {"where": "behind", "offset": -40.0, "other_v": 100.0 / 3.6}),
    "red_light": ("S8", {"state_at_start": "red"}),
    # S13: both traffic sides (architecture.md 6.1)
    "uk_overtake": ("S13", {"case": "overtake", "traffic": "left"}),
    "uk_far_queue": ("S13", {"case": "far_queue", "traffic": "left"}),
    "rh_far_queue": ("S13", {"case": "far_queue", "traffic": "right"}),     # the right-hand slow far-lane queue
    "uk_roundabout_left": ("S13", {"case": "roundabout", "traffic": "left", "exit": 3, "via_cycle": False}),  # bypass
    "uk_roundabout_straight": ("S13", {"case": "roundabout", "traffic": "left", "exit": 0}),
    "uk_roundabout_right": ("S13", {"case": "roundabout", "traffic": "left", "exit": 1}),
    "uk_roundabout_full": ("S13", {"case": "roundabout", "traffic": "left", "exit": 2}),     # back to the entry arm
    "rh_roundabout_straight": ("S13", {"case": "roundabout", "traffic": "right", "exit": 3}),
    "rh_roundabout_left": ("S13", {"case": "roundabout", "traffic": "right", "exit": 2}),
    "rh_roundabout_full": ("S13", {"case": "roundabout", "traffic": "right", "exit": 1}),
    "uk_layby_near": ("S13", {"case": "layby", "traffic": "left", "direction": "near"}),
    "uk_layby_far": ("S13", {"case": "layby", "traffic": "left", "direction": "far"}),
    "rh_layby_near": ("S13", {"case": "layby", "traffic": "right", "direction": "near"}),
    "rh_layby_far": ("S13", {"case": "layby", "traffic": "right", "direction": "far"}),
}
# input ranges covered by `python -m ets2bot.sim sweep <id>` (test inputs, not tuned values)
SWEEPS = {
    "S3": {"v": [50 / 3.6, 80 / 3.6], "gap": [30.0, 60.0, 120.0], "lead_decel": [3.0, 6.0, G]},
    "S4": {"right_gap": [15.0, 30.0, 60.0], "right_v": [60 / 3.6, 80 / 3.6]},
    "S5": {"rear_gap": [40.0, 80.0], "rear_accel": [1.5, 3.0]},
    "S6": {"main_v": [30 / 3.6, 50 / 3.6], "main_gap": [10.0, 25.0, 50.0], "offset": [0.0, 10.0]},
    "S7": {"truck_v": [50 / 3.6, 60 / 3.6, 70 / 3.6], "gap": [100.0, 200.0]},
    "S8": {"state_at_start": ["red", "green", "orange_to_red"], "t_into": [0.0, 10.0]},
    "S9": {"t_arrive": [6.0, 12.0, 20.0], "cross_v": [30 / 3.6, 50 / 3.6]},
    "S12": {"spacing": [15.0, 30.0], "traffic_v": [60 / 3.6, 80 / 3.6]},
    "S13": {"case": ["overtake", "far_queue", "roundabout", "layby"], "traffic": ["left", "right"]},
    "CUT-IN": {"cut_gap": [5.0, 15.0, 30.0], "other_v": [60 / 3.6, 75 / 3.6]},
    "LC": {"offset": [-60.0, -30.0, 0.0], "other_v": [80 / 3.6, 110 / 3.6]},
}


def build(sid: str, toggle_delay: str = "median", toggle_seed: int = 0, **kw) -> Scenario:
    """Scenario `sid` with inputs `kw`. `toggle_delay` / `toggle_seed`: the world's toggle delay mode
    (world.ToggleDelays: median | max = the worst case | sample, seeded per run), recorded in params."""
    if sid in ALIASES:
        base, fixed = ALIASES[sid]
        scn = SCENARIOS[base](**{**fixed, **kw})
    else:
        scn = SCENARIOS[sid](**kw)
    scn.world.set_toggle_delay(toggle_delay, toggle_seed)
    ml = scn.world.traffic.map_lights
    scn.params = {**scn.params, "toggle_delay": toggle_delay, "toggle_seed": toggle_seed,
                  "lights": ml.plan.describe() if ml is not None else None,
                  "light_range": scn.world.semaphore_range, "feed_range": scn.world.feed_range}
    return scn


def sweep_cases(sid: str) -> list[dict]:
    import itertools
    rng = SWEEPS.get(sid, {})
    keys = list(rng)
    return [dict(zip(keys, vals)) for vals in itertools.product(*(rng[k] for k in keys))] or [{}]


# ---------------------------------------------------------------------- site search (reproduces the constants)
def find_clean_motorway(md: MapData, lanes: int, length: float, near: tuple, traffic: str, limit: int = 800,
                        step: float = 25.0) -> list[dict]:
    """find_motorway candidates (outermost-lane start, one traffic side) ranked by the length of their
    lane path's prefix that stays on road items with `lanes` lanes (checked every `step` m: the
    search's sampling resolution), longest first (how UKMW2 / RHMW2 were found)."""
    li = LaneIndex(md)
    out = []
    for c in find_motorway(md, lanes, length, near, limit=limit, traffic=traffic, on_lane=True):
        pl = Polyline(lane_path(md, c["x"], c["z"], c["heading"], length + 100.0))
        clean = pl.length
        for s in np.arange(0.0, pl.length, step):
            p, t = pl.at(float(s))
            h = li.locate(float(p[0]), float(p[1]), _heading(t))
            if h is not None and (h.kind != "road" or h.n_lanes != lanes):
                clean = float(s)
                break
        out.append({**c, "clean_m": clean})
    out.sort(key=lambda e: -e["clean_m"])
    return out


def find_motorway(md: MapData, lanes: int, length: float, near: tuple, limit: int = 4, traffic: str | None = None,
                  on_lane: bool = False) -> list[dict]:
    """Motorway road directions with `lanes` lanes whose lane path continues >= `length` m, nearest
    first (how MW2 / MW3 were found). traffic "left" / "right": only items of that handedness
    (lanegraph); on_lane: start from the outermost lane's mid point instead of the road centre (UKMW2)."""
    from ..lanegraph import lane_graph
    lg = lane_graph(md) if traffic is not None else None
    out = []
    X0, Z0 = near[0], near[1]
    cands = []
    for r in md.roads.values():
        a = md.nodes.get(r.a)
        lk = md.looks.get(r.look)
        if a is None or lk is None:
            continue
        for fw in (True, False):
            toks = lk.right if fw else lk.left
            if toks and all("motorway" in t for t in toks) and md.lane_counts(r, fw) == lanes:
                if lg is not None and lg.is_lht(r.uid) != (traffic == "left"):
                    continue
                cands.append((math.hypot(a.x - X0, a.y - Z0), r.uid, fw))
    cands.sort()
    for d, uid, fw in cands:
        if on_lane:
            from .lanegeo import _road_lanes
            c = _road_lanes(md, md.roads[uid], fw, 1.0)[-1]
        else:
            c = md.road_center(md.roads[uid], 1.0)
            if not fw:
                c = c[::-1]
        if len(c) < 3:
            continue
        p, t = c[len(c) // 2], c[len(c) // 2 + 1] - c[len(c) // 2]
        try:
            path = lane_path(md, float(p[0]), float(p[1]), _heading(t), length + 100.0)
        except ValueError:
            continue
        if _plen(path) >= length:
            out.append({"road": uid, "x": float(p[0]), "z": float(p[1]), "heading": _heading(t), "dist": d})
            if len(out) >= limit:
                break
    return out
