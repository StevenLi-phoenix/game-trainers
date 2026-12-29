"""Trip planning: before a road leg, decide where to refuel and where to take the mandatory rest,
so the truck never runs dry or past its driving-time limit (fines), with the stops along the way.

Everything comes from telemetry: the game's own remaining route (nav_distance m / nav_time s, in
game units - outside cities ~19x the world distance), fuel / capacity / average consumption (L per
game km), and rest_stop / mandatory_break (game minutes of driving left; 1.60+: 10 h driving, then
9 h rest). Stops:
  fuel  - a gas station (map POIs "gas_ico" = the pump spawn points of gas station prefabs)
  rest  - a parking POI whose parking trigger fits the rig
  fuel+rest - a gas station that also has a parking trigger, when both are due around then
Fuel economy: unless the employer pays for fuel (quick jobs), the fuel stop minimises
price x litres (country fuel prices) plus the fuel burnt on the detour.
"""
from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass

import numpy as np

from . import navigate as nv

REST_MARGIN_MIN = 50.0     # be parked with this much driving time left (finding the spot takes time)
REST_WINDOW_MIN = 150.0    # look for rest stops in the last this-many minutes before the limit
FUEL_RESERVE = 0.12        # never plan to arrive anywhere with less than this part of the tank
FUEL_MARGIN = 1.15         # consumption uncertainty (hills, load, detours)
CORRIDOR = 600.0           # world m: stops this close to the route are candidates
SCALE_DEFAULT = 17.0       # game m per world m if the nav distance is unknown
AVG_SPEED_KMH = 65.0       # game km/h for time estimates without nav_time


@dataclass
class Stop:
    kind: str                  # "fuel", "rest" or "fuel+rest"
    pf: object                 # the stop's prefab
    targets: np.ndarray        # pump positions (fuel) / parking trigger corners (rest)
    poi: dict | None           # parking poi (rest)
    s: float                   # world distance along the leg
    lateral: float             # distance from the route (world m)
    price: float | None        # EUR/L (fuel)
    why: str

    def __str__(self) -> str:
        c = self.targets.mean(axis=0)
        return (f"{self.kind} at ({c[0]:.0f},{c[1]:.0f}) {self.s / 1000:.1f} km down the leg, "
                f"{self.lateral:.0f} m off it" + (f", EUR {self.price:.2f}/L" if self.price else "")
                + f" - {self.why}")


# ------------------------------------------------------------------ data
_GAS = None
_PRICE = None


def fuel_price(x: float, z: float) -> float | None:
    """EUR/L in the country of the nearest city."""
    global _PRICE
    if _PRICE is None:
        root = os.path.join(nv.ROOT, "data", "map")
        with open(os.path.join(root, "europe-cities.json"), encoding="utf-8") as f:
            cities = json.load(f)
        with open(os.path.join(root, "europe-countries.json"), encoding="utf-8") as f:
            price = {c["token"]: c.get("fuelPrice") for c in json.load(f)}
        xy = np.array([[c["x"], c["y"]] for c in cities], float)
        _PRICE = (xy, [price.get(c.get("countryToken")) for c in cities])
    xy, pr = _PRICE
    return pr[int(np.argmin(np.hypot(xy[:, 0] - x, xy[:, 1] - z)))]


def gas_stations(md) -> list[dict]:
    """Gas station prefabs: {pf, pumps (N x 2 world), rest (has a parking trigger), price}."""
    global _GAS
    if _GAS is None:
        with open(os.path.join(nv.ROOT, "data", "map", "europe-pois.json"), encoding="utf-8") as f:
            pois = json.load(f)
        by: dict[str, list] = {}
        for q in pois:
            if q.get("icon") == "gas_ico" and q.get("prefabUid"):
                by.setdefault(q["prefabUid"], []).append((q["x"], q["y"]))
        out = []
        for u, pts in by.items():
            pf = md.prefabs.get(int(u, 16))
            if pf is None:
                continue
            out.append({"pf": pf, "pumps": np.array(pts, float), "uid": u,
                        "price": fuel_price(*pts[0])})
        _GAS = out
    return _GAS


LAYBY_LAT = 40.0            # world m: lay-by triggers this close to the route are pulled into


def _on_other_road(md, poly, path) -> bool:
    """True if a lane that is not our route runs through / along the strip: it is a parking strip
    on a service road (often behind a guardrail and fence), not a bay off our carriageway."""
    from .roadjoin import _road_lanes, point_poly_dist
    c = poly.mean(axis=0)
    path = np.asarray(path, float)
    for uid in md.items_near(float(c[0]), float(c[1]), 60.0):
        ws = []
        if uid in md.roads:
            road = md.roads[uid]
            for fw in (True, False):
                if md.lane_counts(road, fw):
                    ws += [np.asarray(w, float) for w in _road_lanes(md, road, fw)]
        elif uid in md.prefabs:
            ws = [np.asarray(w, float) for _, w in md.prefab_branches(md.prefabs[uid]) if len(w) >= 2]
        for w in ws:
            near = [q for q in w if point_poly_dist(q[None, :], poly) < 2.0]
            if not near:
                continue
            if min(float(np.min(np.linalg.norm(path - q, axis=1))) for q in near) > 4.0:
                return True
    return False


def layby_stop(md, plan, s_lim: float, rig_len: float, nearest: bool = False) -> "Stop | None":
    """The last fitting lay-by on our side of the route before `s_lim` world m (reactive rest);
    `nearest`: the first one before `s_lim` instead (rest already due: the sooner the better)."""
    path = np.asarray(plan.path, float)
    seg = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(path, axis=0), axis=1))])
    lo = np.min(path, axis=0) - LAYBY_LAT
    hi = np.max(path, axis=0) + LAYBY_LAT
    best = None
    for q in nv.parking_pois(md):
        if q.get("prefabUid") or not (lo[0] <= q["x"] <= hi[0] and lo[1] <= q["y"] <= hi[1]):
            continue
        d = np.linalg.norm(path - np.array([q["x"], q["y"]]), axis=1)
        i = int(np.argmin(d))
        if d[i] > LAYBY_LAT or seg[i] > s_lim or seg[i] < 20.0:
            continue
        poly = nv.poi_polygon(md, q)
        if poly is None or not _fits(poly, rig_len) or not _right_side(path, poly) or _on_other_road(md, poly, path):
            continue
        if best is None or (seg[i] < best[1] if nearest else seg[i] > best[1]):
            best = (q, float(seg[i]), float(d[i]), poly)
    if best is None:
        return None
    q, s, lat, poly = best
    return Stop("rest", None, poly, q, s, lat, None, f"lay-by beside the route within {s_lim / 1000:.1f} km")


def _fits(poly: np.ndarray, rig_len: float) -> bool:
    c = poly.mean(axis=0)
    _, ev = np.linalg.eigh(np.cov((poly - c).T))
    return 2.0 * float(np.max(np.abs((poly - c) @ ev[:, -1]))) >= rig_len + 1.0


def _right_side(path: np.ndarray, poly: np.ndarray) -> bool:
    """The lay-by is on our side of the road (right-hand traffic) - never cross the oncoming lanes."""
    c = poly.mean(axis=0)
    i = int(np.argmin(np.linalg.norm(path - c, axis=1)))
    a, b = path[max(i - 2, 0)], path[min(i + 2, len(path) - 1)]
    d = (b - a) / max(float(np.linalg.norm(b - a)), 1e-6)
    right = np.array([-d[1], d[0]])
    return float((c - path[i]) @ right) > 0.0


def _rest_capable(md, pf, rig_len: float) -> list:
    """The prefab's parking triggers the whole rig fits in (partial triggers always do)."""
    out = []
    for poly, flags in nv.trigger_polygons(md, pf, "hud_parking"):
        c = poly.mean(axis=0)
        _, ev = np.linalg.eigh(np.cov((poly - c).T))
        long_side = 2.0 * float(np.max(np.abs((poly - c) @ ev[:, -1])))
        if (flags & 4) or long_side >= rig_len + 1.0:
            out.append(poly)
    return out


# ------------------------------------------------------------------ planning
@dataclass
class Budget:
    scale: float               # game m per world m on this leg
    leg_km: float              # game km to the leg's end
    leg_min: float             # game minutes to the leg's end
    drive_left_min: float      # game minutes of driving before the mandatory rest
    range_km: float            # game km on the fuel above the reserve
    avg_l_km: float
    paid_by_employer: bool

    def __str__(self) -> str:
        return (f"leg {self.leg_km:.0f} km / {self.leg_min:.0f} min, driving left {self.drive_left_min:.0f} min, "
                f"fuel range {self.range_km:.0f} km at {self.avg_l_km * 100:.0f} L/100km"
                + (" (employer pays fuel)" if self.paid_by_employer else ""))


PACE_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "trip_stats.json")


def pace() -> float | None:
    """Our own measured pace (game minutes per game km). The navigation estimate assumes driving
    at the limits; the bot is slower (junction crawls, traffic, recoveries): 1.7 vs 0.94 min/km."""
    try:
        with open(PACE_FILE, encoding="utf-8") as f:
            v = float(json.load(f).get("min_per_km", 0.0))
        return v if 0.3 < v < 6.0 else None
    except Exception:
        return None


def record_pace(minutes: float, km: float) -> float | None:
    """Fold one drive (game minutes, game km) into the running pace estimate."""
    if km < 5.0 or minutes <= 0:
        return pace()
    m = minutes / km
    if not 0.3 < m < 6.0:
        return pace()
    old = pace()
    new = m if old is None else 0.6 * old + 0.4 * m
    try:
        os.makedirs(os.path.dirname(PACE_FILE), exist_ok=True)
        with open(PACE_FILE, "w", encoding="utf-8") as f:
            json.dump({"min_per_km": round(new, 4), "last": round(m, 4)}, f)
    except Exception:
        pass
    return new


DELIVERY_OVERHEAD_MIN = 45.0   # game minutes at the end of a leg: yard, marked area, dialogs
                               # (the game clock runs ~18x real time - a few real minutes of yard work)


def rest_margin(leg_min: float) -> float:
    """Driving time to keep in hand when the leg ends / we park: plenty on long legs (finding and
    entering a spot), little on a short final stretch (deliver first, rest at the next start)."""
    return min(REST_MARGIN_MIN, max(10.0, 0.3 * leg_min))


def budget(t, plan_len: float, quick_job: bool = False) -> Budget:
    k = t.nav_distance / plan_len if t.nav_distance > 100 and plan_len > 100 else SCALE_DEFAULT
    k = float(np.clip(k, 2.0, 25.0))
    leg_km = plan_len * k / 1000.0
    leg_min = t.nav_time / 60.0 if t.nav_time > 0 else leg_km / AVG_SPEED_KMH * 60.0
    pc = pace()
    if pc is not None:
        leg_min = max(leg_min, leg_km * pc)
    left = [float(x) for x in (t.rest_stop, getattr(t, "mandatory_break", t.rest_stop)) if x > -100000]
    # the game average is skewed by idling / manoeuvring (199 L/100km after a stuck yard exit): a
    # loaded rig on the road uses 30-60 L/100km; outside that, trust the measured cruise figure
    avg = t.fuel_avg_consumption if 0.25 <= t.fuel_avg_consumption <= 0.70 else 0.45
    usable = t.fuel - FUEL_RESERVE * t.fuel_capacity
    return Budget(k, leg_km, leg_min, min(left) if left else 1e9, max(0.0, usable) / (avg * FUEL_MARGIN),
                  avg, quick_job)


def _project(path: np.ndarray):
    from scipy.spatial import cKDTree
    from .follow import resample
    pts = resample(np.asarray(path, float), 20.0)
    cum = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(pts, axis=0), axis=1))])
    return cKDTree(pts), cum


def next_stop(md, t, plan, rig_len: float, quick_job: bool = False, log=print) -> Stop | None:
    """The first stop this leg needs (None if fuel and driving time last to its end)."""
    b = budget(t, plan.length, quick_job)
    log(f"trip: {b}")
    margin = rest_margin(b.leg_min)
    need_rest = b.drive_left_min - margin < b.leg_min + DELIVERY_OVERHEAD_MIN
    need_fuel = b.range_km < b.leg_km
    if not (need_rest or need_fuel):
        return None
    tree, cum = _project(plan.path)
    per_min = plan.length / max(b.leg_min, 1e-3)               # world m per game minute
    s_rest = max(0.0, (b.drive_left_min - margin) * per_min) if need_rest else math.inf
    s_fuel = b.range_km * 1000.0 / b.scale if need_fuel else math.inf
    p0 = np.array([t.placement.x, t.placement.z])

    def where(pt):
        d, i = tree.query(pt)
        return float(cum[i]), float(d)

    gas = []
    if need_fuel or need_rest:
        lo = np.min(plan.path, axis=0) - CORRIDOR
        hi = np.max(plan.path, axis=0) + CORRIDOR
        for g in gas_stations(md):
            c = g["pumps"].mean(axis=0)
            if (c < lo).any() or (c > hi).any():
                continue
            s, lat = where(c)
            if lat < CORRIDOR and s > 300.0 and np.linalg.norm(c - p0) > 300.0:
                gas.append((g, s, lat))

    # both due within the same window: one stop at a gas station with a parking trigger
    if need_rest and need_fuel:
        s_lim = min(s_rest, s_fuel)
        w = REST_WINDOW_MIN * per_min
        both = [(g, s, lat) for g, s, lat in gas if s_lim - w <= s <= s_lim and _rest_capable(md, g["pf"], rig_len)]
        if both and abs(s_rest - s_fuel) < w:
            g, s, lat = max(both, key=lambda e: e[1] - 2.0 * e[2])
            polys = _rest_capable(md, g["pf"], rig_len)
            return Stop("fuel+rest", g["pf"], g["pumps"], _parking_poi(md, g["uid"], g["pf"], polys), s, lat,
                        g["price"], f"rest due at {s_rest / 1000:.1f} km, fuel at {s_fuel / 1000:.1f} km")

    if s_rest <= s_fuel:
        st = _rest_stop(md, plan, where, s_rest, per_min, rig_len, gas)
        if st is not None:
            return st
        log("trip: no rest stop found along the leg - the reactive rest search takes over")
        if not need_fuel:
            return None
    return _fuel_stop(b, gas, s_fuel, t)


def _parking_poi(md, uid: str, pf, polys) -> dict:
    """A parking-POI-like record for a prefab (park_in_trigger needs prefabUid / x / y)."""
    c = np.mean([p.mean(axis=0) for p in polys], axis=0)
    for q in nv.parking_pois(md):
        if q.get("prefabUid") == uid:
            return q
    return {"prefabUid": uid, "x": float(c[0]), "y": float(c[1]), "nodes": list(pf.nodes)}


def _rest_stop(md, plan, where, s_rest, per_min, rig_len, gas) -> Stop | None:
    w = REST_WINDOW_MIN * per_min
    cands = []
    lo = np.min(plan.path, axis=0) - CORRIDOR
    hi = np.max(plan.path, axis=0) + CORRIDOR
    seen = set()
    laybys = []
    for q in nv.parking_pois(md):
        if not (lo[0] <= q["x"] <= hi[0] and lo[1] <= q["y"] <= hi[1]):
            continue
        uid = q.get("prefabUid")
        if not uid:
            # a lay-by / parking strip right beside the route (a map trigger item): stop on the
            # way, pull in, sleep - no detour
            key = tuple(q.get("nodes", []))
            if key in seen:
                continue
            seen.add(key)
            s, lat = where(np.array([q["x"], q["y"]]))
            if lat > LAYBY_LAT or s > s_rest or s < 300.0:
                continue
            poly = nv.poi_polygon(md, q)
            if poly is None or not _fits(poly, rig_len) or not _right_side(plan.path, poly) \
                    or _on_other_road(md, poly, plan.path):
                continue
            laybys.append((q, s, lat, poly))
            continue
        if uid in seen:
            continue
        s, lat = where(np.array([q["x"], q["y"]]))
        if lat > CORRIDOR or s > s_rest or s < 300.0:
            continue
        seen.add(uid)
        cands.append((q, s, lat))
    if laybys:
        # the latest one inside the window beats a detour to a rest area
        inwin = [e for e in laybys if e[1] >= s_rest - w]
        if inwin:
            q, s, lat, poly = max(inwin, key=lambda e: e[1])
            return Stop("rest", None, poly, q, s, lat, None,
                        f"lay-by beside the route; driving time runs out at {s_rest / 1000:.1f} km")
    # latest first (drive as long as allowed), the window first, then anything earlier
    cands.sort(key=lambda e: (not (s_rest - w <= e[1]), -(e[1] - 2.0 * e[2])))
    for q, s, lat in cands[:12]:
        pf = md.prefabs.get(int(q["prefabUid"], 16))
        if pf is None:
            continue
        polys = _rest_capable(md, pf, rig_len)
        if not polys:
            continue
        return Stop("rest", pf, np.vstack(polys), q, s, lat, None,
                    f"driving time runs out at {s_rest / 1000:.1f} km")
    return None


def _fuel_stop(b: Budget, gas, s_fuel: float, t) -> Stop | None:
    cands = [(g, s, lat) for g, s, lat in gas if s <= s_fuel]
    if not cands:
        # nothing before the planning limit: the first station we reach on (part of) the reserve
        reserve_km = FUEL_RESERVE * t.fuel_capacity / (b.avg_l_km * FUEL_MARGIN)
        s_max = s_fuel + 0.8 * reserve_km * 1000.0 / b.scale
        later = [(g, s, lat) for g, s, lat in gas if s <= s_max]
        if not later:
            return None
        g, s, lat = min(later, key=lambda e: e[1] + 3.0 * e[2])
        return Stop("fuel", g["pf"], g["pumps"], None, s, lat, g["price"],
                    f"no station before {s_fuel / 1000:.1f} km - the first one on the reserve")
    if b.paid_by_employer:
        # price does not matter: as late as the tank allows, close to the route
        g, s, lat = max(cands, key=lambda e: e[1] - 3.0 * e[2])
        why = "employer pays fuel: latest station in range"
    else:
        # fuel economy: price x litres bought + fuel burnt on the detour, preferring later stops
        # (less fuel carried) among similar costs
        def cost(e):
            g, s, lat = e
            litres = t.fuel_capacity - (t.fuel - s * b.scale / 1000.0 * b.avg_l_km)
            pr = g["price"] or 2.0
            detour_l = 2.0 * lat * b.scale / 1000.0 * b.avg_l_km
            return pr * litres + pr * detour_l - 0.002 * s
        g, s, lat = min(cands, key=cost)
        why = f"fuel lasts to {s_fuel / 1000:.1f} km; cheapest along the way"
    return Stop("fuel", g["pf"], g["pumps"], None, s, lat, g["price"], why)
