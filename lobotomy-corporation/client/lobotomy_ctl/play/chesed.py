"""切瑟德核心抑制（任务 805）。机制核对自 decompiled/Assembly-CSharp：ChesedBossBase.cs、ChesedBossBuf.cs、CreatureOverloadManager.cs。

- 过关 = 能源满 且 熔毁等级 ≥ 8（ChesedBossBase.IsCleared）。等级到 8 = **L7 的槽满**那一刻；午夜要 L8 的槽满才出来，
  所以能源在 L7 槽满前够了就不会遇到午夜。能源不够也不算输：L8 还有整槽的开工可以补能源，补够立刻过关。
- 点亮的伤害类型对所有员工、文职 ×5（UnitBuf.OnTakeDamage），工作伤害、考验、出逃都算；恐惧伤害（TakeDamageWithoutEffect）不算。
- 每次槽满重掷（SetDamageMultiplied）：L1、L2 是 1 种（R/W/B 里和上一种不同的），L3–L5 是 2 种（四选二），L6–L7 是 3 种（四选三）。
  正在做的工作在重掷后马上按新类型挨打 -> 一份跨过槽满的工作要按"下一次可能点亮的类型"也能活来选人。
- 插件 combat.defense 是护甲系数，不含这个 ×5；点亮的类型从 ChesedBossBase.currentDamageMultiplied 只读取得（PATH）。
"""
from __future__ import annotations

from .. import knowledge as kb

PATH = "SefiraBossManager.Instance.CurrentBossBase.currentDamageMultiplied"
MULT = 5.0
CLEAR_LEVEL = 8
TYPES = ("R", "W", "B", "P")
ENUM = {1: "R", 2: "W", 3: "B", 4: "P"}     # RwbpType：N=0 R=1 W=2 B=3 P=4
# 考验单位的伤害类型（按 ordealType 前缀）：琥珀、血色、绿色红伤；紫色黎明自爆白、正午落地红 + 黑；靛蓝黑
ORDEAL_TYPES = {"Bug": "R", "Circus": "R", "Machine": "R", "OutterGod": "RWB", "Scavenger": "B", "Fixer": "RWBP"}
# 点亮时不硬拼：正午以上的考验和所有出逃的异想体（×5 后一下 50–150）。黎明照打（每下 1–5，HP 少）
BULLET_HP, BULLET_SP = 0.55, 0.5            # 这一天的回复子弹门槛（平时 0.35 / 0.3）


def active(s: dict) -> bool:
    return str(s.get("coreSuppression") or "") == "CHESED"


def parse(raw) -> frozenset:
    """reflect.get 的返回（枚举名或数字的列表）-> {"R", ...}。"""
    out = set()
    for x in raw or []:
        t = ENUM.get(int(x)) if isinstance(x, (int, float)) else str(x)
        if t in TYPES:
            out.add(t)
    return frozenset(out)


def next_types(level: int, lit: frozenset) -> frozenset:
    """下一次槽满可能点亮的类型（并集）。L7 的槽满就是过关，不用管之后。"""
    if level >= CLEAR_LEVEL - 1:
        return frozenset()
    if level <= 1:          # 还是 1 种：不重复上一种，不出苍白
        return frozenset("RWB") - lit
    return frozenset(TYPES)


def project(agents: list[dict], types) -> list[dict]:
    """护甲系数 × 5（types 里的类型）。workvalue.evaluate、realtime.melt_safe、dusk.hit_damage 都从 combat.defense 取数。"""
    if not types:
        return agents
    out = []
    for a in agents:
        c = a.get("combat") or {}
        d = dict(c.get("defense") or {})
        for t in types:
            d[t] = float(d.get(t, 1.0) or 0) * MULT
        out.append({**a, "combat": {**c, "defense": d}})
    return out


def hostile_types(h: dict) -> frozenset:
    if h.get("kind") == "ordeal":
        t = str(h.get("ordealType") or "")
        return frozenset(next((v for k, v in ORDEAL_TYPES.items() if t.startswith(k)), "RWBP"))
    wd = (kb.codex().get(h.get("metaId")) or {}).get("workDamage") or {}
    return frozenset(wd.get("type") or "RWBP")


def no_fight(hostiles: list[dict], lit: frozenset) -> set:
    """现在不打的敌对单位：伤害类型正点亮的出逃异想体和黎明以外的考验。下一次槽满会重掷，那时再打。"""
    return {h["id"] for h in hostiles if h.get("kind") in ("ordeal", "creature") and (h.get("hp") or 0) > 0
            and not str(h.get("ordealType") or "").endswith("Dawn") and hostile_types(h) & lit}


WORK_PE = 12            # 一份正在做的工作预计带来的能源（L5 员工、15–20 箱）


def fill_room(s: dict, inflight: int) -> int | None:
    """L7、能源还差一点、而正在做的工作做完就够：先别把槽顶满（顶满 = L8，再拖就是午夜）。返回还能开几份；不限制返回 None。"""
    lv, g, mx = s.get("meltdownLevel") or 0, s.get("meltdownGauge"), s.get("meltdownMax")
    e, need = float(s.get("energy") or 0), float(s.get("energyNeed") or 1e9)
    if lv not in (CLEAR_LEVEL - 1, CLEAR_LEVEL) or g is None or not mx or e >= need:
        return None
    working = sum(1 for x in s.get("creatures") or [] if "WORK" in str(x.get("state")).upper())
    if e + working * WORK_PE < need:
        return None
    return max(0, mx - 1 - g - inflight)


def panic_hold(s: dict, inflight: int) -> bool:
    """再派一份就可能达标过关、而有人还在恐慌：先打醒。过关瞬间恐慌的人会死、装备一起丢（OnStageEnd；第 44 天尼克尔）。"""
    if not any(a.get("panic") and not a.get("dead") for a in s.get("agents") or []):
        return False
    lv, g, mx = s.get("meltdownLevel") or 0, s.get("meltdownGauge") or 0, s.get("meltdownMax") or 99
    full = float(s.get("energy") or 0) + WORK_PE * (inflight + 1) >= float(s.get("energyNeed") or 1e9)
    return full and (lv >= CLEAR_LEVEL or lv == CLEAR_LEVEL - 1 and g + inflight + 1 >= mx)


def passed(s: dict, max_level: int) -> bool:
    """工作日自己结束时算不算过关：最后一次看到的等级和能源已经到线（最后一格槽、最后几点能源可能在两次轮询之间）。"""
    lv = max(max_level, s.get("meltdownLevel") or 0)
    g, mx = s.get("meltdownGauge") or 0, s.get("meltdownMax") or 0
    at = lv >= CLEAR_LEVEL or (lv == CLEAR_LEVEL - 1 and mx and g >= mx - 3)
    return bool(at and float(s.get("energy") or 0) >= 0.9 * float(s.get("energyNeed") or 1e9))
