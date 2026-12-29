"""Probe how the semantical `steering` input maps to the truck's effective steering.

Runs a step sequence while the truck stands still and logs input/effective steering at 50 Hz.
Usage: python scripts/steer_probe.py [out.csv]
"""
import csv
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ets2bot.shm import Bridge  # noqa: E402
from ets2bot.paths import TMP  # noqa: E402

STEPS = [(0.0, 1.0), (0.3, 2.5), (0.0, 2.5), (-0.6, 2.5), (0.0, 2.0), (1.0, 2.0), (0.0, 2.5)]


def main() -> None:
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(TMP, "steer_probe.csv")
    br = Bridge()
    br.enabled = True
    br.axes_enabled = True
    rows = []
    t0 = time.monotonic()
    try:
        for value, dur in STEPS:
            end = time.monotonic() + dur
            while time.monotonic() < end:
                br.set_axes(steering=value)
                t = br.read()
                rows.append((round(time.monotonic() - t0, 3), value, t.input_steering, t.effective_steering, t.speed, t.frame))
                time.sleep(0.02)
    finally:
        br.stop()
    with open(out, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["t", "cmd", "input", "effective", "speed", "frame"])
        w.writerows(rows)
    # compact summary: value at end of each step
    idx = 0
    for value, dur in STEPS:
        tt = sum(d for _, d in STEPS[: idx + 1])
        seg = [r for r in rows if tt - dur <= r[0] < tt]
        if seg:
            print(f"cmd={value:+.2f} start_in={seg[0][2]:+.3f} start_eff={seg[0][3]:+.3f} "
                  f"mid_eff={seg[len(seg)//2][3]:+.3f} end_in={seg[-1][2]:+.3f} end_eff={seg[-1][3]:+.3f}")
        idx += 1


if __name__ == "__main__":
    main()
