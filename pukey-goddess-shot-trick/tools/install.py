"""把 UE4SS 与 PukeyBridge 装进游戏目录 / 卸载。

  python tools/install.py            安装或更新（UE4SS 缺失时从官方 Release 下载并核对 sha256）
  python tools/install.py --mod-only 只同步 Lua mod（游戏运行时可用，之后发 `mod.reload`）
  python tools/install.py --admin on|off  开关调试命令
  python tools/install.py --remove   从游戏目录移除全部注入文件
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GAME = Path(os.environ.get("PUKEY_GAME_DIR", r"C:\Program Files (x86)\Steam\steamapps\common\PUKEY_GODDESS_SHOT_TRICK"))
BIN = GAME / "PUKEY_GODDESS_SHOT_TRICK" / "Binaries" / "Win64"
CACHE = Path(os.environ.get("PUKEY_CACHE", ROOT / ".cache"))
UE4SS_VER = "v4.0.0"
UE4SS_ZIP = f"UE4SS_{UE4SS_VER}.zip"
UE4SS_SHA = "251ad0d1381a241750e036f5918cbf2b5d7ec58ebc608cb2dd09d459d0c81e45"
UE4SS_URL = f"https://github.com/UE4SS-RE/RE-UE4SS/releases/download/{UE4SS_VER}/{UE4SS_ZIP}"
MOD = "PukeyBridge"
# 只启用桥；自带的控制台、CheatManager、BP 加载器都不启用
MODS_TXT = f"{MOD} : 1\n"


def fetch_ue4ss() -> Path:
    z = CACHE / UE4SS_ZIP
    if not z.exists():
        CACHE.mkdir(parents=True, exist_ok=True)
        print(f"download {UE4SS_URL}")
        urllib.request.urlretrieve(UE4SS_URL, z)
    sha = hashlib.sha256(z.read_bytes()).hexdigest()
    if sha != UE4SS_SHA:
        raise SystemExit(f"sha256 mismatch: {z} {sha}")
    return z


def sync_mod() -> None:
    dst = BIN / "ue4ss" / "Mods" / MOD
    for d in ("ipc", "logs"):
        (dst / d).mkdir(parents=True, exist_ok=True)
    src = ROOT / "mod" / MOD / "Scripts"
    if (dst / "Scripts").exists():
        shutil.rmtree(dst / "Scripts")
    shutil.copytree(src, dst / "Scripts")
    print(f"mod -> {dst}")


def install() -> None:
    if not BIN.is_dir():
        raise SystemExit(f"game not found: {BIN} (set PUKEY_GAME_DIR)")
    with zipfile.ZipFile(fetch_ue4ss()) as z:
        for n in z.namelist():
            # 自带 mod 只要 shared（类型与工具库），其余不装
            if n.startswith("ue4ss/Mods/") and not n.startswith("ue4ss/Mods/shared/"):
                continue
            z.extract(n, BIN)
    ini = BIN / "ue4ss" / "UE4SS-settings.ini"
    t = ini.read_text(encoding="utf-8")
    for k, v in {"ConsoleEnabled": "0", "GuiConsoleEnabled": "0", "GuiConsoleVisible": "0", "EnableHotReloadSystem": "0"}.items():
        t = "\n".join(f"{k} = {v}" if ln.split("=")[0].strip() == k else ln for ln in t.splitlines()) + "\n"
    ini.write_text(t, encoding="utf-8")
    (BIN / "ue4ss" / "Mods" / "mods.txt").write_text(MODS_TXT, encoding="utf-8")
    sync_mod()
    print(f"installed UE4SS {UE4SS_VER} -> {BIN}")


def remove() -> None:
    for p in (BIN / "dwmapi.dll", BIN / "ue4ss"):
        if p.is_dir():
            shutil.rmtree(p)
        elif p.exists():
            p.unlink()
        print(f"removed {p}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--mod-only", action="store_true")
    ap.add_argument("--remove", action="store_true")
    ap.add_argument("--admin", choices=("on", "off"), help="开关调试命令（lua / dump.*）；打局时必须是 off")
    a = ap.parse_args()
    flag = BIN / "ue4ss" / "Mods" / MOD / "admin.flag"
    if a.admin:
        flag.write_text("", encoding="ascii") if a.admin == "on" else flag.unlink(missing_ok=True)
        print("admin", a.admin)
    else:
        remove() if a.remove else sync_mod() if a.mod_only else install()
