"""连续打：从当前这天打到 --until（含），一天一次 `play day --one-try`，失败就停（不自动重打，先查 trace）。

  python tools/run_days.py --until 45

- 每天开工前把 client/ 复制到 LIVE，从副本运行：打的过程中改仓库里的代码不影响正在跑的这一天（第 10 周目第 1 天踩过：懒加载读到改了一半的文件）。
  LIVE 里的 logs、docs 是指回仓库的目录联接，日志照样写在仓库的 logs/。
- 每天早上备份存档到 SAVES/run<N>/day<DD>（只备份，不回写）。
- 每天一行结果追加到 logs/handoff/run<N>-days.jsonl：重打次数、死亡、用时、原因。验收时按它统计。
- 游戏进程被外部关掉（Steam 重启等）：重新启动、`title.continue` 回到当天早上接着打，单独记成 interrupted，不算打法失败。
退出码：0 打到了；2/3 = play 的返回码（失败 / 要处理）；9 = 游戏起不来或连不上。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
BASE = Path(os.environ.get("LC_WORK_DIR") or REPO / "run")
LIVE = BASE / "live"
SAVES = BASE / "saves"
SAVE_SRC = Path(os.environ["USERPROFILE"]) / "AppData/LocalLow/Project_Moon" / os.environ.get("LC_SAVE_NAME", "Lobotomy")
GAME = os.environ.get("LC_GAME_NAME", "LobotomyCorp")      # 多开：LC_GAME_DIR、LC_GAME_NAME、LC_SAVE_NAME、LC_CONTROLLER_PORT、LC_WORK_DIR 一起换
ENV = {**os.environ, "PYTHONUTF8": "1"}


def say(*a) -> None:
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def game_pid() -> int | None:
    out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {GAME}.exe", "/FO", "CSV", "/NH"], capture_output=True, text=True, errors="replace").stdout
    m = re.search(rf'"{GAME}\.exe","(\d+)"', out)
    return int(m.group(1)) if m else None


def call(cmd: str, **args):
    """从 LIVE 的 client 发一条命令；连不上返回 None。"""
    code = ("import json,sys\nfrom lobotomy_ctl.client import Client\n"
            "print('\\x01'+json.dumps(Client(timeout=20).call(sys.argv[1], **json.loads(sys.argv[2]))))")
    try:
        r = subprocess.run([sys.executable, "-c", code, cmd, json.dumps(args)], cwd=LIVE / "client", env=ENV,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    except subprocess.TimeoutExpired:
        return None
    return json.loads(r.stdout.split("\x01", 1)[1]) if "\x01" in r.stdout else None


def snapshot() -> str:
    """client/ -> LIVE/client；返回提交号（有没提交的改动时加 +dirty）。"""
    LIVE.mkdir(parents=True, exist_ok=True)
    for d in ("logs", "docs"):
        if not (LIVE / d).exists():
            subprocess.run(["cmd", "/c", "mklink", "/J", str(LIVE / d), str(REPO / d)], check=True, capture_output=True)
    dst = LIVE / "client" / "lobotomy_ctl"
    if dst.exists():
        shutil.rmtree(dst)      # 自己生成的副本
    shutil.copytree(REPO / "client" / "lobotomy_ctl", dst, ignore=shutil.ignore_patterns("__pycache__"))
    git = lambda *a: subprocess.run(["git", "-C", str(REPO), *a], capture_output=True, text=True).stdout.strip()
    return git("rev-parse", "--short", "HEAD") + ("+dirty" if git("status", "--porcelain", "client", "mod") else "")


def run_label() -> int:
    """第几周目：LC_RUN，没设就是 LIVE 里的 ACTIVE_RUN（和 schedule.run_label 一致；开打后换过快照也要重新读文件）。"""
    m = re.search(r"^ACTIVE_RUN = (\d+)", (LIVE / "client/lobotomy_ctl/schedule.py").read_text(encoding="utf-8"), re.M)
    return int(os.environ.get("LC_RUN") or m.group(1))


def mute() -> None:
    """在 Windows 音量合成器里静音这一个进程；成了才把游戏内音量设回正常（Steam 录像要有声），没成就先不出声。"""
    for _ in range(5):
        r = subprocess.run(["powershell", "-NoProfile", "-File", str(REPO / "tools" / "mute_game.ps1")], capture_output=True, text=True, errors="replace")
        if r.returncode == 0:
            call("option.volume", master=1, music=1)
            return
        time.sleep(2)
    say("音量合成器里没静音成功，游戏内音量保持原样：", r.stdout.strip())


def ensure_game() -> bool:
    """游戏在跑、已经进了存档（不在标题）。"""
    for _ in range(3):
        if game_pid() is None:
            say("游戏没在运行，启动")
            subprocess.run(["powershell", "-NoProfile", "-File", str(REPO / "tools" / "restart_game.ps1")], cwd=REPO, timeout=300)
        end = time.time() + 240
        while time.time() < end and game_pid() is not None:
            ph = str(call("phase") or "")
            if ph == "intro":
                call("intro.skip")
            elif ph == "title":
                mute()
                call("title.continue")
                time.sleep(3)
            elif ph and not ph.startswith(("loading", "scene")):
                return True
            time.sleep(2)
    return False


def trim(limit_gb: float = 6.0) -> None:
    """游戏每次重载当天都漏一点内存（第 10 周目 3.4 小时涨到 6.3 GB）：在部署阶段（已存盘）超过上限就重启一次。"""
    if str(call("phase") or "") != "prepare":
        return
    r = subprocess.run(["powershell", "-NoProfile", "-Command", "(Get-Process " + GAME + ").PrivateMemorySize64"], capture_output=True, text=True, errors="replace")
    gb = float(r.stdout.strip() or 0) / 2**30
    if gb < limit_gb:
        return
    say(f"游戏专用内存 {gb:.1f} GB，重启一次")
    subprocess.run(["powershell", "-NoProfile", "-File", str(REPO / "tools" / "restart_game.ps1")], cwd=REPO, timeout=300)
    ensure_game()


def backup(run: int, day: int) -> None:
    d = SAVES / f"run{run}" / f"day{day:02d}"
    if not d.exists():
        d.mkdir(parents=True)
        for f in SAVE_SRC.glob("*.dat"):
            shutil.copy2(f, d / f.name)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--until", type=int, required=True)
    ap.add_argument("--limit", type=int, default=14400, help="一天的真实时间上限（秒）")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    breaks = 0
    while True:
        rev = snapshot()
        run = run_label()
        if not ensure_game():
            say("STOP 游戏起不来或连不上")
            return 9
        if ENV.get("LC_SHOW") != "1":
            trim()  # 讲解局不在两个工作日之间主动重启游戏
        day = (call("state") or {}).get("day")
        if not day:
            say("STOP 读不到第几天")
            return 9
        if day > a.until:
            say(f"DONE 已到第 {day} 天")
            return 0
        if (BASE / "pause").exists():       # 要换插件、换代码时：touch 这个文件，打完当天停在部署阶段
            (BASE / "pause").replace(BASE / "pause.done")
            say(f"DONE 按 pause 文件停在第 {day} 天开工前")
            return 0
        if ENV.get("LC_SHOW") != "1":       # 讲解局的声音走虚拟声卡、由录像脚本管；这里静音会把录音也静掉
            mute()
        backup(run, day)
        out = BASE / "out" / f"run{run}-day{day:02d}-{time.strftime('%m%d%H%M%S')}.txt"
        out.parent.mkdir(parents=True, exist_ok=True)
        pid, t0 = game_pid(), time.time()
        with open(out, "w", encoding="utf-8") as fo, open(str(out) + ".err", "w", encoding="utf-8") as fe:
            p = subprocess.Popen([sys.executable, "-m", "lobotomy_ctl.play", "day", "--one-try"], cwd=LIVE / "client", env=ENV, stdout=fo, stderr=fe)
            while p.poll() is None:
                time.sleep(3)
                if time.time() - t0 > a.limit or game_pid() != pid:
                    p.kill()
                    p.wait()
        lost, rc, text = game_pid() != pid, p.returncode, out.read_text(encoding="utf-8")
        last = ([l.strip() for l in text.splitlines() if l.strip().startswith("-> ") and "能源" in l] or [""])[-1]
        rec = {"run": run, "day": day, "rc": rc, "interrupted": lost, "wall": round(time.time() - t0), "rev": rev, "at": time.strftime("%Y-%m-%d %H:%M:%S"),
               "attempt": int((re.findall(r"第 \d+ 天，第 (\d+) 次尝试", text) or [0])[-1]), "deaths": int((re.findall(r"死亡 (\d+)", last) or [0])[-1]),
               "result": last[:400], "out": str(out)}
        with open(LIVE / "logs" / "handoff" / f"run{run}-days.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        say(f"DAY {day} rc={rc} {rec['wall']}s 第 {rec['attempt']} 次 {last[:260]}")
        for l in text.splitlines():
            if l.startswith(("  !", "  加速", "! ")) or "里程碑还差" in l:
                print("   ", l.strip()[:260], flush=True)
        if lost:
            if ENV.get("LC_SHOW") == "1":
                say("STOP 讲解局中断，不自动读档重打")
                return 9
            breaks += 1
            say(f"INTERRUPTED 游戏进程没了（外部关闭），第 {breaks} 次；重新启动、从今天早上接着打")
            if breaks >= 5:
                return 9
            continue
        if rc:
            say(f"STOP 第 {day} 天 rc={rc}，输出 {out}")
            print("\n".join(text.splitlines()[-4:])[:1200], (Path(str(out) + ".err").read_text(encoding="utf-8", errors="replace")[-600:] if rc == 1 else ""), sep="\n", flush=True)
            return rc
        if day >= 50:       # 片尾放完在标题画面：再读档会回到已经打完的一天
            say("DONE 第 50 天打完，已到片尾")
            return 0


if __name__ == "__main__":
    sys.exit(main())
