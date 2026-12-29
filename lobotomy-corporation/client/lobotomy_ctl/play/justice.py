"""侯克玛 1004「灵魂之美」：收工时 ≥10 名在场、活着、没恐慌的员工正义 ≥100（面板值）。没完成就领不到侯克玛核心 1005。

源码：
- 核心日不判别的任务（Mission.CheckConditions：IsAnyBossSessionActivated 且条件不是 DESTROY_CORE 就 return）-> 1004 只能在普通日完成。
- 判定在 OnStageEnd，用当天开工时的数值；当天练的经验在结算画面才加上（ResultScreen -> AgentModel.UpdatePrimaryStat），第二天才算数。
  核心日、704 日的经验照加 -> 前一天就要练够。
- LOB 买不到：StatUI.MaxStatLevel 在侯克玛核心完成前是 5（85–91）。只能靠压迫工作（P）的经验或饰品。
"""
from __future__ import annotations

MISSION, GOAL, STAT = 1004, 10, 100
SPARE = 3               # 多练几个：之后的核心日会死人
MARGIN = 1.0            # 预计经验超过差额这么多才停（取整、结果差）
BONUS = 5.0             # 派工加分：这些人的 P 工作排在别的经验前面（风险门槛照旧）


def open_(missions: list[dict]) -> bool:
    return any(m.get("id") == MISSION and m.get("state") == "inProgress" for m in missions or [])


def trainees(stats: dict) -> dict:
    """{员工 id: 还差的经验}。stats = {id: 正义面板值}。已够的人数 + 练的人数 = GOAL + SPARE，挑离 100 最近的。"""
    have = sum(1 for v in stats.values() if v >= STAT)
    below = sorted(((i, v) for i, v in stats.items() if v < STAT), key=lambda t: (-t[1], t[0]))
    return {i: STAT - v + MARGIN for i, v in below[:max(0, GOAL + SPARE - have)]}


def book(gap: dict, aid: int, work: str, exp: float) -> None:
    """派了一次 P 工作：扣掉预计经验，够了就不再优先。"""
    if work == "P" and aid in gap:
        gap[aid] -= exp
        if gap[aid] <= 0:
            del gap[aid]


def line(stats: dict, core: bool) -> str:
    have = sum(1 for v in stats.values() if v >= STAT)
    return f"1004：正义 ≥{STAT} 的 {have}/{GOAL} 人；" + (
        "今天是核心日，游戏不判这个任务" if core else "收工时这些人在场、活着、没恐慌就完成" if have >= GOAL else "今天完成不了，练够了下一个普通日完成")
