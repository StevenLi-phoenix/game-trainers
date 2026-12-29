"""tfctl 命令行。

  python -m tfctl.cli tf2 start                      启动游戏并等桥上线
  python -m tfctl.cli tf2 stop                       正常退出并还原设置
  python -m tfctl.cli tf2 <命令> [键=值 ...]          执行桥命令，如 industries / build.station near=2774
  python -m tfctl.cli tf2 plan [n=10]                按回本年限给候选线路排序
  python -m tfctl.cli tf2 route from=<id> to=<id>    建一整条公路货运线（车站、车库、线路、车）
  python -m tfctl.cli tf2 route from=<城市> to=<城市> cargo=PASSENGERS   建两城之间的公交线
  python -m tfctl.cli tf2 advance days=30            推进游戏时间，返回期间收支
  python -m tfctl.cli tf2 trace [n=30] [kind=cmd]    最近的 trace
  python -m tfctl.cli tf2 shot                       截游戏窗口
  python -m tfctl.cli admin on|off                   调试开关（lua 命令），打局时应为 off
  python -m tfctl.cli tf2 help                       桥的全部命令

值按 JSON 解析，解析不了就当字符串。第一个参数可以省略，默认取环境变量 TFCTL_GAME 或 tf2。
"""
from __future__ import annotations

import json
import os
import sys

from .client import ADMIN_FLAG, BridgeError, Client, read_trace
from .view import render


def parse(argv: list[str]) -> dict:
    out = {}
    for a in argv:
        k, sep, v = a.partition("=")
        if not sep:
            raise BridgeError(f"参数要写成 键=值：{a}")
        try:
            out[k] = json.loads(v)
        except json.JSONDecodeError:
            out[k] = v
    return out


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    if argv[0] == "admin":
        if argv[1:] == ["on"]:
            ADMIN_FLAG.parent.mkdir(exist_ok=True)
            ADMIN_FLAG.touch()
        elif argv[1:] == ["off"]:
            ADMIN_FLAG.unlink(missing_ok=True)
        print("admin", "on" if ADMIN_FLAG.exists() else "off")
        return 0
    game = argv.pop(0) if argv[0] in ("tf2", "tf3") else os.environ.get("TFCTL_GAME", "tf2")
    if not argv:
        print(__doc__)
        return 2
    cmd, as_json = argv[0], "--json" in argv
    try:
        args = parse([a for a in argv[1:] if a != "--json"])
        if cmd == "start":
            from .launch import start
            r = start(game)
        elif cmd == "stop":
            from .launch import stop
            r = stop(game)
        elif cmd == "trace":
            r = read_trace(game, int(args.get("n", 30)), args.get("kind"))
        elif cmd == "shot":
            from .launch import screenshot
            r = screenshot(game, args.get("out"))
        elif cmd in ("plan", "route", "advance"):
            from . import ops
            r = getattr(ops, cmd)(Client(game), **args)
        else:
            timeout = float(args.pop("timeout", 90))
            r = Client(game).call(cmd, timeout=timeout, **args)
    except BridgeError as e:
        print(f"拒绝：{e}", file=sys.stderr)
        return 1
    print(json.dumps(r, ensure_ascii=False) if as_json else render(cmd, r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
