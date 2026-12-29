"""第 46–50 天（科特尔，真结局）。机制核对自 decompiled/Assembly-CSharp/KetherBoss/*.cs、FixerClaw.cs；表在 docs/game-api.md「第 46–50 天」。

到第 46 天起核心 KETHER 自动开（state.coreSuppression == "KETHER"）。"L_n 满" = 第 n 级熔毁槽满那一刻，之后 state 显示 n+1。
- 46（E0）：能源满 + 打死白色午夜「爪」（L8 满时出现）。
- 47（E1）：能源满 + L6 满（考验在场也算）。开工时、L2、L4 满时工作按钮打乱；L3 满起全属性 −50；L4 满起工作不能取消、平时不回血，每次熔毁全员回满。
- 48（E2）：整天不能暂停、不能调速（提法列特的锁）。L4 满出红雾（每段 1800 HP）。打死她直接过关，或者能源满 + L10 满（不是升到 L10：第 46 天起 QliphothOverloadLevel 被 KetherBossBase 改成“刚满的是第几级”）。L4 满之前两种伤害 ×5。
- 49（E3）：L4 满出比纳（每段 2400 HP），L8 满她停下、开始 1.5 倍速，L9 满 2.5 倍速。打死她直接过关，或者能源满 + L10 满。全天按一次暂停就死人。
  不打她：L4 槽留着，全员站进收容室一起开工，L4–L8 约 40 秒推完（push49）。
- 50（E4）：能源满 -> 没有结算画面，直接进 EndingCredit（phase "credits"）。没有考验。
第 47–49 天全员死亡（第一次）= 坏结局，本周目结束，不能重开：必须在死光之前重开。
"""
from __future__ import annotations

import time
from pathlib import Path

from .. import knowledge as kb
from .. import schedule
from ..client import GameError
from . import binah, chesed, dusk, malkut, midnight
from .common import LOG_DIR
from . import redmist as rm

DAYS = {46: "E0", 47: "E1", 48: "E2", 49: "E3", 50: "E4"}
BASE = "SefiraBossManager.Instance.CurrentBossBase"
RED_SCRIPT = BASE + "._geburah.model.script"
BINAH_SCRIPT = BASE + "._binah.model.script"
LIT_PATH = BASE + "._chesed.currentDamageMultiplied"
WIPE_DAYS = (47, 48, 49)
WIPE_FRAC = 0.2                             # 没有重开额度时，活着的人少到这个比例就回标题，不让它死光
FIXER_TYPE = {"FixerRed": "R", "FixerWhite": "W", "FixerBlack": "B", "FixerPale": "P"}
FIXER_DEF = {"FixerRed": {"R": 0, "W": 0.5, "B": 1, "P": 0.5}, "FixerWhite": {"R": 0.5, "W": 0, "B": 0.5, "P": 1},
             "FixerBlack": {"R": 1, "W": 0.5, "B": 0, "P": 0.5}, "FixerPale": {"R": 0.5, "W": 1, "B": 0.5, "P": 0}}      # codex


def active(s: dict) -> bool:
    return str(s.get("coreSuppression") or "") == "KETHER"


def stage(s: dict, day) -> str | None:
    return DAYS.get(int(day or 0)) if active(s) else None


def boss_kind(s: dict, day) -> str | None:
    """现在归哪个核心打法管："red"（705）/ "binah"（905）/ None。第 48、49 天只推槽，不打红雾、比纳（push_day）。"""
    if rm.active(s):
        return "red"
    if binah.active(s):
        return "binah"
    return None


def only_boss(s: dict, day) -> list[dict]:
    """第 48、49 天的 Boss 一个都不打（红雾、比纳的位置由 mist、mist_guard 管；提法列特、侯克玛的本体打不了）：从敌对单位里去掉。"""
    if stage(s, day) in ("E2", "E3"):
        s["bosses"] = [h for h in s.get("hostiles") or [] if h.get("kind") == "boss"] or s.get("bosses") or []      # 同一份 s 先过 stop 再过 decide：给 mist 留着
        return [h for h in s.get("hostiles") or [] if h.get("kind") != "boss"]
    return s.get("hostiles") or []


def no_step(s: dict, day) -> bool:
    """第 48 天整天锁 1 倍速、不能暂停（TipherethBossBase.OnKetherStart 也 BlockSetting）：time.step 停不下来。
    第 49 天按暂停就死人；速度由 GameManager.currentSpeedValue 管（1 -> L8 满 1.5 -> L9 满 2.5），按速度键没有用。"""
    return stage(s, day) in ("E2", "E3") or ending(s, day)


def ending(s: dict, day) -> bool:
    """第 50 天能源快满：满的那一刻过场关掉 EventSystem 和调速界面，镜头先移到 (0, -164)、到了才往下走到 -500、淡出、进片尾（MoveCameraEffect）。
    这时发 camera.move 会顶掉镜头的移动（过场等不到"到了"或者被拉回去），time.step 会把过场停住：两样都不发，也不按停滞重开。"""
    return stage(s, day) == "E4" and (s.get("energy") or 0) >= 0.85 * (s.get("energyNeed") or 1e9)


def hands_off(day) -> bool:
    """这一天一律不发 time.pause / time.step / time.speed（Client.forbid）：第 49 天全天（ChokhmahBossBase.OnKetherStart 开工就挂上
    暂停惩罚：第 n 次按抽 n 人，各 50% 死亡、恐慌）。"""
    return int(day or 0) == 49


TIME_KEYS = frozenset({"time.pause", "time.step", "time.speed"})


def script(s: dict, kind: str) -> str | None:
    return {"red": RED_SCRIPT, "binah": BINAH_SCRIPT}[kind] if active(s) else None


def remaps(s: dict, day) -> bool:
    """工作按钮会打乱的日子：马库特核心、第 47 天。"""
    return str(s.get("coreSuppression") or "") == "MALKUT" or stage(s, day) == "E1"


def work_map(s: dict, day) -> malkut.WorkMap:
    """第 47 天开工时就已经打乱（MalkutBossBase 的开场也 RandomizeWorkId，第 9 周目实测），之后只在 L2、L4 满（state 变成 3、5）时再打乱。"""
    m = malkut.WorkMap()
    if stage(s, day) == "E1":
        m.levels = (3, 5)
    return m


def lit(c, s: dict, day) -> frozenset | None:
    """第 48 天现在 ×5 的伤害类型；别的日子 None。读不到时 L4 满之前、L7 满之后按全部点亮。"""
    if stage(s, day) != "E2":
        return None
    try:
        return chesed.parse(c.call("reflect.get", path=LIT_PATH, depth=1))
    except GameError:
        return frozenset() if 5 <= (s.get("meltdownLevel") or 1) <= 7 else frozenset(chesed.TYPES)


def no_fight(hostiles: list[dict], types: frozenset) -> set:
    """×5 时不碰的：伤害类型点亮的收尾人（按颜色）和出逃异想体。"""
    out = {h["id"] for h in hostiles if FIXER_TYPE.get(str(h.get("ordealType"))) in types and types}
    return out | chesed.no_fight([h for h in hostiles if not str(h.get("ordealType")).startswith("Fixer")], types)


def claw(hostiles: list[dict]) -> dict | None:
    return next((h for h in hostiles if str(h.get("ordealType")) == "FixerClaw" and (h.get("hp") or 0) > 0), None)


def wipe_risk(s: dict, day, alive: int, n0: int) -> bool:
    return active(s) and int(day or 0) in WIPE_DAYS and n0 > 0 and alive <= max(2, WIPE_FRAC * n0)


def alephs(hostiles: list[dict]) -> list[dict]:
    """跑出来的 ALEPH 异想体（黑调律者放的）：和它同走廊的调律者最后打；调律者打完、人回好了再一起打它。"""
    return [h for h in hostiles if h.get("kind") == "creature" and str(h.get("risk")) == "ALEPH" and (h.get("hp") or 0) > 0 and "@creature" not in str(h.get("passage"))]


ALEPH_TEAM, ALEPH_READY = 24, 0.85


def aleph_team(agents: list[dict], h: dict, fighting: bool) -> int:
    """打跑出来的 ALEPH 派几人：0 = 现在不打（人没回好，或场上还有调律者）。已经有人在打就补满。"""
    ok = [a for a in agents if rm.alive(a) and (a.get("level") or 0) >= FIGHT_LEVEL and Fixers.health(a) >= ALEPH_READY]
    return ALEPH_TEAM if fighting or len(ok) >= min(16, 0.6 * sum(1 for a in agents if rm.alive(a))) else 0


def is_fixer(h: dict) -> bool:
    return str(h.get("ordealType")) in FIXER_TYPE and (h.get("hp") or 0) > 0


def fixers(hostiles: list[dict]) -> list[dict]:
    return [h for h in hostiles if is_fixer(h)]


def swing(a: dict, h: dict) -> float:
    """这个人对它的每秒有效伤害（估计，不含走位折扣）。收尾人免疫自己颜色的伤害（codex：红 R0、白 W0、黑 B0、苍 P0）。"""
    return midnight.eff_dps(a, h.get("defense") or FIXER_DEF.get(str(h.get("ordealType"))) or {}, 5 if str(h.get("ordealType")) == "FixerClaw" else 4)


def heal_due(s: dict) -> bool:
    """第 46–49 天：L1–L8 的槽差 HEAL_MARGIN 格就满、场上没有调律者时，先全员回血再推：每一档熔毁都可能来调律者。"""
    g, mx, lv = s.get("meltdownGauge"), s.get("meltdownMax"), s.get("meltdownLevel") or 0
    hs = s.get("hostiles") or []
    if no_recover(s):
        return False
    if push_day(s):               # 第 48 天：每一档都先回满（×5 的类型在 L1–L3 满时重掷）；剩下的调律者只在红雾走廊里时 evading 管
        return g is not None and bool(mx) and 1 <= lv <= (4 if push49(s) else 7) and g >= mx - HEAL_MARGIN - walking(s) and not evading(s) and not fixers(hs)
    return active(s) and g is not None and bool(mx) and 2 <= lv <= 8 and g >= mx - HEAL_MARGIN - walking(s) and not fixers(hs) and claw(hs) is None


def no_recover(s: dict) -> bool:
    """第 47 天 L4 槽满（state 5 级）起：平时、子弹都不回血，每次槽满时全员回满（KetherUpperBossBase.OnOverloadActivated）。"""
    return active(s) and int(s.get("day") or 0) == 47 and (s.get("meltdownLevel") or 0) >= 5


def weak(s: dict) -> bool:
    """第 47 天 L3 槽满（state 4 级）起：四项属性 −50，HP、精神只剩一半。"""
    return active(s) and int(s.get("day") or 0) == 47 and (s.get("meltdownLevel") or 0) >= 4


HOD_REDUCE = 50


def project(s: dict) -> list:
    """第 47 天 L3 槽快满时按减 50 以后的属性判工作规则（做完时已经减了）。"""
    ags = s.get("agents") or []
    if not active(s) or int(s.get("day") or 0) != 47 or (s.get("meltdownLevel") or 0) != 3 or (s.get("meltdownGauge") or 0) < 10:
        return ags
    return kb.lower_stats(ags, HOD_REDUCE)


E_MIN, E_MIN_WEAK, E_DROP = 22.0, 18.0, 0.05


def energy_min(waited: float, level: int = 1) -> float:
    """第 47 天过关 = 能源 1780 且 L6 槽满，考验在场也算过关（KetherUpperBossBase.IsCleared，
    SefiraBossManager.FixedUpdate 每帧判）。一档只有 15 个工，只派期望能源（成功率 × 箱数）高的；waited 秒没派出去就放低门槛。"""
    return (E_MIN if level <= 3 else E_MIN_WEAK) - E_DROP * waited


FARM47 = frozenset({100058, 100005})        # 碧蓝新星、一无所有：33 箱，一次约 26；平时 no_work（不值），第 47 天 −50 之前由够格的人（min_level）做
SLOW47_GAUGE = 9                            # L3 槽到这里就不再开碧蓝新星：一次 56 秒，中途 −50 会超过 60 秒（做的人死）


def extra_jobs(s: dict) -> frozenset:
    lv, g = s.get("meltdownLevel") or 1, s.get("meltdownGauge") or 0
    if push_day(s):
        return FARM47
    if not active(s) or int(s.get("day") or 0) != 47 or lv > 3:
        return frozenset()
    return FARM47 if lv < 3 or g < SLOW47_GAUGE else FARM47 - {100058}


def evading(s: dict) -> bool:
    """第 47 天 −50 之后来的调律者不打（第 1、2 次都是打黑白死了十几个）：人待在收容室里做工作，能源够就过关。"""
    if push_day(s):
        return evade_push(s)
    return weak(s) and bool(fixers(s.get("hostiles") or []))


def evade_room(s: dict) -> int:
    """躲着做工作时还能开几个。L4、L5：越快推满越好（每次槽满全员回满）。L6 起：留最后一格，等手上的活结算——再满一格可能来黄昏。"""
    left = max(0, (s.get("meltdownMax") or 15) - (s.get("meltdownGauge") or 0) - walking(s))
    if push_day(s):
        return left if (s.get("meltdownLevel") or 0) <= 7 else 99
    if (s.get("meltdownLevel") or 0) >= 6 and any("WORK" in str(x.get("state")).upper() for x in s.get("creatures") or []):
        return max(0, left - 1)
    return left


def walking(s: dict) -> int:
    """派了工作、还没进门的人：进门那一刻槽才 +1（第 8 周目第 46 天第 3 次：13/15 开始回血，7 秒后就满了）。"""
    crs = {x["id"]: x for x in s.get("creatures") or []}
    return sum(1 for a in s.get("agents") or [] if "MANAGE" in str(a.get("state")).upper() and a.get("target") in crs
               and "WORK" not in str(crs[a["target"]].get("state")).upper())


def fill_room(s: dict, healed: bool) -> int | None:
    """第 46 天 L2–L8 还能开几个工：回血之前最多推到差 HEAL_MARGIN 格，回满之后正好开满这一档——考验出来那一刻手上有活的人越少越好。"""
    g, mx, lv = s.get("meltdownGauge"), s.get("meltdownMax"), s.get("meltdownLevel") or 0
    if not active(s) or g is None or not mx or not (1 if push_day(s) else 2) <= lv <= 8:
        return None
    return max(0, mx - (0 if healed else HEAL_MARGIN) - g - walking(s))


def fill_order(jobs: list, ags: dict, healed: bool) -> list:
    """回满之后的最后几个工给最不能打的人（L4 先，其次打调律者输出低的）。"""
    if not healed:
        return jobs
    power = lambda i: ((ags.get(i, {}).get("level") or 0) >= FIGHT_LEVEL, sum(swing(ags.get(i, {}), {"ordealType": t}) for t in FIXER_DEF))
    return sorted(jobs, key=lambda j: power(j[0]))


FIGHT_LEVEL = 5


def fight_level(agents: list[dict]) -> int:
    """L5 够多（≥20）时 L4 以下不上场。"""
    return FIGHT_LEVEL if sum(1 for a in agents if rm.alive(a) and (a.get("level") or 0) >= FIGHT_LEVEL) >= 20 else 3


def too_many(s: dict, lost: int, n0: int) -> bool:
    """第 46 天该重开了：爪还没出来就死了 MAX_LOSS；爪在场时剩的血不多就接着打。第 48 天：第 49 天要人，齐射之前死 LOSS48 就重开。
    第 49 天：齐射要 33 人以上同时开工，L4 满之前死 LOSS49 就重开；齐射之后几十秒就过关，死到六成才重开。"""
    if push49(s):
        return lost >= (LOSS49 if (s.get("meltdownLevel") or 0) <= 4 else 0.6) * n0
    if push_day(s):
        return lost >= (LOSS48 if (s.get("meltdownLevel") or 0) <= 6 else MAX_LOSS if (s.get("meltdownLevel") or 0) <= 7 else 0.6) * n0
    h = claw(s.get("hostiles") or [])
    return lost >= (MAX_LOSS if h is None or float(h["hp"]) > 1500 else 0.5) * n0


MAX_LOSS = 0.38             # 48 人死 19 个：剩下的打不了第 48、49 天
BUSY_OK = 3                 # 回血等到手上还有活的不超过这么多人


# ---- 第 48 天：不打红雾，推到 L10 槽满且能源满过关 ----
# 源码：红雾 P1 不出自己的走廊，走廊里没人就站着（GeburahIdle、MoveNodeAction 只挑同走廊的节点）。所以谁也不进、不穿过她的走廊就没事。
# ×5：开工和 L1–L3 满时掷两种，L4–L6 满时灭，L7 满起三种（KetherMiddleBossBase.OnOverloadActivated）。
# L7–L9 三槽靠齐射推：31 人站进收容室同时开工；L10 那槽靠做完的人原地再开（实战齐射到过关 104 秒）。
LOSS48 = 0.3                # 第 48 天 L7 之前死这么多就重开
LOSS49 = 0.22
FIGHT_MAX49 = 300.0         # 第 49 天：一个调律者打这么久还没死（到处走、追不上）：不打了，躲着推槽
E48, E48_DROP = 18.0, 0.15  # 能源没满时先挑期望能源 ≥ 这个数的工作（要 1880，齐射前 104 个工，平均 14 就够）；每过一秒没派出去放低一点
# 沉默乐团：优、差都掉计数器，出逃后全设施白伤，白点亮时 ×5，全队恐慌。
AVOID48 = frozenset({100065, 100019})       # 月光女神：良 30%、差 100% 出逃，出来后每 3 秒全设施黑 4–5（Piano.cs），黑点亮时 ×5；日常不做，熔毁、齐射照用
REROLL_WAIT = 45.0          # 四种全 ×5 时没人够格、手上又没活，等这么久就只按现在点亮的挑
MIST_NODE = "dept-geburah-4"
MIST_GAUGE = 5              # L4 槽到这里起就不走她要出来的那间房


def push_day(s: dict) -> bool:
    """不打 Boss、只推槽的两天：48（红雾）、49（比纳）。"""
    return active(s) and int(s.get("day") or 0) in (48, 49)


def push49(s: dict) -> bool:
    return active(s) and int(s.get("day") or 0) == 49


# ---- 第 49 天：L4 槽差 HEAL_MARGIN 格时全员回满、每只异想体站一个人，一起开工，做完原地再开，直到过关 ----
# 源码：比纳在 L4 满那一刻出现，先放一轮黑刺（随机 20 人黑 33–40），再抽 15% + 15% 的异想体放特殊熔毁，**正在工作的不抽**（ActivateOverload ignoreWork=false）。
# 之后她在各部门主房间之间走，同一条走廊 4 以内有人才出手。L8 满她停下、特殊熔毁清空（HaltExecution）。第一轮推满 L4–L6，第二轮约 40 秒后推满 L7、L8。
# 蜂后（做完多半放孢子）、裸巢（感染）、歌唱机（归零无害）、绝望骑士（祝福的人之后派不动，第 48 天）不站人。
NO_BURST49 = frozenset({100026, 100046, 100006, 100048})
# 快乐泰迪：同一个人连做两次就死，做一次就离开。
ONCE49 = frozenset({100002})
# 计数器 2、掉光就出大事的（沉默乐团优、差都掉，出逃后第 4 乐章清空能源；CENSORED 差才掉）：只剩 1 点（乐团做过一次就算）就守在里面不开工，
# 熔毁只剩 HOLD_LEFT 秒才解（反正爆了也是归零；拖到那时多半已经过关）。
HOLD49 = frozenset({100019, 100056})
HOLD_LEFT = 15.0
FIRST49 = HOLD49 | {100058, 100005, 100047, 100035}       # 先给这几只挑人：要求高，剩下的人多半不合格


def burst_leave(s: dict, meta, done: int) -> bool:
    return push49(s) and meta in ONCE49 and done > 0


def burst_again(s: dict, x: dict, done: int) -> bool:
    """第 49 天齐射后原地再开：这只现在能不能由站在里面的人再做（done = 齐射起已经开过几次）。"""
    meta = x.get("metaId")
    if not push49(s) or done == 0:
        return True
    if meta in HOLD49 and (meta == 100019 or (x.get("qliphoth") or 0) < 2):
        return any(m.get("creature") == x.get("id") and (m.get("secondsLeft") or 0) <= HOLD_LEFT for m in s.get("meltdowns") or [])
    return meta not in ONCE49


def mist(s: dict) -> dict | None:
    """第 48 天的红雾（1800 HP）、第 49 天的比纳（2400 HP；停下以后插件不再列出）。别的核心本体也是 kind "boss"。"""
    top = 2400 if push49(s) else 1800
    return next((h for h in [*(s.get("hostiles") or []), *(s.get("bosses") or [])] if h.get("kind") == "boss" and abs(float(h.get("maxHp") or 0) - top) < 1), None) if push_day(s) else None


def mist_shut(s: dict, h: dict | None, last=frozenset()) -> frozenset:
    """谁也不进的走廊：她站的那条；她还没出来、L4 槽快满时是格布拉的 dept-geburah-4。她在电梯里或看不到时沿用上一次。
    第 49 天：比纳现在站的那条（每轮更新）；出来之前、L8 满停下之后没有。"""
    if not push_day(s) or push49(s) and not 5 <= (s.get("meltdownLevel") or 0) <= 8:
        return frozenset()
    if h is not None and str(h.get("passage") or "").startswith("group@"):
        return frozenset({h["passage"]})
    lv = s.get("meltdownLevel") or 0
    if push49(s):
        return frozenset(last)
    if lv < 4 or lv == 4 and (s.get("meltdownGauge") or 0) < MIST_GAUGE:
        return frozenset()
    g = rm.realtime.map_graph()
    return frozenset(last) or (frozenset({g[3][MIST_NODE]}) if g and MIST_NODE in g[3] else frozenset())


def evade_push(s: dict) -> bool:
    """第 48 天躲还是打：颜色正点亮的（×5）、黄昏四个、爪、L7 满以后都躲；够得着的全在红雾走廊里也躲。
    白：祈祷时把打它的伤害弹回来，按打的人的武器类型算，点亮的 ×5（第 48 天第 1 次红苍点亮，14 人一下各掉 70–120）：有灯亮就不打。其余（灭灯时的黎明、正午）照第 46 天打。
    第 49 天：没有 ×5；齐射开始（state 5 级）后一律躲。"""
    hs = s.get("hostiles") or []
    if push49(s) and ((s.get("meltdownLevel") or 0) >= 5 or s.get("fx_long")):
        return True
    fx, lit_ = fixers(hs), s.get("lit") or frozenset()
    if claw(hs) or (s.get("meltdownLevel") or 0) >= 8 and fx:
        return True
    out = [h for h in fx if h.get("passage") not in (s.get("shut") or ())]
    return bool(fx) and (not out or len(fx) >= 4 or any(h["ordealType"] == "FixerPale" or lit_ and h["ordealType"] == "FixerWhite" or FIXER_TYPE[h["ordealType"]] in lit_ for h in fx))


def reroll(s: dict) -> bool:
    """第 48 天 state 1–3 的最后几个工会跨过重掷：按四种全点亮（×5）也扛得住来挑人。"""
    g, mx = s.get("meltdownGauge"), s.get("meltdownMax")
    return push_day(s) and not push49(s) and (s.get("meltdownLevel") or 1) <= 3 and g is not None and bool(mx) and g + walking(s) >= mx - HEAL_MARGIN


def busy_ok(s: dict) -> int:
    """开最后几个工之前手上最多还有几个活：会重掷 ×5 时等全做完。"""
    if push49(s):               # L4 那一次要全员站位
        return 0 if (s.get("meltdownLevel") or 1) == 4 else BUSY_OK
    return 0 if push_day(s) and (s.get("meltdownLevel") or 1) <= 3 else BUSY_OK


_DETOUR: dict = {}


def detour(a: dict, dest, shut: frozenset, sef_of: dict):
    """不穿过 shut 到 dest：最短路本来就不穿过 -> dest；否则先去哪个走廊（游戏只走最短路，分两段走）；去不了 -> None。"""
    if not shut or not dest or dest == a.get("passage"):
        return dest
    if dest in shut:
        return None
    cut = lambda p, x, d: midnight.cut_off(p, x, d, set(shut), sef_of)
    if not cut(a.get("passage"), a.get("x"), dest):
        return dest
    loc = rm.realtime.locate(a.get("passage"), a.get("x"))
    key = (loc and loc[0], dest, shut)
    if key not in _DETOUR:
        g, best = rm.realtime.map_graph(), None
        for r in sef_of:
            if not str(r).startswith("group@") or r in shut or len(g[2].get(r) or []) < 5 or r == a.get("passage") or cut(a.get("passage"), a.get("x"), r) or cut(r, None, dest):
                continue
            t1, t2 = rm.walk_s(a, r, sef_of, shut), rm.walk_s({"passage": r}, dest, sef_of, shut)
            if t1 is not None and t2 is not None and (best is None or t1 + t2 < best[0]):
                best = (t1 + t2, r)
        _DETOUR[key] = best and best[1]
    return _DETOUR[key]


def mist_guard(acts: list, s: dict, shut: frozenset, sef_of: dict, cell_of: dict, placed=lambda a: a) -> list:
    """最后一道：会进入、穿过红雾走廊的命令改成绕着走（先去中间的走廊），绕不开的丢掉；跟着目标走进去的叫回来。"""
    if not shut:
        return acts
    ags = {a["id"]: placed(a) for a in s.get("agents") or []}
    at = {h["id"]: h.get("passage") for h in s.get("hostiles") or []}
    out, told = [], set()
    for cmd, p in acts:
        if cmd in ("agent.move", "agent.work"):
            dest = p["passage"] if cmd == "agent.move" else cell_of.get(p["creature"])
            d = detour(ags.get(p["agent"]) or {}, dest, shut, sef_of)
            if dest and d is None:
                continue
            told.add(p["agent"])
            out.append((cmd, p) if d == dest else ("agent.move", {"agent": p["agent"], "passage": d}))
        elif cmd == "agent.suppress":
            ids = []
            for i in p.get("agents") or [p.get("agent")]:
                d = detour(ags.get(i) or {}, at.get(p["target"]), shut, sef_of)
                if d is not None and d != at.get(p["target"]):
                    out.append(("agent.move", {"agent": i, "passage": d}))
                    told.add(i)
                elif d is not None or at.get(p["target"]) is None:
                    ids.append(i)
                    told.add(i)
            if ids:
                out.append((cmd, {**{k: v for k, v in p.items() if k != "agent"}, "agents": ids}))
        else:
            out.append((cmd, p))
    rooms = None
    for i, a in ags.items():
        if i in told or not rm.alive(a):
            continue
        inside = a.get("passage") in shut
        if inside and not ("MANAGE" in str(a.get("state")).upper()) or "SUPPRESS" in str(a.get("state")) and at.get(a.get("target")) in shut:
            rooms = rooms if rooms is not None else [r for r in sef_of if str(r).endswith("@creature")]
            ts = {r: rm.walk_s(a, r, sef_of, shut) for r in rooms} if inside else {}
            dest = min((r for r in ts if ts[r] is not None), key=lambda r: (ts[r], r), default=None) if inside else a.get("passage")
            if dest:
                out.append(("agent.move", {"agent": i, "passage": dest}))
    return out


def clean_matrix(agents: list[dict], M: dict, shut: frozenset, cell_of: dict, sef_of: dict) -> dict:
    """成功率表里去掉要穿过红雾走廊才到得了的收容室。"""
    if not shut:
        return M
    ags = {str(a["id"]): a for a in agents}
    return {i: {c: ps for c, ps in row.items() if cell_of.get(int(c)) is None or not midnight.cut_off(ags[i].get("passage"), ags[i].get("x"), cell_of[int(c)], set(shut), sef_of)}
            for i, row in M.items() if i in ags and isinstance(row, dict)}


FIREBIRD = 100061


def fire(hostiles) -> set:
    """炎雀在的走廊：里面的人每秒红 5，被打过之后还冲撞白 90–110，恐慌就死。45–90 秒后自己回去。第 46 天第 4 次在打黑的走廊和回血的房间里烧死、撞死约 15 人。"""
    return {h.get("passage") for h in hostiles if h.get("metaId") == FIREBIRD and h.get("passage") and "@creature" not in str(h.get("passage"))}


HEAL_MARGIN = 3
HEAL_MAX = 400.0            # 没有时间限制：等全员回满最多这么多游戏秒


class Rabbits:
    """兔子规约，一天一次（扣当前能源 25%）：黄昏的白调律者和爪共用，谁先用到算谁的。state：None -> evac 清空部门 -> on -> over。"""
    USE = False     # 不叫：兔子在场的部门整个封死（走到边上被传回来、一直挨打到没有目标为止），赫塞德这样的过道一封，人就过不去黑那边，
                    # 还把 25 个人关在里面打死十几个（第 9 周目第 46 天第 1 次）。没人在旁边时调律者的计时不走，一个一个打不用它
    EVAC_MAX = 45.0
    WAIT_DEPT = 60.0            # 目标在叫不了兔子的部门（比纳、科特尔）：最多等它换地方这么久
    _rabbit_call = midnight.Fight704._rabbit_call

    def __init__(self, wd):
        self.wd, self.rab, self.state, self.t, self.t0 = wd, (), None, 0.0, None
        self.loaded = False

    def _file(self):
        f = getattr(self.wd, "_rooms_file", None)
        return Path(f()).with_name(f"kether-rabbits-run{schedule.ACTIVE_RUN}.txt") if f else None

    def _key(self) -> str:
        return f"{self.wd.ctx.day}-{getattr(self.wd.ctx, 'attempt', 1)}"

    def _load(self) -> None:
        """这次尝试里已经叫过（play 中途换过进程）：别再清一遍场。"""
        if self.loaded:
            return
        self.loaded = True
        c = getattr(self.wd, "c", None)
        on = midnight.rabbit_squads(c) if c is not None and self.state is None else None
        if on:              # 换进程时兔子还在场：目标死了也要继续封着（第 9 周目第 46 天第 1 次换进程后 3 人走进去被打死）
            self.rab, self.state = tuple(on), "on"
            self.wd.ctx.say(f"  兔子还在 {'、'.join(on)}")
            return
        f = self._file()
        if f and f.exists() and f.read_text(encoding="utf8").strip() == self._key() and self.state is None:
            self.state = "over"
            self.wd.ctx.say("  兔子这次尝试里已经叫过")

    @property
    def busy(self) -> bool:
        return self.state in ("evac", "on")

    def area(self) -> set:
        """兔子部门的走廊和收容室：人别进。"""
        return {p for p, d in self.wd.sef_of.items() if midnight.in_depts(d, self.rab)} if self.busy else set()

    def closed(self, creatures: list[dict]) -> set:
        """兔子部门里的异想体：熔毁也不派人去。"""
        return {x["id"] for x in creatures if midnight.in_depts(x.get("sefira"), self.rab)} if self.busy else set()

    def dept(self, h: dict) -> str | None:
        d = str(self.wd.sef_of.get(h.get("passage")) or "")
        d = "TIPERERTH1" if d.startswith("TIPERERTH") else d
        return d if d in midnight.RABBIT_SLOT and d not in midnight.RABBIT_NO else None

    def reset_wait(self) -> None:
        """这个目标用不上（死了、一直在叫不了的部门）：没叫过就留给下一个。"""
        if self.state in (None, "evac"):
            self.state, self.rab, self.t0 = None, (), None

    def run(self, s, ags: dict, h: dict, now: float, label: str) -> bool:
        """叫兔子打 h；返回 True = 兔子的事还没完（等着叫、清场、兔子在场）。"""
        wd = self.wd
        self._load()
        if not self.USE and self.state is None:
            return False
        self.t0 = now if self.t0 is None else self.t0
        if self.state is None:
            on = midnight.rabbit_squads(wd.c)
            if on:                  # 中途换进程
                self.rab, self.state, self.t = tuple(on), "on", now
            elif self.dept(h):
                self.rab, self.state, self.t = (self.dept(h),), "evac", now
            elif now - self.t0 > self.WAIT_DEPT:
                return False
        elif self.state == "evac":
            d = self.dept(h)
            if d and d != self.rab[0]:
                self.rab, self.t = (d,), now
            elif h.get("passage") and not d:
                self.state, self.rab = None, ()
                return True
            inside = [i for i, a in ags.items() if (a.get("passage") is None or midnight.in_depts(wd.sef_of.get(a.get("passage")), self.rab))
                      and "@creature" not in str(a.get("passage"))]
            hot = [i for i in inside if ags[i].get("passage") is not None]      # 没有位置的多半在别处的电梯里，等 10 秒就不等了
            if d and (not inside or not hot and now - self.t > 10 or now - self.t > self.EVAC_MAX):
                ok = len(hot) <= 2 and self._rabbit_call()
                self.state, self.t = "on" if ok else "over", now
                if ok and self._file():
                    self._file().write_text(self._key(), encoding="utf8")
                wd.ctx.say(f"  {label} t={now:.0f} 兔子规约 {d}：" + (f"已叫（能源 {s.get('energy')}，里面还有 {hot}）" if ok else f"没叫成，里面还有 {hot}"))
        elif self.state == "on" and now - self.t > 3:
            sq = midnight.rabbit_squads(wd.c)
            if sq == set() or now - self.t > 240:
                self.state = "over"
                wd.ctx.say(f"  {label} t={now:.0f} 兔子离场（{now - self.t:.0f} 秒），目标 HP {h.get('hp')} @{h.get('passage')}")
        return self.state != "over"


def rabbit_guard(rb: Rabbits, acts: list, s: dict, sef_of: dict, cell_of: dict) -> list:
    """兔子在场：撤掉所有会进入、穿过它那个部门的命令，里面收容室的人也别出来（第 46 天第 2 次穿过赫塞德的 6 人被打死）。"""
    if rb.state != "on":
        return acts
    shut = rb.area()
    ags = {a["id"]: a for a in s.get("agents") or []}
    at = {h["id"]: h.get("passage") for h in s.get("hostiles") or []}

    def bad(i, dest) -> bool:
        a = ags.get(i) or {}
        if a.get("passage") in shut and dest in shut and "@creature" in str(dest) and "@creature" not in str(a.get("passage")):
            return False            # 被封在里面的人躲进收容室
        return a.get("passage") in shut or dest in shut or midnight.cut_off(a.get("passage"), a.get("x"), dest, shut, sef_of)
    out = []
    for cmd, p in acts:
        if cmd == "agent.move" and bad(p["agent"], p["passage"]) or cmd == "agent.work" and bad(p["agent"], cell_of.get(p["creature"])):
            continue
        if cmd == "agent.suppress":
            ids = [i for i in p.get("agents") or [p.get("agent")] if not bad(i, at.get(p["target"]))]
            if not ids:
                continue
            p = {**{k: v for k, v in p.items() if k != "agent"}, "agents": ids}
        out.append((cmd, p))
    return out


class Fixers:
    """白色黎明、正午、黄昏的调律者（红白黑苍，WAW，各 1000 / 苍 1300 HP，免疫自己的颜色）。挑打得动的人集中打一个，够人再分一队。
    先白：第 46 天第 1 次 32 次恐慌、死 15 人全是它。它同走廊里有人（含文职）时 40–45 秒、之后每 55–60 秒转一圈激光，留下的白云铺满全设施，
    收容室里也每人掉 40–60 精神（6 秒），两圈就全体恐慌、互相打死。再黑（有收容室的走廊里待约 30 秒就把那条走廊的计数器全清零）、苍、红。
    黄昏四个：兔子去白在的部门，人打黑。
    白在 HP 掉过 70% / 40% / 10% 时祈祷，这时打它的伤害全弹回自己身上：过线就停手 PRAY_S 秒。
    红（第 46 天第 1 次死 4 人）：有人在 3 格内它才放近身技能，5 格内所有人约红 82；25–30 秒起的激光红 70–100 沿水平线穿墙，
    收容室里残血的照样打死。第 2 次只上远程：人少，200 秒没打死。所以一起上、快打死；残血的撤到不同高度的主房间回血（主房间全速、其他走廊半速、部门里有敌人就停），回够了凑齐一队再上（第 3 次撤进收容室，
    又要求挨一发激光不死才上，L4 全不合格：剩 448 HP 的红晾了 5 分钟没人打）。"""
    ORDER = ("FixerBlack", "FixerWhite", "FixerPale", "FixerRed")       # 第 2 次黑没及时打死：清零放出幸灾乐祸、炎雀
    SECOND_DPS = 60.0                   # 用不上的人凑得够这么多面板输出才去打第二个
    TEAMS = (28, 16)                    # 一个集中打，离得远的够一队再打第二个。别零散：：第 1、2 次的教训是人要一起到，20 人 29 秒打掉 680，三五个人 200 秒磨不死
    FAR_S = 75.0                        # 再远就不叫
    HIT = 0.5                           # 实际输出 / 面板（第 8 周目：22 人面板 60–70/秒，到齐后实际 25–35）
    SYNC_MAX = 45.0                     # 远的先走、近的晚动身，一起到；最多等这么久
    SHIELD_SP = 0.65                    # 白云一圈开始时，精神比例低于它的人先上白盾（挡 50）
    DUSK_TEAMS = (28,)                  # 黄昏四个：能打的人全压一个，一个一个清
    MIN_DPS = 0.8
    OUT, BACK = 0.5, 0.85
    RED_TEAM = 14                       # 激光一发打一条线：第 3 次 22 人挤在红那条走廊，一发死 11 人
    LASER_FIRST, LASER_CD, LASER_LEAD = 25.0, 45.0, 2.5     # FixerRed.cs：15 内有人时才走的计时，首发 25–30 秒，之后 45–60 秒
    LASER_DROP = 45.0                   # 一轮里有人掉这么多 HP = 激光刚打过（近身技能每下 25–30）
    SHIELD = 50.0
    RED_KEEP = 16                       # 红活着时留给红盾的子弹
    # 红死的时候武器上带着一道激光转着倒下（FixerRedAnim.OnCalled case 4–6）：正面整条水平线红 70–100，收容室里也打。第 8 周目三次都是它死后
    # 1–4 秒死的人（3、5、11 个）。HP 低于这个数就当激光要来：扛不住的上红盾或离开这一层
    SWEEP_HP, SWEEP_S = 260.0, 5.0
    PRAY_AT = (0.7, 0.4, 0.1)
    PRAY_S = 8.0
    LASER = 100.0
    GO_DPS = 40.0
    RESEND_S = 6.0

    def __init__(self, wd, rabbits: Rabbits | None = None):
        self.wd, self.out, self.sent, self.focus, self.met = wd, set(), {}, {}, {}
        self.pray: dict = {}        # {白的 id: (祈祷过几次, 开始时间)}
        self.rb = rabbits or Rabbits(wd)
        self.sp: dict = {}          # 上一轮各人的精神
        self.start: dict = {}       # {目标: (开始派人的时间, 最远的人要走几秒)}
        self.wave_t = -99.0
        self.eng: dict = {}         # {红的 id: [同走廊有人的累计秒数, 下一发激光最早的累计秒数]}
        self.hp: dict = {}
        self.swept: set = set()
        self.reds: set = set()
        self.red_t = -99.0
        self.t_last = None
        self.rg_t = -99.0
        self.regroup = False        # 第 47 天：人打残了，先躲进收容室做工作，把槽推满（全员回满）再打

    def falling(self, hostiles, now: float) -> bool:
        """红刚死：武器上的激光还要扫 SWEEP_S 秒，谁也别动（第 9 周目第 46 天：刚死就派去工作的尤金走进那条线，红 72 打死）。"""
        reds = {h["id"] for h in fixers(hostiles) if h["ordealType"] == "FixerRed"}
        if self.reds - reds:
            self.red_t = now
        self.reds = reds
        return now - self.red_t < self.SWEEP_S

    def bullets_keep(self, hostiles) -> int:
        return self.RED_KEEP if any(h["ordealType"] == "FixerRed" for h in fixers(hostiles)) else 0

    def laser(self, s, ags: dict, fx: list[dict], acts, now: float) -> None:
        """红的激光快到了：同一高度扛不住的人上红盾；上了盾也扛不住、或子弹不够的撤出去。"""
        dt = min(2.0, max(0.0, now - self.t_last)) if self.t_last is not None else 0.0
        self.t_last = now
        hp, self.hp = self.hp, {i: float(a.get("hp") or 0) for i, a in ags.items()}
        b = s.get("bullets") or {}
        n = int(b.get("current") or 0) if "RESIST_R" in (b.get("unlocked") or []) else 0
        for h in (h for h in fx if h["ordealType"] == "FixerRed"):
            e = self.eng.setdefault(h["id"], [0.0, self.LASER_FIRST])
            if any(a.get("passage") == h.get("passage") for a in ags.values()):
                e[0] += dt
            hit = [i for i, a in ags.items() if hp.get(i, 0) - self.hp[i] >= self.LASER_DROP and (a.get("passage") == h.get("passage") or rm.in_line(a.get("passage"), h.get("passage")))]
            if hit and e[0] >= self.LASER_FIRST - 5:
                self.wd.ctx.say(f"  红激光 t={now:.0f}（交战 {e[0]:.0f} 秒）：打中 {len(hit)} 人")
                e[1] = e[0] + self.LASER_CD
            if e[0] < e[1] - self.LASER_LEAD and float(h["hp"]) > self.SWEEP_HP:
                continue
            if float(h["hp"]) <= self.SWEEP_HP and h["id"] not in self.swept:
                self.swept.add(h["id"])
                self.wd.ctx.say(f"  红 HP {h['hp']:.0f} t={now:.0f}：防它死时转一圈的激光，子弹 {n}")
            line = [a for a in ags.values() if a.get("passage") == h.get("passage") or rm.in_line(a.get("passage"), h.get("passage"))]
            for a in sorted(line, key=lambda a: (not dusk.busy_state(a), -float(a.get("hp") or 0))):      # 手上有活的走不了，盾先给他们
                need = rm.took(a, "R", self.LASER)[0]
                if float(a.get("hp") or 0) > need or now - self.wd.bullet_t.get(("r", a["id"]), -99) < 14:
                    continue
                if n > 0 and float(a.get("hp") or 0) > need - self.SHIELD:
                    acts.append(("bullet.fire", {"type": "RESIST_R", "target": a["id"], "kind": "agent"}))
                    self.wd.bullet_t[("r", a["id"])] = now
                    n -= 1
                else:
                    self.focus.pop(a["id"], None)
                    self.sent.pop(a["id"], None)
                    self.out.add(a["id"])

    @staticmethod
    def health(a: dict) -> float:
        return min(float(a.get("hp") or 0) / (a.get("maxHp") or 1), float(a.get("sp") or 0) / (a.get("maxSp") or 1))

    def praying(self, h: dict, now: float) -> bool:
        if h.get("ordealType") != "FixerWhite":
            return False
        n = sum(float(h["hp"]) / (h.get("maxHp") or 1000) < p for p in self.PRAY_AT)
        old = self.pray.get(h["id"], (0, -99.0))
        if n > old[0]:
            self.pray[h["id"]] = old = (n, now)
        return now - old[1] < self.PRAY_S

    def late(self, h: dict, team: list[dict], now: float, cap: float | None = None) -> list[int]:
        """一起到：第一次派人去打 h 时按走路时间排好，近的晚动身。返回现在还不该动身的人。"""
        w = {a["id"]: rm.walk_s(a, h.get("passage"), self.wd.sef_of) or 0.0 for a in team if a["id"] not in self.sent}
        if h["id"] not in self.start:
            self.start[h["id"]] = (now, min(cap or self.SYNC_MAX, sorted(w.values())[int(0.8 * (len(w) - 1))] if w else 0.0))
        t0, span = self.start[h["id"]]
        return [i for i, t in w.items() if now < t0 + span - t - 1]

    def wave(self, s, ags: dict, fx: list[dict], acts, now: float) -> bool:
        """白云一圈正在扫（一轮里 ≥4 个不在白那条走廊的人掉精神）：给精神低的人上白盾。"""
        whites = {h.get("passage") for h in fx if h.get("ordealType") == "FixerWhite"}
        drop = [i for i, a in ags.items() if a.get("passage") not in whites and self.sp.get(i, 0) - float(a.get("sp") or 0) >= 3]
        self.sp = {i: float(a.get("sp") or 0) for i, a in ags.items()}
        if not whites or len(drop) < 4:
            return False
        if now - self.wave_t > 12:
            self.wave_t = now
            self.wd.ctx.say(f"  白云扫全设施 t={now:.0f}：{len(drop)} 人在掉精神，最低 {min(self.sp.values()):.0f}")
        b = s.get("bullets") or {}
        n = int(b.get("current") or 0)
        for a in sorted(ags.values(), key=lambda a: float(a.get("sp") or 0)):
            if n < 1 or "RESIST_W" not in (b.get("unlocked") or []) or a["sp"] >= self.SHIELD_SP * (a.get("maxSp") or 1):
                break
            if now - self.wd.bullet_t.get(("w", a["id"]), -99) > 15:
                acts.append(("bullet.fire", {"type": "RESIST_W", "target": a["id"], "kind": "agent"}))
                self.wd.bullet_t[("w", a["id"])] = now
                n -= 1
        return True

    def open_road(self, fx: list[dict], pool: list[dict], white: dict | None) -> bool:
        """封了白那个部门，打黑的人还过得去吗（第 9 周目第 46 天第 1 次：兔子封了赫塞德，去比纳、侯克玛的路断了，只有三四个人打黑，它把 CENSORED 放了出来）。"""
        blk = next((h for h in fx if h["ordealType"] == "FixerBlack"), None)
        d = self.rb.dept(white) if white else None
        if blk is None or d is None or self.rb.state in ("on", "over"):
            return True
        shut = {p for p, x in self.wd.sef_of.items() if midnight.in_depts(x, (d,))}
        ok = sum(swing(a, blk) for a in pool if not self.blocked(a, blk, shut))
        return blk.get("passage") not in shut and ok >= 0.7 * sum(swing(a, blk) for a in pool)

    def blocked(self, a: dict, h: dict, shut: set) -> bool:
        return bool(shut) and (a.get("passage") in shut or midnight.cut_off(a.get("passage"), a.get("x"), h.get("passage"), shut, self.wd.sef_of))

    def pick(self, h: dict, pool: list[dict], n: int, everyone: bool = False) -> list[int]:
        """打 h 的人：在打它的留着；其余按走路时间截一刀，让"最远的人走到 + 到齐后打死"最短（一起到，late）。"""
        ok = [a for a in pool if swing(a, h) >= self.MIN_DPS and self.focus.get(a["id"]) in (None, h["id"])]      # 别在两个目标之间来回跑
        mine = {a["id"] for a in ok if self.focus.get(a["id"]) == h["id"]}
        if h.get("ordealType") == "FixerRed":
            tough = [a for a in ok if a["id"] in mine or not self.frail(a)]
            ok = tough if sum(swing(a, h) for a in tough) >= self.SECOND_DPS else \
                [a for a in ok if a["id"] in mine or float(a.get("hp") or 0) > rm.took(a, "R", self.LASER)[0] - self.SHIELD]      # 上红盾扛得住的也行
        walk = {a["id"]: rm.walk_s(a, h.get("passage"), self.wd.sef_of) for a in ok}
        ok = [a for a in ok if walk[a["id"]] is not None and (walk[a["id"]] <= self.FAR_S or a["id"] in mine)]
        pw = {a["id"]: swing(a, h) for a in ok}

        def team(t):
            c = [a["id"] for a in ok if walk[a["id"]] <= t or a["id"] in mine]
            return sorted(c, key=lambda i: (i not in mine, -pw[i], i))[:n]
        if everyone:
            return team(999.0)
        cuts = sorted({round(walk[a["id"]], 1) + 0.1 for a in ok})
        best = min(((t + float(h["hp"]) / max(0.1, self.HIT * sum(pw[i] for i in team(t))), t) for t in cuts), default=None)
        return team(best[1]) if best else []

    # 第 47 天（HP、精神减半，L4 槽满后不回血，每次槽满全员回满）：第 9 周目第 1 次分两队打黑和白，零散到的三五个人站在黑面前，
    # 它的范围技（4 格内黑 20–25 + 5×4–5 + 5–7）一下掉一半，两下就死。改成全员打一个、黑先；扛不住下一下的先上同色盾，没盾就走；
    # 人残了就全体躲开做工作，推满槽回满再打下一个。
    WEAK_TEAMS = (40,)
    WEAK_SYNC = 25.0
    NEED = {"FixerBlack": ("B", 48.0), "FixerWhite": ("W", 30.0), "FixerRed": ("R", 60.0), "FixerPale": ("P", 45.0)}
    READY_GO, READY_STOP = 0.75, 0.5
    REGROUP_MAX = 240.0

    def margin(self, a: dict, h: dict) -> float:
        """挨完下一下范围技还剩多少（HP、精神里少的）。远程只挨零星的。"""
        t, d = self.NEED[h["ordealType"]]
        if h["ordealType"] == "FixerBlack" and float((a.get("combat") or {}).get("weaponRange") or 0) >= 10:
            d /= 3
        x, y = rm.took(a, t, d)
        return min(float(a.get("hp") or 0) - x if x else 99.0, float(a.get("sp") or 0) - y if y else 99.0)

    def weak_guard(self, s, ags: dict, fx: list[dict], acts, taken, hpass: set, now: float) -> None:
        """正在打的人扛不住下一下：先上盾，没盾就撤。"""
        b = s.get("bullets") or {}
        n, types = int(b.get("current") or 0), set(b.get("unlocked") or [])
        hs = {h["id"]: h for h in fx}
        for i in sorted((i for i, t in self.focus.items() if t in hs and i in ags), key=lambda i: self.margin(ags[i], hs[self.focus[i]])):
            h, a = hs[self.focus[i]], ags[i]
            m = self.margin(a, h)
            if a.get("passage") != h.get("passage") or m > 0:
                continue
            t = self.NEED[h["ordealType"]][0]
            key = ("s" + t, i)
            if now - self.wd.bullet_t.get(key, -99) < 10 and m > -self.SHIELD:
                continue
            if n > 0 and "RESIST_" + t in types and m > -self.SHIELD * 0.6:
                acts.append(("bullet.fire", {"type": "RESIST_" + t, "target": i, "kind": "agent"}))
                self.wd.bullet_t[key] = now
                n -= 1
                continue
            self.out.add(i)
            self.sent.pop(i, None)
            self.focus.pop(i)
            self.wd._go(acts, taken, a, self.shelter(a, fx, hpass), "FIXER-OUT")
            taken.add(i)

    def fit_share(self, ags: dict) -> float:
        """能打的人现在的平均健康度。"""
        v = [self.health(a) for a in ags.values() if (a.get("level") or 1) >= 5]
        return sum(v) / len(v) if v else 0.0

    def regroup_due(self, s, ags: dict, fx: list[dict], now: float) -> bool:
        """要不要先躲开回满：打完一个、人残了就回；回满（槽满）之后再上。正在打、眼看要打死的接着打。"""
        if not no_recover(s) or not fx:
            return False
        f = self.fit_share(ags)
        if self.regroup:
            if now - self.rg_t > self.REGROUP_MAX:      # 推不动槽：不等了，60 秒内不再躲
                self.rg_t = now + 60
                return False
            return f < self.READY_GO
        if now < self.rg_t:
            return False
        h = fx[0]
        near = sum(swing(ags[i], h) for i, t in self.focus.items() if t == h["id"] and i in ags and ags[i].get("passage") == h.get("passage"))
        if near and float(h["hp"]) / (self.HIT * near) < 10:
            return False
        return f < (self.READY_STOP if near else self.READY_GO - 0.1)

    def frail(self, a: dict) -> bool:
        """挨一发红的激光就死。"""
        return float(a.get("hp") or 0) <= rm.took(a, "R", self.LASER)[0]

    def rest_room(self, a: dict, fx: list[dict], hpass: set) -> str | None:
        """回血的主房间（全速）：没有调律者、不在红的同一高度，走路最近且不穿过调律者的走廊。没有就进收容室。"""
        red = [h.get("passage") for h in fx if h.get("ordealType") == "FixerRed"]
        out = [h.get("passage") for h in (getattr(self.wd, "last", None) or {}).get("hostiles") or [] if h.get("kind") in ("creature", "ordeal", "child") and (h.get("hp") or 0) > 0
               and "@creature" not in str(h.get("passage"))]
        hot = {self.wd.sef_of.get(p) for p in [*hpass, *out]} | ({d for d in self.wd.sef_of.values() if midnight.in_depts(d, self.rb.rab)} if self.rb.busy else set())
        hpass = hpass | set(out)            # 部门里有敌人就不回血（第 9 周目第 46 天第 1 次：十几个人在侯克玛主房间等了 60 秒，一点没回）
        rooms = [r for r in self.wd.main_room.values() if r and r not in hpass and self.wd.sef_of.get(r) not in hot and not any(rm.in_line(r, p) for p in red)]
        if a.get("passage") in rooms:
            return a["passage"]
        last = (self.wd.go_t.get(a["id"]) or (None,))[0]
        if last in rooms:
            return last
        ts = {r: rm.walk_s(a, r, self.wd.sef_of, frozenset(hpass - {a.get("passage")})) for r in rooms}
        return min((r for r in rooms if ts[r] is not None), key=lambda r: (ts[r], r), default=None) or self.shelter(a, fx, hpass)

    def shelter(self, a: dict, fx: list[dict], hpass: set) -> str | None:
        """撤退、躲藏的收容室：不在红的同一高度，走路最近。"""
        red = [h.get("passage") for h in fx if h.get("ordealType") == "FixerRed"]
        if not red:
            return self.wd._safe_room(a, hpass)
        risky = self.wd.risky((self.wd.last or {}).get("creatures") or [], self.wd.cell_of)
        rooms = [r for rs in self.wd.iso.values() for r in rs if r not in hpass and r not in risky and not any(rm.in_line(r, p) for p in red)]
        if a.get("passage") in rooms:
            return a["passage"]
        last = (self.wd.go_t.get(a["id"]) or (None,))[0]
        if last in rooms:
            return last
        ts = {r: rm.walk_s(a, r, self.wd.sef_of, frozenset(hpass - {a.get("passage")})) for r in rooms}
        return min((r for r in rooms if ts[r] is not None), key=lambda r: (ts[r], r), default=None) or self.wd._safe_room(a, hpass)

    def leave(self, a: dict, avoid: set) -> str | None:
        """兔子部门外最近的收容室。"""
        inside = self.rb.state == "on" and a.get("passage") in self.rb.area()        # 兔子在场时出不去（走到边上被传回来）：躲进里面的收容室，不挨打
        rooms = [r for rs in self.wd.iso.values() for r in rs if (r in self.rb.area() if inside else r not in avoid)]
        last = (self.wd.go_t.get(a["id"]) or (None,))[0]
        if last in rooms:
            return last
        ts = {r: rm.walk_s(a, r, self.wd.sef_of) for r in rooms}
        return min((r for r in rooms if ts[r] is not None), key=lambda r: (ts[r], r), default=None)

    EVADE_WALK = 45.0

    def evade(self, s, agents, hostiles, acts) -> set:
        """躲：只管白云的盾，返回调律者所在的走廊。"""
        fx, now = fixers(hostiles), float(s.get("playTime") or 0)
        for h in fx:
            if h["id"] not in self.met:
                self.met[h["id"]] = now
                self.wd.ctx.say(f"  调律者 {h['ordealType']}#{h['id']} t={now:.0f} @{h.get('passage')} HP {h.get('hp')}：不打，躲进收容室做工作")
        self.focus.clear()
        self.sent.clear()
        self.wave(s, {a["id"]: a for a in agents if rm.alive(a)}, fx, acts, now)
        return ({h.get("passage") for h in [*fx, claw(hostiles) or {}]} - {None}) - set(s.get("shut") or ())

    def reachable(self, agents, M: dict, hpass: set, cell_of: dict, cap: float | None = None) -> dict:
        """成功率表里只留走得到的：已经站在那间收容室里，或者路上不穿过调律者的走廊、不太远。"""
        out = {}
        for a in agents:
            row = M.get(str(a["id"])) if a.get("state") == "IDLE" else None
            if not isinstance(row, dict):
                continue
            keep = {}
            for c, ps in row.items():
                cell = cell_of.get(int(c))
                w = None if cell is None else 0.0 if a.get("passage") == cell else rm.walk_s(a, cell, self.wd.sef_of, frozenset(hpass - {a.get("passage")}))
                if w is not None and w <= (cap or self.EVADE_WALK):
                    keep[c] = ps
            out[str(a["id"])] = keep
        return out

    def hide_idle(self, agents, hostiles, acts, taken, hpass: set) -> None:
        for a in agents:
            if a["id"] not in taken and rm.alive(a) and not dusk.busy_state(a) and "@creature" not in str(a.get("passage")):
                self.wd._go(acts, taken, a, self.shelter(a, fixers(hostiles), hpass), "EVADE-HIDE")

    def step(self, s, agents, hostiles, acts, taken) -> set:
        """返回调律者所在的部门（今天的日常派工避开）。"""
        wd, now = self.wd, float(s.get("playTime") or 0)
        aleph = {h.get("passage") for h in alephs(hostiles)}
        soft, blk = weak(s), no_recover(s)
        self.rb._load()
        if self.rb.state == "on" and not self.rb.t:
            self.rb.t = now
        fx = sorted(fixers(hostiles), key=lambda h: (h.get("passage") in aleph, self.ORDER.index(h["ordealType"]), h["hp"], h["id"]))
        hpass = {h.get("passage") for h in fx} - {None}
        for h in fx:
            if h["id"] not in self.met:
                self.met[h["id"]] = now
                wd.ctx.say(f"  调律者 {h['ordealType']}#{h['id']} t={now:.0f} @{h.get('passage')} HP {h['hp']} 防御 {h.get('defense')}")
        ags = {a["id"]: a for a in agents if rm.alive(a)}
        self.out = {i for i in self.out if i in ags and self.health(ags[i]) < self.BACK}
        ids = {h["id"] for h in fx}
        self.focus = {i: t for i, t in self.focus.items() if i in ags and t in ids}
        burn = fire(hostiles)
        if burn:                        # 炎雀的走廊：人撤出，不打里面的目标
            hpass |= burn
            for i, a in ags.items():
                if a.get("passage") in burn and not dusk.busy_state(a):
                    self.focus.pop(i, None)
                    self.sent.pop(i, None)
                    wd._go(acts, taken, a, self.rest_room(a, fx, hpass), "FIRE-OUT")
                    taken.add(i)
            bad = {h["id"] for h in fx if h.get("passage") in burn}
            for i in [i for i, t in self.focus.items() if t in bad]:
                self.focus.pop(i)
                self.sent.pop(i, None)
            fx = [h for h in fx if h["id"] not in bad]
        self.laser(s, ags, fx, acts, now)
        for i, a in ags.items():
            if not soft and i not in self.out and i in self.focus and self.health(a) < self.OUT:
                self.out.add(i)
                self.sent.pop(i, None)
                self.focus.pop(i)
                wd._go(acts, taken, a, self.rest_room(a, fx, hpass), "FIXER-OUT")
                taken.add(i)
        if soft:
            self.weak_guard(s, ags, fx, acts, taken, hpass, now)
            rg = self.regroup_due(s, ags, fx, now)
            if rg != self.regroup:
                self.regroup = rg
                self.rg_t = now if rg else self.rg_t
                wd.ctx.say(f"  调律者 t={now:.0f}：" + (f"人残了（平均 {self.fit_share(ags):.0%}），先躲开做工作，推满槽全员回满" if rg else "人回满了，接着打"))
                self.start.clear()
            if rg:
                self.focus.clear()
                self.sent.clear()
        lv0 = fight_level(agents)
        pool = [] if self.regroup else [a for i, a in ags.items() if i not in self.out and not dusk.busy_state(a) and "CANNOT" not in str(a.get("state")).upper()
                and (i not in taken or i in self.focus) and (a.get("level") or 1) >= lv0 and (i in self.focus or (self.health(a) >= self.BACK - 0.15 if not blk else bool(fx) and self.margin(a, fx[0]) > 0))]
        self.wave(s, ags, fx, acts, now)
        used: set = set()
        dusk4 = len(fx) >= 3
        white = next((h for h in fx if h["ordealType"] == "FixerWhite"), None)
        shut: set = set()
        if (dusk4 and self.rb.USE and self.open_road(fx, pool, white) or self.rb.busy) and white:
            self.rb.run(s, ags, white, now, "白调律者")
            shut = self.rb.area()
        elif self.rb.state == "on":     # 白死了，兔子还没走
            self.rb.run(s, ags, fx[0] if fx else {}, now, "白调律者")
            shut = self.rb.area()
        elif not white:
            self.rb.reset_wait()
        if shut:
            for i, a in ags.items():
                if a.get("passage") in shut and "@creature" not in str(a.get("passage")) and not dusk.busy_state(a) and (i not in taken or i in self.focus):
                    self.focus.pop(i, None)
                    self.sent.pop(i, None)
                    wd._go(acts, taken, a, self.leave(a, shut | hpass), "FIXER-RABBIT-EVAC")
                    taken.add(i)
            self.focus = {i: x for i, x in self.focus.items() if not any(h["id"] == x and h.get("passage") in shut for h in fx)}
            pool = [a for a in pool if a["id"] not in taken or a["id"] in self.focus]
            fx = [h for h in fx if h.get("passage") not in shut]
            dusk4 = bool(fx)
        on = {t: sum(1 for x in self.focus.values() if x == t) for t in ids}
        order = sorted(fx, key=lambda h: (h.get("passage") in aleph, -(on[h["id"]] >= 3), self.ORDER.index(h["ordealType"]), h["hp"], h["id"])) if dusk4 else fx
        for k, (h, n) in enumerate(zip(order if not self.regroup else [], self.WEAK_TEAMS if soft else self.DUSK_TEAMS if dusk4 else self.TEAMS)):
            if not h.get("passage"):    # 在电梯里：打它的人等着，别改派去打下一个、它一出来又叫回来（第 9 周目第 46 天：红的队来回跑了 90 秒）
                mine = {i for i, t in self.focus.items() if t == h["id"]}
                used |= mine
                taken.update(mine)
                continue
            if dusk4 or soft:           # 只留一个目标：别处的人放开，都来这儿
                self.focus = {i: t for i, t in self.focus.items() if t == h["id"]}
            if h["ordealType"] == "FixerRed" and not soft:
                n = min(n, self.RED_TEAM)
            team = self.pick(h, [a for a in pool if a["id"] not in used and not self.blocked(a, h, shut)], n, soft)
            if k and sum(swing(ags[i], h) for i in team) < self.SECOND_DPS and not any(self.focus.get(i) == h["id"] for i in team):
                continue
            going = any(ags[i].get("passage") == h.get("passage") and i in self.sent for i in team)
            if not going and len(self.out) >= 3 and sum(swing(ags[i], h) for i in team) < self.GO_DPS:
                continue                # 人还没回够：一起等，别零散送
            used |= set(team)
            late = self.late(h, [ags[i] for i in team], now, self.WEAK_SYNC if soft else None)
            if late:                # 近的先别动身
                for i in late:
                    self.focus[i] = h["id"]
                taken.update(late)
                team = [i for i in team if i not in late]
            if self.praying(h, now):
                for i in team:
                    if self.sent.pop(i, None) is not None:      # 停手就行，不用走远（走回来又是一个一个到）
                        wd.go_t.pop(i, None)
                        if ags[i].get("passage"):
                            acts.append(("agent.move", {"agent": i, "passage": ags[i]["passage"]}))
                            wd.ctx.log(f"FIXER-PRAY a{i} 停手")
                taken.update(team)
                continue
            new = [i for i in team if self.focus.get(i) != h["id"] or i not in self.sent or now - self.sent.get(i, -99) > self.RESEND_S and "SUPPRESS" not in str(ags[i].get("state"))]
            for i in team:
                self.focus[i] = h["id"]
            if new:
                acts.append(("agent.suppress", {"agents": new, "target": h["id"], "kind": "ordeal"}))
                wd.ctx.log(f"FIXER {h['ordealType']}#{h['id']} hp={h['hp']} @{h.get('passage')} <- {new} 估计 {sum(swing(ags[i], h) for i in team):.0f}/秒")
                for i in new:
                    self.sent[i] = now
                    wd.t_wall[i] = time.time()
                    wd.go_t.pop(i, None)
            taken.update(team)
        sefs = {wd.sef_of.get(p) for p in hpass} - {None}
        if self.rb.busy:
            sefs |= {d for d in wd.sef_of.values() if midnight.in_depts(d, self.rb.rab)}
        red = [h.get("passage") for h in fx if h["ordealType"] == "FixerRed"]
        for i, a in ags.items():        # 打不动的、在它部门里闲着的躲进收容室；残血的离开红的那一层
            if i in taken or i in used or dusk.busy_state(a):
                continue
            cell = "@creature" in str(a.get("passage"))
            if not blk and (i in self.out or self.health(a) < self.BACK):         # 回血去主房间
                self.out.add(i)
                wd._go(acts, taken, a, self.rest_room(a, fx, hpass), "FIXER-REST")
                taken.add(i)
                continue
            if (wd.sef_of.get(a.get("passage")) in sefs or blk and i in self.out) and not cell or red and self.frail(a) and any(rm.in_line(a.get("passage"), p) for p in red):
                wd._go(acts, taken, a, self.shelter(a, fx, hpass), "FIXER-HIDE")
                taken.add(i)
        return sefs


class Claw:
    """白色午夜「爪」（3000 HP，四抗 0.4，ALEPH）。它每挨 120 伤害就停下回 150 HP（8–10 秒）；胶囊、回血期间挨 >200 就趴 10–12 秒。
    橙色冲刺（横向走廊）红 100、蓝色黑 25–35（最多 8 人）、HP ≤25% 时苍 60–85（6 人）。收容室里、工作中的人不会被蓝、苍挑中。
    兔子先上：一出现就清空它所在的部门、叫四队（扣当前能源 25%，一天一次），其余人在收容室等；兔子没了人再上。
    它用蓝色瞬移离开那个部门后兔子打不到，自己离场。
    大招（第 3 次死 7 人）：HP 从上往下跨过 25% 就马上放（冷却中也放），引导 6–9 秒、无敌，然后瞬移打 6 个不在收容室、不在工作的人（苍 60–85，苍抗 1.5 满血也死）。
    一到线全员进收容室，来不及的上苍盾；它放完回 150 HP 或过了 ULT_S 秒再出来。"""
    ULT_AT, ULT_S, ULT_WARN = 0.25, 26.0, 5.0
    NEED = (("R", 100.0), ("B", 35.0))
    MIN_DPS = 20.0
    RETURN = 0.8
    TEAM = 40
    SYNC_MAX = 45.0
    ULT_PHASES = ("CAPSULE_ALL", "SKILL_ALL")
    STUN_S = 8.0                # 趴 10–12 秒：过了这么久还打不死就先进收容室，它一站起来（HP ≤25%）就放大招
    LIST = "OrdealManager.instance.ordealCreatureList"

    def __init__(self, wd, rabbits: "Rabbits | None" = None):
        self.wd, self.out, self.sent, self.said = wd, set(), {}, False
        self.rb = rabbits or Rabbits(wd)
        self.rate = 50.0            # 估计的实际输出
        self.hp, self.ult = None, None      # 上一轮 HP、这次大招开始的时间
        self.idx, self.ph, self.ph_t = None, None, 0.0
        self.start: dict = {}

    def phase(self, h: dict, now: float) -> str | None:
        """它现在的阶段（FixerClaw._phase，只读）：屏幕上看得见的动作（胶囊颜色、趴下）。读不到返回 None。"""
        c, p = getattr(self.wd, "c", None), None
        try:
            if self.idx is None:
                self.idx = next(i for i in range(60) if c.call("reflect.get", path=f"{self.LIST}[{i}].instanceId", depth=0) == h["id"])
            p = str(c.call("reflect.get", path=f"{self.LIST}[{self.idx}].script._phase", depth=0))
        except (GameError, StopIteration, AttributeError):
            pass
        if p != self.ph:
            self.wd.ctx.log(f"CLAW {self.ph} -> {p} t={now:.1f} hp={h.get('hp')} @{h.get('passage')}")
            self.ph, self.ph_t = p, now
        return p

    def ulting(self, h: dict, now: float) -> bool:
        hp, mx, old = float(h["hp"]), float(h.get("maxHp") or 3000), self.hp
        self.hp = hp
        p = self.phase(h, now)
        if p is not None:
            low = hp <= self.ULT_AT * mx
            hot = p in self.ULT_PHASES or low and p == "GROGGY" and now - self.ph_t > self.STUN_S and hp > 5 * self.rate
            if hot and self.ult is None:
                self.ult = now
                self.wd.ctx.say(f"  爪大招 t={now:.0f} HP {hp:.0f} {p}：全员进收容室")
            elif not hot and self.ult is not None:
                self.ult = None
                self.sent.clear()
            return hot
        if self.ult is None and hp <= self.ULT_AT * mx and (old is None or old > self.ULT_AT * mx):
            self.ult = now
            self.wd.ctx.say(f"  爪大招 t={now:.0f} HP {hp:.0f}：全员进收容室")
        elif self.ult is not None and (now - self.ult > self.ULT_S or old is not None and hp - old >= 100):
            self.ult = None
            self.sent.clear()
        return self.ult is not None

    def hide(self, s, ags: dict, h: dict, acts, taken, now: float) -> None:
        b = s.get("bullets") or {}
        n = int(b.get("current") or 0) if "RESIST_P" in (b.get("unlocked") or []) else 0
        self.sent.clear()
        for i, a in sorted(ags.items(), key=lambda x: -float(x[1].get("hp") or 0)):
            if "@creature" in str(a.get("passage")) or dusk.busy_state(a) and "SUPPRESS" not in str(a.get("state")):
                taken.add(i)
                continue
            self.wd._go(acts, taken, a, self.wd._safe_room(a, {h.get("passage")}), "CLAW-ULT-HIDE")
            taken.add(i)
            if n > 0 and now - self.ult >= self.ULT_WARN and now - self.wd.bullet_t.get(("p", i), -99) > 14:
                acts.append(("bullet.fire", {"type": "RESIST_P", "target": i, "kind": "agent"}))
                self.wd.bullet_t[("p", i)] = now
                n -= 1

    def fit(self, a: dict) -> bool:
        return all(float(a.get("hp") or 0) > rm.took(a, t, d)[0] + 1 and float(a.get("sp") or 0) > rm.took(a, t, d)[1] + 1 for t, d in self.NEED)

    def step(self, s, agents, hostiles, acts, taken) -> None:
        h = claw(hostiles)
        if h is None:
            return
        now = float(s.get("playTime") or 0)
        ags = {a["id"]: a for a in agents if rm.alive(a)}
        if self.rb.run(s, ags, h, now, "爪"):
            avoid = {h.get("passage")} | self.rb.area()
            for i, a in ags.items():
                if i in taken or dusk.busy_state(a):
                    continue
                if "@creature" not in str(a.get("passage")):
                    rooms = [r for rs in self.wd.iso.values() for r in rs if r not in avoid] or [r for rs in self.wd.iso.values() for r in rs]
                    ts = {r: rm.walk_s(a, r, self.wd.sef_of) for r in rooms}
                    last = (self.wd.go_t.get(i) or (None,))[0]
                    dest = last if last in rooms else min((r for r in rooms if ts[r] is not None), key=lambda r: (ts[r], r), default=None)
                    self.wd._go(acts, taken, a, dest, "CLAW-HIDE")
                taken.add(i)
            return
        if self.ulting(h, now):
            self.hide(s, ags, h, acts, taken, now)
            return
        for i, a in ags.items():
            if i in self.out and a.get("hp", 0) >= self.RETURN * (a.get("maxHp") or 1) and a.get("sp", 0) >= self.RETURN * (a.get("maxSp") or 1):
                self.out.discard(i)
        lv0 = fight_level(agents)
        c = sorted((a for a in ags.values() if a["id"] not in taken and (a.get("level") or 1) >= lv0 and swing(a, h) >= 0.5), key=lambda a: -swing(a, h))
        go = [a["id"] for a in c if a["id"] not in self.out and self.fit(a)][:self.TEAM]
        self.rate = sum(swing(ags[i], h) for i in go if ags[i].get("passage") == h.get("passage")) * Fixers.HIT
        if not self.said:
            self.said = True
            est = sum(swing(ags[i], h) for i in go) * rm.CONTACT
            self.wd.ctx.say(f"  白色午夜「爪」t={now:.0f} @{h.get('passage')} HP {h.get('hp')}：{len(go)} 人打，估计 {est:.0f}/秒"
                            + ("" if est >= self.MIN_DPS else "（不够压过它的回血，多半打不死）"))
        for a in ags.values():
            if a["id"] not in go and a["id"] not in taken and not dusk.busy_state(a):
                if a.get("passage") == h.get("passage"):
                    self.out.add(a["id"])
                self.wd._go(acts, taken, a, self.wd._heal_room(a, {h.get("passage")}) if a["id"] in self.out else self.wd._safe_room(a, {h.get("passage")}), "CLAW-OUT")
                taken.add(a["id"])
        wait = set(Fixers.late(self, h, [ags[i] for i in go], now))       # 第一波一起到
        new = [i for i in go if i not in wait and now - self.sent.get(i, -99) > 6]
        if new:
            acts.append(("agent.suppress", {"agents": new, "target": h["id"], "kind": "ordeal"}))
            for i in new:
                self.sent[i] = now
                self.wd.t_wall[i] = time.time()
        taken.update(go)


ALEPH_OFF_DAYS = (46, 47)           # 这两天死人丢的 E.G.O 会写盘；第 48 天之后的结果不写盘（第 8 周目不进第 49 天）
BANK_LOB = 2                        # 第 46、47 天留给下一天补人的 LOB


def keep_aleph(day) -> bool:
    """今天 ALEPH 装备留在仓库不穿：903（同时拥有 8 件）和第 9 周目要用。"""
    return schedule.ACTIVE_RUN == 8 and int(day or 0) in ALEPH_OFF_DAYS


def stop_at_result(day) -> bool:
    """计划到今天为止：停在结算窗口，不点下一天。第 49 天早上缺比纳、侯克玛核心必走坏结局。"""
    return int(day or 0) >= 46 and int(day or 0) != 50 and schedule.day(int(day) + 1) is None


START_REASON = "day {}: Kether day cannot be skipped or restarted as a normal day; WAW+ armor stock is short after the day-45 losses (plan.md 12.22)"


CREDIT_SHOTS = 4
ENDING = ("credits", "ending", "title", "scene", "loading")


def finished(ctx, day, timeout: float = 60.0) -> bool:
    """第 50 天工作日自己结束：能源满 -> MoveToCredit，没有结算画面。"""
    if int(day or 0) != 50:
        return False
    end = time.time() + timeout
    while time.time() < end:
        ph = str(ctx.phase())
        if ph.startswith(("credits", "ending")) or "Ending" in ph:
            return True
        if ph.startswith(("prepare", "result")) or ph == "manage.all_dead":
            return False
        time.sleep(1)
    return False


def credits(ctx, timeout: float = 300.0) -> str:
    """看完/跳过片尾，回到标题。返回最后的 phase。"""
    end = time.time() + timeout
    ph = str(ctx.phase())
    if ph.startswith("credits"):      # 跳过之前留证据
        for i in range(CREDIT_SHOTS):
            time.sleep(5)
            ctx.try_call("screenshot", path=str(Path(LOG_DIR).resolve() / f"credits-{i + 1}.png"))
        time.sleep(1)
        ph = str(ctx.phase())
    while time.time() < end and ph != "title":
        if ph.startswith("credits"):
            ctx.try_call("credits.skip")
        elif ph.startswith("story.dialogue"):
            ctx.try_call("story.skipall")
        time.sleep(2)
        ph = str(ctx.phase())
    return ph
