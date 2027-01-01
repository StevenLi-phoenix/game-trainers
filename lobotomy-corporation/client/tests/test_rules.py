"""计划与客户端策略的单元级检查（不需要游戏）：python client/tests/test_rules.py

插件侧的规则（Rules.cs）只能在游戏里验证；这里覆盖 schedule.py、knowledge.py 的导出、policy.py 和 realtime.handle_meltdowns。
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from lobotomy_ctl import knowledge, policy, schedule  # noqa: E402
from lobotomy_ctl.realtime import handle_meltdowns  # noqa: E402


def test_schedule_valid():
    assert schedule.validate(5) == [], schedule.validate(5)
    assert schedule.validate(6) == [], schedule.validate(6)


def test_expand_order():
    r5, r6 = schedule.days(5), schedule.days(6)
    # 上层扩建顺序是游戏规则（第 5 周目 expand options 实测）：耶索德要马库特满级，霍德/聂扎克要耶索德满级；
    # 第 11 天已先扩聂扎克，插件要求先扩满已开放的 -> 6–10 耶索德、11–15 聂扎克、16–20 霍德
    assert all(r5[d].expand == ("YESOD",) for d in range(6, 11))
    assert all(r5[d].expand[0] == "NETZACH" for d in range(11, 16))
    assert all(r5[d].expand[0] == "HOD" for d in range(16, 21))
    # 中层：游戏要求先扩满提法列特（第 21 天实测只有它可扩），之后格布拉、赫塞德
    assert all(r5[d].expand == ("TIPERERTH1",) for d in range(21, 26))
    assert r5[26].expand[0] == "GEBURAH"
    assert r5[36].expand == ("BINAH",)              # 第 5 周目打不了下层核心：先扩比纳做 902（第 18 天重排）
    assert r5[41].expand == ("CHOKHMAH",)
    assert r6[21].expand == ("TIPERERTH1",) and r6[26].expand[0] == "GEBURAH"
    # 第 6 周目（plan.md 1.1）：霍德先扩（霍德 10 只在霍德开放后计数）；下层先扩比纳（侯克玛只剩要中层三个的 1005）
    assert all(r6[d].expand[0] == "HOD" for d in range(11, 16)) and all(r6[d].expand[0] == "NETZACH" for d in range(16, 21))
    assert r6[36].expand == ("BINAH",) and r6[41].expand == ("CHOKHMAH",)


def test_core_days():
    r5 = schedule.days(5)
    planned = {n: d.cores for n, d in r5.items() if d.core_required}
    # 第 18 天重排：104 是四个上层核心的总闸门，第 24 天才打；之后 25 耶索德、27 马库特、28 霍德、29 聂扎克，30/32–35 机动
    # 第 23 天重排：104 第 28 天（第 31 天补打）；29 耶索德、30 马库特、32 霍德、33 聂扎克，34–35 机动
    # 第 27 天重排：104 第 30 天（31 补打）；上层核心 32–35 一天一个
    # 第 28 天重排：104 第 31 天（32 补打）；上层核心 33–35
    assert min(planned) == 34
    assert all(set(planned[n]) >= {"HOD", "MALKUT", "YESOD", "NETZACH"} for n in (34, 35))
    assert max(planned) == 35 and not any(set(c) & set(schedule.UPPER) for n, c in planned.items() if n > 35)
    r6 = schedule.days(6)
    # 第 6 周目：104 第 22 天；第 23–30 天非记忆日都是上层核心必开日，带 104 兜底（104 没完成时核心开不了，当天补打 104）
    assert r6[22].mission == 104 and not r6[22].cores and r6[22].mission_cap == 8 and r6[22].overtime_cap == 6
    for n in range(23, 31):
        if (n - 1) % 5:
            assert r6[n].core_required and set(r6[n].cores) == set(schedule.UPPER) and r6[n].mission == 104, n
            assert schedule.effective_cap(r6[n], True) == 8 and schedule.effective_cap(r6[n], False) == 6
    # 第 31 天重订：上层 4 核心第 23–27 天已完成；格布拉 14 第 31 天、15 第 32 天（固定任务日，不开核心）；
    # 提法列特核心第 37 天必开、不设加班上限，没过就第 38–40、42–45 天再打（完成后插件不再要求）
    assert not any(r6[n].cores for n in range(31, 37))
    assert r6[31].mission == 14 and r6[32].mission == 15 and 14 in r6[32].makeup and 15 in r6[33].makeup
    assert r6[37].cores == ("TIPERERTH1",) and r6[37].core_required and r6[37].overtime_cap is None
    assert all(r6[n].cores == ("TIPERERTH1",) and r6[n].core_required for n in (38, 42, 43, 44, 45))
    # 第 38 天第 4 次死 19 名 L5：第 39–40 天恢复（不开核心），核心挪到第 42–45 天
    assert not r6[39].cores and not r6[40].cores and r6[39].overtime_cap == 6
    assert not r6[41].cores and all(902 in r6[n].makeup for n in range(38, 46))
    for n, d in r5.items():
        if d.cores:
            assert (n - 1) % 5 != 0, f"memory day {n} has a core"   # 1/6 结尾不能开核心
    assert schedule.CORE_AFTER == {"NETZACH": "HOD"}


def test_ordeal_caps():
    # 黄昏在熔毁等级 7 结束时必出 → 要打黄昏上限 8；午夜在等级 8 结束时 → 上限 9
    r5 = schedule.days(5)
    # 第 21 天实测：WAW 护甲只有 1 件、可镇压出逃者只有 3 种 -> 霍德 10 第 24 天、104 第 26 天（第 31 天最后补打）
    assert r5[25].mission is None and 10 in r5[27].makeup and r5[32].mission is None and r5[33].mission == 104 and r5[33].overtime_cap == 8 and 10 in r5[30].makeup
    assert r5[21].overtime_cap == 6                 # 第 21 天不打黄昏：WAW 护甲不够（插件 armor gate）
    assert r5[22].mission is None and r5[23].extract_only == schedule.HOD10_ESCAPERS
    r6 = schedule.days(6)
    assert r6[17].mission == 10 and 10 in r6[18].makeup and r6[17].extract_want   # 霍德 10 固定第 17 天，当天早上抽到的也算
    assert not any(r6[n].extract_want for n in r6 if n > 17)
    # 插件按"今天计划的 mission 是否完成"在 missionCap 和 overtimeCap 之间选（Rules.TodayCap），所以两个都导出
    j6 = schedule.plan_json(6)["days"]
    assert (j6["22"]["overtimeCap"], j6["22"]["missionCap"], j6["22"]["mission"]) == (6, 8, 104)
    assert (j6["24"]["overtimeCap"], j6["24"]["missionCap"], j6["24"]["mission"]) == (6, 8, 104)
    assert j6["21"]["missionCap"] is None and j6["21"]["overtimeCap"] == 6
    assert schedule.plan_json(6)["standingMissions"] == [{"id": 304, "fromDay": 18}]


def test_plan_json():
    j = schedule.plan_json(5)
    assert j["run"] == 5 and j["days"]["34"]["coreRequired"]
    assert j["days"]["33"]["mission"] == 104
    ex = j["knowledge"]["extract"]
    assert ex["100024"]["level"] == "never"          # 别碰我硬拒绝
    assert ex["100008"]["level"] == "force"          # 大鸟需要 force
    assert j["knowledge"]["suppress"]["100020"]["never"] is True   # 惩戒鸟不镇压
    assert j["knowledge"]["suppress"]["100057"]["minLevel"] == {"B": 4}
    assert j["lateExtract"] == {"fromDay": 30, "minRisk": "WAW"}
    # 员工等级下限导出给插件 agent.suppress（CENSORED 只许 L5 镇压；它是 703 目标，never 不拦）
    cen = j["knowledge"]["suppress"]["100056"]
    assert cen["minAgentLevel"] == 5 and cen["never"] is False
    assert "minAgentLevel" not in j["knowledge"]["suppress"]["100057"]


def test_mission_cap_selection():
    """missionCap / overtimeCap 的选择（插件 Rules.TodayCap、MissionDone 同一判据）：104 没完成按 8、黄昏日；完成了按 6、不是黄昏日。"""
    d22, d24 = schedule.day(22, 6), schedule.day(24, 6)
    open_ = [{"id": 104, "state": "inProgress", "isCleared": False}, {"id": 10, "state": "remain"}]
    ready = [{"id": 104, "state": "readyToClear", "isCleared": True}]
    done = [{"id": 104, "state": "cleared", "isCleared": True}]
    closed = [{"id": 10, "state": "inProgress"}]          # 列表里没有 104：已关闭，算完成
    assert schedule.mission_open(d22, open_) and schedule.mission_open(d22, None) and schedule.mission_open(d22, [])
    assert not schedule.mission_open(d22, ready) and not schedule.mission_open(d22, done) and not schedule.mission_open(d22, closed)
    assert not schedule.mission_open(schedule.day(21, 6), open_)      # 今天没计划任务
    assert schedule.effective_cap(d24, schedule.mission_open(d24, open_)) == 8
    assert schedule.effective_cap(d24, schedule.mission_open(d24, done)) == 6
    assert schedule.dusk_day(d24) and schedule.dusk_day(d24, True) and not schedule.dusk_day(d24, False)
    assert schedule.dusk_day(schedule.day(37, 6), False)               # 提法列特核心日不看上限


def test_ego_rules_export():
    """knowledge.EGO_RULES 的 never / min_level 导出给插件（equip.set、ego.extract、day.start 硬拒绝）；ally_hit、note 不导出。"""
    ego = schedule.plan_json(6)["knowledge"]["ego"]
    assert ego["200103"]["never"] and ego["200103"]["why"]
    assert ego["200003"] == {"never": False, "minLevel": {"B": 3}, "why": knowledge.EGO_RULES[200003]["why"]}
    assert set(ego) == {str(i) for i, r in knowledge.EGO_RULES.items() if r.get("never") or r.get("min_level")}
    assert "200032" not in ego and "200022" not in ego


def test_markdown():
    md = schedule.markdown(5)
    assert md.count("\n| ") >= 45 and "| 21 | 提法列特 |" in md and "| 36 | 比纳 |" in md and "| 41 | 侯克玛 |" in md
    md6 = schedule.markdown(6)
    assert "| 11 | 霍德（不可选时按 聂扎克） |" in md6 and "| 22 | 提法列特 |" in md6 and "8（104 未完成时）/ 6" in md6


def test_staff_vs_waw_gate():
    """第 6 周目：雇人目标和插件的 WAW 门槛（主力 = max(3,(N+1)//2)，要 ceil(主力/2) 件）一致（validate 检查，这里再钉住数字）。"""
    assert schedule.main_count(20) == 10 and schedule.waw_needed(20) == 5 and schedule.waw_needed(22) == 6
    assert schedule.staff_target(22, 6) == 20 and schedule.staff_target(23, 6) == 22
    for n, d in schedule.days(6).items():
        if schedule.dusk_day(d):
            assert schedule.waw_needed(schedule.staff_target(n, 6)) <= schedule.waw_armor_plan(n, 6), n
    # 计划之外：硬造一个不一致的表，validate 要报错
    saved = dict(schedule.STAFF_TARGETS_RUN6)
    try:
        schedule.STAFF_TARGETS_RUN6[22] = 40
        assert any("WAW+ armor" in e for e in schedule.validate(6))
    finally:
        schedule.STAFF_TARGETS_RUN6.clear()
        schedule.STAFF_TARGETS_RUN6.update(saved)


def test_policy():
    assert policy.should_overtime({"overtime": {"allowed": True, "cap": 5}})
    assert not policy.should_overtime({"overtime": {"allowed": True, "cap": None}})   # 计划不设上限：脚本不加班
    assert not policy.should_overtime({"overtime": {"allowed": False, "cap": 5, "blockers": ["x"]}})
    assert not policy.should_overtime({})                                              # 能源未满：没有字段
    assert policy.overtime_blockers({"overtime": {"allowed": False, "blockers": ["escaped: X"]}}) == ["escaped: X"]


class FakeClient:
    def __init__(self, matrix):
        self.matrix, self.calls = matrix, []

    def call(self, cmd, **a):
        self.calls.append((cmd, a))
        return self.matrix


def test_handle_meltdowns():
    s = {
        "meltdowns": [  # 插件已排好序
            {"creature": 10, "handledBy": None},
            {"creature": 11, "handledBy": 7},          # 已有人处理：跳过
            {"creature": 12, "handledBy": None},
        ],
        "agents": [
            {"id": 1, "state": "IDLE", "sefira": "HOD", "R": 1, "W": 2, "B": 2, "P": 1},
            {"id": 2, "state": "IDLE", "sefira": "MALKUT", "R": 3, "W": 3, "B": 3, "P": 3},
            {"id": 3, "state": "MANAGE", "sefira": "MALKUT", "R": 3, "W": 3, "B": 3, "P": 3},
        ],
        "creatures": [{"id": 10, "metaId": 100037, "sefira": "MALKUT"}, {"id": 12, "metaId": 1, "sefira": "HOD"}],
    }
    matrix = {"1": {"10": {"R": 0.9, "W": 0.5, "B": 0.5, "P": 0.5}, "12": {"R": 0.3, "W": 0.4, "B": None, "P": 0.2}},
              "2": {"10": {"R": 0.6, "W": 0.7, "B": 0.5, "P": 0.9}, "12": {"R": 0.9, "W": 0.9, "B": 0.9, "P": 0.9}}}
    fc = FakeClient(matrix)
    acts = handle_meltdowns(fc, s)
    # 10 = 破裂盔甲：R 等级 <2 的员工 1 不能派；员工 2 不能做 P（avoid）→ W 0.7
    assert acts[0] == ("agent.work", {"agent": 2, "creature": 10, "work": "W"}), acts
    # 12：员工 2 已用，员工 1 同部门 → 最高的 W 0.4
    assert acts[1] == ("agent.work", {"agent": 1, "creature": 12, "work": "W"}), acts
    assert len(fc.calls) == 1 and fc.calls[0][0] == "work.matrix"
    assert handle_meltdowns(FakeClient({}), {"meltdowns": [{"creature": 1, "handledBy": 3}]}) == []
    # 工作后冷却中的收容室倒计时暂停、派不了工：不处理（第 2 天实测曾反复派工失败）
    fc2 = FakeClient(matrix)
    assert handle_meltdowns(fc2, dict(s, meltdowns=[{"creature": 10, "handledBy": None, "cooldown": True}])) == [] and fc2.calls == []


def test_run7_extract_days():
    """游戏哪天出抽取（schedule.extract_days 模拟 CheckUIActivateCondition + 等待队列）：开到 5 级那天抽到的进等待队列，
    第二天不出抽取（第 7 周目第 16、31 天实测）。第 40 天侯克玛→5 同理 -> 第 41 天不抽；收集日不能排在没有抽取的天。"""
    ex = schedule.extract_days(7)
    got = {n: ex[n][0] for n in (5, 15, 16, 18, 21, 25, 30, 31, 32, 33, 34, 35, 36, 39, 40, 41, 42, 45)}
    assert got == {5: 0, 15: 1, 16: 0, 18: 1, 21: 2, 25: 0, 30: 1, 31: 0, 32: 1, 33: 1, 34: 1, 35: 0, 36: 1, 39: 1,
                   40: 1, 41: 0, 42: 1, 45: 0}, got
    hunts = [n for n, d in schedule.days(7).items() if d.aleph_hunt]
    assert all(ex[n][0] > 0 for n in hunts) and 40 in hunts and 41 not in hunts and 32 in hunts, hunts
    # GetDay 33（第 34 天的剧情）：赫塞德或格布拉正好 3 级才出抽取
    assert schedule._extract_ui(33, {"CHESED": 3}) and not schedule._extract_ui(33, {"CHESED": 4, "GEBURAH": 5})
    # validate 抓得到：把第 41 天挂成收集日
    import dataclasses
    orig = schedule.RUNS[7]
    try:
        def bad():
            ds = orig()
            ds[41] = dataclasses.replace(ds[41], aleph_hunt=True, extract="记忆日，收集", extract_only=schedule.EXTRACT_ALEPH)
            return ds
        schedule.RUNS[7] = bad
        assert any("day 41" in e and "no extraction" in e for e in schedule.validate(7)), schedule.validate(7)
    finally:
        schedule.RUNS[7] = orig
    assert schedule.validate(7) == []


def test_run9_ego_goals():
    """第 9 周目装备里程碑（plan.md 12.23）：validate 拦得住不达标的计划；抽取的优先级；库存上限 +1；重抽。"""
    from lobotomy_ctl.play import prepare, story
    S = schedule
    assert S.validate(9) == []
    m, need, want = S.MILESTONES_9, S.DAY46_NEED, S.WANT_903
    store = S.ALEPH_STORE
    try:
        S.MILESTONES_9 = {**m, 45: {**m[45], "black": 120}}
        assert any("black" in e for e in S.validate(9))
        S.MILESTONES_9 = {**m, 25: {"l5": 25}, 30: {"l5": 30}, 35: {"l5": 35}, 39: {"l5": 38, "aleph": 7, "w80": 38}}
        assert any("903 day" in e for e in S.validate(9))
        S.MILESTONES_9 = m
        S.WANT_903 = {**want, "O-02-101": 21}
        assert any("day-46 killer" in e for e in S.validate(9))
        S.WANT_903 = {"O-02-74": 21}
        assert any("red weapon" in e for e in S.validate(9))
        S.WANT_903, S.ALEPH_STORE = want, {9: (21, 38)}       # 903 当天穿出来：死一个就不够 8 件
        assert any("storage" in e for e in S.validate(9))
    finally:
        S.MILESTONES_9, S.DAY46_NEED, S.WANT_903, S.ALEPH_STORE = m, need, want, store
    assert S.aleph_stored(39, 9) and not S.aleph_stored(42, 9) and not S.aleph_stored(30, 8)
    assert S.milestone(7, 9)[0] == 10 and "aleph 7/8" in S.milestone_gap(28, {"l5": 30, "aleph": 7, "waw_armor": 12}, 9) and S.milestone(7, 8) == (0, {})
    # L8 的槽留 1 格（第 26 天起有午夜）；第 10 周目再多留 1 格
    spare, S.TRAIN_SPARE = S.TRAIN_SPARE, {}
    L8 = {"meltdownLevel": 8, "meltdownGauge": 9, "meltdownMax": 12}
    assert S.train_room(L8, 1, 26) == 1 and S.train_room(L8, 1, 25) is None and S.train_room(dict(L8, meltdownLevel=7), 0, 26) is None
    S.TRAIN_SPARE = spare
    old, ok = S.ACTIVE_RUN, story.max_ok_risk
    story.max_ok_risk = lambda t: 5
    try:
        S.ACTIVE_RUN = 8
        g = {"id": 200056, "maxNum": 1, "type": "WEAPON"}
        assert knowledge.ego_max(g) == 1
        S.ACTIVE_RUN = 9
        assert knowledge.ego_max(g) == 2 and knowledge.ego_max({"id": 1, "maxNum": 5}) == 5 and knowledge.ego_max({"id": 200038, "maxNum": 1}) == 1
        X = lambda meta, code, risk, obs=4: {"metaId": meta, "code": code, "risk": risk, "observeLevel": obs, "index": meta}
        sc = lambda x, day=28: story.score_candidate(x, day, {"facility": []}, {})[0]
        orch, nest, fire, he, bad = X(100051, "F-05-32", "HE"), X(100046, "O-02-74", "WAW", 0), X(100061, "O-02-101", "WAW"), X(100103, "F-01-69", "HE"), X(100042, "O-01-92", "TETH", 0)
        assert sc(orch) > sc(he) > sc(fire) and sc(nest) > sc(he)
        assert story.aleph_reroll([he, fire], 22, False, facility=[]) and not story.aleph_reroll([he, orch], 22, False, facility=[])
        assert not story.aleph_reroll([he, fire], 12, False, facility=[])
        # 目标按对黑输出还差多少算：仓库空着都要；设施里已有裸巢、蜂后、ALEPH 武器，够 130 了就不要红武器，护甲不够仍要大蘑菇
        assert set(story.wanted(28, {}, [])) == set(want) and not story.aleph_reroll([he], 28, False, facility=[], want=("O-02-74",), best=34)
        rich = {200019: 2, 200058: 2, 200026: 3, 200046: 3, 200003: 3, 200006: 3}
        assert story.potential_black(rich) > S.BLACK_GOAL and story.wanted(28, rich, []) == ("O-04-66",)
        assert story.aleph_reroll([he], 28, False, facility=[], want=("O-04-66",), best=-5) and not story.aleph_reroll([he], 28, False, facility=[], want=("O-04-66",), best=5) and not story.aleph_reroll([he], 28, False, facility=[], want=(), best=-5)
        tool = [(0, X(300101, "T-09-85", "HE", 0), []), (0, X(300104, "O-09-91", "HE", 3), [])]
        assert story.bad_tools_904(tool, 4) and not story.bad_tools_904(tool + [(0, X(300106, "O-09-95", "TETH"), [])], 4)
        assert story.bad_tools_904(tool + [(0, X(300102, "T-09-86", "WAW", 6), [])], 4)      # 黄泉列车没人用就伤人，不算能收的
    finally:
        S.ACTIVE_RUN, story.max_ok_risk = old, ok
    inv = [{"id": 200019, "type": "WEAPON", "grade": "5"}, {"id": 200026, "type": "WEAPON", "grade": "4"}, {"id": 300058, "type": "ARMOR", "grade": "5"}]
    c = prepare.milestone_counts([{"level": 5, "stats": {"W": 81}}, {"level": 4, "stats": {"W": 60}}], inv)
    assert (c["l5"], c["w80"], c["aleph"], c["waw_armor"], c["red"]) == (1, 1, 2, 1, 1) and 20 < c["black"] < 35, c


def test_run10_plan():
    """第 10 周目（plan.md 第 13 节）：没有核心和任务，第 2–45 天不封顶；ALEPH 装备照穿；CENSORED 等不收；死 1–2 人不停。"""
    from lobotomy_ctl.play import story, workday
    S = schedule
    assert S.validate(10) == [], S.validate(10)
    ds = S.days(10)
    assert not any(d.cores or d.mission or d.makeup for d in ds.values()) and all(S.train_day(n, 10) == (2 <= n <= 45) for n in ds)
    assert not any(S.aleph_stored(n, 10) for n in ds) and S.milestone(7, 10)[0] == 10 and S.milestone(46, 10) == (0, {})
    L8 = {"meltdownLevel": 8, "meltdownGauge": 8, "meltdownMax": 12}
    assert S.train_room(L8, 1, 43) == 1 and S.train_room(dict(L8, meltdownGauge=9), 1, 43) == 0        # 比第 9 周目多留一格
    wd = workday.Workday.__new__(workday.Workday)
    wd.work_since = {}
    cr = lambda *st: {"creatures": [{"id": i, "state": x} for i, x in enumerate(st)]}
    assert wd._just_started(cr("WAIT", "WORKING"), 100.0) == 1 and wd._just_started(cr("WORKING", "WORKING"), 101.5) == 2
    assert wd._just_started(cr("WORKING", "WORKING"), 102.5) == 1 and wd._just_started(cr("WAIT", "WORKING"), 110.0) == 0
    assert [S.train_seconds(d, 10) for d in (2, 20, 21, 45)] == [900, 900, 1200, 1200] and S.train_seconds(20, 9) == 1800
    assert S.train_seconds(10, 10, [5] * 8 + [4] * 2) == 450 and S.train_seconds(10, 10, [5] * 6 + [4] * 4) == 900
    assert S.train_seconds(30, 10, [5] * 30) == 600 and S.train_seconds(36, 10, [5] * 42 + [4]) == 1200 and S.train_seconds(20, 9, [5]) == 1800
    old, ok = S.ACTIVE_RUN, story.max_ok_risk
    story.max_ok_risk = lambda t: 5
    try:
        S.ACTIVE_RUN = 10
        X = lambda meta, code, risk, obs=4: {"metaId": meta, "code": code, "risk": risk, "observeLevel": obs, "index": meta}
        cens, tale = X(100056, "O-03-89", "ALEPH"), X(100001, "O-01-12", "TETH")
        assert story.score_candidate(tale, 43, {"facility": []}, {})[0] > story.score_candidate(cens, 43, {"facility": []}, {})[0]
        assert story.bad_tools_904([(0, cens, [])], 43)          # 能收的只有 CENSORED：先重抽一次
        assert workday.loss_go_on(2) and not workday.loss_go_on(3) and "必须重开" not in workday.loss_verdict(2, [5, 4, 4]) and "必须重开" in workday.loss_verdict(3, [])
        assert workday.farm_day(ds[20], False, False, False)
        S.ACTIVE_RUN = 9
        assert not story.bad_tools_904([(0, cens, [])], 43) and not workday.loss_go_on(1) and "必须重开" in workday.loss_verdict(1, [5])
    finally:
        S.ACTIVE_RUN, story.max_ok_risk = old, ok


def test_turbo_clock():
    """加速时 client 按插件的虚拟墙钟计时、等待；开关前后时间连续、不倒退；第 48–50 天不加速。"""
    from lobotomy_ctl.clock import Clock
    c, slept = Clock(), []
    c.bind(slept.append)
    t0 = c.time()
    c.update(None)
    assert not c.virtual and c.time() - t0 < 1
    c.update(5.0)
    t1 = c.time()
    c.update(9.5)
    c.sleep(0.5)
    assert c.virtual and abs(c.time() - t1 - 4.5) < 1e-6 and slept == [0.5] and c.monotonic() == c.time()
    t2 = c.time()
    c.update(None)
    assert not c.virtual and 0 <= c.time() - t2 < 1 and c.strftime("%Y")
    assert schedule.turbo(47) and schedule.turbo(48) is None and schedule.turbo(50) is None


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
            print("ok", name)
    print(f"{n} checks passed")
