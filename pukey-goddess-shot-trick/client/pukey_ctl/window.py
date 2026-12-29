"""向游戏窗口投递一次按键消息（PostMessage，不切换前台）。只用于启动提示页等直接收系统按键的界面。
  python -m pukey_ctl.window [space|return|escape]
"""
import ctypes
import sys
import time
from ctypes import wintypes

u = ctypes.windll.user32
VK = {"space": 0x20, "return": 0x0D, "escape": 0x1B}


def find() -> int:
    out = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _):
        b = ctypes.create_unicode_buffer(256)
        u.GetClassNameW(h, b, 256)
        if b.value == "UnrealWindow":
            u.GetWindowTextW(h, b, 256)
            t = b.value.strip()
            if t.startswith("PUKEY GODDESS") or t.startswith("酒鬼女神"):
                out.append(h)
        return True

    u.EnumWindows(cb, 0)
    return out[0] if out else 0


def press(key: str = "space") -> bool:
    h = find()
    if not h:
        return False
    vk = VK[key]
    sc = u.MapVirtualKeyW(vk, 0)
    u.PostMessageW(h, 0x0100, vk, 1 | sc << 16)
    time.sleep(0.05)
    u.PostMessageW(h, 0x0101, vk, 1 | sc << 16 | 0xC0000000)
    return True


if __name__ == "__main__":
    print("ok" if press(*(sys.argv[1:2] or ["space"])) else "window not found")
