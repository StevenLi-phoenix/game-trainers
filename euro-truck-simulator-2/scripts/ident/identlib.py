"""Shared data loading for the identification scripts (scripts/ident/*.py).

* load_logs()      -> drive logs (data/logs/*.csv), split into gap-free segments
* periods()        -> which job (cargo, rig) was active when, parsed from data/run.log
* attach_grade()   -> road grade (rise/run along the direction of travel) for every log sample,
                      by matching the logged (x, z) to the map's roads, evaluated as 3D curves
                      from the node positions and rotations of the game map export (data/map,
                      docs/MAPDATA.md)

Nothing here sends input to the game. Intermediate caches go to tmp/ident/.
"""
from __future__ import annotations

import csv
import glob
import hashlib
import json
import math
import os
import re
import sys
import time
from dataclasses import dataclass, field

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
from ets2bot.paths import TMP  # noqa: E402

LOG_DIR = os.path.join(ROOT, "data", "logs")
RUN_LOG = os.path.join(ROOT, "data", "run.log")
OUT_DIR = os.path.join(ROOT, "data", "ident")
CACHE_DIR = os.path.join(TMP, "ident")
NODES_JSON = os.path.join(ROOT, "data", "map", "europe-nodes.json")
G = 9.80665  # m/s^2, standard gravity (CGPM 1901), physical constant

COLS = ["t", "x", "z", "hdg", "v", "v_t", "idx", "cte", "herr", "delta_cmd", "delta", "steer", "thr", "brk"]


@dataclass
class Segment:
    file: str
    start_epoch: float          # wall clock of the first sample (s since epoch)
    d: dict[str, np.ndarray] = field(default_factory=dict)
    period: str = "?"

    def __len__(self) -> int:
        return len(self.d["t"])


def _read_csv(path: str) -> dict[str, np.ndarray] | None:
    with open(path, newline="") as f:
        r = csv.reader(f)
        hdr = next(r, None)
        if not hdr or hdr[: len(COLS)] != COLS:
            return None
        rows = []
        for row in r:
            try:
                rows.append([float(x) for x in row[: len(COLS)]])
            except ValueError:
                continue
    if not rows:
        return None
    a = np.asarray(rows, float)
    return {c: a[:, i] for i, c in enumerate(COLS)}


def log_files() -> list[str]:
    return sorted(glob.glob(os.path.join(LOG_DIR, "*.csv")))


def load_logs(min_rows: int = 2, gap_s: float | None = None) -> list[Segment]:
    """All drive logs, split wherever the sample spacing exceeds `gap_s`.

    Default gap: 3x the median sample spacing of the file (a dropped tick or two stays inside a
    segment; anything longer, e.g. a pause or a stall of the drive loop, breaks it)."""
    out: list[Segment] = []
    for path in log_files():
        d = _read_csv(path)
        if d is None or len(d["t"]) < min_rows:
            continue
        t = d["t"]
        end_epoch = os.path.getmtime(path)
        start_epoch = end_epoch - (t[-1] - t[0])
        m = re.search(r"_(\d{6})\.csv$", path)
        if m:   # file name carries the start time of day; prefer it over the mtime estimate
            hh, mm, ss = int(m.group(1)[:2]), int(m.group(1)[2:4]), int(m.group(1)[4:])
            lt = time.localtime(end_epoch)
            st = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hh, mm, ss, 0, 0, -1))
            if abs(st - start_epoch) < 120:
                start_epoch = st
        dt = np.diff(t)
        gap = gap_s if gap_s is not None else (3.0 * float(np.median(dt)) if len(dt) else 1.0)
        cuts = np.flatnonzero((dt > gap) | (dt <= 0)) + 1
        for a, b in zip(np.r_[0, cuts], np.r_[cuts, len(t)]):
            if b - a < min_rows:
                continue
            out.append(Segment(os.path.basename(path), start_epoch + (t[a] - t[0]),
                               {k: v[a:b].copy() for k, v in d.items()}))
    return out


# ------------------------------------------------------------------ job periods (rig / cargo)
@dataclass
class Period:
    label: str
    start_s: float              # seconds of day (local), inclusive
    end_s: float
    cargo: str
    cargo_mass_kg: float | None
    cargo_mass_source: str


def _sod(hms: str) -> float:
    h, m, s = (int(x) for x in hms.split(":"))
    return h * 3600 + m * 60 + s


def periods(snapshot: dict | None = None) -> list[Period]:
    """Job periods from data/run.log. A new period starts at each "quick jobs: job active" line
    (a quick job hands out a new truck and trailer too); the first period is whatever job was
    active when the log starts. Cargo mass per period: the mode of the HUD's "<cargo> | N 吨"
    OCR readings (whole tonnes, i.e. +-500 kg), or, for the period that is still active, the
    exact `job_cargo_mass` from the telemetry snapshot."""
    lines = open(RUN_LOG, encoding="utf-8", errors="replace").read().splitlines()
    starts: list[tuple[float, str]] = [(0.0, "?")]
    taking = "?"
    tonnes: list[list[int]] = [[]]
    for ln in lines:
        m = re.match(r"(\d\d:\d\d:\d\d) (.*)", ln)
        if not m:
            continue
        ts, msg = _sod(m.group(1)), m.group(2)
        mt = re.match(r"quick jobs: taking (\S+)", msg)
        if mt:
            taking = mt.group(1)
        if msg.startswith("quick jobs: job active"):
            starts.append((ts, taking))
            tonnes.append([])
        for n in re.findall(r"\|\s*(\d+)\s*吨", msg):
            tonnes[-1].append(int(n))
    out = []
    for i, (st, cargo) in enumerate(starts):
        en = starts[i + 1][0] if i + 1 < len(starts) else 86400.0
        lab = chr(ord("A") + i)
        mass, src = None, "unknown"
        if tonnes[i]:
            vals, cnt = np.unique(tonnes[i], return_counts=True)
            mass, src = float(vals[np.argmax(cnt)]) * 1000.0, f"HUD OCR ({cnt.max()} readings, whole tonnes)"
        if i == len(starts) - 1 and snapshot and snapshot.get("job_cargo_mass"):
            mass, src = float(snapshot["job_cargo_mass"]), "telemetry job_cargo_mass (rig snapshot)"
        out.append(Period(lab, st, en, cargo, mass, src))
    return out


def label_periods(segs: list[Segment], pers: list[Period]) -> None:
    for s in segs:
        lt = time.localtime(s.start_epoch)
        sod = lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec
        for p in pers:
            if p.start_s <= sod < p.end_s:
                s.period = p.label
                break


def load_snapshot() -> dict | None:
    p = os.path.join(OUT_DIR, "rig_snapshot.json")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    return None


# ------------------------------------------------------------------ road grade from the map
def node_quats() -> dict[int, np.ndarray]:
    """uid -> rotation quaternion (w, x, y, z; game frame, y up) of every map node. The project's
    MapData keeps only the yaw; the export also has the full rotation (with the road's pitch)."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    st = os.stat(NODES_JSON)
    cache = os.path.join(CACHE_DIR, f"node_quats_{st.st_size}_{int(st.st_mtime)}.npz")
    if not os.path.exists(cache):
        with open(NODES_JSON, encoding="utf-8") as f:
            nodes = json.load(f)
        uid = np.array([int(n["uid"], 16) for n in nodes], dtype=np.uint64)
        q = np.array([n.get("rotationQuat") or [1.0, 0.0, 0.0, 0.0] for n in nodes], float)
        np.savez(cache, uid=uid, q=q)
    z = np.load(cache)
    return dict(zip(z["uid"].tolist(), z["q"]))


def node_dir3(q: np.ndarray) -> np.ndarray:
    """Unit travel direction of a node in game (x, y, z): the local forward axis (0, 0, -1)
    rotated by the node quaternion (w, x, y, z)."""
    w, u = q[0], np.asarray(q[1:], float)
    v = np.array([0.0, 0.0, -1.0])
    c = np.cross(u, v)
    d = v + 2.0 * w * c + 2.0 * np.cross(u, c)
    return d / max(float(np.linalg.norm(d)), 1e-12)


class RoadIndex:
    """Road centre lines as 3D cubic Hermite curves between their two nodes (node position incl.
    height, node direction incl. pitch from the rotation quaternion, tangent length = 3D chord),
    with a spatial lookup. Checked against the live truck: height within 1 cm of the telemetry
    placement y (data/ident/rig_snapshot.json, map_check)."""

    STEP = 2.0  # m between centre-line vertices (nearest-vertex error <= 1 m)

    def __init__(self) -> None:
        from ets2bot.mapdata import LANE_W, MapData
        self.md = MapData.load()
        self.q = node_quats()
        self.lane_w = LANE_W
        self._cache: dict[int, tuple] = {}

    def _road(self, uid: int):
        c = self._cache.get(uid)
        if c is None:
            md = self.md
            r = md.roads[uid]
            a, b = md.nodes.get(r.a), md.nodes.get(r.b)
            qa, qb = self.q.get(r.a), self.q.get(r.b)
            if a is None or b is None or qa is None or qb is None:
                c = ()
            else:
                Pa = np.array([a.x, a.h, a.y])     # game (x, height, z)
                Pb = np.array([b.x, b.h, b.y])
                Lc = float(np.linalg.norm(Pb - Pa))
                n = max(2, int(math.ceil(Lc / self.STEP)) + 1)
                t = np.linspace(0.0, 1.0, n)[:, None]
                da, db = node_dir3(qa), node_dir3(qb)
                P = ((2 * t**3 - 3 * t**2 + 1) * Pa + (t**3 - 2 * t**2 + t) * Lc * da
                     + (-2 * t**3 + 3 * t**2) * Pb + (t**3 - t**2) * Lc * db)
                dP = ((6 * t**2 - 6 * t) * Pa + (3 * t**2 - 4 * t + 1) * Lc * da
                      + (-6 * t**2 + 6 * t) * Pb + (3 * t**2 - 2 * t) * Lc * db)
                plan = np.maximum(np.hypot(dP[:, 0], dP[:, 2]), 1e-9)
                grade = dP[:, 1] / plan                     # dh/ds along a -> b
                tang = dP[:, [0, 2]] / plan[:, None]
                lk = md.looks.get(r.look)
                nl = max(len(lk.left), len(lk.right)) if lk else 1
                off = lk.offset if lk else 0.0
                half_w = 0.5 * off + max(nl, 1) * self.lane_w      # road surface half width
                c = (P[:, [0, 2]].copy(), P[:, 1].copy(), grade, tang, half_w)
            self._cache[uid] = c
        return c

    def match(self, x: float, z: float, fwd: np.ndarray):
        """Candidates (dist, height, grade_along_fwd, uid) of roads whose surface contains (x, z)
        and that run parallel to the travel direction (|cos| > cos 25 deg)."""
        out = []
        for uid in self.md.items_near(x, z, 32.0):
            if uid not in self.md.roads:
                continue
            c = self._road(uid)
            if not c:
                continue
            pts, hh, gg, tang, half_w = c
            d2 = (pts[:, 0] - x) ** 2 + (pts[:, 1] - z) ** 2
            i = int(np.argmin(d2))
            d = math.sqrt(d2[i])
            if d > half_w:
                continue
            al = float(tang[i] @ fwd)
            if abs(al) < math.cos(math.radians(25.0)):
                continue
            out.append((d, float(hh[i]), math.copysign(1.0, al) * float(gg[i]), uid))
        return out


def _cache_key(segs: list[Segment]) -> str:
    h = hashlib.sha1()
    for s in segs:
        h.update(f"{s.file}:{s.start_epoch:.1f}:{len(s)}".encode())
    if os.path.exists(NODES_JSON):
        h.update(f"{os.path.getsize(NODES_JSON)}:{os.path.getmtime(NODES_JSON):.0f}".encode())
    h.update(b"grade-v5-hermite3d")
    return h.hexdigest()[:16]


def attach_grade(segs: list[Segment], spacing_m: float = 2.0, verbose: bool = True) -> None:
    """Adds d['grade'] (rise/run along travel, NaN where unknown), d['h_map'] and d['gq'] (grade
    quality: 1 = sample on a matched road, 2 = interpolated across an unmatched stretch, 0 = none).

    The trajectory is resampled every `spacing_m` metres of travel (the map vertex spacing, so no
    information is skipped) and each point is matched to the road it is on. Where several roads
    qualify (parallel carriageways, ramps), the one whose height continues the previous match is
    taken. Unmatched stretches (prefab junctions, yards) get the chord grade between the matched
    heights on either side."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    key = _cache_key(segs)
    cache = os.path.join(CACHE_DIR, f"grade_{key}.npz")
    if os.path.exists(cache):
        z = np.load(cache, allow_pickle=False)
        for i, s in enumerate(segs):
            s.d["grade"], s.d["h_map"], s.d["gq"] = z[f"g{i}"], z[f"h{i}"], z[f"q{i}"]
        return
    ri = RoadIndex()
    t0 = time.time()
    store = {}
    for k, sg in enumerate(segs):
        d = sg.d
        n = len(sg)
        x, z, hdg = d["x"], d["z"], d["hdg"]
        sx = np.r_[0.0, np.cumsum(np.hypot(np.diff(x), np.diff(z)))]
        grade = np.full(n, np.nan)
        hmap = np.full(n, np.nan)
        gq = np.zeros(n, np.int8)
        if sx[-1] >= spacing_m:
            marks = np.searchsorted(sx, np.arange(0.0, sx[-1], spacing_m))
            marks = np.unique(np.clip(marks, 0, n - 1))
            hs, gs, ss = [], [], []
            h_prev = None
            for i in marks:
                a = hdg[i] * 2.0 * math.pi
                fwd = np.array([-math.sin(a), -math.cos(a)])
                if d["v"][i] < 0:
                    fwd = -fwd
                cands = ri.match(x[i], z[i], fwd)
                if not cands:
                    continue
                if h_prev is not None and len(cands) > 1:
                    c = min(cands, key=lambda c: abs(c[1] - h_prev))
                else:
                    c = min(cands, key=lambda c: c[0])
                h_prev = c[1]
                hs.append(c[1]); gs.append(c[2]); ss.append(sx[i])
            if hs:
                ss_a, hs_a, gs_a = np.array(ss), np.array(hs), np.array(gs)
                if len(ss_a) > 1:
                    j = np.clip(np.searchsorted(ss_a, sx), 1, len(ss_a) - 1)
                    near = np.where(np.abs(sx - ss_a[j - 1]) <= np.abs(sx - ss_a[j]), j - 1, j)
                else:
                    near = np.zeros(n, int)
                on = np.abs(sx - ss_a[near]) <= spacing_m
                gi = np.interp(sx, ss_a, gs_a)       # grade is smooth along a road
                grade[on] = gi[on]
                gq[on] = 1
                hmap = np.interp(sx, ss_a, hs_a, left=np.nan, right=np.nan)
                if len(ss_a) > 1:   # gaps: chord grade between matched heights on either side
                    inside = (~on) & (sx > ss_a[0]) & (sx < ss_a[-1])
                    jj = np.clip(np.searchsorted(ss_a, sx[inside]), 1, len(ss_a) - 1)
                    ds = ss_a[jj] - ss_a[jj - 1]
                    grade[inside] = (hs_a[jj] - hs_a[jj - 1]) / np.maximum(ds, 1e-6)
                    gq[inside] = 2
        d["grade"], d["h_map"], d["gq"] = grade, hmap, gq
        store[f"g{k}"], store[f"h{k}"], store[f"q{k}"] = grade, hmap, gq
        if verbose and (k % 50 == 0):
            print(f"  grade: segment {k + 1}/{len(segs)}  ({time.time() - t0:.0f} s)", flush=True)
    np.savez_compressed(cache, **store)


# ------------------------------------------------------------------ small numeric helpers
def local_slope(t: np.ndarray, y: np.ndarray, half: int) -> np.ndarray:
    """Centred least-squares slope of y(t) over 2*half+1 samples (NaN near the ends)."""
    n = len(t)
    out = np.full(n, np.nan)
    if n < 2 * half + 1:
        return out
    w = 2 * half + 1
    from numpy.lib.stride_tricks import sliding_window_view as swv
    T = swv(t, w)
    Y = swv(y, w)
    Tm = T.mean(1, keepdims=True)
    Ym = Y.mean(1, keepdims=True)
    num = ((T - Tm) * (Y - Ym)).sum(1)
    den = ((T - Tm) ** 2).sum(1)
    out[half:n - half] = num / np.maximum(den, 1e-12)
    return out


def centred_mean(y: np.ndarray, half: int) -> np.ndarray:
    """Centred moving average over 2*half+1 samples (NaN near the ends)."""
    n = len(y)
    out = np.full(n, np.nan)
    if half <= 0:
        return y.astype(float).copy()
    if n < 2 * half + 1:
        return out
    c = np.r_[0.0, np.cumsum(y)]
    w = 2 * half + 1
    out[half:n - half] = (c[w:] - c[:-w]) / w
    return out


def delayed(t: np.ndarray, u: np.ndarray, delay: float) -> np.ndarray:
    """u(t - delay), zero-order hold (the logged command is held until the next tick)."""
    if delay <= 0:
        return u.astype(float).copy()
    idx = np.searchsorted(t, t - delay, side="right") - 1
    out = u[np.clip(idx, 0, None)].astype(float)
    out[idx < 0] = np.nan
    return out


def lag1(t: np.ndarray, u: np.ndarray, tau: float) -> np.ndarray:
    """First-order lag tau*y' = u - y (exact discretisation for a held input), y0 = u0."""
    if tau <= 0:
        return u.astype(float).copy()
    u = np.where(np.isfinite(u), u, 0.0)
    a = 1.0 - np.exp(-np.diff(t) / tau)
    y = np.empty(len(u))
    acc = float(u[0])
    y[0] = acc
    ul = u.tolist()
    al = a.tolist()
    for i in range(1, len(ul)):
        acc += al[i - 1] * (ul[i - 1] - acc)
        y[i] = acc
    return y


def write_json(name: str, obj: dict) -> str:
    os.makedirs(OUT_DIR, exist_ok=True)
    p = os.path.join(OUT_DIR, name)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=1, ensure_ascii=False, default=_np_default)
        f.write("\n")
    return p


def _np_default(o):
    if isinstance(o, np.floating):
        return float(o)
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, np.ndarray):
        return o.tolist()
    raise TypeError(type(o))


def rel(path: str) -> str:
    return os.path.relpath(path, ROOT).replace("\\", "/")


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def provenance(script_paths: list[str], log_names: list[str], map_inputs: bool = True) -> dict:
    """architecture.md 5: the json records the data and code it came from. There are no commits in this
    tree, so the code is identified by the sha256 of each script; the data by the sha256 of each
    drive log (combined digest over the sorted (name, digest) pairs) and of the map inputs."""
    logs = {}
    for n in sorted(set(log_names)):
        p = os.path.join(LOG_DIR, n)
        if os.path.exists(p):
            logs[n] = sha256_file(p)
    comb = hashlib.sha256("".join(f"{k}:{v};" for k, v in logs.items()).encode()).hexdigest()
    out = {"scripts": {rel(p): sha256_file(p) for p in script_paths if os.path.exists(p)},
           "logs_sha256": comb, "logs": {k: v[:16] for k, v in logs.items()}}
    for extra in (RUN_LOG, os.path.join(OUT_DIR, "rig_snapshot.json")):
        if os.path.exists(extra):
            out.setdefault("inputs", {})[rel(extra)] = sha256_file(extra)
    if map_inputs:
        for mp in (NODES_JSON, os.path.join(os.path.dirname(NODES_JSON), "ets2bot-cache.pkl")):
            if os.path.exists(mp):
                out.setdefault("inputs", {})[rel(mp)] = sha256_file(mp)
    return out
