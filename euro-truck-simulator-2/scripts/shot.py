"""Save a half-size screenshot of the game and print OCR lines. usage: shot.py NAME [minx miny maxx maxy]"""
import os
import sys

sys.path.insert(0, __file__.rsplit("scripts", 1)[0])
from ets2bot import screen
from PIL import Image
from ets2bot.paths import TMP  # noqa: E402
name = sys.argv[1] if len(sys.argv) > 1 else "shot"
box = [int(v) for v in sys.argv[2:6]] if len(sys.argv) >= 6 else None
if not screen.game_hwnd():
    print("no game window"); sys.exit(0)
img = screen.grab()
os.makedirs(TMP, exist_ok=True)
Image.fromarray(img).resize((img.shape[1] // 2, img.shape[0] // 2)).save(os.path.join(TMP, f"{name}.png"))
for ln in screen.ocr(img):
    if box is None or (box[0] <= ln.cx <= box[2] and box[1] <= ln.cy <= box[3]):
        print(ln.cx, ln.cy, ln.text)
