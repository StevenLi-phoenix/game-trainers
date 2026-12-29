"""trace（client/lobotomy_ctl/trace.py）的单元检查（不需要游戏）：python client/tests/test_trace.py"""
import contextlib
import copy
import io
import json
import os
import shutil
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from lobotomy_ctl import trace  # noqa: E402
from lobotomy_ctl.realtime import RealtimeLoop  # noqa: E402

TMP = os.path.join(trace.REPO, "logs", "test-trace")   # logs/ 已 gitignore


def fresh_dir() -> str:
    shutil.rmtree(TMP, ignore_errors=True)
    os.makedirs(TMP)
    return TMP


def ag(i, **kw):
    d = dict(id=i, name=f"员工{i}", level=3, sefira="MALKUT", hp=100.0, maxHp=100, sp=80.0, maxSp=80, state="IDLE",
             dead=False, panic=False, passage="group@1", x=0.0)
    d.update(kw)
    return d


def cr(i, **kw):
    d = dict(id=i, metaId=100000 + i, name=f"异想体{i}", code=f"O-0{i}", risk="WAW", sefira="MALKUT", state="WAIT",
             qliphoth=3, qliphothMax=3, overloaded=False, meltdownLeft=None, escaped=False, feeling="NONE")
    d.update(kw)
    return d


def ms(t, agents, creatures, hostiles=(), **kw):
    d = dict(gameState="PLAYING", playTime=t, energy=10.0 * t, energyNeed=500, meltdownLevel=1, meltdownGauge=0, meltdownMax=10,
             emergency="NORMAL", bullets={"current": 5, "max": 5}, agents=agents, creatures=creatures, hostiles=list(hostiles))
    d.update(kw)
    return d


def test_norm_diff_roundtrip():
    a = ms(1.0, [ag(1), ag(2)], [cr(1)], [{"id": 8, "kind": "ordeal", "hp": 30}, {"id": 8, "kind": "agent", "hp": 50}])
    b = copy.deepcopy(a)
    b["agents"][1]["hp"] = 70.0
    b["agents"].append(ag(3))
    b["hostiles"] = [{"id": 8, "kind": "agent", "hp": 40}]           # 不同 kind 同 id：按 kind:id 对齐
    del b["bullets"]["max"]
    b["warnings"] = ["x"]
    na, nb = trace.norm(a), trace.norm(b)
    assert set(na["hostiles"]["@I"]) == {"ordeal:8", "agent:8"}
    ops = trace.diff(na, nb)
    got = trace.apply(copy.deepcopy(na), json.loads(json.dumps(ops)))
    assert trace.denorm(got) == b, ops
    assert any(op[0] == ["agents", "@I", "2", "hp"] and op[1] == 70.0 for op in ops)   # 只记变的那一项
    # 没有 id / id 重复的列表整体替换
    assert trace.denorm(trace.norm([{"a": 1}, {"a": 2}])) == [{"a": 1}, {"a": 2}]
    dup = [{"id": 1, "v": 1}, {"id": 1, "v": 2}]
    assert trace.norm(dup) == dup


def batch(state, actions=(), drain=None):
    """模拟 RealtimeLoop.snapshot 的 batch 调用和结果。"""
    cmds = [{"cmd": "manage.state", "args": {}}, {"cmd": "work.matrix", "args": {}}]
    res = [{"ok": True, "result": state}, {"ok": True, "result": {"1": {"1": {"R": 0.5}}}}]
    if drain is not None:
        cmds.append({"cmd": "events.drain", "args": {"since": 0}})
        res.append(drain)
    return {"cmds": cmds}, res


def test_tracer_writes_and_replays():
    d = fresh_dir()
    tr = trace.Tracer(log_dir=d, run=0)
    tr.set_context(5, 1)
    seen = []
    for i in range(12):
        t = 0.2 * i
        s = ms(t, [ag(1, x=float(i)), ag(2, hp=100.0 - i)], [cr(1, qliphoth=3 if i < 6 else 2)])
        args, res = batch(s)
        tr.on_call("batch", args, True, res, 3.0)
        seen.append(copy.deepcopy(s))
    tr.on_call("agent.work", {"agent": 1, "creature": 1, "work": "R"}, True, {"ok": 1}, 1.5)
    tr.on_call("agent.move", {"agent": 2, "passage": "nope"}, False, "passage not found", 1.0)
    tr.text("MELT a1 -> c1 R")
    tr.event("work", agent=1, creature=1, work="R", p=0.5)
    tr.close()
    evs = trace.read(tr.path())
    snaps = [e for e in evs if e["k"] == "snap" and e["c"] == "manage.state"]
    assert "full" in snaps[0] and all("d" in e for e in snaps[1:])
    # 只有 x/hp/playTime 变、间隔 < MIN_DT 的不写；计数器变了的那份一定写
    assert len(snaps) < 12, len(snaps)
    rebuilt = [(e["t"], trace.denorm(copy.deepcopy(s))) for e, s in trace.states(evs)]
    for t, s in rebuilt:   # 每份写下来的快照都和当时的原样一致
        assert s == next(x for x in seen if x["playTime"] == t)
    assert any(s["creatures"][0]["qliphoth"] == 2 for _, s in rebuilt) and rebuilt[-1][1]["playTime"] >= 2.0 - 0.21
    # work.matrix 内容不变：只写第一份
    assert sum(1 for e in evs if e["k"] == "snap" and e["c"] == "work.matrix") == 1
    calls = [e for e in evs if e["k"] == "call"]
    assert calls[0]["r"] == {"ok": 1} and calls[0]["p"]["agent"] == 1 and calls[1]["e"] == "passage not found"
    assert all(e["a"] == 1 for e in evs) and evs[0]["k"] == "attempt"
    assert any(e["k"] == "text" and e["m"].startswith("MELT") for e in evs)
    # 换尝试：重新写 full；KEYFRAME 份后也写 full
    tr.set_context(5, 2)
    tr.on_call("batch", *batch(ms(0.0, [ag(1)], [cr(1)]))[:1], True, batch(ms(0.0, [ag(1)], [cr(1)]))[1], 1.0)
    tr.close()
    evs = trace.read(tr.path())
    a2 = [e for e in evs if e.get("a") == 2 and e["k"] == "snap"]
    assert a2 and all("full" in e for e in a2)
    assert trace.attempts(evs) == [1, 2] and all(e["a"] == 2 for e in trace.select(evs, None))
    # 没有 day 时不写（status、单元检查）
    tr2 = trace.Tracer(log_dir=d, run=0)
    tr2.text("x")
    assert tr2.written == 0


def test_tracer_keyframe():
    d = fresh_dir()
    tr = trace.Tracer(log_dir=d, run=0)
    tr.set_context(1, 1)
    old = trace.KEYFRAME
    trace.KEYFRAME = 3
    try:
        for i in range(8):
            tr.on_call("camera.get", {}, True, {"x": i}, 1.0)
    finally:
        trace.KEYFRAME = old
    tr.close()
    evs = [e for e in trace.read(tr.path()) if e["k"] == "snap"]
    assert ["full" in e for e in evs] == [True, False, False, False, True, False, False, False]
    assert [s["x"] for _, s in trace.states(evs, "camera.get")] == list(range(8))


def test_plugin_events_and_degrade():
    d = fresh_dir()
    tr = trace.Tracer(log_dir=d, run=0)
    tr.set_context(2, 1)
    assert tr.drain_cmd() == {"cmd": "events.drain", "args": {"since": -1}}    # 第一次只取当前位置
    drain = {"ok": True, "result": {"seq": 7, "head": 7, "dropped": False, "events": [
        {"seq": 6, "t": 3.25, "type": "qliphoth", "creature": 1, "name": "大鸟", "from": 3, "to": 2, "why": "UseSkill.FinishWork"},
        {"seq": 7, "t": 3.5, "type": "dmg", "agent": 1, "name": "员工1", "src": "BugDawnOrdeal", "srcKind": "ordeal", "dtype": "R", "hp": 4.0, "sp": 0}]}}
    args, res = batch(ms(3.0, [ag(1)], [cr(1)]), drain=drain)
    tr.on_call("batch", args, True, res, 2.0)
    assert tr.drain_cmd()["args"]["since"] == 7
    tr.flush()
    evs = trace.read(tr.path())
    pev = [e for e in evs if e["k"] == "pev"]
    assert [e["ev"] for e in pev] == ["qliphoth", "dmg"] and pev[0]["t"] == 3.25 and pev[0]["to"] == 2 and pev[0]["s"] == 6
    assert not any(e["k"] == "call" for e in evs)      # drain 和快照都不当成普通 call
    # 旧插件：unknown command -> 关掉，不再拼进 batch
    args, res = batch(ms(4.0, [ag(1)], [cr(1)]), drain={"ok": False, "error": "unknown command: events.drain (try 'help')"})
    tr.on_call("batch", args, True, res, 2.0)
    assert tr.drain_cmd() is None and tr.events_ok is False


class FakeClient:
    """RealtimeLoop.snapshot 用：batch 原样回放，events.drain 按 support 决定。"""
    def __init__(self, tracer, support):
        self.tracer, self.support, self.sent = tracer, support, []

    def call(self, cmd, **kw):
        assert cmd == "batch"
        self.sent.append([c["cmd"] for c in kw["cmds"]])
        res = []
        for c in kw["cmds"]:
            if c["cmd"] == "manage.state":
                res.append({"ok": True, "result": ms(1.0, [ag(1)], [cr(1)])})
            elif c["cmd"] == "events.drain":
                res.append({"ok": True, "result": {"seq": 1, "events": []}} if self.support
                           else {"ok": False, "error": "unknown command: events.drain (try 'help')"})
            else:
                res.append({"ok": True, "result": {"cam": 1}})
        self.tracer.on_call("batch", kw, True, res, 1.0)
        return res


def test_realtime_snapshot_drain():
    d = fresh_dir()
    for support in (True, False):
        tr = trace.Tracer(log_dir=d, run=0)
        tr.set_context(3, 1)
        c = FakeClient(tr, support)
        loop = RealtimeLoop(c, extra=[("camera.get", {})])
        s = loop.snapshot()
        assert s["playTime"] == 1.0 and loop.extra_results == [{"cam": 1}]    # drain 的结果不混进 extra_results
        loop.snapshot()
        assert c.sent[0][-1] == "events.drain"
        assert (c.sent[1][-1] == "events.drain") == support                # 旧插件：第二轮起不再拼
        tr.close()
    # 没有 tracer 的客户端（单元检查里的假客户端）照旧
    class Plain:
        def call(self, cmd, **kw):
            return [{"ok": True, "result": ms(0.0, [], [])}]
    assert RealtimeLoop(Plain()).snapshot()["playTime"] == 0.0


def synthetic(d) -> str:
    """一名员工走动、挨打、死亡；一只异想体掉计数器、熔毁、出逃。"""
    tr = trace.Tracer(log_dir=d, run=0)
    tr.set_context(9, 1)
    seq = 0
    for i in range(0, 41):
        t = float(i)
        hp = 100.0 if i < 20 else max(0.0, 100.0 - 6 * (i - 20))
        a1 = ag(1, hp=hp, x=float(i), passage="group@1" if i < 10 else "group@2", state="IDLE" if i < 15 else "SUPPRESS_CREATURE",
                dead=hp <= 0, target=1 if 15 <= i and hp > 0 else None)
        c1 = cr(1, qliphoth=3 if i < 5 else (2 if i < 12 else 0), overloaded=8 <= i < 12, meltdownLeft=60 - (i - 8) if 8 <= i < 12 else None,
                escaped=i >= 12, state="ESCAPE" if i >= 12 else "WAIT", hp=300.0 if i >= 12 else None)
        hostiles = [{"id": 1, "kind": "creature", "name": "异想体1", "hp": 300.0, "maxHp": 300, "passage": "group@2"}] if i >= 12 else []
        evs = []
        if i == 5:
            evs.append({"type": "qliphoth", "creature": 1, "name": "异想体1", "from": 3, "to": 2, "why": "UseSkill.FinishWork<UseSkill.OnFixedUpdate", "agent": 2})
        if i == 12:
            evs.append({"type": "melt_end", "creature": 1, "name": "异想体1", "how": "explode", "qliphoth": 2})
            evs.append({"type": "escape", "creature": 1, "name": "异想体1", "qliphoth": 0, "hp": 300, "maxHp": 300})
        if 20 < i <= 37:
            evs.append({"type": "dmg" if hp > 0 else "death", "agent": 1, "name": "员工1", "src": "异想体1", "srcKind": "creature",
                        "dtype": "R", "hp": 6.0, "sp": 0.0})
        for e in evs:
            seq += 1
            e.update(seq=seq, t=t - 0.1)
        drain = {"ok": True, "result": {"seq": seq, "events": evs}}
        args, res = batch(ms(t, [a1, ag(2)], [c1], hostiles), drain=drain)
        tr.on_call("batch", args, True, res, 2.0)
        if i == 15:
            tr.on_call("batch", {"cmds": [{"cmd": "agent.suppress", "args": {"agents": [1], "target": 1}}]}, True, [{"ok": True, "result": {}}], 1.0)
            tr.text("FIGHT [1] -> creature 异想体1#1 hp=300")
    tr.event("workday_end", status="failed", reason="test", deaths=["员工1"])
    tr.close()
    return tr.path()


def run_cli(*argv) -> str:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        trace.main(list(argv))
    return buf.getvalue()


def test_queries():
    path = synthetic(fresh_dir())
    evs = trace.read(path)
    ds = trace.deaths(evs)
    assert len(ds) == 1 and ds[0]["agent"] == 1 and 36 <= ds[0]["t"] <= 37 and "异想体1(creature)" in ds[0]["cause"]
    out = run_cli(path, "deaths")
    assert "=== 员工1 a1" in out and "dmg R hp-" in out and "agent.suppress" in out and "dead False>True" in out, out
    out = run_cli(path, "agent", "员工1", "--from", "8", "--to", "16")
    assert "@group@2" in out and "state IDLE>SUPPRESS_CREATURE" in out and "FIGHT [1]" in out and "t=   20.0" not in out, out
    out = run_cli(path, "creature", "异想体1")
    assert "qliphoth 3>2" in out and "UseSkill.FinishWork" in out and "MELTDOWN start" in out and "[escape]" in out \
        and "how=explode" in out, out
    out = run_cli(path, "at", "13")
    assert out.startswith("t=   13.0") and "ESCAPED hp 300/" in out and "hostiles:" in out and "[escape]" in out, out
    s = json.loads(run_cli(path, "at", "25.5", "--json"))
    assert s["playTime"] == 25.0 and s["agents"][0]["hp"] == 70.0
    out = run_cli(path, "events", "--kind", "pev.qliphoth,workday_end")
    assert out.count("\n") == 2 and "[qliphoth]" in out and "<workday_end>" in out, out
    out = run_cli(path, "events", "--kind", "call")
    assert "agent.suppress" in out
    out = run_cli(path, "summary")
    assert "attempt 1:" in out and "deaths: t=" in out and "end: failed test" in out, out
    run_cli(path, "gzip")
    assert not os.path.exists(path) and os.path.exists(path + ".gz")
    assert trace.deaths(trace.read(path + ".gz")) == ds


def test_ctx_log_goes_to_trace():
    from lobotomy_ctl.play import common
    d = fresh_dir()
    old = common.LOG_DIR
    common.LOG_DIR = d
    try:
        ctx = common.Ctx()
        ctx.tracer = trace.Tracer(log_dir=d, run=0)
        ctx.c.tracer = ctx.tracer
        ctx.day = 4
        ctx.attempt = 2
        ctx.log("MELT a1 -> c2 R")
        ctx.trace("restart", reason="x")
        ctx.tracer.close()
        evs = trace.read(ctx.tracer.path())
        assert [e["k"] for e in evs] == ["attempt", "text", "restart"] and all(e["a"] == 2 for e in evs)
    finally:
        common.LOG_DIR = old


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
            n += 1
    shutil.rmtree(TMP, ignore_errors=True)
    print(f"{n} checks passed")
