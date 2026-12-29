"""把两代游戏里的文本脚本抽到 decompiled/（只抽 lua/tl/json 等文本，不抽美术资源）。

用法：python tools/extract_scripts.py [tf2|tf3]...
TF3 的内容在 base/content 与 mods/release 的 zip 里；TF2 的脚本本来就是明文，只复制。
"""
import sys, zipfile, shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "client"))
from tfctl.client import game_dir  # noqa: E402

EXT = {".lua", ".con", ".module", ".script", ".tl", ".json", ".txt", ".po"}
MAX = 600_000  # 单个文本超过这个大小多半是贴图/内容索引


def dump_zip(z: Path, out: Path):
    n = b = 0
    with zipfile.ZipFile(z) as f:
        for i in f.infolist():
            p = Path(i.filename)
            if i.is_dir() or p.suffix not in EXT or i.file_size > MAX or ".." in p.parts:
                continue
            t = out / p
            t.parent.mkdir(parents=True, exist_ok=True)
            t.write_bytes(f.read(i))
            n += 1; b += i.file_size
    return n, b


def dump_dir(src: Path, out: Path):
    n = b = 0
    for p in src.rglob("*"):
        if p.suffix == ".zip":
            dn, db = dump_zip(p, out / p.parent.relative_to(src)); n += dn; b += db
        elif p.is_file() and p.suffix in EXT and p.stat().st_size <= MAX:
            t = out / p.relative_to(src)
            t.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, t); n += 1; b += p.stat().st_size
    return n, b


def main():
    which = sys.argv[1:] or ["tf2", "tf3"]
    jobs = []
    if "tf3" in which:
        g = game_dir("tf3"); o = ROOT / "decompiled" / "tf3"
        jobs += [(g / "api", o / "api"), (g / "base", o / "base"), (g / "mods/release", o / "mods")]
    if "tf2" in which:
        g = game_dir("tf2"); o = ROOT / "decompiled" / "tf2"
        jobs += [(g / "res" / s, o / "res" / s) for s in ("scripts", "config", "construction", "campaign")]
        jobs += [(g / "mods", o / "mods")]
    for s, d in jobs:
        n, b = dump_dir(s, d)
        print(f"{s} -> {d.relative_to(ROOT)}: {n} files, {b/1e6:.1f} MB")


main()
