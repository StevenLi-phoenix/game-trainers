"""离线镜头试验。独立按精灵矩形复算插值中的可见性，不依赖 Unity。"""
from pathlib import Path
from types import SimpleNamespace
import random
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lobotomy_ctl.play import director as d
from lobotomy_ctl.play.workday import Workday
from lobotomy_ctl.realtime import HybridLoop
from test_show import Fake


def camera(**kw):
    return dict(dict(x=-30, y=0, ortho=8, aspect=16/9, frame=12, bounds=[-75, -45, 75, 45, 35], moving=False,
                     rooms={"1": [-36, 4], "2": [42, 1], "3": [-12, 9], "4": [12, 9], "5": [0, 0]},
                     passages={"hall": [-36, 2], "far": [43, 0]}, zones=[]), **kw)


def zone(**kw):
    return dict(dict(id=5, x=0., y=0., rx=2., ry=1., keep=False, busy=False), **kw)


def visible(z, x, y, h, aspect):
    return (x + h * aspect > z["x"] - z["rx"] and x - h * aspect < z["x"] + z["rx"] and
            y + h > z["y"] - z["ry"] and y - h < z["y"] + z["ry"])


def sweep(cam, pos):
    x, y, h = pos
    for j in range(41):
        a = j/40
        xx, yy, hh = (k * a + cam[c] * (1-a) for k, c in zip((x, y, h), ("x", "y", "ortho")))
        for z in cam["zones"]:
            if not z["keep"] or z["busy"]:
                assert visible(z, xx, yy, hh, cam["aspect"]) == z["keep"], (j, cam, pos)


def test_geometry():
    rng = random.Random(4649)
    checked = 0
    for _ in range(1500):
        z = zone(rx=rng.uniform(.1, 6), ry=rng.uniform(.1, 3))
        cam = camera(x=rng.uniform(-75, 75), y=rng.uniform(-45, 45), ortho=rng.uniform(5, 18),
                     aspect=rng.uniform(1, 2.5), zones=[z])
        if visible(z, cam["x"], cam["y"], cam["ortho"], cam["aspect"]):
            continue
        aim = d.Aim(4, "agent", 1, rng.uniform(-80, 80), rng.uniform(-50, 50), rng.uniform(5, 27), "战斗")
        pos = d.frame(cam, aim)
        if pos:
            assert -75 <= pos[0] <= 75 and -45 <= pos[1] <= 45 and 5 <= pos[2] <= 35
            assert abs(pos[0]-aim.x) < pos[2] * cam["aspect"] and abs(pos[1]-aim.y) < pos[2]
            sweep(cam, pos)
            checked += 1
    assert checked > 450
    print("safe interpolated shots", checked)


class Scene:
    def __init__(self, day=46):
        self.day, self.rows = day, []
        self.director = d.Director(self)
        self.loop = SimpleNamespace(extra=[("work.matrix", {}), ("camera.get", {"show": True, "layout": True})])
        self.s = dict(creatures=[], agents=[dict(id=21, passage="hall", x=-35, sefira="HOD"),
                                          dict(id=45, passage="far", x=41, sefira="BINAH")],
                      hostiles=[], energy=100, energyNeed=200, coreSuppression="KETHER")

    def note(self, msg):
        pass

    def trace(self, kind, **kw):
        assert kind == "camera"
        assert kw["target"]["kind"] in ("agent", "room")
        self.rows.append(kw)

    def play(self, cam, t, acts=()):
        with patch.object(d.time, "monotonic", return_value=t):
            self.director.prepare(self.s, cam, self.loop)
            return self.director.direct(self.s, list(acts))


def test_priority_hold():
    sc = Scene()
    work = ("agent.work", {"agent": 21, "creature": 2})
    cam = camera()
    out = sc.play(cam, 0, [work])
    assert out[0] == work and out[1][0] == "camera.move"
    assert sc.rows[-1]["target"] == {"kind": "room", "id": 2}
    assert out[1][1]["shotTarget"] == "room/2"
    assert sc.loop.extra[1] == ("camera.get", {"show": True})
    cam.update(out[1][1])
    sc.s["hostiles"] = [dict(kind="ordeal", id=8, ordealType="FixerRed", passage="hall", x=-33)]
    sc.s["meltdowns"] = [{"creature": 2, "secondsLeft": 22}]
    assert sc.play(cam, 4.0) == []
    cam.update(sc.play(cam, 4.6)[-1][1])
    assert "FixerRed" in sc.rows[-1]["reason"]
    assert sc.rows[-1]["enemy"] == {"kind": "ordeal", "id": 8}
    assert sc.play(cam, 10) == []
    sc.s["agents"][1]["panic"] = True
    cam.update(sc.play(cam, 11)[-1][1])
    assert sc.rows[-1]["target"] == {"kind": "agent", "id": 45}
    sc.s.update(hostiles=[], meltdowns=[{"creature": 1, "secondsLeft": 5}])
    sc.s["agents"][1]["panic"] = False
    cam.update(sc.play(cam, 16)[-1][1])
    assert "熔毁" in sc.rows[-1]["reason"]
    sc.s.update(meltdowns=[])
    cam.update(sc.play(cam, 23)[-1][1])
    assert "全景" in sc.rows[-1]["reason"] and not sc.play(cam, 30)
    assert sc.play(cam, 36)


def test_crossing():
    sc = Scene()
    sc.s["creatures"] = [{"id": 5, "metaId": 100049}]
    sc.s["hostiles"] = [dict(kind="ordeal", id=8, ordealType="FixerBlack", passage="far", x=42)]
    cam = camera(zones=[zone(busy=True)])
    assert not d.frame(cam, d.Aim(4, "agent", 45, 42, 0, 9, "战斗"))  # 两端都安全，直线却会经过
    for t in (0, 5, 10):
        out = sc.play(cam, t)
        assert out and out[-1][0] == "camera.move", (cam, out)
        p = out[-1][1]
        sweep(cam, (p["x"], p["y"], p["ortho"]))
        cam.update(p)
    assert cam["x"] > 25 and sc.rows[-1]["reason"] == "战斗 FixerBlack"


def test_work():
    sc = Scene()
    sc.s["creatures"] = [{"id": 5, "metaId": 100049}, {"id": 1, "metaId": 100044}]
    cam = camera(x=0, ortho=33, zones=[zone(), zone(id=1, x=-36, y=4, keep=True)])
    work = ("agent.work", {"agent": 21, "creature": 5})
    move = ("camera.move", {"x": 300, "y": 300, "ortho": 5})
    out = sc.play(cam, 0, [work, move])
    assert len(out) == 1 and out[0][0] == "camera.move" and out[0][1].get("show")
    cam.update(out[0][1])
    assert any(d.sides(cam, cam["zones"][0]))
    assert not sc.play(dict(cam, moving=True), .1, [work])
    assert sc.play(cam, .5, [work])[0] == ("agent.work", dict(work[1], show=True))
    assert not sc.play({}, 10, [work, move])
    sc.s["agents"][0].update(state="MANAGE", target=1)
    cam["zones"][1]["busy"] = True
    cam.update(x=-36, y=4, ortho=7)
    assert not sc.play(cam, 15, [("camera.move", {"x": 20})])
    sc.s["agents"][0].update(state="IDLE", target=None)
    cam["zones"][1]["busy"] = False
    cam.update(x=-36, y=-20)
    sc.s["meltdowns"] = [{"creature": 1}]
    out = sc.play(cam, 20, [("agent.work", {"creature": 1})])
    assert len(out) == 1 and out[0][0] == "camera.move"
    assert sc.rows[-1]["reason"] == "锁定穿刺乐园"


def test_ending():
    sc = Scene(50)
    sc.s["energy"] = 170
    assert not sc.play(camera(), 0, [("camera.move", {"x": 100})])
    sc.s.update(coreSuppression="NONE", energy=0)
    assert not sc.play(camera(), 8)


def test_integrated():
    with patch.dict("os.environ", LC_SHOW="1"):
        ctx = Fake(48)
        wd = Workday(ctx)
        loop = HybridLoop(ctx, extra=[("work.matrix", {}), ("camera.get", {})])
        loop.extra_results = [{}, camera()]
        s = dict(coreSuppression="KETHER", hostiles=[], creatures=[], agents=[], energy=0, energyNeed=100)
        with patch.object(wd.fix, "falling", return_value=True), patch("lobotomy_ctl.play.kether.lit", return_value=None):
            acts = wd.decide(s, loop)
        assert acts[-1][0] == "camera.move"
        loop.execute(acts)
        assert [c for c, _ in ctx.calls] == ["batch", "camera.move"]


if __name__ == "__main__":
    test_geometry()
    test_priority_hold()
    test_crossing()
    test_work()
    test_ending()
    test_integrated()
    print("ok: director")
