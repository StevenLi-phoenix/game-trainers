"""桌面游戏通用件：从 Steam 启动、摆到指定位置、后台截图（PrintWindow）、后台投递鼠标键盘。不抢鼠标和前台。

用法：python desk.py start 游戏名 | python desk.py shot 游戏名 输出.png
"""
import ctypes, json, os, subprocess, sys, time, mmap, struct
from ctypes import wintypes as W
from pathlib import Path

import config

ctypes.windll.shcore.SetProcessDpiAwareness(2)
u, g = ctypes.windll.user32, ctypes.windll.gdi32
for f in (u.GetDC, u.GetForegroundWindow):
    f.restype = W.HANDLE
g.CreateCompatibleDC.restype = g.CreateCompatibleBitmap.restype = g.SelectObject.restype = W.HANDLE
for f, a in ((u.PrintWindow, (W.HWND, W.HDC, W.UINT)), (u.ReleaseDC, (W.HWND, W.HDC)),
             (g.CreateCompatibleDC, (W.HDC,)), (g.CreateCompatibleBitmap, (W.HDC, ctypes.c_int, ctypes.c_int)),
             (g.SelectObject, (W.HDC, W.HANDLE)), (g.DeleteObject, (W.HANDLE,)), (g.DeleteDC, (W.HDC,)),
             (g.GetDIBits, (W.HDC, W.HANDLE, W.UINT, W.UINT, ctypes.c_void_p, ctypes.c_void_p, W.UINT)),
             (u.PostMessageW, (W.HWND, W.UINT, W.WPARAM, W.LPARAM))):
    f.argtypes = a

GAMES, INFO = {}, {}  # 进程名、Steam appid、中文名；INFO 是登记原文。登记在各游戏目录的 game.json，写法见 llm-desk/README.md
HOOKED, UNITY, SDL32 = set(), set(), set()  # 注入限帧和后台输入件；Unity 游戏等窗口出来再装 limit（进程刚出现就装会崩）；32 位 SDL 游戏装 native/sdl32b.dll
PLACE, PLACES = config.PLACE, {}
OLD = set()  # 开打时画面不是 16:9，坐标已经记进笔记，保持原样；其余游戏画面一律 16:9，截图正好 1280x720


def reload():
    """重新读各游戏目录的 game.json，再叠上本机的 games/<代号>.json；写坏的那份先沿用旧的。"""
    found = {}
    for f in config.ROOT.glob("*/game.json"):
        name = f.parent.name
        try:
            x = json.loads(f.read_text("utf-8"))
            name = x["id"]
            mine = config.HOME / "games" / f"{name}.json"  # 开关、窗口位置这类本机的设置，不进仓库
            if mine.exists():
                x.update(json.loads(mine.read_text("utf-8")))
            x["dir"], x["work"] = f.parent, x.get("work") or str(config.HOME / name / "work")
            x["exe"], x["appid"], x["name"]
            found[name] = x
        except (OSError, ValueError, KeyError) as e:
            if name in INFO:
                found[name] = INFO[name]
            print("登记读不了，先用旧的：", f.parent.name, repr(e), flush=True)
    INFO.clear()
    INFO.update(found)
    GAMES.clear()
    GAMES.update({k: (v["exe"], v["appid"], v["name"]) for k, v in found.items()})
    PLACES.clear()
    PLACES.update({k: tuple(v["place"]) for k, v in found.items() if v.get("place")})
    for have, key in ((HOOKED, "hook"), (UNITY, "unity"), (SDL32, "sdl32"), (OLD, "old_ratio")):
        have.clear()
        have.update(k for k, v in found.items() if v.get(key))


reload()
WIDTH = 1280  # 给模型看的截图宽度


class _Proc(ctypes.Structure):
    _fields_ = [("size", W.DWORD), ("usage", W.DWORD), ("pid", W.DWORD), ("heap", ctypes.c_size_t), ("module", W.DWORD),
                ("threads", W.DWORD), ("parent", W.DWORD), ("pri", W.LONG), ("flags", W.DWORD), ("exe", W.WCHAR * 260)]


_k = ctypes.WinDLL("kernel32")
_k.CreateToolhelp32Snapshot.restype = W.HANDLE
for _f in (_k.Process32FirstW, _k.Process32NextW):
    _f.argtypes = (W.HANDLE, ctypes.POINTER(_Proc))
_k.CloseHandle.argtypes = (W.HANDLE,)


def pid(game):
    """按程序名找进程。每次点击都会用到，所以不调 tasklist（一次 0.4 秒）。"""
    exe, e = GAMES[game][0].lower(), _Proc()
    e.size = ctypes.sizeof(e)
    snap = _k.CreateToolhelp32Snapshot(2, 0)
    try:
        ok = _k.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            if e.exe.lower() == exe:
                return e.pid
            ok = _k.Process32NextW(snap, ctypes.byref(e))
    finally:
        _k.CloseHandle(snap)
    return None


def window(game):
    p, found = pid(game), []

    @ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
    def each(h, _):
        owner = W.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(owner))
        r = W.RECT()
        u.GetClientRect(h, ctypes.byref(r))
        if owner.value == p and u.IsWindowVisible(h) and r.right > 300:
            found.append(h)
        return True

    if p:
        u.EnumWindows(each, 0)
    return found[0] if found else None


def size(h):
    r = W.RECT()
    u.GetClientRect(h, ctypes.byref(r))
    return r.right, r.bottom


_frames = {}


def frame(p, most=1.0):
    """native/sdl32.dll 直接从游戏里取的原尺寸画面。取不到返回 None。"""
    from PIL import Image
    if p not in _frames:
        _frames[p] = mmap.mmap(-1, 16 + 1920 * 1200 * 4, tagname=f"Local\\desk-frame-{p}")
    m, end = _frames[p], time.time() + most
    want = struct.unpack_from("<I", m, 0)[0] + 1
    struct.pack_into("<I", m, 0, want)
    while time.time() < end:
        _, got, w, hh = struct.unpack_from("<4I", m, 0)
        if got >= want:
            return Image.frombuffer("RGB", (w, hh), m[16:16 + w * hh * 4], "raw", "BGRX", 0, 1)
        time.sleep(0.005)
    return None


def capture(h):
    """只要客户区、含 GPU 画面：窗口被挡住也能截。返回原尺寸图。"""
    from PIL import Image
    for x in SDL32:
        if pid(x) and h == window(x):
            im = frame(pid(x))
            if im:
                return im
    w, hh = size(h)
    if any(x.get("dpi_scaled") and h == window(k) for k, x in INFO.items()):  # 它按主屏的缩放画，窗口在别的屏被系统缩小：截图要按它画的大小取
        k = u.GetDpiForWindow(h) / 96
        w, hh = round(w * k), round(hh * k)
    screen = u.GetDC(None)
    dc = g.CreateCompatibleDC(screen)
    bmp = g.CreateCompatibleBitmap(screen, w, hh)
    old = g.SelectObject(dc, bmp)
    try:
        if not u.PrintWindow(h, dc, 1 | 2):
            raise OSError("PrintWindow 失败")
        header = (ctypes.c_int32 * 11)(40, w, -hh, 1 | (32 << 16), 0, 0, 0, 0, 0, 0, 0)
        data = ctypes.create_string_buffer(w * hh * 4)
        g.SelectObject(dc, old)
        g.GetDIBits(dc, bmp, 0, hh, data, ctypes.byref(header), 0)
    finally:
        g.DeleteObject(bmp)
        g.DeleteDC(dc)
        u.ReleaseDC(None, screen)
    return Image.frombuffer("RGB", (w, hh), data, "raw", "BGRX", 0, 1)


def small(h):
    """模型看的图：宽 1280，高按比例。"""
    from PIL import Image
    im = capture(h)
    return im.resize((WIDTH, round(im.height * WIDTH / im.width)), Image.LANCZOS) if im.width != WIDTH else im


def fit(slot, border):
    """格子里能放下的最大 16:9 画面，返回窗口的位置和大小；右边的格子靠右放。"""
    x, y, w, h = slot
    k = min((w - border[0]) // 16, (h - border[1]) // 9)
    k -= k % 2  # 宽高都是偶数
    width, height = k * 16 + border[0], k * 9 + border[1]
    return (x + w - width if x > PLACE[0] else x), y, width, height


def place(game, seconds=10):
    """摆到登记的位置。游戏初始化时会自己改窗口，所以反复摆到连续几次都没动为止；不抢焦点。"""
    end, stable = time.time() + seconds, 0
    r = W.RECT()
    while time.time() < end and stable < 6:
        h = window(game)
        if h:
            u.GetWindowRect(h, ctypes.byref(r))
            now, slot, inner = (r.left, r.top, r.right - r.left, r.bottom - r.top), PLACES.get(game, PLACE), size(h)
            if game not in OLD and not u.IsIconic(h):
                slot = fit(slot, (now[2] - inner[0], now[3] - inner[1]))
            if now == slot:
                stable += 1
            else:
                stable = 0
                u.ShowWindow(h, 4)  # 还原但不激活
                u.SetWindowPos(h, 0, *slot, 0x0010 | 0x0004 | 0x0020)
        time.sleep(0.5)
    return stable >= 6


def mute(p):
    """单独起一个静音守候（随游戏退出）。"""
    subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                      str(Path(__file__).with_name("mute.ps1")), "-GamePid", str(p), "-Watch"],
                     env={**os.environ, "LLM_DESK_REC_ON": str(config.REC / "on")}, creationflags=0x08000000, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)


def limit(game):
    """Unity 游戏锁 30 帧、固定分辨率。窗口出来之后才能调用。"""
    import inject
    inject.inject(pid(game))  # 鼠标位置只认投递的消息
    inject.inject(pid(game), inject.Path(inject.__file__).resolve().parent.parent / "native" / "unity3.dll")


def start(game):
    before = u.GetForegroundWindow()
    if not pid(game):
        args = INFO[game].get("args") or []  # 一开就是窗口，不占满屏幕
        if args:
            subprocess.Popen([str(config.steam() / "steam.exe"), "-applaunch", str(GAMES[game][1]), *args])
        else:
            subprocess.run(f'cmd /c start "" steam://rungameid/{GAMES[game][1]}', check=True)
    end, muted = time.time() + 25, False
    while time.time() < end and not (muted and window(game)):
        if not muted and pid(game):
            mute(pid(game))  # 进程一出现就静音，不能等窗口摆好
            muted = True
            print(time.strftime("%H:%M:%S"), "静音守候已挂上 pid", pid(game), flush=True)
        time.sleep(0.2)
    h = window(game)
    if not h:
        raise SystemExit("25 秒内没有看到游戏窗口")
    if game in SDL32:
        native = Path(__file__).resolve().parent.parent / "native"
        subprocess.run([str(native / "inject32.exe"), str(pid(game)), str(native / "sdl32b.dll")], check=True)
    time.sleep(2)
    placed = place(game)
    h = window(game)
    if before and u.GetForegroundWindow() == h:
        u.SetForegroundWindow(before)
    r = W.RECT()
    if not pid(game):
        raise SystemExit("游戏启动中途退出了")
    if game in HOOKED:
        import inject
        inject.inject(pid(game))
    if game in UNITY:
        limit(game)
        time.sleep(12)  # 进主菜单时游戏会重新套用自己存的分辨率，等它套完再摆一次
        placed, h = place(game), window(game)
    u.GetWindowRect(h, ctypes.byref(r))
    print("pid", pid(game), "窗口", r.left, r.top, r.right - r.left, r.bottom - r.top, "客户区", size(h), "" if placed else "（没能摆稳）")


def pack(x, y):
    return (x & 0xFFFF) | ((y & 0xFFFF) << 16)


_acts = {}  # 窗口 → 最近 64 个鼠标动作（共享内存），给 cursor.py 画光标用


def _book(h):
    if h not in _acts:
        _acts[h] = mmap.mmap(-1, 4 + 64 * 12, tagname=f"Local\\desk-acts-{h}")
    return _acts[h]


def _note(h, kind, x, y):
    m = _book(h)
    n = struct.unpack_from("<I", m, 0)[0]
    struct.pack_into("<Iii", m, 4 + n % 64 * 12, kind, x, y)
    struct.pack_into("<I", m, 0, n + 1)


def acts(h, seen):
    """从第 seen 个之后的动作 [(消息, x, y)] 和新的序号；seen 为 None 只取最后一个。"""
    m = _book(h)
    n = struct.unpack_from("<I", m, 0)[0]
    start = max(0, n - (1 if seen is None else min(n - seen, 64)))
    return [struct.unpack_from("<Iii", m, 4 + i % 64 * 12) for i in range(start, n)], n


def post(h, msg, wp=0, lp=0):
    if not u.PostMessageW(h, msg, wp, lp):
        raise OSError("投递消息失败（窗口没了？）")
    if msg == 0x20A:
        _note(h, msg, 1 if wp >> 16 & 0x8000 == 0 else -1, 0)
    elif 0x200 <= msg <= 0x209:
        _note(h, msg, ctypes.c_short(lp & 0xFFFF).value, ctypes.c_short(lp >> 16 & 0xFFFF).value)


def move(h, x, y, mask=0):
    post(h, 0x200, mask, pack(x, y))


clicked = 0.0  # 上一次点完的时刻


def click(h, x, y, right=False, hold=None):
    """hold：按下多久才松开。30 帧下一帧 0.033 秒，太短游戏会漏掉。连着点时每下约 0.15 秒（实测 24 下不丢），单独一下慢一点，看得清。"""
    global clicked
    down, mask = (0x204, 2) if right else (0x201, 1)
    chain = time.time() - clicked < 0.5
    move(h, x, y)
    time.sleep(0.04 if chain else 0.1)  # 画面上的光标正好滑到位
    post(h, down, mask, pack(x, y))
    time.sleep(max(0.04, min(float(hold if hold is not None else 0.07 if chain else 0.12), 10)))
    post(h, down + 1, 0, pack(x, y))
    time.sleep(0.04)  # 让游戏先看到松开，再移去下一处
    clicked = time.time()


def drag(h, pts, right=False):
    """按帧节奏拖动：每步至少跨一帧，首尾多停一会儿。"""
    down, mask = (0x204, 2) if right else (0x201, 1)
    move(h, *pts[0])
    time.sleep(0.1)
    post(h, down, mask, pack(*pts[0]))
    time.sleep(0.1)
    last = pts[0]
    try:
        for x, y in pts[1:]:
            n = max(1, max(abs(x - last[0]), abs(y - last[1])) // 16)
            for i in range(1, n + 1):
                move(h, last[0] + (x - last[0]) * i // n, last[1] + (y - last[1]) * i // n, mask)
                time.sleep(0.04)
            last = (x, y)
        time.sleep(0.12)
    finally:
        post(h, down + 1, 0, pack(*last))


def wheel(h, x, y, ticks):
    pt = W.POINT(x, y)
    u.ClientToScreen(h, ctypes.byref(pt))
    move(h, x, y)
    post(h, 0x20A, ((ticks * 120) & 0xFFFF) << 16, pack(pt.x, pt.y))


KEYS = {"space": 0x20, "esc": 0x1B, "tab": 0x09, "enter": 0x0D, "delete": 0x2E, "backspace": 0x08, "shift": 0x10,
        "ctrl": 0x11, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27, "home": 0x24, "end": 0x23}
ALIAS = {"escape": "esc", "return": "enter", "del": "delete", "control": "ctrl"}


def english(h):
    """关掉游戏窗口的输入法：停在中文状态时，发过去的字母键会被当成拼音接走。只影响这个窗口。"""
    imm = ctypes.WinDLL("imm32")
    imm.ImmGetDefaultIMEWnd.argtypes, imm.ImmGetDefaultIMEWnd.restype = [ctypes.c_void_p], ctypes.c_void_p
    ime = imm.ImmGetDefaultIMEWnd(h)
    if not ime:
        return
    send, opened = ctypes.WinDLL("user32").SendMessageTimeoutW, ctypes.c_size_t()
    send.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p]
    send(ime, 0x283, 5, 0, 2, 300, ctypes.byref(opened))  # WM_IME_CONTROL：问开没开
    if opened.value:
        send(ime, 0x283, 6, 0, 2, 300, ctypes.byref(opened))  # 关掉


def key(h, name):
    english(h)
    if "+" in name[:-1]:  # 组合键，如 ctrl+a
        *mods, name = name.split("+")
        codes = [KEYS[ALIAS.get(m.lower().strip(), m.lower().strip())] for m in mods]
        for vk in codes:
            post(h, 0x100, vk, 1 | u.MapVirtualKeyW(vk, 0) << 16)
            time.sleep(0.04)
        try:
            key(h, name.strip())
        finally:
            time.sleep(0.04)
            for vk in reversed(codes):
                post(h, 0x101, vk, 0xC0000001 | u.MapVirtualKeyW(vk, 0) << 16)
        return
    name = ALIAS.get(name.lower(), name)
    vk = KEYS.get(name.lower()) or (ord(name.upper()) if len(name) == 1 and name.isalnum() else None)
    if vk is None:
        raise ValueError(f"不认识的键 {name}；可用 {' '.join(KEYS)} 和单个字母数字")
    scan = u.MapVirtualKeyW(vk, 0)
    extended = 1 << 24 if vk in (0x25, 0x26, 0x27, 0x28, 0x2E, 0x24, 0x23) else 0
    post(h, 0x100, vk, 1 | scan << 16 | extended)
    time.sleep(0.06)
    post(h, 0x101, vk, 1 | scan << 16 | extended | 3 << 30)


def hold(h, name, seconds):
    """按住一个键若干秒（移动镜头、走路用）。"""
    english(h)
    vk = KEYS.get(ALIAS.get(name.lower(), name.lower())) or ord(name.upper())
    scan = u.MapVirtualKeyW(vk, 0)
    post(h, 0x100, vk, 1 | scan << 16)
    time.sleep(min(float(seconds), 10))
    post(h, 0x101, vk, 0xC0000001 | scan << 16)


def type_text(h, text):
    english(h)
    for c in text:
        if c == "\n":
            key(h, "enter")
        else:
            post(h, 0x102, ord(c), 1)
        time.sleep(0.03)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    if sys.argv[1] == "start":
        start(sys.argv[2])
    elif sys.argv[1] == "shot":
        capture(window(sys.argv[2])).save(sys.argv[3])
        print(size(window(sys.argv[2])))
