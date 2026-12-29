"""Plan a lane-level route from the truck's live pose to a company (usually the job destination).

The command only plans; nothing is driven.

    python -m ets2bot.navigate plan                   # to the job destination; writes data/route.png, route.npy
    python -m ets2bot.navigate plan COMPANY CITY      # to a company, by its map tokens
"""
from __future__ import annotations

import dataclasses
import math
import os
import sys
import time

import numpy as np

from .follow import FollowParams, resample
from .mapdata import MapData, Match, build_path, hermite, match_pose
from .shm import Bridge, s
from .vehicle import Geometry, Vehicle

ROOT = os.path.dirname(os.path.dirname(__file__))

_MD: MapData | None = None


def mapdata() -> MapData:
    global _MD
    if _MD is None:
        t0 = time.time()
        _MD = MapData.load()
        print(f"map loaded in {time.time() - t0:.1f}s: {len(_MD.nodes)} nodes {len(_MD.roads)} roads "
              f"{len(_MD.prefabs)} prefabs", flush=True)
    return _MD


class Plan:
    def __init__(self, path: np.ndarray, segs, match: Match, steps, goal: str, cost: float) -> None:
        self.path = path
        self.segs = segs
        self.match = match
        self.steps = steps
        self.goal = goal
        self.cost = cost

    @property
    def length(self) -> float:
        return float(np.sum(np.linalg.norm(np.diff(self.path, axis=0), axis=1)))


def plan_to_nodes(md: MapData, x: float, z: float, heading: float, goal_nodes: set[int], goal: str = "",
                  max_candidates: int = 6) -> Plan | None:
    cands = match_pose(md, x, z, heading)
    if not cands:
        cands = match_pose(md, x, z, heading, radius=80.0, max_angle=math.radians(80))
    best: Plan | None = None
    tried = 0
    seen = set()
    for m in cands:
        key = (m.exit_node, m.exit_dir)
        if key in seen:
            continue
        seen.add(key)
        tried += 1
        if tried > max_candidates:
            break
        if md.is_blocked(m.item, m.exit_node):
            continue
        # off the lane by more than a metre or two: merge onto it 10-25 m ahead (a lane right
        # beside us was rejected below as "sideways" and the plan took a lane item further on,
        # with a long straight connector across the verge)
        lane_pts = np.asarray(m.pts, float)
        if len(lane_pts) >= 2:
            a = heading * 2 * math.pi
            f = np.array([-math.sin(a), -math.cos(a)])
            rel = lane_pts - np.array([x, z])
            lat0 = float(np.min(np.abs(rel @ np.array([-f[1], f[0]]))))
            if lat0 > 1.5:
                need = float(np.clip(5.0 * lat0, 10.0, 25.0))
                k = np.nonzero(rel @ f >= need)[0]
                if len(k) and k[0] < len(lane_pts) - 1:
                    m = dataclasses.replace(m, pts=lane_pts[k[0]:])
        # the connector from the truck to the lane must lead forward (a lane beside / behind the
        # truck - e.g. a roundabout ring after a dead-end exit - needs a turn-around manoeuvre)
        if len(m.pts):
            a = heading * 2 * math.pi
            cv = np.asarray(m.pts[0], float) - np.array([x, z])
            dn = float(np.linalg.norm(cv))
            if dn > 2.5 and float(cv @ np.array([-math.sin(a), -math.cos(a)])) < 0.5 * dn:
                continue
        if m.exit_node in goal_nodes:
            steps = [(m.exit_node, m.exit_dir, 0)]
        else:
            steps = md.route([(m.exit_node, m.exit_dir, 0.0)], goal_nodes)
        if not steps:
            continue
        # straight-line connector from the truck to the matched lane
        start = np.vstack([[x, z], m.pts])
        path, segs = build_path(md, steps, start_pts=start)
        cost = float(np.sum(np.linalg.norm(np.diff(path, axis=0), axis=1))) + m.dist * 20.0
        if best is None or cost < best.cost:
            best = Plan(path, segs, m, steps, goal, cost)
    return best


def plan_to_company(md: MapData, t, company: str, city: str) -> Plan | None:
    items = md.company_nodes(company, city)
    if not items:
        print(f"no company item {company}@{city}")
        return None
    goal_nodes = company_goal_nodes(md, items)
    p = t.placement
    return plan_from_pose(md, p.x, p.z, p.heading, goal_nodes, f"{company}@{city}")


def company_goal_nodes(md: MapData, items, radius: float = 50.0) -> set[int]:
    """Company prefabs are often not linked into the road graph (their gate nodes only coincide
    with road nodes), so the goal is every graph node near the company's gate nodes."""
    adj = md.adjacency()
    linked = {v for lst in adj.values() for v, _, _, _ in lst} if not hasattr(md, "_linked") else md._linked
    md._linked = linked
    goal: set[int] = set()
    for it in items:
        pf = md.prefabs.get(it.prefab)
        gate_nodes = list(pf.nodes) if pf else []
        gate_nodes.append(it.node)
        for gu in gate_nodes:
            g = md.nodes.get(gu)
            if g is None:
                continue
            if gu in linked:
                goal.add(gu)
            for uid in md.items_near(g.x, g.y, radius):
                cand = []
                if uid in md.roads:
                    cand = [md.roads[uid].a, md.roads[uid].b]
                elif uid in md.prefabs:
                    cand = md.prefabs[uid].nodes
                for u in cand:
                    n = md.nodes.get(u)
                    if n and u in linked and math.hypot(n.x - g.x, n.y - g.y) <= radius:
                        goal.add(u)
    return goal


def plot_plan(plan: Plan, x: float, z: float, out: str, window: float = 400.0, md: MapData | None = None) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, axes = plt.subplots(1, 2, figsize=(16, 8))
    for ax, win in zip(axes, (window, None)):
        if md is not None and win is not None:
            for uid in md.items_near(x, z, win):
                if uid in md.roads:
                    c = md.road_center(md.roads[uid])
                    ax.plot(c[:, 0], c[:, 1], color="#bbb", lw=0.8)
                elif uid in md.prefabs:
                    for _, w in md.prefab_branches(md.prefabs[uid]):
                        ax.plot(w[:, 0], w[:, 1], color="#ddd", lw=0.6)
        ax.plot(plan.path[:, 0], plan.path[:, 1], "r-", lw=1.2)
        ax.plot([x], [z], "bo")
        ax.set_aspect("equal")
        ax.invert_yaxis()   # map y = game z (south) -> north up
        if win is not None:
            ax.set_xlim(x - win, x + win)
            ax.set_ylim(z + win, z - win)
    fig.savefig(out, dpi=110)
    plt.close(fig)


def job_target(t) -> tuple[str, str] | None:
    from .shm import parse_kv
    br_cfg = None
    try:
        br_cfg = Bridge().configs().get("job")
    except Exception:
        pass
    if br_cfg and br_cfg.get("destination.company.id"):
        return br_cfg["destination.company.id"], br_cfg["destination.city.id"]
    return None


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else "plan"
    md = mapdata()
    br = Bridge()
    t = br.read()
    tgt = job_target(t)
    if len(argv) > 2:
        tgt = (argv[1], argv[2]) if cmd == "plan" else tgt
    if not tgt:
        print("no job destination")
        return 1
    t0 = time.time()
    plan = plan_to_company(md, t, *tgt)
    if plan is None:
        print("no route")
        return 1
    p = t.placement
    print(f"route to {plan.goal}: {plan.length/1000:.1f} km, {len(plan.steps)} nodes, match={plan.match.kind}"
          f" d={plan.match.dist:.1f}m, planned in {time.time()-t0:.1f}s", flush=True)
    os.makedirs(os.path.join(ROOT, "data"), exist_ok=True)
    plot_plan(plan, p.x, p.z, os.path.join(ROOT, "data", "route.png"), md=md)
    np.save(os.path.join(ROOT, "data", "route.npy"), plan.path)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))


# ------------------------------------------------------------------ leaving a company yard
def containing_prefab(md: MapData, x: float, z: float, radius: float = 150.0):
    """Company/depot prefab whose node bbox (grown) contains the point, preferring ones without
    nav curves (yards)."""
    best = None
    for uid in md.items_near(x, z, radius):
        pf = md.prefabs.get(uid)
        if not pf:
            continue
        ns = [md.nodes[u] for u in pf.nodes if u in md.nodes]
        if len(ns) < 1:
            continue
        cx = float(np.mean([n.x for n in ns]))
        cz = float(np.mean([n.y for n in ns]))
        d = math.hypot(cx - x, cz - z)
        is_company = any(c.prefab == uid for c in md.companies)
        if not is_company:
            continue
        if best is None or d < best[0]:
            best = (d, pf)
    return best[1] if best else None


def gate_lanes(md: MapData, pf, n) -> list[tuple[np.ndarray, np.ndarray]]:
    """Exit lane start points (pos, unit dir) at gate node `n` of yard prefab `pf`, taken from the
    nav curves of whatever continues outside the gate (a connector prefab or a road)."""
    other = n.bwd if n.fwd == pf.uid else n.fwd
    out: list[tuple[np.ndarray, np.ndarray]] = []
    if other in md.prefabs and md.prefabs[other].token in md.descs:
        op = md.prefabs[other]
        i0 = md.prefab_node_index(op, n.uid)
        for b, w in md.prefab_branches(op):
            if b.start != i0 or len(w) < 3:
                continue
            k = min(len(w) - 1, 3)
            d = w[k] - w[0]
            if np.linalg.norm(d) < 1e-3:
                continue
            p0 = w[0]
            if any(np.linalg.norm(p0 - q) < 1.0 for q, _ in out):
                continue
            out.append((p0, d / np.linalg.norm(d)))
    elif other in md.roads:
        rd = md.roads[other]
        fwd = rd.a == n.uid
        lane = md.road_lane(rd, fwd, 0)
        d = lane[1] - lane[0]
        out.append((lane[0], d / np.linalg.norm(d)))
    return out


def max_curvature(p: np.ndarray) -> float:
    d1 = np.gradient(p, axis=0)
    d2 = np.gradient(d1, axis=0)
    num = np.abs(d1[:, 0] * d2[:, 1] - d1[:, 1] * d2[:, 0])
    den = np.maximum(np.linalg.norm(d1, axis=1) ** 3, 1e-9)
    k = num / den
    return float(np.max(k[2:-2])) if len(k) > 5 else float(np.max(k))


def yard_exit(md: MapData, pf, x: float, z: float, heading: float, R: float = 12.5, inset: float = 20.0,
              reverse_options=(0.0, 8.0, 15.0), R_min: float = 10.0, left_limit: float | None = None,
              right_limit: float | None = None, check_len: float = 15.0):
    """Plan leaving a yard: optional straight reverse, then a forward Dubins path onto an exit
    lane, `inset` m before the gate. Returns (path, gate_node, exit_dir, word, reverse_m) or None."""
    from .plan import dubins
    a = heading * 2 * math.pi
    fvec = np.array([-math.sin(a), -math.cos(a)])
    best = None
    for u in pf.nodes:
        n = md.nodes.get(u)
        if n is None:
            continue
        for p0, d in gate_lanes(md, pf, n):
            h_out = (math.atan2(-d[0], -d[1]) / (2 * math.pi)) % 1.0
            g = p0 - d * inset
            for rev in reverse_options:
                sx, sz = x - fvec[0] * rev, z - fvec[1] * rev
                cands = []
                try:
                    word, pts = dubins((sx, sz, heading), (float(g[0]), float(g[1]), h_out), R, step=0.5)
                    tail = np.array([g + d * k for k in np.arange(1.0, inset + 0.01, 1.0)])
                    cands.append((word, np.vstack([pts, tail])))
                except ValueError:
                    pass
                # smooth merge (Hermite) straight onto the lane, several merge points
                for back in (0.0, 6.0, 12.0):
                    q = p0 - d * back
                    ch = float(np.hypot(q[0] - sx, q[1] - sz))
                    if ch < 6.0:
                        continue
                    h = hermite((sx, sz), math.atan2(fvec[1], fvec[0]), q, math.atan2(d[1], d[0]), step=0.5)
                    tail = np.array([q + d * k for k in np.arange(1.0, back + 0.01, 1.0)]) if back > 0 else np.zeros((0, 2))
                    pth = np.vstack([h, tail]) if len(tail) else h
                    if max_curvature(pth) <= 1.0 / R_min:
                        cands.append(("H", pth))
                for word, path in cands:
                    if left_limit is not None or right_limit is not None:
                        # lateral excursion relative to the start line over the first check_len m
                        rel = path - np.array([sx, sz])
                        along = rel @ fvec
                        lat = rel @ np.array([-fvec[1], fvec[0]])   # + = right
                        m = along < check_len
                        if left_limit is not None and np.any(lat[m] < -left_limit):
                            continue
                        if right_limit is not None and np.any(lat[m] > right_limit):
                            continue
                    L = float(np.sum(np.linalg.norm(np.diff(path, axis=0), axis=1)))
                    cost = L + rev * 4.0 + (0 if rev == 0 else 15.0)
                    if best is None or cost < best[0]:
                        best = (cost, path, n.uid, md._exit_dir(n, pf.uid), word, rev)
    if best is None:
        return None
    return best[1:]


def plan_from_pose(md: MapData, x: float, z: float, heading: float, goal_nodes: set[int], goal: str = "",
                   **yard_kw) -> Plan | None:
    """Plan from anywhere: on a mapped lane -> plan_to_nodes; inside a company yard without nav
    curves -> Dubins to the best gate, then route from the gate node."""
    cands = match_pose(md, x, z, heading, radius=12.0)
    if cands:
        return plan_to_nodes(md, x, z, heading, goal_nodes, goal)
    pf = containing_prefab(md, x, z)
    if pf is None:
        return plan_to_nodes(md, x, z, heading, goal_nodes, goal)
    ex = yard_exit(md, pf, x, z, heading, **yard_kw)
    if ex is None:
        return None
    yard_path, node, d, word, rev = ex
    steps = md.route([(node, d, 0.0)], goal_nodes) if node not in goal_nodes else [(node, d, 0)]
    if not steps:
        return None
    path, segs = build_path(md, steps, start_pts=yard_path)
    m = Match("yard", pf.uid, rev, yard_path, node, d)   # dist field = metres to reverse first
    return Plan(path, segs, m, steps, goal, float(np.sum(np.linalg.norm(np.diff(path, axis=0), axis=1))))


# ------------------------------------------------------------------ rest stops
_POIS = None


def parking_pois(md: MapData) -> list[dict]:
    global _POIS
    if _POIS is None:
        import json
        with open(os.path.join(ROOT, "data", "map", "europe-pois.json"), encoding="utf-8") as f:
            pois = json.load(f)
        _POIS = [p for p in pois if p.get("icon") == "parking_ico" and p.get("itemNodeUids")]
        for p in _POIS:
            p["nodes"] = [int(u, 16) for u in p["itemNodeUids"]]
    bad = bad_rest_spots() | _tow_yards()
    return [p for p in _POIS if rest_key(p) not in bad] if bad else _POIS


def _tow_yards() -> set:
    """Company yards we had to be towed out of (quarries with unmapped rock faces): never a rest spot."""
    try:
        import json
        with open(os.path.join(ROOT, "data", "tow_yards.json"), encoding="utf-8") as f:
            return set(json.load(f))
    except Exception:
        return set()


def poi_polygon(md: MapData, poi: dict) -> np.ndarray | None:
    """World polygon of a stand-alone parking trigger (a lay-by / parking strip that is a map
    trigger item, not part of a prefab): its item nodes in order. None for prefab parkings."""
    if poi.get("prefabUid") or poi.get("fromItemType") != "trigger":
        return None
    pts = [(md.nodes[n].x, md.nodes[n].y) for n in poi.get("nodes", []) if n in md.nodes]
    return np.array(pts, float) if len(pts) >= 3 else None


BAD_REST_FILE = os.path.join(ROOT, "data", "bad_rest_spots.json")


def rest_key(p: dict) -> str:
    return str(p.get("prefabUid") or f"{p.get('x', 0):.0f},{p.get('y', 0):.0f}")


def bad_rest_spots() -> set:
    try:
        import json
        with open(BAD_REST_FILE, encoding="utf-8") as f:
            return set(json.load(f))
    except Exception:
        return set()


def mark_bad_rest_spot(p: dict) -> None:
    """A parking we could not get into (narrow gate, planner found no way in): never pick it again."""
    import json
    bad = bad_rest_spots()
    bad.add(rest_key(p))
    try:
        with open(BAD_REST_FILE, "w", encoding="utf-8") as f:
            json.dump(sorted(bad), f)
    except Exception:
        pass


_FULL_DESC: dict | None = None


def _full_desc() -> dict:
    """token -> prefab description (spawn points, trigger points; lanes and map points dropped)."""
    global _FULL_DESC
    if _FULL_DESC is None:
        import json
        with open(os.path.join(ROOT, "data", "map", "europe-prefabDescriptions.json"), encoding="utf-8") as f:
            _FULL_DESC = {d["token"]: {"spawnPoints": d.get("spawnPoints") or [],
                                       "triggerPoints": d.get("triggerPoints") or [],
                                       "path": d.get("path") or ""} for d in json.load(f)}
    return _FULL_DESC


_PPD_TRIG = None


def trigger_polygons(md: MapData, pf, action: str = "hud_parking") -> list[tuple[np.ndarray, int]]:
    """The prefab's triggers with `action` as separate world polygons (points in neighbour-ring
    order) with their flags (0x4 = partial: touching is enough; otherwise the WHOLE vehicle incl.
    trailer must be inside). From data/map/ppd_triggers.json (extracted from the game's .ppd
    files); falls back to the convex hull of the flattened trigger points."""
    global _PPD_TRIG
    if _PPD_TRIG is None:
        import json
        try:
            with open(os.path.join(ROOT, "data", "map", "ppd_triggers.json"), encoding="utf-8") as f:
                raw = json.load(f)
            _PPD_TRIG = {k.split("/", 1)[1] if "/" in k else k: v for k, v in raw.items()}
        except OSError:
            _PPD_TRIG = {}
    path = (_full_desc().get(pf.token) or {}).get("path", "")
    ent = _PPD_TRIG.get(path)
    xf = md.prefab_xform(pf)
    out: list[tuple[np.ndarray, int]] = []
    if ent:
        for pts in ent.get("triggers", {}).values():
            pts = [q for q in pts if q.get("action") == action]
            if len(pts) < 3:
                continue
            by_i = {q["i"]: q for q in pts}
            ring, prev, cur = [], None, pts[0]["i"]
            while cur in by_i and cur not in ring:
                ring.append(cur)
                nb = [n for n in by_i[cur].get("nb", []) if n in by_i and n != prev]
                prev, cur = cur, (nb[0] if nb else None)
            if len(ring) < len(pts):
                ring = [q["i"] for q in pts]
            poly = xf(np.array([[by_i[i]["x"], by_i[i]["z"]] for i in ring], float))
            out.append((poly, int(pts[0].get("flags", 0))))
        if out:
            return out
    flat = prefab_triggers(md, pf, action)
    if len(flat) >= 3:
        from scipy.spatial import ConvexHull
        out.append((flat[ConvexHull(flat).vertices], 0))
    return out


def prefab_triggers(md: MapData, pf, action: str = "hud_parking") -> np.ndarray:
    """World positions of a prefab's trigger points with the given action (e.g. the parking
    trigger where the sleep prompt is available)."""
    pts = [[q["x"], q["y"]] for q in (_full_desc().get(pf.token) or {}).get("triggerPoints") or []
           if q.get("action") == action]
    if not pts:
        return np.zeros((0, 2))
    return md.prefab_xform(pf)(np.array(pts, float))


def parking_entry_nodes(md: MapData, poi: dict) -> set[int]:
    """Prefab nodes whose internal lanes pass the parking trigger (enter there, not at the
    other end where the lanes only lead out)."""
    nodes = set(poi["nodes"])
    pf = md.prefabs.get(int(poi["prefabUid"], 16)) if poi.get("prefabUid") else None
    if pf is None:
        return nodes
    trig = prefab_triggers(md, pf, "hud_parking")
    if not len(trig):
        return nodes
    from .follow import resample as _rs
    best = {}
    for u in pf.nodes:
        try:
            i0 = md.prefab_node_index(pf, u)
        except Exception:
            continue
        for b, w in md.prefab_branches(pf):
            if b.start != i0 or len(w) < 2:
                continue
            w = _rs(np.asarray(w, float), 1.0)
            d = float(np.min(np.linalg.norm(w[:, None, :] - trig[None, :, :], axis=2)))
            best[u] = min(best.get(u, 1e9), d)
    if not best:
        return nodes
    m = min(best.values())
    good = {u for u, d in best.items() if d < m + 2.0}
    return good or nodes


def plan_to_rest(md: MapData, x: float, z: float, heading: float, toward: tuple[float, float] | None = None,
                 search_km: float = 40.0, max_tries: int = 10, **yard_kw) -> tuple[Plan, dict] | None:
    """Route to a sleep-capable parking. Ranked by straight distance, plus (if `toward` given) the
    remaining distance to the final target so we prefer stops along the way."""
    cands = []
    for p in parking_pois(md):
        if not p.get("prefabUid"):
            continue        # lay-by triggers are not route targets (their nodes are not on the graph)
        d = math.hypot(p["x"] - x, p["y"] - z)
        if d > search_km * 1000:
            continue
        score = d + (math.hypot(p["x"] - toward[0], p["y"] - toward[1]) if toward else 0.0)
        cands.append((score, d, p))
    cands.sort(key=lambda c: c[0])
    best = None
    seen = set()
    for score, d, p in cands:
        key = tuple(p["nodes"])
        if key in seen:
            continue
        seen.add(key)
        if len(seen) > max_tries:
            break
        plan = plan_from_pose(md, x, z, heading, parking_entry_nodes(md, p), "rest", **yard_kw)
        if plan is None:
            continue
        total = plan.length + (math.hypot(p["x"] - toward[0], p["y"] - toward[1]) if toward else 0.0)
        if best is None or total < best[0]:
            best = (total, plan, p)
    if best is None:
        return None
    plan, p = best[1], best[2]
    return extend_into_parking(md, plan, p), p


def plan_to_poi(md: MapData, x: float, z: float, heading: float, poi: dict, **yard_kw) -> Plan | None:
    """Re-plan to an already chosen parking (after a detour / recovery)."""
    plan = plan_from_pose(md, x, z, heading, parking_entry_nodes(md, poi), "rest", **yard_kw)
    return extend_into_parking(md, plan, poi) if plan is not None else None


def extend_into_parking(md: MapData, plan: Plan, p: dict) -> Plan:
    """Extend into the parking: follow the prefab branch from the entry node that passes closest
    to the parking trigger and stop there."""
    last_node = plan.steps[-1][0]
    pf = md.prefabs.get(int(p["prefabUid"], 16)) if p.get("prefabUid") else None
    trig = prefab_triggers(md, pf, "hud_parking") if pf is not None else np.zeros((0, 2))
    # the sleep prompt only works inside the parking trigger: aim at the trigger points
    targets = trig if len(trig) else np.array([[p["x"], p["y"]]])
    if pf is None:
        for u in md.items_near(p["x"], p["y"], 60):
            if u in md.prefabs and last_node in md.prefabs[u].nodes:
                pf = md.prefabs[u]
                break
    if pf is not None:
        i0 = md.prefab_node_index(pf, last_node)
        bestb = None
        for b, w in md.prefab_branches(pf):
            if b.start != i0:
                continue
            from .follow import resample as _rs
            w = _rs(np.asarray(w, float), 1.0) if len(w) >= 2 else w
            dd = np.min(np.linalg.norm(w[:, None, :] - targets[None, :, :], axis=2), axis=1)
            k = int(np.argmin(dd))
            if bestb is None or dd[k] < bestb[0]:
                bestb = (dd[k], w[:k + 1])
        if bestb is not None and len(bestb[1]) > 1:
            from .mapdata import _join
            plan.path = _join([plan.path, bestb[1]])
    return plan


def edges_ahead(md: MapData, plan: Plan, x: float, z: float, heading: float, ahead: float = 6.0) -> list:
    """The route edge (item, to_node) just in front of the truck (where it is blocked) and the one
    after it - a wall at an item boundary blocks both, and the far one must not be matched as a
    fresh start lane either."""
    e = edge_ahead(md, plan, x, z, heading, ahead)
    if e is None:
        return []
    out = [e]
    for k in range(len(plan.steps) - 1):
        if plan.steps[k][0] == e[1]:
            nxt = (plan.steps[k + 1][2], plan.steps[k + 1][0])
            # only a road: (prefab, exit node) would also cut the junction's other approaches
            if nxt[0] in md.roads:
                out.append(nxt)
            break
    return out


def edge_ahead(md: MapData, plan: Plan, x: float, z: float, heading: float, ahead: float = 6.0):
    """The route edge (item, to_node) just in front of the truck (where it is blocked)."""
    a = heading * 2 * math.pi
    q = np.array([x, z]) + np.array([-math.sin(a), -math.cos(a)]) * (3.0 + ahead)
    best = None
    if plan.match is not None and plan.match.kind != "yard" and len(plan.match.pts):
        d = float(np.min(np.linalg.norm(np.asarray(plan.match.pts, float) - q, axis=1)))
        best = (d, (plan.match.item, plan.match.exit_node))
    for k in range(1, len(plan.steps)):
        if k - 1 >= len(plan.segs):
            break
        pts = np.asarray(plan.segs[k - 1].pts, float)
        if not len(pts):
            continue
        d = float(np.min(np.linalg.norm(pts - q, axis=1)))
        if best is None or d < best[0]:
            best = (d, (plan.steps[k][2], plan.steps[k][0]))
    if best is None or best[0] > 15.0:
        return None
    return best[1]


def entry_nodes_toward(md: MapData, pf, targets: np.ndarray, slack: float = 5.0) -> set[int]:
    """The prefab's nodes whose internal lanes pass closest to `targets` (gas pumps, a parking
    trigger): enter there, not at the end where the lanes only lead out."""
    from .follow import resample as _rs
    targets = np.asarray(targets, float)
    best = {}
    for u in pf.nodes:
        try:
            i0 = md.prefab_node_index(pf, u)
        except Exception:
            continue
        for b, w in md.prefab_branches(pf):
            if b.start != i0 or len(w) < 2:
                continue
            w = _rs(np.asarray(w, float), 1.0)
            d = float(np.min(np.linalg.norm(w[:, None, :] - targets[None, :, :], axis=2)))
            best[u] = min(best.get(u, 1e9), d)
    if not best:
        return set(pf.nodes)
    m = min(best.values())
    return {u for u, d in best.items() if d <= m + slack}


def extend_to_targets(md: MapData, plan: Plan, pf, targets: np.ndarray) -> tuple[Plan, float]:
    """Extend the plan from its last node along the prefab branch that passes closest to one of
    `targets` and end there. Returns the plan and that closest distance (m)."""
    from .follow import resample as _rs
    from .mapdata import _join
    targets = np.asarray(targets, float)
    last_node = plan.steps[-1][0]
    try:
        i0 = md.prefab_node_index(pf, last_node)
    except Exception:
        return plan, 1e9
    bestb = None
    for b, w in md.prefab_branches(pf):
        if b.start != i0 or len(w) < 2:
            continue
        w = _rs(np.asarray(w, float), 1.0)
        dd = np.min(np.linalg.norm(w[:, None, :] - targets[None, :, :], axis=2), axis=1)
        k = int(np.argmin(dd))
        if bestb is None or dd[k] < bestb[0]:
            bestb = (float(dd[k]), w[:k + 1])
    if bestb is None or len(bestb[1]) < 2:
        return plan, 1e9
    plan.path = _join([plan.path, bestb[1]])
    return plan, bestb[0]
