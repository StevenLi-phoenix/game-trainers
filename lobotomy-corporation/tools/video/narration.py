"""逐段讲稿和镜头清单。手写稿用可复查的字段断言锁住事实，自动稿只说本次观察。"""
from __future__ import annotations

import os
import re
from pathlib import Path

from .common import DEPT, MONSTER, ROOT, WORK, glyphs, read_json, rows, save, speech_seconds, stamp

SOURCE = "decompiled/Assembly-CSharp/"
SKILL = SOURCE + "UseSkill.cs:"
JOBS = {"R": "本能这项工作能练勇气。", "W": "做洞察，可以练员工的谨慎。",
        "B": "沟通是一种工作，能练员工的自律。", "P": "压迫也是一种工作，练的是正义。"}
# 只用本地游戏图鉴描述做简短的外观介绍。以 metaId 消除同名歧义。
LOOK = {
    100009: "是个沉默的收容对象，工作顺利时能帮员工恢复精神",
    100106: "看上去是一只白色的小狗", 100001: "身上一直燃着火", 100022: "总是面朝墙壁，头发很长",
    100013: "是一头想要解除诅咒的野兽", 100012: "里有一只大蜘蛛，地上还有很多小蜘蛛",
    100027: "里有几只苍白的手，会慢慢靠近员工", 100007: "没有看得见的形体，员工却会听到怪声",
    100102: "住在一片常年是冬天的森林里", 100016: "身边挂着一张旧贺卡",
    100051: "是个金属做的人形机器，手里拿着大斧头", 100017: "像个还没出生的孩子，有一张大嘴",
    100003: "是一双年代久远的红鞋", 100049: "是一台会自己走动的机器", 100011: "是个白色的清洁机器人",
    100004: "外表是个少女，想要维护和平", 100061: "的羽毛会发光", 100020: "是只一心要惩罚坏人的小鸟",
}
GOALS = {
    46: ("还得打倒午夜出现的爪", "KetherZeroBossBase.cs:33-39,50-62"),
    47: ("还要让第六级熔毁槽走满", "KetherUpperBossBase.cs:113-117"),
    48: ("这条路线还要让第十级熔毁槽走满", "KetherMiddleBossBase.cs:179-182"),
    49: ("这条路线还要让第十级熔毁槽走满", "KetherLowerBossBase.cs:86-101,114-117"),
}
BOSS = {"Fixer": "白色考验会派出不同的敌人。", "CircusDawn": "这轮考验叫猩红黎明，要分头处理设施里出现的敌人。",
        "CircusNoon": "猩红正午是下一轮考验，这次先看敌人出现在哪儿。"}
BASE = Path(__file__).resolve().parent
DROP = {re.sub(r"\W", "", t).lower() for t in read_json(os.environ["VIDEO_DROP"])} if os.path.exists(os.environ.get("VIDEO_DROP", "")) else set()   # 配音实测撞上下一段的台词，重排时去掉


def target(day, key):
    code, idx = key[0], int(key[1:])
    if code not in ("a", "r") or idx not in (day.actors if code == "a" else day.rooms):
        raise ValueError(f"讲稿引用未知目标 {key}")
    name, ref, _ = (day.actors if code == "a" else day.rooms)[idx]
    obj = dict(kind="agent" if code=="a" else "room", id=idx, label=name, ref=ref)
    if code=="r" and day.meta_ids.get(idx)==100049:
        obj["sidebar_only"] = True  # 幸灾乐祸只写名字，不给镜头跟随目标。
    return obj


def focus(s, limit=2):
    return ["a"+str(i) for i in s["actor_ids"][:limit]] + (["r"+str(s["room"])] if s["room"] is not None else [])


def number(n):
    if not isinstance(n, int) or n < 0 or n >= 10000:
        return str(n)
    if n == 0:
        return "零"
    out = ""
    for i in (3,2,1,0):
        dig = n // (10**i) % 10
        if dig:
            if not (dig == 1 and i == 1 and not out):
                out += "零一二三四五六七八九"[dig]
            out += ["","十","百","千"][i]
        elif out and n % (10**i) and not out.endswith("零"):
            out += "零"
    return out


def count(n):
    return "两" if n == 2 else number(n)


def normalize(text):
    return re.sub(r"\W", "", text).lower()


def resolve(day, path):
    ref, *fields = path.split(".")
    if ref.startswith("L"):
        obj = day.evs[int(ref[1:])-1]
    elif ref.startswith("S"):
        obj = day.steps[int(ref[1:])-1]
        if obj["id"] != ref:
            raise ValueError(f"找不到步骤 {ref}")
    else:
        raise ValueError(f"事实引用需为 S序号 或 L行号，收到 {path}")
    anchor = obj
    if fields and fields[0] in {"finish", "start"}:
        anchor = obj[fields[0]]
    for field in fields:
        obj = obj[int(field)] if isinstance(obj, list) else obj[field]
    return obj, anchor


class Script:
    def __init__(self, day, previous=()):
        self.day, self.seen = day, set(previous)
        self.voice, self.omitted = [], []
        self.said = set()
        self.duration = day.meta["duration"]
        self.d = day.meta["day"]
        self.first = next((f for f in day.facts if f["kind"] == "start_state"), None)
        self.need = self.first["need"] if self.first else None
        title = f"能源目标  {self.need:g}" if self.need is not None else "部署与工作"
        if self.d == 46 and self.first and self.first["core"] == "KETHER":
            title += "    /    白色午夜"
        day.meta["title"] = title

    def add(self, at, text, sources, show=(), intro=(), code=(), *, slack=0, until=None, manual=False,
            checks=None, preview=False, theme="操作"):
        if any(k in self.seen for k in intro):
            if manual:
                raise ValueError(f"重复讲解 {intro}")
            return False
        if not sources:
            raise ValueError(f"缺事实出处 {text}")
        if normalize(text) in DROP:
            return False
        if normalize(text) in self.said:
            if manual:
                raise ValueError(f"重复台词 {text}")
            return False
        start = round(at, 2)
        length = speech_seconds(text)
        deadline = min(self.duration, until if until is not None else self.duration)
        for old in sorted(self.voice, key=lambda v: v["start"]):
            if start + length + .55 <= old["start"]:
                break
            if old["end"] + .55 > start:
                start = round(old["end"]+.56, 2)
        end = round(start + length, 2)
        if start > at + slack + .01 or end > deadline or start < 0:
            if manual:
                raise ValueError(f"手写段落放不下 {at} 至 {deadline}，需 {length} 秒，{text}")
            self.omitted.append(dict(at=at, text=text, why="留白不足", intro=intro))
            return False
        ids = list(dict.fromkeys(s["line"] for s in sources))
        if not preview and any(a["at"] > start + .01 for a in sources):
            raise ValueError(f"提前说了结果 {text} {ids}")
        refs = list(dict.fromkeys(a["ref"] for a in sources))
        steps = list(dict.fromkeys(s["id"] for s in sources if "cmd" in s and "id" in s))
        targets = [target(self.day,k) for k in dict.fromkeys(show)]
        if len(targets) > 4:
            raise ValueError("每段最多同时标出四个目标")
        self.voice.append(dict(start=start, end=end, text=text, targets=targets, source=ids, refs=refs,
                               code=list(code), intro=list(intro), steps=steps, preview=preview, theme=theme,
                               author="手写" if manual else "模板", checks=checks or {}))
        self.seen.update(intro)
        self.said.add(normalize(text))
        return True

    def edit(self, file):
        data = read_json(file)
        if [self.day.meta["run"], self.d] != data["session"]:
            raise ValueError("手写稿和当天记录不一致")
        for par in data["paragraphs"]:
            refs = []
            for path, expected in par["check"].items():
                value, anchor = resolve(self.day, path)
                if expected != value:
                    raise ValueError(f"讲稿事实变化 {path} 应为 {expected}，实际为 {value}")
                refs.append(anchor)
            at = par.get("at", max(a["at"] for a in refs)+.2)
            self.add(at, par["text"], refs, par.get("show",[]), par.get("intro",[]), par.get("code",[]),
                     manual=True, until=par.get("until"), checks=par["check"], preview=par.get("preview",False),
                     theme=par["theme"])
        return data.get("replace", False)

    def goal(self):
        if self.first is None or not self.need:
            return
        extra, code = "", []
        if self.d in GOALS and self.first.get("core") == "KETHER":
            extra, src = GOALS[self.d]
            extra = "，" + extra
            code = [SOURCE+"KetherBoss/"+src, "client/lobotomy_ctl/play/kether.py:3-9"]
        self.add(.35, f"第{number(self.d)}天，目标是{number(self.need)}点能源{extra}。", [self.first],
                 preview=True, code=code, theme="目标")

    def important(self):
        facts, steps = self.day.facts, self.day.steps
        last = next((f for f in reversed(facts) if f["kind"] == "result"), None)
        if last and last["agentsTotal"] is not None and last["agentsAlive"] is not None:
            suffix = (f"出勤的{number(last['agentsTotal'])}名员工都活了下来。" if last["agentsAlive"] == last["agentsTotal"]
                      else f"出勤{number(last['agentsTotal'])}人，{number(last['agentsAlive'])}人生还。")
            self.add(last["at"]+.1, f"第{number(self.d)}天结束。{suffix}", [last], slack=4, theme="结果")
        for i, f in enumerate(facts):
            at, k = f["at"], f["kind"]
            if at < 0 or at >= self.duration:
                continue
            if k == "quota":
                phrase = f"能源到了{number(f['need'])}点。"
                if self.d == 46 and self.first["core"] == "KETHER":
                    phrase += "还得过爪这一关。"
                self.add(at+.1, phrase, [f], slack=6, theme="进度")
            if k in ("death","panic","escape","melt_start","ordeal_start"):
                self.danger(i,f)
        for cmd in ("extract.choose","expand.choose","agent.hire","agent.upgrade","equip.set","agent.work","bullet.fire"):
            group = [s for s in steps if s["cmd"] == cmd and s["in_video"] and s["status"] == "受理"]
            if not group:
                continue
            s = group[0]
            if cmd == "extract.choose" and s["rule"]=="score" and not s["target"].startswith("候选"):
                self.add(s["at"]+.1, f"在能选的几项里，按评分选中了{s['target']}。", [s], slack=6)
            if cmd == "expand.choose" and s["target"] in DEPT.values():
                self.add(s["at"]+.1, f"今天扩建的是{s['target']}负责的部门。", [s], slack=4)
            if cmd == "agent.hire" and s["actors"]:
                self.add(s["at"]+.1, f"这次招进来{count(len(s['actors']))}名新员工。", [s], focus(s), slack=6)
            if cmd in ("agent.upgrade", "equip.set") and s["actors"]:
                batch = [x for x in group if x["at"] <= s["at"]+3]
                who = {i for x in batch for i in x["actor_ids"]}
                text = "换了装备" if cmd == "equip.set" else "提升了属性"
                self.add(batch[-1]["at"]+.1, f"这一批有{count(len(who))}人{text}。", batch, focus(s), slack=6)
            if cmd == "agent.work" and s["actors"] and s.get("job") in WORK.values():
                batch = [x for x in group if x["line"] == s["line"]]
                n = len({aid for x in batch for aid in x["actor_ids"]})
                prefix = f"这一批派了{count(n)}个人。" if n>1 else ""
                text = f"{prefix}{s['actors'][0]}去照看{s['target']}，做的是{s['job']}。"
                self.add(s["at"]+.1, text, batch, focus(s), slack=8)
                self.explain_work(s)
                finish = s.get("finish")
                if finish and finish["success"] is not None:
                    self.add(finish["at"]+.1, f"{s['actors'][0]}这趟成功了{number(finish['success'])}箱。",
                             [s, finish], focus(s), slack=5, theme="结果")
            if cmd == "bullet.fire" and s["action"] in ("上盾", "治疗") and s["actors"]:
                self.add(s["at"]+.1, f"给{s['actors'][0]}{('加上'+s['target']) if s['action']=='上盾' else s['target']}。",
                         [s], focus(s), slack=3, theme="决定")

        self.groups()

    def explain_work(self, s):
        """解说一个实际选项的估计，不声称它是最高分或唯一选择。"""
        facts, at = s["facts"], s["at"]
        until = (s.get("finish") or {}).get("at", at+24)
        if s["rule"]=="MALKUT.probe" and s.get("actual_work"):
            button = WORK.get(s["button"])
            if button and s["button"]!=s["actual_work"]:
                self.add(at+.5, f"工作按钮被打乱了。刚才按的是{button}，实际做的是{s['job']}。",
                         [s],focus(s),intro=["rule.buttons"],slack=15,until=until,theme="规则",
                         code=["mod/LobotomyController/ManageCommands.cs:443-461"])
        elif s["rule"]=="pick_work" and "expected_boxes" in facts and s.get("actual_work"):
            expected = round(facts["expected_boxes"])
            if expected>=1:
                self.add(at+.5,f"这一趟有{number(facts['cubes'])}箱。按每一箱的成功率算，预计能拿到{number(expected)}箱左右。",
                         [s],focus(s),slack=15,until=until,theme="预估",code=[SKILL+"537-559"])

    def groups(self):
        by_line = {}
        for s in self.day.steps:
            if not s["in_video"]:
                continue
            if s["status"] == "拒绝" and s["cmd"]=="bullet.fire" and s["error"]=="no bullets left":
                self.add(s["at"]+.1, "这一发没打出去。子弹用完了。", [s],focus(s),slack=2,theme="受阻")
            if s["status"]=="受理":
                by_line.setdefault((s["line"],s["action"]),[]).append(s)
        last = -120
        for (_,action),batch in by_line.items():
            s = batch[0]
            at = s["at"]
            if at-last<75 or len(batch)<3:
                continue
            n = len({i for x in batch for i in x["actor_ids"]})
            if action=="躲避" and all(x["rule"]=="PREHIDE" for x in batch):
                text = f"为防备正午的袭击，先让{count(n)}名员工避开主厅。"
            elif action=="撤回休整":
                text = f"这一批有{count(n)}名员工接到了撤回休整的指令。"
            elif action=="派工" and all(x["rule"]=="pick_work" for x in batch) and at>=100:
                rooms = len({x["room"] for x in batch})
                text = f"这一轮派了{count(n)}个人，分别去{count(rooms)}间收容室。"
            elif action=="停手" and all(x["rule"]=="FIXER-PRAY" for x in batch):
                text = f"程序判断白色收尾人要祈祷了。先让{count(n)}名员工停手。"
            else:
                continue
            if self.add(at+.25,text,batch,focus(s),slack=4,theme="分组"):
                last = at

    def danger(self, i, f):
        kind, name = f["kind"], f.get("name") or f.get("agentName")
        at = f["at"]
        end_type = {"panic":"panic_end", "escape":"return", "ordeal_start":"ordeal_end", "melt_start":"melt_end"}.get(kind)
        related = [e for e in self.day.facts[i+1:] if e["a"] == f["a"] and e["kind"] == end_type
                   and all(f.get(key) == e.get(key) for key in
                           (["agent"] if kind=="panic" else ["name"] if kind=="ordeal_start" else ["creature"]))]
        end = related[0] if related else None
        limit = end["at"] if end else min(at+20,self.duration)
        nearby = [s for s in self.day.steps if s["a"] == f["a"] and s["in_video"] and at <= s["at"] <= limit
                  and s["status"] == "受理"]
        if kind in ("panic","death") and f.get("agent") in self.day.actors:
            aid = f["agent"]
            show = [f"a{aid}"]
            name = self.day.actors[aid][0]
            if kind == "death":
                self.add(at+.1, name+"没能活下来。", [f], show, slack=5, theme="结果")
                return
            click = next((s for s in nearby if s["cmd"]=="agent.click" and aid in s["actor_ids"]), None)
            if end and click and not any(e["kind"]=="death" and e.get("agent")==aid for e in self.day.facts[i+1:] if e["line"]<=end["line"]):
                self.add(end["at"]+.1, f"{name}刚才失控了。尝试唤醒之后，失控状态解除了。", [f,click,end], show,
                         slack=5, theme="局面、决定与结果")
            else:
                self.add(at+.1, name+"失控了。", [f], show, slack=3, theme="局面")
        elif kind == "escape" and name:
            show = [f"r{f['creature']}"] if f.get("creature") in self.day.rooms else []
            self.add(at+.1, name+"离开了收容室。", [f], show, slack=4, theme="局面")
            if end:
                self.add(end["at"]+.1, name+"已经回到收容室。", [end], show, slack=4, theme="结果")
        elif kind == "melt_start":
            s = next((x for x in nearby if x["cmd"]=="agent.work" and x["room"]==f.get("creature") and x["actors"]), None)
            if s and end and end.get("how")=="worked" and end.get("agent") in s["actor_ids"]:
                self.add(end["at"]+.1,f"{s['target']}的房间开始倒计时。派去的{s['actors'][0]}已经开工，倒计时解除了。",
                         [f,s,end],focus(s),code=[SKILL+"145-156"],slack=5,theme="局面、决定与结果")
            elif end and end.get("how")=="explode" and f.get("creature") in self.day.rooms:
                self.add(end["at"]+.1, f"{self.day.rooms[f['creature']][0]}这间房的倒计时走完了。熔毁超时会扣能源。",
                         [f,end],[f"r{f['creature']}"],intro=["rule.explode"],slack=5,theme="代价",
                         code=[SOURCE+"CreatureModel.cs:496-500,648-664"])
        elif kind == "ordeal_start":
            wave = name.removesuffix("Ordeal") if name else ""
            attack = next((x for x in nearby if x["cmd"]=="agent.suppress" and x["params"].get("kind")=="ordeal"), None)
            if wave in BOSS:
                self.add(at+.1,BOSS[wave],[f],intro=["enemy."+wave],slack=4,until=limit,theme="局面")
            elif f.get("units") and wave in MONSTER:
                self.add(at+.1, f"{MONSTER[wave]}开始了。这一次，场上有{count(f['units'])}个敌人。",
                         [f],slack=3,until=limit,theme="局面")
            if attack:
                title = attack["target"].split("#")[0]
                if title in MONSTER.values():
                    self.add(attack["at"]+.1, f"这次派了{count(len(attack['actor_ids']))}名员工去对付{title}。",
                             [attack], focus(attack), slack=7, until=limit, theme="决定")
            if end and end["at"] - at > 5:
                self.add(end["at"]+.1, f"这一轮{MONSTER.get(wave,'考验')}结束了。",
                         [f,end], slack=3, theme="结果")

    def firsts(self):
        """同一瞬间涌进多间房时，首见说明依次排进侧栏空档。解说焦点优先。"""
        notes, busy = [], [(v["start"], v["end"]) for v in self.voice if v["targets"]]
        todo = {}
        def once(key, s, text, source):
            if key not in self.seen and key not in todo:
                todo[key] = (s, text, source)

        for s in self.day.steps:
            if not s["in_video"] or s["status"] not in ("受理","部分受理"):
                continue
            cmd, meta = s["cmd"], s.get("meta_id")
            if cmd == "agent.work" and s["work"] in JOBS:
                once("rule.energy", s, "常规工作结算时，每成功一箱就能获得一点能源。", SKILL+"297-317")
                once("job."+s["work"], s, JOBS[s["work"]], SKILL+"488-509")
            if cmd in ("agent.work","agent.kit","extract.choose") and isinstance(meta, int):
                label = s["target"]
                if meta in LOOK:
                    text = "“"+label+"”"+LOOK[meta]+"。"
                    source = (SOURCE+"OneBadManyGood.cs:14-37" if meta==100009 else
                              f"docs/wiki/abnormalities.json#id={meta}.desc")
                elif s["room"] in self.day.rooms:
                    department = self.day.rooms[s["room"]][2]
                    text = (f"“{label}”的收容室在{DEPT[department]}负责的区域。" if department in DEPT else
                            f"“{label}”是这一天需要照看的收容对象。")
                    source = self.day.rooms[s["room"]][1]
                elif cmd=="extract.choose":
                    text, source = f"“{label}”是这次抽取选中的收容对象。",s["ref"]
                else:
                    continue
                once("creature."+str(meta), s, text, source)
            if s["rule"] == "melt_pick":
                once("rule.melt_room", s, "房间开始倒计时后，派人进去开工就能解除这次熔毁。", SKILL+"145-156")
            if cmd == "agent.suppress":
                typ = s["hostile"].get("ordealType")
                if typ:
                    name = MONSTER.get(typ, "编号"+str(s["params"].get("target")))
                    blurb, source = ENEMIES.get(typ, (f"{name}是这轮考验中要对付的敌人。", s["ref"]))
                    once("enemy."+typ, s, blurb, source)
            if s["action"] == "上盾":
                once("rule.shield", s, "护盾按颜色抵挡对应的伤害。", SOURCE+"GlobalBullet/GlobalBulletManager.cs:262-293")
            if s["action"] == "治疗":
                once("rule.heal", s, "治疗弹可以给员工补充生命或精神。", SOURCE+"GlobalBullet/GlobalBulletManager.cs:235-260")
        for key, (s, text, source) in todo.items():
            if len(text) > 40:
                self.omitted.append(dict(at=s["at"], text=text, why="初见文字过长", intro=[key]))
                continue
            length = max(4.3, round(glyphs(text)/5+.8, 2))
            t = round(s["at"]+.1, 2)
            for a, b in sorted(busy):
                if t + length + .2 <= a:
                    break
                t = max(t, round(b+.2, 2))
            if t + length > self.duration:
                self.omitted.append(dict(at=s["at"], text=text, why="初见留白不足", intro=[key]))
                continue
            stop = round(t+length, 2)
            notes.append(dict(start=t, end=stop, first=s["at"], concept=key, text=text, ref=s["ref"], code=source))
            busy.append((t, stop))
            self.seen.add(key)
        return notes

    def fill(self):
        """补讲：空档里按时间顺序讲每一步，谁去哪间、做什么、为什么、结果几箱。句子里的数全部取自当步日志。"""
        long = self.duration > 1500
        quiet = 11 if long else 16
        pct = lambda p: f"百分之{number(round(p*100))}"
        batches, last = [], None
        for s in self.day.steps:
            if not s["in_video"] or s["status"] != "受理" or not s["actors"]:
                continue
            key = (s["action"], s["rule"])
            if last and last[0] == key and s["at"]-last[1][0]["at"] < 2 and s["rule"] not in ("pick_work","melt_pick"):
                last[1].append(s)
            else:
                last = (key, [s])
                batches.append(last)
        plenty, k, trips = {}, 0, {}
        for (action, rule), batch in batches:
            s = batch[0]
            at, who, f = max(x["at"] for x in batch), s["actors"][0], s["facts"] or {}
            n = len({i for x in batch for i in x["actor_ids"]})
            people = who if n == 1 else f"{who}等{count(n)}人"
            options, theme, slack, sources = [], "决定", 6, batch
            if rule == "pick_work" and s.get("actual_work") and s["job"] and "p" in f and "expected_boxes" in f:
                trips[(who, s["target"])] = trip = trips.get((who, s["target"]), 0) + 1
                same = s["button"] == s["actual_work"]
                room, job, p, box = s["target"], s["job"], f["p"], number(round(f["expected_boxes"]))
                cubes = number(f["cubes"])
                bad = [r for r in f.get("rejected_same_agent", ()) if r[1] == s["room"] and r[2] in WORK and r[2] != s["work"]]
                worse = min(bad, key=lambda r: r[3]) if bad else None
                if worse and worse[3] < p-.1:
                    options.append(f"{who}去{room}做{job}。换成{WORK[worse[2]]}，每箱成功率只有{pct(worse[3])}，{job}有{pct(p)}。")
                elif worse and "counter drop" in str(worse[4]):
                    options.append(f"{who}去{room}做{job}。没选{WORK[worse[2]]}，是因为那样更容易让这间房的计数往下掉。")
                if f.get("drop", 0) >= .25:
                    options.append(f"{who}去{room}做{job}，每箱成功率{pct(p)}。计数大约有{pct(f['drop'])}的可能往下掉，要留意。")
                elif f.get("drop", 1) < .02:
                    options.append(f"{who}去{room}做{job}。算下来预计{box}箱，计数基本不会掉。")
                if not same:
                    options.append(f"{who}去{room}做{job}。按钮换过位置，这次要按标着{WORK[s['button']]}的那个。")
                if trip > 1:
                    options.append(f"{who}第{number(trip)}次去{room}，还是做{job}。" if same else f"{who}第{number(trip)}次去{room}。想做{job}，按的是标着{WORK[s['button']]}的按钮。")
                options += [f"{room}交给{who}，做{job}。{cubes}箱里预计能成{box}箱。", f"{who}去{room}，做{job}，每箱成功率{pct(p)}。",
                            f"接着是{room}。{who}进去做{job}，预计拿{box}箱。"]
                fin = s.get("finish")
                if fin and fin["success"] is not None and fin.get("max"):
                    ok, top = fin["success"], fin["max"]
                    tail = "一箱没丢。" if ok == top else "比预计的好。" if ok > round(f["expected_boxes"]) else "比预计的少。" if ok < round(f["expected_boxes"]) else "和预计的一样。"
                    plenty[s["id"]] = (fin, f"{who}从{room}出来了，{number(top)}箱成了{number(ok)}箱，{tail}" if trip == 1 else f"{who}这是第{number(trip)}趟，{number(top)}箱成了{number(ok)}箱，{tail}")
            elif rule == "PREPOS":
                options += [f"{people}先站进自己要做的收容室。敌人来了，就在里面直接开工，不用再走路。", f"{people}提前到房间里等候。"]
            elif rule == "melt_pick" and s["job"]:
                options.append(f"{s['target']}在倒计时，{who}赶过去做{s['job']}。")
                theme = "险情"
            elif rule == "plan_equip":
                why = {"同级优先抵抗白伤": "同一级的护甲里，优先挑能挡精神伤害的", "优先估计输出高的武器": "武器先挑估计伤害高的"}.get(s["why"], s["why"])
                options.append(f"给{people}换上{s['target'][2:]}。{why}。" if n == 1 else f"给{people}换装。{why}。")
            elif rule and rule.startswith("assign") or rule == "stations.black":
                options.append(f"{people}分到{s['target']}那边。" + ("哪个部门人最少，就先补哪个。" if rule == "assign.min" else "黑色收尾人一来，就近迎击。" if rule == "stations.black" else ""))
            elif action == "升级":
                options.append(f"用脑啡肽给{people}提升属性。{who}是{s['target']}。")
            elif rule in ("hp","dusk.heal"):
                options.append(f"{people}生命偏低，打一发治疗弹。" if rule == "hp" else f"大战前，先给{people}补足生命。")
            elif rule == "mental":
                options.append(f"{people}精神偏低，打一发恢复精神的子弹。")
            elif action == "上盾":
                options.append({"fixer.cover": f"给{people}加上{s['target']}，掩护撤退。", "fixer.wave": f"好几个人精神在往下掉，先给{people}套上{s['target']}。",
                                "resist_r": f"大敌出现，先给血少的{who}套上{s['target']}。"}.get(rule, f"给{people}加上{s['target']}。"))
            elif action == "唤醒":
                options.append(f"{who}失控了，连续点击，尝试叫醒。")
                theme = "险情"
            elif action == "镇压":
                foe = re.sub(r"#\d+$", "", s["target"])
                options += [f"派{people}去打{foe}。{s['why']}。", f"{people}迎击{foe}。"]
            elif rule == "FIXER-REST" or action == "撤回休整":
                options += [f"{people}撤下来休整。" + ("大战前先把状态补满。" if rule == "PRE-DUSK-HEAL" else ""), f"让{people}回部门恢复，回满了再上。"]
            elif action in ("躲避", "停手"):
                why = {"PREHIDE": "考验可能要来了，先躲开主厅", "FIXER-HIDE": "这些人不参战，先躲开收尾人", "FIXER-OUT": "打不了的先退出战斗", "CLAW-OUT": "没编进这一轮的，先离开战场",
                       "claw.hold": "算下来这一轮打不完，先停手", "FIXER-PRAY": "收尾人要祈祷，这时打它会反弹伤害，先停手"}.get(rule, "避开场上的威胁")
                options += [f"{people}{'停手' if action == '停手' else '撤开'}。{why}。"]
            for t in options[k % len(options):] + options[:k % len(options)] if options else ():
                if normalize(t) not in self.said and self.quiet(at, t, quiet, slack) and self.add(at+.1, t, sources, focus(s), slack=slack, theme=theme):
                    k += 1
                    break
        for sid, (fin, t) in plenty.items():
            s = self.day.steps[int(sid[1:])-1]
            if self.quiet(fin["at"], t, quiet, 2):
                self.add(fin["at"]+.1, t, [s, fin], focus(s), slack=2, theme="结果")
        self.omitted = [o for o in self.omitted if o.get("why") != "留白不足"] + self.omitted[-40:]

    def quiet(self, at, text, gap, slack):
        """前后都留够安静时间才补讲，免得从头说到尾。"""
        end = at + slack + speech_seconds(text)
        return all(v["end"]+gap <= at+slack or v["start"] >= end+gap*.4 for v in self.voice)

    def finish(self, edits=None):
        replaced = edits and self.edit(edits)
        if not replaced:
            if not any(v["theme"]=="目标" for v in self.voice):
                self.goal()
            self.important()
            self.fill()
        self.voice.sort(key=lambda x: x["start"])
        for i, v in enumerate(self.voice, 1):
            v["cue"] = f"V{i:03d}"
            v["hold"] = round(v["end"]-v["start"],2)
        self.notes = self.firsts()
        return self


LOOK.update({
    100052: "总是带着一副笑脸", 100060: "长着羊角，身上还有几只眼睛",
    100103: "的故事从一把猎枪开始", 100057: "身上有刺，员工把接触它叫作信任游戏",
    100034: "的档案讲的是一场脱发危机", 100048: "在档案里是一位流着黑色眼泪的骑士",
})
ENEMIES = {
    "FixerWhite": ("白色收尾人祈祷时，会把伤害反弹给攻击者。", SOURCE+"FixerWhite.cs:96-116"),
    "FixerClaw": ("爪使用蓝色胶囊时，累计受伤超过两百就会被打断。", SOURCE+"FixerClaw.cs:510-555"),
    "FixerBlack": ("黑色收尾人是这套打法优先迎击的敌人。", "client/lobotomy_ctl/play/kether.py:615,1068-1087"),
    "FixerRed": ("红色收尾人会发射激光，要留意同一高度的员工。", "client/lobotomy_ctl/play/kether.py:674-705"),
}


def make_script(day, previous=(), edits=None):
    sample = BASE / "edits" / f"run{day.meta['run']}-day{day.meta['day']:02d}.json"
    if not edits and sample.exists() and day.meta["mode"] == "排练":
        edits = sample
    return Script(day, previous).finish(edits)


def export_script(script, dest):
    day = script.day.meta
    rows(dest / "voice.jsonl", script.voice)
    rows(dest / "camera.jsonl", ({k: v[k] for k in ("cue","start","end","hold","targets","source")}
                                for v in script.voice))
    rows(dest / "firsts.jsonl", script.notes)
    save(dest / "omitted.json", script.omitted)
    save(dest / "seen.json", sorted(script.seen))
    header = [f"# 第 {script.d} 天｜{day['title']}", "",
              f"{day['mode']}时间轴。按每秒 4.5 字留出换气。只读引文。时间、焦点和出处供后期用。", ""]
    if day["mode"] == "排练":
        header.extend(["排练用的旧记录含调速。以下是原速排练时间窗，不能直接套到另一局录像。", ""])
    for v in script.voice:
        show = "、".join(t["label"] for t in v["targets"]) or "全景"
        header += [f"### {v['cue']}　{stamp(v['start'])} – {stamp(v['end'])}　{v['theme']}", "",
                   f"> {v['text']}", "", f"标注 {show}　·　{v['author']}　·　{'，'.join(v['refs'] + v['code'])}", ""]
    (dest / "script.md").write_text("\n".join(header), encoding="utf8")
