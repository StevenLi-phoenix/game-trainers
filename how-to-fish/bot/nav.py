"""nav.py -- on-island navigation: raycast-sampled walk grid, A* + string pulling, closed-loop WASD path following.

Uses ONLY read-only `raycast` queries (grid building) and player input
(WASD / Shift / Space / look_at); teleport is a LAST resort on the current island, counted and logged (see README, scope).

    from bot import nav
    r = nav.nav_go_to(gc, (x, y, z), tol=1.5, timeout=60)     # {ok, reason, teleports, replans, dist_walked, secs, ...}

    grid = nav.get_grid(gc)                       # load data/nav/island<k>_<cell>.npz or build it from the live island
    plan = nav.find_path(grid, start, goal)       # {ok, points[(x,y,z)], kinds[str], snapped_goal, ...}
    nav.walk_path(gc, plan, grid=grid)            # closed-loop following of a plan

Grid (NavGrid): cell size `cell` (default 0.5 m); per cell ground height H, surface gradient (GX, GZ = -n.x/n.y, -n.z/n.y),
`ok` (a capsule can stand there: slope <= 40 deg, not swimming depth, headroom) and 8 directed edges E[k, iz, ix]
(0 blocked, 1 walk, 2 jump up, 3 drop) classified from the step height between neighbours and verified with
horizontal sphere casts at knee and chest height (so thin walls, trunks, fences block; tall ledges need a jump).
Combat movement (the camera is never turned: keys are relative to the current camera yaw, so aiming can run in parallel):
    arena = nav.find_arena(grid, near, radius_min=6, max_dist=40, want_water=False)   # best open fighting spot / boss hook spot
    nav.kite_step(gc, grid, threat_pos, threat_vel, desired_range=(4, 8), arena=arena)  # every ~50 ms; nav.kite_stop(gc) in finally
    nav.dodge_line(gc, grid, threat_pos, threat_vel, safe_width=3.0)                  # side-step a telegraphed lunge
Player facts (PlayerMovement.cs + live inspect): capsule r=0.375 h=1.7, walk 5 / sprint 7.5 m/s, jumpForce 9 with 20 m/s^2
extra gravity -> ~1.3 m jump, slip/jump angle limit 45 deg, swimming when rigidbody y <= water height (ground <= water-0.87).
"""
from __future__ import annotations

import heapq
import json
import logging
import math
import os
import random
import threading
import time
from dataclasses import asdict, dataclass
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from . import paths
from .result import fail as _fail, ok as _ok

log = logging.getLogger(__name__)

# virtual-clock hooks (offline tests monkeypatch these two)
_now = time.time
_sleep = time.sleep

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "data", "nav")

NAV_VERSION = "nav-4"          # bump when sampling / classification changes: invalidates cached grids

# 8 directed moves (dx, dz) in cell units; the opposite of k is (k + 4) % 8
DIRS: List[Tuple[int, int]] = [(1, 0), (0, 1), (1, 1), (-1, 1), (-1, 0), (0, -1), (-1, -1), (1, -1)]
DIR_INDEX = {d: i for i, d in enumerate(DIRS)}
BLOCKED, WALK, JUMP, DROP = 0, 1, 2, 3
GAP = 4                              # sprint-jump ACROSS a hazard gap (lava): airborne, no contact -> no burn (see gap_leaps_from)
POCKET_CELLS = 60                    # components smaller than this (15 m^2 at 0.5 m cells) are 'pockets': never a useful start
DRY_MARGIN = 0.3                 # ground must be this far above the water surface to count as dry land for teleports / rescues
KIND_NAMES = {WALK: "walk", JUMP: "jump", DROP: "drop", GAP: "gap"}
# "leap" edges (fine grids only, cell <= LEAP_CELL_MAX): a hop over a steep riser / small gap between two standable cells that are NOT neighbours.
# A rock face of 50-60 deg is not climbable (the player slips; ground angle must be < 45 to jump) but a staircase of such risers <= ~1.2 m high
# with treads in between IS: hold W + Space (live-verified on Island 5: terrace -> ramp, 9.3 -> 17.9 m in 10 s).  A* sees them as JUMP / DROP edges.
LEAP_CELL_MAX = 0.3              # build leaps only on grids with cells this fine (the 0.5 m grids of islands 1-4 are unchanged)
LEAP_MAX_D = 1.45                # max horizontal distance of a leap (m); walk_path jumps once the landing waypoint is within 1.4 m
LEAP_UP = 1.15                   # max rise of a leap (apex of the player's jump is ~1.36 m)
LEAP_MIN_D = 0.45                # shorter hops are ordinary neighbour edges
LEAP_CLEAR = 0.35                # the terrain between take-off and landing must stay below max(h_a, h_b) + this
# "gap" leaps: a SPRINT-JUMP across lava / a burning pool (PlayerMovement: jump v0 9 m/s with 20 m/s^2 extra gravity -> g_eff 29.8, apex 1.36 m,
# 0.6 s in the air on the level; sprint 7.4 m/s -> ~4.4 m; the hand-walked crater route has 5-8 m airborne hops with a drop).  Fire is applied only
# while TOUCHING lava (MainLava / ExtraLava OnTrigger/CollisionStay -> ApplyNewFire), so a clean flight costs no hp.
GAP_V0, GAP_G, GAP_SPEED = 9.0, 29.8, 6.8      # take-off speed up, effective gravity, horizontal speed we plan with (7.4 sprint, minus margin)
GAP_MAX_D = 5.2                  # hard cap on the horizontal length of a gap leap (m)
GAP_MIN_D = 0.8                  # shorter ones are ordinary walk/leap edges
GAP_LAND_MARGIN = 0.5            # the landing cell must be this far from any hazard cell (m)
GAP_CLEAR = 0.2                  # feet clearance over the terrain along the arc (m)
GAP_RISK_M = 6.0                 # metres-equivalent A* adds per gap leap on top of the jump cost (a failed one = a lava bath)


@dataclass
class NavParams:
    cell: float = 0.5
    max_slope_deg: float = 40.0     # game: slipAngle = jumpAngle = 45
    step_walk: float = 0.20         # ledge height a rigidbody capsule just walks over
    jump_h: float = 1.10            # max ledge height we jump up (apex ~1.36 m)
    drop_h: float = 2.50            # max drop we step off
    swim_depth: float = 0.87        # rigidbody centre above feet: swimming when ground <= water_y - 0.87
    land_margin: float = 0.20       # ground above water_y + this is dry land
    cast_r: float = 0.30            # sphere radius of the edge / headroom casts (capsule r = 0.375)
    stand_r: float = 0.375          # player capsule radius (surface sampling: the capsule's bottom sphere resting on the ground)
    low_h: float = 0.50             # centre height of the knee sphere above the ground
    high_h: float = 1.30            # centre height of the chest sphere
    head_h: float = 1.70            # headroom test height
    wade_cost: float = 0.8          # extra cost multiplier for shallow-water cells
    wall_cost: float = 0.6          # extra cost multiplier for cells next to obstacles
    jump_cost: float = 2.0          # metres-equivalent added per jump edge
    drop_cost: float = 0.5


def params_key(p: NavParams) -> str:
    return "%s|%s" % (NAV_VERSION, json.dumps(asdict(p), sort_keys=True))


def build_leaps(grid: "NavGrid") -> Dict[int, List[Tuple[int, int, float]]]:
    """Leap edges {src flat cell: [(dst flat cell, JUMP | DROP, horizontal metres)]} between standable cells that are LEAP_MIN_D..LEAP_MAX_D apart
    (not neighbours) and not already joined by a walk edge chain: up by 0.2..LEAP_UP m (JUMP) or down by 0.2..drop_h (DROP), with no terrain
    in between higher than max(h_a, h_b) + LEAP_CLEAR.  Derived from H / ok only (nothing is stored in the .npz)."""
    c = grid.cell
    nz, nx = grid.nz, grid.nx
    H = np.where(np.isnan(grid.H), -1e9, grid.H).astype(np.float32)
    ok = grid.ok & ~grid.hz
    R = int(math.floor(LEAP_MAX_D / c + 1e-6))
    out: Dict[int, List[Tuple[int, int, float]]] = {}
    p = grid.params
    for dz in range(-R, R + 1):
        for dx in range(-R, R + 1):
            if max(abs(dx), abs(dz)) < 2 and math.hypot(dx, dz) * c < LEAP_MIN_D:
                continue
            d = math.hypot(dx, dz) * c
            if d > LEAP_MAX_D or d < LEAP_MIN_D:
                continue
            za, zb = _slices(nz, dz)
            xa, xb = _slices(nx, dx)
            dy = H[zb, xb] - H[za, xa]
            both = ok[za, xa] & ok[zb, xb]
            up = both & (dy > 0.2) & (dy <= LEAP_UP)
            dn = both & (dy < -0.2) & (-dy <= p.drop_h)
            cand = up | dn
            if not cand.any():
                continue
            top = np.maximum(H[za, xa], H[zb, xb]) + LEAP_CLEAR
            bridge = np.zeros(cand.shape, dtype=bool)               # at least one cell in between is NOT walkable (a steep riser / a crack)
            for t in (0.34, 0.67):
                mx, mz = int(round(dx * t)), int(round(dz * t))
                if (mx, mz) == (0, 0) or (mx, mz) == (dx, dz):
                    continue
                win = (slice(za.start + mz, za.stop + mz), slice(xa.start + mx, xa.stop + mx))
                cand &= H[win] <= top
                bridge |= ~grid.ok[win]
            cand &= bridge
            if not cand.any():
                continue
            iz_s, ix_s = np.nonzero(cand)
            # sources are indexed in the (za, xa) window; convert to absolute cell indices
            iz_abs = iz_s + (za.start or 0)
            ix_abs = ix_s + (xa.start or 0)
            upm = up[iz_s, ix_s]
            for izs, ixs, isup in zip(iz_abs.tolist(), ix_abs.tolist(), upm.tolist()):
                src = izs * nx + ixs
                dst = (izs + dz) * nx + (ixs + dx)
                out.setdefault(src, []).append((dst, JUMP if isup else DROP, d))
    return out


def _arc_y(ya: float, t: float) -> float:
    return ya + GAP_V0 * t - 0.5 * GAP_G * t * t


def gap_leaps_from(grid: "NavGrid", ix: int, iz: int, hazmask: Optional[np.ndarray] = None, *, headings: int = 16, max_d: float = GAP_MAX_D,
                   land_margin: float = GAP_LAND_MARGIN, runup: bool = True) -> List[dict]:
    """Sprint-jump options from cell (ix, iz) across the hazard cells of `hazmask` (default: static lava grid.hz): [{dst (jx, jz), d (horizontal m),
    heading (deg), dy, haz_m (metres of hazard flown over), t (flight s), takeoff (x, y, z), land (x, y, z)}].  A leap crosses >= 1 hazard cell, lands on
    a standable cell `land_margin` m clear of every hazard cell, clears the terrain along the ballistic arc (v0 9, g 29.8, 6.8 m/s over the ground)
    and needs a clean 1.5 m run-up behind the take-off.  The take-off cell itself must be standable and not hazardous."""
    hz = grid.hz if hazmask is None else hazmask
    nx, nz = grid.nx, grid.nz
    if not grid.inside(ix, iz) or not grid.ok[iz, ix] or hz[iz, ix]:
        return []
    c = grid.cell
    step = min(c, 0.25)
    ya = float(grid.H[iz, ix])
    out: List[dict] = []
    x0, z0 = grid.xz_of(ix, iz)
    kmax = int(max_d / step)
    for hi in range(headings):
        h = hi * 360.0 / headings
        r = math.radians(h)
        ux, uz = math.sin(r), math.cos(r)
        if runup:                                                  # 1.5 m behind us must be clean standable ground
            okr = True
            for b in (0.5, 1.0, 1.5):
                jx, jz = grid.cell_of(x0 - ux * b, z0 - uz * b)
                if not grid.inside(jx, jz) or not grid.ok[jz, jx] or hz[jz, jx] or abs(float(grid.H[jz, jx]) - ya) > 0.9:
                    okr = False
                    break
            if not okr:
                continue
        k0 = None
        for k in range(1, kmax + 1):
            jx, jz = grid.cell_of(x0 + ux * step * k, z0 + uz * step * k)
            if not grid.inside(jx, jz):
                break
            if hz[jz, jx]:
                if k0 is None:
                    k0 = k
                continue
            if k0 is None:
                continue                                           # still before the gap
            # first non-hazard cell after the gap
            if not grid.ok[jz, jx]:
                if grid.H[jz, jx] > ya + 1.0:                      # a wall: no landing
                    break
                continue
            d = k * step
            if d < GAP_MIN_D:
                break
            yb = float(grid.H[jz, jx])
            tt = d / GAP_SPEED
            if _arc_y(ya, tt) < yb + 0.05:                         # cannot get up there / not enough range
                break
            m = int(math.ceil(land_margin / c))                    # landing margin: no hazard within land_margin of the landing cell
            z_a, z_b, x_a, x_b = max(0, jz - m), min(nz, jz + m + 1), max(0, jx - m), min(nx, jx + m + 1)
            if hz[z_a:z_b, x_a:x_b].any():
                continue
            clear = True                                           # clearance of the terrain along the arc
            for q in range(1, k):
                px_, pz_ = grid.cell_of(x0 + ux * step * q, z0 + uz * step * q)
                if not grid.inside(px_, pz_):
                    clear = False
                    break
                if float(grid.H[pz_, px_]) > _arc_y(ya, step * q / GAP_SPEED) - GAP_CLEAR and not hz[pz_, px_]:
                    clear = False
                    break
            if not clear:
                continue
            out.append({"dst": (jx, jz), "d": d, "heading": h, "dy": yb - ya, "haz_m": (k - k0 + 1) * step, "t": tt,
                        "takeoff": (x0, ya, z0), "land": (x0 + ux * step * k, yb, z0 + uz * step * k)})
            break
    return out


def build_gap_leaps(grid: "NavGrid") -> Dict[int, List[Tuple[int, int, float]]]:
    """Static gap-leap edges {src flat: [(dst flat, GAP, d)]} across the grid's static hazard cells (grid.hz): take-offs = standable non-hazard cells within
    1.0 m of a hazard cell (the edge ring), 16 headings each."""
    if not grid.hz.any():
        return {}
    near = _dilate(grid.hz, max(1, int(round(1.0 / grid.cell)))) & grid.ok & ~grid.hz
    out: Dict[int, List[Tuple[int, int, float]]] = {}
    nx = grid.nx
    izs, ixs = np.nonzero(near)
    for iz, ix in zip(izs.tolist(), ixs.tolist()):
        for e in gap_leaps_from(grid, ix, iz):
            jx, jz = e["dst"]
            out.setdefault(iz * nx + ix, []).append((jz * nx + jx, GAP, e["d"]))
    return out


# --------------------------------------------------------------------------------------------------------------------
# grid
# --------------------------------------------------------------------------------------------------------------------
class NavGrid:
    """Walk grid of one island.  Arrays are indexed [iz, ix]; world x = x0 + ix*cell, z = z0 + iz*cell."""

    def __init__(self, H, GX, GZ, ok, E, cell, x0, z0, water_y, params: Optional[NavParams] = None, island: Optional[int] = None,
                 meta: Optional[dict] = None, hz: Optional[np.ndarray] = None):
        self.H = H.astype(np.float32)
        self.GX = GX.astype(np.float32)
        self.GZ = GZ.astype(np.float32)
        self.ok = ok.astype(bool)
        self.E = E.astype(np.uint8)
        self.hz = np.zeros(self.H.shape, dtype=bool) if hz is None else hz.astype(bool)     # lava / hazard cells (forbidden, already not ok)
        self.cell = float(cell)
        self.x0, self.z0 = float(x0), float(z0)
        self.water_y = float(water_y)
        self.params = params or NavParams(cell=cell)
        self.island = island
        self.meta = meta or {}
        self.nz, self.nx = self.H.shape
        self.learned = np.zeros(self.H.shape, dtype=bool)        # runtime-only blocked cells (stuck discs)
        self.learned_t: Dict[Tuple[int, int], float] = {}
        self._learned_ver = 0
        self._comp_cache = None
        self._banned: Dict[Tuple[int, int, int], Tuple[int, float]] = {}
        self._haz_entries: list = []                             # dynamic hazards (poison trail, lava pools, ...): see update_hazards
        self._haz_ver = 0
        self._haz_dirty = False
        self._blocked_cache = None
        self._haz_cost_d: Dict[int, float] = {}
        self.haz_forbid = np.zeros(self.H.shape, dtype=bool)         # inside the damage zone of a LIVE dynamic hazard (not a wall: a cost, see haz_rate)
        self.haz_cost = np.zeros(self.H.shape, dtype=np.float32)
        self.haz_life = np.full(self.H.shape, np.inf, dtype=np.float32)
        self.haz_rate = np.zeros(self.H.shape, dtype=np.float32)     # hp/s while standing there (dynamic hazards + static lava)
        self.haz_tail = np.zeros(self.H.shape, dtype=np.float32)     # seconds of damage that follow a contact there
        self.haz_kind = np.zeros(self.H.shape, dtype=np.int8)        # 0 none, 1 poison, 2 fire / lava, 3 other
        self.haz_end = np.zeros(self.H.shape, dtype=np.float32)      # seconds until the LAST hazard covering the cell expires (inf: permanent)
        self._haz_dmg_d: Dict[int, Tuple[float, float, float]] = {}  # flat cell -> (hp/s, seconds alive, tail hp) for A*
        self._derive()
        self._leaps: Dict[int, List[Tuple[int, int, float]]] = {}
        self._gap_done = False
        self._banned_leaps: Dict[Tuple[int, int], Tuple[int, float, float, float]] = {}
        if self.cell <= LEAP_CELL_MAX:
            self._leaps = build_leaps(self)
        _combine_hazards(self, None)

    @property
    def leaps(self) -> Dict[int, List[Tuple[int, int, float]]]:
        """Leap edges {src flat: [(dst flat, JUMP | DROP | GAP, horizontal m)]}.  The gap (sprint-jump over lava) edges are built on first use."""
        if not self._gap_done:
            self._gap_done = True
            try:
                for src, lst in build_gap_leaps(self).items():
                    self._leaps.setdefault(src, []).extend(lst)
            except Exception as e:                                   # never let the extra edges break planning
                log.warning("nav: gap leaps failed: %s", e)
        return self._leaps

    @leaps.setter
    def leaps(self, v):
        self._leaps = v
        self._gap_done = True

    # ---- derived
    def _derive(self):
        p = self.params
        self.dry = self.ok & (self.H > self.water_y + p.land_margin)
        self.wade = self.ok & ~self.dry
        # cells next to a hard obstacle (blocked edge towards a cell that is itself not just "water")
        nb = np.zeros(self.H.shape, dtype=np.int16)
        for k, (dx, dz) in enumerate(DIRS):
            e = self.E[k] == BLOCKED
            # an edge into plain deep water is not an obstacle
            tgt_ok = self._shift(self.ok, dx, dz, False)
            tgt_water = self._shift(self.H, dx, dz, 1e9) < self.water_y - p.swim_depth
            hard = e & ~(~tgt_ok & tgt_water)
            nb += (hard & self.ok).astype(np.int16)
        self.near = nb
        self.open = self.ok & (nb == 0)
        mult = 1.0 + p.wade_cost * self.wade + p.wall_cost * np.minimum(nb, 4) / 4.0
        self.mult = mult.astype(np.float32)
        self._E_bytes = [self.E[k].tobytes() for k in range(8)]
        self._mult_list = self.mult.ravel().tolist()
        self._ok_list = self.ok.ravel().tolist()

    def _shift(self, a, dx, dz, fill):
        """b[iz, ix] = a[iz+dz, ix+dx] (fill outside)."""
        out = np.full(a.shape, fill, dtype=a.dtype)
        nz, nx = a.shape
        zs, zd = (slice(0, nz - dz), slice(dz, nz)) if dz >= 0 else (slice(-dz, nz), slice(0, nz + dz))
        xs, xd = (slice(0, nx - dx), slice(dx, nx)) if dx >= 0 else (slice(-dx, nx), slice(0, nx + dx))
        out[zs, xs] = a[zd, xd]
        return out

    # ---- coordinates
    def cell_of(self, x: float, z: float) -> Tuple[int, int]:
        return int(round((x - self.x0) / self.cell)), int(round((z - self.z0) / self.cell))

    def xz_of(self, ix: int, iz: int) -> Tuple[float, float]:
        return self.x0 + ix * self.cell, self.z0 + iz * self.cell

    def inside(self, ix: int, iz: int) -> bool:
        return 0 <= ix < self.nx and 0 <= iz < self.nz

    def height_at(self, x: float, z: float) -> Optional[float]:
        ix, iz = self.cell_of(x, z)
        if not self.inside(ix, iz):
            return None
        h = float(self.H[iz, ix])
        return None if math.isnan(h) else h

    def point(self, ix: int, iz: int) -> Tuple[float, float, float]:
        x, z = self.xz_of(ix, iz)
        return (x, float(self.H[iz, ix]), z)

    @property
    def blocked(self) -> np.ndarray:
        """Cells nobody may step on right now: learned obstacles (stuck discs).  Hazards (poison, lava, fire) are NOT walls: they are a
        high planning cost (see haz_rate, HAZ_M_PER_HP, hazard_dmg_est) - they are sometimes passable."""
        return self.learned

    def passable(self, ix: int, iz: int) -> bool:
        return self.inside(ix, iz) and bool(self.ok[iz, ix]) and not self.blocked[iz, ix]

    # ---- learned obstacles (stuck discs), runtime only
    def components(self):
        """(labels[iz, ix] int32 (0 = not walkable), sizes{label: cells}) of the walkable cells joined by non-blocked edges (weak
        connectivity: one-way drops count).  Cached until a learned obstacle changes."""
        if self._comp_cache is not None and self._comp_cache[0] == self._learned_ver:
            return self._comp_cache[1], self._comp_cache[2]
        nx, nz = self.nx, self.nz
        okl = (self.ok & ~self.learned).ravel().tolist()
        Eb = self._E_bytes
        leaps = self.leaps
        labels = [0] * (nx * nz)
        sizes: Dict[int, int] = {}
        cur = 0
        for start in range(nx * nz):
            if not okl[start] or labels[start]:
                continue
            cur += 1
            labels[start] = cur
            stack = [start]
            n = 0
            while stack:
                c = stack.pop()
                n += 1
                iz, ix = divmod(c, nx)
                for k in range(8):
                    if Eb[k][c] == 0:
                        continue
                    dx, dz = DIRS[k]
                    jx, jz = ix + dx, iz + dz
                    if not (0 <= jx < nx and 0 <= jz < nz):
                        continue
                    m = jz * nx + jx
                    if okl[m] and not labels[m]:
                        labels[m] = cur
                        stack.append(m)
                if leaps:
                    for m, _code, _d in leaps.get(c, ()):
                        if okl[m] and not labels[m]:
                            labels[m] = cur
                            stack.append(m)
            sizes[cur] = n
        arr = np.array(labels, dtype=np.int32).reshape(nz, nx)
        self._comp_cache = (self._learned_ver, arr, sizes)
        return arr, sizes

    def add_blocked_disc(self, x: float, z: float, r: float = 0.7, ttl: float = 180.0):
        self._learned_ver += 1
        ix0, iz0 = self.cell_of(x, z)
        rr = int(math.ceil(r / self.cell))
        for iz in range(iz0 - rr, iz0 + rr + 1):
            for ix in range(ix0 - rr, ix0 + rr + 1):
                if self.inside(ix, iz) and math.hypot((ix - ix0) * self.cell, (iz - iz0) * self.cell) <= r:
                    self.learned[iz, ix] = True
                    self.learned_t[(ix, iz)] = _now() + ttl

    def add_blocked_bar(self, x: float, z: float, heading_deg: float, half_len: float = 1.5, half_width: float = 0.5, ttl: float = 180.0):
        """Block a bar centred at (x, z), perpendicular to the walking direction (an unseen obstacle of unknown width)."""
        r = math.radians(heading_deg)
        fx, fz = math.sin(r), math.cos(r)
        px, pz = fz, -fx                                   # perpendicular
        n = int(math.ceil(half_len / (self.cell * 0.5)))
        for i in range(-n, n + 1):
            cx, cz = x + px * i * self.cell * 0.5, z + pz * i * self.cell * 0.5
            self.add_blocked_disc(cx, cz, r=half_width, ttl=ttl)

    def expire_learned(self):
        if not self.learned_t:
            return
        t = _now()
        expired = [k for k, v in self.learned_t.items() if v < t]
        if expired:
            self._learned_ver += 1
        for key in expired:
            self.learned[key[1], key[0]] = False
            del self.learned_t[key]

    def clear_learned(self):
        self._learned_ver += 1
        self.learned[:] = False
        self.learned_t.clear()

    # ---- banned jump edges (a jump the player could not make: a reef rock, a ledge that is higher than it looks), runtime only
    def ban_jump_edges(self, x: float, z: float, radius: float = 1.5, ttl: float = 900.0) -> int:
        """Zero every JUMP edge whose source cell lies within `radius` m of (x, z) (the take-off of a jump that failed twice) so the planner
        looks for another way; restored after `ttl` s.  Returns the number of edges banned."""
        ix0, iz0 = self.cell_of(x, z)
        rr = int(math.ceil(radius / self.cell))
        n = 0
        for iz in range(iz0 - rr, iz0 + rr + 1):
            for ix in range(ix0 - rr, ix0 + rr + 1):
                if not self.inside(ix, iz) or math.hypot((ix - ix0) * self.cell, (iz - iz0) * self.cell) > radius:
                    continue
                for k in range(8):
                    if self.E[k, iz, ix] == JUMP:
                        self._banned[(k, iz, ix)] = (int(self.E[k, iz, ix]), _now() + ttl)
                        self.E[k, iz, ix] = BLOCKED
                        n += 1
        if self.leaps:                                          # leap edges whose take-off is near (x, z)
            nx = self.nx
            for iz in range(iz0 - rr, iz0 + rr + 1):
                for ix in range(ix0 - rr, ix0 + rr + 1):
                    if not self.inside(ix, iz) or math.hypot((ix - ix0) * self.cell, (iz - iz0) * self.cell) > radius:
                        continue
                    src = iz * nx + ix
                    lst = self.leaps.get(src)
                    if lst:
                        keep = [e for e in lst if e[1] not in (JUMP, GAP)]
                        for e in lst:
                            if e[1] in (JUMP, GAP):
                                self._banned_leaps[(src, e[0])] = (int(e[1]), e[2], _now() + ttl, 0.0)
                                n += 1
                        if keep:
                            self.leaps[src] = keep
                        else:
                            del self.leaps[src]
        if n:
            self._edges_changed()
        return n

    def expire_banned(self) -> None:
        if not self._banned and not self._banned_leaps:
            return
        t = _now()
        dead = [key for key, (code, exp) in self._banned.items() if exp < t]
        for key in dead:
            self.E[key[0], key[1], key[2]] = self._banned.pop(key)[0]
        deadl = [key for key, v in self._banned_leaps.items() if v[2] < t]
        for key in deadl:
            code, d, _exp, _ = self._banned_leaps.pop(key)
            self.leaps.setdefault(key[0], []).append((key[1], code, d))
        if dead or deadl:
            self._edges_changed()

    def _edges_changed(self) -> None:
        self._E_bytes = [self.E[k].tobytes() for k in range(8)]
        self._learned_ver += 1                                   # components / clearance caches depend on the edges
        self._comp_cache = None
        self._ledge_cache = None

    # ---- construction from a pure heightfield (offline tests / fallback)
    @classmethod
    def from_heightfield(cls, H, cell=0.5, water_y=-1.0, x0=0.0, z0=0.0, params: Optional[NavParams] = None, island=None):
        """Build a grid from heights only (no clearance casts).  NaN = no ground (void)."""
        H = np.asarray(H, dtype=np.float32)
        p = params or NavParams(cell=cell)
        GX, GZ = gradients_from_heights(H, cell)
        ok = cell_ok_mask(H, GX, GZ, water_y, p)
        E = classify_edges(H, GX, GZ, ok, cell, p)
        return cls(H, GX, GZ, ok, E, cell, x0, z0, water_y, p, island)

    # ---- persistence
    def save(self, path: str, extra: Optional[dict] = None):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        meta = dict(self.meta)
        meta.update(extra or {})
        np.savez_compressed(path, H=self.H, GX=self.GX, GZ=self.GZ, ok=self.ok, E=self.E, HZ=self.hz,
                            info=np.array(json.dumps({"cell": self.cell, "x0": self.x0, "z0": self.z0, "water_y": self.water_y,
                                                      "island": self.island, "key": params_key(self.params),
                                                      "params": asdict(self.params), "meta": meta})))

    @classmethod
    def load(cls, path: str, expect_key: Optional[str] = None) -> Optional["NavGrid"]:
        try:
            z = np.load(path, allow_pickle=False)
            info = json.loads(str(z["info"]))
        except Exception as e:
            log.warning("nav: cannot read grid %s: %s", path, e)
            return None
        if expect_key is not None and info.get("key") != expect_key:
            log.info("nav: cached grid %s is stale (version/params changed)", path)
            return None
        params = NavParams(**info["params"])
        return cls(z["H"], z["GX"], z["GZ"], z["ok"], z["E"], info["cell"], info["x0"], info["z0"], info["water_y"], params,
                   info.get("island"), info.get("meta"), hz=(z["HZ"] if "HZ" in z.files else None))


def gradients_from_heights(H: np.ndarray, cell: float) -> Tuple[np.ndarray, np.ndarray]:
    """Surface gradient dH/dx, dH/dz by minmod of the forward / backward differences: a smooth slope gives its slope, a ledge or
    a cliff corner (flat on one side) gives 0 instead of a huge central difference.  0 next to missing ground."""
    valid = ~np.isnan(H)
    Hf = np.where(valid, H, 0.0).astype(np.float64)

    def minmod(fwd, bwd, vf, vb):
        both = vf & vb
        out = np.where(both, np.where(np.sign(fwd) == np.sign(bwd), np.sign(fwd) * np.minimum(np.abs(fwd), np.abs(bwd)), 0.0), 0.0)
        out = np.where(vf & ~vb, fwd, out)
        out = np.where(vb & ~vf, bwd, out)
        return out

    nz, nx = H.shape
    GX = np.zeros((nz, nx))
    GZ = np.zeros((nz, nx))
    fwd = np.zeros((nz, nx)); bwd = np.zeros((nz, nx))
    vf = np.zeros((nz, nx), dtype=bool); vb = np.zeros((nz, nx), dtype=bool)
    fwd[:, :-1] = (Hf[:, 1:] - Hf[:, :-1]) / cell
    vf[:, :-1] = valid[:, 1:] & valid[:, :-1]
    bwd[:, 1:] = fwd[:, :-1]
    vb[:, 1:] = vf[:, :-1]
    GX = minmod(fwd, bwd, vf, vb)
    fwd = np.zeros((nz, nx)); bwd = np.zeros((nz, nx))
    vf = np.zeros((nz, nx), dtype=bool); vb = np.zeros((nz, nx), dtype=bool)
    fwd[:-1, :] = (Hf[1:, :] - Hf[:-1, :]) / cell
    vf[:-1, :] = valid[1:, :] & valid[:-1, :]
    bwd[1:, :] = fwd[:-1, :]
    vb[1:, :] = vf[:-1, :]
    GZ = minmod(fwd, bwd, vf, vb)
    GX[~valid] = 0.0
    GZ[~valid] = 0.0
    return GX.astype(np.float32), GZ.astype(np.float32)


def cell_ok_mask(H, GX, GZ, water_y: float, p: NavParams, headroom_blocked: Optional[np.ndarray] = None) -> np.ndarray:
    slope = np.hypot(GX, GZ)
    ok = ~np.isnan(H) & (slope <= math.tan(math.radians(p.max_slope_deg)) + 1e-6)
    ok &= np.where(np.isnan(H), -1e9, H) > water_y - p.swim_depth
    if headroom_blocked is not None:
        ok &= ~headroom_blocked
    return ok


def _slices(n: int, d: int):
    """(source slice, shifted slice) so that A[src] pairs with A[dst] = A shifted by +d."""
    if d >= 0:
        return slice(0, n - d), slice(d, n)
    return slice(-d, n), slice(0, n + d)


def classify_edges(H, GX, GZ, ok, cell: float, p: NavParams) -> np.ndarray:
    """Directed edge codes from heights/gradients only: step = dy - expected smooth rise; |step| <= step_walk -> walk,
    up to jump_h -> jump, down to drop_h -> drop."""
    nz, nx = H.shape
    E = np.zeros((8, nz, nx), dtype=np.uint8)
    tan_max = math.tan(math.radians(p.max_slope_deg)) + 0.25
    Hn = np.where(np.isnan(H), 0.0, H)
    for k, (dx, dz) in enumerate(DIRS):
        za, zb = _slices(nz, dz)
        xa, xb = _slices(nx, dx)
        dy = Hn[zb, xb] - Hn[za, xa]
        exp = 0.5 * ((GX[za, xa] + GX[zb, xb]) * dx * cell + (GZ[za, xa] + GZ[zb, xb]) * dz * cell)
        step = dy - exp
        d = cell * math.hypot(dx, dz)
        both = ok[za, xa] & ok[zb, xb]
        walk = both & (np.abs(step) <= p.step_walk) & (np.abs(dy) / d <= tan_max)
        jump = both & (step > p.step_walk) & (step <= p.jump_h) & ~walk
        drop = both & (step < -p.step_walk) & (-step <= p.drop_h) & ~walk
        sub = np.zeros(dy.shape, dtype=np.uint8)
        sub[walk] = WALK
        sub[jump] = JUMP
        sub[drop] = DROP
        E[k][za, xa] = sub
    # no corner cutting: a diagonal needs both orthogonal neighbours of the 2x2 block to be passable from both corners
    for k in (2, 3, 6, 7):
        dx, dz = DIRS[k]
        kx, kz = DIR_INDEX[(dx, 0)], DIR_INDEX[(0, dz)]
        # A -> A+dx, A -> A+dz must exist; and (A+dx) -> B (vertical move dz), (A+dz) -> B (move dx)
        e1 = E[kx] != 0
        e2 = E[kz] != 0
        e3 = _shift_arr(E[kz] != 0, dx, 0)       # (A+dx) -> (A+dx+dz)
        e4 = _shift_arr(E[kx] != 0, 0, dz)       # (A+dz) -> (A+dz+dx)
        E[k] = np.where(e1 & e2 & e3 & e4, E[k], 0).astype(np.uint8)
    return E


def _shift_arr(a: np.ndarray, dx: int, dz: int) -> np.ndarray:
    """b[iz, ix] = a[iz+dz, ix+dx], False outside."""
    out = np.zeros_like(a)
    nz, nx = a.shape
    zs, zd = _slices(nz, dz)
    xs, xd = _slices(nx, dx)
    out[zs, xs] = a[zd, xd]
    return out


# --------------------------------------------------------------------------------------------------------------------
# building the grid from the live game (read-only raycasts)
# --------------------------------------------------------------------------------------------------------------------
def _cast(gc, rays: List[dict], progress: Optional[Callable[[int, int], None]] = None) -> List[dict]:
    out: List[dict] = []
    for i in range(0, len(rays), 256):
        out.extend(gc.call("raycast", rays=rays[i:i + 256])["results"])
        if progress:
            progress(min(i + 256, len(rays)), len(rays))
    return out


def island_info(gc) -> dict:
    s = gc.state(creatures=False, npcs=False, items=False)
    isl = s.get("island") or {}
    idx = isl.get("active")
    if idx is None:
        idx = isl.get("cur", 0)
    c = isl.get("cur_island_pos") or [0, 0, 0]
    mp = isl.get("mini_island_pos") or [0, 0, 0]
    return {"idx": int(idx), "number": int(idx) + 1, "centre": (float(c[0]), float(c[2])), "mini": (float(mp[0]), float(mp[2])),
            "water_y": float((s.get("physics") or {}).get("water_height", isl.get("water_height", -1.0)) or -1.0),
            "loading": bool(isl.get("is_loading"))}


def _island_info_ready(gc, timeout: float = 40.0) -> dict:
    """island_info() once the scene is really there: not loading and cur_island_pos is not still the previous mini island's position.
    Right after state.island.active flips to a main island the old IslandPos (the mini island's) can still be reported for a moment."""
    end = _now() + timeout
    info = island_info(gc)
    while _now() < end:
        # stale: a MAIN island is active but IslandPos still reports the position of the (previous) mini island
        stale = info["idx"] < 5 and info["mini"] != (0.0, 0.0) and math.hypot(info["centre"][0] - info["mini"][0], info["centre"][1] - info["mini"][1]) < 1.0
        if not info["loading"] and not stale:
            return info
        _sleep(0.4)
        info = island_info(gc)
    return info


def grid_path(island_number: int, cell: float) -> str:
    return os.path.join(DATA_DIR, "island%d_%s.npz" % (island_number, ("%g" % cell)))


# GameObject components that burn the player on contact (MainLava.cs: trigger volume of the volcano crater; ExtraLava.cs: solid
# lava surfaces that forward OnCollisionStay to MainLava.TouchLava -> Vitals.ApplyNewFire).  Cells on / inside them are forbidden.
HAZARD_SOLID_COMPONENTS = ("ExtraLava",)
HAZARD_TRIGGER_COMPONENTS = ("MainLava",)


def _dilate(m: np.ndarray, n: int = 1) -> np.ndarray:
    out = m.copy()
    for _ in range(n):
        d = out.copy()
        d[1:, :] |= out[:-1, :]; d[:-1, :] |= out[1:, :]; d[:, 1:] |= out[:, :-1]; d[:, :-1] |= out[:, 1:]
        d[1:, 1:] |= out[:-1, :-1]; d[:-1, :-1] |= out[1:, 1:]; d[1:, :-1] |= out[:-1, 1:]; d[:-1, 1:] |= out[1:, :-1]
        out = d
    return out


def _hazard_sources(gc) -> dict:
    """Object paths / trigger boxes of hazards in the active scene (read-only `find`).  {solid: set(paths), trig: [{path, layer,
    aabb (cx, cy, cz, sx, sy, sz)}]}; empty on islands without lava."""
    out = {"solid": set(), "trig": []}
    try:
        for comp in HAZARD_SOLID_COMPONENTS:
            r = gc.call("find", component=comp, max=800, inactive=False, raise_on_error=False)
            for o in r.get("results") or []:
                if o.get("path"):
                    out["solid"].add(o["path"])
        for comp in HAZARD_TRIGGER_COMPONENTS:
            r = gc.call("find", component=comp, colliders=True, max=50, inactive=False, raise_on_error=False)
            for o in r.get("results") or []:
                for c in o.get("colliders") or []:
                    if c.get("is_trigger") and c.get("bounds_center") and c.get("bounds_size"):
                        out["trig"].append({"path": o.get("path"), "layer": c.get("layer") or o.get("layer"),
                                            "aabb": tuple(c["bounds_center"]) + tuple(c["bounds_size"])})
    except Exception as e:                                       # a failing hazard query must not break the grid, but say so
        log.warning("nav: hazard query failed (%s) - lava will NOT be avoided on this island", e)
    return out


def _hazard_margin(haz: np.ndarray, H: np.ndarray, cell: float, margin_m: float = 0.5, below: float = 0.6, above: float = 1.8) -> np.ndarray:
    """haz (cells whose standing surface IS lava / a hazard trigger) + a margin of `margin_m` m around it, where the margin only counts when some lava
    cell within it is at a height the player's capsule would touch (lava surface > feet - `below` and < feet + `above`).  A plank that bridges a
    lava river 2 m above its surface (Island 5, planks A / B) is therefore NOT lava; the 0.5 m dilation of v1 flagged every cell of them."""
    R = max(1, int(round(margin_m / cell)))
    dil = _dilate(haz, R)
    ring = dil & ~haz
    if not ring.any():
        return haz
    Hv = np.where(np.isnan(H), 0.0, H).astype(np.float32)
    hi = np.where(haz, Hv, np.float32(-1e9))
    lo = np.where(haz, Hv, np.float32(1e9))
    mx, mn = hi.copy(), lo.copy()
    nz, nx = H.shape
    for dz in range(-R, R + 1):
        for dx in range(-R, R + 1):
            if dx == 0 and dz == 0:
                continue
            za, zb = _slices(nz, dz)
            xa, xb = _slices(nx, dx)
            np.maximum(mx[za, xa], hi[zb, xb], out=mx[za, xa])
            np.minimum(mn[za, xa], lo[zb, xb], out=mn[za, xa])
    touch = (mx >= Hv - below) & (mn <= Hv + above)
    return haz | (ring & touch)


BRIDGE_NAMES = ("Planks", "Bridge")      # scene objects whose collider is a walkable bridge over lava / a gap (Island 5: Island4Planks = planks A and B)


def _bridge_columns(gc, xs, zs, cell: float, say=None) -> Dict[Tuple[int, int], Tuple[float, float, float]]:
    """Narrow bridges (a 0.75 m plank over a lava river) lose to the lava / seabed surface in the connectivity fill and fail the thin-ledge
    capsule test, so they are painted explicitly: {(iz, ix): (top y, gx, gz)} for every grid cell at least half covered by the top surface of
    a bridge collider (down rays every cell/4 inside the collider's bounds, hits on the bridge's own collider only)."""
    out: Dict[Tuple[int, int], Tuple[float, float, float]] = {}
    try:
        objs = []
        for nm in BRIDGE_NAMES:
            r = gc.call("find", name=nm, colliders=True, max=20, inactive=False, raise_on_error=False)
            objs.extend(o for o in (r.get("results") or []) if o.get("colliders"))
        for o in objs:
            pth = o.get("path") or ""
            for c in o.get("colliders") or []:
                if c.get("is_trigger") or not c.get("bounds_center") or not c.get("bounds_size"):
                    continue
                cx_, cy_, cz_ = c["bounds_center"]
                sx_, sy_, sz_ = c["bounds_size"]
                if sx_ > 40 or sz_ > 40:
                    continue                                          # a whole-island mesh, not a bridge
                sub = cell / 4.0
                gxs = np.arange(cx_ - sx_ / 2 - 0.2, cx_ + sx_ / 2 + 0.2 + 1e-6, sub)
                gzs = np.arange(cz_ - sz_ / 2 - 0.2, cz_ + sz_ / 2 + 0.2 + 1e-6, sub)
                pts = [(float(x), float(z)) for z in gzs for x in gxs]
                rays = [{"from": [x, cy_ + sy_ / 2 + 3.0, z], "dir": [0, -1, 0], "mask": "level", "max": sy_ + 8.0} for x, z in pts]
                res = _cast(gc, rays)
                acc: Dict[Tuple[int, int], List[Tuple[float, float, float]]] = {}
                for (x, z), rr in zip(pts, res):
                    if not rr.get("hit") or (rr.get("path") or "") != pth:
                        continue
                    ix, iz = int(round((x - xs[0]) / cell)), int(round((z - zs[0]) / cell))
                    if 0 <= ix < len(xs) and 0 <= iz < len(zs):
                        n_ = rr.get("normal") or [0, 1, 0]
                        ny = max(float(n_[1]), 1e-3)
                        acc.setdefault((iz, ix), []).append((float(rr["point"][1]), -float(n_[0]) / ny, -float(n_[2]) / ny))
                for key, lst in acc.items():
                    if len(lst) >= 2:
                        out[key] = (max(v[0] for v in lst), float(np.mean([v[1] for v in lst])), float(np.mean([v[2] for v in lst])))
        if say and out:
            say("bridges: %d cells painted from %d bridge object(s)" % (len(out), len(objs)))
    except Exception as e:
        log.warning("nav: bridge scan failed (%s)", e)
    return out


def _capsule_free(gc, points, radius: float = 0.375, height: float = 1.7) -> Optional[List[bool]]:
    """Physics.CheckCapsule at the player's capsule pose for each (x, y_feet, z) via the mod's `overlap_capsule` (1.6.0): True = nothing
    overlaps (a player fits).  None when the command is not available (old mod / fakes)."""
    out: List[bool] = []
    try:
        for i in range(0, len(points), 2048):
            chunk = points[i:i + 2048]
            r = gc.call("overlap_capsule", caps=[{"pos": [float(x), float(y), float(z)]} for x, y, z in chunk], radius=radius, height=height,
                        mask="level")
            fr = r.get("free")
            if fr is None or len(fr) != len(chunk):
                return None
            out.extend(bool(v) for v in fr)
    except Exception as e:
        log.info("nav: overlap_capsule unavailable (%s) - building without capsule validation / extra floors", e)
        return None
    return out


def _extra_layers(gc, xs, zs, H, GX, GZ, wy: float, p: NavParams, seeds, say, layers: int = 4):
    """Floors UNDER the first surface (shop interiors, tunnels, piers over shallows): iterated down rays from just below each hit, each new
    surface kept only if the player capsule fits on it (overlap_capsule).  Then a flood fill from `seeds` ((x, y, z) known standing points:
    NPCs, spawns, the player) chooses per column the surface CONNECTED to the seeds by step / jump / drop (floor under a roof rather than the
    roof, pier over the seabed).  Returns possibly updated (H, GX, GZ) and the number of columns switched to a lower surface."""
    from collections import deque
    nz, nx = H.shape
    Ys, GXs, GZs = [H.copy()], [GX.copy()], [GZ.copy()]
    prev = H.copy()
    for k in range(1, layers):
        idx = np.argwhere(np.isfinite(prev) & (prev > wy - 0.3))
        if len(idx) == 0:
            break
        rays = [{"from": [float(xs[ix]), float(prev[iz, ix]) - 0.08, float(zs[iz])], "dir": [0, -1, 0], "mask": "level", "max": 40.0}
                for iz, ix in idx]
        res = _cast(gc, rays)
        cur = np.full((nz, nx), np.nan, dtype=np.float32)
        cgx = np.zeros((nz, nx), dtype=np.float32)
        cgz = np.zeros((nz, nx), dtype=np.float32)
        cand = []
        for (iz, ix), r in zip(idx, res):
            if r.get("hit"):
                y = float(r["point"][1])
                nrm = r["normal"]
                if y < prev[iz, ix] - 0.5 and nrm[1] > 0.5 and y > wy - p.swim_depth - 0.2:
                    cand.append((iz, ix, y, nrm))
        if not cand:
            break
        pts = []
        for iz, ix, y, nrm in cand:
            ny = max(nrm[1], 0.5)
            pts.append((float(xs[ix]), y + 0.04 + 0.375 * (1.0 / ny - 1.0), float(zs[iz])))
        free = _capsule_free(gc, pts)
        if free is None:
            return H, GX, GZ, 0
        for (iz, ix, y, nrm), f in zip(cand, free):
            if f:
                cur[iz, ix] = y
                cgx[iz, ix] = -nrm[0] / max(nrm[1], 1e-3)
                cgz[iz, ix] = -nrm[2] / max(nrm[1], 1e-3)
        Ys.append(cur)
        GXs.append(cgx)
        GZs.append(cgz)
        say("extra floor layer %d: %d surfaces, %d fit the capsule" % (k, len(cand), int(np.isfinite(cur).sum())))
        prev = np.where(np.isfinite(cur), cur, np.nan)
        if not np.isfinite(cur).any():
            break
    if len(Ys) == 1:
        return H, GX, GZ, 0
    K = len(Ys)
    import heapq
    sel = np.full((nz, nx), -1, dtype=np.int8)
    q: list = []                                                  # heap keyed by the surface height: LOW surfaces claim their neighbours first
    cnt_push = 0
    c = p.cell

    def col_cell(x, z):
        return int(round((x - xs[0]) / c)), int(round((z - zs[0]) / c))

    # columns with a single candidate surface are unambiguous: they anchor the fill (so no seed is needed on every structure)
    cnt = np.zeros((nz, nx), dtype=np.int8)
    for k in range(K):
        cnt += np.isfinite(Ys[k]).astype(np.int8)
    single = (cnt == 1) & np.isfinite(Ys[0])
    sel[single] = 0
    for iz, ix in np.argwhere(single):
        cnt_push += 1
        heapq.heappush(q, (float(Ys[0][iz, ix]), cnt_push, int(ix), int(iz)))
    for sx, sy, sz in seeds:
        ix, iz = col_cell(sx, sz)
        if not (0 <= ix < nx and 0 <= iz < nz):
            continue
        best = None
        for k in range(K):
            y = Ys[k][iz, ix]
            if np.isfinite(y) and abs(y - sy) <= 1.6 and (best is None or abs(y - sy) < best[0]):
                best = (abs(y - sy), k)
        if best is not None:
            sel[iz, ix] = best[1]
            cnt_push += 1
            heapq.heappush(q, (-1e9, cnt_push, ix, iz))
    while q:
        _, _, ix, iz = heapq.heappop(q)
        y = float(Ys[int(sel[iz, ix])][iz, ix])
        for dx, dz in DIRS:
            jx, jz = ix + dx, iz + dz
            if not (0 <= jx < nx and 0 <= jz < nz) or sel[jz, jx] >= 0:
                continue
            best = None
            for k in range(K):
                y2 = Ys[k][jz, jx]
                if not np.isfinite(y2):
                    continue
                dy = float(y2) - y
                if -p.drop_h <= dy <= p.jump_h + 0.3 and (best is None or abs(dy) < best[0]):
                    best = (abs(dy), k)
            if best is not None:
                sel[jz, jx] = best[1]
                cnt_push += 1
                heapq.heappush(q, (float(Ys[best[1]][jz, jx]), cnt_push, jx, jz))
    H2, GX2, GZ2 = H.copy(), GX.copy(), GZ.copy()
    switched = 0
    for k in range(1, K):
        m = sel == k
        H2[m] = Ys[k][m]
        GX2[m] = GXs[k][m]
        GZ2[m] = GZs[k][m]
        switched += int(m.sum())
    return H2, GX2, GZ2, switched


def _build_seeds(gc, info) -> List[Tuple[float, float, float]]:
    """Known standing points of the active island: NPC positions, the player spawn, the player (when on dry ground)."""
    from . import world
    seeds: List[Tuple[float, float, float]] = []
    idx = info["idx"]
    isl = world.ISLANDS.get(idx)
    if isl is not None:
        seeds.append(tuple(isl.player_spawn))
        seeds.extend(tuple(n.pos) for n in world.NPCS.values() if n.island == idx)
        if idx == 3:
            seeds.append(tuple(world.GRILLMASTER_I4.pos))
    try:
        pl = gc.state(creatures=False, npcs=False, items=False).get("player") or {}
        feet = pl.get("feet_pos")
        if feet and not pl.get("swimming") and feet[1] > info["water_y"] + 0.3:
            seeds.append((feet[0], feet[1], feet[2]))
    except Exception as e:
        log.debug("nav: no player seed: %s", e)
    return seeds


def _sample_surfaces(gc, xs, zs, want, ytop: float, wy: float, p: NavParams, say, haz_src, layers: int = 5) -> Optional[dict]:
    """Every standable-looking surface per column: iterated down rays (all surfaces of all colliders, also several floors of ONE mesh),
    refined to the height the player's capsule really rests at (sphere cast of the capsule radius: on a staircase with 0.3 m risers
    the capsule rests on the nosings, not on the tread under its centre), and validated with the mod's `overlap_capsule`
    (Physics.CheckCapsule at that pose: headroom, walls within 0.375 m, thin ledges, colliders).  None when `overlap_capsule` is not
    available.  Returns {Y (K, nz, nx) feet heights (nan = none), F (K, nz, nx) capsule fits, HZ (K, nz, nx) surface is a solid hazard}."""
    nz, nx = len(zs), len(xs)
    cols = [(int(iz), int(ix)) for iz, ix in np.argwhere(want)]
    n = len(cols)
    if n == 0:
        return None
    if _capsule_free(gc, [(float(xs[0]), float(ytop + 50.0), float(zs[0]))]) is None:
        return None
    R = p.stand_r
    solid = tuple(haz_src.get("solid") or ())
    start = np.full(n, float(ytop))
    last_y = np.full(n, np.inf)
    nlayer = np.zeros(n, dtype=np.int32)
    alive = list(range(n))
    raw: List[Tuple[int, int, float, bool]] = []                  # (layer, column index, ray height, solid hazard)
    for it in range(layers + 3):
        if not alive:
            break
        rays = [{"from": [float(xs[cols[i][1]]), float(start[i]), float(zs[cols[i][0]])], "dir": [0, -1, 0], "mask": "level",
                 "max": (ytop + 60.0) if it == 0 else 90.0} for i in alive]
        res = _cast(gc, rays)
        nxt = []
        for i, r in zip(alive, res):
            if not r.get("hit"):
                continue
            y = float(r["point"][1])
            if nlayer[i] < layers and (it == 0 or y > wy - p.swim_depth - 0.2) and last_y[i] - y >= 0.45:
                hz = False
                if solid:
                    pth = r.get("path") or ""
                    hz = pth in haz_src["solid"] or any(pth.startswith(sp + "/") for sp in solid)
                raw.append((int(nlayer[i]), i, y, hz))
                nlayer[i] += 1
                last_y[i] = y
            if y > wy - 0.3 and nlayer[i] < layers:                # keep looking below land surfaces (floors under roofs / piers / stairs)
                start[i] = y - 0.08
                nxt.append(i)
        alive = nxt
    K = int(nlayer.max()) if n else 0
    if K == 0:
        return None
    Y = np.full((K, nz, nx), np.nan, dtype=np.float32)
    F = np.zeros((K, nz, nx), dtype=bool)
    HZ = np.zeros((K, nz, nx), dtype=bool)
    # refinement: the capsule's bottom sphere resting on the surface (stairs, nosings, ledges)
    land = [(k, i, y, hz) for (k, i, y, hz) in raw if y > wy - p.swim_depth - 0.3]
    rr = _cast(gc, [{"from": [float(xs[cols[i][1]]), y + 0.9, float(zs[cols[i][0]])], "dir": [0, -1, 0], "radius": R, "mask": "level",
                     "max": 1.4} for (k, i, y, hz) in land])
    feet = {}
    for (k, i, y, hz), r in zip(land, rr):
        f = y
        if r.get("hit"):
            f2 = (y + 0.9 - float(r["dist"])) - R
            if -0.15 <= f2 - y <= 0.7:
                f = f2
        feet[(k, i)] = f
    for (k, i, y, hz) in raw:
        iz, ix = cols[i]
        Y[k, iz, ix] = feet.get((k, i), y)
        HZ[k, iz, ix] = hz
    # capsule validation at the resting pose
    pts, own = [], []
    for (k, i, y, hz) in land:
        iz, ix = cols[i]
        pts.append((float(xs[ix]), float(Y[k, iz, ix]) + 0.03, float(zs[iz])))
        own.append((k, iz, ix))
    free = _capsule_free(gc, pts) if pts else []
    if free is None:
        return None
    for (k, iz, ix), f in zip(own, free):
        F[k, iz, ix] = bool(f)
    say("surface sampling: %d columns, %d surfaces (max %d per column), %d fit the capsule" % (n, len(raw), K, int(F.sum())))
    return {"Y": Y, "F": F, "HZ": HZ}


def _select_surfaces(surf: dict, xs, zs, wy: float, p: NavParams, seeds, say):
    """One surface per column.  Columns with a single standable surface are anchors; columns with several (floor under a roof, a stair
    landing over rocks, a pier over the seabed) take the surface that is CONNECTED (step / jump / drop) to an anchor or to a known
    standing point (`seeds`), dry low surfaces claiming first, wet ones (seabed) last.  Columns the fill never reaches use their topmost standable surface (an
    unreachable roof is still marked, but nothing walks there: reachability is checked from the player's cell).  Returns
    (H (nz, nx) feet height of the chosen surface (nan: none), standable (nz, nx), solid-hazard (nz, nx), switched (columns that use a
    surface below the topmost one))."""
    Y, F, HZ = surf["Y"], surf["F"], surf["HZ"]
    K, nz, nx = Y.shape
    valid = np.isfinite(Y) & F
    cnt = valid.sum(axis=0)
    kfirst = np.argmax(valid, axis=0)                              # topmost standable surface (0 when none)
    sel = np.full((nz, nx), -1, dtype=np.int8)
    single = cnt == 1
    sel[single] = kfirst[single]
    cell = p.cell
    heap: list = []
    cnt_push = 0
    wet = wy + p.land_margin

    def key(y: float) -> float:
        # claim order: DRY surfaces low -> high (a floor before its roof), WET ones (seabed under a pier / dock) last
        return y if y > wet else y + 500.0

    for iz, ix in np.argwhere(single):
        cnt_push += 1
        heap.append((key(float(Y[sel[iz, ix], iz, ix])), cnt_push, int(ix), int(iz)))
    for sx, sy, sz in seeds:
        ix, iz = int(round((sx - xs[0]) / cell)), int(round((sz - zs[0]) / cell))
        if not (0 <= ix < nx and 0 <= iz < nz) or sel[iz, ix] >= 0 and cnt[iz, ix] == 1:
            continue
        best = None
        for k in range(K):
            if valid[k, iz, ix] and abs(float(Y[k, iz, ix]) - sy) <= 2.0 and (best is None or abs(float(Y[k, iz, ix]) - sy) < best[0]):
                best = (abs(float(Y[k, iz, ix]) - sy), k)
        if best is not None:
            sel[iz, ix] = best[1]
            cnt_push += 1
            heap.append((-1e9, cnt_push, ix, iz))
    heapq.heapify(heap)
    Yl = [Y[k].ravel().tolist() for k in range(K)]
    Vl = [valid[k].ravel().tolist() for k in range(K)]
    sel_l = sel.ravel().tolist()
    while heap:
        _, _, ix, iz = heapq.heappop(heap)
        y = Yl[sel_l[iz * nx + ix]][iz * nx + ix]
        for dx, dz in DIRS:
            jx, jz = ix + dx, iz + dz
            if not (0 <= jx < nx and 0 <= jz < nz):
                continue
            m = jz * nx + jx
            if sel_l[m] >= 0:
                continue
            best = None
            for k in range(K):
                if not Vl[k][m]:
                    continue
                dy = Yl[k][m] - y
                if -p.drop_h <= dy <= p.jump_h + 0.3 and (best is None or abs(dy) < best[0]):
                    best = (abs(dy), k)
            if best is not None:
                sel_l[m] = best[1]
                cnt_push += 1
                heapq.heappush(heap, (key(Yl[best[1]][m]), cnt_push, jx, jz))
    sel = np.array(sel_l, dtype=np.int8).reshape(nz, nx)
    un = (sel < 0) & (cnt > 0)
    sel[un] = kfirst[un]
    chosen = np.where(sel >= 0, sel, 0).astype(np.int64)
    H = np.take_along_axis(Y, chosen[None], axis=0)[0]
    standable = (sel >= 0) & (cnt > 0)
    haz = np.take_along_axis(HZ, chosen[None], axis=0)[0]
    switched = int(((sel > 0) & standable & (kfirst != sel)).sum())
    return H.astype(np.float32), standable, haz, switched


def build_grid(gc, island: Optional[int] = None, cell: Optional[float] = None, bounds: Optional[Sequence[float]] = None, *,
               scan_radius: float = 180.0, margin: float = 8.0, params: Optional[NavParams] = None, save: bool = True,
               progress: Optional[Callable[[str], None]] = None) -> NavGrid:
    """Sample the ACTIVE island with read-only raycasts.  `island` = 1-based island number used for the cache file name
    (default: the active one; building another island than the active one is impossible - only one scene is loaded).
    bounds = (xmin, zmin, xmax, zmax); default: coarse 2 m scan of centre +- scan_radius, bbox of everything that is not
    deeper than swimming depth, padded by `margin`."""
    info = _island_info_ready(gc)
    if island is not None and island != info["number"]:
        raise ValueError("island %s requested but island %s is the active scene" % (island, info["number"]))
    p = params or NavParams(cell=cell or 0.5)
    wy = info["water_y"]
    say = progress or (lambda m: log.info("nav.build: %s", m))
    t0 = _now()
    cx, cz = info["centre"]

    # 1) coarse scan: find the land and the highest geometry
    step = 2.0
    n = int(2 * scan_radius / step) + 1
    cxs = cx - scan_radius + step * np.arange(n)
    czs = cz - scan_radius + step * np.arange(n)
    if bounds is not None:
        cxs = np.arange(bounds[0], bounds[2] + step, step)
        czs = np.arange(bounds[1], bounds[3] + step, step)
    ytop0 = 400.0
    pts = [(float(x), float(z)) for z in czs for x in cxs]
    res = _cast(gc, [{"from": [x, ytop0, z], "dir": [0, -1, 0], "mask": "level", "max": 900.0} for x, z in pts])
    Hc = np.array([r["point"][1] if r.get("hit") else np.nan for r in res], dtype=np.float32).reshape(len(czs), len(cxs))
    landc = np.nan_to_num(Hc, nan=-1e9) > wy - p.swim_depth - 0.3
    if not landc.any():
        raise RuntimeError("no land found within %.0f m of the island centre %s" % (scan_radius, info["centre"]))
    ytop = float(np.nanmax(Hc)) + 25.0
    # dilate the land mask by 2 coarse cells (4 m) so thin features between coarse samples are still fine-scanned
    dil = landc.copy()
    for _ in range(2):
        d2 = dil.copy()
        d2[1:, :] |= dil[:-1, :]; d2[:-1, :] |= dil[1:, :]; d2[:, 1:] |= dil[:, :-1]; d2[:, :-1] |= dil[:, 1:]
        d2[1:, 1:] |= dil[:-1, :-1]; d2[:-1, :-1] |= dil[1:, 1:]; d2[1:, :-1] |= dil[:-1, 1:]; d2[:-1, 1:] |= dil[1:, :-1]
        dil = d2
    iz_, ix_ = np.where(landc)
    if bounds is None:
        xmin, xmax = cxs[ix_.min()] - margin, cxs[ix_.max()] + margin
        zmin, zmax = czs[iz_.min()] - margin, czs[iz_.max()] + margin
    else:
        xmin, zmin, xmax, zmax = bounds
    say("coarse scan %d rays, land bbox x[%.0f,%.0f] z[%.0f,%.0f], ytop %.0f (%.1fs)" % (len(pts), xmin, xmax, zmin, zmax, ytop, _now() - t0))

    # 2) fine scan inside the bbox (only where the dilated coarse mask says "near land")
    if cell is None:                                              # auto resolution: 0.5 m for small islands, 1 m for big ones
        cell = 0.5 if (xmax - xmin) * (zmax - zmin) <= 22500.0 else 1.0
    p.cell = cell
    xs = xmin + cell * np.arange(int(math.ceil((xmax - xmin) / cell)) + 1)
    zs = zmin + cell * np.arange(int(math.ceil((zmax - zmin) / cell)) + 1)
    nz, nx = len(zs), len(xs)
    cxi = np.clip(np.round((xs - cxs[0]) / step).astype(int), 0, len(cxs) - 1)
    czi = np.clip(np.round((zs - czs[0]) / step).astype(int), 0, len(czs) - 1)
    want = dil[np.ix_(czi, cxi)]
    haz_src = _hazard_sources(gc)
    solid_haz = tuple(haz_src["solid"])
    seeds = _build_seeds(gc, info)
    surf = None
    try:
        surf = _sample_surfaces(gc, xs, zs, want, ytop, wy, p, say, haz_src)
    except Exception as e:                                       # multi-surface sampling is an improvement, never a reason to fail the build
        log.warning("nav.build: capsule/sphere surface sampling failed (%s) - falling back to top surfaces only", e)
    if surf is not None:
        H, sel_free, haz, nsw = _select_surfaces(surf, xs, zs, wy, p, seeds, say)
        GX, GZ = gradients_from_heights(H, cell)
        say("surfaces: %d columns, %d with a standable surface, %d use a surface below the top one (%.1fs)" % (
            int(want.sum()), int(sel_free.sum()), nsw, _now() - t0))
        nrays = int(want.sum())
    else:
        sel_free = None
        H = np.full((nz, nx), np.nan, dtype=np.float32)
        GX = np.zeros((nz, nx), dtype=np.float32)
        GZ = np.zeros((nz, nx), dtype=np.float32)
        haz = np.zeros((nz, nx), dtype=bool)
        idx = np.argwhere(want)
        rays = [{"from": [float(xs[ix]), ytop, float(zs[iz])], "dir": [0, -1, 0], "mask": "level", "max": ytop + 60.0} for iz, ix in idx]
        res = _cast(gc, rays)
        nrays = len(rays)
        for (iz, ix), r in zip(idx, res):
            if r.get("hit"):
                H[iz, ix] = r["point"][1]
                nrm = r["normal"]
                ny = max(nrm[1], 1e-3)
                GX[iz, ix] = -nrm[0] / ny
                GZ[iz, ix] = -nrm[2] / ny
                if solid_haz:
                    pth = r.get("path") or ""
                    if pth in haz_src["solid"] or any(pth.startswith(sp + "/") for sp in solid_haz):
                        haz[iz, ix] = True
    # trigger volumes (the crater): cells inside the footprint whose standing capsule overlaps the volume's vertical extent
    for tb in haz_src["trig"]:
        cx_, cy_, cz_, sx_, sy_, sz_ = tb["aabb"]
        m = 2.0
        ixa = np.where((xs >= cx_ - sx_ / 2 - m) & (xs <= cx_ + sx_ / 2 + m))[0]
        iza = np.where((zs >= cz_ - sz_ / 2 - m) & (zs <= cz_ + sz_ / 2 + m))[0]
        if len(ixa) == 0 or len(iza) == 0:
            continue
        cells = [(iz, ix) for iz in iza for ix in ixa]
        rr = _cast(gc, [{"from": [float(xs[ix]), ytop, float(zs[iz])], "dir": [0, -1, 0], "mask": tb.get("layer") or "all",
                         "triggers": True, "max": ytop + 60.0} for iz, ix in cells])
        lo, hi = cy_ - sy_ / 2, cy_ + sy_ / 2
        for (iz, ix), r in zip(cells, rr):
            if r.get("hit") and r.get("is_trigger") and (r.get("path") or "").startswith(tb["path"] or "\0"):
                h = H[iz, ix]
                if np.isnan(h) or (h + p.head_h > lo and h < hi + 0.5):
                    haz[iz, ix] = True
    haz = _hazard_margin(haz, H, cell)                           # 0.5 m safety margin, but not for a bridge / ledge that is well above the lava
    say("fine scan %d rays -> %dx%d cells, %d lava cells (%.1fs)" % (nrays, nx, nz, int(haz.sum()), _now() - t0))

    # 3) which cells can the player stand on
    pre = cell_ok_mask(H, GX, GZ, wy, p)            # lava cells stay standable: they carry a hazard COST (grid.hz), not a wall
    if sel_free is not None:
        ok = pre & sel_free              # the capsule (r 0.375, h 1.7) fits at the resting pose = headroom + side clearance + thin ledges
        say("capsule validation: %d of %d slope-ok cells do not fit the player" % (int((pre & ~sel_free).sum()), int(pre.sum())))
    else:                                # old mod / fakes: no overlap_capsule -> headroom sphere cast only
        idx = np.argwhere(pre)
        rays = [{"from": [float(xs[ix]), float(H[iz, ix]) + 0.45, float(zs[iz])], "dir": [0, 1, 0], "radius": p.cast_r, "mask": "level",
                 "max": p.head_h - 0.45} for iz, ix in idx]
        res = _cast(gc, rays)
        low = np.zeros((nz, nx), dtype=bool)
        for (iz, ix), r in zip(idx, res):
            if r.get("hit"):
                low[iz, ix] = True
        ok = pre & ~low
        say("headroom %d rays, %d low-ceiling cells (%.1fs)" % (len(rays), int(low.sum()), _now() - t0))

    # 3b) bridges (planks over lava): paint their top surface as standable, not lava
    for (biz, bix), (by, bgx, bgz) in _bridge_columns(gc, xs, zs, cell, say).items():
        H[biz, bix], GX[biz, bix], GZ[biz, bix] = by, bgx, bgz
        ok[biz, bix] = True
        haz[biz, bix] = False

    # 4) edges: classify from heights, then verify with sphere casts
    E = classify_edges(H, GX, GZ, ok, cell, p)
    nblocked = _cast_verify_edges(gc, H, E, xs, zs, wy, p, say)
    say("edge casts blocked %d undirected edges (%.1fs)" % (nblocked, _now() - t0))

    g = NavGrid(H, GX, GZ, ok, E, cell, xs[0], zs[0], wy, p, island=info["number"], hz=haz,
                meta={"built": time.strftime("%Y-%m-%d %H:%M:%S"), "centre": list(info["centre"]), "ytop": ytop,
                      "bounds": [float(xmin), float(zmin), float(xmax), float(zmax)], "build_secs": round(_now() - t0, 1)})
    if save:
        path = grid_path(info["number"], cell)
        g.save(path)
        say("saved %s (%d ok cells of %d, %.1fs)" % (path, int(ok.sum()), nx * nz, _now() - t0))
    return g


def _cast_verify_edges(gc, H, E, xs, zs, wy, p: NavParams, say) -> int:
    """Sphere-cast every geometrically plausible undirected edge (forward dirs 0..3) at knee + chest height; walk edges along the
    ground chord, jump/drop edges level with the higher end.  Blocked edges are zeroed in both directions."""
    nz, nx = H.shape
    rays: List[dict] = []
    owners: List[Tuple[int, int, int]] = []
    Hn = np.where(np.isnan(H), 0.0, H)
    for k in range(4):
        dx, dz = DIRS[k]
        kk = k + 4
        za, zb = _slices(nz, dz)
        xa, xb = _slices(nx, dx)
        code = E[k][za, xa]
        rev = E[kk][zb, xb]            # reverse direction codes, aligned with A cells
        pair = (code != 0) | (rev != 0)
        ia = np.argwhere(pair)
        for iz, ix in ia:
            az, ax = iz + za.start, ix + xa.start
            bz, bx = az + dz, ax + dx
            ya, yb = float(Hn[az, ax]), float(Hn[bz, bx])
            walk = code[iz, ix] == WALK or rev[iz, ix] == WALK
            if walk:
                y0, y1 = ya, yb
            else:
                y0 = y1 = max(ya, yb)
            for h in (p.low_h, p.high_h):
                rays.append({"from": [float(xs[ax]), y0 + h, float(zs[az])], "to": [float(xs[bx]), y1 + h, float(zs[bz])],
                             "radius": p.cast_r, "mask": "level"})
                owners.append((k, az, ax))
    say("verifying %d edge casts" % len(rays))
    res = _cast(gc, rays)
    nb = set()
    for (k, az, ax), r in zip(owners, res):
        if r.get("hit"):
            nb.add((k, az, ax))
    for k, az, ax in nb:
        dx, dz = DIRS[k]
        E[k, az, ax] = 0
        E[k + 4, az + dz, ax + dx] = 0
    return len(nb)


def _fingerprint_ok(gc, grid: NavGrid, n: int = 24) -> bool:
    """Re-cast a few random OK cells; the cached grid is stale if the ground moved."""
    ys, xs_ = np.where(grid.ok)
    if len(ys) == 0:
        return False
    ytop = float(grid.meta.get("ytop", 120.0))
    rng = random.Random(1)
    pick = [rng.randrange(len(ys)) for _ in range(min(n, len(ys)))]
    rays = [{"from": [grid.xz_of(int(xs_[i]), int(ys[i]))[0], ytop, grid.xz_of(int(xs_[i]), int(ys[i]))[1]], "dir": [0, -1, 0],
             "mask": "level", "max": ytop + 60.0} for i in pick]
    res = _cast(gc, rays)
    bad = 0
    examples = []
    for i, r in zip(pick, res):
        h = float(grid.H[ys[i], xs_[i]])
        if not r.get("hit") or not (-0.15 <= h - r["point"][1] <= 0.75):        # resting capsule feet are 0..0.7 m above the ray hit on stairs / nosings
            bad += 1
            if len(examples) < 3:
                examples.append((grid.xz_of(int(xs_[i]), int(ys[i])), round(h, 2), r["point"][1] if r.get("hit") else None, r.get("collider")))
    if bad > max(2, len(pick) // 4):
        log.warning("nav: grid fingerprint mismatch %d/%d (island %s, built %s, ytop %s): %s", bad, len(pick), grid.island,
                    grid.meta.get("built"), ytop, examples)
        return False
    return True


_GRIDS: Dict[Tuple[int, float], NavGrid] = {}
_BUILDS: Dict[int, "threading.Thread"] = {}
_AUTO_CELLS = (0.25, 0.5, 1.0)      # cached resolutions are tried in this order (only Island 5 has a 0.25 m grid: leaps need it)


def _cached_grid(num: int, cell: float) -> Optional[NavGrid]:
    g = _GRIDS.get((num, cell))
    return g


def get_grid(gc, island: Optional[int] = None, cell: Optional[float] = None, rebuild: bool = False, verify: bool = True) -> NavGrid:
    """Grid of the active island: in-process cache -> data/nav/island<k>_<cell>.npz (checked against NAV_VERSION/params and a
    random-cell fingerprint) -> build from the live game.  cell=None: use whatever resolution is cached (0.5 then 1.0), else
    build with the automatic resolution (0.5 m, 1 m for very big islands).  Waits for a running prefetch_grid() of the island."""
    info = _island_info_ready(gc)
    num = info["number"] if island is None else island
    if island is not None and island != info["number"]:
        raise ValueError("island %s requested but island %s is the active scene" % (island, info["number"]))
    th = _BUILDS.get(num)
    if th is not None and th.is_alive() and th is not threading.current_thread():
        log.info("nav: waiting for the background grid build of island %d", num)
        th.join(timeout=900.0)
    cells = (cell,) if cell is not None else _AUTO_CELLS
    if not rebuild:
        for c in cells:
            if (num, c) in _GRIDS:
                return _GRIDS[(num, c)]
        for c in cells:
            path = grid_path(num, c)
            if os.path.exists(path):
                g = NavGrid.load(path, expect_key=params_key(NavParams(cell=c)))
                if g is not None and verify and not _fingerprint_ok(gc, g):
                    log.warning("nav: cached grid %s no longer matches the scene -> rebuilding", path)
                    g = None
                if g is not None:
                    _GRIDS[(num, c)] = g
                    return g
    g = build_grid(gc, island=num, cell=cell)
    _GRIDS[(num, g.cell)] = g
    return g


def prefetch_grid(gc, island: Optional[int] = None, cell: Optional[float] = None, rebuild: bool = False) -> "threading.Thread":
    """Start loading / building the active island's grid in a background thread (own connection, read-only raycasts, no game
    lock needed) and return the thread.  Call it as soon as an island scene is loaded (e.g. travel.sail_to on arrival); the
    first nav_go_to / get_grid then waits for it instead of building again."""
    info = island_info(gc)
    num = info["number"] if island is None else island
    th = _BUILDS.get(num)
    if th is not None and th.is_alive():
        return th
    port = getattr(gc, "port", None)
    if port is not None:
        from .client import GameClient
        c2 = GameClient(port=port)
    else:                                                          # offline fakes
        c2 = gc

    def work():
        try:
            get_grid(c2, island=num, cell=cell, rebuild=rebuild)
        except Exception as e:
            log.error("nav.prefetch_grid(island %d) failed: %s", num, e)
        finally:
            if port is not None:
                c2.close()

    th = threading.Thread(target=work, name="nav-grid-%d" % num, daemon=True)
    _BUILDS[num] = th
    th.start()
    return th


# --------------------------------------------------------------------------------------------------------------------
# planning
# --------------------------------------------------------------------------------------------------------------------
def _flat(grid: NavGrid, ix: int, iz: int) -> int:
    return iz * grid.nx + ix


def reachable_mask(grid: NavGrid, start: Tuple[int, int], allow_swim: bool = False) -> np.ndarray:
    """Cells reachable from `start` over non-blocked edges (BFS)."""
    seen = np.zeros(grid.H.shape, dtype=bool)
    if not grid.passable(*start):
        return seen
    nx, nz = grid.nx, grid.nz
    seen_f = bytearray(nx * nz)
    s = start[1] * nx + start[0]
    seen_f[s] = 1
    stack = [s]
    Eb = grid._E_bytes
    okl = grid._ok_list
    learned = grid.blocked.ravel()
    leaps = grid.leaps
    while stack:
        cur = stack.pop()
        iz, ix = divmod(cur, nx)
        for k in range(8):
            if Eb[k][cur] == 0:
                continue
            dx, dz = DIRS[k]
            jx, jz = ix + dx, iz + dz
            if not (0 <= jx < nx and 0 <= jz < nz):
                continue
            n = jz * nx + jx
            if seen_f[n] or not okl[n] or learned[n]:
                continue
            seen_f[n] = 1
            stack.append(n)
        if leaps:
            for n, _code, _d in leaps.get(cur, ()):
                if not seen_f[n] and okl[n] and not learned[n]:
                    seen_f[n] = 1
                    stack.append(n)
    return np.frombuffer(bytes(seen_f), dtype=np.uint8).reshape(nz, nx).astype(bool)


def nearest_cell(grid: NavGrid, x: float, z: float, mask: Optional[np.ndarray] = None, max_dist: float = 1e9,
                 y: Optional[float] = None, y_weight: float = 0.35) -> Optional[Tuple[int, int, float]]:
    """Nearest cell (ix, iz, horizontal dist) in `mask` (default: passable cells) to world (x, z).  With `y`, cells on another
    level are penalised (y_weight per metre of height difference) so a goal on a platform snaps to the platform."""
    m = (grid.ok & ~grid.blocked & ~grid.hz) if mask is None else mask
    iz, ix = np.nonzero(m)
    if len(iz) == 0:
        return None
    X = grid.x0 + ix * grid.cell
    Z = grid.z0 + iz * grid.cell
    d = np.hypot(X - x, Z - z)
    score = d if y is None else d + y_weight * np.abs(grid.H[iz, ix] - y)
    j = int(np.argmin(score))
    if d[j] > max_dist:
        return None
    return int(ix[j]), int(iz[j]), float(d[j])


def nearest_dry(grid: NavGrid, pos, max_dist: float = 20.0, reach_from=None, margin: float = DRY_MARGIN) -> dict:
    """Nearest standable DRY cell (ground > water + margin, walkable, not a learned obstacle) to `pos` (x, y, z) or (x, z), within
    `max_dist` m; prefers cells with no blocked edges around them (not hugging a wall).  reach_from=(x, y, z): only cells in the same
    walkable component as the walkable cell nearest to that point (so the spot can be walked to from there).  Use it for stand points
    at the water's edge instead of teleporting to the raw coordinates.  Returns {ok, reason, pos (x, y, z), dist, cell}."""
    x, z = (pos[0], pos[2]) if len(pos) >= 3 else (pos[0], pos[1])
    m = grid.ok & ~grid.blocked & ~grid.hz & (np.nan_to_num(grid.H, nan=-1e9) > grid.water_y + margin)
    if grid.hz.any():                                           # never a stand point beside lava (a rescue / teleport target must be safe)
        m &= ~_dilate(grid.hz, max(1, int(round(1.5 / grid.cell))))
    if reach_from is not None:
        rx, rz = (reach_from[0], reach_from[2]) if len(reach_from) >= 3 else (reach_from[0], reach_from[1])
        rc = nearest_cell(grid, rx, rz, max_dist=12.0)
        if rc is not None:
            labels, _ = grid.components()
            m = m & (labels == labels[rc[1], rc[0]])
    c = nearest_cell(grid, x, z, mask=m & grid.open, max_dist=max_dist)
    c2 = nearest_cell(grid, x, z, mask=m, max_dist=max_dist)
    if c is None or (c2 is not None and c2[2] + 1.5 < c[2]):          # an open cell only if it is not much further than any dry cell
        c = c2
    if c is None:
        return _fail("no dry standable cell within %.0f m" % max_dist)
    q = grid.point(c[0], c[1])
    return _ok(pos=q, dist=c[2], cell=(c[0], c[1]))


def rescue_from_water(gc, grid: Optional[NavGrid] = None, timeout: float = 12.0, max_dist: float = 80.0) -> dict:
    """The player is swimming / head underwater (fell in, walked off a ledge, a bad teleport): look at the nearest dry cell, hold W and
    stroke (Space) every 0.45 s until standing on dry ground (not swimming, head out, ground > water + 0.3 m) or the dry cell is reached.
    Returns {ok, reason, secs, pos, target, dist}.  ok=True immediately when already on dry land.  Always releases W."""
    t0 = _now()
    s = _poll(gc)
    pl = s.get("player")
    if not pl:
        return _fail("no player")
    if pl.get("dead"):
        return _fail("player dead")
    try:
        g = grid or get_grid(gc)
    except Exception as e:
        return _fail("no grid: %s" % e)
    sw0 = bool(pl.get("swimming") or pl.get("head_underwater"))

    def on_dry(p) -> bool:
        feet = p.get("feet_pos") or p["pos"]
        return (not p.get("swimming")) and (not p.get("head_underwater")) and _is_dry(g, feet[0], feet[2])

    if on_dry(pl):
        return _ok(secs=0.0, pos=pl["pos"], target=None, dist=0.0, was_swimming=sw0)
    keys = _Keys(gc)
    last_stroke = 0.0
    target = None
    try:
        while _now() - t0 < timeout:
            s = _poll(gc)
            pl = s.get("player")
            if not pl or pl.get("dead"):
                return _fail("player lost / dead while rescuing", secs=_now() - t0)
            if on_dry(pl):
                return _ok(secs=_now() - t0, pos=pl["pos"], target=target, dist=0.0, was_swimming=sw0)
            pos = pl["pos"]
            if target is None or _now() - t0 > 6.0:
                d = nearest_dry(g, pos, max_dist=max_dist)
                if not d["ok"]:
                    return _fail("no dry land within %.0f m" % max_dist, secs=_now() - t0)
                target = d["pos"]
            gc.look_at(yaw=_bearing(pos, target), wait=False, tolerance=3.0, timeout=0.5)
            keys.set({"W"})
            if (pl.get("swimming") or pl.get("head_underwater")) and _now() - last_stroke > 0.45:
                gc.tap("Space", wait=False)
                last_stroke = _now()
            _sleep(0.05)
        pl = (_poll(gc).get("player") or {})
        return _fail("still in the water after %.0f s" % timeout, secs=_now() - t0, pos=pl.get("pos"), target=target)
    finally:
        try:
            keys.release()
            gc.call("look_cancel", raise_on_error=False)
        except Exception as e:
            log.error("nav.rescue_from_water: key release failed: %s", e)


def _astar(grid: NavGrid, s: Tuple[int, int], g: Tuple[int, int]) -> Optional[List[Tuple[int, int, int]]]:
    """8-connected A*; returns [(ix, iz, edge_code_into_node)] from s to g or None."""
    nx, nz = grid.nx, grid.nz
    c = grid.cell
    p = grid.params
    Eb = grid._E_bytes
    mult = grid._mult_list
    okl = grid._ok_list
    learned = grid.blocked.ravel()
    hcd = grid._haz_cost_d
    hdm = grid._haz_dmg_d
    leaps = grid.leaps
    S = s[1] * nx + s[0]
    G = g[1] * nx + g[0]
    gx, gz = g
    Hf = grid.H.ravel()
    blen: Dict[int, float] = {S: 0.0}                      # metres walked along the best path to a node (arrival time of the hazard test)
    best: Dict[int, float] = {S: 0.0}
    came: Dict[int, Tuple[int, int]] = {}
    heap: List[Tuple[float, int, int]] = [(0.0, 0, S)]
    cnt = 0
    closed = set()
    diag = c * math.sqrt(2.0)
    while heap:
        f, _, cur = heapq.heappop(heap)
        if cur == G:
            break
        if cur in closed:
            continue
        closed.add(cur)
        iz, ix = divmod(cur, nx)
        gcur = best[cur]
        for k in range(8):
            code = Eb[k][cur]
            if code == 0:
                continue
            dx, dz = DIRS[k]
            jx, jz = ix + dx, iz + dz
            if not (0 <= jx < nx and 0 <= jz < nz):
                continue
            n = jz * nx + jx
            if n in closed or not okl[n] or learned[n]:
                continue
            d = c if (dx == 0 or dz == 0) else diag
            cost = d * 0.5 * (mult[n] + mult[cur])
            if hcd:
                cost += d * hcd.get(n, 0.0)
            if hdm:
                hz_ = hdm.get(n)
                if hz_ is not None and hz_[1] > blen[cur] / HAZ_SPEED:       # the hazard is still there when we arrive
                    dmg = hz_[0] * d / HAZ_SPEED
                    if cur not in hdm:
                        dmg += hz_[2]                                         # first contact: the status keeps ticking after we leave
                    cost += HAZ_M_PER_HP * dmg
            if code == JUMP:
                cost += p.jump_cost + 1.5 * max(0.0, float(Hf[n] - Hf[cur]))
            elif code == DROP:
                cost += p.drop_cost + 0.5 * max(0.0, float(Hf[cur] - Hf[n]))
            ng = gcur + cost
            if ng < best.get(n, 1e18):
                best[n] = ng
                blen[n] = blen[cur] + d
                came[n] = (cur, int(code))
                ddx, ddz = abs(jx - gx), abs(jz - gz)
                h = c * (max(ddx, ddz) + (math.sqrt(2.0) - 1.0) * min(ddx, ddz))
                cnt += 1
                heapq.heappush(heap, (ng + h, cnt, n))
        if leaps:
            for n, code, d in leaps.get(cur, ()):
                if n in closed or not okl[n] or learned[n]:
                    continue
                jz, jx = divmod(n, nx)
                cost = d * 0.5 * (mult[n] + mult[cur])
                if hcd:
                    cost += d * hcd.get(n, 0.0)
                if hdm:
                    hz_ = hdm.get(n)
                    if hz_ is not None and hz_[1] > blen[cur] / HAZ_SPEED:
                        dmg = hz_[0] * d / HAZ_SPEED
                        if cur not in hdm:
                            dmg += hz_[2]
                        cost += HAZ_M_PER_HP * dmg
                if code == GAP:
                    cost += p.jump_cost + GAP_RISK_M                               # airborne over the hazard: no contact, only the flight risk
                elif code == JUMP:
                    cost += p.jump_cost + 4.0 + 3.0 * max(0.0, float(Hf[n] - Hf[cur]))     # a leap is riskier than a ledge hop: prefer walking round
                else:
                    cost += p.drop_cost + 1.0 + 0.5 * max(0.0, float(Hf[cur] - Hf[n]))
                ng = gcur + cost
                if ng < best.get(n, 1e18):
                    best[n] = ng
                    blen[n] = blen[cur] + d
                    came[n] = (cur, int(code))
                    ddx, ddz = abs(jx - gx), abs(jz - gz)
                    h = c * (max(ddx, ddz) + (math.sqrt(2.0) - 1.0) * min(ddx, ddz))
                    cnt += 1
                    heapq.heappush(heap, (ng + h, cnt, n))
    if G not in came and S != G:
        return None
    out: List[Tuple[int, int, int]] = []
    cur = G
    while cur != S:
        prev, code = came[cur]
        iz, ix = divmod(cur, nx)
        out.append((ix, iz, code))
        cur = prev
    iz, ix = divmod(S, nx)
    out.append((ix, iz, 0))
    out.reverse()
    return out


def _seg_walkable(grid: NavGrid, ax: float, az: float, bx: float, bz: float) -> bool:
    """Straight segment (world x/z) stays on 'open' cells joined by walk edges."""
    d = math.hypot(bx - ax, bz - az)
    n = max(1, int(math.ceil(d / (grid.cell * 0.5))))
    prev = None
    for i in range(n + 1):
        t = i / n
        ix, iz = grid.cell_of(ax + (bx - ax) * t, az + (bz - az) * t)
        if not grid.inside(ix, iz):
            return False
        if prev is not None and (ix, iz) == prev:
            continue
        if not grid.ok[iz, ix] or grid.blocked[iz, ix] or grid.haz_forbid[iz, ix] or grid.hz[iz, ix]:
            return False
        if prev is not None:
            dd = (ix - prev[0], iz - prev[1])
            k = DIR_INDEX.get(dd)
            if k is None or grid.E[k, prev[1], prev[0]] != WALK:
                return False
        if 0 < i < n and not grid.open[iz, ix]:
            return False
        prev = (ix, iz)
    return True


def smooth_nodes(grid: NavGrid, nodes: List[Tuple[int, int, int]]) -> List[Tuple[int, int, int]]:
    """String pulling over runs of walk edges; jump/drop edges keep both endpoints."""
    if len(nodes) <= 2:
        return nodes
    out = [nodes[0]]
    i = 0
    n = len(nodes)
    while i < n - 1:
        # edges after i that are not walk end the run: the next node must be taken as is
        if nodes[i + 1][2] != WALK:
            out.append(nodes[i + 1])
            i += 1
            continue
        best = i + 1
        fails = 0
        j = i + 2
        while j < n and fails < 8:
            # a jump / drop edge inside (i, j] cannot be skipped
            if nodes[j][2] != WALK:
                break
            ax, az = grid.xz_of(nodes[i][0], nodes[i][1])
            bx, bz = grid.xz_of(nodes[j][0], nodes[j][1])
            if _seg_walkable(grid, ax, az, bx, bz):
                best, fails = j, 0
            else:
                fails += 1
            j += 1
        out.append(nodes[best])
        i = best
    return out


def find_path(grid: NavGrid, start, goal, *, allow_swim: bool = False, max_snap: float = 1e9, smooth: bool = True) -> dict:
    """A* over the grid.  `start` / `goal` are (x, y, z) or (x, z).  Both are snapped to passable cells (the goal to the
    nearest cell REACHABLE from the start).  Returns {ok, reason, points[(x,y,z)], kinds['start'|'walk'|'jump'|'drop'],
    length, snapped_goal, snap_dist, start_snap_dist, ...}."""
    sx, sz = (start[0], start[2]) if len(start) >= 3 else (start[0], start[1])
    gx, gz = (goal[0], goal[2]) if len(goal) >= 3 else (goal[0], goal[1])
    grid.expire_learned()
    grid.expire_banned()
    sy = start[1] if len(start) >= 3 else None
    gy = goal[1] if len(goal) >= 3 else None
    ns = nearest_cell(grid, sx, sz, max_dist=12.0, y=sy)
    if ns is None:
        return _fail("start is not near any walkable cell", start=(sx, sz))
    g0 = nearest_cell(grid, gx, gz, y=gy)                    # nearest walkable cell to the goal, in ANY component
    if g0 is not None:
        labels, sizes = grid.components()
        if sizes.get(int(labels[ns[1], ns[0]]), 0) < POCKET_CELLS and labels[g0[1], g0[0]] != labels[ns[1], ns[0]]:
            # we stand next to a tiny pocket (a rock in the shallows next to the boat): start on the goal's side instead
            alt = nearest_cell(grid, sx, sz, mask=(labels == labels[g0[1], g0[0]]) & ~grid.blocked, max_dist=12.0, y=sy)
            if alt is not None:
                ns = alt
    s = (ns[0], ns[1])
    reach = reachable_mask(grid, s)
    ng = nearest_cell(grid, gx, gz, mask=reach & ~grid.blocked & ~grid.hz, y=gy)
    if ng is None:
        return _fail("goal region unreachable from start", goal=(gx, gz))
    snap = ng[2]
    if snap > max_snap:
        return _fail("goal is %.1f m from the nearest reachable cell" % snap, snap_dist=snap)
    g = (ng[0], ng[1])
    nodes = _astar(grid, s, g)
    if nodes is None:
        return _fail("no path", start=(sx, sz), goal=(gx, gz))
    raw_len = len(nodes)
    if smooth:
        nodes = smooth_nodes(grid, nodes)
    pts = [grid.point(ix, iz) for ix, iz, _ in nodes]
    kinds = ["start"] + [KIND_NAMES.get(code, "walk") for _, _, code in nodes[1:]]
    length = sum(math.hypot(pts[i][0] - pts[i - 1][0], pts[i][2] - pts[i - 1][2]) for i in range(1, len(pts)))
    gxz = grid.xz_of(*g)
    return _ok(points=pts, kinds=kinds, length=length, raw_nodes=raw_len, snapped_goal=(gxz[0], pts[-1][1], gxz[1]),
               snap_dist=snap, start_snap_dist=ns[2], jumps=sum(1 for k in kinds if k == "jump"), n_points=len(pts))


# --------------------------------------------------------------------------------------------------------------------
# reachability + NPC stand points (helpers for bot.run / economy)
# --------------------------------------------------------------------------------------------------------------------
def reachable_grid(grid: NavGrid, a, b, *, max_snap: float = 0.8, max_dy: float = 1.0, max_len: Optional[float] = None,
                   state: Optional[dict] = None) -> dict:
    """Can the player WALK (steps / jumps / drops on the grid, no teleport) from `a` to `b` (x, y, z) or (x, z)?  `b` must itself be standable:
    the nearest cell reachable from `a` has to lie within `max_snap` m of it horizontally and (when `b` has a height) within `max_dy` m
    vertically (a roof / counter / deck next to the reachable floor does NOT count).  Returns {ok, reachable, reason, length, jumps,
    snap_dist, dy, hazard_dmg, plan}; never logs a warning for a plain 'no'."""
    plan = find_path(grid, a, b, max_snap=max_snap)
    if not plan["ok"]:
        return {"ok": False, "reachable": False, "reason": plan["reason"], "length": None, "jumps": None, "snap_dist": plan.get("snap_dist"),
                "dy": None, "hazard_dmg": None, "plan": plan}
    end = plan["points"][-1]
    dy = abs(end[1] - b[1]) if len(b) >= 3 else 0.0
    out = {"ok": True, "reachable": True, "reason": "ok", "length": plan["length"], "jumps": plan.get("jumps", 0),
           "snap_dist": plan["snap_dist"], "dy": dy, "hazard_dmg": 0.0, "plan": plan}
    if grid._haz_dmg_d:
        out["hazard_dmg"] = hazard_dmg_est(grid, plan, state=state)["dmg"]
    why = None
    if plan["snap_dist"] > max_snap:
        why = "goal is %.1f m from the nearest reachable cell" % plan["snap_dist"]
    elif len(b) >= 3 and dy > max_dy:
        why = "goal height %.2f vs reachable floor %.2f (dy %.2f > %.2f)" % (b[1], end[1], dy, max_dy)
    elif max_len is not None and plan["length"] > max_len:
        why = "path %.1f m > %.1f m" % (plan["length"], max_len)
    if why:
        out.update(ok=False, reachable=False, reason=why)
    return out


def reachable(gc, a, b, *, grid: Optional[NavGrid] = None, max_snap: float = 0.8, max_dy: float = 1.0, max_len: Optional[float] = None) -> dict:
    """reachable_grid on the active island's grid (loaded / built by get_grid).  a=None: the player's feet.  See reachable_grid.
    {ok, reachable, reason, length, jumps, snap_dist, dy, hazard_dmg}.  ok / reachable are False (with the reason) when the grid cannot be
    obtained or the player is absent."""
    s = None
    if a is None:
        s = gc.state(creatures=False, npcs=False, items=False)
        pl = s.get("player")
        if not pl:
            return {"ok": False, "reachable": False, "reason": "no player"}
        a = pl.get("feet_pos") or pl["pos"]
    try:
        g = grid or get_grid(gc)
    except Exception as e:
        return {"ok": False, "reachable": False, "reason": "no grid: %s" % e}
    r = reachable_grid(g, a, b, max_snap=max_snap, max_dy=max_dy, max_len=max_len, state=s)
    r.pop("plan", None)
    return r


STAND_FRONT_ARC = 45.0                      # a stand point lies within +-45 deg of the NPC's facing (bearing from its feet)
STAND_FLOOR_TOL = 0.4                       # ... with the player's feet within +-0.4 m of the NPC's feet height
STAND_RADII = (1.2, 1.5, 1.8, 2.1, 2.5)     # distance from the trigger capsule's axis
_NPC_CAPSULES: Dict[Tuple[int, str], Optional[tuple]] = {}


def _npc_fields(npc) -> Tuple[Optional[int], str, Tuple[float, float, float], float, Optional[int]]:
    """(id, name, feet (x, y, z), facing yaw deg, island idx) from a world.Npc, a state.npcs[] dict + yaw, or a plain dict."""
    if isinstance(npc, dict):
        pos = npc.get("pos") or npc.get("feet")
        return npc.get("id"), str(npc.get("name") or ""), tuple(pos), float(npc.get("yaw", 0.0)), npc.get("island")
    return getattr(npc, "id", None), str(getattr(npc, "name", "")), tuple(npc.pos), float(npc.yaw), getattr(npc, "island", None)


def npc_trigger_capsule(gc, npc) -> Optional[tuple]:
    """(centre (x, y, z), radius, y_min, y_max) of the NPC's eating trigger (the CapsuleCollider trigger on its object, via read-only
    `find colliders:true`); cached per NPC.  None when unavailable."""
    nid, name, feet, yaw, isl = _npc_fields(npc)
    key = (nid if nid is not None else -1, name)
    if key in _NPC_CAPSULES:
        return _NPC_CAPSULES[key]
    cap = None
    try:
        r = gc.call("find", name=name, colliders=True, max=4)
        for x in r.get("results", []):
            for c in x.get("colliders") or []:
                if c.get("type") == "CapsuleCollider" and c.get("is_trigger"):
                    ctr, size = c["bounds_center"], c["bounds_size"]
                    cap = (tuple(ctr), float(c.get("radius") or 0.6), ctr[1] - size[1] / 2, ctr[1] + size[1] / 2)
                    break
            if cap:
                break
    except Exception as e:
        log.warning("nav.npc_trigger_capsule(%s) failed: %s", name, e)
    if cap is not None:
        _NPC_CAPSULES[key] = cap
    return cap


def _npc_mouth(gc, npc) -> Optional[tuple]:
    """state.npcs[].mouth_pos of that NPC (ItemMouthPos), else None."""
    nid, name, feet, yaw, isl = _npc_fields(npc)
    try:
        s = gc.state(npcs=True, creatures=False, items=False)
        best = None
        for n in s.get("npcs") or []:
            if (nid is not None and n.get("id") == nid) or (name and n.get("name") == name):
                d = math.hypot(n["pos"][0] - feet[0], n["pos"][2] - feet[2])
                if best is None or d < best[0]:
                    best = (d, n)
        if best is not None and best[0] < 3.0 and best[1].get("mouth_pos"):
            return tuple(best[1]["mouth_pos"])
    except Exception as e:
        log.debug("nav._npc_mouth: %s", e)
    return None


def stand_ring(center, feet, yaw: float, radii=STAND_RADII, arc: float = STAND_FRONT_ARC, step_deg: float = 15.0) -> List[tuple]:
    """Ring points around `center` (the trigger capsule axis) inside the NPC's FRONT ARC (bearing from its feet within +-arc of `yaw`):
    [(score, da_deg, r, (x, z))], best first (near the facing line, ~1.5 m from the axis)."""
    out = []
    n = int(arc // step_deg)
    for k in range(-n, n + 1):
        da = k * step_deg
        a = math.radians(yaw + da)
        for r in radii:
            x, z = center[0] + math.sin(a) * r, center[2] + math.cos(a) * r
            if abs(_angdiff(_bearing(feet, (x, 0.0, z)), yaw)) <= arc + 1e-6:
                out.append((abs(da) / step_deg * 0.4 + abs(r - 1.5), da, r, (x, z)))
    out.sort(key=lambda t: t[0])
    return out


def npc_stand_points(gc, npc, *, start=None, grid: Optional[NavGrid] = None, max_n: int = 12, radii=STAND_RADII, arc: float = STAND_FRONT_ARC,
                     floor_tol: float = STAND_FLOOR_TOL, min_r: float = 0.0) -> dict:
    """Valid places to stand when feeding / selling to `npc` (a world.Npc, or {id, name, pos (feet), yaw}), best first.  EVERY rule is strict:
      * front arc: bearing from the NPC's feet within +-`arc` (45 deg) of its facing yaw,
      * floor: the ground there within +-`floor_tol` (0.4 m) of the NPC's feet height (a raised deck / counter side / shop roof is out),
      * dry (ground >= water + 0.3), the player capsule fits (overlap_capsule), standable on the nav grid,
      * raycast line of sight eye -> the NPC's trigger capsule axis (its own body / a low counter is fine),
      * REACHABLE by walking from `start` (default: the player) - nav.reachable_grid.
    Returns {ok, points [{pos (x, floor + 0.05, z), da, r, floor, path_len, jumps}], aim (x, y, z), feet, rejected {floor, dry, capsule, los,
    unreachable}}.  ok=False (reason) when nothing qualifies.  Read-only (raycasts / overlap / find)."""
    nid, name, feet, yaw, isl = _npc_fields(npc)
    cap = npc_trigger_capsule(gc, npc)
    mouth = _npc_mouth(gc, npc) or (feet[0], feet[1] + 1.46, feet[2])
    if cap:
        aim = (cap[0][0], max(cap[2] + 0.5, min(cap[0][1], mouth[1])), cap[0][2])
        center = aim
        rr = radii
    else:
        aim = mouth
        center = mouth
        rr = (0.95, 1.35, 1.75, 2.15)
    rr = tuple(r for r in rr if r >= min_r)
    cands = stand_ring(center, feet, yaw, rr, arc)
    rej = {"floor": 0, "dry": 0, "capsule": 0, "los": 0, "unreachable": 0}
    if not cands:
        return _fail("no candidates in the front arc", rejected=rej, aim=aim, feet=feet, points=[])
    s = gc.state(creatures=False, npcs=False, items=False)
    wy = float((s.get("physics") or {}).get("water_height", (s.get("island") or {}).get("water_height", -1.0)) or -1.0)
    # floors: probe from 2.6 m above the NPC's feet (under a shop roof, ABOVE a counter)
    res = _cast(gc, [{"from": [c[3][0], feet[1] + 2.6, c[3][1]], "dir": [0, -1, 0], "max": 12.0, "mask": "level"} for c in cands])
    keep = []
    for c, r in zip(cands, res):
        f = float(r["point"][1]) if r.get("hit") else None
        if f is None or abs(f - feet[1]) > floor_tol:
            rej["floor"] += 1
        elif f < wy + DRY_MARGIN:
            rej["dry"] += 1
        else:
            keep.append((c, f))
    pts = [(c[3][0], f + 0.05, c[3][1]) for c, f in keep]
    free = _capsule_free(gc, pts) if pts else []
    if free is None:
        free = [True] * len(pts)
    keep2 = []
    for (c, f), p, fr in zip(keep, pts, free):
        if fr:
            keep2.append((c, f, p))
        else:
            rej["capsule"] += 1
    if keep2:
        los = _cast(gc, [{"from": [p[0], p[1] + 1.6, p[2]], "to": list(aim), "mask": "level"} for _, _, p in keep2])
    else:
        los = []
    keep3 = []
    for (c, f, p), r in zip(keep2, los):
        if (not r.get("hit")) or math.dist(r.get("point") or aim, aim) < 0.9:
            keep3.append((c, f, p))
        else:
            rej["los"] += 1
    try:
        g = grid or get_grid(gc)
    except Exception as e:
        log.warning("nav.npc_stand_points: no nav grid (%s): reachability unchecked", e)
        g = None
    if start is None:
        pl = s.get("player") or {}
        start = pl.get("feet_pos") or pl.get("pos")
    out = []
    for c, f, p in keep3:
        info = {"length": None, "jumps": None}
        if g is not None and start is not None:
            rch = reachable_grid(g, start, p, max_snap=0.8, max_dy=floor_tol + 0.3)
            if not rch["reachable"]:
                rej["unreachable"] += 1
                continue
            info = {"length": rch["length"], "jumps": rch["jumps"]}
        out.append({"pos": p, "da": c[1], "r": c[2], "floor": f, "path_len": info["length"], "jumps": info["jumps"]})
        if len(out) >= max_n:
            break
    if not out:
        return _fail("no valid stand point in the front arc of %s" % name, points=[], aim=aim, feet=feet, rejected=rej)
    return _ok(points=out, aim=aim, feet=feet, rejected=rej)


# --------------------------------------------------------------------------------------------------------------------
# following
# --------------------------------------------------------------------------------------------------------------------
def _hdist(a, b) -> float:
    return math.hypot(a[0] - b[0], a[2] - b[2])


def _bearing(a, b) -> float:
    return math.degrees(math.atan2(b[0] - a[0], b[2] - a[2])) % 360.0


def _angdiff(a: float, b: float) -> float:
    d = (a - b) % 360.0
    return d - 360.0 if d > 180.0 else d


def _poll(gc) -> dict:
    return gc.state(creatures=False, npcs=False, items=False)


class _Keys:
    """Tracks which keys we hold so every change is one call and release is guaranteed."""

    def __init__(self, gc):
        self.gc = gc
        self.held = set()

    def set(self, want):
        want = set(want)
        for k in self.held - want:
            self.gc.key_up(k)
        for k in want - self.held:
            self.gc.key_down(k)
        self.held = want

    def add(self, k):
        if k not in self.held:
            self.gc.key_down(k)
            self.held.add(k)

    def drop(self, k):
        if k in self.held:
            self.gc.key_up(k)
            self.held.discard(k)

    def release(self):
        try:
            for k in list(self.held):
                self.gc.key_up(k)
        finally:
            self.held.clear()


def _polyline_project(pts, seg0: int, p, window: int = 3):
    """Closest point of the polyline segments [seg0, seg0+window] to p (x/z): returns (seg index, t, point, dist)."""
    best = None
    for i in range(seg0, min(len(pts) - 1, seg0 + window)):
        a, b = pts[i], pts[i + 1]
        vx, vz = b[0] - a[0], b[2] - a[2]
        L2 = vx * vx + vz * vz
        t = 0.0 if L2 < 1e-9 else max(0.0, min(1.0, ((p[0] - a[0]) * vx + (p[2] - a[2]) * vz) / L2))
        q = (a[0] + vx * t, a[1] + (b[1] - a[1]) * t, a[2] + vz * t)
        d = math.hypot(p[0] - q[0], p[2] - q[2])
        if best is None or d < best[3] - 1e-6:
            best = (i, t, q, d)
    return best


def _carrot(pts, kinds, seg: int, q, look: float):
    """Point `look` metres further along the polyline from q (on segment seg).  Never aims past the take-off point of a
    jump/drop nor past the landing point of the segment we are on."""
    cur = q
    i = seg
    remain = look
    while i < len(pts) - 1:
        b = pts[i + 1]
        d = _hdist(cur, b)
        if d >= remain:
            f = remain / max(d, 1e-9)
            return (cur[0] + (b[0] - cur[0]) * f, cur[1] + (b[1] - cur[1]) * f, cur[2] + (b[2] - cur[2]) * f)
        remain -= d
        cur = b
        if kinds[i + 1] != "walk":                                  # b was reached by a jump/drop: aim exactly at it
            return cur
        if i + 2 < len(pts) and kinds[i + 2] != "walk":              # b is the take-off point of the next jump/drop
            return cur
        i += 1
    return pts[-1]


def walk_path(gc, plan, *, grid: Optional[NavGrid] = None, tol: float = 0.9, timeout: float = 60.0, sprint: bool = True,
              allow_swim: bool = False, dt: float = 0.02, stuck_secs: float = 1.5, max_unstick: int = 2,
              stats: Optional[dict] = None, monitor: Optional[Callable[[dict, list], object]] = None,
              state_opts: Optional[dict] = None, keep_camera: bool = False) -> dict:
    """Follow plan['points'] with WASD.  Returns {ok, reason, pos, idx, dist_walked, secs, unsticks, jumps, stuck_at}.
    reason: 'arrived' | 'stuck' (unstick attempts used up -> caller re-plans) | 'timeout' | 'dead' | 'other_players' | 'swimming' | ...
    monitor(state, pos) is called every tick (used by walk_to_dynamic): return None to carry on, a plan dict to switch to a new
    path, or a reason string to stop (result ok iff the string starts with 'arrived' / 'ok').  state_opts are passed to state().
    keep_camera=True: the camera is NEVER turned (no look_at): the desired world heading is mapped to W/A/S/D (+ diagonals, alternating combos for
    in-between angles, see keys_for_heading) from the current camera yaw every tick, so the caller can keep aiming; sprint / jumps / sprint-jumps over
    lava work in any direction.  Keys are always released in `finally`."""
    pts = list(plan["points"])
    kinds = list(plan["kinds"])
    st = stats if stats is not None else {}
    st.setdefault("unsticks", 0)
    st.setdefault("jumps", 0)
    t0 = _now()
    end = t0 + timeout
    keys = _Keys(gc)
    walked = 0.0
    seg = 0
    last_pos = None
    anchor = None                        # (t, pos): last place we made >= 0.5 m of progress
    unstick_n = 0
    stuck_rem = 1e9
    jumped_for: set = set()
    pending_jump = None                  # (landing waypoint index, take-off time) of a planned jump in flight
    jump_fail: Dict[int, int] = {}
    last_jump_t = 0.0
    last_stroke_t = 0.0
    gap_last_t = 0.0
    side = 1
    turning_since = None
    final = pts[-1]
    plan_haz = float(plan.get("haz_dmg") or 0.0)          # hazard damage the planner already accepted for this path
    haz_seen = plan_haz                                   # last estimate we accepted
    haz_t = -1e9

    def result(ok, reason, pos, **kw):
        d = {"ok": ok, "reason": reason, "pos": list(pos) if pos else None, "idx": seg, "dist_walked": walked, "secs": _now() - t0,
             "unsticks": st["unsticks"], "jumps": st["jumps"]}
        d.update(kw)
        if not ok:
            log.warning("nav.walk_path: %s at %s (seg %d/%d)", reason, tuple(round(v, 1) for v in pos) if pos else None, seg, len(pts) - 1)
        return d

    pos = None
    sopts = dict(creatures=False, npcs=False, items=False)
    sopts.update(state_opts or {})
    try:
        while _now() < end:
            s = gc.state(**sopts)
            pl = s.get("player")
            if not pl:
                return result(False, "no player", pos)
            if pl.get("dead"):
                return result(False, "dead", pl["pos"])
            if pl.get("block_inputs"):
                return result(False, "inputs blocked", pl["pos"])
            if s.get("other_players_present"):
                return result(False, "other_players", pl["pos"])
            if (s.get("boat") or {}).get("driving_locally"):
                return result(False, "driving", pl["pos"])
            pos = pl["pos"]
            feet = pl.get("feet_pos") or [pos[0], pos[1] - 0.85, pos[2]]
            now = _now()
            if last_pos is not None:
                walked += math.hypot(pos[0] - last_pos[0], pos[2] - last_pos[2])
            last_pos = pos
            if monitor is not None:
                mres = monitor(s, pos)
                if isinstance(mres, dict) and mres.get("points"):
                    pts, kinds = list(mres["points"]), list(mres["kinds"])
                    seg, final = 0, pts[-1]
                    jumped_for.clear()
                elif isinstance(mres, str):
                    return result(mres.startswith(("arrived", "ok")), mres, pos)
            if _hdist(pos, final) <= tol:
                return result(True, "arrived", pos)
            if anchor is None:
                anchor = (now, pos)

            swimming = bool(pl.get("swimming"))
            if swimming and not allow_swim:
                # pushed / fell into deep water: swim to the first waypoint ahead (strokes) rather than give up
                tgt = pts[min(seg + 1, len(pts) - 1)] if seg > 0 else pts[0]
                gc.look_at(yaw=_bearing(pos, tgt), wait=False, tolerance=3.0, timeout=0.5)
                keys.set({"W"})
                if now - last_stroke_t > 0.45:
                    gc.tap("Space", wait=False)
                    last_stroke_t = now
                if now - anchor[0] > 12.0:
                    return result(False, "swimming", pos)
                _sleep(dt)
                continue

            pr = _polyline_project(pts, seg, pos, window=3)
            if pr is None:
                return result(True, "arrived", pos)
            seg, tproj, q, dperp = pr
            if grid is not None and (s.get("poison_pools") or s.get("lava_pools") or s.get("hazards") or grid._haz_entries):
                update_hazards(grid, s)
                if grid._haz_entries:
                    if plan_haz < 0.5 and pl.get("grounded") and in_hazard(grid, pos):
                        return result(False, "in_hazard", pos)          # we did not plan to be here: walk out first (escape_hazard_step)
                    if now - haz_t >= 0.25:
                        haz_t = now
                        est = hazard_dmg_est(grid, pts, state=s, start_seg=seg, start_pt=q, kinds=kinds)["dmg"]
                        if est > haz_seen + HAZ_REPLAN_HP:
                            return result(False, "hazard", pos, haz_dmg=est)      # new / worse hazard on the way: re-plan (the planner prices it)
                        haz_seen = max(haz_seen, est) if est > haz_seen else haz_seen
            # advance past waypoints we are on top of (a jump/drop waypoint only once we have landed on it)
            while seg < len(pts) - 2:
                nk, dwp = kinds[seg + 1], _hdist(pos, pts[seg + 1])
                dyw = abs(feet[1] - pts[seg + 1][1])
                if (nk == "walk" and dwp <= 0.55) or (nk == "gap" and (seg + 1) in jumped_for and dwp <= 1.1 and dyw <= 0.9 and pl.get("grounded")) or (nk == "jump" and (seg + 1) in jumped_for and dwp <= 0.8 and dyw <= 0.7 and pl.get("grounded"))                         or (nk == "drop" and dwp <= 0.7 and dyw <= 0.7):
                    seg += 1
                else:
                    break
            speed = float(math.hypot(*(pl.get("velocity") or [0, 0, 0])[::2]))
            look = 0.9 + 0.25 * min(speed, 7.5)
            carrot = _carrot(pts, kinds, seg, q, look)
            yaw_want = _bearing(pos, carrot)
            cam_yaw = (pl.get("camera") or {}).get("yaw", yaw_want)
            err = abs(_angdiff(yaw_want, cam_yaw))
            if keep_camera:
                err = 0.0                                          # direction is realised by the key combo, not by turning
            else:
                gc.look_at(yaw=yaw_want, wait=False, tolerance=2.0, timeout=0.6)

            # --- jump logic: take-off edges and ground rising in front of us
            nxt_kind = kinds[seg + 1] if seg + 1 < len(kinds) else "walk"
            grounded = bool(pl.get("grounded"))
            want_jump = False
            if pending_jump is not None:
                jw = pts[pending_jump[0]] if pending_jump[0] < len(pts) else None
                if jw is None or (grounded and _hdist(pos, jw) <= 0.9 and abs(feet[1] - jw[1]) <= 0.6):
                    pending_jump = None                              # landed
                elif now - pending_jump[1] > 1.3 and grounded:       # the jump is over and we are not there: it failed
                    idx_, _t = pending_jump
                    pending_jump = None
                    jump_fail[idx_] = jump_fail.get(idx_, 0) + 1
                    log.info("nav.walk_path: jump to waypoint %d failed (%d) at %s", idx_, jump_fail[idx_], tuple(round(v, 1) for v in pos))
                    if jump_fail[idx_] >= 2:
                        return result(False, "jump_failed", pos, edge=(tuple(pts[idx_ - 1]), tuple(pts[idx_])), takeoff=tuple(pts[idx_ - 1]))
                    jumped_for.discard(idx_)                          # try once more from where we stand
            if nxt_kind == "jump" and (seg + 1) not in jumped_for and _hdist(pos, pts[seg]) >= 0 and _hdist(pos, pts[seg + 1]) <= 1.4 and grounded:
                want_jump = True
                jumped_for.add(seg + 1)
                pending_jump = (seg + 1, now)
                anchor = (now, pos)                       # a deliberate jump is not 'stuck'
            gap_dt_t = gap_last_t
            gap_last_t = now
            if nxt_kind == "gap" and (seg + 1) not in jumped_for and grounded:
                # sprint-jump across lava: take off AT the planned take-off point, at sprint speed (else back off for a longer run-up)
                trig = max(0.25, 0.5 * speed * min(0.25, max(0.02, now - gap_dt_t))) if gap_dt_t else 0.6
                if _hdist(pos, pts[seg]) <= trig and err < 20:
                    if speed >= 5.8:
                        want_jump = True
                        jumped_for.add(seg + 1)
                        pending_jump = (seg + 1, now)
                        anchor = (now, pos)
                    elif _hdist(pos, pts[seg]) <= 0.3:
                        keys.set(keys_for_heading(yaw_want + 180.0, cam_yaw) if keep_camera else {"S"})      # too slow at the edge: back off 0.5 s and run at it again
                        _sleep(0.5)
                        keys.set(set())
                        anchor = (_now(), pos)
                        continue
            if not want_jump and grounded and speed < 3.0 and now - last_jump_t > 0.5 and now - anchor[0] > 0.25 and err < 25:
                # slower than we should be: is the ground ahead higher than a step?  (read-only ray 0.8 m in front, from head height)
                rise = _ground_rise_ahead(gc, pos, feet, yaw_want)
                if rise is not None and 0.2 < rise <= 1.2:
                    want_jump = True                       # a real ledge in front of us (read-only ground probe); no blind hops any more
            if want_jump and now - last_jump_t > 0.35:
                gc.tap("Space", wait=False)
                last_jump_t = now
                st["jumps"] += 1

            # --- keys: forward when roughly aligned; sprint on long straights
            # a sprint-jump over lava needs the run-up: keep Shift on from 6 m before the take-off node (the node before the 'gap' edge) to the jump
            gap_soon = (nxt_kind == "gap" and _hdist(pos, pts[seg]) < 7.0) or (nxt_kind == "walk" and seg + 2 < len(kinds) and kinds[seg + 2] == "gap"
                                                                                 and _hdist(pos, pts[seg + 1]) < 6.0)
            if keep_camera:
                run = bool(not swimming and ((sprint and nxt_kind == "walk" and _remaining_straight(pts, kinds, seg, pos) > 6.0 and _hdist(pos, final) > 4.0)
                                             or gap_soon))
                keys.set(keys_for_heading(yaw_want, cam_yaw, run, t=now))
                turning_since = None
            elif err > 50:
                keys.set(set())
                if turning_since is None:
                    turning_since = now
                anchor = (now, pos)                   # turning in place is not "stuck"
            else:
                turning_since = None
                run = bool(sprint and err < 12 and nxt_kind == "walk" and not swimming
                           and _remaining_straight(pts, kinds, seg, pos) > 6.0 and _hdist(pos, final) > 4.0)
                if gap_soon and err < 15:
                    run = True                            # the sprint-jump over lava needs the run-up whatever `sprint` says
                keys.set({"W", "shift"} if run else {"W"})

            # --- stuck detection
            if math.hypot(pos[0] - anchor[1][0], pos[2] - anchor[1][2]) >= 0.5:
                anchor = (now, pos)
            elif now - anchor[0] >= stuck_secs and err <= 50:
                unstick_n += 1
                st["unsticks"] += 1
                if unstick_n > max_unstick:
                    return result(False, "stuck", pos, stuck_at=list(pos), heading=yaw_want)
                log.info("nav.walk_path: stuck at %s (unstick %d)", tuple(round(v, 1) for v in pos), unstick_n)
                stuck_rem = min(stuck_rem, _remaining_len(pts, seg, q))
                _unstick(gc, keys, unstick_n, side, yaw_want)
                side = -side
                anchor = (_now(), pos)
                continue
            if unstick_n and _remaining_len(pts, seg, q) < stuck_rem - 2.0:
                unstick_n = 0                                  # real progress along the path: forget the earlier attempts
            _sleep(dt)
        return result(False, "timeout", pos)
    finally:
        try:
            keys.release()
            gc.call("look_cancel", raise_on_error=False)
        except Exception as e:                                   # never hide a failed release
            log.error("nav.walk_path: key release failed: %s", e)


def _ground_rise_ahead(gc, pos, feet, yaw: float, ahead: float = 0.8) -> Optional[float]:
    """Height of the level-layer ground `ahead` m in front of the player minus the feet height (None if the ray fails)."""
    try:
        r = math.radians(yaw)
        x, z = pos[0] + math.sin(r) * ahead, pos[2] + math.cos(r) * ahead
        res = gc.call("raycast", raise_on_error=False, **{"from": [x, feet[1] + 1.6, z], "dir": [0, -1, 0], "mask": "level", "max": 3.0})
        if res.get("ok") and res.get("hit"):
            return float(res["point"][1]) - float(feet[1])
    except Exception as e:
        log.debug("nav: ground probe failed: %s", e)
    return None


def _path_hits_hazard(grid: NavGrid, pts, seg: int, q, lookahead: float) -> bool:
    """Does the polyline within `lookahead` m ahead of q (on segment seg) cross a forbidden hazard cell?"""
    cur = q
    left = lookahead
    i = seg
    while i < len(pts) - 1 and left > 0:
        b = pts[i + 1]
        d = _hdist(cur, b)
        n = max(1, int(math.ceil(min(d, left) / (grid.cell * 0.5))))
        for k in range(1, n + 1):
            f = k / n * min(d, left) / max(d, 1e-9)
            x, z = cur[0] + (b[0] - cur[0]) * f, cur[2] + (b[2] - cur[2]) * f
            ix, iz = grid.cell_of(x, z)
            if grid.inside(ix, iz) and grid.haz_forbid[iz, ix]:
                return True
        left -= d
        cur = b
        i += 1
    return False


def _remaining_len(pts, seg: int, q) -> float:
    """Horizontal polyline length left from the point q on segment seg."""
    if seg + 1 >= len(pts):
        return 0.0
    tot = _hdist(q, pts[seg + 1])
    for i in range(seg + 1, len(pts) - 1):
        tot += _hdist(pts[i], pts[i + 1])
    return tot


def _remaining_straight(pts, kinds, seg: int, pos) -> float:
    """Horizontal length ahead that is walk-only and roughly straight (heading change < 20 deg)."""
    total = _hdist(pos, pts[seg + 1]) if seg + 1 < len(pts) else 0.0
    h0 = _bearing(pos, pts[seg + 1]) if seg + 1 < len(pts) else 0.0
    for i in range(seg + 1, len(pts) - 1):
        if kinds[i + 1] != "walk":
            break
        if abs(_angdiff(_bearing(pts[i], pts[i + 1]), h0)) > 20.0:
            break
        total += _hdist(pts[i], pts[i + 1])
    return total


def walk_line(gc, a, b, *, tol: float = 0.4, timeout: float = 10.0, max_lat: float = 0.5, k_yaw: float = 45.0, fall_dy: float = 0.9) -> dict:
    """Walk the straight segment a -> b ((x, y, z) world points) with a lateral controller: the camera yaw is steered to bearing(a -> b) -
    k_yaw * (metres right of the line), W is released while more than `max_lat` off the line (a 0.9 m plank leaves no more), no sprint, no jump.
    Release W `coast` m before the end (the player coasts ~0.8 m).  Done when the progress along the line >= length - tol.  Fails (keys released)
    with reason 'fell' when the feet drop > fall_dy below the line, 'timeout', 'dead', 'swimming'.  Returns {ok, reason, pos, along, lat_max, secs}.
    Use it for planks / ledges over lava: nav_go_to to a point 2 m before `a` first (precise), then walk_line."""
    ax, az = a[0], a[2]
    L = math.hypot(b[0] - ax, b[2] - az)
    th = _bearing(a, b)
    ux, uz = math.sin(math.radians(th)), math.cos(math.radians(th))
    nx_, nz_ = uz, -ux                                       # right-hand normal (yaw grows to the right)
    keys = _Keys(gc)
    t0 = _now()
    lat_max = 0.0
    along = 0.0
    pos = None
    feet0 = None
    coast = 0.8

    def res(ok, reason, **kw):
        d = {"ok": ok, "reason": reason, "pos": list(pos) if pos else None, "along": along, "lat_max": lat_max, "secs": _now() - t0}
        d.update(kw)
        if not ok:
            log.warning("nav.walk_line: %s at %s (along %.2f / %.2f, lat_max %.2f)", reason, tuple(round(v, 2) for v in pos) if pos else None, along, L, lat_max)
        return d

    try:
        gc.look_at(yaw=th, wait=True, tolerance=0.6, timeout=1.5)
        while _now() - t0 < timeout:
            pl = (_poll(gc).get("player") or {})
            if not pl:
                return res(False, "no player")
            if pl.get("dead"):
                return res(False, "dead")
            if pl.get("swimming"):
                return res(False, "swimming")
            pos = pl["pos"]
            feet = pl.get("feet_pos") or [pos[0], pos[1] - 0.85, pos[2]]
            along = (pos[0] - ax) * ux + (pos[2] - az) * uz
            lat = (pos[0] - ax) * nx_ + (pos[2] - az) * nz_
            lat_max = max(lat_max, abs(lat))
            if feet0 is None:
                feet0 = feet[1]
            expect_y = feet0 + min(0.0, b[1] - a[1]) * max(0.0, min(1.0, along / max(L, 1e-3)))     # a deliberate descent is allowed for
            if feet[1] < expect_y - fall_dy:
                keys.release()
                return res(False, "fell")
            if along >= L - tol:
                keys.release()
                return res(True, "arrived")
            yaw_cmd = th - max(-35.0, min(35.0, k_yaw * lat))
            gc.look_at(yaw=yaw_cmd, wait=False, tolerance=0.5, timeout=0.3)
            go = abs(lat) <= max_lat and along < L - coast
            keys.set({"W"} if go else set())
            _sleep(0.04)
        return res(False, "timeout")
    finally:
        keys.release()


def _unstick(gc, keys: _Keys, level: int, side: int, yaw: float):
    """Local recovery.  level 1: back off a step and sidestep (a blind hop only moves us into the same obstacle).  level 2: back off, strafe to
    the other side, then forward + hop."""
    try:
        if level <= 1:
            keys.set({"S"})
            _sleep(0.30)
            keys.set({"D" if side > 0 else "A"})
            _sleep(0.40)
            keys.set({"W"})
            _sleep(0.15)
        else:
            keys.set({"S"})
            _sleep(0.40)
            keys.set({"A" if side > 0 else "D"})
            _sleep(0.55)
            keys.set({"W", "A" if side > 0 else "D"})
            gc.tap("Space", wait=False)
            _sleep(0.45)
        keys.set({"W"})
    except Exception as e:
        log.error("nav._unstick: %s", e)
        raise


# --------------------------------------------------------------------------------------------------------------------
# high level
# --------------------------------------------------------------------------------------------------------------------
def nav_go_to(gc, pos, tol: float = 1.5, timeout: float = 60.0, *, grid: Optional[NavGrid] = None, cell: Optional[float] = None,
              max_replans: int = 2, teleport_fallback: bool = True, max_teleports: int = 5, sprint: bool = True,
              allow_swim: bool = False, max_snap: float = 6.0, precise: bool = False, face=None,
              max_hazard_dmg: Optional[float] = None, keep_camera: bool = False) -> dict:
    """Walk to `pos` (x, y, z) on the CURRENT island with A* + closed-loop WASD (keep_camera=True: never turns the camera, WASD combos from its yaw).  Returns
    {ok, reason, teleports, replans, dist_walked, secs, goal_dist, bearing_from_goal, snapped, snap_dist, unsticks, jumps, pos}.

    ok=True only if the end point is within `tol` (horizontal) of `pos`, or - reason 'ok_snapped', snap_dist reported - when `pos`
    itself is not walkable (inside a collider / > tol from any reachable cell) and we stood on the nearest reachable spot (<= max_snap m).
    precise=True (or tol <= 0.5): tol becomes 0.4 m, the last metres are walked slowly (no sprint, short W taps towards the EXACT point),
    and a goal that is not itself standable (snap_dist > 0.5 m) FAILS with reason 'goal_not_walkable' (+ snap_dist, nearest) WITHOUT moving, so
    the caller can pick another stand point instead of silently standing elsewhere.
    face=(x, y, z): after arriving, turn (yaw only) to look at that point.  bearing_from_goal = bearing (deg, Unity yaw) from the goal to
    where we ended up (to see on which side of the goal we stand).  Teleports (on-island only, after `max_replans` failed re-plans and a
    stuck) are counted in `teleports`.  Hazards (poison trail, lava, fire) are priced, not banned: the plan crosses one only when that is much
    cheaper than the detour, and `max_hazard_dmg` (hp; default = current health - 20) refuses a plan whose hazard_dmg_est is higher:
    reason 'hazard_lethal' (+ hazard_dmg, hazard_limit, fatal=True: a refusal, NOT a stuck - callers must not teleport / retry), nothing is walked.
    Every call logs one INFO line (logger bot.nav)."""
    r = _nav_go_to(gc, pos, tol, timeout, grid=grid, cell=cell, max_replans=max_replans, teleport_fallback=teleport_fallback,
                   max_teleports=max_teleports, sprint=sprint, allow_swim=allow_swim, max_snap=max_snap, precise=precise, face=face,
                   max_hazard_dmg=max_hazard_dmg, keep_camera=keep_camera)
    end = r.get("pos")
    log.info("nav_go_to goal=%s end=%s goal_dist=%s ok=%s reason=%s snapped=%s snap=%.2f teleports=%d replans=%d walked=%.1f secs=%.1f%s",
             tuple(round(v, 2) for v in pos), tuple(round(v, 2) for v in end) if end else None,
             None if r.get("goal_dist") is None else round(r["goal_dist"], 2), r["ok"], r["reason"], bool(r.get("snapped")),
             r.get("snap_dist") or 0.0, r.get("teleports", 0), r.get("replans", 0), r.get("dist_walked", 0.0), r.get("secs", 0.0),
             " precise" if precise else "")
    return r


def _final_approach(gc, goal, tol: float, deadline: float):
    """Walk the last metre(s) to the EXACT point with short W taps (no sprint): look at it, tap, let it coast, re-read, repeat.
    One 80 ms tap moves ~0.4 m (acceleration 0.5 m/s per 10 ms step, 0.9 damping per step)."""
    pos = None
    for _ in range(16):
        if _now() >= deadline:
            break
        s = _poll(gc)
        pl = s.get("player")
        if not pl or pl.get("dead") or pl.get("block_inputs") or s.get("other_players_present"):
            break
        pos = pl["pos"]
        d = _hdist(pos, goal)
        if d <= tol:
            break
        gc.look_at(yaw=_bearing(pos, goal), wait=True, tolerance=2.0, timeout=0.7)
        ms = int(min(450.0, 80.0 + 160.0 * max(0.0, d - 0.4)))
        gc.tap("W", ms=ms, wait=True)
        _sleep(0.15)
    s = _poll(gc)
    return (s.get("player") or {}).get("pos") or pos


def _nav_go_to(gc, pos, tol, timeout, *, grid, cell, max_replans, teleport_fallback, max_teleports, sprint, allow_swim, max_snap, precise, face,
               max_hazard_dmg=None, keep_camera=False) -> dict:
    precise = bool(precise or tol <= 0.5)
    if precise:
        tol = min(tol, 0.4)
    t0 = _now()
    s = _poll(gc)
    pl = s.get("player")
    out = {"teleports": 0, "replans": 0, "dist_walked": 0.0, "unsticks": 0, "jumps": 0, "snapped": False, "snap_dist": 0.0}

    def done(ok, reason, **kw):
        lp = (_poll(gc).get("player") or {}) if ok is not None else {}
        cur = lp.get("pos") or (pl or {}).get("pos")
        d = dict(out)
        d.update(ok=ok, reason=reason, secs=_now() - t0, pos=cur,
                 goal_dist=_hdist(cur, pos) if cur else None,
                 bearing_from_goal=(_bearing(pos, cur) if cur and _hdist(cur, pos) > 0.05 else None))
        d.update(kw)
        if ok and face is not None and cur:
            try:
                gc.look_at(yaw=_bearing(cur, face), wait=True, tolerance=2.0, timeout=1.0)
            except Exception as e:                                  # facing is a nicety: report, do not fail the walk
                log.warning("nav_go_to: look_at face failed: %s", e)
        if not ok:
            log.warning("nav_go_to %s failed: %s %s", tuple(round(v, 1) for v in pos), reason, {k: d[k] for k in ("teleports", "replans", "goal_dist")})
        return d

    if not pl:
        return done(False, "no player")
    if pl.get("dead"):
        return done(False, "player dead")
    if s.get("other_players_present"):
        return done(False, "other players present")
    if (s.get("island") or {}).get("is_loading"):
        return done(False, "island loading")
    if (s.get("boat") or {}).get("driving_locally"):
        return done(False, "driving the boat")
    if _hdist(pl["pos"], pos) <= tol:
        return done(True, "already there")
    try:
        g = grid or get_grid(gc, cell=cell)
    except Exception as e:
        return done(False, "no grid: %s" % e)

    deadline = t0 + timeout
    fails = 0                                  # failed walks since the last teleport / progress
    stuck_marks: List[Tuple[float, float]] = []
    while _now() < deadline:
        s = _poll(gc)
        pl = s.get("player") or {}
        cur = pl.get("pos")
        if not cur:
            return done(False, "player lost")
        if s.get("poison_pools") or s.get("lava_pools") or s.get("hazards") or g._haz_entries:
            update_hazards(g, s)
        plan = find_path(g, pl.get("feet_pos") or cur, pos, max_snap=max_snap)
        if not plan["ok"]:
            return done(False, "no path: %s" % plan["reason"])
        if g._haz_dmg_d:                                       # price the plan: refuse a path that would (nearly) kill us
            hp_now = float(((pl.get("vitals") or {}).get("health")) or 100.0)
            est = hazard_dmg_est(g, plan, state=s, hp=hp_now)
            plan["haz_dmg"] = est["dmg"]
            out["hazard_dmg"] = est["dmg"]
            limit = max_hazard_dmg if max_hazard_dmg is not None else max(0.0, hp_now - 20.0)
            if est["dmg"] > limit:
                return done(False, "hazard_lethal", hazard_dmg=est["dmg"], hazard_limit=limit, fatal=True)
        snapped = plan["snap_dist"] > max(tol, 0.35)
        out["snapped"] = snapped
        out["snap_dist"] = plan["snap_dist"]
        out["path_len"] = plan["length"]
        out["waypoints"] = plan["n_points"]
        if precise and plan["snap_dist"] > 0.5:
            return done(False, "goal_not_walkable", nearest=plan["snapped_goal"])
        stats = {"unsticks": out["unsticks"], "jumps": out["jumps"]}
        end_tol = 0.8 if (snapped or precise) else max(0.6, min(tol, 1.2))
        r = walk_path(gc, plan, grid=g, tol=end_tol, timeout=max(1.0, deadline - _now()), sprint=sprint and not precise,
                      allow_swim=allow_swim, stats=stats, keep_camera=keep_camera)
        out["dist_walked"] += r.get("dist_walked", 0.0)
        out["unsticks"], out["jumps"] = stats["unsticks"], stats["jumps"]
        if r["ok"]:
            end = r["pos"]
            d = _hdist(end, pos)
            if snapped:
                return done(True, "ok_snapped", goal_dist=d)
            if d > tol:                                           # last metre(s): slow taps towards the exact point
                end = _final_approach(gc, pos, tol, min(deadline, _now() + 6.0)) or end
                d = _hdist(end, pos)
            if d <= tol:
                return done(True, "ok")
            return done(False, "short of goal")
        if r["reason"] in ("dead", "other_players", "driving", "no player", "inputs blocked"):
            return done(False, r["reason"])
        if r["reason"] == "timeout":
            return done(False, "timeout")
        if r["reason"] == "jump_failed":
            to = r.get("takeoff") or r.get("pos")
            nb = g.ban_jump_edges(to[0], to[2]) if to else 0
            out["jump_bans"] = out.get("jump_bans", 0) + 1
            log.warning("nav_go_to: a jump failed twice at %s -> %d jump edges banned, re-planning", tuple(round(v, 1) for v in to) if to else None, nb)
            if out["jump_bans"] > 6 or nb == 0:
                return done(False, "jump_failed")
            continue
        if r["reason"] in ("hazard", "in_hazard"):
            out["hazard_replans"] = out.get("hazard_replans", 0) + 1
            if r["reason"] == "in_hazard":                       # standing in poison / lava: walk out first (cheapest way), then re-plan
                t_esc = _now() + 3.0
                try:
                    while _now() < t_esc:
                        e = escape_hazard_step(gc, g, _poll(gc))
                        if not e["active"]:
                            break
                        _sleep(0.05)
                finally:
                    kite_stop(gc)
            if out["hazard_replans"] > 40:
                return done(False, "hazards keep blocking the way")
            continue
        # stuck / swimming: learn the obstacle, re-plan, and as a LAST resort teleport along the plan
        sa = r.get("stuck_at") or r.get("pos")
        if sa:
            h = r.get("heading")
            near_prev = [b for b in stuck_marks if math.hypot(b[0] - sa[0], b[1] - sa[2]) < 4.0]
            half = 1.5 * (2.3 ** len(near_prev))              # same place stuck again: the unseen obstacle is wider than we thought
            stuck_marks.append((sa[0], sa[2]))
            if h is not None:
                fx, fz = math.sin(math.radians(h)), math.cos(math.radians(h))
                g.add_blocked_bar(sa[0] + fx * 0.7, sa[2] + fz * 0.7, h, half_len=half)
            else:
                g.add_blocked_disc(sa[0], sa[2], r=0.9)
        fails += 1
        if fails <= max_replans:
            out["replans"] += 1
            log.info("nav_go_to: re-plan %d/%d after %s", fails, max_replans, r["reason"])
            continue
        if not teleport_fallback or out["teleports"] >= max_teleports:
            return done(False, "stuck (%s)" % r["reason"])
        tp = _teleport_ahead(gc, plan, r, g)
        if tp is None:
            return done(False, "stuck, no teleport target")
        out["teleports"] += 1
        fails = 0
        g.clear_learned()
        log.warning("nav_go_to: LAST RESORT teleport #%d to %s", out["teleports"], tuple(round(v, 1) for v in tp))
        try:
            gc.teleport(tp)
        except Exception as e:
            return done(False, "teleport refused: %s" % e)
        _wait_landed(gc, tp)
    return done(False, "timeout")


def walk_to_dynamic(gc, target_fn, *, tol: float = 1.5, timeout: float = 30.0, grid: Optional[NavGrid] = None, cell: Optional[float] = None,
                    sprint: bool = True, replan_dist: float = 3.0, replan_secs: float = 0.75, max_snap: float = 6.0,
                    max_replans: int = 3, state_opts: Optional[dict] = None, stop_fn: Optional[Callable[[dict], bool]] = None) -> dict:
    """Chase a MOVING point (dead fish, a creature to kite, a marker) without re-planning every tick.

    target_fn(state) -> (x, y, z) or None (None = target gone -> stops with reason 'target_lost').  It is called with the state
    snapshot of every control tick (pass state_opts={'creatures': True, 'radius': 60} when the target comes from state['creatures']).
    The current path is followed closed-loop (same controller as walk_path: carrot steering, sprint, jumps, unstick) and only
    re-planned when the target moved more than `replan_dist` m from where the plan ends, or (after `replan_secs`) more than 1 m,
    or when we get stuck (learned obstacle, up to `max_replans`).  NEVER teleports (fights / kiting: the caller decides).
    stop_fn(state) -> True ends the chase early (reason 'stopped', ok=False).
    Returns {ok, reason, dist_walked, secs, replans, plans, pos, target, goal_dist}; ok iff within `tol` m (horizontal) of the target
    ('arrived'), or at the nearest reachable spot when the target itself is off-grid / unreachable ('arrived_snapped')."""
    tf = target_fn if callable(target_fn) else (lambda s, _t=tuple(target_fn): _t)
    t0 = _now()
    out = {"replans": 0, "dist_walked": 0.0, "plans": 0, "unsticks": 0, "jumps": 0}
    sopts = dict(creatures=False, npcs=False, items=False)
    sopts.update(state_opts or {})

    def done(ok, reason, **kw):
        s = gc.state(**sopts)
        lp = s.get("player") or {}
        tgt = None
        try:
            tgt = tf(s)
        except Exception as e:                                 # target lookup is only for the report
            log.debug("walk_to_dynamic: target_fn failed in report: %s", e)
        d = dict(out)
        d.update(ok=ok, reason=reason, secs=_now() - t0, pos=lp.get("pos"), target=tgt,
                 goal_dist=_hdist(lp["pos"], tgt) if (lp.get("pos") and tgt) else None)
        d.update(kw)
        return d

    s = gc.state(**sopts)
    pl = s.get("player")
    if not pl:
        return done(False, "no player")
    if pl.get("dead"):
        return done(False, "player dead")
    if s.get("other_players_present"):
        return done(False, "other players present")
    try:
        g = grid or get_grid(gc, cell=cell)
    except Exception as e:
        return done(False, "no grid: %s" % e)
    deadline = t0 + timeout
    state = {"goal": None, "snapped": False, "snap": 0.0, "t": -1e9, "plan": None}
    stuck_marks: List[Tuple[float, float]] = []

    def plan_for(s, target):
        p = s["player"]
        pl_ = find_path(g, p.get("feet_pos") or p["pos"], target, max_snap=max_snap)
        if pl_["ok"]:
            state.update(goal=(target[0], target[2]), snapped=pl_["snap_dist"] > max(tol, 0.8), snap=pl_["snap_dist"], t=_now(), plan=pl_)
        return pl_

    def monitor(s, pos):
        tgt = tf(s)
        if tgt is None:
            return "target_lost"
        if _hdist(pos, tgt) <= tol:
            return "arrived"
        if stop_fn is not None and stop_fn(s):
            return "stopped"
        gl = state["goal"]
        moved = _hdist(tgt, (gl[0], 0, gl[1])) if gl else 1e9
        if moved > replan_dist or (moved > 1.0 and _now() - state["t"] > replan_secs):
            p2 = plan_for(s, tgt)
            out["plans"] += 1
            if p2["ok"]:
                return p2
        if state["snapped"] and state["plan"] and _hdist(pos, state["plan"]["points"][-1]) <= 0.8:
            return "arrived_snapped"             # target unreachable: we are as close as the walkable ground allows
        return None

    while _now() < deadline:
        s = gc.state(**sopts)
        tgt = tf(s)
        if tgt is None:
            return done(False, "target_lost")
        if (s.get("player") or {}).get("dead"):
            return done(False, "dead")
        if _hdist(s["player"]["pos"], tgt) <= tol:
            return done(True, "arrived")
        plan = plan_for(s, tgt)
        out["plans"] += 1
        if not plan["ok"]:
            return done(False, "no path: %s" % plan["reason"])
        stats = {"unsticks": out["unsticks"], "jumps": out["jumps"]}
        r = walk_path(gc, plan, grid=g, tol=0.0, timeout=max(0.5, deadline - _now()), sprint=sprint, stats=stats, monitor=monitor,
                      state_opts=sopts)
        out["dist_walked"] += r.get("dist_walked", 0.0)
        out["unsticks"], out["jumps"] = stats["unsticks"], stats["jumps"]
        if r["reason"].startswith("arrived"):
            return done(True, r["reason"], snapped=state["snapped"], snap_dist=state["snap"])
        if r["reason"] == "stuck":
            sa = r.get("stuck_at") or r.get("pos")
            out["replans"] += 1
            if out["replans"] > max_replans:
                return done(False, "stuck")
            near_prev = [b for b in stuck_marks if sa and math.hypot(b[0] - sa[0], b[1] - sa[2]) < 4.0]
            stuck_marks.append((sa[0], sa[2]))
            h = r.get("heading")
            if h is not None:
                fx, fz = math.sin(math.radians(h)), math.cos(math.radians(h))
                g.add_blocked_bar(sa[0] + fx * 0.7, sa[2] + fz * 0.7, h, half_len=1.5 * (2.3 ** len(near_prev)))
            continue
        return done(False, r["reason"])
    return done(False, "timeout")




def hazard_near(grid: Optional[NavGrid], x: float, z: float, r: float = 2.0) -> bool:
    """True when a lava / fire / poison cell (static `hz` or a live dynamic hazard) lies within `r` m of (x, z).  Landing spots of teleports and
    rescues must pass `not hazard_near(...)`: the Island 5 death  was a teleport onto a cell next to a lava river."""
    if grid is None:
        return False
    ix, iz = grid.cell_of(x, z)
    k = int(math.ceil(r / grid.cell))
    z0, z1, x0, x1 = max(0, iz - k), min(grid.nz, iz + k + 1), max(0, ix - k), min(grid.nx, ix + k + 1)
    if z0 >= z1 or x0 >= x1:
        return False
    win = grid.hz[z0:z1, x0:x1] | (grid.haz_rate[z0:z1, x0:x1] > 0)
    if not win.any():
        return False
    iy, ixx = np.nonzero(win)
    d = np.hypot((ixx + x0 - ix) * grid.cell, (iy + z0 - iz) * grid.cell)
    return bool((d <= r).any())


def _is_dry(grid: Optional[NavGrid], x: float, z: float) -> bool:
    if grid is None:
        return True
    ix, iz = grid.cell_of(x, z)
    return bool(grid.inside(ix, iz) and grid.ok[iz, ix] and not grid.blocked[iz, ix] and not grid.hz[iz, ix] and grid.H[iz, ix] > grid.water_y + DRY_MARGIN
                and not hazard_near(grid, x, z, 2.0))


def _teleport_ahead(gc, plan, r, grid: Optional[NavGrid] = None) -> Optional[Tuple[float, float, float]]:
    """Last-resort teleport target: a plan waypoint a few metres beyond the current progress that is standable DRY ground (height >
    water + 0.3 m; never shallows or water), slightly above the ground.  None when the plan has no dry waypoint ahead (the caller then
    fails instead of teleporting)."""
    pts = plan["points"]
    pos = r.get("pos") or pts[0]
    seg = int(r.get("idx", 0))
    ahead = [pts[i] for i in range(seg + 1, len(pts))]
    for q in ahead:                                           # first dry waypoint >= 3 m away
        if _hdist(q, pos) >= 3.0 and _is_dry(grid, q[0], q[2]):
            return (q[0], q[1] + 1.2, q[2])
    for q in ahead:                                           # any dry waypoint ahead
        if _is_dry(grid, q[0], q[2]):
            return (q[0], q[1] + 1.2, q[2])
    if grid is not None:                                      # nearest dry cell to the stuck point on the same side
        d = nearest_dry(grid, pos, max_dist=15.0, reach_from=pos)
        if d["ok"]:
            q = d["pos"]
            return (q[0], q[1] + 1.2, q[2])
    return None


def _wait_landed(gc, target, timeout: float = 4.0):
    end = _now() + timeout
    while _now() < end:
        _sleep(0.1)
        pl = _poll(gc).get("player") or {}
        if pl.get("pos") and _hdist(pl["pos"], target) < 1.5 and (pl.get("grounded") or pl.get("swimming")):
            return True
    return False


# --------------------------------------------------------------------------------------------------------------------
# combat movement: arenas, kiting, dodging (all on the nav grid; keys are relative to the CURRENT camera yaw, the camera is never turned)
# --------------------------------------------------------------------------------------------------------------------
def distance_to(mask: np.ndarray, cell: float, max_m: float = 30.0) -> np.ndarray:
    """Approximate Euclidean distance (m) from every cell to the nearest True cell of `mask` (8-neighbour chamfer, vectorised).
    The grid border counts as an obstacle.  Capped at max_m."""
    big = np.float32(1e9)
    m = np.pad(mask, 1, constant_values=True)
    d = np.where(m, np.float32(0.0), big).astype(np.float32)
    w1, w2 = np.float32(cell), np.float32(cell * 1.41421356)
    for _ in range(int(max_m / cell) + 2):
        nd = d.copy()
        for dx, dz, w in ((1, 0, w1), (-1, 0, w1), (0, 1, w1), (0, -1, w1), (1, 1, w2), (1, -1, w2), (-1, 1, w2), (-1, -1, w2)):
            sh = np.full(d.shape, big, dtype=np.float32)
            zs, zd = _slices(d.shape[0], dz)
            xs, xd = _slices(d.shape[1], dx)
            sh[zs, xs] = d[zd, xd]
            np.minimum(nd, sh + w, out=nd)
        if np.array_equal(nd, d):
            break
        d = nd
    return np.minimum(d[1:-1, 1:-1], np.float32(max_m))


LEDGE_FIGHT_H = 0.5              # a jump / drop edge counts as an obstacle for fight clearance only from this height (m)


def ledge_steps(grid: NavGrid) -> np.ndarray:
    """Per cell: the largest |step| (m, height difference minus the smooth slope rise) over its jump / drop edges (0 = no ledge)."""
    cached = getattr(grid, "_ledge_cache", None)
    if cached is not None:
        return cached
    nz, nx = grid.H.shape
    Hn = np.where(np.isnan(grid.H), 0.0, grid.H)
    out = np.zeros((nz, nx), dtype=np.float32)
    c = grid.cell
    for k, (dx, dz) in enumerate(DIRS):
        za, zb = _slices(nz, dz)
        xa, xb = _slices(nx, dx)
        e = grid.E[k][za, xa]
        m = (e == JUMP) | (e == DROP)
        if not m.any():
            continue
        dy = Hn[zb, xb] - Hn[za, xa]
        exp = 0.5 * ((grid.GX[za, xa] + grid.GX[zb, xb]) * dx * c + (grid.GZ[za, xa] + grid.GZ[zb, xb]) * dz * c)
        st = np.where(m, np.abs(dy - exp), 0.0).astype(np.float32)
        sub = out[za, xa]
        np.maximum(sub, st, out=sub)
        # the cell on the other side of the edge is just as much "next to a ledge"
        sub2 = out[zb, xb]
        np.maximum(sub2, st, out=sub2)
    grid._ledge_cache = out
    return out


# Named forbidden polygons (world x, z) per island: places a fight must never be steered into.  Island 5: the shoreline strip east / north-east of the base arena where
# the Mutated Whale herds the player into the sea and kills it (marked by hand on the nav map); ~490 m2 of beach + islets, a dead end, flee directions
# there end in water.  Exposed as nav.NO_KITE_ZONES / grid.no_kite (bool mask) / in_no_kite_zone(); clearance_map, find_arena(s) and kite_step avoid it.
NO_KITE_ZONES: Dict[int, List[List[Tuple[float, float]]]] = {
    # Re-drawn by hand (east reef / shore): the SW corner now stops at x -1455 so the north plain stays usable.
    5: [[(-1457.0, 304.0), (-1466.0, 302.0), (-1468.0, 290.0), (-1465.0, 280.0), (-1460.0, 270.0), (-1455.0, 262.0), (-1447.0, 255.0),
         (-1437.0, 260.0), (-1432.0, 280.0), (-1440.0, 300.0)],
        # the north lava-river mouth / shallows: 2nd Bowhead stuck at (-1467, -1, 283) Mutated fight burned to death at (-1459.7, -2, 281)
        [(-1474.0, 279.5), (-1458.0, 279.5), (-1458.0, 292.0), (-1474.0, 292.0)]],
    # Island 3 (grid.island 3): the reef tip north of the Pufferfish arena - : the grid calls it flat sand,
    # the 4th Pufferfish attempt got stuck in the rocks at (125.3, -932.3) and died there (the upgraded SMG sank with the body).
    3: [[(116.0, -926.0), (142.0, -926.0), (142.0, -936.5), (116.0, -936.5)]],
}
NO_KITE_ACTIVE = False           # opt-in (set nav.NO_KITE_ACTIVE = True): off by default so fights tuned on the old behaviour do not change
NO_KITE_PENALTY = 400.0          # was 8: the band term (-3 x shortfall^2, ~200 with a whale on top of us) out-voted it -> the Mutated Whale fight walked into the N lava-river mouth and burned
_NO_KITE_OLD = 8.0            # kite_step score subtracted for a candidate position inside a zone (survival headings stay possible when boxed)


def _point_in_poly(x: float, z: float, poly) -> bool:
    inside = False
    n = len(poly)
    for i in range(n):
        x1, z1 = poly[i]
        x2, z2 = poly[(i + 1) % n]
        if (z1 > z) != (z2 > z) and x < (x2 - x1) * (z - z1) / (z2 - z1) + x1:
            inside = not inside
    return inside


def no_kite_mask(grid: NavGrid) -> np.ndarray:
    """Boolean mask of the grid cells inside the island's NO_KITE_ZONES polygons (cached on the grid)."""
    cached = getattr(grid, "_no_kite", None)
    if cached is not None and cached[0] == NO_KITE_ACTIVE:
        return cached[1]
    m = np.zeros(grid.H.shape, dtype=bool)
    polys = NO_KITE_ZONES.get(grid.island or -1, []) if NO_KITE_ACTIVE else []
    if polys:
        X = grid.x0 + np.arange(grid.nx) * grid.cell
        Z = grid.z0 + np.arange(grid.nz) * grid.cell
        for poly in polys:
            xs, zs = [q[0] for q in poly], [q[1] for q in poly]
            ia = max(0, int(np.searchsorted(X, min(xs)) - 1)); ib = min(grid.nx, int(np.searchsorted(X, max(xs)) + 1))
            ja = max(0, int(np.searchsorted(Z, min(zs)) - 1)); jb = min(grid.nz, int(np.searchsorted(Z, max(zs)) + 1))
            for j in range(ja, jb):
                for i in range(ia, ib):
                    if _point_in_poly(float(X[i]), float(Z[j]), poly):
                        m[j, i] = True
    grid._no_kite = (NO_KITE_ACTIVE, m)
    return m


def in_no_kite_zone(grid: NavGrid, x: float, z: float) -> bool:
    ix, iz = grid.cell_of(x, z)
    return bool(grid.inside(ix, iz) and no_kite_mask(grid)[iz, ix])


def clearance_map(grid: NavGrid) -> np.ndarray:
    """Metres from each cell to the nearest 'fighting obstacle': steep / blocked ground (trees, rocks, walls), hazards (lava), deep
    water / void, ledge lips (jump or drop edges) and learned obstacles.  Shallow water is NOT an obstacle (it is penalised when scoring)."""
    cached = getattr(grid, "_clear_cache", None)
    if cached is not None and cached[0] == (grid._learned_ver, NO_KITE_ACTIVE):
        return cached[1]
    p = grid.params
    deep = np.isnan(grid.H) | (np.nan_to_num(grid.H, nan=-1e9) <= grid.water_y - p.swim_depth)
    labels, sizes = grid.components()
    size_arr = np.zeros(max(sizes) + 1 if sizes else 1, dtype=np.int32)
    for lab, n in sizes.items():
        size_arr[lab] = n
    pocket = size_arr[labels] < POCKET_CELLS                 # tree / rock / roof tops: 'ok' cells nobody can walk to (and unwalkable cells)
    solid = pocket & ~deep
    ledge = grid.ok & (ledge_steps(grid) >= LEDGE_FIGHT_H)   # curbs below LEDGE_FIGHT_H are hopped / stepped over in a fight, not walls
    bad = deep | solid | ledge | grid.hz | grid.learned | no_kite_mask(grid)
    d = distance_to(bad, grid.cell)
    grid._clear_cache = ((grid._learned_ver, NO_KITE_ACTIVE), d)
    return d


def _march(grid: NavGrid, D: np.ndarray, x: float, z: float, heading: float, max_m: float, min_clear: float = 0.9) -> float:
    """Length (m) of the straight run from (x, z) along `heading` over free cells (clearance >= min_clear, walk edges only)."""
    r = math.radians(heading)
    dx, dz = math.sin(r), math.cos(r)
    step = grid.cell * 0.5
    n = int(max_m / step)
    prev = None
    for i in range(1, n + 1):
        ix, iz = grid.cell_of(x + dx * step * i, z + dz * step * i)
        if not grid.inside(ix, iz) or not grid.ok[iz, ix] or grid.blocked[iz, ix] or D[iz, ix] < min_clear:
            return step * (i - 1)
        if prev is not None and (ix, iz) != prev:
            k = DIR_INDEX.get((ix - prev[0], iz - prev[1]))
            if k is None or grid.E[k, prev[1], prev[0]] != WALK:
                return step * (i - 1)
        prev = (ix, iz)
    return step * n


def _deep_water(grid: NavGrid) -> np.ndarray:
    return np.isnan(grid.H) | (np.nan_to_num(grid.H, nan=-1e9) <= grid.water_y - grid.params.swim_depth)


def _arena_candidates(grid: NavGrid, near, max_dist: float):
    D = clearance_map(grid)
    nx, nz = (near[0], near[2]) if len(near) >= 3 else (near[0], near[1])
    s = nearest_cell(grid, nx, nz, max_dist=12.0, y=(near[1] if len(near) >= 3 else None))
    if s is None:
        return None
    reach = reachable_mask(grid, (s[0], s[1])) & grid.ok & ~grid.learned          # DIRECTED reachability: a roof you could only drop from is not part of the arena
    iz, ix = np.nonzero(reach)
    X = grid.x0 + ix * grid.cell
    Z = grid.z0 + iz * grid.cell
    dist = np.hypot(X - nx, Z - nz)
    inr = dist <= max_dist
    if not inr.any():
        return None
    return D, iz[inr], ix[inr], X[inr], Z[inr], dist[inr]


def _score_arena_cell(grid: NavGrid, D, deep, j, X, Z, base, want_water: bool):
    x, z = float(X[j]), float(Z[j])
    heads = [i * 22.5 for i in range(16)]
    runs = [(h, _march(grid, D, x, z, h, 12.0)) for h in heads]
    esc = [(h, r) for h, r in runs if r >= 6.0]
    wdirs = []
    if want_water:
        for h in heads:
            r_ = math.radians(h)
            for m in np.arange(4.0, 26.0, 1.0):
                cx, cz = grid.cell_of(x + math.sin(r_) * m, z + math.cos(r_) * m)
                if grid.inside(cx, cz) and deep[cz, cx]:
                    wdirs.append((h, float(m)))
                    break
    score = float(base[j]) + 0.3 * len(esc) + (2.0 if (want_water and any(6.0 <= m <= 25.0 for _, m in wdirs)) else 0.0)
    return score, esc, wdirs


def find_arenas(grid: NavGrid, near, radius_min: float = 6.0, max_dist: float = 40.0, *, want_water: bool = False, r_cap: float = 12.0,
                candidates: int = 60, n: int = 3, min_sep: float = 6.0) -> List[dict]:
    """Up to `n` distinct fighting spots (best first, centres >= `min_sep` m apart) reachable BY WALKING from `near` (x, y, z), each as
    find_arena's dict (without ok/reason).  See find_arena for the scoring.  [] when nothing is reachable."""
    cand = _arena_candidates(grid, near, max_dist)
    if cand is None:
        return []
    D, iz, ix, X, Z, dist = cand
    dd = D[iz, ix]
    slope = np.hypot(grid.GX[iz, ix], grid.GZ[iz, ix])
    wet = grid.wade[iz, ix]
    base = np.minimum(dd, r_cap) - 1.5 * slope - 0.04 * dist - np.where(wet, 1.5, 0.0)
    deep = _deep_water(grid)
    alive = np.ones(len(iz), dtype=bool)
    out: List[dict] = []
    for _ in range(n):
        order = [j for j in np.argsort(-np.where(alive, base, -1e9))[:candidates] if alive[j]]
        if not order:
            break
        best = None
        for j in order:
            sc, esc, wdirs = _score_arena_cell(grid, D, deep, j, X, Z, base, want_water)
            if best is None or sc > best[0]:
                best = (sc, j, esc, wdirs)
        score, j, esc, wdirs = best
        ixb, izb = int(ix[j]), int(iz[j])
        cx, cz = grid.xz_of(ixb, izb)
        radius = float(dd[j])
        cast_yaw = min(wdirs, key=lambda t: abs(t[1] - 12.0))[0] if wdirs else None
        out.append(dict(center=(cx, float(grid.H[izb, ixb]), cz), radius=radius, r_eff=min(radius, r_cap), escapes=esc, water_dirs=wdirs,
                        cast_yaw=cast_yaw, score=score, dist_from_near=float(dist[j])))
        alive &= np.hypot(X - cx, Z - cz) >= min_sep
    return out


def find_arena(grid: NavGrid, near, radius_min: float = 6.0, max_dist: float = 40.0, *, want_water: bool = False, r_cap: float = 12.0,
               candidates: int = 60) -> dict:
    """The best open fighting spot within `max_dist` m of `near` (x, y, z): a walkable cell reachable BY WALKING from `near` (directed
    reachability: roofs / rock tops you could only drop from are excluded) with the largest obstacle-free disc around it (trees / rocks /
    cliff lips >= 0.5 m / lava / deep water excluded; small curbs are not obstacles), flat, dry rather than wading, with long straight
    escape runs in many directions.  want_water=True (boss HOOK spot) prefers a spot with deep water 6-25 m away in some direction and
    reports `cast_yaw` towards it.
    Returns {ok, reason, center (x, y, z), radius (clear metres around the centre), r_eff (usable arena radius, capped at r_cap),
    escapes [(heading, run_m)], water_dirs [(heading, dist_m)], cast_yaw, score, dist_from_near}.  ok=False (reason says why) when no
    cell has `radius_min` of clearance - `center`/`radius` then describe the best that exists."""
    nx, nz = (near[0], near[2]) if len(near) >= 3 else (near[0], near[1])
    if nearest_cell(grid, nx, nz, max_dist=12.0) is None:
        return _fail("no walkable cell near %s" % ((nx, nz),))
    arenas = find_arenas(grid, near, radius_min, max_dist, want_water=want_water, r_cap=r_cap, candidates=candidates, n=1)
    if not arenas:
        return _fail("nothing reachable within %.0f m" % max_dist)
    out = arenas[0]
    if out["radius"] < radius_min:
        return _fail("best arena has only %.1f m of clearance (< %.1f)" % (out["radius"], radius_min), **out)
    return _ok(**out)


# Island 4 fight arenas near the AlbatrossSpawner box (-818.8, 2.9, -607.9): computed by find_arenas on the nav-4 grid (directed
# reachability from the dock, curbs < 0.5 m are not obstacles) and checked live.  The grass patch is the only open ground of the
# island (the rest is rock hill, casino, shop, beach shallows), so the three discs OVERLAP (centres 3-4 m apart): A is the best, B / C
# are fall-backs a boss can push the fight into.  radius = clear metres (no ledge >= 0.5 m / rock / deep water / lava) around centre.
ISLAND4_ALBATROSS_BOX = (-818.8, 2.9, -607.9)
ISLAND4_ARENAS = (
    {"name": "A", "center": (-817.5, 2.3, -607.5), "radius": 8.2},
    {"name": "B", "center": (-821.0, 1.9, -610.5), "radius": 6.5},
    {"name": "C", "center": (-817.5, 2.0, -603.5), "radius": 6.0},
)


def island4_arenas() -> List[dict]:
    """The curated Island 4 arenas (copies of ISLAND4_ARENAS dicts, best first) for the Albatross fight; use find_arena() on a live
    grid for any other island / boss."""
    return [dict(a) for a in ISLAND4_ARENAS]


def arena_contains(arena: dict, x: float, z: float, margin: float = 0.0) -> bool:
    c = arena["center"]
    return math.hypot(x - c[0], z - c[2]) <= arena["r_eff"] - margin


# --------------------------------------------------------------------------------------------------------------------
# dynamic hazards: poison trails (Pufferfish), lava / fire pools (whale), explosion zones ...  Short-lived forbidden / cost masks on the grid.
# --------------------------------------------------------------------------------------------------------------------
HAZ_PLAYER_R = 0.4               # player capsule radius added to every hazard radius
# Damage model (PlayerVitals.cs, solo): touching a hazard SETS the status to 100 (it does not stack); then every tick interval the status
# drops and one damage packet lands:  poison 5 hp / 100 ticks (2 s), -20 per interval -> 2.5 hp/s for 10 s after the LAST contact;
# fire (lava, lava pools) 10 hp / 50 ticks (1 s), -25 per interval -> 10 hp/s for 4 s after the last contact.  (50 Hz ticks.)
# kind -> (hp per second while the status runs, seconds the status keeps running after the last contact)
HAZ_KINDS = {"poison": (2.5, 10.0), "lava": (10.0, 4.0), "fire": (10.0, 4.0)}
HAZ_DEFAULT = (5.0, 5.0)         # unknown hazard kinds (state.hazards, add_hazard)
HAZ_KIND_CODE = {"poison": 1, "lava": 2, "fire": 2}
HAZ_M_PER_HP = 8.0               # planner exchange rate: one hp of expected hazard damage costs this many metres of detour
HAZ_SPEED = 6.0                  # m/s used to turn path length into time (walk 5, sprint 7.5)
HAZ_KITE_W = 1.0                 # kite_step / dodge_line score points per hp of expected hazard damage
HAZ_REPLAN_HP = 5.0              # walk_path re-plans when the expected hazard damage of the rest of the path grows by more than this
HAZ_MARGIN = 0.3                 # extra safety margin
HAZ_NEAR = 1.2                   # cells within this distance beyond the forbidden zone cost extra (stay clear of the edge)


def _kind_params(kind: str) -> Tuple[float, float]:
    """(hp/s, tail seconds) of a hazard kind ('manual:poison' -> poison)."""
    return HAZ_KINDS.get(str(kind).split(":")[-1], HAZ_DEFAULT)


class _HazEntry:
    __slots__ = ("x", "z", "r", "expires", "kind", "rate", "tail_s")

    def __init__(self, x, z, r, expires, kind, rate=None, tail_s=None):
        self.x, self.z, self.r, self.expires, self.kind = x, z, r, expires, kind
        kr, kt = _kind_params(kind)
        self.rate = kr if rate is None else float(rate)
        self.tail_s = kt if tail_s is None else float(tail_s)


def add_hazard(grid: NavGrid, x: float, z: float, radius: float, ttl: float, kind: str = "manual", rate: Optional[float] = None,
               tail_s: Optional[float] = None) -> None:
    """Add one circular hazard (radius = damage radius) that lives `ttl` s from now.  kind 'poison' / 'lava' / 'fire' (or 'manual:poison')
    take their damage model from HAZ_KINDS; any other kind uses `rate` hp/s (default HAZ_DEFAULT) with `tail_s` seconds of damage after
    the last contact."""
    grid._haz_entries.append(_HazEntry(float(x), float(z), float(radius), _now() + ttl, kind, rate, tail_s))
    grid._haz_dirty = True


def clear_hazards(grid: NavGrid) -> None:
    grid._haz_entries.clear()
    grid._haz_dirty = True
    _rasterise_hazards(grid, _now())


def hazards_from_state(state: dict, now: Optional[float] = None) -> List[Tuple[float, float, float, float, str]]:
    """[(x, z, damage_radius, remaining_secs, kind)] from state.poison_pools (remaining = linger - life), state.lava_pools (lifetime - age)
    and the generic state.hazards [{pos, radius, remaining, kind}] list (future mod fields: fire, poop splats, explosions)."""
    out = []
    for h in (state.get("poison_pools") or []):
        pos = h.get("pos")
        if pos:
            out.append((float(pos[0]), float(pos[2]), float(h.get("radius", 0.5)), float(h.get("linger", 4.0)) - float(h.get("life", 0.0)), "poison"))
    for h in (state.get("lava_pools") or []):
        pos = h.get("pos")
        if pos:
            out.append((float(pos[0]), float(pos[2]), float(h.get("radius", 1.0)), float(h.get("lifetime", 15.0)) - float(h.get("age", 0.0)), "lava"))
    for h in (state.get("hazards") or []):
        pos = h.get("pos")
        if pos:
            out.append((float(pos[0]), float(pos[2]), float(h.get("radius", 1.0)), float(h.get("remaining", 3.0)), str(h.get("kind", "hazard"))))
    return [o for o in out if o[3] > 0.0]


def update_hazards(grid: NavGrid, state: Optional[dict] = None, now: Optional[float] = None, extra: Sequence = (), *,
                   horizon: float = 0.4) -> dict:
    """Refresh the dynamic hazard masks from the game state (poison trail points, lava pools, ...) + `extra` [(x, z, radius, remaining,
    kind)].  state hazards REPLACE the previously seen state hazards (they are authoritative; points that vanished are gone) while hazards
    added with add_hazard() live until their ttl.  Rasterises:
      grid.haz_forbid  cells within radius + 0.4 (player) + 0.3 (margin) of a hazard that still lives > `horizon` s: never entered
      grid.haz_cost    extra A* / scoring cost within HAZ_NEAR m beyond that
      grid.haz_life    seconds until the hazard covering the cell expires (inf = clean): for crossing a ring at its oldest part
    Returns {n, forbidden_cells}.  Cheap enough to call every control tick (hundreds of points)."""
    t = _now() if now is None else now
    keep = [e for e in grid._haz_entries if e.kind.startswith("manual") and e.expires > t]
    pts = []
    if state is not None:
        pts.extend(hazards_from_state(state, t))
    pts.extend(extra)
    # dedupe near-identical points (the poison trail is laid every physics step): 0.1 m buckets, keep the longest-living
    best: Dict[Tuple[int, int, str], Tuple[float, float, float, float, str]] = {}
    for x, z, r, rem, kind in pts:
        key = (int(round(x * 10)), int(round(z * 10)), kind)
        if key not in best or rem > best[key][3]:
            best[key] = (x, z, r, rem, kind)
    entries = keep + [_HazEntry(x, z, r, t + rem, kind) for (x, z, r, rem, kind) in best.values()]
    grid._haz_entries = entries
    grid._haz_dirty = True
    _rasterise_hazards(grid, t, horizon)
    return {"n": len(entries), "forbidden_cells": int(grid.haz_forbid.sum())}


def _rasterise_hazards(grid: NavGrid, now: float, horizon: float = 0.4) -> None:
    nz, nx = grid.H.shape
    forbid = np.zeros((nz, nx), dtype=bool)
    cost = np.zeros((nz, nx), dtype=np.float32)
    life = np.full((nz, nx), np.inf, dtype=np.float32)
    life_max = np.zeros((nz, nx), dtype=np.float32)
    rate = np.zeros((nz, nx), dtype=np.float32)
    tail = np.zeros((nz, nx), dtype=np.float32)
    kind = np.zeros((nz, nx), dtype=np.int8)
    c = grid.cell
    for e in grid._haz_entries:
        rem = e.expires - now
        if rem <= horizon:
            continue
        rf = e.r + HAZ_PLAYER_R + HAZ_MARGIN
        rn = rf + HAZ_NEAR
        ix0, iz0 = grid.cell_of(e.x, e.z)
        w = int(math.ceil(rn / c)) + 1
        xa, xb = max(0, ix0 - w), min(nx, ix0 + w + 1)
        za, zb = max(0, iz0 - w), min(nz, iz0 + w + 1)
        if xa >= xb or za >= zb:
            continue
        X = grid.x0 + np.arange(xa, xb) * c
        Z = grid.z0 + np.arange(za, zb) * c
        d = np.hypot(X[None, :] - e.x, Z[:, None] - e.z)
        inside = d <= rf
        forbid[za:zb, xa:xb] |= inside
        near = (d <= rn) & ~inside
        cost[za:zb, xa:xb] = np.maximum(cost[za:zb, xa:xb], np.where(near, 3.0 * (1.0 - (d - rf) / HAZ_NEAR), 0.0).astype(np.float32))
        sub = life[za:zb, xa:xb]
        np.minimum(sub, np.where(inside, np.float32(rem), np.float32(np.inf)), out=sub)
        sm = life_max[za:zb, xa:xb]
        np.maximum(sm, np.where(inside, np.float32(rem), np.float32(0.0)), out=sm)
        sr = rate[za:zb, xa:xb]
        stronger = inside & (np.float32(e.rate) >= sr)
        sr[stronger] = np.float32(e.rate)
        tail[za:zb, xa:xb][stronger] = np.float32(e.tail_s)
        kind[za:zb, xa:xb][stronger] = np.int8(HAZ_KIND_CODE.get(str(e.kind).split(":")[-1], 3))
    grid.haz_forbid, grid.haz_cost, grid.haz_life = forbid, cost, life
    grid._haz_ver += 1
    idx = np.flatnonzero(cost.ravel() > 0.0)
    grid._haz_cost_d = {int(i): float(cost.ravel()[i]) for i in idx}
    _combine_hazards(grid, (rate, tail, kind, np.where(forbid, life_max, np.float32(0.0))))


def _combine_hazards(grid: NavGrid, dyn) -> None:
    """haz_rate / haz_tail / haz_kind / haz_end = dynamic hazards (rasterised) U static lava cells (grid.hz, permanent), and the dict
    A* reads (flat cell -> (hp/s, seconds alive, tail hp))."""
    if dyn is None:
        rate = np.zeros(grid.H.shape, dtype=np.float32)
        tail = np.zeros(grid.H.shape, dtype=np.float32)
        kind = np.zeros(grid.H.shape, dtype=np.int8)
        end = np.zeros(grid.H.shape, dtype=np.float32)
    else:
        rate, tail, kind, end = (a.copy() for a in dyn)
    if grid.hz.any():
        lr, lt = HAZ_KINDS["lava"]
        st = grid.hz & grid.ok
        m = st & (rate < lr)
        rate[m] = lr
        tail[m] = lt
        kind[m] = HAZ_KIND_CODE["lava"]
        end[st] = np.inf
    grid.haz_rate, grid.haz_tail, grid.haz_kind, grid.haz_end = rate, tail, kind, end
    idx = np.flatnonzero(rate.ravel() > 0.0)
    r_, t_, e_ = rate.ravel(), tail.ravel(), end.ravel()
    grid._haz_dmg_d = {int(i): (float(r_[i]), float(e_[i]), float(r_[i] * t_[i])) for i in idx}


def hazard_remaining(grid: NavGrid, x: float, z: float) -> float:
    """Seconds until the hazard covering (x, z) expires; 0 when the spot is clean."""
    ix, iz = grid.cell_of(x, z)
    if not grid.inside(ix, iz) or not grid.haz_forbid[iz, ix]:
        return 0.0
    return float(grid.haz_life[iz, ix])


def in_hazard(grid: NavGrid, pos) -> bool:
    return hazard_remaining(grid, pos[0], pos[2]) > 0.0


def _vitals_status(state: Optional[dict]) -> Tuple[float, float]:
    """(seconds of poison, seconds of fire) the player is still going to take damage from (PlayerVitals: poison 100 -> -20 per 2 s, fire -25 per 1 s)."""
    v = (((state or {}).get("player") or {}).get("vitals")) or {}
    return float(v.get("poison") or 0.0) / 20.0 * 2.0, float(v.get("fire") or 0.0) / 25.0 * 1.0


def _polyline_samples(pts, step: float = 0.25, start_seg: int = 0, start_pt=None, max_len: float = 1e9, seg_out=None):
    """[(distance_along, x, z)] every `step` m along the polyline (from start_pt on segment start_seg).  seg_out (list) receives the segment index
    of every sample."""
    out = []
    cur = start_pt if start_pt is not None else pts[start_seg]
    dist = 0.0
    out.append((0.0, cur[0], cur[2]))
    if seg_out is not None:
        seg_out.append(start_seg)
    i = start_seg
    while i < len(pts) - 1 and dist < max_len:
        b = pts[i + 1]
        seg = math.hypot(b[0] - cur[0], b[2] - cur[2])
        n = max(1, int(math.ceil(seg / step)))
        for k in range(1, n + 1):
            f = k / n
            dd = dist + seg * f
            if dd > max_len:
                break
            out.append((dd, cur[0] + (b[0] - cur[0]) * f, cur[2] + (b[2] - cur[2]) * f))
            if seg_out is not None:
                seg_out.append(i)
        dist += seg
        cur = b
        i += 1
    return out


def hazard_dmg_est(grid: NavGrid, path, *, speed: float = HAZ_SPEED, state: Optional[dict] = None, hp: Optional[float] = None,
                   reserve: float = 10.0, start_seg: int = 0, start_pt=None, max_len: float = 1e9, kinds=None) -> dict:
    """Expected hazard damage (hp) of walking `path` (a find_path plan or a list of (x, y, z)) at `speed` m/s, from the grid's current hazard
    layer (state hazards pushed with update_hazards / add_hazard + static lava).  Model = PlayerVitals: a contact sets the status to 100,
    it keeps ticking `tail` seconds after the LAST contact (poison 2.5 hp/s for 10 s, fire 10 hp/s for 4 s), contacts while it runs only
    refresh it - so crossings close together do not add up.  A hazard counts only if it is still alive when we get there (time = length /
    speed).  `state` adds the status the player already carries (its damage is NOT counted, only what the path adds).  `hp` (the player's
    health) -> `lethal` = dmg >= hp - reserve: callers refuse such paths.
    Returns {ok, dmg, by_kind {poison, fire, other}, exposed_secs, first_contact_s, lethal, n}."""
    pts = path["points"] if isinstance(path, dict) else list(path)
    if kinds is None and isinstance(path, dict):
        kinds = path.get("kinds")
    seg_idx: list = []
    smp = _polyline_samples(pts, 0.25, start_seg, start_pt, max_len, seg_out=seg_idx) if len(pts) >= 2 else []
    p0, f0 = _vitals_status(state)
    by_kind = {1: 0.0, 2: 0.0, 3: 0.0}
    exposed = 0.0
    first = None
    # one running status per kind: remaining seconds + the rate of the last contact
    status = {1: [p0, HAZ_KINDS["poison"][0]], 2: [f0, HAZ_KINDS["fire"][0]], 3: [0.0, HAZ_DEFAULT[0]]}
    base = {1: [p0, HAZ_KINDS["poison"][0]], 2: [f0, HAZ_KINDS["fire"][0]], 3: [0.0, HAZ_DEFAULT[0]]}
    total = {1: 0.0, 2: 0.0, 3: 0.0}
    t_prev = 0.0
    for si, (dist, x, z) in enumerate(smp):
        t = dist / max(speed, 0.1)
        dt = t - t_prev
        t_prev = t
        ix, iz = grid.cell_of(x, z)
        hit = None
        airborne = bool(kinds) and si < len(seg_idx) and seg_idx[si] + 1 < len(kinds) and kinds[seg_idx[si] + 1] == "gap"      # a sprint-jump over the hazard
        if not airborne and grid.inside(ix, iz) and grid.haz_rate[iz, ix] > 0.0 and float(grid.haz_end[iz, ix]) > t:
            hit = (int(grid.haz_kind[iz, ix]) or 3, float(grid.haz_rate[iz, ix]), float(grid.haz_tail[iz, ix]))
        for k in (1, 2, 3):
            rem, rt = status[k]
            if dt > 0.0 and rem > 0.0:
                use = min(dt, rem)
                total[k] += rt * use
                status[k][0] = rem - use
        if hit is not None:
            k, rt, tl = hit
            status[k] = [tl, rt]
            exposed += dt
            if first is None:
                first = t
    for k in (1, 2, 3):                                     # damage still to come after the last sample
        total[k] += status[k][1] * status[k][0]
    # subtract what the carried status would do anyway
    for k in (1, 2, 3):
        bt = base[k][0] * base[k][1]
        by_kind[k] = max(0.0, total[k] - bt)
    dmg = by_kind[1] + by_kind[2] + by_kind[3]
    out = {"ok": True, "dmg": dmg, "by_kind": {"poison": by_kind[1], "fire": by_kind[2], "other": by_kind[3]}, "exposed_secs": exposed,
           "first_contact_s": first, "n": len(smp)}
    out["lethal"] = bool(hp is not None and dmg >= float(hp) - reserve)
    return out


def _hazard_hp_at(grid: NavGrid, x: float, z: float, t: float) -> Tuple[float, float]:
    """(hp/s, tail hp) of the hazard at (x, z) when it is still alive `t` s from now, else (0, 0)."""
    ix, iz = grid.cell_of(x, z)
    if grid.inside(ix, iz) and grid.haz_rate[iz, ix] > 0.0 and float(grid.haz_end[iz, ix]) > t:
        return float(grid.haz_rate[iz, ix]), float(grid.haz_rate[iz, ix] * grid.haz_tail[iz, ix])
    return 0.0, 0.0


def _move_hazard_hp(grid: NavGrid, x0: float, z0: float, x1: float, z1: float, duration: float, status_now: bool = False) -> float:
    """Expected hazard damage (hp) of moving in a straight line from (x0, z0) to (x1, z1) in `duration` s (the kite / dodge scoring):
    time inside x rate, plus the status tail once (unless we already carry one)."""
    n = max(2, int(math.hypot(x1 - x0, z1 - z0) / (grid.cell * 0.5)) + 1)
    rate = tail = 0.0
    inside = 0
    for i in range(1, n + 1):
        f = i / n
        r_, t_ = _hazard_hp_at(grid, x0 + (x1 - x0) * f, z0 + (z1 - z0) * f, duration * f)
        if r_ > 0.0:
            inside += 1
            rate = max(rate, r_)
            tail = max(tail, t_)
    if not inside:
        return 0.0
    return rate * duration * inside / n + (0.0 if status_now else tail)


def _clean_region(grid: NavGrid, start: Tuple[int, int], limit: int = 900):
    """Hazard-free walkable region around `start` (8-neighbour BFS over walk edges, stops at `limit` cells).  Returns (set of (ix, iz),
    touches_hazard): a region that stays below `limit` AND borders a hazard cell is 'enclosed' by hazards (a poison ring)."""
    nx, nz = grid.nx, grid.nz
    Eb = grid._E_bytes
    seen = {start}
    stack = [start]
    touches = False
    while stack and len(seen) < limit:
        ix, iz = stack.pop()
        flat = iz * nx + ix
        for k in range(8):
            if Eb[k][flat] != WALK:
                continue
            dx, dz = DIRS[k]
            jx, jz = ix + dx, iz + dz
            if not (0 <= jx < nx and 0 <= jz < nz) or not grid.ok[jz, jx] or grid.learned[jz, jx]:
                continue
            if grid.haz_forbid[jz, jx]:
                touches = True
                continue
            if (jx, jz) not in seen:
                seen.add((jx, jz))
                stack.append((jx, jz))
    return seen, touches


def _escape_route(grid: NavGrid, start: Tuple[int, int], max_cells: int = 400, life_weight: float = 4.0, avoid=None):
    """Cheapest route from `start` (inside a hazard) to the nearest clean cell: Dijkstra over walk edges where entering a hazard cell costs
    its remaining lifetime (so a ring is crossed at its thinnest / oldest part) and clean cells with extra hazard cost are mildly penalised.
    Returns [(ix, iz), ...] from start to the clean goal, or None."""
    import heapq
    nx, nz = grid.nx, grid.nz
    Eb = grid._E_bytes
    ok = grid.ok
    blocked_static = grid.learned
    life = grid.haz_life
    forbid = grid.haz_forbid
    cost_extra = grid.haz_cost
    c = grid.cell
    best = {start: 0.0}
    came = {}
    heap = [(0.0, start)]
    n_pop = 0
    while heap and n_pop < max_cells * 8:
        g_, cur = heapq.heappop(heap)
        if g_ > best.get(cur, 1e18):
            continue
        n_pop += 1
        ix, iz = cur
        if not forbid[iz, ix] and cost_extra[iz, ix] <= 0.0 and cur != start and (avoid is None or cur not in avoid):
            path = [cur]
            while path[-1] != start:
                path.append(came[path[-1]])
            path.reverse()
            return path
        flat = iz * nx + ix
        for k in range(8):
            if Eb[k][flat] != WALK:
                continue
            dx, dz = DIRS[k]
            jx, jz = ix + dx, iz + dz
            if not (0 <= jx < nx and 0 <= jz < nz) or not ok[jz, jx] or blocked_static[jz, jx]:
                continue
            d = c * (1.41421356 if (dx and dz) else 1.0)
            step = d
            if forbid[jz, jx]:
                step += d * life_weight * min(float(life[jz, jx]), 6.0) / 4.0 + d * 1.0
            elif cost_extra[jz, jx] > 0.0:
                step += d * float(cost_extra[jz, jx]) * 0.5
            ng = g_ + step
            if ng < best.get((jx, jz), 1e18):
                best[(jx, jz)] = ng
                came[(jx, jz)] = cur
                heapq.heappush(heap, (ng, (jx, jz)))
    return None


def escape_hazard_step(gc, grid: NavGrid, state: Optional[dict] = None, *, sprint: bool = True, enclosed_check: bool = False) -> dict:
    """If the player stands INSIDE a hazard (poison trail point / lava pool / ...), move out by the cheapest route to a clean cell
    (crossing a ring at its thinnest / oldest part) with W/A/S/D relative to the CURRENT camera yaw (the camera is never turned) and return
    {active: True, mode: 'escape', heading, keys, route_cells}.  Clean: {active: False} (any keys held by a previous escape step are
    released).  Call it every ~50 ms BEFORE other movement logic (kite_step does it itself).  Escape beats kiting."""
    st = _kite_state(gc)
    if state is None:
        state = gc.state(creatures=False, npcs=False, items=False)
    pl = state.get("player") or {}
    if not pl or pl.get("dead"):
        return {"active": False}
    update_hazards(grid, state)
    pos = pl["pos"]
    inside = in_hazard(grid, pos)
    region = None
    if not inside:
        if enclosed_check and grid._haz_entries:
            ix, iz = grid.cell_of(pos[0], pos[2])
            if grid.inside(ix, iz) and grid.ok[iz, ix]:
                reg, touches = _clean_region(grid, (ix, iz))
                if touches and len(reg) < 900:
                    region = reg                              # walled in by a poison ring: cross it where it dies first
        if region is None:
            if st.escaping:
                st.keys.release()
                st.escaping = False
            return {"active": False}
    ix, iz = grid.cell_of(pos[0], pos[2])
    if not grid.inside(ix, iz) or not grid.ok[iz, ix]:
        s0 = nearest_cell(grid, pos[0], pos[2], max_dist=3.0)
        if s0 is None:
            return {"active": False}
        ix, iz = s0[0], s0[1]
    route = _escape_route(grid, (ix, iz), avoid=region)
    if not route or len(route) < 2:
        if region is not None:                                # nowhere better to go: do not take over movement
            return {"active": False}
        return {"active": True, "mode": "escape_blocked", "heading": None, "keys": set(), "route_cells": 0}
    tgt = route[min(2, len(route) - 1)]
    tx, tz = grid.xz_of(*tgt)
    heading = math.degrees(math.atan2(tx - pos[0], tz - pos[2])) % 360.0
    cam_yaw = (pl.get("camera") or {}).get("yaw", 0.0)
    keys = _keys_for(heading, cam_yaw, sprint)
    st.keys.set(keys)
    st.escaping = True
    st.heading = heading
    return {"active": True, "mode": "escape", "heading": heading, "keys": keys, "route_cells": len(route),
            "remaining": hazard_remaining(grid, pos[0], pos[2])}


def _ring_cells(grid: NavGrid, pos, radius: float):
    """Grid cells (iz, ix) on a ring of `radius` m around pos (8 samples): is something forbidden right next to us?"""
    out = []
    for a in range(0, 360, 45):
        ix, iz = grid.cell_of(pos[0] + radius * math.sin(math.radians(a)), pos[2] + radius * math.cos(math.radians(a)))
        if grid.inside(ix, iz):
            out.append((iz, ix))
    return out


def _predict_trail(player_pos, threat_pos, threat_vel, times=(0.3, 0.6, 0.9, 1.2)):
    """Predicted positions of a threat that orbits the player (centre = the player's current position, angular rate from its relative
    position and velocity); a straight extrapolation when it moves slowly or radially.  [(t, x, z)]."""
    rx, rz = threat_pos[0] - player_pos[0], threat_pos[2] - player_pos[2]
    vx, vz = (threat_vel[0], threat_vel[2]) if len(threat_vel) >= 3 else (threat_vel[0], threat_vel[1])
    r2 = rx * rx + rz * rz
    out = []
    for t in times:
        if r2 > 0.25 and math.hypot(vx, vz) > 0.8:
            w = (rz * vx - rx * vz) / r2                      # d/dt atan2(x, z): heading rate of the relative vector
            if abs(w) > 0.05 and abs(w) < 6.0:
                th = math.atan2(rx, rz) + w * t
                R = math.sqrt(r2)
                out.append((t, player_pos[0] + R * math.sin(th), player_pos[2] + R * math.cos(th)))
                continue
        out.append((t, threat_pos[0] + vx * t, threat_pos[2] + vz * t))
    return out


class _KiteState:
    def __init__(self, gc):
        self.keys = _Keys(gc)
        self.heading = None            # last chosen world heading (deg)
        self.hist: List[Tuple[float, float, float]] = []      # (t, x, z)
        self.blocked: List[Tuple[float, float]] = []          # (heading, expires)
        self.strafe_dir = 1
        self.strafe_until = 0.0
        self.last_stuck = -1e9
        self.escaping = False


_KITE: Dict[int, _KiteState] = {}


def _kite_state(gc) -> _KiteState:
    st = _KITE.get(id(gc))
    if st is None or st.keys.gc is not gc:
        st = _KiteState(gc)
        _KITE[id(gc)] = st
    return st


def kite_stop(gc) -> None:
    """Release every movement key held by kite_step / dodge_line (call it when the fight ends; also in `finally`)."""
    st = _kite_state(gc)
    st.keys.release()
    st.heading = None
    st.hist.clear()
    st.strafe_until = 0.0                                          # a no-flip orbit (strafe_flip=False) does not leak into the next fight



# --------------------------------------------------------------------------------------------------------------------
# sprint-jump over hazards (lava / burning pools) - the executor and the kite hook
# --------------------------------------------------------------------------------------------------------------------
LEAP_KITE_TIMEOUT = 1.5          # s: a kite leap that has not landed by then is given up (the threat keeps coming)
LEAP_KITE_COST = 2.5             # kite score a leap has to beat (a failed one burns ~40 hp, a clean one nothing)
LEAP_TRIGGER_SCORE = -3.0        # consider leaping when the best ordinary heading scores below this (or is 'stand still' / none)


def hazard_mask(grid: "NavGrid", horizon: float = 1.0) -> np.ndarray:
    """Cells that burn / poison the player when touched within `horizon` s: static lava + live dynamic hazards."""
    m = grid.hz.copy()
    if grid._haz_entries:
        m |= (grid.haz_rate > 0.0) & (grid.haz_end > horizon)
    return m


def _leap_options(grid: "NavGrid", pos, *, radius: float = 1.6, headings: int = 32, hazmask=None) -> List[dict]:
    """Gap-leap options from the player's cell and the standable cells within `radius` m of it (each with its walking distance to the take-off)."""
    hm = hazard_mask(grid) if hazmask is None else hazmask
    ix0, iz0 = grid.cell_of(pos[0], pos[2])
    rr = int(math.ceil(radius / grid.cell))
    out = []
    step = max(1, int(round(0.5 / grid.cell)))
    for iz in range(iz0 - rr, iz0 + rr + 1, step):
        for ix in range(ix0 - rr, ix0 + rr + 1, step):
            dd = math.hypot((ix - ix0) * grid.cell, (iz - iz0) * grid.cell)
            if dd > radius or not grid.inside(ix, iz):
                continue
            for e in gap_leaps_from(grid, ix, iz, hm, headings=headings):
                e["walk"] = dd
                out.append(e)
    return out


def execute_gap_leap(gc, opt: dict, *, timeout: float = 5.0, keep_camera: bool = False) -> dict:
    """Run one leap option from gap_leaps_from / _leap_options: get a 2 m run-up behind the take-off, face the heading, Shift + W, tap Space AT the take-off
    point (>= 5.8 m/s), keep W + Shift through the flight, release on landing.  Returns {ok, reason, pos, err (m from the planned landing)}."""
    keys = _Keys(gc)
    t0 = _now()
    h = opt["heading"]
    r = math.radians(h)
    ux, uz = math.sin(r), math.cos(r)
    tk = opt["takeoff"]
    start = (tk[0] - ux * 2.0, tk[1], tk[2] - uz * 2.0)
    land = opt["land"]
    jumped = False
    t_jump = 0.0
    last_t = 0.0
    pos = None
    try:
        # 1) walk to the run-up start (only when we are not already behind the take-off on the line)
        while _now() - t0 < timeout:
            pl = (_poll(gc).get("player") or {})
            if not pl or pl.get("dead"):
                return _fail("dead / no player")
            pos = pl["pos"]
            along = (pos[0] - tk[0]) * ux + (pos[2] - tk[2]) * uz            # < 0: behind the take-off
            lat = (pos[0] - tk[0]) * uz - (pos[2] - tk[2]) * ux
            if -2.6 <= along <= -1.2 and abs(lat) < 0.5:
                break
            if keep_camera:
                keys.set(keys_for_heading(_bearing(pos, start), (pl.get("camera") or {}).get("yaw", h), False, t=_now()) if _hdist(pos, start) > 0.4 else set())
            else:
                gc.look_at(yaw=_bearing(pos, start), wait=False, tolerance=3.0, timeout=0.4)
                keys.set({"W"} if _hdist(pos, start) > 0.4 else set())
            if _hdist(pos, start) <= 0.4:
                break
            _sleep(0.03)
        # 2) run at it
        if not keep_camera:
            gc.look_at(yaw=h, wait=True, tolerance=1.0, timeout=0.8)
        while _now() - t0 < timeout:
            pl = (_poll(gc).get("player") or {})
            if not pl or pl.get("dead"):
                return _fail("dead / no player")
            pos = pl["pos"]
            now = _now()
            speed = float(math.hypot(*(pl.get("velocity") or [0, 0, 0])[::2]))
            along = (pos[0] - tk[0]) * ux + (pos[2] - tk[2]) * uz
            lat = (pos[0] - tk[0]) * uz - (pos[2] - tk[2]) * ux
            if keep_camera:                                          # hold the line with the key mix: heading corrected by the lateral error
                keys.set(keys_for_heading(h - max(-25.0, min(25.0, 30.0 * lat)), (pl.get("camera") or {}).get("yaw", h), True, t=now))
            else:
                gc.look_at(yaw=h - max(-20.0, min(20.0, 25.0 * lat)), wait=False, tolerance=1.0, timeout=0.3)   # hold the line
                keys.set({"W", "shift"})
            loop_dt = (now - last_t) if last_t else 0.05
            last_t = now
            if not jumped:
                trig = max(0.2, 0.5 * speed * loop_dt)                  # jump about half a polling step before the take-off point
                if along >= -trig and pl.get("grounded"):
                    if speed >= 5.8 or along >= 0.2:
                        gc.tap("Space", wait=False)
                        jumped, t_jump = True, now
            elif pl.get("grounded") and now - t_jump > 0.25:
                break
            elif now - t_jump > 2.0:
                break
            _sleep(0.01)
        keys.release()
        pl = (_poll(gc).get("player") or {})
        pos = pl.get("pos") or pos
        err = _hdist(pos, land)
        ok = bool(jumped and err <= 1.6 and pl.get("grounded", True))
        return (_ok if ok else _fail)(reason="leaped" if ok else "missed the landing (%.1f m)" % err, pos=list(pos), err=err, jumped=jumped, secs=_now() - t0)
    finally:
        keys.release()


def leap_over_hazard(gc, grid: "NavGrid", *, away_from=None, target=None, state: Optional[dict] = None, radius: float = 1.6, min_gain: float = 0.0,
                     keep_camera: bool = False) -> dict:
    """Jump over the lava / burning pool next to us (sprint-jump, airborne = no burn).  Picks the option whose landing is farthest from `away_from`
    (a threat position) or nearest to `target`; `min_gain` = metres it must improve on staying.  Returns the execute_gap_leap dict + {'option'} or
    {ok: False, reason: 'no_leap'}."""
    if state is None:
        state = gc.state(creatures=False, npcs=False, items=False)
    pl = state.get("player") or {}
    if not pl or pl.get("dead"):
        return _fail("dead / no player")
    update_hazards(grid, state)
    pos = pl["pos"]
    opts = _leap_options(grid, pos, radius=radius)
    if not opts:
        return _fail("no_leap")

    def val(o):
        lx, _, lz = o["land"]
        if target is not None:
            return -_hdist(o["land"], target) - 0.4 * o["walk"] - 0.3 * o["haz_m"]
        if away_from is not None:
            return _hdist(o["land"], away_from) - _hdist(pos, away_from) - 0.5 * o["walk"] - 0.3 * o["haz_m"]
        return -0.5 * o["walk"] - 0.3 * o["haz_m"]
    opts.sort(key=val, reverse=True)
    best = opts[0]
    if away_from is not None and val(best) < min_gain:
        return _fail("no_leap")
    r = execute_gap_leap(gc, best, keep_camera=keep_camera)
    r["option"] = best
    return r


_EIGHT = [(0.0, {"W"}), (45.0, {"W", "D"}), (90.0, {"D"}), (135.0, {"S", "D"}), (180.0, {"S"}), (225.0, {"S", "A"}), (270.0, {"A"}), (315.0, {"W", "A"})]


def keys_for_heading(direction: float, cam_yaw: float, sprint: bool = False, t: Optional[float] = None, period: float = 0.16) -> set:
    """Camera-relative WASD(+Shift) for the world heading `direction` while the camera looks along `cam_yaw` (keep_camera mode: the camera never turns,
    so the player can keep aiming at a boss).  8-way; for an in-between angle the two nearest of the eight combos ALTERNATE (duty cycle by the angular
    distance, `period` s) when the time `t` is given, so the mean velocity points the right way.  Sprint (Shift) works in every direction (PlayerMovement.cs:391)
    but NOT while the held weapon is in ADS."""
    rel = (direction - cam_yaw) % 360.0
    k = int(rel // 45.0) % 8
    a0, k0 = _EIGHT[k]
    a1, k1 = _EIGHT[(k + 1) % 8]
    frac = (rel - a0) / 45.0                                     # 0 -> combo k0, 1 -> combo k1
    if t is None:
        keys = set(k0 if frac < 0.5 else k1)
    else:
        keys = set(k1 if ((t % period) / period) < frac else k0)
    if sprint and keys:
        keys.add("shift")
    return keys


def _keys_for(direction: float, cam_yaw: float, sprint: bool) -> set:
    """WASD (+Shift) that move along world heading `direction` while the camera looks along `cam_yaw` (camera never turned)."""
    rel = math.radians(direction - cam_yaw)
    f, r = math.cos(rel), math.sin(rel)                   # forward / right components (Unity yaw: 0 = +Z, 90 = +X)
    keys = set()
    if f > 0.4:
        keys.add("W")
    elif f < -0.4:
        keys.add("S")
    if r > 0.4:
        keys.add("D")
    elif r < -0.4:
        keys.add("A")
    if sprint and keys:
        keys.add("shift")
    return keys


def _seg_free(grid: NavGrid, D: np.ndarray, x0: float, z0: float, x1: float, z1: float, min_clear: float = 0.8) -> bool:
    """Straight segment over walkable cells joined by WALK edges, keeping `min_clear` m from obstacles (jump / drop edges are not free)."""
    d = math.hypot(x1 - x0, z1 - z0)
    n = max(1, int(math.ceil(d / (grid.cell * 0.5))))
    sx, sz = grid.cell_of(x0, z0)
    d0 = float(D[sz, sx]) if grid.inside(sx, sz) else 0.0
    thr = min(min_clear, max(0.5, d0))                      # standing next to a tree: sliding along it is fine, stepping into it is not
    prev = (sx, sz)
    for i in range(1, n + 1):
        t = i / n
        ix, iz = grid.cell_of(x0 + (x1 - x0) * t, z0 + (z1 - z0) * t)
        if not grid.inside(ix, iz) or not grid.ok[iz, ix] or grid.blocked[iz, ix] or D[iz, ix] < thr:
            return False
        if (ix, iz) != prev:
            k = DIR_INDEX.get((ix - prev[0], iz - prev[1]))
            if k is None or grid.E[k, prev[1], prev[0]] != WALK:
                return False
        prev = (ix, iz)
    return True


def kite_step(gc, grid: NavGrid, threat_pos, threat_vel=(0.0, 0.0, 0.0), desired_range=(4.0, 8.0), arena: Optional[dict] = None, *,
              state: Optional[dict] = None, strafe: bool = True, sprint: str = "auto", horizon: float = 0.6, stuck_secs: float = 0.7,
              extra_threats: Sequence[Tuple[Sequence[float], float]] = (), escape: bool = True, lays_trail: Optional[bool] = None, allow_leap: bool = True, danger_hp: float = 0.0,
              strafe_flip: bool = True, lookahead: float = 0.0, threat_speed: Optional[float] = None, lookahead_w: float = 1.5,
              wade_cost: float = 0.8) -> dict:
    """One 20 Hz control step of kiting (allow_leap: may sprint-jump over lava / burning pools when that beats the ordinary headings, see
    leap_over_hazard; danger_hp = hp we expect to lose by staying put - a lunge / landing blast - which makes a leap worth more).  Samples 16 world headings (+ standing still), predicts where we and the threat will be
    `horizon` s from now, scores each by: distance to the threat vs `desired_range` (lo, hi), clearance from obstacles on the grid,
    staying inside `arena` (find_arena), room to keep going (straight free run beyond the target), continuity with the last heading
    (no dithering); never leaves walkable ground, never steps over a jump / drop edge, never jumps.  The chosen heading is turned into
    W/A/S/D relative to the CURRENT camera yaw (state.player.camera.yaw), so the camera can keep aiming at the threat.
    In band: circle-strafes (alternating side every 1.2-2.5 s or when blocked) unless strafe=False (then stands still).
    strafe_flip=False: keep ONE orbit direction (flipped only when stuck) - against a chaser that homes on us (whales) a timed
    reversal walks back across its path.
    lookahead > 0 (s): each heading is also rolled out that long along its free straight run (walls / lava end it) while the threat homes
    on the end point at `threat_speed` (default: its current speed); an end distance below the band's lower edge costs
    lookahead_w * shortfall^2.  The 0.6 s step alone retreats straight away from a chaser into dead-end pockets (Island 5: the corner
    between the SE lava stream and the rock ridge, offline chase : stood still there and was caught).
    sprint: 'auto' (only when the threat is inside the band's lower edge and closing) | True | False.
    extra_threats: [(pos, avoid_radius)] additional points to stay away from (other fish, lava pools, poison clouds).
    Stuck (intended to move but < 0.25 m in `stuck_secs`): the heading is banned for 1.5 s and a small learned obstacle is added
    in front of us, then another heading is chosen (no random hops).  Returns {ok, heading, keys, range, mode, stuck, score}.
    Call kite_stop(gc) when done."""
    st = _kite_state(gc)
    if state is None:
        state = gc.state(creatures=False, npcs=False, items=False)
    pl = state.get("player") or {}
    if not pl or pl.get("dead") or state.get("other_players_present"):
        st.keys.release()
        return _fail("cannot move (no player / dead / others present)")
    pos = pl["pos"]
    feet = pl.get("feet_pos") or pos
    # dynamic hazards (poison trail, lava pools ...): escape beats kiting; planned moves never enter them
    if escape:
        esc = escape_hazard_step(gc, grid, state)
        if esc["active"] and esc.get("mode") != "escape_blocked":     # no route out: kite normally (hazard costs still apply) instead of standing still
            return dict(ok=True, heading=esc.get("heading"), keys=esc.get("keys", set()), range=math.hypot(pos[0] - threat_pos[0], pos[2] - threat_pos[2]),
                        mode=esc["mode"], stuck=False, score=None)
    else:
        update_hazards(grid, state)
    lays_trail = bool(state.get("poison_pools")) if lays_trail is None else lays_trail
    carrying = any(v > 0.0 for v in _vitals_status(state))          # already poisoned / burning: a fresh contact only refreshes the status
    cam_yaw = (pl.get("camera") or {}).get("yaw", 0.0)
    now = _now()
    D = clearance_map(grid)
    lo, hi = desired_range
    tx, tz = threat_pos[0], threat_pos[2]
    vx, vz = (threat_vel[0], threat_vel[2]) if len(threat_vel) >= 3 else (threat_vel[0], threat_vel[1])
    rng = math.hypot(pos[0] - tx, pos[2] - tz)
    closing = ((tx - pos[0]) * vx + (tz - pos[2]) * vz) < 0 and math.hypot(vx, vz) > 0.5        # threat moves towards us

    # --- stuck detection (only while we are trying to move)
    st.hist.append((now, pos[0], pos[2]))
    st.hist = [h for h in st.hist if now - h[0] <= stuck_secs + 0.3]
    stuck = False
    if st.keys.held - {"shift"} and st.hist and now - st.hist[0][0] >= stuck_secs and now - st.last_stuck > 0.5:
        moved_ = math.hypot(pos[0] - st.hist[0][1], pos[2] - st.hist[0][2])
        # not grounded but not moving at all = wedged on a rock lip (seen live: stood 16 s next to the Bowhead at the north
        # edge of the Island 5 plain, one kstuck only) - an airborne player always moves
        if moved_ < 0.25 and (pl.get("grounded", True) or moved_ < 0.1):
            stuck = True
            st.last_stuck = now
            if st.heading is not None:
                st.blocked.append((st.heading, now + 1.5))
                r_ = math.radians(st.heading)
                grid.add_blocked_disc(pos[0] + math.sin(r_) * 0.8, pos[2] + math.cos(r_) * 0.8, r=0.45, ttl=20.0)
            st.hist.clear()
    st.blocked = [b for b in st.blocked if b[1] > now]

    # circle-strafe direction (held for a while, flipped when stuck): perpendicular to the threat line
    in_band = lo <= rng <= hi
    if stuck:
        st.strafe_dir = -st.strafe_dir
        st.strafe_until = now + random.uniform(1.2, 2.5)
    elif not strafe_flip:
        if not st.strafe_until:                                     # first step: orbit toward the side with the longer free run
            to0 = math.degrees(math.atan2(threat_pos[0] - pos[0], threat_pos[2] - pos[2])) % 360.0
            runs = {sd: _march(grid, clearance_map(grid), pos[0], pos[2], (to0 + 90.0 * sd) % 360.0, 12.0) for sd in (1, -1)}
            st.strafe_dir = 1 if runs[1] >= runs[-1] else -1
        st.strafe_until = now + 1e6
    elif now > st.strafe_until:
        if st.strafe_until:
            st.strafe_dir = -st.strafe_dir
        st.strafe_until = now + random.uniform(1.2, 2.5)
    to_t = math.degrees(math.atan2(tx - pos[0], tz - pos[2])) % 360.0
    perp = (to_t + 90.0 * st.strafe_dir) % 360.0
    strafing = in_band and strafe

    speed_walk, speed_run = 5.0, 7.5
    want_run = sprint is True or (sprint == "auto" and rng < lo - 1.0 and closing)
    v = speed_run if want_run else speed_walk
    px, pz = pos[0], pos[2]
    qx, qz = tx + vx * horizon, tz + vz * horizon                   # predicted threat position
    t_speed = math.hypot(vx, vz) if threat_speed is None else float(threat_speed)
    trail = _predict_trail(pos, threat_pos, threat_vel) if (lays_trail and math.hypot(vx, vz) > 0.5) else []
    tl_times = [t_ for t_, _, _ in trail]
    best = None
    cands = [None] + [i * 22.5 for i in range(16)]
    for h in cands:
        if h is None:
            nx_, nz_ = px, pz
            run = 0.0
        else:
            if any(abs(_angdiff(h, b[0])) < 25.0 for b in st.blocked):
                continue
            r_ = math.radians(h)
            nx_, nz_ = px + math.sin(r_) * v * horizon, pz + math.cos(r_) * v * horizon
            if not _seg_free(grid, D, px, pz, nx_, nz_):
                continue
            run = _march(grid, D, nx_, nz_, h, 6.0)
        d_after = math.hypot(nx_ - qx, nz_ - qz)
        la_pen = 0.0
        if lookahead > 0.0:
            if h is None:
                ex_, ez_ = px, pz
            else:
                r_ = math.radians(h)
                L_ = _march(grid, D, px, pz, h, v * lookahead)
                ex_, ez_ = px + math.sin(r_) * L_, pz + math.cos(r_) * L_
            dd_ = math.hypot(ex_ - tx, ez_ - tz)
            d_T = dd_ - min(t_speed * lookahead, dd_)
            if d_T < lo:
                la_pen = lookahead_w * (lo - d_T) ** 2
        if d_after < lo:
            sc = -3.0 * (lo - d_after) ** 2
        elif d_after > hi:
            sc = -1.5 * (d_after - hi) ** 2
        else:
            sc = 0.0 - 0.05 * abs(d_after - 0.5 * (lo + hi))
        sc -= la_pen
        ix, iz = grid.cell_of(nx_, nz_)
        if not grid.inside(ix, iz) or not grid.ok[iz, ix]:
            continue
        c = float(D[iz, ix])
        sc += 1.2 * min(c, 4.0) - (3.0 if c < 1.0 else 0.0) - (wade_cost if grid.wade[iz, ix] else 0.0)
        if h is not None:
            sc += 0.35 * min(run, 6.0)
        if arena is not None:
            ca = arena["center"]
            da = math.hypot(nx_ - ca[0], nz_ - ca[2])
            if da > arena["r_eff"] - 1.0:
                sc -= 2.5 * (da - (arena["r_eff"] - 1.0)) ** 2 + 1.0    # soft wall: survival (range) beats staying inside; trees/water are
            else:                                                       # excluded by the grid anyway
                sc -= 0.03 * da                                     # mild pull to the middle
        for (ep, er) in extra_threats:
            de = math.hypot(nx_ - ep[0], nz_ - ep[2])
            if de < er:
                sc -= 6.0 * (er - de)
        sc -= 1.5 * float(grid.haz_cost[iz, ix])                      # close to a live hazard
        if NO_KITE_ACTIVE and no_kite_mask(grid)[iz, ix]:
            sc -= NO_KITE_PENALTY                                       # a named dead-end zone (see NO_KITE_ZONES)
        if grid._haz_dmg_d:                                           # hazards are a COST (expected hp lost), not a wall: boxed in, take the cheapest
            sc -= HAZ_KITE_W * _move_hazard_hp(grid, px, pz, nx_, nz_, horizon, carrying)
        if trail and h is not None:
            # the threat lays poison where it swims: do not be where its orbit will have passed by the time we get there
            r_ = math.radians(h)
            for t_i in tl_times:
                cx_, cz_ = px + math.sin(r_) * v * t_i, pz + math.cos(r_) * v * t_i
                for t_j, fx_, fz_ in trail:
                    if t_j <= t_i + 1e-6 and math.hypot(cx_ - fx_, cz_ - fz_) < 1.2:
                        sc -= 2.5
        if st.heading is not None and h is not None:
            sc += 0.6 * math.cos(math.radians(_angdiff(h, st.heading)))     # keep going the same way
            if abs(_angdiff(h, st.heading)) > 150.0:
                sc -= 0.8
        if h is None:
            sc -= 0.4                                              # standing still is a last resort unless we are in band and not strafing
        elif strafing:
            sc += 1.0 * math.cos(math.radians(_angdiff(h, perp)))   # circle-strafe
        if best is None or sc > best[0]:
            best = (sc, h)
    if allow_leap and (best is None or best[1] is None or best[0] < LEAP_TRIGGER_SCORE or danger_hp > 0.0):
        hm = hazard_mask(grid)
        i0, j0 = grid.cell_of(px, pz)
        r_c = int(math.ceil(7.0 / grid.cell))
        if hm[max(0, j0 - r_c):j0 + r_c + 1, max(0, i0 - r_c):i0 + r_c + 1].any():          # a hazard within 7 m: worth looking for a flight over it
            lbest = None
            for o in _leap_options(grid, pos, radius=1.2, headings=16, hazmask=hm):
                lx, _ly, lz = o["land"]
                d_after = math.hypot(lx - qx, lz - qz)
                sc_l = (-3.0 * (lo - d_after) ** 2) if d_after < lo else ((-1.5 * (d_after - hi) ** 2) if d_after > hi else 0.0)
                ixl, izl = o["dst"]
                sc_l += 1.2 * min(float(D[izl, ixl]), 4.0) - LEAP_KITE_COST - 0.4 * o["walk"] + HAZ_KITE_W * danger_hp * 0.25
                if lbest is None or sc_l > lbest[0]:
                    lbest = (sc_l, o)
            stay = (best[0] if best is not None else -1e9)
            if best is not None and best[1] is None:
                stay = best[0] - HAZ_KITE_W * danger_hp * 0.25
            if lbest is not None and lbest[0] > stay:
                st.keys.release()
                st.heading = None
                # timeout 1.5 s (run-up + flight ~1.2 s): the default 5 s blocked a Pufferfish fight (seen live: never jumped,
                # stood 5 s next to the ball, hp 61 -> 2, died with the boss at 585/13500)
                lr = execute_gap_leap(gc, lbest[1], keep_camera=True, timeout=LEAP_KITE_TIMEOUT)   # kite_step never turns the camera (the caller keeps aiming)
                return dict(ok=bool(lr.get("ok")), heading=lbest[1]["heading"], keys=set(), range=math.hypot(pos[0] - tx, pos[2] - tz), mode="leap",
                            stuck=False, score=lbest[0], leap=lr)
    if best is None or (best[1] is None and grid._haz_entries and any(grid.haz_forbid[iz_, ix_] for iz_, ix_ in _ring_cells(grid, pos, 1.6))):
        if grid._haz_entries:                                      # walled in by hazards: cross the ring where it expires first
            esc = escape_hazard_step(gc, grid, state, enclosed_check=True)
            if esc["active"]:
                return dict(ok=True, heading=esc.get("heading"), keys=esc.get("keys", set()), range=rng, mode="escape_ring", stuck=stuck, score=None)
    if best is None:                                               # boxed in: stand still rather than guess
        st.keys.release()
        st.heading = None
        return dict(ok=True, heading=None, keys=set(), range=rng, mode="boxed", stuck=stuck, score=None)
    score, h = best
    if h is None or (in_band and not strafe and not stuck):
        st.keys.release()
        st.heading = None
        return dict(ok=True, heading=None, keys=set(), range=rng, mode="hold", stuck=stuck, score=score)
    keys = _keys_for(h, cam_yaw, want_run)
    st.keys.set(keys)
    st.heading = h
    mode = "retreat" if rng < lo else ("approach" if rng > hi else "strafe")
    return dict(ok=True, heading=h, keys=keys, range=rng, mode=mode, stuck=stuck, score=score)


def dodge_line(gc, grid: NavGrid, threat_pos, threat_vel, *, safe_width: float = 3.0, dist: float = 4.0, hold: float = 0.4,
               sprint: bool = True, state: Optional[dict] = None, arena: Optional[dict] = None, blocking: bool = True) -> dict:
    """Side-step a telegraphed lunge (piranha hop, whale dive, charge): get out of the strip `safe_width` m wide centred on the line
    the threat is about to travel along (from threat_pos along threat_vel; if it has no velocity, along threat -> us).
    Picks the perpendicular direction (and +-30 deg variants) with the most free room on the grid (and inside the arena), holds those
    keys relative to the current camera yaw for `hold` s (blocking) and releases; blocking=False returns the keys for the caller to
    hold.  No jumping.  Returns {ok, reason, heading, lateral_before, keys}; reason 'already_clear' when we are outside the strip."""
    st = _kite_state(gc)
    if state is None:
        state = gc.state(creatures=False, npcs=False, items=False)
    pl = state.get("player") or {}
    if not pl or pl.get("dead"):
        return _fail("cannot dodge (no player / dead)")
    pos = pl["pos"]
    update_hazards(grid, state)
    cam_yaw = (pl.get("camera") or {}).get("yaw", 0.0)
    vx, vz = (threat_vel[0], threat_vel[2]) if len(threat_vel) >= 3 else (threat_vel[0], threat_vel[1])
    if math.hypot(vx, vz) < 0.3:
        vx, vz = pos[0] - threat_pos[0], pos[2] - threat_pos[2]
    n = math.hypot(vx, vz)
    if n < 1e-6:
        return _fail("no direction for the lunge line")
    ux, uz = vx / n, vz / n                                         # lunge direction
    rx, rz = uz, -ux                                                # right-hand perpendicular (world)
    lat = (pos[0] - threat_pos[0]) * rx + (pos[2] - threat_pos[2]) * rz          # signed lateral offset from the line
    if abs(lat) >= safe_width:
        return _ok(reason="already_clear", heading=None, lateral_before=lat, keys=set())
    D = clearance_map(grid)
    need = safe_width - abs(lat) + 0.6                              # lateral metres to gain
    best = None
    for side in (1, -1):
        for off in (0.0, 30.0, -30.0):
            base = math.degrees(math.atan2(rx * side, rz * side)) % 360.0
            h = (base + off * side) % 360.0
            r_ = math.radians(h)
            run = 0.0
            for m in (1.0, 2.0, 3.0, 4.0, 5.0):
                if _seg_free(grid, D, pos[0], pos[2], pos[0] + math.sin(r_) * m, pos[2] + math.cos(r_) * m, 0.6):
                    run = m
                else:
                    break
            gained = run * abs(math.cos(math.radians(off)))
            sc = min(gained, need + 1.0) + (0.3 if (lat * side > 0 or lat == 0) else 0.0) - 0.02 * abs(off)
            ex_, ez_ = pos[0] + math.sin(r_) * run, pos[2] + math.cos(r_) * run
            ixh, izh = grid.cell_of(ex_, ez_)
            if grid.inside(ixh, izh):
                sc -= 2.0 * float(grid.haz_cost[izh, ixh])
            if grid._haz_dmg_d:
                sc -= HAZ_KITE_W * _move_hazard_hp(grid, pos[0], pos[2], ex_, ez_, max(run, 1.0) / 6.0)
            if arena is not None:
                ex, ez = pos[0] + math.sin(r_) * run, pos[2] + math.cos(r_) * run
                if not arena_contains(arena, ex, ez, 0.5):
                    sc -= 1.5
            if best is None or sc > best[0]:
                best = (sc, h, run, gained)
    sc, h, run, gained = best
    if run < 1.0:
        return _fail("no room to dodge", lateral_before=lat)
    keys = _keys_for(h, cam_yaw, sprint)
    out = dict(heading=h, lateral_before=lat, keys=keys, gained=gained)
    if not blocking:
        return _ok(reason="dodge", **out)
    prev = set(st.keys.held)
    try:
        st.keys.set(keys)
        _sleep(hold)
    finally:
        st.keys.set(prev - {"shift"} if prev else set())
    st.hist.clear()
    return _ok(reason="dodged", **out)


FISH_HOP_SPEED = 18.0           # Giant Piranha AttackingFish._towardsPlayerForce (velocity added towards the player on every hop)
FISH_HOP_UP = 9.0               # Fish._jumpForce (vertical velocity added on every hop)


def fish_hop_reaches(d: float, dh: float, hit_window: float = 1.0) -> bool:
    """Would a Giant Piranha hop from ground `d` m (horizontal) away and `dh` m below the target reach the target's height?
    AttackingFish.AttackTarget: v = 18 m/s * unit(target - fish) (INCLUDING the vertical part) + 9 m/s up, then free ballistic flight (g 9.81).
    The fish 'reaches' when, at horizontal distance d, it is at most `hit_window` m below the target centre height."""
    d = max(d, 0.3)
    n = math.hypot(d, dh)
    vx = FISH_HOP_SPEED * d / n
    vy = FISH_HOP_SPEED * dh / n + FISH_HOP_UP
    t = d / max(vx, 1e-6)
    y = vy * t - 4.905 * t * t
    return y >= dh - hit_window


def find_high_ground(grid: NavGrid, near, min_height: float = 1.5, max_dist: float = 40.0, *, ring: Tuple[float, float] = (2.0, 9.0),
                     min_area: float = 1.5, top: int = 5) -> List[dict]:
    """Standable spots that stand >= `min_height` m above the walkable ground around them and that the PLAYER can reach by walking /
    jumping along grid edges from `near` (jump edges allowed, no teleport).  Ranked by height margin over the surroundings (25th
    percentile of the walkable cells in `ring` m: the ground a fish comes from), standable area (flat cells with clearance, in m^2), and how much of the surrounding
    ground has a clear line of sight to the spot's eye height (shooting line).  Each result: {pos (x, y, z), margin, area, visible,
    fish_reach (fraction of ring ground cells from which a piranha hop (fish_hop_reaches) would reach the spot), path_jumps, dist, score}.
    `fish_reach` > 0.9 means the height does NOT keep the boss off us (its 18 m/s + 9 m/s-up homing hop reaches ~10+ m ledges)."""
    nx_, nz_ = (near[0], near[2]) if len(near) >= 3 else (near[0], near[1])
    s = nearest_cell(grid, nx_, nz_, max_dist=12.0)
    if s is None:
        return []
    reach = reachable_mask(grid, (s[0], s[1]))
    D = clearance_map(grid)
    c = grid.cell
    iz, ix = np.nonzero(reach & grid.ok & (D >= 0.45))
    X = grid.x0 + ix * c
    Z = grid.z0 + iz * c
    dist = np.hypot(X - nx_, Z - nz_)
    keep = dist <= max_dist
    iz, ix, X, Z, dist = iz[keep], ix[keep], X[keep], Z[keep], dist[keep]
    if len(iz) == 0:
        return []
    allz, allx = np.nonzero(reach & grid.ok)
    AX = grid.x0 + allx * c
    AZ = grid.z0 + allz * c
    AH = grid.H[allz, allx]
    out: List[dict] = []
    Hn = np.nan_to_num(grid.H, nan=-50.0)
    for k in range(len(iz)):
        x, z, h = float(X[k]), float(Z[k]), float(grid.H[iz[k], ix[k]])
        dd = np.hypot(AX - x, AZ - z)
        m = (dd >= ring[0]) & (dd <= ring[1])
        if m.sum() < 8:
            continue
        ref = float(np.percentile(AH[m], 25))
        margin = h - ref
        if margin < min_height:
            continue
        out.append(dict(ix=int(ix[k]), iz=int(iz[k]), x=x, z=z, h=h, margin=margin, dist=float(dist[k])))
    if not out:
        return []
    # keep local maxima of margin (one spot per ~3 m)
    out.sort(key=lambda o: -o["margin"])
    picked: List[dict] = []
    for o in out:
        if all(math.hypot(o["x"] - p_["x"], o["z"] - p_["z"]) >= 3.0 for p_ in picked):
            picked.append(o)
        if len(picked) >= max(top * 3, 12):
            break
    res = []
    labels, _ = grid.components()
    for o in picked:
        # standable area: flat cells with clearance around the spot (flood fill, <= 300 cells)
        seen = {(o["ix"], o["iz"])}
        stack = [(o["ix"], o["iz"])]
        while stack and len(seen) < 300:
            cx_, cz_ = stack.pop()
            for dx, dz in DIRS[:4] + DIRS[4:8]:
                jx, jz = cx_ + dx, cz_ + dz
                if (jx, jz) in seen or not grid.inside(jx, jz):
                    continue
                if grid.ok[jz, jx] and D[jz, jx] >= 0.45 and abs(float(grid.H[jz, jx]) - o["h"]) <= 0.4 and reach[jz, jx]:
                    seen.add((jx, jz))
                    stack.append((jx, jz))
        area = len(seen) * c * c
        if area < min_area:
            continue
        # shooting line: fraction of surrounding ground cells in sight from the eye (terrain heightfield only)
        eye = o["h"] + 1.6
        dd = np.hypot(AX - o["x"], AZ - o["z"])
        m = np.where((dd >= ring[0]) & (dd <= ring[1]))[0]
        sample = m[:: max(1, len(m) // 60)]
        vis = 0
        hop = 0
        for j in sample:
            tx, tz, th = float(AX[j]), float(AZ[j]), float(AH[j]) + 0.5
            dist_ = float(dd[j])
            n = max(2, int(dist_ / (c * 0.75)))
            blocked = False
            for q in range(1, n):
                f = q / n
                ixq, izq = grid.cell_of(o["x"] + (tx - o["x"]) * f, o["z"] + (tz - o["z"]) * f)
                if grid.inside(ixq, izq) and Hn[izq, ixq] > eye + (th - eye) * f + 0.1:
                    blocked = True
                    break
            vis += 0 if blocked else 1
            hop += 1 if fish_hop_reaches(dist_, o["h"] - (th - 0.5)) else 0
        visible = vis / max(len(sample), 1)
        fish_reach = hop / max(len(sample), 1)
        # path jumps from `near`
        plan = find_path(grid, (nx_, 0.0, nz_), (o["x"], o["h"], o["z"]), smooth=False)
        jumps = plan.get("jumps", 0) if plan.get("ok") and plan.get("snap_dist", 9) < 0.8 else None
        if jumps is None:
            continue
        score = min(o["margin"], 5.0) + 0.5 * min(area, 6.0) + 2.0 * visible - 1.0 * fish_reach - 0.1 * jumps - 0.02 * o["dist"]
        res.append(dict(pos=(o["x"], o["h"], o["z"]), margin=o["margin"], area=area, visible=visible, fish_reach=fish_reach,
                        path_jumps=jumps, path_len=plan.get("length"), dist=o["dist"], score=score))
    res.sort(key=lambda r: -r["score"])
    return res[:top]


# --------------------------------------------------------------------------------------------------------------------
# debugging: render the grid + path to a PNG
# --------------------------------------------------------------------------------------------------------------------
def render_png(grid: NavGrid, out: str, plan: Optional[dict] = None, marks: Optional[Sequence[Tuple[str, Tuple[float, float, float]]]] = None,
               scale: int = 6, trail: Optional[Sequence[Tuple[float, float, float]]] = None) -> str:
    from PIL import Image, ImageDraw
    nz, nx = grid.H.shape
    img = np.zeros((nz, nx, 3), dtype=np.uint8)
    Hn = np.nan_to_num(grid.H, nan=-30.0)
    hv = np.clip((Hn - grid.water_y) / 8.0, 0, 1)
    img[..., 0] = 30 + 60 * hv
    img[..., 1] = 40 + 120 * hv
    img[..., 2] = 60
    deep = np.isnan(grid.H) | (Hn <= grid.water_y - grid.params.swim_depth)
    img[deep] = (15, 25, 70)
    img[grid.wade] = (60, 110, 170)
    solid = ~grid.ok & ~deep
    img[solid] = (90, 30, 30)
    img[grid.ok & (grid.near > 0)] = img[grid.ok & (grid.near > 0)] // 2 + np.array([60, 60, 20], dtype=np.uint8)
    jumpc = np.zeros(grid.H.shape, dtype=bool)
    for k in range(8):
        jumpc |= (grid.E[k] == JUMP)
    img[jumpc & grid.ok] = (230, 200, 40)
    img[grid.hz] = (255, 90, 0)
    big = Image.fromarray(img[::-1]).resize((nx * scale, nz * scale), Image.NEAREST)     # +z up
    dr = ImageDraw.Draw(big)

    def px(x, z):
        return ((x - grid.x0) / grid.cell + 0.5) * scale, (nz - 1 - (z - grid.z0) / grid.cell + 0.5) * scale

    if plan and plan.get("points"):
        P = [px(p[0], p[2]) for p in plan["points"]]
        dr.line(P, fill=(255, 60, 60), width=2)
        for q, kd in zip(P, plan["kinds"]):
            dr.ellipse([q[0] - 3, q[1] - 3, q[0] + 3, q[1] + 3], outline=(255, 255, 255) if kd != "jump" else (255, 255, 0))
    if trail:
        T = [px(p[0], p[2]) for p in trail]
        if len(T) > 1:
            dr.line(T, fill=(60, 255, 255), width=1)
    for name, p in (marks or []):
        q = px(p[0], p[2])
        dr.rectangle([q[0] - 3, q[1] - 3, q[0] + 3, q[1] + 3], outline=(255, 0, 255))
        dr.text((q[0] + 5, q[1] - 5), name, fill=(255, 255, 255))
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    big.save(out)
    return out


# --------------------------------------------------------------------------------------------------------------------
# Island 5 crater: shore -> rim (sprint + jump replay of the hand-walked trace; see bot/crater_route.py and docs/notes.md "v3")
# --------------------------------------------------------------------------------------------------------------------
def walk_to_crater_rim(gc, *, from_terrace: bool = False, trace=None) -> dict:
    """Island 5: carry route from the spawn / south shore (anywhere south of the lava river; eat first) to the crater rim stand point
    (-1523, 42, 296).  Sprint (Shift) + Space at the recorded take-off points; works while holding the corpse.  Returns {ok, reason, stage, pos, ...}.
    from_terrace=True: start on the cave terrace (-1478, 9.3, 293.5) instead (skips the lava-river / plank A part)."""
    from . import crater_route
    return crater_route.run(gc, trace=trace, skip_lower=from_terrace)


crater_carry_route = walk_to_crater_rim


def walk_down_from_rim(gc, **kw) -> dict:
    """Island 5: retreat from the rim to the big open plain in FRONT of the volcano (and on to the base arena (-1464,3.1,265.5)): the route backwards to the
    south-east ledge (-1505,27,266), then a sprint east down the flank onto the plain: ~13 s rim -> plain, ~17 s to the arena, 0 hp lost (measured).  Never
    uses the west / back side.  Returns {ok, reason, stage, pos, t_ledge, t_land, hp_lost}.  to_arena=False stops on the plain."""
    from . import crater_route
    return crater_route.down(gc, **kw)


# --------------------------------------------------------------------------------------------------------------------
# CLI:  python -m bot.nav build [--cell 0.5] | go X Y Z | info
# --------------------------------------------------------------------------------------------------------------------
def _main(argv=None):
    import argparse
    from .client import GameClient
    ap = argparse.ArgumentParser(description="on-island navigation (needs HTF_PORT / --port)")
    ap.add_argument("cmd", choices=["build", "go", "info", "png"])
    ap.add_argument("xyz", nargs="*", type=float)
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--cell", type=float, default=0.5)
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    gc = GameClient(port=a.port)
    if a.cmd == "build":
        g = get_grid(gc, cell=a.cell, rebuild=True)
        print(json.dumps({"island": g.island, "shape": [g.nz, g.nx], "ok_cells": int(g.ok.sum()), "meta": g.meta}))
    elif a.cmd == "info":
        print(json.dumps(island_info(gc)))
    elif a.cmd == "png":
        g = get_grid(gc, cell=a.cell)
        print(render_png(g, a.out or os.path.join(paths.WORK_DIR, "nav", "grid_island%d.png" % g.island)))
    else:
        r = nav_go_to(gc, tuple(a.xyz), cell=a.cell)
        print(json.dumps(r, default=str))


if __name__ == "__main__":
    _main()
