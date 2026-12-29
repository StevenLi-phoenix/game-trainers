"""Check XTEST input isolation using only two private, disposable Xvfb servers."""

from contextlib import contextmanager
import ctypes as c
from ctypes.util import find_library
from dataclasses import dataclass
import json
import os
from secrets import token_bytes
from select import select
import shutil
import struct
import subprocess
import sys
import tempfile


_AUTH = b"MIT-MAGIC-COOKIE-1"
_INPUT_MASK = (1 << 2) | (1 << 3) | (1 << 6)
_EVENT_NAMES = {4: "button_press", 5: "button_release", 6: "motion"}


class XEvent(c.Union):
    _fields_ = [("type", c.c_int), ("storage", c.c_long * 24)]


@dataclass(frozen=True)
class Target:
    name: str
    pid: int
    display: int
    root: int
    window: int
    xtest_version: str


def _load_apis():
    display = c.c_void_p
    window = c.c_ulong
    integer = c.c_int
    integer_out = c.POINTER(integer)
    window_out = c.POINTER(window)
    uint = c.c_uint
    libraries = (
        ("X11", "libX11.so.6", {
            "XSetAuthorization": (None, c.c_char_p, integer, c.c_char_p, integer),
            "XOpenDisplay": (display, c.c_char_p),
            "XCloseDisplay": (integer, display),
            "XDefaultRootWindow": (window, display),
            "XCreateSimpleWindow": (
                window, display, window, integer, integer, uint, uint, uint, window, window,
            ),
            "XSelectInput": (integer, display, window, c.c_long),
            "XMapWindow": (integer, display, window),
            "XSync": (integer, display, integer),
            "XQueryPointer": (
                integer, display, window, window_out, window_out,
                integer_out, integer_out, integer_out, integer_out, c.POINTER(uint),
            ),
            "XCheckWindowEvent": (integer, display, window, c.c_long, c.POINTER(XEvent)),
        }),
        ("Xtst", "libXtst.so.6", {
            "XTestQueryExtension": (integer, display, *([integer_out] * 4)),
            "XTestFakeMotionEvent": (integer, display, integer, integer, integer, c.c_ulong),
            "XTestFakeButtonEvent": (integer, display, uint, integer, c.c_ulong),
        }),
    )
    apis = []
    for library, fallback, signatures in libraries:
        api = c.CDLL(find_library(library) or fallback)
        for name, (result, *arguments) in signatures.items():
            function = getattr(api, name)
            function.restype = result
            function.argtypes = arguments
        apis.append(api)
    return apis


@contextmanager
def _scratch_server(xvfb: str):
    with tempfile.NamedTemporaryFile(prefix="dk2-xvfb-auth-") as authority:
        cookie = token_bytes(16)
        # FamilyWild permits Xvfb to assign the display number after startup.
        authority.write(struct.pack(">H", 65535))
        for field in (b"", b"", _AUTH, cookie):
            authority.write(struct.pack(">H", len(field)) + field)
        authority.flush()
        with tempfile.TemporaryFile() as errors:
            read_fd, write_fd = os.pipe()
            with os.fdopen(read_fd, "rb", buffering=0) as ready:
                try:
                    server = subprocess.Popen(
                        [xvfb, "-displayfd", str(write_fd), "-screen", "0", "320x240x24",
                         "-nolisten", "tcp", "-auth", authority.name, "-noreset"],
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errors,
                        pass_fds=(write_fd,),
                    )
                finally:
                    os.close(write_fd)
                try:
                    ready_bytes = ready.read(32) if select([ready], [], [], 8)[0] else b""
                    number = ready_bytes.strip()
                    if not number.isdigit() or server.poll() is not None:
                        errors.seek(0)
                        detail = errors.read(4096).decode(errors="replace").strip()
                        raise RuntimeError(f"private Xvfb did not start: {detail or 'no display ID'}")
                    yield f":{int(number)}", cookie, server.pid
                finally:
                    if server.poll() is None:
                        server.terminate()
                        try:
                            server.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            server.kill()
                            server.wait(timeout=3)


@contextmanager
def _dummy_target(x11, xtst, xvfb):
    with _scratch_server(xvfb) as (name, cookie, pid):
        x11.XSetAuthorization(_AUTH, len(_AUTH), cookie, len(cookie))
        display = x11.XOpenDisplay(name.encode("ascii"))
        if not display:
            raise RuntimeError(f"could not open private display {name}")
        try:
            event_base, error_base, major, minor = (c.c_int() for _ in range(4))
            if not xtst.XTestQueryExtension(
                display, c.byref(event_base), c.byref(error_base), c.byref(major), c.byref(minor),
            ):
                raise RuntimeError(f"XTEST is absent on {name}")
            root = x11.XDefaultRootWindow(display)
            window = x11.XCreateSimpleWindow(display, root, 0, 0, 240, 180, 0, 0, 0)
            x11.XSelectInput(display, window, _INPUT_MASK)
            x11.XMapWindow(display, window)
            x11.XSync(display, 0)
            yield Target(name, pid, display, root, window, f"{major.value}.{minor.value}")
        finally:
            x11.XCloseDisplay(display)


def _pointer(x11, target):
    root, window = c.c_ulong(), c.c_ulong()
    root_x, root_y, local_x, local_y = (c.c_int() for _ in range(4))
    mask = c.c_uint()
    same_screen = x11.XQueryPointer(
        target.display, target.root, c.byref(root), c.byref(window),
        c.byref(root_x), c.byref(root_y), c.byref(local_x), c.byref(local_y), c.byref(mask),
    )
    if not same_screen or root.value != target.root or window.value != target.window:
        raise RuntimeError(f"pointer left the test window on {target.name}")
    return root_x.value, root_y.value


def _events(x11, target):
    event = XEvent()
    events = []
    while x11.XCheckWindowEvent(target.display, target.window, _INPUT_MASK, c.byref(event)):
        events.append(_EVENT_NAMES[event.type])
    return events


def _move(xtst, target, x, y):
    if not xtst.XTestFakeMotionEvent(target.display, 0, x, y, 0):
        raise RuntimeError(f"XTEST pointer request failed on {target.name}")


def _click_and_observe(x11, xtst, target, other, destination):
    before = {item.name: _pointer(x11, item) for item in (target, other)}
    _move(xtst, target, *destination)
    for pressed in (1, 0):
        if not xtst.XTestFakeButtonEvent(target.display, 1, pressed, 0):
            raise RuntimeError(f"XTEST button request failed on {target.name}")
    x11.XSync(target.display, 0)
    after = {item.name: _pointer(x11, item) for item in (target, other)}
    events = {item.name: _events(x11, item) for item in (target, other)}
    if after != (before | {target.name: destination}):
        raise RuntimeError(f"unexpected pointer movement: before={before}, after={after}")
    if events != {target.name: ["motion", "button_press", "button_release"], other.name: []}:
        raise RuntimeError(f"unexpected dummy-window events: {events}")
    return {"target": target.name, "before": before, "after": after, "events": events}


def main():
    if sys.platform != "linux":
        raise SystemExit("This probe requires Linux with Xvfb, libX11 and libXtst.")
    xvfb = shutil.which("Xvfb")
    if xvfb is None:
        raise SystemExit("Xvfb is not available on PATH.")
    x11, xtst = _load_apis()
    with _dummy_target(x11, xtst, xvfb) as first, _dummy_target(x11, xtst, xvfb) as second:
        if first.name == second.name:
            raise RuntimeError("Xvfb did not allocate distinct displays")
        for target, position in ((first, (20, 30)), (second, (55, 65))):
            _move(xtst, target, *position)
            x11.XSync(target.display, 0)
            if _pointer(x11, target) != position:
                raise RuntimeError(f"could not initialize pointer on {target.name}")
            _events(x11, target)
        observations = [
            _click_and_observe(x11, xtst, first, second, (100, 110)),
            _click_and_observe(x11, xtst, second, first, (150, 120)),
        ]
        servers = [
            {"display": target.name, "xvfb_pid": target.pid, "xtest": target.xtest_version}
            for target in (first, second)
        ]
    print(json.dumps({"passed": True, "servers": servers, "observations": observations}, indent=2))


if __name__ == "__main__":
    main()
