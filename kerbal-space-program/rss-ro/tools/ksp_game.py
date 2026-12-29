# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp>=1.9,<2"]
# ///
"""用命令行操作 KSP 自己的按钮和选项，不用鼠标。命令行和 MCP 二合一，配合 mods/GameRemote 使用。

常用流程：
  python tools/ksp_game.py saves                          # 主菜单里列出存档
  python tools/ksp_game.py load my-save                    # 读档，进航天中心
  python tools/ksp_game.py crafts falcon                  # 找船档
  python tools/ksp_game.py craft "Falcon 9 Apex"          # 进车间打开
  python tools/ksp_game.py launch                         # 上发射台；有警告弹窗会随结果返回
  python tools/ksp_game.py control --sas on --throttle 1
  python tools/ksp_game.py stage
  python tools/ksp_game.py quicksave before-burn
  python tools/ksp_game.py quickload before-burn --confirm
  python tools/ksp_game.py recover --confirm
  python tools/ksp_game.py scene spacecenter

先看状态用 game；每条命令的参数看 <命令> --help。
弹窗会随结果返回，按弹窗里的按钮用 click；其他屏上按钮用 ui 列出、click 按下。
会丢进度、覆盖或删除东西的命令要加 --confirm，不加时只说明影响，不执行。
镜头和截图在 tools/ksp_camera.py。命令行只用标准库；只有 mcp 子命令需要 mcp 包，uv run 会自动装。
"""
import argparse
import json
import os
import sys
import time
from typing import Any

from ksp_camera import CameraError as RemoteError, call as http_call

BASE = f"http://127.0.0.1:{os.environ.get('KSP_GAME_PORT', '5421')}/"
FLY, EDIT, SHIPS = "FLIGHT", "EDITOR", "FLIGHT TRACKSTATION SPACECENTER"
IN_GAME = "SPACECENTER EDITOR FLIGHT TRACKSTATION"
SCENES = {"MAINMENU": "主菜单", "SPACECENTER": "航天中心", "EDITOR": "车间", "FLIGHT": "飞行", "TRACKSTATION": "追踪站"}


def arg(name: str, help: str, **kw: Any) -> tuple[str, dict[str, Any]]:
    return name, {"help": help, **kw}


def flag(name: str, help: str) -> tuple[str, dict[str, Any]]:
    return arg("--" + name, help, action="store_const", const=True)


FIND = arg("find", "关键字，空格隔开的词都要匹配；不给就全列", nargs="*")
LIMIT = arg("--limit", "最多列几个", type=int)
CONFIRM = flag("confirm", "确认执行。不加时只返回会造成的影响")
ON = {"choices": ["on", "off"]}

# (分组, 命令, 只读, 可用场景, 说明, 参数)。和 mods/GameRemote/src/Commands.cs 一致，离线测试会核对
COMMANDS: list[tuple[str, str, bool, str, str, list[tuple[str, dict[str, Any]]]]] = [
    ("通用", "game", True, "", "现在的场景、存档、飞船、能否保存、时间加速、弹窗和按钮", []),
    ("通用", "ui", True, "", "列出屏幕上的按钮、开关、滑块、输入框，弹窗里的排最前", [FIND, LIMIT]),
    ("通用", "click", False, "", "按屏幕上的按钮，或设置开关、滑块、输入框、下拉框的值", [
        arg("target", "ui 或弹窗里的 id，或按钮文字；重名时会列出候选"), arg("--value", "开关给 on/off，滑块给数字，输入框给文字，下拉框给选项"), CONFIRM]),
    ("通用", "apps", True, IN_GAME, "列出右侧工具栏按钮", [FIND]),
    ("通用", "app", False, IN_GAME, "按右侧工具栏按钮", [arg("name", "apps 里的 name、icon 或 id"), arg("on", "打开或关闭；不给就切换", nargs="?", **ON)]),
    ("通用", "saves", True, "", "列出存档。主菜单里列存档文件夹，进游戏后列当前存档里的快存", [
        FIND, arg("--save", "看这个存档文件夹里的快存"), LIMIT]),
    ("通用", "load", False, "MAINMENU SPACECENTER", "读存档，进航天中心", [
        arg("save", "saves 下的文件夹名"), arg("file", "不带 .sfs，默认 persistent", nargs="?"), CONFIRM]),
    ("通用", "scene", False, IN_GAME, "换地方，离开时按游戏规则保存。飞行、车间、追踪站先回航天中心，再去别处", [
        arg("name", "目的地", choices=["spacecenter", "menu", "tracking", "vab", "sph", "rnd", "mission-control", "admin", "astronaut"]), CONFIRM]),
    ("通用", "warp", False, SHIPS, "时间加速：调倍率、加速到某时刻、停止。命令发完就返回，进度看 game", [
        arg("--rate", "倍率，必须是 game 里 warp.rates 有的", type=float), arg("--mode", "rails 轨道加速，physics 物理加速；默认按场合", choices=["rails", "physics"]),
        arg("--for", "自动加速，过这么多游戏秒后停下", type=float), arg("--until", "自动加速到这个游戏时刻（UT 秒）", type=float), flag("stop", "停止加速")]),
    ("通用", "platform", False, IN_GAME, "列出或挪动 Kerbal Konstructs 的地面设施，如海上回收船；飞行途中不能挪，重启后回到配置里的位置", [
        arg("name", "设施组名，如 DroneShip；不给就列出", nargs="?"), arg("--lat", "纬度", type=float), arg("--lon", "经度", type=float), arg("--heading", "朝向", type=float)]),
    ("通用", "site", False, "SPACECENTER TRACKSTATION", "列出或切换发射场（KSCSwitcher），结果写进存档；换完整个航天中心都搬过去", [
        arg("name", "场地名，如 us_brownsville（星舰基地）、us_cape_canaveral；不给就列出", nargs="?")]),
    ("飞船", "vessels", True, SHIPS, "列出飞船，默认不含残骸、小行星和旗子", [FIND, flag("all", "也列残骸、小行星和旗子"), LIMIT]),
    ("飞船", "switch", False, SHIPS, "切换去控制一艘飞船，远近都行", [arg("vessel", "名字或 id")]),
    ("飞船", "track", False, "TRACKSTATION", "在追踪站选中并对准飞船；小行星会开始跟踪", [arg("vessel", "名字或 id")]),
    ("飞船", "recover", False, "FLIGHT TRACKSTATION", "回收落在地球上的飞船", [arg("vessel", "追踪站里必填；飞行中就是当前飞船", nargs="?"), CONFIRM]),
    ("飞船", "terminate", False, "TRACKSTATION", "永久删除飞船或残骸，或停止跟踪小行星", [arg("vessel", "名字或 id"), CONFIRM]),
    ("飞行", "flight", True, FLY, "高度、速度、轨道、油门、SAS、动作组、资源、下一个机动节点", []),
    ("飞行", "stage", False, FLY, "分级，同按空格", []),
    ("飞行", "control", False, FLY, "油门、SAS、RCS、起落架、灯、刹车、中止、动作组，可一次给几项", [
        arg("--throttle", "0 到 1", type=float), arg("--sas", "", **ON),
        arg("--sasmode", "StabilityAssist Prograde Retrograde Normal Antinormal RadialIn RadialOut Target AntiTarget Maneuver"),
        arg("--rcs", "", **ON), arg("--gear", "on 是放下", **ON), arg("--lights", "", **ON), arg("--brakes", "", **ON), arg("--abort", "中止动作组", **ON),
        arg("--ag", "动作组编号 1 到 10，不给 --on 就切换", type=int), arg("--on", "把 --ag 设成开或关", **ON)]),
    ("飞行", "map", False, FLY, "打开或关闭地图视图", [arg("on", "不给就切换", nargs="?", **ON)]),
    ("飞行", "pause", False, FLY, "打开或关闭暂停菜单", [arg("on", "默认 on", nargs="?", **ON)]),
    ("飞行", "quicksave", False, FLY, "快存。覆盖已有的要 --confirm，换个名字就不用", [arg("name", "默认 quicksave", nargs="?"), CONFIRM]),
    ("飞行", "quickload", False, FLY, "快读，丢掉之后的进度", [arg("name", "默认 quicksave，用 saves 列出", nargs="?"), CONFIRM]),
    ("飞行", "revert", False, FLY, "退回发射前，丢掉这次飞行", [arg("to", "launch 退回刚上台，editor 退回车间", choices=["launch", "editor"]), CONFIRM]),
    ("零件", "stages", True, f"{FLY} {EDIT}", "分级列表：每级的零件、Δv、推重比", []),
    ("零件", "parts", True, f"{FLY} {EDIT}", "列出零件和 id；关键字可以是零件名或模块名，如 ModuleEngines", [FIND, LIMIT]),
    ("零件", "part", True, f"{FLY} {EDIT}", "一个零件右键菜单里的按钮、可调项、读数，和动作组动作", [arg("part", "parts 里的 id，或唯一的零件名"), arg("find", "按关键字筛选条目", nargs="*")]),
    ("零件", "press", False, f"{FLY} {EDIT}", "按零件右键菜单里的按钮，或触发动作（开伞、分离、从此处控制等）", [
        arg("part", "零件 id 或名字"), arg("key", "part 里的 key 或 label"), flag("off", "只用于 actions：触发关闭而不是打开")]),
    ("零件", "tweak", False, f"{FLY} {EDIT}", "改零件可调项，对称的零件按游戏规则一起改", [
        arg("part", "零件 id 或名字"), arg("key", "part 里 tweaks 的 key 或 label"), arg("value", "数字、on/off、选项名或序号")]),
    ("零件", "window", False, f"{FLY} {EDIT}", "打开零件的右键菜单，用来操作 mod 自带的特殊控件（之后用 ui、click）", [arg("part", "零件 id 或名字")]),
    ("车间", "crafts", True, IN_GAME, "列出船档，最近改的在前", [FIND, LIMIT]),
    ("车间", "craft", False, f"SPACECENTER {EDIT}", "打开船档；在航天中心会先进车间", [
        arg("name", "crafts 里的名字"), arg("--facility", "默认先找 vab 再找 sph", choices=["vab", "sph"]), CONFIRM]),
    ("车间", "new", False, EDIT, "新建，清空车间", [CONFIRM]),
    ("车间", "rename", False, EDIT, "改船名", [arg("name", "新名字")]),
    ("车间", "save", False, EDIT, "保存船档，文件名就是船名", [CONFIRM]),
    ("车间", "launch", False, EDIT, "上发射台，发射前检查照常", [arg("--site", "发射场，默认用界面上选中的；可选的见 game 的 launch_sites")]),
    ("车间", "undo", False, EDIT, "撤销", []),
    ("车间", "redo", False, EDIT, "重做", []),
    ("选项", "settings", True, "", "列出游戏设置：音量、画质、界面缩放、地形等", [FIND, LIMIT]),
    ("选项", "set-setting", False, "", "改游戏设置，所有存档共用，马上存盘", [arg("name", "settings 里的 name"), arg("value", "新值")]),
    ("选项", "difficulty", True, IN_GAME, "列出这个存档的难度选项，含各 mod 的", [FIND, LIMIT]),
    ("选项", "set-difficulty", False, IN_GAME, "改这个存档的难度选项", [arg("name", "difficulty 里的 name"), arg("value", "新值"), CONFIRM]),
]
READ_ONLY = {c[1]: c[2] for c in COMMANDS}


def call(command: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    return json.loads(http_call(command, args, post=not READ_ONLY[command], base=BASE, mod="GameRemote"))


def wait_ready(seconds: float) -> dict[str, Any]:
    """换场景时游戏会卡住几秒到几十秒，一直问到新场景就绪。"""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        time.sleep(1)
        try:
            state = call("game")
        except RemoteError:
            continue  # 正在加载，没空回答
        if state.get("ready"):
            return state
    raise RemoteError(f"等了 {seconds:.0f} 秒场景还没就绪，稍后用 game 再看")


def run(command: str, args: dict[str, Any], wait: float = 180) -> dict[str, Any]:
    result = call(command, args)
    if result.get("loading") and wait > 0:
        result = wait_ready(wait)
    return result


def scenes_text(scenes: str) -> str:
    return "、".join(SCENES[s] for s in scenes.split()) or "哪里都能用"


def usage(spec: tuple[str, dict[str, Any]]) -> str:
    name, kw = spec
    choice = "|".join(kw["choices"]) if "choices" in kw else ""
    if not name.startswith("--"):
        return f"[{choice or name}]" if kw.get("nargs") else f"<{choice or name}>"
    return f"[{name}]" if "const" in kw else f"[{name} {choice or '值'}]"


def overview() -> str:
    """总帮助里的命令清单，按分组排，带参数和可用场景。"""
    lines: list[str] = []
    group = ""
    for g, name, _, scenes, text, specs in COMMANDS:
        if g != group:
            lines.append(f"\n{g}：")
            group = g
        lines.append("  " + " ".join([name, *map(usage, specs)]))
        lines.append(f"      {text}（{scenes_text(scenes)}）")
    return "\n".join(lines)


def parser() -> argparse.ArgumentParser:
    raw = argparse.RawDescriptionHelpFormatter
    p = argparse.ArgumentParser(description=__doc__, epilog="命令：" + overview(), formatter_class=raw)
    sub = p.add_subparsers(dest="cmd", required=True, metavar="<命令>")
    for _, name, _, scenes, text, specs in COMMANDS:
        s = sub.add_parser(name, description=f"{text}。\n可用场景：{scenes_text(scenes)}", formatter_class=raw)
        for a, kw in specs:
            s.add_argument(a, **kw)
        if not READ_ONLY[name]:
            s.add_argument("--no-wait", action="store_true", help="换场景时不等加载完")
    sub.add_parser("mcp", description="作为 MCP 服务运行（用 uv run 启动）")
    return p


def http_args(ns: argparse.Namespace) -> dict[str, Any]:
    args = {k: " ".join(v) if isinstance(v, list) else v for k, v in vars(ns).items() if k not in ("cmd", "no_wait")}
    return {k: v for k, v in args.items() if v is not None and not (k == "find" and v == "")}


def serve_mcp() -> None:
    from mcp.server.fastmcp import FastMCP
    from mcp.types import ToolAnnotations

    def table(read_only: bool) -> str:
        return "\n".join(f"- {name}（{scenes_text(scenes)}）：{text}。"
                         + ("参数 " + "，".join(a.lstrip("-") + (f"（{kw['help']}）" if kw["help"] else "") + (f"：{'/'.join(kw['choices'])}" if "choices" in kw else "") for a, kw in specs) if specs else "没有参数")
                         for _, name, ro, scenes, text, specs in COMMANDS if ro == read_only)

    server = FastMCP("ksp-game", instructions=(
        "操作正在运行的 KSP 自己的按钮和选项，不需要鼠标和截屏。先用 game_query 的 game 看场景和弹窗。"
        "典型流程：saves、load、crafts、craft、launch、control、stage、quicksave、recover、scene。"
        "屏上其他按钮用 ui 列出，用 click 按。会丢进度、覆盖或删除的命令要 confirm=true，不给时只返回影响，先读一遍再决定。镜头和截图在 ksp-camera。"))

    def check(command: str, read_only: bool) -> None:
        if READ_ONLY.get(command) is not read_only:
            raise RemoteError(f"{'game_query' if read_only else 'game_action'} 没有命令 {command}，可用：{'、'.join(c for c, ro in READ_ONLY.items() if ro == read_only)}")

    def game_query(command: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        check(command, True)
        return call(command, args)

    def game_action(command: str, args: dict[str, Any] | None = None, wait: bool = True) -> dict[str, Any]:
        check(command, False)
        return run(command, args or {}, 120 if wait else 0)

    server.add_tool(game_query, annotations=ToolAnnotations(readOnlyHint=True),
                    description="查看游戏状态，不改变任何东西。command 可用：\n" + table(True))
    server.add_tool(game_action, annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True),
                    description="按游戏里的按钮、改选项。开关类参数用 true/false。换场景会等到新场景就绪再返回。command 可用：\n" + table(False))
    server.run()


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    ns = parser().parse_args(argv)
    if ns.cmd == "mcp":
        serve_mcp()
        return 0
    try:
        result = run(ns.cmd, http_args(ns), 0 if getattr(ns, "no_wait", False) else 180)
    except RemoteError as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
