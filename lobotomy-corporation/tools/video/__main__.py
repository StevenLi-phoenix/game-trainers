"""python -m tools.video --help。所有操作离线进行。"""
from __future__ import annotations

import argparse
import math
from pathlib import Path

from .captions import outcomes, pack, subtitle
from .common import clip_info, read_json, rows, save, session, stamp
from .compose import render, voice_track
from .extract import export, extract
from .marks import marks
from .narration import export_script, make_script


def plan_tail(day, cards, unplaced):
    """只给已入镜的操作和结算留尾卡。绝不拿空画面充当片外实况。"""
    meta = day.meta
    if meta["mode"] != "录像":
        return cards, unplaced
    length = meta["duration"]
    meta.update(recording_duration=length, tail=0)
    result = next((f for f in reversed(day.facts) if f["kind"]=="result" and 0<=f["at"]<length),None)
    until = max((c["end"]+.5 for c in unplaced),default=length)
    if result:
        until = max(until, result["at"]+9)
    if until <= length:
        return cards, unplaced
    until = round(math.ceil(max(until,length+3)*30)/30,3)
    meta.update(duration=until, tail=round(until-length,3), slate=result)
    return cards+unplaced, []


def build(path, out, *, log=None, recording=None, start=None, duration=None, rehearsal=False, previous=(),
          edits=None, view=None):
    run, d = session(path)
    if rehearsal and (recording or start is not None or duration is not None or view):
        raise ValueError("排练和实际录像是两种独立时间轴")
    raw = read_json(recording) if recording else {}
    if raw.get("name") and raw["name"] not in {f"run{run}-day{d}",f"run{run}-day{d:02d}"}:
        raise ValueError("录像和 trace 文件的周目或天数不符")
    if not rehearsal:
        start, duration = clip_info(recording,start,duration)
        sibling = Path(path).with_name(f"run{run}-day{d}.view.jsonl")
        if not sibling.is_file():
            sibling = sibling.with_name(sibling.name + ".gz")
        if not view and sibling.is_file():
            view = sibling
    day = extract(path,log or path.with_name(f"run{run}-day{d}.log"),rehearsal,start,duration or 0)
    if isinstance(raw.get("audio_start"), (int,float)):
        day.meta["audio_offset"] = round(raw["audio_start"]-start,6)
    cards, unplaced = plan_tail(day, *pack(day.steps,day.meta["duration"]))
    script = make_script(day,previous,edits)
    cards = outcomes(day,cards)
    overlay, segments = marks(day,script,view)
    marked = {(s["cue"],s["slot"]) for s in segments}
    ass = subtitle(day,cards,script.voice,script.notes,marked)
    day.meta.update(cards=len(cards), unplaced=sum(len(c["steps"]) for c in unplaced), voice=len(script.voice),
                    firsts=len(script.notes), omitted=len(script.omitted), marker_segments=len(segments),
                    view_file=Path(view).name if view else None)
    output = Path(out)
    export(day,output)
    export_script(script,output)
    rows(output/"cards.jsonl",cards)
    rows(output/"unplaced.jsonl",unplaced)
    rows(output/"marks.jsonl",segments)
    (output/"side.ass").write_text(ass, encoding="utf-8-sig")
    (output/"marks.ass").write_text(overlay, encoding="utf-8-sig")
    write_chapters([day.meta],output)
    print(f"第{d}天 {day.meta['mode']} {stamp(day.meta['duration'])}，{len(day.steps)}条记录，"
          f"{len(cards)}页侧栏，{len(script.voice)}段配音，片外{len(day.meta['outside'])}条，"
          f"未排入{day.meta['unplaced']}条，原因缺失{sum(day.meta['missing'].values())}条")
    return day.meta, script.seen


def write_chapters(metas, folder):
    if not metas or len({(m["run"],m["mode"]) for m in metas}) != 1:
        raise ValueError("目录需同一周目、同一时间轴")
    parts, cursor = [], 0.
    for m in sorted(metas,key=lambda x:x["day"]):
        if parts and parts[-1]["day"] == m["day"]:
            raise ValueError("同一天出现两次")
        name = f"第 {m['day']} 天　{m['title']}"
        parts.append(dict(day=m["day"],start=round(cursor,3),duration=m["duration"],name=name,
                          mode=m["mode"],source=m["trace"]))
        cursor += m["duration"]
    save(folder/"chapters.json",parts)
    (folder/"chapters.txt").write_text("".join(f"{stamp(x['start'],0)} {x['name']}\n" for x in parts),encoding="utf8")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    subs = cli.add_subparsers(dest="cmd",required=True)
    a = subs.add_parser("day",help="一天的材料，手写稿默认仅用于匹配的 run11 排练")
    a.add_argument("trace", type=Path)
    a.add_argument("--out", type=Path, required=True)
    a.add_argument("--log", type=Path)
    timing = a.add_mutually_exclusive_group(required=True)
    timing.add_argument("--rehearsal",action="store_true")
    timing.add_argument("--recording",type=Path,help="录像程序写的 JSON，含 video_start、audio_start")
    timing.add_argument("--start",type=float,help="video_start Unix 秒")
    a.add_argument("--duration",type=float)
    a.add_argument("--previous",type=Path,help="上一章 seen.json")
    a.add_argument("--edits",type=Path)
    a.add_argument("--view",type=Path)
    b = subs.add_parser("series",help="按给定天数串行生成，累计首次说明和目录")
    b.add_argument("play",type=Path)
    b.add_argument("--run",type=int,required=True)
    b.add_argument("--days",nargs="+",type=int,default=list(range(1,51)))
    b.add_argument("--out",type=Path,required=True)
    sources = b.add_mutually_exclusive_group(required=True)
    sources.add_argument("--raw",type=Path,help="包含每天录像元数据的目录")
    sources.add_argument("--rehearsal",action="store_true")
    c = subs.add_parser("render",help="NVENC 样段，最多 60 秒")
    c.add_argument("folder",type=Path)
    c.add_argument("output",type=Path)
    c.add_argument("--start",type=float,default=0)
    c.add_argument("--length",type=float,default=60)
    c.add_argument("--testsrc",action="store_true")
    c.add_argument("--video",type=Path)
    c.add_argument("--game",type=Path,help="原声 WAV")
    c.add_argument("--voice",type=Path,help="对齐到视频零点的整天配音 WAV")
    c.add_argument("--audio-offset",type=float,help="原声起点减去画面起点，秒")
    c.add_argument("--export",type=Path,help="只保存命令参数，不运行")
    v = subs.add_parser("voices",help="把 voices/V001.wav 等按时间窗排成一轨")
    v.add_argument("folder",type=Path)
    v.add_argument("output",type=Path)
    q = subs.add_parser("check",help="核对原始命令、字幕覆盖、讲稿和引用，抽取复核表")
    q.add_argument("play",type=Path)
    q.add_argument("folders",nargs="+",type=Path)
    q.add_argument("--audit",type=Path)
    q.add_argument("--count",type=int,default=40)
    opts = vars(cli.parse_args())
    cmd = opts.pop("cmd")
    if cmd == "day":
        prev = opts.pop("previous")
        build(opts.pop("trace"),previous=read_json(prev) if prev else (),**opts)
    if cmd == "series":
        metas, seen = [], set()
        out = opts["out"]
        for d in sorted(set(opts["days"])):
            stem = f"run{opts['run']}-day{d:02d}"
            path = opts["play"]/f"run{opts['run']}-day{d}.trace.jsonl"
            if not path.exists() and path.with_suffix(".jsonl.gz").exists():
                path = path.with_suffix(".jsonl.gz")
            meta,seen = build(path,out/stem,rehearsal=opts["rehearsal"],previous=seen,
                             recording=opts["raw"]/(stem+".json") if opts["raw"] else None)
            metas.append(meta)
        write_chapters(metas,out)
    if cmd == "render":
        render(**opts)
    if cmd == "voices":
        voice_track(**opts)
    if cmd == "check":
        from .audit import audit
        audit(**opts)


if __name__ == "__main__":
    main()
