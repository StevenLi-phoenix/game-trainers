"""从游戏资源导出客户端要用的静态数据：工业配方、货物、收入系数。

  python tools/build_gamedata.py tf2                      直接读游戏安装目录里的 construction.zip
  python tools/extract_scripts.py tf3                     TF3 要先抽出脚本
  uv run --with lupa python tools/build_gamedata.py tf3
写到 client/tfctl/data/<game>.json。配方来自游戏脚本；收入和建设费用系数在下面的 INCOME，标了来源。
"""
import json
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "client"))
from tfctl.client import game_dir  # noqa: E402


# 1900 年开局、小地图上实测或从公式得出的系数，只用于规划时估价；真实费用由游戏扣。
INCOME = {
    "tf2": {"per_item_meter": 2.0, "per_item_base": 0, "speed_efficiency": 0.85, "road_cost_per_meter": 85, "station_cost": 152000, "depot_cost": 17000,
            "source": "实测（简单难度，站间直线 1458 m）：在途越久单价越低，2.28 → 1.85 每件每米，取保守值 2.0；道路 1145 m 约 9.4 万；车站约 14.9–15.4 万；车库 1.5–1.7 万"},
    "tf3": {"per_item_meter": 3.8, "per_item_base": 0, "speed_efficiency": 0.85, "road_cost_per_meter": 75, "station_cost": 145000, "depot_cost": 300000,
            "source": "单价 3.8 每件每米与实测一致（24 件 259,215，按产地到收货建筑 2842 m）；车速折扣实测 0.83–0.95；车站约 14.3 万、车库 26–38 万（含平整土地）；乡道加挖填按 75 估"},
}


def tf2() -> dict:
    ind = {}
    with zipfile.ZipFile(game_dir("tf2") / "res/construction/construction.zip") as z:
        for n in z.namelist():
            if not re.fullmatch(r"industry/\w+\.con", n):
                continue
            s = z.read(n).decode("utf-8", "replace")
            m = re.search(r"stockListConfig\s*=\s*\{\s*stocks\s*=\s*\{(.*?)\}\s*,\s*rule\s*=\s*\{\s*input\s*=\s*\{(.*?)\}\s*,\s*output\s*=\s*\{(.*?)\}\s*,\s*capacity\s*=\s*(\d+)", s, re.S)
            if not m:
                continue
            stocks = re.findall(r'"(\w+)"', m[1])
            amounts = [int(x) for x in re.findall(r"\d+", m[2])]
            ind[n[9:-4]] = {"in": dict(zip(stocks, amounts)), "out": {k: int(v) for k, v in re.findall(r"(\w+)\s*=\s*(\d+)", m[3])}, "capacity": int(m[4])}
    return {"industries": ind}


def block(s: str, start: str) -> str | None:
    """取 `start` 后面第一个配平的 {...}（跳过注释和字符串）。"""
    i = s.find(start)
    if i < 0:
        return None
    i = s.index("{", i)
    depth, j = 0, i
    while j < len(s):
        if s.startswith("--", j):
            j = s.index("\n", j)
        elif s[j] == '"':
            j = s.index('"', j + 1)
        elif s[j] == "{":
            depth += 1
        elif s[j] == "}":
            depth -= 1
            if depth == 0:
                return s[i:j + 1]
        j += 1
    return None


def key(c: str) -> str:
    return re.sub(r"\.cargo$", "", str(c).rsplit("/", 1)[-1]).upper()


def tf3() -> dict:
    import lupa
    lua = lupa.LuaRuntime()
    lua.execute("function _(s) return s end")

    def py(x):
        if lupa.lua_type(x) != "table":
            return x
        ks = list(x.keys())
        return [py(x[k]) for k in ks] if ks == list(range(1, len(ks) + 1)) else {k: py(x[k]) for k in ks}

    d = ROOT / "decompiled/tf3/base/content"
    if not d.is_dir():
        sys.exit("先运行 python tools/extract_scripts.py tf3")
    ind = {}
    for f in sorted((d / "industries").glob("*/*.con.lua")):
        b = block(f.read_text(encoding="utf-8"), "stockListConfig =")
        if not b:
            continue
        try:
            cfg = py(lua.eval(b))
        except lupa.LuaError as e:
            print("skip", f.name, str(e).splitlines()[0])
            continue
        ins = [key((st.get("cargoType") or (st.get("cargoTypes") or ["?"])[0]) if isinstance(st, dict) else st)
               for st in cfg.get("stocks") or [] if not (isinstance(st, dict) and str(st.get("type", "")).upper().startswith(("SEND", "OUT")))]
        rules = cfg.get("rules") or ([cfg["rule"]] if cfg.get("rule") else [])
        e = {"in": {}, "out": {}, "boosters": {}, "rules": []}
        for r in rules:
            out = r.get("output") or {}
            out = {key(k): v for k, v in out.items()} if isinstance(out, dict) else {}
            need = {}
            for alt in r.get("input") or []:
                for c, n in zip(ins, alt if isinstance(alt, list) else []):
                    if n:
                        need[c] = n
            e["rules"].append({"in": need, "out": out, "seconds": r.get("capacity"), "booster": bool(r.get("booster"))})
            (e["in"] if out else e["boosters"]).update(need)
            e["out"].update(out)
        e["stocks"] = cfg.get("stocks")
        ind[f.name[:-8]] = e
    cargo = {}
    for f in sorted((d / "cargos").glob("*/*.cargo.lua")):
        s = f.read_text(encoding="utf-8")
        g = lambda k: (re.search(k + r"\s*=\s*([\d.]+)", s) or [None, None])[1]  # noqa: E731
        ip, fp = g("initialPrice"), g("finalPrice")
        cl = re.search(r"cargoClasses\s*=\s*\{([^}]*)\}", s)
        cargo[f.name[:-10].upper()] = {
            "per_item_meter": round(float(ip) + (float(fp) - float(ip)) * 0.25, 3) if ip and fp else None,
            "classes": re.findall(r'"(\w+)"', cl[1]) if cl else [], "deliver_seconds": float(g("timeToDeliverInSeconds") or 0) or None}
    return {"industries": ind, "cargos": cargo}


def main(game: str) -> None:
    out = ROOT / "client/tfctl/data" / f"{game}.json"
    old = json.loads(out.read_text(encoding="utf-8")) if out.exists() else {}
    d = {"tf2": tf2, "tf3": tf3}[game]()
    d["income"] = old.get("income") or INCOME[game]  # 手动改过的系数在重新生成时保留
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    print(out.name, len(d["industries"]), "industries")
    for k, v in sorted(d["industries"].items()):
        print(" ", k, {x: v[x] for x in ("in", "boosters", "out") if v.get(x)})


if __name__ == "__main__":
    if sys.argv[1:] not in (["tf2"], ["tf3"]):
        sys.exit(__doc__)
    main(sys.argv[1])
