"""讲解局的时间、异常和发令边界。全部使用内存中的假客户端，无需游戏。"""
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lobotomy_ctl import realtime, schedule
from lobotomy_ctl.client import Client, GameError
from lobotomy_ctl.clock import show_mode
from lobotomy_ctl.play import __main__ as driver, kether, workday


class Fake:
    def __init__(self, day):
        self.day, self.c, self.ov = day, self, {}
        self.calls, self.attempt = [], 1

    def call(self, cmd, **args):
        self.calls.append((cmd, args))
        if cmd == "view.stop":
            return {"samples": 1}
        if cmd == "batch":
            return [{"ok": True, "result": self.call(x["cmd"], **x["args"])} for x in args["cmds"]]
        return "ok"

    try_call = call

    def log(self, *args, **kwargs):
        pass

    note = say = trace = log

    def phase(self):
        return "manage"


def test_guard():
    c = Client()
    # 即使护栏失效也绝不连游戏。
    c._connect = lambda: (_ for _ in ()).throw(AssertionError("tried to connect"))
    for cmd, args in [("time.step", {}), ("time.pause", {"force": True}), ("time.turbo", {"on": False}),
                      ("time.turbo", {}), ("time.speed", {"level": "3"}), ("time.speed", {"level": 2}),
                      ("time.speed", {}), ("vt.wait", {"s": 1})]:
        for _ in range(3):
            try:
                c.call(cmd, **args)
            except GameError as ex:
                assert "LC_SHOW" in str(ex)
            else:
                assert False, cmd
            cmd, args = "batch", {"cmds": [{"cmd": "phase"}, {"cmd": cmd, "args": args}]}
    c.forbid = kether.TIME_KEYS
    try:
        c.call("time.speed", level=1)
    except GameError as ex:
        assert "LC_SHOW" in str(ex)
    else:
        assert False


def test_all_days():
    for d in range(1, 51):
        ctx = Fake(d)
        assert schedule.turbo(d) is None
        assert kether.no_step({"coreSuppression": "KETHER" if d >= 46 else "NONE"}, d)
        for reason in ("timeout", "stop", "error"):
            wd = workday.Workday(ctx)
            wd.setup = lambda: None

            def play(loop, decide, stop):
                assert loop.set_nopause
                loop.last_state = {"hostiles": [{"kind": "agent", "id": 1}], "gameState": "PLAYING"}
                assert not loop.stepping(loop.last_state)
                loop.execute([("agent.click", {"agent": 1, "n": 6})])
                if reason == "error":
                    raise ValueError("offline error")
                if reason == "stop":
                    wd.stuck_reason = "stuck"
                return reason

            with patch.object(realtime.HybridLoop, "run", play):
                try:
                    assert wd.run()["status"] in ("failed", "stuck")
                except ValueError as e:
                    assert reason == "error" and str(e) == "offline error"
        assert sum(c == "agent.click" for c, _ in ctx.calls) == 3
        assert [c for c, _ in ctx.calls if c.startswith("view.")] == ["view.start", "view.stop"] * 3
        assert ctx.calls[0][1]["path"].endswith(f"run{schedule.run_label()}-day{d}.view.jsonl")
        assert all(c == "time.speed" and p == {"level": 1} and d not in (48, 49)
                   for c, p in ctx.calls if c.startswith("time."))
        driver.leave_workday(ctx)
        assert ctx.calls[-1] == ("game.title", {})
        assert not any(c == "day.restart" for c, _ in ctx.calls)


def test_loop():
    ctx = Fake(46)
    loop = realtime.HybridLoop(ctx, period=0, meltdowns=False, end_on_quota=False)
    frames = iter([{"gameState": "PAUSE", "pauseCaller": "ROULETTE"},
                   {"gameState": "PAUSE", "pauseCaller": "NONE"}, None])

    def read():
        loop.last_state = next(frames)
        return loop.last_state

    loop.snapshot = read
    assert loop.run(lambda s, l: []) == "not-in-workday"
    assert ctx.calls == [("time.nopause", {"on": True}), ("roulette.cancel", {}),
                         ("time.resume", {}), ("time.nopause", {"on": False})]
    failures = iter([None, {"status": "ended"}])

    def recover():
        result = next(failures)
        if result is None:
            raise ValueError("offline error")
        return result

    assert driver.run_workday(ctx, lambda: SimpleNamespace(run=recover)) == {"status": "ended"}


def test_period():
    assert realtime.show_period({"meltdowns": [{"handledBy": 7}]}, .5) == .5
    assert realtime.show_period({"hostiles": [{}]}, .1) == .1
    assert realtime.show_period({"bosses": [{}]}, .5) == .25
    assert realtime.show_period({"agents": [{"attracted": "FIRST"}]}, .5) == .25
    ctx = Fake(46)
    log = []
    ctx.tracer = SimpleNamespace(event=lambda k, **p: log.append((k, p)))
    loop = realtime.HybridLoop(ctx, period=.5, meltdowns=False, end_on_quota=False)
    loop.snapshot = iter([{}, {"hostiles": [{}]}, {"meltdowns": [{}]}, None]).__next__
    # 首轮普通，第二轮敌对，第三轮读写已超期，不要把思考时间再加上固定睡眠。
    times = [0, 0, .1, .15, .2, .2, .5, .6, .65, .7, .7, .75, .9, 1., 1.1, 1.1, 1.1]
    with patch.object(realtime.time, "monotonic", side_effect=times), patch.object(realtime.time, "sleep") as wait:
        assert loop.run(lambda s, l: []) == "not-in-workday"
        assert [round(c.args[0], 2) for c in wait.call_args_list] == [.3, .05]
    assert [p["periodMs"] for k, p in log if k == "cycle"] == [500, 250, 250]
    assert log[1][1]["decisionMs"] == 50 and log[2][1]["sendMs"] == 100


def test_speed_feedback():
    for d, locked, want in [(47, False, True), (48, False, False), (48, True, False), (49, False, False), (50, False, False)]:
        ctx = Fake(d)
        wd = workday.Workday(ctx)
        wd.setup = lambda: None
        loop = realtime.HybridLoop(ctx)
        s = dict(coreSuppression="KETHER", day=d, speed=3, pauseLocked=locked, agents=[], creatures=[],
                 hostiles=[], energy=90, energyNeed=100, meltdownLevel=1, bullets={})
        # 在速度判断之后提前返回，不用造整个部门和装备。
        with patch.object(workday.kether, "lit", return_value=None), patch.object(wd.fix, "falling", return_value=True):
            acts = wd.decide(s, loop)
        assert [a for a in acts if a[0] == "time.speed"] == ([("time.speed", {"level": 1})] if want else [])


def test_same_frame():
    ctx = Fake(46)
    claw = workday.Workday(ctx).claw
    h = {"id": 34, "clawPhase": "GROGGY", "hp": 539.6}
    assert claw.phase(h, 1468.8) == "GROGGY" and not ctx.calls
    assert claw.ph_t == 1468.8 and claw.ph_hp == 539.6
    with patch.object(ctx, "call", side_effect=[34, "DEFAULT"]) as raw:
        assert claw.phase({"id": 34}, 1480) == "DEFAULT" and raw.call_count == 2
    with patch.dict(os.environ, LC_SHOW="0"), patch.object(ctx, "call", return_value="DEFAULT") as raw:
        assert claw.phase(h, 1481) == "DEFAULT" and raw.call_count == 1
    ctx = Fake(48)
    wd = workday.Workday(ctx)
    loop = realtime.HybridLoop(ctx)
    loop.full_state = True
    loop.extra = [("work.matrix", {}), ("camera.get", {}), ("reflect.get", {"path": wd.lit_path, "depth": 1})]
    for lights in (["R", "B"], []):
        s = dict(coreSuppression="KETHER", energy=0, agents=[], creatures=[], hostiles=[], meltdownLevel=1)
        with patch.object(ctx, "call", return_value=[{"ok": True, "result": v} for v in (s, {}, {}, lights)]) as raw, \
                patch.object(wd.fix, "falling", return_value=True):
            wd.decide(loop.snapshot(), loop)
            assert raw.call_count == 1 and s["lit"] == frozenset(lights)
            cmds = raw.call_args.kwargs["cmds"]
            assert cmds[0]["args"] == {"full": True, "show": True}
            assert cmds[-1]["args"]["path"] == kether.LIT_PATH
    with patch.object(ctx, "call", side_effect=AssertionError("unexpected read")):
        assert wd._chesed_lit({}, ["P"]) == {"P"}


def test_opening():
    from lobotomy_ctl.play.opening import Opening
    ctx = Fake(46)
    wd = workday.Workday(ctx)
    cam = {"rooms": {"45": [-12, -8, "door"]}, "passages": {"hall": [0, 0]}}
    agents = [{"id": i, "stats": {"P": 90+i}} for i in range(3)]
    vals = [[{"id": "door@creature", "sefira": "HOD"}], cam,
            {"creatures": [{"id": 45, "metaId": 123}]}, [], {"missions": []}, {}]
    replies = [{"ok": True, "result": v} for v in vals]
    with patch.object(ctx, "call", side_effect=[replies, {"agents": agents}]) as raw:
        read = Opening(ctx, wd.director)
        wd.cell_of = {}
        wd.sef_of = {p["id"]: p["sefira"] for p in read.call("map.passages")}
        with patch("builtins.open", side_effect=FileNotFoundError):
            wd._load_rooms(read)
        assert wd.cell_of == {45: "door@creature"} and wd.director.rooms == {45: [-12, -8]}
        assert [read.call("agent.info", agent=i) for i in range(3)] == agents
        assert raw.call_count == 2 and wd.c is ctx
        assert [x["cmd"] for x in raw.call_args_list[0].kwargs["cmds"]] == [c for c, _ in Opening.QUERIES]
    replies[-1] = {"ok": False, "error": "test"}
    with patch.object(ctx, "call", side_effect=[replies, {"restartsToday": 2}]) as raw:
        assert Opening(ctx, wd.director).call("plan.status") == {"restartsToday": 2}
        assert raw.call_count == 2


def test_cloud():
    wd = workday.Workday(Fake(46))
    fx = [{"ordealType": "FixerWhite", "passage": "left"}]
    s = {"bullets": {"current": 10, "unlocked": ["RESIST_W"]}}
    ags = {i: dict(id=i, sp=65, maxSp=100, passage="right") for i in range(5)}
    ags[4]["passage"] = "left"
    acts = []
    assert not wd.fix.wave(s, ags, fx, acts, 100)
    ags[4]["sp"] -= 4
    for i, t in enumerate((.2, .5, .7, 1.)):
        ags[i]["sp"] -= 4
        assert wd.fix.wave(s, ags, fx, acts, 100+t) == (i == 3)
    assert len(acts) == 5
    assert not wd.fix.wave(s, ags, fx, acts, 101.2)
    assert len(acts) == 5


def test_wake():
    agents = [dict(id=12, state="CANNOT_CONTROLL")]
    for flag in ("0", "1"):
        with patch.dict(os.environ, LC_SHOW=flag):
            wd = workday.Workday(Fake(49))
            for tick, t, clicked in ((1, 0, True), (2, .5, False), (3, 1., True), (4, 1.1, False)):
                acts, taken = [], set()
                wd._wake({"playTime": t}, agents, tick, acts, taken)
                if flag == "1":
                    assert bool(acts) == clicked and taken == {12}
                else:
                    assert bool(acts) == (tick % 2 == 0)
            if flag == "1":
                acts = []
                wd._wake({}, [{"id": 12, "state": "IDLE"}], 5, acts, set())
                wd._wake({"gameState": "PAUSE"}, agents, 6, acts, set())
                assert not acts
                wd._wake({"playTime": 1.2}, agents, 7, acts, set())
                assert acts == [("agent.click", {"agent": 12, "n": 6})]


def test_off():
    for value in ("0", "", "yes", "true"):
        os.environ["LC_SHOW"] = value
        assert not show_mode()
        assert schedule.turbo(1) == schedule.TURBO_TRAIN and schedule.turbo(46) == schedule.TURBO
        assert not kether.no_step({}, 46)
        loop = realtime.HybridLoop(Fake(46))
        assert not loop.set_nopause and loop.stepping({"hostiles": [{}]})


if __name__ == "__main__":
    with patch.dict(os.environ, LC_SHOW="1", LC_TURBO="1"):
        test_guard()
        test_all_days()
        test_loop()
        test_period()
        test_speed_feedback()
        test_same_frame()
        test_opening()
        test_cloud()
        test_wake()
        test_off()
    print("ok: show guard, 50 days, exceptions, opt-in")
