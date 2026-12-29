"""Python client for the HowToFishBot BepInEx plugin (line-delimited JSON over TCP, 127.0.0.1:47800).

    from bot.client import GameClient
    g = GameClient()
    s = g.state()                      # dict snapshot (see docs/notes.md)
    g.key_down("W"); time.sleep(1); g.key_up("W")
    g.tap("Space")
    g.look_at(yaw=90, pitch=10)        # closed-loop, blocks until converged (mouse-delta input only)
    g.look_at(target=(10, 2, 5))
    g.click("left")
    g.teleport((x, y, z)); g.interact("Merchant")
    g.wait_until(lambda s: s["player"] and s["player"]["grounded"], timeout=10)

Every method raises GameError if the plugin returns ok=false (pass raise_on_error=False to get the raw dict).
"""
import glob
import json
import os
import socket
import threading
import time

from bot import paths

HOST = "127.0.0.1"
PORT = 47800
INSTANCE_DIR = paths.INSTANCE_DIR


def default_port():
    """Port used when GameClient(port=None): env HTF_PORT, else 47800."""
    try:
        return int(os.environ.get("HTF_PORT", PORT))
    except ValueError:
        return PORT


def _pid_alive(pid):
    """True only if pid is a LIVE 'How to Fish.exe' process (guards against pid reuse by unrelated processes)."""
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = ctypes.c_ulong()
            if not k32.GetExitCodeProcess(h, ctypes.byref(code)) or code.value != 259:  # STILL_ACTIVE
                return False
            buf = ctypes.create_unicode_buffer(1024)
            n = ctypes.c_ulong(1024)
            if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
                return os.path.basename(buf.value).lower() == "how to fish.exe"
            return True
        finally:
            k32.CloseHandle(h)
    except Exception:
        return True


def instances():
    """Running game instances registered by the mod: [{pid, port, started, save_name, ...}] (dead pids filtered out)."""
    res = []
    for f in glob.glob(os.path.join(INSTANCE_DIR, "*.json")):
        try:
            with open(f, encoding="utf-8") as fh:
                d = json.load(fh)
            if _pid_alive(d["pid"]):
                res.append(d)
            else:  # stale registration of a dead (or reused) pid: remove it
                try:
                    os.remove(f)
                except OSError:
                    pass
        except Exception:
            continue
    return sorted(res, key=lambda d: d["port"])


def find_instance(save_name=None, port=None, pid=None):
    for d in instances():
        if port is not None and d["port"] != port:
            continue
        if pid is not None and d["pid"] != pid:
            continue
        if save_name is not None and (d.get("save_name") or "").lower() != save_name.lower():
            continue
        return d
    return None


class GameError(RuntimeError):
    def __init__(self, msg, resp=None):
        super().__init__(msg)
        self.resp = resp


class GameClient:
    def __init__(self, host=HOST, port=None, timeout=15.0, autoconnect=True):
        """port=None -> env HTF_PORT or 47800 (the first game instance); a 2nd instance listens on 47801, ..."""
        if port is None:
            port = default_port()
        self.host, self.port, self.timeout = host, int(port), timeout
        self._sock = None
        self._buf = b""
        self._id = 0
        self._lock = threading.RLock()
        if autoconnect:
            self.connect()

    # ------------------------------------------------------------------ transport
    def connect(self, retries=1, delay=1.0):
        last = None
        for i in range(max(1, retries)):
            try:
                self.close()
                s = socket.create_connection((self.host, self.port), timeout=self.timeout)
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                s.settimeout(self.timeout)
                self._sock, self._buf = s, b""
                return self
            except OSError as e:
                last = e
                time.sleep(delay)
        raise ConnectionError("cannot connect to %s:%d (%s) - is the game running with the plugin loaded?" % (self.host, self.port, last))

    def close(self):
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        self._sock = None

    def wait_for_server(self, timeout=120.0, poll=1.0):
        """Block until the plugin answers a ping (e.g. after (re)launching the game)."""
        end = time.time() + timeout
        while time.time() < end:
            try:
                self.connect()
                self.call("ping", _timeout=3)
                return True
            except (OSError, ConnectionError, GameError):
                time.sleep(poll)
        raise TimeoutError("plugin did not come up within %.0fs" % timeout)

    def call(self, cmd, raise_on_error=True, _timeout=None, **kw):
        """Send one command, return the response dict. Reconnects once if the socket died."""
        with self._lock:
            for attempt in (0, 1):
                try:
                    if self._sock is None:
                        self.connect()
                    self._id += 1
                    rid = self._id
                    msg = dict(kw)
                    msg["cmd"] = cmd
                    msg["id"] = rid
                    self._sock.settimeout(_timeout or self.timeout)
                    self._sock.sendall((json.dumps(msg) + "\n").encode("utf-8"))
                    while True:
                        line = self._readline()
                        resp = json.loads(line)
                        if resp.get("id") == rid:
                            break  # drop stale responses from earlier timed-out requests
                    break
                except (OSError, ConnectionError) as e:
                    self.close()
                    if attempt == 1:
                        raise ConnectionError("connection to game lost: %s" % e)
            if raise_on_error and not resp.get("ok", False):
                raise GameError("%s: %s" % (cmd, resp.get("error", resp)), resp)
            return resp

    def _readline(self):
        while b"\n" not in self._buf:
            chunk = self._sock.recv(65536)
            if not chunk:
                raise ConnectionError("socket closed")
            self._buf += chunk
        line, self._buf = self._buf.split(b"\n", 1)
        return line.decode("utf-8")

    @classmethod
    def for_save(cls, save_name, **kw):
        """Connect to the running instance that has `save_name` loaded."""
        d = find_instance(save_name=save_name)
        if not d:
            raise ConnectionError("no running game instance has save %r (instances: %s)" % (save_name, instances()))
        return cls(port=d["port"], **kw)

    # ------------------------------------------------------------------ state / RE
    def ping(self):
        return self.call("ping")

    def screenshot(self, path=None, scale=1.0):
        """Mod-side screenshot of THIS instance (works when the window is covered/unfocused). Path must be under paths.WORK_DIR."""
        kw = {"scale": scale}
        if path:
            kw["path"] = path
        return self.call("screenshot", **kw)["path"]

    def state(self, **opts):
        """Snapshot. opts: radius, max_creatures, creatures/npcs/items/interactables (bool), item_radius, ..."""
        return self.call("state", **opts)

    def inspect(self, type_name, **kw):
        return self.call("inspect", type=type_name, **kw)

    def find(self, name=None, component=None, **kw):
        if name is not None:
            kw["name"] = name
        if component is not None:
            kw["component"] = component
        return self.call("find", **kw)

    def interactables(self, **kw):
        return self.call("interactables", **kw)["interactables"]

    def actions(self):
        return self.call("actions")

    def ui(self):
        return self.call("ui")

    def wait_until(self, predicate, timeout=30.0, poll=0.1, **state_opts):
        """Poll state() until predicate(state) is truthy; returns that state, raises TimeoutError otherwise."""
        end = time.time() + timeout
        last = None
        while True:
            last = self.state(**state_opts)
            try:
                if predicate(last):
                    return last
            except (KeyError, TypeError):
                pass
            if time.time() >= end:
                raise TimeoutError("wait_until timed out after %.1fs" % timeout)
            time.sleep(poll)

    # ------------------------------------------------------------------ input
    def key_down(self, key):
        return self.call("key_down", key=key)

    def key_up(self, key):
        return self.call("key_up", key=key)

    def tap(self, key, ms=80, wait=True):
        return self.call("tap", key=key, ms=ms, wait=wait)

    def hold(self, key, seconds):
        self.key_down(key)
        try:
            time.sleep(seconds)
        finally:
            self.key_up(key)

    def mouse_button(self, button="left", down=True):
        return self.call("mouse_button", button=button, down=down)

    def click(self, button="left", ms=80, wait=True):
        return self.call("click", button=button, ms=ms, wait=wait)

    def mouse_move(self, x, y):
        """Absolute pointer position in Unity screen pixels (origin bottom-left)."""
        return self.call("mouse_move", x=x, y=y)

    def click_at(self, x, y, button="left"):
        return self.call("click_at", x=x, y=y, button=button)

    def mouse_delta(self, dx, dy, frames=1):
        return self.call("mouse_delta", dx=dx, dy=dy, frames=frames)

    def scroll(self, dy, dx=0):
        """Mouse wheel; Windows reports 120 per notch."""
        return self.call("scroll", dx=dx, dy=dy)

    def text(self, s):
        return self.call("text", text=s)

    def release_all(self):
        return self.call("release_all")

    def look_at(self, yaw=None, pitch=None, target=None, tolerance=0.1, timeout=4.0, wait=True, **kw):
        """Closed-loop aim via injected mouse deltas. yaw/pitch in degrees (Unity convention: pitch>0 looks DOWN),
        or target=(x,y,z) world position. Returns {'ok', 'status', 'err_yaw', 'err_pitch', 'elapsed'}."""
        args = dict(tolerance=tolerance, timeout=timeout, wait=wait, **kw)
        if target is not None:
            args["target"] = list(target)
        if yaw is not None:
            args["yaw"] = yaw
        if pitch is not None:
            args["pitch"] = pitch
        return self.call("look_at", raise_on_error=False, _timeout=timeout + 6, **args)

    def look_cancel(self):
        return self.call("look_cancel")

    # ------------------------------------------------------------------ movement / reach (see README, scope)
    def teleport(self, pos, yaw=None):
        kw = {"pos": list(pos)}
        if yaw is not None:
            kw["yaw"] = yaw
        return self.call("teleport", **kw)

    def interact(self, target, kind=None):
        """target: interactable/item instance id (int) or a name substring."""
        kw = {"target": target}
        if kind:
            kw["kind"] = kind
        return self.call("interact", **kw)


if __name__ == "__main__":
    g = GameClient()
    print(json.dumps(g.state(), indent=1)[:4000])


# ---------------------------------------------------------------------------------------------------------------
# OS-level typing helper. TMP_InputField (menu text fields) reads characters from Unity's IMGUI event queue, which is
# fed by real OS WM_CHAR messages, NOT by Input System text events - so typing into menu fields needs SendInput and the
# game window in the foreground. (Gameplay input never needs this: use the Input System injection above.)
# ---------------------------------------------------------------------------------------------------------------
import ctypes
from ctypes import wintypes

_ULONG_PTR = ctypes.c_size_t


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", _ULONG_PTR)]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", _ULONG_PTR)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


def os_type_text(text, delay=0.03, focus=True, pid=None):
    """Type text with OS-level Unicode SendInput into the focused game window (menu text fields)."""
    if focus:
        try:
            from tools.screenshot import find_game_window, focus_window
            h = find_game_window(pid=pid)
            if h:
                focus_window(h)
        except Exception:
            pass
    for ch in text:
        for flags in (0x0004, 0x0004 | 0x0002):  # KEYEVENTF_UNICODE down / up
            inp = _INPUT(type=1, u=_INPUTUNION(ki=_KEYBDINPUT(0, ord(ch), flags, 0, 0)))
            ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(inp))
        time.sleep(delay)


def os_key(vk, down_ms=40):
    """OS-level key press by virtual-key code (e.g. 0x0D Enter, 0x08 Backspace)."""
    for flags in (0, 0x0002):
        inp = _INPUT(type=1, u=_INPUTUNION(ki=_KEYBDINPUT(vk, 0, flags, 0, 0)))
        ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(inp))
        time.sleep(down_ms / 1000.0)
