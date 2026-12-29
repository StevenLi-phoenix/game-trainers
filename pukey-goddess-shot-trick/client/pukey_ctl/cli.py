"""pukey —— 酒鬼女神的酒诡 命令行操控器。

  pukey help                       列出游戏内桥的全部命令
  pukey boot                       从启动提示页推进到标题
  pukey state [full=true]          当前局面与正在等待的决策
  pukey advance [timeout=180]      自动过掉动画/台词/提示，停在下一个决策点
  pukey do <命令> [key=value ...]  执行动作并推进到下一个决策点（打局用这个）
  pukey <命令> [key=value ...]     只执行一条桥命令，值按 JSON 解析
  pukey trace [n=40] [kind=change] 查看最近的结构化 trace
  pukey shot [out=路径]            截游戏窗口

加 --json 输出完整 JSON（默认是紧凑文本）。
例：pukey do glass.pick index=2     pukey do search.interact spot=PaintingLeft
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

if __package__ in (None, ""):                   # 允许直接 python cli.py 运行
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pukey_ctl.client import Client, GameError, read_trace, screenshot  # noqa: E402
from pukey_ctl.view import render  # noqa: E402


def parse_kv(items: list[str]) -> dict:
    out: dict = {}
    for it in items:
        if "=" not in it:
            raise SystemExit(f"argument must be key=value: {it}")
        k, v = it.split("=", 1)
        try:
            out[k] = json.loads(v)
        except json.JSONDecodeError:
            out[k] = v
    return out


def dump(o) -> None:
    print(o if isinstance(o, str) else json.dumps(o, ensure_ascii=False, indent=1))


def show(r: dict, as_json: bool) -> None:
    dump(r) if as_json or "state" not in r else print(render(r["state"], r.get("transcript"), r.get("result")))


def main(argv: list[str] | None = None) -> int:
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8")
    a = list(sys.argv[1:] if argv is None else argv)
    timeout = 20.0
    if a[:1] == ["--timeout"]:
        timeout, a = float(a[1]), a[2:]
    js = "--json" in a
    a = [x for x in a if x != "--json"]
    if not a or a[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    c, cmd, rest = Client(timeout=timeout), a[0], a[1:]
    try:
        if cmd == "help":
            for h in c.call("help"):
                print(f"{h['name']:<18} {h['help']}")
        elif cmd == "boot":
            show(c.advance(timeout=90), js)
        elif cmd == "advance":
            show(c.advance(**parse_kv(rest)), js)
        elif cmd == "do":
            show(c.act(rest[0], **parse_kv(rest[1:])), js)
        elif cmd == "state" and not js:
            print(render(c.call("state", **parse_kv(rest))))
        elif cmd == "shot":
            print(screenshot(**parse_kv(rest)))
        elif cmd == "trace":
            kv = parse_kv(rest)
            ev = [e for e in read_trace(kv.get("file")) if not kv.get("kind") or e.get("kind") == kv["kind"]]
            for e in ev[-int(kv.get("n", 40)):]:
                print(json.dumps(e, ensure_ascii=False))
        else:
            args = parse_kv(rest)
            if cmd == "lua" and args.get("code") == "-":
                args["code"] = sys.stdin.read()
            dump(c.call(cmd, **args))
        return 0
    except GameError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
