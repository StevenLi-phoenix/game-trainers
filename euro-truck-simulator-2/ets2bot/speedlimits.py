"""Speed limits ahead (docs/architecture.md §2.4.3, §3.4; package P2).

Source order (decision), per item, direction and s-interval:
1. Measured (M): `nav_speed_limit` readings (`observe`), keyed by (item, direction) with the s-intervals
   over which each value was seen, persisted in `data/speed_limits.json` (the knowledge store's native
   schema, kind "speed_limits"; `ets2bot.knowledge.Knowledge` reads and writes the same file). Record value:
   {"v_limit": lowest reading (m/s), "n": readings, "dirs": {"f" | "b" | "*": [[s0, s1, v], ...]}} with
   "f" / "b" = travel along / against the item's start -> end, "*" = readings without a direction. A
   record of the old schema (v_limit only) and a reading without a position hold for the whole item at
   their lowest value (R: without a position, the item's value must not exceed the lower limit posted on
   it). A new positioned reading replaces the record over its interval.
   At a point s: the value of the interval containing s; in a gap between two intervals the lower of the
   two (the change point lies in the gap and is not known, R); outside the recorded intervals the record
   says nothing there.
2. Map data (D): prefab `trafficRule` "limit_NN" -> NN km/h on that curve; on road items the lane variant
   the sector file places on the item (`LaneGraph.road_variant`, extracted from the game archives by
   `lanegraph.extract_game_defs`, because the export keeps only the look's default variant). The variant
   token is the game's lane speed class (motorway / expressway / local_road); "" is the look's default
   lanes, whose class is the look's `lane_variant_default` or, where it has none, its lane type tokens.
   The limit is the country's `truckSpeedLimits[class]["limit"]` from europe-countries.json, or its
   `urbanLimit` inside a city `areas` rectangle ([x, x + width] x [y, y + height]: the corner convention,
   chosen from the data: 828 of 1606 company nodes fall inside under it, <= 229 under the centre or other
   corner conventions).
3. Prior: the same rule on the look's default lane tokens (`traffic_lane.road.motorway` -> motorway,
   `.expressway` -> expressway, `.local` -> localRoad), used only where the variant is not resolved: the
   road is not in the extracted sector data, its variant is no road speed class, or the class has no
   truckSpeedLimits entry. A road whose lanes carry no class token (e.g. `traffic_lane.slow_road`: the
   export has no slow_road entry) gets the lowest class limit of its country, and an item with no country
   the lowest over all countries (R: a prior must not exceed a posted limit). Each use is logged once per
   item (logger "ets2bot.speedlimits", source = "prior") and counted in `prior_uses`.

Arclength s on an item: along the road centre curve (mapdata Hermite samples) in the travel direction,
from the item's travel start node (`item_s`); a prefab's readings hold for the whole item.
Current position: always `nav_speed_limit`; the caller's (rules.make_v_allow), as are the `observe` calls.
At the truck the telemetry governs to the end of the current item or the next recorded change point
(`change_points`: the starts of the later intervals of (item, direction)). A reading that differs from the
map data / prior at its place (a different integer km/h) is recorded on the item ("disagree": [s, v, v_map,
source(, forward)], `disagreements`) and logged.
`along()` returns v_allow = min(limit, v_truck_max), v_truck_max = 90 km/h (§4.1 "truck max speed", L:
Directive 92/6/EEC as amended by 2002/85/EC; `contracts.LegalLimits.v_truck_max`).

Unit of the country table (OF34, decision rd21): km/h, except in a country whose game definition sets
`imperial_units: true` (`lanegraph.country_imperial`, D: def/country/<token>.sui; only uk in the installed
game), whose values are mph (uk 50/60/60, urban 30: the UK HGV limits in mph); without the game install
every value is read as km/h, the lower reading. Prefab `limit_NN` rules stay km/h.

Constants: 3.6 = km/h per m/s (P); 0.44704 = m/s per mph (P: 1609.344 m / 3600 s, exact). `nav_speed_limit` <= 0 means "no limit information" in the SCS
telemetry (P: SDK convention) and is not stored.
"""
from __future__ import annotations

import bisect
import json
import logging
import math
import os
from typing import Literal

import numpy as np

from .contracts import LaneRoute, LegalLimits
from .lanegraph import SPEED_CLASS, PrefabBranch, country_imperial, lane_graph, token_class

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_FILE = os.path.join(ROOT, "data", "speed_limits.json")
KMH = 3.6                                   # P: km/h per m/s
MPH = 0.44704                               # P: m/s per mph (1609.344 m / 3600 s, exact)
V_TRUCK_MAX = LegalLimits().v_truck_max     # §4.1 "truck max speed" (L)
SCHEMA = "ets2bot.knowledge/1"              # knowledge.py native schema (file shared with P8)
KIND = "speed_limits"
_ANY = "*"                                  # P: direction key of readings without a direction
_DISAGREE_KEEP = 32                         # P: memory bound of the disagreement list per item (latest kept)
_LOG = logging.getLogger("ets2bot.speedlimits")


def _key(item: int) -> str:
    return f"{item:x}"


def _dkey(forward: bool | None) -> str:
    return _ANY if forward is None else ("f" if forward else "b")


def _proj_s(poly: np.ndarray, cum: np.ndarray, pts: np.ndarray) -> np.ndarray:
    """Arclength of each point's nearest foot on a polyline (vectorised over points and segments)."""
    p = np.asarray(pts, float).reshape(-1, 2)
    if len(poly) < 2:
        return np.zeros(len(p))
    a, b = poly[:-1], poly[1:]
    ab = b - a
    L2 = np.maximum((ab * ab).sum(1), np.finfo(float).tiny)
    out = np.empty(len(p))
    for i0 in range(0, len(p), 256):                # bounded (points x segments) blocks
        q = p[i0:i0 + 256, None, :]
        u = np.clip(((q - a[None]) * ab[None]).sum(2) / L2[None], 0.0, 1.0)
        f = a[None] + u[..., None] * ab[None]
        d2 = ((q - f) ** 2).sum(2)
        j = np.argmin(d2, axis=1)
        out[i0:i0 + 256] = cum[j] + u[np.arange(len(j)), j] * np.sqrt(L2[j])
    return out


class SpeedLimits:
    """`contracts.SpeedLimits` implementation (§2.4.3 source order)."""

    def __init__(self, path: str | None = DEFAULT_FILE, knowledge=None) -> None:
        self.path = path
        self.knowledge = knowledge
        self.version = 0                     # increments on every change of the record (cache key, rd31)
        self._obs: dict[int, dict] = {}      # item -> {"v_limit", "n", "dirs": {dkey: [[s0, s1, v], ...]}}
        self._cur: tuple | None = None       # (item, dkey, interval index) of the last positioned reading
        self._road_prior: dict[int, float] = {}
        self._centres: dict[tuple[int, bool], tuple[np.ndarray, np.ndarray]] = {}
        self._span_s: dict[tuple, np.ndarray] = {}
        self.prior_uses: dict[int, int] = {}
        self._md = None                      # the MapData of the last call that passed one (for along)
        self._units: tuple = (None, {})      # (MapData, {country: m/s per table unit}): `unit` memo
        self._load()

    # ------------------------------------------------------------------ persistence
    def _load(self) -> None:
        recs = {}
        if self.knowledge is not None:
            try:
                recs = {k: {"value": v} for k, v in self.knowledge.get(KIND).items()}
            except Exception:                # unreadable store: start empty, never overwrite blindly
                recs = {}
        elif self.path and os.path.exists(self.path):
            try:
                with open(self.path, encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict) and raw.get("schema") == SCHEMA:
                    recs = raw.get("records") or {}
            except (OSError, ValueError):
                recs = {}
        for k, r in recs.items():
            try:
                v = dict(r.get("value") or {})
                vl = float(v.get("v_limit", 0))
                dirs = {}
                for dk, ivs in (v.get("dirs") or {}).items():
                    if dk in ("f", "b", _ANY):
                        dirs[dk] = sorted([float(a), float(b), float(c)] for a, b, c in ivs if float(c) > 0)
                rec = {"v_limit": vl if vl > 0 else None, "n": int(v.get("n", 1)), "dirs": dirs}
                if "dirs" not in v and vl > 0:
                    rec["whole"] = vl                  # old schema: the whole item
                elif v.get("whole"):
                    rec["whole"] = float(v["whole"])
                if v.get("disagree"):
                    rec["disagree"] = [list(x) for x in v["disagree"]][-_DISAGREE_KEEP:]
                if rec["v_limit"] is not None or dirs:
                    self._obs[int(k, 16)] = rec
            except (ValueError, TypeError, AttributeError):
                continue

    def _value(self, item: int) -> dict:
        o = self._obs[item]
        val = {"v_limit": o["v_limit"], "n": o["n"], "dirs": {k: [list(iv) for iv in v] for k, v in o["dirs"].items()}}
        if o.get("whole"):
            val["whole"] = o["whole"]
        if o.get("disagree"):
            val["disagree"] = [list(x) for x in o["disagree"]]
        return val

    def _persist(self, item: int) -> None:
        val = self._value(item)
        ev = {"log_id": "", "predicates": {"nav_speed_limit": val["v_limit"]}}
        if self.knowledge is not None:
            self.knowledge.put(KIND, _key(item), val, ev)
            return
        if not self.path:
            return
        recs = {}
        if os.path.exists(self.path):
            try:
                with open(self.path, encoding="utf-8") as f:
                    raw = json.load(f)
            except (OSError, ValueError):
                return                       # not ours to repair: leave the file as it is
            if not (isinstance(raw, dict) and raw.get("schema") == SCHEMA):
                return
            recs = raw.get("records") or {}
        rec = recs.get(_key(item)) or {"value": {}, "evidence": []}
        recs[_key(item)] = {"value": val, "evidence": list(rec.get("evidence") or [])[-1:] + [ev]}
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"schema": SCHEMA, "kind": KIND, "records": recs}, f, indent=1)
        os.replace(tmp, self.path)

    def flush(self) -> None:
        """Persist the interval the last positioned reading was extending (readings extend it in memory)."""
        if self._cur is not None:
            self._persist(self._cur[0])

    # ------------------------------------------------------------------ source 1: the record
    def observe(self, item: int, v_limit: float, *, forward: bool | None = None, s: float | None = None) -> None:
        """Record a `nav_speed_limit` reading (m/s) on `item` (direction `forward`, at item arclength `s`,
        `item_s`). s None: the reading holds for the whole item (lowest such reading kept). A positioned
        reading extends the interval of the previous reading when it continues it (same item, direction and
        value); otherwise it starts a new interval, and the interval replaces the record where it reaches.
        Persisted when an interval starts or the reading leaves the previous (item, direction)."""
        if v_limit is None or not (v_limit > 0) or not math.isfinite(v_limit):
            return
        v = float(v_limit)
        o = self._obs.setdefault(item, {"v_limit": None, "n": 0, "dirs": {}})
        o["n"] += 1
        vl0 = o["v_limit"]
        o["v_limit"] = v if o["v_limit"] is None else min(o["v_limit"], v)
        if s is None or not math.isfinite(s):
            if o.get("whole") is None or v < o["whole"]:
                o["whole"] = v
                self._disagree(o, item, forward, None, v)
                self.version += 1
                self._persist(item)
            elif o["v_limit"] != vl0:
                self.version += 1                     # the item's lowest reading fell (rd31)
            return
        s = float(s)
        dk = _dkey(forward)
        ivs = o["dirs"].setdefault(dk, [])
        cur = self._cur
        if cur is not None and cur[:2] == (item, dk) and cur[2] < len(ivs) and ivs[cur[2]][2] == v:
            iv = ivs[cur[2]]
            before = [tuple(x) for x in ivs]
            iv[0], iv[1] = min(iv[0], s), max(iv[1], s)
            self._replace(ivs, cur[2])
            self._cur = (item, dk, next(k for k, x in enumerate(ivs) if x is iv))
            if [tuple(x) for x in ivs] != before or o["v_limit"] != vl0:
                self.version += 1                     # the interval grew in place (rd31): a record change
            return
        if cur is not None and cur[0] != item:
            self._persist(cur[0])                     # the previous item's last interval is final
        iv = [s, s, v]
        ivs.append(iv)
        self._replace(ivs, len(ivs) - 1)
        self._disagree(o, item, forward, s, v)
        self._cur = (item, dk, next(k for k, x in enumerate(ivs) if x is iv))
        self.version += 1
        self._persist(item)

    def _map_md(self):
        """The MapData of the last call that passed one, else the one a built LaneGraph holds (None)."""
        if self._md is not None:
            return self._md
        from . import lanegraph as _lgm
        return next((g.md for g in _lgm._GRAPHS.values()), None)

    def _disagree(self, o: dict, item: int, forward: bool | None, s: float | None, v: float) -> None:
        """§2.4.3: a reading that differs from the map data / prior at its place (a different integer
        km/h: both sides are posted km/h values, P) is recorded on the item as [s, v, v_map, source] (s None:
        whole item) and logged. Roads only (a prefab's map data are per branch, a reading has no branch)."""
        md = self._map_md()
        if md is None or item not in md.roads:
            return
        fw = True if forward is None else bool(forward)
        vm = self.variant(md, item, fw, s)
        src = "map"
        if vm is None:
            L = float(md.roads[item].length)
            vm, src = self.prior(md, item, None if s is None else (s if fw else L - s)), "prior"
        if round(vm * KMH) == round(v * KMH):
            return
        lst = o.setdefault("disagree", [])
        lst.append([s, v, float(vm), src] + ([] if forward is None else [bool(forward)]))
        del lst[:-_DISAGREE_KEEP]
        _LOG.info("speed limit item %x dir %s s %s: telemetry %.0f km/h, %s %.0f km/h", item, _dkey(forward),
                  "-" if s is None else f"{s:.1f}", v * KMH, src, vm * KMH)

    def disagreements(self) -> dict[int, list]:
        """Recorded disagreements per item: [s, v_telemetry, v_map, source(, forward)] (m, m/s)."""
        return {k: [list(x) for x in o["disagree"]] for k, o in self._obs.items() if o.get("disagree")}

    @staticmethod
    def _replace(ivs: list, i: int) -> None:
        """Interval i replaces the others where it reaches (they are cut or dropped); sorted by s0."""
        a, b, _v = ivs[i]
        keep = [ivs[i]]
        for j, (c, d, w) in enumerate(ivs):
            if j == i:
                continue
            if d < a or c > b:
                keep.append([c, d, w])
                continue
            if c < a:
                keep.append([c, a, w])
            if d > b:
                keep.append([b, d, w])
        keep.sort(key=lambda x: (x[0], x[1]))
        ivs[:] = keep

    def measured(self, item: int) -> float | None:
        """Item-level record: the lowest reading on the item (any direction); None without one."""
        o = self._obs.get(item)
        return None if o is None else o["v_limit"]

    def _measured_at(self, item: int, forward: bool | None, s: float | None) -> float | None:
        o = self._obs.get(item)
        if o is None:
            return None
        if s is None:
            vals = [iv[2] for dk in ((_dkey(forward), _ANY) if forward is not None else o["dirs"])
                    for iv in o["dirs"].get(dk, ())]
            if o.get("whole"):
                vals.append(o["whole"])
            return min(vals) if vals else None
        for dk in ((_dkey(forward), _ANY) if forward is not None else (_ANY,)):
            ivs = o["dirs"].get(dk)
            if not ivs:
                continue
            j = bisect.bisect_right([iv[0] for iv in ivs], s) - 1
            if j >= 0 and s <= ivs[j][1]:
                return ivs[j][2]
            if 0 <= j < len(ivs) - 1:
                return min(ivs[j][2], ivs[j + 1][2])     # inside a gap between two intervals
        return o.get("whole")

    def change_points(self, item: int, forward: bool) -> list[float]:
        """Recorded change points on (item, direction): the starts of its intervals after the first (the
        value changes in the gap before each)."""
        o = self._obs.get(item)
        if o is None:
            return []
        ivs = o["dirs"].get(_dkey(forward)) or []
        return [iv[0] for iv in ivs[1:]]

    # ------------------------------------------------------------------ geometry helpers
    def _centre(self, md, road_uid: int, forward: bool) -> tuple[np.ndarray, np.ndarray]:
        key = (road_uid, forward)
        got = self._centres.get(key)
        if got is None:
            c = md.road_center(md.roads[road_uid])
            if not forward:
                c = c[::-1]
            cum = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(c, axis=0).T))])
            got = self._centres[key] = (c, cum)
        return got

    def item_s(self, md, item: int, forward: bool, xy) -> np.ndarray:
        """Item arclength s (m) of world points: the foot on the road centre curve, from the travel start."""
        c, cum = self._centre(md, item, forward)
        return _proj_s(c, cum, np.asarray(xy, float).reshape(-1, 2))

    def _road_xy(self, md, road_uid: int, forward: bool, s) -> np.ndarray:
        c, cum = self._centre(md, road_uid, forward)
        s = np.clip(np.asarray(s, float).reshape(-1), 0.0, cum[-1])
        return np.stack([np.interp(s, cum, c[:, 0]), np.interp(s, cum, c[:, 1])], axis=1)

    # ------------------------------------------------------------------ city areas
    def _areas(self, md) -> np.ndarray:
        lg = lane_graph(md)
        got = getattr(lg, "_area_box", None)
        if got is None:
            got = np.array([(ax, ay, ax + w, ay + h) for ax, ay, w, h, _c, _t in lg.city_areas],
                           float).reshape(-1, 4)
            lg._area_box = got
        return got

    def in_city(self, md, x: float, y: float) -> bool:
        A = self._areas(md)
        return bool(np.any((A[:, 0] <= x) & (x <= A[:, 2]) & (A[:, 1] <= y) & (y <= A[:, 3])))

    def _inside(self, md, p: np.ndarray) -> np.ndarray:
        p = np.asarray(p, float).reshape(-1, 2)
        A = self._areas(md)
        if not len(p) or not len(A):
            return np.zeros(len(p), bool)
        lo, hi = p.min(axis=0), p.max(axis=0)
        A = A[(A[:, 0] <= hi[0]) & (A[:, 2] >= lo[0]) & (A[:, 1] <= hi[1]) & (A[:, 3] >= lo[1])]
        if not len(A):
            return np.zeros(len(p), bool)
        return ((p[:, None, 0] >= A[None, :, 0]) & (p[:, None, 0] <= A[None, :, 2])
                & (p[:, None, 1] >= A[None, :, 1]) & (p[:, None, 1] <= A[None, :, 3])).any(axis=1)

    def _road_point(self, md, road_uid: int, s: float | None) -> tuple[float, float]:
        r = md.roads[road_uid]
        a, b = md.nodes[r.a], md.nodes[r.b]
        if s is None:
            return 0.5 * (a.x + b.x), 0.5 * (a.y + b.y)
        L = float(r.length)
        f = min(max(s / L, 0.0), 1.0) if L > 0 else 0.5
        return a.x + f * (b.x - a.x), a.y + f * (b.y - a.y)

    # ------------------------------------------------------------------ country table
    def _limits(self, md, country: int) -> dict:
        return (lane_graph(md).countries.get(country) or {}).get("truckSpeedLimits") or {}

    def unit(self, md, country: int | None) -> float:
        """m/s per unit of the country's truckSpeedLimits (OF34): MPH where the game's country definition
        sets imperial_units (`lanegraph.country_imperial`), else 1 / KMH. Memoised per country (rd31)."""
        memo_md, memo = self._units
        if memo_md is not md:
            memo = {}
            self._units = (md, memo)
        u = memo.get(country)
        if u is None:
            tok = (lane_graph(md).countries.get(country) or {}).get("token") if country else None
            u = memo[country] = MPH if tok and country_imperial().get(tok) else 1.0 / KMH
        return u

    def _lowest(self, md, country: int | None) -> float:
        lg = lane_graph(md)
        pool = [(country, self._limits(md, country))] if country else [
            (cid, c.get("truckSpeedLimits") or {}) for cid, c in lg.countries.items()]
        vals = [float(e[k]) * self.unit(md, cid) for cid, lim in pool for e in lim.values()
                for k in ("limit", "urbanLimit") if isinstance(e, dict) and e.get(k)]
        if not vals and country:
            return self._lowest(md, None)
        return min(vals)

    def _table_limit(self, md, country: int, cls: str) -> tuple[float, float] | None:
        """(rural, urban) m/s of one class from the country table; None without an entry."""
        e = self._limits(md, country).get(cls)
        if not (isinstance(e, dict) and e.get("limit")):
            return None
        f = self.unit(md, country)
        return float(e["limit"]) * f, float(e.get("urbanLimit") or e["limit"]) * f

    def _class_limit(self, md, country: int, classes: set[str], urban: bool) -> float:
        vals = []
        for c in classes:
            t = self._table_limit(md, country, c)
            if t is not None:
                vals.append(t[1] if urban else t[0])
        if not vals:
            return self._lowest(md, country or None)
        return min(vals)

    def road_classes(self, md, road_uid: int, forward: bool | None = None) -> set[str]:
        """Speed classes of the look's default truck lanes (both directions when forward is None)."""
        lg = lane_graph(md)
        out = set()
        for fw in ((True, False) if forward is None else (forward,)):
            for k in lg.truck_lanes(road_uid, fw):
                c = token_class(lg.lane_tokens(road_uid, fw)[k])
                if c:
                    out.add(c)
        return out

    # ------------------------------------------------------------------ source 2: map data
    def variant_class(self, md, road_uid: int, forward: bool) -> str | None:
        """Speed class (truckSpeedLimits key) of the road's sector-file lane variant for this direction;
        None when not resolved (road not in the sector data, a variant that is no road speed class, or
        default lanes without one class)."""
        lg = lane_graph(md)
        tok = lg.road_variant(road_uid, forward)
        if tok is None:
            return None
        if tok:
            return SPEED_CLASS.get(tok)
        look = md.roads[road_uid].look
        d = lg._x["game_looks"].get(look) or {}
        if d.get("lane_variant_default"):
            return SPEED_CLASS.get(d["lane_variant_default"])
        cls = self.road_classes(md, road_uid, forward)
        return next(iter(cls)) if len(cls) == 1 else None

    def _variant_rates(self, md, road_uid: int, forward: bool) -> tuple[float, float] | None:
        cls = self.variant_class(md, road_uid, forward)
        if cls is None:
            return None
        return self._table_limit(md, lane_graph(md).country(road_uid), cls)

    def variant(self, md, item: int, forward: bool, s: float | None = None) -> float | None:
        """Source 2 on a road item (m/s): its sector-file lane variant's class limit, urban inside a city
        area at item arclength s (the midpoint when None); None when the variant is not resolved and on
        prefab items (their map data are the limit_NN rules per branch, `branch_prior`)."""
        if item not in md.roads:
            return None
        t = self._variant_rates(md, item, forward)
        if t is None:
            return None
        if s is None:
            x, y = self._road_point(md, item, None)
            urban = self.in_city(md, x, y)
        else:
            urban = bool(self._inside(md, self._road_xy(md, item, forward, s))[0])
        return t[1] if urban else t[0]

    # ------------------------------------------------------------------ source 3: prior
    def _road_prior_at(self, md, road_uid: int, s: float | None) -> float:
        lg = lane_graph(md)
        x, y = self._road_point(md, road_uid, s)
        return self._class_limit(md, lg.country(road_uid), self.road_classes(md, road_uid), self.in_city(md, x, y))

    def prior(self, md, item: int, s: float | None = None) -> float:
        """Source 3 (m/s): the look-default prior. Road: the class of its default lane tokens, urban
        inside a city area at s (arclength from its start node a; the midpoint when None). Prefab: the
        lowest prior of the roads attached at its nodes."""
        self._md = md
        if item in md.roads:
            if s is None:
                got = self._road_prior.get(item)
                if got is None:
                    got = self._road_prior[item] = self._road_prior_at(md, item, None)
                return got
            return self._road_prior_at(md, item, s)
        if item in md.prefabs:
            vals = [self.prior(md, ru, 0.0 if nu == md.roads[ru].a else float(md.roads[ru].length))
                    for ru, nu in self._attached_roads(md, item)]
            return min(vals) if vals else self._lowest(md, lane_graph(md).country(item) or None)
        return self._lowest(md, None)

    def _log_prior(self, item: int) -> None:
        n = self.prior_uses.get(item, 0)
        self.prior_uses[item] = n + 1
        if not n:
            _LOG.info("speed limit item %x source=prior", item)

    # ------------------------------------------------------------------ the source order
    def limit(self, md, item: int, forward: bool | None = None, s: float | None = None) -> float:
        """The limit (m/s) by the §2.4.3 source order at item arclength s (item level when None: the
        lowest recorded value, else the map / prior value at the midpoint). Prefab: the record, else the
        limit carried in from the attached roads (the lowest, by this order)."""
        self._md = md
        m = self._measured_at(item, forward, s)
        if m is not None:
            return m
        if item in md.roads:
            fw = True if forward is None else forward
            v = self.variant(md, item, fw, s)
            if v is not None:
                return v
            self._log_prior(item)
            return self.prior(md, item, None if s is None else (s if fw else float(md.roads[item].length) - s))
        if item in md.prefabs:
            vals = [self._road_limit_at_node(md, ru, nu) for ru, nu in self._attached_roads(md, item)]
            if vals:
                return min(vals)
            self._log_prior(item)
            return self._lowest(md, lane_graph(md).country(item) or None)
        return self._lowest(md, None)

    def source(self, md, item: int, forward: bool, s: float) -> Literal["measured", "map", "prior"]:
        """Which source `limit` takes at (item, direction, s)."""
        if self._measured_at(item, forward, s) is not None:
            return "measured"
        if item in md.roads:
            return "map" if self._variant_rates(md, item, forward) is not None else "prior"
        if item in md.prefabs:
            srcs = [self.source(md, ru, nu == md.roads[ru].b, 0.0 if nu == md.roads[ru].a
                                else float(md.roads[ru].length)) for ru, nu in self._attached_roads(md, item)]
            return "map" if srcs and all(x != "prior" for x in srcs) else "prior"
        return "prior"

    def road_limit_along(self, md, road_uid: int, forward: bool, s: np.ndarray,
                         xy: np.ndarray | None = None) -> np.ndarray:
        """Per-point limit (m/s) by the source order at item arclengths s (travel direction), urban per
        point (at xy when given, else on the centre curve)."""
        self._md = md
        s = np.asarray(s, float).reshape(-1)
        p = self._road_xy(md, road_uid, forward, s) if xy is None else np.asarray(xy, float).reshape(-1, 2)
        inside = self._inside(md, p)
        t = self._variant_rates(md, road_uid, forward)
        if t is not None:
            v = np.where(inside, t[1], t[0])
        else:
            lg = lane_graph(md)
            cls, ctry = self.road_classes(md, road_uid), lg.country(road_uid)
            v = np.where(inside, self._class_limit(md, ctry, cls, True), self._class_limit(md, ctry, cls, False))
            if len(v):
                self._log_prior(road_uid)
        o = self._obs.get(road_uid)
        if o is not None:
            m = np.array([np.nan if (x := self._measured_at(road_uid, forward, float(q))) is None else x for q in s])
            v = np.where(np.isnan(m), v, m)
        return v

    def road_prior_along(self, md, road_uid: int, forward: bool, pts: np.ndarray) -> np.ndarray:
        """Per-point limit (m/s) along a road lane polyline by the source order (the name is kept for P3:
        LaneSpan.v_prior holds this order, §3.4); city areas tested per point."""
        p = np.asarray(pts, float).reshape(-1, 2)
        if not len(p):
            return np.zeros(0)
        return self.road_limit_along(md, road_uid, forward, self.item_s(md, road_uid, forward, p), p)

    def road_limit(self, md, road_uid: int, forward: bool) -> float:
        """Item-level limit (m/s) for route time: the length-weighted harmonic mean of the source-order
        limit, capped at v_truck_max, along the road centre curve (travel time L / v over the item)."""
        c, cum = self._centre(md, road_uid, forward)
        if cum[-1] <= 0:
            return min(self.limit(md, road_uid, forward), V_TRUCK_MAX)
        mid = 0.5 * (cum[1:] + cum[:-1])
        v = np.minimum(self.road_limit_along(md, road_uid, forward, mid, 0.5 * (c[1:] + c[:-1])), V_TRUCK_MAX)
        return float(cum[-1] / np.sum(np.diff(cum) / v))

    # ------------------------------------------------------------------ prefabs
    def _attached_roads(self, md, pf_uid: int) -> list[tuple[int, int]]:
        pf = md.prefabs[pf_uid]
        out = []
        for nu in pf.nodes:
            n = md.nodes.get(nu)
            if n is None:
                continue
            other = n.bwd if n.fwd == pf_uid else n.fwd
            if other in md.roads:
                out.append((other, nu))
        return out

    def _road_limit_at_node(self, md, road_uid: int, node_uid: int) -> float:
        """The road's limit at its end at node_uid, travelling towards that node (source order)."""
        r = md.roads[road_uid]
        fw = node_uid == r.b
        c, cum = self._centre(md, road_uid, fw)
        return float(self.road_limit_along(md, road_uid, fw, np.array([cum[-1]]))[0])

    def entry_prior(self, md, pf_uid: int, entry_node: int) -> float:
        """Limit on a prefab branch before any limit_NN (source order): the record of the prefab, else the
        limit of the road we come from at the entry node (the posted limit carries into the junction),
        else the prefab's item limit."""
        m = self._measured_at(pf_uid, None, None)
        if m is not None:
            return m
        n = md.nodes.get(entry_node)
        if n is not None:
            other = n.bwd if n.fwd == pf_uid else n.fwd
            if other in md.roads:
                return self._road_limit_at_node(md, other, entry_node)
        return self.limit(md, pf_uid)

    def branch_prior(self, md, pf_uid: int, br: PrefabBranch, s: np.ndarray) -> np.ndarray:
        """Per-arclength limit (m/s) on a prefab branch by the source order: the prefab's record, else
        limit_NN on the curves that carry it (map data), the entry limit elsewhere."""
        self._md = md
        s = np.asarray(s, float)
        m = self._measured_at(pf_uid, None, None)
        if m is not None:
            return np.full(len(s), m)
        pf = md.prefabs[pf_uid]
        v = np.full(len(s), self.entry_prior(md, pf_uid, md.prefab_node_uid(pf, br.start)))
        for rule, s0, s1 in br.rules:
            if rule.startswith("limit_") and rule[6:].isdigit():
                sel = (s >= s0) & (s <= s1)
                v[sel] = float(rule[6:]) / KMH
        return v

    def branch_limit(self, md, pf_uid: int, br: PrefabBranch) -> float:
        """Lowest limit on a branch (routing edge speed)."""
        s = np.array([0.0] + [x for _, a, b in br.rules for x in (a, b)])
        return float(np.min(self.branch_prior(md, pf_uid, br, s)))

    # ------------------------------------------------------------------ ahead of the truck
    def _span_item_s(self, md, sp) -> np.ndarray | None:
        ref = sp.ref
        c = np.asarray(sp.centre, float)
        key = (ref, float(sp.s0), len(c), float(c[0, 0]), float(c[0, 1]), float(c[-1, 0]), float(c[-1, 1]))
        got = self._span_s.get(key)
        if got is None:
            lg = lane_graph(md)
            if ref.kind == "road":
                got = self.item_s(md, ref.item, bool(ref.forward), c)
            else:
                p = lg.branch_pts(md.prefabs[ref.item], lg.branch_of(ref))
                cum = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(p, axis=0).T))])
                got = _proj_s(p, cum, c)
            if len(self._span_s) > 4096:              # P: memo bound (spans of a few routes)
                self._span_s.clear()
            self._span_s[key] = got
        return got

    def along(self, route: LaneRoute) -> tuple[np.ndarray, np.ndarray]:
        """(s, v_allow) over the route's lane spans by the §2.4.3 source order (record > map data > prior),
        capped at v_truck_max. A span whose ref is no map item (synthetic) keeps its own v_prior."""
        md = self._md
        if md is None:
            from . import lanegraph as _lgm
            md = next((g.md for g in _lgm._GRAPHS.values()), None)
        if md is None:
            from .mapdata import MapData
            md = MapData.load()
        self._md = md
        S, V = [], []
        for sp in route.spans:
            c = np.asarray(sp.centre, float)
            if not len(c):
                continue
            s = sp.s0 + np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(c, axis=0), axis=1))])
            v = None
            ref = sp.ref
            try:
                if ref.kind == "road" and ref.item in md.roads and ref.forward is not None:
                    v = self.road_limit_along(md, ref.item, bool(ref.forward), self._span_item_s(md, sp), c)
                elif ref.kind == "prefab" and ref.item in md.prefabs:
                    lg = lane_graph(md)
                    v = self.branch_prior(md, ref.item, lg.branch_of(ref), self._span_item_s(md, sp))
            except KeyError:
                v = None
            if v is None:
                v = np.asarray(sp.v_prior, float)
            S.append(s)
            V.append(np.minimum(v, V_TRUCK_MAX))
        if not S:
            return np.zeros(0), np.zeros(0)
        s = np.concatenate(S)
        v = np.concatenate(V)
        o = np.argsort(s, kind="stable")
        return s[o], v[o]


__all__ = ["SpeedLimits", "V_TRUCK_MAX", "KMH", "MPH", "DEFAULT_FILE"]
