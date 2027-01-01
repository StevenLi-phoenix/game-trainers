"""让 DeepSeek 一轮接一轮地打。游戏关了就停，不重开。
用法：python driver.py"""
import json, os, shutil, subprocess, sys, time
from pathlib import Path
import winpos
import yog
from yog import config

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
BASE = yog.BASE
WORK = BASE / "work"



def log(**kv):
    kv["t"] = time.strftime("%H:%M:%S")
    with open(BASE / "rounds.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(kv, ensure_ascii=False) + "\n")


def kill(p):
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)


def main():
    if not yog.pid():
        print("游戏没开着，不自动打开。"); return
    WORK.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "tools/game.py", WORK / "game.py")
    env = dict(os.environ, PYTHONUTF8="1", LLM_DESK_TOOLS=str(config.DESK / "tools"))
    first = ROOT / "prompt.md"
    again = BASE / "again.md"
    again.write_text(first.read_text("utf-8") + "\n你是接班的：先读 `NOTES.md`，截图看当前画面，接着打。\n", "utf-8")
    rnd, fails = len(list(BASE.glob("round*.json"))), 0
    winpos.restore(yog.pid(), yog.BASE / "window.json")  # 游戏读档后可能改回默认大小，再摆一次
    winpos.watch(yog.pid(), yog.BASE / "window.json")
    while yog.pid():
        rnd += 1
        out = BASE / f"round{rnd:03d}.json"
        t0 = time.time()
        p = subprocess.Popen([sys.executable, str(config.AGENT), str(WORK),
                              str(again if (WORK / "NOTES.md").exists() else first), str(out.with_suffix(".jsonl")),
                              "game.py", "http://127.0.0.1:47902/say?a="], env=env)
        out.write_text("{}", "utf-8")
        while p.poll() is None:
            if not yog.pid():
                kill(p); break
            time.sleep(10)
        log(round=rnd, rc=p.returncode, seconds=round(time.time() - t0))
        fails = fails + 1 if p.returncode != 75 and time.time() - t0 < 60 else 0  # 75 = 换代码重启
        if fails >= 4:
            print("DeepSeek 连续 4 轮秒退，看", out); return
        if fails:
            time.sleep(30)
    print("停了：游戏被关掉（不重开）")
    yog.restore()


main()
