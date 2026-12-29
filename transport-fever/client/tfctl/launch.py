"""启动、等待、关闭游戏。两代都用游戏自带的 `--script` 参数加载桥。

  python -m tfctl.launch start tf2|tf3
  python -m tfctl.launch stop  tf2|tf3      # 走游戏自己的退出
"""
from __future__ import annotations

import ctypes
import re
import shutil
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

from .client import APPID, EXE, ROOT, BridgeError, Client, steam_dir, userdata

BOOT = ROOT / "bridge" / "boot.lua"
TF3_MOD = "tfctl_bridge"


def pid_of(game: str) -> int | None:
    out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {EXE[game]}", "/FO", "CSV", "/NH"],
                         capture_output=True, text=True, errors="replace").stdout
    m = re.search(rf'"{re.escape(EXE[game])}","(\d+)"', out)
    return int(m[1]) if m else None


def repair_tf2_settings(path: Path) -> bool:
    """TF2 会把带点号的 mod 参数名和空 mod 名原样写进 settings.lua（`a.b = 2`、` = {`），下次启动自己读不回来：
    弹错误框、改用默认设置，退出时再把默认值写回去。这里只补上方括号和引号，值不变，原文件留在旁边。"""
    if not path.exists():
        return False
    raw = path.read_bytes()
    src = raw.decode("utf-8", "surrogateescape")
    fixed = re.sub(r"^(\s*)=(\s*\{)", r'\1[""] =\2', src, flags=re.M)
    fixed = re.sub(r"^(\s*)([A-Za-z_*0-9]+(?:\.[A-Za-z_0-9]+)+|\*?\d+[A-Za-z_0-9]*)(\s*=)", r'\1["\2"]\3', fixed, flags=re.M)
    if fixed == src:
        return False
    shutil.copy2(path, path.with_name(f".{path.name}.bak.{time.strftime('%Y%m%d%H%M%S')}"))
    path.write_bytes(fixed.encode("utf-8", "surrogateescape"))
    return True


SNAP = ("settings.lua", "profile.lua")


def snapshot_settings(game: str) -> None:
    """游戏退出时会把菜单里的临时选择（mod 勾选、地图大小）写回 settings.lua，把“继续”指向最后一次存档写进 profile.lua；
    先各留一份，stop 之后还原。"""
    for n in SNAP:
        src = userdata(game) / n
        if src.exists():
            dst = ROOT / "ipc" / f"{game}-{n}"
            dst.parent.mkdir(exist_ok=True)
            shutil.copy2(src, dst)


def _block(text: str, head: str) -> re.Match | None:
    """找到缩进对齐的一段 `head = { … },`。"""
    return re.search(rf"^(\t+){re.escape(head)} = \{{.*?^\1\}},\n", text, re.S | re.M)


def _swap(old: str, new: str, head: str) -> str:
    a, b = _block(old, head), _block(new, head)
    return new[:b.start()] + (a[0] if a else "") + new[b.end():] if b else new


def restore_profile(old: str, new: str) -> str:
    """只把“继续”指向的存档换回原来的，奖牌、统计和战役进度保留游戏写的新值。
    TF2 是顶层的 lastGame / lastMissions；TF3 是 lastGame 和 campaignProgress 里空名（自由游戏）那一项。"""
    for k in ("lastGame", "lastMissions"):
        new = _swap(old, new, k)
    free, prog = '[ "" ]', _block(new, "campaignProgress")
    if prog:
        was = _block(old, "campaignProgress")
        was_free, now_free = _block(was[0], free) if was else None, _block(prog[0], free)
        if now_free:
            part = now_free[0]
            for k in ("lastMission", "lastSavegameOfMission"):
                part = _swap(was_free[0], part, k) if was_free else part
            body = prog[0][:now_free.start()] + (part if was_free else "") + prog[0][now_free.end():]
            new = new[:prog.start()] + body + new[prog.end():]
    return new


def restore_settings(game: str) -> bool:
    if pid_of(game):
        return False
    done = False
    for n in SNAP:
        snap, dst = ROOT / "ipc" / f"{game}-{n}", userdata(game) / n
        if not snap.exists():
            continue
        if n == "profile.lua" and dst.exists():
            old, new = snap.read_bytes().decode("utf-8", "surrogateescape"), dst.read_bytes().decode("utf-8", "surrogateescape")
            fixed = restore_profile(old, new)
            if fixed != new:
                dst.write_bytes(fixed.encode("utf-8", "surrogateescape"))
        else:
            shutil.copy2(snap, dst)
        snap.unlink()
        done = True
    return done


def install_tf3_mod() -> Path:
    """TF3 只能从 mod 里加载脚本：把引导脚本装进用户 mod 目录（不改游戏安装目录）。"""
    dst = userdata("tf3") / "mods" / TF3_MOD
    src = ROOT / "bridge" / "tf3_mod"
    for p in src.rglob("*"):
        if p.is_file():
            t = dst / p.relative_to(src)
            t.parent.mkdir(parents=True, exist_ok=True)
            t.write_bytes(p.read_bytes())
    (dst / "content").mkdir(exist_ok=True)
    (dst / "content" / "boot.lua").write_bytes(BOOT.read_bytes())
    return dst


def dialogs(pid: int) -> list[str]:
    """这个进程弹出的系统对话框文字（启动失败、崩溃时用来报告原因）。"""
    u = ctypes.windll.user32
    found: list[str] = []
    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def text(h) -> str:
        b = ctypes.create_unicode_buffer(4000)
        u.SendMessageTimeoutW(h, 0x000D, 4000, b, 2, 300, None)
        return b.value

    def top(h, _):
        p = wintypes.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(p))
        c = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(h, c, 64)
        if p.value == pid and u.IsWindowVisible(h) and c.value == "#32770":
            parts = [text(h)]
            u.EnumChildWindows(h, proto(lambda k, _l: parts.append(text(k)) or True), 0)
            found.append(" | ".join(x.strip() for x in parts if x.strip()))
        return True

    u.EnumWindows(proto(top), 0)
    return found


def start(game: str, timeout: float = 240) -> dict:
    c = Client(game)
    pid = pid_of(game)
    if pid and c.online(5):
        return {"already_running": True, **c.raw("ping")}
    if pid:
        raise BridgeError(f"{EXE[game]} 已在运行但桥没应答：不是由本工具启动，或正在加载 / 弹框 {dialogs(pid)}")
    notes = []
    if game == "tf2":
        if repair_tf2_settings(userdata("tf2") / "settings.lua"):
            notes.append("修好了 settings.lua 的语法（原文件备份在同目录 .settings.lua.bak.*）")
        script = BOOT.as_posix()
    else:
        install_tf3_mod()
        script = f"{TF3_MOD}::/boot.lua"
    # 上次没走 stop（崩溃、被杀）时快照还在：先还原，再重新留一份
    restored = restore_settings(game)
    if restored:
        notes.append("还原了上次对局前的 settings.lua")
    snapshot_settings(game)
    for f in c.box.dir.glob("res-*" if game == "tf2" else "tfctl_*"):
        f.unlink(missing_ok=True)
    if game == "tf2":
        for n in ("req.json", "ack.txt"):
            (c.box.dir / n).unlink(missing_ok=True)
    subprocess.Popen([str(steam_dir() / "steam.exe"), "-applaunch", str(APPID[game]), "--script", script],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    t0 = time.monotonic()
    seen = False
    while time.monotonic() - t0 < timeout:
        if c.online(3):
            return {"started": True, "seconds": round(time.monotonic() - t0), "pushed": c.sync(), "notes": notes}
        pid = pid_of(game)
        if pid:
            seen = True
            if d := dialogs(pid):
                raise BridgeError(f"启动时弹出对话框：{d}")
        elif seen:
            raise BridgeError("游戏进程退出了，看 userdata/local/crash_dump/stdout.txt")
    raise BridgeError(f"{timeout:.0f} 秒内桥没有上线")


def stop(game: str, timeout: float = 60) -> dict:
    pid = pid_of(game)
    if not pid:
        return {"running": False}
    Client(game).raw("app.quit", timeout=15)
    t0 = time.monotonic()
    while pid_of(game) == pid and time.monotonic() - t0 < timeout:
        time.sleep(0.5)
    gone = pid_of(game) != pid
    return {"stopped": gone, "seconds": round(time.monotonic() - t0), "settings_restored": gone and restore_settings(game)}


def screenshot(game: str, out: str | None = None) -> str:
    dst = Path(out) if out else ROOT / "logs" / f"shot-{game}.jpg"
    dst.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "tools/screenshot.ps1"),
                        "-Game", game, "-Out", str(dst)], capture_output=True, text=True, errors="replace")
    if r.returncode:
        raise BridgeError("截图失败：" + r.stderr.strip()[-300:])
    return str(dst)


if __name__ == "__main__":
    try:
        print({"start": start, "stop": stop}[sys.argv[1]](sys.argv[2]))
    except BridgeError as e:
        sys.exit(f"error: {e}")
