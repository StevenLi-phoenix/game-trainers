"""MCP 语义工具：把最常用的玩法操作做成带类型参数的工具。其余能力走 lc_call。"""
from __future__ import annotations

from typing import Literal

from .mcp_server import _call, _j, mcp

Work = Literal["R", "W", "B", "P"]


# ---------- 流程 ----------
@mcp.tool()
def lc_title(action: Literal["continue", "newgame", "challenge"], confirm_overwrite: bool = False) -> str:
    """Title screen. 'newgame' overwrites story progress on the next save and needs confirm_overwrite=true."""
    if action == "newgame":
        return _j(_call("title.newgame", confirm=confirm_overwrite))
    return _j(_call(f"title.{action}"))


@mcp.tool()
def lc_story(action: Literal["advance", "skip", "skipall", "choose", "dismiss"], index: int | None = None, n: int = 1) -> str:
    """Story scene: advance dialogue n times, turn on skip, fast-forward to the next stop (skipall),
    choose an option (index), or dismiss an interstitial popup (mission / percentage / core unlock)."""
    if action == "advance":
        return _j(_call("story.advance", n=n))
    if action == "choose":
        return _j(_call("story.choose", index=index))
    return _j(_call(f"story.{action}"))


@mcp.tool()
def lc_extract(index: int | None = None, metaId: int | None = None, reextract: bool = False) -> str:
    """Pick today's new abnormality (index 0..2 or metaId), or re-roll once if researched."""
    if reextract:
        return _j(_call("extract.reextract"))
    return _j(_call("extract.choose", index=index, metaId=metaId))


@mcp.tool()
def lc_expand(sefira: str | None = None) -> str:
    """Department expansion after the story. sefira e.g. 'YESOD'; omit to skip when nothing can expand."""
    return _j(_call("expand.choose", sefira=sefira) if sefira else _call("expand.skip"))


@mcp.tool()
def lc_result(action: Literal["next", "retry"] = "next") -> str:
    """Day result screen: go to next day, or retry the day."""
    return _j(_call(f"result.{action}"))


# ---------- 部署阶段 ----------
@mcp.tool()
def lc_research(id: int | None = None) -> str:
    """Research window: with id choose+confirm that research; without id list the options (or confirm a core-suppression reward page)."""
    if id is None:
        return _j(_call("research.options"))
    return _j(_call("research.choose", id=id))


@mcp.tool()
def lc_hire(count: int = 1, R: int | None = None, W: int | None = None, B: int | None = None, P: int | None = None) -> str:
    """Hire employees (1 LOB each + stat costs). Optional target stat levels R/W/B/P."""
    return _j(_call("agent.hire", count=count, R=R, W=W, B=B, P=P))


@mcp.tool()
def lc_upgrade(agent: int, R: int | None = None, W: int | None = None, B: int | None = None, P: int | None = None) -> str:
    """Spend LOB to raise an employee's stat levels to the given targets."""
    return _j(_call("agent.upgrade", agent=agent, R=R, W=W, B=B, P=P))


@mcp.tool()
def lc_assign(agent: int, sefira: str | None = None) -> str:
    """Assign/move an employee to a department (e.g. 'MALKUT'); omit sefira to send them back to the reserve."""
    return _j(_call("agent.assign", agent=agent, sefira=sefira) if sefira else _call("agent.unassign", agent=agent))


@mcp.tool()
def lc_equip(agent: int | None = None, equipment: int | None = None, extract_from: int | None = None,
             kind: Literal["weapon", "armor"] = "weapon") -> str:
    """E.G.O: extract_from=<creature id> spends PE boxes to make gear; agent+equipment equips;
    equipment only unequips; no args lists inventory."""
    if extract_from is not None:
        return _j(_call("ego.extract", creature=extract_from, type=kind))
    if equipment is not None and agent is not None:
        return _j(_call("equip.set", agent=agent, equipment=equipment))
    if equipment is not None:
        return _j(_call("equip.unset", equipment=equipment))
    return _j(_call("equip.list"))


@mcp.tool()
def lc_core_suppression(sefira: str) -> str:
    """Toggle a core suppression for today's run (deploy phase only)."""
    return _j(_call("boss.toggle", sefira=sefira))


@mcp.tool()
def lc_start_day() -> str:
    """Start the work day (every opened department needs at least one employee)."""
    return _j(_call("day.start"))


# ---------- 工作日 ----------
@mcp.tool()
def lc_time(pause: bool | None = None, speed: int | None = None) -> str:
    """Pause/resume (pause=true/false) or set speed 1..3."""
    if speed is not None:
        return _j(_call("time.speed", level=speed))
    if pause is None:
        return _j(_call("phase"))
    return _j(_call("time.pause" if pause else "time.resume"))


@mcp.tool()
def lc_work(agent: int, creature: int, work: Work) -> str:
    """Order an employee to work on an abnormality: R=Instinct, W=Insight, B=Attachment, P=Repression."""
    return _j(_call("agent.work", agent=agent, creature=creature, work=work))


@mcp.tool()
def lc_tool(agent: int, creature: int | None = None, return_tool: bool = False) -> str:
    """Use a tool abnormality (creature) with an employee, or return the equipped tool."""
    if return_tool:
        return _j(_call("agent.kit_return", agent=agent))
    return _j(_call("agent.kit", agent=agent, creature=creature))


@mcp.tool()
def lc_suppress(agents: list[int], target: int, kind: str | None = None, cancel: bool = False) -> str:
    """Order employees to attack a hostile unit (see 'hostiles' in lc_state). cancel=true cancels the first agent's suppression."""
    if cancel:
        return _j([_call("agent.cancel_suppress", agent=a) for a in agents])
    return _j(_call("agent.suppress", agents=agents, target=target, kind=kind))


@mcp.tool()
def lc_move(agents: list[int], passage: str) -> str:
    """Move employees to a room/hallway (ids from lc_call('map.passages'))."""
    return _j(_call("agent.move", agents=agents, passage=passage))


@mcp.tool()
def lc_bullet(type: Literal["RECOVER_HP", "RECOVER_MENTAL", "RESIST_R", "RESIST_W", "RESIST_B", "RESIST_P", "SLOW", "EXCUTE"],
              target: int, kind: str | None = None) -> str:
    """Fire a manager bullet at a unit."""
    return _j(_call("bullet.fire", type=type, target=target, kind=kind))


@mcp.tool()
def lc_end_day() -> str:
    """End the day once the energy quota is met."""
    return _j(_call("day.end"))
