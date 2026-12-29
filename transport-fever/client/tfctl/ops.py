"""跨命令的操作：推进时间、线路规划、整条公路货运线。决策部分是纯函数，便于单元测试。"""
from __future__ import annotations

import json
import math
from functools import lru_cache

from .client import ROOT, BridgeError, Client


@lru_cache
def gamedata(game: str) -> dict:
    """tools/build_gamedata.py 从游戏资源导出的配方和常数。仓库不附带，要先从自己的游戏生成。"""
    p = ROOT / "client/tfctl/data" / f"{game}.json"
    if not p.is_file():
        raise BridgeError(f"缺少配方数据 {p.name}：plan、route 要用它。按 README 的“生成配方数据”运行 tools/build_gamedata.py {game}")
    return json.loads(p.read_text(encoding="utf-8"))


# ------------------------------------------------------------------ 推进
def advance(c: Client, days: float = 30, speed: int = 3, floor: float | None = None, step: float = 60) -> dict:
    """推进 days 天（分段，每段不超过 step 天），返回起止日期和余额变化。"""
    days, first, last, total = float(days), None, None, 0.0
    while days > 0.01:
        d = min(days, step)
        args = {"days": d, "speed": int(speed)}
        if floor is not None:
            args["floor"] = floor
        r = c.call("advance", timeout=60 + d * 4, **args)
        first = first or r["from"]
        last = r
        total += r.get("change") or 0
        days -= d
        if r.get("stopped"):
            break
    if last is None:
        raise BridgeError("days 必须大于 0")
    return {"from": first, "to": last["to"], "balance": last["balance"], "change": total, "stopped": last.get("stopped")}


# ------------------------------------------------------------------ 规划
def recipes(game: str) -> dict:
    return gamedata(game)["industries"]


def dist(a, b) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def candidates(industries: list[dict], towns: list[dict], rec: dict) -> list[dict]:
    """所有“产地 → 用地”的组合：工业到工业按配方，工业到城市按城市需求。"""
    out = []
    for s in industries:
        for cargo in rec.get(s["type"], {}).get("out", {}):
            for d in industries:
                if d["id"] != s["id"] and cargo in rec.get(d["type"], {}).get("in", {}):
                    out.append({"cargo": cargo, "from": s, "to": d, "town": False})
            for t in towns:
                if any(n["cargo"] == cargo for n in t.get("needs") or []):
                    out.append({"cargo": cargo, "from": s, "to": t, "town": True})
    return out


def yearly(game: str, distance: float, detour: float, model: dict, year_s: float, load_s: float) -> dict:
    """一辆车在这条线上的年运次、运量、收入（单程有货、回程空）。收入系数来自 gamedata，按实测校准。"""
    road = distance * detour
    v = model["kmh"] / 3.6 * gamedata(game)["income"]["speed_efficiency"]
    trip = 2 * road / v + load_s
    trips = year_s / trip
    cargo = trips * model["cap"]
    fare = gamedata(game)["income"]["per_item_meter"] * distance + gamedata(game)["income"]["per_item_base"]
    return {"trip_s": trip, "trips": trips, "cargo": cargo, "income": cargo * fare, "fare": fare}


def supply_of(ind: dict, cargo: str) -> float:
    """这个工业一年能给出多少这种货。TF3 按货种给上限；加工厂没有原料进来就按 0 算。TF2 只有总产量。"""
    out = ind.get("out")
    if isinstance(out, dict):
        x = out.get(cargo) or {}
        fed = not ind.get("in") or any(v.get("delivered") for v in ind["in"].values())
        return (x.get("max") or 0) if fed else 0
    return ind.get("production") or 0


def rank(game: str, cands: list[dict], models: list[dict], year_s: float, active: set[int] = frozenset(), *,
         roads: dict[tuple[int, int], float | None] | None = None, load_s: float = 40, min_d: float = 400, max_d: float = 6000,
         max_vehicles: int = 20, existing: dict[tuple[int, int], dict] | None = None) -> list[dict]:
    """按回本年限排序。车队规模取“运完产量”和 max_vehicles 中较小的。
    roads 给出 (起, 讫) 的现有公路距离（None=不通）；绕路超过 1.7 倍就按修一条连接路计价。没给的按 1.3 倍估。
    first_income_days 是发车到第一笔收入的天数（早期马车几公里就要上百天），这段时间只有支出。
    existing 给出已有线路 {(起, 讫): {"id", "vehicles"}}：只算加车的钱，n 是还要加的车数。"""
    inc = gamedata(game)["income"]
    out = []
    for k in cands:
        d = dist(k["from"]["pos"], k["to"]["pos"])
        if not min_d <= d <= max_d:
            continue
        key = (k["from"]["id"], k["to"]["id"])
        build_road = 0.0
        detour = 1.3
        if roads is not None and key in roads:
            r = roads[key]
            if r is None or r > 1.7 * d:
                build_road, detour = d * 1.1, 1.15
            else:
                detour = max(1.0, r / d)
        fit = [dict(m, cap=m["caps"]) for m in models if isinstance(m["caps"], (int, float))] or \
              [dict(m, cap=m["caps"][k["cargo"]]) for m in models if k["cargo"] in m["caps"]]
        # 上游没有货的加工厂先不考虑：除非它的原料已经在运
        supply = supply_of(k["from"], k["cargo"])
        waiting = not supply and k["from"]["id"] not in active
        best = None
        for m in fit:
            y = yearly(game, d, detour, m, year_s, load_s)
            want = supply or 25
            n = max(1, min(max_vehicles, math.ceil(want / y["cargo"]))) if y["cargo"] else 1
            old = (existing or {}).get(key)
            invest = 2 * inc["station_cost"] + inc["depot_cost"] + build_road * inc["road_cost_per_meter"]
            if old:
                n, invest = n - old["vehicles"], 0
                if n <= 0:
                    continue
            net = min(y["cargo"] * n, want) * y["fare"] - m["running"] * n
            invest += m["price"] * n
            e = {"cargo": k["cargo"], "from": k["from"]["id"], "to": k["to"]["id"], "from_name": k["from"]["name"], "to_name": k["to"]["name"],
                 "distance": round(d), "road_to_build": round(build_road) or None, "model": m["model"], "add_to_line": old and old["id"], "vehicles": n,
                 "first_income_days": round((y["trip_s"] + load_s) / 2 / (year_s / 365)), "net_per_vehicle": round(y["income"] - m["running"]), "net_per_year": round(net),
                 "invest": round(invest), "payback_years": round(invest / net, 1) if net > 0 else None, "needs_input_first": waiting or None}
            if best is None or (e["payback_years"] or 1e9) < (best["payback_years"] or 1e9):
                best = e
        if best:
            out.append(best)
    # 单车收益受车速限制、几乎不随距离变，所以按回本年限排，年净利只用来分高下
    out.sort(key=lambda e: (bool(e["needs_input_first"]), e["payback_years"] or 1e9, -e["net_per_year"]))
    return out


def plan(c: Client, n: int = 10, cargo: str | None = None, max_d: float = 6000, max_vehicles: int = 20) -> list[dict]:
    """两遍：先按直线距离粗排，再对前面的候选查真实公路距离重排。"""
    n = int(n)
    t = c.call("state")
    if t.get("where") != "game":
        raise BridgeError("不在对局中")
    ind, towns = c.call("industries"), c.call("towns")
    models = [m for m in c.call("models", carrier="road") if m.get("price") and m.get("kmh")]
    fed = {i["id"] for i in ind if i.get("consumedLastYear") or any(x.get("delivered") for x in (i.get("in") or {}).values())}
    ks = [k for k in candidates(ind, towns, recipes(c.game)) if not cargo or k["cargo"] == cargo.upper()]
    kw = {"max_d": max_d, "max_vehicles": max_vehicles, "existing": served(c.call("lines"), c.call("stations"), ks)}
    ys = year_seconds(t)
    first = rank(c.game, ks, models, ys, fed, **kw)[: 40]
    by = {e["id"]: e for e in (*ind, *towns)}
    roads: dict[tuple[int, int], float | None] = {}
    for e in first:
        k = (e["from"], e["to"])
        if k not in roads:
            r = c.call("road.distance", a=by[k[0]]["pos"], b=by[k[1]]["pos"])
            roads[k] = r.get("road") if r["reachable"] else None
    keep = [k for k in ks if (k["from"]["id"], k["to"]["id"]) in roads]
    return rank(c.game, keep, models, ys, fed, roads=roads, **kw)[:n]


def served(lines: list[dict], stations: list[dict], cands: list[dict], reach: float = 300) -> dict[tuple[int, int], dict]:
    """哪些“产地 → 用地”已经有线路：线路首末站分别在两端附近。"""
    pos = {s["group"]: s["pos"] for s in stations}
    out = {}
    for li in lines:
        g = [pos.get(s["group"]) for s in li["stops"]]
        if len(g) < 2 or g[0] is None or g[1] is None:
            continue
        for k in cands:
            if dist(g[0], k["from"]["pos"]) < reach and dist(g[1], k["to"]["pos"]) < reach:
                out[(k["from"]["id"], k["to"]["id"])] = {"id": li["id"], "vehicles": li["vehicles"]}
    return out


def year_seconds(state: dict) -> float:
    return state.get("yearSeconds") or state["msPerDay"] * 365.25 / 1000


# ------------------------------------------------------------------ 整条线
def best_bus(models: list[dict]) -> dict:
    """客车按 载客 × 时速 ÷ 价格 选性价比最高的。"""
    fit = [m for m in models if m.get("price") and m.get("kmh") and m.get("caps")]
    if not fit:
        raise BridgeError("当前年份没有客车可买")
    return max(fit, key=lambda m: m["caps"] * m["kmh"] / m["price"])


def route(c: Client, **a) -> dict:
    """建一整条公路线：两端车站（已有就复用）、连接路、车库、线路、买车。
    货运：from/to 是产地和用地；客运：cargo=PASSENGERS，from/to 是两座城市。
    参数：from/to 实体 id；model、count 可省（按规划取）；cargo 固定货种；reuse=false 强制新建车站。
    开工前先估总价，钱不够直接拒绝；中途失败会列出已经建好的部分。"""
    src, dst = a.get("from"), a.get("to")
    if not src or not dst:
        raise BridgeError("需要 from=<实体id> to=<实体id>")
    st = c.call("state")
    before = st["balance"]
    ind = {i["id"]: i for i in c.call("industries")}
    towns = {t["id"]: t for t in c.call("towns")}
    ends = {k: ind.get(k) or towns.get(k) for k in (src, dst)}
    for k, e in ends.items():
        if not e:
            raise BridgeError(f"实体 {k} 不是工业也不是城市")
    bus = str(a.get("cargo") or "").upper() == "PASSENGERS"
    if bus and (src not in towns or dst not in towns):
        raise BridgeError("客运线的两端必须都是城市")
    models = [m for m in c.call("models", carrier="road", **({"cargo": "PASSENGERS"} if bus else {})) if m.get("price") and m.get("kmh")]
    model, count = a.get("model"), a.get("count")
    if bus:
        model, count = model or best_bus(models)["model"], count or 4
    elif not model:
        p = [r for r in rank(c.game, candidates(list(ind.values()), list(towns.values()), recipes(c.game)), models, year_seconds(st), set(ind), min_d=0, max_d=1e9)
             if r["from"] == src and r["to"] == dst and (not a.get("cargo") or r["cargo"] == str(a["cargo"]).upper())]
        if not p:
            raise BridgeError(f"{ends[src]['name']} 的产物送不到 {ends[dst]['name']}（配方或城市需求对不上）")
        model, count = p[0]["model"], count or min(p[0]["vehicles"], 8)
        a["cargo"] = p[0]["cargo"]
    count = int(count or 4)
    price = next((m["price"] for m in models if m["model"] == model), None)
    if price is None:
        raise BridgeError(f"现在买不到 {model}")

    # 哪些能复用，还要花多少
    stations = c.call("stations") if a.get("reuse", True) else []
    near = {k: min((s for s in stations if bool(s.get("cargo")) != bus and (k in s["covers"] if "covers" in s else dist(s["pos"], ends[k]["pos"]) < 200)),
                   key=lambda s: dist(s["pos"], ends[k]["pos"]), default=None) for k in (src, dst)}
    depots = [d for d in c.call("depots") if d["carrier"] == "road" and dist(d["pos"], ends[src]["pos"]) < 1500]
    inc = gamedata(c.game)["income"]
    need = price * count + inc["station_cost"] * sum(v is None for v in near.values()) + (0 if depots else inc["depot_cost"])
    if need > before:
        raise BridgeError(f"这条线至少要 {need:.0f}，现金只有 {before:.0f}；减少车数或先攒钱")

    steps: list[str] = []
    try:
        groups, spots = [], []
        for k in (src, dst):
            if near[k]:
                groups.append(near[k]["group"])
                spots.append(near[k]["pos"])
                steps.append(f"复用车站 {near[k]['id']}（{ends[k]['name']}）")
                continue
            where = {"near": k} if k in ind or c.game == "tf3" else {"pos": ends[k]["pos"]}
            r = c.call("build.station", timeout=90, kind="bus_station" if bus else "truck_station", cargo=a.get("cargo"), **where)
            if r.get("covers") is False and not bus:
                raise BridgeError(f"车站 {r['station']} 没有覆盖到 {ends[k]['name']}")
            groups.append(r["stationGroup"])
            spots.append(r["pos"])
            steps.append(f"建车站 {r['station']}（{ends[k]['name']}，{r['cost']}）")
        # 现有公路绕得太远就先修一条直连的
        way = c.call("road.distance", a=spots[0], b=spots[1])
        if not way["reachable"] or way["road"] > float(a.get("max_detour") or 1.7) * way["straight"]:
            limit = float(a.get("max_road_cost") or inc["road_cost_per_meter"] * way["straight"] * 3)
            r = c.call("build.road", timeout=120, a=spots[0], b=spots[1], maxCost=limit)
            after = c.call("road.distance", a=spots[0], b=spots[1])
            steps.append(f"修路 {r['length']} m（{r['cost']:.0f}），行车距离 {way.get('road') or '不通'} → {after.get('road')} m")
        if depots:
            depot = min(depots, key=lambda d: dist(d["pos"], ends[src]["pos"]))["id"]
        else:
            where = {"near": src} if src in ind else {"pos": ends[src]["pos"]}
            r = c.call("build.depot", timeout=90, **where)
            depot = r["depot"]
            steps.append(f"建车库 {depot}（{r['cost']}）")
        name = a.get("name") or f"{a.get('cargo') or ''} {ends[src]['name']}-{ends[dst]['name']}".strip()
        line = c.call("line.create", name=name, stops=groups if bus else [{"group": groups[0], "load": "any", "maxWait": -1}, {"group": groups[1]}])
        steps.append(f"建线 {line['id']}")
        buy = c.call("vehicle.buy", timeout=120, model=model, line=line["id"], count=count, depot=depot, gap=8)
        steps.append(f"买车 {len(buy['vehicles'])} 辆 {model.split('/')[-1]}（{buy['spent']}）")
    except BridgeError as e:
        raise BridgeError(f"{e}\n已完成：{'；'.join(steps) or '无'}。已建的车站和车库会在下次 route 时复用") from e
    return {"line": line["id"], "name": name, "vehicles": buy["vehicles"], "spent": before - c.call("state")["balance"], "steps": steps}
