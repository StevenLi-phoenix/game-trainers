"""让 DeepSeek 一轮接一轮地打。由 llm-desk 的主控拉起；游戏关了就停，不重开；卡死了会备份存档后重开。"""
import json, os, subprocess, sys, threading, time
from pathlib import Path
import instance
from instance import config, winpos
import desk, revive

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
BASE, WORK = instance.BASE, instance.WORK


def log(name, **kv):
    kv["t"] = round(time.time())
    with open(BASE / name, "a", encoding="utf-8") as f:
        f.write(json.dumps(kv, ensure_ascii=False) + "\n")


def monitor():
    """记科技树进度。"""
    last = None
    while True:
        try:
            s = instance.call("/state", 20)
            if s["done_levels"] != last:
                last = s["done_levels"]
                log("progress.jsonl", done=last, total=s["total_levels"], items=s["items"],
                    unlocks={u["name"]: u["level"] for u in s["unlocks"] if u["level"]})
        except Exception:
            pass  # 游戏关没关由主循环管
        time.sleep(20)


def main():
    if not instance.game_pid():
        print("游戏没开着，不自动打开。"); return
    threading.Thread(target=monitor, daemon=True).start()
    env = dict(os.environ, BASH_DEFAULT_TIMEOUT_MS="650000", BASH_MAX_TIMEOUT_MS="650000", PYTHONUTF8="1", LLM_DESK_TOOLS=str(config.DESK / "tools"))
    first = ROOT / "prompt.md"
    again = BASE / "again.md"
    again.write_text(first.read_text("utf-8") + "\n你是接班的：先读 `NOTES.md` 和现有代码，看 `state`，接着打。\n", "utf-8")
    watch = revive.Watch("farmer", WORK, instance.game_pid, lambda: desk.window("farmer"), instance.start)
    rnd, fails = len(list(BASE.glob("round*.json"))), 0
    winpos.watch(instance.game_pid(), BASE / "window.json")
    while instance.game_pid():
        rnd += 1
        out = BASE / f"round{rnd:03d}.json"
        t0 = began = time.time()
        p = subprocess.Popen([sys.executable, str(config.AGENT), str(WORK), str(again if (WORK / "NOTES.md").exists() else first),
                              str(out.with_suffix(".jsonl")), "farm.py", f"http://127.0.0.1:{instance.PORT}/say?name="], env=env)
        out.write_text("{}", "utf-8")
        while p.poll() is None:
            if not instance.game_pid():
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True); break
            if watch.stuck():
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
                watch.revive()
                t0 = 0  # 不算秒退
                break
            time.sleep(10)
        log("rounds.jsonl", round=rnd, rc=p.returncode, seconds=round(time.time() - began))
        fails = fails + 1 if p.returncode != 75 and time.time() - t0 < 60 else 0  # 75 = 换代码重启
        if fails >= 4:
            print("DeepSeek 连续 4 轮秒退"); return
        if fails:
            time.sleep(30)


main()
