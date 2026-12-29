"""`SimBridge`: a drop-in for `ets2bot.shm.Bridge` backed by the simulated world.

Same methods, signatures and semantics as the real client, mirrored down to the plugin's rules
(plugin/src/bridge.cpp):
  * `read()` returns a fresh `ets2bot.shm.Telemetry` struct (the real ctypes type, so every field
    the stack touches exists with the same type), published by the world at the end of each frame;
  * `set_axes` / `press` / `hold` / `release_all` change the bot-side state; only `pump()` publishes
    it (set_axes/press/hold call pump, as in the real client), with a heartbeat;
  * the world reads the published control block at the start of every frame, like the plugin's
    `read_control()`: inputs are live only while `enabled` and the heartbeat is < 600 ms old, axes
    only with `axes_enabled`; axis values are clipped to [-1, 1]; a button the game never sees held
    at a frame start (pressed and released between two frames) is lost, as in the game;
  * button and axis names come from plugin/src/inputs.inc; unknown names raise ValueError
    (`list.index`), exactly like the real `_button_index`;
  * `new_events()` / `configs()` are the real `Bridge` methods run on the simulated struct;
  * control sequence numbers, as the shared control block carries them: every `pump()` publishes a
    new seq (shm.Bridge's seqlock write: odd while writing, then `(seq | 1) + 1`, uint32), and at the
    start of every frame in which the control is live the plugin copies the seq it read into
    `last_seq_applied` and counts `frames_applied` (bridge.cpp `read_control`).
    `published_seq()` / `applied_seq()` report the two, `frame_counter()` the telemetry `frame`
    (the read-only accessors of architecture.md 3.1 BridgeLike, decision).
"""
from __future__ import annotations

import math
import os
import re
import threading

from .. import shm
from ..shm import E2A_MAX_AXES, PROTO_VERSION, Telemetry

_RealBridge = shm.Bridge            # captured before any session patches `shm.Bridge`
LIVE_MS = 600                       # plugin read_control(): heartbeat older than this = not live
_U32 = 0xFFFFFFFF                   # Control.seq / last_seq_applied are uint32 (plugin ets2auto_shared.h)

_INPUTS = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                       "plugin", "src", "inputs.inc")
_NAMES: tuple[list[str], list[str]] | None = None


def input_names() -> tuple[list[str], list[str]]:
    """(axis names, button names) in the plugin's registration order."""
    global _NAMES
    if _NAMES is None:
        with open(_INPUTS, encoding="utf-8") as f:
            src = f.read()

        def block(tag: str) -> list[str]:
            m = re.search(tag + r"\[\]\s*=\s*\{(.*?)\};", src, re.S)
            return re.findall(r'"([^"]+)"', m.group(1)) if m else []
        _NAMES = (block("AXIS_NAMES"), block("BUTTON_NAMES"))
    return _NAMES


class SimBridge:
    """Telemetry reader + control writer for the simulated game (one per World)."""

    def __init__(self, world) -> None:
        self.world = world
        self._lock = threading.RLock()
        self._axes = [0.0] * E2A_MAX_AXES
        self._held: dict[int, float] = {}
        self.enabled = False
        self.axes_enabled = False
        self._last_event_seq: int | None = None
        self.pumps = 0
        # published control block (what the plugin would read)
        self.pub_enabled = False
        self.pub_axes_enabled = False
        self.pub_axes = [0.0] * E2A_MAX_AXES
        self.pub_buttons: frozenset[int] = frozenset()
        self.pub_heartbeat_ms = 0
        self.pub_log: list[tuple[float, float]] = []     # (time, steering) of every publish since the last frame
        self.seq = 0                    # Control.seq: a fresh control block starts at 0 (zeroed mapping)
        self.last_seq_applied = 0       # Control.last_seq_applied (plugin-written)
        self.frames_applied = 0         # Control.frames_applied (plugin-written)

    # ---------------- telemetry
    def read(self, retries: int = 50) -> Telemetry:
        self.world.clock.sync()
        return self.world.snapshot()

    def alive(self, t: Telemetry | None = None, max_age_ms: int = 1500) -> bool:
        t = t or self.read()
        return t.version == PROTO_VERSION and t.sdk_active == 1 and self.world.tick_ms() - t.write_tick_ms < max_age_ms

    def new_events(self, t: Telemetry | None = None) -> list[tuple[str, dict[str, str]]]:
        return _RealBridge.new_events(self, t)

    def configs(self, t: Telemetry | None = None) -> dict[str, dict[str, str]]:
        return _RealBridge.configs(self, t)

    # ---------------- control
    def names(self) -> tuple[list[str], list[str]]:
        a, b = input_names()
        return list(a), list(b)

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
            self._held[self._button_index(name)] = self.world.clock.now() + duration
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

    def pump(self) -> None:
        """Publish the current state + heartbeat (the plugin samples it at each frame start)."""
        with self._lock:
            now = self.world.clock.now()
            for k in [k for k, t in self._held.items() if t <= now]:
                del self._held[k]
            self.pub_enabled = bool(self.enabled)
            self.pub_axes_enabled = bool(self.axes_enabled)
            self.pub_axes = list(self._axes)
            self.pub_buttons = frozenset(self._held)
            self.pub_heartbeat_ms = self.world.tick_ms(now)
            self.pub_log.append((now, self._axes[0]))
            self.pumps += 1
            self.seq = ((self.seq | 1) + 1) & _U32          # shm.Bridge.pump: seq | 1 during the write, then + 1

    def stop(self) -> None:
        self.release_all()
        self.enabled = False
        self.pump()

    def published_seq(self) -> int:
        """Control seq of the last pump (the press's pump right after `press`/`hold`)."""
        return self.seq

    def frame_counter(self) -> int:
        """Telemetry `frame` (frame_end count) of the latest published frame."""
        self.world.clock.sync()
        return int(self.world._tel.frame)

    def applied_seq(self) -> int:
        """The plugin's `last_seq_applied`: the seq it read at the start of the last frame in which the
        control was live (enabled, heartbeat < LIVE_MS old); 0 before the first such frame."""
        return self.last_seq_applied

    # ---------------- plugin side (called by the world at a frame start)
    def control_frame(self, now: float) -> tuple[bool, list[float], frozenset[int], list[tuple[float, float]]]:
        """What the plugin applies this frame: (live, axes, buttons, steering publishes since last frame).
        Mirrors read_control(): live = enabled and heartbeat younger than LIVE_MS."""
        hb = self.pub_heartbeat_ms
        live = self.pub_enabled and hb > 0 and (self.world.tick_ms(now) - hb) < LIVE_MS
        if live:                                            # read_control: frames_applied++, last_seq_applied = s1
            self.frames_applied += 1
            self.last_seq_applied = self.seq
        if live and self.pub_axes_enabled:
            axes = [max(-1.0, min(1.0, a)) if math.isfinite(a) else 0.0 for a in self.pub_axes]
        else:
            axes = [0.0] * E2A_MAX_AXES
        buttons = self.pub_buttons if live else frozenset()
        log, self.pub_log = self.pub_log, []
        if not (live and self.pub_axes_enabled):
            log = []
        return live, axes, buttons, log
