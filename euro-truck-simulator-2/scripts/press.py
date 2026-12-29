"""Press semantical buttons through the bridge and optionally capture the route advisor (2560x1440 client area).

usage: python scripts/press.py BUTTON [BUTTON ...] [--shot NAME] [--hold SECONDS]
"""
import os
import sys
import time

sys.path.insert(0, __file__.rsplit("scripts", 1)[0])
from ets2bot.shm import Bridge
from ets2bot import screen
from ets2bot.paths import TMP  # noqa: E402

args = sys.argv[1:]
shot = None
hold = 0.15
if "--shot" in args:
    i = args.index("--shot"); shot = args[i + 1]; del args[i:i + 2]
if "--hold" in args:
    i = args.index("--hold"); hold = float(args[i + 1]); del args[i:i + 2]
br = Bridge(); br.enabled = True
for name in args:
    br.press(name, hold)
    t_end = time.monotonic() + 0.6
    while time.monotonic() < t_end:
        br.pump(); time.sleep(0.03)
br.stop()
if shot:
    time.sleep(0.8)
    img = screen.grab()
    os.makedirs(TMP, exist_ok=True)
    screen.save(img[1020:1440, 2080:2560], os.path.join(TMP, f"{shot}.png"))
    print("saved", os.path.join(TMP, f"{shot}.png"))
