"""lcctl-mcp —— Lobotomy Corporation 的 MCP 服务器（stdio）。

工具分三层：
  1. 语义工具（lc_state / lc_work / lc_suppress ...）：最常用的玩法操作，参数有类型。
  2. lc_call：调用游戏内插件的任意命令（lc_commands 查看全集），覆盖全部能力。
  3. 兜底：lc_ui_buttons / lc_ui_click / lc_reflect_* / lc_screenshot。
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from typing import Any

from mcp.server.fastmcp import FastMCP, Image

from .client import Client, GameError

mcp = FastMCP("lobotomy-corp", instructions=(
    "Controls a running Lobotomy Corporation game through an in-game plugin. "
    "Start with lc_state to see the current phase (title/story/prepare/manage/result) and what actions are available. "
    "During management, the game keeps running in real time: pause with lc_time(pause=true) while thinking. "
    "Use lc_commands for the full command list and lc_call to run any of them."
))
_client = Client()


def _call(cmd: str, **args: Any) -> Any:
    try:
        return _client.call(cmd, **args)
    except GameError as e:
        return {"error": str(e)}


def _j(x: Any) -> str:
    return x if isinstance(x, str) else json.dumps(x, ensure_ascii=False)


@mcp.tool()
def lc_commands() -> str:
    """List every command exposed by the in-game plugin (name + description). Use with lc_call."""
    return _j(_call("help"))


@mcp.tool()
def lc_call(command: str, args: dict | None = None) -> str:
    """Run any plugin command, e.g. command='agent.work', args={'agent':3,'creature':100001,'work':'R'}."""
    return _j(_call(command, **(args or {})))


@mcp.tool()
def lc_state(detail: str = "summary") -> str:
    """Current game phase and state. detail: 'summary' (default) or 'full'."""
    return _j(_call("state", detail=detail))


@mcp.tool()
def lc_screenshot() -> Image:
    """Capture the game screen as PNG (for visual inspection)."""
    path = os.path.join(os.environ.get("LC_TMP") or tempfile.gettempdir(), "lc_shot.png")
    try:
        os.remove(path)
    except OSError:
        pass
    _client.call("screenshot", path=path)
    end = time.time() + 5
    while time.time() < end:
        if os.path.exists(path) and os.path.getsize(path) > 0:
            time.sleep(0.2)
            with open(path, "rb") as f:
                return Image(data=f.read(), format="png")
        time.sleep(0.1)
    raise RuntimeError("screenshot not written")


@mcp.tool()
def lc_ui_buttons(filter: str | None = None) -> str:
    """List visible, clickable UI elements (id, hierarchy path, text). Fallback for any screen."""
    return _j(_call("ui.buttons", filter=filter))


@mcp.tool()
def lc_ui_click(id: int | None = None, path: str | None = None, text: str | None = None) -> str:
    """Click a UI element by id (from lc_ui_buttons), path suffix, or text substring."""
    return _j(_call("ui.click", id=id, path=path, text=text))


@mcp.tool()
def lc_reflect_get(path: str, depth: int = 1) -> str:
    """Read any game value by reflection path, e.g. 'PlayerModel.instance' or 'EnergyModel.instance.energy'."""
    return _j(_call("reflect.get", path=path, depth=depth))


@mcp.tool()
def lc_reflect_call(path: str, args: list | None = None) -> str:
    """Invoke any game method by path, e.g. 'GameManager.currentGameManager.Pause'. Agent/creature params accept ids."""
    return _j(_call("reflect.call", path=path, args=args or []))


def main() -> None:
    from . import mcp_tools  # noqa: F401  注册语义工具
    mcp.run()


if __name__ == "__main__":  # python -m：转到包内模块，保证工具注册在同一个 mcp 实例上
    from lobotomy_ctl.mcp_server import main as _main
    _main()
