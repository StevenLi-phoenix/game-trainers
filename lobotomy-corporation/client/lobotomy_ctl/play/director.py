"""讲解局的监控镜头。所有取景都用本轮 camera.get，动作放在作战命令之后同批发出。"""
from __future__ import annotations

from dataclasses import dataclass

from .. import knowledge as kb
from ..clock import time

HOLD = 4.5            # 真实秒，含游戏自身的 0.2 秒移动；49 强制加速时也留够时间
OVERVIEW = 12.0
PAD = 1.0             # 世界坐标，给相机抖动和浮点舍入留边


@dataclass(frozen=True)
class Aim:
    priority: int
    kind: str
    id: int | str
    x: float
    y: float
    ortho: float
    reason: str
    subject: tuple | None = None


def sides(view, z):
    """相机整个视口在禁区矩形的哪一侧。两端有共同侧 ⇒ 线性移动和缩放全程都不会扫过。"""
    x, y, h = view["x"], view["y"], view["ortho"]
    w = h * view["aspect"]
    return (x + w <= z["x"] - z["rx"], x - w >= z["x"] + z["rx"],
            y + h <= z["y"] - z["ry"], y - h >= z["y"] + z["ry"])


def frame(cam: dict, aim: Aim) -> tuple | None:
    """把中心限制在地图内、目标在画面中间 76%、穿刺乐园仍可见（工作/出逃中）。
    对幸灾乐祸选同侧构图，过不去就换目标。开工已在全景内时只能移出，落稳前禁派工。
    """
    left, bottom, right, top, maximum = cam["bounds"]
    for h in dict.fromkeys((min(aim.ortho, maximum), min(7., maximum), 5.)):
        if h < 5:
            continue
        w = h * cam["aspect"]
        regions = [(max(left, aim.x - .76*w), max(bottom, aim.y - .76*h),
                    min(right, aim.x + .76*w), min(top, aim.y + .76*h))]
        for z in cam["zones"]:
            if z["keep"]:
                if z["busy"]:
                    regions = [(max(l, z["x"] - w + PAD), max(b, z["y"] - h + PAD),
                                min(r, z["x"] + w - PAD), min(t, z["y"] + h - PAD)) for l, b, r, t in regions]
                continue
            old = sides(cam, z)
            dx, dy = z["rx"] + w + PAD, z["ry"] + h + PAD
            pieces = []
            for l, b, r, t in regions:
                options = [(l, b, min(r, z["x"] - dx), t), (max(l, z["x"] + dx), b, r, t),
                           (l, b, r, min(t, z["y"] - dy)), (l, max(b, z["y"] + dy), r, t)]
                pieces.extend(box for ok, box in zip(old, options) if ok or not any(old))
            regions = pieces
        fits = [(min(r, max(l, aim.x)), min(t, max(b, aim.y)), h) for l, b, r, t in regions if l <= r and b <= t]
        if fits:
            return min(fits, key=lambda p: (p[0] - aim.x)**2 + (p[1] - aim.y)**2)
    return None


class Director:
    def __init__(self, ctx):
        self.ctx, self.main = ctx, {}
        self.rooms, self.passages = {}, {}
        self.current = None
        self.since = -1e9
        self.pending = None
        self.ending = False
        self.missing = False

    def layout(self, cam):
        self.rooms = {int(k): p[:2] for k, p in cam["rooms"].items()}
        self.passages = cam["passages"]

    def prepare(self, s, cam, loop):
        """在派工前确定可用房间。没读到判定框、正在移动或进入结局就不碰镜头敏感工作。"""
        if self.ctx.day == 50 and (s.get("energy") or 0) >= .85 * (s.get("energyNeed") or 1e9):
            self.ending = True  # 过场会清 coreSuppression，不能随之解除
        self.cam = cam or {}
        if self.cam.get("rooms"):
            self.layout(self.cam)
            loop.extra[1] = ("camera.get", {"show": True})  # 静态地图只读一次
        self.sensitive = {x["id"] for x in s.get("creatures") or []
                          if any(kb.rule(x.get("metaId")).get(k) for k in ("camera_on", "camera_away"))}
        zones = {z["id"]: z for z in self.cam.get("zones") or []}
        self.ready = bool(self.cam.get("bounds") and "zones" in self.cam and self.rooms and self.sensitive <= zones.keys())
        if not self.ready and not self.missing:
            self.ctx.note("未读到讲解镜头的地图或判定框，暂不移镜和派镜头敏感工作")
            self.missing = True
        if not self.ready or self.ending or self.cam.get("moving"):
            self.blocked = self.sensitive.copy()
        else:
            self.blocked = {i for i, z in zones.items() if any(sides(self.cam, z)) == z["keep"]}
        return self.blocked.copy()

    def _position(self, unit):
        p = self.passages.get(unit.get("passage"))
        if p:
            return (unit["x"] if unit.get("x") is not None else p[0], p[1])
        return self.rooms.get(unit.get("target")) if unit.get("state") == "MANAGE" else None

    def _aims(self, s, acts, agents, now):
        """同档优先留在原目标。战斗锚点选接敌员工或附近收容室，另记敌人和构图中心。"""
        critical = {p["target"] for c, p in acts if c == "bullet.fire" and p.get("kind") == "agent"}
        hit = {e.get("agent") for e in s.get("events") or [] if e.get("type") == "dmg"}
        for i, a in agents.items():
            pt = self._position(a)
            if not pt:
                continue
            if a.get("panic") or a.get("attracted") or a.get("state") == "CANNOT_CONTROLL":
                yield Aim(6, "agent", i, *pt, 7, "失控或恐慌")
            elif i in critical or i in hit and min(a.get("hp", 1) / (a.get("maxHp") or 1), a.get("sp", 1) / (a.get("maxSp") or 1)) < .5:
                yield Aim(6, "agent", i, *pt, 7, "救援受伤员工")
        focus = {(p.get("kind"), p.get("target")) for c, p in acts if c == "agent.suppress"}
        for h in (s.get("hostiles") or []) + (s.get("bosses") or []):
            pt = self._position(h)
            if not pt or h.get("metaId") and kb.rule(h["metaId"]).get("camera_away"):
                continue
            near = [a for a in agents.values() if a.get("passage") == h.get("passage") and a.get("x") is not None]
            if h.get("kind") == "boss" and not (near or h.get("action")):
                continue
            if h.get("kind") == "creature" and kb.rule(h.get("metaId")).get("no_suppress") and not near:
                continue
            x, y = pt
            subject = h["kind"], h["id"]
            score = 4 if subject in focus or near else 3
            if near:
                a = min(near, key=lambda u: abs(u["x"] - x))
                if abs(a["x"] - x) < 12:
                    x = (x + a["x"]) / 2
                kind, ident = "agent", a["id"]
            else:
                # 敌人尚未接敌。view 只有 agent/room，用最近房间定位，不伪造员工 id。
                kind = "room"
                ident = min(self.rooms, key=lambda i: (self.rooms[i][0]-x)**2 + (self.rooms[i][1]-y)**2)
            yield Aim(score, kind, ident, x, y, 9, "战斗 " + str(h.get("ordealType") or h.get("name") or h["kind"]), subject)
        for m in sorted(s.get("meltdowns") or [], key=lambda m: m.get("secondsLeft") or 0):
            i = m["creature"]
            if i in self.rooms:
                urgent = not m.get("handledBy") and (m.get("secondsLeft") or 0) < 12
                yield Aim(5 if urgent else 2, "room", i, *self.rooms[i], 8, "紧急熔毁" if urgent else "处理熔毁")
        if self.pending and now - self.pending[0] <= 10:
            yield self.pending[1]
        # 空闲时轮看有员工的部门，优先让主房间和员工一起入画。
        depts = {}
        for a in agents.values():
            p = self._position(a)
            if p:
                depts.setdefault(a.get("sefira"), (a["id"], p))
        for name, (i, pt) in depts.items():
            center = self.passages.get(self.main.get(name))
            if center and abs(center[0] - pt[0]) < 18 and abs(center[1] - pt[1]) < 10:
                pt = center
            yield Aim(0, "agent", i, *pt, 16, f"{name} 部门全景")
        for i, pt in self.rooms.items():
            yield Aim(-1, "room", i, *pt, 11, "设施全景")

    def _bridge(self, aim):
        """战场在禁区另一侧时，用有内容的相邻收容室作转场。每段都重新读实景，不排队盲走。"""
        cam = self.cam
        for z in cam["zones"]:
            if z["keep"] or not any(sides(cam, z)):
                continue
            # 最多两个拐角。例如从左侧到右侧，先左上，再右上。
            l, b, r, t, _ = cam["bounds"]
            corners = []
            for dx in (-1, 1):
                for dy in (-1, 1):
                    h = 5.
                    w = h * cam["aspect"]
                    x = z["x"] + dx * (z["rx"] + w + PAD)
                    y = z["y"] + dy * (z["ry"] + h + PAD)
                    if not (l <= x <= r and b <= y <= t):
                        continue
                    i, pt = min(self.rooms.items(), key=lambda item: (item[1][0]-x)**2 + (item[1][1]-y)**2)
                    if abs(pt[0]-x) < w * .85 and abs(pt[1]-y) < h * .85:
                        corners.append((dict(cam, x=x, y=y, ortho=h), Aim(2, "room", i, *pt, h, "绕开幸灾乐祸")))
            good = [p for p, _ in corners if frame(p, aim)]
            paths = []
            for p, anchor in corners:
                common = lambda a, b: any(i and j for i, j in zip(sides(a, z), sides(b, z)))
                if common(cam, p) and (p in good or any(common(p, q) for q in good)):
                    paths.append((p not in good, (p["x"] - aim.x)**2 + (p["y"] - aim.y)**2, anchor, p))
            if paths:
                _, _, anchor, p = min(paths, key=lambda e: e[:2])
                return anchor, (p["x"], p["y"], p["ortho"])
        return aim, None

    def direct(self, s, acts):
        """在所有战斗分支返回后统一把关，覆盖熔毁、齐射、探按钮和日常工作。"""
        now = time.monotonic()
        result = []
        jobs = []
        for c, p in acts:
            if c == "camera.move":
                continue
            if c == "agent.work":
                i = p.get("creature")
                if i in self.blocked:
                    continue
                if i in self.sensitive:
                    p = dict(p, show=True)  # 到执行帧再由插件复核
                if i in self.rooms and i not in self.sensitive:
                    jobs.append(i)
            result.append((c, p))
        if not self.ready or self.ending or self.cam.get("moving") or s.get("gameState") == "PAUSE":
            return result
        if jobs:
            i = jobs[0]
            self.pending = (now, Aim(1, "room", i, *self.rooms[i], 7, "刚派工"))
        # 穿刺乐园离屏会立刻扣计数器。派出至进门也要锁定，熔毁时先取景再派工。
        active = {p.get("creature") for c, p in result if c == "agent.work"}
        agents = {a["id"]: a for a in s.get("agents") or [] if not a.get("dead")}
        active.update(a.get("target") for a in agents.values() if a.get("state") == "MANAGE")
        active.update(m.get("creature") for m in s.get("meltdowns") or [])
        cam = self.cam
        tree = next((z for z in cam["zones"] if z["keep"] and (z["busy"] or z["id"] in active)), None)
        unsafe = any(not z["keep"] and not any(sides(cam, z)) for z in cam["zones"])
        if tree:
            if not any(sides(cam, tree)) and not unsafe:
                return result
            aims = [Aim(7, "room", tree["id"], tree["x"], tree["y"], 7, "锁定穿刺乐园")]
        elif now - self.since < HOLD and not unsafe:
            return result
        else:
            aims = sorted(self._aims(s, result, agents, now), key=lambda a: (
                -a.priority, a != self.current, self.current is not None and a.id == self.current.id and a.priority == 0))
        for aim in aims:
            # 旧全景未满 12 秒不切同级，之后换部门；战斗中不跟着小幅走动抖镜。
            if not unsafe and not tree and self.current:
                if aim.priority <= 0 and self.current.priority <= 0:
                    if now - self.since < OVERVIEW:
                        return result
                    if aim.id == self.current.id and aim.kind == self.current.kind:
                        continue
                elif aim.priority == self.current.priority and now - self.since < 7 and aim.kind == self.current.kind and aim.id != self.current.id:
                    return result
                if (abs(cam["x"] - aim.x) < .52 * cam["ortho"] * cam["aspect"]
                        and abs(cam["y"] - aim.y) < .52 * cam["ortho"] and abs(aim.ortho - cam["ortho"]) < 3):
                    return result
            shot = frame(cam, aim)
            if not shot and aim.priority >= 2 and not tree and len(cam["zones"]) == 1:
                aim, shot = self._bridge(aim)
            if shot:
                x, y, ortho = shot
                if max(abs(x - cam["x"]), abs(y - cam["y"]), abs(ortho - cam["ortho"])) < .1:
                    continue  # 在地图或禁区边缘，已在最佳构图
                self.since, self.current = now, aim
                enemy = {"kind": aim.subject[0], "id": aim.subject[1]} if aim.subject else None
                self.ctx.trace("camera", target={"kind": aim.kind, "id": aim.id}, x=x, y=y, ortho=ortho,
                               reason=aim.reason, targetX=aim.x, targetY=aim.y, frame=cam.get("frame"), enemy=enemy)
                key = f"{aim.kind}/{aim.id}"
                if enemy:
                    key += f"/{enemy['kind']}/{enemy['id']}"
                result.append(("camera.move", {"show": True, "x": x, "y": y, "ortho": ortho, "shotTarget": key}))
                break
        return result
