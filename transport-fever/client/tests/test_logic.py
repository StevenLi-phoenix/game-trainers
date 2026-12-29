"""不需要游戏的单元检查：设置修复、信箱编码、规划。运行：python client/tests/test_logic.py"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tfctl import client, launch, ops, view  # noqa: E402

BROKEN = "function data()\nreturn { \n\tvsync = true,\n\tmodParams = { \n\t\t = { \n\t\t\tadvancedOptions.maximumLoanScale = 2,\n\t\t},\n\t\t*2010012103 = { \n\t\t\tx = 1,\n\t\t},\n\t},\n\twindowSize = { 2560,1600, },\n}\nend"


def test_settings_repair():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "settings.lua"
        p.write_text(BROKEN, encoding="utf-8")
        assert launch.repair_tf2_settings(p)
        s = p.read_text(encoding="utf-8")
        assert '[""] = {' in s and '["advancedOptions.maximumLoanScale"] = 2' in s and '["*2010012103"] = {' in s
        assert "\tvsync = true" in s and "windowSize = { 2560,1600, }" in s, "正常的行不能动"
        assert not launch.repair_tf2_settings(p), "修过的文件不再改"
        assert len(list(Path(d).glob(".settings.lua.bak.*"))) == 1


def test_restore_profile():
    old = "function data()\nreturn {\n\tlastGame = {\n\t\t0,\n\t\t{\n\t\t\tsaveGameName = \"New Game\",\n\t\t},\n\t},\n\tmedals = { },\n}\nend\n"
    new = old.replace("New Game", "tfctl_test").replace("medals = { }", "medals = { X = 1, }")
    r = launch.restore_profile(old, new)
    assert "New Game" in r and "tfctl_test" not in r and "X = 1" in r


def test_restore_profile_tf3():
    def prof(save, extra=""):
        g = f'\t\tlastGame = {{\n\t\t\t0,\n\t\t\t{{ \n\t\t\t\tsaveGameName = "{save}",\n\t\t\t}},\n\t\t}},\n'
        free = f'\t\t\t[ "" ] = {{ \n\t\t\t\tlastMission = {{\n\t\t\t\t\t"{save}",\n\t\t\t\t}},\n\t\t\t\tlastSavegameOfMission = {{ \n\t\t\t\t\t[ "" ] = {{ \n\t\t\t\t\t\tsaveGameName = "{save}",\n\t\t\t\t\t}},\n\t\t\t\t}},\n\t\t\t\tmedals = {{ {extra} }},\n\t\t\t}},\n'
        camp = '\t\t\t[ "camp1" ] = { \n\t\t\t\tlastMission = {\n\t\t\t\t\t"m3",\n\t\t\t\t},\n\t\t\t},\n'
        return f"function data()\nreturn {{ \n\t\tcampaignProgress = {{ \n{free}{camp}\t\t}},\n{g}\t}}\nend"
    r = launch.restore_profile(prof("mine"), prof("tfctl_x", "gold = 1,"))
    assert "tfctl_x" not in r and r.count('"mine"') == 3 and "gold = 1" in r and '"m3"' in r
    fresh = "function data()\nreturn { \n\t\tcampaignEditorsNoteShown = false,\n\t}\nend"
    r = launch.restore_profile(fresh, prof("tfctl_x"))
    assert "tfctl_x" not in r and "lastGame" not in r and '"m3"' in r and r.count("{") == r.count("}")


def test_mailbox_tf3_roundtrip():
    with tempfile.TemporaryDirectory() as d:
        b = client.Mailbox.__new__(client.Mailbox)
        b.game, b.dir = "tf3", Path(d)
        b.post("1", {"id": "1", "args": {"s": '引号" 反斜杠\\ 波浪~ 换行\n'}}, 1)
        raw = (Path(d) / "tfctl_req_1.lua").read_text(encoding="utf-8")
        body = raw.split('json = "', 1)[1].rsplit('"', 1)[0]
        assert '"' not in body and "\\" not in body, "载荷里不能剩下需要 Lua 转义的字符"
        # 桥的应答格式相同，直接拿请求当应答读回来
        (Path(d) / "tfctl_res_1.lua").write_text(raw.replace("}\nend", "\tdone = true,\n}\nend"), encoding="utf-8")
        assert b.fetch("1")["args"]["s"] == '引号" 反斜杠\\ 波浪~ 换行\n'
        assert b.fetch("1") is None


IND = [
    {"id": 1, "type": "forest", "name": "森林", "pos": [0, 0, 0], "production": 100},
    {"id": 2, "type": "saw_mill", "name": "锯木厂", "pos": [1500, 0, 0], "production": 0},
    {"id": 3, "type": "tools_factory", "name": "工具厂", "pos": [3000, 0, 0], "production": 0},
]
TOWNS = [{"id": 9, "name": "城", "pos": [4500, 0, 0], "needs": [{"cargo": "TOOLS", "limit": 80, "supply": 0}]}]
TRUCK = {"model": "t", "price": 40000, "running": 6500, "kmh": 25, "caps": {"LOGS": 6, "PLANKS": 6, "TOOLS": 6}}


# 测试用的三级链条，不是游戏数据；正式数据由 tools/build_gamedata.py 生成
RECIPES = {
    "forest": {"in": {}, "out": {"LOGS": 1}, "capacity": 400},
    "saw_mill": {"in": {"LOGS": 2}, "out": {"PLANKS": 1}, "capacity": 200},
    "tools_factory": {"in": {"PLANKS": 1}, "out": {"TOOLS": 1}, "capacity": 100},
}
INCOME = {"per_item_meter": 2.0, "per_item_base": 0, "speed_efficiency": 0.85, "road_cost_per_meter": 85, "station_cost": 152000, "depot_cost": 17000}
load_gamedata = ops.gamedata
ops.gamedata = lambda game: {"industries": RECIPES, "income": INCOME}


def test_gamedata_missing():
    root = ops.ROOT
    load_gamedata.cache_clear()
    with tempfile.TemporaryDirectory() as d:
        ops.ROOT = Path(d)
        try:
            load_gamedata("tf2")
            raise AssertionError("应当报错")
        except client.BridgeError as e:
            assert "build_gamedata.py" in str(e)
        finally:
            ops.ROOT = root


def test_plan():
    rec = ops.recipes("tf2")
    c = ops.candidates(IND, TOWNS, rec)
    assert {(k["cargo"], k["from"]["id"], k["to"]["id"]) for k in c} == {("LOGS", 1, 2), ("PLANKS", 2, 3), ("TOOLS", 3, 9)}
    r = ops.rank("tf2", c, [TRUCK], 730)
    assert r[0]["cargo"] == "LOGS" and not r[0]["needs_input_first"], "没有原料的加工厂排在后面"
    assert all(e["needs_input_first"] for e in r[1:])
    fed = ops.rank("tf2", c, [TRUCK], 730, {2, 3})
    assert not any(e["needs_input_first"] for e in fed)
    assert ops.rank("tf2", c, [dict(TRUCK, caps={"COAL": 9})], 730) == []
    # 现有公路绕 15 倍：按修连接路计价，投资里要包含路费
    far = ops.rank("tf2", c[:1], [TRUCK], 730, roads={(1, 2): 22000})[0]
    near = ops.rank("tf2", c[:1], [TRUCK], 730, roads={(1, 2): 1600})[0]
    ex = ops.served([{"id": 7, "vehicles": 5, "stops": [{"group": 1}, {"group": 2}]}],
                    [{"group": 1, "pos": [100, 0, 0]}, {"group": 2, "pos": [1400, 0, 0]}], c)
    assert ex == {(1, 2): {"id": 7, "vehicles": 5}}
    more = ops.rank("tf2", c[:1], [TRUCK], 730, roads={(1, 2): 1600}, existing=ex)[0]
    assert more["add_to_line"] == 7 and more["vehicles"] == near["vehicles"] - 5 and more["invest"] == more["vehicles"] * 40000
    assert far["road_to_build"] and not near["road_to_build"] and far["invest"] > near["invest"]


class Fake:
    """只应答 route 会用到的命令，记录顺序。"""
    game = "tf2"

    def __init__(self, balance, fail=None):
        self.balance, self.fail, self.log = balance, fail, []

    def call(self, cmd, timeout=None, **a):
        self.log.append(cmd)
        if cmd == self.fail:
            raise client.BridgeError("no site")
        return {
            "state": {"where": "game", "balance": self.balance, "msPerDay": 2000}, "industries": IND, "towns": TOWNS, "models": [TRUCK],
            "stations": [], "depots": [], "build.station": {"stationGroup": 5, "station": 6, "pos": a.get("pos") or [0, 0, 0], "cost": 1},
            "road.distance": {"reachable": True, "road": 22000, "straight": 1400}, "build.road": {"length": 1200, "cost": 90000},
            "build.depot": {"depot": 8, "cost": 1}, "line.create": {"id": 9}, "vehicle.buy": {"vehicles": [1, 2], "spent": 80000},
        }[cmd]


def test_route():
    f = Fake(5_000_000)
    r = ops.route(f, **{"from": 1, "to": 2})
    assert r["line"] == 9 and "build.road" in f.log, "绕路 15 倍要先修路"
    assert f.log.index("build.station") < f.log.index("build.road") < f.log.index("line.create") < f.log.index("vehicle.buy")
    poor = Fake(100_000)
    try:
        ops.route(poor, **{"from": 1, "to": 2})
        raise AssertionError("钱不够应当拒绝")
    except client.BridgeError as e:
        assert "现金只有" in str(e) and "build.station" not in poor.log, "拒绝要发生在开工之前"
    try:
        ops.route(Fake(5_000_000, fail="build.depot"), **{"from": 1, "to": 2})
        raise AssertionError("应当报错")
    except client.BridgeError as e:
        assert "建车站" in str(e), "要说明已经建了什么"


def test_supply():
    farm = {"production": 44, "in": {}, "out": {"GRAIN": {"max": 44}, "VEGETABLES": {"max": 31}}}
    mill = {"production": 0, "in": {"LOGS": {"delivered": 0, "max": 9}}, "out": {"PLANKS": {"max": 400}}}
    assert ops.supply_of(farm, "VEGETABLES") == 31 and ops.supply_of(mill, "PLANKS") == 0
    mill["in"]["LOGS"]["delivered"] = 5
    assert ops.supply_of(mill, "PLANKS") == 400
    assert ops.supply_of({"production": 100}, "LOGS") == 100


def test_resolve_save():
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        for n in ("tfctl_a", "mine", "both", "tfctl_both"):
            (d / f"{n}.sav").touch()
        assert client.resolve_save(d, "a") == "tfctl_a" and client.resolve_save(d, "tfctl_a.sav") == "tfctl_a"
        assert client.resolve_save(d, "mine") == "mine" and client.resolve_save(d, "both") == "both"
        try:
            client.resolve_save(d, "nope")
            raise AssertionError("应当报错")
        except client.BridgeError as e:
            assert "mine" in str(e)


def test_module_load_is_internal():
    c = client.Client.__new__(client.Client)
    try:
        c.call("module.load", name="x", source="", hash="")
        raise AssertionError("不应放行")
    except client.BridgeError:
        pass


def test_view():
    assert view.money(9_850_062) == "9.85M" and view.money(-31_000) == "-31k" and view.money(None) == "?"
    assert "不在对局中" in view.render("state", {"where": "menu"})
    assert view.render("x", [{"a": 1, "b": None, "c": []}]) == "a=1"


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f()
            print("ok", n)
