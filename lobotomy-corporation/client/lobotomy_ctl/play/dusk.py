"""黄昏（马库特 104，plan.md 9.6；docs/wiki/ordeals.md 第 4 节 + 反编译脚本核实，第 29 天写成）。纯函数，tests/test_play.py 覆盖。

哪几种会来（OrdealGenInfo.CreateRandomDusk）：琥珀 BugDusk、猩红 CircusDusk、绿色 MachineDusk 三选一。
白色黄昏（FixerOrdeal）只在科特尔核心抑制日生成（GenerateOrdeals 的 IsKetherBoss 分支），第 31–32 天不会出现；
真出现了就当卡住交给模型（plan 外的情况）。

- 琥珀 BugDusk：正面每 1.5–2 秒红 50–70，HE/WAW 护甲都扛不住 -> 一出现就 day.restart（重开后颜色重新随机：
  OrdealManager.OnGameInit 每次开工调用 GenerateOrdeals）。
  例外：提法列特核心日（熔毁 10 就过关）按文件末尾 amber_* 的估计，全员进收容室待命、只做所在收容室的异想体推熔毁，估计死亡过线才重开。
- 绿色 MachineDusk（MachineDuskOrdeal.MakeDusks / MachineDusk.cs）：4 座工厂各 1000 HP，落在 4 个随机开放部门的横向走廊中心，
  不动不打；黑 2.0；每座 6–12 秒后、之后每 45–60 秒产 3 台绿色黎明/正午（全设施上限 15）；产的时候不吃伤害（CanTakeDamage）。
  打法：WAW 队一座一座拆（同一时间只打一个目标），先清焦点工厂走廊里已产出的机器（会开枪），再打工厂；工厂全拆完再清剩下的机器。
  黑伤武器的人排前面。
- 猩红 CircusDusk（CircusDuskOrdeal.MakeDusk / CircusDusk.cs）：2 只各 850 HP，红 0.6 苍 1.5。
  滚动（只滚向有员工的走廊，横向优先）时 2.5 内的人红 20；到站后停 5–8 秒（groggyDelay），之后打 3.5 内最近的人：
  普通红 12–14，特殊（30% 起，冷却 8–12 秒）正面 4 内红 20–30；20–30 秒冷却后按概率原地再滚。
  打法：它在滚时不派新人（x 坐标在变），停下了再派 WAW 队贴上去；一次打一只。死后在原地生 1 只猩红正午（CircusOrdealCreature.OnDie
  _spawnDown），正午死后生 3 只猩红黎明；所以两只黄昏都死了以后由普通逻辑（正午队/黎明）收尾，ORDEAL_END 要全部打完才算。
- 共同：只派穿 WAW 护甲的 L3+（dusk_team）上前；其余人全躲进本部门没有敌人的收容室，日常派工停下。
  撤退线 HP 50%（DUSK_RETREAT），撤到本部门主房间（Sefira.InitRecovoerPassages：主房间每 10 秒回 6 HP/6 SP，有出逃异想体在场时暂停），
  回到 75%（DUSK_REENGAGE）再上。
- 黄昏前回血（plan：熔毁 6、7 级之前主力回满）：熔毁等级 6/7、今天还没出过黄昏、熔毁槽差 DUSK_MARGIN 格就满时，
  队里 HP 或 SP <90% 的人停止日常工作、回主房间回血，同时停派全部日常工作（槽不再涨），最多等 DUSK_HEAL_MAX 秒游戏时间。
"""
from __future__ import annotations

from .. import knowledge as kb

DUSK_RETREAT = 0.5
DUSK_REENGAGE = 0.75
DUSK_HEAL_TO = 0.9
DUSK_MARGIN = 3
DUSK_HEAL_MAX = 150
DUSK_LEVELS = (6, 7)          # 黄昏在熔毁等级 6（50%）或 7（必定）结束时出现


def otype(h: dict) -> str:
    return str(h.get("ordealType") or "")


def dusk_kind(hostiles: list[dict]) -> str | None:
    """活着的黄昏单位的种类（BugDusk / CircusDusk / MachineDusk / Fixer），没有返回 None。"""
    for h in hostiles:
        if h.get("kind") == "ordeal" and (h.get("hp") or 0) > 0:
            t = otype(h)
            if t.endswith("Dusk"):
                return t
            if t.startswith("Fixer") or "Fixer" in t:
                return "Fixer"
    return None


def dusk_units(hostiles: list[dict]) -> list[dict]:
    return [h for h in hostiles if h.get("kind") == "ordeal" and (h.get("hp") or 0) > 0 and otype(h).endswith("Dusk")]


def dusk_team(agents: list[dict], armor: dict) -> set:
    """黄昏队：活着、没恐慌的 L3+，护甲 WAW 以上（armor = {agentId: 护甲等级}，WAW = 4）。"""
    return {a["id"] for a in agents if not a.get("dead") and not a.get("panic")
            and (a.get("level") or 1) >= 3 and armor.get(a["id"], 0) >= 4}


def black_weapon(a: dict) -> bool:
    return any(str(d).startswith("B") for d in ((a.get("combat") or {}).get("weaponDmg") or []))


def busy_state(a: dict) -> bool:
    return kb.at_work(a, "OBSERVE")


def ready(a: dict, engaged: bool) -> bool:
    """能不能（继续）上：HP ≥ 75% 才新派；已经在打的到 50% 以下才撤（retreat 另判）。SP <50% 不上。"""
    if a.get("dead") or a.get("panic"):
        return False
    hp = a.get("hp", 0) / max(1.0, a.get("maxHp") or 1)
    sp = a.get("sp", 0) / max(1.0, a.get("maxSp") or 1)
    return sp >= 0.5 and hp >= (DUSK_RETREAT if engaged else DUSK_REENGAGE)


def retreaters(agents: list[dict], team: set, busy: dict) -> list[int]:
    """在打黄昏阶段任何敌人、HP <50% 或 SP <50% 的队员，以及不在队里却在打的人（L1–2、非 WAW 护甲）。"""
    out = []
    for a in agents:
        if a["id"] not in busy or a.get("dead") or a.get("panic"):
            continue
        if a["id"] not in team or not ready(a, engaged=True):
            out.append(a["id"])
    return out


class Mover:
    """猩红黄昏是否在滚动：按 (走廊, x) 和 playTime 记最近一次位置；同一走廊、x 变化 <0.3 且至少过了 0.8 秒 = 停着。"""

    def __init__(self):
        self.pos: dict = {}       # id -> (passage, x, t_since_same)

    def update(self, hostiles: list[dict], now: float) -> None:
        for h in hostiles:
            if h.get("kind") != "ordeal":
                continue
            p, x = h.get("passage"), h.get("x")
            old = self.pos.get(h["id"])
            if old and old[0] == p and x is not None and old[1] is not None and abs(float(x) - float(old[1])) < 0.3:
                self.pos[h["id"]] = (p, x, old[2])
            else:
                self.pos[h["id"]] = (p, x, now)

    def stopped(self, h: dict, now: float) -> bool:
        old = self.pos.get(h["id"])
        return bool(old) and now - old[2] >= 0.8


def machine_target(hostiles: list[dict], focus: int | None) -> dict | None:
    """绿色黄昏：先保持焦点工厂（没拆完就不换）；焦点走廊里有产出来的机器先打它；工厂都拆完了，打剩下的机器里 HP 最低的。"""
    live = [h for h in hostiles if h.get("kind") == "ordeal" and (h.get("hp") or 0) > 0]
    fac = [h for h in live if otype(h) == "MachineDusk"]
    bots = [h for h in live if otype(h) in ("MachineDawn", "MachineNoon")]
    if fac:
        f = next((h for h in fac if h["id"] == focus), None) or min(fac, key=lambda h: (h.get("hp") or 0, h["id"]))
        near = [b for b in bots if b.get("passage") == f.get("passage")]
        if near:
            return min(near, key=lambda b: (otype(b) != "MachineNoon", b.get("hp") or 0, b["id"]))
        return f
    if bots:
        return min(bots, key=lambda b: (b.get("hp") or 0, b["id"]))
    return None


def circus_target(hostiles: list[dict], focus: int | None) -> dict | None:
    """猩红黄昏：两只里先打焦点（没死就不换），没有焦点时打 HP 低的。"""
    du = [h for h in dusk_units(hostiles) if otype(h) == "CircusDusk"]
    if not du:
        return None
    return next((h for h in du if h["id"] == focus), None) or min(du, key=lambda h: (h.get("hp") or 0, h["id"]))


def assign(target: dict, agents: list[dict], team: set, taken: set, busy: dict, mover: Mover | None = None,
           now: float = 0.0) -> list[int]:
    """给目标派黄昏队里还没在打的人（HP ≥75%、SP ≥50%、不在工作）。猩红黄昏在滚时不派（mover.stopped）。
    黑伤武器的人先，同走廊的人先，HP 高的先。"""
    if target is None:
        return []
    if otype(target) == "CircusDusk" and mover is not None and not mover.stopped(target, now):
        return []
    pool = [a for a in agents if a["id"] in team and a["id"] not in taken and a["id"] not in busy
            and not busy_state(a) and ready(a, engaged=False)]
    pool.sort(key=lambda a: (not black_weapon(a) if otype(target).startswith("Machine") else False,
                             a.get("passage") != target.get("passage"), -a.get("hp", 0), a["id"]))
    return [a["id"] for a in pool]


def main_rooms(passages: list[dict]) -> dict:
    """{部门: 主房间 passage id}（map.passages 里 type == SEFIRA 的）。"""
    return {p["sefira"]: p["id"] for p in passages if p.get("type") == "SEFIRA"}


def heal_due(s: dict, dusk_seen: bool) -> bool:
    """黄昏可能在下一次熔毁出现（等级 6/7、今天还没出过黄昏），且熔毁槽差 DUSK_MARGIN 格就满。"""
    lv = s.get("meltdownLevel") or 0
    g, mx = s.get("meltdownGauge"), s.get("meltdownMax")
    if dusk_seen or lv not in DUSK_LEVELS or g is None or not mx:
        return False
    return g >= mx - DUSK_MARGIN


def need_heal(agents: list[dict], team: set) -> list[dict]:
    """队里 HP 或 SP 低于 90% 的人。"""
    return [a for a in agents if a["id"] in team and not a.get("dead")
            and (a.get("hp", 0) < DUSK_HEAL_TO * (a.get("maxHp") or 1) or a.get("sp", 0) < DUSK_HEAL_TO * (a.get("maxSp") or 1))]


# ---- 琥珀黄昏 BugDusk：提法列特核心日不重开，"进收容室待命、原地工作"推熔毁（第 38 天按源码核实）----
# 源码（decompiled/Assembly-CSharp）：
# - 出生：BugDuskOrdeal.cs:23-65 每个开放部门 1 条，落在该部门一条 PassageType.HORIZONTAL、SpaceObjectType 不是 HUBSHORT/HUBLONG/NONE
#   的走廊（= 横向走廊）里。
# - 活动范围：BugDusk.cs:464-483 GetPassage 走到走廊尽头（attackNode）后瞬移到**任意开放部门**的另一条横向走廊（同样排除 hub），
#   BugDusk.cs:356-364 只在当前走廊里走向 attackNode。部门主房间（PassageType.SEFIRA）、DEPARTMENT、竖向电梯（VERTICAL）、
#   收容室（ISOLATEROOM）都不在候选里 -> 进不去。
# - 打谁：BugDusk.cs:244-275 GetTarget 只数**同一 passage**（currentPassage.GetEnteredTargets）里的单位，且只算正面
#   （:261-269 按朝向过滤）3.5 内；:485-493 正面 4 内红 50–70；:416-427 钻出地面时 4 内不分朝向红 30–40；
#   :277-285 正面有人且攻击冷却到了才停下来打（冷却 1.5–2 秒），打完继续走。收容室里在工作的人不在走廊 passage 里 -> 打不到。
# - 子代：BugDusk.cs:167-177 生琥珀黎明（BugDawn.cs:40-46 红 1–2，可忽略），黎明跟着母体瞬移（:314-317）。
# - 员工这边：AgentModel.cs:909-932 IDLE 且 counterAttackEnabled 的员工看到同一 passage 里有敌人就自动镇压（会正面迎上去）；
#   去工作的人（MANAGE）挨打不会还手：BugDusk 直接 TakeDamage，不走 UnderAttack（AgentModel.cs:1478 只由攻击命令调用）。
#   做完工作 AgentModel.cs:1374-1389 FinishManage 变 IDLE，ProcessAction（:1005-1024）每 3.5–4.5 秒走回 _currentWaitingPassage。
#   插件 agent.move（ManageCommands.cs:597-620）= SetWaitingPassage + StopAction + counterAttackEnabled=false：
#   等待房间设成收容室后，做完工作留在收容室里，下一次对**同一只**异想体工作不出这个 passage，完全不经过走廊。
# 结论：走廊躲不开（每次去别的收容室都要穿过横向走廊，虫子每走完一条就随机瞬移到全设施任意一条），但收容室安全，
#   所以核心日遇到琥珀黄昏：所有人进本部门收容室待命（穿一次走廊），之后只派"人已经在这只异想体的收容室里"的工作。
# 数值：BugDusk 移速 18（docs/wiki/ordeals.md 第 2 节，T4）；员工 GetMovementValue（AgentModel.cs:995-1003）= 4 (+0.5 研究) + 正义/25，
#   L5 约 8–9。伤害系数 UnitModel.GetDmgMultiplierByEgoLevel（插件 Ser.Combat 注释）：攻击方等级 − 防御方等级，琥珀黄昏是 WAW（BugDuskOrdeal.cs:12，BugOrdeal.cs:12-18 风险表）= 4。
AMBER_SPEED = 18.0
AGENT_SPEED = 8.5
AMBER_HIT = 60.0                       # 正面一击红 50–70 的均值
AMBER_FRONT = 0.5                      # 同一条走廊里撞上时在它正面的比例（它只打正面）
AMBER_HITS = {1: 0.6, 2: 0.4}          # 走过去的人一次遭遇挨几下（它比人快一倍，打完 1.5–2 秒后可能再追上一次）
AMBER_PUSH_MAX_DEATHS = 3.0            # 估计死亡超过这个数就照旧 day.restart
EGO_MULT = {-4: 0.4, -3: 0.6, -2: 0.7, -1: 0.8, 0: 1.0, 1: 1.0, 2: 1.2, 3: 1.5, 4: 2.0}


def amber_family(h: dict) -> bool:
    """琥珀黄昏和它生的琥珀黎明：推熔毁时不打、不因它们停派。"""
    return h.get("kind") == "ordeal" and otype(h) in ("BugDusk", "BugDawn")


def amber_units(hostiles: list[dict]) -> list[dict]:
    return [h for h in hostiles if h.get("kind") == "ordeal" and (h.get("hp") or 0) > 0 and otype(h) == "BugDusk"]


def share_prob(n_dusk: int, n_hall: int) -> float:
    """一个人走过一条横向走廊期间，至少有一条琥珀黄昏也在这条走廊里的概率。每条虫在 n_hall 条走廊间随机瞬移，
    在某条走廊的时间占比 1/n_hall；人走一条走廊的时间 = 虫走一条的 AMBER_SPEED/AGENT_SPEED 倍，重叠窗口约 (1 + 速度比) 个虫的停留期。"""
    import math
    if n_dusk <= 0 or n_hall <= 0:
        return 0.0
    return 1.0 - math.exp(-n_dusk / n_hall * (1.0 + AMBER_SPEED / AGENT_SPEED))


def hit_damage(a: dict) -> float:
    c = a.get("combat") or {}
    lv = int(c.get("defenseLevel") or 1)
    r = float((c.get("defense") or {}).get("R") or 1.0)
    return AMBER_HIT * max(0.0, r) * EGO_MULT.get(max(-4, min(4, 4 - lv)), 1.0)


def walk_death_prob(a: dict, n_dusk: int, n_hall: int) -> float:
    """穿过一条横向走廊死掉的概率（走过去的人挨打不还手：BugDusk 直接 TakeDamage，不触发 UnderAttack）。"""
    dmg = hit_damage(a)
    if dmg <= 0:
        return 0.0
    hp = float(a.get("hp") or 0)
    p_die = sum(p for k, p in AMBER_HITS.items() if k * dmg >= hp)
    return share_prob(n_dusk, n_hall) * AMBER_FRONT * p_die


def melt_crossings(level: int) -> int:
    """推到 L10 之前还会有的熔毁（L8 槽满出午夜代替熔毁，L9 不出熔毁）里，处理人要从别的房间穿走廊过去的次数（粗估每次熔毁 3 人）。"""
    return 3 * max(0, 8 - int(level or 0))


def crossers(agents: list[dict]) -> list[dict]:
    """进收容室要穿一次走廊的人：活着、没恐慌、现在不在收容室里（在走廊、主房间、电梯里的都算）。"""
    return [a for a in agents if not a.get("dead") and not a.get("panic") and "@creature" not in str(a.get("passage"))]


def amber_push_estimate(agents: list[dict], n_dusk: int, n_hall: int, level: int) -> float:
    """核心日琥珀黄昏推熔毁的期望死亡：每个不在收容室里的人进收容室穿一次走廊，加上之后熔毁处理人的穿行（按平均的人算）。"""
    live = [a for a in agents if not a.get("dead") and not a.get("panic")]
    if not live:
        return 0.0
    cs = crossers(agents)
    avg = sum(walk_death_prob(a, n_dusk, n_hall) for a in live) / len(live)
    return sum(walk_death_prob(a, n_dusk, n_hall) for a in cs) + melt_crossings(level) * avg


def amber_push_ok(est: float) -> bool:
    return est <= AMBER_PUSH_MAX_DEATHS


def park_moves(agents: list[dict], iso: dict, sef_of: dict, parked: dict, room_creature: dict, taken: set) -> list[tuple]:
    """推熔毁期间的待命位置：返回 [(agentId, 收容室 passage)]。
    - 已经在收容室里、还没设过等待房间的 IDLE 员工：原地设（agent.move 到当前收容室，做完工作就不再走回主房间）；
    - 不在收容室里的 IDLE 员工：去现在所在部门的收容室，先选还没人待命、知道里面是哪只异想体的。
    - 走廊里被虫子缠住、自动还手的人（SUPPRESS_CREATURE）也撤进去（第 14 周目第 32 天 2 人没有撤退命令，站着被咬死）。
    parked = {agentId: 收容室}（已设过的，不重发）；room_creature = {收容室: 异想体 id}（workday 学到的 cell_of 反查）。"""
    out = []
    used = set(parked.values()) | {a.get("passage") for a in agents if not a.get("dead") and "@creature" in str(a.get("passage"))}
    for a in sorted(agents, key=lambda a: a["id"]):
        stuck = str(a.get("state")) == "SUPPRESS_CREATURE" and "@creature" not in str(a.get("passage"))
        if a["id"] in taken or a.get("dead") or a.get("panic") or a.get("state") != "IDLE" and not stuck:
            continue
        p = a.get("passage")
        if "@creature" in str(p):
            if parked.get(a["id"]) != p:
                out.append((a["id"], p))
                used.add(p)
            continue
        if a["id"] in parked:
            if stuck:     # 路上又被虫子缠住：重发同一间
                out.append((a["id"], parked[a["id"]]))
            continue      # 已经在去待命收容室的路上
        sef = sef_of.get(p) or a.get("sefira")
        rooms = list(iso.get(sef) or []) or list(iso.get(a.get("sefira")) or [])
        if not rooms:
            continue
        rooms.sort(key=lambda r: (r in used, r not in room_creature, r))
        out.append((a["id"], rooms[0]))
        used.add(rooms[0])
    return out


def amber_line(est: float, n_dusk: int, n_hall: int, n_cross: int, ok: bool) -> str:
    return (f"琥珀黄昏 {n_dusk} 条（{n_hall} 条横向走廊，同走廊概率 {share_prob(n_dusk, n_hall):.2f}）：{n_cross} 人要进收容室，"
            f"估计死亡 {est:.1f}" + ("，≤ " if ok else "，> ") + f"{AMBER_PUSH_MAX_DEATHS:.0f} -> "
            + ("全员进收容室待命、只做所在收容室的异想体，推熔毁到 L10" if ok else "day.restart"))
