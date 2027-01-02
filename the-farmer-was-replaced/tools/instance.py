"""从 Steam 启动本机安装的那一份游戏（只此一份），模型用独立存档位 DeepSeek（没有就新建）。
用法：python instance.py start | stop | uninstall"""
import ctypes, json, os, shutil, subprocess, sys, time, urllib.request
from pathlib import Path
import winpos
sys.path.append(str(Path(__file__).resolve().parents[2] / "llm-desk/tools"))
import config
import desk

ROOT = Path(__file__).resolve().parent.parent
BASE = config.HOME / "farmer"
WORK = BASE / "work"
GAME = config.game_dir("The Farmer Was Replaced")
STEAM_APPID = "2060160"
DATA = Path(os.environ["USERPROFILE"]) / "AppData/LocalLow/TheFarmerWasReplaced/TheFarmerWasReplaced"
SAVE = "DeepSeek"
PORT = 47901
TITLE = "DeepSeek 打《编程农场》（存档位 DeepSeek）"


def call(path, timeout=40):
    with urllib.request.urlopen(f"http://127.0.0.1:{PORT}{path}", timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def alive():
    try:
        return call("/state", 10).get("ok", False)
    except Exception:
        return False


def game_pid():
    out = subprocess.run(["tasklist", "/fi", "imagename eq TheFarmerWasReplaced.exe", "/fo", "csv", "/nh"],
                         capture_output=True, text=True, errors="replace").stdout
    for line in out.splitlines():
        if line.startswith('"TheFarmerWasReplaced'):
            return int(line.split('","')[1])


def install():
    """把 Mod 装进安装目录；改到的两个文件先在旁边留原件。"""
    data = GAME / "TheFarmerWasReplaced_Data"
    if not (WORK / "docs").exists():  # 游戏自带的中文文档给模型看
        shutil.copytree(data / "StreamingAssets/Languages/ZH/docs", WORK / "docs")
        shutil.copy2(data / "StreamingAssets/Languages/builtins.py", WORK / "docs/__builtins__.py")
    (WORK / "instance.txt").write_text(str(PORT - 47900))
    (WORK / "game.txt").write_text(str(GAME), "utf-8")
    if not (BASE / "save-backup").exists() and (DATA / "Saves").exists():
        shutil.copytree(DATA / "Saves", BASE / "save-backup")
    for name in ("ScriptingAssemblies.json", "RuntimeInitializeOnLoads.json"):
        p, bak = data / name, data / (name + ".farmbak")
        if not bak.exists():
            shutil.copy2(p, bak)
        j = json.loads(bak.read_text("utf-8"))
        if name == "ScriptingAssemblies.json":
            j["names"].append("FarmBot.dll"); j["types"].append(16)
        else:
            j["root"].append({"assemblyName": "FarmBot", "nameSpace": "", "className": "FarmBot",
                              "methodName": "Init", "loadTypes": 0, "isUnityClass": False})
        p.write_text(json.dumps(j), "utf-8")
    shutil.copy2(ROOT / "mod/bin/Release/netstandard2.1/FarmBot.dll", data / "Managed/FarmBot.dll")
    shutil.copy2(ROOT / "tools/farm.py", WORK / "farm.py")


def uninstall():
    """还原安装目录。"""
    if game_pid():
        sys.exit("先关掉游戏。")
    data = GAME / "TheFarmerWasReplaced_Data"
    for bak in data.glob("*.json.farmbak"):
        os.replace(bak, bak.with_suffix(""))
    (data / "Managed/FarmBot.dll").unlink(missing_ok=True)


def active_save(value):
    """改 options.txt 里的当前存档位；None 表示删掉这一行（游戏默认 Save0）。"""
    p = DATA / "options.txt"
    # 游戏只按 \n 切行，写出 \r 会进到选项值里（存档名就非法了）
    lines = [l for l in p.read_text("utf-8").splitlines() if l and not l.startswith("activeSave = ")]
    if value:
        lines.append(f"activeSave = {value}")
    p.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))


def start(launch=True, patience=90):
    """launch=False：不叫 Steam 启动，只等游戏自己出现（比如 Steam 正停在弹窗上等人点）。"""
    if game_pid():
        sys.exit("游戏已经开着，不开第二份。")
    install()
    front = ctypes.windll.user32.GetForegroundWindow()
    if launch:  # 用老的显示方式：默认方式在录像时会停住十几秒
        subprocess.Popen([str(config.steam() / "steam.exe"), "-applaunch", STEAM_APPID, "-force-d3d11", "-force-d3d11-bitblt-mode"])
    end = time.time() + patience
    while not desk.pid("farmer"):
        if time.time() > end:
            sys.exit("没起来（Steam 可能有弹窗在等人点）")
        time.sleep(0.05)
        front = ctypes.windll.user32.GetForegroundWindow()
    # 等 Steam 云同步完、进程刚出现时才改设置文件：启动前改会被当成云冲突，弹窗等人选
    old = next((l.split(" = ", 1)[1] for l in (DATA / "options.txt").read_text("utf-8").split("\n")
                if l.startswith("activeSave = ")), None)
    if old == SAVE:
        old = None
    cfg = {"port": PORT, "dir": WORK, "title": TITLE, "save": SAVE, "restore": old or "Save0", "rec": config.REC / "on",
           "logic": str(ROOT / "logic/bin/Release/netstandard2.1/FarmLogic.dll"), "prevfg": front}
    try:
        active_save(SAVE)
        (GAME / "farmbot.cfg").write_text("".join(f"{k}={v}\n" for k, v in cfg.items()), "utf-8")
        desk.mute(desk.pid("farmer"))  # 进程一出现就挂静音守候
        for _ in range(60):
            time.sleep(1.5)
            if alive():
                break
        else:
            sys.exit("游戏开了，但操控口没起来")
        s = call("/state")
        pid = game_pid()
        (BASE / "pid.txt").write_text(str(pid))
        time.sleep(3)
        winpos.restore(pid, BASE / "window.json")  # 摆回上次的位置
        print(f"就绪 pid {pid} 存档位 {s['save']} steam={s['steam']} 矿场={s['mining_dlc']} 科技 {s['done_levels']}/{s['total_levels']}", flush=True)
    finally:
        active_save(old)  # 游戏已读进内存，文件立刻还原
        (GAME / "farmbot.cfg").unlink(missing_ok=True)


def stop():
    if game_pid():
        winpos.save(game_pid(), BASE / "window.json")
    call("/quit")


if __name__ == "__main__":
    {"uninstall": uninstall, "start": start, "stop": stop}[sys.argv[1]]()
