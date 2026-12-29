"""Parse GameData/ModuleManager.ConfigCache into part records for design/craftgen.py.

Usage: python cfgparse.py [out.json]   (KSP_DIR = game folder; default output design/parts.json)
The output is game data: generate it from your own install, do not redistribute it.
"""
import json
import os
import sys
from pathlib import Path

KSP_DIR = Path(os.environ.get("KSP_DIR", r"C:\Program Files (x86)\Steam\steamapps\common\Kerbal Space Program"))
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parents[1] / "design" / "parts.json"


def parse(text):
    """Return a nested node: {'_name':..., 'values': [(k,v)], 'nodes': [...]}."""
    root = {"_name": "root", "values": [], "nodes": []}
    stack = [root]
    pending = None
    for raw in text.splitlines():
        line = raw.split("//")[0].strip()
        if not line:
            continue
        if line == "{":
            n = {"_name": pending, "values": [], "nodes": []}
            stack[-1]["nodes"].append(n)
            stack.append(n)
            pending = None
        elif line == "}":
            stack.pop()
        elif "=" in line:
            k, v = line.split("=", 1)
            stack[-1]["values"].append((k.strip(), v.strip()))
        elif line.endswith("{"):
            n = {"_name": line[:-1].strip(), "values": [], "nodes": []}
            stack[-1]["nodes"].append(n)
            stack.append(n)
        else:
            pending = line
    return root


def val(n, k, d=None):
    for kk, v in n["values"]:
        if kk == k:
            return v
    return d


def vals(n, k):
    return [v for kk, v in n["values"] if kk == k]


def kids(n, name):
    return [c for c in n["nodes"] if c["_name"] == name]


def main():
    text = (KSP_DIR / "GameData" / "ModuleManager.ConfigCache").read_text(encoding="utf-8", errors="replace")
    root = parse(text)
    parts = {}
    for u in kids(root, "UrlConfig"):
        url = val(u, "parentUrl", "")
        for p in kids(u, "PART"):
            name = val(p, "name").replace("_", ".")
            rec = {"url": url, "title": val(p, "title"), "mass": float(val(p, "mass", 0)),
                   "cost": float(val(p, "cost", 0)), "tech": val(p, "TechRequired"),
                   "maxTemp": val(p, "maxTemp"), "skinMaxTemp": val(p, "skinMaxTemp"),
                   "crash": val(p, "crashTolerance"), "attachRules": val(p, "attachRules"),
                   "profile": val(p, "bulkheadProfiles"), "CoMOffset": val(p, "CoMOffset"),
                   "rescaleFactor": val(p, "rescaleFactor"), "scale": val(p, "scale"),
                   "crew": val(p, "CrewCapacity"),
                   "nodes": {k: v for k, v in p["values"] if k.startswith("node_")},
                   "res": {}, "engines": [], "modules": []}
            for r in kids(p, "RESOURCE"):
                rec["res"][val(r, "name")] = [float(val(r, "amount", 0)), float(val(r, "maxAmount", 0))]
            for m in kids(p, "MODULE"):
                mn = val(m, "name")
                rec["modules"].append(mn)
                if mn in ("ModuleEngines", "ModuleEnginesFX"):
                    curve = [v for v in vals(kids(m, "atmosphereCurve")[0], "key")] if kids(m, "atmosphereCurve") else []
                    rec["engines"].append({"id": val(m, "engineID"), "thrust": float(val(m, "maxThrust", 0)),
                                           "minThrust": float(val(m, "minThrust", 0)),
                                           "isp": curve, "props": [val(pp, "name") + ":" + val(pp, "ratio", "") for pp in kids(m, "PROPELLANT")],
                                           "gimbal": None})
                if mn == "ModuleGimbal":
                    rec["gimbal"] = val(m, "gimbalRange")
                if mn == "ModuleParachute":
                    rec["chute"] = {k: val(m, k) for k in ("fullyDeployedDrag", "semiDeployedDrag", "deployAltitude", "minAirPressureToOpen", "maxTemp")}
                if mn == "ModuleAblator":
                    rec["ablator"] = True
            parts[name] = rec
    OUT.write_text(json.dumps(parts, indent=1), encoding="utf-8")
    print(len(parts), "parts ->", OUT)


if __name__ == "__main__":
    main()
