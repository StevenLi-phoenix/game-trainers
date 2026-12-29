"""tfctl MCP 服务器（stdio）。一个服务器管两代游戏，每个工具用 game="tf2"/"tf3" 区分。"""
from __future__ import annotations

import json
import os
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP, Image

from . import knowledge, launch, ops
from .client import Client, read_trace
from .view import render

Game = Literal["tf2", "tf3"]
DEFAULT: Game = os.environ.get("TFCTL_GAME", "tf2")  # type: ignore[assignment]
mcp = FastMCP("transport-fever", instructions=(
    "操控 Transport Fever 2 / 3。顺序：tf_start 启动 → tf_call session.new 或 session.load → 循环 { tf_state 看局面 → tf_plan 找最赚钱的线 → tf_route 建线 → tf_advance 推进 }。"
    "游戏在建造和买车时应保持暂停；tf_advance 结束后会自动暂停。规则和数值查 tf_rule。被拒绝的命令会写明缺什么。"))
_clients: dict[str, Client] = {}


def cl(game: str) -> Client:
    return _clients.setdefault(game, Client(game))


@mcp.tool()
def tf_start(game: Game = DEFAULT) -> str:
    """启动游戏并等桥上线（已在运行就直接返回）。之后用 tf_call('session.new') 或 tf_call('session.load')。"""
    return render("start", launch.start(game))


@mcp.tool()
def tf_stop(game: Game = DEFAULT) -> str:
    """正常退出游戏（不存盘）并还原玩家原来的设置文件。"""
    return render("stop", launch.stop(game))


@mcp.tool()
def tf_state(game: Game = DEFAULT) -> str:
    """总览：日期、资金、近 12 个月收支、线路与问题。"""
    return render("state", cl(game).call("state"))


@mcp.tool()
def tf_plan(game: Game = DEFAULT, n: int = 10, cargo: str | None = None) -> str:
    """按回本年限给公路货运候选线路排序：货种、起讫实体 id、建议车型和车数、投资与回本年限。"""
    return render("plan", ops.plan(cl(game), n=n, cargo=cargo))


@mcp.tool()
def tf_route(src: int, dst: int, game: Game = DEFAULT, model: str | None = None, count: int | None = None, passengers: bool = False) -> str:
    """建一整条公路线（车站、车库、线路、买车，绕路太远会先修路）。货运的 src/dst 用 tf_plan 给出的 from/to；
    passengers=true 建两座城市之间的公交线，src/dst 填城市 id。"""
    return render("route", ops.route(cl(game), **{"from": src, "to": dst, "model": model, "count": count, "cargo": "PASSENGERS" if passengers else None}))


@mcp.tool()
def tf_advance(days: float = 30, game: Game = DEFAULT, floor: float | None = None) -> str:
    """推进游戏 days 天后暂停，返回期间余额变化。floor：余额跌破它就提前停。"""
    return render("advance", ops.advance(cl(game), days=days, floor=floor))


@mcp.tool()
def tf_call(command: str, args: dict[str, Any] | None = None, game: Game = DEFAULT, timeout: float = 90) -> str:
    """执行一条桥命令，如 industries、towns、stations、lines、build.station、vehicle.buy。全集见 tf_commands。"""
    return render(command, cl(game).call(command, timeout=timeout, **(args or {})))


@mcp.tool()
def tf_commands(game: Game = DEFAULT) -> str:
    """列出桥的全部命令和说明。"""
    return render("help", cl(game).call("help"))


@mcp.tool()
def tf_rule(query: str, game: Game = DEFAULT) -> str:
    """查规则：配方、货物、收入公式、城市增长、公司等级、关卡条件等；空格分隔多个关键词。"""
    return knowledge.lookup(game, query)


@mcp.tool()
def tf_trace(game: Game = DEFAULT, n: int = 40, kind: str | None = None) -> str:
    """最近的结构化 trace（命令、建造重试、会话事件）。"""
    return "\n".join(json.dumps(e, ensure_ascii=False) for e in read_trace(game, n, kind)) or "（空）"


@mcp.tool()
def tf_screenshot(game: Game = DEFAULT) -> Image:
    """截取游戏窗口。"""
    return Image(path=launch.screenshot(game))


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
