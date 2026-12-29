"""play/bugdusk.py（704 日清琥珀黄昏）单元级检查（不需要游戏）：python client/tests/test_bugdusk.py"""
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from lobotomy_ctl.play import bugdusk as bd  # noqa: E402
from test_midnight import F  # noqa: E402

HALL = "group@57"                   # 格布拉的横向走廊 x 77.3–97.8，主房间 group@55


def D(i, x, passage=HALL, hp=550):
    return dict(id=i, kind="ordeal", ordealType="BugDusk", hp=hp, maxHp=550, passage=passage, x=x,
                defense={"R": 1.2, "W": 0.8, "B": 0.5, "P": 2})


def test_track():
    lo, hi = bd.ends(HALL)
    t = bd.Track()
    h = D(1, lo)
    t.update([h])
    assert t.p[1][2] == 1 and abs(t.left(h) - (hi - lo) / bd.SPEED) < 0.1      # 从左头出来，朝右走
    assert t.front(h, lo + 2) and not t.front(h, lo + 10)
    h["x"] = lo + 5
    t.update([h])
    assert t.p[1][2] == 1 and not t.front(h, lo + 2)                            # 背后安全
    h["x"], h["passage"] = bd.ends("group@58")[1], "group@58"
    t.update([h])
    assert t.p[1][2] == -1


def test_melee_only_from_behind():
    lo, hi = bd.ends(HALL)
    t = bd.Track()
    h = D(1, lo)
    t.update([h])
    h["x"] = lo + 8
    t.update([h])
    back = [F(i, passage=HALL, x=lo + 1) for i in range(5)]
    front = [F(10 + i, passage=HALL, x=hi) for i in range(5)]
    got = bd.plan([h], back + front, t, {})
    assert set(got) and set(got) <= {a["id"] for a in back}
    other = [D(i, bd.ends("group@58")[0], "group@58") for i in (3, 4)]
    t.update(other)
    assert not bd.plan([h] + other, front, t, {})
    for a in front:                                                            # 只剩一两条：扛得住两下的正面也上
        a["combat"]["defenseLevel"] = 4
    assert bd.plan([h], front, t, {})
    far = [F(20 + i, "蕾蒂希娅", passage=HALL, x=hi) for i in range(5)]           # 远程可以从正面
    assert bd.plan([h], far, t, {})
    o = D(2, lo)                                                              # 背后又来一条朝这边走的：不站进去
    t.update([h, o])
    assert bd.crossfire(h, [h, o], t) and 1 not in bd.plan([h, o], back, t, {}).values()


def test_can_fight():
    a = F(1, hp=120)
    a["combat"]["defenseLevel"] = 4          # WAW 护甲：一下最多 56
    assert bd.can_fight(a) and not bd.can_fight(dict(a, hp=bd.max_hit(a) - 1), True) and not bd.can_fight(dict(a, sp=10))
    assert not bd.can_fight(dict(a, hp=65)) and bd.can_fight(dict(a, hp=65), True)


def test_hunt():
    said, lo = [], bd.ends(HALL)[0]
    wd = types.SimpleNamespace(main_room={"GEBURAH": "group@55"}, sef_of={}, t_wall={}, go_t={}, _ticks=1,
                               ctx=types.SimpleNamespace(say=said.append, log=said.append),
                               _go=lambda acts, taken, a, dest, why: acts.append(("agent.move", {"agent": a["id"], "passage": dest})))
    h = bd.Hunt(wd)
    bug, hurt = D(1, lo), F(9, hp=30, passage=HALL, x=lo + 2, state="SUPPRESS_CREATURE", target=1)
    ags = [F(i, passage=HALL, x=lo) for i in range(5)] + [hurt]
    s = {"playTime": 10, "agents": ags, "hostiles": [bug]}
    acts = []
    assert h.verdict(s) is None
    h.tr.update([bug])
    bug["x"] = lo + 4
    hurt["x"] = lo + 5
    h.step(s, ags, [bug], acts, set())
    assert ("agent.move", {"agent": 9, "passage": "group@55"}) in acts
    assert any(c == "agent.suppress" and p["kind"] == "ordeal" and p["target"] == 1 for c, p in acts)
    assert h.verdict(s) is None
    dead = [dict(a, dead=True) for a in (ags * 2)[:bd.MAX_DEATHS + 1]]
    h.n0 = len(dead)
    assert h.verdict(dict(s, agents=dead))
    h.n0 = len(ags)
    assert h.verdict(dict(s, playTime=bd.MAX_S + 20))
    assert h.verdict(dict(s, hostiles=[])) is None and h.done


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
            print("ok", name)
    print(f"{n} checks passed")
