"""主控：照各游戏目录里的 game.json，给每个游戏拉起驱动、字幕、虚拟光标、录像，另有一个共用的截图闪框。

常驻一个就够。加游戏、撤游戏、改开关都只动登记文件，不用重启主控，也不影响别的游戏。
用法：python master.py                         常驻
      python master.py restart 代号 哪一件     单独重启一件（driver、overlay、cursor、record）
"""
import os, subprocess, sys, time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import config, desk

PY = sys.executable
ROOM, REC = config.HOME / "master", config.REC


def log(*a):
    print(time.strftime("%m-%d %H:%M:%S"), *a, flush=True)


def finished(info):
    """最后的目标已经打完，不用再叫 DeepSeek。"""
    last, done = Path(info["work"]) / "final.txt", Path(info["work"]) / "finished.json"
    return last.exists() and done.exists() and done.stat().st_mtime > last.stat().st_mtime


def wanted():
    """现在该开着的：(代号, 哪一件) → 命令。游戏没开就只等着，不替用户开。"""
    out = {}
    for g, x in desk.INFO.items():
        if not desk.pid(g):
            continue
        if x.get("play"):
            if not finished(x):
                out[g, "driver"] = [PY, str(x["dir"] / x["driver"]) if x.get("driver") else str(HERE / "driver.py"), g]
            out[g, "overlay"] = [PY, str(HERE / "overlay.py"), g, str(x["say_port"]), str(Path(x["work"]) / "say.txt")]
            if x.get("cursor", True):
                out[g, "cursor"] = [PY, str(HERE / "cursor.py"), g]
        if x.get("record"):
            out[g, "record"] = [PY, str(HERE / "record.py"), g]
    if out:
        out["共用", "snap"] = [PY, str(HERE / "snap.py")]
    return out


class Kid:
    def __init__(self, key, cmd):
        self.key, self.cmd, self.born, self.leaving = key, cmd, time.time(), 0
        if key[1] == "record":
            (REC / f"stop-{key[0]}").unlink(missing_ok=True)
        self.out = open(ROOM / f"{key[0]}-{key[1]}.log", "a", encoding="utf-8")
        self.p = subprocess.Popen(cmd, env=dict(os.environ, PYTHONUTF8="1"), cwd=str(Path(cmd[1]).parent), stdin=subprocess.DEVNULL,
                                  stdout=self.out, stderr=subprocess.STDOUT, creationflags=0x08000000)
        log("开", *key, "pid", self.p.pid)

    def leave(self):
        """录像先请它自己收尾（文件才完整），其余直接结束整棵进程树。"""
        if self.key[1] == "record" and time.time() - (self.leaving or time.time()) < 30:
            if not self.leaving:
                (REC / f"stop-{self.key[0]}").write_text("主控叫停", "utf-8")
        else:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.p.pid)], capture_output=True, creationflags=0x08000000)
        self.leaving = self.leaving or time.time()


def main():
    import ctypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    lock = k.CreateMutexW(None, False, "Local\\deepseek-desk-master")
    if ctypes.get_last_error() == 183:
        log("已经有一个主控在跑")
        return
    ROOM.mkdir(parents=True, exist_ok=True)
    REC.mkdir(parents=True, exist_ok=True)
    (REC / "on").write_text("录像时虚拟声卡那一路不静音", "utf-8")
    kids, wait, quick = {}, {}, {}  # wait：太快退出的，隔一阵再开
    while True:
        try:
            desk.reload()
            want = wanted()
            for f in ROOM.glob("restart-*"):
                key = tuple(f.stem.split("-", 1)[1].rsplit("-", 1))
                f.unlink()
                if key in kids:
                    kids[key].leave()
                wait.pop(key, None)
            for key, kid in list(kids.items()):
                if kid.p.poll() is not None:
                    log("停", *key, "返回", kid.p.returncode)
                    kid.out.close()
                    del kids[key]
                    quick[key] = 0 if kid.leaving or time.time() - kid.born > 120 else quick.get(key, 0) + 1
                    wait[key] = time.time() + (0 if kid.leaving else min(300, 5 * 3 ** quick[key]))
                elif kid.leaving or key not in want and (key[0] not in desk.INFO or desk.pid(key[0]) or key[1] == "snap"):
                    kid.leave()  # 游戏只是关了的话，各件自己会退；录像留着等游戏重开
            for key, cmd in want.items():
                if key not in kids and time.time() >= wait.get(key, 0):
                    kids[key] = Kid(key, cmd)
        except Exception as e:  # 主控不能因为一个游戏出错就停
            log("出错", repr(e))
        time.sleep(3)


if sys.argv[1:2] == ["restart"]:
    ROOM.mkdir(parents=True, exist_ok=True)
    (ROOM / f"restart-{sys.argv[2]}-{sys.argv[3]}").write_text("", "utf-8")
else:
    main()
