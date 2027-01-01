"""把科技树和核心数据库从游戏程序里导成 content.json。游戏更新后重跑一次：python dump.py"""
import json, re
from pathlib import Path

from java import Java, config

HERE = Path(__file__).parent


def clean(s):
    s = re.sub(r"\[(?:\[|/?[a-z]*|#[0-9a-fA-F]*)\]", "", s or "")  # 颜色标记
    s = re.sub(r"[\ue000-\uf8ff]", "", s)  # 图标字
    return re.sub(r"[ \t\r\n]+", " ", s).strip()


def main():
    tmp = config.HOME / "mindustry/dump"
    tmp.mkdir(parents=True, exist_ok=True)
    d = json.loads(Java(tmp).js((HERE / "dump.js").read_text("utf-8")))
    print("\n".join(x for x in d.pop("log") if not x.startswith("ok")) or "没有报错")
    bad = []
    zh = {k: v["zh"] for k, v in d["content"].items()}
    for e in d["content"].values():
        e["desc"], e["details"] = clean(e["desc"]), clean(e["details"])
        rows = []
        for row in e["stats"]:
            if isinstance(row, str):  # 这一项没排出来
                bad.append(f"{e['zh']} {row}")
                continue
            key, name, text = row
            if key == "buildCost" and e.get("cost"):
                text = " ".join(f"{zh[i]}×{n}" for i, n in e["cost"])
            rows.append([name, clean(text)])
        e["stats"] = rows
    for n in d["tree"]:
        n["need"] = [[a, clean(b), c] for a, b, c in n["need"]]
    (HERE / "content.json").write_text(json.dumps(d, ensure_ascii=False, separators=(",", ":")), "utf-8")
    print(f"{len(bad)} 项没排出来", *bad[:12], sep="\n")
    print(len(d["content"]), "条，科技树", len(d["tree"]), "个节点，", d["version"])


if __name__ == "__main__":
    main()
