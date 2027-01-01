"""记住游戏窗口上次的位置和大小：watch() 边玩边记，restore() 下次打开时摆回去。"""
import ctypes, json, threading, time
from ctypes import wintypes
from pathlib import Path

u = ctypes.windll.user32
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except OSError:
    pass


def window(pid):
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(h, _):
        p = wintypes.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(p))
        if p.value == pid and u.IsWindowVisible(h) and u.GetWindowTextLengthW(h):
            found.append(h)
        return True

    u.EnumWindows(each, 0)
    return found[0] if found else None


def save(pid, path):
    h = window(pid)
    r = wintypes.RECT()
    if h and not u.IsIconic(h) and u.GetWindowRect(h, ctypes.byref(r)):
        Path(path).write_text(json.dumps([r.left, r.top, r.right - r.left, r.bottom - r.top]), "utf-8")
        return True
    return False


def restore(pid, path):
    h, f = window(pid), Path(path)
    if not h or not f.exists():
        return False
    x, y, w, hh = json.loads(f.read_text("utf-8"))
    r = wintypes.RECT(x, y, x + w, y + hh)
    if not u.MonitorFromRect(ctypes.byref(r), 0):  # 那块屏幕不在了
        return False
    return bool(u.SetWindowPos(h, 0, x, y, w, hh, 0x0010 | 0x0004))  # 不抢焦点、不改层级


def watch(pid, path, every=5):
    def loop():
        while window(pid):
            save(pid, path)
            time.sleep(every)

    threading.Thread(target=loop, daemon=True).start()


if __name__ == "__main__":  # 给已经开着的游戏补记：python winpos.py <pid> <文件>
    import sys
    while window(int(sys.argv[1])):
        save(int(sys.argv[1]), sys.argv[2])
        time.sleep(5)
