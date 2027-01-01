"""给 DeepSeek 在打的游戏录像：窗口画面 + DeepSeek 的字幕、光标、截图蓝框和读界面绿框 + 这一个游戏的声音（FLAC），存成 mkv，每小时一个文件。

用法：由 master.py 按登记拉起（python record.py 代号），每个游戏一个进程；一直录到到点或出现 rec/stop-代号，游戏重开会自己接上。
      python record.py restore 代号…  停录之后把游戏的声音输出改回系统默认
声音：游戏改到没有喇叭的虚拟声卡再录，真实扬声器一直静音（mute.ps1 看 rec/on）；没设 LLM_DESK_AUDIO_DEVICE 就录不到声音。窗口被别的窗口挡住也照录，不会录到别的窗口。
"""
import json, subprocess, sys, threading, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import config, desk, seen, snap
from cursor_art import SIZE, TIP, frame as arrow
from PIL import Image, ImageChops, ImageFont

HERE = Path(__file__).parent
TOOL = HERE.parent / "record"
REC, OUT = config.REC, config.VIDEOS
NAMES = {g: x[2] for g, x in desk.GAMES.items()}
FONT = r"C:\Windows\Fonts\msyhbd.ttc"
QUIET = 0x08000000


def log(*a):
    print(time.strftime("%m-%d %H:%M:%S"), *a, flush=True)


def route(p, where):
    exe = TOOL / "route/bin/Release/net8.0-windows/route.exe"
    return subprocess.run([exe, str(p), where], capture_output=True, text=True, creationflags=QUIET).stdout


def put(file, text):
    """ffmpeg 每帧都读这个文件，读到空的就会退出：长度固定、原地一次写完，后面补 0（ffmpeg 读到 0 为止）。"""
    data = text.encode("utf-8")[:4000]
    with open(file, "r+b" if file.exists() and file.stat().st_size == 4096 else "wb", buffering=0) as f:
        f.write(data.decode("utf-8", "ignore").encode("utf-8").ljust(4096, b"\0"))


class Words(threading.Thread):
    """把 DeepSeek 最新一句话折好行写给 ffmpeg，并按时间记一份。"""

    def __init__(self, game):
        super().__init__(daemon=True)
        self.src, self.file, self.old = Path(desk.INFO[game]["work"]) / "say.txt", REC / f"{game}.txt", None
        self.book = OUT / NAMES[game] / "DeepSeek 说的话.jsonl"
        self.font = ImageFont.truetype(FONT, 19)
        put(self.file, " ")
        self.tick()

    def tick(self):
        try:
            text = self.src.read_text("utf-8").strip() if self.src.exists() else ""
        except (OSError, ValueError):
            return
        if text == self.old:
            return
        rows, line = [], ""
        for ch in text.replace("\n", " "):
            if line and ch not in "，。！？；：、”」』）》…,.!?;:)" and self.font.getlength(line + ch) > 640:
                rows.append(line)
                line = ""
            line += ch
        put(self.file, "\n".join(rows + [line]) or " ")
        self.old = text
        if text:
            with open(self.book, "a", encoding="utf-8") as f:
                f.write(json.dumps({"t": time.strftime("%Y-%m-%d %H:%M:%S"), "text": text}, ensure_ascii=False) + "\n")

    def run(self):
        while True:
            self.tick()
            time.sleep(0.2)


class Marks(threading.Thread):
    """屏幕上另开的光标窗和蓝绿框，照原样画成透明图层，每秒 30 张，按墙钟送给 ffmpeg 叠上去。"""

    def __init__(self, game, size, out, since):
        super().__init__(daemon=True)
        self.game, self.size, self.out, self.since = game, size, out, since
        self.blank = Image.new("RGBA", size)
        self.edges = {k: Image.frombytes("RGBA", size, snap.picture(*size, k)) for k in snap.COLORS}
        self.faded, self.arrows, self.quit = {}, {}, False

    def back(self, now):
        key = tuple((k, max(1, round(deep / 10)) * 10) for k, deep in now.items())  # 深浅每 10 一档，算过的留着
        im = None
        for k, deep in key:  # 绿在下，蓝在上
            if (k, deep) not in self.faded:
                self.faded[k, deep] = self.edges[k].point([v * deep // 255 for v in range(256)] * 4)
            top = self.faded[k, deep]
            im = top if im is None else ImageChops.add(ImageChops.multiply(im, Image.merge("RGBA", [ImageChops.invert(top.getchannel("A"))] * 4)), top)
        return key, im or self.blank

    def draw(self):
        im, at = self.back(seen.frame(self.game))[1], seen.cursor(self.game)
        if at:
            x, y, look = at
            if look not in self.arrows:
                r, g, b, a = arrow(*look).split()
                self.arrows[look] = Image.merge("RGBA", [ImageChops.multiply(c, a) for c in (b, g, r)] + [a]), Image.merge("RGBA", [ImageChops.invert(a)] * 4)
            top, hole = self.arrows[look]
            x, y = x - TIP, y - TIP
            under = im.crop((x, y, x + SIZE, y + SIZE))
            im = im.copy()
            im.paste(ImageChops.add(ImageChops.multiply(under, hole), top), (x, y))
        return im

    def run(self):
        n, old, data = 0, None, self.blank.tobytes()
        try:
            while not self.quit:
                late = self.since + n / 30 - time.time()
                if late > 0:
                    time.sleep(late)
                now = (seen.cursor(self.game), self.back(seen.frame(self.game))[0])
                if now != old:
                    old, data = now, self.draw().tobytes()
                self.out.write(data)
                n += 1
            self.out.close()  # 这一路一停，ffmpeg 就收尾
        except (OSError, ValueError):
            pass


def one(game, seconds=0):
    """录一段，直到游戏退出或叫停。"""
    p, h = desk.pid(game), desk.window(game)
    if not h or desk.u.IsIconic(h):
        return
    folder = OUT / NAMES[game]
    desk.mute(p)  # 守候：真实扬声器一直静音，虚拟声卡那一路放开
    time.sleep(3)
    if config.AUDIO:
        route(p, "device")
    font, text = FONT.replace("\\", "/").replace(":", "\\\\:"), str(REC / f"{game}.txt").replace("\\", "/").replace(":", "\\\\:")
    wide, high = (v // 2 * 2 for v in desk.size(h))
    pipe, since = f"deepseek-rec-{game}-{int(time.time())}", time.time()  # 画面、声音、图层都从 since 算起
    graph = (f"gfxcapture=hwnd={h}:capture_cursor=0:max_framerate=60:width=-2:height=-2,hwdownload,format=bgra,"
             f"setpts=(RTCTIME/1000000-{since:.3f})/TB,scale={wide}:{high}[game];"
             f"[game][1:v]overlay=format=rgb:alpha=premultiplied:eof_action=endall,"
             f"drawtext=fontfile={font}:textfile={text}:reload=1:expansion=none:fontsize=19:fontcolor=white:line_spacing=5"
             f":box=1:boxcolor=0x101418@0.92:boxborderw=9:x=20:y=h-text_h-22,format=nv12[v]")
    sound = subprocess.Popen([TOOL / "loopcap/bin/Release/net8.0-windows/loopcap.exe", str(p), "pipe:" + pipe, "0", f"{since:.3f}"], stdin=subprocess.PIPE,
                             stdout=subprocess.DEVNULL, stderr=open(REC / f"{game}-sound.log", "a"), creationflags=QUIET)
    time.sleep(1)
    # 不能加 -shortest：画面会掉到 7 帧
    film = subprocess.Popen(["ffmpeg", "-hide_banner", "-loglevel", "warning", "-y",
                             "-init_hw_device", f"d3d11va=dx:{desk.INFO[game].get('gpu', 0)}", "-filter_hw_device", "dx", "-f", "s16le", "-ar", "48000", "-ac", "2",
                             "-thread_queue_size", "4096", "-i", rf"\\.\pipe\{pipe}",
                             "-f", "rawvideo", "-pix_fmt", "bgra", "-s", f"{wide}x{high}", "-r", "30", "-thread_queue_size", "4", "-i", "pipe:0",
                             "-filter_complex", graph, "-map", "[v]", "-map", "0:a", "-r", "30", "-fps_mode", "cfr",
                             "-c:v", "hevc_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", "25", "-maxrate", "8M", "-bufsize", "16M", "-g", "120",
                             "-c:a", "flac", "-f", "segment", "-segment_time", "3600", "-reset_timestamps", "1", "-strftime", "1",
                             "-progress", str(REC / f"{game}-progress.txt"), str(folder / "%Y-%m-%d %H-%M-%S.mkv")],
                            stdin=subprocess.PIPE, stderr=open(REC / f"{game}-film.log", "a"), creationflags=QUIET)
    marks = Marks(game, (wide, high), film.stdin, since)
    marks.start()
    end = time.time() + (seconds or 8 * 3600)  # 抓画面连跑 11 小时后开始漏帧，8 小时收尾一次，由 keep 接着录
    log(NAMES[game], "开录")
    while film.poll() is None and desk.pid(game) == p and not over(game) and time.time() < end:
        time.sleep(1)
    marks.quit = True
    try:
        sound.stdin.write(b"q\n")
        sound.stdin.close()
    except OSError:
        pass
    try:
        film.wait(15)
    except subprocess.TimeoutExpired:
        film.kill()
    if sound.poll() is None:
        sound.kill()
    log(NAMES[game], "停了", film.returncode)


def over(game):
    return (REC / f"stop-{game}").exists()


def keep(game, seconds):
    Words(game).start()
    while not over(game):
        t = time.time()
        try:
            one(game, seconds)
        except Exception as e:
            log(NAMES[game], "没录起来", repr(e))
        if seconds:
            return
        time.sleep(3 if time.time() - t > 60 else 20)


def main():
    if sys.argv[1] == "restore":
        for g in sys.argv[2:]:
            if desk.pid(g):
                print(NAMES[g], route(desk.pid(g), "clear").replace("\n", " "))
        return
    games = [a for a in sys.argv[1:] if a in NAMES]
    seconds = next((int(a) for a in sys.argv[1:] if a.isdigit()), 0)
    REC.mkdir(parents=True, exist_ok=True)
    (REC / "on").write_text("录像时虚拟声卡那一路不静音", "utf-8")
    for g in games:
        (OUT / NAMES[g]).mkdir(parents=True, exist_ok=True)
    runs = [threading.Thread(target=keep, args=(g, seconds)) for g in games]
    for r in runs:
        r.start()
    for r in runs:
        r.join()


main()
