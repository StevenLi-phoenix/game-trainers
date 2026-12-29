"""Scripted AI traffic and traffic lights, and `SimTraffic`, a drop-in for `ets2la_mem.ETS2LA`.

Agents follow lane polylines (world x/z, from the map) with the Intelligent Driver Model
(Treiber, Hennecke, Helbing 2000):

    a = a_max [1 - (v/v0)^delta - (s*/s)^2],   s* = s0 + v T + v dv / (2 sqrt(a_max b))

clipped to [-b_max, a_max]. Every IDM parameter is an explicit field of the agent spec (a scenario
input, see scenarios.py); nothing here has a default value. Leaders are the other agents and the
player's rig (truck and trailer bodies) whose footprint overlaps the agent's lane ahead, and red
lights the agent is told to obey (`Agent.stops`).

Lateral manoeuvres (cut-in, lane change, merge) are `Shift`s: from time/trigger t0 the agent's
position blends from its lane to a target lane with the minimum-jerk quintic over `duration` s.

`SimTraffic` returns `ets2la_mem.Vehicle` / `ParkedVehicle` / `Semaphore` records (the real
dataclasses), nearest-first and at most 40 per list, positioned as the plugin reports them:
the box centre for vehicles (absolute), sector-relative position + sector index for semaphores.

Semaphores (architecture.md 6.1 "Signals in the sim", rd34): `TrafficSim.lights` holds the scenario's own
lights plus every mapped light a `map_lights` source (scenarios.MapLights: the prefab descriptions'
semaphores, the scenario's phase) instantiates around the player; `SimTraffic.semaphores()` reports
the lights within the world's gathering range `World.semaphore_range` (horizontal distance from the
player's position; None = every light, as before rd34). `SimTraffic.feed_range` states the feed's R̂ for
the stack (rd39): `World.feed_range`, the radius about the rear-axle centre within which every light is
reported. The live `ets2la_mem.ETS2LA` reader has no such attribute (its R̂ is measured, OF36).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from .. import ets2la_mem as E

MAX_LIST = E.MAX_VEHICLES
LEADER_TOL = 1e-3           # leaders are searched as far ahead as the IDM interaction term (s*/s)^2
                            # can still exceed this (numerical cut-off: s = s* / sqrt(LEADER_TOL))


def quat_yaw(a: float) -> tuple[float, float, float, float]:
    """Unit quaternion (w, x, y, z) for yaw a (rad) about +Y: local -Z maps to (-sin a, 0, -cos a)."""
    return (math.cos(a / 2.0), 0.0, math.sin(a / 2.0), 0.0)


def yaw_of_dir(d) -> float:
    return math.atan2(-d[0], -d[1])


def quintic(u):
    u = np.clip(u, 0.0, 1.0)
    return u ** 3 * (10.0 - 15.0 * u + 6.0 * u * u)


class Polyline:
    def __init__(self, pts) -> None:
        p = np.asarray(pts, float)
        keep = np.concatenate([[True], np.linalg.norm(np.diff(p, axis=0), axis=1) > 1e-6])
        self.p = p[keep]
        seg = np.linalg.norm(np.diff(self.p, axis=0), axis=1)
        self.s = np.concatenate([[0.0], np.cumsum(seg)])
        self.length = float(self.s[-1])

    def at(self, s: float) -> tuple[np.ndarray, np.ndarray]:
        """Point and unit tangent at arclength s (extrapolated straight beyond the ends)."""
        p, s_arr = self.p, self.s
        if s <= 0.0:
            t = p[1] - p[0]
            t = t / np.linalg.norm(t)
            return p[0] + t * s, t
        if s >= self.length:
            t = p[-1] - p[-2]
            t = t / np.linalg.norm(t)
            return p[-1] + t * (s - self.length), t
        i = int(np.searchsorted(s_arr, s, side="right")) - 1
        i = min(max(i, 0), len(p) - 2)
        t = p[i + 1] - p[i]
        L = float(np.linalg.norm(t))
        u = (s - s_arr[i]) / L
        return p[i] + t * u, t / L

    def project(self, q, s_hint: float | None = None, window: float | None = None) -> tuple[float, float]:
        """(arclength, signed lateral offset + = right of travel) of point q."""
        p = self.p
        lo, hi = 0, len(p) - 1
        if s_hint is not None and window is not None:
            lo = max(0, int(np.searchsorted(self.s, s_hint - window)) - 1)
            hi = min(len(p) - 1, int(np.searchsorted(self.s, s_hint + window)) + 1)
            if hi <= lo:
                lo, hi = max(0, hi - 1), min(len(p) - 1, lo + 1)
        a = p[lo:hi]
        b = p[lo + 1:hi + 1]
        d = b - a
        L2 = np.maximum(np.sum(d * d, axis=1), 1e-12)
        q = np.asarray(q, float)
        u = np.clip(np.sum((q - a) * d, axis=1) / L2, 0.0, 1.0)
        c = a + d * u[:, None]
        dist = np.linalg.norm(q - c, axis=1)
        k = int(np.argmin(dist))
        tk = d[k] / math.sqrt(L2[k])
        rel = q - c[k]
        # right of travel (tx, tz) is (-tz, tx)
        lat = float(rel[0] * -tk[1] + rel[1] * tk[0])
        s = float(self.s[lo + k] + u[k] * math.sqrt(L2[k]))
        # beyond the ends: extend along the end tangents
        if k == 0 and u[k] == 0.0:
            s += float(rel @ tk)
        elif k == len(d) - 1 and u[k] == 1.0:
            s += float(rel @ tk)
        return s, lat


@dataclass
class IDM:
    v0: float           # desired speed, m/s
    T: float            # desired time headway, s
    s0: float           # jam distance, m
    a: float            # maximum acceleration, m/s^2
    b: float            # comfortable deceleration, m/s^2
    b_max: float        # physical deceleration limit (tyres), m/s^2
    delta: float        # acceleration exponent

    def accel(self, v: float, gap: float | None, v_lead: float) -> float:
        free = 1.0 - (max(v, 0.0) / self.v0) ** self.delta if self.v0 > 0 else -1.0
        inter = 0.0
        if gap is not None:
            s_star = self.s0 + max(0.0, v * self.T + v * (v - v_lead) / (2.0 * math.sqrt(self.a * self.b)))
            inter = (s_star / max(gap, 0.05)) ** 2
        acc = self.a * (free - inter)
        if self.v0 <= 0.0 and v <= 0.0:
            acc = min(acc, 0.0)
        return float(np.clip(acc, -self.b_max, self.a))


@dataclass
class Shift:
    """Lateral move onto `target` lane: starts at time t0 (or when `trigger(world, agent)` first
    returns True), takes `duration` s with the quintic profile."""
    target: object                  # Polyline
    duration: float
    t0: float | None = None
    trigger: object = None
    started: float | None = None


@dataclass
class SpeedCmd:
    """Scripted longitudinal command: from time t0 (or when `trigger(world, agent)` first returns
    True) drive toward speed `v` changing speed at `rate` m/s^2 (a scenario input, e.g. the E6
    maximum AI deceleration for a lead that brakes). The car-following model still applies on top
    (min of both), so a scripted acceleration never drives into the vehicle ahead."""
    v: float
    rate: float
    t0: float | None = None
    trigger: object = None
    started: float | None = None


@dataclass
class Box:
    width: float
    height: float
    length: float
    offset: float = 0.0             # trailers: box centre this far behind the tractor box centre


@dataclass
class Agent:
    id: int
    lane: Polyline
    s: float                        # arclength of the box centre on `lane`
    v: float
    idm: IDM
    body: Box
    trailers: list = field(default_factory=list)       # [Box]
    shifts: list = field(default_factory=list)         # [Shift]
    speed_cmds: list = field(default_factory=list)     # [SpeedCmd] (the latest started one applies)
    stops: list = field(default_factory=list)          # [(Light.key, arclength of its stop line on `lane`)]
    t_free: float | None = None     # free-driving only until this time (None = always IDM)
    stopped: bool = False           # never moves (broken-down / queued vehicle)
    sees_player: bool = True
    # runtime
    acc: float = 0.0
    lat_from: object = None         # lane being left during a shift
    lat_w: float = 1.0
    pos: np.ndarray = None
    yaw: float = 0.0

    @property
    def half_len(self) -> float:
        return self.body.length / 2.0

    def pose(self) -> tuple[np.ndarray, float]:
        p, t = self.lane.at(self.s)
        if self.lat_from is not None and self.lat_w < 1.0:
            s_f, _ = self.lat_from.project(p)
            q, tq = self.lat_from.at(s_f)
            p = q * (1.0 - self.lat_w) + p * self.lat_w
            t = tq * (1.0 - self.lat_w) + t * self.lat_w
            t = t / np.linalg.norm(t)
        return p, yaw_of_dir(t)

    def boxes(self) -> list[tuple[np.ndarray, float, Box]]:
        """(centre, yaw, box) for the vehicle and its trailers (trailers placed along the lane)."""
        out = [(self.pos, self.yaw, self.body)]
        for tb in self.trailers:
            s_t = self.s - tb.offset
            p, t = self.lane.at(s_t)
            out.append((p, yaw_of_dir(t), tb))
        return out


@dataclass
class Light:
    """A traffic light: a fixed schedule of (state, duration) phases (LightState values), cycled."""
    id: int
    pos: np.ndarray                 # world x/z of the semaphore model origin
    y: float
    yaw: float                      # the light's forward (local -Z) direction
    phases: list                    # [(LightState, seconds), ...]
    t_offset: float = 0.0
    kind: int = E.SemaphoreType.TRAFFIC_LIGHT
    stop: tuple | None = None       # (point, unit travel direction): the stop line it governs
    reach: float = 0.0              # half-width of the lanes behind that stop line (m)
    prefab_uid: int | None = None   # the placed prefab it belongs to (ids repeat across prefabs)
    lines: list = field(default_factory=list)   # every (point, direction) stop line it governs (default: [stop])
    desc_type: int | None = None    # the prefab description's semaphore `type` (3 minor, 4 major road light, ...)
    model: int = 0                  # the description's semaphore record index (one Light per model)

    def stop_lines(self) -> list:
        return list(self.lines) if self.lines else ([self.stop] if self.stop is not None else [])

    @property
    def key(self) -> tuple:
        """The signal group within a world: (prefab uid, semaphore id). The id is the record's `id`, which a
        navCurve's semaphoreId names (notes.md), the same in every prefab; every model of the group has this
        key, its state and its lines."""
        return (self.prefab_uid, self.id)

    def state_at(self, t: float) -> tuple[int, float]:
        total = sum(d for _, d in self.phases)
        if total <= 0:
            return int(self.phases[0][0]), math.inf
        u = (t + self.t_offset) % total
        for st, d in self.phases:
            if u < d:
                return int(st), d - u
            u -= d
        return int(self.phases[-1][0]), 0.0

    def is_stop(self, t: float) -> bool:
        st, _ = self.state_at(t)
        return st in (E.LightState.RED, E.LightState.ORANGE_TO_RED)


@dataclass
class Parked:
    id: int
    pos: np.ndarray
    y: float
    yaw: float
    body: Box
    is_trailer: bool = False


def rect(c, yaw: float, length: float, width: float) -> np.ndarray:
    """Corners of a box centred at c (x, z), heading yaw: front-left, front-right, rear-right, rear-left."""
    f = np.array([-math.sin(yaw), -math.cos(yaw)])
    r = np.array([math.cos(yaw), -math.sin(yaw)])
    hl, hw = length / 2.0, width / 2.0
    c = np.asarray(c, float)
    return np.array([c + f * hl - r * hw, c + f * hl + r * hw, c - f * hl + r * hw, c - f * hl - r * hw])


class TrafficSim:
    """Advances the agents; owned by the World."""

    def __init__(self, world) -> None:
        self.world = world
        self.agents: list[Agent] = []
        self.lights: list[Light] = []
        self.parked: list[Parked] = []
        self.map_lights = None          # scenarios.MapLights or None: mapped lights instantiated on approach

    def sync_lights(self) -> None:
        """Add the mapped lights the `map_lights` source instantiates around the player (each once)."""
        if self.map_lights is None:
            return
        s = self.world.plant.s
        self.lights.extend(self.map_lights.new_near(s.x, s.z, self.lights))

    def add(self, a: Agent) -> Agent:
        a.pos, a.yaw = a.pose()
        self.agents.append(a)
        return a

    # ---------------------------------------------------------------- leaders
    def _player_boxes(self) -> list[np.ndarray]:
        return self.world.player_polys()

    def _leader(self, ag: Agent, t: float) -> tuple[float | None, float]:
        """(gap to the nearest obstacle ahead on the agent's lane, its speed along the lane)."""
        best_gap, best_v = None, 0.0
        front = ag.s + ag.half_len
        half_w = ag.body.width / 2.0
        v = max(ag.v, 0.0)          # s* bound for a standing leader (dv = v)
        horizon = (ag.idm.s0 + v * ag.idm.T + v * v / (2.0 * math.sqrt(ag.idm.a * ag.idm.b))) / math.sqrt(LEADER_TOL)
        p_ag, tg = ag.lane.at(ag.s)

        def consider(poly: np.ndarray, yw: float, v: float) -> None:
            nonlocal best_gap, best_v
            c = poly.mean(axis=0)
            rel = c - p_ag
            ext = float(np.max(np.linalg.norm(poly - c, axis=1)))
            if float(rel @ tg) + ext < 0.0 or float(np.linalg.norm(rel)) > horizon + ext + ag.half_len:
                return                       # behind us / beyond the horizon
            ss, ls = [], []
            for q in poly:
                s_q, l_q = ag.lane.project(q, ag.s, horizon + 30.0)
                ss.append(s_q)
                ls.append(l_q)
            if max(ls) < -half_w or min(ls) > half_w:
                return                       # no lateral overlap with our lane band
            if max(ss) <= front:
                return                       # not ahead of our front
            gap = min(ss) - front
            if gap > horizon:
                return
            if best_gap is None or gap < best_gap:
                fo = np.array([-math.sin(yw), -math.cos(yw)])
                best_gap, best_v = gap, v * float(fo @ tg)

        for o in self.agents:
            if o is ag:
                continue
            for c, yw, bx in o.boxes():
                consider(rect(c, yw, bx.length, bx.width), yw, o.v)
        for pk in self.parked:
            consider(rect(pk.pos, pk.yaw, pk.body.length, pk.body.width), pk.yaw, 0.0)
        if ag.sees_player:
            v_p, _ = self.world.player_speed_heading()
            for poly, yw in self._player_boxes():
                consider(poly, yw, v_p)
        for key, s_stop in ag.stops:
            lt = next((l for l in self.lights if l.key == key), None)
            if lt is not None and lt.is_stop(t):
                gap = s_stop - front
                if gap > -0.5 and (best_gap is None or gap < best_gap):
                    best_gap, best_v = max(gap, 0.0), 0.0
        return best_gap, best_v

    # ---------------------------------------------------------------- step
    def step(self, t: float, dt: float) -> None:
        self.sync_lights()
        accs = []
        for ag in self.agents:
            if ag.stopped:
                accs.append(0.0)
                continue
            cmd = None
            for sc in ag.speed_cmds:
                if sc.started is None and ((sc.t0 is not None and t >= sc.t0) or
                                           (sc.trigger is not None and sc.trigger(self.world, ag))):
                    sc.started = t
                if sc.started is not None:
                    cmd = sc
            if ag.t_free is not None and t < ag.t_free:
                gap, vl = None, 0.0
            else:
                gap, vl = self._leader(ag, t)
            if cmd is not None:
                a_cmd = float(np.clip((cmd.v - ag.v) / dt, -cmd.rate, cmd.rate))
                if gap is not None:
                    a_cmd = min(a_cmd, ag.idm.accel(ag.v, gap, vl))
                accs.append(a_cmd)
                continue
            accs.append(ag.idm.accel(ag.v, gap, vl))
        for ag, acc in zip(self.agents, accs):
            if ag.stopped:
                ag.v, ag.acc = 0.0, 0.0
            else:
                v1 = max(0.0, ag.v + acc * dt)
                ag.s += 0.5 * (ag.v + v1) * dt
                ag.acc = (v1 - ag.v) / dt
                ag.v = v1
            self._shift(ag, t)
            ag.pos, ag.yaw = ag.pose()

    def _shift(self, ag: Agent, t: float) -> None:
        for sh in ag.shifts:
            if sh.started is None:
                go = (sh.t0 is not None and t >= sh.t0) or (sh.trigger is not None and sh.trigger(self.world, ag))
                if go:
                    sh.started = t
                    p, _ = ag.lane.at(ag.s)
                    s_new, _ = sh.target.project(p)
                    ag.lat_from = ag.lane
                    ag.lane = sh.target
                    ag.s = s_new
                    ag.stops = []
            if sh.started is not None:
                ag.lat_w = float(quintic((t - sh.started) / max(sh.duration, 1e-6)))
                if ag.lat_w >= 1.0:
                    ag.lat_from = None
        # finished shifts are dropped
        ag.shifts = [sh for sh in ag.shifts if sh.started is None or ag.lat_w < 1.0]

    # ---------------------------------------------------------------- geometry for checks
    def polys(self) -> list[tuple[str, np.ndarray]]:
        """(tag, corners) of every AI / parked box (tags: "v<id>", "v<id>t<k>", "p<id>")."""
        out = []
        for ag in self.agents:
            for k, (c, yw, bx) in enumerate(ag.boxes()):
                out.append((f"v{ag.id}" + (f"t{k}" if k else ""), rect(c, yw, bx.length, bx.width)))
        for pk in self.parked:
            out.append((f"p{pk.id}", rect(pk.pos, pk.yaw, pk.body.length, pk.body.width)))
        return out

    def velocity_of(self, tag: str) -> np.ndarray:
        if tag.startswith("v"):
            aid = int(tag[1:].split("t")[0])
            ag = next(a for a in self.agents if a.id == aid)
            return ag.v * np.array([-math.sin(ag.yaw), -math.cos(ag.yaw)])
        return np.zeros(2)


class SimTraffic:
    """Drop-in for ets2la_mem.ETS2LA (read-only plugin client), backed by the world's TrafficSim."""

    def __init__(self, world, keep_open: bool = False, read_retries: int = 4) -> None:
        self.world = world
        self.keep_open = keep_open
        self.read_retries = read_retries
        self.last_error: dict[str, int] = {}

    def close(self) -> None:
        pass

    def __enter__(self) -> "SimTraffic":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def is_loaded(self) -> bool:
        return self.world.ets2la_loaded

    def available(self) -> dict[str, bool]:
        return {name: self.world.ets2la_loaded for name in E.BLOCKS}

    def raw(self, name: str):
        return None

    def status(self) -> E.PluginStatus | None:
        return E.PluginStatus(1620, False, False) if self.world.ets2la_loaded else None

    @property
    def feed_range(self) -> float:
        """R̂ of this feed (m, architecture.md 2.4.2, rd39): every light within this horizontal distance of the rear-axle
        centre is in `semaphores()` while fewer than 40 are gathered (`World.feed_range`; inf = every light).
        The scenario's stated value, read by the stack from the feed it is given; the sim never writes it to
        knowledge (only live first reports may lower the stored R̂)."""
        return self.world.feed_range

    def _ref(self) -> tuple[float, float, float]:
        s = self.world.plant.s
        return (s.x, s.y, s.z)

    def _sorted(self, items):
        r = self._ref()
        items = sorted(items, key=lambda o: math.dist(o.position if hasattr(o, "position") else o.world_position, r))
        return items[:MAX_LIST]

    def traffic(self) -> list[E.Vehicle] | None:
        if not self.world.ets2la_loaded:
            return None
        tr = self.world.traffic
        out = []
        for ag in tr.agents:
            bxs = ag.boxes()
            trailers = []
            for c, yw, bx in bxs[1:]:
                q = quat_yaw(yw)
                trailers.append(E.Trailer(float(c[0]), self.world.height_at(c) + bx.height / 2.0, float(c[1]),
                                          *q, bx.width, bx.height, bx.length))
            c, yw, bx = bxs[0]
            q = quat_yaw(yw)
            out.append(E.Vehicle(float(c[0]), self.world.height_at(c) + bx.height / 2.0, float(c[1]), *q,
                                 bx.width, bx.height, bx.length, float(ag.v), float(ag.acc), int(ag.id),
                                 False, False, len(trailers), tuple(trailers)))
        return self._sorted(out)

    def parked(self) -> list[E.ParkedVehicle] | None:
        if not self.world.ets2la_loaded:
            return None
        out = []
        for pk in self.world.traffic.parked:
            q = quat_yaw(pk.yaw)
            out.append(E.ParkedVehicle(float(pk.pos[0]), pk.y + pk.body.height / 2.0, float(pk.pos[1]), *q,
                                       pk.body.width, pk.body.height, pk.body.length, int(pk.id), pk.is_trailer))
        return self._sorted(out)

    def semaphores(self) -> list[E.Semaphore] | None:
        """The lights within the gathering range `World.semaphore_range` of the player (horizontal
        distance; None: every light), nearest-first, at most 40."""
        if not self.world.ets2la_loaded:
            return None
        self.world.traffic.sync_lights()
        out = []
        t = self.world.clock.now()
        rng = getattr(self.world, "semaphore_range", None)
        s = self.world.plant.s
        for lt in self.world.traffic.lights:
            X, Z = float(lt.pos[0]), float(lt.pos[1])
            if rng is not None and math.hypot(X - s.x, Z - s.z) > rng:
                continue
            cx, cz = math.floor(X / E.SECTOR_SIZE), math.floor(Z / E.SECTOR_SIZE)
            st, rem = lt.state_at(t)
            q = quat_yaw(lt.yaw)
            out.append(E.Semaphore(X - cx * E.SECTOR_SIZE, lt.y, Z - cz * E.SECTOR_SIZE, int(cx), int(cz), *q,
                                   int(lt.kind), float(rem), int(st), int(lt.id)))
        return self._sorted(out)

    def camera(self):
        return None

    def route(self) -> list[E.RouteItem] | None:
        return [] if self.world.ets2la_loaded else None
