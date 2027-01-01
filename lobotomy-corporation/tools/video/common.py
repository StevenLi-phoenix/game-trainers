"""离线读取和时间轴。只依赖标准库及项目已有的快照解码器。"""
from __future__ import annotations

import csv
import gzip
import importlib.util
import json
import math
import re
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# 不加载客户端入口，不建连接，也不生成 lc-plan.json。
_spec = importlib.util.spec_from_file_location("trace_reader", ROOT / "client/lobotomy_ctl/trace.py")
trace = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(trace)

WORK = {"R": "本能", "W": "洞察", "B": "沟通", "P": "压迫"}
DEPT = dict(zip("MALKUT YESOD HOD NETZACH TIPERERTH1 TIPERERTH2 GEBURAH CHESED BINAH CHOKHMAH KETHER".split(),
                "马库特 耶索德 霍德 聂扎克 提法列特上层 提法列特下层 格布拉 赫塞德 比纳 侯克玛 科特尔".split()))
MONSTER = {"FixerClaw": "爪", "FixerBlack": "黑色收尾人", "FixerRed": "红色收尾人",
           "FixerWhite": "白色收尾人", "FixerPale": "苍色收尾人",
           "CircusDawn": "猩红黎明", "CircusNoon": "猩红正午", "CircusDusk": "猩红黄昏",
           "MachineDawn": "绿色黎明", "MachineNoon": "绿色正午", "MachineDusk": "绿色黄昏",
           "BugDawn": "琥珀黎明", "BugDusk": "琥珀黄昏", "OuterGodDawn": "紫色黎明",
           "OuterGodNoon": "紫色正午", "Fixer": "白色考验"}
MISSING = "无记录"


def dump(obj, pretty=False):
    return json.dumps(obj, ensure_ascii=False, indent=2 if pretty else None, allow_nan=False)


def read_json(path):
    return json.loads(Path(path).read_text("utf-8-sig"))


def read_rows(path):
    path = Path(path)
    op = gzip.open if path.suffix == ".gz" else open
    with op(path, "rt", encoding="utf-8-sig") as f:
        for n, line in enumerate(f, 1):
            try:
                yield n, json.loads(line)
            except ValueError as exc:
                raise ValueError(f"{path}:{n} 非完整 JSON，等日志写完再生成") from exc


def save(path, obj):
    Path(path).write_text(dump(obj, True) + "\n", encoding="utf8")


def rows(path, data):
    with Path(path).open("w", encoding="utf8", newline="\n") as out:
        for x in data:
            out.write(dump(x) + "\n")


def csv_table(path, header, data):
    with Path(path).open("w", newline="", encoding="utf-8-sig") as out:
        writer = csv.writer(out)
        writer.writerow(header)
        writer.writerows(data)


def stamp(seconds, precision=2):
    t = round(abs(seconds) * 100)
    h, r = divmod(t, 360000)
    m, r = divmod(r, 6000)
    s, cs = divmod(r, 100)
    return ("-" if seconds < 0 else "") + f"{h:02d}:{m:02d}:{s:02d}" + (f".{cs:02d}" if precision else "")


def ass_time(t):
    return stamp(t).removeprefix("0")


def glyphs(text):
    """估读时长，数字按逐个念计，标点留换气。"""
    return sum(0 if c.isspace() else 0.55 if unicodedata.category(c).startswith("P") else 1 for c in text)


def speech_seconds(text):
    return math.ceil((glyphs(text) / 4.4 + 0.6 + 0.18 * sum(text.count(c) for c in "，、。")) * 100) / 100


def clip_info(path, start=None, duration=None):
    info = read_json(path) if path else {}
    start = start if start is not None else info.get("video_start")
    if duration is None:
        duration = info.get("duration") or float(info.get("frame") or 0) / 30
    elif duration <= 0:
        raise ValueError("录像时长应为正数")
    if not isinstance(start, (float, int)) or not math.isfinite(start) or start <= 0:
        raise ValueError("录像需要有效的 video_start（Unix 秒）")
    if not math.isfinite(float(duration)) or float(duration) < 0:
        raise ValueError("录像时长应为正数")
    return float(start), float(duration)


def session(path):
    m = re.fullmatch(r"run(\d+)-day(\d+)\.trace\.jsonl(?:\.gz)?", Path(path).name)
    if not m:
        raise ValueError("文件名需为 run<N>-day<D>.trace.jsonl[.gz]")
    return tuple(map(int, m.groups()))


def clock(evs, rehearsal, origin=None, duration=0):
    """正式片只用真实墙钟。排练时管理阶段每个新尝试重新锚定，保留准备/结算间隔。"""
    if not evs:
        raise ValueError("trace 为空")
    if any(b["w"] < a["w"] - .002 for a, b in zip(evs, evs[1:])):
        raise ValueError("trace 墙钟倒退，需先核对录制片段")
    if rehearsal:
        origin = evs[0]["w"] - 2
    elif origin is None:
        raise ValueError("未提供录像起始时间")
    anchors, base, shift, attempt = [], None, 0., None
    prev = 0.
    for e in evs:
        wall = e["w"] - origin
        t = e.get("t")
        if e["k"] == "attempt" or (e["k"] == "call" and e["c"] in {"day.start", "day.restart"}):
            base = None
        if e["k"] == "snap" and e["c"].startswith("manage.state") and t is not None and (
                base is None or attempt != e["a"]):
            attempt = e.get("a")
            base = max(prev, wall + shift - t)
            anchors.append(dict(line=e["line"], w=e["w"], t=t, at=round(base+t if rehearsal else wall, 3)))
        at = (base + t if base is not None and t is not None else wall + shift) if rehearsal else wall
        e.update(at=round(at, 3), game=t if base is not None else None, offset=round(wall, 3))
        prev = max(prev, at)
        if e["k"] == "workday_end":
            shift, base = prev - wall, None
    return dict(mode="排练" if rehearsal else "录像", video_start=None if rehearsal else origin,
                wall_origin=origin, anchors=anchors, duration=round(prev + 14 if rehearsal else duration or prev + 1/30, 3),
                duration_source="排练含前2秒后14秒留白" if rehearsal else "录像" if duration else "末条日志估计")
