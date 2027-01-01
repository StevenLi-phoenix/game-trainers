"""讲解局开工时一次读取地图和队伍。只活在 Workday.setup 的局部作用域，不缓存进入循环后的状态。"""
from ..client import GameError


class Opening:
    QUERIES = (("map.passages", {}), ("camera.get", {"show": True, "layout": True}),
               ("manage.state", {}), ("equip.list", {}), ("mission.list", {"all": True}), ("plan.status", {}))

    def __init__(self, c, director):
        self.c, self.data, self.full, self.entries = c, {}, None, {}
        replies = c.call("batch", cmds=[{"cmd": cmd, "args": args} for cmd, args in self.QUERIES])
        for (cmd, args), r in zip(self.QUERIES, replies):
            if r.get("ok"):
                self.data[cmd] = r["result"]
        cam = self.data.get("camera.get") or {}
        if cam.get("rooms"):
            director.layout(cam)
            self.entries = {int(k): p[2] for k, p in cam["rooms"].items() if len(p) > 2 and p[2]}

    def call(self, cmd, **kw):
        if cmd == "agent.info" or (cmd == "manage.state" and kw.get("full")):
            # Ser.Agent(a, true) 和 agent.info 相同。只在练正义、组击杀队时取。
            if self.full is None:
                try:
                    self.full = self.c.call("manage.state", full=True)
                except GameError:
                    return self.c.call(cmd, **kw)
            if cmd == "manage.state":
                return self.full
            a = next((a for a in self.full["agents"] if a["id"] == kw["agent"]), None)
            return a or self.c.call(cmd, **kw)
        if cmd in self.data and (cmd, kw) in self.QUERIES:
            return self.data[cmd]
        return self.c.call(cmd, **kw)
