"""暗黑地牢：只读存档和游戏资料，把画面上本来就看得到的东西变成文字（房间、血量、压力、敌人资料）。从不写游戏文件。"""
import functools
import glob
import json
import math
import re
import struct
import time
from pathlib import Path

import config

GAME = config.game_dir("DarkestDungeon")
SAVES = str(config.steam() / "userdata/*/262060/remote/profile_*")
NOWHERE = 1701736302  # 存档里表示“没有”的区域号


def parse(b):
    """游戏的二进制 JSON（DSON）。"""
    if b[:4] != b"\x01\xb1\x00\x00":
        raise ValueError("不是 DSON")
    h = struct.unpack_from("<16I", b, 0)
    m1off, nfld, m2off, dlen, doff = h[6], h[11], h[12], h[14], h[15]
    fields = [struct.unpack_from("<iII", b, m2off + i * 12) for i in range(nfld)]
    ends = sorted(f[1] for f in fields) + [dlen]
    import bisect
    at = [0]

    def walk():
        _, off, info = fields[at[0]]
        at[0] += 1
        nlen = (info >> 2) & 0x1ff
        name = b[doff + off: doff + off + nlen - 1].decode("utf-8", "replace")
        if info & 1:
            kids = struct.unpack_from("<iIII", b, m1off + ((info >> 11) & 0xfffff) * 16)[2]
            return name, dict(walk() for _ in range(kids))
        start, end = off + nlen, ends[bisect.bisect_right(ends, off)]
        if end - start == 1:
            v = b[doff + start]
            return name, bool(v) if v < 2 else chr(v)
        raw = b[doff + ((start + 3) & ~3): doff + end]
        if len(raw) >= 4:
            n = struct.unpack_from("<I", raw)[0]
            if len(raw) >= 8 and 4 + n == len(raw) and raw[4:8] == b"\x01\xb1\x00\x00":
                return name, parse(raw[4:])
            if n and 4 + n == len(raw) and raw[-1] == 0:
                return name, raw[4:-1].decode("utf-8", "replace")
            if len(raw) == 4:
                real = "hp" in name or name in ("m_Stress",)
                return name, struct.unpack("<f" if real else "<i", raw)[0]
            if 4 + 4 * n == len(raw):
                return name, list(struct.unpack_from("<%di" % n, raw, 4))
        return name, raw.hex() if raw else b[doff + start: doff + end].hex()

    out = {}
    while at[0] < nfld:
        k, v = walk()
        out[k] = v
    return out


def folder():
    found = glob.glob(SAVES + r"\persist.game.json")
    if not found:
        raise OSError("没找到暗黑地牢的存档")
    return Path(max(found, key=lambda f: Path(f).stat().st_mtime)).parent


def load(name):
    """读一个存档文件；游戏正在写的时候重试。"""
    for i in range(8):
        try:
            return parse((folder() / f"persist.{name}.json").read_bytes())["base_root"]
        except (OSError, ValueError, struct.error, IndexError, KeyError):
            if i == 7:
                raise
            time.sleep(0.15)


@functools.lru_cache(maxsize=None)
def names():
    """游戏自带的简体中文名（英雄职业、技能、怪物技能、种类），第一次读完缓存在工作目录。"""
    cache = Path.cwd() / "dd_names2.json"
    try:
        return json.loads(cache.read_text("utf-8"))
    except (OSError, ValueError):
        pass
    out = {}
    for f in glob.glob(str(GAME / "localization" / "*.string_table.xml")) + glob.glob(str(GAME / "dlc" / "*" / "localization" / "*.string_table.xml")):
        s = Path(f).read_text("utf-8", errors="replace")
        for part in re.findall(r'<language id="schinese">(.*?)</language>', s, re.S):
            for k, v in re.findall(r'id="([^"]*)"><!\[CDATA\[(.*?)\]\]>', part, re.S):
                if k.startswith(("hero_class_name_", "combat_skill_name_", "str_monster_skill_", "enemy_type_name_", "str_curio_title_", "str_curio_content_",
                                 "str_obstacle_", "str_inventory_title_", "str_affliction_name_", "str_virtue_name_", "str_quirk_name_", "town_quest_", "dungeon_name_")):
                    out[k] = v
    cache.write_text(json.dumps(out, ensure_ascii=False), "utf-8")
    return out


@functools.lru_cache(maxsize=None)
def info(kind, ident):
    """heroes/monsters 的资料文件内容。"""
    for pat in (GAME / kind / "**" / f"{ident}.info.darkest", GAME / "dlc" / "*" / kind / "**" / f"{ident}.info.darkest",
                GAME / "dlc" / "*" / "features" / "*" / kind / "**" / f"{ident}.info.darkest"):
        found = glob.glob(str(pat), recursive=True)
        if found:
            return Path(found[0]).read_text("utf-8", errors="replace")
    return ""


@functools.lru_cache(maxsize=None)
def table(folder_name, key):
    out = {}
    for f in glob.glob(str(GAME / folder_name / "*.json")) + glob.glob(str(GAME / "dlc" / "*" / folder_name / "*.json")):
        try:
            out.update({x["id"]: x for x in json.loads(Path(f).read_text("utf-8-sig")).get(key, [])})
        except (ValueError, KeyError):
            continue
    return out


def max_hp(h):
    """护甲基础血 ×（1 + 怪癖、折磨/美德、饰品里的生命上限加减）。"""
    cls = h["heroClass"]
    base = int(re.search(r'armour: \.name "%s_armour_%d".*?\.hp (\d+)' % (cls, h["armour_rank"]), info("heroes", cls)).group(1))
    quirks, traits, buffs = table("shared/quirk", "quirks"), table("shared/trait", "traits"), table("shared/buffs", "buffs")
    worn = table("trinkets", "entries")
    mine = [b for q in h.get("quirks", {}) for b in quirks.get(q, {}).get("buffs", [])]
    mine += [b for t in (h.get("affliction_type_id"), h.get("virtue_type_id")) if t for b in traits.get(t, {}).get("buff_ids", [])]
    mine += [b for t in ((h.get("trinkets") or {}).get("items") or {}).values() for b in worn.get(t.get("id"), {}).get("buffs", [])]
    add, more = 0.0, 1.0
    for b in (buffs.get(i, {}) for i in mine):
        if b.get("stat_sub_type") == "max_hp":
            if b.get("stat_type") == "combat_stat_add":
                add += b["amount"]
            else:
                more += b["amount"]
    return base * more + add


def ailments(actor):
    text = json.dumps(actor.get("actor_dot") or {}).lower()
    return (["流血"] if "bleed" in text else []) + (["腐蚀"] if "poison" in text else []) + (["眩晕"] if actor.get("stunned") else [])


def heroes(raid, roster):
    """队伍，按站位从前（我1）到后。"""
    out = []
    for rank, g in enumerate(raid["party"]["heroes"], 1):
        h = roster["heroes"][str(g)]["hero_file_data"]["raw_data"]["base_root"]
        a, top = h["actor"], max_hp(h)
        hp = a["current_hp"]
        out.append({"id": g, "rank": rank, "name": a["name"], "cls": h["heroClass"], "data": h,
                    "cn": names().get("hero_class_name_" + h["heroClass"], h["heroClass"]),
                    "hp": max(0, round(top)) if hp > top - 0.05 else max(0, math.floor(hp + 0.001)), "max": round(top),
                    "stress": int(h["m_Stress"]), "ail": ailments(a),
                    "quirks": {word("str_quirk_name_" + q, q) for q in h.get("quirks", {})}})
    return out


def enemies(raid):
    """敌人，按从前到后；slot 是画面上从中间往右数第几格（大个子占两格）。"""
    out, slot = [], 1
    for e in ((raid.get("battle") or {}).get("enemies") or {}).values():
        d = e["data"]
        a, text = d["actor"], info("monsters", d["monster_class"])
        size = re.search(r"display:.*?\.size (\d+)", text)
        top = re.search(r"stats:.*?\.hp (\d+)", text)
        size = int(size.group(1)) if size else 1
        out.append({"id": d["battle_guid"], "cls": d["monster_class"], "name": a["name"], "info": text, "slot": slot, "size": size,
                    "hp": math.floor(a["current_hp"] + 0.001), "max": int(top.group(1)) if top else None, "ail": ailments(a)})
        slot += size
    return out


def hero_line(h):
    return f"我{h['rank']} {h['name']}({h['cn']}) 血{h['hp']}/{h['max']} 压力{h['stress']}" + (" " + "、".join(h["ail"]) if h["ail"] else "")


def enemy_line(e):
    at = f"{e['slot']}、{e['slot'] + 1}" if e["size"] == 2 else str(e["slot"])
    return f"敌方第{at}格 {e['name']} 血{e['hp']}/{e['max'] or '?'}" + (" " + "、".join(e["ail"]) if e["ail"] else "")


def resists(e):
    """敌人资料面板里的防御、闪避、速度、抗性。"""
    def stat(key):
        found = re.search(r"stats:.*?\.%s ([\d.]+%%?)" % key, e["info"])
        return found.group(1) if found else None
    prot = stat("prot")
    out = {"防御": None if prot is None else f"{round(float(prot.rstrip('%')) * (1 if '%' in prot else 100))}%",
           "闪避": (stat("def") or "").rstrip("%") or None, "速度": stat("spd"),
           "抗性": {cn: f"{int(float(stat(k).rstrip('%')))}%" for cn, k in (("眩晕", "stun_resist"), ("腐蚀", "poison_resist"), ("流血", "bleed_resist"),
                                                                        ("减益", "debuff_resist"), ("位移", "move_resist")) if stat(k)}}
    return {k: v for k, v in out.items() if v}


def foe_full(e):
    """鼠标停在敌人身上时资料面板里的内容。"""
    n, text = names(), e["info"]
    stat = lambda key: (re.search(r"stats:.*?\.%s ([\d.]+)" % key, text) or [None, "?"])[1]
    pct = lambda key: "?" if stat(key) == "?" else str(int(float(stat(key)))) + "%"
    prot = stat("prot")
    kind = re.search(r'enemy_type: \.id "(\w+)"', text)
    skills = dict.fromkeys(re.findall(r'^(?:combat_)?skill: \.id "(\w+)"', text, re.M))
    return (enemy_line(e).replace(" 血", f"（{n.get('enemy_type_name_' + kind.group(1), kind.group(1)) if kind else '?'}） 血")
            + f" 防御{'?' if prot == '?' else round(float(prot) * (1 if '%' in prot else 100))}% 闪避{pct('def')[:-1]} 速度{stat('spd')}"
            + f"；抗性 眩晕{pct('stun_resist')} 腐蚀{pct('poison_resist')} 流血{pct('bleed_resist')} 减益{pct('debuff_resist')} 位移{pct('move_resist')}"
            + "；技能 " + "、".join(n.get("str_monster_skill_" + s, s) for s in skills))


def skills(hero):
    """英雄面板上 1～4 号技能：中文名、要站在我几、能打敌方/给自己人哪几格。"""
    text, picked = info("heroes", hero["cls"]), hero["data"]["skills"]["selected_combat_skills"]
    out, seen = [], set()
    for line in re.findall(r"^combat_skill: (.*)$", text, re.M):
        ident = re.search(r'\.id "(\w+)"', line).group(1)
        modes = re.search(r"\.valid_modes ([a-z ]+?)(?: \.|$)", line)  # 咒缚者人形、兽形各一套
        mode = "beast" if hero["data"]["actor"].get("current_mode_id") else "human"
        if ident in seen or ident not in picked or modes and mode not in modes.group(1).split():
            continue
        limit = re.search(r"\.per_battle_limit (\d+)", line)
        seen.add(ident)
        launch = re.search(r"\.launch (\d+)", line)
        target = re.search(r"\.target ([@~?]*)(\d*)", line)
        mark, spots = (target.group(1), target.group(2)) if target else ("", "")
        out.append({"name": names().get(f"combat_skill_name_{hero['cls']}_{ident}", ident), "limit": int(limit.group(1)) if limit else 0,
                    "launch": sorted(int(c) for c in launch.group(1)) if launch else [1, 2, 3, 4],
                    "friend": "@" in mark, "all": "~" in mark, "target": sorted(int(c) for c in spots)})
    return out


def skill_text(k, i):
    where = lambda side, ns: side + "/".join(map(str, ns))
    aim = "自己" if not k["target"] else ("我方" if k["friend"] else "敌方") + "/".join(map(str, k["target"])) + ("（一次打全部）" if k["all"] else "")
    return f"技能{i}「{k['name']}」站{where('我', k['launch'])}可用，对{aim}" + (f"（每场限 {k['limit']} 次）" if k["limit"] else "")


def why_grey(k, i, rank, foes):
    if rank not in k["launch"]:
        return f"技能{i}「{k['name']}」灰：要站在 我{'/'.join(map(str, k['launch']))}，现在是我{rank}"
    if k["target"] and not k["friend"] and not any(set(k["target"]) & set(range(e["slot"], e["slot"] + e["size"])) for e in foes):
        return f"技能{i}「{k['name']}」灰：只能打敌方第 {'/'.join(map(str, k['target']))} 格，那里现在没人"
    if k["limit"]:
        return f"技能{i}「{k['name']}」灰：每场限用 {k['limit']} 次，这场用完了"
    return f"技能{i}「{k['name']}」灰：位置和目标都对，原因读不出来（悬停图标看说明）"


def word(key, fallback):
    return names().get(key, fallback)


def hashed(text):
    """游戏里字符串 ID 的哈希。"""
    h = 0
    for c in text.encode():
        h = (h * 53 + c) & 0xffffffff
    return h - (1 << 32) if h >= 1 << 31 else h


@functools.lru_cache(maxsize=None)
def props():
    """奇物、障碍：哈希 → (中文名, 说明)。"""
    import csv
    out = {}
    for f in glob.glob(str(GAME / "curios" / "curio_props.csv")) + glob.glob(str(GAME / "dlc" / "*" / "curios" / "curio_props.csv")):
        for row in csv.reader(Path(f).read_text("utf-8-sig", errors="replace").splitlines()):
            if len(row) > 3:
                out[hashed(row[0])] = (word("str_curio_title_" + row[3], {"sack": "麻袋", "crate": "板条箱", "sconce": "壁灯", "ancestors_knapsack": "先祖的背包", "incursion_knapsack": "背包", "discarded_pack": "丢弃的背包"}.get(row[3], row[0])), word("str_curio_content_" + row[3], ""))
    for k in names():
        m = re.match(r"str_obstacle_(\w+)_title$", k)
        if m:
            out[hashed(m.group(1))] = (names()[k], names().get(f"str_obstacle_{m.group(1)}_description", ""))
    return out


def item_name(it):
    return word(f"str_inventory_title_{it['type']}{it['id']}", it["id"] or it["type"])


def things(slots):
    """物品栏/战利品里的东西：[(格号, 名字, 数量, 原始条目)]。"""
    return [(int(i), item_name(it), it["amount"], it) for i, it in sorted((slots or {}).items(), key=lambda kv: int(kv[0]))]


def carried(raid):
    out = {}
    for _, name, n, _ in things(raid["party"]["inventory"]["items"]):
        out[name] = out.get(name, 0) + n
    return out


def snapshot():
    """战斗/走路时比对用：每个人的血、压力、状态。不在地牢里返回 None。"""
    if not load("game").get("inraid"):
        return None
    raid, roster = load("raid"), load("roster")
    return {"battle": bool(raid.get("inbattle")), "heroes": {h["id"]: h for h in heroes(raid, roster)},
            "enemies": {e["id"]: e for e in enemies(raid)} if raid.get("inbattle") else {}}


def diff(a, b):
    """两次快照之间发生了什么。"""
    if not a or not b:
        return ["队伍已经不在地牢里（任务结束或全灭）"] if a and not b else []
    said = []
    for i, e in a["enemies"].items():
        n, who = b["enemies"].get(i), f"敌方{e['slot']} {e['name']}"
        if n is None:
            if b["battle"]:
                said.append(f"{who} 死了/离场")
            continue
        if n["name"] != e["name"]:
            said.append(f"{who} 死了，原地剩{n['name']}(血{n['hp']})")
            continue
        if n["hp"] != e["hp"]:
            said.append(f"{who} 血 {e['hp']}→{n['hp']}")
        if set(n["ail"]) - set(e["ail"]):
            said.append(f"{who} 中了{'、'.join(set(n['ail']) - set(e['ail']))}")
        if n["slot"] != e["slot"]:
            said.append(f"{who} 挪到第{n['slot']}格")
    said += [f"新敌人：{enemy_line(n)}" for i, n in b["enemies"].items() if i not in a["enemies"] and a["battle"]]
    for i, h in a["heroes"].items():
        n, who = b["heroes"].get(i), f"{h['name']}"
        if n is None:
            said.append(f"{who} 死了")
            continue
        if n["hp"] != h["hp"]:
            said.append(f"{who} 血 {h['hp']}→{n['hp']}" + ("（濒死）" if n["hp"] == 0 else ""))
        if n["stress"] != h["stress"]:
            said.append(f"{who} 压力 {h['stress']}→{n['stress']}")
        if set(n["ail"]) - set(h["ail"]):
            said.append(f"{who} 中了{'、'.join(set(n['ail']) - set(h['ail']))}")
        for word_, changed in (("得了", n["quirks"] - h["quirks"]), ("没了", h["quirks"] - n["quirks"])):
            if changed:
                said.append(f"{who} {word_}特质/病「{'、'.join(sorted(changed))}」")
        if n["rank"] != h["rank"]:
            said.append(f"{who} 换到我{n['rank']}")
    if a["battle"] and not b["battle"]:
        said.append("战斗结束了")
    if b["battle"] and not a["battle"]:
        said.append("遇敌，开打了")
    return said


class Map:
    """地图：房间按从上到下、从左到右固定编号，整趟任务不变。"""

    def __init__(self):
        self.raid = load("raid")
        data = load("map")["map"]["static_dynamic"]
        self.static, self.known = data["static_save"]["base_root"]["areas"], data["areas"]
        self.key = {a["id"]: k for k, a in self.static.items()}
        self.rooms = sorted((k for k, a in self.static.items() if a["kind"] == 0), key=lambda k: self.pos(k)[::-1])
        self.num = {k: i for i, k in enumerate(self.rooms, 1)}
        self.ends = {}  # 走廊 → {房间: 走廊里挨着它的那一格}
        for k in self.rooms:
            for name, d in self.static[k].items():
                if name.startswith("door") and d["area_to"] != NOWHERE and d["area_to"] in self.key:
                    self.ends.setdefault(self.key[d["area_to"]], {})[k] = d["tile_to"]
        self.links = {k: {} for k in self.rooms}  # 房间 → {相邻房间: 走廊}
        for c, two in self.ends.items():
            if len(two) == 2:
                a, b = two
                self.links[a][b], self.links[b][a] = c, c
        self.here = self.key.get(self.raid["in_area"])
        self.tile = self.raid.get("areatile", 0)  # 换成地图上的第几格：reversed 的走廊是从另一头数的
        if self.here and self.known[self.here].get("reversed"):
            self.tile = len(self.static[self.here]["tiles"]) - 1 - self.tile
        self.last = self.key.get(self.raid.get("last_room_id"))
        door = self.raid.get("in_doorway") or {}
        self.door = self.key.get(door.get("area_to"))

    def pos(self, area, tile=0):
        t = self.static[area]["tiles"]
        return struct.unpack("<ff", bytes.fromhex(t[f"tile{tile}" if f"tile{tile}" in t else "tile0"]["mappos"]))

    def party(self):
        return self.pos(self.here, self.tile if self.static[self.here]["kind"] else 0)

    def visited(self, room):
        return self.known[room]["knowledge"] >= 3

    def on(self, area, tile):
        """这一格地图上画着什么图标：侦察过（2）或走过（3）才算；清掉、用过的 content 归零。"""
        t = self.known[area]["tiles"].get(f"tile{tile}")
        if not t or t["knowledge"] < 2:
            return ""
        return {1: "战斗", 3: "陷阱", 4: "障碍", 7: "奇物", 10: "战斗＋奇物"}.get(t["content"], "")

    def seen(self, area):
        return "＋".join(dict.fromkeys(v for n in self.known[area]["tiles"] if (v := self.on(area, int(n[4:])))))

    def walking(self):
        """在走廊里：(从哪间, 到哪间, 离目的地的门还有几格)；在房间里返回 None。"""
        if not self.here or self.static[self.here]["kind"] == 0:
            return None
        two = self.ends.get(self.here, {})
        ahead = [r for r in two if r != self.last]
        if not ahead:
            return None
        to = ahead[0]
        frm = next((r for r in two if r != to), None)
        return frm, to, abs(self.tile - two[to])
