"""霍德 10「我只是想当一个好人」：一天镇压 4 种不同的异想体（plan.md 9.3）。

规则（Mission.cs OnCreatureSuppressed）：只数 HP 打到 0 的异想体本体，考验单位、子单位不算；同一只只数一次；每天开工清零。
打法（plan.md 9.3）：能源满后停掉日常派工，一次只放一只：
1. 没有敌对单位（考验单位、能打的出逃者）在场、击杀队状态够好时，挑 knowledge.HOD10 里今天还没打死过的下一只（order 小的先）；
2. 派人对它做"掉计数器概率最高、死亡/恐慌风险可接受"的工作（provoke_pick），直到计数器归零出逃；
3. 出逃后由固定的 4 人击杀队（kill_team）去打（workday.fighters_for 的 only 参数），HP 打到 0 算一种；
4. 打完看任务计数，再放下一只。目标用完还不够 4 种就交给模型（Workday 返回 stuck）。
按武器挑人的目标（knowledge.HOD10 的 by_weapon）：部署时 loadout 把对它最有效的武器配给它的击杀队，工作日按 weapon_eff 挑人。
小红帽雇佣兵（第 28 天，HOD10 self_escape）：不逼，别的异想体每出逃一次它的计数器 −1，第 3 只普通目标出逃时它跟着出来；
它的击杀队是穿 WAW 护甲的 L5（team_armor/team_level/team_size），和普通击杀队分开（teams），两只同时在外时各打各的；
逼下一只之前，若它计数器只剩 1（released_next），两队都要就绪。
纯函数不访问游戏，tests/test_play.py 覆盖。
"""
from __future__ import annotations

from .. import knowledge as kb
from ..realtime import est_prob
from . import workvalue as wv
from .common import RISK, grade_of

MISSION = 10
# 同一套"逼出逃 + 击杀队"也做格布拉 14「受难的目的 I」（Mission.cs SUPPRESS_CREATURE：isGlobal，无失败条件，≤HE 的异想体本体
# HP 打到 0 算一次，可重复同一只；核心日不计数）。repeat：同一只打死后回收容室可以再逼；max_risk：目标风险上限。
# 格布拉 15「受难的目的 II」：同样的 SUPPRESS_CREATURE，只数风险 = WAW 的本体（min_risk/max_risk）。第 6 周目设施里唯一能逼出逃、
# 又打得动的 WAW 是次元衍射变体（knowledge.HOD10[100055]：结果差掉 1；出逃 600 HP、免疫红、怕白，只打身边 1 内的人 ->
# 白伤远程武器、穿 WAW 护甲的 L5 击杀队）。梦中的洋流只有自律 1 或恐慌才掉计数器（霍德核心后新人属性 3 级），逼不出来。
MISSIONS = {10: {"goal": 4, "repeat": False, "name": "霍德 10"},
            14: {"goal": 5, "repeat": True, "max_risk": "HE", "name": "格布拉 14"},
            15: {"goal": 5, "repeat": True, "min_risk": "WAW", "max_risk": "WAW", "name": "格布拉 15"},
            # 格布拉 703「向我证明你的本事」（第 7 周目）：SUPPRESS_CREATURE_BY_KIND + CREATURE_LEVEL 5（resources.assets 任务 XML），
            # isGlobal、没有失败条件；同一只只算一次（checkedObjects）。目标 = knowledge.HOD10 里的三只 ALEPH，一次只放一只，
            # 所以击杀队可以重叠（shared_teams：teams 不把按武器的队员从普通队里排除）。
            703: {"goal": 3, "repeat": False, "min_risk": "ALEPH", "max_risk": "ALEPH", "shared_teams": True, "front": True, "name": "格布拉 703"}}
TEAM_SIZE = 4
# 逼出逃的工作：死亡概率上限；恐慌按最高属性（W/P 恐慌是自杀/开收容室，不能冒；R/B 可以多冒一点，恐慌还会让宇宙碎片掉计数器）
PROVOKE_LIMITS = {"death": 0.03, "panic": {"W": 0.03, "P": 0.03, "R": 0.12, "B": 0.25, None: 0.03}}
# 击杀队出击前的状态：至少 3 人 HP、SP 都 ≥ 这个比例
READY_HP = 0.6
READY_SP = 0.6
# 出逃后这么多游戏秒还没打死：放弃这只（补做日照常收工；任务日交给模型）
FIGHT_TIMEOUT = 240


# 这些任务日不补做霍德 10：104 黄昏日逼出逃会和熔毁 6–8 的黄昏叠在一起（第 32 天稻草人凑齐 4 种，补做差点在 104 当天启用，
# 还把霍斯、塔西亚的 WAW 武器换成了打白雪公主的 HE 武器）
NO_MAKEUP_ON = (104,)


def active(mission_list: list[dict], plan_missions: tuple, creatures: list[dict] | None = None,
           mission_day: bool = False, day_mission: int | None = None, mission: int = MISSION) -> bool:
    """今天要做这个任务（霍德 10 / 格布拉 14）：计划的任务或补做任务里有它，而且它还在进行中。
    补做日（不是计划的任务日）还要设施里的目标够：霍德 10 要种类够（creatures 给出时，self_escape 的小红帽雇佣兵也算一种）；
    不够时逼出逃只是白冒风险、又占掉加班（第 22 天只有 3 种，补做日照样逼了出逃）。格布拉 14 可重复，有 1 只目标就行。
    任务日照常启用，目标用完由 Workday 报 stuck。"""
    if mission not in plan_missions:
        return False
    # 104 当天不补；第 6 周目第 23–35 天的核心日带着 104 兜底，104 已完成（不在进行中）时照常补做
    if day_mission in NO_MAKEUP_ON and any(m.get("id") == day_mission and m.get("state") == "inProgress" for m in mission_list):
        return False
    if not any(m.get("id") == mission and m.get("state") == "inProgress" for m in mission_list):
        return False
    if mission_day or creatures is None:
        return True
    cur, goal, _ = progress(mission_list, mission)
    if MISSIONS[mission]["repeat"]:
        return bool(targets(creatures, set(), mission))
    kinds = {x.get("metaId") for x in creatures if x.get("metaId") in kb.HOD10 and risk_ok(x, mission)}   # 703 只数 ALEPH
    return len(kinds) >= goal - cur


def pick_mission(mission_list: list[dict], plan_missions: tuple, creatures: list[dict] | None = None,
                 day_mission: int | None = None) -> int | None:
    """今天用逼出逃打法做哪个任务：霍德 10 优先，其次格布拉 14、15；都不做返回 None。"""
    for m in MISSIONS:
        if active(mission_list, plan_missions, creatures, mission_day=day_mission == m, day_mission=day_mission, mission=m):
            return m
    return None


def progress(mission_list: list[dict], mission: int = MISSION) -> tuple[int, int, bool]:
    """(current, goal, cleared)。"""
    g0 = MISSIONS[mission]["goal"]
    for m in mission_list:
        if m.get("id") == mission:
            sc = m.get("success") or {}
            return int(sc.get("current") or 0), int(sc.get("goal") or g0), m.get("state") == "cleared" or bool(m.get("isCleared"))
    return 0, g0, False


# 一次挥击真正打出的伤害条目（decompiled/Assembly-CSharp/*Weapon.cs 的 OnAttackStart）。武器表里列几条伤害不等于一下全打出：默认脚本
# （EquipmentScriptBase）只用 damageInfos[0]；这里列出不按默认走的，值 = 每条伤害平均每次挥击出现几次。
# CENSORED 90% 只打最后两条（黑 7–11）、10% 打前三条：平均每挥约 23，不是把五条加起来的 85.5。
SWING_HITS = {200056: (.1, .1, .1, .9, .9), 200037: (.5, .5), 200050: (.5, .5), 200055: (.5, .5), 200032: (.5, .5, 0),
              200065: (.85, .15, .15, .15), 200043: (1, 1), 200045: (1, 1), 200048: (1, 2.7), 200059: (1, 2),
              200104: (.9, .1, .1, .1, .1, .1), 200058: (1, 1, 1), 200019: (3, .4, .4, .4), 200038: (1, 1, 1, 1),
              # 正义裁决者（LongBirdWeapon）：60% 五下小的，40% 三下 + 七下；凝视、粉碎机、熊熊抱也是一挥多段（只按一段算时闲置在仓库里）
              200035: (3, .4, .4, .4, 2.8), 200049: (9,), 200011: (6,), 200002: (2,)}
SWING_MUL = {200006: 1.3}         # 谐奏放射器（SingingMachineWeapon）：每挥扣自己 10% 当前 HP，伤害 ×1.3
# 实测挥击间隔（第 7、8 周目 trace，combat.weaponCooldown 的起点差的中位数，各 ≥40 次）。没有实测的按 表值 × SWING_SPEED
# （WorkerModel.cs:1270 动画倍速 0.8 + 正义/143，L5 约 1.43）。下面这几件的动画不随倍速缩短。
SWING_S = {200056: 1.54, 200104: 1.34, 200045: 1.64, 200043: 0.50, 200049: 2.92, 200020: 0.66, 200021: 0.68, 200032: 1.50, 200057: 1.68,
           200041: 0.70, 200102: 1.18, 200037: 0.96, 200047: 0.84, 200016: 1.52, 200003: 0.79, 200065: 1.18, 200008: 2.14, 200006: 3.58,
           200011: 1.22, 200036: 1.25, 200013: 1.25, 200051: 2.22, 200012: 1.64, 200022: 1.46, 200001: 3.50, 200050: 1.24, 200055: 1.40}
SWING_SPEED = 0.7
_WEAPONS: dict = {}


def weapon_info(key) -> dict | None:
    """codex 里的一件 E.G.O 武器（按 id 或名字）。"""
    if not _WEAPONS:
        for x in kb.codex().values():
            for g in x.get("ego") or []:
                if g.get("type") == "WEAPON":
                    _WEAPONS[g["id"]] = g
                    _WEAPONS.setdefault(g.get("name"), g)
    return _WEAPONS.get(key)


def swing(g: dict | None, dmg: list) -> list[tuple[str, float]]:
    """一次挥击打出的 [(伤害类型, 期望伤害)]。g = weapon_info；认不出的武器按列出的条目全算。"""
    avg = [(d["type"], (d["min"] + d["max"]) / 2) for d in dmg]
    if g is None:
        return avg
    w = SWING_HITS.get(g["id"], (1,))
    return [(t, v * k * SWING_MUL.get(g["id"], 1.0)) for (t, v), k in zip(avg, w) if k]


def swing_s(g: dict | None) -> float:
    """L5 的实际挥击间隔（秒）。"""
    if g is None:
        return 1.5
    return SWING_S.get(g["id"], float(g.get("attackSpeed") or 1.5) * SWING_SPEED)


def worn_damage(a: dict) -> list[dict]:
    """state 的 combat.weaponDmg（"W 10-20"）-> [{"type","min","max"}]。"""
    out = []
    for d in (a.get("combat") or {}).get("weaponDmg") or []:
        try:
            t, r = str(d).split()
            lo, hi = r.split("-")
            out.append({"type": t, "min": float(lo), "max": float(hi)})
        except ValueError:
            continue
    return out


def _dmg_value(dmg: list, rng: float, grade: int, meta: int, g: dict | None = None) -> float:
    """一件武器对异想体 meta 的每击期望伤害（swing）：Σ 平均伤害 × 出逃防御倍率 × 等级差倍率（fundamentals 6.2，武器等级对风险等级）。
    knowledge.HOD10 的 ranged：射程不到这个数打对折（白雪公主的苹果：近战要站进藤蔓，每 4 秒挨黑 20–25）。"""
    cx = kb.codex().get(meta) or {}
    de = cx.get("defense") or {}
    tot = sum(v * max(0.0, float(de.get(ty, 1))) for ty, v in swing(g, dmg))
    tot *= wv.ego_mult(grade, RISK.get(cx.get("risk"), 3))
    need = kb.HOD10_ALL.get(meta, {}).get("ranged")
    if need and (rng or 0) < need:
        tot *= 0.5
    return tot


def weapon_eff(a: dict, meta: int) -> float:
    """员工身上武器（state 的 combat.weaponDmg 如 "W 10-20"、weaponRange、attackLevel）对 meta 的每击期望伤害。"""
    c = a.get("combat") or {}
    return _dmg_value(worn_damage(a), c.get("weaponRange") or 0, int(c.get("attackLevel") or 1), meta, weapon_info(a.get("weapon")))


def ego_weapon_eff(e: dict, meta: int) -> float:
    """仓库里一件武器（equip.list 条目）对 meta 的每击期望伤害，数据取 codex 的 E.G.O 表。"""
    g = weapon_info(e.get("id"))
    return _dmg_value(g.get("damage") or [], g.get("range") or 0, grade_of(e), meta, g) if g else 0.0


def _pool(agents: list[dict], armor: dict, exclude, meta: int | None = None) -> list[dict]:
    """能进击杀队的人：活着的 L3+、护甲 HE 以上；knowledge.HOD10 的 team_armor / team_level 再加门槛（小红帽雇佣兵：WAW 护甲的 L5）。"""
    cfg = kb.HOD10_ALL.get(meta, {}) if meta is not None else {}
    lv, ar = max(3, cfg.get("team_level", 3)), max(3, cfg.get("team_armor", 3))
    return [a for a in agents if not a.get("dead") and (a.get("level") or 1) >= lv and armor.get(a["id"], 0) >= ar
            and a["id"] not in exclude]


def team_size(meta: int | None) -> int:
    return kb.HOD10_ALL.get(meta, {}).get("team_size", TEAM_SIZE) if meta is not None else TEAM_SIZE


def kill_team(agents: list[dict], armor: dict, fixed=None, exclude: set | frozenset = frozenset(), meta: int | None = None,
              blind: bool = False, by_team: bool = False) -> list[int]:
    """击杀队：覆盖文件 work._kill_team 指定的 id；否则 _pool 里等级高、护甲高、HP 上限高的优先，TEAM_SIZE 人（team_size 可改）。
    meta 是 knowledge.HOD10 里 by_weapon 的目标时，按身上武器对它的 weapon_eff × (1 + 0.15 × (等级 − 3)) 挑，伤害为 0 的不要；
    blind=True 不看身上武器（部署配武器前选人用，loadout）。"""
    if fixed:
        return [int(i) for i in fixed]
    pool = _pool(agents, armor, exclude, meta)
    n = team_size(meta)
    cfg = kb.HOD10_ALL.get(meta, {}) if meta is not None else {}
    if (cfg.get("by_weapon") or (by_team and (cfg.get("by_team") or cfg.get("movement")))) and not blind:
        sc = {a["id"]: movement_score(a) for a in pool} if cfg.get("movement") else \
            {a["id"]: (weapon_eff(a, meta) / weapon_interval(a) if cfg.get("by_team") else weapon_eff(a, meta))
             * (1 + 0.15 * ((a.get("level") or 1) - 3)) for a in pool}
        pool = [a for a in pool if sc[a["id"]] > 0]
        pool.sort(key=lambda a: (-round(sc[a["id"]], 2), -(a.get("level") or 1), -(a.get("maxHp") or 0), a["id"]))
        return [a["id"] for a in pool[:n]]
    pool.sort(key=lambda a: (-(a.get("level") or 1), -armor.get(a["id"], 0), -(a.get("maxHp") or 0), a["id"]))
    if meta is not None and kb.HOD10_ALL.get(meta, {}).get("mixed"):
        return mixed_pick(pool, n)
    return [a["id"] for a in pool[:n]]


ORCHESTRA = 100019
# 沉默乐团的时间线，秒数从出逃事件（escaped 变真）算起（第 8 周目第 33 天两次出逃实测一致，SilentOrchestra.movementTime）：
# 6 秒后现身；乐章 1 还没开始时防御已经是苍 ×2。每个乐章只吃一种伤害、×2，其余为 0（SetDefenseType，XML defense 1–5）。
ORCH_WINDOWS = (("P", 6.0, 32.0), ("B", 32.0, 48.0), ("W", 48.0, 62.0), ("R", 62.0, 87.0))
ORCH_FINALE = 62.0        # 乐章 4 开始（OnFinale）：当天能源清零
ORCH_IMMUNE = 87.0        # 终章：全免疫；这一刻正在恐慌的人全死（OnFinaleStartDead）
ORCH_EFF = 0.85           # 到位的人 实际输出 / 名义（第 33 天按真实挥击数预测 2611、实测 2603；余量留给换目标、走位）
ORCH_MARGIN = 1.2         # 预计到乐章 3 结束的伤害要 ≥ 2000 的这么多倍才放
# 每 5 秒一下的白伤：(开始, 结束, 平均伤害, 站在 1–10 圈里的系数, 下数)。圈半径是画面坐标，= 0.75 地图单位（GetDistanceDouble ×1.333），
# 不看走廊和墙；乐章 1 半径从 1 长到 10、系数全 1.0，乐章 2 起只有贴身（≤1）是 1.0
ORCH_PULSES = ((14.0, 32.0, 35.0, 1.0, 4), (32.0, 48.0, 35.0, 0.33, 3), (48.0, 62.0, 45.0, 0.5, 3), (62.0, 87.0, 45.0, 0.77, 5))
ORCH_REACH = 10 * 0.75 + 1.0   # 乐章 1 打得到的地图距离（留 1）：等候的人站在它以外


def movement_dps(a: dict) -> dict:
    """{伤害类型: 这个人在只吃该类型、×2 的乐章里每秒打多少}。"""
    c, g = a.get("combat") or {}, weapon_info(a.get("weapon"))
    out: dict = {}
    k = 2 * wv.ego_mult(int(c.get("attackLevel") or 1), RISK["ALEPH"]) / weapon_interval(a)
    for ty, v in swing(g, worn_damage(a)):
        out[ty] = out.get(ty, 0.0) + v * k
    return out


def orchestra_hit(a: dict) -> float:
    """员工 a 挨沉默乐团 1 点白伤实际扣的精神（护甲 W × 等级差，攻击等级 5）。"""
    c = a.get("combat") or {}
    return max(0.0, float((c.get("defense") or {}).get("W", 1.0))) * wv.ego_mult(5, int(c.get("defenseLevel") or 3))


def orchestra_sp(a: dict, start: float, end: float) -> float:
    """a 从出逃后 start 秒站到 end 秒（离它 1–10 圈）预计扣的精神。"""
    tot = 0.0
    for lo, hi, dmg, k, n in ORCH_PULSES:
        share = max(0.0, min(hi, end) - max(lo, start)) / (hi - lo)
        tot += dmg * k * n * share
    return tot * orchestra_hit(a)


def orch_windows(a: dict) -> list[tuple[float, float]]:
    """a 的武器在乐章 1–3 里有用的时段。"""
    d = movement_dps(a)
    return [(lo, hi) for ty, lo, hi in ORCH_WINDOWS[:3] if d.get(ty)]


def orchestra_role(a: dict, out_s: float, travel: float) -> str:
    """沉默乐团出逃后第 out_s 秒，这个人该干什么（travel = 走到它身边的秒数）：
    "go" 现在出发正好赶上自己颜色的乐章（或已经在打）；"wait" 在外面等；"leave" 自己的颜色都过了 / 再挨一下就要恐慌 -> 离开它的范围。
    终章杀全设施正在恐慌的人，乐章 4 只吃红 -> 乐章 3 结束（ORCH_FINALE）前所有人都走。"""
    ws = orch_windows(a)
    if not ws or out_s >= ws[-1][1] - 0.5:
        return "leave"
    k, dmg = (1.0, 40.0) if out_s < 32 else (0.33, 40.0) if out_s < 46 else (0.5, 50.0) if out_s < 57 \
        else (1.0, 57.0)      # 乐章 3 最后几秒：走出去之前还要挨一下乐章 3 加一下乐章 4
    if (a.get("sp") or 0) <= dmg * k * orchestra_hit(a) * 1.15:
        return "leave"
    at = out_s + travel
    return "go" if any(lo - 1.5 <= at < hi - 2 for lo, hi in ws) or any(lo <= out_s < hi for lo, hi in ws) and travel < 2 else \
        "leave" if at >= ws[-1][1] - 2 else "wait"


def outer_stage(dest: str, sef_of: dict, reach: float = ORCH_REACH) -> tuple[str, float] | None:
    """沉默乐团登场前队伍在哪等：整段离 dest（它部门的主房间）中点都超过 reach（地图单位）、走过去最快的走廊/房间。返回 (passage, 秒)。"""
    from .. import realtime
    g = realtime.map_graph()
    if not g or not g[2].get(dest):
        return None
    nodes, _, ps, _ = g
    c = nodes[g[2][dest][len(g[2][dest]) // 2]]
    best = None
    for p, ids in ps.items():
        if p == dest or p not in sef_of or len(ids) < 2 \
                or min(((nodes[i][0] - c[0]) ** 2 + (nodes[i][1] - c[1]) ** 2) ** 0.5 for i in ids) <= reach:
            continue
        t = realtime.passage_travel_s({"passage": p, "x": None}, dest, sef_of)
        if t is not None and (best is None or (t, p) < (best[1], best[0])):
            best = (p, t)
    return best


def orchestra_estimate(agents: list[dict], arrive: dict | None = None, hp: float = 2000.0, full_sp: bool = False) -> dict:
    """沉默乐团打不打得死（开工前 / 放之前算）。arrive = {agentId: 出逃后第几秒到它身边}；没给的：自己颜色的乐章一开始就到（苍 8 秒）。
    每个人只在自己武器颜色的乐章输出，精神扣完（恐慌）就停，自己的颜色都过了就走（orchestra_role）。返回
    {"by": {P,B,W 各打多少}, "total": 乐章 1–3 合计, "kill_s": 打死的秒数（到乐章 3 结束还没死 None）, "panics": [会恐慌的人],
    "ok": 合计 ≥ HP × ORCH_MARGIN 且没人恐慌}。"""
    by, rate, panics = {}, [], []
    for a in agents:
        if a.get("dead") or a.get("panic"):
            continue
        d = movement_dps(a)
        ws = orch_windows(a)
        if not ws:
            continue
        t0 = (arrive or {}).get(a["id"], max(8.0, ws[0][0]))
        sp = (a.get("maxSp") if full_sp else a.get("sp")) or 0
        end = t1 = ws[-1][1]
        while t1 > t0 and orchestra_sp(a, t0, t1) >= sp:
            t1 -= 1.0
        if t1 < end:
            panics.append(a["id"])
        for ty, lo, hi in ORCH_WINDOWS[:3]:
            lo, hi = max(lo, t0), min(hi, t1)
            if d.get(ty) and hi > lo:
                by[ty] = by.get(ty, 0.0) + d[ty] * ORCH_EFF * (hi - lo)
                rate.append((lo, hi, d[ty] * ORCH_EFF))
    left, t, kill = hp, 0.0, None
    while t < ORCH_FINALE and kill is None:
        t += 0.5
        left -= 0.5 * sum(v for lo, hi, v in rate if lo < t <= hi)
        kill = t if left <= 0 else None
    total = sum(by.values())
    return {"by": by, "total": total, "kill_s": kill, "panics": panics, "ok": total >= hp * ORCH_MARGIN and not panics}


def orchestra_ideal(agents: list[dict]) -> dict:
    """满精神、按 movement_score 挑出 team_size 人的估计（部署和开工时共用）。"""
    team = sorted((a for a in agents if not a.get("dead") and movement_score(a) > 0 and (a.get("level") or 5) >= 5
                   and int((a.get("combat") or {}).get("defenseLevel") or 3) >= 3),
                  key=lambda a: (-movement_score(a), a["id"]))[:team_size(ORCHESTRA)]
    return orchestra_estimate(team, full_sp=True)


def movement_score(a: dict) -> float:
    """武器在沉默乐团乐章 1–3 里能打出的总伤害：Σ 该颜色每秒 × 那个乐章的秒数。"""
    d = movement_dps(a)
    return sum(d.get(ty, 0.0) * (hi - lo) for ty, lo, hi in ORCH_WINDOWS[:3])


def armor_b(a: dict) -> float:
    return float(((a.get("combat") or {}).get("defense") or {}).get("B") or 1.0)


def tank(agents: list[dict]) -> int | None:
    """放 CENSORED 的人：恐慌类型是 R/B（不自杀、不开收容室）里 HP / 黑抗系数 最高的 L5。它一出来最近的就是他。"""
    p = [a for a in agents if not a.get("dead") and (a.get("level") or 1) >= 5 and panic_stat(a) in ("R", "B")]
    return max(p, key=lambda a: ((a.get("maxHp") or 0) / armor_b(a), a["id"]))["id"] if p else None


def weapon_type(a: dict) -> str | None:
    """员工身上武器的主伤害类型（combat.weaponDmg 第一项，如 "W 10-20" -> "W"）。"""
    for d in (a.get("combat") or {}).get("weaponDmg") or []:
        return str(d).split()[0]
    return None


def raw_dps(a: dict) -> float:
    """武器不看防御的名义每秒伤害（combat.weaponDmg 平均和 / 攻击间隔）；没有武器数据 0（排序稳定，保持原顺序）。"""
    tot = sum(v for _, v in swing(weapon_info(a.get("weapon")), worn_damage(a)))
    return tot / weapon_interval(a) if tot else 0.0


def mixed_pick(pool: list[dict], n: int) -> list[int]:
    """mixed 目标（沉默乐团：每个乐章只吃一种伤害）：按伤害类型轮流挑（P、B、W、R 各一人一轮），pool 已按强弱排好；
    同一类型里武器名义每秒伤害高的先（第 33 天：乐章 2 只吃黑 ×2、15 秒，CENSORED + 不和×2 名义 ~190/秒一个乐章就能打完 2000，
    黑天鹅 ~13/秒不能排在它们前面）。"""
    by: dict = {}
    for a in sorted(pool, key=lambda a: -raw_dps(a)):
        by.setdefault(weapon_type(a), []).append(a["id"])
    order = [t for t in ("P", "B", "W", "R", None) if t in by] + [t for t in by if t not in ("P", "B", "W", "R", None)]
    out: list[int] = []
    while len(out) < n and any(by[t] for t in order):
        for t in order:
            if by[t] and len(out) < n:
                out.append(by[t].pop(0))
    return out


def teams(agents: list[dict], armor: dict, metas, fixed=None, shared: bool = False) -> tuple[dict, list[int]]:
    """({by_weapon 目标 metaId: 它的击杀队}, 普通目标的击杀队)。专门的队先挑（小红帽雇佣兵：WAW 护甲的 L5），
    普通击杀队从剩下的人里挑，两队不重叠：小红帽雇佣兵和第 3 只普通目标同时在外时各打各的。覆盖文件 _kill_team 给出时全用它。"""
    if fixed:
        return {}, [int(i) for i in fixed]
    special: dict = {}
    if shared:       # 703：一次只放一只，每只各按武器挑自己的队（可以重叠）；放 CENSORED 的人（tank）不进它的击杀队
        t = tank(agents)
        for m in sorted((m for m in metas if m in kb.HOD10_ALL), key=lambda m: kb.HOD10_ALL[m]["order"]):
            special[m] = kill_team(agents, armor, meta=m, by_team=True, exclude={t} if kb.HOD10_ALL[m].get("provoke_panic") and t else set())
        last = max(special, key=lambda m: kb.HOD10_ALL[m]["order"], default=None)
        return special, list(special.get(last) or [])
    for m in sorted({m for m in metas if kb.HOD10_ALL.get(m, {}).get("by_weapon")}, key=lambda m: kb.HOD10_ALL[m]["order"]):
        used = set().union(*special.values()) if special else set()
        special[m] = kill_team(agents, armor, exclude=used, meta=m)
    used = set().union(*special.values()) if special and not shared else set()
    # 普通队按非 by_weapon 目标里要求最高的那只配置（team_level/team_armor/team_size/mixed；703 的 CENSORED、沉默乐团）
    plain = [m for m in metas if kb.HOD10_ALL.get(m) and not kb.HOD10_ALL[m].get("by_weapon")
             and any(k in kb.HOD10_ALL[m] for k in ("team_level", "team_armor", "team_size", "mixed"))]
    pm = max(plain, key=lambda m: (team_size(m), kb.HOD10_ALL[m].get("team_level", 3), -kb.HOD10_ALL[m]["order"]), default=None)
    return special, kill_team(agents, armor, exclude=used, meta=pm)


def loadout(agents: list[dict], inventory: list[dict], armor: dict, metas) -> dict:
    """部署时给 by_weapon 目标配武器：{agentId: 武器 instanceId}（交给 prepare.plan_equip 的 fixed）。
    人选 = 这只目标的击杀队（kill_team blind：不看现在拿的武器）；每人按等级从高到低挑对目标每击期望伤害最高、自己能拿的一件
    （可以从别人手上拿）。"""
    ms = sorted({m for m in metas if kb.HOD10_ALL.get(m, {}).get("by_weapon")}, key=lambda m: kb.HOD10_ALL[m]["order"])
    if not ms:
        return {}
    ags = {a["id"]: a for a in agents}
    from .prepare import requires_ok
    pool = [e for e in inventory if e.get("type") == "WEAPON" and e.get("id") not in kb.NO_EQUIP]
    used, out, chosen = set(), {}, set()
    for m in ms:
        team = kill_team(agents, armor, exclude=chosen, meta=m, blind=True)
        chosen |= set(team)
        val = {e["instanceId"]: ego_weapon_eff(e, m) for e in pool}
        for aid in team:
            a = ags[aid]
            cands = [e for e in pool if e["instanceId"] not in used and val[e["instanceId"]] > 0
                     and requires_ok(a, e.get("requires")) and kb.ego_ok(a, e.get("id"))]
            if not cands:
                continue
            best = max(cands, key=lambda e: (round(val[e["instanceId"]], 2), e.get("owner") == aid))
            used.add(best["instanceId"])
            out[aid] = best["instanceId"]
    return out


# 恐惧伤害重的目标（CENSORED：遇到它先扣 60%）：放出来之前击杀队精神要回到这个比例、至少这么多人就绪
HORROR_READY_SP = 0.95
HORROR_READY_SHARE = 0.75


def team_ready(agents: list[dict], team: list[int], meta=None) -> bool:
    """击杀队就绪：≥3 人 HP、SP 过线。meta 的恐惧伤害会让 READY_SP 的人站不住时（CENSORED），按 HORROR_READY_* 要求回满精神。"""
    ags = [a for a in agents if a["id"] in team and not a.get("dead")]
    if meta is not None and any(not wv.horror_fight_ok(dict(a, sp=READY_SP * (a.get("maxSp") or 1)), meta) for a in ags):
        ok = [a for a in ags if not a.get("panic") and a.get("hp", 0) >= READY_HP * (a.get("maxHp") or 1)
              and a.get("sp", 0) >= HORROR_READY_SP * (a.get("maxSp") or 1)]
        return len(ok) >= max(min(3, len(team)), -(-len(team) * HORROR_READY_SHARE // 1))
    ok = [a for a in agents if a["id"] in team and not a.get("dead") and not a.get("panic")
          and a.get("hp", 0) >= READY_HP * (a.get("maxHp") or 1) and a.get("sp", 0) >= READY_SP * (a.get("maxSp") or 1)]
    return len(ok) >= min(3, len(team))


# ---- 703 先打后攒（MISSIONS[703]["front"]，第 8 周目第 33 天两次失败后）----
# 开工先不派日常工作，直接逼三只。理由：熔毁槽只在开工时 +1（逼三只共约 5 次，L1 槽 12），所以这段时间没有熔毁、考验、别的出逃，
# 没人残血、没有躲藏和留守来抢人；能源还是 0，沉默乐团乐章 4 清空能源不心疼；失败了几分钟就知道，重开也便宜。
# 第 33 天第 1 次先攒能源再逼：从第一下到出逃 286 秒，集合一直被正午预躲、熔毁留守、亡蝶葬仪打断；第 2 次集合从没凑齐，能源先满，
# 沉默乐团不能再放（early_only），剩下的空等到 2700 秒超时。
FRONT_WAIT_S = 180.0    # 计数、计数器、出逃状态这么多游戏秒没有任何变化：今天不做了（够走 40 + 做 40 + 冷却 15 再加回满精神 60）
FRONT_MAX_S = 1200.0    # 三只总共最多用这么久（之后还要攒一天的能源）
FRONT_TRIES = 2         # 同一只出逃又自己回去（没算数）这么多次就不再试
FRONT_KEEP_RESTARTS = 1 # 703 没打成但没死人：重开额度剩得比这个多才重开，留一次给日常


def front_mark(creatures: list[dict], metas, count: int) -> tuple:
    """703 有没有推进：计数 + 每只目标的 (计数器, 在外, 正在被做)。"""
    return (count,) + tuple((x["id"], x.get("qliphoth"), bool(x.get("escaped")), bool(x.get("workable"))) for x in
                            sorted((x for x in creatures if x.get("metaId") in metas), key=lambda x: x["id"]))


def front_verdict(restarts_left: int, loose: bool) -> str:
    """703 今天打不成：'restart' 还是 'drop'（放弃、照常攒能源收工）。loose = 还有一只在外打不死：有额度就重开。"""
    return "restart" if restarts_left > (0 if loose else FRONT_KEEP_RESTARTS) else "drop"


def laggards(agents: list[dict], share: float) -> list[str]:
    """精神或 HP 没到 share 的活人，给日志看：等的是谁、在哪。"""
    return [f"{a.get('name') or a['id']}(a{a['id']} HP{a.get('hp')}/{a.get('maxHp')} SP{a.get('sp')}/{a.get('maxSp')} @{a.get('passage')})"
            for a in agents if not a.get("dead") and min((a.get("sp") or 0) / (a.get("maxSp") or 1), (a.get("hp") or 0) / (a.get("maxHp") or 1)) < share]


STAGE_SHARE = 0.8      # 击杀队这么多人站到目标部门主房间才派最后一下


def final_drop(x: dict) -> bool:
    """再做一次就可能出逃：计数器 1，或 provoke_panic（CENSORED：一次工作掉 2）计数器 ≤2。"""
    q = x.get("qliphoth")
    return q is not None and 0 < q <= (2 if kb.HOD10_ALL.get(x.get("metaId"), {}).get("provoke_panic") else 1)


def staged(agents: list[dict], team: list[int], dest) -> bool:
    """击杀队活着的人里 ≥ STAGE_SHARE 已经在自己的集合点。dest = 一个 passage，或 {agentId: passage}。"""
    t = [a for a in agents if a["id"] in team and not a.get("dead") and not a.get("panic")]
    at = dest.get if isinstance(dest, dict) else lambda i: dest
    return bool(t) and sum(a.get("passage") == at(a["id"]) for a in t) >= STAGE_SHARE * len(t)


def facility_ready(agents: list[dict], meta) -> bool:
    """knowledge.HOD10 的 facility_sp（碧蓝新星：出逃期间全设施每 5–8 秒白 15–20、恐慌即死）：放之前全设施活着的员工
    精神都 ≥ 这个比例（不只是击杀队）。没有这一项的目标不查。"""
    f = kb.HOD10_ALL.get(meta, {}).get("facility_sp")
    if not f:
        return True
    return all(not a.get("panic") and a.get("sp", 0) >= f * (a.get("maxSp") or 1) for a in agents if not a.get("dead"))


def bullets_ready(s: dict, meta) -> bool:
    """knowledge.HOD10 的 bullets（碧蓝新星）：放之前管理子弹至少这么多（子弹每天开工装满、当天不回；精神子弹 +25、
    白盾子弹挡 50 白伤 15 秒，GlobalBulletManager）。不够就不放（workday._bullets 在放之前留着不用）。"""
    need = kb.HOD10_ALL.get(meta, {}).get("bullets")
    if not need:
        return True
    b = s.get("bullets") or {}
    return int(b.get("current") or 0) >= min(int(need), int(b.get("max") or need))


def bullet_reserve(s: dict, creatures: list[dict], done) -> int:
    """今天还要放的 bullets 目标（还在收容室、没计数）要留的子弹数；没有返回 0。"""
    need = [kb.HOD10_ALL[x["metaId"]].get("bullets") or 0 for x in creatures
            if x.get("metaId") in kb.HOD10_ALL and not x.get("escaped") and x.get("id") not in done]
    return min(max(need, default=0), int((s.get("bullets") or {}).get("max") or 0))


# 警报门槛：这些异想体在收容室里时，警报 ≥ LEVEL2 直接把计数器设 0 出逃（大鸟 O-02-40，BigBird.OnFixedUpdate:288-305）。
# 警报分（PlayerModel.EmergencyController）：出逃/考验 + 风险分 ÷ 开放部门数（ALEPH 75/8 ≈ 9.4），员工死亡 +4、恐慌 +2；
# > 10 是 LEVEL1、> 50 是 LEVEL2；每次加分后 30 秒不降，之后每 5 秒 −(活着的员工/开工时员工)（BgmManager）。
# 703 一次放一只 ALEPH：放之前警报回到 NORMAL（分数 ≤10），放完 ≤ ~19，离 LEVEL2 还有约 30 分（约 7 人死亡或 15 次恐慌）。
EMERGENCY_GATE = (100008,)


def emergency_ok(s: dict) -> bool:
    """放下一只之前警报够低：设施里有 EMERGENCY_GATE 的异想体还在收容室时，要求 manage.state 的 emergency 是 NORMAL。"""
    if not any(c.get("metaId") in EMERGENCY_GATE and not c.get("escaped") for c in s.get("creatures") or []):
        return True
    return str(s.get("emergency") or "NORMAL") in ("NORMAL", "0")


def early_targets(tg: list[dict]) -> list[dict]:
    """能源达标前就要逼的目标（early_only：沉默乐团）。"""
    return [x for x in tg if kb.HOD10.get(x.get("metaId"), {}).get("early_only")]


def risk_ok(x: dict, mission: int) -> bool:
    """x 的风险等级在任务的 [min_risk, max_risk] 里（格布拉 14 ≤HE，格布拉 15 = WAW；霍德 10 不限）。"""
    cfg = MISSIONS[mission]
    r = RISK.get(str(x.get("risk")), 3)
    return RISK.get(cfg.get("min_risk") or "ZAYIN", 1) <= r <= RISK.get(cfg.get("max_risk") or "ALEPH", 5)


def mission_metas(creatures: list[dict], mission: int) -> set:
    """设施里能给这个任务计数的 HOD10 目标的 metaId（部署配武器、击杀队按武器分队都只看这些）。"""
    return {x.get("metaId") for x in creatures if x.get("metaId") in kb.HOD10 and risk_ok(x, mission)}


def targets(creatures: list[dict], done: set | frozenset, mission: int = MISSION, quota_reached: bool = False) -> list[dict]:
    """要逼出逃来打的、今天还没算过的异想体，按 knowledge.HOD10 的 order。self_escape 的（小红帽雇佣兵）不逼，自己会出来。
    格布拉 14 只要风险 ≤HE 的、格布拉 15 只要 WAW、703 只要 ALEPH（risk_ok）。
    quota_reached：能源已达标时去掉 early_only 的（沉默乐团乐章 4 清空当天能源，达标后再放就要重新攒一整天的能源）。"""
    out = [x for x in creatures if x.get("metaId") in kb.HOD10 and x["id"] not in done
           and not kb.HOD10[x["metaId"]].get("self_escape") and risk_ok(x, mission)
           and not (quota_reached and kb.HOD10[x["metaId"]].get("early_only"))]
    return sorted(out, key=lambda x: (kb.HOD10[x["metaId"]]["order"], x["id"]))


def released_next(creatures: list[dict], done: set | frozenset) -> list[dict]:
    """下一只异想体出逃时会跟着出来的 self_escape 目标（今天还没算过、在收容室里、计数器只剩 1）：逼下一只之前它的击杀队也要就绪。"""
    return [x for x in creatures if kb.HOD10.get(x.get("metaId"), {}).get("self_escape") and x["id"] not in done
            and not x.get("escaped") and (x.get("qliphoth") or 0) <= 1]


def out_ids(hostiles: list[dict], creatures: list[dict]) -> set:
    """在外面的异想体 id：hostiles 里不在收容室走廊（passage 不含 @creature）的，加上 creatures 里 escaped 为真的。
    第 6 周目第 17 天：被遗弃的杀人魔出逃后一直在 ...@creature 的走廊里被打死，只看 passage 没记下它出逃，计数 0→1 却没算进
    done，于是又被拿去逼出逃（同一只只算一次）。"""
    out = {h["id"] for h in hostiles if h.get("kind") == "creature" and "@creature" not in str(h.get("passage"))}
    return out | {x["id"] for x in creatures if x.get("escaped")}


def counted_ids(mission_list: list[dict], mission: int = MISSION) -> set:
    """任务 10 已经算过数的异想体 id：插件 mission.list 的 counted（Mission.checkedObjects，"名字 #instanceId"）。
    这是权威来源：出逃没被看见、或者 play 中途重启（第 6 周目第 17 天两种都发生了）也不会把算过的再拿去逼出逃。"""
    import re
    out = set()
    if MISSIONS[mission]["repeat"]:   # 可重复的任务：算过的照样可以再逼
        return out
    for m in mission_list:
        if m.get("id") == mission:
            for n in m.get("counted") or []:
                g = re.search(r"#(\d+)\s*$", str(n))
                if g:
                    out.add(int(g.group(1)))
    return out


def timeout(meta) -> float:
    return kb.HOD10_ALL.get(meta, {}).get("timeout", FIGHT_TIMEOUT)


def slow_drop(a: dict, meta) -> bool:
    """员工 a 做 meta 一定因为"工作时间太长"掉计数器（knowledge agent_drop 的 work_over 条目；次元衍射变体：自律 ≤49）。"""
    r = {"agent_drop": [c for c in kb.rule(meta).get("agent_drop") or [] if "work_over" in c]}
    return bool(r["agent_drop"]) and wv.agent_drops(r, a) > 0


# 慢工逼出逃（格布拉 15，第 33 天起）：次元衍射变体工作超过 40 秒掉 1，新雇员工自律压到 2 级（主属性 30–36，约 43 秒）每次必掉 1（不压的新人自律 53：40.04 秒，贴线不可靠），
# 加上结果差再掉 1：约 2 次工作出逃一次。现有员工自律都 ≥57（第 32 天 4 次尝试只靠结果差，每次出逃要 4–8 次工作，熔毁推到 L8）。
# 部署时补雇到 PROVOKERS 名（1 LOB/人），配 W 抗最好的护甲（工作伤害是白 4–7），日常不派工、LOB 不加自律（保持慢）。
PROVOKERS = 3
# 有慢工的逼出逃日，同时在做日常工作的人数上限（能源达标前）：配额约 65 次工作，5 轮逼出逃约 900 秒游戏时间，
# 每次工作连走路约 35 秒 -> 同时 3 人刚好在 900 秒左右达标，熔毁槽跟着时间慢慢涨
H10_PACE = 3


def provokers(agents: list[dict], meta) -> list[int]:
    """活着的慢工（slow_drop）。agents 要带 stats（full state）。"""
    return [a["id"] for a in agents if not a.get("dead") and slow_drop(a, meta)]


def provoker_armor(agents: list[dict], inventory: list[dict], ids, reserved=frozenset()) -> dict:
    """给慢工配 W 抗最好的护甲：{agentId: 护甲 instanceId}。按 W 系数 × 等级差倍率（对 WAW）从小到大，能穿、不在 reserved 的人身上
    （击杀队要的 WAW 护甲留给他们）。仓库里没穿的优先于别人身上的。"""
    from .prepare import requires_ok
    ags = {a["id"]: a for a in agents}
    pool = [e for e in inventory if e.get("type") == "ARMOR" and e.get("id") not in kb.NO_EQUIP and e.get("owner") not in reserved]

    def wmul(e):
        for x in kb.codex().values():
            for g in x.get("ego") or []:
                if g["id"] == e.get("id"):
                    return float((g.get("defense") or {}).get("W", 1)) * wv.ego_mult(4, grade_of(e))
        return 9.0
    pool.sort(key=lambda e: (round(wmul(e), 3), e.get("owner") is not None, e["instanceId"]))
    out, used = {}, set()
    for aid in ids:
        a = ags.get(aid)
        if a is None:
            continue
        e = next((e for e in pool if e["instanceId"] not in used and requires_ok(a, e.get("requires"))
                  and wmul(e) < 0.8), None)
        if e is not None:
            used.add(e["instanceId"])
            out[aid] = e["instanceId"]
    return out


# 熔毁槽（CreatureOverloadManager：每次工作开始 +1，满了就升一级；升级时若有待发的考验就发考验）。到计划上限那一级还能继续逼，
# 只要槽不满：黄昏/午夜在"上限那一级的槽满"时才来。留 GAUGE_SPARE 格给收尾补能源（熔毁超时扣 5×等级 能源）。
GAUGE_SPARE = 1
DEFAULT_CAP = 7


def provoke_ok(level, gauge, mx, cap) -> bool:
    """还能不能开一次逼出逃工作：熔毁 < 上限；= 上限时开完这次槽仍 ≤ mx − 1 − GAUGE_SPARE；> 上限不行。"""
    cap = DEFAULT_CAP if cap is None else cap
    level = level or 0
    if level < cap:
        return True
    if level > cap or gauge is None or not mx:
        return False
    return gauge + 1 <= mx - 1 - GAUGE_SPARE


def gauge_room(level, gauge, mx, cap) -> int | None:
    """上限那一级还能开几次工作而不把槽填满（None = 不在上限那一级，不限）。"""
    cap = DEFAULT_CAP if cap is None else cap
    if (level or 0) < cap or gauge is None or not mx:
        return None
    if (level or 0) > cap:
        return 0
    return max(0, mx - 1 - gauge)


def panic_stat(a: dict) -> str | None:
    """恐慌类型看最高属性（R 打人、B 游荡、W 自杀、P 开收容室）：有原始数值按数值，否则按等级（并列返回 None）。"""
    st = {k: v for k, v in (a.get("stats") or {}).items() if k in "RWBP" and v is not None}
    return max(st, key=st.get) if len(st) == 4 else wv.best_stat(a)


def provoke_pick(agents: list[dict], x: dict, probs: dict, exclude: set | frozenset = frozenset(),
                 limits: dict | None = None) -> tuple | None:
    """对异想体 x 逼出逃的 (agentId, work, p, ev)：掉计数器期望（ev['drops']）最高、风险过 PROVOKE_LIMITS 的组合；
    同分时等级低的人先（不拿主力冒险）。probs = work.matrix 里 {agentId: {creatureId: {work: p}}}。没有合格的返回 None。
    慢工（slow_drop）不做沟通 B：B 工作涨自律经验，第二天就不够慢了。
    knowledge.HOD10 的 provoke_panic（CENSORED）：放它出来的最后一下，做它的人必然精神不够再挨一次恐惧伤害而恐慌（进门 60%、
    出逃照面又 60%），没有不恐慌的放法；于是允许恐慌、一次工作掉 2（精神空 + 差），但只派恐慌后不自杀、不开收容室的人
    （最高属性不是 W/P，panic_stat），数值未知的排后面。"""
    lim = limits or PROVOKE_LIMITS
    burn = bool(kb.HOD10_ALL.get(x.get("metaId"), {}).get("provoke_panic"))
    if burn and limits is None:
        lim = dict(PROVOKE_LIMITS, panic=1.0)
    r = kb.rule(x.get("metaId"))
    best = None
    tk = tank(agents) if burn and any((a.get("combat") or {}).get("defense") for a in agents) else None
    for a in agents:
        if a["id"] in exclude or a.get("dead") or a.get("panic") or a.get("state") != "IDLE":
            continue
        if a.get("sp", 0) < 2 or not kb.agent_allowed(a, x.get("metaId"), provoke=True,
                                                     ignore_max=bool(kb.HOD10_ALL.get(x.get("metaId"), {}).get("provoke_any_level"))):
            continue
        ps = panic_stat(a) if burn else None
        if ps in ("W", "P"):
            continue
        pr = (probs.get(str(a["id"])) or {}).get(str(x["id"])) or {}
        works = kb.allowed_works(a, x.get("metaId")) - set(r.get("avoid") or [])
        if slow_drop(a, x.get("metaId")) and works - {"B"}:
            works = works - {"B"}
        for w in sorted(works):
            p = pr.get(w)
            if p is None:
                # 没观察过的工作显示成功率是 null（第 12 天抽到的小帮手到第 17 天未必观察完）：按 realtime.est_prob 估
                p = est_prob(a, x.get("metaId"), w)
            if p is None:
                continue
            ev = wv.evaluate(a, x, w, p, r)
            if ev["drops"] <= 0:
                continue
            if burn:
                ev = dict(ev, drops=min(2.0, ev["drops"] + (0.0 if ev["entryPanic"] else ev["double"])))
                # 黑伤同时扣 HP 和精神：精神先空（恐慌、工作停）就轮不到死在工作里
                ok = f"death {ev['death']:.2f}" if ev["death"] > max(lim["death"], ev["panic"]) else None
            else:
                ok = wv.acceptable(ev, a, {"qliphothMax": 0}, lim)   # 掉计数器正是目的：不按计数器门槛拒绝
            if ok:
                continue
            key = (a["id"] != tk if tk is not None and ev["drops"] >= 1.0 else tk is not None, -round(ev["drops"], 1 if burn else 3), ps is None if burn else False, round(ev["death"] + ev["panic"], 3), a.get("level") or 1, a["id"], w)
            if best is None or key < best[0]:
                best = (key, (a["id"], w, p, ev))
    return best[1] if best else None


def melt_skip(tg: list[dict], ready: bool, blocking: list) -> set:
    """故意不处理熔毁（超时出逃）的目标：只有下一只（tg[0]，就绪检查针对的就是它），而且击杀队就绪、外面没有要先清的敌人；
    否则空集（熔毁照常处理）。第 7 周目第 33 天第 3 次：沉默乐团出逃后集合没清，CENSORED、碧蓝新星的熔毁也没人管，
    10–15 秒内三只 ALEPH 同时在外，死 11 人。"""
    if not ready or blocking or not tg or tg[0].get("escaped"):
        return set()
    return {tg[0]["id"]}


def blocking_hostiles(hostiles: list[dict]) -> list[dict]:
    """放下一只之前必须先清掉的敌对单位：考验单位、能打的出逃异想体（no_suppress 的惩戒鸟、贪婪之王不算：没人去打；
    但 HOD10 目标算，白雪公主的苹果平时 no_suppress，霍德 10 当天由击杀队打）。"""
    out = []
    for h in hostiles:
        if h.get("kind") == "ordeal" and (h.get("hp") or 0) > 0:
            out.append(h)
        elif h.get("kind") == "creature" and "@creature" not in str(h.get("passage")) \
                and (h.get("metaId") in kb.HOD10 or not kb.rule(h.get("metaId")).get("no_suppress")):
            out.append(h)
    return out


# ---- 全设施白伤（knowledge drain：碧蓝新星 O-03-93，第 7 周目 703）----
# 源码（decompiled/Assembly-CSharp）：
# - 攻击：BlueStar.UniqueEscape:149-153 计时到点 -> 施法动画 -> BlueStarAnim.OnCalled(2) 打开 BlueStarAttackEffect（停 5 秒 + 内爆 1 秒 +
#   外爆 2 秒，BlueStarAttackEffect.cs:29-33），外爆的碰撞框扫过的每个单位 BlueStarAttackCollider.CheckCollision -> GiveGlobalDamage 一次；
#   计时 Random.Range(8, 5) = 5–8 秒（BlueStar.cs:59）。伤害 DamageInfo(W, 20, 15) = 白 15–20（BlueStar.cs:47）；
#   第 33 天实测：传送完 ~9 秒第一下，之后平均 6.4 秒一下（t122/128/133/140/146/154）。
# - 员工：白伤 × 护甲 W 系数 × 等级差（攻击方 ALEPH=5 对护甲等级，UnitModel.GetDmgMultiplierByEgoLevel:826；WorkerModel.TakeDamage:585-610），
#   只扣精神；谨慎等级 ≥15 免疫（BlueStar.cs:305，不可能）。实测与公式一致：奎因 血之渴望（HE W1.2）每下 22–28，欧文 猩红创痕（WAW W0.6）10–11。
# - 在外时恐慌 = 死：OnNotice(OnAgentPanic/OnOfficerPanic):287-293 记进 deadSceneList，下一帧 UniqueEscape:145-147 MakeDeadScene -> BlueStarBuf
#   -> worker.Die()；传送完那一刻已经恐慌的人也直接死（OnTeleportEnd:252-272）。同 passage 自律 ≤2 且谨慎 ≤3 的人直接死（:280）。
# - 文职：每下每个文职 20% 被选中（:314），选中的先挂 BlueStarBuf(lazyStart: true) —— 但构造函数没把 lazyStart 存进字段（BlueStarBuf.cs:12-17），
#   Init 立刻 InitAction -> Die()（BlueStarBuf.cs:19-38）：被选中的文职必死。文职数 = 每个开放部门 min(10, 开放等级 × 2)（Sefira.InitOfficerGroup:467-482），
#   第 33 天约 66–76 人 -> 每下死约 20%：第 1 下 ~14、第 2 下累计 ~25。
# - 大鸟（BigBird.OnNotice:969-998）：员工 + 文职死亡每 5 人计数器 −1，计数器 5（上限，AddQliphothCounter 不超过 qliphothMax，CreatureModel.cs:1439）
#   -> 碧蓝新星在外第 2 下左右（~15 秒）大鸟必出逃（第 33 天第 2 次 t113 -> t128）。大鸟出逃后不再听死亡（SetObserver(false)，Escape:236-254）；
#   打回去 OnReturn -> ParamInit 计数器回 5、deadCnt 清零（:174-195），再死 25 人又出来（剩下的文职只够再出来一次）。
#   所以碧蓝新星在外时大鸟**不打**（hold_while）：它不直接伤人，只魅惑它所在部门的人（TryAttract 只找本部门）、吃走到它 2.75 内 HP ≤30% 的人；
#   全员避开它的部门（bird_sefiras），碧蓝新星死了再打。
# - 回收容室：只有 HP 打到 0（OnSuppressed:198），没有时限、不会自己回去。HP 2200，防御 R0.4 W0.2 B0.8 P1.2（codex）。
# - 回精神：部门主房间每 10 秒一次、每次 6 + 研究加成（Sefira.cs:118-120、598-633），走廊一半；主房间里有出逃者时计时减半，
#   **不是停**（:576-605，研究 regeneration_upgrade 已点）。第 8 周目第 33 天实测每次主房间 25、走廊 6–12，沉默乐团在屋里时 20 秒一次；
#   第 7 周目第 39 天碧蓝新星在屋里同样 20 秒一次（当时每次 12）。所以打它的人站在它那个主房间里也在回。收容室里不回。
DRAIN_EFF = 0.8          # 实际输出 / 名义输出（走位、换目标；第 33 天第 2 次 欧文 哈鲁 乔伊 名义 39、实测 36 HP/秒）
DRAIN_MIN_DPS = 1.9      # 对它名义每秒伤害低于这个的人不去打：伤害全设施一样挨，去它的部门只会停掉那里的回复、多走路
DRAIN_UNKNOWN_DPS = 5.0  # state 里没有武器数据的人按这个算（只在单元检查里出现）
DRAIN_SHIELD = 50.0      # 白盾（GlobalBulletManager.ResistWBullet:270-275：BarrierBuf(W, 50, 15)）挡 50 白伤
DRAIN_REGEN = 2.0        # 没有出逃者的部门主房间每秒回精神（实测 2.5，打八折）
DRAIN_REGEN_ROOM = 1.0   # 有出逃者的主房间（实测 1.25）
DRAIN_REGEN_WALK = 0.5   # 走廊、路上（实测 0.6–1.2）
# 放之前击杀队分两半集合在提法列特 1、2 的主房间（按每秒伤害交替分；两处都在回复范围里，Sefira.cs:500-511）。
# 旧估计（名义 143/秒）按武器表把每条伤害都加起来，高估约一倍，作废；按真实挥击和屋里照常减半回精神重算见 plan.md 12.12。
DRAIN_STAGES = ("TIPERERTH1", "TIPERERTH2")
# 集合方案候选（开工时 workday._drain_ideal 各算一次，取能接受的落点最多、平均死亡最少的）。第 7 周目第 36 天的队伍（没有 CENSORED 武器）：
# 哪个方案好由 drain_ideal 按当天的人算。
DRAIN_STAGE_OPTIONS = (DRAIN_STAGES, ("TIPERERTH1",), ("TIPERERTH2",), ("TIPERERTH1", "CHESED"), ("TIPERERTH1", "TIPERERTH2", "CHESED"))
DRAIN_MAX_EXPECTED = 1.0     # 能接受的落点上平均预计恐慌（= 死亡）人数；没有重开额度时按所有落点平均
DRAIN_RESTART_PANICS = 2     # 出逃后按实际落点估计：恐慌 ≥ 这个且今天还有重开额度 -> day.restart（落在赫塞德这种远处）
DRAIN_MIN_OK = 0.75          # 有重开额度时：能接受的落点（估计恐慌 < DRAIN_RESTART_PANICS）至少占这么多才放


def drain_rule(meta) -> dict:
    return kb.rule(meta).get("drain") or {}


def drain_pulse(a: dict, d: dict) -> float:
    """员工 a 每挨一下扣的精神：平均伤害 × 护甲 W 系数 × 等级差（state 的 combat.defense / defenseLevel；没有按 HE 护甲 W1.0）。"""
    c = a.get("combat") or {}
    w = float((c.get("defense") or {}).get("W", 1.0))
    lvl = int(c.get("defenseLevel") or 3)
    return (d["min"] + d["max"]) / 2 * max(0.0, w) * wv.ego_mult(d.get("attack_level", 5), lvl)


def drain_panic_s(a: dict, d: dict, regen: float = 0.0, shields: int = 0, sp: float | None = None,
                  walk_s: float = 0.0, regen_walk: float = 0.0) -> float:
    """出逃（传送完）后第几秒精神打空（= 恐慌 = 死）。regen：到位后每秒回精神；前 walk_s 秒在路上，按 regen_walk 回；shields：白盾个数。
    每次回复不超过精神上限（按挨打时刻截断）。"""
    p = drain_pulse(a, d)
    sp = (a.get("sp", 0) if sp is None else sp) + shields * min(DRAIN_SHIELD, 2 * p)   # 一个盾 15 秒，最多挡两下
    if sp <= 0:
        return 0.0
    if p <= 0:
        return float("inf")
    cap, last = max(sp, a.get("maxSp") or 0), 0.0
    for k in range(1, 100):
        t = d["first"] + (k - 1) * d["period"]
        walked = max(0.0, min(t, walk_s) - last)
        sp = min(cap, sp + regen_walk * walked + regen * (t - last - walked)) - p
        last = t
        if sp <= 0:
            return t
    return float("inf")


def weapon_interval(a: dict) -> float:
    """员工身上武器的实际挥击间隔（swing_s，按武器名找；找不到 1.5）。"""
    return swing_s(weapon_info(a.get("weapon")))


def weapon_dps(a: dict, meta) -> float | None:
    """a 的武器对 meta 的名义每秒伤害（weapon_eff / 攻击间隔）；state 里没有武器数据返回 None。"""
    if not (a.get("combat") or {}).get("weaponDmg"):
        return None
    return weapon_eff(a, meta) / weapon_interval(a)


def drain_fighter(a: dict, meta) -> bool:
    """碧蓝新星由谁去打：名义每秒伤害 ≥ DRAIN_MIN_DPS（不知道武器的人算）。其余人在没有出逃者的部门主房间回精神。"""
    if int((a.get("combat") or {}).get("defenseLevel") or 3) < 3:     # TETH 以下护甲：workday.fighters_for 不派去打 WAW+
        return False
    v = weapon_dps(a, meta)
    return v is None or v >= DRAIN_MIN_DPS


def drain_estimate(agents: list[dict], meta, travel: dict, regen_ids=frozenset(), bullets: int = 0,
                   hp: float | None = None, full_sp: bool = False) -> dict:
    """碧蓝新星出逃后的估计：{"kill_s": 打死的秒数（打不死 None）, "panics": [恐慌（= 死）的人 id，按时间], "dps": 击杀队名义每秒伤害,
    "fighters": [...], "shields": {id: 个数}}。travel = {agentId: 到它身边的秒数}（没有的人当场在）；regen_ids：站在主房间回精神的人；
    bullets：白盾子弹，按最早恐慌的人一个个给（GlobalBulletManager 一发一人）；full_sp：按满精神算（放之前的可行性）。
    打的人恐慌后不再输出；时间从传送完算起（第一下 first 秒后）。"""
    d = drain_rule(meta)
    hp = float(hp if hp is not None else (kb.codex().get(meta) or {}).get("maxHp") or 0)
    live = [a for a in agents if not a.get("dead") and not a.get("panic")]
    fighters = [a for a in live if drain_fighter(a, meta)]
    fids = {a["id"] for a in fighters}
    dps = {a["id"]: (weapon_dps(a, meta) if weapon_dps(a, meta) is not None else DRAIN_UNKNOWN_DPS) for a in fighters}
    shields: dict = {}

    def run():
        pt = {a["id"]: drain_panic_s(a, d, DRAIN_REGEN_ROOM if a["id"] in fids else DRAIN_REGEN if a["id"] in regen_ids else 0.0,
                                     shields.get(a["id"], 0), a.get("maxSp") if full_sp else None,
                                     travel.get(a["id"], 0) if a["id"] in fids else 0.0, DRAIN_REGEN_WALK) for a in live}
        left, t, kill = hp, 0.0, None
        while t < 600:
            t += 0.5
            left -= 0.5 * DRAIN_EFF * sum(v for i, v in dps.items() if travel.get(i, 0) <= t < pt[i])
            if left <= 0:
                kill = t
                break
        end = kill if kill is not None else float("inf")
        return kill, sorted((i for i in pt if pt[i] < end), key=lambda i: pt[i]), pt
    kill, panics, pt = run()
    for _ in range(max(0, int(bullets))):
        if not panics:
            break
        shields[panics[0]] = shields.get(panics[0], 0) + 1
        kill, panics, pt = run()
    return {"kill_s": kill, "panics": panics, "dps": round(sum(dps.values()), 1), "fighters": sorted(fids), "shields": shields}


def drain_travel(agents: list[dict], meta, passage, sef_of: dict, stage: dict | None = None) -> dict:
    """打碧蓝新星的人（drain_fighter）到 passage 的秒数；stage（{agentId: 主房间 passage}）给出时按"已经站在那里"算。认不出位置按 30 秒。"""
    from .. import realtime
    out = {}
    for a in agents:
        if a.get("dead") or not drain_fighter(a, meta):
            continue
        src = dict(a, passage=stage[a["id"]], x=None) if stage and stage.get(a["id"]) else a
        t = realtime.passage_travel_s(src, passage, sef_of)
        out[a["id"]] = 30.0 if t is None else t
    return out


def drain_ideal(agents: list[dict], meta, main_room: dict, sef_of: dict, bullets: int) -> tuple[tuple, dict]:
    """满精神、集合好时的可行性：DRAIN_STAGE_OPTIONS 里能接受的落点最多、平均死亡最少的方案。返回 (集合部门, drain_expected 的结果)。
    部署时挑人数（prepare.drain_crew）和开工时（workday._drain_ideal）共用。"""
    best = None
    for opt in DRAIN_STAGE_OPTIONS:
        st = {aid: main_room.get(sef) for aid, sef in drain_stages(agents, meta, opt).items()}
        e = drain_expected(agents, meta, {sef: drain_travel(agents, meta, room, sef_of, st) for sef, room in main_room.items()},
                           bullets=bullets, full_sp=True)
        if best is None or (e["ok_share"], -e["mean"]) > (best[1]["ok_share"], -best[1]["mean"]):
            best = (opt, e)
    return best


def drain_expected(agents: list[dict], meta, travel_by_landing: dict, bullets: int = 0, full_sp: bool = False) -> dict:
    """放之前：对每个可能落点（{部门: {agentId: 秒}}，碧蓝新星传送到随机开放部门的主房间，BlueStar.OnReadyForTeleport:231-246）
    估一次，不打的人都在别的主房间回精神。返回 {"mean": 平均恐慌人数, "worst": (部门, 人数), "by": {部门: (kill_s, 人数)}}。"""
    by = {}
    for sef, tr in travel_by_landing.items():
        regen = {a["id"] for a in agents}
        e = drain_estimate(agents, meta, tr, regen_ids=regen, bullets=bullets, full_sp=full_sp)
        by[sef] = (e["kill_s"], len(e["panics"]))
    if not by:
        return {"mean": 0.0, "worst": (None, 0), "by": {}, "ok_share": 1.0, "ok_mean": 0.0}
    worst = max(by.items(), key=lambda kv: kv[1][1])
    ok = [v[1] for v in by.values() if v[1] < DRAIN_RESTART_PANICS]
    return {"mean": sum(v[1] for v in by.values()) / len(by), "worst": (worst[0], worst[1][1]), "by": by,
            "ok_share": len(ok) / len(by), "ok_mean": sum(ok) / len(ok) if ok else float("inf")}


def drain_go(e: dict, can_restart: bool) -> bool:
    """放不放：有重开额度时，能接受的落点占比 ≥ DRAIN_MIN_OK 且这些落点平均死亡 ≤ DRAIN_MAX_EXPECTED（落在不能接受的地方就重开）；
    没有额度时所有落点平均 ≤ DRAIN_MAX_EXPECTED。"""
    if can_restart:
        return e["ok_share"] >= DRAIN_MIN_OK and e["ok_mean"] <= DRAIN_MAX_EXPECTED
    return e["mean"] <= DRAIN_MAX_EXPECTED


def drain_stages(agents: list[dict], meta, stages=DRAIN_STAGES) -> dict:
    """{agentId: 集合部门}：打它的人按名义每秒伤害从高到低轮流分到 stages。"""
    fs = sorted([a for a in agents if not a.get("dead") and drain_fighter(a, meta)],
                key=lambda a: (-(weapon_dps(a, meta) or DRAIN_UNKNOWN_DPS), a["id"]))
    return {a["id"]: stages[k % len(stages)] for k, a in enumerate(fs)}


def drain_shelter(a: dict, main_room: dict, sef_of: dict, blocked: set) -> str | None:
    """不打碧蓝新星的人去哪：本部门主房间（回精神），本部门有出逃者（blocked：碧蓝新星、大鸟所在部门，那里停回复/会被魅惑）时
    换一个没有出逃者的部门主房间（按部门名排序取第一个，确定性）。"""
    own = a.get("sefira")
    if own in main_room and own not in blocked:
        return main_room[own]
    for sef in sorted(main_room):
        if sef not in blocked:
            return main_room[sef]
    return None
