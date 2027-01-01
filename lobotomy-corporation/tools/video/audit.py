"""从原始行和导出文件独立核对。这里不调用提取器或重新生成讲稿。"""
from __future__ import annotations

import csv
import random
import re
from collections import Counter, defaultdict
from pathlib import Path

from .captions import CPS, escape
from .common import DEPT, MISSING, MONSTER, ROOT, WORK, glyphs, read_json, read_rows, speech_seconds, stamp, trace
from .extract import QUERIES

SEED = 112046
UI = {"关闭记忆库提示", "跳过对白", "选择对白", "确认结算"}


def require(ok, info):
    if not ok:
        raise ValueError(f"核对失败　{info}")


def replies(events):
    """单独从原始 batch 展开，也核对遗漏和重复。子序号沿用 trace 内的数组位置。"""
    ended = False
    for i, e in enumerate(events, 1):
        if e["k"] == "attempt":
            ended = False
        if e["k"] == "workday_end":
            if not ended and e["status"] == "ended":
                yield i, None, e, {}, "自动" if "游戏自己结束" in e.get("reason", "") else "已结束"
            ended = False
        if e["k"] != "call":
            continue
        for j, x in enumerate(e.get("sub", [e]), 1):
            cmd = x["c"]
            p = x.get("a" if "sub" in e else "p") or {}
            if cmd in {"view.start","view.stop"} or (cmd=="camera.move" and p.get("show") is True):
                continue
            if cmd in QUERIES or cmd == "vt.wait" or cmd.startswith("time."):
                continue
            r = x.get("r")
            status = "受理" if "r" in x else "未确认"
            if "e" in x or r is False:
                status = "拒绝"
            if isinstance(r, dict) and any(r.get(k) is False for k in ("accepted","fired","ordered","started","ended")):
                status = "拒绝"
            if isinstance(r, list) and r and all(isinstance(z,dict) and "ordered" in z for z in r):
                ok = {bool(z["ordered"]) for z in r}
                status = "部分受理" if len(ok) == 2 else "受理" if True in ok else "拒绝"
            if cmd == "day.end" and status == "受理":
                ended = True
            yield i, j if "sub" in e else None, x, p, status


def lookup(events):
    names, rooms, gear, candidates = (defaultdict(set) for _ in range(4))
    for e in events:
        if e["k"] == "call":
            for x in e.get("sub", [e]):
                r = x.get("r")
                if x["c"] == "agent.hire" and isinstance(r,dict):
                    for z in r.get("hired",[]):
                        names[z["id"]].add(z["name"])
    relevant = (e for e in events if e["k"] == "snap" and e["c"].split("{")[0] in ("state","manage.state","equip.list"))
    for e, data in trace.states(relevant, prefix=""):
        if e["c"].startswith("equip.list"):
            for z in trace.items(data):
                gear[z["instanceId"]].add(z.get("name"))
        elif isinstance(data,dict):
            for z in trace.items((data.get("story") or {}).get("candidates")):
                candidates[z.get("metaId")].add(z.get("name"))
            data = data.get("prepare") or data
            for k in ("agents","spareAgents","creatures"):
                for z in trace.items(data.get(k)):
                    if z.get("name"):
                        (rooms if k == "creatures" else names)[z["id"]].add(z["name"])
    return names, rooms, gear, candidates


def check_reason(s, events, log, meta):
    ref = s["ref"]
    src, external = [], []
    for r in s["why_source"]:
        name, n = r.rsplit(":",1)
        if name == meta["trace"]:
            src.append(events[int(n.split("#")[0])-1])
        elif name == meta["log"]:
            external.append(log[int(n)-1][9:])
        else:
            require(name.startswith("client/lobotomy_ctl/") and ".." not in name and
                    (ROOT/name).is_file() and re.fullmatch(r"\d+[-,\d]*",n), (ref,r))
    require(bool(s["why_source"]) == (s["why"] != MISSING), (ref,"无理由标记"))
    messages = [e["m"] for e in src if e["k"] == "text"]
    require(all(m in messages for m in external), (ref,".log 原文"))
    facts = s["facts"]
    if "detail" in facts:
        require(facts["detail"] in messages, (ref,"决策原文"))
    for e in src:
        if e["k"] == "rule":
            require((e["rule"],e["c"],e["p"],e["facts"]) == (s["rule"],s["cmd"],s["params"],facts), ref)
        if e["k"] == "rejects":
            same = [z for z in e["items"] if z[0] in s["actor_ids"]]
            require((same,e["n"],e["t"],e["a"]) ==
                    (facts["rejected_same_agent"],facts["rejected_count"],s["t"],s["a"]), ref)
    if s["rule"] not in ("pick_work","melt_pick"):
        return
    chosen = [e for e in src if e["k"] in ("work","melt_pick")]
    require(len(chosen)==1,(ref,"选人证据"))
    e = chosen[0]
    pick = e.get("pick") or e
    require((pick["agent"],e["creature"],pick["work"],e["a"]) ==
            (s["actor_ids"][0],s["room"],s["work"],s["a"]), (ref,"派工对象"))
    if e.get("name"):
        require(e["name"] == s["target"], (ref,"房间名称"))
    if e["k"] == "work":
        ev = e.get("ev") or {}
        require(e["t"] == s["t"] and e["p"] == facts["p"] and
                all(ev.get(k)==facts[k] for k in ("cubes","death","panic","drop","exp")), (ref,"概率与经验"))
        if e["p"] is not None and ev.get("cubes") is not None:
            require(abs(facts["expected_boxes"]-e["p"]*ev["cubes"]) < 1e-6, (ref,"预计箱数"))
    else:
        require(all(v == e.get(k, pick.get(k)) for k,v in facts.items() if k!="p"), (ref,"熔毁"))
        if "p" in facts:
            p = pick.get("p")
            if p is None:
                p = next(z[2][-1] for z in e["top"] if z[:2] == [pick["agent"],pick["work"]])
            require(facts["p"] == p,(ref,"熔毁概率"))


def check_steps(meta, events, log, steps, sheet):
    names, rooms, gear, candidates = lookup(events)
    used = set()
    for entry, s, cell in zip(replies(events), steps, sheet, strict=True):
        line, j, x, p, status = entry
        e, cmd = events[line-1], x.get("c", x["k"] if "k" in x else None)
        ref = f"{meta['trace']}:{line}" + (f"#{j}" if j else "")
        require((s["line"],s["sub"],s["ref"],s["cmd"],s["params"],s["status"],s["error"],s["reply"]) ==
                (line,j,ref,cmd,p,status,x.get("e"),x.get("r")), (ref,"命令与回执"))
        require(all(s[k]==e.get(k) for k in ("w","t","a")) and s["game"] in (None,s["t"])
                and abs(s["offset"]-(e["w"]-meta["wall_origin"]))<.00051, (ref,"时钟"))
        if meta["mode"] == "录像":
            require(s["at"]==s["offset"], (ref,"墙钟归片"))
        require((cell["序号"],cell["命令出处"],cell["员工"],cell["对象"],cell["理由"],cell["回执"],cell["视频时间"]) ==
                (s["id"],ref,"、".join(s["actors"]),s["target"],s["why"],status,stamp(s["at"])), (ref,"CSV"))
        ids = p.get("agents") or ([p["agent"]] if "agent" in p else [])
        if cmd == "agent.hire":
            ids = [a["id"] for a in (x.get("r") or {}).get("hired",[])]
        if cmd == "bullet.fire" and p.get("kind","agent")=="agent":
            ids = [p["target"]]
        if cmd != "equip.unset":
            require(ids == s["actor_ids"], (ref,"员工编号"))
        for aid,name in zip(s["actor_ids"],s["actors"],strict=True):
            require(name in names[aid] or name==f"员工#{aid}", (ref,aid,name))
        job = p.get("work")
        if cmd == "agent.work":
            r = x.get("r") or {}
            actual = {1:"R",2:"W",3:"B",4:"P"}.get(r.get("skill"))
            require((s["button"],s["actual_work"])==(job,actual),(ref,"按钮与回执"))
            job = actual or (None if r.get("special") else job)
        require((p.get("creature"),job,WORK.get(job,job)) ==
                (s["room"],s["work"],s["job"]), (ref,"房间或工种"))
        if s["room"] is not None and rooms[s["room"]]:
            require(any(s["target"] == n or s["target"].startswith(n+"·") for n in rooms[s["room"]]), (ref,"房间名称"))
        if cmd == "agent.move":
            require(s["target"]==p["passage"], (ref,"移动目的地"))
        if cmd == "agent.suppress":
            require(s["target"].endswith("#"+str(p["target"])), (ref,"镇压目标"))
            typ = s["hostile"]["ordealType"]
            if typ:
                require(s["target"]==f"{MONSTER.get(typ,typ)}#{p['target']}",ref)
        if cmd == "equip.set" and gear[p["equipment"]]:
            require(any(n and s["target"].endswith(n) for n in gear[p["equipment"]]),(ref,"装备名"))
        if cmd == "extract.choose" and status == "受理" and candidates[x["r"]]:
            require(s["target"] in candidates[x["r"]],(ref,"抽取对象"))
        if "sefira" in p:
            require(s["target"]==DEPT.get(p["sefira"],p["sefira"]), (ref,"部门"))
        check_reason(s, events, log, meta)
        last = line
        for key in ("start","finish"):
            if key in s:
                u = s[key]
                raw = events[u["line"]-1]
                require(status=="受理" and last < u["line"] and u["line"] not in used and
                        (raw["ev"],raw["agent"],raw["creature"],raw["a"]) ==
                        ("work_start" if key=="start" else "work_end",ids[0],s["room"],s["a"]) and
                        all(raw.get(k)==u.get(k) for k in ("skill","success","max","feeling","w","t") if k in u),
                        (ref,key))
                used.add(u["line"])
                last = u["line"]
    return names,rooms


def seconds(value):
    h,m,s = value.split(":")
    return round(int(h)*3600+int(m)*60+float(s),2)


def check_ass(folder, voice, recording_end):
    """核对实际写出的 ASS 文字框（字号上界，ASCII 按比例）和底部口播，不计背景色块。"""
    sizes, active, tracks = {}, [], []
    for line in (folder/"side.ass").read_text("utf-8-sig").splitlines():
        if line.startswith("Style: "):
            name, _, size, *_ = line[7:].split(",")
            sizes[name] = int(size)
        if line.startswith("Dialogue: ") and r"\p1" not in line:
            _, a, b, style, *rest = line.split(",",9)
            tags, text = rest[-1].split("}",1)
            align,x,y = map(int,re.search(r"\\an(\d)\\pos\((\d+),(\d+)\)",tags).groups())
            size = sizes[style]
            # 以整方块估中文字宽，半角数字与空格按保守上界算。
            width = size*sum(.38 if c==" " else .68 if c in "0123456789.:%/" else 1 for c in text)
            x0 = x - width * ((align-1)%3)/2
            x1 = x0 + width
            y0, y1 = y-size*.58, y+size*.58
            require(0<=x0<x1<=1920 and 0<=y0<y1<=1080 and (
                    x0>=1600 or y1<=90 or y0>=990 or seconds(a)>=recording_end), (text,x0,x1,y0,y1))
            active.append((seconds(a),seconds(b),x0,y0,x1,y1,text))
            if style=="Voice":
                tracks.append((seconds(a),seconds(b),text))
    windows = []
    for a,b,x,y,r,t,s in sorted(active):
        windows = [u for u in windows if u[0]>a]
        for _,l,v,w,h,k in windows:
            require(x>=w or y>=h or r<=l or t<=v,(a,s,k,"字幕相交"))
        windows.append((b,x,y,r,t,s))
    for v in voice:
        lines = [u for u in tracks if v["start"]<=u[0]<v["end"]]
        require(lines and lines[0][0]==v["start"] and lines[-1][1]==v["end"] and
                "".join(u[2] for u in lines)==escape(v["text"]), (v["cue"],"配音与字幕"))
    require("".join(t[2] for t in tracks)=="".join(escape(v["text"]) for v in voice), "口播漏行或多行")


def check_materials(folder, meta, events, steps, people, concepts):
    def read(name):
        return [r for _,r in read_rows(folder/(name+".jsonl"))]
    cards,voice,notes,shots = map(read,("cards","voice","firsts","camera"))
    require(len(cards)==meta["cards"] and meta["voice"]==len(voice)==len(shots), "页数/段数")
    require(not (meta["outside"] or meta["unplaced"] or read("unplaced")), "片外或未排入的操作")
    require(not meta["unknown"] and not meta["notes"], "出现未识别命令或 trace 缺口，请核对 summary")
    ids = {s["id"]:s for s in steps}
    require(len(ids)==len(steps)==meta["steps"] and Counter(sid for c in cards for sid in c["steps"])==Counter(ids.keys()),
            "字幕覆盖")
    for track in (cards, voice, notes):
        end = 0
        for c in sorted(track,key=lambda t:t["start"]):
            require(end<=c["start"]<c["end"]<=meta["duration"], (c["start"],"时间窗冲突"))
            end = c["end"]
    for c in cards:
        cost = glyphs(c["title"]+"".join(c["detail"])+c["reason"]+c["status"])+3
        require(cost <= CPS*(c["end"]-c["start"])+.001 and len(c["detail"])<=4, (c["start"],"侧栏读速"))
        if c["steps"]:
            times = [ids[sid]["at"] for sid in c["steps"]]
            require((min(times), max(times)) == (c["event"],c["last"]) and max(times)<=c["start"],c["steps"])
            require(c["denied"]==sum(ids[sid]["status"]=="拒绝" for sid in c["steps"]),c["steps"])
        else:
            f = ids[c["result_of"]]["finish"]
            require(f["at"]<=c["start"] and c["reason"]==f"成功 {f['success']} / {f['max']} 箱",c["result_of"])
    for v,shot in zip(voice,shots,strict=True):
        require(speech_seconds(v["text"])<=v["hold"] and v["hold"]==round(v["end"]-v["start"],2)
                and all(shot[k]==v[k] for k in shot) and v["source"],(v["cue"],"时长和镜头"))
        for obj in v["targets"]:
            require(obj["label"] in people[int(obj["kind"]=="room")][obj["id"]], (v["cue"],obj))
        for key,expected in v["checks"].items():
            token,*path = key.split(".")
            val = events[int(token[1:])-1] if token.startswith("L") else ids[token]
            for field in path:
                val = val[int(field)] if isinstance(val,list) else val[field]
            require(expected==val,(v["cue"],key))
        for key in v["intro"]:
            require(key not in concepts,(v["cue"],key,"重复介绍"))
            concepts.add(key)
    for n in notes:
        require(n["concept"] not in concepts and n["first"]<=n["start"] and not any(
            v["targets"] and n["start"]<v["end"] and n["end"]>v["start"] for v in voice), n["concept"])
        concepts.add(n["concept"])
    check_ass(folder, voice, meta.get("recording_duration",meta["duration"]))


def check_day(play, folder, concepts):
    meta = read_json(folder/"summary.json")
    events = [e for _,e in read_rows(play/meta["trace"])]
    log = (play/meta["log"]).read_text("utf-8-sig").splitlines()
    steps = [s for _,s in read_rows(folder/"steps.jsonl")]
    with (folder/"steps.csv").open(encoding="utf-8-sig",newline="") as f:
        people = check_steps(meta,events,log,steps,csv.DictReader(f))
    check_materials(folder,meta,events,steps,people,concepts)
    print(f"第{meta['day']}天　{len(steps)}条，{meta['cards']}页，{meta['voice']}段，通过")
    return [(meta["day"],s) for s in steps]


def choose(pool, count):
    """先在不同天和动作间轮换，层内不放回抽取，避免反复抽到同一条弹窗。"""
    rng = random.Random(SEED)
    strata = defaultdict(list)
    for d,s in pool:
        strata[d,s["action"]].append((d,s))
    keys = sorted(strata)
    rng.shuffle(keys)
    keys.sort(key=lambda k:k[1] in UI)
    selected = []
    require(0<count<=len(pool),"抽样数超过总数")
    for group in strata.values():
        rng.shuffle(group)
    while len(selected)<count:
        for key in keys:
            if strata[key]:
                selected.append(strata[key].pop())
                if len(selected)==count:
                    break
    return sorted(selected,key=lambda x:(x[0],x[1]["id"]))


def brief(s):
    actors = s["actors"]
    name = (actors[0]+f"等{len(actors)}人" if len(actors)>2 else "、".join(actors))
    target = s["target"]
    why = []
    for r in s["why_source"]:
        path, page = r.rsplit(":",1)
        if ".trace." in path:
            why.append("L"+page)
        elif path.endswith(".log"):
            why.append("日志"+page)
    if not why and s["why_source"]:
        why.append(s["why_source"][0].split("/")[-1])
    if s["cmd"] == "agent.work" and s["facts"].get("p") is not None:
        why.insert(0,f"{s['facts']['p']:.1%}")
    descr = " ".join(t for t in (s["action"],name,target,s["job"]) if t)
    return descr.replace("|","／"), " ".join(why) or MISSING


def audit(play, folders, audit=None, count=40):
    pool,seen = [],set()
    for folder in folders:
        pool.extend(check_day(play,folder,seen))
    if audit:
        lines = ["|天 / 步骤|trace 行与子序号|Unix 秒|游戏秒|内容|回执|依据|差异|",
                 "|---|---|---:|---:|---|---|---|---|"]
        for d,s in choose(pool,count):
            descr,why = brief(s)
            ref = s["ref"].split(":")[-1]
            game = s["game"] if s["game"] is not None else "—"
            lines.append(f"|{d} / {s['id']}|{ref}|{s['w']}|{game}|{descr}|{s['status']}|{why}|0|")
        audit.write_text("\n".join(lines)+"\n",encoding="utf8")
        print(f"种子 {SEED}，逐项复核表 {count} 条　{audit}")
    print(f"共 {len(pool)} 条记录，{len(seen)} 次首次说明，无差异")
