"""play/binah.py（905、第 49 天）单元级检查（不需要游戏）：python client/tests/test_binah.py"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from lobotomy_ctl.client import GameError  # noqa: E402
from lobotomy_ctl.play import binah as bn  # noqa: E402
from test_redmist import F, MAIN, SEF, Wd as RedWd  # noqa: E402


class C:
    def __init__(self):
        self.phase, self.action, self.cooling, self.over, self.calls, self.fail = "P1", "", False, {}, [], False

    def call(self, cmd, **kw):
        self.calls.append((cmd, kw))
        if cmd != "reflect.get":
            return {}
        if self.fail:
            raise GameError("x")
        p = kw["path"]
        if p == bn.rm.SCRIPT:
            return {"_currentPhase": self.phase, "_currentAction": f"<{self.action}>" if self.action else None, "_isInvincible": False, "_isHalted": False}
        if p.endswith("overloadTimer.started"):
            return self.cooling
        k = p.split("overloads[")[1].split("]")[0]
        if k not in self.over:
            raise GameError("null at overloads")
        return [{"instanceId": i} for i in self.over[k]]


CELL = {1: "malkuth-0-1@creature", 2: "malkuth-1-1@creature", 3: "malkuth-2-1@creature", 4: "malkuth-3-1@creature"}


class Wd(RedWd):
    def __init__(self):
        super().__init__()
        self.c, self.cell_of = C(), dict(CELL)
        self._matrix = {str(i): {str(c): {"R": 0.8, "W": 0.7, "B": 0.6, "P": 0.5} for c in CELL} for i in range(1, 60)}


    def _go(self, acts, taken, a, dest, tag):
        n = len(acts)
        super()._go(acts, taken, a, dest, tag)
        acts[n:] = [(x[0], {"agent": x[1]}) for x in acts[n:]]


def boss(d=0.8, hp=4000, at="group@56"):
    return {"id": 99, "kind": "boss", "hp": hp, "maxHp": 4000, "passage": at, "x": 60, "defense": dict.fromkeys("RWBP", d)}


def st(wd, agents, melts=(), t=0.0, h=None):
    return {"playTime": t, "agents": agents, "hostiles": [h or boss()],
            "creatures": [{"id": i, "metaId": 100001, "risk": "TETH", "state": "WAIT"} for i in CELL],
            "meltdowns": [{"creature": c, "secondsLeft": s, "handledBy": None} for c, s in melts]}


def turn(b, s):
    acts, taken = [], set()
    out = b.pre(s, s["agents"], s["hostiles"])
    b.step(s, s["agents"], s["hostiles"], acts, taken)
    return out, acts


def test_pure():
    assert [bn.mode(dict.fromkeys("RWBP", v)) for v in (0.8, 0.0, 0.1, 2.0)] == ["DEFAULT", "IMMUNE", "RESIST", "FATAL"]
    assert bn.window("BinahIdle", 2, "FATAL") == 28 and bn.window("BinahIdle", 31, "FATAL") == 0
    assert bn.window("BinahIdle", 2, "RESIST") == 0 and bn.window("BinahMovement", 4, "DEFAULT") == 16
    assert bn.window("", 0, "FATAL") == 0 and bn.window("BladeWaveThrow", 0, "DEFAULT") == 0
    assert bn.active({"coreSuppression": "BINAH"}) and not bn.active({"coreSuppression": "KETHER"})


def test_fire_rule():
    both, lf = {"BLACKFOG": True, "GOLDEN": True}, {"BLACKFOG": 30, "GOLDEN": 45}
    p = {"BLACKFOG", "GOLDEN"}
    assert bn.may_fire("BLACKFOG", both, lf, True, "RESIST", p) and bn.may_fire("GOLDEN", both, lf, True, "RESIST", p)
    assert not bn.may_fire("BLACKFOG", both, lf, False, "RESIST", p)                      # 人没到：先等
    late = {"BLACKFOG": 8, "GOLDEN": 23}
    assert bn.may_fire("BLACKFOG", both, late, False, "RESIST", p) and bn.may_fire("GOLDEN", both, late, False, "RESIST", p)
    one = {"BLACKFOG": True, "GOLDEN": False}
    assert not bn.may_fire("BLACKFOG", one, lf, True, "RESIST", p) and bn.may_fire("BLACKFOG", one, late, True, "RESIST", p)
    assert bn.may_fire("GOLDEN", both, lf, False, "FATAL", {"GOLDEN"})                    # 黑雾已解：马上
    assert not bn.may_fire("GOLDEN", {"GOLDEN": False}, {"GOLDEN": 1}, True, "FATAL", {"GOLDEN"})


def test_cycle():
    """放熔毁 -> 留两间、输出队不去解 -> 集合好同时开工 -> 趴下时打 -> 到点撤。"""
    wd = Wd()
    b = bn.Binah(wd)
    ags = [F(i, at="group@1") for i in range(1, 31)]
    wd.c.over, wd.c.action = {"BLACKFOG": [1, 2], "GOLDEN": [3, 4]}, "BinahMovement"
    m = [(1, 45), (2, 45), (3, 60), (4, 60)]
    (keep, out), acts = turn(b, st(wd, ags, m, 1, boss(0.1)))
    held = {v[0] for v in b.held.values()}
    assert keep == {1, 2, 3, 4} and len(held & {1, 2}) == 1 and len(held & {3, 4}) == 1        # 特殊熔毁熔毁模块一间都不碰
    assert {a[1]["creature"] for a in acts if a[0] == "agent.work"} == keep - held             # 另外两间当场派
    assert len(b.team) == 16 and len(out) == 18                       # 30 人：留 14 个解熔毁，另外 2 个守最后一间
    assert not [a for a in acts if a[0] == "agent.suppress"]
    # 只剩留着的两间，人已站进去，输出队在隔壁
    kb_, kg = b.held["BLACKFOG"], b.held["GOLDEN"]
    for a in ags:
        if a["id"] == kb_[1]: a["passage"] = CELL[kb_[0]]
        elif a["id"] == kg[1]: a["passage"] = CELL[kg[0]]
        elif a["id"] in b.team: a["passage"], a["x"] = bn.rm.stage_passage("group@56", SEF, {"group@56"}), 80
    wd.c.over = {"BLACKFOG": [kb_[0]], "GOLDEN": [kg[0]]}
    _, acts = turn(b, st(wd, ags, [(kb_[0], 30), (kg[0], 45)], 16, boss(0.1)))
    works = {a[1]["creature"] for a in acts if a[0] == "agent.work"}
    assert works == {kb_[0], kg[0]}, acts
    # 趴下、FATAL
    wd.c.over, wd.c.action, wd.c.cooling = {}, "BinahIdle", True
    _, acts = turn(b, st(wd, ags, (), 18, boss(2.0)))
    hit = [a for a in acts if a[0] == "agent.suppress"]
    assert hit and len(hit[0][1]["agents"]) >= 14 and hit[0][1]["kind"] == "boss"
    for a in ags:
        if a["id"] in b.team: a["passage"] = "group@56"
    _, acts = turn(b, st(wd, ags, (), 46, boss(2.0, 900)))
    assert not [a for a in acts if a[0] == "agent.suppress"] and any(a[0] == "BINAH-FLEE" for a in acts)


def test_provoke():
    """冷却中不去招惹；冷却完、人都扛得住黑刺才派一个人；她一出手就撤。"""
    wd = Wd()
    b = bn.Binah(wd)
    ags = [F(i, at="group@1") for i in range(1, 31)]
    wd.c.cooling = True
    assert not [a for a in turn(b, st(wd, ags, (), 5))[1] if a[0] == "agent.suppress"]
    wd.c.cooling = False
    ags[5]["hp"] = 20
    assert not [a for a in turn(b, st(wd, ags, (), 6))[1] if a[0] == "agent.suppress"]
    ags[5]["hp"] = 110
    assert not [a for a in turn(b, st(wd, ags, (), 7))[1] if a[0] == "agent.suppress"] and b.state == "stage"      # 先集合
    for a in ags:
        if a["id"] in b.team: a["passage"], a["x"] = bn.rm.stage_passage("group@56", SEF, {"group@56"}), 80
    sup = [a for a in turn(b, st(wd, ags, (), 8))[1] if a[0] == "agent.suppress"]
    assert len(sup) == 1 and len(sup[0][1]["agents"]) == 1 and b.state == "bait"
    who = sup[0][1]["agents"][0]
    assert not [a for a in turn(b, st(wd, ags, (), 9))[1] if a[0] == "agent.suppress"]         # 不重复下令
    wd.c.action = "BlackThron"
    next(a for a in ags if a["id"] == who)["passage"] = "group@56"
    _, acts = turn(b, st(wd, ags, (), 12))
    # 黑刺期间能动的人都在走（包括引她的人），目的地不是原地、不是她的走廊；走到了再换一个；动作结束后清掉
    mv = {a[1]["agent"]: b.dodge_to[a[1]["agent"]] for a in acts if a[0] == "BINAH-DODGE"}
    assert who in mv and len(mv) == len(ags) and all(b.dodge_to[a["id"]] not in (a["passage"], "group@56") for a in ags)
    assert len(set(mv.values())) > 3
    wd.c.action = "BinahOverloadActivation"
    _, acts = turn(b, st(wd, ags, (), 16))
    assert ("BINAH-FLEE", {"agent": who}) in [(a[0], a[1]) for a in acts] and b.state == "rest" and not b.dodge_to


def test_column_and_shield():
    """石柱：先全员去解，每间都有人了输出队才集合。黑刺起手时一下会死的人给黑盾；P1 给 P3 留子弹。"""
    wd = Wd()
    b = bn.Binah(wd)
    ags = [F(i, at="group@1") for i in range(1, 31)]
    wd.c.phase, wd.c.over, wd.c.action = "P3", {"COLUMN": [1, 2]}, "EightColumn"
    s = st(wd, ags, [(1, 45), (2, 45)], 1, boss(0.0))
    _, acts = turn(b, s)
    assert len([a for a in acts if a[0] == "agent.work"]) == 2 and not b.covered and not any(a[0] == "BINAH-STAGE" for a in acts)
    for m in s["meltdowns"]:
        m["handledBy"] = 7
    _, acts = turn(b, s)
    assert b.covered and any(a[0] == "BINAH-STAGE" for a in acts)
    wd.c.over, wd.c.action = {}, "BlackThron"
    ags[3]["hp"] = 5
    s = dict(st(wd, ags, (), 30), bullets={"current": 10, "unlocked": ["RESIST_B"]})
    assert [a[1]["target"] for a in turn(b, s)[1] if a[0] == "bullet.fire"] == [4]
    wd.c.phase, b.shield_t = "P1", {}
    assert not [a for a in turn(b, s)[1] if a[0] == "bullet.fire"]


def test_kit_and_help():
    """特殊熔毁落在工具上、或熔毁模块没派人：就近派；解掉后停用工具。"""
    wd = Wd()
    b = bn.Binah(wd)
    ags = [F(i, at="group@1") for i in range(1, 31)]
    s = st(wd, ags, [(1, 40), (2, 30)], 1, boss(0.1))
    s["creatures"][0]["isKit"] = True
    wd.c.over, wd.c.action = {"WAVE": [1, 2]}, "BinahMovement"
    _, acts = turn(b, s)
    kit = [a for a in acts if a[0] == "agent.kit"]
    assert len(kit) == 1 and kit[0][1]["creature"] == 1 and [a for a in acts if a[0] == "agent.work"][0][1]["creature"] == 2
    wd.c.over = {}
    turn(b, st(wd, ags, (), 10))
    turn(b, st(wd, ags, (), 14))
    assert ("creature.stop_channel", {"creature": 1}) in wd.c.calls and not b.kits


def test_armor_plan():
    """按黑抗配护甲：血少的人先挑，一件只给一个人。"""
    inv = [dict(instanceId=i, id=i, type="ARMOR", owner=None) for i in (10, 11)] + [dict(instanceId=12, id=12, type="WEAPON", owner=None)]
    co = lambda e, t: {10: 0.5, 11: 1.3}[e["id"]]
    ags = [{"id": 1, "maxHp": 110, "maxSp": 110}, {"id": 2, "maxHp": 90, "maxSp": 110}, {"id": 3, "maxHp": 120, "maxSp": 120}]
    assert bn.armor_plan(ags, inv, co, lambda a, e: True) == {2: 10, 1: 11}
    inv = [dict(instanceId=1, id=1, type="ARMOR", grade="2"), dict(instanceId=2, id=2, type="ARMOR", grade="4")]       # 等级差：TETH 0.7×1.5 不如 WAW 0.8
    assert bn.armor_plan(ags[:1], inv, lambda e, t: {1: 0.7, 2: 0.8}[e["id"]], lambda a, e: True) == {1: 2}


def test_kit_rules():
    """第 43 天死 6 人的规则：笔记本拿够 31 秒并工作过才还；血肉偶像祷告 21.5 秒才停；泰迪不派同一个人。"""
    wd = Wd()
    b = bn.Binah(wd)
    b.ready = lambda ags: False
    ags = [F(i, at="group@1") for i in range(1, 31)]
    s = lambda t: st(wd, ags, (), t)
    def facility(s, **metas):
        for x in s["creatures"]:
            if x["id"] == 1:
                x.update(isKit=True, metaId=metas["kit"])
        return s
    stop = lambda: [c for c in wd.c.calls if c[0] in ("creature.stop_channel", "agent.kit_return")]
    b.kits = {1: [1, None, False]}
    turn(b, facility(s(10), kit=300004)); turn(b, facility(s(25), kit=300004))
    assert not stop() and b.kits
    turn(b, facility(s(32), kit=300004))
    assert stop() and not b.kits
    wd.c.calls.clear()
    b.kits = {1: [1, None, False]}
    _, acts = turn(b, facility(s(40), kit=300002))
    assert [a[1]["agent"] for a in acts if a[0] == "agent.work"] == [1]         # 先去做一次普通工作
    ags[0].update(state="MANAGE", target=2, passage=CELL[2])
    turn(b, facility(s(80), kit=300002))
    assert b.kits[1][2] and not stop()                                          # 还在工作：不还
    ags[0].update(state="IDLE", target=None)
    turn(b, facility(s(90), kit=300002))
    assert stop() and not b.kits
    b = bn.Binah(wd)
    b.over, b.known, b.read_binah = {"COLUMN": {2}}, frozenset({2}), lambda s, h: None
    ss = st(wd, ags, ((2, 60),), 100)
    from lobotomy_ctl import knowledge as kb
    tm = next(m for m in kb.RULES if kb.RULES[m].get("no_repeat_agent"))
    ss["creatures"][1]["metaId"] = tm
    b.last = {2: 5}
    _, acts = turn(b, ss)
    assert [a[1]["agent"] for a in acts if a[0] == "agent.work"] not in ([5], [])


def test_run9_plan():
    """第 9 周目：观察没满的候选重扣（904），裸巢（红武器来源）不扣；第 8 周目的表不受影响。"""
    from lobotomy_ctl import schedule
    from lobotomy_ctl.play import story
    assert not schedule.validate(9) and not any(d.observed_only for d in schedule.days(8).values())
    team = {"levels": [5] * 30, "facility": []}
    old, ok = schedule.ACTIVE_RUN, story.max_ok_risk
    story.max_ok_risk = lambda tm: 5
    try:
        def score(meta, code, run):
            schedule.ACTIVE_RUN = run
            return story.score_candidate({"metaId": meta, "code": code, "risk": "WAW", "observeLevel": 1}, 28, team, {})
        a8, a9 = score(100033, "F-02-58", 8), score(100033, "F-02-58", 9)
        assert a8[0] - a9[0] > 0 and any("904" in w for w in a9[1]) and not any("904" in w for w in a8[1])
        assert not any("904" in w for w in score(100046, "O-02-74", 9)[1])
    finally:
        schedule.ACTIVE_RUN, story.max_ok_risk = old, ok


def test_read_error_and_phase():
    wd = Wd()
    b = bn.Binah(wd)
    wd.c.fail = True
    ags = [F(i) for i in range(1, 31)]
    assert not [a for a in turn(b, st(wd, ags, (), 5))[1] if a[0] == "agent.suppress"]        # 读不到状态：不进她的走廊
    wd.c.fail, wd.c.phase = False, "P3"
    turn(b, st(wd, ags, (), 6))
    assert b.realtime_only() and b.verdict(17, 30) and not b.verdict(5, 30)


def test_plugin_fields():
    """新插件：阶段、动作、冷却在 hostiles 里，熔毁种类在 meltdowns 里，一次 reflect.get 都不用；结果和逐项读一样。"""
    wd = Wd()
    b = bn.Binah(wd)
    wd.c.fail = True                    # 还去 reflect 就会读不到
    h = dict(boss(), phase="P2", action="BinahIdle", actionElapsed=3.0, invincible=False, overloadCooldown=True)
    s = st(wd, [F(i) for i in range(1, 31)], ((1, 40), (2, 40), (3, 55), (4, 55)), 50, h)
    for m, k in zip(s["meltdowns"], ("GOLDEN", "GOLDEN", "BLACKFOG", "DEFAULT")):
        m["kind"] = k
    b.read_binah(s, h)
    assert b.over == {"GOLDEN": {1, 2}, "BLACKFOG": {3}} and b.cycles == 1
    assert (b.phase, b.action, b.act_t, b.cooling, b.invincible) == ("P2", "BinahIdle", 47.0, True, False)
    assert not wd.c.calls and not b.read_err
    b.read_binah(dict(s, playTime=51, meltdowns=[dict(s["meltdowns"][3])]), dict(h, action=None, actionElapsed=None, phase="P3"))
    assert b.over == {} and b.action == "" and b.act_t == 51 and b.realtime_only()


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f()
            print("ok", n)
