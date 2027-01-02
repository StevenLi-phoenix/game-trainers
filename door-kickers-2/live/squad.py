"""按人下意图：说“谁、到哪扇门哪一侧、怎么开门、往里扔什么、进去看哪里”，走位和坐标由这里和游戏算。

    1: to 3 -7 left, kick, flash, enter right, face 5 -2
    2: to 3 -7 right, wait A, enter left
    all: stop

地方都用地图上的坐标说（米，北在上，x 向东，z 向南），点在门、窗、人身上就是指它，没有门号和房间号。方位写 N NE E SE S SW W NW。
一行一个人，步骤用逗号隔开，写完立刻执行；行首加 + 是接在现有路线后面，不加是马上换成新命令。步骤见 STEPS。
命令、回话、战报都是英文。几个控制者各开一个 Squad，各管各的人。只做玩家在游戏里做得到的事：不替人掐时机自动开火、自动引爆、自动喊口令。
"""
import json
import math
import re
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import chart
from client import Game, Refused
import gearinfo
import watchmap

STEPS = """One line per trooper: "1: step, step, ..."  ("1,3: ...", "all: ...", "+1: ..." appends to the current path)
Everything is a point on the map: x z in metres, read off the grid of chart(). There are no door or room names.
A point on a door, window or person (within 0.8 m) means that door, window or person. Leave the point out and it is the door or window at hand.
AIMPOINT = x z | enemy id | N NE E SE S SW W NW
MOVE
  path x z x z ...     draw the route yourself, point by point, exactly as written. This is the main way to move
  to x z [left|right]     the tool draws the route: along the walls, out of the lanes in front of doors and windows
      on a door or window: stand beside it, on your own side; left/right as he faces it
  enter [x z] [left|right]     through the door or window, off the doorway at once, along the wall into that corner. None = cross to the side away from where he stood
      a point that is no door: go through the one at hand to that point
  path|to|enter ... facing AIMPOINT     keep the gun on it for that leg. Legs can differ: path 1 2 facing 4 -3, path 3 2 5 2 facing NE
  climb [x z]     through a window; tables, sinks and low fences are vaulted on the way by themselves; vault x z forces a straight line over one
  extract     go to the extraction zone
  hold | release     stand still, path and later actions are kept | go on
  stop     cancel the current action and every order; drop kick     cancels only that action
DOORS, WINDOWS, WALLS
  breach [x z]     kicks an unlocked door, picks the right tool for a locked one
  kick open close lockpick lockgun crowbar hammer shotgun cutter torch steel spycam [x z]     a specific way
  smash [x z]     clear glass, curtains and obstacles
  plant x z     set a charge on the door, window or wall there; he waits. detonate = blow it, when you say so
THROW, SHOOT
  flash frag stinger smoke molotov [x z | enemy id] [left|right] [from x z]     on a door or window: in through it
      a closed door: he stands beside it, opens it and side-throws; left/right picks the side, from x z picks the spot
      nobody ever throws from inside a doorway or square in front of it: if no covered spot works, the step fails and says what does
  grenade AIMPOINT, rocket AIMPOINT     grenade launcher, rocket launcher
  suppress AIMPOINT     sustained fire (machine gunner)
  mountgun [id]     use a fixed machine gun, walking away leaves it
  reload, primary, secondary
  fire     silent troopers on target fire now
LOOK
  coverage()  coverage("A")  coverage("end")     (a function, not a step) picture of what the squad watches right now, when they wait for a code, or after all orders
  look AIMPOINT     turn the gun there once
  face AIMPOINT     keep aiming at that exact point while moving. Put it where the enemy will show up, at his distance, not just in his direction:
      on a point too close the gun swings off as he walks, and he has to turn before he can fire
  strafe AIMPOINT     keep that direction; unlock
STATE
  run walk crouch stand silent loud sync unsync cautious bold
      run = sprint, he does not fire until he walks again: never run past enemies, they stay behind him and shoot him in the back
      silent = hold fire until fire or a code; sync = walk at the pace of the synced men near him
      cautious (on at every start) = stop and shoot when an enemy is in sight, then walk on; bold = keep walking while shooting
  disguise     undercover troopers hide their guns
PEOPLE, OBJECTIVES  (no id = the nearest)
  secure [id]     untie a hostage, he then follows; follow, unfollow, sendout [id]; arrest [id]; persuade [id]     a civilian points out enemies; scatter [id]
  defuse, sabotage, use [id]
CODES: how several men move as one
  wait A|B|C|D|clear     wait here for the code, or until no enemy is in sight
  kick 3.1 -7 on A     works after any step: get there, get ready, act when the code is given
  watch() tells you when everybody waiting for a code is in position; then you call code("A")
  a stack on a door at 3.1 -7:   1: to 3.1 -7 left, kick on A, enter right    2: to 3.1 -7 right, flash on A, enter left on B
Lines with only states, looks, reload, weapon switch, detonate, hold or drop act at once, in the order written, and keep the path; together with moves they run in order.
Any such action ends the aim he is holding, as in the game: write "5: reload, face 3 -7". Only "all: silent|loud|cautious|bold" leaves every aim alone.
Other lines: "hostage 231: stay | leave"    "sniper: fire | aim 212 | watch x z\""""

DOOR = {"breach": 0, "kick": 20, "open": 21, "close": 22, "lockpick": 30, "lockgun": 31, "crowbar": 27, "steel": 28, "hammer": 29, "shotgun": 34, "cutter": 35, "torch": 37, "spycam": 26}
CHARGE = ("plant",)
THROW = {"flash": "Flash", "frag": "Frag", "stinger": "Stinger|Concussion|Bang", "smoke": "Smoke", "molotov": "Molotov"}
PERSON = {"secure": 44, "follow": 42, "unfollow": 43, "sendout": 45, "arrest": 41, "persuade": 46, "scatter": 47}
WHO = {44: lambda p: p["kind"] == 2 and not p["free"], 42: lambda p: p["free"] and not p["follow"], 43: lambda p: p["follow"], 45: lambda p: p["kind"] == 2 and p["free"],
       41: lambda p: p["gaveup"] and not p["free"], 46: lambda p: p["kind"] == 3, 47: lambda p: p["kind"] == 3}
THING = {"defuse": (33, 1), "sabotage": (38, 2), "use": (39, 3), "mountgun": (40, 4)}
THINGS = {1: "bomb", 2: "device", 3: "switch", 4: "fixed gun", 5: "charge"}
AIM = {"look": "look", "strafe": "strafe", "face": "face", "suppress": "suppress", "grenade": "launch", "rocket": "launch"}
MODE = {"run": "mode sprint 1", "walk": "mode sprint 0", "crouch": "mode crouch 1", "stand": "mode crouch 0", "silent": "mode silent 1", "loud": "mode silent 0", "sync": "mode sync 1", "unsync": "mode sync 0",
        "cautious": "mode wait 1", "bold": "mode wait 0", "reload": "act 1", "primary": "gun 1", "secondary": "gun 5", "unlock": "unlook", "disguise": "act 3", "detonate": "detonate", "hold": "hold 1", "release": "hold 0"}
ROE = {"silent": ("silent", 1), "loud": ("silent", 0), "cautious": ("wait", 1), "bold": ("wait", 0)}
ACTS = {1: "reload", 2: "switch", 3: "disguise", 7: "wait", 8: "run", 9: "crouch", 10: "silent", 11: "cautious", 12: "sync", 13: "vault", 14: "climb", 15: "grenade", 16: "rocket", 17: "suppress", 23: "throw", 24: "plant", 25: "detonate", 32: "smash",
        **{v: k for k, v in DOOR.items() if v}, **{v: k for k, v in PERSON.items()}, **{v[0]: k for k, v in THING.items()}}
GOALS = {1: "eliminate all hostiles", 2: "keep the hostages alive or bring them out; killing everyone is optional", 3: "defuse every bomb, eliminate all hostiles", 4: "arrest the target and bring him to the extraction zone",
         5: "save the hostages before the execution, eliminate all hostiles", 6: "escort the VIP to the extraction zone", 7: "find the VIP and bring him to the extraction zone", 8: "destroy the devices, get everyone to the extraction zone",
         9: "rescue the survivors, return to the extraction zone", 10: "destroy the devices, return to the extraction zone", 11: "rescue the survivors and destroy the devices, return to the extraction zone"}
ENDS = {"clear_win": "WON: all hostiles eliminated", "hostage_win": "WON: hostages rescued", "hostage_win_all": "WON: all hostages rescued", "abduction_win": "WON: target in custody", "rescue_win": "WON: VIP extracted",
        "bomb_win": "WON: bombs defused, hostiles eliminated", "raid_win": "WON: target destroyed", "kc_win": "WON: target eliminated", "qrf_survivors_win": "WON: survivors retrieved", "qrf_sabotage_win": "WON: target destroyed",
        "qrf_survivors_sabotage_win": "WON: objectives completed", "hostage_lose": "LOST: a hostage was killed", "hostage_lose_all": "LOST: all hostages were killed", "team_killed": "LOST: whole team down", "target_killed": "LOST: the HVT was killed",
        "target_fled": "LOST: the HVT escaped", "bomb_lose": "LOST: the bomb went off", "raid_lose": "LOST: whole team down", "qrf_survivors_lose": "LOST: failed to retrieve survivors", "qrf_survivors_lose2": "LOST: whole team down",
        "qrf_sabotage_lose": "LOST: whole team down", "force_quit": "LOST: quit mid-mission"}
LEVELS = ["DEBUG", "INFO", "WARN", "ERROR"]
DID_WHAT = {1: "reload", 2: "weapon switch", 3: "disguise", 4: "look", 5: "strafe", 6: "aim at point", 7: "wait", 8: "sprint", 9: "crouch", 10: "silent", 11: "stop on contact", 12: "speed sync", 13: "vault", 14: "window jump", 15: "grenade launcher", 16: "rocket",
            17: "suppress", 20: "kick", 21: "open", 22: "close", 23: "throw", 24: "plant charge", 25: "detonation", 26: "spy camera", 27: "crowbar", 28: "feet of steel", 29: "hammer", 30: "lockpick", 31: "lockpick gun", 32: "clear window", 33: "defuse bomb",
            34: "shotgun breach", 35: "bolt cutter", 37: "torch", 38: "sabotage", 39: "interact", 40: "mount gun", 41: "arrest", 42: "follow me", 43: "stop following", 44: "secure hostage", 45: "send to exit", 46: "persuade", 47: "scatter civilians"}
KINDS = {0: "trooper", 1: "enemy", 2: "hostage", 3: "civilian", 4: "rescued hostage"}
DAMAGE = {0: "bullet", 1: "grenade", 2: "explosion", 3: "melee"}
DOING = {0: "switching weapon", 2: "throwing", 3: "firing", 4: "suppressing", 5: "opening door", 6: "closing door", 10: "reloading", 11: "planting charge", 12: "breaching", 13: "hammering door", 14: "melee", 15: "spy camera", 21: "surrendering",
         22: "arresting", 25: "clearing obstacle", 26: "opening curtain", 27: "vaulting", 28: "climbing window", 29: "interacting", 30: "defusing", 31: "shotgun breach", 32: "torch cutting", 33: "bolt cutting", 34: "dropping disguise", 35: "disguising",
         36: "waiting", 37: "sabotaging", 38: "kicking door", 39: "stunned", 40: "knocked back", 41: "persuading"}
STATE = (("sprint", "running"), ("crouch", "crouched"), ("silent", "silent"), ("sync", "sync"), ("wait", "cautious"), ("ready", "[ON TARGET, waiting for fire]"))
GO = {1: " A", 2: " B", 3: " C", 4: " D", 5: " clear", 6: " go"}
COMPASS = {"E": (1, 0), "W": (-1, 0), "S": (0, 1), "N": (0, -1)}
WAYS = ["E", "SE", "SE", "S", "SW", "SW", "W", "NW", "NW", "N", "NE", "NE"]  # 每格三十度，顺时针


def faces(mask):
    """掩体挡着哪几面。"""
    return "all sides" if mask == 4095 else "/".join(dict.fromkeys(WAYS[i] for i in range(12) if mask >> i & 1)) or "none"


def through(flags):
    """关着的门、围墙挡不挡视线和子弹：8 挡视线，2 挡子弹。"""
    return {0: " see and shoot through it", 8: " bullets go through, no view", 2: " see through, stops bullets"}.get(flags & 10, "")


def compass(word):
    """“NE” → 方向；不是方位就是 None。"""
    return tuple(sum(COMPASS[c][k] for c in word) for k in (0, 1)) if re.fullmatch("[NS]?[EW]?", word) and word else None


class Plan:
    """关卡的门、房间。"""

    def __init__(self, m):
        self.w, self.h, self.cell, self.title = m["w"], m["h"], m["cell"], Path(m["file"]).stem
        self.free = [c in "02" for c in m["grid"]]
        self.rescue, self.walls, self.goal = m["rescue"], [w for w in m["walls"] if w[5]], GOALS.get(m["goal"], "")
        # 扔得过去或打得穿的围墙：首尾相接的并成一段
        self.fences = []
        for _, x1, z1, x2, z2, _, flags, high, what in sorted(m["walls"], key=lambda w: (w[6], w[1], w[2])):
            if not flags & 4 or not (flags & 10) and not what.startswith("fence") or "Blocker" in what or high > 3 and flags & 2 or max(x2 - x1, z2 - z1) < 0.8 or "pole" in what:
                continue
            f = [x1, z1, x2, z2, flags & 10, high]
            while o := next((o for o in self.fences if o[4] == f[4] and o[0] - 0.4 <= f[2] and f[0] - 0.4 <= o[2] and o[1] - 0.4 <= f[3] and f[1] - 0.4 <= o[3]
                             and min(max(o[2], f[2]) - min(o[0], f[0]), max(o[3], f[3]) - min(o[1], f[1])) < 0.8), None):
                self.fences.remove(o)
                f = [min(o[0], f[0]), min(o[1], f[1]), max(o[2], f[2]), max(o[3], f[3]), f[4], max(o[5], f[5])]
            self.fences.append(f)
        cut = list(self.free)
        for d in m["doors"]:
            d["nx"], d["nz"] = (1, 0) if d["w"] < d["d"] else (0, 1)
            for i in self._box(d["x"], d["z"], 0.55 if d["nx"] == 0 else 0.13, 0.55 if d["nx"] else 0.13):
                cut[i] = False
        self.room = [0] * len(cut)
        whole = []  # 墙和门围起来的一整片
        for i in range(len(cut)):
            if cut[i] and not self.room[i]:
                cells, todo = [], [i]
                self.room[i] = -1
                while todo:
                    j = todo.pop()
                    cells.append(j)
                    x = j % self.w
                    for k in ((j - 1) if x else -1, (j + 1) if x < self.w - 1 else -1, j - self.w, j + self.w):
                        if 0 <= k < len(cut) and cut[k] and not self.room[k]:
                            self.room[k] = -1
                            todo.append(k)
                if len(cells) >= 6:
                    whole.append(cells)
        gates = set()  # 有门通进去的那几片；其余是墙外
        home = {j: n for n, cells in enumerate(whole) for j in cells}
        for d in m["doors"]:
            for s in (-1, 1):
                gates |= {home[j] for j in self._box(d["x"] + s * d["nx"] * 0.6, d["z"] + s * d["nz"] * 0.6, 0.5, 0.5) if j in home}
        gates |= {home[j] for p in self.rescue for j in self._box(*p, 0.5, 0.5) if j in home}
        parts = [(n not in gates, n, part) for n, cells in enumerate(whole) for part in [cells]]
        self.rooms = {r: part for r, (_, _, part) in enumerate(parts, 1)}
        self.whole = {r: n for r, (_, n, _) in enumerate(parts, 1)}  # 房间号 → 属于哪一整片；同一片里不用过门
        self.outside = {r for r, (out, _, _) in enumerate(parts, 1) if out}
        for r, part in self.rooms.items():
            for j in part:
                self.room[j] = r
        self.touch = {r: set() for r in self.rooms}  # 空地拆出来的相邻几块
        for i, r in enumerate(self.room):
            for k in (i + 1, i + self.w):
                if r > 0 and k < len(self.room) and self.room[k] not in (-1, 0, r) and (k != i + 1 or k % self.w):
                    self.touch[r].add(self.room[k]), self.touch[self.room[k]].add(r)
        self.doors = {}
        for n, d in enumerate(sorted(m["doors"], key=lambda d: (round(d["z"] / 3), d["x"])), 1):
            d["rooms"] = [self.room_at(d["x"] + s * d["nx"] * 0.6, d["z"] + s * d["nz"] * 0.6) for s in (-1, 1)]
            self.doors[n] = d
        self.windows = {}
        for n, d in enumerate(sorted(m["windows"], key=lambda d: (round(d["z"] / 3), d["x"])), 1):
            d["rooms"] = [next(filter(None, (self.room_at(d["x"] + s * d["fx"] * o, d["z"] + s * d["fz"] * o) for o in (0.7, 1.3, 1.9))), 0) for s in (-1, 1)]
            d["nx"], d["nz"] = d["fx"], d["fz"]
            self.windows[n] = d

    def _box(self, x, z, rx, rz):
        for a in range(math.floor((x - rx) / self.cell + self.w / 2), math.floor((x + rx) / self.cell + self.w / 2) + 1):
            for b in range(math.floor((z - rz) / self.cell + self.h / 2), math.floor((z + rz) / self.cell + self.h / 2) + 1):
                if 0 <= a < self.w and 0 <= b < self.h:
                    yield b * self.w + a

    def xz(self, i):
        return ((i % self.w) - self.w / 2 + 0.5) * self.cell, ((i // self.w) - self.h / 2 + 0.5) * self.cell

    def near(self, x, z, room=None, reach=1.5):
        """离这点最近、能站人的格子。"""
        best = None
        for i in self._box(x, z, reach, reach):
            if self.free[i] and self.room[i] > 0 and room in (None, self.room[i]):
                p = self.xz(i)
                d = math.dist(p, (x, z))
                if best is None or d < best[0]:
                    best = d, p
        return best and best[1]

    def room_at(self, x, z):
        p = self.near(x, z, reach=0.8)
        return self.room[next(self._box(*p, 0, 0))] if p else 0

    def opening(self, x, z):
        """这一点指的是哪扇门或窗：("door"|"window", 号)；附近没有就是 None。"""
        near = [(math.dist((x, z), (d["x"], d["z"])), k, n) for k, g in (("door", self.doors), ("window", self.windows)) for n, d in g.items()]
        return min(near)[1:] if near and min(near)[0] <= 0.8 else None

    def same(self, a, b):
        """两点在不在同一片里，不用过门就走得到。"""
        return self.whole.get(self.room_at(*a)) == self.whole.get(self.room_at(*b))

    def spot(self, room, corner=""):
        """房间里的站位：角、边，或离墙最远的中间。"""
        cells = [self.xz(i) for i in self.rooms[room]]
        cx, cz = sum(p[0] for p in cells) / len(cells), sum(p[1] for p in cells) / len(cells)
        if not corner:
            return min(cells, key=lambda p: math.dist(p, (cx, cz)))
        dx, dz = compass(corner)
        return max(cells, key=lambda p: (p[0] - cx) * dx + (p[1] - cz) * dz)

    def breach(self, spot, at, reach):
        """炸 spot 那里的墙：离它最近、这一侧走得到的位置。"""
        best, mine = None, self.whole.get(self.room_at(*at))
        for i in self._box(*spot, 1.2, 1.2):
            if self.room[i] <= 0:
                continue
            for step in (1, -1, self.w, -self.w):
                j, n = i + step, 1
                while n < 5 and 0 <= j < len(self.room) and not self.room[j]:
                    j, n = j + step, n + 1
                if not (1 < n < 5 and 0 <= j < len(self.room)) or self.room[j] == -1 or self.whole[self.room[j]] == self.whole[self.room[i]]:
                    continue
                a, b = self.xz(j), self.xz(i)
                x, z = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
                d = math.dist(spot, (x, z)) + (self.whole[self.room[j]] != mine)
                if best and d >= best[0] or any(math.dist((x, z), (g["x"], g["z"])) < 1.2 for g in [*self.doors.values(), *self.windows.values()]):
                    continue
                wall = next((w[0] for w in self.walls if w[1] - 0.2 < x < w[3] + 0.2 and w[2] - 0.2 < z < w[4] + 0.2), None)
                if wall and reach(a):
                    best = d, {"id": wall, "x": x, "z": z, "nx": abs(b[0] - a[0]) > 0.1, "nz": abs(b[1] - a[1]) > 0.1, "side": -1 if b[0] + b[1] > a[0] + a[1] else 1, "in": self.room[i], "stand": a, "cut": True}
        return best and best[1]

    def detour(self, a, b):
        """没有门通过去时，从 a 到 b 要翻哪几扇窗。"""
        a, b = self.room_at(*a), self.room_at(*b)
        todo, best = [(0, a, [])], {}
        while todo:
            n, room, path = todo.pop(0)
            if room == b:
                return path
            if room in best:
                continue
            best[room] = n
            todo += [(n, x, path) for x in self.touch.get(room, ())]
            for g, cost in ((self.doors, 0), (self.windows, 1)):
                for i, d in g.items():
                    if room in d["rooms"] and (g is self.doors or d["pass"]):
                        x = d["rooms"][d["rooms"][0] == room]
                        if x and x > 0:
                            todo.append((n + cost, x, path + [f"the window at ({d['x']:.1f},{d['z']:.1f})"] * cost))
            todo.sort(key=lambda t: t[0])
        return []

    def linked(self):
        """走得进去的房间；其余是墙外的空地。"""
        return set(self.rooms) - self.outside

    def jamb(self, p, opening):
        """贴在这扇门或窗的框边上：不正对洞口、不站进门框。走廊窄到没有别的藏身处时的站位。"""
        x, z = p[0] - opening["x"], p[1] - opening["z"]
        off, deep = abs(z * opening["nx"] - x * opening["nz"]), opening["side"] * (x * opening["nx"] + z * opening["nz"])
        return off >= 0.45 and 0.35 <= deep < 1.2

    def exposed(self, p, opening=None):
        """站在 p 是不是在挨打的位置：任何门窗的框里，或者正对着 opening（要往里扔东西、开着就能朝外打的那一个）。"""
        def where(d):  # 离中线多远、离墙面多远
            x, z = p[0] - d["x"], p[1] - d["z"]
            return abs(z * d["nx"] - x * d["nz"]), x * d["nx"] + z * d["nz"]
        if any(off < 0.6 and abs(deep) < 1.0 for off, deep in map(where, [*self.doors.values(), *self.windows.values()])):
            return True
        if not opening:
            return False
        off, deep = where(opening)
        deep *= opening["side"]
        return 0 <= deep < 6 and off < 0.55 + 0.3 * deep  # 门洞里看出来是个越远越宽的扇面

    def ways_in(self, people):
        """人不开任何门就能走到跟前的门窗，由近到远：这些都是进去的选择。"""
        out = []
        for name, group in (("door", self.doors), ("window", self.windows)):
            for d in group.values():
                near = [math.dist((m["x"], m["z"]), (d["x"], d["z"])) for m in people if self.room_at(m["x"], m["z"]) in d["rooms"]]
                if near and (name == "door" or d["pass"]):
                    out.append((min(near), f"{name} ({d['x']:.1f},{d['z']:.1f})" + (" LOCKED" if "locked" in d.get("what", "") else "")))
        return [text for _, text in sorted(out)]

    def table(self, people=()):
        """门、窗、矮墙都在哪。"""
        way = lambda d, s: ("E" if s * d["nx"] > 0 else "W") if d["nx"] else ("S" if s * d["nz"] > 0 else "N")
        out = [f"MISSION: {self.title}"] + [f"GOAL: {self.goal}"] * bool(self.goal)
        if ways := self.ways_in(people):
            out.append("WAYS IN you can walk up to from where you stand without opening anything: " + ", ".join(ways))
        out += [f"door ({d['x']:.1f},{d['z']:.1f})" + (" LOCKED" if "locked" in d["what"] else "") + through(d["flags"]) for d in self.doors.values()]
        out += [f"window ({d['x']:.1f},{d['z']:.1f})" + ("" if len(d["pass"]) == 2 else " cannot be climbed" if not d["pass"] else f" climbs only from the {way(d, next(iter(d['pass'])))} side") for d in self.windows.values()]
        out += [f"fence ({a:.1f},{b:.1f})-({c:.1f},{d:.1f}) {high:.1f}m high" + (" throw over it" if high < 3 else "") + through(flags) for a, b, c, d, flags, high in self.fences if min(c - a, d - b) < 1]
        return "\n".join(out + [f"extraction zone ({x:.1f},{z:.1f})" for x, z in self.rescue])


DOWN = "nothing sent: he is already down (he fell before this order reached him; the game does not wait while you plan). Check report()"


class Squad:
    def __init__(self, name="lead", mine=None):
        """mine 是归我管的队员号（1 起）；不写就是全部，也不独占。"""
        self.game, self.mine, self.hints, self.lines = Game(name), mine, {}, {}
        self.plans = {}  # 队员号 → 排指令时的位置朝向和指令本身，推某一刻的警戒范围用
        self.load()
        if mine:
            self.game.claim(*(self.people[n] for n in mine))

    def load(self):
        """换关、重开之后重新编号。"""
        self.plan = Plan(self.game.map())
        me = sorted(self.game.state()["me"], key=lambda m: m["id"])
        self.people = {n: m["id"] for n, m in enumerate(me, 1)}
        for w in self.plan.windows.values():
            w["pass"] = {s: j for s in (-1, 1) if (j := self._hop(w, s))}

    def _hop(self, w, side):
        """从 side 这一侧翻这扇窗：起跳点和落点；翻不过去是 None。"""
        for off in (0, 0.25, -0.25):
            for o in (0.55, 0.7, 0.85, 1):
                p = self.plan.near(w["x"] + side * w["nx"] * o + off * w["nz"], w["z"] + side * w["nz"] * o + off * w["nx"], reach=0.3)
                land = p and self.game.ask("jump", *(f"{v:.3f}" for v in (*p, -side * w["nx"], -side * w["nz"])))["land"]
                if land:
                    return p, tuple(land)

    # ---- 说 ----
    def say(self, text):
        """一行一个人。返回 {队员号: 结果}；一个人的命令写错不影响别人。"""
        now_ = self.game.state()
        out, state = {}, {m["id"]: m for m in now_["me"]}
        self.failed = {}  # 队员号 → 哪一步没成
        for line in filter(None, (t.strip() for t in text.splitlines())):
            if m := re.match(r"(?i)(sniper|hostage\s*(\d+))\s*:\s*(.+)", line):
                try:
                    self._aside(m[2], m[3].strip().lower())
                    out[m[1]] = "ok"
                except (Refused, ValueError) as e:
                    out[m[1]] = str(e)
                continue
            m = re.match(r"(?i)(\+?)\s*(all|\d[\d,\s]*?)\s*:\s*(.*)", line)
            if not m:
                out[line] = 'cannot read this line, write "1: step, step"'
                continue
            who = list(self.mine or [n for n, i in self.people.items() if state[i]["hp"] > 0 and state[i].get("free", 1)]) if m[2].lower() == "all" else [int(n) for n in re.findall(r"\d+", m[2])]
            steps = [t.strip() for t in re.split(r"[,;]\s*", m[3]) if t.strip()]
            if [t.lower() for t in steps] == ["fire"]:
                try:
                    out[m[2]] = f"{self.game.fire(*(self.people[n] for n in who))} fired"
                except KeyError as e:
                    out[m[2]] = f"no trooper {e.args[0]}"
                except Refused as e:
                    out[m[2]] = str(e)
                continue
            if m[2].lower() == "all" and not m[1] and not self.mine:  # 全队一起切静默、谨慎：游戏里有快捷键，不打断瞄准
                for t in [t for t in steps if t.lower() in ROE]:
                    self.game.ask("roe", *ROE[t.lower()])
                    steps.remove(t)
                if not steps:
                    out["all"] = "ok"
                    continue
            taken = []  # 一行几个人去同一处：各站各的，不叠在一起
            for n in who:
                self.hints.pop(n, None)
                try:
                    i = self.people[n]
                    if state[i]["hp"] <= 0:
                        out[n] = DOWN
                        continue
                    if not state[i].get("free", 1):
                        out[n] = "nothing sent: he is not under your control yet (a VIP to be rescued takes orders only after a trooper has come to him). Get someone there first"
                        continue
                    if not m[1] and now_["t"] > 0 and (state[i]["doing"] in (27, 28) or any(a[1] == i and a[2] in (13, 14) for a in now_["acts"])):
                        out[n] = self.failed[n] = "not sent, nothing changed: he still has a window to get through. This line would replace the climb (he stops on the sill or walks round the house); send it once he is through"
                        continue
                    if not m[1] and steps and all(t.lower() in MODE or re.match(r"(?i)(look|strafe|face|drop)\b", t) for t in steps):
                        orders = self._steps(n, state[i], steps, False, now=True)
                        out[n] = self.game.now(i, orders) or "ok"
                        self._keep(n, state[i], orders, now=True)
                        continue
                    self.at_step, self.marks, orders = steps[0] if steps else "", ([], []), ""
                    orders = self._steps(n, state[i], steps, bool(m[1]), taken)
                    out[n] = self.game.order(i, orders, add=bool(m[1])) or "ok"
                    self.lines[n] = (self.lines.get(n, []) if m[1] else []) + self.line
                    self._keep(n, state[i], orders, add=bool(m[1]))
                except KeyError as e:
                    out[n] = f"no trooper {e.args[0]}"
                except (Refused, ValueError) as e:
                    if "or he is down" in str(e):  # 下令的工夫他倒了：不是指令写错，别记到某一步头上
                        out[n] = DOWN
                        continue
                    why = str(e) + (self._why(state[i], orders, m[1]) if str(e).startswith("cannot walk there") else "")
                    out[n] = self.failed[n] = self._broke(why, bool(m[1]))
        for n, hint in self.hints.items():  # 玩家看瞄准线就知道，这里得说出来
            if n in out:
                out[n] = hint if out[n] == "ok" else f"{out[n]}; {hint}"
        self.hints.clear()
        return out

    def _why(self, me, orders, add):
        at = (me["ex"], me["ez"]) if add else (me["x"], me["z"])
        for x, z in re.findall(r"\b(?:go|line) (-?[\d.]+) (-?[\d.]+)", orders):
            to = float(x), float(z)
            if self._far(at, to) == math.inf:
                over = self.plan.detour(at, to)
                return ": no door leads there, climb " + ", ".join(over) + " first, or breach a wall" if over else ": only by blasting a wall"
            at = to
        return ""

    def _aside(self, hostage, what):
        """狙击手、松了绑的人质：不归哪个队员，直接说。"""
        n = re.findall(r"-?\d+(?:\.\d+)?", what)
        if hostage:
            if what not in ("stay", "leave"):
                raise ValueError("a hostage can be told: stay, leave")
            return self.game.ask("hostage", hostage, "stop" if what == "stay" else "evac")
        if what == "fire":
            return self.game.ask("sniper", "fire")
        if what.startswith("aim") and len(n) == 1:
            return self.game.ask("sniper", "aim", n[0])
        if what.startswith("watch") and len(n) == 2:
            return self.game.ask("sniper", "watch", *n)
        raise ValueError("the sniper can be told: fire, aim 212, watch x z")

    def _keep(self, n, me, orders, add=False, now=False):
        pieces = [p.strip() for p in orders.split(";") if p.strip()]
        if n not in self.plans or not (add or now):
            self.plans[n] = {"at": (me["x"], me["z"]), "aim": tuple(me["face"]), "pieces": []}
        kept = self.plans[n]["pieces"]
        self.plans[n]["pieces"] = pieces + kept if now else kept + pieces  # 当场做的插在最前面

    def coverage(self, when="now", draw=True):
        """某一刻全队的警戒范围。when：now；口令 A–D（到位等着那一刻）；end（排的全走完）。返回 (文字, 图或 None)。"""
        s, when = self.game.state(), str(when)
        alive = {m["id"]: m for m in s["me"] if m["hp"] > 0}
        who = {i: n for n, i in self.people.items() if i in alive}
        if when.lower() == "now":
            spots = {n: ((alive[i]["x"], alive[i]["z"]), tuple(alive[i]["face"])) for i, n in who.items()}
        else:
            key = "end" if when.lower() == "end" else when.upper()
            route = lambda a, b: [tuple(p) for p in self.game.ask("route", *a, *b)["route"]]
            openings = {g["id"]: (g["x"], g["z"]) for g in [*self.plan.doors.values(), *self.plan.windows.values()]}
            times = watchmap.moments({n: p for n, p in self.plans.items() if self.people.get(n) in alive}, route, openings)
            if key not in times:
                raise ValueError(f"no such moment in the orders: {when}. There is: now" + "".join(f", {t}" for t in sorted(times)))
            spots = times[key]
        shown = {}
        for n, (pos, aim) in spots.items():
            i = self.people[n]
            there = () if when.lower() == "now" else ("%.2f" % pos[0], "%.2f" % pos[1], "%.3f" % aim[0], "%.3f" % aim[1])
            shown[n] = pos, aim, alive[i]["fov"][0], [tuple(p) for p in self.game.ask("view", i, *there)["area"]]
        title = {"now": "right now", "end": "when all orders are done"}.get(when.lower(), f"when they wait for code {when.upper()}")
        text = f"COVERAGE {title} (closed doors block the view, as on screen):\n" + watchmap.report(self.plan, shown, s["seen"])
        if missing := sorted(set(who.values()) - set(shown)):
            text += "\nnot counted, no " + ("orders" if when.lower() == "end" else "wait for this code") + " so their position then is unknown: " + " ".join(f"#{n}" for n in missing)
        if not draw:
            return text, None
        me = [{"id": self.people[n], "x": p[0], "z": p[1], "face": aim, "hp": 1} for n, (p, aim, _, _) in shown.items()]
        cones = [(n, poly) for n, (_, _, _, poly) in shown.items() if len(poly) > 2]
        return text, chart.picture(self.plan, {**s, "me": me}, self.people, sorted(self.lines.items()), cones=cones)

    def _broke(self, why, add):
        """一步没成：说清是写的哪一步、这一行还剩什么。"""
        step = self.at_step
        if at := re.search(r" at step \[(.*?)\]", why):  # 插件退回的是编出来的某一段指令，换回它写的那一步
            marks, out = self.marks
            ends = [k for k, _ in marks[1:]] + [len(out)]
            step = next((s for (k, s), end in zip(marks, ends) for o in out[k:end] for piece in o.split(";") if piece.strip() == at[1].strip()), step)
            why = why.replace(at[0], "")
        why = why.replace("; order cancelled, he stands still", "")
        return f"FAILED at step '{step}': {why}. " + ("The steps before it were added, it and the rest were not" if add else "His whole line was dropped, he has NO orders")

    def _steps(self, n, me, steps, add, taken=(), now=False):
        plan, out, opened, state = self.plan, [], set(), None
        at = (me["ex"], me["ez"]) if add else (me["x"], me["z"])
        door = None
        each = []
        start = at
        for step in filter(None, (s.strip() for s in steps)):
            if re.search(r"(?i)\b(door|window|room)s?\s*\d", step):
                self.at_step = step
                raise ValueError("there are no door or room names, write the point x z from the map")
            if m := re.match(r"(?i)((?:to|enter|path|vault|climb|extract)\b.*?)\s+facing\s+(.+?)(\s+on\s+(?:[A-D]|clear))?$", step):
                each += [("strafe " if compass(m[2].upper()) else "face ") + m[2], m[1] + (m[3] or "")]
            else:
                each.append(step)
        marks = []  # (out 的下标, 写的那一步)
        self.marks = marks, out
        for step in each:
            self.at_step = step
            marks.append((len(out), step))
            code = ""
            if m := re.match(r"(?i)(.+?)\s+on\s+([A-D]|clear)$", step):  # kick 3.1 -7 on A
                step, code = m[1], "clear" if m[2].lower() == "clear" else m[2].upper()
                if step.lower().startswith("enter"):
                    out.append("wait " + code)
                    code = ""
            words = step.split()
            stand = hand = None
            if words and words[0].lower() in THROW:  # flash 3.1 -7 right | frag 212 | smoke 3 4 from 1 2
                low = [w.lower() for w in words]
                if "from" in low:
                    k = low.index("from")
                    try:
                        stand = float(words[k + 1]), float(words[k + 2])
                    except (IndexError, ValueError):
                        raise ValueError("write 'from x z'")
                    del words[k:k + 3]
                hand = next((w.lower() for w in words if w.lower() in ("left", "right")), None)
                nums = [w for w in words[1:] if re.fullmatch(r"-?\d+(?:\.\d+)?", w)]
                if len(nums) == 1:  # 一个数是敌人编号：往他现在的位置扔
                    who = self._seen(nums[0])
                    words[words.index(nums[0]):words.index(nums[0]) + 1] = ["%.2f" % who["x"], "%.2f" % who["z"]]
            verb, rest = words[0].lower(), [w.lower() for w in words[1:]]
            if code and verb in ("to", "extract", "path", "vault"):
                steps_ = self._steps(n, {"ex": at[0], "ez": at[1]}, [step], True, taken)
                out += [steps_, "wait " + code]
                at = tuple(float(v) for v in steps_.split()[-2:])
                door = self._here(at) or door
                continue
            mark = f"@{code} " if code else ""
            if verb == "stop":
                if add or len(steps) > 1:
                    raise ValueError("write stop alone")
                self.line = []
                return ""
            named = pane = None
            corner = next((w.upper() for w in rest if compass(w.upper())), "")
            xz = [float(w) for w in rest if re.fullmatch(r"-?\d+(?:\.\d+)?", w)]
            hand = next((w for w in rest if w in ("left", "right")), None)
            if len(xz) == 2 and verb not in AIM and verb not in ("path", "vault"):
                if hit := plan.opening(*xz):  # 点在门窗上，说的就是那扇门、那扇窗
                    named, pane = (hit[1], None) if hit[0] == "door" else (None, hit[1])
                    xz = []
                elif verb in DOOR or verb in ("smash", "climb"):
                    raise ValueError(f"there is no {'door' if verb in DOOR else 'window'} at ({xz[0]:.1f},{xz[1]:.1f}), see layout()")
            if (named or pane) and verb not in AIM:
                door = self._gap(plan.doors[named] if named else plan.windows[pane], at)
            elif not door and (verb in DOOR or verb in THROW or verb in CHARGE or verb in ("enter", "smash", "climb")) and (not xz or verb == "enter"):  # enter 到一个不是门的点：穿手边那扇门过去
                door = self._here(at, "window" if verb in ("smash", "climb") else "door" if verb in DOOR else "")  # 人已经贴在门边，不用再说是哪扇
            if verb in MODE and not rest:
                out.append(MODE[verb])
            elif verb == "to":
                if pane:
                    at = door["stand"]
                elif named:
                    at = self._beside(door, hand or self._close(door, at))
                elif len(xz) == 2:
                    at = tuple(xz)
                else:
                    raise ValueError(f"{step}: to where? write x z")
                at = self._apart(at, taken)
                out.append("go %.2f %.2f" % at)
            elif verb in DOOR:
                if not door or door["pane"]:
                    raise ValueError(f"{verb} which door?")
                if math.dist(at, (door["x"], door["z"])) > 1.3:
                    at = self._beside(door, hand or self._close(door, at))
                    out.append("go %.2f %.2f" % at)
                out.append(f"{mark}act {DOOR[verb]} {door['id']}")
                if verb not in ("spycam", "close"):
                    opened.add(door["id"])
            elif verb in ("smash", "climb"):
                if not door or not door["pane"]:
                    raise ValueError(f"{verb} which window?")
                hop = door["pass"].get(door["side"])
                if verb == "climb" and not hop:
                    raise ValueError("cannot climb this window from this side, something is in the way" + ("; the other side works" if door["pass"] else ""))
                spot = hop[0] if hop else door["stand"]
                if math.dist(at, spot) > 0.1:
                    at = spot
                    out.append("go %.2f %.2f" % at)
                if verb == "smash":
                    out.append(f"{mark}act 32 {door['id']}")
                else:
                    (ax, az), (bx, bz) = hop
                    far = math.dist(*hop)
                    at = bx + (bx - ax) / far * 0.15, bz + (bz - az) / far * 0.15
                    out.append("line %.2f %.2f" % at)
            elif verb in CHARGE:
                if len(xz) == 2:
                    door = plan.breach(xz, at, lambda p: self._far(at, p) < math.inf)
                    if not door:
                        raise ValueError(f"no wall can be blasted at ({xz[0]:.1f},{xz[1]:.1f}), give a point on the wall")
                if not door:
                    raise ValueError("plant where? write x z on a door, window or wall")
                spot = door.get("stand") if door.get("cut") or door.get("pane") else self._beside(door, hand or self._close(door, at))
                if math.dist(at, spot) > 0.3 and (spot == door.get("stand") or math.dist(at, (door["x"], door["z"])) > 1.3):
                    at = spot
                    out.append("go %.2f %.2f" % at)
                out.append(f"{mark}act 24 {door['id']}")
                opened.add(door["id"])
            elif verb in THROW:
                have = [k for k in self.game.kit(self.people[n]) if k["type"] == 3 and k["n"] > 0]
                slot = next((k["slot"] for k in have if re.search(THROW[verb], k["name"])), None)
                if slot is None:
                    raise ValueError(f"no {verb} left, he has " + (", ".join(f"{k['name']} x{k['n']}" for k in have) or "nothing to throw"))
                if len(xz) == 2:
                    to = xz
                elif door:
                    to = self._inside(door, 2.0)
                else:
                    raise ValueError(f"{verb} where?")
                def closed(d):
                    return d and not d.get("cut") and d["id"] not in opened and (d["pane"] or self._shut(d))
                gate = door  # 要隔着扔的那扇门或窗
                if len(xz) == 2:  # 坐标在一扇门后面、人就在门边：也按隔着这扇门扔来办
                    def behind(d):
                        a = (at[0] - d["x"]) * d["nx"] + (at[1] - d["z"]) * d["nz"]
                        x, z = to[0] - d["x"], to[1] - d["z"]
                        deep = x * d["nx"] + z * d["nz"]
                        return a * deep < 0 and abs(deep) < 4 and abs(z * d["nx"] - x * d["nz"]) < 0.6 + 0.5 * abs(deep) and math.dist(at, (d["x"], d["z"])) < 1.6
                    d = min(filter(behind, plan.doors.values()), key=lambda d: math.dist(at, (d["x"], d["z"])), default=None)
                    gate = self._gap(d, at) if d else None
                shut = closed(gate)
                after = gate and not gate["pane"] and not gate.get("cut") and gate["id"] in opened
                via = gate if shut else None  # 没绑门的投掷，游戏不会替他开门：东西砸在门上弹回脚下
                can = lambda ps: self.game.ask("toss", self.people[n], *(f"{v:.2f}" for v in (*to, *(v for p in ps for v in p))))["toss"]
                sturdy = lambda p: all(can([(p[0] + a, p[1] + b) for a, b in ((0.08, 0), (-0.08, 0), (0, 0.08), (0, -0.08))]))  # 落脚差几厘米也得扔得到
                sides = {h: self._beside(gate, h) for h in ("left", "right")} if gate else {}
                bare = lambda p: plan.exposed(p, gate)
                def refuse(why):  # 任何情况都不在门洞里、门口正对面扔：做不到就说清还能怎么扔
                    into = [f"{d['x']:.1f} {d['z']:.1f}" for g in (plan.doors, plan.windows) for d in g.values() if plan.room_at(*to) in d["rooms"]]
                    raise ValueError(f"{why}. Nobody throws from inside a doorway or square in front of it. What works: "
                                     + ("go beside " + " / ".join(into[:4]) + f" and write '{verb} {into[0]} left|right', " if into else "")
                                     + "or 'from x z' with a covered spot, or throw at another point")
                spot = None
                if stand or hand:  # 站哪是它定的
                    if hand and not gate:
                        refuse("left/right needs a door or window to stand beside")
                    spot = stand or sides[hand]
                    if bare(spot) and not (hand and gate and plan.jamb(spot, gate)):
                        refuse(f"({spot[0]:.1f},{spot[1]:.1f}) is in front of an opening")
                    if not via and not after and not can([spot])[0]:
                        refuse(f"it cannot be thrown to ({to[0]:.1f},{to[1]:.1f}) from ({spot[0]:.1f},{spot[1]:.1f})")
                elif via or after:  # 开门扔（或计划里前面已经开了）：贴在近的那一侧门边
                    if math.dist(at, (gate["x"], gate["z"])) > 1.5 or bare(at) and not plan.jamb(at, gate):
                        spot = min((p for p in sides.values() if not bare(p)), key=lambda p: math.dist(p, at), default=None)
                        if spot is None:  # 走廊窄、门边没有完全藏得住的地方：贴着门框站
                            spot = min((p for p in sides.values() if plan.jamb(p, gate)), key=lambda p: math.dist(p, at), default=None)
                            if spot:
                                self.hints[n] = "narrow here: no fully covered place beside this opening, he throws from tight against the frame"
                        if spot is None:
                            refuse(f"there is no room to stand beside {'window' if gate['pane'] else 'door'} at ({gate['x']:.1f},{gate['z']:.1f}) on this side")
                else:  # 开着的门、墙头、空地：门两侧和脚下优先，人不动就能扔最好；不行就在同一间屋 4 米内另找一处有掩护的
                    near = [at] + [p for p in sides.values() if math.dist(p, at) > 0.5]  # 挪不到半米的路，游戏当他没动，后面的动作次序会反
                    rest_ = sorted((p for i in plan._box(*at, 4, 4) if plan.free[i] and plan.room[i] == plan.room_at(*at) and not (i % plan.w) % 2 and not (i // plan.w) % 2
                                    for p in [plan.xz(i)] if math.dist(p, at) > 0.5), key=lambda p: math.dist(p, at))[:240]  # 隔一格取一个
                    codes = can(near)
                    first = [p for p, v in zip(near, codes) if v and (gate or v != 2) and not bare(p)]  # 不是门边的“绕着墙角扔”（2）常碰墙弹回来
                    ok = can(rest_)
                    later = [q for w in (1, 3, 2) for q, v in zip(near + rest_, codes + ok) if v == w and not bare(q)]
                    good = next((p for p in first + later[:20] if sturdy(p)), next(iter(first + later), None))
                    if good is None:
                        refuse(f"{verb}: no covered place near ({at[0]:.1f},{at[1]:.1f}) can reach ({to[0]:.1f},{to[1]:.1f})")
                    if good != at:
                        spot = good
                if spot:
                    at = spot
                    out.append("go %.2f %.2f" % at)
                out.append(mark + "throw %d %.2f %.2f" % (slot, *to) + (f" {via['id']}" if via else f" {gate['id']} 1" if after else ""))
            elif verb == "enter":
                if not door:
                    raise ValueError("enter where? write the x z of the door or window, or go to one first")
                if not door["in"]:
                    raise ValueError("there is no standing room behind this opening")
                # 窗和炸开的墙，寻路不认，照直线过去
                inside = self._inside(door, 0.9 if door.get("pane") else 0.8)
                out.append(("line" if door.get("pane") or door.get("cut") else "go") + " %.2f %.2f" % inside)
                at = self._apart(tuple(xz) if len(xz) == 2 else self._corner(door, hand or ("right" if self._close(door, at) == "left" else "left")), taken)
                out.append("go %.2f %.2f" % at)
            elif verb in AIM:
                way = corner and compass(corner)
                if way and verb in ("look", "strafe", "face"):
                    to = at[0] + way[0] * 30, at[1] + way[1] * 30
                elif len(xz) == 1:
                    who = self._seen(xz[0])
                    to = who["x"], who["z"]
                    if AIM[verb] in ("look", "strafe", "face"):
                        out.append(mark + "%s %.2f %.2f %d" % (AIM[verb], *to, who["id"]))
                        continue
                elif len(xz) == 2:
                    to = self._aim(" ".join(rest))
                else:
                    raise ValueError(f"{step}: at what? write x z, an enemy id, or N NE E SE S SW W NW")
                out.append(mark + AIM[verb] + " %.2f %.2f" % tuple(to) + {"grenade": " 15", "rocket": " 16"}.get(verb, ""))
                if verb == "face" and step is each[-1] and not self._sees(at, [to])[0]:
                    self.hints[n] = f"he cannot see ({to[0]:.1f},{to[1]:.1f}) from ({at[0]:.1f},{at[1]:.1f}), something is in the way"
            elif verb == "wait":
                code = rest[0] if rest else ""
                out.append("wait " + (code if code == "clear" else code.upper()))
            elif verb in ("path", "vault"):
                if len(xz) < 2 or len(xz) % 2:
                    raise ValueError(f"{step}: write points, {verb} x z x z ...")
                out.append("line " + " ".join("%.2f" % v for v in xz))
                at = tuple(xz[-2:])
            elif verb == "drop" and rest:
                state = state or self.game.state()
                w = next((a for a in sorted(state["acts"], key=lambda a: a[4]) if a[1] == me["id"] and ACTS.get(a[2]) == rest[0]), None)
                if not w:
                    raise ValueError(f"he has no {rest[0]} queued")
                out.append(f"drop {w[0]}")
            elif verb in THING:
                act, kind = THING[verb]
                state = state or self.game.state()
                t = min((t for t in state["things"] if t[1] == kind and (not xz or t[0] == int(xz[0]))), key=lambda t: math.dist(at, t[2:4]), default=None)
                if not t:
                    raise ValueError(f"no {THINGS[kind]}" + (f" {int(xz[0])}" if xz else "") + " in sight")
                at = plan.near(t[2], t[3], reach=2) or (t[2], t[3])
                out += ["go %.2f %.2f" % at, f"{mark}act {act} {t[0]}"]
                if loops(t):
                    self.hints[n] = f"switch {t[0]} is a looping prop: he keeps at it and never finishes; give him another order to stop"
            elif verb in PERSON:
                state = state or self.game.state()
                who = self._seen(xz[0]) if xz else min((p for p in state["seen"] if not p["down"] and WHO[PERSON[verb]](p)), key=lambda p: math.dist(at, (p["x"], p["z"])), default=None)
                if not who:
                    raise ValueError(f"nobody in sight to {verb}" + (" (arrest and secure need him in view: send that line after resume(), once you see him, it is accepted while the clock runs)" if verb in ("arrest", "secure") else ""))
                if verb == "follow" and any(o.endswith(f"act 44 {who['id']}") for o in out):
                    continue  # 松绑以后自己就会跟着
                at = plan.near(who["x"], who["z"]) or (who["x"], who["z"])
                out += ["go %.2f %.2f" % at, f"{mark}act {PERSON[verb]} {who['id']}"]
            elif verb == "extract":
                if not plan.rescue:
                    raise ValueError("this mission has no extraction zone")
                at = self._apart(tuple(min(plan.rescue, key=lambda p: math.dist(p, at))), taken)
                out.append("go %.2f %.2f" % at)
            else:
                raise ValueError(f'unknown step "{step}"; see STEPS (squad.py help)')
        if now:  # 站着做的动作会顶掉前面的瞄准，那样的瞄准不用下
            aims = [bool(re.match("face|strafe|look ", o)) for o in out]
            out = [o for k, o in enumerate(out) if not aims[k] or all(aims[k:])]
        return self._draw(n, start, "; ".join(out), add)

    def _draw(self, n, at, orders, add):
        """把“走到那里”换成贴墙的路线；顺便记下他走的线。"""
        out, line = [], [at]
        for o in filter(None, (o.strip() for o in orders.split(";"))):
            if m := re.fullmatch(r"(go|line) ([-\d. ]+)", o):
                v = [float(w) for w in m[2].split()]
                pts = list(zip(v[::2], v[1::2]))
                if m[1] == "go" and len(pts) == 1:
                    want = pts[0]
                    goal = self._standable(want)
                    rough = [tuple(p) for p in self.game.ask("route", *line[-1], *goal)["route"]] if math.dist(line[-1], goal) > 1 else []
                    walked = [line[-1], *rough]
                    if rough and math.dist(rough[-1], goal) >= 1:  # 走不到：下一段要从他真能到的地方画起，不然穿墙画不出来、后面全卡住
                        goal = rough[-1]
                    if math.dist(want, goal) > 0.5:
                        self.hints[n] = "; ".join(filter(None, (self.hints.get(n), f"({want[0]:.1f},{want[1]:.1f}) cannot be stood on or walked to, he goes to ({goal[0]:.1f},{goal[1]:.1f}) instead")))
                    pts, o = [goal], "go %.2f %.2f" % goal
                    if rough and (drawn := chart.hug(self.plan, line[-1], goal, rough)):
                        pts, o = drawn, "line " + " ".join("%.2f %.2f" % tuple(p) for p in drawn)
                        walked = [line[-1], *drawn]
                    shut = {r[0] for r in self.game.state()["doors"] if r[2] and not r[1] and not r[3]}  # 现在还锁着、没开没砸掉的
                    for d in self.plan.doors.values():
                        if d.get("id") in shut and crosses(d, walked):
                            self.hints[n] = "; ".join(filter(None, (self.hints.get(n), f"the way to ({goal[0]:.1f},{goal[1]:.1f}) goes through the LOCKED door ({d['x']:.1f},{d['z']:.1f}), he has to force it; for another way write the points yourself")))
                line += pts
            out.append(o)
        self.line = line
        return "; ".join(out)

    def _standable(self, at):
        """点在桌子、墙里站不了人时，换成最近能站的地方。"""
        plan = self.plan
        i = next(plan._box(*at, 0, 0), None)
        if i is not None and plan.free[i]:
            return at
        return min((plan.xz(i) for i in plan._box(*at, 2.5, 2.5) if plan.free[i]), key=lambda p: math.dist(p, at), default=at)

    def _close(self, d, at):
        """面朝门时，他离左边近还是右边近。"""
        return min(("left", "right"), key=lambda h: math.dist(at, self._beside(d, h)))

    def _corner(self, d, hand):
        """进门以后这一侧的墙角：贴着门这面墙尽量往边上走，家具挡着就绕开，得是一进门就看得见的地方。"""
        s, k = d["side"], 1 if hand == "left" else -1
        tx, tz = (0, k * s) if d["nx"] else (-k * s, 0)
        at, spots = self._inside(d, 0.8), []
        clear, lanes = chart._clear(self.plan), chart._lanes(self.plan)
        for i in self.plan._box(d["x"], d["z"], 6, 6):
            x, z = self.plan.xz(i)
            side, deep = (x - d["x"]) * tx + (z - d["z"]) * tz, -s * ((x - d["x"]) * d["nx"] + (z - d["z"]) * d["nz"])
            if self.plan.free[i] and self.plan.room[i] == d["in"] and side > 0.3 and 0.3 < deep < 3.5 and clear[i] >= 0.25:
                spots.append((min(side, 5) - 1.1 * max(0, deep - 0.8) - 0.3 * lanes.get(i, 0), (x, z)))
        spots = [p for _, p in sorted(spots, reverse=True)[::2][:80]]
        return next((p for p, v in zip(spots, self._sees(at, spots)) if v), at) if spots else at

    def _shut(self, door):
        return bool(door["flags"] & 2) and not next((d[1] or d[3] for d in self.game.state()["doors"] if d[0] == door["id"]), False)

    def _seen(self, i):
        who = next((p for p in self.game.state()["seen"] if p["id"] == int(i)), None)
        if not who:
            raise ValueError(f"cannot see {int(i)}")
        return who

    def _apart(self, at, taken):
        """这行前面的人已经占了的位置，旁边让出 0.8 米；都在同一间屋里。"""
        plan = self.plan
        if any(math.dist(at, p) < 0.8 for p in taken):
            room = plan.room_at(*at)
            spots = [plan.xz(i) for i in plan._box(*at, 3, 3) if plan.free[i] and plan.room[i] == room]
            spots = [p for p in spots if all(math.dist(p, q) >= 0.8 for q in taken)]
            at = min(spots, key=lambda p: math.dist(p, at), default=at)
        if isinstance(taken, list):
            taken.append(at)
        return at

    def _far(self, a, b):
        """走过去要多远；走不到是无穷。"""
        r = self.game.ask("route", *a, *b)["route"]
        return sum(math.dist(p, q) for p, q in zip([list(a)] + r, r)) if r and math.dist(r[-1], b) < 1 else math.inf

    def _gap(self, d, at):
        """从现在的位置看这扇门或窗：自己在哪一侧、站哪、里面是哪间。"""
        pane, best = "fx" in d and d in self.plan.windows.values(), None
        for s in (-1, 1):
            p = next(filter(None, (self.plan.near(d["x"] + s * d["nx"] * o, d["z"] + s * d["nz"] * o, reach=0.6 if o < 1 else 0.3) for o in (0.7, 1.0, 1.3))), None)
            far = self._far(at, p) if p else math.inf
            far += 8 * (bool(p) and not self.plan.same(p, at))  # 要先穿门才到得了的那一侧，绕得不多就不选
            if best is None or far < best[0]:
                best = far, s, p
        return {**d, "side": best[1], "stand": best[2] or (d["x"], d["z"]), "in": d["rooms"][0 if best[1] == 1 else 1], "pane": pane}

    def _here(self, at, what=""):
        """手边那扇门或窗。"""
        near = [d for k, g in (("door", self.plan.doors), ("window", self.plan.windows)) if what in ("", k) for d in g.values() if math.dist(at, (d["x"], d["z"])) < (1.5 if k == "door" else 1.2)]
        return self._gap(min(near, key=lambda d: math.dist(at, (d["x"], d["z"]))), at) if near else None

    def _beside(self, d, hand):
        """面朝门时的左边或右边，让开门洞；这一侧没地方站就换另一侧。"""
        s = d["side"]
        x, z = d["x"] + s * d["nx"] * 0.55, d["z"] + s * d["nz"] * 0.55
        for k in ((1 if hand == "left" else -1) * -s, (1 if hand == "left" else -1) * s):
            tx, tz = (0, -k) if d["nx"] else (k, 0)
            for off in (0.85, 0.7, 1.0, 1.15):
                p = self.plan.near(x + tx * off, z + tz * off, reach=0.2)
                if p:
                    return p
        return self.plan.near(x, z, reach=1) or (x, z)

    def _inside(self, d, deep):
        x, z = d["x"] - d["side"] * d["nx"] * deep, d["z"] - d["side"] * d["nz"] * deep
        return self.plan.near(x, z, d["in"] or None, 1.5) or (x, z)

    def chart(self, s=None):
        """整张地图：坐标网格、门窗、人、排好的路线。"""
        s = s or self.game.state()
        return chart.picture(self.plan, s, self.people, sorted(self.lines.items()))

    # ---- 掩体和视线 ----
    def _aim(self, what):
        """“x z”“敌人编号”→ 坐标。"""
        v = [float(w) for w in re.findall(r"(?<![a-z\d.])-?\d+(?:\.\d+)?", str(what).lower())]
        if len(v) == 2:
            return tuple(v)
        if len(v) == 1:
            who = self._seen(v[0])
            return who["x"], who["z"]
        raise ValueError(f"cannot read \"{what}\": write a point x z, or an enemy id")

    def _sees(self, at, targets):
        """从 at 看得见哪些目标（门关着也算挡住）；目标是门窗时看它朝自己这一侧。"""
        flat = []
        for x, z in targets:
            d = math.dist(at, (x, z)) or 1
            flat += [x + (at[0] - x) / d * 0.35, z + (at[1] - z) / d * 0.35]
        return self.game.ask("sight", *(f"{v:.2f}" for v in (*at, *flat)))["sight"] if flat else []

    def spot(self, what):
        """站在某一点（“x z”）：哪几面有掩体，看得见哪些门窗。"""
        at = self.plan.near(*self._aim(what)) or self._aim(what)
        names, pts = [], []
        for k, g in (("door", self.plan.doors), ("window", self.plan.windows)):
            for n, d in g.items():
                names.append(f"{k} ({d['x']:.1f},{d['z']:.1f})"), pts.append((d["x"], d["z"]))
        see = [n for n, ok in zip(names, self._sees(at, pts)) if ok]
        return f"({at[0]:.1f},{at[1]:.1f}): cover {faces(self.game.ask('cover', *at)['cover'][0])}; sees {', '.join(see) or 'nothing'}"

    def cover(self, where, toward, n=8):
        """where（“x z”附近 4 米）里挡得住 toward 方向的站位，近的在前，写明从那里看不看得见 toward。"""
        to, where = self._aim(toward), str(where).strip()
        near = self._aim(where)
        cells = [self.plan.xz(i) for i in self.plan._box(*near, 4, 4) if self.plan.free[i] and self.plan.room[i] > 0]
        cells = sorted(cells, key=lambda p: math.dist(p, near))[:1500]
        good = []
        for k in range(0, len(cells), 200):
            part = cells[k:k + 200]
            for p, mask in zip(part, self.game.ask("cover", *(f"{v:.2f}" for q in part for v in q))["cover"]):
                way = round(math.degrees(math.atan2(to[1] - p[1], to[0] - p[0])) / 30) % 12
                if mask >> way & 1 and all(math.dist(p, q) > 0.9 for q, _ in good):
                    good.append((p, mask))
            if len(good) >= n:
                break
        return "\n".join(f"({p[0]:.1f},{p[1]:.1f}) {math.dist(p, to):.0f}m from it, cover {faces(mask)}, {'sees it' if self._sees(p, [to])[0] else 'does not see it'}" for p, mask in good[:n]) or "no cover against that direction around here"

    # ---- 看 ----
    def report(self, s=None):
        """一屏战况。"""
        s = s or self.game.state()
        if s["screen"] != 8:
            return "not in a mission"
        ids = {i: n for n, i in self.people.items()}
        out = [f"{s['t'] / 1000:.1f}s" + (" PAUSED" if s["paused"] else "") + (f" {self._end(s['end'])}" if "end" in s else "")]
        for m in sorted(s["me"], key=lambda m: m["id"]):
            mine = [a for a in s["acts"] if a[1] == m["id"] and a[2] not in (4, 5, 6)]
            todo = " > ".join((ACTS.get(a[2], "?") * (a[2] != 7) + (" on" * (a[2] != 7) or "wait") + GO[a[6]] if a[6] else ACTS.get(a[2], "?")) for a in sorted(mine, key=lambda a: a[4]))
            who = f"#{ids.get(m['id'], m['id'])}"
            if m["hp"] <= 0:
                out.append(f"{who} DOWN")
                continue
            out.append(f"{who} ({m['x']:.1f},{m['z']:.1f}) hp {m['hp']:.0f} ammo {m['ammo']}" + (f"+{m['shells']} grenades" if m["shells"] else "") + f" facing {WAYS[round(math.degrees(math.atan2(m['face'][1], m['face'][0])) / 30) % 12]} cover {faces(m['cover'])}{'' if m.get('free', 1) else ' VIP, NOT under your control until a trooper reaches him'}"
                       + "".join(f" {t}" for k, t in STATE if m[k]) + (" SUPPRESSED" if m["supp"] else "") + (" " + DOING[m["doing"]] if m["doing"] in DOING else "") + (f" ({m['rest'] / 1000:.1f}s of {m['need'] / 1000:.0f}s left)" if m["rest"] else "")
                       + (" moving" if m["left"] > 1 else "") + (f"; next: {todo}" if todo else ""))
        for p in s["seen"]:
            if not p["down"]:
                out.append(f"{KINDS.get(p['kind'], 'person')} {p['id']} ({p['x']:.1f},{p['z']:.1f})" + (" HVT" if p["vip"] else "") + (" surrendered" if p["gaveup"] else "") + (" untied" if p["free"] and p["kind"] == 2 else " in custody" if p["free"] else "") + (f" follows #{ids.get(p['follow'], p['follow'])}" if p["follow"] else ""))
        for t in s["things"]:
            out.append(f"{THINGS[t[1]]} {t[0]} ({t[2]:.1f},{t[3]:.1f})" + (f" {t[4]}s left, defusing takes {t[6] / 1000:.0f}s" if t[1] == 1 else " OBJECTIVE" if t[1] == 2 and t[4] else "") + (" looping prop (using it never finishes)" if loops(t) else ""))
        for t in s["snipers"]:
            out.append("sniper " + (f"on {t['target']}" if t["target"] else "no target") + (", behind cover" if t["cover"] else "") + (f", can fire in {t['wait'] / 1000:.1f}s" if t["wait"] and t["target"] else ", can fire" if t["hit"] else ""))
        if "end" in s:
            out.append("LOG:\n" + self.story("WARN"))
        down = sum(1 for p in s["seen"] if p["down"] and p["kind"] == 1)
        names = {d["id"]: f"({d['x']:.1f},{d['z']:.1f})" for d in self.plan.doors.values()}
        out.append(f"enemies down {down}; open doors " + (" ".join(names[d[0]] for d in s["doors"] if d[1] or d[3]) or "none"))
        return "\n".join(out)

    def _end(self, why):
        return ENDS.get(why.lstrip("@").removeprefix("scenario_"), why)

    def story(self, level="INFO", since=0):
        """战报，每行带级别，只给 level 以上的：
        ERROR 自己人、人质、平民倒下，任务输了；WARN 掉血、护甲碎、动作被打断、人卡住不动；INFO 敌人倒下、动作做完、赢了；DEBUG 发现的人、动作开始、没造成伤害的命中。
        since 是从第几条起，state()["story"] 是现在有几条。"""
        ids = {i: f"#{n}" for n, i in self.people.items()}
        name = lambda i, kind=None: ids.get(i) or f"{KINDS.get(kind, 'human')} {i}"
        things = {d["id"]: f" {k} ({d['x']:.1f},{d['z']:.1f})" for k, g in (("door", self.plan.doors), ("window", self.plan.windows)) for d in g.values()}
        act = lambda e: DID_WHAT.get(e["act"], f"action {e['act']}") + (things.get(e["target"], f" {e['target']}") if e["target"] else "")
        out, run = [], None
        for e in self.game.ask("story", since)["story"]:
            t, k = e["t"], e["k"]
            if k == "hit":
                key, lost = (e["who"], e.get("by"), e["type"]), e["before"] - e["hp"]
                if run and run["key"] == key and t - run["t"] < 1000 and run["hp"] > 0:  # 连着挨的几枪并成一条
                    run.update(t=t, hp=e["hp"], lost=run["lost"] + lost, n=run["n"] + 1)
                    out.pop()
                else:
                    run = {"key": key, "t": t, "t0": t, "hp": e["hp"], "lost": lost, "n": 1}
                what = DAMAGE.get(e["type"], "damage")
                side = ("N" if e["dz"] > 0.38 else "S" if e["dz"] < -0.38 else "") + ("E" if e["dx"] < -0.38 else "W" if e["dx"] > 0.38 else "")
                by = (f"{name(e['by'], e['byKind'])} (at ({e['bx']:.1f}, {e['bz']:.1f}), {math.dist((e['x'], e['z']), (e['bx'], e['bz'])):.0f}m, {e['gun'] or what})" if "by" in e
                      else "sniper support" if "sniper" in e else f"unseen shooter to the {side} ({what})" if side else what)
                ours, down, hurt = e["kind"] != 1, run["hp"] <= 0, run["lost"] >= 1
                lv = ("ERROR" if ours else "INFO") if down else "WARN" if ours and (hurt or e["armor"] == 2) else "DEBUG"
                out.append((run["t0"], lv, f"{name(e['who'], e['kind'])} hit" + (f" x{run['n']}" if run["n"] > 1 else "") + f" by {by} at ({e['x']}, {e['z']})" + (f" while {DOING[e['cmd']]}" if e["cmd"] in DOING else "")
                            + ("" if not e["armor"] else ", armor broke" if e["armor"] == 2 else ", shield hit" if e["armor"] == 3 else ", armor hit" if hurt else ", armor stopped it")
                            + (", DOWN" if down else f", -{run['lost']:.0f} hp, {run['hp']:.0f} left" if hurt else ", no hp lost")))
                continue
            run = None
            if e.get("act") == 0:  # 还没生效就被换掉的空动作
                continue
            if k == "see":
                out.append((t, "DEBUG", f"spotted {name(e['who'], e['kind'])} at ({e['x']}, {e['z']})"))
            elif k == "end":
                why = self._end(e["why"])
                cost = [f"{e[a]} of {e[b]} {what}" for a, b, what in (("lost", "team", "troopers down"), ("dead", "held", "hostages dead")) if e[b]]
                out.append((t, "ERROR" if not why.startswith("WON") else "WARN" if e["lost"] or e["dead"] else "INFO", why + " — " + ", ".join(cost)))
            elif k == "daze":
                ours = e["kind"] != 1
                by = f" by {e['gun']}" + (f" thrown by {name(e['by'], e['byKind'])}" if "by" in e else "") + f", {e['far']:.0f}m away" if "gun" in e else ""
                out.append((t, "WARN" if ours else "INFO", f"{name(e['who'], e['kind'])} STUNNED{by} at ({e['x']}, {e['z']})"))
            elif k == "door":
                what = "was destroyed" if e["gone"] else "opened" if e["open"] else "closed"
                door = things.get(e["target"], " door").strip()
                if e["who"]:
                    out.append((t, "DEBUG", f"{door} {what} by {name(e['who'])}"))
                else:
                    out.append((t, "INFO" if e["near"] else "WARN", f"{door} {what}" + ("" if e["near"] else " BY SOMEONE ELSE")))
            elif k == "boom":
                ours = e["kind"] == 0
                miss = ours and e.get("off", 0) > 1.5
                close = e["far"] < 3 and not re.search("Smoke|Flash", e["gun"])  # 这两种不伤自己人
                out.append((t, "WARN" if miss or close else "INFO" if ours else "WARN", f"{e['gun']}" + (f" from {name(e['who'], e['kind'])}" if e["who"] else "") + f" went off at ({e['x']}, {e['z']})"
                            + (f", {e['off']:.1f}m OFF TARGET (blocked or bounced)" if miss else "") + (f", only {e['far']:.1f}m from {name(e['near'])}" if close else "")))
            elif k == "clear":
                out.append((t, "INFO" if e["kind"] != 1 else "DEBUG", f"{name(e['who'], e['kind'])} " + ("died while stunned" if e["down"] else "recovered") + f" after {e['took'] / 1000:.1f}s"))
            elif k == "start":
                out.append((t, "DEBUG", f"{name(e['who'])} started {act(e)}"))
            elif k == "done":
                out.append((t, "INFO", f"{name(e['who'])} finished {act(e)} in {e['took'] / 1000:.1f}s"))
            elif k == "cut":
                out.append((t, "WARN", f"{name(e['who'])} CUT SHORT: {act(e)} after {e['took'] / 1000:.1f}s" + (f", {e['left'] / 1000:.1f}s short" if e["left"] else "")))
            elif k == "stuck":
                out.append((t, "WARN", f"{name(e['who'])} STUCK 3s at ({e['x']}, {e['z']})" + (f", next up: {act(e)}" if e["act"] else "") + f", {e['left']} path nodes left"))
        floor = LEVELS.index(level.upper())
        return "\n".join(f"{t / 1000:5.1f}s {lv:5} {text}" for t, lv, text in out if LEVELS.index(lv) >= floor)

    def gear(self):
        """每个人身上的装备和数量。"""
        alive = {m["id"] for m in self.game.state()["me"] if m["hp"] > 0}
        return "\n".join(f"#{n} " + ", ".join(k["name"] + (f" x{k['n']}" if k["n"] else "") + (f"+{k['shells']}" if k["shells"] else "") for k in self.game.kit(i) if k["name"]) for n, i in self.people.items() if i in alive)

    def watch(self, every=1):
        yield from self.game.states(every)


def enter(name, index, team=(), go=True):
    """进一关并部署；go=False 停在部署界面，先选人、换装备，再调 begin()。team 是要带的兵种或名字，按位置顺序，如 ["Support", "Assault"]；没写到的位置用上次的人。
    返回时停在 0 秒，可以先下命令，resume() 开始。"""
    g = Game(name)
    try:
        while g.state()["screen"] not in (3, 8):
            time.sleep(0.3)
        want = next((m["file"] for m in g.ask("missions")["missions"] if m["i"] == index), None)
        g.ask("mission", index)
        end = time.time() + 60
        while True:  # 在关里换关时，画面号一直是 8：等地图真的换成要进的那张
            time.sleep(0.5)
            try:
                if g.state()["screen"] == 8 and g.ask("map")["file"] == want:
                    break
            except Refused:
                pass  # 还在载入
            if time.time() > end:
                raise Refused(f"mission {index} did not load within 60 s")
        if team:
            pick(g, team)
        return begin(g) if go else g
    except Exception:
        g.close()  # 没进成（锁着、超时）也要还掉连接
        raise


def stars():
    """打过的关卡和星数：游戏自己记在存档副本里的成绩，和选关界面上看到的一样。"""
    from game import SAVES, WORK
    f = WORK / "profile" / SAVES / "mapsaves.xml"
    x = f.read_text("utf-8", "replace") if f.exists() else ""
    return {m[1]: int(m[2]) for m in re.finditer(r'<Map name="([^"]+)"[^>]*?\bstars="(\d+)"', x)}


def missions(g):
    """单人关卡，按选关界面的顺序分包：编号、文件名、星数；锁着的包写明还差什么。"""
    names = {m["i"]: m for m in g.ask("missions")["missions"]}
    got, out, solo = stars(), [], [p for p in g.ask("packs")["packs"] if p["type"] == 3 and not p["hidden"] and p["maps"]]
    stem = lambda i: Path(names[i]["file"]).stem
    for n, p in enumerate(solo, 1):
        rows = [f"  {i:3} {stem(i)}  " + (f"{got[names[i]['file']]} stars" if names[i]["file"] in got else "not won") for i in p["maps"] if i in names]
        won = sum(names[i]["file"] in got for i in p["maps"] if i in names)
        need = p["after"]
        if need.startswith("@"):
            need = "the pack before it is completed"
        elif p["locked"]:
            need = f"{need} are won in total"
        out.append(f"pack {n}: {won}/{len(rows)} won" + (f", LOCKED until {need}" if p["locked"] else ""))
        out += [] if p["locked"] else rows
    return "\n".join([f"{len(got)} missions won, {sum(got.values())} stars"] + out)


def skip_tutorials(g):
    """把教学关记成三星打过：写进存档副本的成绩文件，让游戏重读。原存档不动。返回记了哪几关。"""
    from game import SAVES, WORK
    f = WORK / "profile" / SAVES / "mapsaves.xml"
    root = ET.fromstring(f.read_bytes()) if f.exists() else ET.Element("MapSaves", version="2", gameVersion="112", extraStars="0", num="0")
    have = {m.get("name") for m in root.findall("Map")}
    new = [m for m in g.ask("missions")["missions"] if Path(m["file"]).stem.startswith("tut_") and m["file"] not in have]
    for m in new:
        ET.SubElement(root, "Map", name=m["file"], mapFileHash=str(m["hash"]), stars="3")
    if new:
        root.set("num", str(len(root.findall("Map"))))
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(ET.tostring(root, encoding="utf-8"))
        g.ask("records")
    return [Path(m["file"]).stem for m in new]


def loops(thing):
    """游戏里 onlyStopOnCancel 的摆设：用上了就一直做，不会完。"""
    return thing[1] == 3 and "Looping" in str(thing[5])


def crosses(door, path):
    """这条折线穿不穿过这扇门。"""
    x, z, nx, nz = door["x"], door["z"], door["nx"], door["nz"]
    for p, q in zip(path, path[1:]):
        a, b = ((v[0] - x) * nx + (v[1] - z) * nz for v in (p, q))
        if a * b < 0 or (a == 0) != (b == 0):
            k = a / (a - b)
            at = p[0] + k * (q[0] - p[0]), p[1] + k * (q[1] - p[1])
            if abs((at[0] - x) * -nz + (at[1] - z) * nx) < 0.6:
                return True
    return False


def begin(g):
    """部署完，停在 0 秒。全队默认停步射击（看见敌人先站住打完再走），和玩家按快捷键一样。"""
    kit = _roster(g)
    g.ask("deploy")
    time.sleep(1)
    for m in g.state()["me"]:  # 游戏会把这关上次的计划自动画回来，先清掉
        g.order(m["id"], "")
    g.ask("roe", "wait", 1)
    kit["gear"] = sorted([k["name"] for k in g.kit(m["id"]) if k["name"]] for m in g.state()["me"])
    _loadout_file().write_text(json.dumps(kit), "utf-8")
    return g


def _roster(g):
    """部署界面上这次带的人、各自的升级、小队点过的学说。"""
    b = g.ask("barracks")
    people = []
    for j in (p["who"] for p in b["places"] if p["who"] >= 0):
        try:
            up = sorted(n for n, owned in g.ask("upgrade", j)["items"] if owned)
        except Refused:
            up = []
        people.append([b["people"][j]["name"], up])
    try:
        taken = sorted([n, has] for n, has, _, _ in g.ask("doctrine")["items"] if has)
    except Refused:
        taken = []
    return {"people": sorted(people), "doctrine": taken}


def _loadout_file():
    from game import WORK
    return WORK / "loadout.json"


def loadout():
    """最近一次部署带的人马装备；没记下就是 None。"""
    try:
        return json.loads(_loadout_file().read_text("utf-8"))
    except (OSError, ValueError):
        return None


def pick(g, team):
    """换上这几个人。"Support@5" 是站 5 号位；不写位置就先用原来有人的位置。"""
    b, used = g.ask("barracks"), set()
    free = sorted(range(len(b["places"])), key=lambda i: b["places"][i]["who"] < 0)
    plan = []
    for want in team:
        want, _, spot = want.partition("@")
        fits = [j for j, p in enumerate(b["people"]) if j not in used and want.upper() in (p["class"].upper(), p["name"].upper())]
        if not fits:
            raise ValueError(f"no {want} left on the roster\n" + lineup(g))
        used.add(fits[0])
        plan.append((int(spot) - 1 if spot else None, fits[0]))
    for i, _ in plan:
        if i is not None:
            if i not in free:
                raise ValueError(f"no spot {i + 1}, or it is taken twice\n" + lineup(g))
            free.remove(i)
    for i, p in enumerate(b["places"]):
        if p["who"] >= 0:
            g.ask("assign", i, -1)
    for i, j in sorted(plan, key=lambda p: p[0] is None):
        g.ask("assign", free.pop(0) if i is None else i, j)


def lineup(g):
    """部署界面：能站的位置、能带的人。"""
    b = g.ask("barracks")
    try:
        shop, book = g.ask("shelf", 0, 1), g.ask("doctrine")
        money = [f"to spend: {shop['stars']} stars (shelf, unlock), {book['points']} doctrine points (doctrine), {shop['honors']} battle honors (upgrade)"]
    except Refused:
        money = []
    return "\n".join([f"up to {b['limit'] // 100} troopers"] + [f"spot {i} ({p['x']:.1f},{p['z']:.1f})" + (f" {b['people'][p['who']]['name']}" if p["who"] >= 0 else "") for i, p in enumerate(b["places"], 1)]
                     + [f"{p['name']} {p['class']} {p['gun']}" + (f" (counts as {p['cost'] / 100:g})" if p["cost"] != 100 else "") for p in b["people"]] + money)


SLOTS = {"primary": 1, "sight": 2, "ammo": 3, "muzzle": 4, "secondary": 5, "sight2": 6, "ammo2": 7, "muzzle2": 8, "helmet": 9, "nvg": 10, "armor": 11, "pouch1": 12, "pouch2": 13, "gear1": 14, "gear2": 15, "gear3": 16,
         **{f"special{i}": 17 + i for i in range(1, 10)}}


def soldier(g, who):
    people = g.ask("barracks")["people"]
    j = next((j for j, p in enumerate(people) if who.upper() == p["name"].upper()), None)
    if j is None:
        raise ValueError(f"no {who} on the roster\n" + lineup(g))
    return j


def _price(stars, honors):
    return f" (locked: {stars} stars)" if stars else f" (locked: {honors} battle honors)" if honors else ""


def shelf(g, who=None, slot=None):
    """部署时这个人某一格能换什么；不写格子就列全部，不写人就场上每个兵种列一份。带价的要先 unlock。"""
    if who is None:
        b = g.ask("barracks")
        placed = [b["people"][p["who"]] for p in b["places"] if p["who"] >= 0]
        kinds = {p["class"]: p["name"] for p in reversed(placed)}
        return "\n".join(f"== {kind} (as {name}; others of this class get the same list)\n{shelf(g, name)}" for kind, name in kinds.items())
    out, have = [], ""
    for name, i in SLOTS.items():
        if slot in (None, name):
            r = g.ask("shelf", soldier(g, who), i)
            have = f"to spend: {r['stars']} stars, squad battle honors {r['honors']}"
            if r["items"]:
                out.append(f"{name}: " + ", ".join(n + _price(s, h) for n, s, h in r["items"] if n))
    return "\n".join(out + [have, "info('name') shows what an item does"])


def info(name):
    """装备、学说节点、队员升级在游戏界面里的说明和数值。"""
    return gearinfo.describe(name)


def _redeploy(g, who=None):
    """已经站在场上的人重新上场，新装备、新本事才带得上。who 不写就是全体。"""
    for i, p in enumerate(g.ask("barracks")["places"]):
        if p["who"] >= 0 and who in (None, p["who"]):
            g.ask("assign", i, -1)
            g.ask("assign", i, p["who"])


def equip(g, who, slot, item, verb="equip"):
    """换装备，和装备界面里点它一样，记在存档副本里。verb="unlock"：先花星星或战功解锁，再换上。"""
    if slot not in SLOTS:
        raise ValueError("slots: " + ", ".join(SLOTS))
    j = soldier(g, who)
    g.ask(verb, j, SLOTS[slot], item)
    _redeploy(g, j)


def upgrade(g, who, name=None):
    """队员升级，一项花一点小队战功；不写名字就只看。"""
    j = soldier(g, who)
    if name:
        g.ask("upgrade", j, name)
        _redeploy(g, j)
    r = g.ask("upgrade", j)
    return f"squad battle honors {r['honors']}, {who} can take {r['limit']}: " + ", ".join(n + (" (has it)" if owned else "") for n, owned in r["items"])


def doctrine(g, name=None):
    """出场小队的学说，一级花一点；不写名字就只看。name="reset" 是界面上的重置按钮：退回全部点数。"""
    if name:
        g.ask("doctrine", name)
        _redeploy(g)
    r = g.ask("doctrine")
    items = [(n, n + (f" {has}/{top}" if top > 1 else ""), has, why) for n, has, top, why in r["items"]]
    out = [f"squad level {r['level']}, {r['points']} doctrine points to spend; doctrine('reset') gives all points back"]
    for label, picked in (("taken", lambda has, why: has), ("can take", lambda has, why: not why), ("later, no points now", lambda has, why: why == "no points left" and not has),
                          ("locked", lambda has, why: why and not has and why != "no points left")):
        lines = [f"  {shown}" + (f" [{why}]" if label == "locked" else "") + f": {gearinfo.blurb(n)}" for n, shown, has, why in items if picked(has, why)]
        if lines:
            out += [label + ":", *lines]
    return "\n".join(out)


CLI = """squad.py missions    single missions in order: number, stars, which packs are locked
squad.py skip-tutorials    record the tutorial missions as won (3 stars) in the save copy
squad.py enter 1 [Support Assault ...]    enter mission 1 and deploy, stops at 0 s
squad.py prep 1    stop at deployment: lineup, then pick NAME[@spot] ..., shelf NAME [slot], equip NAME slot ITEM, deploy
squad.py unlock NAME slot ITEM | upgrade NAME [UPGRADE] | doctrine [NODE | reset]    at deployment: spend stars, battle honors, doctrine points
squad.py info ITEM    what an item, doctrine node or upgrade does
squad.py coverage [now] [map.png]    what the squad watches right now
squad.py map | report | log [DEBUG|INFO|WARN|ERROR] | gear | spot 3 -7 | cover 3 -7 from 5 -2 | chart FILE.png
squad.py say "1: to 3 -7 left, kick" ["2: ..."] | code A | pause | resume | restart
squad.py camera auto | off | 2"""


def main(a):
    what, rest = a[0] if a else "report", a[1:]
    if what == "enter":
        enter("lead", int(rest[0]), rest[1:])
    elif what == "prep":
        print(lineup(enter("lead", int(rest[0]), rest[1:], go=False)))
    elif what == "pick":
        pick(Game("lead"), rest)
    elif what == "shelf":
        print(shelf(Game("lead"), *rest))
    elif what == "equip":
        equip(Game("lead"), rest[0], rest[1], " ".join(rest[2:]))
    elif what == "unlock":
        equip(Game("lead"), rest[0], rest[1], " ".join(rest[2:]), "unlock")
    elif what == "info":
        print(info(" ".join(rest)))
    elif what == "upgrade":
        print(upgrade(Game("lead"), *rest))
    elif what == "doctrine":
        print(doctrine(Game("lead"), " ".join(rest) or None))
    elif what == "deploy":
        begin(Game("lead"))
    elif what == "missions":
        print(missions(Game("lead")))
    elif what == "skip-tutorials":
        print("recorded as won:", ", ".join(skip_tutorials(Game("lead"))) or "nothing new")
    elif what == "coverage":
        q = Squad()
        text, picture = q.coverage(rest[0] if rest else "now", draw=len(rest) > 1)
        if picture:
            picture.save(rest[1])
        print(text)
    elif what in ("pause", "resume", "restart"):
        Game("lead").ask(what)
    elif what == "code":
        Game("lead").code(rest[0].upper())
    elif what in ("map", "report", "log", "gear", "spot", "cover", "chart", "say", "camera"):
        q = Squad()
        if what == "say":
            print("\n".join(f"{n}: {r}" for n, r in q.say("\n".join(rest)).items()))
        elif what == "camera":
            q.game.ask("camera", {"auto": "on", "off": "off"}.get(rest[0]) or q.people[int(rest[0])])
        elif what == "chart":
            q.chart().save(rest[0])
        elif what == "cover":
            where, toward = " ".join(rest).split(" from ")
            print(q.cover(where, toward))
        else:
            print({"map": q.plan.table, "report": q.report, "gear": q.gear, "log": lambda: q.story(*rest), "spot": lambda: q.spot(" ".join(rest))}[what]())
    else:
        print(CLI, STEPS, sep="\n\n")


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        main(sys.argv[1:])
    except (Refused, ValueError, KeyError) as e:
        sys.exit(f"{type(e).__name__}: {e}")
