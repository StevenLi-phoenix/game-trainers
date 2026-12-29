"""与游戏内 PukeyBridge 通信（文件信箱），以及"自动推进到下一个决策点"的循环。"""
from __future__ import annotations

import json
import os
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

from . import window

GAME = Path(os.environ.get("PUKEY_GAME_DIR", r"C:\Program Files (x86)\Steam\steamapps\common\PUKEY_GODDESS_SHOT_TRICK"))
MOD = GAME / "PUKEY_GODDESS_SHOT_TRICK" / "Binaries" / "Win64" / "ue4ss" / "Mods" / "PukeyBridge"
REPO = Path(__file__).resolve().parents[2]

# 需要玩家拿主意的局面；其余（动画、台词、只有"确定"的弹窗、可跳过影片）由 advance 自动过掉
DECISIONS = {"title", "difficulty", "confirm", "choice", "hand_choice", "bottles", "fam_trick", "tricks", "glass", "glass_target", "discard", "coin_spin", "soul", "search"}


class GameError(RuntimeError):
    pass


class Client:
    def __init__(self, timeout: float = 20.0, ipc: Path | None = None):
        self.ipc = ipc or MOD / "ipc"
        self.timeout = timeout

    def call(self, cmd: str, _timeout: float | None = None, **args: Any) -> Any:
        """执行一条命令并返回 result；失败抛 GameError。"""
        if not self.ipc.is_dir():
            raise GameError(f"bridge is not installed: {self.ipc} (run tools/install.py; set PUKEY_GAME_DIR if the game is elsewhere)")
        rid = uuid.uuid4().hex[:12]
        tmp, req, res = self.ipc / f"req-{rid}.tmp", self.ipc / "req.json", self.ipc / f"res-{rid}.json"
        tmp.write_text(json.dumps({"id": rid, "cmd": cmd, "args": {k: v for k, v in args.items() if v is not None}}, ensure_ascii=False), encoding="utf-8")
        end = time.monotonic() + (_timeout or self.timeout)
        sent = False
        try:
            while time.monotonic() < end:
                if not sent:
                    try:
                        os.rename(tmp, req)     # Windows 上目标已存在会失败：等上一条被取走，多个客户端不会互相覆盖
                        sent = True
                    except OSError:
                        time.sleep(0.005)
                        continue
                if res.exists():
                    try:
                        data = json.loads(res.read_text(encoding="utf-8", errors="replace"))
                        res.unlink()
                    except (PermissionError, json.JSONDecodeError):
                        time.sleep(0.002)
                        continue
                    if not data.get("ok"):
                        raise GameError(data.get("error", "unknown error"))
                    return data.get("result")
                time.sleep(0.004)
        finally:
            tmp.unlink(missing_ok=True)
        if sent:
            try:                                # 没人取走的请求要收回，免得下次开游戏被执行
                if json.loads(req.read_text(encoding="utf-8")).get("id") == rid:
                    req.unlink()
            except (OSError, json.JSONDecodeError):
                pass
        raise GameError("no answer from the game" + ("" if window.find() else " (game window not found: start it with tools/launch.ps1)"))

    # ---------- 自动推进 ----------
    def advance(self, timeout: float = 180.0, skip: bool = True, on_line=None) -> dict:
        """推进到下一个需要决策的局面，返回 {state, transcript}。transcript 是途中出现的台词和弹窗文字。"""
        log: list[str] = []

        def add(line: str):
            line = line.replace("\n", " ").strip()
            if line and (not log or log[-1] != line):
                log.append(line)
                if on_line:
                    on_line(line)

        end = time.monotonic() + timeout
        st: dict = {}
        last_key, stable, errs = None, 0, 0
        while time.monotonic() < end:
            try:
                st = self.call("state")
                errs = 0
            except GameError as e:              # 关卡切换的瞬间可能取不到对象；连续失败就是桥的缺陷，直接抛出
                errs += 1
                if "no answer" in str(e) or errs >= 8:
                    raise
                time.sleep(0.3)
                continue
            if st.get("dialogue"):
                add("「" + st["dialogue"] + "」")
            kind = (st.get("awaiting") or {}).get("kind")
            try:
                if kind in DECISIONS:
                    # 连续两次读到同一局面才算稳定，避开界面淡入的中间态
                    stable = stable + 1 if kind == last_key else 0
                    last_key = kind
                    if stable >= 1:
                        return {"state": st, "transcript": log}
                    time.sleep(0.15)
                    continue
                last_key, stable = kind, 0
                if kind == "next":
                    self.call("next")
                    time.sleep(0.25)
                elif kind == "dialog":
                    r = self.call("confirm")
                    add(f"[{r['window']}] " + " / ".join(r["text"]))
                    time.sleep(0.4)
                elif kind in ("skippable", "logo") and skip:
                    self.call("ui.skip")
                    time.sleep(0.4)
                elif kind == "skip_confirm":
                    self.call("ui.click", name="YesButton" if skip else "NoButton")
                    time.sleep(0.4)
                elif kind == "walk":
                    if self.call("search.walk")["phase"] != "walk":
                        self.call("search.goto", x=0, y=0)
                    time.sleep(0.5)
                elif kind == "anykey":
                    window.press("space")
                    time.sleep(0.8)
                else:
                    time.sleep(0.2)
            except GameError as e:
                if "no answer" in str(e):
                    raise
                time.sleep(0.3)
        raise GameError(f"still busy after {timeout:.0f}s; last awaiting={last_key}; state={json.dumps(st, ensure_ascii=False)[:1500]}")

    def act(self, cmd: str, advance: bool = True, timeout: float = 180.0, **args: Any) -> dict:
        """执行一个动作，然后推进到下一个决策点。"""
        pre: list[str] = []
        try:
            result = self.call(cmd, **args)
        except GameError as e:                  # 决策点刚出现时教学弹窗会晚一拍盖上来：先收掉弹窗再试一次
            if not any(x in str(e) for x in ("now dialog", "now busy", "now next", "input is locked")):
                raise
            pre = self.advance(timeout=30)["transcript"]
            result = self.call(cmd, **args)
        if cmd in ("search.interact", "search.goto", "search.look"):
            self._wait_walk()
        if not advance:
            return {"result": result}
        time.sleep(0.6)                         # 等点击动画把旧界面锁住
        r = self.advance(timeout=timeout)
        return {"result": result, "state": r["state"], "transcript": pre + r["transcript"]}

    def _wait_walk(self, timeout: float = 45.0) -> None:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            w = self.call("search.walk")
            if w["phase"] == "done":
                return
            if w["phase"] in ("failed", "idle"):        # idle：走到一半桥被重载，任务没了
                raise GameError(f"walk failed: {w}")
            time.sleep(0.1)
        raise GameError("walk timeout")


def screenshot(out: str | None = None) -> str:
    out = out or str(REPO / "logs" / "shot.png")
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(REPO / "tools" / "screenshot.ps1"), "-Out", out], capture_output=True, text=True)
    if r.returncode:
        raise GameError("screenshot failed: " + (r.stderr or r.stdout).strip()[:300])
    return out


def trace_files() -> list[Path]:
    return sorted((MOD / "logs").glob("trace-*.jsonl"))


def read_trace(which: str | None = None) -> list[dict]:
    files = trace_files()
    if not files:
        return []
    f = next((x for x in files if which and which in x.name), files[-1])
    out = []
    for ln in f.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            out.append(json.loads(ln))
        except json.JSONDecodeError:
            continue
    return out
