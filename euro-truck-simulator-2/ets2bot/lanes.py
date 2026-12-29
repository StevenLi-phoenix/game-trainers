"""Lane-level route: which lane on every road and prefab, with the lane changes and turns made
explicit (old stack).

Rules, not tuned weights:
  * keep right (Rechtsfahrgebot): on every run of road take the rightmost lane from which the rest
    of the route can still be completed;
  * a lane change needs room: signal for T_SIGNAL, then a minimum-jerk lateral move of one lane
    width with peak lateral acceleration A_LAT_LC;
  * changes to the right are made as early as possible, changes to the left as late as the room
    allows (with one change length kept spare, so it can be postponed for traffic);
  * lanes are connected by index where the lane counts agree (road lane i = prefab input lane i,
    both counted from the divider); only where they differ by the nearest lane end at the shared
    node (a local comparison - never against points further down the route).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from .mapdata import LANE_W, MapData, PathSeg, _join, _road_lanes, _snap_roads, hermite

V_TRUCK_MAX = 25.0      # m/s - EU truck speed limiter, 90 km/h (Directive 92/6/EEC)
T_SIGNAL = 3.0          # s   - signal before a lane change or turn
A_LAT_LC = 1.0          # m/s^2 - lane change peak lateral acceleration (comfortable)
TURN_DEG = 45.0         # a junction branch that changes heading by more than this is a turn


def lc_move_time(width: float = LANE_W) -> float:
    """Duration of a one-lane minimum-jerk (quintic) move: peak lateral accel = 5.77 W / T^2."""
    return math.sqrt(5.77 * width / A_LAT_LC)


def lc_move_len(v: float = V_TRUCK_MAX, width: float = LANE_W) -> float:
    return v * lc_move_time(width)


def lc_signal_len(v: float = V_TRUCK_MAX) -> float:
    return v * T_SIGNAL


def quintic(u: np.ndarray) -> np.ndarray:
    u = np.clip(u, 0.0, 1.0)
    return u ** 3 * (10.0 - 15.0 * u + 6.0 * u * u)


@dataclass
class Maneuver:
    kind: str                   # "lane_change" | "turn"
    side: str                   # "left" | "right"
    xy_start: np.ndarray        # the lateral move / junction branch starts here
    xy_end: np.ndarray          # ... and is over here (blinker off)
    from_lane: int = -1
    to_lane: int = -1
    signal_len: float = lc_signal_len()
    s_start: float = 0.0        # arclengths along the final path (set by build_lane_path)
    s_end: float = 0.0

    @property
    def s_signal(self) -> float:
        return self.s_start - self.signal_len


@dataclass
class _Unit:
    kind: str                           # "run" (consecutive roads, same lane count) | "prefab" | "other"
    ks: list = field(default_factory=list)      # item indices
    lanes: list = field(default_factory=list)   # run: per item, list of lane polylines
    cands: list = field(default_factory=list)   # prefab: (branch, world pts) from entry to exit node
    exit_rank: dict = field(default_factory=dict)  # prefab: id(branch) -> exit lane rank
    n_in: int = 1
    n_out: int = 1
    length: float = 0.0
    pf_uid: int | None = None
    uids: list = field(default_factory=list)     # run: road item uid per item

    def entry_pts(self) -> list:
        if self.kind == "run":
            return [ln[0] for ln in self.lanes[0]]
        if self.kind == "prefab":
            out = {}
            for b, w in self.cands:
                out.setdefault(b.lane, w[0])
            return [out.get(i) for i in range(self.n_in)]
        return []

    def exit_pts(self) -> list:
        if self.kind == "run":
            return [ln[-1] for ln in self.lanes[-1]]
        if self.kind == "prefab":
            out = {}
            for b, w in self.cands:
                out.setdefault(self.exit_rank[id(b)], w[-1])
            return [out.get(i) for i in range(self.n_out)]
        return []


def _polylen(p: np.ndarray) -> float:
    return float(np.sum(np.linalg.norm(np.diff(p, axis=0), axis=1))) if len(p) > 1 else 0.0


def _exit_ranks(md: MapData, pf, end_idx: int) -> dict:
    """Rank (0 = nearest the divider, i.e. leftmost) of every branch of `pf` ending at desc node
    `end_idx`, from the lateral position of its end point across the exit direction."""
    ends = [(b, w) for b, w in md.prefab_branches(pf) if b.end == end_idx and len(w) >= 2]
    if not ends:
        return {}
    t = ends[0][1][-1] - ends[0][1][-2]
    t = t / (np.linalg.norm(t) + 1e-9)
    right = np.array([-t[1], t[0]])
    ref = ends[0][1][-1]
    lat = [(float((w[-1] - ref) @ right), b) for b, w in ends]
    lat.sort(key=lambda e: e[0])
    ranks, rank, last = {}, -1, None
    for x, b in lat:
        if last is None or x - last > 1.0:     # ends less than 1 m apart: the same lane
            rank += 1
        last = x
        ranks[id(b)] = rank
    return ranks


def _connect(prev: _Unit, lane_out: int, nxt: _Unit) -> int | None:
    """Entry lane of `nxt` that exit lane `lane_out` of `prev` leads into."""
    if prev.kind == "other" or nxt.kind == "other":
        return min(lane_out, nxt.n_in - 1)
    if prev.n_out == nxt.n_in:
        return lane_out
    ex = prev.exit_pts()
    en = nxt.entry_pts()
    if lane_out >= len(ex) or ex[lane_out] is None:
        return None
    best = None
    for i, p in enumerate(en):
        if p is None:
            continue
        d = float(np.linalg.norm(p - ex[lane_out]))
        if best is None or d < best[0]:
            best = (d, i)
    return best[1] if best else None


def _units(md: MapData, steps, step: float) -> list[_Unit]:
    items = [(steps[i - 1][0], steps[i][0], steps[i][2]) for i in range(1, len(steps))]
    units: list[_Unit] = []
    for k, (a, b, it) in enumerate(items):
        if it in md.roads:
            road = md.roads[it]
            fwd = road.a == a
            n = max(1, md.lane_counts(road, fwd))
            lanes = _road_lanes(md, road, fwd, step)
            if units and units[-1].kind == "run" and units[-1].n_in == n:
                u = units[-1]
            else:
                u = _Unit("run", n_in=n, n_out=n)
                units.append(u)
            u.ks.append(k)
            u.uids.append(it)
            u.lanes.append(lanes)
            u.length += _polylen(lanes[0])
        elif it in md.prefabs:
            pf = md.prefabs[it]
            i0 = md.prefab_node_index(pf, a)
            i1 = md.prefab_node_index(pf, b)
            cands = [(br, w) for br, w in md.prefab_branches(pf) if br.start == i0 and br.end == i1]
            u = _Unit("prefab", ks=[k], cands=cands, pf_uid=it)
            if cands:
                u.exit_rank = _exit_ranks(md, pf, i1)
                ins = [br.lane for br, _ in md.prefab_branches(pf) if br.start == i0]
                u.n_in = max(ins) + 1 if ins else 1
                u.n_out = max(u.exit_rank.values()) + 1 if u.exit_rank else 1
                u.length = min(_polylen(w) for _, w in cands)
            units.append(u)
        else:
            units.append(_Unit("other", ks=[k]))
    return units


def _feasible(units: list[_Unit], move: float, signal: float) -> list[set]:
    """Backward pass: for each unit, the entry lanes from which the rest of the route can be driven."""
    F: list[set] = [set() for _ in units]
    for u_i in range(len(units) - 1, -1, -1):
        u = units[u_i]
        nxt = units[u_i + 1] if u_i + 1 < len(units) else None

        def ok_out(lane_out: int) -> bool:
            if nxt is None:
                return True
            j = _connect(u, lane_out, nxt)
            return j is not None and j in F[u_i + 1]

        if u.kind == "run":
            outs = [j for j in range(u.n_out) if ok_out(j)]
            F[u_i] = {i for i in range(u.n_in) if any(abs(i - j) * (move + signal) <= u.length for j in outs)}
            if not F[u_i]:
                F[u_i] = set(outs) or set(range(u.n_in))
        elif u.kind == "prefab":
            F[u_i] = {br.lane for br, _ in u.cands if ok_out(u.exit_rank.get(id(br), 0))}
            if not F[u_i]:
                F[u_i] = {br.lane for br, _ in u.cands} or {0}
        else:
            F[u_i] = set(range(max(u.n_in, 1))) if nxt is None else (F[u_i + 1] or {0})
    return F


def build_lane_path(md: MapData, steps, start_pts: np.ndarray | None = None, step: float = 2.0,
                    v_design: float = V_TRUCK_MAX):
    """(path, segs, maneuvers): the lane-level polyline for a routed node sequence."""
    units = _units(md, steps, step)
    move, signal = lc_move_len(v_design), lc_signal_len(v_design)
    F = _feasible(units, move, signal)
    segs: list[PathSeg] = []
    mans: list[Maneuver] = []
    prev_end = start_pts[-1] if start_pts is not None and len(start_pts) else None

    # starting lane: the entry lane of the first unit nearest to where we are
    lane = 0
    if units:
        en = units[0].entry_pts()
        if prev_end is not None and en:
            ds = [np.linalg.norm(p - prev_end) if p is not None else 1e9 for p in en]
            lane = int(np.argmin(ds))
        elif units[0].kind == "run":
            lane = units[0].n_in - 1

    for u_i, u in enumerate(units):
        nxt = units[u_i + 1] if u_i + 1 < len(units) else None
        if u.kind == "run":
            lane = min(lane, u.n_in - 1)
            outs = [j for j in range(u.n_out)
                    if nxt is None or (_connect(u, j, nxt) is not None and _connect(u, j, nxt) in F[u_i + 1])]
            reach = [j for j in outs if abs(lane - j) * (move + signal) <= u.length]
            target = max(reach) if reach else (min(outs, key=lambda j: abs(j - lane)) if outs else lane)
            segs_run, mans_run = _run_geometry(u, lane, target, move, signal)
            segs += segs_run
            mans += mans_run
            lane_out = target
        elif u.kind == "prefab":
            pick = [(br, w) for br, w in u.cands if br.lane == lane]
            good = [(br, w) for br, w in pick
                    if nxt is None or _connect(u, u.exit_rank.get(id(br), 0), nxt) in F[u_i + 1]]
            pool = good or pick or sorted(u.cands, key=lambda bw: abs(bw[0].lane - lane))
            if not pool:
                k = u.ks[0]
                a, b = steps[k][0], steps[k + 1][0]
                na, nb = md.nodes[a], md.nodes[b]
                pts = hermite((na.x, na.y), na.r if steps[k][1] == 1 else na.r + math.pi,
                              (nb.x, nb.y), nb.r if steps[k + 1][1] == 1 else nb.r + math.pi, step=step)
                segs.append(PathSeg("prefab", steps[k + 1][2], pts))
                lane_out = 0
            else:
                br, w = max(pool, key=lambda bw: u.exit_rank.get(id(bw[0]), 0))   # rightmost exit
                segs.append(PathSeg("prefab", steps[u.ks[0] + 1][2], w, list(br.semaphores)))
                lane_out = u.exit_rank.get(id(br), 0)
                t = _turn(md, u, br, w)
                if t is not None:
                    mans.append(t)
        else:
            k = u.ks[0]
            na, nb = md.nodes[steps[k][0]], md.nodes[steps[k + 1][0]]
            segs.append(PathSeg("other", steps[k + 1][2], np.array([[na.x, na.y], [nb.x, nb.y]])))
            lane_out = lane
        lane = _connect(u, lane_out, nxt) if nxt is not None else lane_out
        if lane is None:
            lane = 0
    _snap_roads(segs)
    parts = [start_pts] if start_pts is not None and len(start_pts) else []
    parts += [s.pts for s in segs]
    path = _join(parts)
    _place(path, mans)
    return path, segs, mans


def _run_geometry(u: _Unit, lane: int, target: int, move: float, signal: float):
    """Road segments of a run, moving from `lane` to `target` one lane at a time: rightward moves
    start right after their signal at the run start, leftward ones as late as leaves one spare
    change length before the run end (room to postpone for traffic)."""
    n_ch = abs(target - lane)
    d = 1 if target > lane else -1
    L = u.length
    if n_ch == 0:
        starts = []
    elif d > 0:
        starts = [signal + i * (move + signal) for i in range(n_ch)]
    else:
        last = max(signal, L - move - (move + signal))
        starts = [last - (n_ch - 1 - i) * (move + signal) for i in range(n_ch)]
        starts = [max(signal + i * (move + signal), s0) for i, s0 in enumerate(starts)]
    # squeeze into the run if it is too short (better a quick change than a missed exit)
    if starts and starts[-1] + move > L:
        sc = max(L - 1.0, 1.0) / (starts[-1] + move)
        starts = [s * sc for s in starts]
        mv = move * sc
    else:
        mv = move

    def lane_at(s: np.ndarray) -> np.ndarray:
        f = np.full(len(s), float(lane))
        for s0 in starts:
            f += d * quintic((s - s0) / mv)
        return f

    segs, mans = [], []
    s_off = 0.0
    for k_i, lanes in enumerate(u.lanes):
        base = lanes[min(lane, len(lanes) - 1)]
        seg_s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(base, axis=0), axis=1))]) + s_off
        f = lane_at(seg_s)
        lo = np.clip(np.floor(f).astype(int), 0, len(lanes) - 1)
        hi = np.clip(lo + 1, 0, len(lanes) - 1)
        fr = (f - np.floor(f))[:, None]
        m = min(len(ln) for ln in lanes)
        A = np.stack([lanes[i][j] for j, i in enumerate(lo[:m])])
        B = np.stack([lanes[i][j] for j, i in enumerate(hi[:m])])
        pts = A * (1 - fr[:m]) + B * fr[:m]
        segs.append(PathSeg("road", u.uids[k_i], pts))
        s_off = seg_s[-1]
    # maneuver anchor points: positions at the move's start / end along the run
    allp = np.concatenate([sg.pts for sg in segs])
    alls = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(allp, axis=0), axis=1))])
    for i, s0 in enumerate(starts):
        a = allp[min(int(np.searchsorted(alls, s0)), len(allp) - 1)]
        b = allp[min(int(np.searchsorted(alls, s0 + mv)), len(allp) - 1)]
        mans.append(Maneuver("lane_change", "right" if d > 0 else "left", a, b,
                             lane + d * i, lane + d * (i + 1), signal_len=signal))
    return segs, mans


def _turn(md: MapData, u: _Unit, br, w) -> Maneuver | None:
    """Signal at a junction: our branch turns by more than TURN_DEG, or leaves the straightest
    branch from the same entry lane (motorway exits, forks)."""
    if len(w) < 3:
        return None

    def heading(p, q):
        return math.atan2(q[1] - p[1], q[0] - p[0])

    h0 = heading(w[0], w[min(3, len(w) - 1)])
    h1 = heading(w[max(-4, -len(w))], w[-1])
    turn = math.degrees(math.atan2(math.sin(h1 - h0), math.cos(h1 - h0)))
    pf_branches = [(b2, w2) for b2, w2 in md.prefab_branches(md.prefabs[u.pf_uid])
                   if b2.start == br.start and b2.lane == br.lane and len(w2) >= 3]
    straight = None
    for b2, w2 in pf_branches:
        g1 = heading(w2[max(-4, -len(w2))], w2[-1])
        dev = abs(math.degrees(math.atan2(math.sin(g1 - h0), math.cos(g1 - h0))))
        if straight is None or dev < straight[0]:
            straight = (dev, b2, w2)
    side = None
    if abs(turn) > TURN_DEG:
        # x/z with z pointing "down" on the map: a positive heading change here is a right turn
        side = "right" if turn > 0 else "left"
    elif straight is not None and straight[1].end != br.end:
        w2 = straight[2]
        t = w2[-1] - w2[-2]
        t = t / (np.linalg.norm(t) + 1e-9)
        right = np.array([-t[1], t[0]])
        side = "right" if float((w[-1] - w2[-1]) @ right) > 0 else "left"
    if side is None:
        return None
    return Maneuver("turn", side, w[0], w[-1])


def _place(path: np.ndarray, mans: list[Maneuver]) -> None:
    """Arclengths of the maneuver anchors along the final path (monotonic search)."""
    if not len(path):
        return
    s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(path, axis=0), axis=1))])
    i0 = 0
    for m in mans:
        for attr in ("start", "end"):
            p = getattr(m, "xy_" + attr)
            j = i0 + int(np.argmin(np.linalg.norm(path[i0:] - p, axis=1)))
            setattr(m, "s_" + attr, float(s[j]))
            if attr == "start":
                i0 = j
