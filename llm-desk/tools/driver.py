"""让 DeepSeek 一轮接一轮地打一个桌面游戏。游戏关了就停，不重开；卡死了会备份存档后重开（revive.py）。

由 master.py 按登记拉起；字幕窗、虚拟光标、截图闪框、录像都归主控管。
"""
import json, os, shutil, subprocess, sys, time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import config, desk, revive

game = sys.argv[1]
PORT, WORK = desk.INFO[game]["say_port"], Path(desk.INFO[game]["work"])
BASE = WORK.parent


def log(**kv):
    kv["t"] = time.strftime("%H:%M:%S")
    with open(BASE / "rounds.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(kv, ensure_ascii=False) + "\n")


def main():
    if not desk.pid(game):
        print("游戏没开着，不自动打开。")
        return
    WORK.mkdir(parents=True, exist_ok=True)
    shutil.copy2(HERE / "game.py", WORK / "game.py")
    (WORK / "game.txt").write_text(game, "utf-8")
    (WORK / "appid.txt").write_text(str(desk.GAMES[game][1]), "utf-8")  # 查成就用
    env = dict(os.environ, PYTHONUTF8="1", LLM_DESK_TOOLS=str(HERE))
    first = desk.INFO[game]["dir"] / "prompt.md"
    again = BASE / "again.md"
    again.write_text(first.read_text("utf-8") + "\n你是接班的：先读 `NOTES.md`，截图看当前画面，接着打。\n", "utf-8")
    watch = revive.Watch(game, WORK, lambda: desk.pid(game), lambda: desk.window(game), lambda: desk.start(game))
    rnd, fails = len(list(BASE.glob("round*.json"))), 0
    while desk.pid(game):
        rnd += 1
        out = BASE / f"round{rnd:03d}.json"
        t0 = began = time.time()
        p = subprocess.Popen([sys.executable, str(config.AGENT), str(WORK), str(again if (WORK / "NOTES.md").exists() else first),
                              str(out.with_suffix(".jsonl")), "game.py", f"http://127.0.0.1:{PORT}/say?a="], env=env)
        out.write_text("{}", "utf-8")
        while p.poll() is None:
            if not desk.pid(game):
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
                break
            if desk.INFO[game].get("revive", True) and watch.stuck():
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
                watch.revive()
                t0 = 0  # 不算秒退
                break
            time.sleep(10)
        log(round=rnd, rc=p.returncode, seconds=round(time.time() - began))
        last, done = WORK / "final.txt", WORK / "finished.json"
        if p.returncode == 0 and last.exists() and done.exists() and done.stat().st_mtime > last.stat().st_mtime:
            print("最后的目标已经完成，收工")
            break
        fails = fails + 1 if p.returncode != 75 and time.time() - t0 < 60 else 0
        if fails >= 4:
            print("DeepSeek 连续 4 轮秒退")
            break
        if fails:
            time.sleep(30)


main()
