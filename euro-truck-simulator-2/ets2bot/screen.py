"""Game-window capture and Windows OCR (zh-Hans / en) for UI automation.

Coordinates returned and accepted here are *game pixels*: the game's client area at render
resolution (2560x1440 on this setup), which is also what `winput.ui_click` expects.
"""
from __future__ import annotations

import asyncio
import ctypes
import re
from ctypes import wintypes
from dataclasses import dataclass

import mss
import numpy as np
from .paths import TMP

_u = ctypes.WinDLL("user32", use_last_error=True)
try:  # physical pixels everywhere
    _u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
except Exception:  # pragma: no cover
    pass

GAME_TITLE = "Euro Truck Simulator 2"


def game_hwnd() -> int:
    return _u.FindWindowW(None, GAME_TITLE)


def game_rect() -> tuple[int, int, int, int]:
    """(left, top, width, height) of the game client area in physical virtual-desktop pixels."""
    h = game_hwnd()
    if not h:
        raise RuntimeError("game window not found")
    r = wintypes.RECT()
    _u.GetClientRect(h, ctypes.byref(r))
    pt = wintypes.POINT(0, 0)
    _u.ClientToScreen(h, ctypes.byref(pt))
    return pt.x, pt.y, r.right - r.left, r.bottom - r.top


def is_foreground() -> bool:
    return _u.GetForegroundWindow() == game_hwnd()


def is_minimized() -> bool:
    return bool(_u.IsIconic(game_hwnd()))


def focus_game() -> bool:
    h = game_hwnd()
    if not h:
        return False
    if _u.IsIconic(h):
        _u.ShowWindow(h, 9)
    if _u.GetForegroundWindow() == h:
        return True
    # foreground lock workaround without injecting any keystroke: temporarily attach our input
    # queue to the current foreground thread so SetForegroundWindow is permitted
    k32 = ctypes.WinDLL("kernel32")
    fg = _u.GetForegroundWindow()
    fg_tid = _u.GetWindowThreadProcessId(fg, None) if fg else 0
    me = k32.GetCurrentThreadId()
    attached = bool(fg_tid and fg_tid != me and _u.AttachThreadInput(me, fg_tid, True))
    try:
        _u.BringWindowToTop(h)
        _u.SetForegroundWindow(h)
        _u.SetFocus(h)
    finally:
        if attached:
            _u.AttachThreadInput(me, fg_tid, False)
    return _u.GetForegroundWindow() == h


_sct = None


def grab(region: tuple[int, int, int, int] | None = None) -> np.ndarray:
    """RGB uint8 image of the game client area (or a sub-region x, y, w, h in game pixels)."""
    global _sct
    if _sct is None:
        _sct = getattr(mss, "MSS", mss.mss)()
    left, top, w, h = game_rect()
    if region:
        x, y, rw, rh = region
        mon = {"left": left + x, "top": top + y, "width": rw, "height": rh}
    else:
        mon = {"left": left, "top": top, "width": w, "height": h}
    shot = _sct.grab(mon)
    arr = np.frombuffer(shot.bgra, dtype=np.uint8).reshape(shot.height, shot.width, 4)
    return arr[:, :, 2::-1].copy()  # BGRA -> RGB


def save(img: np.ndarray, path: str) -> None:
    from PIL import Image
    Image.fromarray(img).save(path)


# ------------------------------------------------------------------ OCR
@dataclass
class OcrLine:
    text: str
    x: int
    y: int
    w: int
    h: int

    @property
    def compact(self) -> str:
        """Text with all whitespace removed and full-width punctuation folded to ASCII."""
        t = self.text.translate(_FOLD)
        return re.sub(r"\s+", "", t)

    @property
    def cx(self) -> int:
        return self.x + self.w // 2

    @property
    def cy(self) -> int:
        return self.y + self.h // 2


_FOLD = str.maketrans({"，": ",", "．": ".", "：": ":", "；": ";", "（": "(", "）": ")", "〔": "(", "〕": ")",
                       "【": "(", "】": ")", "％": "%", "／": "/", "－": "-", "＋": "+", "“": '"', "”": '"'})

_engines: dict[str, object] = {}


def _engine(lang: str):
    if lang not in _engines:
        from winrt.windows.globalization import Language
        from winrt.windows.media.ocr import OcrEngine
        _engines[lang] = OcrEngine.try_create_from_language(Language(lang))
    return _engines[lang]


async def _recognize(img: np.ndarray, lang: str):
    from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.storage.streams import DataWriter
    h, w = img.shape[:2]
    bgra = np.dstack([img[:, :, 2], img[:, :, 1], img[:, :, 0], np.full((h, w), 255, np.uint8)])
    dw = DataWriter()
    dw.write_bytes(bgra.tobytes())
    bmp = SoftwareBitmap.create_copy_from_buffer(dw.detach_buffer(), BitmapPixelFormat.BGRA8, w, h)
    return await _engine(lang).recognize_async(bmp)


def ocr(img: np.ndarray | None = None, region: tuple[int, int, int, int] | None = None, lang: str = "zh-Hans-CN",
        scale: float = 1.0) -> list[OcrLine]:
    """OCR lines with boxes in game pixels. `region` crops (x, y, w, h); `scale` upsamples small text."""
    if img is None:
        img = grab(region)
        ox, oy = (region[0], region[1]) if region else (0, 0)
    else:
        ox = oy = 0
        if region:
            x, y, w, h = region
            img = img[y:y + h, x:x + w]
            ox, oy = x, y
    if scale != 1.0:
        from PIL import Image
        im = Image.fromarray(img)
        img = np.asarray(im.resize((int(im.width * scale), int(im.height * scale)), Image.LANCZOS))
    res = asyncio.run(_recognize(img, lang))
    out: list[OcrLine] = []
    for line in res.lines:
        words = list(line.words)
        if not words:
            continue
        xs = [wd.bounding_rect.x for wd in words]
        ys = [wd.bounding_rect.y for wd in words]
        xe = [wd.bounding_rect.x + wd.bounding_rect.width for wd in words]
        ye = [wd.bounding_rect.y + wd.bounding_rect.height for wd in words]
        # Chinese OCR inserts spaces between characters; drop spaces between CJK chars
        text = re.sub(r"(?<=[\u4e00-\u9fff]) (?=[\u4e00-\u9fff])", "", line.text)
        out.append(OcrLine(text, int(ox + min(xs) / scale), int(oy + min(ys) / scale),
                           int((max(xe) - min(xs)) / scale), int((max(ye) - min(ys)) / scale)))
    return out


def find_text(pattern: str, lines: list[OcrLine]) -> OcrLine | None:
    rx = re.compile(pattern)
    for ln in lines:
        if rx.search(ln.compact):
            return ln
    return None


if __name__ == "__main__":
    import sys
    print("rect", game_rect(), "fg", is_foreground(), "min", is_minimized())
    img = grab()
    os.makedirs(TMP, exist_ok=True)
    save(img, os.path.join(TMP, "screen.png"))
    for ln in ocr(img):
        print(f"({ln.x},{ln.y},{ln.w},{ln.h}) {ln.text}")
