"""在游戏窗口上显示 DeepSeek 的光标，给看画面的人看：平滑跟着它的操作移动，点击有波纹，按住变色，滚轮有箭头。

只是一个鼠标穿透的小窗，不进模型看到的截图，也不碰真实鼠标，也不拖慢操作。游戏退出后自动关。用法：python cursor.py 游戏名
"""
import ctypes, sys, time
from collections import deque
from ctypes import wintypes as W
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import desk, seen as onscreen
from cursor_art import SIZE, TIP, frame

import tkinter as tk
from PIL import Image, ImageChops

game = sys.argv[1]
u, g = desk.u, ctypes.WinDLL("gdi32")
u.GetAncestor.restype = W.HWND
u.SetWindowLongPtrW.argtypes = (W.HWND, ctypes.c_int, ctypes.c_void_p)
u.GetDC.restype = g.CreateCompatibleDC.restype = W.HDC
u.GetDC.argtypes = (W.HWND,)
g.CreateCompatibleDC.argtypes = (W.HDC,)
g.CreateDIBSection.restype = W.HBITMAP
g.CreateDIBSection.argtypes = (W.HDC, ctypes.c_void_p, W.UINT, ctypes.POINTER(ctypes.c_void_p), W.HANDLE, W.DWORD)
g.SelectObject.argtypes = (W.HDC, W.HGDIOBJ)
u.UpdateLayeredWindow.argtypes = (W.HWND, W.HDC, ctypes.c_void_p, ctypes.c_void_p, W.HDC, ctypes.c_void_p, W.DWORD,
                                  ctypes.c_void_p, W.DWORD)

root = tk.Tk()
root.withdraw()
root.overrideredirect(True)
root.title("DeepSeek 的光标（llm-desk 开的，游戏退出后自动关）")
root.geometry(f"{SIZE}x{SIZE}")
root.update_idletasks()
hwnd = u.GetAncestor(root.winfo_id(), 2)
# 不激活、不进任务栏、鼠标穿透、逐像素透明
u.SetWindowLongW(hwnd, -20, u.GetWindowLongW(hwnd, -20) | 0x08000000 | 0x00000080 | 0x00000020 | 0x00080000)

head = (ctypes.c_uint32 * 10)(40, SIZE, ctypes.c_uint32(-SIZE).value, 1 | 32 << 16)
bits, dc = ctypes.c_void_p(), g.CreateCompatibleDC(None)
g.SelectObject(dc, g.CreateDIBSection(dc, head, 0, ctypes.byref(bits), None, 0))
size, zero, blend = W.SIZE(SIZE, SIZE), W.POINT(0, 0), (ctypes.c_ubyte * 4)(0, 0, 255, 1)
drawn, raw = None, {}


def paint(key):
    """换一张图；同样的图只算一次。"""
    global drawn
    if key == drawn:
        return
    if key not in raw:
        r, gr, b, a = frame(*key).split()
        raw[key] = Image.merge("RGBA", [ImageChops.multiply(x, a) for x in (b, gr, r)] + [a]).tobytes()
    ctypes.memmove(bits, raw[key], SIZE * SIZE * 4)
    u.UpdateLayeredWindow(hwnd, None, None, ctypes.byref(size), dc, ctypes.byref(zero), 0, blend, 2)
    drawn = key


NAMES = {0x201: "left", 0x204: "right", 0x207: "middle"}
todo, seen = deque(), None
GLIDE = 0.1  # 与 desk.click 里移动到按下的间隔一致：光标到位的那一刻正好真的点下去
x, y, leg = 0.0, 0.0, (0.0, 0.0, 0.0)
target, held, wave, spin, hold_until = None, None, None, (0, 0.0), 0.0
window, checked, active = None, 0.0, 0.0


def aim(px, py, now):
    """换目标：从现在的位置重新滑，GLIDE 秒内到位。"""
    global target, leg
    if target != (px, py):
        target, leg = (px, py), (x, y, now)


def follow(now):
    """先快后慢地滑到目标，时间固定，远近都一样。"""
    global x, y
    t = min(1.0, (now - leg[2]) / GLIDE)
    k = 1 - (1 - t) ** 3
    x, y = leg[0] + (target[0] - leg[0]) * k, leg[1] + (target[1] - leg[1]) * k


def step(now):
    """按顺序演动作：移动可以合并，点击要等光标滑到位再演。"""
    global target, held, wave, spin, hold_until, x, y, leg
    if len(todo) > 60:  # 落后太多就直接追上
        while len(todo) > 10:
            kind, px, py = todo.popleft()
            if kind != 0x20A:
                target = (px, py)
                held = NAMES.get(kind, None if kind in (0x202, 0x205, 0x208) else held)
        x, y = target
        leg = (x, y, 0.0)
    while todo and now >= hold_until:
        kind, px, py = todo[0]
        if kind == 0x20A:
            spin = (px, now + 0.45)
        else:
            if target is None:
                x, y = px, py
            aim(px, py, now)
            follow(now)
            if kind != 0x200:
                if abs(px - x) + abs(py - y) > 1:
                    return  # 还没滑到
                held = NAMES.get(kind)
                if held:
                    wave, hold_until = (held, now), now + 0.08  # 按下的样子至少让人看清
            elif held and abs(px - x) + abs(py - y) > 40:
                return  # 拖动时沿着它真正走过的路线走
        todo.popleft()


def tick():
    global seen, window, checked, active, wave
    now = time.time()
    if now - checked > 1 or not window:
        checked = now
        if not desk.pid(game):
            root.destroy()
            return
        h = desk.window(game)
        if h and h != window:
            u.SetWindowLongPtrW(hwnd, -8, h)
            window, seen = h, None
    if not window:
        root.after(500, tick)
        return
    fresh, seen = desk.acts(window, seen)
    todo.extend(fresh)
    step(now)
    if target:
        follow(now)
        moving = todo or now - leg[2] < GLIDE
        if wave and now - wave[1] > 0.45:
            wave = None
        if fresh or moving or wave or now < spin[1]:
            active = now
        look = (held, (wave[0], min(9, int((now - wave[1]) / 0.05))) if wave else None, spin[0] if now < spin[1] else 0)
        paint(look)
        onscreen.put_cursor(game, x, y, look)
        if u.IsIconic(window):
            u.ShowWindow(hwnd, 0)
        else:
            pt = W.POINT(round(x), round(y))
            u.ClientToScreen(window, ctypes.byref(pt))
            u.SetWindowPos(hwnd, 0, pt.x - TIP, pt.y - TIP, SIZE, SIZE, 0x0010 | 0x0004 | 0x0040)
    root.after(12 if now - active < 0.5 else 25, tick)  # 没动作时少刷新


root.after(100, tick)
root.mainloop()
