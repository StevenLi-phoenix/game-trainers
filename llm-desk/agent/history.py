"""像读视频那样回看历史画面：每步之后留一帧（画面没变就不留），按时间戳/区间挑帧，蛇形拼成一张图。

帧只放在内存里（最近 KEEP 帧，进程重启就清空）。图像处理放在子进程里：本文件带 --thumb / --compose 参数时就是那个子进程。"""
import base64, collections, io, json, math, subprocess, sys, threading, time, urllib.parse, urllib.request
from pathlib import Path

KEEP, MAX_TILES, WIDTH = 60, 16, 1180
CHANGE = 2.0  # 缩略灰度图平均差低于它算“画面没变”


def worker(mode, payload):
    r = subprocess.run([sys.executable, "-I", str(Path(__file__).resolve()), mode], input=json.dumps(payload).encode(),
                       capture_output=True, timeout=60)
    if r.returncode:
        raise RuntimeError(r.stderr.decode("utf-8", "replace")[-300:])
    return r.stdout


def stamp(t):
    """像视频时间轴：从开始记录算起的 分:秒，不用现实时钟。"""
    return f"{int(t) // 60:02d}:{int(t) % 60:02d}"


def seconds(text):
    m, colon, s = text.strip().partition(":")
    return int(m) * 60 + int(s) if colon and m.isdigit() and s.isdigit() else None


class History:
    def __init__(self, work, say_url):
        base, query = say_url.split("/say?", 1)
        self.base, self.param = base, query.rstrip("=")
        self.farm = self.param == "name"  # 农场模组的接口和另外两个不同：没有 ui，看 state
        self.png = Path(work) / "history-last.png"
        self.frames = collections.deque(maxlen=KEEP)
        self.count, self.lock, self.pending = 0, threading.Lock(), None
        self.zero = time.monotonic()  # 时间戳从这里算起

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=15) as r:
            return r.read().decode("utf-8", "replace")

    def ui(self):
        if not self.farm:
            return self.get("/ui")
        s = json.loads(self.get("/state"))
        items = " ".join(f"{k}={v:.6g}" for k, v in s.get("items", {}).items())
        return f"运行中:{s.get('running')} 科技 {s.get('done_levels')}/{s.get('total_levels')} {items}\n{s.get('errors') or ''}"

    def capture(self, label):
        """后台截一帧，不耽误游戏。上一帧还没截完就先等它。"""
        if self.pending:
            self.pending.join(10)
        self.pending = threading.Thread(target=self._capture, args=(label,), daemon=True)
        self.pending.start()

    def _capture(self, label):
        try:
            before = self.png.stat().st_mtime_ns if self.png.exists() else 0
            self.get(f"/shot?{self.param}={urllib.parse.quote(str(self.png))}")
            for _ in range(30):  # 游戏在帧末才写文件
                time.sleep(0.1)
                if self.png.exists() and self.png.stat().st_mtime_ns != before and self.png.stat().st_size:
                    break
            else:
                return
            time.sleep(0.2)
            out = json.loads(worker("--thumb", {"png": str(self.png)}))
            with self.lock:
                last = self.frames[-1] if self.frames else None
                if last and sum(abs(a - b) for a, b in zip(last["sig"], out["sig"])) / len(out["sig"]) < CHANGE:
                    return
                self.count += 1
                self.frames.append({"n": self.count, "t": time.monotonic() - self.zero, "label": label[:40],
                                    "jpg": out["jpg"], "sig": out["sig"], "ui": self.ui()[:3000]})
        except Exception as e:  # 回看是辅助功能，游戏关了或模组没回应都不该打断主循环
            print("历史帧没截到:", e, flush=True)

    def index(self):
        with self.lock:
            return "\n".join(f"{stamp(f['t'])} {f['label']}" for f in self.frames) or "还没有历史帧"

    def pick(self, text):
        """"00:35,01:10-02:40" → 帧列表。单个时间点取它那一刻的画面（之前最近的一帧），区间取里面全部。"""
        with self.lock:
            frames = list(self.frames)
        chosen = {}
        for part in text.replace("，", ",").split(","):
            a, _, b = part.strip().partition("-")
            start = seconds(a)
            if start is None or not frames:
                continue
            end = seconds(b)
            if end is None:
                hit = [f for f in frames if int(f["t"]) <= start][-1:] or frames[:1]
            else:
                hit = [f for f in frames if start <= int(f["t"]) <= end]
            chosen.update((f["n"], f) for f in hit)
        found = [chosen[n] for n in sorted(chosen)]
        if len(found) > MAX_TILES:  # 装不下就在里面均匀取
            found = [found[round(i * (len(found) - 1) / (MAX_TILES - 1))] for i in range(MAX_TILES)]
        return found

    def view(self, pick, what, target):
        """返回 (给模型的文字, 拼图文件或 None)。"""
        if self.pending:
            self.pending.join(10)
        if not pick.strip():
            return self.index(), None
        frames = self.pick(pick)
        if not frames:
            return "这些时间点没有对应的帧。时间戳写成 分:秒。现有：\n" + self.index(), None
        text = "\n".join(f"{stamp(f['t'])} {f['label']}" for f in frames)
        if what in ("ui", "both"):
            each = max(300, 8000 // len(frames))
            text = "\n".join(f"== {stamp(f['t'])} {f['label']}\n{f['ui'][:each]}" for f in frames)
        if what == "ui":
            return text, None
        target.write_bytes(worker("--compose", [{"jpg": f["jpg"], "label": stamp(f["t"])} for f in frames]))
        return text + f"\n（拼图 {target.name}：按时间蛇形排列，第一行从左到右，第二行从右到左，依次往下）", target


def main():
    from PIL import Image, ImageDraw, ImageFont
    data = json.loads(sys.stdin.buffer.read())
    if sys.argv[1] == "--thumb":
        img = Image.open(data["png"]).convert("RGB")
        small = img.resize((WIDTH // 2, round(img.height * WIDTH / 2 / img.width)))
        buffer = io.BytesIO()
        small.save(buffer, "JPEG", quality=70)
        sig = list(img.convert("L").resize((32, 18)).tobytes())
        sys.stdout.write(json.dumps({"jpg": base64.b64encode(buffer.getvalue()).decode(), "sig": sig}))
        return
    tiles = [(Image.open(io.BytesIO(base64.b64decode(d["jpg"]))), d["label"]) for d in data]
    cols = min(4, math.ceil(math.sqrt(len(tiles))))
    w = WIDTH // cols
    h = round(tiles[0][0].height * w / tiles[0][0].width)
    rows = math.ceil(len(tiles) / cols)
    sheet = Image.new("RGB", (cols * w + (cols - 1) * 4, rows * h + (rows - 1) * 4), (255, 0, 255))
    font = ImageFont.truetype("C:/Windows/Fonts/msyhbd.ttc", max(14, w // 24))
    for i, (img, label) in enumerate(tiles):
        row, col = divmod(i, cols)
        if row % 2:  # 蛇形：偶数行倒着排，时间上相邻的帧在画面上也挨着
            col = cols - 1 - col
        tile = img.resize((w, h))
        draw = ImageDraw.Draw(tile)
        box = draw.textbbox((6, 4), label, font=font)
        draw.rectangle((0, 0, box[2] + 8, box[3] + 6), fill=(0, 0, 0))
        draw.text((6, 4), label, font=font, fill=(255, 220, 0))
        sheet.paste(tile, (col * (w + 4), row * (h + 4)))
    buffer = io.BytesIO()
    sheet.save(buffer, "JPEG", quality=75)
    sys.stdout.buffer.write(buffer.getvalue())


if __name__ == "__main__":
    main()
