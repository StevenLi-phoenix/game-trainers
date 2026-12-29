"""play/midnight.py 的 704 模式（打赢一次午夜）单元级检查（不需要游戏）：python client/tests/test_midnight.py
推熔毁模式（提法列特核心日）的检查在 test_play.py 的 test_run6_midnight_tactics。"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from lobotomy_ctl import knowledge  # noqa: E402
from lobotomy_ctl.play import hod10, midnight as mn  # noqa: E402

CX = knowledge.codex()


def weapon(name: str) -> dict:
    for x in CX.values():
        for g in x.get("ego") or []:
            if g.get("type") == "WEAPON" and g.get("name") == name and g.get("damage"):
                return g
    raise KeyError(name)


def F(i, name="不和", lvl=5, attack=4, hp=120, **kw):
    """击杀队员：WAW 武器（attackLevel 4），伤害串和插件 Ser.Combat 一样（"B 8-13"）。"""
    g = weapon(name)
    d = dict(id=i, name=f"a{i}", level=lvl, weapon=name, hp=hp, maxHp=120, sp=120, maxSp=120, state="IDLE", dead=False,
             panic=False, passage="group@2", sefira="MALKUT",
             combat={"attackLevel": attack, "defense": {"R": 0.8, "W": 0.8, "B": 0.8, "P": 1.5}, "weaponDmg": [f"{p['type']} {p['min']}-{p['max']}" for p in g["damage"]]})
    d.update(kw)
    return d


def U(i, t, hp, meta, passage="group@3", **kw):
    d = dict(id=i, kind="ordeal", ordealType=t, hp=hp, maxHp=hp, metaId=meta, defense=CX[meta]["defense"], passage=passage)
    d.update(kw)
    return d


def shrines():
    return [U(10 + k, "OutterGodMidnight_" + c, 6000, m, passage=f"group@{30 + k}")
            for k, (c, m) in enumerate(zip("RWBP", (2000121, 2000122, 2000123, 2000124)))]


MIX = ["不和", "不和", "月光", "猩红创痕", "荧光菌孢", "荧光菌孢", "荧光菌孢", "沉醉", "沉醉", "绿色枝干", "绿色枝干",
       "穿刺极乐", "郁蓝创痕", "余香"]


def team():
    fs = [F(i, n) for i, n in enumerate(MIX)]
    return fs, {a["id"]: 4 for a in fs}


def test_fight_day():
    assert mn.fight_day(704, True) and not mn.fight_day(704, False) and not mn.fight_day(703, True) and not mn.fight_day(None, True)


def test_eff_dps():
    """有效 DPS = 一次挥击的期望伤害（hod10.swing）× 防御 × 等级差（WAW 打 ALEPH 0.8）/ 实测间隔（hod10.swing_s）；负防御 = 回血。"""
    a = F(1, "不和")           # 列出 6 条伤害，一次挥击期望 12.55（旧算法按 41.5 全算，高估 3 倍）
    assert mn.weapon_delay(a) == hod10.swing_s(hod10.weapon_info("不和"))
    per = sum(d for _, d in mn.weapon_parts(a))
    assert 11 < per < 14
    assert abs(mn.eff_dps(a, {"B": 1}) - per * 0.8 / mn.weapon_delay(a)) < 1e-6
    assert mn.eff_dps(a, CX[2000123]["defense"]) < 0          # 黑龛吸收黑伤
    assert mn.eff_dps(F(2, "猩红创痕"), CX[2000121]["defense"]) < 0   # 红龛吸收红伤
    m = F(3, "月光")             # 普通挥击多半只出 W：白龛上是负的，黑龛上是正的
    assert mn.eff_dps(m, CX[2000122]["defense"]) < 0 < mn.eff_dps(m, CX[2000123]["defense"])
    assert mn.eff_dps(F(4, "不和", attack=5), {"B": 1}) > mn.eff_dps(a, {"B": 1})   # ALEPH 武器不打折
    assert mn.weapon_delay({"weapon": "没有这把"}) > 0
    assert mn.eff_dps({"combat": {}}, {"R": 1}) == 0


def test_fighters():
    fs, armor = team()
    low = F(99, lvl=3)
    noarm = F(98)
    dead = F(97, dead=True)
    got = {a["id"] for a in mn.fighters(fs + [low, noarm, dead], {**armor, 99: 4, 98: 3, 97: 4})}
    assert got == set(armor)
    # 紫色：HE 护甲也上；红龛还在时一下红 90 能打死的人先不上
    frail = F(96, hp=100, maxHp=100)
    frail["combat"] = dict(frail["combat"], defense={"R": 1.2})
    arm = {**armor, 98: 3, 96: 3}
    ids = lambda red: {a["id"] for a in mn.fighters(fs + [noarm, frail], arm, "OutterGod", red)}
    assert ids(True) == set(armor) | {98} and ids(False) == set(armor) | {98, 96}


def test_rest_room():
    rooms = {"MALKUT": "group@1", "HOD": "group@24"}
    assert mn.rest_room(F(1, passage="group@24"), rooms, set()) == "group@24"
    assert mn.rest_room(F(1, passage="group@24"), rooms, {"group@24"}) == "group@1"
    assert mn.rest_room(F(1), {}, set()) is None
    for r in rooms.values():      # 已经派去的主房间不换（来回折返）；那里变危险才换
        assert mn.rest_room(F(1, passage="group@2"), rooms, set(), None, r) == r
        assert mn.rest_room(F(1, passage="group@2"), rooms, {r}, None, r) != r


def test_estimate_and_decide():
    """代表性队伍（第 7 周目仓库里的 WAW 武器 14 把，L5、WAW 护甲）：绿色重开、紫色打、琥珀偏慢（有额度重开，没额度照打）。"""
    fs, armor = team()
    fs = mn.fighters(fs, armor)
    g = mn.estimate("Machine", [U(1, "MachineMidnight", 22000, 200004)], fs)
    assert not g["ok"] and g["deaths"] > 10
    assert mn.decide("Machine", g, True) == "restart" and mn.decide("Machine", g, False) == "end"
    p = mn.estimate("OutterGod", shrines(), fs)
    assert p["ok"] and p["secs"] <= mn.PURPLE_MAX_S, p
    # 死亡按第 37 天第 3 次的实测（558 秒 15 人）算：超过 5 人不打，主控要打就给 over["m704_max_deaths"]
    assert p["deaths"] > mn.PURPLE_MAX_DEATHS and mn.decide("OutterGod", p, True) == "restart"
    assert mn.decide("OutterGod", p, True, 99) == "fight" and mn.decide("OutterGod", p, False) == "end"   # 没有重开额度一律不打
    b = mn.estimate("Bug", [U(1, "BugMidnight", 7000, 200016), U(2, "BugMidnight", 7000, 200016)], fs)
    assert b["ok"] and b["secs"] > 0, b
    assert mn.decide("Bug", b, True) == ("fight" if b["secs"] <= mn.AMBER_MAX_S and b["deaths"] <= mn.AMBER_MAX_DEATHS else "restart")
    assert mn.decide("Bug", b, False) == "end"
    b1 = mn.estimate("Bug", [U(1, "BugMidnight", 3000, 200016)], fs)
    assert b1["secs"] < b["secs"] and mn.decide("Bug", b1, True) == "restart"       # 实测输出下一条残血虫也不够快
    # 人太少：打不动 -> 有额度重开，没额度强制收工
    few = mn.estimate("OutterGod", shrines(), fs[:2])
    assert not few["ok"] and mn.decide("OutterGod", few, True) == "restart" and mn.decide("OutterGod", few, False) == "end"
    assert mn.fight_timeout(400) == 800 and mn.fight_timeout(100) == 280


def test_near_tracker():
    """神龛 HP 掉到 70/40/10% 各触发一次 AttackNear（一次伤害事件一档）；苍龛也撤（眼睛被叫回来）。"""
    t = mn.NearTracker()
    r = U(1, "OutterGodMidnight_R", 6000, 2000121)
    p = U(2, "OutterGodMidnight_P", 6000, 2000124)
    assert t.update([r, p], 0) == []
    assert t.update([dict(r, hp=4100), dict(p, hp=4100)], 1) == [dict(r, hp=4100), dict(p, hp=4100)]   # <70%
    assert t.cooling(5) == {1, 2} and t.cooling(1 + mn.NEAR_HIDE_S) == set()
    assert t.update([dict(r, hp=4100)], 2) == []                     # 没掉血不触发
    hit = t.update([dict(r, hp=500)], 20)                           # 一下打穿 40% 和 10%：只记一档
    assert len(hit) == 1 and t.k[1] == 2
    assert len(t.update([dict(r, hp=450)], 40)) == 1 and t.k[1] == 3   # 回来再打一下才触发下一档
    assert t.update([dict(r, hp=100)], 60) == []
    assert t.k[2] == 1
    late = mn.NearTracker()        # 中途接手：HP 35% = 已过两档，下一次在 10%
    assert late.update([dict(r, hp=2100)], 0) == [] and late.k[1] == 2
    assert late.update([dict(r, hp=2000)], 1) == [] and len(late.update([dict(r, hp=500)], 2)) == 1


def test_purple_assign():
    fs, armor = team()
    fs = mn.fighters(fs, armor)
    sh = shrines()
    plan, focus = mn.purple_assign(sh, fs, None, set())
    assert focus == sh[0]["id"] and plan          # 红龛最先
    ids = {h["id"]: h for h in sh}
    for aid, sid in plan.items():   # 没有人被派去给神龛回血
        a = next(x for x in fs if x["id"] == aid)
        assert mn.eff_dps(a, ids[sid]["defense"]) >= mn.MIN_EFF
    # 焦点保持；撤离窗口里的神龛不派人
    plan2, f2 = mn.purple_assign(sh, fs, focus, {focus})
    assert f2 == focus and focus not in plan2.values()
    # 焦点死了换一座
    plan3, f3 = mn.purple_assign([h for h in sh if h["id"] != focus], fs, focus, set())
    assert f3 != focus and f3 is not None
    assert mn.purple_assign([], fs, focus, set()) == ({}, None)


def test_purple_fit_reach_spread():
    """第 8 周目第 37 天第 3 次：撤离的人精神只剩 26–60，又被派回黑龛走廊镇压恐慌的人，掉档的两下触手打死 11 人。"""
    a = F(1, hp=95, sp=113)
    live = set("RWPB")
    assert mn.fit(a, "B", {"B"}) and mn.fit(a, "W", live) and mn.fit(a, "R", live)
    assert not mn.fit(dict(a, sp=38), "B", {"B"}) and not mn.fit(dict(a, hp=87), "B", {"B"})   # 两下黑 0.8 × 110 = 88
    assert not mn.fit(dict(a, sp=45), "P", {"P", "W"}) and mn.fit(dict(a, sp=45), "P", {"P"})   # 白龛活着：留一下白的精神
    hard = dict(a, hp=86, combat=dict(a["combat"], defense={"P": 1.94}))
    assert not mn.fit(hard, "P", {"P"}) and mn.fit(dict(a, hp=86), "P", {"P"})                     # 艾西拉：苍抗 1.94，86 血
    # 打击范围：走廊外 21 还中（13 号，group@55 x=68），再远不算；收容室不算
    at = lambda p, x: dict(a, passage=p, x=x)
    assert mn.in_reach(at("group@54", 37), "group@54") and mn.in_reach(at("group@55", 61), "group@54")
    assert mn.in_reach(at(None, 49), "group@54") and not mn.in_reach(at("group@51", 0), "group@54")
    assert not mn.in_reach(at("Tiphereth2-right-way1@creature", 30), "group@54")
    rooms = {"T2": "group@51", "GEB": "group@55", "HOD": "group@24", "T1": "group@47"}
    assert "group@55" not in mn.safe_rooms(rooms, {"group@54"}).values() and "group@51" in mn.safe_rooms(rooms, {"group@54"}).values()
    # 分散：没人时去最近的，人多了换一间
    first = mn.rest_room(at("group@54", 37), rooms, {"group@54"})
    assert mn.rest_room(at("group@54", 37), rooms, {"group@54"}, load={first: 99}) not in (first, "group@55")
    # 撤离窗口里：范围内恐慌的人不交给 _hostiles（谁也不去镇压），范围内的人都撤，包括隔壁 group@55 的
    fs, armor = team()
    b = U(13, "OutterGodMidnight_B", 6000, 2000123, passage="group@54")
    wd = FakeWd(armor)
    wd.over["m704_max_deaths"] = 99
    seen = []
    wd._hostiles = lambda s, ag, others, acts, taken: (seen.append([h["id"] for h in others]), {"noon": False, "sefiras": set()})[1]
    f = mn.Fight704(wd)
    f.step(S(0, [b], fs), fs, [b], [], set(), "OutterGod")
    crazy = dict(id=30, kind="agent", hp=100, passage="group@54", x=40)
    far = dict(id=31, kind="agent", hp=100, passage="group@1", x=0)
    b2 = dict(b, hp=4100)
    near = [dict(x, passage="group@55", x=55) for x in fs]
    acts = []
    f.step(S(5, [b2, crazy, far], near), near, [b2, crazy, far], acts, set(), "OutterGod")
    assert seen[-1] == [31] and not [x for x in acts if x[0] == "agent.suppress"]
    assert {m[0] for m in wd.moves if m[2] == "M704-NEAR"} == {x["id"] for x in near}


def test_shrine_order():
    """红、白、苍、黑：第 3 次白触手 88 人次、每次约 42 精神，黑随机触手只有 3 人次。"""
    fs, armor = team()
    sh = shrines()
    order = []
    while sh:
        _, foc = mn.purple_assign(sh, fs, None, set())
        order.append(mn.shrine_type(next(h for h in sh if h["id"] == foc)))
        sh = [h for h in sh if h["id"] != foc]
    assert order == ["R", "W", "P", "B"], order


def test_bug_tracker_and_assign():
    """琥珀：钻地时 passage 先变成落点（targetable 假）-> 落点危险；露头 3.5 秒后才派人；到了要还能打 6 秒。"""
    bt = mn.BugTracker()
    b = U(1, "BugMidnight", 7000, 200016, passage="group@24", targetable=False)
    bt.update([b], 100)
    assert bt.landing(100) == {"group@24"} and not bt.settled(b, 100)
    up = dict(b, targetable=True)
    bt.update([up], 104)
    assert bt.landing(105) == {"group@24"} and bt.landing(108) == set()
    assert not bt.settled(up, 105) and bt.settled(up, 107.5)
    bt.kids[1] = mn.AMBER_KIDS
    assert abs(bt.left(up, 110) - (mn.SURFACE_S - 6)) < 1e-9
    fs = [F(i, "猩红创痕") for i in range(4)]
    near, far = (lambda a, p: 5.0), (lambda a, p: 30.0)
    assert mn.amber_assign([up], bt, fs, 108, near) == {}        # 不在提法列特：不追
    # 提法列特的落点：人走到中心时落地伤害已打完就可以先出发
    z = U(2, "BugMidnight", 3000, 200016, passage="group@52", targetable=True)
    bt = mn.BugTracker()
    bt.update([dict(z, targetable=False)], 96)
    bt.update([z], 100)
    bt.kids[2] = mn.AMBER_KIDS
    assert set(mn.amber_assign([z], bt, fs, 100, near)) == {0, 1, 2, 3}
    assert mn.amber_assign([z], bt, fs, 100, lambda a, p: 2.0) == {}     # 到得太早，会挨落地伤害
    assert mn.amber_assign([z], bt, fs, 100, far) == {}                  # 到了它已经钻地
    assert mn.amber_assign([z], bt, fs, 105, near, {"group@52"}) == {}   # 里面有黄昏
    bt.kids[2] = 4                                                       # 还会生黄昏：14 秒就撤
    assert mn.amber_assign([z], bt, fs, 104, near) == {} and not bt.spawning(110) and bt.spawning(114.5) == {"group@52"}


def test_bug_kids():
    """黄昏算给同一条走廊里露头的虫；中途重启时平均分；生满 6 只就不用撤。"""
    x = U(1, "BugMidnight", 7000, 200016, passage="group@48", targetable=True)
    y = U(2, "BugMidnight", 7000, 200016, passage="group@16", targetable=True)
    d = lambda i, p: U(i, "BugDusk", 550, 200015, passage=p)
    bt = mn.BugTracker()
    old = [d(i, "group@3") for i in (10, 11, 12, 13)]
    for t, hs in ((0, [x, y] + old), (1, [x, y] + old + [d(14, "group@48"), d(15, "group@48")])):
        bt.kids_seen(hs)
        bt.update([x, y], t)
    assert bt.kids == {1: 4, 2: 2}
    bt.kids_seen([x, y, d(16, "group@48"), d(17, "group@48")])
    assert bt.kids[1] == 6 and bt.spawning(20) == {"group@16"}


def test_amber_route():
    """去 51 的路：从格布拉那侧的收容室经 54 -> 52 右端 -> 51；落点两头出去的方向不穿过中心。"""
    w = mn.route({"passage": "Tiphereth2-right-way6@creature", "x": 42.2}, mn.AMBER_HOME)
    assert w[0] == "group@54" and w[-1] == "group@51", w
    side = mn.Fight704._side
    assert side({"passage": "group@48", "x": 10}, set()) == "group@47" and side({"passage": "group@48", "x": -10}, set()) == "group@51"
    assert side({"passage": "group@52", "x": -15}, set()) == "group@53" and side({"passage": "group@52", "x": -15}, {"group@53"}) == "group@51"


def test_evacuees_and_hiding():
    a = F(1, passage="group@24")
    w = F(2, passage="group@24", state="MANAGE")      # 在工作的人在收容室里，不用撤
    c = F(3, passage="group@2@creature")
    assert mn.evacuees([a, w, c], {"group@24"}) == [1]
    assert mn.idle_exposed([a, w, c]) == [1] and mn.idle_exposed([a], {1}) == []
    s = {"meltdownLevel": 8, "meltdownGauge": 11, "meltdownMax": 13}
    main = {"group@24"}
    hurt = F(4, passage="group@24", hp=60)
    assert mn.pre_exposed(s, [a, hurt, c], main, False) == [1]
    assert mn.pre_exposed(s, [a], main, True) == []
    assert mn.pre_exposed(dict(s, meltdownGauge=5), [a], main, False) == []
    assert mn.pre_exposed(dict(s, meltdownLevel=7), [a], main, False) == []


def test_estimate_backtest_attempt3():
    """第 8 周目第 37 天第 3 次回测：红龛实测 204 秒、苍龛 262 秒；当天能打的人的 DPS 是红 94（13 人）、苍 120（22 人）。死亡按来源分开。"""
    r, w, b, p = [dict(h, sefira=s) for h, s in zip(shrines(), ("MALKUT", "GEBURAH", "HOD", "CHESED"))]
    old = mn.team_dps
    mn.team_dps = lambda fs, d: {-1: (94.0, 13)}.get(d["R"]) or {-1: (120.0, 22)}.get(d["P"]) or (45.0, 7)
    try:
        real = mn.estimate("OutterGod", [r, p], [])
        assert abs(real["secs"] - (204 + 262)) < 0.1 * 466, real
        full = mn.estimate("OutterGod", [r, w, b, p], [])
        rab = mn.estimate("OutterGod", [r, w, b, p], [], ("GEBURAH", "HOD"))
    finally:
        mn.team_dps = old
    assert full["deaths"] > mn.PURPLE_MAX_DEATHS > rab["deaths"] and rab["secs"] < 0.65 * full["secs"]     # 只靠人不打，兔子打白黑才打
    assert mn.decide("OutterGod", full, True) == "restart" and mn.decide("OutterGod", rab, True) == "fight"
    assert mn.decide("OutterGod", rab, False) == "end"
    assert mn.near_left(r) == 3 and mn.near_left(dict(r, hp=4153)) == 2 and mn.near_left(dict(r, hp=304)) == 0


def test_rabbit_depts():
    r, w, b, p = [dict(h, sefira=s, passage=g) for h, s, g in zip(shrines(), ("MALKUT", "GEBURAH", "HOD", "CHESED"), ("group@3", "group@58", "group@25", "group@65"))]
    assert mn.rabbit_depts([r, w, b, p]) == ("GEBURAH", "HOD")
    assert mn.rabbit_depts([r, dict(w, sefira="TIPERERTH2"), b]) == ("TIPERERTH1",)        # 提法列特占两个名额
    assert mn.rabbit_depts([r, dict(w, sefira="TIPERERTH2"), dict(b, sefira="TIPERERTH1")]) == ("TIPERERTH1",)
    assert mn.rabbit_depts([r, dict(w, sefira="BINAH"), b]) == ("HOD",)                     # 比纳不到 4 级
    assert mn.rabbit_depts([r, dict(w, sefira="BINAH"), b, p]) == ("HOD", "CHESED")        # 空出来的名额给苍龛
    assert mn.rabbit_depts([r, w, dict(b, sefira="YESOD", passage="group@36")]) == ("GEBURAH",)     # 兔子不去的走廊
    assert mn.in_depts("TIPERERTH2", ("TIPERERTH1",)) and not mn.in_depts(None, ("HOD",))


def test_near_shields():
    """黑龛掉档 4 秒后还在触手范围里的人打黑盾；走开的、苍龛不打。第 3 次就是这一下死了 11 人。"""
    fs, armor = team()
    b = U(13, "OutterGodMidnight_B", 6000, 2000123, passage="group@54")
    wd = FakeWd(armor)
    f = mn.Fight704(wd)
    f.near.update([b], 0)
    b = dict(b, hp=4153)
    f.near.update([b], 1)
    s = dict(S(3, [b], fs), bullets={"current": 16, "unlocked": ["RESIST_B"]})
    ags = [dict(a, passage="group@54" if a["id"] < 3 else "group@1", x=40 if a["id"] < 3 else 0) for a in fs]
    acts = []
    f._shields(s, ags, [b], acts, 3)
    assert acts == []
    f._shields(s, ags, [b], acts, 6)
    f._shields(s, ags, [b], acts, 7)
    assert sorted(a[1]["target"] for a in acts) == [0, 1, 2] and {a[1]["type"] for a in acts} == {"RESIST_B"}


def test_amber_he_armor():
    """琥珀：HE 护甲也上（除了落地 500 只有黄昏红 50–70）；满血扛不住一下黄昏的不上。"""
    fs, armor = team()
    he = {i: 3 for i in armor}
    assert len(mn.fighters(fs, he, "Bug")) == len(fs) and not mn.fighters(fs, he)
    weak = [dict(a, maxHp=60, combat=dict(a["combat"], defense={"R": 1.0})) for a in fs]
    assert not mn.fighters(weak, he, "Bug")


def test_no_budget_no_midnight():
    """没有重开额度：哪一天都不推午夜，能源达标收工。琥珀按第 42 天第 3 次的实测输出（7.5 HP/秒）一律重开；输出真的够才打。"""
    wd = FakeWd({}, can_restart=False)
    for day in (41, 42, 43, 45):
        wd.ctx.day = day
        assert mn.hold_day(mn.Fight704(wd), False) and not mn.hold_day(mn.Fight704(wd), True)
    fs = [F(i, "猩红创痕") for i in range(24)]
    bugs = [U(i, "BugMidnight", 7000, 200016) for i in (1, 2)]
    e = mn.estimate("Bug", bugs, mn.fighters(fs, {a["id"]: 4 for a in fs}, "Bug"))
    assert mn.decide("Bug", e, True) == "restart" and mn.decide("Bug", e, False) == "end", e
    assert mn.decide("Bug", {"ok": True, "secs": 300, "deaths": 2}, True) == "fight"


class FakeCtx:
    def __init__(self):
        self.lines = []

    def say(self, m):
        self.lines.append(m)

    log = note = say


class FakeClient:
    def __init__(self):
        self.calls = []

    def call(self, cmd, **kw):
        self.calls.append((cmd, kw))
        return {}


class FakeWd:
    """Fight704 只用到 Workday 的这些成员。"""

    def __init__(self, armor, can_restart=True):
        self.armor, self.can_restart = armor, can_restart
        self.ctx, self.c = FakeCtx(), FakeClient()
        self.over, self.t_wall, self.sef_of = {}, {}, {}
        self.main_room = {"MALKUT": "group@1", "HOD": "group@24"}
        self.midnight_seen = True
        self._ticks = 1
        self.fail_reason = self.end_reason = self.stuck_reason = None
        self.moves, self.go_t, self.cell_of = [], {}, {}
        self.iso, self.last = {}, {}
        self.risky, self.wakes = (lambda creatures, cell_of: set()), (lambda a: True)

    def _walking(self, a):
        return bool(a.get("walking"))

    def _hostiles(self, s, agents, others, acts, taken):
        return {"noon": False, "sefiras": set()}

    def _safe_room(self, a, hpass):
        return "group@2@creature"

    def _go(self, acts, taken, a, dest, why):
        self.moves.append((a["id"], dest, why))
        taken.add(a["id"])


def S(t, hostiles, agents, **kw):
    d = {"playTime": t, "hostiles": hostiles, "agents": agents, "energy": 1000, "energyNeed": 900, "coreSuppression": "NONE",
         "meltdownLevel": 9, "meltdownGauge": 0, "meltdownMax": 13}
    d.update(kw)
    return d


class RabbitClient(FakeClient):
    """只模拟兔子规约窗口：开窗、选部门、确认。"""
    BASE = "InGameUI/RabbitProtocolWindow/Canvas/"
    PATHS = [BASE + "RabbitProtocolInput"] + [BASE + "Root/SefiraList/" + s for BASE in ["InGameUI/RabbitProtocolWindow/Canvas/"] for s in mn.RABBIT_SLOT.values()] + [BASE + "Root/FramePivot/Confirm"]

    def __init__(self, count=None):
        super().__init__()
        self.clicks, self.count = [], count

    def call(self, cmd, **kw):
        if cmd == "reflect.get":
            raise LookupError("读不到")
        if cmd == "ui.buttons":
            return [{"id": i, "path": p} for i, p in enumerate(self.PATHS)]
        if cmd == "ui.click":
            self.clicks.append(self.PATHS[kw["id"]].split("/")[-1])
            return {}
        if cmd == "ui.texts":
            n = sum(c.startswith("SefiraSlot") for c in self.clicks) if self.count is None else self.count
            return [{"path": self.BASE + "Root/Count", "text": f"{n}/4"}]
        return super().call(cmd, **kw)


ALL = {f"group@{i}": s for s, r in {"MALKUT": range(1, 16), "NETZACH": range(16, 24), "HOD": range(24, 32), "YESOD": range(32, 47),
       "TIPERERTH1": range(47, 51), "TIPERERTH2": range(51, 55), "GEBURAH": range(55, 62), "CHESED": range(62, 69),
       "BINAH": range(69, 73), "CHOKHMAH": range(73, 77)}.items() for i in r}


def rabbit_scene(client):
    fs, armor = team()
    sh = [dict(h, sefira=s, passage=p) for h, s, p in zip(shrines(), ("MALKUT", "GEBURAH", "HOD", "CHESED"), ("group@3", "group@58", "group@25", "group@65"))]
    wd = FakeWd(armor)
    wd.c = client
    wd.over["m704_max_deaths"] = 99
    wd.sef_of = ALL
    return fs, sh, wd, mn.Fight704(wd)


def test_rabbit_flow():
    """清场 -> 叫兔子（开窗、两个部门、确认）-> 兔子的神龛不派人、人不进那两个部门 -> 兔子离场后还给人。"""
    fs, sh, wd, f = rabbit_scene(RabbitClient())
    at = lambda p: [dict(a, passage=p) for a in fs]
    tired = lambda p: [dict(a, hp=70) for a in at(p)]          # 回血中的人不能直接去打焦点，去主房间
    acts = []
    f.step(S(0, sh, at("group@24")), at("group@24"), sh, acts, set(), "OutterGod")
    assert f.rab == ("GEBURAH", "HOD") and f.rab_state == "evac" and not wd.c.clicks
    assert any(a[0] == "agent.suppress" and a[1]["target"] == sh[0]["id"] for a in acts)      # 里面能打的人直接去打红龛
    f.step(S(1, sh, tired("group@24")), tired("group@24"), sh, [], set(), "OutterGod")
    assert {m[1] for m in wd.moves if m[2] == "M704-RABBIT-EVAC"} == {"group@1"}         # 不去霍德的主房间
    f.step(S(5, sh, at(None)), at(None), sh, [], set(), "OutterGod")                          # 还在电梯里：按霍德算
    assert f.rab_state == "evac"
    acts = []
    f.step(S(9, sh, at("group@2")), at("group@2"), sh, acts, set(), "OutterGod")
    assert f.rab_state == "on" and wd.c.clicks == ["RabbitProtocolInput", "SefiraSlot (6)", "SefiraSlot (3)", "Confirm"]
    acts = []
    f.step(S(10, sh, at("group@2")), at("group@2"), sh, acts, set(), "OutterGod")
    tg = {a[1]["target"] for a in acts if a[0] == "agent.suppress"}
    assert not tg & {sh[1]["id"], sh[2]["id"]}
    left = [sh[0], sh[3]]
    f.step(S(80, left, at("group@2")), at("group@2"), left, [], set(), "OutterGod")
    assert f.rab_state == "on"
    f.step(S(93, left, at("group@2")), at("group@2"), left, [], set(), "OutterGod")
    assert f.rab_state == "on"              # 读不到小队数：按 RABBIT_LEAVE_S 等（第 39 天实测 23 秒才走）
    f.step(S(106, left, at("group@2")), at("group@2"), left, [], set(), "OutterGod")
    assert f.rab_state == "over"
    # 读得到小队数：没走就一直不放人进去，走了马上放
    fs, sh, wd, f = rabbit_scene(RabbitClient())
    base, squads = wd.c.call, [{"GEBURAH": "<RabbitSquad>", "HOD": "<RabbitSquad>"}]
    wd.c.call = lambda cmd, **kw: squads[0] if cmd == "reflect.get" else base(cmd, **kw)
    for x in (0, 1, 60, 300):
        f.step(S(x, sh if x < 60 else left, at("group@2")), at("group@2"), sh if x < 60 else left, [], set(), "OutterGod")
    assert f.rab_state == "on"
    squads[0] = {"GEBURAH": "<RabbitSquad>"}
    f.step(S(300.5, left, at("group@2")), at("group@2"), left, [], set(), "OutterGod")
    assert f.rab == ("GEBURAH",) and f.rab_state == "on"       # 霍德的兔子先走：先还霍德
    squads[0] = {}
    f.step(S(301, left, at("group@2")), at("group@2"), left, [], set(), "OutterGod")
    assert f.rab_state == "over"


def test_rabbit_fallbacks():
    """窗口对不上：不确认、人打四座；神龛 40 秒没掉血：兔子没了，人接手；清场超时：不叫。"""
    at = lambda fs, p: [dict(a, passage=p) for a in fs]
    fs, sh, wd, f = rabbit_scene(RabbitClient(count=1))
    f.step(S(0, sh, at(fs, "group@2")), at(fs, "group@2"), sh, [], set(), "OutterGod")
    assert f.rab_state == "over" and "Confirm" not in wd.c.clicks
    fs, sh, wd, f = rabbit_scene(RabbitClient())
    f.step(S(0, sh, at(fs, "group@2")), at(fs, "group@2"), sh, [], set(), "OutterGod")
    f.step(S(1, sh, at(fs, "group@2")), at(fs, "group@2"), sh, [], set(), "OutterGod")
    assert f.rab_state == "on"
    f.step(S(50, sh, at(fs, "group@2")), at(fs, "group@2"), sh, [], set(), "OutterGod")
    assert f.rab_state == "over"
    fs, sh, wd, f = rabbit_scene(RabbitClient())
    for t in (0, mn.RABBIT_EVAC_MAX_S + 1):
        f.step(S(t, sh, at(fs, "group@24")), at(fs, "group@24"), sh, [], set(), "OutterGod")
    assert f.rab_state == "over" and not wd.c.clicks


def test_fight704_green():
    fs, armor = team()
    tower = U(1, "MachineMidnight", 22000, 200004, passage="group@32")
    wd = FakeWd(armor)
    f = mn.Fight704(wd)
    assert f.verdict(S(10, [tower], fs)) is None             # 还没看到午夜：不管
    big = f.step(S(10, [tower], fs), fs, [tower], [], set(), "Machine")
    assert big is not None and f.decision == "restart" and "_no_normal_work" not in wd.over
    assert f.verdict(S(11, [tower], fs)) is True and "day.restart" in wd.fail_reason
    wd2 = FakeWd(armor, can_restart=False)
    f2 = mn.Fight704(wd2)
    f2.step(S(10, [tower], fs), fs, [tower], [], set(), "Machine")
    assert f2.verdict(S(11, [tower], fs)) is True and wd2.end_reason
    assert wd2.c.calls[0][0] == "day.end" and wd2.c.calls[0][1].get("force") is True
    wd3 = FakeWd(armor, can_restart=False)
    f3 = mn.Fight704(wd3)
    f3.step(S(10, [tower], fs), fs, [tower], [], set(), "Machine")
    assert f3.verdict(S(11, [tower], fs, energy=100)) is False and not wd3.c.calls      # 能源没满收不了工：原逻辑躲着做
    assert f3.step(S(12, [tower], fs), fs, [tower], [], set(), "Machine") is None
    assert f3.verdict(S(13, [tower], fs)) is True and wd3.end_reason and wd3.c.calls[0][1].get("force") is True


def test_hold704_ends_at_quota():
    """704 日重开额度用完：能源达标就强制收工，不加班推午夜（第 8 周目第 37 天第 4 次）。有额度时照常加班。"""
    from lobotomy_ctl.play import workday

    class X:
        ov, notes, day = {}, [], 37

        def __init__(self):
            self.c = FakeClient()

        def say(self, *a): pass
        log = note = say

    fs, _ = team()
    s = S(400, [], fs, meltdownLevel=6, overtime={"allowed": True, "cap": 9})
    for left, ended in ((False, True), (True, False)):
        w = workday.Workday(X())
        w.n0, w.dead0, w.can_restart, w.m704 = len(fs), set(), left, None
        w.m704 = mn.Fight704(w)
        assert w.stop(s) is ended
        calls = [k for c, k in w.c.calls if c == "day.end"]
        assert bool(calls) is ended and (not ended or (calls[0]["force"] is True and "第 38 天" in calls[0]["reason"]))


def test_rabbit_failure_rejudges():
    """叫不成兔子：判断时是按兔子打两座算的，只靠人不过线就重开，不硬打四座。"""
    fs, sh, wd, f = rabbit_scene(RabbitClient(count=1))
    f.step(S(0, sh, fs), fs, sh, [], set(), "OutterGod")
    assert f.rab_state == "over" and f.decision == "fight"          # 上限 99：接着打
    wd.over["m704_max_deaths"] = 0.1
    f._no_rabbits(S(1, sh, fs), fs, sh, "没叫成")
    assert f.decision == "restart" and f.verdict(S(2, sh, fs)) is True and "day.restart" in wd.fail_reason


def test_rabbit_cut_off():
    """耶索德封门：马库特和提法列特之间走不过去（兔子部门只有传送门往里传，进去就出不来）；路过的、要进去的命令都被 guard 删掉。"""
    shut = {p for p, s in ALL.items() if s == "YESOD" and p in mn.RABBIT_AREA}
    assert mn.cut_off("group@1", 0, "group@47", shut, ALL) and mn.cut_off("group@1", 0, "group@32", shut, ALL)
    assert not mn.cut_off("group@1", 0, "group@24", shut, ALL) and not mn.cut_off("group@32", 0, "group@47", shut, ALL)   # 里面的人往外走
    assert not mn.cut_off("group@1", 0, "group@47", {p for p, s in ALL.items() if s == "HOD"}, ALL)
    # 绕得开、但最短路从里面穿的也算（游戏自己寻路走最短的）；电梯间不在兔子的范围里，可以走
    assert mn.cut_off("group@24", -20, "group@16", {"group@32"}, ALL) and not mn.cut_off("group@1", 0, "group@16", shut & mn.RABBIT_AREA, ALL)
    fs, sh, wd, f = rabbit_scene(RabbitClient())
    wd.sef_of, wd.cell_of = ALL, {7: "group@32"}
    f.rab, f.rab_state, f.rab_t = ("YESOD",), "on", 0
    up = [dict(a, passage="group@1", x=0) for a in fs]
    h = [dict(sh[0], passage="group@49"), dict(sh[3], passage="group@25")]
    acts = [("agent.suppress", {"agents": [0, 1], "target": h[0]["id"], "kind": "ordeal"}), ("agent.suppress", {"agents": [2], "target": h[1]["id"]}),
            ("agent.move", {"agent": 3, "passage": "group@47"}), ("agent.work", {"agent": 4, "creature": 7, "work": "W"}), ("time.speed", {"level": 1})]
    assert f.guard(acts, S(50, h, up)) == [acts[1], acts[4]], f.guard(acts, S(50, h, up))
    f.rab_state = "evac"
    assert acts[0] in f.guard(acts, S(5, h, up)) and acts[3] not in f.guard(acts, S(5, h, up))     # 清场头几秒还许穿，不许进去
    # 分派：焦点在另一侧的人不去焦点；自己这一侧凑够人才打
    f.rab_state = "on"
    plan, focus = mn.purple_assign(h, fs, h[0]["id"], set(), lambda a, x: f.blocked(dict(a, passage="group@1", x=0), x["passage"], 50))
    assert focus == h[0]["id"] and h[0]["id"] not in plan.values()


def test_fight704_purple_flow():
    fs, armor = team()
    sh = shrines()
    wd = FakeWd(armor)
    wd.over["m704_max_deaths"] = 99
    f = mn.Fight704(wd)
    acts = []
    f.step(S(0, sh, fs), fs, sh, acts, set(), "OutterGod")
    assert f.decision == "fight" and wd.over.get("_no_normal_work")
    assert f.fighting                                        # workday 的 MIDNIGHT-HIDE 让开
    sup = [a for a in acts if a[0] == "agent.suppress"]
    assert sup and all(x[1]["kind"] == "ordeal" for x in sup)
    assert f.verdict(S(5, sh, fs)) is False                  # 打的过程中：不收工
    # 焦点神龛掉到 70% 以下：走廊里的人撤，窗口里不派
    foc = next(h for h in sh if h["id"] == f.focus)
    hit = [dict(h, hp=4000) if h["id"] == f.focus else h for h in sh]
    inside = [dict(a, passage=foc["passage"]) for a in fs]
    acts = []
    f.step(S(6, hit, inside), inside, hit, acts, set(), "OutterGod")
    if mn.shrine_type(foc) != "P":
        assert any(m[2] == "M704-NEAR" for m in wd.moves)
        assert not any(a[0] == "agent.suppress" and a[1]["target"] == f.focus for a in acts)
    # 超时：重开
    assert f.verdict(S(mn.fight_timeout(f.est["secs"]) + 1, hit, fs)) is True and "day.restart" in wd.fail_reason
    # 全部打死：恢复日常派工、交回原逻辑
    wd2 = FakeWd(armor)
    wd2.over["m704_max_deaths"] = 99
    g = mn.Fight704(wd2)
    g.step(S(0, sh, fs), fs, sh, [], set(), "OutterGod")
    assert g.verdict(S(300, [], fs)) is None and g.done and not g.fighting and "_no_normal_work" not in wd2.over
    assert g.step(S(301, [], fs), fs, [], [], set(), "OutterGod") is None
    # 核心日不接管
    h = mn.Fight704(FakeWd(armor))
    assert h.step(S(0, sh, fs, coreSuppression="TIPERERTH1"), fs, sh, [], set(), "OutterGod") is None


def proven(fn):
    """琥珀的打法检查：假设实测输出已经证明打得赢（平时 decide 一律重开）。"""
    def run():
        old = mn.AMBER_UPTIME, mn.AMBER_DEATHS_PER_S
        mn.AMBER_UPTIME, mn.AMBER_DEATHS_PER_S = 0.45, 1 / 120
        try:
            fn()
        finally:
            mn.AMBER_UPTIME, mn.AMBER_DEATHS_PER_S = old
    return run


@proven
def test_fight704_amber_flow():
    fs = [F(i, "猩红创痕", passage="group@51", x=15) for i in range(16)] + [F(20, "猩红创痕", passage="Tiphereth2-right-way6@creature", x=42.2)]
    armor = {a["id"]: 4 for a in fs}
    x = U(1, "BugMidnight", 7000, 200016, passage="group@24", targetable=False)
    y = U(2, "BugMidnight", 7000, 200016, passage="group@16", targetable=False)
    wd = FakeWd(armor)
    wd.main_room = {"TIPERERTH2": "group@51", "HOD": "group@24"}
    f = mn.Fight704(wd)
    inland = F(50, passage="group@24")
    f.step(S(0, [x, y], fs + [inland]), fs + [inland], [x, y], [], set(), "Bug")
    assert f.decision == "fight", f.why
    assert (50, "group@2@creature", "M704-LAND") in wd.moves     # 别的落点里的人进收容室
    assert {m[1] for m in wd.moves if m[2] == "M704-BAIT"} == {"group@48", "group@52"}
    assert (20, "group@51", "M704-GATHER") in wd.moves
    # 路上的走廊有黄昏：等着
    wd.moves.clear()
    dk = U(7, "BugDusk", 550, 200015, passage="group@54")
    f.step(S(1, [x, y, dk], fs), fs, [x, y, dk], [], set(), "Bug")
    assert not [m for m in wd.moves if m[0] == 20]
    # 一条落到 52：里面的诱饵撤；露头后 51 的人去打
    yd = dict(y, passage="group@52")
    fs[0] = dict(fs[0], passage="group@52", x=2)
    wd.moves.clear()
    f.step(S(30, [x, yd], fs), fs, [x, yd], [], set(), "Bug")
    assert (0, "group@51", "M704-LAND") in wd.moves
    yu = dict(yd, targetable=True)
    f.bt.kids[2] = mn.AMBER_KIDS
    fs[0] = dict(fs[0], passage="group@51", x=15)
    acts = []
    f.step(S(34, [x, yu], fs), fs, [x, yu], acts, set(), "Bug")
    sup = [a for a in acts if a[0] == "agent.suppress"]
    assert sup and {a[1]["target"] for a in sup} == {2} and len(sup[0][1]["agents"]) >= 12
    # 还没生满黄昏：14 秒撤
    f.bt.kids[2] = 2
    in52 = [dict(a, passage="group@52", x=3, state="SUPPRESS_CREATURE", target=2) for a in fs]
    wd.moves.clear()
    f.step(S(48.5, [x, yu], in52), in52, [x, yu], [], set(), "Bug")
    assert len([m for m in wd.moves if m[1:] == ("group@51", "M704-LAND")]) == len(in52)
    # 虫都死了、还剩 break bug 留下的黄昏：全队打它
    dusk = U(7, "BugDusk", 550, 200015, passage="group@3")
    acts = []
    f.step(S(200, [dusk], fs), fs, [dusk], acts, set(), "Bug")
    assert [a for a in acts if a[0] == "agent.suppress" and a[1]["target"] == 7]
    assert f.verdict(S(201, [dusk], fs)) is False
    assert f.verdict(S(230, [], fs)) is None and f.done


class PortalClient(FakeClient):
    """场景根物体里有一个门。"""

    def __init__(self, pos, rot=0.0, sx=1):
        super().__init__()
        self.v = {"name": "OutterGodMidnightAttack_R(Clone)", "transform.position": [*pos, 0], "transform.eulerAngles": [0, 0, rot],
                  "transform.localScale": [sx, 1, 1]}

    def call(self, cmd, **kw):
        if cmd == "batch":
            return [{"ok": True, "result": self.v[q["args"]["path"].split("].", 1)[1]]} for q in kw["cmds"]]
        if cmd == "reflect.get":
            return ["GameObject:MainCamera", "GameObject:OutterGodMidnightAttack_P(Clone)", "GameObject:OutterGodMidnightAttack_R(Clone)"]
        return super().call(cmd, **kw)


def test_portals_dodge():
    """第 41 天第 3 次：1 楼主房间里挤着 4 个人被一条红触手扫死。门一开就走出去，挨着的房间不去，做工作的人不动，打完再回来。"""
    w = mn.PortalWatch()
    z = w.poll(PortalClient((-6.9, -28.2), 70), 100)
    assert len(z) == 1 and mn.zone_hit(3.8, 0.8, z) and not mn.zone_hit(48, -31, z)
    assert w.poll(PortalClient((-6.9, -28.2), 70), 110)[0]["t"] == 100 and not w.poll(PortalClient((0, 0)), 115)
    assert mn.PortalWatch().poll(FakeClient(), 5) == []          # 读不到就当没有
    a = {"passage": "group@1", "x": 3.0}
    to = mn.dodge(a, z, lambda p: True)
    assert to and to[0] not in mn.zone_passages(z) and to[1] < mn.PORTAL_HIT_S, to
    fs = [F(i, "猩红创痕", passage="group@1", x=3.0) for i in range(3)] + [F(9, passage="group@1", x=3.0, state="MANAGE")]
    wd = FakeWd({a["id"]: 4 for a in fs})
    wd.c = PortalClient((-6.9, -28.2), 70)
    f = mn.Fight704(wd)
    taken = set()
    f._dodge(S(100, shrines(), fs), fs, shrines(), [], taken, 100)
    assert {m[0] for m in wd.moves} == {0, 1, 2} and all("DODGE" in m[2] for m in wd.moves)
    out = [dict(a, passage="group@4", x=33) for a in fs]
    taken = set()
    f._dodge(S(104, shrines(), out), out, shrines(), [], taken, 104)
    assert {0, 1, 2} <= taken                                    # 打完之前不许又派回去


@proven
def test_amber_paths():
    """第 42 天第 3 次：去打沉默乐团、打醒恐慌的人、进收容室，路上都穿过黄昏所在的走廊，死了 11 人。"""
    fs = [F(i, "猩红创痕", passage="group@51", x=15) for i in range(16)]
    idle = F(30, passage="group@53", x=-30.0)
    wd = FakeWd({a["id"]: 4 for a in fs})
    cells = ["Tiphereth2-right-way3@creature", "Geburah-rb-way2@creature", "Chesed-rb-way2@creature"]
    wd.iso = {"X": cells}
    f = mn.Fight704(wd)
    a, b = {"passage": "group@53", "x": -30.0, "id": 30}, {"group@52"}
    acts = []
    f._hide(acts, set(), a, b, "T")
    assert wd.moves and wd.moves[0][1] in cells and not set(mn.route(a, wd.moves[0][1])) & b, wd.moves
    wd.moves.clear()
    wd.go_t[30] = ("group@53", mn.time.time())
    taken = set()
    f._hide(acts, taken, {"passage": None, "id": 30}, b, "T")      # 在过道里：继续走，不改主意
    assert not wd.moves and taken == {30}
    # 杂兵派 2 个最近的；一路有黄昏就不去；沉默乐团不打
    dawn = dict(U(9, "CircusDawn", 80, 200001, passage="group@48"), kind="ordeal")
    acts = []
    f._errands(fs, [dawn], set(), acts, set())
    assert sum(len(x[1]["agents"]) for x in acts) == 2 and acts[0][1]["target"] == 9
    acts = []
    f._errands(fs, [dawn], {"group@48"}, acts, set())
    assert not acts
    seen = []
    wd._hostiles = lambda s, agents, others, acts, taken: seen.extend(others) or {"noon": False, "sefiras": set()}
    orch = {"id": 31, "kind": "creature", "metaId": mn.ORCHESTRA, "risk": "ALEPH", "hp": 2000, "passage": "group@62", "name": "沉默乐团"}
    bug = U(1, "BugMidnight", 7000, 200016, passage="group@24", targetable=False)
    f.step(S(0, [bug, orch], fs), fs, [bug, orch], [], set(), "Bug")
    assert f.decision == "fight" and not seen


def test_last_fill():
    assert mn.last_fill({"meltdownLevel": 8, "meltdownGauge": 11, "meltdownMax": 14}, 0, False, 5.0) == 0     # 考验单位刚清完
    s = {"meltdownLevel": 8, "meltdownGauge": 11, "meltdownMax": 14}
    assert mn.last_fill(s, 1, False) == 2 and mn.last_fill(s, 5, False) == 0
    assert mn.last_fill(s, 0, True) is None and mn.last_fill(dict(s, meltdownLevel=7), 0, False) is None


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
            print("ok", name)
    print(f"{n} checks passed")
