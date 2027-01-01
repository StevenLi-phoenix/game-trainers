"""开新周目并连续打到第 50 天（验收局用）。

  python tools/new_run.py 11                      # 备份存档 -> 重启游戏 -> 新游戏 -> 第 1–50 天
  python tools/new_run.py 13 --real-from 46       # 从第 46 天起原速（LC_TURBO=0）

只在第 50 天片尾之后用。周目编号走环境变量 LC_RUN（只影响日志命名）；规则版本仍是 schedule.ACTIVE_RUN。
`title.newgame` 是插件的管理员命令：只在发那一条命令时放标志文件，马上移走。新游戏必须在刚启动的标题界面开（docs/game-api.md）。
任何一天失败就停，不自动重打：验收要求零重试。
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time

import practice_day as pd
import run_days as rd


def start(run: int) -> bool:
    rd.snapshot()
    dst = rd.SAVES / f"run{run}" / "before"
    if dst.exists():
        rd.say(f"STOP {dst} 已存在：第 {run} 周目开过了")
        return False
    dst.mkdir(parents=True)
    for f in rd.SAVE_SRC.glob("*.dat"):
        shutil.copy2(f, dst / f.name)
    rd.say(f"存档备份 {len(list(dst.iterdir()))} 个文件 -> {dst}")
    if str(rd.call("phase") or "") != "title":
        rd.say("STOP 不在标题界面")
        return False
    pid = rd.game_pid()     # 在标题界面，已存盘：关掉游戏，把插件重新编译成仓库里的版本再启动
    subprocess.run(["powershell", "-NoProfile", "-Command", f"Stop-Process -Id {pid}; Wait-Process -Id {pid} -Timeout 30 -ErrorAction SilentlyContinue"], timeout=60)
    time.sleep(2)
    b = None if os.environ.get("LC_GAME_DIR") else subprocess.run(["dotnet", "build", "-c", "Release"], cwd=rd.REPO / "mod" / "LobotomyController", capture_output=True, text=True, errors="replace")
    rd.say("多开的副本：用复制过来的插件" if b is None else f"插件编译 rc={b.returncode}")
    if b and b.returncode:
        print(b.stdout[-1500:], flush=True)
        return False
    subprocess.run(["powershell", "-NoProfile", "-File", str(rd.REPO / "tools" / "restart_game.ps1")], cwd=rd.REPO, timeout=300)
    end = time.time() + 240
    while time.time() < end:
        ph = str(rd.call("phase") or "")
        if ph == "title":
            break
        if ph == "intro":
            rd.call("intro.skip")
        time.sleep(2)
    else:
        rd.say("STOP 到不了标题界面")
        return False
    rd.mute()
    time.sleep(3)
    team = rd.LIVE / "logs" / "play" / "team.json"      # 上一周目的队伍，新游戏里没有这些人
    if team.exists():
        (rd.BASE / "state").mkdir(exist_ok=True)
        team.replace(rd.BASE / "state" / f"team-before-run{run}.json")
    pd.FLAG.write_text("new_run.py\n", encoding="utf-8")
    try:
        r = rd.call("title.newgame", confirm=True)
    finally:
        pd.FLAG.replace(rd.BASE / "state" / "lc-admin.flag.used")
    rd.say("title.newgame ->", r)
    end = time.time() + 180
    while time.time() < end:
        ph, day = str(rd.call("phase") or ""), (rd.call("state") or {}).get("day")
        if ph.startswith(("story", "prepare")):
            rd.say(f"新游戏：phase={ph} day={day}")
            return day == 1
        time.sleep(2)
    rd.say(f"STOP 新游戏没有开起来 phase={ph}")
    return False


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("run", type=int)
    ap.add_argument("--real-from", type=int, default=0, help="从这一天起原速")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    os.environ["LC_RUN"] = rd.ENV["LC_RUN"] = str(a.run)
    if not start(a.run):
        return 9
    legs = [(a.real_from - 1, None), (50, "0")] if a.real_from else [(50, None)]
    for until, turbo in legs:
        env = {**rd.ENV, **({"LC_TURBO": turbo} if turbo else {})}
        rc = subprocess.run([sys.executable, str(rd.REPO / "tools" / "run_days.py"), "--until", str(until)], env=env).returncode
        if rc:
            return rc
    return 0


if __name__ == "__main__":
    sys.exit(main())
