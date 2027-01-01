"""逐行回放快照，按回执而非意图计数。"""
from __future__ import annotations

import copy
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from .common import DEPT, MISSING, MONSTER, WORK, clock, csv_table, dump, read_rows, rows, save, session, stamp, trace
from .reasons import WORKDAY, justification, log_lines, match_text, reason, work_reason

COMMANDS = {
    "agent.work": "派工", "agent.move": "移动", "agent.suppress": "镇压", "agent.click": "唤醒",
    "agent.cancel_suppress": "撤销镇压", "work.cancel": "取消工作", "agent.kit": "使用工具",
    "agent.kit_return": "归还工具", "agent.hire": "招人", "agent.upgrade": "升级", "agent.assign": "分配部门",
    "agent.unassign": "撤回待命", "equip.set": "换装", "equip.unset": "卸装", "ego.extract": "提取装备",
    "creature.observe": "观察", "creature.click": "点击异想体", "creature.stop_channel": "中断引导",
    "bullet.fire": "射击", "dept.recall": "召回", "boss.toggle": "切换核心抑制", "camera.move": "移动镜头",
    "extract.choose": "抽取", "extract.reextract": "重抽", "expand.choose": "扩建", "expand.skip": "跳过扩建",
    "research.choose": "选研究", "research.confirm": "确认研究", "day.start": "开工", "day.end": "收工",
    "result.next": "确认结算", "day.restart": "重开", "result.retry": "重试", "story.choose": "选择对白",
    "story.skipall": "跳过对白", "story.skip": "跳过对白", "story.advance": "推进剧情", "story.dismiss": "关闭提示",
    "prepare.checkpoint_close": "关闭记忆库提示", "prepare.boss_tutorial_end": "关闭教程", "window.cancel": "关闭窗口",
    "escape.close": "关闭界面", "roulette.confirm": "确认轮盘", "roulette.cancel": "取消轮盘",
    "credits.skip": "跳过片尾", "game.title": "回标题", "ui.click": "点击界面", "intro.skip": "跳过开场",
}
QUERIES = set(trace.SNAP_CMDS) | {"reflect.get", "reflect.members", "reflect.enum", "work.preview", "events.drain",
    "agent.info", "agent.damage", "creature.info", "research.options", "codex.dump", "screenshot", "scene",
    "ping", "help", "perf", "ui.buttons", "ui.objects", "ui.texts", "log.recent"}
SHIELDS = dict(RESIST_R="红盾", RESIST_W="白盾", RESIST_B="黑盾", RESIST_P="苍盾")
STATS = dict(R="勇气", W="谨慎", B="自律", P="正义")
# ManageCommands.cs:443-461。按钮可能重映射，实际工种取回执的 skill。
SKILLS = dict(enumerate("RWBP",1))
HIDE = {"PREHIDE", "HIDE", "EVAC", "BIRD-EVAC", "FIXER-OUT", "FIXER-HIDE", "EVADE-HIDE", "FIRE-OUT",
        "CLAW-OUT", "CLAW-ULT-HIDE", "CLAW-HIDE", "DUSK-HIDE", "MIDNIGHT-HIDE", "FIXER-RABBIT-EVAC"}


def calls(e):
    if e["k"] != "call":
        return
    if "sub" in e:
        for j, s in enumerate(e["sub"], 1):
            yield j, s["c"], s.get("a") or {}, s
    else:
        yield None, e["c"], e.get("p") or {}, e


def outcome(call):
    r = call.get("r")
    if "e" in call:
        return "拒绝"
    if "r" not in call:
        return "未确认"
    if isinstance(r, list) and any(isinstance(x, dict) and "ordered" in x for x in r):
        n = sum(bool(x.get("ordered")) for x in r)
        return "受理" if n == len(r) else "部分受理" if n else "拒绝"
    if isinstance(r, dict) and any(r.get(f) is False for f in ("accepted", "ordered", "fired", "ended", "started")):
        return "拒绝"
    return "拒绝" if r is False else "受理"


def when(e):
    return {k: e.get(k) for k in ("line", "w", "t", "a", "game", "at", "offset", "ref")}


def exact_work(group, args):
    key = tuple(args.get(k) for k in ("agent", "creature", "work"))
    matches = []
    for e in group:
        if e["k"] not in ("work", "melt_pick") or e.get("consumed"):
            continue
        selected = e.get("pick") or e
        if not selected.get("skip") and (selected.get("agent"), e.get("creature"), selected.get("work")) == key:
            matches.append(e)
    if len(matches) != 1:
        return None
    matches[0]["consumed"] = True
    return matches[0]


def is_time_change(cmd, args, r):
    if "e" in r:
        return False
    return (cmd in {"time.step", "time.pause"} or cmd == "time.speed" and args.get("level", 1) != 1
            or cmd == "time.turbo" and (args.get("on") or (r.get("r") or {}).get("on")))


class Ledger:
    def __init__(self, evs, meta):
        self.evs, self.meta = evs, meta
        self.steps, self.facts, self.controls, self.rejects = [], [], [], []
        self.bases, self.actors, self.rooms, self.inventory = {}, {}, {}, {}
        self.state, self.snap_ref = {}, None
        self.meta_ids = {}
        self.open_work, self.playing, self.redirects = {}, {}, {}
        self.group, self.last_reject = [], None
        self.quota, self.manual_end, self.camera_empty = False, False, None
        self.gaps = []
        self.unknown = Counter()
        self.speed_issues, self.speed_readings = [], []
        self.ends = [e for e in evs if e["k"] == "workday_end"]

    def add_fact(self, e, kind, **values):
        self.facts.append(dict(when(e), kind=kind, **values))

    def reset(self):
        self.state, self.snap_ref = {}, None
        self.group, self.last_reject = [], None
        self.open_work.clear()
        self.playing.clear()
        self.redirects.clear()
        self.quota, self.manual_end = False, False

    def snapshot(self, e):
        cmd, key = e["c"].split("{", 1)[0], e["c"]
        if cmd not in {"manage.state", "state", "camera.get", "equip.list", "plan.status"}:
            return
        if "full" in e:
            self.bases[key] = copy.deepcopy(e["full"])
        elif key in self.bases:
            self.bases[key] = trace.apply(self.bases[key], copy.deepcopy(e["d"]))
        else:
            raise ValueError(f"{e['ref']} 缺 {key} 的完整快照")
        s = self.bases[key]
        if cmd == "equip.list":
            self.inventory = {x.get("instanceId"): (x, e["ref"]) for x in trace.items(s)}
        if not isinstance(s, dict):
            return
        if cmd == "camera.get":
            if s.get("creaturesInView") == [] and self.camera_empty is None:
                self.camera_empty = e["line"]
                self.add_fact(e, "empty_camera", **{k: s.get(k) for k in ("x", "y", "ortho")})
            elif s.get("creaturesInView"):
                self.camera_empty = None
        if cmd == "state" and s.get("phase") == "result" and s.get("result"):
            self.add_fact(e, "result", **{k: s["result"].get(k) for k in ("energy", "energyNeed", "agentsAlive", "agentsTotal")})
        if cmd == "state" and s.get("prepare"):
            self.names(s["prepare"], e["ref"])
            if "plan" not in self.meta:
                self.meta["plan"] = dict(s["prepare"].get("todayPlan") or {})
                self.meta["plan_ref"] = e["ref"]
                self.meta["initial_lob"] = s.get("lob")
                self.meta["initial_agents"] = sum(len(trace.items(s["prepare"].get(k))) for k in ("agents", "spareAgents"))
        if cmd != "manage.state":
            return
        self.group.clear()
        if self.snap_ref is None:
            self.names(s, e["ref"])
            self.add_fact(e, "start_state", need=s.get("energyNeed"), energy=s.get("energy"), core=s.get("coreSuppression"))
        self.state, self.snap_ref = s, e["ref"]
        speed = s.get("speed")
        if speed not in (1,None):
            lv, core = s.get("meltdownLevel") or 0, s.get("coreSuppression")
            # 原生剧情也会改 gameSpeedLevel。只认与进度一致的读数，绝不豁免调速指令。
            scripted = ((core=="KETHER" and self.meta["day"]==49 and
                         ((lv==9 and speed==2) or (lv>=10 and speed==3))) or
                        (core=="CHOKHMAH" and lv>=7))
            if not self.speed_readings or self.speed_readings[-1]["speed"] != speed:
                self.speed_readings.append(dict(when(e),speed=speed,level=lv,core=core,scripted=scripted))
            if not scripted and not self.speed_issues:
                self.speed_issues.append(e["line"])
        if not self.quota and s.get("energyNeed") and (s.get("energy") or 0) >= s["energyNeed"]:
            self.add_fact(e, "quota", energy=s["energy"], need=s["energyNeed"], level=s.get("meltdownLevel"))
            self.quota = True

    def names(self, state, ref):
        for key in ("agents", "spareAgents", "creatures"):
            for x in trace.items(state.get(key)):
                dest = self.rooms if key == "creatures" else self.actors
                if key == "creatures" and x.get("metaId") is not None:
                    self.meta_ids[x["id"]] = x["metaId"]
                if x.get("name"):
                    dest[x["id"]] = (x["name"], ref, x.get("sefira"))

    def event(self, e):
        kind = e["ev"]
        if kind in ("reset", "melt_level", "melt_start", "melt_end", "ordeal_start", "ordeal_end", "qliphoth",
                    "death", "panic", "panic_end", "escape", "return", "emergency", "work_start", "work_end", "officer_death"):
            self.add_fact(e, kind, **{k: v for k, v in e.items() if k not in {*when(e), "k", "ev", "kind"}})
        key = e.get("agent"), e.get("creature")
        if kind == "work_start":
            # 只把实际开工连到最近一次被受理的相同人/房间。已开工的单据不能重复使用。
            row = self.open_work.pop(key, None)
            self.playing.pop(key, None)
            if row and e.get("t") >= row["game"]:
                row["start"] = dict(when(e), skill=e.get("skill"))
                self.playing[key] = row
        if kind == "work_end":
            row = self.playing.pop(key, None)
            if row and row["start"]["skill"] == e.get("skill") and e["t"] >= row["start"]["t"]:
                row["finish"] = dict(when(e), **{k: e.get(k) for k in ("success", "max", "feeling", "skill")})

    def describe(self, e, sub, cmd, p, call):
        ref = e["ref"] + (f"#{sub}" if sub else "")
        r = call.get("r")
        reply = r if isinstance(r, dict) else {}
        status = outcome(call)
        entry = dict(when(e), sub=sub, cmd=cmd, params=p, status=status, error=call.get("e"), reply=r)
        entry["ref"] = ref
        if cmd in QUERIES:
            return
        if cmd in {"view.start","view.stop"} or (cmd=="camera.move" and p.get("show") is True):
            # 讲解镜头的连续跟随和采样控制单列，避免将取景误作对员工的操作。
            if cmd=="camera.move":
                matched = [z for z in self.group if z["k"]=="camera" and z["a"]==e["a"] and z["t"]==e["t"]
                           and all(z.get(k)==p.get(k) for k in ("x","y","ortho"))
                           and p.get("shotTarget","").split("/")[:2] ==
                           [z["target"]["kind"],str(z["target"]["id"])]]
                if len(matched)==1:
                    z = matched[0]
                    entry.update(target=z["target"],enemy=z.get("enemy"),
                                 **justification(z.get("reason") or MISSING,z,rule="camera"))
                else:
                    entry.update(**justification())
            self.controls.append(entry)
            return
        if cmd.startswith("time.") or cmd == "vt.wait":
            if is_time_change(cmd, p, call):
                self.speed_issues.append(e["line"])
            if cmd != "vt.wait":
                self.controls.append(entry)
            return
        if cmd not in COMMANDS:
            self.unknown[cmd] += 1
        op = COMMANDS.get(cmd, cmd)
        actors = p.get("agents") or ([p["agent"]] if p.get("agent") is not None else [])
        room, work = p.get("creature"), p.get("work")
        target, location, target_unit = "", p.get("passage"), {}
        refs = []
        if cmd == "agent.hire":
            agents = reply.get("hired", [])
            self.names({"agents": agents}, ref)
            actors = [a["id"] for a in agents]
            target = f"申请{p.get('count', 1)}人"
        if cmd in ("agent.assign", "agent.upgrade", "equip.set") and status == "受理":
            a = reply.get("agent") if isinstance(reply.get("agent"), dict) else reply
            if a.get("name") and a.get("id") is not None:
                self.names({"agents": [a]}, ref)
        if cmd == "agent.upgrade":
            target = "、".join(f"{STATS[k]}{p[k]}级" for k in STATS if k in p)
        if cmd.startswith("equip."):
            item, idx = self.inventory.get(p.get("equipment"), ({}, None))
            name = item.get("name", f"装备#{p.get('equipment')}")
            target = {"ARMOR": "护甲", "WEAPON": "武器"}.get(item.get("type"), "") + name
            if idx:
                refs.append(idx)
            if cmd == "equip.unset" and item.get("owner") is not None:
                actors = [item["owner"]]
        if p.get("sefira"):
            target = DEPT.get(p["sefira"], p["sefira"])
        if cmd == "extract.choose":
            target = f"候选{p.get('index')}（{r}）"
            for key in reversed(list(self.bases)):
                if key.split("{")[0] == "state":
                    candidates = (self.bases[key].get("story") or {}).get("candidates") or []
                    chosen = next((x for x in trace.items(candidates) if x.get("index") == p.get("index")
                                   and (status == "拒绝" or x.get("metaId") == r)), None)
                    if chosen:
                        target = chosen["name"]
                        break
        if cmd == "story.choose" and isinstance(r, str):
            target = r
        if room is not None:
            target, idx, dept = self.rooms.get(room, (f"收容室#{room}", None, None))
            location = location or DEPT.get(dept, dept)
            if idx:
                refs.append(idx)
            if cmd == "ego.extract":
                target += "·" + {"armor": "护甲", "weapon": "武器"}.get(p.get("type"), "装备")
        if cmd == "agent.move":
            target = p.get("passage", "")
        if cmd == "bullet.fire":
            typ = p["type"]
            if p.get("kind", "agent") == "agent":
                actors = [p["target"]]
            op = "上盾" if typ in SHIELDS else "治疗" if typ.startswith("RECOVER") else "射击"
            target = SHIELDS.get(typ, {"RECOVER_HP": "恢复生命", "RECOVER_MENTAL": "恢复精神"}.get(typ, typ))
        if cmd == "agent.suppress":
            units = [x for x in trace.items(self.state.get("hostiles")) if x.get("id") == p.get("target")
                     and (not p.get("kind") or x.get("kind") == p["kind"])]
            if len(units) == 1:
                target_unit = units[0]
                location = target_unit.get("passage")
                refs.append(self.snap_ref)
            typ = target_unit.get("ordealType") or target_unit.get("name") or p.get("kind", "目标")
            target = f"{MONSTER.get(typ, typ)}#{p.get('target')}"
            entry["hostile"] = {k: target_unit.get(k) for k in ("kind", "id", "ordealType", "hp", "passage")}
        pos = e["line"]
        before, after = self.evs[max(0, pos-10):pos-1], self.evs[pos:pos+35]
        end = next((x for x in self.ends if x["line"] >= pos and x["a"] == e["a"]), None)
        group = [x for x in self.group if x["a"] == e["a"] and x["t"] == e["t"]]
        why = reason(cmd, p, entry, group, before, after, end, target_unit)
        if cmd == "agent.work":
            button = p["work"]
            actual = SKILLS.get(reply.get("skill"))
            work = actual or (None if reply.get("special") else button)
            entry.update(button=button, actual_work=actual)
            probe = match_text(group, rf"^MALKUT probe a{p['agent']} -> c{room} button {button}\b")
            if probe:
                why = justification("探明打乱后的工作按钮",probe,WORKDAY+"2253-2280",rule="MALKUT.probe")
            choice = None if probe or not work else exact_work(group,dict(p,work=work))
            redirected = match_text(group, rf"^MELT a{p['agent']} -> c{room} {work} \(redirected\)$")
            if redirected and not probe and not choice:
                choice = self.redirects.pop((p["agent"], room, work), None)
                if not choice:
                    why = justification("熔毁改道后继续派工", redirected, WORKDAY+"1741-1758", rule="MELT")
            if choice:
                name = choice.get("name")
                if name:
                    target = name
                msg = match_text(group, rf"^(?:work|MELT) a{p['agent']} -> (?:{re.escape(target)}|c{room}) {work}\b")
                reject = self.last_reject if self.last_reject and self.last_reject["t"] == e["t"] else None
                why = work_reason(choice, reject, msg)
                if redirected:
                    why["why"] = "改道后继续派工，选人时" + why["why"]
                    why["why_source"].append(WORKDAY+"1741-1758")
            elif not probe and (e2 := match_text(group, rf"^BURST again a{p['agent']} -> c{room} {work}$")):
                why = justification("集体派工后再开工", e2, WORKDAY+"3100-3113", rule="BURST")
        if cmd == "agent.move":
            label = why.get("rule")
            if label == "MELT-REDIRECT":
                for pick in group:
                    selected = pick.get("pick") or pick
                    if pick["k"] == "melt_pick" and selected.get("agent") == p.get("agent"):
                        self.redirects[(selected["agent"], pick["creature"], selected["work"])] = pick
            op = ("躲避" if label in HIDE else "停手" if label in ("FIXER-PRAY", "claw.hold")
                  else "撤回休整" if label in ("FIXER-REST", "PRE-DUSK-HEAL", "DUSK-HEAL", "DUSK-RETREAT") else op)
        if cmd == "day.end" and status == "受理":
            self.manual_end = True
        agent_info = [self.actors.get(i, (f"员工#{i}", None, None)) for i in actors]
        refs += [n[1] for n in agent_info if n[1]]
        if not location and len(actors) == 1 and self.state:
            a = trace.item(self.state.get("agents"), actors[0])
            if a and a.get("passage"):
                location = a["passage"]
                refs.append(self.snap_ref)
        entry.update(action=op, actor_ids=actors, actors=[n[0] for n in agent_info], room=room,
                     target=target, location=location, work=work, job=WORK.get(work, work),
                     meta_id=r if cmd == "extract.choose" and status == "受理" else self.meta_ids.get(room),
                     context_refs=list(dict.fromkeys(refs)), **why)
        self.append(entry)
        if cmd == "agent.work" and status == "受理" and entry["game"] is not None:
            self.open_work[(p.get("agent"), room)] = entry

    def append(self, entry):
        entry["id"] = f"S{len(self.steps)+1:04d}"
        entry["in_video"] = 0 <= entry["at"] < self.meta["duration"]
        self.steps.append(entry)

    def run(self):
        for e in self.evs:
            k = e["k"]
            if k == "attempt":
                self.reset()
            elif k == "snap":
                self.snapshot(e)
            elif k == "pev":
                self.event(e)
            elif k == "workday_end":
                self.add_fact(e, k, **{key: e.get(key) for key in ("status", "reason", "energy", "energyNeed", "deaths", "meltdownLevel")})
                if e.get("status") == "ended" and not self.manual_end:
                    auto = "游戏自己结束" in str(e.get("reason"))
                    self.append(dict(when(e), sub=None, cmd=k, params={}, status="自动" if auto else "已结束",
                                     error=None, reply=None, action="自动收工" if auto else "工作日结束",
                                     actors=[], actor_ids=[], room=None, target="", location=None, job=None, work=None,
                                     context_refs=[], **justification(e.get("reason") or MISSING, e, rule=k)))
                self.reset()
            elif k == "call":
                for sub, cmd, p, call in calls(e):
                    self.describe(e, sub, cmd, p, call)
                if any(c not in QUERIES and not c.startswith("time.") and c != "vt.wait" for _, c, _, _ in calls(e)):
                    self.group.clear()
            elif k == "note":
                self.gaps.append(e["ref"] + " " + e.get("m", ""))
            elif k in ("text", "work", "rejects", "melt_pick", "melt_rescue", "rule", "camera"):
                self.group.append(e)
                if k == "rejects":
                    self.last_reject = e
                    self.rejects.append(dict(when(e), n=e["n"], items=e["items"]))
                if k == "text" and e["m"].startswith(("SAY", "CLAW ", "FIXER ", "BULLET", "MELT ")):
                    self.add_fact(e, "text", text=e["m"], log=e.get("log"))
        self.meta.update(steps=len(self.steps), counts=dict(Counter(s["action"] for s in self.steps)),
                         statuses=dict(Counter(s["status"] for s in self.steps)),
                         missing=dict(Counter(s["action"] for s in self.steps if s["why"] == MISSING)),
                         outside=[s["id"] for s in self.steps if not s["in_video"]], unknown=dict(self.unknown),
                         notes=self.gaps, empty_camera_since_line=self.camera_empty,
                         speed_readings=self.speed_readings, timing_changes=len(self.speed_issues),
                         first_timing_change=next(iter(self.speed_issues), None))
        return self


def extract(path, log, rehearsal=False, start=None, duration=0):
    run, day = session(path)
    evs = [dict(e, line=n, ref=f"{Path(path).name}:{n}") for n, e in read_rows(path)]
    log_lines(log, evs)
    meta = clock(evs, rehearsal, start, duration)
    text = [e for e in evs if e["k"] == "text"]
    meta.update(run=run, day=day, trace=Path(path).name, log=Path(log).name, log_matches=sum("log" in e for e in text),
                trace_texts=len(text))
    return Ledger(evs, meta).run()


def export(day, dest):
    dest.mkdir(exist_ok=True, parents=True)
    rows(dest / "steps.jsonl", day.steps)
    rows(dest / "events.jsonl", day.facts)
    rows(dest / "controls.jsonl", day.controls)
    rows(dest / "rejects.jsonl", day.rejects)
    save(dest / "summary.json", day.meta)
    csv_table(dest / "steps.csv",
              ["序号","视频时间","入片","UTC","Unix秒","录像偏移秒","游戏秒","原始t","尝试","操作","员工ID","员工",
               "收容室ID","对象","位置或部门","工种","回执","错误","理由","分支","单箱率","预计成功箱","经验",
               "死亡率","恐慌率","掉计数率","开工秒","完工秒","实际箱","命令出处","理由出处","状态出处","参数","决策字段","按钮","回执工种"],
              (sheet(s) for s in day.steps))


def sheet(s):
    f, fin = s["facts"], s.get("finish", {})
    return [s["id"], stamp(s["at"]), "是" if s["in_video"] else "否",
            datetime.fromtimestamp(s["w"], timezone.utc).isoformat(timespec="milliseconds"), s["w"], s["offset"],
            s["game"], s["t"], s["a"], s["action"], ",".join(map(str, s["actor_ids"])), "、".join(s["actors"]),
            s["room"], s["target"], s["location"], s["job"], s["status"], s["error"], s["why"], s["rule"],
            *[f.get(k) for k in ("p","expected_boxes","exp","death","panic","drop")], s.get("start",{}).get("game"),
            fin.get("game"), fin.get("success"), s["ref"], " | ".join(s["why_source"]), " | ".join(s["context_refs"]),
            dump(s["params"]), dump(f), s.get("button"), WORK.get(s.get("actual_work"))]
