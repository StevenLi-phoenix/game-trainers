"""练习某一天：停在哪天就反复打哪天，看稳定性。结果写 logs/handoff/practice.jsonl，和正式周目分开。

  python tools/practice_day.py --times 4          # 从部署阶段（或打到一半）开始
  python tools/practice_day.py --times 4 --stop-on-fail

只用游戏自带的重来：失败用 `day.restart`，过关用结算界面的“重试”（`result.retry`）；不碰存档。`result.retry` 是插件的
管理员命令：本脚本只在发那一条命令时放标志文件，马上移走（BepInEx/lc-overrides.log 有 ADMIN 记录）。正式周目不用本脚本。
练完停在最后一次的结算窗口（过关）或工作日（失败，已暂停）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import run_days as rd

FLAG = Path(os.environ.get("LC_GAME_DIR", r"C:\Program Files (x86)\Steam\steamapps\common\LobotomyCorp")) / "BepInEx/config/lc-admin.flag"


def admin(cmd: str):
    FLAG.write_text("practice_day.py\n", encoding="utf-8")
    try:
        return rd.call(cmd)
    finally:
        FLAG.replace(rd.BASE / "state" / "lc-admin.flag.used")


def again() -> bool:
    ph = str(rd.call("phase") or "")
    if ph.startswith("prepare"):
        return True
    admin("result.retry") if ph == "result" else rd.call("day.restart")
    end = time.time() + 120
    while time.time() < end:
        time.sleep(2)
        if str(rd.call("phase") or "") == "prepare":
            return True
    return False


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--times", type=int, default=4)
    ap.add_argument("--stop-on-fail", action="store_true")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    (rd.BASE / "state").mkdir(parents=True, exist_ok=True)
    wins = 0
    for i in range(1, a.times + 1):
        rev = rd.snapshot()
        if not rd.ensure_game() or (i > 1 and not again()):
            rd.say("STOP 回不到部署阶段")
            return 9
        rd.trim()
        day = (rd.call("state") or {}).get("day")
        run = rd.run_label()
        # 每次练习都按“当天第 1 次尝试”打：次数用完时打法会变（没有额度就硬撑或回标题），那样练的不是正式周目的打法
        FLAG.with_name("lc-restarts.json").write_text(json.dumps({"day": day, "count": 0}), encoding="utf-8")
        rd.mute()
        rd.backup(run, day)
        out = rd.BASE / "out" / f"practice-day{day:02d}-{time.strftime('%m%d%H%M%S')}.txt"
        out.parent.mkdir(parents=True, exist_ok=True)
        t0 = time.time()
        with open(out, "w", encoding="utf-8") as fo, open(str(out) + ".err", "w", encoding="utf-8") as fe:
            rc = subprocess.run([sys.executable, "-m", "lobotomy_ctl.play", "day", "--one-try", "--stop-at-result"],
                                cwd=rd.LIVE / "client", env=rd.ENV, stdout=fo, stderr=fe).returncode
        text = out.read_text(encoding="utf-8")
        last = ([l.strip() for l in text.splitlines() if l.strip().startswith("-> ") and "能源" in l] or [""])[-1]
        ok = rc == 0 and rd.call("phase") == "result"
        wins += ok
        rec = {"run": run, "day": day, "pass": ok, "rc": rc, "wall": round(time.time() - t0), "rev": rev, "turbo": os.environ.get("LC_TURBO", "1"),
               "deaths": int((re.findall(r"死亡 (\d+)", last) or [0])[-1]), "at": time.strftime("%Y-%m-%d %H:%M:%S"), "result": last[:600], "out": str(out)}
        with open(rd.REPO / "logs" / "handoff" / "practice.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        rd.say(f"PRACTICE 第 {day} 天 {i}/{a.times} {'过关' if ok else '失败'} rc={rc} {rec['wall']}s {last[:300]}")
        if not ok and a.stop_on_fail:
            break
    rd.say(f"PRACTICE DONE 过关 {wins}/{i}")
    return 0 if wins == a.times else 2


if __name__ == "__main__":
    sys.exit(main())
