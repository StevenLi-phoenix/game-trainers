"""比赛周末里的赛车调校：从游戏内存读出完美值，并把当前滑块设成它。

只用 ReadProcessMemory / WriteProcessMemory 碰这一小块数据，不注入、不改代码。
每台车的结构（相对完美滑块的偏移，全是 float32 / int32）：
  -0x1C 完美倾向×5   -0x08 5,5   +0x00 完美滑块×5   +0x14 当前滑块×5   +0x28 当前倾向×5   +0x3C 5,5
  +0x158 电脑控制=1、玩家的车=0（+0x159 会随进站等状态变化，不能用来认车）   -0xB9C 车辆序号
（-0xFDC 有时是队内第几台，有时两台都是 0，不能用；1、2 号车按车辆序号先后分）
  -0xA64 车上正在用的那份：滑块×5、倾向×5、5,5，-0xA34 设置满意度×2（= 后面五项的平均），-0xA2C 五项满意度。还没出过车时是 0
倾向与滑块满足固定的线性公式，用它当指纹，所以不依赖赛道、车手、车队和内存地址。
"""
from __future__ import annotations

import ctypes as C
import ctypes.wintypes as W
import logging
import re
import struct
import threading
import time
import winsound
from dataclasses import dataclass

from .savefile import SaveError

log = logging.getLogger("trainer")

# 内存与数据库里的滑块顺序：前束、外倾、防倾杆、前翼、尾翼。(存档列名, 名称, 档数, 显示)
SLIDERS = [
    ("Toe", "前束角偏外", 20, lambda i: f"{i / 20:.2f}°"),
    ("Camber", "轮胎外倾角", 16, lambda i: f"-{2.7 + i / 20:.2f}°"),
    ("AntiRollBars", "防倾杆分配", 8, lambda i: f"{9 - i}:{1 + i}"),
    ("FrontWingAngle", "前翼角度", 20, lambda i: f"{i / 2:.1f}°"),
    ("RearWingAngle", "尾翼角度", 14, lambda i: f"{9 + i / 2:.1f}°"),
]
SHOW = (3, 4, 2, 1, 0)  # 游戏界面里的顺序
# 五条倾向（刹车稳定性、弯道、牵引力、直道、转向过度）。由 192 组完美值拟合，误差 1e-7。
BALANCE = [
    (.2, -.25, .15, -.2, .2, .45), (-.05, .25, -.15, .3, .25, .2), (0, -.1, .5, -.15, .25, .25),
    (0, 0, 0, -.1, -.9, 1), (0, .1, -.1, .4, -.4, .5),
]
PAIR = struct.pack("<2i", 5, 5)
APPLIED = 0xA64
BACK, SIZE = 0xFE0, 0xFE0 + 0x160


def balance(x) -> list[float]:
    return [sum(a * b for a, b in zip(m, (*x, 1))) for m in BALANCE]


def _floats(b: bytes, o: int, n: int = 5) -> tuple[float, ...]:
    return struct.unpack_from(f"<{n}f", b, o)


def _is_setup(x) -> bool:
    return all(-1e-6 <= v <= 1.000001 and abs(v * s[2] - round(v * s[2])) < 1e-3 for v, s in zip(x, SLIDERS))


def _close(a, b) -> bool:
    return all(abs(p - q) < 1e-4 for p, q in zip(a, b))


def match(b: bytes, o: int) -> bool:
    """b[o] 是否为一台车的完美滑块起点。"""
    if o < 0x1C or o + 0x44 > len(b) or b[o - 8:o] != PAIR or b[o + 0x3C:o + 0x44] != PAIR:
        return False
    perfect, current = _floats(b, o), _floats(b, o + 0x14)
    return (_is_setup(perfect) and _is_setup(current) and any(perfect)
            and _close(balance(perfect), _floats(b, o - 0x1C)) and _close(balance(current), _floats(b, o + 0x28)))


def find(b: bytes) -> list[int]:
    return [m.start() + 8 for m in re.finditer(re.escape(PAIR), b) if match(b, m.start() + 8)]


@dataclass
class Car:
    addr: int
    index: int
    mine: bool
    perfect: tuple[float, ...]
    current: tuple[float, ...]
    slot: int = 0  # 0 = 1 号车，由 Tuner 按车辆序号排出


class _MBI(C.Structure):
    _fields_ = [("base", C.c_uint64), ("alloc", C.c_uint64), ("aprot", W.DWORD), ("_a", W.DWORD),
                ("size", C.c_uint64), ("state", W.DWORD), ("protect", W.DWORD), ("type", W.DWORD), ("_b", W.DWORD)]


class Process:
    """按 PID 打开的进程，只提供读、写和枚举可写数据区。"""

    def __init__(self, pid: int):
        self.k = k = C.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.restype = W.HANDLE
        k.VirtualQueryEx.argtypes = [W.HANDLE, C.c_uint64, C.POINTER(_MBI), C.c_size_t]
        k.VirtualQueryEx.restype = C.c_size_t
        k.ReadProcessMemory.argtypes = [W.HANDLE, C.c_uint64, C.c_void_p, C.c_size_t, C.POINTER(C.c_size_t)]
        k.WriteProcessMemory.argtypes = k.ReadProcessMemory.argtypes
        k.CloseHandle.argtypes = [W.HANDLE]
        self.pid = pid
        self.h = k.OpenProcess(0x0400 | 0x0008 | 0x0010 | 0x0020, False, pid)
        if not self.h:
            raise SaveError(f"打不开游戏进程（错误码 {C.get_last_error()}）")

    def close(self):
        self.k.CloseHandle(self.h)

    def read(self, addr: int, n: int) -> bytes:
        buf, got = C.create_string_buffer(n), C.c_size_t()
        self.k.ReadProcessMemory(self.h, addr, buf, n, C.byref(got))
        return buf.raw[:got.value]

    def write(self, addr: int, data: bytes) -> None:
        got = C.c_size_t()
        if not self.k.WriteProcessMemory(self.h, addr, data, len(data), C.byref(got)) or got.value != len(data):
            raise SaveError(f"写入游戏内存失败（错误码 {C.get_last_error()}）")

    def regions(self):
        a, m = 0, _MBI()
        while self.k.VirtualQueryEx(self.h, a, C.byref(m), C.sizeof(m)):
            if m.state == 0x1000 and m.type == 0x20000 and m.protect == 4:  # 已提交、私有、可读写
                yield m.base, m.size
            a = m.base + m.size


def scan(p: Process, chunk: int = 32 << 20) -> list[int]:
    out, over = set(), 0x80
    for base, size in p.regions():
        for off in range(0, size, chunk):
            b = p.read(base + off, min(chunk + over, size - off))
            out.update(base + off + o for o in find(b))
    return sorted(out)


def read_car(p: Process, addr: int) -> Car | None:
    b = p.read(addr - BACK, SIZE)
    if len(b) != SIZE or not match(b, BACK):
        return None
    return Car(addr, b[BACK - 0xB9C], b[BACK + 0x158] == 0, _floats(b, BACK), _floats(b, BACK + 0x14))


def read_applied(p: Process, addr: int) -> bytes | None:
    """车上正在用的调校和满意度；指纹不符（例如还没出过车）返回 None。"""
    b = p.read(addr - APPLIED, 0x4C)
    if len(b) != 0x4C or b[0x28:0x30] != PAIR:
        return None
    x, s = _floats(b, 0), _floats(b, 0x30, 7)
    ok = _is_setup(x) and _close(balance(x), _floats(b, 0x14)) and abs(s[0] - sum(s[2:]) / 5) < 1e-3
    return b if ok else None


def _blob(sliders) -> bytes:
    return struct.pack("<10f", *sliders, *balance(sliders))


class Tuner:
    """记住地址，下次直接读；对不上指纹就重新扫描。"""

    def __init__(self, find_pid):
        self.find_pid = find_pid
        self.lock = threading.Lock()
        self.pid, self.addrs = None, []
        self.before: dict[int, tuple] = {}  # 序号 -> 第一次改之前的（滑块，车上那份，当时的最优）
        self.held: dict[int, tuple] = {}  # 地址 -> (最优, 改之前)：换赛段时游戏会从存档读回旧调校，据此补回

    def was_reset(self) -> bool:
        """同一站里，调校恰好变回改之前的样子，就是被游戏重置了。只读已知地址，不扫描。
        玩家自己动过滑块、到了下一站（最优值变了）都不算。"""
        with self.lock:
            if not self.held or self.find_pid() != self.pid:
                return False
            p = Process(self.pid)
            try:
                for addr, (best, old) in self.held.items():
                    c = read_car(p, addr)
                    if c and c.mine and _close(c.perfect, best) and _close(c.current, old):
                        return True
                return False
            finally:
                p.close()

    def _cars(self, p: Process) -> list[Car]:
        def pick():
            cars = [read_car(p, a) for a in self.addrs]
            mine = sorted((c for c in cars if c and c.mine), key=lambda c: c.index)
            for i, c in enumerate(mine):
                c.slot = i
            return mine
        cars = pick() if self.pid == p.pid else []
        if len(cars) != 2:
            self.pid, self.addrs, self.before = p.pid, scan(p), {}
            cars = pick()
            log.info("扫描游戏内存：%d 台车，玩家 %d 台", len(self.addrs), len(cars))
        if len(cars) != 2:
            raise SaveError("没找到你两台车的调校数据。先进入练习赛、排位赛或正赛再试。")
        return cars

    def run(self, action: str = "read") -> dict:
        with self.lock:
            pid = self.find_pid()
            if not pid:
                raise SaveError("游戏没在运行")
            p = Process(pid)
            try:
                cars, changed = self._cars(p), 0
                for c in cars:
                    used, old = read_applied(p, c.addr), self.before.get(c.slot)
                    if action == "best":
                        if old and not _close(old[2], c.perfect):  # 到了下一站，上一站的撤销记录作废
                            del self.before[c.slot]
                        if not _close(c.current, c.perfect):
                            self.held[c.addr] = (c.perfect, c.current)
                        want, use = c.perfect, used and _blob(c.perfect) + PAIR + struct.pack("<7f", *[1.0] * 7)
                    elif action == "undo" and old:
                        want, use = old[0], used and old[1]
                    else:
                        continue
                    if _close(want, c.current) and (not use or use == used):
                        continue
                    if use:
                        p.write(c.addr - APPLIED, use)
                    p.write(c.addr + 0x14, _blob(want))
                    now = read_car(p, c.addr)
                    if not now or not _close(now.current, want):
                        raise SaveError("写入后回读对不上")
                    if action == "best":
                        self.before.setdefault(c.slot, (c.current, used, c.perfect))
                    log.info("%d 号车调校 %s：%s -> %s", c.slot + 1, action, _text(c.current), _text(want))
                    changed += 1
                if action == "undo":
                    self.held = {}
                for c in cars:
                    if now := read_car(p, c.addr):
                        c.current = now.current
                return dict(changed=changed, undo=bool(self.before), cars=[_view(c) for c in cars])
            finally:
                p.close()


def _text(x) -> str:
    return " ".join(SLIDERS[i][3](round(x[i] * SLIDERS[i][2])) for i in SHOW)


def _view(c: Car) -> dict:
    rows = []
    for i in SHOW:
        _, name, k, f = SLIDERS[i]
        a, b = round(c.current[i] * k), round(c.perfect[i] * k)
        rows.append(dict(name=name, cur=f(a), best=f(b), same=a == b))
    return dict(slot=c.slot, sliders=rows)


HOTKEYS = {1: (0x77, "best", "Ctrl+F8"), 2: (0x78, "undo", "Ctrl+F9")}


def keep(tuner: Tuner, every: float = 3) -> None:
    """按过一次“设为最优”后，换赛段被重置就自动补回。"""
    while True:
        time.sleep(every)
        try:
            if tuner.was_reset():
                log.info("调校被游戏重置，自动补回：改了 %d 台车", tuner.run("best")["changed"])
        except Exception as e:
            log.warning("自动补回调校没成功：%s", e)


def listen(tuner: Tuner) -> None:
    """全局热键，在游戏里直接按。响一声“叮”是成功，低沉的错误音是没成功。"""
    threading.Thread(target=keep, args=(tuner,), daemon=True).start()
    u = C.WinDLL("user32", use_last_error=True)
    for i, (vk, _, name) in HOTKEYS.items():
        if not u.RegisterHotKey(None, i, 0x4002, vk):  # Ctrl，不连发
            log.warning("热键 %s 已被别的程序占用", name)
    msg = W.MSG()
    while u.GetMessageW(C.byref(msg), None, 0, 0) > 0:
        if msg.message != 0x0312 or msg.wParam not in HOTKEYS:
            continue
        try:
            r = tuner.run(HOTKEYS[msg.wParam][1])
            log.info("热键 %s：改了 %d 台车", HOTKEYS[msg.wParam][2], r["changed"])
            winsound.MessageBeep(winsound.MB_ICONASTERISK)
        except Exception as e:
            log.warning("热键 %s 没成功：%s", HOTKEYS[msg.wParam][2], e)
            winsound.MessageBeep(winsound.MB_ICONHAND)
