"""深圳 I/O：板子比展开视图还宽时，左右平移拼出整块板子；之后都用拼好的大图坐标干活，要动哪里就把哪里挪进画面。"""
import random, time
from collections import Counter

from PIL import Image

FULL, SMALL = (66, 2, 1274, 716), (70, 2, 1112, 404)


def small(im):
    return sum(min(im.getpixel((100, y))[:3]) > 70 for y in (555, 612, 668)) >= 2


def bright(im, box):
    p = im.load()
    return [(x, y) for x in range(box[0], box[2]) for y in range(box[1], box[3]) if max(p[x, y][:3]) > 150 and not (x < 130 and y < 50)]


def offset(a, b):
    """画面 b 里的点加上 (dx, dy) 就是画面 a 里的同一处：两张图上亮的地方对得最齐的那个平移。"""
    box = SMALL if small(a) else FULL
    big, few = bright(a, box), bright(b, SMALL if small(b) else FULL)
    if len(few) < 60 or len(big) < 60:
        return None
    rnd, there = random.Random(1), set(big)
    pool = big if len(big) < 9000 else rnd.sample(big, 9000)
    votes = Counter((x - u, y - v) for u, v in rnd.sample(few, 50) for x, y in pool)
    test = rnd.sample(few, min(900, len(few)))

    def score(d):
        land = [(u + d[0], v + d[1]) for u, v in test]
        land = [q for q in land if box[0] <= q[0] < box[2] and box[1] <= q[1] < box[3] and not (q[0] < 130 and q[1] < 50)]
        return sum(q in there for q in land) / max(len(land), len(test) * .25)

    def apart(d):
        c = [sum(abs(i - j) for i, j in zip(pa[u + d[0], v + d[1]][:3], pb[u, v][:3])) for u, v in test if box[0] <= u + d[0] < box[2] and box[1] <= v + d[1] < box[3]]
        return sum(c) / max(1, len(c))
    pa, pb = a.load(), b.load()
    found = {d: score(d) for d, _ in votes.most_common(80)}
    best = min((d for d in found if found[d] > max(found.values()) - .08), key=apart)  # 线有两像素宽，差一像素得分几乎一样，再比颜色
    return best if score(best) > 0.6 else None


class Lost(Exception):
    pass


class Table:
    """拼好的大图 = 当前画面坐标 + self.v。"""

    def __init__(self, grab, do):
        self.grab, self.do, self.v, self.origin, self.size = grab, do, (0, 0), None, None
        self.frame = grab()
        if small(self.frame):
            self.flip()
            self.v = (0, 0)
        self.home = self.v

    def follow(self, new):
        if small(self.frame) and not small(new):  # 总是拿范围小的那张去对大的，才对得准
            d = offset(new, self.frame)
            d = d and (-d[0], -d[1])
        else:
            d = offset(self.frame, new)
        if d is None:
            raise Lost("平移或切换视图后对不上位置，截图看看画面")
        self.v = (self.v[0] + d[0], self.v[1] + d[1])
        self.frame = new

    def flip(self):
        self.frame = self.grab()
        was = small(self.frame)
        self.do("click", 95, 27)
        self.do("hover", 640, 700)
        time.sleep(.6)
        new = self.grab()
        if small(new) == was:
            raise Lost("没能切换展开视图和普通视图，截图看看有没有弹窗挡着")
        self.follow(new)

    def pan(self, mx, my):
        """按住中键把画面里的东西挪 (mx, my)。"""
        self.do("hover", 640, 700)
        self.frame = self.grab()
        cx, cy, rx, ry = (590, 210, 420, 170) if small(self.frame) else (670, 360, 900, 480)
        mx, my = max(-rx, min(rx, mx)), max(-ry, min(ry, my))
        ax, ay = round(cx - mx / 2), round(cy - my / 2)
        self.do("mouse", "move", ax, ay)
        self.do("mouse", "down", "middle")
        time.sleep(.1)
        self.do("mouse", "move", ax + mx, ay + my, .4)
        time.sleep(.1)
        self.do("mouse", "up", "middle")
        self.do("hover", 640, 700)
        time.sleep(.35)
        before = self.v
        self.follow(self.grab())
        return self.v[0] - before[0], self.v[1] - before[1]

    def back(self):
        """视野回到拼图之前的地方。"""
        for _ in range(4):
            dx, dy = self.v[0] - (self.home[0] - self.origin[0]), self.v[1] - (self.home[1] - self.origin[1])
            if max(abs(dx), abs(dy)) < 4:
                return
            self.pan(dx, dy)

    def bring(self, points):
        """让这些点（大图坐标）都落在画面里能操作的地方。"""
        x1, y1, x2, y2 = (140, 20, 1100, 395) if small(self.frame) else (85, 12, 1262, 704)
        for _ in range(5):
            xs, ys = [q[0] - self.v[0] for q in points], [q[1] - self.v[1] for q in points]
            if x1 <= min(xs) and max(xs) <= x2 and y1 <= min(ys) and max(ys) <= y2 and not (min(xs) < 135 and min(ys) < 50):
                return
            self.pan(round((x1 + x2) / 2 - (min(xs) + max(xs)) / 2), round((y1 + y2) / 2 - (min(ys) + max(ys)) / 2))
        raise Lost(f"视野挪不到 {points[0]}（拼图坐标），可能在板子外面")

    def drag(self, points, what="drag"):
        """沿大图坐标拖；一屏放不下就分成几段，后一段从前一段的终点接着拖。"""
        steps = [points[0]]
        for a, b in zip(points, points[1:]):
            n = max(1, round(max(abs(b[0] - a[0]), abs(b[1] - a[1])) / 75))
            steps += [(round(a[0] + (b[0] - a[0]) * k / n), round(a[1] + (b[1] - a[1]) * k / n)) for k in range(1, n + 1)]
        wide, tall = (850, 330) if small(self.frame) else (1100, 640)
        k = 0
        while k < len(steps) - 1:
            e = k + 1
            while e + 1 < len(steps) and max(q[0] for q in steps[k:e + 2]) - min(q[0] for q in steps[k:e + 2]) <= wide \
                    and max(q[1] for q in steps[k:e + 2]) - min(q[1] for q in steps[k:e + 2]) <= tall:
                e += 1
            part = steps[k:e + 1]
            self.bring(part)
            keep = [q for i, q in enumerate(part) if i in (0, len(part) - 1) or not (abs(part[i - 1][0] - part[i + 1][0]) < 5 or abs(part[i - 1][1] - part[i + 1][1]) < 5)]
            self.do(what, *[w for q in keep for w in (q[0] - self.v[0], q[1] - self.v[1])])
            time.sleep(.2)
            k = e

    def scan(self, nudges=5, last=0):
        """返回整块板子的大图。板子没超出画面就只截一张。"""
        if small(self.frame):
            self.flip()
        self.do("hover", 640, 700)
        time.sleep(.15)
        for _ in range(3):  # 画线时视野上下挪过：先回到第一次拼图的高度，免得上下沿被切
            if self.origin is None or abs(self.v[1]) < 12:
                break
            self.pan(0, self.v[1])
        shots = []

        def take():
            self.frame = self.grab()
            shots.append((self.v, self.frame))
            return self.frame
        more = lambda im, x: any(im.getpixel((x + d, y))[0] > 55 for d in (0, 2, 4) for y in range(52, 716))  # 板子的灰白边线；画面边缘偏暗，底色是蓝黑，看红色分量
        im = start = take()
        begin = self.v
        for edge, step in ((1269, -650), (68, 650)):
            if not more(start, edge):
                continue
            if self.v != begin:
                self.pan(self.v[0] - begin[0], 0)
                self.frame = self.grab()
            for _ in range(4):
                moved = self.pan(step, 0)
                im = take()
                if abs(moved[0]) < 60 or not more(im, edge):
                    break
        first = self.origin is None
        if first:
            xs, ys = [v[0] for v, _ in shots], [v[1] for v, _ in shots]
            self.origin = (min(xs), min(ys))
            self.size = (max(xs) - min(xs) + 1280, max(ys) - min(ys) + 720)
            self.v = (self.v[0] - self.origin[0], self.v[1] - self.origin[1])
            shots = [((v[0] - self.origin[0], v[1] - self.origin[1]), i) for v, i in shots]
        out = Image.new("RGB", self.size, (0, 10, 16))
        for v, i in shots:
            for box in ((130, 0, 1274, 718), (66, 50, 130, 718)):
                out.paste(i.crop(box), (v[0] + box[0], v[1] + box[1]))
        if first and nudges:  # 板子的竖边一直顶到画面上沿或下沿：竖着没对好，挪一下重拼
            cut = [any(out.getpixel((x, y))[0] > 55 for x in range(135, self.size[0] - 8)) for y in (4, self.size[1] - 6)]
            if cut[0] != cut[1]:
                self.v = (self.v[0] + self.origin[0], self.v[1] + self.origin[1])
                self.origin = None
                step = (1 if cut[0] else -1) * (110 if last * (1 if cut[0] else -1) >= 0 else abs(last) // 2)  # 挪过头了就回一半
                self.pan(0, step)
                return self.scan(nudges - 1, step)
        return out
