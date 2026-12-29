"""play/redmist.py（格布拉核心 705）单元级检查（不需要游戏）：python client/tests/test_redmist.py"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from lobotomy_ctl import realtime  # noqa: E402
from lobotomy_ctl.play import redmist as rm  # noqa: E402

SEF = {p: "MALKUT" for p in (realtime.map_graph()[2] if realtime.map_graph() else {})}
for _p, _d in {**{f"group@{i}": "TIPERERTH1" for i in range(46, 51)}, **{f"group@{i}": "TIPERERTH2" for i in range(51, 55)},
               **{f"group@{i}": "GEBURAH" for i in range(55, 62)}, **{f"group@{i}": "CHESED" for i in range(62, 69)}}.items():
    SEF[_p] = _d
MAIN = {"MALKUT": "group@1", "TIPERERTH1": "group@47", "TIPERERTH2": "group@51", "GEBURAH": "group@55", "CHESED": "group@62"}


def F(i, weapon="黑天鹅", dmg=("B 6-7", "B 6-7"), at="group@1", d=None, lv=4, **kw):
    a = dict(id=i, name=f"a{i}", level=5, weapon=weapon, hp=110, maxHp=110, sp=110, maxSp=110, state="IDLE", dead=False, panic=False,
             passage=at, x=0, sefira="MALKUT",
             combat={"attackLevel": 4, "defenseLevel": lv, "defense": d or {"R": 0.6, "W": 0.6, "B": 0.8, "P": 1.5}, "weaponDmg": list(dmg)})
    a.update(kw)
    return a


class C:
    def __init__(self):
        self.phase, self.action, self.cum, self.groggy, self.calls, self.squads = "P1", "GeburahIdle", 0.0, False, [], 0

    def call(self, cmd, **kw):
        self.calls.append((cmd, kw))
        p = kw.get("path", "")
        if p == rm.SCRIPT:
            return {"_phase": self.phase, "_currentAction": f"<{self.action}>"}
        return {"curCumlatiedDamage": self.cum, "_isGroggy": self.groggy, "Count": self.squads, "instanceId": 3}.get(p.split(".")[-1])


class Wd:
    def __init__(self):
        self.c, self.sef_of, self.main_room = C(), SEF, MAIN
        self.iso = {"MALKUT": ["malkuth-0-1@creature", "malkuth-1-1@creature"]}
        self.go_t, self.t_wall, self._ticks, self.out = {}, {}, 1, []
        self.ctx = self

    def say(self, m): self.out.append(m)
    log = note = say

    def _go(self, acts, taken, a, dest, why):
        if dest and dest != a.get("passage"):
            self.go_t[a["id"]] = (dest, 0)
            acts.append((why, a["id"], dest))
        taken.add(a["id"])


def B(hp=3000, at="group@56", phase="P1"):
    return {"id": 99, "kind": "boss", "hp": hp, "maxHp": 3000, "passage": at, "x": 60, "defense": rm.DEF[phase]}


def test_numbers():
    a = F(1)
    assert rm.mult(a) == 1.0 and rm.mult(F(1, lv=3)) == 1.2 and rm.mult(F(1, lv=2)) == 1.5
    assert rm.took(a, "R", 100) == (60.0, 0.0) and rm.took(a, "B", 100) == (80.0, 80.0) and abs(rm.took(a, "P", 60)[0] - 99) < 1e-6
    assert rm.phase_of(rm.DEF["P3"]) == "P3" and rm.phase_of({"R": .9, "W": .9, "B": .9, "P": 1}) == "P1"
    assert rm.fit(a, "P2") and not rm.fit(dict(a, hp=85), "P2") and rm.fit(dict(a, hp=85), "P2", rm.LOOSE) and not rm.fit(dict(a, sp=55), "P1")
    assert rm.active({"coreSuppression": "GEBURAH"}) and not rm.active({})


def test_team():
    """P3 只要远程（够 25 DPS 时）；收尾的人红 100 打不死；队伍按满血算，残血的等回满。"""
    far = [F(i, weapon="新星之声", dmg=("W 8-12", "W 9-11", "W 11-16")) for i in (1, 2)]
    near = [F(i, weapon="伐木者", dmg=("R 15-21",), lv=3) for i in (3, 4, 5)]       # 每人约 6.4 DPS
    assert {a["id"] for a in rm.pick_team(far + near, "P3")} == {1, 2}
    assert {a["id"] for a in rm.pick_team(near, "P3", scale=rm.LOOSE)} == {3, 4, 5} and not rm.pick_team(near, "P3")
    weak = F(6, d={"R": 1.2, "W": 1, "B": 1, "P": 2})
    assert rm.finishers(far + [weak], "P1") == {1, 2}
    assert rm.need_scale(near, "P1") == rm.LOOSE and rm.need_scale(far + near * 3, "P1") == 1.0
    assert rm.pick_team([dict(far[0], hp=10)], "P3") and not rm.pick_team([dict(far[0], hp=10)], "P3", full=False)
    assert not rm.pick_team([dict(far[0], panic=True)], "P1")


def test_map():
    """集合点在隔壁；走路不穿过她的走廊；P4 站位是挨着的收容室。"""
    st = rm.stage_passage("group@56", SEF)
    assert st and st != "group@56" and SEF[st] == "GEBURAH", st
    a = F(1, at="group@51")
    assert rm.walk_s(a, "group@55", SEF) > 0
    assert rm.walk_s(a, "group@59", SEF, {"group@55", "group@56", "group@57", "group@58", "group@60", "group@61"}) is None
    cells = ["malkuth-0-1@creature", "Tiphereth1-left-way2@creature", "Tiphereth2-left-way2@creature", "malkuth-1-1@creature"]
    ps = rm.cluster(cells, SEF, 2)
    assert len(set(ps)) == 2 and len({p[:7] for p in ps}) == 1, ps
    assert "malkuth-0-1@creature" not in rm.cluster(cells, SEF, 3, {"malkuth-0-1@creature"})


def test_dead_end():
    """她在马库特主房间时，集合点、撤退的收容室选外面那一侧；困在里面的用子弹回血；主力回不上来就放宽门槛，不派一个人去磨。"""
    good = rm.outside(MAIN.values(), SEF, {"group@1"})
    st = rm.stage_passage("group@1", SEF, {"group@1"}, MAIN.values())
    ids = realtime.map_graph()[2]
    assert st != "group@6" and any(i in good for i in ids[st]), st
    r = rm.RedMist(Wd())
    acts = []
    r._heal({"bullets": {"current": 8, "unlocked": ["RECOVER_HP", "RECOVER_MENTAL"]}}, [F(1, hp=60, sp=40), F(2, hp=60)], acts)
    assert [(a[1]["type"], a[1]["target"]) for a in acts] == [("RECOVER_HP", 1), ("RECOVER_MENTAL", 1)]
    strong = [F(i, hp=40, sp=110) for i in (1, 2, 3)]
    mid = [F(i, hp=80, sp=110) for i in range(4, 12)]
    r.phase, r.t0, r.rab_state, r.wd.c.phase = "P2", 0, "over", "P2"
    r.step({"playTime": 400, "bullets": {}}, strong + mid, [B(at="group@1", phase="P2")], [], set())
    assert r.scale == rm.LOOSE and len(r.team) == 8 and not r.team & {1, 2, 3}, (r.scale, r.team)


def test_flow():
    """休息 -> 集合 -> 打 -> 差 CLOSE 时只留收尾 -> 大招时全员进收容室 -> 站定后休息；P4 喘息时全上、第 17 秒撤。"""
    wd = Wd()
    r = rm.RedMist(wd)
    ags = [F(i) for i in range(1, 9)]
    weak = F(9, d={"R": 1.2, "W": 1.2, "B": 1, "P": 2})
    ags.append(weak)
    def tick(t, **b):
        acts, taken = [], set()
        r.step({"playTime": t, "bullets": {}, "meltdownMax": 14, "meltdownGauge": 0}, ags, [B(phase=wd.c.phase, **b)], acts, taken)
        return acts
    tick(1)
    assert r.state == "gather" and r.team == set(range(1, 9)), (r.state, r.team)
    acts = tick(2)
    spot = rm.stage_passage("group@56", SEF, {"group@56"}, MAIN.values())
    assert {a[2] for a in acts if a[0] == "RED-STAGE"} == {spot}
    for a in ags:
        a["passage"] = spot if a["id"] in r.team else "malkuth-0-1@creature"
    tick(3)
    assert r.state == "fight"
    acts = tick(4)
    assert acts[0][0] == "agent.suppress" and set(acts[0][1]["agents"]) == r.team and acts[0][1]["kind"] == "boss"
    ags[0]["hp"] = 35                                   # 扛不住：撤，其余继续，不重复下命令
    acts = tick(5)
    assert [a[1] for a in acts if a[0] == "RED-HURT"] == [1] and not any(a[0] == "agent.suppress" for a in acts)
    wd.c.cum = 800
    acts = tick(6, hp=2200)
    assert len(r.team) == rm.FINISH and any(a[0] == "RED-CLOSE" for a in acts)
    wd.c.action = "GreedyTelepeort"
    tick(7, hp=2000)
    assert r.state == "flee" and not r.team
    wd.c.action, wd.c.cum = "GeburahIdle", 0
    tick(8, hp=2000, at="group@62")
    assert r.state == "flee"
    tick(12, hp=2000, at="group@62")
    assert r.state == "rest"
    # P4
    for a in ags:
        a.update(hp=110, passage="group@51", x=0)
    wd.c.phase, wd.c.action = "P4", "GeburahIdle"
    acts = tick(20, at="group@52")
    assert r.state == "p4" and any(a[0] == "RED-SPREAD" for a in acts) and not any(a[0] == "agent.suppress" for a in acts)
    wd.c.groggy = True
    acts = tick(30, at="group@51")
    assert any(a[0] == "agent.suppress" and len(a[1]["agents"]) == 9 for a in acts), acts
    acts = tick(48, at="group@51")                      # 喘息第 18 秒，打不死：撤
    assert not any(a[0] == "agent.suppress" for a in acts) and any(a[0] == "RED-SPREAD" for a in acts)
    assert {a[2] for a in acts if a[0] == "RED-SPREAD"} <= set(wd.iso["MALKUT"]) and set(r.spots) == set(range(1, 10))
    wd.c.groggy = False
    ags[2].update(hp=20, passage="malkuth-0-1@creature")
    acts = tick(60, at="group@51")                      # 伤重的去主房间回血
    assert next(a[2] for a in acts if a[:2] == ("RED-SPREAD", 3)) in MAIN.values(), acts


def test_chase_and_read_error():
    wd = Wd()
    r = rm.RedMist(wd)
    wd.c.phase, wd.c.action = "P4", "ChaseAction"
    acts = []
    r.step({"playTime": 5, "bullets": {"current": 3, "unlocked": ["RESIST_P"]}}, [F(3)], [B(phase="P4")], acts, set())
    assert r.chasing == 3
    wd = Wd()
    r = rm.RedMist(wd)
    def boom(*a, **k):
        raise rm.GameError("x")
    wd.c.call = boom
    r.read(B(hp=1700, phase="P2"))
    assert r.phase == "P2" and r.cum == 300 and r.read_err
    assert r.verdict(32, 39) and not r.verdict(22, 39)


def test_read_fields():
    """状态优先取 hostiles[]，不再 reflect.get；旧插件上动作没有 _isGroggy（两次读取之间换了动作）不算整个读不到。"""
    wd = Wd()
    r = rm.RedMist(wd)
    f = {"action": "GeburahIdle", "actionElapsed": 4.0, "groggy": True, "stepDamage": 640.5}
    r.read(dict(B(phase="P4"), phase="P4", **f))
    assert (r.phase, r.action, r.cum, r.groggy, r.chasing) == ("P4", "GeburahIdle", 640.5, True, None) and not wd.c.calls
    acts = []
    r.step({"playTime": 5, "bullets": {"current": 3, "unlocked": ["RESIST_P"]}}, [F(3)],
           [dict(B(phase="P4"), phase="P4", action="ChaseAction", groggy=False, stepDamage=0, chasing=3)], acts, set())
    assert r.chasing == 3 and not wd.c.calls
    r.read(dict(B(), phase="END", action=None, groggy=False, stepDamage=0))
    assert r.phase == "P4" and r.action == "" and r.chasing is None
    real = wd.c.call

    def raced(cmd, **kw):
        if "_currentAction." in kw.get("path", ""):
            raise rm.GameError("member not found: MoveNodeAction._isGroggy")
        return real(cmd, **kw)
    wd.c.call, wd.c.cum, wd.c.phase = raced, 250, "P3"
    r.read(B(phase="P1"))
    assert (r.phase, r.cum, r.groggy, r.read_err) == ("P3", 250, False, False)


def test_rabbits_in():
    """兔子在场：主房间的人进收容室、收容室的不出来、电梯里的不改命令、不去兔子的部门；大招时休息的人也躲；P3 兔子还在也不卡死。"""
    wd = Wd()
    r = rm.RedMist(wd)
    r.phase, r.rab, r.rab_state, r.rab_t = "P2", ("TIPERERTH1",), "on", 10
    wd.c.phase, wd.c.squads = "P2", 4
    wd.iso = dict(wd.iso, TIPERERTH2=["Tiphereth2-left-way2@creature"])
    ags = [F(1), F(2, at="malkuth-0-1@creature"), F(3, at=None), F(4, at="group@51")]
    acts = []
    r.step({"playTime": 20, "bullets": {}}, ags, [B(at="group@47", phase="P2")], acts, set())
    assert [a[:2] for a in acts] == [("RED-HIDE", 1)] or {a[1] for a in acts} <= {1, 4}, acts
    assert all("Tiphereth" not in str(a[2]) for a in acts) and not r.quiet(B())
    wd.c.squads, wd.c.phase = 0, "P3"
    r.step({"playTime": 30, "bullets": {}}, ags, [B(at="group@47", phase="P3")], [], set())
    assert r.rab_state == "over"
    r.state, r.team = "rest", set()
    assert r.quiet(B())
    wd.c.action, acts = "DacapoThrow", []
    r.step({"playTime": 40, "bullets": {}}, ags, [B(at="group@47", phase="P3")], acts, set())
    assert r.state == "flee" and ("RED-HIDE", 1) in [a[:2] for a in acts] and not r.quiet(B())


def test_in_line():
    """枪沿水平线飞：和她同一高度的收容室、走廊不躲、不集合。"""
    assert rm.in_line("Tiphereth1-left-way2@creature", "group@47") and not rm.in_line("group@51", "group@47")
    wd = Wd()
    wd.iso = {"TIPERERTH1": ["Tiphereth1-left-way2@creature"], "MALKUT": ["malkuth-0-1@creature"]}
    r = rm.RedMist(wd)
    a, h = F(1, at="Tiphereth1-left-way2@creature"), B(at="group@47", phase="P2")
    assert r._cell(a, {"group@47"}, h) == "Tiphereth1-left-way2@creature"      # P1 没有枪：不动
    r.phase = "P2"
    assert r._cell(a, set(), h) == "malkuth-0-1@creature", r._cell(a, set(), h)
    wd.main_room = {"YESOD": "group@32", "MALKUT": "group@1"}
    r.where = ("group@24", None)                                                # 霍德、耶索德主房间一样高
    assert r._rest_room(F(1, at="group@32"), {"group@24"}, {}) == "group@1"


def test_p2_last_kill():
    """兔子留给 P3（剩 1000 或她在提法列特）；P2 最后一刀只上 P3、P4 用不上的 4 人；P2 不发子弹；P3 近战只要扛得住苍的。"""
    ags = [F(i, dmg=("B %d-%d" % (2 + i, 2 + i),) * 2) for i in range(1, 9)]
    assert rm.finishers(ags, "P2", last=True) == {a["id"] for a in rm.last_crew(ags)} and len(rm.last_crew(ags)) == rm.LAST_CREW
    strong = F(20, weapon="伐木者", dmg=("R 60-70", "B 20-20"), lv=5)
    assert 20 not in {a["id"] for a in rm.last_crew(ags + [strong])} and rm.finishers([strong], "P2", last=True) == set()
    r = rm.RedMist(Wd())
    r.wd.c.phase = "P2"
    r.step({"playTime": 1, "bullets": {}}, ags, [B(hp=2000, phase="P2")], [], set())
    assert r.rab_state is None
    r = rm.RedMist(Wd())
    r.wd.c.phase = "P2"
    r.step({"playTime": 1, "bullets": {}}, ags, [B(hp=1000, phase="P2")], [], set())
    assert r.rab_state is None
    for hp, at, dept in ((1000, "group@56", "GEBURAH"), (3000, "group@47", "TIPERERTH1"), (3000, "group@56", None)):
        r = rm.RedMist(Wd())
        r.wd.c.phase = "P3"
        top = [F(i, weapon="新星之声", dmg=("W 8-12", "W 9-11", "W 11-16")) for i in (31, 32)]
        r.step({"playTime": 1, "bullets": {}}, ags + top, [B(hp=hp, at=at, phase="P3")], [], set())
        assert (r.rab == (dept,) and r.rab_state) if dept else r.rab_state is None, (hp, at, r.rab)
    r = rm.RedMist(Wd())
    r.wd.c.phase = "P3"
    r.step({"playTime": 1, "bullets": {}}, ags, [B(hp=2800, phase="P3")], [], set())
    assert r.rab == ("GEBURAH",)                        # 主力不够：先叫兔子，不派近战去送
    r = rm.RedMist(Wd())
    r.wd.c.phase, r.state, r.team, r.rab_state = "P2", "fight", {1, 2}, "over"
    acts = []
    r.step({"playTime": 9, "bullets": {"current": 1, "unlocked": ["RECOVER_HP"]}}, [dict(ags[0], hp=70), ags[1]], [B(hp=1900, phase="P2")], acts, set())
    assert ("RED-HURT", 1) in [a[:2] for a in acts] and not any(a[0] == "bullet.fire" for a in acts)
    far = [F(i, weapon="新星之声", dmg=("W 8-12", "W 9-11", "W 11-16")) for i in (11, 12)]
    alp = F(13, weapon="伐木者", dmg=("R 15-21",), d={"R": 0.4, "W": 0.4, "B": 0.2, "P": 1.0}, lv=5)
    assert {a["id"] for a in rm.pick_team(far + [alp, F(14, weapon="伐木者", dmg=("R 15-21",), lv=3)], "P3")} == {11, 12}     # 远程够用：近战留给 P4
    assert {a["id"] for a in rm.pick_team([dict(a, dead=True) for a in far] + [alp], "P3")} == {13}


def test_p3_dodge_and_bullet():
    """糯米团起手：±9 内的近战往自己这一侧走开，远程接着打；打完回去。远程挨一枪后一发子弹够再扛一枪就不撤。"""
    far = F(11, weapon="新星之声", dmg=("W 8-12", "W 9-11", "W 11-16"), at="group@56")
    mel = F(13, weapon="伐木者", dmg=("R 15-21",), d={"R": 0.4, "W": 0.4, "B": 0.4, "P": 1.0}, lv=5, at="group@56")
    g = realtime.map_graph()
    xs = [g[0][i][0] for i in g[2]["group@56"]]
    mid = (min(xs) + max(xs)) / 2
    r = rm.RedMist(Wd())
    r.state, r.team, r.phase = "fight", {11, 13}, "P3"
    def tick(t, act, hp=2900, bullets=5, **kw):
        acts = []
        mel["x"], far["x"] = mid + 3, mid + 14
        far.update(kw)
        r.step({"playTime": t, "bullets": {"current": bullets, "unlocked": ["RECOVER_HP"]}}, [far, mel],
               [dict(B(hp=hp, phase="P3"), x=mid, phase="P3", action=act, stepDamage=100, groggy=False)], acts, set())
        return acts
    assert set(tick(10, "GeburahIdle")[0][1]["agents"]) == {11, 13}
    acts = tick(11, "DangoAttackAction")
    dodge = [a for a in acts if a[0] == "RED-DODGE"]
    assert [a[1] for a in dodge] == [13] and dodge[0][2] == rm.way_out(mel, {"passage": "group@56", "x": mid}, SEF) != "group@56", acts
    assert {11, 13} == r.team and r.state == "fight"
    back = tick(16, "GeburahIdle")
    assert any(a[0] == "agent.suppress" and 13 in a[1]["agents"] for a in back), back
    assert rm.way_out(dict(mel, x=mid - 3), {"passage": "group@56", "x": mid}, SEF) != dodge[0][2]
    acts = tick(18, "GeburahIdle", hp=70)
    acts = tick(19, "GeburahIdle")
    far["hp"] = 70                                      # 黑 80 打死，+25 就扛得住
    acts = []
    r.step({"playTime": 20, "bullets": {"current": 5, "unlocked": ["RECOVER_HP"]}}, [far, mel],
           [dict(B(hp=2900, phase="P3"), x=mid, phase="P3", action="GeburahIdle", stepDamage=100, groggy=False)], acts, set())
    assert any(a[0] == "bullet.fire" and a[1]["target"] == 11 for a in acts) and 11 in r.team, acts
    far["hp"] = 30                                      # 一发救不回来：撤
    acts = []
    r.step({"playTime": 30, "bullets": {"current": 5, "unlocked": ["RECOVER_HP"]}}, [far, mel],
           [dict(B(hp=2900, phase="P3"), x=mid, phase="P3", action="GeburahIdle", stepDamage=100, groggy=False)], acts, set())
    assert ("RED-HURT", 11) in [a[:2] for a in acts] and 11 not in r.team


def test_door_spot():
    """第 45 天第 3 次：她在霍德主房间右门边（x=58.8），人都在左边：从左门进，不从她面前穿过去；她站在门边就等。"""
    ags = [F(i, weapon="新星之声", dmg=("W 8-12", "W 9-11", "W 11-16"), at="group@32", x=0) for i in (1, 2)]
    h = dict(B(at="group@24", phase="P3"), x=58.8)
    assert not rm.clean(ags[0], "group@28", SEF, "group@24") and rm.clean(ags[0], "group@36", SEF, "group@24")
    sd = rm.door_sides(ags, h, "P3", SEF)
    assert {i: q for i, (q, _) in sd.items()} == {1: "group@36", 2: "group@36"} and sd[1][1] >= rm.DOOR_GAP, sd
    assert rm.door_sides(ags, dict(h, x=41), "P3", SEF)[1][0] == "group@36"        # 另一侧谁也到不了
    other = dict(F(3), passage="group@28", x=None)
    assert rm.door_sides(ags + [other], dict(h, x=50), "P3", SEF)[3][0] == "group@28"      # 她两边各有人：各走各的门
    r = rm.RedMist(Wd())
    r.wd.c.phase, r.rab_state = "P3", "over"
    def tick(t, x):
        r.step({"playTime": t, "bullets": {}}, ags, [dict(h, x=x)], [], set())
        return r.state
    assert tick(1, 41) == "rest" and tick(20, 41) == "rest"
    assert tick(25, 58.8) == "gather" and r.sides == {1: "group@36", 2: "group@36"} and r.team == {1, 2}
    for a in ags:
        a["passage"] = "group@36"
    assert tick(26, 42) == "gather" and tick(30, 57.2) == "fight"


def test_armor_plan():
    """输出高的先挑，按黑、红里最疼的一下配；一件只给一个人。"""
    top, low = F(1, weapon="新星之声", dmg=("W 8-12",) * 3), F(2, dmg=("B 1-2",))
    inv = [dict(instanceId=i, id=i, type="ARMOR", grade="4", owner=None) for i in (10, 11)]
    co = lambda e, t: {10: {"B": 0.8, "R": 0.8, "W": 0.8}, 11: {"B": 1.3, "R": 0.6, "W": 0.6}}[e["id"]][t]
    assert rm.armor_plan([low, top], inv, co, lambda a, e: True) == {1: 10, 2: 11}


def test_prestage():
    """P3 最后一段：先定 P4 站位，闲人躲进那几间；P1、P2 给后面留子弹。"""
    wd = Wd()
    r = rm.RedMist(wd)
    assert r.bullets_keep() == rm.P34_BULLETS
    r.phase = "P3"
    assert r.bullets_keep() == 0
    ags = {i: F(i) for i in range(1, 5)}
    h = B(hp=2500, phase="P3")
    r._prestage(ags, h)
    assert not r.pre4
    r._prestage(ags, dict(h, hp=900))
    assert r.pre4 and set(r.spots) == {1, 2, 3, 4} and set(r.spots.values()) <= set(wd.iso["MALKUT"]) and not r.rab_spots
    assert r._cell(F(1), {"group@56"}, h) in r.spots.values()


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
            print("ok", name)
    print(f"{n} checks passed")
