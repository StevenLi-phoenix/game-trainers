"""Read the pinned DK2 build's client clock and engine state on Windows."""

import argparse
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from enum import IntEnum
from hashlib import file_digest
from math import isfinite
from pathlib import Path
import struct
import sys
from time import perf_counter_ns, sleep


_EXE_SHA256 = "7f873f34dfe37dfe40840140baf42352ea8f6b8e144d652a261a3dbddf83d747"
_CLIENT_INSTANCE_RVA = 0xFF0EA0
_GAME_TIME_OFFSET = 8
_GAME_STATE_OFFSET = 656
_QUERY_AND_READ = 0x0010 | 0x0400  # PROCESS_VM_READ | PROCESS_QUERY_INFORMATION
_POINTER = struct.Struct("<Q")
_INTEGER = struct.Struct("<i")


class EngineState(IntEnum):
    NOT_RUNNING = 0
    RUNNING = 1  # Also set while the mission is in the initial planning screen.
    ENDED = 2


@dataclass(frozen=True, slots=True)
class ClockSample:
    monotonic_ns: int
    game_time_ms: int
    engine_state: EngineState


def _game_reader_api():
    if sys.platform != "win32" or ctypes.sizeof(ctypes.c_void_p) != 8:
        raise OSError("the game clock reader requires 64-bit Windows Python")
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    w = wintypes
    size_pointer = ctypes.POINTER(ctypes.c_size_t)
    dword_pointer = ctypes.POINTER(w.DWORD)
    declarations = {
        "OpenProcess": ((w.DWORD, w.BOOL, w.DWORD), w.HANDLE),
        "CloseHandle": ((w.HANDLE,), w.BOOL),
        "QueryFullProcessImageNameW": ((w.HANDLE, w.DWORD, w.LPWSTR, dword_pointer), w.BOOL),
        "K32EnumProcessModules": ((w.HANDLE, ctypes.POINTER(w.HMODULE), w.DWORD, dword_pointer), w.BOOL),
        "K32GetModuleFileNameExW": ((w.HANDLE, w.HMODULE, w.LPWSTR, w.DWORD), w.DWORD),
        "ReadProcessMemory": ((w.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, size_pointer), w.BOOL),
    }
    for name, (argument_types, return_type) in declarations.items():
        function = getattr(api, name)
        function.argtypes = argument_types
        function.restype = return_type
    return api


def _check(result) -> None:
    if not result:
        raise ctypes.WinError(ctypes.get_last_error())


class GameClockReader:
    """Read two scalar fields from one exact-build game instance by PID."""

    def __init__(self, pid: int) -> None:
        if type(pid) is not int or not 0 < pid < 2**32:
            raise ValueError("pid must be a positive Windows process ID")
        self._api = _game_reader_api()
        self._handle = self._api.OpenProcess(_QUERY_AND_READ, False, pid)
        _check(self._handle)
        try:
            self._module_base = self._verify_target()
        except BaseException:
            self.close()
            raise

    def _verify_target(self) -> int:
        image_path = ctypes.create_unicode_buffer(32768)
        capacity = wintypes.DWORD(len(image_path))
        _check(self._api.QueryFullProcessImageNameW(self._handle, 0, image_path, ctypes.byref(capacity)))
        executable = Path(image_path.value)
        if executable.name.lower() != "doorkickers2.exe":
            raise OSError("the requested PID is not DoorKickers2.exe")
        with executable.open("rb") as file:
            if file_digest(file, "sha256").hexdigest() != _EXE_SHA256:
                raise OSError("the target executable does not match the pinned DK2 build")

        main_module = wintypes.HMODULE()
        needed = wintypes.DWORD()
        _check(self._api.K32EnumProcessModules(
            self._handle, ctypes.byref(main_module), ctypes.sizeof(main_module), ctypes.byref(needed),
        ))
        if main_module.value is None:
            raise OSError("the game's executable module is missing")
        module_path = ctypes.create_unicode_buffer(len(image_path))
        _check(self._api.K32GetModuleFileNameExW(self._handle, main_module, module_path, len(module_path)))
        if not executable.samefile(module_path.value):
            raise OSError("the process's main module does not match the validated executable")
        return main_module.value

    def _read_integer(self, address: int, layout: struct.Struct) -> int:
        buffer = ctypes.create_string_buffer(layout.size)
        bytes_read = ctypes.c_size_t()
        _check(self._api.ReadProcessMemory(self._handle, address, buffer, layout.size, ctypes.byref(bytes_read)))
        if bytes_read.value != layout.size:
            raise OSError("incomplete game clock read")
        return layout.unpack(buffer)[0]

    def sample(self) -> ClockSample | None:
        """Return a sample or None when there is no stable client object."""
        if self._handle is None:
            raise OSError("game clock reader is closed")
        slot = self._module_base + _CLIENT_INSTANCE_RVA
        client = self._read_integer(slot, _POINTER)
        if client == 0:
            return None

        state_address = client + _GAME_STATE_OFFSET
        try:
            state = self._read_integer(state_address, _INTEGER)
            game_time_ms = self._read_integer(client + _GAME_TIME_OFFSET, _INTEGER)
            sampled_at = perf_counter_ns()
            if client != self._read_integer(slot, _POINTER) or state != self._read_integer(state_address, _INTEGER):
                return None
        except OSError:
            if client != self._read_integer(slot, _POINTER):
                return None  # The original object may have been freed before the recheck.
            raise
        if game_time_ms < 0:
            raise OSError("the game clock did not contain a nonnegative time")
        return ClockSample(sampled_at, game_time_ms, EngineState(state))

    def close(self) -> None:
        if self._handle is not None:
            self._api.CloseHandle(self._handle)
            self._handle = None

    def __enter__(self):
        return self

    def __exit__(self, *_exc_info) -> None:
        self.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pid", type=int, required=True)
    parser.add_argument("--seconds", type=float, default=5)
    parser.add_argument("--hz", type=float, default=20)
    options = parser.parse_args()
    if not isfinite(options.seconds) or options.seconds <= 0:
        parser.error("--seconds must be positive and finite")
    if not isfinite(options.hz) or options.hz <= 0:
        parser.error("--hz must be positive and finite")

    with GameClockReader(options.pid) as reader:
        start = perf_counter_ns()
        deadline = start
        period_ns = max(1, round(1e9 / options.hz))
        stop = start + round(options.seconds * 1e9)
        print("elapsed_s,game_time_ms,engine_state", flush=True)
        while (now := perf_counter_ns()) < stop:
            sample = reader.sample()
            if sample is None:
                print(f"{(now - start) / 1e9:.6f},,UNAVAILABLE", flush=True)
            else:
                sampled_s = (sample.monotonic_ns - start) / 1e9
                print(f"{sampled_s:.6f},{sample.game_time_ms},{sample.engine_state.name}", flush=True)
            deadline = min(stop, deadline + period_ns)
            after_sample = perf_counter_ns()
            if deadline < after_sample:
                deadline = after_sample
            sleep((deadline - after_sample) / 1e9)


if __name__ == "__main__":
    main()
