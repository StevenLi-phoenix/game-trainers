"""DeepSeek 每截一张图，就在那个游戏的画面边上闪一下蓝框（不含窗口标题栏），像手机截图，给看画面的人看。
不截图、直接读界面内容（文字、按钮、数值）时亮一圈又窄又淡的绿框：连着读就一直亮，不闪，停下几秒后慢慢隐去。所有游戏共用这一个程序。

截图的一方调 flash(游戏名)，读界面的调 flash(游戏名, read=True)，只是把共享内存里的计数加一，不等动画；蓝框是鼠标穿透的小窗，不进模型看到的截图。
用法：python snap.py（已经有一个在跑就直接退出；两分钟没有任何游戏开着也自动退出）
"""
import mmap, struct

_books = {}


def _book(game):
    if game not in _books:
        _books[game] = mmap.mmap(-1, 4, tagname=f"Local\\desk-snap-{game}")
    return _books[game]


def flash(game, read=False):
    try:
        m = _book(game + "~read" if read else game)
        struct.pack_into("<I", m, 0, (struct.unpack_from("<I", m, 0)[0] + 1) & 0xFFFFFFFF)
    except OSError:
        pass  # 只是给人看的，出错不能耽误截图


WIDE = {"": 34, "~read": 16}  # 边框多宽
DEEP = {"": 240, "~read": 110}  # 最深时的不透明度，满是 255
COLORS = {"": (10, 132, 255), "~read": (48, 209, 88)}  # 截图蓝，读界面绿


def picture(w, h, kind):
    """贴着画面边缘最深、越往里越浅，位置固定。预乘好的 BGRA。"""
    from PIL import Image, ImageChops

    wide, color = WIDE[kind], COLORS[kind]

    def ramp(n):  # 离两头多近就多深
        return bytes(round(255 * max(0.0, 1 - min(i, n - 1 - i) / wide) ** 1.8) for i in range(n))
    across = Image.frombytes("L", (w, 1), ramp(w)).resize((w, h))
    down = Image.frombytes("L", (1, h), ramp(h)).resize((w, h))
    alpha = ImageChops.screen(across, down)  # 四角自然接上，没有折线
    flat = [ImageChops.multiply(Image.new("L", (w, h), c), alpha) for c in color[::-1]]
    return Image.merge("RGBA", flat + [alpha]).tobytes()


def main():
    import ctypes, time
    from ctypes import wintypes as W
    from pathlib import Path
    import sys
    sys.path.insert(0, str(Path(__file__).parent))
    import desk, seen as onscreen
    import tkinter as tk

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.restype = W.HANDLE
    lock = k.CreateMutexW(None, False, "Local\\desk-snap-running")
    if ctypes.get_last_error() == 183:
        return
    u, g = desk.u, ctypes.WinDLL("gdi32")
    u.GetAncestor.restype = W.HWND
    u.SetWindowLongPtrW.argtypes = (W.HWND, ctypes.c_int, ctypes.c_void_p)
    u.IsWindow.argtypes = u.IsIconic.argtypes = (W.HWND,)
    g.CreateCompatibleDC.restype = W.HDC
    g.CreateCompatibleDC.argtypes = (W.HDC,)
    g.CreateDIBSection.restype = W.HBITMAP
    g.CreateDIBSection.argtypes = (W.HDC, ctypes.c_void_p, W.UINT, ctypes.POINTER(ctypes.c_void_p), W.HANDLE, W.DWORD)
    g.SelectObject.argtypes = (W.HDC, W.HGDIOBJ)
    g.SelectObject.restype = W.HGDIOBJ
    g.DeleteObject.argtypes = (W.HGDIOBJ,)
    u.UpdateLayeredWindow.argtypes = (W.HWND, W.HDC, ctypes.c_void_p, ctypes.c_void_p, W.HDC, ctypes.c_void_p, W.DWORD,
                                      ctypes.c_void_p, W.DWORD)
    RISE, FALL = 0.13, 0.42
    STAY, SLOW_IN, SLOW_OUT = 6.0, 0.4, 1.5  # 绿框：最后一次读完再亮多久；亮起、隐去各用几秒

    class Frame:
        def __init__(self, game, kind):
            self.game, self.kind, self.window, self.last, self.at, self.due = game, kind, None, 0.0, 9.0, 0  # due：还欠几下没闪
            self.read, self.glow = 0.0, 0.0  # 绿框：上次读界面的时刻；现在亮到几成
            self.seen = struct.unpack_from("<I", _book(game + kind), 0)[0]
            self.dc, self.bmp, self.size, self.shown, self.drawn = g.CreateCompatibleDC(None), None, None, False, None
            self.make()

        def make(self):
            self.top = tk.Toplevel(root)
            self.top.withdraw()
            self.top.overrideredirect(True)
            self.top.title(f"DeepSeek {'读界面时的绿框' if self.kind else '截图时的蓝框'}（llm-desk 开的，游戏都退出后自动关）")
            self.top.update_idletasks()
            self.h = u.GetAncestor(self.top.winfo_id(), 2)
            u.SetWindowLongW(self.h, -20, u.GetWindowLongW(self.h, -20) | 0x08000000 | 0x80 | 0x20 | 0x80000)
            self.shown = False

        def fit(self, w, h):
            """窗口大小变了才重画。"""
            if self.size == (w, h):
                return
            head = (ctypes.c_uint32 * 10)(40, w, ctypes.c_uint32(-h).value, 1 | 32 << 16)
            self.bits = ctypes.c_void_p()
            new = g.CreateDIBSection(self.dc, head, 0, ctypes.byref(self.bits), None, 0)
            g.SelectObject(self.dc, new)
            if self.bmp:
                g.DeleteObject(self.bmp)
            self.bmp, self.size = new, (w, h)
            ctypes.memmove(self.bits, picture(w, h, self.kind), w * h * 4)

        def find(self):
            if self.window and u.IsWindow(self.window):
                return True
            self.window = desk.window(self.game) if desk.pid(self.game) else None
            if self.window:
                if not u.IsWindow(self.h):  # 蓝框挂在游戏窗口名下，游戏一关系统就把它一起销毁；游戏重开时重建
                    self.make()
                u.SetWindowLongPtrW(self.h, -8, self.window)  # 跟着游戏窗口走，别的窗口盖住游戏时也盖住它
                self.fit(*desk.size(self.window))
            return bool(self.window)

        def tick(self, now):
            n, step, self.last = struct.unpack_from("<I", _book(self.game + self.kind), 0)[0], min(now - self.last, 0.2), now
            more, self.seen = (n - self.seen) & 0xFFFFFFFF, n
            if self.kind:  # 绿框常亮，不闪
                self.read = now if more else self.read
                self.glow = min(1.0, self.glow + step / SLOW_IN) if now - self.read < STAY else max(0.0, self.glow - step / SLOW_OUT)
                deep = self.glow
            else:  # 截几次闪几次；比闪得还快时最多欠 4 下，免得做完了还在闪
                self.due = min(self.due + more, 4) if self.window and not u.IsIconic(self.window) else 0
                self.at += step * (2.5 if self.due else 1)  # 后面还排着，这一下就闪快点（约 0.2 秒）
                if self.at >= RISE + FALL and self.due:
                    self.due, self.at = self.due - 1, 0.0
                t = self.at
                deep = t / RISE if t < RISE else max(0.0, 1 - (t - RISE) / FALL)  # 变深一次，再变浅一次
                deep = deep if t else 0.001
            if deep <= 0 or not self.window or u.IsIconic(self.window):
                if self.shown:
                    u.ShowWindow(self.h, 0)
                    self.shown = False
                    onscreen.put_frame(self.game, self.kind, 0)
                return False
            (w, h), at = desk.size(self.window), W.POINT(0, 0)
            if w < 50 or h < 50:
                return False
            u.ClientToScreen(self.window, ctypes.byref(at))
            self.fit(w, h)
            deep = round(DEEP[self.kind] * deep * deep * (3 - 2 * deep))
            onscreen.put_frame(self.game, self.kind, deep)
            look = deep, at.x, at.y, w, h
            if self.shown and look == self.drawn:  # 绿框稳稳亮着时不用重画
                return False
            self.drawn = look
            size, zero = W.SIZE(w, h), W.POINT(0, 0)
            u.UpdateLayeredWindow(self.h, None, ctypes.byref(at), ctypes.byref(size), self.dc, ctypes.byref(zero), 0,
                                  (ctypes.c_ubyte * 4)(0, 0, deep, 1), 2)
            u.SetWindowPos(self.h, 0, at.x, at.y, w, h, 0x0010 | 0x0004 | 0x0040)
            self.shown = True
            return True

    root = tk.Tk()
    root.withdraw()
    frames, state = {}, {"checked": 0.0, "alive": time.time()}

    def tick():
        now = time.time()
        if now - state["checked"] > 2:
            state["checked"] = now
            desk.reload()
            for x in desk.GAMES:  # 新登记的游戏当场补上
                for kind in ("~read", ""):  # 两种颜色各一层，蓝框闪的时候绿框不断
                    if (x, kind) not in frames:
                        frames[x, kind] = Frame(x, kind)
            for x in [x for x in frames if x[0] not in desk.GAMES]:
                frames.pop(x).top.destroy()
            if any([f.find() for f in frames.values()]):
                state["alive"] = now
            elif now - state["alive"] > 120:
                root.destroy()
                return
        busy = any([f.tick(now) for f in frames.values()])
        root.after(12 if busy else 30, tick)

    root.after(10, tick)
    root.mainloop()


if __name__ == "__main__":
    main()
