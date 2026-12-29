"""pukey-mcp —— 酒鬼女神的酒诡 MCP 服务器（stdio）。

pk_state 看局面，pk_act 执行动作并推进到下一个决策点，pk_rule 查规则；其余是兜底。
"""
from __future__ import annotations

import json
import os
from typing import Any

from mcp.server.fastmcp import FastMCP, Image

from . import knowledge
from .client import Client, read_trace, screenshot
from .view import render

mcp = FastMCP("pukey", instructions=(
    "操控《酒鬼女神的酒诡》。先 pk_start 到标题，再循环：看 state.awaiting.kind 与 how → pk_act 执行 → 返回里已含下一个决策点和途中台词。"
    "被拒绝的动作会说明原因。没翻开的杯子不提供度数，这是规则内的信息限制。规则与数值查 pk_rule。"))
_c = Client()


def _show(r: dict) -> str:
    return render(r["state"], r.get("transcript"), r.get("result")) if "state" in r else json.dumps(r, ensure_ascii=False)


@mcp.tool()
def pk_start(timeout: float = 90) -> str:
    """从启动画面推进到标题（或当前局面的下一个决策点）。游戏没开时先运行 tools/launch.ps1。"""
    return _show(_c.advance(timeout=timeout))


@mcp.tool()
def pk_state(full: bool = False) -> str:
    """当前局面：awaiting（在等什么决策、可用命令）、battle、search、run。full=true 返回完整 JSON 并附全部可点按钮。"""
    st = _c.call("state", full=full or None)
    return json.dumps(st, ensure_ascii=False) if full else render(st)


@mcp.tool()
def pk_act(command: str, args: dict[str, Any] | None = None, advance: bool = True, timeout: float = 180) -> str:
    """执行一个动作命令，然后自动过掉动画/台词/提示，停在下一个决策点。
    常用：bottle.accept/reroll、fam.accept/reroll、trick.use{index}、trick.done、glass.pick{index}、discard{indices}、
    coin.stop、search.interact{spot}、soul.accept/reject、choose{index|side}、title.new/continue/difficulty。全集见 pk_commands。"""
    return _show(_c.act(command, advance=advance, timeout=timeout, **(args or {})))


@mcp.tool()
def pk_advance(timeout: float = 180, skip: bool = True) -> str:
    """不做动作，只推进到下一个决策点。skip=false 时不跳过漫画和影片。"""
    return _show(_c.advance(timeout=timeout, skip=skip))


@mcp.tool()
def pk_rule(query: str) -> str:
    """查规则：酒、酒诡、梵诡、灵魂、关卡、玩家等级（名称、ID 或 levels/souls/drinks/tricks/fam）。"""
    return knowledge.lookup(query)


@mcp.tool()
def pk_commands() -> list[dict]:
    """游戏内桥的全部命令与说明。"""
    return _c.call("help")


@mcp.tool()
def pk_call(command: str, args: dict[str, Any] | None = None) -> Any:
    """兜底：执行任意一条桥命令，不自动推进。"""
    return _c.call(command, **(args or {}))


@mcp.tool()
def pk_trace(n: int = 40, kind: str | None = None) -> str:
    """最近的结构化 trace（命令、阶段切换、醉酒度/金币/手牌变化、台词）。"""
    ev = [e for e in read_trace() if not kind or e.get("kind") == kind]
    return "\n".join(json.dumps(e, ensure_ascii=False) for e in ev[-n:])


@mcp.tool()
def pk_screenshot() -> Image:
    """截取游戏窗口。"""
    return Image(path=screenshot(os.environ.get("PUKEY_SHOT")))


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
