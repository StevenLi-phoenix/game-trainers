"""play 模块的单元级检查（不需要游戏）：python client/tests/test_play.py"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from lobotomy_ctl import knowledge, schedule  # noqa: E402
from lobotomy_ctl.play import handoff, prepare, story, workday  # noqa: E402
from lobotomy_ctl.realtime import handle_meltdowns  # noqa: E402

# 这里的大部分用例是第 5 周目实测出来的（按第 5 周目的表写的天数）。schedule.ACTIVE_RUN 已是 7：
# 这些用例在 RUN5 下跑（run_of(None) 调用时取 ACTIVE_RUN），第 6、7 周目的用例名字带 run6 / run7、自己切过去。
RUN5 = 5


class active_run:
    def __init__(self, run):
        self.run = run

    def __enter__(self):
        self.saved = schedule.ACTIVE_RUN
        schedule.ACTIVE_RUN = self.run

    def __exit__(self, *a):
        schedule.ACTIVE_RUN = self.saved


def A(i, lvl=1, R=1, W=1, B=1, P=1, sef="MALKUT", **kw):
    d = dict(id=i, name=f"a{i}", level=lvl, R=R, W=W, B=B, P=P, sefira=sef, hp=100, maxHp=100, sp=100, maxSp=100,
             state="IDLE", dead=False, panic=False)
    d.update(kw)
    return d


def test_knowledge_rules():
    # 樵夫：自律 >2 不能做；红舞鞋：自律 <3 不能做也不能镇压
    # 樵夫（第 9 周目第 23 天起每天做一次）：自律高的人也能做，计数器归零后不派人进门
    assert knowledge.agent_allowed(A(1, B=3), 100051)
    assert knowledge.enter_trap_blocked({"metaId": 100051, "qliphoth": 0, "qliphothMax": 1}, []) \
        and not knowledge.enter_trap_blocked({"metaId": 100051, "qliphoth": 1, "qliphothMax": 1}, [])
    # 高鸟：计数器 2 时放开，剩 1 就停（通用上限是 0.25 / 0.08）
    from lobotomy_ctl.play import workvalue as _wv
    ev = {"death": 0, "panic": 0, "drop": 0.6}
    bird = lambda q: _wv.acceptable(ev, A(1, lvl=5), {"metaId": 100035, "risk": "WAW", "qliphoth": q, "qliphothMax": 2})
    assert bird(2) is None and "counter drop" in bird(1)
    assert not knowledge.agent_allowed(A(1, B=2), 100003) and not knowledge.can_suppress(A(1, B=2), 100003)
    assert knowledge.rule(100031).get("no_work") and knowledge.rule(100031).get("no_meltdown")
    assert knowledge.codex()[100007]["ego"][0]["maxNum"] == 1
    # 导出给插件的部分仍只有抽取和镇压规则
    j = knowledge.export()
    assert j["suppress"]["100003"]["minLevel"] == {"B": 3} and "100051" not in j["suppress"]


def test_meltdown_respects_no_meltdown_and_exclude():
    s = {"meltdowns": [{"creature": 1, "handledBy": None}, {"creature": 2, "handledBy": None}],
         "agents": [A(1), A(2)], "creatures": [{"id": 1, "metaId": 100031}, {"id": 2, "metaId": 100009}]}

    class FC:
        def call(self, cmd, **a):
            return {"1": {"2": {"R": 0.9}}, "2": {"2": {"R": 0.95}}}
    acts = handle_meltdowns(FC(), s, exclude={2})
    assert acts == [("agent.work", {"agent": 1, "creature": 2, "work": "R"})], acts   # 银河之子不处理；员工 2 已有安排
    # 工具的熔毁不派工作（agent.work 会被拒绝；第 4 天每轮都重发了一次）
    s2 = {"meltdowns": [{"creature": 4, "handledBy": None}], "agents": [A(1)],
          "creatures": [{"id": 4, "metaId": 300108, "isKit": True}]}
    assert handle_meltdowns(FC(), s2) == []


def test_score_candidate():
    team0 = {"n": 3, "l3": 0, "he_armor_l3": 0, "waw_armor_l4": 0}
    inv = {}
    old_lady = {"index": 0, "metaId": 100021, "risk": "TETH", "code": "O-01-12", "observeLevel": 4}
    dtm = {"index": 1, "metaId": 100024, "risk": "ZAYIN", "code": "O-05-47", "observeLevel": 4, "extractRule": "refused: x"}
    waw = {"index": 2, "metaId": 100008, "risk": "WAW", "code": "O-02-40", "observeLevel": 0, "extractRule": "needs force=true"}
    s0, _ = story.score_candidate(old_lady, 3, team0, inv)
    s1, w1 = story.score_candidate(dtm, 3, team0, inv)
    s2, w2 = story.score_candidate(waw, 3, team0, inv)
    assert s1 == -1000 and s2 < s0 and "needs force" in w2 and any("risk above" in w for w in w2)
    # ALEPH 目标从 ALEPH_TARGETS.fromDay 起加分（第 5 周目重排后 fromDay=99；这里临时设成 13 测打分本身）
    strong = {"n": 20, "l3": 8, "he_armor_l3": 6, "waw_armor_l4": 3}
    nova = {"index": 0, "metaId": 100058, "risk": "ALEPH", "code": "O-03-93", "observeLevel": 4}
    saved = dict(schedule.ALEPH_TARGETS)
    schedule.ALEPH_TARGETS["fromDay"] = 13
    try:
        a12, _ = story.score_candidate(nova, 12, strong, inv)
        a13, w13 = story.score_candidate(nova, 13, strong, inv)
    finally:
        schedule.ALEPH_TARGETS.clear()
        schedule.ALEPH_TARGETS.update(saved)
    assert a13 - a12 == 80 and "plan 2.3 ALEPH target" in w13
    # 工具：不按"没有 PE"处理；信念与承诺扣分（第 4 天实测默认选中了它）
    kits = [{"index": i, "metaId": m, "risk": "ZAYIN", "code": c, "observeLevel": 0}
            for i, (m, c) in enumerate(((300108, "T-09-97"), (300101, "T-09-85"), (300007, "O-09-81")))]
    ks = [story.score_candidate(k, 4, team0, inv)[0] for k in kits]
    assert ks[0] < min(ks[1:]) and min(ks) > -500, ks
    assert story.max_ok_risk(team0) == 3 and story.max_ok_risk(strong) == 5
    # 棘刺公交：工作和镇压都要自律 4；队伍最高自律 3 时扣分，排到稻草人后面
    t8 = {"n": 9, "l3": 4, "he_armor_l3": 4, "waw_armor_l4": 0, "maxStat": {"R": 2, "W": 3, "B": 3, "P": 3}}
    bus = {"index": 2, "metaId": 100057, "risk": "HE", "code": "O-02-98", "observeLevel": 4}
    sb, wb = story.score_candidate(bus, 8, t8, inv)
    sb0, _ = story.score_candidate(bus, 8, dict(t8, maxStat={"B": 4}), inv)
    assert sb0 - sb == 60 and any("nobody meets B4" in w for w in wb), wb


def test_research_pick():
    opts = [{"id": 1, "name": "强化雇用程序"}, {"id": 2, "name": "异想体应对手册"}, {"id": 3, "name": "普及培训手册"}]
    assert prepare.pick_research(opts)["id"] == 3
    assert prepare.pick_research([]) is None
    # 插件的 name 恒为 UNKNOWN（本地化键 Research_<id> 不存在）：按 ResearchDesc.xml 补名字再排
    names = {701: "处决弹", 702: "逆卡巴拉能量干扰立场", 703: "兔子", 801: "肉体治疗弹", 803: "强化肉体，精神治疗弹", 501: "反物理立场盾"}
    unk = [{"id": i, "name": "UNKNOWN"} for i in (703, 702, 701)]
    named = prepare.name_research(unk, names)
    assert [o["name"] for o in named] == ["兔子", "逆卡巴拉能量干扰立场", "处决弹"]
    assert prepare.pick_research(named)["id"] == 701
    assert prepare.pick_research(prepare.name_research([{"id": 703, "name": "UNKNOWN"}, {"id": 702, "name": "UNKNOWN"}], names))["id"] == 702
    assert prepare.pick_research(prepare.name_research([{"id": 803, "name": "UNKNOWN"}, {"id": 801, "name": "UNKNOWN"}], names))["id"] == 801
    assert prepare.pick_research(prepare.name_research([{"id": 501, "name": "UNKNOWN"}, {"id": 801, "name": "UNKNOWN"}], names))["id"] == 501
    real = prepare.research_names()
    if real:   # 本机有游戏目录时，真表要能认出这些 id
        assert real.get(701) == "处决弹" and real.get(1) == "TT2协议", {k: real.get(k) for k in (1, 701)}


def test_plan_hires():
    sef = [{"sefira": "MALKUT", "allocateMax": 5, "agents": [1, 2, 3]}]
    assert schedule.staff_target(3) == 6 and schedule.staff_target(11) == 18 and schedule.staff_target(50) == 35
    assert prepare.plan_hires(3, 3, sef, 0, lob=3, reserve=0) == 2          # 部门容量 5 封顶
    assert prepare.plan_hires(3, 3, sef, 0, lob=1, reserve=0) == 1          # LOB 封顶
    two = sef + [{"sefira": "HOD", "allocateMax": 3, "agents": []}]
    assert prepare.plan_hires(6, 3, two, 0, lob=10, reserve=4) == 5          # 目标 9 人，容量 8 封顶
    assert prepare.plan_hires(6, 3, two, 0, lob=3, reserve=4) == 0


def test_l5_and_newbie_upgrades():
    a = A(1, R=4, W=4, B=4, P=3)                     # 和 15：补最便宜的一级（R/W/B 升 V 要 4）
    assert prepare.l5_finishers([a], 4) == [(1, "B", 5)]
    assert prepare.l5_finishers([a], 3) == []
    assert prepare.newbie_upgrades([A(1), A(2, R=2, W=2)], 3) == [(1, "W", 2), (1, "R", 2)]


def test_plan_equip():
    agents = [A(1, lvl=2, W=3), A(2, lvl=1), A(3, lvl=1)]
    inv = [{"instanceId": 10, "type": "ARMOR", "grade": "4", "owner": 3, "requires": {"W": 3}},   # 只有 1 号能穿
           {"instanceId": 11, "type": "ARMOR", "grade": "2", "owner": 1, "requires": {}},
           {"instanceId": 12, "type": "ARMOR", "grade": "1", "owner": None, "requires": {}},
           {"instanceId": 13, "type": "WEAPON", "grade": "3", "owner": None, "requires": {}}]
    out = dict(prepare.plan_equip(agents, inv, "ARMOR"))
    assert out[1] == 10 and out.get(2) == 11 and out.get(3) == 12, out
    assert dict(prepare.plan_equip(agents, inv, "ARMOR", fixed={"1": 11})) == {2: 12}   # 模型指定 1 号留着 11
    assert prepare.plan_equip(agents, inv, "WEAPON") == [(1, 13)]


CB = {"defenseLevel": 3, "defense": {"R": 0.8, "W": 1.0, "B": 1.2, "P": 2.0}}   # HE 护甲


def test_workvalue_formula():
    from lobotomy_ctl.play import workvalue as wv
    # 源码系数（UseSkill.CalculateLevelExp / CalculateDmgExp）
    assert wv.level_coef(1, 3) == 1.2 and wv.level_coef(1, 2) == 1.0 and wv.level_coef(3, 1) == 0.6
    assert wv.dmg_coef(0.95) == 0.4 and wv.dmg_coef(0.5) == 1.0 and wv.dmg_coef(0.05) == 1.5
    assert wv.ego_mult(2, 3) == 0.8 and wv.ego_mult(4, 1) == 1.5
    assert abs(wv.binom_tail(2, 0.5, 1) - 0.75) < 1e-9
    a = A(1, W=2, hp=45, maxHp=45, sp=45, maxSp=45, combat=CB)
    bird = {"id": 2, "metaId": 100020, "risk": "TETH", "qliphothMax": 4, "qliphoth": 4}
    sin = {"id": 1, "metaId": 100009, "risk": "ZAYIN"}
    # 同样的成功率下 TETH 箱子多、会受伤 -> 经验比 ZAYIN 多
    assert wv.evaluate(a, bird, "B", 0.75)["exp"] > wv.evaluate(a, sin, "B", 0.75)["exp"]
    # 15 HP 的 L1 做红伤 TETH 会死：拒绝；30 HP 可以
    weak = A(2, hp=15, maxHp=15, sp=20, maxSp=20, combat=CB)
    assert wv.acceptable(wv.evaluate(weak, bird, "B", 0.6), weak, bird).startswith("death")
    ok = dict(weak, hp=30, maxHp=30)
    assert wv.acceptable(wv.evaluate(ok, bird, "B", 0.6), ok, bird) is None
    # 1.76 兆赫：差 80% / 普通 40% 掉计数器；计数器 4 能做，剩 1 不做
    mhz = {"id": 3, "metaId": 100007, "risk": "TETH", "qliphothMax": 4, "qliphoth": 4}
    ev = wv.evaluate(a, mhz, "P", 0.6)
    assert 0.3 < ev["drop"] < 0.5 and wv.acceptable(ev, a, mhz) is None
    assert "counter" in wv.acceptable(ev, a, dict(mhz, qliphoth=1))
    # 低精神 + 白伤：恐慌（W 最高 = 自杀型，门槛最严）
    fragile = A(3, W=2, hp=45, maxHp=45, sp=8, maxSp=40, combat=CB)
    assert wv.acceptable(wv.evaluate(fragile, mhz, "R", 0.45), fragile, mhz).startswith("panic")
    # 惩戒鸟的工作结果不影响计数器
    assert wv.evaluate(a, bird, "W", 0.5)["drop"] == 0


def test_pick_work():
    a1 = A(1, lvl=2, R=2, W=2, B=1, P=1, hp=30, maxHp=30, sp=31, maxSp=31, combat=CB)
    a2 = A(2, lvl=1, hp=15, maxHp=15, sp=19, maxSp=19, combat=CB)
    a3 = A(3, lvl=2, B=3, state="WORKING", combat=CB)
    agents = [a1, a2, a3]
    crs = [{"id": 2, "metaId": 100020, "risk": "TETH", "workable": True, "qliphothMax": 4, "qliphoth": 4, "sefira": "MALKUT"},
           {"id": 6, "metaId": 100009, "risk": "ZAYIN", "workable": True, "qliphothMax": 0, "qliphoth": 0, "sefira": "MALKUT"},
           {"id": 7, "metaId": 100031, "risk": "HE", "workable": True, "qliphothMax": 5, "qliphoth": 5, "sefira": "MALKUT"}]
    M = {"1": {"2": {"R": 0.45, "W": 0.65, "B": 0.6, "P": 0.35}, "6": {"W": 0.75, "B": 0.75}, "7": {"R": 0.99}},
         "2": {"2": {"R": 0.45, "W": 0.65, "B": 0.6, "P": 0.35}, "6": {"W": 0.75, "B": 0.75}}}
    kw = dict(need_pe=set(), over={}, taken=set(), worked_level={}, meltdown_level=1, locked={})
    rej = []
    jobs = workday.pick_work(agents, crs, M, rejects=rej, **kw)
    by_a = {j[0]: j for j in jobs}
    # 30 HP 的 1 号去做 TETH（经验更多），15 HP 的 2 号只能做一罪与百善；3 号在工作；银河之子 no_work
    assert by_a[1][1] == 2 and by_a[2][1] == 6 and 3 not in by_a, jobs
    assert any(r[0] == 2 and r[1] == 2 and r[4].startswith("death") for r in rej), rej
    over = {"O-02-56": {"never": True}}
    jobs2 = workday.pick_work(agents, [dict(crs[0], code="O-02-56")], M, **dict(kw, over=over))
    assert not jobs2
    # 轮换：一样的两个人抢一只，今天做得少的先
    twins = [A(4, hp=45, maxHp=45, sp=45, maxSp=45, combat=CB), A(5, hp=45, maxHp=45, sp=45, maxSp=45, combat=CB)]
    Mt = {"4": {"6": {"B": 0.75}}, "5": {"6": {"B": 0.75}}}
    assert workday.pick_work(twins, crs[1:2], Mt, **kw)[0][0] == 4
    assert workday.pick_work(twins, crs[1:2], Mt, work_count={4: 2}, **kw)[0][0] == 5
    # 模型的 min_prob 仍是硬下限
    assert not workday.pick_work([a1], crs[:1], M, **dict(kw, over={"100020": {"min_prob": 0.7}}))
    # WAW 过载：同一熔毁等级只派一次
    waw = {"id": 8, "metaId": 1, "risk": "WAW", "workable": True, "qliphothMax": 0, "sefira": "MALKUT"}
    M2 = {"1": {"8": {"R": 0.95}}}
    assert workday.pick_work(agents, [waw], M2, **kw)
    assert not workday.pick_work(agents, [waw], M2, **dict(kw, worked_level={8: 1}))


def test_fighters():
    sef = {"p1": "MALKUT", "p2": "HOD"}
    agents = [A(i, lvl=3, sef="MALKUT") for i in range(1, 4)] + [A(4, lvl=1, sef="MALKUT")]
    armor = {1: 3, 2: 3, 3: 3}
    noon = {"id": 99, "kind": "ordeal", "ordealType": "MachineNoon", "passage": "p1"}
    assert workday.fighters_for(noon, agents, armor, set(), sef) == [1, 2, 3]
    assert workday.fighters_for(noon, agents, {1: 3, 2: 3}, set(), sef) == []           # 不到 3 人不硬打
    dawn = {"id": 98, "kind": "ordeal", "ordealType": "MachineDawn", "passage": "p1"}
    assert 4 in workday.fighters_for(dawn, agents, {}, set(), sef)
    # 正在去做熔毁工作（MANAGE）的人不拉去打（第 8 天 a4 去熔毁的路上被改派，熔毁连派 6 次）
    walking = [A(4, lvl=1, sef="MALKUT", state="MANAGE")]
    assert workday.fighters_for(dawn, walking, {}, set(), sef) == []
    bird = {"id": 97, "kind": "creature", "metaId": 100020, "risk": "TETH", "passage": "p1"}
    assert workday.fighters_for(bird, agents, armor, set(), sef) == []                  # 惩戒鸟不镇压


def test_handoff_format():
    d = {"day": 3, "cleared": True, "result": "能源 45/45", "attempts": 1, "deaths": ["X(L1) 死于 Y（R）"],
         "levels": {1: 3, 2: 2, 3: 1}, "armor": [2, 2, 4, 0], "weapon": [3], "missions": ["104 黄昏将至 0/1（inProgress）"],
         "overtime": "未加班", "next": handoff.next_plan(4), "story": "第 4 天剧情：抽取 A", "notes": ["n1"]}
    t = handoff.format_entry(d)
    for s in ("## 第 3 天", "通关", "X(L1) 死于 Y", "L3 1 / L4 0 / L5 0", "护甲 无×1 TETH×2 WAW×1", "104 黄昏将至",
              "下一天（第 4 天）计划：扩建 马库特", "问题：n1"):
        assert s in t, (s, t)


def test_bad_kills_and_infect():
    """韦尔奇乐牌汽水：结果“差”（≤4/10 箱）即死；裸巢：非“优”时按已损失生命比例感染。都计入死亡概率，高风险的工作不派。"""
    from lobotomy_ctl.play import workvalue as wv
    a = A(1, lvl=4, R=4, W=4, B=4, P=4, hp=70, maxHp=70, sp=70, maxSp=70, combat=CB)
    x = {"id": 5, "metaId": 100028, "risk": "ZAYIN", "workable": True, "qliphothMax": 0, "qliphoth": 0, "sefira": "MALKUT"}
    assert wv.evaluate(a, x, "P", 0.5)["death"] > 0.3
    assert wv.evaluate(a, x, "R", 0.78)["death"] > wv.BAD_KILLS_DEATH > wv.evaluate(a, x, "R", 0.85)["death"]
    kw = dict(need_pe=set(), over={}, taken=set(), worked_level={}, meltdown_level=1, locked={})
    assert not workday.pick_work([a], [x], {"1": {"5": {"R": 0.5, "W": 0.5, "B": 0.5, "P": 0.5}}}, **kw)
    assert workday.pick_work([a], [x], {"1": {"5": {"R": 0.85, "W": 0.5, "B": 0.5, "P": 0.5}}}, **kw)
    n = dict(x, metaId=100046, risk="WAW")
    full, hurt = wv.evaluate(a, n, "R", 0.7)["death"], wv.evaluate(dict(a, hp=35), n, "R", 0.7)["death"]
    assert wv.evaluate(a, n, "R", 1.0)["death"] == 0.0 and hurt > full > 0.0, (full, hurt)


def test_run9_training_days():
    """第 9 周目练级日（plan.md 12.24、12.25）：第 11–30 天不设加班上限；抽取按经验和用得上的装备打分；LOB 买换点最多的级；喝汽水的人不算恐慌。"""
    from lobotomy_ctl import knowledge as kb, realtime
    from lobotomy_ctl.play import story, workvalue as wv
    assert [n for n, d in schedule.days(9).items() if d.overtime_cap == schedule.NO_CAP and d.day < 46] == list(range(11, 41)) + [44, 45]
    assert schedule.day(36, 9).extract_want == ("O-02-74", "T-04-50", "O-04-66", "F-05-32") and schedule.day(37, 9).extract_want == ("O-04-66", "F-05-32")     # 904
    assert not schedule.dusk_day(schedule.days(9)[15]) and not schedule.ordeal_possible(20, "DUSK") and schedule.ordeal_possible(21, "DUSK")
    assert schedule.ACTIVE_RUN != 9 or workday.farm_day(schedule.days(9)[18], False, False, False)      # 碧蓝新星：练级日不封顶也能攒
    h = {"kind": "agent", "panic": False, "crazy": True, "passage": "T-left-way4@creature"}
    assert realtime.harmless_crazy(h) and not realtime.harmless_crazy(dict(h, panic=True)) and not realtime.harmless_crazy(dict(h, passage="group@32"))
    asleep = dict(h, passage="group@73", uncontrollable="Uncontrollable_Baku")      # 第 11 周目第 48 天：被催眠的人不是镇压目标
    assert realtime.harmless_crazy(asleep) and not realtime.harmless_crazy(dict(asleep, uncontrollable="Uncontrollable_RedShoes"))
    jobs = [(1, 10, "R", 0.9), (2, 11, "R", 0.9)]
    crew = [dict(id=i, level=5, state="SUPPRESS_WORKER") for i in range(3, 12)]
    assert len(workday.dawn_trickle(jobs, crew)) == 2 and not workday.dawn_trickle(jobs, [dict(a, state="MANAGE") for a in crew])
    s = {"energy": 472, "energyNeed": 1880, "creatures": [{"id": 1, "state": "WAIT"}]}        # 停摆：镇压同事的人不算在工作
    assert workday.idle_since(s, crew, 5.0, 70.0) == 5.0 and workday.idle_since(s, crew, None, 70.0) == 70.0
    assert workday.idle_since(s, [dict(crew[0], state="MANAGE")], 5.0, 70.0) is None and workday.idle_since(dict(s, energy=1880), crew, 5.0, 70.0) is None
    assert workday.idle_since(dict(s, creatures=[{"id": 1, "state": "WORKING"}]), crew, 5.0, 70.0) is None
    assert workday.panic_wait([dict(crew[0], state="CANNOT_CONTROLL")], 0) and not workday.panic_wait(crew, 0)
    from types import SimpleNamespace as NS
    said = []
    w = NS(idle_t=None, idle_held=False, keth_wait=10.0, keth_full=None, reroll_t=20.0, prepos={2: 5.0}, c=None, ctx=NS(say=said.append))

    def dog(t, gate=(), cut=(), acts=()):
        workday.Workday._watchdog(w, dict(s, meltdownLevel=2), crew, list(acts), t, list(gate), 3, list(cut))
    dog(0, gate=["回血"])
    dog(100, gate=["回血"])
    dog(101, cut=["就位"])
    dog(150, cut=["就位"])
    assert not said and w.prepos == {2: 5.0} and w.keth_wait == 10.0            # 有意停派、就位：不报、不动状态
    dog(160, cut=["黎明前细流"])
    dog(200, cut=["黎明前细流"])
    assert not said                                                             # 停派结束后重新计时
    dog(221, cut=["黎明前细流"])
    assert len(said) == 1 and "黎明前细流" in said[0] and w.keth_wait == w.reroll_t == -1e9      # 等待按到期算，不重新等
    dog(300, acts=[("agent.work", {})])
    assert w.idle_t is None and len(said) == 1
    by = {c["code"]: i for i, c in kb.codex().items()}
    team = {"cands": [dict(zip("RWBP", map(int, s))) for s in ("4443", "4343", "4333", "3333")]}
    assert story.train_value(by["F-01-37"], team) > 4 * story.train_value(by["F-01-02"], team) > 0
    he = next(g["id"] for c in kb.codex().values() for g in c.get("ego") or [] if g["type"] == "ARMOR" and int(g["grade"]) == 3 and g["id"] not in kb.NO_EQUIP)
    assert story.ego_gain(by["F-01-02"], {}, 20)[0] > 0 and not any("armor" in w for w in story.ego_gain(by["F-01-02"], {he: 20}, 20)[1])
    a = dict(A(1, R=4, W=3, B=4, P=3), stats={"R": 78, "W": 49, "B": 79, "P": 61})
    assert prepare.value_upgrades([a], 4) == [(1, "W", 4)] and not prepare.value_upgrades([dict(a, stats={"R": 80, "W": 63, "B": 80, "P": 61})], 9)
    assert wv.stat_weight({"R": 5, "W": 5, "B": 5, "P": 5, "stats": {"R": 100, "W": 90, "B": 90, "P": 90}}, "R") == 0.0
    dc, ce = (next(g for c in kb.codex().values() for g in c.get("ego") or [] if g["type"] == "WEAPON" and g["id"] == i) for i in (200065, 200056))
    v = lambda g: prepare.weapon_value({"id": g["id"], "name": g["name"], "grade": g["grade"]})
    assert 0 < v(ce) < 25, (v(dc), v(ce))      # 五条伤害相加会有 60 以上


def test_run9_dusk_days():
    """第 21–30 天（plan.md 12.25）：ALEPH 装备不配；死人先停下，丢 ALEPH 标出来；L8 槽剩 1 格、手上的活做完才收工。"""
    from types import SimpleNamespace as NS
    old = schedule.ACTIVE_RUN
    try:
        schedule.ACTIVE_RUN = 9
        ctx = NS(day=27, call=lambda *a, **k: [{"id": 200019, "grade": "5"}, {"id": 200047, "grade": "4"}])
        assert [e["grade"] for e in prepare._inventory(ctx, 27)] == ["4"] and len(prepare._inventory(ctx, 43)) == 2
        wd = NS(dead0={9}, can_restart=True, ctx=ctx, armor={1: 4, 2: 5}, weapon={1: 200047}, train_full=None, ctl_ok={})
        s = {"agents": [A(1, lvl=5), A(2, lvl=5, state="WORKING"), A(9, lvl=4)]}
        s["agents"][2]["dead"] = True
        assert workday.Workday._loss(wd, s, False) is None
        s["agents"][0]["dead"] = True
        assert "先查原因" in workday.Workday._loss(wd, s, False)
        assert "丢了 2 件 WAW" in workday.Workday._loss(wd, s, False)
        wd.armor[1] = 3
        assert "不重开" in workday.Workday._loss(wd, s, False)
        wd.armor[1] = 4
        v = workday.loss_verdict
        assert "不重开" in v(2, [3, 4, 3, 3]) and "必须重开" in v(3, [3]) and "必须重开" in v(1, [4, 4]) and "必须重开" in v(1, [5, 3])
        s["agents"][1]["dead"] = True
        assert "必须重开" in workday.Workday._loss(wd, s, False) and workday.Workday._loss(wd, s, True) is None
        s["agents"][1]["dead"] = False
        # 睡着叫不醒的人（空虚之梦）60 秒后也算；进程启动时就这样的不算
        z = {"playTime": 0, "agents": [A(3, lvl=5), A(4, lvl=5, state="CANNOT_CONTROLL")]}
        assert workday.Workday._loss(wd, z, False) is None
        z["agents"][0].update(state="CANNOT_CONTROLL")
        assert workday.Workday._loss(wd, dict(z, playTime=50), False) is None and "死人" in workday.Workday._loss(wd, dict(z, playTime=61), False)
        assert [a["id"] for a in workday.lost_at_end(z["agents"])] == [3, 4] and knowledge.rule(100060)["no_suppress"]
        s.update(meltdownLevel=8, meltdownGauge=11, meltdownMax=12)
        assert not workday.Workday._train_wrap(wd, s, 100.0) and workday.Workday._train_wrap(wd, s, 161.0)
        assert not workday.Workday._train_wrap(wd, dict(s, meltdownGauge=10), 170.0) and wd.train_full is None
    finally:
        schedule.ACTIVE_RUN = old


def test_porccu_rules():
    """棘刺公交（Porccu.cs）：B≤3 结果优即死、差掉计数器；日常只派 B≥4 专人；熔毁先等专人，否则按计数器限死亡概率。"""
    from lobotomy_ctl.play import workvalue as wv
    from lobotomy_ctl.realtime import meltdown_fallback
    P = 100057
    b3, b4 = A(1, lvl=3, R=2, W=3, B=3, P=2, hp=60, maxHp=60, sp=60, maxSp=60, combat=CB), \
        A(2, lvl=3, R=2, W=2, B=4, P=2, hp=60, maxHp=60, sp=60, maxSp=60, combat=CB)
    assert knowledge.good_kills(b3, P) and not knowledge.good_kills(b4, P)
    assert not knowledge.agent_allowed(b3, P) and knowledge.agent_allowed(b4, P)
    x = {"id": 7, "metaId": P, "risk": "HE", "workable": True, "qliphothMax": 2, "qliphoth": 2, "sefira": "MALKUT"}
    # p=0.6：P(优)=P(≥15/18)≈0.033 计入 B3 的死亡概率；B4 不算
    e3, e4 = wv.evaluate(b3, x, "R", 0.6), wv.evaluate(b4, x, "R", 0.6)
    assert 0.03 < e3["death"] < 0.04 and e4["death"] < 0.001, (e3, e4)
    assert 0.12 < e4["drop"] < 0.15        # 差（≤8 箱）必掉
    # 日常派工：B3 从不派，B4 可以
    kw = dict(need_pe=set(), over={}, taken=set(), worked_level={}, meltdown_level=1, locked={})
    M = {"1": {"7": {"R": 0.6, "W": 0.4, "B": 0.5, "P": 0.3}}, "2": {"7": {"R": 0.6, "W": 0.4, "B": 0.5, "P": 0.3}}}
    assert not workday.pick_work([b3], [x], M, **kw)
    assert workday.pick_work([b3, b4], [x], M, **kw)[0][0] == 2
    # 熔毁：专人活着且时间够 -> 等；没有专人 -> 计数器 2 只接受死亡 ≤1.5%（B 工作 0.5），计数器 1 接受 R 0.6
    m = {"creature": 7, "secondsLeft": 50, "counter": "2/2"}
    assert meltdown_fallback(m, x, [b3], [b3, dict(b4, state="WORKING")], M) is None
    assert meltdown_fallback(dict(m, secondsLeft=10), x, [b3], [b3, b4], M)[1:] == (1, "B")
    assert meltdown_fallback(m, x, [b3], [b3], M)[1:] == (1, "B")
    assert meltdown_fallback(dict(m, counter="1/2"), dict(x, qliphoth=1), [b3], [b3], M)[1:] == (1, "R")
    # 成功率太高（P(优) 大）谁都不派：让计数器掉 1 也比死人好
    Mh = {"1": {"7": {"R": 0.8, "W": 0.8, "B": 0.8, "P": 0.8}}}
    assert meltdown_fallback(m, x, [b3], [b3], Mh) is None
    # handle_meltdowns 整体：没有专人时由 fallback 派 B3
    s = {"meltdowns": [{"creature": 7, "handledBy": None, "secondsLeft": 40, "counter": "2/2"}], "agents": [b3], "creatures": [x]}

    class FC:
        def call(self, cmd, **a):
            return M
    assert handle_meltdowns(FC(), s) == [("agent.work", {"agent": 1, "creature": 7, "work": "B"})]
    # 部署：没人 B4 时花 3 LOB 把 B3 的人补到 4；LOB 不够或已有专人则不补
    ags = [A(1, lvl=3, B=3), A(2, lvl=2, B=2), A(3, lvl=3, B=3)]
    crs = [{"metaId": P}, {"metaId": 100009}]
    assert prepare.specialist_upgrades(ags, crs, 6) == [(1, "B", 4)]
    assert prepare.specialist_upgrades(ags, crs, 2) == []
    assert prepare.specialist_upgrades(ags + [A(4, B=4)], crs, 6) == []
    assert prepare.specialist_upgrades([A(2, lvl=2, B=2)], crs, 6) == [(2, "B", 3), (2, "B", 4)]
    assert prepare.specialist_upgrades(ags, [{"metaId": 100009}], 6) == []


def test_engaged_fighters():
    """已在打任一现存敌对单位的人不改派（游戏 AI 在同群单位间自己换目标，第 8 天 a7/a8 target=6 却被改派去 5）。"""
    ags = [A(1, state="SUPPRESS_CREATURE", target=6), A(2, state="SUPPRESS_CREATURE", target=99),
           A(3, state="IDLE"), A(4, state="SUPPRESS_WORKER", targetWorker=7)]
    hs = [{"id": 5, "kind": "ordeal"}, {"id": 6, "kind": "ordeal"}, {"id": 7, "kind": "agent"}]
    assert workday.engaged_fighters(ags, hs) == {1: 6, 4: 7}


def test_black_swan_rules():
    """黑天鹅之梦 F-02-70（BlackSwan.cs）：沟通 0%、普通/差各当天只掉一次计数器。第一次派工前必须过这项。"""
    r = knowledge.rule(100045)
    assert r["avoid"] == ["B"] and r["counter_once"] and r["counter"] == {"BAD": 1.0, "NORM": 1.0}
    # 派工规则不变；抽取在第 6 周目定为 never（妹妹经过门口给每只异想体 −1，plan.md 第 10 节），设施里已有的照常做
    assert not r.get("no_work") and knowledge.export()["extract"]["100045"]["tier"] == "never"
    assert knowledge.allowed_works(A(1, R=3, W=3, B=3, P=3), 100045) == {"R", "W", "P"}
    # 当天已出现过“普通”：之后只有“差”还会掉计数器；两种都出现过就不再掉
    assert knowledge.counter_today(r, {"NORM"})["counter"] == {"BAD": 1.0}
    assert knowledge.counter_today(r, {"NORM", "BAD"})["counter"] == {}
    assert knowledge.counter_today(knowledge.rule(100001), {"NORM"}) == knowledge.rule(100001)   # 别的不受影响
    seen = {}
    workday.track_feelings(seen, [{"id": 7, "metaId": 100045, "feeling": "NORM"}, {"id": 8, "metaId": 100001, "feeling": "BAD"},
                                  {"id": 7, "metaId": 100045, "feeling": "GOOD"}])
    assert seen == {7: {"NORM"}}
    # pick_work：WAW 白伤 5–6 × 24 箱，属性 III 的人 SP 100 做 45% 的工作恐慌概率高 -> 拒绝；显示 0% 的更不派
    x = {"id": 7, "metaId": 100045, "risk": "WAW", "qliphoth": 5, "qliphothMax": 5, "workable": True, "sefira": "NETZACH"}
    weak = A(1, lvl=3, R=3, W=2, B=3, P=3, sp=40, maxSp=40, combat={"defense": {"W": 1.2}, "defenseLevel": 3})
    rej: list = []
    jobs = workday.pick_work([weak], [x], {"1": {"7": {"R": 0.45, "W": 0.0, "B": 0.0, "P": 0.45}}}, need_pe=set(), over={},
                             taken=set(), worked_level={}, meltdown_level=1, locked={}, rejects=rej)
    assert jobs == [] and rej and all(w != "B" for _, _, w, _, _ in rej), (jobs, rej)
    # 熔毁：同部门 0% 的人排在别部门 50% 的人后面
    s = {"meltdowns": [{"creature": 7, "handledBy": None}], "agents": [A(1, lvl=3, sef="NETZACH"), A(2, lvl=3, sef="MALKUT")],
         "creatures": [x]}

    class FC:
        def call(self, cmd, **a):
            return {"1": {"7": {"R": 0.0, "W": 0.0, "P": 0.0}}, "2": {"7": {"R": 0.5, "W": 0.4, "P": 0.5}}}
    acts = handle_meltdowns(FC(), s)
    assert acts and acts[0][1]["agent"] == 2 and acts[0][1]["work"] in ("R", "P"), acts


def test_extract_whitelist():
    """schedule 的 extract_only（第 13 天：WAW 以上只选 ALEPH_TARGETS）由打分执行，不靠 extract 的中文描述。"""
    d13 = schedule.day(13)
    assert d13.extract_only and d13.extract_only["minRisk"] == "WAW" and "O-03-93" in d13.extract_only["codes"]
    assert "只选清单" in schedule.extract_text(d13) and schedule.day(14).extract_only is None
    team = {"n": 14, "l3": 8, "he_armor_l3": 8, "waw_armor_l4": 2, "maxStat": {"R": 5, "W": 4, "B": 5, "P": 3}}
    swan = {"index": 0, "metaId": 100045, "code": "F-02-70", "risk": "WAW", "observeLevel": 0}
    he = {"index": 1, "metaId": 100009, "code": "F-01-69", "risk": "HE", "observeLevel": 0}
    nova = {"index": 2, "metaId": 100058, "code": "O-03-93", "risk": "ALEPH", "observeLevel": 0}
    sc = {x["index"]: story.score_candidate(x, 13, team, {}) for x in (swan, he, nova)}
    assert any("whitelist" in w for w in sc[0][1]) and sc[0][0] < sc[1][0] and sc[0][0] < sc[2][0], sc
    # 第 5 周目第 18 天重排：703 移到第 6 周目，ALEPH 目标不再加分（schedule.ALEPH_TARGETS）
    assert not any("ALEPH target" in w for w in sc[2][1]) and schedule.aleph_targets()["fromDay"] > 45
    # 第 21 天：TETH 以上只要霍德 10 的易杀出逃者
    d21 = schedule.day(21)
    assert d21.extract_only == schedule.HOD10_ESCAPERS
    murderer = {"index": 0, "metaId": 100018, "code": "T-01-54", "risk": "TETH", "observeLevel": 0}
    assert not any("whitelist" in w for w in story.score_candidate(murderer, 21, team, {})[1])
    assert any("whitelist" in w for w in story.score_candidate(he, 21, team, {})[1])
    assert not any("whitelist" in w for w in story.score_candidate(swan, 14, team, {})[1])


def test_spare_lob_upgrades():
    """第 13 天开局 18 LOB 闲置：剩余 LOB 给 L5 候选买 R/W/B，先补到 L5 差一级的人，再买最便宜的；不点正义。"""
    ags = [A(1, lvl=4, R=4, W=4, B=4, P=3), A(2, lvl=3, R=3, W=3, B=2, P=3), A(3, lvl=5, R=5, W=4, B=5, P=3),
           A(4, lvl=1, R=1, W=1, B=1, P=1)]
    out = prepare.spare_lob_upgrades(ags, 6)
    assert out[0] == (1, "R", 5), out                       # 等级和 15 -> 16
    assert all(k != "P" for _, k, _ in out) and all(a != 3 for a, _, _ in out), out   # 已是 L5 的不买
    assert prepare.spare_lob_upgrades(ags, 6, n=2) == [(1, "R", 5), (2, "B", 3)]        # 只给前 n 名候选
    assert sum(prepare.UPGRADE_COST[k][lv - 1] for _, k, lv in out) <= 6
    assert prepare.spare_lob_upgrades(ags, 0) == []
    # 第 20 天 Kim Nari：显示 4534（含饰品加成）但 level 4；只补加成影响不到的 B（56 比 III 下限 45 高 11），R 68/W 86 刚过线不碰
    kim = A(6, lvl=4, R=4, W=5, B=3, P=4, stats={"R": 68, "W": 86, "B": 56, "P": 72})
    assert prepare.inflated(kim) and prepare.safe_stats(kim) == ["B"]
    assert prepare.spare_lob_upgrades([kim], 6) == [(6, "B", 4)]
    assert prepare.l5_finishers([kim], 6) == [(6, "B", 4)]
    assert prepare.spare_lob_upgrades([dict(kim, level=5)], 6) == []
    assert prepare.hire_buffer(13, 14) == 3 and prepare.hire_buffer(20, 18) == 0


def test_overtime_cap_fallback():
    """第 12 天交接写成“上限 None”：收工那一刻能源掉到配额以下，overtime 字段为空。改为用见过的值，否则用计划。"""
    assert workday.overtime_cap(None, schedule.day(12).overtime_cap) == 5
    assert workday.overtime_cap(6, 5) == 6



def test_purple_noon_not_landed():
    """紫色正午落地前不派人（落地对整条走廊红 100），落地后照常成组去打。"""
    ags = [A(i, lvl=3, sef="YESOD", passage="p1") for i in (1, 2, 3)]
    armor = {1: 3, 2: 3, 3: 3}
    h = {"id": 9, "kind": "ordeal", "ordealType": "OutterGodNoon", "landed": False, "passage": "p1"}
    assert workday.not_yet_landed(h) and workday.fighters_for(h, ags, armor, set(), {"p1": "YESOD"}) == []
    h["landed"] = True
    assert sorted(workday.fighters_for(h, ags, armor, set(), {"p1": "YESOD"})) == [1, 2, 3]
    assert not workday.not_yet_landed({"ordealType": "MachineNoon"})



def test_transient_overtime_blockers():
    """第 13 天：黎明单位还活着（ordeal units alive）就直接收工，正午没出现。暂时性原因先等，终局原因才收工。"""
    assert workday.transient_blockers(["ordeal units alive"])
    assert workday.transient_blockers(["escaped: 棘刺公交", "3/7 main agents below 50% HP/SP"])
    assert not workday.transient_blockers(["ordeal units alive", "meltdown level 6 reached today's cap 6"])
    assert not workday.transient_blockers([]) and not workday.transient_blockers(["mission 304 done: end the day"])



def test_freischutz_rules():
    """魔弹射手：正义 <3 完成工作必掉计数器 -> 日常和熔毁都只派 P≥3；普通/差必掉。"""
    assert not knowledge.agent_allowed(A(1, P=2, R=5, W=5, B=5), 100103) and knowledge.agent_allowed(A(1, P=3), 100103)
    s = {"meltdowns": [{"creature": 9, "handledBy": None}], "agents": [A(10, P=1, sef="NETZACH"), A(3, P=3, sef="MALKUT")],
         "creatures": [{"id": 9, "metaId": 100103, "sefira": "NETZACH"}]}

    class FC:
        def call(self, cmd, **a):
            return {"10": {"9": {"W": 0.5}}, "3": {"9": {"W": 0.5}}}
    assert handle_meltdowns(FC(), s)[0][1]["agent"] == 3
    x = {"id": 9, "metaId": 100103, "risk": "HE", "qliphoth": 2, "qliphothMax": 3}
    ev = workday.wv.evaluate(A(3, P=3), x, "W", 0.61)
    assert ev["drop"] > 0.25 and workday.wv.acceptable(ev, A(3, P=3), x)   # 计数器 2 时 61% 的洞察不做



def test_noon_squads_and_retreat():
    """第 14 天猩红正午：马库特只凑到 3 人。非绿色正午允许跨部门补人；HP <35% 的参战者撤退。"""
    ags = [A(1, lvl=3, sef="MALKUT"), A(2, lvl=3, sef="MALKUT"), A(3, lvl=4, sef="YESOD"), A(4, lvl=3, sef="YESOD")]
    armor = {i: 3 for i in (1, 2, 3, 4)}
    circus = {"id": 9, "kind": "ordeal", "ordealType": "CircusNoon", "passage": "m"}
    got = workday.fighters_for(circus, ags, armor, set(), {"m": "MALKUT"})
    assert got[:2] == [1, 2] and sorted(got) == [1, 2, 3, 4], got          # 同部门先
    machine = dict(circus, ordealType="MachineNoon")
    assert workday.fighters_for(machine, ags, armor, set(), {"m": "MALKUT"}) == []   # 绿色正午只用本部门，凑不够 3 人不打
    busy = {1: 9, 2: 9}
    low = [A(1, lvl=3, hp=30, sef="MALKUT"), A(2, lvl=3, hp=80, sef="MALKUT")]
    assert workday.retreaters(low, busy, [circus]) == [1]
    assert workday.retreaters(low, busy, [{"id": 9, "kind": "ordeal", "ordealType": "MachineDawn"}]) == []



def test_no_equip_magic_bullet():
    """魔弹（200103）穿透打同事：配装不选它，不再买它，抽取不把它算作新武器。"""
    assert knowledge.ego_banned(100103, "weapon") and not knowledge.ego_banned(100103, "armor")
    inv = [{"instanceId": 1, "id": 200103, "type": "WEAPON", "grade": "4", "owner": 5, "requires": {"B": 3}},
           {"instanceId": 2, "id": 200009, "type": "WEAPON", "grade": "3", "owner": None}]
    assert prepare.plan_equip([A(5, lvl=4, B=3)], inv, "WEAPON") == [(5, 2)]
    assert all("weapon4" not in w for w in story.ego_gain(100103, {})[1])



def test_too_many_deaths():
    assert workday.too_many_deaths(4, 15, True) and workday.too_many_deaths(5, 15, True)   # 第 14、15 天
    assert not workday.too_many_deaths(2, 15, True) and not workday.too_many_deaths(4, 15, False)
    assert workday.too_many_deaths(5, 15, False) and not workday.too_many_deaths(3, 0, True)



def test_ego_rules_audit():
    """EGO_RULES（源码排查结果）：魔弹不配；红舞鞋武器 B<3 不配；大灰狼/小红帽武器持有者参战门槛和撤退线更高。"""
    R = knowledge.EGO_RULES
    assert set(R) == {200103, 200032, 200033, 200003, 200022, 200039}
    assert all(r.get("why") or r.get("note") for r in R.values())
    assert knowledge.NO_EQUIP == {200103: R[200103]["why"]}
    assert not knowledge.ego_ok(A(1, B=2), 200003) and knowledge.ego_ok(A(1, B=3), 200003)
    assert knowledge.ego_ok(A(1), 200022) and knowledge.ego_ok(A(1), 999999)
    inv = [{"instanceId": 1, "id": 200003, "type": "WEAPON", "grade": "3", "owner": None},
           {"instanceId": 2, "id": 200009, "type": "WEAPON", "grade": "2", "owner": None}]
    assert prepare.plan_equip([A(5, lvl=3, B=2)], inv, "WEAPON") == [(5, 2)]
    assert prepare.plan_equip([A(5, lvl=3, B=3)], inv, "WEAPON") == [(5, 1)]
    dawn = {"id": 9, "kind": "ordeal", "ordealType": "MachineDawn", "passage": "m"}
    ags = [A(1, lvl=3, hp=58), A(2, lvl=3, hp=58)]
    w = {1: 200033}
    assert workday.retreaters(ags, {1: 9, 2: 9}, [dawn], w) == []                  # 58% 还在 55% 线上
    ags[0]["hp"] = 52
    assert workday.retreaters(ags, {1: 9, 2: 9}, [dawn], w) == [1]
    assert workday.fighters_for(dawn, [A(1, lvl=3, hp=60)], {}, set(), {"m": "MALKUT"}, w) == []   # 要 ≥65%
    assert workday.fighters_for(dawn, [A(1, lvl=3, hp=70)], {}, set(), {"m": "MALKUT"}, w) == [1]



def test_overtime_hold_released_when_energy_drops():
    """第 16 天：加班暂缓（停派）期间能源掉回配额以下，暂缓没解除，工作日空转 900 秒。能源不够时必须恢复派工。"""
    class C:
        def call(self, *a, **k):
            return {}

    class X:
        c, ov, notes, day = C(), {}, [], 16
        def say(self, *a): pass
        def log(self, *a): pass
        def note(self, *a): pass
    w = workday.Workday(X())
    w.n0, w.ot_hold = 10, True
    assert w.stop({"playTime": 300, "energy": 255, "energyNeed": 260, "agents": [A(i) for i in range(10)]}) is False
    assert w.ot_hold is False



def test_low_levels_leave_fights_when_noon_arrives():
    """第 17 天：L1–2 还在打黎明，绿色正午到了那条走廊。正午在场时 L1–2 一律撤出战斗。"""
    dawn = {"id": 5, "kind": "ordeal", "ordealType": "OutterGodDawn"}
    noon = {"id": 6, "kind": "ordeal", "ordealType": "MachineNoon"}
    ags = [A(1, lvl=1), A(2, lvl=3)]
    assert workday.retreaters(ags, {1: 5, 2: 5}, [dawn]) == []
    assert workday.retreaters(ags, {1: 5, 2: 5}, [dawn, noon]) == [1]


def test_king_of_greed_rules():
    """贪婪之王 O-01-64（MagicalGirl_2.cs）：日常不做、不镇压；熔毁选出逃概率最低的组合（超时 = 必定出逃）。"""
    r = knowledge.rule(100039)
    assert r["no_work"] and r["no_suppress"] and r["counter"] == {"BAD": 0.7, "NORM": 0.5} and r["meltdown_min_escape"]
    assert knowledge.export()["suppress"]["100039"]["never"]
    cr = {"id": 15, "metaId": 100039, "risk": "WAW", "sefira": "HOD", "qliphoth": 1, "qliphothMax": 1, "workable": True}
    a1, a2 = A(1, lvl=4, R=4, B=3, sef="HOD", combat=CB), A(2, lvl=5, R=5, B=5, sef="MALKUT", combat=CB)
    assert not workday.pick_work([a1], [cr], {"1": {"15": {"R": 0.9}}}, need_pe=set(), over={}, taken=set(),
                                 worked_level={}, meltdown_level=1, locked={})
    import lobotomy_ctl.realtime as rt
    M = {"1": {"15": {"R": 0.55, "W": 0.0, "B": 0.55, "P": 0.4}}, "2": {"15": {"R": 0.8, "W": 0.0, "B": 0.7, "P": 0.4}}}
    pk = rt.min_escape_pick(cr, [a1, a2], M)
    assert pk["agent"] == 2 and pk["work"] == "R", pk                     # 成功率最高 -> P(优) 最大 -> 出逃最低
    assert 0 < pk["escape"] < 0.5 and pk["good"] > 0.4, pk
    pk1 = rt.min_escape_pick(cr, [a1], M)
    assert pk1["escape"] > pk["escape"] and pk1["escape"] < 0.7              # 最差的组合也比超时（必定出逃）好
    s = {"meltdowns": [{"creature": 15, "handledBy": None}], "agents": [a1, a2], "creatures": [cr]}

    class FC:
        def call(self, cmd, **a):
            return M
    assert handle_meltdowns(FC(), s) == [("agent.work", {"agent": 2, "creature": 15, "work": "R"})]
    rt.LAST_PICKS.clear()
    # 没观察过的工作显示 null（第 18 天第 1 次：熔毁没人处理，超时出逃，霍斯被吞）：按 codex 成功率 + 自律下限/500 估
    assert abs(rt.est_prob(a2, 100039, "R") - (0.55 + 85 / 500)) < 1e-9 and abs(rt.est_prob(a1, 100039, "W") - 0.09) < 1e-9
    assert abs(rt.est_prob(dict(a2, stats={"B": 120}), 100039, "R") - (0.55 + 120 / 500)) < 1e-9     # 有自律数值就用它
    Mn = {"1": {"15": {"R": None, "W": None, "B": None, "P": None}}, "2": {"15": {"R": None, "W": None, "B": None, "P": None}}}
    pk = rt.min_escape_pick(cr, [a1, a2], Mn)
    assert pk["agent"] == 2 and pk["work"] in "RB" and pk["escape"] < 0.3, pk
    assert knowledge.rule(100039)["end_day_if_out"]
    assert knowledge.rule(100017)["meltdown_min_escape"]        # 无名怪婴哭了会让同部门的贪婪之王出逃
    # 猩红黎明的小丑在贪婪之王所在部门：最先派人（CircusDawn.TrickSuccess 让计数器 −1）
    hs = [{"id": 1, "kind": "ordeal", "ordealType": "CircusDawn", "passage": "pm"},
          {"id": 2, "kind": "ordeal", "ordealType": "CircusDawn", "passage": "ph"}]
    order = workday.fight_order(hs, [cr], {"pm": "MALKUT", "ph": "HOD"})
    assert [h["id"] for h in order] == [2, 1]
    assert [h["id"] for h in workday.fight_order(hs, [dict(cr, escaped=True)], {"pm": "MALKUT", "ph": "HOD"})] == [1, 2]


def test_bird_feeders():
    """惩戒鸟在外面就派 1–2 名空闲 L1–2 去它的走廊（第 20 天只在"唯一阻断"时喂，实际只喂了 7 秒）；
    正午以上考验、WAW 以上出逃在场、它的走廊里有别的敌人时不派；红抗差的人优先。"""
    bird = {"id": 97, "kind": "creature", "metaId": 100020, "risk": "TETH", "passage": "p9", "sefira": "MALKUT"}
    ags = [A(1, lvl=1), A(2, lvl=2, passage="p9"), A(3, lvl=3), A(4, lvl=1, state="WORKING"), A(5, lvl=2, hp=30)]
    assert workday.bird_feeders([bird], ags, set()) == ("p9", [2, 1])
    other = {"id": 96, "kind": "creature", "metaId": 100016, "risk": "HE", "passage": "p8"}
    assert workday.bird_feeders([bird, other], ags, set()) == ("p9", [2, 1])          # 别的 HE 出逃不影响
    assert workday.bird_feeders([bird, dict(other, passage="p9")], ags, set()) == (None, [])   # 同走廊有别的敌人
    king = {"id": 95, "kind": "creature", "metaId": 100039, "risk": "WAW", "passage": "p7"}
    assert workday.bird_feeders([bird, king], ags, set()) == (None, [])
    noon = {"id": 95, "kind": "ordeal", "ordealType": "MachineNoon", "passage": "p1"}
    assert workday.bird_feeders([bird, noon], ags, set()) == (None, [])
    assert workday.bird_feeders([other], ags, set()) == (None, [])
    assert workday.bird_feeders([bird], ags, {1, 2}) == ("p9", [])
    # 红抗差（defense.R 大）的人优先
    rr = [A(1, lvl=1, combat={"defense": {"R": 0.5}}), A(2, lvl=1, combat={"defense": {"R": 1.5}}), A(3, lvl=1)]
    assert workday.bird_feeders([bird], rr, set()) == ("p9", [2, 3])
    # 已派出去、正在走路的人继续用，不再另挑新人（第 20 天派出去 3 个）
    walking = [A(1, lvl=1, state="MOVE"), A(2, lvl=2, state="MOVE"), A(3, lvl=1)]
    assert workday.bird_feeders([bird], walking, set(), current={1, 2}) == ("p9", [1, 2])
    assert workday.bird_feeders([bird], walking, set(), current={1}) == ("p9", [1, 3])
    # 回收容室途中（@creature）不算在外面
    assert workday.bird_feeders([dict(bird, passage="x@creature")], ags, set()) == (None, [])


def test_dawn_assign():
    """紫色黎明：60–70 秒不打掉就把所在部门的计数器全部清零（OutterGodDawn.OnBoomEnd）。
    按代价排序（有贪婪之王的部门最先、多配 1 人），每只先配 3 人，同部门优先，已经在打的人算进去。"""
    sef = {"pm": "MALKUT", "ph": "HOD", "pn": "NETZACH"}
    d_m = {"id": 1, "kind": "ordeal", "ordealType": "OutterGodDawn", "passage": "pm", "sefira": "MALKUT", "hp": 190}
    d_h = {"id": 2, "kind": "ordeal", "ordealType": "OutterGodDawn", "passage": "ph", "sefira": "HOD", "hp": 190}
    d_n = {"id": 3, "kind": "ordeal", "ordealType": "OutterGodDawn", "passage": "pn", "sefira": "NETZACH", "hp": 190}
    crs = [{"id": 15, "metaId": 100039, "sefira": "HOD", "qliphoth": 1}, {"id": 14, "metaId": 100016, "sefira": "HOD", "qliphoth": 2},
           {"id": 10, "metaId": 100043, "sefira": "NETZACH", "qliphoth": 2}, {"id": 1, "metaId": 100009, "sefira": "MALKUT", "qliphoth": 0}]
    assert workday.dawn_danger(d_h, crs, sef) == 102 and workday.dawn_danger(d_n, crs, sef) == 1 and workday.dawn_danger(d_m, crs, sef) == 0
    ags = [A(i, sef="MALKUT", passage="pm") for i in range(1, 5)] + [A(i, sef="NETZACH", passage="pn") for i in range(5, 8)] \
        + [A(8, sef="HOD", passage="ph")]
    got = workday.dawn_assign([d_m, d_h, d_n], ags, set(), sef, crs, {})
    assert got[2] == [8, 1, 2, 3], got                         # 霍德：本部门 1 人 + 跨部门补到 4
    assert sorted(got[3]) == [5, 6, 7], got                    # 聂扎克：本部门 3 人
    assert got[1] == [4], got                                  # 马库特（自爆也没有能出逃的）：剩下的人
    # 已经有 3 人在打的不再加人
    got2 = workday.dawn_assign([d_n], ags, set(), sef, crs, {11: 3, 12: 3, 13: 3})
    assert got2 == {}, got2


def test_hod10_provoke():
    """霍德 10：亡蝶葬仪 P≤2 的人做一次必掉 1（Butterfly.OnReleaseWork），R≥4 再掉 1；逼出逃挑掉计数器期望最高的。"""
    from lobotomy_ctl.play import hod10, workvalue as wv
    bf = {"id": 10, "metaId": 100043, "risk": "HE", "qliphoth": 2, "qliphothMax": 2, "workable": True}
    r = knowledge.rule(100043)
    assert wv.agent_drops(r, A(1, P=2, R=4)) == 2 and wv.agent_drops(r, A(1, P=3, R=3)) == 0
    # 日常派工：P≤2 的人做亡蝶葬仪必掉计数器，计数器 2 时也超过门槛（原来这条规则缺失，它几乎每天出逃）
    ev = wv.evaluate(A(1, P=1, R=2, W=3), bf, "W", 0.9, r)
    assert ev["drop"] == 1.0 and wv.acceptable(ev, A(1, P=1, W=3), bf)
    ags = [A(1, lvl=2, P=1, R=2), A(2, lvl=2, P=1, R=4), A(3, lvl=4, P=4, R=4), A(4, lvl=2, P=1, R=4, state="WORKING")]
    probs = {str(i): {"10": {"R": 0.6, "W": 0.6, "B": 0.6, "P": 0.5}} for i in range(1, 5)}
    aid, w, p, ev = hod10.provoke_pick(ags, bf, probs)
    assert aid == 2 and ev["drops"] >= 2, (aid, ev)
    assert hod10.provoke_pick(ags, bf, probs, exclude={2})[0] == 1
    # 击杀队：L3+、护甲 HE 以上，等级高的先，4 人
    team_ags = [A(i, lvl=lv, maxHp=hp) for i, lv, hp in ((1, 5, 100), (2, 4, 90), (3, 4, 80), (4, 3, 70), (5, 3, 60), (6, 2, 99))]
    armor = {i: 3 for i in range(1, 7)}
    armor[1] = 4
    assert hod10.kill_team(team_ags, armor) == [1, 2, 3, 4]
    assert hod10.kill_team(team_ags, armor, fixed=["5", 6]) == [5, 6]
    assert hod10.team_ready(team_ags, [1, 2, 3, 4]) and not hod10.team_ready([A(1, hp=10), A(2, hp=10), A(3)], [1, 2, 3])
    # 目标顺序：宇宙碎片 -> 亡蝶葬仪 -> 鲁道夫；已算过的跳过；惩戒鸟、棘刺公交、贪婪之王不在表里
    crs = [{"id": 14, "metaId": 100016}, {"id": 10, "metaId": 100043}, {"id": 18, "metaId": 100036}, {"id": 2, "metaId": 100020},
           {"id": 7, "metaId": 100057}, {"id": 15, "metaId": 100039}]
    assert [x["id"] for x in hod10.targets(crs, set())] == [18, 10, 14]
    assert [x["id"] for x in hod10.targets(crs, {18})] == [10, 14]
    # 放下一只前要清掉的：考验单位、能打的出逃者；惩戒鸟、贪婪之王（no_suppress）不挡
    hs = [{"kind": "creature", "metaId": 100020, "passage": "p"}, {"kind": "creature", "metaId": 100039, "passage": "p"}]
    assert hod10.blocking_hostiles(hs) == []
    assert len(hod10.blocking_hostiles(hs + [{"kind": "ordeal", "hp": 5}, {"kind": "creature", "metaId": 100043, "passage": "p"}])) == 2
    # 任务状态
    ms = [{"id": 10, "state": "inProgress", "success": {"current": 2, "goal": 4}}]
    assert hod10.active(ms, (10, 304)) and not hod10.active(ms, (304,)) and hod10.progress(ms) == (2, 4, False)
    assert not hod10.active([{"id": 10, "state": "cleared"}], (10,))
    # 补做日：目标种类不够（第 22 天 3 种、计数 0）不启用；任务日照常启用；计数已有 1 时 3 种就够
    three = [{"metaId": m} for m in (100036, 100043, 100016)]
    m0 = [{"id": 10, "state": "inProgress", "success": {"current": 0, "goal": 4}}]
    assert not hod10.active(m0, (10,), three) and hod10.active(m0, (10,), three, mission_day=True)
    assert hod10.active([{"id": 10, "state": "inProgress", "success": {"current": 1, "goal": 4}}], (10,), three)
    # fighters_for 的 only：只用击杀队
    esc = {"id": 50, "kind": "creature", "metaId": 100043, "risk": "HE", "passage": "pm"}
    ags5 = [A(i, lvl=3) for i in range(1, 6)]
    arm = {i: 3 for i in range(1, 6)}
    assert sorted(workday.fighters_for(esc, ags5, arm, set(), {"pm": "MALKUT"}, only=[2, 3, 4, 5])) == [2, 3, 4, 5]


def test_noon_team_cross_dept():
    """plan.md 9.7：绿色正午只用本部门，但正午队可以跨部门出击。"""
    sef = {"pm": "MALKUT", "py": "YESOD", "pn": "NETZACH"}
    ags = [A(1, lvl=5, sef="MALKUT"), A(2, lvl=4, sef="MALKUT"), A(3, lvl=4, sef="YESOD"), A(4, lvl=3, sef="YESOD"),
           A(5, lvl=3, sef="NETZACH"), A(6, lvl=2, sef="NETZACH")]
    armor = {1: 4, 2: 3, 3: 3, 4: 3, 5: 3, 6: 3}
    machine = {"id": 9, "kind": "ordeal", "ordealType": "MachineNoon", "passage": "pn"}
    assert workday.fighters_for(machine, ags, armor, set(), sef) == []                      # 本部门只有 1 名 L3+
    team = workday.noon_team(ags, armor)
    assert team == {1, 2, 3, 4, 5}
    got = workday.fighters_for(machine, ags, armor, set(), sef, team=team)
    assert got[0] == 5 and set(got) == {1, 2, 3, 4, 5}, got                                # 本部门的先，L1–2 不去
    assert workday.fighters_for(machine, ags, armor, set(), sef, team={1}) == []             # 队员 + 本部门不到 3 人
    assert workday.noon_team(ags, armor, [3, "4"]) == {3, 4}


def test_l5_candidates_and_key_deaths():
    """plan.md 9.2 / 9.8：304 前候选只做缺口工作、不碰 WAW、HE <70% 不做；候选或 L4+ 死亡就重开。"""
    kim = A(6, lvl=4, R=3, W=4, B=3, P=4, name="Kim Nari", combat=CB, hp=150, maxHp=150, sp=150, maxSp=150)
    hos = A(2, lvl=5, R=5, W=5, B=5, P=4, name="霍斯")
    cand = workday.l5_candidates([kim, hos, A(9, name="杰克")], True)
    assert cand == {6: "RW"}                     # 霍斯已到 L5，不限
    assert workday.l5_candidates([kim], False) == {}
    he = {"id": 7, "metaId": 1, "risk": "HE", "workable": True, "qliphothMax": 0, "sefira": "YESOD"}
    waw = {"id": 8, "metaId": 2, "risk": "WAW", "workable": True, "qliphothMax": 0, "sefira": "YESOD"}
    kw = dict(need_pe=set(), over={}, taken=set(), worked_level={}, meltdown_level=1, locked={})
    M = {"6": {"7": {"R": 0.75, "B": 0.95, "W": 0.65}, "8": {"R": 0.99}}}
    jobs = workday.pick_work([kim], [he, waw], M, cand=cand, **kw)
    assert jobs and jobs[0][1] == 7 and jobs[0][2] == "R", jobs   # B 不在缺口里，W 只有 65%，WAW 不做
    assert workday.pick_work([kim], [he, waw], M, **kw)[0][1] == 8  # 不限时会去做 WAW
    dead = [dict(kim, dead=True), A(11, lvl=3, name="x", dead=True)]
    assert [a["id"] for a in workday.key_deaths(dead, True)] == [6]
    assert [a["id"] for a in workday.key_deaths([A(12, lvl=4, name="y")], True)] == [12]
    assert workday.key_deaths(dead, False) == []
    assert workday.too_many_deaths(1, 15, True, key_lost=1) and not workday.too_many_deaths(1, 15, True)


def test_expand_stuck_returns():
    """第 21 天：计划只写格布拉，游戏只开放提法列特，插件拒绝 expand.skip -> 返回 STUCK（原先死循环）。"""
    class FX:
        notes = []

        def log(self, m): pass
        def say(self, m): pass
        def note(self, m): self.notes.append(m)
        def try_call(self, cmd, **kw): return None
    st = {"day": 21, "story": {"options": [{"sefira": "TIPERERTH1", "openable": True}, {"sefira": "GEBURAH", "openable": False}],
                               "planExpand": None}}
    fx = FX()
    assert story.expand(fx, st) == "STUCK" and fx.notes


def test_stop_before_extract_uses_given_picks_first():
    """--pick 1 --stop-before-extract：第一次抽取用给定的 pick，第二次才停下（第 22 天两次抽取）。"""
    class FX:
        def __init__(self):
            self.ph = ["story.extract", "story.extract"]
            self.picked = []
        def phase(self): return self.ph[0] if self.ph else "prepare"
        def call(self, cmd, **kw): return {"story": {"candidates": []}}
        def log(self, m): pass
        def say(self, m): pass
        def note(self, m): pass
    fx = FX()
    saved_e, saved_p = story.extract, story._preview
    def fake_extract(ctx, st, pick, fr):
        ctx.picked.append(pick)
        ctx.ph.pop(0)
        return "x"
    story.extract, story._preview = fake_extract, (lambda ctx, st: None)
    try:
        info = story.run_story(fx, [1], stop_before_extract=True, timeout=5)
    finally:
        story.extract, story._preview = saved_e, saved_p
    assert fx.picked == [1] and info["phase"] == "story.extract", (fx.picked, info)


def test_armor_farm():
    """WAW 护甲来源（schedule.ARMOR_FARM，第 22 天）：黑天鹅观察 0 -> 工作成功率按 est_prob 估；加分；观察只买到 3；抽取加分。"""
    from lobotomy_ctl.play import workvalue as wv
    need = wv.ego_need({100045, 100039, 100009}, {})
    assert need[100045] == schedule.ARMOR_FARM["bonus"] and 100039 not in need, need   # 贪婪之王 no_work 不攒
    assert wv.ego_need({100045}, {300045: 2}).get(100045, 0) < schedule.ARMOR_FARM["bonus"]   # 护甲买满后只剩武器加分
    assert wv.pe_bonus(100045, need) == 4.0 and wv.pe_bonus(1, {1}) == 1.5
    swan = {"id": 11, "metaId": 100045, "risk": "WAW", "workable": True, "qliphothMax": 5, "qliphoth": 5, "sefira": "NETZACH"}
    hoss = A(2, lvl=5, R=5, W=5, B=5, P=5, hp=116, maxHp=116, sp=135, maxSp=135,
             combat={"defense": {"R": 0.6, "W": 0.6, "B": 1.3, "P": 2}, "defenseLevel": 4})
    M = {"2": {"11": {"R": None, "W": None, "B": None, "P": None}}}
    kw = dict(need_pe=need, over={}, taken=set(), worked_level={}, meltdown_level=1, locked={})
    jobs = workday.pick_work([hoss], [swan], M, **kw)
    assert jobs and jobs[0][1] == 11 and jobs[0][2] in "RWP" and 0.5 < jobs[0][3] < 0.95, jobs
    # 不在矩阵里（没算成功率）的组合仍不派
    assert not workday.pick_work([hoss], [swan], {}, **kw)
    # 观察：只买到护甲要的等级 3，先工作区域
    regs = [{"region": "care_0", "observed": True}]
    assert prepare.observe_regions({"metaId": 100045, "observeLevel": 0}, regs, {})[:4] == ["work_r", "work_w", "work_b", "work_p"]
    assert prepare.observe_regions({"metaId": 100045, "observeLevel": 3}, regs, {}) == []
    assert prepare.observe_regions({"metaId": 100045, "observeLevel": 3}, regs, {300045: 2}) is None
    assert prepare.observe_regions({"metaId": 100045, "observeLevel": 3}, regs, {}, full=True) is None
    assert prepare.observe_regions({"metaId": 100039, "observeLevel": 0}, regs, {}) is None
    # no_work 但观察已够（白雪公主的苹果 观察 4）：不再买观察，PE 留给护甲
    assert prepare.observe_regions({"metaId": 100023, "observeLevel": 4}, regs, {}) == []
    # 抽取：观察够就能买 WAW 护甲的候选加分（白雪公主的苹果 观察 3 够、黑天鹅观察 0 不够）
    assert story.armor_now(100023, 4, {}) and not story.armor_now(100045, 0, {}) and not story.armor_now(100023, 4, {300023: 2})


def test_new_hod10_escapers():
    """第 23 天白名单的出逃者：规则和 HOD10 目标（核实脚本：StraitJacket/Baku/Ppodae）。"""
    from lobotomy_ctl.play import workvalue as wv
    for m in (100018, 100060, 100106):
        assert m in knowledge.HOD10 and knowledge.rule(m).get("counter"), m
    a = A(1, lvl=3, R=3, W=3, B=3, P=3, hp=80, maxHp=80, sp=80, maxSp=80, combat={"defense": {"R": 0.8, "W": 0.8, "B": 0.8, "P": 2}, "defenseLevel": 3})
    pp = {"id": 9, "metaId": 100106, "risk": "TETH"}
    # D-02-107：非本能工作进门就有 0.5；本能工作只算结果差
    assert wv.evaluate(a, pp, "W", 0.9)["drops"] >= 0.5 > wv.evaluate(a, pp, "R", 0.9)["drops"]
    assert not knowledge.agent_allowed(A(1, B=1), 100060)


def test_hod10_snow_white():
    """第 24 天：白雪公主的苹果当霍德 10 第 4 种（SnowWhite.cs：免疫黑、抗红，藤蔓上每 4 秒黑 20–25）。
    平时 no_suppress / end_day_if_out 不变；霍德 10 当天只由按武器挑的击杀队打，最先放。"""
    from lobotomy_ctl.play import hod10
    r = knowledge.rule(100023)
    assert r.get("no_suppress") and r.get("end_day_if_out") and knowledge.HOD10_ALL[100023]["by_weapon"]
    # 第 24 天实测打不动：停用；插件重新按 no_suppress 拦（export 只给启用的 HOD10 目标放开）
    assert 100023 not in knowledge.HOD10 and knowledge.export()["suppress"]["100023"]["never"]
    saved = dict(knowledge.HOD10)
    knowledge.HOD10[100023] = knowledge.HOD10_ALL[100023]      # 下面按"启用"检查打法代码
    def C(dmg, rng, lvl):
        return {"weaponDmg": dmg, "weaponRange": rng, "attackLevel": lvl}
    yu, howl, xmas, bl, red = C(["W 10-20"], 20, 4), C(["W 7-14"], 20, 3), C(["W 11-13"], 3, 3), C(["B 5-6"], 25, 3), C(["R 15-21"], 5, 3)
    assert hod10.weapon_eff({"combat": yu}, 100023) == 15.0
    assert abs(hod10.weapon_eff({"combat": howl}, 100023) - 8.4) < 1e-9
    assert abs(hod10.weapon_eff({"combat": xmas}, 100023) - 4.8) < 1e-9          # 近战打对折
    assert hod10.weapon_eff({"combat": bl}, 100023) == 0                           # 免疫黑
    ags = [A(1, lvl=5, combat=bl), A(2, lvl=3, combat=howl), A(3, lvl=3, combat=yu), A(4, lvl=4, combat=red),
           A(5, lvl=3, combat=xmas), A(6, lvl=3, combat=howl)]
    armor = {i: 3 for i in range(1, 7)}
    assert hod10.kill_team(ags, armor, meta=100023) == [3, 2, 6, 5]               # 黑伤的 L5 不去
    assert hod10.kill_team(ags, armor)[:2] == [1, 4]                               # 别的目标照旧按等级
    # 目标顺序：白雪公主的苹果最先
    crs = [{"id": 14, "metaId": 100016}, {"id": 22, "metaId": 100023}, {"id": 18, "metaId": 100036}]
    assert [x["id"] for x in hod10.targets(crs, set())] == [22, 18, 14]
    # 它在外面时挡住下一只；平时不打，霍德 10 当天击杀队打
    sw = {"id": 22, "kind": "creature", "metaId": 100023, "risk": "WAW", "passage": "pm"}
    assert hod10.blocking_hostiles([sw]) == [sw]
    ags3 = [A(i, lvl=3) for i in range(1, 5)]
    arm = {i: 3 for i in range(1, 5)}
    assert workday.fighters_for(sw, ags3, arm, set(), {"pm": "MALKUT"}) == []
    assert sorted(workday.fighters_for(sw, ags3, arm, set(), {"pm": "MALKUT"}, only=[1, 2, 3])) == [1, 2, 3]
    # 部署：击杀队（等级最高的 4 人）拿对它伤害最高的武器，可以从别人手上拿
    team = [A(1, lvl=5, W=5), A(2, lvl=5, W=4), A(3, lvl=4, W=3), A(4, lvl=4, W=3), A(5, lvl=3, W=4)]
    inv = [{"instanceId": 764, "id": 200029, "type": "WEAPON", "grade": "4", "owner": 1, "requires": {"W": 3}},
           {"instanceId": 802, "id": 200022, "type": "WEAPON", "grade": "3", "owner": 5, "requires": {"W": 2}},
           {"instanceId": 733, "id": 200016, "type": "WEAPON", "grade": "3", "owner": None, "requires": {}},
           {"instanceId": 816, "id": 200041, "type": "WEAPON", "grade": "3", "owner": 2, "requires": {}},
           {"instanceId": 799, "id": 200103, "type": "WEAPON", "grade": "4", "owner": None, "requires": {}}]
    lo = hod10.loadout(team, inv, {i: 3 for i in range(1, 6)}, [100043, 100023])
    assert lo == {1: 764, 2: 802, 3: 733}, lo
    assert hod10.loadout(team, inv, {i: 3 for i in range(1, 6)}, [100043, 100016]) == {}
    # 部署阶段判断今天做不做霍德 10（补做日要 4 种）
    p = {"todayPlan": {"makeup": [10, 304]}, "missions": [{"id": 10, "cleared": False}],
         "creatures": [{"metaId": m} for m in (100043, 100016, 100036, 100023)]}
    assert sorted(prepare.h10_today(p)) == [100016, 100023, 100036, 100043]
    assert prepare.h10_today({**p, "creatures": p["creatures"][:3]}) == []
    assert prepare.h10_today({**p, "missions": [{"id": 10, "cleared": True}]}) == []
    knowledge.HOD10.clear()
    knowledge.HOD10.update(saved)
    assert prepare.h10_today(p) == []                            # 停用后补做日只剩 3 种


def test_hod10_whitelist():
    """第 25 天放宽的霍德 10 白名单（plan.md 9.3 表）：每个代码在 knowledge.HOD10 里有打法、有掉计数器规则；
    稻草人由 W≥3 的人逼出逃（Scarecrow.OnReleaseWork prudenceLevel≥3 必掉，日常 max_level W2 不拦逼出逃）；抽取时加分。"""
    from lobotomy_ctl.play import hod10, workvalue as wv
    by_code = {x["code"]: x["id"] for x in knowledge.codex().values()}
    for code in schedule.HOD10_ESCAPERS["codes"]:
        m = by_code[code]
        assert m in knowledge.HOD10, code
        r = knowledge.rule(m)
        assert r.get("counter") or r.get("agent_drop"), code
        assert knowledge.codex()[m]["escapable"] and knowledge.codex()[m]["risk"] in ("TETH", "HE"), code
        assert (not r.get("no_suppress") or m == 100060) and not knowledge.export()["suppress"].get(str(m), {}).get("never"), code
    assert {"T-05-41", "F-01-87"} <= set(schedule.HOD10_ESCAPERS["codes"])
    # 稻草人：日常不派 W≥3；逼出逃时 W≥3 的人一次必出逃
    sc = {"id": 50, "metaId": 100050, "risk": "HE", "qliphoth": 1, "qliphothMax": 1, "workable": True}
    w3, w2 = A(1, lvl=3, R=3, W=3, B=3, P=3), A(2, lvl=2, R=2, W=2, B=2, P=2)
    assert not knowledge.agent_allowed(w3, 100050) and knowledge.agent_allowed(w3, 100050, ignore_max=True)
    assert wv.agent_drops(knowledge.rule(100050), w3) == 1 and wv.agent_drops(knowledge.rule(100050), w2) == 0
    probs = {"1": {"50": {"R": 0.6, "W": 0.6, "B": 0.6, "P": 0.6}}, "2": {"50": {"R": 0.6, "W": 0.6, "B": 0.6, "P": 0.6}}}
    aid, w, p, ev = hod10.provoke_pick([w3, w2], sc, probs)
    assert aid == 1 and ev["drop"] == 1.0, (aid, ev)
    # 小帮手：差 70%、普通 50%
    assert knowledge.rule(100011)["counter"] == {"BAD": 0.7, "NORM": 0.5}
    # 不进白名单的（焦化少女、陆生鮟鱇、红舞鞋、樵夫、幸灾乐祸、粉红小分队）不在 HOD10
    for m in (100001, 100054, 100003, 100051, 100049, 100064):
        assert m not in knowledge.HOD10_ALL, m
    # 抽取：白名单出逃者压过 ZAYIN 的图鉴空缺分
    team = {"n": 25, "l3": 17, "he_armor_l3": 14, "waw_armor_l4": 1, "maxStat": {"R": 5, "W": 5, "B": 5, "P": 5}}
    helper = {"index": 0, "metaId": 100011, "code": "T-05-41", "risk": "HE", "observeLevel": 0}
    zayin = {"index": 1, "metaId": 100009, "code": "O-03-03", "risk": "ZAYIN", "observeLevel": 0}
    sh, wh = story.score_candidate(helper, 27, team, {})
    sz, _ = story.score_candidate(zayin, 27, team, {})
    assert sh > sz and any("Hod 10" in x for x in wh), (sh, sz, wh)
    # 第 26 天记忆日（没有 extract_only，但补做里有 10）：波迪原来 11 分输给小红帽雇佣兵 66 分
    pp = {"index": 1, "metaId": 100106, "code": "D-02-107", "risk": "TETH", "observeLevel": 4}
    rh = {"index": 2, "metaId": 100032, "code": "F-01-57", "risk": "WAW", "observeLevel": 2}
    sp, _ = story.score_candidate(pp, 26, team, {})
    sr, wr = story.score_candidate(rh, 26, team, {})
    assert sp > sr and not any("Hod 10" in x for x in wr), (sp, sr, wr)
    assert not any("Hod 10" in x for x in story.score_candidate(pp, 36, team, {})[1])   # 计划里没有 10 的日子不加分


def test_purple_noon_near_king_of_greed_first():
    """第 26 天：霍德的紫色正午施法让贪婪之王（计数器 1）出逃。和 end_day_if_out 同部门的紫色正午先派人。"""
    crs = [{"metaId": 100039, "sefira": "HOD", "qliphoth": 1}]
    hs = [{"id": 1, "kind": "ordeal", "ordealType": "OutterGodNoon", "passage": "y"},
          {"id": 2, "kind": "ordeal", "ordealType": "OutterGodNoon", "passage": "h"}]
    assert [h["id"] for h in workday.fight_order(hs, crs, {"y": "YESOD", "h": "HOD"})] == [2, 1]


def test_no_cross_dept_fights_while_king_of_greed_out():
    """第 26 天：贪婪之王在外时，霍斯、狄瓦诺跨部门去打正午，路上被吞。它在外时只派本部门的人。"""
    ags = [A(i, lvl=4, sef="MALKUT", passage="m") for i in (1, 2, 3)] + [A(i, lvl=4, sef="YESOD", passage="y") for i in (4, 5, 6)]
    armor = {i: 3 for i in range(1, 7)}
    h = {"id": 9, "kind": "ordeal", "ordealType": "OutterGodNoon", "landed": True, "passage": "y"}
    sef = {"m": "MALKUT", "y": "YESOD"}
    assert len(workday.fighters_for(h, ags, armor, set(), sef)) == 5
    assert sorted(workday.fighters_for(h, ags, armor, set(), sef, same_dept=True)) == [4, 5, 6]
    kog = {"kind": "creature", "metaId": 100039, "passage": "hall"}
    assert workday.roamers([kog, {"kind": "creature", "metaId": 100039, "passage": "x@creature"}]) == [kog]


def test_red_hood_is_hod10_fourth_kind():
    """第 28 天：小红帽雇佣兵（RedHood.OnNotice：别的异想体每出逃一次计数器 −1，计数器 3）是霍德 10 的第 4 种。
    不逼它（self_escape），第 3 只普通目标出逃时它自己出来；击杀队是穿 WAW 护甲的 L5，按武器挑，和普通击杀队不重叠。"""
    from lobotomy_ctl.play import hod10
    r = knowledge.rule(100032)
    assert not r.get("hod10_blocker") and r.get("end_day_if_out") and 100032 in knowledge.HOD10_ALL
    # 第 28 天实测打不动（两名 L5 6 秒内被打死）：停用，补做日只剩 3 种，不自动打霍德 10
    assert 100032 not in knowledge.HOD10
    ms0 = [{"id": 10, "state": "inProgress", "success": {"current": 0, "goal": 4}}]
    assert not hod10.active(ms0, (10,), [{"metaId": m} for m in (100036, 100043, 100016, 100032)])
    saved = dict(knowledge.HOD10)
    knowledge.HOD10[100032] = knowledge.HOD10_ALL[100032]      # 下面按"启用"检查打法代码
    try:
        _red_hood_enabled(hod10)
    finally:
        knowledge.HOD10.clear()
        knowledge.HOD10.update(saved)


def _red_hood_enabled(hod10):
    cfg = knowledge.HOD10[100032]
    assert cfg["self_escape"] and cfg["team_armor"] == 4 and cfg["team_level"] == 5 and hod10.timeout(100032) > hod10.FIGHT_TIMEOUT
    ms = [{"id": 10, "state": "inProgress", "success": {"current": 0, "goal": 4}}]
    three = [{"id": i, "metaId": m} for i, m in ((18, 100036), (10, 100043), (14, 100016))]
    rh = {"id": 25, "metaId": 100032, "name": "小红帽雇佣兵", "qliphoth": 3, "workable": True}
    assert not hod10.active(ms, (10,), three) and hod10.active(ms, (10,), three + [rh])   # 3 种 + 它 = 4 种，补做日启用
    # 逼出逃的只有普通目标；它计数器只剩 1 时，下一只出逃会把它带出来
    assert [x["id"] for x in hod10.targets(three + [rh], set())] == [18, 10, 14]
    assert hod10.released_next(three + [rh], set()) == []
    assert hod10.released_next(three + [dict(rh, qliphoth=1)], set())[0]["id"] == 25
    assert hod10.released_next(three + [dict(rh, qliphoth=1)], {25}) == []                  # 今天已算过
    assert hod10.released_next(three + [dict(rh, qliphoth=0, escaped=True)], set()) == []   # 已经在外
    # 击杀队：WAW 护甲的 L5（最多 5 人），按对它的武器伤害排；普通击杀队从剩下的 L3+ HE 护甲里挑
    red = lambda lo, hi: {"weaponDmg": [f"R {lo}-{hi}"], "weaponRange": 2, "attackLevel": 4}
    ags = [A(1, lvl=5, combat=red(10, 20)), A(2, lvl=5, combat=red(5, 7)), A(3, lvl=5, combat={"weaponDmg": ["W 10-20"], "weaponRange": 20, "attackLevel": 4}),
           A(4, lvl=4, combat=red(15, 21)), A(5, lvl=5, combat=red(15, 21)), A(6, lvl=5, combat=red(1, 2)), A(7, lvl=5, combat=red(1, 2)),
           A(8, lvl=4, combat=red(1, 2)), A(9, lvl=3, combat=red(1, 2))]
    armor = {1: 4, 2: 4, 3: 4, 4: 4, 5: 3, 6: 4, 7: 3, 8: 3, 9: 2}
    assert hod10.kill_team(ags, armor, meta=100032) == [1, 3, 2, 6]          # 4 号 L4、5 号 HE 护甲不进
    special, normal = hod10.teams(ags, armor, {100036, 100043, 100016, 100032})
    assert special == {100032: [1, 3, 2, 6]} and normal == [5, 7, 4, 8]
    assert hod10.teams(ags, armor, {100032}, fixed=[9, 8]) == ({}, [9, 8])
    # 部署配武器：它的击杀队（不看现在拿的武器）拿对它伤害最高的武器（红 > 白，猩红创痕穿不了的不拿）
    inv = [{"instanceId": 50, "type": "WEAPON", "id": 299999, "grade": "3", "owner": 4, "requires": {}},       # 不存在的 id：伤害 0
           {"instanceId": 51, "type": "WEAPON", "id": 200029, "grade": "4", "owner": 3, "requires": {"W": 3}}]   # 余香 W10-20
    lo = hod10.loadout([dict(a, W=3) for a in ags], inv, armor, [100032])
    assert list(lo.values()) == [51] and next(iter(lo)) in (1, 2, 3, 6), lo
    # 部署阶段判断今天打霍德 10（补做日 3 种 + 它）
    p = {"todayPlan": {"day": 28, "makeup": [10, 304]}, "missions": [{"id": 10}],
         "creatures": [{"metaId": m} for m in (100036, 100043, 100016, 100032)]}
    assert sorted(prepare.h10_today(p)) == [100016, 100032, 100036, 100043]
    # 插件不拦镇压它（WAW 只要 L3+）
    assert "100032" not in knowledge.export()["suppress"]


def test_dreaming_current_and_refraction_rules():
    """第 27–28 天抽到的两只 WAW：梦中的洋流（Shark.cs：自律 1 的员工做完必掉计数器；出逃冲锋红 150）只给 B≥2 的人；
    次元衍射变体（结果差掉计数器）按 BAD 算掉计数器概率。"""
    assert not knowledge.agent_allowed(A(1, B=1), 100047) and knowledge.agent_allowed(A(1, B=2), 100047)
    assert 100047 not in knowledge.HOD10_ALL
    assert knowledge.rule(100055)["counter"] == {"BAD": 1.0}


def test_no_cross_dept_work_while_roamer_out():
    """遗留隐患：贪婪之王（瞬移到随机横向走廊冲锋）、白雪公主的苹果（藤蔓走廊打路过的人）在外、能源没满时，
    日常派工不能跨部门穿走廊：只派本部门的人去本部门，它所在的部门整个停派。"""
    kog = {"id": 95, "kind": "creature", "metaId": 100039, "risk": "WAW", "passage": "h1"}
    snow = {"id": 96, "kind": "creature", "metaId": 100023, "risk": "WAW", "passage": "t1"}
    sef = {"h1": "HOD", "t1": "TIPERERTH2"}
    assert workday.roam_sefiras([kog], sef) == {"HOD"} and workday.roam_sefiras([snow], sef) == {"TIPERERTH2"}
    assert workday.roam_sefiras([dict(kog, passage="x@creature")], sef) == set()   # 在收容室里不算
    ags = [A(1, lvl=3, R=3, W=3, B=3, P=3, sef="MALKUT"), A(2, lvl=3, R=3, W=3, B=3, P=3, sef="YESOD")]
    crs = [{"id": 1, "metaId": 100009, "risk": "ZAYIN", "sefira": "MALKUT", "workable": True, "qliphothMax": 0},
           {"id": 5, "metaId": 100013, "risk": "TETH", "sefira": "YESOD", "workable": True, "qliphothMax": 0}]
    M = {"1": {"1": {"R": 0.1}, "5": {"R": 0.9}}, "2": {"1": {"R": 0.9}, "5": {"R": 0.1}}}
    kw = dict(need_pe=set(), over={}, taken=set(), worked_level={}, meltdown_level=0, locked={})
    cross = workday.pick_work(ags, crs, M, **kw)
    assert sorted((a, c) for a, c, _, _ in cross) == [(1, 5), (2, 1)], cross      # 平时按成功率跨部门
    same = workday.pick_work(ags, crs, M, same_dept=True, **kw)
    assert sorted((a, c) for a, c, _, _ in same) == [(1, 1), (2, 5)], same
    blocked = workday.pick_work(ags, crs, M, same_dept=True, blocked_sefiras={"YESOD"}, **kw)
    assert [(a, c) for a, c, _, _ in blocked] == [(1, 1)], blocked


def test_purple_noon_prehide():
    """紫色正午落在部门 SEFIRA/DEPARTMENT 房间，落地前约 2 秒才出现：熔毁槽快满、正午可能来时提前撤出主房间。"""
    s = {"meltdownLevel": 4, "meltdownGauge": 8, "meltdownMax": 10, "coreSuppression": "NONE"}
    assert workday.noon_imminent(s, False)
    assert not workday.noon_imminent(s, True)                                   # 今天已出过正午
    assert not workday.noon_imminent({**s, "meltdownGauge": 5}, False)          # 槽还早
    assert not workday.noon_imminent({**s, "meltdownLevel": 2}, False)          # 下一次只可能是黎明
    assert not workday.noon_imminent({**s, "meltdownLevel": 6}, False)
    assert workday.noon_imminent({**s, "coreSuppression": "YESOD"}, False)     # 上层核心日照样出正午
    ptype = {"g1": "SEFIRA", "g2": "DEPARTMENT", "h1": "HORIZONTAL", "c1@creature": "ISOLATEROOM", "c2@creature": "ISOLATEROOM"}
    # 主房间还有人时槽留 1 格（第 9 周目第 23 天）；走光了才派满，只派刚好填满的份数
    inside, out_ = dict(s, agents=[A(1, passage="g1")]), dict(s, agents=[A(1, passage="h1"), A(2, passage="g1", state="WORKING")])
    assert workday.noon_room(inside, 1, ptype, False) == 0 and workday.noon_room(inside, 0, ptype, False) == 1
    assert workday.noon_room(out_, 1, ptype, False) == 1 and workday.noon_room(inside, 0, ptype, True) is None
    ags = [A(1, lvl=5), A(2, lvl=5), A(3, lvl=4), A(4, lvl=4), A(5, lvl=3)]
    jobs = [(1, 7, "W", .7), (2, 8, "W", .7), (3, 9, "W", .7)]
    crs = [{"id": 7, "metaId": 100009}, {"id": 8, "metaId": 100035}, {"id": 9, "metaId": 100009}]
    assert [j[0] for j in workday.train_newbies(jobs, ags, crs, {100035: 4.0})] == [2, 3]
    assert workday.train_newbies(jobs, ags[:4], crs, {}) == jobs
    fr = [A(1, lvl=5), A(2, lvl=4), A(3, lvl=5)]
    fr[0]["maxHp"], fr[1]["maxHp"], fr[2]["maxHp"] = 110, 110, 80
    noon_h = {"id": 9, "kind": "ordeal", "ordealType": "MachineNoon", "hp": 300, "risk": "HE"}
    assert workday.retreaters(fr, {1: 9, 2: 9}, [noon_h], {}) == [2]
    assert workday.frail(fr, [{"ordealType": "MachineNoon", "hp": 300}]) == {2, 3} and workday.frail(fr, [{"ordealType": "MachineDawn", "hp": 150}]) == set()
    tree = [{"id": 3, "metaId": 100044}, {"id": 4, "metaId": 100009}]
    assert workday.camera_lock(tree, [4]) == (3, {3}) and workday.camera_lock(tree, [3]) == (3, set()) and workday.camera_lock(tree, None) == (3, {3})
    assert workday.camera_lock(tree[1:], []) == (None, set()) and not knowledge.counter_missing(100044, 3)
    iso = {"MALKUT": ["c1@creature", "c2@creature"]}
    ags = [A(1, passage="g1"), A(2, passage="g2"), A(3, passage="h1"), A(4, passage="g1", state="WORKING"),
           A(5, passage="g1", dead=True), A(6, passage="g1")]
    out = workday.main_room_evac(ags, ptype, iso, taken={6})
    assert [a for a, _ in out] == [1, 2] and all(r.endswith("@creature") for _, r in out)
    assert all(r == "c1@creature" for _, r in workday.main_room_evac(ags, ptype, iso, set(), avoid={"c2@creature"}))


def test_overtime_hold_extends_while_progress():
    """第 24 天：考验单位 90 秒打掉了大半，剩 1 台 293 HP 就收工、丢了加班。还在掉血、预计 90 秒内清完就继续等（最多 300 秒）。"""
    assert workday.keep_holding([(0, 1800)], 10) == (True, None)
    assert not workday.keep_holding([(0, 500), (50, 0), (108, 0)], 108, True)[0]     # 出逃的站在自己收容室里不动（第 36 天）
    assert workday.keep_holding([(0, 500), (100, 5), (108, 0)], 108)[0]        # 刚打死，blockers 还没更新（第 9 周目第 21 天）
    assert workday.keep_holding([(0, 9000), (130, 5000), (200, 4000)], 200, True)[0] and not workday.keep_holding([(0, 9000), (130, 5000), (200, 5000)], 200, True)[0]
    hist = [(200, 1800), (260, 900), (290, 293)]
    keep, eta = workday.keep_holding(hist, 95)
    assert keep and eta < 30, eta
    assert not workday.keep_holding(hist, workday.OT_HOLD_MAX)[0]
    assert not workday.keep_holding([(200, 300), (260, 300), (290, 300)], 95)[0]      # 没掉血
    assert not workday.keep_holding([(200, 1000), (290, 900)], 95)[0]                  # 太慢：900 HP / 1.1 每秒
    hs = [{"kind": "ordeal", "hp": 100, "passage": "p"}, {"kind": "creature", "hp": 50, "passage": "x@creature"},
          {"kind": "creature", "hp": 70, "passage": "p"}, {"kind": "agent", "hp": 30}]
    assert workday.hostile_hp(hs) == 170


def test_melt_death_cap_and_skip():
    """第 28 天贪婪之王熔毁派了死亡 0.604 的塔季扬娜（L4，HP 低）。死亡上限 0.3；没人满足时按期望损失比较派人和不处理。"""
    import lobotomy_ctl.realtime as rt
    cr = {"id": 15, "metaId": 100039, "risk": "WAW", "sefira": "HOD", "qliphoth": 1, "qliphothMax": 1, "workable": True}
    CB = {"defense": {"R": 1.0, "W": 1.0, "B": 1.0, "P": 1.0}, "defenseLevel": 3}
    hurt4 = A(13, lvl=4, R=4, B=4, sef="HOD", hp=18, maxHp=100, combat=CB)        # 残血 L4
    ok3 = A(14, lvl=3, R=3, B=3, sef="HOD", hp=100, combat=CB)
    M = {"13": {"15": {"R": 0.63, "W": 0.0, "B": 0.63, "P": 0.4}}, "14": {"15": {"R": 0.5, "W": 0.0, "B": 0.5, "P": 0.4}}}
    pk = rt.min_escape_pick(cr, [hurt4, ok3], M)
    assert pk["agent"] == 14 and pk["death"] <= rt.MELT_DEATH_CAP, pk               # 残血的人死亡超上限，不派
    only = rt.min_escape_pick(cr, [hurt4], M)
    assert only["death"] > rt.MELT_DEATH_CAP and only.get("skip"), only              # 派 L4 的损失 > 不处理的损失
    assert only["loss"] >= only["skipLoss"] == rt.MELT_ESCAPE_LOSS and "skip loss" in only["why"]
    # 能源已满：出来就收工，不处理的损失更小，更不派
    assert rt.min_escape_pick(cr, [hurt4], M, quota_met=True)["skipLoss"] == rt.MELT_ESCAPE_LOSS_QUOTA
    # 低价值的人死亡略超上限、派的损失更小：派，并写明依据
    low = A(16, lvl=2, R=2, B=2, sef="HOD", hp=24, maxHp=60, combat=CB)
    pk2 = rt.min_escape_pick(cr, [low], {"16": {"15": {"R": 0.8, "B": 0.8, "P": 0.4, "W": 0.0}}})
    assert not pk2.get("skip") and pk2["death"] > rt.MELT_DEATH_CAP and pk2["loss"] < pk2["skipLoss"] and "send loss" in pk2["why"], pk2
    s = {"meltdowns": [{"creature": 15, "handledBy": None}], "agents": [hurt4], "creatures": [cr], "energy": 0, "energyNeed": 100}

    class FC:
        def call(self, cmd, **a):
            return M
    rt.LAST_PICKS.clear()
    assert handle_meltdowns(FC(), s) == [] and rt.LAST_PICKS[-1].get("skip")
    rt.LAST_PICKS.clear()


def test_armor_farm_dreaming_current():
    """第 29–30 天：梦中的洋流（沉醉 WAW 护甲，40 PE ×3、观察 3）是唯一没买满的 WAW 护甲来源。
    加分按成功率缩放、不扣轮换分，成功率高的 B≥2 员工反复做；同一熔毁等级内可以再做（显示成功率已含过载 −4%）。"""
    from lobotomy_ctl.play import workvalue as wv
    need = wv.ego_need({100047}, {})
    assert wv.armor_farm(100047, need) and need[100047] == schedule.ARMOR_FARM["bonus"]
    assert wv.pe_bonus(100047, need, 0.75, 20) == 30.0 > wv.pe_bonus(100047, need, 0.5, 20) and wv.pe_bonus(100047, need) == 4.0
    assert not wv.armor_farm(100047, wv.ego_need({100047}, {300047: 3}))           # 买满就不再加分
    shark = {"id": 30, "metaId": 100047, "risk": "WAW", "workable": True, "qliphothMax": 2, "qliphoth": 2, "sefira": "GEBURAH"}
    other = {"id": 31, "metaId": 100009, "risk": "ZAYIN", "workable": True, "qliphothMax": 0, "sefira": "GEBURAH"}
    CB = {"defense": {"R": 0.8, "W": 0.8, "B": 0.8, "P": 1.5}, "defenseLevel": 4}
    hi = A(1, lvl=5, R=5, W=5, B=5, P=5, sef="GEBURAH", hp=120, maxHp=120, sp=130, maxSp=130, combat=CB)
    lo = A(2, lvl=5, R=5, W=5, B=2, P=5, sef="GEBURAH", hp=120, maxHp=120, sp=130, maxSp=130, combat=CB)
    b1 = A(3, lvl=4, R=5, W=5, B=1, P=5, sef="GEBURAH", hp=120, maxHp=120, sp=130, maxSp=130, combat=CB)
    M = {"1": {"30": {"R": 0.75, "B": 0.72}, "31": {"R": 0.9}}, "2": {"30": {"R": 0.55, "B": 0.5}, "31": {"R": 0.9}},
         "3": {"30": {"R": 0.8}, "31": {"R": 0.9}}}
    kw = dict(need_pe=need, over={}, taken=set(), meltdown_level=2, locked={})
    jobs = workday.pick_work([hi, lo, b1], [shark, other], M, worked_level={30: 2}, work_count={1: 5}, **kw)
    got = {c: a for a, c, _, _ in jobs}
    assert got.get(30) == 1, jobs              # 本等级已做过、此人今天已做 5 次，仍由成功率最高的 B≥2 员工做
    assert all(a != 3 or c != 30 for a, c, _, _ in jobs)                             # B1 不做（必掉计数器）
    # 不是护甲来源的 WAW：同一等级内仍只做一次
    swan = dict(shark, id=32, metaId=100045)
    assert not workday.pick_work([hi], [swan], {"1": {"32": {"R": 0.8}}}, worked_level={32: 2}, work_count={},
                                 **dict(kw, need_pe=wv.ego_need({100045}, {300045: 2})))



def test_attempt_number_from_plugin_restarts():
    """第 28 天交接写成"尝试 1 次"（实为第 2 次：play 被停掉、手动重开后重跑）。尝试次数取插件的 restartsToday + 1。"""
    from lobotomy_ctl.play import __main__ as pm
    assert pm.attempt_no(0) == 1 and pm.attempt_no(1) == 2 and pm.attempt_no(None) == 1

    class C:
        def call(self, cmd, **a):
            assert cmd == "plan.status"
            return {"restartsToday": 1}

    class X:
        c = C()
    assert pm.attempt_no(pm._restarts(X())) == 2



def test_dusk_tactics():
    """黄昏（play/dusk.py，第 29 天）：琥珀重开；绿色一座一座拆、先清焦点走廊里的机器；猩红停下再打；只派 WAW 护甲的 L3+；
    撤退线 50%、75% 再上；黄昏前（熔毁 6/7 槽快满）WAW 队回血。"""
    from lobotomy_ctl.play import dusk
    fac = lambda i, hp, p: {"id": i, "kind": "ordeal", "ordealType": "MachineDusk", "hp": hp, "passage": p}
    bot = lambda i, t, hp, p: {"id": i, "kind": "ordeal", "ordealType": t, "hp": hp, "passage": p}
    hs = [fac(1, 1000, "h1"), fac(2, 600, "h2"), bot(3, "MachineDawn", 150, "h2"), bot(4, "MachineNoon", 300, "h2"),
          bot(5, "MachineNoon", 300, "h9")]
    assert dusk.dusk_kind(hs) == "MachineDusk" and dusk.dusk_kind(hs[2:]) is None
    assert dusk.machine_target(hs, None)["id"] == 4          # 最残的工厂 h2，它走廊里的正午先打
    assert dusk.machine_target(hs, 1)["id"] == 1             # 焦点没拆完不换
    assert dusk.machine_target(hs[2:], 2)["id"] == 3         # 工厂拆完：剩下的机器 HP 低的先
    # 队伍：WAW 护甲（4）的 L3+；黑伤武器先
    ags = [A(1, lvl=5, combat={"weaponDmg": ["R5-7"]}), A(2, lvl=5, combat={"weaponDmg": ["B6-7"]}), A(3, lvl=4),
           A(4, lvl=2), A(5, lvl=5, hp=60), A(6, lvl=5, state="WORKING")]
    armor = {1: 4, 2: 4, 3: 3, 4: 4, 5: 4, 6: 4}
    team = dusk.dusk_team(ags, armor)
    assert team == {1, 2, 5, 6}
    assert dusk.assign(fac(1, 1000, "h1"), ags, team, set(), {}) == [2, 1]     # 5 号 HP 60% <75% 不新派；6 号在工作
    # 撤退：队员 HP <50%、不在队里却在打的人
    hurt = [A(1, lvl=5, hp=45), A(3, lvl=4), A(2, lvl=5, hp=55)]
    assert dusk.retreaters(hurt, {1, 2}, {1: 9, 3: 9, 2: 9}) == [1, 3]
    # 猩红：滚动中不派，停 ≥0.8 秒再派
    cd = {"id": 7, "kind": "ordeal", "ordealType": "CircusDusk", "hp": 850, "passage": "h1", "x": 10.0}
    mv = dusk.Mover()
    mv.update([cd], 100.0)
    assert dusk.assign(cd, ags, team, set(), {}, mv, 100.0) == []
    mv.update([dict(cd, x=30.0)], 101.0)
    assert not mv.stopped(cd, 101.0)
    mv.update([dict(cd, x=30.1)], 102.0)
    assert mv.stopped(cd, 102.0) and dusk.assign(cd, ags, team, set(), {}, mv, 102.0) == [1, 2]
    assert dusk.circus_target([cd, dict(cd, id=8, hp=400)], None)["id"] == 8
    assert dusk.circus_target([cd, dict(cd, id=8, hp=400)], 7)["id"] == 7
    # 黄昏前回血
    st = {"meltdownLevel": 6, "meltdownGauge": 10, "meltdownMax": 12}
    assert dusk.heal_due(st, False) and not dusk.heal_due(st, True) and not dusk.heal_due(dict(st, meltdownLevel=5), False)
    assert not dusk.heal_due(dict(st, meltdownGauge=5), False)
    assert [a["id"] for a in dusk.need_heal(ags, team)] == [5]
    assert dusk.main_rooms([{"id": "g1", "sefira": "MALKUT", "type": "SEFIRA"}, {"id": "h", "sefira": "MALKUT", "type": "HORIZONTAL"}]) == {"MALKUT": "g1"}

    # 琥珀黄昏 -> 失败（run_day 会 day.restart）；白色黄昏 -> 卡住
    class C:
        def call(self, *a, **k):
            return {}

    class X:
        c, ov, notes, day = C(), {}, [], 31
        def say(self, *a): pass
        def log(self, *a): pass
        def note(self, *a): pass
    w = workday.Workday(X())
    w.n0, w.dead0 = 3, set()
    bug = {"id": 9, "kind": "ordeal", "ordealType": "BugDusk", "hp": 550, "passage": "h1"}
    assert w.stop({"playTime": 900, "energy": 300, "energyNeed": 900, "agents": [A(1), A(2), A(3)], "hostiles": [bug]})
    assert "琥珀" in w.fail_reason
    w5 = workday.Workday(X())       # 能源已达标：收工，不重开
    w5.n0, w5.dead0 = 3, set()
    assert w5.stop({"playTime": 900, "energy": 999, "energyNeed": 900, "agents": [A(1), A(2), A(3)], "hostiles": [bug]})
    assert not w5.fail_reason and "收工" in w5.end_reason
    w6 = workday.Workday(X())       # 只差一点（第 40 天 1275/1300）：进收容室做完再收工
    w6.n0, w6.dead0 = 3, set()
    assert not w6.stop({"playTime": 900, "energy": 700, "energyNeed": 900, "agents": [A(1), A(2), A(3)], "hostiles": [bug]})
    assert not w6.fail_reason and w6.amber_push and w6.amber_end
    w4 = workday.Workday(X())       # 704 日没有重开额度：不判失败，躲着等能源达标收工
    w4.n0, w4.dead0, w4.can_restart, w4.m704 = 3, set(), False, workday.midnight.Fight704(w4)
    w4.stop({"playTime": 900, "energy": 100, "energyNeed": 900, "agents": [A(1), A(2), A(3)], "hostiles": [bug]})
    assert not w4.fail_reason and w4.amber_end and w4.amber_push
    w3 = workday.Workday(X())       # 打到一半重启 play：虫还在，黄昏是它生的，不重开
    w3.n0, w3.dead0 = 3, set()
    w3.stop({"playTime": 900, "energy": 100, "energyNeed": 900, "agents": [A(1), A(2), A(3)],
             "hostiles": [bug, dict(bug, id=8, ordealType="BugMidnight", hp=7000)]})
    assert not w3.fail_reason
    w2 = workday.Workday(X())
    w2.n0, w2.dead0 = 3, set()
    assert w2.stop({"playTime": 900, "energy": 999, "energyNeed": 900, "agents": [A(1), A(2), A(3)],
                    "hostiles": [dict(bug, ordealType="FixerRed")]}) and w2.stuck_reason



def test_purple_dawn_stops_normal_work():
    """第 29 天第 1 次：紫色黎明在场时大家还在做日常工作，4 只黎明只派到 1 人，自爆放出白雪公主的苹果、炎雀。"""
    assert workday.purple_dawn_alive([{"kind": "ordeal", "ordealType": "OutterGodDawn", "hp": 5}])
    assert not workday.purple_dawn_alive([{"kind": "ordeal", "ordealType": "OutterGodDawn", "hp": 0},
                                          {"kind": "ordeal", "ordealType": "MachineDawn", "hp": 50}])



def test_teddy_no_repeat_meltdown():
    """第 29 天第 2 次：艾西拉（L4）连着处理两次快乐泰迪的熔毁，第二次进门被抱死（HappyTeddy.OnEnterRoom：agent == lastAgent）。"""
    import lobotomy_ctl.realtime as rt
    rt.LAST_WORKER.clear()
    s = {"meltdowns": [{"creature": 17, "handledBy": None}], "agents": [A(34, lvl=4), A(35, lvl=2)],
         "creatures": [{"id": 17, "metaId": 100002}]}

    class FC:
        def call(self, cmd, **a):
            return {"34": {"17": {"B": 0.9}}, "35": {"17": {"B": 0.5}}}
    assert handle_meltdowns(FC(), s) == [("agent.work", {"agent": 34, "creature": 17, "work": "B"})]
    assert handle_meltdowns(FC(), s) == [("agent.work", {"agent": 35, "creature": 17, "work": "B"})]
    rt.LAST_WORKER.clear()
    rt._note_workers({"agents": [dict(A(34), state="WORKING", target=17)]})
    assert rt.LAST_WORKER == {17: 34}
    rt.LAST_WORKER.clear()



def test_no_hires_past_waw_armor_on_dusk_days():
    """第 31 天部署按 STAFF_TARGETS 从 24 雇到 30 人，主力 12 -> 15，7 件 WAW 护甲不够（要 8），day.start 被拒。
    黄昏日（计划加班上限 ≥7）雇人不能让 WAW 护甲少于主力的一半。"""
    assert prepare.main_count(24) == 12 and prepare.main_count(30) == 15 and prepare.main_count(25) == 13
    seps = [{"allocateMax": 5, "agents": [1, 2, 3]}] * 8
    assert prepare.waw_hire_cap(33, 24, 7) == 4                 # 28 人 -> 主力 14 -> 7 件刚好；29 人主力 15 不够
    assert prepare.plan_hires(33, 24, seps, 0, 21, 0, run=5, waw_armor=7) == 4
    assert prepare.plan_hires(31, 30, seps, 0, 21, 0, run=5, waw_armor=7) == 0
    assert prepare.waw_hire_cap(31, 24, 7) is None             # 不是黄昏日不限
    assert prepare.plan_hires(31, 24, seps, 0, 21, 0, run=5) == 4   # STAFF_TARGETS 第 31–32 天保持 28
    assert prepare.plan_hires(33, 26, seps, 0, 21, 0, run=5, waw_armor=6) == 0   # 已经不够：不再雇


def test_malkut_work_remap():
    from lobotomy_ctl.play import malkut
    wm = malkut.WorkMap()
    wm.sync(1)
    acts = [("agent.work", {"agent": 1, "creature": 10, "work": "R"}),
            ("agent.work", {"agent": 2, "creature": 11, "work": "W"}),
            ("agent.work", {"agent": 3, "creature": 12, "work": "B"}),
            ("agent.move", {"agent": 4, "passage": "x"})]
    # 员工 3 对 c12 不是每种工作都安全 -> 不能拿来探，丢掉
    ok = lambda a, c, w: not (a == 3 and w == "P")
    out, probes, dropped = malkut.translate(acts, wm, ok)
    assert [p[2] for p in probes] == ["R", "W"] and dropped == [(3, 12, "B")], (probes, dropped)
    assert out[-1] == ("agent.move", {"agent": 4, "passage": "x"}) and len(out) == 3
    # 返回 skill：按钮 R 实际是 B(3)，按钮 W 实际是 P(4)
    assert wm.observe("R", 3) == "B" and wm.observe("W", 4) == "P"
    assert wm.button_for("B") == "R" and wm.button_for("R") is None
    out, probes, _ = malkut.translate([("agent.work", {"agent": 5, "creature": 13, "work": "B"})], wm, ok)
    assert out == [("agent.work", {"agent": 5, "creature": 13, "work": "R"})] and not probes
    # 第 3 个对上号，第 4 个推出来
    wm.observe("B", 1)
    assert wm.complete() and wm.known == {"R": "B", "W": "P", "B": "R", "P": "W"}
    # 熔毁等级变了：作废重探；返回和旧记录冲突时以返回为准
    assert wm.sync(2) and not wm.known
    wm.observe("R", 2); wm.observe("B", 2)
    assert wm.known == {"B": "W"}


def test_core_day_noon_prehide():
    # 上层核心日（熔毁 6 通关）照样出正午（CheckOrdealActivate 只拦 NOON 以上）：紫色正午预撤照做
    s = {"meltdownLevel": 4, "meltdownGauge": 9, "meltdownMax": 10, "coreSuppression": "MALKUT"}
    assert workday.noon_imminent(s, False)


def test_meltdown_low_levels_and_high_meltdown():
    """第 29–30 天：熔毁 L5 七个熔毁全落在 L1–3 身上。L1–2 只处理 ZAYIN/TETH；熔毁 6 级起 L4+ 优先。"""
    waw = {"id": 7, "metaId": 100045, "risk": "WAW", "qliphoth": 3, "qliphothMax": 3, "sefira": "MALKUT"}
    teth = {"id": 8, "metaId": 100009, "risk": "TETH", "qliphoth": 2, "qliphothMax": 2, "sefira": "MALKUT"}

    class FC:
        def call(self, cmd, **a):
            return {str(i): {"7": {"R": 0.6}, "8": {"R": 0.9}} for i in (1, 2)}
    low, hi = A(1, lvl=2, sef="MALKUT"), A(2, lvl=4, R=4, W=4, B=4, P=4, sef="YESOD")
    s = {"meltdowns": [{"creature": 7, "handledBy": None}], "agents": [low], "creatures": [waw, teth]}
    assert handle_meltdowns(FC(), s) == []                                  # L2 不去 WAW 熔毁
    s = {"meltdowns": [{"creature": 8, "handledBy": None}], "agents": [low, hi], "creatures": [waw, teth], "meltdownLevel": 6}
    assert handle_meltdowns(FC(), s)[0][1]["agent"] == 2                    # 熔毁 6：L4 先于同部门的 L2
    s["meltdownLevel"] = 3
    assert handle_meltdowns(FC(), s)[0][1]["agent"] == 1                    # 低熔毁等级：同部门的 L2 处理 TETH


def test_no_hod10_makeup_on_dusk_mission_day():
    from lobotomy_ctl.play import hod10
    ms = [{"id": 10, "state": "inProgress", "success": {"current": 0, "goal": 4}}]
    crs = [{"metaId": m} for m in list(knowledge.HOD10)[:4]]
    if len({c["metaId"] for c in crs}) >= 4:
        assert hod10.active(ms, (304, 10, 15), crs)
    assert not hod10.active(ms + [{"id": 104, "state": "inProgress"}], (104, 304, 10, 15), crs, day_mission=104)
    # 第 6 周目的核心日带 104 兜底：104 已完成时照常补做霍德 10
    if len({c["metaId"] for c in crs}) >= 4:
        assert hod10.active(ms + [{"id": 104, "state": "cleared"}], (304, 10), crs, day_mission=104)


def test_day32_fixes():
    """第 32 天第 1、2 次：同一目标派了两组 5 人；贪婪之王熔毁时人都在镇压；稻草人熔毁没人能去；死 1 名 L5 就重开。"""
    # 同一目标：刚派过 5 人（还在路上）就不再派
    ft = {i: (30, 100.0) for i in (1, 2, 3, 4, 5)}
    assert workday.fight_room(30, [], ft, 101.0) == 0
    assert workday.fight_room(30, [1, 2], {3: (30, 100.0)}, 101.0) == 2
    assert workday.fight_room(30, [], ft, 110.0) == 5          # 6 秒后还没进 SUPPRESS 的不再算
    assert workday.fight_room(31, [], ft, 101.0) == 5          # 别的目标不受影响
    # L5 富余时 L4+ 死亡不判失败
    dead = [A(9, lvl=5, name="弗兰克")]
    assert workday.key_deaths(dead, True, alive_l5=12) == []
    assert workday.key_deaths(dead, True, alive_l5=5) == dead
    # 稻草人（max_level W2）熔毁可以派 L2
    from lobotomy_ctl import realtime
    assert realtime.melt_level_ok(A(1, lvl=2), 3, 100050) and not realtime.melt_level_ok(A(1, lvl=2), 3, 100103)
    # 贪婪之王熔毁：没有空闲的人时，正在镇压的人也能派
    gk = {"id": 15, "metaId": 100039, "risk": "WAW", "qliphoth": 1, "qliphothMax": 1, "sefira": "HOD"}

    class FC:
        def call(self, cmd, **a):
            return {"2": {"15": {"R": 0.0, "W": 0.9, "B": 0.8, "P": 0.9}}}
    s = {"meltdowns": [{"creature": 15, "handledBy": None}], "creatures": [gk],
         "agents": [A(2, lvl=5, R=5, W=5, B=5, P=5, state="SUPPRESS_CREATURE", sef="HOD")]}
    acts = handle_meltdowns(FC(), s)
    assert acts and acts[0][1]["agent"] == 2, acts
    s["creatures"] = [{**gk, "metaId": 100103, "id": 15}]          # 别的异想体不拉正在打的人
    assert handle_meltdowns(FC(), s) == []


def test_snow_queen_kills_firebird_armor():
    """第 32 天第 3 次：Kim Nari 穿荣耀之羽（炎雀护甲）做冰雪女皇的熔毁，进门即死（SnowQueen.OnEnterRoom）。"""
    assert not knowledge.agent_allowed(A(6, lvl=5, armor="荣耀之羽"), 100102)
    assert knowledge.agent_allowed(A(6, lvl=5, armor="沉醉"), 100102)
    sq = {"id": 29, "metaId": 100102, "risk": "HE", "qliphoth": 1, "qliphothMax": 1, "sefira": "CHESED"}

    class FC:
        def call(self, cmd, **a):
            return {"6": {"29": {"W": 0.9}}, "7": {"29": {"W": 0.5}}}
    s = {"meltdowns": [{"creature": 29, "handledBy": None}], "creatures": [sq],
         "agents": [A(6, lvl=5, armor="荣耀之羽", sef="CHESED"), A(7, lvl=4, armor="沉醉")]}
    assert handle_meltdowns(FC(), s)[0][1]["agent"] == 7


def test_zero_escape_day33():
    """第 32 天第 3 次的连锁出逃（冰雪女皇 -> 次元衍射变体 -> 小红帽雇佣兵，主房间死 5 人）之后的零出逃规则。"""
    from lobotomy_ctl import realtime as rt
    from lobotomy_ctl.play import workvalue as wv
    from lobotomy_ctl.play.__main__ import hold_restarts
    # 归零概率：必掉的够了 = 1；差一个 = 随机那下；差更多 = 0
    assert wv.zero_prob({"sure": 1, "rnd": 0.3}, 1) == 1.0
    assert wv.zero_prob({"sure": 1, "rnd": 0.3}, 2) == 0.3
    assert wv.zero_prob({"sure": 0, "rnd": 0.3}, 2) == 0.0 and wv.zero_prob({"sure": 0, "rnd": 0.3}, 1) == 0.3
    # 零出逃日：会出逃的 WAW+ 和计数器上限 <=2 的整只不做；惩戒鸟、不出逃的照做
    g = workday.escape_guard([], True)
    X = lambda m, risk, q, qm: {"id": m, "metaId": m, "risk": risk, "qliphoth": q, "qliphothMax": qm, "workable": True}
    assert workday.escape_skip(X(100032, "WAW", 3, 3), g)            # 小红帽：WAW 能出逃
    assert workday.escape_skip(X(100036, "TETH", 2, 2), g)           # 宇宙碎片：计数器上限 2
    assert not workday.escape_skip(X(100020, "TETH", 4, 4), g)       # 惩戒鸟
    assert not workday.escape_skip(X(100102, "HE", 0, 0), g)         # 冰雪女皇不出逃
    assert not workday.escape_skip(X(100036, "TETH", 2, 2), workday.escape_guard([], False))
    # zero_harm（无名怪婴哭泣会放出同部门的贪婪之王）：归零概率 > 2% 不做
    fetus = X(100017, "HE", 1, 1)
    assert workday.escape_reject({"sure": 0, "rnd": 0.06}, fetus, g)
    assert workday.escape_reject({"sure": 0, "rnd": 0.01}, fetus, g) is None
    assert workday.escape_reject({"sure": 0, "rnd": 0.06}, fetus, workday.escape_guard([], False)) is None
    # 小红帽计数器 1：任何天都停掉可能引发出逃的工作
    rh1 = [{**X(100032, "WAW", 1, 3), "escaped": False}]
    g1 = workday.escape_guard(rh1, False)
    assert g1["rh_low"] and g1["rh"] == 1
    assert workday.escape_reject({"sure": 0, "rnd": 0.05}, X(100016, "HE", 1, 2), g1)
    assert workday.escape_reject({"sure": 0, "rnd": 0.5}, X(100016, "HE", 2, 2), g1) is None   # 掉 1 还不归零
    assert workday.escape_reject({"sure": 0, "rnd": 0.5}, X(100009, "ZAYIN", 0, 0), g1) is None  # 没计数器
    assert not workday.escape_guard([{**X(100032, "WAW", 2, 3), "escaped": False}], False)["rh_low"]
    # pick_work 接上 guard：零出逃日不派小红帽
    a = A(1, lvl=5, R=5, W=5, B=5, P=5)
    M = {"1": {"25": {"R": 0.9, "W": 0.9, "B": 0.9, "P": 0.9}}}
    rh = {**X(100032, "WAW", 3, 3), "id": 25}
    assert workday.pick_work([a], [rh], M, need_pe=set(), over={}, taken=set(), worked_level={}, meltdown_level=0, locked={})
    assert not workday.pick_work([a], [rh], M, need_pe=set(), over={}, taken=set(), worked_level={}, meltdown_level=0,
                                 locked={}, guard=g)
    # 熔毁先后：贪婪之王 > 小红帽 > 次元衍射变体 > 白雪 > ... > 稻草人 > 不出逃的
    order = sorted([100050, 100009, 100055, 100039, 100102, 100023], key=knowledge.melt_rank)
    assert order == [100039, 100055, 100023, 100102, 100050, 100009], order
    # 计数器 2 的次元衍射变体：掉 1 不等于出逃（min_escape_pick 按归零概率算）
    CB = {"defense": {"R": 1.0, "W": 1.0, "B": 1.0, "P": 1.0}, "defenseLevel": 4}
    wr = {"id": 26, "metaId": 100055, "risk": "WAW", "qliphoth": 2, "qliphothMax": 2, "sefira": "GEBURAH"}
    p2 = rt.min_escape_pick(wr, [A(3, lvl=5, R=5, W=5, B=5, P=5, combat=CB)], {"3": {"26": {"R": 0.5, "W": 0.5, "B": 0.5, "P": 0.5}}})
    assert p2["escape"] == 0.0, p2
    p1 = rt.min_escape_pick({**wr, "qliphoth": 1}, [A(3, lvl=5, R=5, W=5, B=5, P=5, combat=CB)], {"3": {"26": {"R": 0.5, "W": 0.5, "B": 0.5, "P": 0.5}}})
    assert p1["escape"] > 0.1, p1
    # 小红帽计数器低：别的出逃的损失加上它；任务日能源满了贪婪之王的损失不打折
    assert rt.red_hood_extra(rh1) == 3.0 and rt.red_hood_extra([]) == 0.0
    gk = {"id": 15, "metaId": 100039, "risk": "WAW", "qliphoth": 1, "qliphothMax": 1, "sefira": "HOD"}
    hurt = A(13, lvl=4, R=4, B=4, sef="HOD", hp=18, maxHp=100, combat=CB)
    Mg = {"13": {"15": {"R": 0.63, "W": 0.0, "B": 0.63, "P": 0.4}}}
    assert rt.min_escape_pick(gk, [hurt], Mg, extra_loss=3.0)["skipLoss"] == rt.MELT_ESCAPE_LOSS + 3.0

    class FC:
        def call(self, cmd, **a):
            return {"2": {"15": {"R": 0.8, "W": 0.0, "B": 0.8, "P": 0.5}, "26": {"R": 0.8, "W": 0.8, "B": 0.8, "P": 0.8}}}
    s = {"meltdowns": [{"creature": 26, "handledBy": None}, {"creature": 15, "handledBy": None}],
         "creatures": [wr, gk], "agents": [A(2, lvl=5, R=5, W=5, B=5, P=5, sef="HOD", combat=CB)], "energy": 100, "energyNeed": 100}
    acts = handle_meltdowns(FC(), s, can_end=False)
    assert acts == [("agent.work", {"agent": 2, "creature": 15, "work": acts[0][1]["work"]})], acts   # 唯一的人先给贪婪之王
    rt.LAST_PICKS.clear()
    # 冰雪女皇：有冰之碎片（1021）的人不派
    assert not knowledge.agent_allowed(A(6, giftIds=[1021]), 100102) and knowledge.agent_allowed(A(6, giftIds=[400020]), 100102)
    # 撤退/躲：先选现在所在部门的收容室；WAW+ 出逃者所在和相邻部门的主房间不去回血
    iso = {"GEBURAH": ["G1@creature"], "NETZACH": ["N1@creature"]}
    sef_of = {"group@56": "GEBURAH", "group@47": "TIPERERTH1", "G1@creature": "GEBURAH", "N1@creature": "NETZACH"}
    assert workday.safe_room(A(11, sef="NETZACH", passage="group@56"), iso, sef_of, set()) == "G1@creature"
    assert workday.safe_room(A(11, sef="NETZACH", passage="group@56"), iso, sef_of, {"G1@creature"}) == "N1@creature"
    iso2 = {"TIPERERTH1": ["T1@creature"], "CHESED": ["C1@creature"], "GEBURAH": ["G1@creature"]}
    t_agent = A(46, sef="TIPERERTH1", passage="group@47")
    assert workday.safe_room(t_agent, iso2, sef_of, set(), {"TIPERERTH1", "YESOD"}) == "C1@creature"   # 本部门危险：去相邻的安全部门
    assert workday.safe_room(t_agent, iso2, sef_of, set()) == "T1@creature"
    rh_out = [{"kind": "creature", "metaId": 100032, "risk": "WAW", "passage": "group@47"}]
    d = workday.danger_sefiras(rh_out, sef_of)
    assert {"TIPERERTH1", "GEBURAH", "YESOD"} <= d and "MALKUT" not in d
    assert not workday.danger_sefiras([{"kind": "creature", "metaId": 100020, "risk": "TETH", "passage": "group@47"}], sef_of)
    # 104 日：连续两次不是琥珀黄昏的失败就停
    assert hold_restarts(["10 人死亡", "5 人死亡"], 104) and not hold_restarts(["琥珀黄昏 ...", "5 人死亡"], 104)
    assert not hold_restarts(["10 人死亡"], 104) and not hold_restarts(["a", "b"], None)


def test_no_restart_left_keeps_playing():
    """没有重开额度时，失败条件只记录、不中止（中止会把这一天停在半路）；stop 先记死亡再判失败。"""
    class C:
        def call(self, cmd, **a):
            return []
    class Ctx:
        c = C()
        day = 32
        ov = {}
        notes = []
        def say(self, m): pass
        def log(self, m): pass
        def note(self, m): self.notes.append(m)
    w = workday.Workday(Ctx())
    w.dead0, w.n0 = set(), 6
    w.can_restart = False
    ags = [A(i, lvl=2) for i in range(1, 7)]
    for a in ags[:4]:
        a["dead"] = True
    s = {"agents": ags, "energy": 10, "energyNeed": 100, "playTime": 100}
    assert w.stop(s) is False and w.fail_reason is None and len(w.deaths) == 4, (w.fail_reason, w.deaths)
    w.can_restart = True
    assert w.stop(s) is True and w.fail_reason


def test_malkut_reshuffle_levels_and_urgent():
    """马库特：每次熔毁等级上升都作废（SefiraBossManager.OnOverloadActivated 每次 RandomizeWorkId，第 24 天实测 L2->L3 全变）；
    快超时的熔毁照样按未知按钮派；主动探。"""
    from lobotomy_ctl.play import malkut
    wm = malkut.WorkMap()
    wm.sync(1)
    wm.observe("R", 3); wm.observe("W", 4); wm.observe("B", 1)
    assert wm.complete()
    assert not wm.sync(2) or not wm.known       # 升到 2：清空
    assert not wm.known
    wm.observe("R", 3); wm.observe("W", 4); wm.observe("B", 1)
    assert wm.sync(3) and not wm.known           # 3 也打乱
    wm.observe("R", 3)
    assert wm.sync(4) and not wm.known           # 4 打乱
    wm.observe("R", 2)
    assert not wm.sync(4) and wm.known == {"R": "W"}
    # urgent：不安全也派
    bad = lambda a, c, w: False
    out, probes, dropped = malkut.translate([("agent.work", {"agent": 7, "creature": 3, "work": "B"})], wm, bad, urgent={7})
    assert out[0][1]["work"] in ("W", "B", "P") and probes and not dropped
    out, probes, dropped = malkut.translate([("agent.work", {"agent": 7, "creature": 3, "work": "B"})], wm, bad)
    assert not out and dropped
    # 主动探：每个没用过的未知按钮配一个安全组合
    ags = [A(1, lvl=3), A(2, lvl=3), A(3, lvl=3, state="WORKING")]
    crs = [{"id": 10, "workable": True}, {"id": 11, "workable": True}, {"id": 12, "workable": True, "isKit": True}]
    good = lambda a, c, w: True
    jobs = malkut.probe_jobs(wm, ags, crs, good, used_buttons=["W"])
    assert [j[1]["work"] for j in jobs] == ["B", "P"] and {j[1]["agent"] for j in jobs} == {1, 2}, jobs
    assert {j[1]["creature"] for j in jobs} == {10, 11}


def test_dawn_imminent_and_reinforce():
    """第 32 天第 4 次：紫色黎明 60–70 秒自爆，人都在工作、配的人少 -> 两个部门的异想体全出逃。"""
    s = {"meltdownLevel": 2, "meltdownGauge": 9, "meltdownMax": 12}
    assert workday.dawn_imminent(s, False) and not workday.dawn_imminent(s, True)
    assert not workday.dawn_imminent({**s, "meltdownGauge": 5}, False) and not workday.dawn_imminent({**s, "meltdownLevel": 3}, False)
    d = {"id": 1, "hp": 180}
    assert workday.dawn_want(d, 3, 5) == 3 and workday.dawn_want(d, 3, 25) == 5 and workday.dawn_want(d, 3, 40) == 7
    assert workday.dawn_want({"id": 1, "hp": 40}, 3, 40) == 3
    sef = {"p1": "CHESED"}
    dawn = {"id": 9, "ordealType": "OutterGodDawn", "hp": 180, "passage": "p1", "sefira": "CHESED"}
    ags = [A(i, lvl=4, sef="CHESED", passage="p1") for i in range(1, 8)]
    assert len(workday.dawn_assign([dawn], ags, set(), sef, [], {}, {9: 0})[9]) == 3
    assert len(workday.dawn_assign([dawn], ags, set(), sef, [], {}, {9: 40})[9]) == 7


def test_dawn_trickle_keeps_gauge_moving():
    """第 33 天：槽快满时全停日常 -> 槽不再涨、黎明永远不来。现在最多 DAWN_TRICKLE 人同时工作，低等级优先。"""
    ags = [A(1, lvl=5), A(2, lvl=2), A(3, lvl=1), A(4, lvl=4)]
    jobs = [(1, 10, "R", .9), (2, 11, "W", .8), (3, 12, "B", .7), (4, 13, "P", .6)]
    assert [j[0] for j in workday.dawn_trickle(jobs, ags)] == [3, 2]
    ags[1]["state"] = "WORKING"
    assert [j[0] for j in workday.dawn_trickle(jobs, ags)] == [3]
    ags[0]["state"] = "WORKING"
    assert workday.dawn_trickle(jobs, ags) == []


class _ExtractCtx:
    """抽取用的假 Ctx：记录 extract.choose 的参数；reextract=新状态（None = 重抽不可用）。"""
    def __init__(self, reextract=None):
        self.calls, self.notes, self.reextract = [], [], reextract
    def say(self, m): pass
    def log(self, m): pass
    def note(self, m): self.notes.append(m)
    def try_call(self, cmd, **a):
        if cmd == "extract.reextract":
            if self.reextract is None:
                return None
            self.calls.append((cmd, a))
            return "ok"
        return []
    def call(self, cmd, **a):
        self.calls.append((cmd, a))
        if cmd == "state":
            return self.reextract
        return {}
    def chosen(self):
        return [a for c, a in self.calls if c == "extract.choose"]


def _cand(i, meta, rule="needs force=true reason=...: x"):
    c = knowledge.codex()[meta]
    d = {"index": i, "metaId": meta, "code": c["code"], "name": c["name"], "risk": c["risk"], "observeLevel": 0}
    if rule:
        d["extractRule"] = rule
    return d


def test_extract_risk_table():
    """抽取风险分级（plan.md 第 10 节）：覆盖抽取池里全部 TETH 以上的异想体，字段齐全，第 5 周目的祸首都是 never。"""
    xr = knowledge.extract_risk
    not_in_pool = {100000, 100010, 100030, 100038, 100101, 100015}   # 教学兔兔、未实装、终末鸟、白夜（由疫医生成）
    cx = knowledge.codex()
    need = {i for i, c in cx.items() if 100000 <= i < 101000 and c.get("risk") != "ZAYIN"
            and c.get("kitType") in (None, "NONE") and i not in not_in_pool}
    assert need <= set(xr.EXTRACT_RISK), sorted(need - set(xr.EXTRACT_RISK))
    for mid, r in xr.EXTRACT_RISK.items():
        assert r["tier"] in (xr.NEVER, xr.LATE, xr.OK) and r["src"] and r["why"] and 0 <= r["p"] <= 1, mid
        assert (r["tier"] == xr.LATE) == ("frm" in r), mid
    assert all(xr.tier(m) == xr.NEVER for m in xr.RUN5_TROUBLE)
    assert xr.tier(100014) == xr.NEVER and xr.tier(100064) == xr.NEVER      # 疫医、粉红小分队（ZAYIN 但 ALEPH 级后果）
    # 导出：never/late 一律 level force（插件的 never 是硬拒绝，三选一全是时会卡死）；别碰我仍是硬拒绝
    ex = knowledge.export()["extract"]
    assert ex["100024"]["level"] == "never"
    assert all(v["level"] == "force" for k, v in ex.items() if k != "100024")
    assert ex["100039"]["tier"] == "never" and ex["100047"]["fromDay"] == 21 and "fromDay" not in ex["100105"] and "100018" not in ex
    # 第 33 天复查：风云法师（死人计数）、绝望骑士（受祝福者死亡）、世界树（别的出逃）升 never
    assert all(xr.tier(m) == xr.NEVER for m in (100105, 100062))
    assert set(ex) == {str(m) for m, r in xr.EXTRACT_RISK.items() if r["tier"] != xr.OK} | {"100024"}
    # late：from 天之前不收
    assert not xr.allowed(100047, 20) and xr.allowed(100047, 21) and not xr.allowed(100039, 45) and xr.allowed(100018, 1)
    md = xr.markdown()
    assert md.count("\n| ") == len(xr.EXTRACT_RISK) + 1 and "| never | ✗ ✗ ✗ |" in md and "| late 11 | ✗ ✓ ✓ |" in md


def test_extract_fallback_pick():
    xr = knowledge.extract_risk
    # 第 33 天实际的三选一：大灰狼 / 风云法师 / 微笑的尸山（现在三只都是 never）-> 期望损失最小的大灰狼（5×0.2 < 风云 3×0.5 < 尸山 6×0.3）
    c3 = [_cand(0, 100033), _cand(1, 100105), _cand(2, 100042)]
    assert xr.fallback_pick(c3, 15)["metaId"] == 100033
    # 硬拒绝的不选；表外的按风险等级估（ZAYIN 0.2×0.3 < 贪婪之王 4×0.5）
    c = [_cand(0, 100024, "refused: x"), _cand(1, 100039), {"index": 2, "metaId": 999, "risk": "ZAYIN", "extractRule": "x"}]
    assert xr.fallback_pick(c, 30)["index"] == 2
    assert xr.fallback_pick([_cand(0, 100024, "refused: x")], 30) is None
    # 同分：风险低的优先
    assert xr.expected_loss(100018) < xr.expected_loss(100039)


def test_extract_auto_paths():
    # 1) 全是 never、没有重抽：兜底选期望损失最小的，自动 force + reason
    st = {"day": 12, "story": {"candidates": [_cand(0, 100039), _cand(1, 100054), _cand(2, 100032)]}}
    ctx = _ExtractCtx()
    story.extract(ctx, st)
    ch = ctx.chosen()[0]
    assert ch["index"] == 1 and ch["force"] and ch["reason"].startswith("EXTRACT_RISK fallback") and ctx.notes
    # 2) 全被拦、能重抽：先重抽，新候选里有 ok 级就正常选（不带 force）
    st2 = {"day": 12, "story": {"candidates": [_cand(0, 100018, None), _cand(1, 100032)]}}
    ctx = _ExtractCtx(reextract=st2)
    story.extract(ctx, st)
    assert ("extract.reextract", {}) in ctx.calls and ctx.chosen() == [{"index": 0}]
    # 2b) 插件说今天不能重抽（reextractAvailable=false）：不试调，直接兜底
    ctx = _ExtractCtx(reextract=st2)
    story.extract(ctx, dict(st, story=dict(st["story"], reextractAvailable=False)))
    assert ("extract.reextract", {}) not in ctx.calls and ctx.chosen()[0]["reason"].startswith("EXTRACT_RISK fallback")
    # 3) late 已到天：插件不再标 extractRule，正常选、不带 force；未到天：算被拦，选没被拦的低分候选
    st3 = {"day": 33, "story": {"candidates": [_cand(0, 100047, None), _cand(1, 100042)]}}
    ctx = _ExtractCtx()
    story.extract(ctx, st3)
    assert ctx.chosen() == [{"index": 0}]
    st4 = {"day": 15, "story": {"candidates": [_cand(0, 100047), _cand(1, 100021, None)]}}
    ctx = _ExtractCtx()
    story.extract(ctx, st4)
    assert ctx.chosen() == [{"index": 1}]
    # 4) 有没被拦的候选时，被拦的分再高也不选（不再因为 -300 < -500 选中要 force 的然后卡住）
    zero = {"index": 1, "metaId": 100009, "code": "O-03-03", "name": "z", "risk": "ZAYIN", "observeLevel": 4}
    saved = knowledge.codex().get(100009)
    knowledge.codex()[100009] = dict(saved or {}, peBounds=None)       # 让它吃 "no PE" -500
    try:
        ctx = _ExtractCtx()
        story.extract(ctx, {"day": 12, "story": {"candidates": [_cand(0, 100039), zero]}})
    finally:
        knowledge.codex()[100009] = saved
    assert ctx.chosen() == [{"index": 1}]


def test_score_candidate_risk_tiers():
    team = {"n": 25, "l3": 20, "he_armor_l3": 15, "waw_armor_l4": 8}
    # late 21 的梦中的洋流：第 20 天插件标 extractRule（要 force），第 21 天起插件不标
    s21, w21 = story.score_candidate(_cand(0, 100047, None), 21, team, {})
    s20, w20 = story.score_candidate(_cand(0, 100047), 20, team, {})
    # 两天的计划白名单不同（第 21 天 extract_only），只比 -300 这一项
    assert "needs force" not in w21 and not any("EXTRACT_RISK" in w for w in w21) and "needs force" in w20
    # 插件计划文件没更新（候选没带 extractRule）时客户端也按风险表扣分
    s, w = story.score_candidate(_cand(0, 100039, None), 30, team, {})
    assert any("EXTRACT_RISK never" in x for x in w)
    assert story.blocked(_cand(0, 100039, None), 30) and not story.blocked(_cand(0, 100047, None), 21)
    assert story.blocked(_cand(0, 100047, None), 20)          # 插件计划文件没更新时客户端按风险表拦


def test_aleph_targets_vs_risk():
    """703 的 ALEPH 目标不能是 never，开始加分的天不早于它们 late 的起始天（否则加分的候选反被插件拦）。"""
    xr = knowledge.extract_risk
    by_code = {c["code"]: i for i, c in knowledge.codex().items()}
    at = schedule.aleph_targets(6)
    for code in at["codes"] + at["backup"]:
        r = xr.EXTRACT_RISK[by_code[code]]
        assert r["tier"] != xr.NEVER and (r["tier"] == xr.OK or r["frm"] <= at["fromDay"]), code
    assert "O-06-20" not in at["codes"] and "O-06-20" in schedule.FIRST_HIGH_RISK["codes"]   # 第 5 周目第 13 天的历史不变


def test_fengyun_bigger_group_and_note_dedupe():
    """第 33 天：风云法师冲锋每 ~25 秒抓死一人，一组 8 人打得更快；任务日 day.end 被拒的提示只记一次。"""
    assert workday.fight_room(31, [1, 2, 3, 4, 5], {}, 0.0) == 0
    assert workday.fight_room(31, [1, 2, 3, 4, 5], {}, 0.0, workday.FIGHT_GROUP_BY_META[100105]) == 3
    from lobotomy_ctl.play.common import Ctx
    c = Ctx.__new__(Ctx)
    c.notes, said = [], []
    c.say = said.append
    c.log = lambda m: None
    c.note("x"); c.note("x"); c.note("y")
    assert c.notes == ["x", "y"] and len(said) == 2


def test_fails_persist_across_processes():
    """第 33 天：按 PID 停掉 play 再重跑，进程内的失败列表丢了；现在写进 logs/play/run<N>-day<D>-fails.json。"""
    import os, tempfile
    from lobotomy_ctl.play import __main__ as pm
    d = tempfile.mkdtemp()
    p = os.path.join(d, "f.json")
    assert pm.load_fails(p, 1) == []
    pm.save_fails(p, ["6 人死亡"])
    assert pm.load_fails(p, 0) == [] and pm.load_fails(p, 1) == ["6 人死亡"]
    pm.save_fails(p, ["6 人死亡", "7 人死亡"])
    assert pm.hold_restarts(pm.load_fails(p, 2), 104) and not pm.hold_restarts(pm.load_fails(p, 2), 105)
    pm.save_fails(p, ["琥珀黄昏", "7 人死亡"])
    assert not pm.hold_restarts(pm.load_fails(p, 2), 104)


def test_extract_needs_force_stops():
    """--pick 一个被拦的候选又没给 --force-reason：返回 STUCK（第 33 天以前会重试到超时）；给了理由就带 force。"""
    st = {"day": 33, "story": {"candidates": [_cand(0, 100042), _cand(1, 100021, None)]}}
    ctx = _ExtractCtx()
    assert story.extract(ctx, st, 0) == "STUCK" and not ctx.chosen()
    ctx = _ExtractCtx()
    story.extract(ctx, st, 0, "least bad")
    assert ctx.chosen() == [{"index": 0, "force": True, "reason": "least bad"}]
    assert knowledge.rule(100105).get("meltdown_min_escape") and knowledge.rule(100105).get("no_work")


# ---------------- 第 6 周目（plan.md 第 1 节）----------------
def test_run6_l5_candidates_dynamic():
    """第 6 周目第 6 天起，L5 候选 = 活着、还不到 L5 的等级和最高的 6 人（schedule.L5_POOL），不按名字；第 5 天以前没有候选。"""
    ags = [A(i, lvl=2, R=1 + i % 3, W=2, B=2, P=1) for i in range(1, 10)] + [A(20, lvl=5, R=5, W=5, B=5, P=3), A(21, lvl=3, R=5, W=5, B=5, P=1, dead=True)]
    assert workday.l5_candidates(ags, True, 5) == {}
    c = workday.l5_candidates(ags, True, 6)
    assert len(c) == 6 and 20 not in c and 21 not in c and all(v == "" for v in c.values())
    assert set(c) >= {2, 5, 8}                       # R=3 的三人等级和最高
    assert workday.l5_candidates(ags, False, 10) == {}  # 304 完成后没有候选
    # 304 前候选死亡要重开（cand_ids）；第 6 周目不再按第 5 周目的名字
    assert workday.key_deaths([A(2, lvl=2, dead=True)], True, 0, frozenset(c)) and \
        not workday.key_deaths([A(9, lvl=2, dead=True, name="霍斯")], True, 0, frozenset({2}))
    # 候选不做 WAW、HE <70% 不做（pick_work 的 cand），和第 5 周目同一套
    he = {"id": 50, "metaId": 100043, "risk": "HE", "sefira": "MALKUT", "workable": True, "qliphoth": 2, "qliphothMax": 2}
    m = {"2": {"50": {"R": 0.65, "W": 0.65, "B": 0.65, "P": 0.65}}}
    out = workday.pick_work([A(2, lvl=2, R=3, W=2, B=2)], [he], m, need_pe=set(), over={}, taken=set(), worked_level={},
                            meltdown_level=1, locked={}, cand={2: ""})
    assert out == []


def test_run6_extract_want_and_whitelist():
    """第 2–17 天：霍德 10 出逃者 +HOD10_BONUS（ok 级第 2 天起，late 11 级第 11 天起）；104 前 WAW 只收不出逃的。"""
    team = {"n": 6, "l3": 2, "he_armor_l3": 2, "waw_armor_l4": 0}
    s3, w3 = story.score_candidate(_cand(0, 100018, None), 3, team, {})          # 被遗弃的杀人魔 T-01-54
    assert any("planned want" in x for x in w3)
    s3b, _ = story.score_candidate(_cand(0, 100043, None), 3, team, {})         # 亡蝶葬仪：late 11，第 3 天被拦
    assert story.blocked(_cand(0, 100043, None), 3) and s3b < s3
    s12, w12 = story.score_candidate(_cand(0, 100043, None), 12, team, {})
    assert any("planned want" in x for x in w12)
    _, w23 = story.score_candidate(_cand(0, 100043, None), 23, team, {})        # 第 18 天起只剩补做（makeup 10）的加分
    assert not any("planned want" in x for x in w23) and any("Hod 10 escaper" in x for x in w23)
    # 104 前（第 21 天）梦中的洋流（会出逃的 WAW）不在白名单；月光女神、大蘑菇在
    _, w21 = story.score_candidate(_cand(0, 100047, None), 21, team, {})
    assert any("off plan whitelist" in x for x in w21)
    _, w21b = story.score_candidate(_cand(0, 100065, None), 21, team, {})
    assert not any("off plan whitelist" in x for x in w21b)
    _, w27 = story.score_candidate(_cand(0, 100047, None), 27, team, {})          # 104 后放行
    assert not any("off plan whitelist" in x for x in w27)


def test_run6_waw_gate_hiring():
    """104 当天（第 22 天）雇人不让 WAW 门槛超过能穿上的件数：wearable_waw 看穿戴要求，不只数件数。"""
    inv = [{"type": "ARMOR", "grade": "4", "id": 300047, "requires": {"level": 2, "B": 2}, "instanceId": i} for i in range(3)] + \
          [{"type": "ARMOR", "grade": "4", "id": 300032, "requires": {"level": 4, "R": 3, "P": 3}, "instanceId": 9}]
    ags = [A(i, lvl=3, R=3, W=3, B=3, P=2) for i in range(1, 6)]
    assert prepare.wearable_waw(ags, inv) == 3                   # 猩红创痕没人够 L4/P3
    assert prepare.waw_hire_cap(22, 6, 3) == 6                   # 3 件够到 12 人（主力 6 要 3 件），13 人主力 7 要 4 件
    assert prepare.waw_hire_cap(22, 18, 5) == 2                  # 18 -> 20 人：主力 10 要 5 件
    assert prepare.waw_hire_cap(21, 18, 5) is None               # 第 21 天不是黄昏日
    assert prepare.waw_hire_cap(24, 18, 5) == 2                  # 核心日带 104 兜底（104 没完成：上限 8）同样卡
    assert prepare.waw_hire_cap(24, 18, 5, mission_open=False) is None   # 104 已完成：插件按 overtimeCap 6，不是黄昏日
    assert prepare.plan_hires(24, 18, [{"sefira": "MALKUT", "allocateMax": 25, "agents": list(range(18))}], 0, 10, 0,
                              run=6, waw_armor=5, mission_open=False) == 4   # 补到第 23–25 天的 22 人
    assert prepare.plan_hires(22, 18, [{"sefira": "MALKUT", "allocateMax": 25, "agents": list(range(18))}], 0, 10, 0,
                              run=6, waw_armor=5) == 2


def test_old_lady_enter_trap():
    """老妇人（enter_trap）：计数器 ≤ 正在工作的人数 + 1 时日常和熔毁都不派人（第 6 周目第 6 天伊果瑞走过去时计数器归零，失控被同事打死）。"""
    ol = {"id": 60, "metaId": 100021, "risk": "TETH", "sefira": "MALKUT", "workable": True, "qliphoth": 2, "qliphothMax": 4}
    busy = [dict(A(i, lvl=2), state="MANAGE") for i in (3, 4)]
    idle = A(2, lvl=2, R=2, W=2, B=2)
    assert knowledge.enter_trap_blocked(ol, [idle] + busy)            # 2 <= 2 + 1
    assert not knowledge.enter_trap_blocked(dict(ol, qliphoth=4), [idle] + busy)
    assert not knowledge.enter_trap_blocked(dict(ol, metaId=100043), [idle] + busy)
    m = {"2": {"60": {"R": 0.9, "W": 0.9, "B": 0.9, "P": 0.9}}}
    kw = dict(need_pe=set(), over={}, taken=set(), worked_level={}, meltdown_level=1, locked={})
    assert workday.pick_work([idle] + busy, [ol], m, **kw) == []
    assert workday.pick_work([idle] + busy, [dict(ol, qliphoth=4)], m, **kw)


def test_sakura_good_drops_counter():
    """樱下墓（Sakura.cs）：结果"优"掉 1，归零吸人献祭（第 6 周目第 14、16 天各死一名 L2）。以前掉计数器概率算成 0，现在按 P(优) 算。"""
    from lobotomy_ctl.play import workvalue as wv
    a = A(1, lvl=2, R=2, W=2, B=2)
    x = {"id": 9, "metaId": 100059, "risk": "TETH", "qliphoth": 3, "qliphothMax": 3}
    hi = wv.evaluate(a, x, "B", 0.64)
    assert hi["drop"] > 0.5 and wv.acceptable(hi, a, x)              # 第 14 天 p=0.64 的派工现在被拒
    lo = wv.evaluate(a, x, "B", 0.3)
    assert lo["drop"] < 0.08 and wv.acceptable(lo, a, dict(x, qliphoth=1)) is None
    assert wv.acceptable(wv.evaluate(a, x, "B", 0.5), a, dict(x, qliphoth=2))
    assert knowledge.escape_risky(100059)


def test_bloodbath_level1_killed():
    """血浴缸（BloodBath.cs OnFinishWork）：勇气或自律 1 级做完就死（第 6 周目第 19 天萨摩 L1）。"""
    assert not knowledge.agent_allowed(A(1, R=1, B=2), 100027)
    assert not knowledge.agent_allowed(A(1, R=2, B=1), 100027)
    assert knowledge.agent_allowed(A(1, R=2, B=2), 100027)


def test_young_prince_sequence():
    """大蘑菇（YoungPrince.cs）：连续第 3 次非洞察必掉计数器；同一员工净做 5 次被转化。realtime.work_blocked 拦这两种。"""
    from lobotomy_ctl import realtime
    cid, meta = 40, 100040
    assert realtime.seq_run(["R", "B"], "W") == 2 and realtime.seq_run(["R", "B", "P"], "W") == 0
    assert realtime.seq_run(["R", "W", "B"], "W") == 1
    d = [(1, cid, "R"), (2, cid, "B")]
    assert realtime.work_blocked(meta, cid, 3, "P", d)
    assert realtime.work_blocked(meta, cid, 3, "W", d) is None
    assert realtime.work_blocked(100018, cid, 3, "P", d) is None          # 别的异想体不受影响
    d = [(1, cid, "W")] * 4
    assert realtime.work_blocked(meta, cid, 1, "W", d)                     # 第 5 次
    assert realtime.work_blocked(meta, cid, 1, "W", d + [(1, 99, "R")]) is None   # 做别的抵掉一次
    assert realtime.stack_of([(1, 99, "R"), (1, cid, "W")], cid, 1) == 1    # 不低于 0
    realtime.DISPATCHED.clear()
    realtime.note_dispatch(("agent.work", {"agent": 1, "creature": cid, "work": "R"}),
                           {"ok": True, "result": {"skill": 2, "accepted": True}})
    realtime.note_dispatch(("agent.work", {"agent": 2, "creature": cid, "work": "R"}), {"ok": False})
    assert realtime.DISPATCHED == [(1, cid, "W")]
    realtime.DISPATCHED.clear()


def test_old_lady_first_batch_and_red_shoes():
    """第 6 周目第 21 天：开工第一批全员 IDLE，老妇人派给了从提法列特走来的奥嘉，同批别的工作完成把计数器压到 0 -> 失控被打死。
    现在只派本部门的人，并把同一批的其他派工算进 enter_trap_blocked。红舞鞋：普通 50%、差 70% 掉计数器（计数器 1）。"""
    from lobotomy_ctl.play import workvalue as wv
    ol = {"id": 60, "metaId": 100021, "risk": "TETH", "sefira": "MALKUT", "workable": True, "qliphoth": 3, "qliphothMax": 4}
    others = [{"id": 61 + i, "metaId": 100009, "risk": "ZAYIN", "sefira": "MALKUT", "workable": True} for i in range(3)]
    ags = [A(i, lvl=2, R=2, W=2, B=2) for i in range(1, 5)]
    m = {str(a["id"]): {str(x["id"]): {"R": 0.9, "W": 0.9, "B": 0.9, "P": 0.9} for x in [ol] + others} for a in ags}
    kw = dict(need_pe=set(), over={}, taken=set(), worked_level={}, meltdown_level=1, locked={})
    out = workday.pick_work(ags, [ol] + others, m, **kw)
    assert out and all(o[1] != 60 for o in out), out                 # 3 + 1 >= 3：同批 3 件别的工作
    assert any(o[1] == 60 for o in workday.pick_work(ags[:1], [ol], m, **kw))
    far = [dict(ags[0], sefira="TIPERERTH1")]
    assert workday.pick_work(far, [ol], m, **kw) == []               # 跨部门不派
    assert knowledge.enter_trap_blocked(ol, ags, extra=2) and not knowledge.enter_trap_blocked(ol, ags, extra=1)
    rs = {"id": 3, "metaId": 100003, "risk": "HE", "qliphoth": 1, "qliphothMax": 1}
    a = A(9, lvl=4, R=4, W=4, B=3, P=3, hp=80, maxHp=80, sp=80, maxSp=80)
    assert wv.acceptable(wv.evaluate(a, rs, "R", 0.74), a, rs)        # 第 21 天浩 R 0.74 的派工现在被拒
    assert knowledge.escape_risky(100003)
    # 白名单里的月光女神（Piano.cs）：普通 30%、差必掉
    assert knowledge.rule(100065)["counter"] == {"BAD": 1.0, "NORM": 0.3} and knowledge.escape_risky(100065)


def test_run6_candidates_first():
    """收容室比人少时候选先派（CAND_EXP_MULT）：新人原始经验分更高，但候选的经验分 ×2。"""
    te = {"id": 61, "metaId": 100013, "risk": "TETH", "sefira": "MALKUT", "workable": True, "qliphoth": 3, "qliphothMax": 3}
    new, main = A(9, lvl=1), A(1, lvl=3, R=3, W=3, B=3, P=2)
    m = {"9": {"61": {"R": 0.7}}, "1": {"61": {"R": 0.7}}}
    kw = dict(need_pe=set(), over={}, taken=set(), worked_level={}, meltdown_level=1, locked={})
    assert workday.pick_work([new, main], [te], m, **kw)[0][0] == 9          # 不分候选：新人经验高
    assert workday.pick_work([new, main], [te], m, cand={1: ""}, **kw)[0][0] == 1


def test_run6_he_tilt():
    """第 12–20 天抽取向 HE 倾斜（schedule.HE_TILT）：放行的 HE、能给候选缺的属性出 ≥70% 经验的 +he_bonus；
    排在霍德 10 出逃者之后，第 13 天起出逃者加分降到 wantBonus。"""
    cands = [{"R": 3, "W": 3, "B": 3, "P": 2}, {"R": 4, "W": 3, "B": 4, "P": 2}]
    team = {"n": 13, "l3": 8, "he_armor_l3": 8, "waw_armor_l4": 2, "cands": cands}
    # 热心的樵夫 F-05-32（ok，B 0.7）、稻草人 F-01-87（late 11，W 0.7）给经验；T-04-06（B 0.6 + 自律 III 0.09 < 0.7）不给
    assert story.he_gain(100051, team) == ["B"]
    assert "W" in story.he_gain(100050, team)
    assert story.he_gain(100002, team) == []
    assert story.he_gain(100006, dict(team, cands=[{"R": 3, "W": 3, "B": 3, "P": 2}])) == []
    assert story.he_gain(100006, dict(team, cands=[{"R": 3, "W": 3, "B": 4, "P": 2}])) == ["R"]   # 歌唱机 R 0.6 + 自律 IV 0.13
    assert story.he_gain(100051, dict(team, cands=[{"R": 5, "W": 5, "B": 5, "P": 3}])) == []      # 已到 target 的不算
    s12, w12 = story.score_candidate(_cand(0, 100051, None), 12, team, {})
    assert any("HE_TILT" in x for x in w12)
    s11, w11 = story.score_candidate(_cand(0, 100051, None), 11, team, {})
    assert not any("HE_TILT" in x for x in w11) and s12 - s11 == schedule.HE_TILT["bonus"]
    _, w21 = story.score_candidate(_cand(0, 100051, None), 21, team, {})
    assert not any("HE_TILT" in x for x in w21)
    # 风险表不放行的 HE（无名怪婴 never；棘刺公交 late 21）不加
    assert not any("HE_TILT" in x for x in story.score_candidate(_cand(0, 100017, None), 13, team, {})[1])
    assert not any("HE_TILT" in x for x in story.score_candidate(_cand(0, 100057, None), 13, team, {})[1])
    # 霍德 10 出逃者（TETH 被遗弃的杀人魔）仍排在 HE 练级候选前面；第 13 天加分降到 wantBonus
    sk, wk = story.score_candidate(_cand(0, 100018, None), 13, team, {})
    sh, _ = story.score_candidate(_cand(0, 100051, None), 13, team, {})
    assert any(f"+{schedule.HE_TILT['wantBonus']}" in x for x in wk)
    assert schedule.day(12, 6).want_bonus is None and schedule.day(13, 6).want_bonus == schedule.HE_TILT["wantBonus"]
    assert schedule.HE_TILT["wantBonus"] > schedule.HE_TILT["bonus"] + 7    # 7 = HE/TETH 风险分差
    # team_profile 记下候选（等级和最高、不到 L5 的 5 人）的属性
    ags = [A(i, lvl=3, R=3, W=3, B=3, P=1 + i % 2) for i in range(1, 8)] + [A(9, lvl=5, R=5, W=5, B=4, P=3)]
    tp = story.team_profile(ags, [])
    assert len(tp["cands"]) == 5 and all(c["P"] == 2 for c in tp["cands"][:3])


def test_run6_lob_candidates_before_hiring():
    """人数到 目标 − 2 以后，LOB 先给等级和最高的 5 名候选（schedule.soft_staff_target），不低于配额要的人数（staff_floor）。"""
    assert schedule.soft_staff_target(13) == 13          # 里程碑 15（第 15 天）− 2
    assert schedule.soft_staff_target(16) == 18          # 里程碑 20 − 2；配额 260/25 → 11
    assert schedule.staff_floor(22) == 19 and schedule.soft_staff_target(22) == 19   # 配额 460 要 19 人
    assert schedule.soft_staff_target(25) == 22          # 配额 600 要 24 人，但不超过里程碑 22
    for d in range(1, 46):                               # 软目标不超过里程碑，也不低于配额（里程碑够的话）
        t, s = schedule.staff_target(d), schedule.soft_staff_target(d)
        assert s <= t and (s >= schedule.staff_floor(d) or s == t)
    sef = [{"sefira": "MALKUT", "allocateMax": 5, "agents": [1, 2, 3, 4, 5]}, {"sefira": "YESOD", "allocateMax": 5, "agents": [6, 7, 8, 9, 10]},
           {"sefira": "HOD", "allocateMax": 5, "agents": [11, 12, 13]}]
    assert prepare.plan_hires(13, 13, sef, 0, lob=10, reserve=0, run=6, target=schedule.soft_staff_target(13)) == 0
    assert prepare.plan_hires(13, 13, sef, 0, lob=10, reserve=0, run=6) == 2              # 第二轮按里程碑雇满
    assert prepare.hire_buffer(13, 13) == 0                                               # 不再为雇满留 LOB
    sef2 = [dict(sef[0]), dict(sef[1]), {"sefira": "HOD", "allocateMax": 5, "agents": [11]}]
    assert prepare.plan_hires(13, 11, sef2, 0, lob=10, reserve=0, run=6, target=13) == 2  # 部门不足 3 人照样先补
    assert prepare.PRIORITY_CANDS == 5
    ags = [A(i, lvl=3, R=3, W=3, B=3, P=2) for i in range(1, 8)]
    out = prepare.spare_lob_upgrades(ags, 30, n=prepare.PRIORITY_CANDS)
    assert {a for a, _, _ in out} <= {1, 2, 3, 4, 5} and len(out) == 10   # 30 LOB、每级 3：只给前 5 名


def test_run6_prehide_only_on_noon_days():
    """紫色正午预撤（noon_imminent）只在会生成正午的日子（OrdealGenInfo：第 11 天起）；第 6–10 天只有黎明。"""
    s = {"meltdownLevel": 3, "meltdownGauge": 9, "meltdownMax": 10}
    assert not workday.noon_imminent(s, False, 8) and not workday.noon_imminent(s, False, 10)
    assert workday.noon_imminent(s, False, 11) and workday.noon_imminent(s, False, 17)
    assert workday.noon_imminent(s, False, None)          # 不知道哪天：保守照撤
    assert not workday.noon_imminent(s, True, 17)
    assert schedule.ordeal_possible(6, "DAWN") and not schedule.ordeal_possible(5, "DAWN")
    assert schedule.ordeal_possible(21, "DUSK") and not schedule.ordeal_possible(20, "DUSK") and not schedule.ordeal_possible(50, "NOON")


def test_run6_hod10_provoke_unobserved():
    """霍德 10 逼出逃：没观察过的工作（matrix 里是 null）按 realtime.est_prob 估成功率，不跳过（第 12 天抽到的小帮手）。"""
    from lobotomy_ctl.play import hod10
    hp = {"id": 11, "metaId": 100011, "risk": "HE", "qliphoth": 2, "qliphothMax": 2, "workable": True}
    ags = [A(1, lvl=2, R=2, W=2, B=2, P=1, hp=200, maxHp=200, sp=200, maxSp=200)]
    pk = hod10.provoke_pick(ags, hp, {"1": {"11": {"R": None, "W": None, "B": None, "P": None}}})
    assert pk is not None and pk[0] == 1 and pk[2] is not None and pk[3]["drops"] > 0, pk


def test_run6_hod10_counted_and_out():
    """霍德 10 第 17 天：被遗弃的杀人魔在 ...@creature 走廊里被打死，passage 判断没看见它出逃，计数 0→1 后又被拿去逼。
    已计数以插件 mission.list 的 counted（"名字 #instanceId"）为准；出逃也看 creatures 的 escaped。"""
    from lobotomy_ctl.play import hod10
    ml = [{"id": 104, "counted": []}, {"id": 10, "counted": ["被遗弃的杀人魔 #6", "波迪 #3"], "success": {"current": 2, "goal": 4}}]
    assert hod10.counted_ids(ml) == {6, 3}
    assert hod10.counted_ids([{"id": 10}]) == set()
    crs = [{"id": 6, "metaId": 100018, "escaped": True}, {"id": 5, "metaId": 100036, "escaped": False},
           {"id": 3, "metaId": 100106}, {"id": 10, "metaId": 100011}]
    hs = [{"id": 6, "kind": "creature", "passage": "T-leftdown-way3@creature"}]
    assert hod10.out_ids(hs, crs) == {6}
    assert hod10.out_ids([{"id": 9, "kind": "creature", "passage": "group@9"}], []) == {9}
    assert [x["id"] for x in hod10.targets(crs, hod10.counted_ids(ml))] == [5, 10]


def test_run6_missing_counter_rule_default():
    """第 21 天红舞鞋缺 counter 规则，掉计数器概率被当成 0，死 4 人。有计数器、没规则、不在白名单的一律按 差 100%/普通 50%。"""
    from lobotomy_ctl.play import workvalue as wv
    meta = 999999   # codex 里没有、RULES 里没有：按有计数器算
    r = knowledge.rule(meta)
    assert r["counter"] == {"BAD": 1.0, "NORM": 0.5} and r["counter_assumed"]
    assert knowledge.counter_missing(meta) and knowledge.counter_missing(meta, 2) and not knowledge.counter_missing(meta, 0)
    assert not knowledge.counter_missing(None)
    # codex 里有计数器、RULES 没有的真实异想体也补上
    cx = knowledge.codex()
    miss = [i for i, x in cx.items() if (x.get("qliphothMax") or 0) > 0 and i not in knowledge.RULES and i not in knowledge.NO_RESULT_DROP]
    assert miss and all(knowledge.rule(i).get("counter_assumed") for i in miss)
    # 显式规则、agent_drop、白名单、计数器上限 0（工具、没计数器的）都不动
    assert "counter_assumed" not in knowledge.rule(100003) and knowledge.rule(100003)["counter"] == {"BAD": 0.7, "NORM": 0.5}
    for m in knowledge.NO_RESULT_DROP:
        assert "counter" not in knowledge.rule(m) and knowledge.NO_RESULT_DROP[m], m
    for m in (100009, 100052, 100027, 300101, 300104):   # 一罪与百善、害羞、血浴缸、工具：qliphothMax 0
        assert not knowledge.counter_missing(m) and "counter" not in knowledge.rule(m), m
    # workvalue 按它算出掉计数器概率 > 0：计数器 1 时成功率 0.6 的工作过不了门槛
    real = next(i for i in miss if cx[i].get("peBounds") and cx[i].get("risk") == "TETH")
    x = {"id": 50, "metaId": real, "risk": "TETH", "qliphoth": 1, "qliphothMax": 1}
    a = A(1, lvl=3, R=3, W=3, B=3, P=3, hp=200, maxHp=200, sp=200, maxSp=200)
    ev = wv.evaluate(a, x, "R", 0.6)
    assert ev["drop"] > 0.3 and wv.acceptable(ev, a, x) and "counter drop" in wv.acceptable(ev, a, x)
    # 摘要行
    crs = [{"metaId": meta, "name": "某某", "code": "X-00-00", "qliphothMax": 1}, {"metaId": 300005, "isKit": True, "qliphothMax": 0},
           {"metaId": 100003, "qliphothMax": 1}]
    assert [c["metaId"] for c in knowledge.missing_counter_rules(crs)] == [meta]
    assert "某某" in prepare.missing_rules_line(crs) and "缺失 1 只" in prepare.missing_rules_line(crs)
    assert "都有" in prepare.missing_rules_line(crs[1:])


def test_run6_facility_counter_rules_day22():
    """第 22 天设施：歌唱机、巨树汁液、稻草人按源码的规则；设施里没有缺规则的。"""
    sm = knowledge.rule(100006)   # SingingMachine.cs:100-113：差 −1；R≥4 或 B≤2 完成工作被扔进去
    assert sm["counter"] == {"BAD": 1.0} and sm["min_level"] == {"B": 3} and sm["max_level"] == {"R": 3}
    sc = knowledge.rule(100050)   # Scarecrow.cs:121-141：W≥3 −1、差 −1，冷却结束时一起扣
    assert sc["counter"] == {"BAD": 1.0} and sc["agent_drop"] == [{"stat": "W", "gt": 2}]
    from lobotomy_ctl.play import workvalue as wv
    assert wv.agent_drops(sc, {"W": 3}) == 1 and wv.agent_drops(sc, {"W": 2}) == 0
    assert 300005 in knowledge.NO_RESULT_DROP and not knowledge.counter_missing(300005)   # 巨树汁液：工具，没有计数器
    # 歌唱机计数器 0：进门的人被扔进去（OnEnterRoom），不派；1 时别处的工作不影响它，照常可派（不像老妇人要 > 人数 + 1）
    busy = [{"state": "WORKING"}, {"state": "WORKING"}]
    assert knowledge.enter_trap_blocked({"metaId": 100006, "qliphoth": 0, "qliphothMax": 1}, busy)
    assert not knowledge.enter_trap_blocked({"metaId": 100006, "qliphoth": 1, "qliphothMax": 1}, busy, extra=3)
    assert knowledge.enter_trap_blocked({"metaId": 100021, "qliphoth": 3, "qliphothMax": 4}, busy)   # 老妇人照旧
    day22 = [(100009, 0), (100021, 4), (100106, 2), (300101, 0), (100036, 2), (100018, 1), (100059, 3), (300104, 0), (100001, 2),
             (100011, 2), (100047, 2), (300004, 0), (100052, 0), (100027, 0), (100040, 2), (300105, 0), (100003, 1), (100050, 1),
             (100006, 1), (300005, 0)]
    assert knowledge.missing_counter_rules([{"metaId": m, "qliphothMax": q} for m, q in day22]) == []


def test_run6_red_shoes_meltdown_min_escape():
    """第 22 天第 2 次：红舞鞋熔毁按通用规则派人，掉计数器附身新人。改按 meltdown_min_escape 选附身概率最低的。"""
    from lobotomy_ctl import realtime
    r = knowledge.rule(100003)
    assert r["meltdown_min_escape"] and 100003 in knowledge.MELT_PRIORITY
    cr = {"id": 17, "metaId": 100003, "risk": "HE", "qliphoth": 1, "qliphothMax": 1, "sefira": "TIPERERTH1"}
    ags = [A(1, lvl=5, R=5, W=5, B=5, P=4, hp=100, maxHp=100, sp=100, maxSp=100), A(2, lvl=5, R=5, W=5, B=5, P=4, hp=100, maxHp=100, sp=100, maxSp=100)]
    m = {"1": {"17": {"R": 0.6, "W": 0.8, "B": 0.5, "P": 0.2}}, "2": {"17": {"R": 0.9, "W": 0.7, "B": 0.5, "P": 0.2}}}
    pk = realtime.min_escape_pick(cr, ags, m)
    assert pk and pk["agent"] == 2 and pk["work"] == "R", pk


def test_run6_dusk_children_tier_from_refusal():
    """第 22 天：猩红黄昏死后生的正午/黎明插件按黄昏（WAW）拦 L1–2；客户端从拒绝信息学到，之后按 4 级算。"""
    from lobotomy_ctl import realtime
    realtime.TIER_FLOOR.clear()
    h = {"id": 186, "kind": "ordeal", "ordealType": "CircusNoon"}
    assert workday.hostile_tier(h) == 3
    realtime.note_dispatch(("agent.suppress", {"agents": [29], "target": 186, "kind": "ordeal"}),
                           {"ok": False, "error": "agent.suppress refused: DUSK ordeal is WAW+ tier: only L3+ agents may suppress it"})
    assert workday.hostile_tier(h) == 4 and workday.hostile_tier({"id": 1, "kind": "ordeal", "ordealType": "CircusDawn"}) == 2
    realtime.TIER_FLOOR.clear()


def test_run6_blue_star_and_yin_day23():
    """第 23 天抽进来的碧蓝新星（W≤4 做完 −1、B≤3 进门死、≥60 秒做完死）和阴（差 −1）按源码有规则，不再走缺规则兜底。"""
    bs = knowledge.rule(100058)
    assert bs["no_work"] and bs["min_stat"] == {"B": 78} and bs["meltdown_min_escape"] and "counter_assumed" not in bs
    # 第 7 周目：熔毁/工作只给 W5 B5 且自律数值 ≥78；W4 B5 只在 703 逼出逃时（provoke_min_level）
    assert not knowledge.agent_allowed({"R": 5, "W": 5, "B": 4, "P": 4}, 100058)
    assert not knowledge.agent_allowed({"R": 5, "W": 4, "B": 5, "P": 4}, 100058)
    assert knowledge.agent_allowed({"R": 5, "W": 5, "B": 5, "P": 4}, 100058)
    assert knowledge.agent_allowed({"R": 5, "W": 4, "B": 5, "P": 4}, 100058, provoke=True)
    assert not knowledge.agent_allowed({"R": 5, "W": 4, "B": 4, "P": 4}, 100058, provoke=True)
    assert knowledge.agent_allowed({"R": 4, "W": 5, "B": 5, "P": 3, "stats": {"B": 86}}, 100058)
    assert not knowledge.agent_allowed({"R": 4, "W": 4, "B": 4, "P": 3, "stats": {"B": 79}}, 100058)
    assert not knowledge.agent_allowed({"R": 5, "W": 5, "B": 5, "P": 4, "stats": {"B": 77}}, 100058)
    assert knowledge.level_for_stat(78) == 5 and knowledge.level_for_stat(65) == 4 and knowledge.level_for_stat(30) == 2
    # 熔毁：只派 W5（不掉计数器）；只有 W4 时不派（第 7 周目规则：熔毁只给 W5 B5）
    from lobotomy_ctl import realtime
    cr = {"id": 40, "metaId": 100058, "risk": "ALEPH", "qliphoth": 2, "qliphothMax": 2, "sefira": "HOD"}
    w5 = A(1, lvl=5, R=5, W=5, B=5, P=4, hp=150, maxHp=150, sp=150, maxSp=150)
    w4 = A(2, lvl=5, R=5, W=4, B=5, P=4, hp=150, maxHp=150, sp=150, maxSp=150)
    m = {"1": {"40": {"R": 0.3, "W": 0.5, "B": 0.0, "P": 0.4}}, "2": {"40": {"R": 0.3, "W": 0.5, "B": 0.0, "P": 0.4}}}
    pk = realtime.min_escape_pick(cr, [w4, w5], m)
    assert pk["agent"] == 1 and pk["escape"] == 0, pk
    assert realtime.min_escape_pick(cr, [w4], m) is None
    assert realtime.min_escape_pick({**cr, "qliphoth": 1}, [w4], m) is None
    # 703 逼出逃：W4 B5 做完 −1（provoke_min_level），W5 不掉、不选
    from lobotomy_ctl.play import hod10
    loose = {"death": 1.0, "panic": {k: 1.0 for k in ("W", "P", "R", "B", None)}}
    pk = hod10.provoke_pick([dict(w4, state="IDLE"), dict(w5, state="IDLE")], cr, m, limits=loose)
    assert pk and pk[0] == 2, pk
    assert knowledge.rule(100104)["counter"] == {"BAD": 1.0} and not knowledge.counter_missing(100104) and knowledge.rule(100104)["no_work"]
    assert knowledge.rule(300109)["extract_penalty"] > 0


def test_run6_hide_not_in_risky_cells():
    """第 23 天：L2 躲进稻草人（计数器 1）的收容室，稻草人随即出逃。能出逃、计数器 ≤1 / 熔毁中的收容室排到最后。"""
    crs = [{"id": 18, "metaId": 100050, "qliphoth": 1, "qliphothMax": 1}, {"id": 1, "metaId": 100009, "qliphoth": 0, "qliphothMax": 0},
           {"id": 5, "metaId": 100036, "qliphoth": 2, "qliphothMax": 2}, {"id": 6, "metaId": 100018, "qliphoth": 1, "qliphothMax": 1, "escaped": True}]
    cell = {18: "T-rd3@creature", 1: "L-u5@creature", 5: "Y-1@creature", 6: "Y-2@creature"}
    assert workday.risky_cells(crs, cell) == {"T-rd3@creature", "Y-2@creature"}
    iso = {"TIPERERTH1": ["T-rd3@creature", "T-x@creature"]}
    a = {"id": 31, "sefira": "TIPERERTH1", "passage": "group@33"}
    assert workday.safe_room(a, iso, {}, set(), avoid={"T-rd3@creature"}) == "T-x@creature"
    assert workday.safe_room(a, {"TIPERERTH1": ["T-rd3@creature"]}, {}, set(), avoid={"T-rd3@creature"}) == "T-rd3@creature"


def test_run6_malkut_reshuffle_hold():
    """第 24 天：打乱前停派日常工作，留人打乱后立刻探按钮。每次升级都打乱，槽差 3 格内就停。"""
    from lobotomy_ctl.play import malkut
    assert malkut.reshuffle_soon(1, 8, 10) and malkut.reshuffle_soon(3, 9, 10) and malkut.reshuffle_soon(2, 9, 10)
    assert not malkut.reshuffle_soon(1, 5, 10) and not malkut.reshuffle_soon(10, 9, 10)
    assert not malkut.reshuffle_soon(None, None, None)


def test_run6_hod_core_projection():
    """第 25 天第 1 次：霍德核心升档（L1→2、L3→4）让做到一半的人掉属性等级：美惠 B2→B1 被血浴缸拉走，邵 B3→B2 被歌唱机塞进去。
    L1、L3 时按下一档（再 −10）的属性判规则。"""
    kb = knowledge
    assert [kb.hod_reduce(l) for l in (0, 1, 2, 3, 4, 6)] == [15, 15, 25, 25, 35, 35]
    assert [kb.stat_level(v) for v in (10, 29, 30, 44, 45, 64, 65, 84, 85, 120)] == [1, 1, 2, 2, 3, 3, 4, 4, 5, 5]
    meihui = {"id": 29, "R": 3, "W": 2, "B": 2, "P": 1, "stats": {"R": 34, "W": 30, "B": 31, "P": 10}}
    shao = {"id": 17, "R": 3, "W": 3, "B": 3, "P": 2, "stats": {"R": 52, "W": 53, "B": 52, "P": 32}}
    assert kb.agent_allowed(meihui, 100027)                       # 血浴缸 min B2：当下够
    p = {a["id"]: a for a in kb.hod_project([meihui, shao], 1)}
    assert p[29]["B"] == 1 and p[29]["stats"]["B"] == 21 and not kb.agent_allowed(p[29], 100027)
    assert p[17]["B"] == 2 and p[17]["stats"]["B"] == 42 and not kb.agent_allowed(p[17], 100006)   # 52 −10 → B2：歌唱机不派
    assert kb.agent_allowed(shao, 100006) and kb.hod_project([shao], 3)[0]["B"] == 2
    assert kb.hod_project([meihui], 0) == [meihui] and kb.hod_project([meihui], 4) == [meihui]   # 下一次熔毁不换档：原样
    nost = kb.hod_project([{"id": 1, "R": 4, "W": 3, "B": 2, "P": 1}], 1)[0]   # 没 stats：按等级下限估
    assert nost["B"] == 1 and nost["R"] == 3
    assert kb.hod_project([{"id": 2, "R": 1, "W": 1, "B": 1, "P": 1, "stats": {"R": 12, "W": 12, "B": 12, "P": 12}}], 3)[0]["stats"]["R"] == 10


def test_run6_netzach_recover_blocked():
    """聂扎克核心日回复被封（SetRecoverBlockState），回复子弹不打。"""
    assert workday.recover_blocked({"coreSuppression": "NETZACH"})
    assert not workday.recover_blocked({"coreSuppression": "HOD"}) and not workday.recover_blocked({})
    acts = []
    s = {"coreSuppression": "NETZACH", "bullets": {"current": 10, "unlocked": ["RECOVER_HP", "RECOVER_MENTAL"]}}
    ag = [{"id": 1, "hp": 1, "maxHp": 100, "sp": 0, "maxSp": 100, "panic": True}]
    workday.Workday._bullets(type("W", (), {"bullet_t": {}, "ctx": None})(), s, ag, acts, 100)
    assert acts == []


def test_run6_piano_no_performance():
    """月光女神的 W 按钮是演奏（Piano.HasUniqueWorkSelect 2->7）：HP 减半、自律 <3 恐慌、计数器必掉，W 不做。"""
    a = {"id": 8, "R": 5, "W": 4, "B": 5, "P": 3}
    assert "W" not in knowledge.allowed_works(a, 100065) and "R" in knowledge.allowed_works(a, 100065)


def test_run6_wake_panic_white_only():
    """打醒恐慌员工只派纯白伤武器的人（第 25 天红/黑伤把恐慌的艾卡沙打死）。"""
    w = workday.wakes_panic
    assert w({"combat": {"weaponDmg": ["W 8-10", "W 3-4"]}})
    assert not w({"combat": {"weaponDmg": ["W 8-10", "B 5-6"]}}) and not w({"combat": {"weaponDmg": ["R 9-11"]}})
    assert not w({}) and not w({"combat": {}})


def test_run6_wraith_no_daily_work():
    """次元衍射变体（Wraith.cs 40 秒掉计数器，计数器 2）：日常不做，熔毁照常按出逃代价选人。"""
    r = knowledge.rule(100055)
    assert r.get("no_work") and r.get("meltdown_min_escape")
    x = {"id": 9, "metaId": 100055, "risk": "WAW", "qliphoth": 2, "qliphothMax": 2, "workable": True, "sefira": "GEBURAH"}
    a = {"id": 1, "R": 5, "W": 5, "B": 5, "P": 5, "level": 5, "hp": 100, "maxHp": 100, "sp": 100, "maxSp": 100, "state": "IDLE", "sefira": "GEBURAH"}
    m = {"1": {"9": {"R": 0.6, "W": 0.7, "B": 0.6, "P": 0.6}}}
    assert workday.pick_work([a], [x], m, need_pe=set(), over={}, taken=set(), worked_level={}, meltdown_level=1, locked={}) == []


def test_run6_geburah14_provoke_mode():
    """格布拉 14（≤HE 镇压 5 次，可重复）复用霍德 10 的逼出逃打法：只要 ≤HE 的目标，算过的照样可逼；霍德 10 优先。"""
    from lobotomy_ctl.play import hod10
    ms = [{"id": 10, "state": "cleared"},
          {"id": 14, "state": "inProgress", "success": {"current": 1, "goal": 5},
           "counted": ["宇宙碎片 #18"]}]
    crs = [{"id": 18, "metaId": 100036, "risk": "TETH"}, {"id": 10, "metaId": 100043, "risk": "HE"},
           {"id": 30, "metaId": 100032, "risk": "WAW"}]
    assert hod10.pick_mission(ms, (304, 10, 14, 15), crs, day_mission=None) == 14
    assert hod10.pick_mission(ms, (304, 10), crs) is None
    assert hod10.pick_mission(ms, (14,), [{"id": 30, "metaId": 100032, "risk": "WAW"}]) is None   # 没有 ≤HE 目标：补做日不启用
    ms10 = [{"id": 10, "state": "inProgress", "success": {"current": 3, "goal": 4}}] + ms[1:]
    assert hod10.pick_mission(ms10, (10, 14), crs) == 10
    assert hod10.progress(ms, 14) == (1, 5, False) and hod10.progress([], 14) == (0, 5, False)
    assert hod10.counted_ids(ms, 14) == set()                     # 可重复：已计数的不排除
    assert [x["id"] for x in hod10.targets(crs, set(), 14)] == [18, 10]
    # 补做日熔毁到上限就放弃；任务日不放弃
    mo = workday.makeup_over_cap
    assert mo(False, 7, 6) and mo(False, 6, 6) and not mo(False, 5, 6)
    assert not mo(True, 7, 6) and not mo(False, 7, None)


def test_run6_blue_star_melt_prefers_same_dept():
    """第 29 天：碧蓝新星熔毁派了马库特的马克西（当时 W4 只掉 1，第 7 周目起只派 W5），走 50–60 秒才进门，第 1 次超时归零出逃死 11 人。
    损失相同时本部门的人先（路近）。"""
    import lobotomy_ctl.realtime as rt
    cr = {"id": 21, "metaId": 100058, "risk": "ALEPH", "sefira": "TIPERERTH2", "qliphoth": 2, "qliphothMax": 2, "workable": True}
    st = {"R": 90, "W": 70, "B": 90, "P": 50}
    far = A(14, lvl=5, R=5, W=5, B=5, P=3, sef="MALKUT", combat=CB)
    near = A(11, lvl=5, R=5, W=5, B=5, P=3, sef="TIPERERTH2", combat=CB)
    far["stats"], near["stats"] = dict(st), dict(st)
    M = {"14": {"21": {"R": 0.5, "W": 0.74, "B": 0.5, "P": 0.5}}, "11": {"21": {"R": 0.5, "W": 0.6, "B": 0.5, "P": 0.5}}}
    pk = rt.min_escape_pick(cr, [far, dict(near, sp=160, maxSp=160)], M)
    assert pk["agent"] == 11 and pk["loss"] == 0, pk
    # 第 8 周目第 40 天：近的多半会恐慌（72%）、走得到的远处那个不会（12%），派远的
    pk = rt.min_escape_pick(cr, [far, near], M)
    assert pk["agent"] == 14 and pk["panic"] < 0.25, pk


def test_run6_meltdown_travel():
    """第 31 天：普通熔毁选人看路程。员工现在所在部门（passage -> 部门）到收容室的路程估计超过剩余秒数的排在后面；
    走得到的里同条件先近的。走不到的只有在没人走得到时才派。"""
    import lobotomy_ctl.realtime as rt
    teth = {"id": 8, "metaId": 100009, "risk": "TETH", "qliphoth": 2, "qliphothMax": 2, "sefira": "TIPERERTH2"}

    class FC:
        def call(self, cmd, **a):
            return {str(i): {"8": {"R": 0.9 if i == 1 else 0.8}} for i in (1, 2, 3)}
    sof = {"p_mal": "MALKUT", "p_tip2": "TIPERERTH2", "p_che": "CHESED"}
    # 员工 1 所属提法列特 2，但正躲在马库特（2 跳，8 + 48 = 56 秒 > 60 − 5），员工 2 所属马库特、人在提法列特 2
    far = A(1, lvl=5, R=5, W=5, B=5, P=5, sef="TIPERERTH2", passage="p_mal")
    near = A(2, lvl=5, R=5, W=5, B=5, P=5, sef="MALKUT", passage="p_tip2")
    assert rt.dept_hops("MALKUT", "TIPERERTH2") == 2 and rt.dept_hops("CHESED", "TIPERERTH2") == 1
    assert not rt.reachable(far, teth, 60, sof) and rt.reachable(near, teth, 60, sof)
    s = {"meltdowns": [{"creature": 8, "handledBy": None, "secondsLeft": 60}], "agents": [far, near], "creatures": [teth]}
    assert handle_meltdowns(FC(), s, sef_of_passage=sof)[0][1]["agent"] == 2      # 成功率低一点，但走得到
    # 都走得到时同条件先近的：员工 3 在赫塞德（1 跳），员工 1 改在提法列特 2 也近 -> 成功率高的 1
    mid = A(3, lvl=5, R=5, W=5, B=5, P=5, sef="CHESED", passage="p_che")
    s["agents"] = [mid, dict(far, passage="p_tip2")]
    assert handle_meltdowns(FC(), s, sef_of_passage=sof)[0][1]["agent"] == 1
    # 只剩 20 秒：赫塞德的人（32 秒）走不到，提法列特 2 的人（8 秒）走得到
    s = {"meltdowns": [{"creature": 8, "handledBy": None, "secondsLeft": 20}], "agents": [dict(mid), dict(near)], "creatures": [teth]}
    assert handle_meltdowns(FC(), s, sef_of_passage=sof)[0][1]["agent"] == 2
    # 没人走得到时照旧派（总比超时好）
    s = {"meltdowns": [{"creature": 8, "handledBy": None, "secondsLeft": 10}], "agents": [dict(mid)], "creatures": [teth]}
    assert handle_meltdowns(FC(), s, sef_of_passage=sof)[0][1]["agent"] == 3
    # meltdown_min_escape（碧蓝新星）：走不到的人不进候选；损失相同时按路程（现在所在部门）
    cr = {"id": 21, "metaId": 100058, "risk": "ALEPH", "sefira": "TIPERERTH2", "qliphoth": 2, "qliphothMax": 2, "workable": True}
    st = {"R": 90, "W": 70, "B": 90, "P": 50}
    hid = A(14, lvl=5, R=5, W=5, B=5, P=3, sef="TIPERERTH2", combat=CB, passage="p_mal", stats=dict(st), sp=160, maxSp=160)
    here = A(11, lvl=5, R=5, W=5, B=5, P=3, sef="MALKUT", combat=CB, passage="p_tip2", stats=dict(st), sp=160, maxSp=160)
    M = {"14": {"21": {"R": 0.5, "W": 0.74, "B": 0.5, "P": 0.5}}, "11": {"21": {"R": 0.5, "W": 0.6, "B": 0.5, "P": 0.5}}}
    assert rt.min_escape_pick(cr, [hid, here], M, sef_of_passage=sof)["agent"] == 11

    class FM:
        def call(self, cmd, **a):
            return M
    s = {"meltdowns": [{"creature": 21, "handledBy": None, "secondsLeft": 60}], "agents": [hid, here], "creatures": [cr]}
    assert handle_meltdowns(FM(), s, sef_of_passage=sof)[0][1]["agent"] == 11


def test_run6_geburah15_wraith():
    """格布拉 15（WAW 镇压 5 次，可重复）：只有 WAW 目标计数（次元衍射变体）；击杀队 = 穿 WAW 护甲的 L5，按白伤武器挑（它免疫红）；
    部署时 h10_today 只给今天任务的目标配武器。14、15 都进行中时先 14（格布拉同一天只推进一个任务：15 要 14 完成后才领到）。"""
    from lobotomy_ctl.play import hod10
    ms = [{"id": 10, "state": "cleared"}, {"id": 14, "state": "cleared"},
          {"id": 15, "state": "inProgress", "success": {"current": 0, "goal": 5}}]
    crs = [{"id": 18, "metaId": 100036, "risk": "TETH"}, {"id": 27, "metaId": 100055, "risk": "WAW"},
           {"id": 11, "metaId": 100047, "risk": "WAW"}]
    assert 100055 in knowledge.HOD10 and 100047 not in knowledge.HOD10     # 梦中的洋流逼不出来（Shark.cs：只有自律 1 / 恐慌）
    assert hod10.pick_mission(ms, (15,), crs, day_mission=15) == 15
    assert [x["id"] for x in hod10.targets(crs, set(), 15)] == [27]
    assert [x["id"] for x in hod10.targets(crs, set(), 14)] == [18]          # 14 不拿 WAW
    assert hod10.mission_metas(crs, 15) == {100055} and hod10.mission_metas(crs, 14) == {100036}
    assert hod10.pick_mission(ms, (15,), [crs[0]]) is None                   # 补做日没有 WAW 目标不启用
    # 击杀队：WAW 护甲（4 级）的 L5、白伤武器；红伤武器（伤害 0）、HE 护甲的不要
    def ag(i, dmg, armor=4, lvl=5):
        return A(i, lvl=lvl, R=5, W=5, B=5, P=4, sef="GEBURAH",
                 combat={"weaponDmg": dmg, "weaponRange": 3, "attackLevel": 4}), armor
    pool = [ag(1, ["W 15-17", "W 15-17"]), ag(2, ["R 11-13"]), ag(3, ["W 30-50"], armor=3), ag(4, ["W 8-16"]),
            ag(5, ["W 11-13"]), ag(6, ["W 8-10", "B 5-6"]), ag(7, ["W 2-4"], lvl=4), ag(8, ["B 6-7"])]
    agents, armor = [a for a, _ in pool], {a["id"]: g for a, g in pool}
    special, normal = hod10.teams(agents, armor, {100055})
    assert special[100055][0] == 1 and set(special[100055]) == {1, 4, 5, 6, 8}, special   # 红伤 2、HE 护甲 3、L4 的 7 不进队
    assert not set(normal) & set(special[100055])
    # 部署：格布拉 15 当天只给次元衍射变体配武器
    p = {"todayPlan": {"mission": 15}, "missions": [{"id": 14, "cleared": True}, {"id": 15}], "creatures": crs}
    assert prepare.h10_today(p) == [100055]
    p14 = {"todayPlan": {"mission": 14}, "missions": [{"id": 14}], "creatures": crs}
    assert prepare.h10_today(p14) == [100036]

def test_run6_geburah15_midnight_guard():
    """第 32 天第 1 次：格布拉 15 计数 4/5 时 L8 槽满来了绿色午夜，8 人死亡。
    击杀队就绪时目标的熔毁不处理（ExplodeOverload：计数器清零 = 免费出逃）；任务日 L7、没有在外的目标就放弃任务日收工。"""
    s = {"meltdowns": [{"creature": 27, "handledBy": None}, {"creature": 2, "handledBy": None}],
         "agents": [A(1)], "creatures": [{"id": 27, "metaId": 100055}, {"id": 2, "metaId": 100009}]}

    class FC:
        def call(self, cmd, **a):
            return {"1": {"2": {"R": 0.9}, "27": {"W": 0.9}}}
    assert handle_meltdowns(FC(), s, skip_creatures={27}) == [("agent.work", {"agent": 1, "creature": 2, "work": "R"})]
    assert [x[1]["creature"] for x in handle_meltdowns(FC(), s)][0] in (2, 27)
    g = workday.mission_midnight_guard
    assert g(True, 7, False) and g(True, 8, False)   # 第 2 次：L7 槽满升 L8 来了琥珀黄昏
    assert not g(True, 6, False)
    assert not g(True, 8, True)           # 目标在外：先打完看计数
    assert not g(False, 8, False)         # 补做日按计划上限（makeup_over_cap）
    assert g(True, 6, False, 6) and not g(True, 5, False, 6)   # 第 3 次：L6 -> L7 就来了琥珀黄昏：按计划上限 6 收工


def test_run6_geburah15_slow_provokers():
    """第 33 天：次元衍射变体工作超过 40 秒掉 1（Wraith.OnFixedUpdate）。时长 = 22 / (0.35 × (1 + (4 + 自律)/100))：
    新人自律 45 -> 42.2 秒必掉；第 32 天最慢的维拉斯奎斯自律 58 -> 38.8 秒不掉（逼了 7 次计数器一直是 2）。
    慢工逼出逃不做 B（涨自律）；上限那一级的槽留 GAUGE_SPARE 格，槽不满不会来黄昏。"""
    from lobotomy_ctl.play import hod10
    from lobotomy_ctl.play import workvalue as wv
    c = knowledge.rule(100055)["agent_drop"][0]
    assert abs(wv.work_seconds(c, 45) - 42.19) < 0.05 and wv.work_seconds(c, 58) < 39
    assert wv.agent_drops(knowledge.rule(100055), {"stats": {"B": 45}}) == 1
    assert wv.agent_drops(knowledge.rule(100055), {"stats": {"B": 50}}) == 0     # 40.9 秒：差 1 秒余量，不算
    assert wv.agent_drops(knowledge.rule(100055), {}) == 0                       # 没有 stats 不算
    new = A(50, lvl=3, R=3, W=3, B=3, P=3, sef="GEBURAH", combat={"defense": {"W": 0.4}, "defenseLevel": 4})
    new.update(stats={"R": 45, "W": 45, "B": 45, "P": 45}, maxSp=45, sp=45, maxHp=45, hp=45)
    old = A(42, lvl=4, R=3, W=3, B=3, P=3, sef="CHESED", combat={"defense": {"W": 0.4}, "defenseLevel": 4})
    old.update(stats={"R": 55, "W": 62, "B": 58, "P": 52})
    x = {"id": 27, "metaId": 100055, "risk": "WAW", "qliphoth": 2}
    assert hod10.slow_drop(new, 100055) and not hod10.slow_drop(old, 100055)
    assert hod10.provokers([new, old], 100055) == [50]
    probs = {"50": {"27": {"R": 0.57, "W": 0.62, "B": 0.57, "P": 0.57}}, "42": {"27": {"R": 0.5, "W": 0.55, "B": 0.52, "P": 0.5}}}
    pk = hod10.provoke_pick([new, old], x, probs)
    assert pk and pk[0] == 50 and pk[1] != "B" and pk[3]["drops"] >= 1, pk
    # 护甲：W 系数 × 等级差最小、能穿、不拿击杀队的
    inv = [{"instanceId": 1, "id": 300065, "type": "ARMOR", "grade": "WAW", "owner": 9, "requires": {"B": 3}},     # 月光 0.4
           {"instanceId": 2, "id": 300040, "type": "ARMOR", "grade": "WAW", "owner": None, "requires": {"W": 2, "B": 2}},  # 菌孢 0.6
           {"instanceId": 3, "id": 300011, "type": "ARMOR", "grade": "HE", "owner": None, "requires": {"W": 2}}]   # 粉碎机 1.3
    assert hod10.provoker_armor([new], inv, [50]) == {50: 1}
    assert hod10.provoker_armor([new], inv, [50], reserved={9}) == {50: 2}
    # 熔毁槽：上限 6，槽 12：L5 随便开；L6 开完 ≤ 10；L7 不开
    ok = hod10.provoke_ok
    assert ok(5, 11, 12, 6) and ok(6, 9, 12, 6) and not ok(6, 10, 12, 6) and not ok(7, 0, 12, 6)
    assert hod10.gauge_room(5, 3, 12, 6) is None and hod10.gauge_room(6, 9, 12, 6) == 2 and hod10.gauge_room(7, 0, 12, 6) == 0
    g = workday.mission_midnight_guard
    assert not g(True, 6, False, 6, 9, 12) and g(True, 6, False, 6, 10, 12)
    assert not workday.makeup_over_cap(False, 6, 6, 5, 12) and workday.makeup_over_cap(False, 6, 6, 10, 12)
    # 部署：LOB 不给慢工加自律
    a = dict(new, level=3)
    assert all(k != "B" for _, k, _ in prepare.spare_lob_upgrades([a], 20, no_b={50}))


def test_run6_midnight_tactics():
    """提法列特核心日（熔毁 10 级，等级 8 结束必出午夜）：三种午夜都不打，日常派工照常推熔毁到 L10（play/midnight.py：
    槽按开工计数，TipherethBossBase.IsCleared 只看等级；紫色神龛打不到工作中的人，琥珀虫只落主房间，绿色激光躲不掉 -> 停派耶索德）。"""
    from lobotomy_ctl.play import midnight as mn
    from lobotomy_ctl import realtime
    green = {"id": 90, "kind": "ordeal", "ordealType": "MachineMidnight", "hp": 22000, "passage": "yesod-main"}
    worm = {"id": 91, "kind": "ordeal", "ordealType": "BugMidnight", "hp": 7000, "passage": "hod-main"}
    bdusk = {"id": 92, "kind": "ordeal", "ordealType": "BugDusk", "hp": 550, "passage": "net-hall"}
    sh = [{"id": 70 + k, "kind": "ordeal", "ordealType": f"OutterGodMidnight_{c}", "hp": 6000, "passage": f"s{c}"}
          for k, c in enumerate("RWBP")]
    # 种类
    assert mn.midnight_kind([green]) == "Machine" and mn.midnight_kind([dict(green, hp=0)]) is None
    assert mn.midnight_kind([worm]) == "Bug" and mn.midnight_kind(sh) == "OutterGod"
    assert mn.midnight_kind([bdusk]) is None
    # 午夜一家：琥珀午夜生的黄昏/黎明不打；没有琥珀午夜时琥珀黄昏不算
    assert mn.family(worm, "Bug") and mn.family(bdusk, "Bug") and not mn.family(bdusk, "Machine")
    assert not mn.family({"kind": "creature", "metaId": 1}, "Bug") and not mn.family(bdusk, None)
    # 停派的部门
    sef = {"yesod-main": "YESOD", "hod-main": "HOD", "net-hall": "NETZACH", "sR": "MALKUT", "pY": "YESOD"}
    assert mn.push_blocked("Machine", [green], sef) == {"YESOD"}
    assert mn.push_blocked("Bug", [worm, bdusk], sef) == {"HOD"}
    assert mn.push_blocked("OutterGod", sh, sef) == set() and mn.push_blocked(None, [], sef) == set()
    # 空闲挨打的人
    ags = [A(1, passage="hod-main"), A(2, passage="sR"), A(3, passage="pY"), A(4, passage="hod-main", state="WORKING"),
           A(5, passage="x@creature")]
    mains = {"hod-main", "yesod-main"}
    assert mn.exposed_idle("Bug", ags, [worm], mains, sef) == [1]
    assert mn.exposed_idle("OutterGod", ags, sh, mains, sef) == [1, 2, 3]       # 紫色：苍龛眼睛游走，收容室外都挨打
    assert mn.exposed_idle("Machine", ags, [green], mains, sef) == [3]
    assert mn.exposed_idle(None, ags, [], mains, sef) == []
    # 午夜前回血：等级 8、槽差 3 格
    assert mn.heal_due({"meltdownLevel": 8, "meltdownGauge": 9, "meltdownMax": 12}, False)
    assert not mn.heal_due({"meltdownLevel": 8, "meltdownGauge": 8, "meltdownMax": 12}, False)
    assert not mn.heal_due({"meltdownLevel": 8, "meltdownGauge": 11, "meltdownMax": 12}, True)
    assert not mn.heal_due({"meltdownLevel": 7, "meltdownGauge": 11, "meltdownMax": 12}, False)
    assert "琥珀午夜：不打" in mn.push_line("Bug", {"meltdownLevel": 9, "meltdownGauge": 3, "meltdownMax": 13})
    # 齐射：提法列特日 L8、槽差 3 格以内、没出过午夜；要派 = L8 还差的（扣路上的）+ L9 整槽
    T = {"coreSuppression": "TIPERERTH1", "meltdownLevel": 8, "meltdownGauge": 10, "meltdownMax": 13}
    assert mn.push_room(T, 0, False) == 2 and mn.burst_need(T, 0, False) is None       # 槽 10/13：日常还能开 2 份（到 12），窗口没到
    assert mn.push_room(T, 2, False) == 0 and mn.burst_need(T, 2, False) == 14 and mn.burst_need(T, 9, False) == 13
    assert mn.push_room(dict(T, meltdownLevel=7), 0, False) is None and mn.push_room(T, 0, True) is None      # 只管 L8、午夜前
    assert mn.burst_need(dict(T, meltdownGauge=9), 0, False) is None          # 还没进窗口：照常派
    assert mn.burst_need(T, 0, True) is None and mn.burst_need(dict(T, meltdownLevel=9), 0, False) is None
    assert mn.burst_need(dict(T, coreSuppression="NONE"), 0, False) is None
    assert mn.burst_go(17, 16, 0) and not mn.burst_go(16, 16, 10) and mn.burst_go(16, 16, mn.BURST_SPARE_WAIT) and mn.burst_go(5, 16, mn.BURST_WAIT) and not mn.burst_go(0, 16, 999)
    # 绿色午夜：L9 还差 > 4 次（扣路上的）且有额度 -> 重开；齐射成了（路上 13 人）不重开；其他颜色不重开
    L9 = dict(T, meltdownLevel=9, meltdownGauge=0)
    assert "绿色午夜" in mn.green_restart("Machine", L9, 2, True)
    assert mn.green_restart("Machine", L9, 13, True) is None and mn.green_restart("Machine", L9, 2, False) is None
    assert mn.green_restart("Bug", L9, 0, True) is None and mn.green_restart("Machine", dict(L9, meltdownGauge=9), 0, True) is None
    # 提法列特核心：暂停/调速按钮被锁，不进回合式
    assert realtime.time_locked({"coreSuppression": "TIPERERTH1"}) and not realtime.time_locked({"coreSuppression": "NONE"})
    hl = realtime.HybridLoop.__new__(realtime.HybridLoop)
    assert not hl.stepping({"hostiles": [green], "coreSuppression": "TIPERERTH1"})
    assert hl.stepping({"hostiles": [green], "coreSuppression": "NONE"})
    # 插件报 pauseLocked（比纳 P3、第 48 天、终末鸟）：不进回合式；一步推进到一半被锁，马上不等
    lock = {"hostiles": [green], "coreSuppression": "KETHER", "pauseLocked": "pause button is locked by the game"}
    assert realtime.time_locked(lock) and not hl.stepping(lock)

    class LockC:
        n = 0

        def call(self, cmd, **kw):
            if cmd == "batch":
                return [{"ok": True} for _ in kw["cmds"]]
            self.n += 1
            return dict(lock, gameState="PLAYING")
    lc = LockC()
    hl = realtime.HybridLoop(lc, log=lambda *_: None)
    hl.last_state = {"hostiles": [green], "coreSuppression": "BINAH"}
    hl.execute([])
    assert hl.steps == 1 and lc.n == 1



def test_run6_blue_star_low_temperance():
    """碧蓝新星 O-03-93（100058）：出逃后同一 passage 里自律 ≤2 且谨慎 ≤3 的人即死（BlueStar.CheckNearWorkerEncounting）；
    日常不做、熔毁只派 B≥4 且自律数值 ≥78 的人；镇压只派自律 III 以上（第 37 天前核实：Geburah 15 的三名慢工已长到 B3/B3/B4）。"""
    kb = knowledge
    r = kb.rule(100058)
    weak = A(1, lvl=4, R=3, W=3, B=2, P=3, sef="BINAH")
    ok = A(2, lvl=5, R=5, W=5, B=5, P=5, sef="BINAH")
    assert r.get("no_work") and not kb.meets(weak, r["min_level"]) and kb.meets(ok, r["min_level"])
    assert not kb.can_suppress(weak, 100058) and kb.can_suppress(ok, 100058)
    assert kb.export()["suppress"]["100058"]["minLevel"] == {"B": 3}       # 插件 agent.suppress 同样拒绝
    sef = {"p1": "BINAH"}
    team = [A(i, lvl=5, R=5, W=5, B=5, P=5, sef="BINAH", passage="p1") for i in range(10, 13)]
    star = {"id": 99, "kind": "creature", "metaId": 100058, "risk": "ALEPH", "passage": "p1", "hp": 2200}
    weak["passage"] = "p1"
    armor = {a["id"]: 4 for a in team + [weak]}
    ids = workday.fighters_for(star, team + [weak], armor, set(), sef)
    assert 1 not in ids and set(ids) == {10, 11, 12}, ids



def test_run6_meltdown_stale_handler():
    """第 37 天第 1 次：梅森（耶索德）被派去提法列特 2 处理阴的熔毁，60 秒没开工，阴出逃。
    剩余 ≤15 秒、没人在工作、原处理人走不到的熔毁改派给走得到的人。"""
    from lobotomy_ctl import realtime
    sef = {"pY": "YESOD", "pT": "TIPERERTH2"}
    far = A(3, lvl=5, R=5, W=5, B=5, P=5, sef="YESOD", passage="pY", state="MOVE", target=22)
    near = A(7, lvl=5, R=5, W=5, B=5, P=5, sef="TIPERERTH2", passage="pT")
    yin = {"id": 22, "metaId": 100104, "risk": "WAW", "sefira": "TIPERERTH2", "qliphoth": 2, "qliphothMax": 2}
    s = {"meltdowns": [{"creature": 22, "handledBy": 3, "secondsLeft": 12.0}], "agents": [far, near], "creatures": [yin]}
    st = realtime.stale_handlers(s, sef)
    assert [r["creature"] for r in st] == [22] and st[0]["agent"] == 3, st
    # 还早、或已经在工作、或原处理人就在同部门：不改派
    assert realtime.stale_handlers({**s, "meltdowns": [{"creature": 22, "handledBy": 3, "secondsLeft": 30.0}]}, sef) == []
    assert realtime.stale_handlers({**s, "creatures": [dict(yin, working={"agent": 3})]}, sef) == []
    assert realtime.stale_handlers({**s, "agents": [dict(far, passage="pT"), near]}, sef) == []

    class FC:
        def call(self, cmd, **a):
            return {"7": {"22": {"R": 0.5, "W": 0.8, "B": 0.6, "P": 0.6}}, "3": {"22": {"W": 0.8}}}
    realtime.RESCUED.clear()
    acts = handle_meltdowns(FC(), s, sef_of_passage=sef)
    assert acts and acts[0][1]["agent"] == 7 and acts[0][1]["creature"] == 22, acts
    assert realtime.RESCUED and realtime.RESCUED[0]["creature"] == 22
    realtime.RESCUED.clear()
    realtime.LAST_PICKS.clear()



def test_run6_tiphereth_keepers():
    """提法列特核心日：提法列特 1/2 没有本部门员工，留守 2 名（提法列特 2 有阴、碧蓝新星）/ 1 名，能处理碧蓝新星（W5 B5）的人。"""
    ags = [A(1, lvl=5, R=5, W=5, B=5, P=5, sef="YESOD"), A(2, lvl=5, R=5, W=5, B=5, P=4, sef="HOD"),
           A(3, lvl=5, R=5, W=4, B=5, P=5, sef="HOD"), A(4, lvl=4, R=4, W=4, B=4, P=3, sef="MALKUT"),
           A(5, lvl=5, R=5, W=5, B=5, P=5, sef="NETZACH")]
    crs = [{"id": 21, "metaId": 100058, "sefira": "TIPERERTH2"}, {"id": 22, "metaId": 100104, "sefira": "TIPERERTH2"},
           {"id": 17, "metaId": 100003, "sefira": "TIPERERTH1"}, {"id": 18, "metaId": 100050, "sefira": "TIPERERTH1"},
           {"id": 20, "metaId": 300005, "sefira": "TIPERERTH1", "isKit": True},
           {"id": 1, "metaId": 100009, "sefira": "YESOD"}]
    k = workday.melt_keepers(ags, crs)
    assert set(k) == {"TIPERERTH1", "TIPERERTH2"}, k
    assert k["TIPERERTH2"] == [1, 5] and k["TIPERERTH1"] == [2, 3], k   # 红舞鞋也是 meltdown_min_escape
    # 沿用活着的留守；死了换人
    k2 = workday.melt_keepers([dict(a, dead=True) if a["id"] == 1 else a for a in ags], crs, k)
    assert 5 in k2["TIPERERTH2"] and 1 not in k2["TIPERERTH2"] and len(k2["TIPERERTH2"]) == 2, k2
    # 出逃代价（escape_loss）高的部门先挑：提法列特 2 有碧蓝新星（8.0）、阴（6.0）
    from lobotomy_ctl import knowledge as kb
    assert workday.keeper_stakes([c for c in crs if c["sefira"] == "TIPERERTH2"])[0] == kb.rule(100058)["escape_loss"]
    assert workday.keeper_stakes([c for c in crs if c["sefira"] == "TIPERERTH2"]) > \
        workday.keeper_stakes([c for c in crs if c["sefira"] == "TIPERERTH1"])
    assert workday.keeper_stakes([{"metaId": 100009}]) == (0.0, 0.0, 0)
    # 各部门都有（能处理 703 ALEPH 的）人：不留守
    q = A(10, lvl=5, R=5, W=5, B=5, P=5, sef="TIPERERTH2", stats={"R": 90, "W": 90, "B": 90, "P": 90})
    assert workday.melt_keepers(ags + [A(9, sef="TIPERERTH1"), q], crs) == {}



def test_run8_knight_of_despair_untouched():
    """第 8 周目第 28 天兜底收进绝望骑士：出逃只来自"优"的祝福，熔毁超时只扣能源 -> 日常、熔毁都不派人。"""
    import lobotomy_ctl.realtime as rt
    from lobotomy_ctl import knowledge as kb
    assert kb.rule(100048).get("no_work") and kb.rule(100048).get("no_meltdown")
    kn = {"id": 27, "metaId": 100048, "risk": "WAW", "sefira": "GEBURAH", "qliphoth": 0, "qliphothMax": 0, "workable": True}
    ok = {"id": 8, "metaId": 100009, "risk": "TETH", "sefira": "GEBURAH", "qliphoth": 2, "qliphothMax": 2, "workable": True}
    ag = [A(1, lvl=5, R=5, W=5, B=5, P=5, sef="GEBURAH"), A(2, lvl=5, R=5, W=5, B=5, P=5, sef="GEBURAH")]

    class FC:
        def call(self, cmd, **a):
            return {str(i): {str(c): {"R": 0.7, "W": 0.7, "B": 0.7, "P": 0.7} for c in (8, 27)} for i in (1, 2)}
    s = {"meltdowns": [{"creature": 27, "handledBy": None, "secondsLeft": 60}, {"creature": 8, "handledBy": None, "secondsLeft": 60}],
         "agents": ag, "creatures": [kn, ok]}
    assert [a[1]["creature"] for a in handle_meltdowns(FC(), s) if a[0] == "agent.work"] == [8]


def test_run8_melt_keepers_unqualified_home():
    """第 8 周目第 23 天：提法列特 2 有员工但全是 L4，CENSORED（只派 L5）/碧蓝新星（W5 B5）没人能处理 -> 也要留守；有合格的本部门员工就不留。"""
    l4 = [A(26, lvl=4, R=3, W=4, B=3, P=3, sef="TIPERERTH2"), A(27, lvl=4, R=4, W=3, B=3, P=3, sef="TIPERERTH2")]
    st = {"R": 90, "W": 90, "B": 90, "P": 70}
    strong = [A(1, lvl=5, R=5, W=5, B=5, P=5, sef="MALKUT", stats=dict(st)), A(6, lvl=5, R=5, W=5, B=5, P=4, sef="YESOD", stats=dict(st))]
    crs = [{"id": 21, "metaId": 100056, "sefira": "TIPERERTH2"}, {"id": 22, "metaId": 100058, "sefira": "TIPERERTH2"}]
    assert workday.melt_keepers(l4 + strong, crs) == {"TIPERERTH2": [1, 6]}
    # 没有 703 的 ALEPH：有本部门员工就不留守
    assert workday.melt_keepers(l4 + strong, [{"id": 1, "metaId": 100009, "sefira": "TIPERERTH2"}]) == {}
    # CENSORED 所在部门总要留守（第 31 天），本部门合格的人优先；只有碧蓝新星、本部门有合格的人：不留守
    home = A(9, lvl=5, R=5, W=5, B=5, P=5, sef="TIPERERTH2", stats=dict(st))
    assert workday.melt_keepers(l4 + strong + [home], crs) == {"TIPERERTH2": [9, 1]}
    assert workday.melt_keepers(l4 + strong + [home], crs[1:]) == {}


def test_run8_censored_anchors():
    """第 8 周目第 31 天第 1 次：能做 CENSORED 熔毁的只有黑抗护甲 + 高精神的人。留守按做不做得完挑，部署把 B0.4 的护甲配给精神上限最高的人并分到它的部门。"""
    from lobotomy_ctl.play import workvalue as wv
    st = {"R": 90, "W": 90, "B": 90, "P": 90}

    def p5(i, sp, b, sef):
        return A(i, lvl=5, R=5, W=5, B=5, P=5, sef=sef, stats=dict(st), maxSp=sp, sp=sp, maxHp=100, hp=100,
                 combat={"defense": {"R": 0.8, "W": 0.8, "B": b, "P": 1.5}, "defenseLevel": 4})
    he, nova, eye = p5(27, 96, 0.8, "TIPERERTH2"), p5(18, 127, 0.4, "NETZACH"), p5(2, 128, 0.4, "MALKUT")
    assert wv.horror_heavy(100056) and not wv.horror_heavy(100058)
    assert not wv.melt_fit(he, 100056) and wv.melt_fit(nova, 100056) and wv.melt_fit(eye, 100056)
    crs = [{"id": 21, "metaId": 100056, "sefira": "TIPERERTH2"}, {"id": 22, "metaId": 100058, "sefira": "TIPERERTH2"}]
    assert set(workday.melt_keepers([he, nova, eye], crs)["TIPERERTH2"]) == {2, 18}
    inv = [{"instanceId": 1, "id": 300058, "type": "ARMOR", "grade": "5", "owner": None, "requires": {"level": 5, "W": 5, "B": 5}},
           {"instanceId": 2, "id": 300047, "type": "ARMOR", "grade": "4", "owner": None, "requires": {"level": 2, "B": 2}}]
    assert prepare.horror_anchors([he, nova, eye], inv, crs) == {2: (1, "TIPERERTH2")}    # 沉醉 B0.8 不算
    assert prepare.horror_anchors([he, nova, eye], inv, crs[1:]) == {}
    # 能源没满、不是今天要放的目标：出来就重开；703 目标 / 能源满了不算
    h = [{"kind": "creature", "metaId": 100056, "name": "C", "passage": "group@53"}]
    assert workday.restart_if_out(h) == "C"
    assert workday.restart_if_out(h, quota_met=True) is None and workday.restart_if_out(h, targets={100056}) is None


def test_run6_clown_guard_high_escape_loss():
    """第 37 天第 2 次：猩红黎明的小丑把提法列特 2 的阴（escape_loss 6）计数器降到 0。它所在部门的小丑先派人。"""
    hs = [{"id": 1, "kind": "ordeal", "ordealType": "CircusDawn", "passage": "py"},
          {"id": 2, "kind": "ordeal", "ordealType": "CircusDawn", "passage": "pt"}]
    crs = [{"id": 22, "metaId": 100104, "sefira": "TIPERERTH2", "qliphoth": 2}]
    assert [h["id"] for h in workday.fight_order(hs, crs, {"py": "YESOD", "pt": "TIPERERTH2"})] == [2, 1]
    # 阴出来就重开
    assert workday.restart_if_out([{"kind": "creature", "metaId": 100104, "name": "阴", "passage": "group@53"}]) == "阴"
    assert workday.restart_if_out([{"kind": "creature", "metaId": 100104, "name": "阴", "passage": "T2-way@creature"}]) is None
    # 月光女神（escape_loss 2）不算
    assert [h["id"] for h in workday.fight_order(hs, [{"id": 23, "metaId": 100065, "sefira": "TIPERERTH2", "qliphoth": 3}],
                                                  {"py": "YESOD", "pt": "TIPERERTH2"})] == [1, 2]


def test_run6_amber_dusk_core_push():
    """第 38 天源码核实：琥珀黄昏只在横向走廊（BugDusk.cs:464-483），收容室安全；核心日按估计死亡决定推熔毁还是重开。"""
    from lobotomy_ctl.play import dusk
    # 同走廊概率：9 条虫、40 条走廊约一半；没有虫为 0
    assert 0.45 < dusk.share_prob(9, 40) < 0.55 and dusk.share_prob(0, 40) == 0.0
    waw = {"defenseLevel": 4, "defense": {"R": 0.5, "W": 0.8, "B": 0.8, "P": 1.5}}
    teth = {"defenseLevel": 2, "defense": {"R": 1.2, "W": 1.2, "B": 1.2, "P": 2.0}}
    strong = A(1, lvl=5, hp=120, maxHp=120, combat=waw, passage="group@3")
    weak = A(2, lvl=5, hp=100, maxHp=100, combat=teth, passage="group@3")
    # WAW 护甲 R0.5：一击 30，挨 2 下也死不了；TETH 护甲 R1.2、低 2 级 ×1.2：一击 86，挨 2 下就死
    assert dusk.hit_damage(strong) == 30.0 and dusk.walk_death_prob(strong, 9, 40) == 0.0
    assert abs(dusk.hit_damage(weak) - 86.4) < 1e-6 and 0.05 < dusk.walk_death_prob(weak, 9, 40) < 0.15
    # 已在收容室里的人不用穿走廊
    inroom = dict(weak, id=3, passage="T-right-way4@creature")
    assert [a["id"] for a in dusk.crossers([strong, weak, inroom])] == [1, 2]
    est = dusk.amber_push_estimate([strong, weak, inroom], 9, 40, 7)
    assert dusk.amber_push_ok(est) and est > 0
    # 30 个 TETH 护甲的人都在主房间：估计超过 3 -> 重开
    many = [dict(weak, id=10 + i) for i in range(30)]
    assert not dusk.amber_push_ok(dusk.amber_push_estimate(many, 9, 40, 6))
    # 待命：在收容室的原地设；主房间的去本部门收容室，先去没人待命、知道异想体的
    iso = {"MALKUT": ["m1@creature", "m2@creature"]}
    idle_main = A(4, passage="group@1")
    in_room = A(5, passage="m1@creature")
    moves = dusk.park_moves([idle_main, in_room], iso, {"group@1": "MALKUT"}, {}, {"m1@creature": 7, "m2@creature": 8}, set())
    assert moves == [(4, "m2@creature"), (5, "m1@creature")], moves
    assert dusk.park_moves([in_room], iso, {}, {5: "m1@creature"}, {}, set()) == []
    # 只派人已在收容室里的工作（pick_work local）
    crs = [{"id": 7, "metaId": 100009, "risk": "ZAYIN", "workable": True, "qliphothMax": 0, "qliphoth": 0, "sefira": "MALKUT"},
           {"id": 8, "metaId": 100009, "risk": "ZAYIN", "workable": True, "qliphothMax": 0, "qliphoth": 0, "sefira": "MALKUT"}]
    ag = [A(5, hp=45, maxHp=45, sp=45, maxSp=45, combat=CB, passage="m1@creature"),
          A(6, hp=45, maxHp=45, sp=45, maxSp=45, combat=CB, passage="group@1")]
    M = {"5": {"7": {"B": 0.75}, "8": {"B": 0.9}}, "6": {"7": {"B": 0.75}, "8": {"B": 0.75}}}
    kw = dict(need_pe=set(), over={}, taken=set(), worked_level={}, meltdown_level=1, locked={})
    assert [(j[0], j[1]) for j in workday.pick_work(ag, crs, M, local={7: "m1@creature", 8: "m2@creature"}, **kw)] == [(5, 7)]
    assert len(workday.pick_work(ag, crs, M, **kw)) == 2
    # 琥珀黄昏、琥珀黎明不打；别的考验照打
    assert dusk.amber_family({"kind": "ordeal", "ordealType": "BugDusk"}) and \
        not dusk.amber_family({"kind": "ordeal", "ordealType": "CircusDusk"})


def _map_sof():
    """真实地图的 passage -> 部门（mapgraph.json 的 group@N 全当开放）+ 提法列特 2 的四个收容室。"""
    from lobotomy_ctl import realtime as rt
    _, _, passages, _ = rt.map_graph()
    sef = {"Tiphereth2": "TIPERERTH2", "Tiphereth1": "TIPERERTH1", "tiphereth2": "TIPERERTH2", "tiphereth1": "TIPERERTH1",
           "tessod": "YESOD", "geburah": "GEBURAH", "chesed": "CHESED", "malkuth": "MALKUT"}
    sof = {}
    for g, ids in passages.items():
        sof[g] = next((v for k, v in sef.items() if any(k in i for i in ids)), "OTHER")
    for r in ("Tiphereth2-left-way2", "Tiphereth2-left-way5", "Tiphereth2-right-way3", "Tiphereth2-right-way6"):
        sof[r + "@creature"] = "TIPERERTH2"
    return sof


def test_run6_map_travel():
    """第 37/38 天：阴（提法列特 2 左走廊）的熔毁两次派了耶索德的人，旧模型"相邻 1 跳 32 秒"，实际要横穿提法列特 1/2 的主房间和部门
    四段（约 160 格），60 秒到不了。按 mapgraph.json 的最短路算：耶索德 ≈ 50 秒，提法列特 2 部门右端 ≈ 16 秒，赫塞德 ≈ 11 秒。
    实测：L5 从提法列特 2 右侧收容室走到左走廊 16 秒（估 20 秒）。"""
    from lobotomy_ctl import realtime as rt
    sof = _map_sof()
    yin = {"id": 22, "metaId": 100104, "risk": "WAW", "sefira": "TIPERERTH2", "qliphoth": 2, "qliphothMax": 2}
    rt.ROOM_OF.clear()
    rt.ROOM_OF[22] = "Tiphereth2-left-way2@creature"
    yes = rt.travel_s({"passage": "group@35", "x": 0}, yin, sof)
    t2 = rt.travel_s({"passage": "group@52", "x": 20}, yin, sof)
    ch = rt.travel_s({"passage": "group@62", "x": -62}, yin, sof)
    room = rt.travel_s({"passage": "Tiphereth2-right-way3@creature", "x": 30}, yin, sof)
    assert 45 < yes < 60 and 12 < t2 < 20 and ch < 15 and 16 <= room <= 24, (yes, t2, ch, room)
    assert rt.dept_hops("YESOD", "TIPERERTH2") == 1     # 旧模型只给 32 秒
    assert not rt.reachable({"passage": "group@35", "x": 0}, yin, 52.2, sof)   # 第 38 天第 4 次派工时剩 ~55 秒
    # 收容室没见过：取本部门最远的收容室（宁可偏保守）
    rt.ROOM_OF.clear()
    assert rt.travel_s({"passage": "group@35", "x": 0}, yin, sof) >= yes
    # 认不出的位置（单元检查里的假 passage）照旧按部门跳数
    assert rt.travel_s({"passage": "pY", "sefira": "YESOD"}, yin, {"pY": "YESOD"}) == rt.TRAVEL_BASE + rt.TRAVEL_HOP
    # 阴的熔毁（meltdown_min_escape）：损失相同时赫塞德的人先于耶索德的人
    rt.ROOM_OF[22] = "Tiphereth2-left-way2@creature"
    st = {"R": 90, "W": 90, "B": 90, "P": 90}
    ya = A(4, lvl=5, R=5, W=5, B=5, P=5, sef="YESOD", combat=CB, passage="group@35", x=0, stats=dict(st))
    ca = A(9, lvl=5, R=5, W=5, B=5, P=5, sef="CHESED", combat=CB, passage="group@62", x=-62, stats=dict(st))
    M = {"4": {"22": {"R": 0.6, "W": 0.8, "B": 0.6, "P": 0.6}}, "9": {"22": {"R": 0.6, "W": 0.77, "B": 0.6, "P": 0.6}}}
    assert rt.min_escape_pick(yin, [ya, ca], M, sef_of_passage=sof)["agent"] == 9
    rt.ROOM_OF.clear()


def test_run6_stuck_manage_handler():
    """处理人领了工作（MANAGE）在路上：8 秒没走近 = 卡住，work.cancel 再改派；剩余路程比倒计时长且有人更快 = 赶不到，同样换人；
    没人更快就不换（换了更糟）。被取消的人 30 秒内不再派熔毁。"""
    from lobotomy_ctl import realtime as rt
    sof = _map_sof()
    yin = {"id": 22, "metaId": 100104, "risk": "WAW", "sefira": "TIPERERTH2", "qliphoth": 2, "qliphothMax": 2}
    rt.ROOM_OF.clear()
    rt.ROOM_OF[22] = "Tiphereth2-left-way2@creature"
    rt.HANDLER_TRACK.clear()
    rt.CANCELLED_AT.clear()
    st = {"R": 90, "W": 90, "B": 90, "P": 90}
    walker = A(4, lvl=5, R=5, W=5, B=5, P=5, sef="YESOD", combat=CB, passage="group@52", x=-10, state="MANAGE", target=22,
               stats=dict(st))
    spare = A(9, lvl=5, R=5, W=5, B=5, P=5, sef="CHESED", combat=CB, passage="group@62", x=-62, stats=dict(st))

    def S(t, left, w=walker):
        return {"playTime": t, "meltdowns": [{"creature": 22, "handledBy": 4, "secondsLeft": left, "counter": "2/2"}],
                "agents": [w, spare], "creatures": [yin]}
    # 在走、来得及：不动
    assert rt.stale_handlers(S(100, 50), sof) == []
    assert rt.stale_handlers(S(104, 46, dict(walker, x=-14)), sof) == []      # 走近了
    # 原地 8 秒没走近 -> 卡住
    r = rt.stale_handlers(S(112.5, 37.5, dict(walker, x=-14)), sof)
    assert r and r[0]["kind"] == "stuck" and r[0]["cancel"], r

    class FC:
        def call(self, cmd, **a):
            return {"9": {"22": {"R": 0.6, "W": 0.8, "B": 0.6, "P": 0.6}}}
    rt.HANDLER_TRACK.clear()
    rt.stale_handlers(S(100, 50), sof)
    acts = handle_meltdowns(FC(), S(110, 40), sef_of_passage=sof)
    assert acts[0] == ("work.cancel", {"agent": 4}) and acts[1][0] == "agent.work" and acts[1][1]["agent"] == 9, acts
    assert 4 in rt.CANCELLED_AT
    # 被取消的人回到 IDLE 也不再派这次熔毁
    s2 = {"playTime": 112, "meltdowns": [{"creature": 22, "handledBy": None, "secondsLeft": 38}],
          "agents": [dict(walker, state="IDLE", target=None), dict(spare, state="MANAGE")], "creatures": [yin]}
    assert handle_meltdowns(FC(), s2, sef_of_passage=sof) == []
    rt.CANCELLED_AT.clear()
    rt.HANDLER_TRACK.clear()
    # 赶不到：耶索德部门里刚出发（~50 秒），只剩 30 秒；赫塞德的人 ~11 秒 -> 换
    far = dict(walker, passage="group@35", x=0)
    locked = dict(S(200, 30, far), workCancelable=False)
    assert handle_meltdowns(FC(), locked, sef_of_passage=sof) == []
    assert not rt.CANCELLED_AT and not rt.HANDLER_TRACK
    locked["meltdowns"][0]["handledBy"] = None
    assert handle_meltdowns(FC(), locked, sef_of_passage=sof)[0][0] == "agent.work"
    r = rt.stale_handlers(S(200, 30, far), sof)
    assert r and r[0]["kind"] == "late", r
    # 收容室没见过（按本部门最远的估）：不判赶不到，只判卡住（第 38 天 t=413–460 碧蓝新星连换 5 人、最后超时出逃）
    rt.HANDLER_TRACK.clear()
    rt.ROOM_OF.clear()
    assert rt.stale_handlers(S(200, 30, far), sof) == []
    rt.ROOM_OF[22] = "Tiphereth2-left-way2@creature"
    rt.HANDLER_TRACK.clear()
    rt.HANDLER_TRACK.clear()
    acts = handle_meltdowns(FC(), S(200, 30, far), sef_of_passage=sof)
    assert acts[0] == ("work.cancel", {"agent": 4}) and acts[1][1]["agent"] == 9, acts
    # 换上的人也赶不到：不换（只剩 12 秒，赫塞德 ~11 秒 + 2 秒余量）
    rt.HANDLER_TRACK.clear()
    rt.CANCELLED_AT.clear()
    assert handle_meltdowns(FC(), S(201, 12, far), sef_of_passage=sof) == []
    # 没有更快的人：不换
    rt.HANDLER_TRACK.clear()
    rt.CANCELLED_AT.clear()
    s3 = S(300, 30, far)
    s3["agents"] = [far, dict(spare, passage="group@1", x=0)]       # 马库特：更远
    assert handle_meltdowns(FC(), s3, sef_of_passage=sof) == []
    # 已经在收容室里工作：不管
    rt.HANDLER_TRACK.clear()
    assert rt.stale_handlers({**S(400, 10), "creatures": [dict(yin, working={"agent": 4})]}, sof) == []
    rt.HANDLER_TRACK.clear()
    rt.CANCELLED_AT.clear()
    rt.ROOM_OF.clear()
    rt.RESCUED.clear()
    rt.LAST_PICKS.clear()


def test_run6_yin_yang_no_suppress():
    """第 38 天第 4 次：按打法去打阴、阳，死 19 名 L5。阴黑伤免疫、打倒 30 秒复活后往合体点走；阳把伤害按白伤反弹。都不打。"""
    sef = {"p1": "TIPERERTH1"}
    team = [A(i, lvl=5, R=5, W=5, B=5, P=5, sef="TIPERERTH1", passage="p1", combat=CB) for i in range(10, 15)]
    armor = {a["id"]: 4 for a in team}
    for meta in (100104, 300109):
        assert knowledge.rule(meta).get("no_suppress")
        h = {"id": 22, "kind": "creature", "metaId": meta, "risk": "WAW", "passage": "p1", "hp": 600}
        assert workday.fighters_for(h, team, armor, set(), sef) == []
        assert knowledge.export()["suppress"][str(meta)]["never"]


def test_run6_core_fallback():
    """核心日重开次数用完：最后一次自动不开核心、按普通日打（prepare.core_fallback）；普通日、还有重开次数时不管。"""
    assert prepare.core_fallback(39, ("TIPERERTH1",), 3).startswith("day 39: 3 restarts used")
    assert prepare.core_fallback(39, ("TIPERERTH1",), 2) is None
    assert prepare.core_fallback(41, (), 3) is None


def test_run7_schedule_703_704():
    """第 7 周目：703 第 26 天起每天挂着，704 第 30 天起 mission_cap 9；704 还没领（remain，703 没过）时按 overtime_cap 6 打。"""
    assert schedule.ACTIVE_RUN == 7 and schedule.validate(7) == [], schedule.validate(7)
    ds = schedule.days(7)
    assert all(703 in ds[n].makeup for n in range(26, 46)) and not any(703 in ds[n].makeup for n in range(1, 26))
    d30 = ds[30]
    assert d30.mission == 704 and d30.mission_cap == 9 and d30.overtime_cap == 6 and not d30.cores
    remain = [{"id": 704, "state": "remain"}]
    prog = [{"id": 704, "state": "inProgress"}]
    assert not schedule.mission_open(d30, remain) and schedule.effective_cap(d30, schedule.mission_open(d30, remain)) == 6
    assert schedule.mission_open(d30, prog) and schedule.effective_cap(d30, True) == 9
    assert ds[37].cores == ("CHESED", "TIPERERTH1", "GEBURAH") and ds[37].core_required and ds[37].mission == 704
    assert ds[42].cores[-1] == "CHOKHMAH" and not ds[41].cores and ds[36].expand == ("CHOKHMAH",)
    assert [n for n in ds if ds[n].aleph_hunt][:2] == [18, 23] and schedule.aleph_targets()["fromDay"] == 18
    j = schedule.plan_json(7)
    assert j["run"] == 7 and j["days"]["30"]["missionCap"] == 9 and j["standingMissions"] == []
    md = schedule.markdown(7)
    assert "9（704 未完成时）/ 6" in md and "开第 8 周目" in md


def test_run7_703_targets_and_teams():
    """703：只数 ALEPH；沉默乐团先放、能源达标后不再放（early_only）；碧蓝新星要全设施精神 ≥80%；CENSORED 只给 L5。"""
    from lobotomy_ctl.play import hod10
    crs = [{"id": 1, "metaId": 100056, "risk": "ALEPH"}, {"id": 2, "metaId": 100058, "risk": "ALEPH"},
           {"id": 3, "metaId": 100019, "risk": "ALEPH"}, {"id": 4, "metaId": 100055, "risk": "WAW"}]
    assert [x["id"] for x in hod10.targets(crs, set(), 703)] == [3, 2, 1]
    assert [x["id"] for x in hod10.targets(crs, set(), 703, quota_reached=True)] == [2, 1]
    assert [x["id"] for x in hod10.targets(crs, set(), 15)] == [4]
    assert [x["id"] for x in hod10.early_targets(hod10.targets(crs, set(), 703))] == [3]
    ms = [{"id": 703, "state": "inProgress", "success": {"current": 0, "goal": 3}}]
    assert hod10.pick_mission(ms, (704, 703), crs, day_mission=704) == 703
    assert hod10.pick_mission(ms, (704, 703), crs[:2] + crs[3:], day_mission=704) is None     # 只有两种：不开打
    # 击杀队：碧蓝新星按苍/黑武器挑；普通队（沉默乐团/CENSORED）L5、按伤害类型轮流挑，可以和碧蓝新星队重叠
    def ag(i, t, lvl=5):
        return A(i, lvl=lvl, R=5, W=5, B=5, P=5, combat={"weaponDmg": [f"{t} 10-12"], "weaponRange": 2, "attackLevel": 4})
    agents = [ag(i, t) for i, t in enumerate("PPPBBBWWWRRR", start=1)] + [ag(20, "P", lvl=4)]
    armor = {a["id"]: 4 for a in agents}
    special, plain = hod10.teams(agents, armor, {100019, 100058, 100056}, shared=True)
    assert set(special) == {100058, 100019, 100056} and len(special[100058]) == 12        # team_size 12：苍/黑在前，白/红（对它 0.2/0.4）补位
    assert all(next(a for a in agents if a["id"] == i)["combat"]["weaponDmg"][0][0] in "PB" for i in special[100058][:6])
    assert plain == special[100056] and len(plain) == 10 and 20 not in plain and set(special[100058]) & set(plain)
    kinds = lambda ids: [hod10.weapon_type(next(a for a in agents if a["id"] == i)) for i in ids]
    assert kinds(special[100019][:9]) == ["P"] * 3 + ["B"] * 3 + ["W"] * 3 and "R" not in kinds(special[100019])     # 乐章 1–3
    assert kinds(plain[:3]) == ["P"] * 3 and "B" not in kinds(plain[:9])      # CENSORED 黑 0.4 排最后
    tank = dict(ag(30, "R"), maxHp=200)
    tank["R"] = 6
    s3, _ = hod10.teams(agents + [tank], {**armor, 30: 4}, {100019, 100058, 100056}, shared=True)
    assert 30 not in s3[100056]                # 放它的人（tank）不占击杀队名额
    low = [dict(a, sp=50) if a["id"] == 20 else a for a in agents]
    assert hod10.facility_ready(agents, 100058) and not hod10.facility_ready(low, 100058) and hod10.facility_ready(low, 100056)


def test_run7_aleph_rules():
    """CENSORED：L≤4 进门恐慌 -> 只给 L5 做/镇压，压迫（工作 4）是 V 轮盘；沉默乐团优、差都掉；阴改 never。"""
    l4 = A(1, lvl=4, R=5, W=5, B=5, P=5)
    l5 = A(2, lvl=5, R=5, W=5, B=5, P=5)
    assert not knowledge.agent_allowed(l4, 100056) and knowledge.agent_allowed(l5, 100056)
    assert not knowledge.can_suppress(l4, 100056) and knowledge.can_suppress(l5, 100056)
    assert knowledge.allowed_works(l5, 100056) == {"R", "W", "B"}
    assert knowledge.rule(100019)["counter"] == {"GOOD": 1.0, "BAD": 1.0} and not knowledge.rule(100019).get("no_work")
    assert knowledge.rule(100058)["no_work"] and not knowledge.rule(100056).get("no_work")
    xr = knowledge.extract_risk
    assert xr.tier(100104) == xr.NEVER and not xr.allowed(100104, 45)
    assert knowledge.export()["extract"]["100104"]["level"] == "force"
    for m in (100019, 100056, 100058):
        assert xr.allowed(m, 18) and not xr.allowed(m, 17)


def test_run7_aleph_daily_pe():
    """第 7 周目：CENSORED、沉默乐团日常只做算过安全的工作攒 PE（work_drop 比默认严、计数器 1 不做；CENSORED 恐慌也掉），
    E.G.O 没买满时加 pe_priority（不当 WAW 护甲来源，照常一个熔毁等级只做一次）；碧蓝新星日常不做。"""
    from lobotomy_ctl.play import workvalue as wv
    l5 = A(2, lvl=5, R=5, W=5, B=5, P=5)
    cen = {"id": 7, "metaId": 100056, "risk": "ALEPH", "qliphoth": 2, "qliphothMax": 2}
    ev = {"death": 0.0, "panic": 0.0, "drop": 0.15}
    assert wv.acceptable(ev, l5, cen) and wv.acceptable(dict(ev, drop=0.15), l5, {"id": 1, "metaId": 100009, "qliphothMax": 2, "qliphoth": 2}) is None
    assert wv.acceptable(dict(ev, drop=0.08), l5, cen) is None
    assert wv.acceptable(dict(ev, drop=0.01), l5, dict(cen, qliphoth=1))
    # 恐慌并进掉计数器（CENSORED 精神 ≤0 −1）
    r = knowledge.rule(100056)
    e1 = wv.evaluate(l5, cen, "R", 0.5, r)
    e2 = wv.evaluate(l5, cen, "R", 0.5, {k: v for k, v in r.items() if k != "panic_drops"})
    assert e1["drop"] >= e2["drop"] and (e1["panic"] == 0 or e1["drop"] > e2["drop"])
    need = wv.ego_need([100056, 100019, 100058], {})
    assert need[100056] == 3.0 and need[100019] == 3.0 and 100058 not in need
    assert not wv.armor_farm(100056, need) and not wv.armor_farm(100019, need)


def test_run7_blue_star_facility_sp():
    """碧蓝新星在设施里时：日常工作做完后预期精神 < 70% 最大精神的不派（出逃后全设施白伤、恐慌即死）。"""
    star = {"id": 21, "metaId": 100058, "risk": "ALEPH"}
    teth = {"id": 8, "metaId": 100009, "risk": "TETH"}
    assert workday.facility_sp_floor([teth]) == 0 and workday.facility_sp_floor([teth, star]) == 0.7
    a = A(1, lvl=5, sp=100, maxSp=120)
    assert workday.sp_floor_reject({"spLeft": 0.9}, a, 0.7) is None       # 90/120 = 0.75
    assert workday.sp_floor_reject({"spLeft": 0.8}, a, 0.7)               # 80/120 = 0.67
    assert workday.sp_floor_reject({"spLeft": 0.1}, a, 0.0) is None


def test_run7_aleph_reroll():
    """703 收集日：候选里没有目标 ALEPH 就二次提取；有目标、不是收集日、703 已完成都不重抽。"""
    junk = [{"code": "O-04-66"}, {"code": "T-02-71"}, {"code": "F-01-87"}]
    hit = junk[:2] + [{"code": "O-03-93"}]
    assert story.aleph_reroll(junk, 23, False) and not story.aleph_reroll(hit, 23, False)
    assert not story.aleph_reroll(junk, 22, False) and not story.aleph_reroll(junk, 23, True)
    assert not story.aleph_reroll(junk, 13, False)
    tools = [{"code": "O-09-91", "metaId": 300091}, {"code": "O-09-95"}, {"code": "T-09-80"}]
    assert not story.aleph_reroll(tools, 24, False)       # 工具抽取不为 ALEPH 重抽（第 24 天）


def test_run7_big_bird_rule():
    """第 23 天兜底抽到大鸟：差 -1、优 +1、普通不掉（BigBird.OnReleaseWork），不用 UNKNOWN_COUNTER 的普通 50%。"""
    r = knowledge.rule(100008)
    assert r["counter"] == {"BAD": 1.0} and not r.get("counter_assumed") and r["meltdown_min_escape"]


def test_run7_fairy_lock_blocks_meltdown():
    """第 22、23 天：做完精灵盛宴（lock_after 45）的人被派去别处熔毁，被精灵吃掉。锁定期内不进熔毁候选。"""
    locked = {23: (5, 140.0), 14: (5, 90.0)}
    assert workday.melt_locked(locked, 100.0) == {23} and workday.melt_locked({}, 0) == set()
    assert knowledge.rule(100053)["lock_after"] >= 30


def test_run7_moving_handler_not_stuck():
    """第 29 天：处理人在走（passage/x 在变）但地图估计的剩余路程不降（9 -> 12 秒）被判卡住，连换 5 人，CENSORED 超时出逃。
    位置在变就不判卡住；原地不动 8 秒照旧判。"""
    from lobotomy_ctl import realtime as rt
    sof = _map_sof()
    cen = {"id": 27, "metaId": 100056, "risk": "ALEPH", "sefira": "GEBURAH", "qliphoth": 2, "qliphothMax": 2}
    rt.ROOM_OF.clear()
    rt.HANDLER_TRACK.clear()
    w = A(9, lvl=5, R=5, W=5, B=5, P=5, sef="NETZACH", combat=CB, passage="group@41", x=24.3, state="MANAGE", target=27)

    def S(t, left, **kw):
        return {"playTime": t, "meltdowns": [{"creature": 27, "handledBy": 9, "secondsLeft": left, "counter": "2/2"}],
                "agents": [dict(w, **kw)], "creatures": [cen]}
    assert rt.stale_handlers(S(260, 160), sof) == []
    # 走到别的 passage、估计没降：在走
    assert rt.stale_handlers(S(264, 156, passage="group@35", x=20.0), sof) == []
    assert rt.stale_handlers(S(269, 151, passage="group@35", x=12.5), sof) == []
    # 停在原地 8 秒以上：卡住
    r = rt.stale_handlers(S(278, 142, passage="group@35", x=12.5), sof)
    assert r and r[0]["kind"] == "stuck", r
    rt.HANDLER_TRACK.clear()
    rt.ROOM_OF.clear()


def test_run7_aleph_end_day_if_out():
    """703 的三只 ALEPH 平时出逃（熔毁超时、考验）：能源满就收工（end_day_if_out），703 当天由击杀队打（workday.stop 排除 HOD10 目标）。"""
    for m in (100019, 100058, 100056):
        assert knowledge.rule(m).get("end_day_if_out") and m in knowledge.HOD10, m
    h = {"kind": "creature", "metaId": 100056, "passage": "group@58", "name": "CENSORED"}
    assert workday.roamers([h]) == [h] and workday.roamers([dict(h, passage="Geburah-x@creature")]) == []


def test_run7_big_bird_rules():
    """大鸟（第 7 周目第 23 天兜底收进）：凑齐三只鸟的候选不收（终末鸟只在三只都在设施里时生成，LongBird.cs:110-128）；
    703 放下一只 ALEPH 前警报要回到 NORMAL（警报 LEVEL2 直接放大鸟出来，BigBird.OnFixedUpdate）。"""
    from lobotomy_ctl import extract_risk as xr
    from lobotomy_ctl.play import hod10
    assert not xr.completes_birds(100020, [100008])                 # 只有大鸟：惩戒鸟可以收
    assert xr.completes_birds(100035, [100008, 100020])             # 大鸟 + 惩戒鸟：审判鸟不收
    assert not xr.completes_birds(100035, [100020])                 # 没有大鸟
    team = {"n": 29, "l3": 29, "he_armor_l3": 29, "waw_armor_l4": 20, "facility": [100008, 100020]}
    x = {"index": 0, "metaId": 100035, "code": "O-02-62", "risk": "WAW", "observeLevel": 0}
    sc, why = story.score_candidate(x, 32, team, {})
    assert sc <= -1000 and "three birds" in why[0], why
    assert story.blocked(x, 32, team["facility"]) and not story.blocked(x, 32, [100008])
    y = {"index": 1, "metaId": 100021, "code": "O-01-12", "risk": "TETH", "extractRule": "force"}
    assert xr.fallback_pick([dict(x, extractRule="force"), y], 32, team["facility"]) is y
    tp = story.team_profile([], [], [{"metaId": 100008}, {"metaId": 100019}])
    assert tp["facility"] == [100008, 100019]
    # 警报门槛
    bb = {"id": 22, "metaId": 100008, "escaped": False}
    assert hod10.emergency_ok({"emergency": "NORMAL", "creatures": [bb]})
    assert not hod10.emergency_ok({"emergency": "LEVEL1", "creatures": [bb]})
    assert hod10.emergency_ok({"emergency": "LEVEL1", "creatures": [dict(bb, escaped=True)]})   # 已经在外：门槛没意义
    assert hod10.emergency_ok({"emergency": "LEVEL1", "creatures": [{"id": 1, "metaId": 100019}]})


def test_run7_big_bird_escape():
    """大鸟出逃（第 7 周目第 33 天被吃 4 人）：它所在部门的收容室不躲、不在工作也不在打它的人撤出那个部门；
    打它的人 HP 45% 就撤（HP ≤30% 在它 2.75 以内直接被吃）；一次派 8 人。"""
    bb = {"id": 22, "kind": "creature", "metaId": 100008, "risk": "WAW", "passage": "group@53", "hp": 1600}
    sof = {"group@53": "TIPERERTH2", "T2a@creature": "TIPERERTH2", "T1a@creature": "TIPERERTH1", "Ma@creature": "MALKUT"}
    assert workday.bird_sefiras([bb], sof) == {"TIPERERTH2"}
    assert workday.bird_sefiras([dict(bb, passage="T2a@creature")], sof) == set()      # 在收容室里：没出逃
    assert workday.bird_sefiras([dict(bb, metaId=100019)], sof) == set()
    iso = {"TIPERERTH2": ["T2a@creature"], "TIPERERTH1": ["T1a@creature"], "MALKUT": ["Ma@creature"]}
    a = A(26, lvl=5, sef="TIPERERTH2", passage="group@53")
    danger = workday.danger_sefiras([bb], sof)
    assert workday.safe_room(a, iso, sof, set(), danger) == "T2a@creature"       # 旧行为：相邻也危险时躲回大鸟的部门
    room = workday.safe_room(a, iso, sof, set(), danger, forbid={"TIPERERTH2"})
    assert room in ("T1a@creature", "Ma@creature"), room
    # 撤退线：打大鸟 HP 44% 就撤，打别的 WAW 出逃 35%
    f = A(4, lvl=5, sef="TIPERERTH2", hp=44, state="SUPPRESS", target=22)
    assert workday.retreaters([f], {4: 22}, [bb]) == [4]
    other = dict(bb, metaId=100058, id=27)
    assert workday.retreaters([dict(f, target=27)], {4: 27}, [other]) == []
    assert workday.FIGHT_GROUP_BY_META[100008] == 8 and workday.FIGHT_GROUP_BY_META[100019] == 8
    # 沉默乐团（终章杀恐慌者）：精神 <35% 也撤
    orch = {"id": 21, "kind": "creature", "metaId": 100019, "risk": "ALEPH", "passage": "group@51", "hp": 2000}
    g = A(5, lvl=5, sef="TIPERERTH2", sp=30, maxSp=100, state="SUPPRESS", target=21)
    assert workday.retreaters([g], {5: 21}, [orch]) == [5]
    assert workday.retreaters([dict(g, sp=40)], {5: 21}, [orch]) == []


def test_run7_big_bird_refill():
    """大鸟计数器没满（死人、结果差会掉）：日常派工先派"优"概率最高的工作补回去（结果优 +1，只在没满时）。"""
    x = {"id": 22, "metaId": 100008, "risk": "WAW", "qliphoth": 3, "qliphothMax": 5}
    a = A(1, lvl=5, R=5, W=5, B=5, P=5)
    r = knowledge.rule(100008)
    assert workday.refill_good(x, r, a, "B", 0.8) > 0.8
    assert workday.refill_good(dict(x, qliphoth=5), r, a, "B", 0.8) is None     # 满了：+1 不生效
    assert workday.refill_good(x, r, a, "B", 0.5) is None                       # "优"概率太低
    assert workday.refill_good(dict(x, metaId=100019), knowledge.rule(100019), a, "B", 0.9) is None


def test_run7_blue_star_all_hands():
    """碧蓝新星出逃（第 7 周目第 33 天第 2 次：3–6 人打 48 秒只掉 975 HP、恐慌即死 8 人）：能镇压的人全上，精神门槛 15%，不撤；
    放之前子弹 ≥10 并且日常留着不用；在外时精神最低的人上白盾。"""
    from lobotomy_ctl.play import hod10
    bs = {"id": 31, "kind": "creature", "metaId": 100058, "risk": "ALEPH", "passage": "group@47", "hp": 2200, "sefira": "CHESED"}
    sof = {"group@47": "CHESED"}
    ags = [A(i, lvl=5, R=5, W=5, B=5, P=5, sef="CHESED" if i < 5 else "MALKUT", sp=40, maxSp=100) for i in range(1, 15)]
    armor = {a["id"]: 4 for a in ags}
    ids = workday.fighters_for(bs, ags, armor, set(), sof)
    assert len(ids) == 14, ids                       # 全上、跨部门、精神 40% 也去
    assert workday.fighters_for(dict(bs, metaId=100056), ags, armor, set(), sof) == []   # 别的 ALEPH：精神 <50% 不去
    assert workday.retreaters([dict(ags[0], sp=10, state="SUPPRESS", target=31)], {1: 31}, [bs]) == []
    st = {"bullets": {"current": 6, "max": 12}}
    assert not hod10.bullets_ready(st, 100058) and hod10.bullets_ready({"bullets": {"current": 12, "max": 14}}, 100058)
    assert hod10.bullets_ready(st, 100019)
    cr = [{"id": 31, "metaId": 100058, "escaped": False}, {"id": 21, "metaId": 100019, "escaped": False}]
    assert hod10.bullet_reserve(st, cr, set()) == 12 and hod10.bullet_reserve(st, cr, {31}) == 0


def test_run7_melt_skip_one_target():
    """703：故意不处理熔毁的只有下一只目标，外面有敌人或没就绪时全部照常处理（第 33 天第 3 次三只 ALEPH 同时出逃）。"""
    from lobotomy_ctl.play import hod10
    tg = [{"id": 21, "metaId": 100019}, {"id": 23, "metaId": 100056}, {"id": 31, "metaId": 100058}]
    assert hod10.melt_skip(tg, True, []) == {21}
    assert hod10.melt_skip(tg, True, [{"id": 99}]) == set()
    assert hod10.melt_skip(tg, False, []) == set()
    assert hod10.melt_skip([], True, []) == set()



def _bs_agent(i, weapon, dmg, armor_w, armor_lvl, sp=100, maxSp=100, sef="MALKUT", wlvl=4, **kw):
    return A(i, lvl=5, R=5, W=5, B=5, P=5, sef=sef, sp=sp, maxSp=maxSp, weapon=weapon,
             combat={"weaponDmg": dmg, "attackLevel": wlvl, "defenseLevel": armor_lvl,
                     "defense": {"R": 1.0, "W": armor_w, "B": 1.0, "P": 1.0}}, **kw)


def test_run7_blue_star_drain_model():
    """碧蓝新星全设施白伤（hod10 drain_*，BlueStar.cs:47/59/300-333、BlueStarBuf.cs:12-38）：每下白 17.5 × 护甲 W × 等级差（攻击等级 5）；
    传送完 9 秒第一下、之后 6.4 秒一下；白盾挡 50；对它每秒 <3 的武器不去打；按落点估计死亡、能接受的落点 ≥75% 才放。"""
    from lobotomy_ctl.play import hod10
    d = knowledge.rule(100058)["drain"]
    he13 = _bs_agent(1, "忏悔", ["R 1-3"], 1.3, 3)                         # HE 护甲 W1.3：17.5 × 1.3 × 1.2
    waw06 = _bs_agent(2, "不和", ["B 8-13", "B 2-3", "B 2-3", "B 2-3", "B 2-3", "B 18-24"], 0.6, 4)
    aleph = _bs_agent(3, "<color=#FF0000>「CENSORED」</color>", ["B 15-30", "B 15-30", "B 15-30", "B 7-11", "B 7-11"], 0.4, 5, wlvl=5)
    assert abs(hod10.drain_pulse(he13, d) - 27.3) < 0.01 and abs(hod10.drain_pulse(waw06, d) - 10.5) < 0.01
    assert abs(hod10.drain_pulse(aleph, d) - 7.0) < 0.01
    # 精神 100、每下 27.3：第 4 下打空（9 + 3 × 6.4）；一个白盾（挡 50）-> 第 6 下；站主房间回精神更晚
    assert abs(hod10.drain_panic_s(he13, d) - 28.2) < 0.01
    assert abs(hod10.drain_panic_s(he13, d, shields=1) - 41.0) < 0.01
    assert hod10.drain_panic_s(he13, d, regen=hod10.DRAIN_REGEN) > 28.2
    assert hod10.drain_panic_s(dict(he13, sp=0), d) == 0.0
    # 每秒伤害按脚本里一挥实际给的段数算（hod10.SWING_*，trace 实测 HP 掉落 / 估计 = 0.96）：旧算法把所有伤害条目加起来，
    # CENSORED 算成 45.6、不和 19.85，第 33 天的估计因此高出约 3 倍；白伤武器对它 ×0.2 -> 不去打
    assert abs(hod10.weapon_dps(aleph, 100058) - 11.9) < 0.1 and abs(hod10.weapon_dps(waw06, 100058) - 6.0) < 0.1
    white = _bs_agent(4, "虚无衍射体", ["W 15-17", "W 15-17"], 0.6, 4)
    assert not hod10.drain_fighter(white, 100058) and hod10.drain_fighter(waw06, 100058) and hod10.drain_fighter(A(9), 100058)
    # 估计：CENSORED + 不和 两人当场在（名义 65/秒 × 0.8）约 42.5 秒打死 2200；HE 护甲 W1.3 的人 28 秒恐慌（一个白盾撑到 41 秒）
    old_dps = hod10.weapon_dps      # 下面查的是估计的逻辑，用固定的每秒伤害
    hod10.weapon_dps = lambda a, m: {3: 45.6, 2: 19.85}.get(a["id"]) or old_dps(a, m)
    try:
        _drain_logic(hod10, aleph, waw06, he13, white)
    finally:
        hod10.weapon_dps = old_dps


def _drain_logic(hod10, aleph, waw06, he13, white):
    e = hod10.drain_estimate([aleph, waw06, he13], 100058, {})
    assert e["kill_s"] and 40 <= e["kill_s"] <= 45 and e["panics"] == [1] and e["fighters"] == [2, 3], e
    e2 = hod10.drain_estimate([aleph, waw06, he13], 100058, {}, bullets=2)
    assert e2["panics"] == [] and e2["shields"] == {1: 2}, e2          # 一个盾撑到 41 秒还差 1.5 秒：两个
    e3 = hod10.drain_estimate([aleph, waw06, he13], 100058, {2: 1000, 3: 1000})   # 打的人到不了：打不死，全员恐慌
    assert e3["kill_s"] is None and set(e3["panics"]) == {1, 2, 3}
    # 落点：近处能打、远处不行 -> 能接受的落点 1/2；有重开额度要 ≥75%
    ex = hod10.drain_expected([aleph, waw06, he13], 100058, {"NEAR": {}, "FAR": {2: 1000, 3: 1000}}, bullets=2)
    assert ex["ok_share"] == 0.5 and ex["ok_mean"] == 0 and ex["worst"] == ("FAR", 3)
    assert not hod10.drain_go(ex, True) and not hod10.drain_go(ex, False)
    ok = hod10.drain_expected([aleph, waw06, he13], 100058, {"NEAR": {}, "MID": {2: 5, 3: 5}}, bullets=2)
    assert hod10.drain_go(ok, True) and hod10.drain_go(ok, False)
    # 集合：按每秒伤害交替分到提法列特 1、2；不打的人不分
    assert hod10.drain_stages([aleph, waw06, he13, white], 100058) == {3: "TIPERERTH1", 2: "TIPERERTH2"}
    # 不打的人回主房间：本部门有出逃者就换一个
    mr = {"MALKUT": "group@1", "HOD": "group@24", "YESOD": "group@32"}
    assert hod10.drain_shelter(he13, mr, {}, set()) == "group@1"
    assert hod10.drain_shelter(he13, mr, {}, {"MALKUT"}) == "group@24"
    assert hod10.drain_shelter(he13, mr, {}, {"MALKUT", "HOD", "YESOD"}) is None


def test_run7_blue_star_fighters_and_big_bird_hold():
    """碧蓝新星在外：只派对它每秒 ≥3 的人（白伤武器的人回主房间）；大鸟（第 2 下左右必出逃）先不打，除非它走进碧蓝新星所在部门。"""
    bs = {"id": 31, "kind": "creature", "metaId": 100058, "risk": "ALEPH", "passage": "group@47", "hp": 2200}
    bb = {"id": 22, "kind": "creature", "metaId": 100008, "risk": "WAW", "passage": "group@53", "hp": 1600}
    sof = {"group@47": "TIPERERTH1", "group@53": "TIPERERTH2", "group@48": "TIPERERTH1"}
    fighter = _bs_agent(2, "不和", ["B 8-13", "B 18-24"], 0.6, 4)
    white = _bs_agent(4, "虚无衍射体", ["W 15-17", "W 15-17"], 0.6, 4)
    fs = [fighter, dict(fighter, id=3), dict(fighter, id=5)]
    armor = {2: 4, 3: 4, 4: 4, 5: 4}
    assert sorted(workday.fighters_for(bs, fs + [white], armor, set(), sof)) == [2, 3, 5]
    assert workday.held(bb, [bs, bb], sof)                                       # 碧蓝新星在别的部门：大鸟先不打
    assert not workday.held(dict(bb, passage="group@48"), [bs, bb], sof)         # 走进碧蓝新星的部门：照常打
    assert not workday.held(bb, [dict(bs, passage="x@creature"), bb], sof)      # 碧蓝新星没出来
    assert not workday.held(bs, [bs, bb], sof)
    assert workday.drain_out([bs, bb]) == [bs] and workday.drain_out([dict(bs, passage="x@creature")]) == []
    assert workday.out_sefiras([bs, bb, {"kind": "agent", "passage": "group@1"}], sof) == {"TIPERERTH1", "TIPERERTH2"}
    assert knowledge.rule(100008)["hold_while"] == [100058]


def test_run7_drain_armor_and_mixed_order():
    """白伤日配装：同级护甲先拿白伤系数低的（凝视 W0.8 先于粉碎机 Mk4 W1.3）；沉默乐团混合队同类型里每秒伤害高的先。"""
    from lobotomy_ctl.play import hod10
    inv = [{"instanceId": 1, "id": 300011, "name": "粉碎机Mk4", "type": "ARMOR", "grade": "3", "owner": 7, "requires": {"W": 2}},
           {"instanceId": 2, "id": 300049, "name": "凝视", "type": "ARMOR", "grade": "3", "owner": None, "requires": {}}]
    assert abs(prepare.armor_w(inv[0]) - 1.3) < 1e-6 and abs(prepare.armor_w(inv[1]) - 0.8) < 1e-6
    ag = [A(7, lvl=5, R=5, W=5, B=5, P=5)]
    assert prepare.plan_equip(ag, inv, "ARMOR") == []                     # 平时：要求高的那件、少换
    assert prepare.plan_equip(ag, inv, "ARMOR", w_first=True) == [(7, 2)]
    pool = [_bs_agent(1, "黑天鹅", ["B 6-7", "B 6-7"], 0.6, 4), _bs_agent(2, "不和", ["B 8-13", "B 18-24"], 0.6, 4),
            _bs_agent(3, "决死之心", ["P 7-9", "P 7-9"], 0.6, 4)]
    assert hod10.mixed_pick(pool, 2) == [3, 2]


def test_run7_passage_travel():
    """碧蓝新星落点估计用的路程：主房间到主房间（mapgraph）；提法列特 1 -> 赫塞德最远（~52 秒）。"""
    from lobotomy_ctl import realtime as rt
    a = A(1, passage="group@47", x=None)
    assert rt.passage_travel_s(a, "group@47") == 0
    t = rt.passage_travel_s(a, "group@62")
    assert t is not None and 45 < t < 60, t
    assert rt.passage_travel_s(a, "nope") is None and rt.passage_travel_s(A(2, passage="??"), "group@1") is None


def test_run7_big_bird_charm_and_stage():
    """大鸟（第 7 周目第 35 天）：被魅惑的人第二阶段起走出它的部门（离开就解除，BigBirdAttractBuf.CheckAvailable）；
    计数器 ≤2 时一组人先去它所在部门主房间（stage_at）；碧蓝新星在外时不集合（hold_while）。"""
    sof = {"group@53": "TIPERERTH2", "group@52": "TIPERERTH2", "group@47": "TIPERERTH1", "group@1": "MALKUT"}
    mr = {"TIPERERTH2": "group@52", "TIPERERTH1": "group@47", "MALKUT": "group@1"}
    ch = [A(1, passage="group@53", attracted="SECOND"), A(2, passage="group@53", attracted="FIRST"),
          A(3, passage="group@47", attracted="SECOND"), A(4, passage="group@53")]
    out = workday.charm_exits(ch, {"TIPERERTH2"}, mr, sof)
    # 任何阶段都撤（BigBird.CheckDeadScene：面前 2.75 内带魅惑 buf 的直接吃；第 37 天 7 人 FIRST 后 1.6–1.8 秒被吃）
    assert [i for i, _ in out] == [1, 2] and all(d in ("group@47", "group@1") for _, d in out), out
    assert workday.charm_exits(ch, set(), mr, sof) == []
    # 不从它面前过：它离哪个主房间比员工近，那个房间排后面
    from lobotomy_ctl import realtime as rt
    old_pt = rt.passage_travel_s
    try:
        tt = {("a", "group@47"): 5, ("a", "group@1"): 9, ("b", "group@47"): 2, ("b", "group@1"): 20}
        rt.passage_travel_s = lambda u, p, sof=None: tt.get(("b" if u.get("kind") else "a", p))
        bird_u = {"id": 22, "kind": "creature", "passage": "group@53", "x": -30}
        assert workday.charm_exits([ch[1]], {"TIPERERTH2"}, mr, sof) == [(2, "group@47")]
        assert workday.charm_exits([ch[1]], {"TIPERERTH2"}, mr, sof, [bird_u]) == [(2, "group@1")]
    finally:
        rt.passage_travel_s = old_pt
    # 回合式步长：大鸟部门里有我们的人 -> 0.5 秒一步
    assert workday.bird_step(ch, {"TIPERERTH2"}, sof, 1.0) == workday.BIRD_STEP
    assert workday.bird_step([ch[2]], {"TIPERERTH2"}, sof, 1.0) == 1.0
    assert workday.bird_step(ch, set(), sof, 1.0) == 1.0
    bird = {"id": 22, "metaId": 100008, "name": "大鸟", "sefira": "TIPERERTH2", "qliphoth": 2, "qliphothMax": 5, "escaped": False, "maxHp": 1600}
    assert workday.stage_targets([bird], [], sof) == [(bird, "TIPERERTH2")]
    assert workday.stage_targets([dict(bird, qliphoth=3)], [], sof) == []
    assert workday.stage_targets([dict(bird, escaped=True)], [], sof) == []
    noon = {"id": 9, "kind": "ordeal", "passage": "group@1", "hp": 300}
    assert workday.stage_targets([bird], [noon], sof) == [(bird, "TIPERERTH2")]          # 考验在外也集合（计数器就是那时掉的）
    bs = {"id": 31, "kind": "creature", "metaId": 100058, "passage": "group@47", "hp": 2200}
    assert workday.stage_targets([bird], [bs], sof) == []
    pm = {"id": 78, "kind": "ordeal", "ordealType": "OutterGodMidnight_P", "passage": "group@1", "hp": 6000}
    assert workday.stage_targets([bird], [pm], sof) == []                              # 午夜在外不集合（主房间挨打）
    sent = {}
    assert workday.stage_resend([1, 2], sent, 100.0) == ([1, 2], [])
    assert workday.stage_resend([1, 2, 3], sent, 105.0) == ([3], [1, 2])
    assert workday.stage_resend([1], sent, 121.0) == ([1], [])
    # COUNTER：每次变化一行（第一次只记），带考验和员工死亡数
    last = {}
    assert workday.counter_changes([dict(bird, qliphoth=5)], last, [], [], 10) == []
    assert workday.counter_changes([dict(bird, qliphoth=5)], last, [], [], 20) == []
    ln = workday.counter_changes([dict(bird, qliphoth=4)], last, [dict(noon, ordealType="MachineNoon")], [A(1, dead=True), A(2)], 130)
    assert len(ln) == 1 and "5->4/5" in ln[0] and "MachineNoon" in ln[0] and "agents_dead=1" in ln[0] and "t=130" in ln[0], ln
    assert workday.counter_changes([dict(bird, qliphoth=4, escaped=True)], last, [], [], 140) == []
    # 观察：护甲要的观察等级没到、前 6 个区域买完了 -> 接着买 care_*（大鸟观察 3 -> 4 买目灯）
    regs = [{"region": k, "observed": True} for k in ("work_r", "work_w", "work_b", "work_p", "stat", "defense")] + \
           [{"region": f"care_{i}", "observed": False} for i in range(3)]
    assert prepare.observe_regions({"metaId": 100008, "observeLevel": 3}, regs, {}) == ["care_0", "care_1", "care_2"]
    assert prepare.observe_regions({"metaId": 100008, "observeLevel": 4}, regs, {}) == []


def test_run7_703_day_start_drain_check():
    """703 当天开工就按理想条件算碧蓝新星（workday._drain_ideal）：不行就整天不做（不先放沉默乐团）；集合方案取 DRAIN_STAGE_OPTIONS 里最好的。"""
    from lobotomy_ctl.play import hod10
    class C:
        def call(self, cmd, **a):
            return {"missions": []} if cmd == "mission.list" else []
    class X:
        c, ov, notes, day = C(), {}, [], 36
        said: list = []
        def say(self, m): self.said.append(m)
        def log(self, *a): pass
        def note(self, *a): pass
    w = workday.Workday(X())
    w.h10, w.h10_cleared, w.h10_mission, w.h10_metas, w.can_restart = True, False, 703, {100019, 100058, 100056}, True
    w.main_room = {"TIPERERTH1": "group@47", "CHESED": "group@62"}
    weak = [_bs_agent(i, "粉碎机Mk4", ["R 1-3"], 1.3, 3) for i in range(1, 4)]          # 没有人能打它
    crs = [{"id": 31, "metaId": 100058, "name": "碧蓝新星", "sefira": "CHESED", "qliphoth": 2, "qliphothMax": 2}]
    s = {"creatures": crs, "agents": weak, "hostiles": [], "bullets": {"current": 10}, "coreSuppression": "NONE", "playTime": 1}
    assert w._hod10(s, weak, [], [], set()) is False and w.h10 is False and w.drain_checked
    assert any("今天不做" in m for m in X.said)
    assert hod10.DRAIN_STAGES in hod10.DRAIN_STAGE_OPTIONS and ("TIPERERTH1",) in hod10.DRAIN_STAGE_OPTIONS


def test_run7_hold_703():
    """703 暂停开关（schedule.HOLD_703）：打开时 workday/prepare 都不启用 703 的逼出逃（三只按普通高危异想体，出逃时 end_day_if_out）；
    关掉恢复。其他逼出逃任务不受影响。"""
    from lobotomy_ctl.play import hod10
    crs = [{"id": 1, "metaId": 100056, "risk": "ALEPH"}, {"id": 2, "metaId": 100058, "risk": "ALEPH"},
           {"id": 3, "metaId": 100019, "risk": "ALEPH"}]
    ms = [{"id": 703, "state": "inProgress", "success": {"current": 0, "goal": 3}}]
    p = {"todayPlan": {"mission": 704, "makeup": [703]}, "missions": [{"id": 703, "cleared": False}], "creatures": crs}
    assert schedule.HOLD_703 is False   # 新打法（提交 6356424，plan 12.12）第 8 周目第 36 天启用
    old = schedule.HOLD_703
    try:
        schedule.HOLD_703 = True
        assert schedule.provoke_missions((704, 703, 15)) == (704, 15)
        assert hod10.pick_mission(ms, schedule.provoke_missions((704, 703)), crs, day_mission=704) is None
        assert prepare.h10_today(p) == []
        schedule.HOLD_703 = False
        assert schedule.provoke_missions((704, 703)) == (704, 703)
        assert prepare.h10_today(p) == [100019, 100056, 100058]
    finally:
        schedule.HOLD_703 = old


def test_run7_click_after_step():
    """回合式（有敌对单位）时 agent.click 放在 time.step 之后的同一批里：暂停中点击被插件拒绝（第 7 周目第 33 天亨特被樱花献祭）。"""
    from lobotomy_ctl.realtime import HybridLoop

    class C:
        def __init__(self):
            self.calls = []

        def call(self, cmd, **kw):
            self.calls.append((cmd, kw))
            if cmd == "batch":
                return [{"ok": True} for _ in kw["cmds"]]
            if cmd == "manage.state":
                return {"gameState": "PAUSE"}
            return {}

    c = C()
    loop = HybridLoop(c, log=lambda *a: None)
    loop.last_state = {"hostiles": [{"kind": "agent", "name": "x"}], "gameState": "PAUSE"}
    res = loop.execute([("agent.work", {"agent": 1}), ("agent.click", {"agent": 4, "n": 6})])
    batches = [kw["cmds"] for cmd, kw in c.calls if cmd == "batch"]
    assert [x["cmd"] for x in batches[0]] == ["agent.work"]
    assert [x["cmd"] for x in batches[1]] == ["time.step", "agent.click"] and len(res) == 2
    c2 = C()
    loop2 = HybridLoop(c2, log=lambda *a: None)
    loop2.last_state = {"hostiles": [], "gameState": "PLAYING"}
    loop2.execute([("agent.click", {"agent": 4, "n": 6})])
    assert [kw["cmds"][0]["cmd"] for cmd, kw in c2.calls if cmd == "batch"] == ["agent.click"]


def test_run7_fairy_lock_extends_while_busy():
    """精灵盛宴 lock_after：还在走 / 工作时锁往后推（工作结束后 FairyBuf 还有 8 秒）；回到 IDLE 后照常到期。第 7 周目第 36 天梅森。"""
    locked = {37: (5, 307.0), 38: (5, 307.0)}
    workday.extend_locks(locked, [A(37, state="WORKING"), A(38, state="IDLE")], 300.0)
    assert locked[37] == (5, 312.0) and locked[38] == (5, 307.0)
    assert 37 in workday.melt_locked(locked, 309.0) and 38 not in workday.melt_locked(locked, 309.0)
    workday.extend_locks(locked, [A(37, state="IDLE")], 311.0)
    assert locked[37] == (5, 312.0) and workday.melt_locked(locked, 313.0) == set()



def test_run7_core_day_energy_and_escape_loss():
    """第 7 周目第 37 天第 2 次：沉默乐团乐章 4 清空能源后被判"开工 90 秒能源仍为 0"重开（核心日额度白用）；
    核心日能源满也不收工，end_day_if_out 的出逃代价不打折（计数器 1 的乐团熔毁派了 50% 成功率的人，优 -> 出逃）。"""
    assert workday.energy_stuck(95, 0, 0) and not workday.energy_stuck(80, 0, 0)
    assert not workday.energy_stuck(700, 0, 921)            # 涨过又被清零：不是派工卡住
    assert workday.core_active({"coreSuppression": "TIPERERTH1"}) and not workday.core_active({"coreSuppression": "NONE"})
    assert not workday.core_active({})
    from lobotomy_ctl import realtime as rt
    cr = {"id": 21, "metaId": 100019, "qliphoth": 1, "qliphothMax": 2, "sefira": "TIPERERTH2"}
    ag = A(30, level=5, R=5, W=5, B=5, P=5, passage="group@51")
    mx = {"30": {"21": {"P": 0.5, "R": 0.5, "W": 0.5, "B": 0.5}}}
    lo = rt.min_escape_pick(cr, [ag], mx, quota_met=True)
    hi = rt.min_escape_pick(cr, [ag], mx, quota_met=False)
    assert lo and hi and lo["skipLoss"] < hi["skipLoss"] and hi["skipLoss"] >= 6.0, (lo, hi)


def test_run7_mountain_full_hp():
    """微笑的尸山（DangoCreature.CheckEnterState）：受伤的人进门计数器 −1 -> 只派满血 L5，R/P 两种工作；日常不做。"""
    from lobotomy_ctl import knowledge as kbm
    a = A(1, level=5, R=5, W=5, B=5, P=5, hp=90, maxHp=100)
    assert not kbm.agent_allowed(a, 100042) and kbm.agent_allowed(dict(a, hp=100), 100042)
    assert not kbm.agent_allowed(dict(a, hp=100, level=4), 100042)
    assert set(kbm.allowed_works(dict(a, hp=100), 100042)) == {"R", "P"} and kbm.rule(100042).get("no_work")

def test_run7_death_driven_fallback():
    """第 7 周目第 23 天（魔法少女/溶解之爱/大鸟）、第 38 天（一无所有/溶解之爱/尸山）兜底收了死亡驱动的那只；
    第 8 周目兜底排除死亡驱动的（只剩它们时才选），按到周目结束的期望损失（含连锁）排序（extract_risk.DEATH_DRIVEN / horizon_loss）。"""
    from lobotomy_ctl import extract_risk as xr
    assert set(xr.DEATH_DRIVEN) == {100008, 100042, 100105, 100064, 100045}
    assert all(xr.tier(m) == xr.NEVER for m in xr.DEATH_DRIVEN)
    d23 = [{"metaId": 100004, "risk": "WAW", "index": 0}, {"metaId": 100063, "risk": "ALEPH", "index": 1},
           {"metaId": 100008, "risk": "WAW", "index": 2}]
    assert xr.fallback_pick(d23, 23)["metaId"] != 100008
    d38 = [{"metaId": 100005, "risk": "ALEPH", "index": 0}, {"metaId": 100063, "risk": "ALEPH", "index": 1},
           {"metaId": 100042, "risk": "ALEPH", "index": 2}]
    assert xr.fallback_pick(d38, 38)["metaId"] != 100042
    # 全是死亡驱动时才从里面选（期望损失最小的）
    dd = [{"metaId": 100042, "risk": "ALEPH", "index": 0}, {"metaId": 100045, "risk": "WAW", "index": 1}]
    assert xr.fallback_pick(dd, 30)["metaId"] == 100045
    # 连锁：设施里已有死亡驱动的，再收一只损失更大；越晚收损失越小（剩余天数少）；文职死亡概率第 37 天起更高
    assert xr.horizon_loss(100042, 30, facility=(100008,)) > xr.horizon_loss(100042, 30)
    assert xr.horizon_loss(100008, 40) < xr.horizon_loss(100008, 23)
    assert xr.p_death_escape(100008, 37) > xr.p_death_escape(100008, 21) > xr.p_death_escape(100008, 11) >= xr.p_death_escape(100008, 5)
    assert xr.p_day(100042, 38) == xr.p_death_escape(100042, 38) > xr.EXTRACT_RISK[100042]["p"]
    assert xr.horizon_loss(100008, 33, aleph_703_days=(33,)) > xr.horizon_loss(100008, 33)
    # 703 认的 ALEPH：粉红小分队（ZAYIN）按 5 级算（Mission.cs:1029-1035）
    assert {100019, 100056, 100058, 100064} <= set(xr.ALEPH_703)

def test_run7_aleph_reroll_targets_in():
    """第 7 周目第 36、38 天：三只目标早已在设施里仍在重抽，换来三个 never、兜底收了尸山。目标到齐就不重抽。"""
    from lobotomy_ctl import knowledge as kbm
    by_code = {c.get("code"): i for i, c in kbm.codex().items()}
    tg = [by_code[c] for c in schedule.aleph_targets()["codes"]]
    junk = [{"code": "O-04-66"}, {"code": "T-02-71"}, {"code": "F-01-87"}]
    assert not story.aleph_reroll(junk, 38, False, facility=tg)
    assert story.aleph_reroll(junk, 38, False, facility=tg[:2]) and story.aleph_reroll(junk, 38, False)

def test_run7_energy_stalled_frees_keepers():
    """第 7 周目第 39 天：能源停在 1147/1230 九分钟，留守人闲着。停滞 STALL_S 秒、没熔毁在倒计时才放开。"""
    s = {"energy": 1147, "energyNeed": 1230, "playTime": 1000.0, "creatures": []}
    m, st = workday.energy_stalled((None, 0.0), s)
    assert m == (1147, 1000.0) and not st
    m, st = workday.energy_stalled(m, dict(s, playTime=1000.0 + workday.STALL_S))
    assert st
    _, st = workday.energy_stalled(m, dict(s, playTime=1200.0, creatures=[{"overloaded": True}]))
    assert not st
    m2, st = workday.energy_stalled(m, dict(s, energy=1150, playTime=1200.0))
    assert m2 == (1150, 1200.0) and not st
    assert not workday.energy_stalled((1230, 0.0), dict(s, energy=1230, playTime=9999.0))[1]

def test_run7_core_stalled():
    """第 7 周目第 39 天：核心日能源满后 L6 9/14 停了 4 分钟，没人推。"""
    s = {"meltdownLevel": 6, "meltdownGauge": 9, "playTime": 2135.0}
    m, st = workday.core_stalled((None, 0.0), s)
    assert not st
    assert workday.core_stalled(m, dict(s, playTime=2135.0 + workday.CORE_STALL_S))[1]
    m2, st = workday.core_stalled(m, dict(s, meltdownGauge=10, playTime=2300.0))
    assert m2 == ((6, 10, None), 2300.0) and not st
    # 第 8 周目第 38 天第 1 次：绿色黄昏打了 285 秒、0 死，槽没动，被判停滞重开
    d = dict(s, hostiles=[{"id": 1, "kind": "ordeal", "ordealType": "MachineDusk", "hp": 400}])
    m, _ = workday.core_stalled((None, 0.0), d)
    assert not workday.core_stalled(m, dict(d, playTime=2135.0 + workday.CORE_STALL_S + 60))[1]
    assert workday.core_stalled(m, dict(d, playTime=2135.0 + workday.CORE_STALL_DUSK_S))[1]
    assert not workday.core_stalled(m, dict(s, playTime=2135.0 + 400))[1]      # 黄昏打完重新计时


def test_run8_aleph_reroll():
    """第 8 周目 ALEPH 重抽：目标都在设施里不重抽（第 7 周目第 36、38 天的错）；有能正常收的候选时第 28 天起才拿它去换；
    三个全被拦照旧重抽。"""
    from lobotomy_ctl import knowledge as kbm
    by_code = {c.get("code"): i for i, c in kbm.codex().items()}
    tg = [by_code[c] for c in schedule.aleph_targets()["codes"]]
    junk = [{"code": "O-04-66"}, {"code": "T-02-71"}, {"code": "F-01-87"}]
    assert schedule.aleph_targets()["urgentDay"] == 28
    assert not story.aleph_reroll(junk, 23, False, facility=tg)               # 三只都在
    assert story.missing_aleph_targets(tg[:2]) == [schedule.aleph_targets()["codes"][2]]
    assert not story.aleph_reroll(junk, 23, False, facility=tg[:2], free=True)   # 第 28 天前不拿能收的去换
    assert story.aleph_reroll(junk, 23, False, facility=tg[:2], free=False)      # 全被拦：照旧重抽
    assert story.aleph_reroll(junk, 28, False, facility=tg[:2], free=True)
    hit_other = junk[:2] + [{"code": schedule.aleph_targets()["codes"][0]}]   # 候选里是已有的目标：不算命中
    assert story.aleph_reroll(hit_other, 28, False, facility=tg[:2], free=True)
    assert not story.aleph_reroll(junk[:2] + [{"code": schedule.aleph_targets()["codes"][2]}], 28, False, facility=tg[:2])


def test_run8_schedule():
    """第 8 周目计划：validate 通过；中层 提法列特/格布拉/赫塞德 各 5、下层先侯克玛；703 第 26 天起、704 第 30 天起；
    核心日 赫塞德 > 提法列特 > 格布拉、第 42 天起侯克玛；白名单没有死亡驱动的；第 35 天 30 人、WAW 护甲计划从 7 件起。"""
    from lobotomy_ctl import extract_risk as xr
    assert schedule.ACTIVE_RUN == 8 and schedule.validate(8) == []
    ds = schedule.days(8)
    assert sorted(ds) == list(range(1, 49))
    assert ds[37].cores[:3] == ("CHESED", "TIPERERTH1", "GEBURAH") and ds[42].cores[-1] == "CHOKHMAH" and not ds[41].cores
    assert 703 in ds[26].makeup and ds[30].mission == 704 and ds[30].mission_cap == 9
    assert schedule.staff_target(35, 8) == 30 and schedule.waw_armor_plan(1, 8) == 5 and schedule.waw_armor_plan(30, 8) == 4 and schedule.waw_armor_plan(36, 8) == 8
    by_code = {c.get("code"): i for i, c in knowledge.codex().items()}
    for d in ds.values():
        assert not any(xr.death_driven(by_code.get(c)) for c in (d.extract_only or {}).get("codes", ()))

def test_run8_overtime_stalled():
    """第 8 周目第 1 天：设施里只有 1.76 兆赫（计数器 2/4），加班中四种工作全被 counter drop 拒，L2 停了 800 秒。
    加班中熔毁等级/槽 OT_STALL_S 秒不动 -> 收工（day.end）；加班暂缓（考验挡）期间重新计时。"""
    m, st = workday.ot_stalled((None, 0.0), {"meltdownLevel": 2, "meltdownGauge": 3, "playTime": 700.0})
    assert not st and m == ((2, 3), 700.0)
    assert workday.ot_stalled(m, {"meltdownLevel": 2, "meltdownGauge": 3, "playTime": 700.0 + workday.OT_STALL_S})[1]
    assert not workday.ot_stalled(m, {"meltdownLevel": 2, "meltdownGauge": 4, "playTime": 1000.0})[1]

    class C:
        def __init__(self): self.calls = []
        def call(self, cmd, **a):
            self.calls.append(cmd)
            return {"missions": []} if cmd == "mission.list" else {}
    class X:
        ov, notes, day = {}, [], 1
        def __init__(self): self.c, self.said = C(), []
        def say(self, m): self.said.append(m)
        def log(self, *a): pass
        def note(self, *a): pass
        def trace(self, *a, **k): pass
    x = X()
    w = workday.Workday(x)
    w.plan_cap = 5
    ag = [{"id": i, "name": f"a{i}", "hp": 50, "sp": 50, "maxHp": 53, "maxSp": 51, "state": "IDLE", "level": 4} for i in (1, 2, 3)]
    def st_at(t, g=3):
        return {"playTime": t, "energy": 15, "energyNeed": 15, "meltdownLevel": 2, "meltdownGauge": g, "meltdownMax": 4,
                "overtime": {"allowed": True, "cap": 5, "blockers": []}, "agents": ag, "hostiles": [],
                "creatures": [{"id": 1, "metaId": 100007, "qliphoth": 2, "qliphothMax": 4}], "coreSuppression": "NONE"}
    w.n0, w.dead0 = 3, 0
    assert w.stop(st_at(100.0)) is False and "day.end" not in x.c.calls
    assert w.stop(st_at(200.0)) is False
    assert w.stop(st_at(260.0, g=4)) is False                       # 槽动了：重新计时
    assert w.stop(st_at(260.0 + workday.OT_STALL_S, g=4)) is True and "day.end" in x.c.calls
    assert "加班停滞" in (w.end_reason or ""), w.end_reason


def test_run8_noon_evac_nearest_room():
    """第 8 周目第 15 天：PREHIDE 把马库特主房间（group@1）的洛萨派去本部门最远的收容室 right-down-way2，路过 group@12 时
    紫色正午落在那里，当场死亡。撤离改去最近的收容室（地图最短路，nearest_room）；地图认不出时退回 id % n。"""
    from lobotomy_ctl import realtime
    rooms = ["left-upper-way5@creature", "right-upper-way4@creature", "left-down-way2@creature", "right-down-way2@creature"]
    a = {"id": 3, "passage": "group@1", "x": -2.7, "sefira": "MALKUT", "state": "IDLE"}
    ts = {r: realtime.passage_travel_s(a, r) for r in rooms}
    assert all(v is not None for v in ts.values()), ts
    assert ts["right-down-way2@creature"] > ts["right-upper-way4@creature"]
    pick = workday.nearest_room(a, rooms)
    assert pick == min(rooms, key=ts.get) and pick != "right-down-way2@creature"
    ptype = {"group@1": "SEFIRA"}
    sef = {**{k: "OTHER" for k in realtime.map_graph()[2]}, "group@1": "MALKUT", **{r: "MALKUT" for r in rooms}}
    assert workday.main_room_evac([a], ptype, {"MALKUT": rooms}, set(), frozenset(), sef) == [(3, pick)]
    assert workday.main_room_evac([a], ptype, {"MALKUT": rooms}, set(), {pick}, sef)[0][1] != pick
    assert workday.nearest_room({"id": 5, "passage": "nowhere"}, ["c1@creature", "c2@creature"]) == "c2@creature"
    assert workday.nearest_room(a, []) is None


def test_run8_horror_damage():
    """第 8 周目第 29 天：CENSORED 进门先扣最大精神的 60%（AgentModel.HorrorDamage）。1 号 127/127 能派；熔毁时只剩 68，
    进门就恐慌、工作差、计数器 −2、出逃，人死了，新星之声丢了 -> 必须拒绝。"""
    import lobotomy_ctl.realtime as rt
    from lobotomy_ctl.play import hod10, workvalue as wv
    # 系数表（源码逐档）和 trace 的数值
    assert [wv.horror_pct(lv, 5) for lv in (5, 4, 3, 2, 1)] == [0, 10, 30, 60, 100] and wv.horror_pct(5, 4) == 0
    assert wv.horror_pct(5, 5, 100056) == 60 and wv.horror_pct(4, 5, 100056) == 100
    assert wv.horror_pct(5, 5, 100056, child=True) == 30 and wv.horror_pct(5, 5, 100015) == 10
    for mx, left in ((122, 49), (107, 43), (88, 36), (128, 52)):
        assert mx - wv.horror_damage({"level": 5, "maxSp": mx}, 100056) == left
    best = {"defenseLevel": 5, "defense": {"R": 0.4, "W": 0.4, "B": 0.4, "P": 1.0}}
    waw = {"defenseLevel": 4, "defense": {"R": 0.6, "W": 0.6, "B": 0.4, "P": 1.0}}
    he = {"defenseLevel": 3, "defense": {"R": 0.8, "W": 0.8, "B": 0.8, "P": 2.0}}
    L5 = dict(lvl=5, R=5, W=5, B=5, P=5, sef="TIPERERTH2", hp=88, maxHp=88, maxSp=127)
    cen = {"id": 21, "metaId": 100056, "risk": "ALEPH", "sefira": "TIPERERTH2", "qliphoth": 2, "qliphothMax": 2, "workable": True}
    full, low = A(1, sp=127, combat=best, weapon="「CENSORED」", **L5), A(1, sp=68, combat=best, weapon="「CENSORED」", **L5)
    ok = wv.evaluate(full, cen, "W", 0.68)
    assert wv.acceptable(ok, full, cen) is None and 55 < wv.sp_left(ok, full) < 72      # 实测 67.7–74.3
    ev = wv.evaluate(low, cen, "W", 0.68)
    assert ev["panic"] == 1.0 and wv.zero_prob(ev, 2) == 1.0 and "horror" in wv.acceptable(ev, low, cen)
    assert "horror" in wv.acceptable(ev, low, cen, {"panic": 1.0, "drop": {"2": 1.0}})   # 放宽门槛也不放行
    # 中途恐慌一次掉 2（精神 ≤0 + 差）
    half = A(2, sp=100, combat=waw, **L5)
    eh = wv.evaluate(half, cen, "R", 0.45)
    assert eh["panic"] > 0.5 and wv.zero_prob(eh, 2) == eh["panic"]
    # 别的 ALEPH、HE 照旧：L5 不扣
    assert wv.evaluate(low, {"id": 1, "metaId": 100009, "risk": "ZAYIN"}, "W", 0.7)["horror"] == 0
    # 熔毁：只有 68 的不派；满精神的派；满精神但护甲差（预期扣光）不派，没人能派就不派
    def melt(*ags):
        return rt.min_escape_pick(cen, list(ags), {str(a["id"]): {"21": {"W": 0.68, "R": 0.45, "B": 0.35}} for a in ags})
    assert melt(low) is None and melt(low, dict(full, id=3))["agent"] == 3
    assert melt(A(4, sp=127, combat=he, **L5)) is None
    pk = melt(dict(full, id=3))
    assert pk["horror"] == 76 and pk["escape"] < 0.01 and pk["spAfter"] > 12.7

    # 普通熔毁路径：L1 对 WAW 扣 60%，精神不够的不派
    class FC:
        def call(self, cmd, **a):
            return {str(i): {"5": {"R": 0.6, "W": 0.6, "B": 0.6, "P": 0.6}} for i in (1, 2)}
    waw_c = {"id": 5, "metaId": 100065, "risk": "WAW", "sefira": "MALKUT", "qliphoth": 3, "qliphothMax": 3}
    ags = [A(1, lvl=3, R=3, W=3, B=3, P=3, sp=9), A(2, lvl=3, R=3, W=3, B=3, P=3, sp=90)]
    acts = rt.handle_meltdowns(FC(), {"meltdowns": [{"creature": 5, "handledBy": None, "secondsLeft": 60}], "agents": ags, "creatures": [waw_c]})
    assert [a[1]["agent"] for a in acts] == [2], acts


def test_run8_horror_suppress():
    """镇压 CENSORED：没遇到过它的人精神要够扣 60% 再留 20%；已经遇到过的照旧 50%。703 放它之前击杀队要回满精神。"""
    from lobotomy_ctl.play import hod10
    L5 = dict(lvl=5, R=5, W=5, B=5, P=5, sef="TIPERERTH2", maxSp=100)
    h = {"id": 21, "kind": "creature", "metaId": 100056, "risk": "ALEPH", "name": "CENSORED", "hp": 1500, "passage": "group@53", "sefira": "TIPERERTH2"}
    ags = [A(i, sp=sp, **L5) for i, sp in ((1, 100), (2, 85), (3, 81), (4, 70), (5, 55))]
    armor = {a["id"]: 4 for a in ags}
    f = lambda **k: sorted(workday.fighters_for(h, ags, armor, set(), {"group@53": "TIPERERTH2"}, **k))
    assert f() == [1, 2, 3] and f(met={4, 5}) == [1, 2, 3, 4, 5]
    # 同走廊有 1 只子体：再扣 30%，满精神的人也剩不到余量 -> 没人去（第 31 天第 1 次 t=177 两人当场恐慌）；子体单独在时照常
    kid = {"id": 1, "kind": "child", "metaId": 0, "risk": "ALEPH", "name": "<color=#FF0000>「CENSORED」</color>", "hp": 300, "passage": "group@53"}
    assert workday.censored_kids(h, [h, kid, dict(kid, id=2, passage="group@52")]) == 1 and workday.censored_kids(kid, [h, kid]) == 3
    assert f(kids=1) == [] and f(kids=1, met={1, 2, 3}) == [1, 2, 3]
    fk = lambda n: sorted(workday.fighters_for(kid, ags, armor, set(), {"group@53": "TIPERERTH2"}, kids=n))
    assert fk(1) == [1, 2, 3, 4, 5] and fk(3) == []
    # 别的 ALEPH 不受影响（沉默乐团对 L5 不扣）
    assert sorted(workday.fighters_for(dict(h, metaId=100019), ags, armor, set(), {"group@53": "TIPERERTH2"})) == [1, 2, 3, 4, 5]
    met = {}
    here = [dict(ags[0], passage="group@53"), dict(ags[1], passage="group@1")]
    workday.note_met(met, here, [h])
    assert met == {21: {1}}
    workday.note_met(met, here, [])          # 回了收容室：下次出逃重新算
    assert met == {}
    team = [1, 2, 3, 4]
    t = lambda sps, m: hod10.team_ready([A(i + 1, sp=x, **L5) for i, x in enumerate(sps)], team, m)
    assert t((70, 70, 70, 70), 100019) and not t((70, 70, 70, 70), 100056)
    assert t((100, 96, 95, 40), 100056) and not t((100, 96, 80, 40), 100056)
    # 放 CENSORED：没有不恐慌的放法（provoke_panic），但恐慌后自杀（W 最高）/开收容室（P 最高）的人不派
    cen = {"id": 21, "metaId": 100056, "risk": "ALEPH", "qliphoth": 2, "qliphothMax": 2, "workable": True}
    st = lambda **k: {**{"R": 90, "W": 90, "B": 90, "P": 90}, **k}
    ps = [A(1, sp=100, stats=st(W=99), **L5), A(2, sp=100, stats=st(P=99), **L5), A(3, sp=100, stats=st(B=99), **L5), A(4, sp=100, **L5)]
    M = {str(i): {"21": {"R": 0.45, "W": 0.68, "B": 0.35}} for i in range(1, 5)}
    aid, w, p, ev = hod10.provoke_pick(ps, cen, M)
    assert aid == 3 and ev["drops"] >= 1.9
    assert hod10.provoke_pick(ps, cen, M, exclude={3})[0] == 4 and hod10.provoke_pick(ps[:2], cen, M) is None


def test_run8_703_kids_after_clear():
    """第 8 周目第 36 天第 1 次：703 打完后 CENSORED 的子体没人打（派人循环不认 child），照常派工死 6 人。现在先集中清掉再派工。
    CENSORED 的击杀队在它门外的走廊等（主房间走过去 13–16 秒）。"""
    L5 = dict(lvl=5, R=5, W=5, B=5, P=5, sef="MALKUT", maxSp=100)
    kid = lambda i, hp, p="group@53": {"id": i, "kind": "child", "metaId": 0, "risk": "ALEPH", "name": "<color=#FF0000>「CENSORED」</color>",
                                       "hp": hp, "passage": p, "sefira": "TIPERERTH2"}
    mom = {"id": 21, "kind": "creature", "metaId": 100056, "risk": "ALEPH", "hp": 900, "passage": "group@53", "sefira": "TIPERERTH2"}
    hs = [kid(1, 213), kid(2, 194), kid(3, 0)]
    assert [h["id"] for h in workday.kids_to_fight(hs)] == [2, 1] and workday.kids_to_fight(hs + [mom]) == []
    assert workday.kids_to_fight(hs + [dict(mom, hp=0)])                                    # 本体刚打死，还没回收容室
    assert workday.censored_kids(hs[0], hs) == 2                                            # 死掉的不算
    assert workday.out_sefiras(hs, {"group@53": "TIPERERTH2"}) == {"TIPERERTH2"} and not workday.out_sefiras([kid(3, 0)], {"group@53": "TIPERERTH2"})
    met = {}
    workday.note_met(met, [A(1, passage="group@53", **L5)], [kid(1, 213)])
    assert met == {1: {1}}
    ags = [A(i, sp=sp, **L5) for i, sp in ((1, 100), (2, 85), (3, 60), (4, 90))]
    f = lambda **k: sorted(workday.fighters_for(kid(2, 194), ags, {i: 3 for i in range(1, 9)}, set(), {"group@53": "TIPERERTH2"}, kids=2, **k))
    assert f() == [1, 2, 4] and f(met={3}) == [1, 2, 3, 4]                                         # 别的部门也能来；见过的不再扣 30%
    assert workday.fight_group(kid(1, 1)) == workday.KID_GROUP
    out = workday.retreaters([A(1, sp=20, **L5), A(2, sp=60, **L5)], {1: 2, 2: 2}, hs)
    assert out == [1]
    assert workday.cell_hall("Tiphereth2-left-way2@creature") == "group@53" and workday.cell_hall(None) is None
    assert knowledge.HOD10_ALL[100056]["stage"] == "door"


def test_run8_aleph_doors():
    """第 32 天三扇门都不出 ALEPH（CreatureGenInfo）：不挂收集日，有能收的候选时不重抽；全被拦照旧重抽。粉红小分队、尸山仍是 never。"""
    from lobotomy_ctl import extract_risk as xr
    assert not schedule.aleph_possible(32) and all(schedule.aleph_possible(d) for d in (33, 36, 37, 38, 40, 42, 43))
    ds = schedule.days(8)
    assert [n for n, d in ds.items() if d.aleph_hunt and n >= 28] == [28, 33, 36, 37, 38, 40, 42, 43]
    by_code = {c.get("code"): i for i, c in knowledge.codex().items()}
    fac = [by_code[c] for c in ("O-03-89", "O-03-93")]
    junk = [{"code": "O-04-66"}, {"code": "T-02-71"}, {"code": "F-01-87"}]
    assert not story.aleph_reroll(junk, 32, False, facility=fac, free=True)
    assert story.aleph_reroll(junk, 33, False, facility=fac, free=True)
    assert xr.tier(100064) == xr.NEVER and xr.tier(100042) == xr.NEVER


def test_run8_waw_bench():
    """704 日护甲不够：排名低的人待命，主力只数已部署的（Rules.MainAgents）。5 件 20 人、6 件 24、7 件 28、8 件 32。"""
    assert [schedule.max_deploy(k) for k in (5, 6, 7, 8)] == [20, 24, 28, 32]
    for k in range(2, 10):
        n = schedule.max_deploy(k)
        assert schedule.waw_needed(n) <= k < schedule.waw_needed(n + 1)
    st = lambda i: {"R": 100 - i, "W": 90, "B": 90, "P": 70}
    ags = [A(i, lvl=5, R=5, W=5, B=5, P=5, stats=st(i)) for i in range(1, 31)]
    inv = [{"instanceId": 100 + k, "id": 300047, "type": "ARMOR", "grade": "4", "owner": None, "requires": {}} for k in range(5)]
    assert prepare.bench_plan(ags, inv) == list(range(21, 31))
    assert prepare.bench_plan(ags, inv * 2) == [] and prepare.bench_plan(ags, inv[:3]) is None
    # 护甲配给插件认的主力：等级相同按数值总和，不按等级和
    assert [a for a, _ in prepare.plan_equip(list(reversed(ags)), inv, "ARMOR")] == [1, 2, 3, 4, 5]

    class X:
        def __init__(self): self.calls, self.said, self.notes = [], [], []
        def try_call(self, cmd, **a): self.calls.append((cmd, a)); return "ok"
        def say(self, m): self.said.append(m)
        def note(self, m): self.notes.append(m)
    x, benched = X(), set()
    state = {"prepare": {"agents": ags, "startBlockers": ["... main agents below: ... (12/15 main agents: more than half)"]}}
    worn = [dict(inv[0], owner=30)] + inv[1:]
    assert prepare._bench(x, state, worn, benched) and benched == set(range(21, 31))
    assert x.calls[0] == ("equip.unset", {"equipment": 100}) and sum(c == "agent.unassign" for c, _ in x.calls) == 10
    assert not prepare._bench(X(), state, inv, benched)                        # 只减一次
    assert not prepare._bench(X(), {"prepare": {"agents": ags}}, inv, set())   # 插件没拒绝就不减


def test_run8_knight_farm():
    """绝望骑士：盈泪之剑没买时普通日派工攒 PE；买满、703/核心/黄昏日不碰；被祝福的人当天待在收容室。"""
    from lobotomy_ctl.play import workvalue as wv
    assert wv.ego_need([100048], {}) == {} and wv.armor_farm(100048, wv.ego_need([100048], {}, farm=True))
    assert wv.armor_farm(100048, wv.ego_need([100048], {300048: 1}, farm=True))          # 护甲有了还差武器（704 输出）
    assert wv.ego_need([100048], {300048: 1, 200048: 1}, farm=True) == {}
    assert prepare.farm_armor_level(100048, {}) == 4 and prepare.farm_armor_level(100048, {300048: 1}) is None
    kn = {"id": 27, "metaId": 100048, "risk": "WAW", "sefira": "GEBURAH", "qliphoth": 0, "qliphothMax": 0, "workable": True}
    ag = [A(1, lvl=5, R=5, W=5, B=5, P=5, sef="GEBURAH", combat={"defenseLevel": 4, "defense": {"R": 0.6, "W": 0.6, "B": 0.6, "P": 1.0}})]
    M = {"1": {"27": {"R": 0.1, "W": 0.6, "B": 0.75, "P": 0.5}}}
    kw = dict(over={}, taken=set(), worked_level={}, meltdown_level=3, locked={})
    assert workday.pick_work(ag, [kn], M, need_pe={}, **kw) == []
    got = workday.pick_work(ag, [kn], M, need_pe=wv.ego_need([100048], {}, farm=True), **kw)
    assert [(g[0], g[1], g[2]) for g in got] == [(1, 27, "B")]
    assert workday.pick_work(ag, [dict(kn, peBoxes=70)], M, need_pe=wv.ego_need([100048], {}, farm=True), **kw) == []   # PE 够了就停
    # 碧蓝新星：武器 222 PE、第 37 天有 192；只有 W5 B5、自律 ≥78 的人能做，攒到 594（甲 + 武器 ×2）就停
    star = {"id": 22, "metaId": 100058, "risk": "ALEPH", "sefira": "GEBURAH", "qliphoth": 2, "qliphothMax": 2, "workable": True, "peBoxes": 192}
    need = wv.ego_need([100058], {300058: 1}, farm=True)
    assert 100058 not in wv.ego_need([100058], {300058: 1}) and wv.ego_need([100058], {300058: 1, 200058: 1}, farm=True) == {}
    ok = dict(ag[0], stats={"R": 100, "W": 128, "B": 100, "P": 92}, hp=110, maxHp=110, sp=128, maxSp=128,
              combat={"defenseLevel": 5, "defense": {"R": 0.5, "W": 0.2, "B": 0.5, "P": 1.5}})
    M2 = {"1": {"22": {"R": 0.2, "W": 0.75, "B": 0.2, "P": 0.6}}}
    kw2 = dict(over={}, taken=set(), worked_level={}, meltdown_level=3, locked={})
    assert [g[:3] for g in workday.pick_work([ok], [star], M2, need_pe=need, **kw2)] == [(1, 22, "W")]
    assert workday.pick_work([ok], [dict(star, peBoxes=594)], M2, need_pe=need, **kw2) == []
    assert workday.pick_work([dict(ok, W=4)], [star], M2, need_pe=need, **kw2) == []
    assert workday.pick_work([ok], [star], M2, need_pe={}, **kw2) == []
    d31, d37 = schedule.day(31), schedule.day(37)
    assert workday.farm_day(d31, False, False, False)
    assert not workday.farm_day(d31, True, False, False)      # 704 进行中：上限 9，午夜
    assert not workday.farm_day(d31, False, False, True) and not workday.farm_day(d37, False, True, False)

    class Cx:
        ov, notes, day = {}, [], 31
        def __init__(self): self.c, self.said = None, []
        def say(self, m): self.said.append(m)
        def log(self, *a): pass
    w = workday.Workday(Cx())
    w._safe_room = lambda a, hp: "G-way1@creature"
    s = {"creatures": [dict(kn, feeling="NONE")], "hostiles": []}
    acts, taken = [], set()
    w._hide_blessed(s, [dict(ag[0], state="MANAGE", target=27)], acts, taken)
    assert not taken
    s["creatures"][0]["feeling"] = "GOOD"
    w._hide_blessed(s, [dict(ag[0], passage="group@30")], acts, taken)
    assert taken == {1} and acts == [("agent.move", {"agent": 1, "passage": "G-way1@creature"})] and w.blessed == {27: 1}
    s["creatures"][0]["feeling"] = "NONE"
    taken = set()
    w._hide_blessed(s, [dict(ag[0], passage="G-way1@creature")], [], taken)
    assert taken == {1}


def test_run8_703_crew():
    """703 部署：只上 k 人；武器按对碧蓝新星、护甲按白抗分配；放碧蓝新星 W4、放 CENSORED 的人黑抗最好；集合够人才放；乐章 1 先不上。"""
    from lobotomy_ctl.play import hod10, prepare
    ags = [A(i, lvl=5, R=5, W=5, B=5, P=5, maxSp=90 + i, maxHp=100) for i in range(1, 21)] \
        + [A(40, lvl=5, R=5, W=4, B=4, P=5, maxSp=80), A(41, lvl=5, R=5, W=5, B=5, P=5, maxSp=85, maxHp=140, stats={"R": 140, "W": 85, "B": 90, "P": 90})]
    crs = [{"id": 1, "metaId": m} for m in (100019, 100058, 100056)]
    inv = [{"instanceId": 100 + i, "id": 200000, "name": "w", "type": "WEAPON", "grade": "3", "owner": i, "requires": {}} for i in range(1, 21)] \
        + [{"instanceId": 300 + i, "id": 300000, "name": "a", "type": "ARMOR", "grade": "3", "owner": i, "requires": {}} for i in range(1, 21)]
    c = prepare.drain_crew(ags, inv, crs, k=16)
    assert len(c["crew"]) == len(set(c["crew"])) == 16 and {40, 41} <= set(c["crew"])
    assert c["prov_b"] == 40 and c["prov_c"] == 41 and c["upgrade"] == [(40, "B", 5)]
    assert all(set(c["equip"][i]) == {"WEAPON", "ARMOR"} for i in c["crew"])
    insts = [i for e in c["equip"].values() for i in e.values()]
    assert len(insts) == len(set(insts)) == 32 and set(c["assign"]) == set(c["crew"])
    assert prepare.drain_crew(ags, inv, crs[:1], k=16) is None          # 没有碧蓝新星：不减员
    x = {"metaId": 100019, "qliphoth": 2}
    assert not hod10.final_drop(x) and hod10.final_drop(dict(x, qliphoth=1)) and hod10.final_drop({"metaId": 100056, "qliphoth": 2})
    t = [A(i, passage="m" if i < 5 else "x") for i in range(1, 6)]
    assert hod10.staged(t, [1, 2, 3, 4, 5], "m") and not hod10.staged(t, [3, 4, 5], "m")
    he = dict(combat={"weaponDmg": ["B 10-12"], "defense": {"W": 0.9}, "defenseLevel": 3})
    good = dict(combat={"weaponDmg": ["B 10-12"], "defense": {"W": 0.4}, "defenseLevel": 5})
    pale = dict(combat={"weaponDmg": ["P 10-12"], "defense": {"W": 0.9}, "defenseLevel": 3})
    # 沉默乐团每人只在自己颜色的乐章上（P 6–32、B 32–48、W 48–62）：黑伤 32 秒前在外面等，24 秒出发赶得上；苍伤一开始就上；结束就走
    he, good, pale = (dict(A(i, sp=90, maxSp=100), **x) for i, x in enumerate((he, good, pale), 1))
    assert hod10.orchestra_role(he, 5, 5) == "wait" and hod10.orchestra_role(he, 27, 5) == "go" and hod10.orchestra_role(he, 48, 0) == "leave"
    assert hod10.orchestra_role(pale, 5, 5) == "go" and hod10.orchestra_role(pale, 32, 0) == "leave"
    w3 = dict(he, combat=dict(he["combat"], weaponDmg=["W 10-12"]))
    assert hod10.orchestra_role(w3, 58, 0) == "go" and hod10.orchestra_role(dict(w3, sp=50), 58, 0) == "leave" and hod10.orchestra_role(dict(w3, sp=50), 50, 0) == "go"
    assert hod10.orchestra_role(dict(good, sp=5), 33, 0) == "leave"          # 再挨一下就恐慌：先走（终章杀所有恐慌的人）


def test_run8_703_front_verdict():
    """703 打不成时：死守在外打不死且有额度 -> 重开；没死人 -> 留一次重开给日常；没额度 -> 放弃当天、转日常。"""
    from lobotomy_ctl.play import hod10
    assert hod10.front_verdict(2, True) == "restart" and hod10.front_verdict(1, True) == "restart" and hod10.front_verdict(0, True) == "drop"
    assert hod10.front_verdict(2, False) == "restart" and hod10.front_verdict(1, False) == "drop"
    low = hod10.laggards([A(23, hp=47, maxHp=105, sp=42, maxSp=109, passage="T-rightdown-way3@creature"), A(1)], 0.9)
    assert len(low) == 1 and "a23" in low[0] and "T-rightdown-way3@creature" in low[0]


def _front_day(agents, restarts=2):
    class C:
        def call(self, cmd, **a):
            return {"missions": [{"id": 703, "state": "inProgress", "success": {"current": 0, "goal": 3}}]} if cmd == "mission.list" else {}
    class X:
        c, ov, notes, day = C(), {}, [], 36
        def __init__(self): self.said = []
        def say(self, m): self.said.append(m)
        def log(self, *a): pass
        def note(self, *a): pass
    w = workday.Workday(X())
    w.h10, w.h10_cleared, w.h10_mission, w.h10_metas, w.front_on = True, False, 703, {100019, 100058, 100056}, True
    w.restarts_left, w.front_checked, w.drain_checked = restarts, True, True
    w.main_room = {"MALKUT": "group@1", "CHESED": "group@62"}
    w.sef_of = {"group@1": "MALKUT", "group@62": "CHESED"}
    w.h10_teams = {m: [a["id"] for a in agents] for m in w.h10_metas}
    return w


def _front_crs(q=2):
    return [{"id": 31, "metaId": 100019, "name": "沉默乐团", "risk": "ALEPH", "sefira": "CHESED", "qliphoth": q, "qliphothMax": 2, "workable": False},
            {"id": 22, "metaId": 100058, "name": "碧蓝新星", "risk": "ALEPH", "sefira": "CHESED", "qliphoth": 2, "qliphothMax": 2, "workable": True},
            {"id": 21, "metaId": 100056, "name": "CENSORED", "risk": "ALEPH", "sefira": "CHESED", "qliphoth": 2, "qliphothMax": 2, "workable": True}]


def test_run8_703_front_never_hangs():
    """第 33 天第 2 次：23 号躲在收容室不回精神、能源达标后沉默乐团不能再放，空等到 2700 秒。现在：先打阶段没有推进 FRONT_WAIT_S 就放弃，
    目标不够也放弃；放弃后 h10 关掉、转日常；闲人去主房间（不待在收容室）。"""
    from lobotomy_ctl.play import hod10
    ags = [A(23, sef="MALKUT", hp=47, maxHp=105, sp=42, maxSp=109, passage="T-rightdown-way3@creature")] + [A(i, sef="MALKUT", sp=100, maxSp=100, passage="group@1") for i in range(1, 6)]
    w = _front_day(ags, restarts=1)
    s = lambda t: {"creatures": _front_crs(), "agents": ags, "hostiles": [], "playTime": t, "bullets": {"current": 14, "max": 14}}
    acts = []
    assert w._hod10(s(10), ags, [], acts, set()) is True and w.front
    assert ("agent.move", {"agent": 23, "passage": "group@1"}) in acts, acts
    assert w._hod10(s(10 + hod10.FRONT_WAIT_S), ags, [], [], set()) is True
    assert w._hod10(s(11 + hod10.FRONT_WAIT_S), ags, [], [], set()) is False
    assert not w.h10 and not w.front and w.front_restart is None and any("今天放弃" in m and "a23" in m for m in w.ctx.said)
    w = _front_day(ags, restarts=2)                  # 额度够（重开后还剩 1 次）：重开
    w._hod10(s(10), ags, [], [], set())
    w._hod10(s(11 + hod10.FRONT_WAIT_S), ags, [], [], set())
    assert "day.restart" in w.front_restart
    w = _front_day(ags, restarts=2)                  # 能源已达标：沉默乐团不再放，今天不可能三只 -> 直接放弃，不重开不空等
    w.quota_at = 5.0
    assert w._hod10(s(10), ags, [], [], set()) is False and not w.h10 and w.front_restart is None
    w = _front_day(ags, restarts=2)                  # 同一只两次没打死
    w.front_tries = {31: hod10.FRONT_TRIES}
    assert w._hod10(s(10), ags, [], [], set()) is True and w.front_restart


def test_run8_703_crew_day_no_overtime():
    """703 减员日（16/32 人）能源达标就收工（第 33 天重跑 play 又从 L5 加班到 L6）；人齐或没有 703 的日子照常。"""
    assert workday.crew_day((703, 505), 16, 32) and not workday.crew_day((703,), 32, 32) and not workday.crew_day((505,), 16, 32)
    assert not workday.crew_day((703,), 16, None)
    assert not workday.crew_day((704, 703), 20, 32, [{"id": 703, "state": "cleared"}])       # 704 日护甲不够减员：照常加班
    assert workday.crew_day((704, 703), 16, 32, [{"id": 703, "state": "inProgress"}])


def test_run8_keeper_stays_during_ordeal():
    """第 35 天 t=183–248：CENSORED 两个留守人都去打正午，熔毁时没人在岗。现在考验时留一个能做完的人（post_guards），敌人进本部门才动手。"""
    crs = [{"id": 21, "metaId": 100056, "risk": "ALEPH", "sefira": "TIPERERTH2", "qliphoth": 2}]
    sof = {"group@51": "TIPERERTH2", "group@35": "YESOD"}
    ags = [A(2, lvl=5, R=5, W=5, B=5, P=5, passage="group@35"), A(18, lvl=5, R=5, W=5, B=5, P=5, passage="group@51")]
    k = {"TIPERERTH2": [2, 18]}
    assert workday.post_guards(ags, crs, k, sof) == {18: "TIPERERTH2"}              # 在岗的那个
    assert workday.post_guards(ags, crs, k, sof, {2: "TIPERERTH2"}) == {2: "TIPERERTH2"}        # 定了就不来回换
    assert workday.post_guards([dict(ags[0]), dict(ags[1], dead=True)], crs, k, sof) == {2: "TIPERERTH2"}
    assert workday.post_guards(ags, [dict(crs[0], escaped=True)], k, sof) == {}
    assert workday.post_guards(ags, [dict(crs[0], metaId=100007)], k, sof) == {}


def test_run8_keeper_by_reach():
    """第 35 天 t=248：沉默乐团熔毁，赫塞德三名本部门员工都在别处干活，派来的人剩 4.7 秒才开工。留守看此刻赶不赶得到；派了就留着。"""
    from lobotomy_ctl import realtime as rt
    x = {"id": 31, "metaId": 100019, "risk": "ALEPH", "sefira": "CHESED", "qliphoth": 2}
    def ag(i, t, st="IDLE"): return dict(A(i, lvl=5, R=5, W=5, B=5, P=5, sef="CHESED", state=st), _t=t)
    old = rt.travel_s
    rt.travel_s = lambda a, c, sof=None: a["_t"]
    try:
        far = [ag(6, 20, "MANAGE"), ag(20, 50, "WORKING"), ag(24, 55), ag(11, 45)]
        assert workday.out_of_reach(x, far, {}) and not workday.out_of_reach(x, far + [ag(9, 10)], {})
        assert workday.melt_keepers(far, [x]) == {}                                  # 旧判断：有本部门员工就不留
        k = workday.melt_keepers(far, [x], {}, {})
        assert k == {"CHESED": [11]}, k                                              # 有空的人里最近的
        assert workday.melt_keepers(far + [ag(9, 10)], [x], {}, {}) == {}
        assert workday.melt_keepers(far + [ag(9, 10)], [x], k, {}) == k
    finally:
        rt.travel_s = old


def test_run8_melt_redirect():
    """第 35 天 18 号：镇压路上被派去熔毁，先把到正午那只的路走完才折回（Execute 只在 !IsMoving 时寻路），多花约 35 秒。
    走路中的人先移动到那间收容室（重新寻路），下一轮派工；改道期间别人不再接这个熔毁。"""
    w = _front_day([])
    w.prev_x = {1: ("group@1", 3.0), 2: ("group@1", 3.0)}
    assert w._walking(A(18, state="SUPPRESS_CREATURE")) and w._walking(A(1, passage="group@1", x=4.0)) and not w._walking(A(2, passage="group@1", x=3.0))
    w._melt_agents = {}
    w.melt_redirect = {18: (31, "P"), 19: (21, "W")}
    acts, taken = [], set()
    assert w._redirect([A(18), A(19, panic=True)], acts, taken) == {31}
    assert acts == [("agent.work", {"agent": 18, "creature": 31, "work": "P"})] and taken == {18} and w.melt_redirect == {}


def test_run8_703_orchestra_estimate():
    """沉默乐团只在各自乐章吃一种颜色：没有苍/黑/白够用的队打不死；外圈集合点在乐章 1 范围外、5 秒左右走到。"""
    from lobotomy_ctl.play import hod10
    def mk(i, ty, lo, hi): return dict(A(i, lvl=5, R=5, W=5, B=5, P=5, sp=110, maxSp=110), weapon="?",
                                       combat={"weaponDmg": [f"{ty} {lo}-{hi}"], "attackLevel": 4, "defenseLevel": 4, "defense": {"R": 1, "W": .6, "B": 1, "P": 1}})
    black = [mk(i, "B", 12, 18) for i in range(1, 13)]
    red = [mk(i, "R", 12, 18) for i in range(1, 17)]
    e, r = hod10.orchestra_estimate(black), hod10.orchestra_estimate(red)
    assert e["by"]["B"] > 0 and not e["by"].get("P") and r["total"] == 0 and not r["ok"]
    both = hod10.orchestra_estimate(black + [mk(20, "P", 12, 18), mk(21, "W", 12, 18)])
    assert both["by"]["P"] > 0 and both["by"]["W"] > 0 and both["total"] > e["total"]
    from lobotomy_ctl import realtime as rt
    out = hod10.outer_stage("group@62", {p: "CHESED" for p in rt.map_graph()[2]})
    assert out and out[0] != "group@62" and out[1] < 10


def test_run8_tiphereth_burst_flow():
    """505 齐射（第 8 周目第 38 天前）：L8 槽 12/13 停日常，先走进收容室站好，够 14+1 人才同一批开工；第 7 周目两次是路上的工作先把槽顶满。"""
    from lobotomy_ctl.play import midnight as mn
    metas = [100007, 100020, 100036, 100052, 100027, 100103, 100102, 100011, 100037, 100043, 100016, 100060, 100057, 100065, 100047,
             100022, 100049, 100061, 100058, 100048]
    crs = [{"id": i, "metaId": m, "name": f"c{m}", "risk": "ALEPH" if m == 100058 else "HE", "sefira": "CHESED", "qliphoth": 2, "qliphothMax": 2,
            "workable": True, "state": "WAIT"} for i, m in enumerate(metas, 101)]
    ags = [A(i, lvl=5, R=5, W=5, B=5, P=5, passage="group@1" if i % 2 else "group@62", sef="MALKUT") for i in range(1, 31)]
    w = _front_day(ags)
    w.h10, w.front_on, w.keepers, w.need_pe, w.armor, w.weapon, w.iso = False, False, {}, set(), {}, {}, {"MALKUT": ["spare@creature"]}
    w.cell_of = {x["id"]: f"cell{x['id']}@creature" for x in crs}
    M = {str(a["id"]): {str(x["id"]): {k: 0.8 for k in "RWBP"} for x in crs} for a in ags}
    s = {"coreSuppression": "TIPERERTH1", "meltdownLevel": 8, "meltdownGauge": 12, "meltdownMax": 13, "agents": ags, "creatures": crs,
         "hostiles": [], "playTime": 600.0, "bullets": {"current": 0, "unlocked": []}}
    def tick():
        acts, tk = [], set()
        w._matrix = M
        w.stage = mn.stage_keep(w.stage, ags, crs, set())
        tk |= {a for a, _ in w.stage.values()}
        w._burst(s, ags, [], acts, tk)
        return acts
    acts = tick()
    moves = [p for c, p in acts if c == "agent.move"]
    assert len(moves) == 14 + mn.BURST_MARGIN and not w.burst_fired and not any(c == "agent.work" for c, _ in acts), acts
    assert len({p["passage"] for p in moves}) == len(moves), w.stage
    for p in moves[:14]:
        next(a for a in ags if a["id"] == p["agent"])["passage"] = p["passage"]
    s["playTime"] = 610.0
    acts = tick()
    assert not w.burst_fired and len([1 for c, p in acts if c == "agent.move" and p["passage"] == "spare@creature"]) == 13     # 只差富余的 1 份；闲人清出主房间
    for p in moves:
        next(a for a in ags if a["id"] == p["agent"])["passage"] = p["passage"]
    for a in ags:
        if a["passage"] in ("group@1", "group@62"):
            a["passage"] = "spare@creature"
    s["playTime"] = 620.0
    acts = tick()
    assert w.burst_fired and len([1 for c, _ in acts if c == "agent.work"]) == 17, acts
    # 放完还没过关：站着的人做完原地再开；开工中的不动
    s.update(meltdownLevel=9, meltdownGauge=5)
    w.midnight_seen = True
    ags[moves[0]["agent"] - 1].update(state="MANAGE", target=next(c for c, (a, _) in w.stage.items() if a == moves[0]["agent"]))
    assert not any(c == "agent.work" for c, _ in tick())          # 3 秒内不对同一人重复发命令（状态还没变）
    w.t_wall.clear()
    assert len([1 for c, _ in tick() if c == "agent.work"]) == 16


def test_run8_assign_under_tiphereth_core():
    """提法列特核心日：提法列特 1/2 不能分人，赶出来的 8 名 L5 分到别的部门；某个部门拒绝就跳过它接着分（以前拒绝一次就退出）。"""
    from lobotomy_ctl.play import prepare
    secs = {k: [] for k in ("MALKUT", "TIPERERTH1", "TIPERERTH2", "CHESED", "CHOKHMAH")}
    spare = [A(i, lvl=5) for i in range(1, 9)]
    class X:
        def call(self, cmd, **a):
            return {"prepare": {"coreSuppression": "TIPERERTH1", "spareAgents": list(spare), "agents": [],
                                "sefiras": [{"sefira": k, "allocateMax": 5, "agents": v} for k, v in secs.items()]}}
        def try_call(self, cmd, agent, sefira):
            assert not sefira.startswith("TIPERERTH")
            if sefira == "CHESED":
                return None
            secs[sefira].append(agent)
            spare[:] = [a for a in spare if a["id"] != agent]
            return {}
        def say(self, *a): pass
    prepare._assign(X(), {})
    assert not spare and len(secs["MALKUT"]) == 4 and len(secs["CHOKHMAH"]) == 4, secs
    assert prepare.core_closed("HOD") == {"HOD"} and prepare.core_closed(None) == {None}


def test_run8_panic_before_day_end():
    """第 8 周目第 40 天：收工时还在恐慌的人会死（OnStageEnd）-> 先等他恢复，最多 90 秒；熔毁同损失、同样近时先派不会恐慌的人。"""
    from lobotomy_ctl import realtime
    a = {"id": 24, "panic": True, "dead": False}
    assert workday.panic_wait([a], 0) and not workday.panic_wait([a], 91)
    assert not workday.panic_wait([dict(a, dead=True), {"id": 1}], 0)
    cr = {"id": 31, "metaId": 100019, "qliphoth": 2, "risk": "ALEPH", "sefira": "CHESED"}
    base = {"level": 5, "R": 5, "W": 5, "B": 5, "P": 5, "hp": 110, "maxHp": 110, "maxSp": 130, "state": "IDLE", "sefira": "CHESED"}
    idle = [dict(base, id=24, sp=38), dict(base, id=7, sp=130, combat={"defense": {"R": 1, "W": 0.2, "B": 1, "P": 1}})]
    pk = realtime.min_escape_pick(cr, idle, {str(i): {"31": {"P": p}} for i, p in ((24, 0.51), (7, 0.5))})
    assert pk["agent"] == 7 and pk["panic"] < 0.5, pk


def test_run8_rabbit_test():
    """兔子实测：L2–L3、场上干净、有重开额度才开始；清完场才点；离场并确认部门能进后才恢复派工，成功写标记文件。"""
    import tempfile
    from pathlib import Path
    from lobotomy_ctl.play import midnight
    from types import SimpleNamespace as NS
    sef = {"hodmain": "HOD", "malmain": "MALKUT"}
    st = {"squads": 1, "rabbits": 16, "energy": 225, "off": 80, "calls": [], "texts": ["1/4"]}

    def call(cmd, **kw):
        st["calls"].append((cmd, kw))
        if cmd == "ui.buttons":
            return [{"id": n, "path": f"W/RabbitProtocolWindow/{n}"} for n in ("RabbitProtocolInput", "SefiraSlot (3)", "Confirm")]
        if cmd == "ui.texts":
            return [{"text": x} for x in st["texts"]]
        if cmd == "reflect.get":
            return st["squads"] if "Squads" in kw["path"] else st["rabbits"]
        if cmd == "manage.state":
            return {"energy": st["energy"], "officersAlive": st["off"], "agents": []}
        return "ok"

    def mk(f):
        ctx = NS(log=lambda *_: None, say=lambda *_: None, note=lambda *_: None, day=39)
        wd = NS(ctx=ctx, c=NS(call=call), over={}, sef_of=sef, main_room={"HOD": "hodmain", "MALKUT": "malmain"}, can_restart=True,
                keepers={}, _ticks=0, _inflight=lambda s: 0)
        wd._go = lambda acts, taken, a, dest, why: (acts.append((a["id"], dest)), taken.add(a["id"]))
        return wd, midnight.RabbitTest(wd, f)

    f = Path(tempfile.mkdtemp()) / "done.txt"
    wd, rt = mk(f)
    ag = {"id": 1, "state": "IDLE", "passage": "hodmain", "hp": 90}
    s = {"playTime": 100, "meltdownLevel": 2, "meltdownGauge": 3, "meltdownMax": 14, "energy": 300, "coreSuppression": "NONE",
         "creatures": [{"id": 9, "sefira": "HOD", "risk": "HE", "qliphoth": 2}], "agents": [ag]}
    for bad in ({"meltdownLevel": 4}, {"hostiles": [{"id": 5}]}, {"coreSuppression": "TIPERERTH1"}, {"meltdownGauge": 10}):
        assert rt.ready(dict(s, **bad), [ag]) is None
    acts: list = []
    rt.step(s, [ag], [], acts, set())
    assert rt.state == "evac" and acts == [(1, "malmain")] and wd.over["_no_normal_work"]
    assert not any(c[0] == "ui.click" for c in st["calls"])
    out = dict(ag, passage="malmain")
    rt.step(dict(s, playTime=110), [out], [], [], set())
    assert rt.state == "on" and rt.closed == {"HOD"}
    assert [c[1]["id"] for c in st["calls"] if c[0] == "ui.click"] == ["RabbitProtocolInput", "SefiraSlot (3)", "Confirm"]
    st["off"], st["squads"] = 70, 0
    rt.step(dict(s, playTime=130), [out], [], [], set())
    assert rt.state == "back" and wd.over.get("_no_normal_work") and not f.exists()
    rt.step(dict(s, playTime=133), [out], [], [], set())
    assert rt.state == "over" and not rt.closed and "_no_normal_work" not in wd.over and f.exists()
    assert mk(f)[1].state == "over"         # 测成过就不再测
    # 窗口数字对不上：不点确认，不写标记，恢复派工
    f.unlink()
    st["texts"], st["calls"] = ["0/4"], []
    wd, rt = mk(f)
    rt.step(s, [out], [], [], set())
    assert rt.state == "over" and "_no_normal_work" not in wd.over and not f.exists()
    assert not any(c[1].get("id") == "Confirm" for c in st["calls"] if c[0] == "ui.click")


def test_heal_main_nearest():
    """撤退回血去最近的主房间，不穿过有敌人的走廊（第 9 周目第 33 天哈林）。"""
    from lobotomy_ctl import realtime
    g = realtime.map_graph()
    sef_of = {p: "X" for p in g[2]}
    mains = {"MALKUT": "group@1", "CHESED": "group@60"}
    a = {"id": 1, "sefira": "MALKUT", "passage": "group@57", "x": 97.7}
    t, path = realtime.route(a, "group@1", sef_of)
    assert path[0] == "group@57" and path[-1] == "group@1" and abs(t - realtime.passage_travel_s(a, "group@1", sef_of)) < 1e-6
    far = {"MALKUT": "group@1", "YESOD": path[2]}
    assert workday.heal_main(a, far, sef_of, set()) == path[2]                       # 近的先，不看部门
    assert workday.heal_main(a, far, sef_of, {"group@57"}) == path[2]                # 自己这条走廊里有敌人不算
    assert workday.heal_main(a, far, sef_of, {path[1]}) is None                      # 都要穿过敌人 -> 收容室
    assert workday.heal_main(a, {"MALKUT": "group@1"}, sef_of, set(), {"MALKUT"}) is None
    assert workday.heal_main(dict(a, passage="nowhere"), {"MALKUT": "group@1"}, sef_of, set()) == "group@1"
    # 躲的收容室：地图上最近的、路上没敌人的；满屋都认不出位置时按部门顺序
    nodes = g[2]
    near, far_ = nodes["group@57"][0] + "@creature", nodes["group@1"][0] + "@creature"
    iso = {"MALKUT": [far_], "CHESED": [near]}
    assert workday.safe_room(a, iso, sef_of, {"group@40"}) == near
    assert workday.safe_room(a, iso, sef_of, {"group@40", near}) == far_
    assert workday.near_rooms(dict(a, passage="nowhere"), iso, sef_of, {"group@40"}, set(), set()) == []


def test_spore_shields():
    """蜂后孢子（回复子弹无效）：撑不过 9 跳的人打红盾；正在做它的人不算。"""
    ev = [{"type": "dmg", "agent": i, "src": "蜂后"} for i in (1, 2, 3)] + [{"type": "dmg", "agent": 4, "src": "棘刺公交"}]
    ag = [{"id": 1, "hp": 79, "maxHp": 79, "state": "IDLE", "combat": {"defense": {"R": 1.1}}},
          {"id": 2, "hp": 120, "maxHp": 120, "state": "IDLE", "combat": {"defense": {"R": 0.5}}},
          {"id": 3, "hp": 60, "maxHp": 90, "state": "MANAGE", "combat": {"defense": {"R": 1.0}}},
          {"id": 4, "hp": 10, "maxHp": 90, "state": "IDLE"}]
    assert [a["id"] for a in workday.spore_shields(ev, ag)] == [1]


def test_settled_at_end():
    """904、903 收工时才结算：进度够了就带理由收工；没够、别的类型照旧由插件拒绝。"""
    m = lambda cur, typ="CREATURES_IN_CONDITION_ALL", st="inProgress": [{"id": 904, "state": st, "success": {"type": typ, "goal": 1, "current": cur}}]
    assert workday.settled_at_end(m(1), 904) == "1/1" and workday.settled_at_end(m(0), 904) is None
    assert workday.settled_at_end(m(1, "SUPPRESS"), 904) is None and workday.settled_at_end(m(1), 903) is None


def test_queen_bee_farm():
    """蜂后（第 9 周目第 33 天）：只派自律高的人做洞察，一个熔毁等级一次，攒到 farm_pe 就停。"""
    from lobotomy_ctl.play import workday, workvalue as wv
    a = {"id": 1, "name": "a", "level": 5, "R": 5, "W": 5, "B": 5, "P": 5, "hp": 110, "maxHp": 110, "sp": 110, "maxSp": 110, "state": "IDLE",
         "sefira": "HOD", "stats": {"R": 110, "W": 110, "B": 128, "P": 100}, "combat": {"defenseLevel": 4, "defense": {"R": 0.8, "W": 0.8, "B": 0.8, "P": 1.5}}}
    x = {"id": 31, "metaId": 100026, "risk": "WAW", "qliphoth": 1, "qliphothMax": 1, "workable": True, "sefira": "CHESED", "peBoxes": 5}
    assert not knowledge.RULES[100026]["farm"]          # 第 36 天观察买满后关掉
    knowledge.RULES[100026]["farm"] = True
    need = wv.ego_need([100026], {}, farm=True)
    kw = dict(need_pe=need, over={"_risk": schedule.TRAIN_RISK}, taken=set(), locked={}, meltdown_level=3)
    go = lambda a, x, lv: workday.pick_work([a], [x], {"1": {"31": {"R": None, "W": None, "B": None, "P": None}}}, worked_level=lv, **kw)
    assert [(j[0], j[1], j[2]) for j in go(a, x, {})] == [(1, 31, "W")]
    assert go(a, x, {31: 3}) == [] and go(a, x, {31: 2})
    assert go(a, dict(x, peBoxes=90), {}) == []
    assert go(dict(a, stats={**a["stats"], "B": 100}), x, {}) == []
    knowledge.RULES[100026]["farm"] = False


def test_run8_chesed_core():
    """805：点亮的类型 ×5 进风险估计；跨槽满的工作按下一次可能点亮的类型选人；点亮类型的出逃/正午不打；L7 差几点能源时先不顶满槽。"""
    from lobotomy_ctl.play import chesed as ch
    assert ch.parse(["R", "B"]) == ch.parse([1, 3]) == {"R", "B"} and ch.parse(None) == frozenset()
    R = frozenset("R")
    assert ch.next_types(1, R) == {"W", "B"} and ch.next_types(2, R) == set("RWBP") == ch.next_types(6, R) and not ch.next_types(7, R)
    a = A(1, lvl=5, R=5, W=5, B=5, P=5)
    a["combat"] = {"defense": {"R": 0.8, "W": 0.5, "B": 0.8, "P": 1.5}, "defenseLevel": 4}
    b = ch.project([a], R)[0]
    assert b["combat"]["defense"] == {"R": 4.0, "W": 0.5, "B": 0.8, "P": 1.5} and a["combat"]["defense"]["R"] == 0.8
    hs = [{"id": 1, "kind": "ordeal", "ordealType": "MachineNoon", "hp": 9}, {"id": 2, "kind": "ordeal", "ordealType": "MachineDawn", "hp": 9},
          {"id": 3, "kind": "creature", "metaId": 100019, "hp": 9}, {"id": 4, "kind": "agent", "hp": 9}]
    assert ch.no_fight(hs, R) == {1}
    s = dict(meltdownLevel=7, meltdownGauge=11, meltdownMax=14, energy=1290, energyNeed=1300, creatures=[{"state": "WORKING"}])
    sick = dict(s, agents=[{"id": 1, "panic": True}])
    assert ch.panic_hold(dict(sick, meltdownLevel=8, energy=s["energyNeed"] - 5), 0) and not ch.panic_hold(dict(sick, meltdownLevel=8, energy=100), 0)
    assert not ch.panic_hold(dict(s, meltdownLevel=8, energy=s["energyNeed"] - 5, agents=[{"id": 1}]), 0)
    assert not ch.panic_hold(dict(sick, meltdownLevel=5, energy=s["energyNeed"]), 0)
    assert ch.fill_room(s, 1) == 1 and ch.fill_room(dict(s, energy=1200), 1) is None and ch.fill_room(dict(s, energy=1300), 1) is None
    assert ch.passed(dict(s, meltdownGauge=13), 7) and not ch.passed(dict(s, meltdownLevel=6), 6) and not ch.passed(dict(s, energy=900), 8)
    # 派工：白伤异想体，只有白抗好的人在白伤可能点亮时还能做
    weak = dict(a, id=1, sp=40, maxSp=110)
    good = dict(a, id=2, sp=110, maxSp=110, combat={"defense": {"R": 0.8, "W": 0.2, "B": 0.8, "P": 1}, "defenseLevel": 4})
    x = {"id": 9, "metaId": 100043, "risk": "HE", "sefira": "MALKUT", "workable": True, "state": "WAIT"}
    M = {str(i): {"9": {"W": 0.75}} for i in (1, 2)}
    pick = lambda ags: workday.pick_work(ags, [x], M, need_pe=set(), over={}, taken=set(), worked_level={}, meltdown_level=3, locked={})
    assert pick([weak]) and not pick(ch.project([weak], "RWBP")) and pick(ch.project([good], "RWBP"))[0][0] == 2


def test_run8_justice_1004():
    """1004：离正义 100 最近的人补到 10 + 3；他们的 P 工作先派，预计经验够了就恢复正常排序。"""
    from lobotomy_ctl.play import justice as ju
    st = {i: 105 for i in range(5)} | {10: 99, 11: 98, 12: 96, 13: 94, 14: 94, 15: 93, 16: 90, 17: 90, 18: 88, 19: 70}
    gap = ju.trainees(st)
    assert set(gap) == set(range(10, 18)) and gap[10] == 2 and ju.trainees({i: 101 for i in range(13)}) == {}
    ju.book(gap, 10, "W", 5)
    assert 10 in gap
    ju.book(gap, 10, "P", 2.4)
    assert 10 not in gap
    assert ju.open_([{"id": 1004, "state": "inProgress"}]) and not ju.open_([{"id": 1004, "state": "cleared"}])
    assert "核心日" in ju.line(st, True) and "5/10" in ju.line(st, False)
    a, b = A(1, lvl=5, R=5, W=5, B=5, P=5), A(2, lvl=5, R=5, W=5, B=5, P=5)
    x = {"id": 9, "metaId": 100043, "risk": "HE", "sefira": "MALKUT", "workable": True, "state": "WAIT"}
    M = {"1": {"9": {"W": 0.75, "P": 0.7}}, "2": {"9": {"W": 0.75, "P": 0.7}}}
    pick = lambda **k: workday.pick_work([a, b], [x], M, need_pe=set(), over={}, taken=set(), worked_level={}, meltdown_level=3, locked={}, **k)
    assert pick()[0][0] == 1 and pick(train_p={2: 3.0})[0][:3] == (2, 9, "P")


def test_vi_upgrades():
    ags = [{"id": 1, "R": 5, "W": 5, "maxHp": 90, "maxSp": 110}, {"id": 2, "R": 5, "W": 5, "maxHp": 110, "maxSp": 85},
           {"id": 3, "R": 4, "W": 5, "maxHp": 70, "maxSp": 110}, {"id": 4, "R": 5, "W": 5, "maxHp": 120, "maxSp": 120}]
    assert prepare.vi_upgrades(ags, 12) == [(2, "W", 6), (1, "R", 6)] and prepare.vi_upgrades(ags, 5) == []


def test_run8_hokma_core():
    """1005：和提法列特一样推到午夜再齐射，但 L10 那一槽也要满；再开前看 HP、精神；第 45 天不留普通日；惩罚期不回合式。"""
    from lobotomy_ctl.play import midnight as mn
    H = dict(coreSuppression="CHOKHMAH", meltdownLevel=8, meltdownGauge=10, meltdownMax=15)
    T = dict(H, coreSuppression="TIPERERTH1")
    assert mn.rush(H) and mn.rush(T) and mn.hokma(H) and not mn.hokma(T) and not mn.rush(dict(H, coreSuppression="CHESED"))
    assert mn.push_room(H, 0, False) == 4 and mn.burst_need(H, 4, False) == 1 + 15 + 15 and mn.burst_need(T, 4, False) == 1 + 15
    L9 = dict(H, meltdownLevel=9, meltdownGauge=13)
    assert mn.green_restart("Machine", L9, 2, True) and not mn.green_restart("Machine", dict(L9, coreSuppression="TIPERERTH1"), 2, True)
    assert not mn.green_restart("Machine", L9, 2, False) and not mn.green_restart("OutterGod", L9, 2, True)
    a = A(1, lvl=5)
    assert mn.again_ok(H, dict(a, hp=60, maxHp=100, sp=60, maxSp=100)) and not mn.again_ok(H, dict(a, hp=40, maxHp=100, sp=60, maxSp=100))
    assert mn.again_ok(T, dict(a, hp=10, maxHp=100, sp=60, maxSp=100))
    assert prepare.core_fallback(44, ("CHOKHMAH",), 3) and prepare.core_fallback(45, ("CHOKHMAH",), 3) is None
    from lobotomy_ctl.realtime import HybridLoop
    lp = HybridLoop.__new__(HybridLoop)
    assert not lp.stepping(dict(H, hostiles=[1], noPause=True, pausePenalty="Hokma")) and lp.stepping(dict(hostiles=[1]))


def test_hell_train_never_first():
    """第 12 周目第 14 天：黄泉列车（观察满）和两个观察没满的工具一起出现，选了列车，之后每 150 秒撞死人。"""
    from lobotomy_ctl.play import story
    train = {"index": 0, "metaId": 300102, "code": "T-09-86", "risk": "WAW", "observeLevel": 6}
    mirror = {"index": 1, "metaId": 300007, "code": "O-09-81", "risk": "ZAYIN", "observeLevel": 0}
    portrait = {"index": 2, "metaId": 300104, "code": "O-09-91", "risk": "HE", "observeLevel": 3}
    with active_run(10):
        for day in (4, 9, 14, 19, 29, 34, 39, 44):
            sc = {x["code"]: story.score_candidate(x, day, {}, {})[0] for x in (train, mirror, portrait)}
            assert max(sc, key=sc.get) != "T-09-86", (day, sc)
            scored = [(sc[x["code"]], x, []) for x in (train, mirror, portrait)]
            assert story.bad_tools_904(scored, day)                                             # 剩下的也不好：先重抽
            assert not story.bad_tools_904(scored + [(0, dict(portrait, metaId=300106, code="O-09-95", observeLevel=5), [])], day)  # 有好的就不重抽


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            with active_run(8 if "run8" in name else 7 if "run7" in name else 6 if "run6" in name else RUN5):
                fn()
            n += 1
            print("ok", name)
    print(f"{n} checks passed")
