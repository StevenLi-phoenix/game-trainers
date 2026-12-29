"""与游戏内 LobotomyController 插件通信的客户端（TCP，每行一个 JSON）。"""
from __future__ import annotations

import itertools
import json
import sys
import os
import socket
import time
from typing import Any


class GameError(RuntimeError):
    pass


def _emit_notes(result) -> None:
    """抽取时插件附带的管理须知（每天一次）固定打印到 stderr：不管调用方是 CLI、MCP 还是玩家自己的脚本，都会出现在输出里。"""
    try:
        notes = result.get("story", {}).get("managementNotes") if isinstance(result, dict) else None
    except AttributeError:
        notes = None
    if not notes:
        return
    lines = ["===== 管理须知（设施内全部异想体 + 今日候选，每天只出现这一次）====="]
    for n in notes:
        lines.append(f"[{n.get('source')}] {n.get('code')} {n.get('name')} ({n.get('risk')})")
        for i, t in enumerate(n.get("tips") or [], 1):
            lines.append(f"  {i}. {t}")
    print("\n".join(lines), file=sys.stderr, flush=True)


class Client:
    forbid: frozenset = frozenset()     # 这些命令一律不发（第 49 天全天：time.pause / time.step / time.speed，见 play.kether.hands_off）
    tracer = None   # trace.Tracer：每次调用（参数、完整结果、耗时）写进当天的 trace（play.common.Ctx 装上）

    def __init__(self, host: str = "127.0.0.1", port: int | None = None, timeout: float = 70.0):
        self.host = host
        self.port = port or int(os.environ.get("LC_CONTROLLER_PORT", "47811"))
        self.timeout = timeout
        self._sock: socket.socket | None = None
        self._buf = b""
        self._ids = itertools.count(1)

    def _connect(self) -> None:
        # 插件按 lc-plan.json 拒绝与计划不符的操作；它由 schedule.py 生成，每次连接时同步（内容不变不写）
        try:
            from .schedule import ensure_exported
            ensure_exported()
        except Exception as e:  # 计划导出失败不影响连接；插件会在缺计划时拒绝依赖计划的命令
            print(f"warning: plan export failed: {e}", file=sys.stderr)
        s = socket.create_connection((self.host, self.port), timeout=self.timeout)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._sock, self._buf = s, b""

    def close(self) -> None:
        if self._sock:
            try:
                self._sock.close()
            finally:
                self._sock = None

    def call(self, cmd: str, **args: Any) -> Any:
        """执行一条命令，返回 result；失败抛 GameError。连接断开时自动重连一次。"""
        hit = self.forbid & {cmd, *(c.get("cmd") for c in args.get("cmds") or [] if isinstance(c, dict))} if self.forbid else None
        if hit:
            raise GameError(f"refused by client: {'/'.join(sorted(hit))} is forbidden today (Kether day 49: every pause kills or panics agents)")
        if cmd == "agent.kit" and not args.pop("accept_panic_death", None):
            from . import knowledge as kb
            x = next((x for x in self.call("manage.state").get("creatures") or [] if x.get("id") == args.get("creature")), {})
            if kb.rule(x.get("metaId")).get("panic_kills_reader"):
                raise GameError(f"refused: {x.get('name')}: an agent who used it today dies at once when they panic (accept_panic_death=true to override)")
        req = {"id": next(self._ids), "cmd": cmd, "args": {k: v for k, v in args.items() if v is not None}}
        data = (json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8")
        t0 = time.perf_counter()
        for attempt in range(2):
            try:
                if self._sock is None:
                    self._connect()
                self._sock.sendall(data)
                line = self._readline()
                break
            except (OSError, ConnectionError):
                self.close()
                if attempt:
                    raise GameError(f"cannot reach game at {self.host}:{self.port} (is the game running with the plugin?)")
        resp = json.loads(line)
        if self.tracer is not None:
            self.tracer.on_call(cmd, req["args"], bool(resp.get("ok")), resp.get("result") if resp.get("ok") else resp.get("error"),
                                round((time.perf_counter() - t0) * 1000, 1))
        if not resp.get("ok"):
            raise GameError(resp.get("error", "unknown error"))
        result = resp.get("result")
        _emit_notes(result)
        return result

    def _readline(self) -> str:
        while b"\n" not in self._buf:
            chunk = self._sock.recv(1 << 16)
            if not chunk:
                raise ConnectionError("connection closed")
            self._buf += chunk
        line, self._buf = self._buf.split(b"\n", 1)
        return line.decode("utf-8")

    def wait_until(self, predicate, timeout: float = 120.0, interval: float = 0.5, what: str = "condition"):
        """轮询直到 predicate(client) 为真；用于等待场景切换、工作结束等。"""
        end = time.time() + timeout
        last_err = None
        while time.time() < end:
            try:
                v = predicate(self)
                if v:
                    return v
            except GameError as e:  # 场景切换过程中可能暂时失败
                last_err = e
            except OSError as e:
                last_err = e
                self.close()
            time.sleep(interval)
        raise GameError(f"timeout waiting for {what}" + (f" (last error: {last_err})" if last_err else ""))
