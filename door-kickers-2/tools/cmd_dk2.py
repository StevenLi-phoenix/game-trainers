"""llm-desk 的入口：破门而入 2 给模型的命令。实现在 dk2desk.py。"""
import importlib
import sys
from pathlib import Path

HERE = str(Path(__file__).resolve().parent)
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import dk2desk  # noqa: E402

importlib.reload(dk2desk)
COMMANDS, run = dk2desk.COMMANDS, dk2desk.run
