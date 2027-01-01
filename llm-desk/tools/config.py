"""本机设置。全部可以用环境变量改，不设就用默认值，见 llm-desk/README.md。"""
import os, re, sys, winreg
from pathlib import Path

DESK = Path(__file__).resolve().parents[1]
ROOT = DESK.parent
AGENT = DESK / "agent" / "agent.py"
HOME = Path(os.environ.get("LLM_DESK_HOME") or DESK / "run")  # 对话记录、笔记、日志、存档备份
REC = HOME / "rec"
VIDEOS = Path(os.environ.get("LLM_DESK_VIDEOS") or HOME / "videos")
AUDIO = os.environ.get("LLM_DESK_AUDIO_DEVICE", "")  # 录像时游戏声音送去哪个设备（GUID）
PLACE = tuple(int(v) for v in os.environ.get("LLM_DESK_PLACE", "0,0,1174,688").split(","))  # 游戏窗口默认位置：x,y,宽,高


def steam():
    """Steam 的安装目录。"""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
            return Path(winreg.QueryValueEx(k, "SteamPath")[0])
    except OSError:
        return Path(r"C:\Program Files (x86)\Steam")


def game_dir(name):
    """在所有 Steam 库里找游戏目录；name 是 steamapps/common 下的文件夹名。"""
    libraries = [steam()]
    f = steam() / "steamapps/libraryfolders.vdf"
    if f.exists():
        libraries += [Path(p.replace("\\\\", "\\")) for p in re.findall(r'"path"\s+"([^"]+)"', f.read_text("utf-8", "replace"))]
    found = [p / "steamapps/common" / name for p in libraries]
    return next((p for p in found if p.is_dir()), found[0])
