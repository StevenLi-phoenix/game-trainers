"""In-game UI automation (menus, dialogs, job market) via screen OCR + relative-mouse clicks.

All coordinates are game pixels (2560x1440 client area). The game's own cursor is driven with
relative mouse moves (see winput); keyboard goes through scan codes. The game window must be in
the foreground for mouse/keyboard input, so every action re-focuses it first.
"""
from __future__ import annotations

import re
import os
import json
import time
from dataclasses import dataclass

import numpy as np

from . import screen, winput
from .screen import OcrLine, find_text, ocr

# ------------------------------------------------------------------ primitives


def ensure_focus(settle: float = 1.0) -> bool:
    """Bring the game to the foreground; after a focus change the game drops the first inputs, so wait."""
    if screen.is_foreground():
        return True
    for _ in range(5):
        screen.focus_game()
        time.sleep(settle)
        if screen.is_foreground():
            return True
    return False


def click(x: float, y: float, settle: float = 0.15) -> None:
    if not ensure_focus():
        raise winput.NotFocused("cannot focus the game; not clicking")
    winput.ui_click(x, y, settle)


def click_line(ln: OcrLine, dx: int = 0, dy: int = 0) -> None:
    click(ln.cx + dx, ln.cy + dy)


def key(name: str, hold: float = 0.1) -> None:
    if not ensure_focus():
        raise winput.NotFocused(f"cannot focus the game; not sending {name!r}")
    winput.key(name, hold)


def wake() -> None:
    """Nudge the mouse so faded desktop UI comes back."""
    ensure_focus()
    winput.move_rel(40, 20)
    winput.move_rel(-40, -20)
    time.sleep(0.6)


def read(region=None) -> list[OcrLine]:
    ensure_focus()      # a screenshot of a covered game window would show the covering window
    return ocr(region=region)


def wait_text(pattern: str, timeout: float = 10.0, region=None, poll: float = 0.5) -> OcrLine | None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        ln = find_text(pattern, read(region))
        if ln:
            return ln
        time.sleep(poll)
    return None


# ------------------------------------------------------------------ screen classification
SIGNATURES: list[tuple[str, list[str]]] = [
    ("sdk_confirm", [r"高阶SDK|SDK配置"]),
    ("controller_missing", [r"未找到控制器"]),
    ("no_vehicle", [r"没有车辆"]),
    ("quick_jobs", [r"接受任务"]),
    ("main_menu", [r"继续生涯|切换生涯"]),
    ("desktop", [r"维修保养|内容目录"]),
    ("health", [r"健康提醒"]),
]


def classify(lines: list[OcrLine] | None = None) -> str:
    lines = lines if lines is not None else read()
    for name, pats in SIGNATURES:
        if all(find_text(p, lines) for p in pats):
            return name
    return "unknown"


def handle_dialogs(max_steps: int = 8) -> str:
    """Dismiss startup dialogs (SDK confirmation, missing controller). Returns the final screen."""
    state = "unknown"
    for _ in range(max_steps):
        lines = read()
        state = classify(lines)
        if state == "sdk_confirm":
            ok = find_text(r"^确定$", lines)
            if ok:
                click_line(ok)
            else:
                key("enter")
        elif state == "controller_missing":
            title = find_text(r"未找到控制器", lines)
            # the dialog's close button sits ~433 px right of the centred title
            click(title.cx + 433, title.cy)
        else:
            return state
        time.sleep(1.5)
    return state


# ------------------------------------------------------------------ job market
LIST_X0, LIST_X1 = 1407, 2420   # job list column (truck picture starts at x0)
CARD_Y0, CARD_PITCH, CARD_H = 159, 195.4, 188
CARDS_PER_PAGE = 5
STRIPE_X = 1641                 # red/white "special transport" stripe column
ACCEPT_BTN = (1902, 1268)
PAGER_PREV = (1451, 1185)
PAGER_NEXT = (2353, 1185)
SORT_BTN = (1985, 121)


@dataclass
class JobCard:
    slot: int
    cargo: str
    tonnes: float | None
    src: str
    dst: str
    price: int | None
    per_km: float | None
    special: bool
    lines: list[str]

    @property
    def distance_km(self) -> float | None:
        if self.price and self.per_km:
            return self.price / self.per_km
        return None

    @property
    def y(self) -> float:
        return CARD_Y0 + self.slot * CARD_PITCH + CARD_H / 2


def _is_special(img: np.ndarray, slot: int) -> bool:
    y0 = int(CARD_Y0 + slot * CARD_PITCH)
    col = img[y0 + 10:y0 + int(CARD_H) - 10, STRIPE_X - 3:STRIPE_X + 4].reshape(-1, 3).astype(int)
    red = np.sum((col[:, 0] > 170) & (col[:, 1] < 90) & (col[:, 2] < 90))
    return red > 0.2 * len(col)


_COUNTRY = r"\(([A-Z]{1,3})\)"


def parse_job_list(img: np.ndarray | None = None) -> list[JobCard]:
    img = screen.grab() if img is None else img
    cards: list[JobCard] = []
    for slot in range(CARDS_PER_PAGE):
        y0 = int(CARD_Y0 + slot * CARD_PITCH)
        region = (1640, y0, LIST_X1 - 1640, int(CARD_H))
        lines = ocr(img, region=region, scale=1.5)
        texts = [ln.compact for ln in lines]
        cargo, tonnes, src, dst, price, per_km = "", None, "", "", None, None
        for t in texts:
            m = re.search(r"^(.+?)\(([\d.]+)吨\)$", t)
            if m and not cargo:
                cargo, tonnes = m.group(1), float(m.group(2))
                continue
            m = re.search(r"\(([\d.x]+米)?&?([\d.]+)吨\)", t)
            if m and not cargo:
                cargo = t.split("(")[0]
                tonnes = float(m.group(2))
                continue
            m = re.search(r"^(.+?\([A-Z]{1,3}\))[>▶]?(.+?\([A-Z]{1,3}\))$", t)
            if m:
                src, dst = m.group(1), m.group(2)
                continue
            m = re.search(r"[€CＣ]([\d,]+)/km", t.replace(".", ","))     # OCR often reads € as C
            if m:
                per_km = float(m.group(1).replace(",", "."))
                continue
            m = re.search(r"^[€CＣ]([\d,.]+)$", t)
            if m:
                price = int(re.sub(r"[,.]", "", m.group(1)))
        if not texts:
            continue
        cards.append(JobCard(slot, cargo, tonnes, src, dst, price, per_km, _is_special(img, slot), texts))
    return cards


def select_card(slot: int) -> None:
    click(2025, CARD_Y0 + slot * CARD_PITCH + CARD_H / 2)


def accept_selected() -> None:
    click(*ACCEPT_BTN)


if __name__ == "__main__":
    import sys
    cmd = sys.argv[1] if len(sys.argv) > 1 else "classify"
    if cmd == "classify":
        print(classify())
    elif cmd == "dialogs":
        print(handle_dialogs())
    elif cmd == "jobs":
        for c in parse_job_list():
            print(c.slot, c.cargo, c.tonnes, c.src, "->", c.dst, c.price, c.per_km,
                  f"{c.distance_km:.0f}km" if c.distance_km else "?", "SPECIAL" if c.special else "", c.lines)


# ------------------------------------------------------------------ pause menu / game lifecycle
SYSTEM_BTN = (1960, 1360)      # bottom bar "系统"
SYSTEM_EXIT = (2088, 964)      # popup "退出"
SYSTEM_SAVE = (1790, 1060)     # popup "保存游戏"
DRIVE_BTN = (598, 1360)        # bottom bar "驾驶"


def _paused() -> bool | None:
    try:
        from .shm import Bridge
        br = Bridge()
        t = br.read()
        return bool(t.paused) if br.alive(t) else None
    except Exception:
        return None


def open_menu(attempts: int = 4) -> bool:
    """Open the ESC desktop menu (pauses the game)."""
    for _ in range(attempts):
        if _paused():
            return True
        key("esc", 0.12)
        time.sleep(1.5)
    return bool(_paused())


def resume_drive(attempts: int = 4) -> bool:
    for _ in range(attempts):
        if _paused() is False:
            return True
        key("esc", 0.12)
        time.sleep(1.5)
    return _paused() is False


def quit_game(timeout: float = 30.0) -> bool:
    """Pause menu -> 系统 -> 退出 -> confirm. Returns True once the game window is gone."""
    open_menu()
    click(*SYSTEM_BTN)
    time.sleep(1.2)
    click(*SYSTEM_EXIT)
    time.sleep(1.5)
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if not screen.game_hwnd():
            return True
        lines = read()
        btn = find_text(r"^(是|确定|退出游戏|退出)$", lines)
        if btn and find_text(r"退出|确定要", lines):
            click_line(btn)
        time.sleep(2.0)
    return not screen.game_hwnd()


def launch_game() -> None:
    import os
    os.startfile("steam://rungameid/227300")


def boot_to_drive(timeout: float = 240.0, log=print) -> str:
    """Drive the startup flow (health notice, SDK/controller dialogs, main menu, load) until the
    truck is drivable (telemetry alive and not paused). Returns the final state name."""
    end = time.monotonic() + timeout
    last = ""
    while time.monotonic() < end:
        if not screen.game_hwnd():
            time.sleep(2.0)
            continue
        if _paused() is False:
            return "driving"
        lines = read()
        state = classify(lines)
        if state != last:
            log(f"[boot] {state}")
            last = state
        if state in ("no_vehicle", "quick_jobs"):
            return state            # the caller takes a quick job
        if find_text(r"控制设置向导|按键和按钮|选择控制器|游戏设置|^图像$|^音频$|^无障碍$", lines):
            # the settings are open: somebody is at the game - touch nothing until they close it
            if last != "settings":
                log("[boot] settings open - waiting for them to be closed")
                last = "settings"
            time.sleep(5.0)
            continue
        if find_text(r"健康提醒", lines):
            key("enter")
        elif state == "sdk_confirm":
            ok = find_text(r"^确定$", lines)
            click_line(ok) if ok else key("enter")
        elif state == "controller_missing":
            title = find_text(r"未找到控制器", lines)
            click(title.cx + 433, title.cy)
        elif state == "main_menu":
            btn = find_text(r"^继续(生涯|驾驶|游戏)?$", lines) or find_text(r"继续生涯", lines)
            if btn:
                click_line(btn)
        elif state in ("desktop",) or find_text(r"^驾驶$", lines):
            click(*DRIVE_BTN)
        elif state == "unknown":
            # generic confirmations that can appear while loading a profile
            btn = find_text(r"^(确定|继续|开始驾驶|驾驶)$", lines)
            if btn:
                click_line(btn)
            elif _paused() is True:
                # pause menu whose UI faded out (no text on screen): wake it, else just resume
                wake()
                time.sleep(0.8)
                if classify() == "unknown":
                    resume_drive()
        time.sleep(2.0)
    return last


# ------------------------------------------------------------------ road assistance (F7)
SERVICE_TITLE = r"服务和调整"
SERVICE_OPTIONS = {"tow_service": "1", "tow_road": "2", "refuel": "3", "trailer_adjust": "5"}
CONFIRM_YES = (1160, 922)      # "是" in the confirmation dialog (2560x1440)


def road_assistance(option: str = "tow_road", log=print, timeout: float = 120.0) -> bool:
    """F7 service menu: tow onto the nearest road (stuck / dead end), tow to a service centre, or
    emergency refuel. Confirms the cost dialogue and waits for the teleport. True if the truck moved
    (for refuel: if the dialogue was confirmed)."""
    from .shm import Bridge
    br = Bridge()
    p0 = br.read().placement
    resume_drive()
    time.sleep(1.0)
    key("f7", 0.15)
    if wait_text(SERVICE_TITLE, timeout=6.0) is None:
        log("road assistance: service menu did not open")
        return False
    key(SERVICE_OPTIONS[option], 0.12)
    q = wait_text(r"你同意吗|同意吗", timeout=6.0)
    if q is None:
        lines = read()
        log("road assistance: no confirmation - " + " | ".join(ln.text for ln in lines)[:200])
        key("esc")
        return False
    msg = find_text(r"花费|费用", read())
    log(f"road assistance ({option}): {msg.text if msg else ''}")
    yes = find_text(r"^是$", read())
    click(*(yes.cx, yes.cy) if yes else CONFIRM_YES)
    if option == "refuel":
        time.sleep(3.0)
        return True
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        p = br.read().placement
        if abs(p.x - p0.x) + abs(p.z - p0.z) > 1.0:
            time.sleep(4.0)       # loading / fade-in
            resume_drive()
            p = br.read().placement
            log(f"road assistance: moved to ({p.x:.0f},{p.z:.0f})")
            return True
        time.sleep(2.0)
    log("road assistance: the truck did not move")
    return False


def cancel_job(log=print) -> bool:
    """Give up the current job (penalty): Esc desktop -> the job panel (任务进行中) -> 当前任务 page ->
    放弃 -> 你真的要取消当前任务吗？ -> 是. The last resort when a delivery cannot be completed (no
    drop-off prompt at the company). Leaves the game on the desktop."""
    from .shm import Bridge
    br = Bridge()
    if not br.read().job_active:
        return True
    lines = read()
    if find_text(r"^放弃$", lines) is None:          # not already on the 当前任务 page
        if classify(lines) != "desktop" and not open_menu():
            log("cancel job: the menu did not open")
            return False
        panel = wait_text(r"任务进行中", timeout=5.0)
        if panel is not None:
            click_line(panel)
        else:
            click(364, 250)                   # the job panel, top left of the desktop
    give_up = wait_text(r"^放弃$", timeout=6.0)
    if give_up is None:
        log("cancel job: no 放弃 button - " + " | ".join(ln.text for ln in read())[:200])
        key("esc")
        return False
    click_line(give_up)
    q = wait_text(r"真的要取消|违约金", timeout=6.0)
    if q is None:
        log("cancel job: no confirmation - " + " | ".join(ln.text for ln in read())[:200])
        key("esc")
        return False
    log(f"cancel job: {q.text}")
    yes = find_text(r"^是$", read())
    click(*(yes.cx, yes.cy) if yes else CONFIRM_YES)
    end = time.monotonic() + 15.0
    while time.monotonic() < end:
        if not br.read().job_active:
            log("cancel job: cancelled")
            time.sleep(2.0)
            return True
        time.sleep(0.5)
    log("cancel job: the job is still active")
    return False


# ------------------------------------------------------------------ taking a new job
QUICK_RX = r"快速(任务|工作|合同|运输|货运)"


def open_quick_jobs(log=print) -> bool:
    """Pause menu desktop -> quick jobs list (the screen with the "接受任务" button). After a quick
    job the hired truck is gone: the desktop then shows 没有车辆 "你现在想进行一次快速任务吗？" 是/否."""
    lines = read()
    st = classify(lines)
    if st == "quick_jobs":
        return True
    if st == "no_vehicle":
        yes = find_text(r"^是$", lines)
        log("quick jobs: no vehicle - answering 是 to the quick job question")
        if yes is not None:
            click_line(yes)
        else:
            title = find_text(r"没有车辆", lines)
            click(title.cx - 120, title.cy + 425)      # 是 sits below-left of the centred title
        if wait_text(r"接受任务", timeout=10.0):
            return True
    if not open_menu():
        return False
    time.sleep(1.0)
    for _ in range(3):
        lines = read()
        if classify(lines) == "quick_jobs":
            return True
        btn = find_text(QUICK_RX, lines)
        if btn is None:
            log("quick jobs: no entry on this screen: " + " | ".join(ln.text for ln in lines)[:400])
            key("esc", 0.12)        # maybe a sub-screen: back to the desktop
            time.sleep(1.5)
            continue
        click_line(btn)
        if wait_text(r"接受任务", timeout=10.0):
            return True
    return False


BAD_DEST_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "bad_destinations.json")


def bad_destinations() -> list[dict]:
    """Destinations where a delivery could not be completed (the job was cancelled, penalty)."""
    try:
        with open(BAD_DEST_FILE, encoding="utf-8") as f:
            return list(json.load(f))
    except Exception:
        return []


def mark_bad_destination(cfg: dict) -> None:
    d = bad_destinations()
    e = {k: cfg.get(f"destination.{k}") for k in ("city", "city.id", "company", "company.id")}
    if e not in d:
        d.append(e)
        with open(BAD_DEST_FILE, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)


def _card_city(s: str) -> str:
    return re.sub(r"\(.*$", "", s).strip()


def choose_job(cards: list[JobCard], max_km: float = 700.0) -> JobCard | None:
    """Prefer ordinary (not special transport) jobs of moderate length, best pay per km. Cards only
    name the destination city: cities where a delivery failed before are avoided altogether."""
    ok = [c for c in cards if not c.special and c.price]
    avoid = {e.get("city") for e in bad_destinations() if e.get("city")}
    ok = [c for c in ok if _card_city(c.dst) not in avoid] or ok
    if not ok:
        return None
    short = [c for c in ok if c.distance_km is None or c.distance_km <= max_km] or ok
    return max(short, key=lambda c: (c.per_km or 0.0, c.price or 0))


def take_quick_job(log=print, timeout: float = 180.0) -> bool:
    """Accept a quick job; the game puts the truck with the trailer at the source company.
    True once a job is active and the truck is drivable."""
    from .shm import Bridge
    br = Bridge()
    if br.read().job_active:
        return True
    if not open_quick_jobs(log=log):
        log("quick jobs: could not open the job list")
        resume_drive()
        return False
    time.sleep(1.0)
    cards = parse_job_list()
    for c in cards:
        log(f"quick jobs: {c.slot} {c.cargo} {c.src} -> {c.dst} EUR {c.price} ({c.per_km}/km)"
            f"{' SPECIAL' if c.special else ''}" + ("" if c.per_km and c.price and c.cargo else f" raw={c.lines}"))
    job = choose_job(cards)
    if job is None:
        log("quick jobs: nothing suitable on the first page")
        resume_drive()
        return False
    log(f"quick jobs: taking {job.cargo} {job.src} -> {job.dst}")
    select_card(job.slot)
    time.sleep(0.8)
    accept_selected()
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        time.sleep(2.0)
        lines = read()
        btn = find_text(r"^(确定|是|继续|开始)$", lines)
        if btn is not None and not br.read().job_active:
            log(f"quick jobs: confirming '{btn.text}'")
            click_line(btn)
            continue
        t = br.read()
        if t.job_active:
            st = boot_to_drive(timeout=max(10.0, end - time.monotonic()), log=log)
            log(f"quick jobs: job active, {st}")
            return st == "driving"
    log("quick jobs: the job did not start: " + " | ".join(ln.text for ln in read())[:400])
    return False
