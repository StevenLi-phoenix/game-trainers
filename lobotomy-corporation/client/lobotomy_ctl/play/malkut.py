"""马库特核心抑制：工作按钮重映射（core_suppression.md 第 3 节；源码核实，第 31 天写成）。纯逻辑，tests/test_play.py 覆盖。

源码：
- `SefiraBossManager.GetWorkId(id)`：马库特核心日按钮 id（1–4 = R/W/B/P）-> `workId[id-1]`；`RandomizeWorkId` 是 1–4 的一个
  打乱排列（保证不是原样）。`MalkutBossBase` 在 OnStageStart、熔毁等级 1、3 时（OnOverloadActivated -> OnChangePhase）重新打乱；
  熔毁 3 起 `SetWorkCancelableState(false)`，工作派出去就取消不了。
- `CommandWindow.OnWorkSelect` 用 GetWorkId 换算，`CheckMalkutBoss` 把按钮名字改成 "???"，`AgentSlot` 的成功率提示也改成 "?"，
  所以派之前看不出按钮对应哪种工作；派出去以后收容室显示实际工作。插件 `agent.work` 的 `work` 参数是按钮，返回的 `skill`
  （CommandWindow._selectedWork，1–4）就是实际工作类型 —— 等于玩家派完看收容室。
- 通关：能源满 + 熔毁 6（`MalkutBossBase.IsCleared`；耶索德相同）。上层核心日不出正午以上的考验
  （`CreatureOverloadManager.CheckOrdealActivate`：ordeal.level > NOON 且核心部门是 SefiraLevel.UP 时不触发）。

打法（WorkMap + translate）：
- 已知映射：想做的工作 -> 对应按钮。
- 未知：拿去"探"的派工必须对所有还没对上号的工作类型都安全（ok 回调 = workday 的风险门槛），按一个没对上号的按钮派，
  从返回的 skill 记下映射；同一批里的探测各用不同按钮。3 个对上号第 4 个自动推出。
- 什么时候作废（第 6 周目第 24 天按源码改正）：`SefiraBossManager.OnOverloadActivated` 在马库特核心时**每次**熔毁都
  RandomizeWorkId，MalkutBossBase 在等级 1、3 再多打乱一次（OnChangePhase）。所以每次熔毁等级上升都作废
  （第 33 天只在 2、4 清空，第 24 天 L2->L3 时映射全变，按旧映射派错了 3 份工作）。返回的实际工作和预期不符时以返回为准（observe）。
- 打乱前留人（reshuffle_soon）：熔毁槽差 HOLD_MARGIN 格就满时停派日常工作，打乱后空闲的人立刻探；熔毁中的收容室也拿来探。
- 熔毁不能干等：映射不明时，熔毁剩余时间 ≤ URGENT_SECONDS 的那份派工照样按一个没对上号的按钮派出去（urgent），
  超时必定计数器归零，错一种工作通常更便宜；同时用安全的组合主动探（probe_jobs），一轮就能对上 3 个按钮。
"""
from __future__ import annotations

from typing import Callable

WORKS = "RWBP"
RESHUFFLE_LEVELS = tuple(range(2, 11))   # 每次熔毁等级上升都打乱（state 的等级 2–10）
URGENT_SECONDS = 15


class WorkMap:
    def __init__(self):
        self.known: dict[str, str] = {}   # 按钮 -> 实际工作
        self.level = None
        self.levels = RESHUFFLE_LEVELS    # 第 47 天只有 (3, 5)（play/kether.py）

    def sync(self, level) -> bool:
        """熔毁等级上升时清空（返回 True 表示清空过）。"""
        if level != self.level:
            old, self.level = self.level, level
            if level in self.levels and (old is None or (level or 0) > (old or 0)) and self.known:
                self.known.clear()
                return True
        return False

    def observe(self, button: str, skill) -> str | None:
        """agent.work 返回的 skill（1–4）-> 记下 button 的实际工作。返回实际工作字母。"""
        try:
            actual = WORKS[int(skill) - 1]
        except (TypeError, ValueError, IndexError):
            return None
        for b, w in list(self.known.items()):
            if w == actual and b != button:
                del self.known[b]       # 映射是排列：同一实际工作只对应一个按钮（等级变化后旧记录作废）
        self.known[button] = actual
        if len(self.known) == 3:
            b4 = next(b for b in WORKS if b not in self.known)
            self.known[b4] = next(w for w in WORKS if w not in self.known.values())
        return actual

    def button_for(self, want: str) -> str | None:
        return next((b for b, w in self.known.items() if w == want), None)

    def unknown_buttons(self) -> list[str]:
        return [b for b in WORKS if b not in self.known]

    def unknown_works(self) -> list[str]:
        return [w for w in WORKS if w not in self.known.values()]

    def complete(self) -> bool:
        return len(self.known) == 4


SPECIAL_BUTTONS = {100056: "P", 100103: "B", 100032: "B", 100064: "B"}
"""按下去不是派工、而是触发特殊行为的按钮（按按钮编号判，不经过映射）：CENSORED 的 P = 献祭轮盘（Censored.HasUniqueCommandAction(4)），
轮盘开着时游戏一直暂停（第 9 周目第 47 天第 1 次卡住）。映射后落到这个按钮上的工作当天做不了。
魔弹射手、小红帽、粉红小分队的 B = 雇它开枪/委托/保护（各自的 HasUniqueCommandAction(3)）：第 14 周目第 47 天“沟通”以外的工作
映射到 B，按下去魔弹射手扣 10% 能源后一直等鼠标瞄准，这间再也派不了工，程序每 41 秒重试同一间，全天停住。"""

HOLD_MARGIN = 3


def drop_special(matrix: dict, wm: "WorkMap | None", creatures: list[dict]) -> None:
    """成功率表里去掉落在特殊按钮上的工作。wm = None：按钮没被打乱，按钮就是工作本身。"""
    for x in creatures:
        b = SPECIAL_BUTTONS.get(x.get("metaId"))
        w = b if wm is None else wm.known.get(b or "")
        if w:
            for row in matrix.values():
                r = row.get(str(x["id"])) if isinstance(row, dict) else None
                if isinstance(r, dict):
                    r.pop(w, None)


def reshuffle_soon(level, gauge, gmax, margin: int = HOLD_MARGIN, levels=RESHUFFLE_LEVELS) -> bool:
    """下一次熔毁会打乱按钮（每次等级上升都打乱，RESHUFFLE_LEVELS）且熔毁槽差 margin 格就满。
    第 6 周目第 24 天：打乱时人都在做长工作，没人空着探按钮，阴的熔毁 60 秒里只对上 2 个按钮，紧急按错 -> 阴阳出逃、死 L5。
    这时停派日常工作，让人空着等打乱后立刻探。"""
    try:
        lv, g, mx = int(level or 0), float(gauge or 0), float(gmax or 0)
    except (TypeError, ValueError):
        return False
    return (lv + 1) in levels and mx > 0 and g >= mx - margin


def translate(acts: list, wm: WorkMap, ok: Callable[[int, int, str], bool], urgent=frozenset(),
              special: dict | None = None) -> tuple[list, list, list]:
    """把动作里的 agent.work（work = 想做的实际工作）换成按钮。返回 (新动作, 探测 [(agent, creature, 按钮)], 丢掉的 [(agent, creature, work)])。
    已知映射直接换；未知时，对所有未对上号的工作 ok(agent, creature, w) 都为真才拿来探（按一个未用过的未知按钮派），否则丢掉。
    special = {creature id: 不能按的按钮}（SPECIAL_BUTTONS）。
    urgent = 快超时的熔毁派工的员工 id：不安全也按未知按钮派（没有未用过的按钮时用第一个未知按钮）。"""
    out, probes, dropped = [], [], []
    free = wm.unknown_buttons()
    for act in acts:
        if act[0] != "agent.work":
            out.append(act)
            continue
        args = dict(act[1])
        want = args["work"]
        b = wm.button_for(want)
        bad = (special or {}).get(args["creature"])
        if bad and (b == bad or b is None):
            dropped.append((args["agent"], args["creature"], want))
            continue
        if b is not None:
            args["work"] = b
            out.append(("agent.work", args))
            continue
        if free and all(ok(args["agent"], args["creature"], w) for w in wm.unknown_works()):
            args["work"] = free.pop(0)
            out.append(("agent.work", args))
            probes.append((args["agent"], args["creature"], args["work"]))
            continue
        if args["agent"] in urgent and wm.unknown_buttons():
            args["work"] = free.pop(0) if free else wm.unknown_buttons()[0]
            out.append(("agent.work", args))
            probes.append((args["agent"], args["creature"], args["work"]))
            continue
        dropped.append((args["agent"], args["creature"], want))
    return out, probes, dropped


def probe_jobs(wm: WorkMap, agents: list[dict], creatures: list[dict], ok: Callable[[int, int, str], bool],
               used_buttons=(), busy_agents=frozenset(), busy_creatures=frozenset()) -> list:
    """映射不全时主动探：每个还没用过的未知按钮配一个 (空闲员工, 空闲异想体)，要求对所有未对上号的工作都 ok。
    返回 [("agent.work", {"agent", "creature", "work": 按钮})]。"""
    buttons = [b for b in wm.unknown_buttons() if b not in set(used_buttons)]
    if not buttons or wm.complete():
        return []
    out, ua, uc = [], set(busy_agents), set(busy_creatures)
    unk = wm.unknown_works()
    for a in agents:
        if not buttons:
            break
        if a["id"] in ua or a.get("dead") or a.get("panic") or a.get("state") != "IDLE":
            continue
        for x in creatures:
            if x["id"] in uc or x.get("isKit") or x.get("escaped") or not x.get("workable", True):
                continue
            if all(ok(a["id"], x["id"], w) for w in unk):
                out.append(("agent.work", {"agent": a["id"], "creature": x["id"], "work": buttons.pop(0)}))
                ua.add(a["id"])
                uc.add(x["id"])
                break
    return out


__all__ = ["WorkMap", "translate", "probe_jobs", "reshuffle_soon", "WORKS", "RESHUFFLE_LEVELS", "URGENT_SECONDS"]
