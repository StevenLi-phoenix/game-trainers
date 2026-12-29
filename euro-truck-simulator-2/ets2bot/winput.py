"""Low-level Windows input for the ETS2 window (SendInput, no window/focus changes).

ETS2 hides the system cursor and keeps it pinned to the window centre; its UI cursor
moves by *relative* raw-input deltas and is clamped at the window edges. So an absolute
UI position is reached by pushing the cursor into the top-left corner first and then
moving by a calibrated relative delta (`MOUSE_GAIN` game-pixels per mickey).
"""
from __future__ import annotations

import ctypes
import time
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_WHEEL = 0x0800
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008
KEYEVENTF_EXTENDEDKEY = 0x0001

ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _U(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


GAME_TITLE = "Euro Truck Simulator 2"
user32.GetForegroundWindow.restype = wintypes.HWND
user32.FindWindowW.restype = wintypes.HWND
user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)


class NotFocused(RuntimeError):
    """The game is not the foreground window; input was NOT sent (it would land in another app,
    e.g. an ESC into the terminal running the bot)."""


def game_focused() -> bool:
    h = user32.FindWindowW(None, GAME_TITLE)
    return bool(h) and user32.GetForegroundWindow() == h


def _send(*inputs: INPUT) -> None:
    # hard guard: never inject input into any window other than the game
    if not game_focused():
        raise NotFocused("game window is not in the foreground; refusing to send input")
    arr = (INPUT * len(inputs))(*inputs)
    n = user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))
    if n != len(inputs):
        raise OSError(ctypes.get_last_error(), "SendInput failed")


def _mouse(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> INPUT:
    inp = INPUT(type=INPUT_MOUSE)
    inp.mi = MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, 0)
    return inp


def move_rel(dx: int, dy: int, step: int = 120, delay: float = 0.004) -> None:
    """Relative move split into small steps so the game sees every delta."""
    while dx or dy:
        sx = max(-step, min(step, dx))
        sy = max(-step, min(step, dy))
        _send(_mouse(MOUSEEVENTF_MOVE, sx, sy))
        dx -= sx
        dy -= sy
        time.sleep(delay)


def click(button: str = "left", hold: float = 0.05) -> None:
    down, up = (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP) if button == "left" else (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP)
    _send(_mouse(down))
    time.sleep(hold)
    _send(_mouse(up))


def wheel(clicks: int) -> None:
    _send(_mouse(MOUSEEVENTF_WHEEL, data=120 * clicks))


# --- keyboard (scan codes; DirectInput/raw-input games ignore VK-only events) ---
SCAN = {
    "esc": 0x01, "1": 0x02, "2": 0x03, "3": 0x04, "4": 0x05, "5": 0x06, "6": 0x07, "7": 0x08, "8": 0x09,
    "9": 0x0A, "0": 0x0B, "tab": 0x0F, "q": 0x10, "w": 0x11, "e": 0x12, "r": 0x13, "t": 0x14, "y": 0x15,
    "u": 0x16, "i": 0x17, "o": 0x18, "p": 0x19, "enter": 0x1C, "lctrl": 0x1D, "a": 0x1E, "s": 0x1F,
    "d": 0x20, "f": 0x21, "g": 0x22, "h": 0x23, "j": 0x24, "k": 0x25, "l": 0x26, "lshift": 0x2A,
    "z": 0x2C, "x": 0x2D, "c": 0x2E, "v": 0x2F, "b": 0x30, "n": 0x31, "m": 0x32, "space": 0x39,
    "f1": 0x3B, "f2": 0x3C, "f3": 0x3D, "f4": 0x3E, "f5": 0x3F, "f6": 0x40, "f7": 0x41, "f8": 0x42,
    "f9": 0x43, "f10": 0x44, "grave": 0x29, "lbracket": 0x1A, "rbracket": 0x1B, "backspace": 0x0E,
    "minus": 0x0C, "equals": 0x0D, "f11": 0x57, "f12": 0x58, "lalt": 0x38,
}
EXT = {"up": 0x48, "down": 0x50, "left": 0x4B, "right": 0x4D, "pgup": 0x49, "pgdn": 0x51,
       "home": 0x47, "end": 0x4F, "del": 0x53, "numenter": 0x1C}


def _key(name: str, up: bool) -> INPUT:
    flags = KEYEVENTF_SCANCODE | (KEYEVENTF_KEYUP if up else 0)
    if name in EXT:
        sc = EXT[name]
        flags |= KEYEVENTF_EXTENDEDKEY
    else:
        sc = SCAN[name]
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.ki = KEYBDINPUT(0, sc, flags, 0, 0)
    return inp


def key(name: str, hold: float = 0.06) -> None:
    _send(_key(name, False))
    time.sleep(hold)
    _send(_key(name, True))


KEYEVENTF_UNICODE = 0x0004


def type_text(text: str, delay: float = 0.03) -> None:
    """Type arbitrary (incl. CJK) text as WM_CHAR unicode events — for UI text fields."""
    for ch in text:
        for up in (False, True):
            inp = INPUT(type=INPUT_KEYBOARD)
            inp.ki = KEYBDINPUT(0, ord(ch), KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if up else 0), 0, 0)
            _send(inp)
        time.sleep(delay)


def key_down(name: str) -> None:
    _send(_key(name, False))


def key_up(name: str) -> None:
    _send(_key(name, True))


# --- ETS2 UI cursor ---
# Game-pixel coordinates are in the game's render resolution (2560x1440 here).
MOUSE_GAIN = 1.0  # game pixels per mickey; calibrated by scripts/calib_mouse.py


def ui_home() -> None:
    move_rel(-6000, -6000, step=400)
    time.sleep(0.05)


def ui_move(x: float, y: float) -> None:
    ui_home()
    move_rel(int(round(x / MOUSE_GAIN)), int(round(y / MOUSE_GAIN)))
    time.sleep(0.08)


def ui_click(x: float, y: float, settle: float = 0.15) -> None:
    ui_move(x, y)
    time.sleep(settle)
    click()


if __name__ == "__main__":
    import sys
    cmd = sys.argv[1]
    if cmd == "move":
        ui_move(float(sys.argv[2]), float(sys.argv[3]))
    elif cmd == "click":
        ui_click(float(sys.argv[2]), float(sys.argv[3]))
    elif cmd == "key":
        for k in sys.argv[2:]:
            key(k)
            time.sleep(0.15)
    elif cmd == "rel":
        move_rel(int(sys.argv[2]), int(sys.argv[3]))
