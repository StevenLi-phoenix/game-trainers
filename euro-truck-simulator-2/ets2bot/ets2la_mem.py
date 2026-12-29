"""Read-only client for the shared-memory blocks published by the ETS2LA game plugin.

Plugin: https://github.com/ETS2LA/plugin (MIT), built from commit 8a78f15 (see docs/ETS2LA_PLUGIN.md).
Layouts are byte-exact mirrors of `src/core.hpp` (all structs are `#pragma pack(1)`, little endian).

Usage:
    from ets2bot.ets2la_mem import ETS2LA
    with ETS2LA() as mem:
        if mem.is_loaded():
            for v in mem.traffic():          # <= 40 nearest vehicles, nearest first
                print(v.id, v.position, v.speed, v.heading, len(v.trailers))
            lights = mem.semaphores()        # <= 40 nearest traffic lights / gates
            route = mem.route()              # GPS route: [RouteItem(uid, distance, time), ...]
    python -m ets2bot.ets2la_mem             # prints a summary; exit code 1 if the plugin isn't loaded

This module never creates and never writes any mapping: it uses OpenFileMappingW + FILE_MAP_READ only,
and it does not touch `Local\\ETS2LAPluginInput` (the plugin's steering/throttle override input).

Coordinate conventions (from the plugin source, checked against the SCS SDK):
  * World frame = SCS SDK world frame (`truck.world.placement`): +X east, +Y up, +Z south, metres.
    The plugin sorts objects by distance to the SDK `truck.world.placement` position using the same
    absolute coordinates, so they are directly comparable with SDK telemetry.
  * The game stores placements as sector-relative `pos` plus int16 sector indices `cx, cz`;
    absolute = (cx * 512 + pos.x, pos.y, cz * 512 + pos.z)  (prism::placement_t::to_global_position).
  * Traffic and parked vehicles (and their trailers): position is ABSOLUTE and is the centre of the
    object's axis-aligned model box (aabox) rotated into the world - not the model origin that
    `truck.world.placement` reports for the player truck. width = box X extent, height = Y, length = Z.
  * Semaphores and the camera: position is SECTOR-RELATIVE (raw `pos`) plus cx/cz. Use `.world_position`.
    Semaphore position is the semaphore actor's model origin.
  * Camera block's truck_* fields: ABSOLUTE player-truck aabox centre, interpolated to the render frame.
  * Rotations are unit quaternions (w, x, y, z) mapping object-local to world (standard q*v*q^-1).
    Object-local forward is -Z, right is +X, up is +Y (SCS convention), so heading 0 = north (-Z),
    0.25 = west, 0.5 = south, 0.75 = east - same unit-range heading as the SDK `scs_value_euler_t`.
  * Speeds are m/s and accelerations m/s^2 as stored by the game (signed scalars, not vectors).
  * Floats are float32: absolute coordinates of ~1e5 m have ~1 cm resolution.

Caveats (see docs/ETS2LA_PLUGIN.md): no sequence counter or heartbeat in any block (snapshots are taken
by reading twice until two copies match); blocks keep their last contents while their mapping exists;
the route block is only rewritten when the route's item count changes (cleared/same-length routes stay
stale); vehicle ids are per-session counters keyed by object address and may be reused.
"""
from __future__ import annotations

import ctypes
import enum
import math
import struct
import sys
from ctypes import wintypes
from dataclasses import dataclass

SECTOR_SIZE = 512
MAX_VEHICLES = 40
MAX_TRAILERS = 3
MAX_SEMAPHORES = 40
MAX_ROUTE_ITEMS = 6000

STATUS_NAME = "Local\\ETS2LAPluginStatus"
CAMERA_NAME = "Local\\ETS2LACameraProps"
TRAFFIC_NAME = "Local\\ETS2LATraffic"
PARKED_NAME = "Local\\ETS2LAParkedVehicles"
SEMAPHORE_NAME = "Local\\ETS2LASemaphore"
ROUTE_NAME = "Local\\ETS2LARoute"

c_f, c_i16, c_i32, c_i64, c_bool = ctypes.c_float, ctypes.c_int16, ctypes.c_int32, ctypes.c_int64, ctypes.c_bool


# --------------------------------------------------------------------------- raw layouts (core.hpp)

class RawPluginStatus(ctypes.Structure):          # PluginStateData, 6 bytes
    _pack_ = 1
    _fields_ = [("version", c_i32), ("steering_overridden", c_bool), ("acceleration_overridden", c_bool)]


class RawCamera(ctypes.Structure):                # CameraMemData, 128 bytes
    _pack_ = 1
    _fields_ = ([("fov", c_f), ("pos_x", c_f), ("pos_y", c_f), ("pos_z", c_f), ("cx", c_i16), ("cz", c_i16),
                 ("qw", c_f), ("qx", c_f), ("qy", c_f), ("qz", c_f)]
                + [(f"m{r}{c}", c_f) for r in range(1, 5) for c in range(1, 5)]
                + [("truck_pos_x", c_f), ("truck_pos_y", c_f), ("truck_pos_z", c_f),
                   ("truck_rot_w", c_f), ("truck_rot_x", c_f), ("truck_rot_y", c_f), ("truck_rot_z", c_f)])


_BOX = [("x", c_f), ("y", c_f), ("z", c_f), ("qw", c_f), ("qx", c_f), ("qy", c_f), ("qz", c_f),
        ("width", c_f), ("height", c_f), ("length", c_f)]


class RawTrafficVehicle(ctypes.Structure):        # TrafficVehicle, 54 bytes
    _pack_ = 1
    _fields_ = _BOX + [("speed", c_f), ("acceleration", c_f), ("trailer_count", c_i16), ("id", c_i16),
                       ("is_tmp", c_bool), ("is_trailer", c_bool)]


class RawTrafficTrailer(ctypes.Structure):        # TrafficTrailer, 40 bytes
    _pack_ = 1
    _fields_ = _BOX


class RawTrafficVehicleObject(ctypes.Structure):  # TrafficVehicleObject, 174 bytes
    _pack_ = 1
    _fields_ = [("vehicle", RawTrafficVehicle), ("trailers", RawTrafficTrailer * MAX_TRAILERS)]


class RawTraffic(ctypes.Structure):               # TrafficMemData, 6960 bytes
    _pack_ = 1
    _fields_ = [("vehicles", RawTrafficVehicleObject * MAX_VEHICLES)]


class RawParkedVehicle(ctypes.Structure):         # ParkedVehicle, 43 bytes
    _pack_ = 1
    _fields_ = _BOX + [("id", c_i16), ("is_trailer", c_bool)]


class RawParked(ctypes.Structure):                # ParkedVehiclesMemData, 1720 bytes
    _pack_ = 1
    _fields_ = [("vehicles", RawParkedVehicle * MAX_VEHICLES)]


class RawSemaphore(ctypes.Structure):             # SemaphoreObject, 48 bytes
    _pack_ = 1
    _fields_ = [("x", c_f), ("y", c_f), ("z", c_f), ("cx", c_i16), ("cz", c_i16),
                ("qw", c_f), ("qx", c_f), ("qy", c_f), ("qz", c_f),
                ("type", c_i32), ("time_remaining", c_f), ("state", c_i32), ("id", c_i32)]


class RawSemaphores(ctypes.Structure):            # SemaphoreMemData, 1920 bytes
    _pack_ = 1
    _fields_ = [("semaphores", RawSemaphore * MAX_SEMAPHORES)]


class RawRouteItem(ctypes.Structure):             # RouteTaskObject, 16 bytes
    _pack_ = 1
    _fields_ = [("uid", c_i64), ("distance", c_f), ("time", c_f)]


ROUTE_SIZE = ctypes.sizeof(RawRouteItem) * MAX_ROUTE_ITEMS   # RouteMemData, 96000 bytes

BLOCKS: dict[str, int] = {
    STATUS_NAME: ctypes.sizeof(RawPluginStatus),
    CAMERA_NAME: ctypes.sizeof(RawCamera),
    TRAFFIC_NAME: ctypes.sizeof(RawTraffic),
    PARKED_NAME: ctypes.sizeof(RawParked),
    SEMAPHORE_NAME: ctypes.sizeof(RawSemaphores),
    ROUTE_NAME: ROUTE_SIZE,
}

for _raw, _size in ((RawPluginStatus, 6), (RawCamera, 128), (RawTrafficVehicle, 54), (RawTrafficTrailer, 40),
                    (RawTrafficVehicleObject, 174), (RawTraffic, 6960), (RawParkedVehicle, 43), (RawParked, 1720),
                    (RawSemaphore, 48), (RawSemaphores, 1920), (RawRouteItem, 16)):
    assert ctypes.sizeof(_raw) == _size, (_raw.__name__, ctypes.sizeof(_raw), _size)
assert ROUTE_SIZE == 96_000


# --------------------------------------------------------------------------- enums

class SemaphoreType(enum.IntEnum):
    TRAFFIC_LIGHT = 1
    GATE = 2


class LightState(enum.IntEnum):
    """prism::traffic_light_t::ELightState (bit values, but only one is set at a time)."""
    OFF = 0
    ORANGE_TO_RED = 1
    RED = 2
    ORANGE_TO_GREEN = 4
    GREEN = 8
    SLEEP = 32          # blinking orange / inactive


class GateState(enum.IntEnum):
    CLOSING = 0
    CLOSED = 1
    OPENING = 2
    OPEN = 3


# --------------------------------------------------------------------------- math helpers

Vec3 = tuple[float, float, float]
Quat = tuple[float, float, float, float]   # (w, x, y, z)


def quat_rotate(q: Quat, v: Vec3) -> Vec3:
    """Rotate v by unit quaternion q = (w, x, y, z); identical to prism float3_t::rotate."""
    w, x, y, z = q
    x2, y2, z2 = x + x, y + y, z + z
    wx, wy, wz = w * x2, w * y2, w * z2
    xx, xy, xz = x * x2, x * y2, x * z2
    yy, yz, zz = y * y2, y * z2, z * z2
    vx, vy, vz = v
    return (vx * (1.0 - yy - zz) + vy * (xy - wz) + vz * (xz + wy),
            vx * (xy + wz) + vy * (1.0 - xx - zz) + vz * (yz - wx),
            vx * (xz - wy) + vy * (yz + wx) + vz * (1.0 - xx - yy))


def heading_from_quat(q: Quat) -> float:
    """SDK-style heading in [0, 1): 0 = north (-Z), 0.25 = west, 0.5 = south, 0.75 = east."""
    fx, _, fz = quat_rotate(q, (0.0, 0.0, -1.0))
    return (math.atan2(-fx, -fz) / (2.0 * math.pi)) % 1.0


def sector_to_world(x: float, y: float, z: float, cx: int, cz: int) -> Vec3:
    return (cx * SECTOR_SIZE + x, y, cz * SECTOR_SIZE + z)


# --------------------------------------------------------------------------- decoded records

@dataclass(frozen=True)
class Box:
    """Oriented box in the absolute world frame (centre position)."""
    x: float
    y: float
    z: float
    qw: float
    qx: float
    qy: float
    qz: float
    width: float
    height: float
    length: float

    @property
    def position(self) -> Vec3:
        return (self.x, self.y, self.z)

    @property
    def rotation(self) -> Quat:
        return (self.qw, self.qx, self.qy, self.qz)

    @property
    def forward(self) -> Vec3:
        """World-space unit vector the object's front points along (local -Z)."""
        return quat_rotate(self.rotation, (0.0, 0.0, -1.0))

    @property
    def right(self) -> Vec3:
        return quat_rotate(self.rotation, (1.0, 0.0, 0.0))

    @property
    def heading(self) -> float:
        """SDK-style heading in [0, 1) (multiply by 2*pi for radians, counterclockwise from north)."""
        return heading_from_quat(self.rotation)

    def distance_to(self, p: Vec3) -> float:
        return math.dist(self.position, p)

    def footprint(self) -> list[tuple[float, float]]:
        """Box corners projected on the ground plane as (x, z): front-left, front-right, rear-right, rear-left."""
        fx, _, fz = self.forward
        rx, _, rz = self.right
        hl, hw = self.length / 2.0, self.width / 2.0
        return [(self.x + sf * hl * fx + sr * hw * rx, self.z + sf * hl * fz + sr * hw * rz)
                for sf, sr in ((1, -1), (1, 1), (-1, 1), (-1, -1))]


@dataclass(frozen=True)
class Trailer(Box):
    pass


@dataclass(frozen=True)
class Vehicle(Box):
    """Moving traffic: AI vehicles, convoy/TruckersMP players (not the player's own truck/trailers)."""
    speed: float            # m/s (0 for TruckersMP entries)
    acceleration: float     # m/s^2 (0 for TruckersMP entries)
    id: int                 # plugin-session counter (>= 1), see module caveats
    is_tmp: bool            # from the TruckersMP nearby-vehicle list
    is_trailer: bool        # TruckersMP trailer reported on its own (not linked to its truck)
    trailer_count: int      # as written by the plugin (0 for TMP entries even if trailers are present)
    trailers: tuple[Trailer, ...]


@dataclass(frozen=True)
class ParkedVehicle(Box):
    id: int
    is_trailer: bool


@dataclass(frozen=True)
class Semaphore:
    """Traffic light or gate. x/y/z are SECTOR-RELATIVE; use world_position."""
    x: float
    y: float
    z: float
    cx: int
    cz: int
    qw: float
    qx: float
    qy: float
    qz: float
    type: int               # SemaphoreType
    time_remaining: float   # light: s left in current state; gate: see docs (mode dependent)
    state: int              # LightState for lights, GateState for gates
    id: int                 # prefab semaphore_instance id, or 0 if it came from the game_traffic object list

    @property
    def world_position(self) -> Vec3:
        return sector_to_world(self.x, self.y, self.z, self.cx, self.cz)

    @property
    def rotation(self) -> Quat:
        return (self.qw, self.qx, self.qy, self.qz)

    @property
    def heading(self) -> float:
        return heading_from_quat(self.rotation)

    @property
    def is_traffic_light(self) -> bool:
        return self.type == SemaphoreType.TRAFFIC_LIGHT

    @property
    def is_gate(self) -> bool:
        return self.type == SemaphoreType.GATE

    @property
    def state_name(self) -> str:
        enum_t = LightState if self.is_traffic_light else GateState
        try:
            return enum_t(self.state).name
        except ValueError:
            return str(self.state)

    def distance_to(self, p: Vec3) -> float:
        return math.dist(self.world_position, p)


@dataclass(frozen=True)
class RouteItem:
    uid: int                # map node uid (same uids as the game's map data / ETS2LA map data)
    distance: float         # route total_distance_till_end, metres (computed with the route, not live)
    time: float             # route total_time_till_end, seconds


@dataclass(frozen=True)
class Camera:
    """Active game camera. x/y/z are SECTOR-RELATIVE; truck_position is ABSOLUTE."""
    fov: float
    x: float
    y: float
    z: float
    cx: int
    cz: int
    rotation: Quat
    projection: tuple[tuple[float, float, float, float], ...]   # rows m1x..m4x as stored by the game
    truck_position: Vec3    # player truck aabox centre, interpolated to the camera frame
    truck_rotation: Quat

    @property
    def world_position(self) -> Vec3:
        return sector_to_world(self.x, self.y, self.z, self.cx, self.cz)

    @property
    def truck_heading(self) -> float:
        return heading_from_quat(self.truck_rotation)


@dataclass(frozen=True)
class PluginStatus:
    version: int                    # plugin version with dots removed: "1.62.0" -> 1620
    steering_overridden: bool       # True only while something drives Local\ETS2LAPluginInput
    acceleration_overridden: bool


# --------------------------------------------------------------------------- Win32 mapping access

FILE_MAP_READ = 0x0004
ERROR_FILE_NOT_FOUND = 2
ERROR_ACCESS_DENIED = 5

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.OpenFileMappingW.restype = wintypes.HANDLE
_k32.OpenFileMappingW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
_k32.MapViewOfFile.restype = ctypes.c_void_p
_k32.MapViewOfFile.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t]
_k32.UnmapViewOfFile.restype = wintypes.BOOL
_k32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
_k32.CloseHandle.restype = wintypes.BOOL
_k32.CloseHandle.argtypes = [wintypes.HANDLE]


class _View:
    __slots__ = ("handle", "ptr", "size")

    def __init__(self, handle: int, ptr: int, size: int) -> None:
        self.handle, self.ptr, self.size = handle, ptr, size

    def close(self) -> None:
        if self.ptr:
            _k32.UnmapViewOfFile(self.ptr)
            self.ptr = 0
        if self.handle:
            _k32.CloseHandle(self.handle)
            self.handle = 0


def _open_view(name: str, size: int) -> tuple[_View | None, int]:
    """Open an existing mapping read-only. Returns (view, 0) or (None, win32_error)."""
    h = _k32.OpenFileMappingW(FILE_MAP_READ, False, name)
    if not h:
        return None, ctypes.get_last_error()
    p = _k32.MapViewOfFile(h, FILE_MAP_READ, 0, 0, size)
    if not p:
        err = ctypes.get_last_error()   # e.g. a foreign mapping with this name that is smaller than expected
        _k32.CloseHandle(h)
        return None, err
    return _View(h, p, size), 0


# --------------------------------------------------------------------------- reader

def _all_zero(b: bytes) -> bool:
    return not any(b)


class ETS2LA:
    """Read-only access to the ETS2LA plugin blocks.

    keep_open=False (default) opens and closes each mapping per read (~tens of microseconds), so a block
    reads as None as soon as the game/plugin is gone instead of returning stale data from a mapping our
    own handle would keep alive. keep_open=True caches the views (faster; then gate freshness yourself,
    e.g. with ets2bot.shm.Bridge.alive()).
    """

    def __init__(self, keep_open: bool = False, read_retries: int = 4) -> None:
        self.keep_open = keep_open
        self.read_retries = max(1, read_retries)
        self._views: dict[str, _View] = {}
        self.last_error: dict[str, int] = {}
        self._route_raw: bytes | None = None
        self._route: list[RouteItem] = []

    # -- plumbing
    def close(self) -> None:
        for v in self._views.values():
            v.close()
        self._views.clear()

    def __enter__(self) -> "ETS2LA":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    def raw(self, name: str) -> bytes | None:
        """Consistent byte snapshot of block `name` (one of BLOCKS), or None if the mapping doesn't exist.

        There is no sequence counter; the block is copied until two consecutive copies are identical
        (the plugin rewrites each block with a single memcpy once per frame).
        """
        size = BLOCKS[name]
        view = self._views.get(name)
        if view is None:
            view, err = _open_view(name, size)
            self.last_error[name] = err
            if view is None:
                return None
            if self.keep_open:
                self._views[name] = view
        try:
            prev = ctypes.string_at(view.ptr, size)
            for _ in range(self.read_retries):
                cur = ctypes.string_at(view.ptr, size)
                if cur == prev:
                    return cur
                prev = cur
            return prev
        finally:
            if not self.keep_open:
                view.close()

    def available(self) -> dict[str, bool]:
        return {name: self.raw(name) is not None for name in BLOCKS}

    def is_loaded(self) -> bool:
        """True if the plugin's status block exists (plugin initialised in a running game)."""
        return self.raw(STATUS_NAME) is not None

    # -- typed readers (None = block not present)
    def status(self) -> PluginStatus | None:
        b = self.raw(STATUS_NAME)
        if b is None:
            return None
        r = RawPluginStatus.from_buffer_copy(b)
        return PluginStatus(r.version, bool(r.steering_overridden), bool(r.acceleration_overridden))

    def camera(self) -> Camera | None:
        b = self.raw(CAMERA_NAME)
        if b is None or _all_zero(b):
            return None
        r = RawCamera.from_buffer_copy(b)
        m = tuple(tuple(getattr(r, f"m{row}{col}") for col in range(1, 5)) for row in range(1, 5))
        return Camera(r.fov, r.pos_x, r.pos_y, r.pos_z, r.cx, r.cz, (r.qw, r.qx, r.qy, r.qz), m,
                      (r.truck_pos_x, r.truck_pos_y, r.truck_pos_z),
                      (r.truck_rot_w, r.truck_rot_x, r.truck_rot_y, r.truck_rot_z))

    def traffic(self) -> list[Vehicle] | None:
        """Up to 40 nearest moving vehicles, sorted nearest-first by the plugin. Empty slots are dropped."""
        b = self.raw(TRAFFIC_NAME)
        if b is None:
            return None
        objs = RawTraffic.from_buffer_copy(b).vehicles
        step = ctypes.sizeof(RawTrafficVehicleObject)
        out: list[Vehicle] = []
        for i in range(MAX_VEHICLES):
            if _all_zero(b[i * step:(i + 1) * step]):
                break   # the plugin fills slots contiguously from 0; the rest are zeroed
            o = objs[i]
            v = o.vehicle
            n = v.trailer_count if 0 < v.trailer_count <= MAX_TRAILERS else 0
            if n == 0:   # TMP trailer chains are written without trailer_count
                while n < MAX_TRAILERS and (o.trailers[n].length or o.trailers[n].width):
                    n += 1
            trailers = tuple(Trailer(*_box(o.trailers[k])) for k in range(n))
            out.append(Vehicle(*_box(v), v.speed, v.acceleration, v.id, bool(v.is_tmp), bool(v.is_trailer),
                               v.trailer_count, trailers))
        return out

    def parked(self) -> list[ParkedVehicle] | None:
        """Up to 40 nearest parked vehicles/trailers (incl. unattached player-job trailers), nearest first."""
        b = self.raw(PARKED_NAME)
        if b is None:
            return None
        arr = RawParked.from_buffer_copy(b).vehicles
        step = ctypes.sizeof(RawParkedVehicle)
        out: list[ParkedVehicle] = []
        for i in range(MAX_VEHICLES):
            if _all_zero(b[i * step:(i + 1) * step]):
                break
            p = arr[i]
            out.append(ParkedVehicle(*_box(p), p.id, bool(p.is_trailer)))
        return out

    def semaphores(self) -> list[Semaphore] | None:
        """Up to 40 nearest traffic lights and gates, nearest first."""
        b = self.raw(SEMAPHORE_NAME)
        if b is None:
            return None
        arr = RawSemaphores.from_buffer_copy(b).semaphores
        out: list[Semaphore] = []
        for s in arr:
            if s.type == 0:   # valid entries are type 1 (light) or 2 (gate); unused slots are zeroed
                break
            out.append(Semaphore(s.x, s.y, s.z, s.cx, s.cz, s.qw, s.qx, s.qy, s.qz,
                                 s.type, s.time_remaining, s.state, s.id))
        return out

    def route(self) -> list[RouteItem] | None:
        """Active GPS route as written by the plugin (see caveats: may be stale after the route is cleared)."""
        b = self.raw(ROUTE_NAME)
        if b is None:
            return None
        if b != self._route_raw:
            items: list[RouteItem] = []
            for uid, dist, t in struct.iter_unpack("<qff", b):
                if uid == 0 and dist == 0.0 and t == 0.0:
                    break
                items.append(RouteItem(uid, dist, t))
            self._route_raw, self._route = b, items
        return list(self._route)


def _box(r) -> tuple[float, ...]:
    return (r.x, r.y, r.z, r.qw, r.qx, r.qy, r.qz, r.width, r.height, r.length)


# --------------------------------------------------------------------------- CLI summary

def _fmt_v(p: Vec3) -> str:
    return "(%.1f, %.1f, %.1f)" % p


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Print a summary of the ETS2LA plugin shared-memory blocks.")
    ap.add_argument("-n", type=int, default=5, help="entries to list per block (default 5)")
    args = ap.parse_args(argv)

    with ETS2LA() as mem:
        present = mem.available()
        if not any(present.values()):
            denied = [n for n, e in mem.last_error.items() if e == ERROR_ACCESS_DENIED]
            if denied:
                print("ETS2LA blocks exist but access is denied (game running at a different integrity level?):",
                      ", ".join(denied))
            else:
                print("ETS2LA plugin not loaded: no Local\\ETS2LA* shared memory found "
                      "(game not running, plugin not installed, or version gate/signature scan failed - "
                      "check game.log.txt for '[ets2la_plugin]').")
            return 1

        for name, ok in present.items():
            if not ok:
                print(f"{name}: missing (win32 error {mem.last_error.get(name)})")

        st = mem.status()
        if st:
            print(f"status: plugin version {st.version}  steering_overridden={st.steering_overridden}  "
                  f"acceleration_overridden={st.acceleration_overridden}")

        cam = mem.camera()
        ref: Vec3 | None = None
        if cam:
            ref = cam.truck_position if any(cam.truck_position) else cam.world_position
            print(f"camera: fov {cam.fov:.1f}  pos {_fmt_v(cam.world_position)} (sector {cam.cx},{cam.cz})  "
                  f"truck {_fmt_v(cam.truck_position)} heading {cam.truck_heading * 360:.1f} deg")
        else:
            print("camera: no data yet")

        def dist(obj) -> str:
            return f"{obj.distance_to(ref):7.1f} m" if ref else "      ?"

        tr = mem.traffic() or []
        print(f"traffic: {len(tr)} vehicles")
        for v in tr[:args.n]:
            kind = "tmp-trailer" if v.is_trailer else ("tmp" if v.is_tmp else "ai")
            print(f"  id {v.id:5d} {kind:11s} {dist(v)}  pos {_fmt_v(v.position)}  hdg {v.heading * 360:5.1f}  "
                  f"{v.speed * 3.6:6.1f} km/h  size {v.width:.1f}x{v.height:.1f}x{v.length:.1f}  "
                  f"trailers {len(v.trailers)}")

        sems = mem.semaphores() or []
        print(f"semaphores: {len(sems)}")
        for s in sems[:args.n]:
            kind = "light" if s.is_traffic_light else ("gate" if s.is_gate else f"type{s.type}")
            print(f"  id {s.id:5d} {kind:5s} {dist(s)}  {s.state_name:15s} {s.time_remaining:6.1f} s  "
                  f"pos {_fmt_v(s.world_position)}  hdg {s.heading * 360:5.1f}")

        pk = mem.parked() or []
        print(f"parked: {len(pk)}")
        for p in pk[:args.n]:
            print(f"  id {p.id:5d} {'trailer' if p.is_trailer else 'vehicle':7s} {dist(p)}  pos {_fmt_v(p.position)}")

        rt = mem.route()
        if rt:
            print(f"route: {len(rt)} items, first uid {rt[0].uid:#x} ({rt[0].distance / 1000:.1f} km, "
                  f"{rt[0].time / 60:.1f} min to end), last uid {rt[-1].uid:#x} ({rt[-1].distance:.0f} m)")
        else:
            print("route: none")
    return 0


if __name__ == "__main__":
    sys.exit(main())
