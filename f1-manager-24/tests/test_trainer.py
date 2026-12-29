import shutil
import threading
import urllib.error
import urllib.request
import json

import pytest

from f1m24_trainer import store as store_mod
from f1m24_trainer.editor import FIELDS, QUICK, TOGGLES, Editor, unit_value
from f1m24_trainer.savefile import SaveError, SaveFile, md5, open_db, sha256, table_diff, verify
from f1m24_trainer.server import App, make_server
from f1m24_trainer.store import Store


def ok(ed):
    packed = ed.pack()
    bad = [c for c, good in verify(ed.save, packed, ed.touched()) if not good]
    assert not bad, bad
    return packed


def test_roundtrip_is_byte_identical(sample):
    data = sample.read_bytes()
    s = SaveFile.parse(data)
    assert s.pack(s.dbs[0]) == data
    # 真正重压一遍也要逐字节相同，证明压缩参数和游戏一致
    import zlib
    assert data.endswith(zlib.compress(b"".join(s.dbs), 6))
    assert s.stored_checksums() == [md5(d) for d in s.dbs]


def test_unit_value_matches_game_data(sample):
    db = open_db(SaveFile.parse(sample.read_bytes()).dbs[0])
    for p, st, v, u in db.execute("select PartType,PartStat,Value,UnitValue from Parts_Designs_StatValues "
                                  "join Parts_Designs using(DesignID) where Value<999.99"):
        assert abs(unit_value(p, st, v) - u) < 0.02, (p, st, v, u)


def test_every_quick_action(sample):
    data = sample.read_bytes()
    for q in QUICK:
        ed = Editor(sample.name, data)
        first = ed.quick(q["id"], ed.player)
        if q["id"] not in ("money", "next"):
            assert ed.quick(q["id"], ed.player) == 0, q["id"]  # 再点一次没有变化
        ok(ed)
        while ed.undo():
            pass
        assert not table_diff(open_db(ed.save.dbs[0]), ed.db), q["id"]
        assert ed.pack() == data
        print(sample.name, q["id"], first)


def test_god_car_breaks_cap_only_for_me(sample):
    ed = Editor(sample.name, sample.read_bytes())
    me = ed.player
    q = ("select TeamID,PartType,PartStat,Value,UnitValue from Parts_Designs join Parts_Designs_StatValues using(DesignID) "
         "where DesignID in (select DesignID from Parts_CarLoadout)")
    before = [r for r in ed.rows(q) if r[0] != me]
    ed.quick("god", me)
    ed.quick("car", me), ed.quick("engine", me)  # 之后再点普通拉满不会打回原形
    new = Editor(sample.name, ok(ed))
    assert [r for r in new.rows(q) if r[0] != me] == before
    mine = {(p, s): (v, u) for t, p, s, v, u in new.rows(q) if t == me}
    assert mine[3, 4] == (1000, 200) and mine[4, 7] == (1000, 7) and mine[0, 10] == (1000, 120)
    assert all(v <= 1000 for v, _ in mine.values())


def test_all_together_and_reload(sample):
    ed = Editor(sample.name, sample.read_bytes())
    me = ed.player
    for q in QUICK:
        ed.quick(q["id"], me)
    for t in TOGGLES:
        ed.toggle(t, True)
    new = Editor(sample.name, ok(ed))
    s = new.state()
    assert all(t["on"] for t in s["toggles"]) and not s["ops"]
    assert all(p["mentality"] == 100 and all(x["v"] == 100 for x in p["stats"]) for p in s["staff"])
    assert all(i["cond"] == 1 for i in s["items"])
    assert all(h["level"] == 5 and h["cond"] == 1 for h in s["hq"])
    assert s["finance"]["cap_spent"] == 0 and s["finance"]["confidence"] == 100
    # 别的车队的人和部件不受影响
    other = next(t["id"] for t in s["teams"] if t["f"] == 1 and t["id"] != me)
    a, b = Editor("x", sample.read_bytes()).state(other), new.state(other)
    assert a["items"] == b["items"] and a["car"] == b["car"] and a["hq"] == b["hq"] and a["staff"] == b["staff"]


def test_triggers_act_like_the_game_would(sample):
    ed = Editor(sample.name, sample.read_bytes())
    for t in TOGGLES:
        ed.toggle(t, True)
    db, me = open_db(SaveFile.parse(ok(ed)).dbs[0]), ed.player
    one = lambda s, *p: db.execute(s, p).fetchone()[0]
    for recursive in (0, 1):
        db.execute(f"pragma recursive_triggers={recursive}")
        mine = one("select ItemID from Parts_Items join Parts_Designs using(DesignID) where TeamID=?", me)
        theirs = one("select ItemID from Parts_Items join Parts_Designs using(DesignID) where TeamID<>?", me)
        db.execute("update Parts_Items set Condition=0.4 where ItemID in (?,?)", (mine, theirs))
        assert one("select Condition from Parts_Items where ItemID=?", mine) == 1
        assert one("select Condition from Parts_Items where ItemID=?", theirs) == 0.4
        db.execute("update Finance_TeamBalance set Balance=5")
        assert one("select Balance from Finance_TeamBalance where TeamID=?", me) == 200_000_000
        assert one("select max(Balance) from Finance_TeamBalance where TeamID<>?", me) == 5
        db.execute("insert into Finance_Transactions values(?,50000,-7,9,-1,1)", (me,))
        assert one("select AffectsCostCap from Finance_Transactions where Value=-7 order by rowid desc limit 1") == 0
        db.execute("update Parts_Resources set WindTunnelBlocksRemaining=1")
        assert one("select WindTunnelBlocksRemaining from Parts_Resources where StandingPosition=?", ed.standing) == 9999
        assert one("select count(*) from Parts_Resources where WindTunnelBlocksRemaining=1") == 10
        db.execute("update Staff_State set Mentality=10, MentalityOpinion=4")
        assert one("select min(Mentality) from Staff_State join Staff_Contracts using(StaffID) "
                   "where ContractType=0 and TeamID=?", me) == 100
        db.execute("update Staff_Mentality_AreaOpinions set Opinion=4")
        db.execute("update Buildings_HQ set DegradationValue=0.5")
        assert one("select min(DegradationValue) from Buildings_HQ where TeamID=?", me) == 1
        db.execute("update Staff_PitCrew_PerformanceStats set Val=50 where StatID=38")
        assert one("select Val from Staff_PitCrew_PerformanceStats where StatID=38 and TeamID=?", me) == 0
    assert one("pragma integrity_check") == "ok"


def test_toggle_off_removes_triggers(sample):
    ed = Editor(sample.name, sample.read_bytes())
    ed.toggle("wear", True)
    ed = Editor(sample.name, ok(ed))
    # 触发器开着时手动编辑仍按输入生效
    item = ed.state()["items"][0]["id"]
    ed.set("condition", [item], 0.5)
    assert ed.one("select Condition from Parts_Items where ItemID=?", item) == 0.5
    assert ed.toggles()["wear"]
    ed.toggle("wear", False)
    ed.undo()
    assert ed.toggles()["wear"]
    ed.toggle("wear", False)
    assert not open_db(SaveFile.parse(ok(ed)).dbs[0]).execute(
        "select count(*) from sqlite_master where type='trigger'").fetchone()[0]


def test_every_field(sample):
    ed = Editor(sample.name, sample.read_bytes())
    s, me = ed.state(), ed.player
    p = s["staff"][0]
    keys = {"balance": [me], "cap_limit": [0], "confidence": [s["season"]], "wt": [s["finance"]["standing"]],
            "cfd": [s["finance"]["standing"]], "stat": [p["id"], p["stats"][0]["id"]], "pit": [me, 40],
            "condition": [s["items"][0]["id"]], "expertise": [me, 3, 4], "degradation": [me, 5], "engagement": [me],
            **{k: [p["id"], me] for k in ("salary", "end_season", "race_bonus", "bonus_pos")},
            **{k: [p["id"]] for k in ("xp", "improvability", "aggression", "marketability", "retire_age")}}
    assert set(keys) == set(FIELDS)
    for f, k in keys.items():
        lo, hi = FIELDS[f][4:]
        assert ed.set(f, k, hi) + ed.set(f, k, lo) >= 1, f
        for bad in (hi + 1, lo - 1, "abc", float("nan"), None):
            with pytest.raises(SaveError):
                ed.set(f, k, bad)
    ed.set("mentality", [p["id"]], 30)
    ed.set("part_stat", [s["car"][3]["design"], 4], 555)
    ed.set("building", [me, 5], 1)
    last = s["standings"]["teams"][-1]["id"]
    ed.set("team_points", [last], 1999)
    st = ed.state()["standings"]["teams"]
    assert st[0]["id"] == last and [t["pos"] for t in st] == list(range(1, len(st) + 1))
    ed.set("driver_points", [s["standings"]["drivers"][-1]["id"]], 1999)
    ok(ed)
    with pytest.raises(SaveError):
        ed.set("stat", [99999999, 2], 50)


@pytest.fixture
def game(tmp_path, sample, monkeypatch):
    monkeypatch.setattr(store_mod, "redirected", lambda: False)
    monkeypatch.setattr(store_mod, "game_running", lambda: False)
    d = tmp_path / "SaveGames"
    d.mkdir()
    shutil.copy(sample, d / sample.name)
    return Store(d, tmp_path / "backups"), sample


def test_write_backup_restore(game):
    st, sample = game
    orig = sha256(sample.read_bytes())
    app = App(st)
    app.api_load({"name": sample.name})
    app.api_quick({"id": "money", "team": app.ed.player})
    w = app.api_write({})["wrote"]
    assert sha256(st.path(sample.name).read_bytes()) == w["sha256"] != orig
    assert w["backup"]["sha256"] == orig
    r = app.api_restore({"name": sample.name, "id": w["backup"]["id"]})
    assert r["restored"]["sha256"] == orig == sha256(st.path(sample.name).read_bytes())
    assert len(st.backups(sample.name)) == 2
    assert [p.name for p in st.save_dir.iterdir()] == [sample.name]  # 没留临时文件


def test_refuses_when_game_changed_file_or_running(game, monkeypatch):
    st, sample = game
    app = App(st)
    app.api_load({"name": sample.name})
    app.api_quick({"id": "money", "team": app.ed.player})
    p = st.path(sample.name)
    p.write_bytes(p.read_bytes() + b"x")
    before = p.read_bytes()
    with pytest.raises(SaveError, match="改过"):
        app.api_write({})
    monkeypatch.setattr(store_mod, "game_running", lambda: True)
    with pytest.raises(SaveError, match="GAME_RUNNING"):
        app.api_write({})
    assert p.read_bytes() == before


def test_corrupt_backup_is_not_restored(game):
    st, sample = game
    b = st.backup(sample.name, sample.read_bytes(), "t")
    f = st.backup_dir / b["id"]
    f.write_bytes(f.read_bytes()[:-1])
    with pytest.raises(SaveError):
        st.restore(sample.name, b["id"], False)
    for evil in ("../x.sav", "..\\..\\x.sav"):
        with pytest.raises(SaveError):
            st.restore(sample.name, evil, False)
        with pytest.raises(SaveError):
            st.path(evil)


def test_corrupt_save_is_rejected(sample):
    d = sample.read_bytes()
    for bad in (b"GVAS" + b"\0" * 60 + b"None\0\0\0\0\0", d[:-10], d + b"\0", b"GVAS" + b"\0" * 100, b"hello", d[:-5000] + b"\0" * 5000):
        with pytest.raises(SaveError):
            SaveFile.parse(bad)


def test_http_requires_token(game):
    app = App(game[0])
    srv = make_server(app)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    def post(path, headers):
        return urllib.request.urlopen(urllib.request.Request(base + path, b"{}", headers))
    try:
        for h in ({}, {"X-Token": "no"}, {"X-Token": app.token, "Host": "evil.example"}):
            with pytest.raises(urllib.error.HTTPError) as e:
                post("/api/saves", h)
            assert e.value.code == 403
        assert json.load(post("/api/saves", {"X-Token": app.token}))["saves"][0]["name"] == game[1].name
        assert b"F1M24" in urllib.request.urlopen(base + "/").read()
    finally:
        srv.shutdown()
        srv.server_close()


def test_server_exits_after_page_closed(tmp_path, monkeypatch):
    from f1m24_trainer import server
    monkeypatch.setattr(server.time, "sleep", lambda s, _r=server.time.sleep: _r(0.02))
    app = App(Store(tmp_path, tmp_path / "b"))
    srv = make_server(app)
    t = threading.Thread(target=srv.serve_forever)
    t.start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/events?t={app.token}"
    page = urllib.request.urlopen(url)
    page.readline()
    w = threading.Thread(target=server.watch_idle, args=(app, srv, 0.1), daemon=True)
    w.start()
    w.join(0.5)
    assert w.is_alive()  # 页面开着时不退出
    page.close()
    w.join(5)
    t.join(5)
    assert not w.is_alive() and not t.is_alive()
    srv.server_close()


@pytest.mark.parametrize("ui_works", [True, False])
def test_steam_mode_starts_game_after_window_closed(tmp_path, monkeypatch, ui_works):
    """用假游戏走完整个入口：窗口关掉（或根本没打开）后启动游戏，并等它退出。"""
    import re
    import sys
    from f1m24_trainer import __main__ as m, server
    real_sleep = server.time.sleep
    monkeypatch.setattr(server.time, "sleep", lambda s: real_sleep(min(s, 0.02)))
    monkeypatch.setattr(m, "watch_idle", lambda app, srv, _w=m.watch_idle: _w(app, srv, 0.3))
    pages = []

    def visit(url):
        base, tok = re.match(r"(.*)/#(.*)", url).groups()
        page = urllib.request.urlopen(f"{base}/events?t={tok}")
        pages.append(page)
        threading.Timer(0.5, page.close).start()

    def fake_ui(url):
        if ui_works:
            threading.Thread(target=visit, args=(url,), daemon=True).start()
    monkeypatch.setattr(m, "open_ui", fake_ui)
    monkeypatch.setattr(m, "listen", lambda t: None)
    monkeypatch.setattr(m, "game_running", lambda: False)  # 真游戏可能正开着
    out = tmp_path / "my game" / "ran.txt"
    out.parent.mkdir()
    code = f"import time;time.sleep(.3);open({str(out)!r},'w').write('ok')"
    monkeypatch.setattr(sys, "argv", ["x", "--save-dir", str(tmp_path), "--backup-dir", str(tmp_path / "b"),
                                      "--game", sys.executable, "-c", code, "-fullscreen"])
    m.main()
    assert len(pages) == ui_works
    assert out.read_text() == "ok"  # main 返回时游戏已经跑完


def test_setup_formula(sample):
    from f1m24_trainer.memory import SLIDERS, _is_setup, balance
    ed = Editor(sample.name, sample.read_bytes())
    rows = ed.rows(f"select LoadoutID,TeamID,{','.join('PerfectSetup' + s[0] for s in SLIDERS)} from Save_CarConfig")
    assert len(rows) >= 20
    for lo, team, *x in rows:
        eff = ed.rows("select PerfectSetup from Save_CarConfig_Effects where LoadoutID=? and TeamID=? order by EffectID", lo, team)
        assert _is_setup(x) and all(abs(e - v) < 1e-5 for (e,), v in zip(eff, balance(x)))


def fake_car(index, mine, perfect, current):
    import struct
    from f1m24_trainer.memory import APPLIED, BACK, PAIR, SIZE, balance
    b = bytearray(SIZE)
    b[BACK - 0x1C:BACK] = struct.pack("<5f", *balance(perfect)) + PAIR
    b[BACK:BACK + 0x44] = struct.pack("<15f", *perfect, *current, *balance(current)) + PAIR
    b[BACK + 0x158], b[BACK + 0x159] = not mine, index == 3  # 0x159 不可靠，两台故意不同
    if index == 3:  # 只有这台出过车：车上那份调校是旧的
        fit = (.6, .4, .8, .2, .5)
        b[BACK - APPLIED:BACK - APPLIED + 0x4C] = (struct.pack("<10f", *current, *balance(current)) + PAIR
                                                   + struct.pack("<7f", .5, .5, *fit))
    b[BACK - 0xB9C] = index  # -0xFDC 留 0：真游戏里有时两台都是 0
    return bytes(b)


CHILD = """
import ctypes, sys
buf = ctypes.create_string_buffer(8 << 20)
open(sys.argv[1], "rb", buffering=0).readinto(buf)  # 直接读进缓冲，内存里不留第二份
print("ready", flush=True)
for line in sys.stdin:
    if line.startswith("get"):
        i = int(line.split()[1])
        print(ctypes.string_at(ctypes.addressof(buf) + 4096 + i * 0x2140, %d).hex(), flush=True)
    elif line.startswith("reset"):  # 换赛段：游戏把整块读回原样
        open(sys.argv[1], "rb", buffering=0).readinto(buf); print("reset", flush=True)
    else:
        ctypes.memset(buf, 0, 8 << 20); print("cleared", flush=True)
"""


def test_tuner_on_real_process(tmp_path):
    """对一个真实的子进程做扫描、写入和撤销。"""
    import subprocess
    import sys
    from f1m24_trainer.memory import APPLIED, BACK, SIZE, Tuner, _floats
    perfect = [(.5, .875, .625, .25, 1 / 14), (1, 1, .875, .35, 0), (0, .5, .5, .3, 2 / 14), (.85, 1, .75, .3, 1 / 14)]
    mid = (.5, .5, .5, .5, .5)
    # 用底层解释器：venv 的 python.exe 只是转发壳，PID 对不上
    exe = getattr(sys, "_base_executable", sys.executable)
    cars = [fake_car(i, i >= 2, p, mid) for i, p in enumerate(perfect)]
    image = tmp_path / "image.bin"
    image.write_bytes(bytes(4096) + b"".join(c.ljust(0x2140, b"\0") for c in cars))
    child = subprocess.Popen([exe, "-c", CHILD % SIZE, str(image)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def say(line):
        child.stdin.write(line + "\n")
        child.stdin.flush()
        return child.stdout.readline().strip()

    def raw(i):
        return bytes.fromhex(say(f"get {i}"))
    try:
        assert child.stdout.readline().strip() == "ready"
        t = Tuner(lambda: child.pid)
        r = t.run()
        assert r["changed"] == 0 and [c["slot"] for c in r["cars"]] == [0, 1]
        assert t.run("best")["changed"] == 2
        for i in range(4):
            got = _floats(raw(i), BACK + 0x14)
            assert all(abs(a - b) < 1e-6 for a, b in zip(got, perfect[i] if i >= 2 else mid))
        used = _floats(raw(3), BACK - APPLIED)
        assert all(abs(a - b) < 1e-6 for a, b in zip(used, perfect[3]))
        assert _floats(raw(3), BACK - APPLIED + 0x30, 7) == (1.0,) * 7 and not any(raw(2)[BACK - APPLIED:BACK - APPLIED + 0x4C])
        assert raw(0) == cars[0] and raw(1) == cars[1]  # 电脑车队一个字节都没动
        assert t.run("best")["changed"] == 0
        assert not t.was_reset()
        assert say("reset") == "reset" and t.was_reset()
        assert t.run("best")["changed"] == 2 and not t.was_reset()
        assert t.run("undo")["changed"] == 2 and not t.was_reset()  # 撤销后不再自动补
        assert raw(2) == cars[2] and raw(3) == cars[3]
        assert say("clear") == "cleared"
        with pytest.raises(SaveError, match="没找到"):
            t.run("best")
        with pytest.raises(SaveError, match="没在运行"):
            Tuner(lambda: None).run()
    finally:
        child.kill()
        child.wait()
