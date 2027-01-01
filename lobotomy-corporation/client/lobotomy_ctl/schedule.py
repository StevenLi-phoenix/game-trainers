"""周目计划的机器可读版本：唯一来源。

- docs/plan.md 第 1 节的按天总表由本文件生成：`python -m lobotomy_ctl.schedule md`（改写 plan.md 中 每个周目的 schedule-run<N>:begin/end 之间的内容）。
- 插件读取由本文件导出的 `<GameDir>/BepInEx/config/lc-plan.json`（含 knowledge.py 的抽取/镇压规则）。
  `Client` 每次连接都会调用 `ensure_exported()`，内容变了才重写；也可以手动 `python -m lobotomy_ctl.schedule export`。
  不要手改 lc-plan.json：它是生成物，插件按它拒绝与计划不符的操作（扩建、核心抑制、开工、收工）。
- 主控开新游戏进入下一周目时，改 ACTIVE_RUN。

每天的字段（插件读取的部分）：
- expand:    允许扩建的部门，按优先级。插件要求：先继续已开放未满级的，否则选列表里第一个可扩建的。
- cores:     今天允许开启的核心抑制（按优先级）。不在列表里的一律拒绝。
- core_required: 为真时，列表里有可开启的核心而没开，day.start 拒绝。
- mission:   今天计划完成的任务 id；该任务进行中且未达标时 day.end 拒绝（当天开了核心抑制则不检查：核心日任务不计数）。
- makeup:    机动日可以补做的任务（只显示，不强制）。
- overtime_cap: 能源满后继续工作的熔毁等级上限：熔毁等级到达这个数字就收工。None = 计划不限制。
- mission_cap: mission 还没完成时的上限（104：8），导出为 missionCap。插件 Rules.TodayCap 按"今天计划的 mission 是否已完成"
             在 missionCap 和 overtimeCap 之间选；加班阻断和 day.start 的护甲检查（黄昏日）都按选中的上限。
- extract_only: 抽取白名单 {"minRisk": "WAW", "codes": (...)}：风险 ≥ minRisk 的候选只选 codes 里的（play/story.score_candidate 执行，
             不在单里的重扣分；三个都不合格时仍选分最高的）。plan.md 表格的抽取列由 extract + 本字段生成。
其余字段（extract、ordeal、staffing、note）只用于生成 plan.md 表格。
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field, replace

# 第 6 周目（新游戏第 1 天起）。第 5 周目停在第 33 天部署阶段，不再继续（plan.md 0.3）。
# 切换规则：主控在标题界面开新游戏之前就已是 6，第 1 天的第一次连接就导出第 6 周目的计划；第 5 周目的表只留作记录和单元检查。
# 进入第 7 周目时同样先改这里，再开新游戏。
# 第 8 周目（plan.md 第 12 节，2026-12-15 写）：第 7 周目第 45 天结算后、开新档之前生效。
# 第 10 周目（plan.md 第 13 节，2026-12-29 写）：九个核心、全部任务已完成，从第 1 天重打到真结局。
ACTIVE_RUN = 10


def run_of(run: int | None) -> int:
    """run 参数为 None 时用当前的 ACTIVE_RUN（调用时取值，单元检查可以临时改 ACTIVE_RUN）。"""
    return ACTIVE_RUN if run is None else run


def run_label() -> int:
    """这是第几个周目：只用来给日志、交接、收容室位置等文件命名。环境变量 LC_RUN 优先，没设就是 ACTIVE_RUN。
    用哪套计划和规则始终看 ACTIVE_RUN，所以同一套代码可以连续打第 11、12、13 周目，不用改代码。"""
    return int(os.environ.get("LC_RUN") or ACTIVE_RUN)


# 加速（插件 time.turbo，docs/game-api.md「加速」）：每帧步长不变、只跑得更快。fps = 模拟的帧率；lag = 操控器思考时游戏最多再走几虚拟秒
# （原速下 manage.state 的间隔中位 0.09 秒、p99 0.5 秒）。
# 30 帧：模型全部在 GameManager.FixedUpdate 里更新，步长固定 0.02/0.025/0.03 游戏秒，和帧率无关；每帧的开销几乎全是显示。第 13 天 60 帧要 22 毫秒一帧，
# 人一多就比原速还慢。第 48–50 天原速：不能暂停、全程实时，第 50 天的过场走真实时间。
# 环境变量 LC_TURBO=0 关掉（对照、验收用）。
# 第 1–45 天 15 帧：没有核心和调律者，操控器每条命令占一帧（67 毫秒），慢一点只会让自己吃亏；第 46、47 天要打调律者，用 30 帧。
TURBO = {"fps": 30, "lag": 0.1}
TURBO_TRAIN = {"fps": 15, "lag": 0.1}
TURBO_TRAIN_LAST = 45
TURBO_LAST_DAY = 47


def turbo(day: int | None) -> dict | None:
    from .clock import show_mode
    return None if show_mode() or os.environ.get("LC_TURBO") == "0" or not day or day > TURBO_LAST_DAY else dict(TURBO_TRAIN if day <= TURBO_TRAIN_LAST else TURBO)


UPPER = ("MALKUT", "YESOD", "HOD", "NETZACH")
MIDDLE = ("TIPERERTH1", "GEBURAH", "CHESED")
LOWER = ("BINAH", "CHOKHMAH")
CN = {"MALKUT": "马库特", "YESOD": "耶索德", "HOD": "霍德", "NETZACH": "聂扎克", "TIPERERTH1": "提法列特",
      "GEBURAH": "格布拉", "CHESED": "赫塞德", "BINAH": "比纳", "CHOKHMAH": "侯克玛", "KETHER": "科特尔"}

# 核心抑制先后：键的核心必须在值的核心完成之后才能开（plan.md 第 1 节说明：聂扎克必须在霍德之后）
CORE_AFTER = {"NETZACH": "HOD"}
# 核心任务的总闸门：上层四个核心任务都要马库特 104 完成后的第二天早上才领得到（plan.md 9.1）。
# 核心日的行可以同时写 mission=104（mission_cap 8）：104 没完成时核心开不了，这一天自动变成 104 补打日（validate 放行这种写法）。
CORE_GATE_MISSIONS = (104, 704)   # 704：格布拉/赫塞德核心的闸门（第 7 周目第 37–45 天核心日的兜底任务）

# 抽取：从这一天起，观察未满且 PE 不够买满的 WAW/ALEPH 需要 force（plan.md 3.1 第 1 条，比纳 904）
LATE_EXTRACT_DAY = 30
LATE_EXTRACT_DAY_9 = 37     # 第 9 周目：高鸟、裸巢、蜂后（WANT_903）约 2–4 天能攒满观察（90–100 PE），第 36 天前抽到都来得及在第 40 天（904）前做完
LATE_EXTRACT_MIN_RISK = "WAW"

# 常驻任务：从 fromDay 起的非核心日都可能完成；达标当天能源满就收工（plan.md 2.2）
# 第 5 周目：霍德第 19 天结束才 4 级，304 最早第 20 天早上领。
# 第 6 周目：霍德第 11–15 天扩（第 14 天结束 4 级），霍德 10 第 17 天打，304 第 18 天早上领。
STANDING = {5: [{"id": 304, "fromDay": 20}], 6: [{"id": 304, "fromDay": 18}], 7: [], 8: [], 9: [], 10: []}
STANDING_MISSIONS = STANDING[5]   # 旧名（第 5 周目）；按周目取用 standing_missions()


def standing_missions(run: int | None = None) -> list[dict]:
    return STANDING.get(run_of(run), [])


# 人员里程碑（plan.md 第 2.1 节 + 第 1 节"人员"列）：到这一天结束时的员工数。play 部署阶段按下一个里程碑雇人。
# 第 5 周目：第 31–32 天（104 黄昏）不雇人：主力 = 人数的一半，人多了 WAW 护甲就不够（prepare.waw_hire_cap 另有硬限）
STAFF_TARGETS = {5: 6, 10: 9, 20: 18, 25: 22, 30: 28, 32: 28, 36: 30, 44: 35}
# 第 6 周目（plan.md 1.4）：和 WAW 护甲门槛一致（validate 检查）。插件 Rules.MainAgents：主力 = max(3, (N+1)//2)，
# 黄昏日（导出的加班上限 ≥7）和提法列特核心日要 ceil(主力/2) 件 WAW+ 护甲穿在主力身上。
# 第 22 天 104：20 人 -> 主力 10 -> 5 件；仓库第 5 周目留下约 10 件（WAW_ARMOR_PLAN）。
STAFF_TARGETS_RUN6 = {5: 6, 10: 10, 15: 15, 22: 20, 25: 22, 30: 26, 35: 28, 40: 30, 45: 32}
# 第 7 周目（plan.md 第 0 节第 7 周目）：霍德核心奖励让新人主属性 45（III 级），L5 来得比第 6 周目快；第 30 天起 704 的午夜日、
# 第 37 天起核心日都是"黄昏日"（插件 WAW 门槛），人数按 WAW_ARMOR_PLAN[7] 卡住。
STAFF_TARGETS_RUN7 = {5: 6, 10: 10, 15: 15, 20: 20, 25: 24, 30: 28, 35: 30, 40: 34, 45: 36}
# 第 8 周目（plan.md 12.5）：同第 7 周目，第 35 天降到 30（WAW 护甲第 7 周目第 37–38 天随人丢了一半，见 WAW_ARMOR_PLAN[8]）。
# 第 46–48 天 34 人：第 45 天打红雾只剩 16 人；少雇几个、每人谨慎和勇气都补到 IV（第 46 天第 1 次 40 人，新人精神 55，白调律者两圈就恐慌）
STAFF_TARGETS_RUN8 = {5: 6, 10: 10, 15: 15, 20: 20, 25: 24, 30: 28, 35: 30, 40: 34, 45: 34, 48: 34}
# 第 9 周目（plan.md 12.21）：比纳核心要 40 人（play/binah.py：18 人输出、22 人解熔毁；蒙特卡洛按 40 人算），第 46–50 天不再招
# 第 21 天起部门一开就雇满（每个新开的部门 5 个位置，第 21 天 25、提法列特 2 开了 30、格布拉 35、赫塞德 40；plan_hires 按容量封顶）：
# LOB 有富余（第 21 天 29 点，雇 20 人只要 20 点），早雇的人能赶上第 21–30 天的长加班练到 L5（plan.md 12.25）。
STAFF_TARGETS_RUN9 = {5: 6, 10: 10, 15: 15, 20: 20, 25: 30, 30: 35, 35: 40, 40: 42, 45: 45, 48: 45}
STAFF = {5: STAFF_TARGETS, 6: STAFF_TARGETS_RUN6, 7: STAFF_TARGETS_RUN7, 8: STAFF_TARGETS_RUN8, 9: STAFF_TARGETS_RUN9, 10: STAFF_TARGETS_RUN9}

# 计划假定主力身上能穿的 WAW+ 护甲件数（{从这一天起: 件数}），validate 用它检查 STAFF 和门槛一致；实际件数由
# prepare.waw_hire_cap 在部署时按仓库现货和穿戴要求再卡一次（雇人不会把门槛推过现货）。
# 第 6 周目第 1 天：第 5 周目第 33 天部署时仓库有 10 件 WAW 护甲（荣耀之羽 ×2、黑天鹅 ×2、绿色枝干 ×2、猩红创痕 ×1、沉醉 ×3），
# 仓库跨周目保留；计划按 8 件算（留 2 件给死亡丢失），第 30 天起加大蘑菇荧光菌孢 ×3、月光 ×1 中的 2 件 -> 10。
# 第 7 周目：第 6 周目第 34 天仓库有 WAW 护甲 14 件、ALEPH 1 件，第 37–38 天死 40 多人（比纳核心没完成，死亡丢 E.G.O），
# 剩多少要第 1 天部署时核对（prepare.waw_hire_cap 按现货卡人数）；计划按第 6 周目同样的 8 / 10 件算。
# 第 8 周目：第 7 周目第 39 天部署前 equip.list（2026-12-15）只剩 WAW 护甲 5 件（荣耀之羽、绿色枝干、沉醉、月光、目灯）+ ALEPH 2 件
# （新星之声、Da Capo）= 7 件；第 31 天前要再买 1 件、第 36 天前再买 1 件（白名单里的大蘑菇 ×3、梦中的洋流 ×3、炎雀、月光女神，
# schedule.ARMOR_FARM）。开新档前按主控给的 equip.list 重核（plan.md 12.7）。
# 开新档前重核（第 7 周目第 40 天部署，2026-12-15）：第 39 天又死 12 人，荣耀之羽、Da Capo 随人丢了 -> WAW 护甲 4 件（绿色枝干、沉醉、
# 月光、目灯）+ ALEPH 1 件（新星之声）= 5 件；武器 WAW 5 件 + CENSORED。第 30 天前要买到 2 件（ARMOR_FARM）、第 31、36 天前各再 1 件；
# 实际招人由 prepare.waw_hire_cap 按现货卡（插件 day.start 也按现货拒绝），买不到时人数自动降；第 25 天部署时对照现货复核。
WAW_ARMOR_PLAN = {6: {1: 8, 30: 10}, 7: {1: 8, 30: 10}, 8: {1: 5, 30: 4, 31: 5, 33: 7, 36: 8}, 9: {1: 5, 30: 7, 36: 8}, 10: {1: 14}}
# 第 8 周目第 30 天重排（plan.md 12.11）：新星之声第 29 天随人丢了 -> 4 件；第 31 天用碧蓝新星的 193 PE 买回（150）= 5；
# 梦中的洋流（第 31 天进设施，观察已满，沉醉 40 PE ×2）做两天 = 7；绝望骑士（knowledge farm，还差 131 PE）= 8。
# 不够时不靠 force：prepare.deploy 按插件的 startBlockers 让排名低的人当天待命（bench_plan），至少留 DUSK_MIN_DEPLOY 人。
DUSK_MIN_DEPLOY = 16


def waw_armor_plan(day: int, run: int | None = None) -> int | None:
    t = WAW_ARMOR_PLAN.get(run_of(run))
    if not t:
        return None
    ds = [d for d in t if d <= day]
    return t[max(ds)] if ds else None


def main_count(n: int) -> int:
    """插件 Rules.MainAgents：主力 = 活着的人里等级高的一半，至少 3。"""
    return max(3, (n + 1) // 2)


def max_deploy(waw: int) -> int:
    """waw 件 WAW+ 护甲最多能部署几人而不被 day.start 拒绝（waw_needed 的反函数）：5 件 20 人、6 件 24、7 件 28、8 件 32。"""
    n = 4 * waw
    return n if waw >= 2 else 0


def waw_needed(n: int) -> int:
    """插件 PrepareCommands day.start：主力里没穿 WAW+ 的人数 ×2 > 主力数就拒绝开工 -> 至少 ceil(主力/2) 件。"""
    m = main_count(n)
    return (m + 1) // 2


# 霍德 304 预留（plan.md 2.2 第 4 步）：从这一天起、304 没完成时，部署阶段至少留这么多 LOB 给"补最后一级"
L5_RESERVE = {"fromDay": 15, "lob": 4, "mission": 304}
# 霍德 304 的 L5 候选。第 5 周目（plan.md 9.2 "候选"表，第 18 天定）：名字 -> 304 完成前日常只做的工作类型（None = 不限）。
# play：候选不做 WAW 以上、HE 成功率 <70% 不做（workday.pick_work）；304 完成前候选死亡就 day.restart（workday.key_deaths）。
L5_CANDIDATES = {"霍斯": None, "Kim Nari": "RW", "莱因哈特": "RB", "塔季扬娜": "RB", "罗伯特斯": "RB"}
# 第 6 周目（plan.md 1.5）：不按名字，fromDay 起每天取活着、还不到 L5 的属性等级和最高的 n 人（与 prepare.spare_lob_upgrades 的
# LOB 去向同一批人）。第 5 周目第 9–13 天专心练、天天加班时每人每天约 +1.2 级，第 14–17 天被打乱时只有 +0.4–0.7。
L5_POOL = {6: {"fromDay": 6, "n": 6}, 7: {"fromDay": 6, "n": 8}, 8: {"fromDay": 6, "n": 8}, 9: {"fromDay": 6, "n": 8}, 10: {"fromDay": 6, "n": 8}}


def l5_pool(day: int | None, run: int | None = None) -> dict | None:
    """这一天按等级和动态挑 L5 候选的设置（没有 = 按 L5_CANDIDATES 的名字）。"""
    p = L5_POOL.get(run_of(run))
    if not p or day is None or day < p["fromDay"]:
        return None
    return p


# 格布拉 703 的 ALEPH 目标（plan.md 2.3）：从这一天起，候选里出现就优先选；备选在后。
# 第 5 周目第 18 天重排（plan.md 第 9 节）：703 移到第 6 周目，不再加分。
# 第 6 周目（plan.md 1.6）：703 只剩 CENSORED、碧蓝新星、沉默乐团这一种组合（extract_risk late 23），三只都要抽到、都要 L5 + ALEPH 装备
# 才打得动，第 6 周目不做 703；提法列特核心（第 37–40 天）之后的第 41 天起才收，只为攒观察和 PE（第 7 周目 703、比纳 903）。
# 第 7 周目（plan.md 第 0 节第 7 周目）：第 18 天起收（extract_risk late 18）。第 18 天抽到的进聂扎克（当天扩建的部门），上层核心已完成，
# 不熔毁（CreatureOverloadManager.ActivateOverload:149）；抽取日 Day.aleph_hunt 没有目标就用二次提取（story.aleph_reroll）。
ALEPH_TARGETS_BY_RUN = {5: 99, 6: 41, 7: 18, 8: 18, 9: 99, 10: 99}       # 第 9 周目 703 已完成，不再为它收 ALEPH
# 从这一天起，收集日的候选里有能正常收的也拿去为缺的 ALEPH 重抽（story.aleph_reroll 的 free 分支；plan.md 12.2）。之前的收集日只在
# 三个候选全被拦时才重抽。第 7 周目 7 次 ALEPH 重抽 0 次抽到目标、3 次换来三个 never（大鸟、尸山 ×2）；第 8 周目第 28 天起
# （703 要在第 33–36 天打完，缺一只就整条路线停）才值得冒这个险。第 7 周目保留原行为（0），只加"目标已到齐不重抽"。
ALEPH_REROLL_URGENT = {7: 0, 8: 28}
# 各抽取日三扇门出 ALEPH 的概率（resources.assets 的 CreatureGenInfo.xml，显示第 n 天 = XML day n−1，第 40 天因 CalculateDay 进位用 40；
# 门先抽档位，再在该档没收过的里面均匀抽）。第 32 天三扇门全是 0：沉默乐团不可能出现，重抽只会白丢一组能收的（plan.md 12.11）。
ALEPH_DOORS = {28: (0.2, 0.2, 0.5), 32: (0.0, 0.0, 0.0), 33: (0.3, 0.3, 0.6), 36: (0.1, 0.2, 0.2), 37: (0.2, 0.2, 0.3),
               38: (0.4, 0.5, 0.6), 40: (0.1, 0.2, 0.2), 42: (0.2, 0.2, 0.3), 43: (0.4, 0.6, 0.7)}


def aleph_possible(day: int) -> bool:
    """这一天的抽取有没有可能出 ALEPH（表里没有的天按有）。"""
    return any(ALEPH_DOORS.get(day, (1.0,)))


ALEPH_TARGETS = {"codes": ("O-03-89", "O-03-93", "T-01-31"), "backup": ()}   # 显式写 "fromDay" 会覆盖按周目的值（单元检查用）


# 703 暂停开关（第 7 周目第 33 天三次失败后，主控 2026-12-14 定）：新打法（play/hod10.py、knowledge 的 703 条目）交付前，
# 703 不用逼出逃打法（provoke_missions 把它从当天任务里去掉）：不逼 ALEPH 出逃；三只按普通高危异想体处理——熔毁照常派人
# （knowledge meltdown_min_escape），日常按 knowledge 规则（work_drop / pe_priority / facility_sp_floor），出逃时能源够就收工
# （knowledge end_day_if_out：h10 不启用时它们算 roamer）。新打法交付时改成 False。
# 第 7 周目第 38 天部署买回 CENSORED 武器（plan.md 11.4b：补回后分两半集合 7/8 个落点 0 死）-> 放开；703 当天开工仍先按
# drain 模型算碧蓝新星（workday._drain_ideal），不过 drain_go 就整天不做 703。
# 第 8 周目第 33 天（2026-12-15）：703 当天空等击杀队恢复到 2700 秒超时，打法重做 -> 再次暂停，新打法交付时改回 False。
# 第 36 天：新打法（先打后攒，提交 6356424，plan 12.12）交付 -> 放开。
HOLD_703 = False


def provoke_missions(missions: tuple) -> tuple:
    """今天可以用逼出逃打法（play.hod10.pick_mission）做的任务：去掉暂停的（HOLD_703）。workday 和 prepare 共用。"""
    return tuple(m for m in missions if not (m == 703 and HOLD_703))


def aleph_targets(run: int | None = None) -> dict:
    """ALEPH_TARGETS 加上这个周目开始加分的天（ALEPH_TARGETS_BY_RUN；没有的周目按 late 23）。
    mission = 收集是为了哪个任务：它完成就不再重抽（story.aleph_reroll）。第 9 周目起是 903 和第 46 天的装备来源（WANT_903）。"""
    r = run_of(run)
    if r >= 9:
        return {"fromDay": min(WANT_903.values()), "urgentDay": 0, "codes": tuple(WANT_903), "backup": (), "mission": None}
    return {"fromDay": ALEPH_TARGETS_BY_RUN.get(r, 23), "urgentDay": ALEPH_REROLL_URGENT.get(r, 0), **ALEPH_TARGETS}
# 第 13 天"首批 WAW/ALEPH 只选清单里的"（plan.md 3.1 第 2 条，第 5 周目已过）：当时的 ALEPH 目标和备选
FIRST_HIGH_RISK = {"minRisk": "WAW", "codes": ("O-06-20", "O-03-89", "O-03-93", "T-01-31")}
# 霍德 10（一天镇压 4 种不同的异想体，HP 打到 0 才算）：第 18 天设施里能稳定逼出逃、L3 队伍打得动的只有亡蝶葬仪、雪橇鲁道夫，
# 惩戒鸟一打就狂暴、秒杀第一个出手的人（plan.md 9.1）。第 21 天两次抽取，TETH 以上只要这些：出逃条件可控、HP ≤270、TETH
# （被遗弃的杀人魔：结果差必出逃；宇宙碎片；空虚之梦；D-02-107）。焦化少女自爆不计数，不要。
# 第 25 天放宽（plan.md 9.3 表：Mission.cs 只数 HP 打到 0 的本体，任务 10 isGlobal、没有等级/失败条件）：加 小帮手 T-05-41、稻草人 F-01-87。
# 每个代码都要在 knowledge.HOD10 里有打法（tests/test_play.py test_hod10_whitelist）。
HOD10_ESCAPERS = {"minRisk": "TETH", "codes": ("T-01-54", "O-03-60", "T-02-99", "D-02-107", "T-05-41", "F-01-87")}
# 第 6 周目（plan.md 1.3）：9.3 白名单 + 第 5 周目实测打过的亡蝶葬仪 T-01-68、雪橇鲁道夫 F-02-49。
# ok 级（第 2 天起能收）：T-01-54、O-03-60、D-02-107、F-02-49；late 11（第 11 天起）：T-02-99、T-05-41、F-01-87、T-01-68。
HOD10_A = ("T-01-54", "O-03-60", "D-02-107", "F-02-49")
HOD10_B = ("T-02-99", "T-05-41", "F-01-87", "T-01-68")
HOD10_ESCAPERS_RUN6 = {"minRisk": "TETH", "codes": HOD10_A + HOD10_B}

# L5 成长（第 6 周目第 12 天主控决定）：第 11 天只有 1 名 L5，主力每天约 +0.6 级（计划按 1.2）。设施里只有 ZAYIN/TETH，
# 属性到 III 后它们的经验打折（等级系数），收容室又比人少。第 12–20 天抽取向 HE 倾斜（story.he_gain）：
# HE、风险表今天放行（ok 或 late 已到天、插件不拦）、L5 候选里有人对它某种工作的估计成功率 ≥ minProb（候选派工门槛
# workday.CAND_MIN_PROB）而该属性还没到 target 的，加 bonus。排在霍德 10 出逃者之后：霍德 10 第 12 天已凑齐 4 种，
# 第 13–20 天出逃者的加分从 80 降到 wantBonus（仍高于 bonus + HE/TETH 的风险分差 7）。
HE_TILT = {"fromDay": 12, "toDay": 20, "bonus": 35, "wantBonus": 50, "minProb": 0.7,
           "target": {"R": 5, "W": 5, "B": 5, "P": 3}}   # plan.md 2.2：R/W/B 练到 IV–V，正义留 II–III


def hod10_escapers(run: int | None = None) -> dict:
    return HOD10_ESCAPERS_RUN6 if run_of(run) >= 6 else HOD10_ESCAPERS


# 第 6 周目的 WAW+ 抽取白名单（Day.extract_only；plan.md 1.3）。黑天鹅之梦、白雪公主的苹果、贪婪之王、风云法师、绝望骑士、世界树
# 都是 never（extract_risk）。WAW 护甲仓库里已有约 10 件，104 只要 5 件，所以 104 前 WAW 只收不出逃、能多给护甲的：
# 大蘑菇 O-04-66（荧光菌孢 ×3，W2 B2，late 11）、月光女神 D-01-105（月光 ×1，B3，ok）。
# 104 之后加：炎雀 O-02-101（会自己回去的出逃者，荣耀之羽）、梦中的洋流 T-02-71（格布拉 15 的 WAW 镇压目标，200 HP；沉醉）。
# 第 41 天起再加 703 的三只 ALEPH（ALEPH_TARGETS）。
WAW_PRE104 = ("O-04-66", "D-01-105")
WAW_POST104 = WAW_PRE104 + ("O-02-101", "T-02-71")
EXTRACT_PRE104 = {"minRisk": "WAW", "codes": WAW_PRE104}
EXTRACT_POST104 = {"minRisk": "WAW", "codes": WAW_POST104}
EXTRACT_ALEPH = {"minRisk": "WAW", "codes": WAW_POST104 + ALEPH_TARGETS["codes"]}
# 第 7 周目第 18–20 天（L5 还少）：WAW 只收不出逃的，ALEPH 只收 703 的三只
EXTRACT_ALEPH_EARLY = {"minRisk": "WAW", "codes": WAW_PRE104 + ALEPH_TARGETS["codes"]}
# WAW 护甲（104 黄昏：插件要过半主力穿 WAW+，21 人时 11 名主力要 6 件；plan.md 9.6 来源表）。第 22 天设施里的 WAW 只有
# 黑天鹅之梦（护甲 50 PE ×2、观察 3、B3；观察 0、PE 2）和贪婪之王（no_work）。路线：
# - 日常派工：WAW+ 护甲没买满、日常能做的异想体加 bonus 分（workvalue.ego_need）；没观察的工作按 realtime.est_prob 估成功率；
# - 部署：这些异想体的观察只买到护甲要的等级（先买工作成功率区域，再 stat、defense），先买护甲，再买别的观察（prepare._observe）；
# - 抽取：WAW+ 护甲马上能买（观察够、PE 库存够）的候选加分（story.ego_gain）。
# 第 29 天起（梦中的洋流：观察 3 + 沉醉 40 PE，合计约 108 PE，要在第 30 天收工前攒够）：
# - 加分换成期望 PE：pePoint × 箱数 × p（每次工作得的 PE = 成功箱数；1 PE 按 2 点经验算），压过普通工作的经验分，
#   成功率高的人优先做（低属性的人做 WAW 经验多，按经验比会抢走它，第 29 天单元检查）；
# - 不扣"今天已做次数"的轮换分：成功率最高的人可以反复做；
# - WAW 过载（CreatureModel.GetRedusedWorkProbByCounter：同一熔毁等级内每做一次 −4%）不再一刀切跳过：
#   显示成功率已含这项扣减（插件 work.matrix），按扣减后的成功率照常估风险和加分。
ARMOR_FARM = {"minGrade": 4, "bonus": 4.0, "pePoint": 2.0,
              "observeFirst": ("work_r", "work_w", "work_b", "work_p", "stat", "defense")}


# 能源配额（StageTypeInfo.GetEnergyNeed 读的 energyVal；第 1–31 天取第 5 周目交接文件里每天的"能源 x/配额"），之后按 +40/天估。
ENERGY_QUOTA = {1: 15, 2: 30, 3: 45, 4: 60, 5: 80, 6: 80, 7: 100, 8: 120, 9: 140, 10: 170, 11: 170, 12: 190, 13: 210, 14: 230,
                15: 260, 16: 260, 17: 280, 18: 300, 19: 330, 20: 360, 21: 420, 22: 460, 23: 500, 24: 550, 25: 600, 26: 630,
                27: 660, 28: 700, 29: 740, 30: 800, 31: 840}
# 每名员工一天稳拿的能源（保守）：第 5 周目第 25 天 24 人拿满 600 还加班（25/人），第 6 周目第 10 天 10 人拿满 170 后加班到 L6。
ENERGY_PER_AGENT = 25
# LOB 先给候选（第 6 周目第 12 天主控决定，prepare.deploy）：人数到 目标 − STAFF_SLACK 以后，剩下的 LOB 先给等级和最高的
# 5 名候选加点，再雇满；但不少于配额要的人数（staff_floor）。
STAFF_SLACK = 2


def energy_quota(day: int) -> int:
    if day in ENERGY_QUOTA:
        return ENERGY_QUOTA[day]
    last = max(ENERGY_QUOTA)
    return ENERGY_QUOTA[last] + 40 * max(0, day - last)


def staff_floor(day: int) -> int:
    """拿满当天能源配额至少要的人数：ceil(配额 / ENERGY_PER_AGENT)。"""
    return -(-energy_quota(day) // ENERGY_PER_AGENT)


def soft_staff_target(day: int, run: int | None = None) -> int | None:
    """LOB 先给候选之前雇到的人数：max(里程碑 − STAFF_SLACK, staff_floor)，不超过里程碑。没有表的周目返回 None。"""
    t = staff_target(day, run)
    if t is None or run_of(run) < 6:     # 第 5 周目照旧先雇满
        return t
    return min(t, max(t - STAFF_SLACK, staff_floor(day)))


# 考验从哪天起出现（OrdealGenInfo.GenerateOrdeals：游戏内 day 从 0 数，day >= _dawnAdditionDay 5 / _noonAdditionDay 10 /
# _duskAdditionDay 20 / _midnightAdditionDay 25；_endingDay 49 当天没有考验）。键是显示的第几天（= 游戏 day + 1）。
ORDEAL_FROM_DAY = {"DAWN": 6, "NOON": 11, "DUSK": 21, "MIDNIGHT": 26}
ORDEAL_ENDING_DAY = 50


def ordeal_possible(day: int | None, level: str) -> bool:
    """这一天会不会生成 level（DAWN/NOON/DUSK/MIDNIGHT）的考验。day 不知道时按会（保守）。
    上层核心日 NOON 以上不触发（CreatureOverloadManager.CheckOrdealActivate），但正午照常，这里不区分。"""
    if day is None:
        return True
    return day != ORDEAL_ENDING_DAY and day >= ORDEAL_FROM_DAY[level]


def staff_target(day: int, run: int | None = None) -> int | None:
    """day 当天部署时应补到的人数：下一个（含当天）里程碑。没有表的周目返回 None。"""
    t = STAFF.get(run_of(run))
    if not t:
        return None
    for d in sorted(t):
        if day <= d:
            return t[d]
    return max(t.values())


@dataclass
class Day:
    day: int
    expand: tuple = ()
    cores: tuple = ()
    core_required: bool = False
    mission: int | None = None
    makeup: tuple = ()
    overtime_cap: int | None = None
    mission_cap: int | None = None    # mission 还没完成时的加班上限（104：8）；完成后按 overtime_cap。导出给插件的是两者中大的
    extract: str = ""
    extract_only: dict | None = None
    extract_want: tuple = ()  # 今天抽取要优先的代码（story.score_candidate +want_bonus）：第 6 周目霍德 10 的出逃者
    want_bonus: int | None = None   # extract_want / 补做霍德 10 出逃者的加分；None = story.HOD10_BONUS（80）
    he_bonus: int = 0         # HE 练级加分（HE_TILT）：风险表今天放行的 HE、能给 L5 候选缺的属性出经验（≥70% 成功）的候选
    task: str = ""          # 表格"任务 / 核心"列
    ordeal: str = ""
    staffing: str = ""
    observed_only: bool = False  # 904 要设施里每一只（含工具）观察都满：没满的候选重扣（story.score_candidate），extract_want 里的除外
    aleph_hunt: bool = False  # 703 的 ALEPH 收集日：三个候选里没有目标就用二次提取（story.aleph_reroll，第 7 周目）


def _rows(spec):
    days = {}
    for d in spec:
        days[d.day] = d
    return days


def _run5() -> dict[int, Day]:
    # 上层第 6–20 天（游戏规则，第 5 周目实测 expand options）：耶索德要马库特满级，霍德和聂扎克都要耶索德满级，
    # 所以第 6–10 天只能扩耶索德；第 11 天霍德、聂扎克都可扩，计划把聂扎克放在前面，当天已扩聂扎克，
    # 插件又要求先把已开放未满级的扩满 -> 第 11–15 天聂扎克、第 16–20 天霍德（霍德 4 级在第 19 天结束时，304 第 20 天早上才能领）
    yes, net, hod = ("YESOD",), ("NETZACH", "HOD"), ("HOD", "NETZACH")
    # 中层第 26–35 天：赫塞德/提法列特先后不影响任务
    # 中层扩建：游戏要求先扩满提法列特（第 21 天实测只有它可扩），之后格布拉、赫塞德
    che, tip = ("GEBURAH", "CHESED"), ("CHESED", "GEBURAH")
    # 上层核心的机动日：还没打的按 霍德 → 马库特 → 耶索德 的顺序（聂扎克由插件的 coreAfter 保证在霍德之后）
    UP_LEFT = ("HOD", "MALKUT", "YESOD")
    D = Day
    spec = [
        D(1, ("MALKUT",), extract="（已过）"), D(2, ("MALKUT",), extract="（已过）"),
        D(3, ("MALKUT",), overtime_cap=None, extract="推荐老妇人（不出逃，霍德核心日安全）", task="无", ordeal="无",
          staffing="全员穿仓库里最好的护甲；花光 PE"),
        D(4, ("MALKUT",), extract="工具日"),
        D(5, ("MALKUT",), extract="—", staffing="6 人"),
        D(6, yes, overtime_cap=6, extract="记忆日", ordeal="黎明（L2 结束）"),
        *[D(d, yes, overtime_cap=6, extract="第 9 天工具" if d == 9 else "", ordeal="黎明",
            staffing="3 人到 L2，全员 TETH 护甲" if d == 9 else "") for d in (7, 8, 9)],
        D(10, yes, overtime_cap=6, extract="—", task="培养 L5 候选（304 第 20 天起可领）", ordeal="黎明",
          staffing="9 人；锁定 6 名 L5 候选（第 2 节）"),
        D(11, net, overtime_cap=5, extract="记忆日", ordeal="黎明、正午"),
        *[D(d, net, overtime_cap=5 if d == 12 else 6, extract={13: "首批 WAW/ALEPH", 14: "工具"}.get(d, ""),
            extract_only=FIRST_HIGH_RISK if d == 13 else None,
            ordeal="黎明、正午", staffing="主力 HE 护甲" if d == 14 else "") for d in (12, 13, 14)],
        D(15, net, overtime_cap=6, extract="—", staffing="12–14 人；候选平均属性等级和 ≥12"),
        D(16, hod, overtime_cap=6, extract="记忆日", ordeal="正午"),
        D(17, hod, overtime_cap=6, task="凑 5 名 L5", ordeal="正午"),
        # ---- 第 18 天重排（plan.md 第 9 节）：上层核心的三道关口是 马库特 104（黄昏）、霍德 10（一天镇压 4 种）、霍德 304（5 名 L5）。
        # 104 是总闸门：四个上层核心任务都要求马库特 4 个任务完成（聂扎克经由霍德 305）。霍德 10 没完成，304 领不到。
        D(18, hod, overtime_cap=6, extract="（已抽 O-01-64 贪婪之王：第 9.4 节）",
          task="L5：Kim Nari 做 R/W 到 L5；莱因哈特、塔季扬娜、罗伯特斯 练 R/B；黑天鹅攒 PE", ordeal="正午",
          staffing="霍德部门 ≥3 人"),
        D(19, hod, makeup=(10,), overtime_cap=6, extract="工具",
          task="L5 冲刺（剩余 LOB 全给候选）；买黑天鹅护甲", ordeal="正午", staffing="莱因哈特 L5"),
        D(20, hod, makeup=(10,), overtime_cap=6, extract="—",
          task="L5 冲刺；摸清亡蝶葬仪、雪橇鲁道夫的出逃触发（霍德 10）", ordeal="正午", staffing="18 人；3 名 L5"),
        # 黄昏推迟：插件在加班上限 ≥7 的日子要求过半主力穿 WAW 护甲（day.start、加班都拦），第 18 天只有 1 件
        D(21, ("TIPERERTH1",), makeup=(10,), overtime_cap=6, extract="记忆日，抽 2：要易杀的出逃者",
          extract_only=HOD10_ESCAPERS, task="104 推迟（WAW 护甲不够）；新出逃者买齐观察", ordeal="正午"),
        # 第 21 天实测：设施里可镇压的出逃者只有 3 种（宇宙碎片、亡蝶葬仪、雪橇鲁道夫），第 22 天两次抽取都没出逃者 -> 霍德 10 推到第 24 天
        D(22, ("TIPERERTH1",), makeup=(10,), overtime_cap=6, extract="抽 2（含工具）",
          task="练级、攒 WAW 护甲 PE（104 需要过半主力穿 WAW）", ordeal="正午", staffing="4 名 L5"),
        D(23, ("TIPERERTH1",), makeup=(10, 304), overtime_cap=6, extract="抽 2：要易杀的出逃者（凑霍德 10 第 4 种）",
          extract_only=HOD10_ESCAPERS, task="设施里有 4 种可镇压出逃者就试霍德 10（play.hod10）；否则练级、攒 WAW 护甲", ordeal="正午",
          staffing="5 名 L5；WAW 护甲 ≥4 件"),
        # 第 23 天实测：三次抽取都没白名单出逃者；白雪公主的苹果（计数器 1，HP 800，免疫黑、怕白）可当第 4 种 -> 第 24 天试，第 25 天强制
        D(24, ("TIPERERTH1",), makeup=(10, 304), overtime_cap=6, extract="抽 2（含工具）：要易杀的出逃者，或观察已够、有 PE 库存的 WAW 护甲来源",
          extract_only=HOD10_ESCAPERS, task="凑够 4 种可镇压出逃者（含白雪公主的苹果）就打霍德 10；否则攒 WAW 护甲", ordeal="正午"),
        # 第 24 天实测：白雪公主的苹果打不动（藤蔓黑伤，60 秒只掉 256 HP）；可镇压出逃者仍只有 3 种。
        # 霍德 10 取决于抽取运气，不设强制任务日：凑够 4 种的补做日自动打（play.hod10），第 30 天前必须完成（304 → 第 32 天霍德核心）
        D(25, ("TIPERERTH1",), makeup=(10, 304), overtime_cap=6, extract="抽 2：要易杀的出逃者（HOD10_ESCAPERS）",
          extract_only=HOD10_ESCAPERS, task="凑够 4 种可镇压出逃者就打霍德 10；否则攒 WAW 护甲、冲 L5", ordeal="正午"),
        D(26, che, makeup=(304, 10), overtime_cap=6, extract="记忆日", task="攒 WAW 护甲（第 23 天实测第 26 天最多 4–5 件）"),
        D(27, che, makeup=(10, 304), overtime_cap=6, extract="抽 2：易杀的出逃者优先（霍德 10），其次观察已够、有 PE 库存的 WAW 护甲来源",
          extract_only=HOD10_ESCAPERS,
          task="攒 WAW 护甲（104 要过半主力穿 WAW）"),
        # 第 28 天实测：小红帽雇佣兵 6 秒打死两名 L5，霍德 10 没有第 4 种 -> 霍德 10 只在抽到白名单出逃者后打（霍德/聂扎克核心大概率留第 6 周目）
        # WAW 护甲第 30 天最多 6 件（主力 14 人要 7 件），第 7 件靠梦中的洋流（还要 108 PE）-> 104 第 31 天打、32 天补打；耶索德、马库特核心 33–34
        D(28, che, makeup=(10, 304), overtime_cap=6, extract="（已抽梦中的洋流）",
          task="霍德 10 试打（小红帽雇佣兵 6 秒打死两名 L5 -> 失败重开，按普通日通关）", ordeal="正午"),
        *[D(d, che, makeup=(10, 304), overtime_cap=6, extract={29: "（已抽工具）", 30: "抽 2：易杀的出逃者优先（霍德 10）"}[d],
            extract_only=HOD10_ESCAPERS if d == 30 else None,
            task="攒 WAW 护甲（梦中的洋流：观察 3 + 沉醉 40 PE）；抽到第 4 种可镇压出逃者就打霍德 10", ordeal="正午")
          for d in (29, 30)],
        # 第 31 天实测：部署雇到 30 人 -> 主力 15 人要 8 件 WAW，只有 7 件；沉醉 #2 差 8 PE -> 第 31 天攒 PE，104 第 32 天
        D(31, tip, makeup=(10, 304, 15), overtime_cap=6, extract="记忆日",
          task="攒梦中的洋流 PE（沉醉 #2，40 PE），第 32 天部署买第 8 件 WAW 护甲", ordeal="正午"),
        # 第 32 天实测：104 三次失败（连锁出逃：贪婪之王、次元衍射变体、小红帽雇佣兵；没走到黄昏），重开额度用完
        # -> 第 32 天按普通日稳妥通关（不打霍德 10：小红帽会跟着出逃）；104 第 33 天；第 34/35 天耶索德、马库特核心
        D(32, tip, makeup=(304, 15), overtime_cap=6, extract="（已抽稻草人）",
          task="普通日稳妥通关（今天已无重开额度）；不打霍德 10", ordeal="正午"),
        D(33, tip, mission=104, makeup=(304, 15), overtime_cap=8, extract="高危：不收能出逃的 WAW/ALEPH",
          task="**马库特 104：推到熔毁 8 打赢黄昏**（琥珀黄昏 → day.restart；过半主力穿 WAW）", ordeal="黄昏"),
        D(34, tip, cores=UP_LEFT + ("NETZACH",), core_required=True, makeup=(304, 15), overtime_cap=6, extract="工具",
          task="**核心：耶索德**（熔毁 6 + 能源满通关；104 第 33 天没完成则主控改计划）", ordeal="按核心"),
        D(35, tip, cores=UP_LEFT + ("NETZACH",), core_required=True, makeup=(15,), overtime_cap=6, extract="—",
          task="**截止**：**核心：马库特**（读收容室显示的真实工作类型）或补耶索德；霍德、聂扎克留第 6 周目", staffing="26 人；8 名 L5"),
        # 下层：第 5 周目打不了下层核心（要中层三个），先扩比纳是为了比纳 902（第 38 天早上可领）
        D(36, ("BINAH",), makeup=(15,), overtime_cap=6, extract="记忆日",
          task="早上应领到 505（上层 4 核心已完成）"),
        *[D(d, ("BINAH",), cores=("TIPERERTH1",), makeup=(902, 15) if d >= 38 else (15,), overtime_cap=6,
            extract={38: "高危", 39: "工具", 40: "—"}.get(d, ""),
            task="可选：**提法列特核心**（熔毁 10、会遇午夜；8 名 L4+ 穿 WAW 才开）；否则 " + ("比纳 902（收工时一人带 4 件饰品）" if d >= 38 else "练级"),
            ordeal="午夜（开核心时）") for d in (37, 38, 39, 40)],
        D(41, ("CHOKHMAH",), makeup=(902, 15), overtime_cap=6, extract="记忆日", task="机动：902 / 15 / 练级 / 图鉴"),
        *[D(d, ("CHOKHMAH",), makeup=(902, 15), overtime_cap=6, extract={43: "高危", 44: "工具"}.get(d, ""),
            task="机动：902 / 15 / 练级；PE 换第 6 周目要的 E.G.O、补观察") for d in (42, 43, 44)],
        D(45, ("CHOKHMAH",), makeup=(902, 15), overtime_cap=6, extract="—",
          task="第 5 周目最后一天；结算后主控备份、开第 6 周目"),
    ]
    return _rows(spec)


def _run6() -> dict[int, Day]:
    """第 6 周目（plan.md 第 1 节）：新游戏第 1 天起。全局任务进度接着第 5 周目：马库特 104、霍德 10（霍德开放后才计数）、
    格布拉 14（格布拉开放后）进行中；耶索德 404、聂扎克 204、提法列特 504、赫塞德 804 已完成，等各自的核心任务。
    实际：霍德 10 第 17 天、104 第 22 天、上层 4 核心第 23–27 天都已完成（第 31 天重订）。
    第 31–45 天：格布拉 14（31）、15（32）、提法列特核心（37 必开，没过就 38–40、42–45 再打）、比纳 902（38 起）。
    703 不做（只有一种 ALEPH 组合，见 ALEPH_TARGETS），格布拉/赫塞德/下层核心留第 7 周目以后；第 46 天起不进（plan.md 1.9）。"""
    D = Day
    hod, net = ("HOD", "NETZACH"), ("NETZACH", "HOD")
    geb, che = ("GEBURAH", "CHESED"), ("CHESED", "GEBURAH")
    want_a = HOD10_A
    want_b = HOD10_A + HOD10_B
    spec = []
    # ---- 第 1–10 天：A 阶段（黎明第 6 天起）。候选（L5_POOL）第 6 天起只做 ≥70% 的 HE；天天加班到 L5/L6 ----
    for d in range(1, 11):
        spec.append(D(
            d, ("MALKUT",) if d <= 5 else ("YESOD",),
            overtime_cap=5 if d <= 5 else 6,
            extract={1: "固定：一罪与百善", 4: "工具", 5: "—（马库特→5）", 9: "工具", 10: "—（耶索德→5）"}.get(
                d, "霍德 10 出逃者优先（ok 级 4 种）"),
            extract_want=want_a if d not in (1, 4, 5, 9, 10) else (),
            extract_only=EXTRACT_PRE104 if d not in (1, 4, 5, 9, 10) else None,
            task={1: "全员穿仓库里最好的护甲（WAW 护甲跨周目保留）；花光 PE", 6: "L5 候选（等级和前 6）只做 ≥70% 的 HE，天天加班",
                  10: "霍德 10 出逃者 ≥2 种"}.get(d, ""),
            ordeal="" if d <= 5 else "黎明",
            staffing={5: "6 人", 10: "10 人；候选等级和 ≥10"}.get(d, "")))
    # ---- 第 11–20 天：先扩霍德（霍德 10 在霍德开放后才计数；霍德部门有经验加成），再扩聂扎克 ----
    for d in range(11, 21):
        h10_day = d == 17
        spec.append(D(
            d, hod if d <= 15 else net,
            mission=10 if h10_day else None,
            makeup=(10,) if d >= 18 else (),
            overtime_cap=6,
            extract={14: "工具", 15: "—（霍德→5）", 18: "高危日：WAW 只收不出逃的", 19: "工具", 20: "—（聂扎克→5）",
                     13: "高危日：WAW 只收不出逃的；霍德 10 出逃者优先"}.get(d, "霍德 10 出逃者优先（8 种）" if d <= 17 else ""),
            extract_want=want_b if d <= 17 and d not in (14, 15) else (),
            want_bonus=HE_TILT["wantBonus"] if d > HE_TILT["fromDay"] else None,
            he_bonus=HE_TILT["bonus"] if HE_TILT["fromDay"] <= d <= HE_TILT["toDay"] else 0,
            extract_only=EXTRACT_PRE104 if d not in (14, 15, 19, 20) else None,
            task={11: "霍德 10 开始计数（霍德开放）", 16: "设施里应有 ≥4 种霍德 10 出逃者",
                  17: "**霍德 10：一天镇压 4 种**（play.hod10；击杀队 4 名 L3+ 穿 HE 以上）",
                  18: "霍德 10 没完成就补；304 起领（5 名 L5，常驻任务）", 20: "WAW 护甲配给 B2/B3/W3/R3 的主力"}.get(d, ""),
            ordeal="黎明、正午",
            staffing={15: "15 人；L3+ ≥8", 20: "20 人；3 名 L5，L4+ ≥8；WAW 护甲 ≥5 人能穿"}.get(d, "")))
    # ---- 第 21–30 天：中层先扩提法列特（游戏规则），再格布拉（14/15）、赫塞德 ----
    UP = ("YESOD", "MALKUT", "HOD", "NETZACH")   # 104 后先开的两个最简单（各 2/10），霍德 6/10 等 304，聂扎克在霍德之后
    for d in range(21, 31):
        ex = ("TIPERERTH1",) if d <= 25 else geb
        mem = (d - 1) % 5 == 0
        tool = d == 29
        if d == 21:
            row = D(d, ex, makeup=(10, 304), overtime_cap=6, extract="记忆日，抽 2：WAW 只收不出逃的",
                    extract_only=EXTRACT_PRE104,
                    task="104 前一天：WAW 护甲配给主力、全员回满；霍德 10/304 补做", ordeal="正午",
                    staffing="20 人；主力 10 人里 ≥5 人穿 WAW")
        elif d == 22:
            row = D(d, ex, mission=104, makeup=(304,), overtime_cap=6, mission_cap=8,
                    extract="抽 2（含工具）：WAW 只收不出逃的", extract_only=EXTRACT_PRE104,
                    task="**马库特 104：推到熔毁 8 打赢黄昏**（零出逃日；琥珀黄昏 → day.restart）", ordeal="黄昏",
                    staffing="20 人（不雇人推高门槛：waw_hire_cap）")
        elif mem:
            row = D(d, ex, makeup=(304, 10, 14), overtime_cap=6, extract="记忆日",
                    extract_only=EXTRACT_POST104,
                    task="记忆日（不能开核心）：304 / 格布拉 14 补做、练级", ordeal="正午")
        else:
            row = D(d, ex, cores=UP, core_required=True, mission=104, mission_cap=8,
                    makeup=(304, 10) + ((14, 15) if d >= 27 else ()), overtime_cap=6,
                    extract="工具" if tool else ("—（提法列特→5）" if d == 25 else "—（格布拉→5）" if d == 30 else
                                               "抽 2（含工具）" if d == 24 else "高危日，抽 2：WAW 只收白名单" if d == 23 else
                                               "高危日：WAW 只收白名单" if d == 28 else ""),
                    extract_only=None if tool or d in (25, 30) else EXTRACT_PRE104 if d <= 25 else EXTRACT_POST104,
                    task={23: "**核心：耶索德**（104 第 22 天完成时；否则今天补 104）",
                          24: "**核心：马库特**（读收容室显示的真实工作类型）",
                          25: "**核心：霍德**（要 304；没完成就按顺延）",
                          27: "**核心：聂扎克**（霍德核心之后）"}.get(d, "机动：没打完的上层核心 / 104 补打；否则 304、格布拉 14/15"),
                    ordeal="按核心（104 未完成时黄昏）",
                    staffing={25: "22 人；5 名 L5", 30: "26 人；8 名 L5；WAW 护甲 10 件"}.get(d, ""))
        spec.append(row)
    # ---- 第 31–45 天（第 31 天重订，plan.md 1.9）：上层 4 核心第 23–27 天已完成，304/104/10 已完成。
    # 本周目能拿到的：格布拉 14（31）、15（32）、提法列特核心（37，38–40/42–45 顺延）、比纳 902（38 起）。格布拉 703 要设施里同时有
    # 3 种能打到 HP 0 的 ALEPH（只剩 CENSORED、碧蓝新星、沉默乐团，后两只第 41 天起才收）-> 703/704、格布拉/赫塞德核心、下层核心
    # 都留第 7 周目以后；真结局最早第 8 周目（一周目只能打一个下层核心，第 49 天早上两个都要）。
    tip = ("TIPERERTH1",)
    rest = "机动：格布拉 14/15 补做；否则练级、攒 PE（第 7 周目要的 E.G.O）、补观察"
    spec += [
        D(31, che, mission=14, overtime_cap=6, extract="记忆日（已过）", extract_only=EXTRACT_POST104,
          task="**格布拉 14：一天镇压 5 次 ≤HE**（play.hod10 逼出逃 + 击杀队；可重复同一只）", ordeal="黎明、正午",
          staffing="27 人"),
        D(32, che, mission=15, makeup=(14,), overtime_cap=6, extract_only=EXTRACT_POST104,
          task="**格布拉 15：一天镇压 5 次 WAW**（次元衍射变体：结果差逼出逃；穿 WAW 护甲的 L5 白伤击杀队）；14 没完成则今天补 14",
          ordeal="黎明、正午"),
        D(33, che, makeup=(14, 15), overtime_cap=6, extract="高危日：WAW 只收白名单", extract_only=EXTRACT_POST104,
          task=rest, ordeal="黎明、正午"),
        D(34, che, makeup=(14, 15), overtime_cap=6, extract="工具", task=rest, ordeal="黎明、正午"),
        D(35, che, makeup=(14, 15), overtime_cap=6, extract="—（赫塞德→5）", task=rest, ordeal="黎明、正午",
          staffing="28 人"),
        # 下层：侯克玛只剩 1005 核心（要中层三个，本周目做不到），先扩比纳推进 902–904（第 7、8 周目的比纳核心少等几天）
        D(36, ("BINAH",), makeup=(14, 15), overtime_cap=6, extract="记忆日", extract_only=EXTRACT_POST104,
          task="提法列特核心前一天：全员回满、WAW 护甲配给主力；格布拉 14/15 补做", ordeal="黎明、正午"),
        D(37, ("BINAH",), cores=tip, core_required=True, extract_only=EXTRACT_POST104,
          task="**核心：提法列特**（熔毁 10 自动结束，不看能源；L6–7 黄昏、L8 午夜）。第 37 天三次重开用完（紫色、琥珀午夜），第 4 次按普通日打（force 跳过核心，加班到 6），核心挪到第 38 天",
          ordeal="黄昏、午夜", staffing="30 人；主力 15 人里 ≥8 人穿 WAW"),
        *[D(d, ("BINAH",), cores=tip if d == 38 else (), core_required=d == 38, makeup=(902, 14, 15), overtime_cap=6,
            extract={38: "高危日：WAW 只收白名单", 39: "工具", 40: "—（比纳→5）"}[d],
            extract_only=EXTRACT_POST104 if d == 38 else None,
            # 第 38 天第 4 次（重开用完、按普通日打）阴熔毁超时，阴阳出逃死 19 名 L5（38 -> 19）。19 人 + 新雇的 L1 配不齐
            # 提法列特核心要的留守、熔毁处理和推槽（38 人时也没过）-> 第 39–40 天不开核心，补员、练级；核心挪到第 42–45 天
            task=("恢复日（第 38 天死 19 人）：不开核心，补员练级、收工时雇满；902 / 格布拉 15 机动" if d != 38 else
                  "**提法列特核心**没过就再打（熔毁 10 自动结束，不看能源；L6–7 黄昏、L8 午夜；午夜三种颜色都不打，日常派工照常、"
                 "再开约 13 次工作到 L10 过关，play/midnight.py；琥珀黄昏：全员进收容室待命、只做所在收容室的异想体推熔毁，估计死亡 >3 才重开，"
                 "play/dusk.py amber_*；重开 3 次用完，最后一次自动不开核心按普通日打，prepare.core_fallback）；过了就 比纳 902（收工时一人带 4 件饰品）、格布拉 15"),
            ordeal="核心日黄昏、午夜" if d == 38 else "黎明、正午", staffing="30 人" if d == 40 else "") for d in (38, 39, 40)],
        D(41, ("CHOKHMAH",), makeup=(902, 904, 15), overtime_cap=6, extract="记忆日：起收 703 的 ALEPH（攒观察/PE，第 7 周目用）",
          extract_only=EXTRACT_ALEPH, task="机动：902 / 904 / 格布拉 15 / 练级 / 图鉴", ordeal="黎明、正午"),
        *[D(d, ("CHOKHMAH",), cores=tip, core_required=True, makeup=(902, 904, 15), overtime_cap=6,
            extract={43: "高危日：703 的 ALEPH 优先", 44: "工具", 45: "—（侯克玛→5）"}.get(d, ""),
            extract_only=None if d in (44, 45) else EXTRACT_ALEPH,
            task=("第 6 周目最后一天；结算后主控备份，不进第 46 天" if d == 45 else
                  "提法列特核心没过就再打（同第 38–40 天：午夜推到 L10、琥珀黄昏进收容室推、重开用完自动不开核心）；"
                  "否则 902 / 904 / 格布拉 15；PE 换第 7 周目要的 E.G.O"),
            ordeal="黎明、正午（核心日黄昏、午夜）", staffing="32 人" if d == 45 else "") for d in (42, 43, 44, 45)],
    ]
    return _rows(spec)


def _run7() -> dict[int, Day]:
    """第 7 周目（plan.md 第 0 节"第 7 周目"）：新游戏第 1 天起。全局进度接着第 6 周目：上层 4 核心、格布拉 14/15、提法列特 504、
    赫塞德 16–18/804、比纳 901、侯克玛 1001–1004 已完成；格布拉 703、提法列特 505（核心）进行中（第 6 周目若打完提法列特核心则已完成）。
    目标：703 -> 704 -> 赫塞德核心 805、格布拉核心 705、提法列特核心 505（没完成的话）-> 侯克玛核心 1005（先扩侯克玛）。
    比纳核心和第 46–50 天留第 8 周目（一周目只能打一个下层核心）。
    - 第 1–20 天：没有上层任务和核心，只发育（L5、WAW 护甲、ALEPH 的 PE）；第 18 天起收 703 的三只 ALEPH（进聂扎克，不熔毁）。
    - 第 26 天格布拉开放起 703 才计数（进行中的任务只在部门开放时计数，MissionManager.OnStageStart）：非核心日都挂 703 补做，
      三只都在设施里的那天 play.hod10 自动开打（hod10.active：种类够才启用）。
    - 704 要格布拉开放度 4（第 29 天结束）才能领，而且要 703 先完成：第 30 天起每个非核心日 mission=704、mission_cap 9（午夜在 L8 槽满时来）；
      没领到（remain）时 schedule.mission_open 为假，play 按 overtime_cap 6 打。
    - 第 37–45 天（41 记忆日除外）核心日：按 赫塞德、提法列特、格布拉 的顺序开第一个开得了的；赫塞德 805 要 704 完成 + 格布拉开放度 5，
      格布拉 705 要赫塞德核心任务已领取（MissionManager 硬编码）。一个都开不了时按普通日打 703/704。第 42 天起加侯克玛（1005 要中层三核心）。"""
    D = Day
    hod, net = ("HOD", "NETZACH"), ("NETZACH", "HOD")
    geb, che = ("GEBURAH", "CHESED"), ("CHESED", "GEBURAH")
    mid_cores = ("CHESED", "TIPERERTH1", "GEBURAH")
    hunt = "703 收集日：ALEPH 目标优先（CENSORED、碧蓝新星、沉默乐团），三个候选里没有就二次提取"
    spec = []
    # ---- 第 1–10 天：马库特、耶索德。黎明第 6 天起；L5 候选（L5_POOL 8 人）只做 ≥70% 的 HE ----
    for d in range(1, 11):
        spec.append(D(
            d, ("MALKUT",) if d <= 5 else ("YESOD",),
            overtime_cap=5 if d <= 5 else 6,
            extract={1: "固定：一罪与百善", 4: "工具", 5: "—（马库特→5）", 9: "工具", 10: "—（耶索德→5）"}.get(d, ""),
            extract_only=EXTRACT_PRE104 if d not in (1, 4, 5, 9, 10) else None,
            task={1: "全员穿仓库里最好的护甲（E.G.O 跨周目保留）；核对 WAW/ALEPH 库存和 ALEPH 的 PE；花光 PE",
                  6: "L5 候选（等级和前 8）只做 ≥70% 的 HE，天天加班"}.get(d, ""),
            ordeal="" if d <= 5 else "黎明",
            staffing={5: "6 人", 10: "10 人"}.get(d, "")))
    # ---- 第 11–20 天：霍德、聂扎克（顺序无所谓：上层任务都已完成）。第 18 天起收 703 的 ALEPH ----
    for d in range(11, 21):
        h = d == 18
        spec.append(D(
            d, hod if d <= 15 else net, overtime_cap=6,
            extract={13: "高危日：WAW 只收不出逃的", 14: "工具", 15: "抽 1（霍德→5：抽到的进等待队列，第 16 天放进聂扎克）",
                     16: "—（第 15 天抽到的还在等待队列，游戏不出抽取）",
                     18: hunt + "（进聂扎克：上层核心已完成，不熔毁）", 19: "工具", 20: "—（聂扎克→5）"}.get(d, ""),
            extract_only=EXTRACT_ALEPH_EARLY if d >= 18 and d not in (19, 20) else
            EXTRACT_PRE104 if d not in (14, 15, 16, 19, 20) else None,
            aleph_hunt=h,
            he_bonus=HE_TILT["bonus"] if HE_TILT["fromDay"] <= d <= HE_TILT["toDay"] else 0,
            task={18: "ALEPH 进设施后：碧蓝新星不做日常（no_work）；CENSORED（只派 L5）、沉默乐团只做算过安全的工作攒 PE"
                      "（knowledge work_drop/pe_priority）；上层部门不熔毁；紫色黎明要在自爆前打掉（自爆清零本部门计数器）",
                  20: "WAW 护甲配给 L5"}.get(d, ""),
            ordeal="黎明、正午",
            staffing={15: "15 人", 20: "20 人；L5 ≥6"}.get(d, "")))
    # ---- 第 21–25 天：提法列特（中层必须先扩）。第 23、24 天 ALEPH 收集 ----
    for d in range(21, 26):
        spec.append(D(
            d, ("TIPERERTH1",), overtime_cap=6,
            extract={21: "记忆日，抽 2：WAW 只收白名单", 23: "高危日，" + hunt, 24: "抽 2（含工具）；" + hunt,
                     25: "—（提法列特→5）"}.get(d, ""),
            extract_only=None if d == 25 else EXTRACT_ALEPH,
            aleph_hunt=d in (23, 24),
            task={23: "ALEPH 进提法列特会熔毁：碧蓝新星 W5 B5（自律数值 ≥78）、CENSORED L5 的留守/处理人（workday.melt_keepers、realtime travel_s）"}.get(d, ""),
            ordeal="黎明、正午", staffing={25: "24 人"}.get(d, "")))
    # ---- 第 26–36 天：格布拉先扩（703 第 26 天起计数、704 第 30 天起能领），再赫塞德；第 36 天侯克玛 1（记忆日）----
    for d in range(26, 37):
        m704 = d >= 30
        spec.append(D(
            d, geb if d <= 30 else che if d <= 35 else ("CHOKHMAH",),
            mission=704 if m704 else None, mission_cap=9 if m704 else None,
            makeup=(703,), overtime_cap=6,
            extract={26: "记忆日：WAW 只收白名单", 28: "高危日，" + hunt, 29: "工具",
                     30: "抽 1（格布拉→5：抽到的进等待队列，第 31 天放进赫塞德）",
                     31: "—（第 30 天抽到的还在等待队列，游戏不出抽取）", 32: hunt,
                     33: "高危日，" + hunt, 34: "工具", 35: "—（赫塞德→5）", 36: "记忆日，" + hunt}.get(d, ""),
            extract_only=None if d in (29, 30, 31, 34, 35) else EXTRACT_ALEPH,
            aleph_hunt=d in (28, 32, 33, 36),
            task=("**703**：三只 ALEPH 都在设施里时一天打完（play.hod10：能源达标前先放沉默乐团（乐章 4 清空能源），"
                  "再碧蓝新星（开工先算可行性，不行整天不做；精神 ≥90%、击杀队集合、按落点估计，落点太远就重开），再 CENSORED（只派 L5）；击杀队 L5 + WAW 护甲）"
                  + ("；703 完成后第二天 **704**：推到 L8 槽满打赢午夜（mission_cap 9）" if m704 else "")),
            ordeal="黎明、正午" + ("（704 日：黄昏、午夜）" if m704 else ""),
            staffing={30: "28 人；WAW 护甲 ≥7 件穿在主力身上", 35: "30 人"}.get(d, "")))
    # ---- 第 37–45 天：中层核心（赫塞德 > 提法列特 > 格布拉，开第一个开得了的），第 42 天起侯克玛；开不了就 703/704 ----
    for d in range(37, 46):
        mem = d == 41
        cores = () if mem else mid_cores + (("CHOKHMAH",) if d >= 42 else ())
        spec.append(D(
            d, ("CHOKHMAH",) if d <= 40 else ("BINAH",),
            cores=cores, core_required=bool(cores),
            mission=704, mission_cap=9, makeup=(703,), overtime_cap=6,
            extract={37: "高危日，" + hunt, 38: "高危日，" + hunt, 39: "工具",
                     40: "侯克玛→5（抽到的进等待队列，第 41 天放进比纳）；" + hunt,
                     41: "—（记忆日；第 40 天抽到的还在等待队列，游戏不出抽取）",
                     42: "高危日，" + hunt, 43: "高危日，" + hunt, 44: "工具", 45: "—（比纳→5）"}[d],
            extract_only=None if d in (39, 41, 44, 45) else EXTRACT_ALEPH,
            aleph_hunt=d in (37, 38, 40, 42, 43),
            task=("记忆日（不能开核心）：703 / 704 补做" if mem else
                  "第 7 周目最后一天；结算后主控备份，不进第 46 天" if d == 45 else
                  "**核心**：赫塞德（704 完成后；能源满 + 熔毁 8，每次熔毁点亮的伤害类型 ×5）> 提法列特（熔毁 10）> 格布拉（赤雾 4×3000）"
                  + ("> 侯克玛（1005：中层三核心完成后；能源满 + 熔毁 10，不能暂停）" if d >= 42 else "")
                  + "；一个都开不了就打 703 / 704"),
            ordeal="核心日按核心；否则黎明、正午（704 日：黄昏、午夜）",
            staffing={40: "34 人", 45: "36 人"}.get(d, "")))
    return _rows(spec)


def kether_days() -> dict[int, "Day"]:
    """第 46–50 天（科特尔，play/kether.py），各周目相同。核心自动开；第 45 天结算后游戏每天早上只给科特尔扩建（第 8 周目第 46 天实测），
    计划里没有它插件会拒绝，存档走不到写盘的地方。"""
    note = "；四天的考验全是调律者（黎明 1、正午 2、黄昏 4 个 WAW，L8 爪）"
    text = {
        46: ("**科特尔 1**：能源满 + 打掉白色午夜「爪」（L8 槽满出现，play/kether.py）", "黎明、正午、黄昏：调律者（WAW 级）"),
        47: ("**科特尔 2**：早上检查上层四核心；能源满 + 熔毁 6", "黎明、正午，L6 可能来黄昏"),
        48: ("**科特尔 3**：早上检查中层三核心；全天不能暂停；打倒红雾，或者能源满 + 熔毁 10", "黎明、正午、黄昏、爪"),
        49: ("**科特尔 4**：早上检查比纳、侯克玛；不能暂停；打倒比纳，或者能源满 + 熔毁 10 那一槽也满", "黎明、正午、黄昏、爪"),
        50: ("**科特尔 5**：只要能源；结算后直接进片尾（真结局）", "没有考验")}
    return {n: Day(n, ("KETHER",), overtime_cap=1 if n == 50 else None, extract="抽 2" if n < 50 else "—", task=task, ordeal=ordeal + (note if n == 46 else ""),
                   staffing="每天最多重开 3 次；全灭前先重开，没额度就回标题" if n < 50 else "能源满即收工")
            for n, (task, ordeal) in text.items()}


def _run8() -> dict[int, Day]:
    """第 8 周目（plan.md 第 12 节，2026-12-15 写）：新游戏第 1 天起。全局进度接着第 7 周目：上层 4 核心、10/14/15/104/304/204/404/504/804/901、
    赫塞德 16–18、侯克玛 1001–1003 已完成（1004 还在进行中，play/justice.py）；格布拉 703、提法列特 505（第 7 周目第 39–45 天没打下来的话）、比纳 902 进行中；
    704、705、805、903–905、1005 没领。真结局要 9 个核心（StorySceneController.SetStoryKether:127-200），格布拉/赫塞德核心都卡在
    703 -> 704 上（MissionManager:370-385 + 任务 XML 的 requires），所以 703 是整条路线的关口；一周目只能打一个下层核心（第 46 天起
    IsBossStartable 为假，SefiraBossManager.cs:570-573），比纳 + 第 46–50 天留第 9 周目。
    和第 7 周目的区别（plan.md 12.1）：
    - 抽取：死亡驱动的五只兜底也排除、按到周目结束的期望损失兜底（extract_risk.DEATH_DRIVEN / horizon_loss）；ALEPH 重抽只在目标缺、
      第 28 天起或三个全被拦时（ALEPH_REROLL_URGENT）——第 7 周目崩在兜底收进的大鸟、尸山上。
    - 核心顺序同第 7 周目：赫塞德 > 提法列特 > 格布拉（805 -> 705 -> 1005 是串行链，赫塞德开得了就先开；505 不依赖 703，
      第 7 周目第 37 天第 1 次 L10 过关，704 没完成的核心日自然轮到它）；第 42 天起侯克玛。
    - 人数第 35 天 30（WAW 护甲少了一半，WAW_ARMOR_PLAN[8]）。"""
    D = Day
    hod, net = ("HOD", "NETZACH"), ("NETZACH", "HOD")
    geb, che = ("GEBURAH", "CHESED"), ("CHESED", "GEBURAH")
    mid_cores = ("CHESED", "TIPERERTH1", "GEBURAH")
    hunt = "703 收集日：缺的 ALEPH 目标优先（CENSORED、碧蓝新星、沉默乐团）"
    reroll_early = "，三个候选全被拦才二次提取"
    reroll_urgent = "，候选里没有缺的目标就二次提取（第 28 天起，ALEPH_REROLL_URGENT）"
    never_note = "；死亡驱动的五只（大鸟、尸山、风云、粉红小分队、黑天鹅）兜底也不收"
    t703 = ("**703**：三只 ALEPH 都在设施里时一天打完（play.hod10：能源达标前先放沉默乐团（乐章 4 清空能源），"
            "再碧蓝新星（开工先算可行性，不行整天不做；精神 ≥90%、击杀队集合、按落点估计，落点太远就重开），再 CENSORED（只派 L5）；"
            "击杀队 L5 + WAW 护甲）")
    spec = []
    # ---- 第 1–10 天：马库特、耶索德。同第 7 周目 ----
    for d in range(1, 11):
        spec.append(D(
            d, ("MALKUT",) if d <= 5 else ("YESOD",),
            overtime_cap=5 if d <= 5 else 6,
            extract={1: "固定：一罪与百善", 4: "工具", 5: "—（马库特→5）", 9: "工具", 10: "—（耶索德→5）"}.get(d, ""),
            extract_only=EXTRACT_PRE104 if d not in (1, 4, 5, 9, 10) else None,
            task={1: "全员穿仓库里最好的护甲（E.G.O 跨周目保留）；核对 WAW/ALEPH 库存、三只 ALEPH 的观察和 PE（plan.md 12.7）；花光 PE",
                  6: "L5 候选（等级和前 8）只做 ≥70% 的 HE，天天加班"}.get(d, ""),
            ordeal="" if d <= 5 else "黎明",
            staffing={5: "6 人", 10: "10 人"}.get(d, "")))
    # ---- 第 11–20 天：霍德、聂扎克。第 18 天起收 703 的 ALEPH（进聂扎克，不熔毁）----
    for d in range(11, 21):
        spec.append(D(
            d, hod if d <= 15 else net, overtime_cap=6,
            extract={13: "高危日：WAW 只收不出逃的", 14: "工具", 15: "抽 1（霍德→5：抽到的进等待队列，第 16 天放进聂扎克）",
                     16: "—（第 15 天抽到的还在等待队列，游戏不出抽取）",
                     18: hunt + reroll_early + "（进聂扎克：上层核心已完成，不熔毁）", 19: "工具", 20: "—（聂扎克→5）"}.get(d, ""),
            extract_only=EXTRACT_ALEPH_EARLY if d >= 18 and d not in (19, 20) else
            EXTRACT_PRE104 if d not in (14, 15, 16, 19, 20) else None,
            aleph_hunt=d == 18,
            he_bonus=HE_TILT["bonus"] if HE_TILT["fromDay"] <= d <= HE_TILT["toDay"] else 0,
            task={18: "ALEPH 进设施后：碧蓝新星不做日常（no_work）；CENSORED（只派 L5）、沉默乐团只做算过安全的工作攒 PE"
                      "（knowledge work_drop/pe_priority）；上层部门不熔毁；紫色黎明要在自爆前打掉（自爆清零本部门计数器）",
                  20: "WAW 护甲配给 L5；E.G.O：买 WAW 护甲到 8 件（白名单 WAW 的观察/PE）"}.get(d, ""),
            ordeal="黎明、正午",
            staffing={15: "15 人", 20: "20 人；L5 ≥6"}.get(d, "")))
    # ---- 第 21–25 天：提法列特（中层必须先扩）。第 23、24 天 ALEPH 收集 ----
    for d in range(21, 26):
        spec.append(D(
            d, ("TIPERERTH1",), overtime_cap=6,
            extract={21: "记忆日，抽 2：WAW 只收白名单", 22: "抽 2" + never_note,
                     23: "高危日，抽 2，" + hunt + reroll_early + never_note,
                     24: "抽 2（含工具）；" + hunt + reroll_early + never_note, 25: "—（提法列特→5）"}.get(d, ""),
            extract_only=None if d == 25 else EXTRACT_ALEPH,
            aleph_hunt=d in (23, 24),
            task={23: "ALEPH 进提法列特会熔毁：碧蓝新星 W5 B5（自律数值 ≥78）、CENSORED L5 的留守/处理人（workday.melt_keepers、realtime travel_s）"}.get(d, ""),
            ordeal="黎明、正午", staffing={25: "24 人"}.get(d, "")))
    # ---- 第 26–36 天：格布拉先扩（703 第 26 天起计数、704 第 30 天起能领），再赫塞德；第 36 天侯克玛 1（记忆日）----
    for d in range(26, 37):
        m704 = d >= 30
        urgent = d >= ALEPH_REROLL_URGENT[8]
        h = hunt + (reroll_urgent if urgent else reroll_early) + never_note
        spec.append(D(
            d, geb if d <= 30 else che if d <= 35 else ("CHOKHMAH",),
            mission=704 if m704 else None, mission_cap=9 if m704 else None,
            makeup=(703,), overtime_cap=6,
            extract={26: "记忆日：WAW 只收白名单", 28: "高危日，" + h, 29: "工具",
                     30: "抽 1（格布拉→5：抽到的进等待队列，第 31 天放进赫塞德）",
                     31: "—（第 30 天抽到的还在等待队列，游戏不出抽取）",
                     32: "三扇门都不出 ALEPH（ALEPH_DOORS）：不为 703 重抽，白名单里的 WAW 护甲来源优先" + never_note,
                     33: "高危日，" + h, 34: "工具", 35: "—（赫塞德→5）", 36: "记忆日，" + h}.get(d, ""),
            extract_only=None if d in (29, 30, 31, 34, 35) else EXTRACT_ALEPH,
            aleph_hunt=d in (28, 33, 36),
            task=(t703 + ("；703 完成后第二天 **704**：推到 L8 槽满打赢午夜（mission_cap 9；play/midnight.py 704 模式）" if m704 else "")
                  + ({33: "。**703 最晚第 36 天**：之后核心日排满，703/704 只剩核心开不了的日子",
                      36: "。明天第一个核心日：全员回满、WAW 护甲配给主力"}.get(d, ""))),
            ordeal="黎明、正午" + ("（704 日：黄昏、午夜）" if m704 else ""),
            staffing={30: "28 人；704 日护甲不够就少部署（5 件 20 人、6 件 24、7 件 28、8 件 32，prepare.bench_plan）", 35: "30 人；WAW 护甲 8 件"}.get(d, "")))
    # ---- 第 37–45 天：中层核心（提法列特 > 赫塞德 > 格布拉，开第一个开得了的），第 42 天起侯克玛；开不了就 703/704 ----
    for d in range(37, 46):
        mem = d == 41
        cores = () if mem else mid_cores + (("CHOKHMAH",) if d >= 42 else ())
        h = hunt + reroll_urgent + never_note
        spec.append(D(
            d, ("CHOKHMAH",) if d <= 40 else ("BINAH",),
            cores=cores, core_required=bool(cores),
            # 704 第 37 天三次没打成，挪到第 41 天：第 38–40 天不推午夜（核心日打 505，过了就按普通日到 L6 收工）
            mission=None if d in (38, 39, 40) else 704, mission_cap=None if d in (38, 39, 40) else 9, makeup=(703,), overtime_cap=6,
            extract={37: "高危日，" + h, 38: "高危日，" + h, 39: "工具",
                     40: "侯克玛→5（抽到的进等待队列，第 41 天放进比纳）；" + h,
                     41: "—（记忆日；第 40 天抽到的还在等待队列，游戏不出抽取）",
                     42: "高危日，" + h, 43: "高危日，" + h, 44: "工具", 45: "—（比纳→5）"}[d],
            extract_only=None if d in (39, 41, 44, 45) else EXTRACT_ALEPH,
            aleph_hunt=d in (37, 38, 40, 42, 43),
            task=("记忆日（不能开核心）：**704**（plan.md 12.13）：紫色（兔子打白、黑，人打红、苍）估计过线就打，绿色、琥珀重开，没有重开额度不推午夜；"
                  "最晚第 42 天打赢，805 / 705 / 1005 才排得进第 43–45 天" if mem else
                  "核心的最后一天；之后进第 46–48 天演练（plan.md 12.22）" if d == 45 else
                  "**核心**：赫塞德（805：704 完成后；能源满 + 熔毁 8，每次熔毁点亮的伤害类型 ×5）"
                  "> 提法列特（505，没完成的话；熔毁 10 自动过关，L8 午夜：紫色躲收容室推熔毁、绿色齐射或重开、琥珀重开）"
                  "> 格布拉（705：805 已领；赤雾 4×3000）"
                  + ("> 侯克玛（1005：中层三核心完成后；能源满 + 熔毁 10，不能暂停）" if d >= 42 else "")
                  + ("；一个都开不了就按普通日打（704 挪到第 41 天），攒新星之声武器的 PE" if d in (38, 39, 40) else
                     "；一个都开不了就打 704（只打紫色，绿色、琥珀重开；没有重开额度就达标收工，不推午夜）" if d >= 42 else "；一个都开不了就打 703 / 704")
                  + ("；比纳开到 2 级后的非核心日顺带 902（一人收工时带 4 件饰品）" if d >= 43 else "")),
            ordeal="核心日按核心；否则黎明、正午（704 日：黄昏、午夜）",
            staffing={37: "要过护甲门槛的日子按现有 WAW 护甲部署（bench_plan）", 40: "34 人", 45: "36 人；ALEPH E.G.O 攒到 8 件（第 9 周目比纳 903）"}.get(d, "")))
    spec += [d for n, d in kether_days().items() if n <= 48]       # 第 49 天早上查比纳、侯克玛核心，缺了就是坏结局：到第 48 天为止
    return _rows(spec)


# ---------------- 第 9 周目：装备里程碑（plan.md 12.23；第 1 天部署 equip.list / codex.progress 实测后倒排）----------------
# 903 按件数，不按种类：Mission.cs:456-475 对 InventoryModel.GetAllEquipmentList() 逐件 CheckEquipment，穿在身上的也在这个列表里。
# 格布拉核心（705）完成后每种上限 +1（EquipmentTypeInfo.MaxNum:101-109，knowledge.ego_max），所以 ALEPH 装备每种能有 2 件。
# 抽取目标：代码 -> 从哪天起要（plan.md 12.25）。903 的 8 件第 19 天已够、收进仓库锁住（ALEPH_STORE），沉默乐团、碧蓝新星、高鸟不再要：
# 沉默乐团第 46 天被黑放出来会清空当天能源；高鸟的武器是苍伤，对黑只有 1.1。现在只剩一个目的：把第 46 天对黑调律者的输出
# （prepare.black_dps，最好的 16 把）从 115.6 提到 BLACK_GOAL。裸巢 +24、蜂后 +20（各 3 把红 WAW），大蘑菇 +6（还有 4 件 WAW 护甲），
# 樵夫 +8（HE 红 3 把，40 PE 一把）。story.wanted 按设施里已有的来源算：够了就不再加分、不再重抽。
WANT_903 = {"O-02-74": 18, "T-04-50": 18, "O-04-66": 21, "F-05-32": 21}
BLACK_GOAL = 130.0
ARMOR_GOAL = 14              # WAW 以上护甲（MILESTONES_9 第 45 天）：到了就不再为大蘑菇的护甲加分
# 重抽换掉整组候选：有能安全收的（分数 ≥ 这个值）就不换。第 21 天为了找目标丢了冰雪女皇（34）；第 28 天丢了红舞鞋（12），
# 换来一组全是 never 的，兜底收进穿刺乐园。抽到目标的机会每次约 5%，换来全 never 的机会差不多大。
REROLL_KEEP_SCORE = 0.0
# 第 46 天会被黑调律者清零放出来、成片死人的（game-api.md「第 46 天实测」）：除非别的候选更差，不收。三只的 E.G.O 都已买满。
AVOID_46 = {"O-02-101": 100, "T-02-71": 100, "O-05-76": 100}
# 第 10 周目加上三只能放行的 ALEPH：CENSORED 第 9 周目第 43 天收下、第 46 天被黑放出来毁了第 1 次尝试；沉默乐团出逃清空能源；碧蓝新星
# 出逃全设施白伤。它们的 E.G.O 已经攒够（903 完成），收进来只剩坏处。候选里能收的只有这些时重抽一次（story.bad_tools_904）。
AVOID_46_RUN10 = {**AVOID_46, "O-03-89": 100, "T-01-31": 100, "O-03-93": 100}


def avoid_46(run: int | None = None) -> dict:
    r = run_of(run)
    return AVOID_46_RUN10 if r >= 10 else AVOID_46 if r == 9 else {}


# 仓库第 21 天（2026-12-16 equip.list）：ALEPH 8 件、WAW 以上护甲 12 件、对黑输出 115.6、红伤 WAW 以上武器 0 把。
STOCK_9 = {"aleph": 8, "waw_armor": 12, "red": 0, "black": 115.6}
# 每只来源按购买顺序的 PE 价格；第一项已加上观察缺口（codex.progress）。
EGO_COST = {
    "T-04-50": ("red", (141, 60, 60)),            # 观察 86 + 60 − 5
    "O-02-74": ("red", (150, 60, 60)),            # 观察费用没有数据（codex.progress −1），按 90 估
}
PE_PER_DAY = 40      # 每只每天攒的 PE：第 8 周目沉默乐团、CENSORED 一次 23–35，普通日 1–2 次（trace）
# 到这一天结束时至少要有的数（play status / 部署摘要 / 交接文件会列差距）。l5 = L5 人数；w80 = 谨慎 ≥80 的人数；
# aleph = ALEPH 级 E.G.O 件数；waw_armor = WAW 以上护甲；red = 红伤 WAW 以上武器；
# black = 最好的 16 把武器对黑调律者的面板输出合计（prepare.black_dps；第 1 天仓库 90，实战约打五折：130 ≈ 到齐后 15 秒打死 1000 HP）。
MILESTONES_9 = {
    5: {"l5": 2}, 10: {"l5": 6}, 15: {"l5": 12}, 20: {"l5": 17}, 25: {"l5": 25, "aleph": 8}, 30: {"l5": 30, "aleph": 8, "waw_armor": 12},
    35: {"l5": 35, "aleph": 8, "w80": 35, "black": 115}, 39: {"l5": 38, "aleph": 8, "w80": 38, "black": 120},
    45: {"l5": 40, "aleph": 8, "w80": 40, "waw_armor": 14, "black": 130}}
# 红武器按对黑输出算，不按件数（plan.md 12.25）：红 HE（血之渴望 6.1）比不少 WAW 高，ALEPH 白伤 16 比红 WAW 12 高
# 第 10 周目：第 2 天起就不封顶练级（没有熔毁），按第 9 周目第 11 天才开始练的实际人数往前提
MILESTONES_10 = {
    5: {"l5": 3}, 10: {"l5": 8}, 15: {"l5": 14}, 20: {"l5": 19}, 25: {"l5": 25}, 30: {"l5": 32, "waw_armor": 14},
    35: {"l5": 37, "w80": 37, "black": 130}, 39: {"l5": 40, "w80": 40, "black": 130},
    45: {"l5": 42, "aleph": 8, "w80": 42, "waw_armor": 14, "black": 130}}
MILESTONES = {9: lambda: MILESTONES_9, 10: lambda: MILESTONES_10}
DAY46_NEED = {"l5": 40, "w80": 40, "black": 130, "aleph": 8}     # plan.md 12.22「第 9 周目要求」+ 903
# 903（第 39 天判定，按件数）之前 ALEPH 装备一律放仓库：穿着的人死了就少一件，8 件正好够。第 40、41 天是普通日，用不上；
# 第 42 天起（比纳核心 905 起死亡不再丢装备）再拿出来。prepare._inventory / _equip 执行，交接文件每天核对件数。
ALEPH_STORE = {9: (21, 41)}
ALEPH_NEED = 8


def aleph_stored(day: int | None, run: int | None = None) -> bool:
    lo, hi = ALEPH_STORE.get(run_of(run), (0, -1))
    return lo <= (day or 0) <= hi


# ---------------- 练级日（plan.md 12.24）----------------
# 熔毁不挑核心已完成部门的异想体（CreatureOverloadManager.ActivateOverload 的 clearedBossMissions，含 closed），第 9 周目上层、中层都已完成：
# 开着的部门全都不熔毁，熔毁等级只剩"引出考验"这一个作用。第 20 天（含）前没有黄昏（OrdealGenInfo._duskAdditionDay = 20，从 0 数），
# 正午在 L5 结束前必出。所以第 11–20 天 L6 以上什么都不会来，加班不设上限，用游戏时间收工。
NO_CAP = 99
# 第 21 天起多了黄昏（L6 槽满 50%、L7 必出），第 26 天起 L8 槽满出午夜。第 8 周目猩红黄昏打了 9 次、绿色 5 次，黄昏造成的死亡都是 0；
# 琥珀 5 次死 4 人。所以：猩红、绿色打掉接着练；琥珀来时能源已达标就当场收工，没达标才重开；第 26 天起 L8 的槽留 1 格、收工，不出午夜
# （train_room）。plan.md 12.25。
# 第 31–40 天照旧：赫塞德核心已完成，不熔毁；第 36 天起只有比纳部门（第 36 天 1 只，第 39 天 4 只）会熔毁，L8 时也最多这 4 只，
# 黄昏 L6–7、午夜 L8 的规则没有变（CheckOrdealActivate），只是每级的槽变长：第 34 天 13 格、第 39 天 14 格（overflowValue）。
# 第 10 周目：九个核心都完成，全设施整局都不熔毁（CreatureOverloadManager.ActivateOverload 跳过 clearedBossMissions），第 2–10 天最多
# 只有黎明，所以从第 2 天练到第 45 天。第 1 天只有一罪与百善，练不了什么。
TRAIN_DAYS = {9: (11, 40), 10: (2, 45)}
TRAIN_AFTER_CORES = {9: (44, 45)}      # 第 43 天两个下层核心都完成：所有部门都不再熔毁，剩下两天练级（属性上限 130，plan.md 12.28）
TRAIN_SECONDS = 1800.0       # 练级日的工作日长度（游戏秒）；到点且能源达标就收工
# 第 10 周目实测（每天 1800 秒）：新人 2–3 天到 L5，第 9 天 10 人全 L5、老队员每项 88–121。练满没有必要：第 20 天前 900 秒，之后 1200 秒
# （第 26 天起多半先被 L8 的槽拦住），到第 45 天仍有 25 天以上的余量。
TRAIN_SECONDS_10 = ((1, 900.0), (21, 1200.0))
# 实测能源 80–350 秒就达标，之后全是练级；第 4 天起几乎每天全员 L5，第 45 天 46 人全 L5（要求 40）。所以队伍跟得上时缩短，跟不上才练满上面的时长。
TRAIN_SHORT_10 = ((1, 450.0), (21, 600.0))
TRAIN_L5_SHARE = 0.75       # L5 占全员的比例不到这个数 = 新人多，练满


def train_behind(day: int | None, levels: list[int]) -> bool:
    """练级进度跟不上：L5 不到 3/4，或第 36 天起还有人不到 L5（离第 46 天只剩 10 天）。"""
    l5 = sum(x >= 5 for x in levels)
    return l5 < TRAIN_L5_SHARE * len(levels) or (day or 0) >= 36 and l5 < len(levels)


def train_seconds(day: int | None, run: int | None = None, levels: list[int] | None = None) -> float:
    """levels = 在场员工的等级；不给就按练满算。"""
    if run_of(run) < 10:
        return TRAIN_SECONDS
    table = TRAIN_SHORT_10 if levels and not train_behind(day, levels) else TRAIN_SECONDS_10
    return [s for d, s in table if (day or 0) >= d or d == 1][-1]


# 一天要做上百次工作，单次门槛要比平常严得多：0.1% × 150 次 ≈ 每天 0.1 人以内（实际绝大多数工作是 0）
TRAIN_RISK = {"death": 0.001, "panic": {"W": 0.003, "P": 0.003, "R": 0.005, "B": 0.01}, "drop": {"1": 0.02}}


def train_day(day: int | None, run: int | None = None) -> bool:
    return any(lo <= (day or 0) <= hi for lo, hi in (d.get(run_of(run), (0, -1)) for d in (TRAIN_DAYS, TRAIN_AFTER_CORES)))


# L8 的槽在 1 格之外再多留几格：多出一次午夜就要重打一天，少做一份工作没有代价（第 10 周目第 27 天多派一份，绿色午夜）
TRAIN_SPARE = {10: 1}


def train_room(state: dict, inflight: int, day: int | None) -> int | None:
    """练级日（有午夜的日子）L8 还能再开几份工作：槽留 1 格不满，满了就出午夜。None = 不限。inflight = 已派还没开工的。"""
    g, mx = state.get("meltdownGauge"), state.get("meltdownMax")
    if not ordeal_possible(day, "MIDNIGHT") or g is None or not mx or (state.get("meltdownLevel") or 0) < 8:
        return None
    return max(0, mx - 1 - TRAIN_SPARE.get(run_of(None), 0) - g - inflight)


def milestone(day: int, run: int | None = None) -> tuple[int, dict]:
    """下一个（含当天）里程碑：(哪天结束前, {项: 至少}）。没有里程碑表的周目、第 45 天以后返回 (0, {})。"""
    ms = MILESTONES[run_of(run)]() if run_of(run) in MILESTONES else {}
    d = next((d for d in sorted(ms) if day <= d), None)
    return (d, ms[d]) if d else (0, {})


def milestone_gap(day: int, have: dict, run: int | None = None) -> str:
    """离下一个里程碑还差什么（一行）；没有差距返回空串。"""
    d, need = milestone(day, run)
    gap = [f"{k} {have.get(k, 0):g}/{v}" for k, v in need.items() if have.get(k, 0) < v]
    return f"第 {d} 天里程碑还差：" + "、".join(gap) if gap else ""


def pieces_by(code: str, first_day: int, by: int, rate: float = PE_PER_DAY) -> int:
    """first_day 进设施、每天 rate PE，到 by 这天开工前能从这只买到几件。"""
    pe, n = rate * max(0, by - first_day), 0
    for c in EGO_COST[code][1]:
        if pe < c:
            break
        pe, n = pe - c, n + 1
    return n


# 第 42–45 天先打哪个（plan.md 12.27）：侯克玛的代码和实测把握更大，过了属性上限 100→130，对比纳、第 46–50 天都有用
CORE_ORDER_9 = ("CHOKHMAH", "BINAH")


def _run9() -> dict[int, Day]:
    """第 9 周目（plan.md 12.21、12.23）：上层、中层七个核心都已完成，1005 已领；只差 903、904、905、1005 和第 46–50 天。
    - 第 1–35 天和第 8 周目同样的扩建；703/704/核心日都没有了，全是普通日。
    - 抽取的优先级（冲突时上面的赢）：插件硬规则和风险分级 > 903/红武器来源（WANT_903，观察没满也收：都能在第 40 天前攒满）
      > 904（观察没满的不收，工具也算；三个都没满就重抽一次）> 第 46 天会放出来的三只（AVOID_46）> 平时的打分。
    - 第 18 天起没抽到 WANT_903 就用二次提取（story.aleph_reroll）。
    - 第 36–40 天比纳一口气扩到 5：任务在早上剧情里、当天扩建之前领（开放度 3/4/5 -> 903 第 39 天、904 第 40 天、905 第 41 天），
      所以第 39、40 天必须是普通日（核心日不判任务）。
    - 第 42–45 天四次核心机会：侯克玛先打，再比纳（plan.md 12.27）。实际第 42、43 天各一次打完，第 44、45 天改成练级日（12.28）。
    - 第 46–50 天（科特尔）：play/kether.py。"""
    D, base = Day, _run8()
    note = "；观察没满的不收（904）"
    out = {}
    text = {18: "抽 1", 21: "抽 2", 22: "抽 2", 23: "抽 2", 24: "抽 2（含工具）", 26: "记忆日", 28: "高危日",
            30: "抽 1（进等待队列，第 31 天放进赫塞德）", 32: "抽 1", 33: "高危日"}
    task = {1: base[1].task, 6: base[6].task, 18: "沉默乐团、碧蓝新星一进设施就攒 PE 买护甲、再买武器（903）；只派算过安全的人",
            21: "ALEPH 装备放仓库（903）；打掉猩红、绿色黄昏接着练，琥珀收工；裸巢、蜂后进设施就攒武器",
            26: "加班到 L8 槽差 1 格，不出午夜"}
    tools = (4, 9, 14, 19, 29, 34, 39, 44)
    # 观察没满的两只（裸巢、蜂后）第 37 天起不再要：来不及在第 40 天（904）前做满
    want = lambda n: tuple(c for c, d in WANT_903.items() if n >= d and not (n >= LATE_EXTRACT_DAY_9 and c in EGO_COST))
    wl = lambda n: {"minRisk": "WAW", "codes": WAW_PRE104 + want(n)}
    for n in range(1, 36):
        d = base[n]
        pick = not d.extract.startswith("—")
        e = text.get(n, d.extract)
        out[n] = replace(d, makeup=(), mission=None, mission_cap=None, overtime_cap=NO_CAP if train_day(n, 9) else d.overtime_cap, cores=(), core_required=False, aleph_hunt=pick and n >= 18 and n not in tools, observed_only=True,
                         extract_only=wl(n) if pick and n not in tools else None, extract_want=want(n) if pick and n not in tools else (),
                         extract=e if e.startswith("—") else (e + note).lstrip("；"), task=task.get(n, ""), ordeal="黎明、正午、黄昏" if train_day(n, 9) and n > 20 else "黎明、正午" if n >= 11 else "黎明" if n >= 6 else "",
                         staffing={30: "28 人", 35: "32 人"}.get(n, d.staffing))
    for n in range(36, 46):
        pick = n not in (39, 41, 44, 45)
        cores = CORE_ORDER_9 if 42 <= n <= 43 else ()
        out[n] = D(
            n, ("BINAH",) if n <= 40 else ("CHOKHMAH",), cores=tuple(cores), core_required=bool(cores),
            mission={39: 903, 40: 904}.get(n), overtime_cap=NO_CAP if train_day(n, 9) else 6, observed_only=True, aleph_hunt=pick and n < 42,
            extract={41: "—（第 40 天抽到的还在等待队列）", 45: "—（侯克玛→5）", 39: "工具" + note, 44: "工具" + note,
                     40: "抽 1（比纳→5：进等待队列）" + note}.get(n, "抽 1" + note),
            extract_only=wl(n) if pick else None, extract_want=want(n) if pick and n < 42 else (),
            task={36: "普通日。903 往届已领（进行中），比纳一开放就会判：今天收工就该完成；设施里没观察满的做完（904）", 37: "同第 36 天", 38: "同第 36 天",
                  39: "**903** 的后备日（第 36 天没完成才用）：仓库 ALEPH E.G.O ≥8 件（按件数，穿着的也算）。当天必须是普通日",
                  40: "**904**（早上领）：设施里每一只异想体和工具观察都满。当天必须是普通日",
                  41: "记忆日，普通日。早上领 **905**。全员回满，黑抗差（≥1.5）的护甲换掉",
                  42: "**侯克玛核心**（1005，midnight.hokma）；打完就比纳（905，play/binah.py）"}.get(n, "侯克玛 > 比纳" if n == 43 else "练级日（两个下层核心第 43 天都已完成，没有熔毁）；补人、买装备，为第 46 天准备"),
            ordeal="比纳核心没有考验；侯克玛按核心" if n in (42, 43) else "黎明、正午、黄昏" if train_day(n, 9) else "黎明、正午",
            staffing={40: "40 人", 45: "42 人；第 46 天起不能再开核心"}.get(n, ""))
    for n, m in MILESTONES_9.items():
        out[n] = replace(out[n], staffing="；".join(x for x in (out[n].staffing, "里程碑 " + "、".join(f"{k} ≥{v}" for k, v in m.items())) if x))
    out.update({n: replace(d, observed_only=True) for n, d in kether_days().items()})
    return out


def _run10() -> dict[int, Day]:
    """第 10 周目（plan.md 第 13 节）：扩建、抽取沿用第 9 周目；没有核心日、没有任务日。
    - 第 2–45 天全是练级日（TRAIN_DAYS[10]），规则同第 9 周目第 11–40 天：猩红、绿色黄昏打掉接着练，琥珀达标就收工，午夜前留 1 格。
    - 核心（905）奖励让死亡不丢装备，ALEPH 装备从第 1 天就穿（ALEPH_STORE 没有第 10 周目）。
    - 抽取仍只收观察满的（observed_only）：成功率已知、少一类风险，和图鉴无关。"""
    out = {}
    task = {1: "全员穿仓库里最好的护甲（ALEPH 也穿：死亡不再丢装备）；核对 LOB 和研究是否保留",
            2: "从今天起不封顶练级（整局没有熔毁），到点收工（train_seconds）", 21: "打掉猩红、绿色黄昏接着练，琥珀收工",
            26: "加班到 L8 槽差 1 格，不出午夜", 36: "九个核心早已完成，比纳、侯克玛部门也不熔毁",
            45: "补人、买装备，备份存档，为第 46 天准备"}
    for n, d in _run9().items():
        if n >= 46:
            out[n] = d
            continue
        tr = train_day(n, 10)
        out[n] = replace(d, cores=(), core_required=False, mission=None, mission_cap=None, makeup=(), task=task.get(n, ""),
                         overtime_cap=NO_CAP if tr else d.overtime_cap, extract=d.extract.replace("（904）", ""),
                         ordeal="黎明、正午、黄昏" if n > 20 else "黎明、正午" if n > 10 else "黎明" if n > 5 else "",
                         staffing="；".join(x for x in (f"{STAFF[10][n]} 人" if n in STAFF[10] else "",
                             "里程碑 " + "、".join(f"{k} ≥{v}" for k, v in MILESTONES_10[n].items()) if n in MILESTONES_10 else "") if x))
    return out


RUNS = {5: _run5, 6: _run6, 7: _run7, 8: _run8, 9: _run9, 10: _run10}


def days(run: int | None = None) -> dict[int, Day]:
    return RUNS[run_of(run)]()


def day(n: int, run: int | None = None) -> Day | None:
    return days(run).get(n)


def export_cap(d: Day) -> int | None:
    """两个上限中大的（任务没完成时最多能推到的熔毁等级）。插件拿到的是分开的 overtimeCap / missionCap，自己按任务状态选。"""
    caps = [c for c in (d.overtime_cap, d.mission_cap) if c is not None]
    return max(caps) if caps else None


def mission_open(d: Day | None, missions: list[dict] | None) -> bool:
    """今天计划的任务还没完成。missions 是 `mission.list all=true` 的条目（进行中/可领取/已完成/未开始；已关闭的不列）。
    和插件 Rules.MissionDone 同一判据：cleared、readyToClear 算完成；列表里没有（已关闭）也算完成；
    读不到列表（None 或空）时按没完成算（保守：用 mission_cap、按黄昏检查护甲）。"""
    if not d or not d.mission:
        return False
    ms = [m for m in missions or [] if m.get("id") == d.mission]
    if missions and not ms:
        return False
    # 还没领的任务（mission.list 的 remain：前置没完成，如 703 没过时的 704）今天推进不了：按 overtime_cap 打。
    # 插件 Rules.TodayCap/MissionOpen 同一判据：只有进行中（已领、没达标）才用 missionCap
    if ms and all(m.get("state") == "remain" for m in ms):
        return False
    return not any(m.get("state") in ("cleared", "readyToClear") or m.get("isCleared") for m in ms)


def effective_cap(d: Day | None, mission_open: bool) -> int | None:
    """客户端（play）今天实际用的加班上限：任务还没完成用 mission_cap，完成了（或没有）用 overtime_cap。"""
    if d is None:
        return None
    if d.mission_cap is not None and d.mission and mission_open:
        return d.mission_cap
    return d.overtime_cap


def dusk_day(d: Day, mission_open: bool = True) -> bool:
    """插件按今天选中的上限（Rules.TodayCap：任务没完成用 missionCap，否则 overtimeCap）算能遇到的最高考验：≥7 就是黄昏，
    要过半主力穿 WAW+（Rules.ThreatTier/ArmorShortfall）。提法列特核心（熔毁 10，没有上限）同样要 WAW。
    mission_open 默认 True（计划检查按最坏情形）。"""
    return ((effective_cap(d, mission_open) or 0) >= 7 and d.day > 20) or "TIPERERTH1" in d.cores


# ---------------- 校验（单元级，python -m lobotomy_ctl.schedule check）----------------
def validate(run: int | None = None) -> list[str]:
    run = run_of(run)
    errs = []
    ds = days(run)
    valid = set(UPPER + MIDDLE + LOWER) | {"KETHER"}
    for n, d in ds.items():
        idx = n - 1
        for s in d.expand + d.cores:
            if s not in valid:
                errs.append(f"day {n}: unknown sefira {s}")
        if d.cores:
            if idx % 5 == 0:
                errs.append(f"day {n}: memory-storage day (1/6 ending) cannot start a core")
            if n >= 46:
                errs.append(f"day {n}: no core suppression from day 46")
            for s in d.cores:
                need = 22 if s in UPPER else 37 if s in MIDDLE else 42
                if n < need:
                    errs.append(f"day {n}: {s} core not available before day {need}")
        if d.mission and d.cores and d.cores != ("CHOKHMAH",) and d.mission not in CORE_GATE_MISSIONS:
            # 核心日不推进任务。例外：第 43–45 天侯克玛已完成时核心开不了，mission 才生效；104 是上层核心的闸门，没完成时核心开不了
            errs.append(f"day {n}: core day must not plan a mission (missions do not progress on core days)")
        if d.mission_cap is not None and not d.mission:
            errs.append(f"day {n}: mission_cap without a mission")
        if d.mission == 104 and (export_cap(d) or 0) < 8:
            errs.append(f"day {n}: mission 104 (dusk) needs a meltdown cap of 8 while it is open")
        if d.extract_only and (d.extract_only.get("minRisk") not in ("ZAYIN", "TETH", "HE", "WAW", "ALEPH")
                               or not d.extract_only.get("codes")):
            errs.append(f"day {n}: extract_only needs minRisk and codes")
        for c in (d.overtime_cap, d.mission_cap):
            if c is not None and not 1 <= c <= 10 and not (c == NO_CAP and train_day(n, run)):
                errs.append(f"day {n}: overtime cap out of range")
        # 人数和 WAW 护甲门槛一致（第 6 周目起有 WAW_ARMOR_PLAN）：黄昏日计划人数需要的 WAW 件数不超过计划件数
        have = waw_armor_plan(n, run)
        tgt = staff_target(n, run)
        if run >= 8 and have is not None and tgt and dusk_day(d):
            # 第 8 周目起护甲不够就少部署（prepare.bench_plan），只要求能部署的人数不低于下限
            if min(tgt, max_deploy(have)) < min(tgt, DUSK_MIN_DEPLOY):
                errs.append(f"day {n}: {have} WAW+ armor can deploy only {max_deploy(have)} agents (< {DUSK_MIN_DEPLOY})")
        elif have is not None and tgt and dusk_day(d) and waw_needed(tgt) > have:
            errs.append(f"day {n}: staff target {tgt} -> {main_count(tgt)} main agents need {waw_needed(tgt)} WAW+ armor, plan has {have}")
    if STAFF.get(run):
        prev = 0
        for dd in sorted(STAFF[run]):
            if STAFF[run][dd] < prev:
                errs.append(f"run {run}: staff targets must not decrease (day {dd})")
            prev = STAFF[run][dd]
    # 中层先扩提法列特（游戏规则：第 21 天实测只有它可扩）
    first_mid = next(ds[n].expand for n in sorted(ds) if set(ds[n].expand) & set(MIDDLE))
    if first_mid != ("TIPERERTH1",):
        errs.append(f"run {run}: TIPERERTH1 must be the first middle-layer expansion (game rule)")
    if run == 5:
        # 第 5 周目打不了下层核心（plan.md 第 9 节）：先扩比纳做 902
        first_low = next(ds[n].expand for n in sorted(ds) if set(ds[n].expand) & set(LOWER))
        if first_low != ("BINAH",):
            errs.append("run 5: BINAH must be the first lower-layer expansion")
    if run in (5, 6):
        # 上层核心截止第 35 天：第 22–35 天每个允许开核心的日子都要把上层核心列为必开，否则拖延会漏
        for n in range(22, 36):
            d = ds[n]
            if (n - 1) % 5 and d.cores and not d.core_required:
                errs.append(f"run {run} day {n}: upper-core days before the day-35 deadline must be core_required")
    if run == 6:
        # 第 6 周目侯克玛只剩 1005 核心（要中层三个，本周目做不到），先扩比纳推进 902–904（plan.md 1.1）
        first_low = next(ds[n].expand for n in sorted(ds) if set(ds[n].expand) & set(LOWER))
        if first_low != ("BINAH",):
            errs.append("run 6: BINAH must be the first lower-layer expansion")
        # 霍德先于聂扎克扩：霍德 10 只在霍德开放后计数（MissionManager.OnStageStart），304 要霍德开放度 4
        if ds[11].expand[0] != "HOD":
            errs.append("run 6: HOD must be expanded first on days 11-15 (Hod 10 counts only once Hod is open)")
        h10 = [n for n, d in ds.items() if d.mission == 10]
        if len(h10) != 1 or h10[0] < 12 or h10[0] > 20:
            errs.append("run 6: Hod 10 needs exactly one fixed mission day between 12 and 20")
        want = [n for n, d in ds.items() if d.extract_want]
        if h10 and want and max(want) > h10[0]:   # 当天早上抽到的也能当天打
            errs.append("run 6: Hod 10 escaper collection must end on the Hod 10 day")
        h104 = [n for n, d in ds.items() if d.mission == 104 and not d.cores]
        if not h104 or min(h104) < 21:
            errs.append("run 6: mission 104 needs a dusk day (day 21+) without a core")
        for n in range(23, 36):
            d = ds[n]
            if d.cores and d.mission != 104:
                errs.append(f"run 6 day {n}: upper-core days carry mission 104 as the fallback while it is open")
        # 第 31 天重订（plan.md 1.9）：上层核心已全部完成，第 31 天起不再排上层核心；格布拉 14、15 各占一个固定的非核心任务日（补做日
        # 做不完：第 29 天补做 14 熔毁到 L7 + 猩红黄昏），14 在前；提法列特核心第 37 天必开，核心日不设加班上限（熔毁 10 才结束）
        for n in range(31, 46):
            if set(ds[n].cores) & set(UPPER):
                errs.append(f"run 6 day {n}: upper cores are done (day 23-27); no upper core after day 30")
        g = {m: [n for n, d in ds.items() if d.mission == m] for m in (14, 15)}
        if len(g[14]) != 1 or len(g[15]) != 1 or not g[14][0] < g[15][0]:
            errs.append(f"run 6: Geburah 14 and 15 need exactly one fixed mission day each, 14 first ({g})")
        for m, ns in g.items():
            if any(ds[n].cores for n in ns):
                errs.append(f"run 6: Geburah {m} mission day must not be a core day (missions do not count on core days)")
        d37 = ds.get(37)
        if not d37 or d37.cores != ("TIPERERTH1",) or not d37.core_required or d37.overtime_cap is not None:
            errs.append("run 6 day 37: Tiphereth core must be required with no overtime cap (it ends at meltdown 10)")
        for n, d in ds.items():
            if d.extract_only and n < ALEPH_TARGETS_BY_RUN[6] and set(ALEPH_TARGETS["codes"]) & set(d.extract_only["codes"]):
                errs.append(f"run 6 day {n}: no 703 ALEPH before day {ALEPH_TARGETS_BY_RUN[6]}")
            if d.extract_only and h104 and n <= min(h104) and set(d.extract_only["codes"]) - set(WAW_PRE104):
                errs.append(f"run 6 day {n}: before 104 only non-escaping WAW ({WAW_PRE104})")
    if run >= 8:
        for n in range(46, max(ds) + 1):
            if ds[n].expand != ("KETHER",) or ds[n].cores or ds[n].mission:
                errs.append(f"run {run} day {n}: Kether days expand KETHER only and have no core or mission")
    if run in (7, 8):
        errs += _validate_run7(ds, run)
    if run == 9:
        errs += _validate_run9(ds)
    if run == 10:
        errs += _validate_run10(ds)
    return errs


def _validate_extract(ds: dict[int, Day], run: int) -> list[str]:
    """抽取日要和游戏一致（extract_days 模拟 CheckUIActivateCondition + 等待队列）：没有抽取的天写"—"、不挂收集日；有抽取的天不写"—"。"""
    errs = []
    ex = extract_days(run)
    for n, d in ds.items():
        cnt, why = ex[n]
        if cnt == 0 and (d.aleph_hunt or d.extract_only or not d.extract.startswith("—")):
            errs.append(f"run {run} day {n}: the game shows no extraction ({why}); extract text must start with '—', no hunt/whitelist")
        if cnt > 0 and d.extract.startswith("—"):
            errs.append(f"run {run} day {n}: the game shows {cnt} extraction(s); extract text must not start with '—'")
    return errs


def _validate_run9(ds: dict[int, Day]) -> list[str]:
    """第 9 周目（_run9 的说明）：比纳任务链的最早领取日、核心顺序、第 46–50 天。"""
    from . import extract_risk as xr
    from . import knowledge as kb
    errs = []
    if sorted(ds) != list(range(1, 51)):
        return ["run 9: plan days 1-50"]
    level, first = 0, {}
    for n in sorted(ds):
        for m, need in ((902, 2), (903, 3), (904, 4), (905, 5)):      # 早上领任务在当天扩建之前
            if level >= need:
                first.setdefault(m, n)
        level += "BINAH" in ds[n].expand
    for m in (903, 904):
        ns = [n for n, d in ds.items() if d.mission == m]
        if len(ns) != 1 or ns[0] < first.get(m, 99) or ds[ns[0]].cores:
            errs.append(f"run 9: mission {m} needs one core-free day, day {first.get(m)} or later (got {ns})")
    if first.get(905, 99) > 42:
        errs.append("run 9: BINAH must reach open level 5 by day 40 so 905 can be taken before the first core day (42)")
    for n in (42, 43):
        if ds[n].cores != CORE_ORDER_9 or set(CORE_ORDER_9) != set(LOWER) or not ds[n].core_required:
            errs.append(f"run 9 day {n}: must require {' > '.join(CORE_ORDER_9)}")
    by_code = {c.get("code"): i for i, c in kb.codex().items()}
    for n, d in ds.items():
        if not d.observed_only:
            errs.append(f"run 9 day {n}: observed_only is needed for 904")
        for c in (d.extract_only or {}).get("codes", ()):
            if xr.tier(by_code.get(c)) == xr.NEVER:
                errs.append(f"run 9 day {n}: whitelist has never-tier {c}")
    return errs + _validate_ego9(ds) + _validate_extract(ds, 9)


def _validate_run10(ds: dict[int, Day]) -> list[str]:
    """第 10 周目：没有核心、没有任务；第 2–45 天不封顶；里程碑够第 46 天；抽取白名单里没有 never 级和第 46 天的杀手。"""
    from . import extract_risk as xr
    from . import knowledge as kb
    if sorted(ds) != list(range(1, 51)):
        return ["run 10: plan days 1-50"]
    errs = []
    by_code = {c.get("code"): i for i, c in kb.codex().items()}
    for n, d in ds.items():
        if d.cores or d.core_required or d.mission or d.makeup:
            errs.append(f"run 10 day {n}: every core and mission is already done")
        if 2 <= n <= 45 and d.overtime_cap != NO_CAP:
            errs.append(f"run 10 day {n}: training days have no overtime cap")
        codes = set((d.extract_only or {}).get("codes", ())) | set(d.extract_want)
        if codes & set(avoid_46(10)) or any(xr.tier(by_code.get(c)) == xr.NEVER for c in codes):
            errs.append(f"run 10 day {n}: whitelist has a never-tier or day-46 killer {sorted(codes)}")
        if aleph_stored(n, 10):
            errs.append(f"run 10 day {n}: gear is not lost on death any more, wear the ALEPH E.G.O")
    last, prev = max(MILESTONES_10), {}
    errs += [f"run 10: day-{last} milestone {k} < day-46 need {v}" for k, v in DAY46_NEED.items() if MILESTONES_10[last].get(k, 0) < v]
    for n in sorted(MILESTONES_10):
        errs += [f"run 10 day {n}: milestone {k} decreases" for k, v in MILESTONES_10[n].items() if v < prev.get(k, 0)]
        prev = {**prev, **MILESTONES_10[n]}
        if MILESTONES_10[n].get("l5", 0) > (staff_target(n, 10) or 0):
            errs.append(f"run 10 day {n}: l5 milestone above the staff target")
    return errs + _validate_extract(ds, 10)


def _validate_ego9(ds: dict[int, Day]) -> list[str]:
    """装备里程碑（plan.md 12.23）：最后一档不低于第 46 天要求、逐档不降；来源按 PE 够得到；抽取表和目标一致。"""
    errs = []
    last = max(MILESTONES_9)
    if last > 45:
        errs.append("run 9: the last milestone must be day 45 or earlier (day 46 is a Kether day)")
    for k, v in DAY46_NEED.items():
        if MILESTONES_9[last].get(k, 0) < v:
            errs.append(f"run 9: day-{last} milestone {k} {MILESTONES_9[last].get(k, 0)} < day-46 need {v}")
    d903 = next((n for n, d in ds.items() if d.mission == 903), 0)
    if not any(n <= d903 and m.get("aleph", 0) >= 8 for n, m in MILESTONES_9.items()):
        errs.append(f"run 9: 8 ALEPH E.G.O must be a milestone by the 903 day ({d903})")
    prev: dict = {}
    for n in sorted(MILESTONES_9):
        for k, v in MILESTONES_9[n].items():
            if v < prev.get(k, 0):
                errs.append(f"run 9 day {n}: milestone {k} decreases")
            prev[k] = v
        if (MILESTONES_9[n].get("l5") or 0) > (staff_target(n, 9) or 0):
            errs.append(f"run 9 day {n}: l5 milestone above the staff target")
    lo, hi = ALEPH_STORE.get(9, (99, 0))
    if STOCK_9["aleph"] >= 8 and not (lo <= 21 and hi >= d903):
        errs.append(f"run 9: the 8 ALEPH E.G.O must stay in storage from day 21 to the 903 day ({d903})")
    # 最晚进设施的日子：红武器两只第 33 天进设施凑得齐 6 把
    src = lambda kind: [c for c in WANT_903 if EGO_COST.get(c, ("",))[0] == kind]
    if STOCK_9["red"] + sum(pieces_by(c, 33, 46) for c in src("red")) < 6:
        errs.append("run 9: red weapon sources from day 33 cannot give 6 by day 46")
    for n, d in ds.items():
        codes = set((d.extract_only or {}).get("codes", ()))
        if codes & set(AVOID_46) or set(d.extract_want) & set(AVOID_46):
            errs.append(f"run 9 day {n}: whitelist has a day-46 killer {sorted(codes & set(AVOID_46))}")
        if 18 <= n < 42 and d.extract_only and not (d.aleph_hunt and set(d.extract_want) <= codes):
            errs.append(f"run 9 day {n}: pick day from 18 must hunt WANT_903 and whitelist it")
    return errs


def _validate_run7(ds: dict[int, Day], run: int = 7) -> list[str]:
    """第 7、8 周目共用的路线约束（703 -> 704 -> 中层核心 -> 侯克玛 1005；plan.md 第 11、12 节；源码依据见 missions.md、game-api.md）。"""
    from . import extract_risk as xr
    from . import knowledge as kb
    errs = []
    last = 48 if run == 8 else 45        # 第 8 周目演练第 46–48 天（plan.md 12.22）
    if sorted(ds) != list(range(1, last + 1)):
        errs.append(f"run {run}: plan days 1-{last}")
        return errs
    for n, d in ds.items():
        if set(d.cores) & set(UPPER):
            errs.append(f"run {run} day {n}: upper cores are done (run 6)")
        if d.mission in (10, 104, 304, 14, 15) or set(d.makeup) & {10, 104, 304, 14, 15}:
            errs.append(f"run {run} day {n}: missions 10/104/304/14/15 are done (run 5-6)")
    # 中层：提法列特（游戏规则）-> 格布拉（703 第 26 天起计数、704 要开放度 4、805 要开放度 5）-> 赫塞德；下层先侯克玛（只剩 1005）
    mids = [ds[n].expand[0] for n in sorted(ds) if ds[n].expand and ds[n].expand[0] in MIDDLE]
    if mids != ["TIPERERTH1"] * 5 + ["GEBURAH"] * 5 + ["CHESED"] * 5:
        errs.append(f"run {run}: middle expansions must be Tiphereth x5, Geburah x5, Chesed x5 (got {mids})")
    lows = [ds[n].expand[0] for n in sorted(ds) if ds[n].expand and ds[n].expand[0] in LOWER]
    if lows[:5] != ["CHOKHMAH"] * 5:
        errs.append(f"run {run}: CHOKHMAH must be expanded first (its core 1005 is the only lower core this run)")
    # 703：格布拉开放（第 26 天）起每个日子都挂着，之前挂了也不计数
    for n, d in ds.items():
        has = 703 in d.makeup or d.mission == 703
        if 26 <= n <= 45 and not has:
            errs.append(f"run {run} day {n}: mission 703 must stay in makeup from day 26 (it is open until done)")
        if n < 26 and has:
            errs.append(f"run {run} day {n}: 703 does not count before Geburah opens (day 26)")
    # 704：格布拉开放度 4 在第 29 天结束时才有 -> 第 30 天起；午夜在 L8 槽满时来 -> 上限 ≥9
    for n, d in ds.items():
        if d.mission == 704 and n < 30:
            errs.append(f"run {run} day {n}: 704 cannot be taken before day 30 (Geburah open level 4)")
        if 30 <= n <= 45 and not (run == 8 and n in (38, 39, 40) and d.mission is None) and (d.mission != 704 or (d.mission_cap or 0) < 9):
            errs.append(f"run {run} day {n}: 704 (win a midnight) needs mission=704 and mission_cap >= 9 from day 30")
        if 30 <= n <= 45 and (d.overtime_cap or 99) > 6:
            errs.append(f"run {run} day {n}: overtime cap must stay <= 6 while 704 is not taken (dusk at L7)")
    # 核心：第 37–45 天（记忆日除外）都必开；中层三个都在列表里，侯克玛排最后、第 42 天起
    for n in range(37, 46):
        d = ds[n]
        if (n - 1) % 5 == 0:
            continue
        if not d.core_required or tuple(d.cores[:3]) != ("CHESED", "TIPERERTH1", "GEBURAH"):
            errs.append(f"run {run} day {n}: core days must require CHESED > TIPERERTH1 > GEBURAH")
        if (n >= 42) != ("CHOKHMAH" in d.cores) or ("CHOKHMAH" in d.cores and d.cores[-1] != "CHOKHMAH"):
            errs.append(f"run {run} day {n}: CHOKHMAH core goes last, from day 42")
    # ALEPH 收集：开始加分的天不早于风险表放行的天；收集日的白名单含三只目标；每只目标在 knowledge.HOD10 里有打法
    at = aleph_targets(run)
    by_code = {c.get("code"): i for i, c in kb.codex().items()}
    for code in at["codes"]:
        mid = by_code.get(code)
        r = xr.EXTRACT_RISK.get(mid) or {}
        if r.get("tier") == xr.NEVER or (r.get("tier") == xr.LATE and r["frm"] > at["fromDay"]):
            errs.append(f"run {run}: ALEPH target {code} is blocked by extract_risk before day {at['fromDay']}")
        if mid not in kb.HOD10:
            errs.append(f"run {run}: ALEPH target {code} has no fight plan in knowledge.HOD10")
    errs += _validate_extract(ds, run)
    for n, d in ds.items():
        if d.aleph_hunt and (n < at["fromDay"] or not d.extract_only or set(at["codes"]) - set(d.extract_only["codes"])):
            errs.append(f"run {run} day {n}: aleph_hunt needs day >= {at['fromDay']} and a whitelist with all 703 targets")
        if run >= 8 and d.aleph_hunt and not aleph_possible(n):
            errs.append(f"run {run} day {n}: aleph_hunt but no door can roll an ALEPH (ALEPH_DOORS)")
        if d.extract_only and n < at["fromDay"] and set(at["codes"]) & set(d.extract_only["codes"]):
            errs.append(f"run {run} day {n}: no 703 ALEPH before day {at['fromDay']}")
        # 白名单里不能有 never 级（第 6 周目的阴阳教训：阴改 never）
        for code in (d.extract_only or {}).get("codes", ()):
            if (xr.EXTRACT_RISK.get(by_code.get(code)) or {}).get("tier") == xr.NEVER:
                errs.append(f"run {run} day {n}: whitelist has never-tier {code}")
    if run >= 8:
        # 第 8 周目（plan.md 12.2）：白名单里不能有死亡驱动的（文职死亡推着掉计数器，考验日拦不住）；ALEPH 重抽的"冒险日"在收集期内
        for n, d in ds.items():
            for code in (d.extract_only or {}).get("codes", ()):
                if xr.death_driven(by_code.get(code)):
                    errs.append(f"run {run} day {n}: whitelist has death-driven {code} (extract_risk.DEATH_DRIVEN)")
        hunts = [n for n, d in ds.items() if d.aleph_hunt]
        u = ALEPH_REROLL_URGENT.get(run)
        if u is None or not hunts or not hunts[0] < u <= 36:
            errs.append(f"run {run}: ALEPH_REROLL_URGENT must fall after the first hunt day and by day 36 (703 deadline)")
        for m in xr.DEATH_DRIVEN:
            if xr.tier(m) != xr.NEVER:
                errs.append(f"run {run}: death-driven {m} must be never-tier in extract_risk")
    return errs


# ---------------- 导出给插件 ----------------
def plan_json(run: int | None = None) -> dict:
    from . import knowledge
    run = run_of(run)
    out_days = {}
    for n, d in sorted(days(run).items()):
        out_days[str(n)] = {"expand": list(d.expand), "cores": list(d.cores), "coreRequired": d.core_required,
                            "mission": d.mission, "makeup": list(d.makeup), "overtimeCap": d.overtime_cap,
                            "missionCap": d.mission_cap,
                            "task": d.task}
    return {"source": "client/lobotomy_ctl/schedule.py (generated; do not edit)", "run": run, "days": out_days,
            "coreAfter": CORE_AFTER, "standingMissions": standing_missions(run),
            "lateExtract": {"fromDay": LATE_EXTRACT_DAY_9 if run_of(run) >= 9 else LATE_EXTRACT_DAY, "minRisk": LATE_EXTRACT_MIN_RISK},
            "knowledge": knowledge.export()}


DEFAULT_GAME_DIR = r"C:\Program Files (x86)\Steam\steamapps\common\LobotomyCorp"


def plan_path() -> str:
    gd = os.environ.get("LC_GAME_DIR", DEFAULT_GAME_DIR)
    return os.path.join(gd, "BepInEx", "config", "lc-plan.json")


def ensure_exported(path: str | None = None) -> bool:
    """内容有变化才写；返回是否写入。游戏目录不存在时什么都不做。"""
    path = path or plan_path()
    if not os.path.isdir(os.path.dirname(path)):
        return False
    text = json.dumps(plan_json(), ensure_ascii=False, indent=1, sort_keys=True)
    try:
        with open(path, encoding="utf-8") as f:
            if f.read() == text:
                return False
    except OSError:
        pass
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)
    return True


# ---------------- 生成 plan.md 表格 ----------------


def _cap_text(d: Day) -> str:
    if d.day <= 2 and d.overtime_cap is None:
        return ""
    if d.overtime_cap in (None, NO_CAP):
        return "不限"
    if d.overtime_cap == 1:
        return "能源满即收工"
    if d.mission_cap is not None:
        return f"{d.mission_cap}（{d.mission} 未完成时）/ {d.overtime_cap}"
    goal = {104: "（本日目标）", 704: "（本日目标）"}.get(d.mission or 0, "")
    return f"{d.overtime_cap}{goal}"


# ---------------- 游戏哪天真的出抽取（源码模拟）----------------
def _extract_ui(get_day: int, levels: dict) -> bool:
    """CreatureSelectUI.CheckUIActivateCondition（GetDay 从 0 起：第 n 天的剧情 GetDay = n − 1）。不含等待队列那一条。"""
    g = get_day
    if g < 0 or g >= 50 or g == 49:
        return False
    if g < 10:
        return g % 5 != 4
    if g < 20:
        if g == 18:
            return levels.get("NETZACH", 0) == 3 or levels.get("HOD", 0) == 3
        return g != 19
    if g in (24, 34, 44):
        return False
    if g == 33:
        return levels.get("CHESED", 0) == 3 or levels.get("GEBURAH", 0) == 3
    return True


def extract_days(run: int | None = None) -> dict[int, tuple[int, str]]:
    """按计划的扩建顺序模拟每天剧情里游戏会给几次抽取：{天: (次数, 原因)}。

    源码：抽到的异想体先进等待队列（CreatureSelectUI.OnClickUnit -> PlayerModel.AddWaitingCreature），当天扩建把部门开到
    1–4 级时才把队列里的全部放进新收容室（SefiraManager 扩建 -> GetCreatureGenerationList(openLevel) 只在 openLevel ≤ 4 时出队）。
    开到 5 级的那天（第 15、30、40 天）抽到的留在队列里，第二天 IsWaitingCreatureExist 为真 -> 不出抽取界面（第 16、31 天实测），
    第二天的扩建（新部门 1 级）才把它放进去。第 21–24 天（提法列特）抽两次、队列 ≥2 才挡（PlayerModel.IsWaitingCreatureExist）。"""
    ds = days(run)
    levels: dict = {}
    queue = 0
    out = {}
    for n in sorted(ds):
        g = n - 1
        cap = 2 if (20 <= g < 25 or 45 <= g < 50) else 1
        if g < 0:
            cnt, why = 0, ""
        elif queue >= cap:
            cnt, why = 0, "前一天抽到的还在等待队列（前一天扩建到 5 级，没有空收容室）"
        elif not _extract_ui(g, levels):
            cnt, why = 0, "CheckUIActivateCondition"
        else:
            cnt, why = (2 if 20 <= g < 24 or g >= 45 else 1), ""       # 第 46 天起一天两次（第 8 周目第 46 天实测），放进科特尔新开的收容室
        queue += cnt
        d = ds[n]
        if d.expand:
            s = d.expand[0]
            levels[s] = levels.get(s, 0) + 1
            if s == "TIPERERTH1" and levels[s] >= 3:
                levels["TIPERERTH2"] = levels[s]
            if levels[s] <= 4:
                queue = 0
        out[n] = (cnt, why)
    return out


def extract_text(d: Day) -> str:
    he = "；HE 练级（候选缺的属性 ≥70%）次之" if d.he_bonus and not d.extract.startswith("—") and d.extract != "工具" else ""
    if not d.extract_only:
        return d.extract + (f"；优先 {'、'.join(d.extract_want)}" if d.extract_want else "") + he
    w = d.extract_only
    return (d.extract + "：" if d.extract else "") + f"{w['minRisk']} 以上只选清单里的（{'、'.join(w['codes'])}）" \
        + (f"；优先 {'、'.join(d.extract_want)}" if d.extract_want else "") + he


def _expand_text(ds: dict[int, Day], n: int) -> str:
    d = ds[n]
    if not d.expand:
        return ""
    name = CN[d.expand[0]] + ("→5" if n % 5 == 0 else "")
    prev = ds.get(n - 1)
    if len(d.expand) > 1 and (prev is None or prev.expand != d.expand):
        name += "（不可选时按 " + "/".join(CN[s] for s in d.expand[1:]) + "）"
    return name


def markdown(run: int | None = None) -> str:
    run = run_of(run)
    ds = days(run)
    lines = ["| 天 | 扩建 | 抽取 | 任务 / 核心 | 预期考验 | 加班上限 | 人员 / 装备目标 |", "|---|---|---|---|---|---|---|"]
    for n in sorted(ds):
        d = ds[n]
        lines.append(f"| {n} | {_expand_text(ds, n)} | {extract_text(d)} | {d.task} | {d.ordeal} | {_cap_text(d)} | {d.staffing} |")
    if max(ds) < 46:
        lines.append(f"| 46+ | | | **不进入**：主控备份、新游戏开第 {run + 1} 周目 | | | |")
    return "\n".join(l for l in lines if l)


def _markers(run: int) -> tuple[str, str]:
    return (f"<!-- schedule-run{run}:begin (generated by python -m lobotomy_ctl.schedule md) -->", f"<!-- schedule-run{run}:end -->")


def write_markdown(path: str) -> list[int]:
    """把 plan.md 里每个 schedule-run<N> 块换成第 N 周目的表；返回写了哪些周目。"""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    done = []
    for run in sorted(RUNS):
        b0, e0 = _markers(run)
        if b0 in text and e0 in text:
            a, b = text.index(b0), text.index(e0)
            text = text[:a + len(b0)] + "\n" + markdown(run) + "\n" + text[b:]
            done.append(run)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return done


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else "check"
    if cmd == "check":
        errs = [e for r in sorted(RUNS) for e in validate(r)]
        print("\n".join(errs) or "ok")
        return 1 if errs else 0
    if cmd == "export":
        print(plan_path(), "written" if ensure_exported() else "unchanged")
        return 0
    if cmd == "md":
        here = os.path.dirname(os.path.abspath(__file__))
        runs = write_markdown(os.path.join(here, "..", "..", "docs", "plan.md"))
        print(f"docs/plan.md updated (runs {runs})")
        return 0
    if cmd == "json":
        print(json.dumps(plan_json(), ensure_ascii=False, indent=1))
        return 0
    print("usage: python -m lobotomy_ctl.schedule check|export|md|json")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
