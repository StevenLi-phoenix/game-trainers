"""play/kether.py（第 46–50 天）单元级检查（不需要游戏）：python client/tests/test_kether.py"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from lobotomy_ctl.client import GameError  # noqa: E402
from lobotomy_ctl.play import kether as kt  # noqa: E402
from lobotomy_ctl.play import malkut, redmist as rm, workday  # noqa: E402
from test_redmist import F, Wd  # noqa: E402

kt.Rabbits.USE = True       # 默认不叫；叫兔子的流程照测

K = {"coreSuppression": "KETHER"}
TIPH = {"id": 1, "kind": "boss", "hp": 3000, "maxHp": 3000, "passage": "group@47"}
RED = {"id": 2, "kind": "boss", "hp": 1800, "maxHp": 1800, "passage": "group@56"}
BIN = {"id": 3, "kind": "boss", "hp": 2400, "maxHp": 2400, "passage": "group@56"}


def test_stage_and_boss():
    assert [kt.stage(K, d) for d in (45, 46, 50, None)] == [None, "E0", "E4", None] and kt.stage({}, 47) is None
    s = dict(K, hostiles=[TIPH, RED])
    s["hostiles"] = kt.only_boss(s, 48)
    assert s["hostiles"] == [] and kt.boss_kind(s, 48) is None and kt.no_step(s, 48) and kt.no_step(s, 49) and not kt.no_step(s, 47)     # 第 48 天不打红雾
    assert kt.mist(dict(K, day=48, hostiles=[TIPH, RED])) == RED and kt.mist(dict(K, day=48, hostiles=[TIPH])) is None      # 提法列特本体不是红雾
    assert kt.boss_kind(dict(K, hostiles=[BIN]), 49) is None and kt.only_boss(dict(K, hostiles=[BIN, TIPH]), 49) == [] and kt.boss_kind(dict(K, hostiles=[BIN]), 47) is None
    # 普通核心日和以前一样
    assert kt.boss_kind({"coreSuppression": "GEBURAH"}, 42) == "red" and kt.boss_kind({"coreSuppression": "BINAH"}, 42) == "binah"
    assert kt.boss_kind({"coreSuppression": "CHOKHMAH", "hostiles": [TIPH]}, 45) is None
    assert kt.script({"coreSuppression": "GEBURAH"}, "red") is None and kt.script(K, "red") == kt.RED_SCRIPT
    assert rm.RedMist(Wd()).script == rm.SCRIPT and rm.RedMist(Wd(), kt.RED_SCRIPT).script == kt.RED_SCRIPT


def _sef():
    from lobotomy_ctl import realtime
    names = {"sefira": "SEF", "dept": "DEPT"}
    g = realtime.map_graph()
    out = {}
    for k, ids in g[2].items():
        out[k] = str(ids[0]).split("-")[1 if str(ids[0]).split("-")[0] in names else 0].upper()
    for n in g[0]:
        if "-way" in n:
            out[n + "@creature"] = out.get(g[3].get(n))
    return out


def test_push48_mist():
    """第 48 天：红雾的走廊不进、不穿过；绕得开的分两段走；格布拉那间房在 L4 槽快满时就空出来。"""
    s = dict(K, day=48, meltdownLevel=4, meltdownGauge=2, hostiles=[])
    assert kt.mist_shut(s, None) == frozenset()
    s["meltdownGauge"] = kt.MIST_GAUGE
    assert kt.mist_shut(s, None) == {"group@56"} and kt.mist_shut(dict(s, day=47), None) == frozenset()
    assert kt.mist_shut(dict(s, meltdownLevel=6), dict(RED, passage="group@63")) == {"group@63"}
    assert kt.mist_shut(dict(s, meltdownLevel=6), dict(RED, passage=None), frozenset({"group@63"})) == {"group@63"}
    sef, shut = _sef(), frozenset({"group@56"})
    a = {"id": 1, "state": "IDLE", "hp": 100, "passage": "Geburah-ru-way2@creature", "x": None}
    d = kt.detour(a, "Tiphereth1-right-way3@creature", shut, sef)
    assert d not in (None, "group@56", "Tiphereth1-right-way3@creature") and not kt.midnight.cut_off(d, None, "Tiphereth1-right-way3@creature", {"group@56"}, sef)
    assert kt.detour(a, "Geburah-ru-way4@creature", shut, sef) == "Geburah-ru-way4@creature" and kt.detour(a, "group@56", shut, sef) is None
    cell = {7: "Tiphereth1-right-way3@creature", 8: "Geburah-ru-way4@creature"}
    b, c = dict(a, id=2, passage="group@56", x=60.0), dict(a, id=3, passage="group@55", state="SUPPRESS_CREATURE", target=50)
    st = dict(s, agents=[a, b, c], hostiles=[{"id": 50, "passage": "group@56"}, {"id": 51, "passage": "Geburah-ru-way4@creature"}])
    acts = kt.mist_guard([("agent.work", {"agent": 1, "creature": 7, "work": "W"})], st, shut, sef, cell)
    assert acts[0] == ("agent.move", {"agent": 1, "passage": d})
    moved = {p["agent"]: p["passage"] for _, p in acts}
    assert moved[2] not in shut and moved[2].endswith("@creature") and moved[3] == "group@55"        # 走进去的出来；目标进了她走廊的停手
    acts = kt.mist_guard([("agent.work", {"agent": 1, "creature": 8, "work": "W"}), ("agent.suppress", {"agents": [1], "target": 50}), ("time.x", {})], dict(st, agents=[a]), shut, sef, cell)
    assert acts == [("agent.work", {"agent": 1, "creature": 8, "work": "W"}), ("time.x", {})]
    assert kt.mist_guard([1], st, frozenset(), sef, cell) == [1]
    M = kt.clean_matrix([a], {"1": {"7": {"W": 1}, "8": {"W": 1}}}, shut, cell, sef)
    assert M == {"1": {"8": {"W": 1}}}


def test_push48_rules():
    fx = lambda t, p="group@3": {"id": ord(t[5]), "kind": "ordeal", "ordealType": t, "hp": 500, "passage": p}
    s = dict(K, day=48, meltdownLevel=3, meltdownGauge=0, meltdownMax=15, lit=frozenset("RB"), shut=frozenset())
    ev = lambda *h, **k: kt.evading(dict(s, hostiles=list(h), **k))
    assert not ev() and ev(fx("FixerRed")) and ev(fx("FixerWhite")) and not ev(fx("FixerWhite"), lit=frozenset())  # 白祈祷时弹回 ×5
    assert not ev(fx("FixerRed"), fx("FixerBlack"), meltdownLevel=5, lit=frozenset())       # 灭灯的正午照打
    assert ev(fx("FixerRed"), fx("FixerPale"), meltdownLevel=7, lit=frozenset())            # 黄昏躲
    assert ev({"id": 9, "kind": "ordeal", "ordealType": "FixerClaw", "hp": 3000}, meltdownLevel=9) and ev(fx("FixerWhite"), meltdownLevel=8, lit=frozenset())
    assert ev(fx("FixerRed", "group@56"), meltdownLevel=5, lit=frozenset(), shut=frozenset({"group@56"}))       # 只剩红雾走廊里的：不去
    assert kt.reroll(dict(s, meltdownGauge=12)) and not kt.reroll(dict(s, meltdownGauge=8)) and not kt.reroll(dict(s, meltdownLevel=4, meltdownGauge=14))
    assert kt.busy_ok(s) == 0 and kt.busy_ok(dict(s, meltdownLevel=5)) == kt.BUSY_OK
    assert kt.heal_due(dict(s, meltdownLevel=1, meltdownGauge=12)) and kt.heal_due(dict(s, meltdownLevel=7, meltdownGauge=12)) and not kt.heal_due(dict(s, meltdownLevel=8, meltdownGauge=14))
    assert kt.fill_room(dict(s, meltdownLevel=1, meltdownGauge=5), False) == 7 and kt.fill_room(dict(s, meltdownLevel=1, meltdownGauge=12), True) == 3
    assert kt.too_many(dict(s, meltdownLevel=5), 14, 45) and not kt.too_many(dict(s, meltdownLevel=5), 13, 45) and not kt.too_many(dict(s, meltdownLevel=9), 20, 45)
    m = kt.midnight
    z = dict(s, meltdownLevel=7, meltdownGauge=10)
    assert m.rush(z) and m.push_room(z, 1, False) == 3 and m.burst_need(z, 1, False) is None and m.burst_need(dict(z, meltdownGauge=14), 0, False) == 31
    assert m.push_room(dict(z, meltdownLevel=8), 0, False) is None and m.MIDNIGHT_LEVEL == 8 and m.burst_level({"coreSuppression": "CHOKHMAH"}) == 8
    assert m.burst_go48(34, 31, 0, 34) and not m.burst_go48(31, 31, 0, 34) and m.burst_go48(31, 31, 60, 34) and not m.burst_go48(27, 31, 100, 28) and m.burst_go48(27, 31, 160, 28)
    assert not m.burst_go48(10, 31, 160, 30)


def test_work_map():
    """第 47 天：开工时就打乱了（先探），只在 state 3、5 级作废；马库特核心日不变。"""
    m = kt.work_map(dict(K, meltdownLevel=1), 47)
    assert m.known == {} and not m.sync(1)
    m.observe("B", 1)
    assert not m.sync(2) and m.known
    assert m.sync(3) and not m.known
    m.observe("R", 3)
    assert not m.sync(4) and m.sync(5)
    assert not kt.work_map(dict(K, meltdownLevel=4), 47).known
    assert malkut.reshuffle_soon(2, 9, 10, levels=m.levels) and not malkut.reshuffle_soon(1, 9, 10, levels=m.levels)
    assert malkut.reshuffle_soon(1, 9, 10) and malkut.WorkMap().levels == malkut.RESHUFFLE_LEVELS
    assert kt.remaps(K, 47) and not kt.remaps(K, 48) and kt.remaps({"coreSuppression": "MALKUT"}, 24)


def test_lit():
    class C:
        def call(self, cmd, **kw):
            if self.bad:
                raise GameError("x")
            return ["R", "B"]
    c = C()
    c.bad = False
    assert kt.lit(c, K, 48) == {"R", "B"} and kt.lit(c, K, 47) is None
    c.bad = True
    assert kt.lit(c, dict(K, meltdownLevel=2), 48) == set("RWBP") and kt.lit(c, dict(K, meltdownLevel=6), 48) == set()
    hs = [{"id": 1, "kind": "ordeal", "ordealType": "FixerRed", "hp": 9}, {"id": 2, "kind": "ordeal", "ordealType": "FixerPale", "hp": 9}]
    assert kt.no_fight(hs, frozenset("R")) == {1} and kt.no_fight(hs, frozenset()) == set()


def test_claw():
    wd = Wd()
    wd._heal_room = wd._safe_room = lambda a, h: "group@1"
    k = kt.Claw(wd)
    k.rb.state = "over"
    h = {"id": 7, "kind": "ordeal", "ordealType": "FixerClaw", "hp": 3000, "maxHp": 3000, "passage": "group@56", "defense": dict.fromkeys("RWBP", 0.4)}
    ags = [F(i, at="group@56") for i in range(1, 11)]
    ags[0]["hp"] = 50                                           # 红 100 × 0.6 打死
    acts, taken = [], set()
    k.step({"playTime": 5}, ags, [h], acts, taken)
    assert acts[0][:2] == ("CLAW-OUT", 1) and acts[1][1]["agents"] == list(range(2, 11)) and 1 in taken
    ags[0]["hp"] = 80                                           # 没回到 80%：不回去
    acts = []
    k.step({"playTime": 20}, ags, [h], acts, set())
    assert 1 not in next(a for a in acts if a[0] == "agent.suppress")[1]["agents"]
    assert kt.claw([dict(h, hp=0)]) is None


def test_aleph_out():
    """黑放出来的 ALEPH：同走廊的调律者排最后；人回好了才一起打。"""
    c = {"id": 39, "kind": "creature", "risk": "ALEPH", "hp": 1500, "passage": "group@56"}
    ags = [dict(F(i), level=5) for i in range(1, 20)]
    assert kt.aleph_team(ags, c, False) == 24 and kt.aleph_team([dict(a, hp=30) for a in ags], c, False) == 0 and kt.alephs([dict(c, passage="x@creature")]) == []
    fx = kt.Fixers(Wd())
    fx.TEAMS = (28,)
    acts = []
    fx.step({"playTime": 5}, ags, [FX(1, "FixerBlack"), FX(3, "FixerPale", at="group@1"), c], acts, set())
    assert {a[1]["target"] for a in acts if a[0] == "agent.suppress"} == {3}


def test_day47_claw_evade():
    claw = {"id": 9, "kind": "ordeal", "ordealType": "FixerClaw", "hp": 3000}
    s = {"coreSuppression": "KETHER", "day": 47, "meltdownLevel": 9, "hostiles": [claw]}
    assert kt.evading(s) and not kt.evading(dict(s, meltdownLevel=2)) and not kt.evading(dict(s, day=46))


def test_claw_rabbits():
    """爪一出现就清空它的部门、叫兔子；兔子走了人才上。收容室里的人不动。"""
    wd = Wd()
    k = kt.Claw(wd)
    called = []
    k.rb._rabbit_call = lambda: called.append(k.rb.rab) or True
    sq = [set()]
    old, kt.midnight.rabbit_squads = kt.midnight.rabbit_squads, lambda c: sq[0]
    try:
        h = {"id": 7, "kind": "ordeal", "ordealType": "FixerClaw", "hp": 3000, "maxHp": 3000, "passage": "group@56", "defense": dict.fromkeys("RWBP", 0.4)}
        ags = [F(1, at="group@56"), F(2, at="malkuth-0-1@creature"), F(3, at="group@1")]
        acts, taken = [], set()
        k.step({"playTime": 5}, ags, [h], acts, taken)
        assert k.rb.rab == ("GEBURAH",) and {a[1] for a in acts} == {1, 3} and taken == {1, 2, 3} and not called
        ags[0]["passage"] = ags[2]["passage"] = "malkuth-1-1@creature"
        k.step({"playTime": 20}, ags, [h], [], set())
        assert called == [("GEBURAH",)] and k.rb.state == "on"
        sq[0] = {"GEBURAH"}
        acts = []
        k.step({"playTime": 40}, ags, [h], acts, set())
        assert not acts
        sq[0] = set()
        wd._safe_room = wd._heal_room = lambda a, p: "group@1"
        k.step({"playTime": 60}, ags, [h], acts, set())
        assert k.rb.state == "over" and acts[-1][0] == "agent.suppress"
    finally:
        kt.midnight.rabbit_squads = old


FX = lambda i, t, at="group@56", hp=1000: {"id": i, "kind": "ordeal", "ordealType": t, "hp": hp, "maxHp": 1000, "passage": at, "defense": kt.FIXER_DEF[t]}


def test_fixers():
    """先白后黑；第二队输出够才去；残血撤、回够再上；白过 70% 祈祷时停手。"""
    wd = Wd()
    wd._safe_room = wd._heal_room = lambda a, h: "malkuth-0-1@creature"
    fx = kt.Fixers(wd)
    fx.TEAMS, fx.SECOND_DPS = (11, 8), 20.0
    fx.ORDER = ("FixerBlack", "FixerWhite", "FixerPale", "FixerRed")
    red = [F(i, weapon="伐木者", dmg=("R 15-21",)) for i in range(1, 12)]
    blk = [F(i, weapon="决死之心", dmg=("P 7-9", "P 7-9")) for i in range(20, 26)]
    b, w = FX(1, "FixerBlack"), FX(2, "FixerWhite", at="group@1")
    acts, taken = [], set()
    sefs = fx.step({"playTime": 5}, red + blk, [w, b], acts, taken)
    sup = {a[1]["target"]: a[1]["agents"] for a in acts if a[0] == "agent.suppress"}
    assert sup[1] == list(range(1, 12)) and set(sup[2]) == set(range(20, 26)) and sefs == {"GEBURAH", "MALKUT"}
    red[0]["hp"] = 30
    acts = []
    fx.step({"playTime": 8}, red + blk, [w, b], acts, set())
    assert any(a[:2] == ("FIXER-OUT", 1) for a in acts) and 1 in fx.out
    red[0]["hp"] = 80
    fx.step({"playTime": 20}, red + blk, [w, b], [], set())
    assert 1 in fx.out
    acts = []
    fx.step({"playTime": 30}, red + blk, [dict(w, hp=690), b], acts, set())
    assert any(a[0] == "agent.move" and a[1]["passage"] == "group@1" for a in acts) and not any(a[0] == "agent.suppress" and a[1]["target"] == 2 for a in acts)
    acts = []
    fx.step({"playTime": 40}, red + blk, [dict(w, hp=690), b], acts, set())
    assert any(a[0] == "agent.suppress" and a[1]["target"] == 2 for a in acts)
    assert fx.step({"playTime": 50}, red, [], [], set()) == set()


def test_fixer_lift():
    """目标进了电梯（没有走廊）：打它的人等着，不改派；红刚死的 5 秒里谁也不动。"""
    fx = kt.Fixers(Wd())
    gang = [F(i, weapon="伐木者", dmg=("R 15-21",)) for i in range(1, 12)]
    w, b = FX(2, "FixerWhite"), FX(1, "FixerPale", at="group@1")
    fx.focus, fx.sent = {i: 2 for i in range(1, 12)}, {i: 1 for i in range(1, 12)}
    acts = []
    fx.step({"playTime": 5}, gang, [dict(w, passage=None), b], acts, set())
    assert not any(a[0] == "agent.suppress" for a in acts) and set(fx.focus.values()) == {2}
    r = FX(3, "FixerRed")
    assert not fx.falling([r], 10) and fx.falling([], 12) and fx.falling([], 16) and not fx.falling([], 18)


def test_fixer_dusk():
    """黄昏四个：全队压一个（黑），白那边的人也放开；有人在打的先打完。"""
    wd = Wd()
    wd._safe_room = wd._heal_room = lambda a, h: "malkuth-0-1@creature"
    fx = kt.Fixers(wd)
    gang = [F(i, weapon="伐木者", dmg=("R 15-21",)) for i in range(1, 12)]
    hs = [FX(1, "FixerBlack"), FX(2, "FixerWhite", at="group@1"), FX(3, "FixerPale", at="group@55")]
    fx.focus = {1: 2}
    fx.rb.state = "over"
    fx.ORDER = ("FixerBlack", "FixerWhite", "FixerPale", "FixerRed")
    acts = []
    fx.step({"playTime": 5}, gang, hs, acts, set())
    sup = [a[1] for a in acts if a[0] == "agent.suppress"]
    assert len(sup) == 1 and sup[0]["target"] == 1 and len(sup[0]["agents"]) == 11
    s = dict(K, meltdownLevel=5, meltdownGauge=13, meltdownMax=15, hostiles=[])
    assert kt.heal_due(s) and not kt.heal_due(dict(s, hostiles=hs)) and not kt.heal_due(dict(s, meltdownGauge=11)) and kt.heal_due(dict(s, meltdownGauge=11, agents=[{"state": "MANAGE", "target": 5}], creatures=[{"id": 5, "state": "WAIT"}])) and not kt.heal_due(dict(s, coreSuppression="x"))


def test_fill():
    """回满前推到差 3 格，回满后正好开满；最后几个工给 L4 和输出低的。"""
    s = dict(K, meltdownLevel=3, meltdownGauge=9, meltdownMax=15, agents=[{"state": "MANAGE", "target": 5}, {"state": "WORKING", "target": 6}],
             creatures=[{"id": 5, "state": "WAIT"}, {"id": 6, "state": "WORKING"}])
    assert kt.fill_room(s, False) == 2 and kt.fill_room(s, True) == 5 and kt.fill_room(dict(s, meltdownGauge=14), False) == 0
    assert kt.fill_room(dict(s, meltdownLevel=9), False) is None and kt.fill_room(dict(s, meltdownLevel=1), False) is None
    ags = {1: dict(F(1, weapon="伐木者", dmg=("R 15-21",)), level=5), 2: dict(F(2, weapon="伐木者", dmg=("R 15-21",)), level=4),
           3: dict(F(3, weapon="蕾蒂希娅", dmg=("B 5-6",)), level=5)}
    jobs = [(1, 9, "R", .9), (2, 8, "R", .9), (3, 7, "R", .9)]
    assert [j[0] for j in kt.fill_order(jobs, ags, True)] == [2, 3, 1] and kt.fill_order(jobs, ags, False) == jobs
    assert kt.fight_level([dict(F(i), level=5) for i in range(20)]) == 5 and kt.fight_level([dict(F(i), level=5) for i in range(19)]) == 3
    c = {"ordealType": "FixerClaw", "hp": 900}
    assert kt.too_many({}, 19, 48) and not kt.too_many({}, 18, 48) and not kt.too_many({"hostiles": [c]}, 20, 48) and kt.too_many({"hostiles": [c]}, 24, 48)


def test_claw_phase():
    """趴着的时候 HP 过了 25% 照打；快站起来、开始放大招才躲。"""
    wd = Wd()
    ph = ["GROGGY"]

    class C:
        def call(self, cmd, path="", depth=0):
            return 7 if path.endswith("[2].instanceId") else 1 if path.endswith("instanceId") else ph[0]
    wd.c = C()
    k = kt.Claw(wd)
    h = {"id": 7, "hp": 700, "maxHp": 3000, "passage": "group@56"}
    assert not k.ulting(h, 10) and k.idx == 2 and not k.ulting(h, 17) and k.ulting(h, 19)
    assert not kt.Claw.ulting(k, dict(h, hp=100), 19)
    ph[0] = "CAPSULE_ALL"
    assert k.ulting(dict(h, hp=700), 21) and k.ult == 21
    ph[0] = "SKILL_GREEN"           # 大招后回血：还躲着；站起来才出来
    assert k.ulting(h, 40)
    ph[0] = "DEFAULT"
    assert not k.ulting(h, 48) and k.ult is None
    # 第 10 周目第 46 天第 2 次：趴着决定躲 -> 站起来那 1 秒（DEFAULT）仍然躲 -> 引导 -> 放完才出来
    k, seq = kt.Claw(wd), []
    for t, p, hp in ((100, "GROGGY", 2300), (109, "GROGGY", 1500), (110, "GROGGY", 740), (112, "DEFAULT", 730), (113, "CAPSULE_ALL", 730),
                     (124, "SKILL_ALL", 730), (140, "SKILL_GREEN", 730), (141, "DEFAULT", 880)):
        ph[0] = p
        seq.append(k.ulting(dict(h, hp=hp), t))
    assert seq == [False, False, True, True, True, True, True, False], seq
    # 实测输出高（164/秒）：剩 550 还趴着就继续打，不躲
    k = kt.Claw(wd)
    ph[0] = "GROGGY"
    assert not k.ulting(dict(h, hp=2255), 100) and not k.ulting(dict(h, hp=550), 109)


def test_day47():
    """第 47 天：L4 满后不回血（不停下来等回血）；L3 槽快满按减 50 判规则；能源门槛随等待放低，低于门槛的工作不派。"""
    s = dict(K, day=47, meltdownLevel=5, meltdownGauge=13, meltdownMax=15, agents=[], hostiles=[])
    assert kt.no_recover(s) and not kt.no_recover(dict(s, day=46)) and not kt.heal_due(s) and kt.heal_due(dict(s, meltdownLevel=4)) and workday.recover_blocked(s)
    a = dict(F(1), stats=dict.fromkeys("RWBP", 120), **dict.fromkeys("RWBP", 5))
    assert kt.project(dict(s, meltdownLevel=3, agents=[a]))[0]["stats"]["R"] == 70 and kt.project(dict(s, agents=[a])) == [a]
    assert kt.energy_min(0) == kt.E_MIN and kt.energy_min(100) < kt.E_MIN - 2
    ag = dict(F(1), state="IDLE", level=5, sefira="MALKUT", R=5, W=5, B=5, P=5)
    x = {"id": 22, "metaId": 100035, "risk": "WAW", "workable": True, "qliphoth": 2, "qliphothMax": 2, "sefira": "MALKUT"}
    pick = lambda e, p=.9: workday.pick_work([ag], [x], {"1": {"22": dict.fromkeys("RWBP", p)}}, need_pe=set(), over={}, taken=set(), worked_level={22: 3}, meltdown_level=3, locked={}, energy=e)
    assert pick(13.0) and not pick(30.0) and not pick(None)


def test_day47_risk_cache():
    """同一局连续决策，包含原地修改、门槛变化、拒绝顺序。"""
    from unittest.mock import patch
    agents = [dict(F(i), state="IDLE", level=5, sefira="MALKUT", R=5, W=5, B=5, P=5) for i in (1, 2)]
    x = dict(id=22, metaId=100035, risk="WAW", workable=True, qliphoth=2, qliphothMax=2, sefira="MALKUT")
    matrix = {str(i): {"22": dict.fromkeys("RWBP", p)} for i, p in ((1, .9), (2, .5))}
    cache, over = {}, {"_risk": {"drop": {"2": .1}}}

    def pick(memo, e):
        rejects = []
        jobs = workday.pick_work(agents, [x], matrix, need_pe=set(), over=over, taken=set(), worked_level={},
                                 meltdown_level=3, locked={}, energy=e, rejects=rejects, risk_cache=memo)
        return jobs, rejects

    jobs, rejects = pick(None, 13)
    assert jobs and rejects and pick(cache, 13) == (jobs, rejects)
    with patch.object(workday.wv, "evaluate", side_effect=AssertionError("重复评估")):
        assert pick(cache, 30) == ([], rejects)
    for obj, name, val in [(agents[0], "sp", 3), (agents[0]["combat"]["defense"], "B", 5),
                           (matrix["1"]["22"], "W", .3), (over["_risk"]["drop"], "2", 1),
                           (x, "qliphoth", 1), (agents[0], "hp", 2), (agents[1], "state", "MANAGE")]:
        obj[name] = val
        assert pick(cache, 5) == pick(None, 5)


def test_weak_fixers():
    """第 47 天 −50 之后：全员先打黑；扛不住它下一下范围技的上黑盾，差太多就走；回不了血、人残了就躲开，槽满回满再打白。"""
    wd = Wd()
    wd._safe_room = wd._heal_room = lambda a, h: "malkuth-0-1@creature"
    wd.bullet_t, wd.ctx.day = {}, 47
    fx = kt.Fixers(wd)
    gang = [dict(F(i, weapon="伐木者", dmg=("R 15-21",)), maxHp=80, hp=80, maxSp=80, sp=80) for i in range(1, 16)]
    b, w = FX(1, "FixerBlack"), FX(2, "FixerWhite", at="group@1")
    s = dict(K, day=47, meltdownLevel=5, bullets={"current": 5, "unlocked": ["RESIST_B", "RESIST_W"]}, playTime=5)
    acts = []
    fx.step(s, gang, [w, b], acts, set())
    sup = [a[1] for a in acts if a[0] == "agent.suppress"]
    assert len(sup) == 1 and sup[0]["target"] == 1 and len(sup[0]["agents"]) == 15
    need = rm.took(gang[0], "B", 48)[0]
    gang[0]["hp"], gang[1]["hp"] = need - 10, need - 45
    for g in gang:
        g["passage"] = b["passage"]
    acts = []
    fx.step(dict(s, playTime=20), gang, [w, b], acts, set())
    assert ("bullet.fire", {"type": "RESIST_B", "target": 1, "kind": "agent"}) in acts and 1 not in fx.out and 2 in fx.out
    for g in gang:
        g["hp"] = 35
    acts = []
    fx.step(dict(s, playTime=40), gang, [w], acts, set())
    assert fx.regroup and not any(a[0] == "agent.suppress" for a in acts)
    for g in gang:
        g["hp"] = 80
    acts = []
    fx.step(dict(s, playTime=80, meltdownLevel=6), gang, [w], acts, set())
    assert not fx.regroup and any(a[0] == "agent.suppress" and a[1]["target"] == 2 for a in acts)


def test_evade():
    """第 47 天 −50 后来的调律者：不打，躲着做；走不到的收容室不派；L6 起留最后一格等活结算；−50 前放开碧蓝新星、一无所有。"""
    s = dict(K, day=47, meltdownLevel=6, meltdownGauge=10, meltdownMax=15, hostiles=[FX(1, "FixerBlack")], agents=[], creatures=[])
    assert kt.evading(s) and not kt.evading(dict(s, meltdownLevel=3)) and not kt.evading(dict(s, day=46))
    assert kt.evade_room(s) == 5 and kt.evade_room(dict(s, creatures=[{"id": 1, "state": "WORKING"}])) == 4 and kt.evade_room(dict(s, meltdownLevel=5, creatures=[{"id": 1, "state": "WORKING"}])) == 5
    last = dict(s, meltdownGauge=14, creatures=[dict(id=1, state="WORKING"), dict(id=2, state="WAIT")])
    panic = dict(last, agents=[dict(panic=True)])
    assert kt.evade_room(last) == 0 and kt.evade_room(panic) == 1
    assert not kt.evade_room(dict(panic, meltdownLevel=7))
    assert not kt.evade_room(dict(panic, agents=[dict(dead=True, panic=True)]))
    assert not kt.evade_room(dict(panic, agents=[dict(state="CANNOT_CONTROLL", panic=False)]))
    assert not kt.evade_room(dict(panic, agents=[dict(panic=True), dict(state="MANAGE", target=2)]))
    assert kt.extra_jobs(dict(s, meltdownLevel=2)) == kt.FARM47 and 100058 not in kt.extra_jobs(dict(s, meltdownLevel=3)) and not kt.extra_jobs(s)
    wd = Wd()
    wd.bullet_t = {}
    fx = kt.Fixers(wd)
    a = dict(F(1), state="IDLE")
    assert fx.reachable([a], {"1": {"5": {}, "6": {}}}, set(), {5: a["passage"]}) == {"1": {"5": {}}}
    acts = []
    assert fx.evade(s, [a], s["hostiles"], acts) == {s["hostiles"][0]["passage"]} and not any(x[0] == "agent.suppress" for x in acts)


def test_special_button():
    """CENSORED 的 P 按钮是献祭轮盘：映射落到 P 的工作不派，表里也去掉；别的异想体照常。"""
    wm = malkut.WorkMap()
    wm.known = {"R": "B", "W": "P", "B": "W", "P": "R"}
    acts = [("agent.work", {"agent": 1, "creature": 39, "work": "R"}), ("agent.work", {"agent": 2, "creature": 39, "work": "W"}), ("agent.work", {"agent": 3, "creature": 5, "work": "R"})]
    out, _, dropped = malkut.translate(acts, wm, lambda *a: True, special={39: "P"})
    assert [(a[1]["agent"], a[1]["work"]) for a in out] == [(2, "B"), (3, "P")] and dropped == [(1, 39, "R")]
    m = {"1": {"39": dict.fromkeys("RWBP", .5), "5": dict.fromkeys("RWBP", .5)}}
    malkut.drop_special(m, wm, [{"id": 39, "metaId": 100056}, {"id": 5, "metaId": 100035}])
    assert "R" not in m["1"]["39"] and "W" in m["1"]["39"] and "R" in m["1"]["5"]
    # 魔弹射手（第 14 周目第 47 天）：映射到 B 的工作去掉；按钮没打乱时去掉 B 本身
    m = {"1": {"15": dict.fromkeys("RWBP", .5)}}
    malkut.drop_special(m, wm, [{"id": 15, "metaId": 100103}])
    assert set(m["1"]["15"]) == set("RBP")
    m = {"1": {"15": dict.fromkeys("RWBP", .5)}}
    malkut.drop_special(m, None, [{"id": 15, "metaId": 100103}])
    assert set(m["1"]["15"]) == set("RWP")


def test_refused_room():
    """同一间连着两次派不进去就停派；人不空闲不算；成功一次清零。"""
    import types
    from lobotomy_ctl.play import workday
    said = []
    wd = types.SimpleNamespace(refused={}, REFUSED_HOLD=60.0, ctx=types.SimpleNamespace(say=said.append))
    note = lambda r: workday.Workday._note_refused(wd, ("agent.work", {"agent": 1, "creature": 15, "work": "B"}), r)
    note({"ok": False, "error": "agent is not orderable (state=WORK)"})
    assert not wd.refused
    note({"ok": True, "result": {"special": True}})
    assert wd.refused[15][0] == 1 and not said
    note({"ok": False, "error": "work window did not open (cooldown / special restriction / rabbit squad)"})
    assert wd.refused[15][1] > __import__("time").time() + 50 and len(said) == 1
    note({"ok": True, "result": {"skill": 1, "accepted": True}})
    assert 15 not in wd.refused


def test_wave():
    """白云扫全设施：精神低的先上白盾；少数人掉精神不算。"""
    wd = Wd()
    wd.bullet_t = {}
    fx = kt.Fixers(wd)
    s = {"bullets": {"current": 2, "unlocked": ["RESIST_W"]}}
    ags = {i: F(i, sp=60 + i) for i in range(1, 7)}
    w = FX(2, "FixerWhite")
    assert not fx.wave(s, ags, [w], [], 10)
    low = {i: dict(a, sp=a["sp"] - 5) for i, a in ags.items()}
    acts = []
    assert fx.wave(s, low, [w], acts, 11) and [a[1]["target"] for a in acts] == [1, 2] and all(a[1]["type"] == "RESIST_W" for a in acts)
    assert not fx.wave(s, low, [w], [], 12)


def test_amplified_wave():
    wd = Wd()
    wd.bullet_t = {}
    fx = kt.Fixers(wd)
    s = dict(K, day=48, lit={"W"}, bullets={"current": 4, "unlocked": ["RESIST_W", "RECOVER_MENTAL"]})
    w = FX(2, "FixerWhite")
    ags = {i: F(i) for i in range(5)}
    ags[0]["sp"] = 15  # 没挨打
    assert not fx.wave(s, ags, [w], [], 10)
    for i in range(1, 5):
        ags[i]["sp"] = 60 if i == 1 else 90
    acts = [("bullet.fire", {"type": "RESIST_P", "target": 7})]
    assert fx.wave(s, ags, [w], acts, 11)
    assert [(a["target"], a["type"]) for _, a in acts[1:]] == [(1, "RESIST_W"), (1, "RECOVER_MENTAL"), (2, "RESIST_W")]
    ags[1]["sp"] = 45
    acts = []
    fx.wave(s, ags, [w], acts, 12)
    assert not acts
    hit = dict(type="dmg", src="FixerOrdeal", dtype="W", sp=15, agent=1)
    s["events"] = [hit, dict(hit, agent=2), dict(hit, agent=3, src="泰迪熊")]
    ags[1]["sp"] = 25
    ags[2].update(sp=0, panic=True)
    fx.wave(s, ags, [w], acts, 13)
    assert [a["target"] for _, a in acts] == [1, 1]
    s["events"] = [dict(hit, src="泰迪熊")]
    for a in ags.values():
        a["sp"] -= 5
    assert not fx.wave(s, ags, [w], [], 19)


def test_contact_shields():
    wd = Wd()
    wd.bullet_t = {}
    fx = kt.Fixers(wd)
    hood = dict(metaId=kt.RED_HOOD, passage="group@1", hp=1000)
    s = dict(K, day=48, hostiles=[hood, FX(8, "FixerPale", "a@creature")],
             bullets={"current": 5, "unlocked": ["RESIST_R", "RESIST_P"]})
    agents = [F(1), F(2, hp=70, state="MANAGE"), F(3, at="a@creature"), F(4, hp=20, panic=True), F(5, at=None)]
    acts = []
    fx.contact_shields(s, agents, acts, 10)
    assert [(a["target"], a["type"]) for _, a in acts] == [(2, "RESIST_R"), (3, "RESIST_P")]
    acts = []
    fx.contact_shields(s, agents[1:], acts, 11)
    assert not acts
    s["bullets"]["unlocked"] = []
    fx.contact_shields(s, agents, acts, 30)
    assert not acts


def test_pale_reserve_for_white():
    wd = Wd()
    wd.bullet_t = {}
    fx = kt.Fixers(wd)
    pale, white = FX(7, "FixerPale", "a@creature"), FX(8, "FixerWhite")
    s = dict(K, day=48, lit={"W", "P"}, hostiles=[pale, white],
             bullets={"current": 4, "unlocked": ["RESIST_P"]})
    acts = []
    a = F(1, at="a@creature")
    fx.contact_shields(s, [a], acts, 10)
    assert not acts and not wd.bullet_t
    white["hp"] = 0
    fx.contact_shields(s, [a], acts, 11)
    assert acts[-1][1]["type"] == "RESIST_P"
    white["hp"] = 1000
    s.update(day=49, lit=set())
    fx.contact_shields(s, [a], acts, 30)
    assert len(acts) == 1
    s["hostiles"].append(dict(metaId=kt.RED_HOOD, passage="a@creature", hp=1000))
    s["bullets"].update(current=6, unlocked=["RESIST_R", "RESIST_P"])
    fx.contact_shields(s, [a], acts, 31)
    assert [p["type"] for _, p in acts] == ["RESIST_P", "RESIST_R"]


def test_evade49_heal_budget():
    w = workday.Workday(type("Ctx", (), dict(c=None, day=49, ov={}, log=lambda self, m: None))())
    s = dict(K, day=49, meltdownLevel=9, hostiles=[FX(8, "FixerRed")],
             bullets=dict(current=18, unlocked=["RECOVER_HP"]))
    acts = []
    w._bullets(s, [F(1, hp=20)], acts, 5)
    assert not acts
    w.burst_fired = True
    w._bullets(dict(s, day=48), [F(1, hp=20)], acts, 6)
    assert not acts
    w._bullets(s, [F(1, hp=20)], acts, 7)
    assert [p["type"] for _, p in acts] == ["RECOVER_HP"]


def test_stage_deaths():
    class Log:
        def call(self, cmd, **kw):
            assert cmd == "agent.damage" and kw["deaths"]
            hit = dict(agent=1, name="a1", t=101, died=True, source="AgentManager.OnStageEnd")
            return [hit, hit, dict(hit, agent=2, source="Uncontrollable_Baku.OnStageEnd"),
                    dict(hit, agent=3, name="a3", t=10), dict(hit, agent=9)]

    s = dict(playTime=100, agents=[F(1, panic=True), F(2, name="a1", state="CANNOT_CONTROLL"), F(3, panic=True)])
    rows = workday.death_causes(Log(), [], s)
    assert len(rows) == 2 and "末帧恐慌" in rows[0] and "末帧失控" in rows[1]
    s["agents"].append(F(4, dead=True))
    assert workday.death_causes(Log(), ["a4(L5)"], s)[-1] == "a4(L5) 死因未知"
    assert not workday.death_causes(None, [])


def test_sync_and_guard():
    """一起到：近的晚动身。兔子在场：进入、穿过那个部门的命令撤掉。"""
    wd = Wd()
    fx = kt.Fixers(wd)
    old, kt.rm.walk_s = kt.rm.walk_s, lambda a, d, sef, avoid=frozenset(): 20.0 if a["id"] > 5 else 3.0
    try:
        team, h = [F(i) for i in range(1, 11)], FX(1, "FixerBlack")
        assert fx.late(h, team, 100) == [1, 2, 3, 4, 5] and fx.late(h, team, 117) == []
    finally:
        kt.rm.walk_s = old
    rb = kt.Rabbits(wd)
    rb.rab, rb.state = ("GEBURAH",), "on"
    s = {"agents": [F(1), F(2, at="group@56")], "hostiles": [FX(9, "FixerWhite"), FX(8, "FixerRed", at="group@1")]}
    acts = [("agent.move", {"agent": 1, "passage": "group@55"}), ("agent.move", {"agent": 1, "passage": "group@1"}), ("agent.move", {"agent": 2, "passage": "group@1"}),
            ("agent.suppress", {"agents": [1, 2], "target": 8, "kind": "ordeal"}), ("agent.suppress", {"agents": [1], "target": 9, "kind": "ordeal"}), ("time.speed", {})]
    out = kt.rabbit_guard(rb, acts, s, wd.sef_of, {})
    assert out == [acts[1], ("agent.suppress", {"agents": [1], "target": 8, "kind": "ordeal"}), acts[5]]


def test_fixer_walk():
    """附近的人够打就不叫远的（从比纳走到马库特 70 秒，一个一个送到）。"""
    wd = Wd()
    fx = kt.Fixers(wd)
    old, kt.rm.walk_s = kt.rm.walk_s, lambda a, d, sef, avoid=frozenset(): 5.0 if a["id"] < 10 else 60.0
    try:
        gang = [F(i, weapon="伐木者", dmg=("R 15-21",)) for i in (1, 2, 3, 11, 12)]
        h = FX(1, "FixerBlack")
        near = [F(i, weapon="伐木者", dmg=("R 15-21",)) for i in range(1, 10)]
        assert fx.pick(h, near + gang[3:], 12) == list(range(1, 10)) and fx.pick(h, gang[2:], 12) == [3, 11, 12]      # 近的够：等远的不划算
        fx.focus[3] = 9
        assert fx.pick(h, gang[2:], 12) == [11, 12]
    finally:
        kt.rm.walk_s = old


def test_fixer_red():
    """红：一起上；残血的撤到主房间回血；回血的人多、剩下的输出不够就一起等。"""
    wd = Wd()
    wd.risky, wd.last, wd.cell_of = lambda c, o: set(), {}, {}
    wd._safe_room = wd._heal_room = lambda a, h: "malkuth-0-1@creature"
    fx = kt.Fixers(wd)
    far = [F(i, weapon="蕾蒂希娅", dmg=("B 5-6",)) for i in range(1, 8)]
    near = [F(i) for i in range(20, 26)]
    h = FX(1, "FixerRed")
    acts = []
    fx.step({"playTime": 5}, near + far, [h], acts, set())
    assert sorted(next(a for a in acts if a[0] == "agent.suppress")[1]["agents"]) == [*range(1, 8), *range(20, 26)]
    far[0]["hp"] = 40
    acts = []
    fx.step({"playTime": 9}, near + far, [h], acts, set())
    assert 1 in fx.out and fx.frail(far[0]) and not fx.frail(far[1])
    fx = kt.Fixers(wd)
    fx.out = {1, 2, 3}
    for a in far[:3]:
        a["hp"] = 60
    acts = []
    fx.step({"playTime": 9}, far[:5], [h], acts, set())
    assert not any(a[0] == "agent.suppress" for a in acts)


def test_red_laser():
    """交战约 25 秒：扛不住激光的上红盾，上了盾也扛不住的撤；打过一发后 45 秒内不再管。"""
    wd = Wd()
    wd.bullet_t = {}
    fx = kt.Fixers(wd)
    h = FX(1, "FixerRed")
    ags = {i: F(i, at="group@56", hp=x) for i, x in ((1, 110), (2, 55), (3, 5))}
    fx.focus, fx.eng = {1: 1, 2: 1, 3: 1}, {1: [20.0, 25.0]}
    s = {"bullets": {"current": 5, "unlocked": ["RESIST_R"]}}
    acts = []
    fx.laser(s, ags, [h], acts, 100)
    assert not acts and fx.bullets_keep([h]) == 16 and fx.bullets_keep([]) == 0
    fx.laser(s, ags, [h], acts, 102)
    fx.laser(s, ags, [h], acts, 104)
    assert [a[1]["target"] for a in acts] == [2] and 3 in fx.out and 3 not in fx.focus
    hit = {i: dict(a, hp=a["hp"] - 50) for i, a in ags.items() if i == 1}
    fx.laser(s, hit, [h], [], 105)
    assert fx.eng[1][1] > 65
    # HP 快没了：死时武器上的激光转一圈，不管计时也要防
    acts, fx.out = [], set()
    fx.laser(s, ags, [dict(h, hp=200)], acts, 130)
    assert [a[1]["target"] for a in acts] == [2] and 3 in fx.out


def test_red_laser_heal():
    wd = Wd()
    wd.bullet_t = {}
    fx = kt.Fixers(wd)
    red = dict(FX(1, "FixerRed"), hp=200, attackLevel=4)
    s = dict(K, day=47, meltdownLevel=3, bullets={"current": 5, "unlocked": ["RESIST_R", "RECOVER_HP"]})
    a = F(1, at=red["passage"], d={"R": .8}, hp=79.9)
    acts = []
    fx.laser(s, {1: a}, [red], acts, 100)
    assert acts == [("bullet.fire", {"type": "RECOVER_HP", "target": 1, "kind": "agent"})]
    assert wd.bullet_t["h", 1] == 100
    assert fx.laser_bullet(s, a, red, 105) == "RESIST_R"  # 已经发过治疗
    assert fx.laser_bullet(dict(s, meltdownLevel=5), a, red, 120) == "RESIST_R"
    assert fx.laser_bullet(s, dict(a, hp=55), red, 120) == "RESIST_R"  # 治完正好 80，仍会死
    assert fx.laser_bullet(s, dict(a, maxHp=80), red, 120) == "RESIST_R"
    assert fx.laser_bullet(s, F(2, d={"R": .49}, hp=40), red, 120) == "RESIST_R"
    assert fx.laser_bullet(s, F(2, d={"R": .50}, hp=40), red, 120) == "RECOVER_HP"


def test_firebird():
    """炎雀和调律者同走廊：不派人进去，里面的人撤到别的主房间。"""
    wd = Wd()
    wd.risky, wd.last, wd.cell_of = lambda c, o: set(), {}, {}
    wd._safe_room = wd._heal_room = lambda a, h: "malkuth-0-1@creature"
    fx = kt.Fixers(wd)
    bird = {"id": 35, "kind": "creature", "metaId": kt.FIREBIRD, "hp": 1500, "passage": "group@56"}
    ags = [F(i, at="group@56") for i in range(1, 5)] + [F(i) for i in range(5, 12)]
    acts, taken = [], set()
    fx.step({"playTime": 5}, ags, [FX(1, "FixerBlack"), bird], acts, taken)
    assert {a[1] for a in acts if a[0] == "FIRE-OUT"} == {1, 2, 3, 4} and not any(a[0] == "agent.suppress" for a in acts)
    assert all(a[2] != "group@56" for a in acts if a[0] == "FIRE-OUT")


def test_claw_ult():
    """跨过 25%：在打的人进收容室、5 秒后还在外面的上苍盾；回血 150 之后再上。"""
    wd = Wd()
    wd.bullet_t = {}
    wd._safe_room = wd._heal_room = lambda a, p: "malkuth-0-1@creature"
    k = kt.Claw(wd)
    k.rb.state = "over"
    h = {"id": 7, "kind": "ordeal", "ordealType": "FixerClaw", "hp": 760, "maxHp": 3000, "passage": "group@56", "defense": dict.fromkeys("RWBP", 0.4)}
    ags = [F(i, at="group@56") for i in range(1, 6)]
    s = {"playTime": 1, "bullets": {"current": 3, "unlocked": ["RESIST_P"]}}
    acts = []
    k.step(s, ags, [h], acts, set())
    assert any(a[0] == "agent.suppress" for a in acts)
    acts = []
    k.step(dict(s, playTime=2), ags, [dict(h, hp=740)], acts, set())
    assert {a[0] for a in acts} == {"CLAW-ULT-HIDE"} and len(acts) == 5
    acts = []
    k.step(dict(s, playTime=8), ags, [dict(h, hp=740)], acts, set())
    assert sum(a[0] == "bullet.fire" for a in acts) == 3
    acts = []
    k.step(dict(s, playTime=15), ags, [dict(h, hp=890)], acts, set())
    assert any(a[0] == "agent.suppress" for a in acts)


def test_days():
    old = kt.schedule.ACTIVE_RUN
    try:
        kt.schedule.ACTIVE_RUN = 8
        assert [kt.keep_aleph(d) for d in (45, 46, 47, 48)] == [False, True, True, False]
        assert [kt.stop_at_result(d) for d in (45, 46, 47, 48, 50)] == [False, False, False, True, False]
        kt.schedule.ACTIVE_RUN = 9
        assert not any(kt.stop_at_result(d) for d in range(44, 51)) and not kt.keep_aleph(46)
    finally:
        kt.schedule.ACTIVE_RUN = old


def test_upgrades():
    from lobotomy_ctl.play import prepare
    assert prepare.core_closed("KETHER") == set() and prepare.core_closed("CHESED") == {"CHESED"}
    ags = [dict(id=1, R=5, W=5), dict(id=2, R=3, W=3), dict(id=3, R=3, W=3)]
    c = prepare.UPGRADE_COST["R"][3]
    assert prepare.kether_upgrades(ags, 3 * c) == [(2, "W", 4), (3, "W", 4), (2, "R", 4)]


def test_push_never_pauses():
    """第 48、49 天，客户端拒绝暂停、步进和调速，包括批量调用。"""
    from lobotomy_ctl.client import Client, GameError
    from lobotomy_ctl.play import common
    c = Client()
    c._connect = lambda: (_ for _ in ()).throw(ConnectionError("sent"))
    ctx = common.Ctx(c)
    ctx.log = lambda m: None

    def sent(cmd, **kw):
        try:
            c.call(cmd, **kw)
        except GameError as e:
            return "refused by client" not in str(e)
    for day in (48, 49):
        ctx.day = day
        for cmd in ("time.pause", "time.step", "time.speed"):
            assert not sent(cmd) and not sent("batch", cmds=[{"cmd": "manage.state"}, {"cmd": cmd, "args": {}}])
            assert ctx.try_call(cmd) is None
    assert sent("manage.state") and sent("time.resume") and sent("batch", cmds=[{"cmd": "agent.move"}])
    ctx.day = 50
    assert sent("time.pause") and sent("time.speed", level=3)
    assert [kt.hands_off(d) for d in (47, 48, 49, 50, None)] == [False, True, True, False, False]


def test_day49_push():
    """第 49 天：L4 差 3 格齐射，份数推满 L4–L6；比纳站的走廊 L4 满到 L8 满之间避开；没有 ×5 的 L1–L3 照打调律者；之后一律躲。"""
    from lobotomy_ctl.play import midnight as mn
    s = dict(K, day=49, meltdownLevel=4, meltdownGauge=12, meltdownMax=15, hostiles=[], playTime=100)
    assert kt.push49(s) and mn.burst_level(s) == 4 and mn.push_room(s, 0, False) == 0 and mn.burst_need(s, 0, False) == 33
    assert mn.push_room(dict(s, meltdownGauge=9), 1, False) == 2 and mn.burst_need(dict(s, meltdownGauge=9), 1, False) is None
    assert mn.burst_need(dict(s, meltdownLevel=3), 0, False) is None
    assert kt.heal_due(s) and not kt.heal_due(dict(s, meltdownLevel=5))
    b = dict(BIN, passage="group@64")
    assert kt.mist(dict(s, hostiles=[TIPH, b])) == b
    s2 = dict(s, hostiles=[TIPH, b])
    s2["hostiles"] = kt.only_boss(s2, 49)          # stop() 先去掉 Boss，decide() 里还要找得到（第 49 天实战漏了）
    assert s2["hostiles"] == [] and kt.mist(s2) == b
    assert kt.mist_shut(dict(s, meltdownLevel=5), b, frozenset()) == {"group@64"} and kt.mist_shut(dict(s, meltdownLevel=9), None, frozenset({"group@64"})) == frozenset()
    assert kt.mist_shut(s, None, frozenset()) == frozenset()
    assert kt.evading(dict(s, meltdownLevel=5)) and not kt.evading(dict(s, meltdownLevel=2, hostiles=[FX(1, "FixerRed")]))
    assert kt.evading(dict(s, meltdownLevel=2, hostiles=[FX(1, "FixerWhite")], fx_long=True))
    assert not mn.burst_go49(33, 33, 20, 38) and mn.burst_go49(38, 33, 20, 38) and mn.burst_go49(33, 33, 100, 38) and not mn.burst_go49(25, 33, 100, 38)
    X = lambda m, q=2: {"id": 7, "metaId": m, "qliphoth": q}
    melt = lambda t: dict(s, meltdowns=[{"creature": 7, "secondsLeft": t}])
    assert kt.burst_again(s, X(100002), 0) and not kt.burst_again(s, X(100002), 1) and kt.burst_leave(s, 100002, 1) and not kt.burst_leave(s, 100019, 1)
    assert not kt.burst_again(s, X(100019), 1) and not kt.burst_again(melt(50), X(100019), 1) and kt.burst_again(melt(10), X(100019), 1)
    assert not kt.burst_again(s, X(100019, 1), 0) and kt.burst_again(s, X(100019, 2), 0) and not kt.burst_again(s, X(100056, 1), 0)
    held = dict(s, creatures=[X(100019, 1), {"id": 8, "metaId": 100002, "qliphoth": 1}])
    acts = [("agent.work", {"creature": 7}), ("agent.work", {"creature": 8}), ("agent.move", {"creature": 7})]
    assert kt.guard49(held, acts) == acts[1:] and kt.guard49(dict(held, meltdowns=melt(10)["meltdowns"]), acts) == acts
    assert kt.burst_again(s, X(100056), 1) and not kt.burst_again(s, X(100056, 1), 1) and kt.burst_again(s, X(100059, 1), 3)
    assert kt.too_many(s, 10, 42) and not kt.too_many(s, 9, 42) and not kt.too_many(dict(s, meltdownLevel=6), 20, 42)


def test_day50_ending():
    """第 50 天能源 85% 起：不发镜头命令、不走回合式（过场靠镜头自己走完才进片尾）；别的天不受影响。"""
    s = dict(K, energy=90, energyNeed=100)
    assert kt.ending(s, 50) and kt.no_step(s, 50) and not kt.ending(s, 49) and not kt.ending(dict(s, energy=80), 50) and not kt.no_step(dict(s, energy=80), 50)
    from lobotomy_ctl.play import workday
    import inspect
    src = inspect.getsource(workday.Workday.decide)
    assert 'kether.ending(s, self.ctx.day)' in src and src.index('kether.ending(s, self.ctx.day)') > src.rindex('("camera.move"')


def test_day49_leave():
    """失败就离开：有额度 day.restart 停在部署，没有就回标题；指挥代码出错重新接手，不留没人管的工作日。"""
    from lobotomy_ctl.play import __main__ as m

    class X:
        day = 49
        def __init__(self, used): self.used, self.ph, self.did = used, "manage", []
        c = property(lambda self: self)
        def phase(self): return self.ph
        def call(self, cmd, **kw):
            if cmd == "plan.status":
                return {"restartsToday": self.used}
            self.did.append(cmd)
            self.ph = "prepare" if cmd == "day.restart" else "title"
            return {}
        try_call = call
        def wait_phase(self, ok, **kw): assert ok(self.ph)
        def note(self, t): pass
        log = note
    for used, want in ((0, "day.restart"), (m.RESTART_BUDGET, "game.title")):
        x = X(used)
        m.leave_workday(x)
        assert x.did == [want]
    n = []

    class W:
        def run(self):
            n.append(1)
            if len(n) < 3:
                raise KeyError("boom")
            return {"status": "ended"}
    assert m.run_workday(X(0), W) == {"status": "ended"} and len(n) == 3
    x = X(0)
    x.day, n[:] = 48, []
    assert m.run_workday(x, W) == {"status": "ended"} and len(n) == 3
    x.day, n[:] = 47, []
    try:
        m.run_workday(x, W)
        raise SystemExit("must raise")
    except KeyError:
        pass


def test_wipe_and_ending():
    assert kt.wipe_risk(K, 48, 6, 30) and not kt.wipe_risk(K, 48, 7, 30) and not kt.wipe_risk(K, 46, 1, 30) and not kt.wipe_risk({}, 48, 1, 30)

    class Ctx:
        def __init__(self, phs): self.phs, self.did = list(phs), []
        def phase(self): return self.phs.pop(0) if len(self.phs) > 1 else self.phs[0]
        def try_call(self, cmd, **kw): self.did.append(cmd)
    kt.time.sleep = lambda s: None
    assert kt.finished(Ctx(["loading", "credits"]), 50) and not kt.finished(Ctx(["result"]), 50) and not kt.finished(Ctx(["credits"]), 49)
    c = Ctx(["credits", "credits", "title"])
    assert kt.credits(c) == "title" and c.did == ["screenshot"] * kt.CREDIT_SHOTS + ["credits.skip"]


def test_stop_rules():
    """第 47–49 天：有重开额度就重开；没有就回标题，不打到死光。白色考验不再当"计划外"停下。"""
    class C:
        def __init__(self): self.calls = []
        def call(self, cmd, **kw):
            self.calls.append(cmd)
            return {}

    class X:
        def __init__(self): self.c, self.ov, self.day, self.out = C(), {}, 48, []
        def say(self, m): self.out.append(m)
        log = note = say
        def call(self, cmd, **kw): return self.c.call(cmd, **kw)
    def wd(day, can):
        x = X()
        x.day = day
        w = workday.Workday(x)
        w.n0, w.dead0, w.can_restart = 30, set(), can
        return w
    s = dict(K, agents=[F(i) for i in range(5)], energy=10, energyNeed=100, hostiles=[], playTime=100, creatures=[])
    w = wd(48, True)
    assert w.stop(dict(s)) and "坏结局" in w.fail_reason
    w = wd(48, False)
    assert w.stop(dict(s)) and w.stuck_reason and "game.title" in w.c.calls
    w = wd(47, True)
    fx = dict(s, agents=[F(i) for i in range(30)], hostiles=[{"id": 1, "kind": "ordeal", "ordealType": "FixerRed", "hp": 9}])
    assert not w.stop(dict(fx)) and not w.stuck_reason
    w = wd(40, True)
    assert w.stop(dict(fx, coreSuppression="NONE")) and "FixerOrdeal" in w.stuck_reason
    for can in (True, False):
        w = wd(46, can)
        w.claw.stuck = True
        assert w.stop(dict(fx)) and "引导超时" in (w.fail_reason if can else w.stuck_reason)
        assert "game.title" not in w.c.calls and "day.restart" not in w.c.calls


def test_black_zero_clock():
    """黑在会放出异想体的走廊：赶得及打死就不等人齐，赶不及就全撤；没有收容室或放出来无害的走廊照常打（第 10 周目第 46 天第 4 次）。"""
    from lobotomy_ctl.play import prepare
    assert kt.corridor("chokhmah-way6@creature") == "group@74"
    red, tool, safe = {"id": 1, "metaId": 100032, "qliphoth": 3, "qliphothMax": 3}, {"id": 2, "metaId": 300095, "isKit": True, "qliphothMax": 0}, {"id": 3, "metaId": 100009, "qliphothMax": 0}
    cells = {1: "chokhmah-way6@creature", 2: "chokhmah-way4@creature", 3: "left-down-way2@creature"}
    every, loose = kt.cell_corridors([red, tool, safe], cells)
    assert "group@74" in every and loose == {"group@74"} and kt.cell_corridors([dict(red, escaped=True), safe], cells)[1] == set()
    wd = Wd()
    wd.cell_of = cells
    fx = kt.Fixers(wd)
    h = {"id": 9, "kind": "ordeal", "ordealType": "FixerBlack", "hp": 1000, "maxHp": 1000, "passage": "group@74", "defense": kt.FIXER_DEF["FixerBlack"]}
    s = {"creatures": [red, tool, safe]}
    fx.pick = lambda h, pool, n, everyone=False: fx.eta.__setitem__(h["id"], eta[0]) or []
    eta = [20.0]
    assert fx.black_clock(s, [h], [], {}, 100.0) == set() and 9 in fx.rush and fx.late(h, [F(1, at="group@1")], 100.0) == []
    for t in (105.0, 110.0, 115.0, 120.0):
        hold = fx.black_clock(s, [h], [], {}, t)
    assert hold == {"group@74"} and not fx.rush and round(fx.zero[9][0]) == 20        # 还剩 16 秒，打死要 20 秒：不进
    assert fx.black_clock(s, [dict(h, passage="group@73")], [], {}, 125.0) == set() and round(fx.zero[9][0]) == 20       # 主房间里计时不走
    for t in range(130, 155, 5):
        fx.black_clock(s, [h], [], {}, float(t))
    assert fx.zero[9][1] == fx.ZERO_NEXT
    # 残血撤离上盾：颜色跟着身边的调律者，红活着时留子弹
    wd.bullet_t, acts = {}, []
    pale = {"id": 8, "ordealType": "FixerPale", "hp": 900, "passage": "group@1", "x": 0}
    b = {"bullets": {"current": 11, "unlocked": ["RESIST_P", "RESIST_R"]}}
    fx.cover(b, F(1, at="group@1"), [pale, dict(pale, id=7, ordealType="FixerRed", passage="group@9")], acts, 10.0)
    fx.cover(dict(bullets=dict(b["bullets"], current=10)), F(2, at="group@1"), [pale, dict(pale, id=7, ordealType="FixerRed", passage="group@9")], acts, 10.0)
    assert [(x[1]["type"], x[1]["target"]) for x in acts] == [("RESIST_P", 1)]
    # 小红帽：场上有调律者时它的走廊是禁区
    hood = {"id": 5, "kind": "creature", "metaId": kt.RED_HOOD, "risk": "WAW", "hp": 900, "passage": "group@74"}
    assert kt.fire([hood, h]) == {"group@74"} and kt.fire([hood]) == set() and kt.alephs([hood]) == [hood]
    # 站位：打黑最疼的分到两个部门，原来在那里的弱手先撤回
    val, prepare_value = {11: 12.0, 12: 9.0, 13: 5.0, 14: 1.0}, prepare.black_value
    prepare.black_value = lambda e: val[e["owner"]]
    try:
        p = {"agents": [{"id": i, "level": 5} for i in val], "sefiras": [{"sefira": "CHOKHMAH", "allocateMax": 1, "agents": [14]}, {"sefira": "BINAH", "allocateMax": 1, "agents": [12]}, {"sefira": "MALKUT", "allocateMax": 5, "agents": [11, 13]}]}
        assert prepare.stations(p, [{"type": "WEAPON", "owner": i} for i in val]) == ([14], [(11, "CHOKHMAH")])
    finally:
        prepare.black_value = prepare_value


def test_claw_hold():
    """爪趴着打不死就停在 1000 血；够打死、或已经在 25% 以下就不停；回血、普通阶段不停；引导卡死要报出来。"""
    wd = Wd()
    wd.bullet_t, ph = {}, ["GROGGY"]

    class C:
        def call(self, cmd, path="", depth=0):
            return 7 if path.endswith("[0].instanceId") else ph[0]
    wd.c = C()
    k = kt.Claw(wd)
    k.rb.state = "over"
    h = {"id": 7, "kind": "ordeal", "ordealType": "FixerClaw", "hp": 2255, "maxHp": 3000, "passage": "group@56", "defense": dict.fromkeys("RWBP", 0.4)}
    ags = [dict(F(i, at="group@56"), state="SUPPRESS_CREATURE") for i in range(1, 4)]
    s = {"playTime": 100, "bullets": {}}
    k.ulting(h, 100)
    k.ulting(dict(h, hp=1080), 107.2)
    assert 160 < k.best < 166 and k.hold(dict(h, hp=1080), 107.2)
    acts = []
    k.step(dict(s, playTime=107.3), ags, [dict(h, hp=1070)], acts, set())
    assert [a[0] for a in acts] == ["agent.move"] * 3 and k.holding
    assert not k.hold(dict(h, hp=700), 107.2) and not k.hold(dict(h, hp=1080), 103.0)       # 已经过线；还能趴 7 秒够打死
    ph[0] = "DEFAULT"
    acts = []
    k.step(dict(s, playTime=112), ags, [dict(h, hp=1000)], acts, set())
    assert any(a[0] == "agent.suppress" for a in acts) and not k.holding
    ph[0], notes = "CAPSULE_ALL", []
    wd.ctx.note = notes.append
    for t in (120, 140, 170, 175):
        k.ulting(dict(h, hp=600), t)
    assert k.stuck and len(notes) == 1


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f()
            print("ok", n)
