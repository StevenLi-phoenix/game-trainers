"""ctypes mirror of plugin/src/ets2auto_shared.h and a client for both shared-memory blocks.

Usage:
    from ets2bot.shm import Bridge
    br = Bridge()                 # opens/creates both mappings
    t = br.read()                 # consistent snapshot (e2a_telemetry_t copy)
    br.set_axes(steering=0.1, throttle=0.3)
    br.press("activate")          # one-shot button press (held ~3 frames)
    br.pump()                     # call >= 5 Hz to keep the heartbeat alive
"""
from __future__ import annotations

import ctypes
import math
import threading
import time
from ctypes import wintypes

PROTO_VERSION = 4
TELEM_NAME = "Local\\ETS2AutoTelemetry"
CTRL_NAME = "Local\\ETS2AutoControl"

E2A_STR = 64
E2A_MAX_EVENTS = 32
E2A_MAX_WHEELS = 16
E2A_MAX_TRAILERS = 4
E2A_MAX_BUTTONS = 320
E2A_MAX_AXES = 32
E2A_NAME = 24
E2A_MAX_CONFIGS = 12

c_u8, c_u32, c_i32, c_u64, c_f, c_d = ctypes.c_uint8, ctypes.c_uint32, ctypes.c_int32, ctypes.c_uint64, ctypes.c_float, ctypes.c_double
S = ctypes.c_char * E2A_STR
F3 = c_f * 3


class Placement(ctypes.Structure):
    _pack_ = 4
    _fields_ = [("x", c_d), ("y", c_d), ("z", c_d), ("heading", c_f), ("pitch", c_f), ("roll", c_f)]

    @property
    def yaw(self) -> float:
        """Heading in radians in the x/z plane: direction vector = (-sin(yaw), -cos(yaw))."""
        return self.heading * 2.0 * math.pi


class Trailer(ctypes.Structure):
    _pack_ = 4
    _fields_ = [
        ("connected", c_u8), ("cfg_valid", c_u8), ("_pad", c_u8 * 2),
        ("placement", Placement),
        ("local_velocity", F3),
        ("wear_chassis", c_f), ("wear_wheels", c_f), ("wear_body", c_f), ("cargo_damage", c_f),
        ("hook_position", F3),
        ("wheel_count", c_u32),
        ("wheel_pos", F3 * E2A_MAX_WHEELS),
        ("id", S), ("cargo_accessory_id", S), ("body_type", S), ("license_plate", S),
    ]


class Event(ctypes.Structure):
    _pack_ = 4
    _fields_ = [("seq", c_u32), ("game_time", c_u32), ("id", ctypes.c_char * 32), ("data", ctypes.c_char * 480)]


class ConfigDump(ctypes.Structure):
    _pack_ = 4
    _fields_ = [("seq", c_u32), ("id", ctypes.c_char * 32), ("data", ctypes.c_char * 1500)]


class Telemetry(ctypes.Structure):
    _pack_ = 4
    _fields_ = [
        ("version", c_u32), ("seq", c_u32), ("frame", c_u64), ("write_tick_ms", c_u64),
        ("sdk_active", c_u8), ("paused", c_u8), ("input_active", c_u8), ("input_registered", c_u8),
        ("game_time", c_u32), ("rest_stop", c_i32), ("mandatory_break", c_i32), ("local_scale", c_f),
        ("render_time_us", c_u64), ("simulation_time_us", c_u64), ("paused_simulation_time_us", c_u64),
        ("game_id", ctypes.c_char * 16), ("game_name", S), ("game_version", c_u32), ("telemetry_version", c_u32),
        ("placement", Placement),
        ("local_velocity", F3), ("local_angular_velocity", F3), ("local_acceleration", F3),
        ("speed", c_f), ("engine_rpm", c_f), ("gear", c_i32), ("displayed_gear", c_i32),
        ("input_steering", c_f), ("input_throttle", c_f), ("input_brake", c_f), ("input_clutch", c_f),
        ("effective_steering", c_f), ("effective_throttle", c_f), ("effective_brake", c_f), ("effective_clutch", c_f),
        ("cruise_control", c_f),
        ("fuel", c_f), ("fuel_avg_consumption", c_f), ("fuel_range", c_f),
        ("adblue", c_f), ("air_pressure", c_f), ("brake_temperature", c_f), ("odometer", c_f),
        ("nav_distance", c_f), ("nav_time", c_f), ("nav_speed_limit", c_f),
        ("wear_engine", c_f), ("wear_transmission", c_f), ("wear_cabin", c_f), ("wear_chassis", c_f), ("wear_wheels", c_f),
        ("battery_voltage", c_f), ("retarder_level", c_u32),
        ("parking_brake", c_u8), ("motor_brake", c_u8), ("engine_enabled", c_u8), ("electric_enabled", c_u8),
        ("lblinker", c_u8), ("rblinker", c_u8), ("light_lblinker", c_u8), ("light_rblinker", c_u8),
        ("hazard", c_u8), ("light_parking", c_u8), ("light_low", c_u8), ("light_high", c_u8),
        ("light_brake", c_u8), ("light_reverse", c_u8), ("wipers", c_u8), ("fuel_warning", c_u8),
        ("air_pressure_warning", c_u8), ("air_pressure_emergency", c_u8), ("differential_lock", c_u8), ("lift_axle", c_u8),
        ("wheel_steering", c_f * E2A_MAX_WHEELS),
        ("wheel_on_ground", c_u8 * E2A_MAX_WHEELS),
        ("truck_cfg_valid", c_u8), ("_pad1", c_u8 * 3),
        ("truck_brand_id", S), ("truck_brand", S), ("truck_id", S), ("truck_name", S),
        ("fuel_capacity", c_f), ("rpm_limit", c_f), ("gears_forward", c_u32), ("gears_reverse", c_u32), ("retarder_steps", c_u32),
        ("cabin_position", F3), ("head_position", F3), ("hook_position", F3),
        ("wheel_count", c_u32),
        ("wheel_pos", F3 * E2A_MAX_WHEELS),
        ("wheel_radius", c_f * E2A_MAX_WHEELS),
        ("wheel_steerable", c_u8 * E2A_MAX_WHEELS),
        ("trailer", Trailer * E2A_MAX_TRAILERS),
        ("job_active", c_u8), ("job_special", c_u8), ("job_cargo_loaded", c_u8), ("_pad2", c_u8),
        ("job_cargo_id", S), ("job_cargo", S),
        ("job_src_city_id", S), ("job_src_city", S), ("job_src_company_id", S), ("job_src_company", S),
        ("job_dst_city_id", S), ("job_dst_city", S), ("job_dst_company_id", S), ("job_dst_company", S),
        ("job_market", S),
        ("job_income", c_u64), ("job_delivery_time", c_u32), ("job_planned_distance_km", c_u32), ("job_cargo_mass", c_f),
        ("event_seq", c_u32),
        ("events", Event * E2A_MAX_EVENTS),
        ("config_count", c_u32),
        ("configs", ConfigDump * E2A_MAX_CONFIGS),
    ]


class Control(ctypes.Structure):
    _pack_ = 4
    _fields_ = [
        ("version", c_u32), ("seq", c_u32), ("heartbeat_ms", c_u64),
        ("enabled", c_u8), ("axes_enabled", c_u8), ("_pad", c_u8 * 2),
        ("axis_count", c_u32), ("button_count", c_u32),
        ("axes", c_f * E2A_MAX_AXES),
        ("buttons", c_u8 * E2A_MAX_BUTTONS),
        ("axis_names", (ctypes.c_char * E2A_NAME) * E2A_MAX_AXES),
        ("button_names", (ctypes.c_char * E2A_NAME) * E2A_MAX_BUTTONS),
        ("frames_applied", c_u64), ("last_seq_applied", c_u32),
    ]


def s(b: bytes) -> str:
    return bytes(b).split(b"\0", 1)[0].decode("utf-8", "replace")


def parse_kv(data: str) -> dict[str, str]:
    out = {}
    for part in data.split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k] = v
    return out


# ------------------------------------------------------------------ win32 mapping
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.CreateFileMappingW.restype = wintypes.HANDLE
_k32.CreateFileMappingW.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR]
_k32.MapViewOfFile.restype = ctypes.c_void_p
_k32.MapViewOfFile.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t]
_k32.GetTickCount64.restype = ctypes.c_uint64
FILE_MAP_ALL_ACCESS = 0xF001F
PAGE_READWRITE = 0x04
INVALID_HANDLE_VALUE = wintypes.HANDLE(-1)


def tick_ms() -> int:
    return _k32.GetTickCount64()


def _map(name: str, size: int) -> int:
    h = _k32.CreateFileMappingW(INVALID_HANDLE_VALUE, None, PAGE_READWRITE, 0, size, name)
    if not h:
        raise OSError(ctypes.get_last_error(), f"CreateFileMapping {name}")
    p = _k32.MapViewOfFile(h, FILE_MAP_ALL_ACCESS, 0, 0, size)
    if not p:
        raise OSError(ctypes.get_last_error(), f"MapViewOfFile {name}")
    return p


class Bridge:
    """Telemetry reader + control writer. Thread-safe for one writer thread plus readers."""

    def __init__(self) -> None:
        self._tp = _map(TELEM_NAME, ctypes.sizeof(Telemetry))
        self._cp = _map(CTRL_NAME, ctypes.sizeof(Control))
        self._t = Telemetry.from_address(self._tp)
        self._c = Control.from_address(self._cp)
        self._lock = threading.RLock()
        self._axes = [0.0] * E2A_MAX_AXES
        self._held: dict[int, float] = {}  # button index -> release time (inf = hold)
        self.enabled = False
        self.axes_enabled = False
        self._last_event_seq: int | None = None
        # seq of the last control block published; before this Bridge's first pump() it is the block already in
        # the mapping (an odd seq there is a torn write: the last complete one is the even seq below it)
        self._published_seq = int(self._c.seq) & ~1

    # ---------------- telemetry
    def read(self, retries: int = 50) -> Telemetry:
        snap = Telemetry()
        size = ctypes.sizeof(Telemetry)
        for _ in range(retries):
            s1 = self._t.seq
            if s1 & 1:
                time.sleep(0.0005)
                continue
            ctypes.memmove(ctypes.addressof(snap), self._tp, size)
            if self._t.seq == s1:
                return snap
        return snap  # best effort

    def frame_counter(self) -> int:
        """Telemetry `frame` (the plugin's frame_end count), a seqlock-consistent read of that field only
        (§3.1, decision): cheap enough for the E11 frame poller. Same protocol as read(): retried
        while the plugin is writing (odd seq) or the seq changed across the read; after the retries the
        last value read is returned (best effort, as read())."""
        t = self._t
        f = int(t.frame)
        for _ in range(50):
            s1 = t.seq
            if s1 & 1:
                time.sleep(0.0005)
                continue
            f = int(t.frame)
            if t.seq == s1:
                return f
        return f  # best effort

    def alive(self, t: Telemetry | None = None, max_age_ms: int = 1500) -> bool:
        t = t or self.read()
        return t.version == PROTO_VERSION and t.sdk_active == 1 and tick_ms() - t.write_tick_ms < max_age_ms

    def new_events(self, t: Telemetry | None = None) -> list[tuple[str, dict[str, str]]]:
        t = t or self.read()
        if self._last_event_seq is None:
            self._last_event_seq = t.event_seq
            return []
        out = []
        start = max(self._last_event_seq, t.event_seq - E2A_MAX_EVENTS)
        for n in range(start, t.event_seq):
            e = t.events[n % E2A_MAX_EVENTS]
            out.append((s(e.id), parse_kv(s(e.data))))
        self._last_event_seq = t.event_seq
        return out

    def configs(self, t: Telemetry | None = None) -> dict[str, dict[str, str]]:
        t = t or self.read()
        return {s(c.id): parse_kv(s(c.data)) for c in t.configs[: t.config_count]}

    # ---------------- control
    def names(self) -> tuple[list[str], list[str]]:
        c = self._c
        return ([s(c.axis_names[i]) for i in range(c.axis_count)], [s(c.button_names[i]) for i in range(c.button_count)])

    def _axis_index(self, name: str) -> int:
        axes, _ = self.names()
        return axes.index(name)

    def _button_index(self, name: str) -> int:
        _, buttons = self.names()
        return buttons.index(name)

    def set_axes(self, steering: float | None = None, throttle: float | None = None, brake: float | None = None,
                 clutch: float | None = None, **extra: float) -> None:
        with self._lock:
            for i, v in enumerate((steering, throttle, brake, clutch)):
                if v is not None:
                    self._axes[i] = float(v)
            for k, v in extra.items():
                self._axes[self._axis_index(k)] = float(v)
        self.pump()

    def press(self, name: str, duration: float = 0.12) -> None:
        with self._lock:
            self._held[self._button_index(name)] = time.monotonic() + duration
        self.pump()

    def hold(self, name: str, on: bool = True) -> None:
        with self._lock:
            idx = self._button_index(name)
            if on:
                self._held[idx] = math.inf
            else:
                self._held.pop(idx, None)
        self.pump()

    def release_all(self) -> None:
        with self._lock:
            self._held.clear()
            self._axes = [0.0] * E2A_MAX_AXES
        self.pump()

    def published_seq(self) -> int:
        """Seq of the last control block pump() published (even, increasing; §3.1, decision).
        Body takes it after press() as the seq the plugin must apply (applied_seq() >= it, §3.7). The u32
        wraps after 2**31 pumps (about 2 years at 30 Hz)."""
        return self._published_seq

    def applied_seq(self) -> int:
        """Control.last_seq_applied: the seq of the control block the plugin applied in its latest frame
        (written by the plugin; one aligned u32, read once; §3.1, decision)."""
        return int(self._c.last_seq_applied)

    def pump(self) -> None:
        """Publish the current state + heartbeat. Call regularly (>= 5 Hz)."""
        with self._lock:
            now = time.monotonic()
            for k in [k for k, t in self._held.items() if t <= now]:
                del self._held[k]
            c = self._c
            seq = c.seq
            c.seq = seq | 1
            c.enabled = 1 if self.enabled else 0
            c.axes_enabled = 1 if self.axes_enabled else 0
            for i in range(E2A_MAX_AXES):
                c.axes[i] = self._axes[i]
            btn = (c_u8 * E2A_MAX_BUTTONS)()
            for k in self._held:
                btn[k] = 1
            ctypes.memmove(ctypes.addressof(c) + Control.buttons.offset, btn, E2A_MAX_BUTTONS)
            c.heartbeat_ms = tick_ms()
            c.seq = (seq | 1) + 1
            self._published_seq = int(c.seq)          # as stored: the u32 field wraps

    def stop(self) -> None:
        self.release_all()
        self.enabled = False
        self.pump()


if __name__ == "__main__":
    import sys
    br = Bridge()
    t = br.read()
    print(f"version={t.version} alive={br.alive(t)} frame={t.frame} paused={t.paused} input_reg={t.input_registered} "
          f"input_active={t.input_active} game={s(t.game_id)} {s(t.game_name)}")
    p = t.placement
    print(f"pos=({p.x:.2f},{p.y:.2f},{p.z:.2f}) hdg={p.heading:.4f} speed={t.speed*3.6:.1f}km/h gear={t.gear} "
          f"steer_in={t.input_steering:.3f} steer_eff={t.effective_steering:.3f} cc={t.cruise_control*3.6:.1f}")
    print(f"truck={s(t.truck_brand)} {s(t.truck_name)} fuel={t.fuel:.1f}/{t.fuel_capacity:.1f} range={t.fuel_range:.0f} "
          f"nav={t.nav_distance:.0f}m/{t.nav_time:.0f}s limit={t.nav_speed_limit*3.6:.0f} rest={t.rest_stop} brk={t.mandatory_break}")
    print(f"job={t.job_active} {s(t.job_cargo)} {s(t.job_src_city)}/{s(t.job_src_company)} -> {s(t.job_dst_city)}/{s(t.job_dst_company)} "
          f"income={t.job_income} market={s(t.job_market)}")
    for i in range(E2A_MAX_TRAILERS):
        tr = t.trailer[i]
        if tr.connected or tr.cfg_valid:
            print(f"trailer{i}: connected={tr.connected} id={s(tr.id)} pos=({tr.placement.x:.1f},{tr.placement.z:.1f})")
    if "-v" in sys.argv:
        for k, v in br.configs(t).items():
            print("config", k, v)
        for n in range(max(0, t.event_seq - E2A_MAX_EVENTS), t.event_seq):
            e = t.events[n % E2A_MAX_EVENTS]
            print("event", n, s(e.id), s(e.data))
