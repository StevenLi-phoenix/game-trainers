"""从游戏的 resources.assets 里抽出设施地图 XML（MapGraph.LoadMap 读的那份），生成 docs/wiki/mapgraph.json。

用途：realtime.travel_s 按真实路程估计员工走到收容室要多久（第 6 周目第 37/38 天：耶索德的人去提法列特 2 左侧的阴，
旧的"跨几个部门"模型算 1 跳 32 秒，实际要绕提法列特 1 主房间 -> 提法列特 1 部门 -> 提法列特 2 主房间 -> 提法列特 2 部门四段横穿，
约 160 格，60 秒走不到）。

输出：
  passages: {"group@N": {"sefira": ..., "type": ..., "nodes": [node id, ...]}}   N = XML 里 <passage> 的顺序（从 1 起），
            与插件 map.passages 的 group@N 一致（MapGraph 按 XML 顺序编号；类型逐个对得上）。
  nodes:    {id: [x, y]}         x 与插件 manage.state 的 agent.x（GetCurrentViewPosition().x）同一坐标
  elevators: [node id]           电梯节点：MovableObjectNode 到电梯前停 0.5 秒直接跳到电梯另一头
  edges:    [[a, b], ...]

用法：python tools/build_mapgraph.py [GameDir]
"""
import json
import os
import re
import sys

GAME = sys.argv[1] if len(sys.argv) > 1 else r"C:\Program Files (x86)\Steam\steamapps\common\LobotomyCorp"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "wiki", "mapgraph.json")


def extract(path: str) -> str:
    data = open(path, "rb").read()
    i = data.find(b"sefira-tiphereth2-1")
    if i < 0:
        raise SystemExit("map XML not found in " + path)
    st = data.rfind(b"<?xml", 0, i)
    end = data.find(b"\x00", st)
    return data[st:end].decode("utf8", "replace")


def build(txt: str) -> dict:
    nodes, passages, elevators = {}, {}, []
    sef = None
    for n, m in enumerate(re.finditer(r"<passage ([^>]*)>(.*?)</passage>", txt, re.S), 1):
        attrs, body = m.groups()
        ptype = (re.search(r'passageType="(\w+)"', attrs) or [None, None])[1]
        ids = []
        for nm in re.finditer(r'<node id="([^"]+)" x="([-\d.]+)" y="([-\d.]+)"([^>]*)>', body):
            nid, x, y, rest = nm.groups()
            nodes[nid] = [float(x), float(y)]
            ids.append(nid)
            if "elevator=" in rest:
                elevators.append(nid)
        passages[f"group@{n}"] = {"type": ptype, "nodes": ids}
    edges = [[a, b] for a, b in re.findall(r'<edge node1="([^"]+)" node2="([^"]+)"', txt) if a in nodes and b in nodes]
    return {"passages": passages, "nodes": nodes, "elevators": elevators, "edges": edges}


if __name__ == "__main__":
    g = build(extract(os.path.join(GAME, "LobotomyCorp_Data", "resources.assets")))
    with open(OUT, "w", encoding="utf8") as f:
        json.dump(g, f, ensure_ascii=False, separators=(",", ":"))
    print(f"{len(g['passages'])} passages, {len(g['nodes'])} nodes, {len(g['edges'])} edges -> {os.path.normpath(OUT)}")
