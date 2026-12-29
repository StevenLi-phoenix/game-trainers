"""只监听 127.0.0.1 的本地界面服务。随机端口 + 随机令牌；页面关掉后自动退出。"""
from __future__ import annotations

import json
import logging
import secrets
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .editor import Editor
from .memory import Tuner
from .savefile import SaveError, verify
from .store import Store, game_pid, game_running, redirected

log = logging.getLogger("trainer")
WEB = Path(__file__).parent / "web"
TYPES = {".html": "text/html", ".css": "text/css", ".js": "text/javascript"}


class App:
    def __init__(self, store: Store, game: list[str] | None = None):
        self.store = store
        self.game = game  # Steam 传来的游戏启动命令
        self.proc: subprocess.Popen | None = None
        self.tuner = Tuner(game_pid)
        self.seen = False  # 界面是否连上过
        self.token = secrets.token_urlsafe(24)
        self.lock = threading.RLock()
        self.ed: Editor | None = None
        self.clients = 0
        self.last_seen = time.monotonic()

    def need(self) -> Editor:
        if not self.ed:
            raise SaveError("先在左边选一个存档")
        return self.ed

    def _open(self, name):
        ed = Editor(name, self.store.path(name).read_bytes())
        if self.ed:
            self.ed.close()
        self.ed = ed

    def _state(self, a, **extra):
        ed = self.need()
        return {**ed.state(a.get("team")), **extra}

    # 每个 api_* 对应一个 POST /api/*
    def api_saves(self, a):
        return dict(saves=self.store.saves(), dir=str(self.store.save_dir), running=game_running(),
                    redirected=redirected(), open=self.ed.name if self.ed else None,
                    can_launch=bool(self.game) and self.proc is None)

    def api_load(self, a):
        self._open(a["name"])
        return self._state({})

    def api_state(self, a):
        return self._state(a)

    def api_quick(self, a):
        n = self.need().quick(a["id"], int(a["team"]))
        return self._state(a, changed=n)

    def api_set(self, a):
        n = self.need().set(a["field"], a["key"], a["value"])
        return self._state(a, changed=n)

    def api_toggle(self, a):
        n = self.need().toggle(a["id"], bool(a["on"]))
        return self._state(a, changed=n)

    def api_undo(self, a):
        return self._state(a, undone=self.need().undo())

    def api_discard(self, a):
        ed = self.need()
        while ed.undo():
            pass
        return self._state(a)

    def api_write(self, a):
        ed = self.need()
        if not ed.ops:
            raise SaveError("还没有改动")
        packed = ed.pack()
        checks = verify(ed.save, packed, ed.touched())
        if bad := [c for c, ok in checks if not ok]:
            log.error("写回前校验失败：%s", bad)
            raise SaveError("写回前校验没通过，存档没有改动：" + "；".join(bad))
        r = self.store.replace(ed.name, packed, ed.sha, f"写回前（{len(ed.ops)} 步修改）", bool(a.get("force")))
        self._open(ed.name)
        return self._state(a, wrote=dict(checks=[c for c, _ in checks], **r))

    def api_tune(self, a):
        if a.get("action") not in ("read", "best", "undo"):
            raise SaveError("未知操作")
        return self.tuner.run(a["action"])

    def launch(self):
        """启动 Steam 传来的游戏命令，只启动一次。"""
        with self.lock:
            if self.game and self.proc is None:
                log.info("启动游戏：%s", self.game)
                self.proc = subprocess.Popen(self.game, cwd=Path(self.game[0]).parent)

    def api_launch(self, a):
        try:
            self.launch()
        except OSError as e:
            raise SaveError(f"游戏启动失败：{e}") from e
        return {}

    def api_backups(self, a):
        return dict(backups=self.store.backups(a["name"]))

    def api_restore(self, a):
        r = self.store.restore(a["name"], a["id"], bool(a.get("force")))
        if self.ed and self.ed.name == a["name"]:
            self._open(a["name"])
        return dict(restored=r, open=bool(self.ed and self.ed.name == a["name"]))


def make_server(app: App, port: int = 0) -> ThreadingHTTPServer:
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            log.debug(fmt, *args)

        def _host_ok(self):
            return self.headers.get("Host") == f"127.0.0.1:{self.server.server_address[1]}"

        def _send(self, code, body: bytes, ctype="application/json"):
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            u = urlsplit(self.path)
            if not self._host_ok():
                return self._send(403, b"{}")
            if u.path == "/events":
                if not secrets.compare_digest(parse_qs(u.query).get("t", [""])[0], app.token):
                    return self._send(403, b"{}")
                return self._events()
            f = WEB / ("index.html" if u.path == "/" else u.path.lstrip("/"))
            if f.parent != WEB or f.suffix not in TYPES or not f.is_file():
                return self._send(404, b"{}")
            self._send(200, f.read_bytes(), TYPES[f.suffix])

        def _events(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            app.clients += 1
            app.seen = True
            try:
                while True:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    time.sleep(2)
            except OSError:
                pass
            finally:
                app.clients -= 1
                app.last_seen = time.monotonic()
                self.close_connection = True

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(n) if n < 1 << 20 else b""
            if not self._host_ok() or not secrets.compare_digest(self.headers.get("X-Token", ""), app.token):
                return self._send(403, b"{}")
            fn = getattr(app, "api_" + self.path.removeprefix("/api/"), None)
            if not fn:
                return self._send(404, b"{}")
            try:
                with app.lock:
                    out, code = fn(json.loads(body or b"{}")), 200
            except SaveError as e:
                out, code = {"error": str(e)}, 400
            except Exception as e:
                log.exception("处理 %s 出错", self.path)
                out, code = {"error": f"内部错误：{e}（详情见 logs/trainer.log）"}, 500
            self._send(code, json.dumps(out, ensure_ascii=False).encode())

    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    srv.daemon_threads = True
    return srv


def watch_idle(app: App, srv: ThreadingHTTPServer, grace: float = 20):
    """页面全关了就退出；还有未写入的改动时多等 10 分钟，方便重新打开。"""
    while True:
        time.sleep(2)
        # Steam 模式下关窗口就等于“开始游戏”，不让人久等
        wait = min(grace, 3) if app.game and app.seen else 600 if app.ed and app.ed.ops else grace
        if app.clients == 0 and time.monotonic() - app.last_seen > wait:
            log.info("界面已关闭，退出")
            srv.shutdown()
            return
