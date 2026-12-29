"""lcctl —— Lobotomy Corporation 命令行控制器。

用法：
  lcctl help                         列出游戏内插件提供的全部命令
  lcctl <command> [key=value ...]    执行任意命令，值按 JSON 解析（失败则当字符串）
  lcctl <command> --json '{...}'     用 JSON 传参
  lcctl repl                         交互模式
  lcctl auto [--days N] [play 参数]  连续执行 N 次 python -m lobotomy_ctl.play day

示例：
  lcctl state
  lcctl agent.work agent=3 creature=100001 work=R
  lcctl time.speed level=3
  lcctl ui.buttons filter=Start
"""
from __future__ import annotations

import argparse
import json
import shlex
import sys

from .client import Client, GameError


def parse_kv(items: list[str]) -> dict:
    args: dict = {}
    for it in items:
        if "=" not in it:
            raise SystemExit(f"argument must be key=value: {it}")
        k, v = it.split("=", 1)
        try:
            args[k] = json.loads(v)
        except json.JSONDecodeError:
            args[k] = v
    return args


def dump(obj) -> None:
    if isinstance(obj, str):
        print(obj)
    else:
        print(json.dumps(obj, ensure_ascii=False, indent=2))


def run_one(c: Client, cmd: str, rest: list[str], json_args: str | None = None) -> int:
    args = json.loads(json_args) if json_args else parse_kv(rest)
    try:
        res = c.call(cmd, **args)
    except GameError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if cmd == "help" and isinstance(res, list):
        for x in res:
            print(f"{x['name']:<28} {x['help']}")
    else:
        dump(res)
    return 0


def repl(c: Client) -> int:
    print("lcctl repl — 输入 '<command> key=value ...'，'quit' 退出")
    while True:
        try:
            line = input("lc> ").strip()
        except EOFError:
            return 0
        if not line:
            continue
        if line in ("quit", "exit"):
            return 0
        parts = shlex.split(line, posix=True)
        run_one(c, parts[0], parts[1:])


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="lcctl", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--json", dest="json_args", default=None, help="以 JSON 对象传参")
    ap.add_argument("command")
    ap.add_argument("rest", nargs=argparse.REMAINDER)
    ns = ap.parse_args(argv)
    c = Client(port=ns.port)
    if ns.command == "repl":
        return repl(c)
    if ns.command == "wait":
        # lcctl wait [phase=prefix1,prefix2] [not=loading] [timeout=60]
        kv = parse_kv(ns.rest)
        want = [p for p in str(kv.get("phase", "")).split(",") if p]
        avoid = [p for p in str(kv.get("not", "loading")).split(",") if p]
        def ok(cl):
            ph = cl.call("phase")
            if any(ph.startswith(a) for a in avoid):
                return None
            if want and not any(ph.startswith(w) for w in want):
                return None
            return ph
        try:
            print(c.wait_until(ok, timeout=float(kv.get("timeout", 60)), what="phase"))
            return 0
        except GameError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
    if ns.command == "auto":
        from .play.__main__ import main as play_main
        rest, days = list(ns.rest), 1
        if "--days" in rest:
            i = rest.index("--days")
            days = int(rest[i + 1])
            del rest[i:i + 2]
        for _ in range(days):
            rc = play_main(["day"] + rest, c)
            if rc:
                return rc
        return 0
    return run_one(c, ns.command, ns.rest, ns.json_args)


if __name__ == "__main__":
    sys.exit(main())
