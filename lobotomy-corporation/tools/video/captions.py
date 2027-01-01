"""1920×1080。游戏矩形 [0,1600) × [90,990) 内不画任何文字。"""
from __future__ import annotations

import math
import re
from collections import Counter

from .common import MISSING, ass_time, glyphs, stamp

CPS = 7
POINTERS = ('64C9FA','C1E379','F5A98F','AFA0FC')
SHORT = {"关闭记忆库提示": "关提示", "跳过对白": "跳对白", "选择对白": "选对白", "分配部门": "调配",
         "撤回待命": "待命", "提取装备": "提取", "撤回休整": "休整", "确认结算": "结算", "移动镜头": "移镜"}

def compact(s, limit=11):
    return s if len(s) <= limit else s[:limit-1] + "…"


def short_reason(s):
    rule, cmd, why, facts = s["rule"], s["cmd"], s["why"], s["facts"]
    if why == MISSING:
        return "无记录"
    if cmd == "agent.work":
        if rule == "melt_pick":
            return "赶在熔毁倒计时前"
        if facts.get("p") is not None:
            return f"单箱成功率 {facts['p']:.1%}"
    if cmd == "agent.hire" and (m := re.search(r"目标 (\d+) 人", why)):
        return f"目标 {m[1]} 人"
    if cmd == "extract.choose" and rule == "score":
        return "按可选项评分"
    if cmd == "extract.reextract":
        return "重新筛选候选"
    if cmd == "day.end":
        if (m := re.search(r"cap (\d+)", why)):
            return f"能源达标，已到{m[1]}级上限"
        if "练级日" in why:
            return "能源达标，训练时间到"
    if cmd == "workday_end" and "达到通关条件" in why:
        return "已达通关条件"
    if rule == "PREHIDE":
        return "防正午考验，先撤"
    if rule == "Fixers.pick":
        return "按威胁顺序和输出选人"
    if rule == "Claw.step":
        return "按输出和承伤选人"
    if rule == "FIXER-PRAY":
        return "预计对方祈祷，停手"
    if rule == "resist_r":
        return "优先保护低血量员工"
    if "LOB 加属性" in why:
        return "用剩余预算提升属性"
    if "雇人" in why:
        return "按人数目标补员"
    return why if len(why) <= 21 and not re.search(r"[A-Za-z]{4}", why) else "详见步骤表"


def describe(group):
    s = group[0]
    n = len(group)
    counts = Counter(x["action"] for x in group)
    denied = sum(x["status"] == "拒绝" for x in group)
    status = (s["status"] if len(set(x["status"] for x in group)) == 1 else
              f"{denied} 条被拒" if denied else "含部分受理" if any(x["status"] == "部分受理" for x in group) else "有回执")
    if s["status"] == "拒绝" and n == 1:
        status = "未获准"
    title = s["action"] if n == 1 else f"{SHORT.get(s['action'],s['action'])} × {n}"
    actors = list(dict.fromkeys(a for x in group for a in x["actors"]))
    who = "、".join(actors)
    if actors and len(who) > 10:
        who = f"{compact(actors[0],5)}等{len(actors)}人" if len(actors) > 1 else compact(actors[0], 10)
    targets = list(dict.fromkeys(x["target"] for x in group if x["target"]))
    obj = targets[0] if len(targets) == 1 else f"{len(targets)}个对象" if targets else ""
    detail = []
    if n == 1:
        if s["cmd"] == "agent.work" and s["job"]:
            title = f"派工 · {s['job']}"
        if s["cmd"] == "agent.hire" and actors:
            obj = f"招入{len(actors)}人"
        if s["cmd"] == "agent.move":
            obj = "原地" if s["action"] == "停手" else "前往收容室" if "@creature" in obj else obj
        if s["cmd"] == "agent.click":
            obj = f"连点{s['params'].get('n', 1)}次"
        if s["cmd"] == "agent.suppress":
            obj = obj.split("#")[0]
        detail = [v for v in (who, compact(obj, 11)) if v]
    elif len(counts) == 1:
        if s["action"] == "派工":
            obj = f"{len(set(x['room'] for x in group))}间收容室"
            kinds = Counter(x["job"] for x in group if x["job"])
            if len(kinds) <= 2:
                detail.append("、".join(f"{k}{v}" for k,v in kinds.items()))
        if s["action"] in ("躲避", "撤回休整", "停手", "移动", "分配部门", "升级", "换装"):
            obj = "" if len(targets) != 1 or "@" in obj else obj
        if s["action"] == "镇压":
            names = set(t.split("#")[0] for t in targets)
            obj = next(iter(names)) if len(names) == 1 else f"{len(targets)}个目标"
        if s["action"] in ("提取装备", "观察"):
            obj = f"{len(set(x['room'] for x in group))}间收容室"
        if who:
            detail.insert(0, who)
        if obj:
            detail.append(compact(obj))
    else:
        title = f"合计 {n} 条指令"
        pairs = [f"{SHORT.get(k,k)}{v}" for k,v in counts.items()]
        detail = []
        for pair in pairs:
            if detail and len(detail[-1]) + len(pair) < 11:
                detail[-1] += "  " + pair
            else:
                detail.append(pair)
        if len(detail) > 4:
            detail = detail[:3] + ["其余见步骤表"]
    why = list(dict.fromkeys(short_reason(x) for x in group))
    if len(why) == 1:
        note = why[0]
    else:
        labels = []
        if any(x["rule"] == "melt_pick" for x in group):
            labels.append("处理熔毁")
        if any(x["rule"] == "pick_work" for x in group):
            labels.append("按成功率和风险筛选")
        if "镇压" in counts and any(x["action"] == "镇压" and x["why"] != MISSING for x in group):
            labels.append("分队迎击")
        if "躲避" in counts:
            labels.append("避开威胁")
        if "撤回休整" in counts:
            labels.append("回去休整")
        if "停手" in counts:
            labels.append("暂缓攻击")
        if "选择对白" in counts and "跳过对白" in counts:
            labels.append("跳过剧情，选第一项")
        if "招人" in counts:
            labels.append("按人数计划补员")
        if "升级" in counts:
            labels.append("用预算提升属性")
        if "抽取" in counts:
            labels.append("按候选评分筛选" if any(x["rule"] == "score" for x in group) else "筛选候选")
        if "收工" in counts or "自动收工" in counts:
            labels.insert(0, short_reason(next(x for x in group if x["action"] in {"收工","自动收工"})))
        if not labels:
            labels.extend([w for w in why if w != MISSING][:2])
        note = "、".join(labels[:2])
        if MISSING in why:
            note = labels[0] + "，部分无记录"
    if len(note) > 20:
        note = "分项理由见步骤表" if MISSING not in why else "部分理由无记录"
    return dict(title=title, detail=detail, reason=note, status=status, denied=denied)


def page(group, cursor):
    data = describe(group)
    start = max(cursor, math.ceil(group[-1]["at"] * 100) / 100)
    chars = glyphs("".join([data["title"], *data["detail"], data["reason"], data["status"]])) + 3
    end = round(start + max(2.8, math.ceil(chars * 100 / CPS) / 100), 2)
    return dict(start=start, end=end, event=group[0]["at"], last=group[-1]["at"],
                steps=[s["id"] for s in group], cost=round(chars, 2), **data)


def pack(steps, duration):
    """同类连发先合并。若排队超过 5 秒则尝试合并相邻页，绝不提前披露结果。"""
    groups = []
    for s in sorted((x for x in steps if x["in_video"]), key=lambda x: x["at"]):
        if (groups and s["action"] == groups[-1][0]["action"] and
                s["at"] - groups[-1][-1]["at"] <= 2.5 and s["at"] - groups[-1][0]["at"] <= 6):
            groups[-1].append(s)
        else:
            groups.append([s])
    stack = []
    for g in groups:
        while True:
            cue = page(g, stack[-1][1]["end"] if stack else 0)
            if stack and (cue["start"] - g[0]["at"] > 5 or cue["end"] > duration):
                prev = stack[-1][0]
                boundary = prev[-1]["game"] is None and g[0]["game"] is not None
                if not boundary and g[-1]["at"] - prev[0]["at"] <= 8:
                    g = stack.pop()[0] + g
                    continue
            stack.append((g, cue))
            break
    # 临近片尾绝不挤读速。保留完整步骤，明确列出需要片尾余量的页。
    return [c for _, c in stack if c["end"] <= duration], [c for _, c in stack if c["end"] > duration]


def outcomes(day, cards):
    """用空档补可核实的完工回执，避免把预计箱数当实得。"""
    open_at = 0
    blocks = [(c["start"], c["end"]) for c in cards]
    cues = []
    for s in day.steps:
        f = s.get("finish")
        if not f or not s["actors"] or f["at"] < open_at or f["at"] < 0 or f.get("success") is None:
            continue
        t = math.ceil(f["at"]*100)/100
        if t + 6 > day.meta["duration"] or any(a < t+6 and b > t for a,b in blocks):
            continue
        text = [compact(s["actors"][0], 10), compact(s["target"], 10)]
        result = f"成功 {f['success']} / {f['max']} 箱"
        cost = glyphs("工作结束" + "".join(text) + result + "实得") + 3
        if cost > 6*CPS:
            continue
        cues.append(dict(start=t, end=round(t+6,2), event=f["at"], last=f["at"], steps=[], result_of=s["id"],
                         title="工作结束", detail=text, reason=result, status="实得", denied=0, cost=round(cost, 2)))
        open_at = t + 6
    return sorted(cards + cues, key=lambda c: c["start"])


def escape(s):
    return str(s).replace("\\", "＼").replace("{","｛").replace("}","｝").replace("\r","").replace("\n",r"\N")


def lines(s, n=10):
    """按中文全角数换行，避免把百分号、小数点和计量单位拆开。"""
    out, current, width = [], "", 0
    for token in re.findall(r"\d+(?:\.\d+)?(?:%|箱|人|级|秒)?|.", s):
        cost = sum(.62 if c.isascii() else 1 for c in token)
        if current and width + cost > n and token not in "。，、”":
            out.append(current.rstrip())
            current, width = "", 0
        if token.strip() or current:
            current += token
            width += cost
    return out + ([current] if current else [])


class ASS:
    def __init__(self):
        self.events = []

    def add(self, start, end, layer, x, y, text, style="Body", align=7, raw=False, name=""):
        if round(end*100) <= round(start*100):
            return
        pos = rf"{{\an{align}\pos({int(x)},{int(y)})\q2}}"
        self.events.append(f"Dialogue: {layer},{ass_time(start)},{ass_time(end)},{style},{name},0,0,0,,{pos}"
                           + (text if raw else escape(text)))

    def box(self, start, end, x, y, width, height, color, layer=0, name=""):
        self.add(start, end, layer, x, y,
                 rf"{{\p1\1c&H{color}&}}m 0 0 l {width} 0 {width} {height} 0 {height}{{\p0}}", raw=True, name=name)

    def render(self):
        out = ["[Script Info]", "ScriptType: v4.00+", "PlayResX: 1920", "PlayResY: 1080", "WrapStyle: 2",
               "ScaledBorderAndShadow: yes", "YCbCr Matrix: TV.709", "", "[V4+ Styles]",
               "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
               "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
               "Alignment, MarginL, MarginR, MarginV, Encoding"]
        styles = [
            ("Body", 26, "F4F6F7", 0), ("Title", 30, "FAFAFA", -1), ("Gold", 25, "64C9FA", -1),
            ("Hint", 22, "C4B6A6", 0), ("Mint", 22, "C1E379", -1), ("Red", 23, "8A99FA", -1),
            ("Voice", 33, "F7F8FA", -1)]
        for age, alpha in enumerate(("00", "32", "58")):
            for label, size, color, bold in [
                ("Clock", 20, "CCD1DB", 0), ("Accepted", 20, "C1E379", -1), ("Denied", 20, "8A99FA", -1),
                ("Action", 26, "FAFAFA", -1), ("Detail", 22, "F4F6F7", 0), ("Reason", 22, "84D3F9", 0),
                ("DenseAction", 21, "FAFAFA", -1), ("DenseDetail", 19, "F4F6F7", 0),
                ("DenseReason", 19, "84D3F9", 0),
                ("SmallAction", 18, "FAFAFA", -1), ("SmallDetail", 17, "F4F6F7", 0),
                ("SmallReason", 17, "84D3F9", 0)]:
                styles.append((label+str(age), size, alpha+color, bold))
        for name, size, color, bold in styles:
            out.append(f"Style: {name},Microsoft YaHei,{size},&H{color.zfill(8)},&H00FFFFFF,&H00000000,&H00000000,"
                       f"{bold},0,0,0,100,100,0,0,1,0,0,7,0,0,0,1")
        out += ["", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
        return "\n".join(out + self.events) + "\n"


def split_voice(text, n=39):
    pieces, tail = [], ""
    for phrase in re.findall(r"[^，。？！、；]*[，。？！、；]|[^，。？！、；]+$", text):
        if len(tail + phrase) > n and tail:
            pieces.append(tail)
            tail = ""
        tail += phrase
        while len(tail) > n:
            pieces.append(tail[:n])
            tail = tail[n:]
    return pieces + ([tail] if tail else [])


def history(a, day, cards, voice):
    """一条占 200 像素，保留到第三条新记录抵达。口播只改变底色，不挤占文字。"""
    steps = {s["id"]: s for s in day.steps}
    for i, newest in enumerate(cards):
        u = newest["start"]
        v = cards[i+1]["start"] if i+1 < len(cards) else day.meta["duration"]
        visible = cards[max(0,i-2):i+1][::-1]
        # 口播可能正在回顾旧指令，也可能只引用了开工、完工的事件行。
        # 同时提到几条时，优先点亮最新的匹配项，绝不提前显示未发生的结果。
        for cue in voice:
            start, stop = max(u, cue["start"]), min(v, cue["end"])
            if start >= stop:
                continue
            for age, card in enumerate(visible):
                if "result_of" in card:
                    matched = steps[card["result_of"]]["finish"]["line"] in cue["source"]
                else:
                    matched = any(s in cue["steps"] or any(
                        steps[s].get(k, {}).get("line") in cue["source"] for k in ("start", "finish")
                    ) for s in card["steps"])
                if matched:
                    y = 100 + age*200
                    name = "Focus-" + cue["cue"]
                    a.box(start,stop,1612,y,296,188,"273139",1,name)
                    a.box(start,stop,1612,y,5,188,"64C9FA",1,name)
                    break
        for age, card in enumerate(visible):
            draw_entry(a, u, v, age, card)


def draw_entry(a, u, v, age, card):
    top = 94 + age*200
    if age:
        a.box(u,v,1626,top,268,1,"493B32")
    detail = card["detail"]
    reason = card["reason"]
    if len(reason) > 12 and "，" in reason:
        left, right = reason.rsplit("，",1)
        why = [left+"，", right] if len(left) <= 11 and len(right) <= 12 else lines(reason,12)
    else:
        why = lines(reason,12)
    # 固定上限为四行明细、两行依据，密集组也不省略原因。
    n = len(detail)+len(why)
    if n > 6:
        raise ValueError(f"操作栏最多六行明细和依据：{card['title']}")
    dense, clock, title, y, step = {
        6: ("Small",18,45,69,23),
        5: ("Dense",21,50,78,26),
        4: ("",21,56,90,30),
    }.get(n, ("",21,56,94,33))
    def label(x, y, text, style, align=4):
        a.add(u,v,2,x,top+y,text,style+str(age),align)
    label(1628,clock,stamp(card["event"],0),"Clock")
    label(1892,clock,card["status"],"Denied" if card["denied"] else "Accepted",6)
    label(1628,title,card["title"],dense+"Action")
    # 即使明细很少，依据也紧跟操作，不与下一条的时间混在一起。
    for part in detail:
        label(1628,y,part,dense+"Detail")
        y += step
    for part in why:
        label(1628,y,part,dense+"Reason")
        y += step


def subtitle(day, cards, voice, notes=(), marked=()):
    a = ASS()
    d, end = day.meta["day"], day.meta["duration"]
    a.box(0,end,1600,0,320,1080,"261E17")
    a.box(0,end,1600,0,3,1080,"40342D")
    a.box(0,end,28,27,5,35,"64C9FA")
    a.add(0,end,1,52,44,f"第 {d} 天","Title",4)
    a.add(0,end,1,235,44,day.meta["title"],"Body",4)
    a.add(0,end,1,1560,44,"排练时间轴" if day.meta["mode"] == "排练" else "原速记录","Hint",6)
    a.add(0,end,1,1625,44,"操作记录","Gold",4)
    a.box(0,end,1625,90,270,2,"544138")
    a.box(0,end,1625,695,270,2,"544138")
    a.add(0,end,1,1626,1035,"脑叶公司  /  工作日志","Hint",4)
    if day.meta.get("tail"):
        start = math.ceil(day.meta["recording_duration"]*100)/100
        result = day.meta["slate"]
        a.add(start,end,1,800,475,f"第 {d} 天  /  工作记录","Gold",5)
        if result and all(result.get(k) is not None for k in ("energy","energyNeed","agentsAlive","agentsTotal")):
            a.add(start,end,1,800,540,f"能源   {result['energy']} / {result['energyNeed']}","Title",5)
            a.add(start,end,1,800,598,f"员工存活   {result['agentsAlive']} / {result['agentsTotal']}","Body",5)
    history(a, day, cards, voice)
    for v in voice:
        start, stop = v["start"], v["end"]
        pieces = split_voice(v["text"])
        weight = sum(map(glyphs, pieces))
        t = start
        for i, piece in enumerate(pieces):
            t2 = stop if i == len(pieces)-1 else round(t + (stop-start)*glyphs(piece)/weight, 2)
            a.add(t,t2,3,800,1034,piece,"Voice",5)
            t = t2
        if v["targets"]:
            a.add(start,stop,2,1626,750,"正在讲解","Mint",4)
            for j, obj in enumerate(v["targets"][:4]):
                if (v["cue"], j) in marked:
                    a.box(start,stop,1625,799+42*j,6,16,POINTERS[j],2)
                a.add(start,stop,2,1640,807+42*j,compact(obj["label"],10),"Body",4)
    for note in notes:
        a.add(note["start"],note["end"],2,1626,750,"初次出现","Mint",4)
        for j, part in enumerate(lines(note["text"])):
            a.add(note["start"],note["end"],2,1626,807+42*j,part,"Body",4)
    return a.render()
