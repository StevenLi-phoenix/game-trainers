"""游戏目录与 kOS 归档目录。用环境变量 KSP_DIR 指向自己的 KSP 安装目录。"""
import os
from pathlib import Path

KSP_DIR = Path(os.environ.get("KSP_DIR", r"C:\Program Files (x86)\Steam\steamapps\common\Kerbal Space Program"))
SCRIPTS = KSP_DIR / "Ships" / "Script" / "llm"      # kOS 里的 0:/llm/
PARTS_JSON = Path(os.environ.get("KSP_PARTS_JSON", Path(__file__).with_name("parts.json")))
