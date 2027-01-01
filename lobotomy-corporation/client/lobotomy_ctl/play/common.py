"""play 各阶段共用的上下文：客户端、输出（决策摘要 / 详细日志）、模型给的覆盖项。"""
from __future__ import annotations

import json
import os
import sys

from ..clock import time
from ..client import Client, GameError
from ..trace import Tracer

RISK = {"ZAYIN": 1, "TETH": 2, "HE": 3, "WAW": 4, "ALEPH": 5}
GRADE = {v: k for k, v in RISK.items()}
REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
LOG_DIR = os.path.join(REPO, "logs", "play")


def grade_of(e: dict | None) -> int:
    """E.G.O 等级（equip.list 的 grade 是 "1".."5"，codex 同；也接受风险等级名）。无装备 = 0。"""
    if not e:
        return 0
    g = str(e.get("grade") or "")
    return int(g) if g.isdigit() else RISK.get(g.upper(), 0)


def level_sum(a: dict) -> int:
    return sum(int(a.get(k) or 0) for k in "RWBP")


class Ctx:
    """一次 play 命令的上下文。

    - say()：决策摘要，打印到 stdout（给模型看，只放做决定需要的信息）；
    - log()：详细过程，只写 logs/play/run<N>-day<D>.log（排查用，不占模型上下文）。
    - ov：覆盖项（--override 文件 + 命令行参数合并），各阶段按需读取。
    - trace(kind, **字段)：结构化决策记录，写进 logs/play/run<N>-day<D>.trace.jsonl（lobotomy_ctl.trace）；
      每次 Client 调用（完整参数/结果/耗时）、manage.state 快照（差异）、插件事件、log() 的文本行由 Tracer 自动记。
    """

    def __init__(self, client: Client | None = None, overrides: dict | None = None, verbose: bool = False):
        self.c = client or Client()
        self.ov = overrides or {}
        self.verbose = verbose
        self._logf = None
        self._log_day = None
        self.notes: list[str] = []    # 写进交接文件"问题"一栏的事
        self.tracer = Tracer()
        self._day = None
        self._attempt = None
        if getattr(self.c, "tracer", None) is None:
            self.c.tracer = self.tracer

    # ---- 输出 ----
    def _file(self, day):
        if day != self._log_day or self._logf is None:
            from ..schedule import run_label
            os.makedirs(LOG_DIR, exist_ok=True)
            if self._logf:
                self._logf.close()
            self._logf = open(os.path.join(LOG_DIR, f"run{run_label()}-day{day}.log"), "a", encoding="utf-8")
            self._log_day = day
        return self._logf

    @property
    def day(self):
        return self._day

    @day.setter
    def day(self, v):
        self._day = v
        from .kether import TIME_KEYS, hands_off
        self.c.forbid = TIME_KEYS if hands_off(v) else frozenset()      # 第 48、49 天全程实时
        self.tracer.set_context(v, self._attempt)

    @property
    def attempt(self):
        """今天第几次尝试（run_day 设；trace 的 a 字段）。"""
        return self._attempt

    @attempt.setter
    def attempt(self, v):
        self._attempt = v
        self.tracer.set_context(self._day, v)

    def trace(self, kind: str, **fields) -> None:
        self.tracer.event(kind, **fields)

    def log(self, msg: str) -> None:
        f = self._file(self.day)
        f.write(time.strftime("%H:%M:%S ") + msg + "\n")
        f.flush()
        self.tracer.text(msg)
        if self.verbose:
            print("  · " + msg, flush=True)

    def say(self, msg: str) -> None:
        print(msg, flush=True)
        self.log("SAY " + msg)

    def note(self, msg: str) -> None:
        """同一条提示只记一次（第 33 天：任务日能源满后 day.end 每秒被拒一次，交接文件和 stdout 被同一句刷屏）。"""
        if msg in self.notes:
            self.log("! (dup) " + msg[:120])
            return
        self.notes.append(msg)
        self.say("! " + msg)

    # ---- 命令 ----
    def call(self, cmd: str, **kw):
        r = self.c.call(cmd, **kw)
        if cmd not in ("state", "manage.state", "phase", "equip.list", "work.matrix", "mission.list", "batch", "plan.status"):
            self.log(f"{cmd} {kw} -> {json.dumps(r, ensure_ascii=False)[:300]}")
        return r

    def try_call(self, cmd: str, **kw):
        try:
            return self.call(cmd, **kw)
        except GameError as e:
            self.log(f"{cmd} {kw} !! {e}")
            return None

    def phase(self) -> str:
        for _ in range(30):
            try:
                return self.c.call("phase")
            except GameError:
                time.sleep(1)
        raise GameError("cannot read phase")

    def wait_phase(self, ok, timeout: float = 180, what: str = "phase") -> str:
        """等到 phase 满足 ok(phase)；加载中的报错忽略。"""
        end = time.time() + timeout
        ph = ""
        while time.time() < end:
            try:
                ph = self.c.call("phase")
                if ok(ph):
                    return ph
            except (GameError, OSError):
                pass
            time.sleep(0.7)
        raise GameError(f"timeout waiting for {what} (last phase {ph})")


def load_overrides(path: str | None) -> dict:
    if not path:
        return {}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def out(*a):
    print(*a, flush=True, file=sys.stdout)
