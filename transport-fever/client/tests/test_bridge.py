"""用真正的 Lua 跑 boot.lua，和客户端走一遍信箱往返；并编译所有桥模块。需要 lupa：
  uv run --with lupa python client/tests/test_bridge.py
"""
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

import lupa.lua52 as lupa  # 两代游戏都是 Lua 5.2

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "client"))
from tfctl import client  # noqa: E402


def test_modules_compile():
    lua = lupa.LuaRuntime()
    ld = lua.eval("function(s, n) local f, e = load(s, n) return e end")
    for p in sorted((ROOT / "bridge").glob("*.lua")):
        err = ld(p.read_text(encoding="utf-8"), "@" + p.name)
        assert err is None, f"{p.name}: {err}"


def boot(tmp: Path):
    (tmp / "bridge").mkdir()
    (tmp / "ipc/tf2").mkdir(parents=True)
    dst = tmp / "bridge/boot.lua"
    shutil.copy(ROOT / "bridge/boot.lua", dst)
    lua = lupa.LuaRuntime()
    lua.execute("app = {} api = {}")
    lua.eval("function(s, n) assert(load(s, n))() end")(dst.read_text(encoding="utf-8"), "@" + dst.as_posix())
    return lua, lua.eval("data()")


def test_roundtrip():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        tmp = Path(d)
        lua, script = boot(tmp)
        c = client.Client.__new__(client.Client)
        c.game, c.timeout, c._synced, c._n = "tf2", 5, 1e18, 0
        c.box = client.Mailbox.__new__(client.Mailbox)
        c.box.game, c.box.dir = "tf2", tmp / "ipc/tf2"
        c.trace_file = tmp / "logs/trace.jsonl"
        stop = threading.Event()

        def loop():
            while not stop.is_set():
                script["update"]()
                time.sleep(0.002)

        th = threading.Thread(target=loop)
        th.start()
        try:
            assert c.raw("ping")["game"] == "tf2"
            c.raw("module.load", {"name": "t", "hash": "1", "source": '''return function(B)
                B.reg("echo", "", function(a) return { s = a.s, empty = B.arr(), list = { 1, 2.5, true }, n = a.n } end, { read = true })
                B.reg("later", "", function() B.sleep(5) local r = B.onMain(function() return select(2, coroutine.running()) end) return { main = r } end, { async = true })
                B.reg("boom", "", function() error("no money", 0) end)
                B.reg("dbg", "", function() return 1 end, { admin = true })
                B.reg("scene", "", function() B.outside(function() SCENE = select(2, coroutine.running()) end) return true end)
            end'''})
            s = '中文 "引号" \\ 换行\n制表\t'
            assert c.raw("echo", {"s": s, "n": -12.25}) == {"s": s, "empty": [], "list": [1, 2.5, True], "n": -12.25}
            assert c.raw("later") == {"main": True}, "onMain 必须回到主线程"
            for cmd, want in (("boom", "no money"), ("nope", "unknown command")):
                try:
                    c.raw(cmd)
                    raise AssertionError("应当被拒绝")
                except client.BridgeError as e:
                    assert want in str(e)
            flag, client.ADMIN_FLAG = client.ADMIN_FLAG, tmp / "no-admin"
            try:
                c.raw("dbg")
                raise AssertionError("没有 admin 不能执行")
            except client.BridgeError as e:
                assert "admin" in str(e)
            finally:
                client.ADMIN_FLAG = flag
            c.raw("scene")
            time.sleep(0.1)
            assert lua.eval("SCENE") is True, "outside 要在主线程、pcall 之外执行"
            # 客户端已放弃的请求不能补跑
            c.box.post("old", {"id": "old", "cmd": "boom", "args": {}, "expires": int(time.time()) - 5}, 2)
            time.sleep(0.1)
            assert c.box.fetch("old") is None
            ev = c.raw("trace.take", {"since": 0})
            assert [e["cmd"] for e in ev if e["kind"] == "cmd"][:2] == ["module.load", "later"] and "source" not in str(ev[0])
        finally:
            stop.set()
            th.join()


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f()
            print("ok", n)
