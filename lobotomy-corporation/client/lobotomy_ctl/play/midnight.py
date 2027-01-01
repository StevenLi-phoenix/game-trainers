"""午夜考验。两种模式，互不相干：
- 推熔毁模式（提法列特核心日：通关条件熔毁 10 级，等级 8 结束时必出午夜），本段文档 + 下面到 "704" 分隔线之前的函数，
  tests/test_play.py 覆盖；
- 704 模式（格布拉 704「我们的工作」：打赢一次午夜），文件末尾 Fight704 和它的纯函数，tests/test_midnight.py 覆盖。
docs/wiki/ordeals.md 第 5 节 + 反编译脚本（第 6 周目第 34 天核实；第 37 天查清"不打掉、推熔毁到 10"；第 7 周目写 704 模式）。

结论：三种颜色都不打，日常派工照常、推熔毁槽到 L10 直接过关（第 37 天前三次尝试的"琥珀/紫色重开、绿色全队打塔"作废）。
- 通关只看 `QliphothOverloadLevel >= 10`（TipherethBossBase.IsCleared），过关后 SefiraBossManager.OnFixedUpdate 5 秒后强制收工
  （GameManager.ClearAction，不看能源、不管考验单位还活着）。
- 熔毁槽在**开工**时涨（UseSkill.OnEnterRoom -> CreatureOverloadManager.AddOverloadGague），只数 NORMAL 异想体（工具不算），
  对熔毁中的异想体工作只取消熔毁、不涨槽。槽上限 = overflowValue[天-1] × 0.15（第 37 天 90 × 0.15 = 13）。
  L8 槽满 -> 出午夜（代替熔毁）、槽清零、升 L9；L9 槽满 -> 升 L10 -> 过关。L9 不出新熔毁，CheckOrdealActivate 只管 2–8 级。
  所以午夜出现后只差 meltdownMax（约 13）次**开工**，几十秒的事；日常派工一停槽就永远不满（旧代码"午夜在场停派"是错的）。
- 考验不挡工作（CommandWindow/AgentModel/UseSkill 都不看 OrdealManager）；打掉午夜只给能源，不碰计数器、熔毁。

各颜色的风险（暴露只在走路和空闲）：
- 琥珀 BugMidnight：两条虫只落部门主房间（BugMidnightOrdeal，优先有活人的，文职也算），落地只伤同一 passage 8.5 内（红 500）；
  每 25–30 秒钻地换房。生的琥珀黄昏只在横向走廊间瞬移、只打同一 passage 正面 3.5–4 内；收容室（ISOLATEROOM）、电梯都打不到。
  -> 有虫所在主房间的部门停派；空闲站在主房间的人挪进收容室。
- 紫色 OutterGodMidnight_R/W/B/P：红/白/黑龛每 25–30 秒往整个设施随机点打一次，**正在工作的员工免疫**
  （OutterGodMidnightAttack.CheckCollision：`currentSkill == null` 才算命中）；苍龛眼睛 5–7 苍伤；AttackNear 只在神龛掉血时触发。
  空闲的人会自动打同一 passage 的敌人（AgentModel），会把神龛打出 AttackNear -> 空闲站在神龛走廊的人挪走。
- 绿色 MachineMidnight：耶索德主房间的塔，激光 BoxCollider 碰到谁打谁（不看 passage、不看是否在工作，收容室、电梯里也打），
  每 0.2 秒黑 12–20。躲不掉，只能尽快推完：耶索德（塔所在部门，竖向激光常驻）停派，空闲在耶索德的人挪走。

数值（源码）：琥珀虫 7000×2 R1 W0.6 B0.4；绿色塔 22000 R0.5 W0.8 B1.2；紫色龛 6000×4、各吸收自己颜色。
伤亡估计：推到 L10 约 13 次开工：琥珀 0–3 人、紫色 0–2 人；打掉：琥珀/紫色打不动（白/黑武器），绿色要 22000 HP；
重开：L1–L8 重打一遍（第 37 天每次约 15 分钟，黄昏、出逃都要再过一遍）。-> 三种都推，不打。

第 38 天第 1 次实测（绿色）：午夜出现后照常派工，45 秒只开了 6 次工（派工分批、走路 10–20 秒），激光 50 秒杀 8 名 L5。
-> 齐射（burst，第 8 周目第 38 天前重写）：L8 日常派工只开到槽差 STAGE_HOLD 格（连同路上的，push_room），然后每只异想体派一个人
   先走进它的收容室站好（agent.move），站好的人数 ≥ L8 还差的 + L9 整槽 + 1 才同一批 agent.work：人在收容室里开工 0.1–0.8 秒就涨槽
   （trace 实测），第一个触发午夜，其余 1–2 秒内推满 L9 -> L10，5 秒后过关，三种颜色都来不及打人。工作结果在过关之后才结算，
   所以风险门槛放宽、no_work 的也可以用（排最后）。凑不够等 BURST_WAIT 秒后有多少放多少，站着的人做完原地再开。
   绿色午夜出现时 L9 还差 > GREEN_MAX_LEFT 次开工（齐射没成）且有重开额度 -> 重开。
"""
from __future__ import annotations

import math

from ..clock import time
from .. import knowledge as kb
from .. import realtime
from ..client import GameError
from . import dusk, hod10
from . import workvalue as wv

MIDNIGHT_LEVEL = 8
STAGE_HOLD = 1            # 提法列特日 L8：槽（连同路上的）差这么多格就停日常，开始进收容室预定位
BURST_MARGIN = 3          # 预定位比需要的多几份（有人走得慢、异想体中途熔毁/出逃）
BURST_SPARE_WAIT = 45     # 等这么久后不再要求富余的 1 份
BURST_WAIT = 150          # 凑不够时最多等几秒游戏时间
BURST_SETTLE = 8          # 齐射后这么多秒内不判绿色重开（槽正在涨）
GREEN_MAX_LEFT = 4        # 绿色午夜出现时 L9 还差这么多次开工以上（加上路上的）-> 有额度就重开
# 齐射的风险门槛（workvalue.acceptable 的 _risk）：工作结果在 L10 过关之后才结算，掉计数器放宽；死亡、恐慌只略放宽
BURST_RISK = {"death": 0.08, "panic": 0.10, "drop": {str(c): 0.6 for c in range(0, 10)}}


def otype(h: dict) -> str:
    return str(h.get("ordealType") or "")


def kind_of(t: str) -> str | None:
    if t == "MachineMidnight":
        return "Machine"
    if t == "BugMidnight":
        return "Bug"
    if t.startswith("OutterGodMidnight"):
        return "OutterGod"
    return None


def midnight_kind(hostiles: list[dict]) -> str | None:
    """活着的午夜单位的种类：Machine / Bug / OutterGod，没有返回 None。"""
    for h in hostiles:
        if h.get("kind") == "ordeal" and (h.get("hp") or 0) > 0:
            k = kind_of(otype(h))
            if k:
                return k
    return None


def units(hostiles: list[dict]) -> list[dict]:
    return [h for h in hostiles if h.get("kind") == "ordeal" and (h.get("hp") or 0) > 0 and kind_of(otype(h))]


def family(h: dict, kind: str | None) -> bool:
    """午夜单位和它生的东西（琥珀午夜：琥珀黄昏、琥珀黎明）：不打、不因它们重开。"""
    if h.get("kind") != "ordeal" or not kind:
        return False
    t = otype(h)
    return bool(kind_of(t)) or (kind == "Bug" and t in ("BugDusk", "BugDawn"))


def push_blocked(kind: str | None, hostiles: list[dict], sef_of: dict) -> set:
    """推熔毁时不派日常工作的部门：琥珀 = 虫现在所在主房间的部门；绿色 = 耶索德（塔和竖向激光）；紫色不停派（工作中免疫）。"""
    if kind == "Machine":
        return {"YESOD"}
    if kind == "Bug":
        return {sef_of.get(h.get("passage")) or h.get("sefira") for h in units(hostiles)} - {None}
    return set()


def exposed_idle(kind: str | None, agents: list[dict], hostiles: list[dict], main_rooms: set, sef_of: dict) -> list[int]:
    """推熔毁期间站着不动、会挨打的人（挪进收容室）：琥珀 = 站在部门主房间（虫只落主房间）；紫色 = 不在收容室的都算
    （苍龛的眼睛在开放部门的横向 passage 中心之间游走，每处停 5–10 秒、每秒苍 5–7，`OutterGodMidnight_P.GetPassages`；
    第 7 周目第 37 天提法列特核心：4 人在 group@50 主房间站了 20 秒被眼睛打死，1 人死在苍龛走廊）；绿色 = 站在耶索德。"""
    if not kind:
        return []
    shrine = {h.get("passage") for h in units(hostiles)}
    out = []
    for a in agents:
        if a.get("dead") or a.get("panic") or a.get("state") != "IDLE":
            continue
        p = a.get("passage")
        if (kind == "Bug" and p in main_rooms) or (kind == "OutterGod" and (p in shrine or "@creature" not in str(p))) \
                or (kind == "Machine" and sef_of.get(p) == "YESOD"):
            out.append(a["id"])
    return out


def heal_due(s: dict, midnight_seen: bool) -> bool:
    """午夜可能在下一次熔毁出现（等级 8、今天还没出过午夜），且熔毁槽差 dusk.DUSK_MARGIN 格就满。"""
    g, mx = s.get("meltdownGauge"), s.get("meltdownMax")
    if midnight_seen or (s.get("meltdownLevel") or 0) != MIDNIGHT_LEVEL or g is None or not mx:
        return False
    return g >= mx - dusk.DUSK_MARGIN


def tiphereth(s: dict) -> bool:
    return str(s.get("coreSuppression") or "").startswith("TIPERERTH")


def hokma(s: dict) -> bool:
    return str(s.get("coreSuppression") or "") == "CHOKHMAH"


def rush(s: dict) -> bool:
    """午夜不打、齐射推熔毁的核心日。提法列特：到 L10 过关。侯克玛：能源满 + **L10 那一槽也满**才过（ChokhmahBossBase.OnOverloadActivated
    的 currentLevel 是升级前的等级，>= 10 才置 _qliphothClear），午夜之后要 L9、L10 两整槽，齐射之外还要再开一两轮。"""
    return tiphereth(s) or hokma(s) or keter_push(s)


def keter_push(s: dict) -> bool:
    """科特尔第 48、49 天：L10 槽满且能源满过关。第 48 天 L7 槽留一格齐射，一次推完 L7、L8、L9，L10 靠原地再开（L7 满起 ×5 三种，L8 满来爪）。
    第 49 天 L4 槽差 3 格齐射，第一轮推满 L4–L6，原地再开推到 L10（L4 满出比纳，L8 满她停下）。"""
    return str(s.get("coreSuppression") or "") == "KETHER" and int(s.get("day") or 0) in (48, 49)


def keter49(s: dict) -> bool:
    return keter_push(s) and int(s.get("day") or 0) == 49


def burst_level(s: dict) -> int:
    return 4 if keter49(s) else MIDNIGHT_LEVEL - 1 if keter_push(s) else MIDNIGHT_LEVEL


HOLD49 = 3                  # = kether.HEAL_MARGIN：L4 回满之后直接站位，不再零散开最后几个


def gauges_left(s: dict) -> int:
    """burst_level 的下一槽推满之后，齐射里还要算上几份（第 49 天：第一轮推满 L4、L5、L6）。"""
    return int(s.get("meltdownMax") or 0) if hokma(s) or keter_push(s) else 0


AGAIN48 = 0.65            # 第 48 天齐射后 ×5
AGAIN_FRAC = 0.5          # 侯克玛：齐射后原地再开的人 HP、精神都要有这么多（结果会结算，连做两三轮）


def again_ok(s: dict, a: dict) -> bool:
    return not (hokma(s) or keter_push(s)) or all(float(a.get(k) or 0) >= (AGAIN48 if keter_push(s) and not keter49(s) else AGAIN_FRAC) * float(a.get(m) or 1) for k, m in (("hp", "maxHp"), ("sp", "maxSp")))


HOKMA_MAX_LOSS = 0.5      # 侯克玛核心日出了午夜之后：死到一半才重开（这天之后本周目没有别的核心要打）


def push_room(s: dict, inflight: int, midnight_seen: bool) -> int | None:
    """提法列特核心日 L8、还没出过午夜：日常派工还能开几份（槽连同路上的最多到 上限 − STAGE_HOLD）。别的时候 None（不限）。
    第 7 周目第 37 天第 3 次、第 8 周目第 37 天第 2 次：槽 8–10 时一批派出 6 份，路上的工作自己把槽顶满，齐射没准备就出了午夜。"""
    g, mx = s.get("meltdownGauge"), s.get("meltdownMax")
    if not rush(s) or midnight_seen or (s.get("meltdownLevel") or 0) != burst_level(s) or g is None or not mx:
        return None
    return max(0, mx - (HOLD49 if keter49(s) else STAGE_HOLD) - g - inflight)


def last_fill(s: dict, inflight: int, midnight_seen: bool, since_ordeal: float = 1e9) -> int | None:
    """704 日 L8：只开刚好满槽的几份工作。多派的会在午夜出来以后才进收容室开工，把 L9 的槽填满、打到一半再来一轮 L10 熔毁
    （第 41 天第 3 次：午夜后 50 秒槽 2 -> 13，10 只熔毁，兔子清场拖到 97 秒）。None = 不限。
    since_ordeal：最后一次看到考验单位是几秒前；< CLEAR_S 不开（第 42 天第 3 次：带着 4 只 CircusDawn 进午夜，沉默乐团被它们弄出逃）。"""
    g, mx = s.get("meltdownGauge"), s.get("meltdownMax")
    if midnight_seen or (s.get("meltdownLevel") or 0) != MIDNIGHT_LEVEL or g is None or not mx:
        return None
    if since_ordeal < CLEAR_S:
        return 0
    return max(0, mx - g - inflight)


def burst_need(s: dict, inflight: int, midnight_seen: bool) -> int | None:
    """齐射要同时开工的份数 = L8 还差的（扣掉路上的）+ L9 整槽（槽上限按天算，L9 和 L8 一样）。
    窗口 = push_room 用完（槽连同路上的只差 STAGE_HOLD 格）；不在窗口返回 None。"""
    if push_room(s, inflight, midnight_seen) != 0:
        return None
    return max(0, s["meltdownMax"] - s["meltdownGauge"] - inflight) + s["meltdownMax"] + gauges_left(s)


def burst_go48(n_ready: int, need: int, waited: float, staged: int) -> bool:
    """第 48 天没有时间限制，L7 又没有 ×5：等够人。站好的人都到了、怎么也凑不够时，STAGE48_SHORT 秒后差几份也放（做完原地再开）。"""
    return n_ready >= need + BURST_MARGIN or n_ready >= need and waited >= BURST_SPARE_WAIT or \
        waited >= STAGE48_SHORT and n_ready >= min(staged, need) - 1 and n_ready >= 0.7 * need or waited >= 2 * STAGE48_SHORT and n_ready > 0


STAGE48_SHORT = 150.0


def burst_go49(n_ready: int, need: int, waited: float, staged: int) -> bool:
    """第 49 天：每多一个人同时开工，比纳就少在场一点。够数以后等站位的人全到（最多再等 BURST_SPARE_WAIT 秒），凑不够同 burst_go48。"""
    return n_ready >= need and (n_ready >= staged or waited >= 2 * BURST_SPARE_WAIT) or waited >= STAGE48_SHORT and burst_go48(n_ready, need, waited, staged)


def burst_go(n_ready: int, need: int, waited: float) -> bool:
    """人已经站在收容室里的份数够了就放：先要多 1 份富余，等 BURST_SPARE_WAIT 秒后够数就放，BURST_WAIT 秒后有多少放多少。"""
    return n_ready > 0 and (n_ready >= need + 1 or (n_ready >= need and waited >= BURST_SPARE_WAIT) or waited >= BURST_WAIT)


def stage_keep(stage: dict, agents: list[dict], creatures: list[dict], taken: set, melt_ok: bool = False) -> dict:
    """melt_ok（第 49 天齐射后）：熔毁的也留着，站在里面的人直接去解。齐射的预定 {异想体 id: (员工 id, 工作)} 里还有效的：人活着、没恐慌、没被熔毁/唤醒占用、空闲或正在做它；异想体能工作、没熔毁、没出逃。"""
    ags, crs = {a["id"]: a for a in agents}, {x["id"]: x for x in creatures}
    out = {}
    for cid, (aid, w) in stage.items():
        a, x = ags.get(aid), crs.get(cid)
        if a is None or x is None or aid in taken or a.get("dead") or a.get("panic") or x.get("escaped") or x.get("overloaded") and not melt_ok:
            continue
        if x.get("qliphothMax") and (x.get("qliphoth") or 0) <= 0:
            continue
        if a.get("state") != "IDLE" and a.get("target") != cid:
            continue
        out[cid] = (aid, w)
    return out


def stage_ready(stage: dict, agents: list[dict], creatures: list[dict], cell_of: dict) -> list[tuple]:
    """人已经站在这只异想体的收容室里、空闲、异想体现在能开工的：[(员工, 异想体, 工作)]。在门里开工 0.1–0.8 秒就进门涨槽（trace 实测）。"""
    ags, crs = {a["id"]: a for a in agents}, {x["id"]: x for x in creatures}
    return [(aid, cid, w) for cid, (aid, w) in stage.items()
            if ags[aid].get("state") == "IDLE" and ags[aid].get("passage") == cell_of.get(cid) and crs[cid].get("workable")]


def green_restart(kind: str | None, s: dict, inflight: int, can_restart: bool) -> str | None:
    """绿色午夜在场、L9 还差 > GREEN_MAX_LEFT 次开工（扣掉路上的）且有重开额度：重开理由；否则 None。"""
    g, mx = s.get("meltdownGauge"), s.get("meltdownMax")
    if kind != "Machine" or not can_restart or (s.get("meltdownLevel") or 0) != MIDNIGHT_LEVEL + 1 or g is None or not mx:
        return None
    left = mx - g - inflight + gauges_left(s)
    if left <= GREEN_MAX_LEFT:
        return None
    return (f"绿色午夜：L9 还差 {left} 次开工，激光躲不掉（第 38 天第 1 次 50 秒死 8 名 L5）-> day.restart")


def push_line(kind: str, s: dict) -> str:
    name = {"Machine": "绿色", "Bug": "琥珀", "OutterGod": "紫色"}.get(kind, kind)
    return (f"{name}午夜：不打，日常派工照常推熔毁到 L10 过关（L{s.get('meltdownLevel')} 槽 "
            f"{s.get('meltdownGauge')}/{s.get('meltdownMax')}，按开工计数）")


# =====================================================================================================================
# 704 模式：格布拉 704「我们的工作」= 打赢一次午夜（第 7 周目写；decompiled/Assembly-CSharp 核实，行号是 ilspycmd 输出的）
#
# 判定：任务条件 ORDEAL_END + CREATURE_LEVEL 3（docs/wiki/missions.md 2.6；OrdealLevel.cs：MIDNIGHT = 3）。
#   Mission.cs:718-734 收到 NoticeName.OrdealEnd 时，param[1]（OrdealBase._canTakeRewards）为真、CheckOrdeal（1122-1155：
#   CREATURE_LEVEL 的 current = ordeal.level）通过才 +1。OrdealEnd 由 OrdealBase.OrdealEnd（OrdealBase.cs:62-66）发出，
#   _canTakeRewards 只有 ReverseClock.cs:216 会置假 -> 三种颜色都算，**必须把这个午夜的全部单位打死**：
#   - 绿色：塔被镇压时 MachineMidnight.OnAfterSuppressed 直接 OrdealEnd（MachineMidnight.cs:88-94）。
#   - 紫色：4 座神龛都死（OutterGodOrdeal.cs:33-50 CheckCloseCondition = 单位表空）。
#   - 琥珀：BugOrdeal.cs:86-103 单位表空；**虫生的琥珀黄昏、黄昏生的琥珀黎明都在表里**（BugOrdeal.MakeOrdealCreature 第 67 行
#     AddChildBug；BugDusk.CreateDaughter 也走它）。虫死时 BugMidnightManager.OnDie（BugMidnightOrdeal.cs:28-39）把它的子代 HP 置 0，
#     但循环遇到第一个已经死的子代就 break -> **虫活着时打死任何一个子代，排在它后面的子代虫死后不会跟着死，要一只只打掉**。
#   收工时还活着：OrdealManager.OnStageRelease -> ClearCreatures（OrdealManager.cs:105-121）只销毁、不发 OrdealEnd -> 不算。
# 颜色：OrdealGenInfo.cs:74-83 每次开工三选一（重开重新随机）。部署阶段看不到颜色（插件只给 ordealMax），出现了才知道。
# 时间：午夜代替 L8 槽满那次熔毁出现（CreatureOverloadManager.ActivateOverload 175-193），之后升 L9。
#   管理子弹只在升级时补满（同上 177 行 GlobalBulletManager.Reload）-> 打午夜全程只有 L8->L9 时补满的那一匣：上限 = 当天熔毁槽上限
#   （第 37 天 13、第 41 天 14）+ 赫塞德文职加成 0–3，第 37 天实测 16 发（旧笔记写 5 发是错的）。回复子弹 25（研究后 40）HP/SP（236-260），护盾 50 点 15 秒（262-290）。
#   午夜出现后停掉日常派工（不再涨槽：L9 槽满还会再升级、出熔毁），全员打或躲。
#
# 三种颜色（docs/wiki/ordeals.md 第 5 节有完整的源码笔记）：
# - 绿色 MachineMidnight（耶索德主房间中心，MachineMidnightOrdeal.cs:13-18）：22000 HP，R0.5 W0.8 B1.2 P1.0（codex 200004）。
#   激光是 BoxCollider 触发器（MachineMidnightLaser.cs:40-99、125-139），碰到谁打谁，每 0.2 秒 B 12–20（157-170、16 行）并减速 50%
#   （MidnightLaserDebuf.cs）；收容室、电梯、正在工作都不免。第 6 周目第 32 天：出现后 49 秒死 8 名 L5，每人死于一次扫过
#   （logs/play/run6-day32.log 675-710：0.2 秒一跳、10 跳左右 80–120 点）。打掉要 22000 HP，按队伍有效 DPS 约 100–150 秒
#   -> 估计死 15 人以上。**结论：重开；没有重开额度就强制收工（day.end force），704 留到下一天。**
# - 琥珀 BugMidnight：2 条各 7000 HP，R1.0 W0.6 B0.4 P0.8（codex 200016）。只落在部门主房间（提法列特是部门走廊）：
#   开局（BugMidnightOrdeal.MakeBug 64-117）和每次钻地（BugMidnight.OnDisappear 263-277 -> BugMidnightOrdeal.GetTargetNode 172-231）
#   都在"没有虫的开放部门"里挑，有活着的员工（文职也算）的优先 -> 实际上随机。落地 = 出现动画里对同一 passage 8.5 内的单位
#   红 500（BugMidnight.cs:40-46、318-371），主房间宽 12–22（mapgraph），8.5 半径几乎盖满 -> **不能在落地点等着打**。
#   落地后原地不动、不攻击（只有落地伤害），25–30 秒后钻地（20-22、171-174），钻地 3–5 秒（24-28、153-159）不能被打
#   （94-117：ReadyToTeleport 时 CanTakeDamage/IsAttackTargetable 都是假，插件 hostile.targetable 能看到）；
#   落地 15–20 秒后生 2 条琥珀黄昏（176-188、286-311，一条虫最多 7 条），黄昏从主房间中心往两头走，走到头瞬移去横向走廊。
#   钻地那一刻 hostile.passage 就变成落点（OnDisappear 里 SetCurrentNode），比落地伤害早 3–8 秒。
#   打法：追着打。全员平时待在收容室；虫在某个主房间露头（targetable 变真）后，走得到、到了还能打 MIN_CONTACT_S 秒的人去镇压；
#   落点所在 passage 里不在工作的人立刻撤；虫活着时不碰它的子代（break bug）；两条虫都死后剩下的子代按 HP 从低到高围殴。
# - 紫色 OutterGodMidnight_R/W/B/P：4 座各 6000 HP，落在 4 个不同开放部门的横向走廊中心（OutterGodMidnightOrdeal.cs:22-102），
#   不动。防御（codex 2000121–124）：红龛 R-1 W0.7 B1.2 P1；白龛 R1 W-1 B1 P1.2；黑龛 R1.2 W0.7 B-1 P1；苍龛 R0.7 W1 B0.7 P-1
#   （负数 = 吃这种伤害回血）。红/白/黑龛开局 10–15 秒后、之后每 25–30 秒往镜头范围内随机点开一个传送门
#   （OutterGodMidnight.cs:8-14、73-151），8–11 秒后才打（OutterGodMidnightAttack.cs:9-11、65-76），一次一人一下
#   （红 60–90、白 45–60、黑 45–55：OutterGodMidnight_R/W/B.cs），**正在工作的员工不挨打**（Attack.cs:106 currentSkill == null）。
#   HP 每掉到 70%/40%/10%（1 − 0.3k，一次伤害事件只触发一次：OutterGodMidnight.cs:193-206）往自己走廊两头各开一个朝里的传送门
#   （AttackNear 164-186），同样 8–11 秒后才打 -> 打这座的人撤出走廊 NEAR_HIDE_S 秒再回来。苍龛的 AttackNear 只是把眼睛叫回来
#   （OutterGodMidnight_P.cs:65-69），苍伤 5–7 一下，不用撤。
#   打法：每人按武器对每座的有效 DPS（含负数回血）分到最快打死的那座，一次集中一座，DPS 不够的分去第二座；不派会给它回血的人。
#
#   白、黑两座叫兔子打（_rabbits；先清空那两个部门），人打红、苍。
#
# 什么时候打、什么时候重开（judge，午夜第一次出现时判一次）：
#   - 绿色：重开（有额度），否则强制收工。
#   - 琥珀 / 紫色：按当时的击杀队（L4+、WAW 护甲以上）估计打完的秒数 est；est ≤ *_MAX_S 就打；否则有额度就重开，
#     没有额度时 est ≤ 2 × *_MAX_S 照样打，再慢就强制收工。
#   - 打的过程中：超过 max(2 × est, est + FIGHT_PAD_S) 还没打完 -> 重开 / 强制收工；死人过多由 workday.too_many_deaths 照旧判重开。
# 午夜前（L8 槽差 dusk.DUSK_MARGIN 格以内）：回过血的空闲员工离开部门主房间进收容室（琥珀开局落地 = 主房间红 500）。
# 子弹：沿用 Workday._bullets（恐慌先打精神弹；HP <35% 且剩 ≥3 发打回复弹），只有一匣；紫色掉档时另外给还在范围里的人打护盾（_shields）。
# =====================================================================================================================
MISSION_704 = 704
FIGHT_MIN_LEVEL = 4         # 击杀队：L4+、护甲 WAW 以上（dusk.dusk_team 是 L3+；午夜按 ALEPH 打）
FIGHT_MIN_ARMOR = 4
PURPLE_MIN_ARMOR = 3        # 紫色：HE 护甲也上（fighters）
HIT = {"R": 90.0, "W": 60.0, "B": 55.0}     # 触手一下的最大伤害；白扣精神，黑同时扣血和精神
PALE_HOLD = 8 * 6.0         # 苍眼叫回来后走不快（第 3 次 25 号 7 秒只走 3 格），按挨 8 下 × 苍 6 算
RED_HIT = 90.0              # 红龛触手一下的最大伤害（OutterGodMidnight_R.cs）
WAW, ALEPH = 4, 5
MIN_EFF = 2.0               # 对目标的有效 DPS 低于这个不派（白挨打）
MIN_GROUP = 3               # 紫色第二座：至少这么多人才分出去
TRAVEL_FALLBACK = 20.0      # 认不出位置时的路程（秒）
FIGHT_RECENT = 6.0          # 同一人同一目标多少秒内不重发镇压命令（workday.FIGHT_RECENT）
FIGHT_PAD_S = 180.0
# 紫色
SPREAD_S = 1.5              # 撤离分散：同一个主房间每多一个人按多走 1.5 秒算
NEAR_STEP = 0.3             # 1 − 0.3k：70% / 40% / 10%
NEAR_HIDE_S = 13.0          # 传送门 8–11 秒后才打 + 出手动画
NEAR_REACH = 22.0           # 掉档的触手打到走廊两端以外多远（地图单位）：第 8 周目第 37 天第 3 次，走廊右端外 21 还中两下
SIDE_GAP = 45.0             # 两座神龛的走廊离得比这近就不分两队（一座掉档，另一队在撤离路上）
SHRINE_ORDER = "RWPB"       # 集中打的顺序。第 3 次 555 秒里落在人身上的：白 88 人次 × 42 精神、红 9 人次 × 48 血、苍眼每秒约 9 血、
                            # 黑随机触手只有 3 人次 -> 白龛留着会把人一轮轮打到恐慌，黑龛最不急
# 用时 = 路程 + HP / (队伍 DPS × ENGAGED) + 剩下的掉档次数 × 每次停手的时间。第 3 次逐 8 秒的 HP 曲线：贴身时 R 每秒 60、P 每秒 100，
# 是当时在打的人算出来的 DPS 的 0.7 倍；每次掉档停手 R 约 30 秒，P 约 60 秒（眼睛叫回来一次 18 人掉到半血，要回血）。
# 按这个算 R 183 秒、P 296 秒，实测 204、262。
PURPLE_ENGAGED = 0.72
PURPLE_TRAVEL_S = 20.0      # 每座的路程
NEAR_GAP_S = {"P": 60.0}    # 其余 30
PURPLE_MAX_S = 1800.0       # 时间放宽，由 PURPLE_MAX_DEATHS 决定打不打
PURPLE_MAX_DEATHS = 5.0     # 估计死亡超过这个不打（覆盖：over["m704_max_deaths"]）
# 死亡按来源分开算（每座神龛活着的每一秒；plan.md 12.13）。第 3 次 558 秒死 15 人：
#   红随机触手 1（红龛活了 204 秒，9 号吃 78）、苍眼 2（苍龛活了 475 秒，539 下、共 4752 血）、黑随机触手 0（只中 3 人次）、
#   白触手 0（89 人次各扣 36–40 精神；30 号恐慌，把人拉回黑龛走廊，按 1 人算）-> 下面的每秒死亡；
#   掉档 12（红第 2 档 1、黑第 1 档 11）：已改（fit、范围内的人都撤、不去镇压恐慌的人、留在范围里的人打护盾），按每次 0.3 人算。[推断，没实战]
SOURCE_DEATHS_PER_S = {"R": 1 / 204, "W": 1 / 558, "B": 0.0005, "P": 2 / 475}
DODGE_DEATHS = 0.5          # 会躲触手以后红白黑的死亡打折 [推断]：第 41 天第 3 次残局 19 人、黑 + 苍活着打了 268 秒，0 死、2 人次挨打
NEAR_DEATHS = 0.3           # 每次掉档死几人（红白黑；苍的掉档算在苍眼里）
NEAR_SHIELD_S = 4.0         # 掉档后这么久还在范围里的人打对应颜色的护盾（50 点 15 秒；触手 8–11 秒后才打）
# 兔子（脑叶公司"兔子规约"，研究 rabbit_protocol 已有，从来没用过；plan.md 12.13）。一天一次、每个部门扣当前能源 25%（提法列特算两个）。
# 选 1–2 个部门时每个部门 4 队 16 只，每队红白黑苍各一只，150 HP、四抗 0.6、打所在部门所有敌人。对白龛约 100 DPS、黑龛 87（挥击间隔 1.3 秒是推断）。
# 人打黑龛、白龛最慢（第 37 天的装备只有 91–93 DPS），所以兔子打白、黑，人打红、苍。
# 叫来的瞬间，那个部门走廊和主房间里的所有人（和它的文职）恐慌 -> 先清场；兔子在的时候人不能进那个部门。
# 白、黑凑不满两个名额（在比纳、或和提法列特一起超了）时补苍：苍龛掉档只是把眼睛叫回来；不补红（掉档红 60–90 × 0.6 × 2，兔子 150 HP 两次就没了）。
RABBIT_TARGETS = "WBP"
RABBIT_NO = {"BINAH", "DAAT"}       # 部门等级 <4 叫不了（第 41 天比纳刚开）
RABBIT_DPS = {"W": 41.0, "B": 43.0, "R": 41.0, "P": 30.0}     # 第 41 天实测 W 41、B 43（兔子死着打，越打越慢；B 那队 95 秒打掉 3800 就全灭）；红、苍按比例推断
RABBIT_POWER = 4500.0       # 一队死光前大约能打掉多少（实测 3800 和 5900）；剩下的人补
RABBIT_EVAC_MAX_S = 120.0   # 清场最多等这么久（正在做的工作要等做完）；到时还剩 1 个人以内照叫，再多就不叫、重新估计
# 兔子封门（RabbitSquadData.teleports）：部门边上的节点只把往外走的人传回里面，从外面走进去没人拦 -> 进去就出不来、被兔子打。
# 耶索德、提法列特、格布拉、赫塞德都是必经之路（mapgraph），所以不只是"不派到那个部门"，路过也不行（Fight704.blocked / guard）。
RABBIT_CROSS_S = 25.0       # 清场开始后这么多秒内还许穿过去（去另一侧打红龛）；之后下的命令不许穿
# 兔子行动的走廊：MapGraph.rabbitTeamGroupTable（第 41 天部署时从游戏里读的）。不在里面的是电梯间、短走廊，兔子不去，可以走。
RABBIT_AREA = frozenset(f"group@{i}" for i in (*range(1, 8), *range(9, 13), *range(16, 22), *range(24, 30), *range(32, 36), 40, 41, *range(47, 59),
                                               60, 61, *range(62, 66), 67, 68, 69, 70, 72, 73, 74, 76))
DETOUR_S = 2.0              # 穿过兔子部门的路要比绕开的长出这么多，才当成不会穿过（游戏自己寻路，走最短的）
CUT_GROUP = 5               # 被隔在焦点另一侧的人，凑够这么多才去打那一侧的神龛
# 躲触手（第 8 周目第 41 天第 3 次：10 秒里一条红、一条黑各扫过一个挤着 4 个人的主房间，一次死 8 人，都是满血）。
# 传送门在画面上、开门 8–11 秒后才打（OutterGodMidnightAttack.cs），位置和方向用 reflect.get 读场景根物体（只读，同看画面）。
# 触手 = 从门口沿它的朝向伸出去的一条带子，不分走廊墙壁，一条会打中两下。实测 22 个门：打中的人沿朝向 2–55、横向偏 0–7.7，开门后 8–14 秒。
PORTAL_LEN, PORTAL_HALF = 60.0, 9.5
PORTAL_BACK = 4.0           # 门后面这么远以内也算
PORTAL_HIT_S = 8.0          # 最早多久打
PORTAL_END_S = 14.0         # 多久后打完
PORTAL_POLL_S = 2.0         # 门的数量没变时隔多久重读一次
SCENE_ROOTS = "UnityEngine.SceneManagement.SceneManager.GetActiveScene.GetRootGameObjects"
RABBIT_EVAC_S = 45.0        # 估计用
RABBIT_UI_S = 0.3           # 每步点击之间等几秒（墙钟）
RABBIT_STALL_S = 40.0       # 神龛这么久没掉血：兔子没了，人接手
RABBIT_MAX_S = 240.0
RABBIT_LEAVE_S = 25.0       # 打完多久撤走（第 8 周目第 39 天实测：最后一个目标死后 23 秒）。走没走看 rabbit_squads，读不到才用这几个秒数
RABBIT_SLOT = {"MALKUT": "SefiraSlot", "YESOD": "SefiraSlot (1)", "NETZACH": "SefiraSlot (2)", "HOD": "SefiraSlot (3)",
               "TIPERERTH1": "SefiraSlot (4)", "CHESED": "SefiraSlot (5)", "GEBURAH": "SefiraSlot (6)", "CHOKHMAH": "SefiraSlot (7)"}
# 兔子实测（RabbitTest）：第 41 天紫色午夜要靠兔子，先在普通日验证点击流程。熔毁 L2–L3 叫：能源少、扣得少，当天还能重开。
# 源码（RabbitTeam.GetRabbitsTarget、CreatureBase.IsAttackTargetable）：收容中的异想体不是目标，不掉计数器；文职会恐慌并被打死。
RABBIT_TEST = {8: (39, 40)}             # 周目 -> 哪几天测；测成一次就不再测
RABBIT_TEST_DEPTS = ("HOD", "NETZACH")  # 没有 WAW+、部门等级 5
RABBIT_TEST_LEVELS = (2, 3)
RABBIT_TEST_GAUGE = 6                   # 槽至少还差这么多才开始清场（清场停日常；离下一次熔毁/考验有余量）
# 琥珀
LAND_SETTLE_S = 3.5         # 露头（targetable）后落地伤害还没打完的窗口（出现动画 ≤3 秒，BugMidnight.cs:36-38、240-245）
SURFACE_S = 28.0            # 露头后能打多久（出现 3 + 停留 25–30，取偏保守）
MIN_CONTACT_S = 6.0         # 到了至少还能打这么久才去
# 第 42 天第 3 次实测：196 秒只打掉 1463 HP（7.5/秒；队伍按面板算 110 DPS），死 11 人。按这个算 14000 HP 要 1800 秒以上，decide 一律重开；
# 以后在别的地方证明打得更快（改好走廊后的蹲守还没实战过），改这两个数就会自动打。
AMBER_UPTIME = 0.068        # 实测输出 ÷ 面板 DPS
# 蹲守（第 8 周目第 41 天第 1 次改的打法）：追着打时一条虫露头 28 秒，人散在全设施，4 个人打了 14 秒只掉 77 HP，还正好撞上生黄昏。
# - 落点优先挑"有活人的部门"（BugMidnightOrdeal.cs:172-231）：提法列特两个部门落在 departPassageList[1] = group@48 / group@52（DEPARTMENT），
#   别的部门落主房间。两条走廊都放诱饵，虫就一直轮流来。
# - group@51（提法列特 2 的主房间）夹在 48 和 52 之间，虫不落这里、黄昏也不瞬移来（只去 HORIZONTAL）：全队在这里等、回血。
# - 落地伤害半径 8.5 除以 4/3（MovableObjectNode.GetDistanceDouble）= 6.4 个地图单位，48/52 宽 44：两头是安全的。
# - 每条虫一生只生 3 批、6 只黄昏（CheckSpawnCondition <= 5，列表只增不减），都在露头 15–20 秒后那一批；生之前撤到 51，生满就不用撤了。
AMBER_HOME = "group@51"
AMBER_SITES = ("group@48", "group@52")
AMBER_SIDE = {"group@48": ("group@51", "group@47"), "group@52": ("group@53", "group@51")}     # 左头、右头出去是哪
AMBER_KIDS = 6
AMBER_LEAVE_S = 14.0        # 还会生黄昏的虫：露头这么久就撤
ORCHESTRA = 100019          # 沉默乐团：不移动、只伤附近的人，演完自己回去；琥珀午夜穿走廊去打它要死人（第 42 天第 3 次 11 人）
ERRAND_HP = 250             # 琥珀午夜里顺手打的杂兵（CircusDawn 80 HP：每 35 秒左右让一只异想体计数器 −1）
ERRAND_S = 40.0             # 路上最多走几秒、路上不许有黄昏
CLEAR_S = 12.0              # 打死考验单位后等这么久再开满槽的工作：小丑正午死后几秒才生 CircusDawn
AMBER_BAITS = 1             # 每条落点走廊几个诱饵
AMBER_MAX_S = 600.0
DUSK_HIT = 70.0             # 琥珀黄昏正面一下的最大红伤（BugDusk.attackDmg 50–70，攻击等级 WAW）
AMBER_MAX_DEATHS = 5.0
AMBER_DEATHS_PER_S = 11 / 196    # 同上实测（11 人都死在去打沉默乐团、打醒恐慌员工的路上或它身边，没有人死在蹲守的走廊里）
# 绿色
GREEN_DEATHS_PER_S = 8 / 49     # 第 6 周目第 32 天实测
TOWER_DEFENSE = {"R": 0.5, "W": 0.8, "B": 1.2, "P": 1.0}
TOWER_HP = 22000.0
NAMES = {"Machine": "绿色", "Bug": "琥珀", "OutterGod": "紫色"}


def fight_day(mission: int | None, mission_open: bool) -> bool:
    """今天是 704 模式：计划任务是 704 且今天推进得了（schedule.mission_open：已领、没完成）。"""
    return bool(mission_open) and mission == MISSION_704


def weapon_delay(a: dict) -> float:
    """员工武器的实际挥击间隔（秒/次）：hod10.swing_s（实测值，没有实测按表值 × 0.7），按 state 的 weapon 名字对。"""
    return hod10.swing_s(hod10.weapon_info(a.get("weapon")))


def weapon_parts(a: dict) -> list[tuple[str, float]]:
    """一次挥击打出的 [(伤害类型, 期望伤害)]（hod10.swing：列出几条伤害不等于一下全打出，第 8 周目第 37 天按旧算法 CENSORED 武器高估近 4 倍）。"""
    return hod10.swing(hod10.weapon_info(a.get("weapon")), hod10.worn_damage(a))


def eff_dps(a: dict, defense: dict, level: int = ALEPH) -> float:
    """对防御为 defense（{"R": 倍率, ...}，负数 = 回血）、等级 level 的目标的每秒有效伤害：
    Σ 平均伤害 × 防御倍率 × 等级差倍率（workvalue.ego_mult，WAW 打 ALEPH 0.8）/ 攻击间隔。可以是负数（给目标回血）。"""
    parts = weapon_parts(a)
    if not parts:
        return 0.0
    lv = int((a.get("combat") or {}).get("attackLevel") or 1)
    tot = sum(v * float(defense.get(t, 1.0)) for t, v in parts)
    return tot * wv.ego_mult(lv, level) / weapon_delay(a)


def fighters(agents: list[dict], armor: dict, kind: str | None = None, red_alive: bool = False) -> list[dict]:
    """击杀队候选：活着、没恐慌、L4+、护甲 WAW 以上、手上有武器。
    琥珀 HE 护甲也上：落地红 500 谁都扛不住、靠躲，别的伤害只有黄昏一下红 50–70；虫在地上不动也不打人。
    紫色 HE 护甲也上：触手的伤害不带攻击者（OutterGodMidnight.GiveDamage -> TakeDamage(null, dmg)），不乘等级差，红 60–90 × 护甲 R、
    每个传送门每人只中一下，满血的人扛得住；第 8 周目第 37 天 8 件 WAW 对黑龛每秒只有 6，26 件 HE+ 是 67。
    red_alive（红龛还在）：一下最多红 90 × R 就打死的人（R ≥1.1 左右）先不上。"""
    need = PURPLE_MIN_ARMOR if kind in ("OutterGod", "Bug") else FIGHT_MIN_ARMOR
    out = []
    for a in agents:
        if a.get("dead") or a.get("panic") or (a.get("level") or 1) < FIGHT_MIN_LEVEL or armor.get(a["id"], 0) < need or not weapon_parts(a):
            continue
        r = float(((a.get("combat") or {}).get("defense") or {}).get("R", 0.0))
        if kind == "OutterGod" and red_alive and RED_HIT * r >= (a.get("maxHp") or 1):
            continue
        dl = int((a.get("combat") or {}).get("defenseLevel") or armor.get(a["id"], 0) or 1)
        if kind == "Bug" and DUSK_HIT * r * wv.ego_mult(WAW, dl) >= (a.get("maxHp") or 1):
            continue        # 满血也扛不住黄昏一下
        out.append(a)
    return out


def fit(a: dict, target: str | None, live: set) -> bool:
    """现在的 HP/SP 够不够去打（留在）target 这座：掉档时走廊两头各一下，黑（血和精神）、白（精神）按两下都中还活着算；
    红两下没人扛得住，只按一下。白龛还活着时另外留一下随机白触手的精神（第 8 周目第 37 天：精神 26–60 的人恐慌、被拉回走廊，死 11 人）。"""
    d = (a.get("combat") or {}).get("defense") or {}
    mul = lambda t: max(0.0, float(d.get(t, 1.0)))
    hp, sp = float(a.get("hp") or 0), float(a.get("sp") or 0)
    need_sp = HIT["W"] * mul("W") if "W" in live else 0.0
    need_hp = 0.0
    if target == "B":
        need_hp, need_sp = 2 * HIT["B"] * mul("B"), max(need_sp, 2 * HIT["B"] * mul("B"))
    elif target == "W":
        need_sp = 2 * HIT["W"] * mul("W")
    elif target == "P":
        need_hp = PALE_HOLD * mul("P")
    elif target == "R":
        need_hp = HIT["R"] * mul("R")
    return hp > need_hp and sp > need_sp


def _nodes(passage) -> list:
    g = realtime.map_graph()
    return [g[0][i] for i in (g[2].get(str(passage)) or []) if i in g[0]] if g else []


def gap(p, q) -> float:
    """两条走廊最近的节点距离；认不出按 0（当成很近）。"""
    a, b = _nodes(p), _nodes(q)
    return min((((x - u) ** 2 + (y - v) ** 2) ** 0.5 for x, y in a for u, v in b), default=0.0)


def in_reach(a: dict, passage) -> bool:
    """这个人在 passage 那座神龛掉档触手的范围里（走廊本身 + 两端外 NEAR_REACH）。收容室里的不算；在门/电梯里、位置认不出的按 x 判。"""
    p = a.get("passage")
    if p == passage:
        return True
    if "@creature" in str(p):
        return False
    pts = _nodes(passage)
    x = a.get("x")
    if not pts:
        return False
    if not p:
        return x is not None and min(abs(float(x) - u) for u, _ in pts) <= NEAR_REACH
    own = _nodes(p)
    if not own:
        return False
    y = own[0][1]
    xs = [float(x)] if x is not None else [u for u, _ in own]
    return min(((u - v) ** 2 + (y - w) ** 2) ** 0.5 for u in xs for v, w in pts) <= NEAR_REACH


def safe_rooms(main_rooms: dict, danger: set) -> dict:
    """中心离每座正在掉档的神龛走廊 > NEAR_REACH 的部门主房间。"""
    out = {}
    for sef, r in main_rooms.items():
        n = _nodes(r)
        mid = [n[len(n) // 2]] if n else []
        if r in danger or any(((x - u) ** 2 + (y - v) ** 2) ** 0.5 <= NEAR_REACH for x, y in mid for d in danger for u, v in _nodes(d)):
            continue
        out[sef] = r
    return out or {k: r for k, r in main_rooms.items() if r not in danger}


def rest_room(a: dict, main_rooms: dict, danger: set, sef_of: dict | None = None, last: str | None = None,
              load: dict | None = None) -> str | None:
    """紫色午夜不打的人去哪：最近的部门主房间（SEFIRA）。眼睛只去横向走廊中心（OutterGodMidnight_P.GetPassages 只收 HORIZONTAL），
    主房间碰不到；触手随机点在哪都一样；收容室不回血，受伤的人进去就再也上不来（第 8 周目第 33 天）。
    last（上次派去的主房间）还安全就不换：每轮重算最近的，走在两个部门中间的人会来回折返（第 8 周目第 37 天 31 号在 group@1 / group@55 间折返）。"""
    rooms = list(safe_rooms(main_rooms, danger).values())
    load = load or {}       # 已经派去各主房间的人数：每人加 SPREAD_S 秒，撤离分散开
    if a.get("passage") in rooms:
        return a["passage"]
    if last in rooms:
        return last
    return min(rooms, key=lambda r: (to_passage_s(a, r, sef_of) + SPREAD_S * load.get(r, 0), r), default=None)


def team_dps(fs: list[dict], defense: dict) -> tuple[float, int]:
    """(有效 DPS 合计, 人数)：只算对它 ≥ MIN_EFF 的人。"""
    vals = [v for v in (eff_dps(a, defense) for a in fs) if v >= MIN_EFF]
    return sum(vals), len(vals)


def shrine_type(h: dict) -> str | None:
    t = otype(h)
    return t[-1] if t.startswith("OutterGodMidnight_") else None


def shrines(hostiles: list[dict]) -> list[dict]:
    return [h for h in units(hostiles) if shrine_type(h)]


def bugs(hostiles: list[dict]) -> list[dict]:
    return [h for h in units(hostiles) if otype(h) == "BugMidnight"]


def leftovers(hostiles: list[dict]) -> list[dict]:
    """琥珀午夜的子代（琥珀黄昏、琥珀黎明）：活着的都要打死 704 才算。"""
    return [h for h in hostiles if h.get("kind") == "ordeal" and (h.get("hp") or 0) > 0 and otype(h) in ("BugDusk", "BugDawn")]


def _defense(h: dict, fallback: dict | None = None) -> dict:
    d = h.get("defense") or {}
    if d:
        return {k: float(v) for k, v in d.items()}
    m = (kb.codex().get(h.get("metaId")) or {}).get("defense") if h.get("metaId") is not None else None
    return dict(m or fallback or {"R": 1, "W": 1, "B": 1, "P": 1})


def shrine_rank(h: dict) -> int:
    t = shrine_type(h)
    return SHRINE_ORDER.index(t) if t in tuple(SHRINE_ORDER) else len(SHRINE_ORDER)


def near_left(h: dict) -> int:
    """这座神龛打死前还会掉几档（70/40/10%）。"""
    r = float(h.get("hp") or 0) / float(h.get("maxHp") or 6000)
    return sum(1 for k in (1, 2, 3) if r > 1.0 - NEAR_STEP * k + 1e-9)


def rabbit_depts(shr: list[dict]) -> tuple[str, ...]:
    """兔子去哪（最多两个名额）：白、黑两座所在的部门；提法列特两个一起算一个去处、占两个名额，和另一座凑不下时先白后黑。"""
    out: list[str] = []
    for t in RABBIT_TARGETS:
        for h in shr:
            s = str(h.get("sefira"))
            s = "TIPERERTH1" if s.startswith("TIPERERTH") else s
            if shrine_type(h) != t or s not in RABBIT_SLOT or s in RABBIT_NO or s in out or h.get("passage") not in RABBIT_AREA:
                continue
            if sum(2 if x == "TIPERERTH1" else 1 for x in out + [s]) <= 2:
                out.append(s)
    return tuple(out)


def best_rabbits(shr: list[dict], fs: list[dict]) -> tuple[str, ...]:
    """估计死得最少的去处：rabbit_depts 按白、黑、苍挑的，和其余能去的一两个部门比（黑、苍都在提法列特时，去提法列特一次打两座）；
    要少死 0.7 人以上才换：兔子打苍没实测，人打黑龛掉档最险（第 37 天一下死 11 人）。"""
    first = rabbit_depts(shr)
    each = {d for h in shr for d in rabbit_depts([h])}
    cost = lambda ds: sum(2 if d == "TIPERERTH1" else 1 for d in ds)
    sets = [first] + [(a,) for a in sorted(each)] + [(a, b) for a in sorted(each) for b in sorted(each) if a < b and cost((a, b)) <= 2]
    return min((x for x in sets if x), key=lambda x: estimate("OutterGod", shr, fs, x)["deaths"] + (0 if x == first else 0.7), default=())


def rabbit_squads(c) -> set | None:
    """还有兔子小队的部门（走了、全死了都会清掉）；读不到返回 None。"""
    try:
        d = c.call("reflect.get", path="RabbitManager.instance._rabbitSquads", depth=0)
    except Exception:       # 只读观测
        return None
    return set(d) if isinstance(d, dict) else None


def cut_off(passage, x, dest, shut: set, sef_of: dict) -> bool:
    """从 passage 走到 dest 会穿过 shut 里的 passage（绕得开但绕路更远也算：游戏走最短路），或 dest 就在里面。位置认不出按走得到。"""
    if dest is None or dest == passage:
        return False
    if dest in shut:
        return True
    g = realtime.map_graph()
    loc = realtime.locate(passage, x) if g else None
    d = str(dest)
    ids = [d[: -len("@creature")]] if d.endswith("@creature") else (g[2].get(d) if g else None)
    if loc is None or not ids:
        return False
    key = (loc[0], d, frozenset(shut))
    if key not in _CUT:
        _CUT[key] = _crosses(loc[0], ids, shut, sef_of, g)
    return _CUT[key]


_CUT: dict = {}


def _crosses(src: str, ids: list, shut: set, sef_of: dict, g) -> bool:
    opened = frozenset(k for k in sef_of if str(k).startswith("group@") and k not in shut)
    if not opened or g[3].get(src) not in opened:      # 人在要关的部门里：往外走不算穿过
        return False
    dist = realtime._dist_from(src, opened)
    end = min((i for i in ids if i in dist), key=lambda i: dist[i], default=None)
    if end is None:
        return True
    every = frozenset(k for k in sef_of if str(k).startswith("group@"))
    there, back = realtime._dist_from(src, every), realtime._dist_from(end, every)
    through = min((there[n] + back[n] for p in shut for n in g[2].get(p) or [] if n in there and n in back), default=1e9)
    return through < dist[end] + DETOUR_S


def in_depts(sef, depts) -> bool:
    s = str(sef)
    return ("TIPERERTH1" if s.startswith("TIPERERTH") else s) in depts


def estimate(kind: str, units_: list[dict], fs: list[dict], rabbits: tuple = ()) -> dict:
    """打完要几秒、估计死几人：{"secs", "deaths", "ok"（打得动）, "detail"}。rabbits：兔子去的部门，那里的神龛和人同时打。"""
    if kind == "Machine":
        hp = sum(float(h.get("hp") or 0) for h in units_) or TOWER_HP
        dps, n = team_dps(fs, _defense(units_[0], TOWER_DEFENSE) if units_ else TOWER_DEFENSE)
        secs = hp / dps if dps > 0 else 1e9
        return {"secs": secs, "deaths": secs * GREEN_DEATHS_PER_S, "ok": False,
                "detail": f"塔 {hp:.0f} HP，{n} 人 DPS {dps:.0f}，激光扫到就死（第 6 周目 49 秒死 8 人）"}
    if kind == "Bug":
        hp = sum(float(h.get("hp") or 0) for h in units_)
        dps, n = team_dps(fs, _defense(units_[0]) if units_ else {"R": 1, "W": 0.6, "B": 0.4, "P": 0.8})
        secs = hp / dps / AMBER_UPTIME if dps > 0 else 1e9
        return {"secs": secs, "deaths": secs * AMBER_DEATHS_PER_S, "ok": n >= MIN_GROUP,
                "detail": f"虫 {len(units_)} 条共 {hp:.0f} HP，{n} 人 DPS {dps:.0f}，提法列特蹲守按 {AMBER_UPTIME:.0%} 时间在打"}
    secs, deaths, parts, ok = 0.0, 0.0, [], True
    live = {shrine_type(h) for h in units_}
    rab = 0.0
    for h in units_:
        t = shrine_type(h)
        if in_depts(h.get("sefira"), rabbits) and t in RABBIT_TARGETS:
            hp = min(float(h.get("hp") or 0), RABBIT_POWER)
            x = RABBIT_EVAC_S + hp / RABBIT_DPS[t]
            rab = max(rab, x + RABBIT_LEAVE_S)
            deaths += x * SOURCE_DEATHS_PER_S.get(t, 0)
            parts.append(f"{t} {hp:.0f}/兔子/{x:.0f}秒")
            live.discard(t)
    for h in sorted(units_, key=shrine_rank):
        t = shrine_type(h)
        if in_depts(h.get("sefira"), rabbits) and t in RABBIT_TARGETS:
            if float(h.get("hp") or 0) <= RABBIT_POWER:
                continue
            h = dict(h, hp=float(h["hp"]) - RABBIT_POWER)       # 兔子死光后剩下的由人补
        full = [a for a in fs if fit(dict(a, hp=a.get("maxHp") or 0, sp=a.get("maxSp") or 0), t, live)]   # 回满了也扛不住的人不算
        live.discard(t)
        dps, n = team_dps(full, _defense(h))
        if n < MIN_GROUP or dps <= 0:
            ok = False
        hp = float(h.get("hp") or 0)
        k = near_left(h)
        one = PURPLE_TRAVEL_S + (hp / dps / PURPLE_ENGAGED if dps > 0 else 1e9) + k * NEAR_GAP_S.get(t, 30.0)
        secs += one
        d = secs * SOURCE_DEATHS_PER_S.get(t, 0) * (DODGE_DEATHS if t != "P" else 1) + (k * NEAR_DEATHS * DODGE_DEATHS if t != "P" else 0)     # 这座从头活到被打死的那一刻
        deaths += d
        parts.append(f"{t} {hp:.0f}/{n}人/{dps:.0f}/{one:.0f}秒/死{d:.1f}")
    return {"secs": max(secs, rab), "deaths": deaths, "ok": ok,
            "detail": "神龛 " + "、".join(parts) + "（HP/能打的人/DPS/用时/死亡）"}


def decide(kind: str, est: dict, can_restart: bool, max_deaths: float | None = None) -> str:
    """午夜第一次出现时：fight / restart / end（强制收工，704 留到下一天）。没有重开额度时 end：死的人救不回来
    （第 8 周目第 37 天第 3 次：紫色估计死 2 人，实际死 12 人）。"""
    no = "restart" if can_restart else "end"
    if kind == "Machine" or not can_restart:
        return no
    cap = AMBER_MAX_S if kind == "Bug" else PURPLE_MAX_S
    lim = max_deaths if max_deaths is not None else PURPLE_MAX_DEATHS if kind == "OutterGod" else AMBER_MAX_DEATHS
    if est["ok"] and est["secs"] <= cap and est["deaths"] <= lim:
        return "fight"
    return no


HOLD_REASON = "704 重开额度用完，午夜估计不可靠，推迟到下一天"


def hold_day(m704, can_restart: bool) -> bool:
    """704 日没有重开额度、午夜还没出现：今天不打 704，能源达标就强制收工，不推 L8。"""
    return m704 is not None and not can_restart and m704.kind is None and not m704.done


def fight_timeout(est_secs: float) -> float:
    return max(2 * est_secs, est_secs + FIGHT_PAD_S)


class NearTracker:
    """紫色神龛的 AttackNear：HP 比例低于 1 − 0.3(k+1) 且这一轮掉了血 -> k += 1，开一个撤离窗口（游戏一次伤害事件只升一档，
    我们一轮最多也只记一档；撤走期间没人打它就不会再触发，回来再打一下才触发下一档）。"""

    def __init__(self):
        self.k: dict = {}
        self.hp: dict = {}
        self.until: dict = {}

    def update(self, shr: list[dict], now: float) -> list[dict]:
        out = []
        for h in shr:
            i, hp, mx = h["id"], float(h.get("hp") or 0), float(h.get("maxHp") or 6000)
            prev = self.hp.get(i)
            self.hp[i] = hp
            if prev is None:            # 中途接手（play day 重新启动）：已经过去的档不再撤
                while 1.0 - NEAR_STEP * (self.k.get(i, 0) + 1) > hp / mx and self.k.get(i, 0) < 3:
                    self.k[i] = self.k.get(i, 0) + 1
            k = self.k.get(i, 0)
            if prev is not None and hp < prev and hp > 0 and 1.0 - NEAR_STEP * (k + 1) > hp / mx:
                self.k[i] = k + 1
                # 苍龛也撤：AttackNear 把眼睛叫回来（几乎瞬间到），停 5–10 秒，苍 5–7 × 护甲 P 1.5 每秒一下（第 7 周目第 37 天实测每秒 8–10）
                self.until[i] = now + NEAR_HIDE_S
                out.append(h)
        return out

    def cooling(self, now: float) -> set:
        return {i for i, t in self.until.items() if t > now}


def purple_assign(shr: list[dict], fs: list[dict], focus: int | None, cooling: set, cut=None) -> tuple[dict, int | None]:
    """({agentId: 神龛 id}, 焦点)。焦点 = 保持原焦点；没有时按 SHRINE_ORDER。HP/SP 扛不住那座掉档的人不派（fit）；离焦点走廊近的神龛不分队。
    对焦点有效 DPS ≥ MIN_EFF 的人去焦点；其余人去自己最有效的另一座（那座要凑够 MIN_GROUP 人），否则不派。
    撤离窗口里的神龛不派人。cut(员工, 神龛)：被兔子的部门隔开、走不过去；这些人凑够 CUT_GROUP 才去打自己这一侧的。"""
    live = {h["id"]: h for h in shr}
    if not live:
        return {}, None
    eff = {(a["id"], h["id"]): -1.0 if cut and cut(a, h) else eff_dps(a, _defense(h)) for a in fs for h in shr}
    far = {a["id"] for a in fs if cut and focus in live and cut(a, live[focus])}

    def eta(h):
        dps = sum(v for (ai, hi), v in eff.items() if hi == h["id"] and v >= MIN_EFF)
        return (dps <= 0, shrine_rank(h), h["id"] in cooling, float(h.get("hp") or 0) / dps if dps > 0 else 1e9, h["id"])

    if focus not in live:      # 按 SHRINE_ORDER（没有人打得动的排最后）
        focus = min(shr, key=eta)["id"]
    types = {shrine_type(h) for h in shr}
    near = {h["id"] for h in shr if h["id"] != focus and gap(h.get("passage"), live[focus].get("passage")) < SIDE_GAP}
    out, side = {}, {}
    for a in fs:
        if eff[(a["id"], focus)] >= MIN_EFF:
            if fit(a, shrine_type(live[focus]), types):
                out[a["id"]] = focus
            continue
        best = max((h for h in shr if h["id"] != focus and h["id"] not in near), key=lambda h: eff[(a["id"], h["id"])], default=None)
        if best is not None and eff[(a["id"], best["id"])] >= MIN_EFF and fit(a, shrine_type(best), types):
            side.setdefault(best["id"], []).append(a["id"])
    for hid, ids in side.items():
        if len(ids) >= (CUT_GROUP if far & set(ids) else MIN_GROUP):
            out.update({i: hid for i in ids})
    return {i: t for i, t in out.items() if t not in cooling}, focus


class BugTracker:
    """琥珀午夜每条虫的状态：passage（钻地那一刻就是落点）、露头（targetable 变真）的时间。"""

    def __init__(self):
        self.p: dict = {}
        self.up: dict = {}         # 虫 id -> 露头的 playTime（None = 地下）
        self.kids: dict = {}       # 虫 id -> 生过几只黄昏
        self.dusk: set = set()

    def kids_seen(self, hostiles: list[dict]) -> None:
        """每条虫生过几只黄昏：新出现的黄昏算给同一 passage 里露头的虫；程序中途重启时已有的平均分。"""
        ds = [h for h in hostiles if otype(h) == "BugDusk"]
        new = [h for h in ds if h["id"] not in self.dusk]
        if new and not self.p:
            bs = [h["id"] for h in hostiles if otype(h) == "BugMidnight"]
            for i in bs:
                self.kids[i] = len(new) // len(bs)
        else:
            for h in new:
                i = next((i for i, p in self.p.items() if p == h.get("passage") and self.up.get(i) is not None), None)
                if i is not None:
                    self.kids[i] = self.kids.get(i, 0) + 1
        self.dusk |= {h["id"] for h in ds}

    def update(self, bs: list[dict], now: float) -> None:
        for h in bs:
            i, p, tg = h["id"], h.get("passage"), h.get("targetable") is not False
            if self.p.get(i) != p:
                self.p[i] = p
                self.up[i] = now if tg else None
            elif tg and self.up.get(i) is None:
                self.up[i] = now
            elif not tg:
                self.up[i] = None

    def landing(self, now: float) -> set:
        """还会落地伤害的 passage：虫在地下（落点已定），或露头不到 LAND_SETTLE_S 秒。"""
        return {self.p[i] for i, t in self.up.items() if t is None or now - t < LAND_SETTLE_S} - {None}

    def settled(self, h: dict, now: float) -> bool:
        t = self.up.get(h["id"])
        return t is not None and now - t >= LAND_SETTLE_S - 1e-9

    def left(self, h: dict, now: float) -> float:
        """露头后还能打几秒（估计）。"""
        t = self.up.get(h["id"])
        return 0.0 if t is None else max(0.0, (SURFACE_S if self.kids.get(h["id"], 0) >= AMBER_KIDS else AMBER_LEAVE_S) - (now - t))

    def spawning(self, now: float) -> set:
        """快要生黄昏的虫所在的 passage：里面的人撤。"""
        return {self.p[i] for i, t in self.up.items() if t is not None and now - t >= AMBER_LEAVE_S
                and self.kids.get(i, 0) < AMBER_KIDS} - {None}


def to_passage_s(a: dict, passage, sef_of: dict | None = None) -> float:
    """员工走到某个 passage（最近的节点）要几秒：realtime 的地图最短路；认不出按 TRAVEL_FALLBACK。"""
    if a.get("passage") == passage:
        return 0.0
    g = realtime.map_graph()
    loc = realtime.locate(a.get("passage"), a.get("x")) if g else None
    ids = g[2].get(str(passage)) if g else None
    if loc is None or not ids:
        return TRAVEL_FALLBACK
    active = frozenset(k for k in (sef_of or {}) if str(k).startswith("group@")) or None
    d = realtime._dist_from(loc[0], active)
    ts = [d[i] for i in ids if i in d]
    return loc[1] + min(ts) if ts else TRAVEL_FALLBACK


def to_center_s(a: dict, passage, sef_of: dict | None = None) -> float:
    """员工走到某个 passage 中心（虫的位置）要几秒。"""
    g = realtime.map_graph()
    loc = realtime.locate(a.get("passage"), a.get("x")) if g else None
    ids = g[2].get(str(passage)) if g else None
    if loc is None or not ids:
        return TRAVEL_FALLBACK
    xs = [g[0][i][0] for i in ids]
    mid = min(ids, key=lambda i: abs(g[0][i][0] - (min(xs) + max(xs)) / 2))
    active = frozenset(k for k in (sef_of or {}) if str(k).startswith("group@")) or None
    return loc[1] + realtime._dist_from(loc[0], active).get(mid, TRAVEL_FALLBACK)


def route(a: dict, dest, sef_of: dict | None = None) -> list:
    """员工走到 dest（group@N）依次经过的 passage（最短路；不含现在的位置，含 dest）；认不出返回 []。"""
    g = realtime.map_graph()
    loc = realtime.locate(a.get("passage"), a.get("x")) if g else None
    cell = str(dest)[: -len("@creature")] if str(dest).endswith("@creature") else None     # 收容室 = 门外的走廊节点
    ids = ([cell] if cell in g[0] else None) if g and cell else g[2].get(str(dest)) if g else None
    if loc is None or not ids:
        return []
    active = frozenset(k for k in (sef_of or {}) if str(k).startswith("group@")) or None
    # 图是无向的：从 dest 最近的入口倒着走回来
    d0 = realtime._dist_from(loc[0], active)
    end = min((i for i in ids if i in d0), key=lambda i: d0[i], default=None)
    if end is None:
        return []
    out, n = [g[3].get(end)], end
    while n != loc[0]:
        n = min((v for v, c in g[1][n] if v in d0 and abs(d0[v] + c - d0[n]) < 1e-6), key=lambda v: d0[v], default=None)
        if n is None:
            return []
        if g[3].get(n) != out[-1]:
            out.append(g[3].get(n))
    out.reverse()
    return out[1:] if out and out[0] == a.get("passage") else out


def amber_assign(bs: list[dict], tracker: BugTracker, fs: list[dict], now: float, travel=None, shut: set | frozenset = frozenset()) -> dict:
    """{agentId: 虫 id}。只打落在 AMBER_SITES、露头的虫；人走到中心时落地伤害已经打完、之后还能打 ≥ MIN_CONTACT_S 秒才派；
    在打的不换，其余去最近的，一样近先打 HP 低的。shut：有黄昏的 passage，不进。"""
    travel = travel or (lambda a, p: to_center_s(a, p))
    up = [h for h in bs if h.get("passage") in AMBER_SITES and h.get("passage") not in shut and tracker.up.get(h["id"]) is not None
          and tracker.left(h, now) > 0]
    out = {}
    for a in fs:
        opts = []
        for h in up:
            if eff_dps(a, _defense(h)) < MIN_EFF:
                continue
            if a.get("target") == h["id"] and a.get("passage") == h.get("passage"):
                opts = [(0, 0, h["id"])]
                break
            t = travel(a, h.get("passage"))
            if now + t >= tracker.up[h["id"]] + LAND_SETTLE_S and tracker.left(h, now) - t >= MIN_CONTACT_S:
                opts.append((round(t / 3), float(h.get("hp") or 0), h["id"]))
        if opts:
            out[a["id"]] = min(opts)[2]
    return out


def evacuees(agents: list[dict], danger: set, taken: set | frozenset = frozenset()) -> list[int]:
    """站在 danger passage 里、没在工作的人（琥珀落点、紫色撤离窗口里的神龛走廊）。"""
    return [a["id"] for a in agents if not a.get("dead") and not a.get("panic") and a["id"] not in taken
            and a.get("passage") in danger and not dusk.busy_state(a)]


def idle_exposed(agents: list[dict], taken: set | frozenset = frozenset()) -> list[int]:
    """空闲、不在收容室里的人（打午夜期间不打的人都进收容室；agent.move 同时关掉自动反击，不会去碰琥珀子代）。"""
    return [a["id"] for a in agents if not a.get("dead") and not a.get("panic") and a["id"] not in taken
            and a.get("state") == "IDLE" and "@creature" not in str(a.get("passage"))]


def pre_exposed(s: dict, agents: list[dict], main_rooms: set, seen: bool, taken: set | frozenset = frozenset()) -> list[int]:
    """午夜前（L8、槽差 dusk.DUSK_MARGIN 格以内、今天还没出过）：已回到 90% 的空闲员工站在部门主房间 -> 挪进收容室
    （琥珀开局两条虫落在有人的主房间，红 500）。没回满的留给黄昏前回血（dusk.need_heal）。"""
    g, mx = s.get("meltdownGauge"), s.get("meltdownMax")
    if seen or (s.get("meltdownLevel") or 0) != MIDNIGHT_LEVEL or g is None or not mx or g < mx - dusk.DUSK_MARGIN:
        return []
    return [a["id"] for a in agents if not a.get("dead") and not a.get("panic") and a["id"] not in taken
            and a.get("state") == "IDLE" and a.get("passage") in main_rooms
            and a.get("hp", 0) >= dusk.DUSK_HEAL_TO * (a.get("maxHp") or 1) and a.get("sp", 0) >= dusk.DUSK_HEAL_TO * (a.get("maxSp") or 1)]


def zone_hit(x, y, zones: list[dict]) -> bool:
    """(x, y) 在不在某条触手的带子里。"""
    for z in zones:
        dx, dy = x - z["x"], y - z["y"]
        if -PORTAL_BACK <= dx * z["ux"] + dy * z["uy"] <= PORTAL_LEN and abs(dy * z["ux"] - dx * z["uy"]) <= PORTAL_HALF:
            return True
    return False


def zone_passages(zones: list[dict]) -> set:
    """有一部分在带子里的 passage。"""
    g = realtime.map_graph()
    return {p for p, ids in g[2].items() if any(zone_hit(*g[0][i], zones) for i in ids)} if g and zones else set()


def spot(a: dict) -> tuple | None:
    """员工的 (x, y)：x 是插件给的，y 取所在 passage 最近的节点。电梯里认不出返回 None。"""
    g = realtime.map_graph()
    loc = realtime.locate(a.get("passage"), a.get("x")) if g else None
    if loc is None:
        return None
    x, y = g[0][loc[0]]
    return (float(a["x"]) if a.get("x") is not None else x), y


def dodge(a: dict, zones: list[dict], ok, sef_of: dict | None = None) -> tuple | None:
    """带子里的人往哪躲：(passage, 走出带子要几秒)。目的地整条都在带子外（agent.move 停在随机位置），挑走出带子最快的。ok(passage) = 能不能去。"""
    import heapq
    g = realtime.map_graph()
    loc = realtime.locate(a.get("passage"), a.get("x")) if g else None
    if loc is None:
        return None
    nodes, adj, passages, pass_of = g
    active = {k for k in (sef_of or {}) if str(k).startswith("group@")}
    bad = zone_passages(zones)
    d, out, pq, best = {loc[0]: loc[1]}, {loc[0]: loc[1]}, [(loc[1], loc[0])], None
    while pq:
        du, u = heapq.heappop(pq)
        if du > d.get(u, 1e18):
            continue
        if best is not None and du > best[2] + 8:
            break
        p = pass_of.get(u)
        if p not in bad and ok(p) and (best is None or (out[u], du) < (best[1], best[2])):
            best = (p, out[u], du)
        for v, c in adj[u]:
            if active and pass_of.get(v) not in active:
                continue
            if du + c < d.get(v, 1e18):
                d[v] = du + c
                out[v] = du + c if zone_hit(*nodes[v], zones) else out[u]      # 沿最短路最后一次还在带子里的时刻
                heapq.heappush(pq, (du + c, v))
    return best[:2] if best else None


class PortalWatch:
    """读场景里开着的触手传送门（红白黑；苍眼另算）。读不到（旧插件）就当没有。"""

    def __init__(self):
        self.seen: dict = {}        # (类型, x, y) -> {"t": 第一次看到, 朝向...}
        self.n = -1
        self.t = -99.0

    def poll(self, c, now: float) -> list[dict]:
        try:
            names = c.call("reflect.get", path=SCENE_ROOTS, depth=0)
            idx = [i for i, n in enumerate(names) if "OutterGodMidnightAttack_" in str(n) and "Attack_P" not in str(n)]
            if idx and (len(idx) != self.n or now - self.t >= PORTAL_POLL_S):
                self.t = now
                q = [{"cmd": "reflect.get", "args": {"path": f"{SCENE_ROOTS}[{i}].{f}", "depth": 0}} for i in idx
                     for f in ("name", "transform.position", "transform.eulerAngles", "transform.localScale")]
                r = [x.get("result") if x.get("ok") else None for x in c.call("batch", cmds=q)]
                for k in range(0, len(r), 4):
                    self.add(*r[k:k + 4], now)
            self.n = len(idx)
        except (GameError, OSError, LookupError):         # 只读观测
            pass
        self.seen = {k: z for k, z in self.seen.items() if now - z["t"] <= PORTAL_END_S + 1}
        return [z for z in self.seen.values() if now - z["t"] <= PORTAL_END_S]

    def add(self, name, pos, rot, scale, now) -> None:
        if not (name and "Attack_" in str(name) and pos and rot and scale) or (not pos[0] and not pos[1]):     # 刚生成、还没放好
            return
        t = str(name).split("Attack_")[1][:1]
        k = (t, round(pos[0], 1), round(pos[1], 1))
        if t in "RWB" and k not in self.seen:
            th, sx = math.radians(rot[2]), 1.0 if scale[0] >= 0 else -1.0
            self.seen[k] = {"type": t, "x": pos[0], "y": pos[1], "ux": sx * math.cos(th), "uy": sx * math.sin(th), "t": now}


class Fight704:
    """704 日的午夜打法（workday.Workday 持有；只在 workday 的 3 个钩子里调用：decide 的午夜分支 step、午夜前 pre、stop 的 verdict）。"""

    def __init__(self, wd):
        self.wd = wd
        self.kind = None
        self.decision = None
        self.why = ""
        self.est = None
        self.t0 = None
        self.focus = None
        self.near = NearTracker()
        self.bt = BugTracker()
        self.done = False
        self.said_pre = False
        self.fight_t: dict = {}     # agentId -> (目标 id, playTime)
        self.rest_t: dict = {}      # agentId -> 上次派去休息的主房间
        self.rab: tuple = ()        # 兔子去的部门；rab_state: None（不叫）/ evac / on / over
        self.rab_state = None
        self.rab_t = 0.0
        self.rab_hp: dict = {}      # 神龛 id -> (HP, 最近一次掉血的 playTime)
        self.rab_dead = None
        self.rab_start: dict = {}   # 神龛 id -> 叫兔子那一刻的 HP
        self.last_at: dict = {}     # agentId -> 最近一次认得出的 (passage, x)
        self.shr_seen: dict = {}    # 神龛 id -> [类型, 第一次看到, 开始掉血, 最后 HP]（打死时报用时）
        self.portals = PortalWatch()
        self.zones: list = []       # 现在开着的触手带子
        self.zone_p: set = set()
        self.dodging: dict = {}     # agentId -> 躲到什么时候
        self.surf: set = set()      # 琥珀：报过的露头 (虫 id, passage, 时间)
        self.shield_t: dict = {}    # agentId -> 上次护盾的 playTime

    @property
    def fighting(self) -> bool:
        return self.decision == "fight" and not self.done

    @staticmethod
    def core(s: dict) -> bool:
        return str(s.get("coreSuppression", "NONE")) not in ("NONE", "None", "DUMMY")

    def _hot(self, shr: list[dict], now: float) -> set:
        """正在掉档（撤离窗口里）的神龛走廊。"""
        cool = self.near.cooling(now)
        return {h.get("passage") for h in shr if h["id"] in cool}

    # ---- 兔子 ----
    @property
    def rab_closed(self) -> bool:
        """兔子的部门现在不许人进。"""
        return self.rab_state in ("evac", "on")

    def _rabbit_call(self) -> bool:
        """点开兔子规约窗口、选部门、确认（和人点一样，走 ui.click）。任何一步对不上就不叫，返回 False。"""
        c, log = self.wd.c, self.wd.ctx.log
        num = sum(2 if d == "TIPERERTH1" else 1 for d in self.rab)

        def find(name):         # 名字对得上的一层，挂点击的可能是它自己或子物体：取路径最短的
            hit = [b for b in c.call("ui.buttons", filter="RabbitProtocolWindow", all=True) or []
                   if name in str(b.get("path")).split("/")]
            if not hit:
                raise LookupError(f"没有 {name}")
            return min(hit, key=lambda b: len(str(b["path"])))["id"]

        try:
            log(f"RABBIT open -> {c.call('ui.click', id=find('RabbitProtocolInput'))}")
            time.sleep(RABBIT_UI_S)         # 窗口的槽位、确认按钮下一帧才更新
            for d in self.rab:
                log(f"RABBIT slot {d} -> {c.call('ui.click', id=find(RABBIT_SLOT[d]))}")
            time.sleep(RABBIT_UI_S)
            texts = [str(t.get("text")) for t in c.call("ui.texts", filter="RabbitProtocolWindow") or []]
            if f"{num}/4" not in texts:
                raise LookupError(f"选中的部门数不是 {num}/4：{texts[:12]}")
            log(f"RABBIT texts {texts}")
            log(f"RABBIT confirm -> {c.call('ui.click', id=find('Confirm'))}")
        except Exception as e:      # GameError、LookupError：不叫兔子，人打四座
            self.wd.ctx.note(f"704 兔子规约没叫成：{e}")
            return False
        return True

    def shut(self) -> set:
        """兔子在的走廊和那些部门的收容室（收容室里兔子不去、站着不动是安全的，但出门就挨打）。"""
        return {p for p, d in self.wd.sef_of.items() if in_depts(d, self.rab) and (p in RABBIT_AREA or not str(p).startswith("group@"))}

    def _at(self, a) -> tuple:
        """(passage, x)：电梯、门里没有 passage，按最近一次认得出的位置算。"""
        if a.get("passage"):
            self.last_at[a["id"]] = (a["passage"], a.get("x"))
        return self.last_at.get(a["id"], (None, None))

    def blocked(self, a, dest, now=None) -> bool:
        """兔子封门时不许去：dest 在兔子的部门里，或走过去必须穿过它。清场头 RABBIT_CROSS_S 秒还许穿过去。"""
        if not self.rab_closed or dest is None:
            return False
        shut = self.shut()
        if dest in shut:
            return True
        if self.rab_state == "evac" and now is not None and now - self.rab_t < RABBIT_CROSS_S:
            return False
        return cut_off(*self._at(a), dest, shut, self.wd.sef_of)

    def _bound(self, a, hostiles, now):
        """这个人正要去哪个 passage（镇压目标 / 刚下的镇压命令 / 走路中的 agent.move）；不知道返回 None。"""
        at = {h["id"]: h.get("passage") for h in hostiles}
        if "SUPPRESS" in str(a.get("state")) and a.get("target") in at:
            return at[a["target"]]
        last = self.fight_t.get(a["id"])
        if last and now - last[1] < FIGHT_RECENT and last[0] in at:
            return at[last[0]]
        go = self.wd.go_t.get(a["id"])
        return go[0] if go and go[0] != a.get("passage") and self.wd._walking(a) else None

    def guard(self, acts: list, s: dict) -> list:
        """兔子封门时的最后一道关：不管哪段代码下的命令（熔毁、留守、喂鸟、救恐慌的人），要进去或穿过兔子部门的一律删掉。
        例外：清场时去救里面恐慌的人。"""
        if not self.rab_closed:
            return acts
        now, ags = s.get("playTime") or 0, {a["id"]: a for a in s.get("agents") or []}
        at = {h["id"]: h for h in s.get("hostiles") or []}
        crs = {x["id"]: x for x in s.get("creatures") or []}
        out = []
        for cmd, args in acts:
            if cmd == "agent.move":
                dest = args.get("passage")
            elif cmd == "agent.suppress":
                h = at.get(args.get("target")) or ags.get(args.get("target")) or {}
                dest = h.get("passage")
                if self.rab_state == "evac" and h.get("kind") not in ("ordeal", "creature", "child"):
                    dest = None
            elif cmd == "agent.work":
                cid = args.get("creature")
                dest = self.wd.cell_of.get(cid) or self.wd.main_room.get(crs.get(cid, {}).get("sefira"))
            else:
                out.append((cmd, args))
                continue
            ids = args.get("agents") or [args.get("agent")]
            ok = [i for i in ids if not self.blocked(ags.get(i) or {"id": i}, dest, now)]
            if len(ok) < len(ids):
                self.wd.ctx.log(f"M704-GUARD {cmd} {sorted(set(ids) - set(ok))} -> {dest}：兔子部门封门，不发")
                for i in set(ids) - set(ok):
                    self.wd.go_t.pop(i, None)
                    self.fight_t.pop(i, None)
            if ok:
                out.append((cmd, dict(args, agents=ok) if args.get("agents") else args))
        return out

    def _turn_back(self, agents, hostiles, acts, taken, now, danger) -> list:
        """部门外、正要穿过兔子部门的人：还许穿（清场头 RABBIT_CROSS_S 秒）就等他过去，不许了就叫回自己这一侧的主房间。返回他们的 id。"""
        shut, out = self.shut(), []
        for a in agents:
            p = self._at(a)
            if a.get("dead") or a.get("panic") or p[0] in shut or not cut_off(*p, self._bound(a, hostiles, now), shut, self.wd.sef_of):
                continue
            out.append(a["id"])
            if not (self.rab_state == "evac" and now - self.rab_t < RABBIT_CROSS_S) and not dusk.busy_state(a):
                taken.discard(a["id"])
                self.fight_t.pop(a["id"], None)
                self.wd._go(acts, taken, a, self._rest(a, danger) or a.get("passage"), "M704-RABBIT-BACK")
        return out

    def _rabbits(self, s, agents, shr, acts, taken, now) -> None:
        """evac：清空兔子要去的部门；清完就叫。on：看神龛掉血，哪个部门的兔子走了就把哪个还给人。在 _send 之后调用。"""
        mine = [h for h in shr if in_depts(h.get("sefira"), self.rab)]
        danger = self._hot(shr, now)
        if self.rab_state == "evac":
            shut, at = self.shut(), {h["id"]: h.get("passage") for h in shr}
            blessed = set(getattr(self.wd, "blessed", {}).values())     # 待在收容室里不动，兔子不进收容室
            inside = [a for a in agents if not a.get("dead") and self._at(a)[0] in shut
                      and not (a["id"] in blessed and "@creature" in str(a.get("passage")))]
            for a in inside:
                leaving = "SUPPRESS" in str(a.get("state")) and at.get(a.get("target")) not in shut | {None}
                if a["id"] not in taken and not leaving and not a.get("panic") and not dusk.busy_state(a):
                    self.wd._go(acts, taken, a, self._rest(a, danger), "M704-RABBIT-EVAC")
            cross = self._turn_back(agents, shr, acts, taken, now, danger)
            el, left = now - self.rab_t, sorted({a["id"] for a in inside} | set(cross))
            if not mine:
                self.rab_state = "over"
            elif not left or (el >= RABBIT_EVAC_MAX_S and len(left) <= 1):
                if self._rabbit_call():
                    self.rab_state, self.rab_t, self.rab_start = "on", now, {h["id"]: float(h.get("hp") or 0) for h in mine}
                    self.wd.ctx.say(f"  t={now:.0f} 704 兔子规约：{'、'.join(self.rab)} 已叫（清场 {el:.0f} 秒，能源 {s.get('energy')}，人不进、不穿过这些部门）"
                                    + (f"；里面还有 {left}" if left else ""))
                else:
                    self._no_rabbits(s, agents, shr, "没叫成")
            elif el >= RABBIT_EVAC_MAX_S:
                self._no_rabbits(s, agents, shr, f"{el:.0f} 秒还有 {left} 在里面或正穿过去")
            elif self.wd._ticks % 5 == 0:
                self.wd.ctx.log(f"RABBIT evac {el:.0f}s inside={[(a['id'], a.get('state'), a.get('passage')) for a in inside]} cross={cross}")
        elif self.rab_state == "on":
            self._turn_back(agents, shr, acts, taken, now, danger)
            for h in mine:
                hp, old = float(h.get("hp") or 0), self.rab_hp.get(h["id"])
                if old is None or hp < old[0]:
                    self.rab_hp[h["id"]] = (hp, now)
            el = now - self.rab_t
            if not mine:
                self.rab_dead = now if self.rab_dead is None else self.rab_dead
            if self.wd._ticks % 10 == 0:
                self.wd.ctx.log(f"RABBIT on {el:.0f}s {self.rab} " + "、".join(f"{shrine_type(h)} {float(h.get('hp') or 0):.0f}" for h in mine))
            stall = mine and el > RABBIT_STALL_S and all(now - self.rab_hp[h["id"]][1] > RABBIT_STALL_S for h in mine)
            # 兔子没走的部门，人进去就被封在里面挨打：以游戏里的小队为准（全死了也会清掉），读不到才按时间猜
            sq = rabbit_squads(self.wd.c) if el > 1 else set(self.rab)
            if sq is None:
                sq = set() if stall or el > RABBIT_MAX_S or (self.rab_dead is not None and now - self.rab_dead >= RABBIT_LEAVE_S) else set(self.rab)
            back = tuple(d for d in self.rab if d not in sq)
            if back:
                got = [h for h in mine if in_depts(h.get("sefira"), back)]
                self.rab = tuple(d for d in self.rab if d in sq)
                self.rab_state = "on" if self.rab else "over"
                self.wd.ctx.say(f"  t={now:.0f} 704 兔子离开 {'、'.join(back)}（{el:.0f} 秒），还剩 "
                                + ("、".join(f"{shrine_type(h)} {int(h.get('hp') or 0)}/{self.rab_start.get(h['id'], 0):.0f}" for h in got) or "无"))

    def _no_rabbits(self, s, agents, shr, why: str) -> None:
        """兔子叫不成：判断要打时是按兔子打两座算的，只靠人要重新估计，不过线就重开。"""
        self.rab_state, self.rab = "over", ()
        fs = [dict(a, hp=a.get("maxHp"), sp=a.get("maxSp")) for a in fighters(agents, self.wd.armor, "OutterGod")]
        self.est = estimate("OutterGod", shr, fs)
        self.decision = decide("OutterGod", self.est, self.wd.can_restart, self.wd.over.get("m704_max_deaths"))
        self.why = (f"704 紫色午夜：兔子规约{why}；只靠人 {self.est['detail']}；估计 {self.est['secs']:.0f} 秒、死 {self.est['deaths']:.1f} 人"
                    f" -> {self.decision}")
        self.t0 = s.get("playTime") or 0
        self.wd.ctx.note(self.why)
        if self.decision == "end":
            self.wd.over.pop("_no_normal_work", None)

    def _tally(self, shr, now) -> None:
        """每座神龛什么时候开始掉血、什么时候打死、谁打的（实测和估计对比用）。"""
        live = {h["id"]: h for h in shr}
        for i, h in live.items():
            hp = float(h.get("hp") or 0)
            e = self.shr_seen.setdefault(i, {"type": shrine_type(h), "t": now, "hp0": hp, "hit": None, "hp": hp, "rab": False, "at": h.get("passage")})
            if hp < e["hp"] and e["hit"] is None:
                e["hit"] = now
            e["hp"] = hp
            e["rab"] = e["rab"] or (self.rab_state == "on" and in_depts(h.get("sefira"), self.rab))
        for i, e in self.shr_seen.items():
            if i not in live and not e.get("end"):
                e["end"] = now
                self.wd.ctx.say(f"  t={now:.0f} 704 紫色：{e['type']} 龛打死 @{e['at']}（{'兔子' if e['rab'] else '人'}，出现后 {now - e['t']:.0f} 秒，"
                                f"开始掉血后 {now - (e['hit'] or e['t']):.0f} 秒）")

    def _shields(self, s, agents, shr, acts, now) -> None:
        """掉档 NEAR_SHIELD_S 秒后还在触手范围里的人：打那种颜色的护盾（50 点 15 秒）。"""
        b = s.get("bullets") or {}
        n, unlocked = int(b.get("current") or 0), set(b.get("unlocked") or [])
        for h in shr:
            t, u = shrine_type(h), self.near.until.get(h["id"], -99.0)
            if t == "P" or "RESIST_" + str(t) not in unlocked or not (NEAR_SHIELD_S <= NEAR_HIDE_S - (u - now) < NEAR_HIDE_S):
                continue
            for a in sorted(agents, key=lambda a: a.get("hp") or 0):
                if n < 1 or a.get("dead") or now - self.shield_t.get(a["id"], -99) < 15 or not in_reach(a, h.get("passage")):
                    continue
                acts.append(("bullet.fire", {"type": "RESIST_" + t, "target": a["id"], "kind": "agent"}))
                self.wd.ctx.log(f"BULLET resist_{t.lower()} -> a{a['id']} (near)")
                self.shield_t[a["id"]] = now
                n -= 1

    def _rest(self, a, danger) -> str | None:
        load: dict = {}
        for i, r in self.rest_t.items():
            if i != a["id"] and r:
                load[r] = load.get(r, 0) + 1
        rooms = {k: v for k, v in self.wd.main_room.items() if not self.blocked(a, v)}      # 兔子封门：不去、不穿过
        rooms = {k: v for k, v in rooms.items() if v not in self.zone_p} or rooms
        r = rest_room(a, rooms, danger, self.wd.sef_of, self.rest_t.get(a["id"]), load)
        self.rest_t[a["id"]] = r
        return r

    # ---- 午夜前 ----
    def pre(self, s, agents, acts, taken) -> None:
        if self.core(s):
            return
        # 提法列特的两个主房间（47、51）虫不落：能打的人直接去 51 等，琥珀一出来就在两个落点中间；紫色从那里散开去各主房间
        ids = pre_exposed(s, agents, set(self.wd.main_room.values()) - {AMBER_HOME, "group@47"}, self.wd.midnight_seen, taken)
        team = {a["id"] for a in fighters(agents, self.wd.armor, "Bug")}
        if ids and not self.said_pre:
            self.said_pre = True
            self.wd.ctx.say(f"  704：L8 槽 {s.get('meltdownGauge')}/{s.get('meltdownMax')}，午夜快来，回满的人离开部门主房间：能打的去 51 集合，其余进收容室")
        ags = {a["id"]: a for a in agents}
        hpass = {h.get("passage") for h in s.get("hostiles") or []}
        for i in ids:
            self.wd._go(acts, taken, ags[i], AMBER_HOME if i in team and self.wd.main_room.get("TIPERERTH2") == AMBER_HOME
                        else self.wd._safe_room(ags[i], hpass), "M704-PRE")

    # ---- 午夜在场 ----
    def judge(self, s, agents, hostiles, kind) -> None:
        self.kind, self.t0 = kind, s.get("playTime") or 0
        fs = fighters(agents, self.wd.armor, kind)
        if kind == "OutterGod" and not self.wd.over.get("m704_no_rabbits"):
            self.rab = best_rabbits(shrines(hostiles), fs)
        self.est = estimate(kind, units(hostiles), fs, self.rab)
        self.decision = decide(kind, self.est, self.wd.can_restart, self.wd.over.get("m704_max_deaths"))
        if self.rab and self.decision == "fight":
            self.rab_state, self.rab_t = "evac", self.t0
        self.why = (f"704 {NAMES.get(kind, kind)}午夜：击杀队 {len(fs)} 人；{self.est['detail']}；"
                    f"估计 {self.est['secs']:.0f} 秒、死 {self.est['deaths']:.1f} 人 -> "
                    + {"fight": "打", "restart": "day.restart（午夜颜色重新随机）", "end": "强制收工，704 留到下一天"}[self.decision])
        self.wd.ctx.say(f"  t={self.t0:.0f} " + self.why)
        if self.decision == "fight":
            self.wd.over["_no_normal_work"] = True      # 停日常派工（不再涨槽）；打完 verdict 里恢复

    def step(self, s, agents, hostiles, acts, taken, kind) -> dict | None:
        """午夜在场时代替 Workday._midnight。核心日、已经打完返回 None（交回原逻辑）。"""
        if self.core(s) or self.done:
            return None
        if self.kind is None:
            self.judge(s, agents, hostiles, kind)
        if self.decision == "end":          # 能源没满收不了工：交回原逻辑（躲着做到能源满），verdict 到时强制收工
            return None
        fam = [h for h in hostiles if family(h, kind)]
        others = [h for h in hostiles if not family(h, kind)]
        far: set = set()
        if self.decision == "fight":
            now = s.get("playTime") or 0
            if kind == "OutterGod":
                self._dodge(s, agents, fam, acts, taken, now)
                self._purple(s, agents, fam, acts, taken, now)
                hot = self._hot(fam, now)        # 撤离窗口：范围里的别的目标（恐慌的人、路过的出逃）谁也不去
                others = [h for h in others if not any(in_reach(h, p) for p in hot)]
            elif kind == "Bug":
                self._amber(s, agents, fam, acts, taken, now)
                shut = self._amber_bad(fam, now)
                self._errands(agents, others, shut, acts, taken)
                others = [h for h in others if h.get("kind") == "creature" and h.get("risk") in ("WAW", "ALEPH") and h.get("metaId") != ORCHESTRA]
                far = {a["id"] for a in agents if any(not self._clear(a, h.get("passage"), shut) for h in others)} - taken
                taken |= far                # 路上有黄昏的不去打出逃者
        big = self.wd._hostiles(s, agents, others, acts, taken)
        taken -= far
        ags = {a["id"]: a for a in agents}
        hpass = {h.get("passage") for h in hostiles}
        if kind == "OutterGod" and self.decision == "fight":     # 在部门主房间等和回血（rest_room）
            for a in agents:
                if a["id"] not in taken and a.get("state") == "IDLE" and not a.get("dead") and not a.get("panic"):
                    self.wd._go(acts, taken, a, self._rest(a, self._hot(fam, s.get("playTime") or 0)), "M704-REST")
        else:
            if kind == "Bug" and self.decision == "fight":
                self._amber_home(agents, fam, acts, taken, s.get("playTime") or 0)
            for i in idle_exposed(agents, taken):
                if kind == "Bug" and self.decision == "fight":
                    self._hide(acts, taken, ags[i], self._amber_bad(fam, s.get("playTime") or 0), "M704-HIDE")
                else:
                    self.wd._go(acts, taken, ags[i], self.wd._safe_room(ags[i], hpass), "M704-HIDE")
        if self.wd._ticks % 20 == 0:
            self.wd.ctx.log(f"M704 {kind} {self.decision} focus={self.focus} units="
                            f"{[(otype(h), h['id'], int(h.get('hp') or 0), h.get('passage'), h.get('targetable')) for h in fam]}")
        return {"noon": True, "sefiras": set(big["sefiras"])}

    def _send(self, acts, taken, plan: dict, agents, hostiles, now) -> None:
        """按 {agentId: 目标} 下镇压命令：HP/SP 够（dusk.ready）、没在打这个目标、FIGHT_RECENT 秒内没对同一目标下过令的人。"""
        busy = {}
        hid = {h["id"] for h in hostiles}
        for a in agents:
            t = a.get("target")
            if "SUPPRESS" in str(a.get("state")) and t in hid:
                busy[a["id"]] = t
        by: dict = {}
        for a in agents:
            i = a["id"]
            t = plan.get(i)
            if t is None or i in taken or busy.get(i) == t or not dusk.ready(a, engaged=False) or dusk.busy_state(a):
                continue
            last = self.fight_t.get(i)
            if last and last[0] == t and now - last[1] < FIGHT_RECENT:
                taken.add(i)
                continue
            by.setdefault(t, []).append(i)
        for t, ids in by.items():
            acts.append(("agent.suppress", {"agents": ids, "target": t, "kind": "ordeal"}))
            for i in ids:
                taken.add(i)
                self.fight_t[i] = (t, now)
                self.rest_t.pop(i, None)      # 再休息时按新位置重选
                self.wd.go_t.pop(i, None)     # 撤回刚才那个房间的命令不算重复（_go 20 秒去重）
                self.wd.t_wall[i] = time.time()
            self.wd.ctx.log(f"M704 FIGHT {ids} -> #{t}")
        taken.update(i for i, t in busy.items() if plan.get(i) == t)

    def _retreat(self, acts, taken, agents, hostiles, avoid: set) -> None:
        """在打的人 HP/SP <50%（dusk.retreaters 的线）撤进收容室（不回主房间：琥珀会落在主房间）。"""
        hpass = {h.get("passage") for h in hostiles} | set(avoid)
        for a in agents:
            if a["id"] in taken or a.get("dead") or a.get("panic") or "SUPPRESS" not in str(a.get("state")):
                continue
            if not dusk.ready(a, engaged=True):
                self.wd._go(acts, taken, a, self.wd._safe_room(a, hpass), "M704-RETREAT")

    def _dodge(self, s, agents, shr, acts, taken, now) -> None:
        """在触手带子里的人马上走出去；来不及走的打护盾。做工作的人不挨打、不动。"""
        self.zones = self.portals.poll(self.wd.c, now)
        self.zone_p = zone_passages(self.zones)
        if not self.zones:
            return
        b = s.get("bullets") or {}
        n, unlocked = int(b.get("current") or 0), set(b.get("unlocked") or [])
        shp = {h.get("passage") for h in shr}
        for a in agents:
            if a.get("dead") or a.get("panic") or a["id"] in taken or dusk.busy_state(a):
                continue
            at = spot(a)
            hit = [z for z in self.zones if at and zone_hit(*at, [z])]
            if not hit:
                if now < self.dodging.get(a["id"], -1):     # 刚走出来：打完之前待在躲的地方，别又被派回去
                    taken.add(a["id"])
                continue
            to = dodge(a, self.zones, lambda p: p not in shp and self._stand(p) and not self.blocked(a, p), self.wd.sef_of)
            left = PORTAL_HIT_S - (now - min(z["t"] for z in hit))
            if to:
                self.wd._go(acts, taken, a, to[0], f"M704-DODGE({to[1]:.0f}s/{left:.0f}s)")
                self.dodging[a["id"]] = max(z["t"] for z in hit) + PORTAL_END_S
                taken.add(a["id"])
            z = hit[0]
            if (not to or to[1] > left) and n > 0 and "RESIST_" + z["type"] in unlocked and now - z["t"] >= NEAR_SHIELD_S \
                    and now - self.shield_t.get(a["id"], -99) >= 15:
                acts.append(("bullet.fire", {"type": "RESIST_" + z["type"], "target": a["id"], "kind": "agent"}))
                self.wd.ctx.log(f"BULLET resist_{z['type'].lower()} -> a{a['id']} (portal)")
                self.shield_t[a["id"]] = now
                n -= 1

    def _stand(self, p) -> bool:
        """能站人的 passage（电梯井、过道不算）。"""
        g = realtime.map_graph()
        ids = g[2].get(p) if g else None
        return bool(ids) and len(ids) >= 4 and not str(p).endswith("@creature")

    def _purple(self, s, agents, shr_all, acts, taken, now) -> None:
        shr = [h for h in shr_all if shrine_type(h)]
        for h in self.near.update(shr, now):
            self.wd.ctx.say(f"  t={now:.0f} 704 紫色：{shrine_type(h)} 龛 HP {int(h.get('hp') or 0)}，走廊两头开门，"
                            f"撤出 {NEAR_HIDE_S:.0f} 秒")
        cool = self.near.cooling(now)
        danger = self._hot(shr, now)
        self._shields(s, agents, shr, acts, now)
        rest = lambda a: self._rest(a, danger)
        for a in agents:
            if a["id"] not in taken and not a.get("dead") and not a.get("panic") and not dusk.busy_state(a) \
                    and any(in_reach(a, p) for p in danger):
                self.wd._go(acts, taken, a, rest(a), "M704-NEAR")
                taken.add(a["id"])
        self._tally(shr, now)
        types = {shrine_type(h) for h in shr}
        at = {h["id"]: shrine_type(h) for h in shr}
        for a in agents:         # HP/SP 低：去主房间回，≥75% 再上（_send 的 dusk.ready）
            if a["id"] not in taken and not a.get("dead") and not a.get("panic") and "SUPPRESS" in str(a.get("state")) \
                    and not (dusk.ready(a, engaged=True) and fit(a, at.get(a.get("target")), types)):
                self.wd._go(acts, taken, a, rest(a), "M704-RETREAT")
        fs = [a for a in fighters(agents, self.wd.armor, "OutterGod", any(shrine_type(h) == "R" for h in shr)) if a["id"] not in taken]
        mine = [h for h in shr if not (self.rab_closed and in_depts(h.get("sefira"), self.rab))]     # 兔子的神龛不派人
        top = self.focus if self.focus in {h["id"] for h in mine} else min(mine, key=shrine_rank, default={}).get("id")
        plan, focus = purple_assign(mine, fs, self.focus, cool,       # 清场时只许为焦点穿过兔子的部门
                                    (lambda a, h: self.blocked(a, h.get("passage"), now if h["id"] == top else None)) if self.rab_closed else None)
        if focus != self.focus and focus is not None:
            h = next(x for x in shr if x["id"] == focus)
            self.wd.ctx.say(f"  t={now:.0f} 704 紫色：集中打 {shrine_type(h)} 龛 HP {int(h.get('hp') or 0)} @{h.get('passage')}"
                            f"（{sum(1 for t in plan.values() if t == focus)} 人）")
        self.focus = focus
        if self.zones:              # 神龛那条走廊有一条触手要来：已经在打的由 _dodge 撤，别的人先不去
            hot = {h["id"] for h in shr if h.get("passage") in self.zone_p}
            plan = {i: t for i, t in plan.items() if t not in hot}
            ags, at = {a["id"]: a for a in agents}, {h["id"]: h.get("passage") for h in shr}     # 路上要穿过带子的也等打完
            plan = {i: t for i, t in plan.items() if ags[i].get("target") == t or not set(route(ags[i], at[t], self.wd.sef_of)) & self.zone_p}
        self._send(acts, taken, plan, agents, shr, now)
        if self.rab_closed:         # 在 _send 之后：里面的人先按计划直接去打焦点，剩下的才去主房间
            self._rabbits(s, agents, shr, acts, taken, now)

    def _amber(self, s, agents, fam, acts, taken, now) -> None:
        """提法列特蹲守（AMBER_HOME 上面的说明）：撤离落点 -> 掉血的回 51 -> 派人打 -> 诱饵。"""
        bs = [h for h in fam if otype(h) == "BugMidnight"]
        self.bt.kids_seen(fam)
        self.bt.update(bs, now)
        dusks = {h.get("passage") for h in fam if otype(h) == "BugDusk"} - {None}
        danger = self.bt.landing(now) | self.bt.spawning(now)
        ags = {a["id"]: a for a in agents}
        fs = [a for a in fighters(agents, self.wd.armor, "Bug") if a["id"] not in taken]
        plan = amber_assign(bs, self.bt, fs, now, lambda a, p: to_center_s(a, p, self.wd.sef_of), dusks) if bs else {}
        land = self.bt.landing(now)
        for i in evacuees(agents, danger | (dusks & set(AMBER_SITES)), taken):
            a = ags[i]
            p = a.get("passage")
            if i in plan and p in land:         # 正在走过去、到中心时落地伤害已经打完
                continue
            self.wd._go(acts, taken, a, self._side(a, dusks), "M704-LAND") if p in AMBER_SIDE else self._hide(acts, taken, a, danger | dusks, "M704-LAND")
        hurt = [a for a in agents if a["id"] not in taken and "SUPPRESS" in str(a.get("state")) and not a.get("dead")
                and not a.get("panic") and not dusk.ready(a, engaged=True)]
        for a in hurt:
            self.wd._go(acts, taken, a, self._side(a, dusks), "M704-RETREAT") if a.get("passage") in AMBER_SIDE else self._hide(acts, taken, a, danger | dusks, "M704-RETREAT")
        plan = {i: t for i, t in plan.items() if i not in taken}
        if not bs:
            # 两条虫都死了，break bug 留下的子代：全队按 HP 从低到高一只只打
            lo = sorted(leftovers(fam), key=lambda h: (float(h.get("hp") or 0), h["id"]))
            plan = {a["id"]: lo[0]["id"] for a in fs if a["id"] not in taken} if lo else {}
            if lo and self.focus != lo[0]["id"]:
                self.wd.ctx.say(f"  t={now:.0f} 704 琥珀：虫都死了，还剩子代 {len(lo)} 只（BugMidnightOrdeal break bug），打 "
                                f"{otype(lo[0])}#{lo[0]['id']}")
            self.focus = lo[0]["id"] if lo else None
        for h in bs:                # 每次露头记一行：在哪、还剩多少血、能派几个人
            k = (h["id"], h.get("passage"), self.bt.up.get(h["id"]))
            if k[2] is not None and k not in self.surf:
                self.surf.add(k)
                self.wd.ctx.say(f"  t={now:.0f} 704 琥珀：虫 #{h['id']} 在 {h.get('passage')} 露头，HP {int(h.get('hp') or 0)}，"
                                f"生过黄昏 {self.bt.kids.get(h['id'], 0)} 只，51 和两条走廊里 {sum(a.get('passage') in (AMBER_HOME,) + AMBER_SITES for a in fs)} 人")
        self._send(acts, taken, plan, agents, fam, now)

    def _amber_bad(self, fam, now) -> set:
        """现在不该走进去的 passage：有黄昏、虫要落地或快生黄昏。"""
        return ({h.get("passage") for h in fam if otype(h) == "BugDusk"} - {None}) | self.bt.landing(now) | self.bt.spawning(now)

    def _clear(self, a, dest, bad: set) -> bool:
        """从现在的位置走到 dest 一路不碰 bad（已经在里面的那一段不算）；认不出位置算不行。"""
        if a.get("passage") == dest:
            return dest not in bad
        way = route(a, dest, self.wd.sef_of)
        return bool(way) and not set(way) & bad

    def _hide(self, acts, taken, a, bad: set, why: str) -> None:
        """进最近的、一路没有黄昏和落点的收容室；在电梯、过道里（认不出位置）且正在走的继续走。一间都没有：在安全的地方就不动，否则按 _safe_room。
        （第 42 天第 3 次：艾西拉、文森特在 52/48 和 53/电梯之间每 3 秒折返一次，藏身的收容室要穿过有黄昏的走廊。）"""
        go = self.wd.go_t.get(a["id"])
        if a.get("passage") is None and go and time.time() - go[1] < 20:
            taken.add(a["id"])
            return
        if go and "@creature" in str(go[0]) and go[0] != a.get("passage") and self._clear(a, go[0], bad):
            return self.wd._go(acts, taken, a, go[0], why)      # 正在去的还安全就不改
        last = self.wd.last or {}
        avoid = self.wd.risky(last.get("creatures") or [], self.wd.cell_of)
        cells = sorted((realtime.passage_travel_s(a, p, self.wd.sef_of) or 1e9, p) for ps in self.wd.iso.values() for p in ps if p not in avoid)
        to = next((p for t, p in cells if t < 1e9 and self._clear(a, p, bad)), None)
        if to is None and a.get("passage") is not None and a.get("passage") not in bad:
            return
        self.wd._go(acts, taken, a, to or self.wd._safe_room(a, bad), why)

    def _errands(self, agents, others, bad: set, acts, taken) -> None:
        """琥珀午夜的杂事：打死 CircusDawn 之类的小怪、打醒恐慌的员工（白伤武器）。每个目标 2 个最近的空闲员工，一路没有黄昏才去。"""
        names = {a["name"] for a in agents}
        bound = {}
        for a in agents:
            t = a.get("target") if a.get("target") is not None else a.get("targetWorker")
            if "SUPPRESS" in str(a.get("state")) and t is not None:
                bound.setdefault(t, []).append(a)
        for h in others:
            worker = h.get("kind") not in ("ordeal", "creature")
            if worker and h.get("name") not in names or not worker and (h.get("kind") != "ordeal" or float(h.get("hp") or 0) > ERRAND_HP) \
                    or "@creature" in str(h.get("passage")) or h.get("passage") is None:
                continue
            for a in bound.get(h["id"], []):
                taken.add(a["id"])
            n = 2 - len(bound.get(h["id"], []))
            near = []
            for a in agents:
                if n <= 0 or a["id"] in taken or a.get("state") != "IDLE" or not dusk.ready(a, engaged=False) or worker and not self.wd.wakes(a):
                    continue
                last = self.fight_t.get(a["id"])
                if last and last[0] == h["id"] and time.time() - self.wd.t_wall.get(a["id"], 0) < FIGHT_RECENT:
                    n -= 1
                    taken.add(a["id"])
                    continue
                t = realtime.passage_travel_s(a, h["passage"], self.wd.sef_of)
                if t is not None and t <= ERRAND_S and self._clear(a, h["passage"], bad):
                    near.append((t, a["id"]))
            for t, i in sorted(near)[:max(0, n)]:
                acts.append(("agent.suppress", {"agent": i, "target": h["id"]} if worker else {"agents": [i], "target": h["id"], "kind": "ordeal"}))
                taken.add(i)
                self.fight_t[i] = (h["id"], 0)
                self.wd.go_t.pop(i, None)
                self.wd.t_wall[i] = time.time()
                self.wd.ctx.log(f"M704 ERRAND a{i} -> {h.get('name') or otype(h)}#{h['id']} @{h.get('passage')} ({t:.0f}s)")

    @staticmethod
    def _side(a, dusks: set) -> str:
        """落点走廊里的人从哪头出去：近的那头，不穿过中心；52 的左头外面是横向走廊，有黄昏就走右边。"""
        left, right = AMBER_SIDE[a.get("passage")]
        x = a.get("x")
        if x is None:
            return AMBER_HOME
        d = left if float(x) < (-5 if a.get("passage") == "group@52" else 0) else right
        return AMBER_HOME if d in dusks else d

    def _amber_home(self, agents, fam, acts, taken, now) -> None:
        """没在打的：诱饵站进空着的落点走廊，其余到 51 集合（下一条走廊里有黄昏就先在收容室/主房间等着）。两条虫都死了不用集合。"""
        bs = [h for h in fam if otype(h) == "BugMidnight"]
        if not bs:
            return
        dusks = {h.get("passage") for h in fam if otype(h) == "BugDusk"} - {None}
        bad = dusks | self.bt.landing(now) | self.bt.spawning(now)
        zone = (AMBER_HOME, "group@47") + AMBER_SITES
        free = [a for a in agents if a["id"] not in taken and a.get("state") == "IDLE" and not a.get("dead") and not a.get("panic")]
        team = {a["id"]: eff_dps(a, _defense(bs[0])) for a in fighters(agents, self.wd.armor, "Bug")}
        near = sorted((a for a in free if a.get("passage") in zone and dusk.ready(a, engaged=True)), key=lambda a: (team.get(a["id"], 0), a["id"]))
        for site in AMBER_SITES:
            if site in {h.get("passage") for h in bs} | bad:
                continue
            here = [a for a in near if a["id"] not in taken and a.get("passage") == site][:AMBER_BAITS]
            for a in here or [a for a in near if a["id"] not in taken and a.get("passage") == AMBER_HOME][:AMBER_BAITS]:
                self.wd._go(acts, taken, a, site, "M704-BAIT")
                taken.add(a["id"])
        for a in free:
            p = a.get("passage")
            if a["id"] in taken or a["id"] not in team or (p not in zone and team[a["id"]] < MIN_EFF):
                continue
            if p in (AMBER_HOME, "group@47"):       # 虫不落主房间、黄昏也不来
                taken.add(a["id"])
                continue
            way = route(a, AMBER_HOME, self.wd.sef_of)
            go = self.wd.go_t.get(a["id"])
            if not way:
                if go and (go[0] in zone or any(go[0] in v for v in AMBER_SIDE.values())):        # 在电梯、过道里（认不出位置）：继续走
                    taken.add(a["id"])
                continue
            safe_here = "@creature" in str(p) or (p in self.wd.main_room.values() and p not in bad)
            if safe_here and (set(way) & bad or (dusk.ready(a, engaged=True) is False)):
                if go and go[0] != p:           # 路过这里：停下来等（_go 认为人已经在这，不会发）
                    acts.append(("agent.move", {"agent": a["id"], "passage": p}))
                    self.wd.go_t[a["id"]] = (p, time.time())
                taken.add(a["id"])
                continue
            if p not in zone and (set(way) & bad or not dusk.ready(a, engaged=True)):
                continue                        # 在走廊里、前面有黄昏或血不够：交给 M704-HIDE 进最近的收容室
            # 从上面（耶索德那边）来的停在 47，不穿过 48；47 到 48 右头一样近
            self.wd._go(acts, taken, a, "group@47" if "group@47" in way else AMBER_HOME, "M704-GATHER")

    # ---- stop() 里的判定 ----
    def verdict(self, s) -> bool | None:
        """True = 结束 loop（fail_reason / end_reason 已设）；False = 打午夜中，跳过收工逻辑；None = 不管（走原逻辑）。"""
        if self.kind is None or self.done or self.core(s):
            return None
        wd = self.wd
        live = [h for h in s.get("hostiles") or [] if family(h, self.kind) and (h.get("hp") or 0) > 0]
        if not live:
            self.done = True
            wd.over.pop("_no_normal_work", None)
            wd.ctx.say(f"  t={s.get('playTime') or 0:.0f} 704：{NAMES.get(self.kind)}午夜全部打死（ORDEAL_END），恢复正常收工")
            return None
        if self.decision == "fight":
            el = (s.get("playTime") or 0) - (self.t0 or 0)
            lim = fight_timeout(self.est["secs"])
            if el <= lim:
                return False
            wd.over.pop("_no_normal_work", None)
            self.why = (f"704 {NAMES.get(self.kind)}午夜打了 {el:.0f} 秒（上限 {lim:.0f}）还剩 "
                        f"{sum(float(h.get('hp') or 0) for h in live):.0f} HP")
            self.decision = "restart" if wd.can_restart else "end"
        if self.decision == "restart":
            wd.fail_reason = self.why + " -> day.restart"
            return True
        energy, need = s.get("energy", 0), s.get("energyNeed") or 1e9
        if energy < need:
            return False
        try:
            wd.c.call("day.end", force=True, reason=f"704 midnight not fought today ({NAMES.get(self.kind)}): {self.why}")
            wd.end_reason = self.why + "：强制收工"
        except Exception as e:     # GameError 等：交给模型
            wd.stuck_reason = f"{self.why}；day.end 被拒绝：{e}"
        return True


class RabbitTest:
    """普通日实测一次兔子规约（点击复用 Fight704._rabbit_call）。state：None 等时机 / evac 清场 / on 兔子在 / back 确认部门能进 / over。"""

    def __init__(self, wd, done_file=None):
        self.wd, self.file = wd, done_file
        self.call = Fight704(wd)
        self.dept = self.state = None
        self.t = self.t_poll = 0.0
        self.before: dict = {}
        self.last_sef: dict = {}
        self.first_kill = self.max_rabbits = None
        if done_file is not None and done_file.exists():
            self.state = "over"

    @property
    def busy(self) -> bool:
        return self.state in ("evac", "on", "back")

    @property
    def closed(self) -> set:
        """不派工作的部门。"""
        return {self.dept} if self.busy else set()

    def _peek(self, path):
        try:
            return self.wd.c.call("reflect.get", path=path, depth=0)
        except Exception as e:      # 只读观测，读不到不影响打法
            return f"? {e}"

    def _officers(self):
        return (self.wd.c.call("manage.state", full=True) or {}).get("officersAlive")

    def ready(self, s, agents) -> str | None:
        """能不能现在开始：能就返回部门。"""
        if (Fight704.core(s) or not self.wd.can_restart or (s.get("meltdownLevel") or 0) not in RABBIT_TEST_LEVELS
                or s.get("hostiles") or s.get("meltdowns") or any(a.get("panic") or a.get("dead") for a in agents)
                or (s.get("meltdownMax") or 0) - (s.get("meltdownGauge") or 0) - self.wd._inflight(s) < RABBIT_TEST_GAUGE):
            return None
        for d in RABBIT_TEST_DEPTS:
            crs = [x for x in s.get("creatures") or [] if x.get("sefira") == d]
            if crs and not self.wd.keepers.get(d) and not any(x.get("overloaded") or x.get("risk") in ("WAW", "ALEPH") for x in crs):
                return d
        return None

    def _finish(self, why: str, ok: bool) -> None:
        self.state = "over"
        self.wd.over.pop("_no_normal_work", None)
        self.wd.ctx.note(f"兔子实测：{why}")
        if ok and self.file is not None:
            self.file.write_text(why, encoding="utf8")

    def step(self, s, agents, hostiles, acts, taken) -> None:
        now, sp = s.get("playTime") or 0, self.wd.ctx
        if self.state == "over":
            return
        if self.state is None:
            d = self.ready(s, agents)
            if not d:
                return
            self.dept, self.state, self.t = d, "evac", now
            self.call.rab = (d,)
            self.wd.over["_no_normal_work"] = True
            sp.say(f"  兔子实测 t={now:.0f}：清空 {d}（熔毁 L{s.get('meltdownLevel')} 槽 {s.get('meltdownGauge')}/{s.get('meltdownMax')}）")
        el = now - self.t
        for a in agents:
            if self.wd.sef_of.get(a.get("passage")):
                self.last_sef[a["id"]] = self.wd.sef_of[a["passage"]]
        inside = [a for a in agents if not a.get("dead") and self.last_sef.get(a["id"]) == self.dept]
        if self.state in ("evac", "on"):
            rooms = {k: v for k, v in self.wd.main_room.items() if k != self.dept}
            for a in inside:
                if a["id"] not in taken and not a.get("panic") and not dusk.busy_state(a) and rooms:
                    self.wd._go(acts, taken, a, nearest_rooms(a, rooms), "RABBIT-EVAC")
        if self.state == "evac":
            why = None
            if hostiles or s.get("meltdowns"):
                why = "清场时出现敌人或熔毁"
            elif el > RABBIT_EVAC_MAX_S:
                why = f"{el:.0f} 秒还有 {len(inside)} 人在里面"
            if why:
                return self._finish(f"没叫（{why}）", False)
            # 正走向这个部门工作的人也要等他做完（work 已停派）
            crs = {x["id"]: x.get("sefira") for x in s.get("creatures") or []}
            if inside or any(crs.get(a.get("target")) == self.dept for a in agents):
                return
            self.before = {"energy": s.get("energy"), "off": self._officers(), "hp": {a["id"]: a.get("hp") for a in agents},
                           "cnt": {x["id"]: (x.get("name"), x.get("qliphoth")) for x in s.get("creatures") or []}}
            if not self.call._rabbit_call():
                return self._finish("点击没走通（见上一条）", False)
            s2 = self.wd.c.call("manage.state", full=True)
            self.state, self.t, self.first_kill, self.max_rabbits = "on", now, None, self._peek("RabbitManager.instance.rabbitCount")
            sp.say(f"  兔子实测 t={now:.0f}：已叫 {self.dept}（清场 {el:.0f} 秒），能源 {self.before['energy']} -> {s2.get('energy')}，"
                   f"兔子 {self.max_rabbits} 只，文职 {self.before['off']} -> {s2.get('officersAlive')}，"
                   f"恐慌的员工 {[a['id'] for a in s2.get('agents') or [] if a.get('panic')]}")
            return
        if self.state == "on":
            off, n = self._officers(), self._peek("RabbitManager.instance._rabbitSquads.Count")
            if self.first_kill is None and isinstance(off, int) and isinstance(self.before["off"], int) and off < self.before["off"]:
                self.first_kill = el
            if self.wd._ticks % 5 == 0:
                sp.log(f"RABBIT on {el:.0f}s squads={n} rabbits={self._peek('RabbitManager.instance.rabbitCount')} officers={off} inside={[a['id'] for a in inside]}")
            if el > 1 and n == 0:
                self.state = "back"
                cnt = [f"{nm} {v}->{x.get('qliphoth')}" for x in s.get("creatures") or []
                       for nm, v in [self.before["cnt"].get(x["id"], ("?", None))] if v != x.get("qliphoth")]
                hurt = [f"{a['id']}:{self.before['hp'].get(a['id'])}->{a.get('hp')}" for a in agents
                        if (a.get("hp") or 0) < (self.before["hp"].get(a["id"]) or 0) - 1 or a.get("panic") or a.get("dead")]
                self.res = (f"{self.dept} 成功，能源扣前 {self.before['energy']}，停留 {el:.0f} 秒，第一名文职死于 "
                            f"{'-' if self.first_kill is None else format(self.first_kill, '.0f')} 秒，文职 {self.before['off']} -> {off}，"
                            f"计数器变化 {cnt or '无'}，受伤/恐慌员工 {hurt or '无'}")
                self.t = now
            elif el > 60:           # 兔子迟迟不走：别的部门恢复派工，这个部门仍不进人（closed）
                self.wd.over.pop("_no_normal_work", None)
            return
        # back：派一个人进主房间，命令被接受就说明走廊解锁了
        if hostiles and el < 30:
            return
        room = self.wd.main_room.get(self.dept)
        a = next((a for a in agents if a["id"] not in taken and a.get("state") == "IDLE" and not a.get("panic") and not a.get("dead")), None)
        if a is None or el < 2:
            return
        try:
            self.wd.c.call("agent.move", agent=a["id"], passage=room)
            self._finish(self.res + "；离场后人能进部门", True)
        except Exception as e:
            if el > 30:
                self._finish(self.res + f"；离场 {el:.0f} 秒后部门仍进不去：{e}", True)


def nearest_rooms(a: dict, rooms: dict) -> str:
    """清场去哪个主房间：按员工编号分散。"""
    ks = sorted(rooms)
    return rooms[ks[a["id"] % len(ks)]]
