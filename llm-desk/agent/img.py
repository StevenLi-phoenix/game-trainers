"""PTC 里用的图片：只露出安全的几个方法，不把 Pillow 的对象交给模型写的代码（它能写任意文件、起进程）。"""
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFont

LIMIT = 4  # 一次最多给模型看几张
queue = []  # 这次调用里 show() 过的图


def font(size):
    try:
        return ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", size)
    except OSError:
        return ImageFont.load_default(size)


def blobs(mask, cell, least):
    """把蒙版里连成片的地方圈出来，大的在前。"""
    small = mask.resize((max(1, mask.width // cell), max(1, mask.height // cell)), Image.BOX)
    w, h = small.size
    on = bytearray(1 if v else 0 for v in small.tobytes())
    out = []
    for start in range(w * h):
        if not on[start]:
            continue
        on[start], stack, xs, ys = 0, [start], [], []
        while stack:
            p = stack.pop()
            x, y = p % w, p // w
            xs.append(x); ys.append(y)
            for nx in range(max(0, x - 1), min(w, x + 2)):
                for ny in range(max(0, y - 1), min(h, y + 2)):
                    q = ny * w + nx
                    if on[q]:
                        on[q] = 0
                        stack.append(q)
        x1, y1, x2, y2 = min(xs) * cell, min(ys) * cell, (max(xs) + 1) * cell, (max(ys) + 1) * cell
        if len(xs) * cell * cell >= least:
            out.append({"x": (x1 + x2) // 2, "y": (y1 + y2) // 2, "w": x2 - x1, "h": y2 - y1, "area": len(xs) * cell * cell})
    return sorted(out, key=lambda b: -b["area"])


class Img:
    """一张图。改动都返回新图，原图不变。"""
    __slots__ = ("_im", "_at")  # _at：左上角在原画面的 x、y，横竖各放大几倍；转过的图是 None

    def __init__(self, im, at=(0, 0, 1, 1)):
        if im.width * im.height > 40_000_000:
            raise ValueError("图太大了")
        self._im = im.convert("RGB")
        self._at = at

    def __repr__(self):
        return f"<图 {self._im.width}x{self._im.height}>"

    @property
    def width(self):
        return self._im.width

    @property
    def height(self):
        return self._im.height

    @property
    def size(self):
        return self._im.size

    def origin(self, x, y):
        """图上的点换算成原画面坐标（裁剪、放大过的图拿来点击前用）。"""
        if not self._at:
            raise ValueError("转过的图没法换算坐标")
        ox, oy, kx, ky = self._at
        return round(ox + x / kx), round(oy + y / ky)

    def crop(self, x1, y1, x2, y2):
        x1, y1 = round(x1), round(y1)
        at = self._at and (self._at[0] + x1 / self._at[2], self._at[1] + y1 / self._at[3], *self._at[2:])
        return Img(self._im.crop((x1, y1, max(round(x2), x1 + 1), max(round(y2), y1 + 1))), at)

    def resize(self, w, h=None):
        w = max(1, min(round(w), 6000))
        h = max(1, min(round(h if h else self._im.height * w / self._im.width), 6000))
        at = self._at and (*self._at[:2], self._at[2] * w / self._im.width, self._at[3] * h / self._im.height)
        return Img(self._im.resize((w, h), Image.LANCZOS), at)

    def zoom(self, k):
        return self.resize(self._im.width * k, self._im.height * k)

    def rotate(self, degrees):
        return Img(self._im.rotate(degrees, expand=True), None)

    def gray(self):
        return Img(self._im.convert("L"), self._at)

    def bright(self, k):
        return Img(self._im.point(lambda v: min(255, int(v * k))), self._at)

    def pixel(self, x, y):
        return self._im.getpixel((round(x), round(y)))

    def mean(self, x1=0, y1=0, x2=None, y2=None):
        """区域的平均颜色。"""
        box = (round(x1), round(y1), round(x2 or self._im.width), round(y2 or self._im.height))
        return self._im.crop(box).resize((1, 1), Image.BOX).getpixel((0, 0))

    def colors(self, n=8):
        """最多的几种颜色：[((r,g,b), 占比)]。"""
        q = self._im.quantize(max(1, min(int(n), 64)))
        pal, total = q.getpalette(), self._im.width * self._im.height
        return [(tuple(pal[i * 3:i * 3 + 3]), round(c / total, 4)) for c, i in sorted(q.getcolors(), reverse=True)]

    def find(self, color, tol=24, cell=4, least=16):
        """找某种颜色连成片的地方：[{x,y,w,h,area}]，x y 是中心，大的在前。"""
        mask = None
        for band, want in zip(self._im.split(), color):
            m = band.point(lambda v, c=want: 255 if abs(v - c) <= tol else 0)
            mask = m if mask is None else ImageChops.darker(mask, m)
        return blobs(mask, max(1, int(cell)), least)

    def locate(self, patch, x1=0, y1=0, x2=None, y2=None, tol=30):
        """按样子找：patch 是以前裁下来的一小块原尺寸图，返回它现在的中心 {x, y, off}（off 越小越像），没有就返回 None。"""
        x2, y2 = round(x2 or self._im.width), round(y2 or self._im.height)
        x1, y1 = round(x1), round(y1)
        w, h = patch.size
        if w > x2 - x1 or h > y2 - y1:
            raise ValueError("小图比要找的范围还大")
        if (x2 - x1) * (y2 - y1) > 400_000:
            raise ValueError("范围太大，给出 x1, y1, x2, y2（比如只找手牌那一条）")
        k = max(1, min(4, min(w, h) // 6))
        area = self._im.crop((x1, y1, x2, y2)).convert("L")
        want = patch._im.convert("L")

        def off(big, small, x, y):
            return ImageChops.difference(big.crop((x, y, x + small.width, y + small.height)), small).resize((1, 1), Image.BOX).getpixel((0, 0))

        a, b = (i.resize((max(1, i.width // k), max(1, i.height // k)), Image.BOX) for i in (area, want))
        rough = sorted((off(a, b, x, y), x, y) for x in range(a.width - b.width + 1) for y in range(a.height - b.height + 1))[:5]
        near = {(x * k + i, y * k + j) for _, x, y in rough for i in range(-k, k + 1) for j in range(-k, k + 1)}
        best = min((off(area, want, x, y), x, y) for x, y in near if 0 <= x <= area.width - w and 0 <= y <= area.height - h)
        return {"x": x1 + best[1] + w // 2, "y": y1 + best[2] + h // 2, "off": best[0]} if best[0] <= tol else None

    def save(self, name):
        """存到工作目录（png），以后 load(name) 取回。"""
        f = Path(name).resolve()
        if Path.cwd().resolve() not in f.parents or f.suffix.lower() != ".png":
            raise ValueError("只能存成工作目录里的 png")
        f.parent.mkdir(exist_ok=True)
        self._im.save(f)
        return name

    def diff(self, other, tol=24, cell=8, least=64):
        """和另一张同样大小的图比，返回变了的地方，格式同 find。"""
        if other.size != self.size:
            raise ValueError(f"两张图大小不同：{self.size} 和 {other.size}")
        a = None
        for band in ImageChops.difference(self._im, other._im).split():
            a = band if a is None else ImageChops.lighter(a, band)
        return blobs(a.point(lambda v: 255 if v > tol else 0), max(1, int(cell)), least)

    def box(self, x1, y1, x2, y2, color=(255, 0, 0), text=""):
        im = self._im.copy()
        d = ImageDraw.Draw(im)
        d.rectangle([min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)], outline=tuple(color), width=2)
        if text:
            d.text((min(x1, x2) + 3, min(y1, y2) + 2), str(text), fill=tuple(color), font=font(16), stroke_width=2, stroke_fill="black")
        return Img(im, self._at)

    def mark(self, x, y, text="", color=(255, 0, 0)):
        im = self._im.copy()
        d = ImageDraw.Draw(im)
        d.line([x - 8, y, x + 8, y], fill=tuple(color), width=2)
        d.line([x, y - 8, x, y + 8], fill=tuple(color), width=2)
        if text:
            d.text((x + 8, y + 4), str(text), fill=tuple(color), font=font(16), stroke_width=2, stroke_fill="black")
        return Img(im, self._at)

    def grid(self, step=100):
        """画坐标网格，方便读坐标。"""
        im = self._im.copy()
        d, step = ImageDraw.Draw(im), max(10, round(step))
        for x in range(0, im.width, step):
            d.line([x, 0, x, im.height], fill=(255, 0, 0))
            d.text((x + 2, 0), str(x), fill="yellow", font=font(13), stroke_width=1, stroke_fill="black")
        for y in range(step, im.height, step):
            d.line([0, y, im.width, y], fill=(255, 0, 0))
            d.text((2, y), str(y), fill="yellow", font=font(13), stroke_width=1, stroke_fill="black")
        return Img(im, self._at)


def edged(im):
    """整张截图：四条边上画刻度，标的就是点击坐标。直接画在画面上，图的大小和坐标都不变。"""
    im = im.convert("RGB")
    over = Image.new("RGBA", im.size, (0, 0, 0, 0))
    d, f, (w, h) = ImageDraw.Draw(over), font(12), im.size
    ink, edge = (255, 235, 0, 230), (0, 0, 0, 200)
    for size, across in ((w, True), (h, False)):
        for v in range(0, size, 20):
            long = 12 if v % 100 == 0 else 5
            for a, b in ((0, long), ((h if across else w) - 1, (h if across else w) - 1 - long)):
                line = (v, a, v, b) if across else (a, v, b, v)
                d.line(line, fill=edge, width=3)
                d.line(line, fill=ink, width=1)
            if v and v % 100 == 0 and size - v > 15:
                for spot, anchor in (((v, 13), "ma"), ((v, h - 14), "md")) if across else (((15, v), "lm"), ((w - 16, v), "rm")):
                    d.text(spot, str(v), fill=ink, font=f, anchor=anchor, stroke_width=2, stroke_fill=edge)
    return Image.alpha_composite(im.convert("RGBA"), over).convert("RGB")


def ruled(i):
    """裁剪或放大过的图，上边和左边加一条标尺，标的是原画面坐标。"""
    if not i._at or i._at == (0, 0, 1, 1) or min(i.size) < 40:
        return edged(i._im) if "clicks" in i._im.info else i._im  # 带 clicks 的是整张截图，拼图不画
    left, top, (ox, oy, kx, ky) = 34, 18, i._at
    out = Image.new("RGB", (i.width + left, i.height + top), "black")
    out.paste(i._im, (left, top))
    d, f = ImageDraw.Draw(out), font(12)
    for size, start, k, gap, across in ((i.width, ox, kx, 50, True), (i.height, oy, ky, 32, False)):
        step = next((s for s in (5, 10, 20, 50, 100, 200, 500) if s * k >= gap), 1000)
        v = -(-start // step) * step
        while (v - start) * k < size:
            p = round((v - start) * k)
            if across:
                d.line([left + p, top - 4, left + p, top], fill="yellow")
                d.text((left + p, 0), str(int(v)), fill="yellow", font=f, anchor="ma")
            else:
                d.line([left - 4, top + p, left, top + p], fill="yellow")
                d.text((left - 6, top + p), str(int(v)), fill="yellow", font=f, anchor="rm")
            v += step
    return out


def load(path):
    f = Path(path).resolve()
    if Path.cwd().resolve() not in f.parents or f.suffix.lower() not in (".png", ".jpg", ".jpeg"):
        raise ValueError("只能读工作目录里的 png / jpg")
    with Image.open(f) as im:
        return Img(im)


def stack(images, cols=None, labels=None):
    """拼成一张大图；labels 是每格左上角的字。"""
    images = list(images)
    if not 1 <= len(images) <= 36:
        raise ValueError("拼图要 1 到 36 张")
    cols = max(1, min(int(cols or round(len(images) ** 0.5 + 0.49)), len(images)))
    w, h = max(i.width for i in images), max(i.height for i in images)
    rows = -(-len(images) // cols)
    k = min(1, 2400 / ((w + 4) * cols), 2400 / ((h + 4) * rows))
    w, h = max(1, int(w * k)), max(1, int(h * k))
    sheet = Image.new("RGB", ((w + 4) * cols, (h + 4) * rows), "black")
    d = ImageDraw.Draw(sheet)
    for n, i in enumerate(images):
        x, y = n % cols * (w + 4), n // cols * (h + 4)
        sheet.paste(i._im.resize((max(1, int(i.width * k)), max(1, int(i.height * k))), Image.LANCZOS) if k < 1 else i._im, (x, y))
        text = labels[n] if labels and n < len(labels) else n + 1
        d.text((x + 4, y + 2), str(text), fill="yellow", font=font(18), stroke_width=2, stroke_fill="black")
    return Img(sheet)


def show(*images):
    """把图给自己看：这次调用结束后随下一条消息送到。"""
    flat = [i for x in images for i in (x if isinstance(x, (list, tuple)) else [x])]
    if any(not isinstance(i, Img) for i in flat):
        raise ValueError("show() 只收图片：screenshot()、load()、stack() 或它们处理后的结果")
    if len(queue) + len(flat) > LIMIT:
        raise ValueError(f"一次最多看 {LIMIT} 张，多了用 stack([...]) 拼成一张")
    queue.extend(flat)
    return f"{len(flat)} 张图见下一条消息"


def rings(im, clicks, at=(0, 0, 1, 1)):
    """在给模型看的图上圈出这次调用里实际点到的位置（最近三下）。画在副本上，脚本取色、对比用的图不变。"""
    if not clicks or not at:
        return im
    im, (ox, oy, kx, ky) = im.copy(), at
    d = ImageDraw.Draw(im)
    for x, y in clicks:
        a, b = (x - ox) * kx, (y - oy) * ky
        if not (0 <= a < im.width and 0 <= b < im.height):
            continue
        for r, color, wide in ((13, "black", 4), (12, (255, 40, 40), 2)):
            d.ellipse((a - r, b - r, a + r, b + r), outline=color, width=wide)
        d.ellipse((a - 2, b - 2, a + 2, b + 2), fill=(255, 40, 40))
        d.text((a + 16 if a + 110 < im.width else a - 16, b - 10), f"点了 {x},{y}", fill=(255, 90, 90), font=font(15), anchor="la" if a + 110 < im.width else "ra",
               stroke_width=2, stroke_fill="black")
    return im


def flush():
    """把 show() 过的图存盘，返回文件名。"""
    names = []
    for n, i in enumerate(queue, 1):
        im = ruled(Img(rings(i._im, i._im.info.get("clicks"), i._at), i._at))
        k = min(1, 1600 / max(im.size))
        name = f"ptc-show-{n}.png"
        (im.resize((max(1, round(im.width * k)), max(1, round(im.height * k))), Image.LANCZOS) if k < 1 else im).save(name, compress_level=2)
        names.append(name)
    queue.clear()
    return names
