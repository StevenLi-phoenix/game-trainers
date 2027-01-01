"""从 Steam 启动唯一一份《犹格索托斯的庭院》，DeepSeek 写进隔离的存档目录。
  python yog.py start     备份用户存档 → 改公司名 → 启动 → 静音 → 还原安装目录
  python yog.py stop      恢复混音器声音并关游戏
  python yog.py restore   只还原安装目录里改过的文件
"""
import ctypes, hashlib, os, shutil, subprocess, sys, time
from ctypes import wintypes as W
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[2] / "llm-desk/tools"))
import config
import winpos

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
BASE = config.HOME / "yog"
GAME = config.game_dir("Yog-Sothoth's Yard")
DATA = GAME / "Yog-Sothoth's Yard_Data"
APPID = "2194530"
LOW = Path(os.environ["USERPROFILE"]) / "AppData/LocalLow"
MINE, ISOLATED = LOW / "Bone Nail", LOW / "Bone Nai1"  # 用户的 / DeepSeek 的（不在 Steam 云同步路径里）
OLD, NEW = b"Bone Nail", b"Bone Nai1"
u = ctypes.windll.user32
u.SetProcessDPIAware()


def pid():
    out = subprocess.run(["tasklist", "/fo", "csv", "/nh"],  # 游戏名带撇号，不能用 /fi
                         capture_output=True, text=True, errors="replace").stdout
    for line in out.splitlines():
        if line.startswith('"Yog-'):
            return int(line.split('","')[1])


def digest():
    return {p.relative_to(MINE).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in MINE.rglob("*") if p.is_file() and p.name != "steam_autocloud.vdf"}


def backup():
    dst = BASE / f"save-backup-{time.strftime('%Y%m%d%H%M%S')}"
    shutil.copytree(MINE, dst / "LocalLow")
    print("用户存档已备份:", dst)


def patch():
    for name in ("globalgamemanagers", "app.info"):
        p, bak = DATA / name, DATA / (name + ".orig")
        if not bak.exists():
            shutil.copy2(p, bak)
        raw = bak.read_bytes()
        key, new = ((len(OLD).to_bytes(4, "little") + OLD, len(NEW).to_bytes(4, "little") + NEW)
                    if name == "globalgamemanagers" else (OLD, NEW))
        assert raw.count(key) == 1, (name, raw.count(key))
        p.write_bytes(raw.replace(key, new))


def restore():
    for name in ("globalgamemanagers", "app.info"):
        bak = DATA / (name + ".orig")
        if bak.exists():
            os.replace(bak, DATA / name)
    print("安装目录已还原")


def mute(p, flag):
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                        str(ROOT / "tools/mute.ps1"), str(p), flag], capture_output=True, text=True, timeout=60)
    return (r.stdout + r.stderr).strip()


def windows(p):
    found = []

    @ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
    def each(h, _):
        d = W.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(d))
        cls = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(h, cls, 64)
        if d.value == p and cls.value == "UnityWndClass" and u.IsWindowVisible(h):
            found.append(h)
        return True

    u.EnumWindows(each, 0)
    return found


def give_back(prev):
    """把前台还给用户原来的窗口。"""
    fg = u.GetForegroundWindow()
    me = ctypes.windll.kernel32.GetCurrentThreadId()
    t = u.GetWindowThreadProcessId(fg, None)
    u.AttachThreadInput(me, t, True)
    u.SetForegroundWindow(prev)
    u.AttachThreadInput(me, t, False)


def start():
    if pid():
        sys.exit("游戏已经开着，不开第二份。")
    before = digest()
    backup()
    (GAME / "UserData").mkdir(exist_ok=True)
    shutil.copy2(ROOT / "logic/bin/Release/net6.0/YogLogic.dll", GAME / "UserData/YogLogic.dll")
    (BASE / "user-saves.sha").write_text("\n".join(f"{v} {k}" for k, v in before.items()), "utf-8")
    prev = u.GetForegroundWindow()
    patch()
    (GAME / "Mods").mkdir(exist_ok=True)
    shutil.copy2(ROOT / "mod/bin/Release/net6.0/YogCtl.dll", GAME / "Mods/YogCtl.dll")
    log = open(BASE / "mute.log", "w")
    subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "tools/mute.ps1"),
                      "-Watch", "Yog-Sothoth's Yard"], stdout=log, stderr=log,
                     creationflags=subprocess.CREATE_BREAKAWAY_FROM_JOB | subprocess.CREATE_NO_WINDOW)
    time.sleep(3)  # 等监视脚本编译完
    try:
        steam = str(config.steam() / "steam.exe")
        subprocess.Popen([steam, "-applaunch", APPID, "-screen-fullscreen", "0",
                          "-screen-width", "1280", "-screen-height", "720", "--melonloader.hideconsole"])
        p, hs = None, []
        for _ in range(1800):
            time.sleep(0.5)
            p = p or pid()
            hs = windows(p) if p else []
            if hs:
                if u.GetForegroundWindow() in hs:
                    give_back(prev)
                break
        if not hs:
            sys.exit("没起来")
        (BASE / "pid.txt").write_text(str(p))
        for h in hs:
            u.SetWindowTextW(h, "DeepSeek 打《犹格索托斯的庭院》（独立存档）")
            u.SetWindowPos(h, 1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)  # 压到最底层，不激活
        time.sleep(15)
        for h in windows(p):
            if u.GetForegroundWindow() == h:
                give_back(prev)
        winpos.restore(p, BASE / "window.json")  # 摆回上次的位置
        print("就绪 pid", p, "| 静音:", (BASE / "mute.log").read_text(errors="replace").strip() or "还没出声")
        print("隔离存档目录:", ISOLATED.exists(), "| 用户存档未变:", digest() == before)
    finally:
        try:
            restore()
        except OSError as e:
            print("安装目录暂时还原不了（文件占用），停游戏后执行 restore:", e)


def stop():
    p = pid()
    if p:
        winpos.save(p, BASE / "window.json")
        print(mute(p, "-Unmute"))
        for h in windows(p):
            u.PostMessageW(h, 0x0010, 0, 0)  # WM_CLOSE
        for _ in range(30):
            if not pid():
                break
            time.sleep(1)
    print("游戏进程:", pid() or "已退出")
    restore()


if __name__ == "__main__":
    {"start": start, "stop": stop, "restore": restore}[sys.argv[1]]()
