"""Leaving company yards autonomously.

Company prefabs usually have no nav curves and the small obstacles inside them (lamp posts,
bollards, gate islands) are part of the prefab model, which the map export does not contain. So:

* prior map: the yard outline (largest map-point ring of the prefab) bounds the drivable area,
  small map-point rings (booths, islands, pads) are obstacles, gate exit lanes come from the
  connector prefab/road at each yard node;
* learned map: every collision is recorded as an obstacle disc in *prefab-local* coordinates in
  data/yard_obstacles.json, so every yard built from the same prefab benefits;
* planner: hybrid A* over (x, z, heading, trailer articulation) with tractor–trailer kinematics,
  forward arcs plus reversing along trailer arcs (RevArcCtl: the executor's closed loop is
  simulated, so planned and driven reverse segments agree), collision-checking the swept truck
  and trailer bodies;
* executor (autopilot.leave_yard): drives the plan, and on damage records the contact,
  backs off and replans.
"""
from __future__ import annotations

import heapq
import json
import math
import os
from dataclasses import dataclass, field

import numpy as np
from matplotlib.path import Path as MplPath
from scipy import ndimage

from .lateral import C_PTS, K_PTS, MAX_DELTA, V_PTS
from .mapdata import MapData

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OBST_FILE = os.path.join(ROOT, "data", "yard_obstacles.json")
TAU = 2 * math.pi


# ------------------------------------------------------------------ vehicle model
@dataclass
class Rig:
    """Truck + trailer footprint in local coordinates (z positive = backwards, SCS convention)."""
    rear_axle_z: float = 2.17
    hook_z: float = 2.03
    truck_front: float = -2.95
    truck_rear: float = 3.4
    truck_half_w: float = 1.3
    has_trailer: bool = True
    kingpin_to_axle: float = 7.92
    trailer_hook_z: float = -5.07     # kingpin position in trailer-local z
    trailer_front: float = -6.3
    trailer_rear: float = 7.3
    trailer_half_w: float = 1.3

    @classmethod
    def from_telemetry(cls, t) -> "Rig":
        r = cls()
        if t.truck_cfg_valid and t.wheel_count:
            rz = [t.wheel_pos[i][2] for i in range(t.wheel_count) if not t.wheel_steerable[i]]
            fz = [t.wheel_pos[i][2] for i in range(t.wheel_count) if t.wheel_steerable[i]]
            if rz:
                r.rear_axle_z = float(np.mean(rz))
            if fz:
                r.truck_front = float(np.mean(fz)) - 1.35
            r.hook_z = float(t.hook_position[2])
        tr = t.trailer[0]
        r.has_trailer = bool(tr.connected)
        if tr.connected and tr.cfg_valid and tr.wheel_count:
            az = float(np.mean([tr.wheel_pos[i][2] for i in range(tr.wheel_count)]))
            r.trailer_hook_z = float(tr.hook_position[2])
            r.kingpin_to_axle = az - r.trailer_hook_z
            r.trailer_front = r.trailer_hook_z - 1.25
            r.trailer_rear = az + 3.2
        return r

    @property
    def wheelbase(self) -> float:
        """Steered axle to driven axle group (truck_front is the steered axle - 1.35 m)."""
        return self.rear_axle_z - (self.truck_front + 1.35)

    @property
    def hitch_offset(self) -> float:
        """Fifth wheel behind the driven axle (m; negative = ahead of it)."""
        return self.hook_z - self.rear_axle_z


def fwd(a: float) -> np.ndarray:
    return np.array([-math.sin(a), -math.cos(a)])


def right(a: float) -> np.ndarray:
    return np.array([math.cos(a), -math.sin(a)])


@dataclass
class RigState:
    x: float            # truck origin (telemetry placement)
    z: float
    a: float            # truck yaw = 2*pi*heading_fraction
    at: float           # trailer yaw

    @property
    def art(self) -> float:
        return math.atan2(math.sin(self.a - self.at), math.cos(self.a - self.at))


_RECT_LOCAL: dict = {}


def _rect_local(z0: float, z1: float, hw: float, step: float) -> np.ndarray:
    k = (z0, z1, hw, step)
    pts = _RECT_LOCAL.get(k)
    if pts is None:
        zs = np.arange(z0, z1 + 1e-6, step)
        xs = np.arange(-hw, hw + 1e-6, step)
        pts = [(-hw, z) for z in zs] + [(hw, z) for z in zs] + [(x, z0) for x in xs] + [(x, z1) for x in xs]
        pts = _RECT_LOCAL[k] = np.array(pts)
    return pts


def _rect(c: np.ndarray, a: float, z0: float, z1: float, hw: float, step: float = 0.7) -> np.ndarray:
    # c + x * right(a) - z * fwd(a), with the local outline cached (the planner calls this a lot)
    pts = _rect_local(z0, z1, hw, step)
    ca, sa = math.cos(a), math.sin(a)
    return np.stack([c[0] + pts[:, 0] * ca + pts[:, 1] * sa, c[1] - pts[:, 0] * sa + pts[:, 1] * ca], axis=1)


def footprint(rig: Rig, s: RigState) -> np.ndarray:
    p = np.array([s.x, s.z])
    pts = [_rect(p, s.a, rig.truck_front, rig.truck_rear, rig.truck_half_w)]
    if rig.has_trailer:
        king = p - fwd(s.a) * rig.hook_z
        tpos = king + fwd(s.at) * rig.trailer_hook_z
        pts.append(_rect(tpos, s.at, rig.trailer_front, rig.trailer_rear, rig.trailer_half_w))
    return np.vstack(pts)


def footprints(rig: Rig, states: list) -> np.ndarray:
    """(len(states), N, 2): footprint() of several states at once (same point order)."""
    x = np.array([q.x for q in states])[:, None]
    z = np.array([q.z for q in states])[:, None]
    a = np.array([q.a for q in states])[:, None]
    ca, sa = np.cos(a), np.sin(a)
    tl = _rect_local(rig.truck_front, rig.truck_rear, rig.truck_half_w, 0.7)
    X = [x + tl[:, 0] * ca + tl[:, 1] * sa]
    Z = [z - tl[:, 0] * sa + tl[:, 1] * ca]
    if rig.has_trailer:
        at = np.array([q.at for q in states])[:, None]
        cb, sb = np.cos(at), np.sin(at)
        # kingpin = p - fwd(a) * hook_z; trailer origin = kingpin + fwd(at) * trailer_hook_z
        tx = x + sa * rig.hook_z - sb * rig.trailer_hook_z
        tz = z + ca * rig.hook_z - cb * rig.trailer_hook_z
        ll = _rect_local(rig.trailer_front, rig.trailer_rear, rig.trailer_half_w, 0.7)
        X.append(tx + ll[:, 0] * cb + ll[:, 1] * sb)
        Z.append(tz - ll[:, 0] * sb + ll[:, 1] * cb)
    return np.stack([np.concatenate(X, axis=1), np.concatenate(Z, axis=1)], axis=2)


def step_rig(rig: Rig, s: RigState, ds: float, kappa: float) -> RigState:
    """Move the truck's rear axle by ds (negative = reverse) along curvature kappa (>0 = right)."""
    sa, ca = math.sin(s.a), math.cos(s.a)
    fx, fz = -sa, -ca                                   # fwd(s.a)
    rx, rz = s.x - fx * rig.rear_axle_z, s.z - fz * rig.rear_axle_z
    kx, kz = s.x - fx * rig.hook_z, s.z - fz * rig.hook_z
    if abs(kappa) < 1e-6:
        rx, rz = rx + fx * ds, rz + fz * ds
        a = s.a
    else:
        a = s.a - kappa * ds
        # exact arc for the rear axle: centre at rear + right(s.a) * R
        R = 1.0 / kappa
        cx, cz = rx + ca * R, rz - sa * R
        rx, rz = cx - math.cos(a) * R, cz + math.sin(a) * R
    f2x, f2z = -math.sin(a), -math.cos(a)
    px, pz = rx + f2x * rig.rear_axle_z, rz + f2z * rig.rear_axle_z
    at = a              # no trailer: keep the (virtual) trailer in line, art = 0
    if rig.has_trailer:
        at = s.at
        # the trailer axle is dragged (tractrix step): it stays put, the trailer points at the new kingpin
        L2 = rig.kingpin_to_axle
        dx = px - f2x * rig.hook_z - (kx + math.sin(s.at) * L2)
        dz = pz - f2z * rig.hook_z - (kz + math.cos(s.at) * L2)
        if dx * dx + dz * dz > 1e-12:
            at = math.atan2(-dx, -dz)
    return RigState(px, pz, a, at)


# ------------------------------------------------------------------ reversing along an arc
REV_KMAX = 0.15          # curvature at full lock (approx. tan(31 deg) / 3.9 m wheelbase)
REV_ART_MAX = 70.0       # autopilot.reverse_arc aborts beyond this articulation
REV_KAPPAS = (0.0, 1 / 25.0, -1 / 25.0, 1 / 14.0, -1 / 14.0)   # planner: trailer path curvatures
REV_V = 1.1              # nominal reversing speed (autopilot.reverse_arc keeps ~0.85-1.2 m/s)
REV_DS = 0.25            # planner integration step of the closed loop (m of rear-axle travel)
# steering actuator as seen by the controller: lateral.SteerActuator (tau 0.25 s, reference smoothing
# 0.15 s, 0.06 s delay) on the identified rate model -> first order lag + rate limit k(v), self-centring c(v)
REV_ACT_TAU = 0.3


def _wrap(a: float) -> float:
    return math.atan2(math.sin(a), math.cos(a))


_ACT: dict = {}


def _act_model(v: float) -> tuple[float, float]:
    """Steering rate gain k and self-centring c (lateral.py's identified model) at speed v."""
    r = _ACT.get(v)
    if r is None:
        r = _ACT[v] = (float(np.interp(abs(v), V_PTS, K_PTS)), float(np.interp(abs(v), V_PTS, C_PTS)))
    return r


class RevArcCtl:
    """Reverse so that the TRAILER follows an arc of curvature `kappa_t` (1/m, + = right, the
    step_rig convention: the centre of the turn is on the trailer's right; 0 = straight back).
    Without a trailer the truck itself follows the arc.

    Executed by autopilot.reverse_arc on the real truck and simulated (identically) by the planner,
    so a planned reverse segment ends where the truck will. Angles left (CCW) positive, curvatures
    here left positive; phi = truck yaw - trailer yaw (RigState.art).

    Truck-trailer reverse kinematics (rear axle as reference, s = distance backwards, L2 kingpin to
    trailer axle, M fifth wheel behind the driven axle, k1 = truck curvature):
        dphi/ds = sin(phi)/L2 - k1 (1 + M cos(phi)/L2)        (unstable: phi grows at 1/L2 per m)
        dth2/ds = -(sin(phi) - M k1 cos(phi)) / L2
    Steady state for trailer curvature k: phi_ss = atan(L2 k) + asin(M k / sqrt(1 + (L2 k)^2)),
    k1_ss(phi) = sin(phi) / (L2 + M cos(phi)); the whole rig then turns at k1_ss per metre.

    Cascade (x1 = th2 - th2_ref trailer heading error, x2 = phi - phi_ss):
      inner  k1 = k1_ss(phi_ref) + K_PHI * (phi - phi_ref): x2 decays at a = K_PHI - 1/L2 per m,
             turning the trailer by -x2 / (a L2) on the way;
      outer  phi_ref = phi_ss + clip(K_TH * e), e = x1 - x2 / (a L2): the heading error the
             trailer will be left with once the articulation has settled. Linearised, e decays at
             K_TH / L2 per m independently of the inner loop, so an initial articulation does not
             make the trailer swing back; th2_ref starts at th2_0 - x2_0 / (a L2) (e = 0) and
             advances by -k1_ss per metre. The outer loop only removes model error.
             Anti-windup: while |x2| > PHI_LIN (big swings saturate the steering, the linear
             prediction is poor) th2_ref is re-anchored so that e = 0.
      wheels delta_ref = atan(L * clip(k1, +-REV_KMAX))  -> lateral.SteerActuator
    """
    K_PHI = 0.6                      # 1/m
    K_TH = 1.0
    TH_FB_MAX = math.radians(12.0)
    PHI_REF_MAX = math.radians(45.0)
    PHI_LIN = math.radians(12.0)

    def __init__(self, rig: Rig, kappa_t: float) -> None:
        self.kappa_t = float(kappa_t)
        self.trailer = bool(rig.has_trailer)
        self.L = max(rig.wheelbase, 1.0)
        self.L2 = max(rig.kingpin_to_axle, 1.0)
        self.M = rig.hitch_offset
        kl = -self.kappa_t
        if self.trailer:
            q = self.L2 * kl
            self.phi_ss = math.atan(q) + math.asin(max(-1.0, min(1.0, self.M * kl / math.sqrt(1.0 + q * q))))
            self.k1_ss = self.kappa1(self.phi_ss)
        else:
            self.phi_ss = 0.0
            self.k1_ss = max(-REV_KMAX, min(REV_KMAX, kl))
        self.c_tr = 1.0 / (max(self.K_PHI - 1.0 / self.L2, 0.05) * self.L2)   # x2 -> heading change

    def kappa1(self, phi: float) -> float:
        """Truck curvature (left +) that holds articulation phi."""
        return math.sin(phi) / (self.L2 + self.M * math.cos(phi))

    def start(self, phi: float, th2: float) -> tuple[float, float]:
        """(th2_ref, first wheel angle command) - the executor pre-steers to the latter."""
        th_ref = th2 - (_wrap(phi - self.phi_ss) * self.c_tr if self.trailer else 0.0)
        d_ref, _, th_ref = self.command(phi, th2, th_ref)
        return th_ref, d_ref

    def advance(self, th_ref: float, ds_rev: float) -> float:
        """Move the trailer heading reference along by ds_rev m of rear-axle travel backwards."""
        return th_ref - self.k1_ss * ds_rev

    def command(self, phi: float, th2: float, th_ref: float) -> tuple[float, float, float]:
        """(front wheel angle reference (CCW +), articulation reference, updated th2_ref)."""
        if not self.trailer:
            return math.atan(self.L * self.k1_ss), 0.0, th_ref
        x2 = _wrap(phi - self.phi_ss)
        if abs(x2) > self.PHI_LIN:
            th_ref = th2 - x2 * self.c_tr          # anti-windup
        e = _wrap(th2 - th_ref) - x2 * self.c_tr
        fb = max(-self.TH_FB_MAX, min(self.TH_FB_MAX, self.K_TH * e))
        phi_ref = max(-self.PHI_REF_MAX, min(self.PHI_REF_MAX, self.phi_ss + fb))
        k1 = self.kappa1(phi_ref) + self.K_PHI * (phi - phi_ref)
        k1 = max(-REV_KMAX, min(REV_KMAX, k1))
        return math.atan(self.L * k1), phi_ref, th_ref

    def simulate(self, rig: Rig, s: RigState, th_ref: float, delta: float, dist: float,
                 v: float | None = None, ds: float | None = None) -> tuple[RigState, float, float]:
        """Reverse the kinematic rig `dist` m (rear axle) in closed loop, with the steering
        actuator model; returns (state, th_ref, wheel angle)."""
        v = REV_V if v is None else v
        ds = REV_DS if ds is None else ds
        k, c = _act_model(v)
        n = max(1, int(round(dist / ds)))
        h = dist / n
        dt = h / max(v, 0.2)
        lag = 1.0 - math.exp(-dt / REV_ACT_TAU)
        for _ in range(n):
            d_ref, _, th_ref = self.command(s.art, s.at, th_ref)
            want = (d_ref - delta) * lag
            delta += max((-k - c * delta) * dt, min((k - c * delta) * dt, want))
            delta = max(-MAX_DELTA, min(MAX_DELTA, delta))
            s = step_rig(rig, s, -h, -math.tan(delta) / self.L)
            th_ref = self.advance(th_ref, h)
        return s, th_ref, delta


def reverse_arc_path(rig: Rig, s: RigState, kappa_t: float, dist: float, sample: float = 0.5) -> list[RigState]:
    """Predicted states (every `sample` m) of autopilot.reverse_arc from a standstill at `s`."""
    ctl = RevArcCtl(rig, kappa_t)
    th_ref, delta = ctl.start(s.art, s.at)
    out = [s]
    n = max(1, int(round(dist / sample)))
    for _ in range(n):
        s, th_ref, delta = ctl.simulate(rig, s, th_ref, delta, dist / n)
        out.append(s)
    return out


# ------------------------------------------------------------------ yard map
def _rings(points: list[dict]) -> list[list[int]]:
    seen: set[int] = set()
    rings = []
    for i in range(len(points)):
        if i in seen or points[i]["type"] != "polygon":
            continue
        ring, cur, prev = [], i, None
        while cur not in seen:
            seen.add(cur)
            ring.append(cur)
            nb = [n for n in points[cur]["neighbors"] if n != prev]
            if not nb:
                break
            prev, cur = cur, nb[0]
        if len(ring) >= 3:
            rings.append(ring)
    return rings


def _area(p: np.ndarray) -> float:
    x, y = p[:, 0], p[:, 1]
    return 0.5 * abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))


_DESC_RAW: dict | None = None


def desc_raw(token: str) -> dict | None:
    global _DESC_RAW
    if _DESC_RAW is None:
        with open(os.path.join(ROOT, "data", "map", "europe-prefabDescriptions.json"), encoding="utf-8") as f:
            # all prefabs: parkings / hotels / gas stations have nav curves but are driven like yards
            _DESC_RAW = {d["token"]: {"mapPoints": d["mapPoints"], "spawnPoints": d["spawnPoints"]}
                         for d in json.load(f)}
    return _DESC_RAW.get(token)


def load_learned() -> dict:
    try:
        with open(OBST_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_learned(d: dict) -> None:
    os.makedirs(os.path.dirname(OBST_FILE), exist_ok=True)
    tmp = OBST_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1)
    os.replace(tmp, OBST_FILE)


def push_out(body: np.ndarray, x: float, z: float, r: float) -> tuple[float, float]:
    """Move a disc out of the vehicle footprint, away from the nearby body points' centroid."""
    near = body[np.hypot(body[:, 0] - x, body[:, 1] - z) < r + 4.0]
    if len(near) == 0:
        return x, z
    u = np.array([x, z]) - near.mean(axis=0)
    u = u / max(np.linalg.norm(u), 1e-6)
    for _ in range(40):
        if np.min(np.hypot(body[:, 0] - x, body[:, 1] - z)) >= r + 0.1:
            break
        x, z = x + u[0] * 0.2, z + u[1] * 0.2
    return float(x), float(z)


@dataclass
class Gate:
    pos: np.ndarray       # exit lane start (world)
    dir: np.ndarray       # unit outward direction
    node: int
    exit_dir: int


@dataclass
class YardMap:
    md: MapData
    pf: object
    res: float = 0.5
    margin: float = 0.35
    small_area: float = 220.0
    outline: np.ndarray = None
    obstacles: list = field(default_factory=list)
    padded: list = field(default_factory=list)
    gates: list = field(default_factory=list)
    learned: list = field(default_factory=list)    # world (x, z, r)

    def __post_init__(self):
        from .navigate import gate_lanes
        md, pf = self.md, self.pf
        self.xf = md.prefab_xform(pf)
        o = self.xf(np.array([[0.0, 0.0], [1.0, 0.0]]))
        self._o = o[0]
        ex = o[1] - o[0]
        self._rot = math.atan2(ex[1], ex[0])
        raw = desc_raw(pf.token) or {"mapPoints": [], "spawnPoints": []}
        mp = raw["mapPoints"]
        polys = []
        for ring in _rings(mp):
            pts = self.xf(np.array([[mp[i]["x"], mp[i]["y"]] for i in ring]))
            polys.append((pts, _area(pts), mp[ring[0]].get("color")))
        allpts = self.xf(np.array([[q["x"], q["y"]] for q in mp])) if mp else None
        if allpts is not None and len(allpts) >= 3:
            from scipy.spatial import ConvexHull
            hull = ConvexHull(allpts)
            self.outline = allpts[hull.vertices]
        # colour 2 rings are painted (hatched) islands - drivable; colour 3 is grass, which is
        # usually fenced or lined with lamp posts, so it gets an extra safety pad
        self.obstacles = [p for p, a, c in polys if a < self.small_area and c not in (2, "2")]
        self.padded = [any(np.array_equal(p, q) for q, a, c in polys if c in (3, "3")) for p in self.obstacles]
        for u in pf.nodes:
            n = md.nodes.get(u)
            if n is None:
                continue
            for p0, d in gate_lanes(md, pf, n):
                self.gates.append(Gate(np.asarray(p0, float), np.asarray(d, float), u, md._exit_dir(n, pf.uid)))
        for x, z, r in load_learned().get(pf.token, []):
            w = self.to_world(np.array([[x, z]]))[0]
            self.learned.append((float(w[0]), float(w[1]), float(r)))
        self._build_grid()

    # prefab-local <-> world
    def to_world(self, p: np.ndarray) -> np.ndarray:
        return self.xf(p)

    def to_local(self, p: np.ndarray) -> np.ndarray:
        c, s = math.cos(-self._rot), math.sin(-self._rot)
        q = p - self._o
        return np.stack([c * q[:, 0] - s * q[:, 1], s * q[:, 0] + c * q[:, 1]], axis=1)

    def learn(self, x: float, z: float, r: float, body: np.ndarray | None = None) -> None:
        """Record a contact. A repeated contact near a known obstacle means that obstacle is
        bigger than assumed: merge and grow it."""
        d = load_learned()
        lst = d.setdefault(self.pf.token, [])
        for i, (wx, wz, wr) in enumerate(self.learned):
            if math.hypot(wx - x, wz - z) < wr + 1.5:
                # the same object hit again: shift toward the new contact and grow a little
                x, z, r = 0.6 * wx + 0.4 * x, 0.6 * wz + 0.4 * z, min(3.0, max(wr, r) + 0.4)
                del self.learned[i]
                break
        if body is not None:
            # an obstacle cannot overlap the vehicle touching it: push it away from the nearest
            # body point (keep the size - shrinking it would let the planner graze it again)
            x, z = push_out(body, x, z, r)
        self.learned.append((x, z, r))
        lst.clear()
        for wx, wz, wr in self.learned:
            loc = self.to_local(np.array([[wx, wz]]))[0]
            lst.append([round(float(loc[0]), 2), round(float(loc[1]), 2), round(float(wr), 2)])
        save_learned(d)
        self._build_grid()

    def _build_grid(self) -> None:
        pts = [self.outline] if self.outline is not None else []
        pts += [np.array([g.pos + g.dir * 40.0]) for g in self.gates]
        allp = np.vstack(pts) if pts else np.zeros((1, 2))
        lo = allp.min(axis=0) - 25.0
        hi = allp.max(axis=0) + 25.0
        self.lo = lo
        nx, nz = (np.ceil((hi - lo) / self.res)).astype(int) + 1
        xs = lo[0] + np.arange(nx) * self.res
        zs = lo[1] + np.arange(nz) * self.res
        gx, gz = np.meshgrid(xs, zs, indexing="ij")
        cells = np.stack([gx.ravel(), gz.ravel()], axis=1)
        free = np.ones(len(cells), bool)
        if self.outline is not None:
            free = MplPath(self.outline).contains_points(cells)
        # gate corridors: the first 30 m of each exit lane (+ a mouth) are drivable
        for g in self.gates:
            rel = cells - g.pos
            along = rel @ g.dir
            lat = rel @ np.array([-g.dir[1], g.dir[0]])
            free |= (along > -12.0) & (along < 30.0) & (np.abs(lat) < 5.5)
        occ = ~free
        pad = np.zeros(len(cells), bool)
        for poly, pd in zip(self.obstacles, self.padded):
            m = MplPath(poly).contains_points(cells)
            if pd:
                pad |= m
            else:
                occ |= m
        if pad.any():
            occ |= ndimage.binary_dilation(pad.reshape(gx.shape), iterations=2).ravel()
        for x, z, r in self.learned:
            occ |= np.hypot(cells[:, 0] - x, cells[:, 1] - z) < r
        occ = occ.reshape(nx, nz)
        # inflate by the safety margin
        dist = ndimage.distance_transform_edt(~occ) * self.res
        self.occ = dist < self.margin
        self.clear = dist          # distance to the nearest obstacle (m)
        self.shape = occ.shape

    def clearance(self, pts: np.ndarray) -> float:
        ij = np.clip(self.cells(pts), 0, np.array(self.shape) - 1)
        return float(self.clear[ij[:, 0], ij[:, 1]].min())

    def cells(self, pts: np.ndarray) -> np.ndarray:
        return np.floor((pts - self.lo) / self.res + 0.5).astype(int)

    def collides(self, pts: np.ndarray, ignore: np.ndarray | None = None) -> bool:
        ij = self.cells(pts)
        if (ij < 0).any() or (ij[:, 0] >= self.shape[0]).any() or (ij[:, 1] >= self.shape[1]).any():
            return True
        hit = self.occ[ij[:, 0], ij[:, 1]]
        if ignore is not None:
            hit &= ~ignore[ij[:, 0], ij[:, 1]]
        return bool(hit.any())

    def hits(self, pts: np.ndarray) -> int:
        """Number of footprint points in occupied (or off-grid) cells."""
        ij = self.cells(pts)
        out = (ij[:, 0] < 0) | (ij[:, 1] < 0) | (ij[:, 0] >= self.shape[0]) | (ij[:, 1] >= self.shape[1])
        ij = np.clip(ij, 0, np.array(self.shape) - 1)
        return int(out.sum() + self.occ[ij[:, 0], ij[:, 1]][~out].sum())

    def occupied_near(self, c: np.ndarray, rad: float) -> int:
        ij = self.cells(np.array([c]))[0]
        k = int(math.ceil(rad / self.res))
        i0, i1 = max(ij[0] - k, 0), min(ij[0] + k + 1, self.shape[0])
        j0, j1 = max(ij[1] - k, 0), min(ij[1] + k + 1, self.shape[1])
        return int(self.occ[i0:i1, j0:j1].sum())

    def drop_overlapping_polys(self, pts: np.ndarray) -> None:
        """Painted map-point polygons under the truck are evidently not solid: drop them."""
        keep = [i for i, p in enumerate(self.obstacles) if not MplPath(p).contains_points(pts).any()]
        if len(keep) != len(self.obstacles):
            self.obstacles = [self.obstacles[i] for i in keep]
            self.padded = [self.padded[i] for i in keep]
            self._build_grid()

    def start_ignore(self, pts: np.ndarray, grow: int = 2) -> np.ndarray:
        m = np.zeros(self.shape, bool)
        ij = self.cells(pts)
        ok = (ij[:, 0] >= 0) & (ij[:, 1] >= 0) & (ij[:, 0] < self.shape[0]) & (ij[:, 1] < self.shape[1])
        m[ij[ok, 0], ij[ok, 1]] = True
        return ndimage.binary_dilation(m, iterations=grow) & self.occ


# ------------------------------------------------------------------ planner
@dataclass
class Segment:
    reverse: bool
    states: list            # RigState samples
    kappa: float = 0.0      # reverse: trailer path curvature for autopilot.reverse_arc (+ = right)

    @property
    def pts(self) -> np.ndarray:
        return np.array([[s.x, s.z] for s in self.states])

    @property
    def length(self) -> float:
        p = self.pts
        return float(np.sum(np.linalg.norm(np.diff(p, axis=0), axis=1))) if len(p) > 1 else 0.0


KAPPAS = (0.0, 1 / 30.0, -1 / 30.0, 1 / 16.0, -1 / 16.0, 1 / 10.0, -1 / 10.0)
REV_KAPPA_SWITCH = 10.0  # cost: a new reverse curvature = stop, pre-steer and replan when executed
H_WEIGHT = 1.3           # weighted A*
H_HEADING = 4.0          # heuristic cost per rad of heading error


def plan_exit(ym: YardMap, rig: Rig, start: RigState, gate: Gate | None = None, max_exp: int = 40000,
              step: float = 1.5, goal_in: float = 6.0, free_len: float = 6.0, time_limit: float = 20.0, log=print) -> tuple[list[Segment], Gate] | None:
    """Hybrid A* from `start` to a pose `goal_in` m down an exit lane with the rig straightened."""
    gates = [gate] if gate else ym.gates
    if not gates:
        return None
    goals = [(g, g.pos + g.dir * goal_in, math.atan2(-g.dir[0], -g.dir[1])) for g in gates]

    # goal region: anywhere on the exit road goal_in..goal_in+goal_len m past the gate, within
    # goal_lat of the lane centre (the road follower re-centres afterwards), roughly aligned
    goal_len, goal_lat = 16.0, 3.0

    gf = {id(g): (float(g.pos[0]), float(g.pos[1]), float(g.dir[0]), float(g.dir[1])) for g in gates}

    def _rel(s: RigState, g):
        px, pz, dx, dz = gf[id(g)]
        rx, rz = s.x - px, s.z - pz
        return rx * dx + rz * dz, -rx * dz + rz * dx

    def h(s: RigState) -> float:
        best = 1e9
        for g, gp, ga in goals:
            al, la = _rel(s, g)
            d = math.hypot(max(goal_in - al, 0.0, al - goal_in - goal_len), max(abs(la) - goal_lat + 1.0, 0.0))
            da = abs(math.atan2(math.sin(s.a - ga), math.cos(s.a - ga)))
            best = min(best, d + H_HEADING * da)
        return best

    def at_goal(s: RigState):
        for g, gp, ga in goals:
            al, la = _rel(s, g)
            if goal_in <= al <= goal_in + goal_len and abs(la) < goal_lat and \
               abs(math.atan2(math.sin(s.a - ga), math.cos(s.a - ga))) < math.radians(20) and \
               abs(s.art) < math.radians(20):
                return g
        return None

    def key(s: RigState, rev: bool):
        return (round(s.x / 1.0), round(s.z / 1.0), round(s.a / math.radians(7.5)) % 48,
                round(s.art / math.radians(12)), rev)

    fp0 = footprint(rig, start)
    ym.drop_overlapping_polys(fp0)
    ign = ym.start_ignore(fp0) if ym.collides(fp0) else None
    if ign is not None:
        log(f"yard planner: start touches {int(ign.sum())} occupied cells - ignored for the first {free_len} m")
    # reverse primitives: trailer arcs driven by autopilot.reverse_arc, simulated in closed loop
    # (RevArcCtl). Consecutive primitives of the same curvature are one executed segment, so the
    # controller state (trailer heading reference, wheel angle) is carried along; a new segment
    # starts from the pre-steered wheel angle.
    prims = [(k, False) for k in KAPPAS] + [(k, True) for k in REV_KAPPAS]
    ctls = {k: RevArcCtl(rig, k) for k in REV_KAPPAS}
    sub = 3
    open_ = [(h(start), 0.0, 0, start, None, None, None, 0.0, None)]
    parent: dict = {}
    seen: dict = {}
    cnt = 0
    import time as _time
    t_end = _time.monotonic() + time_limit
    while open_ and cnt < max_exp and _time.monotonic() < t_end:
        f_, g_, _, s, pk, prim, sub_states, trav, cst = heapq.heappop(open_)
        k = key(s, prim[1] if prim else False)
        if k in seen:
            continue
        seen[k] = True
        parent[k] = (pk, prim, sub_states)
        gate_hit = at_goal(s)
        if gate_hit is not None:
            # reconstruct
            chain = []
            kk = k
            while kk is not None:
                pk2, prim2, subs = parent[kk]
                if prim2 is not None:
                    chain.append((prim2, subs))
                kk = pk2
            chain.reverse()
            segs: list[Segment] = []
            for prim2, subs in chain:
                rev = prim2[1]
                kap = prim2[0] if rev else 0.0
                if segs and segs[-1].reverse == rev and segs[-1].kappa == kap:
                    segs[-1].states.extend(subs)
                else:
                    segs.append(Segment(rev, ([segs[-1].states[-1]] if segs else [start]) + list(subs), kap))
            log(f"yard planner: {cnt} expansions, {len(segs)} segments "
                f"{[('R' if sg.reverse else 'F') + str(round(sg.length)) + (f'({sg.kappa:+.2f})' if sg.kappa else '') for sg in segs]}")
            return segs, gate_hit
        cnt += 1
        h_par = ym.hits(footprint(rig, s)) if ign is not None and trav < free_len else 0
        for kap, rev in prims:
            if rev and abs(s.art) > math.radians(REV_ART_MAX):
                continue        # the executor would abort
            ss, states = s, []
            ok = True
            ds = (-step if rev else step) / sub
            cst2 = None
            if rev:
                ctl = ctls[kap]
                th_ref, dl = cst if prim == (kap, True) and cst is not None else ctl.start(s.art, s.at)
            escaping = ign is not None and trav + step < free_len
            fp = None
            for _ in range(sub):
                if rev:
                    ss, th_ref, dl = ctl.simulate(rig, ss, th_ref, dl, -ds)
                else:
                    ss = step_rig(rig, ss, ds, kap)
                if abs(ss.art) > math.radians(65):
                    ok = False
                    break
                if escaping:
                    # escaping from a start in contact: only moves that do not dig deeper
                    fp = footprint(rig, ss)
                    hn = ym.hits(fp)
                    if hn > h_par:
                        ok = False
                        break
                states.append(ss)
            if ok and key(ss, rev) in seen:
                continue        # would be dropped when popped anyway: skip the collision check
            if ok and not escaping:
                fps = footprints(rig, states)          # all substeps in one collision query
                ok = not ym.collides(fps.reshape(-1, 2))
                fp = fps[-1]
            fpe = fp
            if ok and ign is not None and trav + step < free_len:
                hn = ym.hits(fpe)
                ok = hn == 0 or hn < h_par      # each escape step must back away, not slide along
            if not ok:
                continue
            if rev:
                cst2 = (th_ref, dl)
            cost = step * (4.0 if rev else 1.0) + 0.6 * step * abs(kap) * 10
            # keep away from obstacles: the map and contact estimates are only accurate to ~1 m
            cost += step * 4.0 * max(0.0, 1.6 - ym.clearance(fpe))
            if hasattr(ym, "penalty"):
                cost += step * ym.penalty(fpe)
            if prim is not None and prim[1] != rev:
                cost += 8.0
            if prim is not None and prim[0] != kap:
                cost += 0.4
                if rev and prim[1]:
                    cost += REV_KAPPA_SWITCH
            g2 = g_ + cost
            heapq.heappush(open_, (g2 + H_WEIGHT * h(ss), g2, cnt * 16 + len(open_) % 16, ss, k, (kap, rev), states,
                                   trav + step, cst2))
    log(f"yard planner: no path after {cnt} expansions")
    return None


# ------------------------------------------------------------------ contact estimation
def contact_point(rig: Rig, s: RigState, part: str, steer: float, reverse: bool, ym=None) -> tuple[float, float, float]:
    """Best guess of where an obstacle was hit, as a disc (x, z, r)."""
    p = np.array([s.x, s.z])
    f, r = fwd(s.a), right(s.a)
    if part == "truck":
        if reverse:
            c = p - f * rig.truck_rear
            return float(c[0]), float(c[1]), 1.4
        side = -1 if steer < -0.15 else (1 if steer > 0.15 else 0)
        if ym is not None:
            # a front corner rubbing something: take the corner with more known obstacles nearby
            score = {}
            for sd in (-1, 1):
                corner = p + f * (-rig.truck_front - 0.3) + r * sd * (rig.truck_half_w + 0.6)
                score[sd] = ym.occupied_near(corner, 2.5) + (0.5 if sd == side else 0.0)
            best = max(score, key=score.get)
            if score[best] > 0.5:
                c = p + f * (-rig.truck_front - 0.5) + r * best * (rig.truck_half_w + 0.9)
                return float(c[0]), float(c[1]), 0.9
        rad = 0.9 if side else 1.2
        c = p + f * (-rig.truck_front + rad) + r * side * rig.truck_half_w * 0.7
        return float(c[0]), float(c[1]), rad
    # trailer: rear end when reversing, else the side on the inside of the articulation
    king = p - f * rig.hook_z
    ft, rt = fwd(s.at), right(s.at)
    tpos = king + ft * rig.trailer_hook_z
    if reverse:
        c = tpos - ft * rig.trailer_rear
        return float(c[0]), float(c[1]), 1.4
    side = 1 if s.art < 0 else -1     # truck turned right of trailer -> trailer cuts right
    c = tpos - ft * 0.5 + rt * side * (rig.trailer_half_w + 0.3)
    return float(c[0]), float(c[1]), 1.2
