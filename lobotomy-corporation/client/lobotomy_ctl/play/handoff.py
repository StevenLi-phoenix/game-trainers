"""交接文件 logs/handoff/run<N>.md（plan.md 8.2）：每天结束时追加一段固定格式的摘要。短段玩家只靠它加游戏状态交接。

format_entry 是纯函数（tests/test_play.py 覆盖）；collect 从游戏读当前状态拼出它要的数据。
"""
from __future__ import annotations

import os
import time

from .. import schedule
from ..client import GameError
from .common import GRADE, REPO, Ctx, grade_of

HANDOFF_DIR = os.path.join(REPO, "logs", "handoff")


def handoff_path(run: int | None = None) -> str:
    return os.path.join(HANDOFF_DIR, f"run{run or schedule.run_label()}.md")


def _dist(values: list[int]) -> str:
    cnt: dict = {}
    for v in values:
        cnt[v] = cnt.get(v, 0) + 1
    return " ".join(f"{GRADE.get(k, '无')}×{v}" for k, v in sorted(cnt.items())) or "无"


def format_entry(d: dict) -> str:
    """d: day, run, cleared(bool), attempts, result(str), deaths[list], levels{1..5:n}, armor[grades], weapon[grades],
    missions[str], overtime(str), next{day, expand, cores, mission, cap, task, extract, staffing}, story(str), notes[list]."""
    lv = d.get("levels") or {}
    nx = d.get("next") or {}
    lines = [
        f"## 第 {d['day']} 天（第 {d.get('run', schedule.run_label())} 周目）  {d.get('time', '')}",
        f"- 结果：{'通关' if d.get('cleared') else '未通关'}；{d.get('result', '')}；尝试 {d.get('attempts', 1)} 次",
        "- 死亡：" + ("；".join(d.get("deaths") or []) or "无"),
        f"- 人员：{sum(lv.values())} 人；L3 {lv.get(3, 0)} / L4 {lv.get(4, 0)} / L5 {lv.get(5, 0)}（L1 {lv.get(1, 0)} / L2 {lv.get(2, 0)}）",
        f"- 装备：护甲 {_dist(d.get('armor') or [])}；武器 {_dist(d.get('weapon') or [])}" + (f"；ALEPH 共 {d['aleph']} 件" + ("**（不够 903 的 8 件）**" if d['aleph'] < schedule.ALEPH_NEED and schedule.aleph_stored(d["day"]) else "") if d.get("aleph") is not None else ""),
        "- 任务：" + ("；".join(d.get("missions") or []) or "无进行中"),
        f"- 加班：{d.get('overtime') or '无'}",
        f"- 下一天（第 {nx.get('day', '?')} 天）计划：" + "；".join(x for x in (
            f"扩建 {nx['expand']}" if nx.get("expand") else "",
            f"核心 {nx['cores']}" if nx.get("cores") else "",
            f"任务 {nx['mission']}" if nx.get("mission") else "",
            f"加班上限 {nx.get('cap') or '不限'}",
            f"抽取：{nx['extract']}" if nx.get("extract") else "",
            nx.get("task") or "", f"目标：{nx['staffing']}" if nx.get("staffing") else "") if x),
    ]
    if d.get("story"):
        lines.append(f"- 已做：{d['story']}")
    if d.get("notes"):
        lines.append("- 问题：" + "；".join(d["notes"]))
    return "\n".join(lines) + "\n"


def next_plan(day: int) -> dict:
    p = schedule.day(day)
    if not p:
        return {"day": day}
    return {"day": day, "expand": "/".join(schedule.CN.get(s, s) for s in p.expand[:1]),
            "cores": "/".join(schedule.CN.get(s, s) for s in p.cores), "mission": p.mission, "cap": p.overtime_cap,
            "task": p.task.replace("**", ""), "extract": schedule.extract_text(p), "staffing": p.staffing}


def collect(ctx: Ctx, day: int, work: dict | None, attempts: int, result: dict | None, story: dict | None) -> dict:
    """从游戏读员工、装备、任务。部署阶段 state 有员工；否则用工作日最后一次 manage.state 的员工。"""
    agents = []
    try:
        st = ctx.c.call("state")
        if str(st.get("phase", "")).startswith("prepare"):
            agents = st["prepare"]["agents"] + st["prepare"].get("spareAgents", [])
    except GameError:
        pass
    if not agents and work:
        agents = [a for a in work.get("agents") or [] if not a.get("dead")]
    try:
        inv = ctx.c.call("equip.list")
    except GameError:
        inv = []
    alive = {a["id"] for a in agents if not a.get("dead")}
    levels: dict = {}
    for a in agents:
        if a["id"] in alive:
            levels[a.get("level") or 1] = levels.get(a.get("level") or 1, 0) + 1
    armor = [grade_of(e) for e in inv if e["type"] == "ARMOR" and e.get("owner") in alive]
    armor += [0] * (len(alive) - len(armor))
    weapon = [grade_of(e) for e in inv if e["type"] == "WEAPON" and e.get("owner") in alive]
    missions = []
    try:
        for m in (ctx.c.call("mission.list") or {}).get("missions") or []:
            sc = m.get("success") or {}
            missions.append(f"{m['id']} {m.get('title')} {sc.get('current')}/{sc.get('goal')}（{m.get('state')}）")
    except GameError:
        pass
    w = work or {}
    if w.get("overtime"):
        ot = f"加班 L{w['overtime']['from']}→L{w['overtime']['to']}（上限 {w['overtime'].get('cap')}）"
    elif w:
        ot = f"未加班；最高熔毁 L{w.get('meltdownLevel')}"
    else:
        ot = "无"
    if w.get("reason"):
        ot += f"；{w['reason']}"
    energy = (result or {}).get("energy", w.get("energy"))
    need = (result or {}).get("energyNeed", w.get("energyNeed"))
    res = f"能源 {energy if energy is None else round(energy)}/{need}"
    if w.get("ordeals") or w.get("escapes"):
        res += f"；考验 {','.join(w.get('ordeals') or []) or '无'}；出逃 {','.join(w.get('escapes') or []) or '无'}"
    st_txt = ""
    if story:
        st_txt = "；".join(x for x in (
            ("抽取 " + "、".join(n for n in story.get("picked") or [] if n)) if story.get("picked") else "",
            f"扩建 {schedule.CN.get(story['expanded'], story['expanded'])}" if story.get("expanded") else "") if x)
    return {"day": day, "run": schedule.run_label(), "time": time.strftime("%Y-%m-%d %H:%M"),
            "cleared": w.get("status") == "ended", "attempts": attempts, "result": res, "deaths": w.get("deaths") or [],
            "levels": levels, "armor": armor, "weapon": weapon,
            "aleph": sum(grade_of(e) >= 5 and e["type"] in ("ARMOR", "WEAPON") for e in inv), "missions": missions, "overtime": ot,
            "next": next_plan(day + 1), "story": (f"第 {day + 1} 天剧情：" + st_txt) if st_txt else "", "notes": list(ctx.notes)}


def append(entry: str, run: int | None = None) -> str:
    os.makedirs(HANDOFF_DIR, exist_ok=True)
    p = handoff_path(run)
    new = not os.path.exists(p)
    with open(p, "a", encoding="utf-8") as f:
        if new:
            f.write(f"# 第 {run or schedule.run_label()} 周目交接记录\n\n由 `python -m lobotomy_ctl.play day` 每天结束时追加。\n\n")
        f.write(entry + "\n")
    return p
