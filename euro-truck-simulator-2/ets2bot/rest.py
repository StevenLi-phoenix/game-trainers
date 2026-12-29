"""Sleeping at a rest-capable parking: press `activate` inside the parking trigger, confirm the
sleep dialog, and wait until telemetry shows the rest timer reset."""
from __future__ import annotations

import time

from . import screen, ui
from .shm import Bridge


LAST_OFFERED = False


def try_sleep(br: Bridge | None = None, timeout: float = 40.0, log=print, v=None) -> bool:
    """The game offers sleep only with the whole rig inside the parking trigger, stopped, and the
    engine OFF ("使用以下按钮关闭发动机: E"); then activate opens the sleep dialogue."""
    br = br or Bridge()
    br.enabled = True
    t0 = br.read()
    rest0 = t0.rest_stop
    if v is not None:
        v.parking_brake(True)
        if not v.engine_off():
            log("sleep: could not switch the engine off")
        time.sleep(1.0)
    br.press("activate", 0.25)
    for _ in range(12):
        br.pump()
        time.sleep(0.1)
    end = time.monotonic() + timeout
    clicked = False
    clicks = 0
    offered = False
    while time.monotonic() < end:
        br.pump()
        t = br.read()
        if t.rest_stop > rest0 + 60:   # minutes until next rest went up -> slept
            log(f"slept: rest {rest0} -> {t.rest_stop}")
            ui.resume_drive()
            if v is not None:
                time.sleep(2.0)
                v.engine_on()
            return True
        lines = ui.read()
        # the rest dialogue: title 休息, duration (A/D), rows 休息状态 / 强制休息 / 运输状态,
        # buttons 确认 / 取消. The OCR garbles this dark dialogue ("铉息状杏", "@取消", no 确认 at
        # all), so: the button by its text if read, else 确认 from 取消 / a status row by layout
        # (2560x1440: 休息状态 row (870, 692), 确认 (1096, 928), 取消 (1476, 928))
        btn = screen.find_text(r"^(确认|确定|開始休息|开始休息)$", lines)
        cancel = screen.find_text(r"取消$", lines)
        status = screen.find_text(r"息状|休息状态|强制休|充分休息|休息结束|结束时间|以内$", lines)
        if (btn or cancel or status) and clicks < 4:
            offered = True
            if btn:
                log(f"sleep dialog: click {btn.text}")
                ui.click_line(btn)
            elif cancel and cancel.cy > 800:
                log(f"sleep dialog: click 确认 left of {cancel.text!r}")
                ui.click(cancel.cx - 380, cancel.cy)
            elif status and "息状" in status.text:
                log(f"sleep dialog: click 确认 below {status.text!r}")
                ui.click(status.cx + 226, status.cy + 236)
            else:
                log("sleep dialog: click 确认 (dialogue layout)")
                ui.click(1096, 928)
            clicked = True
            clicks += 1
            time.sleep(2.0)
            continue
        elif v is not None and any("关闭发动机" in ln.text for ln in lines) and t.engine_enabled:
            offered = True
            log("sleep: the game asks for the engine off")
            v.engine_off()
            time.sleep(1.0)
            br.press("activate", 0.25)
        elif any("睡" in ln.text or "休息" in ln.text for ln in lines):
            log("sleep text: " + " | ".join(ln.text for ln in lines if "睡" in ln.text or "休息" in ln.text))
        time.sleep(1.0)
        if not clicked and int(time.monotonic()) % 8 == 0:
            br.press("activate", 0.25)          # the prompt may only come up after a moment
    global LAST_OFFERED
    LAST_OFFERED = offered          # the game offered sleep here: the spot is good, keep it
    if v is not None and not br.read().engine_enabled:
        v.engine_on()
    return False
