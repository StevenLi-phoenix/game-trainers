"""只认日志中的参数、同一轮候选，或能唯一定位的源码规则。不从结果倒推动机。"""
from __future__ import annotations

import re
from collections import defaultdict, deque
from pathlib import Path

from .common import MISSING

PLAY = "client/lobotomy_ctl/play/"
WORKDAY = PLAY + "workday.py:"
PREP = PLAY + "prepare.py:"
STORY = PLAY + "story.py:"
KETHER = PLAY + "kether.py:"

# 唯一发令点。描述的是程序所走的分支，不保证操作成功，也不暗示还有未记录的比较。
FIXED = {
    "story.skipall": ("对白阶段跳过剧情", STORY+"521-523"),
    "story.dismiss": ("关闭剧情提示", STORY+"529-531"),
    "prepare.checkpoint_close": ("部署前关闭记忆库提示", PREP+"609-610"),
    "prepare.boss_tutorial_end": ("关闭核心教程", PREP+"606-608"),
    "ego.extract": ("按先护甲后武器的顺序申请", PREP+"618-632"),
    "creature.observe": ("按观察计划解锁资料", PREP+"670-695"),
    "agent.click": ("尝试唤醒失控员工", WORKDAY+"1820-1823"),
    "day.start": ("完成部署后申请开工", PREP+"1204-1217"),
    "result.next": ("结算后进入下一阶段", PLAY+"__main__.py:190"),
}
RULES = {
    "stations.free": "腾出防守位置", "stations.black": "就近应付黑色收尾人",
    "assign.fixed": "按指定部门安排", "assign.min": "补给有空位且人数最少的部门",
    "assign.balance": "从人多的部门调人补缺", "fixer.laser": "预计扛不住红色激光",
    "fixer.cover": "掩护同走廊撤退", "fixer.wave": "多人精神下降，保护精神偏低者",
    "fixer.weak_guard": "估计难扛下次攻击", "claw.hide": "防爪的大范围攻击",
    "claw.hold": "这轮估计打不完，先停手", "claw.attack": "按输出和承伤筛选，分批出击",
    "wake_panic": "试图制止恐慌", "dusk.heal": "战前生命不足四分之三",
}
MOVES = {
    "PREHIDE": "正午考验可能到来，提前避开主厅", "EVAC": "避开紫色正午的落点",
    "HIDE": "避开场上威胁", "FIXER-REST": "撤回休整", "FIXER-OUT": "退出收尾人战斗",
    "FIXER-PRAY": "预计白色收尾人祈祷，原地停手", "FIXER-HIDE": "躲避收尾人",
    "FIRE-OUT": "避开危险走廊", "CLAW-OUT": "未进这轮攻击队，离开战场",
    "CLAW-HIDE": "避开封锁区域", "CLAW-ULT-HIDE": "躲避爪的大范围攻击",
    "PRE-DUSK-HEAL": "大战前回去恢复", "MELT-REDIRECT": "先去收容室，避免绕路",
    "KEEPER": "回岗准备处理熔毁", "DUSK-RETREAT": "黄昏战中撤回",
    "DUSK-HEAL": "黄昏战中休整", "DUSK-HIDE": "躲避黄昏考验", "PREPOS": "提前到房间等候",
    "EVADE-HIDE": "避开收尾人", "MIDNIGHT-HIDE": "躲避午夜考验", "DRAIN-SHELTER": "回主厅恢复精神",
    "BURST-GO": "提前进房，准备同时开工", "BURST-CLEAR": "集体开工前离开主厅",
    "BIRD-EVAC": "离开大鸟所在部门", "BLACK-HOLD": "应对黑色收尾人，暂缓出击",
    "FIXER-RABBIT-EVAC": "撤出待封锁的部门",
}
BULLETS = {"hp": ("RECOVER_HP", "生命低于治疗线", "2748-2754"),
           "mental": ("RECOVER_MENTAL", "精神低于治疗线", "2743-2747"),
           "resist_w": ("RESIST_W", "精神偏低，预防白伤", "2730-2738"),
           "resist_r": ("RESIST_R", "大敌出现，优先保护低血量员工", "2776-2783")}


def log_lines(path, evs):
    """逐字比对原始 .log。重复消息按出现顺序消耗，绝不用近似时间猜来源。"""
    lines = defaultdict(deque)
    for n, line in enumerate(Path(path).read_text("utf-8-sig").splitlines(), 1):
        if re.match(r"^\d\d:\d\d:\d\d ", line):
            lines[line[9:]].append(n)
    last = 0
    for e in evs:
        if e["k"] == "text":
            group = lines.get(e["m"])
            while group and group[0] <= last:
                group.popleft()
            if group:
                last = group.popleft()
                e["log"] = f"{Path(path).name}:{last}"


def justification(text=MISSING, *sources, rule=None, **facts):
    refs = []
    for src in sources:
        if isinstance(src, str):
            refs.append(src)
        elif src:
            refs.append(src["ref"])
            if src.get("log"):
                refs.append(src["log"])
    return dict(why=text, why_source=list(dict.fromkeys(refs)), rule=rule, facts=facts)


def recorded_rule(e):
    key, facts = e["rule"], e.get("facts", {})
    title = RULES.get(key, key)
    if key == "plan_equip":
        if facts["fixed"]:
            title = "按指定装备分配"
        elif facts["kind"] == "WEAPON":
            title = "优先估计输出高的武器" if facts["by_dps"] else "先比等级，同级比输出"
        else:
            title = "同级优先抵抗白伤" if facts["w_first"] else "优先适配的高等级护甲"
    return justification(title, e, PLAY + e["source"], rule=key, **facts)


def work_reason(e, rejects=None, text=None):
    if e["k"] == "work":
        p, ev = e.get("p"), e.get("ev") or {}
        estimates = {k: ev.get(k) for k in ("exp", "death", "panic", "drop", "cubes")}
        estimates["p"] = p
        parts = []
        if p is not None:
            parts.append(f"单箱成功率{p:.1%}")
            if ev.get("cubes") is not None:
                estimates["expected_boxes"] = round(p*ev["cubes"], 6)
                parts.append(f"预计{estimates['expected_boxes']:g}箱")
        for k, desc in (("death", "死亡"), ("panic", "恐慌"), ("drop", "计数下降")):
            if estimates[k] is not None:
                parts.append(f"{desc}{estimates[k]:.2%}")
        if ev.get("exp") is not None:
            parts.append(f"预计经验{ev['exp']:.2f}")
        # 拒绝清单只代表该批候选，旧版仅记前 80 条。保留总数和出处，不把它说成唯一胜因。
        if rejects:
            estimates.update(reject_line=rejects["line"], rejected_count=rejects["n"],
                             rejected_same_agent=[x for x in rejects["items"] if x[0] == e["agent"]])
        return justification("，".join(parts) or "按派工候选排序", e, text, rejects,
                             WORKDAY+"195-233,2104-2122", PLAY+"workvalue.py:199-249",
                             rule="pick_work", **estimates)
    if e["k"] == "melt_pick":
        pick = e.get("pick") or {}
        selected = next((x[2] for x in e.get("top", []) if x[:2] == [e.get("agent"), e.get("work")]), None)
        details = {k: e[k] for k in ("left", "top", "skipped", "pick", "fallback", "mode") if k in e}
        details.update({k: pick[k] for k in ("p", "death", "panic", "escape", "loss") if k in pick})
        body = "处理熔毁"
        if e.get("left") is not None:
            body += f"，还剩{e['left']:g}秒"
        if e.get("mode") == "min_escape":
            body += "，按预计损失选择"
        elif e.get("fallback"):
            body += "，采用备用人选"
        elif selected and isinstance(selected[-1], (float, int)):
            details["p"] = selected[-1]
        if details.get("p") is not None:
            body += f"，单箱成功率{details['p']:.1%}"
        return justification(body, e, text, "client/lobotomy_ctl/realtime.py:350-412", rule="melt_pick",
                             **details)
    return justification()


def match_text(group, pattern):
    return next((e for e in reversed(group) if e["k"] == "text" and re.search(pattern, e["m"])), None)


def reason(cmd, args, reply, group, before, after, end, target):
    """before/after 是相邻操作附近的记录；战斗只用本决策批里的 group。"""
    explicit = next((e for e in reversed(group) if e["k"] == "rule" and e["c"] == cmd and e["p"] == args), None)
    if explicit:
        return recorded_rule(explicit)
    if args.get("reason"):
        return justification(str(args["reason"]), reply, rule="reason")
    if cmd in FIXED:
        text, loc = FIXED[cmd]
        return justification(text, loc, rule=cmd)
    if cmd == "story.choose":
        e = match_text(before, rf"^story choice .* -> {args.get('index')}$")
        if e:
            return justification("剧情固定选第一项" if args.get("index") == 0 else "按选项序号选择", e, STORY+"524-528")
    if cmd == "extract.choose":
        index = args.get("index")
        picked = match_text(after[:4], rf"-> 选 \[{index}\] ")
        if picked:
            method = re.search("（([^（）]*)）$", picked["m"])
            how = method[1] if method else ""
            candidate = match_text(before, rf"^SAY +\[{index}\] .* score ")
            details = candidate["m"].strip() if candidate else ""
            score = re.search(r"score (-?\d+)", details)
            why = {"score": "在可选项中按评分选取", "fallback": "按预计损失兜底", "override": "手动指定"}.get(how)
            if why:
                return justification(why + (f"，评分{score[1]}" if score else ""),
                                     picked, candidate, STORY+"418-459", rule=how, candidate=details)
    if cmd == "extract.reextract":
        e = match_text(after[:4], "已.*重抽")
        if e:
            return justification(e["m"].removeprefix("SAY").strip(), e, STORY+"413-439")
    if cmd == "expand.choose":
        e = match_text(before, rf"planExpand={re.escape(args.get('sefira',''))}$")
        if e:
            return justification("按当天扩建计划", e, STORY+"464-480")
    if cmd == "expand.skip" and (e := match_text(after[:4], "无可扩建")):
        return justification("没有可扩建的部门", e, STORY+"479-488")
    if cmd == "agent.hire":
        e = match_text(after[:5], rf"雇人 {args.get('count',1)}（目标")
        if e:
            return justification(e["m"].split("（", 1)[1].rstrip("）"), e, PREP+"837-850")
    if cmd == "agent.upgrade":
        aid = args.get("agent")
        for stat in "RWBP":
            if stat not in args:
                continue
            v = args[stat]
            e = next((x for x in after if x["k"] == "text" and re.search(
                rf"LOB 加属性.*(?<!\d){aid}:{stat}→{v}(?!\d)|newbie {aid} {stat}->{v}(?!\d)|补级.*员工 {aid} {stat}→{v}(?!\d)", x["m"])), None)
            if e:
                return justification(e["m"].removeprefix("SAY").strip().split("：")[0], e, PREP+"815-872")
    if cmd == "agent.assign" and args.get("sefira"):
        aid, dept = args["agent"], args["sefira"]
        if (e := match_text(after[:3], rf"调动：员工 {aid} .*→{dept}$")):
            return justification("从人多的部门调人补缺", e, PREP+"1078-1092")
        if (e := match_text(after, rf"打黑最强.*(?<!\d){aid}→{dept[:3]}")):
            return justification("就近防黑色收尾人", e, PREP+"906-916")
    if cmd == "agent.move":
        aid, dest = args.get("agent"), str(args.get("passage", ""))
        for e in reversed(group):
            if e["k"] != "text":
                continue
            m = re.match(rf"^([A-Z0-9_-]+) a{aid}\b", e["m"])
            if m and m[1] in MOVES and (m[1] == "FIXER-PRAY" or e["m"].endswith(f"-> {dest}")):
                return justification(MOVES[m[1]], e, rule=m[1], detail=e["m"])
    if cmd == "bullet.fire":
        for k, (typ, msg, lines) in BULLETS.items():
            if typ != args.get("type"):
                continue
            e = match_text(group, rf"^BULLET {k}(?: \(spore\))? -> a{args.get('target')}\b")
            if e:
                if "(spore)" in e["m"]:
                    msg, lines = "防护孢子伤害", "2715-2721"
                return justification(msg, e, WORKDAY+lines, rule=k, detail=e["m"])
    if cmd == "agent.suppress":
        ids = str(args.get("agents", [args.get("agent")]))
        n = args.get("target")
        for e in reversed(group):
            if e["k"] != "text" or f"#{n} " not in e["m"]:
                continue
            if e["m"].startswith("FIXER ") and f"<- {ids} " in e["m"]:
                return justification("按收尾人优先顺序和队伍输出派人", e, KETHER+"1068-1118",
                                     rule="Fixers.pick", detail=e["m"])
            if f"FIGHT {ids} -> " in e["m"]:
                return justification("按黄昏集火规则" if "DUSK" in e["m"] else "按敌人分队镇压", e,
                                     WORKDAY+"2784-2873,3036-3064", rule="FIGHT", detail=e["m"])
        if target.get("ordealType") == "FixerClaw" and args.get("kind") == "ordeal":
            return justification("按输出和承伤筛选，分批出击", KETHER+"1287-1314", rule="Claw.step")
    if cmd == "camera.move" and args == {"x": 300, "y": 300, "ortho": 5}:
        return justification("幸灾乐祸在画面内，移开镜头", WORKDAY+"1973-1977")
    if cmd == "day.end" and "e" not in reply and end and end.get("status") == "ended" and end.get("reason"):
        return justification(end["reason"], end, rule="workday_end")
    return justification()
