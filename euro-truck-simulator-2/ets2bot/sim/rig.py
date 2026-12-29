"""Rig geometry and the telemetry template, both from a real snapshot of the player's rig.

`data/sim/rig_snapshot.json` holds one read-only `ets2bot.shm.Bridge().read()` (game paused on a
road): the full `Telemetry` struct as raw bytes (`raw_hex`, byte-exact, including the config dumps
that `Bridge.configs()` parses) plus a decoded copy for people to read.

Geometry used by the dynamics (all from the snapshot, SCS truck-local frame: -z forward, +x right):
  * truck steered axle  = mean z of the steerable wheels, driven axle = mean z of the others
    (the same rule as vehicle.Geometry / yard.Rig), wheelbase L = rear - front;
  * fifth wheel = truck hook_position; trailer kingpin = trailer hook_position (trailer frame),
    trailer axle = mean z of the trailer wheels, L2 = axle - kingpin;
  * wheel contact points for the paved-surface check = every wheel_pos (x, z).
Body outline (collisions, footprint metric): the SDK reports wheels, not body extents, so the body
is the legal bound of docs/architecture.md 2.3.2 (Directive 96/53/EC Annex I), anchored at the measured
kingpin, exactly as the planner's footprint:
  * width 2.55 m, 2.60 m for a conditioned trailer body (Annex I 1.2);
  * tractor front = kingpin - 4.50 m (Annex I 1.1 16.50 m articulated - 1.6 12.00 m kingpin-to-rear);
  * trailer front = kingpin - 2.04 m (front swing radius, 1.6); trailer rear = kingpin + 12.00 m (1.6);
  * tractor rear (not bounded by the law) = rear edge of the rearmost truck wheel (wheel_pos z +
    wheel_radius, measured): the chassis covers at least its wheels. With a trailer the area behind
    it is inside the trailer rectangle anyway.
"""
from __future__ import annotations

import ctypes
import json
import math
import os
from dataclasses import dataclass, field

import numpy as np

from ..shm import Telemetry

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SNAPSHOT = os.path.join(ROOT, "data", "sim", "rig_snapshot.json")
TRAFFIC_SNAPSHOT = os.path.join(ROOT, "data", "sim", "traffic_snapshot.json")
TAU = 2.0 * math.pi


def load_snapshot(path: str | None = None) -> dict:
    with open(path or SNAPSHOT, encoding="utf-8") as f:
        return json.load(f)


def template_telemetry(snap: dict) -> Telemetry:
    """The snapshot as a Telemetry struct (fresh event ring: the sim's events start at seq 0)."""
    raw = bytes.fromhex(snap["raw_hex"])
    if len(raw) != ctypes.sizeof(Telemetry):
        raise ValueError(f"snapshot is {len(raw)} bytes, Telemetry is {ctypes.sizeof(Telemetry)}")
    t = Telemetry.from_buffer_copy(raw)
    t.event_seq = 0
    ctypes.memset(ctypes.addressof(t) + Telemetry.events.offset, 0, Telemetry.events.size)
    return t


W_BODY = 2.55                       # m, Dir. 96/53/EC Annex I 1.2 (max width)
W_CONDITIONED = 2.60                # m, Annex I 1.2 (conditioned vehicles' bodies)
CONDITIONED_BODIES = ("refrigerated", "insulated")   # SCS trailer body.type tokens of conditioned bodies
TRACTOR_FRONT_FROM_KINGPIN = 4.50   # m, Annex I 1.1 (16.50 articulated) - 1.6 (12.00 kingpin to rear)
KINGPIN_TO_REAR = 12.00             # m, Annex I 1.6
TRAILER_FRONT_SWING = 2.04          # m, Annex I 1.6 (front swing radius)


def _configs(t: Telemetry) -> dict:
    from ..shm import parse_kv, s as cstr
    return {cstr(c.id): parse_kv(cstr(c.data)) for c in t.configs[: t.config_count]}


@dataclass
class Body:
    """Body rectangles in the truck frame (tractor, z) and the trailer frame (trailer, z); -z forward."""
    width: float
    tractor_front: float
    tractor_rear: float
    trailer_front: float
    trailer_rear: float
    has_trailer: bool
    body_type: str = ""

    @property
    def half_w(self) -> float:
        return self.width / 2.0


@dataclass
class RigGeometry:
    front_axle_z: float
    rear_axle_z: float
    hook_z: float                    # fifth wheel, truck frame
    has_trailer: bool
    trailer_hook_z: float            # kingpin, trailer frame
    trailer_axle_z: float            # trailer axle group centre, trailer frame
    truck_wheels: np.ndarray         # (n, 2) local (x, z)
    truck_steerable: np.ndarray      # (n,) bool
    trailer_wheels: np.ndarray       # (m, 2) local (x, z)
    body: "Body | None" = None       # legal-dimension outline (collisions, footprint)
    source: dict = field(default_factory=dict)

    @property
    def wheelbase(self) -> float:
        return self.rear_axle_z - self.front_axle_z

    @property
    def hitch_offset(self) -> float:
        """Fifth wheel behind the driven axle (m; negative = ahead of it)."""
        return self.hook_z - self.rear_axle_z

    @property
    def trailer_wheelbase(self) -> float:
        """Kingpin to trailer axle group centre."""
        return self.trailer_axle_z - self.trailer_hook_z

    @classmethod
    def from_telemetry(cls, t: Telemetry) -> "RigGeometry":
        if not (t.truck_cfg_valid and t.wheel_count):
            raise ValueError("snapshot has no valid truck configuration")
        n = int(t.wheel_count)
        wp = np.array([[t.wheel_pos[i][0], t.wheel_pos[i][2]] for i in range(n)], float)
        st = np.array([bool(t.wheel_steerable[i]) for i in range(n)])
        if not st.any() or st.all():
            raise ValueError("snapshot needs steerable and non-steerable truck wheels")
        tr = t.trailer[0]
        has_tr = bool(tr.connected and tr.cfg_valid and tr.wheel_count)
        if has_tr:
            m = int(tr.wheel_count)
            tw = np.array([[tr.wheel_pos[i][0], tr.wheel_pos[i][2]] for i in range(m)], float)
            thz, taz = float(tr.hook_position[2]), float(tw[:, 1].mean())
        else:
            tw, thz, taz = np.zeros((0, 2)), 0.0, 0.0
        cfg = _configs(t)
        body_type = cfg.get("trailer", {}).get("body.type", "") if has_tr else ""
        width = W_CONDITIONED if body_type in CONDITIONED_BODIES else W_BODY
        hook = float(t.hook_position[2])
        rad = np.array([float(t.wheel_radius[i]) for i in range(n)])
        body = Body(width=width, tractor_front=hook - TRACTOR_FRONT_FROM_KINGPIN,
                    tractor_rear=float(np.max(wp[:, 1] + rad)),
                    trailer_front=thz - TRAILER_FRONT_SWING, trailer_rear=thz + KINGPIN_TO_REAR,
                    has_trailer=has_tr, body_type=body_type)
        g = cls(front_axle_z=float(wp[st, 1].mean()), rear_axle_z=float(wp[~st, 1].mean()),
                hook_z=hook, has_trailer=has_tr, trailer_hook_z=thz, trailer_axle_z=taz,
                truck_wheels=wp, truck_steerable=st, trailer_wheels=tw, body=body)
        return g

    def describe(self) -> str:
        s = (f"wheelbase {self.wheelbase:.3f} m (steered axle z {self.front_axle_z:+.3f}, driven {self.rear_axle_z:+.3f}), "
             f"fifth wheel z {self.hook_z:+.3f} ({self.hitch_offset:+.3f} m behind the driven axle)")
        if self.has_trailer:
            s += f", trailer kingpin->axle {self.trailer_wheelbase:.3f} m"
        b = self.body
        if b is not None:
            s += (f"; body {b.width:.2f} m wide, tractor z {b.tractor_front:+.2f}..{b.tractor_rear:+.2f}"
                  + (f", trailer z {b.trailer_front:+.2f}..{b.trailer_rear:+.2f} ({b.body_type})" if b.has_trailer else ""))
        return s


def load_rig(path: str | None = None) -> tuple[dict, Telemetry, RigGeometry]:
    snap = load_snapshot(path)
    tmpl = template_telemetry(snap)
    return snap, tmpl, RigGeometry.from_telemetry(tmpl)


# ---------------------------------------------------------------------- traffic box templates
_TRAFFIC: dict | None = None


def traffic_snapshot() -> dict:
    """Real AI vehicle boxes (ETS2LA traffic block, read-only, same session as the rig snapshot)."""
    global _TRAFFIC
    if _TRAFFIC is None:
        with open(TRAFFIC_SNAPSHOT, encoding="utf-8") as f:
            _TRAFFIC = json.load(f)
    return _TRAFFIC


def vehicle_template(kind: str = "car", index: int | None = None) -> dict:
    """Box dimensions of a real AI vehicle from the traffic snapshot.

    kind "car": vehicles without trailers shorter than a tractor unit; "truck": tractor + trailer.
    Default pick = the median-length vehicle of the kind (a real record, not an average).
    Returns {"width", "height", "length", "trailers": [{"width", "height", "length", "offset"}]},
    where offset = distance from the tractor box centre back to the trailer box centre (measured
    in the same snapshot)."""
    snap = traffic_snapshot()
    from ..ets2la_mem import quat_rotate
    recs = []
    for v in snap["traffic"]:
        if kind == "truck" and v["trailers"]:
            recs.append(v)
        elif kind == "car" and not v["trailers"] and v["length"] < 5.5 and v["height"] < 2.0:
            recs.append(v)
    if not recs:
        raise ValueError(f"no {kind} in the traffic snapshot")
    recs.sort(key=lambda v: v["length"])
    v = recs[len(recs) // 2] if index is None else recs[index % len(recs)]
    out = {"width": v["width"], "height": v["height"], "length": v["length"], "trailers": [], "snapshot_id": v["id"]}
    for tr in v["trailers"]:
        f = quat_rotate((v["qw"], v["qx"], v["qy"], v["qz"]), (0.0, 0.0, -1.0))
        off = -((tr["x"] - v["x"]) * f[0] + (tr["z"] - v["z"]) * f[2])
        out["trailers"].append({"width": tr["width"], "height": tr["height"], "length": tr["length"], "offset": off})
    return out
