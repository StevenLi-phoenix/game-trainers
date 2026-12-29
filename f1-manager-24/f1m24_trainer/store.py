"""磁盘操作：列存档、备份、写回、还原。所有写入都先备份、写临时文件、回读核对。"""
from __future__ import annotations

import csv
import functools
import io
import json
import logging
import os
import re
import subprocess
import time
from pathlib import Path

from .savefile import SaveError, peek, sha256

log = logging.getLogger("trainer")
ROOT = Path(__file__).resolve().parent.parent
GAME_EXE = "F1Manager24.exe"


def default_save_dir() -> Path:
    return Path(os.environ["LOCALAPPDATA"]) / "F1Manager24" / "Saved" / "SaveGames"


def game_pid() -> int | None:
    """游戏本体的 PID；同名的启动壳很小，取占内存最大的那个。"""
    try:
        out = subprocess.run(["tasklist", "/fo", "csv", "/nh", "/fi", f"imagename eq {GAME_EXE}"],
                             capture_output=True, timeout=10, creationflags=0x08000000).stdout
        rows = csv.reader(io.StringIO(out.decode("mbcs", "replace")))
        found = [(int(re.sub(r"\D", "", r[4]) or 0), int(r[1])) for r in rows if len(r) > 4 and r[0].lower() == GAME_EXE.lower()]
        return max(found)[1] if found else None
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("查询游戏进程失败：%s", e)
        return None


def game_running() -> bool:
    return game_pid() is not None


@functools.cache
def redirected() -> bool:
    """从 MSIX 应用里启动时，写 AppData 会落到该应用的私有副本，游戏看不到。

    子进程不一定带包身份，查 GetCurrentPackageFullName 会漏报，所以直接写个探针看真实落点。
    """
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        return False
    probe = Path(base) / f"f1m24-probe-{os.getpid()}.tmp"
    try:
        probe.write_bytes(b"")
        return os.path.normcase(os.path.realpath(probe)) != os.path.normcase(str(Path(os.path.realpath(base)) / probe.name))
    except OSError:
        return False
    finally:
        probe.unlink(missing_ok=True)


class Store:
    def __init__(self, save_dir: Path, backup_dir: Path):
        self.save_dir, self.backup_dir = save_dir, backup_dir

    def path(self, name: str) -> Path:
        if Path(name).name != name or not name.endswith(".sav"):
            raise SaveError("存档名不合法")
        p = self.save_dir / name
        if not p.is_file():
            raise SaveError(f"存档不存在：{name}")
        return p

    def saves(self) -> list[dict]:
        out = []
        for p in sorted(self.save_dir.glob("*.sav")):
            with p.open("rb") as f:
                head = f.read(8192)
            if b"CareerSaveGame" not in head:
                continue
            st = p.stat()
            out.append({"name": p.name, "size": st.st_size, "mtime": st.st_mtime, **peek(head)})
        return out

    def backup(self, name: str, data: bytes, reason: str) -> dict:
        digest = sha256(data)
        for b in self.backups(name):
            if b["sha256"] == digest and sha256(self._file(b["id"]).read_bytes()) == digest:
                return b
        d = self.backup_dir / Path(name).stem
        d.mkdir(parents=True, exist_ok=True)
        now = time.time()
        stem = f"{time.strftime('%Y%m%d-%H%M%S', time.localtime(now))}_{digest[:8]}"
        f = d / f"{stem}.sav"
        f.write_bytes(data)
        if sha256(f.read_bytes()) != digest:
            raise SaveError("备份回读核对失败，已停止，存档没有改动")
        info = {"save": name, "sha256": digest, "size": len(data), "time": now, "reason": reason,
                **{k: v for k, v in peek(data[:8192]).items() if k in ("day", "team")}}
        f.with_suffix(".json").write_text(json.dumps(info, ensure_ascii=False, indent=1), "utf-8")
        log.info("备份 %s -> %s", name, f)
        return {"id": f"{d.name}/{f.name}", **info}

    def backups(self, name: str) -> list[dict]:
        d = self.backup_dir / Path(name).stem
        out = []
        for j in d.glob("*.json"):
            f = j.with_suffix(".sav")
            if f.is_file():
                out.append({"id": f"{d.name}/{f.name}", **json.loads(j.read_text("utf-8"))})
        return sorted(out, key=lambda b: b["time"], reverse=True)

    def _file(self, bid: str) -> Path:
        f = (self.backup_dir / bid).resolve()
        if self.backup_dir.resolve() not in f.parents or not f.is_file():
            raise SaveError("备份不存在")
        return f

    def replace(self, name: str, data: bytes, expect_sha: str | None, reason: str, force: bool) -> dict:
        """用 data 覆盖存档。expect_sha：载入时的哈希，磁盘上变了就拒绝。"""
        p = self.path(name)
        appdata = Path(os.environ.get("LOCALAPPDATA", "?")).parent
        if redirected() and appdata in p.resolve().parents:
            raise SaveError("修改器是从 MSIX 应用里启动的，写入会落到该应用的私有副本，游戏读不到。"
                            "请从资源管理器双击 Launch-F1M24-Trainer.cmd 打开。")
        if game_running() and not force:
            raise SaveError("GAME_RUNNING")
        cur = p.read_bytes()
        if expect_sha and sha256(cur) != expect_sha:
            raise SaveError("存档在载入之后被游戏改过了。请重新载入再改，免得盖掉新进度。")
        b = self.backup(name, cur, reason)
        digest = sha256(data)
        tmp = p.with_name(p.name + ".f1m24tmp")
        try:
            with tmp.open("wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            if sha256(tmp.read_bytes()) != digest:
                raise SaveError("临时文件回读核对失败，存档没有改动")
            os.replace(tmp, p)
        except OSError as e:
            raise SaveError(f"写入失败，存档没有改动：{e}") from e
        finally:
            tmp.unlink(missing_ok=True)
        if sha256(p.read_bytes()) != digest:
            raise SaveError(f"写入后回读核对失败。备份在 {self._file(b['id'])}")
        log.info("写入 %s sha256=%s（%s）", p, digest, reason)
        return {"backup": b, "sha256": digest}

    def restore(self, name: str, bid: str, force: bool) -> dict:
        f = self._file(bid)
        info = json.loads(f.with_suffix(".json").read_text("utf-8"))
        data = f.read_bytes()
        if sha256(data) != info["sha256"]:
            raise SaveError("备份文件本身和记录的哈希不符，已停止还原")
        if info["save"] != name:
            raise SaveError("这份备份属于另一个存档位")
        return self.replace(name, data, None, "还原前自动备份", force)
