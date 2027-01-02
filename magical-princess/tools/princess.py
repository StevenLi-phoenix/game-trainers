"""从 Steam 启动本机那一份《梦幻魔法公主》（Magical Princess），挂上操控模组。Steam 云照常，模型用游戏里单独的存档位。
用法：python princess.py start | stop | uninstall"""
import ctypes, json, os, shutil, subprocess, sys, time, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.append(str(Path(__file__).resolve().parents[2] / "llm-desk/tools"))
import config
import winpos

sys.stdout.reconfigure(encoding="utf-8")
BASE = config.HOME / "princess"
WORK = BASE / "work"
GAME = config.game_dir("Magical Princess")
DATA = GAME / "MagicalPrincess_Data"
APPID, PORT = "3562120", 47903
SAVES = Path(os.environ["USERPROFILE"]) / "AppData/LocalLow/Neotro Inc_/MagicalPrincess"
BACKUP = BASE / "save-backup"  # 第一次启动前整份复制的玩家存档
TITLE = "DeepSeek 打《梦幻魔法公主》（单独存档位）"
JSONS = ("ScriptingAssemblies.json", "RuntimeInitializeOnLoads.json")


def pid():
    out = subprocess.run(["tasklist", "/fi", "imagename eq MagicalPrincess.exe", "/fo", "csv", "/nh"],
                         capture_output=True, text=True, errors="replace").stdout
    for line in out.splitlines():
        if line.startswith('"MagicalPrincess'):
            return int(line.split('","')[1])


def ask(path, timeout=10):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/{path}", timeout=timeout) as r:
            return r.read().decode("utf-8")
    except OSError:
        return None


def install():
    """模组装进安装目录；没有启动脚本写的一次性配置时它什么都不做。改到的两个文件留原件。"""
    for name in JSONS:
        p, bak = DATA / name, DATA / (name + ".orig")
        if not bak.exists():
            shutil.copy2(p, bak)
        j = json.loads(bak.read_text("utf-8"))
        if name == "ScriptingAssemblies.json":
            j["names"].append("PrinBot.dll"); j["types"].append(16)
        else:
            j["root"].append({"assemblyName": "PrinBot", "nameSpace": "", "className": "PrinBot",
                              "methodName": "Init", "loadTypes": 0, "isUnityClass": False})
        p.write_text(json.dumps(j), "utf-8")
    shutil.copy2(ROOT / "mod/bin/Release/netstandard2.1/PrinBot.dll", DATA / "Managed/PrinBot.dll")


def uninstall():
    if pid():
        sys.exit("游戏开着，先 stop。")
    for name in JSONS:
        bak = DATA / (name + ".orig")
        if bak.exists():
            os.replace(bak, DATA / name)
    (DATA / "Managed/PrinBot.dll").unlink(missing_ok=True)
    print("安装目录已还原")


def start():
    if pid():
        sys.exit("游戏已经开着，不开第二份。")
    install()
    WORK.mkdir(parents=True, exist_ok=True)
    if not BACKUP.exists():
        shutil.copytree(SAVES, BACKUP) if SAVES.exists() else BACKUP.mkdir()
    (WORK / "port.txt").write_text(str(PORT))
    shutil.copy2(ROOT / "tools/game.py", WORK / "game.py")
    if not (BASE / "window.json").exists():
        (BASE / "window.json").write_text(json.dumps(config.PLACE))
    # 手动存档位（0 号是自动存档，游戏自己会写）一被改动就由模组写回备份
    protect = ";".join(f"{SAVES / f.name}|{f}" for f in BACKUP.glob("v10_userdata*.dat") if f.name != "v10_userdata0.dat")
    cfg = {"port": PORT, "rec": config.REC / "on", "title": TITLE, "logic": ROOT / "logic/bin/Release/netstandard2.1/PrinLogic.dll",
           "protect": protect, "prevfg": ctypes.windll.user32.GetForegroundWindow()}
    log = open(BASE / "mute.log", "w")
    subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                      str(ROOT / "tools/mute.ps1"), "-Watch", "MagicalPrincess"], stdout=log, stderr=log,
                     creationflags=subprocess.CREATE_BREAKAWAY_FROM_JOB | subprocess.CREATE_NO_WINDOW)
    time.sleep(3)
    try:
        (GAME / "prinbot.cfg").write_text("".join(f"{k}={v}\n" for k, v in cfg.items()), "utf-8")
        subprocess.Popen([str(config.steam() / "steam.exe"), "-applaunch", APPID, "-force-d3d11", "-force-d3d11-bitblt-mode"])  # 用老的显示方式：默认方式在录像时会停住十几秒
        for _ in range(90):
            time.sleep(2)
            if ask("ui"):
                break
        else:
            sys.exit("没起来")
        time.sleep(5)
        winpos.restore(pid(), BASE / "window.json")
        print("就绪 pid", pid())
    finally:
        (GAME / "prinbot.cfg").unlink(missing_ok=True)


def stop():
    if pid():
        winpos.save(pid(), BASE / "window.json")
        ask("quit")
        for _ in range(30):
            if not pid():
                break
            time.sleep(1)
    print("游戏进程:", pid() or "已退出")


if __name__ == "__main__":
    {"start": start, "stop": stop, "uninstall": uninstall}[sys.argv[1]]()
