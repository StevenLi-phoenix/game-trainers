"""让 DeepSeek 一轮接一轮地打。游戏关了就停，不重开；卡死了会备份存档后重开（llm-desk 的 revive.py）。"""
import json, os, subprocess, sys, time
from pathlib import Path
import princess
from princess import config
import desk, revive
from princess import BASE, WORK, ROOT, winpos

sys.stdout.reconfigure(encoding="utf-8")


def log(**kv):
    kv["t"] = time.strftime("%H:%M:%S")
    with open(BASE / "rounds.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(kv, ensure_ascii=False) + "\n")


def main():
    if not princess.pid():
        print("游戏没开着，不自动打开。"); return
    env = dict(os.environ, PYTHONUTF8="1", LLM_DESK_TOOLS=str(config.DESK / "tools"))
    first = ROOT / "prompt.md"
    again = BASE / "again.md"
    again.write_text(first.read_text("utf-8") + "\n你是接班的：先读 `NOTES.md`，截图看当前画面，接着打。\n", "utf-8")
    watch = revive.Watch("princess", WORK, princess.pid, lambda: desk.window("princess"), princess.start)
    rnd, fails = len(list(BASE.glob("round*.json"))), 0
    winpos.watch(princess.pid(), BASE / "window.json")
    while princess.pid():
        rnd += 1
        out = BASE / f"round{rnd:03d}.json"
        t0 = began = time.time()
        p = subprocess.Popen([sys.executable, str(config.AGENT), str(WORK), str(again if (WORK / "NOTES.md").exists() else first),
                              str(out.with_suffix(".jsonl")), "game.py", f"http://127.0.0.1:{princess.PORT}/say?a="], env=env)
        out.write_text("{}", "utf-8")
        while p.poll() is None:
            if not princess.pid():
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True); break
            if watch.stuck():
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
                watch.revive()
                t0 = 0  # 不算秒退
                break
            time.sleep(10)
        log(round=rnd, rc=p.returncode, seconds=round(time.time() - began))
        fails = fails + 1 if p.returncode != 75 and time.time() - t0 < 60 else 0
        if fails >= 4:
            print("DeepSeek 连续 4 轮秒退"); return
        if fails:
            time.sleep(30)


main()
