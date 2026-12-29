"""桥客户端：写请求、等响应、推送桥模块、把 trace 落盘。TF2 和 TF3 只有信箱格式不同。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APPID = {"tf2": 1066780, "tf3": 3493540}
EXE = {"tf2": "TransportFever2.exe", "tf3": "TransportFever3.exe"}
# 按顺序装载；后面的模块依赖前面的
MODULES = ["compat", "ui2", "world", "net", "build", "road", "lines", "session", "tf3"]
ADMIN_FLAG = ROOT / "ipc" / "admin.on"


MENU_IDS = ("Free Game", "Next", "Settings...", "Disable all", "Apply", "Start", "Save", "Yes", "OK")


def menu_labels(locale: str | None) -> dict[str, str]:
    """TF2 菜单按钮的当前语言文字（桥靠文字找按钮）。"""
    f = game_dir("tf2") / "res/strings" / (locale or "en") / "LC_MESSAGES/base.mo"
    if not f.exists():
        return {}
    import gettext
    with f.open("rb") as fh:
        t = gettext.GNUTranslations(fh)
    return {k: t.gettext(k) for k in MENU_IDS}


def game_dir(game: str) -> Path:
    """从 Steam 的库列表里找安装目录。"""
    name = {"tf2": "Transport Fever 2", "tf3": "Transport Fever 3"}[game]
    libs = [steam_dir()]
    vdf = steam_dir() / "steamapps/libraryfolders.vdf"
    if vdf.exists():
        libs += [Path(x.replace("\\\\", "\\")) for x in re.findall(r'"path"\s+"([^"]+)"', vdf.read_text(encoding="utf-8", errors="replace"))]
    for lib in libs:
        d = lib / "steamapps/common" / name
        if (d / EXE[game]).exists():
            return d
    raise BridgeError(f"没找到 {name} 的安装目录")


class BridgeError(RuntimeError):
    """桥拒绝了命令或命令执行失败；消息说明缺什么条件。"""


class BridgeOffline(BridgeError):
    """游戏没开、还在启动，或正卡在加载。"""


def steam_dir() -> Path:
    if v := os.environ.get("TFCTL_STEAM"):
        return Path(v)
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
        return Path(winreg.QueryValueEx(k, "SteamPath")[0])


def userdata(game: str) -> Path:
    """本机这款游戏的 userdata/local；多账号时取最近用过的。"""
    if v := os.environ.get(f"TFCTL_USERDATA_{game.upper()}"):
        return Path(v)
    c = [p / str(APPID[game]) / "local" for p in (steam_dir() / "userdata").iterdir() if (p / str(APPID[game])).is_dir()]
    if not c:
        raise BridgeError(f"没找到 {game} 的 userdata，先从 Steam 启动一次游戏")
    return max(c, key=lambda p: p.stat().st_mtime if p.exists() else 0)


class Mailbox:
    def __init__(self, game: str):
        self.game = game
        self.dir = ROOT / "ipc" / "tf2" if game == "tf2" else userdata("tf3") / "towns_industries"
        self.dir.mkdir(parents=True, exist_ok=True)

    def _paths(self, rid: str) -> tuple[Path, Path]:
        if self.game == "tf2":
            return self.dir / "req.json", self.dir / f"res-{rid}.json"
        return self.dir / f"tfctl_req_{rid}.lua", self.dir / f"tfctl_res_{rid}.lua"

    def post(self, rid: str, payload: dict, timeout: float) -> None:
        req, _ = self._paths(rid)
        s = json.dumps(payload, ensure_ascii=False)
        if self.game == "tf3":
            s = s.replace("~", "~t").replace('"', "~q").replace("\\", "~b").replace("\n", "~n")
            s = 'function data()\nreturn {\n\tjson = "' + s + '",\n}\nend\n'
        else:
            s = f"{rid}\n{s}\n"
        tmp = req.with_name(f"tmp_{rid}.part")
        tmp.write_bytes(s.encode("utf-8"))
        end = time.monotonic() + timeout
        while self.game == "tf2" and not self._taken(req):  # 上一条还没被取走
            if time.monotonic() > end:
                tmp.unlink(missing_ok=True)
                raise BridgeOffline("桥没有取走上一条请求：游戏没开或正在加载")
            time.sleep(0.005)
        for _ in range(100):
            try:
                os.replace(tmp, req)
                return
            except PermissionError:
                time.sleep(0.005)
        tmp.unlink(missing_ok=True)
        raise BridgeError("写不进信箱")

    def _taken(self, req: Path) -> bool:
        try:
            with req.open("rb") as f:
                last = f.readline().strip()
            return last == (self.dir / "ack.txt").read_bytes().strip()
        except FileNotFoundError:
            return not req.exists()
        except PermissionError:
            return False

    def fetch(self, rid: str) -> dict | None:
        _, res = self._paths(rid)
        try:
            raw = res.read_bytes().decode("utf-8", "replace")
        except (FileNotFoundError, PermissionError):
            return None
        if self.game == "tf3":
            m = re.search(r'json = "(.*)"', raw, re.S)
            if "done = true" not in raw or not m or not raw.rstrip().endswith("end"):
                return None
            raw = re.sub(r"~(.)", lambda k: {"q": '"', "b": "\\", "t": "~", "n": "\n"}[k[1]], m[1])
        try:
            out = json.loads(raw)
        except json.JSONDecodeError:
            return None
        res.unlink(missing_ok=True)
        return out

    def cancel(self, rid: str) -> None:
        """放弃一条没应答的请求：只撤回自己写的那两个文件。"""
        req, res = self._paths(rid)
        try:
            if self.game == "tf2":
                with req.open("rb") as f:
                    mine = f.readline().strip() == rid.encode()
            else:
                mine = True
            if mine:
                req.unlink(missing_ok=True)
            res.unlink(missing_ok=True)
        except OSError:
            pass


class Client:
    def __init__(self, game: str = "tf2", timeout: float = 30):
        self.game = game
        self.timeout = timeout
        self.box = Mailbox(game)
        self._synced = 0.0
        self._n = 0
        self.trace_file = ROOT / "logs" / f"trace-{game}.jsonl"

    # ---- 底层
    def raw(self, cmd: str, args: dict | None = None, timeout: float | None = None):
        self._n += 1
        rid = f"{os.getpid()}{int(time.time() * 1000) % 10**8}{self._n}"
        t = timeout or self.timeout
        self.box.post(rid, {"id": rid, "cmd": cmd, "args": args or {}, "admin": ADMIN_FLAG.exists(), "expires": int(time.time() + t) + 1}, t)
        end = time.monotonic() + t
        while time.monotonic() < end:
            r = self.box.fetch(rid)
            if r is not None:
                if not r["ok"]:
                    raise BridgeError(r.get("error") or "unknown error")
                return r.get("result")
            time.sleep(0.008)
        self.box.cancel(rid)
        raise BridgeOffline(f"{cmd}: {t:.0f} 秒没有应答（游戏没开、在加载，或命令卡住）")

    def sync(self, force: bool = False) -> list[str]:
        """把 bridge/ 里改过的模块推给游戏；返回推送了哪些。"""
        have = self.raw("ping").get("modules") or {}
        have = have if isinstance(have, dict) else {}
        pushed = []
        for name in MODULES:
            p = ROOT / "bridge" / f"{name}.lua"
            if not p.exists():
                continue
            src = p.read_text(encoding="utf-8")
            h = hashlib.sha1(src.encode()).hexdigest()[:12]
            if force or pushed or have.get(name) != h:
                self.raw("module.load", {"name": name, "source": src, "hash": h})
                pushed.append(name)
        self._synced = time.monotonic()
        return pushed

    # ---- 常用
    def call(self, cmd: str, timeout: float | None = None, **args):
        if cmd == "module.load":
            raise BridgeError("module.load 只供客户端同步仓库里的 bridge/*.lua；它能装任意代码，不对外开放")
        if cmd != "ping" and time.monotonic() - self._synced > 20:
            self.sync()
        if cmd in ("session.new", "session.save") and self.game == "tf2":
            args["labels"] = menu_labels(self.raw("ping").get("locale"))
        if cmd == "session.load":
            args["name"] = resolve_save(userdata(self.game) / "save", str(args.get("name") or ""))
        try:
            return self.raw(cmd, args, timeout)
        finally:
            if cmd not in ("trace.take", "ping"):
                self.flush_trace()

    def flush_trace(self) -> int:
        mark = self.trace_file.with_suffix(".seq")
        try:
            boot, since = mark.read_text().split()
        except (FileNotFoundError, ValueError):
            boot, since = "", "0"
        try:
            p = self.raw("ping", timeout=5)
            cur = str(int(time.time() - p["clock"]) // 30)  # 粗略标识这次游戏进程
            if boot and abs(int(cur) - int(boot)) > 1:
                since = "0"
            ev = self.raw("trace.take", {"since": int(since)}, timeout=10)
        except BridgeError:
            return 0
        if ev:
            self.trace_file.parent.mkdir(exist_ok=True)
            with self.trace_file.open("a", encoding="utf-8") as f:
                for e in ev:
                    e["at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
                    f.write(json.dumps(e, ensure_ascii=False) + "\n")
            since = str(ev[-1]["seq"])
        mark.parent.mkdir(exist_ok=True)
        mark.write_text(f"{cur} {since}")
        return len(ev)

    def online(self, timeout: float = 2) -> bool:
        try:
            self.raw("ping", timeout=timeout)
            return True
        except BridgeError:
            return False


def resolve_save(folder: Path, name: str) -> str:
    """存档名可以带或不带 tfctl_ 前缀和 .sav。找不到就列出最近的存档，不把错名字交给游戏。"""
    name = name.removesuffix(".sav")
    for n in (name, "tfctl_" + name):
        if name and (folder / f"{n}.sav").is_file():
            return n
    recent = sorted(folder.glob("*.sav"), key=lambda p: -p.stat().st_mtime)[:6]
    raise BridgeError(f"没有叫 {name or '（空）'} 的存档。最近的：{'、'.join(p.stem for p in recent) or '无'}")


def read_trace(game: str, n: int = 40, kind: str | None = None) -> list[dict]:
    p = ROOT / "logs" / f"trace-{game}.jsonl"
    if not p.exists():
        return []
    ev = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
    return [e for e in ev if not kind or e.get("kind") == kind][-n:]
