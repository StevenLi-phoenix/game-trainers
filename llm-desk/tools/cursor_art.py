"""DeepSeek 光标的画法：一枚圆角箭头，外面一圈细亮边；箭头尖就是点击的位置。"""
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFilter

DRAW = 160  # 按这个边长画
SIZE, TIP = DRAW // 2, DRAW // 4  # 实际显示一半大；箭头尖在正中
MID = DRAW // 2
S = 4  # 放大几倍画再缩回去，边缘才平滑
# 平时深色；按住时换色：箭头上端、下端
TONES = {None: ((12, 28, 66), (10, 112, 140)), "left": ((20, 90, 255), (60, 205, 255)),
         "right": ((130, 60, 245), (215, 130, 255)), "middle": ((10, 140, 105), (90, 230, 185))}
WAVE = {"left": (70, 190, 255), "right": (200, 130, 255), "middle": (90, 230, 185)}


def outline(k, grow):
    """圆角箭头的蒙版；grow 是往外扩多少像素。"""
    n = DRAW * S
    mask = Image.new("L", (n, n), 0)
    d = ImageDraw.Draw(mask)
    r = 3.6 * k
    p = [((MID + r + x * k) * S, (MID + r + y * k) * S) for x, y in ((0, 0), (27, 10), (15.8, 16.2), (10, 28))]
    w = (r + grow) * S
    d.polygon(p, fill=255)
    d.line(p + p[:2], fill=255, width=round(2 * w))
    for x, y in p:
        d.ellipse([x - w, y - w, x + w, y + w], fill=255)
    return mask


@lru_cache(8)
def arrow(held):
    n, k = DRAW * S, 0.88 if held else 1.0
    top, bottom = TONES[held]
    tone = Image.new("L", (n, n), 0)
    tone.paste(Image.linear_gradient("L").resize((n, 34 * S)), (0, MID * S))
    im = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    im.putalpha(outline(k, 3).filter(ImageFilter.GaussianBlur(3 * S)).point(lambda v: v * 2 // 5))  # 淡淡的影子
    rim = Image.new("RGBA", (n, n), (235, 250, 255, 0))
    rim.putalpha(outline(k, 1.8))
    im.alpha_composite(rim)
    body = Image.composite(Image.new("RGB", (n, n), bottom), Image.new("RGB", (n, n), top), tone).convert("RGBA")
    body.putalpha(outline(k, 0))
    im.alpha_composite(body)
    return im


@lru_cache(128)
def frame(held=None, wave=None, spin=0):
    """一帧。wave=(哪个键, 0 到 9) 是点击的波纹，spin 是滚轮方向。"""
    n, c = DRAW * S, MID * S
    im = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    if wave:
        color, t = WAVE[wave[0]], wave[1] / 9
        r, w = (8 + 50 * (1 - (1 - t) ** 2)) * S, max(1, round((7 - 5.5 * t) * S))
        ring = Image.new("RGBA", (n, n), color + (0,))
        ImageDraw.Draw(ring).ellipse([c - r, c - r, c + r, c + r], outline=color + (int(240 * (1 - t)),), width=w)
        im.alpha_composite(ring)
    im.alpha_composite(arrow(held))
    if spin:
        d, x, y = ImageDraw.Draw(im), c + 46 * S, c + 14 * S
        for color, w in (((12, 28, 66, 255), 6.5), ((255, 255, 255, 255), 3.4)):
            for k in (0, 1):
                t = y - spin * (k * 9 - 4) * S
                d.line([(x - 7 * S, t + spin * 3 * S), (x, t - spin * 3 * S), (x + 7 * S, t + spin * 3 * S)], fill=color,
                       width=round(w * S), joint="curve")
    return im.resize((SIZE, SIZE), Image.LANCZOS)
