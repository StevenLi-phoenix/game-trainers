"""把游戏自带的中文手册转成文字和每页一张图，放进模型的工作目录：python tools/manual.py。要 poppler 的 pdftotext、pdftoppm 在 PATH 里。"""
import subprocess, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "llm-desk/tools"))
import config

pdf = config.game_dir("SHENZHEN IO") / "Content/SHENZHEN IO Manual (Chinese).pdf"
out = config.HOME / "shenzhen/work/manual"
out.mkdir(parents=True, exist_ok=True)
subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", str(pdf), str(out / "手册.txt")], check=True)
subprocess.run(["pdftoppm", "-r", "80", "-png", str(pdf), str(out / "p")], check=True)
print("好了", out, len(list(out.glob("p-*.png"))), "页")
