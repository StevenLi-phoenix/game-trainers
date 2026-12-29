# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp>=1.9,<2"]
# ///
"""遥控 KSP 镜头：命令行和 MCP 二合一，配合 mods/CameraRemote 使用。

  python tools/ksp_camera.py state
  python tools/ksp_camera.py set --side hatch --fit
  python tools/ksp_camera.py shot view.jpg
  uv run tools/ksp_camera.py mcp        # 作为 MCP 服务，由支持 MCP 的客户端启动

命令行只用标准库；只有 mcp 子命令需要 mcp 包，uv 会自动装。
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Literal

BASE = f"http://127.0.0.1:{os.environ.get('KSP_CAMERA_PORT', '5420')}/"
SIDES = ["hatch", "front", "back", "left", "right", "nose", "tail", "sun", "prograde", "retrograde",
         "above", "north", "south", "east", "west"]
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 本机地址不走系统代理


class CameraError(RuntimeError):
    """游戏没开、场景不对或参数不对。"""


def call(path: str, args: dict[str, Any] | None = None, post: bool = False, base: str = BASE, mod: str = "CameraRemote") -> bytes:
    """发一条命令。ksp_game.py 也用这个函数，只是地址不同。"""
    query = {k: ("true" if v else "false") if isinstance(v, bool) else v for k, v in (args or {}).items() if v is not None}
    url = base + path + ("?" + urllib.parse.urlencode(query) if query else "")
    try:
        with _OPENER.open(urllib.request.Request(url, data=b"" if post else None), timeout=20) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        try:
            body = json.loads(body)["error"]
        except (ValueError, KeyError):
            pass
        raise CameraError(body) from None
    except OSError as e:
        raise CameraError(f"连不上 {base}：{e}。游戏没开，或 {mod} 还没装上（装好后要重启一次游戏）") from None


def state() -> dict[str, Any]:
    return json.loads(call("state"))


def set_camera(wait: bool = True, **args: Any) -> dict[str, Any]:
    result = json.loads(call("set", args, post=True))
    note = result.get("note")
    end = time.monotonic() + float(args.get("duration") or 1.5) + 10
    while wait and result.get("moving") and time.monotonic() < end:
        time.sleep(0.1)
        result = state()
    if note:
        result["note"] = note
    if wait:
        time.sleep(0.4)  # 原版镜头自己还会平滑一小段
    return result


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="遥控 KSP 镜头（飞行外景、地图、VAB）。角度单位是度，距离是米。")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("state", help="当前镜头，以及每个舱门朝哪边")
    sub.add_parser("targets", help="可以对准的飞船、乘员、零件和天体")
    sub.add_parser("stop", help="停下正在进行的移动、跟随或环绕")
    sub.add_parser("mcp", help="作为 MCP 服务运行（用 uv run 启动）")
    s = sub.add_parser("shot", help="截当前游戏画面，带界面，不抢焦点")
    s.add_argument("file", type=Path)
    s.add_argument("--width", type=int, default=1280)
    s = sub.add_parser("set", help="移动镜头，只改给出的项")
    s.add_argument("--view", choices=["flight", "map", "iva"], help="外景 / 地图 / 舱内")
    s.add_argument("--target", help="active、飞船或乘员名、part:零件名或编号；地图里是天体或飞船名")
    s.add_argument("--mode", choices=["auto", "free", "orbital", "chase", "locked"], help="原版镜头模式")
    s.add_argument("--side", choices=SIDES, help="镜头站在目标的哪一侧往回看")
    s.add_argument("--pitch", type=float, help="俯仰，90 为从正上方往下看")
    s.add_argument("--heading", type=float, help="镜头看向的方位，free 模式下 0 北 90 东")
    s.add_argument("--dpitch", type=float, help="在当前值或 --side 的基础上加")
    s.add_argument("--dheading", type=float, help="同上；可以超过 360，转多圈")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--distance", type=float, help="离目标多远")
    g.add_argument("--zoom", type=float, help="放大倍数，2 是拉近一半，0.5 是拉远一倍")
    g.add_argument("--fit", action="store_true", default=None, help="自动调距离，让整个目标入画")
    s.add_argument("--fov", type=float, help="视场角，默认 60")
    s.add_argument("--height", type=float, help="只用于 VAB：镜头中心的高度")
    s.add_argument("--duration", type=float, help="移动用几秒，默认 1.5，0 为立即")
    s.add_argument("--follow", action="store_true", default=None, help="持续保持在 --side 那一侧，直到 stop")
    s.add_argument("--spin", type=float, help="到位后持续环绕，度每秒，直到 stop")
    s.add_argument("--shot", type=Path, help="到位后截一张图存到这里")
    s.add_argument("--no-wait", action="store_true", help="不等移动结束")
    return p


def save_shot(path: Path, width: int = 1280) -> str:
    data = call("shot", {"width": width})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return str(path.resolve())


def serve_mcp() -> None:
    from mcp.server.fastmcp import FastMCP, Image

    server = FastMCP("ksp-camera", instructions=(
        "控制正在运行的 KSP 的镜头，不碰飞船，不需要鼠标。角度是度，距离是米。先用 camera_state 看现状和舱门朝向，"
        "用 camera_set 移动，它会等移动结束并可直接返回画面。玩家自己动鼠标镜头时会让出控制。"))

    @server.tool()
    def camera_state() -> dict[str, Any]:
        """当前视角、目标、角度、距离、是否在移动，以及每个舱门朝哪个方位。"""
        return state()

    @server.tool()
    def camera_targets() -> dict[str, Any]:
        """列出能对准的飞船、舱外乘员、零件、天体，每项的 target 可直接传给 camera_set。"""
        return json.loads(call("targets"))

    @server.tool(structured_output=False)
    def camera_set(
        view: Literal["flight", "map", "iva"] | None = None,
        target: str | None = None,
        mode: Literal["auto", "free", "orbital", "chase", "locked"] | None = None,
        side: Literal["hatch", "front", "back", "left", "right", "nose", "tail", "sun", "prograde", "retrograde",
                      "above", "north", "south", "east", "west"] | None = None,
        pitch: float | None = None, heading: float | None = None,
        dpitch: float | None = None, dheading: float | None = None,
        distance: float | None = None, zoom: float | None = None, fit: bool | None = None,
        fov: float | None = None, height: float | None = None, duration: float | None = None,
        follow: bool | None = None, spin: float | None = None, screenshot: bool = True,
    ) -> list[Any]:
        """移动镜头，只改给出的项，等移动结束后返回状态和画面。

        view：flight 外景、map 地图、iva 舱内。target：active、名字、id:编号或 part:编号。
        side：镜头站在目标的哪一侧，hatch 是正对舱门，sun 是向阳面，prograde 是在前方回看。
        pitch：90 为从正上方往下看。heading：镜头看向的方位，0 北 90 东。dpitch/dheading 是增量，可叠加在 side 上。
        distance、zoom（2 为拉近一半）、fit（整个目标入画）三选一。duration：秒，默认 1.5。
        follow：一直保持在 side 那一侧。spin：到位后持续环绕，度每秒。height：只用于 VAB。
        """
        args = {k: v for k, v in locals().items() if k in SET_ARGS and v is not None}
        result: list[Any] = [json.dumps(set_camera(**args), ensure_ascii=False)]
        if screenshot:
            result.append(Image(data=call("shot"), format="jpeg"))
        return result

    @server.tool()
    def camera_stop() -> dict[str, Any]:
        """停下正在进行的移动、跟随或环绕。"""
        return json.loads(call("stop", post=True))

    @server.tool(structured_output=False)
    def camera_screenshot(width: int = 1280) -> Image:
        """截当前游戏画面，带界面，不抢焦点。"""
        return Image(data=call("shot", {"width": width}), format="jpeg")

    server.run()


SET_ARGS = {"view", "target", "mode", "side", "pitch", "heading", "dpitch", "dheading", "distance", "zoom", "fit",
            "fov", "height", "duration", "follow", "spin"}


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    a = parser().parse_args(argv)
    if a.cmd == "mcp":
        serve_mcp()
        return 0
    try:
        if a.cmd == "shot":
            result: dict[str, Any] = {"ok": True, "file": save_shot(a.file, a.width)}
        elif a.cmd == "set":
            args = {k: v for k, v in vars(a).items() if k in SET_ARGS and v is not None}
            if not args:
                raise CameraError("set 至少要给一项，见 set --help")
            result = set_camera(wait=not a.no_wait, **args)
            if a.shot:
                result["file"] = save_shot(a.shot)
        else:
            result = json.loads(call(a.cmd, post=a.cmd == "stop"))
    except CameraError as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
